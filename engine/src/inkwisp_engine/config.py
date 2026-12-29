"""Configuration, XDG paths, and capability constants for Inkwisp ASR engine."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROTOCOL_VERSION = 1
DEFAULT_MODEL_KEY = "cohere-transcribe-2.0-nano"
DEFAULT_DEVICE = "cpu"
DEFAULT_QUANTIZATION = "int8"
DEFAULT_LANGUAGE = "en"
DEFAULT_MODE = "clean"
DEFAULT_SAMPLE_RATE = 16_000
MAX_PCM_BYTES = 64_000_000  # 64 MiB (~33 minutes of 16 kHz mono s16le)

SUPPORTED_LANGUAGES: tuple[str, ...] = (
    "ar",
    "de",
    "el",
    "en",
    "es",
    "fr",
    "it",
    "ja",
    "ko",
    "nl",
    "pl",
    "pt",
    "vi",
    "zh",
)
SUPPORTED_MODES: tuple[str, ...] = ("clean", "verbatim")
SUPPORTED_DEVICES: tuple[str, ...] = ("cpu", "cuda", "hybrid", "auto")
SUPPORTED_QUANTIZATIONS: tuple[str, ...] = ("int8", "fp16", "fp32")
SUPPORTED_PCM_FORMATS: tuple[str, ...] = ("s16le", "f32le")


def resolve_models_dir(override: str | Path | None = None) -> Path:
    """Resolve the per-user Inkwisp model cache directory following XDG conventions."""
    if override is not None and str(override).strip():
        return Path(override).expanduser().resolve()
    env_dir = os.environ.get("INKWISP_MODELS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return (base / "inkwisp" / "models").resolve()


def resolve_default_threads(override: int | None = None) -> int:
    """Choose a balanced default intra-op CPU thread count for always-ready local dictation."""
    if override is not None and override > 0:
        return int(override)
    env_val = os.environ.get("INKWISP_ENGINE_THREADS", "").strip()
    if env_val:
        try:
            parsed = int(env_val)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    logical = os.cpu_count() or 4
    # Empirically avoid saturating all SMT threads so desktop UI/audio capture stays responsive.
    physical_est = max(2, logical // 2)
    return min(6, physical_est)


def normalize_language(language: str | None) -> str | None:
    """Validate and normalize a language argument. Returns None for automatic detection."""
    if language is None:
        return None
    cleaned = str(language).strip().lower()
    if not cleaned or cleaned == "auto":
        return None
    if cleaned not in SUPPORTED_LANGUAGES:
        supported = ", ".join((*SUPPORTED_LANGUAGES, "auto"))
        raise ValueError(f"Unsupported language '{language}'. Supported: {supported}.")
    return cleaned


def normalize_mode(mode: str | None = None, *, verbatim: bool | None = None) -> str:
    """Validate and normalize transcript formatting mode ('clean' default or 'verbatim')."""
    if mode is not None:
        cleaned = str(mode).strip().lower()
        if cleaned not in SUPPORTED_MODES:
            raise ValueError(f"Unsupported mode '{mode}'. Supported: clean, verbatim.")
        return cleaned
    if verbatim is not None:
        return "verbatim" if bool(verbatim) else "clean"
    return DEFAULT_MODE


@dataclass(frozen=True)
class EngineConfig:
    """Immutable configuration snapshot for InkwispEngine."""

    model_key: str = DEFAULT_MODEL_KEY
    device: str = DEFAULT_DEVICE
    quantization: str = DEFAULT_QUANTIZATION
    language: str | None = DEFAULT_LANGUAGE
    mode: str = DEFAULT_MODE
    threads: int = 0
    models_dir: Path | None = None

    def resolved(self) -> EngineConfig:
        device = self.device.strip().lower()
        if device == "cuda-cpu":
            device = "hybrid"
        if device not in SUPPORTED_DEVICES:
            raise ValueError(
                f"Unsupported device '{self.device}'. Supported: cpu, cuda, hybrid, auto."
            )
        quantization = self.quantization.strip().lower()
        if quantization not in SUPPORTED_QUANTIZATIONS:
            raise ValueError(
                f"Unsupported quantization '{self.quantization}'. Supported: int8, fp16, fp32."
            )
        language = normalize_language(self.language)
        mode = normalize_mode(self.mode)
        threads = resolve_default_threads(self.threads if self.threads > 0 else None)
        models_dir = resolve_models_dir(self.models_dir)
        return EngineConfig(
            model_key=self.model_key,
            device=device,
            quantization=quantization,
            language=language,
            mode=mode,
            threads=threads,
            models_dir=models_dir,
        )
