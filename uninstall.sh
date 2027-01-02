#!/usr/bin/env bash
# Reversible non-root per-user uninstaller for Inkwisp.
# Works identically from bash and fish: ./uninstall.sh [options]

set -euo pipefail

if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  echo "ERROR: Do not run uninstall.sh as root or with sudo. Inkwisp is installed per-user only." >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=packaging/lib/gnome_ext.sh
source "${SCRIPT_DIR}/packaging/lib/gnome_ext.sh"

PREFIX_ARG=""
PURGE=0
REMOVE_MODELS=0
LIVE_MODE=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: ./uninstall.sh [options]

Reversible per-user removal for Inkwisp. Preserves cached speech models and
user config.toml by default so reinstalls do not force re-downloads.

Options:
  --prefix <dir>    Install prefix used during install (default: from manifest or ~/.local)
  --remove-models   Also remove cached speech model weights ($XDG_CACHE_HOME/inkwisp/models)
  --purge           Remove everything including cached models, user config, state, and dock dconf keys
  --no-live         Skip live systemd/GNOME/dconf calls (for isolated test environments)
  --dry-run         Show planned removals without deleting any files
  -h, --help        Show this help text
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      [[ $# -ge 2 ]] || { echo "ERROR: --prefix requires a directory" >&2; exit 2; }
      PREFIX_ARG="$2"
      shift 2
      ;;
    --remove-models)
      REMOVE_MODELS=1
      shift
      ;;
    --purge)
      PURGE=1
      REMOVE_MODELS=1
      shift
      ;;
    --no-live)
      LIVE_MODE=0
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

XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-${HOME}/.config}"
XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
XDG_CACHE_HOME="${XDG_CACHE_HOME:-${HOME}/.cache}"
XDG_STATE_HOME="${XDG_STATE_HOME:-${HOME}/.local/state}"

PREFIX="${INKWISP_PREFIX:-${HOME}/.local}"
BIN_DIR="${PREFIX}/bin"
DATA_DIR="${XDG_DATA_HOME}/inkwisp"
CONFIG_DIR="${XDG_CONFIG_HOME}/inkwisp"
CACHE_DIR="${XDG_CACHE_HOME}/inkwisp"
STATE_DIR="${XDG_STATE_HOME}/inkwisp"
VENV_DIR="${INKWISP_ENGINE_VENV:-${DATA_DIR}/venv}"
NATIVE_BIN_DIR="${INKWISP_NATIVE_BIN_DIR:-${DATA_DIR}/bin}"
NATIVE_BUILD_DIR="${INKWISP_NATIVE_BUILD_DIR:-${CACHE_DIR}/native-build}"
MODELS_DIR="${INKWISP_MODELS_DIR:-${CACHE_DIR}/models}"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
AUTOSTART_DIR="${XDG_CONFIG_HOME}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME}/applications"
ICONS_DIR="${XDG_DATA_HOME}/icons/hicolor"
GNOME_EXT_ROOT="${XDG_DATA_HOME}/gnome-shell/extensions"
MANIFEST_FILE="${DATA_DIR}/install-manifest.env"

# Load manifest safely (key=value lines only, no arbitrary shell execution).
if [[ -f "$MANIFEST_FILE" ]]; then
  while IFS='=' read -r key val; do
    [[ -z "$key" || "$key" == \#* ]] && continue
    case "$key" in
      PREFIX|BIN_DIR|DATA_DIR|CONFIG_DIR|CACHE_DIR|STATE_DIR|VENV_DIR|NATIVE_BIN_DIR|NATIVE_BUILD_DIR|MODELS_DIR|GNOME_EXT_ROOT|SYSTEMD_USER_DIR|AUTOSTART_DIR|APPLICATIONS_DIR|ICONS_DIR)
        printf -v "$key" '%s' "$val"
        ;;
    esac
  done <"$MANIFEST_FILE"
fi

if [[ -n "$PREFIX_ARG" ]]; then
  PREFIX="$PREFIX_ARG"
  BIN_DIR="${PREFIX}/bin"
fi

log() {
  printf '[inkwisp-uninstall] %s\n' "$*"
}

remove_path() {
  local p="$1"
  if [[ -e "$p" || -L "$p" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Remove ${p}"
    else
      rm -rf "$p"
    fi
  fi
}

rmdir_if_empty() {
  local d="$1"
  if [[ -d "$d" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      echo "[dry-run] Remove directory if empty: ${d}"
    else
      rmdir "$d" 2>/dev/null || true
    fi
  fi
}

# 1. Stop and disable systemd user service (only Inkwisp's unit).
UNIT_FILE="${SYSTEMD_USER_DIR}/inkwisp.service"
if [[ "$LIVE_MODE" == "1" ]] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "[dry-run] Stop and disable inkwisp.service"
  else
    systemctl --user disable --now inkwisp.service >/dev/null 2>&1 || true
  fi
fi
remove_path "$UNIT_FILE"
remove_path "${SYSTEMD_USER_DIR}/graphical-session.target.wants/inkwisp.service"
if [[ "$LIVE_MODE" == "1" && "$DRY_RUN" == "0" ]] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
fi
remove_path "${AUTOSTART_DIR}/inkwisp.desktop"

# 2. Disable and remove ONLY Inkwisp's GNOME Shell extension.
inkwisp_gnome_uninstall_extension "$GNOME_EXT_ROOT" "$LIVE_MODE" "$PURGE" "$DRY_RUN"

# 3. Remove binaries, private venv, native worker/build cache, launcher, icons, completions, and manifest.
remove_path "${BIN_DIR}/inkwisp"
remove_path "${BIN_DIR}/inkwisp-engine"
remove_path "${BIN_DIR}/inkwisp-native-engine"
remove_path "$VENV_DIR"
remove_path "${NATIVE_BIN_DIR}/inkwisp-native-engine"
rmdir_if_empty "$NATIVE_BIN_DIR"
remove_path "$NATIVE_BUILD_DIR"
remove_path "$MANIFEST_FILE"
remove_path "${DATA_DIR}/desktop"
remove_path "${APPLICATIONS_DIR}/app.inkwisp.Inkwisp.desktop"
remove_path "${ICONS_DIR}/scalable/apps/inkwisp.svg"
remove_path "${ICONS_DIR}/symbolic/apps/inkwisp-symbolic.svg"
remove_path "${XDG_CONFIG_HOME}/fish/completions/inkwisp.fish"
remove_path "${XDG_DATA_HOME}/bash-completion/completions/inkwisp"

if [[ "$DRY_RUN" == "0" ]]; then
  if [[ -d "$APPLICATIONS_DIR" ]] && command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
  fi
  if [[ -d "$ICONS_DIR" ]] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$ICONS_DIR" >/dev/null 2>&1 || true
  fi
fi

# 4. Handle cached models, state, and user config.
if [[ "$REMOVE_MODELS" == "1" ]]; then
  remove_path "$MODELS_DIR"
  rmdir_if_empty "$CACHE_DIR"
elif [[ -d "$MODELS_DIR" ]]; then
  log "Preserved cached speech models at ${MODELS_DIR} (pass --remove-models or --purge to remove)."
fi

if [[ "$PURGE" == "1" ]]; then
  remove_path "$CONFIG_DIR"
  remove_path "$STATE_DIR"
  remove_path "$CACHE_DIR"
  remove_path "$DATA_DIR"
else
  if [[ -d "$CONFIG_DIR" ]]; then
    log "Preserved user configuration at ${CONFIG_DIR} (pass --purge to remove)."
  fi
  rmdir_if_empty "$DATA_DIR"
  rmdir_if_empty "$STATE_DIR"
fi

log "Inkwisp uninstall complete."
