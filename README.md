# SiteDoctor

**Zero-keys personal website guardian** — a Hacksgiving 2026 agent that lives on a [Fly.io Sprite](https://docs.fly.io/sprites/quickstart) and audits, watches, and helps fix your sites. Provider credentials never touch the Sprite's disk. Every GitHub, OpenRouter, Ollama, Pinecone, Box, or Fly.io Machines call is routed through the [Sprites Connector Gateway](https://docs.fly.io/sprites/concepts/connectors).

## Live demo (public Sprite)

- **60-second demo video:** [Watch / download the Hacksgiving 2026 demo (MP4)](https://github.com/DevTomilola/sitedoctor/releases/download/hacksgiving-2026/demo.mp4)
- **Public URL:** [https://sitedoctor-b625h.sprites.app](https://sitedoctor-b625h.sprites.app)
- **Sprite:** `sitedoctor` in org `ebenezer-akinrinsola`
- **URL auth:** `public` (demo only)
- **HTTP service:** `sitedoctor` via `sprite-env`, `--http-port 8080`, survives sleep, wake, and cold boots

Connectors actually attached to this Sprite:

- **Fly.io Machines** — Custom API, connection `i-shRiSaHUIv2bIc6vgROQ`, access policy Name Prefix `sitedoctor`
- **GitHub** — OAuth partner connector, connection `gN7oM7fmJBJWEi4BLo7ltA`, account `DevTomilola`, scopes `repo, read:org`, access policy Name Prefix `sitedoctor`
- **Ollama Cloud** — BYOK partner connector, connection `HtO_edaLeYlOnkS45neKhQ`, access policy Name Prefix `sitedoctor`. SiteDoctor uses it as the **primary LLM** (`gpt-oss:20b`, `/api/chat` with `"stream": false`)

Verified on the live Sprite (29 Nov 2026, Africa/Lagos), with no `Authorization` header on any gateway call:

| Check | Result |
| --- | --- |
| `GET /health` | **HTTP 200**, `inside_sprite: true`, watchdog running |
| `GET https://api.sprites.dev/v1/gateway/list` from the Sprite | **HTTP 200**, discovered **3** authorized connectors: **Ollama** (`ollama` / `HtO_edaLeYlOnkS45neKhQ`), **GitHub** (`github` / `gN7oM7fmJBJWEi4BLo7ltA`, account DevTomilola), and **Fly.io Machines** (`custom_api` / `i-shRiSaHUIv2bIc6vgROQ`) |
| Ollama `GET /api/tags` through the gateway | **HTTP 200**, 25 Cloud models including `gpt-oss:20b` and `gpt-oss:120b`, `auth_header_sent: false` |
| Ollama `POST /api/chat` (`gpt-oss:20b`, `"stream": false`) | **HTTP 200**, model `gpt-oss:20b`, `auth_header_sent: false` (~0.6s for a short ping; ~3.5s for a full audit diagnosis) |
| GitHub `GET /user` through the gateway | **HTTP 200**, `login: DevTomilola`, `auth_header_sent: false` |
| GitHub `GET /repos/DevTomilola/sitedoctor` through the gateway | **HTTP 200**, public repo, default branch `main`, `auth_header_sent: false` |
| Fly.io Machines `GET /v1/apps?org_slug=ebenezer-akinrinsola` through the gateway | **HTTP 200**, `auth_header_sent: false`, `total_apps: 0` (no Machines apps in the org yet) |
| Dashboard connectors panel | **Ollama, GitHub, and Fly.io Machines** show as **attached**; Pinecone / Box remain dark |
| Draft-an-issue flow | A pending draft is created first; after **Approve & execute**, the gateway `POST /repos/DevTomilola/sitedoctor/issues` returned **HTTP 201** (`auth_header_sent: false`) and opened [issue #1](https://github.com/DevTomilola/sitedoctor/issues/1) — *SiteDoctor demo audit: 82/100 on fly.io*. New drafts include the Ollama diagnosis after Approve |
| Zero Secrets on Disk proof panel | **100% clean** — 0 env hits, 0 credential files, no Authorization header ever sent |
| Live audit `https://fly.io` | **82/100**, 26 findings (23 pass, 2 warnings), plus a plain-English **Ollama `gpt-oss:20b` diagnosis** (gateway `POST /api/chat` **HTTP 200**) |
| Live audit `https://example.com` | **42/100**, 23 findings (5 warnings) |

Open the dashboard, try **Audit now**, **Discover Fly.io Apps**, **Draft issue** on `DevTomilola/sitedoctor`, and the **Zero secrets** tab. Both demo URLs are already on the watchdog and in Recent audits.

> SiteDoctor watches your websites, explains regressions in plain English, and drafts GitHub fixes or Box archives — with an explicit Approve button, and with a live “Zero secrets on disk” proof panel for the judges.

## What it does

1. **Audits any URL** for HTTP status and latency, TLS certificate expiry, security headers (HSTS, CSP, X-Content-Type-Options, X-Frame-Options / `frame-ancestors`, Referrer-Policy, Permissions-Policy), broken links, SEO meta tags, Open Graph / Twitter cards, robots.txt and sitemaps, and basic accessibility (lang, alt text, form labels, heading order, iframe titles).
2. **Diagnoses diffs.** Re-audits are compared with the last run so regressions surface first. If an LLM connector is attached, the agent writes a root-cause analysis and concrete fix snippets through the gateway.
3. **Remembers.** Findings always land in SQLite on the Sprite's persistent filesystem. If Pinecone is attached, warning and critical findings are embedded and upserted so you can ask “have we seen this SSL or 404 regression before?”
4. **Acts only with approval.** Draft a GitHub issue or pull request, or archive a timestamped Markdown report to a “SiteDoctor Reports” folder in Box. Nothing is opened or uploaded until you click **Approve & execute**.

## Architecture (zero secrets)

```
Browser  →  Sprite HTTP service (:8080)
                │
                ├─ Audit engine (local HTTPS + HTML checks)
                ├─ SQLite  (data/sitedoctor.db, survives Sprite sleep)
                └─ Sprites Connector Gateway
                     https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>

                     No Authorization header is sent.
                     The gateway authenticates the *Sprite identity*
                     via Fly.io request signatures, checks the access
                     policy, and attaches the stored credential.
```

Discover authorized connectors from inside a Sprite (laptops get HTTP 401):

```bash
curl -s https://api.sprites.dev/v1/gateway/list
```

| Connector   | Style                         | SiteDoctor uses it for                          |
|-------------|-------------------------------|-------------------------------------------------|
| Ollama Cloud| **BYOK** (partner connector, primary LLM) | Audit diagnosis and chat via `/api/chat` (`stream: false`, default model `gpt-oss:20b`) |
| OpenRouter  | **Managed** (plan-included) or BYOK | Fallback LLM if Ollama is not attached or fails |
| GitHub      | OAuth                         | Inspect repo, open issue or PR after approval   |
| Pinecone    | BYOK                          | Semantic memory of historical findings          |
| Box         | OAuth                         | Archive Markdown reports after approval         |
| Fly.io Machines | **custom_api** (org token stays in the connector) | List Machines apps and add `.fly.dev` URLs to the watchdog in one click |

This demo’s primary LLM is **Ollama Cloud** (bring-your-own-key; there is no Fly-managed Ollama option). Live diagnosis and chat were verified through the gateway with model `gpt-oss:20b` (`POST /api/chat`, `"stream": false`, HTTP 200). OpenRouter remains supported as a fallback (managed or BYOK). GitHub and Box are OAuth. Pinecone is bring-your-own-key. You need **at least one** connector to satisfy the Hacksgiving rule; the agent is useful with zero (audits + watchdog still work) and becomes dramatically more capable as you attach more.

## Quick start (local preview)

```bash
git clone <your-fork-or-this-repo> hacksgiving-sitedoctor
cd hacksgiving-sitedoctor
./start.sh
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). Audits work fully on your laptop. Connector discovery will return **401** until the same process is running *inside* a Sprite — that is expected, and the Zero Secrets panel explains why.

Self-test (boots the app, hits `/health`, and runs a live audit of `https://example.com`):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 tests/selftest.py
```

## Deploy on a Fly.io Sprite

### 1. Install the Sprites CLI (macOS / Linux)

```bash
curl -fsSL https://sprites.dev/install.sh | sh
# installs to ~/.local/bin — add it to PATH if needed
sprite --help
```

Current CLI version at time of writing: `sprite version 2026-11-03`. Manual builds are documented at [CLI Installation](https://docs.fly.io/sprites/cli/installation).

### 2. Authenticate

```bash
sprite login
```

This opens a browser (or prints a URL) to sign in with your Fly.io account and approve the CLI. You do not need to be logged into `flyctl` first. For CI only:

```bash
sprite auth setup --token "my-org/token-id/secret"
```

Tokens can be created at [sprites.dev/account](https://sprites.dev/account) or the Fly.io Sprites dashboard.

### 3. Create a Sprite and push the app

```bash
sprite create -o ebenezer-akinrinsola --skip-console sitedoctor

# from a clean copy of this repo (do not push .venv or data/):
sprite file push -o ebenezer-akinrinsola -s sitedoctor -p -r ./ /home/sprite/hacksgiving-sitedoctor/
```

### 4. Run it as an HTTP service (survives sleep and cold boots)

Every Sprite has a URL (`sprite info`). Incoming HTTPS is proxied to port **8080** by default, or to the service `--http-port`. Warm wakes take 100–500ms; cold boots take 1–2s and restart services.

Inside the Sprite:

```bash
sprite exec -o ebenezer-akinrinsola -s sitedoctor --no-stdin -- bash -lc 'cd /home/sprite/hacksgiving-sitedoctor && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'
sprite exec -o ebenezer-akinrinsola -s sitedoctor --no-stdin -- bash -lc 'sprite-env services create sitedoctor --cmd /home/sprite/hacksgiving-sitedoctor/.venv/bin/uvicorn --args "app.main:app,--host,0.0.0.0,--port,8080" --dir /home/sprite/hacksgiving-sitedoctor --http-port 8080'
```

This deployment is already public for the Hacksgiving demo (the default is org-only auth). To repeat that:

```bash
sprite url update -o ebenezer-akinrinsola -s sitedoctor --auth public
# equivalent recommended command: sprite config update -o ebenezer-akinrinsola -s sitedoctor --url-auth public
sprite info -o ebenezer-akinrinsola -s sitedoctor
# Live URL: https://sitedoctor-b625h.sprites.app
```

**Do not make a URL public if it would expose secrets.** SiteDoctor is designed so there are none on disk, but a public URL still exposes your audit history and the Approve actions to anyone who has the link. Put your own auth in front for anything real, or keep `--url-auth sprite`.

### 5. Attach connectors (dashboard)

In the [Fly.io dashboard](https://fly.io/dashboard): organization → **Sprites → Connectors**.

1. **Ollama Cloud (primary LLM, BYOK):** Add connection → Ollama → paste an ollama.com API key. There is no Fly-managed Ollama option. The account needs [usage credits](https://ollama.com/plans). SiteDoctor calls `/api/chat` with `"stream": false` (the gateway buffers) and defaults to `gpt-oss:20b`.
2. **OpenRouter (optional fallback LLM):** Add connection → OpenRouter → enable the **managed** connector (or paste your own key). Usage of the managed connector rolls into your Sprites plan.
3. **GitHub (OAuth):** Add connection → GitHub → approve repo/issue scopes.
4. **Pinecone (BYOK):** Add connection → Pinecone → paste a key that can list indexes, query, upsert, and run inference. Optionally create an index named `sitedoctor-findings` (1024-dim, cosine) if you want to skip auto-create. Index *deletion* is intentionally not allowed through the connector.
5. **Box (OAuth):** Add connection → Box → approve file access (`root_readwrite`). SiteDoctor creates a `SiteDoctor Reports` folder and uploads Markdown only after you approve a draft. Uploads are capped by the connector at 50 MiB.
6. **Fly.io Machines (custom_api):** This entry already has connector `i-shRiSaHUIv2bIc6vgROQ` with access policy Name Prefix `sitedoctor`. SiteDoctor auto-discovers it from `GET /v1/gateway/list` and can list apps at `/v1/apps?org_slug=ebenezer-akinrinsola`.
7. **This demo's attached connectors:** Ollama Cloud `HtO_edaLeYlOnkS45neKhQ`, GitHub OAuth `gN7oM7fmJBJWEi4BLo7ltA` (account DevTomilola), and Fly.io Machines `i-shRiSaHUIv2bIc6vgROQ` are all granted to Sprite name prefix `sitedoctor`.

Then open each connector and **grant this Sprite access** (name prefix, labels, or allow-all). A new connector denies every Sprite until you do — calls will return `403`. After that, restart or just refresh SiteDoctor; it calls `GET /v1/gateway/list` and lights up new capabilities automatically.

## Chat / commands

In the Agent chat tab (or `POST /api/chat`):

- `audit https://example.com`
- `discover fly apps` (lists Machines apps through the gateway; then `watch all fly apps`)
- `watch fly.io daily` (also: hourly, every 6 hours, weekly)
- `unwatch example.com`
- `have we seen this TLS expiry before?`
- `draft an issue on acme/website`
- `open a PR on acme/website`
- `archive this report to Box`

Write actions always create a **pending draft** that must be approved in the dashboard.

## Project layout

```
app/
  main.py            FastAPI app (port 8080)
  auditor.py         Website audit engine
  agent.py           Chat, diffs, enrichment, approved actions
  gateway.py         Sprites connector client (no auth header)
  secrets_proof.py   Zero-secrets environment + filesystem inspector
  db.py              SQLite persistence
  scheduler.py       Watchdog loop
  reports.py         Markdown reports
  connectors/        openrouter/ollama, github, pinecone, box
static/              Vanilla HTML/CSS/JS dashboard (no build step)
tests/selftest.py    Boot + live audit check
start.sh             Venv, install, uvicorn
```

## License

MIT — see [LICENSE](LICENSE). Built for Fly.io Hacksgiving 2026.
