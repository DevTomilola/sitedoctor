"""SQLite persistence on the Sprite's local filesystem."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from .config import DB_PATH

_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sites (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL UNIQUE,
                label TEXT,
                interval_minutes INTEGER NOT NULL DEFAULT 1440,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_audit_id TEXT,
                last_run_at REAL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audits (
                id TEXT PRIMARY KEY,
                site_id TEXT,
                url TEXT NOT NULL,
                started_at REAL NOT NULL,
                finished_at REAL,
                score INTEGER,
                status TEXT NOT NULL,
                summary TEXT,
                findings_json TEXT NOT NULL,
                meta_json TEXT,
                error TEXT,
                FOREIGN KEY(site_id) REFERENCES sites(id)
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                audit_id TEXT,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS action_drafts (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                result_json TEXT,
                created_at REAL NOT NULL,
                decided_at REAL
            );

            CREATE TABLE IF NOT EXISTS gateway_events (
                id TEXT PRIMARY KEY,
                ts REAL NOT NULL,
                provider TEXT,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status INTEGER,
                duration_ms INTEGER,
                ok INTEGER,
                error TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_audits_url ON audits(url, started_at DESC);
            CREATE INDEX IF NOT EXISTS idx_audits_site ON audits(site_id, started_at DESC);
            """
        )


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:16]
    return f"{prefix}_{raw}" if prefix else raw


def upsert_site(url: str, label: str | None, interval_minutes: int, enabled: bool = True) -> dict[str, Any]:
    now = time.time()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM sites WHERE url = ?", (url,)).fetchone()
        if row:
            conn.execute(
                """UPDATE sites SET label=?, interval_minutes=?, enabled=? WHERE id=?""",
                (label or row["label"], interval_minutes, int(enabled), row["id"]),
            )
            site_id = row["id"]
        else:
            site_id = new_id("site")
            conn.execute(
                """INSERT INTO sites (id, url, label, interval_minutes, enabled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (site_id, url, label, interval_minutes, int(enabled), now),
            )
        row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
        return dict(row)


def list_sites() -> list[dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM sites ORDER BY created_at DESC")]


def get_site(site_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
        return dict(row) if row else None


def delete_site(site_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM sites WHERE id = ?", (site_id,))
        return cur.rowcount > 0


def mark_site_ran(site_id: str, audit_id: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE sites SET last_audit_id=?, last_run_at=? WHERE id=?",
            (audit_id, time.time(), site_id),
        )


def insert_audit(audit: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO audits
               (id, site_id, url, started_at, finished_at, score, status, summary, findings_json, meta_json, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                audit["id"],
                audit.get("site_id"),
                audit["url"],
                audit["started_at"],
                audit.get("finished_at"),
                audit.get("score"),
                audit["status"],
                audit.get("summary"),
                json.dumps(audit.get("findings") or []),
                json.dumps(audit.get("meta") or {}),
                audit.get("error"),
            ),
        )
    return get_audit(audit["id"])  # type: ignore[return-value]


def update_audit(audit_id: str, **fields: Any) -> None:
    if "findings" in fields:
        fields["findings_json"] = json.dumps(fields.pop("findings"))
    if "meta" in fields:
        fields["meta_json"] = json.dumps(fields.pop("meta"))
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    with get_conn() as conn:
        conn.execute(f"UPDATE audits SET {sets} WHERE id=?", (*fields.values(), audit_id))


def get_audit(audit_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM audits WHERE id = ?", (audit_id,)).fetchone()
    return _decode_audit(row) if row else None


def list_audits(url: str | None = None, limit: int = 40) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if url:
            rows = conn.execute(
                "SELECT * FROM audits WHERE url = ? ORDER BY started_at DESC LIMIT ?",
                (url, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audits ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_decode_audit(r) for r in rows]


def previous_audit(url: str, before_id: str) -> dict[str, Any] | None:
    current = get_audit(before_id)
    if not current:
        return None
    with get_conn() as conn:
        row = conn.execute(
            """SELECT * FROM audits
               WHERE url = ? AND id != ? AND started_at < ? AND status = 'complete'
               ORDER BY started_at DESC LIMIT 1""",
            (url, before_id, current["started_at"]),
        ).fetchone()
    return _decode_audit(row) if row else None


def add_chat(role: str, content: str, audit_id: str | None = None) -> dict[str, Any]:
    msg = {
        "id": new_id("msg"),
        "role": role,
        "content": content,
        "audit_id": audit_id,
        "created_at": time.time(),
    }
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO chat_messages (id, role, content, audit_id, created_at) VALUES (?,?,?,?,?)",
            (msg["id"], msg["role"], msg["content"], msg["audit_id"], msg["created_at"]),
        )
    return msg


def list_chat(limit: int = 80) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM chat_messages ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def save_draft(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    draft = {
        "id": new_id("draft"),
        "kind": kind,
        "status": "pending",
        "payload": payload,
        "result": None,
        "created_at": time.time(),
        "decided_at": None,
    }
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO action_drafts (id, kind, status, payload_json, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (draft["id"], kind, "pending", json.dumps(payload), draft["created_at"]),
        )
    return draft


def get_draft(draft_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM action_drafts WHERE id = ?", (draft_id,)).fetchone()
    return _decode_draft(row) if row else None


def list_drafts(limit: int = 20) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM action_drafts ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_decode_draft(r) for r in rows]


def update_draft(draft_id: str, status: str, result: dict[str, Any] | None = None) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE action_drafts SET status=?, result_json=?, decided_at=? WHERE id=?",
            (status, json.dumps(result) if result is not None else None, time.time(), draft_id),
        )


def log_gateway_event(event: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO gateway_events
               (id, ts, provider, method, path, status, duration_ms, ok, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id("gw"),
                event.get("ts", time.time()),
                event.get("provider"),
                event["method"],
                event["path"],
                event.get("status"),
                event.get("duration_ms"),
                int(bool(event.get("ok"))),
                event.get("error"),
            ),
        )


def list_gateway_events(limit: int = 80) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM gateway_events ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def search_findings(query: str, limit: int = 12) -> list[dict[str, Any]]:
    q = f"%{query.lower()}%"
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT id, url, started_at, score, summary, findings_json
               FROM audits WHERE status='complete'
               AND (lower(summary) LIKE ? OR lower(findings_json) LIKE ? OR lower(url) LIKE ?)
               ORDER BY started_at DESC LIMIT ?""",
            (q, q, q, limit),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["findings"] = json.loads(item.pop("findings_json") or "[]")
        out.append(item)
    return out


def _decode_audit(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["findings"] = json.loads(item.pop("findings_json") or "[]")
    item["meta"] = json.loads(item.pop("meta_json") or "{}")
    return item


def _decode_draft(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["payload"] = json.loads(item.pop("payload_json") or "{}")
    raw = item.pop("result_json")
    item["result"] = json.loads(raw) if raw else None
    return item
