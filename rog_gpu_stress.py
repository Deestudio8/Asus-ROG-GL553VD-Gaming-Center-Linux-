#!/usr/bin/env python3
"""
ASUS ROG Control Center - NVIDIA GPU Stress & Stability Test Engine
Uses OpenCL (libOpenCL.so.1 -> NVIDIA CUDA platform) to directly stress
the discrete NVIDIA GPU's shader/ALU cores and VRAM with deterministic error
checking, plus an optional PRIME-offloaded 3D GLSL render window.
"""

import os
import sys
import time
import ctypes
import argparse
import threading
from typing import Callable, Dict, Optional, Tuple


# OpenCL Constants
CL_DEVICE_TYPE_GPU = 1 << 2
CL_PLATFORM_NAME = 0x0902
CL_DEVICE_NAME = 0x102B
CL_DEVICE_GLOBAL_MEM_SIZE = 0x101F
CL_MEM_READ_WRITE = 1 << 0

KERNEL_SRC = r"""
__kernel void gpu_stress_core(__global float* buf, const uint n, const uint iters, const float seed) {
    uint gid = get_global_id(0);
    if (gid >= n) return;

    float x = seed + (float)(gid & 255) * 0.001953125f;
    float y = 1.000123f + (float)(gid & 63) * 0.0009765625f;
    float z = 0.70710678f;

    for (uint i = 0; i < iters; ++i) {
        x = fma(x, 0.999987f, sin(y) * 0.00015f);
        y = fma(y, 0.999991f, cos(x) * 0.00015f);
        z = fma(z, 0.999993f, sqrt(fabs(x * y) + 1.0f) * 0.0001f);
    }
    buf[gid] = x + y + z;
}

__kernel void gpu_stress_vram(__global uint* buf, const uint n, const uint pattern, const uint pass_idx) {
    uint gid = get_global_id(0);
    if (gid >= n) return;
    uint val = (gid * 2654435761u) ^ pattern ^ (pass_idx * 0x9E3779B9u);
    buf[gid] = val;
}

__kernel void gpu_verify_vram(__global const uint* buf, __global uint* err_count, const uint n, const uint pattern, const uint pass_idx) {
    uint gid = get_global_id(0);
    if (gid >= n) return;
    uint expected = (gid * 2654435761u) ^ pattern ^ (pass_idx * 0x9E3779B9u);
    if (buf[gid] != expected) {
        atomic_inc(err_count);
    }
}
"""


def _bind_opencl():
    cl = ctypes.CDLL("libOpenCL.so.1")
    c_vp = ctypes.c_void_p
    c_int = ctypes.c_int
    c_uint = ctypes.c_uint
    c_sz = ctypes.c_size_t
    c_ull = ctypes.c_ulonglong

    cl.clGetPlatformIDs.argtypes = [c_uint, ctypes.POINTER(c_vp), ctypes.POINTER(c_uint)]
    cl.clGetPlatformIDs.restype = c_int

    cl.clGetPlatformInfo.argtypes = [c_vp, c_uint, c_sz, c_vp, ctypes.POINTER(c_sz)]
    cl.clGetPlatformInfo.restype = c_int

    cl.clGetDeviceIDs.argtypes = [c_vp, c_ull, c_uint, ctypes.POINTER(c_vp), ctypes.POINTER(c_uint)]
    cl.clGetDeviceIDs.restype = c_int

    cl.clGetDeviceInfo.argtypes = [c_vp, c_uint, c_sz, c_vp, ctypes.POINTER(c_sz)]
    cl.clGetDeviceInfo.restype = c_int

    cl.clCreateContext.argtypes = [c_vp, c_uint, ctypes.POINTER(c_vp), c_vp, c_vp, ctypes.POINTER(c_int)]
    cl.clCreateContext.restype = c_vp

    cl.clReleaseContext.argtypes = [c_vp]
    cl.clReleaseContext.restype = c_int

    cl.clCreateCommandQueue.argtypes = [c_vp, c_vp, c_ull, ctypes.POINTER(c_int)]
    cl.clCreateCommandQueue.restype = c_vp

    cl.clReleaseCommandQueue.argtypes = [c_vp]
    cl.clReleaseCommandQueue.restype = c_int

    cl.clCreateProgramWithSource.argtypes = [c_vp, c_uint, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(c_sz), ctypes.POINTER(c_int)]
    cl.clCreateProgramWithSource.restype = c_vp

    cl.clBuildProgram.argtypes = [c_vp, c_uint, ctypes.POINTER(c_vp), ctypes.c_char_p, c_vp, c_vp]
    cl.clBuildProgram.restype = c_int

    cl.clReleaseProgram.argtypes = [c_vp]
    cl.clReleaseProgram.restype = c_int

    cl.clCreateKernel.argtypes = [c_vp, ctypes.c_char_p, ctypes.POINTER(c_int)]
    cl.clCreateKernel.restype = c_vp

    cl.clReleaseKernel.argtypes = [c_vp]
    cl.clReleaseKernel.restype = c_int

    cl.clSetKernelArg.argtypes = [c_vp, c_uint, c_sz, c_vp]
    cl.clSetKernelArg.restype = c_int

    cl.clCreateBuffer.argtypes = [c_vp, c_ull, c_sz, c_vp, ctypes.POINTER(c_int)]
    cl.clCreateBuffer.restype = c_vp

    cl.clReleaseMemObject.argtypes = [c_vp]
    cl.clReleaseMemObject.restype = c_int

    cl.clEnqueueNDRangeKernel.argtypes = [
        c_vp, c_vp, c_uint, ctypes.POINTER(c_sz), ctypes.POINTER(c_sz),
        ctypes.POINTER(c_sz), c_uint, ctypes.POINTER(c_vp), ctypes.POINTER(c_vp)
    ]
    cl.clEnqueueNDRangeKernel.restype = c_int

    cl.clEnqueueReadBuffer.argtypes = [
        c_vp, c_vp, c_uint, c_sz, c_sz, c_vp, c_uint, ctypes.POINTER(c_vp), ctypes.POINTER(c_vp)
    ]
    cl.clEnqueueReadBuffer.restype = c_int

    cl.clEnqueueWriteBuffer.argtypes = [
        c_vp, c_vp, c_uint, c_sz, c_sz, c_vp, c_uint, ctypes.POINTER(c_vp), ctypes.POINTER(c_vp)
    ]
    cl.clEnqueueWriteBuffer.restype = c_int

    cl.clFinish.argtypes = [c_vp]
    cl.clFinish.restype = c_int
    return cl


def find_nvidia_opencl_device() -> Tuple[object, ctypes.c_void_p, ctypes.c_void_p, str, int]:
    """Finds the NVIDIA CUDA OpenCL GPU device."""
    cl = _bind_opencl()
    n_plat = ctypes.c_uint(0)
    if cl.clGetPlatformIDs(0, None, ctypes.byref(n_plat)) != 0 or n_plat.value == 0:
        raise RuntimeError("No OpenCL platforms found.")

    plats = (ctypes.c_void_p * n_plat.value)()
    cl.clGetPlatformIDs(n_plat, plats, None)

    chosen_plat = None
    chosen_dev = None
    chosen_name = ""
    chosen_mem = 0

    for i in range(n_plat.value):
        pbuf = ctypes.create_string_buffer(256)
        cl.clGetPlatformInfo(plats[i], CL_PLATFORM_NAME, 256, pbuf, None)
        pname = pbuf.value.decode("utf-8", errors="replace")

        n_dev = ctypes.c_uint(0)
        if cl.clGetDeviceIDs(plats[i], CL_DEVICE_TYPE_GPU, 0, None, ctypes.byref(n_dev)) != 0 or n_dev.value == 0:
            continue
        devs = (ctypes.c_void_p * n_dev.value)()
        cl.clGetDeviceIDs(plats[i], CL_DEVICE_TYPE_GPU, n_dev, devs, None)

        for d_idx in range(n_dev.value):
            dbuf = ctypes.create_string_buffer(256)
            cl.clGetDeviceInfo(devs[d_idx], CL_DEVICE_NAME, 256, dbuf, None)
            dname = dbuf.value.decode("utf-8", errors="replace")
            gmem = ctypes.c_ulonglong(0)
            cl.clGetDeviceInfo(devs[d_idx], CL_DEVICE_GLOBAL_MEM_SIZE, ctypes.sizeof(gmem), ctypes.byref(gmem), None)

            if "nvidia" in pname.lower() or "nvidia" in dname.lower() or chosen_dev is None:
                chosen_plat = plats[i]
                chosen_dev = devs[d_idx]
                chosen_name = dname
                chosen_mem = gmem.value
                if "nvidia" in pname.lower() or "nvidia" in dname.lower():
                    return cl, chosen_plat, chosen_dev, chosen_name, chosen_mem

    if chosen_dev is None:
        raise RuntimeError("No OpenCL GPU device available.")
    return cl, chosen_plat, chosen_dev, chosen_name, chosen_mem


class OpenClGpuStressRunner:
    """Runs controlled GPU core / VRAM stress with verification and thermal cutoff."""

    def __init__(
        self,
        mode: str = "combined",
        duration_s: int = 60,
        max_temp_c: int = 88,
        on_progress: Optional[Callable[[Dict], None]] = None,
    ):
        self.mode = mode  # 'core', 'vram', 'combined'
        self.duration_s = duration_s  # 0 = continuous
        self.max_temp_c = max_temp_c
        self.on_progress = on_progress
        self._stop_event = threading.Event()
        self._current_temp_c = 0

    def update_live_temp(self, temp_c: int):
        self._current_temp_c = temp_c

    def stop(self):
        self._stop_event.set()

    def run(self) -> Dict:
        cl, _plat, dev, dev_name, total_mem = find_nvidia_opencl_device()
        err = ctypes.c_int(0)
        dev_arr = (ctypes.c_void_p * 1)(dev)
        ctx = cl.clCreateContext(None, 1, dev_arr, None, None, ctypes.byref(err))
        if not ctx or err.value != 0:
            raise RuntimeError(f"clCreateContext failed ({err.value})")

        queue = cl.clCreateCommandQueue(ctx, dev, 0, ctypes.byref(err))
        if not queue or err.value != 0:
            cl.clReleaseContext(ctx)
            raise RuntimeError(f"clCreateCommandQueue failed ({err.value})")

        src_bytes = KERNEL_SRC.encode("utf-8")
        src_ptr = ctypes.c_char_p(src_bytes)
        src_len = ctypes.c_size_t(len(src_bytes))
        prog = cl.clCreateProgramWithSource(ctx, 1, ctypes.byref(src_ptr), ctypes.byref(src_len), ctypes.byref(err))
        if not prog or err.value != 0:
            cl.clReleaseCommandQueue(queue)
            cl.clReleaseContext(ctx)
            raise RuntimeError(f"clCreateProgramWithSource failed ({err.value})")

        rc_build = cl.clBuildProgram(prog, 1, dev_arr, b"-cl-mad-enable", None, None)
        if rc_build != 0:
            cl.clReleaseProgram(prog)
            cl.clReleaseCommandQueue(queue)
            cl.clReleaseContext(ctx)
            raise RuntimeError(f"clBuildProgram failed ({rc_build})")

        k_core = cl.clCreateKernel(prog, b"gpu_stress_core", ctypes.byref(err))
        k_vram = cl.clCreateKernel(prog, b"gpu_stress_vram", ctypes.byref(err))
        k_verify = cl.clCreateKernel(prog, b"gpu_verify_vram", ctypes.byref(err))

        # Core buffer: 4M floats (~16 MiB); VRAM buffer: up to 512 MiB (or 25% of VRAM)
        core_elems = 4 * 1024 * 1024
        core_bytes = core_elems * 4
        vram_bytes = min(512 * 1024 * 1024, max(64 * 1024 * 1024, int(total_mem // 6)))
        vram_elems = vram_bytes // 4

        buf_core = cl.clCreateBuffer(ctx, CL_MEM_READ_WRITE, core_bytes, None, ctypes.byref(err))
        buf_vram = cl.clCreateBuffer(ctx, CL_MEM_READ_WRITE, vram_bytes, None, ctypes.byref(err))
        buf_err = cl.clCreateBuffer(ctx, CL_MEM_READ_WRITE, 4, None, ctypes.byref(err))

        start_t = time.monotonic()
        end_t = (start_t + self.duration_s) if self.duration_s > 0 else float("inf")

        iterations = 0
        total_errors = 0
        stop_reason = "completed"
        last_report = start_t
        iters_per_dispatch = 1800
        # ~10 FLOPs per inner loop step * iters_per_dispatch * core_elems
        flops_per_core_pass = float(core_elems) * float(iters_per_dispatch) * 12.0

        g_core = ctypes.c_size_t(core_elems)
        g_vram = ctypes.c_size_t(vram_elems)
        l_size = ctypes.c_size_t(256)
        zero_uint = ctypes.c_uint(0)

        vp_sz = ctypes.sizeof(ctypes.c_void_p)
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                if now >= end_t:
                    stop_reason = "completed"
                    break
                if self._current_temp_c >= self.max_temp_c and self.max_temp_c > 0:
                    stop_reason = f"thermal_limit ({self._current_temp_c}°C >= {self.max_temp_c}°C)"
                    break

                # 1. Core Compute Stress
                if self.mode in ("core", "combined"):
                    n_arg = ctypes.c_uint(core_elems)
                    it_arg = ctypes.c_uint(iters_per_dispatch)
                    seed_arg = ctypes.c_float(1.0 + (iterations % 17) * 0.01)
                    arg_core = ctypes.c_void_p(buf_core)
                    cl.clSetKernelArg(k_core, 0, vp_sz, ctypes.byref(arg_core))
                    cl.clSetKernelArg(k_core, 1, ctypes.sizeof(n_arg), ctypes.byref(n_arg))
                    cl.clSetKernelArg(k_core, 2, ctypes.sizeof(it_arg), ctypes.byref(it_arg))
                    cl.clSetKernelArg(k_core, 3, ctypes.sizeof(seed_arg), ctypes.byref(seed_arg))
                    cl.clEnqueueNDRangeKernel(queue, k_core, 1, None, ctypes.byref(g_core), ctypes.byref(l_size), 0, None, None)

                # 2. VRAM Write + Verify Pass
                if self.mode in ("vram", "combined"):
                    nv_arg = ctypes.c_uint(vram_elems)
                    pat_arg = ctypes.c_uint(0xA5A55A5A)
                    pass_arg = ctypes.c_uint(iterations)
                    arg_vram = ctypes.c_void_p(buf_vram)
                    arg_err = ctypes.c_void_p(buf_err)

                    cl.clEnqueueWriteBuffer(queue, buf_err, 1, 0, 4, ctypes.byref(zero_uint), 0, None, None)

                    cl.clSetKernelArg(k_vram, 0, vp_sz, ctypes.byref(arg_vram))
                    cl.clSetKernelArg(k_vram, 1, ctypes.sizeof(nv_arg), ctypes.byref(nv_arg))
                    cl.clSetKernelArg(k_vram, 2, ctypes.sizeof(pat_arg), ctypes.byref(pat_arg))
                    cl.clSetKernelArg(k_vram, 3, ctypes.sizeof(pass_arg), ctypes.byref(pass_arg))
                    cl.clEnqueueNDRangeKernel(queue, k_vram, 1, None, ctypes.byref(g_vram), ctypes.byref(l_size), 0, None, None)

                    cl.clSetKernelArg(k_verify, 0, vp_sz, ctypes.byref(arg_vram))
                    cl.clSetKernelArg(k_verify, 1, vp_sz, ctypes.byref(arg_err))
                    cl.clSetKernelArg(k_verify, 2, ctypes.sizeof(nv_arg), ctypes.byref(nv_arg))
                    cl.clSetKernelArg(k_verify, 3, ctypes.sizeof(pat_arg), ctypes.byref(pat_arg))
                    cl.clSetKernelArg(k_verify, 4, ctypes.sizeof(pass_arg), ctypes.byref(pass_arg))
                    cl.clEnqueueNDRangeKernel(queue, k_verify, 1, None, ctypes.byref(g_vram), ctypes.byref(l_size), 0, None, None)

                    err_host = ctypes.c_uint(0)
                    cl.clEnqueueReadBuffer(queue, buf_err, 1, 0, 4, ctypes.byref(err_host), 0, None, None)
                    total_errors += err_host.value
                else:
                    cl.clFinish(queue)

                iterations += 1
                now2 = time.monotonic()
                if self.on_progress and (now2 - last_report >= 0.4):
                    elapsed = max(0.01, now2 - start_t)
                    gflops = ((iterations * flops_per_core_pass) / elapsed / 1e9) if self.mode in ("core", "combined") else 0.0
                    self.on_progress({
                        "device": dev_name,
                        "mode": self.mode,
                        "elapsed_s": round(elapsed, 1),
                        "duration_s": self.duration_s,
                        "iterations": iterations,
                        "errors": total_errors,
                        "gflops": round(gflops, 1),
                        "vram_tested_mb": vram_bytes // (1024 * 1024),
                    })
                    last_report = now2

            if self._stop_event.is_set() and stop_reason == "completed":
                stop_reason = "stopped_by_user"
        finally:
            cl.clFinish(queue)
            for m in (buf_core, buf_vram, buf_err):
                if m:
                    cl.clReleaseMemObject(m)
            for k in (k_core, k_vram, k_verify):
                if k:
                    cl.clReleaseKernel(k)
            cl.clReleaseProgram(prog)
            cl.clReleaseCommandQueue(queue)
            cl.clReleaseContext(ctx)

        elapsed = max(0.01, time.monotonic() - start_t)
        gflops = ((iterations * flops_per_core_pass) / elapsed / 1e9) if self.mode in ("core", "combined") else 0.0
        return {
            "device": dev_name,
            "mode": self.mode,
            "elapsed_s": round(elapsed, 1),
            "iterations": iterations,
            "errors": total_errors,
            "gflops": round(gflops, 1),
            "vram_tested_mb": vram_bytes // (1024 * 1024),
            "stop_reason": stop_reason,
        }


def launch_3d_shader_window():
    """Standalone PRIME-offloaded 3D GLSL procedural stress window."""
    from PySide6.QtWidgets import QApplication
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    from PySide6.QtOpenGL import QOpenGLShaderProgram, QOpenGLShader
    from PySide6.QtCore import QTimer

    VERT_SRC = """
    attribute vec2 pos;
    varying vec2 uv;
    void main() {
        uv = pos;
        gl_Position = vec4(pos, 0.0, 1.0);
    }
    """

    FRAG_SRC = """
    varying vec2 uv;
    uniform float u_time;
    uniform vec2 u_res;
    void main() {
        vec2 p = (gl_FragCoord.xy - 0.5 * u_res) / u_res.y;
        float t = u_time;
        vec3 ro = vec3(0.0, 0.0, -3.2);
        vec3 rd = normalize(vec3(p, 1.4));
        float dist = 0.0;
        vec3 col = vec3(0.03, 0.04, 0.07);
        for (int i = 0; i < 96; i++) {
            vec3 pos = ro + rd * dist;
            float a = t * 0.9, b = t * 0.6;
            mat2 r1 = mat2(cos(a), -sin(a), sin(a), cos(a));
            mat2 r2 = mat2(cos(b), -sin(b), sin(b), cos(b));
            pos.xz = r1 * pos.xz;
            pos.xy = r2 * pos.xy;
            vec2 q = vec2(length(pos.xz) - 1.05, pos.y);
            float d = length(q) - 0.36 + 0.06 * sin(pos.x * 6.0 + t * 3.0) * cos(pos.y * 6.0);
            if (d < 0.002) {
                float glow = 1.0 - float(i) / 96.0;
                col = mix(vec3(0.0, 0.75, 1.0), vec3(1.0, 0.0, 0.24), 0.5 + 0.5 * sin(t + pos.x * 2.0)) * glow * 1.4;
                break;
            }
            dist += d * 0.75;
            if (dist > 8.0) break;
        }
        gl_FragColor = vec4(col, 1.0);
    }
    """

    class ShaderStressWidget(QOpenGLWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("ROG 3D GPU Stress Test (NVIDIA PRIME)")
            self.resize(800, 600)
            self.t0 = time.monotonic()
            self.frames = 0
            self.fps_t0 = self.t0
            self.prog = None
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.update)
            self.timer.start(0)

        def initializeGL(self):
            self.prog = QOpenGLShaderProgram(self)
            self.prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERT_SRC)
            self.prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, FRAG_SRC)
            self.prog.link()

        def paintGL(self):
            if not self.prog:
                return
            gl = self.context().functions()
            gl.glClear(0x00004000)
            self.prog.bind()
            self.prog.setUniformValue("u_time", float(time.monotonic() - self.t0))
            self.prog.setUniformValue("u_res", float(self.width()), float(self.height()))
            pos_loc = self.prog.attributeLocation("pos")
            verts = (ctypes.c_float * 8)(-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0)
            self.prog.enableAttributeArray(pos_loc)
            gl.glVertexAttribPointer(pos_loc, 2, 0x1406, False, 0, verts)
            gl.glDrawArrays(0x0005, 0, 4)
            self.prog.disableAttributeArray(pos_loc)
            self.prog.release()

            self.frames += 1
            now = time.monotonic()
            if now - self.fps_t0 >= 1.0:
                fps = self.frames / (now - self.fps_t0)
                self.setWindowTitle(f"ROG 3D GPU Stress Test (NVIDIA PRIME) - {fps:.0f} FPS")
                self.frames = 0
                self.fps_t0 = now

    app = QApplication(sys.argv)
    w = ShaderStressWidget()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ROG NVIDIA GPU Stress Test")
    parser.add_argument("--3d-window", action="store_true", help="Launch 3D GLSL shader window")
    parser.add_argument("--mode", choices=["core", "vram", "combined"], default="combined")
    parser.add_argument("--duration", type=int, default=5, help="Duration in seconds (0=continuous)")
    args = parser.parse_args()

    if args.__dict__.get("3d_window"):
        launch_3d_shader_window()
        sys.exit(0)

    runner = OpenClGpuStressRunner(
        mode=args.mode,
        duration_s=args.duration,
        on_progress=lambda p: print("PROGRESS:", p, flush=True),
    )
    res = runner.run()
    print("RESULT:", res)
