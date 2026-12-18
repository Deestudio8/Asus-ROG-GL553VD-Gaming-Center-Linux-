#!/usr/bin/env python3
"""
ASUS ROG GL553VD Fan Control - Core ACPI Engine
Communicates with the Embedded Controller (EC) via /proc/acpi/call.
Provides real-time hardware telemetry and curve/boost management.
"""

import os
import sys
import json
import time
import glob
import subprocess
from typing import List, Dict, Optional, Tuple

from rog_telemetry import SystemTelemetry

ACPI_CALL_PATH = "/proc/acpi/call"
CONFIG_DIR = os.path.expanduser("~/.config/rog-fan-control")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
LOCAL_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# ASUS ROG GL553VD Embedded Controller Constants
EC_BASE_ADDRESS = 1335          # Base ACPI memory address for fan trip points (1335..1342)
EC_PWM_BASE_ADDRESS = 1352      # Base ACPI memory address for PWM duty cycles (1352..1359)
EC_TRIP_POINTS_COUNT = 8        # 8 tiers: T1..T8 and PWM1..PWM8
EC_SPEED_REGISTER = 236         # 0xEC = 236: Speed level register (0=Auto, 1..8=Manual)
MAX_FAN_RPM = 5100              # GL553VD physical maximum fan RPM (~4900-5100 RPM)

# Factory ASUS GL553VD PWM Duty Cycle Defaults (out of 255)
FACTORY_PWM_TABLE: List[int] = [72, 98, 124, 144, 177, 214, 230, 230]

# Standard Profiles for ASUS ROG GL553VD
PRESET_PROFILES: Dict[str, List[int]] = {
    "silent":      [68, 73, 78, 82, 86, 90, 94, 98],  # Stealth / Low noise
    "balanced":    [60, 65, 67, 70, 73, 77, 81, 85],  # Factory ROG Default
    "performance": [45, 48, 52, 58, 64, 70, 76, 82],  # Gaming / Enhanced cooling
    "turbo":       [35, 35, 35, 35, 35, 35, 35, 35],  # True Fan Overboost / 5100 RPM
}

PRESET_PWM_PROFILES: Dict[str, List[int]] = {
    "silent":      [55, 75, 100, 125, 155, 185, 210, 230],
    "balanced":    [72, 98, 124, 144, 177, 214, 230, 230],
    "performance": [115, 135, 160, 185, 205, 220, 230, 230],
    "turbo":       [230, 230, 230, 230, 230, 230, 230, 230],
}

DEFAULT_CONFIG = {
    "active_profile": "balanced",
    "boost_percent": 0,
    "custom_curve": [55, 60, 65, 70, 75, 80, 85, 90],
    "manual_mode": False,
    "last_applied_temps": PRESET_PROFILES["balanced"]
}


class RogFanEngine:
    """Manages ACPI communication and hardware telemetry for ASUS ROG GL553VD."""

    def __init__(self):
        self.config = self.load_config()
        self._asus_hwmon_path = None
        self._coretemp_hwmon_path = None
        self._acpitz_hwmon_path = None
        self._detect_hwmon_paths()
        self.telemetry = SystemTelemetry()

    def is_acpi_call_available(self) -> bool:
        """Check if /proc/acpi/call exists and is readable/writable."""
        return os.path.exists(ACPI_CALL_PATH) and os.access(ACPI_CALL_PATH, os.W_OK)

    def is_acpi_module_loaded(self) -> bool:
        """Check if acpi_call is present in /proc/modules."""
        try:
            with open("/proc/modules", "r") as f:
                for line in f:
                    if line.startswith("acpi_call "):
                        return True
        except Exception:
            pass
        return False

    def call_acpi(self, command: str) -> Optional[str]:
        """
        Send a method call to /proc/acpi/call and read the response.
        Example: \\_SB.PCI0.LPCB.EC0.WRAM 1335 60
        """
        if not self.is_acpi_call_available():
            return None

        try:
            with open(ACPI_CALL_PATH, "w") as f:
                f.write(command + "\n")

            with open(ACPI_CALL_PATH, "r") as f:
                result = f.read().replace("\x00", "").strip()

            if "Error" in result:
                return None
            return result
        except Exception as e:
            return None

    def read_acpi_temp(self, address: int) -> Optional[int]:
        """Read temperature threshold from an ACPI address."""
        cmd = f"\\_SB.PCI0.LPCB.EC0.RRAM {address}"
        res = self.call_acpi(cmd)
        if not res:
            return None
        try:
            # Result is hex like 0x41 or decimal
            if res.startswith("0x") or res.startswith("0X"):
                return int(res, 16)
            return int(res)
        except ValueError:
            return None

    def write_acpi_temp(self, address: int, temp: int) -> bool:
        """Write temperature threshold to an ACPI address."""
        temp = max(30, min(100, int(temp)))
        cmd = f"\\_SB.PCI0.LPCB.EC0.WRAM {address} {temp}"
        res = self.call_acpi(cmd)
        return res is not None

    def get_current_thresholds(self) -> Optional[List[int]]:
        """Read all 8 ACPI temperature thresholds from EC (1335..1342)."""
        if not self.is_acpi_call_available():
            return None

        temps = []
        for i in range(EC_TRIP_POINTS_COUNT):
            addr = EC_BASE_ADDRESS + i
            val = self.read_acpi_temp(addr)
            if val is None:
                return None
            temps.append(val)
        return temps

    def get_current_pwm_table(self) -> Optional[List[int]]:
        """Read all 8 ACPI PWM duty cycles from EC (1352..1359)."""
        if not self.is_acpi_call_available():
            return None

        pwms = []
        for i in range(EC_TRIP_POINTS_COUNT):
            addr = EC_PWM_BASE_ADDRESS + i
            val = self.read_acpi_temp(addr)
            if val is None:
                return None
            pwms.append(val)
        return pwms

    def apply_thresholds(self, temps: List[int]) -> bool:
        """Apply a list of 8 temperature thresholds to ACPI (1335..1342)."""
        if len(temps) != EC_TRIP_POINTS_COUNT:
            return False

        if not self.is_acpi_call_available():
            return False

        success = True
        for i, t in enumerate(temps):
            addr = EC_BASE_ADDRESS + i
            if not self.write_acpi_temp(addr, t):
                success = False

        if success:
            self.config["last_applied_temps"] = temps
            self.save_config()
        return success

    def apply_pwm_table(self, pwms: List[int]) -> bool:
        """Apply a list of 8 PWM duty cycles to ACPI (1352..1359)."""
        if len(pwms) != EC_TRIP_POINTS_COUNT:
            return False

        if not self.is_acpi_call_available():
            return False

        success = True
        for i, p in enumerate(pwms):
            addr = EC_PWM_BASE_ADDRESS + i
            cmd = f"\\_SB.PCI0.LPCB.EC0.WRAM {addr} {max(0, min(255, int(p)))}"
            if self.call_acpi(cmd) is None:
                success = False
        return success

    def apply_profile(self, profile_name: str) -> bool:
        """Apply a preset profile ('silent', 'balanced', 'performance', 'turbo')."""
        if profile_name in PRESET_PROFILES:
            temps = PRESET_PROFILES[profile_name]
            pwms = PRESET_PWM_PROFILES.get(profile_name, FACTORY_PWM_TABLE)
            ok1 = self.apply_thresholds(temps)
            ok2 = self.apply_pwm_table(pwms)
            if ok1 or ok2:
                self.config["active_profile"] = profile_name
                self.config["boost_percent"] = 100 if profile_name == "turbo" else 0
                self.config["manual_mode"] = False
                self.save_config()
                return True
        elif profile_name == "custom":
            temps = self.config.get("custom_curve", PRESET_PROFILES["balanced"])
            if self.apply_thresholds(temps):
                self.config["active_profile"] = "custom"
                self.config["manual_mode"] = False
                self.save_config()
                return True
        return False

    def set_fan_boost(self, percent: int) -> bool:
        """
        ROG Gaming Center style 'Fan Boost' slider (0% to 100%).
        Modulates BOTH the temperature trip points (1335..1342) AND the
        direct PWM duty cycles (1352..1359) for INSTANT (~1-second) response!

        - 0%: Factory Balanced curve & factory PWM table (silent idle restored)
        - 1-94%: Instantly boosts active tier PWM and steps minimum trip points
        - 95-100%: 100% Overboost (all trip points 35°C, all PWM 230 -> ~5100 RPM)
        """
        percent = max(0, min(100, int(percent)))
        self.config["boost_percent"] = percent
        self.save_config()

        if percent == 0:
            return self.apply_profile("balanced")

        if percent >= 95:
            # Full 100% Overboost: Instant PWM injection + trip point lock
            boosted_temps = [35, 35, 35, 35, 35, 35, 35, 35]
            boosted_pwms = [230, 230, 230, 230, 230, 230, 230, 230]
        else:
            # Instant proportional PWM modulation
            # Factory baseline is 72 (~2000 RPM); Max is 230 (~4900-5100 RPM)
            target_pwm = int(72 + (percent / 100.0) * (230 - 72))
            target_level = max(1, min(7, int(round((percent / 100.0) * 8))))

            boosted_temps = []
            boosted_pwms = []
            for i in range(EC_TRIP_POINTS_COUNT):
                # Trip point adjustment
                if i < target_level:
                    boosted_temps.append(35)
                else:
                    remaining_steps = EC_TRIP_POINTS_COUNT - target_level
                    idx = i - target_level
                    val = int(55 + (idx / float(max(1, remaining_steps))) * (85 - 55))
                    boosted_temps.append(min(85, max(40, val)))

                # PWM injection: Lift lower tiers so active fan duty cycle changes INSTANTLY
                factory_p = FACTORY_PWM_TABLE[i]
                boosted_pwms.append(max(target_pwm, factory_p))

        # Apply trip points and PWM table simultaneously for instant response
        ok_pwm = self.apply_pwm_table(boosted_pwms)
        ok_th = self.apply_thresholds(boosted_temps)
        return ok_pwm or ok_th

    def set_ec_speed(self, speed: int) -> bool:
        """
        Direct EC Speed Register 236 (0xEC):
        0 = Auto (firmware follows thermal curve)
        1..8 = Direct Manual Fan Speed Levels (8 = Max Boost)
        """
        speed = max(0, min(8, int(speed)))
        cmd = f"\\_SB.PCI0.LPCB.EC0.WRAM {EC_SPEED_REGISTER} {speed}"
        res = self.call_acpi(cmd)
        return res is not None

    def fix_stuck_fan(self) -> bool:
        """
        Fixes the notorious ASUS GL553VD '100% Jet Engine Fan' lockup.
        1. Resets EC speed register 236 to 0 (Auto).
        2. Toggles pwm1_enable to 2 (Auto).
        3. Restores factory PWM table to addresses 1352..1359.
        4. Re-applies balanced factory curves to addresses 1335..1342.
        """
        # Step 1: EC speed reset
        self.set_ec_speed(0)

        # Step 2: pwm1_enable reset
        if self._asus_hwmon_path:
            pwm_enable_file = os.path.join(self._asus_hwmon_path, "pwm1_enable")
            if os.path.exists(pwm_enable_file):
                try:
                    with open(pwm_enable_file, "w") as f:
                        f.write("2\n")
                except Exception:
                    pass

        # Step 3: Restore factory PWM table
        self.apply_pwm_table(FACTORY_PWM_TABLE)

        # Step 4: Re-apply balanced curves
        return self.apply_profile("balanced")

    # =========================================================================
    # Hardware Telemetry (Fan RPM, CPU Temp, GPU Temp)
    # =========================================================================

    def _detect_hwmon_paths(self):
        """Locates hwmon sysfs entries dynamically."""
        for path in glob.glob("/sys/class/hwmon/hwmon*"):
            name_file = os.path.join(path, "name")
            if os.path.exists(name_file):
                try:
                    with open(name_file, "r") as f:
                        name = f.read().strip()
                        if name == "asus":
                            self._asus_hwmon_path = path
                        elif name == "coretemp":
                            self._coretemp_hwmon_path = path
                        elif name == "acpitz":
                            self._acpitz_hwmon_path = path
                except Exception:
                    continue

    def get_fan_rpm(self) -> int:
        """Reads current Fan RPM from asus hwmon."""
        if not self._asus_hwmon_path:
            self._detect_hwmon_paths()

        if self._asus_hwmon_path:
            fan_file = os.path.join(self._asus_hwmon_path, "fan1_input")
            if os.path.exists(fan_file):
                try:
                    with open(fan_file, "r") as f:
                        return int(f.read().strip())
                except Exception:
                    pass
        return 0

    def get_cpu_temp(self) -> int:
        """Reads CPU Package or Core 0 temperature in degrees Celsius."""
        if not self._coretemp_hwmon_path:
            self._detect_hwmon_paths()

        if self._coretemp_hwmon_path:
            # Try package temp first (temp1_input)
            temp_file = os.path.join(self._coretemp_hwmon_path, "temp1_input")
            if os.path.exists(temp_file):
                try:
                    with open(temp_file, "r") as f:
                        return int(f.read().strip()) // 1000
                except Exception:
                    pass

        # Fallback to acpitz
        if self._acpitz_hwmon_path:
            temp_file = os.path.join(self._acpitz_hwmon_path, "temp1_input")
            if os.path.exists(temp_file):
                try:
                    with open(temp_file, "r") as f:
                        return int(f.read().strip()) // 1000
                except Exception:
                    pass
        return 0

    def get_gpu_temp_and_util(self) -> Tuple[int, int]:
        """Reads NVIDIA GPU temperature and utilization via nvidia-smi."""
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=temperature.gpu,utilization.gpu", "--format=csv,noheader,nounits"],
                timeout=0.6,
                stderr=subprocess.DEVNULL
            ).decode().strip()
            # Output format: "43, 0"
            parts = [p.strip() for p in out.split(",")]
            temp = int(parts[0]) if len(parts) > 0 else 0
            util = int(parts[1]) if len(parts) > 1 else 0
            return temp, util
        except Exception:
            return 0, 0

    def get_hardware_status(self) -> Dict:
        """Returns comprehensive real-time status dictionary."""
        fan_rpm = self.get_fan_rpm()
        fan_pct = min(100, int((fan_rpm / MAX_FAN_RPM) * 100)) if MAX_FAN_RPM else 0
        cpu_temp = self.get_cpu_temp()
        gpu_temp, gpu_util = self.get_gpu_temp_and_util()

        return {
            "fan_rpm": fan_rpm,
            "fan_max_rpm": MAX_FAN_RPM,
            "fan_percent": fan_pct,
            "cpu_temp": cpu_temp,
            "gpu_temp": gpu_temp,
            "gpu_util": gpu_util,
            "acpi_available": self.is_acpi_call_available(),
            "acpi_loaded": self.is_acpi_module_loaded(),
            "active_profile": self.config.get("active_profile", "balanced"),
            "boost_percent": self.config.get("boost_percent", 0),
            "current_thresholds": self.get_current_thresholds() or self.config.get("last_applied_temps", PRESET_PROFILES["balanced"]),
            "current_pwms": self.get_current_pwm_table() or FACTORY_PWM_TABLE
        }

    def get_full_control_center_status(self) -> Dict:
        """Returns combined fan/ACPI status and full system telemetry snapshot."""
        snap = self.telemetry.get_full_snapshot()
        fan_rpm = self.get_fan_rpm()
        fan_pct = min(100, int((fan_rpm / MAX_FAN_RPM) * 100)) if MAX_FAN_RPM else 0
        cpu_temp = snap["temperatures"]["cpu_package_c"] or self.get_cpu_temp()
        gpu_temp = snap["gpu"]["dgpu"]["temp_c"]
        gpu_util = snap["gpu"]["dgpu"]["util_pct"]

        snap["fan"] = {
            "fan_rpm": fan_rpm,
            "fan_max_rpm": MAX_FAN_RPM,
            "fan_percent": fan_pct,
            "cpu_temp": cpu_temp,
            "gpu_temp": gpu_temp,
            "gpu_util": gpu_util,
            "acpi_available": self.is_acpi_call_available(),
            "acpi_loaded": self.is_acpi_module_loaded(),
            "active_profile": self.config.get("active_profile", "balanced"),
            "boost_percent": self.config.get("boost_percent", 0),
            "current_thresholds": self.get_current_thresholds() or self.config.get("last_applied_temps", PRESET_PROFILES["balanced"]),
            "current_pwms": self.get_current_pwm_table() or FACTORY_PWM_TABLE,
        }
        return snap

    # =========================================================================
    # Configuration Persistence
    # =========================================================================

    def load_config(self) -> Dict:
        """Loads configuration from user's ~/.config or local workspace config.json (picking newest)."""
        candidates = []
        for path in [CONFIG_FILE, LOCAL_CONFIG_FILE]:
            if os.path.exists(path):
                try:
                    mtime = os.path.getmtime(path)
                    with open(path, "r") as f:
                        cfg = json.load(f)
                    candidates.append((mtime, cfg))
                except Exception:
                    pass

        if candidates:
            # Pick the most recently updated config
            candidates.sort(key=lambda x: x[0], reverse=True)
            res = DEFAULT_CONFIG.copy()
            res.update(candidates[0][1])
            return res

        return DEFAULT_CONFIG.copy()

    def save_config(self):
        """Saves current configuration to ~/.config (or falls back to local workspace config)."""
        # Try ~/.config first
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_FILE, "w") as f:
                json.dump(self.config, f, indent=2)
            return
        except OSError:
            pass

        # Fallback to local workspace config
        try:
            with open(LOCAL_CONFIG_FILE, "w") as f:
                json.dump(self.config, f, indent=2)
        except Exception:
            pass


if __name__ == "__main__":
    engine = RogFanEngine()
    print("=== ASUS ROG GL553VD Fan Control Engine ===")
    print(f"ACPI Available: {engine.is_acpi_call_available()}")
    print(f"ACPI Module Loaded: {engine.is_acpi_module_loaded()}")
    print(f"Hardware Status: {engine.get_hardware_status()}")

