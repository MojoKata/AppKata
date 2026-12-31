#!/bin/sh
# Build releases/AppKata-<version>-x86_64.AppImage (R1.6) and its .sha256.
#
#   python-build-standalone (CPython of PY_SERIES, x86_64, glibc 2.17+)  +  PySide6-Essentials and
#   google-re2 from PyPI (each version in packaging/versions.env, R1.2)
#   +  src/appkata, src/appkata_core  →  AppDir  →  appimagetool
#
# Builds in an Ubuntu 22.04 container (glibc 2.35, the oldest R1.1 supports): the bundled Python runs
# PySide6 during the build, and PySide6 6.10 and later need glibc 2.34, which a RHEL 8 host lacks.
# With docker absent it builds on the host. Downloads are cached in build/appimage-cache. Test it
# with scripts/test-appimage.sh.
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
"$HERE/coworker/bin/deps" register "$HERE"   # the coworker protocol (the coworker/ submodule, MojoKata/coworker): remembers AppKata, mentions what the host lacks
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$HERE/src/appkata_core/__init__.py")
. "$HERE/packaging/versions.env"          # PY_SERIES, PYSIDE
. "$HERE/scripts/lib-python.sh"
if [ "${APPKATA_BUILD_IN_CONTAINER:-}" != 1 ] && command -v docker >/dev/null 2>&1; then
    # with the xcb-util libraries the AppImage carries (R3-32); the image's tag follows this recipe
    _df="FROM $JAMMY_IMAGE
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates file libgl1 libegl1 libxkbcommon0 libfontconfig1 libdbus-1-3 libglib2.0-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-image0 libxcb-render-util0 >/dev/null"
    IMG=appkata-build-jammy:$(printf '%s' "$_df" | sha256sum | cut -c1-12)
    docker image inspect "$IMG" >/dev/null 2>&1 || printf '%s\n' "$_df" | docker build -q -t "$IMG" - >/dev/null
    exec docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e APPKATA_BUILD_IN_CONTAINER=1 -e PY_SERIES -e PYSIDE -e APPKATA_TRIM \
        -v "$HERE:$HERE" -w "$HERE" "$IMG" sh "$HERE/scripts/build-appimage.sh" "$@"
fi
CACHE="$HERE/build/appimage-cache"
APPDIR="$HERE/build/AppKata.AppDir"
OUT="$HERE/releases/AppKata-$VERSION-x86_64.AppImage"
mkdir -p "$CACHE" "$HERE/releases"

# --- what the build takes from outside, as packaging/versions.env pins it, checked each time it's used
fetch_python "$PY_SERIES" "$CACHE"
pinned() {      # URL SHA256: CACHE/<the SHA-256's first 12>-<its name>, into PINNED
    PINNED="$CACHE/$(printf %s "$2" | cut -c1-12)-${1##*/}"
    echo "$2  $PINNED" | sha256sum -c --quiet >/dev/null 2>&1 && return 0
    curl -fsSL -o "$PINNED.part" "$1"
    echo "$2  $PINNED.part" | sha256sum -c --quiet || { echo "${1##*/} isn't the file packaging/versions.env pins" >&2; exit 1; }
    mv "$PINNED.part" "$PINNED"
}
pinned "$APPIMAGETOOL_URL" "$APPIMAGETOOL_SHA256"
APPIMAGETOOL=$PINNED
chmod +x "$APPIMAGETOOL"
pinned "$APPIMAGE_RUNTIME_URL" "$APPIMAGE_RUNTIME_SHA256"
RUNTIME=$PINNED

# --- AppDir
echo "== AppDir ($(basename "$PYTHON_TARBALL"))"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib/appkata" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/scalable/apps"
tar -xzf "$PYTHON_TARBALL" -C "$APPDIR/usr"            # → usr/python
PY="$APPDIR/usr/python/bin/python3"
"$PY" -m pip install --quiet --no-compile --no-deps --disable-pip-version-check --cache-dir "$CACHE/pip" \
    "PySide6-Essentials==$PYSIDE" "shiboken6==$PYSIDE" "google-re2==$GOOGLE_RE2"
SITE="$APPDIR/usr/python/lib/python$PY_SERIES/site-packages"
# RE2 runs every download filter (R2.6.4), and nothing stands in for it: its wheel must be one for
# this Python that loads here, on the oldest glibc R1.1 supports
"$PY" -c 'import re2; re2.compile("a")' || { echo "google-re2 $GOOGLE_RE2 doesn't load on this Python" >&2; exit 1; }
# Qt's X11 plugin needs five xcb-util libraries no Debian-family desktop installs, libxcb-cursor
# above all: without them AppKata doesn't start on X11, every Mint edition's session (review 3,
# R3-32). They carry no settings of their own; taken from Ubuntu 22.04, the oldest glibc R1.1
# supports, they sit beside Qt's libraries, where Qt's RUNPATH finds them.
LIC="$HERE/build/appimage-licenses"      # their copyright files, for the notices below
rm -rf "$LIC" && mkdir -p "$LIC/xcb-util"
for so in libxcb-cursor.so.0 libxcb-icccm.so.4 libxcb-keysyms.so.1 libxcb-image.so.0 libxcb-render-util.so.0; do
    cp -L "/usr/lib/x86_64-linux-gnu/$so" "$SITE/PySide6/Qt/lib/$so"
    pkg=$(dpkg -S "/usr/lib/x86_64-linux-gnu/$so" | cut -d: -f1 | head -1)
    cp "/usr/share/doc/$pkg/copyright" "$LIC/xcb-util/$pkg"
done
# leave out what AppKata doesn't use (packaging/appimage-trim.txt); APPKATA_TRIM=0 keeps it all, for
# scripts/test-appimage.sh's trace step to compare (build/, never releases/)
if [ "${APPKATA_TRIM:-1}" = 1 ]; then
    "$PY" "$HERE/scripts/appimage_trim.py" apply "$APPDIR"
else
    OUT="$HERE/build/AppKata-$VERSION-untrimmed-x86_64.AppImage"
fi
cp -r "$HERE/src/appkata" "$HERE/src/appkata_core" "$APPDIR/usr/lib/appkata/"
find "$APPDIR/usr/lib/appkata" -name __pycache__ -prune -exec rm -rf {} +
"$PY" -m compileall -q -j 0 "$APPDIR/usr/lib/appkata" "$APPDIR/usr/python/lib/python$PY_SERIES" >/dev/null 2>&1 || true

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE=$(dirname "$(readlink -f "$0")")
# What is set below is for AppKata's own Python alone. APPKATA_SET names it, and APPKATA_WAS_<name> keeps what the
# user's environment held under each name, so that an app AppKata starts is given the user's and not these
# (appkata_core/platform.py, child_env). An AppKata that an AppKata starts has both already.
if [ -z "${APPKATA_SET+x}" ]; then
    [ -z "${PYTHONPATH+x}" ] || export APPKATA_WAS_PYTHONPATH="$PYTHONPATH"
    [ -z "${PYTHONNOUSERSITE+x}" ] || export APPKATA_WAS_PYTHONNOUSERSITE="$PYTHONNOUSERSITE"
    [ -z "${PYTHONDONTWRITEBYTECODE+x}" ] || export APPKATA_WAS_PYTHONDONTWRITEBYTECODE="$PYTHONDONTWRITEBYTECODE"
    export APPKATA_SET="PYTHONPATH PYTHONNOUSERSITE PYTHONDONTWRITEBYTECODE"
fi
export PYTHONPATH="$HERE/usr/lib/appkata" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
exec "$HERE/usr/python/bin/python3" -s -m appkata "$@"
EOF
chmod +x "$APPDIR/AppRun"
# The entry names no MimeType=: it is the one a menu starts AppKata from, with no link, so its Exec= can't have
# the "--" a link comes after (src/appkata/app.py, arguments). A tool that puts an AppImage's own entry in the
# menu (AppImageLauncher, appimaged) made AppKata the handler of appkata:// links by this entry, which hands a
# link over as any argument. The handler is the entry Settings' "Open appkata:// links" writes (CR1, #1086).
cat > "$APPDIR/appkata.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=AppKata
Comment=A FOSS app store built on git
Exec=appkata %U
Icon=appkata
Categories=System;PackageManager;
X-AppImage-Version=$VERSION
EOF
cp "$APPDIR/appkata.desktop" "$APPDIR/usr/share/applications/"
cp "$HERE/src/appkata/qml/assets/appkata.svg" "$APPDIR/appkata.svg"
cp "$HERE/src/appkata/qml/assets/appkata.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/appkata.svg"
mkdir -p "$APPDIR/usr/share/icons/hicolor/256x256/apps"      # a PNG too, for the first-start install (R2.11.3.1)
QT_QPA_PLATFORM=offscreen "$PY" - "$HERE/src/appkata/qml/assets/appkata.svg" "$APPDIR/usr/share/icons/hicolor/256x256/apps/appkata.png" <<'PNG'
import sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
app = QGuiApplication([])
img = QImage(256, 256, QImage.Format.Format_ARGB32)
img.fill(Qt.GlobalColor.transparent)
p = QPainter(img); QSvgRenderer(sys.argv[1]).render(p); p.end()
sys.exit(0 if img.save(sys.argv[2], "PNG") else 1)
PNG
ln -sf appkata.svg "$APPDIR/.DirIcon"
# AppKata's license and the notices of every part the AppImage carries that others made, in
# usr/share/licenses/appkata; the build stops if a library in it is a part they don't give
"$PY" "$HERE/scripts/third_party_notices.py" write linux "$APPDIR" "$LIC"
[ "${APPKATA_TRIM:-1}" = 0 ] || "$PY" "$HERE/scripts/third_party_notices.py" check linux "$APPDIR"      # (pip's own .exe files)

echo "== appimagetool"
rm -f "$OUT"
ARCH=x86_64 "$APPIMAGETOOL" --appimage-extract-and-run --runtime-file "$RUNTIME" --no-appstream "$APPDIR" "$OUT" >/dev/null 2>&1 ||
    ARCH=x86_64 "$APPIMAGETOOL" --appimage-extract-and-run --runtime-file "$RUNTIME" --no-appstream "$APPDIR" "$OUT"
(cd "$(dirname "$OUT")" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
echo "wrote ${OUT#"$HERE/"} ($(du -h "$OUT" | cut -f1))"
