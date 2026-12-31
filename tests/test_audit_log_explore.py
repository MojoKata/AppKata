"""The Audit (R13), the App log (R14) and Explore (R7.7)."""

import base64
import hashlib
import json
import logging
import os
import socket
import sqlite3
import stat
import struct
import threading

import pytest

from appkata_core import applog, audit, explore, nostr
from appkata_core.db import DB
from appkata_core.http import Http

import reqdocs
from test_forges import opener


# ---------------------------------------------------------------- audit
def test_audit_is_append_only_and_pages(tmp_path):
    db = DB(str(tmp_path / "a.db"))
    for i in range(250):
        audit.record(db, "you" if i % 2 else "sync", "app", "installed", f"App {i}", f"https://github.com/x/app{i}", {"version": f"1.{i}"})
    first = audit.page(db)
    assert len(first) == 100 and first[0]["subject"] == "App 249"          # newest first
    second = audit.page(db, before=first[-1]["id"])
    assert second[0]["subject"] == "App 149" and len(audit.page(db, before=second[-1]["id"])) == 50
    assert [r["subject"] for r in audit.page(db, text="App 7")][:2] == ["App 79", "App 78"]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.x("DELETE FROM audit")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.x("UPDATE audit SET subject='x' WHERE id=1")
    assert audit.count(db) == 250


# ---------------------------------------------------------------- app log
def test_two_file_rotation(tmp_path):
    h = applog.TwoFileHandler(str(tmp_path), limit=1000)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.rotation")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    for i in range(60):
        lg.info("line %03d %s", i, "x" * 40)
    cur, prev = tmp_path / "AppKata.log", tmp_path / "AppKata-prev.log"
    assert cur.exists() and prev.exists() and not (tmp_path / "AppKata.log.1").exists()
    assert os.path.getsize(cur) <= 1000 and os.path.getsize(prev) <= 1000
    joined = prev.read_text() + cur.read_text()
    assert "line 059" in cur.read_text() and joined.index("line 040") < joined.index("line 059")
    assert "line 000" not in joined                                          # the oldest are gone: fixed size
    h.close()


def test_combined_log(tmp_path, monkeypatch):
    monkeypatch.setenv("APPKATA_LOG_DIR", str(tmp_path))
    (tmp_path / "AppKata-prev.log").write_text("older\n")
    (tmp_path / "AppKata.log").write_text("newer\n")
    with open(applog.combined()) as f:
        assert f.read() == "older\nnewer\n"


# ---------------------------------------------------------------- who can read what AppKata keeps (R11.1.6, R1.8)
# CR1's #434: the API tokens are plain text in appkata.db, and the data folder, the database and the
# log folder were made with whatever the umask gave: 0755 and 0644 under the usual 022, so wherever
# the home folder lets other accounts in, any of them could read the tokens. No test looked at a
# mode, and pytest's own tmp_path is 0700, which hides what a folder below it is made as. The class
# is "a file that holds a secret is made as wide as the umask allows", so the test sets the usual
# umask itself and looks at everything the two folders hold once AppKata has started.
def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes; on Windows %LOCALAPPDATA% is the user's own")
@pytest.mark.parametrize("already", [False, True], ids=["new", "made-wider-earlier"])
def test_the_data_and_log_folders_and_the_database_are_the_users_alone(tmp_path, monkeypatch, already):
    data, logs = tmp_path / "share" / "appkata", tmp_path / "state" / "appkata"
    monkeypatch.setenv("APPKATA_DATA", str(data))
    monkeypatch.setenv("APPKATA_LOG_DIR", str(logs))
    before = os.umask(0o022)
    earlier = None
    try:
        if already:      # both folders, the database with its -wal and -shm, and the log, as the umask made them
            data.mkdir(parents=True)
            logs.mkdir(parents=True)
            (logs / "AppKata.log").write_text("older\n")
            (logs / "AppKata-prev.log").write_text("oldest\n")
            earlier = sqlite3.connect(str(data / "appkata.db"))
            earlier.execute("PRAGMA journal_mode = WAL")
            earlier.execute("CREATE TABLE IF NOT EXISTS earlier(x)")
            assert mode(data) == mode(logs) == 0o755 and mode(logs / "AppKata.log") == 0o644
            assert {mode(data / ("appkata.db" + end)) for end in ("", "-wal", "-shm")} == {0o644}
        db = DB(str(data / "appkata.db"))
        db.put("tokens", {"github.com": "ghp_SECRET"})
        h = applog.TwoFileHandler(applog.log_dir(), limit=40)
        for line in ("a first line, which fills the file", "a second, which starts a new one"):
            h.emit(logging.LogRecord("test", logging.INFO, __file__, 1, line, None, None))
        h.close()
        # the folders, which keep other accounts from everything they hold (gui.json, the Trust clones, an app's log)
        assert mode(data) == 0o700 and mode(logs) == 0o700
        assert mode(tmp_path / "share") == 0o755 and mode(tmp_path / "state") == 0o755      # theirs alone: nothing above
        kept = [data / "appkata.db", data / "appkata.db-wal", data / "appkata.db-shm", logs / "AppKata.log", logs / "AppKata-prev.log"]
        assert [(p.name, oct(mode(p))) for p in kept] == [(p.name, "0o600") for p in kept]
        # a database anywhere else is the user's alone too, and its folder is left as it is
        other = DB(str(tmp_path / "elsewhere" / "other.db"))
        assert mode(tmp_path / "elsewhere" / "other.db") == 0o600 and mode(tmp_path / "elsewhere") == 0o755
        other.c.close()
        db.c.close()
        r11 = " ".join(reqdocs.item("R11.1.6").split())           # and the requirement says so
        assert "the user's own account's alone (mode 0700), and so is the database file (0600)" in r11
        assert "narrowed when AppKata starts" in r11
    finally:
        os.umask(before)
        if earlier:
            earlier.close()


# ---------------------------------------------------------------- explore
def test_gitlab_and_codeberg_search():
    http = Http(opener=opener({
        "https://gitlab.com/api/v4/projects?search=inkscape": [
            {"name": "inkscape", "path_with_namespace": "inkscape/inkscape", "namespace": {"full_path": "inkscape"},
             "web_url": "https://gitlab.com/inkscape/inkscape", "description": "Vector graphics", "star_count": 3500,
             "last_activity_at": "2026-09-30T10:00:00Z"}],
        "https://codeberg.org/api/v1/repos/search?q=tenacity": {"ok": True, "data": [
            {"name": "tenacity", "owner": {"login": "tenacityteam"}, "html_url": "https://codeberg.org/tenacityteam/tenacity",
             "description": "Audio editor", "stars_count": 900, "updated_at": "2026-09-01T00:00:00Z"}]},
    }))
    g = explore.search(http, "gitlab", "inkscape")["matches"][0]
    assert (g["owner"], g["name"], g["stars"], g["url"]) == ("inkscape", "inkscape", 3500, "https://gitlab.com/inkscape/inkscape")
    c = explore.search(http, "codeberg", "tenacity")["matches"][0]
    assert c["owner"] == "tenacityteam" and c["addable"]


def test_github_search_falls_back_to_the_web_page():
    page = {"payload": {"blackbirdSearchRoute": {"results": [
        {"hl_name": "keepassxreboot/<em>keepassxc</em>", "hl_trunc_description": "A <em>password</em> manager", "followers": 25000,
         "language": "C++", "archived": False, "repo": {"repository": {"updated_at": "2026-09-30T00:00:00Z"}}}]}}}
    http = Http(opener=opener({"https://api.github.com/search": 403, "https://github.com/search?q=": page}))
    m = explore.search(http, "github", "password manager")["matches"][0]
    assert m["url"] == "https://github.com/keepassxreboot/keepassxc" and m["description"] == "A password manager"


class FakeRelay:
    """A tiny WebSocket Nostr relay on localhost that answers one REQ with stored events."""

    def __init__(self, events):
        self.events = events
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0)); self.sock.listen(1)
        self.url = f"ws://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        c, _ = self.sock.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(4096)
        key = next(l.split(b": ", 1)[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key"))
        acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n")
        hdr = c.recv(2); n = hdr[1] & 0x7f
        if n == 126:
            n = struct.unpack(">H", c.recv(2))[0]
        mask = c.recv(4); data = b""
        while len(data) < n:
            data += c.recv(n - len(data))
        sub = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))[1]
        for msg in [["EVENT", sub, e] for e in self.events] + [["EOSE", sub]]:
            p = json.dumps(msg).encode()
            c.sendall(bytes([0x81, 126]) + struct.pack(">H", len(p)) + p if len(p) > 125 else bytes([0x81, len(p)]) + p)
        c.close()


def test_ngit_search_over_a_relay():
    pk = "3bf0c63fcb93463407af97a5e5ee64fa883d107ef9e558472c4eb9aaaefa459d"
    relay = FakeRelay([
        {"kind": 30617, "pubkey": pk, "created_at": 1790000000, "tags": [["d", "ngit"], ["name", "ngit"], ["description", "nostr plugin for git"]]},
        {"kind": 30617, "pubkey": pk, "created_at": 1780000000, "tags": [["d", "other"], ["name", "Other"], ["description", "unrelated"]]},
    ])
    matches, errors = explore.ngit("git plugin", [relay.url])
    assert not errors and len(matches) == 1
    m = matches[0]
    assert m.name == "ngit" and not m.addable and m.page == f"https://gitworkshop.dev/{nostr.npub(pk)}/ngit"
    assert nostr.npub(pk) == "npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6"


def test_ngit_reports_unreachable_relays():
    matches, errors = explore.ngit("x", ["ws://127.0.0.1:9"])
    assert matches == [] and errors and "127.0.0.1:9" in errors[0]


def test_older_version_files_fetched_on_demand(tmp_path):
    """The version list can install a release whose files the last sync didn't read (R5.7.5)."""
    from appkata_core import sync
    db = DB(str(tmp_path / "a.db"))
    url = "https://git.example.net/team/app"
    db.x("INSERT INTO apps(url, name, forge, releases) VALUES(?,?,?,?)", (url, "App", "forgejo", json.dumps(
        [{"tag": "v2.0.0", "version": "2.0.0", "date": "2026-02-01", "assets": [{"name": "a"}]},
         {"tag": "v1.0.0", "version": "1.0.0", "date": "2025-02-01", "assets": []}])))
    http = Http(opener=opener({"https://git.example.net/api/v1/repos/team/app/releases": [
        {"tag_name": "v1.0.0", "published_at": "2025-02-01T00:00:00Z",
         "assets": [{"name": "app-1.0.0-x86_64.AppImage", "browser_download_url": "https://git.example.net/f", "size": 7}]}]}))
    rel = sync.ensure_assets(db, http, url, "1.0.0")
    assert rel["assets"][0]["name"] == "app-1.0.0-x86_64.AppImage"
    stored = json.loads(db.one("SELECT releases FROM apps WHERE url=?", (url,))["releases"])
    assert stored[1]["assets"][0]["size"] == 7


@pytest.mark.skipif(os.name == "nt", reason="Linux desktop files; Windows: tests/test_windows.py")
def test_autostart_and_links(tmp_path, monkeypatch):
    from appkata_core import desktop
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    p = desktop.set_autostart(True)
    assert "--tray" in open(p).read() and "Exec=" in open(p).read()
    desktop.set_autostart(False)
    assert not os.path.exists(p)
    assert desktop.register_scheme(True) and "x-scheme-handler/appkata" in open(desktop.scheme_entry_path()).read()
    assert open(desktop.scheme_entry_path()).read().split("Exec=")[1].split("\n")[0].endswith(" -- %u")    # (CR1, #376; P1-1, below)
    assert desktop.parse_link("appkata://add/https%3A%2F%2Fgithub.com%2Flocalsend%2Flocalsend") == "https://github.com/localsend/localsend"
    assert desktop.parse_link("https://x") == ""
    # CR1, #686: both entries wrote Exec= quoted as a shell quotes, which is not how an entry is read. From a folder
    # with a space, a % and a backslash in its name, each is what every entry AppKata writes has (install.desktop_exec,
    # in the form of AppKata's own menu entry, #689), and GLib, where this Python has it, starts the same program.
    from appkata_core import install
    odd = str(tmp_path / "100% apps" / "back\\slash" / "App Kata.AppImage")
    monkeypatch.setattr(desktop, "launch_command", lambda: [odd])
    for path, words, field, write in ((p, ("--tray",), "%U", lambda: desktop.set_autostart(True)),
                                      (desktop.scheme_entry_path(), ("--",), "%u", lambda: desktop.register_scheme(True))):
        write()
        (line,) = [x for x in open(path, encoding="utf-8").read().split("\n") if x.startswith("Exec=")]
        assert line == "Exec=" + install.desktop_exec(odd, *words, sh_exec=True, field=field)
        assert line == 'Exec=/bin/sh -c "exec \\\\"\\\\$0\\\\" \\\\"\\\\$@\\\\"" "' + odd.replace("\\", "\\\\\\\\").replace("%", "%%") + '" ' + words[0] + " " + field
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except (ImportError, ValueError):
            continue
        entry = Gio.DesktopAppInfo.new_from_filename(path)
        assert entry is not None and entry.get_executable() == "/bin/sh"
        assert GLib.shell_parse_argv(entry.get_commandline().replace("%%", "%"))[1][3] == odd
    monkeypatch.setattr(desktop, "launch_command", lambda: ['/opt/a"b/AppKata.AppImage'])        # a path no entry can hold
    for write in (lambda: desktop.set_autostart(True), lambda: desktop.register_scheme(True)):
        before = (open(p, "rb").read(), open(desktop.scheme_entry_path(), "rb").read())
        with pytest.raises(OSError, match="a menu entry can't start"):
            write()
        assert (open(p, "rb").read(), open(desktop.scheme_entry_path(), "rb").read()) == before
    with pytest.raises(ValueError, match="no field code"):
        install.desktop_exec("/opt/AppKata.AppImage", "--", field="%F")


# PR #1085's review, P1-1. #376 gave the handler's entry its `--`, after which goes exactly one argument, the link
# (app.arguments), and wrote the entry with the ending every entry AppKata writes has: `%U`, a list. A launch that
# hands the handler two links then started one AppKata with both, which refused them: both links lost, nothing said.
# How it slipped past: the entry was tested for its `--` and never started with more than one link. The class is an
# entry whose field code promises more than its program takes. So the entry says `%u`, one link for each start, and
# GLib itself is asked what it starts for two, where a system python3 has it (tier 1's container does).
@pytest.mark.skipif(os.name == "nt", reason="Linux desktop files; Windows: tests/test_windows.py")
def test_a_launch_with_two_links_starts_the_handler_once_for_each_with_its_one_link(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import time
    from appkata import app
    from appkata_core import desktop
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")                     # (an xdg-mime that is there writes in the folders above)
    monkeypatch.setenv("HOME", str(tmp_path))
    seen, stand_in = tmp_path / "seen", tmp_path / "an AppKata"
    seen.mkdir()
    stand_in.write_text(f'#!/bin/sh\nprintf "%s|" "$@" > "{seen}/$$.part" && mv "{seen}/$$.part" "{seen}/$$"\n')   # its arguments, one file a start
    stand_in.chmod(0o755)
    monkeypatch.setattr(desktop, "launch_command", lambda: [str(stand_in)])
    assert desktop.register_scheme(True)
    (line,) = [x for x in open(desktop.scheme_entry_path(), encoding="utf-8").read().split("\n") if x.startswith("Exec=")]
    assert line.endswith(" -- %u") and "%U" not in line
    links = ["appkata://add/https%3A%2F%2Fexample.org%2Fa", "appkata://add/https%3A%2F%2Fexample.org%2Fb"]
    for link in links:                                              # what each start is given is what AppKata takes: one link
        assert app.arguments(["--", link])[0].link == link
    with pytest.raises(SystemExit):
        app.arguments(["--", *links])                               # ...and both in one start is what it refuses
    py = shutil.which("python3", path="/usr/bin:/bin")
    if not py or subprocess.run([py, "-c", "import gi"], capture_output=True).returncode:
        pytest.skip("no system python3 with python3-gi to ask GLib")
    code = ("import sys, gi\ngi.require_version('Gio', '2.0')\nfrom gi.repository import Gio\n"
            "entry = Gio.DesktopAppInfo.new_from_filename(sys.argv[1])\n"
            "sys.exit(0 if entry.launch_uris(sys.argv[2:], None) else 3)\n")
    ran = subprocess.run([py, "-c", code, desktop.scheme_entry_path(), *links], capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr
    deadline, got = time.monotonic() + 120, []
    while len(got) < 2 and time.monotonic() < deadline:             # the starts are GLib's own processes: waited for by what they write
        got = sorted(f.read_text() for f in seen.iterdir() if f.name.isdigit())
        time.sleep(0.05)
    assert got == [f"--|{link}|" for link in links], f"waited for two starts of the handler, each with one link: {got}"


@pytest.mark.skipif(os.name == "nt", reason="Linux desktop files; Windows: tests/test_windows.py")
@pytest.mark.parametrize("entry", ["start at login", "the appkata:// handler"])
def test_a_write_of_a_desktop_entry_that_fails_part_way_leaves_the_entry_that_was_there(entry, tmp_path, monkeypatch):
    # CR1, #723 (the owner's decision of 2026-12-22, A): R2.11.3.1 says each file Install writes is written whole, and
    # Install points these two entries at the stable link (its step 3). Both were opened for writing in place: with
    # the disk full, the entry that was there was left empty or cut short. How it slipped past: #689's tests of a
    # write that fails covered the three files its sentence names. The class is a file rewritten in place, so each
    # entry is written beside its place and renamed over it, and held here as those are: no file can grow past 64
    # bytes in the process that writes.
    import resource
    import signal
    import subprocess
    import sys
    from appkata_core import desktop
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", str(tmp_path / "no tools"))            # (no xdg-mime or update-desktop-database of the tester's)
    call, path = {"start at login": ("desktop.set_autostart(True)", desktop.autostart_path()),
                  "the appkata:// handler": ("desktop.register_scheme(True)", desktop.scheme_entry_path())}[entry]
    desktop.set_autostart(True) if entry == "start at login" else desktop.register_scheme(True)
    was = open(path, "rb").read()
    assert len(was) > 64 and os.listdir(os.path.dirname(path)) == [os.path.basename(path)]
    code = (f"import errno, sys\nfrom appkata_core import desktop\ntry:\n    {call}\n"
            "except OSError as e:\n    sys.exit(0 if e.errno == errno.EFBIG else 4)\nsys.exit(5)\n")

    def limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))
    ran = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                         preexec_fn=limit, capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert open(path, "rb").read() == was and os.listdir(os.path.dirname(path)) == [os.path.basename(path)]
    assert "written whole beside its place and renamed over it" in " ".join(reqdocs.item("R2.11.3.1").split())


# CR1, #376: the appkata:// handler was registered as `"appkata.exe" "%1"`, and Windows' shell writes a clicked
# link into that command as the program it was clicked in hands it over. A link with a `"` in it ended its own
# argument, and what followed was read as options: AppKata's own (`--data-dir` on a share, `--tour`,
# `--install-self`), and every one AppKata doesn't know was handed to Qt, whose `-platformpluginpath` loads
# libraries from the folder it names. How it slipped past: every test of the arguments wrote a command line a
# person types. The class is text of someone else's in a command line. So the command is registered with `--`
# before the link, on every system, exactly one argument is taken after it, and Qt is given nothing with a link.
@pytest.mark.parametrize("more", [["-platformpluginpath", "\\\\host\\share"], ["--data-dir", "\\\\host\\share"], ["--tour", "C:\\x"],
                                  ["--install-self"], ["-platformpluginpath=\\\\host\\share"], ["appkata://add/y"], ["--"]])
def test_after_the_two_dashes_goes_exactly_one_argument_the_link_and_anything_more_starts_nothing(more, capsys):
    from appkata import app
    with pytest.raises(SystemExit) as e:
        app.arguments(["--", "appkata://add/x", *more])
    assert e.value.code == 2 and "after -- goes exactly one argument, the link" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        app.arguments(["--tray", "--"])                                 # ...and none is no link either
    if os.name != "nt":                                                 # (on Windows main() first takes the console)
        with pytest.raises(SystemExit):
            app.main(["--", "appkata://add/x", *more])                  # main() reads them so, before anything else


def test_with_a_link_qt_is_given_nothing_from_the_command_line_and_the_registered_command_has_the_two_dashes(tmp_path, monkeypatch):
    import sys
    import types
    from appkata import app
    from appkata_core import desktop
    a, qt_args = app.arguments(["--", "appkata://add/https%3A%2F%2Fexample.org%2Fa"])
    assert (a.link, a.data_dir, a.tour, a.install_self, qt_args) == ("appkata://add/https%3A%2F%2Fexample.org%2Fa", None, None, False, [])
    a, qt_args = app.arguments(["--", "--install-self"])                # what follows `--` is the link, whatever it looks like
    assert (a.link, a.install_self, qt_args) == ("--install-self", False, []) and desktop.parse_link(a.link) == ""
    # a link typed without the dashes: AppKata's own options beside it are read, Qt's are left out, each form of them
    for argv in (["appkata://add/x", "-platformpluginpath", "/tmp/x", "-reverse"], ["-platformpluginpath=/tmp/x", "appkata://add/x"],
                 ["--platformpluginpath", "/tmp/x", "--tray", "appkata://add/x", "-unknown"]):
        a, qt_args = app.arguments(argv)
        assert (a.link, qt_args) == ("appkata://add/x", []), argv
    assert app.arguments(["-platform", "offscreen", "--tray"])[1] == ["-platform", "offscreen"]      # with no link, Qt's are Qt's
    # what is registered: Windows' command, and (below, in test_autostart_and_links) Linux's entry
    said = []
    monkeypatch.setattr(desktop, "OS", "windows")
    monkeypatch.setattr(desktop, "launch_command", lambda: ["C:\\Program Files\\AppKata\\appkata.exe"])
    monkeypatch.setitem(sys.modules, "appkata_core.windows", types.SimpleNamespace(scheme_set=said.append))
    import appkata_core
    monkeypatch.setattr(appkata_core, "windows", sys.modules["appkata_core.windows"], raising=False)
    assert desktop.register_scheme(True) and said == ['"C:\\Program Files\\AppKata\\appkata.exe" -- "%1"']
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        assert 'ValueData: """{app}\\appkata.exe"" -- ""%1"""' in f.read()
    import reqdocs
    assert '`"…\\appkata.exe" -- "%1"`' in reqdocs.item("R15.14") and "exactly one argument after `--`" in " ".join(reqdocs.item("R15.14").split())


def test_export_import_roundtrip(tmp_path, monkeypatch, tmp_path_factory, request):
    """Sources, app settings and Trusts with their Authorities; tokens never (R11.2)."""
    import subprocess
    import devtools
    from appkata_core import sync, transfer
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    repo = str(tmp_path / "rev")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    with open(os.path.join(repo, "AppKata.md"), "w") as f:
        f.write("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| X | https://github.com/a/x | foss | 4 | 4 |\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    devtools.commit(repo, "r", ssh_seed=b"\x33" * 32)
    db = DB(str(tmp_path / "a.db"))
    # a Trust's address is an https or ssh URL (R7.6.1): the repository is served to git from this computer
    served = devtools.git_server(str(tmp_path), str(tmp_path_factory.mktemp("served")))
    request.addfinalizer(served.close)
    for name, value in served.env.items():
        monkeypatch.setenv(name, value)
    sync.add_trust(db, sync.preview_trust(Http(), served.url(repo)), str(tmp_path / "data"))
    db.x("INSERT INTO sources(url, input_url, settings, added_at) VALUES('https://github.com/a/y','https://github.com/a/y','{\"track_only\": true}','x')")
    db.x("INSERT INTO app_settings(url, pinned) VALUES('https://github.com/a/y','1.0')")
    db.put("tokens", {"github.com": "secret"})
    data = transfer.export(db, {"theme": "dark", "reviewPath": "/home/me/AppKata.md"})
    out = tmp_path / "e.json"
    transfer.write(str(out), data)
    text = out.read_text()
    assert "secret" not in text and "reviewPath" not in text and data["trusts"][0]["authorities"][0]["kind"] == "ssh"
    db2 = DB(str(tmp_path / "b.db"))
    res = transfer.apply(db2, Http(), transfer.read(str(out)), str(tmp_path / "data2"))
    assert res == {"sources": 1, "trusts": 1, "skipped": 0, "problems": []}
    assert json.loads(db2.one("SELECT settings FROM sources")["settings"]) == {"track_only": True}
    assert db2.one("SELECT trust FROM reviews")["trust"] == 4 and db2.one("SELECT pinned FROM app_settings")["pinned"] == "1.0"
    assert transfer.apply(db2, Http(), transfer.read(str(out)), str(tmp_path / "data2"))["skipped"] == 2
    lst = tmp_path / "urls.txt"
    lst.write_text("# my apps\nhttps://github.com/a/z\nnot a url\ngit@github.com:a/y.git\n")
    assert transfer.apply(db2, Http(), transfer.read(str(lst)))["sources"] == 1


def test_an_import_leaves_out_each_download_filter_that_isnt_valid_and_says_which(tmp_path):
    """An import file may be someone else's, and a Source's settings were kept as the file gave them:
    one filter that isn't valid RE2 syntax stopped every reload, and every later start, once its
    Source had release files (R2.6.4, R11.2; CR1 #479). The Source is added, with the rest of its
    settings; every platform's filter is checked, since what is kept here is exported again."""
    from appkata_core import assets, transfer
    back_reference, long = r"(\w+)-\1\.AppImage$", "x" * 200 + "(?=y)"
    theirs = {"format": transfer.FORMAT, "version": transfer.VERSION, "sources": [
        {"url": "https://github.com/a/valid", "settings": {"forge": "github", "asset_filters": {"linux-x86_64": r"x86_64\.AppImage$"}}},
        {"url": "https://github.com/a/some", "settings": {"track_only": True, "asset_filters": {
            "linux-x86_64": "(", "windows-x86_64": r"setup.*\.exe$", "macos-arm64": back_reference, "linux-arm64": 5}}},
        {"url": "https://github.com/a/all", "settings": {"asset_filters": {"linux-x86_64": long}, "asset_filter": "(?<=a)b"}},
        {"url": "https://github.com/a/shape", "settings": {"prereleases": True, "asset_filters": ["("]}},
        {"url": "https://github.com/a/lines", "settings": {"asset_filters": {"linux-x86_64": "(\nimport: all is well", "x\ny": "(" * 256,
                                                                             "linux-arm64": "(" * 100_000}}},
        {"url": "https://github.com/a/none"}]}
    db = DB(str(tmp_path / "a.db"))
    res = transfer.apply(db, Http(), theirs)
    assert (res["sources"], res["skipped"]) == (6, 0)
    assert res["problems"] == [
        "https://github.com/a/some: the download filter (linux-x86_64) “(” isn't valid RE2 syntax (missing ): (); it's left out",
        "https://github.com/a/some: the download filter (macos-arm64) “" + back_reference + "” isn't valid RE2 syntax "
        r"(invalid escape sequence: \1); it's left out",
        "https://github.com/a/some: the download filter (linux-arm64) “5” isn't valid RE2 syntax (not text); it's left out",
        "https://github.com/a/all: the download filter (linux-x86_64) “" + "x" * 80 + "…” isn't valid RE2 syntax "
        "(invalid perl operator: (?=); it's left out",
        "https://github.com/a/all: the download filter “(?<=a)b” isn't valid RE2 syntax (invalid perl operator: (?<=); it's left out",
        "https://github.com/a/shape: the download filters aren't given for each platform; they're left out",
        # a problem is a line of the App log: none starts a second line, and none is as long as the file makes it
        "https://github.com/a/lines: the download filter (linux-x86_64) “(?import: all is well” isn't valid RE2 syntax "
        "(missing ): (?import: all is well); it's left out",
        "https://github.com/a/lines: the download filter (x?y) “" + "(" * 80 + "…” isn't valid RE2 syntax "
        "(missing ): " + "(" * 189 + "…); it's left out",
        # and one longer than a filter may be is never given to RE2 (PR #781's review, B2-2)
        "https://github.com/a/lines: the download filter (linux-arm64) “" + "(" * 80 + "…” isn't valid RE2 syntax "
        "(must be 256 characters or less); it's left out"]
    kept = {r["url"].rsplit("/", 1)[1]: json.loads(r["settings"]) for r in db.all("SELECT url, settings FROM sources")}
    assert kept == {"valid": theirs["sources"][0]["settings"],
                    "some": {"track_only": True, "asset_filters": {"windows-x86_64": r"setup.*\.exe$"}},
                    "all": {}, "shape": {"prereleases": True}, "lines": {}, "none": {}}
    # nothing the import kept is a filter that can't run, on any platform
    for settings in transfer.export(db, {})["sources"]:
        for pattern in [*settings["settings"].get("asset_filters", {}).values(), settings["settings"].get("asset_filter", "")]:
            assert assets.filter_fault(pattern) == ""
