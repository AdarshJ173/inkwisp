<p align="center">
  <a href="https://adarshj173.github.io/inkwisp/">
    <img src="site/assets/cover.jpg" alt="Inkwisp: offline dictation for Linux" width="100%">
  </a>
</p>

<p align="center">
  <a href="https://adarshj173.github.io/inkwisp/#download"><strong>Download for Linux</strong></a>
  &nbsp; · &nbsp; <a href="docs/installation.md">Install</a>
  &nbsp; · &nbsp; <a href="docs/model-scores.md">Benchmarks</a>
  &nbsp; · &nbsp; <a href="CONTRIBUTING.md">Contribute</a>
  &nbsp; · &nbsp; <a href="LICENSE">MIT</a>
</p>

## Offline dictation for Linux

If a speech model writes “ink wisp” when you say “Inkwisp”, teach it the
spelling once. **The dictionary belongs to you, not the model.** Change
recognizers and the correction still works. In Voice check, say one sentence
and compare what two models heard, what the dictionary fixed and how long
each took. Nothing from that test goes to your clipboard.

<p align="center">
  <a href="assets/previews/window-models.png"><img src="site/assets/models.webp" width="49%" alt="Models, with local speed and language accuracy estimates"></a>
  <a href="assets/previews/window-voice-check.png"><img src="site/assets/voice-check.webp" width="49%" alt="Voice check comparing two models on the same recording"></a>
</p>
<p align="center">
  <a href="https://adarshj173.github.io/inkwisp/#preview">Explore all five windows</a>
  &nbsp; · &nbsp; <a href="assets/previews/window-indicator.png">Recording indicator</a>
  &nbsp; · &nbsp; <a href="assets/previews/window-benchmark.png">Score details</a>
</p>

## Install

**[Choose your Linux download](https://adarshj173.github.io/inkwisp/#download)** for x86-64 or ARM64.
The [first release](https://github.com/AdarshJ173/inkwisp/releases/tag/v0.1.0)
includes CPU and Vulkan workers. No compiler or Python inference environment
is needed.

| Pick | When to use it |
| --- | --- |
| Flatpak | You want clipboard dictation with the GTK libraries supplied by a shared runtime. |
| DEB, RPM or Arch package | You want a desktop launcher, a user service and optional GNOME integration on a recent distribution. |
| AppImage | You already have GJS, GTK, libadwaita and PipeWire and prefer one executable. |
| Per-user archive | You want to install without root and start with the small TinyASR pack. |

Run `uname -m` if you are unsure of your processor. Check the
[requirements and checksums](docs/installation.md#install-a-release)
before installing. The packages are unsigned.

1. Open **Inkwisp** and go to **Models**. Pick a language, download the pack
   and select **Use model**. Telegram TinyASR for English, Russian and
   Ukrainian takes 33.7 MiB with its speech detector and runs on the CPU.
2. In **Dictation**, start the service if prompted. Click the microphone
   once to start and again to finish. Paste the result with Ctrl+V.
3. Use **Voice check** to compare models or **Dictionary** to correct a
   name. Ctrl+1 through Ctrl+5 switch pages. **Preferences** controls the
   microphone, shortcuts, delivery, recording limits and idle unloading.

<details>
<summary>GNOME, Wayland, X11 and shortcuts</summary>

On GNOME Shell 48 to 51, enable **Inkwisp Dock** in Extensions. A new login
may be needed after installation. Hold the Copilot key to talk, double-tap
for hands-free dictation, or toggle with Super+Alt+V. Escape cancels.
Focus-checked paste requires the GNOME bridge. A changed target falls back
to copy. Detected password fields and lock screens cancel delivery.

On other desktops, bind `inkwisp toggle` in your desktop settings. For
push-to-talk, bind `inkwisp start` on press and `inkwisp stop` on release.
Use `inkwisp cancel` to discard. Clipboard delivery uses wl-copy on Wayland
or xclip/xsel on X11. The Flatpak keeps its own settings and models and does
not install or control the host extension.

</details>

<details>
<summary>Build from source, including CUDA and ONNX</summary>

Install the [build dependencies](docs/installation.md#build-from-source).
From a checkout, run as your normal user:

```sh
./install.sh --backend tinyasr
~/.local/bin/inkwisp window
```

For [Cohere Transcribe 2 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
with the available Vulkan or CUDA toolchains and a CPU fallback:

```sh
./install.sh --backend native --device auto --variant q4_k_m
```

The built-in TinyASR worker is available in both builds. A bare
`./install.sh` installs the optional ONNX CPU environment. Upgrades keep
your configuration unless you pass `--reconfigure`. See the
[installation guide](docs/installation.md) for updates and removal.

</details>

## What stays on your computer

Dictation runs locally after a model download. The microphone opens for
recording, not while idle. Inkwisp keeps no recording or transcript history.
Dictionary entries live in your settings as plain text. Other apps, including
clipboard managers, can retain copied text. See the [delivery rules](docs/focus.md).

## How fast is it?

Click either bar to see language coverage, the selected processor, median
and 95th-percentile timing, load time and worker RAM. **Accuracy** summarizes
[published language tests](https://dkaraush.github.io/tinyasr/benchmark.html);
it is not a prediction of your own error rate. **Speed** uses short, warm
file-to-text times. An `≈` marks a reference estimate. The app reads local
tables, not a continuous benchmark.

These are the January 2027 measurements on a Ryzen AI 9 365, Radeon 880M,
22.6 GiB RAM and GeForce RTX 4050 Laptop GPU. The English test corpus has
37 speech clips and 3 quiet controls. The short column is the median of
10 speech clips under four seconds, each run twice. Lower word error rate
(WER) is better.

| Model and processor | Accuracy / 100 | Speed / 100 | Short | English WER | Peak worker RAM |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cohere Nano Q4, RTX 4050 CUDA | 92.1 | 84 | 18.59 ms | 1.94% | 781 MiB |
| Cohere Nano Q8, RTX 4050 CUDA | 92.1 | 84 | 19.68 ms | 1.84% | 742 MiB |
| Cohere Nano Q4, RTX 4050 Vulkan | 92.1 | 80 | 24.80 ms | 1.94% | 368 MiB |
| TinyASR, CPU fastest | 89.5 | 79 | 26.33 ms | 4.54% | 114 MiB |
| TinyASR, CPU balanced | 89.5 | 75 | 33.19 ms | 4.43% | 116 MiB |
| Cohere Nano Q4, Radeon 880M Vulkan | 92.1 | 70 | 41.89 ms | 1.84% | 191 MiB |

For the complete path, five simulated key releases in an isolated GNOME 51.2
session took a median **57.52 ms** to appear in a GTK text field with CUDA Q4.
That includes stopping capture and delivering text. It is not a physical
keyboard measurement. Both CUDA and Vulkan passed all 17 checks.
See [all 14 profiles, formulas and caveats](docs/model-scores.md),
[1,120 timed samples](bench/results/window-profiles.csv) and
[the UI test results](qa/results/window-v3.json).

## Contribute

Read the [contributor guide](CONTRIBUTING.md) or [report a Linux compatibility issue](https://github.com/AdarshJ173/inkwisp/issues/new/choose).
You can run the core checks without a GPU or a microphone.

[Architecture](docs/architecture.md) · [Worker protocol](engine/PROTOCOL.md) ·
[GNOME tests](qa/README.md) · [Release builds](packaging/release/README.md) ·
[Security](SECURITY.md)

Inkwisp is [MIT licensed](LICENSE). [TinyASR](https://github.com/dkaraush/tinyasr),
the speech models, fonts, clipboard utilities and public speech samples keep
their [own licenses](THIRD_PARTY.md). The website and Voice check image use
[LibriSpeech](https://www.openslr.org/12) sample 6930-75918-0000 under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
