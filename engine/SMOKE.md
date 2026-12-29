# Inkwisp ONNX Engine Single-Clip Smoke Proof

Machine-readable record: `engine/results/smoke.json`.

## Test Setup

- **Clip**: LibriSpeech `test-clean` utterance `6930-75918-0000` (`ls_clean_00.wav`, CC-BY-4.0, [OpenSLR 12](https://www.openslr.org/12), [openslr/librispeech_asr](https://huggingface.co/datasets/openslr/librispeech_asr)), 16 kHz mono `s16le` PCM, `3.505 s`, SHA-256 `1bacd8dcce51cd769b95bfd1db773d5f95db684a5b2f418448a7db6898a06abb`.
- **Reference**: `CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS`
- **Model**: [istupakov/cohere-transcribe-2.0-nano-onnx](https://huggingface.co/istupakov/cohere-transcribe-2.0-nano-onnx) (`6ce832f4e483165db459b89e41fddb5fa764778f`, Apache-2.0), exported from [CohereLabs/cohere-transcribe-2.0-nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) (`5c711e69110b7a9759876fe2e1ad4d831ab7bdc8`, Apache-2.0). All files SHA-256 verified against `engine/models/manifest.json`.
- **Runtime**: `inkwisp-engine==0.1.0`, Python `3.12.15`, [onnx-asr](https://github.com/istupakov/onnx-asr) `306c9db69592f8cb623d4a0a90eb4ff0165bff3e`, `onnxruntime-gpu==1.32.0`, `numpy==2.6.0`, system CUDA `13.5` + cuDNN `9.29`, NVIDIA Driver `620.85.02`.
- **Hardware**: AMD Ryzen AI 9 365 (10C/20T, AVX-512 VNNI/BF16) + NVIDIA GeForce RTX 4050 Laptop GPU (6141 MiB).
- **Offline / Privacy**: `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, `onnxruntime.disable_telemetry_events()`, persistent `serve --stdio` binary `s16le` framing (`language=en`, `mode=clean`, `threads=6`).

## Observed 5-Run Results

| Configuration | Confirmed Providers (`enc` / `dec`) | Load / Warmup (ms) | 5-Run Timings (ms) | Median / Min (ms) | Median RTF (Speedup) | Worker RSS (MiB) | Worker VRAM Ready / Warm / Unload / Exit (MiB) | Transcript |
|---|---|---|---|---|---|---|---|---|
| **RTX 4050 CUDA FP16** | `CUDA` / `CUDA` | `1384.5` / `651.3` | `[135.88, 44.49, 37.54, 37.70, 39.48]` | **`39.48`** / **`37.54`** | **`0.0113` (`88.8x RT`)** | `2344.9` | `1218` / `1260` / `102` / `0` | `Concord returned to its place amidst the tents.` |
| **Hybrid FP16 (GPU Enc + CPU Dec)** | `CUDA` / `CPU` | `895.3` / `336.1` | `[220.14, 175.20, 183.21, 189.77, 189.99]` | `189.77` / `175.20` | `0.0541` (`18.5x RT`) | `2645.8` | `1020` / `1044` / `94` / `0` | `Concord returned to its place amidst the tents.` |
| **CPU INT8 (6T)** | `CPU` / `CPU` | `677.7` / `64.0` | `[227.12, 238.60, 207.65, 220.38, 237.96]` | `227.12` / `207.65` | `0.0648` (`15.4x RT`) | `1222.6` | **`0` / `0` / `0` / `0`** | `Concord returned to its place amidst the tents.` |

All three runs kept audio mel preprocessing on CPU (`CPUExecutionProvider` NumPy). Post-polish verification on commit `f6063d2` (`inkwisp-engine bench <clip> --device cuda --quantization fp16 --runs 3`) confirmed `stderr_bytes = 0` with timings `[123.81, 45.55, 42.26] ms` (load `1176.6 ms`, warmup `419.22 ms`).

## Commands

```bash
inkwisp-engine serve --stdio --device cpu    --quantization int8 --threads 6 --language en --mode clean
inkwisp-engine serve --stdio --device cuda   --quantization fp16 --threads 6 --language en --mode clean
inkwisp-engine serve --stdio --device hybrid --quantization fp16 --threads 6 --language en --mode clean
```

## Key Findings & Caveats

1. **Full CUDA FP16 beats Hybrid Split by 4.8x (`39.5 ms` vs `189.8 ms`)**: `onnx-asr` uses ONNX Runtime IO binding to keep `encoder_embeddings`, `encoder_mask`, and autoregressive KV cache (`decoder_mems`) resident in VRAM across decode steps, avoiding per-token GPU-to-CPU transfer overhead. Offloading the FP16 decoder to CPU hurts latency substantially because CPU FP16 matmuls trail Ada Tensor Cores.
2. **First-utterance CUDA latency**: Run #1 (`123.8–135.9 ms`) is slower than warm runs #2–5 (`37.5–45.6 ms`) because silent warmup emits only one EOS token (zero-length KV cache), so non-zero KV-cache decode kernels initialize on the first multi-token speech pass.
3. **VRAM release lifecycle**: CPU mode allocates `0 MiB` VRAM even with `onnxruntime-gpu` installed. On CUDA, in-process `unload` releases >91% of VRAM (`1260 -> 102 MiB` CUDA primary context), and worker `shutdown`/exit releases `100%` (`0 MiB`).
4. **Scope caveat**: This is a single 3.505 s clean English smoke proof. Default backend selection waits for full 40-clip multi-accent, >35 s long-audio, and silence corpus WER + latency results under `bench/` comparing ONNX backends against the native Vulkan GGUF challenger.
