"""Unit tests for audio decoding, zeroization, WAV loading, and energy chunking."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from inkwisp_engine.audio import (
    AudioInputError,
    decode_pcm_bytes,
    is_digital_silence,
    read_wav_file,
    split_audio_chunks_energy,
    zeroize_array,
    zeroize_buffer,
)


def test_decode_s16le_mono_and_zeroize() -> None:
    samples = np.array([0, 16384, -16384, 32767, -32768], dtype="<i2")
    raw = bytearray(samples.tobytes())
    wf = decode_pcm_bytes(raw, pcm_format="s16le", sample_rate=16_000, channels=1)
    assert wf.dtype == np.float32
    assert wf.shape == (5,)
    assert np.isclose(wf[1], 0.5, atol=1e-4)
    assert np.isclose(wf[2], -0.5, atol=1e-4)

    zeroize_buffer(raw)
    assert all(b == 0 for b in raw)
    zeroize_array(wf)
    assert float(np.max(np.abs(wf))) == 0.0


def test_decode_f32le_stereo_and_resample() -> None:
    # 1 second of 8 kHz stereo -> 16 kHz mono
    t = np.linspace(0.0, 1.0, 8_000, endpoint=False, dtype=np.float32)
    ch0 = np.full_like(t, 0.4)
    ch1 = np.full_like(t, 0.2)
    interleaved = np.column_stack([ch0, ch1]).astype("<f4").tobytes()
    wf = decode_pcm_bytes(interleaved, pcm_format="f32le", sample_rate=8_000, channels=2)
    assert wf.shape == (16_000,)
    assert np.allclose(wf, 0.3, atol=1e-4)


def test_decode_rejects_misaligned_and_invalid_format() -> None:
    with pytest.raises(AudioInputError) as exc1:
        decode_pcm_bytes(b"\x00\x01\x02", pcm_format="s16le", channels=1)
    assert exc1.value.error_code == "INVALID_REQUEST"

    with pytest.raises(AudioInputError) as exc2:
        decode_pcm_bytes(b"\x00\x00", pcm_format="u8", channels=1)
    assert exc2.value.error_code == "INVALID_REQUEST"


def test_energy_chunking_splits_at_quiet_window() -> None:
    sr = 16_000
    # 45 seconds of speech-like tone with a quiet pause around 32.0s-32.6s
    rng = np.random.default_rng(42)
    wf = (rng.standard_normal(45 * sr) * 0.2).astype(np.float32)
    wf[int(32.0 * sr) : int(32.6 * sr)] = 0.0

    chunks = split_audio_chunks_energy(wf, sample_rate=sr, max_chunk_s=35.0, search_window_s=5.0)
    assert len(chunks) == 2
    assert 31.9 <= chunks[0].end_s <= 32.7
    assert chunks[0].end_s == pytest.approx(chunks[1].start_s)
    assert chunks[1].end_s == pytest.approx(45.0)
    for ch in chunks:
        assert 0.1 <= (ch.end_s - ch.start_s) <= 35.0


def test_read_wav_file_roundtrip(tmp_path: Path) -> None:
    wav_path = tmp_path / "tone.wav"
    sr = 16_000
    tone = (np.sin(2 * np.pi * 440.0 * np.arange(sr) / sr) * 16000).astype("<i2")
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(tone.tobytes())

    decoded, out_sr = read_wav_file(wav_path)
    assert out_sr == 16_000
    assert decoded.shape == (sr,)
    assert not is_digital_silence(decoded)
    assert is_digital_silence(np.zeros(1600, dtype=np.float32))
