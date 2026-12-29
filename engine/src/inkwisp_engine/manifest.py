"""Pinned model manifest loading, SHA-256 verification, and offline-safe download."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from inkwisp_engine.config import DEFAULT_MODEL_KEY, resolve_models_dir

HASH_CHUNK_BYTES = 8 * 1024 * 1024


class ManifestError(RuntimeError):
    """Base error for manifest / model cache operations."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class ModelNotInstalledError(ManifestError):
    """Raised when required pinned model files are missing from the local cache."""

    def __init__(self, message: str) -> None:
        super().__init__("MODEL_NOT_INSTALLED", message)


class ChecksumMismatchError(ManifestError):
    """Raised when a local model file does not match its pinned SHA-256 checksum."""

    def __init__(self, message: str) -> None:
        super().__init__("CHECKSUM_MISMATCH", message)


@dataclass(frozen=True)
class ModelFileSpec:
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    key: str
    display_name: str
    onnx_asr_model_type: str
    repo_id: str
    repo_url: str
    revision: str
    base_model_id: str
    base_model_url: str
    base_model_revision: str
    license: str
    cache_subdir: str
    sample_rate: int
    channels: int
    preferred_max_segment_s: float
    hard_max_segment_s: float
    min_audio_s: float
    languages: tuple[str, ...]
    auto_language: bool
    modes: tuple[str, ...]
    common_files: tuple[ModelFileSpec, ...]
    quantizations: dict[str, dict[str, Any]]

    def required_files(self, quantization: str) -> tuple[ModelFileSpec, ...]:
        q_info = self.quantizations.get(quantization)
        if q_info is None:
            supported = ", ".join(sorted(self.quantizations))
            raise ManifestError(
                "INVALID_REQUEST",
                f"Unsupported quantization '{quantization}' for {self.key}. Supported: {supported}.",
            )
        q_files = tuple(
            ModelFileSpec(
                filename=item["filename"],
                size=int(item["size"]),
                sha256=str(item["sha256"]).lower(),
            )
            for item in q_info["files"]
        )
        return self.common_files + q_files

    def onnx_asr_quantization(self, quantization: str) -> str | None:
        q_info = self.quantizations.get(quantization)
        if q_info is None:
            raise ManifestError("INVALID_REQUEST", f"Unsupported quantization '{quantization}'.")
        val = q_info.get("onnx_asr_quantization")
        return str(val) if val is not None else None

    def model_dir(self, models_dir: str | Path | None = None) -> Path:
        root = resolve_models_dir(models_dir)
        return root / self.cache_subdir / self.revision


def _locate_manifest_path() -> Path:
    candidates = [
        Path(__file__).resolve().parent / "manifest.json",
        Path(__file__).resolve().parents[2] / "models" / "manifest.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("Could not locate Inkwisp engine model manifest.json")


def load_manifest() -> dict[str, Any]:
    path = _locate_manifest_path()
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_model_spec(model_key: str = DEFAULT_MODEL_KEY) -> ModelSpec:
    data = load_manifest()
    models = data.get("models", {})
    if model_key not in models:
        available = ", ".join(sorted(models))
        raise ManifestError(
            "INVALID_REQUEST",
            f"Unknown model '{model_key}'. Available: {available}.",
        )
    raw = models[model_key]
    common = tuple(
        ModelFileSpec(
            filename=item["filename"],
            size=int(item["size"]),
            sha256=str(item["sha256"]).lower(),
        )
        for item in raw["common_files"]
    )
    return ModelSpec(
        key=model_key,
        display_name=str(raw["display_name"]),
        onnx_asr_model_type=str(raw["onnx_asr_model_type"]),
        repo_id=str(raw["repo_id"]),
        repo_url=str(raw["repo_url"]),
        revision=str(raw["revision"]),
        base_model_id=str(raw["base_model_id"]),
        base_model_url=str(raw["base_model_url"]),
        base_model_revision=str(raw["base_model_revision"]),
        license=str(raw["license"]),
        cache_subdir=str(raw["cache_subdir"]),
        sample_rate=int(raw["sample_rate"]),
        channels=int(raw["channels"]),
        preferred_max_segment_s=float(raw["preferred_max_segment_s"]),
        hard_max_segment_s=float(raw["hard_max_segment_s"]),
        min_audio_s=float(raw["min_audio_s"]),
        languages=tuple(raw["languages"]),
        auto_language=bool(raw["auto_language"]),
        modes=tuple(raw["modes"]),
        common_files=common,
        quantizations=dict(raw["quantizations"]),
    )


def compute_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(HASH_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_model_files(
    *,
    model_key: str = DEFAULT_MODEL_KEY,
    quantization: str = "int8",
    models_dir: str | Path | None = None,
) -> Path:
    """Verify all required files for a model variant exist and match pinned SHA-256 hashes."""
    spec = get_model_spec(model_key)
    target_dir = spec.model_dir(models_dir)
    required = spec.required_files(quantization)

    missing: list[str] = []
    for item in required:
        file_path = target_dir / item.filename
        if not file_path.is_file():
            missing.append(item.filename)
    if missing:
        missing_str = ", ".join(missing)
        raise ModelNotInstalledError(
            f"Missing verified model files for {spec.key} ({quantization}): {missing_str}. "
            f"Run 'inkwisp-engine download --quantization {quantization}' to install."
        )

    for item in required:
        file_path = target_dir / item.filename
        actual_size = file_path.stat().st_size
        if actual_size != item.size:
            raise ChecksumMismatchError(
                f"Size mismatch for {item.filename}: expected {item.size} bytes, got {actual_size}."
            )
        actual_hash = compute_sha256(file_path)
        if actual_hash != item.sha256:
            raise ChecksumMismatchError(
                f"SHA-256 mismatch for {item.filename}: expected {item.sha256}, got {actual_hash}."
            )

    return target_dir


def download_model_files(
    *,
    model_key: str = DEFAULT_MODEL_KEY,
    quantization: str = "int8",
    models_dir: str | Path | None = None,
    force: bool = False,
) -> Path:
    """Download pinned model files from Hugging Face into the per-user XDG cache and verify hashes."""
    # Explicit download command must allow hub access even if caller exported HF_HUB_OFFLINE=1.
    prev_offline = os.environ.pop("HF_HUB_OFFLINE", None)
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    try:
        from huggingface_hub import hf_hub_download

        spec = get_model_spec(model_key)
        target_dir = spec.model_dir(models_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        quants = sorted(spec.quantizations) if quantization == "all" else [quantization]
        seen: set[str] = set()
        files_to_fetch: list[ModelFileSpec] = []
        for q in quants:
            for item in spec.required_files(q):
                if item.filename not in seen:
                    seen.add(item.filename)
                    files_to_fetch.append(item)

        for item in files_to_fetch:
            dest = target_dir / item.filename
            if not force and dest.is_file() and dest.stat().st_size == item.size:
                if compute_sha256(dest) == item.sha256:
                    continue

            downloaded = Path(
                hf_hub_download(
                    repo_id=spec.repo_id,
                    filename=item.filename,
                    revision=spec.revision,
                    local_dir=str(target_dir),
                    force_download=force,
                )
            )
            actual_size = downloaded.stat().st_size
            actual_hash = compute_sha256(downloaded)
            if actual_size != item.size or actual_hash != item.sha256:
                try:
                    downloaded.unlink(missing_ok=True)
                except OSError:
                    pass
                raise ChecksumMismatchError(
                    f"Downloaded file {item.filename} failed verification "
                    f"(size={actual_size}/{item.size}, sha256={actual_hash}/{item.sha256})."
                )

        return target_dir
    finally:
        if prev_offline is not None:
            os.environ["HF_HUB_OFFLINE"] = prev_offline
