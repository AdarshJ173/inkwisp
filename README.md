<p align="center">
  <img src="assets/icons/hicolor/scalable/apps/inkwisp.svg" alt="Inkwisp icon" width="96" height="96">
</p>

<h1 align="center">Inkwisp</h1>

<p align="center">
  Offline, zero-history speech-to-text native bottom dock for Linux (GNOME Shell on Wayland).
</p>

<p align="center">
  <img src="qa/results/isolated_2x_slim_tab_proof_strip.png" alt="Inkwisp v2 slim 120x16 pure-black 5-bar bottom tab isolated 2x GNOME 51.2 proof strip" width="820">
  <br>
  <sub>v2 slim pure-black bottom tab with five white bars, captured in isolated headless GNOME Shell 51.2 at 2880x1800 @ 2.0x with simulated Copilot hold input (<a href="https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/hidpi_2x_slim_tab.json">13/13 PASS JSON</a>).</sub>
</p>

## Controls and Delivery Safety

- **Physical ASUS Copilot key (primary control)**:
  - **Press and hold** starts listening immediately on key-down; **release** finishes and delivers (paste runs only after release).
  - **Double-tap** latches continuous hands-free dictation; **double-tap** again finishes and delivers.
  - **Single short tap** and **held key repeat** are suppressed so accidental presses never trigger noise, empty transcripts, or restarts.
  - **`Escape`** cancels active listening immediately with zero clipboard write.
  - **`Super+Alt+V`** remains available as an optional keyboard shortcut in Preferences.
- **v2 slim bottom tab and zero-footprint idle**:
  - Active dictation uses a slim bottom tab with five white bars.
  - Hidden by default while idle (`idle-visibility=hidden`): zero visible height and no clickable hit area until dictation starts (`subtle` resting notch remains optional in Preferences).
- **Always-copy with focus-confirmed safe paste**:
  - Every valid final dictation is copied to the clipboard on release/finish.
  - Automatic paste runs only when live GNOME Shell compositor checks confirm the original focused window and editable control are unchanged (`Ctrl+V` for GUI fields, `Ctrl+Shift+V` for terminals such as Ptyxis, GNOME Console, Kitty, Alacritty, and Ghostty, never Enter).
  - Missing, drifted, non-editable, or ambiguous targets fall back to copy-only with zero synthetic keystrokes.
  - Screen lock and password/authentication prompts hard-cancel with zero clipboard write and zero paste.

## Quick Install (Per-User, No `sudo`)

Works from both `fish` and `bash`. Recommended native Vulkan setup on this laptop (`Q4_K_M`, discrete GPU, English `clean` mode, no Python venv required):

```sh
./install.sh --backend native --device vulkan:dgpu --variant q4_k_m
```

Clean per-user uninstall (preserves `~/.config/inkwisp/config.toml` and cached weights; see [docs/installation.md](docs/installation.md) for `--remove-models` and `--purge`):

```sh
./uninstall.sh
```

Other install targets: `./install.sh --backend native --device vulkan:igpu --variant q4_k_m` (integrated GPU), `./install.sh --backend native --device auto --variant q4_k_m` (automatic fallback `vulkan:dgpu -> cuda [when built] -> vulkan:igpu -> cpu`), or `./install.sh` (ONNX CPU `int8` default). Explicit `--device vulkan:dgpu` fails fast rather than falling back silently.

**GNOME Shell Wayland reload and v2 check**: GNOME Shell scans user extensions only at session start and keeps already-loaded extension JavaScript in memory on Wayland. After installing or upgrading `inkwisp-dock@inkwisp.app`, check which version GNOME Shell actually has loaded:

```sh
gnome-extensions info inkwisp-dock@inkwisp.app | rg 'Version:|State:'
```

Expected output for the v2 slim bottom tab is `Version: 2` and `State: ACTIVE`. If it still reads `Version: 1` after an upgrade, save your work and log out and back in once. Do not confuse `dock_connected: true` in `inkwisp status` with the fresh v2 UI, because an older in-memory v1 extension still connects over IPC until re-login. CLI commands work immediately:

```sh
inkwisp status
inkwisp status --json | jq '.last_session'
inkwisp doctor
inkwisp toggle
inkwisp transcribe-file clip.wav --json
```

`last_session` reports only allowlisted in-memory session metadata (`session_id`, `outcome`, `recording_ms`) with zero transcript text logged or stored.

## Measured Performance and Verification

Measured offline on AMD Ryzen AI 9 365 + NVIDIA GeForce RTX 4050 Laptop GPU running pinned `CohereLabs/cohere-transcribe-2.0-nano` across the 40-clip public corpus (`366.16 s`, `926` Open-ASR normalized reference words), isolated headless GNOME Shell 51.2 `2880x1800 @ 2.0x` v2 slim 5-bar tab regression (`13/13` checks PASS on `9f7fd41` / Version `2`: [hidpi_2x_slim_tab.json](https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/hidpi_2x_slim_tab.json), [proof strip](https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/isolated_2x_slim_tab_proof_strip.png)), and prior v1 full-stack E2E QA (`17/17` checks PASS):

- **Short WAV-to-text vs full simulated UI release-to-paste**:
  - **24.27 ms** median (`31.80 ms` p95) for short (`<4 s`) WAV-to-text via warm Rust daemon + CLI (`inkwisp transcribe-file`, covering CLI launch, Unix socket IPC, silence gating, and GPU inference; excludes mic capture and GUI paste). Across all 40 clips: **33.76 ms** warm p50 (`298.79 ms` p95, **138.4x** real-time), **1.94%** `open_asr` micro-WER in `clean` mode (`1.73%` in `verbatim`, `0.00%` WER loss vs `Q8_0` and `FP16`), `7.1 MiB` daemon RSS, `639 MiB` peak engine RSS, `447 MiB` peak GPU VRAM.
  - **249.54 ms** median simulated release-to-paste (`144.69 - 249.78 ms` across warm runs 2-5; `258.78 ms` median clipboard upper bound via `5 ms` GTK4 buffer polling) in isolated headless GNOME Shell 51 full-stack E2E QA (includes PipeWire capture stop, daemon IPC, native Vulkan inference, clipboard write, and real GNOME Shell `Ctrl+V` paste).
- **Cold startup matters**: warm-cache daemon cold start is **531.5 ms** (`450.1 ms` native worker ready). First-ever or fresh-cache NVIDIA Vulkan shader compilation adds multi-second startup and first-shape stalls (`1,954.7 ms` cold worker ready / `37.4x` RT in benchmark cold-cache run; `3,918.2 ms` cold start, `3,435.3 ms` run-1 release-to-paste, and `6,182.3 ms` on an uncached `13.16 s` hands-free clip in isolated fresh-cache QA) until cached by the Vulkan driver.
- **Silence safety**: **0/3** hallucinated silence/low-noise clips (`0` words) across all gated daemon and worker runs (`1.18 ms` median gate in daemon E2E; verified in both benchmark and isolated app E2E QA).

### 40-Clip Synchronous CPU vs GPU Comparison (`bench/results/summary.csv`)

Every row below uses synchronous request-response timing (`wall_ms >= infer_ms` verified across all `520/520` clip rows; raw async CLI batch timings are excluded):

| Regime / Backend | Device & Quantization (Mode) | Cold Ready | Warm p50 / p95 | Wall Speed | Open-ASR WER | Silence Halluc. | Peak RSS / VRAM |
| --- | --- | ---: | ---: | ---: | ---: | :---: | ---: |
| **Daemon CLI** Native (recommended) | RTX 4050 `vulkan:dgpu` `Q4_K_M` (`clean`) | 531.5 ms | **33.76 / 298.79 ms** | **138.4x RT** | 1.94% | 0/3 | 639 / 447 MiB |
| Worker Native (`serve --stdio`) | RTX 4050 `vulkan:dgpu` `Q4_K_M` (`clean`) | 450.1 ms | 30.41 / 136.26 ms | 194.3x RT | 1.94% | 0/3 | 608 / 447 MiB |
| Worker Native (`serve --stdio`) | RTX 4050 `vulkan:dgpu` `Q4_K_M` (`cold cache`) | 1,954.7 ms | 36.04 / 907.65 ms | 37.4x RT | 1.94% | 0/3 | 807 / 447 MiB |
| Worker Native (`serve --stdio`) | Radeon 880M `vulkan:igpu` `Q4_K_M` (`clean`) | 545.5 ms | 70.39 / 282.06 ms | 91.1x RT | 1.94% | 0/3 | 590 / 82* MiB |
| Worker Native (`serve --stdio`) | Ryzen AI 9 365 CPU `Q8_0` (`clean`) | 428.3 ms | 141.58 / 866.56 ms | 34.8x RT | 1.94% | 0/3 | 1,260 / 82* MiB |
| Worker ONNX (`inkwisp-engine`) | RTX 4050 `cuda` `FP16` (`clean`) | 2,089.9 ms | 136.03 / 338.39 ms | 57.7x RT | 1.94% | 0/3 | 2,455 / 2,372 MiB |
| Worker ONNX (`inkwisp-engine`) | CPU 6T `INT8` (`clean`) | 1,085.3 ms | 260.56 / 1,045.20 ms | 24.9x RT | 1.94% | 0/3 | 1,407 / 0 MiB |

`*` Dual Vulkan+CUDA builds initialize an `82 MiB` CUDA probe context even on iGPU/CPU; building with `TRANSCRIBE_CUDA=OFF` removes it. AMD XDNA2 NPU (`/dev/accel/accel0`) is `kernel_only_blocked` non-root on this host; see [docs/acceleration.md](docs/acceleration.md). Automated QA uses isolated headless GNOME Shell 51 with simulated evdev and loopback audio; physical ASUS Copilot key hardware debounce and live microphone acoustics remain manual post-install checks ([docs/verification.md](docs/verification.md)).

## Offline Privacy Guarantees

- **Zero history and zero audio files**: no transcript database, no saved recordings, and redacted, zeroized RAM buffers for transcripts and PCM audio (`src/privacy.rs`).
- **Strictly offline inference**: after explicit user-initiated SHA-256 verified model download, runtime inference enforces `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and disables ONNX Runtime telemetry.
- **Microphone closed at rest**: PipeWire capture opens only while actively listening and closes immediately on release or cancel (`0` active streams verified in isolated E2E QA).
- **Private local IPC and non-root install**: `0600` Unix domain socket (`$XDG_RUNTIME_DIR/inkwisp/control.sock`), zero TCP ports, zero `sudo`.

## Documentation, Visuals, and Proof

- **Validation roll-up**: [docs/validation.md](docs/validation.md)
- **Benchmarks and raw CSV**: [docs/benchmarks.md](docs/benchmarks.md), [bench/results/summary.csv](bench/results/summary.csv), [native/SMOKE.md](native/SMOKE.md), and [engine/SMOKE.md](engine/SMOKE.md)
- **Isolated desktop QA verification**: [docs/verification.md](docs/verification.md), v2 slim-tab 2x proof ([qa/results/hidpi_2x_slim_tab.json](https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/hidpi_2x_slim_tab.json), [qa/results/isolated_2x_slim_tab_proof_strip.png](https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/isolated_2x_slim_tab_proof_strip.png)), prior v1 full-stack E2E ([qa/results/final_app_e2e_native_vulkan_q4_k_m.json](https://github.com/AdarshJ173/inkwisp/blob/1257e9f2752ac07ccdb636b3ef408765867e9508/qa/results/final_app_e2e_native_vulkan_q4_k_m.json)), and [qa/README.md](qa/README.md)
- **Hardware acceleration and NPU audit**: [docs/acceleration.md](docs/acceleration.md) and [hardware/README.md](hardware/README.md)
- **Focus and paste safety**: [docs/focus.md](docs/focus.md)
- **Installation, architecture, and protocols**: [docs/installation.md](docs/installation.md), [docs/architecture.md](docs/architecture.md), [native/README.md](native/README.md), and [engine/PROTOCOL.md](engine/PROTOCOL.md)
- **UI previews**: v2 slim-tab 2x proof ([qa/results/isolated_2x_slim_tab_proof_strip.png](https://github.com/AdarshJ173/inkwisp/blob/8a72284b78f5f81ab45de9ece391e5c39531fc3c/qa/results/isolated_2x_slim_tab_proof_strip.png)), [assets/previews/inkwisp-preferences.png](assets/previews/inkwisp-preferences.png), [assets/previews/icon-sheet.png](assets/previews/icon-sheet.png); prior v1 dock visuals: [dock/previews/inkwisp-dock.png](dock/previews/inkwisp-dock.png), [dock/previews/inkwisp-dock-headless-gnome51.png](dock/previews/inkwisp-dock-headless-gnome51.png), [qa/results/isolated_dock_listening.png](qa/results/isolated_dock_listening.png), and [qa/results/isolated_dock_pasted.png](qa/results/isolated_dock_pasted.png)

## Third-Party Upstream Components

Inkwisp uses third-party open models, runtimes, and public evaluation datasets under their own upstream licenses:

- `CohereLabs/cohere-transcribe-2.0-nano` and pinned ONNX/GGUF exports: Apache-2.0
- `onnx-asr`, ONNX Runtime, and `transcribe.cpp` v0.6.0: MIT
- Public evaluation speech corpora (OpenSLR LibriSpeech, Voice Arena Monsoon `en-IN`, Google UK & Ireland English Dialects): CC BY 4.0 and CC BY-SA 4.0
