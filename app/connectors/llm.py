"""LLM via OpenRouter (managed or BYOK) or Ollama Cloud (BYOK) connectors."""

from __future__ import annotations

from typing import Any

from ..config import OLLAMA_MODEL, OPENROUTER_MODEL
from ..gateway import GatewayError, find_connector, gateway_request


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    openrouter = find_connector(snapshot, "openrouter")
    ollama = find_connector(snapshot, "ollama")
    return {
        "available": bool(openrouter or ollama),
        "preferred": "openrouter" if openrouter else ("ollama" if ollama else None),
        "openrouter": openrouter,
        "ollama": ollama,
        "style": "managed-or-byok" if openrouter else ("byok" if ollama else None),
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
            "error": "No LLM connector is attached. Enable the managed OpenRouter connector (or Ollama BYOK) and grant this Sprite access.",
        }
    if info["openrouter"]:
        conn = info["openrouter"]
        try:
            result = await gateway_request(
                "openrouter",
                conn["connection_id"],
                "chat/completions",
                method="POST",
                json_body={
                    "model": OPENROUTER_MODEL,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
            )
            text = _extract_openai(result["body"])
            return {"ok": True, "provider": "openrouter", "model": OPENROUTER_MODEL, "text": text, "raw": result["body"]}
        except GatewayError as exc:
            # Some setups prefix the path with /v1
            if exc.status in {404, 405}:
                try:
                    result = await gateway_request(
                        "openrouter",
                        conn["connection_id"],
                        "v1/chat/completions",
                        method="POST",
                        json_body={
                            "model": OPENROUTER_MODEL,
                            "messages": messages,
                            "temperature": temperature,
                            "max_tokens": max_tokens,
                        },
                    )
                    text = _extract_openai(result["body"])
                    return {"ok": True, "provider": "openrouter", "model": OPENROUTER_MODEL, "text": text, "raw": result["body"]}
                except GatewayError as exc2:
                    return {"ok": False, "provider": "openrouter", "text": None, "error": str(exc2)}
            return {"ok": False, "provider": "openrouter", "text": None, "error": str(exc)}

    conn = info["ollama"]
    try:
        result = await gateway_request(
            "ollama",
            conn["connection_id"],
            "v1/chat/completions",
            method="POST",
            json_body={
                "model": OLLAMA_MODEL,
                "messages": messages,
                "temperature": temperature,
            },
        )
        text = _extract_openai(result["body"])
        if text:
            return {"ok": True, "provider": "ollama", "model": OLLAMA_MODEL, "text": text, "raw": result["body"]}
    except GatewayError:
        pass
    try:
        result = await gateway_request(
            "ollama",
            conn["connection_id"],
            "api/chat",
            method="POST",
            json_body={
                "model": OLLAMA_MODEL,
                "messages": messages,
                "stream": False,
            },
        )
        body = result["body"]
        text = ""
        if isinstance(body, dict):
            msg = body.get("message") or {}
            text = msg.get("content") or body.get("response") or ""
        return {"ok": True, "provider": "ollama", "model": OLLAMA_MODEL, "text": text, "raw": body}
    except GatewayError as exc:
        return {"ok": False, "provider": "ollama", "text": None, "error": str(exc)}


def _extract_openai(body: Any) -> str:
    if not isinstance(body, dict):
        return str(body) if body else ""
    choices = body.get("choices") or []
    if not choices:
        return body.get("output") or body.get("text") or ""
    msg = choices[0].get("message") or {}
    return msg.get("content") or choices[0].get("text") or ""
