"""SiteDoctor agent — audits, diffs, chat, and approved connector actions."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

from . import db, gateway
from .auditor import diff_audits, run_audit
from .connectors import box, fly_machines, github, llm, pinecone
from .reports import audit_markdown, issue_body

SYSTEM_PROMPT = """You are SiteDoctor, a personal website guardian agent that runs on a Fly.io Sprite.
You audit websites (HTTP, TLS, security headers, broken links, SEO, Open Graph, robots/sitemaps, accessibility),
explain root causes in plain English, and draft concrete fixes.

Important operating rules:
- You never hold provider API keys. GitHub, OpenRouter/Ollama, Pinecone, Box, and the Fly.io Machines custom_api connector are called only through the Sprites Connector Gateway.
- You must not claim you already opened a GitHub issue/PR or uploaded to Box unless the user approved a draft and the tool result is in the context.
- Prefer short, specific, actionable advice (exact headers, HTML tags, or config snippets).
- When comparing audits, highlight regressions first.
"""


async def connectors_snapshot() -> dict[str, Any]:
    listed = await gateway.list_connectors()
    listed["capabilities"] = {
        "llm": llm.describe(listed),
        "github": github.describe(listed),
        "pinecone": pinecone.describe(listed),
        "box": box.describe(listed),
        "fly_machines": fly_machines.describe(listed),
    }
    return listed


async def perform_audit(url: str, site_id: str | None = None, source: str = "manual") -> dict[str, Any]:
    if not site_id:
        existing = next((s for s in db.list_sites() if s["url"] == url), None)
        if existing:
            site_id = existing["id"]
    audit_id = db.new_id("aud")
    started = time.time()
    record = {
        "id": audit_id,
        "site_id": site_id,
        "url": url,
        "started_at": started,
        "status": "running",
        "findings": [],
        "meta": {"source": source},
    }
    db.insert_audit(record)
    try:
        result = await run_audit(url)
        previous = db.previous_audit(result["url"], audit_id)
        current = {
            "id": audit_id,
            "url": result["url"],
            "score": result["score"],
            "findings": result["findings"],
            "started_at": started,
        }
        diff = diff_audits(previous, current)
        meta = result["meta"]
        meta["source"] = source
        meta["diff"] = diff
        db.update_audit(
            audit_id,
            finished_at=time.time(),
            score=result["score"],
            status="complete",
            summary=result["summary"],
            findings=result["findings"],
            meta=meta,
            error=None,
        )
        if site_id:
            db.mark_site_ran(site_id, audit_id)
        audit = db.get_audit(audit_id)
        assert audit
        # Fire-and-forget memory + analysis when connectors exist
        try:
            await _enrich(audit)
            audit = db.get_audit(audit_id) or audit
        except Exception:
            pass
        return audit
    except Exception as exc:
        db.update_audit(audit_id, finished_at=time.time(), status="error", error=str(exc))
        raise


async def _enrich(audit: dict[str, Any]) -> None:
    snapshot = await connectors_snapshot()
    caps = snapshot["capabilities"]
    analysis = None
    if caps["llm"]["available"]:
        analysis = await analyze_audit(snapshot, audit)
        if analysis.get("ok") and analysis.get("text"):
            meta = audit.get("meta") or {}
            meta["analysis"] = analysis["text"]
            meta["analysis_provider"] = analysis.get("provider")
            if analysis.get("model"):
                meta["analysis_model"] = analysis["model"]
            db.update_audit(audit["id"], meta=meta)
            audit["meta"] = meta
    if caps["pinecone"]["available"]:
        problems = [f for f in audit.get("findings") or [] if f.get("severity") in {"critical", "warn"}]
        stored = 0
        await pinecone.ensure_index(snapshot)
        for finding in problems[:12]:
            res = await pinecone.upsert_finding(
                snapshot, audit_id=audit["id"], url=audit["url"], finding=finding
            )
            if res.get("ok"):
                stored += 1
        meta = audit.get("meta") or {}
        meta["pinecone_upserts"] = stored
        db.update_audit(audit["id"], meta=meta)


async def analyze_audit(snapshot: dict[str, Any], audit: dict[str, Any]) -> dict[str, Any]:
    diff = (audit.get("meta") or {}).get("diff") or {}
    problems = [f for f in audit.get("findings") or [] if f.get("severity") in {"critical", "warn", "info"}]
    brief = []
    for f in problems[:25]:
        brief.append(f"- [{f['severity']}] {f['id']}: {f['title']} — {f.get('detail')}")
        if f.get("remediation"):
            brief.append(f"  suggested: {f['remediation']}")
    user = (
        f"Audit of {audit['url']} scored {audit.get('score')}/100.\n"
        f"Summary: {audit.get('summary')}\n"
    )
    if diff.get("has_previous"):
        user += (
            f"Diff vs previous audit {diff.get('previous_id')}: score delta {diff.get('score_delta')}, "
            f"{len(diff.get('regressed') or [])} regressions, {len(diff.get('new') or [])} new, "
            f"{len(diff.get('resolved') or [])} resolved.\n"
        )
        if diff.get("regressed"):
            user += "Regressions:\n" + "\n".join(
                f"- {item['to']['title']}" for item in diff["regressed"] if item.get("to")
            ) + "\n"
    user += "Findings:\n" + "\n".join(brief)
    user += (
        "\n\nWrite: (1) a 3–6 sentence diagnosis a busy founder can use, "
        "(2) a prioritized fix list with exact headers/tags/config, "
        "(3) if this looks like a regression, say so clearly."
    )
    return await llm.complete(
        snapshot,
        [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
    )


async def chat(message: str, audit_id: str | None = None) -> dict[str, Any]:
    db.add_chat("user", message, audit_id)
    snapshot = await connectors_snapshot()
    action, reply, extras = await _maybe_command(message, audit_id, snapshot)
    if reply is None:
        reply, extras = await _llm_or_fallback(message, audit_id, snapshot)
    assistant = db.add_chat("assistant", reply, extras.get("audit_id") or audit_id)
    return {"message": assistant, "action": action, "extras": extras, "connectors": snapshot["capabilities"]}


async def _maybe_command(
    message: str, audit_id: str | None, snapshot: dict[str, Any]
) -> tuple[str | None, str | None, dict[str, Any]]:
    text = message.strip()
    lower = text.lower()
    extras: dict[str, Any] = {}

    url = _extract_url(text)
    watch = re.search(r"\b(watch|monitor|schedule)\b", lower)
    interval = _parse_interval(lower)

    if re.search(r"\b(unwatch|stop watching|remove watch)\b", lower) and url:
        sites = [s for s in db.list_sites() if s["url"] == url or url in s["url"]]
        if not sites:
            return "unwatch", f"I wasn't watching {url} yet.", extras
        db.delete_site(sites[0]["id"])
        return "unwatch", f"Removed {sites[0]['url']} from the watchdog.", extras

    if watch and url:
        site = db.upsert_site(url, label=urlparse(url).netloc, interval_minutes=interval, enabled=True)
        extras["site"] = site
        return (
            "watch",
            f"Watching {site['url']} every {site['interval_minutes']} minutes. "
            f"I'll re-audit it on that schedule and flag regressions. Want me to run the first audit now?",
            extras,
        )

    if re.search(r"\b(audit|scan|check|inspect)\b", lower) and url:
        audit = await perform_audit(url, source="chat")
        extras["audit_id"] = audit["id"]
        extras["audit"] = _public_audit(audit)
        return "audit", _audit_reply(audit), extras

    if re.search(r"\b(have we seen|seen this before|similar finding|history of)\b", lower):
        reply = await _recall(text, audit_id, snapshot)
        return "recall", reply, extras

    if re.search(r"\b(open|draft|create)\b.*\b(issue|pull request|pr)\b", lower) or lower.startswith("github "):
        draft = await draft_github_action(text, audit_id, snapshot)
        extras["draft"] = draft
        if draft.get("error"):
            return "github_draft", draft["error"], extras
        return (
            "github_draft",
            "I prepared a GitHub "
            + draft["kind"]
            + f" for `{draft['payload']['repo']}` titled “{draft['payload']['title']}”. "
            "It will not be opened until you click Approve in the dashboard — SiteDoctor never ships a PR unattended.",
            extras,
        )

    if re.search(r"\b(archive|upload|save).*\bbox\b", lower) or "archive this report" in lower:
        draft = await draft_box_archive(audit_id, snapshot)
        extras["draft"] = draft
        if draft.get("error"):
            return "box_draft", draft["error"], extras
        return (
            "box_draft",
            f"I prepared a Box upload of `{draft['payload']['filename']}` into the “SiteDoctor Reports” folder. "
            "Approve it in the dashboard to send the file — no Box token lives on this Sprite.",
            extras,
        )

    if re.search(r"\b(discover|list|find|show)\b.*\bfly(\s*\.?\s*io)?(\s+machines?)?\b.*\bapps?\b", lower) or "discover fly apps" in lower or "list fly apps" in lower:
        result = await discover_fly_apps(snapshot)
        extras["fly_apps"] = result
        if not result.get("ok"):
            return "discover_fly_apps", result.get("error") or "Could not list Fly.io apps.", extras
        apps = result.get("apps") or []
        if not apps:
            return (
                "discover_fly_apps",
                f"The Fly.io Machines connector responded OK for org `{result.get('org_slug')}`, but no apps were returned. "
                "There may not be any Machines apps in this org yet.",
                extras,
            )
        lines = [
            f"Found {len(apps)} Fly.io app(s) in `{result.get('org_slug')}` via the Sprites gateway (no Authorization header, no token on disk):",
            "",
        ]
        for app in apps:
            lines.append(f"- {app['name']}: {app['url']}" + (f" ({app['status']})" if app.get("status") else ""))
        lines.append("")
        lines.append("Click Watch next to any app in the dashboard, or say `watch all fly apps` to add every `.fly.dev` URL to the watchdog.")
        return "discover_fly_apps", "\n".join(lines), extras

    if re.search(r"\bwatch all fly(\s*\.?\s*io)? apps\b", lower):
        result = await discover_fly_apps(snapshot)
        extras["fly_apps"] = result
        if not result.get("ok"):
            return "watch_fly_apps", result.get("error") or "Could not list Fly.io apps.", extras
        watched = watch_fly_apps(result.get("apps") or [], interval)
        extras["watched"] = watched
        if not watched:
            return "watch_fly_apps", "No Fly.io apps to watch.", extras
        names = ", ".join(s["url"] for s in watched)
        return "watch_fly_apps", f"Added {len(watched)} Fly.io app(s) to the watchdog: {names}", extras

    if re.search(r"\b(connectors?|what('?s| is) (attached|connected)|zero keys|proof)\b", lower):
        return "status", _status_reply(snapshot), extras

    return None, None, extras


async def _llm_or_fallback(
    message: str, audit_id: str | None, snapshot: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    extras: dict[str, Any] = {}
    audit = db.get_audit(audit_id) if audit_id else None
    if not audit:
        recent = db.list_audits(limit=1)
        audit = recent[0] if recent else None
    if snapshot["capabilities"]["llm"]["available"]:
        ctx = SYSTEM_PROMPT
        if audit:
            ctx += "\n\nLatest audit context:\n" + audit_markdown(
                audit, diff=(audit.get("meta") or {}).get("diff"), analysis=(audit.get("meta") or {}).get("analysis")
            )[:6000]
        history = db.list_chat(12)
        messages = [{"role": "system", "content": ctx}]
        for m in history[-10:]:
            if m["role"] in {"user", "assistant"}:
                messages.append({"role": m["role"], "content": m["content"]})
        messages.append({"role": "user", "content": message})
        result = await llm.complete(snapshot, messages)
        if result.get("ok") and result.get("text"):
            extras["provider"] = result.get("provider")
            return result["text"], extras
        fallback = f"The LLM connector returned an error: {result.get('error')}\n\nFalling back to local reasoning.\n\n"
        return fallback + _local_reply(message, audit, snapshot), extras
    return _local_reply(message, audit, snapshot), extras


def _local_reply(message: str, audit: dict[str, Any] | None, snapshot: dict[str, Any]) -> str:
    if audit:
        problems = [f for f in audit.get("findings") or [] if f["severity"] in {"critical", "warn"}]
        llm_on = bool((snapshot.get("capabilities") or {}).get("llm", {}).get("available"))
        if llm_on:
            intro = (
                f"I'll reason from the last audit of {audit['url']} "
                f"(score {audit.get('score')}/100) until the LLM call succeeds."
            )
        else:
            intro = (
                f"I don't have an LLM connector attached yet, so I'll reason from the last audit of "
                f"{audit['url']} (score {audit.get('score')}/100)."
            )
        lines = [intro, audit.get("summary") or ""]
        if problems:
            lines.append("Top issues:")
            for f in problems[:8]:
                lines.append(f"- {f['title']}: {f.get('remediation') or f.get('detail')}")
        else:
            lines.append("No critical or warning findings on that audit.")
        if not llm_on:
            lines.append(
                "Attach Ollama Cloud (or OpenRouter) and grant this Sprite access for a full written diagnosis and code-level fixes."
            )
        return "\n".join(lines)
    return (
        "I'm SiteDoctor. Give me a URL with `audit https://example.com`, or `watch https://example.com daily` "
        "to put it on the watchdog, or `discover fly apps` to list Machines apps through the Sprites gateway. "
        "I can also draft a GitHub issue/PR or archive a report to Box once those "
        "connectors are attached — and I will always wait for your Approve click before writing anything back."
        f"\n\n{_status_reply(snapshot)}"
    )


def _audit_reply(audit: dict[str, Any]) -> str:
    problems = [f for f in audit.get("findings") or [] if f["severity"] in {"critical", "warn"}]
    lines = [
        f"Audit complete for {audit['url']}: **{audit.get('score')}/100**.",
        audit.get("summary") or "",
    ]
    analysis = (audit.get("meta") or {}).get("analysis")
    if analysis:
        lines += ["", analysis]
    elif problems:
        lines.append("Highest-priority findings:")
        for f in problems[:8]:
            lines.append(f"- **{f['title']}** — {f.get('remediation') or f.get('detail')}")
    diff = (audit.get("meta") or {}).get("diff") or {}
    if diff.get("has_previous") and diff.get("regressed"):
        lines.append(f"⚠️ {len(diff['regressed'])} regression(s) since the previous audit.")
    return "\n".join(lines)


def _status_reply(snapshot: dict[str, Any]) -> str:
    caps = snapshot.get("capabilities") or {}
    bits = []
    for name, label in (
        ("llm", "LLM (Ollama Cloud / OpenRouter)"),
        ("github", "GitHub"),
        ("pinecone", "Pinecone"),
        ("box", "Box"),
        ("fly_machines", "Fly.io Machines"),
    ):
        cap = caps.get(name) or {}
        bits.append(f"- {label}: {'attached' if cap.get('available') else 'not attached yet'}")
    where = "inside a Fly.io Sprite" if snapshot.get("inside_sprite") else "in local preview (gateway list returns 401 until deployed on a Sprite)"
    return "Connector status (" + where + "):\n" + "\n".join(bits)


async def _recall(message: str, audit_id: str | None, snapshot: dict[str, Any]) -> str:
    audit = db.get_audit(audit_id) if audit_id else None
    query = message
    if audit:
        problems = [f["title"] for f in audit.get("findings") or [] if f["severity"] in {"critical", "warn"}]
        query = f"{audit['url']} " + " ".join(problems) + " " + message
    local = db.search_findings(re.sub(r"\b(have we seen|seen this before|similar|history)\b", "", query, flags=re.I).strip() or query)
    lines = ["Local SQLite memory:"]
    if not local:
        lines.append("- No similar audits stored yet.")
    for item in local[:5]:
        lines.append(f"- {item['url']} (score {item.get('score')}, audit {item['id']}): {item.get('summary')}")
    if snapshot["capabilities"]["pinecone"]["available"]:
        result = await pinecone.query_similar(snapshot, query)
        lines.append("")
        if result.get("ok"):
            lines.append("Pinecone semantic recall:")
            matches = result.get("matches") or []
            if not matches:
                lines.append("- No vector matches yet. I'll keep upserting warning/critical findings after each audit.")
            for m in matches[:5]:
                md = m.get("metadata") or {}
                lines.append(
                    f"- {md.get('url')} / {md.get('title')} ({md.get('severity')}, score {m.get('score')})"
                )
        else:
            lines.append(f"Pinecone query did not succeed: {result.get('error')}")
    else:
        lines.append("\nPinecone is not attached, so recall is keyword search against the Sprite's SQLite file only.")
    return "\n".join(lines)


async def draft_github_action(message: str, audit_id: str | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    if not snapshot["capabilities"]["github"]["available"]:
        return {"error": "GitHub connector is not attached. Add the GitHub OAuth connector, grant this Sprite access, then retry."}
    audit = db.get_audit(audit_id) if audit_id else (db.list_audits(limit=1) or [None])[0]
    if not audit:
        return {"error": "Run an audit first, then ask me to open an issue or PR."}
    repo = _extract_repo(message)
    if not repo:
        return {"error": "Tell me the repository as `owner/name` (for example: `open an issue on acme/website`)."}
    kind = "pr" if re.search(r"\b(pr|pull request)\b", message, re.I) else "issue"
    analysis = (audit.get("meta") or {}).get("analysis")
    title = f"SiteDoctor demo audit: {audit.get('score')}/100 on {urlparse(audit['url']).netloc}"
    if kind == "issue":
        payload = {
            "repo": repo,
            "kind": "issue",
            "title": title,
            "body": issue_body(audit, analysis),
            "audit_id": audit["id"],
        }
    else:
        md = audit_markdown(audit, diff=(audit.get("meta") or {}).get("diff"), analysis=analysis)
        host = urlparse(audit["url"]).netloc.replace(":", "_")
        file_path = f"sitedoctor/fixes/{host}.md"
        payload = {
            "repo": repo,
            "kind": "pr",
            "title": title,
            "body": issue_body(audit, analysis) + f"\n\nThis PR adds a SiteDoctor report at `{file_path}` plus a concrete fix checklist.",
            "branch": f"sitedoctor/{audit['id'][:10]}",
            "file_path": file_path,
            "file_content": md,
            "commit_message": f"Add SiteDoctor audit report for {audit['url']}",
            "audit_id": audit["id"],
        }
    draft = db.save_draft("github_" + kind, payload)
    return draft


async def draft_box_archive(audit_id: str | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    if not snapshot["capabilities"]["box"]["available"]:
        return {"error": "Box connector is not attached. Add the Box OAuth connector and grant this Sprite access."}
    audit = db.get_audit(audit_id) if audit_id else (db.list_audits(limit=1) or [None])[0]
    if not audit:
        return {"error": "Run an audit first, then ask me to archive the report to Box."}
    md = audit_markdown(audit, diff=(audit.get("meta") or {}).get("diff"), analysis=(audit.get("meta") or {}).get("analysis"))
    host = urlparse(audit["url"]).netloc.replace(":", "_")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(audit.get("started_at") or time.time()))
    payload = {
        "audit_id": audit["id"],
        "filename": f"sitedoctor-{host}-{stamp}.md",
        "content": md,
    }
    return db.save_draft("box_archive", payload)


async def execute_draft(draft_id: str, approved: bool) -> dict[str, Any]:
    draft = db.get_draft(draft_id)
    if not draft:
        return {"ok": False, "error": "Draft not found."}
    if draft["status"] != "pending":
        return {"ok": False, "error": f"Draft already {draft['status']}.", "draft": draft}
    if not approved:
        db.update_draft(draft_id, "rejected", {"reason": "user rejected"})
        return {"ok": True, "status": "rejected", "draft": db.get_draft(draft_id)}
    snapshot = await connectors_snapshot()
    payload = draft["payload"]
    try:
        if draft["kind"] == "github_issue":
            result = await github.create_issue(snapshot, payload["repo"], payload["title"], payload["body"])
        elif draft["kind"] == "github_pr":
            result = await github.create_pull_request(
                snapshot,
                payload["repo"],
                title=payload["title"],
                body=payload["body"],
                branch=payload["branch"],
                file_path=payload["file_path"],
                file_content=payload["file_content"],
                commit_message=payload["commit_message"],
            )
        elif draft["kind"] == "box_archive":
            folder = await box.ensure_folder(snapshot)
            if not folder.get("ok"):
                raise RuntimeError(folder.get("error") or "Could not ensure Box folder")
            result = await box.upload_report(
                snapshot,
                folder_id=folder["folder_id"],
                filename=payload["filename"],
                content=payload["content"],
            )
            if not result.get("ok"):
                raise RuntimeError(result.get("error") or "Box upload failed")
            result["folder_id"] = folder["folder_id"]
        else:
            return {"ok": False, "error": f"Unknown draft kind {draft['kind']}"}
        db.update_draft(draft_id, "executed", result)
        return {"ok": True, "status": "executed", "result": result, "draft": db.get_draft(draft_id)}
    except Exception as exc:
        db.update_draft(draft_id, "failed", {"error": str(exc)})
        return {"ok": False, "error": str(exc), "draft": db.get_draft(draft_id)}



async def discover_fly_apps(snapshot: dict[str, Any] | None = None, org_slug: str | None = None) -> dict[str, Any]:
    snap = snapshot or await connectors_snapshot()
    if not snap["capabilities"]["fly_machines"]["available"] and not (snap.get("connected")):
        # Still try the configured connection id — the gateway call is the source of truth.
        pass
    return await fly_machines.list_apps(snap, org_slug=org_slug)


def watch_fly_apps(apps: list[dict[str, Any]], interval_minutes: int = 1440) -> list[dict[str, Any]]:
    watched: list[dict[str, Any]] = []
    for app in apps:
        url = (app or {}).get("url")
        if not url:
            continue
        site = db.upsert_site(url, label=app.get("name") or urlparse(url).netloc, interval_minutes=interval_minutes, enabled=True)
        watched.append(site)
    return watched


def _public_audit(audit: dict[str, Any]) -> dict[str, Any]:
    return audit


def _extract_url(text: str) -> str | None:
    match = re.search(r"https?://[^\s)>]+", text, re.I)
    if match:
        from .auditor import normalize_url

        return normalize_url(match.group(0).rstrip(".,;"))
    match = re.search(r"\b([a-z0-9][a-z0-9.-]+\.[a-z]{2,})(/[^\s]*)?", text, re.I)
    if match and not re.search(r"\b(github\.com)\b", match.group(0), re.I):
        from .auditor import normalize_url

        try:
            return normalize_url(match.group(0).rstrip(".,;"))
        except ValueError:
            return None
    return None


def _extract_repo(text: str) -> str | None:
    match = re.search(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", text, re.I)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    match = re.search(r"\b([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\b", text)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    return None


def _parse_interval(lower: str) -> int:
    if "hourly" in lower or "every hour" in lower:
        return 60
    if "every 6" in lower or "every six" in lower:
        return 360
    if "weekly" in lower:
        return 10080
    m = re.search(r"every\s+(\d+)\s*(minute|min|hour|hr|day)", lower)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        if unit.startswith("min"):
            return max(5, n)
        if unit.startswith("h"):
            return n * 60
        return n * 1440
    return 1440
