#!/usr/bin/env bash
# Isolated end-to-end packaging smoke test for Inkwisp.
# Runs strictly inside a temporary HOME and XDG tree; never touches live user
# settings, live systemd units, or live GNOME Shell configuration.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"

MODE="auto"
if [[ "${1:-}" == "--fixture" ]]; then
  MODE="fixture"
elif [[ "${1:-}" == "--real" ]]; then
  MODE="real"
fi

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

pass() { printf '[PASS] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
assert_file() { [[ -f "$1" ]] || fail "Expected file missing: $1"; }
assert_exec() { [[ -x "$1" ]] || fail "Expected executable missing: $1"; }
assert_absent() { [[ ! -e "$1" && ! -L "$1" ]] || fail "Expected path to be removed: $1"; }

# 1. Unit-test safe GSettings array helper (zero live GSettings writes).
# shellcheck source=packaging/lib/gnome_ext.sh
source "${REPO_ROOT}/packaging/lib/gnome_ext.sh"

out="$(inkwisp_gvariant_list_update add "inkwisp-dock@inkwisp.app" "@as []")"
[[ "$out" == "['inkwisp-dock@inkwisp.app']" ]] || fail "Add to empty failed: $out"

out="$(inkwisp_gvariant_list_update add "inkwisp-dock@inkwisp.app" "['other-a@ext', 'other-b@ext']")"
[[ "$out" == "['other-a@ext', 'other-b@ext', 'inkwisp-dock@inkwisp.app']" ]] || fail "Add preserving siblings failed: $out"

out="$(inkwisp_gvariant_list_update add "inkwisp-dock@inkwisp.app" "['other-a@ext', 'inkwisp-dock@inkwisp.app']")"
[[ "$out" == "['other-a@ext', 'inkwisp-dock@inkwisp.app']" ]] || fail "Idempotent add failed: $out"

out="$(inkwisp_gvariant_list_update remove "inkwisp-dock@inkwisp.app" "['other-a@ext', 'inkwisp-dock@inkwisp.app', 'other-b@ext']")"
[[ "$out" == "['other-a@ext', 'other-b@ext']" ]] || fail "Remove preserving siblings failed: $out"

out="$(inkwisp_gvariant_list_update remove "inkwisp-dock@inkwisp.app" "['inkwisp-dock@inkwisp.app']")"
[[ "$out" == "@as []" ]] || fail "Remove last item failed: $out"
pass "GSettings enabled-extensions array helper preserves sibling entries"

# 2. Prepare test repo (real repo if all components exist and mode != fixture,
#    otherwise an isolated temp copy with minimal realistic stubs).
TEST_REPO=""
if [[ "$MODE" != "fixture" \
      && -f "${REPO_ROOT}/Cargo.toml" \
      && ( -f "${REPO_ROOT}/engine/pyproject.toml" || -x "${REPO_ROOT}/engine/scripts/install_env.sh" ) \
      && -f "${REPO_ROOT}/dock/gnome-extension/${INKWISP_EXT_UUID}/metadata.json" \
      && -f "${REPO_ROOT}/dock/gnome-extension/${INKWISP_EXT_UUID}/extension.js" ]]; then
  TEST_REPO="$REPO_ROOT"
  pass "Running isolated packaging test against real repo components"
else
  [[ "$MODE" != "real" ]] || fail "--real requested, but Cargo.toml / engine/ / dock/ are not all present yet."
  TEST_REPO="${TMP_ROOT}/repo"
  mkdir -p "$TEST_REPO"
  cp -a "${REPO_ROOT}/install.sh" "${REPO_ROOT}/uninstall.sh" "${REPO_ROOT}/packaging" "$TEST_REPO/"

  # Stub compiled inkwisp binary (passed via INKWISP_BINARY).
  mkdir -p "${TEST_REPO}/stub-bin"
  cat >"${TEST_REPO}/stub-bin/inkwisp" <<'EOF'
#!/usr/bin/env bash
case "${1:-}" in
  completions)
    case "${2:-}" in
      fish) echo "complete -c inkwisp -f -a 'daemon toggle status doctor reload shutdown'" ;;
      bash) echo "_inkwisp() { COMPREPLY=(); }; complete -F _inkwisp inkwisp" ;;
      *) exit 1 ;;
    esac
    ;;
  *)
    echo "inkwisp-stub ok"
    ;;
esac
EOF
  chmod +x "${TEST_REPO}/stub-bin/inkwisp"
  export INKWISP_BINARY="${TEST_REPO}/stub-bin/inkwisp"

  # Stub engine/scripts/install_env.sh
  mkdir -p "${TEST_REPO}/engine/scripts"
  cat >"${TEST_REPO}/engine/scripts/install_env.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${INKWISP_ENGINE_VENV}/bin"
cat >"${INKWISP_ENGINE_VENV}/bin/inkwisp-engine" <<'EOW'
#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  download)
    mkdir -p "${INKWISP_MODELS_DIR}/stub-model"
    printf 'stub-model-data\n' >"${INKWISP_MODELS_DIR}/stub-model/model.int8.onnx"
    ;;
  verify)
    [[ -f "${INKWISP_MODELS_DIR}/stub-model/model.int8.onnx" ]]
    ;;
  *)
    echo "inkwisp-engine-stub ok"
    ;;
esac
EOW
chmod +x "${INKWISP_ENGINE_VENV}/bin/inkwisp-engine"
EOF
  chmod +x "${TEST_REPO}/engine/scripts/install_env.sh"

  # Stub GNOME 51 extension with extra JS modules, prefs.js, and GSettings schema.
  EXT_FIX="${TEST_REPO}/dock/gnome-extension/${INKWISP_EXT_UUID}"
  mkdir -p "${EXT_FIX}/schemas"
  cat >"${EXT_FIX}/metadata.json" <<'EOF'
{
  "uuid": "inkwisp-dock@inkwisp.app",
  "name": "Inkwisp Dock",
  "description": "Native bottom-edge dock for Inkwisp",
  "shell-version": ["48", "49", "50", "51"],
  "settings-schema": "org.gnome.shell.extensions.inkwisp-dock",
  "session-modes": ["user"],
  "version": 1
}
EOF
  for js in extension.js prefs.js renderer.js state.js protocol.js bridge.js copilot.js focus.js; do
    printf '// %s fixture\nexport default class Stub {}\n' "$js" >"${EXT_FIX}/${js}"
  done
  printf '.inkwisp-dock { background: #000; }\n' >"${EXT_FIX}/stylesheet.css"
  cat >"${EXT_FIX}/schemas/org.gnome.shell.extensions.inkwisp-dock.gschema.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.shell.extensions.inkwisp-dock" path="/org/gnome/shell/extensions/inkwisp-dock/">
    <key name="toggle-shortcut" type="as">
      <default>['&lt;Super&gt;&lt;Alt&gt;v']</default>
    </key>
    <key name="idle-visibility" type="s">
      <default>'subtle'</default>
    </key>
  </schema>
</schemalist>
EOF

  # Stub icons under assets/.
  mkdir -p "${TEST_REPO}/assets/icons/hicolor/scalable/apps" \
           "${TEST_REPO}/assets/icons/hicolor/symbolic/apps"
  printf '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="24"/></svg>\n' \
    >"${TEST_REPO}/assets/icons/hicolor/scalable/apps/inkwisp.svg"
  printf '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/></svg>\n' \
    >"${TEST_REPO}/assets/icons/hicolor/symbolic/apps/inkwisp-symbolic.svg"
  pass "Prepared isolated fixture repo in ${TEST_REPO}"
fi

# 3. Run completely isolated HOME / XDG environment.
ISO_HOME="${TMP_ROOT}/home"
mkdir -p "$ISO_HOME"
export HOME="$ISO_HOME"
export XDG_CONFIG_HOME="${ISO_HOME}/.config"
export XDG_DATA_HOME="${ISO_HOME}/.local/share"
export XDG_CACHE_HOME="${ISO_HOME}/.cache"
export XDG_STATE_HOME="${ISO_HOME}/.local/state"
export XDG_RUNTIME_DIR="${TMP_ROOT}/run"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 0700 "$XDG_RUNTIME_DIR"

PREFIX="${ISO_HOME}/.local"

# Test dry-run writes nothing.
"${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --dry-run >/dev/null
assert_absent "${PREFIX}/bin/inkwisp"
pass "install.sh --dry-run performs zero filesystem writes"

# Test fresh install (with systemd unit verification).
INKWISP_INIT_SYSTEM=systemd "${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable
assert_exec "${PREFIX}/bin/inkwisp"
assert_exec "${PREFIX}/bin/inkwisp-engine"
assert_file "${XDG_DATA_HOME}/inkwisp/install-manifest.env"
assert_file "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"
assert_absent "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
assert_file "${XDG_DATA_HOME}/applications/app.inkwisp.Inkwisp.desktop"
assert_file "${XDG_DATA_HOME}/icons/hicolor/scalable/apps/inkwisp.svg"
assert_file "${XDG_DATA_HOME}/icons/hicolor/symbolic/apps/inkwisp-symbolic.svg"
assert_file "${XDG_CONFIG_HOME}/fish/completions/inkwisp.fish"
assert_file "${XDG_DATA_HOME}/bash-completion/completions/inkwisp"

# Verify systemd unit avoids After/WantedBy cycle on graphical-session.target.
if grep -qE '^After=.*graphical-session\.target' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"; then
  fail "inkwisp.service must not list graphical-session.target in After= when WantedBy=graphical-session.target"
fi

# Verify GNOME extension files, extra modules, prefs.js, and compiled schema.
EXT_DEST="${XDG_DATA_HOME}/gnome-shell/extensions/${INKWISP_EXT_UUID}"
assert_file "${EXT_DEST}/metadata.json"
assert_file "${EXT_DEST}/extension.js"
assert_file "${EXT_DEST}/prefs.js"
assert_file "${EXT_DEST}/schemas/gschemas.compiled"
if [[ -f "${TEST_REPO}/dock/gnome-extension/${INKWISP_EXT_UUID}/copilot.js" ]]; then
  assert_file "${EXT_DEST}/copilot.js"
  assert_file "${EXT_DEST}/focus.js"
fi
shortcut="$(gsettings --schemadir "${EXT_DEST}/schemas" get "$INKWISP_EXT_SCHEMA_ID" toggle-shortcut)"
[[ "$shortcut" == "['<Super><Alt>v']" ]] || fail "Unexpected compiled schema shortcut: $shortcut"
pass "Fresh isolated install verified (binary, venv, systemd unit, desktop/icons, GNOME extension + schema, completions)"

# Test non-clobbering update (user config.toml & cached models survive reinstall).
mkdir -p "${XDG_CONFIG_HOME}/inkwisp" "${XDG_CACHE_HOME}/inkwisp/models/sentinel"
printf 'user_custom = true\n' >"${XDG_CONFIG_HOME}/inkwisp/config.toml"
printf 'cached-weight\n' >"${XDG_CACHE_HOME}/inkwisp/models/sentinel/weight.onnx"
INKWISP_INIT_SYSTEM=systemd "${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --skip-model-download
grep -qx 'user_custom = true' "${XDG_CONFIG_HOME}/inkwisp/config.toml" || fail "config.toml was clobbered on update"
grep -qx 'cached-weight' "${XDG_CACHE_HOME}/inkwisp/models/sentinel/weight.onnx" || fail "models were clobbered on update"
pass "Idempotent update preserves existing config.toml and cached models"

# Test autostart fallback when systemd --user is unavailable.
INKWISP_INIT_SYSTEM=autostart "${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --skip-model-download
assert_file "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
pass "XDG autostart fallback verified when systemd --user unavailable"

# Test --skip-systemd mode (used by headless GNOME QA harness).
rm -f "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service" "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
"${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --skip-model-download --skip-systemd
assert_absent "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"
assert_absent "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
assert_file "${EXT_DEST}/schemas/gschemas.compiled"
pass "--skip-systemd installs binaries and GNOME extension cleanly without service files"

# Test default uninstall preserves user config and models.
"${TEST_REPO}/uninstall.sh" --no-live
assert_absent "${PREFIX}/bin/inkwisp"
assert_absent "${PREFIX}/bin/inkwisp-engine"
assert_absent "${XDG_DATA_HOME}/inkwisp/venv"
assert_absent "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"
assert_absent "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
assert_absent "${XDG_DATA_HOME}/applications/app.inkwisp.Inkwisp.desktop"
assert_absent "${XDG_DATA_HOME}/icons/hicolor/scalable/apps/inkwisp.svg"
assert_absent "${XDG_DATA_HOME}/icons/hicolor/symbolic/apps/inkwisp-symbolic.svg"
assert_absent "${XDG_CONFIG_HOME}/fish/completions/inkwisp.fish"
assert_absent "${XDG_DATA_HOME}/bash-completion/completions/inkwisp"
assert_absent "${EXT_DEST}"
assert_file "${XDG_CONFIG_HOME}/inkwisp/config.toml"
assert_file "${XDG_CACHE_HOME}/inkwisp/models/sentinel/weight.onnx"
pass "Default uninstall removes all app artifacts while preserving config.toml and models"

# Test re-install + --purge removes everything cleanly, and double uninstall is idempotent.
INKWISP_INIT_SYSTEM=systemd "${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --skip-model-download
"${TEST_REPO}/uninstall.sh" --no-live --purge
assert_absent "${XDG_CONFIG_HOME}/inkwisp"
assert_absent "${XDG_CACHE_HOME}/inkwisp"
assert_absent "${XDG_DATA_HOME}/inkwisp"
assert_absent "${XDG_STATE_HOME}/inkwisp"
"${TEST_REPO}/uninstall.sh" --no-live --purge
pass "--purge uninstall removes all data/config/models and double uninstall is idempotent"

# Test invocation from fish shell (if installed).
if command -v fish >/dev/null 2>&1; then
  fish -c "'${TEST_REPO}/install.sh' --help >/dev/null"
  fish -c "'${TEST_REPO}/uninstall.sh' --help >/dev/null"
  pass "install.sh and uninstall.sh run cleanly from fish shell"
fi

echo "ALL ISOLATED PACKAGING TESTS PASSED."
