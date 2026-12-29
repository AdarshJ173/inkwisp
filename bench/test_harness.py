#!/usr/bin/env python3
"""End-to-end smoke test for run_benchmark.py and score_predictions.py using a mock worker."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent


def _write_silence_wav(path: Path, duration_s: float) -> None:
    nframes = int(round(duration_s * 16000))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00" * (nframes * 2))


MOCK_WORKER = r"""
import json, sys, time
print(json.dumps({"event": "ready", "load_ms": 12.5, "model": "mock"}), flush=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("cmd") == "shutdown":
        break
    wav = req["wav_path"]
    text = "" if "silence" in wav else "hello world"
    t0 = time.perf_counter()
    time.sleep(0.005)
    infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    print(json.dumps({"id": req["id"], "ok": True, "text": text, "infer_ms": infer_ms}), flush=True)
"""


class TestBenchmarkHarness(unittest.TestCase):
    def test_worker_jsonl_and_scorer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav_dir = root / "wav"
            wav_dir.mkdir()
            _write_silence_wav(wav_dir / "speech_1.wav", 2.0)
            _write_silence_wav(wav_dir / "silence_1.wav", 1.5)

            manifest = root / "manifest.jsonl"
            entries = [
                {
                    "id": "speech_1",
                    "subset": "librispeech_clean",
                    "duration_bucket": "short_lt4s",
                    "audio_relpath": "wav/speech_1.wav",
                    "duration_s": 2.0,
                    "reference": "HELLO WORLD",
                },
                {
                    "id": "silence_1",
                    "subset": "silence_edge",
                    "duration_bucket": "silence_edge",
                    "audio_relpath": "wav/silence_1.wav",
                    "duration_s": 1.5,
                    "reference": "",
                },
            ]
            manifest.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

            worker_py = root / "mock_worker.py"
            worker_py.write_text(MOCK_WORKER, encoding="utf-8")
            out_json = root / "result.json"

            cmd = [
                sys.executable,
                str(BENCH_DIR / "run_benchmark.py"),
                "--run-id",
                "mock_test",
                "--adapter",
                "worker-jsonl",
                "--cmd",
                f"{sys.executable} -u {worker_py}",
                "--manifest",
                str(manifest),
                "--warmup-clips",
                "1",
                "--out",
                str(out_json),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertIn("mock_test", proc.stdout)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(data["scope"]["is_full_corpus"])
            self.assertEqual(data["evaluation"]["overall_all_speech"]["accuracy_open_asr"]["wer_pct"], 0.0)
            self.assertEqual(data["evaluation"]["silence_edge"]["hallucinated_clips"], 0)
            self.assertIsNotNone(data["cold_start"]["cold_ready_ms"])

            # Verify Markdown scorer
            md_proc = subprocess.run(
                [sys.executable, str(BENCH_DIR / "score_predictions.py"), str(out_json)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("`mock_test`", md_proc.stdout)
            self.assertIn("0.0%", md_proc.stdout)

            # Verify sanitized exporter (JSON + CSV + summary)
            export_dir = root / "exported"
            exp_proc = subprocess.run(
                [
                    sys.executable,
                    str(BENCH_DIR / "export_results.py"),
                    str(out_json),
                    "--out-dir",
                    str(export_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Exported 1 sanitized run(s)", exp_proc.stdout)
            self.assertTrue((export_dir / "mock_test.json").exists())
            self.assertTrue((export_dir / "mock_test.csv").exists())
            self.assertTrue((export_dir / "summary.csv").exists())
            exported_text = (export_dir / "mock_test.csv").read_text(encoding="utf-8")
            self.assertIn("speech_1", exported_text)
            self.assertNotIn("/home/", exported_text)

            # Verify exporter rejects invalid wall_ms < infer_ms
            bad_doc = json.loads(out_json.read_text(encoding="utf-8"))
            bad_doc["predictions"][0]["wall_ms"] = 1.0
            bad_doc["predictions"][0]["infer_ms"] = 25.0
            bad_json = root / "bad_result.json"
            bad_json.write_text(json.dumps(bad_doc), encoding="utf-8")
            bad_proc = subprocess.run(
                [sys.executable, str(BENCH_DIR / "export_results.py"), str(bad_json), "--out-dir", str(export_dir)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad_proc.returncode, 0)
            self.assertIn("Timing integrity check failed", bad_proc.stderr)


if __name__ == "__main__":
    unittest.main()
