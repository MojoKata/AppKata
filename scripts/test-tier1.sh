#!/bin/sh
# Tier 1 -- the whole local suite (tests/) -- in a container, on the Python and the PySide6 the
# release carries (packaging/versions.env, R1.2), whatever this machine has: PySide6 6.10
# and later need glibc 2.34, which a RHEL 8 host lacks. Extra args go to pytest. The environment
# can override PY_SERIES and PYSIDE to try others; the container is given the PYSIDE it was set up
# with, which the tests hold their PySide6 to (tests/test_backend.py). A skip tests/skips/tier1.txt
# doesn't list fails the run (tests/conftest.py).
#
# CI runs it in parts, and measured (docs/github-workflows.md): APPKATA_PART=k/n runs part k of n
# (tests/parts.py); APPKATA_COVERAGE=1 runs the tests under coverage.py (pyproject.toml,
# [tool.coverage.run]), which writes its data to build/tier1/coverage/; APPKATA_DURATIONS=1 writes
# what each test took to build/tier1/durations.json.
#
# When and where it runs (scripts/test-clock.sh; issue #13, tests that passed or failed by the hour):
# APPKATA_CLOCK=HH:MM (the next time it's that, UTC) or 'YYYY-MM-DD HH:MM' (in the future) moves every
# process's clock there (libfaketime, by an offset: the clock still runs, and the processes the tests
# start share it); APPKATA_TZ=a POSIX TZ ('XST-14' is UTC+14) sets the time zone, UTC otherwise.
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
"$HERE/coworker/bin/deps" register "$HERE"   # the coworker protocol (the coworker/ submodule, MojoKata/coworker): remembers AppKata, mentions what the host lacks
. "$HERE/scripts/lib-tier1.sh"
tier1_setup "$HERE"
CPY="/src${PYT#"$HERE"}"
FAKETIME=
if [ -n "${APPKATA_CLOCK:-}" ]; then
    now=$(date -u +%s)
    case $APPKATA_CLOCK in
        *-*) to=$(date -u -d "$APPKATA_CLOCK" +%s) ;;
        *) to=$(date -u -d "$(date -u +%F) $APPKATA_CLOCK" +%s) && { [ "$to" -gt "$now" ] || to=$((to + 86400)); } ;;
    esac || { echo "test-tier1.sh: APPKATA_CLOCK=$APPKATA_CLOCK isn't a time" >&2; exit 2; }
    # ahead only: libfaketime moves the monotonic clock too, which mustn't go below zero
    [ "$to" -gt "$now" ] || { echo "test-tier1.sh: APPKATA_CLOCK=$APPKATA_CLOCK is in the past" >&2; exit 2; }
    FAKETIME=+$((to - now))
    echo "== the clock at $(date -u -d "@$to" '+%Y-%m-%d %H:%M') UTC${APPKATA_TZ:+, TZ=$APPKATA_TZ}" >&2
fi
export FAKETIME APPKATA_TZ="${APPKATA_TZ:-}" APPKATA_PART="${APPKATA_PART:-}" APPKATA_COVERAGE="${APPKATA_COVERAGE:-}" APPKATA_DURATIONS="${APPKATA_DURATIONS:-}"
# what a measured run writes, in build/tier1/ (/out in the container): coverage/ and durations.json
OUT="$HERE/build/tier1"
mkdir -p "$OUT"
# The run's temp place is the checkout's temp/tests (tests/conftest.py, docs/testing.md "Where a run's temp
# content goes"): pytest's own folders, Python's tempfile and the programs the tests start, by TMPDIR. The
# container sees the checkout read-only, so that one folder is mounted over it, writable, at the same path.
TESTS_TEMP="$HERE/temp/tests"
mkdir -p "$TESTS_TEMP"
[ -z "$APPKATA_COVERAGE" ] || { rm -rf "$OUT/coverage" && mkdir "$OUT/coverage"; }
tier1_user "$HERE"
# --tmpfs: the runtime folder of the container's user, where gpg keeps a home's sockets; PASSWD and GROUP: the user database
# with that user in it, whose home is the HOME given here, without which OpenSSH doesn't start, and the group database with its group (scripts/lib-tier1.sh).
exec docker run --rm --user "$(id -u):$(id -g)" --tmpfs "/run/user/$(id -u):mode=700,uid=$(id -u),gid=$(id -g)" -v "$PASSWD:/etc/passwd:ro" -v "$GROUP:/etc/group:ro" -e HOME=/tmp/home -e QT_QPA_PLATFORM=offscreen -e PYTHONDONTWRITEBYTECODE=1 \
    -e APPKATA_SKIPS="${APPKATA_SKIPS-tier1}" -e PYSIDE="$PYSIDE" -e FAKETIME -e APPKATA_TZ -e APPKATA_PART -e APPKATA_COVERAGE -e APPKATA_DURATIONS \
    -e TMPDIR=/src/temp/tests \
    -v "$HERE:/src:ro" -v "$TESTS_TEMP:/src/temp/tests" -v "$SITE:/site:ro" -v "$OUT:/out" "$IMG" sh -c \
    'if [ -n "$FAKETIME" ]; then export LD_PRELOAD=/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1; else unset FAKETIME; fi
    if [ -n "$APPKATA_TZ" ]; then export TZ="$APPKATA_TZ"; fi
    [ -n "$APPKATA_PART" ] || unset APPKATA_PART
    if [ -n "$APPKATA_DURATIONS" ]; then export APPKATA_DURATIONS=/out/durations.json; else unset APPKATA_DURATIONS; fi
    run="-m pytest"
    if [ -n "$APPKATA_COVERAGE" ]; then run="-m coverage run -m pytest" && export COVERAGE_FILE=/out/coverage/.coverage; fi
    mkdir -p "$HOME" && cd /src && echo "Python $('"$CPY"' -c "import sys; print(sys.version.split()[0])"), PySide6 $(PYTHONPATH=/site '"$CPY"' -c "import PySide6; print(PySide6.__version__)")${APPKATA_PART:+, part $APPKATA_PART}${APPKATA_COVERAGE:+, measured}" && PYTHONPATH=/src/src:/site exec '"$CPY"' $run -q -p no:cacheprovider tests/ "$@"' sh "$@"
