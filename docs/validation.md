# Inkwisp Validation Report

> **Current results:** [model and hardware scores](model-scores.md),
> [paired v3 app checks](../qa/results/window-v3.json) and
> [window tests](../qa/README.md). Native CUDA Q4 is the fastest short-clip
> profile in the January 2027 sweep. The report below records the earlier
> Vulkan deployment; its UI timer started later and should not be compared
> directly with the new release-to-paste figures.

Concise proof roll-up for Inkwisp (`inkwisp`, GNOME Shell extension `inkwisp-dock@inkwisp.app`) on GNOME Wayland 51.2. Selected local configuration: **`inkwisp-native-engine`** (`transcribe.cpp` v0.6.0, Cohere Transcribe 2.0 Nano GGUF `Q4_K_M`, English `clean` mode) on **`vulkan:dgpu`** (RTX 4050; explicit `--device vulkan:dgpu` fails fast, while `--device auto` falls back `vulkan:dgpu -> cuda -> vulkan:igpu -> cpu`). All figures below come from [AdarshJ173/inkwisp](https://github.com/AdarshJ173/inkwisp) artifacts.

## Host Hardware, CUDA Placement, and AMD NPU Verdict

Audited read-only without `sudo` on ASUS ProArt PX13 (CachyOS Linux `7.4.0-6-cachyos`, AMD Ryzen AI 9 365 10C/20T AVX-512 VNNI/BF16, 22.6 GiB RAM, AMD Radeon 880M iGPU Mesa RADV `26.3.3` Vulkan `1.4.363`, NVIDIA RTX 4050 Laptop GPU 6 GiB driver `620.85.02` CUDA `13.5` / Vulkan `1.4.357`, AMD XDNA2 NPU `/dev/accel/accel0` fw `1.1.2.64`; [docs/acceleration.md](https://github.com/AdarshJ173/inkwisp/blob/028137f2373e50d89c266c0cdee09d025b3ef24a/docs/acceleration.md), [docs/architecture.md](https://github.com/AdarshJ173/inkwisp/blob/05b34ad64e9dec227b9a830e6f16455fa57a693d/docs/architecture.md)):

- **CUDA placement**: Keep both encoder and decoder on GPU. Splitting ONNX (`CUDA` encoder + `CPU` FP16 decoder) leaves `90.1%` of single-clip decode time on CPU (`163.0 ms` vs `31.6 ms` CUDA), dropping 40-clip throughput from `59.4x` to `24.5x` RT at `2,848 MiB` RSS. Keep DSP/VAD (`1,154.5x` RT) and log-mel (`1.5-2.8 ms`) on CPU.
- **AMD XDNA2 NPU**: `kernel_only_blocked` non-root (`8 MiB` hard `RLIMIT_MEMLOCK` vs `64 MiB` kernel BO, missing ABI-matched XRT/VitisAI EP, unsupported ONNX ops); zero simulated NPU data is reported. Non-dGPU fallback uses Radeon 880M Vulkan iGPU or CPU.

## Native UI Previews (Isolated Headless GNOME Shell 51.2)

- **Dock wiring proof (mock waveform + real `Ctrl+V` paste)**: [inkwisp-dock-headless-gnome51.png](https://github.com/AdarshJ173/inkwisp/blob/d3df4d994c6e8cc349ddd870e61d25c2b87abe35/dock/previews/inkwisp-dock-headless-gnome51.png) ([capture_headless_gnome51_proof.py](https://github.com/AdarshJ173/inkwisp/blob/d3df4d994c6e8cc349ddd870e61d25c2b87abe35/dock/tests/capture_headless_gnome51_proof.py)).
- **Native GNOME Preferences window**: [inkwisp-preferences.png](https://github.com/AdarshJ173/inkwisp/blob/1107a62562bae294641822be4db7820cabd1eaf5/assets/previews/inkwisp-preferences.png) (`prefs.js` isolated GTK4/Adwaita capture).
- **Real native-worker isolated E2E dock states**: [isolated_dock_listening.png](https://github.com/AdarshJ173/inkwisp/blob/1257e9f2752ac07ccdb636b3ef408765867e9508/qa/results/isolated_dock_listening.png) and [isolated_dock_pasted.png](https://github.com/AdarshJ173/inkwisp/blob/1257e9f2752ac07ccdb636b3ef408765867e9508/qa/results/isolated_dock_pasted.png).

## File and Worker ASR Benchmarks (No Mic Capture or GUI Paste)

### Single-Clip Smoke (`ls_clean_00.wav`, 3.505 s LibriSpeech `test-clean`, CC BY 4.0, 0.0% WER)

- **Native `transcribe.cpp` v0.6.0 GGUF** ([native/SMOKE.md](https://github.com/AdarshJ173/inkwisp/blob/691da3f2b213100c45e61b593f89919f10fd245c/native/SMOKE.md)): RTX 4050 Vulkan `Q4_K_M` `24.2-25.3 ms` (`138-145x RT`), `Q8_0` `25.8-26.6 ms`, CUDA `Q8_0` `30.4-33.8 ms`, Radeon 880M Vulkan `Q8_0` `51.5-53.2 ms`, CPU 8T `Q8_0` `102.5-122.5 ms`.
- **Python ONNX** ([engine/SMOKE.md](https://github.com/AdarshJ173/inkwisp/blob/9d96bba585699d134a106e918481cda35d6c0018/engine/SMOKE.md)): RTX 4050 CUDA `FP16` `39.5 ms` (`88.8x RT`, `1,260 -> 0 MiB` VRAM on exit), Hybrid `189.8 ms`, CPU `INT8` 6T `227.1 ms`.

### Full 40-Clip Public Corpus (`inkwisp-public-asr-bench-v1`, 366.16 s, 926 Open-ASR Ref Words)

Synchronous request-response runs (`wall_ms >= infer_ms` verified on all 520 rows; [docs/benchmarks.md](https://github.com/AdarshJ173/inkwisp/blob/815c7b1d45c8a64f239889aac2c189b8b4da88b8/docs/benchmarks.md), [bench/results/summary.csv](https://github.com/AdarshJ173/inkwisp/blob/40dffd94330f968ab8a54998fa4b36d93ddcd11d/bench/results/summary.csv)). Selected warm daemon CLI (`e2e_runtime_native_vulkan_rtx4050_q4_k_m_clean`, `7.1 MiB` daemon RSS) achieved **`24.27 ms`** median (`31.80 ms` p95) on `<4 s` WAV clips, **`33.76 ms`** median (`298.79 ms` p95, `138.4x` RT) overall, **`1.94%`** micro-WER across 926 words (`0.64%` LibriSpeech clean, `5.81%` Monsoon Indian English, `1.22%` UK/IE, `0.34%` `>35 s`), and **`0/3`** silence hallucinations (`1.18 ms`).

| Regime / Run (Backend, Device, Quant, Mode) | Cold Ready (ms) | Warm p50 / p95 (ms) | Wall RTFx | Open-ASR WER | Silence Halluc. | Peak RSS / VRAM (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| **Daemon CLI** Native RTX 4050 Vulkan `Q4_K_M` (`clean`, selected) | 531.5 | **33.76 / 298.79** | **138.4x** | **1.94%** | **0/3** | 639 / 447** |
| **Daemon CLI** ONNX RTX 4050 CUDA `FP16` (`verbatim`) | n.a. | 132.47 / 430.43 | 54.2x | 1.73% | 0/3 | 2,346 / n.a. |
| **Worker** Native RTX 4050 Vulkan `Q4_K_M` (`clean`, warm cache) | 450.1 | 30.41 / 136.26 | 194.3x | 1.94% | 0/3 | 608 / 447 |
| **Worker** Native RTX 4050 Vulkan `Q4_K_M` (`clean`, cold shader cache) | 1,954.7 | 36.04 / 907.65 | 37.4x | 1.94% | 0/3 | 807 / 447 |
| **Worker** Native RTX 4050 Vulkan `Q8_0` (`clean`) | 702.4 | 30.37 / 148.25 | 178.2x | 1.94% | 0/3 | 596 / 627 |
| **Worker** Native Radeon 880M Vulkan `Q4_K_M` (`clean`) | 545.5 | 70.39 / 282.06 | 91.1x | 1.94% | 0/3 | 590 / 82* |
| **Worker** Native Ryzen CPU `Q8_0` (`clean`) | 428.3 | 141.58 / 866.56 | 34.8x | 1.94% | 0/3 | 1,260 / 82* |
| **Worker** ONNX RTX 4050 CUDA `FP16` (`clean`) | 2,089.9 | 136.03 / 338.39 | 57.7x | 1.94% | 0/3 | 2,455 / 2,372 |
| **Worker** ONNX CPU 6T `INT8` (`clean`) | 1,085.3 | 260.56 / 1,045.20 | 24.9x | 1.94% | 0/3 | 1,407 / 0 |
| **Worker** ONNX Hybrid `FP16` (`verbatim`) | 2,230.2 | 269.00 / 1,091.46 | 24.1x | 1.73% | 0/3 | 2,848 / 1,510 |

`*` Hybrid Vulkan+CUDA builds initialize an `82 MiB` CUDA probe context even on iGPU/CPU; `TRANSCRIBE_CUDA=OFF` avoids it. `**` Worker VRAM on `Q4_K_M` (`447 MiB`). **Limits**: First-ever NVIDIA Vulkan shader compilation (`1,954.7 ms` cold ready, `907.65 ms` p95) is slower until driver-cached; `Q4_K_M` matches `Q8_0`/`FP16` WER across 926 words, but 1 word flip shifts corpus WER by `0.11 pp`, and `clean` omits spontaneous Indian English fillers (`5.39-5.81%` `open_asr`, `3.39-3.81%` `no_fillers`).

## Isolated UI Controls, Focus Safety, and Full-Stack App E2E

All desktop tests ran inside an isolated headless GNOME Shell 51.2 sandbox with private `dconf`, fake PipeWire mic (`inkwisp_fake_mic`, zero physical audio), and simulated Mutter RemoteDesktop evdev (`125,42,193`):

- **Subsystem suites**: Copilot GJS `12/12` PASS ([test_copilot.mjs](https://github.com/AdarshJ173/inkwisp/blob/e33f579d5771f9d742e5d22f55f8c24f0d2724f6/dock/tests/test_copilot.mjs)); isolated Mutter Copilot `10/10` PASS ([test_copilot_isolated_shell.py](https://github.com/AdarshJ173/inkwisp/blob/0d4a69b7b7d8a89580ef22b12ed06d0a30f9dbfd/dock/tests/test_copilot_isolated_shell.py), Wayland reversed-release fix [`3cdc9f5`](https://github.com/AdarshJ173/inkwisp/commit/3cdc9f5d9a77c3ee63ab3f4c8ca8b1c3f363e364)); focus safety (`toolkit-accessibility=false`) GJS `18/18` + live GNOME 51 `11/11` PASS ([docs/focus.md](https://github.com/AdarshJ173/inkwisp/blob/b1d829d37094f51d0fdbbd3d9bfeb3df21036872/docs/focus.md): GTK4 `Ctrl+V`, Ptyxis `Ctrl+Shift+V`, read-only/drift/Overview copy-only, password/lock hard cancel with zero clipboard and zero keystrokes); harness self-check `9/9` PASS ([docs/verification.md](https://github.com/AdarshJ173/inkwisp/blob/1257e9f2752ac07ccdb636b3ef408765867e9508/docs/verification.md)).
- **Final real-app E2E gate (`passed: true`, `17/17` checks PASS)**: `target/release/inkwisp` + `inkwisp-dock@inkwisp.app` + `inkwisp-native-engine` (`vulkan:dgpu` `Q4_K_M` `clean`, `0o700`/`0o600` socket perms, daemon `7.2 MiB` / engine `640.7 MiB` RSS; [final_app_e2e_native_vulkan_q4_k_m.json](https://github.com/AdarshJ173/inkwisp/blob/1257e9f2752ac07ccdb636b3ef408765867e9508/qa/results/final_app_e2e_native_vulkan_q4_k_m.json)). Passed: unrelated keys (`abc`) untouched, single short tap suppressed, hold `5/5` clipboard + GTK4 paste (`no_trailing_newline`), double-tap hands-free (`13.16 s`), terminal `Ctrl+Shift+V`, read-only copy-only (`0` shortcuts), `Escape` cancel, silence + low-noise `0` hallucinations, zero leaked tokens/temp audio, zero active mic streams when idle/after delivery, clean shutdown, host `dconf` untouched.
- **Measured UI release-to-paste and clipboard delays** (`5 ms` GTK4 text buffer poll; `wl-paste` checked immediately after paste, so clipboard write precedes paste):
  - Simulated hold-to-talk (`ls_clean_00.wav`, `3.505 s`, 5 runs): median **`249.54 ms`** release-to-paste (`258.78 ms` clipboard upper bound); warm runs 2-5 **`144.69-249.78 ms`**; run 1 cold shader cache **`3,435.34 ms`** (`p95 2,798.23 ms`; cold daemon+engine start `3,918.21 ms` in fresh `XDG_CACHE_HOME`).
  - Simulated double-tap hands-free (`ls_clean_01.wav`, `13.16 s`, cold-length test): **`6,182.25 ms`** release-to-paste (`6,195.50 ms` clipboard upper bound, 33 words).
  - **Cache vs warm caveat**: UI E2E delays include PipeWire stop teardown, GNOME Shell virtual-key paste, and `5 ms` GTK4 polling on top of `24-34 ms` warm worker inference; first-run or unseen-shape Vulkan pipeline compilation adds multi-second stalls until cached.

## Physical Hardware Caveats (Not Yet Tested)

Real physical ASUS Copilot key hardware debounce and EC release ordering, real physical microphone acoustics and room noise, non-root RAPL/battery power draw (RAPL permission denied, AC mains connected), and live desktop apps outside isolated GTK4/Ptyxis are **not** verified by headless simulation and require manual testing on physical hardware.

## Reproduce (Fish Shell)

For full benchmark runner replay steps, see [docs/benchmarks.md#reproducing-the-benchmark](https://github.com/AdarshJ173/inkwisp/blob/815c7b1d45c8a64f239889aac2c189b8b4da88b8/docs/benchmarks.md#reproducing-the-benchmark).

```fish
# Isolated Copilot, focus, and full-stack native E2E QA (zero host dconf edits)
gjs -m dock/tests/test_copilot.mjs
gjs -m dock/tests/test_focus.js
python3 dock/tests/test_copilot_isolated_shell.py
python3 dock/tests/test_focus_gnome_headless.py
python3 qa/smoke_isolated_e2e.py --mode app --backend native --device vulkan:dgpu --quantization q4_k_m --runs 5

# Hardware audit and published 40-clip benchmark summary inspection
python3 hardware/probe_acceleration.py
python3 bench/prepare_corpus.py --verify
python3 -m json.tool bench/results/summary.json
```
