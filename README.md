<p align="center">
  <img src="assets/icons/hicolor/scalable/apps/inkwisp.svg" alt="" width="88" height="88">
</p>
<h1 align="center">Inkwisp</h1>
<p align="center">Offline dictation for Linux. Keep your spellings when you switch models.</p>

If a recognizer writes “ink wisp” every time you say “Inkwisp”, teach the app
once. Record one sentence in **Voice check** and see what each model heard,
what the dictionary changed and how long recognition took. Nothing from the
test goes to the clipboard or a transcript history.

[![Inkwisp model library showing accuracy, speed and available downloads](assets/previews/window-models.png)](docs/model-scores.md)

[Dictation](assets/previews/window-dictation.png) ·
[Score details](assets/previews/window-benchmark.png) ·
[Voice check](assets/previews/window-voice-check.png) ·
[Dictionary](assets/previews/window-dictionary.png) ·
[Preferences](assets/previews/window-preferences.png) ·
[Recording indicator](assets/previews/window-indicator.png)

## Get started

Run the installer from this checkout as your normal user. For a small CPU
installation, start with [Telegram TinyASR](https://huggingface.co/TelegramMessenger/TinyASR).
The English, Russian and Ukrainian pack plus its shared voice detector is
33.7 MiB. No GPU or Python inference environment is needed.

```sh
./install.sh --backend tinyasr
inkwisp window
```

For a GPU installation, use [Cohere Transcribe 2 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
instead. Automatic builds try the available Vulkan and CUDA toolchains and
include the CPU fallback. The Rust executable also supports TinyASR.

```sh
./install.sh --backend native --device auto --variant q4_k_m
```

See [dependencies, explicit CUDA and upgrade instructions](docs/installation.md).
Upgrades keep the current configuration unless you pass `--reconfigure`.
A bare `./install.sh` retains the original ONNX CPU default. To remove the
app but keep your configuration and cached models, run `./uninstall.sh`.

## Use it

Open **Inkwisp** from desktop search or run `inkwisp window`. Login starts
only the service; reopening the launcher raises one window. Closing the
window leaves dictation available.

| Page | Shortcut | What you can do |
| --- | --- | --- |
| Dictation | Ctrl+1 | Start, finish or cancel. Check the microphone, model, shortcut and service. |
| Models | Ctrl+2 | Search 44 packs, download and verify weights, switch language or processor, compare scores, and remove inactive packs. |
| Voice check | Ctrl+3 | Test one or two installed models on one recording or WAV. Add the expected words to count errors before and after corrections. |
| Dictionary | Ctrl+4 | Add, edit, remove or undo a spelling rule. Longer whole-phrase matches win. |
| Preferences | Ctrl+5 | Choose the microphone, GNOME shortcuts and delivery, indicator, speech detection, recording limits, threads and idle unloading. |

**On GNOME Wayland**, hold the Copilot key and release to finish, or double-tap
to start hands-free dictation and double-tap again to stop. Super+Alt+V
toggles recording; Escape cancels it. The five-bar indicator is hidden by
default when idle. Hover during recording for elapsed time and controls.
After an extension upgrade, log out and back in once when convenient to load
version 3. The window works immediately.

**On other Linux desktops**, use the window or bind `inkwisp toggle` to a
desktop shortcut. For push-to-talk, bind `inkwisp start` on press and
`inkwisp stop` on release. Use `inkwisp cancel` to discard. Without the GNOME
bridge, delivery is clipboard-only via `wl-copy` on Wayland or `xclip`/`xsel`
on X11. GNOME is the end-to-end tested desktop, not a claim of parity on every
compositor.

## What the scores mean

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

## Privacy and delivery

- **Local processing:** model downloads are explicit and SHA-256 checked. Dictation and Voice check run offline. The window does not receive final dictation text from the daemon.
- **No built-in history:** microphone capture opens only for recording. The app does not archive recordings or transcripts. Saved dictionary entries are plain text in your settings. Other applications, including clipboard managers, may keep copies.
- **Focus checks:** GNOME can paste into the same confirmed editable field or terminal, never send Enter. Ambiguous or changed focus falls back to copy. Detected password fields or lock screens cancel. Other desktops cannot provide the same field-level guarantees.

## Development and evidence

- [Installation and updating](docs/installation.md) · [Architecture](docs/architecture.md) · [Focus and paste safety](docs/focus.md)
- [Why this design and how it compares](docs/linux-dictation.md) · [Isolated desktop QA](qa/README.md) · [Hardware and NPU audit](docs/acceleration.md)
- [TinyASR upstream](https://github.com/dkaraush/tinyasr) · [Pinned weights](engine/models/tinyasr.json) · [Native GGUF engine](native/README.md) · [Worker protocol](engine/PROTOCOL.md)

The [Telegram](https://huggingface.co/TelegramMessenger/TinyASR) and
[Cohere](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
model cards specify Apache-2.0. Other runtimes, exports and
[public speech fixtures](bench/corpus_spec.json) have their own terms.
The Voice check screenshot uses [LibriSpeech test-clean](https://www.openslr.org/12),
utterance 6930-75918-0000, CC BY 4.0.
