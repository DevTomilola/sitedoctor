"""Autonomous watchdog — re-audits watched sites on a schedule."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from . import db

log = logging.getLogger("sitedoctor.watchdog")

_task: asyncio.Task | None = None
_run_audit: Callable[..., Awaitable[dict]] | None = None
_tick_seconds = 30


def start(run_audit: Callable[..., Awaitable[dict]], tick_seconds: int = 30) -> None:
    global _task, _run_audit, _tick_seconds
    _run_audit = run_audit
    _tick_seconds = tick_seconds
    if _task and not _task.done():
        return
    _task = asyncio.create_task(_loop(), name="sitedoctor-watchdog")


def stop() -> None:
    global _task
    if _task and not _task.done():
        _task.cancel()
    _task = None


def status() -> dict:
    sites = db.list_sites()
    enabled = [s for s in sites if s.get("enabled")]
    return {
        "running": bool(_task and not _task.done()),
        "watched": len(enabled),
        "sites": enabled,
        "tick_seconds": _tick_seconds,
    }


async def _loop() -> None:
    log.info("watchdog started")
    while True:
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("watchdog tick failed")
        await asyncio.sleep(_tick_seconds)


async def _tick() -> None:
    if _run_audit is None:
        return
    now = time.time()
    for site in db.list_sites():
        if not site.get("enabled"):
            continue
        interval = max(5, int(site.get("interval_minutes") or 1440)) * 60
        last = site.get("last_run_at") or 0
        if last and (now - last) < interval:
            continue
        log.info("watchdog auditing %s", site["url"])
        try:
            await _run_audit(site["url"], site_id=site["id"], source="watchdog")
        except Exception:
            log.exception("watchdog audit failed for %s", site["url"])
