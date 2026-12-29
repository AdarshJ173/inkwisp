#!/usr/bin/env python3
"""Real GNOME Shell 51 headless integration test for `inkwisp-dock@inkwisp.app`.

Tests the actual committed extension (`dock/gnome-extension/inkwisp-dock@inkwisp.app/`)
inside a strictly isolated headless GNOME Shell 51.2 session with a private 0600
NDJSON Unix domain socket server and real GTK4 target windows:
- First-install + schema compile + enable -> ACTIVE, zero Shell JS exceptions
- Private socket handshake (`subscribe` with `role: "dock"`, `protocol_version: 1`)
- Real `<Super><Alt>v` shortcut -> `op: "toggle"` with focus snapshot
- Real `Escape` cancel while `listening` -> `op: "cancel"`
- Real `req_focus` + `req_deliver` across:
  1. Editable GTK4 `Gtk.TextView` -> `pasted` (`Ctrl+V`) + clipboard match
  2. Terminal `org.gnome.Ptyxis` -> `pasted` (`Ctrl+Shift+V`, no plain `Ctrl+V`)
  3. Non-editable `Gtk.Label` -> safety gate forces `copied_only`, 0 key events
  4. Focus drift (`expected_window_id` mismatch) -> `copied_focus_changed`, 0 key events
  5. Sensitive `Gtk.PasswordEntry` -> `cancelled_sensitive`, clipboard untouched, 0 key events
- Extension `disable` unbinds shortcut cleanly; `enable` reconnects
- Privacy: zero delivered transcript strings in `gnome-shell.log`, host `dconf` untouched
"""

from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from qa.harness.isolated_env import IsolatedDesktopSession  # noqa: E402

EXTENSION_UUID = "inkwisp-dock@inkwisp.app"
EXTENSION_SRC = REPO_ROOT / "dock" / "gnome-extension" / EXTENSION_UUID


class MockControlServer:
    """Private 0600 NDJSON Unix socket server speaking the frozen Inkwisp dock protocol."""

    def __init__(self, sock_path: Path):
        self.sock_path = sock_path
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.sock_path.parent, 0o700)
        if self.sock_path.exists():
            self.sock_path.unlink()
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.sock_path))
        os.chmod(self.sock_path, 0o600)
        self._srv.listen(4)
        self._srv.settimeout(0.2)

        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._conn: Optional[socket.socket] = None
        self._connected_count = 0
        self._rx_queue: "queue.Queue[dict]" = queue.Queue()
        self._all_msgs: list[dict] = []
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
                if self._conn is not None:
                    try:
                        self._conn.close()
                    except OSError:
                        pass
                self._conn = conn
                self._connected_count += 1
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
                    self._all_msgs.append(msg)
                self._rx_queue.put(msg)

    def send(self, obj: dict) -> None:
        data = (json.dumps(obj) + "\n").encode("utf-8")
        with self._lock:
            if self._conn is None:
                raise RuntimeError("No connected dock client")
            self._conn.sendall(data)

    def drain(self) -> None:
        while True:
            try:
                self._rx_queue.get_nowait()
            except queue.Empty:
                return

    def wait_for_op(
        self, op: str, timeout_s: float = 8.0, req_id: Optional[str] = None
    ) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            try:
                msg = self._rx_queue.get(timeout=min(0.25, rem))
            except queue.Empty:
                continue
            if msg.get("op") != op:
                continue
            if req_id is not None and msg.get("req_id") != req_id:
                continue
            return msg
        raise TimeoutError(
            f"Timed out waiting for op={op!r} req_id={req_id!r}; received ops={[m.get('op') for m in self._all_msgs[-15:]]}"
        )

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except OSError:
                    pass
                self._conn = None
        try:
            self._srv.close()
        except OSError:
            pass
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass


def run_extension_integration() -> dict:
    if not (EXTENSION_SRC / "extension.js").is_file():
        raise FileNotFoundError(f"Real extension not found at {EXTENSION_SRC}")

    report: dict = {
        "suite": "real_gnome_extension_headless_integration",
        "extension_uuid": EXTENSION_UUID,
        "input_kind": "simulated_evdev_remote_desktop",
        "physical_hardware_verified": False,
        "checks": {},
        "passed": False,
    }
    secret_sentinels: list[str] = []

    with IsolatedDesktopSession(enable_pipewire=False, enable_atspi=False) as session:
        srv = MockControlServer(session.control_socket)
        try:
            # 1. Install real extension, compile schema, boot headless GNOME Shell 51
            session.install_extension_from_dir(EXTENSION_SRC, EXTENSION_UUID)
            session.start_gnome_shell(enabled_extensions=[EXTENSION_UUID])

            ext_info = session.run_cmd(["gnome-extensions", "info", EXTENSION_UUID])
            active = ext_info.returncode == 0 and (
                "ACTIVE" in ext_info.stdout or "ENABLED" in ext_info.stdout
            )
            report["checks"]["extension_install_and_active"] = {
                "pass": active,
                "state_line": next(
                    (ln.strip() for ln in ext_info.stdout.splitlines() if "State:" in ln),
                    "",
                ),
            }
            if not active:
                gs_log = (session.root / "logs" / "gnome-shell.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                raise AssertionError(
                    f"Extension failed to activate:\n{ext_info.stdout}\n{ext_info.stderr}\n"
                    f"--- gnome-shell.log ---\n{gs_log[-2500:]}"
                )

            # 2. Verify real extension subscribes over INKWISP_SOCKET
            sub = srv.wait_for_op("subscribe", timeout_s=10.0)
            sub_ok = sub.get("role") == "dock" and sub.get("protocol_version") == 1
            report["checks"]["socket_subscribe_handshake"] = {
                "pass": sub_ok,
                "role": sub.get("role"),
                "protocol_version": sub.get("protocol_version"),
                "spectrum_bins": sub.get("spectrum_bins"),
            }
            assert sub_ok, f"Unexpected subscribe payload: {sub}"
            srv.send({"event": "health", "ok": True, "state": "idle"})
            srv.send({"event": "state", "state": "idle"})

            # Ensure RemoteDesktop virtual keyboard is attached before tests
            session._ensure_remote_desktop_session()

            # 3. Editable GTK4 target: focus classification + Super+Alt+V + Escape cancel + paste!
            editable = session.launch_dummy_target(mode="editable")
            editable.wait_for_focus(timeout_s=5.0)
            time.sleep(0.35)

            srv.drain()
            srv.send({"event": "req_focus", "req_id": "f-editable"})
            f_ed = srv.wait_for_op("focus_reply", req_id="f-editable", timeout_s=5.0)
            ed_focus_ok = (
                int(f_ed.get("window_id", 0)) > 0
                and f_ed.get("is_editable") is True
                and f_ed.get("is_sensitive") is False
                and f_ed.get("is_terminal") is False
                and f_ed.get("paste_chord") == "ctrl_v"
            )
            report["checks"]["focus_editable_classification"] = {
                "pass": ed_focus_ok,
                "window_id": f_ed.get("window_id"),
                "is_editable": f_ed.get("is_editable"),
                "editable_confidence": f_ed.get("editable_confidence"),
                "paste_chord": f_ed.get("paste_chord"),
            }
            assert ed_focus_ok, f"Editable focus classification failed: {f_ed}"

            # Fire <Super><Alt>v -> expect op: "toggle"
            srv.drain()
            session.inject_super_alt_v()
            tog = srv.wait_for_op("toggle", timeout_s=5.0)
            report["checks"]["shortcut_super_alt_v_toggle"] = {
                "pass": tog.get("op") == "toggle",
                "has_focus_snapshot": isinstance(tog.get("focus"), dict),
            }

            # Move dock to listening + send audio bins -> press Escape -> expect op: "cancel"
            srv.send({"event": "state", "state": "listening", "session_id": 1})
            srv.send(
                {
                    "event": "audio",
                    "session_id": 1,
                    "rms": 0.18,
                    "energy": 0.35,
                    "bins": [0.2] * 24,
                }
            )
            time.sleep(0.25)
            srv.drain()
            session.inject_escape()
            canc = srv.wait_for_op("cancel", timeout_s=5.0)
            report["checks"]["escape_cancels_listening"] = {
                "pass": canc.get("op") == "cancel",
                "reason": canc.get("reason"),
            }
            srv.send({"event": "state", "state": "idle"})
            time.sleep(0.15)

            # Real req_deliver -> paste into GTK4 editable target + clipboard match
            ed_text = "Concord returned to its place amidst the tents."
            secret_sentinels.append(ed_text)
            srv.drain()
            srv.send(
                {
                    "event": "req_deliver",
                    "req_id": "d-editable",
                    "session_id": 2,
                    "text": ed_text,
                    "action": "paste",
                    "expected_window_id": f_ed["window_id"],
                    "paste_chord": "ctrl_v",
                }
            )
            d_ed = srv.wait_for_op("deliver_reply", req_id="d-editable", timeout_s=5.0)
            ed_after = editable.wait_for_text(ed_text, timeout_s=4.0)
            ed_clip = session.read_clipboard()
            ed_deliver_ok = (
                d_ed.get("outcome") == "pasted"
                and ed_after.get("text") == ed_text
                and ed_clip == ed_text
            )
            report["checks"]["deliver_editable_paste_and_clipboard"] = {
                "pass": ed_deliver_ok,
                "outcome": d_ed.get("outcome"),
                "pasted_matches": ed_after.get("text") == ed_text,
                "clipboard_matches": ed_clip == ed_text,
            }
            assert ed_deliver_ok, f"Editable delivery failed: reply={d_ed} state={ed_after} clip={ed_clip!r}"

            # 4. Terminal target (`org.gnome.Ptyxis`) -> Ctrl+Shift+V (no plain Ctrl+V)
            term = session.launch_dummy_target(mode="terminal")
            term.wait_for_focus(timeout_s=5.0)
            time.sleep(0.35)
            srv.drain()
            srv.send({"event": "req_focus", "req_id": "f-term"})
            f_term = srv.wait_for_op("focus_reply", req_id="f-term", timeout_s=5.0)
            term_focus_ok = (
                f_term.get("is_terminal") is True
                and f_term.get("paste_chord") == "ctrl_shift_v"
            )
            report["checks"]["focus_terminal_classification"] = {
                "pass": term_focus_ok,
                "app_id": f_term.get("app_id"),
                "wm_class": f_term.get("wm_class"),
                "is_terminal": f_term.get("is_terminal"),
                "paste_chord": f_term.get("paste_chord"),
            }
            assert term_focus_ok, f"Terminal focus classification failed: {f_term}"

            term_text = "git status --short"
            secret_sentinels.append(term_text)
            srv.drain()
            srv.send(
                {
                    "event": "req_deliver",
                    "req_id": "d-term",
                    "session_id": 3,
                    "text": term_text,
                    "action": "paste",
                    "expected_window_id": f_term["window_id"],
                    "paste_chord": "ctrl_shift_v",
                }
            )
            d_term = srv.wait_for_op("deliver_reply", req_id="d-term", timeout_s=5.0)
            term_after = term.wait_for_text(term_text, timeout_s=4.0)
            term_clip = session.read_clipboard()
            term_deliver_ok = (
                d_term.get("outcome") == "pasted"
                and term_after.get("text") == term_text
                and term_after.get("terminal_pasted_via_ctrl_shift_v") is True
                and term_after.get("terminal_received_plain_ctrl_v") is False
                and term_clip == term_text
            )
            report["checks"]["deliver_terminal_ctrl_shift_v"] = {
                "pass": term_deliver_ok,
                "outcome": d_term.get("outcome"),
                "pasted_via_ctrl_shift_v": term_after.get("terminal_pasted_via_ctrl_shift_v"),
                "received_plain_ctrl_v": term_after.get("terminal_received_plain_ctrl_v"),
            }
            assert term_deliver_ok, f"Terminal delivery failed: reply={d_term} state={term_after}"
            term.close()

            # 5. Read-only non-editable target -> safety gate forces copy_only, 0 keystrokes!
            ro = session.launch_dummy_target(mode="readonly")
            ro.wait_for_focus(timeout_s=5.0)
            time.sleep(0.35)
            srv.drain()
            srv.send({"event": "req_focus", "req_id": "f-ro"})
            f_ro = srv.wait_for_op("focus_reply", req_id="f-ro", timeout_s=5.0)
            ro_text = "copied safely without blind paste"
            secret_sentinels.append(ro_text)
            srv.drain()
            srv.send(
                {
                    "event": "req_deliver",
                    "req_id": "d-ro",
                    "session_id": 4,
                    "text": ro_text,
                    "action": "paste",  # deliberately request paste to test extension safety gate!
                    "expected_window_id": f_ro["window_id"],
                    "paste_chord": "ctrl_v",
                }
            )
            d_ro = srv.wait_for_op("deliver_reply", req_id="d-ro", timeout_s=5.0)
            time.sleep(0.35)
            ro_state = ro.read_state()
            ro_clip = session.read_clipboard()
            ro_ok = (
                f_ro.get("is_editable") is False
                and d_ro.get("outcome") in ("copied_only", "copied")
                and ro_clip == ro_text
                and len(ro_state.get("key_events", [])) == 0
            )
            report["checks"]["readonly_forces_copy_only_zero_keys"] = {
                "pass": ro_ok,
                "is_editable": f_ro.get("is_editable"),
                "editable_confidence": f_ro.get("editable_confidence"),
                "outcome": d_ro.get("outcome"),
                "detail": d_ro.get("detail"),
                "clipboard_matches": ro_clip == ro_text,
                "unexpected_key_events": len(ro_state.get("key_events", [])),
            }
            assert ro_ok, f"Readonly safety gate failed: focus={f_ro} reply={d_ro} state={ro_state}"

            # 6. Focus-changed safety: pass old editable window_id while readonly window is focused!
            drift_text = "focus drift copy only check"
            secret_sentinels.append(drift_text)
            srv.drain()
            srv.send(
                {
                    "event": "req_deliver",
                    "req_id": "d-drift",
                    "session_id": 5,
                    "text": drift_text,
                    "action": "paste",
                    "expected_window_id": f_ed["window_id"],  # stale window ID!
                    "paste_chord": "ctrl_v",
                }
            )
            d_drift = srv.wait_for_op("deliver_reply", req_id="d-drift", timeout_s=5.0)
            time.sleep(0.3)
            ro_state2 = ro.read_state()
            drift_clip = session.read_clipboard()
            drift_ok = (
                d_drift.get("outcome") == "copied_focus_changed"
                and drift_clip == drift_text
                and len(ro_state2.get("key_events", [])) == 0
            )
            report["checks"]["focus_changed_forces_copy_only"] = {
                "pass": drift_ok,
                "outcome": d_drift.get("outcome"),
                "clipboard_matches": drift_clip == drift_text,
                "unexpected_key_events": len(ro_state2.get("key_events", [])),
            }
            assert drift_ok, f"Focus drift safety failed: reply={d_drift} state={ro_state2}"
            ro.close()
            editable.close()

            # 7. Sensitive PasswordEntry -> hard cancel (NO clipboard overwrite, NO paste!)
            clip_before_pw = session.read_clipboard()
            pw_win = session.launch_dummy_target(mode="password")
            pw_win.wait_for_focus(timeout_s=5.0)
            time.sleep(0.45)
            srv.drain()
            srv.send({"event": "req_focus", "req_id": "f-pw"})
            f_pw = srv.wait_for_op("focus_reply", req_id="f-pw", timeout_s=5.0)
            pw_secret = "DO_NOT_COPY_OR_PASTE_INTO_PASSWORD"
            secret_sentinels.append(pw_secret)
            srv.drain()
            srv.send(
                {
                    "event": "req_deliver",
                    "req_id": "d-pw",
                    "session_id": 6,
                    "text": pw_secret,
                    "action": "paste",
                    "expected_window_id": f_pw["window_id"],
                    "paste_chord": "ctrl_v",
                }
            )
            d_pw = srv.wait_for_op("deliver_reply", req_id="d-pw", timeout_s=5.0)
            time.sleep(0.3)
            pw_state = pw_win.read_state()
            clip_after_pw = session.read_clipboard()
            pw_ok = (
                f_pw.get("is_sensitive") is True
                and d_pw.get("outcome") == "cancelled_sensitive"
                and clip_after_pw == clip_before_pw
                and pw_secret not in clip_after_pw
                and pw_state.get("text", "") == ""
                and len(pw_state.get("key_events", [])) == 0
            )
            report["checks"]["sensitive_password_hard_cancel"] = {
                "pass": pw_ok,
                "is_sensitive": f_pw.get("is_sensitive"),
                "outcome": d_pw.get("outcome"),
                "clipboard_unchanged": clip_after_pw == clip_before_pw,
                "password_field_empty": pw_state.get("text", "") == "",
                "unexpected_key_events": len(pw_state.get("key_events", [])),
            }
            assert pw_ok, f"Sensitive password hard cancel failed: focus={f_pw} reply={d_pw} state={pw_state}"
            pw_win.close()

            # 8. Extension disable -> unbinds shortcut cleanly; re-enable -> reconnects!
            dis = session.run_cmd(["gnome-extensions", "disable", EXTENSION_UUID])
            time.sleep(0.4)
            srv.drain()
            session.inject_super_alt_v()
            time.sleep(0.35)
            got_toggle_while_disabled = False
            try:
                srv.wait_for_op("toggle", timeout_s=0.4)
                got_toggle_while_disabled = True
            except TimeoutError:
                pass

            en = session.run_cmd(["gnome-extensions", "enable", EXTENSION_UUID])
            resub = srv.wait_for_op("subscribe", timeout_s=8.0)
            srv.drain()
            session.inject_super_alt_v()
            retog = srv.wait_for_op("toggle", timeout_s=5.0)
            lifecycle_ok = (
                dis.returncode == 0
                and not got_toggle_while_disabled
                and en.returncode == 0
                and resub.get("op") == "subscribe"
                and retog.get("op") == "toggle"
            )
            report["checks"]["extension_disable_unbind_reenable"] = {
                "pass": lifecycle_ok,
                "toggle_suppressed_when_disabled": not got_toggle_while_disabled,
                "reconnected_on_reenable": resub.get("op") == "subscribe",
                "shortcut_works_after_reenable": retog.get("op") == "toggle",
            }
            assert lifecycle_ok, f"Extension lifecycle failed: {report['checks']['extension_disable_unbind_reenable']}"

            # 9. Privacy & clean logs: zero delivered text in gnome-shell.log, zero extension errors
            gs_log = (session.root / "logs" / "gnome-shell.log").read_text(
                encoding="utf-8", errors="replace"
            )
            leaked = [s for s in secret_sentinels if s in gs_log]
            ext_errors = [
                ln
                for ln in gs_log.splitlines()
                if "inkwisp" in ln.lower()
                and any(tok in ln.lower() for tok in ("error", "exception", "critical", "typeerror"))
            ]
            privacy_ok = len(leaked) == 0 and len(ext_errors) == 0
            report["checks"]["zero_transcript_leak_and_clean_shell_log"] = {
                "pass": privacy_ok,
                "leaked_count": len(leaked),
                "extension_error_lines": ext_errors[:5],
            }
            assert privacy_ok, f"Log/privacy failure: leaked={len(leaked)} errors={ext_errors[:5]}"

            session.assert_host_dconf_untouched()
            report["checks"]["host_dconf_untouched"] = {"pass": True}
        finally:
            srv.close()

    report["passed"] = all(c["pass"] for c in report["checks"].values())
    return report


def main() -> int:
    report = run_extension_integration()
    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
