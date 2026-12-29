#!/usr/bin/env python3
"""End-to-end protocol v1 and hardware-selection verification for inkwisp-native-engine."""

from __future__ import annotations

import base64
import json
import os
import pathlib
import struct
import subprocess
import sys
import wave


def default_binary() -> str:
    env_bin = os.environ.get("INKWISP_NATIVE_BINARY")
    if env_bin:
        return env_bin
    xdg_data = os.environ.get("XDG_DATA_HOME", os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.join(xdg_data, "inkwisp", "bin", "inkwisp-native-engine")


def default_corpus_dir() -> pathlib.Path:
    xdg_cache = os.environ.get("XDG_CACHE_HOME", os.path.join(os.path.expanduser("~"), ".cache"))
    return pathlib.Path(xdg_cache) / "inkwisp-bench" / "corpus"


def read_wav_s16le(path: pathlib.Path) -> tuple[bytes, int, int]:
    with wave.open(str(path), "rb") as wf:
        assert wf.getsampwidth() == 2, f"Expected 16-bit WAV: {path}"
        return wf.readframes(wf.getnframes()), wf.getframerate(), wf.getnchannels()


class WorkerClient:
    def __init__(self, bin_path: str, extra_args: list[str], *, expect_ready_ok: bool = True) -> None:
        env = os.environ.copy()
        env["HF_HUB_OFFLINE"] = "1"
        self.proc = subprocess.Popen(
            [bin_path, "serve", "--stdio", *extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert self.proc.stdin is not None and self.proc.stdout is not None
        raw = self.proc.stdout.readline()
        assert raw, f"Worker exited before ready; stderr={self.proc.stderr.read().decode(errors='replace')}"
        self.ready = json.loads(raw.decode("utf-8"))
        assert self.ready.get("event") == "ready", f"Unexpected startup frame: {self.ready}"
        if expect_ready_ok:
            assert self.ready.get("ok") is True, f"Worker failed startup: {self.ready}"

    def call(self, payload: dict, raw_pcm: bytes | None = None) -> dict:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.proc.stdin.write(line)
        if raw_pcm is not None:
            self.proc.stdin.write(raw_pcm)
        self.proc.stdin.flush()
        resp_line = self.proc.stdout.readline()
        assert resp_line, "Unexpected EOF waiting for worker response"
        return json.loads(resp_line.decode("utf-8"))

    def close(self) -> int:
        try:
            if self.proc.poll() is None:
                resp = self.call({"id": 9999, "op": "shutdown"})
                assert resp.get("ok") is True and resp.get("shutdown") is True
        finally:
            try:
                rc = self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                rc = self.proc.wait(timeout=5)
        return rc


def main() -> int:
    bin_path = default_binary()
    assert os.path.isfile(bin_path) and os.access(bin_path, os.X_OK), f"Binary not executable: {bin_path}"

    # 1. Inspect CLI (`--version`, `info --json`, `list-devices --json`)
    ver = subprocess.check_output([bin_path, "--version"], text=True).strip()
    assert "inkwisp-native-engine" in ver and "transcribe.cpp" in ver, ver

    info = json.loads(subprocess.check_output([bin_path, "info", "--json"], text=True))
    assert info["ok"] is True and info["backend"] == "native" and info["offline"] is True
    assert info["protocol_version"] == 1
    assert info["selected_quantization"] == "q8_0"

    devs = json.loads(subprocess.check_output([bin_path, "list-devices", "--json"], text=True))
    assert devs["ok"] is True and len(devs["devices"]) >= 1
    has_vk_dgpu = any(d["device"] == "vulkan:dgpu" for d in devs["devices"])
    has_vk_igpu = any(d["device"] == "vulkan:igpu" for d in devs["devices"])

    # 2. Fail-fast explicit GPU selector check (never silently falls back to CPU)
    bad_gpu = WorkerClient(bin_path, ["--device", "vulkan:name=NONEXISTENT_GPU_XYZ"], expect_ready_ok=False)
    assert bad_gpu.ready["ok"] is False
    assert bad_gpu.ready["error"]["code"] == "BACKEND_ERROR"
    assert bad_gpu.proc.wait(timeout=5) != 0

    # 3. Missing model file fails cleanly offline with MODEL_NOT_INSTALLED
    bad_models = WorkerClient(bin_path, ["--device", "cpu", "--models-dir", "/tmp/nonexistent-inkwisp-models-dir"], expect_ready_ok=False)
    assert bad_models.ready["ok"] is False
    assert bad_models.ready["error"]["code"] == "MODEL_NOT_INSTALLED"
    assert bad_models.proc.wait(timeout=5) != 0

    # 4. Main protocol v1 session on Vulkan dGPU (or auto fallback if no dGPU)
    start_dev = "vulkan:dgpu" if has_vk_dgpu else "auto"
    client = WorkerClient(
        bin_path,
        ["--device", start_dev, "--quantization", "int8", "--language", "en", "--mode", "clean"],
    )
    try:
        assert client.ready["backend"] == "native"
        assert client.ready["quantization"] == "q8_0"
        assert client.ready["offline"] is True
        if has_vk_dgpu:
            assert client.ready["device"] == "vulkan:dgpu"

        # 4a. health & ping
        h = client.call({"id": 1, "op": "health"})
        assert h["ok"] is True and h["loaded"] is True and h["backend"] == "native"
        p = client.call({"id": 2, "op": "ping"})
        assert p["ok"] is True and p["loaded"] is True

        # 4b. File input MUST be disabled by default
        f_dis = client.call({"id": 3, "op": "transcribe", "wav_path": "/dev/null"})
        assert f_dis["ok"] is False and f_dis["error"]["code"] == "FILE_INPUT_DISABLED"

        # 4c. Unknown op, unsupported language, unsupported mode
        u_op = client.call({"id": 4, "op": "bogus_op"})
        assert u_op["ok"] is False and u_op["error"]["code"] == "UNKNOWN_OP"

        bad_lang = client.call(
            {"id": 5, "op": "transcribe_pcm", "pcm_bytes": 3200, "language": "xx"},
            raw_pcm=b"\x00" * 3200,
        )
        assert bad_lang["ok"] is False and bad_lang["error"]["code"] == "UNSUPPORTED_LANGUAGE"

        bad_mode = client.call(
            {"id": 6, "op": "transcribe_pcm", "pcm_bytes": 3200, "mode": "poetic"},
            raw_pcm=b"\x00" * 3200,
        )
        assert bad_mode["ok"] is False and bad_mode["error"]["code"] == "UNSUPPORTED_MODE"

        # 4d. Short (<0.10 s) and digital silence guards return empty text cleanly
        short_pcm = struct.pack("<800h", *([1000] * 800))  # 0.05 s
        r_short = client.call(
            {"id": 7, "op": "transcribe_pcm", "pcm_bytes": len(short_pcm), "sample_rate": 16000, "channels": 1},
            raw_pcm=short_pcm,
        )
        assert r_short["ok"] is True and r_short["text"] == "" and r_short["chunks"] == 0

        silent_pcm = b"\x00" * (16000 * 2 * 2)  # 2.0 s exact digital silence
        r_sil = client.call(
            {"id": 8, "op": "transcribe_pcm", "pcm_bytes": len(silent_pcm), "sample_rate": 16000, "channels": 1},
            raw_pcm=silent_pcm,
        )
        assert r_sil["ok"] is True and r_sil["text"] == "" and r_sil["chunks"] == 0

        # 4e. Binary PCM s16le, f32le, and pcm_b64 on real speech clip (if benchmark corpus exists)
        corpus = default_corpus_dir()
        ls0 = corpus / "wav" / "ls_clean_00.wav"
        if ls0.is_file():
            pcm_s16, sr, ch = read_wav_s16le(ls0)
            r_bin = client.call(
                {
                    "id": 9,
                    "op": "transcribe_pcm",
                    "pcm_format": "s16le",
                    "sample_rate": sr,
                    "channels": ch,
                    "pcm_bytes": len(pcm_s16),
                    "language": "en",
                    "mode": "clean",
                    "timestamps": True,
                },
                raw_pcm=pcm_s16,
            )
            assert r_bin["ok"] is True, r_bin
            assert "concord returned to its place amidst the tents" in r_bin["text"].lower(), r_bin
            assert len(r_bin.get("segments", [])) >= 5, r_bin

            # Test pcm_b64 framing
            r_b64 = client.call(
                {
                    "id": 10,
                    "op": "transcribe_pcm",
                    "pcm_format": "s16le",
                    "sample_rate": sr,
                    "channels": ch,
                    "pcm_b64": base64.b64encode(pcm_s16).decode("ascii"),
                    "language": "en",
                    "mode": "verbatim",
                }
            )
            assert r_b64["ok"] is True and r_b64["mode"] == "verbatim"
            assert "concord returned to its place amidst the tents" in r_b64["text"].lower(), r_b64

            # Test f32le framing
            n_samp = len(pcm_s16) // 2
            floats = [s / 32768.0 for s in struct.unpack(f"<{n_samp}h", pcm_s16)]
            pcm_f32 = struct.pack(f"<{n_samp}f", *floats)
            r_f32 = client.call(
                {
                    "id": 11,
                    "op": "transcribe_pcm",
                    "pcm_format": "f32le",
                    "sample_rate": sr,
                    "channels": ch,
                    "pcm_bytes": len(pcm_f32),
                    "language": "en",
                    "mode": "clean",
                },
                raw_pcm=pcm_f32,
            )
            assert r_f32["ok"] is True
            assert "concord returned to its place amidst the tents" in r_f32["text"].lower(), r_f32

        # 4f. Test all 3 silence_edge clips from benchmark corpus (if present)
        manifest = corpus / "manifest.jsonl"
        if manifest.is_file():
            for idx, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), start=20):
                row = json.loads(line)
                if row.get("subset") != "silence_edge":
                    continue
                wav_path = corpus / row["audio_relpath"]
                pcm_s16, sr, ch = read_wav_s16le(wav_path)
                for mode in ("clean", "verbatim"):
                    resp = client.call(
                        {
                            "id": idx * 10 + (0 if mode == "clean" else 1),
                            "op": "transcribe_pcm",
                            "pcm_format": "s16le",
                            "sample_rate": sr,
                            "channels": ch,
                            "pcm_bytes": len(pcm_s16),
                            "language": "en",
                            "mode": mode,
                        },
                        raw_pcm=pcm_s16,
                    )
                    assert resp["ok"] is True and resp["text"] == "", f"Hallucination on {row['id']} ({mode}): {resp}"

        # 4g. cancel when idle
        c_idle = client.call({"id": 50, "op": "cancel", "target_id": 999})
        assert c_idle["ok"] is True and c_idle["cancelled"] is False

        # 4h. set_config hot switch to q4_k_m (and vulkan:igpu if present) and back
        if has_vk_igpu:
            sc1 = client.call({"id": 51, "op": "set_config", "device": "vulkan:igpu", "quantization": "q4_k_m"})
            assert sc1["ok"] is True and sc1["reloaded"] is True
            assert sc1["device"] == "vulkan:igpu" and sc1["quantization"] == "q4_k_m"
            if ls0.is_file():
                pcm_s16, sr, ch = read_wav_s16le(ls0)
                r_igpu = client.call(
                    {"id": 52, "op": "transcribe_pcm", "pcm_bytes": len(pcm_s16), "sample_rate": sr, "channels": ch},
                    raw_pcm=pcm_s16,
                )
                assert r_igpu["ok"] is True and r_igpu["device"] == "vulkan:igpu"
                assert "concord returned to its place amidst the tents" in r_igpu["text"].lower()

        # 4i. unload -> health reports loaded=False -> next transcribe auto-reloads cleanly
        ul = client.call({"id": 53, "op": "unload"})
        assert ul["ok"] is True and ul["loaded"] is False
        h2 = client.call({"id": 54, "op": "health"})
        assert h2["ok"] is True and h2["loaded"] is False

        rc = client.close()
        assert rc == 0, f"Unexpected exit code: {rc}"
    finally:
        if client.proc.poll() is None:
            client.proc.kill()
            client.proc.wait()

    print("ALL NATIVE PROTOCOL V1 TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
