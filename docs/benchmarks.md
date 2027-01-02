# Inkwisp ASR & Performance Benchmarks

> **Current comparison:** [January 2027 profiles and scores](model-scores.md)
> compare 14 configurations including the Rust TinyASR worker, native CUDA
> and Vulkan on the same short clips. The report below is the previous
> baseline, retained for its corpus construction, worker runs and cache tests.

This document reports reproducible offline ASR accuracy, latency, memory, and hardware telemetry benchmarks for Inkwisp on a real Linux laptop, backed by sanitized per-sample CSV and JSON proof files in [`bench/results/`](https://github.com/AdarshJ173/inkwisp/tree/main/bench/results).

## Earlier Vulkan baseline

- **Recommended on this laptop**: **`inkwisp-native-engine`** ([`handy-computer/transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) `v0.6.0`) running pinned [Cohere Transcribe 2.0 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) GGUF **`Q4_K_M`** ([`handy-computer/cohere-transcribe-2.0-nano-gguf`](https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf), rev `e964315c3683c5c767418452ccce0819f455ac11`, Apache-2.0) on **`vulkan:dgpu`** (NVIDIA GeForce RTX 4050 Laptop GPU) in English **`clean`** mode.
- **WAV-to-text via CLI/daemon performance (all 40 clips, 366.16 s, 926 normalized reference words; excludes microphone capture and GUI paste, which are measured in separate QA)**:
  - **Warm speech WAV-to-text latency**: **`p50 = 33.76 ms`**, **`p95 = 298.79 ms`**, aggregate **`RTF = 0.0072` (`138.4x` real-time)**. For short utterances (`<4 s`), WAV-to-text latency via CLI/daemon (covering CLI launch, Unix socket IPC, silence gating, and GPU inference, not measured release-to-paste) is **`p50 = 24.27 ms` / `p95 = 31.80 ms`**.
  - **Cold daemon startup**: **`531.5 ms`** (`7.1 MiB` Rust daemon RSS, `512–639 MiB` engine RSS, `447 MiB` peak GPU VRAM on `Q4_K_M` vs `2,372 MiB` on ONNX CUDA `FP16`).
  - **Accuracy**: **`1.94%` micro-WER (`open_asr`)** in `clean` mode (`0.64%` LibriSpeech clean, `5.81%` Monsoon `en-IN`, `1.22%` UK/IE dialects, `0.34%` on `>35 s` passages) and **`1.73%` micro-WER** in `verbatim` mode, with **0.00% WER loss between `Q4_K_M`, `Q8_0`, ONNX `INT8`, and ONNX `FP16`** across all 926 reference words.
  - **Silence safety**: **`0/3` hallucinated clips (`0` words)** gated in **`1.18 ms`** median wall time.
- **Device selection semantics**: Explicit `--device vulkan:dgpu` is **strict** per [`native/README.md`](https://github.com/AdarshJ173/inkwisp/blob/main/native/README.md) (it fails fast rather than silently falling back). Automatic hardware fallback (`vulkan:dgpu -> cuda [when built] -> vulkan:igpu -> cpu`) occurs **only** when `--device auto` is configured.

## Test Hardware & Telemetry Limitations

All measurements were collected directly on a local x86_64 Linux laptop with no system-level tuning profile changes, no `sudo`, and no live microphone capture:

- **CPU**: AMD Ryzen AI 9 365 w/ Radeon 880M (10 physical cores / 20 threads, AVX2, AVX-512, AVX-VNNI, AVX512-BF16, default observed scaling governor `performance`)
- **Integrated GPU**: AMD Radeon 880M Graphics (RADV STRIX1, Mesa 26.3.3, Vulkan 1.4.363, `KHR_coopmat_m1`)
- **Discrete GPU**: NVIDIA GeForce RTX 4050 Laptop GPU (6,141 MiB VRAM, driver `620.85.02`, CUDA UMD `13.5`, Vulkan 1.4.357, `NV_coopmat2v`)
- **RAM**: 22 GiB system memory
- **OS**: Linux x86_64 (`7.4.0-6-cachyos`)

### Power, Energy & Accelerator Measurement Limitations

- **CPU package energy (RAPL)**: `/sys/class/powercap/intel-rapl:0/energy_uj` returns `Permission denied` for non-root users; direct package Joules/Wh are not measured.
- **Battery discharge power**: The test machine remained connected to AC mains (`AC0/online = 1`, `BAT0/power_now = 0`), so battery discharge wattage is unavailable.
- **dGPU instantaneous power**: `nvidia-smi` reports transient anomalous wattage when the hybrid dGPU wakes from idle P8 (observed `588 W / 75 W` idle spike vs `11.77 W` at P0), so instantaneous wattage is omitted.
- **AMD Ryzen AI NPU**: `/dev/accel/accel0` (Strix Point `aie2p`) is blocked for unprivileged execution on this host (8 MiB `RLIMIT_MEMLOCK`, missing XRT/VitisAI EP, ABI mismatch); see [`docs/acceleration.md`](https://github.com/AdarshJ173/inkwisp/blob/main/docs/acceleration.md). Zero simulated or CPU-fallback NPU numbers are included here.
- **Verified proxies reported**: Active hardware provider verification (`ready` payload / ORT `get_providers()` / Vulkan device strings), per-process GPU VRAM (`nvidia-smi --query-compute-apps`), directly observed GPU temperatures (`temperature.gpu`, parsed as float °C on driver `620.85.02`), peak host RSS (`VmHWM` from `/proc/<pid>/status`), `/proc/loadavg`, synchronous wall-clock latency, and Real-Time Factor (RTF).

## Public Benchmark Corpus (`inkwisp-public-asr-bench-v1`)

All audio comes from public, permissively licensed human speech datasets plus deterministic synthetic silence/low-noise edge clips. **Zero user audio or private recordings are used.** Audio is downloaded outside git and canonicalized via `ffmpeg` to **16 kHz, mono, 16-bit signed little-endian PCM WAV (`pcm_s16le`)** with SHA-256 verification (`bench/prepare_corpus.py`).

| Subset | Source Dataset & License | Clips | Total Audio (s) | Raw Ref Words | `open_asr` Ref Words | Accent / Style | Deterministic Selection Rule |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |
| `librispeech_clean` | [LibriSpeech `test-clean`](https://huggingface.co/datasets/openslr/librispeech_asr) ([OpenSLR SLR12](https://www.openslr.org/12), CC BY 4.0) | 15 | 122.07 | 311 | 313 | General English / read audiobook (10 speakers) | 3 rows from each of 5 spaced 100-row windows (`0, 500, 1000, 1500, 2000`), disjoint from `long_gt35s` |
| `monsoon_en_in` | [Voice Arena Monsoon `en-IN` public test](https://huggingface.co/datasets/VoiceArena/MonsoonASR-Open-ASR-leaderboard-en-IN) ([Open ASR Global South](https://huggingface.co/blog/open-asr-leaderboard-global-south), CC BY 4.0) | 12 | 89.70 | 235 | 241 | Indian English across 10 states / spontaneous conversational (12 speakers) | First 12 contiguous rows (`0..11`), unfiltered |
| `uk_ireland_dialects` | [Google UK & Ireland English Dialects](https://huggingface.co/datasets/ylacombe/english_dialects) ([OpenSLR SLR83](https://www.openslr.org/83/), CC BY-SA 4.0) | 8 | 42.66 | 81 | 82 | Scottish, Irish, Welsh, Northern UK / short assistant prompts | First 2 rows (`0, 1`) from each of 4 regional configs |
| `long_gt35s` | [LibriSpeech `test-clean`](https://huggingface.co/datasets/openslr/librispeech_asr) (CC BY 4.0, consecutive chapter passages) | 2 | 102.22 | 291 | 290 | General English / continuous multi-sentence (`>35 s` window stress test) | Consecutive same-speaker, same-chapter rows (`1..4` = 54.83 s; `79..82` = 47.38 s) joined with 0.4 s pauses |
| `silence_edge` | Deterministic synthetic PCM WAV (`bench/prepare_corpus.py`, seed `20261229`) | 3 | 9.50 | 0 | 0 | Digital silence (`1.5 s`, `5.0 s`) + `-55 dBFS` white noise (`3.0 s`) | Evaluates hallucination rate and silence-gating latency |
| **Total** | | **40** | **366.16** | **918** | **926** | **11.2 MB canonical PCM16 WAV** | **100% SHA-256 verified** |

Note: `open_asr` normalization expands English contractions (e.g., `i'm` -> `i am`, `there's` -> `there is`), increasing total normalized reference tokens from 918 surface words to 926 normalized reference words.

### Duration Buckets

| Bucket | Clips | Total Audio (s) | Purpose |
| :--- | ---: | ---: | :--- |
| `short_lt4s` (<4 s) | 10 | 27.80 | Short voice commands and minimum response latency floor |
| `medium_4_15s` (4–15 s) | 23 | 187.17 | Typical desktop dictation sentences |
| `long_15_35s` (15–35 s) | 2 | 39.48 | Upper single-window speech (`<35 s` Cohere Nano native window) |
| `long_gt35s` (>35 s) | 2 | 102.22 | Multi-sentence long-audio window and pause-aware chunking test (47.4 s & 54.8 s) |
| `silence_edge` | 3 | 9.50 | Hallucination and silence-gating check |

## Evaluation Methodology

- **Micro-WER (primary)**: Strictly \(\frac{\sum (S + D + I)}{\sum N_{\text{ref}}}\) across each subset and all 37 speech clips (`926` normalized words), matching the [Open ASR Leaderboard](https://huggingface.co/spaces/hf-audio/open_asr_leaderboard) convention.
- **Text normalizers (`bench/metrics.py`)**:
  - `open_asr` (primary): NFKC, lowercase, bracket stripping, standard English contraction expansion, cardinal digits `0..99` to words, UK/US spelling normalization, punctuation stripping.
  - `basic` (strict surface): Lowercase and punctuation removal preserving contractions and surface digits.
  - `no_fillers` (diagnostic only): `open_asr` minus hesitation tokens (`uh`, `um`, `ahh`, `aah`, `ah`, `er`, `erm`, `hm`, `hmm`), used strictly to separate intentional `clean`-mode disfluency cleanup on spontaneous `monsoon_en_in` speech from transcription errors.
- **Same-mode policy**: `verbatim` runs are compared directly against `verbatim` runs (`1.73%`), and `clean` runs directly against `clean` runs (`1.94%`), with explicit mode labels in every table and CSV row.
- **Synchronous timing integrity**: Every published run in [`bench/results/`](https://github.com/AdarshJ173/inkwisp/tree/main/bench/results) uses strictly synchronous request-response timing (persistent worker `serve --stdio` or live daemon CLI `inkwisp transcribe-file`), cold startup is separated from warm transcription (`warmup_clips=3`), and `bench/export_results.py` enforces `wall_ms >= infer_ms` on every single clip row (`520/520` rows verified across 13 full-corpus runs).

## Measured Results (All 40 Clips, Full Corpus)

All 13 published runs evaluated the **complete 40-clip corpus** (`is_full_corpus=true`, `0` failed clips). WAV-to-text CLI/daemon runs (Rust daemon + CLI + Unix IPC + silence gate + pause-aware chunking; excluding mic capture and GUI paste) are separated from model-only persistent worker runs.

### Table 1A: WAV-to-Text via CLI & Warm Rust Daemon (`inkwisp transcribe-file`, Not Measured Release-to-Paste)

| Run ID | Backend & Verified Provider | Quant | Mode | Daemon Cold Start (ms) | Warm p50 (ms) | Warm p95 (ms) | Agg RTF (RTFx) | All Speech WER (`open_asr`) | LibriSpeech WER | Monsoon en-IN WER | UK/IE WER | Long >35s WER | Silence Halluc. | Engine Peak RSS (MiB) |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: |
| **`e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean`** (Recommended on this laptop) | Native `vulkan:dgpu` (Vulkan RTX 4050) | `q4_k_m` | `clean` | 531.5 | **33.76** | **298.79** | **0.0072 (138.4x)** | **1.94%** | **0.64%** | 5.81% | 1.22% | 0.34% | **0/3 (0w)** | 639.4 |
| `e2e_runtime_cuda_fp16_verbatim` | ONNX `cuda` (`CUDAExecutionProvider`) | `fp16` | `verbatim` | ~1950 | 132.47 | 430.43 | 0.0185 (54.16x) | 1.73% | 0.96% | 4.56% | 1.22% | 0.34% | 0/3 (0w) | 2346.0 |

Note: Daemon RSS for the Rust runtime itself was `7.1 MiB` (`7,280 KiB`) on `e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean`.

### Table 1B: Model-Only Synchronous Persistent Workers (`serve --stdio`, Cold Load Separated from Warm Transcription)

| Run ID | Engine & Verified Provider | Quant | Mode | Cold Ready (ms) | Warm p50 (ms) | Warm p95 (ms) | Agg RTF (RTFx) | All Speech WER (`open_asr`) | LibriSpeech WER | Monsoon en-IN WER | UK/IE WER | Long >35s WER | Silence Halluc. | Peak RSS (MiB) | Peak GPU VRAM (MiB) |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: | ---: |
| `native_worker_vulkan_rtx4050_q4_k_m_clean` | Native Vulkan0 (RTX 4050, warm cache) | `q4_k_m` | `clean` | 450.08 | **30.41** | **136.26** | **0.0052 (194.33x)** | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 607.7 | 447 |
| `native_worker_vulkan_rtx4050_q4_k_m_verbatim` | Native Vulkan0 (RTX 4050, warm cache) | `q4_k_m` | `verbatim` | 455.36 | **30.72** | **135.17** | **0.0051 (196.03x)** | **1.73%** | 0.96% | 4.56% | 1.22% | 0.34% | 0/3 (0w) | 607.4 | 447 |
| `native_worker_vulkan_rtx4050_q8_0_clean` | Native Vulkan0 (RTX 4050) | `q8_0` | `clean` | 702.43 | 30.37 | 148.25 | 0.0056 (178.18x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 595.9 | 627 |
| `native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache` | Native Vulkan0 (first-ever cold shader cache) | `q4_k_m` | `clean` | 1954.72 | 36.04 | 907.65 | 0.0267 (37.42x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 807.4 | 447 |
| `native_worker_vulkan_igpu880m_q4_k_m_clean` | Native Vulkan1 (AMD Radeon 880M iGPU) | `q4_k_m` | `clean` | 545.48 | 70.39 | 282.06 | 0.0110 (91.10x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 590.0 | 82* |
| `native_worker_cpu_q8_0_clean` | Native CPU (Ryzen AI 9 365 AVX-512) | `q8_0` | `clean` | 428.31 | 141.58 | 866.56 | 0.0287 (34.84x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 1260.4 | 82* |
| `onnx_cuda_fp16_verbatim` | ONNX `CUDAExecutionProvider` (RTX 4050) | `fp16` | `verbatim` | 1950.60 | 155.84 | 330.86 | 0.0180 (55.51x) | 1.73% | 0.96% | 4.56% | 1.22% | 0.34% | 0/3 (0w) | 2472.9 | 2372 |
| `onnx_cuda_fp16_clean` | ONNX `CUDAExecutionProvider` (RTX 4050) | `fp16` | `clean` | 2089.87 | 136.03 | 338.39 | 0.0173 (57.71x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 2454.6 | 2372 |
| `onnx_cpu_int8_verbatim` | ONNX `CPUExecutionProvider` (6 threads) | `int8` | `verbatim` | 1247.01 | 248.24 | 1030.70 | 0.0409 (24.47x) | 1.73% | 0.96% | 4.56% | 1.22% | 0.34% | 0/3 (0w) | 1398.6 | 0 |
| `onnx_cpu_int8_clean` | ONNX `CPUExecutionProvider` (6 threads) | `int8` | `clean` | 1085.31 | 260.56 | 1045.20 | 0.0402 (24.86x) | 1.94% | 0.96% | 5.39% | 1.22% | 0.34% | 0/3 (0w) | 1406.7 | 0 |
| `onnx_hybrid_fp16_verbatim` | ONNX Hybrid (`CUDA` enc + `CPU` dec) | `fp16` | `verbatim` | 2230.15 | 269.00 | 1091.46 | 0.0415 (24.12x) | 1.73% | 0.96% | 4.56% | 1.22% | 0.34% | 0/3 (0w) | 2847.9 | 1510 |

\*On `inkwisp-native-engine` built with both Vulkan and CUDA backends enabled (`TRANSCRIBE_CUDA=ON`), `ggml_cuda_init()` probes the RTX 4050 during startup and retains an ~82 MiB CUDA context even when `--device vulkan:igpu` or `--device cpu` executes all tensors off the dGPU; building without CUDA (`TRANSCRIBE_CUDA=OFF`) or using ONNX CPU avoids this 82 MiB context.

### Table 2: Warm Latency & Throughput by Audio Duration Bucket

| Run ID | Short `<4 s` p50 / p95 (ms) | Medium `4–15 s` p50 / p95 (ms) | Long `15–35 s` mean (ms) | Long `>35 s` mean (ms) / RTFx | Silence p50 (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean` | **24.27 / 31.80** | **37.66 / 92.58** | 120.31 | 302.89 (168.73x) | 1.18 |
| `native_worker_vulkan_rtx4050_q4_k_m_clean` | 21.46 / 27.92 | 33.61 / 71.28 | 94.53 | 240.29 (212.69x) | 0.19 |
| `native_worker_vulkan_rtx4050_q4_k_m_verbatim` | 18.79 / 29.95 | 35.16 / 75.04 | 90.94 | 242.44 (210.80x) | 0.19 |
| `native_worker_vulkan_rtx4050_q8_0_clean` | 20.41 / 27.98 | 39.40 / 81.03 | 97.23 | 270.26 (189.10x) | 0.49 |
| `native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache` | 23.57 / 523.35 | 41.56 / 875.23 | 104.32 | 260.26 (196.37x) | 0.19 |
| `native_worker_vulkan_igpu880m_q4_k_m_clean` | 43.14 / 93.76 | 71.44 / 147.43 | 186.99 | 527.21 (96.94x) | 0.27 |
| `native_worker_cpu_q8_0_clean` | 86.56 / 112.71 | 187.70 / 406.79 | 619.59 | 1469.63 (34.78x) | 0.20 |
| `onnx_cuda_fp16_verbatim` | 123.35 / 157.04 | 160.80 / 227.66 | 238.24 | 574.68 (88.93x) | 15.40 |
| `onnx_cuda_fp16_clean` | 112.11 / 127.35 | 141.14 / 223.07 | 251.39 | 580.13 (88.10x) | 2.58 |
| `e2e_runtime_cuda_fp16_verbatim` | 114.50 / 128.70 | 140.01 / 216.00 | 352.72 | 690.62 (74.00x) | 1.23 |
| `onnx_cpu_int8_verbatim` | 200.21 / 235.56 | 299.48 / 551.20 | 678.00 | 1882.38 (27.15x) | 2.54 |
| `onnx_cpu_int8_clean` | 174.12 / 218.49 | 273.03 / 512.12 | 685.98 | 1906.57 (26.81x) | 3.31 |
| `onnx_hybrid_fp16_verbatim` | 177.81 / 234.72 | 283.92 / 572.28 | 713.22 | 1875.60 (27.25x) | 3.78 |

### Table 3: Normalizer & Mode Diagnostics (Micro-WER / CER across 926 Normalized Ref Words)

| Run ID | Mode | All Speech `open_asr` WER (S/D/I) | All Speech `basic` WER | All Speech CER | Monsoon `open_asr` WER | Monsoon `no_fillers` WER (diag.) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| `e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean` | `clean` | 1.94% (5/10/3) | 2.83% | 1.13% | 5.81% | 3.81% |
| All model-only `clean` runs (Native `Q4_K_M`, `Q8_0`, iGPU, CPU; ONNX CUDA `FP16`, CPU `INT8`) | `clean` | 1.94% (5/11/2) | 2.83% | 1.07% | 5.39% | 3.39% |
| All model-only `verbatim` runs (Native `Q4_K_M`; ONNX CUDA `FP16`, CPU `INT8`, Hybrid `FP16`) | `verbatim` | 1.73% (10/3/3) | 2.61% | 0.76% | 4.56% | 3.39% |
| `e2e_runtime_cuda_fp16_verbatim` | `verbatim` | 1.73% (11/2/3) | 2.61% | 0.80% | 4.56% | 3.39% |

Notice why `clean` mode shows `1.94%` vs `verbatim` `1.73%`: on spontaneous `monsoon_en_in` clips whose ground truth includes spoken hesitation tokens (`ahh`, `aah`, `hm`), `clean` intentionally omits those fillers (increasing deletions from 3 to 11 while dropping substitutions from 10 to 5), whereas under `no_fillers` both modes achieve the exact same **`3.39%`** Monsoon WER.

### Table 4: Verified Hardware Telemetry (Observed GPU Temps & System Load)

| Run ID | Verified Provider | GPU Temp Start -> End (°C) | LoadAvg 1m Start -> End |
| :--- | :--- | ---: | ---: |
| `e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean` | `Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)` | 52.2 -> 59.5 | 1.62 -> 1.62 |
| `native_worker_vulkan_rtx4050_q4_k_m_clean` | `Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)` | 48.5 -> 57.5 | 1.74 -> 1.68 |
| `native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache` | `Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)` | 49.2 -> 60.9 | 0.86 -> 0.97 |
| `native_worker_vulkan_rtx4050_q4_k_m_verbatim` | `Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)` | 55.5 -> 61.8 | 0.97 -> 1.05 |
| `native_worker_vulkan_rtx4050_q8_0_clean` | `Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)` | 55.5 -> 62.5 | 1.05 -> 1.13 |
| `native_worker_vulkan_igpu880m_q4_k_m_clean` | `Vulkan (AMD Radeon 880M Graphics (RADV STRIX1))` | 55.0 -> 56.5 | 1.13 -> 1.04 |
| `native_worker_cpu_q8_0_clean` | `CPU (AMD Ryzen AI 9 365 w/ Radeon 880M)` | 55.9 -> 58.0 | 1.11 -> 2.25 |
| ONNX runs (`onnx_*`, `e2e_runtime_cuda_fp16_verbatim`) | `CUDAExecutionProvider` / `CPUExecutionProvider` | n/a (prior to float temp parser fix) | 2.80 -> 7.95 |

## Key Engineering Findings & Scope Caveats

1. **Zero accuracy regression at `Q4_K_M` vs `Q8_0` and `FP16`**: Across all 37 speech clips (926 normalized words spanning US read speech, spontaneous Indian English, UK/Ireland accents, and 47–55 s passages), `Q4_K_M` produced the exact same S/D/I error profile as `Q8_0`, ONNX `INT8`, and ONNX `FP16`, while using only `447 MiB` VRAM (vs `627 MiB` `Q8_0`, `2,372 MiB` ONNX CUDA `FP16`) and `335 MB` disk.
2. **One-time NVIDIA Vulkan shader cache warmup**: The very first launch of a new `inkwisp-native-engine` binary on NVIDIA Vulkan compiles SPIR-V `NV_coopmat2v` pipelines (`native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache`: `1954.7 ms` cold ready, `p95 = 907.7 ms`, `37.4x RT`). Once cached by the NVIDIA Vulkan driver, every subsequent launch runs at `450.1 ms` cold ready, `p50 = 30.4 ms`, `p95 = 136.3 ms`, `194.3x RT`.
3. **Why ONNX CUDA FP16 was slower on 40 clips than single-clip smoke (`136–156 ms` vs `39 ms`)**: Per-clip inspection of `onnx_cuda_fp16_verbatim.csv` showed that the 3 clips whose exact audio length was seen during warmup ran in `37.6–46.5 ms`, while every unseen utterance duration incurred an ~85–90 ms cuDNN convolution algorithm-search penalty. Native Vulkan `transcribe.cpp` does not suffer this per-shape cuDNN search penalty once shaders are cached.
4. **Why Hybrid ONNX (`CUDA` encoder + `CPU` decoder) is not recommended**: `onnx_hybrid_fp16_verbatim` (`24.12x RT`, `p50 = 269.0 ms`, `1,510 MiB` VRAM) was slightly slower than pure ONNX CPU `INT8` (`24.47x RT`, `p50 = 248.2 ms`, `0 MiB` VRAM) because sequential autoregressive token decoding on CPU dominates runtime.
5. **AMD Radeon 880M iGPU beats ONNX RTX 4050 CUDA**: Native Vulkan on the integrated Radeon 880M (`91.1x RT`, `p50 = 70.4 ms`, `590 MiB` RSS) ran ~1.6x faster than ONNX `CUDAExecutionProvider` on the discrete RTX 4050 (`57.7x RT`, `p50 = 136.0 ms`, `2,372 MiB` VRAM), making `--device vulkan:igpu` (or `--device auto` on systems without a discrete GPU) an exceptional low-footprint option.
6. **Mandatory RMS silence gating proven empirically**: During exploratory diagnostics, raw unwrapped `transcribe-cli` (no silence gate) hallucinated on `2/3` pure digital-silence clips (`16–20` words, e.g. `"So, this is the first time."` and `"And then we have the, the..."`), and async `--batch` stdout deltas produced invalid `wall_ms < infer_ms` readings on clip #0 and were discarded. Both `inkwisp-native-engine` and `inkwisp-engine` plus the Rust daemon silence gate achieved **`0/3` hallucinations (`0` words)** in `0.19–1.18 ms`.
7. **Corpus size caveat**: 40 clips (926 normalized reference words) provide a clean, honest, reproducible laptop benchmark across 4 accents, long >35 s passages, and silence edge cases, but 1 single word flip changes overall WER by `0.11 pp`. Do not extrapolate sub-0.2 pp differences as statistically significant.

## Published Raw Proof Artifacts (`bench/results/`)

Every run above has sanitized per-sample CSV and JSON files committed under [`bench/results/`](https://github.com/AdarshJ173/inkwisp/tree/main/bench/results) containing clip ID, subset, duration, verified provider, reference & hypothesis text, S/D/I counts, `open_asr`/`basic` WER, CER, `wall_ms`, `infer_ms`, `rtf_wall`, chunk count, and silence-detection flags:

- Consolidated summary: [`bench/results/summary.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/summary.csv) and [`bench/results/summary.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/summary.json)
- Recommended on this laptop (WAV-to-text via CLI/daemon): [`e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean.json)
- Native synchronous worker (`inkwisp-native-engine serve --stdio`):
  - [`native_worker_vulkan_rtx4050_q4_k_m_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_clean.json)
  - [`native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_clean_coldcache.json)
  - [`native_worker_vulkan_rtx4050_q4_k_m_verbatim.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_verbatim.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q4_k_m_verbatim.json)
  - [`native_worker_vulkan_rtx4050_q8_0_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q8_0_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_rtx4050_q8_0_clean.json)
  - [`native_worker_vulkan_igpu880m_q4_k_m_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_igpu880m_q4_k_m_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_vulkan_igpu880m_q4_k_m_clean.json)
  - [`native_worker_cpu_q8_0_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_cpu_q8_0_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/native_worker_cpu_q8_0_clean.json)
- ONNX synchronous worker & CLI/daemon baseline (`inkwisp-engine serve --stdio` & `inkwisp daemon`):
  - [`onnx_cuda_fp16_verbatim.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cuda_fp16_verbatim.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cuda_fp16_verbatim.json)
  - [`onnx_cuda_fp16_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cuda_fp16_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cuda_fp16_clean.json)
  - [`e2e_runtime_cuda_fp16_verbatim.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/e2e_runtime_cuda_fp16_verbatim.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/e2e_runtime_cuda_fp16_verbatim.json)
  - [`onnx_cpu_int8_verbatim.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cpu_int8_verbatim.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cpu_int8_verbatim.json)
  - [`onnx_cpu_int8_clean.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cpu_int8_clean.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_cpu_int8_clean.json)
  - [`onnx_hybrid_fp16_verbatim.csv`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_hybrid_fp16_verbatim.csv) / [`.json`](https://github.com/AdarshJ173/inkwisp/blob/main/bench/results/onnx_hybrid_fp16_verbatim.json)

## Reproducing the Benchmark

```bash
# 1. Prepare and checksum-verify the 40-clip public corpus outside git
python3 bench/prepare_corpus.py
python3 bench/prepare_corpus.py --verify

# 2. Run benchmark harness unit tests
python3 -m unittest discover -s bench -p "test_*.py" -v

# 3. Reproduce model-only native Vulkan Q4_K_M clean run
python3 bench/run_benchmark.py \
  --run-id native_worker_vulkan_rtx4050_q4_k_m_clean \
  --adapter inkwisp-engine-serve \
  --cmd "${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/bin/inkwisp-native-engine serve --stdio --allow-file-input --device vulkan:dgpu --quantization q4_k_m --language en --mode clean" \
  --language en --mode clean --warmup-clips 3

# 4. Export sanitized CSV/JSON proof files (with privacy + wall_ms>=infer_ms checks)
python3 bench/export_results.py ~/.cache/inkwisp-bench/results/*.json --out-dir bench/results

# 5. Generate Markdown summary tables
python3 bench/score_predictions.py ~/.cache/inkwisp-bench/results/*.json
```
