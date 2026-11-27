"""SiteDoctor FastAPI app — dashboard + JSON API, default port 8080 for Sprites."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, agent, db, gateway, scheduler
from .auditor import normalize_url
from .config import APP_NAME, PORT, ROOT, inside_sprite
from .reports import audit_markdown
from .secrets_proof import build_proof

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("sitedoctor")
STATIC = ROOT / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    scheduler.start(agent.perform_audit)
    log.info("SiteDoctor %s listening (sprite=%s, port default %s)", __version__, inside_sprite(), PORT)
    yield
    scheduler.stop()


app = FastAPI(
    title=APP_NAME,
    version=__version__,
    description="Zero-keys personal website guardian agent for Fly.io Sprites / Hacksgiving 2026.",
    lifespan=lifespan,
)


class AuditRequest(BaseModel):
    url: str


class SiteRequest(BaseModel):
    url: str
    label: str | None = None
    interval_minutes: int = Field(default=1440, ge=5, le=10080)
    enabled: bool = True


class ChatRequest(BaseModel):
    message: str
    audit_id: str | None = None


class GithubDraftRequest(BaseModel):
    audit_id: str
    repo: str
    kind: str = Field(default="issue", pattern="^(issue|pr)$")


class BoxDraftRequest(BaseModel):
    audit_id: str


class ExecuteDraftRequest(BaseModel):
    approved: bool = False


class FlyWatchRequest(BaseModel):
    urls: list[str] | None = None
    names: list[str] | None = None
    interval_minutes: int = Field(default=1440, ge=5, le=10080)
    org_slug: str | None = None


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "app": APP_NAME,
        "version": __version__,
        "inside_sprite": inside_sprite(),
        "watchdog": scheduler.status(),
    }


@app.get("/api/connectors")
async def api_connectors() -> dict[str, Any]:
    return await agent.connectors_snapshot()


@app.get("/api/proof")
async def api_proof() -> dict[str, Any]:
    return build_proof()


@app.get("/api/gateway-logs")
async def api_gateway_logs(limit: int = Query(default=80, ge=1, le=200)) -> dict[str, Any]:
    return {"live": gateway.live_logs(limit), "persisted": db.list_gateway_events(limit)}


@app.post("/api/audit")
async def api_audit(req: AuditRequest) -> dict[str, Any]:
    try:
        url = normalize_url(req.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit = await agent.perform_audit(url, source="manual")
    return audit


@app.get("/api/audits")
async def api_list_audits(url: str | None = None, limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    return {"audits": db.list_audits(url=url, limit=limit)}


@app.get("/api/audits/{audit_id}")
async def api_get_audit(audit_id: str) -> dict[str, Any]:
    audit = db.get_audit(audit_id)
    if not audit:
        raise HTTPException(404, "Audit not found")
    return audit


@app.get("/api/audits/{audit_id}/report.md")
async def api_audit_report(audit_id: str) -> PlainTextResponse:
    audit = db.get_audit(audit_id)
    if not audit:
        raise HTTPException(404, "Audit not found")
    md = audit_markdown(
        audit,
        diff=(audit.get("meta") or {}).get("diff"),
        analysis=(audit.get("meta") or {}).get("analysis"),
    )
    return PlainTextResponse(md, media_type="text/markdown")


@app.get("/api/sites")
async def api_list_sites() -> dict[str, Any]:
    return {"sites": db.list_sites(), "watchdog": scheduler.status()}


@app.post("/api/sites")
async def api_add_site(req: SiteRequest) -> dict[str, Any]:
    try:
        url = normalize_url(req.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    site = db.upsert_site(url, req.label, req.interval_minutes, req.enabled)
    return site


@app.delete("/api/sites/{site_id}")
async def api_delete_site(site_id: str) -> dict[str, Any]:
    if not db.delete_site(site_id):
        raise HTTPException(404, "Site not found")
    return {"ok": True}


@app.post("/api/sites/{site_id}/run")
async def api_run_site(site_id: str) -> dict[str, Any]:
    site = db.get_site(site_id)
    if not site:
        raise HTTPException(404, "Site not found")
    audit = await agent.perform_audit(site["url"], site_id=site_id, source="watchdog-manual")
    return audit


@app.get("/api/watchdog")
async def api_watchdog() -> dict[str, Any]:
    return scheduler.status()


@app.get("/api/fly/apps")
async def api_fly_apps(org_slug: str | None = None) -> dict[str, Any]:
    """Discover Fly.io Machines apps through the Sprites custom_api gateway."""
    result = await agent.discover_fly_apps(org_slug=org_slug)
    # 200 even on connector errors so the dashboard can render a clear message.
    return result


@app.post("/api/fly/apps/watch")
async def api_fly_apps_watch(req: FlyWatchRequest) -> dict[str, Any]:
    result = await agent.discover_fly_apps(org_slug=req.org_slug)
    apps = result.get("apps") or []
    selected: list[dict] = []
    if req.urls:
        want = {u.rstrip("/") for u in req.urls}
        selected = [a for a in apps if a.get("url") in want]
        # Allow adding a URL even if discovery failed, as long as it looks like fly.dev
        have = {a.get("url") for a in selected}
        for url in req.urls:
            if url.rstrip("/") in have:
                continue
            if ".fly.dev" in url or url.startswith("http"):
                from urllib.parse import urlparse
                from .auditor import normalize_url
                try:
                    normalized = normalize_url(url)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                selected.append({"name": urlparse(normalized).hostname, "url": normalized})
    elif req.names:
        want = {n.lower() for n in req.names}
        selected = [a for a in apps if (a.get("name") or "").lower() in want]
    else:
        selected = apps
    if not selected:
        raise HTTPException(400, "No Fly.io apps selected to watch.")
    watched = agent.watch_fly_apps(selected, req.interval_minutes)
    return {"ok": True, "watched": watched, "count": len(watched), "discovery": result}


@app.post("/api/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    if not req.message.strip():
        raise HTTPException(400, "Message is required")
    return await agent.chat(req.message.strip(), req.audit_id)


@app.get("/api/chat")
async def api_chat_history() -> dict[str, Any]:
    return {"messages": db.list_chat(100)}


@app.get("/api/memory/search")
async def api_memory_search(q: str = Query(..., min_length=2)) -> dict[str, Any]:
    snapshot = await agent.connectors_snapshot()
    local = db.search_findings(q)
    pine = None
    if snapshot["capabilities"]["pinecone"]["available"]:
        from .connectors import pinecone as pinecone_mod

        pine = await pinecone_mod.query_similar(snapshot, q)
    return {"query": q, "local": local, "pinecone": pine}


@app.post("/api/github/draft")
async def api_github_draft(req: GithubDraftRequest) -> dict[str, Any]:
    snapshot = await agent.connectors_snapshot()
    message = f"draft a {'pull request' if req.kind == 'pr' else 'issue'} on {req.repo}"
    draft = await agent.draft_github_action(message, req.audit_id, snapshot)
    if draft.get("error"):
        raise HTTPException(400, draft["error"])
    return draft


@app.post("/api/box/draft")
async def api_box_draft(req: BoxDraftRequest) -> dict[str, Any]:
    snapshot = await agent.connectors_snapshot()
    draft = await agent.draft_box_archive(req.audit_id, snapshot)
    if draft.get("error"):
        raise HTTPException(400, draft["error"])
    return draft


@app.get("/api/drafts")
async def api_list_drafts() -> dict[str, Any]:
    return {"drafts": db.list_drafts(30)}


@app.post("/api/drafts/{draft_id}/execute")
async def api_execute_draft(draft_id: str, req: ExecuteDraftRequest) -> dict[str, Any]:
    result = await agent.execute_draft(draft_id, approved=req.approved)
    if not result.get("ok") and result.get("error") in {"Draft not found."}:
        raise HTTPException(404, result["error"])
    return result


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
