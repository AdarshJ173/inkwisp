#!/usr/bin/env bash
# Entry point in the downloadable per-user tarball, not a network bootstrap.
set -euo pipefail
dir="$(cd -- "$(dirname -- "$0")" && pwd -P)"
if [[ "$(uname -m)" != "$(cat "$dir/ARCH")" ]]; then
    echo "Wrong CPU architecture. Check uname -m and download the matching archive." >&2
    exit 2
fi
export INKWISP_BINARY="$dir/bin/inkwisp"
export INKWISP_NATIVE_BINARY="$dir/bin/inkwisp-native-engine"
exec "$dir/setup.sh" --backend tinyasr "$@"
