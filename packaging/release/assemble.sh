#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
cd "$root"
input="$(realpath "${1:?supply a directory from gh run download}")"
out="$(realpath -m "${2:-dist}")"
if [[ -e "$out" && ( ! -d "$out" || -n "$(ls -A "$out")" ) ]]; then
    echo "Use an empty release directory: $out" >&2
    exit 1
fi
export LC_ALL=C
version="$(awk -F'"' '/^version = /{print $2;exit}' Cargo.toml)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
git diff --quiet HEAD -- || { echo 'Commit or set aside local edits before packaging.' >&2; exit 1; }
appstreamcli validate --no-net packaging/release/*.metainfo.xml
mkdir -p "$out" target
work="$(mktemp -d "$root/target/assembly.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
for arch in x86_64 aarch64; do
    mkdir "$work/$arch"
    for part in core native; do
        name="$part-$arch"
        tar -xzf "$input/$name/$name.tar.gz" -C "$work/$arch"
    done
    cmp "$work/$arch/core.commit" "$work/$arch/native.commit"
done
cmp "$work/x86_64/core.commit" "$work/aarch64/core.commit"
for arch in x86_64 aarch64; do
    packaging/release/package.sh "$arch" "$work/$arch" "$out"
    packaging/release/flatpak.sh "$arch" "$out"
done
git archive --prefix="inkwisp-$version/" -o "$out/inkwisp-$version-source.tar.gz" HEAD
(
    cd "$out"
    files=(Inkwisp* inkwisp*)
    [[ ${#files[@]} == 14 ]]
    sha256sum "${files[@]}" | sort -k2 > SHA256SUMS
    sha256sum -c SHA256SUMS
)
