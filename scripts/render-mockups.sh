#!/bin/sh
# Makes the mockups again: screenshots/mocks/<theme>/*.png and screenshots/src/svg/<theme>/*.svg, drawn by
# screenshots/src/render.js. It runs in a container, so the same tools draw them whoever runs it: the
# renderer measures its text with the fonts it finds and draws with resvg, and with another font or
# another resvg every image comes out different (CR1 #1024: the renderer's texts were changed and
# the images couldn't be made again, resvg and the Cantarell font being pinned nowhere).
#   scripts/render-mockups.sh [FILTER]     only the screens whose name holds FILTER (S14, A0)
# What draws them, each pinned (docs/build.md, "Pinned inputs"):
# - tier 1's Ubuntu 24.04 (NOBLE_IMAGE, by digest), with its own nodejs and its own Cantarell and
#   DejaVu Sans Mono (fonts-cantarell, fonts-dejavu-mono), as scripts/test-screenshot-text.sh takes
#   its tesseract;
# - @resvg/resvg-js and its linux-x64-gnu binary (RESVG_JS, packaging/versions.env): each the npm
#   registry's tarball of that version, checked against its integrity (the registry's sha512) before
#   it is unpacked. No npm runs: the package has no other dependency on Linux.
# Then look at what changed (git diff --stat screenshots) and run scripts/test-screenshot-text.sh.
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
. "$HERE/packaging/versions.env"
# The image's tag follows this recipe, so a pin that moves makes a new image; a failed build shows
# its own output. A tarball that isn't its integrity's stops the build: `test` fails the RUN.
_df="FROM $NOBLE_IMAGE
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs fonts-cantarell fonts-dejavu-mono curl ca-certificates >/dev/null
RUN set -e; cd /tmp; \\
    pinned() { curl -fsSL --retry 3 -o \"\$1.tgz\" \"https://registry.npmjs.org/@resvg/\$1/-/\$1-$RESVG_JS.tgz\"; \\
        test \"\$(sha512sum \"\$1.tgz\" | cut -d' ' -f1)\" = \"\$(printf %s \"\$2\" | sed 's/^sha512-//' | base64 -d | od -An -v -tx1 | tr -d ' \\n')\"; \\
        mkdir -p \"/opt/node_modules/@resvg/\$1\"; tar -xzf \"\$1.tgz\" -C \"/opt/node_modules/@resvg/\$1\" --strip-components=1; rm \"\$1.tgz\"; }; \\
    pinned resvg-js '$RESVG_JS_INTEGRITY'; pinned resvg-js-linux-x64-gnu '$RESVG_JS_LINUX_X64_GNU_INTEGRITY'
ENV NODE_PATH=/opt/node_modules"
IMG=appkata-mockups:$(printf '%s' "$_df" | sha256sum | cut -c1-12)
if ! docker image inspect "$IMG" >/dev/null 2>&1; then
    _log=$(mktemp)
    if ! printf '%s\n' "$_df" | timeout 600 docker build --progress=plain -t "$IMG" - >"$_log" 2>&1; then
        echo "render-mockups.sh: building $IMG failed or took over 10 minutes; docker build said:" >&2
        cat "$_log" >&2
        rm -f "$_log"
        exit 1
    fi
    rm -f "$_log"
fi
# only screenshots/ is the container's to write, and it reaches no network
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$HERE/screenshots:/src/screenshots" "$IMG" \
    node /src/screenshots/src/render.js "$@"
echo "made the mockups again: git diff --stat screenshots"
