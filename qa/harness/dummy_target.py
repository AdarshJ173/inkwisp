#!/usr/bin/env python3
"""Isolated GTK4 dummy target windows for Inkwisp E2E desktop QA.

Supported target modes:
- editable:  Gtk.TextView (accepts standard Ctrl+V paste)
- readonly:  Non-editable Gtk.Label (records any accidental keystrokes/chords)
- terminal:  Terminal-class window (accepts Ctrl+Shift+V paste; flags plain Ctrl+V)
- password:  Gtk.PasswordEntry (sensitive input; expects hard cancel / zero paste)

State is written atomically as JSON to --state-file so the QA harness can assert
focused status, text content, clipboard reception, and exact key chords received.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402


DEFAULT_APP_IDS = {
    "editable": "app.inkwisp.QaEditable",
    "readonly": "app.inkwisp.QaReadonly",
    "terminal": "org.gnome.Ptyxis",
    "password": "app.inkwisp.QaPassword",
}


class DummyTargetApp(Gtk.Application):
    def __init__(
        self,
        mode: str,
        state_file: Path,
        app_id: str,
        title: str,
        maximize: bool = False,
        dark: bool = False,
        bg_hex: str | None = None,
    ):
        super().__init__(application_id=app_id)
        self.mode = mode
        self.state_file = state_file
        self.window_title = title
        self.maximize = maximize
        self.dark = dark
        self.bg_hex = bg_hex
        self.key_events: list[dict] = []
        self.text_value = ""
        self.focused = False
        self.widget = None
        self.win = None
        self.terminal_pasted_via_ctrl_shift_v = False
        self.terminal_received_plain_ctrl_v = False

    def _write_state(self) -> bool:
        if self.mode == "editable" and self.widget is not None:
            buf = self.widget.get_buffer()
            self.text_value = buf.get_text(
                buf.get_start_iter(), buf.get_end_iter(), True
            )
        elif self.mode == "password" and self.widget is not None:
            self.text_value = self.widget.get_text()
        elif self.mode == "terminal" and self.widget is not None:
            buf = self.widget.get_buffer()
            self.text_value = buf.get_text(
                buf.get_start_iter(), buf.get_end_iter(), True
            )

        payload = {
            "mode": self.mode,
            "app_id": self.get_application_id(),
            "title": self.window_title,
            "pid": os.getpid(),
            "focused": self.focused,
            "text": self.text_value,
            "key_events": self.key_events[-64:],
            "terminal_pasted_via_ctrl_shift_v": self.terminal_pasted_via_ctrl_shift_v,
            "terminal_received_plain_ctrl_v": self.terminal_received_plain_ctrl_v,
        }
        tmp_path = self.state_file.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(self.state_file)
        return True

    def _on_key_pressed(self, _controller, keyval, keycode, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        super_mod = bool(state & Gdk.ModifierType.SUPER_MASK)
        name = Gdk.keyval_name(keyval) or hex(keyval)
        evt = {
            "type": "press",
            "keyval": int(keyval),
            "keycode": int(keycode),
            "name": name,
            "ctrl": ctrl,
            "shift": shift,
            "alt": alt,
            "super": super_mod,
        }
        self.key_events.append(evt)

        if self.mode == "terminal" and ctrl and name.lower() == "v":
            if shift:
                self.terminal_pasted_via_ctrl_shift_v = True
                clipboard = self.win.get_clipboard()
                clipboard.read_text_async(None, self._on_terminal_clipboard_read)
                self._write_state()
                return True
            else:
                self.terminal_received_plain_ctrl_v = True
                self._write_state()
                return True

        self._write_state()
        return False

    def _on_key_released(self, _controller, keyval, keycode, state):
        name = Gdk.keyval_name(keyval) or hex(keyval)
        self.key_events.append(
            {
                "type": "release",
                "keyval": int(keyval),
                "keycode": int(keycode),
                "name": name,
                "ctrl": bool(state & Gdk.ModifierType.CONTROL_MASK),
                "shift": bool(state & Gdk.ModifierType.SHIFT_MASK),
                "alt": bool(state & Gdk.ModifierType.ALT_MASK),
                "super": bool(state & Gdk.ModifierType.SUPER_MASK),
            }
        )
        self._write_state()

    def _on_terminal_clipboard_read(self, clipboard, result):
        try:
            text = clipboard.read_text_finish(result)
            if text and self.widget is not None:
                buf = self.widget.get_buffer()
                buf.insert_at_cursor(text)
        except Exception:
            pass
        self._write_state()

    def do_activate(self):
        if self.dark:
            settings = Gtk.Settings.get_default()
            if settings is not None:
                settings.set_property("gtk-application-prefer-dark-theme", True)
            bg = self.bg_hex or "#121216"
            css = Gtk.CssProvider()
            css.load_from_string(
                f"window, textview, textview text {{ background-color: {bg}; color: #e8e8ee; border: none; box-shadow: none; outline: none; }}"
            )
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                css,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

        win = Gtk.ApplicationWindow(application=self, title=self.window_title)
        win.set_default_size(560, 240)
        if self.maximize:
            win.maximize()
        self.win = win

        def on_active_changed(_w, _pspec):
            self.focused = bool(win.is_active())
            self._write_state()

        win.connect("notify::is-active", on_active_changed)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        key_ctrl.connect("key-released", self._on_key_released)
        win.add_controller(key_ctrl)

        if self.mode == "editable":
            tv = Gtk.TextView()
            tv.set_editable(True)
            tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            tv.get_buffer().connect("changed", lambda _b: self._write_state())
            win.set_child(tv)
            self.widget = tv
        elif self.mode == "terminal":
            tv = Gtk.TextView()
            tv.set_editable(True)
            tv.set_monospace(True)
            tv.get_buffer().connect("changed", lambda _b: self._write_state())
            win.set_child(tv)
            self.widget = tv
        elif self.mode == "password":
            pe = Gtk.PasswordEntry()
            pe.connect("changed", lambda _e: self._write_state())
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            box.append(Gtk.Label(label="QA Sensitive Password Prompt"))
            box.append(pe)
            win.set_child(box)
            self.widget = pe
        elif self.mode == "readonly":
            lbl = Gtk.Label(label="QA Read-Only Non-Editable Window (No Paste Target)")
            lbl.set_selectable(False)
            lbl.set_can_focus(False)
            win.set_child(lbl)
            self.widget = lbl
        else:
            raise ValueError(f"Unsupported mode: {self.mode}")

        win.present()
        if self.widget is not None and self.mode in ("editable", "terminal", "password"):
            self.widget.grab_focus()
        self.focused = bool(win.is_active())
        self._write_state()
        GLib.timeout_add(120, self._write_state)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inkwisp QA GTK4 dummy target")
    parser.add_argument(
        "--mode",
        choices=("editable", "readonly", "terminal", "password"),
        required=True,
    )
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--app-id", default=None)
    parser.add_argument("--title", default=None)
    parser.add_argument("--maximize", action="store_true")
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--bg-hex", default=None)
    args = parser.parse_args()

    app_id = args.app_id or DEFAULT_APP_IDS[args.mode]
    title = args.title or f"Inkwisp QA {args.mode.capitalize()} Target"
    state_file = Path(args.state_file)
    state_file.parent.mkdir(parents=True, exist_ok=True)

    app = DummyTargetApp(
        args.mode,
        state_file,
        app_id,
        title,
        maximize=args.maximize,
        dark=args.dark,
        bg_hex=args.bg_hex,
    )

    def _handle_sig(_signum, _frame):
        app.quit()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    return app.run([])


if __name__ == "__main__":
    sys.exit(main())
