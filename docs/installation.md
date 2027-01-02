# Installing, Updating, and Removing Inkwisp

## Install a release

Pick one [download](https://adarshj173.github.io/inkwisp/#download) or use the
[GitHub release](https://github.com/AdarshJ173/inkwisp/releases/latest).
`uname -m` gives your architecture: `x86_64` is also called `amd64`, and
`aarch64` is also called `arm64`. Use one installation method at a time.
The examples below assume an x86-64 computer and a terminal in the download
directory. For ARM, use the corresponding file and directory names.

| System | Install 0.1.0 |
| --- | --- |
| Flatpak | `flatpak install --user ./Inkwisp-0.1.0-x86_64.flatpak` |
| Ubuntu 24.04+, Debian 13+, Mint 22+ | `sudo apt install ./inkwisp_0.1.0-1_amd64.deb` |
| Fedora | `sudo dnf install ./inkwisp-0.1.0-1.x86_64.rpm` |
| openSUSE Tumbleweed | `sudo zypper install ./inkwisp-0.1.0-1.x86_64.rpm` |
| Arch, CachyOS, EndeavourOS | `sudo pacman -U ./inkwisp-0.1.0-1-x86_64.pkg.tar.zst` |
| AppImage | `chmod +x Inkwisp-0.1.0-x86_64.AppImage` then `./Inkwisp-0.1.0-x86_64.AppImage` |
| Per-user archive | `tar -xzf inkwisp-0.1.0-linux-x86_64.tar.gz` then `./inkwisp-0.1.0-linux-x86_64/install.sh` |

The packages are not signed. Download `SHA256SUMS` from the same release,
place it next to the file and run `sha256sum -c SHA256SUMS --ignore-missing`
before installing. Look for your filename followed by `OK`. Checksums detect
corruption, not a compromised publisher. Do not turn off repository signature
checks. If local packages are blocked, use a permitted format instead.

Open **Inkwisp** from the launcher or run `inkwisp window` (Flatpak:
`flatpak run app.inkwisp.Inkwisp`). In **Models**, download a pack and
select **Use model**. The small English, Russian and Ukrainian TinyASR pack
works on CPU. Use **Dictation** to start the service if needed, then click
the microphone to start and finish. Paste from the clipboard with Ctrl+V.
The per-user installer downloads that first pack unless given
`--skip-model-download`. Other packages never install models as root.

- **Flatpak** brings its own GNOME 50 runtime from Flathub if needed. It
  uses the host PipeWire socket, Wayland or X11, graphics drivers, network
  for model downloads, and desktop lock notifications. It has a separate
  model cache and settings, not home-directory or host command access.
  It supports clipboard delivery, not the host GNOME extension. The app
  bundle is a direct download, not a Flathub listing.
- **Native packages** target recent glibc 2.39+ systems, GJS, GTK 4.10+,
  libadwaita 1.5+ and PipeWire. They install a desktop launcher and a
  systemd user unit, but never enable services on behalf of other users.
  After choosing a model, run `systemctl --user enable --now inkwisp.service`
  for login startup. On GNOME Shell 48 through 51 enable **Inkwisp Dock**
  in Extensions for shortcuts and focus-checked paste. A new login may
  be necessary before the extension is listed.
- **AppImage and the per-user archive** need the same host libraries, plus
  wl-clipboard on Wayland or xclip on X11, a Vulkan loader, OpenSSL 3 and
  libstdc++ 13.2+. The archive installer needs Bash, GLib tools and Python
  3.11+. The AppImage is not a complete GTK runtime. If FUSE is unavailable,
  try `./Inkwisp-0.1.0-x86_64.AppImage --appimage-extract-and-run`.
- **Models**: prebuilt releases include TinyASR and native CPU/Vulkan
  recognition. CUDA and ONNX require the source options below. Model
  downloads are separate and subject to their own [terms](../THIRD_PARTY.md).
- **Other systems**: use the Flatpak where supported, or build from source
  with your distribution's toolchain. Not every compositor, distro or
  CPU has been tested. There are no 32-bit binaries.

To update, install the newer release using the same method. To remove a
system package use your package manager. For Flatpak use
`flatpak uninstall --user app.inkwisp.Inkwisp`; for the AppImage remove
the file after stopping the app. Only use the project uninstaller for an
archive or a source installation.

## Build from source

The source installer below runs as your normal user and does not use
`sudo`. Unlike a native package, it only changes your own profile.

### Prerequisites

- Linux with PipeWire. GNOME Shell on Wayland adds the native indicator, shortcut and focus-checked paste. Without it the window and CLI can copy using `wl-copy` on Wayland or `xclip`/`xsel` on X11.
- Non-root user account.
- Build and runtime tools: recent `cargo`/`rustc`, `pkg-config`, a C toolchain, libclang, PipeWire development files, `glib-compile-schemas`, standard Python 3.11+ for the installer, and a running PipeWire session with WirePlumber.
  - Window: GJS, GTK 4.10+ and libadwaita 1.5+ with introspection data. GNOME Shell is not a dependency of the window. `pw-dump` lists available inputs.
  - TinyASR: built into the Rust binary; no Python environment or separate inference binary.
  - Native GGUF: `cmake`, `ninja` (or `make`), C++17 compiler and `curl`. For Vulkan, add the headers/loader and shader tools. For CUDA, add the NVIDIA driver and toolkit with `nvcc`. See [native worker build](../native/README.md).
  - ONNX backend: `python3` (3.11–3.13) or `uv`.
- Allow space for build caches in addition to the models. The default TinyASR pack with shared detector is 33.7 MiB. Native Q4 is 319.2 MiB, native Q8 is 503.3 MiB. ONNX adds a separate Python environment.

### Quick install (fish and Bash)

Run the same single command from either `fish` or `bash`.

Small CPU install with Telegram TinyASR (English, Russian and Ukrainian):

```sh
./install.sh --backend tinyasr
```

For machines with both Vulkan and CUDA development tools, build the available
backends together. Open **Models → Configure → Processor** to choose NVIDIA
CUDA explicitly if desired. Automatic selection prefers a discrete Vulkan GPU.

```sh
./install.sh --backend native --device auto --variant q4_k_m
```

Explicit CUDA build for NVIDIA (does not build Vulkan support):

```sh
./install.sh --backend native --device cuda --variant q4_k_m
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
   - `--backend tinyasr`: runs the Rust executable itself as a persistent CPU worker.
   - `--backend native`: builds the standalone `inkwisp-native-engine` binary into `~/.local/share/inkwisp/bin/inkwisp-native-engine` and links `~/.local/bin/inkwisp-native-engine` (no Python venv).
   - `--backend onnx`: creates an isolated per-user Python venv in `~/.local/share/inkwisp/venv` and links `~/.local/bin/inkwisp-engine`.
3. Explicitly downloads and SHA-256 verifies the matching offline speech model into `~/.cache/inkwisp/models` (runtime inference stays strictly offline via `HF_HUB_OFFLINE=1`).
4. Writes an initial `~/.config/inkwisp/config.toml` pairing the exact installed `backend`, `device`, and `quantization` (existing `config.toml` files are never overwritten unless `--reconfigure` is passed).
5. Installs the standalone GTK modules and bundled score tables. If the native worker is present, records supported processors and total memory once. Installs the desktop launcher (`app.inkwisp.Inkwisp.desktop`) and icons.
6. When GNOME Shell is available, installs the optional extension (`inkwisp-dock@inkwisp.app`), including its preferences and compiled GSettings schema.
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

## Open the window and install another model

Search for **Inkwisp** or run `inkwisp window`. In **Models**, search for a
language or processor. **Download** installs files; **Use** switches models
only after validation. **Setup** means the corresponding native or ONNX
worker must be installed first. To add it without changing your current
model, rerun the installer for that backend without `--reconfigure`. Adding
another backend keeps an existing worker of a different type. Rebuilding
the native worker replaces the previous native build, so keep any required
GPU backend enabled.

For example, to fetch the Tamil, Telugu, Kannada and Malayalam pack without
activating it, use the GUI or the equivalent commands:

```sh
inkwisp models download tinyasr-ta-te-kn-ml
inkwisp models verify tinyasr-ta-te-kn-ml
```

The first TinyASR pack also downloads a shared speech detector. Inactive
packs can be removed without removing files shared with another pack. To
inspect the offline inventory run `inkwisp models list`. Scores and their
limitations are described in [Model scores](model-scores.md).

## Controls and GNOME Wayland Reload Note

Primary control uses the physical Copilot key:

- **Press and hold** to start listening immediately; **release** to finish and deliver (paste runs only on release).
- **Double-tap** to start continuous hands-free dictation; **double-tap** again to finish and deliver.
- Single short taps and key repeat are ignored so no noise or accidental shortcuts are sent.
- The five-bar tab stays hidden by default while idle. In Preferences, choose the resting tab, active monitor, reduced motion and whether to show the timer on hover, while active or not at all.
- Final transcriptions are always copied to the clipboard and pasted only when the original focused editable target is verified (otherwise copy-only).
- `Super+Alt+V` remains available as an optional keyboard shortcut in Preferences.

On GNOME Shell 51 (Wayland), GNOME Shell scans `~/.local/share/gnome-shell/extensions/` only when a session starts, and Wayland sessions cannot restart GNOME Shell in place. On a clean first install (or after updating an already-loaded extension):

- `./install.sh` compiles the extension schema and safely adds `inkwisp-dock@inkwisp.app` to `org.gnome.shell enabled-extensions` without touching other extensions or safety settings.
- No logout or shell restart is triggered automatically. Verify which extension version GNOME Shell actually has loaded:

```sh
gnome-extensions info inkwisp-dock@inkwisp.app | rg 'Version:|State:'
```

Expected output for the timer is `Version: 3` and `State: ACTIVE`. An older
loaded version can still connect to the current daemon. Save your work and
log out and back in once after an extension upgrade. The standalone window
does not need a logout.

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

Finish any active dictation first. Use your original backend flags to update
the same worker; the bare command targets ONNX. Updates replace the executable,
refresh the window, extension and worker, restart the service and keep your
settings. Pass `--reconfigure` to change the active backend, device or
quantization during installation. For installed models you can instead use
the window, which tests a new worker before replacing the working one.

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
- On-demand window and score tables: `$XDG_DATA_HOME/inkwisp/desktop/`
- App launcher & icons: `$XDG_DATA_HOME/applications/app.inkwisp.Inkwisp.desktop`, `$XDG_DATA_HOME/icons/hicolor/{scalable,symbolic}/apps/inkwisp*.svg`
- User configuration: `$XDG_CONFIG_HOME/inkwisp/config.toml` (`~/.config/inkwisp/config.toml`)
- Background startup: `$XDG_CONFIG_HOME/systemd/user/inkwisp.service` (or `$XDG_CONFIG_HOME/autostart/inkwisp.desktop` fallback)
- Verified offline speech models: `$XDG_CACHE_HOME/inkwisp/models/` (`~/.cache/inkwisp/models/`)
- Runtime IPC socket: `$XDG_RUNTIME_DIR/inkwisp/control.sock`

## Isolated Testing

Run the isolated packaging smoke test (uses temporary `HOME` and `XDG_*` directories and never touches live user settings):

```sh
./packaging/test_isolated.sh
```
