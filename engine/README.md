# Inkwisp Local ASR Engine (`inkwisp-engine`)

Offline local speech-to-text inference engine and persistent `stdin`/`stdout` child-process worker for Inkwisp.

## Model Provenance & Reproducibility

- **Upstream Base Model**: [CohereLabs/cohere-transcribe-2.0-nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) (456M parameters, Apache-2.0, pinned revision `5c711e69110b7a9759876fe2e1ad4d831ab7bdc8`; technical report: [arXiv:2612.19230](https://arxiv.org/html/2612.19230), docs: [Cohere Transcribe Docs](https://docs.cohere.com/docs/transcribe)).
- **Pinned ONNX Export**: [istupakov/cohere-transcribe-2.0-nano-onnx](https://huggingface.co/istupakov/cohere-transcribe-2.0-nano-onnx) (Apache-2.0, immutable revision `6ce832f4e483165db459b89e41fddb5fa764778f`).
- **Runtime Library**: [istupakov/onnx-asr](https://github.com/istupakov/onnx-asr) pinned to commit `306c9db69592f8cb623d4a0a90eb4ff0165bff3e` running on ONNX Runtime (`1.32.0`).
- **Integrity**: Every model file size and SHA-256 hash is pinned in `engine/models/manifest.json` and verified locally before ONNX sessions are created.

## Supported Languages & Modes

- **14 Languages**: `ar`, `de`, `el`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `vi`, `zh`, plus `auto` (automatic language detection).
  - For utterances shorter than ~3–4 seconds, passing an explicit language code (such as `en`) is recommended over `auto` to avoid short-clip language-detection degradation.
- **Formatting Modes**:
  - `clean` (default): strips hesitations, fillers, and false starts for clean dictation output (`<|clean|>`).
  - `verbatim`: preserves hesitations and disfluencies (`<|verbatim|>`).
- **Long Audio Handling**: Audio exceeding 35.0 seconds is split automatically into non-overlapping `<= 35.0 s` chunks at the lowest-energy 100 ms window within the trailing 5 seconds of each window.

## Privacy & Offline Boundaries

- Runtime inference (`serve` and `transcribe`) forces `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and calls `onnxruntime.disable_telemetry_events()`.
- No network sockets, HTTP endpoints, or external Unix domain sockets are opened.
- Transcript text and raw audio are never logged or written to disk; PCM buffers are zeroized after transcription.
- File-path input (`wav_path` / `audio_path`) is rejected by default in `serve --stdio` unless `--allow-file-input` is explicitly passed for offline benchmarking.

## Paths & Environment Variables

- Isolated virtual environment: `${INKWISP_ENGINE_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/venv}`
- Verified model cache: `${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}`
- CPU thread override: `INKWISP_ENGINE_THREADS`

## Quick Usage

```bash
# Download and verify pinned weights (one-time)
inkwisp-engine download --quantization int8
inkwisp-engine verify --quantization int8

# Offline CLI transcription
inkwisp-engine transcribe /path/to/clip.wav --language en --mode clean --json

# Persistent child-process worker (see engine/PROTOCOL.md)
inkwisp-engine serve --stdio --device cpu --quantization int8 --language en --mode clean
```
