"""Runtime configuration. No provider API keys are ever read or stored here."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "SiteDoctor"
APP_VERSION = "1.0.0"

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SITEDOCTOR_DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "sitedoctor.db"

HOST = os.environ.get("SITEDOCTOR_HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT") or os.environ.get("SITEDOCTOR_PORT") or "8080")

# Official Sprites Connector Gateway. Calls must originate from a Sprite;
# the gateway authenticates the caller via Fly.io request signatures.
# Do NOT attach an Authorization header — the Sprite never holds provider tokens.
GATEWAY_ORIGIN = os.environ.get(
    "SITEDOCTOR_GATEWAY_ORIGIN", "https://api.sprites.dev"
).rstrip("/")
GATEWAY_BASE = f"{GATEWAY_ORIGIN}/v1/gateway"
GATEWAY_LIST_URL = f"{GATEWAY_BASE}/list"

# Optional overrides if the user pinned a specific connection id in env
# (ids only — never keys).
# Connection IDs only — never tokens. The Fly.io Machines connector is a
# custom_api gateway that lists apps via /v1/apps?org_slug=...
FLY_ORG_SLUG = os.environ.get("SITEDOCTOR_FLY_ORG_SLUG", "ebenezer-akinrinsola").strip()
FLY_MACHINES_CONNECTION_ID = os.environ.get(
    "SITEDOCTOR_FLY_MACHINES_CONNECTION_ID", "i-shRiSaHUIv2bIc6vgROQ"
).strip()

# GitHub OAuth partner connector (account DevTomilola, policy Name Prefix sitedoctor).
GITHUB_CONNECTION_ID = os.environ.get(
    "SITEDOCTOR_GITHUB_CONNECTION_ID", "gN7oM7fmJBJWEi4BLo7ltA"
).strip()

# Ollama Cloud BYOK partner connector (policy Name Prefix sitedoctor).
OLLAMA_CONNECTION_ID = os.environ.get(
    "SITEDOCTOR_OLLAMA_CONNECTION_ID", "HtO_edaLeYlOnkS45neKhQ"
).strip()

CONNECTOR_ID_OVERRIDES = {
    "openrouter": os.environ.get("SITEDOCTOR_OPENROUTER_CONNECTION_ID", "").strip(),
    "ollama": OLLAMA_CONNECTION_ID,
    "github": GITHUB_CONNECTION_ID,
    "pinecone": os.environ.get("SITEDOCTOR_PINECONE_CONNECTION_ID", "").strip(),
    "box": os.environ.get("SITEDOCTOR_BOX_CONNECTION_ID", "").strip(),
    "custom_api": FLY_MACHINES_CONNECTION_ID,
}

OPENROUTER_MODEL = os.environ.get(
    "SITEDOCTOR_OPENROUTER_MODEL", "openai/gpt-4o-mini"
)
# gpt-oss:20b is in the Ollama Cloud catalog, smaller/faster than gpt-oss:120b,
# and is the default we verified against GET /api/tags. Stream must be false
# because the Sprites gateway buffers responses.
OLLAMA_MODEL = os.environ.get("SITEDOCTOR_OLLAMA_MODEL", "gpt-oss:20b")
OLLAMA_TIMEOUT_S = float(os.environ.get("SITEDOCTOR_OLLAMA_TIMEOUT", "90"))
PINECONE_INDEX = os.environ.get("SITEDOCTOR_PINECONE_INDEX", "sitedoctor-findings")
PINECONE_EMBED_MODEL = os.environ.get(
    "SITEDOCTOR_PINECONE_EMBED_MODEL", "llama-text-embed-v2"
)
PINECONE_NAMESPACE = os.environ.get("SITEDOCTOR_PINECONE_NAMESPACE", "audits")

AUDIT_TIMEOUT_S = float(os.environ.get("SITEDOCTOR_AUDIT_TIMEOUT", "12"))
AUDIT_MAX_LINKS = int(os.environ.get("SITEDOCTOR_MAX_LINKS", "24"))
USER_AGENT = os.environ.get(
    "SITEDOCTOR_USER_AGENT",
    f"SiteDoctor/{APP_VERSION} (+https://fly.io/hacksgiving/; personal website guardian)",
)

# Patterns that would indicate a provider secret leaked onto the Sprite disk or env.
# Used only by the Zero Secrets proof panel — never as a source of credentials.
PROVIDER_SECRET_PATTERNS = [
    r"(OPENROUTER|OPENAI|ANTHROPIC|GROQ|TOGETHER|MISTRAL|GEMINI|GOOGLE)_?(API)?_?KEY",
    r"(OLLAMA|PINECONE|BOX|GITHUB|GH|AWS|AZURE|STRIPE|SLACK)_?(API)?_?(KEY|TOKEN|SECRET|PAT)",
    r"API[_-]?KEY",
    r"ACCESS[_-]?TOKEN",
    r"SECRET[_-]?KEY",
    r"PRIVATE[_-]?KEY",
    r"AUTHORIZATION",
    r"X[_-]?API[_-]?KEY",
    r"SK-[A-Z0-9]",
    r"ghp_[A-Za-z0-9]",
    r"github_pat_",
    r"pcsk_",
    r"sk-or-v1-",
]


def inside_sprite() -> bool:
    """Best-effort detection that we are running inside a Fly.io Sprite."""
    if Path("/.sprite").exists():
        return True
    if os.environ.get("SPRITE_NAME") or os.environ.get("SPRITES_SPRITE"):
        return True
    if os.path.isdir("/home/sprite") and Path("/usr/local/bin/sprite-env").exists():
        return True
    return False
