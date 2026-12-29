"""Unit tests for pinned model manifest loading and SHA-256 verification."""

from __future__ import annotations

from pathlib import Path

import pytest

from inkwisp_engine.manifest import (
    ChecksumMismatchError,
    ModelNotInstalledError,
    get_model_spec,
    verify_model_files,
)


def test_manifest_has_pinned_cohere_nano_spec() -> None:
    spec = get_model_spec("cohere-transcribe-2.0-nano")
    assert spec.repo_id == "istupakov/cohere-transcribe-2.0-nano-onnx"
    assert spec.base_model_id == "CohereLabs/cohere-transcribe-2.0-nano"
    assert len(spec.revision) == 40
    assert spec.license == "Apache-2.0"
    assert len(spec.languages) == 14
    assert "en" in spec.languages
    assert set(spec.quantizations) == {"int8", "fp16", "fp32"}


def test_verify_detects_missing_files(tmp_path: Path) -> None:
    with pytest.raises(ModelNotInstalledError) as exc:
        verify_model_files(quantization="int8", models_dir=tmp_path)
    assert exc.value.error_code == "MODEL_NOT_INSTALLED"


def test_verify_detects_tampered_file(tmp_path: Path) -> None:
    spec = get_model_spec("cohere-transcribe-2.0-nano")
    model_dir = spec.model_dir(tmp_path)
    model_dir.mkdir(parents=True, exist_ok=True)
    for item in spec.required_files("int8"):
        # Write exact wrong byte length or zero bytes of matching size for config.json
        (model_dir / item.filename).write_bytes(b"tampered")

    with pytest.raises(ChecksumMismatchError) as exc:
        verify_model_files(quantization="int8", models_dir=tmp_path)
    assert exc.value.error_code == "CHECKSUM_MISMATCH"
