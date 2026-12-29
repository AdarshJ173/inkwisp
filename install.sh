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
USE_CUDA=0
VARIANT="int8"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Per-user non-root install and update for Inkwisp.

Options:
  --prefix <dir>          Install prefix for binaries (default: $INKWISP_PREFIX or ~/.local)
  --variant <name>        Speech model variant: int8 (default), fp16, fp32
  --cuda                  Install optional CUDA ONNX runtime dependencies into engine venv
  --skip-model-download   Skip downloading and verifying speech model weights
  --skip-systemd          Skip installing/enabling systemd user unit and autostart fallback
  --no-gnome-extension    Skip installing/enabling the GNOME Shell extension
  --no-enable             Stage files without starting services or changing live GNOME settings
  --dry-run               Show planned actions without modifying any files
  -h, --help              Show this help text

Environment overrides:
  XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME, XDG_STATE_HOME,
  INKWISP_PREFIX, INKWISP_ENGINE_VENV, INKWISP_MODELS_DIR, INKWISP_BINARY
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      [[ $# -ge 2 ]] || { echo "ERROR: --prefix requires a directory" >&2; exit 2; }
      PREFIX="$2"
      shift 2
      ;;
    --variant)
      [[ $# -ge 2 ]] || { echo "ERROR: --variant requires int8, fp16, or fp32" >&2; exit 2; }
      VARIANT="$2"
      shift 2
      ;;
    --cuda)
      USE_CUDA=1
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

case "$VARIANT" in
  int8|fp16|fp32) ;;
  *)
    echo "ERROR: Unsupported --variant '${VARIANT}' (expected int8, fp16, or fp32)." >&2
    exit 2
    ;;
esac

BIN_DIR="${PREFIX}/bin"
DATA_DIR="${XDG_DATA_HOME}/inkwisp"
CONFIG_DIR="${XDG_CONFIG_HOME}/inkwisp"
CACHE_DIR="${XDG_CACHE_HOME}/inkwisp"
STATE_DIR="${XDG_STATE_HOME}/inkwisp"
VENV_DIR="${INKWISP_ENGINE_VENV:-${DATA_DIR}/venv}"
MODELS_DIR="${INKWISP_MODELS_DIR:-${CACHE_DIR}/models}"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
AUTOSTART_DIR="${XDG_CONFIG_HOME}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME}/applications"
ICONS_DIR="${XDG_DATA_HOME}/icons/hicolor"
GNOME_EXT_ROOT="${XDG_DATA_HOME}/gnome-shell/extensions"
MANIFEST_FILE="${DATA_DIR}/install-manifest.env"

EXT_SRC_DIR="${SCRIPT_DIR}/dock/gnome-extension/${INKWISP_EXT_UUID}"
ENGINE_SRC_DIR="${SCRIPT_DIR}/engine"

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

provision_models() {
  if [[ "$SKIP_MODEL_DOWNLOAD" == "1" ]]; then
    log "Skipping speech model download (--skip-model-download)."
    return 0
  fi

  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] INKWISP_MODELS_DIR=${MODELS_DIR} ${BIN_DIR}/inkwisp-engine download --quantization ${VARIANT}"
    echo "[dry-run] INKWISP_MODELS_DIR=${MODELS_DIR} ${BIN_DIR}/inkwisp-engine verify --quantization ${VARIANT}"
    return 0
  fi

  mkdir -p "$MODELS_DIR"
  log "Downloading and verifying local speech model (quantization=${VARIANT}) into ${MODELS_DIR}..."
  INKWISP_MODELS_DIR="$MODELS_DIR" "${BIN_DIR}/inkwisp-engine" download --quantization "$VARIANT"
  INKWISP_MODELS_DIR="$MODELS_DIR" "${BIN_DIR}/inkwisp-engine" verify --quantization "$VARIANT"
}

install_icons_and_desktop() {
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
    log "Installed on-demand settings launcher: ${desktop_dst}"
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
  if [[ -n "${INKWISP_ENGINE_VENV:-}" ]]; then
    extra_env+=$'\n'"Environment=\"INKWISP_ENGINE_BIN=${VENV_DIR}/bin/inkwisp-engine\""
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
PREFIX=${PREFIX}
BIN_DIR=${BIN_DIR}
DATA_DIR=${DATA_DIR}
CONFIG_DIR=${CONFIG_DIR}
CACHE_DIR=${CACHE_DIR}
STATE_DIR=${STATE_DIR}
VENV_DIR=${VENV_DIR}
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
if [[ "$USE_CUDA" == "1" ]]; then
  check_disk_space "$CACHE_DIR" 2621440
else
  check_disk_space "$CACHE_DIR" 1572864
fi

install_rust_binary
install_engine_venv
provision_models
install_icons_and_desktop
install_completions
install_gnome_extension
install_startup_service
write_manifest
print_path_hint

log "Inkwisp installation complete."
