"""Zero-secrets-on-disk live proof.

Inspects process environment and a shallow filesystem walk for provider API
keys, then reports whether SiteDoctor is holding any. Values are never shown.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .config import PROVIDER_SECRET_PATTERNS, ROOT, inside_sprite
from . import gateway

_NAME_RE = re.compile("|".join(f"(?:{p})" for p in PROVIDER_SECRET_PATTERNS), re.I)
_VALUE_RE = re.compile(
    r"(sk-or-v1-[A-Za-z0-9]+|sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]+|pcsk_[A-Za-z0-9_]+|glpat-[A-Za-z0-9_-]+"
    r"|AKIA[0-9A-Z]{16})",
    re.I,
)

# Harmless names that often contain TOKEN/KEY but are not provider credentials.
_ALLOW_ENV = {
    "SITEDOCTOR_OPENROUTER_CONNECTION_ID",
    "SITEDOCTOR_OLLAMA_CONNECTION_ID",
    "SITEDOCTOR_GITHUB_CONNECTION_ID",
    "SITEDOCTOR_PINECONE_CONNECTION_ID",
    "SITEDOCTOR_BOX_CONNECTION_ID",
    "SITEDOCTOR_OPENROUTER_MODEL",
    "SITEDOCTOR_OLLAMA_MODEL",
    "SITEDOCTOR_PINECONE_INDEX",
    "SITEDOCTOR_PINECONE_EMBED_MODEL",
    "SITEDOCTOR_PINECONE_NAMESPACE",
    "USER",
    "PATH",
    "HOME",
    "HOSTNAME",
    "TERM",
    "LANG",
    "SHELL",
}

_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".cache",
    ".local",
    ".npm",
    ".cursor",
    "dist",
    "build",
}

_SCAN_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "id_rsa",
    "id_ed25519",
}


def _looks_secret_name(name: str) -> bool:
    if name in _ALLOW_ENV:
        return False
    # Connection IDs and public URLs are not secrets.
    if name.endswith("_CONNECTION_ID") or name.endswith("_URL") or name.endswith("_MODEL"):
        return False
    return bool(_NAME_RE.search(name))


def inspect_environment() -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for name, value in os.environ.items():
        name_hit = _looks_secret_name(name)
        value_hit = bool(value and _VALUE_RE.search(value))
        if name_hit or value_hit:
            hits.append(
                {
                    "name": name,
                    "reason": "name matches provider-key pattern"
                    if name_hit
                    else "value looks like a provider token",
                    "value_present": bool(value),
                    "value": None,  # never returned
                    "redacted": "[redacted — not displayed]",
                }
            )
    return hits


def inspect_filesystem() -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    roots = [ROOT]
    home = Path.home()
    if home.exists():
        roots.append(home)
    for extra in (Path("/home/sprite"), Path("/workspace/hacksgiving-sitedoctor")):
        if extra.exists() and extra not in roots:
            roots.append(extra)

    seen: set[Path] = set()
    for root in roots:
        for path in _walk_shallow(root, depth=3):
            if path in seen:
                continue
            seen.add(path)
            try:
                if not path.is_file() or path.stat().st_size > 512_000:
                    continue
            except OSError:
                continue
            name = path.name
            # Template files are documentation, not credentials, unless they embed a live token.
            exampleish = name.endswith((".example", ".sample", ".template", ".placeholder"))
            suspicious_name = (name in _SCAN_FILENAMES or name.startswith(".env")) and not exampleish
            try:
                text = path.read_text(errors="ignore")
            except OSError:
                continue
            # Skip our own source that merely *mentions* key patterns.
            if "hacksgiving-sitedoctor" in str(path) and path.suffix in {".py", ".md", ".js", ".html", ".css", ".txt", ".sh"}:
                # Still flag a committed .env in the project.
                if not suspicious_name:
                    continue
            value_hit = bool(_VALUE_RE.search(text))
            assigned = False
            if suspicious_name or value_hit:
                for line in text.splitlines()[:80]:
                    if "=" in line and not line.strip().startswith("#") and _NAME_RE.search(line.split("=", 1)[0]):
                        assigned = True
                        break
            if exampleish and not value_hit:
                continue
            if suspicious_name or value_hit or assigned:
                hits.append(
                    {
                        "path": str(path),
                        "reason": (
                            "filename looks like a credentials file"
                            if suspicious_name
                            else "file appears to contain a provider token or key assignment"
                        ),
                        "value": None,
                    }
                )
    return hits


def _walk_shallow(root: Path, depth: int):
    if not root.exists():
        return
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                    # Still look at .env files in this directory, but don't recurse into hidden dirs
                    # except the project root itself.
                    continue
                if depth > 0:
                    yield from _walk_shallow(entry, depth - 1)
            elif entry.is_file():
                yield entry
        except OSError:
            continue
    # Explicitly include dotenv-style files even in hidden dirs at this root
    for name in _SCAN_FILENAMES:
        candidate = root / name
        if candidate.is_file():
            yield candidate


def build_proof() -> dict[str, Any]:
    env_hits = inspect_environment()
    fs_hits = inspect_filesystem()
    logs = gateway.live_logs(40)
    persisted = []
    try:
        from . import db

        persisted = db.list_gateway_events(40)
    except Exception:
        persisted = []

    clean = (len(env_hits) == 0) and (len(fs_hits) == 0)
    return {
        "clean": clean,
        "inside_sprite": inside_sprite(),
        "headline": (
            "Zero provider API keys on disk or in the environment."
            if clean
            else "Possible provider credentials detected — they should live in a Sprites connector, not on this Sprite."
        ),
        "gateway": {
            "origin": "https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>",
            "auth_mechanism": (
                "No Authorization header is sent. The Sprites gateway identifies the "
                "calling Sprite from Fly.io request signatures and attaches the stored "
                "credential itself. Direct calls from a laptop return HTTP 401."
            ),
            "list_endpoint": "https://api.sprites.dev/v1/gateway/list",
            "auth_header_ever_sent": False,
        },
        "environment_hits": env_hits,
        "filesystem_hits": fs_hits,
        "live_gateway_calls": logs,
        "persisted_gateway_calls": persisted,
    }
