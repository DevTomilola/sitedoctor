#!/usr/bin/env python3
"""Boot SiteDoctor and run a live audit of example.com. No provider keys required."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Isolate the test database from any developer data.
import os

os.environ.setdefault("SITEDOCTOR_DATA_DIR", str(ROOT / "data" / "selftest"))
Path(os.environ["SITEDOCTOR_DATA_DIR"]).mkdir(parents=True, exist_ok=True)

from fastapi.testclient import TestClient

from app.main import app


def main() -> int:
    failures = []

    with TestClient(app) as client:
        health = client.get("/health")
        if health.status_code != 200 or not health.json().get("ok"):
            failures.append(f"/health failed: {health.status_code} {health.text}")
        else:
            print("OK  /health", health.json())

        home = client.get("/")
        if home.status_code != 200 or "SiteDoctor" not in home.text:
            failures.append(f"/ did not serve the dashboard: {home.status_code}")
        else:
            print("OK  / dashboard HTML")

        proof = client.get("/api/proof")
        if proof.status_code != 200:
            failures.append(f"/api/proof failed: {proof.status_code}")
        else:
            body = proof.json()
            if body.get("gateway", {}).get("auth_header_ever_sent"):
                failures.append("proof claimed an Authorization header was sent — that must never happen")
            print("OK  /api/proof clean=", body.get("clean"), "inside_sprite=", body.get("inside_sprite"))

        connectors = client.get("/api/connectors")
        if connectors.status_code != 200:
            failures.append(f"/api/connectors failed: {connectors.status_code}")
        else:
            body = connectors.json()
            print(
                "OK  /api/connectors status=",
                body.get("status"),
                "ok=",
                body.get("ok"),
                "inside_sprite=",
                body.get("inside_sprite"),
            )
            # Locally we expect a 401 from the gateway list endpoint.
            if not body.get("inside_sprite") and body.get("status") not in {401, None, 403}:
                print("NOTE gateway list returned", body.get("status"), body.get("message"))

        t0 = time.perf_counter()
        audit_res = client.post("/api/audit", json={"url": "https://example.com"}, timeout=60)
        elapsed = time.perf_counter() - t0
        if audit_res.status_code != 200:
            failures.append(f"live audit failed: {audit_res.status_code} {audit_res.text[:400]}")
        else:
            audit = audit_res.json()
            score = audit.get("score")
            findings = audit.get("findings") or []
            if audit.get("status") != "complete":
                failures.append(f"audit status was {audit.get('status')} error={audit.get('error')}")
            if not findings:
                failures.append("audit returned no findings")
            if not isinstance(score, int) or not (0 <= score <= 100):
                failures.append(f"invalid score {score}")
            http = next((f for f in findings if f.get("id") == "http.status"), None)
            if not http or http.get("severity") == "critical":
                failures.append(f"example.com HTTP check did not pass: {http}")
            tls = next((f for f in findings if f.get("id") == "tls.https"), None)
            if not tls:
                failures.append("missing TLS finding")
            print(
                f"OK  live audit of https://example.com  score={score}  "
                f"findings={len(findings)}  {elapsed:.1f}s  id={audit.get('id')}"
            )

        chat = client.post("/api/chat", json={"message": "what connectors are attached?"})
        if chat.status_code != 200 or not (chat.json().get("message") or {}).get("content"):
            failures.append(f"/api/chat failed: {chat.status_code} {chat.text[:300]}")
        else:
            print("OK  /api/chat")

        listed = client.get("/api/audits")
        if listed.status_code != 200 or not listed.json().get("audits"):
            failures.append("audit was not persisted to SQLite")
        else:
            print("OK  SQLite persistence")

    if failures:
        print("\nSELFTEST FAILED")
        for f in failures:
            print(" -", f)
        return 1
    print("\nSELFTEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
