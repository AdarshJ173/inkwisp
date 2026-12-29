# Inkwisp Native ASR Backend (`inkwisp-native-engine`)

Optional, self-contained C++17 drop-in ASR worker built on pinned [`transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) `v0.6.0` and Cohere Transcribe 2.0 Nano GGUF weights. Implements Inkwisp's frozen child-process worker protocol (`engine/PROTOCOL.md`, `protocol_version: 1`) verbatim with zero Python runtime dependency.

## Verified Provenance & Licenses

| Component | Upstream Source | Pinned Revision | License | Verification |
|---|---|---|---|---|
| Inference engine | [`handy-computer/transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) | `v0.6.0` (`fcdf11ce393741db1bf7a84c9d3b6d74c6684866`) | MIT (`ggml`, `miniz`, `silero_vad`: MIT) | Tarball SHA-256 `2549f11a50447b95db742844b0c1f7c9eb4a9fa9408aa23ff800e34aa7a1a8a2` |
| Vulkan header fallback | [`KhronosGroup/SPIRV-Headers`](https://github.com/KhronosGroup/SPIRV-Headers) | `vulkan-sdk-1.4.370.0` (`fb1379425b16e58dcbdda7be0f8604a7f5cdce78`) | MIT / Khronos | Tarball SHA-256 `392a1bdee677e72186fa1bebca50231bc66a3c266ea3288a8aec5f2ff61e0074` |
| Base model weights | [`CohereLabs/cohere-transcribe-2.0-nano`](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) | `f99c59783033a47d6258fc658ed64b6e5be9c2de` | Apache-2.0 | Source weights |
| GGUF conversion | [`handy-computer/cohere-transcribe-2.0-nano-gguf`](https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf) | `e964315c3683c5c767418452ccce0819f455ac11` | Apache-2.0 | Per-file size + SHA-256 verified before load |

No upstream code or model weights are vendored in this repository. External build artifacts live under `${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/native-build` and verified GGUF weights live under `${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}/cohere-transcribe-2.0-nano-gguf`.

## Supported Quantizations

| Variant | Aliases | Filename | Size | SHA-256 |
|---|---|---|---:|---|
| `q8_0` (default) | `q8`, `int8`, `auto` | `cohere-transcribe-2.0-nano-Q8_0.gguf` | 527,797,280 B | `2afb16bce03e75f2c25aefc3dbc0eaba8734a98a6ddb3bba50147d6b6fcbcd89` |
| `q4_k_m` | `q4`, `int4` | `cohere-transcribe-2.0-nano-Q4_K_M.gguf` | 334,728,224 B | `96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81` |
| `f16` | `fp16` | `cohere-transcribe-2.0-nano-F16.gguf` | 941,902,880 B | `05349ae07c7278173f33ee443a6f8e094e13ed2172c63ff4ec7e652696011aa` |
| `bf16` | — | `cohere-transcribe-2.0-nano-BF16.gguf` | 941,902,880 B | `990033e5cfc4c819748a7e639e7febd901fa07e29708828a89d638411eb814c8` |

## Build & Install (Zero Sudo)

```bash
# 1. Build single statically-linked binary into $XDG_DATA_HOME/inkwisp/bin/inkwisp-native-engine
#    Vulkan is auto-enabled when Vulkan headers + glslc/glslangValidator exist;
#    CUDA is strictly optional (--cuda=off avoids all NVIDIA/CUDA linkage on AMD/Intel hosts).
./native/build.sh --vulkan=auto --cuda=auto

# Explicit Vulkan-only build (no CUDA required):
./native/build.sh --vulkan=on --cuda=off --install-bin "${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/bin/inkwisp-native-engine"

# 2. Download and SHA-256 verify pinned GGUF weights outside the repo:
./native/fetch-models.sh --variant q8_0 --variant q4_k_m
```

## Hardware-Query Device Selection

Device selection queries runtime hardware metadata dynamically (never fragile numeric device indices):

| `--device` Spec | Behavior | Fail-Fast Policy |
|---|---|---|
| `vulkan:dgpu` / `dgpu` | Discrete Vulkan GPU (e.g., RTX 4050) | Fails fast (`BACKEND_ERROR`) if absent — never silently falls back to CPU |
| `vulkan:igpu` / `igpu` | Integrated Vulkan GPU (e.g., Radeon 880M) | Fails fast (`BACKEND_ERROR`) if absent |
| `vulkan` | Any Vulkan GPU (prefers dGPU, then iGPU) | Fails fast (`BACKEND_ERROR`) if no Vulkan device |
| `vulkan:amd` / `vulkan:nvidia` / `vulkan:intel` | Vulkan device matching vendor name | Fails fast (`BACKEND_ERROR`) if absent |
| `vulkan:pci=<bus>` / `vulkan:uuid=<uuid>` / `vulkan:name=<substr>` | Exact hardware match | Fails fast (`BACKEND_ERROR`) if absent |
| `cuda` / `cuda:pci=<bus>` / `cuda:uuid=<uuid>` | NVIDIA CUDA device | Fails fast (`BACKEND_ERROR`) if absent |
| `cpu` | Native CPU (AVX-512 / AVX2) | Always available |
| `auto` | Portable fallback: `vulkan:dgpu` -> `cuda` -> `vulkan:igpu` -> `cpu` | Falls back across available devices without requiring NVIDIA |

## Usage & Verification

```bash
BIN="${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/bin/inkwisp-native-engine"

# Inspect compiled backends, dynamically discovered devices, and installed models offline:
"$BIN" info --json
"$BIN" list-devices --json

# One-shot WAV transcription:
"$BIN" transcribe path/to/clip.wav --device vulkan:dgpu --quantization q8_0 --language en --mode clean --json

# Persistent worker mode (protocol v1, strictly offline):
"$BIN" serve --stdio --device vulkan:dgpu --quantization q8_0 --language en --mode clean

# Run automated protocol v1, silence-edge, and device-selection verification:
python3 native/tests/test_protocol.py
```

## Security & Privacy Guarantees

- **Strictly offline runtime**: forces `HF_HUB_OFFLINE=1` at startup and never opens network connections during serving or transcription.
- **Integrity checks**: verifies exact file size and SHA-256 digest of the pinned GGUF file before loading (`MODEL_NOT_INSTALLED` / `CHECKSUM_MISMATCH`).
- **Stdout isolation**: duplicates protocol fd 1 and redirects fd 1 -> stderr so backend/driver chatter cannot corrupt NDJSON framing.
- **Silence & short-clip safety**: `< 0.10 s` and digital silence return empty transcripts (`""`, `chunks: 0`) without invoking the decoder; verified `0/3` hallucinations across all silence edge clips in both `clean` and `verbatim` modes.
- **Memory hygiene**: zeroizes raw PCM and float32 audio buffers immediately after inference; never logs transcripts or audio bytes.
- **Cooperative cancellation**: dedicated stdin reader dispatches `cancel` immediately via `transcribe_set_abort_callback`.

See [`SMOKE.md`](./SMOKE.md) for single-clip latency, speed, RSS, and exact reproduction commands across Vulkan dGPU, CUDA dGPU, Vulkan iGPU, and CPU.
