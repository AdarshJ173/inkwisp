# Inkwisp for Linux

Install **as your regular user**. The archive contains the compiled Rust
app, built-in TinyASR worker, native CPU/Vulkan worker, GTK window and
GNOME extension. It does not contain recordings, models or a Python venv.

You need a recent glibc Linux, PipeWire, GJS, GTK 4.10+, libadwaita 1.5+,
GLib tools and Python 3.11+ for installation. Use wl-clipboard on Wayland
or xclip on X11. The optional native worker also needs libstdc++ 13.2+,
OpenSSL 3 and a Vulkan loader.

```sh
./install.sh
~/.local/bin/inkwisp window
```

This downloads the verified TinyASR English, Russian and Ukrainian pack
and a shared speech detector (33.7 MiB). For offline installation use
`./install.sh --skip-model-download` and get a pack from Models later.
Use **Models** to download a different pack or choose a CPU or Vulkan GPU.
On GNOME Wayland, a new extension may require a fresh login.

Remove with `./uninstall.sh` from this directory. It leaves models and
settings in place. For a new architecture, alternative worker, supported
desktops or troubleshooting see the [installation guide](https://github.com/AdarshJ173/inkwisp/blob/main/docs/installation.md).
