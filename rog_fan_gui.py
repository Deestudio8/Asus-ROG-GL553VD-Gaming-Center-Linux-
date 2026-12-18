#!/usr/bin/env python3
"""
ASUS ROG Control Center - Gaming Center / Armoury Crate Edition for Bazzite Linux
Full hardware control & monitoring suite:
  1. Fan Control (ACPI EC Overboost, 4 Quick Profiles, 8-Level Curve Editor, Rescue)
  2. Memory Monitor (RAM breakdown, ZRAM/Swap, live history)
  3. Storage Monitor (Physical drives, Read/Write MB/s, NVMe temps, mounted volumes)
  4. CPU Monitor (Aggregate + Per-Core utilization, frequencies, core temps, governor)
  5. Temperature Monitor (CPU Package/Cores, NVIDIA GPU, NVMe, Chipset, ACPI)
  6. GPU Monitor (NVIDIA dGPU clocks/VRAM/load/P-state + Intel iGPU frequency)
  7. Permanent Bazzite Installation, System Tray, Single-Instance IPC & ROG Key Binding
"""

import os
import sys
import math
import time
import threading
import tempfile
import argparse
import subprocess
from typing import Dict, List, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, QTimer, QThread, Signal, QSize
from PySide6.QtGui import QIcon, QAction, QPixmap, QColor
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QFrame, QGridLayout, QStackedWidget,
    QScrollArea, QMessageBox, QDialog, QCheckBox, QSystemTrayIcon, QMenu,
    QSizePolicy, QComboBox, QColorDialog
)

from rog_fan_engine import RogFanEngine, PRESET_PROFILES, MAX_FAN_RPM, EC_TRIP_POINTS_COUNT
from rog_widgets import (
    ROG_STYLESHEET, CircularGauge, CurveBarChart, LiveHistoryChart,
    UsageBar, StackedMemoryBar, KeyCaptureDialog, OcConfirmDialog,
    AuraKeyboardPreview, make_rog_icon
)
import rog_system_integration as sysint
import rog_gpu_oc
from rog_gpu_stress import OpenClGpuStressRunner
from rog_aura import AuraKeyboardController, parse_hex_color, rgb_to_hex
from rog_rgb_animator import ScreenAmbientWorker, _boost_screen_rgb, _lerp_rgb, _hsv_rgb
from rog_advanced_pages import (
    HwinfoSensorsPage, HardwareExplorerPage, BatteryPowerPage,
    ProcessMonitorPage, TuningAlertsPage, MiniOverlayHud
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.join(SCRIPT_DIR, "rog-fan-icon.svg")
IPC_SERVER_NAME = "rog-control-center-ipc"


def _format_uptime(seconds: int) -> str:
    days, rem = divmod(max(0, seconds), 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


class GpuOcWorker(QThread):
    """Runs privileged NVML overclock helper with 15-second auto-revert protection."""

    applied_signal = Signal(bool, str)
    finished_signal = Signal(str)

    def __init__(self, core_mhz: int, mem_mhz: int, confirm_file: str, parent=None):
        super().__init__(parent)
        self.core_mhz = core_mhz
        self.mem_mhz = mem_mhz
        self.confirm_file = confirm_file

    def run(self):
        helper = os.path.join(SCRIPT_DIR, "rog_gpu_oc.py")
        cmd = [
            "pkexec", sys.executable, helper,
            "--test",
            "--core", str(self.core_mhz),
            "--mem", str(self.mem_mhz),
            "--timeout", "15",
            "--confirm-file", self.confirm_file,
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            emitted = False
            if proc.stdout:
                for line in proc.stdout:
                    s = line.strip()
                    if s.startswith("APPLIED_OK:"):
                        emitted = True
                        self.applied_signal.emit(True, s.split(":", 1)[1])
                    elif s.startswith("ERROR:"):
                        emitted = True
                        self.applied_signal.emit(False, s.split(":", 1)[1])
                    elif s in ("KEPT", "REVERTED:TIMEOUT", "REVERTED:REVERT"):
                        self.finished_signal.emit(s)

            rc = proc.wait()
            if not emitted:
                err = proc.stderr.read().strip() if proc.stderr else ""
                self.applied_signal.emit(False, err or f"Authorization canceled or failed (code {rc}).")
        except Exception as e:
            self.applied_signal.emit(False, str(e))


class GpuStressWorker(QThread):
    """Runs OpenCL GPU stress & VRAM verification off the UI thread."""

    progress_signal = Signal(dict)
    finished_signal = Signal(dict)
    error_signal = Signal(str)

    def __init__(self, mode: str, duration_s: int, max_temp_c: int, parent=None):
        super().__init__(parent)
        self.runner = OpenClGpuStressRunner(
            mode=mode,
            duration_s=duration_s,
            max_temp_c=max_temp_c,
            on_progress=lambda p: self.progress_signal.emit(p),
        )

    def update_temp(self, temp_c: int):
        self.runner.update_live_temp(temp_c)

    def stop(self):
        self.runner.stop()
        self.wait(3000)

    def run(self):
        try:
            res = self.runner.run()
            self.finished_signal.emit(res)
        except Exception as e:
            self.error_signal.emit(str(e))


class InstallWorker(QThread):
    """Runs permanent Bazzite installation off the UI thread."""

    finished_signal = Signal(bool, str)

    def __init__(self, enable_autostart: bool, parent=None):
        super().__init__(parent)
        self.enable_autostart = enable_autostart

    def run(self):
        ok, msg = sysint.install_permanently_on_bazzite(
            enable_autostart=self.enable_autostart
        )
        self.finished_signal.emit(ok, msg)


class TelemetryWorker(QThread):
    """Polls hardware telemetry off the UI thread every second so the GUI stays 60fps smooth."""

    snapshot_ready = Signal(dict)

    def __init__(self, engine: RogFanEngine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._running = True

    def stop(self):
        self._running = False
        self.wait(1500)

    def run(self):
        while self._running:
            try:
                snap = self.engine.get_full_control_center_status()
                self.snapshot_ready.emit(snap)
            except Exception:
                pass
            for _ in range(10):
                if not self._running:
                    break
                self.msleep(100)


class AuraSlowWorker(QThread):
    """Non-blocking background writer for ASUS GL553VD 0xB4 commits (~682ms hardware commit)."""

    def __init__(self, aura_ctrl: AuraKeyboardController, parent=None):
        super().__init__(parent)
        self.aura = aura_ctrl
        self._cond = threading.Condition()
        self._running = True
        self._pending: Optional[List[Tuple[int, int, int]]] = None

    def submit_zones(self, zones_rgb: List[Tuple[int, int, int]]):
        with self._cond:
            self._pending = list(zones_rgb)
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._running = False
            self._cond.notify()
        self.wait(2000)

    def run(self):
        while True:
            with self._cond:
                while self._running and self._pending is None:
                    self._cond.wait(timeout=0.5)
                if not self._running:
                    break
                zones = self._pending
                self._pending = None
            if zones:
                try:
                    self.aura.apply_zones_live(zones)
                except Exception:
                    pass


class RogControlCenterWindow(QMainWindow):
    def __init__(self, start_in_tray: bool = False):
        super().__init__()
        self.engine = RogFanEngine()
        self.aura = AuraKeyboardController()
        self.setWindowTitle("ASUS ROG Control Center")
        self.resize(1180, 780)
        self.setMinimumSize(980, 680)
        self.setStyleSheet(ROG_STYLESHEET)

        if os.path.exists(ICON_PATH):
            self.setWindowIcon(QIcon(ICON_PATH))

        self._nav_buttons: Dict[str, QPushButton] = {}
        self._page_indices: Dict[str, int] = {}
        self._profile_buttons: Dict[str, QPushButton] = {}
        self._dash_profile_buttons: Dict[str, QPushButton] = {}
        self._curve_sliders: List[QSlider] = []
        self._curve_labels: List[QLabel] = []
        self._core_widgets: List[Dict] = []
        self._kbd_buttons: List[QPushButton] = []
        self._last_snapshot: Optional[Dict] = None
        self._force_quit = False

        # Non-blocking slow 4-zone ambient/thermal sync for ASUS Aura Core
        self._aura_slow_mode = "off"
        self._aura_slow_worker: Optional[AuraSlowWorker] = None
        self._aura_screen_worker: Optional[ScreenAmbientWorker] = None
        self._aura_slow_phase = 0.0
        self._aura_last_commit_t = 0.0
        self._aura_last_live_zones: Optional[List[Tuple[int, int, int]]] = None
        self._aura_slow_timer = QTimer(self)
        self._aura_slow_timer.timeout.connect(self._on_aura_slow_timer_tick)

        # Debounced fan boost timer
        self._boost_timer = QTimer(self)
        self._boost_timer.setSingleShot(True)
        self._boost_timer.timeout.connect(self._apply_debounced_boost)

        self._init_ui()
        self._init_tray()
        self._init_ipc_server()

        self.mini_hud = MiniOverlayHud()
        self.mini_hud.open_main_requested.connect(self._bring_to_front)

        # Sync initial fan profile state
        self._sync_active_profile_ui()
        self._refresh_integration_status()

        # Background telemetry worker
        self.worker = TelemetryWorker(self.engine, self)
        self.worker.snapshot_ready.connect(self._on_telemetry_snapshot)
        self.worker.start()

        if start_in_tray and QSystemTrayIcon.isSystemTrayAvailable():
            QTimer.singleShot(0, self.hide)

    # ==========================================================================
    # Single-Instance IPC & System Tray
    # ==========================================================================

    def _init_ipc_server(self):
        QLocalServer.removeServer(IPC_SERVER_NAME)
        self.ipc_server = QLocalServer(self)
        self.ipc_server.listen(IPC_SERVER_NAME)
        self.ipc_server.newConnection.connect(self._on_ipc_connection)

    def _on_ipc_connection(self):
        sock = self.ipc_server.nextPendingConnection()
        if not sock:
            return
        if sock.waitForReadyRead(300):
            cmd = bytes(sock.readAll()).decode("utf-8", errors="ignore").strip().upper()
            if cmd == "TOGGLE":
                self._toggle_window_visibility()
            else:
                self._bring_to_front()
        else:
            self._bring_to_front()
        sock.disconnectFromServer()

    def _bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _toggle_window_visibility(self):
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.hide()
            else:
                self.showMinimized()
        else:
            self._bring_to_front()

    def _toggle_mini_hud(self):
        if not hasattr(self, "mini_hud"):
            return
        if self.mini_hud.isVisible():
            self.mini_hud.hide()
        else:
            if self._last_snapshot:
                self.mini_hud.update_from_snapshot(self._last_snapshot)
            self.mini_hud.show()
            self.mini_hud.raise_()

    def _send_desktop_alert(self, title: str, body: str):
        if self.tray_icon and self.tray_icon.isVisible():
            self.tray_icon.showMessage(title, body, QSystemTrayIcon.MessageIcon.Warning, 5000)
        else:
            try:
                subprocess.Popen(["notify-send", "-u", "critical", title, body])
            except Exception:
                pass

    def _init_tray(self):
        self.tray_icon = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        icon = QIcon(ICON_PATH) if os.path.exists(ICON_PATH) else self.windowIcon()
        self.tray_icon = QSystemTrayIcon(icon, self)
        self.tray_icon.setToolTip("ASUS ROG Control Center")

        menu = QMenu()
        show_act = QAction("Open ROG Control Center", self)
        show_act.triggered.connect(self._bring_to_front)
        menu.addAction(show_act)

        hud_act = QAction("Toggle Mini ROG HUD", self)
        hud_act.triggered.connect(self._toggle_mini_hud)
        menu.addAction(hud_act)
        menu.addSeparator()

        for pid, label in [
            ("silent", "Profile: Silent"),
            ("balanced", "Profile: Balanced"),
            ("performance", "Profile: Gaming"),
            ("turbo", "Profile: 100% Overboost"),
        ]:
            act = QAction(label, self)
            act.triggered.connect(lambda checked=False, p=pid: self._on_profile_selected(p))
            menu.addAction(act)

        menu.addSeparator()
        fix_act = QAction("Fix Stuck Fan", self)
        fix_act.triggered.connect(self._on_fix_stuck_fan_clicked)
        menu.addAction(fix_act)

        quit_act = QAction("Quit", self)
        quit_act.triggered.connect(self._quit_application)
        menu.addAction(quit_act)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._toggle_window_visibility()

    def _quit_application(self):
        self._force_quit = True
        self.close()

    def closeEvent(self, event):
        minimize_to_tray = self.engine.config.get("minimize_to_tray", True)
        if not self._force_quit and minimize_to_tray and self.tray_icon and self.tray_icon.isVisible():
            event.ignore()
            self.hide()
            return

        if getattr(self, "_stress_worker", None) and self._stress_worker.isRunning():
            self._stress_worker.stop()
        if getattr(self, "_stress_3d_proc", None) and self._stress_3d_proc.poll() is None:
            self._stress_3d_proc.terminate()
        self._stop_aura_slow_sync()
        if hasattr(self, "worker"):
            self.worker.stop()
        if hasattr(self, "mini_hud"):
            self.mini_hud.close()
        if hasattr(self, "ipc_server"):
            self.ipc_server.close()
        if self.tray_icon:
            self.tray_icon.hide()
        event.accept()

    # ==========================================================================
    # Main UI Shell (Sidebar + Topbar + Stacked Pages)
    # ==========================================================================

    def _init_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._create_sidebar())

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(18, 14, 18, 12)
        right_layout.setSpacing(12)

        right_layout.addWidget(self._create_header())

        self.driver_banner = self._create_driver_banner()
        right_layout.addWidget(self.driver_banner)

        self.pages = QStackedWidget()
        self._add_page("dashboard", self._build_dashboard_page())
        self._add_page("fan", self._build_fan_page())
        self._add_page("aura", self._build_aura_page())
        self._add_page("cpu", self._build_cpu_page())
        self._add_page("memory", self._build_memory_page())
        self._add_page("storage", self._build_storage_page())
        self._add_page("temps", self._build_temps_page())
        self._add_page("gpu", self._build_gpu_page())

        self.battery_page = BatteryPowerPage()
        self._add_page("battery", self.battery_page)

        self.sensors_page = HwinfoSensorsPage()
        self._add_page("sensors", self.sensors_page)

        self.bus_page = HardwareExplorerPage(self.engine.telemetry)
        self._add_page("bus", self.bus_page)

        self.process_page = ProcessMonitorPage(self.engine.telemetry)
        self._add_page("processes", self.process_page)

        self.tuning_page = TuningAlertsPage(self.engine, self.aura, SCRIPT_DIR)
        self.tuning_page.test_alert_requested.connect(
            lambda: self._send_desktop_alert("ROG Thermal Alert Test", "Desktop thermal warning notifications are active!")
        )
        self._add_page("tuning", self.tuning_page)

        self._add_page("hwinfo", self._build_hwinfo_page())
        self._add_page("system", self._build_system_page())
        right_layout.addWidget(self.pages, stretch=1)

        right_layout.addWidget(self._create_footer())
        root.addWidget(right_container, stretch=1)

        self._switch_page("dashboard")

    def _wrap_scroll(self, widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

    def _add_page(self, key: str, widget: QWidget):
        idx = self.pages.addWidget(self._wrap_scroll(widget))
        self._page_indices[key] = idx

    def _create_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 16, 12, 14)
        layout.setSpacing(4)

        # ROG Emblem + Brand Header
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_lbl = QLabel()
        if os.path.exists(ICON_PATH):
            logo_lbl.setPixmap(QIcon(ICON_PATH).pixmap(32, 32))
        brand_row.addWidget(logo_lbl)

        brand_txt = QVBoxLayout()
        brand_txt.setSpacing(0)
        brand_top = QLabel("REPUBLIC OF GAMERS")
        brand_top.setStyleSheet("color: #ff003c; font-size: 9px; font-weight: bold; letter-spacing: 2px;")
        brand_main = QLabel("GAMING CENTER")
        brand_main.setStyleSheet("color: #ffffff; font-size: 15px; font-weight: bold; letter-spacing: 0.5px;")
        brand_txt.addWidget(brand_top)
        brand_txt.addWidget(brand_main)
        brand_row.addLayout(brand_txt)
        brand_row.addStretch()
        layout.addLayout(brand_row)

        self.sidebar_model_lbl = QLabel("GL553VD • Bazzite")
        self.sidebar_model_lbl.setStyleSheet("color: #6d7a96; font-size: 11px; margin-top: 2px; margin-bottom: 8px;")
        layout.addWidget(self.sidebar_model_lbl)

        sections = [
            ("COMMAND", [
                ("dashboard", "Dashboard"),
                ("fan", "Fan Control"),
                ("aura", "Aura Core RGB"),
            ]),
            ("LIVE TELEMETRY", [
                ("cpu", "CPU & Cores"),
                ("memory", "Memory"),
                ("storage", "Storage"),
                ("temps", "Temperatures"),
                ("gpu", "GPU & Overclock"),
                ("battery", "Battery & Power"),
            ]),
            ("HWiNFO & TUNING", [
                ("sensors", "HWiNFO Sensors"),
                ("bus", "Hardware Bus & Net"),
                ("processes", "Processes & VRAM"),
                ("tuning", "CPU Tuning & Alerts"),
                ("hwinfo", "CPU-Z / GPU-Z"),
                ("system", "System & ROG Key"),
            ]),
        ]

        for sec_title, items in sections:
            sec_lbl = QLabel(sec_title)
            sec_lbl.setStyleSheet(
                "color: #53607d; font-size: 10px; font-weight: bold; letter-spacing: 1.5px; "
                "margin-top: 8px; margin-bottom: 2px; padding-left: 4px;"
            )
            layout.addWidget(sec_lbl)
            for key, label in items:
                btn = QPushButton(f"  {label}")
                btn.setObjectName("nav_btn")
                btn.setIcon(make_rog_icon(key, "#7d89a8", 16))
                btn.setIconSize(QSize(16, 16))
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda checked=False, k=key: self._switch_page(k))
                self._nav_buttons[key] = btn
                layout.addWidget(btn)

        layout.addStretch()

        # Quick power pill in sidebar footer
        self.sidebar_power_card = QFrame()
        self.sidebar_power_card.setObjectName("subcard")
        p_layout = QVBoxLayout(self.sidebar_power_card)
        p_layout.setContentsMargins(10, 8, 10, 8)
        p_layout.setSpacing(3)
        self.sidebar_ac_lbl = QLabel("AC Power")
        self.sidebar_ac_lbl.setStyleSheet("font-weight: bold; font-size: 11px; color: #00e676;")
        self.sidebar_bat_lbl = QLabel("Battery: --%")
        self.sidebar_bat_lbl.setStyleSheet("font-size: 11px; color: #8c97b0;")
        p_layout.addWidget(self.sidebar_ac_lbl)
        p_layout.addWidget(self.sidebar_bat_lbl)
        layout.addWidget(self.sidebar_power_card)

        quit_btn = QPushButton("Quit Control Center")
        quit_btn.clicked.connect(self._quit_application)
        layout.addWidget(quit_btn)

        return sidebar

    def _switch_page(self, key: str):
        if key not in self._page_indices:
            return
        self.pages.setCurrentIndex(self._page_indices[key])
        titles = {
            "dashboard": ("System Overview", "Real-time ROG Telemetry & Quick Profiles"),
            "fan": ("Fan Control Center", "ACPI EC Overboost, Presets & 8-Level Thermal Curve"),
            "aura": ("ROG Aura Core RGB", "4-Zone Keyboard Lighting, Effects & Hardware EEPROM Sync"),
            "cpu": ("CPU & Per-Core Monitor", "Per-Thread Load, Frequencies, Governor & Temperatures"),
            "memory": ("Memory & Swap Monitor", "RAM Allocation Breakdown, Cache & ZRAM Swap"),
            "storage": ("Storage & Disk I/O", "Physical Drives, Live Read/Write Speed & Partitions"),
            "temps": ("Thermal Sensors", "CPU Cores, NVIDIA GPU, NVMe SSD & Chipset Temperatures"),
            "gpu": ("GPU Monitor & Safe Overclock", "NVIDIA dGPU, Intel iGPU & NVML Clock Offsets"),
            "battery": ("Battery Health & Power Analyzer", "Wear %, Cycles, Voltage/Wattage & Intel RAPL Domains"),
            "sensors": ("HWiNFO Live Sensor Table", "Real-Time Current / Min / Max / Avg Telemetry & CSV Logging"),
            "bus": ("Hardware Bus & Network Explorer", "PCIe, USB, Live TX/RX Network, Displays & Audio Tree"),
            "processes": ("Live Process & GPU Monitor", "Top CPU, RAM & NVIDIA GPU VRAM Consumers"),
            "tuning": ("CPU Tuning, Game Auto-Profiles & Alerts", "Intel P-State, Turbo Boost, Game Watcher & Thermal Warnings"),
            "hwinfo": ("CPU-Z & GPU-Z Hardware Info", "Deep Silicon, Cache, Mainboard, VBIOS, PCIe & Vulkan Specs"),
            "system": ("System Integration & ROG Key", "Permanent Bazzite Install, Tray & ROG Key Binding"),
        }
        title, sub = titles.get(key, ("ROG Control Center", ""))
        self.page_title_lbl.setText(title)
        self.page_subtitle_lbl.setText(sub)
        if key == "processes":
            self.process_page.refresh_processes()

        for k, btn in self._nav_buttons.items():
            active = (k == key)
            btn.setProperty("active", "true" if active else "false")
            btn.setIcon(make_rog_icon(k, "#ff2a55" if active else "#7d89a8", 16))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _create_header(self) -> QFrame:
        hud = QFrame()
        hud.setObjectName("hud_bar")
        h = QHBoxLayout(hud)
        h.setContentsMargins(16, 10, 16, 10)
        h.setSpacing(10)

        t_col = QVBoxLayout()
        t_col.setSpacing(1)
        self.page_title_lbl = QLabel("System Overview")
        self.page_title_lbl.setStyleSheet("font-size: 19px; font-weight: bold; color: #ffffff;")
        self.page_subtitle_lbl = QLabel("Real-time ROG Telemetry & Quick Profiles")
        self.page_subtitle_lbl.setStyleSheet("font-size: 11px; color: #7e8aa6;")
        t_col.addWidget(self.page_title_lbl)
        t_col.addWidget(self.page_subtitle_lbl)
        h.addLayout(t_col)

        h.addStretch()

        pill_style = (
            "background-color: #0b0f19; border: 1px solid #1e2840; "
            "padding: 5px 10px; border-radius: 6px; font-weight: bold; font-size: 11px;"
        )
        self.hud_fan_pill = QLabel("FAN: -- RPM")
        self.hud_fan_pill.setStyleSheet(pill_style + "color: #00d4ff;")
        self.hud_cpu_pill = QLabel("CPU: --°C")
        self.hud_cpu_pill.setStyleSheet(pill_style + "color: #00e676;")
        self.hud_gpu_pill = QLabel("GPU: --°C")
        self.hud_gpu_pill.setStyleSheet(pill_style + "color: #ffb300;")
        h.addWidget(self.hud_fan_pill)
        h.addWidget(self.hud_cpu_pill)
        h.addWidget(self.hud_gpu_pill)

        self.header_profile_badge = QLabel("BALANCED")
        self.header_profile_badge.setStyleSheet(
            "background-color: #161c2e; color: #00d4ff; border: 1px solid #283659; "
            "padding: 5px 11px; border-radius: 6px; font-weight: bold; font-size: 11px;"
        )
        h.addWidget(self.header_profile_badge)

        self.hud_toggle_btn = QPushButton("Mini HUD")
        self.hud_toggle_btn.setStyleSheet(
            "background-color: #161c2e; color: #ff4d73; border: 1px solid #592033; "
            "padding: 5px 10px; border-radius: 6px; font-weight: bold; font-size: 11px;"
        )
        self.hud_toggle_btn.clicked.connect(self._toggle_mini_hud)
        h.addWidget(self.hud_toggle_btn)

        self.status_badge = QLabel("● CHECKING")
        self.status_badge.setStyleSheet(
            "background-color: #1a2033; color: #a0aec0; border: 1px solid #2d3748; "
            "padding: 5px 11px; border-radius: 6px; font-weight: bold; font-size: 11px;"
        )
        h.addWidget(self.status_badge)

        return hud

    def _create_driver_banner(self) -> QFrame:
        banner = QFrame()
        banner.setObjectName("accent_card")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(14, 8, 14, 8)

        msg_box = QVBoxLayout()
        msg_title = QLabel("⚠️ ACPI Driver Module (/proc/acpi/call) Not Loaded")
        msg_title.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 13px;")
        msg_desc = QLabel("All hardware monitors are live. To adjust fan curves or Overboost RPM, activate the ACPI driver.")
        msg_desc.setStyleSheet("color: #b4bed4; font-size: 11px;")
        msg_box.addWidget(msg_title)
        msg_box.addWidget(msg_desc)
        layout.addLayout(msg_box)

        layout.addStretch()

        setup_btn = QPushButton("Activate ACPI Driver")
        setup_btn.setObjectName("rog_red_btn")
        setup_btn.clicked.connect(self._on_setup_driver_clicked)
        layout.addWidget(setup_btn)

        banner.setVisible(False)
        return banner

    def _create_footer(self) -> QWidget:
        footer = QWidget()
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 0, 0, 0)

        self.telemetry_info = QLabel("ASUS ROG Control Center • Bazzite Linux")
        self.telemetry_info.setStyleSheet("color: #636e85; font-size: 11px;")
        layout.addWidget(self.telemetry_info)
        layout.addStretch()

        self.refresh_lbl = QLabel("● Live Telemetry (1s)")
        self.refresh_lbl.setStyleSheet("color: #00d26a; font-size: 11px;")
        layout.addWidget(self.refresh_lbl)
        return footer

    # ==========================================================================
    # Page 1: Dashboard
    # ==========================================================================

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Row 1: 4 Hero Gauges
        gauges_card = QFrame()
        gauges_card.setObjectName("card")
        g_layout = QHBoxLayout(gauges_card)
        g_layout.setContentsMargins(14, 12, 14, 12)
        g_layout.setSpacing(14)

        self.dash_fan_gauge = CircularGauge("SYSTEM FAN", "RPM", 0, MAX_FAN_RPM, "#00c3ff", "rpm")
        self.dash_cpu_gauge = CircularGauge("CPU LOAD", "%", 0, 100, "#00d26a", "load")
        self.dash_gpu_gauge = CircularGauge("NVIDIA GPU", "°C", 30, 100, "#ffaa00", "temp")
        self.dash_mem_gauge = CircularGauge("MEMORY", "%", 0, 100, "#a855f7", "load")

        for g in (self.dash_fan_gauge, self.dash_cpu_gauge, self.dash_gpu_gauge, self.dash_mem_gauge):
            g_layout.addWidget(g)
        layout.addWidget(gauges_card)

        # Row 2: Live Dual History Graphs
        graphs_row = QHBoxLayout()
        graphs_row.setSpacing(12)

        load_card = QFrame()
        load_card.setObjectName("card")
        lc_l = QVBoxLayout(load_card)
        lc_l.setContentsMargins(12, 10, 12, 10)
        self.dash_load_chart = LiveHistoryChart(
            "WORKLOAD HISTORY (60s)",
            [("CPU", "#00d26a"), ("GPU", "#00c3ff"), ("RAM", "#a855f7")],
            min_val=0, max_val=100, unit="%",
        )
        lc_l.addWidget(self.dash_load_chart)
        graphs_row.addWidget(load_card)

        temp_card = QFrame()
        temp_card.setObjectName("card")
        tc_l = QVBoxLayout(temp_card)
        tc_l.setContentsMargins(12, 10, 12, 10)
        self.dash_temp_chart = LiveHistoryChart(
            "THERMAL HISTORY (60s)",
            [("CPU", "#ff4d6d"), ("GPU", "#ffaa00")],
            min_val=25, max_val=100, unit="°C",
        )
        tc_l.addWidget(self.dash_temp_chart)
        graphs_row.addWidget(temp_card)

        layout.addLayout(graphs_row)

        # Row 3: Quick Fan Control + Quick Hardware Cards
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        quick_fan_card = QFrame()
        quick_fan_card.setObjectName("card")
        qf_l = QVBoxLayout(quick_fan_card)
        qf_l.setContentsMargins(14, 12, 14, 12)
        qf_l.setSpacing(10)

        qf_hdr = QHBoxLayout()
        qf_title = QLabel("QUICK FAN PROFILE & OVERBOOST")
        qf_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
        self.dash_boost_lbl = QLabel("AUTO (0%)")
        self.dash_boost_lbl.setStyleSheet("font-weight: bold; color: #ff3355; font-size: 12px;")
        qf_hdr.addWidget(qf_title)
        qf_hdr.addStretch()
        qf_hdr.addWidget(self.dash_boost_lbl)
        qf_l.addLayout(qf_hdr)

        self.dash_boost_slider = QSlider(Qt.Orientation.Horizontal)
        self.dash_boost_slider.setRange(0, 100)
        self.dash_boost_slider.valueChanged.connect(self._on_boost_slider_changed)
        qf_l.addWidget(self.dash_boost_slider)

        p_row = QHBoxLayout()
        p_row.setSpacing(8)
        for pid, title in [
            ("silent", "🔇 Silent"),
            ("balanced", "⚖️ Balanced"),
            ("performance", "🎮 Gaming"),
            ("turbo", "⚡ Overboost"),
        ]:
            b = QPushButton(title)
            b.setObjectName("profile_btn")
            b.clicked.connect(lambda checked=False, p=pid: self._on_profile_selected(p))
            self._dash_profile_buttons[pid] = b
            p_row.addWidget(b)
        qf_l.addLayout(p_row)
        bottom_row.addWidget(quick_fan_card, stretch=3)

        # Quick Snapshot Card (Storage, Kbd Backlight, Uptime)
        snap_card = QFrame()
        snap_card.setObjectName("card")
        sc_l = QVBoxLayout(snap_card)
        sc_l.setContentsMargins(14, 12, 14, 12)
        sc_l.setSpacing(8)

        sc_title = QLabel("HARDWARE HIGHLIGHTS")
        sc_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
        sc_l.addWidget(sc_title)

        self.dash_storage_lbl = QLabel("Storage: scanning...")
        self.dash_storage_lbl.setStyleSheet("color: #b4bed4; font-size: 12px;")
        self.dash_clocks_lbl = QLabel("Clocks: CPU -- MHz | GPU -- MHz")
        self.dash_clocks_lbl.setStyleSheet("color: #b4bed4; font-size: 12px;")
        sc_l.addWidget(self.dash_storage_lbl)
        sc_l.addWidget(self.dash_clocks_lbl)

        kbd_row = QHBoxLayout()
        kbd_lbl = QLabel("Keyboard LED:")
        kbd_lbl.setStyleSheet("color: #8c97b0; font-size: 12px;")
        kbd_row.addWidget(kbd_lbl)
        self._kbd_buttons.clear()
        for lvl, txt in [(0, "Off"), (1, "Low"), (2, "Med"), (3, "Max")]:
            kb = QPushButton(txt)
            kb.setPadding = 0
            kb.setStyleSheet("padding: 4px 10px; font-size: 11px;")
            kb.clicked.connect(lambda checked=False, lv=lvl: self._on_kbd_level_clicked(lv))
            self._kbd_buttons.append(kb)
            kbd_row.addWidget(kb)
        kbd_row.addStretch()
        sc_l.addLayout(kbd_row)

        bottom_row.addWidget(snap_card, stretch=2)
        layout.addLayout(bottom_row)
        layout.addStretch()
        return page

    # ==========================================================================
    # Page 2: Fan Control
    # ==========================================================================

    def _build_fan_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Gauges
        g_card = QFrame()
        g_card.setObjectName("card")
        g_l = QHBoxLayout(g_card)
        g_l.setContentsMargins(14, 12, 14, 12)
        self.fan_gauge = CircularGauge("SYSTEM FAN", "RPM", 0, MAX_FAN_RPM, "#00c3ff", "rpm")
        self.cpu_gauge = CircularGauge("CPU PACKAGE", "°C", 30, 100, "#00d26a", "temp")
        self.gpu_gauge = CircularGauge("NVIDIA GPU", "°C", 30, 100, "#ffaa00", "temp")
        g_l.addWidget(self.fan_gauge)
        g_l.addWidget(self.cpu_gauge)
        g_l.addWidget(self.gpu_gauge)
        layout.addWidget(g_card)

        # Overboost + Profiles
        boost_card = QFrame()
        boost_card.setObjectName("card")
        b_l = QVBoxLayout(boost_card)
        b_l.setContentsMargins(16, 14, 16, 14)
        b_l.setSpacing(10)

        top_row = QHBoxLayout()
        t_lbl = QLabel("FAN SPEED OVERBOOST")
        t_lbl.setStyleSheet("font-size: 14px; font-weight: bold; color: #ffffff; letter-spacing: 1px;")
        self.boost_val_label = QLabel("AUTO (0%)")
        self.boost_val_label.setStyleSheet("font-size: 14px; font-weight: bold; color: #ff3355;")
        top_row.addWidget(t_lbl)
        top_row.addStretch()
        top_row.addWidget(self.boost_val_label)
        b_l.addLayout(top_row)

        s_row = QHBoxLayout()
        s_row.addWidget(QLabel("Auto"))
        self.boost_slider = QSlider(Qt.Orientation.Horizontal)
        self.boost_slider.setRange(0, 100)
        self.boost_slider.valueChanged.connect(self._on_boost_slider_changed)
        s_row.addWidget(self.boost_slider)
        max_l = QLabel("100% Turbo")
        max_l.setStyleSheet("color: #ff0033; font-weight: bold;")
        s_row.addWidget(max_l)
        b_l.addLayout(s_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        for p_id, p_title, p_tip in [
            ("silent", "🔇 SILENT\n(Stealth)", "Quiet curve for coding, browsing & media"),
            ("balanced", "⚖️ BALANCED\n(ASUS Default)", "Standard ROG factory cooling"),
            ("performance", "🎮 GAMING\n(Performance)", "Aggressive cooling during gaming"),
            ("turbo", "⚡ OVERBOOST\n(100% Turbo)", "Instant ~5100 RPM Overboost"),
        ]:
            btn = QPushButton(p_title)
            btn.setObjectName("profile_btn")
            btn.setToolTip(p_tip)
            btn.clicked.connect(lambda checked=False, pid=p_id: self._on_profile_selected(pid))
            self._profile_buttons[p_id] = btn
            btn_row.addWidget(btn)
        b_l.addLayout(btn_row)
        layout.addWidget(boost_card)

        # 8-Level Thermal Curve Editor
        curve_card = QFrame()
        curve_card.setObjectName("card")
        c_l = QVBoxLayout(curve_card)
        c_l.setContentsMargins(16, 14, 16, 14)
        c_l.setSpacing(10)

        c_hdr = QLabel("CUSTOM 8-LEVEL ACPI THERMAL CURVE")
        c_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
        c_l.addWidget(c_hdr)

        self.curve_chart = CurveBarChart()
        c_l.addWidget(self.curve_chart)

        sliders_frame = QFrame()
        sliders_frame.setObjectName("subcard")
        sf_l = QHBoxLayout(sliders_frame)
        sf_l.setContentsMargins(10, 10, 10, 10)
        sf_l.setSpacing(14)

        current_curve = self.engine.config.get("custom_curve", PRESET_PROFILES["balanced"])
        self._curve_sliders.clear()
        self._curve_labels.clear()
        level_rpms = ["~2000", "~2600", "~3100", "~3600", "~4100", "~4500", "~4800", "~5100"]

        for i in range(EC_TRIP_POINTS_COUNT):
            col = QVBoxLayout()
            col.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.setSpacing(4)

            val_lbl = QLabel(f"{current_curve[i]}°C")
            val_lbl.setStyleSheet("font-weight: bold; color: #ff3355; font-size: 12px;")
            self._curve_labels.append(val_lbl)
            col.addWidget(val_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

            v_slider = QSlider(Qt.Orientation.Vertical)
            v_slider.setRange(35, 98)
            v_slider.setValue(current_curve[i])
            v_slider.setFixedHeight(105)
            v_slider.valueChanged.connect(lambda val, idx=i: self._on_curve_slider_changed(idx, val))
            self._curve_sliders.append(v_slider)
            col.addWidget(v_slider, alignment=Qt.AlignmentFlag.AlignCenter)

            lvl_lbl = QLabel(f"L{i+1}")
            lvl_lbl.setStyleSheet("color: #ffffff; font-size: 11px; font-weight: bold;")
            col.addWidget(lvl_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

            rpm_lbl = QLabel(level_rpms[i])
            rpm_lbl.setStyleSheet("color: #6d7b98; font-size: 9px;")
            col.addWidget(rpm_lbl, alignment=Qt.AlignmentFlag.AlignCenter)
            sf_l.addLayout(col)

        self.curve_chart.set_temps(current_curve)
        c_l.addWidget(sliders_frame)

        act_row = QHBoxLayout()
        apply_btn = QPushButton("Apply Custom Curve to ACPI")
        apply_btn.setObjectName("rog_red_btn")
        apply_btn.clicked.connect(self._apply_custom_curve)
        reset_btn = QPushButton("Reset to Factory Curve")
        reset_btn.clicked.connect(self._reset_curve_to_default)
        fix_btn = QPushButton("🛠️ Fix Stuck 100% Fan")
        fix_btn.clicked.connect(self._on_fix_stuck_fan_clicked)
        act_row.addWidget(apply_btn)
        act_row.addWidget(reset_btn)
        act_row.addStretch()
        act_row.addWidget(fix_btn)
        c_l.addLayout(act_row)

        layout.addWidget(curve_card)
        layout.addStretch()
        return page

    # ==========================================================================
    # Page 3: ROG Aura Core RGB Keyboard Control
    # ==========================================================================

    def _default_aura_cfg(self) -> Dict:
        saved = self.engine.config.get("aura", {})
        pk_level = self.engine.telemetry.get_power_and_kbd_telemetry().get("kbd_level", 3)
        valid_modes = {"static", "zones", "breathing", "zones_breathing", "cycle"}
        mode = saved.get("mode", "static")
        if mode == "rainbow":
            mode = "cycle"
        elif mode not in valid_modes:
            mode = "zones"
        return {
            "mode": mode,
            "color1": saved.get("color1", "#FF003C"),
            "color2": saved.get("color2", "#00D4FF"),
            "zones": list(saved.get("zones", ["#FF003C", "#FF5500", "#00D4FF", "#0066FF"])),
            "speed": saved.get("speed", "medium"),
            "sw_speed": int(saved.get("sw_speed", 7)),
            "direction": saved.get("direction", "right"),
            "brightness": saved.get("brightness", pk_level),
            "save_eeprom": saved.get("save_eeprom", True),
        }

    def _build_aura_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        self._aura_state = self._default_aura_cfg()
        self._aura_mode_buttons: Dict[str, QPushButton] = {}
        self._aura_bright_buttons: List[QPushButton] = []
        self._aura_zone_buttons: List[QPushButton] = []

        # 1. Interactive 4-Zone Keyboard Preview Card
        prev_card = QFrame()
        prev_card.setObjectName("card")
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("ROG AURA CORE • 4-ZONE KEYBOARD PREVIEW")
        title.setStyleSheet("font-weight: bold; font-size: 13px; color: #ff2a55; letter-spacing: 1px;")
        info = self.aura.get_device_info()
        dev_txt = f"● {info['device_name']} ({info['hidraw_path']})" if info["writable"] else "▲ Aura HID Not Writable"
        dev_col = "#00e676" if info["writable"] else "#ffaa00"
        self.aura_device_badge = QLabel(dev_txt)
        self.aura_device_badge.setStyleSheet(
            f"background-color: #0e1422; color: {dev_col}; border: 1px solid #222c45; "
            "padding: 4px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
        )
        init_btn = QPushButton("Re-Init ASUS HID (0x5A)")
        init_btn.setStyleSheet("padding: 4px 10px; font-size: 11px;")
        init_btn.clicked.connect(self._on_aura_reinit_clicked)
        hdr.addWidget(title)
        hdr.addStretch()
        hdr.addWidget(init_btn)
        hdr.addWidget(self.aura_device_badge)
        pl.addLayout(hdr)

        self.aura_preview = AuraKeyboardPreview()
        self.aura_preview.zone_clicked.connect(self._on_aura_zone_clicked)
        pl.addWidget(self.aura_preview)

        hint = QLabel(
            "GL553VD (0B05:1854) hardware supports Static, 4-Zone Static, Breathing, 4-Zone Breathing, "
            "and Global Color Cycle (Speed 1–10 maps to hardware bytes 0xE1–0xFF)."
        )
        hint.setStyleSheet("color: #7d89a3; font-size: 11px;")
        hint.setWordWrap(True)
        pl.addWidget(hint)
        layout.addWidget(prev_card)

        # 2. Effects & Color Configuration Card
        ctrl_card = QFrame()
        ctrl_card.setObjectName("card")
        cl = QVBoxLayout(ctrl_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(12)

        m_hdr = QLabel("GL553VD HARDWARE LIGHTING MODES")
        m_hdr.setStyleSheet("font-weight: bold; font-size: 12px; color: #ffffff; letter-spacing: 1px;")
        cl.addWidget(m_hdr)

        m_row = QHBoxLayout()
        m_row.setSpacing(6)
        for m_id, m_label in [
            ("static", "Static Color"),
            ("zones", "4-Zone Static"),
            ("breathing", "Breathing"),
            ("zones_breathing", "4-Zone Breathing"),
            ("cycle", "Color Cycle (Global)"),
        ]:
            btn = QPushButton(m_label)
            btn.setObjectName("profile_btn")
            btn.clicked.connect(lambda checked=False, mid=m_id: self._on_aura_mode_selected(mid))
            self._aura_mode_buttons[m_id] = btn
            m_row.addWidget(btn)
        cl.addLayout(m_row)

        # Color Pickers Row
        cols_grid = QGridLayout()
        cols_grid.setSpacing(10)

        self.aura_c1_btn = QPushButton("Primary Color")
        self.aura_c1_btn.clicked.connect(lambda: self._pick_aura_primary_color(1))
        self.aura_c2_btn = QPushButton("Secondary Color (Breathing)")
        self.aura_c2_btn.clicked.connect(lambda: self._pick_aura_primary_color(2))
        cols_grid.addWidget(self.aura_c1_btn, 0, 0, 1, 2)
        cols_grid.addWidget(self.aura_c2_btn, 0, 2, 1, 2)

        for z_idx in range(4):
            zb = QPushButton(f"Zone {z_idx + 1}")
            zb.clicked.connect(lambda checked=False, zi=z_idx: self._on_aura_zone_clicked(zi))
            self._aura_zone_buttons.append(zb)
            cols_grid.addWidget(zb, 1, z_idx)
        cl.addLayout(cols_grid)

        # Speed & Brightness Row
        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        self.aura_speed_lbl = QLabel(f"Speed: {self._aura_state['sw_speed']}/10")
        self.aura_speed_lbl.setStyleSheet("color: #dbe3f4; font-weight: bold; font-size: 12px;")
        self.aura_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.aura_speed_slider.setRange(1, 10)
        self.aura_speed_slider.setValue(self._aura_state["sw_speed"])
        self.aura_speed_slider.valueChanged.connect(self._on_aura_options_changed)
        self.aura_speed_slider.sliderReleased.connect(lambda: self._apply_aura_state(silent=True))

        opt_row.addWidget(self.aura_speed_lbl)
        opt_row.addWidget(self.aura_speed_slider, stretch=1)

        opt_row.addWidget(QLabel("Brightness:"))
        for lvl, lbl in [(0, "Off"), (1, "Low"), (2, "Med"), (3, "Max")]:
            bb = QPushButton(lbl)
            bb.setStyleSheet("padding: 5px 10px; font-size: 11px;")
            bb.clicked.connect(lambda checked=False, lv=lvl: self._on_aura_brightness_clicked(lv))
            self._aura_bright_buttons.append(bb)
            opt_row.addWidget(bb)
        cl.addLayout(opt_row)

        # Action Row + EEPROM Persistence
        act_row = QHBoxLayout()
        self.aura_eeprom_chk = QCheckBox("Save to Keyboard EEPROM (persist across sleep & reboot)")
        self.aura_eeprom_chk.setChecked(self._aura_state["save_eeprom"])
        self.aura_eeprom_chk.toggled.connect(self._on_aura_options_changed)
        act_row.addWidget(self.aura_eeprom_chk)
        act_row.addStretch()

        apply_aura_btn = QPushButton("Apply Aura Lighting")
        apply_aura_btn.setObjectName("rog_red_btn")
        apply_aura_btn.clicked.connect(self._apply_aura_state)
        act_row.addWidget(apply_aura_btn)
        cl.addLayout(act_row)
        layout.addWidget(ctrl_card)

        # 2b. Slow 4-Zone Ambient & Thermal Sync Card (~2.5s commit)
        slow_card = QFrame()
        slow_card.setObjectName("card")
        sl = QHBoxLayout(slow_card)
        sl.setContentsMargins(16, 10, 16, 10)
        sl.setSpacing(10)

        s_lbl = QLabel("4-ZONE THERMAL / AMBIENT SYNC (~2.5s STEP):")
        s_lbl.setStyleSheet("font-weight: bold; font-size: 12px; color: #00d4ff; letter-spacing: 0.5px;")
        self.aura_slow_combo = QComboBox()
        self.aura_slow_combo.setStyleSheet(
            "QComboBox { background-color: #0e1422; color: #ffffff; border: 1px solid #283554; "
            "border-radius: 6px; padding: 5px 10px; font-weight: bold; font-size: 12px; } "
            "QComboBox QAbstractItemView { background-color: #0e1422; color: #ffffff; selection-background-color: #ff003c; }"
        )
        for aid, aname in [
            ("off", "Off (Hardware Mode)"),
            ("aura_thermal", "Live CPU / GPU Thermal Map (Zones 1-2 CPU • 3-4 GPU)"),
            ("aura_screen", "Slow 4-Zone Screen Ambilight (Mirror Monitor)"),
            ("aura_rainbow_step", "Slow 4-Zone Aurora Drift (2.5s Step)"),
        ]:
            self.aura_slow_combo.addItem(aname, aid)
        self.aura_slow_combo.currentIndexChanged.connect(self._on_aura_slow_mode_changed)

        self.aura_slow_status = QLabel("Idle")
        self.aura_slow_status.setStyleSheet("color: #8f9bb8; font-size: 11px;")

        sl.addWidget(s_lbl)
        sl.addWidget(self.aura_slow_combo, stretch=1)
        sl.addWidget(self.aura_slow_status)
        layout.addWidget(slow_card)

        # 3. Quick ROG Aura Presets
        pre_card = QFrame()
        pre_card.setObjectName("card")
        prl = QVBoxLayout(pre_card)
        prl.setContentsMargins(16, 12, 16, 12)
        prl.setSpacing(8)
        pr_hdr = QLabel("QUICK AURA PRESETS")
        pr_hdr.setStyleSheet("font-weight: bold; font-size: 12px; color: #00d4ff; letter-spacing: 1px;")
        prl.addWidget(pr_hdr)

        pr_row = QHBoxLayout()
        pr_row.setSpacing(8)
        presets = [
            ("ROG Crimson", {"mode": "static", "color1": "#FF003C", "brightness": 3}),
            ("Cyber Cyan", {"mode": "static", "color1": "#00D4FF", "brightness": 3}),
            ("Toxic Green", {"mode": "static", "color1": "#00E676", "brightness": 3}),
            ("Sunset Gold", {"mode": "static", "color1": "#FF9100", "brightness": 3}),
            ("4-Zone ROG", {"mode": "zones", "zones": ["#FF003C", "#FF6600", "#00D4FF", "#0055FF"], "brightness": 3}),
            ("Color Cycle", {"mode": "cycle", "sw_speed": 7, "brightness": 3}),
            ("Stealth Off", {"brightness": 0}),
        ]
        for label, cfg in presets:
            pb = QPushButton(label)
            pb.setStyleSheet("padding: 6px 10px; font-size: 11px;")
            pb.clicked.connect(lambda checked=False, c=cfg: self._apply_aura_preset(c))
            pr_row.addWidget(pb)
        prl.addLayout(pr_row)
        layout.addWidget(pre_card)

        layout.addStretch()
        self._sync_aura_ui()
        return page

    def _on_aura_reinit_clicked(self):
        ok, msg = self.aura.initialize_keyboard()
        if ok:
            self._apply_aura_state(silent=True)
            self.aura_device_badge.setText("● RE-INITIALIZED (0x5A)")
        else:
            QMessageBox.warning(self, "Aura Re-Init Failed", msg)

    def _style_color_btn(self, btn: QPushButton, label: str, hex_col: str):
        c = QColor(hex_col)
        lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        fg = "#090b10" if lum > 145 else "#ffffff"
        btn.setText(f"{label}: {hex_col.upper()}")
        btn.setStyleSheet(
            f"background-color: {hex_col}; color: {fg}; border: 1px solid #ffffff; "
            "border-radius: 6px; padding: 7px 10px; font-weight: bold; font-size: 12px;"
        )

    def _sync_aura_ui(self):
        st = self._aura_state
        for mid, btn in self._aura_mode_buttons.items():
            btn.setProperty("active", "true" if mid == st["mode"] else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        self._style_color_btn(self.aura_c1_btn, "Primary", st["color1"])
        self._style_color_btn(self.aura_c2_btn, "Secondary", st["color2"])
        for i, zb in enumerate(self._aura_zone_buttons):
            self._style_color_btn(zb, f"Zone {i + 1}", st["zones"][i])

        self.aura_speed_slider.blockSignals(True)
        self.aura_speed_slider.setValue(int(st.get("sw_speed", 5)))
        self.aura_speed_slider.blockSignals(False)
        self.aura_speed_lbl.setText(f"Speed: {st.get('sw_speed', 5)}/10")

        for lvl, bb in enumerate(self._aura_bright_buttons):
            active = (lvl == st["brightness"])
            bb.setStyleSheet(
                f"padding: 5px 10px; font-size: 11px; "
                f"{'background-color: #ff003c; border: 1px solid #ffffff;' if active else ''}"
            )

        self.aura_preview.set_state(
            st["mode"], st["color1"], st["color2"], st["zones"],
            st["speed"], st["direction"], st["brightness"],
        )

    def _on_aura_mode_selected(self, mode_id: str):
        if getattr(self, "_aura_slow_mode", "off") != "off":
            self._reset_aura_slow_combo()
        self._aura_state["mode"] = mode_id
        self._sync_aura_ui()
        self._apply_aura_state(silent=True)

    def _pick_aura_primary_color(self, slot: int):
        cur = self._aura_state["color1"] if slot == 1 else self._aura_state["color2"]
        chosen = QColorDialog.getColor(QColor(cur), self, f"Select Aura Color {slot}")
        if chosen.isValid():
            hex_val = chosen.name().upper()
            if slot == 1:
                self._aura_state["color1"] = hex_val
            else:
                self._aura_state["color2"] = hex_val
            if self._aura_state["mode"] not in ("static", "breathing"):
                self._aura_state["mode"] = "static"
            self._sync_aura_ui()
            self._apply_aura_state(silent=True)

    def _on_aura_zone_clicked(self, zone_idx: int):
        cur = self._aura_state["zones"][zone_idx]
        chosen = QColorDialog.getColor(QColor(cur), self, f"Select Keyboard Zone {zone_idx + 1} Color")
        if chosen.isValid():
            self._aura_state["zones"][zone_idx] = chosen.name().upper()
            if self._aura_state["mode"] not in ("zones", "zones_breathing"):
                self._aura_state["mode"] = "zones"
            self._sync_aura_ui()
            self._apply_aura_state(silent=True)

    def _on_aura_options_changed(self):
        spd_val = self.aura_speed_slider.value()
        self._aura_state["sw_speed"] = spd_val
        self._aura_state["speed"] = "slow" if spd_val <= 3 else ("fast" if spd_val >= 8 else "medium")
        self._aura_state["save_eeprom"] = self.aura_eeprom_chk.isChecked()
        self._sync_aura_ui()

    def _on_aura_brightness_clicked(self, level: int):
        self._aura_state["brightness"] = level
        self.aura.set_brightness(level)
        self.engine.config["aura"] = dict(self._aura_state)
        self.engine.save_config()
        self._sync_aura_ui()

    def _apply_aura_preset(self, preset: Dict):
        if getattr(self, "_aura_slow_mode", "off") != "off":
            self._reset_aura_slow_combo()
        for k, v in preset.items():
            self._aura_state[k] = list(v) if isinstance(v, list) else v
        if preset.get("brightness", 3) > 0:
            self.aura.set_brightness(self._aura_state["brightness"])
            self._apply_aura_state(silent=True)
        else:
            self.aura.set_brightness(0)
            self.engine.config["aura"] = dict(self._aura_state)
            self.engine.save_config()
        self._sync_aura_ui()

    def _apply_aura_state(self, silent: bool = False):
        if self._aura_state["brightness"] > 0:
            self.aura.set_brightness(self._aura_state["brightness"])
        mode = self._aura_state.get("mode", "static")
        ok, msg = self.aura.apply_config(self._aura_state)
        self.engine.config["aura"] = dict(self._aura_state)
        self.engine.save_config()
        if not ok and not silent:
            QMessageBox.warning(self, "Aura Core Error", msg)
        elif ok and not silent:
            self.aura_device_badge.setText(f"● APPLIED ({mode.upper()})")

    # --- ASUS Aura Core Slow 4-Zone Thermal / Ambient Sync ---

    def _reset_aura_slow_combo(self):
        self._stop_aura_slow_sync()
        if hasattr(self, "aura_slow_combo"):
            self.aura_slow_combo.blockSignals(True)
            self.aura_slow_combo.setCurrentIndex(0)
            self.aura_slow_combo.blockSignals(False)
        if hasattr(self, "aura_slow_status"):
            self.aura_slow_status.setText("Idle")
            self.aura_slow_status.setStyleSheet("color: #8f9bb8; font-size: 11px;")

    def _stop_aura_slow_sync(self):
        self._aura_slow_mode = "off"
        if hasattr(self, "_aura_slow_timer"):
            self._aura_slow_timer.stop()
        if getattr(self, "_aura_screen_worker", None) is not None:
            self._aura_screen_worker.stop()
            self._aura_screen_worker = None
        if getattr(self, "_aura_slow_worker", None) is not None:
            self._aura_slow_worker.stop()
            self._aura_slow_worker = None

    def _ensure_aura_slow_worker(self):
        if self._aura_slow_worker is None:
            self._aura_slow_worker = AuraSlowWorker(self.aura, self)
            self._aura_slow_worker.start()

    def _on_aura_slow_mode_changed(self):
        mode = self.aura_slow_combo.currentData()
        self._stop_aura_slow_sync()
        self._aura_slow_mode = mode
        self._aura_last_live_zones = None
        self._aura_last_commit_t = 0.0

        if mode == "off":
            self.aura_slow_status.setText("Idle")
            self.aura_slow_status.setStyleSheet("color: #8f9bb8; font-size: 11px;")
            self._sync_aura_ui()
            self._apply_aura_state(silent=True)
            return

        if self._aura_state.get("brightness", 0) == 0:
            self._aura_state["brightness"] = 3
            self.aura.set_brightness(3)

        self._ensure_aura_slow_worker()
        if mode == "aura_thermal":
            self.aura_slow_status.setText("● Thermal Sync Active (~2.5s)")
            self.aura_slow_status.setStyleSheet("color: #00e676; font-size: 11px; font-weight: bold;")
            if self._last_snapshot:
                fan = self._last_snapshot.get("fan", {})
                dgpu = self._last_snapshot.get("dgpu", {})
                self._on_aura_telemetry_tick(fan.get("cpu_temp", 55), dgpu.get("temp_c", 50))
        elif mode == "aura_screen":
            token = str(self.engine.config.get("screen_cast_token", ""))
            self.aura_slow_status.setText("Select screen to mirror...")
            self.aura_slow_status.setStyleSheet("color: #00c3ff; font-size: 11px; font-weight: bold;")
            self._aura_screen_worker = ScreenAmbientWorker(restore_token=token, parent=self)
            self._aura_screen_worker.token_ready.connect(
                lambda tk: (self.engine.config.__setitem__("screen_cast_token", tk), self.engine.save_config()) if tk else None
            )
            self._aura_screen_worker.status_ready.connect(
                lambda _s: (
                    self.aura_slow_status.setText("● 4-Zone Screen Ambilight Active"),
                    self.aura_slow_status.setStyleSheet("color: #00e676; font-size: 11px; font-weight: bold;"),
                )
            )
            self._aura_screen_worker.error_signal.connect(self._on_aura_screen_error)
            self._aura_screen_worker.frame_ready.connect(self._on_aura_screen_frame)
            self._aura_screen_worker.start()
        elif mode == "aura_rainbow_step":
            self.aura_slow_status.setText("● 2.5s Aurora Drift Active")
            self.aura_slow_status.setStyleSheet("color: #00e676; font-size: 11px; font-weight: bold;")
            self._aura_slow_timer.start(2500)
            self._on_aura_slow_timer_tick()

    def _on_aura_screen_error(self, msg: str):
        self._reset_aura_slow_combo()
        self.aura_slow_status.setText(f"Screen: {msg[:34]}")
        self.aura_slow_status.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")

    def _maybe_commit_aura_zones(self, zones_rgb: List[Tuple[int, int, int]], min_delta: int = 18):
        if len(zones_rgb) != 4:
            return
        hex_zones = [rgb_to_hex(z) for z in zones_rgb]
        self.aura_preview.set_state("zones", hex_zones[0], hex_zones[3], hex_zones, "medium", "right", max(1, self._aura_state.get("brightness", 3)))
        now = time.monotonic()
        if now - self._aura_last_commit_t < 2.5:
            return
        if self._aura_last_live_zones is not None:
            max_diff = max(
                abs(a - b)
                for z_new, z_old in zip(zones_rgb, self._aura_last_live_zones)
                for a, b in zip(z_new, z_old)
            )
            if max_diff < min_delta:
                return
        self._aura_last_commit_t = now
        self._aura_last_live_zones = list(zones_rgb)
        if self.aura.is_available():
            self._ensure_aura_slow_worker()
            self._aura_slow_worker.submit_zones(zones_rgb)

    def _on_aura_telemetry_tick(self, cpu_temp: int, gpu_temp: int):
        if getattr(self, "_aura_slow_mode", "off") != "aura_thermal":
            return

        def _temp_col(t_c: int) -> Tuple[int, int, int]:
            ratio = max(0.0, min(1.0, (float(t_c) - 40.0) / 48.0))
            if ratio < 0.5:
                return _lerp_rgb((0, 210, 255), (255, 170, 0), ratio * 2.0)
            return _lerp_rgb((255, 170, 0), (255, 0, 40), (ratio - 0.5) * 2.0)

        c_cpu = _temp_col(cpu_temp)
        c_gpu = _temp_col(gpu_temp)
        self._maybe_commit_aura_zones([c_cpu, c_cpu, c_gpu, c_gpu], min_delta=18)

    def _on_aura_screen_frame(self, grid_bytes: bytes):
        if getattr(self, "_aura_slow_mode", "off") != "aura_screen" or len(grid_bytes) < 240:
            return
        zones: List[Tuple[int, int, int]] = []
        for z in range(4):
            x0, x1 = z * 4, (z + 1) * 4
            sr = sg = sb = cnt = 0
            for y in range(5):
                for x in range(x0, x1):
                    off = (y * 16 + x) * 3
                    sr += grid_bytes[off]
                    sg += grid_bytes[off + 1]
                    sb += grid_bytes[off + 2]
                    cnt += 1
            zones.append(_boost_screen_rgb(sr // cnt, sg // cnt, sb // cnt))
        self._maybe_commit_aura_zones(zones, min_delta=20)

    def _on_aura_slow_timer_tick(self):
        if getattr(self, "_aura_slow_mode", "off") != "aura_rainbow_step":
            return
        self._aura_slow_phase = (self._aura_slow_phase + 0.08) % 1.0
        zones = [_hsv_rgb((self._aura_slow_phase + i * 0.12) % 1.0, 1.0, 1.0) for i in range(4)]
        self._maybe_commit_aura_zones(zones, min_delta=8)

    # ==========================================================================
    # Page 3: CPU & Per-Core Monitor
    # ==========================================================================

    def _build_cpu_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Header Summary Card
        info_card = QFrame()
        info_card.setObjectName("card")
        ic_l = QHBoxLayout(info_card)
        ic_l.setContentsMargins(16, 14, 16, 14)
        ic_l.setSpacing(18)

        self.cpu_page_gauge = CircularGauge("CPU TOTAL", "%", 0, 100, "#00d26a", "load")
        ic_l.addWidget(self.cpu_page_gauge)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(6)
        self.cpu_model_lbl = QLabel("Processor: Detecting...")
        self.cpu_model_lbl.setStyleSheet("font-size: 16px; font-weight: bold; color: #ffffff;")
        self.cpu_specs_lbl = QLabel("Cores / Threads: -- | Governor: --")
        self.cpu_specs_lbl.setStyleSheet("color: #00c3ff; font-weight: 600;")
        self.cpu_clock_lbl = QLabel("Avg Clock: -- MHz | Peak: -- MHz | Range: -- MHz")
        self.cpu_clock_lbl.setStyleSheet("color: #b5c0d8;")
        self.cpu_loadavg_lbl = QLabel("Load Average (1m / 5m / 15m): --")
        self.cpu_loadavg_lbl.setStyleSheet("color: #8c97b0;")
        meta_col.addWidget(self.cpu_model_lbl)
        meta_col.addWidget(self.cpu_specs_lbl)
        meta_col.addWidget(self.cpu_clock_lbl)
        meta_col.addWidget(self.cpu_loadavg_lbl)
        ic_l.addLayout(meta_col, stretch=1)
        layout.addWidget(info_card)

        # Live CPU History Graph
        chart_card = QFrame()
        chart_card.setObjectName("card")
        cc_l = QVBoxLayout(chart_card)
        cc_l.setContentsMargins(12, 10, 12, 10)
        self.cpu_history_chart = LiveHistoryChart(
            "CPU UTILIZATION HISTORY (60s)",
            [("Total %", "#00d26a")],
            min_val=0, max_val=100, unit="%",
        )
        cc_l.addWidget(self.cpu_history_chart)
        layout.addWidget(chart_card)

        # Per-Core Grid Card
        cores_card = QFrame()
        cores_card.setObjectName("card")
        co_l = QVBoxLayout(cores_card)
        co_l.setContentsMargins(16, 14, 16, 14)
        co_l.setSpacing(10)

        co_hdr = QLabel("PER-CORE & THREAD TELEMETRY")
        co_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        co_l.addWidget(co_hdr)

        self.cores_grid = QGridLayout()
        self.cores_grid.setSpacing(10)
        co_l.addLayout(self.cores_grid)
        layout.addWidget(cores_card)

        layout.addStretch()
        return page

    def _ensure_core_cards(self, core_count: int):
        if len(self._core_widgets) == core_count:
            return
        while self.cores_grid.count():
            item = self.cores_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._core_widgets.clear()

        cols = 4 if core_count >= 8 else 2
        for idx in range(core_count):
            card = QFrame()
            card.setObjectName("subcard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(6)

            top = QHBoxLayout()
            name_lbl = QLabel(f"THREAD {idx}")
            name_lbl.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 12px;")
            pct_lbl = QLabel("0%")
            pct_lbl.setStyleSheet("font-weight: bold; color: #00d26a; font-size: 13px;")
            top.addWidget(name_lbl)
            top.addStretch()
            top.addWidget(pct_lbl)
            cl.addLayout(top)

            bar = UsageBar("#00d26a", height=8)
            cl.addWidget(bar)

            bot = QHBoxLayout()
            freq_lbl = QLabel("-- MHz")
            freq_lbl.setStyleSheet("color: #8c97b0; font-size: 11px;")
            temp_lbl = QLabel("--°C")
            temp_lbl.setStyleSheet("color: #ffaa00; font-size: 11px; font-weight: bold;")
            bot.addWidget(freq_lbl)
            bot.addStretch()
            bot.addWidget(temp_lbl)
            cl.addLayout(bot)

            self.cores_grid.addWidget(card, idx // cols, idx % cols)
            self._core_widgets.append({
                "pct": pct_lbl,
                "bar": bar,
                "freq": freq_lbl,
                "temp": temp_lbl,
            })

    # ==========================================================================
    # Page 4: Memory Monitor
    # ==========================================================================

    def _build_memory_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("card")
        tc_l = QHBoxLayout(top_card)
        tc_l.setContentsMargins(16, 14, 16, 14)
        tc_l.setSpacing(18)

        self.mem_page_gauge = CircularGauge("RAM USED", "%", 0, 100, "#a855f7", "load")
        tc_l.addWidget(self.mem_page_gauge)

        det_col = QVBoxLayout()
        det_col.setSpacing(8)
        self.mem_headline_lbl = QLabel("System Memory: -- / -- GB")
        self.mem_headline_lbl.setStyleSheet("font-size: 16px; font-weight: bold; color: #ffffff;")
        det_col.addWidget(self.mem_headline_lbl)

        self.mem_stacked_bar = StackedMemoryBar()
        det_col.addWidget(self.mem_stacked_bar)

        self.mem_legend_lbl = QLabel("Apps: -- GB  |  Cache & Buffers: -- GB  |  Available: -- GB  |  Free: -- GB")
        self.mem_legend_lbl.setStyleSheet("color: #b5c0d8; font-size: 12px;")
        det_col.addWidget(self.mem_legend_lbl)

        self.mem_extra_lbl = QLabel("Shared (Shmem): -- GB  |  Committed AS: -- GB")
        self.mem_extra_lbl.setStyleSheet("color: #7d89a3; font-size: 11px;")
        det_col.addWidget(self.mem_extra_lbl)
        tc_l.addLayout(det_col, stretch=1)
        layout.addWidget(top_card)

        # Swap / ZRAM Card
        swap_card = QFrame()
        swap_card.setObjectName("card")
        sw_l = QVBoxLayout(swap_card)
        sw_l.setContentsMargins(16, 14, 16, 14)
        sw_l.setSpacing(8)

        sw_hdr = QHBoxLayout()
        self.swap_title_lbl = QLabel("ZRAM / SWAP MEMORY")
        self.swap_title_lbl.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
        self.swap_val_lbl = QLabel("0.0 / 0.0 GB (0%)")
        self.swap_val_lbl.setStyleSheet("font-weight: bold; color: #00c3ff;")
        sw_hdr.addWidget(self.swap_title_lbl)
        sw_hdr.addStretch()
        sw_hdr.addWidget(self.swap_val_lbl)
        sw_l.addLayout(sw_hdr)

        self.swap_bar = UsageBar("#00c3ff", height=12)
        sw_l.addWidget(self.swap_bar)
        layout.addWidget(swap_card)

        # Live Memory History Chart
        chart_card = QFrame()
        chart_card.setObjectName("card")
        cc_l = QVBoxLayout(chart_card)
        cc_l.setContentsMargins(12, 10, 12, 10)
        self.mem_history_chart = LiveHistoryChart(
            "MEMORY UTILIZATION HISTORY (60s)",
            [("RAM %", "#a855f7"), ("Swap %", "#00c3ff")],
            min_val=0, max_val=100, unit="%",
        )
        cc_l.addWidget(self.mem_history_chart)
        layout.addWidget(chart_card)

        layout.addStretch()
        return page

    # ==========================================================================
    # Page 5: Storage Monitor
    # ==========================================================================

    def _build_storage_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        drives_card = QFrame()
        drives_card.setObjectName("card")
        dc_l = QVBoxLayout(drives_card)
        dc_l.setContentsMargins(16, 14, 16, 14)
        dc_l.setSpacing(10)
        d_hdr = QLabel("PHYSICAL DRIVES & LIVE THROUGHPUT")
        d_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        dc_l.addWidget(d_hdr)
        self.disks_container = QVBoxLayout()
        self.disks_container.setSpacing(8)
        dc_l.addLayout(self.disks_container)
        layout.addWidget(drives_card)

        vols_card = QFrame()
        vols_card.setObjectName("card")
        vc_l = QVBoxLayout(vols_card)
        vc_l.setContentsMargins(16, 14, 16, 14)
        vc_l.setSpacing(10)
        v_hdr = QLabel("MOUNTED FILESYSTEMS & CAPACITY")
        v_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        vc_l.addWidget(v_hdr)
        self.volumes_container = QVBoxLayout()
        self.volumes_container.setSpacing(8)
        vc_l.addLayout(self.volumes_container)
        layout.addWidget(vols_card)

        layout.addStretch()
        return page

    def _render_storage_lists(self, storage: Dict):
        # Clear and rebuild cleanly (very small list: 2-4 items)
        for cont in (self.disks_container, self.volumes_container):
            while cont.count():
                item = cont.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

        for d in storage.get("disks", []):
            row = QFrame()
            row.setObjectName("subcard")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(14, 10, 14, 10)
            rl.setSpacing(14)

            left = QVBoxLayout()
            left.setSpacing(2)
            title = QLabel(f"{d['model']}  (/dev/{d['device']})")
            title.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 13px;")
            sub = QLabel(f"{d['kind']}  •  {d['size_gb']} GB")
            sub.setStyleSheet("color: #00c3ff; font-size: 11px; font-weight: 600;")
            left.addWidget(title)
            left.addWidget(sub)
            rl.addLayout(left, stretch=1)

            temp_str = f"🌡️ {d['temp_c']}°C" if d.get("temp_c") is not None else "🌡️ --"
            temp_lbl = QLabel(temp_str)
            temp_lbl.setStyleSheet("color: #ffaa00; font-weight: bold; min-width: 68px;")
            rl.addWidget(temp_lbl)

            io_lbl = QLabel(f"Read: {d['read_mb_s']:.2f} MB/s   |   Write: {d['write_mb_s']:.2f} MB/s")
            io_lbl.setStyleSheet(
                "background-color: #151b2c; border: 1px solid #242e48; border-radius: 6px; "
                "padding: 6px 10px; color: #00d26a; font-weight: 600; font-size: 12px;"
            )
            rl.addWidget(io_lbl)
            self.disks_container.addWidget(row)

        for v in storage.get("volumes", []):
            row = QFrame()
            row.setObjectName("subcard")
            vl = QVBoxLayout(row)
            vl.setContentsMargins(14, 10, 14, 10)
            vl.setSpacing(6)

            top = QHBoxLayout()
            lbl = QLabel(f"{v['label']}  ({v['mountpoint']})")
            lbl.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 13px;")
            fs_badge = QLabel(f"{v['fstype'].upper()} • /dev/{v['device']}")
            fs_badge.setStyleSheet("color: #8c97b0; font-size: 11px;")
            stats = QLabel(f"{v['used_gb']} / {v['total_gb']} GB  ({v['used_pct']}%)  •  {v['avail_gb']} GB Free")
            stats.setStyleSheet("color: #00c3ff; font-weight: bold; font-size: 12px;")
            top.addWidget(lbl)
            top.addWidget(fs_badge)
            top.addStretch()
            top.addWidget(stats)
            vl.addLayout(top)

            bar = UsageBar("#00c3ff", height=10)
            bar.set_percent(v["used_pct"])
            vl.addWidget(bar)
            self.volumes_container.addWidget(row)

    # ==========================================================================
    # Page 6: Temperature Monitor
    # ==========================================================================

    def _build_temps_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        hero = QFrame()
        hero.setObjectName("card")
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(14, 12, 14, 12)
        self.temp_cpu_gauge = CircularGauge("CPU PACKAGE", "°C", 25, 100, "#ff4d6d", "temp")
        self.temp_gpu_gauge = CircularGauge("NVIDIA GPU", "°C", 25, 100, "#ffaa00", "temp")
        self.temp_nvme_gauge = CircularGauge("NVME SSD", "°C", 20, 90, "#00c3ff", "temp")
        self.temp_acpi_gauge = CircularGauge("ACPI / PCH", "°C", 25, 100, "#00d26a", "temp")
        for g in (self.temp_cpu_gauge, self.temp_gpu_gauge, self.temp_nvme_gauge, self.temp_acpi_gauge):
            hl.addWidget(g)
        layout.addWidget(hero)

        chart_card = QFrame()
        chart_card.setObjectName("card")
        cc_l = QVBoxLayout(chart_card)
        cc_l.setContentsMargins(12, 10, 12, 10)
        self.temp_history_chart = LiveHistoryChart(
            "CPU & GPU TEMPERATURE HISTORY (60s)",
            [("CPU °C", "#ff0033"), ("GPU °C", "#ffaa00")],
            min_val=25, max_val=100, unit="°C",
        )
        cc_l.addWidget(self.temp_history_chart)
        layout.addWidget(chart_card)

        sensors_card = QFrame()
        sensors_card.setObjectName("card")
        sc_l = QVBoxLayout(sensors_card)
        sc_l.setContentsMargins(16, 14, 16, 14)
        sc_l.setSpacing(10)
        s_hdr = QLabel("ALL SYSTEM THERMAL SENSORS")
        s_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        sc_l.addWidget(s_hdr)

        self.sensors_grid = QGridLayout()
        self.sensors_grid.setSpacing(10)
        sc_l.addLayout(self.sensors_grid)
        layout.addWidget(sensors_card)

        layout.addStretch()
        return page

    def _render_thermal_sensors(self, sensors: List[Dict]):
        while self.sensors_grid.count():
            item = self.sensors_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for idx, s in enumerate(sensors):
            card = QFrame()
            card.setObjectName("subcard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(5)

            top = QHBoxLayout()
            lbl = QLabel(s["label"])
            lbl.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 12px;")
            temp = s["temp_c"]
            crit = max(1, s["crit_c"])
            color = "#00d26a" if temp < 65 else "#ffaa00" if temp < 80 else "#ff0033"
            val_lbl = QLabel(f"{temp:.1f}°C")
            val_lbl.setStyleSheet(f"font-weight: bold; color: {color}; font-size: 13px;")
            top.addWidget(lbl)
            top.addStretch()
            top.addWidget(val_lbl)
            cl.addLayout(top)

            bar = UsageBar(color, height=7)
            bar.set_percent((temp / float(crit)) * 100.0, auto_warn=False)
            cl.addWidget(bar)

            bot = QLabel(f"Category: {s['category']}  •  Crit: {crit}°C")
            bot.setStyleSheet("color: #707c96; font-size: 10px;")
            cl.addWidget(bot)

            self.sensors_grid.addWidget(card, idx // 3, idx % 3)

    # ==========================================================================
    # Page 7: GPU Monitor
    # ==========================================================================

    def _build_gpu_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Dedicated NVIDIA GPU Card
        dgpu_card = QFrame()
        dgpu_card.setObjectName("card")
        dl = QVBoxLayout(dgpu_card)
        dl.setContentsMargins(16, 14, 16, 14)
        dl.setSpacing(12)

        hdr = QHBoxLayout()
        self.gpu_name_lbl = QLabel("NVIDIA GeForce GPU")
        self.gpu_name_lbl.setStyleSheet("font-size: 16px; font-weight: bold; color: #ffffff;")
        self.gpu_meta_lbl = QLabel("Driver: --  •  P-State: --  •  PCIe: --")
        self.gpu_meta_lbl.setStyleSheet("color: #00c3ff; font-weight: 600; font-size: 12px;")
        hdr.addWidget(self.gpu_name_lbl)
        hdr.addStretch()
        hdr.addWidget(self.gpu_meta_lbl)
        dl.addLayout(hdr)

        gauges_row = QHBoxLayout()
        self.gpu_page_temp_gauge = CircularGauge("GPU TEMP", "°C", 25, 100, "#ffaa00", "temp")
        self.gpu_page_util_gauge = CircularGauge("CORE LOAD", "%", 0, 100, "#00c3ff", "load")
        self.gpu_page_vram_gauge = CircularGauge("VRAM USED", "%", 0, 100, "#ff0033", "load")
        gauges_row.addWidget(self.gpu_page_temp_gauge)
        gauges_row.addWidget(self.gpu_page_util_gauge)
        gauges_row.addWidget(self.gpu_page_vram_gauge)
        dl.addLayout(gauges_row)

        # Detailed GPU Bars
        bars_grid = QGridLayout()
        bars_grid.setSpacing(12)

        self.gpu_vram_lbl = QLabel("VRAM: -- / -- MiB")
        self.gpu_vram_bar = UsageBar("#ff0033", 10)
        self.gpu_gfx_clk_lbl = QLabel("Graphics Clock: -- / -- MHz")
        self.gpu_gfx_clk_bar = UsageBar("#00c3ff", 10)
        self.gpu_mem_clk_lbl = QLabel("Memory Clock: -- / -- MHz")
        self.gpu_mem_clk_bar = UsageBar("#00d26a", 10)
        self.gpu_mem_ctrl_lbl = QLabel("Memory Controller Load: --%")
        self.gpu_mem_ctrl_bar = UsageBar("#a855f7", 10)

        for idx, (lbl, bar) in enumerate([
            (self.gpu_vram_lbl, self.gpu_vram_bar),
            (self.gpu_gfx_clk_lbl, self.gpu_gfx_clk_bar),
            (self.gpu_mem_clk_lbl, self.gpu_mem_clk_bar),
            (self.gpu_mem_ctrl_lbl, self.gpu_mem_ctrl_bar),
        ]):
            box = QFrame()
            box.setObjectName("subcard")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 8, 12, 10)
            bl.setSpacing(6)
            lbl.setStyleSheet("font-weight: 600; color: #d5dceb; font-size: 12px;")
            bl.addWidget(lbl)
            bl.addWidget(bar)
            bars_grid.addWidget(box, idx // 2, idx % 2)
        dl.addLayout(bars_grid)

        self.gpu_power_lbl = QLabel("Power Draw: N/A (Mobile Pascal)  •  PCI Bus: --")
        self.gpu_power_lbl.setStyleSheet("color: #7d89a3; font-size: 11px;")
        dl.addWidget(self.gpu_power_lbl)
        layout.addWidget(dgpu_card)

        # GPU Overclocking & Tuning Card (NVML Safe Mode)
        oc_card = QFrame()
        oc_card.setObjectName("card")
        oc_l = QVBoxLayout(oc_card)
        oc_l.setContentsMargins(16, 14, 16, 14)
        oc_l.setSpacing(10)

        oc_hdr = QHBoxLayout()
        oc_title = QLabel("NVIDIA GPU OVERCLOCKING (NVML SAFE MODE)")
        oc_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #ff3355; letter-spacing: 1px;")
        self.gpu_oc_active_badge = QLabel("STOCK (0 / 0 MHz)")
        self.gpu_oc_active_badge.setStyleSheet(
            "background-color: #102418; color: #00e676; border: 1px solid #1e4d32; "
            "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
        )
        oc_hdr.addWidget(oc_title)
        oc_hdr.addStretch()
        oc_hdr.addWidget(self.gpu_oc_active_badge)
        oc_l.addLayout(oc_hdr)

        oc_desc = QLabel(
            "Applies non-persistent NVML clock offsets (no voltage/VBIOS changes, 15s auto-revert confirmation, "
            "and never auto-applied on boot)."
        )
        oc_desc.setWordWrap(True)
        oc_desc.setStyleSheet("color: #8f9bb8; font-size: 11px;")
        oc_l.addWidget(oc_desc)

        # Quick OC Presets
        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        for label, c_val, m_val in [
            ("Stock (0 / 0)", 0, 0),
            ("Mild (+75 / +250)", 75, 250),
            ("Gaming (+120 / +400)", 120, 400),
        ]:
            pb = QPushButton(label)
            pb.setStyleSheet("padding: 5px 10px; font-size: 11px;")
            pb.clicked.connect(lambda checked=False, cv=c_val, mv=m_val: self._set_gpu_oc_preset(cv, mv))
            preset_row.addWidget(pb)
        preset_row.addStretch()
        oc_l.addLayout(preset_row)

        # Core Offset Slider
        c_row = QHBoxLayout()
        c_row.setSpacing(10)
        c_lbl_title = QLabel("Core Clock Offset:")
        c_lbl_title.setFixedWidth(135)
        self.gpu_oc_core_slider = QSlider(Qt.Orientation.Horizontal)
        self.gpu_oc_core_slider.setRange(rog_gpu_oc.CORE_OFFSET_MIN, rog_gpu_oc.CORE_OFFSET_MAX)
        self.gpu_oc_core_slider.setValue(0)
        self.gpu_oc_core_slider.valueChanged.connect(self._on_gpu_oc_slider_changed)
        self.gpu_oc_core_val = QLabel("+0 MHz")
        self.gpu_oc_core_val.setFixedWidth(120)
        self.gpu_oc_core_val.setStyleSheet("color: #00e676; font-weight: bold;")
        c_row.addWidget(c_lbl_title)
        c_row.addWidget(self.gpu_oc_core_slider)
        c_row.addWidget(self.gpu_oc_core_val)
        oc_l.addLayout(c_row)

        # Memory Offset Slider
        m_row = QHBoxLayout()
        m_row.setSpacing(10)
        m_lbl_title = QLabel("Memory Offset (Eff.):")
        m_lbl_title.setFixedWidth(135)
        self.gpu_oc_mem_slider = QSlider(Qt.Orientation.Horizontal)
        self.gpu_oc_mem_slider.setRange(rog_gpu_oc.MEM_OFFSET_MIN, rog_gpu_oc.MEM_OFFSET_MAX)
        self.gpu_oc_mem_slider.setValue(0)
        self.gpu_oc_mem_slider.valueChanged.connect(self._on_gpu_oc_slider_changed)
        self.gpu_oc_mem_val = QLabel("+0 MHz (+0 real)")
        self.gpu_oc_mem_val.setFixedWidth(120)
        self.gpu_oc_mem_val.setStyleSheet("color: #00d4ff; font-weight: bold;")
        m_row.addWidget(m_lbl_title)
        m_row.addWidget(self.gpu_oc_mem_slider)
        m_row.addWidget(self.gpu_oc_mem_val)
        oc_l.addLayout(m_row)

        oc_btns = QHBoxLayout()
        self.gpu_oc_apply_btn = QPushButton("Apply & Test (15s Auto-Revert)")
        self.gpu_oc_apply_btn.setObjectName("rog_red_btn")
        self.gpu_oc_apply_btn.clicked.connect(self._on_apply_gpu_oc_clicked)
        self.gpu_oc_reset_btn = QPushButton("Reset to Stock (0 MHz)")
        self.gpu_oc_reset_btn.clicked.connect(self._on_reset_gpu_oc_clicked)
        oc_btns.addWidget(self.gpu_oc_apply_btn)
        oc_btns.addWidget(self.gpu_oc_reset_btn)
        oc_btns.addStretch()
        oc_l.addLayout(oc_btns)
        layout.addWidget(oc_card)

        # GPU Stress & Stability Test Card
        st_card = QFrame()
        st_card.setObjectName("card")
        st_l = QVBoxLayout(st_card)
        st_l.setContentsMargins(16, 14, 16, 14)
        st_l.setSpacing(10)

        st_hdr = QHBoxLayout()
        st_title = QLabel("NVIDIA GPU STRESS & STABILITY TEST (OPENCL + VRAM VERIFY)")
        st_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #00d4ff; letter-spacing: 1px;")
        self.stress_status_badge = QLabel("IDLE")
        self.stress_status_badge.setStyleSheet(
            "background-color: #131929; color: #8c98b5; border: 1px solid #242f4a; "
            "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
        )
        st_hdr.addWidget(st_title)
        st_hdr.addStretch()
        st_hdr.addWidget(self.stress_status_badge)
        st_l.addLayout(st_hdr)

        st_opts = QHBoxLayout()
        st_opts.setSpacing(10)
        combo_style = (
            "QComboBox { background-color: #121727; color: #ffffff; border: 1px solid #27324f; "
            "border-radius: 6px; padding: 5px 10px; font-weight: 600; }"
            "QComboBox QAbstractItemView { background-color: #121727; color: #ffffff; selection-background-color: #ff003c; }"
        )

        self.stress_mode_combo = QComboBox()
        self.stress_mode_combo.setStyleSheet(combo_style)
        self.stress_mode_combo.addItem("Combined (Core + 512MB VRAM)", "combined")
        self.stress_mode_combo.addItem("Core Shader Burn Only", "core")
        self.stress_mode_combo.addItem("VRAM Memory Integrity Verify", "vram")

        self.stress_dur_combo = QComboBox()
        self.stress_dur_combo.setStyleSheet(combo_style)
        for label, secs in [("30 Seconds", 30), ("60 Seconds", 60), ("2 Minutes", 120), ("5 Minutes", 300), ("Continuous", 0)]:
            self.stress_dur_combo.addItem(label, secs)
        self.stress_dur_combo.setCurrentIndex(1)

        self.stress_temp_combo = QComboBox()
        self.stress_temp_combo.setStyleSheet(combo_style)
        for label, tc in [("Cutoff: 85°C", 85), ("Cutoff: 88°C (Safe)", 88), ("Cutoff: 92°C", 92)]:
            self.stress_temp_combo.addItem(label, tc)
        self.stress_temp_combo.setCurrentIndex(1)

        st_opts.addWidget(QLabel("Mode:"))
        st_opts.addWidget(self.stress_mode_combo)
        st_opts.addWidget(QLabel("Duration:"))
        st_opts.addWidget(self.stress_dur_combo)
        st_opts.addWidget(self.stress_temp_combo)
        st_opts.addStretch()
        st_l.addLayout(st_opts)

        st_stats = QGridLayout()
        st_stats.setSpacing(8)
        b1, self.stress_time_lbl = self._create_spec_box("Elapsed / Duration", "0.0s / 60s", "#ffffff")
        b2, self.stress_perf_lbl = self._create_spec_box("Throughput / Passes", "-- GFLOPS  (0 passes)", "#00d4ff")
        b3, self.stress_peak_lbl = self._create_spec_box("Peak Temp / Peak Clock", "--°C  •  -- MHz", "#ffaa00")
        b4, self.stress_err_lbl = self._create_spec_box("VRAM Integrity Errors", "0", "#00e676")
        st_stats.addWidget(b1, 0, 0)
        st_stats.addWidget(b2, 0, 1)
        st_stats.addWidget(b3, 0, 2)
        st_stats.addWidget(b4, 0, 3)
        st_l.addLayout(st_stats)

        st_btns = QHBoxLayout()
        self.stress_start_btn = QPushButton("Start GPU Stress Test")
        self.stress_start_btn.setObjectName("rog_red_btn")
        self.stress_start_btn.clicked.connect(self._on_start_gpu_stress_clicked)
        self.stress_stop_btn = QPushButton("Stop Test")
        self.stress_stop_btn.setEnabled(False)
        self.stress_stop_btn.clicked.connect(self._on_stop_gpu_stress_clicked)
        self.stress_3d_btn = QPushButton("Open 3D Shader Window (PRIME)")
        self.stress_3d_btn.clicked.connect(self._on_toggle_3d_shader_window)
        st_btns.addWidget(self.stress_start_btn)
        st_btns.addWidget(self.stress_stop_btn)
        st_btns.addStretch()
        st_btns.addWidget(self.stress_3d_btn)
        st_l.addLayout(st_btns)
        layout.addWidget(st_card)

        # GPU History Graph
        g_chart_card = QFrame()
        g_chart_card.setObjectName("card")
        gc_l = QVBoxLayout(g_chart_card)
        gc_l.setContentsMargins(12, 10, 12, 10)
        self.gpu_history_chart = LiveHistoryChart(
            "GPU UTILIZATION & TEMPERATURE (60s)",
            [("Core %", "#00c3ff"), ("Temp °C", "#ffaa00")],
            min_val=0, max_val=100, unit="",
        )
        gc_l.addWidget(self.gpu_history_chart)
        layout.addWidget(g_chart_card)

        # Intel iGPU Card
        igpu_card = QFrame()
        igpu_card.setObjectName("card")
        il = QVBoxLayout(igpu_card)
        il.setContentsMargins(16, 12, 16, 12)
        il.setSpacing(6)
        ih = QHBoxLayout()
        self.igpu_name_lbl = QLabel("Intel Integrated Graphics (i915)")
        self.igpu_name_lbl.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 13px;")
        self.igpu_freq_lbl = QLabel("Clock: -- MHz (Range: -- MHz)")
        self.igpu_freq_lbl.setStyleSheet("color: #00d26a; font-weight: 600;")
        ih.addWidget(self.igpu_name_lbl)
        ih.addStretch()
        ih.addWidget(self.igpu_freq_lbl)
        il.addLayout(ih)
        self.igpu_bar = UsageBar("#00d26a", 8)
        il.addWidget(self.igpu_bar)
        layout.addWidget(igpu_card)

        layout.addStretch()
        return page

    # ==========================================================================
    # Page 8: CPU-Z & GPU-Z Hardware Info
    # ==========================================================================

    def _create_spec_box(self, label_text: str, val_text: str = "--", accent: str = "#ffffff") -> tuple:
        box = QFrame()
        box.setObjectName("subcard")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(10, 7, 10, 7)
        bl.setSpacing(2)
        k_lbl = QLabel(label_text.upper())
        k_lbl.setStyleSheet("color: #77839e; font-size: 10px; font-weight: bold; letter-spacing: 0.5px;")
        v_lbl = QLabel(val_text)
        v_lbl.setStyleSheet(f"color: {accent}; font-size: 12px; font-weight: 600;")
        v_lbl.setWordWrap(True)
        v_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bl.addWidget(k_lbl)
        bl.addWidget(v_lbl)
        return box, v_lbl

    def _switch_hwinfo_tab(self, idx: int):
        self.hwinfo_stack.setCurrentIndex(idx)
        for i, btn in enumerate((self.hwinfo_cpuz_btn, self.hwinfo_gpuz_btn)):
            btn.setProperty("active", "true" if i == idx else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _build_hwinfo_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Toggle Bar: CPU-Z vs GPU-Z
        tab_bar = QHBoxLayout()
        tab_bar.setSpacing(10)
        self.hwinfo_cpuz_btn = QPushButton("🧠  CPU-Z  (Processor, Caches & Mainboard)")
        self.hwinfo_cpuz_btn.setObjectName("profile_btn")
        self.hwinfo_cpuz_btn.clicked.connect(lambda: self._switch_hwinfo_tab(0))

        self.hwinfo_gpuz_btn = QPushButton("🎮  GPU-Z  (NVIDIA dGPU & Intel iGPU)")
        self.hwinfo_gpuz_btn.setObjectName("profile_btn")
        self.hwinfo_gpuz_btn.clicked.connect(lambda: self._switch_hwinfo_tab(1))

        tab_bar.addWidget(self.hwinfo_cpuz_btn)
        tab_bar.addWidget(self.hwinfo_gpuz_btn)
        layout.addLayout(tab_bar)

        self.hwinfo_stack = QStackedWidget()
        layout.addWidget(self.hwinfo_stack)

        # ---------------- CPU-Z TAB ----------------
        cpuz_w = QWidget()
        cz_l = QVBoxLayout(cpuz_w)
        cz_l.setContentsMargins(0, 0, 0, 0)
        cz_l.setSpacing(12)

        # 1. Processor Specs Card
        proc_card = QFrame()
        proc_card.setObjectName("card")
        pl = QVBoxLayout(proc_card)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(10)

        p_hdr = QLabel("PROCESSOR (CPU-Z)")
        p_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ff3355; letter-spacing: 1px;")
        pl.addWidget(p_hdr)

        self._cpuz_fields: Dict[str, QLabel] = {}
        proc_grid = QGridLayout()
        proc_grid.setSpacing(8)
        proc_spec_defs = [
            ("name", "Processor Name", "#ffffff"),
            ("vendor", "Vendor ID", "#00c3ff"),
            ("architecture", "Architecture", "#ffffff"),
            ("cpuid_ids", "Family / Model / Stepping", "#00d26a"),
            ("microcode", "Microcode Revision", "#ffaa00"),
            ("topology", "Cores / Threads", "#00c3ff"),
            ("live_clock", "Live Core Speed (Avg / Peak)", "#00d26a"),
            ("clock_range", "Base / Min / Max Clock", "#ffffff"),
            ("virtualization", "Virtualization", "#ffffff"),
            ("bogomips", "BogoMIPS", "#ffffff"),
            ("address_sizes", "Address Sizes", "#ffffff"),
            ("governor", "Scaling Driver / Governor", "#00c3ff"),
        ]
        for idx, (key, title, col) in enumerate(proc_spec_defs):
            box, lbl = self._create_spec_box(title, "--", col)
            self._cpuz_fields[key] = lbl
            proc_grid.addWidget(box, idx // 3, idx % 3)
        pl.addLayout(proc_grid)

        isa_hdr = QLabel("INSTRUCTION SETS & EXTENSIONS")
        isa_hdr.setStyleSheet("font-weight: bold; font-size: 11px; color: #8c97b0; margin-top: 4px;")
        pl.addWidget(isa_hdr)

        self.cpuz_isa_lbl = QLabel("--")
        self.cpuz_isa_lbl.setWordWrap(True)
        self.cpuz_isa_lbl.setStyleSheet(
            "background-color: #0e121d; border: 1px solid #1a2030; border-radius: 6px; "
            "padding: 8px 10px; color: #00d26a; font-weight: bold; font-size: 12px;"
        )
        self.cpuz_isa_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pl.addWidget(self.cpuz_isa_lbl)

        self.cpuz_flags_lbl = QLabel("")
        self.cpuz_flags_lbl.setWordWrap(True)
        self.cpuz_flags_lbl.setStyleSheet("color: #707c96; font-family: monospace; font-size: 10px;")
        self.cpuz_flags_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pl.addWidget(self.cpuz_flags_lbl)
        cz_l.addWidget(proc_card)

        # 2. Cache Hierarchy Card
        cache_card = QFrame()
        cache_card.setObjectName("card")
        cal = QVBoxLayout(cache_card)
        cal.setContentsMargins(16, 14, 16, 14)
        cal.setSpacing(10)
        ca_hdr = QLabel("CACHE HIERARCHY")
        ca_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #00c3ff; letter-spacing: 1px;")
        cal.addWidget(ca_hdr)
        self.cpuz_caches_grid = QGridLayout()
        self.cpuz_caches_grid.setSpacing(8)
        cal.addLayout(self.cpuz_caches_grid)
        cz_l.addWidget(cache_card)

        # 3. Mainboard & BIOS Card
        mb_card = QFrame()
        mb_card.setObjectName("card")
        mbl = QVBoxLayout(mb_card)
        mbl.setContentsMargins(16, 14, 16, 14)
        mbl.setSpacing(10)
        mb_hdr = QLabel("MAINBOARD, CHIPSET & BIOS")
        mb_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffaa00; letter-spacing: 1px;")
        mbl.addWidget(mb_hdr)

        self._mb_fields: Dict[str, QLabel] = {}
        mb_grid = QGridLayout()
        mb_grid.setSpacing(8)
        mb_defs = [
            ("manufacturer", "Manufacturer", "#ffffff"),
            ("model", "Board Model / Rev", "#00c3ff"),
            ("bios_vendor", "BIOS Vendor", "#ffffff"),
            ("bios_ver_date", "BIOS Version / Date", "#ffaa00"),
            ("host_bridge", "Host Bridge", "#d5dceb"),
            ("chipset", "Chipset / Southbridge", "#00d26a"),
            ("memory_total", "System RAM & ZRAM", "#a855f7"),
        ]
        for idx, (key, title, col) in enumerate(mb_defs):
            box, lbl = self._create_spec_box(title, "--", col)
            self._mb_fields[key] = lbl
            mb_grid.addWidget(box, idx // 2, idx % 2)
        mbl.addLayout(mb_grid)
        cz_l.addWidget(mb_card)
        cz_l.addStretch()

        self.hwinfo_stack.addWidget(cpuz_w)

        # ---------------- GPU-Z TAB ----------------
        gpuz_w = QWidget()
        gz_l = QVBoxLayout(gpuz_w)
        gz_l.setContentsMargins(0, 0, 0, 0)
        gz_l.setSpacing(12)

        # 1. Graphics Card Specs (TechPowerUp GPU-Z Layout)
        nv_card = QFrame()
        nv_card.setObjectName("card")
        nvl = QVBoxLayout(nv_card)
        nvl.setContentsMargins(16, 14, 16, 14)
        nvl.setSpacing(10)

        nv_hdr_row = QHBoxLayout()
        nv_hdr = QLabel("GRAPHICS CARD (GPU-Z)")
        nv_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ff3355; letter-spacing: 1px;")
        self.gpuz_uefi_badge = QLabel("☑ UEFI")
        self.gpuz_uefi_badge.setStyleSheet(
            "background-color: #0e1a29; color: #00c3ff; border: 1px solid #1e3a5f; "
            "padding: 3px 10px; border-radius: 10px; font-size: 11px; font-weight: bold;"
        )
        nv_hdr_row.addWidget(nv_hdr)
        nv_hdr_row.addStretch()
        nv_hdr_row.addWidget(self.gpuz_uefi_badge)
        nvl.addLayout(nv_hdr_row)

        self._gpuz_fields: Dict[str, QLabel] = {}
        nv_grid = QGridLayout()
        nv_grid.setSpacing(8)
        nv_defs = [
            ("name", "Name", "#ffffff"),
            ("gpu_chip", "GPU", "#00c3ff"),
            ("revision", "Revision", "#ffffff"),
            ("technology", "Technology", "#00d26a"),
            ("die_size", "Die Size", "#ffffff"),
            ("release_date", "Release Date", "#ffffff"),
            ("transistors", "Transistors", "#ffffff"),
            ("vbios", "BIOS Version", "#ffaa00"),
            ("subvendor", "Subvendor", "#ffffff"),
            ("device_id", "Device ID", "#00d26a"),
            ("rops_tmus", "ROPs / TMUs", "#00c3ff"),
            ("bus_interface", "Bus Interface", "#00c3ff"),
            ("shaders", "Shaders", "#ffffff"),
            ("api_support", "Vulkan / OpenGL Support", "#a855f7"),
            ("pixel_fillrate", "Pixel Fillrate", "#00d26a"),
            ("texture_fillrate", "Texture Fillrate", "#00d26a"),
            ("mem_type", "Memory Type", "#ffffff"),
            ("bus_width", "Bus Width", "#ffffff"),
            ("mem_size", "Memory Size", "#ff4d6d"),
            ("bandwidth", "Bandwidth", "#00c3ff"),
            ("driver", "Driver Version", "#00c3ff"),
            ("sli", "NVIDIA SLI / Multi-GPU", "#ffffff"),
            ("rebar", "Resizable BAR", "#ffffff"),
            ("perfcap", "P-State & PerfCap", "#ffaa00"),
        ]
        for idx, (key, title, col) in enumerate(nv_defs):
            box, lbl = self._create_spec_box(title, "--", col)
            self._gpuz_fields[key] = lbl
            nv_grid.addWidget(box, idx // 4, idx % 4)
        nvl.addLayout(nv_grid)
        gz_l.addWidget(nv_card)

        # 2. Clocks & Overclocking Info Card (Current vs Default vs Boost + OC Offset)
        clk_card = QFrame()
        clk_card.setObjectName("card")
        cl_l = QVBoxLayout(clk_card)
        cl_l.setContentsMargins(16, 14, 16, 14)
        cl_l.setSpacing(10)

        clk_hdr_row = QHBoxLayout()
        clk_hdr = QLabel("CLOCKS & OVERCLOCKING MONITOR")
        clk_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #00d26a; letter-spacing: 1px;")
        self.gpuz_oc_badge = QLabel("STOCK CLOCKS")
        self.gpuz_oc_badge.setStyleSheet(
            "background-color: #102418; color: #00d26a; border: 1px solid #1e4d32; "
            "padding: 3px 10px; border-radius: 10px; font-size: 11px; font-weight: bold;"
        )
        clk_hdr_row.addWidget(clk_hdr)
        clk_hdr_row.addStretch()
        clk_hdr_row.addWidget(self.gpuz_oc_badge)
        cl_l.addLayout(clk_hdr_row)

        clk_grid = QGridLayout()
        clk_grid.setSpacing(8)
        clk_defs = [
            ("cur_gpu_clk", "Current GPU Clock", "#00d26a"),
            ("cur_mem_clk", "Current Memory Frequency", "#00c3ff"),
            ("cur_boost_clk", "Current Max Boost / Video", "#ffffff"),
            ("def_gpu_clk", "Default GPU Base Clock", "#b5c0d8"),
            ("def_mem_clk", "Default Memory Frequency", "#b5c0d8"),
            ("def_boost_clk", "Default Spec / Max Boost", "#b5c0d8"),
            ("oc_gpu_delta", "GPU Clock OC Offset", "#00d26a"),
            ("oc_mem_delta", "Memory OC Offset", "#00c3ff"),
            ("live_sensors", "Load (Core / Mem / Enc / Dec)", "#ffaa00"),
        ]
        for idx, (key, title, col) in enumerate(clk_defs):
            box, lbl = self._create_spec_box(title, "--", col)
            self._gpuz_fields[key] = lbl
            clk_grid.addWidget(box, idx // 3, idx % 3)
        cl_l.addLayout(clk_grid)
        gz_l.addWidget(clk_card)

        # 3. Computing & Technologies Checkboxes + Bottom GPU Selector
        tech_card = QFrame()
        tech_card.setObjectName("card")
        tl = QVBoxLayout(tech_card)
        tl.setContentsMargins(16, 12, 16, 12)
        tl.setSpacing(10)

        t_hdr = QLabel("COMPUTING & TECHNOLOGIES")
        t_hdr.setStyleSheet("font-weight: bold; font-size: 12px; color: #a0aec0; letter-spacing: 1px;")
        tl.addWidget(t_hdr)

        self._gpuz_tech_labels: Dict[str, QLabel] = {}
        tech_row = QHBoxLayout()
        tech_row.setSpacing(8)
        for key, label in [
            ("opencl", "OpenCL"),
            ("cuda", "CUDA"),
            ("vulkan", "Vulkan"),
            ("ray_tracing", "Ray Tracing"),
            ("physx", "PhysX"),
            ("opengl", "OpenGL 4.6"),
            ("nvenc", "NVENC / NVDEC"),
        ]:
            pill = QLabel(f"☐ {label}")
            pill.setStyleSheet(
                "background-color: #0e121d; border: 1px solid #1c2235; border-radius: 6px; "
                "padding: 5px 10px; color: #707c96; font-weight: bold; font-size: 11px;"
            )
            self._gpuz_tech_labels[key] = pill
            tech_row.addWidget(pill)
        tech_row.addStretch()
        tl.addLayout(tech_row)

        sel_row = QHBoxLayout()
        sel_lbl = QLabel("Selected GPU:")
        sel_lbl.setStyleSheet("color: #8c97b0; font-weight: bold; font-size: 12px;")
        self.gpuz_selector = QComboBox()
        self.gpuz_selector.setStyleSheet(
            "QComboBox { background-color: #141928; color: #ffffff; border: 1px solid #2b3552; "
            "border-radius: 6px; padding: 6px 12px; min-width: 280px; font-weight: 600; }"
            "QComboBox QAbstractItemView { background-color: #141928; color: #ffffff; selection-background-color: #ff0033; }"
        )
        self.gpuz_selector.addItem("NVIDIA GeForce GTX 1050 (Discrete)", "dgpu")
        self.gpuz_selector.addItem("Intel HD Graphics 630 (Integrated)", "igpu")
        self.gpuz_selector.currentIndexChanged.connect(self._on_gpuz_selector_changed)
        sel_row.addWidget(sel_lbl)
        sel_row.addWidget(self.gpuz_selector)
        sel_row.addStretch()
        tl.addLayout(sel_row)
        gz_l.addWidget(tech_card)

        gz_l.addStretch()

        self.hwinfo_stack.addWidget(gpuz_w)
        self._switch_hwinfo_tab(0)
        self._cpuz_static_populated = False
        return page

    def _on_gpuz_selector_changed(self):
        if self._last_snapshot:
            self._update_gpuz_view(self._last_snapshot)

    def _set_tech_pill(self, key: str, enabled: bool, label_override: Optional[str] = None):
        pill = self._gpuz_tech_labels.get(key)
        if not pill:
            return
        base_names = {
            "opencl": "OpenCL",
            "cuda": "CUDA",
            "vulkan": "Vulkan",
            "ray_tracing": "Ray Tracing",
            "physx": "PhysX",
            "opengl": "OpenGL 4.6",
            "nvenc": "NVENC / NVDEC",
        }
        name = label_override or base_names.get(key, key)
        if enabled:
            pill.setText(f"☑ {name}")
            pill.setStyleSheet(
                "background-color: #10241a; border: 1px solid #00d26a; border-radius: 6px; "
                "padding: 5px 10px; color: #00d26a; font-weight: bold; font-size: 11px;"
            )
        else:
            pill.setText(f"☐ {name}")
            pill.setStyleSheet(
                "background-color: #0e121d; border: 1px solid #1c2235; border-radius: 6px; "
                "padding: 5px 10px; color: #64708a; font-weight: 600; font-size: 11px;"
            )

    def _update_gpuz_view(self, snap: Dict):
        gpu = snap.get("gpu", {})
        dgpu = gpu.get("dgpu", {})
        igpu = gpu.get("igpu", {})
        mem = snap.get("memory", {})
        ident = snap.get("identity", {})
        sel = self.gpuz_selector.currentData() if hasattr(self, "gpuz_selector") else "dgpu"

        # Keep selector names fresh
        if self.gpuz_selector.count() >= 2:
            self.gpuz_selector.setItemText(0, f"{dgpu.get('name', 'NVIDIA GPU')} (Discrete)")
            self.gpuz_selector.setItemText(1, f"{igpu.get('name', 'Intel iGPU')} (Integrated)")

        if sel == "igpu":
            igs = igpu.get("specs", {})
            self.gpuz_uefi_badge.setText("☑ Integrated")
            self._gpuz_fields["name"].setText(igpu.get("name", "Intel HD Graphics"))
            self._gpuz_fields["gpu_chip"].setText(igs.get("gpu_chip", "Kaby Lake GT2"))
            self._gpuz_fields["revision"].setText(igs.get("revision", "--"))
            self._gpuz_fields["technology"].setText(igs.get("technology", "14 nm"))
            self._gpuz_fields["die_size"].setText(igs.get("die_size", "--"))
            self._gpuz_fields["release_date"].setText(igs.get("release_date", "--"))
            self._gpuz_fields["transistors"].setText(igs.get("transistors", "--"))
            self._gpuz_fields["vbios"].setText(f"System BIOS ({ident.get('bios_version', '--')})")
            self._gpuz_fields["subvendor"].setText(igs.get("subvendor", "ASUS (1043)"))
            self._gpuz_fields["device_id"].setText(igs.get("device_id", "--"))
            rops = igs.get("rops")
            tmus = igs.get("tmus")
            self._gpuz_fields["rops_tmus"].setText(f"{rops} / {tmus}" if rops and tmus else "--")
            self._gpuz_fields["bus_interface"].setText("On-Die Ring Bus (IGD)")
            self._gpuz_fields["shaders"].setText(igs.get("shaders", "--"))
            self._gpuz_fields["api_support"].setText(
                f"Vulkan {igs.get('vulkan_api', 'N/A')} / OpenGL {igs.get('opengl_version', '4.6')}"
            )
            act_mhz = igpu.get("act_freq_mhz", 0)
            max_mhz = igpu.get("max_freq_mhz", 1100)
            p_cur = round((act_mhz * rops) / 1000.0, 1) if rops else 0
            p_max = round((max_mhz * rops) / 1000.0, 1) if rops else 0
            t_cur = round((act_mhz * tmus) / 1000.0, 1) if tmus else 0
            t_max = round((max_mhz * tmus) / 1000.0, 1) if tmus else 0
            self._gpuz_fields["pixel_fillrate"].setText(f"{p_cur} GPixel/s (Max {p_max})")
            self._gpuz_fields["texture_fillrate"].setText(f"{t_cur} GTexel/s (Max {t_max})")
            self._gpuz_fields["mem_type"].setText(igs.get("mem_type", "DDR4 (Shared)"))
            self._gpuz_fields["bus_width"].setText(f"{igs.get('bus_width', 128)} bit")
            self._gpuz_fields["mem_size"].setText(f"Shared ({mem.get('total_gb', '--')} GB Sys)")
            self._gpuz_fields["bandwidth"].setText("Shared System DDR4")
            self._gpuz_fields["driver"].setText(f"{igs.get('driver', 'i915')} ({igs.get('mesa_driver', 'Mesa')})")
            self._gpuz_fields["sli"].setText("N/A")
            self._gpuz_fields["rebar"].setText("Shared UMA")
            self._gpuz_fields["perfcap"].setText("Dynamic GT Freq Scaling")

            self._gpuz_fields["cur_gpu_clk"].setText(f"{act_mhz} MHz (Req: {igpu.get('cur_freq_mhz', 0)} MHz)")
            self._gpuz_fields["cur_mem_clk"].setText("System DDR4 (Shared)")
            self._gpuz_fields["cur_boost_clk"].setText(f"Max {max_mhz} MHz")
            self._gpuz_fields["def_gpu_clk"].setText(f"{igpu.get('min_freq_mhz', 350)} MHz (Min / LFM)")
            self._gpuz_fields["def_mem_clk"].setText("System DDR4")
            self._gpuz_fields["def_boost_clk"].setText(f"{max_mhz} MHz (RP0 Max)")
            self._gpuz_fields["oc_gpu_delta"].setText("Stock (+0 MHz)")
            self._gpuz_fields["oc_mem_delta"].setText("System Managed")
            self._gpuz_fields["live_sensors"].setText(f"Active {act_mhz} / {max_mhz} MHz")
            self.gpuz_oc_badge.setText("STOCK (INTEGRATED)")

            self._set_tech_pill("opencl", igs.get("opencl_supported", False))
            self._set_tech_pill("cuda", False)
            self._set_tech_pill("vulkan", igs.get("vulkan_api", "N/A") != "N/A", f"Vulkan {igs.get('vulkan_api', '')}".strip())
            self._set_tech_pill("ray_tracing", False)
            self._set_tech_pill("physx", False)
            self._set_tech_pill("opengl", True, f"OpenGL {igs.get('opengl_version', '4.6')}")
            self._set_tech_pill("nvenc", False, "QuickSync")
            return

        # Discrete NVIDIA GPU view
        ds = dgpu.get("specs", {})
        self.gpuz_uefi_badge.setText("☑ UEFI" if ds.get("uefi") else "☐ Legacy BIOS")
        self._gpuz_fields["name"].setText(dgpu.get("name", "NVIDIA GPU"))
        self._gpuz_fields["gpu_chip"].setText(ds.get("gpu_chip", "N/A"))
        self._gpuz_fields["revision"].setText(ds.get("revision", "N/A"))
        self._gpuz_fields["technology"].setText(ds.get("technology", "N/A"))
        self._gpuz_fields["die_size"].setText(ds.get("die_size", "N/A"))
        self._gpuz_fields["release_date"].setText(ds.get("release_date", "N/A"))
        self._gpuz_fields["transistors"].setText(ds.get("transistors", "N/A"))
        self._gpuz_fields["vbios"].setText(ds.get("vbios", "N/A"))
        self._gpuz_fields["subvendor"].setText(ds.get("subvendor", "N/A"))
        self._gpuz_fields["device_id"].setText(ds.get("formatted_device_id", ds.get("device_id", "N/A")))

        rops = ds.get("rops")
        tmus = ds.get("tmus")
        self._gpuz_fields["rops_tmus"].setText(f"{rops} / {tmus}" if rops and tmus else "N/A")

        cur_pcie = f"x{dgpu['pcie_width']} {dgpu['pcie_gen']}.0" if dgpu.get("pcie_gen") else "N/A"
        self._gpuz_fields["bus_interface"].setText(f"{ds.get('pcie_max', 'PCIe')} @ {cur_pcie}")
        self._gpuz_fields["shaders"].setText(ds.get("shaders", "N/A"))
        self._gpuz_fields["api_support"].setText(
            f"Vulkan {ds.get('vulkan_api', 'N/A')} / OpenGL {ds.get('opengl_version', '4.6')}"
        )

        p_cur = dgpu.get("pixel_fillrate_gp_s")
        p_max = dgpu.get("max_pixel_fillrate_gp_s")
        t_cur = dgpu.get("texture_fillrate_gt_s")
        t_max = dgpu.get("max_texture_fillrate_gt_s")
        self._gpuz_fields["pixel_fillrate"].setText(
            f"{p_cur} GPixel/s (Max {p_max})" if p_cur is not None else "N/A"
        )
        self._gpuz_fields["texture_fillrate"].setText(
            f"{t_cur} GTexel/s (Max {t_max})" if t_cur is not None else "N/A"
        )

        self._gpuz_fields["mem_type"].setText(ds.get("mem_type", "N/A"))
        bus_w = ds.get("bus_width")
        self._gpuz_fields["bus_width"].setText(f"{bus_w} bit" if bus_w else "N/A")
        self._gpuz_fields["mem_size"].setText(
            f"{dgpu.get('vram_total_mb', 0)} MB ({dgpu.get('vram_used_mb', 0)} MB used • BAR1 {ds.get('bar1_total_mb', 0)} MB)"
        )
        bw_cur = dgpu.get("bandwidth_gb_s")
        bw_max = dgpu.get("max_bandwidth_gb_s")
        self._gpuz_fields["bandwidth"].setText(
            f"{bw_cur} GB/s (Max {bw_max} GB/s)" if bw_cur is not None else "N/A"
        )
        self._gpuz_fields["driver"].setText(
            f"{dgpu.get('driver', 'N/A')} (CUDA {ds.get('cuda_version', 'N/A')}) / Linux"
        )
        self._gpuz_fields["sli"].setText(ds.get("sli", "Disabled"))
        self._gpuz_fields["rebar"].setText(ds.get("resizable_bar", "Disabled"))
        self._gpuz_fields["perfcap"].setText(f"{dgpu.get('pstate', 'N/A')} • {dgpu.get('perfcap_reason', '')}")

        # Clocks & Overclocking Info
        self._gpuz_fields["cur_gpu_clk"].setText(
            f"{dgpu.get('clock_gfx_mhz', 0)} MHz  (SM {dgpu.get('clock_sm_mhz', 0)} MHz)"
        )
        self._gpuz_fields["cur_mem_clk"].setText(
            f"{dgpu.get('clock_mem_real_mhz', 0)} MHz  ({dgpu.get('clock_mem_mhz', 0)} MHz eff.)"
        )
        self._gpuz_fields["cur_boost_clk"].setText(
            f"Boost Max {dgpu.get('clock_gfx_max_mhz', 0)} MHz  •  Mem Max {dgpu.get('clock_mem_max_real_mhz', 0)} MHz ({dgpu.get('clock_mem_max_mhz', 0)} eff.)"
        )
        self._gpuz_fields["def_gpu_clk"].setText(f"{dgpu.get('default_base_mhz', '--')} MHz")
        self._gpuz_fields["def_mem_clk"].setText(
            f"{dgpu.get('default_mem_real_mhz', '--')} MHz  ({dgpu.get('default_mem_eff_mhz', '--')} MHz eff.)"
        )
        self._gpuz_fields["def_boost_clk"].setText(
            f"{dgpu.get('default_boost_mhz', '--')} MHz Spec  (Max {dgpu.get('default_max_boost_mhz', '--')} MHz)"
        )

        oc_g = dgpu.get("oc_gfx_offset_mhz", 0)
        oc_m_real = dgpu.get("oc_mem_real_offset_mhz", 0)
        oc_m_eff = dgpu.get("oc_mem_eff_offset_mhz", 0)
        self._gpuz_fields["oc_gpu_delta"].setText(
            f"+{oc_g} MHz (Overclocked)" if oc_g > 0 else f"{oc_g} MHz (Underclocked)" if oc_g < 0 else "+0 MHz (Stock)"
        )
        self._gpuz_fields["oc_mem_delta"].setText(
            f"+{oc_m_real} MHz (+{oc_m_eff} eff.)" if oc_m_eff > 0 else f"{oc_m_real} MHz ({oc_m_eff} eff.)" if oc_m_eff < 0 else "+0 MHz (Stock)"
        )
        self._gpuz_fields["live_sensors"].setText(
            f"GPU {dgpu['util_pct']}% • Mem {dgpu['mem_util_pct']}% • Enc {dgpu['enc_util_pct']}% • Dec {dgpu['dec_util_pct']}%"
        )

        if oc_g != 0 or oc_m_eff != 0:
            self.gpuz_oc_badge.setText(f"OVERCLOCKED (GPU {oc_g:+d} / MEM {oc_m_eff:+d} MHz)")
            self.gpuz_oc_badge.setStyleSheet(
                "background-color: #2b1810; color: #ffaa00; border: 1px solid #ff7700; "
                "padding: 3px 10px; border-radius: 10px; font-size: 11px; font-weight: bold;"
            )
        else:
            self.gpuz_oc_badge.setText("STOCK CLOCKS (+0 MHz OC)")
            self.gpuz_oc_badge.setStyleSheet(
                "background-color: #102418; color: #00d26a; border: 1px solid #1e4d32; "
                "padding: 3px 10px; border-radius: 10px; font-size: 11px; font-weight: bold;"
            )

        self._set_tech_pill("opencl", ds.get("opencl_supported", False))
        self._set_tech_pill("cuda", ds.get("cuda_version", "N/A") != "N/A", f"CUDA {ds.get('cuda_version', '')}".strip())
        self._set_tech_pill("vulkan", ds.get("vulkan_api", "N/A") != "N/A", f"Vulkan {ds.get('vulkan_api', '')}".strip())
        self._set_tech_pill("ray_tracing", ds.get("ray_tracing", False))
        self._set_tech_pill("physx", ds.get("physx_supported", True))
        self._set_tech_pill("opengl", ds.get("opengl_version", "N/A") != "N/A", f"OpenGL {ds.get('opengl_version', '4.6')}")
        self._set_tech_pill("nvenc", True)

    def _populate_cpuz_static(self, cpuz: Dict):
        if self._cpuz_static_populated:
            return
        self._cpuz_static_populated = True
        proc = cpuz.get("processor", {})
        mb = cpuz.get("mainboard", {})

        self._cpuz_fields["name"].setText(proc.get("name", "--"))
        self._cpuz_fields["vendor"].setText(proc.get("vendor", "--"))
        self._cpuz_fields["architecture"].setText(proc.get("architecture", "--"))
        self._cpuz_fields["cpuid_ids"].setText(
            f"Fam {proc.get('family', '--')} | Mod {proc.get('model_id', '--')} | Step {proc.get('stepping', '--')}"
        )
        self._cpuz_fields["microcode"].setText(str(proc.get("microcode", "--")))
        self._cpuz_fields["topology"].setText(
            f"{proc.get('physical_cores', '--')} Cores / {proc.get('logical_threads', '--')} Threads"
        )
        base = f"{proc['base_freq_mhz']} MHz" if proc.get("base_freq_mhz") else "--"
        self._cpuz_fields["clock_range"].setText(
            f"Base {base} | {proc.get('min_freq_mhz', '--')}–{proc.get('max_freq_mhz', '--')} MHz"
        )
        self._cpuz_fields["virtualization"].setText(proc.get("virtualization", "--"))
        self._cpuz_fields["bogomips"].setText(str(proc.get("bogomips", "--")))
        self._cpuz_fields["address_sizes"].setText(str(proc.get("address_sizes", "--")))

        badges = proc.get("isa_badges", [])
        self.cpuz_isa_lbl.setText("  •  ".join(badges) if badges else "--")
        flags = proc.get("flags", [])
        self.cpuz_flags_lbl.setText("Flags: " + " ".join(flags) if flags else "")

        while self.cpuz_caches_grid.count():
            item = self.cpuz_caches_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for idx, c in enumerate(cpuz.get("caches", [])):
            box, lbl = self._create_spec_box(
                c["name"],
                f"{c['instances']} × {c['size']}  ({c['ways']}, {c['line_bytes']}B line)",
                "#ffffff",
            )
            self.cpuz_caches_grid.addWidget(box, idx // 2, idx % 2)

        self._mb_fields["manufacturer"].setText(mb.get("manufacturer", "--"))
        self._mb_fields["model"].setText(f"{mb.get('model', '--')} (Rev {mb.get('revision', '--')})")
        self._mb_fields["bios_vendor"].setText(mb.get("bios_vendor", "--"))
        self._mb_fields["bios_ver_date"].setText(f"{mb.get('bios_version', '--')} ({mb.get('bios_date', '--')})")
        self._mb_fields["host_bridge"].setText(mb.get("host_bridge", "--"))
        self._mb_fields["chipset"].setText(mb.get("chipset", "--"))

    # ==========================================================================
    # Page 9: System Integration & ROG Key
    # ==========================================================================

    def _build_system_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)

        # Card 1: System Identity
        id_card = QFrame()
        id_card.setObjectName("card")
        il = QVBoxLayout(id_card)
        il.setContentsMargins(16, 14, 16, 14)
        il.setSpacing(6)
        i_hdr = QLabel("SYSTEM & FIRMWARE IDENTITY")
        i_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        il.addWidget(i_hdr)
        self.sys_identity_lbl = QLabel("Loading system information...")
        self.sys_identity_lbl.setStyleSheet("color: #b5c0d8; font-size: 12px; line-height: 1.5;")
        il.addWidget(self.sys_identity_lbl)
        layout.addWidget(id_card)

        # Card 2: Permanent Bazzite Installation
        inst_card = QFrame()
        inst_card.setObjectName("card")
        inl = QVBoxLayout(inst_card)
        inl.setContentsMargins(16, 14, 16, 14)
        inl.setSpacing(10)

        ih = QHBoxLayout()
        in_hdr = QLabel("PERMANENT BAZZITE INSTALLATION")
        in_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        self.install_status_badge = QLabel("CHECKING...")
        self.install_status_badge.setStyleSheet("font-weight: bold; font-size: 11px; color: #00c3ff;")
        ih.addWidget(in_hdr)
        ih.addStretch()
        ih.addWidget(self.install_status_badge)
        inl.addLayout(ih)

        in_desc = QLabel(
            "Installs ROG Control Center permanently to ~/.local/share/rog-control-center and "
            "~/.local/bin/rog-control-center so it stays in your Bazzite Application Launcher "
            "across updates and even if external drives are disconnected."
        )
        in_desc.setWordWrap(True)
        in_desc.setStyleSheet("color: #9aa6c0; font-size: 12px;")
        inl.addWidget(in_desc)

        self.autostart_chk = QCheckBox("Start minimized in System Tray on login (instant ROG Key response)")
        self.autostart_chk.toggled.connect(self._on_autostart_toggled)
        inl.addWidget(self.autostart_chk)

        self.tray_close_chk = QCheckBox("Minimize to System Tray when closing window")
        self.tray_close_chk.setChecked(self.engine.config.get("minimize_to_tray", True))
        self.tray_close_chk.toggled.connect(self._on_tray_close_toggled)
        inl.addWidget(self.tray_close_chk)

        in_btns = QHBoxLayout()
        self.install_btn = QPushButton("Install Permanently on Bazzite")
        self.install_btn.setObjectName("rog_red_btn")
        self.install_btn.clicked.connect(self._on_install_permanently_clicked)
        self.uninstall_btn = QPushButton("Uninstall User Copy")
        self.uninstall_btn.clicked.connect(self._on_uninstall_clicked)
        in_btns.addWidget(self.install_btn)
        in_btns.addWidget(self.uninstall_btn)
        in_btns.addStretch()
        inl.addLayout(in_btns)
        layout.addWidget(inst_card)

        # Card 3: ROG Key Binding (KDE Plasma 6)
        rog_card = QFrame()
        rog_card.setObjectName("card")
        rl = QVBoxLayout(rog_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.setSpacing(10)

        rh = QHBoxLayout()
        r_hdr = QLabel("ASUS ROG KEY SHORTCUT (KDE PLASMA)")
        r_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff; letter-spacing: 1px;")
        self.rog_key_badge = QLabel("Shortcut: Not Checked")
        self.rog_key_badge.setStyleSheet("color: #00d26a; font-weight: bold; font-size: 11px;")
        rh.addWidget(r_hdr)
        rh.addStretch()
        rh.addWidget(self.rog_key_badge)
        rl.addLayout(rh)

        r_desc = QLabel(
            "Binds your laptop's physical ROG button (and Meta+Shift+R fallback) as a KDE Plasma global "
            "shortcut to open or toggle ROG Control Center anytime."
        )
        r_desc.setWordWrap(True)
        r_desc.setStyleSheet("color: #9aa6c0; font-size: 12px;")
        rl.addWidget(r_desc)

        r_btns = QHBoxLayout()
        bind_def_btn = QPushButton("Bind Default ASUS ROG Keys")
        bind_def_btn.setObjectName("rog_red_btn")
        bind_def_btn.clicked.connect(self._on_bind_default_rog_keys)
        detect_btn = QPushButton("Press ROG Key to Detect & Bind...")
        detect_btn.clicked.connect(self._on_detect_rog_key_clicked)
        r_btns.addWidget(bind_def_btn)
        r_btns.addWidget(detect_btn)
        r_btns.addStretch()
        rl.addLayout(r_btns)
        layout.addWidget(rog_card)

        # Card 4: ACPI Driver & Rescue
        acpi_card = QFrame()
        acpi_card.setObjectName("card")
        al = QHBoxLayout(acpi_card)
        al.setContentsMargins(16, 14, 16, 14)
        a_info = QVBoxLayout()
        a_hdr = QLabel("ACPI KERNEL DRIVER & RESCUE")
        a_hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
        a_sub = QLabel("Manages acpi_call.ko, boot/wake systemd persistence, and stuck-fan recovery.")
        a_sub.setStyleSheet("color: #9aa6c0; font-size: 12px;")
        self.acpi_boot_badge = QLabel("Checking boot persistence...")
        self.acpi_boot_badge.setStyleSheet("color: #9aa6c0; font-size: 11px; font-weight: bold;")
        a_info.addWidget(a_hdr)
        a_info.addWidget(a_sub)
        a_info.addWidget(self.acpi_boot_badge)
        al.addLayout(a_info)
        al.addStretch()

        drv_btn = QPushButton("Activate / Setup ACPI Driver")
        drv_btn.clicked.connect(self._on_setup_driver_clicked)
        fix_btn = QPushButton("Fix Stuck Fan")
        fix_btn.clicked.connect(self._on_fix_stuck_fan_clicked)
        al.addWidget(drv_btn)
        al.addWidget(fix_btn)
        layout.addWidget(acpi_card)

        layout.addStretch()
        return page

    # ==========================================================================
    # Telemetry Update Handler
    # ==========================================================================

    def _on_telemetry_snapshot(self, snap: Dict):
        self._last_snapshot = snap
        fan = snap["fan"]
        cpu = snap["cpu"]
        mem = snap["memory"]
        storage = snap["storage"]
        gpu = snap["gpu"]
        dgpu = gpu["dgpu"]
        igpu = gpu["igpu"]
        temps = snap["temperatures"]
        pk = snap["power_kbd"]
        ident = snap["identity"]

        # Sidebar & Footer Identity
        self.sidebar_model_lbl.setText(f"{ident['product_name']} • Bazzite {ident.get('version_id', '')}".strip())
        uptime_str = _format_uptime(ident.get("uptime_seconds", 0))
        self.telemetry_info.setText(
            f"{ident['product_name']} | {ident['os_name']} | Kernel {ident['kernel']} | Uptime {uptime_str}"
        )

        # Sidebar Power Card
        if pk["ac_online"] is True:
            self.sidebar_ac_lbl.setText("🔌 AC Power Connected")
            self.sidebar_ac_lbl.setStyleSheet("font-weight: bold; font-size: 11px; color: #00d26a;")
        elif pk["ac_online"] is False:
            self.sidebar_ac_lbl.setText("🔋 On Battery Power")
            self.sidebar_ac_lbl.setStyleSheet("font-weight: bold; font-size: 11px; color: #ffaa00;")
        bat_txt = f"Battery: {pk['battery_pct']}%" if pk["battery_pct"] is not None else "Battery: N/A"
        if pk["battery_status"] not in ("Unknown", ""):
            bat_txt += f" ({pk['battery_status']})"
        self.sidebar_bat_lbl.setText(bat_txt)

        # ACPI Status & Banner
        acpi_ok = fan["acpi_available"]
        if acpi_ok:
            self.status_badge.setText("● ACPI READY")
            self.status_badge.setStyleSheet(
                "background-color: #0c2b18; color: #00d26a; border: 1px solid #00d26a; "
                "padding: 6px 12px; border-radius: 12px; font-weight: bold; font-size: 11px;"
            )
            self.driver_banner.setVisible(False)
        else:
            self.status_badge.setText("▲ ACPI NOT LOADED")
            self.status_badge.setStyleSheet(
                "background-color: #3b1119; color: #ff3355; border: 1px solid #ff0033; "
                "padding: 6px 12px; border-radius: 12px; font-weight: bold; font-size: 11px;"
            )
            self.driver_banner.setVisible(True)

        prof_name = fan.get("active_profile", "balanced").upper()
        self.header_profile_badge.setText(f"PROFILE: {prof_name}")
        self.hud_fan_pill.setText(f"FAN: {fan['fan_rpm']} RPM")
        self.hud_cpu_pill.setText(f"CPU: {fan['cpu_temp']}°C • {cpu['total_usage_pct']:.0f}%")
        self.hud_gpu_pill.setText(f"GPU: {dgpu['temp_c']}°C • {dgpu['util_pct']}%")

        # Tray Tooltip
        if self.tray_icon:
            self.tray_icon.setToolTip(
                f"ROG Control Center\n"
                f"Fan: {fan['fan_rpm']} RPM | CPU: {cpu['total_usage_pct']}% ({fan['cpu_temp']}°C)\n"
                f"GPU: {dgpu['temp_c']}°C ({dgpu['util_pct']}%) | RAM: {mem['used_pct']}%"
            )

        # --- Dashboard Updates ---
        fan_rpm = fan["fan_rpm"]
        fan_sub = "100% MAX OVERBOOST" if fan_rpm >= 4750 else f"{fan['fan_percent']}% OF MAX"
        self.dash_fan_gauge.set_value(fan_rpm, subtitle=fan_sub)
        self.dash_cpu_gauge.set_value(
            cpu["total_usage_pct"],
            subtitle=f"{fan['cpu_temp']}°C • {cpu['avg_freq_mhz']} MHz",
        )
        self.dash_gpu_gauge.set_value(
            dgpu["temp_c"],
            subtitle=f"LOAD {dgpu['util_pct']}% • {dgpu['vram_used_mb']}MB",
        )
        self.dash_mem_gauge.set_value(
            mem["used_pct"],
            subtitle=f"{mem['used_gb']} / {mem['total_gb']} GB",
        )
        self.dash_load_chart.push_values({
            "CPU": cpu["total_usage_pct"],
            "GPU": dgpu["util_pct"],
            "RAM": mem["used_pct"],
        })
        self.dash_temp_chart.push_values({
            "CPU": fan["cpu_temp"],
            "GPU": dgpu["temp_c"],
        })

        vols = storage.get("volumes", [])
        disks = storage.get("disks", [])
        nvme_temp = next((d["temp_c"] for d in disks if d.get("temp_c") is not None), None)
        vol_summary = f"{vols[0]['label']}: {vols[0]['used_pct']}%" if vols else "No volumes"
        nvme_txt = f" | NVMe: {nvme_temp}°C" if nvme_temp is not None else ""
        self.dash_storage_lbl.setText(f"Storage: {vol_summary}{nvme_txt}")
        self.dash_clocks_lbl.setText(
            f"Clocks: CPU {cpu['avg_freq_mhz']} MHz | dGPU {dgpu['clock_gfx_mhz']} MHz"
        )
        for lvl, kb in enumerate(self._kbd_buttons):
            active_kb = (lvl == pk["kbd_level"])
            kb.setStyleSheet(
                f"padding: 4px 10px; font-size: 11px; "
                f"{'background-color: #ff0033; border: 1px solid #ffffff;' if active_kb else ''}"
            )
            kb.setEnabled(pk["kbd_available"] and pk["kbd_writable"])

        # --- Fan Page Updates ---
        self.fan_gauge.set_value(fan_rpm, subtitle=fan_sub)
        self.cpu_gauge.set_value(fan["cpu_temp"], subtitle="PACKAGE TEMP")
        self.gpu_gauge.set_value(dgpu["temp_c"], subtitle=f"LOAD: {dgpu['util_pct']}%")

        # --- CPU Page Updates ---
        self.cpu_page_gauge.set_value(
            cpu["total_usage_pct"],
            subtitle=f"{fan['cpu_temp']}°C • {cpu['avg_freq_mhz']} MHz",
        )
        self.cpu_model_lbl.setText(cpu["model"])
        self.cpu_specs_lbl.setText(
            f"{cpu['physical_cores']} Physical Cores / {cpu['logical_threads']} Threads  •  "
            f"Governor: {cpu['governor']} ({cpu['driver']})"
        )
        self.cpu_clock_lbl.setText(
            f"Avg Clock: {cpu['avg_freq_mhz']} MHz  |  Peak Core: {cpu['max_active_freq_mhz']} MHz  |  "
            f"Range: {cpu['min_freq_mhz']}–{cpu['max_freq_mhz']} MHz"
        )
        la = cpu["load_avg"]
        pwr_txt = f"  |  Package Power: {cpu['power_watts']} W" if cpu.get("power_watts") is not None else ""
        self.cpu_loadavg_lbl.setText(f"Load Average (1m / 5m / 15m): {la[0]} / {la[1]} / {la[2]}{pwr_txt}")
        self.cpu_history_chart.push_values({"Total %": cpu["total_usage_pct"]})

        cores = cpu["cores"]
        self._ensure_core_cards(len(cores))
        for i, c in enumerate(cores):
            w = self._core_widgets[i]
            u = c["usage_pct"]
            w["pct"].setText(f"{u:.0f}%")
            w["bar"].set_percent(u)
            w["freq"].setText(f"{c['freq_mhz']} MHz")
            w["temp"].setText(f"{c['temp_c']}°C" if c["temp_c"] is not None else "--")

        # --- Memory Page Updates ---
        self.mem_page_gauge.set_value(mem["used_pct"], subtitle=f"{mem['used_gb']} GB USED")
        self.mem_headline_lbl.setText(
            f"System Memory: {mem['used_gb']} / {mem['total_gb']} GB ({mem['used_pct']}%)"
        )
        tot_gb = max(0.01, mem["total_gb"])
        self.mem_stacked_bar.set_ratios(mem["apps_gb"] / tot_gb, mem["cached_gb"] / tot_gb)
        self.mem_legend_lbl.setText(
            f"🟥 Apps: {mem['apps_gb']} GB   |   🟦 Cache & Buffers: {mem['cached_gb']} GB   |   "
            f"Available: {mem['available_gb']} GB   |   Free: {mem['free_gb']} GB"
        )
        self.mem_extra_lbl.setText(
            f"Shared (Shmem): {mem['shmem_gb']} GB   |   Committed Virtual Memory: {mem['committed_gb']} GB"
        )
        self.swap_title_lbl.setText(mem["swap_label"].upper())
        self.swap_val_lbl.setText(f"{mem['swap_used_gb']} / {mem['swap_total_gb']} GB ({mem['swap_pct']}%)")
        self.swap_bar.set_percent(mem["swap_pct"])
        self.mem_history_chart.push_values({"RAM %": mem["used_pct"], "Swap %": mem["swap_pct"]})

        # --- Storage Page Updates ---
        self._render_storage_lists(storage)

        # --- Temperatures Page Updates ---
        sensors = temps["sensors"]
        self.temp_cpu_gauge.set_value(temps["cpu_package_c"], subtitle=f"CRIT {temps['cpu_crit_c']}°C")
        self.temp_gpu_gauge.set_value(dgpu["temp_c"], subtitle="NVIDIA CORE")
        nvme_s = next((s for s in sensors if s["source"] == "nvme"), None)
        self.temp_nvme_gauge.set_value(nvme_s["temp_c"] if nvme_s else 0, subtitle="NVME COMPOSITE")
        acpi_s = next((s for s in sensors if s["source"] in ("acpitz", "pch_skylake")), None)
        self.temp_acpi_gauge.set_value(acpi_s["temp_c"] if acpi_s else 0, subtitle=acpi_s["label"] if acpi_s else "SYSTEM")
        self.temp_history_chart.push_values({"CPU °C": temps["cpu_package_c"], "GPU °C": dgpu["temp_c"]})
        self._render_thermal_sensors(sensors)

        # --- GPU Page Updates ---
        self.gpu_name_lbl.setText(dgpu["name"])
        pcie_str = f"Gen {dgpu['pcie_gen']} x{dgpu['pcie_width']}" if dgpu["pcie_gen"] else "N/A"
        self.gpu_meta_lbl.setText(f"Driver {dgpu['driver']}  •  P-State: {dgpu['pstate']}  •  PCIe {pcie_str}")
        self.gpu_page_temp_gauge.set_value(dgpu["temp_c"], subtitle="CORE TEMP")
        self.gpu_page_util_gauge.set_value(dgpu["util_pct"], subtitle="GPU CORE")
        self.gpu_page_vram_gauge.set_value(dgpu["vram_pct"], subtitle=f"{dgpu['vram_used_mb']} MiB")

        self.gpu_vram_lbl.setText(f"VRAM: {dgpu['vram_used_mb']} / {dgpu['vram_total_mb']} MiB ({dgpu['vram_pct']}%)")
        self.gpu_vram_bar.set_percent(dgpu["vram_pct"])

        gfx_pct = (dgpu["clock_gfx_mhz"] / float(max(1, dgpu["clock_gfx_max_mhz"]))) * 100.0
        self.gpu_gfx_clk_lbl.setText(f"Graphics Clock: {dgpu['clock_gfx_mhz']} / {dgpu['clock_gfx_max_mhz']} MHz")
        self.gpu_gfx_clk_bar.set_percent(gfx_pct, auto_warn=False)

        mem_pct = (dgpu["clock_mem_mhz"] / float(max(1, dgpu["clock_mem_max_mhz"]))) * 100.0
        self.gpu_mem_clk_lbl.setText(f"Memory Clock: {dgpu['clock_mem_mhz']} / {dgpu['clock_mem_max_mhz']} MHz")
        self.gpu_mem_clk_bar.set_percent(mem_pct, auto_warn=False)

        self.gpu_mem_ctrl_lbl.setText(f"Memory Controller Load: {dgpu['mem_util_pct']}%")
        self.gpu_mem_ctrl_bar.set_percent(dgpu["mem_util_pct"])

        pwr_s = f"{dgpu['power_draw_w']} W / {dgpu['power_limit_w']} W" if dgpu["power_draw_w"] is not None else "N/A"
        self.gpu_power_lbl.setText(
            f"Power: {pwr_s}  •  NVENC: {dgpu['enc_util_pct']}%  •  NVDEC: {dgpu['dec_util_pct']}%  •  "
            f"PerfCap: {dgpu['perfcap_reason']}  •  PCI: {dgpu['pci_bus']}"
        )
        self.gpu_history_chart.push_values({"Core %": dgpu["util_pct"], "Temp °C": dgpu["temp_c"]})

        # Update NVML Overclock active badge
        nvml_oc = dgpu.get("nvml_oc", {})
        if nvml_oc.get("supported"):
            oc_c = nvml_oc.get("core_offset_mhz", 0)
            oc_m = nvml_oc.get("mem_offset_mhz", 0)
            if oc_c != 0 or oc_m != 0:
                self.gpu_oc_active_badge.setText(f"ACTIVE OC ({oc_c:+d} / {oc_m:+d} MHz)")
                self.gpu_oc_active_badge.setStyleSheet(
                    "background-color: #2b1810; color: #ffaa00; border: 1px solid #ff7700; "
                    "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
                )
            else:
                self.gpu_oc_active_badge.setText("STOCK (0 / 0 MHz)")
                self.gpu_oc_active_badge.setStyleSheet(
                    "background-color: #102418; color: #00e676; border: 1px solid #1e4d32; "
                    "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
                )
        else:
            self.gpu_oc_active_badge.setText("NVML READ-ONLY")

        # Feed live temp & track peaks during GPU stress test
        if getattr(self, "_stress_worker", None) and self._stress_worker.isRunning():
            self._stress_worker.update_temp(dgpu["temp_c"])
            self._stress_peak_temp = max(getattr(self, "_stress_peak_temp", 0), dgpu["temp_c"])
            self._stress_peak_clk = max(getattr(self, "_stress_peak_clk", 0), dgpu["clock_gfx_mhz"])
            self.stress_peak_lbl.setText(f"{self._stress_peak_temp}°C  •  {self._stress_peak_clk} MHz")

        if igpu["available"]:
            self.igpu_name_lbl.setText(igpu["name"])
            self.igpu_freq_lbl.setText(
                f"Active: {igpu['act_freq_mhz']} MHz  (Requested: {igpu['cur_freq_mhz']} MHz  •  "
                f"Range: {igpu['min_freq_mhz']}–{igpu['max_freq_mhz']} MHz)"
            )
            ipct = (igpu["act_freq_mhz"] / float(max(1, igpu["max_freq_mhz"]))) * 100.0
            self.igpu_bar.set_percent(ipct, auto_warn=False)

        # --- CPU-Z & GPU-Z Page Updates ---
        cpuz = snap.get("cpuz", {})
        if cpuz:
            self._populate_cpuz_static(cpuz)
            self._cpuz_fields["live_clock"].setText(
                f"{cpu['avg_freq_mhz']} MHz avg  /  {cpu['max_active_freq_mhz']} MHz peak"
            )
            self._cpuz_fields["governor"].setText(f"{cpu['driver']} / {cpu['governor']}")
            self._mb_fields["memory_total"].setText(
                f"{mem['total_gb']} GB RAM  ({mem['used_gb']} GB used)  •  {mem['swap_label']}: {mem['swap_total_gb']} GB"
            )

        self._update_gpuz_view(snap)

        # --- Extended HWiNFO Pages, Mini HUD, Game Watcher & Thermal Alerts ---
        self.sensors_page.update_from_snapshot(snap)
        self.bus_page.update_from_snapshot(snap)
        self.battery_page.update_from_snapshot(snap)
        self.process_page.tick_if_visible()
        self.mini_hud.update_from_snapshot(snap)
        self._on_aura_telemetry_tick(fan["cpu_temp"], dgpu["temp_c"])
        alert = self.tuning_page.process_tick(snap)
        if alert:
            self._send_desktop_alert(alert[0], alert[1])

        # --- System Identity ---
        self.sys_identity_lbl.setText(
            f"<b>Hardware:</b> {ident['vendor']} {ident['product_name']}  (BIOS {ident['bios_version']})<br>"
            f"<b>Operating System:</b> {ident['os_name']}  •  <b>Kernel:</b> {ident['kernel']} ({ident['arch']})<br>"
            f"<b>Hostname:</b> {ident['hostname']}  •  <b>Uptime:</b> {uptime_str}"
        )

    # ==========================================================================
    # Fan Control & Profile Actions
    # ==========================================================================

    def _sync_active_profile_ui(self):
        active = self.engine.config.get("active_profile", "balanced")
        self._set_active_button(active)
        boost = self.engine.config.get("boost_percent", 0)
        for s in (self.boost_slider, self.dash_boost_slider):
            s.blockSignals(True)
            s.setValue(boost)
            s.blockSignals(False)
        self._update_boost_label(boost)

    def _update_boost_label(self, val: int):
        if val == 0:
            txt = "AUTO (Standard ROG Curve)"
            col = "#a0aec0"
        elif val >= 95:
            txt = "OVERBOOST 100% (~5100 RPM Max)"
            col = "#ff0033"
        else:
            lvl = max(1, min(7, int(round((val / 100.0) * 8))))
            est = 2000 + (lvl * 390)
            txt = f"LEVEL {lvl} BOOST {val}% (~{est} RPM)"
            col = "#ff7700"

        self.boost_val_label.setText(txt)
        self.boost_val_label.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {col};")
        self.dash_boost_lbl.setText(txt)
        self.dash_boost_lbl.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {col};")

    def _on_boost_slider_changed(self, value: int):
        # Keep Dashboard and Fan sliders synchronized
        for s in (self.boost_slider, self.dash_boost_slider):
            if s.value() != value:
                s.blockSignals(True)
                s.setValue(value)
                s.blockSignals(False)

        self._update_boost_label(value)
        if value >= 95:
            self._set_active_button("turbo")
        elif value == 0:
            self._set_active_button("balanced")
        else:
            self._set_active_button(None)
        self._boost_timer.start(120)

    def _apply_debounced_boost(self):
        val = self.boost_slider.value()
        if self.engine.is_acpi_call_available():
            self.engine.set_fan_boost(val)
            cur = self.engine.config.get("last_applied_temps")
            if cur:
                self._set_curve_ui_values(cur)
        else:
            self.engine.config["boost_percent"] = val
            self.engine.save_config()

    def _on_profile_selected(self, profile_name: str):
        if not self.engine.is_acpi_call_available():
            QMessageBox.warning(
                self, "ACPI Driver Missing",
                "Cannot apply fan curve: /proc/acpi/call is not loaded.\n\n"
                "Activate the ACPI driver in System & ROG Key first.",
            )
            return

        if self.engine.apply_profile(profile_name):
            self._set_active_button(profile_name)
            boost_val = 100 if profile_name == "turbo" else 0
            for s in (self.boost_slider, self.dash_boost_slider):
                s.blockSignals(True)
                s.setValue(boost_val)
                s.blockSignals(False)
            self._update_boost_label(boost_val)

            new_temps = PRESET_PROFILES.get(profile_name, self.engine.config.get("custom_curve"))
            if new_temps:
                self._set_curve_ui_values(new_temps)

    def _set_active_button(self, active_pid: Optional[str]):
        for group in (self._profile_buttons, self._dash_profile_buttons):
            for pid, btn in group.items():
                btn.setProperty("active", "true" if pid == active_pid else "false")
                btn.style().unpolish(btn)
                btn.style().polish(btn)

    def _set_curve_ui_values(self, temps: List[int]):
        for i, t in enumerate(temps):
            if i < len(self._curve_sliders):
                self._curve_sliders[i].blockSignals(True)
                self._curve_sliders[i].setValue(t)
                self._curve_sliders[i].blockSignals(False)
                self._curve_labels[i].setText(f"{t}°C")
        self.curve_chart.set_temps(temps)

    def _on_curve_slider_changed(self, index: int, val: int):
        self._curve_labels[index].setText(f"{val}°C")
        self.curve_chart.set_temps([s.value() for s in self._curve_sliders])

    def _apply_custom_curve(self):
        if not self.engine.is_acpi_call_available():
            QMessageBox.warning(self, "ACPI Driver Missing", "/proc/acpi/call is not loaded.")
            return

        temps = [s.value() for s in self._curve_sliders]
        for i in range(1, len(temps)):
            if temps[i] < temps[i - 1]:
                temps[i] = temps[i - 1]
        self._set_curve_ui_values(temps)

        if self.engine.apply_thresholds(temps):
            self.engine.config["active_profile"] = "custom"
            self.engine.config["custom_curve"] = temps
            self.engine.save_config()
            self._set_active_button(None)
            QMessageBox.information(self, "Success", f"Applied custom thermal curve to ACPI:\n{temps}")
        else:
            QMessageBox.critical(self, "Error", "Failed to write thermal curve to ACPI.")

    def _reset_curve_to_default(self):
        default_temps = PRESET_PROFILES["balanced"]
        self._set_curve_ui_values(default_temps)
        self._on_profile_selected("balanced")

    def _on_fix_stuck_fan_clicked(self):
        res = self.engine.fix_stuck_fan()
        if res:
            self._sync_active_profile_ui()
            QMessageBox.information(
                self, "Fan Reset Completed",
                "Reset commands dispatched:\n"
                "- EC Speed Register set to 0 (Auto)\n"
                "- pwm1_enable set to 2\n"
                "- Balanced curve reapplied to ACPI.",
            )
        else:
            QMessageBox.warning(
                self, "Reset Incomplete",
                "Fan reset dispatched, but ACPI verification failed. Check if the driver is loaded.",
            )

    def _on_kbd_level_clicked(self, level: int):
        self.engine.telemetry.set_kbd_backlight(level)

    # ==========================================================================
    # Safe NVIDIA GPU Overclocking Handlers
    # ==========================================================================

    def _on_gpu_oc_slider_changed(self):
        c_val = self.gpu_oc_core_slider.value()
        m_val = self.gpu_oc_mem_slider.value()
        self.gpu_oc_core_val.setText(f"{c_val:+d} MHz")
        self.gpu_oc_mem_val.setText(f"{m_val:+d} MHz ({m_val/2.0:+.0f} real)")

    def _set_gpu_oc_preset(self, core_mhz: int, mem_mhz: int):
        self.gpu_oc_core_slider.setValue(core_mhz)
        self.gpu_oc_mem_slider.setValue(mem_mhz)
        self._on_gpu_oc_slider_changed()

    def _on_apply_gpu_oc_clicked(self):
        c_val = self.gpu_oc_core_slider.value()
        m_val = self.gpu_oc_mem_slider.value()
        if c_val == 0 and m_val == 0:
            self._on_reset_gpu_oc_clicked()
            return

        tmp = tempfile.NamedTemporaryFile(prefix="rog_oc_", suffix=".txt", delete=False)
        tmp.close()
        self._oc_confirm_file = tmp.name
        self._oc_pending = (c_val, m_val)

        self.gpu_oc_apply_btn.setEnabled(False)
        self.gpu_oc_reset_btn.setEnabled(False)
        self.gpu_oc_apply_btn.setText("Authorizing...")

        self._oc_worker = GpuOcWorker(c_val, m_val, self._oc_confirm_file, self)
        self._oc_worker.applied_signal.connect(self._on_gpu_oc_applied)
        self._oc_worker.finished_signal.connect(self._on_gpu_oc_finished)
        self._oc_worker.start()

    def _on_gpu_oc_applied(self, ok: bool, msg: str):
        if not ok:
            self._cleanup_oc_confirm_file()
            self.gpu_oc_apply_btn.setEnabled(True)
            self.gpu_oc_reset_btn.setEnabled(True)
            self.gpu_oc_apply_btn.setText("Apply & Test (15s Auto-Revert)")
            QMessageBox.warning(self, "Overclock Not Applied", msg)
            return

        c_val, m_val = getattr(self, "_oc_pending", (0, 0))
        dlg = OcConfirmDialog(c_val, m_val, 15, self)
        res = dlg.exec()
        decision = "KEEP" if (res == QDialog.DialogCode.Accepted and dlg.keep_selected) else "REVERT"
        try:
            with open(self._oc_confirm_file, "w", encoding="utf-8") as f:
                f.write(decision)
        except Exception:
            pass

    def _on_gpu_oc_finished(self, status: str):
        self._cleanup_oc_confirm_file()
        self.gpu_oc_apply_btn.setEnabled(True)
        self.gpu_oc_reset_btn.setEnabled(True)
        self.gpu_oc_apply_btn.setText("Apply & Test (15s Auto-Revert)")
        if status.startswith("REVERTED"):
            self._set_gpu_oc_preset(0, 0)
            QMessageBox.information(self, "Reverted to Stock", "GPU clocks have been safely reverted to 0 MHz (Stock).")

    def _on_reset_gpu_oc_clicked(self):
        helper = os.path.join(SCRIPT_DIR, "rog_gpu_oc.py")
        res = subprocess.run(["pkexec", sys.executable, helper, "--reset"], capture_output=True, text=True)
        if res.returncode == 0:
            self._set_gpu_oc_preset(0, 0)
            QMessageBox.information(self, "Stock Restored", "GPU Core and Memory offsets reset to 0 MHz.")
        else:
            QMessageBox.warning(self, "Reset Failed", res.stderr.strip() or res.stdout.strip() or "Authorization canceled.")

    def _cleanup_oc_confirm_file(self):
        p = getattr(self, "_oc_confirm_file", None)
        if p and os.path.exists(p):
            try:
                os.unlink(p)
            except Exception:
                pass
        self._oc_confirm_file = None

    # ==========================================================================
    # NVIDIA GPU Stress & Stability Test Handlers
    # ==========================================================================

    def _on_start_gpu_stress_clicked(self):
        if getattr(self, "_stress_worker", None) and self._stress_worker.isRunning():
            return

        mode = self.stress_mode_combo.currentData()
        dur = int(self.stress_dur_combo.currentData())
        max_t = int(self.stress_temp_combo.currentData())

        self._stress_peak_temp = 0
        self._stress_peak_clk = 0
        if self._last_snapshot:
            dg = self._last_snapshot.get("gpu", {}).get("dgpu", {})
            self._stress_peak_temp = dg.get("temp_c", 0)
            self._stress_peak_clk = dg.get("clock_gfx_mhz", 0)

        self.stress_start_btn.setEnabled(False)
        self.stress_stop_btn.setEnabled(True)
        self.stress_mode_combo.setEnabled(False)
        self.stress_dur_combo.setEnabled(False)
        self.stress_temp_combo.setEnabled(False)

        self.stress_status_badge.setText("● RUNNING STRESS TEST")
        self.stress_status_badge.setStyleSheet(
            "background-color: #2b1019; color: #ff2a55; border: 1px solid #ff003c; "
            "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
        )
        self.stress_err_lbl.setText("0")
        self.stress_err_lbl.setStyleSheet("color: #00e676; font-size: 12px; font-weight: 600;")

        self._stress_worker = GpuStressWorker(mode, dur, max_t, self)
        self._stress_worker.progress_signal.connect(self._on_gpu_stress_progress)
        self._stress_worker.finished_signal.connect(self._on_gpu_stress_finished)
        self._stress_worker.error_signal.connect(self._on_gpu_stress_error)
        self._stress_worker.start()

    def _on_stop_gpu_stress_clicked(self):
        if getattr(self, "_stress_worker", None) and self._stress_worker.isRunning():
            self.stress_stop_btn.setEnabled(False)
            self.stress_status_badge.setText("STOPPING...")
            self._stress_worker.runner.stop()

    def _on_gpu_stress_progress(self, p: Dict):
        dur_str = f"{p['duration_s']}s" if p["duration_s"] > 0 else "∞"
        self.stress_time_lbl.setText(f"{p['elapsed_s']}s / {dur_str}")
        gf = f"{p['gflops']} GFLOPS" if p["gflops"] > 0 else "VRAM Test"
        self.stress_perf_lbl.setText(f"{gf}  ({p['iterations']} passes)")
        errs = p["errors"]
        self.stress_err_lbl.setText(str(errs))
        if errs > 0:
            self.stress_err_lbl.setStyleSheet("color: #ff003c; font-size: 12px; font-weight: bold;")

    def _restore_stress_controls(self):
        self.stress_start_btn.setEnabled(True)
        self.stress_stop_btn.setEnabled(False)
        self.stress_mode_combo.setEnabled(True)
        self.stress_dur_combo.setEnabled(True)
        self.stress_temp_combo.setEnabled(True)

    def _on_gpu_stress_finished(self, res: Dict):
        self._restore_stress_controls()
        errs = res.get("errors", 0)
        reason = res.get("stop_reason", "completed")
        gf = f"{res['gflops']} GFLOPS" if res.get("gflops", 0) > 0 else "VRAM Test"
        self.stress_perf_lbl.setText(f"{gf}  ({res.get('iterations', 0)} passes)")
        self.stress_err_lbl.setText(str(errs))

        if errs > 0:
            self.stress_status_badge.setText(f"FAILED ({errs} ERRORS)")
            self.stress_status_badge.setStyleSheet(
                "background-color: #3b1119; color: #ff3355; border: 1px solid #ff003c; "
                "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
            )
        elif reason.startswith("thermal_limit"):
            self.stress_status_badge.setText("STOPPED: THERMAL CUTOFF")
            self.stress_status_badge.setStyleSheet(
                "background-color: #2b1810; color: #ffaa00; border: 1px solid #ff7700; "
                "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
            )
        elif reason == "stopped_by_user":
            self.stress_status_badge.setText("STOPPED (0 ERRORS)")
            self.stress_status_badge.setStyleSheet(
                "background-color: #131929; color: #00d4ff; border: 1px solid #242f4a; "
                "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
            )
        else:
            self.stress_status_badge.setText("PASSED (0 ERRORS)")
            self.stress_status_badge.setStyleSheet(
                "background-color: #102418; color: #00e676; border: 1px solid #1e4d32; "
                "padding: 3px 10px; border-radius: 8px; font-weight: bold; font-size: 11px;"
            )

    def _on_gpu_stress_error(self, err_msg: str):
        self._restore_stress_controls()
        self.stress_status_badge.setText("ERROR")
        QMessageBox.warning(self, "GPU Stress Test Error", err_msg)

    def _on_toggle_3d_shader_window(self):
        proc = getattr(self, "_stress_3d_proc", None)
        if proc and proc.poll() is None:
            proc.terminate()
            self._stress_3d_proc = None
            self.stress_3d_btn.setText("Open 3D Shader Window (PRIME)")
            return

        script = os.path.join(SCRIPT_DIR, "rog_gpu_stress.py")
        env = os.environ.copy()
        env["__NV_PRIME_RENDER_OFFLOAD"] = "1"
        env["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
        env["__VK_LAYER_NV_optimus"] = "NVIDIA_only"
        self._stress_3d_proc = subprocess.Popen([sys.executable, script, "--3d-window"], env=env)
        self.stress_3d_btn.setText("Close 3D Shader Window")

    # ==========================================================================
    # Bazzite Installation, ROG Key & ACPI Driver Handlers
    # ==========================================================================

    def _refresh_integration_status(self):
        installed = sysint.is_permanently_installed()
        running_inst = sysint.is_running_from_installed()
        if installed:
            txt = "● INSTALLED (ACTIVE COPY)" if running_inst else "● INSTALLED IN ~/.local"
            self.install_status_badge.setText(txt)
            self.install_status_badge.setStyleSheet("color: #00d26a; font-weight: bold; font-size: 11px;")
            self.install_btn.setText("Update / Reinstall System Copy")
            self.uninstall_btn.setEnabled(True)
        else:
            self.install_status_badge.setText("○ RUNNING PORTABLE (NOT INSTALLED)")
            self.install_status_badge.setStyleSheet("color: #ffaa00; font-weight: bold; font-size: 11px;")
            self.install_btn.setText("Install Permanently on Bazzite")
            self.uninstall_btn.setEnabled(False)

        self.autostart_chk.blockSignals(True)
        self.autostart_chk.setChecked(sysint.is_autostart_enabled())
        self.autostart_chk.blockSignals(False)

        bound = sysint.get_bound_kde_shortcuts()
        if bound:
            self.rog_key_badge.setText(f"Bound: {', '.join(bound)}")
            self.rog_key_badge.setStyleSheet("color: #00d26a; font-weight: bold; font-size: 11px;")
        else:
            self.rog_key_badge.setText("Not Bound Yet (or Default Desktop Entry)")
            self.rog_key_badge.setStyleSheet("color: #ffaa00; font-weight: bold; font-size: 11px;")

        boot_ok, boot_msg = sysint.get_acpi_boot_service_status()
        if boot_ok:
            self.acpi_boot_badge.setText(f"● {boot_msg}")
            self.acpi_boot_badge.setStyleSheet("color: #00d26a; font-weight: bold; font-size: 11px;")
        else:
            self.acpi_boot_badge.setText(f"▲ {boot_msg}")
            self.acpi_boot_badge.setStyleSheet("color: #ffaa00; font-weight: bold; font-size: 11px;")

    def _on_install_permanently_clicked(self):
        self.install_btn.setEnabled(False)
        self.uninstall_btn.setEnabled(False)
        self.install_btn.setText("Installing to ~/.local (please wait)...")
        self.install_status_badge.setText("● INSTALLING...")
        self.install_status_badge.setStyleSheet("color: #00c3ff; font-weight: bold; font-size: 11px;")

        self._install_worker = InstallWorker(self.autostart_chk.isChecked(), self)
        self._install_worker.finished_signal.connect(self._on_install_finished)
        self._install_worker.start()

    def _on_install_finished(self, ok: bool, msg: str):
        self.install_btn.setEnabled(True)
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "Installation Complete", msg)
        else:
            QMessageBox.critical(self, "Installation Failed", msg)

    def _on_uninstall_clicked(self):
        ok, msg = sysint.uninstall_from_bazzite()
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "Uninstalled", msg)
        else:
            QMessageBox.warning(self, "Uninstall Warning", msg)

    def _on_autostart_toggled(self, checked: bool):
        ok, msg = sysint.set_autostart(checked)
        if not ok:
            QMessageBox.warning(self, "Autostart Error", msg)

    def _on_tray_close_toggled(self, checked: bool):
        self.engine.config["minimize_to_tray"] = bool(checked)
        self.engine.save_config()

    def _on_bind_default_rog_keys(self):
        ok, msg = sysint.bind_rog_key_kde(sysint.DEFAULT_ROG_SHORTCUTS)
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(
                self, "ROG Key Bound",
                f"{msg}\n\nPress your ASUS ROG button (or Meta+Shift+R) to open or toggle ROG Control Center!",
            )
        else:
            QMessageBox.warning(self, "Shortcut Binding Error", msg)

    def _on_detect_rog_key_clicked(self):
        dlg = KeyCaptureDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.captured_sequence:
            seq = dlg.captured_sequence
            shortcuts = [seq] + [s for s in sysint.DEFAULT_ROG_SHORTCUTS if s != seq]
            ok, msg = sysint.bind_rog_key_kde(shortcuts)
            self._refresh_integration_status()
            if ok:
                QMessageBox.information(
                    self, "ROG Key Detected & Bound",
                    f"Captured physical key: {seq}\n\n{msg}",
                )
            else:
                QMessageBox.warning(self, "Binding Failed", msg)

    def _on_setup_driver_clicked(self):
        script_path = os.path.join(SCRIPT_DIR, "setup-acpi-call.sh")
        mok_path = os.path.join(SCRIPT_DIR, "MOK.der")

        # Try running setup-acpi-call.sh via pkexec if available
        reply = QMessageBox.question(
            self,
            "Activate ACPI Driver",
            "Would you like to run the ACPI driver installer (setup-acpi-call.sh) with administrator privileges now?\n\n"
            "(Choose 'No' if you just want to view the UEFI Secure Boot / MOK enrollment instructions.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes and os.path.exists(script_path):
            res = subprocess.run(["pkexec", "bash", script_path], capture_output=True, text=True)
            self._refresh_integration_status()
            if res.returncode == 0 and self.engine.is_acpi_call_available():
                self.driver_banner.setVisible(False)
                QMessageBox.information(
                    self,
                    "ACPI Active",
                    "The acpi_call driver is loaded and configured to auto-load on every boot!",
                )
                return
            if res.returncode in (126, 127):
                return
            if res.returncode not in (0, 2):
                err_txt = (res.stderr or res.stdout or "").strip()
                QMessageBox.warning(
                    self,
                    "ACPI Setup Failed",
                    f"setup-acpi-call.sh exited with code {res.returncode}.\n\n{err_txt[-600:]}",
                )
                return

        dlg = QDialog(self)
        dlg.setWindowTitle("Activate ACPI Driver (UEFI Secure Boot)")
        dlg.resize(600, 380)
        d_layout = QVBoxLayout(dlg)
        d_layout.setSpacing(10)

        lbl = QLabel(
            "<b style='font-size: 14px; color: #ff3355;'>UEFI Secure Boot / MOK Key Setup:</b><br>"
            "If the Linux kernel blocks <code>acpi_call.ko</code> with "
            "<code style='color: #ffaa00;'>Key was rejected by service</code>, "
            "enroll the bundled MOK key or disable Secure Boot in BIOS:"
        )
        lbl.setWordWrap(True)
        d_layout.addWidget(lbl)

        box1 = QFrame()
        box1.setObjectName("card")
        b1_l = QVBoxLayout(box1)
        b1_t = QLabel("<b>Option 1: Enroll MOK Key (Keep Secure Boot Enabled)</b>")
        b1_t.setStyleSheet("color: #00d26a;")
        b1_c = QLabel(
            f"Run in terminal, set a one-time password (e.g. 1234), and reboot:<br>"
            f"<code>sudo mokutil --import '{mok_path}' && sudo reboot</code><br>"
            f"<i>At the blue MokManager screen: Enroll MOK &rarr; Continue &rarr; Yes &rarr; enter password.</i>"
        )
        b1_c.setWordWrap(True)
        b1_c.setStyleSheet("color: #c0c8db; font-size: 11px;")
        b1_l.addWidget(b1_t)
        b1_l.addWidget(b1_c)
        d_layout.addWidget(box1)

        box2 = QFrame()
        box2.setObjectName("card")
        b2_l = QVBoxLayout(box2)
        b2_t = QLabel("<b>Option 2: Disable Secure Boot in BIOS</b>")
        b2_t.setStyleSheet("color: #00c3ff;")
        b2_c = QLabel(
            "1. Reboot and tap <b>F2</b> to enter ASUS BIOS.<br>"
            "2. Navigate to <b>Security &rarr; Secure Boot Control &rarr; Disabled</b>.<br>"
            "3. Save &amp; Exit (F10)."
        )
        b2_c.setStyleSheet("color: #c0c8db; font-size: 11px;")
        b2_l.addWidget(b2_t)
        b2_l.addWidget(b2_c)
        d_layout.addWidget(box2)

        close_btn = QPushButton("Close")
        close_btn.setObjectName("rog_red_btn")
        close_btn.clicked.connect(dlg.accept)
        d_layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()


def _notify_running_instance(action: str) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(IPC_SERVER_NAME)
    if sock.waitForConnected(250):
        sock.write(action.encode("utf-8"))
        sock.flush()
        sock.waitForBytesWritten(250)
        sock.disconnectFromServer()
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description="ASUS ROG Control Center GUI")
    parser.add_argument("--tray", action="store_true", help="Start minimized in system tray")
    parser.add_argument("--toggle", action="store_true", help="Toggle existing instance or launch")
    parser.add_argument("--show", action="store_true", help="Bring existing instance to front or launch")
    args, qt_args = parser.parse_known_args()

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("ROG Control Center")
    app.setDesktopFileName(sysint.APP_ID)

    # Single-instance check (so pressing the ROG key toggles/focuses instead of spawning duplicates)
    ipc_action = "TOGGLE" if args.toggle else "SHOW"
    if _notify_running_instance(ipc_action):
        sys.exit(0)

    window = RogControlCenterWindow(start_in_tray=args.tray)
    if not args.tray:
        window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
