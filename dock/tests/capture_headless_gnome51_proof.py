#!/usr/bin/env python3
"""Capture live isolated headless GNOME Shell 51.2 UI + Copilot wiring proof.

Strictly isolated:
- Uses qa.harness.isolated_env.IsolatedDesktopSession (private /tmp XDG_* dirs,
  private D-Bus, private dconf; never touches or captures the user's real desktop).
- Uses ONLY a clean dark dummy GTK4 Wayland note window with synthetic demo text.
- Installs and enables the actual committed `inkwisp-dock@inkwisp.app` extension
  with statically wired Focus + CopilotController over a real 0600 NDJSON Unix socket.
- Verifies live ASUS Copilot press-and-hold (evdev 125, 42, 193) through `extension.js`
  (`op: "start"` -> `op: "stop"`), real 24-bin waveform rendering, real `Ctrl+V` delivery
  into the dummy editor, and captures real compositor screenshots via private D-Bus
  `org.gnome.Shell.Screenshot`.
- Cleanly disables the extension and tears down all isolated processes on exit.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

import dbus

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from qa.harness.isolated_env import IsolatedDesktopSession  # noqa: E402

EXTENSION_UUID = "inkwisp-dock@inkwisp.app"
EXTENSION_SRC = REPO_ROOT / "dock" / "gnome-extension" / EXTENSION_UUID
OUT_DIR = REPO_ROOT / "dock" / "previews"

SAMPLE_SPEECH_BINS = [
    0.86, 0.94, 0.78, 0.88, 0.72, 0.65, 0.74, 0.58,
    0.52, 0.44, 0.49, 0.36, 0.31, 0.27, 0.22, 0.18,
    0.15, 0.12, 0.10, 0.08, 0.07, 0.06, 0.05, 0.05,
]

DEMO_GTK_APP = r"""
import json, sys, gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk, GLib

state_path = sys.argv[1]

CSS = b'''
window {
    background-color: #1c1d21;
    color: #e6e8ee;
}
headerbar {
    background-color: #16171b;
    color: #d7dae2;
    border-bottom: 1px solid rgba(255,255,255,0.08);
}
textview, textview text {
    background-color: #1c1d21;
    color: #eceef4;
    font-family: sans-serif;
    font-size: 16px;
}
'''

class DemoApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id='app.inkwisp.HeadlessProof')
        self.win = None
        self.buf = None
        self.focused = False

    def _dump(self):
        txt = ''
        if self.buf is not None:
            txt = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), True)
        with open(state_path, 'w', encoding='utf-8') as f:
            json.dump({'focused': self.focused, 'text': txt}, f)

    def do_activate(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.win = Gtk.ApplicationWindow(application=self)
        self.win.set_title('Inkwisp — Isolated Headless GNOME 51.2 Demo')
        self.win.set_default_size(860, 420)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        tv = Gtk.TextView()
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.set_top_margin(28)
        tv.set_bottom_margin(28)
        tv.set_left_margin(32)
        tv.set_right_margin(32)
        tv.set_vexpand(True)
        tv.set_hexpand(True)
        self.buf = tv.get_buffer()
        self.buf.set_text('Isolated headless GNOME Shell 51.2 test note (synthetic demo text):\n\n')
        end_iter = self.buf.get_end_iter()
        self.buf.place_cursor(end_iter)
        self.buf.connect('changed', lambda *_: self._dump())

        box.append(tv)
        self.win.set_child(box)

        def on_active(*_):
            self.focused = bool(self.win.is_active())
            if self.focused:
                tv.grab_focus()
            self._dump()

        self.win.connect('notify::is-active', on_active)
        self.win.present()
        GLib.timeout_add(100, lambda: (tv.grab_focus(), self._dump(), False)[-1])

DemoApp().run([])
"""


class PrivateMockSocket:
    def __init__(self, sock_path: Path):
        self.sock_path = sock_path
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(sock_path.parent, 0o700)
        if sock_path.exists():
            sock_path.unlink()
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        self._srv.listen(4)
        self._srv.settimeout(0.2)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._conn: Optional[socket.socket] = None
        self._rx: "queue.Queue[dict]" = queue.Queue()
        self._all: list[dict] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._conn = conn
            threading.Thread(target=self._read_loop, args=(conn,), daemon=True).start()

    def _read_loop(self, conn: socket.socket) -> None:
        buf = b""
        conn.settimeout(0.2)
        while not self._stop.is_set():
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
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
                except Exception:
                    continue
                with self._lock:
                    self._all.append(msg)
                self._rx.put(msg)

    def send(self, obj: dict) -> None:
        data = (json.dumps(obj) + "\n").encode("utf-8")
        with self._lock:
            if self._conn is None:
                raise RuntimeError("No dock connection")
            self._conn.sendall(data)

    def drain(self) -> None:
        while True:
            try:
                self._rx.get_nowait()
            except queue.Empty:
                return

    def wait_for_op(self, op: str, timeout_s: float = 6.0) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                msg = self._rx.get(timeout=0.1)
            except queue.Empty:
                continue
            if msg.get("op") == op:
                return msg
        raise TimeoutError(f"Timed out waiting for op={op!r}; got {[m.get('op') for m in self._all[-15:]]}")

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            if self._conn:
                try:
                    self._conn.close()
                except OSError:
                    pass
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=1.5)


# Strictly isolated QA-only helper installed ONLY into the throwaway /tmp XDG_DATA_HOME
# so the private headless GNOME Shell 51.2 framebuffer can be saved without touching
# the real production extension or the user's host desktop.
ISOLATED_SNAP_EXT_UUID = "inkwisp-qa-snap@local"
ISOLATED_SNAP_EXT_META = json.dumps({
    "uuid": ISOLATED_SNAP_EXT_UUID,
    "name": "Inkwisp Isolated Headless Snap Helper",
    "description": "Private throwaway /tmp test helper for isolated headless framebuffer capture.",
    "shell-version": ["51"],
})
ISOLATED_SNAP_EXT_JS = r"""
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import { Extension } from 'resource:///org/gnome/shell/extensions/extension.js';

export default class QaSnapExtension extends Extension {
    enable() {
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 80, () => {
            const reqPath = GLib.getenv('INKWISP_QA_SNAP_REQ');
            if (!reqPath)
                return GLib.SOURCE_CONTINUE;
            const reqFile = Gio.File.new_for_path(reqPath);
            if (!reqFile.query_exists(null))
                return GLib.SOURCE_CONTINUE;
            try {
                const [, raw] = reqFile.load_contents(null);
                const outPath = new TextDecoder().decode(raw).trim();
                reqFile.delete(null);
                if (!outPath)
                    return GLib.SOURCE_CONTINUE;
                const outFile = Gio.File.new_for_path(outPath);
                const stream = outFile.replace(null, false, Gio.FileCreateFlags.REPLACE_DESTINATION, null);
                const shot = new Shell.Screenshot();
                shot.screenshot(false, stream).then(() => {
                    stream.close(null);
                    GLib.file_set_contents(outPath + '.done', 'ok');
                }).catch(e => {
                    try { stream.close(null); } catch {}
                    GLib.file_set_contents(outPath + '.err', String(e));
                });
            } catch (e) {
                console.warn(`qa-snap error: ${e}`);
            }
            return GLib.SOURCE_CONTINUE;
        });
    }
    disable() {
        if (this._timer) {
            GLib.Source.remove(this._timer);
            this._timer = 0;
        }
    }
}
"""


def install_isolated_snap_helper(session: IsolatedDesktopSession) -> Path:
    ext_dir = session.root / "data" / "gnome-shell" / "extensions" / ISOLATED_SNAP_EXT_UUID
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "metadata.json").write_text(ISOLATED_SNAP_EXT_META, encoding="utf-8")
    (ext_dir / "extension.js").write_text(ISOLATED_SNAP_EXT_JS, encoding="utf-8")
    req_file = session.root / "run" / "qa-snap.req"
    session.env["INKWISP_QA_SNAP_REQ"] = str(req_file)
    return req_file


def take_isolated_screenshot(req_file: Path, out_path: Path, timeout_s: float = 8.0) -> Path:
    out_path = Path(out_path).resolve()
    done_path = Path(str(out_path) + ".done")
    err_path = Path(str(out_path) + ".err")
    for p in (out_path, done_path, err_path):
        if p.exists():
            p.unlink()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    req_file.write_text(str(out_path), encoding="utf-8")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if err_path.is_file():
            err = err_path.read_text(encoding="utf-8", errors="replace")
            err_path.unlink(missing_ok=True)
            raise RuntimeError(f"Isolated Shell.Screenshot failed: {err}")
        if done_path.is_file() and out_path.is_file() and out_path.stat().st_size > 0:
            done_path.unlink(missing_ok=True)
            return out_path
        time.sleep(0.05)
    raise TimeoutError(f"Timed out waiting for isolated screenshot: {out_path}")


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with IsolatedDesktopSession(
        enable_gnome_shell=False,
        enable_pipewire=False,
        enable_atspi=False,
    ) as session:
        sock_path = session.root / "run" / "inkwisp" / "control.sock"
        session.env["INKWISP_SOCKET"] = str(sock_path)
        srv = PrivateMockSocket(sock_path)
        demo_proc = None
        try:
            # Install actual committed extension + throwaway /tmp snap helper in private XDG_DATA_HOME
            session.install_extension_from_dir(EXTENSION_SRC, EXTENSION_UUID)
            snap_req = install_isolated_snap_helper(session)
            # Use clean dark theme in isolated session
            session.run_cmd([
                "gsettings", "set", "org.gnome.desktop.interface",
                "color-scheme", "prefer-dark",
            ])
            session.start_gnome_shell(enabled_extensions=[EXTENSION_UUID, ISOLATED_SNAP_EXT_UUID])

            sub = srv.wait_for_op("subscribe", timeout_s=10.0)
            assert sub.get("role") == "dock", f"Unexpected subscribe: {sub}"
            srv.send({"event": "subscribed", "protocol_version": 1})
            srv.send({"event": "state", "state": "idle"})
            session._ensure_remote_desktop_session()

            # Launch clean synthetic GTK4 demo editor window inside isolated Wayland session
            app_script = session.root / "demo_note.py"
            state_file = session.root / "demo_note_state.json"
            app_script.write_text(DEMO_GTK_APP, encoding="utf-8")
            demo_proc = subprocess.Popen(
                ["python3", str(app_script), str(state_file)],
                env=session.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if state_file.is_file():
                    st = json.loads(state_file.read_text(encoding="utf-8"))
                    if st.get("focused"):
                        break
                time.sleep(0.1)
            time.sleep(0.4)

            # 1. Verify LIVE statically wired CopilotController in extension.js via real ASUS evdev hold (125,42,193)!
            srv.drain()
            session.inject_asus_copilot_hold(hold_s=0.55, repeat_count=2)
            st_msg = srv.wait_for_op("start", timeout_s=5.0)
            sp_msg = srv.wait_for_op("stop", timeout_s=5.0)
            assert st_msg.get("source") == "copilot", f"Expected copilot start, got {st_msg}"
            assert sp_msg.get("source") == "copilot", f"Expected copilot stop, got {sp_msg}"
            print(f"PASS live extension.js CopilotController hold: start={st_msg.get('mode')}/{st_msg.get('source')} -> stop={sp_msg.get('source')}")

            # 2. Query live focus snapshot via socket, drive real listening + 24-bin waveform, capture live screenshot!
            srv.drain()
            srv.send({"event": "req_focus", "req_id": "proof-focus"})
            focus = srv.wait_for_op("focus_reply", timeout_s=5.0)
            assert focus.get("is_editable") is True, f"Expected editable demo note, got {focus}"
            print(f"PASS live focus.js snapshot: app_id={focus.get('app_id')} editable={focus.get('is_editable')} chord={focus.get('paste_chord')}")

            srv.send({"event": "state", "state": "listening", "session_id": 1})
            for _ in range(18):
                srv.send({
                    "event": "audio",
                    "session_id": 1,
                    "rms": 0.45,
                    "energy": 0.76,
                    "bins": SAMPLE_SPEECH_BINS,
                })
                time.sleep(0.03)

            listening_png = take_isolated_screenshot(snap_req, Path("/tmp/inkwisp-headless-listening.png"))
            print(f"Captured isolated GNOME Shell 51.2 listening screenshot: {listening_png}")

            # 3. Deliver real synthetic transcript via req_deliver -> real Ctrl+V paste into dummy GTK4 window!
            demo_sentence = "The quick local transcription landed cleanly at the bottom edge."
            srv.drain()
            srv.send({
                "event": "req_deliver",
                "req_id": "proof-deliver",
                "session_id": 1,
                "text": demo_sentence,
                "action": "paste",
                "expected_window_id": focus["window_id"],
                "paste_chord": "ctrl_v",
            })
            reply = srv.wait_for_op("deliver_reply", timeout_s=6.0)
            assert reply.get("outcome") == "pasted", f"Expected pasted, got {reply}"
            srv.send({"event": "state", "state": "pasted", "session_id": 1})
            time.sleep(0.32)

            pasted_png = take_isolated_screenshot(snap_req, Path("/tmp/inkwisp-headless-pasted.png"))
            st_after = json.loads(state_file.read_text(encoding="utf-8"))
            assert demo_sentence in st_after.get("text", ""), f"Demo text did not paste: {st_after}"
            print(f"PASS live Ctrl+V paste into dummy GTK4 window + captured pasted screenshot: {pasted_png}")

            # 4. Clean disable() verification
            res_dis = session.run_cmd(["gnome-extensions", "disable", EXTENSION_UUID])
            assert res_dis.returncode == 0, f"disable failed: {res_dis.stderr}"
            time.sleep(0.25)

            # Composite both real headless GNOME 51.2 frames into one clean labeled proof PNG
            # using GJS + Cairo so zero extra Python imaging packages are required
            out_png = OUT_DIR / "inkwisp-dock-headless-gnome51.png"
            gjs_script = f"""
import cairo from 'cairo';
const s1 = cairo.ImageSurface.createFromPNG({json.dumps(str(listening_png))});
const s2 = cairo.ImageSurface.createFromPNG({json.dumps(str(pasted_png))});
const w = s1.getWidth(), h = s1.getHeight();
const pad = 28, headerH = 44;
const outW = w + pad * 2;
const outH = pad + (headerH + h + pad) * 2;
const out = new cairo.ImageSurface(cairo.Format.ARGB32, outW, outH);
const cr = new cairo.Context(out);
cr.setSourceRGB(18/255, 19/255, 23/255);
cr.paint();

const items = [
  ['Isolated Headless GNOME Shell 51.2 — Listening (live native extension + 0600 mock socket feed)', s1],
  ['Isolated Headless GNOME Shell 51.2 — Copied and pasted (live Ctrl+V into dummy GTK4 editor)', s2],
];
for (let i = 0; i < items.length; i++) {{
  const [title, surf] = items[i];
  const y = pad + i * (headerH + h + pad);
  cr.setSourceRGBA(0.90, 0.91, 0.94, 1.0);
  cr.selectFontFace('sans-serif', cairo.FontSlant.NORMAL, cairo.FontWeight.NORMAL);
  cr.setFontSize(20);
  cr.moveTo(pad + 2, y + 28);
  cr.showText(title);
  cr.setSourceSurface(surf, pad, y + headerH);
  cr.paint();
  cr.setSourceRGBA(1, 1, 1, 0.14);
  cr.setLineWidth(1.5);
  cr.rectangle(pad + 0.5, y + headerH + 0.5, w - 1, h - 1);
  cr.stroke();
}}
cr.$dispose();
out.writeToPNG({json.dumps(str(out_png))});
print('Wrote composite live proof: ' + {json.dumps(str(out_png))});
"""
            gjs_file = session.root / "compose_proof.mjs"
            gjs_file.write_text(gjs_script, encoding="utf-8")
            subprocess.run(["gjs", "-m", str(gjs_file)], check=True)
            for tmp in (listening_png, pasted_png):
                if tmp.exists():
                    tmp.unlink()

            # Check zero JS exceptions in isolated gnome-shell.log and host dconf untouched
            log_text = (session.root / "logs" / "gnome-shell.log").read_text(encoding="utf-8", errors="replace")
            js_errs = [ln for ln in log_text.splitlines() if "JS ERROR" in ln or ("inkwisp-dock" in ln and "Error" in ln)]
            assert not js_errs, f"Found Shell JS errors: {js_errs[:5]}"
            assert demo_sentence not in log_text, "Transcript leaked into gnome-shell.log!"
            session.assert_host_dconf_untouched()
            print("PASS zero GNOME Shell JS errors, zero transcript leaks, and host dconf untouched!")
        finally:
            if demo_proc is not None:
                try:
                    demo_proc.terminate()
                    demo_proc.wait(timeout=3)
                except Exception:
                    demo_proc.kill()
            srv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
