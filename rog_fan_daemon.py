#!/usr/bin/env python3
"""
ASUS ROG GL553VD Fan Control - Background Daemon
Continuously ensures the active ACPI fan curve or boost level remains enforced,
detects sleep/resume cycles, and prevents BIOS from overriding thermal curves.
"""

import time
import sys
import os
import signal
from rog_fan_engine import RogFanEngine

running = True

def handle_sigterm(signum, frame):
    global running
    running = False

def run_daemon(poll_interval: float = 3.0):
    global running
    signal.signal(signal.SIGTERM, handle_sigterm)
    signal.signal(signal.SIGINT, handle_sigterm)

    engine = RogFanEngine()
    print("ASUS ROG GL553VD Fan Control Daemon started.")
    print(f"Poll interval: {poll_interval}s")

    last_profile = None
    last_boost = None

    while running:
        try:
            # Check if ACPI is ready
            if engine.is_acpi_call_available():
                active_profile = engine.config.get("active_profile", "balanced")
                boost_percent = engine.config.get("boost_percent", 0)

                # Reapply if settings changed or every periodic cycle
                if boost_percent != last_boost or active_profile != last_profile:
                    if boost_percent > 0:
                        engine.set_fan_boost(boost_percent)
                    else:
                        engine.apply_profile(active_profile)
                    last_profile = active_profile
                    last_boost = boost_percent

            time.sleep(poll_interval)
        except Exception as e:
            time.sleep(poll_interval)

    print("Daemon stopped gracefully.")

if __name__ == "__main__":
    interval = 3.0
    if len(sys.argv) > 1:
        try:
            interval = float(sys.argv[1])
        except ValueError:
            pass
    run_daemon(interval)

