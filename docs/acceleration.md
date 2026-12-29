# Inkwisp Hardware Acceleration & AMD NPU Feasibility

This document records the read-only, non-root hardware acceleration audit,
AMD XDNA2 NPU feasibility analysis, ONNX operator compatibility inspection, and
separately measured CPU/GPU/hybrid stage timings for running
[`CohereLabs/cohere-transcribe-2.0-nano`](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano)
offline on Linux.

Reference host evaluated (read-only, non-root, no driver/system/power changes):
ASUS ProArt PX13, CachyOS Linux (kernel `7.4.0-6-cachyos`, `x86_64`), AMD Ryzen AI
9 365 (Zen 5, 20 logical CPUs, AVX-512 VNNI/BF16), AMD Radeon 880M iGPU
(`RADV STRIX1`), AMD XDNA2 NPU (`/dev/accel/accel0`), NVIDIA GeForce RTX 4050
Laptop GPU (6 GiB VRAM, driver `620.85.02`).

## Verdict & Evidence-Grounded Recommendation

1. **AMD XDNA2 NPU is NOT usable non-root on this machine today (`status: kernel_only_blocked`).**
   Although the PCI hardware, in-tree `amdxdna` kernel driver, firmware
   (`1.1.2.64`), and `/dev/accel/accel0` UAPI are healthy and readable non-root,
   **every Linux userspace NPU execution path is blocked without root-level OS
   changes** by the host's `8 MiB` hard `RLIMIT_MEMLOCK` ceiling (whereas
   `amdxdna` requires at least `64 MiB` pinned host memory for a single
   per-context instruction buffer alone), the absence of an ABI-matched
   userspace XRT + `xrt-plugin-amdxdna` stack, and the absence of a Linux NPU
   ASR runtime. Inkwisp must never report "NPU enabled" merely because
   `/dev/accel/accel0` exists.
2. **Do not enable ONNX `VitisAIExecutionProvider` for `cohere-transcribe-2.0-nano`.**
   Direct protobuf inspection of the cached `int8` and `fp16` ONNX models shows
   both are structurally incompatible with AMD Ryzen AI Software 1.9.0 VitisAI
   EP (unsupported dynamic quantization ops `DynamicQuantizeLinear` /
   `MatMulInteger`, unsupported `IsNaN` / `GatherND` / `LogSoftmax`, `FLOAT16`
   tensors, and dynamic symbolic input/KV-cache shapes).
3. **Recommended production backend hierarchy on this hardware today (zero sudo, offline):**
   - **Maximum speed (AC / dGPU awake):** Full RTX 4050 GPU execution — either
     ONNX Runtime `CUDAExecutionProvider` FP16 (`59.4x–59.9x` RT across the
     40-clip corpus, `1.73%–1.94%` Open-ASR WER, `0/3` silence hallucinations)
     or native `transcribe.cpp` CUDA/Vulkan on RTX 4050.
   - **Low-power / battery (zero dGPU wake, zero sudo):** AMD Radeon 880M
     integrated GPU via Mesa RADV Vulkan (`Vulkan1`, UMA shared memory,
     `KHR_coopmat_m1`) when using the native ggml backend, or Zen 5 CPU INT8
     (`24.9x–25.2x` RT full-corpus on ONNX Runtime AVX-512 VNNI, `0 MiB` VRAM).
   - **Preprocessing & VAD:** Keep DSP framing, RMS energy VAD, pause-aware
     chunking, and log-mel feature extraction strictly on CPU (`1,154.5x` RT for
     pure-Python DSP/VAD across 366.2 s of audio; `1.5–2.8 ms` for NumPy log-mel
     on a 3.5 s clip). Offloading tiny streaming frames to the NPU would add
     64 MiB buffer and mailbox/DMA overhead with no benefit.
   - **Avoid ONNX `hybrid-fp16` (CUDA encoder + CPU FP16 decoder) as a default:**
     Stage-decomposed timing proves the CPU FP16 decoder consumes `90.05%` of
     inference time (`162.96 ms` vs `31.58 ms` on CUDA), making `hybrid-fp16`
     (`24.49x` RT full-corpus, `2,848 MiB` RSS, `1,510 MiB` VRAM) slower and
     more RAM-heavy than pure `cpu-int8` (`24.85x` RT, `1,399 MiB` RSS, `0 MiB`
     VRAM). Hybrid ONNX only makes sense if a user strictly needs to cap VRAM
     below ~1.6 GiB while keeping FP16 weights; otherwise use full `cuda-fp16`
     or `cpu-int8`.

## Verified Host Hardware & Kernel Inventory (Observed)

All fields below were observed directly via read-only non-root probes
(`python3 hardware/probe_acceleration.py --json` and `transcribe-cli --list-devices`).

| Component | Observed Hardware / Node | Driver / Runtime State | Readiness |
|---|---|---|---|
| CPU | AMD Ryzen AI 9 365 w/ Radeon 880M (20 logical CPUs) | Zen 5 SIMD: `fma`, `f16c`, `avx2`, `avx_vnni`, `avx512f`, `avx512bw`, `avx512vl`, `avx512_vnni`, `avx512_bf16` | Ready |
| Discrete GPU | NVIDIA GeForce RTX 4050 Laptop GPU (`10de:28a1`, CC `8.9`, `6141 MiB` VRAM) | Driver `620.85.02`, CUDA `13.5`, cuDNN `9.29`, Vulkan `1.4.357`; ORT `1.32.0` exposes `CUDAExecutionProvider` | Ready |
| Integrated GPU | AMD Radeon 880M (`1002:150e`, RDNA 3.5 `gfx1150`) | Mesa RADV `26.3.3` Vulkan `1.4.363` (`uma: 1`, `KHR_coopmat_m1`); `/dev/kfd` present, `rocminfo` absent | Vulkan ready; ROCm absent |
| AMD NPU | PCI `0000:c6:00.1`, `0x1022:0x17f0` rev `0x10` (`NPU Strix`, XDNA2 / `aie2p`) | In-tree `amdxdna` (`amdxdna_accel_driver` v`0.10.0`), firmware `1.1.2.64`, `/dev/accel/accel0` (`0666`) | Kernel-only (`kernel_only_blocked`) |

Live non-root Linux UAPI queries against `/dev/accel/accel0`
(`DRM_IOCTL_AMDXDNA_GET_INFO`, defined in `<drm/amdxdna_accel.h>`) succeeded and
returned:
- `DRM_AMDXDNA_QUERY_FIRMWARE_VERSION`: `1.1.2.64`
- `DRM_AMDXDNA_QUERY_AIE_VERSION`: `1.1`
- `DRM_AMDXDNA_QUERY_AIE_METADATA`: `8` columns x `6` rows (`core=4@row2`, `mem=1@row1`, `shim=1@row0`, `col_size=504`)
- `DRM_AMDXDNA_QUERY_RESOURCE_INFO`: `clk_max=1800 MHz`, `tops_max=58`, `task_max=16`, `task_curr=0`
- `DRM_AMDXDNA_QUERY_POWER_MODE`: `default`

## Observed Blockers vs Documented Upstream Requirements

To keep host facts strictly separate from upstream requirements and inferred
runtime failures, every NPU blocker is classified below:

| Layer | Directly Observed on This Host | Documented Upstream Requirement / Inferred Failure |
|---|---|---|
| OS `RLIMIT_MEMLOCK` | `soft = 8192 KiB` (`8 MiB`), `hard = 8192 KiB` (`8 MiB`); `systemctl --user` `DefaultLimitMEMLOCK=8388608`; no `/etc/security/limits.d/*amdxdna*` drop-in. Non-root processes cannot raise a hard `rlimit`. | Per the [Linux Kernel `amdxdna` documentation](https://docs.kernel.org/accel/amdxdna/amdnpu.html), every NPU workload context requires a host-resident `64 MiB` pinned instruction buffer (plus additional pinned buffers for model weights). [FastFlowLM Linux setup](https://fastflowlm.com/docs/install_lin/) and [MLIR-AIE Linux instructions](https://xilinx.github.io/mlir-aie/1.4.4/buildHostLinNonUbuntu/) require `memlock unlimited` via root-edited `limits.conf`/`limits.d` and re-login. Under an `8 MiB` hard ceiling, buffer allocation for any NPU context (XRT or direct-DRM) cannot succeed non-root (`EAGAIN` / lock limit exceeded). |
| Userspace XRT & XDNA plugin | No `xrt-smi`, `/opt/xilinx/xrt`, `libxrt_coreutil.so*`, `libxrt_driver_xdna.so*`, or `pyxrt` installed. Read-only `pacman -Ss` shows distro repos currently carry `xrt 1:2.25.0-3.1` alongside `xrt-plugin-amdxdna 1:2.21.75-3.1`. | Both [AMD XDNA driver documentation](https://github.com/amd/xdna-driver/blob/main/README.md) and [FastFlowLM Linux setup](https://fastflowlm.com/docs/install_lin/) require matching XRT + `xrt-plugin-amdxdna` userspace libraries. As tracked in [`amd/xdna-driver#1806`](https://github.com/amd/xdna-driver/issues/1806), pairing Arch/CachyOS `xrt 2.25.0` with `xrt-plugin-amdxdna 2.21.75` fails plugin loading with `undefined symbol: _ZN8xrt_core7elf_int18get_partition_sizeERKN3xrt3elfE`. |
| ONNX Runtime VitisAI EP | Inkwisp virtualenv (`onnxruntime-gpu==1.32.0`) exposes `['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']` only; no `VitisAIExecutionProvider`. | Per [AMD Ryzen AI Software 1.9.0 Linux docs](https://ryzenai.docs.amd.com/en/main/linux.html), [Release Notes](https://ryzenai.docs.amd.com/en/main/relnotes.html), and [ONNX Runtime Vitis AI EP docs](https://onnxruntime.ai/docs/execution-providers/Vitis-AI-ExecutionProvider.html), there is no generic PyPI Linux VitisAI EP wheel; AMD distributes Ubuntu 24.04 LTS packages targeting static QDQ INT8 / BF16 models, and hybrid OGA is not supported on Linux. |
| FastFlowLM (`flm`) | No `flm` binary or `cohere-transcribe2:nano` BF16 weights installed locally. | [ROCm/FastFlowLM](https://github.com/ROCm/FastFlowLM) (`v1.0.16+` / [`v1.0.17`](https://github.com/ROCm/FastFlowLM/releases/tag/v1.0.17), MIT license) genuinely supports [`cohere-transcribe2:nano`](https://fastflowlm.com/docs/models/cohere-transcribe2/) on Linux XDNA2 via XRT, but requires root-configured `memlock unlimited`, ABI-matched XRT/plugin (or source-built static XRT), a `75.6 MiB` runtime archive, and BF16 weights (~`2.3–2.5 GB` resident memory per [FastFlowLM's published benchmark notes](https://fastflowlm.com/docs/benchmarks/cohere-transcribe2_results/)). |

## Audit of All Linux Userspace NPU Paths

Every candidate userspace approach was checked without installing drivers,
modifying system permissions, or downloading large stacks:

1. **ONNX Runtime `VitisAIExecutionProvider` on `cohere-transcribe-2.0-nano` (`int8` and `fp16`):**
   Audited directly via `python3 hardware/onnx_op_audit.py` against the
   [AMD Ryzen AI Software 1.9.0 Supported Operators matrix](https://ryzenai.docs.amd.com/en/main/ops_support.html)
   and [Model Quantization guide](https://ryzenai.docs.amd.com/en/main/model_quantization.html)
   (which supports `BF16` compiled from FP32, `A16W8`, `A8W8`, and `XINT8` — not
   native `FLOAT16`):

   | Cached ONNX Artifact | Size (MiB) | Nodes | Init Dtypes | Dynamic Inputs | Unsupported Nodes (BF16 / A16W8 / A8W8 / XINT8) | Ops Absent From ALL Ryzen AI 1.9.0 Modes |
   |---|---:|---:|---|---:|---|---|
   | `encoder-model.int8.onnx` | 377.24 | 3,747 | `FLOAT:715`, `INT8:512`, `INT64:50`, `FLOAT16:2`, `BOOL:1` | 2 (`batch`, `s18`) | 509 / 720 / 666 / 431 | `MatMulInteger(154)`, `DynamicQuantizeLinear(99)`, `IsNaN(24)`, `GatherND(1)` |
   | `decoder-model.int8.onnx` | 88.77 | 697 | `FLOAT:59`, `INT8:56`, `INT64:28`, `FLOAT16:1` | 4 (`batch`, `s70`, `frames`, `past`) | 75 / 165 / 155 / 81 | `MatMulInteger(28)`, `DynamicQuantizeLinear(24)`, `IsNaN(8)`, `LogSoftmax(1)` |
   | `encoder-model.fp16.onnx` | 731.65 | 3,415 | `FLOAT16:714`, `INT64:50`, `FLOAT:3`, `BOOL:1` | 2 (`batch`, `s18`) | 154 / 644 / 590 / 178 | `IsNaN(24)`, `GatherND(1)` + `FLOAT16` unsupported |
   | `decoder-model.fp16.onnx` | 144.54 | 641 | `FLOAT16:58`, `INT64:28`, `FLOAT:2` | 4 (`batch`, `s70`, `frames`, `past`) | 23 / 137 / 127 / 29 | `IsNaN(8)`, `LogSoftmax(1)` + `FLOAT16` unsupported |

   **Conclusion:** Even if XRT and `RLIMIT_MEMLOCK` were configured with root,
   neither the `int8` nor the `fp16` ONNX exports of `cohere-transcribe-2.0-nano`
   can run cleanly on VitisAI EP without re-exporting static-shape graphs and
   running static QDQ/Quark calibration or BF16 compilation.

2. **`ROCm/FastFlowLM` (`cohere-transcribe2:nano`, MIT license):**
   The only verified open-source Linux XDNA2 NPU ASR runtime for Cohere
   Transcribe 2.0 Nano. Per [FastFlowLM's model card](https://fastflowlm.com/docs/models/cohere-transcribe2/)
   and [kernel assignment docs](https://github.com/ROCm/FastFlowLM/blob/main/flm-dev-kit/FLM_Xclbin/kernel_assignment.md),
   it executes log-mel, FastConformer encoder (`cohere_enc.xclbin`), batched
   greedy decoder, and CTC word alignment on XDNA2 using Cohere's BF16 weights
   (computed in `bfp16` on NPU) behind an OpenAI-compatible
   `/v1/audio/transcriptions` server (`flm serve -a cohere-transcribe2:nano`).
   Upstream [FastFlowLM benchmarks](https://fastflowlm.com/docs/benchmarks/cohere-transcribe2_results/)
   report `31x` RT on FLEURS English on an **AMD Ryzen AI MAX+ PRO 395 (Strix
   Halo)** — **not measured on this Ryzen AI 9 365 (Strix Point) host**. Blocked
   non-root here by `8 MiB` hard `RLIMIT_MEMLOCK` and missing ABI-matched XRT.

3. **Direct DRM `amdxdna` runtimes (`mlir-aie`/IRON, experimental direct-DRM backends):**
   [MLIR-AIE / IRON](https://xilinx.github.io/mlir-aie/1.4.4/buildHostLinNonUbuntu/)
   is a low-level tile compiler with no drop-in Cohere Conformer/AED runtime,
   and every direct-DRM `amdxdna` client is still bound by the same kernel
   `64 MiB` per-context instruction BO (`RLIMIT_MEMLOCK`) limit.

4. **AMD Ryzen AI `whisper.cpp` VitisAI integration:**
   [AMD's `whisper.cpp` NPU documentation](https://ryzenai.docs.amd.com/en/latest/whisper_cpp.html)
   targets Whisper encoder graphs via Windows/VitisAI NPU flows, not Cohere
   Transcribe 2.0 Nano on Linux.

5. **Audio DSP / VAD preprocessing on NPU:**
   Not recommended. Pure-CPU framing + RMS VAD runs at `1,154.5x` RT in plain
   Python stdlib on this CPU (see below) and sub-millisecond in Inkwisp's native
   Rust DSP path; NPU context creation would allocate `64 MiB` of pinned host
   memory and add mailbox/DMA latency per frame.

6. **AMD Radeon 880M iGPU ROCm vs Vulkan:**
   ROCm (`rocminfo`) is not installed and RDNA 3.5 `gfx1150` ROCm support on
   Linux remains incomplete (see [`ROCm/TheRock#8186`](https://github.com/ROCm/TheRock/issues/8186)).
   By contrast, **Mesa RADV Vulkan (`Vulkan1`, `KHR_coopmat_m1`) works
   out-of-the-box non-root** for native ggml inference while keeping the
   discrete RTX 4050 powered down.

## Separately Measured CPU, GPU, and Hybrid Stage Performance (Observed)

Every figure below was directly measured on this host with strictly verified
execution providers (`session.get_providers()` asserted; no silent CPU fallback
and no synthetic combined estimates).

### Stage 0: Pure-CPU DSP / RMS-VAD & Pause-Aware Chunking (All 40 Corpus Clips)

Measured via `python3 hardware/stage_benchmark.py --mode dsp-cpu --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl`
across all 40 public benchmark clips (`366.157 s` total audio, including two
`>35 s` long clips):

| Stage | Provider | Clips | Total Audio | Total Compute | Throughput | Per-Clip p50 | Per-Clip p95 |
|---|---|---:|---:|---:|---:|---:|---:|
| DSP + 20 ms RMS VAD + chunk planning | CPU (Python stdlib) | 40 | 366.157 s | 317.1 ms | **1,154.5x RT** (`RTF 0.00087`) | 4.05 ms | 26.37 ms |

### Isolated Per-Stage Breakdown (`mel` vs `encoder` vs `decoder`)

Measured via `~/.local/share/inkwisp/venv/bin/python hardware/stage_benchmark.py --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl --clip-id ls_clean_00 --threads 6 --warmup 1 --repeats 3`
on `ls_clean_00.wav` (`3.505 s`, 14 decoder steps, reference: "CONCORD RETURNED
TO ITS PLACE AMIDST THE TENTS"). All three modes produced the exact identical
transcript with **0.0% WER**:

| Mode | Verified Providers (`enc` / `dec`) | Load (ms) | Stage 0 DSP (ms) | Stage 1 Mel CPU (ms) | Stage 2 Encoder (ms) | Stage 3 Decoder (ms) | Infer Total (ms) | Infer RTFx | Peak RSS (MiB) | Process VRAM (MiB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `cpu-int8` | `CPU` / `CPU` | 624.1 | 1.79 | 2.73 (1.3%) | **149.06 (73.0%)** | 52.34 (25.6%) | 206.38 | 16.98x | 1,049.9 | 0.0 |
| `cuda-fp16` | `CUDA` / `CUDA` | 820.4 | 2.43 | 1.50 (3.2%) | **14.26 (30.1%)** | **31.58 (66.7%)** | **47.34** | **74.04x** | 1,807.5 | 1,254.0 |
| `hybrid-fp16` | `CUDA` / `CPU` | 913.5 | 1.79 | 2.80 (1.6%) | 15.21 (8.4%) | **162.96 (90.1%)** | 186.94 | 18.75x | 2,090.3 | 1,044.0 |

**Key stage finding:** Offloading the Conformer encoder to the RTX 4050 cuts
encoder time by **10.5x** (`149.06 ms -> 14.26 ms`). However, keeping the FP16
autoregressive decoder on CPU (`hybrid-fp16`) regresses decoder latency to
`162.96 ms` (**5.16x slower** than CUDA FP16 decoder and **3.11x slower** than
CPU INT8 decoder), because x86 CPUs lack fast native FP16 GEMM kernels for the
unquantized FP16 decoder weights. Keeping both encoder and decoder on CUDA
(`cuda-fp16`) delivers the cleanest end-to-end speedup (`47.34 ms`, `74.04x` RT).

### Full 40-Clip Persistent-Worker Sweep Cross-Check (Observed on This Host)

Full-corpus persistent-worker measurements (`inkwisp-engine-serve`, 37 speech
clips = `356.657 s` across LibriSpeech Clean, Indian English, UK/Ireland
dialects, and `>35 s` long clips, plus 3 silence clips = `9.5 s`, warm after 3
warmup clips):

| Run Configuration | Verified Providers (`enc` / `dec`) | Cold Ready (ms) | p50 Infer (ms) | p95 Infer (ms) | Corpus Infer RTFx | Open-ASR WER | Silence Hallucinations | Peak RSS (MiB) | Peak VRAM (MiB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `onnx_cpu_int8` (verbatim) | `CPU` / `CPU` | 1,247.0 | 245.8 | 1,017.2 | 24.85x | 1.73% | 0 / 3 | 1,398.6 | 0 |
| `onnx_cpu_int8` (clean) | `CPU` / `CPU` | 1,085.3 | 257.2 | 1,031.2 | 25.22x | 1.94% | 0 / 3 | 1,406.7 | 0 |
| `onnx_cuda_fp16` (verbatim) | `CUDA` / `CUDA` | 1,950.6 | 147.5 | 314.6 | **59.40x** | 1.73% | 0 / 3 | 2,472.9 | 2,372 |
| `onnx_cuda_fp16` (clean) | `CUDA` / `CUDA` | 2,089.9 | 131.4 | 320.8 | **59.89x** | 1.94% | 0 / 3 | 2,454.6 | 2,372 |
| `onnx_hybrid_fp16` (verbatim) | `CUDA` / `CPU` | 2,230.2 | 263.5 | 1,074.7 | 24.49x | 1.73% | 0 / 3 | 2,847.9 | 1,510 |

The full-corpus numbers confirm the single-clip stage decomposition: full
`onnx_cuda_fp16` is **2.4x faster** than both `onnx_cpu_int8` and
`onnx_hybrid_fp16` with identical `1.73%` (verbatim) / `1.94%` (clean) Open-ASR
WER and `0/3` silence hallucinations.

## Reproducible Offline Diagnostics

All diagnostics live in [`hardware/`](../hardware/README.md) and pass unit tests
via `python3 -m unittest discover -s hardware -v`:

```bash
# 1. Read-only hardware, memlock, XRT, ORT, and live amdxdna UAPI check
python3 hardware/probe_acceleration.py
python3 hardware/probe_acceleration.py --json

# 2. Pure-stdlib ONNX protobuf operator & precision audit vs Ryzen AI 1.9.0
python3 hardware/onnx_op_audit.py ~/.cache/inkwisp/models/cohere-transcribe-2.0-nano-onnx/*/

# 3. Separately measured CPU / CUDA / hybrid stage timing
python3 hardware/stage_benchmark.py --mode dsp-cpu --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl
~/.local/share/inkwisp/venv/bin/python hardware/stage_benchmark.py \
  --mode cuda-fp16 --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl --clip-id ls_clean_00 --threads 6
```

## Future Opt-In AMD XDNA2 NPU Path (No System Changes Performed)

Inkwisp intentionally does **not** install drivers, change permissions, or raise
OS limits automatically. If a user on an AMD XDNA2 Linux laptop later chooses to
enable NPU ASR manually via root administration, the concrete upstream path is:

1. Configure `RLIMIT_MEMLOCK` to `unlimited` (e.g., `/etc/security/limits.d/99-amdxdna.conf`
   plus systemd user `DefaultLimitMEMLOCK=infinity`) and re-login so `ulimit -l`
   reports `unlimited`.
2. Install an ABI-matched `xrt` + `xrt-plugin-amdxdna` pair (avoiding the
   `xrt 2.25.0` vs `xrt-plugin-amdxdna 2.21.75` mismatch in
   [`amd/xdna-driver#1806`](https://github.com/amd/xdna-driver/issues/1806)) and
   verify `xrt-smi examine` lists the Strix NPU.
3. Install MIT-licensed [`ROCm/FastFlowLM`](https://github.com/ROCm/FastFlowLM)
   (`v1.0.16+`), validate with `flm validate`, run `flm serve -a cohere-transcribe2:nano`,
   and verify `python3 hardware/probe_acceleration.py` reports
   `usable_for_asr: true`.
4. Benchmark `cohere-transcribe2:nano` on the target Strix Point laptop before
   enabling it over Radeon 880M Vulkan or RTX 4050 CUDA, keeping in mind its
   `~2.3–2.5 GB` resident memory footprint and verifying actual Strix Point
   latency and accuracy directly.

## Official Primary References

- Linux Kernel `amdxdna` Driver & Per-Context 64 MiB Instruction Buffer: https://docs.kernel.org/accel/amdxdna/amdnpu.html
- AMD XDNA Driver Repository: https://github.com/amd/xdna-driver/blob/main/README.md
- Arch/CachyOS `xrt` 2.25 vs `xrt-plugin-amdxdna` 2.21.75 ABI Mismatch: https://github.com/amd/xdna-driver/issues/1806
- AMD Ryzen AI Software 1.9.0 Linux Installation: https://ryzenai.docs.amd.com/en/main/linux.html
- AMD Ryzen AI Software 1.9.0 Release Notes: https://ryzenai.docs.amd.com/en/main/relnotes.html
- AMD Ryzen AI Software 1.9.0 Supported Operators: https://ryzenai.docs.amd.com/en/main/ops_support.html
- AMD Ryzen AI Software 1.9.0 Model Quantization: https://ryzenai.docs.amd.com/en/main/model_quantization.html
- AMD Ryzen AI Whisper.cpp NPU Documentation: https://ryzenai.docs.amd.com/en/latest/whisper_cpp.html
- ONNX Runtime Vitis AI Execution Provider: https://onnxruntime.ai/docs/execution-providers/Vitis-AI-ExecutionProvider.html
- ROCm FastFlowLM Repository (MIT): https://github.com/ROCm/FastFlowLM
- ROCm FastFlowLM v1.0.17 Release: https://github.com/ROCm/FastFlowLM/releases/tag/v1.0.17
- FastFlowLM Linux Setup Guide: https://fastflowlm.com/docs/install_lin/
- FastFlowLM Cohere Transcribe 2 Nano Model Card: https://fastflowlm.com/docs/models/cohere-transcribe2/
- FastFlowLM Cohere Transcribe 2 Benchmarks (Strix Halo): https://fastflowlm.com/docs/benchmarks/cohere-transcribe2_results/
- FastFlowLM Kernel Assignment (`cohere_enc.xclbin`): https://github.com/ROCm/FastFlowLM/blob/main/flm-dev-kit/FLM_Xclbin/kernel_assignment.md
- MLIR-AIE / IRON Non-Ubuntu Linux Build Guide: https://xilinx.github.io/mlir-aie/1.4.4/buildHostLinNonUbuntu/
- Cohere Transcribe 2.0 Nano Model Card: https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano
- ROCm RDNA 3.5 (`gfx1150`) Linux Support Tracking: https://github.com/ROCm/TheRock/issues/8186
