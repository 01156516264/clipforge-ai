#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-4180}"
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python app.py
fi
exec python3 app.py
