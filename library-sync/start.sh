#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ ! -x .venv/bin/uvicorn ]]; then
  echo "Setup required: python -m venv .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi

set -a
source .env
set +a

exec .venv/bin/uvicorn main:app --host "${APP_HOST:-0.0.0.0}" --port "${APP_PORT:-8787}"

