"""Drive only the isolated GNOME compositor, virtual mic and private settings.

Usage: python3 qa/test_desktop_window.py --shots target/desktop-qa
Requires the English TinyASR pack and a release build. The real desktop and its
dictation service are not used. Screenshots never contain live window contents.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import time

from harness.isolated_env import IsolatedDesktopSession

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/inkwisp"
UUID = "inkwisp-dock@inkwisp.app"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--shots", type=Path, default=ROOT / "target/desktop-qa")
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--pages", type=int, default=5)
    args = parser.parse_args()
    models = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "inkwisp/models"
    native = Path.home() / ".local/share/inkwisp/bin/inkwisp-native-engine"
    with IsolatedDesktopSession(monitor_spec="700x690" if args.compact else "1200x860") as env:
        env.assert_zero_hardware_audio_devices()
        env.env.update(INKWISP_MODELS_DIR=str(models), XDG_SESSION_TYPE="wayland")
        target = env.root / "data/inkwisp"
        shutil.copytree(ROOT / "desktop", target / "desktop")
        shutil.copytree(ROOT / "assets/icons", env.root / "data/icons")
        if native.is_file():
            (target / "bin").mkdir()
            (target / "bin" / native.name).symlink_to(native)
        cfg = env.root / "config/inkwisp/config.toml"
        cfg.parent.mkdir()
        cfg.write_text('[engine]\nbackend="tinyasr"\nquantization="int4"\ndevice="cpu"\n')
        if args.dark:
            env.run_cmd(["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "prefer-dark"], check=True)
        env.install_extension_from_dir(ROOT / "dock/gnome-extension" / UUID, UUID)
        env.start_gnome_shell([UUID, env.install_qa_screenshot_helper()])
        env._spawn([str(BIN), "daemon"], "daemon.log")
        for _ in range(80):
            reply = env.run_cmd([str(BIN), "status", "--json"])
            if reply.returncode == 0:
                status = json.loads(reply.stdout)
                if status["engine_ready"] and status["dock_connected"]:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError((env.root / "logs/daemon.log").read_text()[-1400:])
        proc = env._spawn([str(BIN), "window"], "window.log")
        log = env.root / "logs/window.log"
        time.sleep(1.3)
        assert proc.poll() is None, log.read_text()
        # A second activation must raise this window, not another daemon.
        env.run_cmd([str(BIN), "window"], timeout_s=5, check=True)
        for i, title in enumerate(["dictation", "models", "voice-check", "dictionary", "preferences"][:args.pages]):
            if i:
                env.inject_key_chord((29, 2 + i))  # Ctrl + 1..5
                time.sleep(0.45)
            env.capture_isolated_screenshot(args.shots / f"{title}.png")
        env.inject_key_chord((29, 17))  # Ctrl + W
        proc.wait(timeout=5)
        print(log.read_text()[-1800:])
        assert "JS ERROR" not in log.read_text() and "CRITICAL" not in log.read_text()
        assert json.loads(env.run_cmd([str(BIN), "status", "--json"], check=True).stdout)["state"] == "idle"
        assert not any(env.active_mic_streams().values())
        print("PASS: window opens, second activation reuses it, close leaves daemon idle and mic off")


if __name__ == "__main__":
    main()
