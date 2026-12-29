#!/usr/bin/env python3
"""Isolated headless GNOME Shell 51.2 regression at 2880x1800 @ 2.0x (prefer-dark).

Validates in a single fast (<1 min) isolated run (zero host desktop / real input impact):
- Live monitor geometry `2880x1800 @ 2.0x` (`layout-mode=1`, logical `1440x900`)
  with `color-scheme='prefer-dark'` and a maximized dark (`#121216`) GTK4
  editable window.
- Hidden-at-idle default (`idle-visibility == 'hidden'`): strictly 0 visible
  dock pixels over the maximized dark window and hidden 0x0 hit target at idle,
  with paint/hit actors mounted above BOTH `global.window_group` and
  `global.top_window_group` (`addTopChrome`).
- Continuous >12s (~13s) simulated ASUS Copilot HOLD (`125,42,193`) with
  realistic `KEY_F23` auto-repeats AND a ~5.4s midway silence/low-noise pause:
  - Captures lightweight screenshots + exact capture timestamps at ~1s, ~4s
    (silence pause), ~8s (deep low-noise pause), and ~12s (>12s hold) with zero
    in-loop image decoding skew; performs fast native `GdkPixbuf` crop stats
    after release.
  - Asserts compact listening dimensions (paint `<= 340x84`, hit `160..290 x 28..58`
    logical), z-order strictly above `top_window_group`, and visible red beacon
    pixels (`r > 150 && r > 2*g && r > 2*b`) at every checkpoint including pauses.
  - Asserts zero premature stop during hold, paste ONLY on simulated release
    (`193,42,125`), and clean return to hidden idle afterward.
- Updated `target/release/inkwisp` runtime (`130e342` + `b36550c`):
  - Allowlisted `last_session` (`session_id`, `outcome`, `recording_ms`) for
    `pasted`, `no_speech_recognized` (ambient low noise), and digital silence
    (`microphone_silent` / `no_speech_recognized`), with untouched clipboard on
    empty outcomes and visible brief error feedback on `no_speech_recognized`.
  - Non-dock diagnostic subscriber (`spectrum_bins: 0`) receiving `state`
    events with strictly 0 `audio` and 0 `deliver` events.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

QA_DIR = Path(__file__).resolve().parent
REPO_ROOT = QA_DIR.parent
sys.path.insert(0, str(QA_DIR))

from harness.isolated_env import IsolatedDesktopSession  # noqa: E402
from smoke_isolated_e2e import (  # noqa: E402
    EXTENSION_UUID,
    _find_default_engine_bin,
    _find_default_models_dir,
    _find_extension_dir,
    _find_public_low_noise_wav,
    _find_release_binary,
    _normalize_text,
    _wait_status,
    _wav_duration_s,
    find_public_silence_wav,
    find_public_speech_wav,
)

ZPROBE_UUID = "inkwisp-qa-zprobe@inkwisp.app"


def _install_zorder_probe(session: IsolatedDesktopSession) -> str:
    """Install ephemeral QA-only z-order & geometry inspector strictly in temp root."""
    dest = session.extensions_dir / ZPROBE_UUID
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "metadata.json").write_text(
        json.dumps(
            {
                "uuid": ZPROBE_UUID,
                "name": "Inkwisp QA Z-Order Probe",
                "description": "Ephemeral isolated z-order/geometry inspector",
                "shell-version": ["51"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (dest / "extension.js").write_text(
        """import Gio from 'gi://Gio';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const XML = `<node>
  <interface name="app.inkwisp.QaZProbe">
    <method name="Inspect">
      <arg type="s" direction="out" name="json"/>
    </method>
  </interface>
</node>`;

export default class QaZProbe extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(XML, this);
        this._dbus.export(Gio.DBus.session, '/app/inkwisp/QaZProbe');
    }

    disable() {
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
    }

    Inspect() {
        const ui = Main.layoutManager.uiGroup;
        const kids = ui.get_children();
        const mon = Main.layoutManager.primaryMonitor;
        const themeCtx = St.ThemeContext.get_for_stage(global.stage);
        let winGroupIdx = -1;
        let topWinGroupIdx = -1;
        let overviewIdx = -1;
        let panelIdx = -1;
        const inkwispActors = [];

        for (let i = 0; i < kids.length; i++) {
            const c = kids[i];
            if (c === global.window_group)
                winGroupIdx = i;
            if (c === global.top_window_group)
                topWinGroupIdx = i;
            if (c === Main.layoutManager.overviewGroup)
                overviewIdx = i;
            if (c === Main.layoutManager.panelBox)
                panelIdx = i;

            const styleClass = c.style_class ?? '';
            const a11yName = c.accessible_name ?? '';
            if (styleClass.includes('inkwisp-dock') || a11yName.startsWith('Inkwisp Dock')) {
                const [tx, ty] = c.get_transformed_position();
                const [tw, th] = c.get_transformed_size();
                const x = Number.isFinite(tx) ? Math.round(tx) : Math.round(c.x ?? 0);
                const y = Number.isFinite(ty) ? Math.round(ty) : Math.round(c.y ?? 0);
                const w = Number.isFinite(tw) ? Math.round(tw) : Math.round(c.width ?? 0);
                const h = Number.isFinite(th) ? Math.round(th) : Math.round(c.height ?? 0);
                inkwispActors.push({
                    ui_index: i,
                    style_class: styleClass,
                    accessible_name: a11yName,
                    text: typeof c.text === 'string' ? c.text : null,
                    visible: Boolean(c.visible),
                    opacity: Number(c.opacity),
                    x,
                    y,
                    w,
                    h,
                });
            }
        }

        return JSON.stringify({
            monitor: mon
                ? {
                      x: mon.x,
                      y: mon.y,
                      w: mon.width,
                      h: mon.height,
                      geometry_scale: mon.geometry_scale,
                  }
                : null,
            stage: {w: global.stage.width, h: global.stage.height},
            theme_scale_factor: themeCtx ? themeCtx.scale_factor : null,
            ui_group_total: kids.length,
            window_group_idx: winGroupIdx,
            top_window_group_idx: topWinGroupIdx,
            overview_idx: overviewIdx,
            panel_idx: panelIdx,
            inkwisp_actors: inkwispActors,
        });
    }
}
""",
        encoding="utf-8",
    )
    return ZPROBE_UUID


def _query_zprobe(session: IsolatedDesktopSession) -> dict:
    res = session.run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Shell",
            "--object-path",
            "/app/inkwisp/QaZProbe",
            "--method",
            "app.inkwisp.QaZProbe.Inspect",
        ],
        timeout_s=5.0,
        check=True,
    )
    out = res.stdout.strip()
    start = out.find("{")
    end = out.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError(f"Unexpected zprobe output: {out!r}")
    return json.loads(out[start : end + 1])


def _analyze_png_bottom_center(
    png_path: Path,
    x_frac_lo: float = 0.34,
    x_frac_hi: float = 0.66,
    y_frac_lo: float = 0.86,
    y_frac_hi: float = 1.0,
) -> dict:
    """Fast native GdkPixbuf bottom-center crop stats fitted strictly to png_size."""
    pb = GdkPixbuf.Pixbuf.new_from_file(str(png_path))
    w = pb.get_width()
    h = pb.get_height()
    n_ch = pb.get_n_channels()
    stride = pb.get_rowstride()
    pixels = pb.get_pixels()

    x0 = max(0, min(w - 1, int(round(w * x_frac_lo))))
    x1 = max(x0 + 1, min(w, int(round(w * x_frac_hi))))
    y0 = max(0, min(h - 1, int(round(h * y_frac_lo))))
    y1 = max(y0 + 1, min(h, int(round(h * y_frac_hi))))
    assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h, (
        f"Crop {[x0, y0, x1, y1]} out of png_size {[w, h]}"
    )

    distinct_dark = 0
    bright_px = 0
    red_accent = 0
    green_accent = 0
    max_luma = 0
    total_px = (x1 - x0) * (y1 - y0)

    # Slice per row so only the narrow bottom-center crop is walked
    row_start_byte = x0 * n_ch
    row_end_byte = x1 * n_ch
    for y in range(y0, y1):
        base = y * stride
        row = pixels[base + row_start_byte : base + row_end_byte]
        for i in range(0, len(row), n_ch):
            r = row[i]
            g = row[i + 1]
            b = row[i + 2]
            # Compare against maximized dark GTK4 background (#121216 -> 18,18,22)
            if abs(r - 18) + abs(g - 18) + abs(b - 22) >= 24:
                distinct_dark += 1
            luma = (299 * r + 587 * g + 114 * b) // 1000
            if luma > max_luma:
                max_luma = luma
            if luma >= 40:
                bright_px += 1
            if r > 150 and r > 2 * g and r > 2 * b:
                red_accent += 1
            if g > 140 and g > r + 20 and g > b + 20:
                green_accent += 1

    return {
        "png_size": [w, h],
        "crop": [x0, y0, x1, y1],
        "total_pixels": total_px,
        "distinct_from_dark_window_pixels": distinct_dark,
        "bright_pixels_luma_ge_40": bright_px,
        "red_accent_pixels": red_accent,
        "green_accent_pixels": green_accent,
        "max_luma": max_luma,
    }


def _extract_actors(zinfo: dict) -> dict[str, Optional[dict]]:
    actors = zinfo.get("inkwisp_actors", [])
    return {
        "paint": next(
            (a for a in actors if "inkwisp-dock-paint-container" in a.get("style_class", "")),
            None,
        ),
        "hit": next(
            (a for a in actors if "inkwisp-dock-hit-target" in a.get("style_class", "")),
            None,
        ),
        "led": next(
            (a for a in actors if "inkwisp-dock-rec-led" in a.get("style_class", "")),
            None,
        ),
        "error_pill": next(
            (a for a in actors if "inkwisp-dock-error-pill" in a.get("style_class", "")),
            None,
        ),
    }


class DiagnosticSubscriber:
    """Non-dock IPC subscriber requesting `spectrum_bins: 0` (commit b36550c)."""

    def __init__(self, sock_path: Path):
        self.sock_path = sock_path
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.events: list[dict] = []

    def start(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(self.sock_path))
        s.settimeout(0.2)
        self._sock = s
        sub_msg = (
            json.dumps(
                {
                    "op": "subscribe",
                    "role": "diagnostic",
                    "protocol_version": 1,
                    "spectrum_bins": 0,
                    "capabilities": {},
                }
            )
            + "\n"
        )
        s.sendall(sub_msg.encode("utf-8"))
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        assert self._sock is not None
        buf = b""
        while not self._stop.is_set():
            try:
                chunk = self._sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8"))
                        with self._lock:
                            self.events.append(msg)
                    except Exception:
                        pass
            except socket.timeout:
                continue
            except OSError:
                break

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self.events)

    def wait_for(self, predicate, start_idx: int = 0, timeout_s: float = 10.0) -> Optional[dict]:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            evts = self.snapshot()
            for ev in evts[start_idx:]:
                if predicate(ev):
                    return ev
            time.sleep(0.02)
        return None

    def close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)


def run_regression(
    bin_path: Path,
    ext_dir: Path,
    engine_bin: Optional[Path],
    models_dir: Optional[Path],
    device: str,
    quantization: str,
    screenshots_dir: Path,
    keep_tmp: bool,
) -> dict:
    t_run_start = time.monotonic()
    speech_wav = find_public_speech_wav()
    silence_wav = find_public_silence_wav()
    low_noise_wav = _find_public_low_noise_wav()
    if not speech_wav or not silence_wav or not low_noise_wav:
        raise RuntimeError(
            "Missing CC BY 4.0 LibriSpeech / edge fixtures; run `python3 bench/prepare_corpus.py`"
        )

    results: dict = {
        "mode": "isolated_2x_dark_hidden_idle_long_hold_and_last_session",
        "environment": "isolated_headless_gnome_shell_51_2880x1800_2x_prefer_dark",
        "input_kind": "simulated_evdev_remote_desktop_125_42_193",
        "physical_hardware_verified": False,
        "binary": str(bin_path.relative_to(REPO_ROOT))
        if bin_path.is_relative_to(REPO_ROOT)
        else bin_path.name,
        "extension_uuid": EXTENSION_UUID,
        "engine_config": {
            "backend": "native",
            "worker_name": engine_bin.name if engine_bin else None,
            "device": device,
            "quantization": quantization,
            "language": "en",
            "mode": "clean",
        },
        "fixtures": {
            "speech_wav": speech_wav.name,
            "speech_duration_s": _wav_duration_s(speech_wav),
            "low_noise_wav": low_noise_wav.name,
            "low_noise_duration_s": _wav_duration_s(low_noise_wav),
            "silence_wav": silence_wav.name,
            "silence_duration_s": _wav_duration_s(silence_wav),
            "license": "CC BY 4.0 (LibriSpeech test-clean / OpenSLR 12)",
        },
        "screenshots": {},
        "timing_methodology": {
            "t0": "perf_counter immediately after final simulated evdev key release (193, 42, 125)",
            "paste_observation": "5 ms polling of GTK4 dummy target text buffer state file",
            "clipboard_observation": "upper bound ('clipboard verified by') measured via wl-paste immediately after editor paste is observed",
            "checkpoint_pixels": "screenshots captured with wall-clock timestamps during hold; decoded post-release via native GdkPixbuf",
        },
        "checks": {},
        "passed": False,
    }

    with IsolatedDesktopSession(
        enable_gnome_shell=True,
        enable_pipewire=True,
        enable_atspi=False,
        monitor_spec="2880x1800@60",
        keep_tmp_on_failure=keep_tmp,
    ) as session:
        # 1. Verify zero physical audio hardware
        sources = session.assert_zero_hardware_audio_devices()
        results["checks"]["pipewire_zero_hardware"] = {
            "pass": "inkwisp_fake_mic" in sources,
            "sources": sources,
        }

        # 2. Configure prefer-dark in isolated dconf, install updated extension + QA helpers
        session.run_cmd(
            ["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "prefer-dark"],
            check=True,
        )
        installed_ext = session.install_extension_from_dir(ext_dir, EXTENSION_UUID)
        shot_uuid = session.install_qa_screenshot_helper()
        zprobe_uuid = _install_zorder_probe(session)

        gs_idle = session.run_cmd(
            [
                "gsettings",
                "--schemadir",
                str(installed_ext / "schemas"),
                "get",
                "org.gnome.shell.extensions.inkwisp-dock",
                "idle-visibility",
            ],
            check=True,
        )
        idle_vis_default = gs_idle.stdout.strip().strip("'")

        session.start_gnome_shell(enabled_extensions=[EXTENSION_UUID, shot_uuid, zprobe_uuid])

        # Apply exact 2880x1800 @ 2.0x logical layout-mode=1 matching live laptop display
        disp_info = session.set_monitor_scale(2.0, layout_mode=1)
        scale_ok = (
            disp_info["physical_width"] == 2880
            and disp_info["physical_height"] == 1800
            and disp_info["layout_mode"] == 1
            and any(abs(m["scale"] - 2.0) < 0.01 for m in disp_info["logical_monitors"])
        )
        results["checks"]["hidpi_2880x1800_2x_configured"] = {
            "pass": scale_ok,
            **disp_info,
        }
        assert scale_ok, f"Failed to configure 2x scale: {disp_info}"

        session._ensure_remote_desktop_session()

        # 3. Start updated real Inkwisp daemon (default AudioConfig gate)
        cfg_path = session.root / "config" / "inkwisp" / "config.toml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_lines = [
            "[engine]",
            'backend = "native"',
            f'device = "{device}"',
            f'quantization = "{quantization}"',
            'language = "en"',
            'mode = "clean"',
            "idle_unload_s = 0",
        ]
        if engine_bin:
            cfg_lines.append(f'command = "{engine_bin}"')
        if models_dir:
            cfg_lines.append(f'models_dir = "{models_dir}"')
        cfg_path.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
        session.env["INKWISP_CONFIG"] = str(cfg_path)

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
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if session.control_socket.exists():
                break
            if daemon_proc.poll() is not None:
                log = (session.root / "logs" / "inkwisp-daemon.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                raise RuntimeError(f"Daemon exited early:\n{log[-2000:]}")
            time.sleep(0.1)

        ready_st = _wait_status(
            session,
            bin_path,
            lambda s: s.get("engine_ready") is True and s.get("dock_connected") is True,
            timeout_s=45.0,
        )
        init_ok = (
            ready_st.get("engine_ready") is True
            and ready_st.get("dock_connected") is True
            and ready_st.get("state") == "idle"
            and ready_st.get("last_session") is None
        )
        results["checks"]["daemon_ready_initial_no_last_session"] = {
            "pass": init_ok,
            "provider": ready_st.get("provider"),
            "device": ready_st.get("device"),
            "quantization": ready_st.get("quantization"),
            "cold_start_ms": round(float(ready_st.get("cold_start_ms") or 0.0), 2),
            "initial_last_session": ready_st.get("last_session"),
        }
        assert init_ok, f"Initial status check failed: {ready_st}"

        # Connect non-dock diagnostic subscriber with spectrum_bins=0 (b36550c)
        diag = DiagnosticSubscriber(session.control_socket)
        diag.start()
        sub_ack = diag.wait_for(lambda e: e.get("event") == "subscribed", timeout_s=5.0)
        assert sub_ack is not None, "Diagnostic subscriber did not receive subscribed ack"

        # 4. Launch maximized dark (#121216) GTK4 editable window flush to bottom edge at 2x
        win = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Dark Maximized Verification",
            maximize=True,
            dark=True,
        )
        win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.6)

        # Check A: Hidden-at-idle default + above top_window_group z-order + strictly 0 visible pixels
        zinfo_idle = _query_zprobe(session)
        actors_idle = _extract_actors(zinfo_idle)
        paint_idle = actors_idle["paint"]
        hit_idle = actors_idle["hit"]
        led_idle = actors_idle["led"]
        err_idle = actors_idle["error_pill"]
        mon = zinfo_idle.get("monitor") or {}
        top_win_idx = int(zinfo_idle.get("top_window_group_idx", -1))
        win_idx = int(zinfo_idle.get("window_group_idx", -1))

        shot_idle = screenshots_dir / "isolated_2x_dark_idle.png"
        session.capture_isolated_screenshot(shot_idle)
        results["screenshots"]["idle_2x_dark"] = str(shot_idle.relative_to(REPO_ROOT))
        idle_px = _analyze_png_bottom_center(shot_idle, 0.35, 0.65, 0.90, 1.0)

        above_top_win_group = (
            paint_idle is not None
            and hit_idle is not None
            and led_idle is not None
            and top_win_idx >= 0
            and paint_idle["ui_index"] > top_win_idx
            and hit_idle["ui_index"] > top_win_idx
            and led_idle["ui_index"] > top_win_idx
        )
        idle_hidden_ok = (
            idle_vis_default == "hidden"
            and mon.get("w") == 1440
            and mon.get("h") == 900
            and above_top_win_group
            and paint_idle["visible"] is False
            and hit_idle["visible"] is False
            and hit_idle["w"] == 0
            and hit_idle["h"] == 0
            and led_idle["visible"] is False
            and (err_idle is None or err_idle["visible"] is False)
            and idle_px["distinct_from_dark_window_pixels"] == 0
            and idle_px["bright_pixels_luma_ge_40"] == 0
        )
        results["checks"]["hidpi_2x_dark_idle_hidden_zero_pixels_and_zorder"] = {
            "pass": idle_hidden_ok,
            "idle_visibility_default": idle_vis_default,
            "monitor": mon,
            "window_group_idx": win_idx,
            "top_window_group_idx": top_win_idx,
            "ui_group_total": zinfo_idle.get("ui_group_total"),
            "above_top_window_group": above_top_win_group,
            "paint_container": paint_idle,
            "hit_target": hit_idle,
            "rec_led": led_idle,
            "error_pill": err_idle,
            "idle_bottom_center_pixels": idle_px,
        }
        assert idle_hidden_ok, (
            f"2x dark hidden-at-idle check failed: "
            f"{results['checks']['hidpi_2x_dark_idle_hidden_zero_pixels_and_zorder']}"
        )

        # 5. Check B: Continuous >12s (~13.0s) simulated ASUS Copilot HOLD with repeats
        #    and ~5.4s midway silence/low-noise pause; lightweight captures at ~1s, ~4s, ~8s, ~12s!
        #    ALL PNG pixel analysis runs AFTER release so checkpoint timing has zero decode skew.
        diag_idx_hold = len(diag.snapshot())
        t_hold_start = time.monotonic()
        session.inject_asus_copilot_press()
        st_listen = _wait_status(
            session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0
        )
        assert st_listen.get("state") == "listening", f"Did not enter listening: {st_listen}"

        audio_schedule = [
            (0.10, "speech_1", speech_wav),
            (3.75, "pause_digital_silence", silence_wav),
            (5.50, "pause_ambient_low_noise", low_noise_wav),
            (8.90, "speech_2", speech_wav),
        ]
        next_audio_idx = 0
        audio_procs = []

        checkpoint_targets = [
            (1.0, "01s", "active_speech_1"),
            (4.0, "04s", "midway_pause_silence"),
            (8.0, "08s", "prolonged_pause_low_noise"),
            (12.0, "12s", "sustained_12s_speech_2"),
        ]
        next_cp_idx = 0
        raw_checkpoints = []
        last_repeat_t = 0.45
        repeat_count = 0

        while True:
            elapsed = time.monotonic() - t_hold_start
            if elapsed >= 12.75 and next_cp_idx >= len(checkpoint_targets):
                break

            while next_audio_idx < len(audio_schedule) and elapsed >= audio_schedule[next_audio_idx][0]:
                _, _label, wav_path = audio_schedule[next_audio_idx]
                audio_procs.append(session.feed_wav_async(wav_path))
                next_audio_idx += 1

            if elapsed - last_repeat_t >= 0.45 and elapsed < 12.5:
                session.inject_asus_copilot_repeat(count=1, interval_s=0.01)
                repeat_count += 1
                last_repeat_t = elapsed

            if next_cp_idx < len(checkpoint_targets) and elapsed >= checkpoint_targets[next_cp_idx][0]:
                target_s, tag, phase_label = checkpoint_targets[next_cp_idx]
                shot_cp = screenshots_dir / f"isolated_2x_dark_hold_{tag}.png"
                t_capture_s = round(time.monotonic() - t_hold_start, 2)
                session.capture_isolated_screenshot(shot_cp)
                t_after_shot_s = round(time.monotonic() - t_hold_start, 2)
                st_cp = session.run_cmd(
                    [str(bin_path), "status", "--json"], timeout_s=3.0, check=True
                )
                st_cp_json = json.loads(st_cp.stdout)
                streams_cp = session.active_mic_streams()
                z_cp = _query_zprobe(session)
                actors_cp = _extract_actors(z_cp)
                cp_top_idx = int(z_cp.get("top_window_group_idx", -1))
                results["screenshots"][f"hold_{tag}_2x_dark"] = str(
                    shot_cp.relative_to(REPO_ROOT)
                )
                raw_checkpoints.append(
                    {
                        "target_s": target_s,
                        "capture_start_s": t_capture_s,
                        "capture_end_s": t_after_shot_s,
                        "phase": phase_label,
                        "shot_path": shot_cp,
                        "daemon_state": st_cp_json.get("state"),
                        "mic_streams": streams_cp["pipewire_input_streams"],
                        "top_window_group_idx": cp_top_idx,
                        "paint_container": actors_cp["paint"],
                        "hit_target": actors_cp["hit"],
                        "rec_led": actors_cp["led"],
                        "error_pill": actors_cp["error_pill"],
                    }
                )
                next_cp_idx += 1

            time.sleep(0.025)

        # Ensure zero premature state exits happened before release
        mid_hold_events = [
            e
            for e in diag.snapshot()[diag_idx_hold:]
            if e.get("event") == "state" and e.get("state") != "listening"
        ]

        # Exact simulated release (193, 42, 125)
        hold_duration_s = round(time.monotonic() - t_hold_start, 2)
        t_release = session.inject_asus_copilot_release()

        for p in audio_procs:
            try:
                p.wait(timeout=5)
            except Exception:
                pass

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

        clip_text = session.read_clipboard()
        t_clip_ms = (time.perf_counter() - t_release) * 1000.0

        time.sleep(0.12)
        shot_pasted = screenshots_dir / "isolated_2x_dark_pasted.png"
        session.capture_isolated_screenshot(shot_pasted)
        results["screenshots"]["pasted_2x_dark"] = str(shot_pasted.relative_to(REPO_ROOT))

        st_after_paste = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
        )
        t_idle_start = time.monotonic()
        retract_deadline = t_idle_start + 1.5
        hit_post_idle = paint_post_idle = led_post_idle = None
        while True:
            z_post_idle = _query_zprobe(session)
            actors_post_idle = _extract_actors(z_post_idle)
            hit_post_idle = actors_post_idle["hit"]
            paint_post_idle = actors_post_idle["paint"]
            led_post_idle = actors_post_idle["led"]
            if (
                paint_post_idle is not None
                and paint_post_idle["visible"] is False
                and hit_post_idle is not None
                and hit_post_idle["visible"] is False
                and led_post_idle is not None
                and led_post_idle["visible"] is False
            ):
                break
            if time.monotonic() >= retract_deadline:
                break
            time.sleep(0.05)
        retract_to_hidden_ms = round((time.monotonic() - t_idle_start) * 1000.0, 1)
        streams_after_speech = session.active_mic_streams()
        ls_pasted = st_after_paste.get("last_session")
        norm_p = _normalize_text(pasted_text)
        norm_c = _normalize_text(clip_text)

        # Perform fast post-release GdkPixbuf crop analysis for all 4 hold checkpoints + pasted
        checkpoints = []
        for cp in raw_checkpoints:
            px_cp = _analyze_png_bottom_center(cp["shot_path"], 0.34, 0.66, 0.86, 1.0)
            paint_cp = cp["paint_container"]
            hit_cp = cp["hit_target"]
            led_cp = cp["rec_led"]
            err_cp = cp["error_pill"]
            cp_top_idx = cp["top_window_group_idx"]
            cp_above_top = (
                paint_cp is not None
                and hit_cp is not None
                and led_cp is not None
                and cp_top_idx >= 0
                and paint_cp["ui_index"] > cp_top_idx
                and hit_cp["ui_index"] > cp_top_idx
                and led_cp["ui_index"] > cp_top_idx
            )
            compact_paint = (
                paint_cp is not None
                and 280 <= paint_cp["w"] <= 340
                and 60 <= paint_cp["h"] <= 84
            )
            compact_hit = (
                hit_cp is not None
                and 160 <= hit_cp["w"] <= 290
                and 28 <= hit_cp["h"] <= 58
            )
            led_visible = led_cp is not None and led_cp["visible"] is True
            err_hidden = err_cp is None or err_cp["visible"] is False
            timing_accurate = abs(cp["capture_start_s"] - cp["target_s"]) <= 0.45
            cp_pass = (
                cp["daemon_state"] == "listening"
                and len(cp["mic_streams"]) >= 1
                and paint_cp is not None
                and hit_cp is not None
                and paint_cp["visible"] is True
                and hit_cp["visible"] is True
                and led_visible
                and err_hidden
                and cp_above_top
                and compact_paint
                and compact_hit
                and timing_accurate
                and px_cp["distinct_from_dark_window_pixels"] > 200
                and px_cp["bright_pixels_luma_ge_40"] > 100
                and px_cp["red_accent_pixels"] >= 15
            )
            checkpoints.append(
                {
                    "target_s": cp["target_s"],
                    "capture_start_s": cp["capture_start_s"],
                    "capture_end_s": cp["capture_end_s"],
                    "phase": cp["phase"],
                    "pass": cp_pass,
                    "daemon_state": cp["daemon_state"],
                    "mic_streams": cp["mic_streams"],
                    "above_top_window_group": cp_above_top,
                    "compact_paint_canvas": compact_paint,
                    "compact_hit_bounds": compact_hit,
                    "led_visible": led_visible,
                    "paint_container": paint_cp,
                    "hit_target": hit_cp,
                    "rec_led": led_cp,
                    "bottom_center_pixels": px_cp,
                }
            )

        pasted_px = _analyze_png_bottom_center(shot_pasted, 0.34, 0.66, 0.86, 1.0)

        long_hold_ok = (
            all(cp["pass"] for cp in checkpoints)
            and len(checkpoints) == 4
            and len(mid_hold_events) == 0
            and bool(pasted_text)
            and norm_p == norm_c
            and "concord" in norm_p
            and "tents" in norm_p
            and len(streams_after_speech["pipewire_input_streams"]) == 0
            and isinstance(ls_pasted, dict)
            and set(ls_pasted.keys()) == {"session_id", "outcome", "recording_ms"}
            and ls_pasted.get("outcome") == "pasted"
            and int(ls_pasted.get("recording_ms", 0)) >= 12000
            and paint_post_idle is not None
            and paint_post_idle["visible"] is False
            and hit_post_idle is not None
            and hit_post_idle["visible"] is False
            and hit_post_idle["w"] == 0
            and hit_post_idle["h"] == 0
            and led_post_idle is not None
            and led_post_idle["visible"] is False
        )
        results["checks"]["copilot_long_hold_12s_with_pauses_2x_dark_and_last_session"] = {
            "pass": long_hold_ok,
            "hold_duration_s": hold_duration_s,
            "f23_repeat_injections": repeat_count,
            "premature_non_listening_events_during_hold": mid_hold_events,
            "checkpoints": checkpoints,
            "pasted_bottom_center_pixels": pasted_px,
            "release_to_paste_ms": round(t_paste_ms, 2),
            "release_to_clipboard_verified_by_ms": round(t_clip_ms, 2),
            "pasted_len": len(pasted_text),
            "clipboard_matches": norm_p == norm_c,
            "last_session": ls_pasted,
            "retract_to_hidden_ms": retract_to_hidden_ms,
            "post_paste_idle_paint_container": paint_post_idle,
            "post_paste_idle_hit_target": hit_post_idle,
            "post_paste_idle_rec_led": led_post_idle,
            "sessions_completed": st_after_paste.get("sessions_completed"),
            "mic_streams_after": streams_after_speech["pipewire_input_streams"],
        }
        assert long_hold_ok, (
            f"Long >12s hold check failed: "
            f"{results['checks']['copilot_long_hold_12s_with_pauses_2x_dark_and_last_session']}"
        )
        win.close()
        time.sleep(0.2)

        # 6. Check C: New `no_speech_recognized` behavior on ambient low noise (`edge_low_noise_3p0s.wav`)
        sentinel_noise = "NO_SPEECH_SENTINEL_UNTOUCHED"
        session.set_clipboard(sentinel_noise)
        win_ns = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Dark — No Speech Recognized",
            maximize=True,
            dark=True,
        )
        win_ns.wait_for_focus(timeout_s=5.0)
        time.sleep(0.25)

        diag_idx_ns = len(diag.snapshot())
        session.inject_asus_copilot_press()
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        session.feed_wav(low_noise_wav, timeout_s=15.0)
        time.sleep(0.1)
        session.inject_asus_copilot_release()

        err_evt_ns = diag.wait_for(
            lambda e: e.get("event") == "state" and e.get("state") == "error",
            start_idx=diag_idx_ns,
            timeout_s=10.0,
        )
        shot_ns = None
        if err_evt_ns is not None:
            time.sleep(0.18)
            shot_ns = screenshots_dir / "isolated_2x_dark_no_speech.png"
            session.capture_isolated_screenshot(shot_ns)
            results["screenshots"]["no_speech_2x_dark"] = str(shot_ns.relative_to(REPO_ROOT))

        st_after_ns = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
        )
        ns_text = win_ns.read_state().get("text", "")
        ns_clip = session.read_clipboard()
        ns_streams = session.active_mic_streams()
        ls_ns = st_after_ns.get("last_session")
        win_ns.close()

        ns_px = _analyze_png_bottom_center(shot_ns, 0.30, 0.70, 0.80, 1.0) if shot_ns else None
        ns_ok = (
            err_evt_ns is not None
            and err_evt_ns.get("detail") == "no_speech_recognized"
            and ns_text == ""
            and ns_clip == sentinel_noise
            and len(ns_streams["pipewire_input_streams"]) == 0
            and isinstance(ls_ns, dict)
            and set(ls_ns.keys()) == {"session_id", "outcome", "recording_ms"}
            and ls_ns.get("outcome") == "no_speech_recognized"
            and int(ls_ns.get("session_id", 0)) > int(ls_pasted["session_id"])
            and int(ls_ns.get("recording_ms", 0)) >= 1500
            and ns_px is not None
            and ns_px["distinct_from_dark_window_pixels"] > 200
            and ns_px["red_accent_pixels"] >= 15
        )
        results["checks"]["no_speech_recognized_low_noise_and_last_session"] = {
            "pass": ns_ok,
            "error_state_event": {
                "state": err_evt_ns.get("state") if err_evt_ns else None,
                "detail": err_evt_ns.get("detail") if err_evt_ns else None,
                "session_id": err_evt_ns.get("session_id") if err_evt_ns else None,
            },
            "no_speech_bottom_center_pixels": ns_px,
            "target_empty": ns_text == "",
            "clipboard_untouched": ns_clip == sentinel_noise,
            "last_session": ls_ns,
            "mic_streams_after": ns_streams["pipewire_input_streams"],
        }
        assert ns_ok, (
            f"no_speech_recognized check failed: "
            f"{results['checks']['no_speech_recognized_low_noise_and_last_session']}"
        )
        time.sleep(0.2)

        # 7. Check D: Digital silence distinction (`edge_silence_1p5s.wav`)
        sentinel_sil = "DIGITAL_SILENCE_SENTINEL_UNTOUCHED"
        session.set_clipboard(sentinel_sil)
        win_sil = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Dark — Digital Silence",
            maximize=True,
            dark=True,
        )
        win_sil.wait_for_focus(timeout_s=5.0)
        time.sleep(0.25)

        diag_idx_sil = len(diag.snapshot())
        session.inject_asus_copilot_press()
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        session.feed_wav(silence_wav, timeout_s=15.0)
        time.sleep(0.1)
        session.inject_asus_copilot_release()

        err_evt_sil = diag.wait_for(
            lambda e: e.get("event") == "state" and e.get("state") == "error",
            start_idx=diag_idx_sil,
            timeout_s=10.0,
        )
        st_after_sil = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
        )
        sil_text = win_sil.read_state().get("text", "")
        sil_clip = session.read_clipboard()
        sil_streams = session.active_mic_streams()
        ls_sil = st_after_sil.get("last_session")
        win_sil.close()

        sil_detail = err_evt_sil.get("detail") if err_evt_sil else None
        sil_ok = (
            err_evt_sil is not None
            and sil_detail in ("microphone_silent", "no_speech_recognized")
            and sil_text == ""
            and sil_clip == sentinel_sil
            and len(sil_streams["pipewire_input_streams"]) == 0
            and isinstance(ls_sil, dict)
            and set(ls_sil.keys()) == {"session_id", "outcome", "recording_ms"}
            and ls_sil.get("outcome") == sil_detail
            and int(ls_sil.get("session_id", 0)) > int(ls_ns["session_id"])
            and int(ls_sil.get("recording_ms", 0)) >= 800
        )
        results["checks"]["digital_silence_outcome_and_last_session"] = {
            "pass": sil_ok,
            "error_state_event": {
                "state": err_evt_sil.get("state") if err_evt_sil else None,
                "detail": sil_detail,
                "session_id": err_evt_sil.get("session_id") if err_evt_sil else None,
            },
            "target_empty": sil_text == "",
            "clipboard_untouched": sil_clip == sentinel_sil,
            "last_session": ls_sil,
            "mic_streams_after": sil_streams["pipewire_input_streams"],
        }
        assert sil_ok, (
            f"Digital silence check failed: "
            f"{results['checks']['digital_silence_outcome_and_last_session']}"
        )

        # 8. Check E: Non-dock diagnostic subscriber (`spectrum_bins: 0`, commit b36550c)
        all_diag_evts = diag.snapshot()
        diag.close()
        audio_evts = [e for e in all_diag_evts if e.get("event") == "audio"]
        deliver_evts = [e for e in all_diag_evts if e.get("event") == "deliver"]
        state_evts = [e for e in all_diag_evts if e.get("event") == "state"]
        diag_ok = len(state_evts) >= 6 and len(audio_evts) == 0 and len(deliver_evts) == 0
        results["checks"]["diagnostic_subscriber_spectrum_bins_zero"] = {
            "pass": diag_ok,
            "state_event_count": len(state_evts),
            "audio_event_count": len(audio_evts),
            "deliver_event_count": len(deliver_evts),
        }
        assert diag_ok, (
            f"Diagnostic subscriber check failed: "
            f"{results['checks']['diagnostic_subscriber_spectrum_bins_zero']}"
        )

        # 9. Check F: Clean shutdown, privacy log check, zero temp audio, host dconf untouched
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
        leaked = [tok for tok in ("concord", "amidst", "tents") if tok in combined]
        temp_audio = [
            str(p.relative_to(session.root))
            for sub in ("run", "cache", "state", "config")
            for p in (session.root / sub).rglob("*")
            if p.is_file() and p.suffix.lower() in (".wav", ".pcm", ".raw", ".flac", ".ogg")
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
        assert priv_ok, f"Privacy check failed: {results['checks']['privacy_logs_and_zero_temp_audio']}"

        session.assert_host_dconf_untouched()
        results["checks"]["host_dconf_untouched"] = {"pass": True}

    results["total_elapsed_s"] = round(time.monotonic() - t_run_start, 2)
    results["passed"] = all(c["pass"] for c in results["checks"].values())
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Isolated 2880x1800 @ 2.0x prefer-dark hidden-idle, >12s hold & last_session regression"
    )
    parser.add_argument("--bin", dest="bin_path", default=None)
    parser.add_argument("--engine-bin", default=None)
    parser.add_argument("--models-dir", default=None)
    parser.add_argument("--device", default="vulkan:dgpu")
    parser.add_argument("--quantization", default="q4_k_m")
    parser.add_argument("--screenshots-dir", default=str(QA_DIR / "results"))
    parser.add_argument(
        "--save-json",
        default=str(QA_DIR / "results" / "hidpi_2x_dark_last_session.json"),
    )
    parser.add_argument("--keep-tmp", action="store_true")
    args = parser.parse_args()

    bin_path = _find_release_binary(args.bin_path)
    ext_dir = _find_extension_dir()
    if not bin_path or not ext_dir:
        raise RuntimeError("Missing target/release/inkwisp or GNOME extension directory")

    engine_bin = Path(args.engine_bin) if args.engine_bin else _find_default_engine_bin("native")
    models_dir = Path(args.models_dir) if args.models_dir else _find_default_models_dir()

    report = run_regression(
        bin_path=bin_path,
        ext_dir=ext_dir,
        engine_bin=engine_bin,
        models_dir=models_dir,
        device=args.device,
        quantization=args.quantization,
        screenshots_dir=Path(args.screenshots_dir),
        keep_tmp=args.keep_tmp,
    )

    if args.save_json:
        out = Path(args.save_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
