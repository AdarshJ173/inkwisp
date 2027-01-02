"""Drive only the isolated GNOME compositor, virtual mic and private settings.

Usage: python3 qa/test_desktop_window.py --shots target/desktop-qa
Requires the English TinyASR pack and a release build. The real desktop and its
dictation service are not used. Screenshots never contain live window contents.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
import dbus

from harness.isolated_env import IsolatedDesktopSession, find_public_speech_wav

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/inkwisp"
UUID = "inkwisp-dock@inkwisp.app"


class Window:
    """Narrow AT-SPI driver limited to one child PID on the test's private bus."""
    def __init__(self, env, proc):
        address = env.env["AT_SPI_BUS_ADDRESS"]
        assert str(env.root) in address and "inkwisp-qa-" in address
        self.bus = dbus.bus.BusConnection(address)
        dbus_service = self.bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus")
        self.name = next(name for name in self.bus.list_names()
                         if name.startswith(":") and dbus_service.GetConnectionUnixProcessID(name) == proc.pid)

    def walk(self, path="/org/a11y/atspi/accessible/root"):
        obj = self.bus.get_object(self.name, path, introspect=False)
        accessible = dbus.Interface(obj, "org.a11y.atspi.Accessible")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        name = str(props.Get("org.a11y.atspi.Accessible", "Name"))
        yield name, obj
        for owner, child in accessible.GetChildren():
            if owner == self.name:
                yield from self.walk(child)

    def wait_for(self, prefix, timeout=6):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                for name, obj in self.walk():
                    if name.startswith(prefix):
                        return obj
            except dbus.DBusException:
                pass  # A dialog or a previous page has just been destroyed.
            time.sleep(0.08)
        raise AssertionError(f"Control {prefix!r} not found: {[k for k, _ in self.walk() if k][:50]}")

    def press(self, prefix, expect=None):
        action = dbus.Interface(self.wait_for(prefix), "org.a11y.atspi.Action")
        assert action.DoAction(0), prefix
        if expect:
            self.wait_for(expect)
        time.sleep(0.5)  # let the Adwaita transition finish before capture

    def fill(self, prefix, text):
        # Adw.EntryRow and its child both expose EditableText. Target the
        # named row so the second input never overwrites the first.
        obj = self.wait_for(prefix)
        assert dbus.Interface(obj, "org.a11y.atspi.EditableText").SetTextContents(text)


def check_indicator(env, window, shots):
    env.assert_zero_hardware_audio_devices()
    schema = ["gsettings", "--schemadir", str(env.extensions_dir / UUID / "schemas"), "set",
              "org.gnome.shell.extensions.inkwisp-dock", "indicator-detail"]
    env.run_cmd([*schema, "always"], check=True)
    wav = find_public_speech_wav()
    assert wav, "Run python3 bench/prepare_corpus.py for the public speech fixture"
    env.inject_super_alt_v()
    window.wait_for("Finish to transcribe")
    player = env.feed_wav_async(wav)
    time.sleep(1.1)
    env.capture_isolated_screenshot(shots / "indicator.png")
    window.press("Cancel")
    player.wait(timeout=6)
    window.wait_for("Ready to dictate")
    env.run_cmd([*schema, "hover"], check=True)
    assert not any(env.active_mic_streams().values())


def check_compare(env, window, shots, dual):
    wav = find_public_speech_wav()
    assert wav, "Run python3 bench/prepare_corpus.py for the public speech fixture"
    env.assert_zero_hardware_audio_devices()
    env.set_clipboard("before-voice-check")
    window.fill("Words you plan to say", "Concord returned to its place amidst the tents.")
    window.press("Record 10 seconds")
    assert any(env.active_mic_streams().values()), "No virtual capture"
    env.feed_wav(wav)
    window.press("Finish")
    window.wait_for("Median of three warm", timeout=20)
    time.sleep(0.4)
    names = [k for k, _ in window.walk() if k]
    count = sum("concord returned" in s.lower() for s in names)
    assert count >= (3 if dual else 2), names  # read-only reference plus actual outputs
    assert any(s.startswith("0 edits") for s in names), names
    assert not any(env.active_mic_streams().values())
    assert env.read_clipboard() == "before-voice-check"
    env.capture_isolated_screenshot(shots / "compared.png")
    window.press("Clear")
    print("PASS: public speech compared on virtual mic, clipboard untouched")


def check_switches(env, installed):
    def apply(model, device, ok=True):
        patch = {"model": model, "language": "en", "device": device}
        result = subprocess.run([str(installed), "settings", "--apply"], input=json.dumps(patch),
                                env=env.env, capture_output=True, text=True, timeout=35)
        assert (result.returncode == 0) == ok, result.stderr
        status = json.loads(env.run_cmd([str(installed), "status", "--json"], check=True).stdout)
        assert status["engine_ready"] and status["state"] == "idle"
        return status["device"]

    assert apply("tinyasr-en-ru-uk", "cpu") == "cpu"
    cfg = env.root / "config/inkwisp/config.toml"
    before = cfg.read_bytes()
    worker = env.root / "data/inkwisp/bin/inkwisp-native-engine"
    assert worker.resolve().is_relative_to(env.root) and not worker.is_symlink()
    backup = worker.rename(worker.with_suffix(".saved"))
    try:
        worker.symlink_to("/usr/bin/false")  # simulate a broken private test worker
        assert apply("native-q4_k_m", "cuda", ok=False) == "cpu"
        assert cfg.read_bytes() == before
    finally:
        backup.replace(worker)
    assert apply("native-q4_k_m", "cuda") == "cuda"
    print("PASS: CUDA to TinyASR, failed worker rollback, then CUDA without a restart")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--shots", type=Path, default=ROOT / "target/desktop-qa")
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--cuda", type=Path, help="Optional dual native worker to test the CUDA profile")
    parser.add_argument("--interact", action="store_true")
    args = parser.parse_args()
    models = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "inkwisp/models"
    native = args.cuda or Path.home() / ".local/share/inkwisp/bin/inkwisp-native-engine"
    with IsolatedDesktopSession(monitor_spec="700x690" if args.compact else "1200x860") as env:
        env.assert_zero_hardware_audio_devices()
        env.env.update(INKWISP_MODELS_DIR=str(models), XDG_SESSION_TYPE="wayland")
        target = env.root / "data/inkwisp"
        env.env.update(INKWISP_BINARY=str(BIN))
        flags = ["--backend", "tinyasr"]
        if args.cuda:
            flags = ["--backend", "native", "--device", "cuda", "--variant", "q4_k_m"]
            env.env.update(INKWISP_NATIVE_BINARY=str(native.resolve()))
        env.run_cmd([str(ROOT / "install.sh"), *flags, "--skip-model-download", "--skip-systemd",
                     "--no-enable"], check=True, timeout_s=30)
        if native.is_file() and not args.cuda:
            (target / "bin").mkdir(exist_ok=True)
            (target / "bin" / "inkwisp-native-engine").symlink_to(native)
        if args.dark:
            env.run_cmd(["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "prefer-dark"], check=True)
        installed = env.root / "home/.local/bin/inkwisp"
        env.start_gnome_shell([UUID, env.install_qa_screenshot_helper()])
        env._spawn([str(installed), "daemon"], "daemon.log")
        for _ in range(80):
            reply = env.run_cmd([str(BIN), "status", "--json"])
            if reply.returncode == 0:
                status = json.loads(reply.stdout)
                if status["engine_ready"] and status["dock_connected"]:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError((env.root / "logs/daemon.log").read_text()[-1400:])
        proc = env._spawn([str(installed), "window"], "window.log")
        log = env.root / "logs/window.log"
        time.sleep(1.3)
        assert proc.poll() is None, log.read_text()
        # A second activation must raise this window, not another daemon.
        env.run_cmd(["gtk-launch", "app.inkwisp.Inkwisp"], timeout_s=5, check=True)
        window = Window(env, proc) if args.interact else None
        for i, title in enumerate(["dictation", "models", "voice-check", "dictionary", "preferences"][:args.pages]):
            if i:
                env.inject_key_chord((29, 2 + i))  # Ctrl + 1..5
                time.sleep(0.45)
            env.capture_isolated_screenshot(args.shots / f"{title}.png")
            if window and title == "dictation":
                check_indicator(env, window, args.shots)
            if window and title == "models":
                window.press("Benchmark details", "Speed on this computer")
                env.capture_isolated_screenshot(args.shots / "details.png")
                env.inject_escape()
                time.sleep(0.45)
                window.press("Configure", "Processor")
                env.capture_isolated_screenshot(args.shots / "configure.png")
                env.inject_escape()
                time.sleep(0.45)
            if window and title == "voice-check":
                check_compare(env, window, args.shots, bool(args.cuda))
            if window and title == "dictionary":
                window.fill("When the model writes", "ink wisp")
                window.fill("Replace it with", "Inkwisp")
                window.press("Add spelling", "ink wisp")
                saved = json.loads(env.run_cmd([str(installed), "settings"], check=True).stdout)
                assert saved["words"] == [{"spoken": "ink wisp", "written": "Inkwisp"}]
                env.capture_isolated_screenshot(args.shots / "spelling.png")
            if window and title == "preferences":
                window.press("Change", "Press a new shortcut")
                env.capture_isolated_screenshot(args.shots / "shortcut.png")
                env.inject_escape()
                time.sleep(0.45)
        env.inject_key_chord((29, 17))  # Ctrl + W
        proc.wait(timeout=5)
        print(log.read_text()[-1800:])
        assert all(term not in log.read_text() for term in ["JS ERROR", "CRITICAL", "Gtk-WARNING"])
        assert json.loads(env.run_cmd([str(BIN), "status", "--json"], check=True).stdout)["state"] == "idle"
        assert not any(env.active_mic_streams().values())
        print("PASS: window opens, second activation reuses it, close leaves daemon idle and mic off")
        if args.interact and args.cuda:
            check_switches(env, installed)


if __name__ == "__main__":
    main()
