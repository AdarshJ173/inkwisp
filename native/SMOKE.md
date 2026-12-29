# Native ASR Smoke Measurements (`transcribe.cpp` v0.6.0 + Cohere Transcribe 2.0 Nano GGUF)

Recorded on an isolated benchmark slot coordinated with `benchmark_engineer` (zero overlapping CPU/GPU inference or compilation load).

## Pinned Provenance

- **Engine**: [`handy-computer/transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) `v0.6.0`, commit `fcdf11ce393741db1bf7a84c9d3b6d74c6684866`, tarball SHA-256 `2549f11a50447b95db742844b0c1f7c9eb4a9fa9408aa23ff800e34aa7a1a8a2` (MIT).
- **Model**: [`handy-computer/cohere-transcribe-2.0-nano-gguf`](https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf), pinned revision `e964315c3683c5c767418452ccce0819f455ac11` (Apache-2.0; ported from `CohereLabs/cohere-transcribe-2.0-nano` commit `f99c59783033a47d6258fc658ed64b6e5be9c2de`):
  - `cohere-transcribe-2.0-nano-Q8_0.gguf` (`527,797,280` B, SHA-256 `2afb16bce03e75f2c25aefc3dbc0eaba8734a98a6ddb3bba50147d6b6fcbcd89`)
  - `cohere-transcribe-2.0-nano-Q4_K_M.gguf` (`334,728,224` B, SHA-256 `96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81`)
- **Build configuration**: CMake Release, `-march=native` (AVX-512 / VNNI / BF16), `TRANSCRIBE_VULKAN=ON` (Vulkan 1.4, cooperative matrices `NV_coopmat2v` + `KHR_coopmat_m1`), `TRANSCRIBE_CUDA=ON` (`sm_89`, FlashAttention).

## Host Hardware

- **CPU**: AMD Ryzen AI 9 365 w/ Radeon 880M (10 cores / 20 threads, AVX-512)
- **iGPU**: AMD Radeon 880M Graphics (RADV STRIX1, Mesa 26.3.3, Vulkan 1.4.363, UMA, `KHR_coopmat_m1`)
- **dGPU**: NVIDIA GeForce RTX 4050 Laptop GPU (6 GiB VRAM, compute capability 8.9, driver 620.85.02, CUDA 13.5, Vulkan 1.4.357, `NV_coopmat2v`)

## Single-Clip Smoke Results

- **Test clip**: `ls_clean_00.wav` from OpenSLR LibriSpeech `test-clean` (`6930-75918-0000`, CC-BY-4.0), duration **3.505 s** (`56,080` samples, 16 kHz mono s16le).
- **Reference**: `CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS`
- **Flags**: `-l en --style clean --timestamps none -r 4`
- **Observed transcript (every backend & quantization)**: `Concord returned to its place amidst the tents.` (**0.0% WER** exact match)

| Backend / Device | Quantization | Load (ms) | Warm Inference (ms) | Speed (RTFx) | Stage Split Mel / Enc / Dec (ms) | Peak RSS (MiB) |
|---|---|---:|---:|---:|---:|---:|
| Vulkan dGPU (RTX 4050, `NV_coopmat2v`) | `Q4_K_M` | 118.4 | 24.2 - 25.3 | 138x - 145x | 1.2 / 11.9 / 12.2 | 529.9 |
| Vulkan dGPU (RTX 4050, `NV_coopmat2v`) | `Q8_0` | 143.0 | 25.8 - 26.6 | 132x - 136x | 1.0 / 11.8 / 13.8 | 535.3 |
| CUDA dGPU (RTX 4050, `sm_89` FA) | `Q4_K_M` | 215.3 | 26.6 | 132x | 1.1 / 13.2 / 12.2 | 788.8 |
| CUDA dGPU (RTX 4050, `sm_89` FA) | `Q8_0` | 354.2 | 30.4 - 33.8 | 104x - 115x | 0.9 / 13.9 / 15.5 | 768.5 |
| Vulkan iGPU (Radeon 880M, `KHR_coopmat_m1`) | `Q4_K_M` | 81.4 | 48.4 - 48.6 | 72x | 1.2 / 30.5 / 16.7 | 486.0 |
| Vulkan iGPU (Radeon 880M, `KHR_coopmat_m1`) | `Q8_0` | 219.2 | 51.5 - 53.2 | 66x - 68x | 1.2 / 22.7 / 27.5 | 473.5 |
| CPU (Ryzen AI 9 365, 8 threads) | `Q4_K_M` | 12.3 | 89.9 | 39x | 1.0 / 65.3 / 23.6 | 629.7 |
| CPU (Ryzen AI 9 365, 8 threads) | `Q8_0` | 11.8 | 102.5 - 122.5 | 29x - 34x | 1.1 / 67.2 / 34.2 | 810.0 |
| CPU (Ryzen AI 9 365, 10 threads) | `Q8_0` | 12.0 | 109.1 | 32x | 1.1 / 74.0 / 34.0 | 814.1 |

## Key Early Observations

1. **Vulkan RTX 4050 outperforms CUDA RTX 4050** on short dictation audio (~25 ms vs ~30 ms), loads ~2.5x faster (143 ms vs 354 ms), and consumes ~235 MiB less host RSS without requiring NVIDIA CUDA libraries on non-NVIDIA systems.
2. **Vulkan Radeon 880M iGPU runs at ~50 ms (68x - 72x realtime)** with ~475 MiB RSS, making it a strong zero-sudo, battery-friendly default that keeps the discrete GPU asleep.
3. **CPU AVX-512 fallback runs at ~90 - 103 ms (34x - 39x realtime)** with ~12 ms memory-mapped load time.

Full 40-clip warm/cold WER + latency comparison across subsets (`librispeech_clean`, `long_gt35s`, `monsoon_en_in`, `uk_ireland_dialects`, `silence_edge`) will follow via the persistent `inkwisp-native-engine` worker in `bench/run_benchmark.py`.

## Reproduction

```bash
# 1. Verify pinned GGUF models in external cache
./native/fetch-models.sh --variant q8_0 --variant q4_k_m

# 2. List dynamically discovered hardware devices
CACHE_ROOT="${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp"
CLI="${CACHE_ROOT}/native-build/build-v0.6.0-vk-cu/bin/transcribe-cli"
"${CLI}" --list-devices

# 3. Reproduce smoke timings on ls_clean_00.wav (replace --device N with the listed index)
WAV="${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp-bench/corpus/wav/ls_clean_00.wav"
MODEL="${INKWISP_MODELS_DIR:-${CACHE_ROOT}/models}/cohere-transcribe-2.0-nano-gguf/cohere-transcribe-2.0-nano-Q8_0.gguf"
"${CLI}" -m "${MODEL}" --device 1 -l en --style clean --timestamps none -r 4 "${WAV}"
```
