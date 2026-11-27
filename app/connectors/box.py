"""Box OAuth connector — archive timestamped audit reports (after UI approval)."""

from __future__ import annotations

import json
from typing import Any

from ..gateway import GatewayError, find_connector, gateway_request

FOLDER_NAME = "SiteDoctor Reports"


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    conn = find_connector(snapshot, "box")
    return {"available": bool(conn), "style": "oauth", "connector": conn}


def _cid(snapshot: dict[str, Any]) -> str:
    conn = find_connector(snapshot, "box")
    if not conn:
        raise GatewayError("Box connector is not attached to this Sprite.")
    return conn["connection_id"]


async def call(
    snapshot: dict[str, Any],
    path: str,
    method: str = "GET",
    json_body: Any = None,
    data: Any = None,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
) -> Any:
    result = await gateway_request(
        "box",
        _cid(snapshot),
        path.lstrip("/"),
        method=method,
        json_body=json_body,
        data=data,
        headers=headers,
        content=content,
    )
    return result["body"]


async def whoami(snapshot: dict[str, Any]) -> dict[str, Any]:
    try:
        body = await call(snapshot, "2.0/users/me")
        return {"ok": True, "user": body}
    except GatewayError as exc:
        try:
            body = await call(snapshot, "users/me")
            return {"ok": True, "user": body}
        except GatewayError:
            return {"ok": False, "error": str(exc)}


async def ensure_folder(snapshot: dict[str, Any], parent_id: str = "0") -> dict[str, Any]:
    # Try to find an existing folder first
    for list_path in (f"2.0/folders/{parent_id}/items", f"folders/{parent_id}/items"):
        try:
            body = await call(snapshot, list_path)
            entries = body.get("entries") if isinstance(body, dict) else []
            for item in entries or []:
                if item.get("type") == "folder" and item.get("name") == FOLDER_NAME:
                    return {"ok": True, "folder_id": item.get("id"), "created": False}
            break
        except GatewayError:
            continue
    payload = {"name": FOLDER_NAME, "parent": {"id": parent_id}}
    for path in ("2.0/folders", "folders"):
        try:
            body = await call(snapshot, path, method="POST", json_body=payload)
            folder_id = body.get("id") if isinstance(body, dict) else None
            if folder_id:
                return {"ok": True, "folder_id": folder_id, "created": True}
        except GatewayError as exc:
            last = exc
            continue
    return {"ok": False, "error": str(last) if "last" in locals() else "Could not create Box folder"}


async def upload_report(
    snapshot: dict[str, Any],
    *,
    folder_id: str,
    filename: str,
    content: str,
) -> dict[str, Any]:
    """Upload a Markdown report. Box uploads go to /2.0/files/content as multipart."""
    attributes = json.dumps({"name": filename, "parent": {"id": folder_id}})
    files_error: str | None = None
    # httpx 'files' isn't passed through gateway_request; send multipart manually.
    boundary = "----SiteDoctorBoxBoundary7f3a"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="attributes"\r\n\r\n'
        f"{attributes}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/markdown; charset=utf-8\r\n\r\n"
        f"{content}\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    for path in ("2.0/files/content", "files/content"):
        try:
            result = await call(
                snapshot,
                path,
                method="POST",
                headers=headers,
                content=body,
            )
            file_id = None
            html_url = None
            if isinstance(result, dict):
                entries = result.get("entries") or [result]
                if entries and isinstance(entries[0], dict):
                    file_id = entries[0].get("id")
                    html_url = (entries[0].get("shared_link") or {}).get("url") if isinstance(entries[0].get("shared_link"), dict) else entries[0].get("url")
            return {"ok": True, "file_id": file_id, "name": filename, "url": html_url, "raw": result}
        except GatewayError as exc:
            files_error = str(exc)
            continue
    return {"ok": False, "error": files_error or "Box upload failed"}
