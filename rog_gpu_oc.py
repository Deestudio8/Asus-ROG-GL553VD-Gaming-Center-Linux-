#!/usr/bin/env python3
"""
ASUS ROG Control Center - Safe NVIDIA NVML Overclock Helper
Uses NVIDIA's official NVML library (libnvidia-ml.so.1) with strict mobile GPU
clamps and a built-in auto-revert safety timeout so unstable clocks never persist.
"""

import os
import sys
import time
import json
import ctypes
import argparse
from typing import Dict, Tuple

# Strict safety clamps for mobile NVIDIA GPUs (in MHz)
CORE_OFFSET_MIN = -150
CORE_OFFSET_MAX = 200
MEM_OFFSET_MIN = -400
MEM_OFFSET_MAX = 800


def _load_nvml():
    for candidate in ("libnvidia-ml.so.1", "/usr/lib64/libnvidia-ml.so.1"):
        try:
            lib = ctypes.CDLL(candidate)
            return lib
        except OSError:
            continue
    raise RuntimeError("libnvidia-ml.so.1 not found")


def _with_nvml(fn):
    nvml = _load_nvml()
    rc = nvml.nvmlInit_v2()
    if rc != 0:
        raise RuntimeError(f"nvmlInit_v2 failed (code {rc})")
    try:
        dev = ctypes.c_void_p()
        rc = nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
        if rc != 0:
            raise RuntimeError(f"nvmlDeviceGetHandleByIndex_v2 failed (code {rc})")
        return fn(nvml, dev)
    finally:
        nvml.nvmlShutdown()


def get_nvml_offsets() -> Dict:
    """Reads current NVML core/memory clock offsets and hardware limits."""
    def _read(nvml, dev):
        core_cur = ctypes.c_int(0)
        mem_cur = ctypes.c_int(0)
        core_min, core_max = ctypes.c_int(CORE_OFFSET_MIN), ctypes.c_int(CORE_OFFSET_MAX)
        mem_min, mem_max = ctypes.c_int(MEM_OFFSET_MIN), ctypes.c_int(MEM_OFFSET_MAX)

        rc_c = nvml.nvmlDeviceGetGpcClkVfOffset(dev, ctypes.byref(core_cur))
        rc_m = nvml.nvmlDeviceGetMemClkVfOffset(dev, ctypes.byref(mem_cur))
        nvml.nvmlDeviceGetGpcClkMinMaxVfOffset(dev, ctypes.byref(core_min), ctypes.byref(core_max))
        nvml.nvmlDeviceGetMemClkMinMaxVfOffset(dev, ctypes.byref(mem_min), ctypes.byref(mem_max))

        return {
            "supported": (rc_c == 0 and rc_m == 0),
            "core_offset_mhz": core_cur.value if rc_c == 0 else 0,
            "mem_offset_mhz": mem_cur.value if rc_m == 0 else 0,
            "safe_core_min": max(CORE_OFFSET_MIN, core_min.value),
            "safe_core_max": min(CORE_OFFSET_MAX, core_max.value),
            "safe_mem_min": max(MEM_OFFSET_MIN, mem_min.value),
            "safe_mem_max": min(MEM_OFFSET_MAX, mem_max.value),
        }

    try:
        return _with_nvml(_read)
    except Exception as e:
        return {
            "supported": False,
            "error": str(e),
            "core_offset_mhz": 0,
            "mem_offset_mhz": 0,
            "safe_core_min": CORE_OFFSET_MIN,
            "safe_core_max": CORE_OFFSET_MAX,
            "safe_mem_min": MEM_OFFSET_MIN,
            "safe_mem_max": MEM_OFFSET_MAX,
        }


def set_nvml_offsets(core_mhz: int, mem_mhz: int) -> Tuple[bool, str]:
    """Applies clamped NVML clock offsets (requires root)."""
    core_clamped = max(CORE_OFFSET_MIN, min(CORE_OFFSET_MAX, int(core_mhz)))
    mem_clamped = max(MEM_OFFSET_MIN, min(MEM_OFFSET_MAX, int(mem_mhz)))

    def _apply(nvml, dev):
        nvml.nvmlDeviceSetGpcClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.c_int]
        nvml.nvmlDeviceSetMemClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.c_int]
        rc_c = nvml.nvmlDeviceSetGpcClkVfOffset(dev, ctypes.c_int(core_clamped))
        rc_m = nvml.nvmlDeviceSetMemClkVfOffset(dev, ctypes.c_int(mem_clamped))
        if rc_c != 0 or rc_m != 0:
            return False, f"NVML returned error codes (core={rc_c}, mem={rc_m})"
        return True, f"Applied Core {core_clamped:+d} MHz, Memory {mem_clamped:+d} MHz"

    try:
        return _with_nvml(_apply)
    except Exception as e:
        return False, str(e)


def run_with_auto_revert(core_mhz: int, mem_mhz: int, timeout_s: int, confirm_file: str) -> int:
    """
    Applies offsets, signals APPLIED_OK on stdout, then waits up to timeout_s
    for confirm_file to contain 'KEEP'. Reverts to (0, 0) on timeout or 'REVERT'.
    """
    ok, msg = set_nvml_offsets(core_mhz, mem_mhz)
    if not ok:
        print(f"ERROR:{msg}", flush=True)
        return 1

    print(f"APPLIED_OK:{msg}", flush=True)

    # If resetting to stock, no confirmation wait needed
    if core_mhz == 0 and mem_mhz == 0:
        return 0

    deadline = time.monotonic() + max(5, min(60, int(timeout_s)))
    decision = "TIMEOUT"
    while time.monotonic() < deadline:
        if confirm_file and os.path.exists(confirm_file):
            try:
                with open(confirm_file, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read(32).strip().upper()
                if content == "KEEP":
                    decision = "KEEP"
                    break
                elif content == "REVERT":
                    decision = "REVERT"
                    break
            except Exception:
                pass
        time.sleep(0.15)

    if decision == "KEEP":
        print("KEPT", flush=True)
        return 0

    # Auto-revert to stock (0, 0)
    set_nvml_offsets(0, 0)
    print(f"REVERTED:{decision}", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Safe NVIDIA NVML Overclock Helper")
    parser.add_argument("--get", action="store_true", help="Read current NVML offsets as JSON")
    parser.add_argument("--reset", action="store_true", help="Reset GPU & Memory offsets to 0 MHz")
    parser.add_argument("--test", action="store_true", help="Apply offsets with auto-revert safety timer")
    parser.add_argument("--core", type=int, default=0, help="GPU core offset in MHz")
    parser.add_argument("--mem", type=int, default=0, help="Memory effective offset in MHz")
    parser.add_argument("--timeout", type=int, default=15, help="Auto-revert timeout in seconds")
    parser.add_argument("--confirm-file", type=str, default="", help="Path to confirmation file")
    args = parser.parse_args()

    if args.get:
        print(json.dumps(get_nvml_offsets(), indent=2))
        return 0

    if args.reset:
        ok, msg = set_nvml_offsets(0, 0)
        print(msg)
        return 0 if ok else 1

    if args.test:
        return run_with_auto_revert(args.core, args.mem, args.timeout, args.confirm_file)

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
