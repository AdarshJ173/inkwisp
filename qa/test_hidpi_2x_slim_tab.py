#!/usr/bin/env python3
"""Isolated headless GNOME Shell 51.2 regression for the slim 120x16 pure-black 5-bar tab.

Validates in a single fast (<1 min) isolated run at 2880x1800 @ 2.0x (prefer-dark,
maximized Adwaita Dark #242424 GTK4 editable window) with zero host desktop or
physical input impact:
- Hidden-at-idle default (`idle-visibility == 'hidden'`): strictly 0 visible dock
  pixels, hidden 0x0 hit target (no invisible hit area), all actors hidden,
  mounted via `addTopChrome` strictly above `global.top_window_group`.
- Continuous >12s (~12.75s) simulated ASUS Copilot HOLD (`125,42,193`) with
  realistic `KEY_F23` auto-repeats AND ~5.4s midway silence/low-noise pauses:
  - 4 lightweight screenshot checkpoints at ~1s (speaking), ~4s (digital silence),
    ~8s (ambient low noise), and ~12s (speaking again); all native `GdkPixbuf`
    pixel analysis runs after release for zero timing skew.
  - Validates exact 120x16-ish logical flush bottom-center bounds (`240x32`
    physical px at 2x), pure-black tapered-shoulder silhouette (`bottom_span >
    top_span`, flush to bottom edge, 0 glow above tab), strictly 5 rendered
    white vertical signal bars at every checkpoint including silence/low noise,
    and strictly 0 red LED/glow pixels during listening.
  - Asserts zero premature stop or paste during hold, paste ONLY on simulated
    release (`193,42,125`), emerald checkmark on `pasted`, and clean retract
    back to hidden idle (0x0 hit target).
- `no_speech_recognized` (ambient low noise -> crimson cross + error pill,
  untouched clipboard, `last_session`), digital silence (`microphone_silent`),
  non-dock diagnostic subscriber (`spectrum_bins: 0`), clean shutdown, zero
  log leaks/temp audio, and untouched host `dconf`.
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
DARK_BG_HEX = "#242424"
DARK_BG_RGB = (36, 36, 36)


def _install_zorder_probe(session: IsolatedDesktopSession) -> str:
    """Install ephemeral QA-only z-order, geometry & child-bar inspector strictly in temp root."""
    dest = session.extensions_dir / ZPROBE_UUID
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "metadata.json").write_text(
        json.dumps(
            {
                "uuid": ZPROBE_UUID,
                "name": "Inkwisp QA Z-Order Probe",
                "description": "Ephemeral isolated z-order/geometry/bar inspector",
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

function actorInfo(c, uiIndex) {
    const [tx, ty] = c.get_transformed_position();
    const [tw, th] = c.get_transformed_size();
    const x = Number.isFinite(tx) ? Math.round(tx) : Math.round(c.x ?? 0);
    const y = Number.isFinite(ty) ? Math.round(ty) : Math.round(c.y ?? 0);
    const w = Number.isFinite(tw) ? Math.round(tw) : Math.round(c.width ?? 0);
    const h = Number.isFinite(th) ? Math.round(th) : Math.round(c.height ?? 0);
    const children = [];
    if (typeof c.get_children === 'function') {
        for (const sub of c.get_children()) {
            const subStyle = sub.style_class ?? '';
            const subName = sub.accessible_name ?? '';
            if (subStyle.includes('inkwisp-dock') || subName.startsWith('Inkwisp')) {
                children.push(actorInfo(sub, uiIndex));
            }
        }
    }
    return {
        ui_index: uiIndex,
        style_class: c.style_class ?? '',
        accessible_name: c.accessible_name ?? '',
        text: typeof c.text === 'string' ? c.text : null,
        visible: Boolean(c.visible),
        opacity: Number(c.opacity),
        x,
        y,
        w,
        h,
        children,
    };
}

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
                inkwispActors.push(actorInfo(c, i));
            }
        }

        const inkwispExt = Main.extensionManager.lookup('inkwisp-dock@inkwisp.app');
        const inkwispObj = inkwispExt?.stateObj ?? null;

        return JSON.stringify({
            monitor: mon
                ? {
                      x: mon.x,
                      y: mon.y,
                      w: mon.width,
                      h: mon.height,
                      geometry_scale: mon.geometry_scale,
                      in_fullscreen: Boolean(mon.inFullscreen),
                  }
                : null,
            inkwisp_runtime: {
                found: Boolean(inkwispObj),
                unredirect_disabled: inkwispObj ? Boolean(inkwispObj._unredirectDisabled) : null,
                compositor_has_unredirect_api: Boolean(
                    typeof global.compositor?.disable_unredirect === 'function' &&
                    typeof global.compositor?.enable_unredirect === 'function'
                ),
                screen_locked: Boolean(inkwispObj?._bridge?.isScreenLocked?.()),
            },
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


def _flatten_actors(nodes: list[dict]) -> list[dict]:
    flat: list[dict] = []
    for n in nodes:
        flat.append(n)
        flat.extend(_flatten_actors(n.get("children", [])))
    return flat


def _extract_actors(zinfo: dict) -> dict:
    top_actors = zinfo.get("inkwisp_actors", [])
    all_actors = _flatten_actors(top_actors)

    def _find_top(cls: str) -> Optional[dict]:
        return next((a for a in top_actors if cls in a.get("style_class", "")), None)

    def _find_any(cls: str) -> Optional[dict]:
        return next((a for a in all_actors if cls in a.get("style_class", "")), None)

    bars = [
        {
            "visible": a["visible"],
            "x": a["x"],
            "y": a["y"],
            "w": a["w"],
            "h": a["h"],
        }
        for a in all_actors
        if "inkwisp-dock-bar" in a.get("style_class", "").split()
    ]
    return {
        "paint": _find_top("inkwisp-dock-paint-container"),
        "hit": _find_top("inkwisp-dock-hit-target"),
        "error_pill": _find_any("inkwisp-dock-error-pill"),
        "bars_box": _find_any("inkwisp-dock-bars"),
        "bars": bars,
        "glyph": _find_any("inkwisp-dock-glyph"),
        "rec_led": _find_any("inkwisp-dock-rec-led"),
    }


def _strip_children(actor: Optional[dict]) -> Optional[dict]:
    if actor is None:
        return None
    return {k: v for k, v in actor.items() if k != "children"}


def _analyze_slim_tab_png(
    png_path: Path,
    bg_rgb: tuple[int, int, int] = DARK_BG_RGB,
    crop_half_w: int = 240,
    crop_h: int = 100,
) -> dict:
    """Fast native GdkPixbuf analysis of the 120x16-logical (240x32-physical @ 2x) bottom-center tab.

    Measures:
    - Idle cleanliness (`distinct_from_bg_pixels` vs maximized dark window background).
    - Pure-black tapered-shoulder tab silhouette (`pure_black_tab_pixels`, flush bottom edge,
      bottom horizontal span vs top shoulder span, height, and 0 glow pixels above the tab).
    - Real rendered white vertical signal bars (`white_bar_count`, exact physical widths/heights/gaps).
    - Red (`#ff453a` / `#ff3b30`) and green (`#30d158`) accent pixels.
    """
    pb = GdkPixbuf.Pixbuf.new_from_file(str(png_path))
    w = pb.get_width()
    h = pb.get_height()
    n_ch = pb.get_n_channels()
    stride = pb.get_rowstride()
    pixels = pb.get_pixels()

    cx = w // 2
    x0 = max(0, cx - crop_half_w)
    x1 = min(w, cx + crop_half_w)
    y0 = max(0, h - crop_h)
    y1 = h
    assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h

    bg_r, bg_g, bg_b = bg_rgb
    tab_zone_y0 = max(y0, h - 40)  # 40 physical px = 20 logical px at 2x
    bar_x0 = max(x0, cx - 90)
    bar_x1 = min(x1, cx + 90)

    distinct_bg = 0
    distinct_above_tab = 0
    pure_black_tab_px = 0
    bright_white_px = 0
    red_accent = 0
    green_accent = 0
    min_luma = 255
    max_luma = 0

    # Per-row tab interior span (pure black OR bright white bar inside bottom 40 px)
    row_spans: dict[int, tuple[int, int]] = {}
    # Per-column white bar pixel y-range inside central band
    col_white_ys: dict[int, list[int]] = {}

    row_start_byte = x0 * n_ch
    row_end_byte = x1 * n_ch
    for y in range(y0, y1):
        base = y * stride
        row = pixels[base + row_start_byte : base + row_end_byte]
        r_left = None
        r_right = None
        in_tab_zone = y >= tab_zone_y0
        for idx, i in enumerate(range(0, len(row), n_ch)):
            x = x0 + idx
            r = row[i]
            g = row[i + 1]
            b = row[i + 2]
            diff = abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b)
            if diff >= 18:
                distinct_bg += 1
                if not in_tab_zone:
                    distinct_above_tab += 1

            luma = (299 * r + 587 * g + 114 * b) // 1000
            if luma < min_luma:
                min_luma = luma
            if luma > max_luma:
                max_luma = luma

            is_pure_black = r <= 10 and g <= 10 and b <= 10
            is_white_bar = (
                r >= 150
                and g >= 150
                and b >= 150
                and (max(r, g, b) - min(r, g, b)) <= 28
            )

            if in_tab_zone:
                if is_pure_black:
                    pure_black_tab_px += 1
                if is_white_bar:
                    bright_white_px += 1
                    if bar_x0 <= x < bar_x1:
                        col_white_ys.setdefault(x, []).append(y)
                if is_pure_black or is_white_bar:
                    if r_left is None:
                        r_left = x
                    r_right = x

            if r > 150 and r > 2 * g and r > 2 * b:
                red_accent += 1
            if g > 140 and g > r + 20 and g > b + 20:
                green_accent += 1

        if r_left is not None and r_right is not None:
            row_spans[y] = (r_left, r_right)

    # Compute tab shape geometry from row_spans
    tab_shape: dict = {
        "detected": False,
        "tab_top_y": None,
        "tab_bottom_y": None,
        "tab_height_px": 0,
        "bottom_span_px": 0,
        "top_shoulder_span_px": 0,
        "shoulder_taper_px": 0,
        "tapered_shoulders": False,
        "flush_to_bottom": False,
    }
    if row_spans:
        ys_sorted = sorted(row_spans.keys())
        top_y = ys_sorted[0]
        bot_y = ys_sorted[-1]
        # Bottom span measured across bottom 3 rows; top shoulder span measured 2..4 px below top_y
        bot_spans = [
            row_spans[yy][1] - row_spans[yy][0] + 1
            for yy in ys_sorted[-3:]
            if yy in row_spans
        ]
        top_sample_ys = [yy for yy in range(top_y + 1, min(bot_y, top_y + 5)) if yy in row_spans]
        if not top_sample_ys:
            top_sample_ys = [top_y]
        top_spans = [row_spans[yy][1] - row_spans[yy][0] + 1 for yy in top_sample_ys]
        bot_span = max(bot_spans)
        top_span = min(top_spans)
        taper = bot_span - top_span
        tab_shape = {
            "detected": True,
            "tab_top_y": top_y,
            "tab_bottom_y": bot_y,
            "tab_height_px": bot_y - top_y + 1,
            "bottom_span_px": bot_span,
            "top_shoulder_span_px": top_span,
            "shoulder_taper_px": taper,
            "tapered_shoulders": taper >= 12,
            "flush_to_bottom": bot_y >= h - 2,
        }

    # Group contiguous bright white columns into individual vertical bars
    bars_detected: list[dict] = []
    if col_white_ys:
        xs = sorted(col_white_ys.keys())
        run_start = xs[0]
        run_prev = xs[0]
        run_ys = list(col_white_ys[xs[0]])
        for x in xs[1:]:
            if x == run_prev + 1:
                run_prev = x
                run_ys.extend(col_white_ys[x])
            else:
                bars_detected.append(
                    {
                        "x0": run_start,
                        "x1": run_prev,
                        "width_px": run_prev - run_start + 1,
                        "y0": min(run_ys),
                        "y1": max(run_ys),
                        "height_px": max(run_ys) - min(run_ys) + 1,
                        "pixels": len(run_ys),
                    }
                )
                run_start = x
                run_prev = x
                run_ys = list(col_white_ys[x])
        bars_detected.append(
            {
                "x0": run_start,
                "x1": run_prev,
                "width_px": run_prev - run_start + 1,
                "y0": min(run_ys),
                "y1": max(run_ys),
                "height_px": max(run_ys) - min(run_ys) + 1,
                "pixels": len(run_ys),
            }
        )

    bar_gaps = [
        bars_detected[i + 1]["x0"] - bars_detected[i]["x1"] - 1
        for i in range(len(bars_detected) - 1)
    ]

    return {
        "png_size": [w, h],
        "crop": [x0, y0, x1, y1],
        "bg_hex": f"#{bg_r:02x}{bg_g:02x}{bg_b:02x}",
        "distinct_from_bg_pixels": distinct_bg,
        "distinct_above_tab_zone_pixels": distinct_above_tab,
        "pure_black_tab_pixels": pure_black_tab_px,
        "bright_white_pixels_in_tab": bright_white_px,
        "red_accent_pixels": red_accent,
        "green_accent_pixels": green_accent,
        "min_luma": min_luma,
        "max_luma": max_luma,
        "tab_shape": tab_shape,
        "white_bar_count": len(bars_detected),
        "white_bar_widths_px": [b["width_px"] for b in bars_detected],
        "white_bar_heights_px": [b["height_px"] for b in bars_detected],
        "white_bar_gaps_px": bar_gaps,
        "white_bars": bars_detected,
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
        "mode": "isolated_2x_slim_tab_120x16_5_white_bars",
        "environment": "isolated_headless_gnome_shell_51_2880x1800_2x_prefer_dark_adwaita_242424",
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
            "t0": "perf_counter immediately before simulated F23 key-up (193), including modifier releases (42, 125)",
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

        # Verify GNOME Shell loaded this checkout, not a cached older extension.
        ext_info_res = session.run_cmd(
            ["gnome-extensions", "info", EXTENSION_UUID], timeout_s=5.0, check=True
        )
        ext_info_lines = [ln.strip() for ln in ext_info_res.stdout.splitlines()]
        loaded_version = next(
            (ln.split(":", 1)[1].strip() for ln in ext_info_lines if ln.startswith("Version:")),
            None,
        )
        loaded_state = next(
            (ln.split(":", 1)[1].strip() for ln in ext_info_lines if ln.startswith("State:")),
            None,
        )
        expected = str(json.loads((ext_dir / "metadata.json").read_text())["version"])
        version_ok = loaded_version == expected and loaded_state == "ACTIVE"
        results["checks"][f"extension_loaded_version_{expected}"] = {
            "pass": version_ok,
            "loaded_version": loaded_version,
            "loaded_state": loaded_state,
        }
        assert version_ok, f"Expected loaded Version {expected} ACTIVE, got: {ext_info_res.stdout}"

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

        # 3. Start updated real Inkwisp daemon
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

        # Connect non-dock diagnostic subscriber with spectrum_bins=0
        diag = DiagnosticSubscriber(session.control_socket)
        diag.start()
        sub_ack = diag.wait_for(lambda e: e.get("event") == "subscribed", timeout_s=5.0)
        assert sub_ack is not None, "Diagnostic subscriber did not receive subscribed ack"

        # 4. Launch maximized Adwaita Dark (#242424) GTK4 editable window at 2x
        win = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Slim Tab Verification",
            maximize=True,
            dark=True,
            bg_hex=DARK_BG_HEX,
        )
        win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.6)

        # Check A: Hidden-at-idle default + above top_window_group z-order + 0 visible pixels + 0x0 hit area + no red LED actor
        zinfo_idle = _query_zprobe(session)
        actors_idle = _extract_actors(zinfo_idle)
        paint_idle = _strip_children(actors_idle["paint"])
        hit_idle = _strip_children(actors_idle["hit"])
        bars_box_idle = _strip_children(actors_idle["bars_box"])
        glyph_idle = _strip_children(actors_idle["glyph"])
        err_idle = _strip_children(actors_idle["error_pill"])
        rec_led_idle = _strip_children(actors_idle["rec_led"])
        mon = zinfo_idle.get("monitor") or {}
        rt_idle = zinfo_idle.get("inkwisp_runtime") or {}
        top_win_idx = int(zinfo_idle.get("top_window_group_idx", -1))
        win_idx = int(zinfo_idle.get("window_group_idx", -1))

        shot_idle = screenshots_dir / "isolated_2x_slim_tab_idle.png"
        session.capture_isolated_screenshot(shot_idle)
        results["screenshots"]["idle_2x_slim_tab"] = str(shot_idle.relative_to(REPO_ROOT))
        idle_px = _analyze_slim_tab_png(shot_idle)

        above_top_win_group = (
            paint_idle is not None
            and hit_idle is not None
            and top_win_idx >= 0
            and paint_idle["ui_index"] > top_win_idx
            and hit_idle["ui_index"] > top_win_idx
        )
        idle_unredirect_ok = (
            rt_idle.get("found") is True
            and rt_idle.get("compositor_has_unredirect_api") is True
            and rt_idle.get("unredirect_disabled") is False
            and mon.get("in_fullscreen") is False
        )
        idle_hidden_ok = (
            idle_vis_default == "hidden"
            and mon.get("w") == 1440
            and mon.get("h") == 900
            and above_top_win_group
            and idle_unredirect_ok
            and rec_led_idle is None
            and paint_idle["visible"] is False
            and hit_idle["visible"] is False
            and hit_idle["w"] == 0
            and hit_idle["h"] == 0
            and (bars_box_idle is None or bars_box_idle["visible"] is False)
            and (glyph_idle is None or glyph_idle["visible"] is False)
            and (err_idle is None or err_idle["visible"] is False)
            and idle_px["distinct_from_bg_pixels"] == 0
            and idle_px["pure_black_tab_pixels"] == 0
            and idle_px["white_bar_count"] == 0
            and idle_px["red_accent_pixels"] == 0
        )
        results["checks"]["slim_tab_idle_hidden_zero_pixels_and_zorder"] = {
            "pass": idle_hidden_ok,
            "idle_visibility_default": idle_vis_default,
            "monitor": mon,
            "inkwisp_runtime": rt_idle,
            "window_group_idx": win_idx,
            "top_window_group_idx": top_win_idx,
            "ui_group_total": zinfo_idle.get("ui_group_total"),
            "above_top_window_group": above_top_win_group,
            "rec_led_actor_present": rec_led_idle is not None,
            "paint_container": paint_idle,
            "hit_target": hit_idle,
            "bars_box": bars_box_idle,
            "glyph": glyph_idle,
            "error_pill": err_idle,
            "idle_bottom_center_pixels": idle_px,
        }
        assert idle_hidden_ok, (
            f"Slim tab hidden-at-idle check failed: "
            f"{results['checks']['slim_tab_idle_hidden_zero_pixels_and_zorder']}"
        )

        # 5. Check B: Continuous >12s (~12.75s) simulated ASUS Copilot HOLD with repeats
        #    and ~5.4s midway silence/low-noise pauses; 4 lightweight checkpoints (~1s, ~4s, ~8s, ~12s).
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
                shot_cp = screenshots_dir / f"isolated_2x_slim_tab_hold_{tag}.png"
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
                results["screenshots"][f"hold_{tag}_2x_slim_tab"] = str(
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
                        "monitor_in_fullscreen": (z_cp.get("monitor") or {}).get("in_fullscreen"),
                        "inkwisp_runtime": z_cp.get("inkwisp_runtime") or {},
                        "paint_container": _strip_children(actors_cp["paint"]),
                        "hit_target": _strip_children(actors_cp["hit"]),
                        "bars_box": _strip_children(actors_cp["bars_box"]),
                        "bars": actors_cp["bars"],
                        "glyph": _strip_children(actors_cp["glyph"]),
                        "error_pill": _strip_children(actors_cp["error_pill"]),
                        "rec_led": _strip_children(actors_cp["rec_led"]),
                    }
                )
                next_cp_idx += 1

            time.sleep(0.025)

        # Ensure zero premature state exits and zero pasted text BEFORE release
        text_before_release = win.read_state().get("text", "")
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
        shot_pasted = screenshots_dir / "isolated_2x_slim_tab_pasted.png"
        session.capture_isolated_screenshot(shot_pasted)
        results["screenshots"]["pasted_2x_slim_tab"] = str(shot_pasted.relative_to(REPO_ROOT))

        st_after_paste = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
        )
        t_idle_start = time.monotonic()
        retract_deadline = t_idle_start + 1.5
        hit_post_idle = paint_post_idle = bars_box_post_idle = glyph_post_idle = None
        rt_post_idle = {}
        while True:
            z_post_idle = _query_zprobe(session)
            rt_post_idle = z_post_idle.get("inkwisp_runtime") or {}
            actors_post_idle = _extract_actors(z_post_idle)
            hit_post_idle = _strip_children(actors_post_idle["hit"])
            paint_post_idle = _strip_children(actors_post_idle["paint"])
            bars_box_post_idle = _strip_children(actors_post_idle["bars_box"])
            glyph_post_idle = _strip_children(actors_post_idle["glyph"])
            if (
                paint_post_idle is not None
                and paint_post_idle["visible"] is False
                and hit_post_idle is not None
                and hit_post_idle["visible"] is False
                and hit_post_idle["w"] == 0
                and hit_post_idle["h"] == 0
                and rt_post_idle.get("unredirect_disabled") is False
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

        # Post-release native GdkPixbuf analysis of all 4 hold checkpoints + pasted frame
        checkpoints = []
        for cp in raw_checkpoints:
            px_cp = _analyze_slim_tab_png(cp["shot_path"])
            paint_cp = cp["paint_container"]
            hit_cp = cp["hit_target"]
            bars_box_cp = cp["bars_box"]
            bars_cp = cp["bars"]
            err_cp = cp["error_pill"]
            led_cp = cp["rec_led"]
            cp_top_idx = cp["top_window_group_idx"]
            shape = px_cp["tab_shape"]

            cp_above_top = (
                paint_cp is not None
                and hit_cp is not None
                and cp_top_idx >= 0
                and paint_cp["ui_index"] > cp_top_idx
                and hit_cp["ui_index"] > cp_top_idx
            )
            slim_paint_bounds = (
                paint_cp is not None
                and 112 <= paint_cp["w"] <= 128
                and 14 <= paint_cp["h"] <= 20
                and abs((paint_cp["x"] + paint_cp["w"] / 2.0) - 720.0) <= 2.0
                and abs((paint_cp["y"] + paint_cp["h"]) - 900.0) <= 2.0
            )
            slim_hit_bounds = (
                hit_cp is not None
                and 112 <= hit_cp["w"] <= 128
                and 14 <= hit_cp["h"] <= 20
                and abs((hit_cp["x"] + hit_cp["w"] / 2.0) - 720.0) <= 2.0
                and abs((hit_cp["y"] + hit_cp["h"]) - 900.0) <= 2.0
            )
            bars_scene_ok = (
                bars_box_cp is not None
                and bars_box_cp["visible"] is True
                and len(bars_cp) == 5
                and all(b["visible"] is True and 1 <= b["w"] <= 4 and b["h"] >= 3 for b in bars_cp)
            )
            bars_pixels_ok = (
                px_cp["white_bar_count"] == 5
                and all(1 <= bw <= 6 for bw in px_cp["white_bar_widths_px"])
                and all(bh >= 4 for bh in px_cp["white_bar_heights_px"])
                and px_cp["white_bar_heights_px"][2] >= 16
            )
            shape_pixels_ok = (
                shape["detected"] is True
                and shape["flush_to_bottom"] is True
                and shape["tapered_shoulders"] is True
                and 200 <= shape["bottom_span_px"] <= 248
                and 26 <= shape["tab_height_px"] <= 36
                and px_cp["pure_black_tab_pixels"] >= 3000
                and px_cp["distinct_above_tab_zone_pixels"] == 0
            )
            zero_red_ok = led_cp is None and px_cp["red_accent_pixels"] == 0
            err_hidden = err_cp is None or err_cp["visible"] is False
            timing_accurate = abs(cp["capture_start_s"] - cp["target_s"]) <= 0.45
            cp_rt = cp.get("inkwisp_runtime") or {}
            unredirect_inhibited_nonfullscreen = (
                cp.get("monitor_in_fullscreen") is False
                and cp_rt.get("found") is True
                and cp_rt.get("compositor_has_unredirect_api") is True
                and cp_rt.get("unredirect_disabled") is True
            )

            cp_pass = (
                cp["daemon_state"] == "listening"
                and len(cp["mic_streams"]) >= 1
                and paint_cp is not None
                and hit_cp is not None
                and paint_cp["visible"] is True
                and hit_cp["visible"] is True
                and cp_above_top
                and slim_paint_bounds
                and slim_hit_bounds
                and bars_scene_ok
                and bars_pixels_ok
                and shape_pixels_ok
                and zero_red_ok
                and unredirect_inhibited_nonfullscreen
                and err_hidden
                and timing_accurate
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
                    "monitor_in_fullscreen": cp.get("monitor_in_fullscreen"),
                    "unredirect_disabled": cp_rt.get("unredirect_disabled"),
                    "unredirect_inhibited_nonfullscreen": unredirect_inhibited_nonfullscreen,
                    "slim_paint_bounds_ok": slim_paint_bounds,
                    "slim_hit_bounds_ok": slim_hit_bounds,
                    "bars_scene_ok": bars_scene_ok,
                    "bars_pixels_ok": bars_pixels_ok,
                    "shape_pixels_ok": shape_pixels_ok,
                    "zero_red_ok": zero_red_ok,
                    "paint_container": paint_cp,
                    "hit_target": hit_cp,
                    "bars": bars_cp,
                    "bottom_center_pixels": px_cp,
                }
            )

        pasted_px = _analyze_slim_tab_png(shot_pasted)
        pasted_visual_ok = (
            pasted_px["tab_shape"]["detected"] is True
            and pasted_px["pure_black_tab_pixels"] >= 3000
            and pasted_px["green_accent_pixels"] >= 12
            and pasted_px["white_bar_count"] == 0
            and pasted_px["red_accent_pixels"] == 0
        )

        long_hold_ok = (
            all(cp["pass"] for cp in checkpoints)
            and len(checkpoints) == 4
            and len(mid_hold_events) == 0
            and text_before_release == ""
            and bool(pasted_text)
            and norm_p == norm_c
            and "concord" in norm_p
            and "tents" in norm_p
            and pasted_visual_ok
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
            and rt_post_idle.get("unredirect_disabled") is False
        )
        results["checks"]["slim_tab_long_hold_12s_with_pauses_and_release_paste"] = {
            "pass": long_hold_ok,
            "hold_duration_s": hold_duration_s,
            "f23_repeat_injections": repeat_count,
            "text_before_release_empty": text_before_release == "",
            "premature_non_listening_events_during_hold": mid_hold_events,
            "checkpoints": checkpoints,
            "pasted_visual_ok": pasted_visual_ok,
            "pasted_bottom_center_pixels": pasted_px,
            "release_to_paste_ms": round(t_paste_ms, 2),
            "release_to_clipboard_verified_by_ms": round(t_clip_ms, 2),
            "pasted_len": len(pasted_text),
            "clipboard_matches": norm_p == norm_c,
            "last_session": ls_pasted,
            "retract_to_hidden_ms": retract_to_hidden_ms,
            "post_paste_idle_unredirect_disabled": rt_post_idle.get("unredirect_disabled"),
            "post_paste_idle_paint_container": paint_post_idle,
            "post_paste_idle_hit_target": hit_post_idle,
            "post_paste_idle_bars_box": bars_box_post_idle,
            "post_paste_idle_glyph": glyph_post_idle,
            "sessions_completed": st_after_paste.get("sessions_completed"),
            "mic_streams_after": streams_after_speech["pipewire_input_streams"],
        }
        assert long_hold_ok, (
            f"Slim tab >12s hold check failed: "
            f"{results['checks']['slim_tab_long_hold_12s_with_pauses_and_release_paste']}"
        )
        win.close()
        time.sleep(0.2)

        # 6. Check C: Ambient low noise -> `no_speech_recognized` + crimson cross + error pill
        sentinel_noise = "NO_SPEECH_SENTINEL_UNTOUCHED"
        session.set_clipboard(sentinel_noise)
        win_ns = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Slim Tab No Speech",
            maximize=True,
            dark=True,
            bg_hex=DARK_BG_HEX,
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
        err_pill_ns = None
        if err_evt_ns is not None:
            time.sleep(0.18)
            z_ns = _query_zprobe(session)
            err_pill_ns = _strip_children(_extract_actors(z_ns)["error_pill"])
            shot_ns = screenshots_dir / "isolated_2x_slim_tab_no_speech.png"
            session.capture_isolated_screenshot(shot_ns)
            results["screenshots"]["no_speech_2x_slim_tab"] = str(shot_ns.relative_to(REPO_ROOT))

        st_after_ns = _wait_status(
            session, bin_path, lambda s: s.get("state") == "idle", timeout_s=8.0
        )
        ns_text = win_ns.read_state().get("text", "")
        ns_clip = session.read_clipboard()
        ns_streams = session.active_mic_streams()
        ls_ns = st_after_ns.get("last_session")
        win_ns.close()

        ns_px = _analyze_slim_tab_png(shot_ns, crop_half_w=320, crop_h=140) if shot_ns else None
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
            and ns_px["red_accent_pixels"] >= 10
            and err_pill_ns is not None
            and err_pill_ns["visible"] is True
        )
        results["checks"]["no_speech_recognized_low_noise_and_last_session"] = {
            "pass": ns_ok,
            "error_state_event": {
                "state": err_evt_ns.get("state") if err_evt_ns else None,
                "detail": err_evt_ns.get("detail") if err_evt_ns else None,
                "session_id": err_evt_ns.get("session_id") if err_evt_ns else None,
            },
            "error_pill": err_pill_ns,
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
            title="Inkwisp 2x Slim Tab Digital Silence",
            maximize=True,
            dark=True,
            bg_hex=DARK_BG_HEX,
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

        # 7b. Check D2: Neutral-gray (#7e7e7e) actual-size silhouette capture + Escape cancel
        neutral_gray_hex = "#7e7e7e"
        neutral_gray_rgb = (126, 126, 126)
        win_gray = session.launch_dummy_target(
            mode="editable",
            title="Inkwisp 2x Slim Tab Neutral Gray Silhouette",
            maximize=True,
            dark=True,
            bg_hex=neutral_gray_hex,
        )
        win_gray.wait_for_focus(timeout_s=5.0)
        time.sleep(0.25)

        session.inject_asus_copilot_press()
        _wait_status(session, bin_path, lambda s: s.get("state") == "listening", timeout_s=5.0)
        time.sleep(0.22)
        z_gray_active = _query_zprobe(session)
        shot_gray = screenshots_dir / "isolated_2x_slim_tab_neutral_gray.png"
        session.capture_isolated_screenshot(shot_gray)
        results["screenshots"]["neutral_gray_2x_slim_tab"] = str(shot_gray.relative_to(REPO_ROOT))
        session.inject_escape()
        session.inject_asus_copilot_release()
        _wait_status(session, bin_path, lambda s: s.get("state") == "idle", timeout_s=5.0)
        time.sleep(0.15)
        z_gray_idle = _query_zprobe(session)
        win_gray.close()

        gray_px = _analyze_slim_tab_png(shot_gray, bg_rgb=neutral_gray_rgb)
        gray_shape = gray_px["tab_shape"]
        gray_active_rt = z_gray_active.get("inkwisp_runtime") or {}
        gray_idle_rt = z_gray_idle.get("inkwisp_runtime") or {}
        gray_ok = (
            gray_shape["detected"] is True
            and gray_shape["flush_to_bottom"] is True
            and gray_shape["tapered_shoulders"] is True
            and 200 <= gray_shape["bottom_span_px"] <= 248
            and 26 <= gray_shape["tab_height_px"] <= 36
            and gray_px["pure_black_tab_pixels"] >= 3000
            and gray_px["distinct_above_tab_zone_pixels"] == 0
            and gray_px["white_bar_count"] == 5
            and gray_px["red_accent_pixels"] == 0
            and gray_active_rt.get("unredirect_disabled") is True
            and gray_idle_rt.get("unredirect_disabled") is False
        )
        results["checks"]["neutral_gray_silhouette_and_5_bars"] = {
            "pass": gray_ok,
            "bg_hex": neutral_gray_hex,
            "active_unredirect_disabled": gray_active_rt.get("unredirect_disabled"),
            "post_escape_idle_unredirect_disabled": gray_idle_rt.get("unredirect_disabled"),
            "bottom_center_pixels": gray_px,
        }
        assert gray_ok, (
            f"Neutral-gray silhouette check failed: "
            f"{results['checks']['neutral_gray_silhouette_and_5_bars']}"
        )

        # 8. Check E: Non-dock diagnostic subscriber (`spectrum_bins: 0`)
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
        description="Isolated 2880x1800 @ 2.0x slim 120x16 pure-black 5-bar tab regression"
    )
    parser.add_argument("--bin", dest="bin_path", default=None)
    parser.add_argument("--engine-bin", default=None)
    parser.add_argument("--models-dir", default=None)
    parser.add_argument("--device", default="vulkan:dgpu")
    parser.add_argument("--quantization", default="q4_k_m")
    parser.add_argument("--screenshots-dir", default=str(QA_DIR / "results"))
    parser.add_argument(
        "--save-json",
        default=str(QA_DIR / "results" / "hidpi_2x_slim_tab.json"),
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
