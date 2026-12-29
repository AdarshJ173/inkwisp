# Inkwisp Architecture

Inkwisp (`inkwisp`) is an offline, zero-history speech-to-text bottom-dock application for Linux targeting GNOME Shell on Wayland. This page summarizes the shipped component boundaries, concrete tradeoffs, session lifecycle, and privacy invariants.

For upstream research and competitor analysis, see [docs/research.md](research.md). For product scope and UX flows, see [docs/product.md](product.md).

## Component Layout

```text
GNOME Shell (Wayland / Mutter)
  dock/gnome-extension/inkwisp-dock@inkwisp.app/
    - Non-focus-stealing Clutter/St + batched Cairo 2D bottom dock
    - Fail-closed editable focus classifier (focus.js)
    - Safe clipboard + Clutter.VirtualInputDevice paste dispatcher (bridge.js, extension.js)
    - Fallback shortcut binding (Super+Alt+V)
        |
        | Private NDJSON v1 Unix socket ($XDG_RUNTIME_DIR/inkwisp/control.sock, 0600)
        v
Rust Host Daemon & CLI (`inkwisp`, src/)
  - Pure deterministic Coordinator state machine (src/state.rs)
  - PipeWire 16 kHz mono capture + RMS/VAD/pause-aware chunking (src/audio.rs, src/dsp.rs)
  - Privacy-redacted, zeroized text/PCM wrappers (src/privacy.rs)
  - D-Bus screensaver lock guard (src/screensaver.rs) & systemd sd_notify (src/sd_notify.rs)
  - Child ASR worker supervisor (src/engine.rs)
        |
        | Frozen stdin/stdout v1 IPC (NDJSON headers + raw PCM bytes, <= 64 MiB)
        v
Persistent Offline ASR Worker (`inkwisp-engine`, engine/)
  - Default model: CohereLabs/cohere-transcribe-2.0-nano (Apache-2.0, pinned SHA-256 ONNX)
  - Swappable backend boundary (native transcribe.cpp GGUF manifest tracked in native/)
```

## 90/10 Design Choices and Tradeoffs

Inkwisp adopts proven desktop dictation mechanics for the core loop and concentrates custom engineering on GNOME Wayland friction points:

- **Proven 90% core**:
  - Instant trigger -> live audio level feedback -> stop -> warm local transcription -> clipboard/paste delivery -> auto-return to `idle`.
  - Pure Rust state machine (`src/state.rs`) decoupled from OS I/O so lifecycle, focus drift, cancellation, and lock-screen rules run deterministically in unit tests.
  - 16 kHz mono capture with RMS silence gating and pause-aware chunking (`chunk_max_s = 25.0`, below the 35.0 s Cohere Nano window cap) to bound memory and keep long dictations accurate.
  - Persistent out-of-process ASR worker keeping model weights warm in memory while isolating native inference faults from the Rust daemon.
- **Focused 10% Linux/GNOME engineering**:
  - **Native GNOME Shell extension instead of `zwlr_layer_shell_v1` or WebKitGTK/Tauri**: Mutter 51 does not expose `zwlr_layer_shell_v1`, and WebKitGTK overlays on Linux frequently steal focus or trigger GPU compositor issues. Rendering a pure GJS/Cairo (`St.DrawingArea`) `480x110` logical px OLED `#030304` Bezier notch with 4x4 Bayer halftone dither directly on the GNOME Shell stage (`can_focus: false`) guarantees zero focus stealing and tight curve-hugging click-through margins. Seven live-honored GSettings keys (`org.gnome.shell.extensions.inkwisp-dock`: `copilot-key-enabled`, `toggle-shortcut`, `idle-visibility`, `motion-mode`, `monitor-mode`, `delivery-mode`, `socket-path`) respect GNOME `reduced-motion` and `enable-animations`.
  - **Fail-closed editable focus confirmation (`focus.js`)**: Window identity alone never authorizes pasting. Auto-paste requires live compositor confirmation via Wayland `zwp_text_input_v3` (`Main.inputMethod.currentFocus`) or same-window `IBusManager` `focus-in`, plus matching `(window_id, target_key)` from start to delivery. Confirmed GUI editables receive `Ctrl+V` and confirmed terminals (`purpose=TERMINAL` or allowlisted terminal `app_id`/`wm_class` such as Ptyxis, GNOME Console, Kitty, Alacritty, Ghostty) receive `Ctrl+Shift+V` via `Clutter.VirtualInputDevice` (waiting up to 350 ms for held modifiers to clear, never sending Enter). Missing, drifted, non-editable, or ambiguous targets (such as Chromium/Electron without Wayland IME) fail closed to copy-only with zero synthetic keystrokes.
  - **Physical Copilot key via Mutter accelerators (`copilot.js`, `copilot-state.js`) + `Super+Alt+V` fallback**: Grabs `<Super><Shift>0xc9` (with `<Super><Shift>F23`, `<Super><Shift>XF86Assistant`, and `XF86Assistant` fallbacks) using `Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE`, avoiding `/dev/input` keylogging or root permissions. Default timing (`holdThresholdMs = 220`, `doubleTapWindowMs = 340`, `debounceMs = 20`) starts capture immediately on press so leading syllables are preserved, cancels single short taps silently without transcribing, and latches continuous hands-free dictation on double-tap until the next double-tap.
  - **Framed `stdin`/`stdout` binary IPC (`engine/PROTOCOL.md`) instead of localhost HTTP or in-process FFI**: Avoids open TCP ports and temporary audio files, passes raw `s16le`/`f32le` PCM immediately after each JSON header line (bounded to `<= 64 MiB`), uses an isolated `stdout` fd and dedicated `stdin` reader thread for cooperative `cancel`, `set_config`, `unload`, and `shutdown`, and supports CPU INT8, full CUDA FP16, or hybrid execution behind a backend contract swappable with native `transcribe.cpp` (`native/manifest.json`).

## Session Lifecycle

1. **Idle (`idle`)**: Microphone stays closed at rest (`inkwisp.service` holds no open PipeWire capture stream). The warm ASR worker waits on `stdin` (optional `idle_unload_s` can release weights).
2. **Listening (`listening`)**: Trigger captures an initial `FocusSnapshot`, opens 16 kHz mono PipeWire capture, streams 24-bin spectrum levels to the dock, and monitors lock-screen and focus signals.
3. **Transcribing (`transcribing`)**: Capture stops immediately on release/stop. Digital silence or sub-threshold clips collapse cleanly without touching the clipboard. Speech audio is segmented below 35 s and streamed as raw PCM bytes to the persistent worker (`mode=clean` by default, explicit ISO language recommended on clips under 4 s).
4. **Delivery (`pasted` / `copied`)**:
   - Valid non-empty text (with embedded/trailing newlines stripped for terminal safety) is always copied to the clipboard when unlocked and non-sensitive.
   - If live focus still matches the original confirmed editable or terminal target, the extension dispatches the matched paste chord (`Ctrl+V` or `Ctrl+Shift+V`); otherwise it stays copy-only.
   - Without a connected GNOME dock, the daemon falls back to unlocked `wl-copy` only and never blind-pastes.
5. **Cancel / Error (`cancelled` / `error` -> `idle`)**: Explicit cancel, lock screen, or sensitive/password focus aborts audio capture, sends cooperative `cancel` to the worker (hard-restarting if `cancel_grace_ms` is exceeded), zeroizes buffers, and guarantees zero clipboard write and zero paste.

## Privacy and Security Boundaries

- **Zero history and zero audio persistence**: No transcript database, no saved recordings, and no transcript or audio content written to logs. Rust wrappers (`SensitiveText`, `SensitivePcm16`, `SensitiveBytes` in `src/privacy.rs`) redact `Debug`/`Display` output and call `zeroize` on drop; Python worker PCM buffers are zeroized after inference.
- **Strictly offline runtime**: After explicit user-initiated model download and SHA-256 verification against pinned manifests (`engine/models/manifest.json`, `native/manifest.json`), runtime inference enforces `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and `onnxruntime.disable_telemetry_events()`. File-path worker input (`wav_path`) is disabled by default unless `--allow-file-input` is explicitly passed for offline benchmarking.
- **Private local IPC**: Control socket lives under `$XDG_RUNTIME_DIR/inkwisp/control.sock` (`0700` directory, `0600` socket) with 64 KiB NDJSON line bounds and zero TCP listeners.
- **Sensitive-input hard cancel**: Screen lock (`ScreenSaver` D-Bus plus GNOME Shell lock state) and password/auth inputs (`PASSWORD`, `PIN`, `HIDDEN_TEXT`, `SENSITIVE_DATA`, `PRIVATE`, `St.PasswordEntry`, polkit, pinentry, keyring, password managers) cancel immediately without writing to the clipboard or sending keystrokes.
- **Per-user non-root deployment**: `./install.sh` and `./uninstall.sh` operate strictly inside user XDG directories without `sudo` or system-wide mutations.

## Related Documentation

- Research and model/engine selection: [docs/research.md](research.md)
- Product scope and user flows: [docs/product.md](product.md)
- Frozen ASR worker IPC contract: [engine/PROTOCOL.md](../engine/PROTOCOL.md)
- Installation and uninstall guide: [docs/installation.md](installation.md)
- Public ASR benchmark corpus and methodology: [docs/benchmarks.md](benchmarks.md)
- Isolated headless QA verification plan: [docs/verification.md](verification.md)
