# Installing, Updating, and Removing Inkwisp

Inkwisp installs strictly per-user with no `sudo`, no system-wide modifications, and no interference with existing desktop shortcuts, user services, autostart entries, or other GNOME Shell extensions.

## Prerequisites

- Linux desktop session (GNOME Shell 48–51 on Wayland recommended for the native bottom dock; CLI fallback works on other Wayland sessions).
- Non-root user account.
- Build and runtime tools: `cargo`/`rustc`, `python3` (or `uv`), `glib-compile-schemas`, and PipeWire (`pipewire` / `wireplumber`).
- Free disk space: ~1.5 GB for the default CPU INT8 speech model and private Python worker environment (~2.5 GB with optional CUDA FP16 weights).

## Quick Install (Fish and Bash)

Run the same single command from either `fish` or `bash`:

```sh
./install.sh
```

What `./install.sh` does:

1. Builds the native `inkwisp` Rust binary (`cargo build --release --locked`) and installs it atomically to `~/.local/bin/inkwisp`.
2. Creates an isolated per-user Python engine environment in `~/.local/share/inkwisp/venv` and links `~/.local/bin/inkwisp-engine`.
3. Explicitly downloads and SHA-256 verifies the offline speech model into `~/.cache/inkwisp/models` (runtime inference stays strictly offline via `HF_HUB_OFFLINE=1`).
4. Installs the native GNOME Shell extension (`inkwisp-dock@inkwisp.app`), including `prefs.js`, all integration modules, and compiled GSettings schemas.
5. Installs the app icons and an on-demand Preferences launcher (`app.inkwisp.Inkwisp.desktop`, never autostarted and opens no window at login).
6. Installs fish and bash shell completions if supported by the installed `inkwisp` binary.
7. Installs and enables the per-user background service `~/.config/systemd/user/inkwisp.service` (or falls back to `~/.config/autostart/inkwisp.desktop` if `systemd --user` is unavailable). The microphone is never opened at rest.

### Common Install Options

```sh
./install.sh --skip-model-download   # Skip downloading weights (offline/CI)
./install.sh --variant fp16 --cuda   # Optional CUDA FP16 model and GPU runtime
./install.sh --prefix "$HOME/.local" # Custom binary prefix (also INKWISP_PREFIX)
./install.sh --no-enable             # Stage files without enabling service or GNOME extension
./install.sh --skip-systemd          # Skip systemd/autostart setup (e.g. headless QA)
./install.sh --no-gnome-extension    # Install daemon and CLI without GNOME Shell extension
./install.sh --dry-run               # Preview planned actions without writing files
```

## Controls and First-Install GNOME Wayland Note

Primary control uses the physical Copilot key:

- **Press and hold** to start listening immediately; **release** to finish.
- **Double-tap** to start continuous hands-free dictation; **double-tap** again to finish.
- Single short taps and key repeat are ignored so no noise or accidental shortcuts are sent.
- Final transcriptions are always copied to the clipboard and pasted only when the original focused editable target is verified (otherwise copy-only).
- `Super+Alt+V` remains available as an optional keyboard shortcut in Preferences.

On GNOME Shell 51 (Wayland), GNOME Shell scans `~/.local/share/gnome-shell/extensions/` only when a session starts, and Wayland sessions cannot restart GNOME Shell in place. On a clean first install:

- `./install.sh` compiles the extension schema and safely adds `inkwisp-dock@inkwisp.app` to `org.gnome.shell enabled-extensions` without touching other extensions or safety settings.
- No logout or shell restart is triggered automatically. Log out and back in once for the dock and native shortcuts to activate automatically.
- Until that login, the daemon and CLI work immediately:

```sh
inkwisp status
inkwisp doctor
inkwisp toggle
```

## Updating

Re-run `./install.sh` from an updated checkout:

```sh
./install.sh
```

Updates atomically replace the binary, sync the private engine environment, recompile the GNOME extension bundle and schema, restart `inkwisp.service` if active, and preserve `~/.config/inkwisp/config.toml` and cached models untouched. On Wayland, GNOME Shell keeps already-loaded extension JavaScript in memory until your next login.

## Uninstalling

Remove Inkwisp while keeping cached speech models (`~490 MB`) and `~/.config/inkwisp/config.toml`:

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

- Binaries: `~/.local/bin/inkwisp`, `~/.local/bin/inkwisp-engine`
- Private engine environment & manifest: `$XDG_DATA_HOME/inkwisp/` (`~/.local/share/inkwisp/`)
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
