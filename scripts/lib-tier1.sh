# Sourced: tier1_setup HERE -- the container tier 1 runs in (an Ubuntu 24.04 image, appkata-tier1),
# and the release's Python and PySide6 for it (packaging/versions.env), made once. Sets IMG, SITE
# (PySide6, for PYTHONPATH) and PYT (the Python, a path under HERE).
#
# A run of the tests in it gives the container's user a runtime folder (`--tmpfs /run/user/<uid>`,
# in scripts/test-tier1.sh and scripts/test-mutate.sh), as a desktop's login gives every user
# AppKata has: gpg keeps a home's sockets there, however long the home's path is. Where a user has
# none gpg keeps them in the home, and a socket's name of 107 bytes or more is refused: a home of 87
# bytes can start no agent, and one of 95 fails AppKata's own runs, which start none. The
# container's user is a number, with no login, and the tests' homes are in the run's temp place,
# whose path is the checkout's (tests/conftest.py, "a gpg home's sockets"; docs/testing.md, "Where
# a run's temp content goes"). The folder is memory, gone with the container.
tier1_setup() {
    . "$1/packaging/versions.env"
    PYT=$(sh "$1/scripts/python-standalone.sh")
    # what Qt's offscreen platform and the tests need from a desktop system (Ubuntu 24.04's glibc 2.39),
    # and Nimbus Sans as the sans-serif font, the default where
    # the committed Linux screenshots were first taken; libfaketime, for the suite run at a set time
    # (APPKATA_CLOCK, scripts/test-clock.sh). The image's tag follows this recipe, so a change makes a
    # new image.
    _df="FROM $NOBLE_IMAGE"'
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git gnupg openssh-client libgl1 libegl1 libxkbcommon0 libfontconfig1 libdbus-1-3 libglib2.0-0t64 fonts-dejavu-core fonts-urw-base35 fontconfig python3 python3-gi zip unzip xz-utils file ca-certificates libfaketime >/dev/null
RUN printf "<?xml version=\"1.0\"?><!DOCTYPE fontconfig SYSTEM \"fonts.dtd\"><fontconfig><alias><family>sans-serif</family><prefer><family>Nimbus Sans</family></prefer></alias></fontconfig>\n" > /etc/fonts/local.conf && fc-match sans-serif | grep -q "Nimbus Sans"'
    IMG=appkata-tier1:$(printf '%s' "$_df" | sha256sum | cut -c1-12)
    # The build is quiet but bounded: on 2026-11-19 apt-get stalled on GitHub's runners and the job
    # sat silent for its whole 30 minutes. A build takes a minute at most, so ten fail it, and a
    # failure shows the build's own output (which mirror, which package).
    if ! docker image inspect "$IMG" >/dev/null 2>&1; then
        _log=$(mktemp)
        if ! printf '%s\n' "$_df" | timeout 600 docker build --progress=plain -t "$IMG" - >"$_log" 2>&1; then
            echo "tier1: building $IMG failed or took over 10 minutes; docker build said:" >&2
            cat "$_log" >&2
            rm -f "$_log"
            return 1
        fi
        rm -f "$_log"
    fi
    SITE="$1/build/pyside-$PYSIDE-py$PY_SERIES"
    if [ ! -d "$SITE/PySide6" ]; then
        echo "== PySide6-Essentials $PYSIDE for Python $PY_SERIES" >&2
        rm -rf "$SITE.part" && mkdir -p "$SITE.part"
        docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$1:$1:ro" -v "$SITE.part:/site" "$IMG" \
            "$PYT" -m pip install -q --no-deps --disable-pip-version-check --target /site "PySide6-Essentials==$PYSIDE" "shiboken6==$PYSIDE"
        rm -rf "$SITE" && mv "$SITE.part" "$SITE"
    fi
}
