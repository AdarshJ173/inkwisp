#!/usr/bin/env bash
# Shared GNOME Shell extension packaging, schema compilation, activation, and
# teardown helpers for Inkwisp. Sourced by install.sh and uninstall.sh.

INKWISP_EXT_UUID="inkwisp-dock@inkwisp.app"
INKWISP_EXT_SCHEMA_ID="org.gnome.shell.extensions.inkwisp-dock"
INKWISP_EXT_DCONF_PATH="/org/gnome/shell/extensions/inkwisp-dock/"

# Safely add or remove a single UUID from a GSettings string-array value
# (such as "@as []", "[]", or "['a', 'b']") without touching other entries.
# Usage: inkwisp_gvariant_list_update <add|remove> <uuid> <current_value>
inkwisp_gvariant_list_update() {
  local op="$1"
  local uuid="$2"
  local raw="$3"
  python3 - "$op" "$uuid" "$raw" <<'PY'
import ast
import sys

op, uuid, raw = sys.argv[1], sys.argv[2], sys.argv[3].strip()
if raw.startswith("@as "):
    raw = raw[4:].strip()
items = [] if not raw else list(ast.literal_eval(raw))
if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
    raise SystemExit("Invalid GSettings string array")

if op == "add":
    if uuid not in items:
        items.append(uuid)
elif op == "remove":
    items = [x for x in items if x != uuid]
else:
    raise SystemExit(f"Unknown op: {op}")

if not items:
    print("@as []")
else:
    escaped = [x.replace("\\", "\\\\").replace("'", "\\'") for x in items]
    print("[" + ", ".join(f"'{x}'" for x in escaped) + "]")
PY
}

# Print the running GNOME Shell major version (e.g. 51), or empty string.
inkwisp_gnome_detect_major() {
  if ! command -v gnome-shell >/dev/null 2>&1; then
    return 0
  fi
  gnome-shell --version 2>/dev/null | sed -nE 's/.* ([0-9]+)(\.[0-9]+)?.*/\1/p' | head -n 1
}

# Verify metadata.json declares compatibility with the running GNOME Shell major version.
# Never alters GNOME user safety settings.
inkwisp_gnome_check_metadata_compat() {
  local metadata_file="$1"
  local shell_major="$2"
  if [[ -z "$shell_major" || ! -f "$metadata_file" ]]; then
    return 0
  fi
  python3 - "$metadata_file" "$shell_major" <<'PY'
import json
import sys

meta_path, major = sys.argv[1], sys.argv[2]
with open(meta_path, "r", encoding="utf-8") as fh:
    meta = json.load(fh)
versions = [str(v) for v in meta.get("shell-version", [])]
if major not in versions and not any(v.startswith(major + ".") for v in versions):
    print(f"WARN: Extension metadata shell-version {versions} does not list GNOME Shell {major}.", file=sys.stderr)
    sys.exit(2)
PY
}

# Pack, atomically install, compile GSettings schemas, and validate the extension.
# Usage: inkwisp_gnome_install_extension <src_dir> <extensions_root> [dry_run]
inkwisp_gnome_install_extension() {
  local src_dir="$1"
  local ext_root="$2"
  local dry_run="${3:-0}"
  local uuid="$INKWISP_EXT_UUID"
  local dest_dir="${ext_root}/${uuid}"

  if [[ ! -f "${src_dir}/metadata.json" || ! -f "${src_dir}/extension.js" ]]; then
    echo "ERROR: GNOME extension source incomplete at ${src_dir}" >&2
    return 1
  fi

  local shell_major
  shell_major="$(inkwisp_gnome_detect_major)"
  inkwisp_gnome_check_metadata_compat "${src_dir}/metadata.json" "$shell_major" || true

  if [[ "$dry_run" == "1" ]]; then
    echo "[dry-run] Pack and install GNOME extension ${uuid} -> ${dest_dir}"
    echo "[dry-run] Compile GSettings schemas in ${dest_dir}/schemas"
    return 0
  fi

  local tmp_work
  tmp_work="$(mktemp -d)"
  # Ensure temporary build dir is cleaned up on exit from this function.
  local stage_dir=""
  local backup_dir=""
  local rc=0

  mkdir -p "$ext_root"
  stage_dir="${ext_root}/.${uuid}.stage.$$"
  rm -rf "$stage_dir"
  mkdir -p "$stage_dir"

  if command -v gnome-extensions >/dev/null 2>&1; then
    local -a extra_args=()
    local entry base
    while IFS= read -r -d '' entry; do
      base="$(basename "$entry")"
      case "$base" in
        .*|*~|*.swp|*.swo|*.zip|*.tmp|*.test.js|tests|__pycache__)
          continue
          ;;
        extension.js|prefs.js|metadata.json|stylesheet.css|stylesheet-dark.css|stylesheet-light.css|schemas|po|locale)
          continue
          ;;
      esac
      extra_args+=("--extra-source=${base}")
    done < <(find "$src_dir" -mindepth 1 -maxdepth 1 -print0)

    if ! gnome-extensions pack --force --out-dir="$tmp_work" "${extra_args[@]}" "$src_dir"; then
      echo "ERROR: gnome-extensions pack failed for ${src_dir}" >&2
      rm -rf "$tmp_work" "$stage_dir"
      return 1
    fi

    local bundle="${tmp_work}/${uuid}.shell-extension.zip"
    if [[ ! -f "$bundle" ]]; then
      echo "ERROR: Expected extension bundle not found: ${bundle}" >&2
      rm -rf "$tmp_work" "$stage_dir"
      return 1
    fi

    # Unpack into a same-filesystem staging directory (avoids cross-device
    # copy issues in gnome-extensions install across /tmp and $HOME).
    if ! python3 -m zipfile -e "$bundle" "$stage_dir"; then
      echo "ERROR: Failed to extract extension bundle ${bundle}" >&2
      rm -rf "$tmp_work" "$stage_dir"
      return 1
    fi
  else
    # Clean copy fallback when gnome-extensions CLI is unavailable.
    cp -a "${src_dir}/." "$stage_dir/"
    rm -f "${stage_dir}/schemas/gschemas.compiled"
  fi

  # Compile and validate GSettings schemas if present.
  if [[ -d "${stage_dir}/schemas" ]] && compgen -G "${stage_dir}/schemas/*.gschema.xml" >/dev/null; then
    if ! command -v glib-compile-schemas >/dev/null 2>&1; then
      echo "ERROR: glib-compile-schemas is required to compile Inkwisp GNOME extension schemas." >&2
      rm -rf "$tmp_work" "$stage_dir"
      return 1
    fi
    glib-compile-schemas "${stage_dir}/schemas"
    if [[ ! -f "${stage_dir}/schemas/gschemas.compiled" ]]; then
      echo "ERROR: Schema compilation did not produce gschemas.compiled." >&2
      rm -rf "$tmp_work" "$stage_dir"
      return 1
    fi
    if command -v gsettings >/dev/null 2>&1; then
      if ! gsettings --schemadir "${stage_dir}/schemas" list-keys "$INKWISP_EXT_SCHEMA_ID" >/dev/null 2>&1; then
        echo "ERROR: Compiled schema ${INKWISP_EXT_SCHEMA_ID} failed gsettings validation." >&2
        rm -rf "$tmp_work" "$stage_dir"
        return 1
      fi
    fi
  fi

  # Atomic same-filesystem swap into destination directory.
  if [[ -d "$dest_dir" ]]; then
    backup_dir="${ext_root}/.${uuid}.backup.$$"
    rm -rf "$backup_dir"
    mv "$dest_dir" "$backup_dir"
  fi

  if mv "$stage_dir" "$dest_dir"; then
    [[ -n "$backup_dir" ]] && rm -rf "$backup_dir"
  else
    rc=$?
    if [[ -n "$backup_dir" && -d "$backup_dir" ]]; then
      mv "$backup_dir" "$dest_dir" || true
    fi
    rm -rf "$stage_dir"
  fi

  rm -rf "$tmp_work"
  return "$rc"
}

# Activate or schedule the GNOME Shell extension without disrupting the live session.
# Usage: inkwisp_gnome_activate_extension [dry_run]
inkwisp_gnome_activate_extension() {
  local dry_run="${1:-0}"
  local uuid="$INKWISP_EXT_UUID"

  if ! command -v gsettings >/dev/null 2>&1 || ! command -v gnome-extensions >/dev/null 2>&1; then
    echo "NOTE: GNOME Shell tools not found; skipping GNOME extension activation."
    return 0
  fi

  local user_ext_disabled
  user_ext_disabled="$(gsettings get org.gnome.shell disable-user-extensions 2>/dev/null || echo "false")"
  if [[ "$user_ext_disabled" == "true" ]]; then
    echo "WARN: GNOME user extensions are currently disabled (org.gnome.shell disable-user-extensions = true)."
    echo "      Inkwisp will not change this safety setting automatically; enable user extensions in GNOME Extensions to use the dock."
  fi

  if [[ "$dry_run" == "1" ]]; then
    echo "[dry-run] Enable ${uuid} if recognized by GNOME Shell, otherwise schedule in enabled-extensions for next login"
    return 0
  fi

  local info_out=""
  local was_active=0
  if info_out="$(gnome-extensions info "$uuid" 2>/dev/null)"; then
    if printf '%s\n' "$info_out" | grep -qE 'State:[[:space:]]+ACTIVE'; then
      was_active=1
    fi
    gnome-extensions enable "$uuid" 2>/dev/null || true

    local post_info
    post_info="$(gnome-extensions info "$uuid" 2>/dev/null || true)"
    if printf '%s\n' "$post_info" | grep -qE 'State:[[:space:]]+ERROR'; then
      echo "WARN: GNOME Shell reported an error for ${uuid}:" >&2
      gdbus call --session --dest org.gnome.Shell.Extensions \
        --object-path /org/gnome/Shell/Extensions \
        --method org.gnome.Shell.Extensions.GetExtensionErrors "$uuid" 2>/dev/null || true
    elif [[ "$was_active" == "1" && "${XDG_SESSION_TYPE:-}" == "wayland" ]]; then
      echo "GNOME extension ${uuid} updated (currently ACTIVE)."
      echo "Note: On Wayland, GNOME Shell keeps already-imported extension code in memory until your next login."
      echo "Log out and back in when convenient to load the updated dock code (no session restart performed)."
    else
      echo "GNOME extension ${uuid} enabled."
    fi
    return 0
  fi

  # Clean first local install on Wayland: GNOME Shell only scans new local
  # extension directories at session startup. Safely pre-register our UUID in
  # enabled-extensions so it activates automatically on next login without
  # disturbing any other extensions or settings.
  local cur_disabled new_disabled cur_enabled new_enabled
  cur_disabled="$(gsettings get org.gnome.shell disabled-extensions 2>/dev/null || echo "@as []")"
  new_disabled="$(inkwisp_gvariant_list_update remove "$uuid" "$cur_disabled")"
  if [[ "$new_disabled" != "$cur_disabled" ]]; then
    gsettings set org.gnome.shell disabled-extensions "$new_disabled"
  fi

  cur_enabled="$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || echo "@as []")"
  new_enabled="$(inkwisp_gvariant_list_update add "$uuid" "$cur_enabled")"
  if [[ "$new_enabled" != "$cur_enabled" ]]; then
    gsettings set org.gnome.shell enabled-extensions "$new_enabled"
  fi

  echo "GNOME extension ${uuid} installed and scheduled for automatic activation at next login."
  echo "Diagnostic: GNOME Shell on Wayland discovers newly installed local extensions only at session start."
  echo "No session restart or logout was performed. Log out and back in once to activate the dock and native shortcuts."
  echo "Until then, the background daemon and CLI work immediately: 'inkwisp toggle', 'inkwisp status', 'inkwisp doctor'."
}

# Disable and remove ONLY Inkwisp's GNOME Shell extension.
# Usage: inkwisp_gnome_uninstall_extension <extensions_root> <live_mode> <purge> [dry_run]
inkwisp_gnome_uninstall_extension() {
  local ext_root="$1"
  local live_mode="${2:-1}"
  local purge="${3:-0}"
  local dry_run="${4:-0}"
  local uuid="$INKWISP_EXT_UUID"
  local dest_dir="${ext_root}/${uuid}"

  if [[ "$live_mode" == "1" ]]; then
    if [[ "$dry_run" == "1" ]]; then
      echo "[dry-run] Disable ${uuid} and remove it from GNOME enabled-extensions / disabled-extensions"
      if [[ "$purge" == "1" ]]; then
        echo "[dry-run] Reset dconf path ${INKWISP_EXT_DCONF_PATH}"
      fi
    else
      if command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions disable "$uuid" 2>/dev/null || true
      fi
      if command -v gsettings >/dev/null 2>&1; then
        local cur_enabled new_enabled cur_disabled new_disabled
        cur_enabled="$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || echo "@as []")"
        new_enabled="$(inkwisp_gvariant_list_update remove "$uuid" "$cur_enabled")"
        if [[ "$new_enabled" != "$cur_enabled" ]]; then
          gsettings set org.gnome.shell enabled-extensions "$new_enabled"
        fi
        cur_disabled="$(gsettings get org.gnome.shell disabled-extensions 2>/dev/null || echo "@as []")"
        new_disabled="$(inkwisp_gvariant_list_update remove "$uuid" "$cur_disabled")"
        if [[ "$new_disabled" != "$cur_disabled" ]]; then
          gsettings set org.gnome.shell disabled-extensions "$new_disabled"
        fi
      fi
      if [[ "$purge" == "1" ]] && command -v dconf >/dev/null 2>&1; then
        dconf reset -f "$INKWISP_EXT_DCONF_PATH" 2>/dev/null || true
      fi
    fi
  fi

  if [[ -d "$dest_dir" ]]; then
    if [[ "$dry_run" == "1" ]]; then
      echo "[dry-run] Remove ${dest_dir}"
    else
      rm -rf "$dest_dir"
    fi
  fi
}

# Read-only status diagnostic for the GNOME Shell extension.
# Usage: inkwisp_gnome_status_diagnostic <extensions_root>
inkwisp_gnome_status_diagnostic() {
  local ext_root="$1"
  local uuid="$INKWISP_EXT_UUID"
  local dest_dir="${ext_root}/${uuid}"

  if [[ ! -d "$dest_dir" ]]; then
    echo "GNOME extension: NOT_INSTALLED (${dest_dir})"
    return 0
  fi

  local schema_state="missing"
  if [[ -f "${dest_dir}/schemas/gschemas.compiled" ]]; then
    schema_state="compiled"
  fi

  if command -v gnome-extensions >/dev/null 2>&1; then
    local info_out
    if info_out="$(gnome-extensions info "$uuid" 2>/dev/null)"; then
      local state
      state="$(printf '%s\n' "$info_out" | sed -nE 's/^[[:space:]]*State:[[:space:]]*//p' | head -n 1)"
      echo "GNOME extension: ${state:-KNOWN} (schema=${schema_state}, path=${dest_dir})"
      return 0
    fi
  fi

  local scheduled="no"
  if command -v gsettings >/dev/null 2>&1; then
    local cur_enabled
    cur_enabled="$(gsettings get org.gnome.shell enabled-extensions 2>/dev/null || echo "")"
    if [[ "$cur_enabled" == *"'${uuid}'"* ]]; then
      scheduled="yes"
    fi
  fi
  echo "GNOME extension: PENDING_RELOGIN (scheduled=${scheduled}, schema=${schema_state}, path=${dest_dir})"
}
