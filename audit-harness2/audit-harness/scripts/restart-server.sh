#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
PYTHON="${ROOT_DIR}/.venv/bin/python"

if lsof -tiTCP:"${PORT}" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port ${PORT} is occupied; this command will not stop an unrelated process." >&2
  exit 1
fi

if [[ ! -x "${PYTHON}" ]]; then
  echo "Error: virtual environment not found at ${PYTHON}" >&2
  exit 1
fi

cd "${ROOT_DIR}"
echo "Starting Audit Harness in the foreground."
echo "Use audit-harness auth browser to open an authenticated local session."
echo "Press Ctrl+C to stop."

exec "${PYTHON}" -m app.server \
  --host "${HOST}" \
  --port "${PORT}"
