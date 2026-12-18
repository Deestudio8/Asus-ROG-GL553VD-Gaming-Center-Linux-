#!/usr/bin/env python3
"""
ASUS ROG Control Center - Redesigned Gaming Center / Armoury Crate UI Widgets
Obsidian & Crimson ROG theme, vector SVG icons, multi-ring tachometer gauges,
live neon telemetry charts, segmented bars, curve bars, and safety dialogs.
"""

import math
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, QRectF, QPointF, QByteArray, QTimer
from PySide6.QtGui import (
    QColor, QPainter, QPen, QBrush, QFont, QLinearGradient,
    QPainterPath, QKeySequence, QPixmap, QIcon, QConicalGradient
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QDialog, QProgressBar
)


ROG_STYLESHEET = """
QMainWindow {
    background-color: #07090e;
}
QWidget {
    color: #e4e8f2;
    font-family: 'Segoe UI', 'Inter', 'Noto Sans', 'Ubuntu', sans-serif;
    font-size: 13px;
}
QScrollArea {
    border: none;
    background-color: transparent;
}
QScrollBar:vertical {
    background: #0a0d14;
    width: 7px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: #28324c;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #ff003c;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QFrame#sidebar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0b0e17, stop:1 #07090f);
    border-right: 1px solid #1a2133;
}
QFrame#hud_bar {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0d111c, stop:1 #111625);
    border: 1px solid #1c2438;
    border-bottom: 2px solid #7a0924;
    border-radius: 10px;
}
QFrame#card {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #121726, stop:1 #0d111d);
    border: 1px solid #1d253a;
    border-radius: 10px;
}
QFrame#subcard {
    background-color: #0a0e18;
    border: 1px solid #192033;
    border-radius: 8px;
}
QFrame#accent_card {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #240c14, stop:1 #161220);
    border: 1px solid #ff003c;
    border-radius: 10px;
}
QPushButton {
    background-color: #161d2f;
    color: #ffffff;
    border: 1px solid #283350;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #202942;
    border: 1px solid #ff003c;
}
QPushButton:pressed {
    background-color: #ff003c;
    color: #ffffff;
}
QPushButton:disabled {
    background-color: #101421;
    color: #55607a;
    border: 1px solid #192033;
}
QPushButton#rog_red_btn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff003c, stop:1 #d9002f);
    color: #ffffff;
    border: 1px solid #ff4770;
    font-weight: bold;
}
QPushButton#rog_red_btn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff1f52, stop:1 #e60033);
    border: 1px solid #ffffff;
}
QPushButton#nav_btn {
    background-color: transparent;
    color: #8c98b5;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
    padding: 9px 12px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#nav_btn:hover {
    background-color: #131929;
    color: #ffffff;
}
QPushButton#nav_btn[active="true"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2d0e1a, stop:0.65 #16192a, stop:1 #0f131f);
    color: #ffffff;
    border-left: 3px solid #ff003c;
}
QPushButton#profile_btn {
    background-color: #121727;
    border: 1px solid #232d46;
    border-radius: 8px;
    padding: 10px 8px;
    font-size: 12px;
    font-weight: bold;
    text-align: center;
}
QPushButton#profile_btn:hover {
    border: 1px solid #ff003c;
    background-color: #1a2138;
}
QPushButton#profile_btn[active="true"] {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #31101d, stop:1 #1b0d15);
    border: 2px solid #ff003c;
    color: #ff4d73;
}
QSlider::groove:horizontal {
    height: 8px;
    background: #141a2b;
    border-radius: 4px;
    border: 1px solid #232d47;
}
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff003c, stop:1 #ff5277);
    border-radius: 4px;
}
QSlider::handle:horizontal {
    background: #ffffff;
    border: 2px solid #ff003c;
    width: 18px;
    margin-top: -6px;
    margin-bottom: -6px;
    border-radius: 9px;
}
QSlider::handle:horizontal:hover {
    background: #ff003c;
    border: 2px solid #ffffff;
}
QSlider::groove:vertical {
    width: 8px;
    background: #141a2b;
    border-radius: 4px;
    border: 1px solid #232d47;
}
QSlider::sub-page:vertical {
    background: #141a2b;
    border-radius: 4px;
}
QSlider::add-page:vertical {
    background: qlineargradient(x1:0, y1:1, x2:0, y2:0, stop:0 #ff003c, stop:1 #ff6b8b);
    border-radius: 4px;
}
QSlider::handle:vertical {
    background: #ffffff;
    border: 2px solid #ff003c;
    height: 16px;
    margin-left: -5px;
    margin-right: -5px;
    border-radius: 8px;
}
QCheckBox {
    spacing: 8px;
    color: #d4dbe9;
}
QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 4px;
    border: 1px solid #2e3957;
    background: #0e131f;
}
QCheckBox::indicator:checked {
    background: #ff003c;
    border: 1px solid #ff4d73;
}
"""


_SVG_PATHS = {
    "dashboard": '<path d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z"/>',
    "fan": '<path d="M12 11a1 1 0 1 0 0 2 1 1 0 0 0 0-2zm0-9c-2.2 0-4 1.8-4 4 0 1.4.7 2.6 1.8 3.3-.6.5-1.2 1.1-1.6 1.8C6.9 9.7 5.1 9 3.5 9 1.6 9 0 10.6 0 12.5S1.6 16 3.5 16c1.5 0 2.8-.9 3.3-2.2.5.7 1.1 1.3 1.8 1.7C7.6 16.5 7 18 7 19.5 7 21.4 8.6 23 10.5 23s3.5-1.6 3.5-3.5c0-1.4-.8-2.6-1.9-3.2.7-.4 1.3-1 1.7-1.7 1.1 1 2.6 1.4 4.2 1.4 2.2 0 4-1.8 4-4s-1.8-4-4-4c-1.4 0-2.6.7-3.3 1.8-.5-.6-1.1-1.2-1.8-1.6C14.3 7.6 15 6.4 15 5c0-1.7-1.3-3-3-3z"/>',
    "aura": '<path d="M20 5H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zM5 8h2v2H5V8zm0 3h2v2H5v-2zm3-3h2v2H8V8zm0 3h2v2H8v-2zm8 5H8v-2h8v2zm-5-5h2v2h-2v-2zm0-3h2v2h-2V8zm3 3h2v2h-2v-2zm0-3h2v2h-2V8zm3 5h-2v-2h2v2zm0-3h-2V8h2v2z"/>',
    "cpu": '<path d="M9 3v2H7a2 2 0 0 0-2 2v2H3v2h2v2H3v2h2v2a2 2 0 0 0 2 2h2v2h2v-2h2v2h2v-2h2a2 2 0 0 0 2-2v-2h2v-2h-2v-2h2V9h-2V7a2 2 0 0 0-2-2h-2V3h-2v2h-2V3H9zm0 6h6v6H9V9z"/>',
    "memory": '<path d="M2 7a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2v2h-2v-2h-3v2h-2v-2H8v2H6v-2H4a2 2 0 0 1-2-2V7zm4 2v4h2V9H6zm4 0v4h2V9h-2zm4 0v4h2V9h-2zm4 0v4h2V9h-2z"/>',
    "storage": '<path d="M4 4h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zm0 10h16a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-2a2 2 0 0 1 2-2zm2-7v2h2V7H6zm0 9v2h2v-2H6zm10-9h2v2h-2V7zm0 9h2v2h-2v-2z"/>',
    "temps": '<path d="M15 13V5a3 3 0 0 0-6 0v8a5 5 0 1 0 6 0zM12 4a1 1 0 0 1 1 1v3h-2V5a1 1 0 0 1 1-1z"/>',
    "gpu": '<path d="M3 6h16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5v2H3V6zm4 3a3 3 0 1 0 0 6 3 3 0 0 0 0-6zm8 0a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"/>',
    "hwinfo": '<path d="M10 2a8 8 0 1 0 4.9 14.3l5.4 5.4 1.4-1.4-5.4-5.4A8 8 0 0 0 10 2zm0 2a6 6 0 1 1 0 12 6 6 0 0 1 0-12z"/>',
    "sensors": '<path d="M3 17h3v-7H3v7zm5 0h3V4H8v13zm5 0h3v-4h-3v4zm5 0h3V9h-3v8z"/>',
    "bus": '<path d="M4 4h6v4H4V4zm10 0h6v4h-6V4zM9 16h6v4H9v-4zM6 8v4h12V8h2v6H13v2h-2v-2H4V8h2z"/>',
    "battery": '<path d="M16 7H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2zm4 3v4h2v-4h-2zM5 10h8v4H5v-4z"/>',
    "processes": '<path d="M3 5h18v2H3V5zm0 6h18v2H3v-2zm0 6h12v2H3v-2zm15.5-1.5L22 19l-1.5 1.5-3.5-3.5 1.5-1.5z"/>',
    "tuning": '<path d="M13 2L4 14h6l-1 8 9-12h-6l1-8z"/>',
    "system": '<path d="M19.14 12.94a7.9 7.9 0 0 0 .06-.94 7.9 7.9 0 0 0-.06-.94l2.03-1.58a.5.5 0 0 0 .12-.64l-1.92-3.32a.5.5 0 0 0-.6-.22l-2.39.96a7.2 7.2 0 0 0-1.62-.94l-.36-2.54a.5.5 0 0 0-.5-.42h-3.84a.5.5 0 0 0-.5.42l-.36 2.54a7.2 7.2 0 0 0-1.62.94l-2.39-.96a.5.5 0 0 0-.6.22L2.71 8.84a.5.5 0 0 0 .12.64l2.03 1.58a7.9 7.9 0 0 0-.06.94 7.9 7.9 0 0 0 .06.94l-2.03 1.58a.5.5 0 0 0-.12.64l1.92 3.32c.13.22.39.31.6.22l2.39-.96c.5.38 1.04.7 1.62.94l.36 2.54c.05.24.26.42.5.42h3.84c.24 0 .45-.18.5-.42l.36-2.54c.58-.24 1.12-.56 1.62-.94l2.39.96c.22.09.47 0 .6-.22l1.92-3.32a.5.5 0 0 0-.12-.64l-2.03-1.58zM12 15.5A3.5 3.5 0 1 1 12 8.5a3.5 3.5 0 0 1 0 7z"/>',
}


def make_rog_icon(name: str, color: str = "#ff2a55", size: int = 18) -> QIcon:
    """Renders a crisp monochrome vector SVG icon for navigation and badges."""
    body = _SVG_PATHS.get(name, _SVG_PATHS["dashboard"])
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{color}">{body}</svg>'
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    renderer.render(painter)
    painter.end()
    return QIcon(pm)


class CircularGauge(QWidget):
    """Multi-ring ROG tachometer gauge with outer ticks, glow halo, and gradient arc."""

    def __init__(
        self,
        title: str,
        unit: str,
        min_val: float = 0,
        max_val: float = 100,
        accent_color: str = "#ff003c",
        dynamic_mode: str = "auto",
        parent=None,
    ):
        super().__init__(parent)
        self.title = title
        self.unit = unit
        self.min_val = min_val
        self.max_val = max_val
        self.value: float = min_val
        self.display_text: str = f"{int(min_val)}"
        self.subtitle = ""
        self.accent_color = QColor(accent_color)
        self.dynamic_mode = dynamic_mode
        self.setMinimumSize(160, 178)

    def set_value(self, val: float, subtitle: str = "", display_text: Optional[str] = None):
        self.value = max(self.min_val, min(self.max_val, val))
        self.subtitle = subtitle
        if display_text is not None:
            self.display_text = display_text
        elif isinstance(val, float) and not val.is_integer():
            self.display_text = f"{val:.1f}"
        else:
            self.display_text = f"{int(round(val))}"
        self.update()

    def _resolve_arc_color(self) -> QColor:
        mode = self.dynamic_mode
        if mode == "auto":
            if self.unit == "°C":
                mode = "temp"
            elif self.unit == "RPM":
                mode = "rpm"
            elif self.unit == "%":
                mode = "load"

        if mode == "temp":
            if self.value < 65:
                return QColor("#00e676")
            elif self.value < 80:
                return QColor("#ffb300")
            return QColor("#ff003c")
        elif mode == "rpm":
            if self.value > 4300:
                return QColor("#ff003c")
            elif self.value > 3000:
                return QColor("#ff8800")
            return QColor("#00d4ff")
        elif mode == "load":
            ratio = (self.value - self.min_val) / float(max(1.0, self.max_val - self.min_val))
            if ratio >= 0.85:
                return QColor("#ff003c")
            elif ratio >= 0.65:
                return QColor("#ffb300")
            return self.accent_color
        return self.accent_color

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()
        side = min(w, h - 24)

        cx = w / 2.0
        cy = (h - 20) / 2.0
        radius = max(32.0, (side / 2.0) - 14.0)

        start_angle = 225 * 16
        span_total = -270 * 16
        total_range = max(1.0, float(self.max_val - self.min_val))
        ratio = max(0.0, min(1.0, (self.value - self.min_val) / total_range))
        active_span = int(span_total * ratio)

        rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
        arc_color = self._resolve_arc_color()

        # Subtle inner dial circle
        painter.setBrush(QColor("#0a0d16"))
        painter.setPen(QPen(QColor("#182034"), 1))
        painter.drawEllipse(QPointF(cx, cy), radius - 8, radius - 8)

        # Outer tachometer tick marks (25 ticks across 270 deg)
        num_ticks = 24
        for i in range(num_ticks + 1):
            frac = i / float(num_ticks)
            deg = 225.0 - frac * 270.0
            rad = math.radians(deg)
            r_in = radius + 4.5
            r_out = radius + (8.5 if i % 4 == 0 else 6.5)
            p1 = QPointF(cx + r_in * math.cos(rad), cy - r_in * math.sin(rad))
            p2 = QPointF(cx + r_out * math.cos(rad), cy - r_out * math.sin(rad))
            tick_col = QColor(arc_color) if frac <= ratio and ratio > 0.01 else QColor("#25304a")
            painter.setPen(QPen(tick_col, 1.8 if i % 4 == 0 else 1.1))
            painter.drawLine(p1, p2)

        # Background track
        painter.setPen(QPen(QColor("#171d2e"), 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, start_angle, span_total)

        # Soft glow halo + active arc
        if ratio > 0.005:
            glow_col = QColor(arc_color)
            glow_col.setAlpha(45)
            painter.setPen(QPen(glow_col, 14, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, start_angle, active_span)

            painter.setPen(QPen(arc_color, 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(rect, start_angle, active_span)

        # Center readout
        painter.setPen(QColor("#ffffff"))
        painter.setFont(QFont("Segoe UI", 18, QFont.Weight.Bold))
        painter.drawText(QRectF(cx - 56, cy - 22, 112, 28), Qt.AlignmentFlag.AlignCenter, self.display_text)

        painter.setPen(arc_color)
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        painter.drawText(QRectF(cx - 56, cy + 5, 112, 16), Qt.AlignmentFlag.AlignCenter, self.unit)

        if self.subtitle:
            painter.setPen(QColor("#8c97b0"))
            painter.setFont(QFont("Segoe UI", 8))
            painter.drawText(QRectF(cx - 66, cy + 21, 132, 16), Qt.AlignmentFlag.AlignCenter, self.subtitle)

        # Bottom title
        painter.setPen(QColor("#c4cee2"))
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        painter.drawText(QRectF(0, h - 22, w, 20), Qt.AlignmentFlag.AlignCenter, self.title)

        painter.end()


class CurveBarChart(QWidget):
    """Visualizes the 8 EC temperature trip points as interactive vertical bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.temps = [60, 65, 67, 70, 73, 77, 81, 85]
        self.setFixedHeight(96)

    def set_temps(self, temps: List[int]):
        self.temps = list(temps)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()
        bar_count = max(1, len(self.temps))
        margin = 24
        available_w = max(60, w - (margin * 2))
        bar_w = max(14, int(available_w / (bar_count * 1.6)))
        spacing = (available_w - (bar_w * bar_count)) / float(max(1, bar_count - 1))

        max_temp = 100.0
        min_temp = 30.0
        chart_h = h - 42

        painter.setPen(QPen(QColor("#242d46"), 1))
        painter.drawLine(margin, h - 22, w - margin, h - 22)

        for i, t in enumerate(self.temps):
            x = margin + i * (bar_w + spacing)
            ratio = max(0.0, min(1.0, (t - min_temp) / (max_temp - min_temp)))
            bar_actual_h = max(6, int(chart_h * ratio))
            y = (h - 22) - bar_actual_h

            grad = QLinearGradient(x, y + bar_actual_h, x, y)
            grad.setColorAt(0.0, QColor("#181f33"))
            top_col = QColor("#ff003c") if t >= 75 else QColor("#ff9100") if t >= 62 else QColor("#00e676")
            grad.setColorAt(1.0, top_col)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(QRectF(x, y, bar_w, bar_actual_h), 4, 4)

            painter.setPen(QColor("#ffffff"))
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            painter.drawText(QRectF(x - 10, y - 17, bar_w + 20, 15), Qt.AlignmentFlag.AlignCenter, f"{t}°")

            painter.setPen(QColor("#7d89a3"))
            painter.setFont(QFont("Segoe UI", 8))
            painter.drawText(QRectF(x - 10, h - 19, bar_w + 20, 15), Qt.AlignmentFlag.AlignCenter, f"L{i+1}")

        painter.end()


class LiveHistoryChart(QWidget):
    """Smooth multi-series real-time scrolling line + area graph."""

    def __init__(
        self,
        title: str,
        series_defs: List[Tuple[str, str]],
        min_val: float = 0.0,
        max_val: float = 100.0,
        unit: str = "%",
        max_points: int = 60,
        parent=None,
    ):
        super().__init__(parent)
        self.title = title
        self.min_val = min_val
        self.max_val = max_val
        self.unit = unit
        self.max_points = max_points
        self.series_defs = series_defs
        self.data: Dict[str, Deque[float]] = {
            label: deque([min_val] * max_points, maxlen=max_points)
            for label, _ in series_defs
        }
        self.setMinimumHeight(140)

    def push_values(self, values: Dict[str, float]):
        for label, _ in self.series_defs:
            if label in values:
                v = max(self.min_val, min(self.max_val, float(values[label])))
                self.data[label].append(v)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()
        pad_l, pad_r, pad_t, pad_b = 38, 12, 30, 14
        cw = max(40, w - pad_l - pad_r)
        ch = max(40, h - pad_t - pad_b)

        # Plot background panel
        painter.setBrush(QColor("#080b13"))
        painter.setPen(QPen(QColor("#171e30"), 1))
        painter.drawRoundedRect(QRectF(pad_l, pad_t, cw, ch), 6, 6)

        # Header title & legend
        painter.setPen(QColor("#e0e6f5"))
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        painter.drawText(QRectF(10, 4, 240, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.title)

        lx = w - 12
        for label, color_hex in reversed(self.series_defs):
            latest = self.data[label][-1] if self.data[label] else 0
            txt = f"{label}: {latest:.0f}{self.unit}"
            fm = QtGui.QFontMetrics(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            tw = fm.horizontalAdvance(txt) + 22
            lx -= tw
            painter.setBrush(QColor(color_hex))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(lx + 4, 11, 7, 7))
            painter.setPen(QColor("#c2cce0"))
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            painter.drawText(QRectF(lx + 15, 4, tw - 15, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)

        # Horizontal grid lines
        grid_pen = QPen(QColor("#171f33"), 1, Qt.PenStyle.DashLine)
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            gy = pad_t + ch * (1.0 - frac)
            if 0.0 < frac < 1.0:
                painter.setPen(grid_pen)
                painter.drawLine(QPointF(pad_l, gy), QPointF(pad_l + cw, gy))
            val = self.min_val + (self.max_val - self.min_val) * frac
            if frac in (0.0, 0.5, 1.0):
                painter.setPen(QColor("#697592"))
                painter.setFont(QFont("Segoe UI", 8))
                painter.drawText(QRectF(2, gy - 8, pad_l - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{int(val)}")

        # Plot each series as pure crisp lines (explicitly clear brush from legend dots)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        span = max(1.0, self.max_val - self.min_val)
        for label, color_hex in self.series_defs:
            pts = list(self.data[label])
            if len(pts) < 2:
                continue
            color = QColor(color_hex)
            line_path = QPainterPath()

            n = len(pts)
            for idx, v in enumerate(pts):
                px = pad_l + (idx / float(n - 1)) * cw
                py = pad_t + ch * (1.0 - ((v - self.min_val) / span))
                if idx == 0:
                    line_path.moveTo(px, py)
                else:
                    line_path.lineTo(px, py)

            glow = QColor(color)
            glow.setAlpha(55)
            painter.setPen(QPen(glow, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(line_path)

            painter.setPen(QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(line_path)

        painter.end()


class UsageBar(QProgressBar):
    """Crisp ROG-themed horizontal progress bar with dynamic color coding."""

    def __init__(self, color: str = "#00d4ff", height: int = 10, parent=None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setTextVisible(False)
        self.setFixedHeight(height)
        self._base_color = color
        self._apply_color(color)

    def _apply_color(self, hex_color: str):
        self.setStyleSheet(
            f"QProgressBar {{ background-color: #121726; border: 1px solid #202942; border-radius: {self.height()//2}px; }}"
            f"QProgressBar::chunk {{ background-color: {hex_color}; border-radius: {self.height()//2}px; }}"
        )

    def set_percent(self, pct: float, auto_warn: bool = True):
        val = max(0, min(100, int(round(pct))))
        self.setValue(val)
        if auto_warn:
            if val >= 85:
                self._apply_color("#ff003c")
            elif val >= 65:
                self._apply_color("#ffb300")
            else:
                self._apply_color(self._base_color)


class StackedMemoryBar(QWidget):
    """Visualizes Apps / Cache / Free memory segments in one bar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.apps_ratio = 0.25
        self.cache_ratio = 0.45
        self.setFixedHeight(18)

    def set_ratios(self, apps_ratio: float, cache_ratio: float):
        self.apps_ratio = max(0.0, min(1.0, apps_ratio))
        self.cache_ratio = max(0.0, min(1.0 - self.apps_ratio, cache_ratio))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()

        bg_path = QPainterPath()
        bg_path.addRoundedRect(QRectF(0, 0, w, h), 6, 6)
        painter.setClipPath(bg_path)
        painter.fillRect(0, 0, w, h, QColor("#121726"))

        apps_w = int(w * self.apps_ratio)
        cache_w = int(w * self.cache_ratio)
        if apps_w > 0:
            painter.fillRect(0, 0, apps_w, h, QColor("#ff003c"))
        if cache_w > 0:
            painter.fillRect(apps_w, 0, cache_w, h, QColor("#00d4ff"))

        painter.setClipping(False)
        painter.setPen(QPen(QColor("#25304c"), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 6, 6)
        painter.end()


class KeyCaptureDialog(QDialog):
    """Interactive dialog that listens for the physical ROG key press and returns its Qt key string."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.captured_sequence: Optional[str] = None
        self.setWindowTitle("Detect ROG Key")
        self.setFixedSize(460, 210)
        self.setStyleSheet("QDialog { background-color: #0d111c; border: 1px solid #ff003c; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("PRESS YOUR ROG KEY NOW")
        title.setStyleSheet("color: #ff2a55; font-size: 15px; font-weight: bold; letter-spacing: 1px;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        desc = QLabel(
            "Press the physical ASUS ROG button on your laptop keyboard\n"
            "(or any custom hotkey combination you want to bind).\n"
            "Press Esc to cancel."
        )
        desc.setStyleSheet("color: #b5c0d8; font-size: 12px;")
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(desc)

        self.status_lbl = QLabel("Waiting for key press...")
        self.status_lbl.setStyleSheet(
            "background-color: #141a2a; border: 1px solid #283352; border-radius: 6px; "
            "padding: 10px; color: #00d4ff; font-weight: bold;"
        )
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.status_lbl)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        layout.addWidget(cancel_btn, alignment=Qt.AlignmentFlag.AlignRight)

    def keyPressEvent(self, event: QtGui.QKeyEvent):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.reject()
            return
        if key in (
            Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
            Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
        ):
            return

        mods = event.modifiers()
        combo = key
        if mods & Qt.KeyboardModifier.ControlModifier:
            combo |= Qt.KeyboardModifier.ControlModifier.value
        if mods & Qt.KeyboardModifier.AltModifier:
            combo |= Qt.KeyboardModifier.AltModifier.value
        if mods & Qt.KeyboardModifier.ShiftModifier:
            combo |= Qt.KeyboardModifier.ShiftModifier.value
        if mods & Qt.KeyboardModifier.MetaModifier:
            combo |= Qt.KeyboardModifier.MetaModifier.value

        seq = QKeySequence(combo).toString()
        if not seq:
            seq = QKeySequence(key).toString()

        if seq:
            self.captured_sequence = seq
            self.status_lbl.setText(f"Detected Key: {seq}")
            QTimer.singleShot(250, self.accept)
        else:
            self.status_lbl.setText(f"Unknown key code: {hex(key)}")


class OcConfirmDialog(QDialog):
    """15-second auto-revert safety dialog for GPU overclock verification."""

    def __init__(self, core_mhz: int, mem_mhz: int, timeout_s: int = 15, parent=None):
        super().__init__(parent)
        self.remaining = timeout_s
        self.keep_selected = False
        self.setWindowTitle("Confirm GPU Overclock")
        self.setFixedSize(460, 230)
        self.setStyleSheet("QDialog { background-color: #0d111c; border: 1px solid #ff003c; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        hdr = QLabel("TEST OVERCLOCK APPLIED")
        hdr.setStyleSheet("color: #ffaa00; font-size: 15px; font-weight: bold; letter-spacing: 1px;")
        layout.addWidget(hdr)

        info = QLabel(
            f"Applied GPU Core: <b>{core_mhz:+d} MHz</b> &nbsp;|&nbsp; Memory: <b>{mem_mhz:+d} MHz</b><br><br>"
            "If your screen looks normal and stable, click <b>Keep Overclock</b>.<br>"
            "Otherwise, clocks will automatically revert to Stock (0 MHz)."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #d0d7e8; font-size: 12px;")
        layout.addWidget(info)

        self.timer_lbl = QLabel(f"Auto-reverting to Stock in {self.remaining}s...")
        self.timer_lbl.setStyleSheet("color: #00d4ff; font-weight: bold;")
        layout.addWidget(self.timer_lbl)

        self.progress = QProgressBar()
        self.progress.setRange(0, timeout_s)
        self.progress.setValue(timeout_s)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setStyleSheet(
            "QProgressBar { background-color: #141a2b; border-radius: 4px; }"
            "QProgressBar::chunk { background-color: #ffaa00; border-radius: 4px; }"
        )
        layout.addWidget(self.progress)

        btns = QHBoxLayout()
        revert_btn = QPushButton("Revert to Stock Now")
        revert_btn.clicked.connect(self._on_revert)
        keep_btn = QPushButton("Keep Overclock")
        keep_btn.setObjectName("rog_red_btn")
        keep_btn.clicked.connect(self._on_keep)
        btns.addWidget(revert_btn)
        btns.addStretch()
        btns.addWidget(keep_btn)
        layout.addLayout(btns)

        self._countdown = QTimer(self)
        self._countdown.timeout.connect(self._tick)
        self._countdown.start(1000)

    def _tick(self):
        self.remaining -= 1
        self.progress.setValue(max(0, self.remaining))
        if self.remaining <= 0:
            self._countdown.stop()
            self.keep_selected = False
            self.reject()
        else:
            self.timer_lbl.setText(f"Auto-reverting to Stock in {self.remaining}s...")

    def _on_keep(self):
        self._countdown.stop()
        self.keep_selected = True
        self.accept()

    def _on_revert(self):
        self._countdown.stop()
        self.keep_selected = False
        self.reject()


class AuraKeyboardPreview(QWidget):
    """Animated 4-zone ROG Aura RGB keyboard visualizer with clickable zones."""

    zone_clicked = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = "static"
        self.speed = "medium"
        self.direction = "right"
        self.brightness = 3
        self.color1 = QColor("#FF003C")
        self.color2 = QColor("#00D4FF")
        self.zone_colors = [
            QColor("#FF003C"),
            QColor("#FF5500"),
            QColor("#00D4FF"),
            QColor("#0066FF"),
        ]
        self._phase = 0.0
        self._live_zones: Optional[List[QColor]] = None
        self._zone_rects: List[QRectF] = []
        self.setMinimumHeight(175)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._advance_anim)
        self._anim_timer.start(50)

    def set_state(
        self,
        mode: str,
        color1: str,
        color2: str,
        zones: List[str],
        speed: str,
        direction: str,
        brightness: int,
    ):
        self.mode = mode
        self.color1 = QColor(color1)
        self.color2 = QColor(color2)
        self.zone_colors = [QColor(z) for z in zones[:4]]
        while len(self.zone_colors) < 4:
            self.zone_colors.append(QColor("#FF003C"))
        self.speed = speed
        self.direction = direction
        self.brightness = max(0, min(3, int(brightness)))
        if not mode.startswith("sw_"):
            self._live_zones = None
        self.update()

    def set_live_zones(self, zones_rgb: List[Tuple[int, int, int]]):
        self._live_zones = [QColor(r, g, b) for r, g, b in zones_rgb[:4]]
        self.update()

    def _advance_anim(self):
        step = 0.06 if self.speed == "slow" else 0.22 if self.speed == "fast" else 0.12
        self._phase = (self._phase + step) % (2.0 * math.pi * 100.0)
        if self.mode in ("breathing", "zones_breathing", "cycle", "rainbow"):
            self.update()

    def _zone_live_color(self, idx: int) -> QColor:
        if self.brightness == 0:
            return QColor("#181d2b")
        scale = 0.45 + 0.55 * (self.brightness / 3.0)
        if self._live_zones is not None and idx < len(self._live_zones):
            base = self._live_zones[idx]
            return QColor(int(base.red() * scale), int(base.green() * scale), int(base.blue() * scale))

        if self.mode == "static":
            base = self.color1
        elif self.mode == "zones":
            base = self.zone_colors[idx]
        elif self.mode == "zones_breathing":
            t = 0.5 + 0.5 * math.sin(self._phase)
            zc = self.zone_colors[idx]
            base = QColor(int(zc.red() * t), int(zc.green() * t), int(zc.blue() * t))
        elif self.mode == "breathing":
            t = 0.5 + 0.5 * math.sin(self._phase)
            r = int(self.color1.red() * t + self.color2.red() * (1.0 - t))
            g = int(self.color1.green() * t + self.color2.green() * (1.0 - t))
            b = int(self.color1.blue() * t + self.color2.blue() * (1.0 - t))
            base = QColor(r, g, b)
        elif self.mode == "cycle":
            hue = int((self._phase * 28.0) % 360)
            base = QColor.fromHsv(hue, 245, 255)
        else:  # rainbow wave
            dir_sign = -1.0 if self.direction == "right" else 1.0
            hue = int(((self._phase * 35.0 * dir_sign) + idx * 75.0) % 360)
            base = QColor.fromHsv(hue, 245, 255)

        return QColor(
            int(base.red() * scale),
            int(base.green() * scale),
            int(base.blue() * scale),
        )

    def mousePressEvent(self, event: QtGui.QMouseEvent):
        pos = event.position()
        for idx, rect in enumerate(self._zone_rects):
            if rect.contains(pos):
                self.zone_clicked.emit(idx)
                return

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()

        # Chassis frame
        deck = QRectF(8, 8, w - 16, h - 16)
        painter.setBrush(QColor("#0a0d16"))
        painter.setPen(QPen(QColor("#202942"), 1.5))
        painter.drawRoundedRect(deck, 10, 10)

        pad_x = 22
        pad_y = 22
        avail_w = w - pad_x * 2
        avail_h = h - pad_y * 2 - 18
        gap = 8
        zone_w = (avail_w - gap * 3) / 4.0

        self._zone_rects.clear()
        zone_labels = ["ZONE 1 • WASD", "ZONE 2 • CENTER", "ZONE 3 • RIGHT", "ZONE 4 • NUMPAD"]
        rows = 5
        cols_per_zone = 4

        for z in range(4):
            zx = pad_x + z * (zone_w + gap)
            z_rect = QRectF(zx, pad_y, zone_w, avail_h)
            self._zone_rects.append(z_rect)
            col = self._zone_live_color(z)

            # Soft backlight underglow
            glow = QColor(col)
            glow.setAlpha(75 if self.brightness > 0 else 20)
            painter.setBrush(glow)
            painter.setPen(QPen(col if self.brightness > 0 else QColor("#252e45"), 1.2))
            painter.drawRoundedRect(z_rect, 7, 7)

            # Draw keycaps inside each zone
            kw = (zone_w - 14 - (cols_per_zone - 1) * 4) / float(cols_per_zone)
            kh = (avail_h - 14 - (rows - 1) * 4) / float(rows)
            for r in range(rows):
                for c in range(cols_per_zone):
                    kx = zx + 7 + c * (kw + 4)
                    ky = pad_y + 7 + r * (kh + 4)
                    # Spacebar / wider keys on bottom row
                    w_box = kw
                    if r == rows - 1 and z in (1, 2) and c in (0, 2):
                        continue
                    if r == rows - 1 and z in (1, 2) and c in (1, 3):
                        kx -= kw + 4
                        w_box = kw * 2 + 4
                    k_rect = QRectF(kx, ky, w_box, kh)
                    painter.setBrush(QColor("#111623"))
                    key_edge = QColor(col)
                    key_edge.setAlpha(210 if self.brightness > 0 else 70)
                    painter.setPen(QPen(key_edge, 1.1))
                    painter.drawRoundedRect(k_rect, 3, 3)

            painter.setPen(QColor("#9ba8c4"))
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            painter.drawText(
                QRectF(zx, pad_y + avail_h + 3, zone_w, 16),
                Qt.AlignmentFlag.AlignCenter,
                zone_labels[z],
            )

        painter.end()
