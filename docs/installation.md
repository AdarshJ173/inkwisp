# Installing, Updating, and Removing Inkwisp

Inkwisp installs strictly per-user with no `sudo`, no system-wide modifications, and no interference with existing desktop shortcuts, user services, autostart entries, or other GNOME Shell extensions.

## Prerequisites

- Linux desktop session (GNOME Shell 48–51 on Wayland recommended for the native bottom dock; CLI fallback works on other Wayland sessions).
- Non-root user account.
- Build and runtime tools: `cargo`/`rustc`, `glib-compile-schemas`, and PipeWire (`pipewire` / `wireplumber`).
  - Native Vulkan backend (recommended on Vulkan GPUs, no Python venv required): `cmake`, `ninja` (or `make`), C++17 compiler, Vulkan headers/loader, `glslc` (or `glslangValidator`), `curl`, and standard `python3`.
  - ONNX backend: `python3` (3.11–3.13) or `uv`.
- Free disk space: ~1 GB for native Vulkan GGUF (`q8_0` ~528 MB, `q4_k_m` ~335 MB), ~1.5 GB for ONNX CPU INT8, or ~2.5 GB for ONNX CUDA FP16.

## Quick Install (Fish and Bash)

Run the same single command from either `fish` or `bash`.

Native Vulkan backend (no Python venv required; fastest GPU inference):

```sh
./install.sh --backend native --device vulkan --variant q8_0
```

Compact native Vulkan quantization (`q4_k_m`, ~335 MB):

```sh
./install.sh --backend native --device vulkan --variant q4_k_m
```

Default ONNX CPU backend (`int8`):

```sh
./install.sh
```

What `./install.sh` does:

1. Builds the native `inkwisp` Rust binary (`cargo build --release --locked`) and installs it atomically to `~/.local/bin/inkwisp`.
2. Installs the selected ASR worker:
   - `--backend native`: builds the standalone `inkwisp-native-engine` binary into `~/.local/share/inkwisp/bin/inkwisp-native-engine` and links `~/.local/bin/inkwisp-native-engine` (no Python venv).
   - `--backend onnx`: creates an isolated per-user Python venv in `~/.local/share/inkwisp/venv` and links `~/.local/bin/inkwisp-engine`.
3. Explicitly downloads and SHA-256 verifies the matching offline speech model into `~/.cache/inkwisp/models` (runtime inference stays strictly offline via `HF_HUB_OFFLINE=1`).
4. Writes an initial `~/.config/inkwisp/config.toml` pairing the exact installed `backend`, `device`, and `quantization` (existing `config.toml` files are never overwritten unless `--reconfigure` is passed).
5. Installs the native GNOME Shell extension (`inkwisp-dock@inkwisp.app`), including `prefs.js`, Copilot/focus integration modules, and compiled GSettings schemas.
6. Installs the app icons and an on-demand Preferences launcher (`app.inkwisp.Inkwisp.desktop`, never autostarted and opens no window at login).
7. Installs fish and bash shell completions if supported by the installed `inkwisp` binary.
8. Installs and enables the per-user background service `~/.config/systemd/user/inkwisp.service` (or falls back to `~/.config/autostart/inkwisp.desktop` if `systemd --user` is unavailable). The microphone is never opened at rest.

### Common Install Options

```sh
./install.sh --backend native --device vulkan --variant q8_0     # Native Vulkan Q8_0 (no Python venv)
./install.sh --backend native --device vulkan:dgpu --variant q4_k_m # Discrete Vulkan GPU, compact Q4_K_M
./install.sh --backend onnx --cuda                               # ONNX CUDA GPU with FP16 weights
./install.sh --reconfigure                                       # Update [engine] in existing config.toml
./install.sh --skip-model-download                               # Skip downloading weights (offline/CI)
./install.sh --prefix "$HOME/.local"                             # Custom binary prefix (also INKWISP_PREFIX)
./install.sh --no-enable                                         # Stage files without enabling service or GNOME extension
./install.sh --skip-systemd                                      # Skip systemd/autostart setup (e.g. headless QA)
./install.sh --no-gnome-extension                                # Install daemon and CLI without GNOME Shell extension
./install.sh --dry-run                                           # Preview planned actions without writing files
```

## Controls and GNOME Wayland Reload Note

Primary control uses the physical Copilot key:

- **Press and hold** to start listening immediately; **release** to finish and deliver (paste runs only on release).
- **Double-tap** to start continuous hands-free dictation; **double-tap** again to finish and deliver.
- Single short taps and key repeat are ignored so no noise or accidental shortcuts are sent.
- While idle, the v2 slim bottom tab (five white bars when active) is hidden by default (`idle-visibility=hidden`, zero size and no click target until active; `subtle` remains optional in Preferences).
- Final transcriptions are always copied to the clipboard and pasted only when the original focused editable target is verified (otherwise copy-only).
- `Super+Alt+V` remains available as an optional keyboard shortcut in Preferences.

On GNOME Shell 51 (Wayland), GNOME Shell scans `~/.local/share/gnome-shell/extensions/` only when a session starts, and Wayland sessions cannot restart GNOME Shell in place. On a clean first install (or after updating an already-loaded extension):

- `./install.sh` compiles the extension schema and safely adds `inkwisp-dock@inkwisp.app` to `org.gnome.shell enabled-extensions` without touching other extensions or safety settings.
- No logout or shell restart is triggered automatically. Verify which extension version GNOME Shell actually has loaded:

```sh
gnome-extensions info inkwisp-dock@inkwisp.app | rg 'Version:|State:'
```

Expected output for the v2 slim bottom tab is `Version: 2` and `State: ACTIVE`. If it still reads `Version: 1` after an upgrade, save your work and log out and back in once so GNOME Shell loads the v2 UI and native shortcuts. Do not confuse `dock_connected: true` in `inkwisp status` with the fresh v2 UI, because an older in-memory v1 extension still reports `dock_connected: true` over IPC until re-login.

- Until that login, the daemon and CLI work immediately (including allowlisted, zero-transcript `last_session` diagnostics):

```sh
inkwisp status
inkwisp status --json | jq '.last_session'
inkwisp doctor
inkwisp toggle
```

## Updating

Re-run `./install.sh` from an updated checkout:

```sh
./install.sh
```

Updates atomically replace the binary, sync the selected engine worker, recompile the GNOME extension bundle and schema, restart `inkwisp.service` if active, and preserve `~/.config/inkwisp/config.toml` and cached models untouched. Pass `--reconfigure` when switching backends, devices, or quantizations so `[engine]` in `config.toml` updates to match the new installation while keeping all other settings intact. On Wayland, GNOME Shell keeps already-loaded extension JavaScript in memory until your next login; confirm `Version: 2` and `State: ACTIVE` with `gnome-extensions info inkwisp-dock@inkwisp.app | rg 'Version:|State:'` (if `Version: 1`, save work and log out and back in once).

## Uninstalling

Remove Inkwisp while keeping cached speech models and `~/.config/inkwisp/config.toml`:

```sh
./uninstall.sh
```

Also remove cached models:

```sh
./uninstall.sh --remove-models
```

Full removal including cached models, user configuration, state, and Inkwisp's GNOME extension dconf keys:

```sh
./uninstall.sh --purge
```

## Installed Paths (XDG)

- Binaries: `~/.local/bin/inkwisp` plus `~/.local/bin/inkwisp-native-engine` (native) or `~/.local/bin/inkwisp-engine` (ONNX)
- Private engine worker, venv (ONNX only), & manifest: `$XDG_DATA_HOME/inkwisp/` (`~/.local/share/inkwisp/`)
- GNOME Shell extension: `$XDG_DATA_HOME/gnome-shell/extensions/inkwisp-dock@inkwisp.app/`
- On-demand settings launcher & icons: `$XDG_DATA_HOME/applications/app.inkwisp.Inkwisp.desktop`, `$XDG_DATA_HOME/icons/hicolor/{scalable,symbolic}/apps/inkwisp*.svg`
- User configuration: `$XDG_CONFIG_HOME/inkwisp/config.toml` (`~/.config/inkwisp/config.toml`)
- Background startup: `$XDG_CONFIG_HOME/systemd/user/inkwisp.service` (or `$XDG_CONFIG_HOME/autostart/inkwisp.desktop` fallback)
- Verified offline speech models: `$XDG_CACHE_HOME/inkwisp/models/` (`~/.cache/inkwisp/models/`)
- Runtime IPC socket: `$XDG_RUNTIME_DIR/inkwisp/control.sock`

## Isolated Testing

Run the isolated packaging smoke test (uses temporary `HOME` and `XDG_*` directories and never touches live user settings):

```sh
./packaging/test_isolated.sh
```
