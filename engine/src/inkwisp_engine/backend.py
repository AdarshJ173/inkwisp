"""Offline ONNX Runtime + onnx-asr backend for Cohere Transcribe 2.0 Nano."""

from __future__ import annotations

import gc
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from inkwisp_engine.audio import (
    MIN_AUDIO_S,
    AudioInputError,
    is_digital_silence,
    split_audio_chunks_energy,
    zeroize_array,
)
from inkwisp_engine.config import (
    DEFAULT_SAMPLE_RATE,
    SUPPORTED_PCM_FORMATS,
    EngineConfig,
    normalize_language,
    normalize_mode,
)
from inkwisp_engine.manifest import ManifestError, ModelSpec, get_model_spec, verify_model_files


class EngineError(RuntimeError):
    """Structured engine error with a stable protocol error_code."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class CancelledError(EngineError):
    """Raised when an in-flight transcription request is cooperatively cancelled."""

    def __init__(self) -> None:
        super().__init__("CANCELLED", "cancelled")


@dataclass(frozen=True)
class TranscribeResult:
    text: str
    language: str
    mode: str
    audio_s: float
    infer_ms: float
    rtf: float
    chunks: int
    device: str
    provider: str
    quantization: str
    rss_mb: float
    segments: list[dict[str, Any]] = field(default_factory=list)


def get_process_rss_mb() -> float:
    """Read current process resident memory in MiB from /proc/self/status."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 2)
    except OSError:
        pass
    return 0.0


def _import_ort() -> Any:
    """Import onnxruntime with telemetry and Hub networking strictly disabled."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    import onnxruntime as ort

    if hasattr(ort, "disable_telemetry_events"):
        ort.disable_telemetry_events()
    if hasattr(ort, "set_default_logger_severity"):
        ort.set_default_logger_severity(3)
    return ort


class InkwispEngine:
    """Persistent, strictly offline local ONNX ASR engine."""

    def __init__(self, config: EngineConfig | None = None) -> None:
        self._config: EngineConfig = (config or EngineConfig()).resolved()
        self._spec: ModelSpec = get_model_spec(self._config.model_key)
        self._model: Any = None
        self._ts_model: Any = None
        self._active_device: str = self._config.device
        self._active_provider: str = ""
        self._encoder_provider: str = ""
        self._decoder_provider: str = ""
        self._load_ms: float = 0.0
        self._warmup_ms: float = 0.0
        self._requests_served: int = 0

    @property
    def config(self) -> EngineConfig:
        return self._config

    @property
    def spec(self) -> ModelSpec:
        return self._spec

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def active_device(self) -> str:
        return self._active_device

    @property
    def active_provider(self) -> str:
        return self._active_provider

    @property
    def encoder_provider(self) -> str:
        return self._encoder_provider

    @property
    def decoder_provider(self) -> str:
        return self._decoder_provider

    @property
    def load_ms(self) -> float:
        return self._load_ms

    @property
    def warmup_ms(self) -> float:
        return self._warmup_ms

    @property
    def requests_served(self) -> int:
        return self._requests_served

    def capabilities(self) -> dict[str, Any]:
        return {
            "sample_rate": self._spec.sample_rate,
            "channels": self._spec.channels,
            "pcm_formats": list(SUPPORTED_PCM_FORMATS),
            "preferred_max_segment_s": self._spec.preferred_max_segment_s,
            "hard_max_segment_s": self._spec.hard_max_segment_s,
            "min_audio_s": self._spec.min_audio_s,
            "recommended_overlap_s": 0.0,
            "supports_streaming": False,
            "supports_timestamps": True,
            "modes": list(self._spec.modes),
            "languages": list(self._spec.languages),
            "auto_language": self._spec.auto_language,
        }

    def load(self, *, warmup: bool = True) -> dict[str, Any]:
        """Verify model SHA-256 hashes, load ONNX Runtime sessions offline, and optionally warm up."""
        self.unload()
        ort = _import_ort()
        import onnx_asr

        try:
            model_dir = verify_model_files(
                model_key=self._config.model_key,
                quantization=self._config.quantization,
                models_dir=self._config.models_dir,
            )
        except ManifestError as exc:
            raise EngineError(exc.error_code, str(exc)) from exc

        available_providers = list(ort.get_available_providers())
        req_device = self._config.device

        cuda_provider_opts: dict[str, Any] = {
            "device_id": 0,
            "arena_extend_strategy": "kSameAsRequested",
            "cudnn_conv_algo_search": "HEURISTIC",
        }

        def _make_sess_options(num_threads: int) -> Any:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = num_threads
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.log_severity_level = 3
            return opts

        cpu_sess_options = _make_sess_options(self._config.threads)
        preproc_sess_options = _make_sess_options(min(4, self._config.threads))

        # Keep lightweight audio DSP/mel preprocessing and resampling strictly on CPU
        # so capture/preprocessing never contends with or copies tiny buffers to GPU.
        cpu_preproc_cfg = {
            "sess_options": preproc_sess_options,
            "providers": ["CPUExecutionProvider"],
            "use_numpy_preprocessors": True,
        }
        cpu_resampler_cfg = {
            "sess_options": preproc_sess_options,
            "providers": ["CPUExecutionProvider"],
        }

        asr_config: dict[str, Any] | None = None
        decoder_config: dict[str, Any] | None = None
        providers: list[Any]

        if req_device == "cpu":
            providers = ["CPUExecutionProvider"]
            resolved_device = "cpu"
        elif req_device == "cuda":
            if "CUDAExecutionProvider" not in available_providers:
                raise EngineError(
                    "BACKEND_ERROR",
                    "CUDAExecutionProvider is not available in the installed onnxruntime package.",
                )
            cuda_sess_options = _make_sess_options(min(4, self._config.threads))
            providers = [("CUDAExecutionProvider", cuda_provider_opts), "CPUExecutionProvider"]
            asr_config = {"sess_options": cuda_sess_options, "providers": providers}
            decoder_config = {"sess_options": cuda_sess_options, "providers": providers}
            resolved_device = "cuda"
        elif req_device == "hybrid":
            if "CUDAExecutionProvider" not in available_providers:
                raise EngineError(
                    "BACKEND_ERROR",
                    "CUDAExecutionProvider is not available for hybrid (GPU encoder + CPU decoder) mode.",
                )
            cuda_sess_options = _make_sess_options(min(4, self._config.threads))
            providers = [("CUDAExecutionProvider", cuda_provider_opts), "CPUExecutionProvider"]
            asr_config = {"sess_options": cuda_sess_options, "providers": providers}
            decoder_config = {
                "sess_options": cpu_sess_options,
                "providers": ["CPUExecutionProvider"],
            }
            resolved_device = "hybrid"
        else:  # auto
            if "CUDAExecutionProvider" in available_providers:
                cuda_sess_options = _make_sess_options(min(4, self._config.threads))
                providers = [("CUDAExecutionProvider", cuda_provider_opts), "CPUExecutionProvider"]
                asr_config = {"sess_options": cuda_sess_options, "providers": providers}
                decoder_config = {"sess_options": cuda_sess_options, "providers": providers}
                resolved_device = "cuda"
            else:
                providers = ["CPUExecutionProvider"]
                resolved_device = "cpu"

        onnx_quant = self._spec.onnx_asr_quantization(self._config.quantization)

        t0 = time.perf_counter()
        try:
            model = onnx_asr.load_model(
                self._spec.onnx_asr_model_type,
                path=model_dir,
                quantization=onnx_quant,
                sess_options=cpu_sess_options,
                providers=providers,
                asr_config=asr_config,
                decoder_config=decoder_config,
                preprocessor_config=cpu_preproc_cfg,
                resampler_config=cpu_resampler_cfg,
            )
        except Exception as exc:
            raise EngineError("BACKEND_ERROR", f"Failed to initialize ONNX ASR backend: {exc}") from exc

        load_ms = (time.perf_counter() - t0) * 1000.0

        # Inspect actual active providers on BOTH encoder and decoder sessions to prevent silent fallback.
        asr_obj = getattr(model, "asr", None)
        enc_sess = getattr(asr_obj, "_encoder", None)
        dec_sess = getattr(asr_obj, "_decoder", None)
        enc_provs = list(enc_sess.get_providers()) if enc_sess is not None and hasattr(enc_sess, "get_providers") else []
        dec_provs = list(dec_sess.get_providers()) if dec_sess is not None and hasattr(dec_sess, "get_providers") else []

        encoder_provider = str(enc_provs[0]) if enc_provs else "CPUExecutionProvider"
        decoder_provider = str(dec_provs[0]) if dec_provs else encoder_provider

        if req_device == "cuda" and (
            encoder_provider != "CUDAExecutionProvider" or decoder_provider != "CUDAExecutionProvider"
        ):
            del model
            gc.collect()
            raise EngineError(
                "BACKEND_ERROR",
                f"Requested CUDA execution but active providers were encoder={encoder_provider}, "
                f"decoder={decoder_provider}.",
            )
        if req_device == "hybrid" and (
            encoder_provider != "CUDAExecutionProvider" or decoder_provider != "CPUExecutionProvider"
        ):
            del model
            gc.collect()
            raise EngineError(
                "BACKEND_ERROR",
                f"Requested hybrid (CUDA encoder + CPU decoder) but active providers were "
                f"encoder={encoder_provider}, decoder={decoder_provider}.",
            )

        if encoder_provider == decoder_provider:
            active_provider = encoder_provider
        else:
            active_provider = f"{encoder_provider}+{decoder_provider}"

        self._model = model
        self._ts_model = None
        self._encoder_provider = encoder_provider
        self._decoder_provider = decoder_provider
        self._active_provider = active_provider
        if encoder_provider == "CUDAExecutionProvider" and decoder_provider == "CUDAExecutionProvider":
            self._active_device = "cuda"
        elif encoder_provider == "CUDAExecutionProvider" and decoder_provider == "CPUExecutionProvider":
            self._active_device = "hybrid"
        else:
            self._active_device = resolved_device
        self._load_ms = round(load_ms, 2)

        warmup_ms = 0.0
        if warmup:
            tw = time.perf_counter()
            # On CUDA/hybrid, run a short + typical-length warmup so cuDNN kernels and
            # BFC VRAM arena slabs are ready before the very first dictation utterance.
            warmup_lens = (
                (int(0.5 * DEFAULT_SAMPLE_RATE), int(2.5 * DEFAULT_SAMPLE_RATE))
                if self._encoder_provider == "CUDAExecutionProvider"
                else (int(0.25 * DEFAULT_SAMPLE_RATE),)
            )
            try:
                for n_samples in warmup_lens:
                    dummy = np.zeros(n_samples, dtype=np.float32)
                    try:
                        self._model.recognize(
                            dummy,
                            sample_rate=DEFAULT_SAMPLE_RATE,
                            language=self._config.language or "en",
                            verbatim=False,
                        )
                    finally:
                        zeroize_array(dummy)
            except Exception as exc:
                self.unload()
                raise EngineError("BACKEND_ERROR", f"Engine warmup failed: {exc}") from exc
            warmup_ms = (time.perf_counter() - tw) * 1000.0

        self._warmup_ms = round(warmup_ms, 2)
        return self.ready_payload()

    def unload(self) -> None:
        """Release ONNX sessions and reclaim host/device memory."""
        self._ts_model = None
        self._model = None
        gc.collect()

    def ready_payload(self) -> dict[str, Any]:
        return {
            "event": "ready",
            "ok": True,
            "protocol_version": 1,
            "model_id": self._spec.repo_id,
            "base_model_id": self._spec.base_model_id,
            "model_revision": self._spec.revision,
            "device": self._active_device,
            "provider": self._active_provider,
            "encoder_provider": self._encoder_provider,
            "decoder_provider": self._decoder_provider,
            "quantization": self._config.quantization,
            "threads": self._config.threads,
            "load_ms": self._load_ms,
            "warmup_ms": self._warmup_ms,
            "rss_mb": get_process_rss_mb(),
            "capabilities": self.capabilities(),
        }

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "ready": self.is_loaded,
            "model_id": self._spec.repo_id,
            "model_revision": self._spec.revision,
            "device": self._active_device,
            "provider": self._active_provider,
            "encoder_provider": self._encoder_provider,
            "decoder_provider": self._decoder_provider,
            "quantization": self._config.quantization,
            "rss_mb": get_process_rss_mb(),
            "requests_served": self._requests_served,
        }

    def update_config(
        self,
        *,
        device: str | None = None,
        quantization: str | None = None,
        language: str | None = "__UNCHANGED__",
        mode: str | None = None,
        threads: int | None = None,
        model_key: str | None = None,
    ) -> bool:
        """Update defaults; reload sessions only if backend/model parameters changed."""
        old = self._config
        new_lang = old.language if language == "__UNCHANGED__" else language
        try:
            updated = EngineConfig(
                model_key=model_key or old.model_key,
                device=device or old.device,
                quantization=quantization or old.quantization,
                language=new_lang,
                mode=mode or old.mode,
                threads=threads if threads is not None else old.threads,
                models_dir=old.models_dir,
            ).resolved()
        except ValueError as exc:
            msg = str(exc)
            code = "UNSUPPORTED_LANGUAGE" if "language" in msg.lower() else (
                "UNSUPPORTED_MODE" if "mode" in msg.lower() else "INVALID_REQUEST"
            )
            raise EngineError(code, msg) from exc

        needs_reload = (
            not self.is_loaded
            or updated.model_key != old.model_key
            or updated.device != old.device
            or updated.quantization != old.quantization
            or updated.threads != old.threads
        )
        self._config = updated
        self._spec = get_model_spec(updated.model_key)
        if needs_reload:
            self.load(warmup=True)
            return True
        return False

    def transcribe_waveform(
        self,
        waveform: npt.NDArray[np.float32],
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        language: str | None = "__DEFAULT__",
        mode: str | None = None,
        verbatim: bool | None = None,
        timestamps: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> TranscribeResult:
        """Transcribe a mono float32 waveform strictly offline."""
        if not self.is_loaded:
            self.load(warmup=False)

        try:
            if language == "__DEFAULT__":
                eff_lang = self._config.language
            else:
                eff_lang = normalize_language(language)
        except ValueError as exc:
            raise EngineError("UNSUPPORTED_LANGUAGE", str(exc)) from exc

        try:
            if mode is None and verbatim is None:
                eff_mode = self._config.mode
            else:
                eff_mode = normalize_mode(mode, verbatim=verbatim)
        except ValueError as exc:
            raise EngineError("UNSUPPORTED_MODE", str(exc)) from exc

        eff_verbatim = eff_mode == "verbatim"
        audio_s = round(float(waveform.size) / float(sample_rate), 4) if sample_rate > 0 else 0.0

        # Guard very short (<100 ms) or pure digital silence safely without error.
        if audio_s < MIN_AUDIO_S or is_digital_silence(waveform):
            self._requests_served += 1
            return TranscribeResult(
                text="",
                language=eff_lang or "auto",
                mode=eff_mode,
                audio_s=audio_s,
                infer_ms=0.0,
                rtf=0.0,
                chunks=0,
                device=self._active_device,
                provider=self._active_provider,
                quantization=self._config.quantization,
                rss_mb=get_process_rss_mb(),
                segments=[],
            )

        chunks = split_audio_chunks_energy(
            waveform,
            sample_rate=sample_rate,
            max_chunk_s=self._spec.hard_max_segment_s,
        )

        texts: list[str] = []
        segments: list[dict[str, Any]] = []
        t0 = time.perf_counter()

        try:
            adapter = self._model
            if timestamps:
                if self._ts_model is None:
                    self._ts_model = self._model.with_timestamps()
                adapter = self._ts_model

            for chunk in chunks:
                if cancel_check is not None and cancel_check():
                    raise CancelledError()
                try:
                    raw_out = adapter.recognize(
                        chunk.waveform,
                        sample_rate=sample_rate,
                        language=eff_lang,
                        verbatim=eff_verbatim,
                    )
                except CancelledError:
                    raise
                except Exception as exc:
                    raise EngineError("INFERENCE_ERROR", f"ASR inference failed: {exc}") from exc

                if timestamps:
                    piece_text = str(getattr(raw_out, "text", "")).strip()
                    if piece_text:
                        texts.append(piece_text)
                    toks = getattr(raw_out, "tokens", None) or []
                    starts = getattr(raw_out, "timestamps", None) or []
                    ends = getattr(raw_out, "end_timestamps", None) or []
                    for idx, tok in enumerate(toks):
                        st = float(starts[idx]) + chunk.start_s if idx < len(starts) else chunk.start_s
                        en = float(ends[idx]) + chunk.start_s if idx < len(ends) else chunk.end_s
                        segments.append(
                            {
                                "text": str(tok),
                                "start_s": round(st, 3),
                                "end_s": round(en, 3),
                            }
                        )
                else:
                    piece_text = str(raw_out).strip()
                    if piece_text:
                        texts.append(piece_text)

                if cancel_check is not None and cancel_check():
                    raise CancelledError()
        finally:
            for chunk in chunks:
                if chunk.waveform is not waveform:
                    zeroize_array(chunk.waveform)

        infer_ms = (time.perf_counter() - t0) * 1000.0
        rtf = (infer_ms / 1000.0) / audio_s if audio_s > 0 else 0.0
        self._requests_served += 1

        return TranscribeResult(
            text=" ".join(texts).strip(),
            language=eff_lang or "auto",
            mode=eff_mode,
            audio_s=audio_s,
            infer_ms=round(infer_ms, 2),
            rtf=round(rtf, 4),
            chunks=len(chunks),
            device=self._active_device,
            provider=self._active_provider,
            quantization=self._config.quantization,
            rss_mb=get_process_rss_mb(),
            segments=segments,
        )
