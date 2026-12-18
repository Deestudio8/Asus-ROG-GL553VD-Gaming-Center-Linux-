# ASUS ROG Control Center for Bazzite / Fedora Linux

A native PySide6 **ASUS ROG Control Center** (inspired by ROG Gaming Center / Armoury Crate) built for the **ASUS ROG GL553VD** running **Bazzite Linux (KDE Plasma 6)** and compatible Fedora-based distributions.

---

> [!WARNING]
> **Disclaimer — AI-Generated ("Vibecoded") & Hardware Compatibility**
>
> - **Made with AI / Vibecoded:** This entire project was built iteratively with AI assistance. Review the scripts and source code before running privileged commands on your machine.
> - **Tested Hardware:** This has **only been tested on an ASUS ROG GL553VD** (running Bazzite Linux / KDE Plasma). **No other ASUS ROG laptop or device has been tested yet.**
> - **Hardware Risk:** Fan control writes directly to Embedded Controller (EC) memory addresses via `/proc/acpi/call` (`\_SB.PCI0.LPCB.EC0.WRAM`), and the GPU/CPU tuning tabs adjust NVML clock offsets and `sysfs` P-State controls. While those addresses match the GL553VD DSDT/EC layout, **different ROG models use different EC registers and HID protocols**—running ACPI EC writes on an untested laptop could cause erratic fan behavior or require a hard EC reset. Use at your own risk!

---

## Features

### 1. Dashboard Overview & Mini Overlay HUD
- **Live Circular Tachometer Gauges** for System Fan RPM (scaled to the GL553VD's ~5100 RPM ceiling), CPU Load/Temp, NVIDIA GPU Temp/Load, and RAM Usage.
- **60-Second Live History Line Chart** tracking Fan RPM, CPU, and GPU temperatures.
- **Quick Controls** directly on the dashboard for switching fan profiles and adjusting keyboard backlight brightness (`0–3`), plus AC/Battery power status in the sidebar.
- **Floating Mini Overlay HUD (`MiniOverlayHud`)**: Always-on-top translucent ROG performance strip for keeping an eye on temps/fan speed while gaming.

### 2. ACPI Embedded Controller (EC) Fan Control (`rog_fan_engine.py`, `rog_fan_daemon.py`)
Communicates directly with the GL553VD Embedded Controller via `/proc/acpi/call` (`\_SB.PCI0.LPCB.EC0.RRAM` and `\_SB.PCI0.LPCB.EC0.WRAM`):
- **Instant Fan Speed Overboost (`0% Auto` → `100% Turbo`)**: Modulates **both** the 8 temperature trip points (EC addresses `1335..1342`) and the 8 PWM duty-cycle registers (EC addresses `1352..1359`, factory table `[72, 98, 124, 144, 177, 214, 230, 230]`) simultaneously for ~1-second hardware response up to ~5100 RPM.
- **4 Quick Profiles**:
  - **Silent**: `[68, 73, 78, 82, 86, 90, 94, 98]` °C
  - **Balanced (Factory Default)**: `[60, 65, 67, 70, 73, 77, 81, 85]` °C
  - **Gaming / Performance**: `[45, 48, 52, 58, 64, 70, 76, 82]` °C
  - **Overboost / Turbo**: `[35, 35, 35, 35, 35, 35, 35, 35]` °C (`230/255` PWM across all tiers)
- **Custom 8-Level ACPI Thermal Curve**: Interactive bar chart (`CurveBarChart`) and 8 vertical sliders (`L1–L8`, `35°C–98°C`) written straight to the EC.
- **1-Click Fix Stuck 100% Fan Recovery**: Resolves the GL553VD "jet engine 100% fan lockup" by resetting EC speed register `236` (`0xEC`) to `0` (Auto), setting `asus` `hwmon/pwm1_enable` to `2`, restoring the factory PWM table, and reapplying the Balanced curve.
- **Persistence Across Reboots & Sleep/Resume**: Includes a background daemon (`rog_fan_daemon.py`) and systemd resume hook (`rog-fan-resume.service`) so the BIOS doesn't silently overwrite your custom curve after wake.

### 3. Secure Boot MOK & `acpi_call` Kernel Module Injection (`setup-acpi-call.sh`, `enroll-mok.sh`)
Immutable / atomic Fedora distributions like **Bazzite** do not ship the out-of-tree `acpi_call` kernel module, and **UEFI Secure Boot** + **SELinux** will block an unsigned or improperly labeled kernel module from loading. This repo bundles the upstream `acpi_call/` source and automates the full build, signing, MOK enrollment, SELinux labeling, and auto-rebuild pipeline:

1. **Out-of-Tree Build for the Active Kernel**: `setup-acpi-call.sh` copies `acpi_call/` into a temporary build directory and compiles `acpi_call.ko` against the running kernel (`$(uname -r)`), then installs it to `/usr/local/lib/modules/acpi_call.ko`.
2. **Local MOK Keypair Generation & Module Signing**: On first run, it generates a local RSA-2048 X.509 Machine Owner Keypair (`MOK.priv` and `MOK.der`, CN `ROG GL553VD Fan Control Key`) and signs `acpi_call.ko` with SHA-256 via the kernel's `scripts/sign-file` tool.
3. **One-Time UEFI MOK Enrollment (`enroll-mok.sh`)**: If Secure Boot rejects the module (`Key was rejected by service`), `enroll-mok.sh` runs `mokutil --import MOK.der` and walks you through the blue **MokManager** screen on your next reboot (`Enroll MOK` → `Continue` → `Yes` → enter temporary password → `Reboot`). Once enrolled, your firmware trusts modules signed with your local key without disabling Secure Boot.
4. **SELinux Context Persistence**: Configures persistent `modules_object_t` contexts via `semanage fcontext`, `restorecon`, and `chcon` for `/usr/local/lib/modules` and `/var/usrlocal/lib/modules` so systemd (`kmod_t`) is permitted to `insmod` the module at boot.
5. **Automatic Rebuild on Kernel Updates (`acpi-call-loader.service`)**: Installs a boot systemd unit running `setup-acpi-call.sh --boot`. Every boot, it compares `modinfo -F vermagic` against `$(uname -r)`—whenever Bazzite updates the kernel, it automatically recompiles, re-signs `acpi_call.ko` with your already-enrolled `MOK.priv`/`MOK.der`, loads `/proc/acpi/call` (`chmod 666`), and restores your saved fan curve/boost.
6. **Wake/Resume Persistence (`rog-fan-resume.service`)**: Re-applies `/proc/acpi/call` permissions and runs `rog_fan_cli.py restore` after suspend or hibernation.

### 4. ASUS ROG Aura Core RGB Keyboard (`rog_aura.py`, `rog_rgb_animator.py`, `rog_screen_helper.py`)
Communicates directly with the ASUS ITE 8910 / `0B05:1854` keyboard over `/dev/hidraw*` using 17-byte `HIDIOCSFEATURE` USB HID Feature Reports (`0x5A` handshake `"ASUS Tech.Inc."` and `0x5D 0xB3` / `0xB5` / `0xB4` mode/commit packets), plus `/sys/class/leds/asus::kbd_backlight/brightness`:
- **Interactive 4-Zone Keyboard Preview** and quick presets (*ROG Crimson*, *Cyber Cyan*, *Toxic Green*, *Sunset Gold*, *4-Zone ROG*, *Color Cycle*, *Stealth Off*).
- **Hardware Modes**: **Static Color**, **4-Zone Static**, **Breathing**, **4-Zone Breathing**, and **Color Cycle (Global)** with speed `1–10`.
- **Slow 4-Zone Thermal & Ambient Sync (`AuraSlowWorker`, ~2.5s step)**: Uses RAM-only zone writes (`apply_zones_live`, avoiding EEPROM flash wear) tuned to the GL553VD controller's commit rate:
  - **Live CPU / GPU Thermal Map** (Zones 1–2 mirror CPU temp, Zones 3–4 mirror GPU temp).
  - **Slow 4-Zone Screen Ambilight** using `rog_screen_helper.py` (Wayland **XDG Desktop Portal ScreenCast** + PipeWire + GStreamer with persistent `restore_token`).
  - **Slow 4-Zone Aurora Drift**.
- *(Also includes software RGB & PipeWire `parec` 14-band FFT audio-spectrum helpers in `rog_rgb_animator.py`.)*

### 5. Deep Hardware Telemetry, HWiNFO Sensors & CPU-Z / GPU-Z (`rog_telemetry.py`, `rog_advanced_pages.py`)
- **CPU & Cores**: Total and per-thread utilization, per-thread MHz frequencies, per-core temperatures, and active P-State governor.
- **Memory**: Physical RAM, Apps vs Cache breakdown, Swap / ZRAM usage.
- **Storage**: Per-disk Read/Write throughput (MB/s), NVMe/disk temperatures, and mounted volume capacity bars.
- **Multi-Sensor Temperatures**: Categorized thermal readout across CPU, GPU, NVMe, and ACPI zones with critical thresholds.
- **Battery & Power**: AC adapter state, battery percentage, charge/discharge status, and power draw telemetry.
- **HWiNFO Sensors, Hardware Bus & Net, and Processes & VRAM**: Detailed sensor table, PCI/USB/Network device explorer, and live process CPU/RAM/VRAM monitor.
- **CPU-Z / GPU-Z Specs**: CPUID family/model/stepping, microcode, virtualization & ISA instruction badges, L1/L2/L3 cache topology, mainboard/BIOS/chipset info, and dGPU/iGPU VBIOS, architecture, and Vulkan specs.

### 6. Safe NVIDIA NVML Overclocking & OpenCL Stress Tester (`rog_gpu_oc.py`, `rog_gpu_stress.py`)
- **NVML Safe Mode Overclocking**: Uses `libnvidia-ml.so.1` with strict mobile GPU clamps (Core `-150` to `+200 MHz`, Effective Memory `-400` to `+800 MHz`), quick presets (*Stock*, *Mild +75/+250*, *Gaming +120/+400*), **no voltage/VBIOS edits**, **never auto-applied on boot**, and a mandatory **15-second auto-revert safety timer** so unstable clocks automatically revert to stock if not confirmed.
- **OpenCL + VRAM Stress & Stability Test**: Compiles and runs OpenCL kernels directly on the NVIDIA CUDA platform via `libOpenCL.so.1` with three modes—**Combined (Core + 512MB VRAM)**, **Core Shader Burn Only**, and **VRAM Memory Integrity Verify** (deterministic pattern write + atomic error verification)—plus optional PRIME-offloaded 3D GLSL render window.

### 7. CPU Tuning, Game Auto-Profiles & Thermal Alerts (`rog_cpu_tune.py`, `rog_advanced_pages.py`)
- **CPU Performance Tuning (`pkexec`)**: Adjust `scaling_governor` (`performance` / `powersave`), Energy Performance Preference (`EPP`), Intel Turbo Boost toggle (`intel_pstate/no_turbo`), and `intel_pstate/max_perf_pct`, while monitoring hardware package thermal throttle events.
- **Game-Aware Auto-Profile Switcher**: Polls running processes every 4 seconds against user-defined rules to automatically switch fan profiles (and optional Aura actions) when a game launches, restoring the previous profile when it exits.
- **Thermal Warning & Throttling Alerts**: Configurable CPU/GPU alert temperature sliders and desktop tray notifications (with 60s cooldown) for high temps or active CPU throttling.

### 8. Permanent Bazzite Install, System Tray & KDE ROG Key (`rog_system_integration.py`, `install.sh`)
- **Permanent User Install**: Installs cleanly to `~/.local/share/rog-control-center` with an isolated `.venv` and `~/.local/bin/rog-control-center` / `~/.local/bin/rog-fan-cli` launchers (survives Bazzite OS image updates).
- **Single-Instance IPC & System Tray**: `--tray` starts minimized in the tray; `--toggle` brings up or hides the running instance immediately.
- **KDE Plasma 6 ROG Key Integration**: Automatically binds the physical ASUS ROG button (`XF86Launch3` / `Launch (4)`, `Launch (2)`, `Launch (1)`, plus `Meta+Shift+R` fallback) in `kglobalshortcutsrc` and provides an interactive **"Press ROG Key to Detect & Bind"** dialog.

---

## Installation on Bazzite / Fedora Linux

```bash
git clone https://github.com/Deestudio8/Asus-GL553VD-ROG-Control-Center.git
cd Asus-GL553VD-ROG-Control-Center
./install.sh
```

`install.sh` creates `.venv`, installs `PySide6`, installs the app permanently to `~/.local/share/rog-control-center`, registers the desktop entry/autostart tray launcher, and binds the ASUS ROG key in KDE Plasma.

Or run directly from the repository without installing:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python rog_fan_gui.py
```

### Setting Up ACPI Fan Control & Secure Boot MOK (Root Once)

To compile, sign, and enable `/proc/acpi/call` across reboots and kernel updates:

```bash
sudo ~/.local/share/rog-control-center/setup-acpi-call.sh
```

*(If running directly from the repo, run `sudo ./setup-acpi-call.sh`.)*

If **UEFI Secure Boot** blocks `acpi_call.ko` (`Key was rejected by service`), enroll the locally generated Machine Owner Key (MOK) once and reboot:

```bash
sudo ~/.local/share/rog-control-center/enroll-mok.sh
sudo reboot
```

On reboot, follow the blue **MokManager** prompt:
`Enroll MOK` → `Continue` → `Yes` → enter the temporary password you chose → `Reboot`.

> [!NOTE]
> **Security Note:** `setup-acpi-call.sh` generates `MOK.priv` and `MOK.der` locally on first run. `MOK.priv`, `MOK.der`, built `.ko` artifacts, and personal `config.json` files are excluded by `.gitignore` and should never be committed to version control.

### Uninstall

```bash
./uninstall.sh
```

---

## CLI Usage

If permanently installed, use `rog-fan-cli` directly (or `./.venv/bin/python rog_fan_cli.py` from the repo):

```bash
rog-fan-cli status                     # Live Fan RPM, CPU/GPU temps, Memory, Storage & ACPI status
rog-fan-cli telemetry                  # Detailed per-core, Memory, Storage, GPU, CPU-Z & thermal dump
rog-fan-cli profile balanced           # Apply preset: silent | balanced | performance | turbo | custom
rog-fan-cli boost 75                   # Instant Fan Boost (0..100%)
rog-fan-cli set-temps 45 50 55 60 65 70 75 80  # Write 8 custom ACPI temperature thresholds (°C)
rog-fan-cli get-temps                  # Read current 8 ACPI thresholds from EC
rog-fan-cli fix-fan                    # Reset stuck 100% fan state
rog-fan-cli restore                    # Restore saved fan profile/boost (used by systemd resume hook)
rog-fan-cli aura info                  # Inspect detected 0B05:1854 hidraw Aura device
rog-fan-cli aura static FF003C         # Set static Aura RGB color
rog-fan-cli aura zones FF003C FF6600 00D4FF 0055FF
rog-fan-cli aura breathing FF003C 000000 medium
rog-fan-cli aura cycle fast
rog-fan-cli aura brightness 3          # Set keyboard backlight brightness (0..3)
rog-fan-cli install                    # Install permanently to ~/.local
rog-fan-cli bind-rog-key               # Bind ROG key shortcut in KDE Plasma
rog-fan-cli uninstall                  # Remove permanent user install
```

---

## Project Structure

- `rog_fan_gui.py`: Main PySide6 GUI, Aura Core panel, system tray & single-instance IPC.
- `rog_widgets.py`: ROG dark stylesheet, circular gauges, history line charts, keyboard preview & dialogs.
- `rog_fan_engine.py`: ACPI EC fan controller (`1335..1342`, `1352..1359`, `236`) & config manager.
- `rog_fan_daemon.py`: Background fan profile persistence daemon.
- `rog_fan_cli.py`: Command-line interface for fan curves, telemetry, Aura RGB, and installation.
- `rog_telemetry.py`: Linux `sysfs` / `procfs` / `nvidia-smi` hardware & CPU-Z/GPU-Z telemetry collector.
- `rog_advanced_pages.py`: HWiNFO Sensors, Hardware Bus & Net, Processes & VRAM, Battery & Power, CPU Tuning & Alerts, Game Auto-Profile Watcher, and Mini Overlay HUD.
- `rog_cpu_tune.py`: Privileged (`pkexec`) CPU governor, EPP, Turbo Boost & `max_perf_pct` helper.
- `rog_gpu_oc.py`: Safe NVIDIA NVML clock offset helper with 15s auto-revert safety timer.
- `rog_gpu_stress.py`: OpenCL core/VRAM burn & deterministic memory verification worker (+ PRIME 3D GLSL window).
- `rog_aura.py`, `rog_rgb_animator.py`, `rog_screen_helper.py`: ASUS `0B05:1854` HID controller, audio/software RGB engine, and Wayland ScreenCast ambilight streamer.
- `rog_system_integration.py`, `install.sh`, `uninstall.sh`: Permanent Bazzite installation, desktop/autostart entries & KDE Plasma ROG key binding.
- `setup-acpi-call.sh`, `enroll-mok.sh`, `acpi_call/`: Bundled upstream `acpi_call` kernel module source with automatic build, MOK Secure Boot signing/enrollment, SELinux labeling, and systemd boot/resume services.

---

## License

- Application code: MIT License — see [LICENSE](LICENSE).
- Bundled `acpi_call/` kernel module source: GNU GPL — see [`acpi_call/LICENSE`](acpi_call/LICENSE).
