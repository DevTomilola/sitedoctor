"""Fly.io Machines connector (Sprites custom_api) — list apps, no keys on disk."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from ..config import FLY_MACHINES_CONNECTION_ID, FLY_ORG_SLUG, GATEWAY_BASE
from ..gateway import GatewayError, gateway_request


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    conn = find_fly_machines(snapshot)
    return {
        "available": bool(conn),
        "style": "custom_api",
        "provider": "custom_api",
        "label": "Fly.io Machines",
        "connector": conn,
        "org_slug": FLY_ORG_SLUG,
        "connection_id": (conn or {}).get("connection_id") or FLY_MACHINES_CONNECTION_ID,
    }


def find_fly_machines(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Find the Fly.io Machines custom_api connector among discovered connections."""
    known = {FLY_MACHINES_CONNECTION_ID} if FLY_MACHINES_CONNECTION_ID else set()
    candidates = list(snapshot.get("connected") or [])
    # Prefer an exact known connection id.
    for item in candidates:
        if item.get("connection_id") in known:
            return _annotate(item)
    for item in candidates:
        provider = (item.get("provider") or "").lower()
        name = " ".join(
            str(item.get(k) or "")
            for k in ("name", "display_name", "account", "label")
        ).lower()
        raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
        raw_name = str(raw.get("name") or raw.get("display_name") or "").lower()
        blob = f"{provider} {name} {raw_name}"
        if provider == "custom_api" and re.search(r"fly|machine", blob):
            return _annotate(item)
        if provider in {"fly", "flyio", "fly_io", "machines", "fly_machines"}:
            return _annotate(item)
    # Last resort: the only custom_api connection, if there is exactly one.
    customs = [c for c in candidates if (c.get("provider") or "").lower() == "custom_api"]
    if len(customs) == 1:
        return _annotate(customs[0])
    return None


def _annotate(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out["name"] = item.get("name") or item.get("display_name") or "Fly.io Machines"
    out["display_name"] = "Fly.io Machines"
    if not out.get("gateway_base_url") and out.get("connection_id"):
        out["gateway_base_url"] = f"{GATEWAY_BASE}/custom_api/{out['connection_id']}"
    return out


def _cid(snapshot: dict[str, Any]) -> str:
    conn = find_fly_machines(snapshot)
    if conn and conn.get("connection_id"):
        return str(conn["connection_id"])
    if FLY_MACHINES_CONNECTION_ID:
        return FLY_MACHINES_CONNECTION_ID
    raise GatewayError("Fly.io Machines connector is not attached to this Sprite.")


def app_public_url(app: dict[str, Any]) -> str | None:
    """Best-effort public URL. Fly apps are typically reachable at https://<name>.fly.dev."""
    for key in ("url", "public_url", "app_url"):
        val = app.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val.rstrip("/")
    hostnames = app.get("hostnames") or app.get("hostname") or []
    if isinstance(hostnames, str):
        hostnames = [hostnames]
    for host in hostnames:
        if not host:
            continue
        host = str(host).strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        if host:
            return "https://" + host
    name = app.get("name") or app.get("id") or app.get("app_name")
    if not name:
        return None
    return f"https://{name}.fly.dev"


def _parse_apps(body: Any) -> list[dict[str, Any]]:
    items: list[Any] = []
    if isinstance(body, dict):
        items = body.get("apps") or body.get("data") or body.get("items") or []
    elif isinstance(body, list):
        items = body
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in items:
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            continue
        name = raw.get("name") or raw.get("id") or raw.get("app_name")
        if not name:
            continue
        url = app_public_url(raw)
        if not url or url in seen:
            continue
        seen.add(url)
        org = raw.get("organization") if isinstance(raw.get("organization"), dict) else {}
        out.append(
            {
                "name": str(name),
                "url": url,
                "status": raw.get("status") or raw.get("state"),
                "organization": org.get("slug") or raw.get("org_slug") or FLY_ORG_SLUG,
                "raw": raw,
            }
        )
    return out


async def list_apps(snapshot: dict[str, Any], org_slug: str | None = None) -> dict[str, Any]:
    slug = (org_slug or FLY_ORG_SLUG).strip()
    if not slug:
        return {"ok": False, "error": "No Fly.io org slug configured.", "apps": [], "org_slug": slug}
    conn = find_fly_machines(snapshot)
    if not conn and not FLY_MACHINES_CONNECTION_ID:
        return {
            "ok": False,
            "error": "Fly.io Machines connector is not attached. Add a custom_api connector and grant this Sprite access (name prefix sitedoctor).",
            "apps": [],
            "org_slug": slug,
        }
    path = f"v1/apps?org_slug={quote(slug, safe='')}"
    try:
        result = await gateway_request(
            "custom_api",
            _cid(snapshot),
            path,
            method="GET",
        )
        apps = _parse_apps(result.get("body"))
        return {
            "ok": True,
            "status": result.get("status"),
            "org_slug": slug,
            "connection_id": _cid(snapshot),
            "auth_header_sent": False,
            "apps": apps,
            "count": len(apps),
        }
    except GatewayError as exc:
        return {
            "ok": False,
            "status": exc.status,
            "org_slug": slug,
            "connection_id": _cid(snapshot),
            "auth_header_sent": False,
            "apps": [],
            "error": str(exc),
        }
