#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

HOST="${PANEL_HOST:-0.0.0.0}"
PORT="${PANEL_PORT:-8443}"

# Prefer venv if present
if [ -x ".venv/bin/python" ]; then
  exec .venv/bin/python -m uvicorn backend.app.main:app --host "$HOST" --port "$PORT"
fi

exec python3 -m uvicorn backend.app.main:app --host "$HOST" --port "$PORT"
