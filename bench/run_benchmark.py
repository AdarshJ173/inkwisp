#!/usr/bin/env python3
"""Reproducible offline ASR benchmark harness for Inkwisp.

Measures cold load separately from warm per-clip transcription latency (p50, p95,
aggregate & per-clip RTF/RTFx), micro-WER/CER (open_asr, basic, no_fillers),
silence hallucination rate, process RSS (VmRSS/VmHWM), and GPU VRAM usage.

All raw results are written outside git by default under:
  $INKWISP_BENCH_RESULTS or ~/.cache/inkwisp-bench/results
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from metrics import evaluate_predictions
from prepare_corpus import default_cache_dir


def default_results_dir() -> Path:
    env_override = os.environ.get("INKWISP_BENCH_RESULTS")
    if env_override:
        return Path(env_override).expanduser().resolve()
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return (base / "inkwisp-bench" / "results").resolve()


def read_proc_status_kb(pid: int) -> dict[str, int | None]:
    out: dict[str, int | None] = {"vm_rss_kb": None, "vm_hwm_kb": None}
    try:
        text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            m = re.search(r"(\d+)", line)
            if m:
                out["vm_rss_kb"] = int(m.group(1))
        elif line.startswith("VmHWM:"):
            m = re.search(r"(\d+)", line)
            if m:
                out["vm_hwm_kb"] = int(m.group(1))
    return out


def query_gpu_snapshot() -> dict[str, Any] | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,pstate,temperature.gpu,utilization.gpu,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        def _opt_float(val: str) -> float | None:
            try:
                return round(float(val), 1)
            except ValueError:
                return None

        return {
            "name": parts[0],
            "memory_total_mib": int(float(parts[1])),
            "memory_used_mib": int(float(parts[2])),
            "pstate": parts[3],
            "temperature_c": _opt_float(parts[4]),
            "utilization_pct": int(float(parts[5])) if _opt_float(parts[5]) is not None else None,
            "driver_version": parts[6],
        }
    except Exception:
        return None


def query_gpu_pid_vram_mib(pid: int) -> int:
    """Return GPU compute/graphics VRAM allocated specifically by pid (0 if none)."""
    if not shutil.which("nvidia-smi"):
        return 0
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_gpu_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        total = 0
        for line in proc.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == pid:
                try:
                    total += int(float(parts[1]))
                except ValueError:
                    pass
        return total
    except Exception:
        return 0


def collect_sanitized_env() -> dict[str, Any]:
    """Collect hardware & OS metadata without hostname, username, or home paths."""
    cpu_model = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass

    ram_gib = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                ram_gib = round(kb / (1024.0 * 1024.0), 1)
                break
    except OSError:
        pass

    governor = None
    try:
        governor = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text(encoding="utf-8").strip()
    except OSError:
        pass

    ac_online = None
    for candidate in ("AC0", "AC", "ACAD"):
        p = Path(f"/sys/class/power_supply/{candidate}/online")
        if p.exists():
            try:
                ac_online = p.read_text(encoding="utf-8").strip() == "1"
                break
            except OSError:
                pass

    loadavg = None
    try:
        loadavg = [round(float(x), 2) for x in os.getloadavg()]
    except OSError:
        pass

    gpu = query_gpu_snapshot()
    return {
        "os": platform.system(),
        "kernel_release": platform.release(),
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "ram_gib": ram_gib,
        "cpu_governor": governor,
        "ac_online": ac_online,
        "loadavg_start": loadavg,
        "gpu": gpu,
    }


def load_manifest(manifest_path: Path, subsets: list[str] | None = None) -> tuple[list[dict[str, Any]], bool]:
    base_dir = manifest_path.parent
    all_entries = [
        json.loads(line)
        for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for e in all_entries:
        e["_abs_wav"] = str((base_dir / e["audio_relpath"]).resolve())
    if not subsets:
        return all_entries, True
    wanted = set(subsets)
    filtered = [e for e in all_entries if e.get("subset") in wanted]
    all_subsets = {e.get("subset") for e in all_entries}
    return filtered, wanted >= all_subsets


# Embedded direct onnx-asr persistent worker helper (run under target venv python)
ONNX_ASR_WORKER_SCRIPT = r"""
import json, os, sys, time
import onnxruntime as ort
import onnx_asr

cfg = json.loads(sys.argv[1])
t0 = time.perf_counter()

sess_opts = ort.SessionOptions()
if cfg.get("threads"):
    sess_opts.intra_op_num_threads = int(cfg["threads"])
    sess_opts.inter_op_num_threads = 1

load_kwargs = {}
if cfg.get("quantization"):
    load_kwargs["quantization"] = cfg["quantization"]
if cfg.get("providers"):
    load_kwargs["providers"] = cfg["providers"]
if cfg.get("revision"):
    load_kwargs["revision"] = cfg["revision"]
if cfg.get("path"):
    load_kwargs["path"] = cfg["path"]
load_kwargs["sess_options"] = sess_opts

model = onnx_asr.load_model(cfg["model"], **load_kwargs)
active_providers = []
try:
    inner = getattr(model, "asr", model)
    for attr in dir(inner):
        obj = getattr(inner, attr, None)
        if hasattr(obj, "get_providers") and callable(obj.get_providers):
            active_providers.append({attr: obj.get_providers()})
except Exception:
    pass
vad = None
vad_model = None
if cfg.get("vad"):
    vad_opts = ort.SessionOptions()
    vad_opts.intra_op_num_threads = min(4, int(cfg.get("threads") or 4))
    vad_opts.inter_op_num_threads = 1
    vad = onnx_asr.load_vad(cfg["vad"], providers=["CPUExecutionProvider"], sess_options=vad_opts)
    vad_model = model.with_vad(vad)

load_ms = (time.perf_counter() - t0) * 1000.0
ready_msg = {
    "event": "ready",
    "load_ms": round(load_ms, 2),
    "model": cfg["model"],
    "quantization": cfg.get("quantization"),
    "requested_providers": cfg.get("providers") or ["CPUExecutionProvider"],
    "active_session_providers": active_providers,
    "available_ort_providers": ort.get_available_providers(),
    "vad": cfg.get("vad"),
    "threads": cfg.get("threads"),
}
print(json.dumps(ready_msg), flush=True)

is_cohere = "cohere" in cfg["model"].lower()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("cmd") == "shutdown" or req.get("op") == "shutdown":
        break
    wav_path = req.get("wav_path") or req.get("audio_path")
    duration_s = float(req.get("duration_s") or 0.0)
    use_vad = bool(req.get("use_vad")) and vad_model is not None
    if cfg.get("vad_threshold_s") and duration_s >= float(cfg["vad_threshold_s"]) and vad_model is not None:
        use_vad = True
    if cfg.get("vad_always") and vad_model is not None:
        use_vad = True

    rec_kwargs = {}
    lang = req.get("language")
    if lang and lang != "auto":
        if is_cohere or "canary" in cfg["model"].lower() or "whisper" in cfg["model"].lower():
            rec_kwargs["language"] = lang
    if is_cohere and req.get("verbatim") is not None:
        rec_kwargs["verbatim"] = bool(req["verbatim"])

    t_s = time.perf_counter()
    chunks = 1
    try:
        if use_vad:
            segs = list(vad_model.recognize(wav_path, **rec_kwargs))
            chunks = len(segs)
            text = " ".join((s.text or "").strip() for s in segs if (s.text or "").strip()).strip()
        else:
            out = model.recognize(wav_path, **rec_kwargs)
            text = (out if isinstance(out, str) else getattr(out, "text", str(out))).strip()
        infer_ms = (time.perf_counter() - t_s) * 1000.0
        resp = {
            "id": req.get("id"),
            "ok": True,
            "text": text,
            "infer_ms": round(infer_ms, 2),
            "chunks": chunks,
            "used_vad": use_vad,
            "error": None,
        }
    except Exception as exc:
        infer_ms = (time.perf_counter() - t_s) * 1000.0
        resp = {
            "id": req.get("id"),
            "ok": False,
            "text": "",
            "infer_ms": round(infer_ms, 2),
            "chunks": 0,
            "used_vad": use_vad,
            "error": f"{type(exc).__name__}: {exc}",
        }
    print(json.dumps(resp, ensure_ascii=False), flush=True)
"""


def run_persistent_worker(
    cmd: list[str],
    entries: list[dict[str, Any]],
    *,
    protocol: str,
    language: str,
    mode: str,
    warmup_clips: int,
    repeats: int,
    vad_threshold_s: float,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)

    gpu_before = query_gpu_snapshot()
    t_spawn = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    # Wait for ready JSON line
    ready_payload: dict[str, Any] = {}
    while True:
        line = proc.stdout.readline()
        if not line:
            stderr_tail = proc.stderr.read()
            raise RuntimeError(f"Worker exited before ready (rc={proc.poll()}). stderr:\n{stderr_tail}")
        line_s = line.strip()
        if not line_s.startswith("{"):
            continue
        obj = json.loads(line_s)
        if obj.get("event") == "ready" or obj.get("ready") is True:
            if obj.get("ok") is False:
                raise RuntimeError(f"Worker startup failed: {obj}")
            ready_payload = obj
            break

    cold_ready_ms = round((time.perf_counter() - t_spawn) * 1000.0, 2)
    rss_after_load = read_proc_status_kb(proc.pid)
    gpu_after_load = query_gpu_snapshot()
    pid_vram_after_load = query_gpu_pid_vram_mib(proc.pid)

    def send_one(clip: dict[str, Any], req_id: int) -> dict[str, Any]:
        use_vad = clip["duration_s"] >= vad_threshold_s
        verbatim = mode == "verbatim"
        if protocol == "inkwisp-engine-serve":
            req = {
                "id": req_id,
                "op": "transcribe",
                "wav_path": clip["_abs_wav"],
                "language": language,
                "mode": mode,
            }
        else:
            req = {
                "id": req_id,
                "op": "transcribe",
                "wav_path": clip["_abs_wav"],
                "audio_path": clip["_abs_wav"],
                "duration_s": clip["duration_s"],
                "language": language,
                "mode": mode,
                "verbatim": verbatim,
                "use_vad": use_vad,
            }
        t0 = time.perf_counter()
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        while True:
            resp_line = proc.stdout.readline()
            if not resp_line:
                stderr_tail = proc.stderr.read()
                raise RuntimeError(f"Worker died on clip {clip['id']} (rc={proc.poll()}). stderr:\n{stderr_tail}")
            resp_s = resp_line.strip()
            if not resp_s.startswith("{"):
                continue
            resp = json.loads(resp_s)
            break
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "wall_ms": wall_ms,
            "infer_ms": resp.get("infer_ms"),
            "text": resp.get("text", ""),
            "ok": resp.get("ok", resp.get("error") is None),
            "error": resp.get("error"),
            "chunks": resp.get("chunks"),
            "used_vad": resp.get("used_vad"),
            "speech_detected": resp.get("speech_detected"),
            "worker_rss_mb": resp.get("rss_mb"),
        }

    # Warmup clips (prefer short speech clips, explicitly excluded from warm aggregates)
    warmup_candidates = [e for e in entries if e["subset"] != "silence_edge" and e["duration_s"] <= 10.0]
    if not warmup_candidates:
        warmup_candidates = list(entries)
    warmup_runs: list[dict[str, Any]] = []
    req_counter = 1
    for i in range(warmup_clips):
        clip = warmup_candidates[i % len(warmup_candidates)]
        res = send_one(clip, req_counter)
        req_counter += 1
        warmup_runs.append(
            {
                "clip_id": clip["id"],
                "duration_s": clip["duration_s"],
                "wall_ms": res["wall_ms"],
                "infer_ms": res["infer_ms"],
                "ok": res["ok"],
                "error": res["error"],
            }
        )

    # Measured warm sweep
    predictions: list[dict[str, Any]] = []
    peak_pid_vram = pid_vram_after_load
    for rep in range(repeats):
        for clip in entries:
            res = send_one(clip, req_counter)
            req_counter += 1
            predictions.append(
                {
                    "repeat": rep,
                    "id": clip["id"],
                    "subset": clip["subset"],
                    "duration_bucket": clip["duration_bucket"],
                    "duration_s": clip["duration_s"],
                    "accent": clip.get("accent"),
                    "style": clip.get("style"),
                    "reference": clip["reference"],
                    "hypothesis": res["text"],
                    "wall_ms": res["wall_ms"],
                    "infer_ms": res["infer_ms"],
                    "ok": res["ok"],
                    "error": res["error"],
                    "chunks": res["chunks"],
                    "used_vad": res["used_vad"],
                    "speech_detected": res["speech_detected"],
                }
            )
        cur_vram = query_gpu_pid_vram_mib(proc.pid)
        if cur_vram > peak_pid_vram:
            peak_pid_vram = cur_vram

    rss_after_sweep = read_proc_status_kb(proc.pid)
    gpu_after_sweep = query_gpu_snapshot()

    # Graceful shutdown
    try:
        proc.stdin.write(json.dumps({"id": req_counter, "cmd": "shutdown", "op": "shutdown"}) + "\n")
        proc.stdin.flush()
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=5)
    stderr_out = proc.stderr.read().strip()

    return {
        "timing_regime": "warm_persistent_worker",
        "cold_start": {
            "cold_ready_ms": cold_ready_ms,
            "worker_reported_load_ms": ready_payload.get("load_ms"),
            "worker_reported_warmup_ms": ready_payload.get("warmup_ms"),
            "first_warmup_clip_wall_ms": warmup_runs[0]["wall_ms"] if warmup_runs else None,
            "ready_payload": ready_payload,
        },
        "warmup_runs": warmup_runs,
        "memory": {
            "worker_rss_after_load_kb": rss_after_load["vm_rss_kb"],
            "worker_hwm_after_load_kb": rss_after_load["vm_hwm_kb"],
            "worker_rss_after_sweep_kb": rss_after_sweep["vm_rss_kb"],
            "worker_hwm_peak_kb": rss_after_sweep["vm_hwm_kb"],
            "gpu_before": gpu_before,
            "gpu_after_load": gpu_after_load,
            "gpu_after_sweep": gpu_after_sweep,
            "worker_gpu_vram_peak_mib": peak_pid_vram,
        },
        "predictions": predictions,
        "worker_stderr_tail": stderr_out[-2000:] if stderr_out else "",
    }


def run_per_clip_cli(
    cmd_builder,
    entries: list[dict[str, Any]],
    *,
    timing_regime: str,
    stdout_format: str,
    warmup_clips: int,
    repeats: int,
) -> dict[str, Any]:
    gpu_before = query_gpu_snapshot()
    warmup_runs: list[dict[str, Any]] = []

    def invoke(clip: dict[str, Any]) -> dict[str, Any]:
        cmd = cmd_builder(clip)
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if proc.returncode != 0:
            return {
                "wall_ms": wall_ms,
                "infer_ms": None,
                "text": "",
                "ok": False,
                "error": f"rc={proc.returncode}: {proc.stderr.strip()[-400:]}",
            }
        out = proc.stdout.strip()
        if stdout_format == "json":
            try:
                obj = json.loads(out)
            except json.JSONDecodeError:
                json_line = next((ln for ln in reversed(out.splitlines()) if ln.strip().startswith("{")), out)
                obj = json.loads(json_line)
            return {
                "wall_ms": wall_ms,
                "infer_ms": obj.get("infer_ms"),
                "load_ms": obj.get("load_ms"),
                "preprocess_ms": obj.get("preprocess_ms"),
                "ipc_ms": obj.get("ipc_ms"),
                "postprocess_ms": obj.get("postprocess_ms"),
                "total_ms": obj.get("total_ms"),
                "text": obj.get("text", ""),
                "ok": obj.get("ok", True),
                "error": obj.get("error"),
                "chunks": obj.get("chunks"),
                "speech_detected": obj.get("speech_detected"),
                "daemon_rss_kb": obj.get("daemon_rss_kb"),
                "engine_rss_kb": obj.get("engine_rss_kb"),
                "rss_mb": obj.get("rss_mb"),
                "provider": obj.get("provider"),
                "device": obj.get("device"),
                "quantization": obj.get("quantization"),
                "threads": obj.get("threads"),
            }
        return {"wall_ms": wall_ms, "infer_ms": None, "text": out, "ok": True, "error": None}

    if warmup_clips > 0:
        warmup_candidates = [e for e in entries if e["subset"] != "silence_edge" and e["duration_s"] <= 10.0] or entries
        for i in range(warmup_clips):
            clip = warmup_candidates[i % len(warmup_candidates)]
            res = invoke(clip)
            warmup_runs.append({"clip_id": clip["id"], "duration_s": clip["duration_s"], **res})

    predictions: list[dict[str, Any]] = []
    daemon_rss_samples: list[int] = []
    engine_rss_samples: list[int] = []
    load_ms_samples: list[float] = []
    observed_meta: dict[str, Any] = {}
    for rep in range(repeats):
        for clip in entries:
            res = invoke(clip)
            if res.get("daemon_rss_kb"):
                daemon_rss_samples.append(int(res["daemon_rss_kb"]))
            if res.get("engine_rss_kb"):
                engine_rss_samples.append(int(res["engine_rss_kb"]))
            elif res.get("rss_mb"):
                engine_rss_samples.append(int(float(res["rss_mb"]) * 1024))
            if res.get("load_ms") is not None:
                load_ms_samples.append(float(res["load_ms"]))
            for mk in ("provider", "device", "quantization", "threads"):
                if res.get(mk) is not None and mk not in observed_meta:
                    observed_meta[mk] = res[mk]
            predictions.append(
                {
                    "repeat": rep,
                    "id": clip["id"],
                    "subset": clip["subset"],
                    "duration_bucket": clip["duration_bucket"],
                    "duration_s": clip["duration_s"],
                    "accent": clip.get("accent"),
                    "style": clip.get("style"),
                    "reference": clip["reference"],
                    "hypothesis": res.get("text", ""),
                    "wall_ms": res["wall_ms"],
                    "infer_ms": res.get("infer_ms"),
                    "preprocess_ms": res.get("preprocess_ms"),
                    "ipc_ms": res.get("ipc_ms"),
                    "postprocess_ms": res.get("postprocess_ms"),
                    "total_ms": res.get("total_ms"),
                    "ok": res.get("ok", True),
                    "error": res.get("error"),
                    "chunks": res.get("chunks"),
                    "speech_detected": res.get("speech_detected"),
                }
            )
    gpu_after = query_gpu_snapshot()
    return {
        "timing_regime": timing_regime,
        "cold_start": {
            "reported_load_ms_samples": load_ms_samples if load_ms_samples else None,
            "ready_payload": observed_meta,
        },
        "warmup_runs": warmup_runs,
        "memory": {
            "daemon_rss_peak_kb": max(daemon_rss_samples) if daemon_rss_samples else None,
            "engine_rss_peak_kb": max(engine_rss_samples) if engine_rss_samples else None,
            "gpu_before": gpu_before,
            "gpu_after_sweep": gpu_after,
        },
        "predictions": predictions,
    }


def run_transcribe_cli_batch(
    cmd: list[str],
    entries: list[dict[str, Any]],
    *,
    warmup_clips: int,
    repeats: int,
    device_label: str,
    quantization_label: str,
) -> dict[str, Any]:
    """Run transcribe.cpp transcribe-cli in warm persistent --batch --batch-jsonl --batch-size 1 mode."""
    import tempfile

    gpu_before = query_gpu_snapshot()
    warmup_candidates = [e for e in entries if e["subset"] != "silence_edge" and e["duration_s"] <= 10.0] or entries
    warmup_list = [warmup_candidates[i % len(warmup_candidates)] for i in range(warmup_clips)]
    timed_list: list[tuple[int, dict[str, Any]]] = []
    for rep in range(repeats):
        for clip in entries:
            timed_list.append((rep, clip))

    with tempfile.NamedTemporaryFile("w", suffix=".list", delete=False, encoding="utf-8") as tf:
        batch_list_path = Path(tf.name)
        for clip in warmup_list:
            tf.write(clip["_abs_wav"] + "\n")
        for _, clip in timed_list:
            tf.write(clip["_abs_wav"] + "\n")

    full_cmd = cmd + ["--batch", str(batch_list_path), "--batch-jsonl", "--batch-size", "1"]
    t_spawn = time.perf_counter()
    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None and proc.stderr is not None

    load_ms: float | None = None
    cold_ready_ms: float | None = None
    peak_hwm_kb = 0
    peak_rss_kb = 0
    peak_pid_vram = 0
    rows: list[dict[str, Any]] = []
    t_last_line = t_spawn

    try:
        for line in proc.stdout:
            now = time.perf_counter()
            s = line.strip()
            if not s.startswith("{"):
                continue
            obj = json.loads(s)
            if obj.get("type") == "batch_header":
                load_ms = obj.get("load_ms")
                cold_ready_ms = round((now - t_spawn) * 1000.0, 2)
                t_last_line = now
                continue
            wall_ms = round((now - t_last_line) * 1000.0, 2)
            rows.append({"wall_ms": wall_ms, "obj": obj})
            st = read_proc_status_kb(proc.pid)
            if st["vm_hwm_kb"] and st["vm_hwm_kb"] > peak_hwm_kb:
                peak_hwm_kb = st["vm_hwm_kb"]
            if st["vm_rss_kb"] and st["vm_rss_kb"] > peak_rss_kb:
                peak_rss_kb = st["vm_rss_kb"]
            # Sample nvidia-smi VRAM only during warmup so timed clip wall_ms is unpolluted
            if len(rows) <= max(1, len(warmup_list)):
                vram = query_gpu_pid_vram_mib(proc.pid)
                if vram > peak_pid_vram:
                    peak_pid_vram = vram
                t_last_line = time.perf_counter()
            else:
                t_last_line = now
    finally:
        proc.wait(timeout=30)
        stderr_out = proc.stderr.read().strip()
        batch_list_path.unlink(missing_ok=True)

    gpu_after_sweep = query_gpu_snapshot()
    if proc.returncode != 0:
        raise RuntimeError(f"transcribe-cli exited rc={proc.returncode}:\n{stderr_out[-1500:]}")

    # Parse verified active backend from stderr logs
    verified_backend = device_label
    weights_info = ""
    for ln in stderr_out.splitlines():
        if "using selected" in ln or "using backend" in ln:
            verified_backend = ln.split("cohere_v2:")[-1].strip()
        elif "weights copied:" in ln or "weights:" in ln:
            weights_info = ln.split("cohere_v2:")[-1].strip()

    warmup_rows = rows[: len(warmup_list)]
    timed_rows = rows[len(warmup_list) :]

    warmup_runs = []
    for clip, wrow in zip(warmup_list, warmup_rows):
        obj = wrow["obj"]
        infer_ms = round(
            float(obj.get("mel_ms") or 0.0) + float(obj.get("encode_ms") or 0.0) + float(obj.get("decode_ms") or 0.0),
            2,
        )
        warmup_runs.append(
            {
                "clip_id": clip["id"],
                "duration_s": clip["duration_s"],
                "wall_ms": wrow["wall_ms"],
                "infer_ms": infer_ms,
                "mel_ms": obj.get("mel_ms"),
                "encode_ms": obj.get("encode_ms"),
                "decode_ms": obj.get("decode_ms"),
            }
        )

    predictions: list[dict[str, Any]] = []
    for idx, (rep, clip) in enumerate(timed_list):
        if idx < len(timed_rows):
            row = timed_rows[idx]
            obj = row["obj"]
            err = obj.get("error")
            mel_ms = obj.get("mel_ms")
            enc_ms = obj.get("encode_ms")
            dec_ms = obj.get("decode_ms")
            infer_ms = (
                round(float(mel_ms or 0.0) + float(enc_ms or 0.0) + float(dec_ms or 0.0), 2)
                if (mel_ms is not None or enc_ms is not None or dec_ms is not None)
                else None
            )
            predictions.append(
                {
                    "repeat": rep,
                    "id": clip["id"],
                    "subset": clip["subset"],
                    "duration_bucket": clip["duration_bucket"],
                    "duration_s": clip["duration_s"],
                    "accent": clip.get("accent"),
                    "style": clip.get("style"),
                    "reference": clip["reference"],
                    "hypothesis": obj.get("text", ""),
                    "wall_ms": row["wall_ms"],
                    "infer_ms": infer_ms,
                    "mel_ms": mel_ms,
                    "encode_ms": enc_ms,
                    "decode_ms": dec_ms,
                    "ok": err is None,
                    "error": err,
                    "chunks": 1,
                    "used_vad": False,
                    "speech_detected": None,
                }
            )
        else:
            predictions.append(
                {
                    "repeat": rep,
                    "id": clip["id"],
                    "subset": clip["subset"],
                    "duration_bucket": clip["duration_bucket"],
                    "duration_s": clip["duration_s"],
                    "accent": clip.get("accent"),
                    "style": clip.get("style"),
                    "reference": clip["reference"],
                    "hypothesis": "",
                    "wall_ms": 0.0,
                    "infer_ms": None,
                    "ok": False,
                    "error": "missing batch output row",
                    "chunks": 0,
                    "used_vad": False,
                    "speech_detected": None,
                }
            )

    ready_payload = {
        "event": "ready",
        "ok": True,
        "backend": "transcribe.cpp",
        "device": device_label,
        "provider": verified_backend,
        "quantization": quantization_label,
        "load_ms": load_ms,
        "weights_info": weights_info,
    }
    return {
        "timing_regime": "warm_persistent_worker",
        "cold_start": {
            "cold_ready_ms": cold_ready_ms,
            "worker_reported_load_ms": load_ms,
            "first_warmup_clip_wall_ms": warmup_runs[0]["wall_ms"] if warmup_runs else None,
            "ready_payload": ready_payload,
        },
        "warmup_runs": warmup_runs,
        "memory": {
            "worker_rss_after_sweep_kb": peak_rss_kb or None,
            "worker_hwm_peak_kb": peak_hwm_kb or None,
            "gpu_before": gpu_before,
            "gpu_after_sweep": gpu_after_sweep,
            "worker_gpu_vram_peak_mib": peak_pid_vram,
        },
        "predictions": predictions,
        "worker_stderr_tail": stderr_out[-2000:] if stderr_out else "",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run isolated ASR benchmark on the Inkwisp public corpus.")
    parser.add_argument("--run-id", required=True, help="Unique label for this benchmark run")
    parser.add_argument(
        "--adapter",
        required=True,
        choices=[
            "inkwisp-engine-serve",
            "inkwisp-engine-oneshot",
            "inkwisp-runtime",
            "transcribe-cli-batch",
            "worker-jsonl",
            "cli-template",
            "onnx-asr-direct",
        ],
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=default_cache_dir() / "manifest.jsonl",
        help="Path to corpus manifest.jsonl",
    )
    parser.add_argument("--subsets", default="", help="Comma-separated subsets to run (empty = full corpus)")
    parser.add_argument("--language", default="en", help="Language code or 'auto'")
    parser.add_argument("--mode", default="verbatim", choices=["verbatim", "clean"], help="Transcript mode")
    parser.add_argument("--warmup-clips", type=int, default=2, help="Number of warmup clips before timed sweep")
    parser.add_argument("--repeats", type=int, default=1, help="Number of full sweep repeats")
    parser.add_argument("--vad-threshold-s", type=float, default=35.0, help="Enable VAD on clips >= threshold seconds")
    parser.add_argument("--out", type=Path, default=None, help="Output JSON path")
    parser.add_argument("--notes", default="", help="Freeform methodology or configuration note")

    # Adapter-specific flags
    parser.add_argument("--cmd", default="", help="Command string for worker/CLI adapters")
    parser.add_argument("--stdout-format", default="json", choices=["json", "text"])
    parser.add_argument("--raw", action="store_true", help="Pass --raw to inkwisp-runtime")
    parser.add_argument("--standalone", action="store_true", help="Pass --standalone to inkwisp-runtime")
    parser.add_argument("--device-label", default="unknown", help="Device label for transcribe-cli-batch")
    parser.add_argument("--quant-label", default="unknown", help="Quantization label for transcribe-cli-batch")

    # onnx-asr-direct flags
    parser.add_argument("--python", default=sys.executable, help="Python executable for onnx-asr-direct")
    parser.add_argument("--model", default="istupakov/cohere-transcribe-2.0-nano-onnx")
    parser.add_argument("--revision", default="")
    parser.add_argument("--model-path", default="")
    parser.add_argument("--quantization", default="")
    parser.add_argument("--providers", default="CPUExecutionProvider", help="Comma-separated ONNX Runtime providers")
    parser.add_argument("--threads", type=int, default=0, help="ONNX intra-op thread count (0 = default)")
    parser.add_argument("--vad", default="silero-vad", help="VAD model for >vad-threshold-s clips (empty to disable)")
    parser.add_argument("--vad-always", action="store_true", help="Run VAD on all clips regardless of length")

    args = parser.parse_args()

    subsets = [s.strip() for s in args.subsets.split(",") if s.strip()] if args.subsets else None
    entries, is_full_corpus = load_manifest(args.manifest, subsets)
    if not entries:
        print("ERROR: no clips matched manifest/subsets.", file=sys.stderr)
        return 1

    env_meta = collect_sanitized_env()
    t_start_wall = time.time()

    if args.adapter == "inkwisp-engine-serve":
        if not args.cmd:
            raise SystemExit("--cmd is required for inkwisp-engine-serve")
        run_data = run_persistent_worker(
            shlex.split(args.cmd),
            entries,
            protocol="inkwisp-engine-serve",
            language=args.language,
            mode=args.mode,
            warmup_clips=args.warmup_clips,
            repeats=args.repeats,
            vad_threshold_s=args.vad_threshold_s,
        )
    elif args.adapter == "worker-jsonl":
        if not args.cmd:
            raise SystemExit("--cmd is required for worker-jsonl")
        run_data = run_persistent_worker(
            shlex.split(args.cmd),
            entries,
            protocol="worker-jsonl",
            language=args.language,
            mode=args.mode,
            warmup_clips=args.warmup_clips,
            repeats=args.repeats,
            vad_threshold_s=args.vad_threshold_s,
        )
    elif args.adapter == "onnx-asr-direct":
        worker_cfg = {
            "model": args.model,
            "revision": args.revision or None,
            "path": args.model_path or None,
            "quantization": args.quantization or None,
            "providers": [p.strip() for p in args.providers.split(",") if p.strip()],
            "threads": args.threads or None,
            "vad": args.vad or None,
            "vad_threshold_s": args.vad_threshold_s,
            "vad_always": args.vad_always,
        }
        cmd = [args.python, "-u", "-c", ONNX_ASR_WORKER_SCRIPT, json.dumps(worker_cfg)]
        run_data = run_persistent_worker(
            cmd,
            entries,
            protocol="worker-jsonl",
            language=args.language,
            mode=args.mode,
            warmup_clips=args.warmup_clips,
            repeats=args.repeats,
            vad_threshold_s=args.vad_threshold_s,
        )
    elif args.adapter == "inkwisp-engine-oneshot":
        if not args.cmd:
            raise SystemExit("--cmd is required for inkwisp-engine-oneshot")
        base_cmd = shlex.split(args.cmd)
        run_data = run_per_clip_cli(
            lambda clip: base_cmd + [clip["_abs_wav"], "--language", args.language, "--mode", args.mode, "--json"],
            entries,
            timing_regime="cold_oneshot_cli",
            stdout_format="json",
            warmup_clips=0,
            repeats=args.repeats,
        )
    elif args.adapter == "inkwisp-runtime":
        base_cmd = shlex.split(args.cmd or "inkwisp")
        extra_flags = ["--json", "--language", args.language, "--mode", args.mode]
        if args.raw:
            extra_flags.append("--raw")
        if args.standalone:
            extra_flags.append("--standalone")
        run_data = run_per_clip_cli(
            lambda clip: base_cmd + ["transcribe-file", clip["_abs_wav"]] + extra_flags,
            entries,
            timing_regime="cold_standalone_runtime" if args.standalone else "warm_daemon_runtime",
            stdout_format="json",
            warmup_clips=0 if args.standalone else args.warmup_clips,
            repeats=args.repeats,
        )
    elif args.adapter == "transcribe-cli-batch":
        if not args.cmd:
            raise SystemExit("--cmd is required for transcribe-cli-batch")
        run_data = run_transcribe_cli_batch(
            shlex.split(args.cmd),
            entries,
            warmup_clips=args.warmup_clips,
            repeats=args.repeats,
            device_label=args.device_label,
            quantization_label=args.quant_label,
        )
    elif args.adapter == "cli-template":
        if not args.cmd:
            raise SystemExit("--cmd is required for cli-template")
        raw_tokens = shlex.split(args.cmd)
        run_data = run_per_clip_cli(
            lambda clip: [tok.replace("{wav}", clip["_abs_wav"]) for tok in raw_tokens],
            entries,
            timing_regime="cli_per_clip",
            stdout_format=args.stdout_format,
            warmup_clips=args.warmup_clips,
            repeats=args.repeats,
        )
    else:
        raise SystemExit(f"Unsupported adapter: {args.adapter}")

    try:
        env_meta["loadavg_end"] = [round(float(x), 2) for x in os.getloadavg()]
    except OSError:
        env_meta["loadavg_end"] = None

    evaluation = evaluate_predictions(run_data["predictions"])
    failed_clips = [p["id"] for p in run_data["predictions"] if not p.get("ok", True)]

    output: dict[str, Any] = {
        "schema_version": 1,
        "run_id": args.run_id,
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "adapter": args.adapter,
        "timing_regime": run_data["timing_regime"],
        "config": {
            "language": args.language,
            "mode": args.mode,
            "warmup_clips": args.warmup_clips,
            "repeats": args.repeats,
            "vad_threshold_s": args.vad_threshold_s,
            "model": args.model if args.adapter == "onnx-asr-direct" else None,
            "quantization": args.quantization if args.adapter == "onnx-asr-direct" else None,
            "providers": args.providers if args.adapter == "onnx-asr-direct" else None,
            "threads": args.threads if args.adapter == "onnx-asr-direct" else None,
            "vad": args.vad if args.adapter == "onnx-asr-direct" else None,
            "raw": args.raw if args.adapter == "inkwisp-runtime" else None,
            "standalone": args.standalone if args.adapter == "inkwisp-runtime" else None,
            "notes": args.notes,
        },
        "scope": {
            "is_full_corpus": is_full_corpus,
            "subsets_included": sorted({e["subset"] for e in entries}),
            "clips_evaluated": len(entries),
            "total_predictions": len(run_data["predictions"]),
            "failed_clips": failed_clips,
        },
        "elapsed_wall_s": round(time.time() - t_start_wall, 2),
        "environment": env_meta,
        "cold_start": run_data["cold_start"],
        "warmup_runs": run_data["warmup_runs"],
        "memory": run_data["memory"],
        "evaluation": evaluation,
        "predictions": run_data["predictions"],
    }

    out_path = args.out or (default_results_dir() / f"{args.run_id}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Compact CLI report
    ov = evaluation["overall_all_speech"]
    t = ov["timings"]
    acc = ov["accuracy_open_asr"]
    sil = evaluation["silence_edge"]
    print(f"=== Run: {args.run_id} ({run_data['timing_regime']}, mode={args.mode}, full_corpus={is_full_corpus}) ===")
    print(f"  Saved: {out_path}")
    print(
        f"  Cold ready: {run_data['cold_start'].get('cold_ready_ms')} ms | "
        f"Warm speech p50={t['wall_ms']['p50']} ms, p95={t['wall_ms']['p95']} ms, "
        f"agg RTF={t['aggregate_rtf_wall']} ({t['aggregate_rtfx_wall']}x)"
    )
    print(
        f"  Speech micro-WER (open_asr): {acc['wer_pct']}% "
        f"(S={acc['word_subs']} D={acc['word_dels']} I={acc['word_ins']} / {acc['ref_words']}w), "
        f"CER={acc['cer_pct']}%"
    )
    if sil["clips"]:
        print(
            f"  Silence edge: {sil['hallucinated_clips']}/{sil['clips']} hallucinated "
            f"({sil['total_hallucinated_words']} words)"
        )
    if failed_clips:
        print(f"  WARNING: {len(failed_clips)} failed clips: {failed_clips}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
