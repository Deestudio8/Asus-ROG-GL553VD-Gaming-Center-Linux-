#!/usr/bin/env bash
# ==============================================================================
# ASUS ROG GL553VD Fan Control - Enroll Secure Boot MOK Key
# ==============================================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MOK_DER="${SCRIPT_DIR}/MOK.der"

if [ "$(id -u)" -ne 0 ]; then
    echo "[-] Please run as root: sudo $0"
    exit 1
fi

if [ ! -f "${MOK_DER}" ]; then
    echo "[*] Generating signed key..."
    "${SCRIPT_DIR}/setup-acpi-call.sh"
fi

TEST_OUT="$(mokutil --test-key "${MOK_DER}" 2>&1 || true)"
if echo "${TEST_OUT}" | grep -qi "is already enrolled"; then
    echo "============================================================"
    echo "      ROG Fan Control MOK Key Already Enrolled"
    echo "============================================================"
    echo "[+] '${MOK_DER}' is already enrolled in UEFI MOK."
    echo "    No reboot or MokManager enrollment is needed."
    echo ""
    echo "If /proc/acpi/call is still not loaded, run:"
    echo "    sudo \"${SCRIPT_DIR}/setup-acpi-call.sh\""
    echo "============================================================"
    exit 0
fi

echo "============================================================"
echo "      Enrolling ROG Fan Control Key into UEFI MOK"
echo "============================================================"
echo "You will be prompted to enter a temporary password (e.g. 1234)."
echo "You will need this password ONCE when you reboot."
echo "------------------------------------------------------------"
mokutil --import "${MOK_DER}"

echo ""
echo "============================================================"
echo "[+] Key import requested! Now reboot your laptop:"
echo "    sudo reboot"
echo ""
echo "When the blue MokManager screen appears during boot:"
echo "  1. Select 'Enroll MOK'"
echo "  2. Select 'Continue' -> 'Yes'"
echo "  3. Enter the password you just typed (e.g. 1234)"
echo "  4. Select 'Reboot'"
echo ""
echo "Once booted back in, the ACPI driver will load automatically!"
echo "============================================================"

