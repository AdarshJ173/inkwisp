"""Persistent child-process STDIN/STDOUT JSONL + raw PCM worker for Inkwisp."""

from __future__ import annotations

import base64
import binascii
import json
import os
import queue
import signal
import sys
import threading
from dataclasses import dataclass
from typing import Any, BinaryIO

from inkwisp_engine.audio import (
    AudioInputError,
    decode_pcm_bytes,
    read_wav_file,
    zeroize_array,
    zeroize_buffer,
)
from inkwisp_engine.backend import CancelledError, EngineError, InkwispEngine
from inkwisp_engine.config import (
    DEFAULT_SAMPLE_RATE,
    MAX_PCM_BYTES,
    PROTOCOL_VERSION,
    EngineConfig,
)


@dataclass
class _QueuedRequest:
    req: dict[str, Any]
    raw_pcm: bytearray | None = None


def _read_exact(stream: BinaryIO, count: int) -> bytearray:
    """Read exactly `count` bytes from binary stream or raise EOFError."""
    buf = bytearray(count)
    view = memoryview(buf)
    offset = 0
    while offset < count:
        chunk = stream.read(count - offset)
        if not chunk:
            zeroize_buffer(buf)
            raise EOFError(f"Unexpected EOF while reading PCM payload ({offset}/{count} bytes).")
        n = len(chunk)
        view[offset : offset + n] = chunk
        offset += n
    return buf


class StdioWorker:
    """Protocol v1 worker owning isolated stdout JSONL and dedicated stdin reader thread."""

    def __init__(
        self,
        engine: InkwispEngine,
        *,
        stdin_bin: BinaryIO,
        stdout_bin: BinaryIO,
        allow_file_input: bool = False,
    ) -> None:
        self._engine = engine
        self._stdin = stdin_bin
        self._stdout = stdout_bin
        self._allow_file_input = allow_file_input

        self._write_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancelled_ids: set[Any] = set()
        self._queue: queue.Queue[_QueuedRequest | None] = queue.Queue()
        self._stop_event = threading.Event()

    def _emit(self, payload: dict[str, Any]) -> None:
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            self._stdout.write(line)
            self._stdout.flush()

    def _emit_error(
        self,
        req_id: Any,
        error_code: str,
        message: str,
        *,
        cancelled: bool = False,
    ) -> None:
        self._emit(
            {
                "id": req_id,
                "ok": False,
                "cancelled": cancelled,
                "error_code": error_code,
                "error": message,
            }
        )

    def _is_cancelled(self, req_id: Any) -> bool:
        with self._cancel_lock:
            return req_id in self._cancelled_ids

    def _clear_cancelled(self, req_id: Any) -> None:
        with self._cancel_lock:
            self._cancelled_ids.discard(req_id)

    def _reader_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                line = self._stdin.readline()
                if not line:
                    break
                if not line.strip():
                    continue

                try:
                    req = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._emit_error(None, "INVALID_REQUEST", f"Malformed JSON header: {exc}")
                    continue

                if not isinstance(req, dict):
                    self._emit_error(None, "INVALID_REQUEST", "Request must be a JSON object.")
                    continue

                op = str(req.get("op", "")).strip().lower()
                req_id = req.get("id")

                raw_pcm: bytearray | None = None
                if op in ("transcribe_pcm", "transcribe") and req.get("pcm_bytes") is not None:
                    try:
                        pcm_bytes = int(req["pcm_bytes"])
                    except (TypeError, ValueError):
                        self._emit_error(req_id, "INVALID_REQUEST", "pcm_bytes must be an integer.")
                        continue
                    if pcm_bytes < 0:
                        self._emit_error(req_id, "INVALID_REQUEST", "pcm_bytes must be non-negative.")
                        continue
                    if pcm_bytes > MAX_PCM_BYTES:
                        # Drain oversize bytes? Cannot safely recover framing beyond cap, so fail cleanly.
                        self._emit_error(
                            req_id,
                            "PAYLOAD_TOO_LARGE",
                            f"pcm_bytes ({pcm_bytes}) exceeds maximum {MAX_PCM_BYTES} bytes.",
                        )
                        break
                    if pcm_bytes > 0:
                        try:
                            raw_pcm = _read_exact(self._stdin, pcm_bytes)
                        except EOFError as exc:
                            self._emit_error(req_id, "INVALID_REQUEST", str(exc))
                            break

                # Handle cooperative cancel immediately on the reader thread.
                if op == "cancel":
                    target_id = req.get("target_id")
                    with self._cancel_lock:
                        if target_id is not None:
                            self._cancelled_ids.add(target_id)
                    self._emit({"id": req_id, "ok": True, "cancelled_id": target_id})
                    continue

                self._queue.put(_QueuedRequest(req=req, raw_pcm=raw_pcm))
                if op == "shutdown":
                    break
        finally:
            self._queue.put(None)

    def _handle_transcribe(self, item: _QueuedRequest) -> None:
        req = item.req
        req_id = req.get("id")
        raw_pcm = item.raw_pcm
        waveform = None

        try:
            if self._is_cancelled(req_id):
                raise CancelledError()

            sample_rate = int(req.get("sample_rate", DEFAULT_SAMPLE_RATE))
            channels = int(req.get("channels", 1))
            pcm_format = str(req.get("format", req.get("pcm_format", "s16le")))
            language = req["language"] if "language" in req else "__DEFAULT__"
            mode = req.get("mode")
            verbatim = req.get("verbatim")
            timestamps = bool(req.get("timestamps", False))

            if raw_pcm is not None or req.get("pcm_bytes") is not None:
                payload = raw_pcm if raw_pcm is not None else b""
                waveform = decode_pcm_bytes(
                    payload,
                    pcm_format=pcm_format,
                    sample_rate=sample_rate,
                    channels=channels,
                )
            elif req.get("pcm_b64") is not None:
                b64_str = str(req["pcm_b64"])
                # Approximate pre-check before decoding
                if len(b64_str) > ((MAX_PCM_BYTES * 4) // 3) + 16:
                    raise AudioInputError(
                        "PAYLOAD_TOO_LARGE",
                        f"Base64 audio payload exceeds maximum {MAX_PCM_BYTES} bytes.",
                    )
                try:
                    decoded = bytearray(base64.b64decode(b64_str, validate=True))
                except (binascii.Error, ValueError) as exc:
                    raise AudioInputError("INVALID_REQUEST", f"Invalid base64 PCM payload: {exc}") from exc
                try:
                    waveform = decode_pcm_bytes(
                        decoded,
                        pcm_format=pcm_format,
                        sample_rate=sample_rate,
                        channels=channels,
                    )
                finally:
                    zeroize_buffer(decoded)
            elif req.get("wav_path") is not None or req.get("audio_path") is not None:
                if not self._allow_file_input:
                    raise EngineError(
                        "FILE_INPUT_DISABLED",
                        "File path input is disabled unless started with --allow-file-input.",
                    )
                file_path = req.get("wav_path") or req.get("audio_path")
                waveform, _ = read_wav_file(str(file_path))
            else:
                raise EngineError(
                    "INVALID_REQUEST",
                    "transcribe_pcm requires pcm_bytes (+ binary payload), pcm_b64, or wav_path.",
                )

            result = self._engine.transcribe_waveform(
                waveform,
                sample_rate=DEFAULT_SAMPLE_RATE,
                language=language,
                mode=mode,
                verbatim=verbatim,
                timestamps=timestamps,
                cancel_check=lambda: self._is_cancelled(req_id),
            )
            self._emit(
                {
                    "id": req_id,
                    "ok": True,
                    "text": result.text,
                    "language": result.language,
                    "mode": result.mode,
                    "audio_s": result.audio_s,
                    "infer_ms": result.infer_ms,
                    "rtf": result.rtf,
                    "chunks": result.chunks,
                    "device": result.device,
                    "provider": result.provider,
                    "quantization": result.quantization,
                    "rss_mb": result.rss_mb,
                    "segments": result.segments,
                    "error": None,
                }
            )
        except CancelledError:
            self._emit_error(req_id, "CANCELLED", "cancelled", cancelled=True)
        except AudioInputError as exc:
            self._emit_error(req_id, exc.error_code, str(exc))
        except EngineError as exc:
            self._emit_error(req_id, exc.error_code, str(exc))
        except Exception as exc:
            self._emit_error(req_id, "INFERENCE_ERROR", f"Unexpected worker error: {exc}")
        finally:
            zeroize_array(waveform)
            zeroize_buffer(raw_pcm)
            self._clear_cancelled(req_id)

    def run(self) -> int:
        """Load model, emit ready event, and serve stdin requests until shutdown/EOF."""
        try:
            ready = self._engine.load(warmup=True)
        except EngineError as exc:
            self._emit(
                {
                    "event": "ready",
                    "ok": False,
                    "protocol_version": PROTOCOL_VERSION,
                    "error_code": exc.error_code,
                    "error": str(exc),
                }
            )
            return 1
        except Exception as exc:
            self._emit(
                {
                    "event": "ready",
                    "ok": False,
                    "protocol_version": PROTOCOL_VERSION,
                    "error_code": "BACKEND_ERROR",
                    "error": f"Failed to initialize engine: {exc}",
                }
            )
            return 1

        self._emit(ready)

        reader = threading.Thread(target=self._reader_loop, name="inkwisp-stdin-reader", daemon=True)
        reader.start()

        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                req = item.req
                req_id = req.get("id")
                op = str(req.get("op", "")).strip().lower()

                if op == "health":
                    payload = self._engine.health_payload()
                    payload["id"] = req_id
                    self._emit(payload)
                elif op == "capabilities":
                    self._emit({"id": req_id, "ok": True, "capabilities": self._engine.capabilities()})
                elif op in ("transcribe_pcm", "transcribe"):
                    self._handle_transcribe(item)
                elif op == "set_config":
                    try:
                        lang_arg = req["language"] if "language" in req else "__UNCHANGED__"
                        reloaded = self._engine.update_config(
                            device=req.get("device"),
                            quantization=req.get("quantization"),
                            language=lang_arg,
                            mode=req.get("mode"),
                            threads=int(req["threads"]) if req.get("threads") is not None else None,
                            model_key=req.get("model"),
                        )
                        cfg = self._engine.config
                        self._emit(
                            {
                                "id": req_id,
                                "ok": True,
                                "reloaded": reloaded,
                                "device": self._engine.active_device,
                                "provider": self._engine.active_provider,
                                "quantization": cfg.quantization,
                                "language": cfg.language or "auto",
                                "mode": cfg.mode,
                                "threads": cfg.threads,
                            }
                        )
                    except EngineError as exc:
                        self._emit_error(req_id, exc.error_code, str(exc))
                    except Exception as exc:
                        self._emit_error(req_id, "INVALID_REQUEST", f"Failed to update config: {exc}")
                elif op == "unload":
                    self._engine.unload()
                    self._emit({"id": req_id, "ok": True})
                elif op == "shutdown":
                    self._engine.unload()
                    self._emit({"id": req_id, "ok": True})
                    break
                else:
                    zeroize_buffer(item.raw_pcm)
                    self._emit_error(req_id, "INVALID_REQUEST", f"Unknown operation '{op}'.")
        finally:
            self._stop_event.set()
            self._engine.unload()

        return 0


def serve_stdio(config: EngineConfig, *, allow_file_input: bool = False) -> int:
    """Redirect OS fd 1 to stderr and reserve a private duplicate fd exclusively for protocol JSONL."""
    # Prevent SIGPIPE crashes if parent daemon closes pipe during shutdown.
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    with os.fdopen(proto_fd, "wb", buffering=0) as proto_out:
        engine = InkwispEngine(config)
        worker = StdioWorker(
            engine,
            stdin_bin=sys.stdin.buffer,
            stdout_bin=proto_out,
            allow_file_input=allow_file_input,
        )
        return worker.run()
