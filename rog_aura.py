#!/usr/bin/env python3
"""
ASUS ROG Aura Core - RGB Keyboard Controller (ITE 8910 / 0B05:1854 HID Protocol)
Communicates directly with the ASUS ROG laptop keyboard via /dev/hidraw* using
17-byte 0x5A / 0x5D USB HID Feature Reports matching the rogauracore protocol:
  - 0x5A initialization handshake ("ASUS Tech.Inc.") & brightness (0..3)
  - 0x5D 0xB3 mode/color packets + mandatory 0x5D 0xB5 (SET) & 0x5D 0xB4 (APPLY)
"""

import os
import glob
import fcntl
from typing import Dict, List, Optional, Tuple


# Linux ioctl HIDIOCSFEATURE(17): _IOC(_IOC_READ|_IOC_WRITE, 'H', 0x06, 17)
HIDIOCSFEATURE_17 = (3 << 30) | (17 << 16) | (ord("H") << 8) | 0x06
REPORT_ID_CMD = 0x5D
REPORT_ID_CTRL = 0x5A
PACKET_LEN = 17

SPEED_MAP = {
    "slow": 0xEC,
    "medium": 0xF6,
    "fast": 0xFF,
}

DIRECTION_MAP = {
    "right": 0x00,
    "left": 0x01,
}

KBD_BACKLIGHT_PATH = "/sys/class/leds/asus::kbd_backlight/brightness"
INIT_PACKET = [
    0x5A, 0x41, 0x53, 0x55, 0x53, 0x20, 0x54, 0x65,
    0x63, 0x68, 0x2E, 0x49, 0x6E, 0x63, 0x2E, 0x00, 0x00,
]


def parse_hex_color(hex_str: str) -> Tuple[int, int, int]:
    s = hex_str.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Invalid hex color: {hex_str}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def rgb_to_hex(rgb: Tuple[int, int, int]) -> str:
    r, g, b = [max(0, min(255, int(v))) for v in rgb]
    return f"#{r:02X}{g:02X}{b:02X}"


class AuraKeyboardController:
    """Controls ASUS ROG Aura RGB keyboard via hidraw 0x5A / 0x5D Feature Reports."""

    def __init__(self):
        self._hidraw_path: Optional[str] = None
        self._device_name: str = ""
        self._hid_id: str = ""
        self._initialized: bool = False
        self.detect_device()

    def detect_device(self) -> Optional[str]:
        """Scans /sys/class/hidraw for an ASUS (0B05) keyboard exposing Report ID 0x5D."""
        self._hidraw_path = None
        self._device_name = ""
        self._hid_id = ""
        self._initialized = False

        for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
            uevent_path = os.path.join(sys_path, "device", "uevent")
            desc_path = os.path.join(sys_path, "device", "report_descriptor")
            if not (os.path.exists(uevent_path) and os.path.exists(desc_path)):
                continue
            try:
                with open(uevent_path, "r", encoding="utf-8", errors="replace") as f:
                    ue = f.read()
                if "00000B05" not in ue.upper():
                    continue
                with open(desc_path, "rb") as f:
                    rd = f.read()
                if b"\x85\x5d" not in rd:
                    continue

                dev_node = os.path.join("/dev", os.path.basename(sys_path))
                if os.path.exists(dev_node):
                    self._hidraw_path = dev_node
                    for line in ue.splitlines():
                        if line.startswith("HID_NAME="):
                            self._device_name = line.split("=", 1)[1].strip()
                        elif line.startswith("HID_ID="):
                            self._hid_id = line.split("=", 1)[1].strip()
                    return self._hidraw_path
            except Exception:
                continue
        return None

    def get_device_info(self) -> Dict:
        if not self._hidraw_path or not os.path.exists(self._hidraw_path):
            self.detect_device()
        available = bool(self._hidraw_path and os.path.exists(self._hidraw_path))
        writable = bool(available and os.access(self._hidraw_path, os.R_OK | os.W_OK))
        return {
            "available": available,
            "writable": writable,
            "hidraw_path": self._hidraw_path or "Not Found",
            "device_name": self._device_name or "ASUS Aura Keyboard",
            "hid_id": self._hid_id or "Unknown",
            "zones": 4,
        }

    def is_available(self) -> bool:
        info = self.get_device_info()
        return info["available"] and info["writable"]

    def _send_reports(self, packets: List[List[int]], auto_init: bool = True) -> Tuple[bool, str]:
        info = self.get_device_info()
        if not info["available"]:
            return False, "ASUS Aura RGB hidraw device (0B05 with Report 0x5D) not found."
        if not info["writable"]:
            return False, f"No write permission on {info['hidraw_path']}."

        try:
            fd = os.open(self._hidraw_path, os.O_RDWR)
            try:
                if auto_init and not self._initialized:
                    fcntl.ioctl(fd, HIDIOCSFEATURE_17, bytearray(INIT_PACKET))
                    self._initialized = True
                for pkt in packets:
                    padded = (list(pkt) + [0] * PACKET_LEN)[:PACKET_LEN]
                    fcntl.ioctl(fd, HIDIOCSFEATURE_17, bytearray(padded))
            finally:
                os.close(fd)
            return True, "Applied Aura RGB configuration."
        except Exception as e:
            return False, f"HID ioctl failed: {e}"

    def initialize_keyboard(self) -> Tuple[bool, str]:
        """Sends the 0x5A 'ASUS Tech.Inc.' initialization handshake to wake the controller."""
        ok, msg = self._send_reports([INIT_PACKET], auto_init=False)
        if ok:
            self._initialized = True
            return True, "Initialized ASUS Aura keyboard controller (0x5A)."
        return False, msg

    @staticmethod
    def _build_commit_packets(save_eeprom: bool = True) -> List[List[int]]:
        # rogauracore GL553VD protocol requires SET (0xB5) followed by APPLY (0xB4)
        _ = save_eeprom
        return [
            [REPORT_ID_CMD, 0xB5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            [REPORT_ID_CMD, 0xB4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        ]

    @staticmethod
    def resolve_speed_byte(speed_val) -> int:
        """Maps 'slow'/'medium'/'fast' or integer 1..10 to hardware byte 0xE1..0xFF."""
        if isinstance(speed_val, int):
            s = max(1, min(10, speed_val))
            return 0xE1 + round((s - 1) * (30.0 / 9.0))
        return SPEED_MAP.get(str(speed_val), SPEED_MAP["medium"])

    def apply_zones_live(self, zones_rgb: List[Tuple[int, int, int]]) -> Tuple[bool, str]:
        """Fast RAM-only 4-zone update (0x5D 0xB3 + 0x5D 0xB4) without EEPROM flash writes."""
        if len(zones_rgb) != 4:
            return False, "Exactly 4 zone RGB colors are required."
        pkts = []
        for idx, (r, g, b) in enumerate(zones_rgb, start=1):
            r = max(0, min(255, int(r)))
            g = max(0, min(255, int(g)))
            b = max(0, min(255, int(b)))
            pkts.append([REPORT_ID_CMD, 0xB3, idx, 0x00, r, g, b, 0xEB, 0x00, 0x00, 0, 0, 0, 0, 0, 0, 0])
        pkts.append([REPORT_ID_CMD, 0xB4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        return self._send_reports(pkts)

    def set_hw_effect(
        self,
        effect_byte: int,
        rgb1: Tuple[int, int, int] = (255, 0, 60),
        speed_byte: int = 0xF6,
        direction: str = "right",
        save_eeprom: bool = True,
    ) -> Tuple[bool, str]:
        """Sends an extended firmware effect ID (e.g. 0x04 Starry Night, 0x05 Rain, 0x0A Flashing, 0x0B Comet)."""
        r1, g1, b1 = [max(0, min(255, int(v))) for v in rgb1]
        sp = max(0xE1, min(0xFF, int(speed_byte)))
        dr = DIRECTION_MAP.get(direction, 0x00)
        pkts = [
            [REPORT_ID_CMD, 0xB3, 0x00, int(effect_byte) & 0xFF, r1, g1, b1, sp, dr, 0x00, 0, 0, 0, 0, 0, 0, 0]
        ] + self._build_commit_packets(save_eeprom)
        return self._send_reports(pkts)

    def set_brightness(self, level: int) -> Tuple[bool, str]:
        """Sets keyboard backlight brightness level (0=Off, 1=Low, 2=Med, 3=High)."""
        level = max(0, min(3, int(level)))
        sysfs_ok = False
        if os.path.exists(KBD_BACKLIGHT_PATH) and os.access(KBD_BACKLIGHT_PATH, os.W_OK):
            try:
                with open(KBD_BACKLIGHT_PATH, "w") as f:
                    f.write(f"{level}\n")
                sysfs_ok = True
            except Exception:
                pass

        # rogauracore MESSAGE_BRIGHTNESS uses Report ID 0x5A: 0x5A 0xBA 0xC5 0xC4 level
        hid_ok, msg = self._send_reports([
            [REPORT_ID_CTRL, 0xBA, 0xC5, 0xC4, level, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
        ])
        if sysfs_ok or hid_ok:
            return True, f"Keyboard brightness set to {level}/3."
        return False, msg

    def set_static(self, rgb: Tuple[int, int, int], save_eeprom: bool = True) -> Tuple[bool, str]:
        r, g, b = [max(0, min(255, int(v))) for v in rgb]
        pkts = [
            [REPORT_ID_CMD, 0xB3, 0x00, 0x00, r, g, b, 0x00, 0x00, 0x00, 0, 0, 0, 0, 0, 0, 0]
        ] + self._build_commit_packets(save_eeprom)
        return self._send_reports(pkts)

    def set_zones(
        self,
        zones_rgb: List[Tuple[int, int, int]],
        save_eeprom: bool = True,
    ) -> Tuple[bool, str]:
        """Sets 4 independent RGB keyboard zones (Zone 1..4)."""
        if len(zones_rgb) != 4:
            return False, "Exactly 4 zone RGB colors are required."
        pkts = []
        for idx, (r, g, b) in enumerate(zones_rgb, start=1):
            r = max(0, min(255, int(r)))
            g = max(0, min(255, int(g)))
            b = max(0, min(255, int(b)))
            pkts.append([REPORT_ID_CMD, 0xB3, idx, 0x00, r, g, b, SPEED_MAP["medium"], 0x00, 0x00, 0, 0, 0, 0, 0, 0, 0])
        pkts.extend(self._build_commit_packets(save_eeprom))
        return self._send_reports(pkts)

    def set_zones_breathing(
        self,
        zones_rgb: List[Tuple[int, int, int]],
        speed: str | int = "medium",
        save_eeprom: bool = True,
    ) -> Tuple[bool, str]:
        """Sets 4 independent RGB keyboard zones in breathing mode (multi_breathing)."""
        if len(zones_rgb) != 4:
            return False, "Exactly 4 zone RGB colors are required."
        sp = self.resolve_speed_byte(speed)
        pkts = []
        for idx, (r, g, b) in enumerate(zones_rgb, start=1):
            r = max(0, min(255, int(r)))
            g = max(0, min(255, int(g)))
            b = max(0, min(255, int(b)))
            pkts.append([REPORT_ID_CMD, 0xB3, idx, 0x01, r, g, b, sp, 0x00, 0x00, 0, 0, 0, 0, 0, 0, 0])
        pkts.extend(self._build_commit_packets(save_eeprom))
        return self._send_reports(pkts)

    def set_breathing(
        self,
        rgb1: Tuple[int, int, int],
        rgb2: Tuple[int, int, int] = (0, 0, 0),
        speed: str | int = "medium",
        save_eeprom: bool = True,
    ) -> Tuple[bool, str]:
        r1, g1, b1 = [max(0, min(255, int(v))) for v in rgb1]
        r2, g2, b2 = [max(0, min(255, int(v))) for v in rgb2]
        sp = self.resolve_speed_byte(speed)
        pkts = [
            [REPORT_ID_CMD, 0xB3, 0x00, 0x01, r1, g1, b1, sp, 0x00, 0x01, r2, g2, b2, 0, 0, 0, 0]
        ] + self._build_commit_packets(save_eeprom)
        return self._send_reports(pkts)

    def set_color_cycle(self, speed: str | int = "medium", save_eeprom: bool = True) -> Tuple[bool, str]:
        sp = self.resolve_speed_byte(speed)
        pkts = [
            [REPORT_ID_CMD, 0xB3, 0x00, 0x02, 0xFF, 0x00, 0x00, sp, 0x00, 0x00, 0, 0, 0, 0, 0, 0, 0]
        ] + self._build_commit_packets(save_eeprom)
        return self._send_reports(pkts)

    def set_rainbow(
        self,
        speed: str | int = "medium",
        direction: str = "right",
        save_eeprom: bool = True,
    ) -> Tuple[bool, str]:
        sp = self.resolve_speed_byte(speed)
        dr = DIRECTION_MAP.get(direction, 0x00)
        pkts = [
            [REPORT_ID_CMD, 0xB3, 0x00, 0x03, 0xFF, 0x00, 0x00, sp, dr, 0x00, 0, 0, 0, 0, 0, 0, 0]
        ] + self._build_commit_packets(save_eeprom)
        return self._send_reports(pkts)

    def apply_config(self, aura_cfg: Dict) -> Tuple[bool, str]:
        """Applies a saved Aura Core config dictionary."""
        mode = aura_cfg.get("mode", "static")
        speed = aura_cfg.get("sw_speed") if "sw_speed" in aura_cfg else aura_cfg.get("speed", "medium")
        direction = aura_cfg.get("direction", "right")
        save_eeprom = bool(aura_cfg.get("save_eeprom", True))

        if mode == "zones":
            hex_zones = aura_cfg.get("zones", ["#FF003C", "#FF5500", "#00D4FF", "#0066FF"])
            zones_rgb = [parse_hex_color(h) for h in hex_zones]
            return self.set_zones(zones_rgb, save_eeprom=save_eeprom)
        elif mode == "zones_breathing":
            hex_zones = aura_cfg.get("zones", ["#FF003C", "#FF5500", "#00D4FF", "#0066FF"])
            zones_rgb = [parse_hex_color(h) for h in hex_zones]
            return self.set_zones_breathing(zones_rgb, speed=speed, save_eeprom=save_eeprom)
        elif mode in ("hw_flashing", "hw_starry", "hw_rain", "hw_comet"):
            fx_map = {"hw_starry": 0x04, "hw_rain": 0x05, "hw_flashing": 0x0A, "hw_comet": 0x0B}
            c1 = parse_hex_color(aura_cfg.get("color1", "#FF003C"))
            sp = self.resolve_speed_byte(speed)
            return self.set_hw_effect(fx_map[mode], rgb1=c1, speed_byte=sp, direction=direction, save_eeprom=save_eeprom)
        elif mode == "breathing":
            c1 = parse_hex_color(aura_cfg.get("color1", "#FF003C"))
            c2 = parse_hex_color(aura_cfg.get("color2", "#000000"))
            return self.set_breathing(c1, c2, speed=speed, save_eeprom=save_eeprom)
        elif mode == "cycle":
            return self.set_color_cycle(speed=speed, save_eeprom=save_eeprom)
        elif mode == "rainbow":
            return self.set_rainbow(speed=speed, direction=direction, save_eeprom=save_eeprom)
        else:
            c1 = parse_hex_color(aura_cfg.get("color1", "#FF003C"))
            return self.set_static(c1, save_eeprom=save_eeprom)


if __name__ == "__main__":
    ctrl = AuraKeyboardController()
    print("Aura Device Info:", ctrl.get_device_info())
