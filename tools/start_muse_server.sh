#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_PY="${ENGINE_DIR}/app/.venv/bin/python"
if [[ -x "$VENV_PY" ]]; then
  exec "$VENV_PY" "${ENGINE_DIR}/app/cli.py" start "$@"
fi
echo "Kør ./install.sh først." >&2
exit 1
