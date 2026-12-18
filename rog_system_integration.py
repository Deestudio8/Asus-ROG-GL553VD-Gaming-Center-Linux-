#!/usr/bin/env python3
"""
ASUS ROG Control Center - Bazzite Permanent Installer & KDE ROG Key Integration
Handles permanent installation to ~/.local/share/rog-control-center,
desktop entry creation, autostart (--tray), and KDE Plasma 6 ROG Key binding.
"""

import os
import sys
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple


APP_ID = "rog-control-center"
APP_NAME = "ROG Control Center"
INSTALL_DIR = Path.home() / ".local" / "share" / APP_ID
BIN_DIR = Path.home() / ".local" / "bin"
APPS_DIR = Path.home() / ".local" / "share" / "applications"
ICONS_DIR = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
AUTOSTART_DIR = Path.home() / ".config" / "autostart"
DESKTOP_FILE = APPS_DIR / f"{APP_ID}.desktop"
AUTOSTART_FILE = AUTOSTART_DIR / f"{APP_ID}.desktop"
BIN_GUI = BIN_DIR / APP_ID
BIN_CLI = BIN_DIR / "rog-fan-cli"
ICON_TARGET = ICONS_DIR / f"{APP_ID}.svg"

# Default ASUS ROG key mappings on Linux (hid-asus / asus-nb-wmi):
#   XF86Launch3 (KEY_PROG3, 0x38 on hid_asus 0B05:1854) -> Qt "Launch (4)"
#   XF86Launch1 (KEY_PROG1, asus-nb-wmi)               -> Qt "Launch (2)"
#   Key_Launch1 / XF86Launch0                          -> Qt "Launch (1)"
#   Plus Meta+Shift+R as universal fallback hotkey
DEFAULT_ROG_SHORTCUTS = ["Launch (4)", "Launch (2)", "Launch (1)", "Meta+Shift+R"]

APP_FILES = [
    "rog_fan_engine.py",
    "rog_telemetry.py",
    "rog_gpu_oc.py",
    "rog_gpu_stress.py",
    "rog_cpu_tune.py",
    "rog_advanced_pages.py",
    "rog_aura.py",
    "rog_rgb_animator.py",
    "rog_screen_helper.py",
    "rog_widgets.py",
    "rog_system_integration.py",
    "rog_fan_gui.py",
    "rog_fan_cli.py",
    "rog_fan_daemon.py",
    "rog-fan-icon.svg",
    "setup-acpi-call.sh",
    "enroll-mok.sh",
    "README.md",
]

OPTIONAL_FILES = ["MOK.der", "MOK.priv", "config.json"]


def get_source_dir() -> Path:
    return Path(__file__).resolve().parent


def is_permanently_installed() -> bool:
    venv_ok = (
        any((INSTALL_DIR / ".venv").glob("lib*/python*/site-packages/PySide6/__init__.py"))
        and any((INSTALL_DIR / ".venv").glob("lib*/python*/site-packages/shiboken6/__init__.py"))
    )
    return (
        (INSTALL_DIR / "rog_fan_gui.py").exists()
        and (INSTALL_DIR / ".venv" / "bin" / "python").exists()
        and venv_ok
        and BIN_GUI.exists()
        and DESKTOP_FILE.exists()
    )


def is_running_from_installed() -> bool:
    try:
        return get_source_dir().resolve() == INSTALL_DIR.resolve()
    except Exception:
        return False


def is_autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def _copy_venv_packages(src_venv: Path, dst_venv: Path) -> Tuple[bool, str]:
    """Creates a clean Python venv at dst_venv and populates PySide6 from src_venv (or pip)."""
    sys_python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable

    if not (dst_venv / "bin" / "python").exists():
        res = subprocess.run([sys_python, "-m", "venv", str(dst_venv)], capture_output=True, text=True)
        if res.returncode != 0:
            return False, f"Failed to create venv: {res.stderr.strip()}"

    # Find site-packages in dst_venv (prefer lib64 on Fedora/Bazzite, fallback to lib)
    dst_sp_list = list((dst_venv / "lib64").glob("python*/site-packages")) + list((dst_venv / "lib").glob("python*/site-packages"))
    if not dst_sp_list:
        return False, "Could not locate site-packages in target venv."
    dst_sp = dst_sp_list[0]

    # Check if PySide6 + shiboken6 genuinely work in dst_venv (avoid false positive on partial PEP-420 dir)
    verify_cmd = "import PySide6, PySide6.QtWidgets, PySide6.QtNetwork, shiboken6"
    chk = subprocess.run([str(dst_venv / "bin" / "python"), "-c", verify_cmd], capture_output=True)
    if chk.returncode == 0 and (dst_sp / "PySide6" / "__init__.py").exists():
        return True, "Virtual environment ready."

    # Copy site-packages from source .venv (works completely offline!)
    src_sp_candidates = list((src_venv / "lib64").glob("python*/site-packages")) + list((src_venv / "lib").glob("python*/site-packages"))
    for src_sp in src_sp_candidates:
        for item in src_sp.iterdir():
            if item.name.lower().startswith(("pyside6", "shiboken6")):
                target = dst_sp / item.name
                if target.exists():
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                if item.is_dir():
                    shutil.copytree(item, target, symlinks=True)
                else:
                    shutil.copy2(item, target)

    chk2 = subprocess.run([str(dst_venv / "bin" / "python"), "-c", verify_cmd], capture_output=True)
    if chk2.returncode == 0 and (dst_sp / "PySide6" / "__init__.py").exists():
        return True, "Virtual environment & PySide6 installed."

    # Fallback to pip install if source venv wasn't available
    pip_res = subprocess.run(
        [str(dst_venv / "bin" / "pip"), "install", "PySide6"],
        capture_output=True,
        text=True,
    )
    if pip_res.returncode == 0:
        return True, "Installed PySide6 via pip."

    return False, f"PySide6 setup failed: {pip_res.stderr.strip()}"


def write_desktop_entry(shortcuts: Optional[List[str]] = None) -> None:
    APPS_DIR.mkdir(parents=True, exist_ok=True)
    sc_list = shortcuts if shortcuts else DEFAULT_ROG_SHORTCUTS
    sc_str = ",".join(sc_list)

    exec_cmd = f'"{BIN_GUI}" --toggle' if BIN_GUI.exists() else f'"{sys.executable}" "{get_source_dir() / "rog_fan_gui.py"}" --toggle'
    icon_val = str(ICON_TARGET) if ICON_TARGET.exists() else str(get_source_dir() / "rog-fan-icon.svg")

    content = (
        "[Desktop Entry]\n"
        f"Name={APP_NAME}\n"
        "GenericName=ASUS ROG Hardware & Fan Control Center\n"
        "Comment=Full ROG Control Center: Fan Curves, CPU/GPU, Memory, Storage & Temperatures\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "Type=Application\n"
        "Categories=System;HardwareSettings;Monitor;Settings;Utility;\n"
        "Keywords=asus;rog;fan;control;gaming;center;cpu;gpu;memory;storage;temperature;\n"
        "StartupNotify=false\n"
        f"StartupWMClass={APP_ID}\n"
        f"X-KDE-Shortcuts={sc_str}\n"
    )
    DESKTOP_FILE.write_text(content, encoding="utf-8")
    os.chmod(DESKTOP_FILE, 0o755)


def set_autostart(enabled: bool) -> Tuple[bool, str]:
    try:
        if enabled:
            AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
            exec_cmd = f'"{BIN_GUI}" --tray' if BIN_GUI.exists() else f'"{sys.executable}" "{get_source_dir() / "rog_fan_gui.py"}" --tray'
            icon_val = str(ICON_TARGET) if ICON_TARGET.exists() else str(get_source_dir() / "rog-fan-icon.svg")
            content = (
                "[Desktop Entry]\n"
                f"Name={APP_NAME}\n"
                "Comment=Start ROG Control Center minimized in system tray for instant ROG Key launch\n"
                f"Exec={exec_cmd}\n"
                f"Icon={icon_val}\n"
                "Terminal=false\n"
                "Type=Application\n"
                "X-KDE-autostart-after=panel\n"
            )
            AUTOSTART_FILE.write_text(content, encoding="utf-8")
            return True, "Autostart minimized to system tray enabled."
        else:
            if AUTOSTART_FILE.exists():
                AUTOSTART_FILE.unlink()
            return True, "Autostart disabled."
    except Exception as e:
        return False, str(e)


def get_bound_kde_shortcuts() -> List[str]:
    """Reads currently registered KDE global shortcuts for rog-control-center.desktop."""
    kread = shutil.which("kreadconfig6") or shutil.which("kreadconfig5")
    if not kread:
        return []
    try:
        res = subprocess.run(
            [kread, "--file", "kglobalshortcutsrc", "--group", "services", "--group", f"{APP_ID}.desktop", "--key", "_launch"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        raw = res.stdout.strip()
        if not raw or raw == "none":
            return []
        # Format in kglobalshortcutsrc: active_shortcuts\t...,default,friendly
        active_part = raw.split(",")[0]
        return [s.strip() for s in active_part.split("\t") if s.strip() and s.strip().lower() != "none"]
    except Exception:
        return []


def bind_rog_key_kde(shortcuts: Optional[List[str]] = None) -> Tuple[bool, str]:
    """Registers the ROG key shortcut in KDE Plasma 6 for launching/toggling ROG Control Center."""
    sc_list = [s.strip() for s in (shortcuts or DEFAULT_ROG_SHORTCUTS) if s.strip()]
    if not sc_list:
        sc_list = list(DEFAULT_ROG_SHORTCUTS)

    # 1. Update .desktop X-KDE-Shortcuts
    try:
        write_desktop_entry(sc_list)
    except Exception as e:
        return False, f"Failed writing desktop entry: {e}"

    # 2. Refresh KDE desktop cache
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(APPS_DIR)], capture_output=True)
    if shutil.which("kbuildsycoca6"):
        subprocess.run(["kbuildsycoca6", "--noincremental"], capture_output=True)

    # 3. Write KDE kglobalshortcutsrc
    kwrite = shutil.which("kwriteconfig6") or shutil.which("kwriteconfig5")
    if kwrite:
        tab_joined = "\t".join(sc_list)
        # Format: ActiveShortcuts,DefaultShortcut,Description
        val = f"{tab_joined},{sc_list[0]},Launch {APP_NAME}"
        res = subprocess.run(
            [kwrite, "--file", "kglobalshortcutsrc", "--group", "services", "--group", f"{APP_ID}.desktop", "--key", "_launch", val],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            return False, f"kwriteconfig6 failed: {res.stderr.strip()}"

    # 4. Ask kglobalaccel daemon via DBus to reload configuration (if running in desktop session)
    if shutil.which("gdbus"):
        subprocess.run(
            [
                "gdbus", "call", "--session",
                "--dest", "org.kde.kglobalaccel",
                "--object-path", "/kglobalaccel",
                "--method", "org.kde.KGlobalAccel.blockGlobalShortcuts", "false",
            ],
            capture_output=True,
        )
        # Trigger systemd user kglobalaccel restart cleanly only if running under systemd user session
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "try-restart", "plasma-kglobalaccel.service"], capture_output=True)

    return True, f"Bound KDE shortcut(s): {', '.join(sc_list)}"


def install_permanently_on_bazzite(
    shortcuts: Optional[List[str]] = None,
    enable_autostart: bool = True,
) -> Tuple[bool, str]:
    """
    Installs ROG Control Center permanently to ~/.local/share/rog-control-center,
    creates ~/.local/bin launchers, desktop file, SVG icon, and binds the ROG Key.
    """
    src_dir = get_source_dir()
    try:
        INSTALL_DIR.mkdir(parents=True, exist_ok=True)
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        ICONS_DIR.mkdir(parents=True, exist_ok=True)
        APPS_DIR.mkdir(parents=True, exist_ok=True)

        if src_dir.resolve() != INSTALL_DIR.resolve():
            for fname in APP_FILES:
                src_f = src_dir / fname
                if src_f.exists():
                    shutil.copy2(src_f, INSTALL_DIR / fname)
            for fname in OPTIONAL_FILES:
                src_f = src_dir / fname
                if src_f.exists() and not (INSTALL_DIR / fname).exists():
                    shutil.copy2(src_f, INSTALL_DIR / fname)

            src_acpi = src_dir / "acpi_call"
            dst_acpi = INSTALL_DIR / "acpi_call"
            if src_acpi.exists():
                if dst_acpi.exists():
                    shutil.rmtree(dst_acpi)
                shutil.copytree(src_acpi, dst_acpi, symlinks=True)

            for sh_name in ("setup-acpi-call.sh", "enroll-mok.sh"):
                p = INSTALL_DIR / sh_name
                if p.exists():
                    os.chmod(p, 0o755)

        # Install icon & refresh icon cache
        icon_src = INSTALL_DIR / "rog-fan-icon.svg"
        if icon_src.exists():
            shutil.copy2(icon_src, ICON_TARGET)
            if shutil.which("gtk-update-icon-cache"):
                subprocess.run(
                    ["gtk-update-icon-cache", "-f", "-t", str(ICONS_DIR.parent.parent)],
                    capture_output=True,
                )

        # Setup venv inside INSTALL_DIR
        ok_venv, venv_msg = _copy_venv_packages(src_dir / ".venv", INSTALL_DIR / ".venv")
        if not ok_venv:
            return False, venv_msg

        venv_py = INSTALL_DIR / ".venv" / "bin" / "python"

        # Create ~/.local/bin/rog-control-center wrapper
        BIN_GUI.write_text(
            "#!/usr/bin/env bash\n"
            f'exec "{venv_py}" "{INSTALL_DIR / "rog_fan_gui.py"}" "$@"\n',
            encoding="utf-8",
        )
        os.chmod(BIN_GUI, 0o755)

        # Create ~/.local/bin/rog-fan-cli wrapper
        BIN_CLI.write_text(
            "#!/usr/bin/env bash\n"
            f'exec "{venv_py}" "{INSTALL_DIR / "rog_fan_cli.py"}" "$@"\n',
            encoding="utf-8",
        )
        os.chmod(BIN_CLI, 0o755)

        # Desktop entry + KDE ROG Key binding
        ok_kde, kde_msg = bind_rog_key_kde(shortcuts)

        # Autostart tray option
        if enable_autostart:
            set_autostart(True)

        return True, (
            f"Installed permanently to {INSTALL_DIR}.\n"
            f"Launcher: {BIN_GUI}\n"
            f"{kde_msg}"
        )
    except Exception as e:
        return False, f"Installation failed: {e}"


def get_acpi_boot_service_status() -> Tuple[bool, str]:
    """Checks whether acpi-call-loader.service is installed, enabled, and up to date."""
    unit_path = Path("/etc/systemd/system/acpi-call-loader.service")
    if not unit_path.exists():
        return False, "Boot service not installed"

    enabled = False
    try:
        res = subprocess.run(
            ["systemctl", "is-enabled", "acpi-call-loader.service"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        enabled = res.returncode == 0 and res.stdout.strip() == "enabled"
    except Exception:
        pass

    try:
        unit_txt = unit_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        unit_txt = ""

    has_boot_script = "setup-acpi-call.sh" in unit_txt and "--boot" in unit_txt
    if enabled and has_boot_script:
        return True, "Boot persistence active (auto-rebuilds on kernel updates)"
    if enabled:
        return False, "Boot service needs update (SELinux & kernel-update fix pending)"
    return False, "Boot service disabled"


def uninstall_from_bazzite() -> Tuple[bool, str]:
    """Removes user-level permanent installation files."""
    try:
        for p in (BIN_GUI, BIN_CLI, DESKTOP_FILE, AUTOSTART_FILE, ICON_TARGET):
            if p.exists():
                p.unlink()
        if INSTALL_DIR.exists() and not is_running_from_installed():
            shutil.rmtree(INSTALL_DIR)
        if shutil.which("update-desktop-database"):
            subprocess.run(["update-desktop-database", str(APPS_DIR)], capture_output=True)
        if shutil.which("kbuildsycoca6"):
            subprocess.run(["kbuildsycoca6", "--noincremental"], capture_output=True)
        return True, "Removed permanent user installation."
    except Exception as e:
        return False, f"Uninstall error: {e}"
