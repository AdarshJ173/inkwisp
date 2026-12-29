"""Audio decoding, zeroization, WAV loading, and Cohere low-energy long-audio chunking."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt

from inkwisp_engine.config import DEFAULT_SAMPLE_RATE, MAX_PCM_BYTES, SUPPORTED_PCM_FORMATS

MIN_AUDIO_S = 0.10
DEFAULT_MAX_CHUNK_S = 35.0
DEFAULT_SEARCH_WINDOW_S = 5.0
DEFAULT_ENERGY_FRAME_MS = 100


class AudioInputError(ValueError):
    """Raised on malformed or unsupported audio input."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class AudioChunk:
    waveform: npt.NDArray[np.float32]
    start_s: float
    end_s: float


def zeroize_array(arr: npt.NDArray[np.generic] | None) -> None:
    """Overwrite a writable NumPy array in place with zeros."""
    if arr is not None and arr.flags.writeable:
        arr.fill(0)


def zeroize_buffer(buf: bytearray | memoryview | None) -> None:
    """Overwrite a mutable byte buffer in place with zeros."""
    if buf is None:
        return
    if isinstance(buf, bytearray):
        for idx in range(len(buf)):
            buf[idx] = 0
    elif isinstance(buf, memoryview) and not buf.readonly:
        buf[:] = b"\x00" * len(buf)


def resample_linear(
    waveform: npt.NDArray[np.float32],
    src_rate: int,
    dst_rate: int = DEFAULT_SAMPLE_RATE,
) -> npt.NDArray[np.float32]:
    """Resample mono float32 audio cleanly to dst_rate when input sample rate differs."""
    if src_rate == dst_rate or waveform.size == 0:
        return np.ascontiguousarray(waveform, dtype=np.float32)
    dst_len = max(1, int(round(waveform.size * (dst_rate / float(src_rate)))))
    src_idx = np.linspace(0.0, waveform.size - 1, num=dst_len, dtype=np.float64)
    out = np.interp(src_idx, np.arange(waveform.size, dtype=np.float64), waveform).astype(np.float32)
    return np.ascontiguousarray(out, dtype=np.float32)


def decode_pcm_bytes(
    raw: bytes | bytearray | memoryview,
    *,
    pcm_format: str = "s16le",
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = 1,
    target_sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> npt.NDArray[np.float32]:
    """Decode raw PCM bytes into a writable mono float32 waveform in [-1.0, 1.0]."""
    fmt = pcm_format.strip().lower()
    if fmt not in SUPPORTED_PCM_FORMATS:
        raise AudioInputError(
            "INVALID_REQUEST",
            f"Unsupported PCM format '{pcm_format}'. Supported: {', '.join(SUPPORTED_PCM_FORMATS)}.",
        )
    if sample_rate <= 0 or sample_rate > 384_000:
        raise AudioInputError("INVALID_REQUEST", f"Invalid sample_rate {sample_rate}.")
    if channels <= 0 or channels > 16:
        raise AudioInputError("INVALID_REQUEST", f"Invalid channels {channels}.")

    byte_len = len(raw)
    if byte_len > MAX_PCM_BYTES:
        raise AudioInputError(
            "PAYLOAD_TOO_LARGE",
            f"PCM payload of {byte_len} bytes exceeds maximum {MAX_PCM_BYTES} bytes.",
        )

    bytes_per_sample = 2 if fmt == "s16le" else 4
    frame_bytes = bytes_per_sample * channels
    if byte_len % frame_bytes != 0:
        raise AudioInputError(
            "INVALID_REQUEST",
            f"PCM payload length {byte_len} is not aligned to {frame_bytes}-byte frames.",
        )
    if byte_len == 0:
        return np.zeros(0, dtype=np.float32)

    if fmt == "s16le":
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / np.float32(32768.0)
    else:
        samples = np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=True)
        np.nan_to_num(samples, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
        np.clip(samples, -1.0, 1.0, out=samples)

    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1, dtype=np.float32)

    if sample_rate != target_sample_rate:
        resampled = resample_linear(samples, sample_rate, target_sample_rate)
        zeroize_array(samples)
        return resampled

    return np.ascontiguousarray(samples, dtype=np.float32)


def read_wav_file(
    wav_path: str | Path,
    *,
    target_sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> tuple[npt.NDArray[np.float32], int]:
    """Read an uncompressed PCM WAV file from disk into a mono float32 waveform."""
    path = Path(wav_path)
    if not path.is_file():
        raise AudioInputError("INVALID_REQUEST", f"Audio file not found: {path.name}")

    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            nframes = wf.getnframes()
            byte_len = nframes * channels * sampwidth
            if byte_len > MAX_PCM_BYTES:
                raise AudioInputError(
                    "PAYLOAD_TOO_LARGE",
                    f"WAV audio data ({byte_len} bytes) exceeds {MAX_PCM_BYTES}-byte limit.",
                )
            raw = bytearray(wf.readframes(nframes))
    except AudioInputError:
        raise
    except (wave.Error, EOFError, OSError) as exc:
        raise AudioInputError("INVALID_REQUEST", f"Failed to decode WAV file: {exc}") from exc

    try:
        if sampwidth == 2:
            waveform = decode_pcm_bytes(
                raw,
                pcm_format="s16le",
                sample_rate=sample_rate,
                channels=channels,
                target_sample_rate=target_sample_rate,
            )
        elif sampwidth == 4:
            # Standard PCM32 WAV
            arr = np.frombuffer(raw, dtype="<i4").astype(np.float32) / np.float32(2147483648.0)
            if channels > 1:
                arr = arr.reshape(-1, channels).mean(axis=1, dtype=np.float32)
            waveform = resample_linear(arr, sample_rate, target_sample_rate)
            zeroize_array(arr)
        else:
            raise AudioInputError(
                "INVALID_REQUEST",
                f"Unsupported WAV sample width ({sampwidth * 8}-bit); expected 16-bit PCM.",
            )
    finally:
        zeroize_buffer(raw)

    return waveform, target_sample_rate


def is_digital_silence(waveform: npt.NDArray[np.float32], *, peak_threshold: float = 1e-6) -> bool:
    """Return True only for effectively digital zero silence."""
    if waveform.size == 0:
        return True
    return float(np.max(np.abs(waveform))) < peak_threshold


def split_audio_chunks_energy(
    waveform: npt.NDArray[np.float32],
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    max_chunk_s: float = DEFAULT_MAX_CHUNK_S,
    search_window_s: float = DEFAULT_SEARCH_WINDOW_S,
    energy_frame_ms: int = DEFAULT_ENERGY_FRAME_MS,
) -> list[AudioChunk]:
    """Split audio longer than max_chunk_s at lowest-energy 100ms windows in trailing 5s.

    Mirrors Cohere Transcribe 2.0 Nano's recommended non-overlapping energy-based chunking
    so every chunk stays strictly within [0.1s, 35.0s].
    """
    total = int(waveform.size)
    if total == 0:
        return []

    max_samples = int(round(max_chunk_s * sample_rate))
    min_samples = int(round(MIN_AUDIO_S * sample_rate))
    if total <= max_samples:
        return [AudioChunk(waveform=waveform, start_s=0.0, end_s=total / float(sample_rate))]

    search_samples = max(min_samples, int(round(search_window_s * sample_rate)))
    frame_samples = max(1, int(round((energy_frame_ms / 1000.0) * sample_rate)))

    chunks: list[AudioChunk] = []
    start = 0
    while start < total:
        remaining = total - start
        if remaining <= max_samples:
            if remaining >= min_samples:
                chunks.append(
                    AudioChunk(
                        waveform=np.ascontiguousarray(waveform[start:total], dtype=np.float32),
                        start_s=start / float(sample_rate),
                        end_s=total / float(sample_rate),
                    )
                )
            break

        window_end = start + max_samples
        window_start = max(start + min_samples, window_end - search_samples)
        # Ensure we do not strand a tiny <0.1s tail after the split point.
        if total - window_end < min_samples:
            window_end = max(window_start + frame_samples, total - min_samples)

        segment = waveform[window_start:window_end]
        n_frames = segment.size // frame_samples
        if n_frames > 0:
            trimmed = segment[: n_frames * frame_samples].reshape(n_frames, frame_samples)
            energies = np.mean(trimmed * trimmed, axis=1)
            best_idx = int(np.argmin(energies))
            split_pos = window_start + best_idx * frame_samples + (frame_samples // 2)
        else:
            split_pos = window_end

        split_pos = max(start + min_samples, min(split_pos, start + max_samples))
        chunks.append(
            AudioChunk(
                waveform=np.ascontiguousarray(waveform[start:split_pos], dtype=np.float32),
                start_s=start / float(sample_rate),
                end_s=split_pos / float(sample_rate),
            )
        )
        start = split_pos

    return chunks
