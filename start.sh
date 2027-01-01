#!/usr/bin/env bash
# Starts Find With Me on this computer: bash start.sh, then use http://localhost:8080
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv || { rm -rf .venv; echo "Install Python 3.11 or newer with venv first. See README.md."; exit 1; }
fi
.venv/bin/python -c 'import duckdb, fastapi, uvicorn' 2>/dev/null || .venv/bin/python -m pip install -r requirements.txt \
  || { echo "The packages could not be installed. If Python is older than 3.11, install a newer one and delete .venv first."; exit 1; }

if [ ! -f frontend/dist/index.html ]; then
  command -v npm >/dev/null || { echo "Node.js 22 or newer is needed to build the page. See README.md."; exit 1; }
  (cd frontend && npm ci && npm run build)
fi

exec .venv/bin/python server.py
