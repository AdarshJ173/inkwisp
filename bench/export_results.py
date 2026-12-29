#!/usr/bin/env python3
"""Export sanitized per-sample JSON/CSV and summary tables to bench/results/.

Enforces strict privacy checks: strips any local filesystem paths, usernames, or
hostnames, and refuses to write if any sensitive pattern remains.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import Any

from metrics import compute_wer_cer

CORPUS_NAME = "inkwisp-public-asr-bench-v1"

CSV_COLUMNS = [
    "run_id",
    "corpus_name",
    "clip_id",
    "subset",
    "duration_bucket",
    "accent",
    "style",
    "mode",
    "language",
    "verified_provider",
    "device",
    "quantization",
    "duration_s",
    "ref_words",
    "word_subs",
    "word_dels",
    "word_ins",
    "wer_open_asr",
    "wer_basic",
    "cer_open_asr",
    "wall_ms",
    "infer_ms",
    "rtf_wall",
    "chunks",
    "ok",
    "speech_detected",
    "reference_text",
    "hypothesis_text",
]

SUMMARY_COLUMNS = [
    "run_id",
    "corpus_name",
    "timing_regime",
    "is_full_corpus",
    "clips_evaluated",
    "mode",
    "language",
    "verified_provider",
    "device",
    "quantization",
    "threads",
    "cold_ready_ms",
    "worker_load_ms",
    "warm_speech_p50_ms",
    "warm_speech_p95_ms",
    "warm_speech_mean_ms",
    "agg_rtf_wall",
    "agg_rtfx_wall",
    "agg_rtf_infer",
    "agg_rtfx_infer",
    "all_speech_ref_words",
    "all_speech_wer_open_asr_pct",
    "all_speech_wer_basic_pct",
    "all_speech_cer_open_asr_pct",
    "librispeech_wer_pct",
    "monsoon_enin_wer_pct",
    "monsoon_enin_no_fillers_wer_pct",
    "uk_ie_wer_pct",
    "long_gt35s_wer_pct",
    "silence_hallucinated_clips",
    "silence_total_clips",
    "silence_hallucinated_words",
    "peak_rss_mib",
    "peak_gpu_vram_mib",
    "gpu_temp_start_c",
    "gpu_temp_end_c",
    "loadavg_1m_start",
    "loadavg_1m_end",
]


def _forbidden_patterns() -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, re.Pattern[str]]] = [
        ("unix_home_path", re.compile(r"/home/[A-Za-z0-9._-]+")),
        ("macos_home_path", re.compile(r"/Users/[A-Za-z0-9._-]+")),
        ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ]
    user = getpass.getuser()
    if user and len(user) >= 3:
        patterns.append(("current_user", re.compile(rf"\b{re.escape(user)}\b", re.IGNORECASE)))
    host = socket.gethostname().split(".")[0]
    if host and len(host) >= 3 and host.lower() != "localhost":
        patterns.append(("hostname", re.compile(rf"\b{re.escape(host)}\b", re.IGNORECASE)))
    return patterns


def assert_sanitized(text: str, label: str) -> None:
    for name, pat in _forbidden_patterns():
        m = pat.search(text)
        if m:
            raise ValueError(f"Privacy check failed ({name}: {m.group(0)!r}) while exporting {label}")


def extract_provider_info(raw: dict[str, Any]) -> tuple[str, str, str, int | None]:
    rp = (raw.get("cold_start") or {}).get("ready_payload") or {}
    cfg = raw.get("config") or {}
    device = str(rp.get("device") or cfg.get("device") or "unknown")
    quant = str(rp.get("quantization") or cfg.get("quantization") or "unknown")
    threads = rp.get("threads") if rp.get("threads") is not None else cfg.get("threads")
    provider = rp.get("provider")
    if not provider and rp.get("active_session_providers"):
        provider = json.dumps(rp["active_session_providers"], separators=(",", ":"))
    if not provider:
        provider = cfg.get("providers") or "unknown"
    return str(provider), device, quant, int(threads) if threads else None


def sanitize_ready_payload(rp: dict[str, Any]) -> dict[str, Any]:
    """Keep only verified non-path metadata from worker ready payload."""
    keep = {
        "event",
        "ok",
        "protocol_version",
        "model",
        "model_id",
        "base_model_id",
        "model_revision",
        "device",
        "provider",
        "encoder_provider",
        "decoder_provider",
        "active_session_providers",
        "available_ort_providers",
        "quantization",
        "threads",
        "load_ms",
        "warmup_ms",
        "rss_mb",
        "vad",
        "backend",
        "gpu_name",
        "vulkan_device",
    }
    return {k: v for k, v in rp.items() if k in keep}


def export_one(raw_path: Path, out_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    run_id = raw["run_id"]
    cfg = raw.get("config") or {}
    provider, device, quant, threads = extract_provider_info(raw)
    mode = str(cfg.get("mode") or "unknown")
    language = str(cfg.get("language") or "en")

    per_sample: list[dict[str, Any]] = []
    for p in raw.get("predictions", []):
        ref = p.get("reference", "")
        hyp = p.get("hypothesis", "")
        m_open = compute_wer_cer(ref, hyp, "open_asr")
        m_basic = compute_wer_cer(ref, hyp, "basic")
        dur_s = float(p.get("duration_s") or 0.0)
        wall_ms = p.get("wall_ms")
        infer_ms = p.get("infer_ms")
        if wall_ms is not None and infer_ms is not None and float(wall_ms) + 0.5 < float(infer_ms):
            raise ValueError(
                f"Timing integrity check failed on {run_id}/{p['id']}: "
                f"wall_ms ({wall_ms}) < infer_ms ({infer_ms})"
            )
        rtf_wall = round((float(wall_ms) / 1000.0) / dur_s, 5) if wall_ms is not None and dur_s > 0 else None
        per_sample.append(
            {
                "run_id": run_id,
                "corpus_name": CORPUS_NAME,
                "clip_id": p["id"],
                "subset": p["subset"],
                "duration_bucket": p["duration_bucket"],
                "accent": p.get("accent") or "",
                "style": p.get("style") or "",
                "mode": mode,
                "language": language,
                "verified_provider": provider,
                "device": device,
                "quantization": quant,
                "duration_s": dur_s,
                "ref_words": m_open["ref_words"],
                "word_subs": m_open["word_subs"],
                "word_dels": m_open["word_dels"],
                "word_ins": m_open["word_ins"],
                "wer_open_asr": m_open["wer"],
                "wer_basic": m_basic["wer"],
                "cer_open_asr": m_open["cer"],
                "wall_ms": wall_ms,
                "infer_ms": p.get("infer_ms"),
                "rtf_wall": rtf_wall,
                "chunks": p.get("chunks"),
                "ok": bool(p.get("ok", True)),
                "speech_detected": p.get("speech_detected"),
                "reference_text": ref,
                "hypothesis_text": hyp,
            }
        )

    cold = raw.get("cold_start") or {}
    mem = raw.get("memory") or {}
    env = raw.get("environment") or {}
    sanitized_doc = {
        "schema_version": 1,
        "corpus_name": CORPUS_NAME,
        "run_id": run_id,
        "timestamp_utc": raw.get("timestamp_utc"),
        "adapter": raw.get("adapter"),
        "timing_regime": raw.get("timing_regime"),
        "verified_provider": provider,
        "device": device,
        "quantization": quant,
        "threads": threads,
        "config": {
            "language": language,
            "mode": mode,
            "warmup_clips": cfg.get("warmup_clips"),
            "repeats": cfg.get("repeats"),
            "vad_threshold_s": cfg.get("vad_threshold_s"),
            "raw": cfg.get("raw"),
            "standalone": cfg.get("standalone"),
            "notes": cfg.get("notes") or "",
        },
        "scope": raw.get("scope"),
        "environment": env,
        "cold_start": {
            "cold_ready_ms": cold.get("cold_ready_ms"),
            "worker_reported_load_ms": cold.get("worker_reported_load_ms"),
            "worker_reported_warmup_ms": cold.get("worker_reported_warmup_ms"),
            "first_warmup_clip_wall_ms": cold.get("first_warmup_clip_wall_ms"),
            "reported_load_ms_samples": cold.get("reported_load_ms_samples"),
            "ready_payload": sanitize_ready_payload(cold.get("ready_payload") or {}),
        },
        "memory": mem,
        "evaluation": raw.get("evaluation"),
        "per_sample": per_sample,
    }

    json_text = json.dumps(sanitized_doc, indent=2, ensure_ascii=False) + "\n"
    assert_sanitized(json_text, f"{run_id}.json")

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{run_id}.json").write_text(json_text, encoding="utf-8")

    csv_path = out_dir / f"{run_id}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in per_sample:
            writer.writerow(row)
    assert_sanitized(csv_path.read_text(encoding="utf-8"), f"{run_id}.csv")

    ev = raw["evaluation"]
    ov_t = ev["overall_all_speech"]["timings"]
    ov_oa = ev["overall_all_speech"]["accuracy_open_asr"]
    ov_ba = ev["overall_all_speech"]["accuracy_basic"]
    by_sub = ev.get("by_subset") or {}
    sil = ev.get("silence_edge") or {}

    def sub_wer(name: str, key: str = "accuracy_open_asr") -> float | None:
        s = by_sub.get(name)
        if not s or key not in s:
            return None
        return s[key].get("wer_pct")

    rss_kb = mem.get("worker_hwm_peak_kb") or mem.get("engine_rss_peak_kb")
    g_bef = mem.get("gpu_before") or {}
    g_aft = mem.get("gpu_after_sweep") or {}
    summary_row = {
        "run_id": run_id,
        "corpus_name": CORPUS_NAME,
        "timing_regime": raw.get("timing_regime"),
        "is_full_corpus": (raw.get("scope") or {}).get("is_full_corpus"),
        "clips_evaluated": (raw.get("scope") or {}).get("clips_evaluated"),
        "mode": mode,
        "language": language,
        "verified_provider": provider,
        "device": device,
        "quantization": quant,
        "threads": threads,
        "cold_ready_ms": cold.get("cold_ready_ms"),
        "worker_load_ms": cold.get("worker_reported_load_ms"),
        "warm_speech_p50_ms": ov_t["wall_ms"]["p50"],
        "warm_speech_p95_ms": ov_t["wall_ms"]["p95"],
        "warm_speech_mean_ms": ov_t["wall_ms"]["mean"],
        "agg_rtf_wall": ov_t["aggregate_rtf_wall"],
        "agg_rtfx_wall": ov_t["aggregate_rtfx_wall"],
        "agg_rtf_infer": ov_t["aggregate_rtf_infer"],
        "agg_rtfx_infer": ov_t["aggregate_rtfx_infer"],
        "all_speech_ref_words": ov_oa["ref_words"],
        "all_speech_wer_open_asr_pct": ov_oa["wer_pct"],
        "all_speech_wer_basic_pct": ov_ba["wer_pct"],
        "all_speech_cer_open_asr_pct": ov_oa["cer_pct"],
        "librispeech_wer_pct": sub_wer("librispeech_clean"),
        "monsoon_enin_wer_pct": sub_wer("monsoon_en_in"),
        "monsoon_enin_no_fillers_wer_pct": sub_wer("monsoon_en_in", "accuracy_no_fillers"),
        "uk_ie_wer_pct": sub_wer("uk_ireland_dialects"),
        "long_gt35s_wer_pct": sub_wer("long_gt35s"),
        "silence_hallucinated_clips": sil.get("hallucinated_clips"),
        "silence_total_clips": sil.get("clips"),
        "silence_hallucinated_words": sil.get("total_hallucinated_words"),
        "peak_rss_mib": round(rss_kb / 1024.0, 1) if rss_kb else None,
        "peak_gpu_vram_mib": mem.get("worker_gpu_vram_peak_mib"),
        "gpu_temp_start_c": g_bef.get("temperature_c"),
        "gpu_temp_end_c": g_aft.get("temperature_c"),
        "loadavg_1m_start": (env.get("loadavg_start") or [None])[0],
        "loadavg_1m_end": (env.get("loadavg_end") or [None])[0],
    }
    return summary_row, per_sample


def main() -> int:
    parser = argparse.ArgumentParser(description="Export sanitized per-sample JSON/CSV results to bench/results/.")
    parser.add_argument("inputs", nargs="+", type=Path, help="Raw run_benchmark.py .json result files")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "results",
        help="Destination directory (default: bench/results)",
    )
    args = parser.parse_args()

    summaries: list[dict[str, Any]] = []
    for p in args.inputs:
        srow, _ = export_one(p, args.out_dir)
        summaries.append(srow)

    summary_json = json.dumps({"corpus_name": CORPUS_NAME, "runs": summaries}, indent=2) + "\n"
    assert_sanitized(summary_json, "summary.json")
    (args.out_dir / "summary.json").write_text(summary_json, encoding="utf-8")

    summary_csv = args.out_dir / "summary.csv"
    with summary_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        for row in summaries:
            writer.writerow(row)
    assert_sanitized(summary_csv.read_text(encoding="utf-8"), "summary.csv")

    print(f"Exported {len(summaries)} sanitized run(s) to {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
