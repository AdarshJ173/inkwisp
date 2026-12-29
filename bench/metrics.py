#!/usr/bin/env python3
"""Pure-stdlib ASR accuracy (WER/CER/silence) and latency/RTF statistics.

Methodology notes:
- Corpus WER is ALWAYS aggregate micro-WER: sum(S + D + I) / sum(N_ref_words),
  matching the Open ASR Leaderboard convention (never unweighted mean of per-clip WER).
- Three explicit, deterministic text normalizers are provided:
  1. `open_asr` (primary normalized): NFKC, lowercase, strip bracketed annotations,
     expand common English contractions, normalize simple written-out/digit integers
     0..99 and common UK/US spelling pairs, strip punctuation, collapse whitespace.
  2. `basic` (strict surface): NFKC, lowercase, convert hyphens/slashes to spaces,
     retain internal apostrophes, strip other punctuation, collapse whitespace.
  3. `no_fillers` (secondary diagnostic ONLY): applies `open_asr` then strips
     explicit hesitation tokens (uh, um, ahh, aah, ah, er, erm, hm, hmm, mm) so
     clean-mode vs verbatim-mode behavior on spontaneous speech can be inspected
     separately without hiding raw verbatim differences.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

# Explicit contraction expansions for apples-to-apples English WER normalization
CONTRACTIONS: dict[str, str] = {
    "ain't": "is not",
    "aren't": "are not",
    "can't": "cannot",
    "cannot": "cannot",
    "couldn't": "could not",
    "didn't": "did not",
    "doesn't": "does not",
    "don't": "do not",
    "hadn't": "had not",
    "hasn't": "has not",
    "haven't": "have not",
    "he'd": "he would",
    "he'll": "he will",
    "he's": "he is",
    "i'd": "i would",
    "i'll": "i will",
    "i'm": "i am",
    "i've": "i have",
    "isn't": "is not",
    "it'd": "it would",
    "it'll": "it will",
    "it's": "it is",
    "let's": "let us",
    "ma'am": "madam",
    "mightn't": "might not",
    "mustn't": "must not",
    "needn't": "need not",
    "o'clock": "oclock",
    "shan't": "shall not",
    "she'd": "she would",
    "she'll": "she will",
    "she's": "she is",
    "shouldn't": "should not",
    "that's": "that is",
    "there's": "there is",
    "they'd": "they would",
    "they'll": "they will",
    "they're": "they are",
    "they've": "they have",
    "tis": "it is",
    "'tis": "it is",
    "wasn't": "was not",
    "we'd": "we would",
    "we'll": "we will",
    "we're": "we are",
    "we've": "we have",
    "weren't": "were not",
    "what's": "what is",
    "where's": "where is",
    "who's": "who is",
    "won't": "will not",
    "wouldn't": "would not",
    "you'd": "you would",
    "you'll": "you will",
    "you're": "you are",
    "you've": "you have",
    "its": "its",
}

# Common UK/US orthographic equivalents in English ASR evaluation
SPELLING_EQUIV: dict[str, str] = {
    "practised": "practiced",
    "honoured": "honored",
    "honour": "honor",
    "favour": "favor",
    "favoured": "favored",
    "behaviour": "behavior",
    "colour": "color",
    "catalogue": "catalog",
    "travelcard": "travel card",
    "realise": "realize",
    "realised": "realized",
    "organise": "organize",
    "organised": "organized",
    "centre": "center",
    "theatre": "theater",
    "programme": "program",
    "analyse": "analyze",
    "apologise": "apologize",
    "labour": "labor",
    "neighbour": "neighbor",
    "rumour": "rumor",
    "defence": "defense",
    "offence": "offense",
    "licence": "license",
    "grey": "gray",
}

# Digits 0..99 mapped to spoken words so "13" vs "thirteen" does not unfairly skew WER
_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

FILLER_TOKENS: frozenset[str] = frozenset(
    {"uh", "um", "uhm", "ah", "ahh", "aah", "er", "erm", "hm", "hmm", "mm", "mmm"}
)

_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>")
_NON_WORD_BASIC_RE = re.compile(r"[^a-z0-9'\s]+")
_NON_WORD_OPEN_RE = re.compile(r"[^a-z0-9\s]+")
_WS_RE = re.compile(r"\s+")


def _int_to_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        t, o = divmod(n, 10)
        return _TENS[t] if o == 0 else f"{_TENS[t]} {_ONES[o]}"
    return str(n)


def normalize_basic(text: str) -> str:
    """Lowercase, normalize unicode/apostrophes, strip punctuation, collapse spaces."""
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    s = s.replace("-", " ").replace("/", " ").replace("\u2014", " ").replace("\u2013", " ")
    s = _NON_WORD_BASIC_RE.sub(" ", s)
    # Strip stray leading/trailing apostrophes on tokens
    tokens = [tok.strip("'") for tok in s.split()]
    return " ".join(tok for tok in tokens if tok)


def normalize_open_asr(text: str) -> str:
    """Open-ASR-style deterministic English normalizer (pure stdlib)."""
    s = unicodedata.normalize("NFKC", text or "").lower()
    s = _BRACKET_RE.sub(" ", s)
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    s = s.replace("&", " and ").replace("%", " percent ")
    s = s.replace("-", " ").replace("/", " ").replace("\u2014", " ").replace("\u2013", " ")
    s = _NON_WORD_BASIC_RE.sub(" ", s)

    out_tokens: list[str] = []
    for raw_tok in s.split():
        tok = raw_tok.strip("'")
        if not tok:
            continue
        if raw_tok in CONTRACTIONS:
            expanded = CONTRACTIONS[raw_tok]
        elif tok in CONTRACTIONS:
            expanded = CONTRACTIONS[tok]
        elif tok.endswith("'s") and len(tok) > 2:
            # Keep possessive stem consistent across models
            expanded = tok[:-2] + "s"
        else:
            expanded = tok.replace("'", "")

        for sub in expanded.split():
            sub = _NON_WORD_OPEN_RE.sub("", sub)
            if not sub:
                continue
            if sub.isdigit() and len(sub) <= 2:
                out_tokens.extend(_int_to_words(int(sub)).split())
            elif sub in SPELLING_EQUIV:
                out_tokens.extend(SPELLING_EQUIV[sub].split())
            else:
                out_tokens.append(sub)
    return _WS_RE.sub(" ", " ".join(out_tokens)).strip()


def normalize_no_fillers(text: str) -> str:
    """Secondary diagnostic normalizer: open_asr minus explicit hesitation tokens."""
    norm = normalize_open_asr(text)
    return " ".join(tok for tok in norm.split() if tok not in FILLER_TOKENS)


NORMALIZERS = {
    "open_asr": normalize_open_asr,
    "basic": normalize_basic,
    "no_fillers": normalize_no_fillers,
}


@dataclass(frozen=True)
class EditCounts:
    substitutions: int
    deletions: int
    insertions: int
    ref_len: int
    hyp_len: int

    @property
    def edits(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def error_rate(self) -> float | None:
        if self.ref_len == 0:
            return None
        return self.edits / float(self.ref_len)


def levenshtein_sdi(ref: Sequence[str], hyp: Sequence[str]) -> EditCounts:
    """Compute exact (substitutions, deletions, insertions) via DP backtrace."""
    n = len(ref)
    m = len(hyp)
    if n == 0:
        return EditCounts(0, 0, m, 0, m)
    if m == 0:
        return EditCounts(0, n, 0, n, 0)

    # dp[i][j] = (cost, subs, dels, ins)
    prev: list[tuple[int, int, int, int]] = [(j, 0, 0, j) for j in range(m + 1)]
    for i in range(1, n + 1):
        curr: list[tuple[int, int, int, int]] = [(i, 0, i, 0)]
        r_tok = ref[i - 1]
        for j in range(1, m + 1):
            if r_tok == hyp[j - 1]:
                best = prev[j - 1]
            else:
                # Substitution
                pc, ps, pd, pi = prev[j - 1]
                sub_opt = (pc + 1, ps + 1, pd, pi)
                # Deletion (ref token dropped)
                dc, ds, dd, di = prev[j]
                del_opt = (dc + 1, ds, dd + 1, di)
                # Insertion (extra hyp token)
                ic, is_, id_, ii = curr[j - 1]
                ins_opt = (ic + 1, is_, id_, ii + 1)
                best = min(sub_opt, del_opt, ins_opt)
            curr.append(best)
        prev = curr
    _, s, d, ins = prev[m]
    return EditCounts(s, d, ins, n, m)


def compute_wer_cer(reference: str, hypothesis: str, normalizer: str = "open_asr") -> dict[str, Any]:
    norm_fn = NORMALIZERS[normalizer]
    ref_norm = norm_fn(reference)
    hyp_norm = norm_fn(hypothesis)
    ref_words = ref_norm.split()
    hyp_words = hyp_norm.split()
    w = levenshtein_sdi(ref_words, hyp_words)
    c = levenshtein_sdi(list(ref_norm), list(hyp_norm))
    return {
        "normalizer": normalizer,
        "ref_norm": ref_norm,
        "hyp_norm": hyp_norm,
        "word_subs": w.substitutions,
        "word_dels": w.deletions,
        "word_ins": w.insertions,
        "word_edits": w.edits,
        "ref_words": w.ref_len,
        "hyp_words": w.hyp_len,
        "wer": None if w.error_rate is None else round(w.error_rate, 6),
        "char_edits": c.edits,
        "ref_chars": c.ref_len,
        "cer": None if c.error_rate is None else round(c.error_rate, 6),
    }


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolated percentile (q in [0, 100])."""
    if not values:
        return None
    xs = sorted(float(v) for v in values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * (q / 100.0)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


def summarize_numeric(values: Sequence[float], digits: int = 3) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "min": None, "p50": None, "mean": None, "p95": None, "max": None}
    xs = [float(v) for v in values]
    return {
        "n": len(xs),
        "min": round(min(xs), digits),
        "p50": round(percentile(xs, 50.0) or 0.0, digits),
        "mean": round(sum(xs) / len(xs), digits),
        "p95": round(percentile(xs, 95.0) or 0.0, digits),
        "max": round(max(xs), digits),
    }


def aggregate_accuracy(records: Iterable[dict[str, Any]], normalizer: str = "open_asr") -> dict[str, Any]:
    """Aggregate corpus micro-WER, micro-CER, and S/D/I over speech records."""
    tot_ws = tot_wd = tot_wi = tot_rw = tot_hw = 0
    tot_ce = tot_rc = 0
    clips = 0
    exact_matches = 0
    for rec in records:
        res = compute_wer_cer(rec.get("reference", ""), rec.get("hypothesis", ""), normalizer=normalizer)
        if res["ref_words"] == 0:
            continue
        clips += 1
        tot_ws += res["word_subs"]
        tot_wd += res["word_dels"]
        tot_wi += res["word_ins"]
        tot_rw += res["ref_words"]
        tot_hw += res["hyp_words"]
        tot_ce += res["char_edits"]
        tot_rc += res["ref_chars"]
        if res["word_edits"] == 0:
            exact_matches += 1
    wer = (tot_ws + tot_wd + tot_wi) / float(tot_rw) if tot_rw > 0 else None
    cer = tot_ce / float(tot_rc) if tot_rc > 0 else None
    return {
        "normalizer": normalizer,
        "clips": clips,
        "ref_words": tot_rw,
        "hyp_words": tot_hw,
        "word_subs": tot_ws,
        "word_dels": tot_wd,
        "word_ins": tot_wi,
        "word_edits": tot_ws + tot_wd + tot_wi,
        "wer": None if wer is None else round(wer, 6),
        "wer_pct": None if wer is None else round(wer * 100.0, 2),
        "cer": None if cer is None else round(cer, 6),
        "cer_pct": None if cer is None else round(cer * 100.0, 2),
        "exact_match_clips": exact_matches,
    }


def aggregate_silence(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Measure hallucination rate on zero-speech silence/low-noise clips."""
    total = 0
    non_empty = 0
    hallucinated_words = 0
    emissions: list[dict[str, Any]] = []
    for rec in records:
        total += 1
        hyp_raw = (rec.get("hypothesis") or "").strip()
        hyp_norm = normalize_basic(hyp_raw)
        words = hyp_norm.split()
        if words or hyp_raw:
            non_empty += 1
            hallucinated_words += len(words)
        emissions.append(
            {
                "id": rec.get("id"),
                "duration_s": rec.get("duration_s"),
                "hypothesis_raw": hyp_raw,
                "hallucinated_words": len(words),
                "speech_detected": rec.get("speech_detected"),
            }
        )
    return {
        "clips": total,
        "empty_clips": total - non_empty,
        "hallucinated_clips": non_empty,
        "hallucination_rate_pct": round((non_empty / total) * 100.0, 2) if total else None,
        "total_hallucinated_words": hallucinated_words,
        "emissions": emissions,
    }


def aggregate_timings(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate warm wall latency, engine infer latency, per-clip RTF, and aggregate RTF."""
    recs = list(records)
    wall_ms = [float(r["wall_ms"]) for r in recs if r.get("wall_ms") is not None]
    infer_ms = [float(r["infer_ms"]) for r in recs if r.get("infer_ms") is not None]
    audio_s = [float(r["duration_s"]) for r in recs if r.get("duration_s") is not None and r["duration_s"] > 0]
    per_clip_rtf_wall = [
        (float(r["wall_ms"]) / 1000.0) / float(r["duration_s"])
        for r in recs
        if r.get("wall_ms") is not None and r.get("duration_s") and float(r["duration_s"]) > 0
    ]
    per_clip_rtf_infer = [
        (float(r["infer_ms"]) / 1000.0) / float(r["duration_s"])
        for r in recs
        if r.get("infer_ms") is not None and r.get("duration_s") and float(r["duration_s"]) > 0
    ]

    tot_audio_s = sum(audio_s)
    tot_wall_s = sum(wall_ms) / 1000.0
    tot_infer_s = sum(infer_ms) / 1000.0

    agg_rtf_wall = (tot_wall_s / tot_audio_s) if tot_audio_s > 0 and wall_ms else None
    agg_rtf_infer = (tot_infer_s / tot_audio_s) if tot_audio_s > 0 and infer_ms else None

    return {
        "clips": len(recs),
        "total_audio_s": round(tot_audio_s, 3),
        "total_wall_s": round(tot_wall_s, 3),
        "total_infer_s": round(tot_infer_s, 3) if infer_ms else None,
        "wall_ms": summarize_numeric(wall_ms, digits=2),
        "infer_ms": summarize_numeric(infer_ms, digits=2),
        "per_clip_rtf_wall": summarize_numeric(per_clip_rtf_wall, digits=4),
        "per_clip_rtf_infer": summarize_numeric(per_clip_rtf_infer, digits=4),
        "aggregate_rtf_wall": round(agg_rtf_wall, 5) if agg_rtf_wall is not None else None,
        "aggregate_rtfx_wall": round(1.0 / agg_rtf_wall, 2) if agg_rtf_wall and agg_rtf_wall > 0 else None,
        "aggregate_rtf_infer": round(agg_rtf_infer, 5) if agg_rtf_infer is not None else None,
        "aggregate_rtfx_infer": round(1.0 / agg_rtf_infer, 2) if agg_rtf_infer and agg_rtf_infer > 0 else None,
    }


def evaluate_predictions(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Produce complete structured accuracy + latency + silence summary across subsets & buckets."""
    speech_recs = [r for r in records if r.get("subset") != "silence_edge"]
    single_clip_speech = [r for r in speech_recs if r.get("subset") != "long_gt35s"]
    silence_recs = [r for r in records if r.get("subset") == "silence_edge"]

    by_subset: dict[str, Any] = {}
    for subset in sorted({str(r.get("subset", "unknown")) for r in records}):
        sub_recs = [r for r in records if r.get("subset") == subset]
        if subset == "silence_edge":
            by_subset[subset] = {
                "silence": aggregate_silence(sub_recs),
                "timings": aggregate_timings(sub_recs),
            }
        else:
            by_subset[subset] = {
                "accuracy_open_asr": aggregate_accuracy(sub_recs, "open_asr"),
                "accuracy_basic": aggregate_accuracy(sub_recs, "basic"),
                "accuracy_no_fillers": aggregate_accuracy(sub_recs, "no_fillers"),
                "timings": aggregate_timings(sub_recs),
            }

    by_bucket: dict[str, Any] = {}
    for bucket in sorted({str(r.get("duration_bucket", "unknown")) for r in records}):
        b_recs = [r for r in records if r.get("duration_bucket") == bucket]
        by_bucket[bucket] = {
            "timings": aggregate_timings(b_recs),
            "accuracy_open_asr": aggregate_accuracy(b_recs, "open_asr") if bucket != "silence_edge" else None,
        }

    return {
        "overall_all_speech": {
            "accuracy_open_asr": aggregate_accuracy(speech_recs, "open_asr"),
            "accuracy_basic": aggregate_accuracy(speech_recs, "basic"),
            "accuracy_no_fillers": aggregate_accuracy(speech_recs, "no_fillers"),
            "timings": aggregate_timings(speech_recs),
        },
        "overall_single_clip_speech": {
            "accuracy_open_asr": aggregate_accuracy(single_clip_speech, "open_asr"),
            "accuracy_basic": aggregate_accuracy(single_clip_speech, "basic"),
            "accuracy_no_fillers": aggregate_accuracy(single_clip_speech, "no_fillers"),
            "timings": aggregate_timings(single_clip_speech),
        },
        "silence_edge": aggregate_silence(silence_recs),
        "by_subset": by_subset,
        "by_duration_bucket": by_bucket,
    }
