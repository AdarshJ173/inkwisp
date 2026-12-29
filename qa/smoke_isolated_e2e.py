#!/usr/bin/env python3
"""Minimal isolated end-to-end desktop QA smoke test for Inkwisp.

Modes:
- selfcheck: Validates the isolated headless GNOME Shell 51 + no-hardware PipeWire
  + RemoteDesktop (evdev 125,42,193) + GTK4 target harness end-to-end without
  requiring the compiled Inkwisp daemon/extension yet.
- app:       Runs against the real Inkwisp release binary, real GNOME Shell 51
  extension (`inkwisp-dock@inkwisp.app`), and real ONNX engine (or --engine-bin).
- auto:      Uses `app` when both real binary and real extension exist; otherwise
  runs `selfcheck` and reports that real release binaries are still pending.

Safety guarantees:
- Never touches the live desktop session, live clipboard, real microphone, real
  dconf database, or /dev/uinput.
- Explicitly separates simulated evdev input from physical-hardware verification.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from qa.harness.isolated_env import (  # noqa: E402
    ASUS_COPILOT_EVDEV,
    IsolatedDesktopSession,
    find_public_speech_wav,
    generate_tone_wav,
)

EXPECTED_LIBRISPEECH_REF = "CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS"
EXTENSION_UUID = "inkwisp-dock@inkwisp.app"


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _create_probe_extension(session: IsolatedDesktopSession) -> str:
    """Create a temporary probe extension inside the isolated sandbox for harness selfcheck."""
    uuid = "qa-harness-probe@inkwisp.app"
    ext_dir = session.extensions_dir / uuid
    (ext_dir / "schemas").mkdir(parents=True, exist_ok=True)
    (ext_dir / "metadata.json").write_text(
        json.dumps(
            {
                "uuid": uuid,
                "name": "Inkwisp QA Harness Probe",
                "description": "Self-check probe for isolated headless GNOME Shell 51 QA",
                "shell-version": ["51"],
                "settings-schema": "org.gnome.shell.extensions.inkwisp-qa-probe",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (ext_dir / "schemas" / "org.gnome.shell.extensions.inkwisp-qa-probe.gschema.xml").write_text(
        """<schemalist>
  <schema id="org.gnome.shell.extensions.inkwisp-qa-probe" path="/org/gnome/shell/extensions/inkwisp-qa-probe/">
    <key name="toggle-shortcut" type="as">
      <default>['&lt;Super&gt;&lt;Alt&gt;v']</default>
    </key>
  </schema>
</schemalist>
""",
        encoding="utf-8",
    )
    session.run_cmd(["glib-compile-schemas", str(ext_dir / "schemas")], check=True)
    (ext_dir / "extension.js").write_text(
        """import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE_XML = `
<node>
  <interface name="app.inkwisp.QAHarnessProbe">
    <method name="Ping"><arg type="s" direction="out" name="reply"/></method>
    <method name="GetEvents"><arg type="s" direction="out" name="json"/></method>
    <method name="ClearEvents"/>
    <method name="GetSuperAltVCount"><arg type="i" direction="out" name="count"/></method>
    <method name="Deliver">
      <arg type="s" direction="in" name="text"/>
      <arg type="s" direction="in" name="chord"/>
      <arg type="s" direction="out" name="status"/>
    </method>
  </interface>
</node>`;

export default class QAHarnessProbe extends Extension {
    enable() {
        this._events = [];
        this._superAltV = 0;
        this._settings = this.getSettings();
        Main.wm.addKeybinding(
            'toggle-shortcut',
            this._settings,
            Meta.KeyBindingFlags.NONE,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW,
            () => { this._superAltV++; }
        );
        this._sig = global.stage.connect('captured-event', (_actor, ev) => {
            const t = ev.type();
            if (t === Clutter.EventType.KEY_PRESS || t === Clutter.EventType.KEY_RELEASE) {
                this._events.push({
                    type: t === Clutter.EventType.KEY_PRESS ? 'press' : 'release',
                    code: ev.get_key_code(),
                    sym: ev.get_key_symbol(),
                    mod: ev.get_state(),
                });
            }
            return Clutter.EVENT_PROPAGATE;
        });
        const seat = global.stage.get_context().get_backend().get_default_seat();
        this._vkb = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
        this._dbus.export(Gio.DBus.session, '/app/inkwisp/QAHarnessProbe');
    }

    Ping() { return 'ok'; }
    GetEvents() { return JSON.stringify(this._events); }
    ClearEvents() { this._events = []; }
    GetSuperAltVCount() { return this._superAltV; }

    Deliver(text, chord) {
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
        if (chord === 'copy_only') {
            return 'copied';
        }
        const now = GLib.get_monotonic_time();
        const KEY_LEFTCTRL = 29;
        const KEY_LEFTSHIFT = 42;
        const KEY_V = 47;
        if (chord === 'ctrl_shift_v') {
            this._vkb.notify_key(now, KEY_LEFTCTRL, Clutter.KeyState.PRESSED);
            this._vkb.notify_key(now + 10000, KEY_LEFTSHIFT, Clutter.KeyState.PRESSED);
            this._vkb.notify_key(now + 20000, KEY_V, Clutter.KeyState.PRESSED);
            this._vkb.notify_key(now + 30000, KEY_V, Clutter.KeyState.RELEASED);
            this._vkb.notify_key(now + 40000, KEY_LEFTSHIFT, Clutter.KeyState.RELEASED);
            this._vkb.notify_key(now + 50000, KEY_LEFTCTRL, Clutter.KeyState.RELEASED);
            return 'pasted_ctrl_shift_v';
        }
        this._vkb.notify_key(now, KEY_LEFTCTRL, Clutter.KeyState.PRESSED);
        this._vkb.notify_key(now + 10000, KEY_V, Clutter.KeyState.PRESSED);
        this._vkb.notify_key(now + 20000, KEY_V, Clutter.KeyState.RELEASED);
        this._vkb.notify_key(now + 30000, KEY_LEFTCTRL, Clutter.KeyState.RELEASED);
        return 'pasted_ctrl_v';
    }

    disable() {
        Main.wm.removeKeybinding('toggle-shortcut');
        if (this._sig) {
            global.stage.disconnect(this._sig);
            this._sig = null;
        }
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
        this._vkb = null;
        this._settings = null;
    }
}
""",
        encoding="utf-8",
    )
    return uuid


def _call_probe(session: IsolatedDesktopSession, method: str, *args: str) -> str:
    cmd = [
        "gdbus",
        "call",
        "--session",
        "--dest",
        "org.gnome.Shell",
        "--object-path",
        "/app/inkwisp/QAHarnessProbe",
        "--method",
        f"app.inkwisp.QAHarnessProbe.{method}",
        *args,
    ]
    res = session.run_cmd(cmd, timeout_s=5.0, check=False)
    if res.returncode != 0:
        gs_log = (session.root / "logs" / "gnome-shell.log").read_text(
            encoding="utf-8", errors="replace"
        )
        raise RuntimeError(
            f"Probe call {method} failed (rc={res.returncode}): {res.stderr.strip()}\n"
            f"--- gnome-shell.log tail ---\n{gs_log[-1200:]}"
        )
    return res.stdout.strip()


def _wait_probe_ready(session: IsolatedDesktopSession, timeout_s: float = 10.0) -> str:
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        try:
            return _call_probe(session, "Ping")
        except Exception as e:
            last_err = str(e)
            time.sleep(0.2)
    raise RuntimeError(f"QA probe extension did not become ready: {last_err}")


def run_harness_selfcheck(wav_path: Optional[Path], keep_tmp: bool) -> dict:
    """Prove the complete isolated desktop smoke pipeline before real binaries land."""
    results: dict = {
        "mode": "harness_selfcheck",
        "input_kind": "simulated_evdev_remote_desktop",
        "physical_hardware_verified": False,
        "checks": {},
        "passed": False,
    }

    with IsolatedDesktopSession(keep_tmp_on_failure=keep_tmp) as session:
        # 1. PipeWire zero-hardware check
        sources = session.assert_zero_hardware_audio_devices()
        results["checks"]["pipewire_zero_hardware"] = {
            "pass": "inkwisp_fake_mic" in sources,
            "sources": sources,
        }

        # 2. Boot headless GNOME Shell 51 with probe extension
        probe_uuid = _create_probe_extension(session)
        session.start_gnome_shell(enabled_extensions=[probe_uuid])
        ping = _wait_probe_ready(session)
        results["checks"]["headless_gnome_shell_51"] = {
            "pass": "'ok'" in ping,
            "wayland_display": session.wayland_display,
        }

        # 3. Launch focused GTK4 editable target
        editable = session.launch_dummy_target(mode="editable")
        ed_state = editable.wait_for_focus(timeout_s=5.0)
        assert ed_state.get("focused"), f"Editable window did not focus: {ed_state}"

        # 4. Simulated ASUS Copilot press & hold (125,42,193) + release (193,42,125) + Super+Alt+V
        session._ensure_remote_desktop_session()
        _call_probe(session, "ClearEvents")
        session.inject_asus_copilot_hold(hold_s=0.25, repeat_count=0)
        time.sleep(0.2)
        raw_ev = _call_probe(session, "GetEvents")
        start_i = raw_ev.find("[")
        end_i = raw_ev.rfind("]") + 1
        stage_events = json.loads(raw_ev[start_i:end_i].replace('\\"', '"'))
        ed_keys = editable.read_state().get("key_events", [])
        # Under GNOME Shell 51 Wayland, ungrabbed KEY_PRESS events route to the focused
        # Wayland client while KEY_RELEASE arrives on global.stage captured-event.
        press_codes = [e["keycode"] for e in ed_keys if e["type"] == "press"] or [
            e["code"] for e in stage_events if e["type"] == "press"
        ]
        release_codes = [e["keycode"] for e in ed_keys if e["type"] == "release"] or [
            e["code"] for e in stage_events if e["type"] == "release"
        ]
        # XKB keycode = evdev + 8 -> (133, 50, 201)
        expected_xkb = [c + 8 for c in ASUS_COPILOT_EVDEV]
        copilot_ok = (
            press_codes[:3] == expected_xkb
            and release_codes[-3:] == list(reversed(expected_xkb))
        )
        results["checks"]["simulated_asus_copilot_125_42_193"] = {
            "pass": copilot_ok,
            "expected_xkb_order": expected_xkb,
            "press_codes": press_codes,
            "release_codes": release_codes,
        }
        assert copilot_ok, f"Copilot sequence mismatch: {results['checks']['simulated_asus_copilot_125_42_193']}"

        # Ensure Overview didn't stay open after ungrabbed Super_L release
        session.run_cmd(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell",
                "--object-path",
                "/org/gnome/Shell",
                "--method",
                "org.freedesktop.DBus.Properties.Set",
                "org.gnome.Shell",
                "OverviewActive",
                "<false>",
            ],
            timeout_s=3.0,
        )
        time.sleep(0.25)

        session.inject_super_alt_v()
        time.sleep(0.15)
        sav = _call_probe(session, "GetSuperAltVCount")
        results["checks"]["simulated_super_alt_v"] = {"pass": "(1,)" in sav, "raw": sav}
        assert "(1,)" in sav, f"Super+Alt+V did not fire: {sav}"

        # 5. Synthetic mic speech capture + mic-off privacy verification
        speech_wav = wav_path or find_public_speech_wav()
        sample_source = "librispeech_cc_by_4_0"
        if speech_wav is None:
            speech_wav = generate_tone_wav(session.root / "run" / "fallback_tone.wav", 1.2)
            sample_source = "synthetic_440hz_fallback"

        cap_wav = session.root / "run" / "captured.wav"
        rec_proc = session._spawn(
            [
                "pw-record",
                "--rate=16000",
                "--channels=1",
                "--format=s16",
                str(cap_wav),
            ],
            "pw-record.log",
        )
        time.sleep(0.25)
        streams_during = session.active_mic_streams()
        session.feed_wav(speech_wav, timeout_s=15.0)
        time.sleep(0.15)
        rec_proc.terminate()
        rec_proc.wait(timeout=3)
        time.sleep(0.2)
        streams_after = session.active_mic_streams()

        with wave.open(str(cap_wav), "rb") as w:
            raw_pcm = w.readframes(w.getnframes())
        samples = struct.unpack(f"<{len(raw_pcm)//2}h", raw_pcm) if raw_pcm else ()
        peak = max((abs(s) for s in samples), default=0)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0

        mic_ok = (
            len(streams_during["pipewire_input_streams"]) >= 1
            and len(streams_after["pipewire_input_streams"]) == 0
            and len(streams_after["pulse_source_outputs"]) == 0
            and peak > 500
            and rms > 50.0
        )
        results["checks"]["synthetic_mic_capture_and_privacy"] = {
            "pass": mic_ok,
            "sample_source": sample_source,
            "captured_frames": len(samples),
            "peak": peak,
            "rms": round(rms, 1),
            "streams_during": streams_during["pipewire_input_streams"],
            "streams_after": streams_after,
        }
        assert mic_ok, f"Mic capture/privacy failed: {results['checks']['synthetic_mic_capture_and_privacy']}"

        # 6. Clipboard + Editable GTK4 paste
        sample_text = "Concord returned to its place amidst the tents."
        _call_probe(session, "Deliver", sample_text, "ctrl_v")
        ed_after = editable.wait_for_text(sample_text, timeout_s=4.0)
        clip = session.read_clipboard()
        editable_ok = ed_after.get("text") == sample_text and clip == sample_text
        results["checks"]["editable_paste_and_clipboard"] = {
            "pass": editable_ok,
            "pasted_matches": ed_after.get("text") == sample_text,
            "clipboard_matches": clip == sample_text,
        }
        assert editable_ok, f"Editable paste/clipboard failed: {ed_after} clip={clip!r}"
        editable.close()

        # 7. Terminal target receives Ctrl+Shift+V (and NOT plain Ctrl+V)
        term = session.launch_dummy_target(mode="terminal")
        term.wait_for_focus(timeout_s=5.0)
        term_text = "terminal paste check"
        _call_probe(session, "Deliver", term_text, "ctrl_shift_v")
        term_after = term.wait_for_text(term_text, timeout_s=4.0)
        term_ok = (
            term_after.get("text") == term_text
            and term_after.get("terminal_pasted_via_ctrl_shift_v") is True
            and term_after.get("terminal_received_plain_ctrl_v") is False
        )
        results["checks"]["terminal_ctrl_shift_v"] = {
            "pass": term_ok,
            "pasted_via_ctrl_shift_v": term_after.get("terminal_pasted_via_ctrl_shift_v"),
            "received_plain_ctrl_v": term_after.get("terminal_received_plain_ctrl_v"),
        }
        assert term_ok, f"Terminal Ctrl+Shift+V failed: {term_after}"
        term.close()

        # 8. Non-editable readonly target -> copy_only (zero accidental shortcuts)
        ro = session.launch_dummy_target(mode="readonly")
        time.sleep(0.4)
        ro_text = "copy only safe text"
        _call_probe(session, "Deliver", ro_text, "copy_only")
        time.sleep(0.35)
        ro_state = ro.read_state()
        ro_clip = session.read_clipboard()
        ro_ok = ro_clip == ro_text and len(ro_state.get("key_events", [])) == 0
        results["checks"]["readonly_copy_only_no_shortcuts"] = {
            "pass": ro_ok,
            "clipboard_matches": ro_clip == ro_text,
            "unexpected_key_events": len(ro_state.get("key_events", [])),
        }
        assert ro_ok, f"Readonly safety check failed: state={ro_state} clip={ro_clip!r}"
        ro.close()

        # 9. Verify real host dconf database was never modified
        session.assert_host_dconf_untouched()
        results["checks"]["host_dconf_untouched"] = {"pass": True}

    results["passed"] = all(c["pass"] for c in results["checks"].values())
    return results


def _find_release_binary(explicit: Optional[str]) -> Optional[Path]:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    for rel in ("target/release/inkwisp", "target/debug/inkwisp"):
        p = REPO_ROOT / rel
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _find_extension_dir() -> Optional[Path]:
    p = REPO_ROOT / "dock" / "gnome-extension" / EXTENSION_UUID
    if (p / "extension.js").is_file() and (p / "metadata.json").is_file():
        return p
    return None


def run_app_smoke(
    bin_path: Path,
    ext_dir: Path,
    wav_path: Optional[Path],
    engine_bin: Optional[str],
    keep_tmp: bool,
) -> dict:
    """Run the minimal isolated E2E smoke path against the real Inkwisp daemon + GNOME 51 extension."""
    results: dict = {
        "mode": "real_app_smoke",
        "input_kind": "simulated_evdev_remote_desktop",
        "physical_hardware_verified": False,
        "binary": str(bin_path.relative_to(REPO_ROOT))
        if bin_path.is_relative_to(REPO_ROOT)
        else bin_path.name,
        "extension_uuid": EXTENSION_UUID,
        "checks": {},
        "passed": False,
    }

    speech_wav = wav_path or find_public_speech_wav()
    if speech_wav is None:
        raise RuntimeError(
            "Public LibriSpeech WAV not found; run `python3 bench/prepare_corpus.py` or pass --wav"
        )

    with IsolatedDesktopSession(keep_tmp_on_failure=keep_tmp) as session:
        # 1. Verify isolated PipeWire has zero physical hardware
        sources = session.assert_zero_hardware_audio_devices()
        results["checks"]["pipewire_zero_hardware"] = {
            "pass": "inkwisp_fake_mic" in sources,
            "sources": sources,
        }

        # 2. Install & enable real GNOME 51 extension inside isolated XDG_DATA_HOME
        session.install_extension_from_dir(ext_dir, EXTENSION_UUID)
        session.start_gnome_shell(enabled_extensions=[EXTENSION_UUID])
        ext_info = session.run_cmd(
            ["gnome-extensions", "info", EXTENSION_UUID], timeout_s=5.0
        )
        ext_active = ext_info.returncode == 0 and (
            "ACTIVE" in ext_info.stdout or "ENABLED" in ext_info.stdout
        )
        results["checks"]["extension_enabled_active"] = {
            "pass": ext_active,
            "returncode": ext_info.returncode,
        }
        assert ext_active, f"Extension not active:\n{ext_info.stdout}\n{ext_info.stderr}"

        # 3. Start real Inkwisp daemon pointing to isolated control socket
        daemon_env = {}
        if engine_bin:
            daemon_env["INKWISP_ENGINE_BIN"] = engine_bin
        daemon_proc = session._spawn(
            [str(bin_path), "daemon", "--socket", str(session.control_socket)],
            "inkwisp-daemon.log",
            extra_env=daemon_env,
        )

        # Wait for socket creation and check permissions (0700 dir, 0600 socket)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if session.control_socket.exists():
                break
            if daemon_proc.poll() is not None:
                log = (session.root / "logs" / "inkwisp-daemon.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                raise RuntimeError(f"inkwisp daemon exited early:\n{log[-1500:]}")
            time.sleep(0.15)
        assert session.control_socket.exists(), "control.sock was not created"

        dir_mode = stat.S_IMODE(session.control_socket.parent.stat().st_mode)
        sock_mode = stat.S_IMODE(session.control_socket.stat().st_mode)
        perms_ok = (dir_mode & 0o077) == 0 and (sock_mode & 0o077) == 0
        results["checks"]["socket_permissions"] = {
            "pass": perms_ok,
            "dir_mode": oct(dir_mode),
            "sock_mode": oct(sock_mode),
        }
        assert perms_ok, f"Insecure socket perms: dir={oct(dir_mode)} sock={oct(sock_mode)}"

        # Give extension time to subscribe over control.sock
        time.sleep(0.8)
        status_res = session.run_cmd(
            [str(bin_path), "status", "--json"], timeout_s=5.0
        )
        results["checks"]["cli_status"] = {
            "pass": status_res.returncode == 0,
            "returncode": status_res.returncode,
        }
        assert status_res.returncode == 0, f"inkwisp status failed: {status_res.stderr}"

        # Verify idle mic-off privacy before dictation
        idle_streams = session.active_mic_streams()
        idle_mic_ok = (
            len(idle_streams["pipewire_input_streams"]) == 0
            and len(idle_streams["pulse_source_outputs"]) == 0
        )
        results["checks"]["idle_mic_off_before"] = {
            "pass": idle_mic_ok,
            "streams": idle_streams,
        }
        assert idle_mic_ok, f"Mic active while idle: {idle_streams}"

        # 4. Focus editable GTK4 target, press & hold simulated Copilot (125,42,193),
        #    feed LibriSpeech WAV into fake mic, release, verify paste + clipboard!
        editable = session.launch_dummy_target(mode="editable")
        editable.wait_for_focus(timeout_s=5.0)
        time.sleep(0.3)

        # Press Copilot key (125, 42, 193) and hold while playing public speech WAV
        rd_sess = session._ensure_remote_desktop_session()
        import dbus as _dbus  # already imported by harness

        for code in ASUS_COPILOT_EVDEV:
            rd_sess.NotifyKeyboardKeycode(_dbus.UInt32(code), True)
            time.sleep(0.01)

        time.sleep(0.35)
        streams_during = session.active_mic_streams()
        # Simulate key repeat while held + play WAV into fake mic
        play_proc = session.feed_wav_async(speech_wav)
        for _ in range(3):
            time.sleep(0.2)
            rd_sess.NotifyKeyboardKeycode(_dbus.UInt32(ASUS_COPILOT_EVDEV[-1]), True)
        play_proc.wait(timeout=15)
        time.sleep(0.2)

        # Release Copilot key (193, 42, 125)
        for code in reversed(ASUS_COPILOT_EVDEV):
            rd_sess.NotifyKeyboardKeycode(_dbus.UInt32(code), False)
            time.sleep(0.01)

        # Wait for transcription + paste into editable target
        deadline = time.monotonic() + 25.0
        pasted_text = ""
        while time.monotonic() < deadline:
            st = editable.read_state()
            if st.get("text", "").strip():
                pasted_text = st["text"]
                break
            time.sleep(0.2)

        clip_text = session.read_clipboard()
        streams_after = session.active_mic_streams()

        norm_pasted = _normalize_text(pasted_text)
        norm_clip = _normalize_text(clip_text)
        has_expected_words = (
            ("concord" in norm_pasted and "tents" in norm_pasted)
            if engine_bin is None
            else len(norm_pasted) > 0
        )
        no_trailing_newline = not pasted_text.endswith("\n") and not pasted_text.endswith("\r")
        post_mic_off = (
            len(streams_after["pipewire_input_streams"]) == 0
            and len(streams_after["pulse_source_outputs"]) == 0
        )

        results["checks"]["copilot_hold_speech_paste_clipboard"] = {
            "pass": bool(
                pasted_text
                and norm_pasted == norm_clip
                and has_expected_words
                and no_trailing_newline
                and post_mic_off
            ),
            "pasted_len": len(pasted_text),
            "clipboard_matches_pasted": norm_pasted == norm_clip,
            "expected_keywords_present": has_expected_words,
            "no_trailing_newline": no_trailing_newline,
            "streams_during": streams_during["pipewire_input_streams"],
            "streams_after": streams_after,
        }
        assert results["checks"]["copilot_hold_speech_paste_clipboard"]["pass"], (
            f"Real app smoke dictation check failed: "
            f"{results['checks']['copilot_hold_speech_paste_clipboard']}"
        )

        # Clean shutdown via CLI
        shut = session.run_cmd([str(bin_path), "shutdown"], timeout_s=5.0)
        results["checks"]["cli_shutdown"] = {
            "pass": shut.returncode == 0,
            "returncode": shut.returncode,
        }
        session.assert_host_dconf_untouched()
        results["checks"]["host_dconf_untouched"] = {"pass": True}

    results["passed"] = all(c["pass"] for c in results["checks"].values())
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inkwisp isolated headless GNOME 51 + PipeWire E2E smoke test"
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "selfcheck", "app"),
        default="auto",
        help="auto (default), selfcheck (harness verification), or app (real release E2E)",
    )
    parser.add_argument("--bin", dest="bin_path", default=None, help="Path to inkwisp binary")
    parser.add_argument("--engine-bin", default=None, help="Optional INKWISP_ENGINE_BIN override")
    parser.add_argument("--wav", default=None, help="Override speech WAV path")
    parser.add_argument("--keep-tmp", action="store_true", help="Keep /tmp sandbox on failure")
    args = parser.parse_args()

    wav_path = Path(args.wav) if args.wav else None
    bin_path = _find_release_binary(args.bin_path)
    ext_dir = _find_extension_dir()

    chosen_mode = args.mode
    if chosen_mode == "auto":
        chosen_mode = "app" if (bin_path and ext_dir) else "selfcheck"

    if chosen_mode == "app":
        if not bin_path or not ext_dir:
            print(
                json.dumps(
                    {
                        "mode": "real_app_smoke",
                        "passed": False,
                        "error": "Missing real binary or GNOME extension",
                        "binary_found": bool(bin_path),
                        "extension_found": bool(ext_dir),
                    },
                    indent=2,
                )
            )
            return 2
        report = run_app_smoke(bin_path, ext_dir, wav_path, args.engine_bin, args.keep_tmp)
    else:
        report = run_harness_selfcheck(wav_path, args.keep_tmp)

    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
