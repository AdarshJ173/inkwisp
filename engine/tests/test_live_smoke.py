"""Optional live offline end-to-end tests (run automatically when pinned weights are cached)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
import pytest

from inkwisp_engine.backend import InkwispEngine
from inkwisp_engine.config import EngineConfig
from inkwisp_engine.manifest import ManifestError, verify_model_files


def _has_cached_int8() -> bool:
    try:
        verify_model_files(quantization="int8")
        return True
    except ManifestError:
        return False


@pytest.mark.skipif(not _has_cached_int8(), reason="Pinned int8 weights not present in XDG cache")
def test_live_offline_silence_and_short_clip_handling() -> None:
    cfg = EngineConfig(device="cpu", quantization="int8", language="en", mode="clean").resolved()
    engine = InkwispEngine(cfg)
    try:
        ready = engine.load(warmup=True)
        assert ready["ok"] is True
        assert ready["encoder_provider"] == "CPUExecutionProvider"
        assert ready["decoder_provider"] == "CPUExecutionProvider"

        # <0.1s audio must return empty string safely without throwing
        short = engine.transcribe_waveform(np.ones(800, dtype=np.float32) * 0.05)
        assert short.text == ""
        assert short.chunks == 0

        # Pure digital silence must return empty string safely
        silent = engine.transcribe_waveform(np.zeros(32_000, dtype=np.float32))
        assert silent.text == ""
        assert silent.chunks == 0
    finally:
        engine.unload()


@pytest.mark.skipif(not _has_cached_int8(), reason="Pinned int8 weights not present in XDG cache")
def test_live_stdio_worker_subprocess_clean_stdout_and_offline() -> None:
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "inkwisp_engine.cli",
            "serve",
            "--stdio",
            "--device",
            "cpu",
            "--quantization",
            "int8",
            "--language",
            "en",
            "--mode",
            "clean",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        ready = json.loads(proc.stdout.readline().decode("utf-8"))
        assert ready["event"] == "ready"
        assert ready["ok"] is True
        assert ready["provider"] == "CPUExecutionProvider"

        # Send 0.2s silent s16le binary frame
        pcm = bytes(3200 * 2)
        hdr = (
            json.dumps(
                {
                    "id": 1,
                    "op": "transcribe_pcm",
                    "sample_rate": 16000,
                    "channels": 1,
                    "format": "s16le",
                    "pcm_bytes": len(pcm),
                    "language": "en",
                    "mode": "clean",
                }
            ).encode("utf-8")
            + b"\n"
        )
        proc.stdin.write(hdr + pcm)
        proc.stdin.write(b'{"id":2,"op":"unload"}\n')
        proc.stdin.write(b'{"id":3,"op":"health"}\n')
        proc.stdin.write(b'{"id":4,"op":"shutdown"}\n')
        proc.stdin.flush()

        r1 = json.loads(proc.stdout.readline().decode("utf-8"))
        r2 = json.loads(proc.stdout.readline().decode("utf-8"))
        r3 = json.loads(proc.stdout.readline().decode("utf-8"))
        r4 = json.loads(proc.stdout.readline().decode("utf-8"))

        assert r1["id"] == 1 and r1["ok"] is True and r1["text"] == ""
        assert r2["id"] == 2 and r2["ok"] is True
        assert r3["id"] == 3 and r3["ok"] is True and r3["ready"] is False
        assert r4["id"] == 4 and r4["ok"] is True
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
