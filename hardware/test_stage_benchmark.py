#!/usr/bin/env python3
"""Unit tests for hardware/stage_benchmark.py."""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from hardware import stage_benchmark as sb


class TestProviderVerification(unittest.TestCase):
    def test_cuda_mode_rejects_cpu_fallback(self) -> None:
        with self.assertRaises(RuntimeError):
            sb._verify_expected_providers(
                "cuda-fp16",
                ["CPUExecutionProvider"],
                ["CPUExecutionProvider"],
            )

    def test_cuda_mode_rejects_partial_fallback(self) -> None:
        with self.assertRaises(RuntimeError):
            sb._verify_expected_providers(
                "cuda-fp16",
                ["CUDAExecutionProvider", "CPUExecutionProvider"],
                ["CPUExecutionProvider"],
            )

    def test_hybrid_mode_accepts_cuda_enc_cpu_dec(self) -> None:
        enc, dec = sb._verify_expected_providers(
            "hybrid-fp16",
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            ["CPUExecutionProvider"],
        )
        self.assertEqual(enc, "CUDAExecutionProvider")
        self.assertEqual(dec, "CPUExecutionProvider")

    def test_hybrid_mode_rejects_cpu_enc(self) -> None:
        with self.assertRaises(RuntimeError):
            sb._verify_expected_providers(
                "hybrid-fp16",
                ["CPUExecutionProvider"],
                ["CPUExecutionProvider"],
            )


class TestDspAndWerHelpers(unittest.TestCase):
    def test_dsp_silence_vs_voiced_and_chunking(self) -> None:
        sr = 16000
        silence = [0.0] * sr
        res_sil = sb.run_cpu_dsp_vad_stage(silence, sr)
        self.assertTrue(res_sil["is_silence"])
        self.assertEqual(res_sil["voiced_frames"], 0)

        tone = [0.2 * math.sin(2.0 * math.pi * 440.0 * i / sr) for i in range(sr * 2)]
        res_tone = sb.run_cpu_dsp_vad_stage(tone, sr)
        self.assertFalse(res_tone["is_silence"])
        self.assertGreater(res_tone["voiced_ratio"], 0.9)
        self.assertEqual(res_tone["chunks_planned"], 1)

        # 40 s audio should split into 2 chunks under <= 35 s window policy
        long_audio = [0.1] * (sr * 32) + [0.0] * (sr * 1) + [0.1] * (sr * 7)
        res_long = sb.run_cpu_dsp_vad_stage(long_audio, sr, max_segment_s=35.0)
        self.assertEqual(res_long["chunks_planned"], 2)

    def test_word_edits_and_normalization(self) -> None:
        ref = sb.normalize_words_basic("Hello, world! It's a test.")
        hyp = sb.normalize_words_basic("hello world it's one test")
        edits, n_ref = sb.compute_word_edits(ref, hyp)
        self.assertEqual(n_ref, 5)
        self.assertEqual(edits, 1)

    def test_cli_dsp_cpu_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "tone.wav"
            sr = 16000
            samples = [int(8000 * math.sin(2 * math.pi * 300 * i / sr)) for i in range(sr)]
            with wave.open(str(wav_p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))

            proc = subprocess.run(
                [sys.executable, "-m", "hardware.stage_benchmark", "--mode", "dsp-cpu", "--wav", str(wav_p), "--json"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["mode"], "dsp-cpu")
            self.assertEqual(data["aggregate"]["clips"], 1)
            self.assertGreater(data["aggregate"]["dsp_rtfx"], 10.0)

    def test_manifest_loader_supports_relpath_and_duration_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = root / "manifest.jsonl"
            manifest.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "id": "short_1",
                                "subset": "librispeech_clean",
                                "audio_relpath": "wav/short_1.wav",
                                "duration_s": 3.5,
                                "reference": "HELLO WORLD",
                            }
                        ),
                        json.dumps(
                            {
                                "id": "long_1",
                                "subset": "long_gt35s",
                                "audio_relpath": "wav/long_1.wav",
                                "duration_s": 54.0,
                                "reference": "TOO LONG",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            clips_capped = sb.load_clips_from_args([], str(manifest), None, None, max_duration_s=35.0)
            self.assertEqual(len(clips_capped), 1)
            self.assertEqual(clips_capped[0]["id"], "short_1")
            self.assertEqual(clips_capped[0]["ref"], "HELLO WORLD")
            self.assertEqual(clips_capped[0]["category"], "librispeech_clean")

            clips_all = sb.load_clips_from_args([], str(manifest), None, None, max_duration_s=None)
            self.assertEqual(len(clips_all), 2)


if __name__ == "__main__":
    unittest.main()
