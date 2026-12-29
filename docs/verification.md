# Inkwisp Verification & Qualification Plan

This document tracks end-to-end desktop integration verification for Inkwisp on GNOME Shell 51 (Wayland) and PipeWire. Automated **synthetic/simulated verification** inside an isolated headless environment is explicitly separated from **physical-hardware verification** on a live user session.

## Isolated Test Environment Architecture

All automated QA runs under `qa/` execute inside a self-cleaning ephemeral sandbox (`/tmp/inkwisp-qa-*`) with strict isolation invariants:

- **Display & Compositor**: `gnome-shell --headless --virtual-monitor 1280x720 --no-x11` on a private session `dbus-daemon` and private `WAYLAND_DISPLAY` socket (`GVFS_DISABLE_FUSE=1`, FUSE unmount on teardown).
- **Settings Isolation**: Private `XDG_CONFIG_HOME` / `XDG_DATA_HOME` / `XDG_STATE_HOME` / `XDG_CACHE_HOME` and private `dconf`. Every run asserts host `~/.config/dconf/user` is unchanged.
- **Accessibility Isolation**: Private AT-SPI bus and `/usr/lib/at-spi2-registryd` so GTK4 editable, read-only, terminal, and password target windows report real accessibility states without touching host AT-SPI.
- **Audio Isolation**: Private `pipewire` + `wireplumber` (with `monitor.alsa`, `monitor.bluez`, `monitor.v4l2`, `monitor.libcamera`, and hardware audio/bluetooth/video disabled) + `pipewire-pulse` + `libpipewire-module-loopback` exposing only `inkwisp_fake_mic` (default source) and `inkwisp_mic_feeder` (sink). Every run asserts zero physical audio hardware sources exist.
- **Input Isolation**: Synthetic key events are injected strictly into the headless compositor via `org.gnome.Mutter.RemoteDesktop` on the private D-Bus. `/dev/uinput`, `dotool`, and `ydotool` are never used in automated QA.

## Publicly Licensed Test Audio

- **Speech sample**: LibriSpeech ASR Corpus `test-clean` utterance `6930-75918-0000` (`ls_clean_00.wav`, 16 kHz mono `pcm_s16le`, 3.505 s, reference transcript: `CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS`), prepared via `python3 bench/prepare_corpus.py`.
- **Attribution & License**: Openslr LibriSpeech ASR Corpus (`openslr/librispeech_asr`), CC BY 4.0 ([OpenSLR 12](https://www.openslr.org/12), [Hugging Face dataset](https://huggingface.co/datasets/openslr/librispeech_asr)).
- **Edge clips**: `edge_silence_1p5s.wav` and `edge_low_noise_3p0s.wav` from the same reproducible corpus cache.

## Automated Synthetic Qualification Matrix (Headless Isolated)

All shortcut tests below use simulated evdev sequences (`125, 42, 193` = `KEY_LEFTMETA`, `KEY_LEFTSHIFT`, `KEY_F23` in verified ASUS kernel order, plus `<Super><Alt>v` fallback) via `org.gnome.Mutter.RemoteDesktop`.

| Area | Scenario | Input Type | Status |
| --- | --- | --- | --- |
| Harness Isolation | Zero physical audio hardware, isolated headless GNOME Shell 51, host `dconf` untouched | Automated (isolated) | Verified (self-check) |
| Shortcut (Simulated) | ASUS Copilot press & hold (`125, 42, 193`) + repeat + release (`193, 42, 125`) | Simulated evdev | Pending real app components (harness verified) |
| Shortcut (Simulated) | ASUS Copilot double-tap hands-free start / double-tap stop | Simulated evdev | Pending real app components |
| Shortcut (Simulated) | Single short tap & key repeat suppression (no noise / no restart) + unrelated keys not swallowed | Simulated evdev | Pending real app components |
| Shortcut (Simulated) | Fallback `<Super><Alt>v` & `Escape` cancel | Simulated evdev | Pending real app components (harness verified) |
| Speech E2E | Fake PipeWire mic speech (`ls_clean_00.wav`) -> real ONNX engine -> clipboard + GTK4 editable paste | Automated (isolated) | Pending real app components |
| Target Safety | Terminal target (`org.gnome.Ptyxis`) receives `Ctrl+Shift+V` (not plain `Ctrl+V`) | Automated (isolated) | Pending real app components (harness verified) |
| Target Safety | Non-editable / read-only / no target / focus-changed -> copy only, zero paste chord | Automated (isolated) | Pending real app components (harness verified) |
| Target Safety | Password/sensitive prompt (`Gtk.PasswordEntry`) & screen locked -> hard cancel (no clipboard, no paste) | Automated (isolated) | Pending real app components |
| Failure & Edge | Silence (`edge_silence_1p5s.wav`) -> clean empty/no-speech; audio/engine failure -> clean error recovery | Automated (isolated) | Pending real app components |
| Privacy | Zero active PipeWire/Pulse input streams when idle, cancelled, or post-delivery | Automated (isolated) | Pending real app components (harness verified) |
| Privacy | Model-off unload verification (worker exit / RSS & VRAM drop) + zero transcript/audio in logs or temp files | Automated (isolated) | Pending real app components |
| Lifecycle & Fallback | First-install (`install.sh`), extension enable/disable/re-enable, CLI control commands, dock-absent `wl-copy` fallback | Automated (isolated) | Pending real app components |

## Manual Physical-Hardware Verification Checklist (Separate from Simulation)

Automated headless tests cannot validate kernel-to-physical-key debounce, physical microphone acoustics, or live user desktop ergonomics. These checks must be executed manually by the user on physical hardware and recorded separately:

1. **Physical ASUS Copilot key**: Verify press-and-hold starts immediately and release finishes, double-tap toggles hands-free mode, single short tap and held key repeat do not emit noise or restart, and unrelated `Super`/`Shift` combinations work normally.
2. **Physical microphone & acoustics**: Verify real room dictation accuracy, silence handling, and hardware mic indicator turning off immediately when idle or cancelled.
3. **Live desktop applications**: Verify paste behavior across real user apps (browser text area, code editor, Ptyxis terminal `Ctrl+Shift+V`, and read-only window copy-only fallback).

## Latest Recorded Run

### 2026-12-29 — Isolated Harness Self-Check (`python3 qa/smoke_isolated_e2e.py --mode selfcheck`)

- **Result**: PASS (`9/9` checks passed, exit code `0`, `physical_hardware_verified: false`, `input_kind: simulated_evdev_remote_desktop`)
- **Verified**:
  - `pipewire_zero_hardware`: PASS (`inkwisp_fake_mic`, `inkwisp_mic_feeder.monitor` only; zero real hardware devices)
  - `headless_gnome_shell_51`: PASS (private `wayland-0` on isolated `dbus-daemon`)
  - `simulated_asus_copilot_125_42_193`: PASS (`press_codes: [133, 50, 201]`, `release_codes: [201, 50, 133]`)
  - `simulated_super_alt_v`: PASS (`Main.wm.addKeybinding` fired `(1,)`)
  - `synthetic_mic_capture_and_privacy`: PASS (`librispeech_cc_by_4_0` `ls_clean_00.wav`, `63119` frames, `peak=10318`, `rms=905.9`, `0` active PipeWire/Pulse input streams post-capture)
  - `editable_paste_and_clipboard`: PASS (`St.Clipboard` + GNOME 51 `Clutter.Seat.create_virtual_device` `Ctrl+V` pasted into focused GTK4 `Gtk.TextView` and matched isolated `wl-paste`)
  - `terminal_ctrl_shift_v`: PASS (`org.gnome.Ptyxis` target pasted via `Ctrl+Shift+V`, `received_plain_ctrl_v: false`)
  - `readonly_copy_only_no_shortcuts`: PASS (clipboard matched, `0` unexpected key events on non-editable window)
  - `host_dconf_untouched`: PASS (host `~/.config/dconf/user` unchanged)
- **Next**: Execute real GNOME Shell 51 extension (`inkwisp-dock@inkwisp.app`) + real `inkwisp-engine` + real `inkwisp` Rust daemon E2E (`--mode app`) as components complete integration.
