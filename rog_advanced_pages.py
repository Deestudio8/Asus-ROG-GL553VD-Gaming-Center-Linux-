#!/usr/bin/env python3
"""
ASUS ROG Control Center - Advanced HWiNFO & Gaming Utility Pages
Provides:
  1. HwinfoSensorsPage     - Live Min/Max/Avg/Current sensor table + CSV logging
  2. HardwareExplorerPage  - PCIe, USB, Network TX/RX, Displays, Audio bus tree
  3. BatteryPowerPage      - Battery health/wear, cycles, wattage, and Intel RAPL domains
  4. ProcessMonitorPage    - Top CPU/RAM & NVIDIA GPU VRAM per-process monitor
  5. TuningAlertsPage      - CPU Governor/Turbo tuning, Game Auto-Profiles & Thermal Alerts
  6. MiniOverlayHud        - Floating always-on-top translucent ROG performance strip
"""

import os
import csv
import signal
import subprocess
from datetime import datetime
from typing import Dict, List, Optional

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QGridLayout, QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit,
    QComboBox, QTreeWidget, QTreeWidgetItem, QCheckBox, QSlider,
    QFileDialog, QMessageBox, QAbstractItemView
)

from rog_telemetry import SystemTelemetry
from rog_widgets import LiveHistoryChart, UsageBar


_TABLE_STYLE = """
QTableWidget {
    background-color: #0b0f1a;
    color: #dbe3f4;
    border: 1px solid #1d263d;
    border-radius: 6px;
    gridline-color: #161d30;
    selection-background-color: #2c1322;
    selection-color: #ffffff;
    font-size: 12px;
}
QTableWidget::item {
    padding: 4px 8px;
}
QHeaderView::section {
    background-color: #131929;
    color: #93a1be;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #242f4b;
    font-weight: bold;
    font-size: 11px;
}
"""

_TREE_STYLE = """
QTreeWidget {
    background-color: #0b0f1a;
    color: #dbe3f4;
    border: 1px solid #1d263d;
    border-radius: 6px;
    font-size: 12px;
}
QTreeWidget::item {
    padding: 4px 6px;
}
QTreeWidget::item:selected {
    background-color: #2c1322;
    color: #ffffff;
}
QHeaderView::section {
    background-color: #131929;
    color: #93a1be;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #242f4b;
    font-weight: bold;
    font-size: 11px;
}
"""

_INPUT_STYLE = """
QLineEdit, QComboBox {
    background-color: #0e1320;
    color: #e2e8f5;
    border: 1px solid #27324f;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
}
QComboBox QAbstractItemView {
    background-color: #0e1320;
    color: #e2e8f5;
    selection-background-color: #ff003c;
}
"""


def _make_card(title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    hdr = QLabel(title)
    hdr.setStyleSheet("font-weight: bold; font-size: 13px; color: #ffffff;")
    lay.addWidget(hdr)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setStyleSheet("color: #8f9bb8; font-size: 11px;")
        sub.setWordWrap(True)
        lay.addWidget(sub)
    return card, lay


# ==============================================================================
# 1. HWiNFO Live Sensor Table (Min / Max / Avg / Current + CSV Logger)
# ==============================================================================

class HwinfoSensorsPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._stats: Dict[str, Dict] = {}
        self._ordered_keys: List[str] = []
        self._row_map: Dict[str, int] = {}
        self._csv_file = None
        self._csv_writer = None
        self._csv_path: str = ""
        self._csv_rows: int = 0
        self._last_rows: List[Dict] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Toolbar card
        bar_card = QFrame()
        bar_card.setObjectName("card")
        bar_lay = QHBoxLayout(bar_card)
        bar_lay.setContentsMargins(12, 10, 12, 10)
        bar_lay.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter sensors (e.g. CPU, GPU, Fan, NVMe, Battery)...")
        self.search_edit.setStyleSheet(_INPUT_STYLE)
        self.search_edit.textChanged.connect(self._rebuild_table)

        self.cat_combo = QComboBox()
        self.cat_combo.setStyleSheet(_INPUT_STYLE)
        self.cat_combo.addItem("All Categories")
        self.cat_combo.currentTextChanged.connect(self._rebuild_table)

        self.reset_btn = QPushButton("Reset Min/Max")
        self.reset_btn.clicked.connect(self.reset_stats)

        self.log_btn = QPushButton("Start CSV Log")
        self.log_btn.setObjectName("rog_red_btn")
        self.log_btn.clicked.connect(self._toggle_csv_logging)

        self.export_btn = QPushButton("Export Snapshot")
        self.export_btn.clicked.connect(self._export_snapshot)

        self.log_status_lbl = QLabel("Idle")
        self.log_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

        bar_lay.addWidget(self.search_edit, stretch=2)
        bar_lay.addWidget(self.cat_combo, stretch=1)
        bar_lay.addWidget(self.reset_btn)
        bar_lay.addWidget(self.log_btn)
        bar_lay.addWidget(self.export_btn)
        bar_lay.addWidget(self.log_status_lbl)
        layout.addWidget(bar_card)

        # Sensor table
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Category", "Sensor", "Current", "Min", "Max", "Average", "Unit"])
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (2, 3, 4, 5, 6):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, stretch=1)

    def reset_stats(self):
        self._stats.clear()
        self._rebuild_table()

    def _toggle_csv_logging(self):
        if self._csv_file is not None:
            self._stop_csv_logging()
            return
        default_name = os.path.expanduser(f"~/rog_sensors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Save Live Sensor CSV Log", default_name, "CSV Files (*.csv)")
        if not path:
            return
        try:
            self._csv_file = open(path, "w", newline="", encoding="utf-8")
            self._csv_writer = csv.writer(self._csv_file)
            self._csv_writer.writerow(["Timestamp", "Category", "Sensor", "Current", "Min", "Max", "Average", "Unit"])
            self._csv_path = path
            self._csv_rows = 0
            self.log_btn.setText("Stop CSV Log")
            self.log_status_lbl.setText("● Logging (0 rows)")
            self.log_status_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;")
        except Exception as e:
            self._csv_file = None
            QMessageBox.warning(self, "CSV Log Error", str(e))

    def _stop_csv_logging(self):
        try:
            if self._csv_file:
                self._csv_file.close()
        except Exception:
            pass
        self._csv_file = None
        self._csv_writer = None
        self.log_btn.setText("Start CSV Log")
        self.log_status_lbl.setText(f"Saved {self._csv_rows} rows")
        self.log_status_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px;")

    def _export_snapshot(self):
        if not self._last_rows:
            return
        default_name = os.path.expanduser(f"~/rog_snapshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export Sensor Snapshot", default_name, "CSV Files (*.csv)")
        if not path:
            return
        try:
            ts = datetime.now().isoformat(timespec="seconds")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Timestamp", "Category", "Sensor", "Current", "Min", "Max", "Average", "Unit"])
                for r in self._last_rows:
                    st = self._stats.get(r["key"], {})
                    fmt = r["fmt"]
                    avg = st.get("sum", r["value"]) / max(1, st.get("count", 1))
                    w.writerow([
                        ts, r["category"], r["sensor"],
                        fmt.format(r["value"]),
                        fmt.format(st.get("min", r["value"])),
                        fmt.format(st.get("max", r["value"])),
                        fmt.format(avg),
                        r["unit"],
                    ])
            QMessageBox.information(self, "Export Complete", f"Exported {len(self._last_rows)} sensors to:\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "Export Failed", str(e))

    def _matches_filter(self, row: Dict) -> bool:
        cat_sel = self.cat_combo.currentText()
        if cat_sel and cat_sel != "All Categories" and row["category"] != cat_sel:
            return False
        q = self.search_edit.text().strip().lower()
        if q and q not in row["sensor"].lower() and q not in row["category"].lower():
            return False
        return True

    def _rebuild_table(self):
        self.table.setRowCount(0)
        self._row_map.clear()
        for r in self._last_rows:
            if not self._matches_filter(r):
                continue
            self._append_row(r)

    def _append_row(self, r: Dict):
        row_idx = self.table.rowCount()
        self.table.insertRow(row_idx)
        self._row_map[r["key"]] = row_idx

        c_item = QTableWidgetItem(r["category"])
        c_item.setForeground(QColor("#8f9bb8"))
        s_item = QTableWidgetItem(r["sensor"])
        s_item.setForeground(QColor("#e8edf8"))
        u_item = QTableWidgetItem(r["unit"])
        u_item.setForeground(QColor("#7f8ca8"))

        self.table.setItem(row_idx, 0, c_item)
        self.table.setItem(row_idx, 1, s_item)
        for col in (2, 3, 4, 5):
            it = QTableWidgetItem("--")
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row_idx, col, it)
        self.table.setItem(row_idx, 6, u_item)
        self._update_row_cells(row_idx, r)

    def _update_row_cells(self, row_idx: int, r: Dict):
        st = self._stats[r["key"]]
        fmt = r["fmt"]
        avg = st["sum"] / max(1, st["count"])
        vals = [
            fmt.format(r["value"]),
            fmt.format(st["min"]),
            fmt.format(st["max"]),
            fmt.format(avg),
        ]
        colors = ["#ffffff", "#00c3ff", "#ff4d73", "#a0aec0"]
        for i, (txt, col_hex) in enumerate(zip(vals, colors), start=2):
            item = self.table.item(row_idx, i)
            if item is not None:
                item.setText(txt)
                item.setForeground(QColor(col_hex))

    def update_from_snapshot(self, snap: Dict):
        rows = SystemTelemetry.build_hwinfo_sensor_rows(snap)
        self._last_rows = rows

        # Populate categories once new ones appear
        existing_cats = {self.cat_combo.itemText(i) for i in range(self.cat_combo.count())}
        for r in rows:
            if r["category"] not in existing_cats:
                self.cat_combo.addItem(r["category"])
                existing_cats.add(r["category"])

        # Update Min/Max/Avg stats
        for r in rows:
            k = r["key"]
            v = r["value"]
            if k not in self._stats:
                self._stats[k] = {"min": v, "max": v, "sum": v, "count": 1}
            else:
                st = self._stats[k]
                st["min"] = min(st["min"], v)
                st["max"] = max(st["max"], v)
                st["sum"] += v
                st["count"] += 1

        # CSV logging tick
        if self._csv_writer is not None:
            ts = datetime.now().isoformat(timespec="seconds")
            try:
                for r in rows:
                    st = self._stats[r["key"]]
                    fmt = r["fmt"]
                    avg = st["sum"] / max(1, st["count"])
                    self._csv_writer.writerow([
                        ts, r["category"], r["sensor"],
                        fmt.format(r["value"]),
                        fmt.format(st["min"]),
                        fmt.format(st["max"]),
                        fmt.format(avg),
                        r["unit"],
                    ])
                self._csv_file.flush()
                self._csv_rows += len(rows)
                self.log_status_lbl.setText(f"● Logging ({self._csv_rows} rows)")
            except Exception:
                self._stop_csv_logging()

        # Check if visible filtered set matches existing table keys
        visible = [r for r in rows if self._matches_filter(r)]
        if [r["key"] for r in visible] != list(self._row_map.keys()):
            self.table.setRowCount(0)
            self._row_map.clear()
            for r in visible:
                self._append_row(r)
        else:
            for r in visible:
                self._update_row_cells(self._row_map[r["key"]], r)


# ==============================================================================
# 2. System Hardware Bus & Network Explorer
# ==============================================================================

class HardwareExplorerPage(QWidget):
    def __init__(self, telemetry: SystemTelemetry, parent=None):
        super().__init__(parent)
        self.telemetry = telemetry

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Network live throughput card
        net_card, net_lay = _make_card("LIVE NETWORK INTERFACES & WI-FI LINK", "Real-time RX/TX throughput, IPv4, link speed, and Wi-Fi RSSI.")
        self.net_grid = QGridLayout()
        self.net_grid.setSpacing(10)
        net_lay.addLayout(self.net_grid)
        layout.addWidget(net_card)

        # Bus tree toolbar
        tree_card, tree_lay = _make_card("HWiNFO HARDWARE BUS & DEVICE TREE", "Mainboard DMI, PCIe devices, USB peripherals, Displays, and Audio endpoints.")
        tbar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search hardware tree (e.g. NVIDIA, Realtek, USB, Intel, BIOS)...")
        self.search_edit.setStyleSheet(_INPUT_STYLE)
        self.search_edit.textChanged.connect(self._filter_tree)
        self.refresh_btn = QPushButton("Rescan Devices")
        self.refresh_btn.setObjectName("rog_red_btn")
        self.refresh_btn.clicked.connect(lambda: self.refresh_bus_tree(force=True))
        tbar.addWidget(self.search_edit, stretch=1)
        tbar.addWidget(self.refresh_btn)
        tree_lay.addLayout(tbar)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Hardware Component / Node", "Details / Identifier"])
        self.tree.setStyleSheet(_TREE_STYLE)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tree_lay.addWidget(self.tree, stretch=1)
        layout.addWidget(tree_card, stretch=1)

        self._net_cards: Dict[str, Dict] = {}
        self.refresh_bus_tree(force=False)

    def refresh_bus_tree(self, force: bool = False):
        bus = self.telemetry.get_hardware_bus_tree(force_refresh=force)
        self.tree.clear()

        def add_group(title: str) -> QTreeWidgetItem:
            item = QTreeWidgetItem([title, ""])
            item.setForeground(0, QColor("#ff3355"))
            f = item.font(0)
            f.setBold(True)
            item.setFont(0, f)
            self.tree.addTopLevelItem(item)
            item.setExpanded(True)
            return item

        dmi_grp = add_group("Mainboard & Firmware (DMI)")
        for k, v in bus.get("dmi", {}).items():
            QTreeWidgetItem(dmi_grp, [k, v])

        pci_grp = add_group(f"PCI Express Bus ({len(bus.get('pci', []))} devices)")
        for d in bus.get("pci", []):
            QTreeWidgetItem(pci_grp, [f"[{d['slot']}] {d['class']}", d["device"]])

        usb_grp = add_group(f"USB Root Hubs & Peripherals ({len(bus.get('usb', []))} devices)")
        for u in bus.get("usb", []):
            QTreeWidgetItem(usb_grp, [f"Bus {u['bus']} Dev {u['device']} ({u['id']})", u["name"]])

        disp_grp = add_group(f"Displays & Video Outputs ({len(bus.get('displays', []))})")
        for disp in bus.get("displays", []):
            info = f"State: {disp['state']} | Mode: {disp['mode'] or 'N/A'} | Scale: {disp['scale'] or '1'}"
            QTreeWidgetItem(disp_grp, [disp["name"], info])

        aud_grp = add_group(f"Audio Sinks ({len(bus.get('audio', []))})")
        for a in bus.get("audio", []):
            QTreeWidgetItem(aud_grp, [a["name"], f"{a['driver']} | {a['format']} | {a['state']}"])

        self._filter_tree()

    def _filter_tree(self):
        q = self.search_edit.text().strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            any_visible = False
            for j in range(top.childCount()):
                ch = top.child(j)
                match = (not q) or (q in ch.text(0).lower()) or (q in ch.text(1).lower())
                ch.setHidden(not match)
                if match:
                    any_visible = True
            top.setHidden(bool(q) and not any_visible)
            if q and any_visible:
                top.setExpanded(True)

    def update_from_snapshot(self, snap: Dict):
        ifaces = snap.get("network", [])
        for idx, iface in enumerate(ifaces):
            name = iface["name"]
            if name not in self._net_cards:
                box = QFrame()
                box.setStyleSheet("background-color: #0b0f1a; border: 1px solid #1d263d; border-radius: 8px;")
                bl = QVBoxLayout(box)
                bl.setContentsMargins(10, 8, 10, 8)
                bl.setSpacing(4)
                title = QLabel(name)
                title.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 12px;")
                sub = QLabel("")
                sub.setStyleSheet("color: #93a1be; font-size: 11px;")
                rate = QLabel("")
                rate.setStyleSheet("color: #00c3ff; font-weight: bold; font-size: 12px;")
                bl.addWidget(title)
                bl.addWidget(sub)
                bl.addWidget(rate)
                self.net_grid.addWidget(box, idx // 2, idx % 2)
                self._net_cards[name] = {"title": title, "sub": sub, "rate": rate}

            w = self._net_cards[name]
            up = iface["state"] == "up"
            st_col = "#00d26a" if up else "#7f8ca8"
            w["title"].setText(f"{name} ({iface['kind']}) — {iface['state'].upper()}")
            w["title"].setStyleSheet(f"font-weight: bold; color: {st_col}; font-size: 12px;")
            spd = f"{iface['speed_mbps']} Mbps" if iface["speed_mbps"] else "--"
            extra = ""
            if iface.get("wifi_ssid"):
                extra = f" | SSID: {iface['wifi_ssid']} ({iface.get('wifi_signal_dbm', '--')} dBm)"
            w["sub"].setText(f"IP: {iface['ip']} | Link: {spd} | MAC: {iface['mac']}{extra}")
            w["rate"].setText(
                f"▼ RX: {iface['rx_kbps']:.1f} KB/s ({iface['rx_total_mb']} MB)   "
                f"▲ TX: {iface['tx_kbps']:.1f} KB/s ({iface['tx_total_mb']} MB)"
            )


# ==============================================================================
# 3. Battery Health & Power Telemetry
# ==============================================================================

class BatteryPowerPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        top_grid = QGridLayout()
        top_grid.setSpacing(10)

        # Card 1: Battery Health & Wear
        h_card, h_lay = _make_card("BATTERY HEALTH & WEAR ANALYZER")
        self.health_val_lbl = QLabel("Health: --%  |  Wear: --%")
        self.health_val_lbl.setStyleSheet("font-size: 16px; font-weight: bold; color: #00d26a;")
        self.health_bar = UsageBar("#00d26a", height=12)
        self.bat_meta_lbl = QLabel("Model: -- | Cycles: --")
        self.bat_meta_lbl.setStyleSheet("color: #9aa6c0; font-size: 12px;")
        self.bat_cap_lbl = QLabel("Capacity: -- / -- mAh (-- Wh)")
        self.bat_cap_lbl.setStyleSheet("color: #c7d1e6; font-size: 12px;")
        h_lay.addWidget(self.health_val_lbl)
        h_lay.addWidget(self.health_bar)
        h_lay.addWidget(self.bat_meta_lbl)
        h_lay.addWidget(self.bat_cap_lbl)
        top_grid.addWidget(h_card, 0, 0)

        # Card 2: Electrical Telemetry
        e_card, e_lay = _make_card("LIVE POWER & ELECTRICAL TELEMETRY")
        self.ac_lbl = QLabel("AC Power: --  |  Status: --")
        self.ac_lbl.setStyleSheet("font-size: 15px; font-weight: bold; color: #00c3ff;")
        self.chg_bar = UsageBar("#00c3ff", height=12)
        self.elec_lbl = QLabel("Voltage: -- V | Current: -- A | Power: -- W")
        self.elec_lbl.setStyleSheet("color: #c7d1e6; font-size: 12px;")
        self.est_lbl = QLabel("Estimated Remaining: --")
        self.est_lbl.setStyleSheet("color: #9aa6c0; font-size: 12px;")
        e_lay.addWidget(self.ac_lbl)
        e_lay.addWidget(self.chg_bar)
        e_lay.addWidget(self.elec_lbl)
        e_lay.addWidget(self.est_lbl)
        top_grid.addWidget(e_card, 0, 1)

        layout.addLayout(top_grid)

        # Card 3: Intel RAPL Domains
        r_card, r_lay = _make_card("INTEL RAPL POWER DOMAINS", "Hardware energy counters under /sys/class/powercap/intel-rapl")
        self.rapl_lbl = QLabel("Checking RAPL domains...")
        self.rapl_lbl.setStyleSheet("color: #c7d1e6; font-size: 12px;")
        self.rapl_lbl.setWordWrap(True)
        r_lay.addWidget(self.rapl_lbl)
        layout.addWidget(r_card)

        # Card 4: Live Battery Power & Voltage History
        self.power_chart = LiveHistoryChart(
            "BATTERY POWER (W) & VOLTAGE (V)",
            [("Power (W)", "#ffaa00"), ("Voltage (V)", "#00c3ff")],
            min_val=0.0,
            max_val=80.0,
            unit="",
        )
        self.power_chart.setMinimumHeight(180)
        layout.addWidget(self.power_chart, stretch=1)

    def update_from_snapshot(self, snap: Dict):
        bd = snap.get("battery_details", {})
        bat = bd.get("battery", {})
        ac = bd.get("ac_online")

        if bat.get("present"):
            hp = bat.get("health_pct")
            wp = bat.get("wear_pct")
            if hp is not None:
                col = "#00d26a" if hp >= 75 else ("#ffaa00" if hp >= 50 else "#ff3355")
                self.health_val_lbl.setText(f"Health: {hp:.1f}%   |   Wear Level: {wp:.1f}%")
                self.health_val_lbl.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {col};")
                self.health_bar.set_percent(hp, auto_warn=False)
            cyc = bat.get("cycle_count")
            cyc_s = str(cyc) if cyc is not None else "N/A"
            self.bat_meta_lbl.setText(
                f"{bat.get('manufacturer', '')} {bat.get('model', '')} ({bat.get('technology', '')}) • Cycles: {cyc_s}"
            )
            if bat.get("charge_full_mah"):
                self.bat_cap_lbl.setText(
                    f"Now: {bat['charge_now_mah']:.0f} mAh ({bat['energy_now_wh']:.1f} Wh)  |  "
                    f"Full: {bat['charge_full_mah']:.0f} / Design: {bat['charge_design_mah']:.0f} mAh "
                    f"({bat['energy_full_wh']:.1f} / {bat['energy_design_wh']:.1f} Wh)"
                )

            ac_txt = "Connected" if ac is True else ("On Battery" if ac is False else "Unknown")
            self.ac_lbl.setText(f"AC: {ac_txt}  |  Battery: {bat.get('capacity_pct', 0)}% ({bat.get('status', '')})")
            self.chg_bar.set_percent(bat.get("capacity_pct", 0), auto_warn=False)

            v = bat.get("voltage_v")
            vd = bat.get("voltage_design_v")
            a = bat.get("current_a")
            w = bat.get("power_w")
            self.elec_lbl.setText(
                f"Voltage: {v if v is not None else '--'} V (Design {vd if vd is not None else '--'} V)  |  "
                f"Current: {a if a is not None else '--'} A  |  Rate: {w if w is not None else '--'} W"
            )
            est = bat.get("est_hours")
            if est is not None:
                hrs = int(est)
                mins = int((est - hrs) * 60)
                self.est_lbl.setText(f"Estimated Time Remaining: {hrs}h {mins}m")
            else:
                self.est_lbl.setText("Estimated Time Remaining: Idle / AC Maintained")

            self.power_chart.push_values({
                "Power (W)": w or 0.0,
                "Voltage (V)": v or 0.0,
            })

        rapl = bd.get("rapl", {})
        if rapl.get("available"):
            doms = rapl.get("domains", [])
            if rapl.get("readable"):
                parts = [
                    f"{d['name']}: {d['watts'] if d['watts'] is not None else '--'} W ({d['energy_j']} J)"
                    for d in doms
                ]
                self.rapl_lbl.setText("  |  ".join(parts))
            else:
                names = ", ".join(d["name"] for d in doms)
                self.rapl_lbl.setText(
                    f"Detected RAPL domains ({names}), currently restricted to root (mode 0400) by Linux kernel CVE-2020-8694 mitigation."
                )
        else:
            self.rapl_lbl.setText("No Intel RAPL powercap domains detected.")


# ==============================================================================
# 4. Process & GPU Consumer Monitor
# ==============================================================================

class ProcessMonitorPage(QWidget):
    def __init__(self, telemetry: SystemTelemetry, parent=None):
        super().__init__(parent)
        self.telemetry = telemetry
        self._procs: List[Dict] = []
        self._tick = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("card")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter processes by name, PID, or user...")
        self.search_edit.setStyleSheet(_INPUT_STYLE)
        self.search_edit.textChanged.connect(self._render_table)

        self.sort_combo = QComboBox()
        self.sort_combo.setStyleSheet(_INPUT_STYLE)
        self.sort_combo.addItems(["Sort: CPU %", "Sort: RAM MiB", "Sort: GPU VRAM"])
        self.sort_combo.currentIndexChanged.connect(self._render_table)

        self.gpu_only_chk = QCheckBox("NVIDIA GPU Apps Only")
        self.gpu_only_chk.stateChanged.connect(self._render_table)

        self.refresh_btn = QPushButton("Refresh Now")
        self.refresh_btn.clicked.connect(self.refresh_processes)

        self.end_btn = QPushButton("End Process")
        self.end_btn.setObjectName("rog_red_btn")
        self.end_btn.clicked.connect(self._terminate_selected)

        bl.addWidget(self.search_edit, stretch=2)
        bl.addWidget(self.sort_combo)
        bl.addWidget(self.gpu_only_chk)
        bl.addWidget(self.refresh_btn)
        bl.addWidget(self.end_btn)
        layout.addWidget(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["PID", "Process", "User", "State", "CPU %", "RAM (MiB)", "NVIDIA GPU"])
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (0, 2, 3, 4, 5, 6):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, stretch=1)

    def refresh_processes(self):
        self._procs = self.telemetry.get_process_monitor(limit=60)
        self._render_table()

    def tick_if_visible(self):
        if not self.isVisible():
            return
        self._tick += 1
        if self._tick % 2 == 1 or not self._procs:
            self.refresh_processes()

    def _render_table(self):
        q = self.search_edit.text().strip().lower()
        gpu_only = self.gpu_only_chk.isChecked()
        rows = [
            p for p in self._procs
            if (not gpu_only or p["on_gpu"])
            and (not q or q in p["name"].lower() or q in str(p["pid"]) or q in p["user"].lower())
        ]
        s_idx = self.sort_combo.currentIndex()
        if s_idx == 1:
            rows.sort(key=lambda x: x["ram_mb"], reverse=True)
        elif s_idx == 2:
            rows.sort(key=lambda x: (1 if x["on_gpu"] else 0, x["gpu_vram_mb"] or 0, x["ram_mb"]), reverse=True)
        else:
            rows.sort(key=lambda x: (x["cpu_pct"], x["ram_mb"]), reverse=True)

        selected_pid = self._selected_pid()
        self.table.setRowCount(len(rows))
        for i, p in enumerate(rows):
            gpu_txt = f"{p['gpu_vram_mb']} MiB" if p["gpu_vram_mb"] else ("Active" if p["on_gpu"] else "--")
            items = [
                QTableWidgetItem(str(p["pid"])),
                QTableWidgetItem(p["name"]),
                QTableWidgetItem(p["user"]),
                QTableWidgetItem(p["state"]),
                QTableWidgetItem(f"{p['cpu_pct']:.1f}%"),
                QTableWidgetItem(f"{p['ram_mb']:.1f}"),
                QTableWidgetItem(gpu_txt),
            ]
            for c, it in enumerate(items):
                if c in (0, 4, 5, 6):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 6 and p["on_gpu"]:
                    it.setForeground(QColor("#00d26a"))
                elif c == 4 and p["cpu_pct"] >= 25.0:
                    it.setForeground(QColor("#ff3355"))
                self.table.setItem(i, c, it)
            if selected_pid == p["pid"]:
                self.table.selectRow(i)

    def _selected_pid(self) -> Optional[int]:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return int(it.text()) if it and it.text().isdigit() else None

    def _terminate_selected(self):
        pid = self._selected_pid()
        if pid is None:
            return
        if pid <= 1 or pid == os.getpid():
            QMessageBox.warning(self, "Protected Process", "Cannot terminate system PID 1 or ROG Control Center itself.")
            return
        pname = self.table.item(self.table.currentRow(), 1).text()
        ans = QMessageBox.question(
            self,
            "End Process",
            f"Send SIGTERM to '{pname}' (PID {pid})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            try:
                os.kill(pid, signal.SIGTERM)
                QTimer.singleShot(400, self.refresh_processes)
            except Exception as e:
                QMessageBox.warning(self, "Failed", str(e))


# ==============================================================================
# 5. CPU Tuning, Game Auto-Profiles & Thermal Alerts Page
# ==============================================================================

DEFAULT_GAME_RULES = [
    {"name": "Warframe", "patterns": "warframe", "fan_profile": "performance", "aura_mode": "static_red"},
    {"name": "Wuthering Waves", "patterns": "wuthering,client-win64", "fan_profile": "performance", "aura_mode": "static_red"},
    {"name": "Steam / Proton Games", "patterns": "gamescope,wine64-preloader,proton", "fan_profile": "performance", "aura_mode": "keep"},
]


class TuningAlertsPage(QWidget):
    settings_changed = Signal()
    test_alert_requested = Signal()

    def __init__(self, engine, aura, script_dir: str, parent=None):
        super().__init__(parent)
        self.engine = engine
        self.aura = aura
        self.script_dir = script_dir
        self._active_game_rule: Optional[str] = None
        self._pre_game_profile: Optional[str] = None
        self._pre_game_boost: int = 0
        self._last_alert_ts: float = 0.0
        self._scan_tick: int = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)

        # Card 1: CPU Tuning & Throttle Status
        cpu_card, cpu_lay = _make_card(
            "CPU PERFORMANCE TUNING & THROTTLING TELEMETRY",
            "Control Intel P-State Governor, Turbo Boost, Energy Preference, and monitor hardware thermal throttle events.",
        )
        self.throttle_status_lbl = QLabel("Governor: -- | Turbo: -- | Package Throttles: --")
        self.throttle_status_lbl.setStyleSheet("font-weight: bold; color: #00c3ff; font-size: 12px;")
        cpu_lay.addWidget(self.throttle_status_lbl)

        ctl_row = QHBoxLayout()
        ctl_row.setSpacing(10)

        self.gov_combo = QComboBox()
        self.gov_combo.setStyleSheet(_INPUT_STYLE)
        self.gov_combo.addItems(["performance", "powersave"])

        self.epp_combo = QComboBox()
        self.epp_combo.setStyleSheet(_INPUT_STYLE)
        self.epp_combo.addItems(["performance", "balance_performance", "balance_power", "power"])

        self.turbo_chk = QCheckBox("Intel Turbo Boost")
        self.turbo_chk.setChecked(True)

        self.max_perf_lbl = QLabel("Max Perf: 100%")
        self.max_perf_lbl.setStyleSheet("color: #dbe3f4; font-size: 12px;")
        self.max_perf_slider = QSlider(Qt.Orientation.Horizontal)
        self.max_perf_slider.setRange(30, 100)
        self.max_perf_slider.setValue(100)
        self.max_perf_slider.valueChanged.connect(lambda v: self.max_perf_lbl.setText(f"Max Perf: {v}%"))

        apply_cpu_btn = QPushButton("Apply CPU Tuning")
        apply_cpu_btn.setObjectName("rog_red_btn")
        apply_cpu_btn.clicked.connect(self._apply_cpu_tuning)

        ctl_row.addWidget(QLabel("Governor:"))
        ctl_row.addWidget(self.gov_combo)
        ctl_row.addWidget(QLabel("EPP:"))
        ctl_row.addWidget(self.epp_combo)
        ctl_row.addWidget(self.turbo_chk)
        ctl_row.addWidget(self.max_perf_lbl)
        ctl_row.addWidget(self.max_perf_slider, stretch=1)
        ctl_row.addWidget(apply_cpu_btn)
        cpu_lay.addLayout(ctl_row)
        layout.addWidget(cpu_card)

        # Card 2: Game Auto-Profile Switcher
        game_card, game_lay = _make_card(
            "GAME-AWARE AUTO-PROFILE SWITCHER",
            "Automatically boosts fan cooling when a matching game process runs, and restores your previous profile when it exits.",
        )
        g_top = QHBoxLayout()
        self.auto_game_chk = QCheckBox("Enable Automatic Game Profile Watcher (polls every 4s)")
        self.auto_game_chk.setChecked(bool(self.engine.config.get("auto_game_profiles", False)))
        self.auto_game_chk.stateChanged.connect(self._save_settings)
        self.game_active_lbl = QLabel("Watcher: Idle")
        self.game_active_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px; font-weight: bold;")
        g_top.addWidget(self.auto_game_chk)
        g_top.addStretch()
        g_top.addWidget(self.game_active_lbl)
        game_lay.addLayout(g_top)

        self.rules_table = QTableWidget(0, 4)
        self.rules_table.setHorizontalHeaderLabels(["Rule Name", "Process Match (comma-separated)", "Fan Profile", "Aura Action"])
        self.rules_table.setStyleSheet(_TABLE_STYLE)
        self.rules_table.setMaximumHeight(165)
        self.rules_table.verticalHeader().setVisible(False)
        rh = self.rules_table.horizontalHeader()
        rh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        rh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        rh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        rh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        game_lay.addWidget(self.rules_table)

        r_btns = QHBoxLayout()
        add_rule_btn = QPushButton("+ Add Rule")
        add_rule_btn.clicked.connect(self._add_rule_row)
        del_rule_btn = QPushButton("Remove Selected")
        del_rule_btn.clicked.connect(self._remove_selected_rule)
        save_rules_btn = QPushButton("Save Game Rules")
        save_rules_btn.setObjectName("rog_red_btn")
        save_rules_btn.clicked.connect(self._save_rules_from_table)
        r_btns.addWidget(add_rule_btn)
        r_btns.addWidget(del_rule_btn)
        r_btns.addStretch()
        r_btns.addWidget(save_rules_btn)
        game_lay.addLayout(r_btns)
        layout.addWidget(game_card)

        # Card 3: Thermal Warning & Throttling Alerts
        alert_card, alert_lay = _make_card(
            "THERMAL WARNING & THROTTLING ALERTS",
            "Sends desktop tray notifications (with 60s cooldown) when temperatures exceed thresholds or CPU thermal throttling occurs.",
        )
        a_top = QHBoxLayout()
        self.alerts_chk = QCheckBox("Enable Thermal Desktop Alerts")
        self.alerts_chk.setChecked(bool(self.engine.config.get("thermal_alerts_enabled", True)))
        self.alerts_chk.stateChanged.connect(self._save_settings)
        self.throttle_alert_chk = QCheckBox("Alert on Active CPU Throttling")
        self.throttle_alert_chk.setChecked(bool(self.engine.config.get("throttle_alert_enabled", True)))
        self.throttle_alert_chk.stateChanged.connect(self._save_settings)
        test_btn = QPushButton("Send Test Notification")
        test_btn.clicked.connect(self.test_alert_requested.emit)
        a_top.addWidget(self.alerts_chk)
        a_top.addWidget(self.throttle_alert_chk)
        a_top.addStretch()
        a_top.addWidget(test_btn)
        alert_lay.addLayout(a_top)

        sl_row = QHBoxLayout()
        cpu_thr = int(self.engine.config.get("cpu_alert_temp_c", 90))
        gpu_thr = int(self.engine.config.get("gpu_alert_temp_c", 82))

        self.cpu_thr_lbl = QLabel(f"CPU Alert: {cpu_thr}°C")
        self.cpu_thr_slider = QSlider(Qt.Orientation.Horizontal)
        self.cpu_thr_slider.setRange(70, 98)
        self.cpu_thr_slider.setValue(cpu_thr)
        self.cpu_thr_slider.valueChanged.connect(self._on_thr_slider_changed)

        self.gpu_thr_lbl = QLabel(f"GPU Alert: {gpu_thr}°C")
        self.gpu_thr_slider = QSlider(Qt.Orientation.Horizontal)
        self.gpu_thr_slider.setRange(65, 95)
        self.gpu_thr_slider.setValue(gpu_thr)
        self.gpu_thr_slider.valueChanged.connect(self._on_thr_slider_changed)

        sl_row.addWidget(self.cpu_thr_lbl)
        sl_row.addWidget(self.cpu_thr_slider, stretch=1)
        sl_row.addWidget(self.gpu_thr_lbl)
        sl_row.addWidget(self.gpu_thr_slider, stretch=1)
        alert_lay.addLayout(sl_row)
        layout.addWidget(alert_card)

        layout.addStretch()
        self._load_rules_into_table()
        self._cpu_synced_once = False

    def _on_thr_slider_changed(self):
        self.cpu_thr_lbl.setText(f"CPU Alert: {self.cpu_thr_slider.value()}°C")
        self.gpu_thr_lbl.setText(f"GPU Alert: {self.gpu_thr_slider.value()}°C")
        self._save_settings()

    def _save_settings(self):
        self.engine.config["auto_game_profiles"] = self.auto_game_chk.isChecked()
        self.engine.config["thermal_alerts_enabled"] = self.alerts_chk.isChecked()
        self.engine.config["throttle_alert_enabled"] = self.throttle_alert_chk.isChecked()
        self.engine.config["cpu_alert_temp_c"] = self.cpu_thr_slider.value()
        self.engine.config["gpu_alert_temp_c"] = self.gpu_thr_slider.value()
        self.engine.save_config()
        self.settings_changed.emit()

    def _get_rules(self) -> List[Dict]:
        rules = self.engine.config.get("game_rules")
        if isinstance(rules, list) and rules:
            return rules
        return list(DEFAULT_GAME_RULES)

    def _load_rules_into_table(self):
        rules = self._get_rules()
        self.rules_table.setRowCount(0)
        for r in rules:
            self._insert_rule_row(r["name"], r["patterns"], r.get("fan_profile", "performance"), r.get("aura_mode", "keep"))

    def _insert_rule_row(self, name: str, patterns: str, fan_prof: str, aura_mode: str):
        row = self.rules_table.rowCount()
        self.rules_table.insertRow(row)
        self.rules_table.setItem(row, 0, QTableWidgetItem(name))
        self.rules_table.setItem(row, 1, QTableWidgetItem(patterns))

        prof_cb = QComboBox()
        prof_cb.setStyleSheet(_INPUT_STYLE)
        prof_cb.addItems(["performance", "turbo", "balanced", "silent"])
        prof_cb.setCurrentText(fan_prof)
        self.rules_table.setCellWidget(row, 2, prof_cb)

        aura_cb = QComboBox()
        aura_cb.setStyleSheet(_INPUT_STYLE)
        aura_cb.addItems(["keep", "static_red", "rainbow", "breathing"])
        aura_cb.setCurrentText(aura_mode)
        self.rules_table.setCellWidget(row, 3, aura_cb)

    def _add_rule_row(self):
        self._insert_rule_row("Custom Game", "game_executable", "performance", "keep")

    def _remove_selected_rule(self):
        row = self.rules_table.currentRow()
        if row >= 0:
            self.rules_table.removeRow(row)

    def _save_rules_from_table(self):
        rules: List[Dict] = []
        for row in range(self.rules_table.rowCount()):
            name_it = self.rules_table.item(row, 0)
            pat_it = self.rules_table.item(row, 1)
            prof_cb = self.rules_table.cellWidget(row, 2)
            aura_cb = self.rules_table.cellWidget(row, 3)
            name = name_it.text().strip() if name_it else "Game"
            pats = pat_it.text().strip() if pat_it else ""
            if pats:
                rules.append({
                    "name": name or "Game",
                    "patterns": pats,
                    "fan_profile": prof_cb.currentText() if prof_cb else "performance",
                    "aura_mode": aura_cb.currentText() if aura_cb else "keep",
                })
        self.engine.config["game_rules"] = rules
        self.engine.save_config()
        QMessageBox.information(self, "Game Rules Saved", f"Saved {len(rules)} auto-profile rule(s).")

    def _apply_cpu_tuning(self):
        helper = os.path.join(self.script_dir, "rog_cpu_tune.py")
        cmd = [
            "pkexec", "/usr/bin/python3", helper,
            "--governor", self.gov_combo.currentText(),
            "--epp", self.epp_combo.currentText(),
            "--turbo", "1" if self.turbo_chk.isChecked() else "0",
            "--max-perf", str(self.max_perf_slider.value()),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            QMessageBox.information(self, "CPU Tuning Applied", res.stdout.strip())
        elif res.returncode not in (126, 127):
            QMessageBox.warning(self, "CPU Tuning Failed", res.stderr.strip() or res.stdout.strip())

    def _check_running_games(self) -> Optional[Dict]:
        rules = self._get_rules()
        if not rules:
            return None
        proc_names: List[str] = []
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                with open(f"/proc/{entry.name}/comm", "r", encoding="utf-8", errors="ignore") as f:
                    proc_names.append(f.read().strip().lower())
            except Exception:
                continue
        joined = "\n".join(proc_names)
        for rule in rules:
            pats = [p.strip().lower() for p in rule["patterns"].split(",") if p.strip()]
            if any(pat in joined for pat in pats):
                return rule
        return None

    def process_tick(self, snap: Dict) -> Optional[tuple[str, str]]:
        """Updates CPU throttle display, runs game watcher, and returns optional (title, body) thermal alert."""
        tune = snap.get("cpu_tuning", {})
        turbo_s = "ON" if tune.get("turbo_enabled") else ("OFF" if tune.get("turbo_enabled") is False else "N/A")
        thr_now = "▲ THROTTLING NOW" if tune.get("throttling_now") else "● Normal"
        self.throttle_status_lbl.setText(
            f"Governor: {tune.get('governor', '--')}  |  EPP: {tune.get('epp', '--')}  |  "
            f"Turbo: {turbo_s}  |  Max Perf: {tune.get('max_perf_pct', '--')}%  |  "
            f"Pkg Throttles: {tune.get('package_throttle_count', 0)} ({thr_now})"
        )
        self.throttle_status_lbl.setStyleSheet(
            f"font-weight: bold; color: {'#ff3355' if tune.get('throttling_now') else '#00c3ff'}; font-size: 12px;"
        )

        if not self._cpu_synced_once:
            self._cpu_synced_once = True
            if tune.get("available_governors"):
                self.gov_combo.clear()
                self.gov_combo.addItems(tune["available_governors"])
            if tune.get("governor"):
                self.gov_combo.setCurrentText(tune["governor"])
            if tune.get("available_epp"):
                self.epp_combo.clear()
                self.epp_combo.addItems(tune["available_epp"])
            if tune.get("epp"):
                self.epp_combo.setCurrentText(tune["epp"])
            if tune.get("turbo_enabled") is not None:
                self.turbo_chk.setChecked(bool(tune["turbo_enabled"]))
            if tune.get("max_perf_pct"):
                self.max_perf_slider.setValue(int(tune["max_perf_pct"]))

        # Game Auto-Profile Watcher (every 4 ticks)
        self._scan_tick += 1
        if self.auto_game_chk.isChecked() and (self._scan_tick % 4 == 1):
            matched = self._check_running_games()
            if matched and self._active_game_rule != matched["name"]:
                if self._active_game_rule is None:
                    self._pre_game_profile = self.engine.config.get("active_profile", "balanced")
                    self._pre_game_boost = int(self.engine.config.get("boost_percent", 0))
                self._active_game_rule = matched["name"]
                if self.engine.is_acpi_call_available():
                    self.engine.apply_profile(matched.get("fan_profile", "performance"))
                aura_act = matched.get("aura_mode", "keep")
                if aura_act == "static_red" and self.aura.is_available():
                    self.aura.set_static((255, 0, 50))
                elif aura_act == "rainbow" and self.aura.is_available():
                    self.aura.set_rainbow()
                elif aura_act == "breathing" and self.aura.is_available():
                    self.aura.set_breathing((255, 0, 50), (0, 0, 0))
                self.game_active_lbl.setText(f"● Active Rule: {matched['name']} ({matched.get('fan_profile', 'performance').upper()})")
                self.game_active_lbl.setStyleSheet("color: #00d26a; font-size: 11px; font-weight: bold;")
            elif not matched and self._active_game_rule is not None:
                prev_prof = self._pre_game_profile or "balanced"
                prev_boost = self._pre_game_boost
                self._active_game_rule = None
                if self.engine.is_acpi_call_available():
                    if prev_boost > 0:
                        self.engine.set_fan_boost(prev_boost)
                    else:
                        self.engine.apply_profile(prev_prof)
                self.game_active_lbl.setText("Watcher: Idle (reverted profile)")
                self.game_active_lbl.setStyleSheet("color: #8f9bb8; font-size: 11px; font-weight: bold;")
        elif not self.auto_game_chk.isChecked():
            self.game_active_lbl.setText("Watcher: Disabled")
            self.game_active_lbl.setStyleSheet("color: #7f8ca8; font-size: 11px;")

        # Thermal Alerts (60s cooldown)
        if not self.alerts_chk.isChecked():
            return None

        now = QtCore.QDateTime.currentSecsSinceEpoch()
        if now - self._last_alert_ts < 60:
            return None

        fan = snap.get("fan", {})
        cpu_t = int(fan.get("cpu_temp", 0) or 0)
        gpu_t = int(fan.get("gpu_temp", 0) or 0)
        cpu_lim = self.cpu_thr_slider.value()
        gpu_lim = self.gpu_thr_slider.value()

        if self.throttle_alert_chk.isChecked() and tune.get("throttling_now"):
            self._last_alert_ts = now
            return ("CPU Thermal Throttling Detected", f"CPU hit thermal throttling at {cpu_t}°C (Fan: {fan.get('fan_rpm', 0)} RPM).")
        if cpu_t >= cpu_lim:
            self._last_alert_ts = now
            return ("ROG High CPU Temperature Warning", f"CPU reached {cpu_t}°C (threshold {cpu_lim}°C). Fan: {fan.get('fan_rpm', 0)} RPM.")
        if gpu_t >= gpu_lim:
            self._last_alert_ts = now
            return ("ROG High GPU Temperature Warning", f"NVIDIA GPU reached {gpu_t}°C (threshold {gpu_lim}°C). Fan: {fan.get('fan_rpm', 0)} RPM.")
        return None


# ==============================================================================
# 6. Floating Mini ROG Overlay HUD
# ==============================================================================

class MiniOverlayHud(QWidget):
    open_main_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag_pos = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        frame = QFrame()
        frame.setStyleSheet(
            "QFrame { background-color: rgba(11, 14, 22, 225); border: 1.5px solid #ff003c; border-radius: 10px; }"
        )
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 6, 8, 6)
        lay.setSpacing(12)

        tag = QLabel("ROG HUD")
        tag.setStyleSheet("color: #ff2a55; font-weight: bold; font-size: 11px; border: none; background: transparent;")
        self.cpu_lbl = QLabel("CPU --°C --%")
        self.cpu_lbl.setStyleSheet("color: #e2e8f5; font-weight: bold; font-size: 11px; border: none; background: transparent;")
        self.gpu_lbl = QLabel("GPU --°C --%")
        self.gpu_lbl.setStyleSheet("color: #00c3ff; font-weight: bold; font-size: 11px; border: none; background: transparent;")
        self.fan_lbl = QLabel("FAN -- RPM")
        self.fan_lbl.setStyleSheet("color: #00d26a; font-weight: bold; font-size: 11px; border: none; background: transparent;")
        self.ram_lbl = QLabel("RAM --%")
        self.ram_lbl.setStyleSheet("color: #b48cff; font-weight: bold; font-size: 11px; border: none; background: transparent;")

        close_btn = QPushButton("×")
        close_btn.setFixedSize(18, 18)
        close_btn.setStyleSheet(
            "QPushButton { background: #23121c; color: #ff4d73; border: none; border-radius: 9px; font-weight: bold; }"
            "QPushButton:hover { background: #ff003c; color: #ffffff; }"
        )
        close_btn.clicked.connect(self.hide)

        lay.addWidget(tag)
        lay.addWidget(self.cpu_lbl)
        lay.addWidget(self.gpu_lbl)
        lay.addWidget(self.fan_lbl)
        lay.addWidget(self.ram_lbl)
        lay.addWidget(close_btn)
        outer.addWidget(frame)
        self.move(28, 28)

    def update_from_snapshot(self, snap: Dict):
        if not self.isVisible():
            return
        fan = snap.get("fan", {})
        cpu = snap.get("cpu", {})
        dgpu = snap.get("gpu", {}).get("dgpu", {})
        mem = snap.get("memory", {})
        self.cpu_lbl.setText(f"CPU {fan.get('cpu_temp', 0)}°C {cpu.get('total_usage_pct', 0):.0f}%")
        self.gpu_lbl.setText(f"GPU {dgpu.get('temp_c', 0)}°C {dgpu.get('util_pct', 0)}%")
        self.fan_lbl.setText(f"FAN {fan.get('fan_rpm', 0)} RPM")
        self.ram_lbl.setText(f"RAM {mem.get('used_pct', 0):.0f}%")
        self.adjustSize()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None

    def mouseDoubleClickEvent(self, event):
        self.open_main_requested.emit()
