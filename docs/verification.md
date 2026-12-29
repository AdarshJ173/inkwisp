# Inkwisp Verification & Qualification Report

This document records end-to-end desktop integration verification for Inkwisp on GNOME Shell 51 (Wayland) and PipeWire. Automated **synthetic/simulated verification** inside an isolated headless environment is explicitly separated from **physical-hardware verification** on a live user session.

## Isolated Test Environment Architecture

All automated QA runs under `qa/` execute inside a self-cleaning ephemeral sandbox (`/tmp/inkwisp-qa-*`) with strict isolation invariants:

- **Display & Compositor**: `gnome-shell --headless --virtual-monitor 1280x720 --no-x11` on a private session `dbus-daemon` and private `WAYLAND_DISPLAY` socket (`GVFS_DISABLE_FUSE=1`, FUSE unmount on teardown).
- **Settings Isolation**: Private `XDG_CONFIG_HOME` / `XDG_DATA_HOME` / `XDG_STATE_HOME` / `XDG_CACHE_HOME` and private `dconf`. Every run asserts host `~/.config/dconf/user` is unchanged.
- **Accessibility Isolation**: Private AT-SPI bus and `at-spi2-registryd` when enabled; final app E2E runs with stock GNOME `toolkit-accessibility=false` matching default Wayland `zwp_text_input_v3` focus tracking.
- **Audio Isolation**: Private `pipewire` + `wireplumber` (with `monitor.alsa`, `monitor.bluez`, `monitor.v4l2`, `monitor.libcamera`, and hardware audio/bluetooth/video disabled) + `pipewire-pulse` + `libpipewire-module-loopback` exposing only `inkwisp_fake_mic` (default source) and `inkwisp_mic_feeder` (sink). Every run asserts zero physical audio hardware sources exist.
- **Input Isolation**: Synthetic key events are injected strictly into the headless compositor via `org.gnome.Mutter.RemoteDesktop` on the private D-Bus. `/dev/uinput`, `dotool`, and `ydotool` are never used in automated QA.
- **Screenshot Isolation**: Headless proof screenshots are captured strictly from the ephemeral virtual monitor via a temporary QA-only `Shell.Screenshot` helper installed inside `/tmp/inkwisp-qa-*/data/gnome-shell/extensions/` that refuses to run unless the private temp `DBUS_SESSION_BUS_ADDRESS` and `WAYLAND_DISPLAY` are active. The host desktop is never captured.

## Publicly Licensed Test Audio

- **Short speech sample**: LibriSpeech ASR Corpus `test-clean` utterance `6930-75918-0000` (`ls_clean_00.wav`, 16 kHz mono `pcm_s16le`, 3.505 s, reference transcript: `CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS`).
- **Longer hands-free speech sample**: LibriSpeech ASR Corpus `test-clean` utterance `6930-75918-0001` (`ls_clean_01.wav`, 16 kHz mono `pcm_s16le`, 13.16 s, 33 words).
- **Silence & low-noise edge clips**: `edge_silence_1p5s.wav` (1.50 s digital silence, RMS `0.000000`) and `edge_low_noise_3p0s.wav` (3.00 s low-level ambient noise, overall RMS `0.001784`, max 20 ms RMS `0.001992`).
- **Attribution & License**: OpenSLR LibriSpeech ASR Corpus (`openslr/librispeech_asr`), CC BY 4.0 ([OpenSLR 12](https://www.openslr.org/12), [Hugging Face dataset](https://huggingface.co/datasets/openslr/librispeech_asr)), prepared via `python3 bench/prepare_corpus.py`.

## Automated Synthetic Qualification Matrix (Headless Isolated)

All shortcut tests below use simulated evdev sequences (`125, 42, 193` = `KEY_LEFTMETA`, `KEY_LEFTSHIFT`, `KEY_F23` in verified ASUS kernel order, plus `<Super><Alt>v` fallback) via `org.gnome.Mutter.RemoteDesktop`. **None of the automated rows below constitute physical-hardware verification.**

| Area | Scenario | Input Type | Status | Evidence |
| --- | --- | --- | --- | --- |
| Harness Isolation | Zero physical audio hardware, isolated headless GNOME Shell 51.2, host `dconf` untouched | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Shortcut (Simulated) | ASUS Copilot press & hold (`125, 42, 193`) + 3 key repeats + release (`193, 42, 125`), 5 timed runs | Simulated evdev | PASS (5/5) | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Shortcut (Simulated) | ASUS Copilot double-tap hands-free start / 13.16 s speech / double-tap stop | Simulated evdev | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Shortcut (Simulated) | Single short tap suppression + unrelated keys (`abc`) not swallowed | Simulated evdev | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Shortcut (Simulated) | Fallback `<Super><Alt>v` toggle & `Escape` cancel while Wayland client focused | Simulated evdev | PASS | `qa/test_extension_live_headless.py` + `final_app_e2e_native_vulkan_q4_k_m.json` |
| Speech E2E (Final Variant) | Fake PipeWire mic (`ls_clean_00.wav`, `ls_clean_01.wav`) -> real `inkwisp` daemon + native RTX 4050 Vulkan `q4_k_m` (`en`, `clean`) -> real `inkwisp-dock@inkwisp.app` clipboard + paste | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Target Safety | Terminal target (`org.gnome.Ptyxis`) receives `Ctrl+Shift+V` and 0 plain `Ctrl+V` | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Target Safety | Non-editable `Gtk.Label` -> copy only, 0 accidental keyboard shortcuts | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Target Safety | Focus drift (`copied_focus_changed`) & password prompt (`Gtk.PasswordEntry` `is_sensitive: true` -> `cancelled_sensitive` hard-cancel, 0 clipboard change) | Automated (isolated) | PASS | `qa/test_extension_live_headless.py` (14/14 PASS) |
| Silence & Noise Gate | Default Rust `AudioConfig` gate + deployed native worker on `edge_silence_1p5s.wav` AND `edge_low_noise_3p0s.wav` -> 0 text pasted, clipboard sentinel untouched | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |
| Failure & Lifecycle | Broken engine clean failure, `idle_unload_s=3` worker unload + transparent reload, dock-absent `wl-copy` fallback, extension disable/re-enable reconnect, `cli shutdown` rc `0` | Automated (isolated) | PASS | `qa/test_runtime_daemon_e2e.py` (14/14 PASS) + `qa/test_extension_live_headless.py` (14/14 PASS) |
| Privacy | Private `0700`/`0600` socket, 0 active PipeWire/Pulse input streams when idle/cancelled/post-delivery, 0 transcript leaks in logs, 0 temp audio files, 0 extension errors | Automated (isolated) | PASS | `qa/results/final_app_e2e_native_vulkan_q4_k_m.json` |

## Definitive Final-Gate Run (Simulated Isolated Headless)

### 2026-12-29 — Real App E2E on Native RTX 4050 Vulkan `q4_k_m` (`en`, `clean`)

- **Command**:
  ```bash
  python3 qa/smoke_isolated_e2e.py \
    --mode app \
    --backend native \
    --engine-bin "$HOME/.local/share/inkwisp/bin/inkwisp-native-engine" \
    --device vulkan:dgpu \
    --quantization q4_k_m \
    --runs 5 \
    --screenshots-dir qa/results \
    --save-json qa/results/final_app_e2e_native_vulkan_q4_k_m.json
  ```
- **Raw Sanitized Artifact**: `qa/results/final_app_e2e_native_vulkan_q4_k_m.json`
- **Overall Result**: **PASS (`17/17` checks passed, exit code `0`, `physical_hardware_verified: false`)**
- **Components Verified**:
  - Daemon / CLI: `target/release/inkwisp` (commit `2ad3873`, including `stop_requested` synchronous capture-stop fix)
  - GNOME Shell 51.2 Extension: `inkwisp-dock@inkwisp.app` (commit `cde9765`, canonical `protocol_version` handshake, Mutter `grab_accelerator` Copilot state machine, `zwp_text_input_v3` focus tracker)
  - Native ASR Worker: `inkwisp-native-engine` (`backend: native`, `device: vulkan:dgpu`, `provider: Vulkan (NVIDIA GeForce RTX 4050 Laptop GPU)`, `model_id: cohere-transcribe-2.0-nano`, `quantization: q4_k_m`, `language: en`, `mode: clean`)
- **Resource & Startup Snapshot**:
  - Engine cold start: `3918.21 ms`
  - Daemon RSS: `7388 kB` (`7.2 MiB`)
  - Native Vulkan engine RSS: `656068 kB` (`640.7 MiB`)
  - Control socket permissions: dir `0o700`, socket `0o600`

### End-to-End Key-Release Latency Measurements (Simulated Isolated)

**Measurement methodology**:
- **t0**: `time.perf_counter()` recorded immediately after the final simulated evdev release event in `(193, 42, 125)` (`KEY_F23`, `KEY_LEFTSHIFT`, `KEY_LEFTMETA`).
- **Release to paste (`release_to_paste_ms`)**: Observed via **5 ms polling** of the GTK4 dummy target text buffer state file (not a sub-millisecond profiler).
- **Clipboard verified by (`release_to_clipboard_verified_by_ms`)**: **Upper bound** measured via `wl-paste` immediately after editor text is observed; actual clipboard write occurs earlier because delivery pastes from the clipboard.
- **Cold vs. Warm separation**: Each isolated run starts with an empty ephemeral `XDG_CACHE_HOME`, so first-time Vulkan shader compilation occurs in Run 1 (and for the longer 13.16 s shape in the single hands-free run). Both cold and warm measurements are real results and reported separately below.

#### Press & Hold — 5 Runs on 3.505 s `ls_clean_00.wav`

| Run | Cache State | Release to Paste (5 ms poll) | Clipboard Verified By (upper bound) | Chars / Match / Mic Off |
| --- | --- | ---: | ---: | --- |
| Run 1 | Cold (first-run Vulkan shader compile in isolated cache) | `3435.34 ms` | `3453.54 ms` | 47 chars, exact match, 0 streams after |
| Run 2 | Warm | `249.54 ms` | `258.78 ms` | 47 chars, exact match, 0 streams after |
| Run 3 | Warm | `243.69 ms` | `257.25 ms` | 47 chars, exact match, 0 streams after |
| Run 4 | Warm | `144.69 ms` | `156.44 ms` | 47 chars, exact match, 0 streams after |
| Run 5 | Warm | `249.78 ms` | `269.26 ms` | 47 chars, exact match, 0 streams after |

- **All 5 runs (cold Run 1 + warm Runs 2–5)**:
  - Release to paste (5 ms poll): `min 144.69 ms`, `median 249.54 ms`, `mean 864.61 ms`, `p95 2798.23 ms`, `max 3435.34 ms`
  - Clipboard verified by (upper bound): `min 156.44 ms`, `median 258.78 ms`, `mean 879.05 ms`, `p95 2816.69 ms`, `max 3453.54 ms`
- **Warm runs only (Runs 2–5, n = 4)**:
  - Release to paste (5 ms poll): `min 144.69 ms`, `median 246.62 ms`, `max 249.78 ms`
  - Clipboard verified by (upper bound): `min 156.44 ms`, `median 258.02 ms`, `max 269.26 ms`

#### Double-Tap Hands-Free — 13.16 s `ls_clean_01.wav`

- **Single measured run (isolated cache)**:
  - Release to paste (5 ms poll): `6182.25 ms`
  - Clipboard verified by (upper bound): `6195.50 ms`
  - Pasted word count: `33` words, exact clipboard match, all reference keywords matched, `inkwisp-capture` active during recording and `0` streams after.
  - Note: No separate warm repeat of the 13.16 s hands-free case was executed; `6182.25 ms` is the real measured single-run result inside the isolated cache.

### Isolated Headless Desktop Visual Proof

Both screenshots below were captured strictly inside the ephemeral headless GNOME Shell 51.2 `1280x720` virtual monitor (zero host desktop content):

- **Active listening dock + live FFT waveform + active GNOME mic indicator**: `qa/results/isolated_dock_listening.png`
- **Post-release pasted sentence (`Concord returned to its place amidst the tents.`) + green confirmation dock + mic indicator cleared**: `qa/results/isolated_dock_pasted.png`

## Isolated 2880x1800 @ 2.0x Dark-Mode Regression (Hidden Idle, >12s Hold, `last_session`, Error Cues)

Validated after compact dock and runtime updates (`7a88386` dock extension, `130e342` + `b36550c` `target/release/inkwisp`) via `python3 qa/test_hidpi_dark_and_last_session.py` (`11/11` checks, `passed: true`, `44.78 s` total runtime). Pinned raw evidence: [qa/results/hidpi_2x_dark_last_session.json](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/hidpi_2x_dark_last_session.json) and [qa/results/isolated_2x_dark_proof_strip.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_proof_strip.png).

### Configuration & Method

- **Isolated compositor**: Headless GNOME Shell 51.2 configured via Mutter `DisplayConfig` to physical `2880x1800@60Hz`, `layout-mode=1`, `scale=2.0` (logical `1440x900`), `org.gnome.desktop.interface color-scheme='prefer-dark'`, and a maximized dark (`#121216`) GTK4 editable window. Zero host desktop interaction, zero physical mic/input access.
- **Simulated input**: Isolated evdev ASUS Copilot sequence (`125,42,193` press, 26 periodic `KEY_F23` auto-repeats during hold, `193,42,125` release). Separated strictly from physical hardware verification.
- **Engine & public fixtures**: Native RTX Vulkan Q4_K_M (`--device vulkan:dgpu --quantization q4_k_m`, `en`, `clean`) with CC BY 4.0 [LibriSpeech `test-clean` (`OpenSLR 12`)](https://www.openslr.org/12) `ls_clean_00.wav` (`3.505 s`), `edge_low_noise_3p0s.wav` (`3.00 s`), and `edge_silence_1p5s.wav` (`1.50 s`).

### Verified Checks (11/11 PASS)

| Check | Observed Result |
| --- | --- |
| Hidden-at-idle default (`idle-visibility = 'hidden'`) | `paint_container`, `hit_target` (`0x0`), `rec_led`, and `error_pill` all `visible: false`; strictly `0` visible dock pixels (`distinct_from_dark_window_pixels: 0`, `bright_pixels_luma_ge_40: 0`, `max_luma: 18`) over maximized `#121216` dark window ([isolated_2x_dark_idle.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_idle.png)). |
| High-Z stacking above `top_window_group` | `window_group_idx: 0`, `top_window_group_idx: 13`, Inkwisp actors at `ui_index: 29..32` (`addTopChrome`). |
| Continuous `12.76 s` simulated Copilot hold w/ `~5.4 s` midway pauses & 26 repeats | `0` premature non-`listening` events; active `inkwisp-capture` and visible compact dock (`paint_container: 320x76`, `hit_target: 254x43..46`) + red LED (`red_accent_pixels: 112..113`) verified at `1.02 s` (speech), `4.02 s` (silence pause), `8.00 s` (low-noise pause), and `12.02 s` (speech again). |
| Release-only paste & post-paste retract to hidden idle | Pasted (`95` chars, exact clipboard match) only on release; green check (`green_accent_pixels: 408`); `last_session: {"session_id": 1, "outcome": "pasted", "recording_ms": 12742}`; retracted cleanly back to hidden idle (`visible: false`, `0x0`) in `664.9 ms`. |
| Ambient low noise (`edge_low_noise_3p0s.wav`) -> `no_speech_recognized` | Emitted `state: "error", detail: "no_speech_recognized"`, rendered compact crimson error dock + `No speech recognized` pill ([isolated_2x_dark_no_speech.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_no_speech.png)), `0` text pasted, clipboard sentinel untouched, `last_session: {"session_id": 2, "outcome": "no_speech_recognized", "recording_ms": 3130}`. |
| Digital silence (`edge_silence_1p5s.wav`) -> `microphone_silent` | Emitted `state: "error", detail: "microphone_silent"`, `0` text pasted, clipboard sentinel untouched, `last_session: {"session_id": 3, "outcome": "microphone_silent", "recording_ms": 1626}`. |
| Non-dock diagnostic subscriber (`spectrum_bins: 0`, `b36550c`) | Received `13` `state` events with strictly `0` `audio` events and `0` `deliver` events. |
| Hygiene & isolation | Clean `inkwisp shutdown` (`rc: 0`), `0` transcript leaks in logs, `0` temp audio files, `0` extension errors, host `dconf` untouched. |

**Cold isolated timing note (not a speed qualification)**: In this single cold isolated-cache regression run (`12.74 s` utterance), observed `release_to_paste_ms` was `10.382 s` (`10382.41 ms`, 5 ms GTK4 buffer poll) and `release_to_clipboard_verified_by_ms` was `10.394 s` (`10394.32 ms`, upper bound). Treat this figure strictly as a cold isolated functional-regression observation rather than a warm latency qualification.

### Isolated 2x Dark Visual Proof

- **Compact 6-panel bottom-center proof strip (1:1 raw crops)**: [qa/results/isolated_2x_dark_proof_strip.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_proof_strip.png)
- **Raw isolated full frames (`2880x1800`)**: [isolated_2x_dark_idle.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_idle.png), [isolated_2x_dark_hold_01s.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_hold_01s.png), [isolated_2x_dark_hold_04s.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_hold_04s.png), [isolated_2x_dark_hold_08s.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_hold_08s.png), [isolated_2x_dark_hold_12s.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_hold_12s.png), [isolated_2x_dark_pasted.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_pasted.png), and [isolated_2x_dark_no_speech.png](https://github.com/AdarshJ173/inkwisp/blob/d707b2b7a5c0575c5fbbb781ced360067b4dd502/qa/results/isolated_2x_dark_no_speech.png).

## Companion Isolated Verification Suites (Already Passed)

1. **`qa/test_runtime_daemon_e2e.py` — 14/14 PASS** (real `target/release/inkwisp` + `inkwisp-engine` ONNX CPU INT8 + fake PipeWire mic + isolated GNOME 51 clipboard): verified `0o700`/`0o600` socket, offline `transcribe-file` exact match, dock-absent `wl-copy` fallback, `cancel` clipboard preservation, `edge_silence_1p5s.wav` clean no-op, `idle_unload_s=3` worker unload (`engine_ready: true -> false`, `engine_rss_kb: null`) and transparent reload, graceful `shutdown`, broken-engine recovery, zero log leaks, zero temp audio files, host `dconf` untouched.
2. **`qa/test_extension_live_headless.py` — 14/14 PASS** (real `inkwisp-dock@inkwisp.app` in live headless GNOME Shell 51.2): verified `State: ACTIVE`, socket `subscribe`, editable `Gtk.TextView` `Ctrl+V`, `<Super><Alt>v` toggle, Wayland `Escape` cancel while client focused, `org.gnome.Ptyxis` `Ctrl+Shift+V` (0 plain `Ctrl+V`), non-editable `Gtk.Label` `copied_only` (0 keys), focus-drift `copied_focus_changed`, `Gtk.PasswordEntry` `is_sensitive: true` -> `cancelled_sensitive` hard-cancel (0 clipboard change, 0 keys), disable/re-enable clean reconnect, 0 shell errors, host `dconf` untouched.
3. **`qa/smoke_isolated_e2e.py --mode selfcheck` — 9/9 PASS**: verified isolated PipeWire zero-hardware enforcement, headless GNOME Shell 51 virtual monitor, simulated ASUS Copilot `125,42,193` evdev sequence, `<Super><Alt>v`, loopback mic capture, paste/terminal/readonly dummy targets, and host `dconf` invariance.

## Manual Physical-Hardware Verification Checklist (Pending User Post-Install)

Automated headless tests cannot validate kernel-to-physical-key debounce, physical microphone acoustics, or live user desktop ergonomics. The following checks remain for manual execution by the user on physical ASUS hardware after installation:

1. **Physical ASUS Copilot key (`125, 42, 193`)**: Confirm press-and-hold starts immediately and release finishes, double-tap latches and stops hands-free mode, single short tap and held key repeat do not emit noise or restart, and unrelated `Super`/`Shift` combinations work normally.
2. **Physical microphone & acoustics**: Confirm real room dictation accuracy, silence/ambient rejection, and GNOME top-bar mic indicator turning off immediately on release or `Escape` cancel.
3. **Live desktop applications**: Confirm paste behavior in real user apps (browser text field, editor, Ptyxis terminal `Ctrl+Shift+V`, and read-only window copy-only fallback) and verify post-install warm-up behavior once the user's persistent Vulkan shader cache is populated.
