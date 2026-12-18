#!/usr/bin/env python3
"""
ASUS ROG Control Center - Command Line Interface (CLI)
Provides fast terminal commands to control fan RPM, profiles, view full system
telemetry (CPU, Memory, Storage, Temperatures, GPU), and install permanently.
"""

import sys
import time
import argparse
from rog_fan_engine import RogFanEngine, PRESET_PROFILES
import rog_system_integration as sysint
from rog_aura import AuraKeyboardController, parse_hex_color


def print_status(engine: RogFanEngine):
    time.sleep(0.15)
    snap = engine.get_full_control_center_status()
    fan = snap["fan"]
    cpu = snap["cpu"]
    mem = snap["memory"]
    gpu = snap["gpu"]["dgpu"]
    storage = snap["storage"]

    print("============================================================")
    print("           ASUS ROG Control Center - Live Status")
    print("============================================================")
    print(f" Fan Speed:       {fan['fan_rpm']} RPM ({fan['fan_percent']}%)")
    print(f" CPU:             {cpu['total_usage_pct']}% | {fan['cpu_temp']} °C | {cpu['avg_freq_mhz']} MHz ({cpu['governor']})")
    print(f" NVIDIA GPU:      {gpu['temp_c']} °C | Load: {gpu['util_pct']}% | VRAM: {gpu['vram_used_mb']}/{gpu['vram_total_mb']} MiB")
    print(f" Memory:          {mem['used_gb']} / {mem['total_gb']} GB ({mem['used_pct']}%) | {mem['swap_label']}: {mem['swap_used_gb']} GB")
    for v in storage.get("volumes", [])[:3]:
        print(f" Volume [{v['label']}]: {v['used_gb']}/{v['total_gb']} GB ({v['used_pct']}%)")
    print("------------------------------------------------------------")
    acpi_str = "\033[92mACTIVE (/proc/acpi/call ready)\033[0m" if fan['acpi_available'] else "\033[91mNOT LOADED\033[0m"
    print(f" ACPI Driver:     {acpi_str}")
    print(f" Active Profile:  \033[96m{fan['active_profile'].upper()}\033[0m (Boost: {fan['boost_percent']}%)")
    print(f" Thermal Curve:   {fan['current_thresholds']}")
    print("============================================================")
    if not fan['acpi_available']:
        print("\n\033[93m[!] Note: ACPI module is not loaded yet.")
        print("    Run 'sudo ./setup-acpi-call.sh' to activate ACPI control.\033[0m\n")


def print_telemetry(engine: RogFanEngine):
    time.sleep(0.2)
    snap = engine.get_full_control_center_status()
    cpu = snap["cpu"]
    mem = snap["memory"]
    storage = snap["storage"]
    temps = snap["temperatures"]
    dgpu = snap["gpu"]["dgpu"]
    igpu = snap["gpu"]["igpu"]

    print("=== CPU & PER-CORE TELEMETRY ===")
    print(f"{cpu['model']} ({cpu['physical_cores']}C/{cpu['logical_threads']}T) | Total: {cpu['total_usage_pct']}% | Avg: {cpu['avg_freq_mhz']} MHz")
    for c in cpu["cores"]:
        t_str = f"{c['temp_c']}°C" if c["temp_c"] is not None else "--"
        print(f"  Thread {c['id']}: {c['usage_pct']:5.1f}% | {c['freq_mhz']:4d} MHz | {t_str}")

    print("\n=== MEMORY ===")
    print(f"RAM: {mem['used_gb']} / {mem['total_gb']} GB ({mem['used_pct']}%) | Apps: {mem['apps_gb']} GB | Cache: {mem['cached_gb']} GB")
    print(f"{mem['swap_label']}: {mem['swap_used_gb']} / {mem['swap_total_gb']} GB ({mem['swap_pct']}%)")

    print("\n=== STORAGE ===")
    for d in storage["disks"]:
        t_str = f"{d['temp_c']}°C" if d["temp_c"] is not None else "--"
        print(f"  /dev/{d['device']} ({d['model']} - {d['kind']} {d['size_gb']} GB): R {d['read_mb_s']} MB/s | W {d['write_mb_s']} MB/s | {t_str}")
    for v in storage["volumes"]:
        print(f"  {v['mountpoint']} [{v['fstype']}]: {v['used_gb']}/{v['total_gb']} GB ({v['used_pct']}%)")

    print("\n=== GPU ===")
    print(f"dGPU: {dgpu['name']} ({dgpu['specs']['architecture']}) | {dgpu['temp_c']}°C | Load {dgpu['util_pct']}% | VRAM {dgpu['vram_used_mb']}/{dgpu['vram_total_mb']} MiB | GFX {dgpu['clock_gfx_mhz']} MHz | P-State {dgpu['pstate']} | VBIOS {dgpu['specs']['vbios']}")
    if igpu["available"]:
        print(f"iGPU: {igpu['name']} | Active {igpu['act_freq_mhz']} MHz (Range {igpu['min_freq_mhz']}-{igpu['max_freq_mhz']} MHz) | Vulkan {igpu['specs']['vulkan_api']}")

    cpuz = snap.get("cpuz", {})
    if cpuz:
        p = cpuz["processor"]
        mb = cpuz["mainboard"]
        print("\n=== CPU-Z / MAINBOARD SPECS ===")
        print(f"CPUID: Family {p['family']} | Model {p['model_id']} | Stepping {p['stepping']} | Microcode {p['microcode']} | {p['virtualization']}")
        print(f"ISA:   {', '.join(p['isa_badges'])}")
        for c in cpuz.get("caches", []):
            print(f"Cache: {c['name']}: {c['instances']} x {c['size']} ({c['ways']}, {c['line_bytes']}B)")
        print(f"Board: {mb['manufacturer']} {mb['model']} | BIOS {mb['bios_version']} ({mb['bios_date']}) | Chipset: {mb['chipset']}")

    print("\n=== TEMPERATURES ===")
    for s in temps["sensors"]:
        print(f"  [{s['category']}] {s['label']}: {s['temp_c']}°C (Crit: {s['crit_c']}°C)")


def main():
    parser = argparse.ArgumentParser(description="ASUS ROG Control Center CLI")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    subparsers.add_parser("status", help="Show live hardware status and ACPI curves")
    subparsers.add_parser("telemetry", help="Show detailed CPU per-core, Memory, Storage, GPU & Temp telemetry")

    prof_parser = subparsers.add_parser("profile", help="Apply a preset profile")
    prof_parser.add_argument("name", choices=["silent", "balanced", "performance", "turbo", "custom"], help="Profile name")

    boost_parser = subparsers.add_parser("boost", help="Set Fan Boost slider (0 to 100%%)")
    boost_parser.add_argument("percent", type=int, help="Boost percentage (0=Auto, 100=Max RPM)")

    temps_parser = subparsers.add_parser("set-temps", help="Set 8 ACPI temperature thresholds")
    temps_parser.add_argument("temps", type=int, nargs=8, help="8 temperature values in °C")

    subparsers.add_parser("get-temps", help="Read current ACPI temperature thresholds from EC")
    subparsers.add_parser("fix-fan", help="Fix stuck 100%% max speed fan bug")
    subparsers.add_parser("restore", help="Restore last saved fan curve (used on system wake)")
    subparsers.add_parser("install", help="Install ROG Control Center permanently to ~/.local on Bazzite")
    subparsers.add_parser("uninstall", help="Uninstall permanent user copy from ~/.local")
    subparsers.add_parser("bind-rog-key", help="Bind ASUS ROG key shortcut in KDE Plasma")

    aura_parser = subparsers.add_parser("aura", help="Control ASUS ROG Aura RGB keyboard")
    aura_parser.add_argument("mode", choices=["info", "init", "static", "zones", "breathing", "cycle", "rainbow", "brightness"], help="Aura effect or info")
    aura_parser.add_argument("values", nargs="*", help="Hex colors (e.g. FF003C), speed (slow/medium/fast), or brightness (0..3)")

    args = parser.parse_args()
    engine = RogFanEngine()

    if args.command is None or args.command == "status":
        print_status(engine)

    elif args.command == "telemetry":
        print_telemetry(engine)

    elif args.command == "profile":
        if not engine.is_acpi_call_available():
            print("[-] Error: /proc/acpi/call is not available. Run 'sudo ./setup-acpi-call.sh' first.")
            sys.exit(1)
        if engine.apply_profile(args.name):
            print(f"[+] Successfully applied '{args.name}' fan profile!")
            print(f"    Thresholds: {PRESET_PROFILES.get(args.name, engine.config.get('custom_curve'))}")
        else:
            print(f"[-] Failed to apply '{args.name}' profile.")
            sys.exit(1)

    elif args.command == "boost":
        if not engine.is_acpi_call_available():
            print("[-] Error: /proc/acpi/call is not available. Run 'sudo ./setup-acpi-call.sh' first.")
            sys.exit(1)
        if engine.set_fan_boost(args.percent):
            print(f"[+] Fan Boost set to {args.percent}%!")
            print(f"    Current Fan Speed: {engine.get_fan_rpm()} RPM")
        else:
            print("[-] Failed to set fan boost.")
            sys.exit(1)

    elif args.command == "set-temps":
        if not engine.is_acpi_call_available():
            print("[-] Error: /proc/acpi/call is not available. Run 'sudo ./setup-acpi-call.sh' first.")
            sys.exit(1)
        if engine.apply_thresholds(args.temps):
            engine.config["active_profile"] = "custom"
            engine.config["custom_curve"] = args.temps
            engine.save_config()
            print(f"[+] Successfully wrote ACPI thresholds: {args.temps}")
        else:
            print("[-] Failed to write ACPI thresholds.")
            sys.exit(1)

    elif args.command == "get-temps":
        temps = engine.get_current_thresholds()
        if temps:
            print(f"Current ACPI Thresholds: {temps}")
        else:
            print("[-] Could not read thresholds from ACPI. Is the module loaded?")

    elif args.command == "fix-fan":
        print("[*] Resetting fan state and clearing stuck speed...")
        if engine.fix_stuck_fan():
            print("[+] Fan reset successful! Balanced curve reapplied.")
        else:
            print("[-] Fan reset failed. Check if ACPI module is loaded.")

    elif args.command == "restore":
        prof = engine.config.get("active_profile", "balanced")
        boost = engine.config.get("boost_percent", 0)
        if boost > 0:
            engine.set_fan_boost(boost)
        else:
            engine.apply_profile(prof)
        print(f"[+] Restored fan configuration ({prof}, boost: {boost}%)")

    elif args.command == "install":
        ok, msg = sysint.install_permanently_on_bazzite(enable_autostart=True)
        print(msg)
        sys.exit(0 if ok else 1)

    elif args.command == "uninstall":
        ok, msg = sysint.uninstall_from_bazzite()
        print(msg)
        sys.exit(0 if ok else 1)

    elif args.command == "bind-rog-key":
        ok, msg = sysint.bind_rog_key_kde()
        print(msg)
        sys.exit(0 if ok else 1)

    elif args.command == "aura":
        aura = AuraKeyboardController()
        if args.mode == "info":
            print(aura.get_device_info())
            return
        elif args.mode == "init":
            ok, msg = aura.initialize_keyboard()
        elif args.mode == "brightness":
            lvl = int(args.values[0]) if args.values else 3
            ok, msg = aura.set_brightness(lvl)
        elif args.mode == "static":
            c = parse_hex_color(args.values[0] if args.values else "#FF003C")
            ok, msg = aura.set_static(c)
        elif args.mode == "zones":
            vals = args.values if len(args.values) == 4 else ["#FF003C", "#FF6600", "#00D4FF", "#0055FF"]
            ok, msg = aura.set_zones([parse_hex_color(v) for v in vals])
        elif args.mode == "breathing":
            c1 = parse_hex_color(args.values[0] if len(args.values) >= 1 else "#FF003C")
            c2 = parse_hex_color(args.values[1] if len(args.values) >= 2 else "#000000")
            sp = args.values[2] if len(args.values) >= 3 else "medium"
            ok, msg = aura.set_breathing(c1, c2, speed=sp)
        elif args.mode == "cycle":
            sp = args.values[0] if args.values else "medium"
            ok, msg = aura.set_color_cycle(speed=sp)
        elif args.mode == "rainbow":
            sp = args.values[0] if len(args.values) >= 1 else "medium"
            dr = args.values[1] if len(args.values) >= 2 else "right"
            ok, msg = aura.set_rainbow(speed=sp, direction=dr)
        else:
            ok, msg = False, "Unknown mode"
        print(msg)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
