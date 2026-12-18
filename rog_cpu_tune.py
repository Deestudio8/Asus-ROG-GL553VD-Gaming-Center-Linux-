#!/usr/bin/env python3
"""
ASUS ROG Control Center - Privileged CPU Tuning Helper
Applies Intel P-State & cpufreq governor, Turbo Boost, EPP, and max_perf_pct
cleanly via pkexec with strict input validation.
"""

import glob
import sys
import argparse


def _write_sysfs(path: str, value: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{value}\n")


def apply_cpu_tuning(
    governor: str | None = None,
    turbo: int | None = None,
    max_perf: int | None = None,
    epp: str | None = None,
) -> list[str]:
    applied: list[str] = []

    if governor is not None:
        if governor not in ("performance", "powersave", "schedutil", "ondemand", "conservative"):
            raise ValueError(f"Unsupported governor: {governor}")
        for path in sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")):
            _write_sysfs(path, governor)
        applied.append(f"governor={governor}")

    if epp is not None:
        if epp not in ("default", "performance", "balance_performance", "balance_power", "power"):
            raise ValueError(f"Unsupported EPP: {epp}")
        for path in sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference")):
            _write_sysfs(path, epp)
        applied.append(f"epp={epp}")

    if turbo is not None:
        if turbo not in (0, 1):
            raise ValueError("turbo must be 0 or 1")
        # sysfs no_turbo is inverted (0 = turbo enabled, 1 = turbo disabled)
        _write_sysfs("/sys/devices/system/cpu/intel_pstate/no_turbo", "0" if turbo == 1 else "1")
        applied.append(f"turbo={'ON' if turbo == 1 else 'OFF'}")

    if max_perf is not None:
        pct = max(10, min(100, int(max_perf)))
        _write_sysfs("/sys/devices/system/cpu/intel_pstate/max_perf_pct", str(pct))
        applied.append(f"max_perf_pct={pct}%")

    return applied


def main() -> int:
    parser = argparse.ArgumentParser(description="ROG CPU Tuning Helper")
    parser.add_argument("--governor", type=str, default=None)
    parser.add_argument("--turbo", type=int, default=None, choices=[0, 1])
    parser.add_argument("--max-perf", type=int, default=None)
    parser.add_argument("--epp", type=str, default=None)
    args = parser.parse_args()

    try:
        applied = apply_cpu_tuning(
            governor=args.governor,
            turbo=args.turbo,
            max_perf=args.max_perf,
            epp=args.epp,
        )
        print("OK:" + ", ".join(applied))
        return 0
    except Exception as e:
        print(f"ERROR:{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
