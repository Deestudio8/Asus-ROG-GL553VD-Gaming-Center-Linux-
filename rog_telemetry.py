#!/usr/bin/env python3
"""
ASUS ROG Control Center - Hardware & System Telemetry Module
Zero-dependency Linux sysfs / procfs / nvidia-smi monitor providing real-time
CPU (total + per-core), Memory/Swap, Storage (disks + volumes + I/O),
Temperatures (CPU cores, GPU, NVMe, ACPI), GPU (NVIDIA dGPU + Intel iGPU),
and system/power telemetry.
"""

import os
import re
import pwd
import glob
import time
import socket
import subprocess
from typing import Dict, List, Optional, Tuple

from rog_gpu_oc import get_nvml_offsets


def _read_text(path: str, default: str = "") -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except Exception:
        return default


def _read_int(path: str, default: Optional[int] = None) -> Optional[int]:
    txt = _read_text(path)
    if not txt:
        return default
    try:
        return int(txt)
    except ValueError:
        return default


class SystemTelemetry:
    """Collects comprehensive real-time Linux hardware telemetry."""

    def __init__(self):
        self._prev_cpu_times: Dict[str, Tuple[int, int]] = {}
        self._prev_disk_stats: Dict[str, Tuple[int, int, float]] = {}
        self._prev_rapl: Optional[Tuple[int, float]] = None
        self._prev_rapl_domains: Dict[str, Tuple[int, float]] = {}
        self._prev_net_stats: Dict[str, Tuple[int, int, float]] = {}
        self._prev_proc_cpu: Dict[int, Tuple[int, float]] = {}
        self._prev_throttle_counts: Optional[Tuple[int, int]] = None
        self._bus_tree_cache: Optional[Dict] = None

        self._cpu_info = self._detect_cpu_static_info()
        self._os_info = self._detect_os_info()
        self._dmi_info = self._detect_dmi_info()
        self._igpu_drm_path = self._detect_intel_igpu_path()
        self._cpuz_specs = self._detect_cpuz_specs()
        self._gpuz_specs = self._detect_gpuz_static_specs()

        # Prime initial CPU & disk deltas
        self._read_cpu_stat()
        self._read_disk_io()

    # =========================================================================
    # Static System Metadata
    # =========================================================================

    def _detect_cpu_static_info(self) -> Dict:
        model = "Unknown CPU"
        cores = 0
        threads = os.cpu_count() or 1
        physical_ids = set()
        core_ids = set()

        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as f:
                cur_phys = "0"
                for line in f:
                    if ":" not in line:
                        continue
                    key, val = [x.strip() for x in line.split(":", 1)]
                    if key == "model name" and model == "Unknown CPU":
                        model = re.sub(r"\s+", " ", val)
                    elif key == "physical id":
                        cur_phys = val
                        physical_ids.add(val)
                    elif key == "core id":
                        core_ids.add((cur_phys, val))
                    elif key == "cpu cores" and cores == 0:
                        try:
                            cores = int(val)
                        except ValueError:
                            pass
        except Exception:
            pass

        if len(core_ids) > 0:
            cores = len(core_ids)
        elif cores == 0:
            cores = threads

        return {
            "model": model,
            "physical_cores": cores,
            "logical_threads": threads,
        }

    def _detect_os_info(self) -> Dict:
        pretty_name = "Linux"
        version_id = ""
        try:
            with open("/etc/os-release", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        pretty_name = line.split("=", 1)[1].strip().strip('"')
                    elif line.startswith("VERSION_ID="):
                        version_id = line.split("=", 1)[1].strip().strip('"')
        except Exception:
            pass

        uname = os.uname()
        return {
            "os_name": pretty_name,
            "version_id": version_id,
            "kernel": uname.release,
            "hostname": socket.gethostname(),
            "arch": uname.machine,
        }

    def _detect_dmi_info(self) -> Dict:
        product = _read_text("/sys/class/dmi/id/product_name", "ASUS ROG Laptop")
        vendor = _read_text("/sys/class/dmi/id/sys_vendor", "ASUSTeK COMPUTER INC.")
        bios = _read_text("/sys/class/dmi/id/bios_version", "Unknown")
        return {
            "vendor": vendor,
            "product_name": product,
            "bios_version": bios,
        }

    def _detect_intel_igpu_path(self) -> Optional[str]:
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]")):
            vendor = _read_text(os.path.join(card, "device/vendor"))
            if vendor.lower() == "0x8086":
                if os.path.exists(os.path.join(card, "gt_cur_freq_mhz")):
                    return card
        return None

    def get_system_identity(self) -> Dict:
        uptime_secs = 0
        txt = _read_text("/proc/uptime")
        if txt:
            try:
                uptime_secs = int(float(txt.split()[0]))
            except ValueError:
                pass
        return {
            **self._os_info,
            **self._dmi_info,
            "cpu_model": self._cpu_info["model"],
            "uptime_seconds": uptime_secs,
        }

    # =========================================================================
    # CPU-Z & GPU-Z Detailed Hardware Specifications (Cached Static + Live)
    # =========================================================================

    def _detect_cpuz_specs(self) -> Dict:
        """Collects CPU-Z style processor, cache hierarchy, ISA flags, and mainboard specs."""
        proc = {
            "name": self._cpu_info["model"],
            "vendor": "Unknown",
            "architecture": os.uname().machine,
            "family": "--",
            "model_id": "--",
            "stepping": "--",
            "microcode": "--",
            "bogomips": "--",
            "address_sizes": "--",
            "virtualization": "None",
            "physical_cores": self._cpu_info["physical_cores"],
            "logical_threads": self._cpu_info["logical_threads"],
            "base_freq_mhz": None,
            "min_freq_mhz": (_read_int("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_min_freq", 0) or 0) // 1000,
            "max_freq_mhz": (_read_int("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", 0) or 0) // 1000,
            "flags": [],
            "isa_badges": [],
        }

        # Parse base freq from model string if present (e.g. "@ 2.80GHz")
        m_ghz = re.search(r"@\s*([\d.]+)\s*GHz", proc["name"])
        if m_ghz:
            try:
                proc["base_freq_mhz"] = int(round(float(m_ghz.group(1)) * 1000))
            except ValueError:
                pass

        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not line.strip():
                        break  # First processor block has all common CPUID fields
                    if ":" not in line:
                        continue
                    k, v = [x.strip() for x in line.split(":", 1)]
                    if k == "vendor_id":
                        proc["vendor"] = v
                    elif k == "cpu family":
                        proc["family"] = f"{v} (0x{int(v):X})" if v.isdigit() else v
                    elif k == "model":
                        proc["model_id"] = f"{v} (0x{int(v):X})" if v.isdigit() else v
                    elif k == "stepping":
                        proc["stepping"] = v
                    elif k == "microcode":
                        proc["microcode"] = v
                    elif k == "bogomips":
                        proc["bogomips"] = v
                    elif k == "address sizes":
                        proc["address_sizes"] = v
                    elif k == "flags":
                        flags = v.split()
                        proc["flags"] = flags
                        flag_set = set(flags)
                        badge_map = [
                            ("mmx", "MMX"), ("sse", "SSE"), ("sse2", "SSE2"),
                            ("pni", "SSE3"), ("ssse3", "SSSE3"), ("sse4_1", "SSE4.1"),
                            ("sse4_2", "SSE4.2"), ("lm", "x86-64"), ("vmx", "VT-x"),
                            ("svm", "AMD-V"), ("aes", "AES-NI"), ("avx", "AVX"),
                            ("avx2", "AVX2"), ("avx512f", "AVX-512"), ("fma", "FMA3"),
                            ("f16c", "F16C"), ("bmi1", "BMI1"), ("bmi2", "BMI2"),
                            ("rdrand", "RDRAND"), ("rdseed", "RDSEED"), ("sha_ni", "SHA"),
                            ("hwp", "HWP"), ("mpx", "MPX"),
                        ]
                        proc["isa_badges"] = [label for key, label in badge_map if key in flag_set]
                        if "vmx" in flag_set:
                            proc["virtualization"] = "Intel VT-x"
                        elif "svm" in flag_set:
                            proc["virtualization"] = "AMD-V"
        except Exception:
            pass

        # Cache hierarchy from sysfs
        caches = []
        for idx_dir in sorted(glob.glob("/sys/devices/system/cpu/cpu0/cache/index*")):
            lvl = _read_text(os.path.join(idx_dir, "level"))
            ctype = _read_text(os.path.join(idx_dir, "type"))
            size = _read_text(os.path.join(idx_dir, "size"))
            ways = _read_text(os.path.join(idx_dir, "ways_of_associativity"))
            line_sz = _read_text(os.path.join(idx_dir, "coherency_line_size"))
            shared_cpus = _read_text(os.path.join(idx_dir, "shared_cpu_list"))
            if lvl and size:
                # Calculate instances across system from unique shared_cpu_list
                instances = 1
                try:
                    seen = set()
                    for p in glob.glob(f"/sys/devices/system/cpu/cpu*/cache/{os.path.basename(idx_dir)}/shared_cpu_list"):
                        seen.add(_read_text(p))
                    instances = max(1, len(seen))
                except Exception:
                    pass
                caches.append({
                    "name": f"L{lvl} {ctype}",
                    "size": size,
                    "instances": instances,
                    "ways": f"{ways}-way" if ways else "--",
                    "line_bytes": line_sz or "64",
                    "shared_by": shared_cpus,
                })

        # Mainboard & BIOS from DMI + lspci chipset
        host_bridge = "Unknown"
        chipset = "Unknown"
        try:
            out = subprocess.check_output(
                ["lspci", "-nn"], timeout=1.0, stderr=subprocess.DEVNULL
            ).decode("utf-8", errors="replace")
            for line in out.splitlines():
                if line.startswith("00:00.0 "):
                    host_bridge = line.split(":", 2)[-1].strip()
                elif line.startswith("00:1f.0 "):
                    chipset = line.split(":", 2)[-1].strip()
        except Exception:
            pass

        mainboard = {
            "manufacturer": _read_text("/sys/class/dmi/id/board_vendor", self._dmi_info["vendor"]),
            "model": _read_text("/sys/class/dmi/id/board_name", self._dmi_info["product_name"]),
            "revision": _read_text("/sys/class/dmi/id/board_version", "1.0"),
            "host_bridge": host_bridge,
            "chipset": chipset,
            "bios_vendor": _read_text("/sys/class/dmi/id/bios_vendor", "Unknown"),
            "bios_version": self._dmi_info["bios_version"],
            "bios_date": _read_text("/sys/class/dmi/id/bios_date", "Unknown"),
        }

        return {
            "processor": proc,
            "caches": caches,
            "mainboard": mainboard,
        }

    def _detect_gpuz_static_specs(self) -> Dict:
        """Collects TechPowerUp GPU-Z style static specs for NVIDIA dGPU and Intel iGPU."""
        # Reference silicon specs by PCI Vendor:Device (lowercase) for fields Linux doesn't expose directly
        silicon_db = {
            "10de:1c8d": {
                "gpu_chip": "GP107",
                "technology": "14 nm",
                "die_size": "132 mm²",
                "transistors": "3300M",
                "release_date": "Jan 03, 2017",
                "rops": 16,
                "tmus": 40,
                "shaders": "640 Unified",
                "mem_type": "GDDR5",
                "bus_width": 128,
                "mem_multiplier": 2,  # nvidia-smi mem MHz -> real MHz = /2, bandwidth = real*4*width/8000
                "default_base_mhz": 1354,
                "default_boost_mhz": 1493,
                "default_max_boost_mhz": 1911,
                "default_mem_eff_mhz": 3504,
            },
            "10de:1c8c": {
                "gpu_chip": "GP107",
                "technology": "14 nm",
                "die_size": "132 mm²",
                "transistors": "3300M",
                "release_date": "Jan 03, 2017",
                "rops": 16,
                "tmus": 48,
                "shaders": "768 Unified",
                "mem_type": "GDDR5",
                "bus_width": 128,
                "mem_multiplier": 2,
                "default_base_mhz": 1493,
                "default_boost_mhz": 1620,
                "default_max_boost_mhz": 1911,
                "default_mem_eff_mhz": 3504,
            },
            "8086:591b": {
                "gpu_chip": "Kaby Lake GT2",
                "technology": "14 nm",
                "die_size": "126 mm²",
                "transistors": "Unknown",
                "release_date": "Jan 03, 2017",
                "rops": 3,
                "tmus": 24,
                "shaders": "192 Unified (24 EUs)",
                "mem_type": "DDR4 (Shared)",
                "bus_width": 128,
            },
        }

        dgpu_spec = {
            "gpu_chip": "N/A",
            "revision": "N/A",
            "technology": "N/A",
            "die_size": "N/A",
            "transistors": "N/A",
            "release_date": "N/A",
            "architecture": "N/A",
            "part_number": "N/A",
            "device_id": "N/A",
            "pci_pair": "",
            "subsys_id": "N/A",
            "subvendor": "N/A",
            "vbios": "N/A",
            "uefi": os.path.exists("/sys/firmware/efi"),
            "sli": "Disabled",
            "resizable_bar": "Disabled",
            "rops": None,
            "tmus": None,
            "shaders": "N/A",
            "mem_type": "N/A",
            "bus_width": None,
            "mem_multiplier": 2,
            "default_base_mhz": None,
            "default_boost_mhz": None,
            "default_max_boost_mhz": None,
            "default_mem_eff_mhz": None,
            "cuda_version": "N/A",
            "pcie_max": "N/A",
            "pcie_max_gen": "",
            "pcie_max_width": "",
            "fb_total_mb": 0,
            "bar1_total_mb": 0,
            "temp_shutdown_c": None,
            "temp_slowdown_c": None,
            "temp_target_c": None,
            "max_gfx_clock_mhz": 0,
            "max_mem_clock_mhz": 0,
            "max_video_clock_mhz": 0,
            "vulkan_api": "N/A",
            "opengl_version": "4.6" if os.path.exists("/usr/lib64/libGLX_nvidia.so.0") else "N/A",
            "opencl_supported": os.path.exists("/etc/OpenCL/vendors/nvidia.icd"),
            "ray_tracing": False,
            "physx_supported": True,
        }

        try:
            out = subprocess.check_output(
                ["nvidia-smi", "-q"], timeout=1.2, stderr=subprocess.DEVNULL
            ).decode("utf-8", errors="replace")

            def _find(pattern: str, default: str = "N/A") -> str:
                m = re.search(pattern, out)
                return m.group(1).strip() if m else default

            dgpu_spec["cuda_version"] = _find(r"CUDA Version\s*:\s*(.+)")
            dgpu_spec["architecture"] = _find(r"Product Architecture\s*:\s*(.+)")
            dgpu_spec["vbios"] = _find(r"VBIOS Version\s*:\s*(.+)")
            dgpu_spec["part_number"] = _find(r"GPU Part Number\s*:\s*(.+)")
            dgpu_spec["device_id"] = _find(r"Device Id\s*:\s*(.+)")
            dgpu_spec["subsys_id"] = _find(r"Sub System Id\s*:\s*(.+)")
            multi_gpu = _find(r"MultiGPU Board\s*:\s*(.+)", "No")
            dgpu_spec["sli"] = "Enabled" if multi_gpu.lower() == "yes" else "Disabled"

            # Parse Device Id 0x1C8D10DE -> 10de:1c8d
            did_m = re.match(r"0x([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})", dgpu_spec["device_id"])
            if did_m:
                dev_hex, ven_hex = did_m.group(1).upper(), did_m.group(2).upper()
                dgpu_spec["pci_pair"] = f"{ven_hex}:{dev_hex}"
                si_m = re.match(r"0x([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})", dgpu_spec["subsys_id"])
                if si_m:
                    sdev, sven = si_m.group(1).upper(), si_m.group(2).upper()
                    dgpu_spec["formatted_device_id"] = f"{ven_hex} {dev_hex} - {sven} {sdev}"
                    dgpu_spec["subvendor"] = "ASUS (1043)" if sven == "1043" else f"Vendor {sven}"
                else:
                    dgpu_spec["formatted_device_id"] = f"{ven_hex} {dev_hex}"

            pcie_gen_max = _find(r"PCIe Generation[\s\S]*?Max\s*:\s*(\d+)", "")
            pcie_w_max = _find(r"Link Width[\s\S]*?Max\s*:\s*(\S+)", "")
            if pcie_gen_max and pcie_w_max:
                w_num = pcie_w_max.replace("x", "")
                dgpu_spec["pcie_max_gen"] = pcie_gen_max
                dgpu_spec["pcie_max_width"] = w_num
                dgpu_spec["pcie_max"] = f"PCIe x{w_num} {pcie_gen_max}.0"

            fb_m = re.search(r"FB Memory Usage[\s\S]*?Total\s*:\s*(\d+)\s*MiB", out)
            if fb_m:
                dgpu_spec["fb_total_mb"] = int(fb_m.group(1))
            bar1_m = re.search(r"BAR1 Memory Usage[\s\S]*?Total\s*:\s*(\d+)\s*MiB", out)
            if bar1_m:
                dgpu_spec["bar1_total_mb"] = int(bar1_m.group(1))
            if dgpu_spec["fb_total_mb"] > 0 and dgpu_spec["bar1_total_mb"] >= dgpu_spec["fb_total_mb"]:
                dgpu_spec["resizable_bar"] = "Enabled"

            for key, pat in [
                ("temp_shutdown_c", r"GPU Shutdown Temp\s*:\s*(\d+)\s*C"),
                ("temp_slowdown_c", r"GPU Slowdown Temp\s*:\s*(\d+)\s*C"),
                ("temp_target_c", r"GPU Target Temperature\s*:\s*(\d+)\s*C"),
            ]:
                tm = re.search(pat, out)
                if tm:
                    dgpu_spec[key] = int(tm.group(1))

            max_c_block = re.search(r"Max Clocks[\s\S]*?(?=\n\s{4}\S|\Z)", out)
            if max_c_block:
                blk = max_c_block.group(0)
                for k, p in [
                    ("max_gfx_clock_mhz", r"Graphics\s*:\s*(\d+)\s*MHz"),
                    ("max_mem_clock_mhz", r"Memory\s*:\s*(\d+)\s*MHz"),
                    ("max_video_clock_mhz", r"Video\s*:\s*(\d+)\s*MHz"),
                ]:
                    cm = re.search(p, blk)
                    if cm:
                        dgpu_spec[k] = int(cm.group(1))

            # lspci for NVIDIA revision & subsystem string
            if dgpu_spec["pci_pair"]:
                try:
                    lp = subprocess.check_output(
                        ["lspci", "-vnn", "-d", dgpu_spec["pci_pair"].lower()],
                        timeout=0.8, stderr=subprocess.DEVNULL,
                    ).decode("utf-8", errors="replace")
                    rm = re.search(r"\(rev ([0-9a-fA-F]+)\)", lp)
                    if rm:
                        dgpu_spec["revision"] = rm.group(1).upper()
                    sm = re.search(r"Subsystem:\s*(.+?)\s*\[", lp)
                    if sm:
                        cleaned_sub = sm.group(1).replace("Computer Inc.", "").replace("ASUSTeK", "ASUS").replace("Device", "").strip()
                        if cleaned_sub:
                            dgpu_spec["subvendor"] = f"{cleaned_sub} (1043)" if "ASUS" in cleaned_sub else cleaned_sub
                except Exception:
                    pass

                db_entry = silicon_db.get(dgpu_spec["pci_pair"].lower())
                if db_entry:
                    dgpu_spec.update(db_entry)
        except Exception:
            pass

        # Intel iGPU static PCI info
        igpu_spec = {
            "pci_name": "Intel Integrated Graphics",
            "gpu_chip": "N/A",
            "revision": "N/A",
            "technology": "N/A",
            "die_size": "N/A",
            "transistors": "N/A",
            "release_date": "N/A",
            "rops": None,
            "tmus": None,
            "shaders": "N/A",
            "mem_type": "System Shared",
            "bus_width": None,
            "device_id": "N/A",
            "subsys_id": "N/A",
            "subvendor": "ASUS (1043)",
            "driver": "i915",
            "vulkan_api": "N/A",
            "mesa_driver": "N/A",
            "opengl_version": "4.6 (Mesa)",
            "opencl_supported": os.path.exists("/etc/OpenCL/vendors/intel.icd"),
        }
        try:
            lspci_out = subprocess.check_output(
                ["lspci", "-vnn", "-s", "00:02.0"], timeout=0.8, stderr=subprocess.DEVNULL
            ).decode("utf-8", errors="replace")
            first = lspci_out.splitlines()[0] if lspci_out else ""
            if first:
                igpu_spec["pci_name"] = first.split(":", 2)[-1].strip()
            rm = re.search(r"\(rev ([0-9a-fA-F]+)\)", first)
            if rm:
                igpu_spec["revision"] = rm.group(1).upper()
            dm = re.search(r"\[([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\]", first)
            if dm:
                igpu_spec["device_id"] = dm.group(1).upper()
                db_i = silicon_db.get(dm.group(1).lower())
                if db_i:
                    igpu_spec.update(db_i)
            sm = re.search(r"Subsystem:\s*(.+)", lspci_out)
            if sm:
                igpu_spec["subsys_id"] = sm.group(1).strip()
            km = re.search(r"Kernel driver in use:\s*(\S+)", lspci_out)
            if km:
                igpu_spec["driver"] = km.group(1).strip()
        except Exception:
            pass

        # Vulkan API versions & Ray Tracing check via vulkaninfo --summary
        try:
            vk_out = subprocess.check_output(
                ["vulkaninfo", "--summary"], timeout=1.5, stderr=subprocess.DEVNULL
            ).decode("utf-8", errors="replace")
            for block in re.split(r"(?m)^\s*GPU\d+:", vk_out):
                if "vendorID" not in block:
                    continue
                vid = re.search(r"vendorID\s*=\s*(0x[0-9a-fA-F]+)", block)
                api = re.search(r"apiVersion\s*=\s*(\S+)", block)
                dinfo = re.search(r"driverInfo\s*=\s*(.+)", block)
                if vid and api:
                    v = vid.group(1).lower()
                    if v == "0x10de":
                        dgpu_spec["vulkan_api"] = api.group(1).strip()
                    elif v == "0x8086":
                        igpu_spec["vulkan_api"] = api.group(1).strip()
                        if dinfo:
                            igpu_spec["mesa_driver"] = dinfo.group(1).strip()
        except Exception:
            pass

        # Check glxinfo OpenGL version & vulkan ray tracing extension quickly
        try:
            glx = subprocess.check_output(["glxinfo", "-B"], timeout=0.8, stderr=subprocess.DEVNULL).decode("utf-8", errors="replace")
            m_gl = re.search(r"OpenGL core profile version string:\s*([\d.]+)", glx)
            if m_gl:
                igpu_spec["opengl_version"] = m_gl.group(1)
        except Exception:
            pass

        try:
            vk_full = subprocess.check_output(["vulkaninfo"], timeout=1.5, stderr=subprocess.DEVNULL).decode("utf-8", errors="replace")
            if "VK_KHR_ray_tracing_pipeline" in vk_full or "VK_NV_ray_tracing" in vk_full:
                dgpu_spec["ray_tracing"] = True
        except Exception:
            pass

        return {
            "dgpu": dgpu_spec,
            "igpu": igpu_spec,
        }

    def get_cpuz_specs(self) -> Dict:
        return self._cpuz_specs

    def get_gpuz_specs(self) -> Dict:
        return self._gpuz_specs

    # =========================================================================
    # 1. CPU Monitor (Aggregate + Per-Core Usage, Freq, Governor, Power)
    # =========================================================================

    def _read_cpu_stat(self) -> Tuple[float, List[float]]:
        """Reads /proc/stat and computes delta usage % for total and each logical core."""
        total_pct = 0.0
        per_core_pct: List[Tuple[int, float]] = []

        try:
            with open("/proc/stat", "r") as f:
                for line in f:
                    if not line.startswith("cpu"):
                        break
                    parts = line.split()
                    name = parts[0]
                    vals = [int(x) for x in parts[1:9]]
                    if len(vals) < 4:
                        continue
                    user, nice, system, idle = vals[0], vals[1], vals[2], vals[3]
                    iowait = vals[4] if len(vals) > 4 else 0
                    irq = vals[5] if len(vals) > 5 else 0
                    softirq = vals[6] if len(vals) > 6 else 0
                    steal = vals[7] if len(vals) > 7 else 0

                    idle_all = idle + iowait
                    non_idle = user + nice + system + irq + softirq + steal
                    total = idle_all + non_idle

                    prev = self._prev_cpu_times.get(name)
                    self._prev_cpu_times[name] = (total, idle_all)

                    pct = 0.0
                    if prev is not None:
                        dt = total - prev[0]
                        di = idle_all - prev[1]
                        if dt > 0:
                            pct = max(0.0, min(100.0, ((dt - di) / float(dt)) * 100.0))

                    if name == "cpu":
                        total_pct = pct
                    else:
                        try:
                            idx = int(name[3:])
                            per_core_pct.append((idx, pct))
                        except ValueError:
                            pass
        except Exception:
            pass

        per_core_pct.sort(key=lambda x: x[0])
        return round(total_pct, 1), [round(p, 1) for _, p in per_core_pct]

    def _read_rapl_watts(self) -> Optional[float]:
        """Reads Intel RAPL package energy if readable by current user."""
        energy_path = "/sys/class/powercap/intel-rapl:0/energy_uj"
        if not os.access(energy_path, os.R_OK):
            return None
        uj = _read_int(energy_path)
        if uj is None:
            return None
        now = time.monotonic()
        prev = self._prev_rapl
        self._prev_rapl = (uj, now)
        if prev is None:
            return None
        dt = now - prev[1]
        if dt <= 0.05:
            return None
        duj = uj - prev[0]
        if duj < 0:
            max_uj = _read_int("/sys/class/powercap/intel-rapl:0/max_energy_range_uj", 0) or 0
            duj += max_uj
        return round((duj / 1_000_000.0) / dt, 1)

    def get_cpu_telemetry(self) -> Dict:
        total_pct, per_core_usage = self._read_cpu_stat()
        threads = max(len(per_core_usage), self._cpu_info["logical_threads"])

        per_core_freq_mhz: List[int] = []
        min_freq_mhz = 800
        max_freq_mhz = 3800
        governor = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "unknown")
        driver = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver", "unknown")

        raw_min = _read_int("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_min_freq")
        raw_max = _read_int("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
        if raw_min:
            min_freq_mhz = raw_min // 1000
        if raw_max:
            max_freq_mhz = raw_max // 1000

        for idx in range(threads):
            khz = _read_int(f"/sys/devices/system/cpu/cpu{idx}/cpufreq/scaling_cur_freq")
            per_core_freq_mhz.append((khz // 1000) if khz else 0)

        avg_freq = int(sum(per_core_freq_mhz) / len(per_core_freq_mhz)) if per_core_freq_mhz else 0
        max_active_freq = max(per_core_freq_mhz) if per_core_freq_mhz else 0

        try:
            load1, load5, load15 = os.getloadavg()
        except Exception:
            load1, load5, load15 = 0.0, 0.0, 0.0

        # Map per-core temps if available
        core_temps = self.get_core_temperatures()

        cores_list = []
        for idx in range(threads):
            usage = per_core_usage[idx] if idx < len(per_core_usage) else 0.0
            freq = per_core_freq_mhz[idx] if idx < len(per_core_freq_mhz) else 0
            # On SMT (e.g. 4 cores / 8 threads), core index maps modulo physical cores or topology
            core_temp = None
            if core_temps:
                phys_idx = idx % len(core_temps)
                core_temp = core_temps[phys_idx]["temp"]
            cores_list.append({
                "id": idx,
                "usage_pct": usage,
                "freq_mhz": freq,
                "temp_c": core_temp,
            })

        return {
            "model": self._cpu_info["model"],
            "physical_cores": self._cpu_info["physical_cores"],
            "logical_threads": threads,
            "total_usage_pct": total_pct,
            "avg_freq_mhz": avg_freq,
            "max_active_freq_mhz": max_active_freq,
            "min_freq_mhz": min_freq_mhz,
            "max_freq_mhz": max_freq_mhz,
            "governor": governor,
            "driver": driver,
            "load_avg": (round(load1, 2), round(load5, 2), round(load15, 2)),
            "power_watts": self._read_rapl_watts(),
            "cores": cores_list,
        }

    # =========================================================================
    # 2. Memory Monitor (RAM + Buffers/Cache + Swap / ZRAM)
    # =========================================================================

    def get_memory_telemetry(self) -> Dict:
        info: Dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    num_str = v.strip().split()[0]
                    info[k] = int(num_str)  # in kB
        except Exception:
            pass

        total_kb = info.get("MemTotal", 0)
        free_kb = info.get("MemFree", 0)
        avail_kb = info.get("MemAvailable", free_kb)
        buffers_kb = info.get("Buffers", 0)
        cached_kb = info.get("Cached", 0)
        sreclaim_kb = info.get("SReclaimable", 0)
        shmem_kb = info.get("Shmem", 0)
        committed_kb = info.get("Committed_AS", 0)

        used_kb = max(0, total_kb - avail_kb)
        cache_total_kb = buffers_kb + cached_kb + sreclaim_kb
        apps_kb = max(0, total_kb - free_kb - cache_total_kb)

        swap_total_kb = info.get("SwapTotal", 0)
        swap_free_kb = info.get("SwapFree", 0)
        swap_used_kb = max(0, swap_total_kb - swap_free_kb)

        to_gb = lambda kb: round(kb / (1024.0 * 1024.0), 2)
        used_pct = round((used_kb / float(total_kb)) * 100.0, 1) if total_kb > 0 else 0.0
        swap_pct = round((swap_used_kb / float(swap_total_kb)) * 100.0, 1) if swap_total_kb > 0 else 0.0

        zram_present = os.path.exists("/sys/block/zram0")

        return {
            "total_gb": to_gb(total_kb),
            "used_gb": to_gb(used_kb),
            "available_gb": to_gb(avail_kb),
            "free_gb": to_gb(free_kb),
            "apps_gb": to_gb(apps_kb),
            "cached_gb": to_gb(cache_total_kb),
            "shmem_gb": to_gb(shmem_kb),
            "committed_gb": to_gb(committed_kb),
            "used_pct": used_pct,
            "swap_total_gb": to_gb(swap_total_kb),
            "swap_used_gb": to_gb(swap_used_kb),
            "swap_free_gb": to_gb(swap_free_kb),
            "swap_pct": swap_pct,
            "swap_label": "ZRAM Swap" if zram_present else "Swap",
        }

    # =========================================================================
    # 3. Storage Monitor (Physical Drives, Throughput MB/s, Temps, Volumes)
    # =========================================================================

    def _read_disk_io(self) -> Dict[str, Dict[str, float]]:
        """Reads /sys/block/<dev>/stat to compute Read/Write MB/s and IOPS."""
        now = time.monotonic()
        rates: Dict[str, Dict[str, float]] = {}

        for blk in sorted(glob.glob("/sys/block/*")):
            name = os.path.basename(blk)
            if name.startswith(("loop", "ram", "sr", "zram", "dm-")):
                continue
            stat_path = os.path.join(blk, "stat")
            txt = _read_text(stat_path)
            if not txt:
                continue
            parts = txt.split()
            if len(parts) < 7:
                continue
            try:
                read_ios = int(parts[0])
                read_sectors = int(parts[2])
                write_ios = int(parts[4])
                write_sectors = int(parts[6])
            except ValueError:
                continue

            prev = self._prev_disk_stats.get(name)
            self._prev_disk_stats[name] = (read_sectors, write_sectors, now)

            read_mb_s = 0.0
            write_mb_s = 0.0
            if prev is not None:
                dt = now - prev[2]
                if dt > 0.05:
                    # Linux block stats always count 512-byte sectors
                    read_mb_s = max(0.0, ((read_sectors - prev[0]) * 512.0) / (1024.0 * 1024.0 * dt))
                    write_mb_s = max(0.0, ((write_sectors - prev[1]) * 512.0) / (1024.0 * 1024.0 * dt))

            rates[name] = {
                "read_mb_s": round(read_mb_s, 2),
                "write_mb_s": round(write_mb_s, 2),
                "read_ios": read_ios,
                "write_ios": write_ios,
            }
        return rates

    def _get_nvme_temps_map(self) -> Dict[str, int]:
        """Maps NVMe hwmon temperature by block device or generic 'nvme'."""
        temps: Dict[str, int] = {}
        for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            if _read_text(os.path.join(hw, "name")) == "nvme":
                val = _read_int(os.path.join(hw, "temp1_input"))
                if val is not None:
                    # Try resolving device symlink to nvme*
                    dev_link = os.path.realpath(os.path.join(hw, "device"))
                    dev_name = os.path.basename(dev_link)
                    temps[dev_name] = val // 1000
                    temps["nvme"] = val // 1000
        return temps

    def get_storage_telemetry(self) -> Dict:
        io_rates = self._read_disk_io()
        nvme_temps = self._get_nvme_temps_map()

        disks = []
        for blk in sorted(glob.glob("/sys/block/*")):
            name = os.path.basename(blk)
            if name.startswith(("loop", "ram", "sr", "zram", "dm-")):
                continue
            sectors = _read_int(os.path.join(blk, "size"), 0) or 0
            if sectors == 0:
                continue
            size_gb = round((sectors * 512.0) / (1024.0 ** 3), 1)
            model = _read_text(os.path.join(blk, "device/model"), "")
            if not model:
                model = _read_text(os.path.join(blk, "device/name"), name)
            model = re.sub(r"\s+", " ", model).strip()

            rot = _read_int(os.path.join(blk, "queue/rotational"), 1)
            if name.startswith("nvme"):
                kind = "NVMe SSD"
            elif rot == 0:
                kind = "SATA SSD"
            else:
                kind = "HDD"

            temp_c = None
            if name.startswith("nvme"):
                ctrl = name.split("n")[0]  # nvme0n1 -> nvme0
                temp_c = nvme_temps.get(ctrl, nvme_temps.get("nvme"))

            io = io_rates.get(name, {"read_mb_s": 0.0, "write_mb_s": 0.0})
            disks.append({
                "device": name,
                "model": model,
                "kind": kind,
                "size_gb": size_gb,
                "read_mb_s": io["read_mb_s"],
                "write_mb_s": io["write_mb_s"],
                "temp_c": temp_c,
            })

        # Mounted Volumes (deduplicated for Bazzite ostree/btrfs bind mounts)
        candidates_by_dev: Dict[str, List[Tuple[str, str]]] = {}
        try:
            with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    dev, mnt, fstype = parts[0], parts[1], parts[2]
                    if not dev.startswith("/dev/"):
                        continue
                    if fstype in ("squashfs", "iso9660", "devtmpfs", "tmpfs"):
                        continue
                    # Unescape octal sequences like \040
                    mnt = mnt.encode("utf-8").decode("unicode_escape")
                    # Skip internal ostree/composefs/snapshot bind mounts
                    if any(mnt.startswith(p) for p in ("/sysroot/ostree", "/usr/", "/var/lib/containers", os.path.expanduser("~/."))):
                        continue
                    candidates_by_dev.setdefault(dev, []).append((mnt, fstype))
        except Exception:
            pass

        volumes = []
        for dev, mounts in sorted(candidates_by_dev.items()):
            # Prefer canonical root/home/media mountpoint (shortest path)
            def _rank(item):
                m = item[0]
                if m == "/":
                    return (0, len(m))
                if m in ("/var/home", "/home"):
                    return (1, len(m))
                if m.startswith("/run/media"):
                    return (2, len(m))
                return (3, len(m))

            mounts.sort(key=_rank)
            mnt, fstype = mounts[0]
            try:
                st = os.statvfs(mnt)
                total_b = st.f_blocks * st.f_frsize
                avail_b = st.f_bavail * st.f_frsize
                free_b = st.f_bfree * st.f_frsize
                used_b = max(0, total_b - free_b)
                if total_b <= 0:
                    continue
                total_gb = round(total_b / (1024.0 ** 3), 1)
                used_gb = round(used_b / (1024.0 ** 3), 1)
                avail_gb = round(avail_b / (1024.0 ** 3), 1)
                used_pct = round((used_b / float(total_b)) * 100.0, 1)

                label = os.path.basename(mnt) if mnt != "/" else "System Root (/)"
                if mnt == "/etc":
                    label = "System Btrfs (/etc)"
                elif fstype == "fuseblk":
                    fstype = "NTFS"

                volumes.append({
                    "device": os.path.basename(dev),
                    "mountpoint": mnt,
                    "label": label,
                    "fstype": fstype,
                    "total_gb": total_gb,
                    "used_gb": used_gb,
                    "avail_gb": avail_gb,
                    "used_pct": used_pct,
                })
            except Exception:
                continue

        return {
            "disks": disks,
            "volumes": volumes,
        }

    # =========================================================================
    # 4. Temperature Monitor (CPU Package + Per-Core, GPU, NVMe, Chipset)
    # =========================================================================

    def get_core_temperatures(self) -> List[Dict]:
        """Reads individual CPU core temperatures from coretemp / k10temp."""
        cores = []
        for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            name = _read_text(os.path.join(hw, "name"))
            if name in ("coretemp", "k10temp", "zenpower"):
                for tfile in sorted(glob.glob(os.path.join(hw, "temp*_input"))):
                    prefix = tfile[:-6]  # strip _input
                    label = _read_text(prefix + "_label", "")
                    val = _read_int(tfile)
                    if val is None:
                        continue
                    crit = _read_int(prefix + "_crit")
                    if "Core" in label or "Tdie" in label or "Tccd" in label:
                        cores.append({
                            "label": label,
                            "temp": val // 1000,
                            "crit": (crit // 1000) if crit else 100,
                        })
        return cores

    def get_temperature_telemetry(self, gpu_temp: Optional[int] = None) -> Dict:
        sensors: List[Dict] = []
        cpu_pkg_temp = 0
        cpu_crit = 100

        for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            hw_name = _read_text(os.path.join(hw, "name"), "unknown")
            for tfile in sorted(glob.glob(os.path.join(hw, "temp*_input"))):
                prefix = tfile[:-6]
                val = _read_int(tfile)
                if val is None or val <= 0:
                    continue
                temp_c = round(val / 1000.0, 1)
                raw_label = _read_text(prefix + "_label", os.path.basename(prefix))
                crit_raw = _read_int(prefix + "_crit")
                max_raw = _read_int(prefix + "_max")
                crit_c = (crit_raw // 1000) if crit_raw else ((max_raw // 1000) if max_raw else 100)

                category = "System"
                display_label = f"{hw_name}: {raw_label}"

                if hw_name in ("coretemp", "k10temp", "zenpower"):
                    category = "CPU"
                    display_label = f"CPU {raw_label}"
                    if "Package" in raw_label or "Tctl" in raw_label:
                        cpu_pkg_temp = int(round(temp_c))
                        cpu_crit = crit_c
                elif hw_name == "nvme":
                    category = "Storage"
                    display_label = f"NVMe {raw_label}"
                elif hw_name == "pch_skylake":
                    category = "Chipset"
                    display_label = "Intel PCH Chipset"
                elif hw_name == "acpitz":
                    category = "ACPI"
                    display_label = "ACPI Thermal Zone"
                elif hw_name in ("amdgpu", "nouveau", "radeon"):
                    category = "GPU"
                    display_label = f"GPU ({hw_name})"

                sensors.append({
                    "category": category,
                    "source": hw_name,
                    "label": display_label,
                    "temp_c": temp_c,
                    "crit_c": crit_c,
                })

        if gpu_temp is not None and gpu_temp > 0:
            sensors.append({
                "category": "GPU",
                "source": "nvidia-smi",
                "label": "NVIDIA GeForce GPU Core",
                "temp_c": float(gpu_temp),
                "crit_c": 95,
            })

        return {
            "cpu_package_c": cpu_pkg_temp,
            "cpu_crit_c": cpu_crit,
            "gpu_c": gpu_temp or 0,
            "sensors": sensors,
        }

    # =========================================================================
    # 5. GPU Monitor (NVIDIA dGPU + Intel iGPU)
    # =========================================================================

    def get_gpu_telemetry(self) -> Dict:
        dgpu = {
            "available": False,
            "name": "NVIDIA GPU",
            "driver": "N/A",
            "pci_bus": "",
            "temp_c": 0,
            "util_pct": 0,
            "mem_util_pct": 0,
            "enc_util_pct": 0,
            "dec_util_pct": 0,
            "vram_used_mb": 0,
            "vram_total_mb": 0,
            "vram_pct": 0.0,
            "clock_gfx_mhz": 0,
            "clock_gfx_max_mhz": 0,
            "clock_sm_mhz": 0,
            "clock_mem_mhz": 0,
            "clock_mem_max_mhz": 0,
            "clock_video_mhz": 0,
            "pstate": "N/A",
            "power_draw_w": None,
            "power_limit_w": None,
            "pcie_gen": "",
            "pcie_width": "",
            "perfcap_reason": "Unknown",
            "specs": self._gpuz_specs["dgpu"],
        }

        query = (
            "name,driver_version,pci.bus_id,temperature.gpu,"
            "utilization.gpu,utilization.memory,memory.used,memory.total,"
            "clocks.current.graphics,clocks.max.graphics,"
            "clocks.current.memory,clocks.max.memory,"
            "pstate,power.draw,power.limit,pcie.link.gen.current,pcie.link.width.current,"
            "clocks.current.sm,clocks.current.video,utilization.encoder,utilization.decoder,"
            "clocks_event_reasons.gpu_idle,clocks_event_reasons.sw_power_cap,"
            "clocks_event_reasons.hw_thermal_slowdown,clocks_event_reasons.sw_thermal_slowdown"
        )
        try:
            out = subprocess.check_output(
                ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                timeout=0.8,
                stderr=subprocess.DEVNULL,
            ).decode("utf-8", errors="replace").strip()

            if out:
                first_line = out.splitlines()[0]
                parts = [p.strip() for p in first_line.split(",")]

                def _to_int(idx: int, default: int = 0) -> int:
                    if idx >= len(parts):
                        return default
                    val = parts[idx].replace("%", "").replace("MiB", "").replace("MHz", "").strip()
                    if val in ("", "[N/A]", "N/A", "[Not Supported]"):
                        return default
                    try:
                        return int(float(val))
                    except ValueError:
                        return default

                def _to_float(idx: int) -> Optional[float]:
                    if idx >= len(parts):
                        return None
                    val = parts[idx].replace("W", "").strip()
                    if val in ("", "[N/A]", "N/A", "[Not Supported]"):
                        return None
                    try:
                        return round(float(val), 1)
                    except ValueError:
                        return None

                def _is_active(idx: int) -> bool:
                    return idx < len(parts) and parts[idx].strip().lower() == "active"

                reasons = []
                if _is_active(23):
                    reasons.append("HW Thermal")
                if _is_active(24):
                    reasons.append("SW Thermal")
                if _is_active(22):
                    reasons.append("Power Cap")
                if _is_active(21):
                    reasons.append("Idle")
                perfcap = ", ".join(reasons) if reasons else "None (Boost Ready)"

                vram_used = _to_int(6)
                vram_total = _to_int(7)
                vram_pct = round((vram_used / float(vram_total)) * 100.0, 1) if vram_total > 0 else 0.0

                dgpu.update({
                    "available": True,
                    "name": parts[0] if len(parts) > 0 else "NVIDIA GPU",
                    "driver": parts[1] if len(parts) > 1 else "N/A",
                    "pci_bus": parts[2] if len(parts) > 2 else "",
                    "temp_c": _to_int(3),
                    "util_pct": _to_int(4),
                    "mem_util_pct": _to_int(5),
                    "vram_used_mb": vram_used,
                    "vram_total_mb": vram_total,
                    "vram_pct": vram_pct,
                    "clock_gfx_mhz": _to_int(8),
                    "clock_gfx_max_mhz": _to_int(9),
                    "clock_mem_mhz": _to_int(10),
                    "clock_mem_max_mhz": _to_int(11),
                    "pstate": parts[12] if len(parts) > 12 else "N/A",
                    "power_draw_w": _to_float(13),
                    "power_limit_w": _to_float(14),
                    "pcie_gen": parts[15] if len(parts) > 15 else "",
                    "pcie_width": parts[16] if len(parts) > 16 else "",
                    "clock_sm_mhz": _to_int(17),
                    "clock_video_mhz": _to_int(18),
                    "enc_util_pct": _to_int(19),
                    "dec_util_pct": _to_int(20),
                    "perfcap_reason": perfcap,
                })

                # GPU-Z derived fillrates, bandwidth, real memory clocks & OC delta
                sp = self._gpuz_specs["dgpu"]
                mult = max(1, sp.get("mem_multiplier", 2))
                cur_gfx = dgpu["clock_gfx_mhz"]
                max_gfx = dgpu["clock_gfx_max_mhz"] or sp.get("max_gfx_clock_mhz", 0)
                cur_mem_eff = dgpu["clock_mem_mhz"]
                max_mem_eff = dgpu["clock_mem_max_mhz"] or sp.get("max_mem_clock_mhz", 0)
                def_mem_eff = sp.get("default_mem_eff_mhz") or max_mem_eff
                def_max_boost = sp.get("default_max_boost_mhz") or max_gfx

                rops = sp.get("rops")
                tmus = sp.get("tmus")
                bus_w = sp.get("bus_width")

                dgpu["clock_mem_real_mhz"] = round(cur_mem_eff / float(mult), 1)
                dgpu["clock_mem_max_real_mhz"] = round(max_mem_eff / float(mult), 1)
                dgpu["default_mem_eff_mhz"] = def_mem_eff
                dgpu["default_mem_real_mhz"] = round(def_mem_eff / float(mult), 1) if def_mem_eff else 0
                dgpu["default_base_mhz"] = sp.get("default_base_mhz") or max_gfx
                dgpu["default_boost_mhz"] = sp.get("default_boost_mhz") or max_gfx
                dgpu["default_max_boost_mhz"] = def_max_boost

                nvml_oc = get_nvml_offsets()
                dgpu["nvml_oc"] = nvml_oc
                oc_g = nvml_oc["core_offset_mhz"] if nvml_oc.get("supported") else ((max_gfx - def_max_boost) if (max_gfx and def_max_boost) else 0)
                oc_m = nvml_oc["mem_offset_mhz"] if nvml_oc.get("supported") else ((max_mem_eff - def_mem_eff) if (max_mem_eff and def_mem_eff) else 0)
                dgpu["oc_gfx_offset_mhz"] = oc_g
                dgpu["oc_mem_eff_offset_mhz"] = oc_m
                dgpu["oc_mem_real_offset_mhz"] = round(oc_m / float(mult), 1)

                if rops:
                    dgpu["pixel_fillrate_gp_s"] = round((cur_gfx * rops) / 1000.0, 1)
                    dgpu["max_pixel_fillrate_gp_s"] = round((max_gfx * rops) / 1000.0, 1)
                if tmus:
                    dgpu["texture_fillrate_gt_s"] = round((cur_gfx * tmus) / 1000.0, 1)
                    dgpu["max_texture_fillrate_gt_s"] = round((max_gfx * tmus) / 1000.0, 1)
                if bus_w:
                    # GDDR5 transfers 2x per effective clock (4x per real clock) -> eff_MHz * 2 * bus_w / 8000
                    dgpu["bandwidth_gb_s"] = round((cur_mem_eff * 2.0 * bus_w) / 8000.0, 1)
                    dgpu["max_bandwidth_gb_s"] = round((max_mem_eff * 2.0 * bus_w) / 8000.0, 1)
        except Exception:
            pass

        # Intel Integrated GPU (i915)
        igpu = {
            "available": False,
            "name": "Intel Integrated Graphics",
            "cur_freq_mhz": 0,
            "act_freq_mhz": 0,
            "min_freq_mhz": 0,
            "max_freq_mhz": 0,
            "specs": self._gpuz_specs["igpu"],
        }
        if self._igpu_drm_path:
            igpu.update({
                "available": True,
                "name": "Intel HD Graphics (i915)",
                "cur_freq_mhz": _read_int(os.path.join(self._igpu_drm_path, "gt_cur_freq_mhz"), 0) or 0,
                "act_freq_mhz": _read_int(os.path.join(self._igpu_drm_path, "gt_act_freq_mhz"), 0) or 0,
                "min_freq_mhz": _read_int(os.path.join(self._igpu_drm_path, "gt_min_freq_mhz"), 0) or 0,
                "max_freq_mhz": _read_int(os.path.join(self._igpu_drm_path, "gt_max_freq_mhz"), 0) or 0,
            })

        return {
            "dgpu": dgpu,
            "igpu": igpu,
        }

    # =========================================================================
    # 6. Power / Battery / Keyboard Backlight Extras
    # =========================================================================

    def get_power_and_kbd_telemetry(self) -> Dict:
        ac_online = None
        bat_pct = None
        bat_status = "Unknown"
        bat_voltage_v = None
        bat_power_w = None

        for p in sorted(glob.glob("/sys/class/power_supply/*")):
            ptype = _read_text(os.path.join(p, "type"))
            if ptype == "Mains":
                online = _read_int(os.path.join(p, "online"))
                if online is not None:
                    ac_online = (online == 1)
            elif ptype == "Battery":
                cap = _read_int(os.path.join(p, "capacity"))
                if cap is not None:
                    bat_pct = cap
                bat_status = _read_text(os.path.join(p, "status"), "Unknown")
                volt_uv = _read_int(os.path.join(p, "voltage_now"))
                if volt_uv:
                    bat_voltage_v = round(volt_uv / 1_000_000.0, 2)
                pwr_uw = _read_int(os.path.join(p, "power_now"))
                if pwr_uw:
                    bat_power_w = round(pwr_uw / 1_000_000.0, 1)

        kbd_path = "/sys/class/leds/asus::kbd_backlight"
        kbd_available = os.path.exists(kbd_path)
        kbd_level = _read_int(os.path.join(kbd_path, "brightness"), 0) if kbd_available else 0
        kbd_max = _read_int(os.path.join(kbd_path, "max_brightness"), 3) if kbd_available else 3
        kbd_writable = os.access(os.path.join(kbd_path, "brightness"), os.W_OK) if kbd_available else False

        return {
            "ac_online": ac_online,
            "battery_pct": bat_pct,
            "battery_status": bat_status,
            "battery_voltage_v": bat_voltage_v,
            "battery_power_w": bat_power_w,
            "kbd_available": kbd_available,
            "kbd_level": kbd_level or 0,
            "kbd_max": kbd_max or 3,
            "kbd_writable": kbd_writable,
        }

    def set_kbd_backlight(self, level: int) -> bool:
        path = "/sys/class/leds/asus::kbd_backlight/brightness"
        max_b = _read_int("/sys/class/leds/asus::kbd_backlight/max_brightness", 3) or 3
        level = max(0, min(max_b, int(level)))
        try:
            with open(path, "w") as f:
                f.write(f"{level}\n")
            return True
        except Exception:
            return False

    # =========================================================================
    # 7. Extended HWiNFO Telemetry: CPU P-State/Throttle, Battery/RAPL, Net, Bus, Procs
    # =========================================================================

    def get_rapl_domains(self) -> Dict:
        """Reads all Intel RAPL domains if readable by current user."""
        domains: List[Dict] = []
        any_readable = False
        now = time.monotonic()
        for p in sorted(glob.glob("/sys/class/powercap/intel-rapl:*")):
            name = _read_text(os.path.join(p, "name"))
            energy_path = os.path.join(p, "energy_uj")
            if not name:
                continue
            readable = os.access(energy_path, os.R_OK)
            watts: Optional[float] = None
            energy_j: Optional[float] = None
            if readable:
                any_readable = True
                uj = _read_int(energy_path)
                if uj is not None:
                    energy_j = round(uj / 1_000_000.0, 2)
                    prev = self._prev_rapl_domains.get(p)
                    self._prev_rapl_domains[p] = (uj, now)
                    if prev is not None and (now - prev[1]) > 0.05:
                        duj = uj - prev[0]
                        if duj < 0:
                            max_uj = _read_int(os.path.join(p, "max_energy_range_uj"), 0) or 0
                            duj += max_uj
                        watts = round((duj / 1_000_000.0) / (now - prev[1]), 2)
            domains.append({
                "path": os.path.basename(p),
                "name": name,
                "readable": readable,
                "watts": watts,
                "energy_j": energy_j,
            })
        return {"available": bool(domains), "readable": any_readable, "domains": domains}

    def get_cpu_tuning_and_throttle(self) -> Dict:
        """Reads Intel P-State tuning parameters and real-time thermal throttling counters."""
        gov = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "unknown")
        avail_govs = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors", "").split()
        epp = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference", "unknown")
        avail_epp = _read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_available_preferences", "").split()

        no_turbo = _read_int("/sys/devices/system/cpu/intel_pstate/no_turbo")
        turbo_enabled = (no_turbo == 0) if no_turbo is not None else None
        min_perf = _read_int("/sys/devices/system/cpu/intel_pstate/min_perf_pct")
        max_perf = _read_int("/sys/devices/system/cpu/intel_pstate/max_perf_pct")
        hwp_boost = _read_int("/sys/devices/system/cpu/intel_pstate/hwp_dynamic_boost")

        pkg_cnt = _read_int("/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count", 0) or 0
        core_cnt = _read_int("/sys/devices/system/cpu/cpu0/thermal_throttle/core_throttle_count", 0) or 0
        pkg_ms = _read_int("/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_total_time_ms", 0) or 0
        core_ms = _read_int("/sys/devices/system/cpu/cpu0/thermal_throttle/core_throttle_total_time_ms", 0) or 0

        throttling_now = False
        if self._prev_throttle_counts is not None:
            prev_pkg, prev_core = self._prev_throttle_counts
            if pkg_cnt > prev_pkg or core_cnt > prev_core:
                throttling_now = True
        self._prev_throttle_counts = (pkg_cnt, core_cnt)

        return {
            "governor": gov,
            "available_governors": avail_govs,
            "epp": epp,
            "available_epp": avail_epp,
            "turbo_enabled": turbo_enabled,
            "min_perf_pct": min_perf,
            "max_perf_pct": max_perf,
            "hwp_dynamic_boost": (hwp_boost == 1) if hwp_boost is not None else None,
            "package_throttle_count": pkg_cnt,
            "core_throttle_count": core_cnt,
            "package_throttle_ms": pkg_ms,
            "core_throttle_ms": core_ms,
            "throttling_now": throttling_now,
        }

    def get_battery_power_details(self) -> Dict:
        """Collects detailed battery health, wear %, cycles, voltage/current/wattage, and RAPL info."""
        ac_online = None
        bat_data: Dict = {
            "present": False,
            "name": "BAT0",
            "manufacturer": "Unknown",
            "model": "Unknown",
            "serial": "",
            "technology": "Li-ion",
            "status": "Unknown",
            "capacity_pct": 0,
            "cycle_count": None,
            "voltage_v": None,
            "voltage_design_v": None,
            "current_a": None,
            "power_w": None,
            "charge_now_mah": None,
            "charge_full_mah": None,
            "charge_design_mah": None,
            "energy_now_wh": None,
            "energy_full_wh": None,
            "energy_design_wh": None,
            "health_pct": None,
            "wear_pct": None,
            "est_hours": None,
        }

        for p in sorted(glob.glob("/sys/class/power_supply/*")):
            ptype = _read_text(os.path.join(p, "type"))
            if ptype == "Mains":
                online = _read_int(os.path.join(p, "online"))
                if online is not None:
                    ac_online = (online == 1)
            elif ptype == "Battery":
                bat_data["present"] = True
                bat_data["name"] = os.path.basename(p)
                bat_data["manufacturer"] = _read_text(os.path.join(p, "manufacturer"), "Unknown")
                bat_data["model"] = _read_text(os.path.join(p, "model_name"), "Unknown")
                bat_data["serial"] = _read_text(os.path.join(p, "serial_number"), "")
                bat_data["technology"] = _read_text(os.path.join(p, "technology"), "Li-ion")
                bat_data["status"] = _read_text(os.path.join(p, "status"), "Unknown")
                bat_data["capacity_pct"] = _read_int(os.path.join(p, "capacity"), 0) or 0
                bat_data["cycle_count"] = _read_int(os.path.join(p, "cycle_count"))

                v_now = _read_int(os.path.join(p, "voltage_now"))
                v_des = _read_int(os.path.join(p, "voltage_min_design"))
                c_now = _read_int(os.path.join(p, "current_now"))
                p_now = _read_int(os.path.join(p, "power_now"))

                v_v = round(v_now / 1_000_000.0, 2) if v_now else None
                vd_v = round(v_des / 1_000_000.0, 2) if v_des else None
                c_a = round(abs(c_now) / 1_000_000.0, 2) if c_now is not None else None
                p_w = round(abs(p_now) / 1_000_000.0, 2) if p_now is not None else None
                if p_w is None and v_v is not None and c_a is not None:
                    p_w = round(v_v * c_a, 2)

                bat_data["voltage_v"] = v_v
                bat_data["voltage_design_v"] = vd_v
                bat_data["current_a"] = c_a
                bat_data["power_w"] = p_w

                chg_now = _read_int(os.path.join(p, "charge_now"))
                chg_full = _read_int(os.path.join(p, "charge_full"))
                chg_des = _read_int(os.path.join(p, "charge_full_design"))

                en_now = _read_int(os.path.join(p, "energy_now"))
                en_full = _read_int(os.path.join(p, "energy_full"))
                en_des = _read_int(os.path.join(p, "energy_full_design"))

                if chg_full and chg_des:
                    bat_data["charge_now_mah"] = round((chg_now or 0) / 1000.0, 0)
                    bat_data["charge_full_mah"] = round(chg_full / 1000.0, 0)
                    bat_data["charge_design_mah"] = round(chg_des / 1000.0, 0)
                    v_ref = (v_des or v_now or 14400000) / 1_000_000.0
                    bat_data["energy_now_wh"] = round(((chg_now or 0) / 1_000_000.0) * v_ref, 2)
                    bat_data["energy_full_wh"] = round((chg_full / 1_000_000.0) * v_ref, 2)
                    bat_data["energy_design_wh"] = round((chg_des / 1_000_000.0) * v_ref, 2)
                    health = min(100.0, round((chg_full / float(chg_des)) * 100.0, 1))
                    bat_data["health_pct"] = health
                    bat_data["wear_pct"] = round(max(0.0, 100.0 - health), 1)
                elif en_full and en_des:
                    bat_data["energy_now_wh"] = round((en_now or 0) / 1_000_000.0, 2)
                    bat_data["energy_full_wh"] = round(en_full / 1_000_000.0, 2)
                    bat_data["energy_design_wh"] = round(en_des / 1_000_000.0, 2)
                    health = min(100.0, round((en_full / float(en_des)) * 100.0, 1))
                    bat_data["health_pct"] = health
                    bat_data["wear_pct"] = round(max(0.0, 100.0 - health), 1)

                if p_w and p_w > 0.2 and bat_data["energy_now_wh"] is not None and bat_data["energy_full_wh"] is not None:
                    st = bat_data["status"].lower()
                    if "discharging" in st:
                        bat_data["est_hours"] = round(bat_data["energy_now_wh"] / p_w, 2)
                    elif "charging" in st:
                        rem_wh = max(0.0, bat_data["energy_full_wh"] - bat_data["energy_now_wh"])
                        bat_data["est_hours"] = round(rem_wh / p_w, 2)
                break

        return {
            "ac_online": ac_online,
            "battery": bat_data,
            "rapl": self.get_rapl_domains(),
        }

    def get_network_telemetry(self) -> List[Dict]:
        """Collects live RX/TX throughput, link status, IP, and Wi-Fi signal for interfaces."""
        now = time.monotonic()
        ip_map: Dict[str, str] = {}
        try:
            out = subprocess.check_output(["ip", "-o", "-4", "addr", "show"], timeout=0.6, stderr=subprocess.DEVNULL).decode()
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    ip_map[parts[1]] = parts[3].split("/")[0]
        except Exception:
            pass

        ifaces: List[Dict] = []
        for path in sorted(glob.glob("/sys/class/net/*")):
            name = os.path.basename(path)
            if name == "lo":
                continue
            state = _read_text(os.path.join(path, "operstate"), "unknown")
            mac = _read_text(os.path.join(path, "address"), "")
            speed_mbps = _read_int(os.path.join(path, "speed"))
            if speed_mbps is not None and speed_mbps < 0:
                speed_mbps = None
            rx_b = _read_int(os.path.join(path, "statistics", "rx_bytes"), 0) or 0
            tx_b = _read_int(os.path.join(path, "statistics", "tx_bytes"), 0) or 0

            rx_kbps = 0.0
            tx_kbps = 0.0
            prev = self._prev_net_stats.get(name)
            self._prev_net_stats[name] = (rx_b, tx_b, now)
            if prev is not None:
                dt = now - prev[2]
                if dt > 0.05:
                    rx_kbps = round(max(0, rx_b - prev[0]) / 1024.0 / dt, 1)
                    tx_kbps = round(max(0, tx_b - prev[1]) / 1024.0 / dt, 1)

            is_wifi = os.path.isdir(os.path.join(path, "wireless"))
            wifi_ssid = ""
            wifi_signal_dbm: Optional[int] = None
            wifi_bitrate = ""
            if is_wifi and state == "up":
                try:
                    wout = subprocess.check_output(["iw", "dev", name, "link"], timeout=0.6, stderr=subprocess.DEVNULL).decode()
                    for wl in wout.splitlines():
                        s = wl.strip()
                        if s.startswith("SSID:"):
                            wifi_ssid = s.split(":", 1)[1].strip()
                        elif s.startswith("signal:"):
                            m = re.search(r"(-?\d+)", s)
                            if m:
                                wifi_signal_dbm = int(m.group(1))
                        elif s.startswith("tx bitrate:"):
                            wifi_bitrate = s.split(":", 1)[1].strip()
                except Exception:
                    pass

            ifaces.append({
                "name": name,
                "kind": "Wi-Fi" if is_wifi else "Ethernet",
                "state": state,
                "mac": mac,
                "ip": ip_map.get(name, "--"),
                "speed_mbps": speed_mbps,
                "rx_kbps": rx_kbps,
                "tx_kbps": tx_kbps,
                "rx_total_mb": round(rx_b / (1024.0 * 1024.0), 1),
                "tx_total_mb": round(tx_b / (1024.0 * 1024.0), 1),
                "wifi_ssid": wifi_ssid,
                "wifi_signal_dbm": wifi_signal_dbm,
                "wifi_bitrate": wifi_bitrate,
            })
        return ifaces

    def get_hardware_bus_tree(self, force_refresh: bool = False) -> Dict:
        """Collects HWiNFO-style hardware bus inventory (PCIe, USB, Displays, Audio, DMI)."""
        if self._bus_tree_cache is not None and not force_refresh:
            return self._bus_tree_cache

        dmi = {
            "Vendor": _read_text("/sys/class/dmi/id/sys_vendor", "ASUSTeK COMPUTER INC."),
            "Product": _read_text("/sys/class/dmi/id/product_name", "GL553VD"),
            "Version": _read_text("/sys/class/dmi/id/product_version", "1.0"),
            "Board": _read_text("/sys/class/dmi/id/board_name", "GL553VD"),
            "BIOS Version": _read_text("/sys/class/dmi/id/bios_version", "Unknown"),
            "BIOS Date": _read_text("/sys/class/dmi/id/bios_date", "Unknown"),
        }

        pci_devices: List[Dict] = []
        try:
            out = subprocess.check_output(["lspci", "-nn"], timeout=1.5, stderr=subprocess.DEVNULL).decode(errors="replace")
            for line in out.splitlines():
                if " " in line:
                    slot, rest = line.split(" ", 1)
                    if ": " in rest:
                        cls_name, dev_name = rest.split(": ", 1)
                    else:
                        cls_name, dev_name = "Device", rest
                    pci_devices.append({"slot": slot, "class": cls_name, "device": dev_name})
        except Exception:
            pass

        usb_devices: List[Dict] = []
        try:
            out = subprocess.check_output(["lsusb"], timeout=1.5, stderr=subprocess.DEVNULL).decode(errors="replace")
            for line in out.splitlines():
                m = re.match(r"Bus\s+(\d+)\s+Device\s+(\d+):\s+ID\s+([0-9a-fA-F:]+)\s+(.*)", line.strip())
                if m:
                    usb_devices.append({
                        "bus": m.group(1),
                        "device": m.group(2),
                        "id": m.group(3),
                        "name": m.group(4).strip(),
                    })
        except Exception:
            pass

        displays: List[Dict] = []
        try:
            out = subprocess.check_output(["kscreen-doctor", "-o"], timeout=1.5, stderr=subprocess.DEVNULL).decode(errors="replace")
            clean = re.sub(r"\x1b\[[0-9;]*m", "", out)
            curr: Optional[Dict] = None
            for line in clean.splitlines():
                s = line.strip()
                if s.startswith("Output:"):
                    if curr:
                        displays.append(curr)
                    parts = s.split()
                    curr = {"name": parts[2] if len(parts) > 2 else "Output", "state": "connected", "mode": "", "scale": ""}
                elif curr is not None:
                    if s.startswith("Modes:"):
                        m = re.search(r"(\d+x\d+@[\d.]+)\*", s)
                        if m:
                            curr["mode"] = m.group(1)
                    elif s.startswith("Scale:"):
                        curr["scale"] = s.split(":", 1)[1].strip()
                    elif s in ("disabled", "disconnected"):
                        curr["state"] = s
            if curr:
                displays.append(curr)
        except Exception:
            pass

        audio_devices: List[Dict] = []
        try:
            out = subprocess.check_output(["pactl", "list", "short", "sinks"], timeout=1.5, stderr=subprocess.DEVNULL).decode(errors="replace")
            for line in out.splitlines():
                cols = line.split("\t")
                if len(cols) >= 5:
                    audio_devices.append({
                        "id": cols[0],
                        "name": cols[1],
                        "driver": cols[2],
                        "format": cols[3],
                        "state": cols[4],
                    })
        except Exception:
            pass

        self._bus_tree_cache = {
            "dmi": dmi,
            "pci": pci_devices,
            "usb": usb_devices,
            "displays": displays,
            "audio": audio_devices,
        }
        return self._bus_tree_cache

    def get_process_monitor(self, limit: int = 35) -> List[Dict]:
        """Collects top running processes with CPU %, RAM MiB, and NVIDIA GPU VRAM MiB."""
        now = time.monotonic()
        n_cpus = max(1, os.cpu_count() or 1)
        clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

        # Query NVIDIA GPU per-process VRAM
        gpu_vram_map: Dict[int, int] = {}
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                timeout=0.7,
                stderr=subprocess.DEVNULL,
            ).decode()
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2 and parts[0].isdigit():
                    val = int(parts[1]) if parts[1].isdigit() else 0
                    gpu_vram_map[int(parts[0])] = gpu_vram_map.get(int(parts[0]), 0) + val
        except Exception:
            pass

        # Also check pmon for active graphics/compute apps without compute-apps entry
        try:
            pout = subprocess.check_output(["nvidia-smi", "pmon", "-c", "1"], timeout=0.7, stderr=subprocess.DEVNULL).decode()
            for line in pout.splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                cols = s.split()
                if len(cols) >= 2 and cols[1].isdigit():
                    pid_g = int(cols[1])
                    gpu_vram_map.setdefault(pid_g, 0)
        except Exception:
            pass

        uid_cache: Dict[int, str] = {}
        procs: List[Dict] = []
        seen_pids = set()

        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            seen_pids.add(pid)
            try:
                with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
                    st = f.read()
                rparen = st.rfind(")")
                if rparen == -1:
                    continue
                comm = st[st.find("(") + 1:rparen]
                fields = st[rparen + 2:].split()
                if len(fields) < 22:
                    continue
                state = fields[0]
                utime = int(fields[11])
                stime = int(fields[12])
                rss_pages = int(fields[21])
                total_ticks = utime + stime
                rss_mb = round((rss_pages * page_size) / (1024.0 * 1024.0), 1)

                cpu_pct = 0.0
                prev = self._prev_proc_cpu.get(pid)
                self._prev_proc_cpu[pid] = (total_ticks, now)
                if prev is not None:
                    dt = now - prev[1]
                    if dt > 0.05 and total_ticks >= prev[0]:
                        cpu_pct = round(((total_ticks - prev[0]) / float(clk_tck)) / dt * 100.0 / n_cpus, 1)

                uid = os.stat(f"/proc/{pid}").st_uid
                if uid not in uid_cache:
                    try:
                        uid_cache[uid] = pwd.getpwuid(uid).pw_name
                    except KeyError:
                        uid_cache[uid] = str(uid)

                gpu_vram = gpu_vram_map.get(pid)
                procs.append({
                    "pid": pid,
                    "name": comm,
                    "user": uid_cache[uid],
                    "state": state,
                    "cpu_pct": min(100.0, cpu_pct),
                    "ram_mb": rss_mb,
                    "gpu_vram_mb": gpu_vram,
                    "on_gpu": pid in gpu_vram_map,
                })
            except Exception:
                continue

        # Prune exited PIDs
        for dead in list(self._prev_proc_cpu.keys()):
            if dead not in seen_pids:
                del self._prev_proc_cpu[dead]

        procs.sort(key=lambda x: (x["cpu_pct"], 1 if x["on_gpu"] else 0, x["ram_mb"]), reverse=True)
        return procs[:limit]

    @staticmethod
    def build_hwinfo_sensor_rows(snap: Dict) -> List[Dict]:
        """Builds a normalized list of HWiNFO-style sensor rows from a live telemetry snapshot."""
        rows: List[Dict] = []

        def add(cat: str, name: str, val: Optional[float], unit: str, fmt: str = "{:.1f}"):
            if val is None:
                return
            rows.append({
                "key": f"{cat}::{name}",
                "category": cat,
                "sensor": name,
                "value": float(val),
                "unit": unit,
                "fmt": fmt,
            })

        cpu = snap.get("cpu", {})
        add("CPU", "Total CPU Utilization", cpu.get("total_usage_pct"), "%")
        add("CPU", "Average Core Clock", cpu.get("avg_freq_mhz"), "MHz", "{:.0f}")
        add("CPU", "CPU Package Power (RAPL)", cpu.get("package_watts"), "W")
        for c in cpu.get("cores", []):
            cid = c.get("id", 0)
            add("CPU Clocks", f"Thread {cid} Clock", c.get("freq_mhz"), "MHz", "{:.0f}")
            add("CPU Load", f"Thread {cid} Usage", c.get("usage_pct"), "%")
            if c.get("temp_c") is not None:
                add("CPU Temps", f"Thread {cid} Temp", c.get("temp_c"), "°C", "{:.0f}")

        tune = snap.get("cpu_tuning", {})
        add("CPU Throttling", "Package Throttle Events", tune.get("package_throttle_count"), "events", "{:.0f}")
        add("CPU Throttling", "Core Throttle Events", tune.get("core_throttle_count"), "events", "{:.0f}")
        add("CPU Throttling", "Package Throttle Total Time", tune.get("package_throttle_ms"), "ms", "{:.0f}")

        fan = snap.get("fan", {})
        add("Cooling / EC", "Main Fan Speed", fan.get("fan_rpm"), "RPM", "{:.0f}")
        add("Cooling / EC", "Main Fan Duty Estimate", fan.get("fan_percent"), "%", "{:.0f}")
        add("Cooling / EC", "Fan Boost Slider", fan.get("boost_percent"), "%", "{:.0f}")

        gpu = snap.get("gpu", {})
        dgpu = gpu.get("dgpu", {})
        igpu = gpu.get("igpu", {})
        if dgpu.get("available"):
            add("NVIDIA dGPU", "GPU Core Temperature", dgpu.get("temp_c"), "°C", "{:.0f}")
            add("NVIDIA dGPU", "GPU Core Load", dgpu.get("util_pct"), "%", "{:.0f}")
            add("NVIDIA dGPU", "GPU Memory Controller Load", dgpu.get("mem_util_pct"), "%", "{:.0f}")
            add("NVIDIA dGPU", "GPU Graphics Clock", dgpu.get("clock_gfx_mhz"), "MHz", "{:.0f}")
            add("NVIDIA dGPU", "GPU Memory Clock", dgpu.get("clock_mem_mhz"), "MHz", "{:.0f}")
            add("NVIDIA dGPU", "GPU VRAM Used", dgpu.get("vram_used_mb"), "MiB", "{:.0f}")
        if igpu.get("available"):
            add("Intel iGPU", "iGPU Active Frequency", igpu.get("act_freq_mhz"), "MHz", "{:.0f}")

        mem = snap.get("memory", {})
        add("Memory", "Physical RAM Used", mem.get("used_gb"), "GB", "{:.2f}")
        add("Memory", "Physical RAM Usage", mem.get("used_pct"), "%")
        add("Memory", "Apps Allocation", mem.get("apps_gb"), "GB", "{:.2f}")
        add("Memory", "Cache & Buffers", mem.get("cached_gb"), "GB", "{:.2f}")
        add("Memory", f"{mem.get('swap_label', 'Swap')} Used", mem.get("swap_used_gb"), "GB", "{:.2f}")

        for s in snap.get("temperatures", {}).get("sensors", []):
            add("Temperatures", f"{s.get('category', 'Sensor')}: {s.get('label', 'Temp')}", s.get("temp_c"), "°C", "{:.0f}")

        for d in snap.get("storage", {}).get("disks", []):
            dev = d.get("device", "disk")
            add("Storage", f"/dev/{dev} Read Rate", d.get("read_mb_s"), "MB/s", "{:.2f}")
            add("Storage", f"/dev/{dev} Write Rate", d.get("write_mb_s"), "MB/s", "{:.2f}")
            if d.get("temp_c") is not None:
                add("Storage", f"/dev/{dev} Temperature", d.get("temp_c"), "°C", "{:.0f}")

        bat = snap.get("battery_details", {}).get("battery", {})
        if bat.get("present"):
            add("Battery & Power", "Battery Charge", bat.get("capacity_pct"), "%", "{:.0f}")
            add("Battery & Power", "Battery Voltage", bat.get("voltage_v"), "V", "{:.2f}")
            add("Battery & Power", "Battery Current", bat.get("current_a"), "A", "{:.2f}")
            add("Battery & Power", "Battery Power Rate", bat.get("power_w"), "W", "{:.2f}")
            add("Battery & Power", "Battery Health", bat.get("health_pct"), "%", "{:.1f}")

        for net in snap.get("network", []):
            if net.get("state") == "up" or net.get("rx_kbps", 0) > 0 or net.get("tx_kbps", 0) > 0:
                nname = net.get("name", "net")
                add("Network", f"{nname} Download (RX)", net.get("rx_kbps"), "KB/s", "{:.1f}")
                add("Network", f"{nname} Upload (TX)", net.get("tx_kbps"), "KB/s", "{:.1f}")

        return rows

    # =========================================================================
    # Combined Snapshot
    # =========================================================================

    def get_full_snapshot(self) -> Dict:
        cpu = self.get_cpu_telemetry()
        memory = self.get_memory_telemetry()
        storage = self.get_storage_telemetry()
        gpu = self.get_gpu_telemetry()
        temps = self.get_temperature_telemetry(gpu_temp=gpu["dgpu"]["temp_c"])
        power_kbd = self.get_power_and_kbd_telemetry()
        cpu_tuning = self.get_cpu_tuning_and_throttle()
        battery_details = self.get_battery_power_details()
        network = self.get_network_telemetry()
        return {
            "identity": self.get_system_identity(),
            "cpuz": self._cpuz_specs,
            "cpu": cpu,
            "cpu_tuning": cpu_tuning,
            "memory": memory,
            "storage": storage,
            "gpu": gpu,
            "temperatures": temps,
            "power_kbd": power_kbd,
            "battery_details": battery_details,
            "network": network,
        }


if __name__ == "__main__":
    import json
    t = SystemTelemetry()
    time.sleep(0.25)
    print(json.dumps(t.get_full_snapshot(), indent=2))
