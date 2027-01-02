# Inkwisp Product and Architecture Specification

> This is the original GNOME-only design brief, preserved for context.
> The [current product](../README.md) also has a standalone window, shared
> spellings, a private model comparison and clipboard-only support outside
> GNOME. See [architecture](architecture.md) for the implemented boundaries.

This document specifies the product scope, UX flow, architectural contracts, privacy boundaries, and delivery milestones for **Inkwisp** (`inkwisp`), a clean-room, offline native bottom-dock speech-to-text application for Linux targeting **GNOME Wayland 51.2**.

All specifications below represent **design goals and clean-room contracts** grounded in the primary research in `docs/research.md`. Runtime performance, hardware-specific Copilot key behavior, and per-application paste compatibility remain unverified until validated on target hardware by dedicated integration and benchmark suites.

---

## Product Philosophy: 90% Proven Flow, 10% Original Remix

Inkwisp follows a practical **cashflow-before-R&D** discipline: adopt the 90% of local desktop dictation mechanics already proven across open-source MIT-licensed tools ([cjpais/Handy](https://github.com/cjpais/Handy), [peteonrails/voxtype](https://github.com/peteonrails/voxtype), [JRufer/VoxCtrl](https://github.com/JRufer/VoxCtrl), [y0sif/whisrs](https://github.com/y0sif/whisrs)), and focus the original 10% on the specific friction points where GNOME Wayland users are poorly served today.

Local desktop dictation stays offline with no subscription or account required. As an optional future value-capture path to fund ongoing R&D, paid team deployment, packaging, and support contracts can be offered after the core product is stable; v0.1 ships no billing, licensing server, or telemetry.

### The 90% Proven Core (Clean-Room Adopted Invariants)

1. **Instant hotkey -> live mic indicator -> release/stop -> transcribe -> deliver -> fade to idle**: no modal windows, no app switching, no mandatory cloud login.
2. **Pure Rust coordinator state machine**: event timestamps captured at arrival, deterministic transition table tested without GUI/hardware, repeat immunity, and busy-state parity (pattern observed in [Handy `transcription_coordinator.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/transcription_coordinator.rs)).
3. **16 kHz mono capture + smoothed VAD + digital-silence distinction**: prefill/onset/hangover framing so leading syllables and trailing words are preserved, while muted/zero-signal microphones raise an explicit `MicrophoneSilent` notice instead of appearing broken (pattern observed in [Handy `smoothed.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/audio_toolkit/vad/smoothed.rs) and [`actions.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/actions.rs)).
4. **Persistent out-of-process ASR worker behind a strict framed IPC boundary**: keeps `CohereLabs/cohere-transcribe-2.0-nano` (Apache-2.0, [Hugging Face](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)) warm in memory with `<|clean|>` filler removal enabled by default while isolating worker faults from the Rust host daemon (pattern observed in [Handy `engine_supervisor`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/engine_supervisor/protocol.rs)).
5. **Typed status notices rendered as glyphs on the dock**: background issues (mic silent, worker warming, copy-only fallback, hard cancel) map to compact glyph cues for a few seconds without modal popups or visible text labels on the dock (adapted from [Handy `notices.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/notices.rs)).

### The 10% Original Inkwisp Differentiation (Target Design Goals)

1. **Native GNOME Wayland 51.2 Bottom Dock Without WebKitGTK or `wlr_layer_shell`**:
   - GNOME Mutter 51 intentionally does not support `zwlr_layer_shell_v1` ([Wayland assistive-tech matrix](https://mskazemi.com/yazses/design/research/2026-11-05-gnome-kde-wayland-assistive-tech-limits.html)), and cross-platform Tauri/WebKitGTK overlays like Handy disable their overlay by default on Linux due to focus stealing and DMA-BUF bugs ([Handy README](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/README.md)).
   - Inkwisp renders a compact native bottom-dock pill inside GNOME Shell via extension **`inkwisp-dock@inkwisp.app`** (Clutter/St actors, zero WebKitGTK, zero Electron, placed on the stage without requesting keyboard focus, using glyphs, waveform bars, and spinner animations only with no visible text labels) driven by the Rust host (`inkwisp`) over a private user-scoped NDJSON Unix domain socket.
2. **Physical ASUS Copilot Key as Primary Trigger**:
   - **Press and hold**: starts listening immediately; releasing finishes recording and delivers the dictation.
   - **Double-tap**: enters continuous hands-free dictation mode (shown by a compact hands-free glyph on the dock, no visible text labels); a second double-tap finishes and delivers.
   - **Single short tap and held key-repeat**: suppressed so accidental brief presses or OS/hardware key-repeat events (`evdev` `value == 2`) do not emit noise, trigger transcription, or restart an active session.
   - **Alternative shortcut**: shell-bound **`Super+Alt+V`** remains available as a fallback control on keyboards without a Copilot key or where hardware remapping is unavailable.
3. **Focus-Confirmed Safe Paste with Hard Cancel on Sensitive Inputs**:
   - **Lock screen, password, PIN, or sensitive/secret fields**: hard cancel immediately. Audio and transcripts are discarded, **nothing is written to the clipboard**, and zero synthetic keystrokes are sent.
   - **Normal non-sensitive context**: every valid final transcript is copied to the clipboard so dictated text is not lost.
   - **Confirmed auto-paste**: automatic paste runs **only** when the original focused window and an editable text target (including confirmed terminal windows using the terminal paste chord, such as `Ctrl+Shift+V` or verified terminal-safe paste, vs `Ctrl+V` in GUI editors) are confirmed unchanged from start to finish.
   - **Absent, changed, non-editable, or ambiguous focus**: copy-only with zero synthetic keystrokes (preventing stray `Ctrl+V` or `Ctrl+Shift+V` chords in non-text apps), indicated by a brief glyph-only dock cue.
4. **Zero-History Ephemeral Privacy by Design**:
   - No dictation history database (no SQLite transcript log), no audio files persisted to disk, no cloud accounts, and no telemetry (including mandatory `onnxruntime.disable_telemetry_events()` if an ONNX backend is active).

---

## Target Environment and Explicit Non-Goals (v0.1)

### Selected v0.1 Target

- **Operating System / Session**: Linux desktop running **GNOME Shell / Mutter on Wayland 51.2**.
- **UI Extension**: Native GNOME Shell extension UUID **`inkwisp-dock@inkwisp.app`** (Clutter/St bottom dock + focus/input-purpose telemetry + shell-bound `Super+Alt+V` fallback).
- **Host Daemon**: Native **Rust** binary (`inkwisp`) owning audio capture, gesture coordinator, focus-confirmed paste decisioning, clipboard safety, NDJSON dock socket server, and persistent ASR worker supervision.
- **Dedicated Integration Modules**:
  - Physical ASUS Copilot key input integration (`evdev` / HID / XKB gesture normalization).
  - GNOME Wayland focus / editable-target verification & safe paste delivery.
  - Persistent ASR worker (Python ONNX baseline alongside native `transcribe.cpp` GGUF evaluation).

### Explicit v0.1 Non-Goals (Disciplined Scope Control)

To ship a focused native Linux dictation workflow before expanding surface area, v0.1 explicitly **excludes**:

- **No dictation history or audio archiving** (by design, not merely deferred).
- **No WebKitGTK, Tauri, or Electron UI**.
- **No broad multi-compositor matrix** (no Hyprland, Sway, Niri, KDE KWin, COSMIC, or X11 support promises in v0.1).
- **No `zwlr_layer_shell_v1` or `wtype`** (unsupported by GNOME Mutter 51).
- **No cloud STT, accounts, billing, LLM rewrite pipelines, TTS suites, meeting diarization, or MCP server** in v0.1 (`cohere-transcribe-2.0-nano` native `<|clean|>` mode covers filler cleanup locally).

---

## Core User Flows and State Contracts

### Primary Gesture Flow (Design Goal)

The dock displays compact glyphs, waveform bars, and spinner animations only, with no visible text labels.

| User Action | Coordinator State Transition | Dock Visual State (Glyphs Only) | Delivery Behavior |
| --- | --- | --- | --- |
| **Press & hold ASUS Copilot key** | `Idle -> Listening (Hold)` immediately on press; capture initial focused-window, lock, and editable/sensitive snapshot. | Pill slides up at bottom center with live 30 FPS mic waveform bars. | None until release (hard-cancels immediately if session locks or focus enters a password/sensitive field). |
| **Release ASUS Copilot key (held >= hold threshold)** | `Listening (Hold) -> Processing -> Idle`. | Compact transcribing spinner -> brief delivery glyph. | Lock/password/sensitive focus -> **hard cancel (no clipboard write, no keystrokes)**. Otherwise valid transcript -> copy to clipboard -> verify original focused editable/terminal target -> paste with matched chord if confirmed, else copy-only glyph cue. |
| **Single brief tap of ASUS Copilot key (< tap threshold, no 2nd tap in window)** | `Listening/Arming -> Idle` (discard buffer). | Returns cleanly to hidden/idle without error flash. | **Zero ASR call, zero clipboard overwrite, zero keystrokes, zero noise.** |
| **Held key-repeat events (`value == 2`)** | Ignored in coordinator. | Unchanged. | Never restarts recording, never registers as double-tap. |
| **Double-tap ASUS Copilot key** | `Idle -> Listening (ContinuousHandsFree)`; capture target snapshot. | Pill shows hands-free glyph + live mic bars. | Continues recording until second double-tap (or explicit cancel/fallback stop). |
| **Second double-tap during Continuous mode** | `Listening (ContinuousHandsFree) -> Processing -> Idle`. | Compact transcribing spinner -> brief delivery glyph. | Same hard-cancel on sensitive fields; otherwise copy + focus-confirmed safe paste invariant. |
| **Fallback `Super+Alt+V`** | Shell-bound fallback action routed into the same Rust coordinator (`Toggle` or `Hold` per user preference). | Identical glyph-only dock lifecycle. | Same safety and delivery invariant. |
| **Lock screen, password, PIN, or sensitive field active** | `Listening/Processing -> Idle (HardCancel)`. | Brief blocked/canceled glyph or immediate dismiss. | **Hard cancel: discard audio/transcript, zero clipboard write, zero keystrokes.** |
| **Cancel (`Escape` / dock cancel glyph while recording)** | `Listening -> Idle` (abort capture, drop buffer). | Pill dismisses immediately. | Zero transcription, zero clipboard change. |

### Delivery Safety Invariant (Design Goal)

1. **Lock screen, password, PIN, or sensitive/secret field (hard cancel)**:
   - If the session is locked or focus reports a password, PIN, or sensitive/secret input (`password`, `pin`, `HIDDEN_TEXT`, `PRIVATE`, `SENSITIVE_DATA`) at trigger time or before delivery: **hard cancel**. Abort capture or discard the transcript, **do not write anything to the clipboard**, **do not dispatch any synthetic keystrokes**, and dismiss or show a brief canceled glyph.
2. **Empty or silent audio**:
   - All-zero PCM -> show muted-mic notice glyph (`MicrophoneSilent`); do **not** overwrite clipboard and do **not** paste.
   - Non-speech or blank transcript -> dismiss dock quietly; do **not** overwrite clipboard and do **not** paste.
3. **Valid non-empty transcript on non-sensitive focus**:
   - Acquire global `PASTE_LOCK` mutex.
   - Copy the final valid transcript to the system clipboard so text is preserved even when auto-paste is skipped.
   - Verify current focus snapshot against start-of-dictation snapshot:
     - **Confirmed original GUI editable field** (same window ID, editable input purpose, not locked or sensitive) -> dispatch GUI paste chord (`Ctrl+V`) and show a brief pasted glyph.
     - **Confirmed original terminal window** (same window ID, confirmed terminal window, not locked or sensitive) -> dispatch terminal paste chord (`Ctrl+Shift+V` or verified terminal-safe paste) and show a brief pasted glyph.
     - **No target, non-editable surface, focus changed away, or ambiguous/IBus-unavailable state** -> **do not dispatch any synthetic keyboard chord**; retain transcript on the clipboard and show a brief copy-only glyph.

---

## System Architecture and Inter-Process Contracts

```text
+-----------------------------------------------------------------------+
| GNOME Shell 51.2 (Wayland / Mutter)                                   |
|  Extension: inkwisp-dock@inkwisp.app                                  |
|  - Non-focus-stealing Clutter/St bottom dock pill (glyphs only)       |
|  - Active window, lock state & editable/secret input-purpose checks   |
|  - Shell-bound fallback shortcut (Super+Alt+V)                        |
+-----------------------------------+-----------------------------------+
                                    | Private NDJSON Unix Socket
                                    | ($XDG_RUNTIME_DIR/inkwisp/dock.sock, 0600)
+-----------------------------------v-----------------------------------+
| Rust Host Daemon (`inkwisp`)                                          |
|  - Physical ASUS Copilot key input module                             |
|  - Pure Coordinator State Machine (Hold / Double-Tap / Repeat Guard)  |
|  - PipeWire 16 kHz mono capture + smoothed VAD + silence detector     |
|  - Focus-confirmed delivery, hard-cancel gate & PASTE_LOCK module     |
|  - Typed Notice router & RAII session guards (no history persistence) |
+-----------------------------------+-----------------------------------+
                                    | Engine-Agnostic Framed Binary IPC
                                    | [u32 json_len][json][u32 pcm_len][f32_le]
+-----------------------------------v-----------------------------------+
| Persistent Offline ASR Worker (Swappable Behind One Contract)         |
|  - Model: CohereLabs/cohere-transcribe-2.0-nano (Apache-2.0, quant)   |
|  - Default: `<|clean|>` mode, explicit language on <4 s, <=35 s split |
|  - Track A: Persistent Python ONNX worker (telemetry disabled)        |
|  - Track B: Native `transcribe.cpp` GGUF worker (Vulkan + CPU eval)   |
+-----------------------------------------------------------------------+
```

### Private NDJSON Socket Contract (`inkwisp` <-> `inkwisp-dock@inkwisp.app`)

- **Transport**: Unix domain stream socket inside `$XDG_RUNTIME_DIR/inkwisp/` created with mode `0600` (current user only; no TCP listener).
- **Framing**: One compact UTF-8 JSON object per newline (`\n`), versioned (`"v": 1`), with monotonic `session_id` on session-scoped messages so late events cannot overwrite newer UI states. Exact wire field names are owned by implementation; the conceptual message contract covers:
- **Extension -> Host messages (conceptual contract)**:
  - `hello`: protocol version, GNOME Shell version, extension UUID (`inkwisp-dock@inkwisp.app`).
  - `shortcut_event`: fallback `Super+Alt+V` press/release or toggle trigger with timestamp.
  - `focus_snapshot`: window identity, app identity, lock state (`is_locked`), editable/input purpose, sensitive/secret flag (`is_secret`), terminal flag (`is_terminal`), and confidence level on focus changes and pre-delivery verification checks.
  - `dock_action`: explicit user click actions on dock glyphs (e.g., `cancel`, `stop`).
- **Host -> Extension messages (conceptual contract)**:
  - `dock_state`: `{ state: "idle" | "listening_hold" | "listening_hands_free" | "processing" | "notice", session_id, level_rms, notice_code }`, with `level_rms` throttled to ~30 FPS (~33 ms) during recording. The dock maps state and `notice_code` strictly to glyphs, waveform bars, and spinner animations (no visible text labels).
  - `verify_focus`: request synchronous confirmation of current focus and lock/sensitive state against `expected_window_id` before delivery.

### Engine-Agnostic ASR Worker IPC Contract (`inkwisp` <-> ASR Worker)

Derived cleanly from the isolation patterns verified in [Handy `engine_supervisor/protocol.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/engine_supervisor/protocol.rs) and [`supervisor.rs`](https://github.com/cjpais/Handy/blob/cbde284ecdd9c157a9fea81ee7459b4967f9d840/src-tauri/src/engine_supervisor/supervisor.rs):

- **Transport**: `stdin`/`stdout` binary length-prefixed frames: `[u32_le json_len][utf8_json][u32_le pcm_len][f32_le_16khz_mono_pcm]` (bounded max frame size), with `stderr` drained into a 64-line ring buffer for crash diagnostics.
- **Requests**: `Hello`, `Load { model_path, backend, quant_profile }`, `Transcribe { session_id, language, style: "clean" | "verbatim", max_chunk_sec: 35 }`, `Shutdown`.
- **Responses**: `Ready { engine, device, on_gpu }`, `Loaded { load_ms, model_id }`, `Transcript { session_id, text, decode_ms, audio_ms }`, `Error { message }` (recoverable call failure), `BackendError { message }` (tainted GPU/backend -> respawn CPU-only worker).
- **Mandatory Worker Rules**:
  - Pin exact model file checksums (SHA-256).
  - Never send network traffic at runtime (if Python ONNX is used, call `onnxruntime.disable_telemetry_events()` before session creation).
  - Pass explicit user language (default `en`) on short utterances (<4 s) to avoid the documented +2.29 pp auto-detect WER penalty ([Cohere 2.0 Nano model card](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)).
  - Split audio exceeding 35 s at the lowest-energy 100 ms window in the final 5 s before decoding ([`cohere-v2.md`](https://github.com/handy-computer/transcribe.cpp/blob/main/docs/models/cohere-v2.md)).

### Configuration, Paths, and Environment Conventions

- **Binary / CLI name**: `inkwisp`
- **GNOME Shell Extension UUID**: `inkwisp-dock@inkwisp.app` (installed under `$XDG_DATA_HOME/gnome-shell/extensions/inkwisp-dock@inkwisp.app`)
- **Config directory**: `$XDG_CONFIG_HOME/inkwisp/config.toml` (language, transcript style `clean`/`verbatim`, preferred engine backend, gesture thresholds, fallback shortcut)
- **Model cache directory**: `$XDG_DATA_HOME/inkwisp/models/` (weights only; never transcripts or audio captures)
- **Runtime socket directory**: `$XDG_RUNTIME_DIR/inkwisp/` (mode `0700` dir, `0600` socket)
- **Environment variable prefix**: `INKWISP_*` (e.g., `INKWISP_ENGINE`, `INKWISP_MODEL_DIR`, `INKWISP_LOG`)

---

## Privacy, Security, and Licensing Posture

1. **Zero Data Retention**: Audio buffers exist strictly in process RAM for the active utterance and are dropped/trimmed on `FinishGuard` exit. Transcripts are never written to SQLite, text files, or logs by default.
2. **Offline Inference**: After initial user-initiated model download, zero network calls occur during startup, idle, or transcription.
3. **Permissive Licensing Compatibility**:
   - Host daemon & extension: clean-room original code (MIT / Apache-2.0 compatible).
   - Default model: `CohereLabs/cohere-transcribe-2.0-nano` (**Apache-2.0**).
   - Worker engines under evaluation: `onnxruntime` (MIT) / `onnx-asr` (MIT) / `transcribe.cpp` (MIT). No GPL/AGPL runtime dependencies introduced.
4. **Input & Focus Safety**: Because synthetic keyboard events are high-privilege UI actions, locked sessions and password, PIN, or sensitive/secret inputs trigger a **hard cancel** (transcript discarded, no clipboard write, zero synthetic keystrokes). On non-sensitive focus, auto-paste runs only when the original window and editable/terminal target are confirmed; absent, non-editable, changed, or ambiguous targets degrade to copy-only with zero synthetic keystrokes.

---

## Phased Milestones (Cashflow-Before-R&D)

| Milestone | Concrete Exit Criteria (Must Be Verified by Tests/Benchmarks) |
| --- | --- |
| **M1: Vertical Slice (Working Offline Loop)** | Rust host (`inkwisp`) + `inkwisp-dock@inkwisp.app` connected over `0600` NDJSON socket with glyph-only dock states; PipeWire 16 kHz capture -> persistent Cohere 2.0 Nano worker -> clipboard delivery on non-sensitive focus (hard cancel on lock/password/sensitive targets); zero history files created; offline telemetry check passes. |
| **M2: Core 10% UX (Copilot Key + Confirmed Focus Paste)** | Physical ASUS Copilot key press-and-hold, double-tap hands-free, short-tap discard, and repeat immunity verified on hardware + `Super+Alt+V` fallback; focus-confirmed paste verified across GTK4, Firefox, Chromium, and GNOME Terminal/Ptyxis, with **hard cancel (no clipboard write, no keystrokes)** on lock/password/sensitive targets and **copy-only (no synthetic keystrokes)** on absent, non-editable, changed, or ambiguous targets. |
| **M3: Engine Gate & Packaging** | Head-to-head benchmark comparing Python ONNX worker vs native `transcribe.cpp` GGUF (`Q4_K_M`/`Q8_0` CPU & Vulkan) on release-to-paste latency, RTFx, RSS, and LibriSpeech/clean-mode WER; lock winning production backend behind the same IPC contract and ship reproducible Linux package + GNOME extension installer. |
| **M4: Selective v0.2 Additions (Only After M1-M3 Pass Verification)** | Optional `cohere-transcribe-2.0` (2B) high-accuracy profile for GPU hosts; optional MPRIS media pause/resume during recording; optional user word-replacement table in `config.toml`. |
