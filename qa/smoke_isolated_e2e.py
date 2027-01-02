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
import statistics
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
    find_public_silence_wav,
    find_public_speech_wav,
    generate_silence_wav,
    generate_tone_wav,
)

EXPECTED_LIBRISPEECH_REF = "CONCORD RETURNED TO ITS PLACE AMIDST THE TENTS"
EXPECTED_LONG_KEYWORDS = ("count", "shoulders", "partition", "tent", "restless", "limbs")
EVDEV_TYPING_ABC = (30, 48, 46)  # KEY_A, KEY_B, KEY_C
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


def _find_default_engine_bin(backend: str = "onnx") -> Optional[Path]:
    env_bin = os.environ.get("INKWISP_ENGINE_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    if backend == "native":
        for cand in (
            REPO_ROOT / "native" / "build" / "inkwisp-native-engine",
            Path.home() / ".local" / "share" / "inkwisp" / "bin" / "inkwisp-native-engine",
        ):
            if cand.is_file():
                return cand
        return None
    for cand in (
        Path.home() / ".local" / "share" / "inkwisp" / "venv" / "bin" / "inkwisp-engine",
        Path.home() / ".local" / "share" / "inkwisp" / "engine-venv" / "bin" / "inkwisp-engine",
    ):
        if cand.is_file():
            return cand
    return None


def _find_public_low_noise_wav() -> Optional[Path]:
    for cand in (
        Path(os.environ.get("INKWISP_BENCH_CORPUS_DIR", "")) / "wav" / "edge_low_noise_3p0s.wav",
        Path.home() / ".cache" / "inkwisp-bench" / "corpus" / "wav" / "edge_low_noise_3p0s.wav",
    ):
        if cand.is_file():
            return cand
    return None


def _find_default_models_dir() -> Optional[Path]:
    env_dir = os.environ.get("INKWISP_MODELS_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    cand = Path.home() / ".cache" / "inkwisp" / "models"
    if cand.is_dir():
        return cand
    return None


def _find_public_long_wav() -> Optional[Path]:
    for cand in (
        Path(os.environ.get("INKWISP_BENCH_CORPUS_DIR", "")) / "wav" / "ls_clean_01.wav",
        Path.home() / ".cache" / "inkwisp-bench" / "corpus" / "wav" / "ls_clean_01.wav",
    ):
        if cand.is_file():
            return cand
    return None


def _wav_duration_s(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        return round(wf.getnframes() / float(wf.getframerate()), 3)


def _get_status_json(session: IsolatedDesktopSession, bin_path: Path) -> dict:
    res = session.run_cmd([str(bin_path), "status", "--json"], timeout_s=5.0)
    if res.returncode != 0 or not res.stdout.strip():
        return {}
    raw = res.stdout.strip()
    s, e = raw.find("{"), raw.rfind("}") + 1
    return json.loads(raw[s:e]) if s != -1 and e > s else {}


def _wait_status(
    session: IsolatedDesktopSession,
    bin_path: Path,
    predicate,
    timeout_s: float = 30.0,
) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        last = _get_status_json(session, bin_path)
        if last and predicate(last):
            return last
        time.sleep(0.15)
    return last


def _percentile(vals: list[float], pct: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = (len(s) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(s[lo], 2)
    return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 2)


def _summarize_ms(vals: list[float]) -> dict:
    return {
        "n": len(vals),
        "min_ms": round(min(vals), 2) if vals else 0.0,
        "median_ms": round(statistics.median(vals), 2) if vals else 0.0,
        "mean_ms": round(statistics.mean(vals), 2) if vals else 0.0,
        "p95_ms": _percentile(vals, 95.0),
        "max_ms": round(max(vals), 2) if vals else 0.0,
    }


def run_app_smoke(
    bin_path: Path,
    ext_dir: Path,
    wav_path: Optional[Path],
    long_wav_path: Optional[Path],
    backend: str,
    engine_bin: Optional[str],
    models_dir: Optional[str],
    device: str,
    quantization: str,
    timed_runs: int,
    screenshots_dir: Optional[Path],
    keep_tmp: bool,
) -> dict:
    """Run full final-gate isolated E2E against real Inkwisp daemon + GNOME 51 extension."""
    speech_wav = wav_path or find_public_speech_wav()
    if speech_wav is None:
        raise RuntimeError(
            "Public LibriSpeech WAV not found; run `python3 bench/prepare_corpus.py` or pass --wav"
        )
    long_wav = long_wav_path or _find_public_long_wav()
    silence_wav = find_public_silence_wav()
    low_noise_wav = _find_public_low_noise_wav()
    resolved_engine = Path(engine_bin) if engine_bin else _find_default_engine_bin(backend)
    resolved_models = Path(models_dir) if models_dir else _find_default_models_dir()

    results: dict = {
        "mode": "real_app_e2e_final_gate",
        "environment": "isolated_headless_gnome_shell_51_fake_pipewire_mic",
        "input_kind": "simulated_evdev_remote_desktop_125_42_193",
        "physical_hardware_verified": False,
        "binary": str(bin_path.relative_to(REPO_ROOT))
        if bin_path.is_relative_to(REPO_ROOT)
        else bin_path.name,
        "extension_uuid": EXTENSION_UUID,
        "engine_config": {
            "backend": backend,
            "worker_name": resolved_engine.name if resolved_engine else None,
            "device": device,
            "quantization": quantization,
            "mode": "clean",
            "language": "en",
        },
        "fixtures": {
            "short_wav": speech_wav.name,
            "short_duration_s": _wav_duration_s(speech_wav),
            "long_wav": long_wav.name if long_wav else None,
            "long_duration_s": _wav_duration_s(long_wav) if long_wav else None,
            "silence_wav": silence_wav.name if silence_wav else "generated_silence_1p5s.wav",
            "low_noise_wav": low_noise_wav.name if low_noise_wav else None,
            "license": "CC BY 4.0 (LibriSpeech test-clean / OpenSLR 12)",
        },
        "screenshots": {},
        "timing_methodology": {
            "t0": "perf_counter immediately before simulated F23 key-up (193), including modifier releases (42, 125)",
            "paste_observation": "5 ms polling of GTK4 dummy target text buffer state file (not sub-ms profiler)",
            "clipboard_observation": "upper bound ('clipboard verified by') measured via wl-paste immediately after editor paste is observed (actual clipboard write precedes paste)",
        },
        "checks": {},
        "timings": {},
        "passed": False,
    }

    with IsolatedDesktopSession(
        enable_gnome_shell=True,
        enable_pipewire=True,
        enable_atspi=False,
        keep_tmp_on_failure=keep_tmp,
    ) as session:
        # 1. Verify isolated PipeWire has zero physical hardware
        sources = session.assert_zero_hardware_audio_devices()
        results["checks"]["pipewire_zero_hardware"] = {
            "pass": "inkwisp_fake_mic" in sources,
            "sources": sources,
        }

        # 2. Install & enable real GNOME 51 extension inside isolated XDG_DATA_HOME
        session.install_extension_from_dir(ext_dir, EXTENSION_UUID)
        enabled_exts = [EXTENSION_UUID]
        if screenshots_dir is not None:
            enabled_exts.append(session.install_qa_screenshot_helper())
        session.start_gnome_shell(enabled_extensions=enabled_exts)
        ext_info = session.run_cmd(
            ["gnome-extensions", "info", EXTENSION_UUID], timeout_s=5.0
        )
        ext_active = ext_info.returncode == 0 and (
            "State: ACTIVE" in ext_info.stdout or "ENABLED" in ext_info.stdout
        )
        results["checks"]["extension_enabled_active"] = {
            "pass": ext_active,
            "returncode": ext_info.returncode,
        }
        assert ext_active, f"Extension not active:\n{ext_info.stdout}\n{ext_info.stderr}"

        # Materialize RemoteDesktop virtual keyboard inside isolated GNOME Shell 51
        session._ensure_remote_desktop_session()

        # 3. Write isolated config.toml & start real Inkwisp daemon
        if silence_wav is None:
            silence_wav = generate_silence_wav(session.root / "run" / "generated_silence_1p5s.wav", 1.5)
        cfg_path = session.root / "config" / "inkwisp" / "config.toml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_lines = [
            "[engine]",
            f'backend = "{backend}"',
            f'device = "{device}"',
            f'quantization = "{quantization}"',
            'language = "en"',
            'mode = "clean"',
            "idle_unload_s = 0",
        ]
        if resolved_engine:
            cfg_lines.append(f'command = "{resolved_engine}"')
        if resolved_models:
            cfg_lines.append(f'models_dir = "{resolved_models}"')
        cfg_path.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
        session.env["INKWISP_CONFIG"] = str(cfg_path)
        session.env["INKWISP_BACKEND"] = backend
        if resolved_engine:
            session.env["INKWISP_ENGINE_BIN"] = str(resolved_engine)
        if resolved_models:
            session.env["INKWISP_MODELS_DIR"] = str(resolved_models)

        daemon_proc = session._spawn(
            [
                str(bin_path),
                "daemon",
                "--config",
                str(cfg_path),
                "--socket",
                str(session.control_socket),
            ],
            "inkwisp-daemon.log",
        )

        # Wait for socket creation & check 0700/0600 permissions
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if session.control_socket.exists():
                break
            if daemon_proc.poll() is not None:
                log = (session.root / "logs" / "inkwisp-daemon.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                raise RuntimeError(f"inkwisp daemon exited early:\n{log[-2000:]}")
            time.sleep(0.1)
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

        # Wait for BOTH engine_ready=True AND dock_connected=True
        ready_st = _wait_status(
            session,
            bin_path,
            lambda s: s.get("engine_ready") is True and s.get("dock_connected") is True,
            timeout_s=45.0,
        )
        conn_ok = (
            ready_st.get("engine_ready") is True
            and ready_st.get("dock_connected") is True
            and str(ready_st.get("state", "")).lower() == "idle"
        )
        results["checks"]["daemon_dock_and_engine_ready"] = {
            "pass": conn_ok,
            "provider": ready_st.get("provider"),
            "model_id": ready_st.get("model_id"),
            "device": ready_st.get("device"),
            "quantization": ready_st.get("quantization"),
            "cold_start_ms": round(float(ready_st.get("cold_start_ms") or 0.0), 2),
            "daemon_rss_kb": ready_st.get("daemon_rss_kb"),
            "engine_rss_kb": ready_st.get("engine_rss_kb"),
        }
        assert conn_ok, f"Daemon/dock/engine failed to become ready: {ready_st}"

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

        # 4. Unrelated keys NOT swallowed + single short tap suppression
        ed_guard = session.launch_dummy_target(
            mode="editable", title="Inkwisp QA Typing & Tap Guard"
        )
        ed_guard.wait_for_focus(timeout_s=5.0)
        time.sleep(0.35)
        for kc in EVDEV_TYPING_ABC:
            session.inject_key_chord((kc,), hold_s=0.02, step_delay_s=0.005)
            time.sleep(0.02)
        time.sleep(0.25)
        typed_text = ed_guard.read_state().get("text", "")
        st_after_abc = _get_status_json(session, bin_path)
        streams_after_abc = session.active_mic_streams()
        abc_ok = (
            typed_text == "abc"
            and st_after_abc.get("state") == "idle"
            and len(streams_after_abc["pipewire_input_streams"]) == 0
        )
        results["checks"]["unrelated_keys_not_swallowed"] = {
            "pass": abc_ok,
            "typed_text": typed_text,
            "daemon_state": st_after_abc.get("state"),
        }
        assert abc_ok, f"Unrelated keys affected: {results['checks']['unrelated_keys_not_swallowed']}"

        # Single short Copilot tap (<220ms, no 2nd tap) -> cancelled/suppressed, zero delivery!
        session.inject_asus_copilot_tap(hold_s=0.045)
        time.sleep(0.75)
        st_after_tap = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=5.0
        )
        streams_after_tap = session.active_mic_streams()
        text_after_tap = ed_guard.read_state().get("text", "")
        tap_ok = (
            st_after_tap.get("state") == "idle"
            and len(streams_after_tap["pipewire_input_streams"]) == 0
            and text_after_tap == "abc"
        )
        results["checks"]["single_short_tap_suppressed"] = {
            "pass": tap_ok,
            "daemon_state": st_after_tap.get("state"),
            "mic_streams": streams_after_tap["pipewire_input_streams"],
            "text_unchanged": text_after_tap == "abc",
        }
        assert tap_ok, f"Single short tap was not suppressed: {results['checks']['single_short_tap_suppressed']}"
        ed_guard.close()
        time.sleep(0.25)

        # 5. >=5 Timed Runs: Simulated ASUS Copilot Press & Hold (125,42,193) + key repeats
        #    + 3.505s CC BY 4.0 LibriSpeech `ls_clean_00.wav` -> release (193,42,125)
        #    Include modifier release, IPC, and GTK4 polling from the first key-up.
        hold_runs: list[dict] = []
        paste_times_ms: list[float] = []
        clip_times_ms: list[float] = []
        all_hold_pass = True

        for run_idx in range(1, max(1, timed_runs) + 1):
            win = session.launch_dummy_target(
                mode="editable",
                title=f"Inkwisp Isolated Notes — Run {run_idx}/{timed_runs}",
            )
            win.wait_for_focus(timeout_s=5.0)
            time.sleep(0.4)

            # Press and hold ASUS Copilot (125, 42, 193)
            session.inject_asus_copilot_press()
            st_listen = _wait_status(
                session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0
            )
            assert st_listen.get("state") == "listening", f"Run {run_idx} did not enter listening: {st_listen}"
            streams_during = session.active_mic_streams()

            # Feed 3.505s speech WAV while simulating key repeats on KEY_F23 (193)
            play_proc = session.feed_wav_async(speech_wav)
            session.inject_asus_copilot_repeat(count=3, interval_s=0.12)

            # Capture live isolated screenshot of active listening dock on Run 1!
            if run_idx == 1 and screenshots_dir is not None:
                time.sleep(0.8)
                shot_listen = screenshots_dir / "isolated_dock_listening.png"
                session.capture_isolated_screenshot(shot_listen)
                results["screenshots"]["listening"] = str(
                    shot_listen.relative_to(REPO_ROOT)
                    if shot_listen.is_relative_to(REPO_ROOT)
                    else shot_listen.name
                )

            play_proc.wait(timeout=20)
            time.sleep(0.12)

            # Release ASUS Copilot (193, 42, 125) and start exact stopwatch!
            t_release = session.inject_asus_copilot_release()

            # Poll GTK4 target state at 5ms intervals for exact paste arrival
            pasted_text = ""
            t_paste_ms = -1.0
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                cur = win.read_state().get("text", "")
                if cur.strip():
                    t_paste_ms = (time.perf_counter() - t_release) * 1000.0
                    pasted_text = cur
                    break
                time.sleep(0.005)

            # Immediately verify isolated clipboard confirmation (before screenshot I/O so timings stay pure)
            clip_text = session.read_clipboard()
            t_clip_ms = (time.perf_counter() - t_release) * 1000.0

            # Capture live isolated screenshot of pasted sentence + post-paste dock on Run 1
            if run_idx == 1 and screenshots_dir is not None and pasted_text:
                time.sleep(0.1)
                shot_pasted = screenshots_dir / "isolated_dock_pasted.png"
                session.capture_isolated_screenshot(shot_pasted)
                results["screenshots"]["pasted"] = str(
                    shot_pasted.relative_to(REPO_ROOT)
                    if shot_pasted.is_relative_to(REPO_ROOT)
                    else shot_pasted.name
                )

            time.sleep(0.15)
            streams_after = session.active_mic_streams()
            _wait_status(
                session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
            )
            win.close()

            norm_p = _normalize_text(pasted_text)
            norm_c = _normalize_text(clip_text)
            run_ok = (
                bool(pasted_text)
                and norm_p == norm_c
                and "concord" in norm_p
                and "tents" in norm_p
                and not pasted_text.endswith("\n")
                and len(streams_during["pipewire_input_streams"]) >= 1
                and len(streams_after["pipewire_input_streams"]) == 0
                and len(streams_after["pulse_source_outputs"]) == 0
            )
            all_hold_pass = all_hold_pass and run_ok
            if run_ok:
                paste_times_ms.append(t_paste_ms)
                clip_times_ms.append(t_clip_ms)

            hold_runs.append(
                {
                    "run": run_idx,
                    "pass": run_ok,
                    "release_to_paste_ms": round(t_paste_ms, 2),
                    "release_to_clipboard_verified_by_ms": round(t_clip_ms, 2),
                    "pasted_len": len(pasted_text),
                    "clipboard_matches": norm_p == norm_c,
                    "expected_words_matched": ("concord" in norm_p and "tents" in norm_p),
                    "no_trailing_newline": not pasted_text.endswith("\n"),
                    "mic_streams_during": streams_during["pipewire_input_streams"],
                    "mic_streams_after": streams_after["pipewire_input_streams"],
                }
            )
            time.sleep(0.2)

        results["timings"]["copilot_hold_short_3p505s"] = {
            "origin": "before_F23_keyup_includes_modifier_release_and_poll",
            "wav": speech_wav.name,
            "duration_s": _wav_duration_s(speech_wav),
            "runs": hold_runs,
            "release_to_paste_5ms_poll": _summarize_ms(paste_times_ms),
            "release_to_clipboard_verified_by_upper_bound": _summarize_ms(clip_times_ms),
        }
        results["checks"]["copilot_hold_5x_timed_paste_and_clipboard"] = {
            "pass": all_hold_pass and len(paste_times_ms) == max(1, timed_runs),
            "runs_passed": sum(1 for r in hold_runs if r["pass"]),
            "runs_total": len(hold_runs),
            "release_to_paste_median_ms": _summarize_ms(paste_times_ms)["median_ms"],
            "release_to_paste_p95_ms": _summarize_ms(paste_times_ms)["p95_ms"],
            "release_to_clipboard_verified_by_median_ms": _summarize_ms(clip_times_ms)["median_ms"],
        }
        assert results["checks"]["copilot_hold_5x_timed_paste_and_clipboard"]["pass"], (
            f"Copilot hold timed runs failed: {hold_runs}"
        )

        # 6. Longer Hands-Free Case: Simulated Copilot Double-Tap ON -> 13.16s `ls_clean_01.wav`
        #    -> Simulated Copilot Double-Tap OFF -> Paste & Clipboard timing!
        hf_wav = long_wav or speech_wav
        hf_win = session.launch_dummy_target(
            mode="editable", title="Inkwisp Isolated Notes — Hands-Free Double-Tap"
        )
        hf_win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.4)

        session.inject_asus_copilot_double_tap(gap_s=0.11)
        st_hf = _wait_status(
            session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0
        )
        assert st_hf.get("state") == "listening", f"Double-tap did not latch hands-free: {st_hf}"
        time.sleep(0.35)
        hf_streams_during = session.active_mic_streams()

        # Feed full longer WAV completely hands-free (no keys held!)
        session.feed_wav(hf_wav, timeout_s=35.0)
        time.sleep(0.15)

        # Double-tap again to finish hands-free dictation; measure from final release!
        session.inject_asus_copilot_tap(hold_s=0.045)
        time.sleep(0.11)
        session.inject_asus_copilot_press(step_delay_s=0.008)
        time.sleep(0.045)
        t_hf_release = session.inject_asus_copilot_release(step_delay_s=0.008)

        hf_pasted = ""
        t_hf_paste_ms = -1.0
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            cur = hf_win.read_state().get("text", "")
            if cur.strip():
                t_hf_paste_ms = (time.perf_counter() - t_hf_release) * 1000.0
                hf_pasted = cur
                break
            time.sleep(0.005)

        hf_clip = session.read_clipboard()
        t_hf_clip_ms = (time.perf_counter() - t_hf_release) * 1000.0
        time.sleep(0.2)
        hf_streams_after = session.active_mic_streams()
        _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0)
        hf_win.close()

        hf_norm_p = _normalize_text(hf_pasted)
        hf_norm_c = _normalize_text(hf_clip)
        if long_wav is not None:
            hf_words_ok = all(w in hf_norm_p for w in EXPECTED_LONG_KEYWORDS)
        else:
            hf_words_ok = "concord" in hf_norm_p and "tents" in hf_norm_p
        hf_ok = (
            bool(hf_pasted)
            and hf_norm_p == hf_norm_c
            and hf_words_ok
            and len(hf_streams_during["pipewire_input_streams"]) >= 1
            and len(hf_streams_after["pipewire_input_streams"]) == 0
            and len(hf_streams_after["pulse_source_outputs"]) == 0
        )
        results["timings"]["copilot_double_tap_handsfree_long"] = {
            "wav": hf_wav.name,
            "duration_s": _wav_duration_s(hf_wav),
            "release_to_paste_ms": round(t_hf_paste_ms, 2),
            "release_to_clipboard_verified_by_ms": round(t_hf_clip_ms, 2),
            "pasted_word_count": len(hf_norm_p.split()),
        }
        results["checks"]["copilot_double_tap_handsfree_long"] = {
            "pass": hf_ok,
            "wav": hf_wav.name,
            "duration_s": _wav_duration_s(hf_wav),
            "release_to_paste_ms": round(t_hf_paste_ms, 2),
            "release_to_clipboard_verified_by_ms": round(t_hf_clip_ms, 2),
            "clipboard_matches": hf_norm_p == hf_norm_c,
            "expected_keywords_matched": hf_words_ok,
            "mic_streams_during": hf_streams_during["pipewire_input_streams"],
            "mic_streams_after": hf_streams_after["pipewire_input_streams"],
        }
        assert hf_ok, f"Hands-free double-tap failed: {results['checks']['copilot_double_tap_handsfree_long']}"

        # 7. Terminal Ctrl+Shift+V delivery with real Copilot hold/release
        term_win = session.launch_dummy_target(
            mode="terminal",
            app_id="org.gnome.Ptyxis",
            title="Inkwisp QA Terminal",
        )
        term_win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.4)
        session.inject_asus_copilot_press()
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        session.feed_wav(speech_wav, timeout_s=20.0)
        time.sleep(0.12)
        session.inject_asus_copilot_release()

        term_state: dict = {}
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            term_state = term_win.read_state()
            if term_state.get("terminal_pasted_via_ctrl_shift_v") and term_state.get("text", "").strip():
                break
            time.sleep(0.05)
        term_clip = session.read_clipboard()
        _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0)
        term_win.close()

        term_norm = _normalize_text(term_state.get("text", ""))
        term_ok = (
            bool(term_state.get("terminal_pasted_via_ctrl_shift_v"))
            and not bool(term_state.get("terminal_received_plain_ctrl_v"))
            and "concord" in term_norm
            and "tents" in term_norm
            and term_norm == _normalize_text(term_clip)
        )
        results["checks"]["copilot_terminal_ctrl_shift_v"] = {
            "pass": term_ok,
            "pasted_via_ctrl_shift_v": bool(term_state.get("terminal_pasted_via_ctrl_shift_v")),
            "received_plain_ctrl_v": bool(term_state.get("terminal_received_plain_ctrl_v")),
            "clipboard_matches": term_norm == _normalize_text(term_clip),
        }
        assert term_ok, f"Terminal Ctrl+Shift+V failed: {results['checks']['copilot_terminal_ctrl_shift_v']}"

        # 8. Non-editable / Read-Only target -> copy-only, ZERO accidental keyboard shortcuts!
        session.set_clipboard("READONLY_BEFORE_SENTINEL")
        ro_win = session.launch_dummy_target(
            mode="readonly", title="Inkwisp QA Non-Editable Window"
        )
        ro_win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.4)
        session.inject_asus_copilot_press()
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        session.feed_wav(speech_wav, timeout_s=20.0)
        time.sleep(0.12)
        session.inject_asus_copilot_release()

        _wait_status(session, bin_path, lambda s: s.get("state") in ("copied", "idle"), timeout_s=20.0)
        time.sleep(0.35)
        ro_state = ro_win.read_state()
        ro_clip = session.read_clipboard()
        _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0)
        ro_win.close()

        ro_norm = _normalize_text(ro_clip)
        # Filter out only non-Copilot stray keys (Copilot key press/release is grabbed by Mutter,
        # so readonly window must see 0 Ctrl+V or accidental shortcuts!)
        paste_or_shortcut_keys = [
            ev
            for ev in ro_state.get("key_events", [])
            if ev.get("ctrl") or ev.get("alt") or ev.get("keyval_name") in ("v", "V")
        ]
        ro_ok = (
            "concord" in ro_norm
            and "tents" in ro_norm
            and len(paste_or_shortcut_keys) == 0
        )
        results["checks"]["copilot_readonly_copy_only_no_shortcuts"] = {
            "pass": ro_ok,
            "clipboard_updated": ("concord" in ro_norm and "tents" in ro_norm),
            "accidental_shortcut_keys": len(paste_or_shortcut_keys),
            "total_key_events_on_readonly": len(ro_state.get("key_events", [])),
        }
        assert ro_ok, f"Read-only copy-only check failed: {results['checks']['copilot_readonly_copy_only_no_shortcuts']}"

        # 9. Cancellation + Mic-Off Privacy: double-tap hands-free ON -> partial speech -> Escape cancel
        session.set_clipboard("CANCEL_KEEP_ME")
        canc_win = session.launch_dummy_target(
            mode="editable", title="Inkwisp QA Cancel Target"
        )
        canc_win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.35)
        session.inject_asus_copilot_double_tap(gap_s=0.11)
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        play_c = session.feed_wav_async(speech_wav)
        time.sleep(0.6)
        session.inject_escape()
        play_c.terminate()
        try:
            play_c.wait(timeout=2)
        except Exception:
            play_c.kill()
        time.sleep(0.35)
        _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0)
        canc_streams = session.active_mic_streams()
        canc_text = canc_win.read_state().get("text", "")
        canc_clip = session.read_clipboard()
        canc_win.close()

        canc_ok = (
            len(canc_streams["pipewire_input_streams"]) == 0
            and len(canc_streams["pulse_source_outputs"]) == 0
            and canc_text == ""
            and canc_clip == "CANCEL_KEEP_ME"
        )
        results["checks"]["handsfree_escape_cancel_and_mic_off"] = {
            "pass": canc_ok,
            "mic_streams_after_cancel": canc_streams,
            "target_empty": canc_text == "",
            "clipboard_preserved": canc_clip == "CANCEL_KEEP_ME",
        }
        assert canc_ok, f"Escape cancel check failed: {results['checks']['handsfree_escape_cancel_and_mic_off']}"

        # 9b. Rust silence/noise gate verification: digital silence AND low noise must yield
        #     ZERO text pasted and ZERO touches to the clipboard sentinel!
        noise_cases = [("digital_silence", silence_wav, "SILENCE_SENTINEL_UNTOUCHED")]
        if low_noise_wav is not None:
            noise_cases.append(("low_noise", low_noise_wav, "LOW_NOISE_SENTINEL_UNTOUCHED"))

        for case_name, n_wav, sentinel in noise_cases:
            session.set_clipboard(sentinel)
            n_win = session.launch_dummy_target(
                mode="editable", title=f"Inkwisp QA Gate — {case_name}"
            )
            n_win.wait_for_focus(timeout_s=5.0)
            time.sleep(0.35)
            session.inject_asus_copilot_press()
            _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
            session.feed_wav(n_wav, timeout_s=15.0)
            time.sleep(0.12)
            session.inject_asus_copilot_release()
            time.sleep(0.6)
            _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=12.0)
            n_streams = session.active_mic_streams()
            n_text = n_win.read_state().get("text", "")
            n_clip = session.read_clipboard()
            n_win.close()

            n_ok = (
                n_text == ""
                and n_clip == sentinel
                and len(n_streams["pipewire_input_streams"]) == 0
                and len(n_streams["pulse_source_outputs"]) == 0
            )
            results["checks"][f"gate_no_hallucination_{case_name}"] = {
                "pass": n_ok,
                "wav": n_wav.name,
                "target_empty": n_text == "",
                "clipboard_untouched": n_clip == sentinel,
                "mic_streams_after": n_streams["pipewire_input_streams"],
            }
            assert n_ok, f"Silence/noise gate failed for {case_name}: text={n_text!r} clip={n_clip!r}"

        # 10. Clean shutdown + log privacy + temp audio file check + host dconf untouched
        shut = session.run_cmd([str(bin_path), "shutdown"], timeout_s=5.0)
        try:
            daemon_proc.wait(timeout=5.0)
        except Exception:
            pass
        results["checks"]["cli_shutdown"] = {
            "pass": shut.returncode == 0 and daemon_proc.poll() == 0,
            "cli_rc": shut.returncode,
            "daemon_rc": daemon_proc.poll(),
        }

        d_log = (session.root / "logs" / "inkwisp-daemon.log").read_text(
            encoding="utf-8", errors="replace"
        )
        gs_log = (session.root / "logs" / "gnome-shell.log").read_text(
            encoding="utf-8", errors="replace"
        )
        combined = (d_log + "\n" + gs_log).lower()
        leaked = [tok for tok in ("concord", "amidst", "tents", "shoulders", "partition") if tok in combined]
        temp_audio = [
            str(p.relative_to(session.root))
            for sub in ("run", "cache", "state", "config")
            for p in (session.root / sub).rglob("*")
            if p.is_file()
            and p.suffix.lower() in (".wav", ".pcm", ".raw", ".flac", ".ogg")
            and p.name != "generated_silence_1p5s.wav"
        ]
        ext_errors = [
            ln.strip()
            for ln in gs_log.splitlines()
            if "inkwisp" in ln.lower() and ("error" in ln.lower() or "critical" in ln.lower())
        ]
        priv_ok = len(leaked) == 0 and len(temp_audio) == 0 and len(ext_errors) == 0
        results["checks"]["privacy_logs_and_zero_temp_audio"] = {
            "pass": priv_ok,
            "leaked_tokens": leaked,
            "temp_audio_files": temp_audio,
            "extension_error_lines": ext_errors,
        }
        assert priv_ok, f"Privacy/log check failed: {results['checks']['privacy_logs_and_zero_temp_audio']}"

        session.assert_host_dconf_untouched()
        results["checks"]["host_dconf_untouched"] = {"pass": True}

    results["passed"] = all(c["pass"] for c in results["checks"].values())
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inkwisp isolated headless GNOME 51 + PipeWire E2E smoke & benchmark suite"
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "selfcheck", "app"),
        default="auto",
        help="auto (default), selfcheck (harness verification), or app (real release E2E)",
    )
    parser.add_argument("--bin", dest="bin_path", default=None, help="Path to inkwisp binary")
    parser.add_argument(
        "--backend",
        choices=("native", "onnx", "auto"),
        default="native",
        help="ASR backend (native, onnx, or auto)",
    )
    parser.add_argument("--engine-bin", default=None, help="Explicit path to compiled ASR worker binary")
    parser.add_argument("--models-dir", default=None, help="Optional INKWISP_MODELS_DIR override")
    parser.add_argument("--device", default="vulkan:dgpu", help="ASR device (e.g. vulkan:dgpu, cuda, cpu)")
    parser.add_argument("--quantization", default="q4_k_m", help="ASR quantization (e.g. q4_k_m, q8_0, fp16, int8)")
    parser.add_argument("--runs", type=int, default=5, help="Timed hold-to-paste runs on short WAV")
    parser.add_argument("--wav", default=None, help="Override short speech WAV path")
    parser.add_argument("--long-wav", default=None, help="Override longer hands-free WAV path")
    parser.add_argument(
        "--screenshots-dir",
        default=None,
        help="Optional directory to save isolated headless GNOME 51 screenshots",
    )
    parser.add_argument("--save-json", default=None, help="Optional path to save sanitized JSON report")
    parser.add_argument("--keep-tmp", action="store_true", help="Keep /tmp sandbox on failure")
    args = parser.parse_args()

    wav_path = Path(args.wav) if args.wav else None
    long_wav_path = Path(args.long_wav) if args.long_wav else None
    screenshots_dir = Path(args.screenshots_dir) if args.screenshots_dir else None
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
                        "mode": "real_app_e2e_final_gate",
                        "passed": False,
                        "error": "Missing real binary or GNOME extension",
                        "binary_found": bool(bin_path),
                        "extension_found": bool(ext_dir),
                    },
                    indent=2,
                )
            )
            return 2
        report = run_app_smoke(
            bin_path=bin_path,
            ext_dir=ext_dir,
            wav_path=wav_path,
            long_wav_path=long_wav_path,
            backend=args.backend,
            engine_bin=args.engine_bin,
            models_dir=args.models_dir,
            device=args.device,
            quantization=args.quantization,
            timed_runs=args.runs,
            screenshots_dir=screenshots_dir,
            keep_tmp=args.keep_tmp,
        )
    else:
        report = run_harness_selfcheck(wav_path, args.keep_tmp)

    if args.save_json:
        out_p = Path(args.save_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
