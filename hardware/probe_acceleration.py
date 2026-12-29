#!/usr/bin/env python3
"""Offline, read-only, non-root hardware & acceleration diagnostic for Inkwisp.

Inspects CPU SIMD capabilities, NVIDIA CUDA / Vulkan GPUs, AMD ROCm/Vulkan iGPU,
and AMD XDNA NPU readiness across all required layers:
  1. PCI device + in-tree/DKMS kernel driver (`amdxdna`) + firmware
  2. Non-root `/dev/accel/accel0` access + documented Linux UAPI (`amdxdna_accel.h`)
  3. Process `RLIMIT_MEMLOCK` sufficiency (>= 64 MiB minimum for one instruction BO)
  4. Userspace runtime stack (XRT + `xrt-plugin-amdxdna` ABI health, ONNX Runtime
     providers with telemetry disabled, and FastFlowLM `flm` CLI)

Crucially, this diagnostic NEVER reports "NPU enabled" merely because
`/dev/accel/accel0` or `amdxdna` is present. `npu.usable_for_asr` is True only
when every kernel, OS memlock, userspace XRT/plugin, and ASR runtime prerequisite
is verified simultaneously.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import fcntl
import json
import os
import platform
import re
import resource
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# Documented Linux kernel UAPI constants from <drm/drm.h> and <drm/amdxdna_accel.h>
# x86_64 ioctl encoding: _IOWR(type, nr, size) = (3 << 30) | (size << 16) | (type << 8) | nr
_DRM_IOCTL_VERSION = 0xC0406400  # _IOWR('d', 0x00, sizeof(struct drm_version)=64)
_DRM_IOCTL_AMDXDNA_GET_INFO = 0xC0106447  # _IOWR('d', 0x47, sizeof(struct amdxdna_drm_get_info)=16)

_AMDXDNA_QUERY_AIE_METADATA = 1
_AMDXDNA_QUERY_AIE_VERSION = 2
_AMDXDNA_QUERY_CLOCK_METADATA = 3
_AMDXDNA_QUERY_FIRMWARE_VERSION = 8
_AMDXDNA_GET_POWER_MODE = 9
_AMDXDNA_QUERY_RESOURCE_INFO = 12

_AMDXDNA_POWER_MODES = {
    0: "default",
    1: "low",
    2: "medium",
    3: "high",
    4: "turbo",
}

# Known AMD Ryzen AI NPU PCI device IDs (vendor 0x1022)
_AMD_NPU_PCI_FAMILIES = {
    "0x1502": ("Phoenix/Hawk Point", "XDNA1", "aie2"),
    "0x17f0": ("Strix/Krackan", "XDNA2", "aie2p"),
    "0x17f2": ("Strix Halo/Gorgon", "XDNA2", "aie2p"),
    "0x17f3": ("Gorgon Point", "XDNA2", "aie2p"),
}

# Per Linux kernel amdxdna docs, each hardware context pins a 64 MiB instruction buffer
# in host memory before any model weight BOs are allocated.
_MIN_MEMLOCK_BYTES_INSTRUCTION_BO = 64 * 1024 * 1024
_RECOMMENDED_MEMLOCK_BYTES_ASR = 2 * 1024 * 1024 * 1024


class _DrmVersion(ctypes.Structure):
    _fields_ = [
        ("version_major", ctypes.c_int),
        ("version_minor", ctypes.c_int),
        ("version_patchlevel", ctypes.c_int),
        ("name_len", ctypes.c_size_t),
        ("name", ctypes.c_char_p),
        ("date_len", ctypes.c_size_t),
        ("date", ctypes.c_char_p),
        ("desc_len", ctypes.c_size_t),
        ("desc", ctypes.c_char_p),
    ]


class _AmdxdnaGetInfo(ctypes.Structure):
    _fields_ = [
        ("param", ctypes.c_uint32),
        ("buffer_size", ctypes.c_uint32),
        ("buffer", ctypes.c_uint64),
    ]


class _AmdxdnaAieVersion(ctypes.Structure):
    _fields_ = [
        ("major", ctypes.c_uint32),
        ("minor", ctypes.c_uint32),
    ]


class _AmdxdnaAieTileMeta(ctypes.Structure):
    _fields_ = [
        ("row_count", ctypes.c_uint16),
        ("row_start", ctypes.c_uint16),
        ("dma_channel_count", ctypes.c_uint16),
        ("lock_count", ctypes.c_uint16),
        ("event_reg_count", ctypes.c_uint16),
        ("pad", ctypes.c_uint16 * 3),
    ]


class _AmdxdnaAieMetadata(ctypes.Structure):
    _fields_ = [
        ("col_size", ctypes.c_uint32),
        ("cols", ctypes.c_uint16),
        ("rows", ctypes.c_uint16),
        ("version", _AmdxdnaAieVersion),
        ("core", _AmdxdnaAieTileMeta),
        ("mem", _AmdxdnaAieTileMeta),
        ("shim", _AmdxdnaAieTileMeta),
    ]


class _AmdxdnaClock(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char * 16),
        ("freq_mhz", ctypes.c_uint32),
        ("pad", ctypes.c_uint32),
    ]


class _AmdxdnaClockMetadata(ctypes.Structure):
    _fields_ = [
        ("mp_npu_clock", _AmdxdnaClock),
        ("h_clock", _AmdxdnaClock),
    ]


class _AmdxdnaFwVersion(ctypes.Structure):
    _fields_ = [
        ("major", ctypes.c_uint32),
        ("minor", ctypes.c_uint32),
        ("patch", ctypes.c_uint32),
        ("build", ctypes.c_uint32),
    ]


class _AmdxdnaPowerMode(ctypes.Structure):
    _fields_ = [
        ("power_mode", ctypes.c_uint8),
        ("pad", ctypes.c_uint8 * 7),
    ]


class _AmdxdnaResourceInfo(ctypes.Structure):
    _fields_ = [
        ("npu_clk_max", ctypes.c_uint64),
        ("npu_tops_max", ctypes.c_uint64),
        ("npu_task_max", ctypes.c_uint64),
        ("npu_tops_curr", ctypes.c_uint64),
        ("npu_task_curr", ctypes.c_uint64),
    ]


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_cmd(cmd: list[str], timeout_s: float = 5.0) -> tuple[int | None, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", str(exc)


def _redact_path(path_str: str | None) -> str | None:
    if not path_str:
        return path_str
    home = str(Path.home())
    if path_str == home:
        return "~"
    if path_str.startswith(home + os.sep):
        return "~" + path_str[len(home) :]
    return path_str


def probe_os() -> dict[str, Any]:
    os_release: dict[str, str] = {}
    text = _read_text(Path("/etc/os-release"))
    if text:
        for line in text.splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os_release[k.strip()] = v.strip().strip('"')
    return {
        "system": platform.system(),
        "kernel_release": platform.release(),
        "machine": platform.machine(),
        "distro_id": os_release.get("ID", "unknown"),
        "distro_pretty": os_release.get("PRETTY_NAME", "unknown"),
    }


def probe_cpu() -> dict[str, Any]:
    model_name = "unknown"
    flags: set[str] = set()
    cpuinfo = _read_text(Path("/proc/cpuinfo"))
    if cpuinfo:
        for line in cpuinfo.splitlines():
            if line.startswith("model name") and model_name == "unknown":
                model_name = line.split(":", 1)[1].strip()
            elif line.startswith("flags") and not flags:
                flags = set(line.split(":", 1)[1].strip().split())
            if model_name != "unknown" and flags:
                break

    interesting = [
        "fma",
        "f16c",
        "avx2",
        "avx_vnni",
        "avx512f",
        "avx512bw",
        "avx512vl",
        "avx512_vnni",
        "avx512_bf16",
    ]
    return {
        "model_name": model_name,
        "logical_cpus": os.cpu_count() or 0,
        "simd_flags": {flag: (flag in flags) for flag in interesting},
    }


def probe_memlock() -> dict[str, Any]:
    soft, hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    infinity = resource.RLIM_INFINITY
    soft_unlimited = soft == infinity
    hard_unlimited = hard == infinity
    meets_instruction_bo = soft_unlimited or soft >= _MIN_MEMLOCK_BYTES_INSTRUCTION_BO
    meets_asr_recommended = soft_unlimited or soft >= _RECOMMENDED_MEMLOCK_BYTES_ASR
    return {
        "soft_bytes": None if soft_unlimited else int(soft),
        "hard_bytes": None if hard_unlimited else int(hard),
        "soft_unlimited": soft_unlimited,
        "hard_unlimited": hard_unlimited,
        "meets_min_instruction_bo_64mib": meets_instruction_bo,
        "meets_recommended_asr_2gib": meets_asr_recommended,
        "can_raise_non_root_to_64mib": hard_unlimited or hard >= _MIN_MEMLOCK_BYTES_INSTRUCTION_BO,
    }


def probe_nvidia() -> dict[str, Any]:
    nvidia_smi = shutil.which("nvidia-smi")
    info: dict[str, Any] = {
        "nvidia_smi_found": bool(nvidia_smi),
        "gpus": [],
        "cuda_toolkit_libs": {},
    }
    if nvidia_smi:
        rc, out, err = _run_cmd(
            [
                nvidia_smi,
                "--query-gpu=name,driver_version,memory.total,memory.free,compute_cap",
                "--format=csv,noheader,nounits",
            ]
        )
        if rc == 0 and out:
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 5:
                    info["gpus"].append(
                        {
                            "name": parts[0],
                            "driver_version": parts[1],
                            "memory_total_mib": int(float(parts[2])),
                            "memory_free_mib": int(float(parts[3])),
                            "compute_cap": parts[4],
                        }
                    )
        elif err:
            info["error"] = err

    lib_dirs = [
        Path("/usr/lib"),
        Path("/usr/lib64"),
        Path("/usr/lib/x86_64-linux-gnu"),
        Path("/opt/cuda/lib64"),
        Path("/usr/local/cuda/lib64"),
    ]
    for lib_key, patterns in {
        "libcudart": ("libcudart.so*",),
        "libcudnn": ("libcudnn.so*",),
        "libcublasLt": ("libcublasLt.so*",),
    }.items():
        found = None
        for d in lib_dirs:
            if not d.is_dir():
                continue
            for pat in patterns:
                matches = sorted(d.glob(pat))
                if matches:
                    found = str(matches[0])
                    break
            if found:
                break
        info["cuda_toolkit_libs"][lib_key] = found
    return info


def probe_vulkan() -> dict[str, Any]:
    vk = shutil.which("vulkaninfo")
    info: dict[str, Any] = {
        "vulkaninfo_found": bool(vk),
        "devices": [],
    }
    if not vk:
        return info
    rc, out, err = _run_cmd([vk, "--summary"], timeout_s=8.0)
    if rc != 0:
        info["error"] = err or f"vulkaninfo exited {rc}"
        return info

    current: dict[str, str] | None = None
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if re.match(r"^GPU\d+:", line):
            if current:
                info["devices"].append(current)
            current = {"slot": line.rstrip(":")}
            continue
        if current is None or "=" not in line:
            continue
        key, val = [s.strip() for s in line.split("=", 1)]
        if key in {"deviceName", "deviceType", "driverName", "driverInfo", "apiVersion"}:
            current[key] = val
    if current:
        info["devices"].append(current)
    return info


def probe_rocm_kfd() -> dict[str, Any]:
    kfd = Path("/dev/kfd")
    rocminfo = shutil.which("rocminfo")
    return {
        "kfd_exists": kfd.exists(),
        "kfd_readable_writable": os.access(kfd, os.R_OK | os.W_OK) if kfd.exists() else False,
        "rocminfo_found": bool(rocminfo),
    }


def _query_amdxdna_uapi(device_node: Path) -> dict[str, Any]:
    """Read-only probe via documented Linux DRM + amdxdna UAPI ioctls."""
    result: dict[str, Any] = {
        "node_opened": False,
        "drm_version": None,
        "firmware_version": None,
        "aie_version": None,
        "aie_metadata": None,
        "clocks": None,
        "power_mode": None,
        "resource_info": None,
        "errors": {},
    }
    if platform.machine() != "x86_64":
        result["errors"]["open"] = f"UAPI struct layout probe only defined for x86_64 (got {platform.machine()})"
        return result

    try:
        fd = os.open(str(device_node), os.O_RDWR)
    except OSError as exc:
        result["errors"]["open"] = f"errno={exc.errno} ({errno.errorcode.get(exc.errno, '?')}): {exc.strerror}"
        return result

    result["node_opened"] = True
    try:
        # 1. DRM_IOCTL_VERSION
        try:
            ver = _DrmVersion()
            fcntl.ioctl(fd, _DRM_IOCTL_VERSION, ver)
            name_buf = ctypes.create_string_buffer(ver.name_len + 1)
            date_buf = ctypes.create_string_buffer(ver.date_len + 1)
            desc_buf = ctypes.create_string_buffer(ver.desc_len + 1)
            ver.name = ctypes.cast(name_buf, ctypes.c_char_p)
            ver.date = ctypes.cast(date_buf, ctypes.c_char_p)
            ver.desc = ctypes.cast(desc_buf, ctypes.c_char_p)
            fcntl.ioctl(fd, _DRM_IOCTL_VERSION, ver)
            result["drm_version"] = {
                "version": f"{ver.version_major}.{ver.version_minor}.{ver.version_patchlevel}",
                "name": name_buf.value.decode("utf-8", errors="replace"),
                "date": date_buf.value.decode("utf-8", errors="replace"),
                "desc": desc_buf.value.decode("utf-8", errors="replace"),
            }
        except OSError as exc:
            result["errors"]["drm_version"] = f"errno={exc.errno}: {exc.strerror}"

        def query(param: int, cls: type[ctypes.Structure], label: str) -> Any | None:
            obj = cls()
            gi = _AmdxdnaGetInfo(
                param=param,
                buffer_size=ctypes.sizeof(obj),
                buffer=ctypes.addressof(obj),
            )
            try:
                fcntl.ioctl(fd, _DRM_IOCTL_AMDXDNA_GET_INFO, gi)
                return obj
            except OSError as exc:
                result["errors"][label] = f"errno={exc.errno} ({errno.errorcode.get(exc.errno, '?')}): {exc.strerror}"
                return None

        fw = query(_AMDXDNA_QUERY_FIRMWARE_VERSION, _AmdxdnaFwVersion, "firmware_version")
        if fw is not None:
            result["firmware_version"] = f"{fw.major}.{fw.minor}.{fw.patch}.{fw.build}"

        av = query(_AMDXDNA_QUERY_AIE_VERSION, _AmdxdnaAieVersion, "aie_version")
        if av is not None:
            result["aie_version"] = f"{av.major}.{av.minor}"

        meta = query(_AMDXDNA_QUERY_AIE_METADATA, _AmdxdnaAieMetadata, "aie_metadata")
        if meta is not None:
            result["aie_metadata"] = {
                "cols": int(meta.cols),
                "rows": int(meta.rows),
                "col_size_bytes": int(meta.col_size),
                "core_rows": int(meta.core.row_count),
                "core_row_start": int(meta.core.row_start),
                "mem_rows": int(meta.mem.row_count),
                "mem_row_start": int(meta.mem.row_start),
                "shim_rows": int(meta.shim.row_count),
                "shim_row_start": int(meta.shim.row_start),
            }

        clk = query(_AMDXDNA_QUERY_CLOCK_METADATA, _AmdxdnaClockMetadata, "clocks")
        if clk is not None:
            result["clocks"] = {
                "mp_npu_mhz": int(clk.mp_npu_clock.freq_mhz),
                "h_clock_mhz": int(clk.h_clock.freq_mhz),
            }

        pm = query(_AMDXDNA_GET_POWER_MODE, _AmdxdnaPowerMode, "power_mode")
        if pm is not None:
            result["power_mode"] = _AMDXDNA_POWER_MODES.get(int(pm.power_mode), f"unknown({pm.power_mode})")

        ri = query(_AMDXDNA_QUERY_RESOURCE_INFO, _AmdxdnaResourceInfo, "resource_info")
        if ri is not None:
            result["resource_info"] = {
                "clk_max_mhz": int(ri.npu_clk_max),
                "tops_max": int(ri.npu_tops_max),
                "task_max": int(ri.npu_task_max),
                "tops_curr": int(ri.npu_tops_curr),
                "task_curr": int(ri.npu_task_curr),
            }
    finally:
        os.close(fd)
    return result


def probe_xrt_userspace() -> dict[str, Any]:
    xrt_smi = shutil.which("xrt-smi")
    if not xrt_smi and Path("/opt/xilinx/xrt/bin/xrt-smi").is_file():
        xrt_smi = "/opt/xilinx/xrt/bin/xrt-smi"

    search_dirs = [
        Path("/opt/xilinx/xrt/lib"),
        Path("/usr/lib"),
        Path("/usr/lib64"),
        Path("/usr/lib/x86_64-linux-gnu"),
    ]
    xrt_core_lib = None
    xdna_plugin_lib = None
    for d in search_dirs:
        if not d.is_dir():
            continue
        if xrt_core_lib is None:
            matches = sorted(d.glob("libxrt_coreutil.so*"))
            if matches:
                xrt_core_lib = str(matches[0])
        if xdna_plugin_lib is None:
            matches = sorted(d.glob("libxrt_driver_xdna.so*"))
            if matches:
                xdna_plugin_lib = str(matches[0])

    plugin_undefined_symbols: list[str] = []
    if xdna_plugin_lib and shutil.which("ldd"):
        rc, out, err = _run_cmd(["ldd", "-r", xdna_plugin_lib], timeout_s=5.0)
        for line in (out + "\n" + err).splitlines():
            if "undefined symbol:" in line:
                plugin_undefined_symbols.append(line.strip())

    xrt_examine_devices_found: int | None = None
    xrt_examine_error: str | None = None
    if xrt_smi:
        rc, out, err = _run_cmd([xrt_smi, "examine"], timeout_s=8.0)
        combined = (out + "\n" + err).strip()
        if "undefined symbol:" in combined:
            xrt_examine_error = "xrt-plugin-amdxdna ABI symbol mismatch during dlopen"
            xrt_examine_devices_found = 0
        elif rc == 0:
            m = re.search(r"(\d+)\s+devices?\s+found", combined, re.IGNORECASE)
            if m:
                xrt_examine_devices_found = int(m.group(1))
            elif "NPU" in combined or "RyzenAI" in combined or "aie2" in combined:
                xrt_examine_devices_found = 1
            else:
                xrt_examine_devices_found = 0
        else:
            xrt_examine_error = combined[:240] or f"xrt-smi exited {rc}"

    flm_bin = shutil.which("flm")
    flm_version = None
    if flm_bin:
        rc, out, _ = _run_cmd([flm_bin, "version"], timeout_s=5.0)
        if rc == 0 and out:
            flm_version = out.splitlines()[0].strip()

    return {
        "xrt_smi_path": xrt_smi,
        "libxrt_coreutil": xrt_core_lib,
        "libxrt_driver_xdna": xdna_plugin_lib,
        "plugin_undefined_symbols": plugin_undefined_symbols,
        "xrt_examine_devices_found": xrt_examine_devices_found,
        "xrt_examine_error": xrt_examine_error,
        "fastflowlm_path": _redact_path(flm_bin),
        "fastflowlm_version": flm_version,
    }


def probe_ort(ort_python: str | None = None) -> dict[str, Any]:
    candidates: list[str] = []
    if ort_python:
        candidates.append(ort_python)
    else:
        default_venv = Path.home() / ".local" / "share" / "inkwisp" / "venv" / "bin" / "python"
        if default_venv.is_file():
            candidates.append(str(default_venv))
        candidates.append(sys.executable)

    probe_code = (
        "import json, sys; "
        "import onnxruntime as ort; "
        "ort.disable_telemetry_events(); "
        "print(json.dumps({'python': sys.version.split()[0], "
        "'ort_version': ort.__version__, "
        "'device': ort.get_device(), "
        "'providers': ort.get_available_providers()}))"
    )
    for py in candidates:
        rc, out, err = _run_cmd([py, "-c", probe_code], timeout_s=8.0)
        if rc == 0 and out:
            try:
                parsed = json.loads(out.splitlines()[-1])
                parsed["interpreter"] = _redact_path(py)
                parsed["installed"] = True
                return parsed
            except json.JSONDecodeError:
                pass
    return {
        "installed": False,
        "interpreter": _redact_path(candidates[0]) if candidates else None,
        "ort_version": None,
        "device": None,
        "providers": [],
    }


def evaluate_npu_readiness(
    *,
    accel_exists: bool,
    sysfs_info: dict[str, Any],
    uapi_info: dict[str, Any] | None,
    memlock: dict[str, Any],
    xrt: dict[str, Any],
    ort: dict[str, Any],
) -> dict[str, Any]:
    """Pure decision function computing honest NPU readiness & concrete blockers."""
    blockers: list[str] = []

    pci_device = (sysfs_info.get("device_id") or "").lower()
    driver = sysfs_info.get("driver")
    kernel_driver_ok = accel_exists and driver == "amdxdna"
    uapi_ok = bool(uapi_info and uapi_info.get("node_opened") and uapi_info.get("firmware_version"))

    if not accel_exists:
        blockers.append("No /dev/accel/accel0 device node present.")
    elif driver != "amdxdna":
        blockers.append(f"/dev/accel/accel0 driver is '{driver or 'unknown'}', expected 'amdxdna'.")

    if accel_exists and not uapi_ok:
        open_err = (uapi_info or {}).get("errors", {}).get("open")
        if open_err:
            blockers.append(f"Cannot open /dev/accel/accel0 non-root ({open_err}).")
        else:
            blockers.append("amdxdna UAPI firmware query failed or NPU probe skipped.")

    if pci_device == "0x1502":
        blockers.append(
            "Detected XDNA1 (Phoenix/Hawk Point, PCI 1022:1502); current AMD Ryzen AI Linux "
            "and FastFlowLM ASR runtimes target XDNA2 (Strix/Krackan, 1022:17f0+)."
        )

    if not memlock.get("meets_min_instruction_bo_64mib", False):
        soft_b = memlock.get("soft_bytes")
        hard_b = memlock.get("hard_bytes")
        soft_mib = f"{soft_b / (1024 * 1024):.1f} MiB" if soft_b is not None else "unlimited"
        hard_mib = f"{hard_b / (1024 * 1024):.1f} MiB" if hard_b is not None else "unlimited"
        blockers.append(
            f"RLIMIT_MEMLOCK too low for amdxdna BO allocation (soft={soft_mib}, hard={hard_mib}; "
            "amdxdna requires >=64 MiB for one instruction buffer alone and >=2 GiB/unlimited for ASR weights)."
        )

    has_xrt_libs = bool(xrt.get("libxrt_coreutil")) and bool(xrt.get("libxrt_driver_xdna"))
    plugin_abi_broken = bool(xrt.get("plugin_undefined_symbols")) or bool(
        xrt.get("xrt_examine_error") and "ABI" in str(xrt.get("xrt_examine_error"))
    )
    if not has_xrt_libs:
        blockers.append(
            "Userspace XRT runtime and/or AMD XDNA XRT plugin (`libxrt_coreutil.so`, "
            "`libxrt_driver_xdna.so`, `xrt-smi`) not installed."
        )
    elif plugin_abi_broken:
        blockers.append(
            "XRT / xrt-plugin-amdxdna ABI mismatch (undefined symbol in libxrt_driver_xdna.so; "
            "see amd/xdna-driver#1806)."
        )
    elif xrt.get("xrt_examine_devices_found") == 0:
        blockers.append("`xrt-smi examine` reported 0 devices despite /dev/accel/accel0 presence.")

    providers = ort.get("providers") or []
    has_vitisai_ep = "VitisAIExecutionProvider" in providers
    has_flm = bool(xrt.get("fastflowlm_path"))

    if not has_vitisai_ep and not has_flm:
        blockers.append(
            "No Linux NPU ASR runtime installed: ONNX Runtime lacks `VitisAIExecutionProvider` "
            f"(available: {providers or ['none']}) and FastFlowLM (`flm`) is not installed."
        )

    kernel_ready = kernel_driver_ok and uapi_ok
    xrt_ready = has_xrt_libs and not plugin_abi_broken and (xrt.get("xrt_examine_devices_found") != 0)
    asr_runtime_ready = has_vitisai_ep or has_flm
    usable_for_asr = (
        kernel_ready
        and pci_device != "0x1502"
        and bool(memlock.get("meets_min_instruction_bo_64mib", False))
        and xrt_ready
        and asr_runtime_ready
    )

    return {
        "kernel_ready": kernel_ready,
        "memlock_ready": bool(memlock.get("meets_min_instruction_bo_64mib", False)),
        "xrt_ready": xrt_ready,
        "vitisai_ep_available": has_vitisai_ep,
        "fastflowlm_available": has_flm,
        "usable_for_asr": usable_for_asr,
        "status": "ready" if usable_for_asr else ("kernel_only_blocked" if kernel_ready else "unavailable"),
        "blockers": blockers,
    }


def probe_npu(
    *,
    check_uapi: bool,
    memlock: dict[str, Any],
    xrt: dict[str, Any],
    ort: dict[str, Any],
) -> dict[str, Any]:
    accel_node = Path("/dev/accel/accel0")
    sysfs_dev = Path("/sys/class/accel/accel0/device")
    accel_exists = accel_node.exists()

    driver_name = None
    driver_link = sysfs_dev / "driver"
    if driver_link.is_symlink():
        driver_name = Path(os.path.realpath(driver_link)).name

    vendor_id = _read_text(sysfs_dev / "vendor")
    device_id = _read_text(sysfs_dev / "device")
    revision = _read_text(sysfs_dev / "revision")
    vbnv = _read_text(sysfs_dev / "vbnv")
    sysfs_fw = _read_text(sysfs_dev / "fw_version")
    power_state = _read_text(sysfs_dev / "power_state")

    family_name, generation, arch = _AMD_NPU_PCI_FAMILIES.get(
        (device_id or "").lower(), ("unknown", "unknown", "unknown")
    )

    fw_files: list[str] = []
    for fw_root in (Path("/usr/lib/firmware/amdnpu"), Path("/lib/firmware/amdnpu")):
        if fw_root.is_dir():
            fw_files = sorted(str(p.relative_to(fw_root)) for p in fw_root.rglob("npu*.sbin*"))
            break

    sysfs_info = {
        "device_node": str(accel_node),
        "device_node_exists": accel_exists,
        "vendor_id": vendor_id,
        "device_id": device_id,
        "revision": revision,
        "family": family_name,
        "generation": generation,
        "arch": arch,
        "driver": driver_name,
        "vbnv": vbnv,
        "fw_version_sysfs": sysfs_fw,
        "power_state": power_state,
        "firmware_files_present": len(fw_files),
    }

    uapi_info = _query_amdxdna_uapi(accel_node) if (accel_exists and check_uapi) else None
    readiness = evaluate_npu_readiness(
        accel_exists=accel_exists,
        sysfs_info=sysfs_info,
        uapi_info=uapi_info,
        memlock=memlock,
        xrt=xrt,
        ort=ort,
    )
    return {
        "sysfs": sysfs_info,
        "uapi": uapi_info,
        "readiness": readiness,
    }


def compute_recommendations(
    *,
    cpu: dict[str, Any],
    nvidia: dict[str, Any],
    vulkan: dict[str, Any],
    ort: dict[str, Any],
    npu_readiness: dict[str, Any],
) -> list[dict[str, str]]:
    recs: list[dict[str, str]] = []
    providers = ort.get("providers") or []
    simd = cpu.get("simd_flags") or {}

    if nvidia.get("gpus"):
        gpu = nvidia["gpus"][0]
        if "CUDAExecutionProvider" in providers:
            recs.append(
                {
                    "backend": "onnx-cuda",
                    "status": "ready",
                    "reason": f"{gpu['name']} ({gpu['memory_total_mib']} MiB, CC {gpu['compute_cap']}) with ORT CUDAExecutionProvider.",
                }
            )
        else:
            recs.append(
                {
                    "backend": "native-vulkan-or-cuda",
                    "status": "hardware_ready",
                    "reason": (
                        f"{gpu['name']} ({gpu['memory_total_mib']} MiB, driver {gpu['driver_version']}) "
                        "is available for native Vulkan/CUDA ASR; current ORT venv lacks CUDAExecutionProvider."
                    ),
                }
            )

    if vulkan.get("devices"):
        names = ", ".join(d.get("deviceName", "unknown") for d in vulkan["devices"])
        recs.append(
            {
                "backend": "vulkan",
                "status": "ready",
                "reason": f"Vulkan runtime sees {len(vulkan['devices'])} device(s): {names}.",
            }
        )

    simd_desc = "AVX-512 VNNI" if simd.get("avx512_vnni") else ("AVX2" if simd.get("avx2") else "scalar")
    recs.append(
        {
            "backend": "cpu",
            "status": "ready",
            "reason": (
                f"{cpu.get('model_name')} ({cpu.get('logical_cpus')} logical CPUs, {simd_desc}) "
                "for sub-ms DSP/VAD preprocessing and INT8/Q4_K_M/Q8_0 CPU inference."
            ),
        }
    )

    if npu_readiness.get("usable_for_asr"):
        recs.append(
            {
                "backend": "amd-xdna-npu",
                "status": "ready",
                "reason": "Kernel, memlock, XRT/plugin, and NPU ASR runtime verified.",
            }
        )
    elif npu_readiness.get("kernel_ready"):
        recs.append(
            {
                "backend": "amd-xdna-npu",
                "status": "blocked",
                "reason": (
                    "Kernel node present only; do NOT mark NPU enabled. "
                    f"{len(npu_readiness.get('blockers', []))} blocker(s) observed."
                ),
            }
        )
    else:
        recs.append(
            {
                "backend": "amd-xdna-npu",
                "status": "unavailable",
                "reason": (
                    "AMD XDNA NPU unavailable or probe skipped; "
                    f"{len(npu_readiness.get('blockers', []))} blocker(s) observed."
                ),
            }
        )
    return recs


def collect_report(*, check_npu: bool = True, ort_python: str | None = None) -> dict[str, Any]:
    os_info = probe_os()
    cpu = probe_cpu()
    memlock = probe_memlock()
    nvidia = probe_nvidia()
    vulkan = probe_vulkan()
    rocm_kfd = probe_rocm_kfd()
    xrt = probe_xrt_userspace()
    ort = probe_ort(ort_python=ort_python)
    npu = probe_npu(check_uapi=check_npu, memlock=memlock, xrt=xrt, ort=ort)
    recommendations = compute_recommendations(
        cpu=cpu,
        nvidia=nvidia,
        vulkan=vulkan,
        ort=ort,
        npu_readiness=npu["readiness"],
    )
    return {
        "schema_version": 1,
        "tool": "inkwisp-hardware-probe",
        "os": os_info,
        "cpu": cpu,
        "memlock": memlock,
        "nvidia": nvidia,
        "vulkan": vulkan,
        "rocm_kfd": rocm_kfd,
        "xrt_userspace": xrt,
        "onnxruntime": ort,
        "amd_npu": npu,
        "recommendations": recommendations,
    }


def format_human(report: dict[str, Any]) -> str:
    lines: list[str] = []
    os_i = report["os"]
    cpu = report["cpu"]
    simd = [k for k, v in cpu["simd_flags"].items() if v]
    lines.append("Inkwisp Hardware & Acceleration Diagnostic (read-only, offline, non-root)")
    lines.append("=" * 72)
    lines.append(f"OS       : {os_i['distro_pretty']} | kernel {os_i['kernel_release']} ({os_i['machine']})")
    lines.append(f"CPU      : {cpu['model_name']} ({cpu['logical_cpus']} threads)")
    lines.append(f"CPU SIMD : {', '.join(simd) if simd else 'none detected'}")

    nv = report["nvidia"]
    if nv["gpus"]:
        for g in nv["gpus"]:
            lines.append(
                f"NVIDIA   : {g['name']} | driver {g['driver_version']} | "
                f"{g['memory_free_mib']}/{g['memory_total_mib']} MiB free | CC {g['compute_cap']}"
            )
    else:
        lines.append("NVIDIA   : none detected")

    vk = report["vulkan"]
    if vk["devices"]:
        for d in vk["devices"]:
            lines.append(
                f"Vulkan   : {d.get('deviceName')} ({d.get('deviceType')}, "
                f"{d.get('driverName')} {d.get('driverInfo')})"
            )
    else:
        lines.append("Vulkan   : none detected")

    ort = report["onnxruntime"]
    lines.append(
        f"ORT      : {'v' + str(ort['ort_version']) if ort['installed'] else 'not installed'} | "
        f"providers={ort['providers']}"
    )

    ml = report["memlock"]
    soft_s = "unlimited" if ml["soft_unlimited"] else f"{ml['soft_bytes'] // 1024} KiB"
    hard_s = "unlimited" if ml["hard_unlimited"] else f"{ml['hard_bytes'] // 1024} KiB"
    lines.append(f"Memlock  : soft={soft_s}, hard={hard_s} (min 64 MiB ok: {ml['meets_min_instruction_bo_64mib']})")

    npu = report["amd_npu"]
    s = npu["sysfs"]
    r = npu["readiness"]
    lines.append("-" * 72)
    lines.append(
        f"AMD NPU  : status={r['status']} | usable_for_asr={r['usable_for_asr']} | "
        f"kernel_ready={r['kernel_ready']}"
    )
    lines.append(
        f"  PCI/HW : {s['vendor_id']}:{s['device_id']} rev {s['revision']} ({s['family']}, {s['generation']} / {s['arch']})"
    )
    lines.append(
        f"  Driver : {s['driver']} | vbnv={s['vbnv']} | fw={s['fw_version_sysfs']} | power_state={s['power_state']}"
    )
    u = npu.get("uapi")
    if u and u.get("node_opened"):
        meta = u.get("aie_metadata") or {}
        ri = u.get("resource_info") or {}
        lines.append(
            f"  UAPI   : fw={u.get('firmware_version')} | aie={u.get('aie_version')} | "
            f"array={meta.get('cols')}x{meta.get('rows')} (core={meta.get('core_rows')}, "
            f"mem={meta.get('mem_rows')}, shim={meta.get('shim_rows')}) | "
            f"clk_max={ri.get('clk_max_mhz')} MHz | tops_max={ri.get('tops_max')} | "
            f"task_max={ri.get('task_max')} | power_mode={u.get('power_mode')}"
        )
    if r["blockers"]:
        lines.append("  Blockers:")
        for b in r["blockers"]:
            lines.append(f"    - {b}")

    lines.append("-" * 72)
    lines.append("Backend Recommendations:")
    for rec in report["recommendations"]:
        lines.append(f"  [{rec['status']}] {rec['backend']}: {rec['reason']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only, non-root hardware & AMD NPU acceleration diagnostic for Inkwisp."
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    parser.add_argument(
        "--skip-npu",
        action="store_true",
        help="Skip opening /dev/accel/accel0 for live amdxdna UAPI queries.",
    )
    parser.add_argument(
        "--ort-python",
        default=None,
        help="Optional Python interpreter path to query onnxruntime providers.",
    )
    args = parser.parse_args(argv)

    report = collect_report(check_npu=not args.skip_npu, ort_python=args.ort_python)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
