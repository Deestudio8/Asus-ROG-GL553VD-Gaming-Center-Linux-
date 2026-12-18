#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "[*] Setting up virtual environment..."
python3 -m venv "${SCRIPT_DIR}/.venv"
"${SCRIPT_DIR}/.venv/bin/pip" install --upgrade pip
"${SCRIPT_DIR}/.venv/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"

echo "[*] Installing ROG Control Center to ~/.local/share/rog-control-center..."
"${SCRIPT_DIR}/.venv/bin/python" "${SCRIPT_DIR}/rog_fan_cli.py" install
echo "[*] Binding ASUS ROG Key in KDE Plasma..."
"${SCRIPT_DIR}/.venv/bin/python" "${SCRIPT_DIR}/rog_fan_cli.py" bind-rog-key || true

echo ""
echo "[+] Installation complete!"
echo "    If /proc/acpi/call is not loaded yet, run once:"
echo "    sudo \"${HOME}/.local/share/rog-control-center/setup-acpi-call.sh\""
