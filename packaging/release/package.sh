#!/usr/bin/env bash
# Package a matched core + native pair from the GitHub Actions binary build.
# Nothing is installed on the build host and no models are embedded.
set -euo pipefail
root="$(cd -- "$(dirname -- "$0")/../.." && pwd -P)"
cd "$root"
arch="${1:?use x86_64 or aarch64}"
payload="$(realpath "${2:?provide the extracted binary artifact directory}")"
out="$(realpath -m "${3:-dist}")"
case "$arch" in
  x86_64) export PACKAGE_ARCH=amd64; machine='Advanced Micro Devices X86-64' ;;
  aarch64) export PACKAGE_ARCH=arm64; machine=AArch64 ;;
  *) exit 2 ;;
esac
export LC_ALL=C
id=app.inkwisp.Inkwisp
uuid=inkwisp-dock@inkwisp.app
version="$(awk -F'"' '/^version = /{print $2;exit}' Cargo.toml)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
export PACKAGE_VERSION="$version"
tools="$root/target/package-tools"
release="$root/packaging/release"
mkdir -p "$out" "$root/target"
work="$(mktemp -d "$root/target/pack-$arch.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
export PACKAGE_ROOT="$work/system"
usr="$PACKAGE_ROOT/usr"
data="$usr/share"
archive="$work/inkwisp-$version-linux-$arch"
ext="$data/gnome-shell/extensions/$uuid"
license="$data/licenses/inkwisp"
cmp "$payload/core.commit" "$payload/native.commit"
commit="$(cat "$payload/core.commit")"
[[ "$commit" =~ ^[0-9a-f]{40}$ ]]
git merge-base --is-ancestor "$commit" HEAD
git diff --exit-code "$commit" -- Cargo.toml Cargo.lock src/ native/ engine/models/
for bin in inkwisp inkwisp-native-engine; do
    readelf -h "$payload/bin/$bin" | grep -F "$machine" >/dev/null
    install -Dm755 "$payload/bin/$bin" "$usr/bin/$bin"
done
mkdir -p "$license" "$data/inkwisp/desktop" "$data/applications" "$data/metainfo" \
    "$data/gnome-shell/extensions" "$usr/lib/systemd/user"
install -m644 LICENSE THIRD_PARTY.md "$payload"/licenses/* "$license/"
install -m644 "$payload/core.commit" "$license/BINARY-SOURCE"
install -m644 desktop/*.{js,css,json,tsv} "$data/inkwisp/desktop/"
cp -a assets/icons "$data/"
cp -a "dock/gnome-extension/$uuid" "$ext"
glib-compile-schemas --strict "$ext/schemas"
sed 's|@INKWISP_BIN@|/usr/bin/inkwisp|g' "packaging/applications/$id.desktop.in" > "$data/applications/$id.desktop"
sed -e 's|@INKWISP_BIN@|/usr/bin/inkwisp|g' -e 's|@EXTRA_ENV@||g' \
    packaging/systemd/inkwisp.service.in > "$usr/lib/systemd/user/inkwisp.service"
install -m644 "$release/$id.metainfo.xml" "$data/metainfo/"
desktop-file-validate "$data/applications/$id.desktop"
envsubst '${PACKAGE_ROOT} ${PACKAGE_VERSION} ${PACKAGE_ARCH}' < "$release/nfpm.yml" > "$work/nfpm.yml"
for format in deb rpm archlinux; do
    case "$format" in
       deb) name="inkwisp_${version}-1_${PACKAGE_ARCH}.deb" ;;
       rpm) name="inkwisp-$version-1.$arch.rpm" ;;
       archlinux) name="inkwisp-$version-1-$arch.pkg.tar.zst" ;;
    esac
    "$tools/nfpm" package --config "$work/nfpm.yml" --packager "$format" --target "$out/$name"
    if command -v bsdtar >/dev/null && [[ "$format" != deb ]]; then
        bsdtar -tf "$out/$name" | grep -E '(^|/)usr/bin/inkwisp$' >/dev/null
    fi
done

# A normal user can unpack and run ./install.sh in fish, bash or zsh.
mkdir -p "$archive"/{assets,packaging,dock/gnome-extension}
cp -a "$usr/bin" "$data/inkwisp/desktop" "$license" "$archive/"
cp -a "$data/icons" "$archive/assets/"
cp -a "dock/gnome-extension/$uuid" "$archive/dock/gnome-extension/"
cp -a packaging/{lib,applications,autostart,systemd} "$archive/packaging/"
install -m755 install.sh "$archive/setup.sh"
install -m755 "$release/portable.sh" "$archive/install.sh"
install -m755 uninstall.sh "$archive/"
install -m644 "$release/INSTALL.md" "$archive/"
printf '%s\n' "$arch" > "$archive/ARCH"
tar -C "$work" --owner=0 --group=0 --numeric-owner --sort=name \
    -czf "$out/$(basename "$archive").tar.gz" "$(basename "$archive")"

# The AppImage uses host GJS/GTK. Keep the GNOME extension a separate
# user choice, rather than exposing a schema for a bridge that cannot load.
appdir="$work/Inkwisp.AppDir"
mkdir -p "$appdir/usr/share"
cp -a "$usr/bin" "$appdir/usr/"
cp -a "$data"/{icons,inkwisp,licenses,applications,metainfo} "$appdir/usr/share/"
install -m755 "$release/AppRun" "$appdir/"
install -m644 "$tools/APPIMAGE-LICENSE" "$appdir/usr/share/licenses/inkwisp/"
sed -i 's|"/usr/bin/inkwisp"|inkwisp|g' "$appdir/usr/share/applications/$id.desktop"
cp "$appdir/usr/share/applications/$id.desktop" "$appdir/"
rsvg-convert -w 256 -h 256 assets/icons/hicolor/scalable/apps/inkwisp.svg -o "$appdir/inkwisp.png"
ln -s inkwisp.png "$appdir/.DirIcon"
ARCH="$arch" "$tools/appimagetool" --appimage-extract-and-run --no-appstream \
    --runtime-file "$tools/runtime-$arch" "$appdir" "$out/Inkwisp-$version-$arch.AppImage"
if [[ "$arch" == "$(uname -m)" ]]; then
    "$out/Inkwisp-$version-$arch.AppImage" --appimage-extract-and-run --version
    python3 -m zipfile -c "$out/$uuid.shell-extension.zip" "$ext/"*.{js,json,css,svg} "$ext/schemas"
fi
