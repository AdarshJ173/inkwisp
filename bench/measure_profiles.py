#!/usr/bin/env python3
"""Developer-only, explicit hardware calibration. Never run at app startup.

Reuses the public benchmark scorer and the real daemon/CLI. Each run uses a
private socket, fresh settings, no input devices, no clipboard and no network.
Only aggregates belong in the repository. The underlying WAVs are public.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PROFILES = {
    "q4-dgpu": ("native", "q4_k_m", "vulkan:dgpu"),
    "q8-dgpu": ("native", "q8_0", "vulkan:dgpu"),
    "tiny-b4": ("tinyasr", "int4", "cpu"),
    "tiny-b1": ("tinyasr", "int4", "cpu"),
    "tiny-b6": ("tinyasr", "int4", "cpu"),
    "q4-igpu": ("native", "q4_k_m", "vulkan:igpu"),
    "q8-igpu": ("native", "q8_0", "vulkan:igpu"),
    "q4-cpu": ("native", "q4_k_m", "cpu"),
    "q8-cpu": ("native", "q8_0", "cpu"),
    "onnx-int8": ("onnx", "int8", "cpu"),
    "onnx-fp16": ("onnx", "fp16", "cuda"),
    "onnx-hybrid": ("onnx", "fp16", "hybrid"),
    "q4-cuda": ("native", "q4_k_m", "cuda"),
    "q8-cuda": ("native", "q8_0", "cuda"),
}


def aggregate(path, status):
    report = json.loads(path.read_text())
    rows = report["predictions"]
    evaluation = report["evaluation"]
    speech = evaluation["overall_all_speech"]
    timing = speech["timings"]
    quality = speech["accuracy_open_asr"]
    silence = evaluation["silence_edge"]
    repeats = report["config"]["repeats"]
    if (report["scope"]["failed_clips"] or len(rows) != 40 * repeats or
            quality["ref_words"] != 926 * repeats or silence["clips"] != 3 * repeats):
        raise ValueError("Incomplete corpus or failed inference")
    short = evaluation["by_duration_bucket"]["short_lt4s"]["timings"]
    assert short["clips"] == 10 * repeats
    return {
        "provider": status["provider"],
        "repeats": repeats,
        "load_ms": round(status["cold_start_ms"], 2),
        "short_ms": short["wall_ms"]["p50"],
        "short_p95_ms": short["wall_ms"]["p95"],
        "p50_ms": timing["wall_ms"]["p50"],
        "p95_ms": timing["wall_ms"]["p95"],
        "speed_x": timing["aggregate_rtfx_wall"],
        "preprocess_long_ms": round(statistics.median(
            p["preprocess_ms"] for p in rows if p["duration_bucket"] == "long_gt35s"), 3),
        "wer_pct": quality["wer_pct"],
        "errors": quality["word_edits"],
        "ref_words": quality["ref_words"],
        "false_outputs": silence["hallucinated_clips"],
        "silent_clips": silence["clips"],
        "engine_rss_mib": round(report["memory"]["engine_rss_peak_kb"] / 1024, 1),
    }


def measure(binary, name, repeats, out, native_worker=None):
    backend, quant, device = PROFILES[name]
    with tempfile.TemporaryDirectory(prefix="iw-profile-") as directory:
        base = Path(directory)
        cfg = base / "config.toml"
        settings = f'[engine]\nbackend="{backend}"\nquantization="{quant}"\ndevice="{device}"\n'
        if backend == "tinyasr":
            settings += f'tiny_beam={int(name[-1])}\nthreads=4\n'
        elif backend == "onnx":
            settings += 'threads=6\n'
        elif native_worker is not None:
            settings += f'command={json.dumps(str(native_worker.resolve()))}\n'
        cfg.write_text(settings)
        env = {k: v for k, v in os.environ.items() if not k.startswith("INKWISP_") or k in
               {"INKWISP_MODELS_DIR", "INKWISP_BENCH_CORPUS_DIR"}}
        env.update(INKWISP_CONFIG=str(cfg), INKWISP_CONTROL_SOCK=str(base / "control.sock"),
                   HF_HUB_OFFLINE="1", RUST_LOG="error")
        daemon = subprocess.Popen([binary, "daemon"], env=env, stdin=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and daemon.poll() is None:
                reply = subprocess.run([binary, "status", "--json"], env=env, capture_output=True)
                if not reply.returncode:
                    status = json.loads(reply.stdout)
                    if status["engine_ready"]:
                        break
                time.sleep(0.06)
            else:
                raise RuntimeError(f"Could not start {name}; check installed weights and drivers")
            assert status["backend"] == backend and status["quantization"] == quant
            if status["device"] != device:
                raise RuntimeError(f"Unexpected device: {status['device']} instead of {device}")
            result = out / f"{name}.json"
            subprocess.run([sys.executable, str(ROOT / "bench/run_benchmark.py"),
                "--run-id", name, "--adapter", "inkwisp-runtime", "--cmd", shlex.quote(str(binary)),
                "--mode", "clean", "--warmup-clips", "3", "--repeats", str(repeats),
                "--out", result], check=True, env=env, stdout=subprocess.DEVNULL)
            return aggregate(result, status)
        finally:
            if daemon.poll() is None:
                daemon.terminate()
            try:
                daemon.wait(timeout=6)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", nargs="+", choices=PROFILES)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/inkwisp")
    parser.add_argument("--native-worker", type=Path, help="e.g. separate CUDA-enabled build")
    parser.add_argument("--out", type=Path, default=ROOT / "target/profile-runs")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for name in args.profiles:
        data = measure(args.binary.resolve(), name, args.repeats, args.out, args.native_worker)
        print(name, json.dumps(data, separators=(",", ":")), flush=True)
        (args.out / f"{name}.summary.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
