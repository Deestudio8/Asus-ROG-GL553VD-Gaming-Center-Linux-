#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${SCRIPT_DIR}/.venv/bin/python"
if [ ! -x "${PY}" ]; then
    PY="$(command -v python3)"
fi
"${PY}" "${SCRIPT_DIR}/rog_fan_cli.py" uninstall
