#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  uv sync
fi
if [ ! -d frontend/node_modules ]; then
  (cd frontend && npm install)
fi
if [ ! -d frontend/dist ]; then
  (cd frontend && npm run build)
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
echo "ML Studio: http://${HOST}:${PORT}"
exec uv run uvicorn mlstudio.main:app --host "$HOST" --port "$PORT"
