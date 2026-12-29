# Inkwisp ASR & Performance Benchmarks

This document defines the reproducible offline ASR benchmark methodology, public human-speech test corpus, hardware/telemetry envelope, and on-device measured results for Inkwisp.

> **Status**: Corpus (`inkwisp-public-asr-bench-v1`, 40 clips, 366.2 s, 918 reference words) and evaluation harness (`bench/`) are built, verified, and unit-tested. Live on-device benchmark tables will be appended below as isolated, non-overlapping GPU/CPU/Vulkan/NPU/runtime measurement slots complete.

## Test Hardware & Telemetry Limitations

All measurements are taken directly on a local x86_64 Linux laptop with no system-level tuning profile changes, no `sudo`, and no live microphone capture:

- **CPU**: AMD Ryzen AI 9 365 w/ Radeon 880M (10 physical cores / 20 threads, AVX2, AVX-512, AVX-VNNI, AVX512-BF16, default observed scaling governor `performance`)
- **RAM**: 22 GiB system memory
- **Discrete GPU**: NVIDIA GeForce RTX 4050 Laptop GPU (6,141 MiB VRAM, driver `620.85.02`, CUDA UMD `13.5`)
- **OS**: Linux x86_64 (`7.4.0-6-cachyos`)

### Power, Energy & Thermal Measurement Limitations

To avoid misleading energy claims, we explicitly document what cannot be directly measured without root privileges on this laptop:

- **CPU package energy (RAPL)**: `/sys/class/powercap/intel-rapl:0/energy_uj` returns `Permission denied` for non-root users; direct package Joules/Wh are therefore **not** measured.
- **Battery discharge power**: The test machine is connected to AC mains (`AC0/online = 1`, `BAT0/power_now = 0`), so battery discharge wattage is unavailable.
- **dGPU power telemetry**: `nvidia-smi` reports transient/anomalous wattage readings when the hybrid dGPU transitions out of idle P8 (observed bogus idle spike `588 W / 75 W` vs `11.77 W` at P0), so raw instantaneous wattage is **not** used to claim Wh consumption.
- **Verified proxies reported instead**: Active execution provider verification (`get_providers()` / backend logs), per-process GPU VRAM (`nvidia-smi --query-compute-apps`, confirming `0 MiB` dGPU allocation for CPU runs), GPU P-state and temperature (`temperature.gpu`, only when directly measured during the run), process peak RSS (`VmHWM` from `/proc/<pid>/status`), wall-clock latency, and Real-Time Factor (RTF).

## Public Benchmark Corpus (`inkwisp-public-asr-bench-v1`)

The benchmark uses exclusively public, permissively licensed human speech plus deterministic synthetic silence/low-noise edge clips. **Zero user audio or private recordings are used.** All audio files are downloaded outside git (`${INKWISP_BENCH_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp-bench/corpus}`) and normalized via `ffmpeg` to canonical **16 kHz, mono, 16-bit signed little-endian PCM WAV (`pcm_s16le`)** using `bench/prepare_corpus.py`.

| Subset | Source Dataset & License | Clips | Total Audio (s) | Ref Words | Accent / Style | Deterministic Selection Rule |
| :--- | :--- | ---: | ---: | ---: | :--- | :--- |
| `librispeech_clean` | [LibriSpeech `test-clean`](https://huggingface.co/datasets/openslr/librispeech_asr) ([OpenSLR SLR12](https://www.openslr.org/12), CC BY 4.0) | 15 | 122.07 | 311 | General English / read audiobook (10 speakers) | 3 rows from each of 5 spaced 100-row windows (`0, 500, 1000, 1500, 2000`), disjoint from `long_gt35s` |
| `monsoon_en_in` | [Voice Arena Monsoon `en-IN` public test](https://huggingface.co/datasets/VoiceArena/MonsoonASR-Open-ASR-leaderboard-en-IN) ([Open ASR Global South](https://huggingface.co/blog/open-asr-leaderboard-global-south), CC BY 4.0) | 12 | 89.70 | 235 | Indian English across 10 states / spontaneous conversational (12 speakers) | First 12 contiguous rows (`0..11`) with no filtering or cherry-picking |
| `uk_ireland_dialects` | [Google UK & Ireland English Dialects](https://huggingface.co/datasets/ylacombe/english_dialects) ([OpenSLR SLR83](https://www.openslr.org/83/), CC BY-SA 4.0) | 8 | 42.66 | 81 | Scottish, Irish, Welsh, Northern UK / short assistant prompts | First 2 rows (`0, 1`) from each of 4 regional configs |
| `long_gt35s` | [LibriSpeech `test-clean`](https://huggingface.co/datasets/openslr/librispeech_asr) (CC BY 4.0, reconstructed consecutive chapter passages) | 2 | 102.22 | 291 | General English / continuous multi-sentence (>35 s window test) | Consecutive same-speaker, same-chapter rows (`1..4` = 54.83 s; `79..82` = 47.38 s) joined with 0.4 s pauses |
| `silence_edge` | Deterministic synthetic PCM WAV (`bench/prepare_corpus.py`, seed `20261229`) | 3 | 9.50 | 0 | Digital silence (`1.5 s`, `5.0 s`) + `-55 dBFS` white noise (`3.0 s`) | Evaluates hallucination rate and VAD/silence gating latency |
| **Total** | | **40** | **366.16** | **918** | **11.2 MB canonical PCM16 WAV** | **100% SHA-256 verified** |

### Duration Buckets

| Bucket | Clips | Total Audio (s) | Purpose |
| :--- | ---: | ---: | :--- |
| `short_lt4s` (<4 s) | 10 | 27.80 | Quick dictation commands & short-utterance latency floor |
| `medium_4_15s` (4–15 s) | 23 | 187.17 | Typical desktop dictation sentences |
| `long_15_35s` (15–35 s) | 2 | 39.48 | Upper single-window speech (<35 s Cohere Nano limit) |
| `long_gt35s` (>35 s) | 2 | 102.22 | Multi-segment VAD / pause-aware chunking stress test (47.4 s & 54.8 s) |
| `silence_edge` | 3 | 9.50 | Hallucination & silence-gating check |

## Evaluation Methodology

### Accuracy Metrics (`bench/metrics.py`)

- **Aggregate Micro-WER (primary)**: Computed strictly as \(\frac{\sum (S + D + I)}{\sum N_{\text{ref}}}\) over each subset and across all speech clips, matching the [Open ASR Leaderboard](https://huggingface.co/spaces/hf-audio/open_asr_leaderboard) convention rather than unweighted mean of per-clip WER. We also report micro-CER and explicit Substitution / Deletion / Insertion counts.
- **Text Normalizers**:
  - `open_asr` (primary): NFKC, lowercase, strip bracketed annotations, expand standard English contractions (`it's` -> `it is`), map cardinal digits `0..99` to spoken words (`13` -> `thirteen`), normalize common UK/US spelling pairs (`catalogue` -> `catalog`), strip punctuation, collapse whitespace.
  - `basic` (strict surface): Lowercase + punctuation removal while preserving contractions and surface digits.
  - `no_fillers` (secondary diagnostic only): `open_asr` minus explicit hesitation tokens (`uh`, `um`, `ahh`, `aah`, `ah`, `er`, `erm`, `hm`, `hmm`), reported only to diagnose how `clean` vs `verbatim` mode behaves on spontaneous speech (`monsoon_en_in`).
- **Same-Mode Comparison Policy**: Primary head-to-head WER comparisons evaluate models in the **same transcript mode** (`verbatim` vs verbatim references/baselines) so `clean` dictation formatting (which intentionally removes disfluencies like `ahh`/`uh` present in Monsoon `en-IN` ground truth) is never unfairly conflated with raw verbatim error rates. Where `clean` mode is measured for dictation quality, it is tagged explicitly as `mode=clean`.
- **Silence Hallucination**: Reported as `hallucinated_clips / 3` and total hallucinated words emitted across `edge_silence_1p5s`, `edge_silence_5p0s`, and `edge_low_noise_3p0s`.

### Timing, Latency & Memory Metrics (`bench/run_benchmark.py`)

- **Cold vs Warm Separation**: Process startup + model load (`cold_ready_ms` / `load_ms`) and warmup passes (`warmup_clips=2`) are always recorded separately from warm transcription metrics.
- **Warm Transcription Timings**: Wall-clock latency per clip (median `p50`, `p95`, `mean`), engine-reported `infer_ms`, per-clip RTF, and aggregate RTF (\(\frac{\sum t_{\text{wall}}}{\sum t_{\text{audio}}}\), with \(\text{RTFx} = 1 / \text{RTF}\)), broken down by duration bucket.
- **Subset Transparency**: Every run record explicitly includes `is_full_corpus` and `subsets_included`; any partial/subset run is prominently labeled `SUBSET` in all tables.
- **Isolated Runs**: CPU, CUDA, Vulkan, and NPU runs are coordinated sequentially with other engineering workflows so background contention does not distort latency numbers (`/proc/loadavg` at start and end is logged per run).

### Candidate Models & Backends Targeted

1. **Primary ONNX (`onnx-asr`)**: [Cohere Transcribe 2.0 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) (450M, Apache-2.0) via pinned ONNX export [`istupakov/cohere-transcribe-2.0-nano-onnx`](https://huggingface.co/istupakov/cohere-transcribe-2.0-nano-onnx) (`6ce832f4e483165db459b89e41fddb5fa764778f`):
   - **RTX 4050 CUDA FP16** (`CUDAExecutionProvider`, verified)
   - **CPU INT8** (`CPUExecutionProvider`, Zen 5 AVX-512 VNNI, 0 MiB dGPU VRAM)
   - **CPU FP32** (accuracy-delta verification vs INT8 if feasible)
2. **Native GGUF Challenger (`transcribe.cpp`)**: Cohere Transcribe 2.0 Nano GGUF (`Q8_0` / `Q4_K_M`) on **Vulkan** and **CPU** (and CUDA if viable), evaluated on the exact same 40 WAV files.
3. **Heterogeneous / NPU Exploration**: Ryzen AI NPU path if verified on-NPU (explicitly verified against silent CPU fallback).
4. **Credible Baseline Comparator**: `nemo-parakeet-tdt-0.6b-v3` INT8 ONNX via [`onnx-asr`](https://istupakov.github.io/onnx-asr/supported-models/) on CPU on the exact same WAV files (as run slots permit).
5. **End-to-End Inkwisp Runtime**: Warm `inkwisp daemon` via `inkwisp transcribe-file --json` (both default pipeline with silence gating + pause-aware chunking, and `--raw`).

## Reproducing the Benchmark

```bash
# 1. Prepare & checksum-verify the 40-clip public corpus outside git
python3 bench/prepare_corpus.py

# 2. Verify corpus & run harness unit tests
python3 bench/prepare_corpus.py --verify
python3 -m unittest discover -s bench -p "test_*.py" -v

# 3. Run an isolated warm benchmark against inkwisp-engine (example: CPU INT8, verbatim)
python3 bench/run_benchmark.py \
  --run-id cohere_onnx_cpu_int8_verbatim \
  --adapter inkwisp-engine-serve \
  --cmd "$HOME/.local/share/inkwisp/venv/bin/inkwisp-engine serve --stdio --device cpu --quantization int8 --allow-file-input" \
  --language en \
  --mode verbatim

# 4. Generate comparison Markdown tables from saved result JSON files
python3 bench/score_predictions.py ~/.cache/inkwisp-bench/results/*.json
```

## Measured Results

Awaiting isolated on-device run slots after engine, native, NPU, and runtime builds complete.
