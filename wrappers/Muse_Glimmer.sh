#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_PY="${ENGINE_DIR}/app/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "Missing app venv python: $VENV_PY" >&2
  exit 1
fi
exec "$VENV_PY" "${ENGINE_DIR}/app/cli.py" "$@"
