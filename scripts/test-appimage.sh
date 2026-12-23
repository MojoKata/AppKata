#!/bin/sh
# Run the AppImage in a Linux Mint 22.3 container: --version, the screenshot tour on the demo data
# (scripts/demo_data.py), and
# --install-self from /tmp (R2.11.3.1): the copy, its stable link, the desktop entry
# and icons, and that the installed copy starts.
# Then what it takes from the host (R1.6; review 3, R3-31, R3-32): the libraries it needs
# against those R1.6 names (scripts/appimage_host_libs.py), and AppKata started on X11 and on Wayland
# in each R1.1 platform's desktop package set (scripts/appimage_desktop.sh): the tour runs offscreen and
# never loads the platform plugin a desktop session loads. Each desktop image (appkata-desktop-*, a few
# GB) is built once for its recipe, and again when the recipe changes.
# Every distribution's image is pinned by its digest in packaging/versions.env (JAMMY_IMAGE,
# NOBLE_IMAGE, MINT_IMAGE, LMDE_IMAGE), the ones CI's runs take.
# Then what AppKata uses of the AppImage: the trace step runs it the ways AppKata is used, under strace
# (scripts/appimage_trace.sh), and fails if a run used a file the build leaves out
# (packaging/appimage-trim.txt, scripts/appimage_trim.py). The untrimmed step, not run by default,
# does the same for a build that leaves nothing out (APPKATA_TRIM=0 scripts/build-appimage.sh) and
# lists the largest files no run used: the candidates for the list.
# Screenshots go to build/appimage-test/<image>/.
#   scripts/test-appimage.sh [DEMO_DATA_DIR]      APPIMAGE_STEPS="mint hostlibs desktops trace" picks steps
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
. "$HERE/packaging/versions.env"
"$HERE/coworker/bin/deps" register "$HERE"   # the coworker protocol (the coworker/ submodule, MojoKata/coworker): remembers AppKata, mentions what the host lacks
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$HERE/src/appkata_core/__init__.py")
APPIMG="AppKata-$VERSION-x86_64.AppImage"
DATA=$(cd "${1:-$HERE/build/tour-data}" && pwd)
[ -f "$HERE/releases/$APPIMG" ] || { echo "build it first: scripts/build-appimage.sh" >&2; exit 1; }
[ -f "$DATA/appkata.db" ] || { echo "no demo data in $DATA (scripts/demo_data.py build|sync|finish)" >&2; exit 1; }
STEPS=${APPIMAGE_STEPS:-mint hostlibs desktops trace}
fail=0
if case " $STEPS " in *" mint "*) true;; *) false;; esac; then
    image=$MINT_IMAGE name=mint22.3
    out="$HERE/build/appimage-test/$name"
    rm -rf "$out"; mkdir -p "$out"
    echo "== $image"
    if docker run --rm -e QT_QPA_PLATFORM=offscreen -e APPKATA_TOUR_THEMES=dark \
        -v "$HERE/releases:/r:ro" -v "$DATA:/data:ro" -v "$out:/out" "$image" sh -c "
            set -e
            grep PRETTY_NAME /etc/os-release
            /r/$APPIMG --appimage-extract-and-run --version
            cp -r /data /tmp/d
            APPKATA_DATA=/tmp/d XDG_DATA_HOME=/tmp/d/xdg /r/$APPIMG --appimage-extract-and-run --tour /out \
                --tour-only C01-catalog,A02-apps-detail,S02-trust-detail 2>&1 | grep -v '^qt.qpa' || true
            test -f /out/dark/C01-catalog.png && test -f /out/dark/S02-trust-detail.png
            cp /r/$APPIMG /tmp/$APPIMG
            export HOME=/tmp/home XDG_DATA_HOME=/tmp/home/.local/share APPKATA_DATA=/tmp/home/data
            mkdir -p \$HOME
            stable=\$(/tmp/$APPIMG --appimage-extract-and-run --install-self | tail -1)
            test \"\$stable\" = /tmp/home/bin/apps/appkata/AppKata.AppImage
            test -L \"\$stable\" && test -x /tmp/home/bin/apps/appkata/AppKata-$VERSION-x86_64.AppImage
            grep -q \"Exec=\\\"\$stable\\\" %U\" \$XDG_DATA_HOME/applications/appkata.desktop
            grep -q StartupWMClass=appkata \$XDG_DATA_HOME/applications/appkata.desktop
            test -s \$XDG_DATA_HOME/icons/hicolor/scalable/apps/appkata.svg
            test -s \$XDG_DATA_HOME/icons/hicolor/256x256/apps/appkata.png
            \"\$stable\" --appimage-extract-and-run --version
            echo install-self ok
            chown -R $(id -u):$(id -g) /out"
    then echo "   ok: $(ls "$out/dark" | tr '\n' ' ')"
    else echo "   FAILED"; fail=1
    fi
fi

# Each R1.1 distro's desktop, as its installer lays it down (recommends included), with the package
# list taken before the test's own tools (Xvfb, xwininfo, a Wayland compositor) go in.
# name | how to install the desktop | the tools | how to list the packages
# (each one's base image, by its digest, is desktop_image's to name)
DESKTOPS="ubuntu22.04|apt ubuntu-desktop-minimal|xvfb x11-utils weston|dpkg
ubuntu24.04|apt ubuntu-desktop-minimal|xvfb x11-utils weston|dpkg
mint22.3|apt mint-meta-cinnamon|xvfb x11-utils weston|dpkg
lmde7|apt mint-meta-cinnamon|xvfb x11-utils weston|dpkg"
# Desktops where AppKata doesn't start yet, as name:finding: reported, not failed. One that starts
# now fails the run, so the list shrinks
STILL_FAILING=""
# desktop_image <name>: the image appkata-desktop-<name>, built once for its recipe and tagged by the
# recipe's hash, as scripts/lib-tier1.sh tags tier 1's: a pin that moves makes a new image, never
# reuses the old. Sets IMG.
desktop_image() {
    case $1 in
        ubuntu22.04) BASE=$JAMMY_IMAGE ;;
        ubuntu24.04) BASE=$NOBLE_IMAGE ;;
        mint22.3)    BASE=$MINT_IMAGE ;;
        lmde7)       BASE=$LMDE_IMAGE ;;
        *) echo "no base image for the desktop $1" >&2; return 1 ;;
    esac
    line=$(echo "$DESKTOPS" | grep "^$1|")
    how=$(echo "$line" | cut -d'|' -f2) tools=$(echo "$line" | cut -d'|' -f3)
    case $how in
        # retries: a fetch the mirror drops mid-download (a GB of packages) is tried again, not the build
        apt*) install="apt-get -o Acquire::Retries=3 update -qq && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y -qq ${how#apt } >/dev/null"
              list="dpkg-query -W -f '\${Package}\\n' > /desktop-packages.txt"
              more="DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y -qq $tools >/dev/null" ;;
    esac
    _df="FROM $BASE
RUN $install
RUN $list
RUN $more"
    IMG=appkata-desktop-$1:$(printf '%s\n' "$_df" | sha256sum | cut -c1-12)
    docker image inspect "$IMG" >/dev/null 2>&1 && return 0
    echo "== building $IMG (once)"
    # the build's log, apt's errors in it, is kept and its end shown when the build fails
    mkdir -p "$HERE/build/appimage-test"; log="$HERE/build/appimage-test/desktop-$1-build.log"
    printf '%s\n' "$_df" | docker build --progress=plain -t "$IMG" - > "$log" 2>&1 ||
        { tail -n 25 "$log"; echo "building $IMG failed: $log"; return 1; }
}

if case " $STEPS " in *" hostlibs "*) true;; *) false;; esac; then
    echo "== what the AppImage takes from the host (scripts/appimage_host_libs.py)"
    run="$HERE/build/appimage-test/hostlibs" appdir="$HERE/build/appimage-test/appdir"
    rm -rf "$run" "$appdir"; mkdir -p "$run" "$appdir"
    (cd "$appdir" && "$HERE/releases/$APPIMG" --appimage-extract >/dev/null)
    desktop_image mint22.3
    docker run --rm -v "$HERE/releases:/r:ro" -v "$DATA:/data:ro" -v "$HERE/scripts/appimage_probe.sh:/probe.sh:ro" \
        -v "$run:/out" "$IMG" sh -c "sh /probe.sh /r/$APPIMG; chown -R $(id -u):$(id -g) /out"
    sed -n 's/^failed: /   a plugin the probe could not load: /p' "$run/probe.log"
    python3 "$HERE/scripts/appimage_host_libs.py" "$appdir/squashfs-root" "$run" || fail=1
fi

if case " $STEPS " in *" desktops "*) true;; *) false;; esac; then
    for name in $(echo "$DESKTOPS" | cut -d'|' -f1); do
        desktop_image "$name"
        echo "== $name desktop"
        docker run --rm -v "$HERE/releases:/r:ro" -v "$HERE/scripts/appimage_desktop.sh:/desktop.sh:ro" \
            "$IMG" sh /desktop.sh "/r/$APPIMG" | sed 's/^/   /' | tee "$HERE/build/appimage-test/desktop-$name.txt"
        listed=$(echo " $STILL_FAILING " | grep -o " $name:[^ ]*" || true)
        if grep -q FAILED "$HERE/build/appimage-test/desktop-$name.txt"; then
            if [ -n "$listed" ]; then echo "   listed: ${listed#*:}"; else fail=1; fi
        elif [ -n "$listed" ]; then
            echo "   starts now: take $name off STILL_FAILING"; fail=1
        fi
    done
fi
trace() {      # trace <AppImage> <out> [AppDir]: the trace runs, then the check of them
    desktop_image mint22.3
    rm -rf "$2"; mkdir -p "$2"
    docker run --rm --cap-add SYS_PTRACE --security-opt seccomp=unconfined -v "$(dirname "$1"):/r:ro" -v "$DATA:/data:ro" \
        -v "$HERE/scripts/appimage_trace.sh:/trace.sh:ro" -v "$2:/out" "$IMG" \
        sh -c "sh /trace.sh /r/$(basename "$1") > /out/runs.txt 2>&1; chown -R $(id -u):$(id -g) /out"
    sed 's/^/   /' "$2/runs.txt"
    st=0; python3 "$HERE/scripts/appimage_trim.py" check "$2" ${3:+"$3"} > "$2/check.txt" || st=$?
    sed 's/^/   /' "$2/check.txt"
    # and each run as it should end: the sessions still running when stopped (143), the probes'
    # dialogs and TLS working, no traceback (the tours end 1 on a layout fault, test-layout.sh's to judge)
    for want in "fresh: exit 0" "x11: exit 143" "wayland: exit 143" "version: exit 0" "install-self: exit 0" \
                "probe-plugins: exit 0" "probe-dialogs-qt: exit 0" "probe-dialogs-gtk: exit 0" \
                "probe-dialogs-wayland: exit 0" "tls: True openssl"; do
        grep -qx "$want" "$2/runs.txt" || { echo "   not as it should be: $want"; st=1; }
    done
    [ "$(grep -c '^dialogs: loaded$' "$2/runs.txt")" = 3 ] || { echo "   a dialog probe didn't load"; st=1; }
    grep -q "^screens offscreen: [1-9]" "$2/runs.txt" && grep -q "^screens x11: [1-9]" "$2/runs.txt" || { echo "   a tour saved no screen"; st=1; }
    ! grep -l "^Traceback" "$2"/log-*.txt 2>/dev/null | sed 's/^/   a traceback in /' | grep . || st=1
    return $st
}
if case " $STEPS " in *" trace "*) true;; *) false;; esac; then
    echo "== what AppKata uses of the AppImage (scripts/appimage_trace.sh, packaging/appimage-trim.txt)"
    out="$HERE/build/appimage-test/trace"
    trace "$HERE/releases/$APPIMG" "$out" || fail=1
fi
if case " $STEPS " in *" untrimmed "*) true;; *) false;; esac; then
    whole="$HERE/build/AppKata-$VERSION-untrimmed-x86_64.AppImage"
    [ -f "$whole" ] || { echo "build it first: APPKATA_TRIM=0 scripts/build-appimage.sh" >&2; exit 1; }
    echo "== what AppKata uses of a build that leaves nothing out"
    out="$HERE/build/appimage-test/trace-untrimmed"
    rm -rf "$out.appdir" && mkdir -p "$out.appdir" && (cd "$out.appdir" && "$whole" --appimage-extract >/dev/null)
    trace "$whole" "$out" "$out.appdir/squashfs-root" || fail=1
fi
exit $fail
