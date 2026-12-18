#!/usr/bin/env bash
# ==============================================================================
# ASUS ROG GL553VD Fan Control - Secure Boot & ACPI Driver Installer for Bazzite
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODULE_SRC="${SCRIPT_DIR}/acpi_call"
TARGET_DIR="/usr/local/lib/modules"
TARGET_KO="${TARGET_DIR}/acpi_call.ko"
MOK_PRIV="${SCRIPT_DIR}/MOK.priv"
MOK_DER="${SCRIPT_DIR}/MOK.der"
SERVICE_PATH="/etc/systemd/system/acpi-call-loader.service"
RESUME_HOOK="/etc/systemd/system/rog-fan-resume.service"

BOOT_MODE=0
if [ "${1:-}" = "--boot" ]; then
    BOOT_MODE=1
fi

# Resolve owning user so systemd boot/resume restores the user's real config.json
TARGET_USER=""
if [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER}" != "root" ]; then
    TARGET_USER="${SUDO_USER}"
else
    TARGET_USER="$(stat -c '%U' "${SCRIPT_DIR}" 2>/dev/null || true)"
fi
if [ -z "${TARGET_USER}" ] || [ "${TARGET_USER}" = "UNKNOWN" ]; then
    TARGET_USER="root"
fi
TARGET_HOME="$(getent passwd "${TARGET_USER}" 2>/dev/null | cut -d: -f6 || true)"
if [ -z "${TARGET_HOME}" ]; then
    TARGET_HOME="/var/home/${TARGET_USER}"
fi

# Check root privileges
if [ "$(id -u)" -ne 0 ]; then
    echo "[-] Error: This script must be run as root (e.g. sudo $0)" >&2
    exit 1
fi

KVER="$(uname -r)"

ko_matches_kernel() {
    local ko_path="$1"
    [ -f "${ko_path}" ] || return 1
    local ko_vermagic
    ko_vermagic="$(modinfo -F vermagic "${ko_path}" 2>/dev/null || true)"
    [[ "${ko_vermagic}" == "${KVER} "* ]]
}

find_sign_file() {
    if [ -f "/usr/src/kernels/${KVER}/scripts/sign-file" ]; then
        echo "/usr/src/kernels/${KVER}/scripts/sign-file"
    elif [ -f "/lib/modules/${KVER}/build/scripts/sign-file" ]; then
        echo "/lib/modules/${KVER}/build/scripts/sign-file"
    else
        echo ""
    fi
}

build_and_sign_ko() {
    echo "[*] Compiling acpi_call kernel module for ${KVER}..."
    local build_tmp
    build_tmp="$(mktemp -d)"
    trap 'rm -rf "${build_tmp}"' RETURN
    cp "${MODULE_SRC}/acpi_call.c" "${MODULE_SRC}/Makefile" "${MODULE_SRC}/VERSION" "${build_tmp}/"
    make -C "${build_tmp}" KVER="${KVER}"
    cp -f "${build_tmp}/acpi_call.ko" "${MODULE_SRC}/acpi_call.ko"
    if [ "${TARGET_USER}" != "root" ]; then
        chown "${TARGET_USER}:${TARGET_USER}" "${MODULE_SRC}/acpi_call.ko" 2>/dev/null || true
    fi

    local sign_file
    sign_file="$(find_sign_file)"
    if [ -n "${sign_file}" ]; then
        if [ ! -f "${MOK_PRIV}" ] || [ ! -f "${MOK_DER}" ]; then
            echo "[*] Generating MOK signing key..."
            openssl req -new -x509 -newkey rsa:2048 -keyout "${MOK_PRIV}" -outform DER -out "${MOK_DER}" \
                -nodes -days 36500 -subj "/CN=ROG GL553VD Fan Control Key/" >/dev/null 2>&1
            chmod 600 "${MOK_PRIV}"
        fi
        echo "[*] Signing acpi_call.ko with MOK key..."
        "${sign_file}" sha256 "${MOK_PRIV}" "${MOK_DER}" "${MODULE_SRC}/acpi_call.ko"
    else
        echo "[!] Warning: sign-file utility not found; skipping module signature."
    fi

    mkdir -p "${TARGET_DIR}"
    cp -f "${MODULE_SRC}/acpi_call.ko" "${TARGET_KO}"
    chmod 644 "${TARGET_KO}"
}

ensure_selinux_label() {
    local persist="${1:-0}"
    if [ "${persist}" -eq 1 ] && command -v semanage >/dev/null 2>&1; then
        for pattern in '/var/usrlocal/lib/modules(/.*)?' '/usr/local/lib/modules(/.*)?'; do
            semanage fcontext -a -t modules_object_t "${pattern}" 2>/dev/null \
                || semanage fcontext -m -t modules_object_t "${pattern}" 2>/dev/null \
                || true
        done
        if command -v restorecon >/dev/null 2>&1; then
            restorecon -Rv "${TARGET_DIR}" /var/usrlocal/lib/modules 2>/dev/null || true
        fi
    fi
    if [ -e "${TARGET_KO}" ] && command -v chcon >/dev/null 2>&1; then
        chcon -t modules_object_t "${TARGET_KO}" 2>/dev/null || true
    fi
}

restore_fan_profile() {
    [ -e /proc/acpi/call ] || return 0
    chmod 666 /proc/acpi/call
    if [ -f "${SCRIPT_DIR}/rog_fan_cli.py" ]; then
        if [ "${TARGET_USER}" != "root" ] && command -v runuser >/dev/null 2>&1; then
            runuser -u "${TARGET_USER}" -- /usr/bin/env HOME="${TARGET_HOME}" /usr/bin/python3 "${SCRIPT_DIR}/rog_fan_cli.py" restore || true
        else
            HOME="${TARGET_HOME}" /usr/bin/python3 "${SCRIPT_DIR}/rog_fan_cli.py" restore || true
        fi
    fi
}

# ==============================================================================
# Fast Boot Loader Mode (--boot): Called by acpi-call-loader.service every boot
# ==============================================================================
if [ "${BOOT_MODE}" -eq 1 ]; then
    if [ -e /proc/acpi/call ]; then
        restore_fan_profile
        exit 0
    fi

    if ! ko_matches_kernel "${TARGET_KO}"; then
        if ko_matches_kernel "${MODULE_SRC}/acpi_call.ko"; then
            # Ensure signed if MOK exists and module isn't signed yet
            if [ -f "${MOK_PRIV}" ] && [ -f "${MOK_DER}" ] && ! modinfo -F signer "${MODULE_SRC}/acpi_call.ko" 2>/dev/null | grep -q .; then
                SIGN_FILE="$(find_sign_file)"
                if [ -n "${SIGN_FILE}" ]; then
                    "${SIGN_FILE}" sha256 "${MOK_PRIV}" "${MOK_DER}" "${MODULE_SRC}/acpi_call.ko"
                fi
            fi
            mkdir -p "${TARGET_DIR}"
            cp -f "${MODULE_SRC}/acpi_call.ko" "${TARGET_KO}"
            chmod 644 "${TARGET_KO}"
        else
            echo "[*] Kernel ${KVER} detected; auto-rebuilding acpi_call.ko..."
            build_and_sign_ko
        fi
    fi

    ensure_selinux_label 0

    if ! grep -q "^acpi_call " /proc/modules; then
        /usr/sbin/insmod "${TARGET_KO}"
    fi

    restore_fan_profile
    exit 0
fi

# ==============================================================================
# Interactive Setup / Repair Mode
# ==============================================================================
echo "============================================================"
echo "    ASUS ROG GL553VD Fan Control: ACPI Driver Setup"
echo "============================================================"

# Step 1: Ensure kernel module is built and signed for the running kernel
echo "[*] Checking acpi_call.ko for kernel ${KVER}..."
if ! ko_matches_kernel "${MODULE_SRC}/acpi_call.ko"; then
    build_and_sign_ko
else
    SIGN_FILE="$(find_sign_file)"
    if [ -n "${SIGN_FILE}" ]; then
        echo "[*] Generating / Verifying MOK signing key..."
        if [ ! -f "${MOK_PRIV}" ] || [ ! -f "${MOK_DER}" ]; then
            openssl req -new -x509 -newkey rsa:2048 -keyout "${MOK_PRIV}" -outform DER -out "${MOK_DER}" \
                -nodes -days 36500 -subj "/CN=ROG GL553VD Fan Control Key/" >/dev/null 2>&1
            chmod 600 "${MOK_PRIV}"
        fi
        echo "[*] Signing acpi_call.ko with MOK key..."
        "${SIGN_FILE}" sha256 "${MOK_PRIV}" "${MOK_DER}" "${MODULE_SRC}/acpi_call.ko"
    else
        echo "[!] Warning: sign-file utility not found; skipping module signature."
    fi

    echo "[*] Installing kernel module to ${TARGET_KO}..."
    mkdir -p "${TARGET_DIR}"
    cp -f "${MODULE_SRC}/acpi_call.ko" "${TARGET_KO}"
    chmod 644 "${TARGET_KO}"
fi

# Step 2: Fix SELinux file context so systemd (kmod_t) can load module on boot
echo "[*] Configuring SELinux modules_object_t context for ${TARGET_KO}..."
ensure_selinux_label 1

# Step 3: Create systemd boot loader service (auto-rebuilds on kernel updates)
echo "[*] Setting up systemd boot service: ${SERVICE_PATH}..."
cat << EOF > "${SERVICE_PATH}"
[Unit]
Description=Load acpi_call Kernel Module for ASUS ROG GL553VD Fan Control
After=local-fs.target
RequiresMountsFor=/usr/local/lib/modules ${SCRIPT_DIR}

[Service]
Type=oneshot
ExecStart=/bin/bash "${SCRIPT_DIR}/setup-acpi-call.sh" --boot
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# Step 4: Create systemd resume service to reapply curve on wake
echo "[*] Setting up systemd resume service: ${RESUME_HOOK}..."
if [ "${TARGET_USER}" != "root" ]; then
    RESUME_RESTORE_CMD="/usr/bin/runuser -u ${TARGET_USER} -- /usr/bin/env HOME=${TARGET_HOME} /usr/bin/python3 \"${SCRIPT_DIR}/rog_fan_cli.py\" restore"
else
    RESUME_RESTORE_CMD="/usr/bin/env HOME=${TARGET_HOME} /usr/bin/python3 \"${SCRIPT_DIR}/rog_fan_cli.py\" restore"
fi

cat << EOF > "${RESUME_HOOK}"
[Unit]
Description=Reapply ROG Fan Controller on Resume
After=suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target

[Service]
Type=oneshot
ExecStart=/usr/bin/chmod 666 /proc/acpi/call
ExecStartPost=-${RESUME_RESTORE_CMD}

[Install]
WantedBy=suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target
EOF

systemctl daemon-reload
systemctl disable acpi-call-loader.service 2>/dev/null || true
systemctl enable acpi-call-loader.service 2>/dev/null || true
systemctl enable rog-fan-resume.service 2>/dev/null || true

# Step 5: Test loading module into running kernel
echo "[*] Loading module into running kernel..."
ERR_MSG=""
if ! grep -q "^acpi_call " /proc/modules; then
    if ! /usr/sbin/insmod "${TARGET_KO}" 2>/tmp/insmod_err.txt; then
        ERR_MSG="$(cat /tmp/insmod_err.txt 2>/dev/null || true)"
    fi
    rm -f /tmp/insmod_err.txt
fi

# Step 6: Check /proc/acpi/call status
if [ -e /proc/acpi/call ]; then
    restore_fan_profile
    echo ""
    echo "============================================================"
    echo " [+] SUCCESS: /proc/acpi/call is ACTIVE (rw-rw-rw-)!"
    echo "     Boot service (acpi-call-loader.service) enabled with"
    echo "     SELinux modules_object_t + auto-rebuild on kernel update."
    echo "============================================================"
    exit 0
fi

if [ -n "${ERR_MSG}" ] && ! echo "${ERR_MSG}" | grep -qiE "Key was rejected|Required key not available|Operation not permitted"; then
    echo "[-] insmod failed: ${ERR_MSG}" >&2
    exit 1
fi

# If loading failed due to Secure Boot signature rejection
echo ""
echo "============================================================"
echo " [!] SECURE BOOT RESTRICTION DETECTED"
echo "============================================================"
echo " The Linux kernel blocked the module: 'Key was rejected by service'"
echo " This is standard when UEFI Secure Boot is enabled."
echo ""
echo " Choose one of the 2 options below to allow the driver:"
echo ""
echo " ------------------------------------------------------------"
echo " OPTION 1: Enroll the MOK Key (Keep Secure Boot Enabled)"
echo " ------------------------------------------------------------"
echo " We have prepared the signed key '${MOK_DER}'."
echo " To enroll it into your UEFI firmware:"
echo ""
echo "   sudo mokutil --import '${MOK_DER}'"
echo ""
echo " 1. Type a temporary password (e.g. 1234) when prompted."
echo " 2. Reboot your laptop: sudo reboot"
echo " 3. On reboot, a blue 'MokManager' screen appears:"
echo "      - Select: 'Enroll MOK'"
echo "      - Select: 'Continue' -> 'Yes'"
echo "      - Enter the password you chose (e.g. 1234)"
echo "      - Select: 'Reboot'"
echo " Once rebooted, the driver will load automatically on every boot!"
echo ""
echo " ------------------------------------------------------------"
echo " OPTION 2: Disable Secure Boot in BIOS (Instant, no prompt)"
echo " ------------------------------------------------------------"
echo " 1. Restart laptop and press F2 / Delete to enter BIOS."
echo " 2. Navigate to 'Security' -> 'Secure Boot Control' -> 'Disabled'."
echo " 3. Save & Exit (F10)."
echo " The driver will then work immediately without any signatures."
echo "============================================================"
exit 2
