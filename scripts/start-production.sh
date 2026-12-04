#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  echo "Backend is not installed. Run ./scripts/install.sh first." >&2
  exit 1
fi

if ! (cd "$ROOT_DIR/backend" && "$PYTHON" -c \
  'from app.config import get_settings; raise SystemExit(0 if get_settings().auth_configured else 1)'); then
  echo "Set JARVIS_AUTH_PASSWORD to at least 12 characters in backend/.env before starting." >&2
  exit 1
fi

if [[ ! -f "$ROOT_DIR/frontend/dist/index.html" ]]; then
  npm --prefix "$ROOT_DIR/frontend" run build
fi
cd "$ROOT_DIR/backend"
exec "$ROOT_DIR/.venv/bin/uvicorn" app.main:app \
  --host "${JARVIS_HOST:-127.0.0.1}" \
  --port "${JARVIS_PORT:-8000}" \
  --workers 1 \
  --proxy-headers \
  --forwarded-allow-ips "${JARVIS_FORWARDED_ALLOW_IPS:-127.0.0.1}"
