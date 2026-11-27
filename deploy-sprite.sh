#!/usr/bin/env bash
# Helper for deploying SiteDoctor to a Fly.io Sprite. Requires `sprite login`.
set -euo pipefail
cd "$(dirname "$0")"
NAME="${1:-sitedoctor}"

if ! command -v sprite >/dev/null 2>&1; then
  echo "Sprites CLI not found. Install with: curl -fsSL https://sprites.dev/install.sh | sh"
  exit 1
fi

if ! sprite list >/dev/null 2>&1; then
  echo "Not authenticated. Run: sprite login"
  echo "Then re-run this script."
  exit 1
fi

if ! sprite list --json 2>/dev/null | grep -q "$NAME"; then
  sprite create "$NAME"
fi
sprite use "$NAME"

echo "Copy the project into the Sprite, install deps, and register the HTTP service."
echo "See README.md section 'Deploy on a Fly.io Sprite' for the exact commands,"
echo "including sprite-env services create and connector setup in the dashboard."
sprite info
