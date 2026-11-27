#!/usr/bin/env bash
# Start SiteDoctor on a Fly.io Sprite (default HTTP port 8080) or locally.
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-${SITEDOCTOR_PORT:-8080}}"
PYTHON="${PYTHON:-python3}"

if [ ! -d .venv ]; then
  "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt

exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
