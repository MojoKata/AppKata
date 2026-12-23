#!/bin/sh
# Build the Windows installer on Linux (R1.6): PyInstaller under Wine
# (tobix/pywine), then Inno Setup under Wine (amake/innosetup), each image as
# packaging/versions.env pins it. Writes releases/AppKata-<version>-setup.exe and its .sha256.
# See docs/build.md § Windows.
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
"$HERE/coworker/bin/deps" register "$HERE"   # the coworker protocol (the coworker/ submodule, MojoKata/coworker): remembers AppKata, mentions what the host lacks
VERSION=$(python3 -c "import sys; sys.path.insert(0, '$HERE/src'); import appkata_core; print(appkata_core.__version__)")
. "$HERE/packaging/versions.env"          # PY_SERIES, PYSIDE, GOOGLE_RE2 (R1.2)
PYINSTALLER=6.22.3
TRUSTSTORE=0.10.5
# PyInstaller's dependencies, installed with --no-deps like the rest, so none of them moves
PYINSTALLER_DEPS="altgraph==0.17.5 packaging==26.3 pefile==2024.8.26 pyinstaller-hooks-contrib==2026.9 pywin32-ctypes==0.2.3 setuptools==84.2.1"
mkdir -p "$HERE/releases" "$HERE/build/wine-cache"
rm -rf "$HERE/build/windows"

# Wine has no ICU and Qt 6.10+ imports Windows' icuuc.dll: a stand-in, for the build only
ICU="icuuc-$(sha256sum < "$HERE/packaging/windows/icuuc-stub.c" | cut -c1-12).dll"
test -f "$HERE/build/wine-cache/$ICU" || docker run --rm -v "$HERE:/src" "$MINGW_IMAGE" sh -c "
  apt-get -qq update && apt-get -qq install -y --no-install-recommends gcc-mingw-w64-x86-64-win32 >/dev/null 2>&1
  x86_64-w64-mingw32-gcc -shared -s -nostdlib -Wl,--entry,0 -o /src/build/wine-cache/$ICU /src/packaging/windows/icuuc-stub.c
  chown $(id -u):$(id -g) /src/build/wine-cache/$ICU"
test -f "$HERE/build/wine-cache/$ICU" || { echo "couldn't build the icuuc.dll stand-in"; exit 1; }

# the installer carries the AppImage's Python (R1.2): the Wine image's must be the same
PYV=${PYTHON_BUILD%%+*}
V=$(docker run --rm "$PYWINE_IMAGE" sh -c "wine python -c 'import platform; print(platform.python_version())'" 2>/dev/null | tr -d '\r' | tail -1)
[ "$V" = "$PYV" ] || { echo "$PYWINE_IMAGE carries Python $V, the release $PYV (packaging/versions.env)"; exit 1; }

echo "== PyInstaller (Wine)"
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$HERE:/src" -v "$HERE/build/wine-cache:/cache" -w /src "$PYWINE_IMAGE" sh -c "
  cp /cache/$ICU \$WINEPREFIX/drive_c/windows/system32/icuuc.dll
  wine python -m pip install -q --no-deps --cache-dir Z:\\\\cache pyinstaller==$PYINSTALLER $PYINSTALLER_DEPS PySide6-Essentials==$PYSIDE shiboken6==$PYSIDE truststore==$TRUSTSTORE google-re2==$GOOGLE_RE2 >/dev/null 2>&1
  # the license texts that come with these inputs, for the notices (scripts/third_party_notices.py)
  L=/src/build/windows/licenses SP=\$WINEPREFIX/drive_c/Python/Lib/site-packages
  mkdir -p \$L/python \$L/truststore \$L/pyinstaller
  cp \$WINEPREFIX/drive_c/Python/LICENSE.txt \$L/python/
  cp \$SP/truststore-$TRUSTSTORE.dist-info/licenses/LICENSE \$L/truststore/
  cp \$SP/pyinstaller-$PYINSTALLER.dist-info/licenses/COPYING.txt \$L/pyinstaller/
  wine python -m PyInstaller --noconfirm --clean --log-level WARN \
       --distpath Z:\\\\src\\\\build\\\\windows\\\\dist --workpath Z:\\\\src\\\\build\\\\windows\\\\work packaging\\\\windows\\\\appkata.spec
" 2>&1 | grep -vE "^(wine|[0-9a-f]{4}:(fixme|err|warn))" | grep -v "^$" || true

# the containers run as root: hand the outputs back to the invoking user
docker run --rm -v "$HERE:/src" "$PYWINE_IMAGE" sh -c "chown -R $(id -u):$(id -g) /src/build /src/releases; find /src/src /src/packaging -name __pycache__ -prune -exec rm -rf {} +" >/dev/null 2>&1 || true
DIST="$HERE/build/windows/dist/AppKata"
test -f "$DIST/appkata.exe" || { echo "PyInstaller didn't produce appkata.exe"; exit 1; }
test -f "$DIST/_internal/appkata/qml/Main.qml" || { echo "the QML files are missing from the build"; exit 1; }
# RE2 runs every download filter (R2.6.4), and nothing stands in for it: its module, and the C++
# runtime library its wheel brings under a name of its own (google_re2.libs), where the module
# looks for it
for f in "re2/_re2.*.pyd" "google_re2.libs/msvcp140*.dll"; do
  ls "$DIST"/_internal/$f >/dev/null 2>&1 || { echo "the build lacks $f (google-re2 $GOOGLE_RE2)"; exit 1; }
done
# PyInstaller's Qt hook skips Qt's plugins and QML, with only a warning, when Qt won't load under Wine
for f in plugins/platforms/qwindows.dll qml/QtQuick/Controls/Basic; do
  test -e "$DIST/_internal/PySide6/$f" || { echo "the build lacks PySide6/$f: Qt didn't load under Wine (see the warnings above)"; exit 1; }
done
# and it must carry no ICU at all: Windows' own serves Qt, and the stand-in, which does nothing,
# must never ship
ICUS=$(find "$DIST" -iname 'icu*.dll')
test -z "$ICUS" || { echo "the build carries ICU, where Windows' own must serve: $ICUS"; exit 1; }

# Qt parts AppKata doesn't use (it needs Core, Gui, Widgets, Qml, Quick, QuickControls2, Svg, Network)
I="$DIST/_internal/PySide6"
rm -rf "$I/translations" "$I/qml/QtQuick3D" "$I/qml/Qt3D" "$I/qml/QtMultimedia" "$I/qml/QtPdf" "$I/qml/QtQuick/Pdf" "$I/qml/QtCharts" \
       "$I/qml/QtDataVisualization" "$I/qml/QtSensors" "$I/qml/QtWebSockets" "$I/qml/QtTest" "$I/qml/QtQuick/VirtualKeyboard"
# Qt PDF's plugins come without its library (the wheel has no Qt6Pdf.dll), so they never load, and the
# notices leave out qtwebengine, the repository they're from (scripts/third_party_notices.py, QT_REPOS)
rm -f "$I"/Qt6Quick3D*.dll "$I"/Qt6Pdf*.dll "$I"/plugins/imageformats/qpdf.dll "$I"/Qt6VirtualKeyboard*.dll "$I"/opengl32sw.dll \
      "$I"/Qt6Charts*.dll "$I"/Qt6Multimedia*.dll "$I"/Qt6Sensors*.dll "$I"/Qt6Test*.dll
# AppKata's license and the notices of every part the build carries that others made, beside
# appkata.exe, where Setup installs them; the build stops if a library in it is a part they don't give
python3 "$HERE/scripts/third_party_notices.py" write windows "$DIST" "$HERE/build/windows/licenses"
python3 "$HERE/scripts/third_party_notices.py" check windows "$DIST"
echo "build/windows/dist/AppKata: $(du -sh "$DIST" | cut -f1)"

echo "== Inno Setup (Wine)"
# The image's Wine runs as its own user, uid 1000, which can write only where anyone may (it wrote
# into releases/ only for a host user of that same uid; on GitHub's runners, 1001, it was "Access
# denied"): Setup is written into a folder of its own, then moved into releases/.
mkdir -p "$HERE/build/windows/setup" && chmod 777 "$HERE/build/windows/setup"
docker run --rm -v "$HERE:/work" -w /work/packaging/windows "$INNOSETUP_IMAGE" "/DAppVersion=$VERSION" \
    "/O..\\..\\build\\windows\\setup" appkata.iss 2>&1 | tail -3
docker run --rm -v "$HERE:/src" "$PYWINE_IMAGE" chown -R "$(id -u):$(id -g)" /src/build/windows/setup >/dev/null 2>&1 || true
OUT="AppKata-$VERSION-setup.exe"
test -f "$HERE/build/windows/setup/$OUT" || { echo "Inno Setup wrote no $OUT"; exit 1; }
mv -f "$HERE/build/windows/setup/$OUT" "$HERE/releases/$OUT"
(cd "$HERE/releases" && sha256sum "$OUT" > "$OUT.sha256" && ls -l "$OUT" && cat "$OUT.sha256")
