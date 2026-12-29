<p align="center">
  <img src="assets/icons/hicolor/scalable/apps/inkwisp.svg" alt="Inkwisp icon" width="96" height="96">
</p>

<h1 align="center">Inkwisp</h1>

<p align="center">
  Offline, zero-history speech-to-text native bottom dock for Linux (GNOME Shell on Wayland).
</p>

<p align="center">
  <img src="dock/previews/inkwisp-dock.png" alt="Inkwisp 6-state OLED halftone bottom dock preview" width="820">
</p>

## Controls and Delivery Safety

- **Physical ASUS Copilot key (primary control)**:
  - **Press and hold** starts listening immediately on key-down; **release** finishes and delivers.
  - **Double-tap** latches continuous hands-free dictation; **double-tap** again finishes and delivers.
  - **Single short tap** and **held key repeat** are suppressed so accidental presses never trigger noise, empty transcripts, or restarts.
  - **`Escape`** cancels active listening immediately with zero clipboard write.
  - **`Super+Alt+V`** remains available as an optional keyboard shortcut in Preferences.
- **Always-copy with focus-confirmed safe paste**:
  - Every valid final dictation is copied to the clipboard.
  - Automatic paste runs only when live GNOME Shell compositor checks confirm the original focused window and editable control are unchanged (`Ctrl+V` for GUI fields, `Ctrl+Shift+V` for terminals such as Ptyxis, GNOME Console, Kitty, Alacritty, and Ghostty, never Enter).
  - Missing, drifted, non-editable, or ambiguous targets (such as Chromium/Electron without Wayland IME) fall back to copy-only with zero synthetic keystrokes.
  - Screen lock and password/authentication prompts hard-cancel with zero clipboard write and zero paste.

## Offline Privacy Guarantees

- **Zero history and zero audio files**: no transcript database, no saved recordings, and redacted, zeroized RAM buffers for transcripts and PCM audio (`src/privacy.rs`).
- **Strictly offline inference**: after explicit user-initiated SHA-256 verified model download, runtime inference enforces `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and disables ONNX Runtime telemetry.
- **Microphone closed at rest**: PipeWire capture opens only while actively listening.
- **Private local IPC and non-root install**: `0600` Unix domain socket (`$XDG_RUNTIME_DIR/inkwisp/control.sock`), zero TCP ports, zero `sudo`.

## Measured CPU vs GPU Speed (Smoke Proof)

Verified offline on a 3.505 s LibriSpeech `test-clean` clip (`ls_clean_00.wav`, 16 kHz mono, 0.0% WER across all runs) on AMD Ryzen AI 9 365 + NVIDIA GeForce RTX 4050 Laptop GPU (`CohereLabs/cohere-transcribe-2.0-nano`):

| Runtime / Backend | Device & Quantization | Warm Inference | Speed | Memory | Details |
| --- | --- | --- | --- | --- | --- |
| `inkwisp-engine` (ONNX) | CPU INT8 (6T) | 227.1 ms median | 15.4x RT | 1223 MiB RSS, 0 MiB VRAM | [engine/SMOKE.md](engine/SMOKE.md) |
| `inkwisp-engine` (ONNX) | RTX 4050 CUDA FP16 | 39.5 ms median | 88.8x RT | 2345 MiB RSS, 1260 MiB VRAM (0 MiB on exit) | [engine/SMOKE.md](engine/SMOKE.md) |
| `transcribe.cpp` v0.6.0 (GGUF) | Vulkan RTX 4050 (`Q4_K_M` / `Q8_0`) | 24.2 - 26.6 ms | 132x - 145x RT | ~530 MiB RSS | [native/SMOKE.md](native/SMOKE.md) |
| `transcribe.cpp` v0.6.0 (GGUF) | Vulkan Radeon 880M iGPU (`Q4_K_M` / `Q8_0`) | 48.4 - 53.2 ms | 66x - 72x RT | ~475 MiB RSS | [native/SMOKE.md](native/SMOKE.md) |
| `transcribe.cpp` v0.6.0 (GGUF) | CPU AVX-512 (`Q4_K_M` / `Q8_0`) | 89.9 - 109.1 ms | 29x - 39x RT | 630 - 814 MiB RSS | [native/SMOKE.md](native/SMOKE.md) |

See [docs/benchmarks.md](docs/benchmarks.md) for the full 40-clip multi-accent benchmark corpus, methodology, and power/telemetry caveats, and [hardware/README.md](hardware/README.md) for hardware acceleration probing.

## Quick Install (Per-User, No `sudo`)

Works from both `bash` and `fish`:

```sh
./install.sh
```

Common options:

```sh
./install.sh --variant fp16 --cuda   # Optional CUDA FP16 runtime and weights
./install.sh --skip-model-download   # Offline/CI staging without downloads
./uninstall.sh                       # Clean per-user uninstall (preserves config and cached weights)
```

On GNOME Shell on Wayland, log out and back in once after a first install so GNOME Shell loads `inkwisp-dock@inkwisp.app`. CLI commands work immediately:

```sh
inkwisp status
inkwisp doctor
inkwisp toggle
inkwisp transcribe-file clip.wav --json
```

See [docs/installation.md](docs/installation.md) for all flags, update behavior, and full removal.

## Documentation and Proof

- **Architecture and contracts**: [docs/architecture.md](docs/architecture.md) and [engine/PROTOCOL.md](engine/PROTOCOL.md)
- **Installation and uninstall**: [docs/installation.md](docs/installation.md)
- **Benchmarks and CPU vs GPU proof**: [docs/benchmarks.md](docs/benchmarks.md), [engine/SMOKE.md](engine/SMOKE.md), [native/SMOKE.md](native/SMOKE.md), and [hardware/README.md](hardware/README.md)
- **Isolated desktop QA verification**: [docs/verification.md](docs/verification.md) and [qa/README.md](qa/README.md)
- **Product scope and research**: [docs/product.md](docs/product.md) and [docs/research.md](docs/research.md)
- **Visual assets**: [assets/previews/icon-sheet.png](assets/previews/icon-sheet.png) and [dock/previews/inkwisp-dock.png](dock/previews/inkwisp-dock.png)

## Third-Party Upstream Components

Inkwisp uses third-party open models, runtimes, and public evaluation datasets under their own upstream licenses:

- `CohereLabs/cohere-transcribe-2.0-nano` and pinned ONNX/GGUF exports: Apache-2.0
- `onnx-asr`, ONNX Runtime, and `transcribe.cpp` v0.6.0: MIT
- Public evaluation speech corpora (OpenSLR LibriSpeech, Voice Arena Monsoon `en-IN`, Google UK & Ireland English Dialects): CC BY 4.0 and CC BY-SA 4.0
