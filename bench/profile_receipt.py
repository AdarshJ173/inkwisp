"""Check the offline model ratings from public clip counts without an ASR worker.

With --from-runs, print a transcript-free CSV for a new full calibration.
Never invoked by the installer, daemon or window.
"""
import argparse
import csv
import json
import re
import statistics
import sys
from pathlib import Path

from measure_profiles import PROFILES, ROOT
from metrics import aggregate_timings, compute_wer_cer


FIELDS = ("profile", "repeat", "clip", "seconds", "wall_ms", "infer_ms", "preprocess_ms",
          "ref_words", "word_edits", "false_output")


def export(folder):
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(FIELDS)
    for name in sorted(PROFILES):
        run = json.loads((folder / f"{name}.json").read_text())
        if (run["run_id"] != name or not run["scope"]["is_full_corpus"] or
                run["scope"]["failed_clips"] or run["timing_regime"] != "warm_daemon_runtime"):
            raise ValueError(f"{name}: incomplete or incorrect benchmark")
        for p in run["predictions"]:
            if not p["ok"] or not re.fullmatch("[a-z0-9_]+", p["id"]):
                raise ValueError(f"{name}: unexpected clip")
            counts = compute_wer_cer(p["reference"], p["hypothesis"])
            silent = p["subset"] == "silence_edge"
            out.writerow((name, int(p["repeat"]), p["id"], float(p["duration_s"]),
                          float(p["wall_ms"]), float(p["infer_ms"]), float(p["preprocess_ms"]),
                          counts["ref_words"], counts["word_edits"] if not silent else 0,
                          int(silent and bool(p["hypothesis"].strip()))))


def verify(path):
    catalog = json.loads((ROOT / "desktop/profiles.json").read_text())["profiles"]
    with path.open(newline="") as source:
        reader = csv.DictReader(source)
        rows = list(reader)
    assert tuple(reader.fieldnames) == FIELDS
    assert set(catalog) == set(PROFILES) == {r["profile"] for r in rows}
    corpus = None
    for name, sample in catalog.items():
        records = [r for r in rows if r["profile"] == name]
        n = sample["repeats"]
        assert len(records) == 40 * n
        for i in range(n):
            clips = {(r["clip"], r["seconds"], r["ref_words"])
                     for r in records if int(r["repeat"]) == i}
            if corpus is None:
                corpus = clips
            assert len(clips) == 40 and clips == corpus, (name, i)
        speech = [r for r in records if int(r["ref_words"])]
        short = [r for r in speech if float(r["seconds"]) < 4]
        long_ms = [float(r["preprocess_ms"]) for r in speech if float(r["seconds"]) > 35]
        assert len(short) == 10 * n and len(long_ms) == 2 * n
        assert len(records) - len(speech) == sample["silent_clips"] == 3 * n
        assert sum(int(r["false_output"]) for r in records) == sample["false_outputs"]
        errors = sum(int(r["word_edits"]) for r in speech)
        words = sum(int(r["ref_words"]) for r in speech)
        assert errors == sample["errors"] and words == sample["ref_words"] == 926 * n
        assert round(100 * errors / words, 2) == sample["wer_pct"]
        assert round(statistics.median(long_ms), 3) == sample["preprocess_long_ms"]
        for group, median, tail in [(short, "short_ms", "short_p95_ms"), (speech, "p50_ms", "p95_ms")]:
            timings = aggregate_timings([dict(r, duration_s=float(r["seconds"])) for r in group])
            assert timings["wall_ms"]["p50"] == sample[median], (name, median)
            assert timings["wall_ms"]["p95"] == sample[tail], (name, tail)
            if group is speech:
                assert timings["aggregate_rtfx_wall"] == sample["speed_x"]
    print(f"PASS: {len(rows)} samples, {len(catalog)} profiles, {len(corpus)} common fixtures")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-runs", type=Path, help="Export instead of checking the shipped receipt")
    args = parser.parse_args()
    if args.from_runs:
        export(args.from_runs)
    else:
        verify(ROOT / "bench/results/window-profiles.csv")
