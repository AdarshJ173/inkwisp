# Inkwisp ASR Engine Child-Process Protocol (`protocol_version: 1`)

This document defines the frozen `stdin`/`stdout` IPC contract between the Inkwisp Rust runtime daemon and any drop-in local ASR engine worker (such as the default Python ONNX worker `inkwisp-engine` or an optional native worker).

## Transport & Framing

- **Transport**: Child process `stdin` (runtime -> engine) and `stdout` (engine -> runtime). No TCP ports, HTTP servers, or external Unix domain sockets are opened.
- **STDOUT (Engine -> Runtime)**: Strictly newline-delimited UTF-8 JSON (`\n` terminated, flushed immediately after each message). All engine, runtime, and C++ library diagnostics MUST go to `stderr` only.
- **STDIN (Runtime -> Engine)**: Each request is a single UTF-8 JSON object on one line terminated by `\n`.
  - When a `transcribe_pcm` (or `transcribe`) request specifies `"pcm_bytes": N` (`0 < N <= 64_000_000`), the runtime writes **exact `N` raw PCM bytes** immediately following the `\n` terminator, with **no trailing newline** after the binary payload. The next request's JSON header begins immediately after byte `N`.
- **Privacy Invariants**:
  - Runtime inference is strictly offline (`HF_HUB_OFFLINE=1` enforced; zero network calls or downloads during `serve` or `transcribe`).
  - Transcript text and raw audio MUST NEVER be written to `stderr`, log files, or temporary files.
  - Raw audio buffers are held in memory only and zeroized after transcription completes.
  - File-path input (`wav_path` / `audio_path`) is **disabled by default** and permitted only when explicitly started with `--allow-file-input` for offline benchmarking or CLI testing.

## Discovery & Spawn Command

The Rust daemon discovers the worker executable in priority order:

1. `INKWISP_ENGINE_BIN` environment variable (`INKWISP_ENGINE_CMD` accepted as alias)
2. `config.toml` (`engine.command`)
3. `${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/venv/bin/inkwisp-engine`
4. `${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/engine-venv/bin/inkwisp-engine`
5. `inkwisp-engine` on `PATH`

Canonical spawn invocation:

```text
inkwisp-engine serve --stdio \
  --device <cpu|cuda|hybrid|auto> \
  --quantization <int8|fp16|fp32> \
  --language <en|auto|...> \
  --mode <clean|verbatim>
```

Device modes:
- `cpu`: CPU encoder + CPU decoder + CPU preprocessor (`CPUExecutionProvider`, 0 MiB dGPU VRAM).
- `cuda`: GPU encoder + GPU decoder with IO-bound KV cache (`CUDAExecutionProvider`) + CPU preprocessor. Fails explicitly with `BACKEND_ERROR` instead of silently falling back to CPU.
- `hybrid` (alias `cuda-cpu`): GPU encoder (`CUDAExecutionProvider`) + CPU decoder (`CPUExecutionProvider`) + CPU preprocessor to compare token-loop transfer overhead against full GPU.
- `auto`: Selects `cuda` when `CUDAExecutionProvider` is available, otherwise `cpu`.

Optional flags:
- `--threads <N>`: CPU intra-op thread count override (`INKWISP_ENGINE_THREADS`).
- `--models-dir <PATH>`: Model cache root override (`INKWISP_MODELS_DIR`, defaults to `${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models`).
- `--model <NAME>`: Model key from `engine/models/manifest.json` (default: `cohere-transcribe-2.0-nano`).
- `--allow-file-input`: Enables `wav_path` / `audio_path` requests for offline benchmark harnesses only.

## Startup Handshake

After verifying model SHA-256 checksums, loading the ONNX Runtime sessions, disabling telemetry, and running a short warm-up inference pass, the worker emits one unsolicited JSON line on `stdout`:

### Ready (`ok: true`)

```json
{
  "event": "ready",
  "ok": true,
  "protocol_version": 1,
  "model_id": "istupakov/cohere-transcribe-2.0-nano-onnx",
  "base_model_id": "CohereLabs/cohere-transcribe-2.0-nano",
  "model_revision": "6ce832f4e483165db459b89e41fddb5fa764778f",
  "device": "cpu",
  "provider": "CPUExecutionProvider",
  "encoder_provider": "CPUExecutionProvider",
  "decoder_provider": "CPUExecutionProvider",
  "quantization": "int8",
  "threads": 6,
  "load_ms": 1150.4,
  "warmup_ms": 92.1,
  "rss_mb": 640.2,
  "capabilities": {
    "sample_rate": 16000,
    "channels": 1,
    "pcm_formats": ["s16le", "f32le"],
    "preferred_max_segment_s": 25.0,
    "hard_max_segment_s": 35.0,
    "min_audio_s": 0.1,
    "recommended_overlap_s": 0.0,
    "supports_streaming": false,
    "supports_timestamps": true,
    "modes": ["clean", "verbatim"],
    "languages": ["ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"],
    "auto_language": true
  }
}
```

### Startup Failure (`ok: false`)

```json
{
  "event": "ready",
  "ok": false,
  "protocol_version": 1,
  "error_code": "MODEL_NOT_INSTALLED",
  "error": "Model variant int8 is not installed in the verified model cache."
}
```

After emitting a failed startup event, the worker exits with a non-zero exit code.

## Operations

Every request includes a caller-chosen `"id"` (integer or string) echoed verbatim in the response.

### 1. `health`

Request:
```json
{"id": 1, "op": "health"}
```

Response:
```json
{
  "id": 1,
  "ok": true,
  "ready": true,
  "model_id": "istupakov/cohere-transcribe-2.0-nano-onnx",
  "model_revision": "6ce832f4e483165db459b89e41fddb5fa764778f",
  "device": "cpu",
  "provider": "CPUExecutionProvider",
  "encoder_provider": "CPUExecutionProvider",
  "decoder_provider": "CPUExecutionProvider",
  "quantization": "int8",
  "rss_mb": 640.2,
  "requests_served": 12
}
```

### 2. `capabilities`

Request:
```json
{"id": 2, "op": "capabilities"}
```

Response:
```json
{
  "id": 2,
  "ok": true,
  "capabilities": {
    "sample_rate": 16000,
    "channels": 1,
    "pcm_formats": ["s16le", "f32le"],
    "preferred_max_segment_s": 25.0,
    "hard_max_segment_s": 35.0,
    "min_audio_s": 0.1,
    "recommended_overlap_s": 0.0,
    "supports_streaming": false,
    "supports_timestamps": true,
    "modes": ["clean", "verbatim"],
    "languages": ["ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"],
    "auto_language": true
  }
}
```

### 3. `transcribe_pcm` (alias: `transcribe`)

Request header (followed immediately by `<pcm_bytes>` raw bytes if `pcm_bytes` is set):

```json
{
  "id": 3,
  "op": "transcribe_pcm",
  "sample_rate": 16000,
  "channels": 1,
  "format": "s16le",
  "pcm_bytes": 64000,
  "language": "en",
  "mode": "clean",
  "timestamps": false
}
```

Supported input payload alternatives:
- `"pcm_bytes": N` + `N` immediate raw bytes in `"format"` (alias `"pcm_format"`): `"s16le"` (default, 2 bytes/sample) or `"f32le"` (4 bytes/sample). Bounded to `<= 64_000_000` bytes.
- `"pcm_b64": "<base64>"`: Base64-encoded PCM in `"format"` (`"s16le"` or `"f32le"`), subject to the same decoded byte bound.
- `"wav_path"` / `"audio_path"`: Offline WAV file path, accepted **only** when the worker was launched with `--allow-file-input`.

Language & Mode options:
- `"language"`: One of the 14 ISO codes (`ar`, `de`, `el`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `vi`, `zh`), or `"auto"` / `null` for automatic language detection. Note: Cohere Transcribe 2.0 Nano recommends passing an explicit language on utterances shorter than 4 seconds to avoid short-clip language-detection errors.
- `"mode"`: `"clean"` (default, strips hesitations/fillers/repetitions for dictation) or `"verbatim"` (preserves fillers/repetitions). A boolean `"verbatim": true|false` field is also accepted as an alias.
- `"timestamps"`: Optional boolean (default `false`). When `true`, `"segments"` includes word/token timestamps when available.

Edge-case audio handling:
- Clips shorter than `0.10 s` (1,600 samples at 16 kHz) or pure silence return `ok: true` with `"text": ""` safely without error.
- Clips longer than `35.0 s` are automatically split at lowest-energy 100 ms windows within the trailing 5 s of each window into non-overlapping `<= 35.0 s` chunks so accuracy never degrades on long-form speech.

Success response:
```json
{
  "id": 3,
  "ok": true,
  "text": "Hello world.",
  "language": "en",
  "mode": "clean",
  "audio_s": 2.0,
  "infer_ms": 95.4,
  "rtf": 0.0477,
  "chunks": 1,
  "device": "cpu",
  "provider": "CPUExecutionProvider",
  "quantization": "int8",
  "rss_mb": 642.0,
  "segments": [],
  "error": null
}
```

Cancelled response:
```json
{
  "id": 3,
  "ok": false,
  "cancelled": true,
  "error_code": "CANCELLED",
  "error": "cancelled"
}
```

Error response:
```json
{
  "id": 3,
  "ok": false,
  "cancelled": false,
  "error_code": "UNSUPPORTED_LANGUAGE",
  "error": "Unsupported language 'xx'. Supported: ar, de, el, en, es, fr, it, ja, ko, nl, pl, pt, vi, zh, auto."
}
```

### 4. `cancel`

Request:
```json
{"id": 4, "op": "cancel", "target_id": 3}
```

Response:
```json
{"id": 4, "ok": true, "cancelled_id": 3}
```

Cancellation is cooperative: a dedicated `stdin` reader thread parses frames continuously and marks `target_id` cancelled immediately (skipping queued jobs or halting between multi-chunk inferences). If a single native ONNX Runtime call exceeds the daemon's cancel grace window, the daemon may terminate and respawn the worker and discard stale request IDs.

### 5. `set_config`

Updates default runtime options and reloads the model only if `device`, `quantization`, `threads`, or `model` changed.

Request:
```json
{"id": 5, "op": "set_config", "device": "cpu", "quantization": "int8", "language": "en", "mode": "clean"}
```

Response:
```json
{"id": 5, "ok": true, "reloaded": false, "device": "cpu", "quantization": "int8", "language": "en", "mode": "clean"}
```

### 6. `unload`

Releases loaded ONNX sessions and frees RAM/VRAM without exiting the worker process.

Request:
```json
{"id": 6, "op": "unload"}
```

Response:
```json
{"id": 6, "ok": true}
```

### 7. `shutdown`

Cleanly unloads sessions, emits acknowledgement, and exits with status `0`. Closing `stdin` (EOF) also triggers clean shutdown and exit `0`.

Request:
```json
{"id": 7, "op": "shutdown"}
```

Response:
```json
{"id": 7, "ok": true}
```

## Error Codes

| `error_code` | Meaning |
|---|---|
| `MODEL_NOT_INSTALLED` | Required verified model files are missing from `INKWISP_MODELS_DIR` |
| `CHECKSUM_MISMATCH` | Local model file failed SHA-256 verification against `manifest.json` |
| `BACKEND_ERROR` | Execution provider / hardware backend initialization or runtime failure (runtime may fall back to CPU) |
| `INVALID_REQUEST` | Malformed JSON, unknown op, invalid sample rate/channels/format, or unaligned byte count |
| `PAYLOAD_TOO_LARGE` | Audio payload exceeded the 64 MiB safety cap |
| `FILE_INPUT_DISABLED` | `wav_path` / `audio_path` received without `--allow-file-input` |
| `UNSUPPORTED_LANGUAGE` | Requested language code not supported by the loaded model |
| `UNSUPPORTED_MODE` | Requested transcript mode not in `["clean", "verbatim"]` |
| `CANCELLED` | Request was cooperatively cancelled via `cancel` |
| `INFERENCE_ERROR` | Unexpected failure during audio preprocessing or decoding |
