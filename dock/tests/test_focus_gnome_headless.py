#!/usr/bin/env python3
"""Isolated headless GNOME Shell 51 live qualification test for focus.js.

Proves on a real private GNOME Shell 51 Wayland compositor (with
toolkit-accessibility=false, zero AT-SPI bus, zero PipeWire hardware, and zero
mutations to the live host session/dconf) that focus.js accurately classifies:
  1. Real GTK4 editable Gtk.TextView          -> confirmed editable, ctrl_v
  2. Real GTK4 non-editable Gtk.Label         -> non_editable, copy-only (allowPaste=False)
  3. Real GTK4 terminal (org.gnome.Ptyxis)    -> confirmed editable terminal, ctrl_shift_v
  4. Real GTK4 Gtk.PasswordEntry              -> is_sensitive=True, hard cancel (allowClipboard=False)
  5. Same-window editable -> non-editable     -> unchanged window_id downgraded to copy-only
  6. Same-window editable Entry A -> Entry B  -> unchanged window_id target_key mismatch (copy-only)
  7. Real GTK4 read-only Gtk.TextView         -> non_editable, copy-only
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from qa.harness.isolated_env import IsolatedDesktopSession  # noqa: E402

PROBE_UUID = "inkwisp-focus-probe@inkwisp.app"
FOCUS_JS_SRC = (
    REPO_ROOT
    / "dock"
    / "gnome-extension"
    / "inkwisp-dock@inkwisp.app"
    / "focus.js"
)

PROBE_METADATA = {
    "uuid": PROBE_UUID,
    "name": "Inkwisp Focus Probe (Ephemeral QA)",
    "description": "Ephemeral private socket probe for isolated headless focus.js QA",
    "shell-version": ["48", "49", "50", "51"],
    "session-modes": ["user"],
    "version": 1,
}

# Ephemeral extension that only runs inside /tmp/inkwisp-qa-* headless GNOME Shell.
# Communicates strictly via a 0700 Unix socket inside private XDG_RUNTIME_DIR.
PROBE_EXTENSION_JS = r"""
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {
    captureFocusSnapshot,
    watchFocusChanges,
    verifyDeliveryTarget,
} from './focus.js';

export default class InkwispFocusProbeExtension extends Extension {
    enable() {
        this._events = [];
        this._unsub = watchFocusChanges(snap => {
            this._events.push(snap);
            if (this._events.length > 64)
                this._events.shift();
        });

        const runtimeDir = GLib.getenv('XDG_RUNTIME_DIR');
        this._sockPath = GLib.build_filenamev([runtimeDir, 'focus-probe.sock']);
        try {
            Gio.File.new_for_path(this._sockPath).delete(null);
        } catch {
            // ignore
        }

        this._service = new Gio.SocketService();
        const addr = Gio.UnixSocketAddress.new(this._sockPath);
        this._service.add_address(
            addr,
            Gio.SocketType.STREAM,
            Gio.SocketProtocol.DEFAULT,
            null
        );
        this._service.connect('incoming', (_svc, conn) => {
            this._handleConn(conn);
            return true;
        });
        this._service.start();
    }

    _handleConn(conn) {
        try {
            const dis = new Gio.DataInputStream({base_stream: conn.get_input_stream()});
            const [line] = dis.read_line_utf8(null);
            let req = {};
            if (line)
                req = JSON.parse(line);

            let reply;
            if (req.op === 'snapshot') {
                reply = {
                    ok: true,
                    snapshot: captureFocusSnapshot(),
                    event_count: this._events.length,
                };
            } else if (req.op === 'verify') {
                const live = captureFocusSnapshot();
                const decision = verifyDeliveryTarget(req.expected, live);
                reply = {ok: true, live, decision};
            } else {
                reply = {ok: false, error: 'unknown_op'};
            }

            const out = conn.get_output_stream();
            out.write_all(`${JSON.stringify(reply)}\n`, null);
            out.flush(null);
        } catch (e) {
            logError(e, 'inkwisp focus probe error');
        } finally {
            try {
                conn.close(null);
            } catch {
                // ignore
            }
        }
    }

    disable() {
        if (this._unsub) {
            this._unsub();
            this._unsub = null;
        }
        if (this._service) {
            this._service.stop();
            this._service.close();
            this._service = null;
        }
        if (this._sockPath) {
            try {
                Gio.File.new_for_path(this._sockPath).delete(null);
            } catch {
                // ignore
            }
            this._sockPath = null;
        }
    }
}
"""

SAME_WINDOW_APP_PY = r"""#!/usr/bin/env python3
import json
import os
import signal
import sys
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

STATE_FILE = Path(sys.argv[1])
MODE = sys.argv[2]  # "multi", "readonly_textview", "vte", or "ptyxis_gui_child"
APP_ID = sys.argv[3] if len(sys.argv) > 3 else "app.inkwisp.QaSameWindow"

class SameWinApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.win = None
        self.entry_a = None
        self.entry_b = None
        self.button = None
        self.ro_tv = None
        self.active_widget = "none"

    def _write_state(self):
        payload = {
            "pid": os.getpid(),
            "focused": bool(self.win and self.win.is_active()),
            "active_widget": self.active_widget,
        }
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(STATE_FILE)
        return False

    def do_activate(self):
        win = Gtk.ApplicationWindow(application=self, title="QA Same Window")
        win.set_default_size(500, 300)
        self.win = win
        win.connect("notify::is-active", lambda *_: self._write_state())

        if MODE == "multi":
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
            box.set_margin_top(20)
            box.set_margin_bottom(20)
            box.set_margin_start(20)
            box.set_margin_end(20)
            self.entry_a = Gtk.Entry()
            self.entry_b = Gtk.Entry()
            self.button = Gtk.Button(label="Non-editable Button")
            box.append(self.entry_a)
            box.append(self.entry_b)
            box.append(self.button)
            win.set_child(box)
            win.present()
            self.entry_a.grab_focus()
            self.active_widget = "entry_a"
        elif MODE == "vte":
            gi.require_version("Vte", "3.91")
            from gi.repository import Vte
            term = Vte.Terminal()
            win.set_child(term)
            win.present()
            term.grab_focus()
            self.active_widget = "vte_terminal"
        elif MODE == "ptyxis_gui_child":
            gi.require_version("Vte", "3.91")
            from gi.repository import Vte
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            box.set_margin_top(12)
            box.set_margin_bottom(12)
            box.set_margin_start(12)
            box.set_margin_end(12)
            term = Vte.Terminal()
            term.set_vexpand(True)
            child_entry = Gtk.Entry()
            child_entry.set_input_purpose(Gtk.InputPurpose.URL)
            child_entry.set_input_hints(Gtk.InputHints.SPELLCHECK)
            self.entry_b = child_entry
            box.append(term)
            box.append(child_entry)
            win.set_child(box)
            win.present()
            term.grab_focus()
            self.active_widget = "vte_terminal"
        else:
            tv = Gtk.TextView()
            tv.set_editable(False)
            tv.get_buffer().set_text("Read-only text view content")
            win.set_child(tv)
            self.ro_tv = tv
            win.present()
            tv.grab_focus()
            self.active_widget = "readonly_textview"

        self._write_state()

    def focus_entry_b(self):
        if self.entry_b is not None:
            self.entry_b.grab_focus()
            self.active_widget = "entry_b"
            self._write_state()
        return False

    def focus_button(self):
        if self.button is not None:
            self.button.grab_focus()
            self.active_widget = "button"
            self._write_state()
        return False

app = SameWinApp()
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, app.focus_entry_b)
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR2, app.focus_button)
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (app.quit(), False)[1])
sys.exit(app.run([]))
"""


def probe_call(sock_path: Path, payload: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(4.0)
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks = []
        while True:
            data = s.recv(4096)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
    return json.loads(b"".join(chunks).decode("utf-8").strip())


def wait_for_probe(sock_path: Path, timeout_s: float = 8.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if sock_path.exists():
            try:
                res = probe_call(sock_path, {"op": "snapshot"})
                if res.get("ok"):
                    return
            except Exception:
                pass
        time.sleep(0.1)
    raise RuntimeError(f"Focus probe socket never became ready: {sock_path}")


def wait_for_snapshot(sock_path: Path, predicate, desc: str, timeout_s: float = 6.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        res = probe_call(sock_path, {"op": "snapshot"})
        last = res.get("snapshot", {})
        if predicate(last):
            return last
        time.sleep(0.08)
    raise AssertionError(f"Timed out waiting for {desc}; last snapshot={json.dumps(last)}")


def run_suite() -> None:
    print("Running isolated headless GNOME Shell 51 live focus.js qualification...")
    with IsolatedDesktopSession(
        enable_gnome_shell=True,
        enable_pipewire=False,
        enable_atspi=False,
    ) as sess:
        # Install ephemeral probe extension inside private temp XDG_DATA_HOME
        ext_dir = sess.extensions_dir / PROBE_UUID
        ext_dir.mkdir(parents=True, exist_ok=True)
        (ext_dir / "metadata.json").write_text(
            json.dumps(PROBE_METADATA, indent=2), encoding="utf-8"
        )
        (ext_dir / "extension.js").write_text(PROBE_EXTENSION_JS, encoding="utf-8")
        shutil.copy2(FOCUS_JS_SRC, ext_dir / "focus.js")

        sess.start_gnome_shell(enabled_extensions=[PROBE_UUID])
        sock_path = sess.root / "run" / "focus-probe.sock"
        wait_for_probe(sock_path)

        # Verify toolkit-accessibility is indeed FALSE in this isolated session!
        a11y = sess.run_cmd(
            ["gsettings", "get", "org.gnome.desktop.interface", "toolkit-accessibility"]
        )
        assert a11y.stdout.strip() == "false", f"Expected toolkit-accessibility=false, got {a11y.stdout!r}"
        print("  INFO  Confirmed isolated GNOME Shell 51 running with toolkit-accessibility=false")

        # 1. Confirmed editable GTK4 TextView
        h_edit = sess.launch_dummy_target(mode="editable")
        try:
            snap_edit = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "app.inkwisp.QaEditable" and s.get("is_editable") is True,
                "editable Gtk.TextView confirmed",
            )
            assert snap_edit["window_id"] > 0
            assert snap_edit["editable_confidence"] == "confirmed", snap_edit
            assert snap_edit["is_terminal"] is False, snap_edit
            assert snap_edit["is_sensitive"] is False, snap_edit
            assert snap_edit["screen_locked"] is False, snap_edit
            assert snap_edit["paste_chord"] == "ctrl_v", snap_edit
            assert snap_edit["signal_source"] == "wayland_text_input", snap_edit
            assert snap_edit["target_key"], snap_edit

            ver_edit = probe_call(sock_path, {"op": "verify", "expected": snap_edit})["decision"]
            assert ver_edit == {
                "allowClipboard": True,
                "allowPaste": True,
                "pasteChord": "ctrl_v",
                "reason": None,
            }, ver_edit

            # 1b. Stability check: target_key must NOT drift while sitting idle in same editable field
            time.sleep(1.2)
            snap_edit_later = probe_call(sock_path, {"op": "snapshot"})["snapshot"]
            assert snap_edit_later["target_key"] == snap_edit["target_key"], (
                f"Spurious target_key drift while idle: {snap_edit['target_key']} -> {snap_edit_later['target_key']}"
            )
            ver_edit_later = probe_call(
                sock_path, {"op": "verify", "expected": snap_edit}
            )["decision"]
            assert ver_edit_later["allowPaste"] is True, ver_edit_later
            print(f"  PASS  [1] GTK4 editable Gtk.TextView -> confirmed ctrl_v & stable over 1.2s (target_key={snap_edit['target_key']})")

            # 1c. Overview open above editable window -> must NOT attribute focus to background window
            sess.run_cmd(
                [
                    "gdbus", "call", "--session",
                    "--dest", "org.gnome.Shell",
                    "--object-path", "/org/gnome/Shell",
                    "--method", "org.freedesktop.DBus.Properties.Set",
                    "org.gnome.Shell", "OverviewActive", "<true>",
                ],
                timeout_s=3.0,
            )
            snap_ov = wait_for_snapshot(
                sock_path,
                lambda s: s.get("window_id") == 0 and s.get("is_editable") is False,
                "Overview active blocks background editable attribution",
            )
            ver_ov = probe_call(sock_path, {"op": "verify", "expected": snap_edit})["decision"]
            assert ver_ov == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "no_focused_window",
            }, ver_ov
            sess.run_cmd(
                [
                    "gdbus", "call", "--session",
                    "--dest", "org.gnome.Shell",
                    "--object-path", "/org/gnome/Shell",
                    "--method", "org.freedesktop.DBus.Properties.Set",
                    "org.gnome.Shell", "OverviewActive", "<false>",
                ],
                timeout_s=3.0,
            )
            print("  PASS  [1b] GNOME Shell Overview open -> blocks background window paste (copy-only)")

            # 2. Non-editable GTK4 Label
            h_ro = sess.launch_dummy_target(mode="readonly")
            try:
                snap_ro = wait_for_snapshot(
                    sock_path,
                    lambda s: s.get("app_id") == "app.inkwisp.QaReadonly",
                    "readonly Gtk.Label focused",
                )
                time.sleep(0.15)
                snap_ro = probe_call(sock_path, {"op": "snapshot"})["snapshot"]
                assert snap_ro["window_id"] > 0
                assert snap_ro["is_editable"] is False, snap_ro
                assert snap_ro["editable_confidence"] == "non_editable", snap_ro
                assert snap_ro["paste_chord"] == "none", snap_ro
                assert snap_ro["is_sensitive"] is False, snap_ro

                ver_ro_same = probe_call(
                    sock_path, {"op": "verify", "expected": snap_ro["window_id"]}
                )["decision"]
                assert ver_ro_same == {
                    "allowClipboard": True,
                    "allowPaste": False,
                    "pasteChord": "none",
                    "reason": "not_editable",
                }, ver_ro_same

                ver_drift = probe_call(
                    sock_path, {"op": "verify", "expected": snap_edit}
                )["decision"]
                assert ver_drift == {
                    "allowClipboard": True,
                    "allowPaste": False,
                    "pasteChord": "none",
                    "reason": "focus_changed",
                }, ver_drift
                print("  PASS  [2] GTK4 non-editable Gtk.Label -> copy-only (not_editable) & drift rejected")
            finally:
                h_ro.close()
        finally:
            h_edit.close()

        # 3. Terminal (org.gnome.Ptyxis editable)
        h_term = sess.launch_dummy_target(mode="terminal")
        try:
            snap_term = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "org.gnome.Ptyxis" and s.get("is_editable") is True,
                "terminal org.gnome.Ptyxis confirmed",
            )
            assert snap_term["is_terminal"] is True, snap_term
            assert snap_term["paste_chord"] == "ctrl_shift_v", snap_term
            ver_term = probe_call(sock_path, {"op": "verify", "expected": snap_term})["decision"]
            assert ver_term == {
                "allowClipboard": True,
                "allowPaste": True,
                "pasteChord": "ctrl_shift_v",
                "reason": None,
            }, ver_term
            print("  PASS  [3] GTK4 terminal (org.gnome.Ptyxis) -> confirmed ctrl_shift_v")
        finally:
            h_term.close()

        # 4. Sensitive Gtk.PasswordEntry
        h_pw = sess.launch_dummy_target(mode="password")
        try:
            snap_pw = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "app.inkwisp.QaPassword" and s.get("is_sensitive") is True,
                "password Gtk.PasswordEntry detected as sensitive",
            )
            assert snap_pw["is_editable"] is False, snap_pw
            assert snap_pw["paste_chord"] == "none", snap_pw
            ver_pw = probe_call(sock_path, {"op": "verify", "expected": snap_pw})["decision"]
            assert ver_pw == {
                "allowClipboard": False,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "sensitive_focus",
            }, ver_pw
            print("  PASS  [4] GTK4 Gtk.PasswordEntry -> sensitive_focus hard-cancel (zero clipboard, zero paste)")
        finally:
            h_pw.close()

        # 5 & 6. Same-window multi-control test (Entry A -> Entry B -> non-editable Button)
        same_script = sess.root / "run" / "same_win_app.py"
        same_script.write_text(SAME_WINDOW_APP_PY, encoding="utf-8")
        same_state = sess.root / "run" / "same-win-multi.json"
        p_multi = sess._spawn(
            ["python3", str(same_script), str(same_state), "multi"],
            "same-win-multi.log",
        )
        try:
            snap_a = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "app.inkwisp.QaSameWindow" and s.get("is_editable") is True,
                "same-window Entry A focused",
            )
            time.sleep(0.12)
            snap_a = probe_call(sock_path, {"op": "snapshot"})["snapshot"]
            assert snap_a["is_editable"] is True and snap_a["paste_chord"] == "ctrl_v", snap_a

            # Switch to Entry B inside the EXACT SAME window
            p_multi.send_signal(signal.SIGUSR1)
            snap_b = wait_for_snapshot(
                sock_path,
                lambda s: (
                    s.get("window_id") == snap_a["window_id"]
                    and s.get("is_editable") is True
                    and s.get("target_key") != snap_a["target_key"]
                ),
                "same-window Entry A -> Entry B target_key change",
            )
            ver_ab = probe_call(sock_path, {"op": "verify", "expected": snap_a})["decision"]
            assert ver_ab == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "target_focus_changed",
            }, ver_ab
            print(
                f"  PASS  [5] Same-window Entry A -> Entry B -> target_focus_changed copy-only "
                f"({snap_a['target_key']} != {snap_b['target_key']})"
            )

            # Switch to non-editable Gtk.Button inside the EXACT SAME window
            p_multi.send_signal(signal.SIGUSR2)
            snap_btn = wait_for_snapshot(
                sock_path,
                lambda s: s.get("window_id") == snap_a["window_id"] and s.get("is_editable") is False,
                "same-window non-editable Button focused",
            )
            ver_btn_by_id = probe_call(
                sock_path, {"op": "verify", "expected": snap_a["window_id"]}
            )["decision"]
            assert ver_btn_by_id == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "not_editable",
            }, ver_btn_by_id
            ver_btn_by_snap = probe_call(
                sock_path, {"op": "verify", "expected": snap_a}
            )["decision"]
            assert ver_btn_by_snap == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "not_editable",
            }, ver_btn_by_snap
            print("  PASS  [6] Same-window editable -> non-editable Button -> copy-only (not_editable) even on same window_id")
        finally:
            p_multi.terminate()
            p_multi.wait(timeout=3)

        # 7. Real GTK4 read-only Gtk.TextView (set_editable(False))
        ro_tv_state = sess.root / "run" / "same-win-rotv.json"
        p_rotv = sess._spawn(
            ["python3", str(same_script), str(ro_tv_state), "readonly_textview"],
            "same-win-rotv.log",
        )
        try:
            wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "app.inkwisp.QaSameWindow",
                "read-only Gtk.TextView focused",
            )
            time.sleep(0.2)
            snap_rotv = probe_call(sock_path, {"op": "snapshot"})["snapshot"]
            assert snap_rotv["is_editable"] is False, snap_rotv
            assert snap_rotv["paste_chord"] == "none", snap_rotv
            ver_rotv = probe_call(
                sock_path, {"op": "verify", "expected": snap_rotv["window_id"]}
            )["decision"]
            assert ver_rotv == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "not_editable",
            }, ver_rotv
            print("  PASS  [7] GTK4 read-only Gtk.TextView (editable=False) -> copy-only (not_editable)")
        finally:
            p_rotv.terminate()
            p_rotv.wait(timeout=3)

        # 7b. Real GTK4 Vte.Terminal widget (exact Ptyxis widget, with neutral app_id!)
        vte_state = sess.root / "run" / "same-win-vte.json"
        p_vte = sess._spawn(
            ["python3", str(same_script), str(vte_state), "vte"],
            "same-win-vte.log",
        )
        try:
            snap_vte = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "app.inkwisp.QaSameWindow" and s.get("is_editable") is True,
                "real Vte.Terminal widget confirmed editable",
            )
            assert snap_vte["is_editable"] is True, snap_vte
            assert snap_vte["is_terminal"] is True, f"Expected Vte.Terminal to report TERMINAL purpose: {snap_vte}"
            assert snap_vte["paste_chord"] == "ctrl_shift_v", snap_vte
            print(f"  PASS  [7b] Real GTK4 Vte.Terminal (neutral app_id) -> confirmed terminal ctrl_shift_v (target_key={snap_vte['target_key']})")
        finally:
            p_vte.terminate()
            p_vte.wait(timeout=3)

        # 7c. Terminal app (org.gnome.Ptyxis) with Vte.Terminal pane -> GUI child Entry (URL + SPELLCHECK)
        ptyxis_child_state = sess.root / "run" / "same-win-ptyxis-child.json"
        p_ptyxis_child = sess._spawn(
            ["python3", str(same_script), str(ptyxis_child_state), "ptyxis_gui_child", "org.gnome.Ptyxis"],
            "same-win-ptyxis-child.log",
        )
        try:
            snap_term_pane = wait_for_snapshot(
                sock_path,
                lambda s: s.get("app_id") == "org.gnome.Ptyxis" and s.get("is_editable") is True and s.get("is_terminal") is True,
                "org.gnome.Ptyxis Vte.Terminal pane confirmed",
            )
            assert snap_term_pane["paste_chord"] == "ctrl_shift_v", snap_term_pane

            # Switch same-window focus from Vte.Terminal pane to GUI child Entry (purpose=URL, hints=SPELLCHECK)
            os.kill(p_ptyxis_child.pid, signal.SIGUSR1)
            snap_gui_child = wait_for_snapshot(
                sock_path,
                lambda s: s.get("window_id") == snap_term_pane["window_id"] and s.get("paste_chord") == "ctrl_v",
                "org.gnome.Ptyxis GUI child control -> ctrl_v",
            )
            assert snap_gui_child["is_editable"] is True, snap_gui_child
            assert snap_gui_child["is_terminal"] is False, snap_gui_child
            assert snap_gui_child["paste_chord"] == "ctrl_v", snap_gui_child
            ver_child_self = probe_call(
                sock_path, {"op": "verify", "expected": snap_gui_child}
            )["decision"]
            assert ver_child_self == {
                "allowClipboard": True,
                "allowPaste": True,
                "pasteChord": "ctrl_v",
                "reason": None,
            }, ver_child_self
            ver_pane_to_child = probe_call(
                sock_path, {"op": "verify", "expected": snap_term_pane}
            )["decision"]
            assert ver_pane_to_child == {
                "allowClipboard": True,
                "allowPaste": False,
                "pasteChord": "none",
                "reason": "target_focus_changed",
            }, ver_pane_to_child
            print(f"  PASS  [7c] org.gnome.Ptyxis Vte.Terminal (ctrl_shift_v) -> GUI child URL/SPELLCHECK Entry (ctrl_v) & same-window transition -> copy-only")
        finally:
            p_ptyxis_child.terminate()
            p_ptyxis_child.wait(timeout=3)

        sess.assert_host_dconf_untouched()
        print("  PASS  [8] Host dconf untouched (zero live desktop mutations)")

    print("\nAll headless GNOME Shell 51 live focus.js qualification checks PASSED.")


if __name__ == "__main__":
    run_suite()
