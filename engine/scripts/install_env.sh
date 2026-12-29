#!/usr/bin/env bash
set -euo pipefail

# Non-root, idempotent installer for Inkwisp's isolated local ASR engine venv.
# Defaults to XDG paths:
#   Venv:   ${INKWISP_ENGINE_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/venv}
#   Models: ${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

BACKEND="auto"
QUANTIZATION=""
DOWNLOAD_MODEL=0
VENV_DIR="${INKWISP_ENGINE_VENV:-${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/venv}"
PYTHON_VERSION="3.12"

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]
  --cpu                 Install CPU-only ONNX Runtime (lightweight)
  --cuda                Install CUDA 13 + CPU ONNX Runtime (onnxruntime-gpu)
  --auto                Auto-select --cuda if NVIDIA GPU + CUDA 13/cuDNN 9 detected, else --cpu (default)
  --venv PATH           Override virtual environment path
  --python VERSION      Python version for uv venv (default: 3.12)
  --download-model      Also download and SHA-256 verify pinned model weights
  --quantization VARIANT  Model variant to download (int8, fp16, fp32, all)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cpu) BACKEND="cpu"; shift ;;
    --cuda) BACKEND="cuda"; shift ;;
    --auto) BACKEND="auto"; shift ;;
    --venv) VENV_DIR="$2"; shift 2 ;;
    --python) PYTHON_VERSION="$2"; shift 2 ;;
    --download-model) DOWNLOAD_MODEL=1; shift ;;
    --quantization) QUANTIZATION="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ "$BACKEND" == "auto" ]]; then
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1 && \
     (ldconfig -p 2>/dev/null | grep -q "libcudnn.so.9" || [[ -e /usr/lib/libcudnn.so.9 ]]); then
    BACKEND="cuda"
  else
    BACKEND="cpu"
  fi
fi

if [[ -z "$QUANTIZATION" ]]; then
  if [[ "$BACKEND" == "cuda" ]]; then
    QUANTIZATION="fp16"
  else
    QUANTIZATION="int8"
  fi
fi

REQ_FILE="$ENGINE_DIR/requirements-${BACKEND}.txt"
if [[ ! -f "$REQ_FILE" ]]; then
  echo "Missing requirements file: $REQ_FILE" >&2
  exit 1
fi

echo "Installing inkwisp-engine ($BACKEND) into $VENV_DIR"
mkdir -p "$(dirname "$VENV_DIR")"

if command -v uv >/dev/null 2>&1; then
  if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    uv venv --python "$PYTHON_VERSION" "$VENV_DIR"
  fi
  if [[ "$BACKEND" == "cuda" ]]; then
    uv pip uninstall --python "$VENV_DIR/bin/python" onnxruntime >/dev/null 2>&1 || true
  else
    uv pip uninstall --python "$VENV_DIR/bin/python" onnxruntime-gpu >/dev/null 2>&1 || true
  fi
  uv pip install --python "$VENV_DIR/bin/python" -r "$REQ_FILE"
  uv pip install --python "$VENV_DIR/bin/python" --no-deps -e "$ENGINE_DIR"
else
  PY_BIN="$(command -v python3.12 || command -v python3)"
  if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    "$PY_BIN" -m venv "$VENV_DIR"
  fi
  if [[ "$BACKEND" == "cuda" ]]; then
    "$VENV_DIR/bin/pip" uninstall -y onnxruntime >/dev/null 2>&1 || true
  else
    "$VENV_DIR/bin/pip" uninstall -y onnxruntime-gpu >/dev/null 2>&1 || true
  fi
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install -r "$REQ_FILE"
  "$VENV_DIR/bin/pip" install --no-deps -e "$ENGINE_DIR"
fi

if [[ "$DOWNLOAD_MODEL" -eq 1 ]]; then
  "$VENV_DIR/bin/inkwisp-engine" download --quantization "$QUANTIZATION"
  "$VENV_DIR/bin/inkwisp-engine" verify --quantization "$QUANTIZATION"
fi

"$VENV_DIR/bin/inkwisp-engine" info --json
