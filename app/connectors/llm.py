"""LLM via Ollama Cloud (BYOK, primary) or OpenRouter (managed or BYOK)."""

from __future__ import annotations

from typing import Any

from ..config import OLLAMA_MODEL, OLLAMA_TIMEOUT_S, OPENROUTER_MODEL
from ..gateway import GatewayError, find_connector, gateway_request


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    ollama = find_connector(snapshot, "ollama")
    openrouter = find_connector(snapshot, "openrouter")
    preferred = "ollama" if ollama else ("openrouter" if openrouter else None)
    account = None
    if ollama:
        account = ollama.get("account") or ollama.get("display_name") or ollama.get("username")
    elif openrouter:
        account = openrouter.get("account") or openrouter.get("display_name")
    return {
        "available": bool(ollama or openrouter),
        "preferred": preferred,
        "model": OLLAMA_MODEL if ollama else (OPENROUTER_MODEL if openrouter else None),
        "openrouter": openrouter,
        "ollama": ollama,
        "style": "byok" if ollama else ("managed-or-byok" if openrouter else None),
        "account": account,
        "connector": ollama or openrouter,
    }


async def complete(
    snapshot: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.3,
    max_tokens: int = 1400,
) -> dict[str, Any]:
    info = describe(snapshot)
    if not info["available"]:
        return {
            "ok": False,
            "provider": None,
            "text": None,
            "error": (
                "No LLM connector is attached. Add the Ollama Cloud connector "
                "(or managed OpenRouter) and grant this Sprite access."
            ),
        }

    errors: list[str] = []
    if info["ollama"]:
        result = await _complete_ollama(
            info["ollama"], messages, temperature=temperature, max_tokens=max_tokens
        )
        if result.get("ok") and (result.get("text") or "").strip():
            return result
        errors.append(result.get("error") or "Ollama returned no text")

    if info["openrouter"]:
        result = await _complete_openrouter(
            info["openrouter"], messages, temperature=temperature, max_tokens=max_tokens
        )
        if result.get("ok") and (result.get("text") or "").strip():
            return result
        errors.append(result.get("error") or "OpenRouter returned no text")

    return {
        "ok": False,
        "provider": info["preferred"],
        "model": info["model"],
        "text": None,
        "error": " | ".join(errors) if errors else "LLM connector failed.",
    }


async def _complete_ollama(
    conn: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    cid = conn["connection_id"]
    # Native Ollama API. The Sprites gateway buffers responses, so stream must be false.
    try:
        result = await gateway_request(
            "ollama",
            cid,
            "api/chat",
            method="POST",
            json_body={
                "model": OLLAMA_MODEL,
                "messages": messages,
                "stream": False,
                "options": {"temperature": temperature, "num_predict": max_tokens},
            },
            timeout=OLLAMA_TIMEOUT_S,
        )
        text = _extract_ollama(result["body"])
        if text:
            return {
                "ok": True,
                "provider": "ollama",
                "model": OLLAMA_MODEL,
                "text": text,
                "raw": result["body"],
            }
    except GatewayError as exc:
        # A 402 will also fail the OpenAI-compatible path; still try it for 404/405 mismatches.
        native_error = _friendly_ollama_error(exc)
        if exc.status == 402:
            return {"ok": False, "provider": "ollama", "model": OLLAMA_MODEL, "text": None, "error": native_error}
    else:
        native_error = "Ollama /api/chat returned an empty message."

    try:
        result = await gateway_request(
            "ollama",
            cid,
            "v1/chat/completions",
            method="POST",
            json_body={
                "model": OLLAMA_MODEL,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            },
            timeout=OLLAMA_TIMEOUT_S,
        )
        text = _extract_openai(result["body"])
        if text:
            return {
                "ok": True,
                "provider": "ollama",
                "model": OLLAMA_MODEL,
                "text": text,
                "raw": result["body"],
            }
        return {
            "ok": False,
            "provider": "ollama",
            "model": OLLAMA_MODEL,
            "text": None,
            "error": "Ollama /v1/chat/completions returned an empty message.",
        }
    except GatewayError as exc:
        return {
            "ok": False,
            "provider": "ollama",
            "model": OLLAMA_MODEL,
            "text": None,
            "error": _friendly_ollama_error(exc) or native_error,
        }


async def _complete_openrouter(
    conn: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    cid = conn["connection_id"]
    body = {
        "model": OPENROUTER_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    paths = ("chat/completions", "v1/chat/completions")
    last_error: str | None = None
    for path in paths:
        try:
            result = await gateway_request(
                "openrouter",
                cid,
                path,
                method="POST",
                json_body=body,
                timeout=OLLAMA_TIMEOUT_S,
            )
            text = _extract_openai(result["body"])
            if text:
                return {
                    "ok": True,
                    "provider": "openrouter",
                    "model": OPENROUTER_MODEL,
                    "text": text,
                    "raw": result["body"],
                }
            last_error = f"OpenRouter {path} returned an empty message."
        except GatewayError as exc:
            last_error = str(exc)
            if exc.status not in {404, 405}:
                break
    return {"ok": False, "provider": "openrouter", "model": OPENROUTER_MODEL, "text": None, "error": last_error}


def _friendly_ollama_error(exc: GatewayError) -> str:
    if exc.status == 402:
        return (
            "Ollama Cloud returned HTTP 402 (no usage credits). "
            "Add credits at https://ollama.com/plans, then retry. "
            "SiteDoctor never stores the API key — the Sprites gateway holds it."
        )
    return str(exc)


def _extract_ollama(body: Any) -> str:
    if not isinstance(body, dict):
        return _as_text(body)
    msg = body.get("message") or {}
    if isinstance(msg, dict):
        text = _as_text(msg.get("content"))
        if text:
            return text
    return _as_text(body.get("response") or body.get("output") or body.get("text"))


def _extract_openai(body: Any) -> str:
    if not isinstance(body, dict):
        return _as_text(body)
    choices = body.get("choices") or []
    if not choices or not isinstance(choices, list):
        return _as_text(body.get("output") or body.get("text") or body.get("error"))
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message") or {}
    return _as_text(msg.get("content") or first.get("text"))


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
        return "".join(parts).strip()
    if isinstance(value, dict):
        return str(value.get("text") or value.get("content") or "").strip()
    return str(value).strip()
