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
elif [[ "${1:-}" == "--real-native" ]]; then
  MODE="real-native"
fi

ORIG_HOME="${HOME}"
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
IS_REAL=0
NATIVE_ONLY=0
if [[ "$MODE" == "real-native" ]]; then
  [[ -f "${REPO_ROOT}/Cargo.toml" && -f "${REPO_ROOT}/native/manifest.json" && -f "${REPO_ROOT}/dock/gnome-extension/${INKWISP_EXT_UUID}/extension.js" ]] \
    || fail "--real-native requested, but Cargo.toml / native/ / dock/ are not all present."
  TEST_REPO="$REPO_ROOT"
  IS_REAL=1
  NATIVE_ONLY=1
  if [[ -z "${INKWISP_BINARY:-}" && -x "${REPO_ROOT}/target/release/inkwisp" ]]; then
    export INKWISP_BINARY="${REPO_ROOT}/target/release/inkwisp"
  fi
  if [[ -z "${INKWISP_NATIVE_BINARY:-}" && -x "${ORIG_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine" ]]; then
    export INKWISP_NATIVE_BINARY="${ORIG_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine"
  fi
  pass "Running isolated native-only packaging test against real repo components"
elif [[ "$MODE" != "fixture" \
      && -f "${REPO_ROOT}/Cargo.toml" \
      && ( -f "${REPO_ROOT}/engine/pyproject.toml" || -f "${REPO_ROOT}/engine/scripts/install_env.sh" ) \
      && -f "${REPO_ROOT}/dock/gnome-extension/${INKWISP_EXT_UUID}/metadata.json" \
      && -f "${REPO_ROOT}/dock/gnome-extension/${INKWISP_EXT_UUID}/extension.js" ]]; then
  TEST_REPO="$REPO_ROOT"
  IS_REAL=1
  if [[ -z "${INKWISP_BINARY:-}" && -x "${REPO_ROOT}/target/release/inkwisp" ]]; then
    export INKWISP_BINARY="${REPO_ROOT}/target/release/inkwisp"
  fi
  if [[ -z "${INKWISP_NATIVE_BINARY:-}" && -x "${ORIG_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine" ]]; then
    export INKWISP_NATIVE_BINARY="${ORIG_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine"
  fi
  pass "Running isolated packaging test against real repo components"
else
  [[ "$MODE" != "real" ]] || fail "--real requested, but Cargo.toml / engine/ / dock/ are not all present yet."
  TEST_REPO="${TMP_ROOT}/repo"
  mkdir -p "$TEST_REPO"
  cp -a "${REPO_ROOT}/install.sh" "${REPO_ROOT}/uninstall.sh" "${REPO_ROOT}/packaging" "${REPO_ROOT}/desktop" "$TEST_REPO/"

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
    [[ "${2:-}" == "--quantization" && -n "${3:-}" ]]
    mkdir -p "${INKWISP_MODELS_DIR}/stub-model"
    printf 'stub-model-data\n' >"${INKWISP_MODELS_DIR}/stub-model/model.${3}.onnx"
    ;;
  verify)
    [[ "${2:-}" == "--quantization" && -n "${3:-}" ]]
    [[ -f "${INKWISP_MODELS_DIR}/stub-model/model.${3}.onnx" ]]
    ;;
  *)
    echo "inkwisp-engine-stub ok"
    ;;
esac
EOW
chmod +x "${INKWISP_ENGINE_VENV}/bin/inkwisp-engine"
EOF
  chmod +x "${TEST_REPO}/engine/scripts/install_env.sh"

  # Stub native/build.sh and native/fetch-models.sh
  mkdir -p "${TEST_REPO}/native"
  cat >"${TEST_REPO}/native/build.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
INSTALL_BIN=""
BUILD_DIR=""
VULKAN=""
CUDA=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --install-bin) INSTALL_BIN="$2"; shift 2 ;;
    --build-dir) BUILD_DIR="$2"; shift 2 ;;
    --vulkan=*) VULKAN="${1#--vulkan=}"; shift ;;
    --cuda=*) CUDA="${1#--cuda=}"; shift ;;
    *) shift ;;
  esac
done
[[ -n "$INSTALL_BIN" && -n "$BUILD_DIR" ]]
mkdir -p "$(dirname "$INSTALL_BIN")" "$BUILD_DIR"
printf 'vulkan=%s cuda=%s\n' "$VULKAN" "$CUDA" >"${BUILD_DIR}/build-flags.txt"
cat >"$INSTALL_BIN" <<EOB
#!/usr/bin/env bash
echo "inkwisp-native-engine-stub vulkan=${VULKAN} cuda=${CUDA}"
EOB
chmod +x "$INSTALL_BIN"
EOF
  chmod +x "${TEST_REPO}/native/build.sh"

  cat >"${TEST_REPO}/native/fetch-models.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
VAR="${1:-q8_0}"
MODEL_DIR="${INKWISP_MODELS_DIR}/cohere-transcribe-2.0-nano-gguf"
mkdir -p "$MODEL_DIR"
printf 'stub-gguf-%s\n' "$VAR" >"${MODEL_DIR}/cohere-transcribe-2.0-nano-${VAR^^}.gguf"
EOF
  chmod +x "${TEST_REPO}/native/fetch-models.sh"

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
assert_absent "${XDG_CONFIG_HOME}/inkwisp/config.toml"
pass "install.sh --dry-run performs zero filesystem writes"

# Test strict validation rejects mismatched backend/device/variant combinations.
assert_invalid_opts() {
  if "${TEST_REPO}/install.sh" --prefix "$PREFIX" --no-enable --dry-run "$@" >/dev/null 2>&1; then
    fail "Expected invalid options to fail: $*"
  fi
}
assert_invalid_opts --backend onnx --device vulkan
assert_invalid_opts --backend onnx --variant q8_0
assert_invalid_opts --backend native --variant fp32
assert_invalid_opts --backend native --device hybrid
assert_invalid_opts --backend tinyasr --device cuda
assert_invalid_opts --backend tinyasr --variant fp16
assert_invalid_opts --cuda --device cpu
pass "Unambiguous backend/device/variant validation rejects mismatched combinations"

# Helper to verify TOML [engine] values cleanly.
assert_config_engine() {
  local cfg_path="$1"
  local want_backend="$2"
  local want_device="$3"
  local want_quant="$4"
  python3 - "$cfg_path" "$want_backend" "$want_device" "$want_quant" <<'PY'
import sys
import tomllib

path, wb, wd, wq = sys.argv[1:5]
with open(path, "rb") as fh:
    data = tomllib.load(fh)
eng = data.get("engine") or {}
got = (eng.get("backend"), eng.get("device"), eng.get("quantization"))
want = (wb, wd, wq)
if got != want:
    raise SystemExit(f"{path} [engine] mismatch: got {got!r}, expected {want!r}")
PY
}

# Test fresh install (with systemd unit verification).
# In --real mode skip remote model download so validation stays fast and offline.
if [[ "$NATIVE_ONLY" == "0" ]]; then
FRESH_FLAGS=(--prefix "$PREFIX" --no-enable)
if [[ "$IS_REAL" == "1" ]]; then
  FRESH_FLAGS+=(--skip-model-download)
fi
INKWISP_INIT_SYSTEM=systemd "${TEST_REPO}/install.sh" "${FRESH_FLAGS[@]}"
assert_exec "${PREFIX}/bin/inkwisp"
assert_exec "${PREFIX}/bin/inkwisp-engine"
assert_file "${XDG_CONFIG_HOME}/inkwisp/config.toml"
assert_config_engine "${XDG_CONFIG_HOME}/inkwisp/config.toml" "onnx" "cpu" "int8"
assert_file "${XDG_DATA_HOME}/inkwisp/install-manifest.env"
assert_file "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"
assert_absent "${XDG_CONFIG_HOME}/autostart/inkwisp.desktop"
assert_file "${XDG_DATA_HOME}/applications/app.inkwisp.Inkwisp.desktop"
assert_file "${XDG_DATA_HOME}/inkwisp/desktop/main.js"
grep -Fqx "Exec=\"${PREFIX}/bin/inkwisp\" window" "${XDG_DATA_HOME}/applications/app.inkwisp.Inkwisp.desktop" || fail "Launcher must open the standalone window"
assert_file "${XDG_DATA_HOME}/icons/hicolor/scalable/apps/inkwisp.svg"
assert_file "${XDG_DATA_HOME}/icons/hicolor/symbolic/apps/inkwisp-symbolic.svg"
assert_file "${XDG_CONFIG_HOME}/fish/completions/inkwisp.fish"
assert_file "${XDG_DATA_HOME}/bash-completion/completions/inkwisp"

# Verify systemd unit avoids After/WantedBy cycle on graphical-session.target
# and enforces resilient graphical-session background restart policy.
if grep -qE '^After=.*graphical-session\.target' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service"; then
  fail "inkwisp.service must not list graphical-session.target in After= when WantedBy=graphical-session.target"
fi
grep -qx 'PartOf=graphical-session.target' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service" || fail "inkwisp.service missing PartOf=graphical-session.target"
grep -qx 'WantedBy=graphical-session.target' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service" || fail "inkwisp.service missing WantedBy=graphical-session.target"
grep -qx 'Restart=always' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service" || fail "inkwisp.service missing Restart=always"
grep -qx 'RestartSec=2' "${XDG_CONFIG_HOME}/systemd/user/inkwisp.service" || fail "inkwisp.service missing RestartSec=2"

# Verify GNOME extension files, extra modules, prefs.js, and compiled schema.
EXT_DEST="${XDG_DATA_HOME}/gnome-shell/extensions/${INKWISP_EXT_UUID}"
assert_file "${EXT_DEST}/metadata.json"
assert_file "${EXT_DEST}/extension.js"
assert_file "${EXT_DEST}/prefs.js"
assert_file "${EXT_DEST}/schemas/gschemas.compiled"
for js_src in "${TEST_REPO}/dock/gnome-extension/${INKWISP_EXT_UUID}"/*.js; do
  [[ -f "$js_src" ]] || continue
  assert_file "${EXT_DEST}/$(basename "$js_src")"
done
shortcut="$(gsettings --schemadir "${EXT_DEST}/schemas" get "$INKWISP_EXT_SCHEMA_ID" toggle-shortcut)"
[[ "$shortcut" == "['<Super><Alt>v']" ]] || fail "Unexpected compiled schema shortcut: $shortcut"
pass "Fresh isolated install verified (binary, venv, systemd unit, desktop/icons, GNOME extension + schema, completions)"

# In --real mode validate installed worker CLI info matches manifest & XDG paths,
# and verify read-only `inkwisp doctor --json` resolves the isolated install cleanly.
if [[ "$IS_REAL" == "1" ]]; then
  engine_info="$("${PREFIX}/bin/inkwisp-engine" info --json)"
  python3 - "$engine_info" "${REPO_ROOT}/engine/models/manifest.json" "${XDG_CACHE_HOME}/inkwisp/models" <<'PY'
import json
import sys

info = json.loads(sys.argv[1])
manifest = json.loads(open(sys.argv[2], "r", encoding="utf-8").read())
expected_models_dir = sys.argv[3]

if info.get("models_dir") != expected_models_dir:
    raise SystemExit(f"models_dir mismatch: {info.get('models_dir')} != {expected_models_dir}")
model_key = info.get("model_key")
if model_key not in manifest.get("models", {}):
    raise SystemExit(f"model_key {model_key!r} missing from manifest.json")
expected_rev = manifest["models"][model_key]["revision"]
if info.get("revision") != expected_rev:
    raise SystemExit(f"revision mismatch: {info.get('revision')} != {expected_rev}")
if not info.get("available_providers"):
    raise SystemExit("available_providers is empty")
if not info.get("onnxruntime_version"):
    raise SystemExit("onnxruntime_version is empty")
PY
  pass "Installed inkwisp-engine info --json matches manifest.json and isolated XDG_CACHE_HOME"

  doctor_json="$("${PREFIX}/bin/inkwisp" doctor --json || true)"
  python3 - "$doctor_json" "${XDG_DATA_HOME}/inkwisp/venv/bin/inkwisp-engine" "${PREFIX}/bin/inkwisp-engine" <<'PY'
import json
import sys

doc = json.loads(sys.argv[1])
expected_bins = {sys.argv[2], sys.argv[3]}
raw = json.dumps(doc)
if not any(b in raw for b in expected_bins):
    raise SystemExit(f"inkwisp doctor did not resolve isolated engine binary ({expected_bins}): {raw}")
PY
  pass "Installed inkwisp doctor --json resolves isolated engine binary (read-only)"

  # Verify Copilot and focus modules + all 7 declared schema keys are installed.
  for req_js in extension.js prefs.js copilot.js copilot-state.js focus.js bridge.js protocol.js renderer.js state.js; do
    assert_file "${EXT_DEST}/${req_js}"
  done
  for key in copilot-key-enabled toggle-shortcut idle-visibility indicator-detail motion-mode monitor-mode delivery-mode socket-path; do
    gsettings --schemadir "${EXT_DEST}/schemas" get "$INKWISP_EXT_SCHEMA_ID" "$key" >/dev/null \
      || fail "Compiled schema missing key: $key"
  done
  copilot_enabled="$(gsettings --schemadir "${EXT_DEST}/schemas" get "$INKWISP_EXT_SCHEMA_ID" copilot-key-enabled)"
  [[ "$copilot_enabled" == "true" ]] || fail "Expected copilot-key-enabled=true, got: $copilot_enabled"
  assert_file "${EXT_DEST}/bindings.js"
  pass "GNOME extension modules and eight schema keys validated"
fi
fi

# Test ONNX CUDA install auto-pairs device=cuda and quantization=fp16 (never cpu/int8) in fixture mode.
if [[ "$IS_REAL" == "0" ]]; then
  CUDA_HOME="${TMP_ROOT}/home-cuda"
  mkdir -p "$CUDA_HOME"
  HOME="$CUDA_HOME" \
  XDG_CONFIG_HOME="${CUDA_HOME}/.config" \
  XDG_DATA_HOME="${CUDA_HOME}/.local/share" \
  XDG_CACHE_HOME="${CUDA_HOME}/.cache" \
  XDG_STATE_HOME="${CUDA_HOME}/.local/state" \
  INKWISP_INIT_SYSTEM=systemd \
    "${TEST_REPO}/install.sh" --prefix "${CUDA_HOME}/.local" --cuda --no-enable >/dev/null
  assert_config_engine "${CUDA_HOME}/.config/inkwisp/config.toml" "onnx" "cuda" "fp16"
  assert_file "${CUDA_HOME}/.cache/inkwisp/models/stub-model/model.fp16.onnx"
  pass "ONNX --cuda install unambiguously pairs device=cuda with quantization=fp16"
fi

# Test Native Vulkan Q8_0 / Q4_K_M install (ZERO Python venv created!) + --reconfigure + clean uninstall.
NAT_HOME="${TMP_ROOT}/home-native"
mkdir -p "$NAT_HOME"
NAT_PREFIX="${NAT_HOME}/.local"
NAT_ENV=(
  env
  HOME="$NAT_HOME"
  XDG_CONFIG_HOME="${NAT_HOME}/.config"
  XDG_DATA_HOME="${NAT_HOME}/.local/share"
  XDG_CACHE_HOME="${NAT_HOME}/.cache"
  XDG_STATE_HOME="${NAT_HOME}/.local/state"
  INKWISP_INIT_SYSTEM=systemd
)

if [[ "$IS_REAL" == "0" || -x "${REPO_ROOT}/native/build.sh" || -n "${INKWISP_NATIVE_BINARY:-}" ]]; then
  NAT_FLAGS=(--prefix "$NAT_PREFIX" --backend native --device vulkan:dgpu --variant q8_0 --no-enable)
  if [[ "$IS_REAL" == "1" ]]; then
    NAT_FLAGS+=(--skip-model-download)
  fi
  "${NAT_ENV[@]}" "${TEST_REPO}/install.sh" "${NAT_FLAGS[@]}"
  assert_exec "${NAT_PREFIX}/bin/inkwisp"
  assert_file "${NAT_HOME}/.local/share/inkwisp/desktop/models.js"
  assert_exec "${NAT_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine"
  assert_exec "${NAT_PREFIX}/bin/inkwisp-native-engine"
  assert_absent "${NAT_HOME}/.local/share/inkwisp/venv"
  assert_absent "${NAT_PREFIX}/bin/inkwisp-engine"
  assert_config_engine "${NAT_HOME}/.config/inkwisp/config.toml" "native" "vulkan:dgpu" "q8_0"
  if [[ "$IS_REAL" == "0" ]]; then
    assert_file "${NAT_HOME}/.cache/inkwisp/models/cohere-transcribe-2.0-nano-gguf/cohere-transcribe-2.0-nano-Q8_0.gguf"
    grep -qx 'vulkan=on cuda=off' "${NAT_HOME}/.cache/inkwisp/native-build/build-flags.txt" \
      || fail "Native Vulkan install passed wrong build flags"
  else
    # Verify real native worker info --json matches native/manifest.json and isolated XDG_CACHE_HOME,
    # and verify inkwisp doctor --json resolves the isolated native binary + all 9 Copilot/dock modules.
    nat_info="$("${NAT_ENV[@]}" "${NAT_PREFIX}/bin/inkwisp-native-engine" info --json)"
    python3 - "$nat_info" "${REPO_ROOT}/native/manifest.json" "${NAT_HOME}/.cache/inkwisp/models" <<'PY'
import json
import sys

info = json.loads(sys.argv[1])
manifest = json.loads(open(sys.argv[2], "r", encoding="utf-8").read())
expected_models_dir = sys.argv[3]

if info.get("backend") != "native":
    raise SystemExit(f"unexpected backend: {info.get('backend')!r}")
if info.get("models_dir") != expected_models_dir:
    raise SystemExit(f"models_dir mismatch: {info.get('models_dir')} != {expected_models_dir}")
if info.get("gguf_revision") != manifest["model"]["gguf_revision"]:
    raise SystemExit(f"gguf_revision mismatch: {info.get('gguf_revision')} != {manifest['model']['gguf_revision']}")
if not info.get("backends_available", {}).get("vulkan"):
    raise SystemExit("native worker missing Vulkan backend")
PY
    nat_doc="$("${NAT_ENV[@]}" PATH="${NAT_PREFIX}/bin:/usr/bin:/bin" "${NAT_PREFIX}/bin/inkwisp" doctor --json || true)"
    python3 - "$nat_doc" "${NAT_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine" <<'PY'
import json
import sys

doc = json.loads(sys.argv[1])
eng = [c for c in doc.get("checks", []) if c.get("name") == "engine_binary"]
if not eng or eng[0].get("status") != "ok" or sys.argv[2] not in eng[0].get("detail", ""):
    raise SystemExit(f"native doctor check failed: {eng}")
PY
    NAT_EXT_DEST="${NAT_HOME}/.local/share/gnome-shell/extensions/${INKWISP_EXT_UUID}"
    for req_js in extension.js prefs.js copilot.js copilot-state.js focus.js bridge.js protocol.js renderer.js state.js; do
      assert_file "${NAT_EXT_DEST}/${req_js}"
    done
    assert_file "${NAT_EXT_DEST}/schemas/gschemas.compiled"
    pass "Real native worker info --json, doctor discovery, and all 9 Copilot/dock modules verified"
  fi
  pass "Native Vulkan Q8_0 install verified with zero Python venv"

  # Test --reconfigure updates [engine] to Q4_K_M while preserving other settings.
  cat >"${NAT_HOME}/.config/inkwisp/config.toml" <<'EOF'
# User note preserved
[engine]
backend = "native"
device = "vulkan:dgpu"
quantization = "q8_0"
language = "en"

[audio]
min_speech_ms = 150
EOF
  NAT_RECONF_FLAGS=(--prefix "$NAT_PREFIX" --backend native --device vulkan --variant q4_k_m --reconfigure --no-enable)
  if [[ "$IS_REAL" == "1" ]]; then
    NAT_RECONF_FLAGS+=(--skip-model-download)
  fi
  "${NAT_ENV[@]}" "${TEST_REPO}/install.sh" "${NAT_RECONF_FLAGS[@]}"
  assert_config_engine "${NAT_HOME}/.config/inkwisp/config.toml" "native" "vulkan" "q4_k_m"
  grep -qx 'language = "en"' "${NAT_HOME}/.config/inkwisp/config.toml" || fail "--reconfigure dropped [engine].language"
  grep -qx 'min_speech_ms = 150' "${NAT_HOME}/.config/inkwisp/config.toml" || fail "--reconfigure dropped [audio] section"
  pass "Native Vulkan Q4_K_M --reconfigure updates [engine] cleanly while preserving user config"

  # Test native default uninstall removes worker binary & build cache while preserving GGUF models & config.
  mkdir -p "${NAT_HOME}/.cache/inkwisp/models/cohere-transcribe-2.0-nano-gguf"
  printf 'gguf-sentinel\n' >"${NAT_HOME}/.cache/inkwisp/models/cohere-transcribe-2.0-nano-gguf/sentinel.gguf"
  "${NAT_ENV[@]}" "${TEST_REPO}/uninstall.sh" --no-live
  assert_absent "${NAT_PREFIX}/bin/inkwisp-native-engine"
  assert_absent "${NAT_HOME}/.local/share/inkwisp/desktop"
  assert_absent "${NAT_HOME}/.local/share/inkwisp/bin/inkwisp-native-engine"
  assert_absent "${NAT_HOME}/.cache/inkwisp/native-build"
  assert_file "${NAT_HOME}/.config/inkwisp/config.toml"
  assert_file "${NAT_HOME}/.cache/inkwisp/models/cohere-transcribe-2.0-nano-gguf/sentinel.gguf"
  "${NAT_ENV[@]}" "${TEST_REPO}/uninstall.sh" --no-live --purge
  assert_absent "${NAT_HOME}/.cache/inkwisp"
  assert_absent "${NAT_HOME}/.config/inkwisp"
  pass "Native uninstall removes binary + build cache while preserving/purging GGUF models cleanly"
  "${NAT_ENV[@]}" "${TEST_REPO}/install.sh" --prefix "$NAT_PREFIX" --backend tinyasr --no-gnome-extension --skip-model-download --no-enable
  assert_config_engine "${NAT_HOME}/.config/inkwisp/config.toml" "tinyasr" "cpu" "int4"
  assert_file "${NAT_HOME}/.local/share/inkwisp/desktop/main.js"
  assert_absent "${NAT_HOME}/.local/share/inkwisp/venv"
  assert_absent "${NAT_HOME}/.local/share/gnome-shell/extensions/${INKWISP_EXT_UUID}"
  "${NAT_ENV[@]}" "${TEST_REPO}/uninstall.sh" --no-live --purge
  pass "Standalone TinyASR install needs no venv, native engine or GNOME Shell"
fi

if [[ "$NATIVE_ONLY" == "1" ]]; then
  if command -v fish >/dev/null 2>&1; then
    fish -c "'${TEST_REPO}/install.sh' --help >/dev/null"
    fish -c "'${TEST_REPO}/uninstall.sh' --help >/dev/null"
    pass "install.sh and uninstall.sh run cleanly from fish shell"
  fi
  echo "ALL ISOLATED NATIVE PACKAGING TESTS PASSED."
  exit 0
fi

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
