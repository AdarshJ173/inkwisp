#!/usr/bin/env bash
# Builds and installs the standalone native ASR worker (inkwisp-native-engine)
# from pinned upstream transcribe.cpp (zero vendoring, zero sudo).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="$SCRIPT_DIR/manifest.json"

BUILD_ROOT="${XDG_CACHE_HOME:-$HOME/.cache}/inkwisp/native-build"
INSTALL_BIN="${INKWISP_NATIVE_BIN_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/inkwisp/bin}/inkwisp-native-engine"
VULKAN_OPT="auto"
CUDA_OPT="auto"
PORTABLE=0
JOBS="$(nproc 2>/dev/null || echo 4)"

# Pinned Khronos SPIRV-Headers fallback (MIT) for Linux distros without SPIRV-HeadersConfig.cmake.
SPIRV_COMMIT="fb1379425b16e58dcbdda7be0f8604a7f5cdce78"
SPIRV_URL="https://github.com/KhronosGroup/SPIRV-Headers/archive/${SPIRV_COMMIT}.tar.gz"
SPIRV_SHA256="392a1bdee677e72186fa1bebca50231bc66a3c266ea3288a8aec5f2ff61e0074"

usage() {
    cat <<'EOF'
Usage: native/build.sh [options]

Options:
  --install-bin PATH        Install binary to exact path (default: $XDG_DATA_HOME/inkwisp/bin/inkwisp-native-engine)
  --build-dir PATH          External build cache dir (default: $XDG_CACHE_HOME/inkwisp/native-build)
  --vulkan=auto|on|off      Vulkan backend policy (default: auto)
  --cuda=auto|on|off        CUDA backend policy (default: auto)
  --portable                Do not assume the build machine's CPU instructions
  --jobs N                  Parallel build jobs (default: nproc)
  -h, --help                Show help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --install-bin)
            [[ $# -ge 2 ]] || { echo "error: --install-bin requires a path" >&2; exit 2; }
            INSTALL_BIN="$2"
            shift 2
            ;;
        --install-bin=*)
            INSTALL_BIN="${1#*=}"
            shift
            ;;
        --build-dir)
            [[ $# -ge 2 ]] || { echo "error: --build-dir requires a path" >&2; exit 2; }
            BUILD_ROOT="$2"
            shift 2
            ;;
        --build-dir=*)
            BUILD_ROOT="${1#*=}"
            shift
            ;;
        --vulkan=*)
            VULKAN_OPT="${1#*=}"
            shift
            ;;
        --vulkan)
            [[ $# -ge 2 ]] || { echo "error: --vulkan requires auto|on|off" >&2; exit 2; }
            VULKAN_OPT="$2"
            shift 2
            ;;
        --cuda=*)
            CUDA_OPT="${1#*=}"
            shift
            ;;
        --cuda)
            [[ $# -ge 2 ]] || { echo "error: --cuda requires auto|on|off" >&2; exit 2; }
            CUDA_OPT="$2"
            shift 2
            ;;
        --portable)
            PORTABLE=1
            shift
            ;;
        --jobs)
            [[ $# -ge 2 ]] || { echo "error: --jobs requires a number" >&2; exit 2; }
            JOBS="$2"
            shift 2
            ;;
        --jobs=*)
            JOBS="${1#*=}"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "error: unknown option '$1'" >&2
            usage >&2
            exit 2
            ;;
    esac
done

case "$VULKAN_OPT" in auto|on|off) ;; *) echo "error: --vulkan must be auto|on|off" >&2; exit 2 ;; esac
case "$CUDA_OPT" in auto|on|off) ;; *) echo "error: --cuda must be auto|on|off" >&2; exit 2 ;; esac

for cmd in cmake python3 sha256sum tar; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "error: required build tool '$cmd' not found" >&2; exit 1; }
done

GENERATOR="Unix Makefiles"
if command -v ninja >/dev/null 2>&1; then
    GENERATOR="Ninja"
fi

# Read pinned transcribe.cpp metadata from native/manifest.json.
read -r ENGINE_TAG ENGINE_COMMIT ENGINE_URL ENGINE_SHA256 < <(
    python3 - "$MANIFEST" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))["engine"]
url = f"{m['repo'].rstrip('/')}/archive/{m['commit']}.tar.gz"
print(m["tag"], m["commit"], url, m["tarball_sha256"])
PY
)

# Resolve Vulkan availability cleanly.
USE_VULKAN=0
HAS_VK_HEADERS=0
HAS_GLSLC=0
if [[ -f /usr/include/vulkan/vulkan.h ]] || pkg-config --exists vulkan 2>/dev/null; then
    HAS_VK_HEADERS=1
fi
if command -v glslc >/dev/null 2>&1 || command -v glslangValidator >/dev/null 2>&1; then
    HAS_GLSLC=1
fi

if [[ "$VULKAN_OPT" == "on" ]]; then
    if [[ "$HAS_VK_HEADERS" -ne 1 || "$HAS_GLSLC" -ne 1 ]]; then
        echo "error: --vulkan=on requested, but Vulkan headers (/usr/include/vulkan/vulkan.h) or glslc/glslangValidator are missing" >&2
        exit 1
    fi
    USE_VULKAN=1
elif [[ "$VULKAN_OPT" == "auto" ]]; then
    if [[ "$HAS_VK_HEADERS" -eq 1 && "$HAS_GLSLC" -eq 1 ]]; then
        USE_VULKAN=1
    fi
fi

# Resolve CUDA availability cleanly (never required on AMD/Intel-only hosts).
USE_CUDA=0
NVCC_BIN=""
if command -v nvcc >/dev/null 2>&1; then
    NVCC_BIN="$(command -v nvcc)"
elif [[ -x /opt/cuda/bin/nvcc ]]; then
    NVCC_BIN="/opt/cuda/bin/nvcc"
    export PATH="/opt/cuda/bin:$PATH"
fi

if [[ "$CUDA_OPT" == "on" ]]; then
    if [[ -z "$NVCC_BIN" ]]; then
        echo "error: --cuda=on requested, but nvcc was not found in PATH or /opt/cuda/bin" >&2
        exit 1
    fi
    USE_CUDA=1
elif [[ "$CUDA_OPT" == "auto" ]]; then
    if [[ -n "$NVCC_BIN" ]]; then
        USE_CUDA=1
    fi
fi

mkdir -p "$BUILD_ROOT"

fetch_verified_tarball() {
    local url="$1"
    local expected_sha="$2"
    local dest="$3"
    if [[ -f "$dest" ]]; then
        local got
        got="$(sha256sum "$dest" | awk '{print $1}')"
        if [[ "$got" == "$expected_sha" ]]; then
            return 0
        fi
        rm -f "$dest"
    fi
    if [[ "${HF_HUB_OFFLINE:-0}" == "1" ]]; then
        echo "error: offline mode enabled and verified archive missing: $dest" >&2
        exit 1
    fi
    local tmp="${dest}.part"
    curl -fL --retry 3 --retry-delay 2 -o "$tmp" "$url"
    local got
    got="$(sha256sum "$tmp" | awk '{print $1}')"
    if [[ "$got" != "$expected_sha" ]]; then
        rm -f "$tmp"
        echo "FATAL: SHA-256 mismatch for $url (got $got, expected $expected_sha)" >&2
        exit 1
    fi
    mv -f "$tmp" "$dest"
}

SRC_DIR="$BUILD_ROOT/transcribe.cpp-${ENGINE_COMMIT}"
if [[ ! -f "$SRC_DIR/include/transcribe.h" ]]; then
    TARBALL="$BUILD_ROOT/transcribe.cpp-${ENGINE_COMMIT}.tar.gz"
    echo "Fetching pinned transcribe.cpp ${ENGINE_TAG} (${ENGINE_COMMIT})..."
    fetch_verified_tarball "$ENGINE_URL" "$ENGINE_SHA256" "$TARBALL"
    tar -xzf "$TARBALL" -C "$BUILD_ROOT"
fi

# Userspace SPIRV-Headers fallback when system package omits SPIRV-HeadersConfig.cmake (zero sudo).
CMAKE_PREFIX_ARGS=()
DEPS_PREFIX="$BUILD_ROOT/deps-prefix"
if [[ "$USE_VULKAN" -eq 1 ]]; then
    if [[ ! -f /usr/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake && \
          ! -f /usr/lib/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake && \
          ! -f /usr/lib64/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake ]]; then
        if [[ ! -f "$DEPS_PREFIX/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake" ]]; then
            SPIRV_TAR="$BUILD_ROOT/spirv-headers-${SPIRV_COMMIT}.tar.gz"
            SPIRV_SRC="$BUILD_ROOT/SPIRV-Headers-${SPIRV_COMMIT}"
            echo "Installing pinned userspace SPIRV-Headers (${SPIRV_COMMIT})..."
            fetch_verified_tarball "$SPIRV_URL" "$SPIRV_SHA256" "$SPIRV_TAR"
            tar -xzf "$SPIRV_TAR" -C "$BUILD_ROOT"
            cmake -S "$SPIRV_SRC" -B "$BUILD_ROOT/build-spirv-headers" \
                -G "$GENERATOR" \
                -DCMAKE_INSTALL_PREFIX="$DEPS_PREFIX" \
                -DSPIRV_HEADERS_ENABLE_TESTS=OFF
            cmake --install "$BUILD_ROOT/build-spirv-headers"
        fi
        CMAKE_PREFIX_ARGS+=("-DCMAKE_PREFIX_PATH=${DEPS_PREFIX}")
    fi
fi

SUFFIX=""
[[ "$USE_VULKAN" -eq 1 ]] && SUFFIX="${SUFFIX}-vk"
[[ "$USE_CUDA" -eq 1 ]] && SUFFIX="${SUFFIX}-cu"
[[ -z "$SUFFIX" ]] && SUFFIX="-cpu"
[[ "$PORTABLE" -eq 1 ]] && SUFFIX="${SUFFIX}-portable"

TRANSCRIBE_BUILD="$BUILD_ROOT/build-${ENGINE_TAG}${SUFFIX}"
if [[ ! -f "$TRANSCRIBE_BUILD/src/libtranscribe.a" ]]; then
    echo "Building transcribe.cpp ${ENGINE_TAG} (vulkan=${USE_VULKAN}, cuda=${USE_CUDA})..."
    CMAKE_FLAGS=(
        -S "$SRC_DIR"
        -B "$TRANSCRIBE_BUILD"
        -G "$GENERATOR"
        -DCMAKE_BUILD_TYPE=Release
        -DBUILD_SHARED_LIBS=OFF
        -DTRANSCRIBE_BUILD_TESTS=OFF
        -DTRANSCRIBE_BUILD_EXAMPLES=OFF
        -DTRANSCRIBE_VULKAN=$([[ "$USE_VULKAN" -eq 1 ]] && echo ON || echo OFF)
        -DTRANSCRIBE_CUDA=$([[ "$USE_CUDA" -eq 1 ]] && echo ON || echo OFF)
    )
    if [[ "$PORTABLE" -eq 1 ]]; then
        CMAKE_FLAGS+=(-DTRANSCRIBE_X86_CONSERVATIVE=ON -DGGML_NATIVE=OFF)
    fi
    if [[ "$USE_CUDA" -eq 1 ]]; then
        CUDA_ARCH="native"
        if command -v nvidia-smi >/dev/null 2>&1; then
            CC_RAW="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n1 | tr -d ' .')"
            if [[ "$CC_RAW" =~ ^[0-9]{2,3}$ ]]; then
                CUDA_ARCH="$CC_RAW"
            fi
        fi
        CMAKE_FLAGS+=("-DCMAKE_CUDA_ARCHITECTURES=${CUDA_ARCH}")
        # Work around CUDA/GCC 15 host compiler constraints if gcc14 is present on Arch/CachyOS.
        if [[ -x /usr/bin/g++-14 ]]; then
            CMAKE_FLAGS+=("-DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++-14")
        fi
    fi
    if [[ ${#CMAKE_PREFIX_ARGS[@]} -gt 0 ]]; then
        CMAKE_FLAGS+=("${CMAKE_PREFIX_ARGS[@]}")
    fi
    cmake "${CMAKE_FLAGS[@]}"
    cmake --build "$TRANSCRIBE_BUILD" --target transcribe -j "$JOBS"
else
    echo "Reusing built transcribe.cpp static libraries in $TRANSCRIBE_BUILD"
fi

WORKER_BUILD="$BUILD_ROOT/worker${SUFFIX}"
echo "Building inkwisp-native-engine..."
cmake -S "$SCRIPT_DIR" -B "$WORKER_BUILD" \
    -G "$GENERATOR" \
    -DCMAKE_BUILD_TYPE=Release \
    -DTRANSCRIBE_CPP_SRC="$SRC_DIR" \
    -DTRANSCRIBE_CPP_BUILD="$TRANSCRIBE_BUILD"
cmake --build "$WORKER_BUILD" --target inkwisp-native-engine -j "$JOBS"

mkdir -p "$(dirname "$INSTALL_BIN")"
TMP_BIN="${INSTALL_BIN}.tmp.$$"
cp -f "$WORKER_BUILD/inkwisp-native-engine" "$TMP_BIN"
chmod 755 "$TMP_BIN"
mv -f "$TMP_BIN" "$INSTALL_BIN"

echo "Installed: $INSTALL_BIN"
"$INSTALL_BIN" --version
