#!/usr/bin/env python3
"""Reproducible, offline, non-fake CPU vs GPU ASR stage-timing benchmark for Inkwisp.

Measures each stage SEPARATELY on real 16 kHz mono WAV audio clips (never fake
combined or extrapolated numbers):
  - Stage 0 (CPU DSP/VAD): PCM16 load + float32 normalization + 20 ms RMS energy
    framing + silence/pause speech-gate analysis.
  - Stage 1 (CPU Mel): `onnx_asr` NumPy log-mel feature extraction (`_preprocessor`).
  - Stage 2 (Encoder): `encoder-model.{int8,fp16}.onnx` (`_encode`), with strict
    `session.get_providers()` verification.
  - Stage 3 (Decoder): `decoder-model.{int8,fp16}.onnx` autoregressive `_generate`,
    with strict `session.get_providers()` verification and token count.

Supports isolated modes:
  - `dsp-cpu`       : Stage 0 pure-CPU DSP/RMS-VAD only (stdlib only, no ORT needed)
  - `cpu-int8`      : CPU mel + CPU INT8 encoder + CPU INT8 decoder
  - `cuda-fp16`     : CPU mel + CUDA FP16 encoder + CUDA FP16 decoder
  - `hybrid-fp16`   : CPU mel + CUDA FP16 encoder + CPU FP16 decoder
  - `cpu-fp16`      : CPU mel + CPU FP16 encoder + CPU FP16 decoder

Also supports running an external native `transcribe-cli` binary in isolation via
`--native-bin` so native ggml CPU / Vulkan / CUDA stages can be timed cleanly.
"""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import unicodedata
import wave
from pathlib import Path
from typing import Any


def _redact_home(text: str) -> str:
    home = os.path.expanduser("~")
    if home and home != "/" and text.startswith(home):
        return "~" + text[len(home) :]
    return text


def get_process_memory_mib() -> dict[str, float]:
    """Read current RSS and peak RSS (VmHWM) in MiB from /proc/self/status."""
    rss_mib = 0.0
    hwm_mib = 0.0
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss_mib = round(int(line.split()[1]) / 1024.0, 2)
                elif line.startswith("VmHWM:"):
                    hwm_mib = round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return {"rss_mib": rss_mib, "peak_rss_mib": hwm_mib}


def get_process_nvidia_vram_mib(pid: int | None = None) -> float | None:
    """Query current NVIDIA VRAM usage (MiB) for a specific PID via nvidia-smi."""
    target_pid = pid if pid is not None else os.getpid()
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    total = 0.0
    matched = False
    for line in proc.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) == target_pid:
            try:
                total += float(parts[1])
                matched = True
            except ValueError:
                pass
    return round(total, 2) if matched else 0.0


def load_wav_pcm16_mono(path: Path) -> tuple[list[float], int, float]:
    """Load 16-bit PCM mono WAV without third-party dependencies."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        nframes = wf.getnframes()
        if channels != 1 or sampwidth != 2:
            raise ValueError(
                f"Expected mono 16-bit PCM WAV, got channels={channels}, sampwidth={sampwidth}"
            )
        raw = wf.readframes(nframes)
    samples_i16 = array.array("h")
    samples_i16.frombytes(raw)
    if sys.byteorder != "little":
        samples_i16.byteswap()
    scale = 1.0 / 32768.0
    samples_f32 = [s * scale for s in samples_i16]
    duration_s = len(samples_f32) / float(sample_rate) if sample_rate > 0 else 0.0
    return samples_f32, sample_rate, duration_s


def run_cpu_dsp_vad_stage(
    samples: list[float],
    sample_rate: int,
    *,
    frame_ms: int = 20,
    silence_rms_threshold: float = 0.008,
    max_segment_s: float = 35.0,
) -> dict[str, Any]:
    """Pure-CPU DSP + RMS energy VAD + pause-aware chunk boundary stage."""
    t0 = time.perf_counter()
    frame_len = max(1, int(sample_rate * frame_ms / 1000))
    n = len(samples)
    num_frames = (n + frame_len - 1) // frame_len if n > 0 else 0

    voiced_frames = 0
    peak_abs = 0.0
    sum_sq_total = 0.0
    frame_energies: list[float] = []

    for start in range(0, n, frame_len):
        end = min(n, start + frame_len)
        seg_sq = 0.0
        for s in samples[start:end]:
            abs_s = -s if s < 0.0 else s
            if abs_s > peak_abs:
                peak_abs = abs_s
            sq = s * s
            seg_sq += sq
        sum_sq_total += seg_sq
        rms = math.sqrt(seg_sq / max(1, end - start))
        frame_energies.append(rms)
        if rms >= silence_rms_threshold:
            voiced_frames += 1

    # Pause-aware chunk split count (matching <= 35 s windowing policy)
    max_frames_per_chunk = max(1, int(max_segment_s * 1000.0 / frame_ms))
    chunks = 0
    idx = 0
    while idx < len(frame_energies):
        if len(frame_energies) - idx <= max_frames_per_chunk:
            chunks += 1
            break
        # Search backward up to 5 s for lowest-energy pause boundary
        search_back = min(int(5000 / frame_ms), max_frames_per_chunk // 2)
        window_end = idx + max_frames_per_chunk
        window_start = max(idx + 1, window_end - search_back)
        best_pos = min(
            range(window_start, window_end),
            key=lambda p: frame_energies[p],
        )
        chunks += 1
        idx = best_pos

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    overall_rms = math.sqrt(sum_sq_total / n) if n > 0 else 0.0
    duration_s = n / float(sample_rate) if sample_rate > 0 else 0.0
    return {
        "stage": "cpu_dsp_vad",
        "device": "cpu",
        "duration_s": round(duration_s, 4),
        "elapsed_ms": round(elapsed_ms, 3),
        "rtf": round((elapsed_ms / 1000.0) / duration_s, 6) if duration_s > 0 else 0.0,
        "rtfx": round(duration_s / (elapsed_ms / 1000.0), 1) if elapsed_ms > 0 else 0.0,
        "frames": num_frames,
        "voiced_frames": voiced_frames,
        "voiced_ratio": round(voiced_frames / num_frames, 4) if num_frames > 0 else 0.0,
        "overall_rms": round(overall_rms, 6),
        "peak_abs": round(peak_abs, 6),
        "chunks_planned": max(1, chunks) if n > 0 else 0,
        "is_silence": voiced_frames == 0,
    }


def normalize_words_basic(text: str) -> list[str]:
    """Deterministic lowercase word normalizer for quick WER sanity checks."""
    s = unicodedata.normalize("NFKC", text).lower()
    s = re.sub(r"[-/]", " ", s)
    s = re.sub(r"[^a-z0-9'\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.split() if s else []


def compute_word_edits(ref_words: list[str], hyp_words: list[str]) -> tuple[int, int]:
    """Return (levenshtein_word_edits, ref_word_count)."""
    n, m = len(ref_words), len(hyp_words)
    if n == 0:
        return m, 0
    prev = list(range(m + 1))
    curr = [0] * (m + 1)
    for i in range(1, n + 1):
        curr[0] = i
        rw = ref_words[i - 1]
        for j in range(1, m + 1):
            cost = 0 if rw == hyp_words[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev, curr = curr, prev
    return prev[m], n


def load_clips_from_args(
    wav_paths: list[str],
    manifest_path: str | None,
    clip_ids: list[str] | None,
    max_clips: int | None,
    max_duration_s: float | None = None,
) -> list[dict[str, Any]]:
    """Resolve clip list from explicit WAV paths and/or a benchmark manifest.jsonl."""
    clips: list[dict[str, Any]] = []
    if manifest_path:
        mpath = Path(os.path.expanduser(manifest_path))
        wanted = set(clip_ids) if clip_ids else None
        with mpath.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                cid = str(row.get("id", ""))
                if wanted is not None and cid not in wanted:
                    continue
                dur = row.get("duration_s")
                if max_duration_s is not None and dur is not None and float(dur) > max_duration_s:
                    continue
                raw_audio = row.get("audio_relpath") or row.get("audio_path")
                if not raw_audio:
                    raise ValueError(f"Manifest row {cid!r} missing audio_relpath/audio_path")
                audio_p = Path(os.path.expanduser(str(raw_audio)))
                if not audio_p.is_absolute():
                    audio_p = (mpath.parent / audio_p).resolve()
                ref_val = row.get("reference") if "reference" in row else row.get("ref")
                cat_val = row.get("subset") or row.get("category") or "unknown"
                clips.append(
                    {
                        "id": cid or audio_p.stem,
                        "path": audio_p,
                        "ref": ref_val,
                        "category": str(cat_val),
                    }
                )
    for wp in wav_paths:
        p = Path(os.path.expanduser(wp)).resolve()
        clips.append(
            {
                "id": p.stem,
                "path": p,
                "ref": None,
                "category": "explicit",
            }
        )
    if max_clips is not None and max_clips > 0:
        clips = clips[:max_clips]
    if not clips:
        raise ValueError("No audio clips selected; pass --wav or --manifest.")
    return clips


def _summarize_ms(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "min_ms": 0.0, "max_ms": 0.0}
    ordered = sorted(values)
    p95_idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return {
        "mean_ms": round(statistics.mean(ordered), 3),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
    }


def _verify_expected_providers(
    mode: str,
    encoder_providers: list[str],
    decoder_providers: list[str],
) -> tuple[str, str]:
    """Strictly verify active ORT providers so silent CPU fallback is never misreported."""
    enc_active = encoder_providers[0] if encoder_providers else "UNKNOWN"
    dec_active = decoder_providers[0] if decoder_providers else "UNKNOWN"

    if mode in ("cpu-int8", "cpu-fp16"):
        if enc_active != "CPUExecutionProvider" or dec_active != "CPUExecutionProvider":
            raise RuntimeError(
                f"Mode {mode} expected CPUExecutionProvider, got enc={enc_active}, dec={dec_active}"
            )
    elif mode == "cuda-fp16":
        if enc_active != "CUDAExecutionProvider" or dec_active != "CUDAExecutionProvider":
            raise RuntimeError(
                f"Mode {mode} expected CUDAExecutionProvider for both encoder & decoder "
                f"(refusing silent fallback), got enc={enc_active}, dec={dec_active}"
            )
    elif mode == "hybrid-fp16":
        if enc_active != "CUDAExecutionProvider" or dec_active != "CPUExecutionProvider":
            raise RuntimeError(
                f"Mode {mode} expected encoder=CUDAExecutionProvider + decoder=CPUExecutionProvider, "
                f"got enc={enc_active}, dec={dec_active}"
            )
    else:
        raise ValueError(f"Unsupported ORT mode: {mode}")
    return enc_active, dec_active


def run_onnx_stage_benchmark(
    *,
    mode: str,
    model_dir: Path,
    clips: list[dict[str, Any]],
    threads: int,
    language: str,
    warmup_runs: int,
    repeats: int,
) -> dict[str, Any]:
    """Run strictly offline, stage-decomposed ONNX Runtime ASR benchmark."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

    import numpy as np
    import onnxruntime as ort
    import onnx_asr
    from onnx_asr.utils import decode_utf8

    if hasattr(ort, "disable_telemetry_events"):
        ort.disable_telemetry_events()

    avail_providers = list(ort.get_available_providers())

    cuda_opts = {
        "device_id": 0,
        "arena_extend_strategy": "kSameAsRequested",
        "cudnn_conv_algo_search": "HEURISTIC",
    }

    def _make_opts(n_threads: int) -> Any:
        so = ort.SessionOptions()
        so.intra_op_num_threads = n_threads
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.log_severity_level = 3
        return so

    cpu_opts = _make_opts(threads)
    small_opts = _make_opts(min(4, threads))

    preproc_cfg = {
        "sess_options": small_opts,
        "providers": ["CPUExecutionProvider"],
        "use_numpy_preprocessors": True,
    }
    resampler_cfg = {
        "sess_options": small_opts,
        "providers": ["CPUExecutionProvider"],
    }

    if mode == "cpu-int8":
        quant = "int8"
        providers: list[Any] = ["CPUExecutionProvider"]
        asr_cfg: dict[str, Any] | None = {"sess_options": cpu_opts, "providers": providers}
        dec_cfg: dict[str, Any] | None = {"sess_options": cpu_opts, "providers": providers}
    elif mode == "cpu-fp16":
        quant = "fp16"
        providers = ["CPUExecutionProvider"]
        asr_cfg = {"sess_options": cpu_opts, "providers": providers}
        dec_cfg = {"sess_options": cpu_opts, "providers": providers}
    elif mode == "cuda-fp16":
        if "CUDAExecutionProvider" not in avail_providers:
            raise RuntimeError(
                f"CUDAExecutionProvider unavailable in onnxruntime {ort.__version__}: {avail_providers}"
            )
        quant = "fp16"
        providers = [("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"]
        asr_cfg = {"sess_options": small_opts, "providers": providers}
        dec_cfg = {"sess_options": small_opts, "providers": providers}
    elif mode == "hybrid-fp16":
        if "CUDAExecutionProvider" not in avail_providers:
            raise RuntimeError(
                f"CUDAExecutionProvider unavailable in onnxruntime {ort.__version__}: {avail_providers}"
            )
        quant = "fp16"
        providers = [("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"]
        asr_cfg = {"sess_options": small_opts, "providers": providers}
        dec_cfg = {"sess_options": cpu_opts, "providers": ["CPUExecutionProvider"]}
    else:
        raise ValueError(f"Unsupported ORT mode: {mode}")

    t_load0 = time.perf_counter()
    wrapper = onnx_asr.load_model(
        "cohere-transcribe-2.0-nano",
        path=model_dir,
        quantization=quant,
        sess_options=cpu_opts,
        providers=providers,
        asr_config=asr_cfg,
        decoder_config=dec_cfg,
        preprocessor_config=preproc_cfg,
        resampler_config=resampler_cfg,
    )
    load_ms = (time.perf_counter() - t_load0) * 1000.0

    asr_obj = wrapper.asr
    enc_sess = asr_obj._encoder
    dec_sess = asr_obj._decoder
    enc_provs = list(enc_sess.get_providers())
    dec_provs = list(dec_sess.get_providers())
    enc_active, dec_active = _verify_expected_providers(mode, enc_provs, dec_provs)

    prompt = asr_obj._get_prompt(language, verbatim=True)

    def _run_once(samples_f32: list[float], sample_rate: int) -> dict[str, Any]:
        dsp = run_cpu_dsp_vad_stage(samples_f32, sample_rate)
        wf = np.asarray(samples_f32, dtype=np.float32)[None, :]
        wf_len = np.asarray([len(samples_f32)], dtype=np.int64)

        t_mel0 = time.perf_counter()
        features, lengths = asr_obj._preprocessor(wf, wf_len)
        mel_ms = (time.perf_counter() - t_mel0) * 1000.0

        t_enc0 = time.perf_counter()
        embeddings, mask, *_ = asr_obj._encode(features, lengths, ())
        enc_ms = (time.perf_counter() - t_enc0) * 1000.0

        t_dec0 = time.perf_counter()
        pieces: list[bytes] = []
        token_steps = 0
        for _, token, _ in asr_obj._generate(embeddings, mask, prompt):
            token_steps += 1
            if token in asr_obj._pieces:
                pieces.append(asr_obj._pieces[token])
        text = "".join(decode_utf8(pieces)).strip()
        dec_ms = (time.perf_counter() - t_dec0) * 1000.0

        infer_total_ms = mel_ms + enc_ms + dec_ms
        pipeline_total_ms = dsp["elapsed_ms"] + infer_total_ms
        dur_s = dsp["duration_s"]
        return {
            "duration_s": dur_s,
            "dsp_vad_ms": dsp["elapsed_ms"],
            "mel_ms": round(mel_ms, 3),
            "encoder_ms": round(enc_ms, 3),
            "decoder_ms": round(dec_ms, 3),
            "infer_total_ms": round(infer_total_ms, 3),
            "pipeline_total_ms": round(pipeline_total_ms, 3),
            "token_steps": token_steps,
            "ms_per_token": round(dec_ms / token_steps, 3) if token_steps > 0 else 0.0,
            "infer_rtf": round((infer_total_ms / 1000.0) / dur_s, 5) if dur_s > 0 else 0.0,
            "infer_rtfx": round(dur_s / (infer_total_ms / 1000.0), 2) if infer_total_ms > 0 else 0.0,
            "text": text,
        }

    # Preload WAV clips from disk so disk I/O is excluded from compute stage timing
    loaded_clips: list[tuple[dict[str, Any], list[float], int, float]] = []
    for clip in clips:
        samples, sr, dur_s = load_wav_pcm16_mono(clip["path"])
        loaded_clips.append((clip, samples, sr, dur_s))

    # Warmup on first clip (excluded from measured stats)
    warmup_ms_list: list[float] = []
    if warmup_runs > 0 and loaded_clips:
        _, w_samples, w_sr, _ = loaded_clips[0]
        for _ in range(warmup_runs):
            w_res = _run_once(w_samples, w_sr)
            warmup_ms_list.append(w_res["infer_total_ms"])

    clip_results: list[dict[str, Any]] = []
    total_edits = 0
    total_ref_words = 0
    all_dsp_ms: list[float] = []
    all_mel_ms: list[float] = []
    all_enc_ms: list[float] = []
    all_dec_ms: list[float] = []
    all_inf_ms: list[float] = []
    total_audio_s = 0.0
    total_infer_s = 0.0
    total_tokens = 0

    for clip, samples, sr, dur_s in loaded_clips:
        runs = [_run_once(samples, sr) for _ in range(max(1, repeats))]
        # Use median across repeats per clip for clean reporting
        rep_dsp = statistics.median([r["dsp_vad_ms"] for r in runs])
        rep_mel = statistics.median([r["mel_ms"] for r in runs])
        rep_enc = statistics.median([r["encoder_ms"] for r in runs])
        rep_dec = statistics.median([r["decoder_ms"] for r in runs])
        rep_inf = statistics.median([r["infer_total_ms"] for r in runs])
        text = runs[0]["text"]
        toks = runs[0]["token_steps"]

        all_dsp_ms.append(rep_dsp)
        all_mel_ms.append(rep_mel)
        all_enc_ms.append(rep_enc)
        all_dec_ms.append(rep_dec)
        all_inf_ms.append(rep_inf)
        total_audio_s += dur_s
        total_infer_s += rep_inf / 1000.0
        total_tokens += toks

        wer_info: dict[str, Any] = {}
        if clip.get("ref") is not None:
            ref_w = normalize_words_basic(str(clip["ref"]))
            hyp_w = normalize_words_basic(text)
            edits, n_ref = compute_word_edits(ref_w, hyp_w)
            total_edits += edits
            total_ref_words += n_ref
            wer_info = {
                "ref_words": n_ref,
                "word_edits": edits,
                "basic_wer": round(edits / n_ref, 4) if n_ref > 0 else (0.0 if edits == 0 else 1.0),
            }

        clip_results.append(
            {
                "id": clip["id"],
                "category": clip["category"],
                "duration_s": round(dur_s, 3),
                "dsp_vad_ms": round(rep_dsp, 3),
                "mel_ms": round(rep_mel, 3),
                "encoder_ms": round(rep_enc, 3),
                "decoder_ms": round(rep_dec, 3),
                "infer_total_ms": round(rep_inf, 3),
                "infer_rtfx": round(dur_s / (rep_inf / 1000.0), 2) if rep_inf > 0 else 0.0,
                "token_steps": toks,
                "text": text,
                **wer_info,
            }
        )

    mem = get_process_memory_mib()
    vram_mib = get_process_nvidia_vram_mib()
    stage_sum_ms = sum(all_mel_ms) + sum(all_enc_ms) + sum(all_dec_ms)

    return {
        "schema_version": 1,
        "tool": "inkwisp-stage-benchmark",
        "mode": mode,
        "quantization": quant,
        "ort_version": ort.__version__,
        "available_providers": avail_providers,
        "verified_providers": {
            "dsp_vad": "CPU (Python stdlib)",
            "preprocessor_mel": "CPU (NumPy)",
            "encoder": enc_active,
            "decoder": dec_active,
        },
        "model_dir": _redact_home(str(model_dir)),
        "threads": threads,
        "language": language,
        "warmup_runs": warmup_runs,
        "warmup_infer_ms": [round(x, 2) for x in warmup_ms_list],
        "repeats_per_clip": repeats,
        "load_ms": round(load_ms, 2),
        "memory": {
            **mem,
            "nvidia_vram_mib": vram_mib,
        },
        "aggregate": {
            "clips": len(clip_results),
            "total_audio_s": round(total_audio_s, 3),
            "total_infer_s": round(total_infer_s, 4),
            "corpus_rtf": round(total_infer_s / total_audio_s, 5) if total_audio_s > 0 else 0.0,
            "corpus_rtfx": round(total_audio_s / total_infer_s, 2) if total_infer_s > 0 else 0.0,
            "total_decoder_tokens": total_tokens,
            "stage_shares_pct": {
                "mel_cpu": round(100.0 * sum(all_mel_ms) / stage_sum_ms, 2) if stage_sum_ms > 0 else 0.0,
                "encoder": round(100.0 * sum(all_enc_ms) / stage_sum_ms, 2) if stage_sum_ms > 0 else 0.0,
                "decoder": round(100.0 * sum(all_dec_ms) / stage_sum_ms, 2) if stage_sum_ms > 0 else 0.0,
            },
            "basic_micro_wer": (
                round(total_edits / total_ref_words, 4) if total_ref_words > 0 else None
            ),
            "total_ref_words": total_ref_words,
            "total_word_edits": total_edits,
        },
        "stage_stats_ms": {
            "dsp_vad_cpu": _summarize_ms(all_dsp_ms),
            "mel_cpu": _summarize_ms(all_mel_ms),
            "encoder": _summarize_ms(all_enc_ms),
            "decoder": _summarize_ms(all_dec_ms),
            "infer_total": _summarize_ms(all_inf_ms),
        },
        "clips": clip_results,
    }


def run_dsp_only_benchmark(clips: list[dict[str, Any]], repeats: int) -> dict[str, Any]:
    """Run Stage 0 pure-CPU DSP/VAD benchmark without requiring onnxruntime."""
    clip_results: list[dict[str, Any]] = []
    all_ms: list[float] = []
    total_audio_s = 0.0
    total_dsp_s = 0.0

    for clip in clips:
        samples, sr, dur_s = load_wav_pcm16_mono(clip["path"])
        runs = [run_cpu_dsp_vad_stage(samples, sr) for _ in range(max(1, repeats))]
        med_ms = statistics.median([r["elapsed_ms"] for r in runs])
        first = runs[0]
        all_ms.append(med_ms)
        total_audio_s += dur_s
        total_dsp_s += med_ms / 1000.0
        clip_results.append(
            {
                "id": clip["id"],
                "category": clip["category"],
                "duration_s": round(dur_s, 3),
                "dsp_vad_ms": round(med_ms, 3),
                "rtfx": round(dur_s / (med_ms / 1000.0), 1) if med_ms > 0 else 0.0,
                "voiced_ratio": first["voiced_ratio"],
                "chunks_planned": first["chunks_planned"],
                "is_silence": first["is_silence"],
            }
        )

    return {
        "schema_version": 1,
        "tool": "inkwisp-stage-benchmark",
        "mode": "dsp-cpu",
        "verified_providers": {"dsp_vad": "CPU (Python stdlib)"},
        "memory": get_process_memory_mib(),
        "aggregate": {
            "clips": len(clip_results),
            "total_audio_s": round(total_audio_s, 3),
            "total_dsp_s": round(total_dsp_s, 4),
            "dsp_rtf": round(total_dsp_s / total_audio_s, 6) if total_audio_s > 0 else 0.0,
            "dsp_rtfx": round(total_audio_s / total_dsp_s, 1) if total_dsp_s > 0 else 0.0,
        },
        "stage_stats_ms": {"dsp_vad_cpu": _summarize_ms(all_ms)},
        "clips": clip_results,
    }


def format_human(report: dict[str, Any]) -> str:
    lines: list[str] = [
        f"Inkwisp Stage Benchmark | mode={report['mode']}",
        "=" * 68,
        f"Providers : {report['verified_providers']}",
    ]
    if "load_ms" in report:
        lines.append(
            f"Load      : {report['load_ms']} ms | warmup={report.get('warmup_infer_ms', [])} ms | "
            f"RSS={report['memory']['rss_mib']} MiB (peak {report['memory']['peak_rss_mib']} MiB) | "
            f"VRAM={report['memory'].get('nvidia_vram_mib')} MiB"
        )
    agg = report["aggregate"]
    if report["mode"] == "dsp-cpu":
        lines.append(
            f"Aggregate : {agg['clips']} clips ({agg['total_audio_s']} s audio) -> "
            f"{agg['total_dsp_s']*1000:.2f} ms total ({agg['dsp_rtfx']}x RT)"
        )
    else:
        shares = agg["stage_shares_pct"]
        wer_str = f" | basic_micro_WER={agg['basic_micro_wer']*100:.2f}%" if agg["basic_micro_wer"] is not None else ""
        lines.append(
            f"Aggregate : {agg['clips']} clips ({agg['total_audio_s']} s audio) -> "
            f"{agg['total_infer_s']:.3f} s total | {agg['corpus_rtfx']}x RT (RTF={agg['corpus_rtf']}){wer_str}"
        )
        lines.append(
            f"Shares    : mel(CPU)={shares['mel_cpu']}% | encoder={shares['encoder']}% | decoder={shares['decoder']}%"
        )
        ss = report["stage_stats_ms"]
        lines.append(
            f"Per-clip p50: dsp={ss['dsp_vad_cpu']['p50_ms']} ms | mel={ss['mel_cpu']['p50_ms']} ms | "
            f"enc={ss['encoder']['p50_ms']} ms | dec={ss['decoder']['p50_ms']} ms | "
            f"infer={ss['infer_total']['p50_ms']} ms"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reproducible offline CPU vs GPU stage-decomposed ASR benchmark."
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["dsp-cpu", "cpu-int8", "cpu-fp16", "cuda-fp16", "hybrid-fp16"],
        help="Isolated execution mode to measure.",
    )
    parser.add_argument("--wav", action="append", default=[], help="Explicit 16 kHz mono WAV clip path.")
    parser.add_argument("--manifest", default=None, help="Optional benchmark manifest.jsonl path.")
    parser.add_argument(
        "--clip-id",
        action="append",
        default=None,
        help="Filter manifest to specific clip id(s) (repeatable).",
    )
    parser.add_argument("--max-clips", type=int, default=None, help="Optional clip count cap.")
    parser.add_argument(
        "--max-duration-s",
        type=float,
        default=None,
        help="Optional duration cap in seconds (defaults to 35.0 for single-pass ONNX modes).",
    )
    parser.add_argument(
        "--model-dir",
        default="~/.cache/inkwisp/models/cohere-transcribe-2.0-nano-onnx/6ce832f4e483165db459b89e41fddb5fa764778f",
        help="Local offline ONNX model directory.",
    )
    parser.add_argument("--threads", type=int, default=8, help="CPU intra-op thread count.")
    parser.add_argument("--language", default="en", help="Language code (e.g. en).")
    parser.add_argument("--warmup", type=int, default=1, help="Warmup runs before measurement.")
    parser.add_argument("--repeats", type=int, default=1, help="Measured repeats per clip.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    parser.add_argument("--output", default=None, help="Optional path to save JSON report.")
    args = parser.parse_args(argv)

    max_dur = args.max_duration_s
    if max_dur is None and args.mode != "dsp-cpu":
        max_dur = 35.0

    clips = load_clips_from_args(
        args.wav, args.manifest, args.clip_id, args.max_clips, max_duration_s=max_dur
    )

    if args.mode == "dsp-cpu":
        report = run_dsp_only_benchmark(clips, repeats=args.repeats)
    else:
        report = run_onnx_stage_benchmark(
            mode=args.mode,
            model_dir=Path(os.path.expanduser(args.model_dir)),
            clips=clips,
            threads=args.threads,
            language=args.language,
            warmup_runs=args.warmup,
            repeats=args.repeats,
        )

    if args.output:
        out_p = Path(os.path.expanduser(args.output))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
