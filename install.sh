#!/usr/bin/env bash
# Non-root per-user installer and updater for Inkwisp.
# Works identically from bash and fish: ./install.sh [options]

set -euo pipefail

if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  echo "ERROR: Do not run install.sh as root or with sudo. Inkwisp installs per-user only." >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=packaging/lib/gnome_ext.sh
source "${SCRIPT_DIR}/packaging/lib/gnome_ext.sh"

PREFIX="${INKWISP_PREFIX:-${HOME}/.local}"
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-${HOME}/.config}"
XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
XDG_CACHE_HOME="${XDG_CACHE_HOME:-${HOME}/.cache}"
XDG_STATE_HOME="${XDG_STATE_HOME:-${HOME}/.local/state}"

ENABLE_LIVE=1
SKIP_MODEL_DOWNLOAD=0
SKIP_SYSTEMD=0
SKIP_GNOME_EXT=0
RECONFIGURE=0
BACKEND=""
DEVICE=""
VARIANT=""
CUDA_FLAG=0
USE_CUDA=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Per-user non-root install and update for Inkwisp.

Options:
  --prefix <dir>          Install prefix for binaries (default: $INKWISP_PREFIX or ~/.local)
  --backend <name>        ASR backend: onnx (default), native or tinyasr (small CPU packs)
  --device <spec>         Execution device:
                            onnx:   cpu (default), cuda, hybrid
                            tinyasr: cpu (INT4, no Python venv)
                            native: vulkan (default), vulkan:dgpu, vulkan:igpu,
                                    vulkan:amd|nvidia|intel, cuda, cpu, auto
  --variant <name>        Speech model quantization:
                            onnx:   int8 (default for cpu), fp16 (default for cuda), fp32
                            native: q8_0 (default), q4_k_m, f16, bf16
  --cuda                  Shorthand for --device cuda (uses fp16 for onnx, q8_0 for native)
  --reconfigure           Update [engine] backend/device/quantization in existing config.toml
  --skip-model-download   Skip downloading and verifying speech model weights
  --skip-systemd          Skip installing/enabling systemd user unit and autostart fallback
  --no-gnome-extension    Skip installing/enabling the GNOME Shell extension
  --no-enable             Stage files without starting services or changing live GNOME settings
  --dry-run               Show planned actions without modifying any files
  -h, --help              Show this help text

Environment overrides:
  XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME, XDG_STATE_HOME,
  INKWISP_PREFIX, INKWISP_ENGINE_VENV, INKWISP_NATIVE_BIN_DIR,
  INKWISP_NATIVE_BUILD_DIR, INKWISP_MODELS_DIR, INKWISP_BINARY,
  INKWISP_NATIVE_BINARY
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      [[ $# -ge 2 ]] || { echo "ERROR: --prefix requires a directory" >&2; exit 2; }
      PREFIX="$2"
      shift 2
      ;;
    --backend)
      [[ $# -ge 2 ]] || { echo "ERROR: --backend requires onnx, native or tinyasr" >&2; exit 2; }
      BACKEND="${2,,}"
      shift 2
      ;;
    --device)
      [[ $# -ge 2 ]] || { echo "ERROR: --device requires a device spec" >&2; exit 2; }
      if [[ "$CUDA_FLAG" == "1" && "${2,,}" != "cuda" ]]; then
        echo "ERROR: --device '$2' conflicts with --cuda." >&2
        exit 2
      fi
      DEVICE="$2"
      shift 2
      ;;
    --variant)
      [[ $# -ge 2 ]] || { echo "ERROR: --variant requires a quantization name" >&2; exit 2; }
      VARIANT="${2,,}"
      shift 2
      ;;
    --cuda)
      if [[ -n "$DEVICE" && "${DEVICE,,}" != "cuda" ]]; then
        echo "ERROR: --cuda conflicts with --device '${DEVICE}'." >&2
        exit 2
      fi
      CUDA_FLAG=1
      DEVICE="cuda"
      shift
      ;;
    --reconfigure)
      RECONFIGURE=1
      shift
      ;;
    --skip-model-download)
      SKIP_MODEL_DOWNLOAD=1
      shift
      ;;
    --skip-systemd)
      SKIP_SYSTEMD=1
      shift
      ;;
    --no-gnome-extension)
      SKIP_GNOME_EXT=1
      shift
      ;;
    --no-enable)
      ENABLE_LIVE=0
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

validate_backend_options() {
  if [[ -z "$BACKEND" ]]; then
    BACKEND="onnx"
  fi

  case "$BACKEND" in
    tinyasr)
      DEVICE="${DEVICE:-cpu}"
      VARIANT="${VARIANT:-int4}"
      if [[ "$DEVICE" != cpu || "$VARIANT" != int4 ]]; then
        echo "ERROR: TinyASR requires --device cpu --variant int4." >&2
        exit 2
      fi
      ;;
    onnx)
      if [[ -z "$DEVICE" ]]; then
        DEVICE="cpu"
      else
        DEVICE="${DEVICE,,}"
      fi
      case "$DEVICE" in
        cpu)
          USE_CUDA=0
          [[ -z "$VARIANT" ]] && VARIANT="int8"
          ;;
        cuda|hybrid)
          USE_CUDA=1
          [[ -z "$VARIANT" ]] && VARIANT="fp16"
          ;;
        *)
          echo "ERROR: --backend onnx only supports --device cpu, cuda, or hybrid (got '${DEVICE}'). Use --backend native for Vulkan." >&2
          exit 2
          ;;
      esac
      case "$VARIANT" in
        int8|fp16|fp32) ;;
        *)
          echo "ERROR: Unsupported ONNX --variant '${VARIANT}' (expected int8, fp16, or fp32)." >&2
          exit 2
          ;;
      esac
      ;;
    native)
      if [[ -z "$DEVICE" ]]; then
        DEVICE="vulkan"
      fi
      case "$DEVICE" in
        auto|AUTO|cpu|CPU|cuda|CUDA|vulkan|VULKAN|dgpu|DGPU|igpu|IGPU|vulkan:dgpu|vulkan:igpu|vulkan:amd|vulkan:nvidia|vulkan:intel)
          DEVICE="${DEVICE,,}"
          ;;
        vulkan:pci=*|vulkan:uuid=*|vulkan:name=*)
          ;;
        *)
          echo "ERROR: Unsupported native --device '${DEVICE}' (expected vulkan, vulkan:dgpu, vulkan:igpu, vulkan:amd|nvidia|intel, vulkan:pci=..., vulkan:uuid=..., vulkan:name=..., cuda, cpu, or auto)." >&2
          exit 2
          ;;
      esac
      [[ "$DEVICE" == "cuda" ]] && USE_CUDA=1 || USE_CUDA=0
      [[ -z "$VARIANT" ]] && VARIANT="q8_0"
      case "$VARIANT" in
        q8|q8_0|int8|auto) VARIANT="q8_0" ;;
        q4|q4_k_m|int4)    VARIANT="q4_k_m" ;;
        f16|fp16)          VARIANT="f16" ;;
        bf16)              VARIANT="bf16" ;;
        *)
          echo "ERROR: Unsupported native --variant '${VARIANT}' (expected q8_0, q4_k_m, f16, or bf16)." >&2
          exit 2
          ;;
      esac
      ;;
    *)
      echo "ERROR: Unsupported --backend '${BACKEND}' (expected onnx, native or tinyasr)." >&2
      exit 2
      ;;
  esac
}

validate_backend_options

BIN_DIR="${PREFIX}/bin"
DATA_DIR="${XDG_DATA_HOME}/inkwisp"
CONFIG_DIR="${XDG_CONFIG_HOME}/inkwisp"
CACHE_DIR="${XDG_CACHE_HOME}/inkwisp"
STATE_DIR="${XDG_STATE_HOME}/inkwisp"
VENV_DIR="${INKWISP_ENGINE_VENV:-${DATA_DIR}/venv}"
NATIVE_BIN_DIR="${INKWISP_NATIVE_BIN_DIR:-${DATA_DIR}/bin}"
NATIVE_BIN="${NATIVE_BIN_DIR}/inkwisp-native-engine"
NATIVE_BUILD_DIR="${INKWISP_NATIVE_BUILD_DIR:-${CACHE_DIR}/native-build}"
MODELS_DIR="${INKWISP_MODELS_DIR:-${CACHE_DIR}/models}"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
AUTOSTART_DIR="${XDG_CONFIG_HOME}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME}/applications"
ICONS_DIR="${XDG_DATA_HOME}/icons/hicolor"
GNOME_EXT_ROOT="${XDG_DATA_HOME}/gnome-shell/extensions"
MANIFEST_FILE="${DATA_DIR}/install-manifest.env"

EXT_SRC_DIR="${SCRIPT_DIR}/dock/gnome-extension/${INKWISP_EXT_UUID}"
ENGINE_SRC_DIR="${SCRIPT_DIR}/engine"
NATIVE_SRC_DIR="${SCRIPT_DIR}/native"

log() {
  printf '[inkwisp-install] %s\n' "$*"
}

run_cmd() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

render_template() {
  local src="$1"
  local dst="$2"
  local bin_val="$3"
  local extra_env="${4:-}"
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Render ${src} -> ${dst}"
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  local tmp="${dst}.tmp.$$"
  python3 - "$src" "$tmp" "$bin_val" "$extra_env" <<'PY'
import sys

src, dst, bin_val, extra_env = sys.argv[1:5]
with open(src, "r", encoding="utf-8") as fh:
    text = fh.read()
text = text.replace("@INKWISP_BIN@", bin_val)
text = text.replace("@EXTRA_ENV@", extra_env)
with open(dst, "w", encoding="utf-8") as fh:
    fh.write(text)
PY
  mv -f "$tmp" "$dst"
}

check_disk_space() {
  local target_dir="$1"
  local required_kb="$2"
  local probe="$target_dir"
  while [[ ! -d "$probe" && "$probe" != "/" ]]; do
    probe="$(dirname "$probe")"
  done
  local avail_kb
  avail_kb="$(df -Pk "$probe" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [[ -n "$avail_kb" && "$avail_kb" -lt "$required_kb" ]]; then
    echo "WARN: Low free disk space on ${probe} (${avail_kb} KB available, recommend >= ${required_kb} KB)." >&2
  fi
}

detect_systemd_user() {
  if [[ "${INKWISP_INIT_SYSTEM:-}" == "autostart" ]]; then
    return 1
  fi
  if [[ "${INKWISP_INIT_SYSTEM:-}" == "systemd" ]]; then
    return 0
  fi
  command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

resolve_unit_bin() {
  local passwd_home
  passwd_home="$(getent passwd "$(id -un)" 2>/dev/null | cut -d: -f6 || true)"
  if [[ -n "$passwd_home" && "$HOME" == "$passwd_home" && "$BIN_DIR" == "${HOME}/.local/bin" ]]; then
    printf '%%h/.local/bin/inkwisp'
  else
    printf '%s/inkwisp' "$BIN_DIR"
  fi
}

install_rust_binary() {
  local built_bin="${INKWISP_BINARY:-}"
  if [[ -z "$built_bin" ]]; then
    if [[ ! -f "${SCRIPT_DIR}/Cargo.toml" ]]; then
      echo "ERROR: Cargo.toml not found in ${SCRIPT_DIR} (and INKWISP_BINARY is unset)." >&2
      exit 1
    fi
    if ! command -v cargo >/dev/null 2>&1; then
      echo "ERROR: cargo is required to build Inkwisp from source." >&2
      exit 1
    fi
    log "Building Inkwisp native binary (release)..."
    if [[ -f "${SCRIPT_DIR}/Cargo.lock" ]]; then
      run_cmd cargo build --release --locked --manifest-path "${SCRIPT_DIR}/Cargo.toml"
    else
      run_cmd cargo build --release --manifest-path "${SCRIPT_DIR}/Cargo.toml"
    fi
    built_bin="${SCRIPT_DIR}/target/release/inkwisp"
  fi

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Install ${built_bin} -> ${BIN_DIR}/inkwisp"
    return 0
  fi

  if [[ ! -x "$built_bin" ]]; then
    echo "ERROR: Built binary missing or not executable: ${built_bin}" >&2
    exit 1
  fi

  mkdir -p "$BIN_DIR"
  local tmp_bin="${BIN_DIR}/.inkwisp.tmp.$$"
  install -m 0755 "$built_bin" "$tmp_bin"
  mv -f "$tmp_bin" "${BIN_DIR}/inkwisp"
  log "Installed binary: ${BIN_DIR}/inkwisp"
}

install_engine_venv() {
  if [[ ! -d "$ENGINE_SRC_DIR" ]]; then
    echo "ERROR: Engine directory not found at ${ENGINE_SRC_DIR}." >&2
    exit 1
  fi

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Provision private engine venv at ${VENV_DIR}"
    echo "[dry-run] Symlink ${VENV_DIR}/bin/inkwisp-engine -> ${BIN_DIR}/inkwisp-engine"
    return 0
  fi

  mkdir -p "$DATA_DIR" "$CACHE_DIR" "$BIN_DIR"

  if [[ -f "${ENGINE_SRC_DIR}/scripts/install_env.sh" ]]; then
    log "Provisioning private Python engine venv via engine/scripts/install_env.sh..."
    local -a env_args=("--venv" "$VENV_DIR")
    if [[ "$USE_CUDA" == "1" ]]; then
      env_args+=("--cuda")
    else
      env_args+=("--cpu")
    fi
    INKWISP_ENGINE_VENV="$VENV_DIR" bash "${ENGINE_SRC_DIR}/scripts/install_env.sh" "${env_args[@]}"
  elif [[ -f "${ENGINE_SRC_DIR}/pyproject.toml" ]]; then
    log "Provisioning private Python engine venv at ${VENV_DIR}..."
    local pkg_spec="${ENGINE_SRC_DIR}[cpu]"
    [[ "$USE_CUDA" == "1" ]] && pkg_spec="${ENGINE_SRC_DIR}[cuda]"
    if command -v uv >/dev/null 2>&1; then
      uv venv --python 3.12 --allow-existing "$VENV_DIR"
      uv pip install --python "${VENV_DIR}/bin/python" --no-cache "$pkg_spec"
    else
      local py_bin=""
      for candidate in python3.12 python3.13 python3.11 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
          py_bin="$candidate"
          break
        fi
      done
      if [[ -z "$py_bin" ]]; then
        echo "ERROR: Neither uv nor Python 3.11-3.13 is available to create ${VENV_DIR}." >&2
        exit 1
      fi
      "$py_bin" -m venv "$VENV_DIR"
      "${VENV_DIR}/bin/pip" install --no-cache-dir "$pkg_spec"
    fi
  else
    echo "ERROR: Engine source at ${ENGINE_SRC_DIR} lacks scripts/install_env.sh and pyproject.toml." >&2
    exit 1
  fi

  if [[ ! -x "${VENV_DIR}/bin/inkwisp-engine" ]]; then
    echo "ERROR: Expected engine entrypoint not found: ${VENV_DIR}/bin/inkwisp-engine" >&2
    exit 1
  fi

  ln -sfn "${VENV_DIR}/bin/inkwisp-engine" "${BIN_DIR}/inkwisp-engine"
  log "Installed engine worker link: ${BIN_DIR}/inkwisp-engine -> ${VENV_DIR}/bin/inkwisp-engine"
}

install_native_engine() {
  local vulkan_flag="off"
  local cuda_flag="off"
  case "$DEVICE" in
    vulkan|vulkan:*|dgpu|igpu)
      vulkan_flag="on"
      cuda_flag="off"
      ;;
    cuda)
      vulkan_flag="off"
      cuda_flag="on"
      ;;
    cpu)
      vulkan_flag="off"
      cuda_flag="off"
      ;;
    auto)
      vulkan_flag="auto"
      cuda_flag="auto"
      ;;
  esac

  if [[ "$DRY_RUN" == "1" ]]; then
    if [[ -n "${INKWISP_NATIVE_BINARY:-}" ]]; then
      echo "[dry-run] Install ${INKWISP_NATIVE_BINARY} -> ${NATIVE_BIN}"
    else
      echo "[dry-run] Build native ASR engine -> ${NATIVE_BIN} (--vulkan=${vulkan_flag} --cuda=${cuda_flag})"
    fi
    echo "[dry-run] Symlink ${NATIVE_BIN} -> ${BIN_DIR}/inkwisp-native-engine"
    return 0
  fi

  mkdir -p "$DATA_DIR" "$CACHE_DIR" "$BIN_DIR" "$NATIVE_BIN_DIR"

  if [[ -n "${INKWISP_NATIVE_BINARY:-}" ]]; then
    if [[ ! -x "$INKWISP_NATIVE_BINARY" ]]; then
      echo "ERROR: INKWISP_NATIVE_BINARY missing or not executable: ${INKWISP_NATIVE_BINARY}" >&2
      exit 1
    fi
    local tmp_native="${NATIVE_BIN}.tmp.$$"
    install -m 0755 "$INKWISP_NATIVE_BINARY" "$tmp_native"
    mv -f "$tmp_native" "$NATIVE_BIN"
  else
    if [[ ! -f "${NATIVE_SRC_DIR}/build.sh" ]]; then
      echo "ERROR: Native ASR builder not found at ${NATIVE_SRC_DIR}/build.sh." >&2
      exit 1
    fi
    log "Building standalone native ASR engine (device=${DEVICE}, vulkan=${vulkan_flag}, cuda=${cuda_flag})..."
    XDG_CACHE_HOME="$XDG_CACHE_HOME" bash "${NATIVE_SRC_DIR}/build.sh" \
      --install-bin "$NATIVE_BIN" \
      --build-dir "$NATIVE_BUILD_DIR" \
      "--vulkan=${vulkan_flag}" \
      "--cuda=${cuda_flag}"
  fi

  if [[ ! -x "$NATIVE_BIN" ]]; then
    echo "ERROR: Expected native engine binary not found or not executable: ${NATIVE_BIN}" >&2
    exit 1
  fi

  ln -sfn "$NATIVE_BIN" "${BIN_DIR}/inkwisp-native-engine"
  log "Installed native engine binary: ${NATIVE_BIN} (linked at ${BIN_DIR}/inkwisp-native-engine)"
}

install_engine() {
  if [[ "$BACKEND" == "tinyasr" ]]; then
    log "TinyASR CPU worker is included in the Rust executable."
    if [[ -n "${INKWISP_NATIVE_BINARY:-}" && ! -e "$NATIVE_BIN" ]]; then
      install_native_engine
    fi
  elif [[ "$BACKEND" == "native" ]]; then
    install_native_engine
  else
    install_engine_venv
  fi
}

provision_models() {
  if [[ "$SKIP_MODEL_DOWNLOAD" == "1" ]]; then
    log "Skipping speech model download (--skip-model-download)."
    return 0
  fi

  if [[ "$BACKEND" == "tinyasr" ]]; then
    run_cmd env INKWISP_MODELS_DIR="$MODELS_DIR" "${BIN_DIR}/inkwisp" models download tinyasr-en-ru-uk
    return 0
  fi

  if [[ "$BACKEND" == "native" ]]; then
    if [[ ! -f "${NATIVE_SRC_DIR}/fetch-models.sh" ]]; then
      echo "ERROR: Native model fetcher not found at ${NATIVE_SRC_DIR}/fetch-models.sh." >&2
      exit 1
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] INKWISP_MODELS_DIR=${MODELS_DIR} bash ${NATIVE_SRC_DIR}/fetch-models.sh ${VARIANT}"
      return 0
    fi
    mkdir -p "$MODELS_DIR"
    log "Downloading and verifying local GGUF speech model (quantization=${VARIANT}) into ${MODELS_DIR}..."
    INKWISP_MODELS_DIR="$MODELS_DIR" bash "${NATIVE_SRC_DIR}/fetch-models.sh" "$VARIANT"
    return 0
  fi

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] INKWISP_MODELS_DIR=${MODELS_DIR} ${BIN_DIR}/inkwisp-engine download --quantization ${VARIANT}"
    echo "[dry-run] INKWISP_MODELS_DIR=${MODELS_DIR} ${BIN_DIR}/inkwisp-engine verify --quantization ${VARIANT}"
    return 0
  fi

  mkdir -p "$MODELS_DIR"
  log "Downloading and verifying local ONNX speech model (quantization=${VARIANT}) into ${MODELS_DIR}..."
  INKWISP_MODELS_DIR="$MODELS_DIR" "${BIN_DIR}/inkwisp-engine" download --quantization "$VARIANT"
  INKWISP_MODELS_DIR="$MODELS_DIR" "${BIN_DIR}/inkwisp-engine" verify --quantization "$VARIANT"
}

configure_engine_config() {
  local config_file="${CONFIG_DIR}/config.toml"
  local custom_cmd=""
  local custom_models=""

  if [[ "$BACKEND" == "onnx" && -n "${INKWISP_ENGINE_VENV:-}" ]]; then
    custom_cmd="${VENV_DIR}/bin/inkwisp-engine"
  elif [[ "$BACKEND" == "native" && -n "${INKWISP_NATIVE_BIN_DIR:-}" ]]; then
    custom_cmd="${NATIVE_BIN}"
  fi
  if [[ -n "${INKWISP_MODELS_DIR:-}" ]]; then
    custom_models="${MODELS_DIR}"
  fi

  if [[ ! -f "$config_file" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Write initial config ${config_file} (backend=${BACKEND}, device=${DEVICE}, quantization=${VARIANT})"
      return 0
    fi
    mkdir -p "$CONFIG_DIR"
    local tmp_cfg="${config_file}.tmp.$$"
    python3 - "$tmp_cfg" "$BACKEND" "$DEVICE" "$VARIANT" "$custom_cmd" "$custom_models" <<'PY'
import json
import sys

dst, backend, device, quant, custom_cmd, custom_models = sys.argv[1:7]
lines = [
    "# Generated by Inkwisp installer. Edit freely; upgrades preserve this file",
    "# unless you pass --reconfigure to ./install.sh.",
    "[engine]",
    f"backend = {json.dumps(backend)}",
    f"device = {json.dumps(device)}",
    f"quantization = {json.dumps(quant)}",
]
if custom_cmd:
    lines.append(f"command = {json.dumps(custom_cmd)}")
if custom_models:
    lines.append(f"models_dir = {json.dumps(custom_models)}")
with open(dst, "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
PY
    mv -f "$tmp_cfg" "$config_file"
    log "Wrote initial engine config: ${config_file} (backend=${BACKEND}, device=${DEVICE}, quantization=${VARIANT})"
    return 0
  fi

  if [[ "$RECONFIGURE" == "0" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Preserve existing ${config_file}"
      return 0
    fi
    python3 - "$config_file" "$BACKEND" "$DEVICE" "$VARIANT" <<'PY' || true
import sys
import tomllib

cfg_path, want_backend, want_device, want_quant = sys.argv[1:5]
try:
    with open(cfg_path, "rb") as fh:
        data = tomllib.load(fh)
except Exception:
    sys.exit(0)

eng = data.get("engine") or {}
cur_backend = eng.get("backend", "onnx")
cur_device = eng.get("device", "cpu")
cur_quant = eng.get("quantization", "int8")

if (cur_backend, cur_device, cur_quant) != (want_backend, want_device, want_quant):
    print(
        f"WARN: Preserved existing {cfg_path} (engine: backend={cur_backend}, "
        f"device={cur_device}, quantization={cur_quant}), which differs from "
        f"installed backend={want_backend}, device={want_device}, quantization={want_quant}. "
        f"Re-run with --reconfigure or edit {cfg_path} to switch.",
        file=sys.stderr,
    )
PY
    return 0
  fi

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Reconfigure [engine] in ${config_file} (backend=${BACKEND}, device=${DEVICE}, quantization=${VARIANT})"
    return 0
  fi

  local tmp_cfg="${config_file}.tmp.$$"
  python3 - "$config_file" "$tmp_cfg" "$BACKEND" "$DEVICE" "$VARIANT" "$custom_cmd" "$custom_models" <<'PY'
import json
import re
import sys
import tomllib

src, dst, backend, device, quant, custom_cmd, custom_models = sys.argv[1:8]
with open(src, "r", encoding="utf-8") as fh:
    orig_lines = fh.read().splitlines()

updates = {
    "backend": json.dumps(backend),
    "device": json.dumps(device),
    "quantization": json.dumps(quant),
}
if backend == "tinyasr":
    updates.update(language='"en"', mode='"clean"')
if custom_cmd:
    updates["command"] = json.dumps(custom_cmd)
if custom_models:
    updates["models_dir"] = json.dumps(custom_models)

section_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
key_re = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*.*)$")

out_lines = []
in_engine = False
found_engine = False
seen_keys = set()

for line in orig_lines:
    m_sec = section_re.match(line)
    if m_sec:
        if in_engine:
            for k, v in updates.items():
                if k not in seen_keys:
                    out_lines.append(f"{k} = {v}")
        sec_name = m_sec.group(1).strip()
        in_engine = (sec_name == "engine")
        if in_engine:
            found_engine = True
        out_lines.append(line)
        continue

    if in_engine:
        m_key = key_re.match(line)
        if m_key and m_key.group(2) in updates:
            k = m_key.group(2)
            out_lines.append(f"{m_key.group(1)}{k} = {updates[k]}")
            seen_keys.add(k)
            continue

    out_lines.append(line)

if in_engine:
    for k, v in updates.items():
        if k not in seen_keys:
            out_lines.append(f"{k} = {v}")
elif not found_engine:
    if out_lines and out_lines[-1].strip() != "":
        out_lines.append("")
    out_lines.append("[engine]")
    for k, v in updates.items():
        out_lines.append(f"{k} = {v}")

rendered = "\n".join(out_lines) + "\n"
tomllib.loads(rendered)
with open(dst, "w", encoding="utf-8") as fh:
    fh.write(rendered)
PY
  mv -f "$tmp_cfg" "$config_file"
  log "Reconfigured [engine] in ${config_file} (backend=${BACKEND}, device=${DEVICE}, quantization=${VARIANT})"
}

install_icons_and_desktop() {
  local ui_dir="${DATA_DIR}/desktop"
  if [[ "$DRY_RUN" == "0" ]]; then
    if ! command -v gjs >/dev/null 2>&1 || ! gjs -c 'imports.gi.versions.Gtk = "4.0"; const {Adw,Gtk} = imports.gi; if (Adw.get_major_version() < 1 || (Adw.get_major_version() === 1 && Adw.get_minor_version() < 5) || Gtk.get_minor_version() < 10) throw Error("outdated GTK or Adwaita")' >/dev/null 2>&1; then
      echo 'WARN: To open the window install GJS, GTK 4.10+ and libadwaita 1.5+. CLI dictation still works.' >&2
    fi
    mkdir -p "$ui_dir"
    local component
    for component in "${SCRIPT_DIR}/desktop/"*.{js,css,tsv,json}; do
      [[ -f "$component" ]] || continue
      install -m 0644 "$component" "$ui_dir/$(basename "$component").tmp.$$"
      mv -f "$ui_dir/$(basename "$component").tmp.$$" "$ui_dir/$(basename "$component")"
    done
    # Do the worker/device inventory once on install. Keep no serials, paths,
    # free memory or other dynamic information, and never wake the GPU from UI.
    if [[ -x "$NATIVE_BIN" ]]; then
      local probe="$ui_dir/accelerators.json.tmp.$$"
      if "$NATIVE_BIN" info --json 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    print(json.dumps({"devices": [{key: dev[key] for key in ("device", "description", "memory_total_mb")}
                                 for dev in data["devices"]]}))
except (ValueError, KeyError, TypeError):
    sys.exit(1)' > "$probe"; then
        mv -f "$probe" "$ui_dir/accelerators.json"
      else
        rm -f "$probe"
      fi
    fi
  fi
  local svg_main="${SCRIPT_DIR}/assets/icons/hicolor/scalable/apps/inkwisp.svg"
  local svg_sym="${SCRIPT_DIR}/assets/icons/hicolor/symbolic/apps/inkwisp-symbolic.svg"
  local icons_installed=0

  if [[ -f "$svg_main" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Install icon ${svg_main} -> ${ICONS_DIR}/scalable/apps/inkwisp.svg"
    else
      mkdir -p "${ICONS_DIR}/scalable/apps"
      install -m 0644 "$svg_main" "${ICONS_DIR}/scalable/apps/inkwisp.svg"
      icons_installed=1
    fi
  fi

  if [[ -f "$svg_sym" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Install symbolic icon ${svg_sym} -> ${ICONS_DIR}/symbolic/apps/inkwisp-symbolic.svg"
    else
      mkdir -p "${ICONS_DIR}/symbolic/apps"
      install -m 0644 "$svg_sym" "${ICONS_DIR}/symbolic/apps/inkwisp-symbolic.svg"
      icons_installed=1
    fi
  fi

  local desktop_dst="${APPLICATIONS_DIR}/app.inkwisp.Inkwisp.desktop"
  render_template "${SCRIPT_DIR}/packaging/applications/app.inkwisp.Inkwisp.desktop.in" \
    "$desktop_dst" "${BIN_DIR}/inkwisp"

  if [[ "$DRY_RUN" == "0" ]]; then
    if command -v desktop-file-validate >/dev/null 2>&1; then
      desktop-file-validate "$desktop_dst"
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
      update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
    fi
    if [[ "$icons_installed" == "1" ]] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
      gtk-update-icon-cache -f -t "$ICONS_DIR" >/dev/null 2>&1 || true
    fi
    log "Installed standalone desktop window: ${desktop_dst}"
  fi
}

install_completions() {
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Generate fish and bash completions if supported by ${BIN_DIR}/inkwisp"
    return 0
  fi

  local fish_dir="${XDG_CONFIG_HOME}/fish/completions"
  local bash_dir="${XDG_DATA_HOME}/bash-completion/completions"
  local tmp_comp
  tmp_comp="$(mktemp)"

  if "${BIN_DIR}/inkwisp" completions fish >"$tmp_comp" 2>/dev/null && [[ -s "$tmp_comp" ]]; then
    mkdir -p "$fish_dir"
    install -m 0644 "$tmp_comp" "${fish_dir}/inkwisp.fish"
    log "Installed fish completions: ${fish_dir}/inkwisp.fish"
  fi

  : >"$tmp_comp"
  if "${BIN_DIR}/inkwisp" completions bash >"$tmp_comp" 2>/dev/null && [[ -s "$tmp_comp" ]]; then
    mkdir -p "$bash_dir"
    install -m 0644 "$tmp_comp" "${bash_dir}/inkwisp"
    log "Installed bash completions: ${bash_dir}/inkwisp"
  fi

  rm -f "$tmp_comp"
}

install_startup_service() {
  if [[ "$SKIP_SYSTEMD" == "1" ]]; then
    log "Skipping startup service installation (--skip-systemd)."
    return 0
  fi

  local extra_env=""
  if [[ "$BACKEND" == "onnx" && -n "${INKWISP_ENGINE_VENV:-}" ]]; then
    extra_env+=$'\n'"Environment=\"INKWISP_ENGINE_BIN=${VENV_DIR}/bin/inkwisp-engine\""
  elif [[ "$BACKEND" == "native" && -n "${INKWISP_NATIVE_BIN_DIR:-}" ]]; then
    extra_env+=$'\n'"Environment=\"INKWISP_ENGINE_BIN=${NATIVE_BIN}\""
  fi
  if [[ -n "${INKWISP_MODELS_DIR:-}" ]]; then
    extra_env+=$'\n'"Environment=\"INKWISP_MODELS_DIR=${MODELS_DIR}\""
  fi

  if detect_systemd_user; then
    local unit_dst="${SYSTEMD_USER_DIR}/inkwisp.service"
    local unit_bin
    unit_bin="$(resolve_unit_bin)"
    render_template "${SCRIPT_DIR}/packaging/systemd/inkwisp.service.in" \
      "$unit_dst" "$unit_bin" "$extra_env"

    if [[ "$DRY_RUN" == "0" ]]; then
      # Remove autostart fallback so daemon is never started twice.
      rm -f "${AUTOSTART_DIR}/inkwisp.desktop"

      if command -v systemd-analyze >/dev/null 2>&1; then
        local verify_err
        if ! verify_err="$(SYSTEMD_UNIT_PATH="${SYSTEMD_USER_DIR}:/usr/lib/systemd/user:/lib/systemd/user" systemd-analyze --user verify "$unit_dst" 2>&1)"; then
          echo "ERROR: systemd-analyze --user verify failed for ${unit_dst}:" >&2
          echo "$verify_err" >&2
          exit 1
        fi
      fi
      log "Installed systemd user service: ${unit_dst}"

      if [[ "$ENABLE_LIVE" == "1" ]]; then
        systemctl --user daemon-reload
        systemctl --user enable inkwisp.service
        if systemctl --user is-active --quiet inkwisp.service; then
          systemctl --user restart inkwisp.service
          log "Restarted active inkwisp.service."
        else
          systemctl --user start inkwisp.service
          log "Enabled and started inkwisp.service (mic remains idle at rest)."
        fi
      else
        log "Staged inkwisp.service without enabling (--no-enable)."
      fi
    fi
  else
    local auto_dst="${AUTOSTART_DIR}/inkwisp.desktop"
    render_template "${SCRIPT_DIR}/packaging/autostart/inkwisp.desktop.in" \
      "$auto_dst" "${BIN_DIR}/inkwisp"
    if [[ "$DRY_RUN" == "0" ]]; then
      if command -v desktop-file-validate >/dev/null 2>&1; then
        desktop-file-validate "$auto_dst"
      fi
      log "systemd --user unavailable; installed XDG autostart fallback: ${auto_dst}"
    fi
  fi
}

install_gnome_extension() {
  if [[ "$SKIP_GNOME_EXT" == "1" ]]; then
    log "Skipping GNOME Shell extension (--no-gnome-extension)."
    return 0
  fi

  if [[ ! -d "$EXT_SRC_DIR" ]]; then
    echo "ERROR: GNOME extension source directory not found: ${EXT_SRC_DIR}" >&2
    exit 1
  fi

  if ! command -v gnome-shell >/dev/null 2>&1 && ! command -v gnome-extensions >/dev/null 2>&1; then
    log "GNOME Shell not detected; skipping GNOME extension install."
    return 0
  fi

  log "Installing GNOME Shell extension ${INKWISP_EXT_UUID}..."
  inkwisp_gnome_install_extension "$EXT_SRC_DIR" "$GNOME_EXT_ROOT" "$DRY_RUN"

  if [[ "$ENABLE_LIVE" == "1" ]]; then
    inkwisp_gnome_activate_extension "$DRY_RUN"
  elif [[ "$DRY_RUN" == "0" ]]; then
    log "Staged GNOME extension without live activation (--no-enable)."
  fi
}

write_manifest() {
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Write install manifest ${MANIFEST_FILE}"
    return 0
  fi
  mkdir -p "$DATA_DIR" "$CONFIG_DIR" "$STATE_DIR"
  local tmp="${MANIFEST_FILE}.tmp.$$"
  cat >"$tmp" <<EOF
# Inkwisp per-user install manifest (managed by install.sh / uninstall.sh)
BACKEND=${BACKEND}
DEVICE=${DEVICE}
VARIANT=${VARIANT}
PREFIX=${PREFIX}
BIN_DIR=${BIN_DIR}
DATA_DIR=${DATA_DIR}
CONFIG_DIR=${CONFIG_DIR}
CACHE_DIR=${CACHE_DIR}
STATE_DIR=${STATE_DIR}
VENV_DIR=${VENV_DIR}
NATIVE_BIN_DIR=${NATIVE_BIN_DIR}
NATIVE_BUILD_DIR=${NATIVE_BUILD_DIR}
MODELS_DIR=${MODELS_DIR}
GNOME_EXT_ROOT=${GNOME_EXT_ROOT}
SYSTEMD_USER_DIR=${SYSTEMD_USER_DIR}
AUTOSTART_DIR=${AUTOSTART_DIR}
APPLICATIONS_DIR=${APPLICATIONS_DIR}
ICONS_DIR=${ICONS_DIR}
EOF
  mv -f "$tmp" "$MANIFEST_FILE"
}

print_path_hint() {
  case ":${PATH}:" in
    *":${BIN_DIR}:"*) return 0 ;;
  esac
  echo ""
  echo "NOTE: ${BIN_DIR} is not currently in your PATH."
  echo "  fish: fish_add_path ${BIN_DIR}"
  echo "  bash: export PATH=\"${BIN_DIR}:\$PATH\""
}

# Preflight checks (read-only).
if [[ "$BACKEND" == "tinyasr" ]]; then
  check_disk_space "$CACHE_DIR" 65536
elif [[ "$BACKEND" == "native" ]]; then
  check_disk_space "$CACHE_DIR" 1048576
elif [[ "$USE_CUDA" == "1" ]]; then
  check_disk_space "$CACHE_DIR" 2621440
else
  check_disk_space "$CACHE_DIR" 1572864
fi

install_rust_binary
install_engine
provision_models
configure_engine_config
install_icons_and_desktop
install_completions
install_gnome_extension
install_startup_service
write_manifest
print_path_hint

log "Inkwisp installation complete (backend=${BACKEND}, device=${DEVICE}, quantization=${VARIANT})."
