#!/usr/bin/env bash
# Release tooling only. No downloads or build tools required on an end user's host.
set -euo pipefail
base="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
dir="$base/target/package-tools"
mkdir -p "$dir"
fetch() {
    local name=$1 digest=$2 url=$3
    if [[ ! -f "$dir/$name" ]]; then
        curl --fail --silent --show-error --location --proto '=https' --retry 2 --max-time 180 \
            "$url" -o "$dir/$name.part"
        mv "$dir/$name.part" "$dir/$name"
    fi
    printf '%s  %s\n' "$digest" "$dir/$name" | sha256sum -c -
}
case "$(uname -m)" in
    x86_64)
        nfpm=x86_64
        nfpm_sha=494554fc9105c0bcea5c5e8e6cb9b4ac155ff5b22f27501c9e9e8d8803ca1c15
        tool_sha=e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03
        ;;
    aarch64)
        nfpm=arm64
        nfpm_sha=c8fbda66464c76d0dff238ac6edbca5d818c14b333a10611f7dd9a492b7cefde
        tool_sha=d6a061996de690434996c2a523eafedd0a23780aaf02d69ce364537e71607e94
        ;;
    *) echo 'Use an x86-64 or ARM64 packaging host' >&2; exit 2 ;;
esac
fetch nfpm.tar.gz "$nfpm_sha" "https://github.com/goreleaser/nfpm/releases/download/v2.49.2/nfpm_2.49.2_Linux_$nfpm.tar.gz"
tar -xzf "$dir/nfpm.tar.gz" -C "$dir" nfpm
fetch appimagetool "$tool_sha" "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$(uname -m).AppImage"
chmod 755 "$dir/appimagetool"
fetch runtime-x86_64 617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46 \
    https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64
fetch runtime-aarch64 9a72a744d221576c9347ec074243acc5c3c7568896b12714e0e82e9f0bf47900 \
    https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-aarch64
fetch APPIMAGE-LICENSE aa154fc9070614bbe7921f89db11efd1dba7a1f3a41685958110e2230f9c0ca1 \
    https://raw.githubusercontent.com/AppImage/type2-runtime/fedfad51acc2860b2916a1eef32ba4a500ff31ef/LICENSE
