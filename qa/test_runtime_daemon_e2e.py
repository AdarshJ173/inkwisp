#!/usr/bin/env python3
"""Real end-to-end isolated integration tests for `target/release/inkwisp` + `inkwisp-engine`.

Runs the actual compiled Rust release binary (`target/release/inkwisp`) and actual
Python ONNX ASR engine (`inkwisp-engine`) inside a strictly isolated environment:
- Private D-Bus + headless GNOME Shell 51 Wayland display (isolated clipboard)
- Private no-hardware PipeWire 1.6 virtual loopback mic (`inkwisp_fake_mic`)
- CC BY 4.0 LibriSpeech `ls_clean_00.wav` and `edge_silence_1p5s.wav`

Covers:
1. Socket security (`0700`/`0600`), `status --json`, `doctor --json`, `reload`
2. Offline `transcribe-file --json` (zero mic, zero clipboard)
3. Full speech capture (`start` -> fake mic WAV -> `stop`) -> dock-absent `wl-copy` fallback
4. Cancel (`start` -> speech -> `cancel`) -> zero clipboard overwrite, zero mic leak
5. Silence/no-speech (`edge_silence_1p5s.wav`) -> clean no-op, zero clipboard overwrite
6. Privacy: mic-off (`0` PipeWire/Pulse input streams at rest/cancel/post-stop),
   model-off idle unload (`idle_unload_s = 3` + reload via `toggle`), zero transcript
   strings in daemon logs, zero temp mic audio files written
7. Failure handling: broken `INKWISP_ENGINE_BIN` fails cleanly without hanging or leaking mic
8. Graceful `shutdown` and untouched host `~/.config/dconf/user`
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from qa.harness.isolated_env import (  # noqa: E402
    IsolatedDesktopSession,
    find_public_silence_wav,
    find_public_speech_wav,
    generate_silence_wav,
)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _find_default_engine_bin() -> Optional[Path]:
    env_bin = os.environ.get("INKWISP_ENGINE_BIN")
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)
    for rel in (
        Path.home() / ".local" / "share" / "inkwisp" / "venv" / "bin" / "inkwisp-engine",
        Path.home() / ".local" / "share" / "inkwisp" / "engine-venv" / "bin" / "inkwisp-engine",
    ):
        if rel.is_file():
            return rel
    return None


def _find_default_models_dir() -> Optional[Path]:
    env_dir = os.environ.get("INKWISP_MODELS_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)
    cand = Path.home() / ".cache" / "inkwisp" / "models"
    if cand.is_dir():
        return cand
    return None


def _parse_json_output(raw: str) -> dict:
    raw = raw.strip()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Handle any trailing/leading diagnostic lines if present
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start != -1 and end > start:
            return json.loads(raw[start:end])
        raise


def _wait_for_state(
    session: IsolatedDesktopSession,
    bin_path: Path,
    target_states: set[str],
    timeout_s: float = 30.0,
) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        res = session.run_cmd([str(bin_path), "status", "--json"], timeout_s=5.0)
        if res.returncode == 0 and res.stdout.strip():
            last = _parse_json_output(res.stdout)
            if str(last.get("state", "")).lower() in target_states:
                return last
        time.sleep(0.2)
    return last


def _wait_for_engine_ready(
    session: IsolatedDesktopSession, bin_path: Path, timeout_s: float = 45.0
) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        res = session.run_cmd([str(bin_path), "status", "--json"], timeout_s=5.0)
        if res.returncode == 0 and res.stdout.strip():
            last = _parse_json_output(res.stdout)
            if last.get("engine_ready") is True or last.get("ready") is True:
                return last
        time.sleep(0.3)
    return last


def run_runtime_e2e(
    bin_path: Path,
    engine_bin: Path,
    models_dir: Path,
    speech_wav: Path,
    silence_wav: Optional[Path],
    keep_tmp: bool,
) -> dict:
    report: dict = {
        "suite": "real_runtime_daemon_and_engine_e2e",
        "binary": str(bin_path.relative_to(REPO_ROOT))
        if bin_path.is_relative_to(REPO_ROOT)
        else bin_path.name,
        "physical_hardware_verified": False,
        "checks": {},
        "passed": False,
    }

    with IsolatedDesktopSession(
        enable_gnome_shell=True,
        enable_pipewire=True,
        enable_atspi=False,
        keep_tmp_on_failure=keep_tmp,
    ) as session:
        # 1. Verify isolated PipeWire has zero real hardware devices
        sources = session.assert_zero_hardware_audio_devices()
        report["checks"]["pipewire_zero_hardware"] = {
            "pass": "inkwisp_fake_mic" in sources,
            "sources": sources,
        }

        # Boot minimal headless GNOME Shell + RemoteDesktop virtual keyboard + a focused dummy
        # Wayland window so isolated `wl-copy` / `wl-paste` acquire valid Wayland data-device
        # serials with zero touch to the host clipboard.
        session.start_gnome_shell(enabled_extensions=[])
        session._ensure_remote_desktop_session()
        dummy_win = session.launch_dummy_target(mode="readonly")
        dummy_win.wait_for_focus(timeout_s=5.0)
        time.sleep(0.2)

        if silence_wav is None:
            silence_wav = generate_silence_wav(session.root / "run" / "silence_1p5s.wav", 1.5)

        # Write isolated config.toml with fast idle_unload_s=3 for model-off privacy verification
        cfg_path = session.root / "config" / "inkwisp" / "config.toml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            f"""[engine]
command = "{engine_bin}"
device = "cpu"
quantization = "int8"
language = "en"
mode = "clean"
models_dir = "{models_dir}"
idle_unload_s = 3

[audio]
silence_rms_threshold = 0.004
speech_rms_threshold = 0.008
min_speech_ms = 120
""",
            encoding="utf-8",
        )
        session.env["INKWISP_CONFIG"] = str(cfg_path)
        session.env["INKWISP_ENGINE_BIN"] = str(engine_bin)
        session.env["INKWISP_MODELS_DIR"] = str(models_dir)

        # 2. Start real daemon and verify socket permissions + CLI control commands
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
                raise RuntimeError(f"inkwisp daemon exited early:\n{log[-2000:]}")
            time.sleep(0.1)
        assert session.control_socket.exists(), "control.sock not created"

        dir_mode = stat.S_IMODE(session.control_socket.parent.stat().st_mode)
        sock_mode = stat.S_IMODE(session.control_socket.stat().st_mode)
        perms_ok = (dir_mode & 0o077) == 0 and (sock_mode & 0o077) == 0
        report["checks"]["socket_permissions"] = {
            "pass": perms_ok,
            "dir_mode": oct(dir_mode),
            "sock_mode": oct(sock_mode),
        }
        assert perms_ok, f"Insecure socket perms: {report['checks']['socket_permissions']}"

        # Wait for engine warmup & verify status / doctor / reload
        ready_status = _wait_for_engine_ready(session, bin_path, timeout_s=45.0)
        doctor_res = session.run_cmd([str(bin_path), "doctor", "--json"], timeout_s=10.0)
        reload_res = session.run_cmd([str(bin_path), "reload"], timeout_s=10.0)
        ctrl_ok = (
            bool(ready_status)
            and str(ready_status.get("state", "")).lower() == "idle"
            and doctor_res.returncode == 0
            and reload_res.returncode == 0
        )
        report["checks"]["cli_status_doctor_reload"] = {
            "pass": ctrl_ok,
            "status_keys": sorted(ready_status.keys()),
            "state": ready_status.get("state"),
            "engine_ready": ready_status.get("engine_ready"),
            "doctor_rc": doctor_res.returncode,
            "reload_rc": reload_res.returncode,
        }
        assert ctrl_ok, f"Control commands failed: {report['checks']['cli_status_doctor_reload']} doctor_err={doctor_res.stderr}"

        # Assert 0 active mic streams at rest
        idle_streams = session.active_mic_streams()
        idle_ok = (
            len(idle_streams["pipewire_input_streams"]) == 0
            and len(idle_streams["pulse_source_outputs"]) == 0
        )
        report["checks"]["mic_off_at_rest"] = {"pass": idle_ok, "streams": idle_streams}
        assert idle_ok, f"Mic active while idle: {idle_streams}"

        # 3. Offline transcribe-file (zero mic, zero clipboard overwrite)
        session.set_clipboard("OFFLINE_SENTINEL_1")
        tf_res = session.run_cmd(
            [str(bin_path), "transcribe-file", str(speech_wav), "--json"],
            timeout_s=30.0,
        )
        tf_json = _parse_json_output(tf_res.stdout) if tf_res.returncode == 0 else {}
        tf_text = str(tf_json.get("text") or tf_json.get("transcript") or "")
        tf_norm = _norm(tf_text)
        clip_after_tf = session.read_clipboard()
        tf_streams = session.active_mic_streams()
        tf_ok = (
            tf_res.returncode == 0
            and "concord" in tf_norm
            and "tents" in tf_norm
            and clip_after_tf == "OFFLINE_SENTINEL_1"
            and len(tf_streams["pipewire_input_streams"]) == 0
        )
        report["checks"]["offline_transcribe_file"] = {
            "pass": tf_ok,
            "returncode": tf_res.returncode,
            "expected_words_matched": ("concord" in tf_norm and "tents" in tf_norm),
            "clipboard_untouched": clip_after_tf == "OFFLINE_SENTINEL_1",
            "mic_streams": tf_streams["pipewire_input_streams"],
        }
        assert tf_ok, (
            f"transcribe-file failed: rc={tf_res.returncode} err={tf_res.stderr} "
            f"text={tf_text!r} clip={clip_after_tf!r} streams={tf_streams}"
        )

        # 4. Real fake-mic speech dictation -> dock-absent `wl-copy` fallback!
        session.set_clipboard("BEFORE_SPEECH_SENTINEL")
        st_start = session.run_cmd([str(bin_path), "start"], timeout_s=5.0)
        assert st_start.returncode == 0, f"start failed: {st_start.stderr}"
        time.sleep(0.3)
        streams_during = session.active_mic_streams()
        session.feed_wav(speech_wav, timeout_s=15.0)
        time.sleep(0.2)
        st_stop = session.run_cmd([str(bin_path), "stop"], timeout_s=5.0)
        assert st_stop.returncode == 0, f"stop failed: {st_stop.stderr}"

        # Mic must close promptly after stop!
        time.sleep(0.35)
        streams_after_stop = session.active_mic_streams()
        post_speech_status = _wait_for_state(
            session, bin_path, {"idle", "copied", "pasted", "error"}, timeout_s=30.0
        )
        time.sleep(0.3)
        clip_speech = session.read_clipboard()
        clip_norm = _norm(clip_speech)
        speech_ok = (
            len(streams_during["pipewire_input_streams"]) >= 1
            and len(streams_after_stop["pipewire_input_streams"]) == 0
            and len(streams_after_stop["pulse_source_outputs"]) == 0
            and "concord" in clip_norm
            and "tents" in clip_norm
            and not clip_speech.endswith("\n")
        )
        report["checks"]["fake_mic_speech_to_wl_copy_fallback"] = {
            "pass": speech_ok,
            "streams_during": streams_during["pipewire_input_streams"],
            "streams_after_stop": streams_after_stop,
            "post_state": post_speech_status.get("state"),
            "clipboard_len": len(clip_speech),
            "expected_words_matched": ("concord" in clip_norm and "tents" in clip_norm),
            "no_trailing_newline": not clip_speech.endswith("\n"),
        }
        assert speech_ok, (
            f"Fake-mic speech->wl-copy failed: "
            f"{report['checks']['fake_mic_speech_to_wl_copy_fallback']} clip={clip_speech!r}"
        )

        # Wait for transient copied/pasted state to settle back to idle if needed
        _wait_for_state(session, bin_path, {"idle"}, timeout_s=8.0)

        # 5. Cancel path: start -> feed speech -> cancel -> zero clipboard overwrite, zero mic leak
        session.set_clipboard("CANCEL_SENTINEL_KEEP")
        assert session.run_cmd([str(bin_path), "start"], timeout_s=5.0).returncode == 0
        time.sleep(0.25)
        play_p = session.feed_wav_async(speech_wav)
        time.sleep(0.6)
        canc_res = session.run_cmd([str(bin_path), "cancel"], timeout_s=5.0)
        play_p.terminate()
        try:
            play_p.wait(timeout=2)
        except Exception:
            play_p.kill()
        time.sleep(0.4)
        streams_after_cancel = session.active_mic_streams()
        _wait_for_state(session, bin_path, {"idle", "cancelled"}, timeout_s=8.0)
        clip_after_cancel = session.read_clipboard()
        cancel_ok = (
            canc_res.returncode == 0
            and len(streams_after_cancel["pipewire_input_streams"]) == 0
            and len(streams_after_cancel["pulse_source_outputs"]) == 0
            and clip_after_cancel == "CANCEL_SENTINEL_KEEP"
        )
        report["checks"]["cancel_preserves_clipboard_and_closes_mic"] = {
            "pass": cancel_ok,
            "cancel_rc": canc_res.returncode,
            "streams_after_cancel": streams_after_cancel,
            "clipboard_preserved": clip_after_cancel == "CANCEL_SENTINEL_KEEP",
        }
        assert cancel_ok, f"Cancel check failed: {report['checks']['cancel_preserves_clipboard_and_closes_mic']}"
        _wait_for_state(session, bin_path, {"idle"}, timeout_s=8.0)

        # 6. Silence / no-speech path -> clean no-op, zero clipboard overwrite
        session.set_clipboard("SILENCE_SENTINEL_KEEP")
        assert session.run_cmd([str(bin_path), "start"], timeout_s=5.0).returncode == 0
        time.sleep(0.2)
        session.feed_wav(silence_wav, timeout_s=10.0)
        assert session.run_cmd([str(bin_path), "stop"], timeout_s=5.0).returncode == 0
        time.sleep(0.6)
        _wait_for_state(session, bin_path, {"idle"}, timeout_s=10.0)
        streams_after_sil = session.active_mic_streams()
        clip_after_sil = session.read_clipboard()
        sil_ok = (
            len(streams_after_sil["pipewire_input_streams"]) == 0
            and clip_after_sil == "SILENCE_SENTINEL_KEEP"
        )
        report["checks"]["silence_no_speech_clean"] = {
            "pass": sil_ok,
            "streams_after_silence": streams_after_sil,
            "clipboard_preserved": clip_after_sil == "SILENCE_SENTINEL_KEEP",
        }
        assert sil_ok, f"Silence check failed: {report['checks']['silence_no_speech_clean']} clip={clip_after_sil!r}"

        # 7. Model-off idle unload privacy (`idle_unload_s = 3`) + reload via `toggle`
        status_before_unload = _parse_json_output(
            session.run_cmd([str(bin_path), "status", "--json"], timeout_s=5.0).stdout
        )
        time.sleep(4.5)
        status_after_unload = _parse_json_output(
            session.run_cmd([str(bin_path), "status", "--json"], timeout_s=5.0).stdout
        )
        # Check either engine_ready dropped to False OR engine_rss_mb dropped substantially
        before_ready = status_before_unload.get("engine_ready")
        after_ready = status_after_unload.get("engine_ready")
        before_rss = status_before_unload.get("engine_rss_mb") or status_before_unload.get("rss_mb")
        after_rss = status_after_unload.get("engine_rss_mb") or status_after_unload.get("rss_mb")
        unloaded_ok = (after_ready is False) or (
            isinstance(before_rss, (int, float))
            and isinstance(after_rss, (int, float))
            and after_rss < before_rss * 0.7
        )
        report["checks"]["model_idle_unload_privacy"] = {
            "pass": unloaded_ok,
            "before_ready": before_ready,
            "after_ready": after_ready,
            "before_rss_mb": before_rss,
            "after_rss_mb": after_rss,
            "status_after_unload": status_after_unload,
        }

        # Verify transparent reload via `toggle` -> speech -> `toggle`
        session.set_clipboard("RELOAD_SENTINEL")
        assert session.run_cmd([str(bin_path), "toggle"], timeout_s=5.0).returncode == 0
        time.sleep(0.25)
        session.feed_wav(speech_wav, timeout_s=15.0)
        assert session.run_cmd([str(bin_path), "toggle"], timeout_s=5.0).returncode == 0
        _wait_for_state(session, bin_path, {"idle", "copied"}, timeout_s=35.0)
        time.sleep(0.4)
        clip_reload = session.read_clipboard()
        reload_norm = _norm(clip_reload)
        reload_ok = "concord" in reload_norm and "tents" in reload_norm
        report["checks"]["toggle_reload_after_idle_unload"] = {
            "pass": reload_ok,
            "expected_words_matched": reload_ok,
        }

        # 8. Graceful shutdown
        shut = session.run_cmd([str(bin_path), "shutdown"], timeout_s=5.0)
        try:
            daemon_proc.wait(timeout=5.0)
        except Exception:
            pass
        report["checks"]["graceful_shutdown"] = {
            "pass": shut.returncode == 0 and daemon_proc.poll() == 0,
            "cli_rc": shut.returncode,
            "daemon_rc": daemon_proc.poll(),
        }

        # 9. Privacy log & temp-file audit
        daemon_log = (session.root / "logs" / "inkwisp-daemon.log").read_text(
            encoding="utf-8", errors="replace"
        )
        log_lower = daemon_log.lower()
        leaked_tokens = [tok for tok in ("concord", "amidst", "tents") if tok in log_lower]
        temp_audio_files = [
            str(p.relative_to(session.root))
            for sub in ("run", "cache", "state", "config")
            for p in (session.root / sub).rglob("*")
            if p.is_file()
            and p.suffix.lower() in (".wav", ".pcm", ".raw", ".flac", ".ogg")
            and p.name != "silence_1p5s.wav"
        ]
        priv_ok = len(leaked_tokens) == 0 and len(temp_audio_files) == 0
        report["checks"]["zero_transcript_logs_and_zero_temp_audio"] = {
            "pass": priv_ok,
            "leaked_tokens": leaked_tokens,
            "temp_audio_files": temp_audio_files,
        }

        # 10. Failure path: nonexistent INKWISP_ENGINE_BIN -> standalone transcribe-file fails cleanly
        fail_res = session.run_cmd(
            [str(bin_path), "transcribe-file", str(speech_wav), "--standalone", "--json"],
            timeout_s=10.0,
            extra_env={"INKWISP_ENGINE_BIN": str(session.root / "nonexistent-engine")},
        )
        fail_streams = session.active_mic_streams()
        fail_ok = (
            fail_res.returncode != 0
            and len(fail_streams["pipewire_input_streams"]) == 0
        )
        report["checks"]["broken_engine_fails_cleanly"] = {
            "pass": fail_ok,
            "returncode": fail_res.returncode,
            "mic_streams": fail_streams["pipewire_input_streams"],
        }

        session.assert_host_dconf_untouched()
        report["checks"]["host_dconf_untouched"] = {"pass": True}

    report["passed"] = all(c["pass"] for c in report["checks"].values())
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Real isolated E2E test for inkwisp release daemon + inkwisp-engine"
    )
    parser.add_argument("--bin", default=str(REPO_ROOT / "target" / "release" / "inkwisp"))
    parser.add_argument("--engine-bin", default=None)
    parser.add_argument("--models-dir", default=None)
    parser.add_argument("--wav", default=None)
    parser.add_argument("--keep-tmp", action="store_true")
    args = parser.parse_args()

    bin_path = Path(args.bin)
    engine_bin = Path(args.engine_bin) if args.engine_bin else _find_default_engine_bin()
    models_dir = Path(args.models_dir) if args.models_dir else _find_default_models_dir()
    speech_wav = Path(args.wav) if args.wav else find_public_speech_wav()
    silence_wav = find_public_silence_wav()

    if not bin_path.is_file():
        print(json.dumps({"passed": False, "error": f"Binary missing: {bin_path}"}))
        return 2
    if not engine_bin or not engine_bin.is_file():
        print(json.dumps({"passed": False, "error": "inkwisp-engine not found"}))
        return 2
    if not models_dir or not models_dir.is_dir():
        print(json.dumps({"passed": False, "error": "models_dir not found"}))
        return 2
    if not speech_wav or not speech_wav.is_file():
        print(json.dumps({"passed": False, "error": "Public speech WAV not found"}))
        return 2

    report = run_runtime_e2e(
        bin_path, engine_bin, models_dir, speech_wav, silence_wav, args.keep_tmp
    )
    print(json.dumps(report, indent=2))
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
