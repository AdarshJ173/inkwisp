#!/usr/bin/env python3
"""Unit tests for bench/metrics.py (pure stdlib unittest)."""

from __future__ import annotations

import unittest

from metrics import (
    aggregate_accuracy,
    aggregate_silence,
    aggregate_timings,
    compute_wer_cer,
    evaluate_predictions,
    levenshtein_sdi,
    normalize_basic,
    normalize_no_fillers,
    normalize_open_asr,
    percentile,
)


class TestNormalization(unittest.TestCase):
    def test_basic_normalization(self) -> None:
        self.assertEqual(normalize_basic("Hello, World! It's 100% — fine."), "hello world it's 100 fine")

    def test_open_asr_contractions_numbers_and_spelling(self) -> None:
        self.assertEqual(
            normalize_open_asr("It's 13 degrees; don't ignore practised behaviour!"),
            "it is thirteen degrees do not ignore practiced behavior",
        )
        self.assertEqual(
            normalize_open_asr("Travelcard & 6 spoons [noise]"),
            "travel card and six spoons",
        )

    def test_no_fillers_diagnostic(self) -> None:
        self.assertEqual(
            normalize_no_fillers("ahh because uh i love gardening hm yes"),
            "because i love gardening yes",
        )


class TestEditDistanceAndWER(unittest.TestCase):
    def test_exact_match(self) -> None:
        e = levenshtein_sdi(["the", "cat", "sat"], ["the", "cat", "sat"])
        self.assertEqual((e.substitutions, e.deletions, e.insertions, e.error_rate), (0, 0, 0, 0.0))

    def test_sdi_breakdown(self) -> None:
        # "the quick brown fox" -> "the fast brown dog jumps"
        # sub quick->fast (1), sub fox->dog (1), ins jumps (1) => 3/4 = 0.75
        e = levenshtein_sdi(["the", "quick", "brown", "fox"], ["the", "fast", "brown", "dog", "jumps"])
        self.assertEqual(e.edits, 3)
        self.assertAlmostEqual(e.error_rate or 0.0, 0.75)

    def test_micro_aggregate_wer_not_macro(self) -> None:
        # Clip 1: 1 word, 1 error (100% per-clip)
        # Clip 2: 9 words, 0 errors (0% per-clip)
        # Aggregate micro-WER MUST be 1/10 = 10%, NOT 50%
        recs = [
            {"reference": "yes", "hypothesis": "no"},
            {"reference": "one two three four five six seven eight nine", "hypothesis": "one two three four five six seven eight nine"},
        ]
        agg = aggregate_accuracy(recs, "open_asr")
        self.assertEqual(agg["ref_words"], 10)
        self.assertEqual(agg["word_edits"], 1)
        self.assertEqual(agg["wer_pct"], 10.0)

    def test_number_equivalence(self) -> None:
        res = compute_wer_cer("It is thirteen degrees in Exeter", "It is 13 degrees in Exeter.", "open_asr")
        self.assertEqual(res["word_edits"], 0)
        self.assertEqual(res["wer"], 0.0)


class TestSilenceAndTimings(unittest.TestCase):
    def test_silence_hallucination(self) -> None:
        recs = [
            {"id": "s1", "duration_s": 1.5, "hypothesis": ""},
            {"id": "s2", "duration_s": 5.0, "hypothesis": "Thank you."},
            {"id": "s3", "duration_s": 3.0, "hypothesis": "   "},
        ]
        res = aggregate_silence(recs)
        self.assertEqual(res["clips"], 3)
        self.assertEqual(res["empty_clips"], 2)
        self.assertEqual(res["hallucinated_clips"], 1)
        self.assertEqual(res["total_hallucinated_words"], 2)
        self.assertAlmostEqual(res["hallucination_rate_pct"], 33.33, places=2)

    def test_percentiles_and_aggregate_rtf(self) -> None:
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0, 50.0], 50.0) or 0.0, 30.0)
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0, 50.0], 95.0) or 0.0, 48.0)
        recs = [
            {"id": "a", "subset": "librispeech_clean", "duration_bucket": "short_lt4s", "duration_s": 2.0, "wall_ms": 100.0, "infer_ms": 80.0, "reference": "hello world", "hypothesis": "hello world"},
            {"id": "b", "subset": "librispeech_clean", "duration_bucket": "medium_4_15s", "duration_s": 8.0, "wall_ms": 400.0, "infer_ms": 320.0, "reference": "good morning", "hypothesis": "good morning"},
        ]
        t = aggregate_timings(recs)
        # total_wall_s = 0.5, total_audio_s = 10.0 -> agg RTF = 0.05 (20.0x RTFx)
        self.assertAlmostEqual(t["aggregate_rtf_wall"], 0.05)
        self.assertAlmostEqual(t["aggregate_rtfx_wall"], 20.0)
        self.assertAlmostEqual(t["aggregate_rtf_infer"], 0.04)
        self.assertAlmostEqual(t["aggregate_rtfx_infer"], 25.0)

        ev = evaluate_predictions(recs)
        self.assertEqual(ev["overall_all_speech"]["accuracy_open_asr"]["wer_pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
