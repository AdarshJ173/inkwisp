# Inkwisp architecture

Inkwisp separates the on-demand GTK window from a Rust service and a local
speech worker. GNOME Shell supplies an optional recording indicator and
focus-aware paste bridge. On other desktops the same service provides a
clipboard-only path. [Design research](linux-dictation.md) explains why
comparison and personal spelling sit outside the recognizer.

## Component layout

```text
GTK4 + libadwaita (desktop/)        GNOME Shell (optional)
   | status, levels, controls          | shortcut, focus, paste
   |          +------------------------+
   |          |
   +----------+ Private NDJSON v1 Unix socket (mode 0600)
              |
Rust daemon (src/)
   |-- Coordinator: state, timing, cancel, lock and focus signals
   |-- PipeWire: 16 kHz mono capture, speech gate, pause-aware chunks
   |-- Dictionary: personal spellings after recognition, before delivery
   |-- Worker supervisor: framed stdin/stdout, JSON headers and raw PCM
              |
One active offline recognition worker
   |-- tinyasr: inkwisp tinyasr-worker, CPU INT4, built-in Rust decoder
   |-- native: inkwisp-native-engine, transcribe.cpp GGUF, CPU/Vulkan/CUDA
   +-- onnx: inkwisp-engine, Python venv, CPU/CUDA/hybrid

Voice check (separate from normal dictation)
   window -> inkwisp compare -> same RAM sample -> temporary workers in sequence
                             -> raw and corrected results, no clipboard write
```

## Settings, models and scores

The launcher executes `inkwisp window`, which starts or raises a single
Adwaita application. Closing it releases the UI and its observer socket.
Login starts only the daemon. The window is not a delivery subscriber.
Changing the model, microphone or performance settings goes through an
allowlisted JSON patch on stdin. The CLI takes a lock, checks the resulting
TOML and writes it by atomic rename. A running daemon stages a new worker
before replacing the working one. Reload failure keeps the old worker and
restores the previous settings unless another edit has intervened.

The Rust catalog combines pinned [Telegram](../engine/models/tinyasr.json),
[native](../native/manifest.json) and [ONNX](../engine/models/manifest.json)
manifests. Listing checks file sizes instead of rehashing gigabytes of
weights. Download checks length and SHA-256 while writing each temporary
file and publishes it only after verification. Selection rechecks the
required files. Removing an inactive pack keeps shared metadata and the
speech detector.

The [score lookup](model-scores.md) reads a cached hardware snapshot and two
small tables. No rating logic is scheduled by the service. Blood compiles
the language table offline. Rust runs the audio pipeline, spelling dictionary
and private model comparisons. Voice check uses a short microphone sample or
WAV without changing the live model. It discards the result view when the
user clears or leaves it.

## Runtime tradeoffs

- **Recording and recognition**:
  - Instant trigger -> live audio level feedback -> stop -> warm local transcription -> clipboard/paste delivery -> auto-return to `idle`.
  - Pure Rust state machine (`src/state.rs`) decoupled from OS I/O so lifecycle, focus drift, cancellation, and lock-screen rules run deterministically in unit tests.
  - 16 kHz mono capture with RMS silence gating and pause-aware chunking (`chunk_max_s = 25.0`, below the 35.0 s Cohere Nano window cap) to bound memory and keep long dictations accurate.
  - Persistent out-of-process ASR worker keeping model weights warm in memory while isolating native inference faults from the Rust daemon.
- **Linux desktop integration**:
  - **GNOME Shell indicator:** a 120×16 logical-pixel, non-focusable tab draws five bars. The v3 status label can follow hover, stay visible while active, or stay off. It reports elapsed time and controls, not transcripts or app names. Level updates coalesce onto the display clock. The hidden idle tab has no click target.
  - **Fail-closed editable focus confirmation (`focus.js`)**: Window identity alone never authorizes pasting. Auto-paste requires live compositor confirmation via Wayland `zwp_text_input_v3` (`Main.inputMethod.currentFocus`) or same-window `IBusManager` `focus-in`, plus matching `(window_id, target_key)` from start to delivery. Confirmed GUI editables receive `Ctrl+V` and confirmed terminals (`purpose=TERMINAL` or allowlisted terminal `app_id`/`wm_class` such as Ptyxis, GNOME Console, Kitty, Alacritty, Ghostty) receive `Ctrl+Shift+V` via `Clutter.VirtualInputDevice` (waiting up to 350 ms for held modifiers to clear, never sending Enter). Missing, drifted, non-editable, or ambiguous targets (such as Chromium/Electron without Wayland IME) fail closed to copy-only with zero synthetic keystrokes.
  - **Physical Copilot key via Mutter accelerators (`copilot.js`, `copilot-state.js`) + `Super+Alt+V` fallback**: Grabs `<Super><Shift>0xc9` (with `<Super><Shift>F23`, `<Super><Shift>XF86Assistant`, and `XF86Assistant` fallbacks) using `Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE`, avoiding `/dev/input` keylogging or root permissions. Default timing (`holdThresholdMs = 220`, `doubleTapWindowMs = 340`, `debounceMs = 20`) starts capture immediately on press so leading syllables are preserved, cancels single short taps silently without transcribing, and latches continuous hands-free dictation on double-tap until the next double-tap.
  - **Framed worker IPC (`engine/PROTOCOL.md`):** Avoids open TCP ports and temporary audio files, passes raw `s16le`/`f32le` PCM immediately after each JSON header line (bounded to `<= 64 MiB`). The supervisor can cancel, unload and replace workers independently of the desktop UI.

## Session Lifecycle

1. **Idle (`idle`)**: Microphone stays closed at rest (`inkwisp.service` holds no open PipeWire capture stream). The warm ASR worker waits on `stdin` (optional `idle_unload_s` can release weights).
2. **Listening (`listening`)**: Trigger captures an initial `FocusSnapshot`, opens 16 kHz mono PipeWire capture, streams 24-bin spectrum levels to the dock, and monitors lock-screen and focus signals.
3. **Transcribing (`transcribing`)**: Capture stops immediately on release/stop. Digital silence or sub-threshold clips collapse cleanly without touching the clipboard. Speech audio is segmented below 35 s and streamed as raw PCM bytes to the persistent worker (`mode=clean` by default, explicit ISO language recommended on clips under 4 s).
4. **Delivery (`pasted` / `copied`)**:
   - Valid non-empty text (with embedded/trailing newlines stripped for terminal safety) is always copied to the clipboard when unlocked and non-sensitive.
   - If live focus still matches the original confirmed editable or terminal target, the extension dispatches the matched paste chord (`Ctrl+V` or `Ctrl+Shift+V`); otherwise it stays copy-only.
   - Without a connected GNOME dock, the daemon copies via `wl-copy` on Wayland or `xclip`/`xsel` on X11. It does not synthesize keystrokes. The fallback can query a freedesktop screen lock service, but has no trusted field-level focus bridge.
5. **Cancel / Error (`cancelled` / `error` -> `idle`)**: Explicit cancel, lock screen, or sensitive/password focus aborts audio capture, sends cooperative `cancel` to the worker (hard-restarting if `cancel_grace_ms` is exceeded), zeroizes buffers, and guarantees zero clipboard write and zero paste.

## Privacy and Security Boundaries

- **No app-managed history**: No transcript database, no saved recordings, and no transcript or audio content written to logs. Rust wrappers (`SensitiveText`, `SensitivePcm16`, `SensitiveBytes` in `src/privacy.rs`) redact `Debug`/`Display` output and call `zeroize` on drop; Python worker PCM buffers are zeroized after inference. Dictionary entries persist in the user configuration. Separate clipboard managers can retain copied text.
- **Strictly offline runtime**: After explicit user-initiated model download and SHA-256 verification against pinned manifests (`engine/models/manifest.json`, `native/manifest.json`), runtime inference enforces `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and `onnxruntime.disable_telemetry_events()`. File-path worker input (`wav_path`) is disabled by default unless `--allow-file-input` is explicitly passed for offline benchmarking.
- **Private local IPC**: Control socket lives under `$XDG_RUNTIME_DIR/inkwisp/control.sock` (`0700` directory, `0600` socket) with 64 KiB NDJSON line bounds and zero TCP listeners.
- **Sensitive-input hard cancel on GNOME**: Screen lock (`ScreenSaver` D-Bus plus GNOME Shell lock state) and password/auth inputs (`PASSWORD`, `PIN`, `HIDDEN_TEXT`, `SENSITIVE_DATA`, `PRIVATE`, `St.PasswordEntry`, polkit, pinentry, keyring, password managers) cancel immediately without writing to the clipboard or sending keystrokes.
- **Per-user non-root deployment**: `./install.sh` and `./uninstall.sh` operate strictly inside user XDG directories without `sudo` or system-wide mutations.

## Related Documentation

- Research and model/engine selection: [docs/research.md](research.md)
- Product scope and user flows: [docs/product.md](product.md)
- Frozen ASR worker IPC contract: [engine/PROTOCOL.md](../engine/PROTOCOL.md)
- Installation and uninstall guide: [docs/installation.md](installation.md)
- Public ASR benchmark corpus and methodology: [docs/benchmarks.md](benchmarks.md)
- Isolated headless QA verification plan: [docs/verification.md](verification.md)
