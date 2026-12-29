#!/usr/bin/env python3
"""Score external prediction JSONL files or summarize saved benchmark JSON results into Markdown."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from metrics import evaluate_predictions
from prepare_corpus import default_cache_dir


def fmt(val: Any, suffix: str = "") -> str:
    if val is None:
        return "n/a"
    return f"{val}{suffix}"


def score_jsonl(manifest_path: Path, predictions_path: Path, run_id: str, mode: str) -> dict[str, Any]:
    manifest = {
        e["id"]: e
        for e in (json.loads(ln) for ln in manifest_path.read_text(encoding="utf-8").splitlines() if ln.strip())
    }
    preds: list[dict[str, Any]] = []
    for ln in predictions_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        p = json.loads(ln)
        cid = p["id"]
        if cid not in manifest:
            raise ValueError(f"Prediction id {cid!r} not found in manifest {manifest_path}")
        m = manifest[cid]
        preds.append(
            {
                "id": cid,
                "subset": m["subset"],
                "duration_bucket": m["duration_bucket"],
                "duration_s": m["duration_s"],
                "accent": m.get("accent"),
                "style": m.get("style"),
                "reference": m["reference"],
                "hypothesis": p.get("hypothesis", p.get("text", "")),
                "wall_ms": p.get("wall_ms"),
                "infer_ms": p.get("infer_ms"),
                "speech_detected": p.get("speech_detected"),
            }
        )
    all_subsets = {e["subset"] for e in manifest.values()}
    seen_subsets = {p["subset"] for p in preds}
    return {
        "run_id": run_id,
        "timing_regime": "external_jsonl",
        "config": {"mode": mode},
        "scope": {
            "is_full_corpus": len(preds) >= len(manifest) and seen_subsets >= all_subsets,
            "subsets_included": sorted(seen_subsets),
            "clips_evaluated": len(preds),
        },
        "cold_start": {},
        "memory": {},
        "evaluation": evaluate_predictions(preds),
    }


def render_markdown_tables(results: list[dict[str, Any]]) -> str:
    lines: list[str] = []

    # 1. Headline summary table
    lines.append("### Overall Summary (Cold Load Separated from Warm Transcription)")
    lines.append("")
    lines.append(
        "| Run ID | Scope | Mode | Cold Ready (ms) | Warm p50 (ms) | Warm p95 (ms) | "
        "Agg RTF (RTFx) | All Speech WER | LibriSpeech WER | Monsoon en-IN WER | "
        "UK/IE WER | Long >35s WER | Silence Halluc. | Peak RSS (MiB) | Peak GPU VRAM (MiB) |"
    )
    lines.append(
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: | ---: |"
    )
    for r in results:
        scope = r.get("scope", {})
        scope_str = "full (40)" if scope.get("is_full_corpus") else f"SUBSET ({scope.get('clips_evaluated')})"
        mode = r.get("config", {}).get("mode", "n/a")
        cold = r.get("cold_start", {}).get("cold_ready_ms")
        ev = r["evaluation"]
        ov_t = ev["overall_all_speech"]["timings"]
        ov_a = ev["overall_all_speech"]["accuracy_open_asr"]
        by_sub = ev["by_subset"]

        def sub_wer(name: str) -> str:
            if name not in by_sub or "accuracy_open_asr" not in by_sub[name]:
                return "n/a"
            return fmt(by_sub[name]["accuracy_open_asr"]["wer_pct"], "%")

        sil = ev.get("silence_edge", {})
        sil_str = (
            f"{sil['hallucinated_clips']}/{sil['clips']} ({sil['total_hallucinated_words']}w)"
            if sil.get("clips")
            else "n/a"
        )

        mem = r.get("memory", {})
        rss_kb = mem.get("worker_hwm_peak_kb") or mem.get("engine_rss_peak_kb")
        rss_mib = round(rss_kb / 1024.0, 1) if rss_kb else None
        vram = mem.get("worker_gpu_vram_peak_mib")

        rtf_str = (
            f"{ov_t['aggregate_rtf_wall']:.4f} ({ov_t['aggregate_rtfx_wall']}x)"
            if ov_t.get("aggregate_rtf_wall") is not None
            else "n/a"
        )

        lines.append(
            f"| `{r['run_id']}` | {scope_str} | {mode} | {fmt(cold)} | "
            f"{fmt(ov_t['wall_ms']['p50'])} | {fmt(ov_t['wall_ms']['p95'])} | {rtf_str} | "
            f"{fmt(ov_a['wer_pct'], '%')} | {sub_wer('librispeech_clean')} | {sub_wer('monsoon_en_in')} | "
            f"{sub_wer('uk_ireland_dialects')} | {sub_wer('long_gt35s')} | {sil_str} | "
            f"{fmt(rss_mib)} | {fmt(vram)} |"
        )

    # 2. Duration bucket breakdown
    lines.append("")
    lines.append("### Warm Latency & RTF by Audio Duration Bucket")
    lines.append("")
    lines.append(
        "| Run ID | Short <4s p50/p95 (ms) | Medium 4-15s p50/p95 (ms) | "
        "Long 15-35s mean (ms) | Long >35s mean (ms) / RTFx | Silence p50 (ms) |"
    )
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
    for r in results:
        buckets = r["evaluation"].get("by_duration_bucket", {})

        def p50_p95(name: str) -> str:
            b = buckets.get(name)
            if not b:
                return "n/a"
            w = b["timings"]["wall_ms"]
            return f"{fmt(w['p50'])} / {fmt(w['p95'])}"

        def mean_only(name: str) -> str:
            b = buckets.get(name)
            if not b:
                return "n/a"
            return fmt(b["timings"]["wall_ms"]["mean"])

        def long_gt35_str() -> str:
            b = buckets.get("long_gt35s")
            if not b:
                return "n/a"
            t = b["timings"]
            return f"{fmt(t['wall_ms']['mean'])} ({fmt(t['aggregate_rtfx_wall'], 'x')})"

        def sil_p50() -> str:
            b = buckets.get("silence_edge")
            if not b:
                return "n/a"
            return fmt(b["timings"]["wall_ms"]["p50"])

        lines.append(
            f"| `{r['run_id']}` | {p50_p95('short_lt4s')} | {p50_p95('medium_4_15s')} | "
            f"{mean_only('long_15_35s')} | {long_gt35_str()} | {sil_p50()} |"
        )

    # 3. Normalizer & mode diagnostic table
    lines.append("")
    lines.append("### Accuracy Normalizer & Mode Diagnostics (Micro-WER / CER)")
    lines.append("")
    lines.append(
        "| Run ID | Mode | All Speech `open_asr` WER (S/D/I) | All Speech `basic` WER | "
        "All Speech CER | Monsoon `open_asr` WER | Monsoon `no_fillers` WER (diag.) |"
    )
    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | ---: |")
    for r in results:
        mode = r.get("config", {}).get("mode", "n/a")
        ov = r["evaluation"]["overall_all_speech"]
        oa = ov["accuracy_open_asr"]
        ba = ov["accuracy_basic"]
        sdi = f"{oa['wer_pct']}% ({oa['word_subs']}/{oa['word_dels']}/{oa['word_ins']} of {oa['ref_words']}w)" if oa["wer_pct"] is not None else "n/a"
        mn = r["evaluation"]["by_subset"].get("monsoon_en_in")
        mn_oa = fmt(mn["accuracy_open_asr"]["wer_pct"], "%") if mn else "n/a"
        mn_nf = fmt(mn["accuracy_no_fillers"]["wer_pct"], "%") if mn else "n/a"
        lines.append(
            f"| `{r['run_id']}` | {mode} | {sdi} | {fmt(ba['wer_pct'], '%')} | "
            f"{fmt(oa['cer_pct'], '%')} | {mn_oa} | {mn_nf} |"
        )

    # 4. Verified Provider, Memory & Thermal Telemetry
    lines.append("")
    lines.append("### Verified Provider, Memory & Observed Telemetry")
    lines.append("")
    lines.append(
        "| Run ID | Verified Provider / Device | Quant | Cold Ready (ms) | "
        "Peak RSS (MiB) | Peak GPU VRAM (MiB) | GPU Temp Start->End (C) | LoadAvg 1m Start->End |"
    )
    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |")
    for r in results:
        rp = r.get("cold_start", {}).get("ready_payload") or {}
        prov = rp.get("provider") or rp.get("active_session_providers") or r.get("config", {}).get("providers")
        dev = rp.get("device")
        prov_str = f"{dev} ({prov})" if dev and prov else fmt(prov or dev)
        quant = rp.get("quantization") or r.get("config", {}).get("quantization")
        cold = r.get("cold_start", {}).get("cold_ready_ms")
        mem = r.get("memory", {})
        rss_kb = mem.get("worker_hwm_peak_kb") or mem.get("engine_rss_peak_kb")
        rss_mib = round(rss_kb / 1024.0, 1) if rss_kb else None
        vram = mem.get("worker_gpu_vram_peak_mib")
        g_bef = mem.get("gpu_before") or {}
        g_aft = mem.get("gpu_after_sweep") or {}
        t_bef = g_bef.get("temperature_c")
        t_aft = g_aft.get("temperature_c")
        temp_str = f"{t_bef} -> {t_aft}" if t_bef is not None and t_aft is not None else "n/a"
        env = r.get("environment") or {}
        l_s = (env.get("loadavg_start") or [None])[0]
        l_e = (env.get("loadavg_end") or [None])[0]
        load_str = f"{l_s} -> {l_e}" if l_s is not None and l_e is not None else "n/a"
        lines.append(
            f"| `{r['run_id']}` | {prov_str} | {fmt(quant)} | {fmt(cold)} | "
            f"{fmt(rss_mib)} | {fmt(vram)} | {temp_str} | {load_str} |"
        )

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Score predictions JSONL or summarize benchmark JSON files.")
    parser.add_argument("inputs", nargs="+", type=Path, help="Result .json files or prediction .jsonl files")
    parser.add_argument("--manifest", type=Path, default=default_cache_dir() / "manifest.jsonl")
    parser.add_argument("--mode", default="verbatim", help="Mode tag when scoring raw .jsonl predictions")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON summary output path")
    args = parser.parse_args()

    loaded: list[dict[str, Any]] = []
    for p in args.inputs:
        if p.suffix == ".jsonl":
            loaded.append(score_jsonl(args.manifest, p, run_id=p.stem, mode=args.mode))
        else:
            loaded.append(json.loads(p.read_text(encoding="utf-8")))

    md = render_markdown_tables(loaded)
    sys.stdout.write(md)
    if args.json_out:
        args.json_out.write_text(json.dumps(loaded, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
