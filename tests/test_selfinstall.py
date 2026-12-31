"""AppKata installing itself on the first start of a downloaded AppImage (R2.11.3.1)."""

import json
import os
import signal
import subprocess
import sys

import pytest

from appkata_core import APPKATA_REPO, desktop, platform, selfinstall
from appkata_core.db import DB

pytestmark = pytest.mark.skipif(platform.OS != "linux", reason="AppImages are Linux only")


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    image = home / "Downloads" / "AppKata-0.1.0-x86_64.AppImage"
    image.write_bytes(b"\x7fELF fake appimage")
    image.chmod(0o755)
    appdir = tmp_path / "appdir"
    (appdir / "usr/share/icons/hicolor/scalable/apps").mkdir(parents=True)
    (appdir / "usr/share/icons/hicolor/256x256/apps").mkdir(parents=True)
    (appdir / "usr/share/icons/hicolor/scalable/apps/appkata.svg").write_text("<svg/>")
    (appdir / "usr/share/icons/hicolor/256x256/apps/appkata.png").write_bytes(b"\x89PNG")
    monkeypatch.setenv("APPIMAGE", str(image))
    monkeypatch.setenv("APPDIR", str(appdir))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setattr(desktop, "LAUNCH_OVERRIDE", "")
    monkeypatch.setattr(desktop.shutil, "which", lambda _: None)        # no xdg-mime / update-desktop-database
    monkeypatch.setattr(selfinstall.shutil, "which", lambda _: None)
    return {"home": home, "image": image, "root": str(home / "bin/apps"), "db": DB(str(tmp_path / "appkata.db"))}


def test_asks_only_for_a_downloaded_appimage(env, monkeypatch):
    db, root = env["db"], env["root"]
    assert selfinstall.should_ask(db, root, declined=False)
    assert not selfinstall.should_ask(db, root, declined=True)          # Run from here
    inside = os.path.join(root, "appkata", "AppKata-0.1.0-x86_64.AppImage")
    os.makedirs(os.path.dirname(inside))
    open(inside, "wb").close()
    assert not selfinstall.should_ask(db, root, declined=False, image=inside)
    monkeypatch.delenv("APPIMAGE")
    assert not selfinstall.should_ask(db, root, declined=False)         # run from source


def test_install_self(env):
    db, root, image = env["db"], env["root"], env["image"]
    desktop.register_scheme(True)
    desktop.set_autostart(True)
    rec = selfinstall.install_self(db, root, delete_download=True, version="0.1.0")
    t = os.path.join(root, "appkata")
    copy = os.path.join(t, f"AppKata-0.1.0-{platform.arch()}.AppImage")
    stable = os.path.join(t, "AppKata.AppImage")
    assert os.path.isfile(copy) and os.access(copy, os.X_OK)
    assert os.path.islink(stable) and os.readlink(stable) == os.path.basename(copy)
    assert not image.exists()                                           # the download was deleted
    entry = open(selfinstall.desktop_entry_path()).read()
    assert f'Exec=/bin/sh -c "exec \\\\"\\\\$0\\\\" \\\\"\\\\$@\\\\"" "{stable}" %U\n' in entry, entry
    assert "Icon=appkata" in entry and "StartupWMClass=appkata" in entry
    assert "MimeType" not in entry              # the menu's entry handles no link, with the handler registered too (CR1, #1086)
    icons = selfinstall.icon_paths()
    assert open(icons["svg"]).read() == "<svg/>" and os.path.getsize(icons["png"]) == 4
    # the appkata:// handler and autostart now start the stable link
    assert stable in open(desktop.scheme_entry_path()).read()
    assert stable in open(desktop.autostart_path()).read()
    row = db.one("SELECT * FROM installs WHERE url=?", (APPKATA_REPO,))
    stored = json.loads(row["record"])
    assert row["kind"] == "appimage" and row["version"] == "0.1.0"
    assert stored["selfInstalled"] and stored["exec"] == stable and stored["current"]["path"] == copy
    assert not stored["current"].get("external")
    assert selfinstall.installed(db)
    assert not selfinstall.should_ask(db, root, declined=False)
    assert db.one("SELECT action FROM audit ORDER BY id DESC LIMIT 1")["action"] == "installed AppKata"
    assert rec == stored


def _entries_that_handle_links(*texts: str) -> list[str]:
    """Of these desktop entries, the `Exec=` of each one that says it handles appkata:// links."""
    handlers = []
    for text in texts:
        lines = text.splitlines()
        if any(line.startswith("MimeType=") and "x-scheme-handler/appkata" in line.split("=", 1)[1].split(";") for line in lines):
            handlers.append(next(line for line in lines if line.startswith("Exec=")))
    return handlers


def test_every_entry_that_handles_appkata_links_puts_the_two_dashes_before_the_link(env):
    """CR1, #1086. A link is taken only as the one argument after `--` (app.arguments; #376), which the entry
    desktop.register_scheme writes has. AppKata's own menu entry said `MimeType=x-scheme-handler/appkata;` too,
    with an `Exec=` that ends in `%U` alone, and so did the entry the AppImage carries, which a tool that puts
    AppImages in the menu registers: a desktop that took either for a link handed it over as any argument. So
    of every entry AppKata writes or ships, the ones that handle the link are asked for the `--`."""
    desktop.register_scheme(True)
    desktop.set_autostart(True)
    selfinstall.install_self(env["db"], env["root"], version="0.1.0")
    written = []
    for top in (env["home"] / ".local/share/applications", env["home"] / ".config/autostart"):
        written += [p.read_text(encoding="utf-8") for p in sorted(top.glob("*.desktop"))]
    assert len(written) == 3, written             # the menu's entry, the handler's and the one that starts at login
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "build-appimage.sh"), encoding="utf-8") as f:
        sh = f.read()
    shipped = sh.split('cat > "$APPDIR/appkata.desktop" <<EOF\n', 1)[1].split("\nEOF\n", 1)[0]
    assert shipped.startswith("[Desktop Entry]\n") and "\nExec=appkata %U\n" in shipped       # (the entry inside the AppImage, as the build writes it)
    handlers = _entries_that_handle_links(*written, shipped)
    assert len(handlers) == 1, handlers           # the handler's own entry, and no other
    assert all(h.endswith(" -- %u") for h in handlers), handlers        # one link for each start (PR #1085's review, P1-1)
    # ...and the check sees one that hasn't: the menu's entry as it was written before
    was = "[Desktop Entry]\nType=Application\nExec=/opt/AppKata.AppImage %U\nMimeType=text/plain;x-scheme-handler/appkata;\n"
    assert _entries_that_handle_links(was, "[Desktop Entry]\nExec=x %U\nMimeType=x-scheme-handler/appkatax;\n") == ["Exec=/opt/AppKata.AppImage %U"]


def test_install_self_keeps_the_download_and_skips_off_options(env):
    db, root, image = env["db"], env["root"], env["image"]
    selfinstall.install_self(db, root, version="0.1.0")
    assert image.exists()
    assert "MimeType" not in open(selfinstall.desktop_entry_path()).read()      # no appkata:// handler registered
    assert not os.path.exists(desktop.autostart_path())


def test_appkatas_own_menu_entry_escapes_its_path_and_a_folder_it_cannot_start_is_refused_first(env):
    # CR1.3-7: AppKata's own entry wrote its path in quotes and escaped nothing, as the apps' did,
    # so an install folder with a $, a %, a backtick or a backslash in its name gave AppKata a menu
    # entry that started something else or nothing. Its Exec= is read back by the specification's
    # rules; and a folder no entry can name (a quote, a line break) is refused before anything is
    # copied or recorded, with the error both callers report.
    from test_install_review import _exec_words
    db, home = env["db"], env["home"]
    root = str(home / "my apps" / "50% $ `id` back\\slash")
    rec = selfinstall.install_self(db, root, version="0.1.0")
    stable = os.path.join(root, "appkata", "AppKata.AppImage")
    exec_line = next(l for l in open(selfinstall.desktop_entry_path()).read().splitlines() if l.startswith("Exec="))
    assert rec["exec"] == stable and _exec_words(exec_line[len("Exec="):]) == [*_SH_EXEC, stable, "%U"], exec_line
    os.remove(selfinstall.desktop_entry_path())
    db.x("DELETE FROM installs")
    for bad in ('quo"te', "line\nbreak"):
        with pytest.raises(OSError, match="quote or a line break"):
            selfinstall.install_self(db, str(home / bad / "apps"), version="0.1.0")
        assert not (home / bad).exists()
    assert not os.path.exists(selfinstall.desktop_entry_path()) and db.one("SELECT * FROM installs") is None
    with pytest.raises(OSError, match="quote or a line break"):
        selfinstall.write_desktop_entry('/opt/quo"te/AppKata.AppImage')
    assert not os.path.exists(selfinstall.desktop_entry_path())


_SH_EXEC = ["/bin/sh", "-c", 'exec "$0" "$@"']        # AppKata's own entry: sh runs its program (#689's review, P4-2)


def _glib_starts(path):
    """What GLib starts from the entry at `path` as a desktop's menu does, with no file
    (Gio.DesktopAppInfo.launch): the program's output, "not shown" where GLib loads no app from it
    or its menu doesn't show it, or None where no system python3 has python3-gi (tier 1's
    container has it). shutil.which is the env fixture's stand-in here, so python3 is looked for
    by its path."""
    import subprocess
    py = next((p for p in ("/usr/bin/python3", "/bin/python3") if os.access(p, os.X_OK)), None)
    if not py or subprocess.run([py, "-c", "import gi"], capture_output=True).returncode:
        return None
    code = ("import sys, gi\ngi.require_version('Gio', '2.0')\nfrom gi.repository import Gio\n"
            "try:\n    i = Gio.DesktopAppInfo.new_from_filename(sys.argv[1])\nexcept TypeError:\n    i = None\n"
            "if not i or not i.should_show():\n    print('not shown', end='')\nelse:\n    i.launch([], None)\n")
    return subprocess.run([py, "-c", code, str(path)], capture_output=True, text=True, timeout=60).stdout


@pytest.mark.parametrize("folder", ["apps", "100% apps", "a%U b"], ids=["plain", "a percent", "a field code"])
def test_appkatas_own_menu_entry_starts_it_whatever_its_install_folder_holds(env, folder):
    # #689's review, P4-2: AppKata's own entry named its program, the stable link in the install
    # folder, as the entry's program. GLib looks for an entry's program before it reads %% as %, so
    # with a % in the install folder (Settings names it, R4.3.1) AppKata, installed and recorded,
    # was in no menu of Cinnamon, GNOME, MATE or Xfce, as an app was before #685. The entry's
    # program is /bin/sh, which runs the stable link by its own path with the opened files; here
    # the AppImage is a program that isn't a script (a copy of echo), which `/bin/sh "<path>"`
    # couldn't run, and GLib itself, where it is here, loads, shows and starts the entry.
    from test_install_review import _exec_words
    import subprocess
    db, home = env["db"], env["home"]
    with open("/bin/echo", "rb") as f:
        env["image"].write_bytes(f.read())
    root = str(home / folder)
    rec = selfinstall.install_self(db, root, version="0.1.0")
    stable = os.path.join(root, "appkata", "AppKata.AppImage")
    exec_line = next(l for l in open(selfinstall.desktop_entry_path()).read().splitlines() if l.startswith("Exec="))
    words = _exec_words(exec_line[len("Exec="):])
    assert rec["exec"] == stable and words == [*_SH_EXEC, stable, "%U"], exec_line
    if (glib := _glib_starts(selfinstall.desktop_entry_path())) is not None:
        assert glib == "\n", glib                                     # GLib shows the entry and starts echo, with no file
    started = subprocess.run(words[:-1] + ["a file.txt", "100%"], capture_output=True, text=True)
    assert (started.returncode, started.stdout, started.stderr) == (0, "a file.txt 100%\n", ""), started


def test_icon_falls_back_to_the_package(env, monkeypatch):
    monkeypatch.delenv("APPDIR")
    monkeypatch.setattr(selfinstall, "_render_png", lambda svg, dest: False)
    written = selfinstall.write_icons()
    assert written == [selfinstall.icon_paths()["svg"]]
    assert "<svg" in open(written[0]).read()


# How it slipped past (CR1, #722): every test gave the AppDir both icons, so the PNG was copied, or
# made the render fail, so the branch that renders the PNG beside its place and renames it over it
# never ran: with _render_whole made to return False, every test passed. These two run it, with Qt.
def test_the_png_icon_is_rendered_from_the_svg_where_the_package_has_none(env, monkeypatch):
    monkeypatch.delenv("APPDIR")                # a run from source, or an AppImage without the PNG
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    paths = selfinstall.icon_paths()
    assert selfinstall.write_icons() == [paths["svg"], paths["png"]]
    with open(paths["png"], "rb") as f:
        png = f.read()
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR" and len(png) > 1000
    assert (int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")) == (256, 256)
    assert os.listdir(os.path.dirname(paths["png"])) == ["appkata.png"]         # and nothing beside it
    # ...and over an icon that is there: the whole new one, with nothing beside it again
    with open(paths["png"], "wb") as f:
        f.write(b"an older icon")
    assert selfinstall.write_icons() == [paths["svg"], paths["png"]]
    with open(paths["png"], "rb") as f:
        assert f.read() == png
    assert os.listdir(os.path.dirname(paths["png"])) == ["appkata.png"]


def test_a_png_render_that_fails_leaves_the_icon_that_was_there_and_nothing_beside_it(env, monkeypatch):
    monkeypatch.delenv("APPDIR")
    paths, asked = selfinstall.icon_paths(), []
    os.makedirs(os.path.dirname(paths["png"]))
    with open(paths["png"], "wb") as f:
        f.write(b"an older icon")

    def stops_part_way(svg, dest):
        asked.append(dest)
        with open(dest, "wb") as f:
            f.write(b"\x89PNG part of")
        return False
    monkeypatch.setattr(selfinstall, "_render_png", stops_part_way)
    assert selfinstall.write_icons() == [paths["svg"]]
    assert len(asked) == 1 and asked[0] != paths["png"] and os.path.dirname(asked[0]) == os.path.dirname(paths["png"])
    assert os.listdir(os.path.dirname(paths["png"])) == ["appkata.png"]
    with open(paths["png"], "rb") as f:
        assert f.read() == b"an older icon"


def test_updates_keep_appkatas_own_menu_entry(env):
    """An update of the installed AppKata relinks AppKata.AppImage and adds no second launcher."""
    from appkata_core import install
    db, root = env["db"], env["root"]
    rec = selfinstall.install_self(db, root, version="0.1.0")
    t = rec["target"]
    new = os.path.join(t, "AppKata-0.2.0-x86_64.AppImage")
    open(new, "wb").close()
    rec2 = {**rec, "current": {"version": "0.2.0", "path": new, "exec": os.path.basename(new)}}
    install._activate(rec2, {"name": "AppKata", "url": APPKATA_REPO}, install.Portable(folder=root), t)
    assert os.readlink(os.path.join(t, "AppKata.AppImage")) == os.path.basename(new)
    assert not os.path.exists(os.path.join(os.path.dirname(selfinstall.desktop_entry_path()), "appkata-appkata.desktop"))
    assert os.path.exists(selfinstall.desktop_entry_path())


def test_a_fresh_start_lists_appkata_by_its_name_and_icon_before_any_sync(env, monkeypatch, tmp_path):
    # Review 3, R3-36: on the AppImage's first start, before any sync, the Apps view listed AppKata as
    # "appkata" (its URL's last part) with a letter for an icon: with no metadata synced, nothing read
    # its install record's name, and every tour screen stages a synced Catalog. A fresh database here.
    monkeypatch.setenv("HOME", str(env["home"]))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from appkata.backend import Backend
    be = Backend(db_path=str(tmp_path / "fresh.db"), heal=False)
    assert not be.lastSync
    me = [a for a in be.installedItems if a["url"] == APPKATA_REPO]
    assert len(me) == 1 and me[0]["name"] == "AppKata", me
    assert me[0]["icon"].endswith(".svg") and "<svg" in open(me[0]["icon"]).read(), me[0]["icon"]


def _writes_limited_to(size: int, call: str) -> subprocess.CompletedProcess:
    """`call` (Python) run by a Python of its own that can write no file past `size` bytes
    (RLIMIT_FSIZE, as `ulimit -f`), so a write stops part-way with its own error (EFBIG), as on a
    disk filled meanwhile or a quota, the file as far as it got. Its exit code is 0 when `call`
    raised that error."""
    import resource                         # Unix only: this file is skipped on Windows, after its imports
    code = (f"import errno, sys\nfrom appkata_core import selfinstall\ntry:\n    {call}\n"
            f"except OSError as e:\n    sys.exit(0 if e.errno == errno.EFBIG else 4)\nsys.exit(5)\n")

    def limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
    return subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                          preexec_fn=limit, capture_output=True, text=True, timeout=120)


def _files(folders):
    """Every file and link in `folders`, by its path: a file's bytes, a link's target."""
    return {os.path.join(d, n): ("-> " + os.readlink(os.path.join(d, n)) if os.path.islink(os.path.join(d, n))
                                 else open(os.path.join(d, n), "rb").read())
            for d in folders if os.path.isdir(d) for n in os.listdir(d)}


@pytest.mark.parametrize("write", ["the copy", "its menu entry", "its icon"])
def test_a_write_of_appkatas_own_install_that_fails_part_way_leaves_what_was_there(env, tmp_path, write):
    # #689's review, P7-B3: AppKata's own install emptied appkata.desktop before writing it, so a
    # write that failed (a quota, a disk filled meanwhile) left it part-written or empty: AppKata in
    # no app menu, until the next Install AppKata. Its icons were copied over in the same way, and a
    # copy of the AppImage that failed left a partial .new beside the install for good, holding the
    # space. Each is written whole beside its place now and renamed over it (R2.11.3.1). The write
    # fails here by a file size limit, in a process of its own: the write's own error.
    db, root, image = env["db"], env["root"], env["image"]
    if write == "the copy":
        image.write_bytes(b"\x7fELF" + b"\0" * 65536)
        call = f"selfinstall.install_self(None, {root!r}, image={str(image)!r}, version='0.2.0')"
    else:
        rec = selfinstall.install_self(db, root, version="0.1.0")
        if write == "its menu entry":
            call = f"selfinstall.write_desktop_entry({rec['exec']!r})"
        else:
            (tmp_path / "appdir/usr/share/icons/hicolor/scalable/apps/appkata.svg").write_text("<svg>" + "2" * 4096 + "</svg>")
            call = "selfinstall.write_icons()"
    folders = [selfinstall.target(root), os.path.dirname(selfinstall.desktop_entry_path()),
               *sorted({os.path.dirname(p) for p in selfinstall.icon_paths().values()})]
    before = _files(folders)
    r = _writes_limited_to(64, call)
    assert r.returncode == 0, (r.returncode, r.stderr)                  # the write failed, with its own error
    assert _files(folders) == before                                    # every file as it was, nothing beside them


def test_appkatas_start_removes_what_a_stopped_write_of_its_own_install_left(env, monkeypatch, tmp_path, caplog):
    # #689's review, P7-B3: a copy of the AppImage stopped part-way (AppKata killed, the power gone)
    # stayed beside the install for good, 100 MB of it, and so would a stopped write of the menu
    # entry or an icon, now that each is written beside its place. AppKata's start removes them, in
    # the install folder its record names and in the one Settings names (a first install that
    # stopped has no record), once the process that wrote them is gone: `appkata --install-self`
    # runs beside a running AppKata, so what a running process writes is kept, as is anything
    # beside them not of their shape. The App log names what it removed, in one line (P7-B1b).
    import logging
    from appkata_core import sandbox
    monkeypatch.setenv("HOME", str(env["home"]))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(sandbox, "userns_works", lambda refresh=False: False)
    rec = selfinstall.install_self(env["db"], env["root"], version="0.1.0")
    elsewhere = tmp_path / "elsewhere"
    gone = 4194305                                                      # no process has it: Linux's pids are below 2**22
    running = subprocess.Popen(["sleep", "120"])
    try:
        # (PR #1085's review, P1-7: and the two entries Settings writes beside their place too, since #723. No sweep
        # looked beside them: the list of places was the self-install's own files, and these two are desktop.py's)
        mine = [selfinstall.desktop_entry_path(), *selfinstall.icon_paths().values(), desktop.autostart_path(), desktop.scheme_entry_path()]
        assert len(mine) == len(set(mine)) and all(os.path.dirname(f).startswith(str(env["home"])) for f in mine[-2:])
        copies = [os.path.join(rec["target"], "AppKata-0.2.0-x86_64.AppImage"),
                  os.path.join(selfinstall.target(str(elsewhere)), "AppKata-0.2.0-x86_64.AppImage")]
        stopped = [f"{f}.{gone}.tmp" for f in mine + copies]
        kept = ([f"{f}.{running.pid}.tmp" for f in mine + copies]
                + [f"{mine[0]}.abc.tmp", f"{mine[0]}.1.2.tmp", f"{mine[0]}..tmp", f"{copies[0]}.new",
                   os.path.join(rec["target"], f"notes.{gone}.tmp"), os.path.join(rec["target"], f"AppKata.AppImage.x.{gone}.tmp")])
        for f in stopped + kept:
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "wb") as out:
                out.write(b"part of a file")
        from appkata.backend import Backend
        be = Backend(db_path=str(tmp_path / "appkata.db"), heal=False)
        try:
            be._prefs["installDir"] = str(elsewhere)                    # Settings' install folder, since moved
            caplog.set_level(logging.INFO, logger="appkata.selfinstall")
            be._heal_launchers_at_startup()
        finally:
            be._timer.stop()
        assert [f for f in stopped if os.path.lexists(f)] == []
        assert [f for f in kept if not os.path.lexists(f)] == []
        assert os.path.isfile(rec["current"]["path"]) and os.path.isfile(selfinstall.desktop_entry_path())
        said = [r.getMessage() for r in caplog.records if r.name == "appkata.selfinstall" and r.getMessage().startswith("removed")]
        assert said == ["removed what a stopped write of AppKata's own install left beside its files: " + ", ".join(stopped)], said
    finally:
        running.kill()
        running.wait()
