"""Unit tests for v1 STDIN/STDOUT JSONL + raw binary PCM worker protocol."""

from __future__ import annotations

import base64
import io
import json
from typing import Any

import numpy as np

from inkwisp_engine.backend import CancelledError, TranscribeResult
from inkwisp_engine.config import EngineConfig
from inkwisp_engine.worker import StdioWorker


class _StubEngine:
    """Fast deterministic in-memory engine stub for protocol/framing unit tests."""

    def __init__(self) -> None:
        self.config = EngineConfig().resolved()
        self.active_device = "cpu"
        self.active_provider = "CPUExecutionProvider"
        self.loaded = False
        self.unloaded = False
        self.calls: list[dict[str, Any]] = []

    def capabilities(self) -> dict[str, Any]:
        return {
            "sample_rate": 16000,
            "channels": 1,
            "pcm_formats": ["s16le", "f32le"],
            "preferred_max_segment_s": 25.0,
            "hard_max_segment_s": 35.0,
            "min_audio_s": 0.1,
            "recommended_overlap_s": 0.0,
            "supports_streaming": False,
            "supports_timestamps": True,
            "modes": ["clean", "verbatim"],
            "languages": ["en", "es"],
            "auto_language": True,
        }

    def load(self, *, warmup: bool = True) -> dict[str, Any]:
        self.loaded = True
        return {
            "event": "ready",
            "ok": True,
            "protocol_version": 1,
            "model_id": "stub/model",
            "base_model_id": "stub/base",
            "model_revision": "0" * 40,
            "device": self.active_device,
            "provider": self.active_provider,
            "encoder_provider": self.active_provider,
            "decoder_provider": self.active_provider,
            "quantization": self.config.quantization,
            "threads": self.config.threads,
            "load_ms": 1.0,
            "warmup_ms": 0.5,
            "rss_mb": 10.0,
            "capabilities": self.capabilities(),
        }

    def unload(self) -> None:
        self.loaded = False
        self.unloaded = True

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "ready": self.loaded,
            "model_id": "stub/model",
            "model_revision": "0" * 40,
            "device": self.active_device,
            "provider": self.active_provider,
            "encoder_provider": self.active_provider,
            "decoder_provider": self.active_provider,
            "quantization": self.config.quantization,
            "rss_mb": 10.0,
            "requests_served": len(self.calls),
        }

    def update_config(self, **kwargs: Any) -> bool:
        self.config = EngineConfig(
            device=kwargs.get("device") or self.config.device,
            quantization=kwargs.get("quantization") or self.config.quantization,
            language=self.config.language if kwargs.get("language") == "__UNCHANGED__" else kwargs.get("language"),
            mode=kwargs.get("mode") or self.config.mode,
            threads=kwargs.get("threads") or self.config.threads,
        ).resolved()
        return False

    def transcribe_waveform(
        self,
        waveform: np.ndarray,
        *,
        sample_rate: int = 16000,
        language: str | None = "__DEFAULT__",
        mode: str | None = None,
        verbatim: bool | None = None,
        timestamps: bool = False,
        cancel_check: Any = None,
    ) -> TranscribeResult:
        if cancel_check is not None and cancel_check():
            raise CancelledError()
        eff_mode = mode or ("verbatim" if verbatim else self.config.mode)
        eff_lang = self.config.language if language == "__DEFAULT__" else language
        self.calls.append({"samples": int(waveform.size), "lang": eff_lang, "mode": eff_mode})
        return TranscribeResult(
            text=f"samples={waveform.size} mode={eff_mode}",
            language=eff_lang or "auto",
            mode=eff_mode,
            audio_s=round(waveform.size / float(sample_rate), 4),
            infer_ms=12.3,
            rtf=0.05,
            chunks=1,
            device=self.active_device,
            provider=self.active_provider,
            quantization=self.config.quantization,
            rss_mb=10.0,
            segments=[],
        )


def _run_session(stdin_bytes: bytes, *, allow_file_input: bool = False) -> tuple[int, list[dict[str, Any]], _StubEngine]:
    engine = _StubEngine()
    stdin_bin = io.BytesIO(stdin_bytes)
    stdout_bin = io.BytesIO()
    worker = StdioWorker(
        engine,  # type: ignore[arg-type]
        stdin_bin=stdin_bin,
        stdout_bin=stdout_bin,
        allow_file_input=allow_file_input,
    )
    rc = worker.run()
    lines = [json.loads(line.decode("utf-8")) for line in stdout_bin.getvalue().splitlines() if line.strip()]
    return rc, lines, engine


def test_stdio_protocol_binary_b64_config_unload_and_shutdown() -> None:
    pcm = (np.ones(3200, dtype="<i2") * 1000).tobytes()
    b64 = base64.b64encode(pcm).decode("ascii")

    stream = bytearray()
    stream += b'{"id":1,"op":"health"}\n'
    stream += b'{"id":2,"op":"capabilities"}\n'
    # Binary s16le frame with NO trailing newline after payload
    stream += (
        json.dumps(
            {
                "id": 3,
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
        + pcm
    )
    # Immediately followed by base64 verbatim request
    stream += (
        json.dumps(
            {
                "id": 4,
                "op": "transcribe",
                "sample_rate": 16000,
                "channels": 1,
                "pcm_format": "s16le",
                "pcm_b64": b64,
                "verbatim": True,
            }
        ).encode("utf-8")
        + b"\n"
    )
    # Disallowed file input by default
    stream += b'{"id":5,"op":"transcribe_pcm","wav_path":"/tmp/x.wav"}\n'
    # set_config, unload, shutdown
    stream += b'{"id":6,"op":"set_config","mode":"verbatim","language":"auto"}\n'
    stream += b'{"id":7,"op":"unload"}\n'
    stream += b'{"id":8,"op":"health"}\n'
    stream += b'{"id":9,"op":"shutdown"}\n'

    rc, msgs, engine = _run_session(bytes(stream))
    assert rc == 0
    assert msgs[0]["event"] == "ready" and msgs[0]["ok"] is True

    by_id = {m["id"]: m for m in msgs[1:]}
    assert by_id[1]["ok"] is True and by_id[1]["ready"] is True
    assert by_id[2]["ok"] is True and "languages" in by_id[2]["capabilities"]
    assert by_id[3]["ok"] is True and by_id[3]["text"] == "samples=3200 mode=clean"
    assert by_id[3]["error"] is None
    assert by_id[4]["ok"] is True and by_id[4]["text"] == "samples=3200 mode=verbatim"
    assert by_id[5]["ok"] is False and by_id[5]["error_code"] == "FILE_INPUT_DISABLED"
    assert by_id[6]["ok"] is True and by_id[6]["mode"] == "verbatim" and by_id[6]["language"] == "auto"
    assert by_id[7]["ok"] is True
    assert by_id[8]["ok"] is True and by_id[8]["ready"] is False
    assert by_id[9]["ok"] is True
    assert engine.unloaded is True


def test_stdio_protocol_rejects_oversize_and_malformed() -> None:
    stream = (
        b"not-json\n"
        b'{"id":10,"op":"unknown_op"}\n'
        b'{"id":11,"op":"transcribe_pcm","pcm_bytes":999999999}\n'
    )
    rc, msgs, _ = _run_session(stream)
    assert rc == 0
    assert msgs[0]["event"] == "ready"
    errors = msgs[1:]
    by_id = {m["id"]: m for m in errors}
    assert by_id[None]["ok"] is False and by_id[None]["error_code"] == "INVALID_REQUEST"
    assert by_id[10]["ok"] is False and by_id[10]["error_code"] == "INVALID_REQUEST"
    assert by_id[11]["ok"] is False and by_id[11]["error_code"] == "PAYLOAD_TOO_LARGE"


def test_stdio_protocol_cooperative_cancel() -> None:
    pcm = (np.ones(3200, dtype="<i2") * 500).tobytes()
    stream = bytearray()
    # Pre-cancel request id 20 before it executes
    stream += b'{"id":19,"op":"cancel","target_id":20}\n'
    stream += (
        json.dumps(
            {
                "id": 20,
                "op": "transcribe_pcm",
                "sample_rate": 16000,
                "channels": 1,
                "format": "s16le",
                "pcm_bytes": len(pcm),
            }
        ).encode("utf-8")
        + b"\n"
        + pcm
    )
    stream += b'{"id":21,"op":"shutdown"}\n'

    rc, msgs, _ = _run_session(bytes(stream))
    assert rc == 0
    by_id = {m["id"]: m for m in msgs[1:]}
    assert by_id[19]["ok"] is True and by_id[19]["cancelled_id"] == 20
    assert by_id[20]["ok"] is False and by_id[20]["cancelled"] is True and by_id[20]["error_code"] == "CANCELLED"
    assert by_id[21]["ok"] is True
