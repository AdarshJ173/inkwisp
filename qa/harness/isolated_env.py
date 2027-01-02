"""Isolated headless GNOME Shell 51 + no-hardware PipeWire QA environment.

Guarantees:
- Never touches the live desktop session (no WAYLAND_DISPLAY / DISPLAY / host D-Bus).
- Never uses /dev/uinput, dotool, ydotool, or physical microphone devices.
- Uses private /tmp XDG_* directories and private dconf (verifies host dconf untouched).
- Starts private PipeWire + no-hardware WirePlumber + PipeWire-Pulse with a virtual
  loopback source (`inkwisp_fake_mic`) fed from `inkwisp_mic_feeder`.
- Starts private headless GNOME Shell 51 (`--headless --virtual-monitor 1280x720 --no-x11`)
  and private AT-SPI bus/registryd for editable/sensitive widget inspection.
- Injects synthetic keyboard sequences strictly inside the headless compositor via
  `org.gnome.Mutter.RemoteDesktop`, including the verified ASUS Copilot evdev order
  (125=KEY_LEFTMETA, 42=KEY_LEFTSHIFT, 193=KEY_F23).
"""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import dbus

# Exact kernel evdev scan order verified on ASUS hardware:
# 125 = KEY_LEFTMETA, 42 = KEY_LEFTSHIFT, 193 = KEY_F23
ASUS_COPILOT_EVDEV: tuple[int, int, int] = (125, 42, 193)
EVDEV_KEY_ESC = 1
EVDEV_KEY_LEFTCTRL = 29
EVDEV_KEY_LEFTSHIFT = 42
EVDEV_KEY_V = 47
EVDEV_KEY_LEFTALT = 56
EVDEV_KEY_LEFTMETA = 125
EVDEV_KEY_F23 = 193


def find_public_speech_wav() -> Optional[Path]:
    """Locate the publicly licensed LibriSpeech short WAV from bench cache if present."""
    candidates = []
    env_dir = os.environ.get("INKWISP_BENCH_CORPUS_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / "wav" / "ls_clean_00.wav")
    candidates.append(
        Path.home() / ".cache" / "inkwisp-bench" / "corpus" / "wav" / "ls_clean_00.wav"
    )
    for path in candidates:
        if path.is_file() and path.stat().st_size > 44:
            return path
    return None


def find_public_silence_wav() -> Optional[Path]:
    candidates = []
    env_dir = os.environ.get("INKWISP_BENCH_CORPUS_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / "wav" / "edge_silence_1p5s.wav")
    candidates.append(
        Path.home()
        / ".cache"
        / "inkwisp-bench"
        / "corpus"
        / "wav"
        / "edge_silence_1p5s.wav"
    )
    for path in candidates:
        if path.is_file() and path.stat().st_size > 44:
            return path
    return None


def generate_tone_wav(
    out_path: Path, duration_s: float = 1.0, freq_hz: float = 440.0, rate: int = 16000
) -> Path:
    n = int(rate * duration_s)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(14000 * math.sin(2.0 * math.pi * freq_hz * i / rate)))
            for i in range(n)
        )
        w.writeframes(frames)
    return out_path


def generate_silence_wav(
    out_path: Path, duration_s: float = 1.5, rate: int = 16000
) -> Path:
    n = int(rate * duration_s)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * n)
    return out_path


def _stat_file(path: Path) -> Optional[tuple[int, int]]:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except FileNotFoundError:
        return None


@dataclass
class DummyWindowHandle:
    mode: str
    proc: subprocess.Popen
    state_file: Path
    log_file: Path

    def read_state(self) -> dict:
        if not self.state_file.is_file():
            return {}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def wait_for_text(self, expected_substring: str, timeout_s: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout_s
        last = {}
        while time.monotonic() < deadline:
            last = self.read_state()
            if expected_substring in last.get("text", ""):
                return last
            time.sleep(0.08)
        return last

    def wait_for_focus(self, timeout_s: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout_s
        last = {}
        while time.monotonic() < deadline:
            last = self.read_state()
            if last.get("focused"):
                return last
            time.sleep(0.08)
        return last

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)


@dataclass
class IsolatedDesktopSession:
    """Context manager running an isolated headless GNOME 51 + PipeWire QA sandbox."""

    enable_gnome_shell: bool = True
    enable_pipewire: bool = True
    enable_atspi: bool = True
    monitor_spec: str = "1280x720"
    keep_tmp_on_failure: bool = False

    root: Path = field(init=False)
    env: dict[str, str] = field(init=False)
    wayland_display: Optional[str] = field(default=None, init=False)
    _procs: list[subprocess.Popen] = field(default_factory=list, init=False)
    _windows: list[DummyWindowHandle] = field(default_factory=list, init=False)
    _host_dconf_path: Path = field(init=False)
    _host_dconf_before: Optional[tuple[int, int]] = field(default=None, init=False)
    _rd_session_path: Optional[str] = field(default=None, init=False)
    _bus: Optional[dbus.bus.BusConnection] = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._host_dconf_path = Path.home() / ".config" / "dconf" / "user"
        self._host_dconf_before = _stat_file(self._host_dconf_path)
        self.root = Path(tempfile.mkdtemp(prefix="inkwisp-qa-"))
        for sub in (
            "run/pulse",
            "run/inkwisp",
            "home",
            "config/pipewire/pipewire.conf.d",
            "config/wireplumber/wireplumber.conf.d",
            "data/gnome-shell/extensions",
            "state",
            "cache",
            "logs",
        ):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(self.root / "run", 0o700)
        os.chmod(self.root / "run" / "inkwisp", 0o700)

        self.env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.root / "home"),
            "USER": os.environ.get("USER", "qa"),
            "LANG": "C.UTF-8",
            "GVFS_DISABLE_FUSE": "1",
            "XDG_RUNTIME_DIR": str(self.root / "run"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "PIPEWIRE_RUNTIME_DIR": str(self.root / "run"),
            "PULSE_RUNTIME_PATH": str(self.root / "run" / "pulse"),
            "PULSE_SERVER": f"unix:{self.root / 'run' / 'pulse' / 'native'}",
            "INKWISP_SOCKET": str(self.root / "run" / "inkwisp" / "control.sock"),
            "INKWISP_CONTROL_SOCK": str(self.root / "run" / "inkwisp" / "control.sock"),
            "HF_HUB_OFFLINE": "1",
        }

    @property
    def control_socket(self) -> Path:
        return Path(self.env["INKWISP_SOCKET"])

    @property
    def extensions_dir(self) -> Path:
        return self.root / "data" / "gnome-shell" / "extensions"

    def _spawn(
        self,
        cmd: list[str],
        log_name: str,
        extra_env: Optional[dict[str, str]] = None,
    ) -> subprocess.Popen:
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        log_path = self.root / "logs" / log_name
        lf = open(log_path, "wb")
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        lf.close()
        self._procs.append(proc)
        return proc

    def run_cmd(
        self,
        cmd: list[str],
        timeout_s: float = 10.0,
        extra_env: Optional[dict[str, str]] = None,
        check: bool = False,
    ) -> subprocess.CompletedProcess:
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=check,
        )

    def _start_dbus(self) -> None:
        bus_sock = self.root / "run" / "dbus-session.sock"
        addr = f"unix:path={bus_sock}"
        self._spawn(
            ["dbus-daemon", "--session", f"--address={addr}", "--nofork"],
            "dbus-session.log",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if bus_sock.exists():
                self.env["DBUS_SESSION_BUS_ADDRESS"] = addr
                return
            time.sleep(0.05)
        raise RuntimeError("Isolated session dbus-daemon failed to start")

    def _start_atspi(self) -> None:
        a11y_sock = self.root / "run" / "at-spi-bus.sock"
        addr = f"unix:path={a11y_sock}"
        self._spawn(
            ["dbus-daemon", "--session", f"--address={addr}", "--nofork"],
            "atspi-dbus.log",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if a11y_sock.exists():
                break
            time.sleep(0.05)
        self.env["AT_SPI_BUS_ADDRESS"] = addr
        self.env["GTK_A11Y"] = "atspi"
        reg_bin = Path("/usr/lib/at-spi2-registryd")
        if reg_bin.is_file():
            self._spawn(
                [str(reg_bin), "--dbus-name=org.a11y.atspi.Registry"],
                "atspi-registryd.log",
            )
            time.sleep(0.15)

    def _start_pipewire(self) -> None:
        pw_conf = (
            self.root
            / "config"
            / "pipewire"
            / "pipewire.conf.d"
            / "99-inkwisp-fake-mic.conf"
        )
        pw_conf.write_text(
            """context.modules = [
    { name = libpipewire-module-loopback
      args = {
          node.description = "Inkwisp Fake Microphone Loopback"
          capture.props = {
              node.name        = "inkwisp_mic_feeder"
              node.description = "Inkwisp Fake Mic Feeder Sink"
              media.class      = "Audio/Sink"
              audio.rate       = 16000
              audio.channels   = 1
              audio.position   = [ MONO ]
          }
          playback.props = {
              node.name        = "inkwisp_fake_mic"
              node.description = "Inkwisp Fake Microphone"
              media.class      = "Audio/Source"
              audio.rate       = 16000
              audio.channels   = 1
              audio.position   = [ MONO ]
          }
      }
    }
]
""",
            encoding="utf-8",
        )

        wp_conf = (
            self.root
            / "config"
            / "wireplumber"
            / "wireplumber.conf.d"
            / "99-no-hw.conf"
        )
        wp_conf.write_text(
            """wireplumber.profiles = {
  main = {
    monitor.alsa = disabled
    monitor.alsa-midi = disabled
    monitor.bluez = disabled
    monitor.bluez-midi = disabled
    monitor.v4l2 = disabled
    monitor.libcamera = disabled
    hardware.audio = disabled
    hardware.bluetooth = disabled
    hardware.video-capture = disabled
  }
}
""",
            encoding="utf-8",
        )

        self._spawn(["pipewire"], "pipewire.log")
        self._spawn(["wireplumber"], "wireplumber.log")
        self._spawn(["pipewire-pulse"], "pipewire-pulse.log")

        pw_sock = self.root / "run" / "pipewire-0"
        pa_sock = self.root / "run" / "pulse" / "native"
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if pw_sock.exists() and pa_sock.exists():
                res = self.run_cmd(["pactl", "info"], timeout_s=2.0)
                if res.returncode == 0 and "inkwisp_fake_mic" in res.stdout:
                    return
            time.sleep(0.15)
        raise RuntimeError(
            "Isolated PipeWire fake microphone did not become default source in time"
        )

    def install_extension_from_dir(self, src_dir: Path, uuid: str) -> Path:
        dest = self.extensions_dir / uuid
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(src_dir, dest)
        schemas = dest / "schemas"
        if schemas.is_dir():
            self.run_cmd(["glib-compile-schemas", str(schemas)], check=True)
        return dest

    def pre_enable_extensions(self, uuids: Iterable[str]) -> None:
        uuid_list = list(uuids)
        self.run_cmd(
            ["gsettings", "set", "org.gnome.shell", "disable-user-extensions", "false"],
            check=True,
        )
        gvariant = "[" + ", ".join(f"'{u}'" for u in uuid_list) + "]"
        self.run_cmd(
            ["gsettings", "set", "org.gnome.shell", "enabled-extensions", gvariant],
            check=True,
        )
        if self.enable_atspi:
            self.run_cmd(
                [
                    "gsettings",
                    "set",
                    "org.gnome.desktop.interface",
                    "toolkit-accessibility",
                    "true",
                ],
                check=False,
            )

    def start_gnome_shell(self, enabled_extensions: Optional[list[str]] = None) -> None:
        if enabled_extensions:
            self.pre_enable_extensions(enabled_extensions)
        self._spawn(
            [
                "gnome-shell",
                "--headless",
                "--virtual-monitor",
                self.monitor_spec,
                "--no-x11",
            ],
            "gnome-shell.log",
        )
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            res = self.run_cmd(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.Shell",
                    "--object-path",
                    "/org/gnome/Shell",
                    "--method",
                    "org.freedesktop.DBus.Peer.Ping",
                ],
                timeout_s=2.0,
            )
            if res.returncode == 0:
                break
            time.sleep(0.2)
        else:
            log = (self.root / "logs" / "gnome-shell.log").read_text(
                encoding="utf-8", errors="replace"
            )
            raise RuntimeError(f"Headless GNOME Shell failed to start:\n{log[-1500:]}")

        # Discover private Wayland display socket (wait briefly in case D-Bus came up first)
        socks: list[str] = []
        sock_deadline = time.monotonic() + 5.0
        while time.monotonic() < sock_deadline:
            socks = sorted(
                p.name
                for p in (self.root / "run").iterdir()
                if p.name.startswith("wayland-") and not p.name.endswith(".lock")
            )
            if socks:
                break
            time.sleep(0.1)
        if not socks:
            raise RuntimeError("No Wayland display socket created by headless GNOME Shell")
        self.wayland_display = socks[0]
        self.env["WAYLAND_DISPLAY"] = self.wayland_display
        self.env["GDK_BACKEND"] = "wayland"

        # Wait briefly for GNOME Shell startup animation, then dismiss Overview cleanly
        time.sleep(0.6)
        for _ in range(10):
            self.run_cmd(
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
            chk = self.run_cmd(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.Shell",
                    "--object-path",
                    "/org/gnome/Shell",
                    "--method",
                    "org.freedesktop.DBus.Properties.Get",
                    "org.gnome.Shell",
                    "OverviewActive",
                ],
                timeout_s=2.0,
            )
            if "false" in chk.stdout.lower():
                break
            time.sleep(0.2)
        time.sleep(0.25)

    def _session_bus(self) -> dbus.bus.BusConnection:
        if self._bus is None:
            self._bus = dbus.bus.BusConnection(self.env["DBUS_SESSION_BUS_ADDRESS"])
        return self._bus

    def _ensure_remote_desktop_session(self) -> dbus.Interface:
        bus = self._session_bus()
        if self._rd_session_path is None:
            rd = bus.get_object(
                "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop"
            )
            rd_iface = dbus.Interface(rd, "org.gnome.Mutter.RemoteDesktop")
            self._rd_session_path = str(rd_iface.CreateSession())
            sess = bus.get_object(
                "org.gnome.Mutter.RemoteDesktop", self._rd_session_path
            )
            iface = dbus.Interface(sess, "org.gnome.Mutter.RemoteDesktop.Session")
            iface.Start()
            # Give Mutter a moment and materialize the virtual keyboard on the seat
            # (Mutter attaches the seat keyboard lazily on the first key event, which
            # is required for Wayland wl-copy/wl-paste inside headless sessions).
            time.sleep(0.3)
            iface.NotifyKeyboardKeycode(dbus.UInt32(EVDEV_KEY_LEFTSHIFT), True)
            time.sleep(0.01)
            iface.NotifyKeyboardKeycode(dbus.UInt32(EVDEV_KEY_LEFTSHIFT), False)
            time.sleep(0.2)
        sess = bus.get_object("org.gnome.Mutter.RemoteDesktop", self._rd_session_path)
        return dbus.Interface(sess, "org.gnome.Mutter.RemoteDesktop.Session")

    def inject_key_chord(
        self,
        keycodes: tuple[int, ...],
        hold_s: float = 0.08,
        repeat_count: int = 0,
        repeat_interval_s: float = 0.05,
        step_delay_s: float = 0.01,
    ) -> None:
        """Inject raw Linux evdev keycodes strictly inside the headless GNOME Shell."""
        sess = self._ensure_remote_desktop_session()
        for code in keycodes:
            sess.NotifyKeyboardKeycode(dbus.UInt32(code), True)
            time.sleep(step_delay_s)

        if repeat_count > 0:
            last_code = keycodes[-1]
            for _ in range(repeat_count):
                time.sleep(repeat_interval_s)
                sess.NotifyKeyboardKeycode(dbus.UInt32(last_code), True)
        if hold_s > 0:
            time.sleep(hold_s)

        for code in reversed(keycodes):
            sess.NotifyKeyboardKeycode(dbus.UInt32(code), False)
            time.sleep(step_delay_s)

    def inject_asus_copilot_press(self, step_delay_s: float = 0.008) -> None:
        """Press ASUS Copilot key sequence (125,42,193) and keep held."""
        sess = self._ensure_remote_desktop_session()
        for code in ASUS_COPILOT_EVDEV:
            sess.NotifyKeyboardKeycode(dbus.UInt32(code), True)
            time.sleep(step_delay_s)

    def inject_asus_copilot_repeat(self, count: int = 2, interval_s: float = 0.05) -> None:
        """Inject key-repeat events on KEY_F23 (193) while ASUS Copilot is held."""
        sess = self._ensure_remote_desktop_session()
        for _ in range(count):
            time.sleep(interval_s)
            sess.NotifyKeyboardKeycode(dbus.UInt32(EVDEV_KEY_F23), True)

    def inject_asus_copilot_release(self, step_delay_s: float = 0.008) -> float:
        """Time from dispatch of the first release, not after the three sleeps.

        The shortcut can trigger on F23 up. Including modifier release and
        compositor IPC makes this an upper bound on the whole release path.
        """
        sess = self._ensure_remote_desktop_session()
        release = time.perf_counter()
        for code in reversed(ASUS_COPILOT_EVDEV):
            sess.NotifyKeyboardKeycode(dbus.UInt32(code), False)
            time.sleep(step_delay_s)
        return release

    def inject_asus_copilot_hold(
        self, hold_s: float = 0.6, repeat_count: int = 3
    ) -> None:
        """Simulate ASUS Copilot press-and-hold (125,42,193) with key repeats and release."""
        self.inject_key_chord(
            ASUS_COPILOT_EVDEV,
            hold_s=hold_s,
            repeat_count=repeat_count,
            repeat_interval_s=0.06,
        )

    def inject_asus_copilot_tap(self, hold_s: float = 0.04) -> None:
        """Simulate a single short ASUS Copilot key tap (125,42,193)."""
        self.inject_key_chord(ASUS_COPILOT_EVDEV, hold_s=hold_s, repeat_count=0)

    def inject_asus_copilot_double_tap(self, gap_s: float = 0.12) -> None:
        """Simulate ASUS Copilot double-tap (125,42,193 twice)."""
        self.inject_asus_copilot_tap()
        time.sleep(gap_s)
        self.inject_asus_copilot_tap()

    def inject_super_alt_v(self) -> None:
        """Simulate fallback <Super><Alt>v chord inside headless GNOME Shell."""
        self.inject_key_chord(
            (EVDEV_KEY_LEFTMETA, EVDEV_KEY_LEFTALT, EVDEV_KEY_V), hold_s=0.05
        )

    def inject_escape(self) -> None:
        self.inject_key_chord((EVDEV_KEY_ESC,), hold_s=0.03)

    def list_audio_sources(self) -> list[str]:
        res = self.run_cmd(["pactl", "list", "sources", "short"], timeout_s=4.0)
        if res.returncode != 0:
            raise RuntimeError(f"pactl list sources failed: {res.stderr}")
        return [
            line.split("\t")[1]
            for line in res.stdout.splitlines()
            if "\t" in line
        ]

    def assert_zero_hardware_audio_devices(self) -> list[str]:
        sources = self.list_audio_sources()
        for src in sources:
            if not src.startswith("inkwisp_"):
                raise AssertionError(
                    f"Unexpected non-virtual audio source in isolated PipeWire: {src}"
                )
        return sources

    def active_mic_streams(self) -> dict[str, list[str]]:
        pa = self.run_cmd(["pactl", "list", "source-outputs", "short"], timeout_s=4.0)
        pa_lines = [ln for ln in pa.stdout.splitlines() if ln.strip()]
        pw = self.run_cmd(["pw-dump"], timeout_s=4.0)
        pw_streams: list[str] = []
        if pw.returncode == 0 and pw.stdout.strip():
            for obj in json.loads(pw.stdout):
                props = obj.get("info", {}).get("props", {})
                if props.get("media.class") == "Stream/Input/Audio":
                    pw_streams.append(str(props.get("node.name", obj.get("id"))))
        return {"pulse_source_outputs": pa_lines, "pipewire_input_streams": pw_streams}

    def feed_wav_async(self, wav_path: Path) -> subprocess.Popen:
        return self._spawn(
            ["pw-play", "--target=inkwisp_mic_feeder", str(wav_path)],
            f"pw-play-{int(time.time()*1000)}.log",
        )

    def feed_wav(self, wav_path: Path, timeout_s: float = 20.0) -> None:
        res = self.run_cmd(
            ["pw-play", "--target=inkwisp_mic_feeder", str(wav_path)],
            timeout_s=timeout_s,
        )
        if res.returncode != 0:
            raise RuntimeError(f"pw-play into fake mic failed: {res.stderr}")

    def set_clipboard(self, text: str, timeout_s: float = 3.0) -> None:
        """Set isolated Wayland clipboard via wl-copy without leaking parent pipes."""
        proc = subprocess.Popen(
            ["wl-copy", "--type", "text/plain;charset=utf-8"],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdin is not None
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()
        proc.wait(timeout=timeout_s)
        if proc.returncode != 0:
            raise RuntimeError(f"wl-copy exited with {proc.returncode}")

    def read_clipboard(self, timeout_s: float = 3.0) -> str:
        res = self.run_cmd(["wl-paste", "--no-newline"], timeout_s=timeout_s)
        if res.returncode != 0:
            return ""
        return res.stdout

    def clear_clipboard(self) -> None:
        self.run_cmd(["wl-copy", "--clear"], timeout_s=2.0)

    def install_qa_screenshot_helper(self) -> str:
        """Install a tiny QA-only screenshot extension strictly inside the isolated temp root.

        GNOME Shell 51 restricts external callers of `org.gnome.Shell.Screenshot`.
        This helper runs exclusively inside the ephemeral headless session's
        `XDG_DATA_HOME` and invokes `Shell.Screenshot` on the virtual monitor.
        """
        uuid = "inkwisp-qa-shot@inkwisp.app"
        dest = self.extensions_dir / uuid
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "metadata.json").write_text(
            json.dumps(
                {
                    "uuid": uuid,
                    "name": "Inkwisp QA Isolated Screenshot Helper",
                    "description": "QA-only isolated headless GNOME Shell screenshot helper",
                    "shell-version": ["51"],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (dest / "extension.js").write_text(
            """import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE_XML = `
<node>
  <interface name="app.inkwisp.QaShot">
    <method name="Capture">
      <arg type="s" direction="in" name="path"/>
      <arg type="b" direction="in" name="includeCursor"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
  </interface>
</node>`;

export default class QaShotExtension extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
        this._dbus.export(Gio.DBus.session, '/app/inkwisp/QaShot');
    }

    disable() {
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
    }

    CaptureAsync(params, invocation) {
        const [outPath, includeCursor] = params;
        const file = Gio.File.new_for_path(outPath);
        const stream = file.replace(
            null,
            false,
            Gio.FileCreateFlags.REPLACE_DESTINATION,
            null
        );
        const shot = new Shell.Screenshot();
        shot.screenshot(Boolean(includeCursor), stream, (obj, res) => {
            try {
                obj.screenshot_finish(res);
                stream.close(null);
                invocation.return_value(new GLib.Variant('(b)', [true]));
            } catch (e) {
                try {
                    stream.close(null);
                } catch (_err) {
                    // ignore
                }
                invocation.return_error_literal(
                    Gio.IOErrorEnum,
                    Gio.IOErrorEnum.FAILED,
                    String(e)
                );
            }
        });
    }
}
""",
            encoding="utf-8",
        )
        return uuid

    def capture_isolated_screenshot(self, out_path: Path, include_cursor: bool = False) -> Path:
        """Capture PNG of ONLY the isolated headless GNOME Shell framebuffer.

        Refuses to run unless the isolated headless GNOME Shell and its private
        temp D-Bus session are active.
        """
        bus_addr = self.env.get("DBUS_SESSION_BUS_ADDRESS", "")
        if not self.wayland_display or str(self.root) not in bus_addr:
            raise RuntimeError("Isolated headless GNOME Shell is not running")
        out_path = Path(out_path).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        res = self.run_cmd(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell",
                "--object-path",
                "/app/inkwisp/QaShot",
                "--method",
                "app.inkwisp.QaShot.Capture",
                str(out_path),
                "true" if include_cursor else "false",
            ],
            timeout_s=8.0,
        )
        if res.returncode != 0 or not out_path.is_file():
            raise RuntimeError(
                f"Isolated screenshot failed (rc={res.returncode}): {res.stdout} {res.stderr}"
            )
        return out_path

    def set_monitor_scale(self, scale: float, layout_mode: int = 1) -> dict:
        """Apply monitor scale strictly on the isolated headless GNOME Shell session."""
        bus_addr = self.env.get("DBUS_SESSION_BUS_ADDRESS", "")
        if not self.wayland_display or str(self.root) not in bus_addr:
            raise RuntimeError("Isolated headless GNOME Shell is not running")
        bus = self._session_bus()
        obj = bus.get_object(
            "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig"
        )
        iface = dbus.Interface(obj, "org.gnome.Mutter.DisplayConfig")
        serial, monitors, _logical, _props = iface.GetCurrentState()
        conn = monitors[0][0][0]
        cur_modes = [md for md in monitors[0][1] if md[6].get("is-current")]
        mode_id = cur_modes[0][0]
        phys_w, phys_h = int(cur_modes[0][1]), int(cur_modes[0][2])
        iface.ApplyMonitorsConfig(
            dbus.UInt32(serial),
            dbus.UInt32(1),
            [
                (
                    dbus.Int32(0),
                    dbus.Int32(0),
                    dbus.Double(float(scale)),
                    dbus.UInt32(0),
                    dbus.Boolean(True),
                    [
                        (
                            dbus.String(conn),
                            dbus.String(mode_id),
                            dbus.Dictionary({}, signature="sv"),
                        )
                    ],
                )
            ],
            dbus.Dictionary({"layout-mode": dbus.UInt32(layout_mode)}, signature="sv"),
        )
        time.sleep(0.5)
        _s2, _m2, logical2, props2 = iface.GetCurrentState()
        applied = [
            {
                "x": int(lm[0]),
                "y": int(lm[1]),
                "scale": float(lm[2]),
                "primary": bool(lm[4]),
            }
            for lm in logical2
        ]
        return {
            "physical_width": phys_w,
            "physical_height": phys_h,
            "layout_mode": int(props2.get("layout-mode", layout_mode)),
            "logical_monitors": applied,
        }

    def launch_dummy_target(
        self,
        mode: str = "editable",
        app_id: Optional[str] = None,
        title: Optional[str] = None,
        maximize: bool = False,
        dark: bool = False,
        bg_hex: Optional[str] = None,
    ) -> DummyWindowHandle:
        script = Path(__file__).resolve().parent / "dummy_target.py"
        idx = len(self._windows)
        state_file = self.root / "run" / f"target-{idx}-{mode}.json"
        log_name = f"target-{idx}-{mode}.log"
        cmd = ["python3", str(script), "--mode", mode, "--state-file", str(state_file)]
        if app_id:
            cmd += ["--app-id", app_id]
        if title:
            cmd += ["--title", title]
        if maximize:
            cmd.append("--maximize")
        if dark:
            cmd.append("--dark")
        if bg_hex:
            cmd += ["--bg-hex", bg_hex]
        proc = self._spawn(cmd, log_name)
        handle = DummyWindowHandle(
            mode=mode,
            proc=proc,
            state_file=state_file,
            log_file=self.root / "logs" / log_name,
        )
        self._windows.append(handle)
        handle.wait_for_focus(timeout_s=5.0)
        return handle

    def assert_host_dconf_untouched(self) -> None:
        after = _stat_file(self._host_dconf_path)
        if after != self._host_dconf_before:
            raise AssertionError(
                f"Host dconf changed! before={self._host_dconf_before} after={after}"
            )

    def __enter__(self) -> "IsolatedDesktopSession":
        self._start_dbus()
        if self.enable_atspi:
            self._start_atspi()
        if self.enable_pipewire:
            self._start_pipewire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._rd_session_path and self._bus is not None:
            try:
                sess = self._bus.get_object(
                    "org.gnome.Mutter.RemoteDesktop", self._rd_session_path
                )
                dbus.Interface(sess, "org.gnome.Mutter.RemoteDesktop.Session").Stop()
            except Exception:
                pass
            self._rd_session_path = None
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:
                pass
            self._bus = None

        for win in reversed(self._windows):
            win.close()
        self._windows.clear()

        for proc in reversed(self._procs):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        deadline = time.monotonic() + 2.5
        for proc in reversed(self._procs):
            rem = max(0.1, deadline - time.monotonic())
            if proc.poll() is None:
                try:
                    proc.wait(timeout=rem)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        self._procs.clear()

        # Unmount any portal/gvfs FUSE mounts before removing temp root
        for mount_name in ("gvfs", "doc"):
            mp = self.root / "run" / mount_name
            if mp.exists():
                subprocess.run(
                    ["fusermount3", "-u", str(mp)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

        if exc_type is None or not self.keep_tmp_on_failure:
            shutil.rmtree(self.root, ignore_errors=True)
