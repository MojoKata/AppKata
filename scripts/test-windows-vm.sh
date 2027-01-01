#!/bin/sh
# Install the latest Windows build in the shared Windows VM and check it (docs/build.md § Windows):
# a per-user install with no UAC prompt, the appkata:// handler, the Start-menu shortcut, an
# uninstall; then (with --shots) the screenshot tour into screenshots/windows/{dark,light}.
# --tests runs the unit tests with Python on Windows (pytest's whole output: build/windows-tests.txt);
# --e2e installs and uninstalls real apps from
# GitHub through AppKata's own code (scripts/windows_e2e.py; it leaves Git for Windows installed).
#   scripts/test-windows-vm.sh [--tests] [--e2e] [--shots] [--tour-only A01-apps,C01-catalog] [--keep-vm]
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
. "$HERE/packaging/versions.env"          # PY_SERIES, PYSIDE (R1.2)
# The VM is shared with the machine's other projects through the coworker protocol (the coworker/ submodule, MojoKata/coworker;
# installed in ${COWORKER_HOME:-~/coworker}): "vms run" claims it with what .coworker/deps.json says
# AppKata needs of it (Windows 10 Pro 22H2), waits for another project's run, starts it if it's down,
# checks the guest, exports how to reach it (VM_SSH_*), and stops it after if this run started it
# (--keep-vm: leave it running, for runs back to back).
WINDOWS_VM=${WINDOWS_VM:-win10}
if [ -z "${COWORKER_VM_LOCKED:-}" ]; then
    KEEP=""; for a; do [ "$a" = --keep-vm ] && KEEP=--keep-vm; done
    exec "$HERE/coworker/bin/vms" run "$WINDOWS_VM" "$HERE" $KEEP -- sh "$0" "$@"
fi
R="$VM_SSH_USER@$VM_SSH_HOST"
# Every step below writes in build/ (the tests' sources, the Python, a limited run's script, pytest's output), and
# only some made it: in a checkout with none, --tests failed at build/src-tests.zip whenever the VM's Python was
# current, which is the one step that made the folder on its way (CR1, #1001).
mkdir -p "$HERE/build"
SHOTS=0; ONLY=""; TESTS=0; E2E=0
while [ $# -gt 0 ]; do
    case "$1" in
        --shots) SHOTS=1 ;;
        --tests) TESTS=1 ;;
        --e2e) E2E=1 ;;
        --tour-only) ONLY=$2; shift ;;
        --keep-vm) ;;                   # vms run's (above)
        *) echo "unknown option: $1"; exit 2 ;;
    esac
    shift
done
SETUP=$(ls -t "$HERE"/releases/AppKata-*-setup.exe | head -1)
S=$(basename "$SETUP")
OPTS="-q -i $VM_SSH_KEY -o StrictHostKeyChecking=no -o UserKnownHostsFile=$VM_KNOWN_HOSTS -o BatchMode=yes"
SSH="ssh $OPTS -p $VM_SSH_PORT $R"
SCP="scp $OPTS -P $VM_SSH_PORT"
D=C:/Users/Public/appkata-test
# The copy of the sources that --tests and --e2e run in is under the VM account's own profile, not under $D. A
# run's temp place is in its checkout (temp\tests: tests/conftest.py), so a test's folders are below the copy,
# and three tests of tests/test_windows.py ask of a folder for everyone's apps that no other account can rename
# or replace a folder above it: every folder from C:\Users\Public down gives each signed-in user (INTERACTIVE)
# the right to, and the three failed there from the day the temp place moved (ef113e9; #1057's Windows VM run
# on d815afc). A profile is its account's, the system's and the administrators' alone. PowerShell reads the
# name where it runs: the VM's own, whatever the account's folder is called.
P='$env:USERPROFILE/appkata-test'
UNINST='HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E3B9C51-6A2D-4F7E-B1C4-3D5A7E9F0B12}_is1'
APP='$env:LOCALAPPDATA\Programs\AppKata'
run() { $SSH "$1" 2>&1 | tr -d '\r' | grep -v '^$' || true; }
limited() {   # limited <powershell> [seconds]: run it in the console session, not elevated (as a normal user)
    { echo '& {'; printf '%s\n' "$1"; echo "} *> $D/limited-out.txt"; echo "New-Item $D/limited-done.txt | Out-Null"; } \
        > "$HERE/build/limited.ps1"
    $SCP "$HERE/build/limited.ps1" "$R:$D/limited.ps1"
    run "Remove-Item $D/limited-out.txt, $D/limited-done.txt -ErrorAction SilentlyContinue
         schtasks /create /tn AppKataLimited /tr 'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $D/limited.ps1' /sc once /st 23:59 /ru $VM_SSH_USER /it /rl LIMITED /f | Out-Null
         schtasks /run /tn AppKataLimited | Out-Null
         for (\$i = 0; \$i -lt ${2:-300} -and -not (Test-Path $D/limited-done.txt); \$i++) { Start-Sleep 1 }
         schtasks /delete /tn AppKataLimited /f | Out-Null"
}
expect() {   # expect <output> <text>: fail unless the output contains the text
    echo "$1" | grep -q -- "$2" || { echo "FAIL: expected \"$2\""; exit 1; }
}


PY=C:/Users/Public/appkata-py/python/python.exe
if [ "$TESTS" = 1 ] || [ "$E2E" = 1 ]; then
    # The tests run on the Python the release carries (R1.2): python-build-standalone's
    # Windows build of PYTHON_BUILD, checked against PYTHON_WINDOWS_SHA256, with pytest as every tier
    # pins it, colorama (pytest's on Windows), truststore as build-windows.sh pins it and google-re2
    # as GOOGLE_RE2 does (AppKata's code runs download filters on it). The VM keeps
    # them, with what they were made from in pin.txt; a pin that moves makes them again.
    TRUSTSTORE=$(sed -n 's/^TRUSTSTORE=//p' "$HERE/scripts/build-windows.sh")
    PIN="$PYTHON_BUILD $PYTEST colorama==0.4.6 truststore==$TRUSTSTORE google-re2==$GOOGLE_RE2"
    if [ "$(run "Get-Content C:/Users/Public/appkata-py/pin.txt -ErrorAction SilentlyContinue")" != "$PIN" ]; then
        echo "== Python $PYTHON_BUILD for the tests"
        C="$HERE/build/winpy"; mkdir -p "$C"
        NAME=cpython-$PYTHON_BUILD-x86_64-pc-windows-msvc-install_only.tar.gz
        if ! echo "$PYTHON_WINDOWS_SHA256  $C/$NAME" | sha256sum -c --quiet >/dev/null 2>&1; then
            curl -fsSL -o "$C/$NAME.part" \
                "https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_BUILD#*+}/$(echo "$NAME" | sed 's/+/%2B/')"
            echo "$PYTHON_WINDOWS_SHA256  $C/$NAME.part" | sha256sum -c --quiet ||
                { echo "FAIL: $NAME isn't the file packaging/versions.env pins"; exit 1; }
            mv "$C/$NAME.part" "$C/$NAME"
        fi
        run "Remove-Item -Recurse -Force C:/Users/Public/appkata-py -ErrorAction SilentlyContinue
             New-Item -ItemType Directory -Force $D, C:/Users/Public/appkata-py | Out-Null"
        $SCP "$C/$NAME" "$R:$D/py.tar.gz"
        run "tar -xzf $D/py.tar.gz -C C:/Users/Public/appkata-py
             & $PY -m pip install -q --no-deps --disable-pip-version-check $PYTEST colorama==0.4.6 truststore==$TRUSTSTORE google-re2==$GOOGLE_RE2 2>&1 | Select-String -NotMatch 'WARNING|PATH'
             Set-Content C:/Users/Public/appkata-py/pin.txt '$PIN'"
    fi
    V=$(run "& $PY -c 'import platform; print(platform.python_version())'")
    [ "$V" = "${PYTHON_BUILD%%+*}" ] || { echo "FAIL: the tests' Python is $V, the release's ${PYTHON_BUILD%%+*}"; exit 1; }
    echo "== copy the sources"
    # what the tests read: every file git lists but the screenshots' images (100 MB, which no test
    # reads), a submodule's files among them. Only five paths went once, then seven, and each time a
    # test reading another file failed there: GENESIS.md, and then agents/skills/pr-stack/same_tree.py
    # (#1057's Windows VM run). `git ls-files -co` names a submodule as one entry, its folder, so the
    # copy had agents/ and coworker/ empty; --recurse-submodules names each one's files, and git
    # allows it only for tracked files (no -o), so the list is the two listings together.
    (cd "$HERE" && rm -f build/src-tests.zip && { git ls-files -co --exclude-standard; git ls-files --recurse-submodules; } | sort -u |
        grep -v -e '/__pycache__/' -e '\.egg-info/' -e '^screenshots/.*\.png$' | zip -q build/src-tests.zip -@)
    $SCP "$HERE/build/src-tests.zip" "$R:$D/src.zip"
    # (an earlier run's copy, and one from when the copy was under $D)
    run "Remove-Item -Recurse -Force $P/src, $D/src -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force $P | Out-Null; Expand-Archive $D/src.zip $P/src"
fi
if [ "$E2E" = 1 ]; then
    echo "== installing real apps (scripts/windows_e2e.py)"
    OUT=$(run "cd $P/src; & $PY scripts/windows_e2e.py")
    echo "$OUT"
    expect "$OUT" "PASS"
fi
if [ "$TESTS" = 1 ]; then
    echo "== unit tests on Windows"
    # What pytest wrote is kept whole (build/windows-tests.txt) and shown from its short summary on:
    # every failure's line, then the totals; the step is judged by pytest's own exit status. It kept
    # the last 25 lines pytest wrote and judged those, so a run with more failures than that showed
    # none of the first ones. And the run of 2026-12-23 showed no line at all and failed with
    # 'expected " passed"': ssh had not connected. The VM started with its clock 8 hours fast (this
    # machine's UTC, read as Pacific time), and that time Windows' time service set it right in the
    # middle of the run. From then on the VM's sshd refused every new connection from this machine
    # ("drop connection ... penalty: connections without attempting authentication": the penalty it
    # keeps against an address whose connections close without signing in, as a probe of the VM's
    # port does every 30 seconds), this step's among them. coworker#7 (in coworker 7a2695c) has the
    # VM read its clock as UTC and its sshd keep no such penalty against this machine; the step
    # still says what ssh said, for whatever else stops a connection. `run` drops ssh's exit status and ssh is
    # asked to be quiet, so the step had nothing to say. Here ssh isn't quiet, and its own exit
    # status and words are kept and said, apart from pytest's. And the step makes one connection:
    # pytest's output comes back through it, so a run in which the clock is set while the tests
    # run still gets its answer.
    T="$HERE/build/windows-tests.txt"
    mkdir -p "$HERE/build"; rm -f "$T" "$T.ssh" "$T.part"
    ANSWERED=0
    ssh ${OPTS#-q } -p "$VM_SSH_PORT" "$R" "cd $P/src; \$env:Path = 'C:/Program Files/Git/cmd;' + \$env:Path; \$env:APPKATA_SKIPS = 'windows'
          & $PY -m pytest -q -p no:cacheprovider 2>&1 | ForEach-Object { [string]\$_ }
          'pytest exit: ' + \$LASTEXITCODE
          exit 0" > "$T.part" 2> "$T.ssh" || ANSWERED=$?
    CODE=$(tr -d '\r' < "$T.part" | sed -n 's/^pytest exit: //p' | tail -n 1)
    tr -d '\r' < "$T.part" | grep -v '^pytest exit: ' > "$T" || true
    rm -f "$T.part"
    if [ "$ANSWERED" != 0 ] || [ -z "$CODE" ] || [ ! -s "$T" ]; then
        echo "FAIL: the tests didn't run to their end in the VM: ssh's exit status $ANSWERED, pytest's '$CODE', and what ssh said:"
        cat "$T.ssh"
        [ "$ANSWERED" != 255 ] || echo "(255: ssh didn't reach the VM, or lost it. One cause seen: Windows set the VM's clock during the run, and its sshd refuses new connections from then until the VM starts again. Run this once more)"
        [ ! -s "$T" ] || { echo "and the end of what pytest wrote:"; tail -n 40 "$T"; }
        exit 1
    fi
    if grep -q "short test summary info" "$T"; then sed -n '/short test summary info/,$p' "$T"; else tail -n 25 "$T"; fi
    echo "pytest's exit status: $CODE (its whole output: build/windows-tests.txt)"
    OUT=$(tail -n 1 "$T")
    expect "$OUT" " passed"
    if [ "$CODE" != 0 ] || echo "$OUT" | grep -q " failed\| error"; then echo "FAIL: unit tests"; exit 1; fi
fi

echo "== copy $S"
run "New-Item -ItemType Directory -Force $D | Out-Null"
$SCP "$SETUP" "$R:$D/"

echo "== install for the current user (no UAC prompt)"
# The VM's SSH session is elevated: run Setup in the console session with a limited token,
# as a normal user would, so a per-user install that needs no administrator rights is proven.
limited "\$p = Start-Process -Wait -PassThru $D/$S -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/CURRENTUSER'
         'setup exit: ' + \$p.ExitCode"
OUT=$(run "Get-Content $D/limited-out.txt
     'exe: ' + (Test-Path \"$APP\\appkata.exe\")
     'qml: ' + (Test-Path \"$APP\\_internal\\appkata\\qml\\Main.qml\")
     'licenses: ' + (Test-Path \"$APP\\LICENSE.txt\") + ' ' + (Test-Path \"$APP\\THIRD-PARTY-NOTICES.txt\")
     \$u = Get-ItemProperty '$UNINST' -ErrorAction SilentlyContinue
     'uninstall entry: ' + [bool]\$u + ' ' + \$u.DisplayVersion + ' ' + \$u.InstallLocation
     'machine entry: ' + (Test-Path ('$UNINST' -replace 'HKCU','HKLM'))
     'link handler: ' + (Get-ItemProperty 'HKCU:\Software\Classes\appkata\shell\open\command').'(default)'
     'shortcut: ' + (Test-Path \"\$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\AppKata.lnk\")")
echo "$OUT"
expect "$OUT" "setup exit: 0"
expect "$OUT" "exe: True"
expect "$OUT" "qml: True"
expect "$OUT" "licenses: True True"
expect "$OUT" "uninstall entry: True"
expect "$OUT" "machine entry: False"
expect "$OUT" "appkata.exe\" -- \"%1\""
expect "$OUT" "shortcut: True"

echo "== it starts"
# a windowed exe has no stdout: check it runs and exits cleanly
OUT=$(run "\$p = Start-Process -Wait -PassThru \"$APP\\appkata.exe\" -ArgumentList '--version'; 'version exit: ' + \$p.ExitCode")
echo "$OUT"
expect "$OUT" "version exit: 0"

if [ "$SHOTS" = 1 ]; then
    # ------------------------------------------------------------------ screenshots
    # The demo data (scripts/demo_data.py) holds absolute Linux paths; a copy is rewritten for the VM.
    echo "== screenshots"
    TD="$HERE/build/tour-data"
    test -f "$TD/appkata.db" || { echo "no demo data: see docs/build.md (scripts/demo_data.py)"; exit 1; }
    # stage sets the screens' times by this machine's clock and the tour shows them by the VM's: the
    # two must agree (review 3, R3-30: Windows read the VM's clock as Pacific time, 7 hours fast).
    # Set it from this machine's, for this run only: the VM's own settings are left as they are
    run "Set-Date ([DateTimeOffset]::FromUnixTimeSeconds($(date +%s)).LocalDateTime) | Out-Null"
    VMNOW=$(run "[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()")
    SKEW=$(( VMNOW - $(date +%s) ))
    echo "VM clock: ${SKEW#-} s $([ "$SKEW" -lt 0 ] && echo behind || echo ahead)"
    [ "${SKEW#-}" -le 60 ] || { echo "FAIL: the VM's clock is ${SKEW#-} s off this machine's"; exit 1; }
    # the minimum age and the sync times, as of now (R3-24); the Audit's days in the VM's time zone,
    # which the tour shows them in
    python3 "$HERE/scripts/demo_data.py" stage "$TD" --utc-offset "$(run "(Get-Date).ToString('zzz')")"
    python3 "$HERE/scripts/demo_data.py" check "$TD"  # no failed sync, and what screenshots/README.md says each screen shows
    W="$HERE/build/windows-tour"
    rm -rf "$W"; mkdir -p "$W"; cp -a "$TD" "$W/tour-data"; rm -rf "$W/tour-data/logs"
    python3 - "$W/tour-data" "$TD" "$D/tour-data" <<'PY'
import os, sqlite3, sys
copy, linux, win = sys.argv[1:]
db = sqlite3.connect(os.path.join(copy, "appkata.db"))
for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
    cols = [r[1] for r in db.execute(f"PRAGMA table_info({t})") if r[2].upper() in ("TEXT", "")]
    if t == "audit":
        db.execute("DROP TRIGGER IF EXISTS audit_no_update")    # the copy only; triggers are recreated on open
    for c in cols:
        try:
            db.execute(f"UPDATE {t} SET {c}=replace({c}, ?, ?) WHERE {c} LIKE ?", (linux, win, f"%{linux}%"))
        except sqlite3.DatabaseError as e:
            print(f"{t}.{c}: {e}")
db.commit()
p = os.path.join(copy, "gui.json")
text = open(p).read().replace(linux, win)
open(p, "w").write(text)
PY
    (cd "$W" && rm -f tour-data.zip && python3 -c "import shutil; shutil.make_archive('tour-data', 'zip', '.', 'tour-data')")
    run "Remove-Item -Recurse -Force $D/tour-data, C:/shots/appkata -ErrorAction SilentlyContinue"
    $SCP "$W/tour-data.zip" "$R:$D/"
    run "Expand-Archive -Force $D/tour-data.zip $D"
    ARGS=""; [ -n "$ONLY" ] && ARGS=",'--tour-only','$ONLY'"
    # the tour saves DIR/dark and DIR/light itself. It runs in the signed-in console session, as a
    # user would: the SSH session (session 0) has no real display, and dialogs land off-center there.
    # The screen is 1920 x 1080 while it runs, the design point (R5.2.1), and the tour's
    # window takes what the taskbar leaves, as maximized. The screens show a neutral account's
    # folders, C:\Users\you, as the mockups do, not the VM's account: the tour gets that profile,
    # made for the run and removed after (a shared VM is left as it was found: the coworker protocol).
    $SCP "$HERE/scripts/windows-display.ps1" "$R:$D/windows-display.ps1"
    YOU='C:\Users\you'
    run "New-Item -ItemType Directory -Force '$YOU\AppData\Local', '$YOU\AppData\Roaming' | Out-Null
         icacls '$YOU' /grant '${VM_SSH_USER}:(OI)(CI)M' /T /Q | Out-Null"
    limited ". $D/windows-display.ps1
         'display: {0}' -f (Set-Display 1920 1080)
         Move-PointerAway
         \$exe = \"$APP\\appkata.exe\"
         \$env:APPKATA_DATA = '$D/tour-data'
         \$env:USERPROFILE = '$YOU'; \$env:LOCALAPPDATA = '$YOU\AppData\Local'; \$env:APPDATA = '$YOU\AppData\Roaming'
         \$p = Start-Process -Wait -PassThru \$exe -ArgumentList '--tour','C:\\shots\\appkata'$ARGS
         'tour: exit {0}, {1} screens' -f \$p.ExitCode, (Get-ChildItem -Recurse -Filter *.png C:\\shots\\appkata -ErrorAction SilentlyContinue).Count
         'display reset: {0}' -f (Reset-Display)" 600
    OUT=$(run "Get-Content $D/limited-out.txt")
    echo "$OUT"
    # the tour checks each screen's layout (src/appkata/layout.py) and lists what runs past its box
    run "if (Test-Path C:/shots/appkata/layout.txt) { Get-Content C:/shots/appkata/layout.txt }"
    # ...and, before its first screen, the window's wall in this build (R5.2.3; tour.py's WallCheck)
    run "if (Test-Path C:/shots/appkata/wall.txt) { Get-Content C:/shots/appkata/wall.txt } else { 'wall: no wall.txt' }"
    run "Remove-Item -Recurse -Force '$YOU' -ErrorAction SilentlyContinue"
    mkdir -p "$HERE/screenshots/windows"
    [ -n "$ONLY" ] || rm -rf "$HERE/screenshots/windows/dark" "$HERE/screenshots/windows/light"
    rm -rf "$W/shots"; mkdir -p "$W/shots"
    $SCP -r "$R:C:/shots/appkata/dark" "$R:C:/shots/appkata/light" "$W/shots/"
    for t in dark light; do
        mkdir -p "$HERE/screenshots/windows/$t"
        cp "$W/shots/$t"/*.png "$HERE/screenshots/windows/$t/"
    done
    echo "saved screenshots/windows/{dark,light}"
    SIZE=$(python3 -c "import struct, sys; d = open(sys.argv[1], 'rb').read(24); print('%dx%d' % struct.unpack('>II', d[16:24]))" \
           "$(ls "$HERE"/screenshots/windows/dark/*.png | head -1)")
    echo "screens: $SIZE"
    TOUR=$OUT                              # judged after the uninstall, so a failing tour still cleans up
    # ------------------------------------------------------------------ end of screenshots
fi

echo "== uninstall"
OUT=$(run "\$u = Get-ItemProperty '$UNINST'
     \$exe = (\$u.UninstallString -replace '\"','')
     \$p = Start-Process -Wait -PassThru \$exe -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'
     for (\$i = 0; \$i -lt 60 -and (Test-Path \"$APP\\appkata.exe\"); \$i++) { Start-Sleep 1 }
     'uninstall exit: ' + \$p.ExitCode
     'exe gone: ' + -not (Test-Path \"$APP\\appkata.exe\")
     'entry gone: ' + -not (Test-Path '$UNINST')
     'link handler gone: ' + -not (Test-Path 'HKCU:\Software\Classes\appkata')
     'shortcut gone: ' + -not (Test-Path \"\$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\AppKata.lnk\")")
echo "$OUT"
expect "$OUT" "uninstall exit: 0"
expect "$OUT" "exe gone: True"
expect "$OUT" "entry gone: True"
expect "$OUT" "link handler gone: True"
expect "$OUT" "shortcut gone: True"
[ -z "${TOUR:-}" ] || { expect "$TOUR" "display: 0"; expect "$TOUR" "tour: exit 0"; expect "$SIZE" "1920x1040"; }
echo "PASS"
