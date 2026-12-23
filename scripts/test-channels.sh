#!/bin/sh
# Package channels end to end (R16) in containers, one per package manager: installs,
# updates, refusals, adopting and uninstalling through apt (command line, and PackageKit in one
# run), and a local Flatpak remote. Needs Docker; flatpak needs --privileged inside Docker
# (bubblewrap makes namespaces). No test needs Flathub. The dnf runs (Fedora, Rocky) retired with
# RPM support (R1.1; docs/testing.md) and come back with it.
# Each image is pinned by its digest in packaging/versions.env (NOBLE_IMAGE, MINT_IMAGE).
# Usage: scripts/test-channels.sh [ubuntu|ubuntu-pk|mint ...]   (default: all)
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
. "$HERE/packaging/versions.env"
"$HERE/coworker/bin/deps" register "$HERE"   # the coworker protocol (the coworker/ submodule, MojoKata/coworker): remembers AppKata, mentions what the host lacks
RUNS=${*:-ubuntu ubuntu-pk mint}
fail=0

apt_setup='export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null && apt-get install -y -qq python3 flatpak dpkg-dev apt-utils util-linux >/dev/null'

for run in $RUNS; do
    case $run in
        ubuntu)    image=$NOBLE_IMAGE; setup=$apt_setup; args="--manager apt --pkg hello" ;;
        ubuntu-pk) image=$NOBLE_IMAGE
                   setup="$apt_setup && apt-get install -y -qq packagekit dbus >/dev/null && mkdir -p /run/dbus && dbus-daemon --system --fork && (/usr/libexec/packagekitd >/tmp/pk.log 2>&1 &) && sleep 2"
                   args="--manager apt --pkg hello --packagekit --no-local --no-flatpak" ;;
        mint)      image=$MINT_IMAGE; setup=$apt_setup; args="--manager apt --pkg hello --no-flatpak" ;;
        *) echo "unknown run: $run" >&2; exit 2 ;;
    esac
    echo "== $run ($image)"
    if docker run --rm --privileged -v "$HERE:/src:ro" "$image" sh -c "
            set -e
            $setup
            python3 /src/scripts/channels_e2e.py $args"
    then echo "   ok"
    else echo "   FAILED"; fail=1
    fi
done
exit $fail
