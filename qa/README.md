# Inkwisp Isolated Desktop QA (`qa/`)

End-to-end automated qualification harness for Inkwisp on GNOME Shell 51 / Wayland + PipeWire.

## Isolation & Safety Guarantees

- **Zero live desktop impact**: Runs inside `env -i` with ephemeral `/tmp/inkwisp-qa-*` `HOME`, `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`, private session `dbus-daemon`, optional private AT-SPI bus, and headless `gnome-shell --headless --virtual-monitor 1280x720 --no-x11`.
- **Zero live input or `/dev/uinput`**: Synthetic key events are injected strictly into the headless GNOME Shell via `org.gnome.Mutter.RemoteDesktop` on the private session D-Bus. `/dev/uinput`, `dotool`, and `ydotool` are never used.
- **Zero physical microphone access**: Starts an isolated `pipewire` + `wireplumber` (with ALSA, BlueZ, V4L2, libcamera, and hardware profiles explicitly disabled) + `pipewire-pulse` exposing only a virtual loopback microphone (`inkwisp_fake_mic` fed by `inkwisp_mic_feeder`).
- **Zero host config mutation**: Asserts that host `~/.config/dconf/user` is unchanged before and after every run.
- **Isolated screenshots only**: Optional `--screenshots-dir` installs an ephemeral QA-only `Shell.Screenshot` helper strictly inside `/tmp/inkwisp-qa-*/data/gnome-shell/extensions/` and refuses capture unless the private temp D-Bus and Wayland sockets are active.

## Usage

```bash
# Definitive isolated app E2E (real daemon + native RTX Vulkan Q4_K_M worker + GNOME 51 extension)
python3 qa/smoke_isolated_e2e.py \
  --mode app \
  --backend native \
  --engine-bin "$HOME/.local/share/inkwisp/bin/inkwisp-native-engine" \
  --device vulkan:dgpu \
  --quantization q4_k_m \
  --runs 5 \
  --screenshots-dir qa/results \
  --save-json qa/results/final_app_e2e_native_vulkan_q4_k_m.json

# Daemon + ASR runtime suite (transcribe-file, idle unload/reload, wl-copy fallback)
python3 qa/test_runtime_daemon_e2e.py

# Live headless GNOME Shell 51 extension suite (focus/password/drift/Escape/disable-reenable)
python3 qa/test_extension_live_headless.py

# Isolated harness self-check only
python3 qa/smoke_isolated_e2e.py --mode selfcheck
```

## Public Speech Fixtures

E2E speech tests use CC BY 4.0 LibriSpeech `test-clean` clips (`ls_clean_00.wav`, `ls_clean_01.wav`, `edge_silence_1p5s.wav`, `edge_low_noise_3p0s.wav`) from [OpenSLR 12](https://www.openslr.org/12) / [Hugging Face](https://huggingface.co/datasets/openslr/librispeech_asr), prepared via:

```bash
python3 bench/prepare_corpus.py
```

Override paths via `INKWISP_BENCH_CORPUS_DIR`, `--wav`, or `--long-wav`.

## Recorded Artifacts (`qa/results/`)

- `qa/results/final_app_e2e_native_vulkan_q4_k_m.json`: Sanitized final-gate JSON report (`17/17` checks passing on native RTX 4050 Vulkan `q4_k_m`, `en`, `clean`).
- `qa/results/isolated_dock_listening.png`: Isolated headless GNOME Shell 51.2 virtual monitor during active simulated Copilot dictation (live dock waveform + GNOME mic indicator).
- `qa/results/isolated_dock_pasted.png`: Isolated headless GNOME Shell 51.2 virtual monitor immediately after release (pasted sentence + green dock confirmation + mic indicator cleared).

## Simulation vs Physical Hardware

Automated runs under `qa/` inject synthetic evdev keycodes (`125, 42, 193` = `KEY_LEFTMETA`, `KEY_LEFTSHIFT`, `KEY_F23`) into the isolated headless compositor. Physical ASUS Copilot key behavior, real microphone acoustics, and live user desktop checks are tracked separately in `docs/verification.md`.
