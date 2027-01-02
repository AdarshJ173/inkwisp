#!/usr/bin/env bash
# Export the exact same verified binaries and GTK modules as the native builds.
# No access to the host's home directory, shell extension or systemd is needed.
set -euo pipefail
root="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
cd "$root"
arch="${1:?use x86_64 or aarch64}"
out="$(realpath "${2:-dist}")"
case "$arch" in
    x86_64) deb=amd64 ;;
    aarch64) deb=arm64 ;;
    *) exit 2 ;;
esac
version="$(awk -F'"' '/^version = /{print $2;exit}' Cargo.toml)"
id=app.inkwisp.Inkwisp
branch=50
cache="$root/target/package-tools/clipboard"
mkdir -p "$cache"
temp="$(mktemp -d "$root/target/flatpak-$arch.XXXXXX")"
trap 'rm -rf -- "$temp"' EXIT
build="$temp/build"
app="$build/files"
mkdir -p "$temp/unpack" "$build/var" "$app/share" "$temp/helpers"
bsdtar -C "$temp/unpack" -xf "$out/inkwisp-$version-1-$arch.pkg.tar.zst"
usr="$temp/unpack/usr"
cp -a "$usr/bin" "$app/"
cp -a "$usr/share"/{inkwisp,licenses,applications,metainfo} "$app/share/"
icons="$app/share/icons/hicolor/scalable/apps"
mkdir -p "$icons"
install -m644 "$usr/share/icons/hicolor/scalable/apps/inkwisp.svg" "$icons/$id.svg"
sed -i -e 's|"/usr/bin/inkwisp"|inkwisp|g' -e "s/^Icon=inkwisp$/Icon=$id/" \
    "$app/share/applications/$id.desktop"
sed -i "s/icon_name: 'inkwisp'/icon_name: '$id'/g" "$app/share/inkwisp/desktop/main.js"
desktop-file-validate "$app/share/applications/$id.desktop"
install -m755 packaging/release/flatpak-run "$app/bin/inkwisp-window"

# Distribute both standalone clipboard programs with the exact Debian source,
# patches, notices and build instructions, rather than running host commands.
src="$app/share/inkwisp/clipboard-source"
mkdir -p "$src"
while read -r digest name; do
    pkg="${name%%_*}"
    if [[ "$name" == *.deb && "$name" != *"_$deb.deb" ]]; then continue; fi
    if [[ ! -f "$cache/$name" ]]; then
        curl -fsSL --proto '=https' --retry 2 --max-time 60 \
            "https://deb.debian.org/debian/pool/main/${pkg:0:1}/$pkg/$name" -o "$temp/$name"
        printf '%s  %s\n' "$digest" "$temp/$name" | sha256sum -c -
        mv "$temp/$name" "$cache/$name"
    fi
    printf '%s  %s\n' "$digest" "$cache/$name" | sha256sum -c -
    if [[ "$name" == *.deb ]]; then
        bsdtar -xOf "$cache/$name" 'data.tar.*' | bsdtar -C "$temp/helpers" -xf -
        install -Dm644 "$temp/helpers/usr/share/doc/$pkg/copyright" "$app/share/licenses/$pkg/copyright"
    else
        install -m644 "$cache/$name" "$src/"
        if [[ "$name" == *.orig.tar.gz ]]; then
            mkdir -p "$app/share/licenses/$pkg"
            bsdtar -xOf "$cache/$name" '*/COPYING' > "$app/share/licenses/$pkg/COPYING"
        fi
    fi
done < packaging/release/clipboard.sha256
install -m755 "$temp/helpers/usr/bin/"{wl-copy,xsel} "$app/bin/"

# This is a precompiled payload, so no SDK or host-side extension is exported.
printf '[Application]\nname=%s\nruntime=org.gnome.Platform/%s/%s\nsdk=org.gnome.Sdk/%s/%s\n' \
    "$id" "$arch" "$branch" "$arch" "$branch" > "$build/metadata"
flatpak build-finish --command=inkwisp-window \
    --socket=wayland --socket=fallback-x11 --share=ipc --device=dri \
    --share=network --filesystem=xdg-run/pipewire-0 \
    --talk-name=org.gnome.ScreenSaver --talk-name=org.freedesktop.ScreenSaver "$build"
flatpak build-export --arch="$arch" "$temp/repo" "$build" stable
flatpak build-bundle --arch="$arch" --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
    "$temp/repo" "$out/Inkwisp-$version-$arch.flatpak" "$id" stable
