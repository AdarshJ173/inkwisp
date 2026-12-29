#!/usr/bin/env python3
"""Isolated headless GNOME Shell 51 verification for Inkwisp's real `copilot.js`.

Spawns a completely private `dbus-run-session` + `gnome-shell --headless` instance
with `GSETTINGS_BACKEND=memory` (zero changes to the user's live desktop or settings,
zero `/dev/input` or `/dev/uinput` access), loads the real `copilot.js` and
`copilot-state.js` ESM modules inside GNOME Shell 51, and injects exact verified
ASUS ProArt PX13 evdev keycode sequences (`125, 42, 193` = `KEY_LEFTMETA`,
`KEY_LEFTSHIFT`, `KEY_F23`, plus `583` = `KEY_ASSISTANT` and unrelated chords) via
`org.gnome.Mutter.RemoteDesktop`.

Run:
    python3 dock/tests/test_copilot_isolated_shell.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EXT_SRC_DIR = REPO_ROOT / "dock" / "gnome-extension" / "inkwisp-dock@inkwisp.app"


def build_probe_extension(tmp_dir: Path, log_path: Path) -> str:
    uuid = "inkwisp-copilot-test@inkwisp.test"
    ext_dir = tmp_dir / "data" / "gnome-shell" / "extensions" / uuid
    ext_dir.mkdir(parents=True, exist_ok=True)

    # Copy our real production modules directly into the isolated test extension
    shutil.copy2(EXT_SRC_DIR / "copilot-state.js", ext_dir / "copilot-state.js")
    shutil.copy2(EXT_SRC_DIR / "copilot.js", ext_dir / "copilot.js")

    (ext_dir / "metadata.json").write_text(
        json.dumps(
            {
                "uuid": uuid,
                "name": "Inkwisp Copilot Isolated Test",
                "description": "Isolated headless GNOME Shell 51 verification harness for copilot.js",
                "shell-version": ["51"],
            }
        ),
        encoding="utf-8",
    )

    extension_js = f"""
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {{ Extension }} from 'resource:///org/gnome/shell/extensions/extension.js';
import {{ CopilotController }} from './copilot.js';

const LOG_PATH = {json.dumps(str(log_path))};

function emit(obj) {{
    const line = JSON.stringify({{ ts_ms: Math.round(GLib.get_monotonic_time() / 1000), ...obj }}) + '\\n';
    const file = Gio.File.new_for_path(LOG_PATH);
    const stream = file.append_to(Gio.FileCreateFlags.NONE, null);
    stream.write_all(line, null);
    stream.close(null);
}}

export default class CopilotIsolatedTestExtension extends Extension {{
    enable() {{
        this._dockState = 'idle';
        this._controller = new CopilotController({{
            settings: null,
            getDockState: () => this._dockState,
            onStart: info => {{
                this._dockState = 'listening';
                emit({{ kind: 'copilot_start', ...info }});
            }},
            onStop: info => {{
                this._dockState = 'idle';
                emit({{ kind: 'copilot_stop', ...info }});
            }},
            onCancel: info => {{
                this._dockState = 'idle';
                emit({{ kind: 'copilot_cancel', ...info }});
            }},
            onHandsFreeChanged: active => {{
                emit({{ kind: 'copilot_hands_free', active }});
            }},
        }});
        this._controller.enable();

        // Watch stage events ONLY to verify unrelated keys pass through and Copilot never leaks
        this._stageId = global.stage.connect('captured-event', (_stage, ev) => {{
            const t = ev.type();
            if (t === Clutter.EventType.KEY_PRESS || t === Clutter.EventType.KEY_RELEASE) {{
                const code = ev.get_key_code();
                // Log only F23(201), Assistant(591), S(39), A(38) to verify swallow vs pass-through
                if (code === 201 || code === 591 || code === 39 || code === 38) {{
                    emit({{
                        kind: t === Clutter.EventType.KEY_PRESS ? 'stage_press' : 'stage_release',
                        code,
                        state: ev.get_state(),
                    }});
                }}
            }}
            return Clutter.EVENT_PROPAGATE;
        }});

        this._overviewId = Main.overview.connect('showing', () => {{
            emit({{ kind: 'overview_showing' }});
        }});

        // Hide startup overview cleanly and emit ready once settled in NORMAL mode
        GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {{
            Main.overview.hide();
            emit({{
                kind: 'ready',
                bound: this._controller.isBound,
                grabbed: this._controller.grabbedAccelerators,
            }});
            return GLib.SOURCE_REMOVE;
        }});
    }}

    disable() {{
        if (this._stageId) {{
            global.stage.disconnect(this._stageId);
            this._stageId = 0;
        }}
        if (this._overviewId) {{
            Main.overview.disconnect(this._overviewId);
            this._overviewId = 0;
        }}
        if (this._controller) {{
            this._controller.disable();
            emit({{ kind: 'disabled', bound: this._controller.isBound }});
            this._controller = null;
        }}
    }}
}}
"""
    (ext_dir / "extension.js").write_text(extension_js, encoding="utf-8")
    return uuid


def run_isolated_session(tmp_dir: Path, ext_uuid: str, log_path: Path) -> list[dict]:
    driver_code = f"""
import os, sys, time, json, subprocess
import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio, GLib

env = os.environ.copy()
env['XDG_DATA_HOME'] = {json.dumps(str(tmp_dir / 'data'))}
env['XDG_CONFIG_HOME'] = {json.dumps(str(tmp_dir / 'config'))}
env['XDG_CACHE_HOME'] = {json.dumps(str(tmp_dir / 'cache'))}
env['GSETTINGS_BACKEND'] = 'memory'
env['MUTTER_DEBUG_DUMMY_MODE_SPECS'] = '1280x720@60'

shell = subprocess.Popen(
    ['gnome-shell', '--headless', '--virtual-monitor', '1280x720'],
    env=env,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
deadline = time.time() + 18
while time.time() < deadline:
    try:
        res = bus.call_sync(
            'org.gnome.Shell.Extensions', '/org/gnome/Shell/Extensions',
            'org.gnome.Shell.Extensions', 'ListExtensions',
            None, None, Gio.DBusCallFlags.NONE, 2000, None
        )
        if {json.dumps(ext_uuid)} in res.unpack()[0]:
            break
    except Exception:
        pass
    time.sleep(0.2)

bus.call_sync(
    'org.gnome.Shell.Extensions', '/org/gnome/Shell/Extensions',
    'org.gnome.Shell.Extensions', 'EnableExtension',
    GLib.Variant('(s)', ({json.dumps(ext_uuid)},)), None, Gio.DBusCallFlags.NONE, 5000, None
)

log_path = {json.dumps(str(log_path))}
for _ in range(80):
    if os.path.exists(log_path) and '"ready"' in open(log_path, encoding='utf-8').read():
        break
    time.sleep(0.1)

# Wait for headless startup overview animation to finish so Main.actionMode == NORMAL
time.sleep(1.5)

rd_session_path = bus.call_sync(
    'org.gnome.Mutter.RemoteDesktop', '/org/gnome/Mutter/RemoteDesktop',
    'org.gnome.Mutter.RemoteDesktop', 'CreateSession',
    None, None, Gio.DBusCallFlags.NONE, 5000, None
).unpack()[0]
bus.call_sync(
    'org.gnome.Mutter.RemoteDesktop', rd_session_path,
    'org.gnome.Mutter.RemoteDesktop.Session', 'Start',
    None, None, Gio.DBusCallFlags.NONE, 5000, None
)

def mark(phase_name):
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(json.dumps({{'kind': 'marker', 'phase': phase_name}}) + '\\n')

def key(evdev_code, pressed):
    bus.call_sync(
        'org.gnome.Mutter.RemoteDesktop', rd_session_path,
        'org.gnome.Mutter.RemoteDesktop.Session', 'NotifyKeyboardKeycode',
        GLib.Variant('(ub)', (evdev_code, pressed)), None, Gio.DBusCallFlags.NONE, 5000, None
    )

def copilot_down():
    key(125, True); key(42, True); key(193, True)

def copilot_up():
    key(193, False); key(42, False); key(125, False)

# Phase 1: Press & hold 650ms (triggers OS key auto-repeat -> MUST suppress repeats!)
mark('hold_650ms')
copilot_down()
time.sleep(0.65)
copilot_up()
time.sleep(0.15)

# Phase 2: Single quick tap (75ms) -> MUST cancel silently after 340ms, ZERO stop!
mark('single_short_tap')
copilot_down()
time.sleep(0.075)
copilot_up()
time.sleep(0.45)

# Phase 3: Double-tap latch hands-free -> stray single tap (ignored) -> double-tap unlatch
mark('double_tap_latch')
copilot_down(); time.sleep(0.075); copilot_up()
time.sleep(0.095)
copilot_down(); time.sleep(0.075); copilot_up()
time.sleep(0.15)

mark('stray_tap_while_hands_free')
copilot_down(); time.sleep(0.075); copilot_up()
time.sleep(0.45)

mark('double_tap_unlatch')
copilot_down(); time.sleep(0.075); copilot_up()
time.sleep(0.095)
copilot_down(); time.sleep(0.075); copilot_up()
time.sleep(0.15)

# Phase 4: Reversed release order (Super -> Shift -> F23) after 320ms hold!
mark('reversed_release')
copilot_down()
time.sleep(0.32)
key(125, False); key(42, False); key(193, False)
time.sleep(0.15)

# Phase 5: Standalone KEY_ASSISTANT (evdev 583) hold 320ms
mark('standalone_assistant')
key(583, True)
time.sleep(0.32)
key(583, False)
time.sleep(0.15)

# Phase 6: Unrelated keys MUST NEVER trigger Copilot and MUST pass through
mark('unrelated_keys')
# Bare F23 (TouchpadOff) without Super+Shift
key(193, True); time.sleep(0.04); key(193, False); time.sleep(0.05)
# Super+Shift+S (evdev 31 -> XKB 39)
key(125, True); key(42, True); key(31, True); time.sleep(0.04)
key(31, False); key(42, False); key(125, False); time.sleep(0.05)
# Plain letter 'a' (evdev 30 -> XKB 38)
key(30, True); time.sleep(0.04); key(30, False); time.sleep(0.10)

# Phase 7: Disable extension cleanly
mark('disable')
bus.call_sync(
    'org.gnome.Shell.Extensions', '/org/gnome/Shell/Extensions',
    'org.gnome.Shell.Extensions', 'DisableExtension',
    GLib.Variant('(s)', ({json.dumps(ext_uuid)},)), None, Gio.DBusCallFlags.NONE, 5000, None
)
time.sleep(0.15)

bus.call_sync(
    'org.gnome.Mutter.RemoteDesktop', rd_session_path,
    'org.gnome.Mutter.RemoteDesktop.Session', 'Stop',
    None, None, Gio.DBusCallFlags.NONE, 5000, None
)
shell.terminate()
try:
    shell.wait(timeout=5)
except subprocess.TimeoutExpired:
    shell.kill()
"""

    res = subprocess.run(
        ["dbus-run-session", "--", sys.executable, "-c", driver_code],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Headless GNOME Shell driver failed (rc={res.returncode}):\n{res.stderr}")
    if not log_path.exists():
        raise RuntimeError(f"No event log produced by probe extension.\nSTDERR:\n{res.stderr}")

    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def partition_by_phase(events: list[dict]) -> dict[str, list[dict]]:
    phases: dict[str, list[dict]] = {"startup": []}
    current = "startup"
    for ev in events:
        if ev.get("kind") == "marker":
            current = ev["phase"]
            phases.setdefault(current, [])
        else:
            phases.setdefault(current, []).append(ev)
    return phases


def assert_eq(actual, expected, msg):
    if actual != expected:
        raise AssertionError(f"{msg}: expected {expected!r}, got {actual!r}")


def main() -> int:
    tmp_dir = Path(tempfile.mkdtemp(prefix="inkwisp-copilot-e2e-"))
    log_path = tmp_dir / "events.jsonl"
    try:
        ext_uuid = build_probe_extension(tmp_dir, log_path)
        events = run_isolated_session(tmp_dir, ext_uuid, log_path)
        phases = partition_by_phase(events)

        print("Running isolated GNOME Shell 51.2 verification for real copilot.js...")

        # Startup check
        ready_ev = next((e for e in phases["startup"] if e.get("kind") == "ready"), None)
        assert ready_ev is not None, "extension did not emit ready"
        assert ready_ev["bound"] is True, "CopilotController failed to bind accelerators"
        assert "<Super><Shift>0xc9" in ready_ev["grabbed"], f"missing <Super><Shift>0xc9 in {ready_ev['grabbed']}"
        print(f"  PASS  startup bound accelerators: {ready_ev['grabbed']}")

        # Phase 1: 650ms hold with auto-repeat suppression
        p1 = phases["hold_650ms"]
        p1_starts = [e for e in p1 if e["kind"] == "copilot_start"]
        p1_stops = [e for e in p1 if e["kind"] == "copilot_stop"]
        p1_leaks = [e for e in p1 if e["kind"] in ("stage_press", "stage_release", "overview_showing")]
        assert_eq(len(p1_starts), 1, "650ms hold must start exactly once (repeats suppressed)")
        assert_eq(len(p1_stops), 1, "650ms hold must stop exactly once on release")
        assert_eq(p1_stops[0].get("mode"), "hold", "650ms hold stop mode")
        assert_eq(p1_leaks, [], "650ms hold must swallow chord with zero stage/overview leaks")
        print("  PASS  hold_650ms: immediate start, auto-repeats suppressed, clean stop, zero leaks")

        # Phase 2: single quick tap -> silent cancel, zero stop
        p2 = phases["single_short_tap"]
        p2_starts = [e for e in p2 if e["kind"] == "copilot_start"]
        p2_stops = [e for e in p2 if e["kind"] == "copilot_stop"]
        p2_cancels = [e for e in p2 if e["kind"] == "copilot_cancel"]
        assert_eq(len(p2_starts), 1, "short tap starts provisionally")
        assert_eq(len(p2_stops), 0, "short tap MUST NEVER emit stop/transcription")
        assert_eq(len(p2_cancels), 1, "short tap cancels cleanly")
        assert_eq(p2_cancels[0].get("reason"), "short_tap", "short tap cancel reason")
        print("  PASS  single_short_tap: silent cancel (short_tap), zero bogus transcription")

        # Phase 3a: double-tap latches hands-free
        p3a = phases["double_tap_latch"]
        assert_eq(len([e for e in p3a if e["kind"] == "copilot_start"]), 1, "double-tap reuses capture (no restart)")
        assert_eq(len([e for e in p3a if e["kind"] == "copilot_cancel"]), 0, "double-tap never cancels")
        assert_eq(len([e for e in p3a if e["kind"] == "copilot_stop"]), 0, "double-tap stays recording")
        hf_on = [e for e in p3a if e["kind"] == "copilot_hands_free" and e.get("active") is True]
        assert_eq(len(hf_on), 1, "double-tap emits hands_free=true")
        print("  PASS  double_tap_latch: hands-free latched cleanly without stream restart")

        # Phase 3b: stray single tap while latched hands-free -> ignored
        p3b = phases["stray_tap_while_hands_free"]
        assert_eq([e for e in p3b if e["kind"].startswith("copilot_")], [], "stray tap while hands-free ignored")
        print("  PASS  stray_tap_while_hands_free: completely ignored, recording uninterrupted")

        # Phase 3c: second double-tap ends and delivers
        p3c = phases["double_tap_unlatch"]
        hf_off = [e for e in p3c if e["kind"] == "copilot_hands_free" and e.get("active") is False]
        p3c_stops = [e for e in p3c if e["kind"] == "copilot_stop"]
        assert_eq(len(hf_off), 1, "unlatch emits hands_free=false")
        assert_eq(len(p3c_stops), 1, "unlatch emits stop once")
        assert_eq(p3c_stops[0].get("mode"), "hands_free", "unlatch stop mode")
        print("  PASS  double_tap_unlatch: hands-free ended and delivered cleanly")

        # Phase 4: reversed release order (Super -> Shift -> F23)
        p4 = phases["reversed_release"]
        assert_eq(len([e for e in p4 if e["kind"] == "copilot_start"]), 1, "reversed release started once")
        assert_eq(len([e for e in p4 if e["kind"] == "copilot_stop"]), 1, "reversed release caught by active-hold guard")
        print("  PASS  reversed_release: active-hold guard caught orphaned keycode 201 release cleanly")

        # Phase 5: standalone KEY_ASSISTANT (583)
        p5 = phases["standalone_assistant"]
        assert_eq(len([e for e in p5 if e["kind"] == "copilot_start"]), 1, "KEY_ASSISTANT started once")
        assert_eq(len([e for e in p5 if e["kind"] == "copilot_stop"]), 1, "KEY_ASSISTANT stopped once")
        print("  PASS  standalone_assistant (evdev 583): clean press & release")

        # Phase 6: unrelated keys pass through untouched
        p6 = phases["unrelated_keys"]
        p6_copilot = [e for e in p6 if e["kind"].startswith("copilot_")]
        assert_eq(p6_copilot, [], "unrelated keys must NEVER trigger Copilot")
        passed_codes = {e["code"] for e in p6 if e["kind"] == "stage_press"}
        assert {201, 39, 38}.issubset(passed_codes), f"expected bare F23(201), S(39), A(38) pass-through, got {passed_codes}"
        print("  PASS  unrelated_keys: bare F23, Super+Shift+S, and normal typing never swallowed")

        # Phase 7: clean synchronous disable
        p7 = phases["disable"]
        dis_ev = next((e for e in p7 if e.get("kind") == "disabled"), None)
        assert dis_ev is not None and dis_ev["bound"] is False, "extension did not cleanly unbind on disable()"
        print("  PASS  disable(): synchronous ungrab & cleanup verified")

        print("\nAll isolated GNOME Shell 51.2 Copilot E2E checks PASSED!")
        return 0
    except Exception as exc:
        print(f"\nFAIL: {exc}", file=sys.stderr)
        if log_path.exists():
            print("--- Raw Event Log ---", file=sys.stderr)
            print(log_path.read_text(encoding="utf-8"), file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
