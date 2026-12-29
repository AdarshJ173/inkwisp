"""Inkwisp local offline ONNX ASR inference engine."""

from inkwisp_engine.backend import EngineError, InkwispEngine, TranscribeResult
from inkwisp_engine.config import (
    DEFAULT_DEVICE,
    DEFAULT_LANGUAGE,
    DEFAULT_MODE,
    DEFAULT_MODEL_KEY,
    DEFAULT_QUANTIZATION,
    PROTOCOL_VERSION,
    SUPPORTED_LANGUAGES,
    SUPPORTED_MODES,
    EngineConfig,
    resolve_models_dir,
)

__all__ = [
    "DEFAULT_DEVICE",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MODE",
    "DEFAULT_MODEL_KEY",
    "DEFAULT_QUANTIZATION",
    "PROTOCOL_VERSION",
    "SUPPORTED_LANGUAGES",
    "SUPPORTED_MODES",
    "EngineConfig",
    "EngineError",
    "InkwispEngine",
    "TranscribeResult",
    "resolve_models_dir",
]
