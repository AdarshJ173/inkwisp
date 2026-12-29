# Inkwisp Isolated Desktop QA (`qa/`)

End-to-end automated qualification harness for Inkwisp on GNOME Shell 51 / Wayland + PipeWire.

## Isolation & Safety Guarantees

- **Zero live desktop impact**: Runs inside `env -i` with ephemeral `/tmp/inkwisp-qa-*` `HOME`, `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`, private session `dbus-daemon`, private AT-SPI `dbus-daemon` + `at-spi2-registryd`, and headless `gnome-shell --headless --virtual-monitor 1280x720 --no-x11`.
- **Zero live input or `/dev/uinput`**: Synthetic key events are injected strictly into the headless GNOME Shell via `org.gnome.Mutter.RemoteDesktop` on the private session D-Bus. `/dev/uinput`, `dotool`, and `ydotool` are never used.
- **Zero physical microphone access**: Starts an isolated `pipewire` + `wireplumber` (with ALSA, BlueZ, V4L2, libcamera, and hardware profiles explicitly disabled) + `pipewire-pulse` exposing only a virtual loopback microphone (`inkwisp_fake_mic` fed by `inkwisp_mic_feeder`).
- **Zero host config mutation**: Asserts that host `~/.config/dconf/user` is unchanged before and after every run.

## Usage

```bash
# Auto mode: runs real release E2E when binary + extension exist, else harness selfcheck
python3 qa/smoke_isolated_e2e.py

# Explicitly run isolated harness self-check
python3 qa/smoke_isolated_e2e.py --mode selfcheck

# Explicitly run real Inkwisp release E2E (requires built binary + GNOME 51 extension)
python3 qa/smoke_isolated_e2e.py --mode app --bin target/release/inkwisp
```

## Public Speech Sample

E2E speech tests use the CC BY 4.0 LibriSpeech `test-clean` utterance `ls_clean_00.wav` prepared via:

```bash
python3 bench/prepare_corpus.py
```

Override its location with `INKWISP_BENCH_CORPUS_DIR` or `--wav <path>`.

## Simulation vs Physical Hardware

Automated runs under `qa/` inject synthetic evdev keycodes (`125, 42, 193` = `KEY_LEFTMETA`, `KEY_LEFTSHIFT`, `KEY_F23`) into the isolated headless compositor. Physical ASUS Copilot key behavior, real microphone acoustics, and live user desktop checks are tracked separately in `docs/verification.md`.
