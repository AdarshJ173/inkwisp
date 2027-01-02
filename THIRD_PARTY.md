# Third-party materials

The [MIT license](LICENSE) covers Inkwisp's own code and documentation. It
does not relicense independent projects, fonts, voice recordings or model
weights. Inkwisp is not affiliated with Telegram or Cohere.

## Code

- [TinyASR](https://github.com/dkaraush/tinyasr), by dkaraush and contributors,
  is compiled from the Apache-2.0
  [Rust source distribution](https://crates.io/crates/fswtch-rs-tinyasr-src/0.20.0).
  The release includes third-party license notices. The exact Rust dependency
  graph is pinned in [Cargo.lock](Cargo.lock).
- The optional [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp)
  worker uses the MIT-licensed native engine, ggml, miniz and Silero VAD. See
  [the native manifest](native/manifest.json) for pinned revisions. Optional
  [onnx-asr](https://github.com/istupakov/onnx-asr) and
  [ONNX Runtime](https://github.com/microsoft/onnxruntime) are MIT licensed.
- GTK, libadwaita, GJS, PipeWire and desktop integration utilities are provided
  by the distribution or Flatpak runtime. They retain their upstream licenses.
- The AppImage contains the [Type 2 runtime](https://github.com/AppImage/type2-runtime)
  with its license and library notices. The Flatpak includes standalone
  [wl-copy](https://deb.debian.org/debian/pool/main/w/wl-clipboard/) and
  [xsel](https://deb.debian.org/debian/pool/main/x/xsel/) executables. Their
  copyright notices and license texts are in `/app/share/licenses`; the exact
  Debian sources and packaging files are in `/app/share/inkwisp/clipboard-source`.

## Models and data

Models download separately when requested. The
[Telegram TinyASR](https://huggingface.co/TelegramMessenger/TinyASR) and
[Cohere Transcribe 2 Nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
model cards specify Apache-2.0. See the [TinyASR manifest](engine/models/tinyasr.json),
[ONNX manifest](engine/models/manifest.json) and
[GGUF export](https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf).

Language scores derive from the [published multilingual ASR benchmark](https://dkaraush.github.io/tinyasr/benchmark.html).
The [public test corpus](bench/corpus_spec.json) credits [LibriSpeech](https://www.openslr.org/12)
and [Voice Arena Monsoon](https://huggingface.co/datasets/VoiceArena/MonsoonASR-Open-ASR-leaderboard-en-IN)
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), and the
[UK and Ireland dialects](https://www.openslr.org/83/) under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The Voice check screenshot contains the transcript of LibriSpeech test-clean
utterance 6930-75918-0000, from Vassil Panayotov, Guoguo Chen, Daniel Povey
and Sanjeev Khudanpur's corpus. The website plays an MP3 conversion of the
same recording with an animated transcription. No user recordings are
distributed. Newsreader and DM Sans are distributed under the SIL Open Font
License, with copies included alongside the website fonts.
