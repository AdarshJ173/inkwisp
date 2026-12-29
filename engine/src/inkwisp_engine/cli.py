"""Command-line interface for Inkwisp local ASR engine (`inkwisp-engine`)."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from inkwisp_engine.audio import AudioInputError, read_wav_file, zeroize_array
from inkwisp_engine.backend import EngineError, InkwispEngine, _import_ort
from inkwisp_engine.config import (
    DEFAULT_DEVICE,
    DEFAULT_LANGUAGE,
    DEFAULT_MODE,
    DEFAULT_MODEL_KEY,
    DEFAULT_QUANTIZATION,
    SUPPORTED_DEVICES,
    SUPPORTED_LANGUAGES,
    SUPPORTED_MODES,
    SUPPORTED_QUANTIZATIONS,
    EngineConfig,
    resolve_default_threads,
    resolve_models_dir,
)
from inkwisp_engine.manifest import (
    ManifestError,
    download_model_files,
    get_model_spec,
    verify_model_files,
)
from inkwisp_engine.worker import serve_stdio


def _add_common_model_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=DEFAULT_MODEL_KEY, help="Model key from manifest.json")
    parser.add_argument(
        "--device",
        default=DEFAULT_DEVICE,
        choices=SUPPORTED_DEVICES,
        help="Execution device (default: cpu)",
    )
    parser.add_argument(
        "--quantization",
        default=DEFAULT_QUANTIZATION,
        choices=SUPPORTED_QUANTIZATIONS,
        help="ONNX model quantization variant (default: int8)",
    )
    parser.add_argument(
        "--language",
        default=DEFAULT_LANGUAGE,
        help="ISO language code or 'auto' (default: en)",
    )
    parser.add_argument(
        "--mode",
        default=DEFAULT_MODE,
        choices=SUPPORTED_MODES,
        help="Transcript formatting mode: clean (default) or verbatim",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=0,
        help="CPU intra-op thread count override (0 = auto-tuned default)",
    )
    parser.add_argument(
        "--models-dir",
        default=None,
        help="Override model cache root (default: $INKWISP_MODELS_DIR or XDG_CACHE_HOME/inkwisp/models)",
    )


def _build_config(args: argparse.Namespace) -> EngineConfig:
    return EngineConfig(
        model_key=args.model,
        device=args.device,
        quantization=args.quantization,
        language=args.language,
        mode=args.mode,
        threads=args.threads,
        models_dir=Path(args.models_dir) if args.models_dir else None,
    ).resolved()


def _cmd_serve(args: argparse.Namespace) -> int:
    if not args.stdio:
        print("Only --stdio transport is supported (no external sockets).", file=sys.stderr)
        return 2
    config = _build_config(args)
    return serve_stdio(config, allow_file_input=bool(args.allow_file_input))


def _cmd_transcribe(args: argparse.Namespace) -> int:
    config = _build_config(args)
    engine = InkwispEngine(config)
    waveform = None
    try:
        engine.load(warmup=False)
        waveform, sr = read_wav_file(args.wav_path)
        result = engine.transcribe_waveform(
            waveform,
            sample_rate=sr,
            language=args.language,
            mode=args.mode,
            timestamps=bool(args.timestamps),
        )
        if args.json:
            payload: dict[str, Any] = {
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
                "load_ms": engine.load_ms,
                "rss_mb": result.rss_mb,
                "segments": result.segments,
            }
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(result.text)
        return 0
    except (EngineError, AudioInputError, ManifestError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error_code": exc.error_code, "error": str(exc)}))
        else:
            print(f"Error [{exc.error_code}]: {exc}", file=sys.stderr)
        return 1
    finally:
        zeroize_array(waveform)
        engine.unload()


def _cmd_download(args: argparse.Namespace) -> int:
    try:
        target = download_model_files(
            model_key=args.model,
            quantization=args.quantization,
            models_dir=args.models_dir,
            force=bool(args.force),
        )
        spec = get_model_spec(args.model)
        payload = {
            "ok": True,
            "model_key": spec.key,
            "repo_id": spec.repo_id,
            "revision": spec.revision,
            "quantization": args.quantization,
            "path": str(target),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"Verified and installed {spec.repo_id}@{spec.revision} ({args.quantization}) in {target}")
        return 0
    except ManifestError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error_code": exc.error_code, "error": str(exc)}))
        else:
            print(f"Error [{exc.error_code}]: {exc}", file=sys.stderr)
        return 1


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        target = verify_model_files(
            model_key=args.model,
            quantization=args.quantization,
            models_dir=args.models_dir,
        )
        if args.json:
            print(json.dumps({"ok": True, "path": str(target), "quantization": args.quantization}))
        else:
            print(f"OK: verified SHA-256 checksums for {args.model} ({args.quantization}) at {target}")
        return 0
    except ManifestError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error_code": exc.error_code, "error": str(exc)}))
        else:
            print(f"Verification failed [{exc.error_code}]: {exc}", file=sys.stderr)
        return 1


def _cmd_info(args: argparse.Namespace) -> int:
    ort = _import_ort()
    spec = get_model_spec(args.model)
    models_dir = resolve_models_dir(args.models_dir)
    installed: dict[str, bool] = {}
    for q in sorted(spec.quantizations):
        try:
            verify_model_files(model_key=spec.key, quantization=q, models_dir=models_dir)
            installed[q] = True
        except ManifestError:
            installed[q] = False

    payload = {
        "model_key": spec.key,
        "display_name": spec.display_name,
        "repo_id": spec.repo_id,
        "repo_url": spec.repo_url,
        "revision": spec.revision,
        "base_model_id": spec.base_model_id,
        "base_model_url": spec.base_model_url,
        "license": spec.license,
        "models_dir": str(models_dir),
        "default_threads": resolve_default_threads(),
        "onnxruntime_version": ort.__version__,
        "available_providers": list(ort.get_available_providers()),
        "installed_quantizations": installed,
        "supported_languages": list(SUPPORTED_LANGUAGES),
        "supported_modes": list(SUPPORTED_MODES),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_bench(args: argparse.Namespace) -> int:
    config = _build_config(args)
    engine = InkwispEngine(config)
    waveform = None
    try:
        ready = engine.load(warmup=True)
        waveform, sr = read_wav_file(args.wav_path)
        times_ms: list[float] = []
        last_res = None
        for _ in range(max(1, args.runs)):
            last_res = engine.transcribe_waveform(
                waveform,
                sample_rate=sr,
                language=args.language,
                mode=args.mode,
            )
            times_ms.append(last_res.infer_ms)

        assert last_res is not None
        median_ms = statistics.median(times_ms)
        min_ms = min(times_ms)
        max_ms = max(times_ms)
        payload = {
            "ok": True,
            "device": ready["device"],
            "provider": ready["provider"],
            "quantization": ready["quantization"],
            "threads": ready["threads"],
            "load_ms": ready["load_ms"],
            "warmup_ms": ready["warmup_ms"],
            "audio_s": last_res.audio_s,
            "runs": len(times_ms),
            "times_ms": times_ms,
            "median_ms": round(median_ms, 2),
            "min_ms": round(min_ms, 2),
            "max_ms": round(max_ms, 2),
            "median_rtf": round((median_ms / 1000.0) / last_res.audio_s, 4) if last_res.audio_s > 0 else 0.0,
            "rss_mb": last_res.rss_mb,
            "text": last_res.text,
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except (EngineError, AudioInputError, ManifestError) as exc:
        print(json.dumps({"ok": False, "error_code": exc.error_code, "error": str(exc)}))
        return 1
    finally:
        zeroize_array(waveform)
        engine.unload()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inkwisp-engine",
        description="Inkwisp local offline ONNX ASR engine and persistent stdio worker.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run persistent stdin/stdout NDJSON+PCM worker")
    p_serve.add_argument("--stdio", action="store_true", required=True, help="Use stdin/stdout IPC")
    p_serve.add_argument(
        "--allow-file-input",
        action="store_true",
        help="Allow wav_path/audio_path requests (benchmarking/testing only)",
    )
    _add_common_model_args(p_serve)
    p_serve.set_defaults(func=_cmd_serve)

    p_tr = sub.add_parser("transcribe", help="Transcribe a WAV file offline")
    p_tr.add_argument("wav_path", help="Path to uncompressed PCM WAV file")
    p_tr.add_argument("--timestamps", action="store_true", help="Include token/word timestamps")
    p_tr.add_argument("--json", action="store_true", help="Emit JSON output")
    _add_common_model_args(p_tr)
    p_tr.set_defaults(func=_cmd_transcribe)

    p_dl = sub.add_parser("download", help="Download and verify pinned ONNX model weights")
    p_dl.add_argument("--model", default=DEFAULT_MODEL_KEY)
    p_dl.add_argument(
        "--quantization",
        default=DEFAULT_QUANTIZATION,
        choices=(*SUPPORTED_QUANTIZATIONS, "all"),
    )
    p_dl.add_argument("--models-dir", default=None)
    p_dl.add_argument("--force", action="store_true", help="Re-download even if verified")
    p_dl.add_argument("--json", action="store_true")
    p_dl.set_defaults(func=_cmd_download)

    p_ver = sub.add_parser("verify", help="Verify SHA-256 checksums of cached model weights")
    p_ver.add_argument("--model", default=DEFAULT_MODEL_KEY)
    p_ver.add_argument("--quantization", default=DEFAULT_QUANTIZATION, choices=SUPPORTED_QUANTIZATIONS)
    p_ver.add_argument("--models-dir", default=None)
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    p_info = sub.add_parser("info", help="Display engine, providers, and model installation info")
    p_info.add_argument("--model", default=DEFAULT_MODEL_KEY)
    p_info.add_argument("--models-dir", default=None)
    p_info.add_argument("--json", action="store_true")
    p_info.set_defaults(func=_cmd_info)

    p_bench = sub.add_parser("bench", help="Benchmark warm inference latency on a local WAV file")
    p_bench.add_argument("wav_path", help="Path to uncompressed PCM WAV file")
    p_bench.add_argument("--runs", type=int, default=5, help="Number of warm runs (default: 5)")
    _add_common_model_args(p_bench)
    p_bench.set_defaults(func=_cmd_bench)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
