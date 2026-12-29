#!/usr/bin/env python3
"""Prepare and verify the reproducible public ASR benchmark corpus outside git.

Downloads a small, deterministic set of CC-licensed public human-speech clips via
the Hugging Face Datasets Server API, normalizes them to 16 kHz mono 16-bit PCM WAV
using ffmpeg, constructs two continuous >35s passages from consecutive same-chapter
LibriSpeech utterances, and generates deterministic silence/low-noise edge clips.

All downloaded audio and manifests live outside git under:
  $INKWISP_BENCH_CACHE
  or $XDG_CACHE_HOME/inkwisp-bench/corpus
  or ~/.cache/inkwisp-bench/corpus
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path
from typing import Any

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
USER_AGENT = "inkwisp-bench/0.1 (+https://github.com/inkwisp)"
HF_ROWS_ENDPOINT = "https://datasets-server.huggingface.co/rows"


def default_cache_dir() -> Path:
    env_override = os.environ.get("INKWISP_BENCH_CACHE")
    if env_override:
        return Path(env_override).expanduser().resolve()
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return (base / "inkwisp-bench" / "corpus").resolve()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def wav_metadata(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        nframes = w.getnframes()
        raw = w.readframes(nframes)
    duration_s = nframes / float(sr) if sr else 0.0
    if sw == 2 and nframes > 0:
        samples = struct.unpack(f"<{nframes * ch}h", raw)
        mean_sq = sum(s * s for s in samples) / len(samples)
        rms = math.sqrt(mean_sq) / 32768.0
        rms_dbfs = 20.0 * math.log10(rms) if rms > 0 else -120.0
    else:
        rms_dbfs = -120.0
    return {
        "sample_rate": sr,
        "channels": ch,
        "sample_width_bytes": sw,
        "num_frames": nframes,
        "duration_s": round(duration_s, 4),
        "rms_dbfs": round(rms_dbfs, 2),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def duration_bucket(duration_s: float, subset: str) -> str:
    if subset == "silence_edge":
        return "silence_edge"
    if duration_s < 4.0:
        return "short_lt4s"
    if duration_s < 15.0:
        return "medium_4_15s"
    if duration_s <= 35.0:
        return "long_15_35s"
    return "long_gt35s"


def http_get_bytes(url: str, timeout: float = 30.0, retries: int = 6) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504):
                retry_after = e.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else min(30.0, 2.5 * (attempt + 1))
                print(f"  [retry {attempt + 1}/{retries}] HTTP {e.code}, sleeping {wait:.1f}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            wait = min(20.0, 2.0 * (attempt + 1))
            print(f"  [retry {attempt + 1}/{retries}] {e}, sleeping {wait:.1f}s...", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"Failed GET {url}: {last_err}")


def fetch_hf_rows_batched(
    dataset: str,
    config: str,
    split: str,
    indices: list[int],
    pace_s: float = 0.8,
) -> dict[int, dict[str, Any]]:
    """Fetch requested row indices with minimal <=100-row Hugging Face API calls."""
    wanted = sorted(set(indices))
    if not wanted:
        return {}

    # Group sorted indices into windows of span <= 100
    windows: list[tuple[int, int]] = []
    start = wanted[0]
    end = wanted[0]
    for idx in wanted[1:]:
        if idx - start < 100:
            end = idx
        else:
            windows.append((start, end - start + 1))
            start = idx
            end = idx
    windows.append((start, end - start + 1))

    result: dict[int, dict[str, Any]] = {}
    for i, (offset, length) in enumerate(windows):
        if i > 0:
            time.sleep(pace_s)
        params = urllib.parse.urlencode(
            {"dataset": dataset, "config": config, "split": split, "offset": offset, "length": length}
        )
        url = f"{HF_ROWS_ENDPOINT}?{params}"
        payload = json.loads(http_get_bytes(url).decode("utf-8"))
        for item in payload.get("rows", []):
            ridx = int(item["row_idx"])
            if ridx in wanted:
                result[ridx] = item["row"]
    missing = [idx for idx in wanted if idx not in result]
    if missing:
        raise RuntimeError(f"Missing rows {missing} from {dataset} ({config}/{split})")
    return result


def convert_to_canonical_wav(src_bytes: bytes, src_suffix: str, dst_wav: Path, ffmpeg_bin: str) -> None:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=src_suffix, delete=False) as tmp:
        tmp.write(src_bytes)
        tmp_path = Path(tmp.name)
    try:
        tmp_out = dst_wav.with_suffix(".tmp.wav")
        cmd = [
            ffmpeg_bin,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(tmp_path),
            "-ac",
            str(CHANNELS),
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(tmp_out),
        ]
        subprocess.run(cmd, check=True)
        tmp_out.replace(dst_wav)
    finally:
        tmp_path.unlink(missing_ok=True)


def concat_wavs_with_gap(wav_paths: list[Path], dst_wav: Path, gap_s: float) -> None:
    gap_frames = int(round(gap_s * SAMPLE_RATE))
    silence_bytes = b"\x00" * (gap_frames * CHANNELS * SAMPLE_WIDTH)
    chunks: list[bytes] = []
    for i, p in enumerate(wav_paths):
        with wave.open(str(p), "rb") as w:
            if w.getframerate() != SAMPLE_RATE or w.getnchannels() != CHANNELS or w.getsampwidth() != SAMPLE_WIDTH:
                raise ValueError(f"Non-canonical WAV encountered while concatenating: {p}")
            chunks.append(w.readframes(w.getnframes()))
        if i + 1 < len(wav_paths):
            chunks.append(silence_bytes)
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dst_wav.with_suffix(".tmp.wav")
    with wave.open(str(tmp_out), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"".join(chunks))
    tmp_out.replace(dst_wav)


def generate_synthetic_wav(clip: dict[str, Any], seed: int, dst_wav: Path) -> None:
    duration_s = float(clip["duration_s"])
    nframes = int(round(duration_s * SAMPLE_RATE))
    kind = clip["kind"]
    if kind == "digital_silence":
        pcm = b"\x00" * (nframes * CHANNELS * SAMPLE_WIDTH)
    elif kind == "white_noise_dbfs":
        level_dbfs = float(clip["level_dbfs"])
        target_rms = 32768.0 * (10.0 ** (level_dbfs / 20.0))
        rng = random.Random(seed)
        samples = [
            max(-32768, min(32767, int(round(rng.gauss(0.0, target_rms)))))
            for _ in range(nframes)
        ]
        pcm = struct.pack(f"<{nframes}h", *samples)
    else:
        raise ValueError(f"Unsupported synthetic clip kind: {kind}")

    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dst_wav.with_suffix(".tmp.wav")
    with wave.open(str(tmp_out), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    tmp_out.replace(dst_wav)


def download_row_audio(row: dict[str, Any], dst_wav: Path, ffmpeg_bin: str) -> None:
    audio_list = row.get("audio") or []
    if not audio_list or not audio_list[0].get("src"):
        raise RuntimeError(f"Row has no downloadable audio URL: {list(row.keys())}")
    src_url = audio_list[0]["src"]
    mime = audio_list[0].get("type", "")
    suffix = ".flac" if "flac" in mime or ".flac" in src_url else ".wav"
    data = http_get_bytes(src_url, timeout=45.0)
    convert_to_canonical_wav(data, suffix, dst_wav, ffmpeg_bin)


def verify_corpus(cache_dir: Path) -> int:
    manifest_path = cache_dir / "manifest.jsonl"
    if not manifest_path.exists():
        print(f"ERROR: manifest not found at {manifest_path}", file=sys.stderr)
        return 1
    entries = [json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not entries:
        print("ERROR: manifest is empty", file=sys.stderr)
        return 1

    errors = 0
    total_dur = 0.0
    by_subset: dict[str, int] = {}
    by_bucket: dict[str, int] = {}
    for entry in entries:
        wav_path = cache_dir / entry["audio_relpath"]
        if not wav_path.exists():
            print(f"MISSING: {entry['id']} -> {entry['audio_relpath']}", file=sys.stderr)
            errors += 1
            continue
        meta = wav_metadata(wav_path)
        if meta["sha256"] != entry["sha256"]:
            print(f"CHECKSUM MISMATCH: {entry['id']}", file=sys.stderr)
            errors += 1
        if meta["sample_rate"] != SAMPLE_RATE or meta["channels"] != CHANNELS or meta["sample_width_bytes"] != SAMPLE_WIDTH:
            print(f"FORMAT MISMATCH: {entry['id']} -> {meta}", file=sys.stderr)
            errors += 1
        total_dur += meta["duration_s"]
        by_subset[entry["subset"]] = by_subset.get(entry["subset"], 0) + 1
        by_bucket[entry["duration_bucket"]] = by_bucket.get(entry["duration_bucket"], 0) + 1

    print(f"Verified {len(entries)} clips ({total_dur:.1f}s total, {errors} errors)")
    print(f"  By subset: {json.dumps(by_subset, sort_keys=True)}")
    print(f"  By bucket: {json.dumps(by_bucket, sort_keys=True)}")
    return 0 if errors == 0 else 1


def prepare_corpus(spec_path: Path, cache_dir: Path, force: bool = False) -> int:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        print("ERROR: ffmpeg is required to normalize downloaded public audio to 16 kHz PCM WAV.", file=sys.stderr)
        return 1

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    sources = spec["sources"]
    wav_dir = cache_dir / "wav"
    parts_dir = cache_dir / "parts"
    wav_dir.mkdir(parents=True, exist_ok=True)
    parts_dir.mkdir(parents=True, exist_ok=True)

    manifest: list[dict[str, Any]] = []

    # 1. Fetch LibriSpeech rows once (for both librispeech_clean and long_gt35s)
    ls_spec = sources["librispeech_clean"]
    long_spec = sources["long_gt35s"]
    all_ls_indices = list(ls_spec["row_indices"])
    for passage in long_spec["passages"]:
        all_ls_indices.extend(passage["row_indices"])

    print(f"[1/5] Fetching LibriSpeech test-clean metadata ({len(set(all_ls_indices))} rows)...")
    ls_rows = fetch_hf_rows_batched(ls_spec["dataset"], ls_spec["config"], ls_spec["split"], all_ls_indices)

    for i, ridx in enumerate(ls_spec["row_indices"]):
        row = ls_rows[ridx]
        clip_id = f"ls_clean_{i:02d}"
        relpath = f"wav/{clip_id}.wav"
        dst = cache_dir / relpath
        if force or not dst.exists():
            download_row_audio(row, dst, ffmpeg_bin)
        meta = wav_metadata(dst)
        manifest.append(
            {
                "id": clip_id,
                "subset": "librispeech_clean",
                "duration_bucket": duration_bucket(meta["duration_s"], "librispeech_clean"),
                "audio_relpath": relpath,
                "duration_s": meta["duration_s"],
                "sample_rate": meta["sample_rate"],
                "channels": meta["channels"],
                "rms_dbfs": meta["rms_dbfs"],
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "reference": row["text"],
                "accent": ls_spec["accent"],
                "style": ls_spec["style"],
                "source_dataset": ls_spec["dataset"],
                "source_config": ls_spec["config"],
                "source_split": ls_spec["split"],
                "source_row_idx": ridx,
                "source_utterance_id": str(row.get("id", "")),
                "speaker_id": str(row.get("speaker_id", "")),
                "license": ls_spec["license"],
            }
        )

    # 2. Construct continuous >35s LibriSpeech passages
    print(f"[2/5] Building {len(long_spec['passages'])} continuous >35s LibriSpeech passages...")
    gap_s = float(long_spec["gap_s"])
    for passage in long_spec["passages"]:
        clip_id = passage["id"]
        relpath = f"wav/{clip_id}.wav"
        dst = cache_dir / relpath
        part_paths: list[Path] = []
        refs: list[str] = []
        utt_ids: list[str] = []
        speakers: set[str] = set()
        for ridx in passage["row_indices"]:
            row = ls_rows[ridx]
            part_wav = parts_dir / f"ls_row_{ridx}.wav"
            if force or not part_wav.exists():
                download_row_audio(row, part_wav, ffmpeg_bin)
            part_paths.append(part_wav)
            refs.append(row["text"].strip())
            utt_ids.append(str(row.get("id", "")))
            speakers.add(str(row.get("speaker_id", "")))
        if force or not dst.exists():
            concat_wavs_with_gap(part_paths, dst, gap_s)
        meta = wav_metadata(dst)
        manifest.append(
            {
                "id": clip_id,
                "subset": "long_gt35s",
                "duration_bucket": duration_bucket(meta["duration_s"], "long_gt35s"),
                "audio_relpath": relpath,
                "duration_s": meta["duration_s"],
                "sample_rate": meta["sample_rate"],
                "channels": meta["channels"],
                "rms_dbfs": meta["rms_dbfs"],
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "reference": " ".join(refs),
                "accent": long_spec["accent"],
                "style": long_spec["style"],
                "source_dataset": long_spec["dataset"],
                "source_config": long_spec["config"],
                "source_split": long_spec["split"],
                "source_row_indices": passage["row_indices"],
                "source_utterance_ids": utt_ids,
                "speaker_id": ",".join(sorted(speakers)),
                "gap_s": gap_s,
                "license": long_spec["license"],
            }
        )

    # 3. Voice Arena Monsoon en-IN
    mn_spec = sources["monsoon_en_in"]
    print(f"[3/5] Fetching Monsoon en-IN public test ({len(mn_spec['row_indices'])} rows)...")
    time.sleep(0.8)
    mn_rows = fetch_hf_rows_batched(mn_spec["dataset"], mn_spec["config"], mn_spec["split"], mn_spec["row_indices"])
    for i, ridx in enumerate(mn_spec["row_indices"]):
        row = mn_rows[ridx]
        clip_id = f"monsoon_enin_{i:02d}"
        relpath = f"wav/{clip_id}.wav"
        dst = cache_dir / relpath
        if force or not dst.exists():
            download_row_audio(row, dst, ffmpeg_bin)
        meta = wav_metadata(dst)
        manifest.append(
            {
                "id": clip_id,
                "subset": "monsoon_en_in",
                "duration_bucket": duration_bucket(meta["duration_s"], "monsoon_en_in"),
                "audio_relpath": relpath,
                "duration_s": meta["duration_s"],
                "sample_rate": meta["sample_rate"],
                "channels": meta["channels"],
                "rms_dbfs": meta["rms_dbfs"],
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "reference": row["text"],
                "accent": mn_spec["accent"],
                "region": str(row.get("native_state") or ""),
                "gender": str(row.get("gender") or ""),
                "style": mn_spec["style"],
                "source_dataset": mn_spec["dataset"],
                "source_config": mn_spec["config"],
                "source_split": mn_spec["split"],
                "source_row_idx": ridx,
                "source_utterance_id": str(row.get("id", "")),
                "speaker_id": str(row.get("speaker_id", "")),
                "license": mn_spec["license"],
            }
        )

    # 4. UK & Ireland Dialects (OpenSLR SLR83)
    uk_spec = sources["uk_ireland_dialects"]
    print("[4/5] Fetching UK & Ireland English Dialects (OpenSLR SLR83, 8 rows)...")
    uk_counter = 0
    for cfg_item in uk_spec["configs"]:
        time.sleep(0.8)
        rows = fetch_hf_rows_batched(
            uk_spec["dataset"], cfg_item["config"], cfg_item["split"], cfg_item["row_indices"]
        )
        for ridx in cfg_item["row_indices"]:
            row = rows[ridx]
            clip_id = f"uk_dialect_{uk_counter:02d}_{cfg_item['accent']}"
            uk_counter += 1
            relpath = f"wav/{clip_id}.wav"
            dst = cache_dir / relpath
            if force or not dst.exists():
                download_row_audio(row, dst, ffmpeg_bin)
            meta = wav_metadata(dst)
            manifest.append(
                {
                    "id": clip_id,
                    "subset": "uk_ireland_dialects",
                    "duration_bucket": duration_bucket(meta["duration_s"], "uk_ireland_dialects"),
                    "audio_relpath": relpath,
                    "duration_s": meta["duration_s"],
                    "sample_rate": meta["sample_rate"],
                    "channels": meta["channels"],
                    "rms_dbfs": meta["rms_dbfs"],
                    "size_bytes": meta["size_bytes"],
                    "sha256": meta["sha256"],
                    "reference": row["text"],
                    "accent": cfg_item["accent"],
                    "style": uk_spec["style"],
                    "source_dataset": uk_spec["dataset"],
                    "source_config": cfg_item["config"],
                    "source_split": cfg_item["split"],
                    "source_row_idx": ridx,
                    "source_utterance_id": str(row.get("line_id", "")),
                    "speaker_id": str(row.get("speaker_id", "")),
                    "license": uk_spec["license"],
                }
            )

    # 5. Deterministic silence & low-noise edge cases
    sil_spec = sources["silence_edge"]
    print(f"[5/5] Generating {len(sil_spec['clips'])} deterministic silence/low-noise edge clips...")
    base_seed = int(sil_spec["seed"])
    for idx, clip in enumerate(sil_spec["clips"]):
        clip_id = clip["id"]
        relpath = f"wav/{clip_id}.wav"
        dst = cache_dir / relpath
        if force or not dst.exists():
            generate_synthetic_wav(clip, base_seed + idx, dst)
        meta = wav_metadata(dst)
        manifest.append(
            {
                "id": clip_id,
                "subset": "silence_edge",
                "duration_bucket": "silence_edge",
                "audio_relpath": relpath,
                "duration_s": meta["duration_s"],
                "sample_rate": meta["sample_rate"],
                "channels": meta["channels"],
                "rms_dbfs": meta["rms_dbfs"],
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "reference": "",
                "accent": "none",
                "style": sil_spec["style"],
                "synthetic_kind": clip["kind"],
                "license": sil_spec["license"],
            }
        )

    # Write manifest.jsonl & summary
    manifest_path = cache_dir / "manifest.jsonl"
    with manifest_path.open("w", encoding="utf-8") as f:
        for entry in manifest:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    summary: dict[str, Any] = {
        "schema_version": spec["schema_version"],
        "name": spec["name"],
        "num_clips": len(manifest),
        "total_duration_s": round(sum(e["duration_s"] for e in manifest), 2),
        "total_size_bytes": sum(e["size_bytes"] for e in manifest),
        "subsets": {},
        "duration_buckets": {},
    }
    for e in manifest:
        sub = summary["subsets"].setdefault(
            e["subset"], {"clips": 0, "duration_s": 0.0, "reference_words": 0}
        )
        sub["clips"] += 1
        sub["duration_s"] = round(sub["duration_s"] + e["duration_s"], 2)
        sub["reference_words"] += len(e["reference"].split())

        b = summary["duration_buckets"].setdefault(e["duration_bucket"], {"clips": 0, "duration_s": 0.0})
        b["clips"] += 1
        b["duration_s"] = round(b["duration_s"] + e["duration_s"], 2)

    (cache_dir / "corpus_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"Prepared corpus manifest: {manifest_path}")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return verify_corpus(cache_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare/verify Inkwisp public ASR benchmark corpus.")
    parser.add_argument(
        "--spec",
        type=Path,
        default=Path(__file__).resolve().parent / "corpus_spec.json",
        help="Path to corpus_spec.json",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=default_cache_dir(),
        help="Output cache directory outside git",
    )
    parser.add_argument("--verify", action="store_true", help="Verify an already-prepared corpus without downloading")
    parser.add_argument("--force", action="store_true", help="Re-download and regenerate all WAV files")
    args = parser.parse_args()

    if args.verify:
        return verify_corpus(args.cache_dir)
    return prepare_corpus(args.spec, args.cache_dir, force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
