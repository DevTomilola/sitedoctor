"""Sprites Connector Gateway client.

Official contract (Nov 2026 docs: https://docs.fly.io/sprites/concepts/connectors):

  URL:  https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>
  Auth: NO Authorization header. The gateway identifies the calling Sprite
        from Fly.io request signatures and attaches the stored credential.
  List: GET https://api.sprites.dev/v1/gateway/list
        Works only from inside an authorized Sprite. Laptops get HTTP 401.

The Sprite never holds a provider token. It only knows connector IDs and paths.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any

import httpx

from . import db
from .config import CONNECTOR_ID_OVERRIDES, GATEWAY_BASE, GATEWAY_LIST_URL, inside_sprite

# In-memory ring buffer so the UI can stream live proof of gateway routing.
_LIVE_LOG: deque[dict[str, Any]] = deque(maxlen=120)


class GatewayError(Exception):
    def __init__(self, message: str, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


def live_logs(limit: int = 80) -> list[dict[str, Any]]:
    items = list(_LIVE_LOG)
    items.reverse()
    return items[:limit]


def _record(event: dict[str, Any]) -> None:
    _LIVE_LOG.appendleft(event)
    try:
        db.log_gateway_event(event)
    except Exception:
        pass


def _sanitize_url(url: str) -> str:
    """Never let a query secret slip into the proof log."""
    if "?" in url:
        base, _, _qs = url.partition("?")
        return base + "?[redacted-query]"
    return url


async def list_connectors() -> dict[str, Any]:
    """Discover connectors authorized for this Sprite.

    Response (documented) includes connected providers with gateway_base_url
    and usage_snippet, plus unconfigured providers with a setup_url.
    """
    started = time.perf_counter()
    event: dict[str, Any] = {
        "ts": time.time(),
        "provider": None,
        "method": "GET",
        "path": "/v1/gateway/list",
        "url": GATEWAY_LIST_URL,
        "from_sprite": inside_sprite(),
        "auth_header_sent": False,
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            # Intentionally no Authorization header.
            resp = await client.get(
                GATEWAY_LIST_URL,
                headers={"Accept": "application/json", "User-Agent": "SiteDoctor/1.0"},
            )
        event["status"] = resp.status_code
        event["duration_ms"] = int((time.perf_counter() - started) * 1000)
        event["ok"] = resp.status_code < 400
        if resp.status_code == 401:
            event["error"] = (
                "401 from gateway — call did not carry a Fly.io Sprite identity. "
                "Expected when running outside a Sprite (local preview)."
            )
            _record(event)
            return {
                "ok": False,
                "inside_sprite": inside_sprite(),
                "status": 401,
                "message": event["error"],
                "connected": [],
                "available": [],
                "raw": None,
            }
        data: Any
        try:
            data = resp.json()
        except Exception:
            data = {"raw_text": resp.text[:2000]}
        if resp.status_code >= 400:
            event["error"] = f"HTTP {resp.status_code}"
            _record(event)
            return {
                "ok": False,
                "inside_sprite": inside_sprite(),
                "status": resp.status_code,
                "message": _preview(data),
                "connected": [],
                "available": [],
                "raw": data,
            }
        connected, available = _normalize_list(data)
        _apply_overrides(connected)
        event["error"] = None
        _record(event)
        return {
            "ok": True,
            "inside_sprite": inside_sprite(),
            "status": resp.status_code,
            "message": f"Discovered {len(connected)} authorized connector(s).",
            "connected": connected,
            "available": available,
            "raw": data,
        }
    except Exception as exc:
        event["status"] = None
        event["duration_ms"] = int((time.perf_counter() - started) * 1000)
        event["ok"] = False
        event["error"] = str(exc)
        _record(event)
        return {
            "ok": False,
            "inside_sprite": inside_sprite(),
            "status": None,
            "message": str(exc),
            "connected": [],
            "available": [],
            "raw": None,
        }


def _normalize_list(data: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    connected: list[dict[str, Any]] = []
    available: list[dict[str, Any]] = []

    def as_conn(item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        provider = str(item.get("provider") or "").lower()
        display_name = (
            item.get("name")
            or item.get("display_name")
            or item.get("label")
            or item.get("account")
            or provider
            or ""
        )
        if not provider:
            provider = str(display_name).lower().replace(" ", "_")
        connection_id = (
            item.get("connection_id")
            or item.get("connector_id")
            or item.get("id")
            or item.get("connectionId")
            or ""
        )
        # ids looks like conn_... or custom ids such as i-...
        if isinstance(connection_id, dict):
            connection_id = connection_id.get("id") or ""
        gateway_base = item.get("gateway_base_url") or item.get("gateway_url") or ""
        if not gateway_base and provider and connection_id:
            gateway_base = f"{GATEWAY_BASE}/{provider}/{connection_id}"
        return {
            "provider": provider,
            "name": str(display_name),
            "display_name": str(display_name),
            "connection_id": str(connection_id),
            "gateway_base_url": gateway_base,
            "usage_snippet": item.get("usage_snippet") or item.get("example"),
            "request_scopes_url": item.get("request_scopes_url"),
            "setup_url": item.get("setup_url"),
            "account": (
                item.get("account")
                or item.get("username")
                or item.get("provider_account_name")
                or item.get("label")
            ),
            "managed": bool(item.get("managed") or item.get("is_managed")),
            "raw": item,
        }

    if isinstance(data, dict):
        for key in ("connected", "connections", "authorized", "connectors"):
            for item in data.get(key) or []:
                parsed = as_conn(item)
                if parsed and parsed["connection_id"] and parsed["provider"] not in {
                    "connected",
                    "available",
                }:
                    # Only treat as connected if it looks like a real connection,
                    # or if it came from a connected-style key.
                    if parsed["connection_id"] or item.get("gateway_base_url") or item.get("connected"):
                        connected.append(parsed)
        for key in ("available", "unconfigured", "setup", "not_connected"):
            for item in data.get(key) or []:
                parsed = as_conn(item)
                if parsed:
                    available.append(parsed)
        # Some payloads are a flat list under "providers"
        if not connected and not available and "providers" in data:
            for item in data.get("providers") or []:
                parsed = as_conn(item)
                if not parsed:
                    continue
                if parsed["connection_id"] or item.get("connected"):
                    connected.append(parsed)
                else:
                    available.append(parsed)
    elif isinstance(data, list):
        for item in data:
            parsed = as_conn(item)
            if not parsed:
                continue
            if parsed["connection_id"] or (isinstance(item, dict) and item.get("connected")):
                connected.append(parsed)
            else:
                available.append(parsed)

    # Dedup connected by provider+id
    seen: set[str] = set()
    uniq: list[dict[str, Any]] = []
    for c in connected:
        key = f"{c['provider']}:{c['connection_id']}"
        if key in seen:
            continue
        seen.add(key)
        uniq.append(c)
    return uniq, available


def _apply_overrides(connected: list[dict[str, Any]]) -> None:
    have_ids = {c.get("connection_id") for c in connected}
    for provider, cid in CONNECTOR_ID_OVERRIDES.items():
        if not cid or cid in have_ids:
            continue
        label = "Fly.io Machines" if provider == "custom_api" else provider
        connected.append(
            {
                "provider": provider,
                "name": label,
                "display_name": label,
                "connection_id": cid,
                "gateway_base_url": f"{GATEWAY_BASE}/{provider}/{cid}",
                "usage_snippet": None,
                "request_scopes_url": None,
                "setup_url": None,
                "account": "configured connection id (not a secret)",
                "managed": provider == "openrouter",
                "raw": {"source": "SITEDOCTOR_*_CONNECTION_ID"},
            }
        )


def find_connector(snapshot: dict[str, Any], *providers: str) -> dict[str, Any] | None:
    want = {p.lower() for p in providers}
    for item in snapshot.get("connected") or []:
        provider = (item.get("provider") or "").lower()
        name = (item.get("name") or item.get("display_name") or "").lower()
        if item.get("connection_id") and (provider in want or name.replace(" ", "_") in want):
            return item
    return None


async def gateway_request(
    provider: str,
    connection_id: str,
    path: str,
    *,
    method: str = "GET",
    json_body: Any = None,
    data: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 45.0,
    content: bytes | None = None,
) -> dict[str, Any]:
    """Call a provider through the Sprites gateway. Never sends provider tokens."""
    rel = path.lstrip("/")
    url = f"{GATEWAY_BASE}/{provider}/{connection_id}/{rel}"
    started = time.perf_counter()
    req_headers = {
        "Accept": "application/json",
        "User-Agent": "SiteDoctor/1.0 (Sprites gateway; no provider secrets)",
    }
    if headers:
        # Drop any Authorization the caller might have included by accident.
        for k, v in headers.items():
            if k.lower() == "authorization":
                continue
            req_headers[k] = v
    event: dict[str, Any] = {
        "ts": time.time(),
        "provider": provider,
        "method": method.upper(),
        "path": f"/v1/gateway/{provider}/{connection_id}/{rel}",
        "url": _sanitize_url(url),
        "from_sprite": inside_sprite(),
        "auth_header_sent": False,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.request(
                method.upper(),
                url,
                json=json_body,
                data=data,
                content=content,
                headers=req_headers,
            )
        event["status"] = resp.status_code
        event["duration_ms"] = int((time.perf_counter() - started) * 1000)
        event["ok"] = resp.status_code < 400
        body: Any
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            try:
                body = resp.json()
            except Exception:
                body = resp.text
        else:
            body = resp.text
        if resp.status_code >= 400:
            event["error"] = _preview(body)[:400]
            _record(event)
            raise GatewayError(
                f"{provider} gateway returned HTTP {resp.status_code}: {_preview(body)}",
                status=resp.status_code,
                body=body,
            )
        event["error"] = None
        _record(event)
        return {
            "ok": True,
            "status": resp.status_code,
            "headers": dict(resp.headers),
            "body": body,
        }
    except GatewayError:
        raise
    except Exception as exc:
        event["status"] = event.get("status")
        event["duration_ms"] = int((time.perf_counter() - started) * 1000)
        event["ok"] = False
        event["error"] = str(exc)
        _record(event)
        raise GatewayError(str(exc)) from exc


def _preview(body: Any) -> str:
    if body is None:
        return ""
    if isinstance(body, (dict, list)):
        text = str(body)
    else:
        text = str(body)
    return text[:800]
