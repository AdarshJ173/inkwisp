#!/usr/bin/env bash
# Hash-verified downloader for pinned Cohere Transcribe 2.0 Nano GGUF weights.
# Stores weights outside the repository under ${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="$SCRIPT_DIR/manifest.json"
MODELS_ROOT="${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}"
MODEL_DIR="$MODELS_ROOT/cohere-transcribe-2.0-nano-gguf"

VERIFY_ONLY=0
VARIANTS=()

usage() {
    cat <<'EOF'
Usage: fetch-models.sh [--verify-only] [--models-dir PATH] [--variant NAME ...] [q8_0] [q4_k_m] [f16] [bf16]

Downloads and SHA-256 verifies pinned Cohere Transcribe 2.0 Nano GGUF files
into ${INKWISP_MODELS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/models}/cohere-transcribe-2.0-nano-gguf.
Defaults to: q8_0 q4_k_m
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --verify-only)
            VERIFY_ONLY=1
            shift
            ;;
        --models-dir)
            [[ $# -ge 2 ]] || { echo "error: --models-dir requires a value" >&2; exit 2; }
            MODELS_ROOT="$2"
            MODEL_DIR="$MODELS_ROOT/cohere-transcribe-2.0-nano-gguf"
            shift 2
            ;;
        --models-dir=*)
            MODELS_ROOT="${1#*=}"
            MODEL_DIR="$MODELS_ROOT/cohere-transcribe-2.0-nano-gguf"
            shift
            ;;
        --variant)
            [[ $# -ge 2 ]] || { echo "error: --variant requires a value" >&2; exit 2; }
            VARIANTS+=("${2,,}")
            shift 2
            ;;
        --variant=*)
            VARIANTS+=("${1#*=}")
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            VARIANTS+=("${1,,}")
            shift
            ;;
    esac
done

if [[ ${#VARIANTS[@]} -eq 0 ]]; then
    VARIANTS=("q8_0" "q4_k_m")
fi

mkdir -p "$MODEL_DIR"

python3 - "$MANIFEST" "$MODEL_DIR" "$VERIFY_ONLY" "${VARIANTS[@]}" <<'PY'
import hashlib
import json
import os
import pathlib
import subprocess
import sys

manifest_path = pathlib.Path(sys.argv[1])
model_dir = pathlib.Path(sys.argv[2])
verify_only = sys.argv[3] == "1"
requested = sys.argv[4:]

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
model = manifest["model"]
repo = model["gguf_repo"]
rev = model["gguf_revision"]
variants = model["variants"]

alias_map = {}
for key, spec in variants.items():
    alias_map[key] = key
    for a in spec.get("aliases", []):
        alias_map[a.lower()] = key


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


offline = os.environ.get("HF_HUB_OFFLINE", "0") == "1"

for raw in requested:
    key = alias_map.get(raw.lower())
    if key is None:
        print(f"error: unknown quantization variant '{raw}'", file=sys.stderr)
        sys.exit(2)
    spec = variants[key]
    fname = spec["filename"]
    expected_sha = spec["sha256"]
    expected_size = spec["size_bytes"]
    dest = model_dir / fname

    if dest.exists():
        got_size = dest.stat().st_size
        got_sha = sha256_file(dest)
        if got_size == expected_size and got_sha == expected_sha:
            print(f"OK (verified): {dest} sha256={got_sha}")
            continue
        if verify_only:
            print(
                f"FAIL: {dest} mismatch (size {got_size}/{expected_size}, sha256 {got_sha}/{expected_sha})",
                file=sys.stderr,
            )
            sys.exit(1)
        dest.unlink()

    if verify_only:
        print(f"MISSING: {dest}", file=sys.stderr)
        sys.exit(1)

    if offline:
        print(f"error: HF_HUB_OFFLINE=1 prevents downloading {fname}", file=sys.stderr)
        sys.exit(1)

    url = f"https://huggingface.co/{repo}/resolve/{rev}/{fname}"
    tmp = model_dir / f"{fname}.part"
    print(f"Downloading {fname} from pinned revision {rev}...")
    subprocess.run(
        ["curl", "-fL", "--retry", "3", "--retry-delay", "2", "-C", "-", "-o", str(tmp), url],
        check=True,
    )
    got_size = tmp.stat().st_size
    got_sha = sha256_file(tmp)
    if got_size != expected_size or got_sha != expected_sha:
        tmp.unlink(missing_ok=True)
        print(
            f"FATAL: SHA-256 verification failed for {fname} "
            f"(size {got_size}/{expected_size}, sha256 {got_sha}/{expected_sha})",
            file=sys.stderr,
        )
        sys.exit(1)
    tmp.replace(dest)
    print(f"VERIFIED: {dest} sha256={got_sha}")
PY
