#!/usr/bin/env python3
"""
ASUS ROG Control Center - Audio-Reactive Spectrum & Software RGB Animation Engine
- Zero-dependency PipeWire/PulseAudio monitor capture via `parec` + 14-band Goertzel analyzer
- Software 4-zone animation engine & Screen Ambilight streamer for ASUS Aura Core
"""

import array
import base64
import colorsys
import json
import math
import os
import random
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from rog_aura import parse_hex_color, rgb_to_hex


SAMPLE_RATE = 22050
CHUNK_SAMPLES = 256
CHUNK_BYTES = CHUNK_SAMPLES * 2  # s16le mono (~11.6 ms per read)
WIN_SAMPLES = 512  # 23.2 ms 512-pt radix-2 FFT window (43 Hz bin resolution, 2x overlap)
BAND_FREQS = [60, 100, 160, 240, 360, 520, 760, 1100, 1600, 2300, 3300, 4600, 6400, 8800]
BAND_WEIGHTS = [1.0 + (i ** 1.15) * 0.28 for i in range(len(BAND_FREQS))]

# Continuous contiguous FFT bin ranges [start, end) across 43..10500 Hz (zero frequency blind spots)
_BAND_BINS: List[Tuple[int, int]] = [
    (1, 3),      # 43 - 129 Hz (sub-bass)
    (2, 4),      # 86 - 172 Hz (bass punch)
    (4, 6),      # 172 - 258 Hz (low)
    (5, 8),      # 215 - 344 Hz (warmth)
    (8, 11),     # 344 - 473 Hz (low-mid)
    (11, 16),    # 473 - 689 Hz (mid)
    (16, 22),    # 689 - 947 Hz (vocals)
    (22, 31),    # 947 - 1.33 kHz (upper mid)
    (31, 44),    # 1.33 - 1.89 kHz (presence)
    (44, 62),    # 1.89 - 2.67 kHz (clarity)
    (62, 87),    # 2.67 - 3.75 kHz (treble 1)
    (87, 124),   # 3.75 - 5.34 kHz (treble 2)
    (124, 175),  # 5.34 - 7.53 kHz (brilliance)
    (175, 245),  # 7.53 - 10.55 kHz (air/hi-hat)
]

# Precompute 512-point Hann window and radix-2 Cooley-Tukey FFT tables
_WIN_N = WIN_SAMPLES
_FFT_BITS = _WIN_N.bit_length() - 1
_FFT_HANN = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (_WIN_N - 1))) for i in range(_WIN_N)]
_FFT_REV = [int(f"{i:0{_FFT_BITS}b}"[::-1], 2) for i in range(_WIN_N)]
_FFT_STAGES = []
_m = 2
while _m <= _WIN_N:
    _half = _m // 2
    _FFT_STAGES.append((
        _m,
        _half,
        [math.cos(-2.0 * math.pi * k / _m) for k in range(_half)],
        [math.sin(-2.0 * math.pi * k / _m) for k in range(_half)],
    ))
    _m <<= 1

class BeatOnsetTracker:
    """Spectral-flux + sub-bass onset detector with adaptive threshold and 150 ms beat lock."""

    def __init__(self):
        self._prev_bands: List[float] = [0.0] * 14
        self._slow_bass: float = 0.0
        self._mean_score: float = 0.04
        self._prev_score: float = 0.0
        self._last_beat_t: float = 0.0
        self._env: float = 0.0

    def update(self, norm_bands: List[float], now: Optional[float] = None) -> float:
        t_now = time.monotonic() if now is None else now
        flux = 0.0
        for i in range(min(14, len(norm_bands))):
            diff = norm_bands[i] - self._prev_bands[i]
            if diff > 0.0:
                flux += diff * _BEAT_FLUX_W[i]
            self._prev_bands[i] = norm_bands[i]

        bass_now = (norm_bands[0] + norm_bands[1] + norm_bands[2]) / 3.0 if len(norm_bands) >= 3 else 0.0
        self._slow_bass = self._slow_bass * 0.90 + bass_now * 0.10
        bass_jump = max(0.0, bass_now - self._slow_bass)

        score = flux * 0.35 + bass_jump * 1.55
        thresh = max(0.11, self._mean_score * 1.55 + 0.06)
        self._mean_score = self._mean_score * 0.89 + score * 0.11

        self._env *= 0.80
        if score > thresh and score > self._prev_score and (t_now - self._last_beat_t) >= 0.15:
            self._last_beat_t = t_now
            self._env = max(self._env, min(1.0, 0.58 + score * 0.85))
        self._prev_score = score
        return self._env


class AudioSpectrumWorker(QThread):
    """Streams default PipeWire sink monitor via parec and emits smoothed 14-band spectrum."""

    spectrum_ready = Signal(list, float, float)  # (bands_14, rms, beat_strength)
    error_signal = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True
        self._proc: Optional[subprocess.Popen] = None

    def stop(self):
        self._running = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self.wait(1500)

    def run(self):
        cmd = [
            "parec",
            "--device=@DEFAULT_MONITOR@",
            "--latency-msec=18",
            "--raw",
            "--format=s16le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
        ]
        smooth_bands = [0.0] * 14
        smooth_rms = 0.0
        agc_peak = 0.12
        beat_tracker = BeatOnsetTracker()
        ring = [0.0] * WIN_SAMPLES
        tick = 0

        try:
            while self._running:
                if self._proc is None or self._proc.poll() is not None:
                    try:
                        self._proc = subprocess.Popen(
                            cmd,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                        )
                    except Exception as e:
                        self.error_signal.emit(f"Audio capture failed to start: {e}")
                        return

                while self._running and self._proc and self._proc.stdout:
                    raw = self._proc.stdout.read(CHUNK_BYTES)
                    if not raw:
                        break
                    if len(raw) < CHUNK_BYTES:
                        continue

                    chunk_arr = array.array("h")
                    chunk_arr.frombytes(raw[:CHUNK_BYTES])
                    # Slide 512-sample ring buffer cleanly with latest 256 samples (~11.6ms)
                    ring = ring[CHUNK_SAMPLES:] + [s / 32768.0 for s in chunk_arr]

                    tick += 1
                    # Analyze & emit every 2nd chunk (~43 Hz) using full 23.2ms Hann FFT window
                    if tick % 2 != 0:
                        continue

                    raw_bands, raw_rms = analyze_pcm_window(ring)
                    weighted_bands = [raw_bands[i] * BAND_WEIGHTS[i] for i in range(14)]

                    # Musical slow-breathing AGC computed on weighted bands so loud bass doesn't crush mids/treble
                    frame_peak = max(weighted_bands) if weighted_bands else 0.0
                    if frame_peak > agc_peak:
                        agc_peak = agc_peak * 0.88 + frame_peak * 0.12
                    else:
                        agc_peak = max(0.08, agc_peak * 0.994)

                    # Normalize + perceptual gamma + noise gate
                    norm_bands: List[float] = []
                    denom = max(0.06, agc_peak)
                    for w_val in weighted_bands:
                        if w_val < 0.008:
                            norm_bands.append(0.0)
                            continue
                        ratio = max(0.0, w_val / denom)
                        norm = min(1.0, ratio ** 0.68)
                        norm_bands.append(0.0 if norm < 0.04 else norm)

                    # 3-tap spatial smoothing across neighboring frequency bands for liquid wave cohesion
                    spatial_bands = [0.0] * 14
                    for i in range(14):
                        if i == 0:
                            spatial_bands[i] = norm_bands[0] * 0.78 + norm_bands[1] * 0.22
                        elif i == 13:
                            spatial_bands[i] = norm_bands[12] * 0.22 + norm_bands[13] * 0.78
                        else:
                            spatial_bands[i] = (
                                norm_bands[i - 1] * 0.20
                                + norm_bands[i] * 0.60
                                + norm_bands[i + 1] * 0.20
                            )

                    # Calm, musical attack/decay envelope (no sudden single-frame strobe spikes)
                    for i in range(14):
                        target = spatial_bands[i]
                        if target >= smooth_bands[i]:
                            smooth_bands[i] = smooth_bands[i] * 0.72 + target * 0.28
                        else:
                            smooth_bands[i] = smooth_bands[i] * 0.89 + target * 0.11

                    # Rhythm-game spectral-flux + sub-bass beat onset detection
                    beat_env = beat_tracker.update(norm_bands)

                    raw_norm_rms = min(1.0, (raw_rms * 3.1) / max(0.12, agc_peak * 1.3))
                    if raw_norm_rms < 0.02:
                        raw_norm_rms = 0.0
                    if raw_norm_rms >= smooth_rms:
                        smooth_rms = smooth_rms * 0.68 + raw_norm_rms * 0.32
                    else:
                        smooth_rms = smooth_rms * 0.88 + raw_norm_rms * 0.12

                    self.spectrum_ready.emit(list(smooth_bands), smooth_rms, beat_env)

                if self._running:
                    if self._proc and self._proc.poll() is None:
                        try:
                            self._proc.terminate()
                        except Exception:
                            pass
                    self._proc = None
                    time.sleep(0.5)
        except Exception as e:
            if self._running:
                self.error_signal.emit(str(e))
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass


def _hsv_rgb(h: float, s: float = 1.0, v: float = 1.0) -> Tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return int(r * 255), int(g * 255), int(b * 255)


def _lerp_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] * (1.0 - t) + c2[0] * t),
        int(c1[1] * (1.0 - t) + c2[1] * t),
        int(c1[2] * (1.0 - t) + c2[2] * t),
    )


def compute_aura_frame(
    mode: str,
    phase: float,
    state: Dict,
    audio_bands: Optional[List[float]] = None,
    cpu_temp: int = 55,
    gpu_temp: int = 50,
) -> List[Tuple[int, int, int]]:
    """Computes 4 (r, g, b) tuples for ASUS Aura Core software animations."""
    c1 = parse_hex_color(state.get("color1", "#FF003C"))
    c2 = parse_hex_color(state.get("color2", "#00D4FF"))
    zones = [parse_hex_color(z) for z in state.get("zones", ["#FF003C", "#FF5500", "#00D4FF", "#0066FF"])[:4]]
    while len(zones) < 4:
        zones.append(c1)

    direction = state.get("direction", "right")
    dir_sign = 1.0 if direction == "right" else -1.0

    if mode == "sw_breathing":
        t = 0.5 + 0.5 * math.sin(phase)
        col = _lerp_rgb(c2, c1, t)
        return [col, col, col, col]

    if mode == "sw_4zone_breathing":
        out = []
        for idx in range(4):
            t = 0.12 + 0.88 * (0.5 + 0.5 * math.sin(phase - idx * 0.65 * dir_sign))
            zc = zones[idx]
            out.append((int(zc[0] * t), int(zc[1] * t), int(zc[2] * t)))
        return out

    if mode == "sw_wave":
        out = []
        for idx in range(4):
            hue = (phase * 0.16 * (-dir_sign) + idx * 0.18) % 1.0
            out.append(_hsv_rgb(hue, 1.0, 1.0))
        return out

    if mode == "sw_scanner":
        # Sweeps 0 -> 3 -> 0 smoothly
        pos = 1.5 + 1.5 * math.sin(phase * 0.85)
        out = []
        for idx in range(4):
            d = abs(idx - pos)
            intensity = max(0.06, 1.0 - d * 0.72)
            out.append(_lerp_rgb((int(c2[0] * 0.18), int(c2[1] * 0.18), int(c2[2] * 0.18)), c1, intensity))
        return out

    if mode == "sw_fire":
        out = []
        for idx in range(4):
            flicker = 0.55 + 0.45 * math.sin(phase * 2.3 + idx * 1.7) * math.cos(phase * 1.3 - idx)
            flicker = max(0.2, min(1.0, flicker + random.uniform(-0.08, 0.08)))
            hot = (255, int(70 + 130 * flicker), 0)
            out.append((int(hot[0] * flicker), int(hot[1] * flicker), 0))
        return out

    if mode == "sw_police":
        flip = int(phase * 1.6) % 2 == 0
        red = (255, 0, 35)
        blue = (0, 110, 255)
        return [red, red, blue, blue] if flip else [blue, blue, red, red]

    if mode == "sw_thermal":
        peak_t = max(cpu_temp, gpu_temp)
        # Map 40C..88C -> 0.0..1.0
        ratio = max(0.0, min(1.0, (peak_t - 40.0) / 48.0))
        if ratio < 0.5:
            col = _lerp_rgb((0, 210, 255), (255, 170, 0), ratio * 2.0)
        else:
            col = _lerp_rgb((255, 170, 0), (255, 0, 40), (ratio - 0.5) * 2.0)
        if peak_t >= 85:
            pulse = 0.55 + 0.45 * math.sin(phase * 2.5)
            col = (int(col[0] * pulse), int(col[1] * pulse), int(col[2] * pulse))
        return [col, col, col, col]

    if mode == "sw_music_eq":
        b = audio_bands or [0.0] * 14
        z_energies = [
            max(b[0], b[1], b[2]),
            max(b[3], b[4], b[5]),
            max(b[6], b[7], b[8], b[9]),
            max(b[10], b[11], b[12], b[13]),
        ]
        out = []
        for idx, e in enumerate(z_energies):
            lvl = max(0.08, min(1.0, e * 1.25))
            base = zones[idx]
            out.append((int(base[0] * lvl), int(base[1] * lvl), int(base[2] * lvl)))
        return out

    return zones


def _boost_screen_rgb(r: int, g: int, b: int) -> Tuple[int, int, int]:
    """Enhances color vibrance so desktop/movie tones pop nicely on LED keys."""
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if v < 0.04:
        return (0, 0, 0)
    s = min(1.0, s * 1.35) if s > 0.05 else s
    v = min(1.0, max(v, v ** 0.88))
    rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
    return int(rr * 255), int(gg * 255), int(bb * 255)


class ScreenAmbientWorker(QThread):
    """Runs rog_screen_helper.py under /usr/bin/python3 to stream XDG ScreenCast frames."""

    frame_ready = Signal(bytes)
    token_ready = Signal(str)
    status_ready = Signal(str)
    error_signal = Signal(str)

    def __init__(self, restore_token: str = "", parent=None):
        super().__init__(parent)
        self._restore_token = restore_token or ""
        self._running = True
        self._proc: Optional[subprocess.Popen] = None

    def stop(self):
        self._running = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self.wait(2000)

    def run(self):
        helper_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rog_screen_helper.py")
        cmd = ["/usr/bin/python3", "-u", helper_path]
        if self._restore_token:
            cmd.extend(["--token", self._restore_token])
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except Exception as e:
            self.error_signal.emit(f"Screen capture helper failed to start: {e}")
            return

        try:
            while self._running and self._proc and self._proc.stdout:
                line = self._proc.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if "rgb" in msg:
                    try:
                        raw = base64.b64decode(msg["rgb"])
                        self.frame_ready.emit(raw)
                    except Exception:
                        pass
                elif "token" in msg:
                    self.token_ready.emit(str(msg["token"]))
                elif "status" in msg:
                    self.status_ready.emit(str(msg["status"]))
                elif "error" in msg and self._running:
                    self.error_signal.emit(str(msg["error"]))
                    break
        except Exception as e:
            if self._running:
                self.error_signal.emit(str(e))
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
