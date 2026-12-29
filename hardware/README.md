# Inkwisp Hardware & Acceleration Diagnostics

Read-only, offline, non-root diagnostics and stage-decomposed benchmarks for
evaluating CPU, discrete GPU, integrated GPU, and AMD XDNA NPU acceleration on
Linux.

All tools run without `sudo`, make no driver/kernel/power/system changes, keep
network/telemetry disabled (`HF_HUB_OFFLINE=1`, `ort.disable_telemetry_events()`),
and redact `$HOME` paths to `~`.

## Tools

### 1. Hardware & AMD NPU Readiness Probe (`probe_acceleration.py`)

Queries CPU SIMD flags, NVIDIA CUDA/Vulkan GPUs, AMD Radeon Vulkan/KFD,
`RLIMIT_MEMLOCK`, XRT/plugin libraries (`ldd -r` ABI symbol check), ONNX Runtime
execution providers, FastFlowLM (`flm`), and live Linux `amdxdna` UAPI
(`DRM_IOCTL_VERSION`, `DRM_IOCTL_AMDXDNA_GET_INFO` per `<drm/amdxdna_accel.h>`).

Never reports `usable_for_asr: true` solely because `/dev/accel/accel0` exists.

```bash
python3 hardware/probe_acceleration.py
python3 hardware/probe_acceleration.py --json
python3 hardware/probe_acceleration.py --skip-npu
```

### 2. Pure-Stdlib ONNX Operator Audit (`onnx_op_audit.py`)

Parses `.onnx` protobuf files directly without external dependencies and checks
opsets, tensor precisions (e.g., `FLOAT16`), dynamic symbolic input shapes, and
operator histograms against the documented AMD Ryzen AI Software 1.9.0 VitisAI
EP supported operator matrix.

```bash
python3 hardware/onnx_op_audit.py ~/.cache/inkwisp/models/cohere-transcribe-2.0-nano-onnx/*/
python3 hardware/onnx_op_audit.py --json /path/to/encoder-model.int8.onnx
```

### 3. Reproducible CPU vs GPU Stage Benchmark (`stage_benchmark.py`)

Measures each pipeline stage separately (never fake combined estimates):
- Stage 0: Pure-CPU DSP / RMS-VAD framing & pause-aware chunk planning
- Stage 1: CPU NumPy log-mel feature extraction (`onnx_asr` preprocessor)
- Stage 2: Isolated encoder inference (`encoder-model.{int8,fp16}.onnx`)
- Stage 3: Isolated autoregressive decoder inference (`decoder-model.{int8,fp16}.onnx`)

Verifies `session.get_providers()` on both encoder and decoder independently and
fails fast instead of misreporting a silent CPU fallback as GPU acceleration.

```bash
# Pure-CPU DSP/VAD stage (no ONNX Runtime required)
python3 hardware/stage_benchmark.py --mode dsp-cpu --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl

# Isolated ONNX stages using the Inkwisp engine virtualenv
~/.local/share/inkwisp/venv/bin/python hardware/stage_benchmark.py \
  --mode cpu-int8 --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl --max-clips 8

~/.local/share/inkwisp/venv/bin/python hardware/stage_benchmark.py \
  --mode cuda-fp16 --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl --max-clips 8

~/.local/share/inkwisp/venv/bin/python hardware/stage_benchmark.py \
  --mode hybrid-fp16 --manifest ~/.cache/inkwisp-bench/corpus/manifest.jsonl --max-clips 8
```

## Running Unit Tests

```bash
python3 -m unittest discover -s hardware -v
```

See [`docs/acceleration.md`](../docs/acceleration.md) for the full NPU and hybrid
acceleration feasibility analysis, observed blockers vs upstream requirements,
measured stage results, and verified primary references.
