#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="${AUDIT_HARNESS_SERVER:-http://127.0.0.1:8000}"
REQUEST_FILE="$(python3 "${ROOT_DIR}/scripts/prepare-harnessprd-audit.py" "$@")"
printf 'Prepared isolated snapshot request: %s\n' "${REQUEST_FILE}" >&2
curl --fail-with-body --silent --show-error \
  -X POST "${SERVER}/api/v1/audits" \
  -H 'Content-Type: application/json' \
  --data-binary "@${REQUEST_FILE}"
