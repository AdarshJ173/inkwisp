# Model scores and local measurements

The two bars answer different questions. **Accuracy** summarizes published
recognition errors for the languages in a pack. **Speed** represents the
wait for a short file to become text on a warm service. A score of 84 is an
index, not a percentage faster than another model.

![Score details on a matching RTX 4050 Laptop](../assets/previews/window-benchmark.png)

## Accuracy: which words tend to go wrong?

The [multilingual benchmark](https://dkaraush.github.io/tinyasr/benchmark.html)
reports TinyASR INT4 at beam 4 and Cohere Transcribe 2 Nano alongside other
models. [The snapshot](../bench/pack-errors.tsv) contains the 209 and 60
reported dataset errors respectively, not scores for other Cohere sizes.

1. For each language, average its available percentage error rates. Use the
   benchmark's word error rate (WER) or character error rate (CER) for that
   language. The [Blood compiler](../bench/ratings/src/ratings.blood) rounds
   the mean to a hundredth of a percentage point, subtracts it from 100,
   and floors at zero.
2. Take an unweighted mean of the scored language groups in this pack.
   Regional and script variants of one group never earn additional weight.
   The two Kurdish varieties have separate data. Nynorsk does not inherit
   Bokmål's results. Missing groups say “No published tests” and do not enter
   the average. The dialog reports coverage.
3. Round the result to one decimal. Example: English 86.12, Russian 90.40 and
   Ukrainian 91.91 give **89.5** for that TinyASR pack. Cohere's 14 groups
   yield **92.1**. Comparing English alone gives 86.12 and 92.33 respectively.

This intentionally differs from averaging every dataset in one pool. A
language with more tests does not dominate. Conversely, using different
language sets, scripts, accents, WER and CER means these are summaries, not
a controlled head-to-head ranking. The same family score appears across
precisions and decoding settings because the source does not isolate those
variants. It is not a probability of getting your next word right.

For a check on your own speech, choose **Voice check**, enter an optional
reference, then make a short recording or open an existing WAV. The two
models receive the same audio. The result shows the raw output when a
correction changed it, plus edit counts with and without the dictionary.
It lowercases Unicode word tokens and counts insertions, deletions and
substitutions. This is a simpler comparison than the English corpus scorer.
The app runs one warmup and three timed decodes per model and reports their
median separately from startup. These results do not overwrite the bars.

## Speed: how long will a short phrase take?

For a median of `t` milliseconds, the score is `round(10000 / (100 + t))`.
Thus 25 ms scores 80, 100 ms scores 50 and 300 ms scores 25. The scale stays
fixed when a new model appears. The rounded scores can tie for nearby values;
use the millisecond label to break the tie.

- **No ongoing profiling:** the installer saves a small native worker inventory
  with device, description and total memory only. Opening Models reads the
  [bundled timings](../desktop/profiles.json), [language table](../desktop/accuracy.tsv),
  CPU description, logical processor count, total RAM and DRM device IDs once
  per window process. [The lookup](../desktop/ratings.js) has no benchmark
  job, timers, GPU driver query, model load or network request. Changing a
  control recomputes the preview from memory. The daemon does not load these
  tables and neither Blood nor Python is needed to calculate a score.
- **Matching hardware:** the reference machine is a Ryzen AI 9 365, 20 logical
  CPUs, 22.6 GiB RAM, RTX 4050 Laptop (6 GiB) and Radeon 880M. Match the
  processor, RAM, selected accelerator and settings. A materially smaller
  reported VRAM total rules out a match. Do not add CUDA and Vulkan totals for
  the same GPU. Native automatic selection follows dedicated Vulkan, CUDA,
  integrated Vulkan, CPU in the installed worker.
- **Reference estimates:** an `≈` next to the time means the configuration
  differs. The fallback is a reference result, not a fabricated scaling
  factor for an unfamiliar GPU. Other TinyASR packs use the English pack's
  nearest beam setting (1, 4 or 6). Untimed GGUF F16/BF16 uses Q8, and
  ONNX FP32 uses INT8 on CPU or FP16 on CUDA. The details name the actual
  reference. “GPU required” is not a promise that the pack will run.
- **Not a live forecast:** these are English clean-mode timings. Drivers,
  thermal limits, battery use, other GPU work and input duration can change
  the result. Installing a different native build or changing GPUs calls for
  refreshing the install-time inventory. No NPU speed is inferred.

## Reference run, 2 January 2027

Each profile used a private daemon with the release Rust runtime at
`96ad67f`, three warmups, and two passes over the **same** 40 public fixtures
on AC power. A fresh CLI invocation measures synchronous wall time including
launch, IPC, preprocessing and inference. There was no microphone, clipboard
or GUI paste. The short group has 10 speech clips under 4 seconds, or 20
observations. All-speech columns use 37 clips, or 74 observations. Worker
memory is peak observed resident host RAM, not GPU allocation.

| Engine and processor | Short p50 / p95 (ms) | All speech p50 / p95 (ms) | WER | Peak MiB |
| --- | ---: | ---: | ---: | ---: |
| Q4 RTX 4050 CUDA | 18.59 / 23.34 | 25.32 / 131.11 | 1.94% | 781 |
| Q8 RTX 4050 CUDA | 19.68 / 26.99 | 29.16 / 151.78 | 1.84% | 742 |
| Q4 RTX 4050 Vulkan | 24.80 / 33.80 | 34.52 / 186.46 | 1.94% | 368 |
| Q8 RTX 4050 Vulkan | 26.18 / 34.69 | 36.16 / 199.27 | 1.94% | 321 |
| TinyASR CPU 4 threads, beam 1 | 26.33 / 39.93 | 48.42 / 217.61 | 4.54% | 114 |
| TinyASR CPU 4 threads, beam 4 | 33.19 / 54.11 | 66.50 / 281.20 | 4.43% | 116 |
| TinyASR CPU 4 threads, beam 6 | 37.20 / 58.01 | 72.16 / 345.30 | 4.32% | 117 |
| Q8 Radeon 880M Vulkan | 40.26 / 55.73 | 61.23 / 356.71 | 1.94% | 185 |
| Q4 Radeon 880M Vulkan | 41.89 / 54.60 | 63.37 / 340.64 | 1.84% | 191 |
| Q4 CPU | 61.28 / 77.76 | 97.28 / 588.35 | 1.94% | 506 |
| Q8 CPU | 98.22 / 125.93 | 168.00 / 1014.54 | 1.94% | 692 |
| ONNX FP16 CUDA | 143.24 / 177.38 | 159.90 / 507.14 | 1.94% | 2445 |
| ONNX INT8 CPU | 188.89 / 235.12 | 258.83 / 1221.14 | 1.84% | 1508 |
| ONNX FP16 hybrid | 191.25 / 259.45 | 269.29 / 1307.04 | 1.94% | 2795 |

**Interpretation:** native CUDA Q4 had the lowest short median in this sweep,
25% less time than Q4 on dedicated Vulkan at the same measured WER. It used
413 MiB more host RAM at peak. Vulkan used a Vulkan-only worker; CUDA used
a dual-backend build. The difference is for these deployments, not an
isolated comparison of GPU APIs. CPU TinyASR is a small alternative if
keeping a dedicated GPU active is not worth it.

WER here is total word edits divided by the 926 normalized reference words
per pass, using the repository's [English normalizer](../bench/metrics.py).
The two passes are not independent new speech. Q8 CUDA had one fewer edit
per pass than Q4 CUDA. This is too small a corpus to declare one universally
more accurate. There were no false outputs on the three silent or low-noise
fixtures in either pass of any configuration. These are only three distinct
quiet fixtures, not tests of all possible background sounds.

The [corpus specification](../bench/corpus_spec.json) identifies selections
from [LibriSpeech](https://www.openslr.org/12),
[Voice Arena Monsoon Indian English](https://huggingface.co/datasets/VoiceArena/MonsoonASR-Open-ASR-leaderboard-en-IN)
and [UK and Ireland dialects](https://www.openslr.org/83/), plus two longer
passages and synthetic quiet controls. The [CSV](../bench/results/window-profiles.csv)
contains fixture IDs, counts and timings only, not recordings or text.

## What changed outside the model

- **Preprocessing:** Rust now consumes frames linearly and skips spectrum
  transforms when no display update is needed. In a separate [before/after
  test](../bench/results/pcm-preprocessing.json) with the same Vulkan Q4
  deployment, two passages longer than 35 seconds were each repeated three
  times. Median preprocessing fell from 39.89 to 8.47 ms. Across all speech,
  median total time moved from 51.94 to 50.52 ms, with 54 edits in 2,778
  reference words in each run. The staging improvement is not a 4.7x gain
  for the app as a whole.
- **Key release to paste:** [isolated GNOME results](../qa/results/window-v3.json)
  use a virtual PipeWire mic, the public 3.505 s clip and five holds in each
  fresh session. The start is immediately **before** dispatching F23 up,
  including the modifier releases. The end is observation of the GTK target
  text at a 5 ms polling interval. CUDA Q4 took 57.52 ms median (56.48 to
  77.59); Vulkan Q4 took 242.62 ms median (234.08 to 4144.95, including its
  first-run stall). The test starts with a private cache. These tiny samples
  are not a guarantee about a warm personal desktop. Both passed 17 checks.
  The display-only 2x test passed 13, including v3 loading and hidden idle.
  The physical Copilot switch and a real microphone were not measured.

## Reproduce or inspect

Verify the shipped data without any model download or GPU workload:

```sh
python3 bench/profile_receipt.py
cargo build --release --locked
gjs -m desktop/tests/ratings.mjs
pushd bench/ratings
blood test --offline
blood run --offline < ../pack-errors.tsv | cmp - ../../desktop/accuracy.tsv
popd
```

The first command checks the CSV against the shipped profiles. The GJS test
checks every pack and reference fallback. The Blood commands check the
offline table compiler, not a runtime dependency. To make new measurements
instead, install the matching workers and weights first. Preparing the public
corpus requires network access; the actual sweeps do not.

```sh
python3 bench/prepare_corpus.py
python3 bench/measure_profiles.py --repeats 2 tiny-b1 tiny-b4 tiny-b6
python3 bench/measure_profiles.py --repeats 2 q4-cuda q8-cuda q4-dgpu q8-dgpu
python3 bench/measure_profiles.py --repeats 2 q4-igpu q8-igpu q4-cpu q8-cpu
python3 bench/measure_profiles.py --repeats 2 onnx-int8 onnx-fp16 onnx-hybrid
python3 bench/profile_receipt.py --from-runs target/profile-runs
```

Use `--native-worker PATH` if backends are in separate builds. Results go
to `target/profile-runs`; the last command prints a transcript-free CSV to
stdout. None of these commands updates the installed scores. See the
[desktop QA instructions](../qa/README.md) to reproduce the window tests.
