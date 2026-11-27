"""Pinecone BYOK connector — historical audit memory via vectors + local fallback."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from ..config import PINECONE_EMBED_MODEL, PINECONE_INDEX, PINECONE_NAMESPACE
from ..gateway import GatewayError, find_connector, gateway_request


def describe(snapshot: dict[str, Any]) -> dict[str, Any]:
    conn = find_connector(snapshot, "pinecone")
    return {"available": bool(conn), "style": "byok", "connector": conn, "index": PINECONE_INDEX}


def _cid(snapshot: dict[str, Any]) -> str:
    conn = find_connector(snapshot, "pinecone")
    if not conn:
        raise GatewayError("Pinecone connector is not attached to this Sprite.")
    return conn["connection_id"]


async def call(snapshot: dict[str, Any], path: str, method: str = "GET", json_body: Any = None) -> Any:
    result = await gateway_request(
        "pinecone",
        _cid(snapshot),
        path.lstrip("/"),
        method=method,
        json_body=json_body,
    )
    return result["body"]


async def ensure_index(snapshot: dict[str, Any], dimension: int = 1024) -> dict[str, Any]:
    """List indexes and try to create ours if missing. Create may be allowed; delete is not."""
    try:
        listing = await call(snapshot, "indexes")
    except GatewayError as exc:
        return {"ok": False, "error": str(exc)}
    names = _index_names(listing)
    if PINECONE_INDEX in names:
        return {"ok": True, "created": False, "indexes": names}
    try:
        await call(
            snapshot,
            "indexes",
            method="POST",
            json_body={
                "name": PINECONE_INDEX,
                "dimension": dimension,
                "metric": "cosine",
                "spec": {"serverless": {"cloud": "aws", "region": "us-east-1"}},
            },
        )
        return {"ok": True, "created": True, "indexes": names + [PINECONE_INDEX]}
    except GatewayError as exc:
        return {
            "ok": False,
            "created": False,
            "indexes": names,
            "error": (
                f"Index {PINECONE_INDEX!r} was not found and could not be created ({exc}). "
                "Create it in the Pinecone console, then retry."
            ),
        }


async def embed(snapshot: dict[str, Any], texts: list[str]) -> list[list[float]] | None:
    payloads = [
        {"path": "embed", "body": {"model": PINECONE_EMBED_MODEL, "inputs": texts, "parameters": {"input_type": "passage"}}},
        {"path": "embed", "body": {"model": PINECONE_EMBED_MODEL, "texts": texts}},
        {"path": "inference/embeddings", "body": {"model": PINECONE_EMBED_MODEL, "inputs": [{"text": t} for t in texts]}},
    ]
    for item in payloads:
        try:
            body = await call(snapshot, item["path"], method="POST", json_body=item["body"])
            vectors = _parse_embeddings(body)
            if vectors:
                return vectors
        except GatewayError:
            continue
    return None


async def upsert_finding(snapshot: dict[str, Any], *, audit_id: str, url: str, finding: dict[str, Any]) -> dict[str, Any]:
    text = _finding_text(url, finding)
    vectors = await embed(snapshot, [text])
    if not vectors:
        return {"ok": False, "error": "Pinecone embeddings were unavailable; stored locally only."}
    vid = _vector_id(audit_id, finding.get("id") or "finding")
    try:
        await call(
            snapshot,
            f"indexes/{PINECONE_INDEX}/vectors/upsert",
            method="POST",
            json_body={
                "namespace": PINECONE_NAMESPACE,
                "vectors": [
                    {
                        "id": vid,
                        "values": vectors[0],
                        "metadata": {
                            "audit_id": audit_id,
                            "url": url,
                            "finding_id": finding.get("id"),
                            "severity": finding.get("severity"),
                            "category": finding.get("category"),
                            "title": (finding.get("title") or "")[:200],
                            "text": text[:800],
                        },
                    }
                ],
            },
        )
        return {"ok": True, "id": vid}
    except GatewayError as exc:
        return {"ok": False, "error": str(exc)}


async def query_similar(snapshot: dict[str, Any], text: str, top_k: int = 6) -> dict[str, Any]:
    vectors = await embed(snapshot, [text])
    if not vectors:
        return {"ok": False, "matches": [], "error": "Pinecone embeddings were unavailable."}
    try:
        body = await call(
            snapshot,
            f"indexes/{PINECONE_INDEX}/query",
            method="POST",
            json_body={
                "namespace": PINECONE_NAMESPACE,
                "vector": vectors[0],
                "topK": top_k,
                "includeMetadata": True,
            },
        )
        matches = body.get("matches") if isinstance(body, dict) else body
        return {"ok": True, "matches": matches or []}
    except GatewayError as exc:
        return {"ok": False, "matches": [], "error": str(exc)}


def _index_names(listing: Any) -> list[str]:
    names: list[str] = []
    if isinstance(listing, dict):
        items = listing.get("indexes") or listing.get("data") or listing.get("items") or []
        for item in items:
            if isinstance(item, dict) and item.get("name"):
                names.append(item["name"])
            elif isinstance(item, str):
                names.append(item)
    elif isinstance(listing, list):
        for item in listing:
            if isinstance(item, dict) and item.get("name"):
                names.append(item["name"])
            elif isinstance(item, str):
                names.append(item)
    return names


def _parse_embeddings(body: Any) -> list[list[float]]:
    if not isinstance(body, dict):
        return []
    data = body.get("data") or body.get("embeddings") or body.get("vectors") or []
    out: list[list[float]] = []
    for item in data:
        if isinstance(item, dict):
            values = item.get("values") or item.get("embedding") or item.get("vector")
            if values:
                out.append(list(values))
        elif isinstance(item, list):
            out.append(item)
    return out


def _finding_text(url: str, finding: dict[str, Any]) -> str:
    parts = [
        f"url: {url}",
        f"id: {finding.get('id')}",
        f"severity: {finding.get('severity')}",
        f"category: {finding.get('category')}",
        finding.get("title") or "",
        finding.get("detail") or "",
        finding.get("evidence") or "",
    ]
    return "\n".join(p for p in parts if p)


def _vector_id(audit_id: str, finding_id: str) -> str:
    raw = f"{audit_id}:{finding_id}"
    digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", finding_id)[:40]
    return f"sd-{safe}-{digest}"
