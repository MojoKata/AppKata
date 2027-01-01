"""The backend's own threads: what a worker hands back to the main thread gets there.

The backend does its slow work (a release's plan, a sync, an install) on Python threads and hands
the result to the main thread, where the screens and the catalog are. These tests run a real
Backend under a running event loop with real threads, as the application does: no test here patches
threading.Thread.start, since a worker run in line is already on the main thread and has nothing
to hand over.

How the class slipped past (CR1, #463): every backend test either called the step after the
hand-off itself (`_install`) or ran the worker in line, on the main thread, where a QTimer fires.
On a worker thread it never does: the thread has no Qt event loop, and ends."""

import ast
import contextlib
import glob
import io
import json
import os
import re
import threading
import time
import types
from http.client import IncompleteRead, InvalidURL

import pytest

import written

pytest.importorskip("PySide6")

from appkata_core import audit, catalog, channels, foreign, sandbox, sync      # noqa: E402
from appkata_core.db import now                      # noqa: E402

URL = "https://github.com/example/demo"
APPIMAGE = "demo-1.0-x86_64.AppImage"


def release(version, *files):
    """A release as a sync stores it, with these files."""
    return {"tag": "v" + version, "name": version, "version": version, "date": "2026-01-01T00:00:00Z", "prerelease": False,
            "notes": "", "html_url": f"{URL}/releases/v{version}",
            "assets": [{"name": f, "url": f"{URL}/releases/download/v{version}/{f}", "size": 1, "digest": "", "content_type": ""}
                       for f in files]}


def synced(db, *releases):
    """What a sync of the Demo app leaves in the database."""
    db.x("INSERT OR REPLACE INTO apps(url, name, releases) VALUES(?,?,?)", (URL, "Demo", json.dumps(list(releases))))


@pytest.fixture
def be(tmp_path, monkeypatch):
    """A real Backend on a database of its own, its workers on real threads. Nothing reaches the
    network or this machine's sandbox: a test stubs the sync it starts, and the releases' files are
    already in the database. A worker that raises fails the test."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(sandbox, "have_tools", lambda: False)          # no "Set up the sandbox?" from this machine
    monkeypatch.setattr(foreign, "scan", lambda db: None)              # nor its installed programs
    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda a: raised.append(f"{a.thread.name}: {a.exc_type.__name__}: {a.exc_value}"))
    before = set(threading.enumerate())
    from appkata.backend import Backend
    b = Backend(db_path=str(tmp_path / "appkata.db"), heal=False)
    yield b
    b._timer.stop()
    for t in set(threading.enumerate()) - before:                      # no worker outlives its database
        t.join(timeout=10)
    assert raised == []


@pytest.fixture(autouse=True)
def no_setup_outlives_its_test(request):
    """No test leaves a stand-in of AppKata's own setup behind (CR1, #884): not its worker, and not the end
    the worker hands to the main thread, which is delivered when an event loop next runs, in another test.
    How it slipped past: `be` waits for its workers, but the setup's worker ends by queuing its report, and
    nothing asked whether that had been taken. One such report let a quit go in the test after it. Asked
    after every test of this file, whatever fixture started the setup."""
    be = request.getfixturevalue("be") if "be" in request.fixturenames else None
    yield
    assert [t.name for t in threading.enumerate() if t.name == "own-setup"] == [], "a stand-in setup's worker is still running"
    assert be is None or not be._setup_begun, "a stand-in setup's end is still to be delivered"


def source(be, *releases):
    """The Demo app as a Source that has been synced."""
    be.db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (URL, "{}", now()))
    synced(be.db, *releases)
    be.reload()


def wait(done, seconds=5.0):
    """Run the event loop until done() holds, for `seconds` at most. Returns whether it held."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    poll = QTimer()
    poll.timeout.connect(lambda: done() and loop.quit())
    poll.start(5)
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
    poll.stop()
    return bool(done())


def on_main():
    return threading.current_thread() is threading.main_thread()


@pytest.fixture
def installs(be, monkeypatch):
    """Every call of the backend's `_install`, the step that queues an install: (on the main thread, its arguments)."""
    got = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: got.append((on_main(), a)))
    return got


# ---------------------------------------------------------------- a first install (R4.9.1; CR1, #463)

def test_a_first_install_with_nothing_to_ask_starts(be, installs):
    source(be, release("1.0", APPIMAGE))
    plan = be._plan(URL, "1.0")
    assert not plan["ask"] and not plan.get("error") and [c["name"] for c in plan["candidates"]] == [APPIMAGE]
    be.install(URL)
    assert wait(lambda: installs), "Install with no dialog to show never reached _install"
    assert not wait(lambda: len(installs) > 1, 0.2)
    assert installs == [(True, (URL, "", plan["candidates"][0]))]      # once, on the main thread, with the plan's file


def test_a_first_install_with_no_download_for_this_computer_says_so(be):
    source(be, release("1.0", "demo-1.0.dmg"))
    assert "no download for" in be._plan(URL, "1.0")["error"]
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((on_main(), kind, text)))
    be.install(URL)
    assert wait(lambda: toasts), "an install with no download for this computer said nothing"
    assert toasts == [(True, "error", "Demo: no download for this computer in 1.0")]
    assert wait(lambda: not be.busy)


# ---------------------------------------------------------------- a first install with a channel saved (R16.3.3; CR1.8-41)

@pytest.fixture
def a_flatpak_link(be, monkeypatch):
    """Demo with a Flatpak link of the user's on Flathub, on a computer with flatpak (the stand-in
    of tests/test_channels.py). Returns the stand-in and how each `flatpak install` is to end."""
    import subprocess
    from appkata_core import appstream, flatpak, platform
    from test_channels import TwoInstallations
    fp, ends = TwoInstallations(user=["flathub"]), []
    fp.offer("org.example.Demo", "1.0", "c0" * 32)

    def stream(args, progress=None, cancel=None):         # flatpak._stream, which runs the long commands itself
        how = ends.pop(0) if args[0] == "install" and ends else ""
        if how:
            fp.calls.append(list(args))
            return subprocess.CompletedProcess(args, *{"failed": (1, "", "error: No space left on device\n"),
                                                       "cancelled": (-15, "", "")}[how])      # ended as Cancel ends it: terminated
        return fp(args)
    monkeypatch.setattr(flatpak, "run", fp)
    monkeypatch.setattr(flatpak, "_stream", stream)
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(platform, "OS", "linux")
    monkeypatch.setattr(platform, "arch", lambda: "x86_64")
    monkeypatch.setattr(platform, "linux_family", lambda: "debian")
    return fp, ends


FLATPAK_INSTALL = ["install", "--user", "--noninteractive", "-y", "flathub", "org.example.Demo"]


@pytest.mark.skipif(os.name == "nt", reason="package channels are Linux's (R16)")
@pytest.mark.parametrize("files", [[APPIMAGE], ["demo-1.0.dmg"]], ids=["beside an AppImage", "the only way to install"])
@pytest.mark.parametrize("ended", ["failed", "cancelled", "Add Flathub? dismissed", "uninstalled since"])
def test_a_first_install_with_a_channel_saved_goes_through_that_channel(be, a_flatpak_link, monkeypatch, files, ended):
    # R16.3.3: "The answer (the channel, or the kind of file) is saved with the app (R4.9.3) and
    # used". The channel is saved before its install starts, so an app can have one saved and not
    # be installed. The next Install saw a saved choice and took the release's road, which knows
    # files only: the release's file was installed with no dialog, or an app with only a channel
    # had "no download for this computer".
    # How it slipped past: no test pressed Install twice; the first install's tests stop at the plan.
    from appkata_core import install
    fp, ends = a_flatpak_link
    if ended == "Add Flathub? dismissed":
        fp.remotes[False].clear()                                  # the user has no Flathub yet
    source(be, release("1.0", *files))
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": "org.example.Demo"}), URL))
    be.reload()
    plans, asked, toasts, from_a_release = [], [], [], []
    be.installPlan.connect(lambda plan: plans.append(dict(plan)))
    be.flathubNeeded.connect(lambda info: asked.append(dict(info)["option"]["channel"]))
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    monkeypatch.setattr(install, "install", lambda *a, **k: from_a_release.append(a[2].name))
    is_installed = lambda: bool((be._app(URL) or {}).get("installed"))        # noqa: E731
    settled = lambda: not be.busy and not be._install_lock.locked()           # noqa: E731

    # the first Install: the dialog asks, the user picks the Flatpak, and the install ends as `ended`
    be.install(URL)
    assert wait(lambda: plans), "the first install of an app with a channel showed no dialog"
    card = next(c for c in plans[0]["cards"] if c["channel"] == "flatpak")
    ends[:] = [ended] if ended in ("failed", "cancelled") else []
    be.installWith(URL, {"channel": "flatpak", "label": card["label"], "option": card, "updates": "", "install": True})
    if ended == "Add Flathub? dismissed":
        assert wait(lambda: asked == ["flatpak"] and settled())
    elif ended == "uninstalled since":
        assert wait(lambda: is_installed() and settled())
        be.uninstall(URL)
        assert wait(lambda: not is_installed() and settled())
    else:
        assert wait(lambda: any(kind == "error" for kind, _ in toasts) and settled()), toasts
    assert not is_installed() and be._app(URL)["installChoice"]["channel"] == "flatpak"
    before = len(fp.ran("install"))
    assert before == (0 if ended == "Add Flathub? dismissed" else 1)
    del toasts[:]

    # Install again: through the Flatpak, with no dialog, and nothing of the release's is taken
    be.install(URL)
    if ended == "Add Flathub? dismissed":
        assert wait(lambda: asked == ["flatpak", "flatpak"] and settled()), (asked, toasts, from_a_release)
        assert fp.ran("install") == [] and not is_installed()
    else:
        assert wait(lambda: is_installed() and settled()), (toasts, from_a_release, fp.ran("install"))
        assert fp.ran("install") == [FLATPAK_INSTALL] * 2
        assert be.db.one("SELECT kind, asset FROM installs WHERE url=?", (URL,)) == {"kind": "flatpak", "asset": "flathub org.example.Demo"}
    assert from_a_release == [] and len(plans) == 1 and not any(kind == "error" for kind, _ in toasts), (from_a_release, toasts)
    req = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "requirements", "R16-package-channels.md"),
               encoding="utf-8").read()
    assert "**Install** then goes through that channel again without asking" in " ".join(req[req.index("R16.3.3. "):req.index("R16.3.4. ")].split())


@pytest.mark.skipif(os.name == "nt", reason="package channels are Linux's (R16)")
def test_a_saved_channel_that_is_no_longer_offered_is_decided_as_a_first_install(be, a_flatpak_link, installs):
    # the link is gone since the choice was saved: the plan has the release's file alone, and
    # nothing to ask
    fp, _ = a_flatpak_link
    source(be, release("1.0", APPIMAGE))
    be._answer_install_dialog(URL, {"channel": "flatpak"})
    be.reload()
    plan = be._plan(URL, "1.0")
    assert [c["channel"] for c in plan["cards"]] == ["release"] and not plan["ask"]
    be.install(URL)
    assert wait(lambda: installs) and not wait(lambda: len(installs) > 1, 0.2)
    assert installs == [(True, (URL, "", plan["candidates"][0]))] and fp.ran("install") == []


# R16.3.3 (pr-review of #779, P1-3, as the owner decided it): the choice was saved as "flatpak" or
# "package" alone, so a later Install went through whatever card of that kind was offered then:
# another app ID or remote after a link changed, or a build whose link check has failed since,
# with no dialog and no warning. How it slipped past: the test above presses Install twice with
# the link as it was. The class is "a saved answer used for something it wasn't an answer about",
# and each case below changes what the channel offers between the two presses.
A_CARD_THAT_CHANGED = {       # what changed since the choice → the Source's link then, and the card the dialog shows
    "the link names another app": ("org.example.Other", ("org.example.Other", "flathub", "unchecked")),
    "the link names another remote": ("vendor org.example.Demo", ("org.example.Demo", "vendor", "unchecked")),
    "its link check has failed since": ("org.example.Demo", ("org.example.Demo", "flathub", "mismatch")),
}


@pytest.mark.skipif(os.name == "nt", reason="package channels are Linux's (R16)")
@pytest.mark.parametrize("files", [[APPIMAGE], ["demo-1.0.dmg"]], ids=["beside an AppImage", "the only way to install"])
@pytest.mark.parametrize("changed", [None, *A_CARD_THAT_CHANGED], ids=["nothing changed", *A_CARD_THAT_CHANGED])
def test_a_saved_channel_is_installed_unasked_only_for_the_card_it_was_chosen_from(be, a_flatpak_link, monkeypatch, files, changed):
    import reqdocs
    from appkata_core import install
    fp, ends = a_flatpak_link
    fp.remotes[False].append("vendor")
    fp.offer("org.example.Other", "9.0", "d0" * 32)
    source(be, release("1.0", *files))
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": "org.example.Demo"}), URL))
    be.reload()
    plans, toasts, from_a_release = [], [], []
    be.installPlan.connect(lambda plan: plans.append(dict(plan)))
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    monkeypatch.setattr(install, "install", lambda *a, **k: from_a_release.append(a[2].name))
    settled = lambda: not be.busy and not be._install_lock.locked()           # noqa: E731

    # the first Install: the dialog asks, the user picks the Flatpak, and its install fails
    be.install(URL)
    assert wait(lambda: plans)
    card = next(c for c in plans[0]["cards"] if c["channel"] == "flatpak")
    ends[:] = ["failed"]
    be.installWith(URL, {"channel": "flatpak", "label": card["label"], "option": card, "updates": "", "install": True})
    assert wait(lambda: any(kind == "error" for kind, _ in toasts) and settled()), toasts
    choice = be._app(URL)["installChoice"]
    assert (choice["channel"], choice["value"], choice["remote"]) == ("flatpak", "org.example.Demo", "flathub")     # the card, not its kind alone
    assert fp.ran("install") == [FLATPAK_INSTALL]

    if changed:
        link, (value, remote, state) = A_CARD_THAT_CHANGED[changed]
        be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": link}), URL))
        if state == "mismatch":
            be.db.x("INSERT INTO channel_checks(url, kind, value, state, detail) VALUES(?,?,?,?,?)",
                    (URL, "flatpak", "org.example.Demo", "mismatch", "its build comes from github.com/someone/fork"))
        be.reload()
    be.install(URL)
    if not changed:
        assert wait(lambda: bool((be._app(URL) or {}).get("installed")) and settled())
        assert fp.ran("install") == [FLATPAK_INSTALL] * 2 and len(plans) == 1
    else:
        # decided as a first install: the dialog, with the card as it is now, and nothing installed
        assert wait(lambda: len(plans) == 2 and settled()), (plans, toasts)
        assert not wait(lambda: len(fp.ran("install")) > 1, 0.3) and not (be._app(URL) or {}).get("installed")
        now_offered = next(c for c in plans[1]["cards"] if c["channel"] == "flatpak")
        assert (now_offered["value"], now_offered["remote"], now_offered["state"]) == (value, remote, state)
        assert plans[1]["chosen"] == 0                    # the dialog's pick is a first install's: the first card
    assert from_a_release == []
    text = " ".join(reqdocs.item("R16.3.3").split())
    assert "A channel is saved as the card it was chosen from: the Flatpak's app ID and remote, or the package's name." in text
    assert "only while the card offered now has the same ones and its link check (R16.1.4) hasn't failed" in text


# ---------------------------------------------------------------- Add and install (R7.2; CR1, #463)

def test_add_and_install_installs_once_the_source_is_synced(be, installs, monkeypatch):
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: synced(db, release("1.0", APPIMAGE)))
    be.addSourceWith(URL, True, {})
    assert wait(lambda: installs), "Add and install added the Source and never installed"
    assert not wait(lambda: len(installs) > 1, 0.2)
    assert [(main, a[:2], a[2]["name"]) for main, a in installs] == [(True, (URL, ""), APPIMAGE)]
    assert be._app(URL)["version"] == "1.0"


def test_add_alone_installs_nothing(be, installs, monkeypatch):
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: synced(db, release("1.0", APPIMAGE)))
    be.addSourceWith(URL, False, {})
    assert wait(lambda: (be._app(URL) or {}).get("version") == "1.0")
    assert not wait(lambda: installs, 0.3)


# ---------------------------------------------------------------- what follows a sync (R9.3, R10.6.5; CR1, #464)

def installed(be, version):
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", version, "2026-01-01T00:00:00Z", APPIMAGE, "appimage", "{}", now()))
    be.reload()


def finds(monkeypatch, *found):
    """The next sync finds these: each a function of the database, as a sync writes what it fetched."""
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None, **k: [f(db) for f in found])


def a_newer_release(db):
    synced(db, release("1.1", APPIMAGE), release("1.0", APPIMAGE))


def a_veto_of_the_installed_version(db):
    tid = db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)",
               ("https://example.org/trust", "Desk", 0, "abc", 3)).lastrowid
    said = {"_app": {"trust": 4}, "_versions": [{"v": "1.0", "text": "Backdoored.", "details": [], "opts": {}, "verdict": {"trust": 0}}]}
    db.x("INSERT INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
         (tid, URL, "Demo", URL, "[]", 0, 4, "An editor.", json.dumps(said)))      # the table row is its newest review's


@pytest.fixture
def notes(be):
    """The system notifications the backend asks the tray to show: (on the main thread, title, text)."""
    got = []
    be.notify.connect(lambda title, text: got.append((on_main(), title, text)))
    return got


@pytest.fixture
def followed(be, monkeypatch):
    """One entry each time what a background check does after its sync has run."""
    ran, sync_now = [], be.syncNow
    monkeypatch.setattr(be, "syncNow", lambda after=None: sync_now(lambda: (after(), ran.append(on_main()))))
    return ran


def test_what_follows_a_sync_runs_on_the_main_thread_once_the_catalog_has_what_it_found(be, monkeypatch):
    source(be, release("1.0", APPIMAGE))
    finds(monkeypatch, a_newer_release)
    seen = []
    be.syncNow(lambda: seen.append((on_main(), be.syncing, be._app(URL)["version"])))
    assert wait(lambda: seen), "what was to follow the sync never ran"
    assert not wait(lambda: len(seen) > 1, 0.2)
    assert seen == [(True, False, "1.1")]


def test_a_sync_with_nothing_to_follow_it_still_shows_what_it_found(be, monkeypatch):
    source(be, release("1.0", APPIMAGE))
    finds(monkeypatch, a_newer_release)
    be.sync()
    assert wait(lambda: be._app(URL)["version"] == "1.1") and not be.syncing


def test_a_background_check_that_finds_an_update_shows_a_notification(be, notes, monkeypatch):
    source(be, release("1.0", APPIMAGE))
    installed(be, "1.0")
    finds(monkeypatch, a_newer_release)
    assert be.updateCount == 0
    be._background_sync()
    assert wait(lambda: notes), "new updates were found and no notification was shown"
    assert notes == [(True, "1 app update available", "Demo")]


def test_a_background_check_that_newly_vetoes_the_installed_version_shows_a_notification(be, notes, monkeypatch):
    source(be, release("1.0", APPIMAGE))
    installed(be, "1.0")
    finds(monkeypatch, a_veto_of_the_installed_version)
    be._background_sync()
    assert wait(lambda: notes), "the installed version was newly vetoed and no notification was shown"
    assert notes == [(True, "A trusted reviewer says to avoid Demo 1.0", "Backdoored.")]


@pytest.mark.parametrize("on, found", [(False, (a_newer_release, a_veto_of_the_installed_version)), (True, ())],
                         ids=["notifications-off", "nothing-new"])
def test_a_background_check_shows_no_notification_when_they_are_off_or_nothing_is_new(be, notes, followed, monkeypatch, on, found):
    source(be, release("1.0", APPIMAGE))
    installed(be, "1.0")
    be._prefs["notifications"] = on
    finds(monkeypatch, *found)
    be._background_sync()
    assert wait(lambda: followed), "what follows a background check's sync never ran"
    assert followed == [True] and notes == []
    assert be.updateCount == len(found) // 2 and bool(be._app(URL)["installedVetoed"]) == bool(found)   # the sync did find them


# ---------------------------------------------------------------- the class: every hand-off from a worker

TIMERS = {"QTimer", "singleShot", "startTimer"}                     # Qt's names for a timer and for starting one
# threads the reader doesn't follow: a module that starts one may name no timer at all
OTHER_THREADS = {"ThreadPoolExecutor", "Timer", "QThread", "QThreadPool", "QRunnable", "start_new_thread"}


def named(node, names):
    """Each name, attribute or import under `node` that is one of `names`, however it is reached (`QTimer`, `QtCore.QTimer`)."""
    def said(n):
        return {n.id} if isinstance(n, ast.Name) else {n.attr} if isinstance(n, ast.Attribute) else \
            {n.name.split(".")[-1], n.asname} if isinstance(n, ast.alias) else set()
    return [n for n in ast.walk(node) if said(n) & names]


def unread_threads(tree):
    """A module's names for the threads the reader doesn't follow: the kinds of OTHER_THREADS, and
    any kind it imports by another name (`Thread as T`)."""
    return OTHER_THREADS | {a.asname for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                            for a in n.names if a.asname and a.name.split(".")[-1] in {"Thread"} | OTHER_THREADS}


def timer_names(tree):
    """What a module calls a timer: Qt's names, each other name it imports one by (`QTimer as Later`)
    and each attribute of `self` it keeps one in (`self._timer = QTimer(self)`)."""
    names = TIMERS | {a.asname for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                      for a in n.names if a.asname and a.name.split(".")[-1] in TIMERS}
    kept = {t.attr for n in ast.walk(tree) if isinstance(n, ast.Assign) and named(n.value, names)
            for t in n.targets if isinstance(t, ast.Attribute) and ast.unparse(t.value) == "self"}
    return names | kept


def worker_timers(text):
    """Each Qt timer a module's worker threads come to, as "line N: <the call>". A timer belongs to
    the thread that makes it and needs that thread's event loop, which a Python thread doesn't have:
    what a worker hands to the main thread goes by a signal.

    A worker's code is what a threading.Thread is given as its target, and all that code names in
    its module, and so on: a function or a lambda defined in the same method (called there, or
    handed to other code as a callback), a function of the module, and a method or property of
    `self`. A timer is one however it is named (timer_names), called or not. A thread whose target
    can't be told is listed too. What the reader doesn't follow is a call out of the module:
    timers_within_reach holds the modules such a call can reach to no timer at all."""
    tree = ast.parse(text)
    timers = timer_names(tree)
    plain = {f.name: [f] for f in tree.body if isinstance(f, ast.FunctionDef)}
    top_of, beside, methods = {}, {}, {}           # by each function or method at the top of the module or of a class
    for owner in [tree] + [c for c in tree.body if isinstance(c, ast.ClassDef)]:
        own = {f.name: f for f in owner.body if isinstance(f, ast.FunctionDef)}
        for top in own.values():
            beside[top], methods[top] = {}, own if owner is not tree else {}
            for n in ast.walk(top):
                top_of[n] = top
                if isinstance(n, ast.FunctionDef) and n is not top:
                    beside[top].setdefault(n.name, []).append(n)
                elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Lambda):
                    for t in [t for t in n.targets if isinstance(t, ast.Name)]:
                        beside[top].setdefault(t.id, []).append(n.value)

    def stands_for(node):
        """The module's code that the names under `node` stand for."""
        top, out = top_of.get(node), []
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                out += beside.get(top, {}).get(n.id) or plain.get(n.id) or []
            elif isinstance(n, ast.Attribute) and ast.unparse(n.value) == "self" and n.attr in methods.get(top, {}):
                out.append(methods[top][n.attr])
        return out

    todo, unknown = [], []
    for call in [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] == "Thread"]:
        target = next((k.value for k in call.keywords if k.arg == "target"), call.args[1] if len(call.args) > 1 else None)
        runs = [target] if isinstance(target, ast.Lambda) else stands_for(target) if isinstance(target, (ast.Name, ast.Attribute)) else []
        if not runs:
            unknown.append(f"line {call.lineno}: what does this thread run? {ast.unparse(call)}")
        todo += runs
    seen, found = set(), set()
    while todo:
        code = todo.pop()
        if code in seen:
            continue
        seen.add(code)
        told = set()
        for n in ast.walk(code):                   # an outer node comes before what is in it
            call = isinstance(n, ast.Call) and named(n.func, timers)
            if call or (n not in told and named(n, timers)[:1] == [n]):
                found.add((n.lineno, ast.unparse(n)))
                told.update(ast.walk(n.func if call else n))
        todo += stands_for(code)
    return [f"line {line}: {what}" for line, what in sorted(found)] + unknown


def timers_within_reach(sources):
    """Each timer a worker thread of these modules could come to, as "<module>: line N: ...".
    `sources` is {a module's path under src/: its text}. In a module that starts threads it is what
    worker_timers finds there. The reader doesn't follow a call out of its module (`self.ch.cards()`,
    `install.install(...)`), so every module that one imports, itself or through another, may name
    no timer at all; and the same for the module itself where it starts threads of another kind."""
    trees = {path: ast.parse(text) for path, text in sources.items()}
    name = {path: path[:-3].replace("/", ".").removesuffix(".__init__") for path in sources}
    path_of = {dotted: path for path, dotted in name.items()}
    imports = {}
    for path, tree in trees.items():
        package = name[path] if path.endswith("/__init__.py") else name[path].rpartition(".")[0]
        got = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                got |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                above = package.split(".")[:len(package.split(".")) - n.level + 1] if n.level else []      # `from . import x`
                base = ".".join(above + ([n.module] if n.module else []))
                got |= {base} | {f"{base}.{a.name}" for a in n.names}
        got |= {dotted[:i] for dotted in got for i, c in enumerate(dotted) if c == "."}        # a module's packages are imported with it
        imports[path] = {path_of[dotted] for dotted in got if dotted in path_of}
    out = []
    for path in sorted(p for p, tree in trees.items() if named(tree, {"Thread"} | unread_threads(tree))):
        out += [f"{path}: {timer}" for timer in worker_timers(sources[path])]
        reach, todo = set(), [path]
        while todo:
            for other in imports[todo.pop()] - reach - {path}:
                reach.add(other)
                todo.append(other)
        for other in sorted(reach | ({path} if named(trees[path], unread_threads(trees[path])) else set())):
            lines = sorted({n.lineno for n in named(trees[other], timer_names(trees[other]))})
            if lines:
                out.append(f"{other}: line {lines[0]}: a timer, in a module the threads of {path} can reach unread")
    return out


# A module in the backend's shape. A line marked "found" is a timer one of its workers comes to, by
# the way the line says; "unknown" is a thread the reader can't follow; any other timer is the main thread's.
SAMPLE = '''
from PySide6 import QtCore
from PySide6.QtCore import QTimer, QTimer as Later


def tidy(db):
    QtCore.QTimer.singleShot(0, db.close)                       # found: a function of the module, the timer named through QtCore


def never_named():
    QTimer.singleShot(0, print)


class Backend:
    def __init__(self):
        self._timer = QTimer(self)

    def install(self, url):
        def prog(got, total):
            Later.singleShot(0, self.busyChanged.emit)          # found: a callback handed to other code, the timer imported by another name
        def helper():
            QTimer.singleShot(0, self.reload)                   # found: a function beside the worker, called by its name
        check = lambda: self.startTimer(50)                     # found: a lambda beside the worker
        def work():
            install.install(url, prog)
            sync.sync_all(self.db, on_item=lambda: QTimer.singleShot(0, self.reload))   # found: a lambda in the worker
            tidy(self.db) or helper() or check()
            self._arm()
            QTimer.singleShot(0, lambda: self._install(url, ""))                         # found: the worker itself
        threading.Thread(target=work, daemon=True).start()
        QTimer.singleShot(0, self.reload)

    def start(self, run):
        threading.Thread(target=self._heal, name="heal").start()
        threading.Thread(target=lambda: self._later()).start()
        threading.Thread(target=run).start()                    # unknown: `run` is whatever the caller gave

    def _heal(self):
        later = QTimer.singleShot                               # found: a method as the target, the timer not called here
        return later, self.count

    @property
    def count(self):
        return QTimer(self)                                     # found: a property the worker reads

    def _later(self):
        self._timer.start(5)                                    # found: a lambda as the target, the backend's own timer

    def _arm(self):
        self._timer.stop()                                      # found: a method the worker calls, the backend's own timer

    def sync(self):
        QTimer.singleShot(5, self.start)
'''


def test_a_worker_threads_timer_is_found_however_the_thread_reaches_it():
    marked = {kind: [n for n, line in enumerate(SAMPLE.split("\n"), 1) if f"# {kind}: " in line] for kind in ("found", "unknown")}
    got = worker_timers(SAMPLE)
    assert [int(line.split()[1].rstrip(":")) for line in got if "what does this thread run?" not in line] == marked["found"], got
    assert [int(line.split()[1].rstrip(":")) for line in got if "what does this thread run?" in line] == marked["unknown"], got
    assert got[-1] == f"line {marked['unknown'][0]}: what does this thread run? threading.Thread(target=run)"
    assert "line 29: QTimer.singleShot(0, lambda: self._install(url, ''))" in got and 29 in marked["found"]


def test_a_timer_is_found_in_any_module_a_worker_thread_can_call_into():
    timer = "from PySide6.QtCore import QTimer as Later\nLater.singleShot(0, print)\n"
    sources = {
        "app/__init__.py": "",
        "app/backend.py": "import threading\nfrom . import prefs as prefs_mod\nfrom .channelui import Channels\n"
                          "def go():\n    from app_core import sync\n    threading.Thread(target=lambda: Channels().cards()).start()\n",
        "app/channelui.py": "import app_core.db\nclass Channels:\n    def cards(self): pass\n",
        "app/prefs.py": "",
        "app/window.py": "from .backend import go\n" + timer,                  # the main thread's: it imports the backend, not the other way
        "app_core/__init__.py": "", "app_core/db.py": "", "app_core/sync.py": "from concurrent.futures import ThreadPoolExecutor\n",
        "app_core/other.py": timer,                                             # no module with threads imports it
    }
    assert timers_within_reach(sources) == []
    for path in ("app/__init__.py", "app/channelui.py", "app/prefs.py", "app_core/__init__.py", "app_core/db.py", "app_core/sync.py"):
        line = sources[path].count("\n") + 1
        assert timers_within_reach({**sources, path: sources[path] + timer})[0] == \
            f"{path}: line {line}: a timer, in a module the threads of app/backend.py can reach unread", path
    # its own threads' timers, by the reader; with threads the reader can't follow, any timer at all
    assert timers_within_reach({"app/backend.py": SAMPLE})[0] == "app/backend.py: line 7: QtCore.QTimer.singleShot(0, db.close)"
    for threads in (sources["app_core/sync.py"], "from threading import Thread as T\n"):
        assert timers_within_reach({"app_core/sync.py": threads + timer}) == [
            "app_core/sync.py: line 2: a timer, in a module the threads of app_core/sync.py can reach unread"]
    assert timers_within_reach({"app_core/other.py": "import threading\n" + timer}) == []      # it starts none


def test_no_worker_thread_of_the_application_makes_a_timer():
    # CR1, #463 and #464: three hand-offs were QTimer.singleShot calls on a worker thread, and none ever ran
    sources = {}
    for path in glob.glob(written.path("src/**/*.py"), recursive=True):
        with open(path, encoding="utf-8") as f:
            sources[os.path.relpath(path, written.path("src")).replace(os.sep, "/")] = f.read()
    assert {"appkata/backend.py", "appkata/channelui.py", "appkata_core/install.py"} <= set(sources)
    assert timers_within_reach(sources) == []


# ---------------------------------------------------------------- an API token's host (R11.1.6; CR1, #297)
def test_a_token_is_kept_under_the_one_address_it_belongs_to(be):
    """Settings' host field took any text as the key, and Http looked a token up under another: what
    is typed is kept as a Source's host is written, which is the key every request looks up."""
    be.setToken("Git.Example.org:3000", "on-the-port")
    be.setToken("https://git.example.org:443/o/r", "on-the-default-port")
    kept = {"git.example.org:3000": "on-the-port", "git.example.org": "on-the-default-port"}
    assert be.db.get("tokens") == kept == be.http.tokens
    assert [row["host"] for row in be.tokenHosts] == ["git.example.org", "git.example.org:3000"]
    be.setToken("git.example.org:3000", "")                        # the row's trash button
    assert be.db.get("tokens") == {"git.example.org": "on-the-default-port"} == be.http.tokens


def test_a_tokens_row_and_its_audit_line_show_its_host_in_its_script_and_it_is_kept_as_it_is_sent(be):
    """The review's pass 8, P8-1, as the owner decided it: a token is kept under its host in the form
    it is sent, the key every rule compares, and Settings' row and the Audit showed that key, so a
    token typed `übung.lan` for the Source `übung.lan` was listed as `xn--bung-zra.lan`."""
    be.setToken("Übung.lan", "typed-in-its-script")
    be.setToken("https://gitea.xn--bung-zra.lan:3000/o/r", "pasted-in-its-idna-form")
    be.setToken("[::1]:3000", "an-address")
    kept = {"xn--bung-zra.lan": "typed-in-its-script", "gitea.xn--bung-zra.lan:3000": "pasted-in-its-idna-form",
            "[::1]:3000": "an-address"}
    assert be.db.get("tokens") == kept == be.http.tokens
    assert [row["host"] for row in be.tokenHosts] == ["[::1]:3000", "gitea.übung.lan:3000", "übung.lan"]
    said = [(e["action"], e["subject"]) for e in audit.page(be.db, kind="setting")][::-1]
    assert said == [("set an API token for", "übung.lan"), ("set an API token for", "gitea.übung.lan:3000"),
                    ("set an API token for", "[::1]:3000")]
    be.setToken("übung.lan", "")                                    # the row's trash button, with the host it shows
    assert be.db.get("tokens") == {k: v for k, v in kept.items() if k != "xn--bung-zra.lan"} == be.http.tokens
    assert audit.page(be.db, kind="setting")[0]["subject"] == "übung.lan"


@pytest.mark.parametrize("typed, said", [
    ("Straße.example", "straße.example: a name with ß in it"), ("https://stra%C3%9Fe.example:3000/o/r", "straße.example:3000: a name with ß in it"),
    ("σίσυφος.example", "σίσυφος.example: a name with ς in it"),
    ("می\u200cخواهم.example", "می\u200cخواهم.example: a name with a zero-width non-joiner (U+200C) in it"),
    ("ශ්\u200dරී.example", "ශ්\u200dරී.example: a name with a zero-width joiner (U+200D) in it"),
])
def test_a_token_typed_for_a_name_idna_2003_and_2008_read_apart_isnt_kept_and_a_toast_says_why(be, typed, said):
    """The review's pass 7, P7-1: such a name's IDNA 2003 form, which Http sends a name in, is
    another host than the one it names, and a token typed for it was kept under that other host."""
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    logged = audit.count(be.db)
    be.setToken(typed, "a-token")
    assert be.db.get("tokens", {}) == {} == be.http.tokens and audit.count(be.db) == logged
    # In the form Http's own refusal of such a name has (R3.1.1), "<thing> <state> (<host>): <cause> (<action>)". It was
    # "No token kept for <host>: ...; typed in its IDNA 2008 form (xn--…), it is", the old words #1030 took out of
    # http.py alone, and #1020's table then held them as they were (#1042's review, P1-106).
    host, _, why = said.partition(": ")
    text = toasts[0][1]
    assert [kind for kind, _ in toasts] == ["error"] and text.startswith(f"Token not kept ({host}): {why} is two different hosts, one by IDNA 2003")
    assert text.endswith(" (write the host in its IDNA 2008 form, xn--…)") and "AppKata" not in text and ", it is" not in text and "No token" not in text
    assert re.fullmatch(r"Token not kept \([^()]+\): [^:]+ \([^()]+\)", text), text         # (a reason may name a character, "(U+200C)")


@pytest.mark.parametrize("typed, kept", [
    ("straße.example", {}),                                         # refused, as above
    ("git.example.org", {"git.example.org": "made-once-1234"}),
])
def test_settings_plus_empties_the_token_field_only_once_the_token_is_kept(be, typed, kept):
    """The review's pass 12, P12-2: Settings' "+" emptied the token field after every setToken, and
    since pass 7 setToken can refuse a host and keep nothing, so a pasted token, which a forge shows
    once, was lost along with the refusal. The real dialog, offscreen, against the real Backend."""
    from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append(kind))
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; SettingsDialog { objectName: "settings" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings-tokens.qml")))
    assert engine.rootObjects(), "Settings did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "settings")
        QMetaObject.invokeMethod(dlg, "show")                       # as Main.qml opens Settings
        within = dlg.findChildren(QObject)
        host = next(o for o in within if o.property("placeholder") == "host or host:port")
        token = next(o for o in within if o.property("placeholder") == "Paste a token")
        plus = next(o for o in within if o.property("tip") == "Add token")
        host.setProperty("text", typed)
        token.setProperty("text", "made-once-1234")
        assert plus.property("enabledButton")
        plus.clicked.emit()
        assert be.db.get("tokens", {}) == kept
        if kept:
            assert (token.property("text"), toasts) == ("", [])
        else:                                                       # both fields as typed, to add again
            assert (host.property("text"), token.property("text"), toasts) == (typed, "made-once-1234", ["error"])
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# ---------------------------------------------------------------- the Add source preview (R7.2; CR1, #269)

class Answer(io.BytesIO):
    """A forge's answer to one request, as Http reads one."""

    def __init__(self, url, body):
        super().__init__(json.dumps(body).encode())
        self.url, self.headers = url, {}

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def a_forge_that_answers(info):
    """Http's opener for a host that says it runs Forgejo, and answers `info` for the project itself:
    what a forge can answer, or the error that opening its address ends in."""
    def open_(req, timeout=0):
        if req.full_url.endswith("/api/v1/version"):
            return Answer(req.full_url, {"version": "11.0.1+gitea-1.22.0"})
        if isinstance(info, BaseException):
            raise info
        return Answer(req.full_url, info)
    return open_


@pytest.mark.parametrize("info, says", [
    (["a", "list"], "unexpected error (AttributeError"),            # a forge's answer of another shape
    ({"name": "r", "full_name": 7}, "unexpected error (AttributeError"),
    (RuntimeError("anything at all"), "unexpected error (RuntimeError: anything at all)"),
    (InvalidURL("URL can't contain control characters"), "can't be sent"),      # Http's own errors, as before
    (IncompleteRead(b"half", 96), "cut its answer short"),
], ids=["a-list", "a-number-for-a-name", "RuntimeError", "InvalidURL", "IncompleteRead"])
def test_the_add_source_preview_answers_whatever_asking_the_forge_ends_in(be, monkeypatch, info, says):
    """The preview's thread caught a ValueError and a SourceError: anything else ended it, and the Add
    source dialog waited for an answer that never came."""
    from appkata_core import http
    waits = types.SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=lambda seconds: None)
    monkeypatch.setattr(http, "time", waits)                 # a cut answer is asked for three times: no waiting between
    be.http = http.Http(opener=a_forge_that_answers(info))
    got = []
    be.sourcePreview.connect(got.append)
    be.previewSource("https://git.example.org/o/r")
    assert wait(lambda: got), "the preview never answered"
    assert got[0]["ok"] is False and says in got[0]["error"] and got[0]["host"] == "git.example.org", got


# ---------------------------------------------------------------- Source settings' download filter is RE2 (R2.6.4, R2.6.7; CR1, #249)
# The filter typed here runs on RE2, as a Trust's does (tests/test_core.py has the engine's tests and
# how the fault slipped past): what RE2 doesn't take is not a valid filter, and Save stays off.
@pytest.mark.parametrize("typed, why", [
    (r"(\w+)-\1\.AppImage$", r"invalid escape sequence: \1"),          # a back-reference
    (r"^(?!.*arm64).*\.AppImage$", "invalid perl operator: (?!"),       # a lookaround
    ("(", "missing ): ("),                                              # as before: no regex at all
], ids=["back-reference", "lookaround", "unclosed"])
def test_source_settings_refuse_a_filter_that_isnt_valid_re2_and_save_stays_off(be, typed, why):
    source(be, release("1.0", APPIMAGE))
    assert be.previewAssetFilter(URL, typed) == {"file": "", "note": f"Not valid RE2 syntax: {why}", "bad": True}
    assert be.previewAssetFilter(URL, r"X86_64\.appimage$") == {"file": APPIMAGE, "note": "", "kind": "appimage"}
    from appkata import backend
    with open(os.path.join(os.path.dirname(backend.__file__), "qml", "SourceSettingsDialog.qml"), encoding="utf-8") as f:
        save = next(line for line in f if 'text: "Save"' in line)
    assert "enabledButton: !root.preview.bad" in save           # Save follows the preview's `bad`


def test_an_empty_download_filter_previews_the_manifests_choice_as_the_install_takes_it(be):
    """R2.6.7, R4.2 (CR1 #271): with no filter typed, the preview is the file the catalog and the
    install choose, which the project's manifest (R2.7) names before AppKata's own choice does."""
    tarball = "demo-1.0-linux-x86_64.tar.gz"
    source(be, release("1.0", APPIMAGE, tarball))
    assert be.previewAssetFilter(URL, "") == {"file": APPIMAGE, "note": "", "kind": "appimage"}
    be.db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (URL, json.dumps({"assets": {"linux": r"\.tar\.gz$"}})))
    be.reload()
    assert be.previewAssetFilter(URL, "") == {"file": tarball, "note": "", "kind": "tarball"}
    assert next(a for a in be._apps if a["url"] == URL)["asset"]["name"] == tarball
    assert be.previewAssetFilter(URL, "AppImage") == {"file": APPIMAGE, "note": "", "kind": "appimage"}       # what is typed comes first


# ---------------------------------------------------------------- no filter that isn't valid is kept, and one that is stops nothing (R2.6.4, R2.6.7; CR1, #479)
# How it slipped past: a filter that isn't valid was only ever shown to the preview, of a Source that
# has release files. No test saved one, typed one for a Source with no release yet, or built the
# catalog on one. The class: a value kept as it came (from a dialog, from a file) that every reload
# and every start then reads. These take each way a filter is kept, then a start on what was kept,
# and a start on one that is in the database all the same.
BAD = "("
SAID = "the download filter isn't valid RE2 syntax (missing ): ()"
GOOD = r"x86_64\.AppImage$"


def this_platform():
    from appkata_core.platform import OS, arch
    return f"{OS}-{arch()}"


def kept(be, url=URL):
    row = be.db.one("SELECT settings FROM sources WHERE url=?", (url,))
    return json.loads(row["settings"]) if row else None


def next_start(be):
    """The apps of a second Backend on the same data, by address: what the next start lists."""
    from appkata.backend import Backend
    again = Backend(db_path=be.db.path, heal=False)
    again._timer.stop()
    apps = {a["url"]: a for a in again._apps}
    again.db.c.close()
    return apps


def file_chosen(apps, url=URL):
    return (apps[url]["asset"] or {}).get("name", "")


@pytest.mark.parametrize("added", [True, False], ids=["a-source", "before-it-is-added"])
def test_the_preview_says_a_filter_isnt_valid_when_there_is_no_release_file_to_try_it_on(be, added):
    """Save follows the preview's `bad` (the test above), and the preview of a Source with no release
    files answered before it looked at the filter: Save was on for any text."""
    if added:
        source(be)
    assert be.previewAssetFilter(URL, BAD) == {"file": "", "note": "Not valid RE2 syntax: missing ): (", "bad": True}
    for typed in (GOOD, ""):
        assert be.previewAssetFilter(URL, typed) == {"file": "", "note": "No release files to try it on yet."}


@pytest.mark.parametrize("releases", [(), (release("1.0", APPIMAGE),)], ids=["no-release-files", "release-files"])
def test_source_settings_dont_save_a_filter_that_isnt_valid(be, monkeypatch, releases):
    source(be, *releases)
    asked = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: asked.append(url))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.setSourceSettings(URL, {"assetFilter": BAD, "prereleases": True})
    assert toasts == [("error", f"Not saved: {SAID}.")]
    assert kept(be) == {} and not audit.page(be.db, kind="source")          # none of what Save sent is kept
    assert not wait(lambda: asked, 0.2)
    be.reload()
    assert file_chosen(next_start(be)) == (APPIMAGE if releases else "")
    be.setSourceSettings(URL, {"assetFilter": GOOD, "prereleases": True})    # and a valid one is saved as before
    assert kept(be) == {"prereleases": True, "asset_filters": {this_platform(): GOOD}} and len(toasts) == 1
    assert wait(lambda: asked == [URL])


@pytest.mark.parametrize("releases", [(), (release("1.0", APPIMAGE),)], ids=["no-release-files", "release-files"])
def test_add_source_adds_no_source_with_a_filter_that_isnt_valid(be, installs, monkeypatch, releases):
    synced(be.db, *releases)                # what a Trust's list, or the dialog's preview, has of it before it is a Source
    asked = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: asked.append(url))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.addSourceWith(URL, True, {"assetFilter": BAD})
    assert toasts == [("error", f"Not added: {SAID}.")]
    assert kept(be) is None and not audit.page(be.db, kind="source")
    assert not wait(lambda: asked or installs, 0.2)
    assert URL not in next_start(be)
    be.addSourceWith(URL, False, {"assetFilter": GOOD})                      # and with a valid one it is added as before
    assert kept(be) == {"asset_filters": {this_platform(): GOOD}} and len(toasts) == 1
    assert wait(lambda: asked == [URL])


def test_an_import_adds_a_source_without_its_filter_that_isnt_valid_and_says_so(be, monkeypatch, tmp_path, caplog):
    """The whole way of a file from someone else: Import…, the sync that finds the Source's release
    files, the reload after it, and the next start."""
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None: synced(db, release("1.0", APPIMAGE)))
    theirs = tmp_path / "theirs.json"
    theirs.write_text(json.dumps({"format": "appkata-export", "version": 1, "sources": [
        {"url": URL, "settings": {"prereleases": True, "asset_filters": {this_platform(): BAD}}}]}), encoding="utf-8")
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.importFrom(str(theirs))
    assert wait(lambda: toasts and (be._app(URL) or {}).get("version") == "1.0"), "the import, or the reload after it, never ended"
    assert toasts == [("error", "Imported 1 sources and 0 trusts; 1 problems (see the app log)")]
    assert f"import: {URL}: the download filter ({this_platform()}) “(” isn't valid RE2 syntax (missing ): (); it's left out" in caplog.messages
    assert kept(be) == {"prereleases": True}
    assert file_chosen({a["url"]: a for a in be._apps}) == APPIMAGE and file_chosen(next_start(be)) == APPIMAGE


# A filter has a length (R2.6.4; PR #781's review, B2-2). tests/test_core.py has how it slipped
# past and the bound itself; this takes each road of the application to it: the dialog's preview,
# Save, Add source, Import… on its thread, and a start on a database that has such a filter all
# the same. A filter of 128 KiB took RE2 6.5 s and 1.4 GB to call too large, with every other
# thread waiting.
def test_a_filter_too_long_is_refused_by_every_road_and_ends_no_thread(be, monkeypatch, tmp_path, caplog):
    import re2
    given, real = [], re2.compile
    typed, why = r"\PL" * 43690, "must be 256 characters or less"
    monkeypatch.setattr(re2, "compile", lambda pattern, options=None: (given.append(pattern), real(pattern, options))[1])
    said = f"the download filter isn't valid RE2 syntax ({why})"
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None: synced(db, release("1.0", APPIMAGE)))
    asked = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: asked.append(url))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    started = time.monotonic()
    assert be.previewAssetFilter(URL, typed) == {"file": "", "note": f"Not valid RE2 syntax: {why}", "bad": True}
    be.addSourceWith(URL, False, {"assetFilter": typed})
    assert toasts == [("error", f"Not added: {said}.")] and kept(be) is None
    theirs = tmp_path / "theirs.json"
    theirs.write_text(json.dumps({"format": "appkata-export", "version": 1, "sources": [
        {"url": URL, "settings": {"prereleases": True, "asset_filters": {this_platform(): typed}}}]}), encoding="utf-8")
    be.importFrom(str(theirs))
    assert wait(lambda: len(toasts) == 2 and (be._app(URL) or {}).get("version") == "1.0"), "the import, or the sync and the reload after it, never ended"
    assert toasts[1] == ("error", "Imported 1 sources and 0 trusts; 1 problems (see the app log)")
    assert [m for m in caplog.messages if m.startswith("import: ")] == [
        f"import: {URL}: the download filter ({this_platform()}) “{typed[:80]}…” isn't valid RE2 syntax ({why}); it's left out"]
    assert kept(be) == {"prereleases": True} and file_chosen({a["url"]: a for a in be._apps}) == APPIMAGE
    be.setSourceSettings(URL, {"assetFilter": typed})
    assert toasts[2:] == [("error", f"Not saved: {said}.")] and kept(be) == {"prereleases": True}
    # and in the database all the same: its one app has no file, at this start and the next, and nothing stops
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"asset_filters": {this_platform(): typed}}), URL))
    be.reload()
    assert file_chosen({a["url"]: a for a in be._apps}) == "" and file_chosen(next_start(be)) == ""
    assert not asked and given == []
    assert time.monotonic() - started < 3           # 0.2 s, measured, the import's thread and two starts in it


# A filter RE2 has no memory to read (R2.6.4; PR #781's review, B2-2 and B3-4): a `MemoryError`
# ended the import's thread, with no toast and no sync after it, and RE2 ends the program after
# some 30 readings that failed, so it is given such a filter once, by all the roads together,
# until AppKata is started again. That answer was then said and acted on as "not valid RE2 syntax"
# (PR #815's review, P2-3; tests/test_core.py has how it slipped past): no word of the restart;
# the dialog, which opens on the Source's own filter, wouldn't save any other setting of the
# Source; and an import left the filter out for good. Each road here: a new filter isn't kept, and
# is told why; one that is given to keep is kept; the Source's own doesn't stand in Save's way.
def test_a_filter_re2_has_no_memory_to_read_is_said_as_that_by_every_road_and_none_loses_it(be, monkeypatch, tmp_path, caplog):
    import functools
    import uuid
    import re2
    from appkata_core import assets
    # texts no other filter of this process has: what is kept of them is this test's own
    typed, other = (rf"(no-memory-{uuid.uuid4().hex[:12]}-)?x86_64\.AppImage$" for _ in range(2))
    why, tried, real = assets.NO_MEMORY, [], re2.compile
    assert "memory" in why and "restart AppKata to have it read" in why and "AppKata" not in why.replace("restart AppKata", "") and "syntax" not in why
    not_read = {"file": "", "note": f"Not read: {why}"}

    def no_memory(pattern, options=None):
        tried.append(pattern)
        raise MemoryError()
    monkeypatch.setattr(re2, "compile", no_memory)
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None: synced(db, release("1.0", APPIMAGE)))
    asked = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: asked.append(url))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    # a new filter, typed into the dialog or given with Add source: not kept, and told as the memory and the restart
    assert be.previewAssetFilter(URL, typed) == {**not_read, "bad": True}
    be.addSourceWith(URL, False, {"assetFilter": typed})
    assert toasts == [("error", f"Not added: the download filter wasn't read ({why}).")] and kept(be) is None
    # an import keeps it as written with the Source's other settings, and says so
    theirs = tmp_path / "theirs.json"
    theirs.write_text(json.dumps({"format": "appkata-export", "version": 1, "sources": [
        {"url": URL, "settings": {"prereleases": True, "asset_filters": {this_platform(): typed}}}]}), encoding="utf-8")
    be.importFrom(str(theirs))
    assert wait(lambda: len(toasts) == 2 and (be._app(URL) or {}).get("version") == "1.0"), "the import, or the sync and the reload after it, never ended"
    assert toasts[1] == ("error", "Imported 1 sources and 0 trusts; 1 problems (see the app log)")
    assert [m for m in caplog.messages if m.startswith("import: ")] == [
        f"import: {URL}: the download filter ({this_platform()}) “{typed}” wasn't read ({why}); it's kept as written"]
    assert kept(be) == {"prereleases": True, "asset_filters": {this_platform(): typed}}
    # until AppKata is started again it chooses no file, at this start and the next, and nothing stops
    assert file_chosen({a["url"]: a for a in be._apps}) == "" and file_chosen(next_start(be)) == ""
    # Source settings opens on that filter: Save is on, and saves the other settings beside it
    assert be.sourceSettings(URL)["assetFilter"] == typed and be.previewAssetFilter(URL, typed) == {**not_read, "bad": False}
    be.setSourceSettings(URL, {"forge": "", "trackOnly": True, "prereleases": None, "assetFilter": typed})
    assert wait(lambda: asked == [URL]), "Save didn't check the project again"
    assert toasts[2:] == [] and kept(be) == {"track_only": True, "asset_filters": {this_platform(): typed}}
    # another filter that wasn't read doesn't take its place
    assert be.previewAssetFilter(URL, other) == {**not_read, "bad": True}
    be.setSourceSettings(URL, {"trackOnly": False, "assetFilter": other})
    assert toasts[2:] == [("error", f"Not saved: the download filter wasn't read ({why}).")]
    assert kept(be) == {"track_only": True, "asset_filters": {this_platform(): typed}} and asked == [URL]
    assert tried == [typed, other]                      # one try each, for every road and the starts
    # with memory again nothing changes while AppKata runs, and RE2 is not given either again
    monkeypatch.setattr(re2, "compile", real)
    be.reload()
    assert file_chosen({a["url"]: a for a in be._apps}) == "" and file_chosen(next_start(be)) == ""
    assert be.previewAssetFilter(URL, typed) == {**not_read, "bad": False} and tried == [typed, other]
    # AppKata started again has kept nothing: the filter that was never lost is read, and chooses its file
    monkeypatch.setattr(assets, "_asked", assets._Asked())
    monkeypatch.setattr(assets, "_compiled", functools.lru_cache(maxsize=assets.FILTERS_KEPT)(assets._compiled.__wrapped__))
    be.reload()
    assert file_chosen({a["url"]: a for a in be._apps}) == APPIMAGE and file_chosen(next_start(be)) == APPIMAGE
    assert be.previewAssetFilter(URL, typed) == {"file": APPIMAGE, "note": "", "kind": "appimage"}


@pytest.mark.parametrize("stored", [BAD, r"(\w+)-\1\.AppImage$", 5], ids=["unclosed", "back-reference", "a-number"])
def test_a_filter_in_the_database_that_isnt_valid_leaves_its_one_app_with_no_file_and_stops_nothing(be, monkeypatch, stored):
    """However it got there (the database edited by hand, a way to keep one that has no check yet):
    the catalog is built, at the start too, the other apps have their files, and Source settings
    open on it and save a valid one over it."""
    other, its_file = "https://github.com/example/other", "other-2.0-x86_64.AppImage"
    source(be, release("1.0", APPIMAGE))
    be.db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (other, "{}", now()))
    be.db.x("INSERT OR REPLACE INTO apps(url, name, releases) VALUES(?,?,?)", (other, "Other", json.dumps([release("2.0", its_file)])))
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"asset_filters": {this_platform(): stored}}), URL))
    be.reload()
    for apps in ({a["url"]: a for a in be._apps}, next_start(be)):
        assert (file_chosen(apps), file_chosen(apps, other)) == ("", its_file)
    assert be.sourceSettings(URL)["assetFilter"] == stored
    asked = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url: asked.append(url))
    be.setSourceSettings(URL, {"assetFilter": GOOD})
    assert file_chosen({a["url"]: a for a in be._apps}) == APPIMAGE and wait(lambda: asked == [URL])


# ---------------------------------------------------------------- the install plan and the download filter (R4.2, R4.9; CR1 #788)
# How it slipped past: no test of a plan set a download filter. The plan asked for a release's files
# with no filter, where the catalog and the install apply the Source's: the three read a release
# each in its own way. tests/test_core.py holds the plan's files and the install's file to one
# list; these take a filter through the three as the application does.
TARBALL = "demo-1.0-linux-x86_64.tar.gz"


def filtered(be, pattern):
    """The Demo Source with this download filter of the user's own, as Source settings keep one."""
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"asset_filters": {this_platform(): pattern}} if pattern else {}), URL))
    be.reload()


@pytest.fixture
def taken(monkeypatch):
    """The file each install is handed, (its name, its kind), by an install that stops there."""
    from appkata_core import install
    got = []

    def stop(db, app, asset, kind, *a, **k):
        got.append((asset.name, kind))
        raise install.InstallError("stopped by the test")
    monkeypatch.setattr(install, "install", stop)
    return got


linux_files = pytest.mark.skipif(os.name == "nt", reason="the release's files are Linux's")


@linux_files
def test_the_install_plan_shows_what_the_download_filter_leaves_and_the_install_takes_that_file(be, taken):
    source(be, release("1.0", APPIMAGE, TARBALL))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    plan = be._plan(URL, "1.0")                 # with no filter: a card for each kind, the AppImage first
    assert [c["name"] for c in plan["candidates"]] == [APPIMAGE, TARBALL] and plan["chosen"] == 0 and not plan["ask"]
    filtered(be, r"\.tar\.gz$")
    assert file_chosen({a["url"]: a for a in be._apps}) == TARBALL              # the catalog's file
    for plan in (be._plan(URL, "1.0"), be.planFor(URL)):                        # the dialog's, at Install and at Install options…
        assert [c["name"] for c in plan["candidates"]] == [TARBALL] and [c["name"] for c in plan["cards"]] == [TARBALL]
        assert plan["chosen"] == 0 and not plan["ask"] and not plan.get("error")
    be.install(URL)
    assert wait(lambda: taken and toasts and not be.busy), "the install never got to its file"
    assert taken == [(TARBALL, "tarball")] and toasts == [("error", "Demo: stopped by the test")]      # the install's


@linux_files
def test_a_download_filter_that_matches_nothing_gives_the_plan_no_file_as_it_gives_the_catalog_and_the_install(be, taken):
    source(be, release("1.0", APPIMAGE, TARBALL))
    filtered(be, "nomatch")
    assert file_chosen({a["url"]: a for a in be._apps}) == ""
    plan = be._plan(URL, "1.0")
    assert plan["candidates"] == [] and plan["cards"] == [] and "no download for" in plan["error"]
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.install(URL)
    assert wait(lambda: toasts and not be.busy)
    assert toasts == [("error", "Demo: no download for this computer in 1.0")] and taken == []
    filtered(be, "")                            # and with the filter gone the plan has its files again
    assert [c["name"] for c in be._plan(URL, "1.0")["candidates"]] == [APPIMAGE, TARBALL]


# ---------------------------------------------------------------- the picked card's own file (R4.9.2, R4.9.3; CR1 #792)
# How it slipped past: every test of an install's choice had one card of each kind, and the dialog
# sent the picked card's kind. On Windows a release's portable .exe and its installer .exe are two
# cards of one kind, the portable one first: the installer's card downloaded the portable file, and
# the install ran it as the installer the card said. tests/test_core.py holds every card of every
# plan to its own file; these take each card of the finding's release through the application: the
# dialog's answer, the install, the catalog, the dialog opened again, and the update after it.
TWO_EXES = ("tool-1.0-portable.exe", "tool-1.0-setup.exe", "tool-1.0-x64.msi")


@pytest.fixture
def windows(monkeypatch):
    """This computer as a Windows one, for what picks a release's file: the catalog, the plan and
    the install. A file's first bytes, which say what an .exe is (R4.2.1), come from its name."""
    import appkata_core.platform as platform
    from appkata_core import catalog, install
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(platform, "arch", lambda: "x86_64")
    build = catalog.build
    monkeypatch.setattr(catalog, "build", lambda db, **k: build(db, "windows", "x86_64", **k))
    monkeypatch.setattr(install, "head_bytes", lambda url: b"MZ Inno Setup" if "setup" in url else b"MZ")


@pytest.fixture
def handed(monkeypatch):
    """What each install is handed, (the file's name, its kind, what an .exe is), by an install
    that places nothing: it stops there, or with `handed.ends = True` ends as one that went well,
    whose record is `handed.rec`."""
    from appkata_core import install

    class Handed(list):
        ends, rec = False, {}
    got = Handed()

    def stop(db, app, asset, kind, *a, **k):
        got.append((asset.name, kind, app.get("exeKind", "")))
        if not got.ends:
            raise install.InstallError("stopped by the test")
        return dict(got.rec)
    monkeypatch.setattr(install, "install", stop)
    return got


# #1107's review, P4-28. How it slipped past: the merge of #1096 and #1107 first left the manifest out of the one
# reader both the plan and the install go through (catalog.source_at), and the test that found it is the plan's;
# the backend tests with a manifest's pattern either install nothing or hand the install its card's file. The class
# is one choice made by two callers, tested through one of them: here the install makes the choice itself.
@linux_files
def test_an_install_that_is_handed_no_file_takes_the_one_the_manifests_pattern_names_as_its_plan_showed(be, handed):
    """A first install whose plan asks nothing hands the install no file, so the install chooses by its own
    reading of the Source, the Trusts and the project's manifest (R4.2). With the manifest left out there it
    downloaded `demo-1.0-x86_64.tar.gz` under a plan whose one card was the manifest's `…-universal.tar.gz`, and
    every test passed. The file handed to the install is the plan's card's, for a first install and for an
    update whose release names its files otherwise."""
    source(be, release("1.0", "demo-1.0-x86_64.tar.gz", "demo-1.0-universal.tar.gz"))
    be.db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (URL, json.dumps({"assets": {"linux": "universal"}})))
    be.reload()
    plan = be._plan(URL, "1.0")
    assert [c["name"] for c in plan["candidates"]] == ["demo-1.0-universal.tar.gz"] and plan["ask"] is False, plan["candidates"]
    assert be._app(URL)["asset"]["name"] == "demo-1.0-universal.tar.gz"
    be.install(URL)                                 # no dialog: the install is handed the plan's card, which names no `file`
    assert wait(lambda: handed and not be.busy, 60), handed
    assert [h[0] for h in handed] == ["demo-1.0-universal.tar.gz"]
    del handed[:]
    be._install(URL, "")                            # ...and with no card at all, as an update with no saved answer has it
    assert wait(lambda: handed and not be.busy, 60), handed
    assert [h[0] for h in handed] == ["demo-1.0-universal.tar.gz"]
    # an update: 2.0 names its files otherwise, and the pattern still chooses
    del handed[:]
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "2026-01-01T00:00:00Z", "demo-1.0-universal.tar.gz", "tarball", "{}", now()))
    synced(be.db, release("2.0", "demo-2.0-amd64.tar.gz", "demo_2.0_universal.tar.gz"), release("1.0", "demo-1.0-x86_64.tar.gz", "demo-1.0-universal.tar.gz"))
    be.reload()
    assert be._app(URL)["updateTo"] == "2.0"
    be.install(URL)
    assert wait(lambda: handed and not be.busy, 60), handed
    assert [h[0] for h in handed] == ["demo_2.0_universal.tar.gz"]


def answer(card, exe_as=""):
    """What the install dialog sends for the card of a release's file (InstallDialog.qml's Install), key for key:
    `exe_as` is the answer to "portable or installer?", which it asks of an `.exe` card AppKata couldn't classify.
    tests/test_dialog_contract.py holds the dialog to the same keys
    (test_the_install_dialog_says_which_exe_it_asked_about_and_that_answer_is_kept). It sent the card's own
    category, "unknown" for such a card, which the dialog never sends, so these tests kept an answer the
    application didn't (pass 2 of #1096's review, P2-1)."""
    asked = card["kind"] == "exe" and card["category"] == "unknown"
    portable = card["category"] == "portable" or (asked and exe_as == "portable")
    return {"kind": card["kind"], "label": card["label"], "file": card["name"],
            "category": "portable" if portable else "peruser" if card["category"] == "peruser" else "system",
            "exeKind": (exe_as if asked else card["exeKind"]) if card["kind"] == "exe" else "",
            "asked": asked or (card["kind"] == "exe" and bool(card.get("answered"))),       # (a card that shows the answer kept: P3-19)
            "appMenu": True, "commandLink": True, "stableName": True,
            "autoUpdate": False, "scope": "me", "motw": False, "install": True}


def cards_of(plan):
    return [(c["name"], c["kind"], c["exeKind"]) for c in plan["cards"]]


@linux_files
@pytest.mark.parametrize("picked", [0, 1, 2], ids=["the-portable-exe", "the-msi", "the-installer-exe"])
def test_installing_a_card_of_the_plan_downloads_that_cards_file_and_the_update_after_it_too(be, windows, handed, picked):
    source(be, release("1.0", *TWO_EXES))
    plan = be._plan(URL, "1.0")
    assert cards_of(plan) == [("tool-1.0-portable.exe", "exe", "portable"), ("tool-1.0-x64.msi", "msi", ""),
                              ("tool-1.0-setup.exe", "exe", "inno")]
    assert plan["chosen"] == 0 and plan["ask"]
    card = cards_of(plan)[picked]
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append(text))
    handed.ends = True
    be.installWith(URL, answer(plan["cards"][picked]))
    assert wait(lambda: handed and toasts and not be.busy), "the install never got to its file"
    assert handed == [card] and toasts == ["Demo 1.0 installed."]                  # the finding: the portable file, as an installer
    saved = be._install_settings(URL)
    # R4.9.3: saved with the app, but for what AppKata found an .exe to be, which each install finds again
    assert (saved["file"], saved["kind"]) == card[:2] and "exeKind" not in saved
    for apps in ({a["url"]: a for a in be._apps}, next_start_on_windows(be)):       # the catalog's file, at the next start too
        assert (apps[URL]["asset"]["name"], apps[URL]["asset"]["kind"]) == card[:2]
        assert apps[URL]["asset"]["category"] == ("portable" if card[2] == "portable" else "system")
    for again in (be._plan(URL, "1.0"), be.planFor(URL)):                           # Install options… opens on that card
        assert cards_of(again)[again["chosen"]] == card
    # the next release: the same card's file there, taken with no dialog and as what the answer said it is
    synced(be.db, release("1.1", *(n.replace("1.0", "1.1") for n in reversed(TWO_EXES))), release("1.0", *TWO_EXES))
    be.reload()
    later = (card[0].replace("1.0", "1.1"), card[1], card[2])
    assert file_chosen({a["url"]: a for a in be._apps}) == later[0]
    del handed[:]
    be.install(URL)
    assert wait(lambda: handed and len(toasts) == 2 and not be.busy)
    assert handed == [later] and be._install_settings(URL)["file"] == later[0]
    assert cards_of(be.planFor(URL))[be.planFor(URL)["chosen"]] == later


@linux_files
@pytest.mark.parametrize("declared, files, read, cards", [
    # no manifest: every .exe is looked at
    ({}, TWO_EXES, ["tool-1.0-portable.exe", "tool-1.0-setup.exe"], None),
    # "portable", of the file its pattern picks: nothing of it is read
    ({"assets": {"windows": r"-portable\.exe$"}, "install": {"type": "portable"}}, TWO_EXES, [], [("tool-1.0-portable.exe", "exe", "portable")]),
    # ...and of a release's only .exe, though its name says installer
    ({"install": {"type": "portable"}}, ("tool-1.0-setup.exe", "tool-1.0-x64.msi"), [], [("tool-1.0-x64.msi", "msi", ""), ("tool-1.0-setup.exe", "exe", "portable")]),
    # "installer" doesn't say which one: the file is read for it
    ({"install": {"type": "installer"}}, ("tool-1.0-setup.exe", "tool-1.0-x64.msi"), ["tool-1.0-setup.exe"],
     [("tool-1.0-x64.msi", "msi", ""), ("tool-1.0-setup.exe", "exe", "inno")]),
    # "portable" said of another file than these: each is read
    ({"install": {"type": "portable"}}, TWO_EXES, ["tool-1.0-portable.exe", "tool-1.0-setup.exe"], None),
], ids=["no-manifest", "portable-by-its-pattern", "portable-the-only-exe", "installer", "portable-of-neither"])
def test_an_exe_the_manifest_says_is_portable_is_not_downloaded_to_see_what_it_is(be, windows, handed, monkeypatch, declared, files, read, cards):
    """R4.2.1 (PR #1096's review, P1-10): "What the project's manifest says it is. With none, probed." The megabyte was
    asked for before the manifest was looked at, in the dialog's plan and in the install."""
    from appkata_core import install
    asked = []
    monkeypatch.setattr(install, "head_bytes", lambda url: asked.append(url.rsplit("/", 1)[-1]) or (b"MZ Inno Setup" if "setup" in url else b"MZ"))
    source(be, release("1.0", *files))
    if declared:
        be.db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (URL, json.dumps(declared)))
        be.reload()
    plan = be._plan(URL, "1.0")
    assert sorted(asked) == read
    if cards:
        assert cards_of(plan) == cards
    del asked[:]
    exe = next(c for c in plan["cards"] if c["kind"] == "exe")
    be.installWith(URL, {**answer(exe), "exeKind": ""})            # an answer that doesn't say what the file is: the install finds out
    assert wait(lambda: handed and not be.busy)
    assert handed == [(exe["name"], "exe", exe["exeKind"])] and asked == [n for n in read if n == exe["name"]]


def next_start_on_windows(be):
    """next_start(), which the `windows` fixture's catalog builds as it builds this Backend's."""
    return next_start(be)


@linux_files
def test_an_update_whose_release_lacks_the_installed_cards_file_takes_the_preferred_one_as_what_it_is(be, windows, handed):
    """R4.9.3: "if a later release lacks that kind of file, the preferred one is used". The other
    .exe was taken for being an .exe, and run as what the saved answer said the first one was: an
    installer run as a portable program, or a portable program run with an installer's arguments."""
    source(be, release("1.0", *TWO_EXES))
    plan = be._plan(URL, "1.0")
    be.installWith(URL, {**answer(plan["cards"][2]), "install": False})             # the installer's card, saved for the next install
    assert be._install_settings(URL)["file"] == "tool-1.0-setup.exe" and handed == []
    synced(be.db, release("1.1", "tool-1.1-portable.exe", "tool-1.1-x64.msi"), release("1.0", *TWO_EXES))
    be.reload()
    asset = be._app(URL)["asset"]
    assert (asset["name"], asset["kind"], asset["exeKind"], asset["category"]) == ("tool-1.1-portable.exe", "exe", "portable", "portable")
    assert cards_of(be.planFor(URL))[be.planFor(URL)["chosen"]] == ("tool-1.1-portable.exe", "exe", "portable")
    be.install(URL)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.1-portable.exe", "exe", "portable")]                 # it was handed over as "inno"


@linux_files
def test_what_appkata_found_an_exe_to_be_is_not_kept_and_the_manifest_counts_at_the_next_update(be, windows, handed):
    """R4.9.3 (PR #1096's review, question 1; the walk thru of Dec 31, item 57): what an install worked out was
    saved as if the user had answered it, and then came before the manifest at every update. How it slipped past:
    the tests of the saved answer (the one above this section's) held that every card's kind comes back at the
    update, whoever said it, and none changed what the project says between an install and its update."""
    source(be, release("1.0", "tool-1.0-setup.exe"))
    plan = be._plan(URL, "1.0")
    assert cards_of(plan) == [("tool-1.0-setup.exe", "exe", "inno")]
    handed.ends = True
    be.installWith(URL, answer(plan["cards"][0]))
    assert wait(lambda: handed and not be.busy)
    saved = be._install_settings(URL)
    assert handed == [("tool-1.0-setup.exe", "exe", "inno")] and "exeKind" not in saved and saved["file"] == "tool-1.0-setup.exe"
    # Install options… saved with nothing changed keeps none either
    be.installWith(URL, {**answer(plan["cards"][0]), "install": False})
    assert "exeKind" not in be._install_settings(URL)
    # the project says since that its .exe is a portable program: the update takes it as one
    be.db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (URL, json.dumps({"install": {"type": "portable"}})))
    synced(be.db, release("1.1", "tool-1.1-setup.exe"), release("1.0", "tool-1.0-setup.exe"))
    be.reload()
    del handed[:]
    be.install(URL)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.1-setup.exe", "exe", "portable")] and "exeKind" not in be._install_settings(URL)


@linux_files
def test_what_the_user_said_an_exe_is_is_kept_and_comes_before_the_manifest(be, windows, handed):
    """R4.9.3, R2.7: the one answer about an .exe that is kept is the user's, to the dialog's question about a
    file AppKata couldn't classify."""
    source(be, release("1.0", "tool-1.0.exe"))
    plan = be._plan(URL, "1.0")
    (card,) = plan["cards"]
    assert (card["exeKind"], card["category"]) == ("unknown", "unknown") and "exe" in plan["reasons"]
    handed.ends = True
    sent = answer(card, "portable")                 # "portable or installer?": portable
    assert (sent["category"], sent["exeKind"], sent["asked"]) == ("portable", "portable", True)
    be.installWith(URL, sent)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.0.exe", "exe", "portable")] and be._install_settings(URL)["exeKind"] == "portable"
    be.db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (URL, json.dumps({"install": {"type": "installer"}})))
    synced(be.db, release("1.1", "tool-1.1.exe"), release("1.0", "tool-1.0.exe"))
    be.reload()
    del handed[:]
    be.install(URL)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.1.exe", "exe", "portable")] and be._install_settings(URL)["exeKind"] == "portable"
    # (pass 3's question 2, A: the catalog's card judges an .exe by its name and the record, and R4.9.3 says so)
    import reqdocs
    assert ("The Catalog's card works an `.exe` out from its name, the manifest and the installed record alone, while the install dialog and "
            "the install also read the downloaded file's first megabyte (R4.2.1), so the card may say otherwise than the download then shows"
            ) in " ".join(reqdocs.item("R4.9.3").split())
    # Pass 3 of #1096's review, P3-19: Install options opens on the answer that is kept, not on what the manifest
    # says since, and a Save with nothing changed keeps it: it was dropped, and the next update moved the app
    (card,) = be._plan(URL, "1.1")["cards"]
    assert (card["exeKind"], card["category"], card.get("answered")) == ("portable", "portable", True)
    # ...and is one the dialog asks about again, with what each answer can be installed for (P4-2)
    assert set(card["scopesAs"]) == {"portable", "installer"}
    sent = answer(card)
    assert (sent["exeKind"], sent["asked"]) == ("portable", True)
    be.installWith(URL, {**sent, "install": False})
    assert be._install_settings(URL)["exeKind"] == "portable"
    synced(be.db, release("1.2", "tool-1.2.exe"), release("1.1", "tool-1.1.exe"))
    be.reload()
    del handed[:]
    be.install(URL)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.2.exe", "exe", "portable")] and be._install_settings(URL)["exeKind"] == "portable"


@linux_files
@pytest.mark.parametrize("kind, file, record, taken_as", [
    ("exe", "tool-1.0-portable.exe", {"current": {"path": "1.0", "version": "1.0"}, "target": "demo", "kept": []}, "portable"),
    ("zip", "tool-1.0-win-x64.zip", {"current": {"path": "1.0", "version": "1.0"}, "target": "demo", "kept": []}, "portable"),
    ("exe", "tool-1.0-setup.exe", {"installer": "inno", "entry": None}, "unknown"),
    ("msix", "tool-1.0.msix", {"msix": "Demo.Tool", "scope": "me"}, "unknown")],
    ids=["installed-from-a-portable-exe", "installed-from-a-zip", "installed-by-its-installer", "installed-as-a-package"])
def test_an_update_whose_exe_nothing_classifies_stays_portable_for_an_app_installed_as_a_portable_program(be, windows, handed, kind, file,
                                                                                                         record, taken_as):
    """R4.9.3: an app installed from `tool-1.0-portable.exe`, whose name said what it is, or from a `.zip`, and a
    next release whose `tool-1.1.exe` says nothing: with the kind no longer kept, it would be run as an
    installer (and, for the `.zip`'s app, the move then removed its folder: pass 2 of #1096's review, P2-2).
    The catalog's card and the dialog's say what the install takes it for."""
    source(be, release("1.0", file))
    installed_from(be, kind, file, record)
    synced(be.db, release("1.1", "tool-1.1.exe"), release("1.0", file))
    be.reload()
    asset = be._app(URL)["asset"]
    assert (asset["name"], asset["exeKind"]) == ("tool-1.1.exe", taken_as)
    assert asset["category"] == ("portable" if taken_as == "portable" else "unknown")
    assert cards_of(be._plan(URL, "1.1")) == [("tool-1.1.exe", "exe", taken_as)]
    handed.ends = True
    be.install(URL)
    assert wait(lambda: handed and not be.busy)
    assert handed == [("tool-1.1.exe", "exe", taken_as)] and "exeKind" not in be._install_settings(URL)


@linux_files
def test_an_install_options_move_says_installed_and_not_pinned_and_an_older_versions_install_says_both(be, windows, handed):
    """R15.4.1: "<App> <version> installed.", with what the move has to say after it. The move passes the installed
    version and pins nothing, and the toast said "installed and pinned." for any install that named a version
    (pass 2 of #1096's review, P2-19). How it slipped past: no test read the toast of an Install options move."""
    source(be, release("1.1", "tool-1.1-setup.exe"), release("1.0", "tool-1.0-setup.exe"))
    installed_from(be, "exe", "tool-1.1-setup.exe", {"installer": "inno", "entry": None, "scope": "me"}, version="1.1")
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    handed.ends, handed.rec = True, {"note": "Earlier copy not removed: cancelled (uninstall it from Windows Settings → Apps)"}
    (card,) = be._plan(URL, "1.1")["cards"]
    be.installWith(URL, {**answer(card), "install": False, "scope": "everyone"})           # Install options, Save: for everyone now
    assert wait(lambda: handed and toasts and not be.busy)
    assert toasts == [("info", "Demo 1.1 installed. Earlier copy not removed: cancelled (uninstall it from Windows Settings → Apps).")]
    assert be.db.one("SELECT pinned FROM app_settings WHERE url=?", (URL,))["pinned"] in (None, "")
    # ...and an older version the user asks for is pinned, and said to be
    del toasts[:]
    handed.rec = {}
    be.installVersion(URL, "1.0")
    assert wait(lambda: toasts and not be.busy)
    assert toasts == [("info", "Demo 1.0 installed and pinned.")] and be.db.one("SELECT pinned FROM app_settings WHERE url=?", (URL,))["pinned"] == "1.0"


def test_a_move_that_left_the_app_uninstalled_is_in_the_audit_as_an_uninstall(be, monkeypatch):
    """R13.3, R15.4.1 (pass 2 of #1096's review, P2-7): the old copy was uninstalled and the record deleted, and
    the toast said so, but the Audit's last word on the app was its install. The install that failed is no entry;
    the uninstall didn't fail."""
    from appkata_core import install, wording
    source(be, release("1.0", "tool-1.0.AppImage"))
    words = wording.say(install.MOVED_OUT, name="Demo", scope="everyone")

    def moved_out(db, app, asset, kind, *a, **k):
        raise install.MovedOut(words, "1.0", "tool-1.0-setup.exe")
    monkeypatch.setattr(install, "install", moved_out)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    before = be.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM audit")["n"]
    be.install(URL)
    assert wait(lambda: toasts and not be.busy)
    assert toasts == [("error", "Demo uninstalled: its install for everyone didn't run (install it again)")]
    entries = be.db.all("SELECT actor, kind, action, subject, url, detail FROM audit WHERE id > ?", (before,))
    assert [(x["actor"], x["kind"], x["action"], x["subject"], x["url"]) for x in entries] == [("you", "app", "uninstalled", "Demo", URL)]
    assert json.loads(entries[0]["detail"]) == {"version": "1.0", "file": "tool-1.0-setup.exe", "why": "its move's new install didn't run"}
    # ...and one whose new installer was still open after an hour is the uninstall alone, with that for its why: nothing
    # knows whether the installer installs (pass 5 of #1096's review, question 3: B)
    words = wording.say(install.MOVED_OUT_STILL_OPEN, name="Demo")
    monkeypatch.setattr(install, "install", lambda *a, **k: (_ for _ in ()).throw(
        install.MovedOut(words, "1.0", "tool-1.0-setup.exe", "its move's new installer was still open after an hour")))
    del toasts[:]
    before = be.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM audit")["n"]
    be.install(URL)
    assert wait(lambda: toasts and not be.busy)
    assert toasts == [("error", "Demo uninstalled: its new installer was still open after an hour (if it installs the app, uninstall that "
                                "copy from Windows Settings → Apps, then install it again)")]
    entries = be.db.all("SELECT action, detail FROM audit WHERE id > ?", (before,))
    assert [(x["action"], json.loads(x["detail"])) for x in entries] == [
        ("uninstalled", {"version": "1.0", "file": "tool-1.0-setup.exe", "why": "its move's new installer was still open after an hour"})]
    # ...and a move whose new copy is installed and couldn't be recorded is both, the uninstall and the install, each
    # saying so (pass 4 of #1096's review, P4-5: it was a plain error, and no entry)
    words = wording.say(install.NOT_RECORDED, cause="database is locked")
    monkeypatch.setattr(install, "install", lambda *a, **k: (_ for _ in ()).throw(
        install.NotRecorded(words, "1.0", "tool-1.0-setup.exe", "1.1", "tool-1.1.msi")))
    del toasts[:]
    before = be.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM audit")["n"]
    be.install(URL)
    assert wait(lambda: toasts and not be.busy)
    assert toasts == [("error", "Demo: installed, not recorded: database is locked (uninstall it from Windows Settings → Apps, then install it again)")]
    entries = be.db.all("SELECT actor, kind, action, subject, url, detail FROM audit WHERE id > ? ORDER BY id", (before,))
    assert [(x["actor"], x["kind"], x["action"], x["subject"], x["url"]) for x in entries] == [
        ("you", "app", "uninstalled", "Demo", URL), ("you", "app", "installed", "Demo", URL)]
    assert [json.loads(x["detail"]) for x in entries] == [
        {"version": "1.0", "file": "tool-1.0-setup.exe", "why": "its move's new install was not recorded"},
        {"version": "1.1", "from": "1.0", "file": "tool-1.1.msi", "why": "by a move, and not recorded"}]
    import reqdocs
    assert ("a move whose new copy is installed and couldn't be recorded is an uninstall and an install, each of which says so"
            ) in " ".join(reqdocs.item("R13.3").split())
    del toasts[:]
    before = be.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM audit")["n"]
    # ...and a failed install that uninstalled nothing is no entry
    monkeypatch.setattr(install, "install", lambda *a, **k: (_ for _ in ()).throw(install.InstallError("the installer exited with code 5")))
    be.install(URL)
    assert wait(lambda: len(toasts) == 1 and not be.busy)
    assert toasts == [("error", "Demo: the installer exited with code 5")]
    assert be.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM audit")["n"] == before


# Pass 5 of #1096's review, P5-2. How it slipped past: the test above raised each end with a database that works,
# and "installed, not recorded" is the end a database that doesn't work gives. The class: a handler of a failure
# that uses what failed before it says so. The harness: each end of a move that has Audit entries, with the
# Audit's write failing as the record's did, and what the user is told.
@pytest.mark.parametrize("ends", ["installed, not recorded", "uninstalled"])
def test_a_moves_end_is_said_though_the_audit_cant_be_written(be, monkeypatch, caplog, ends):
    import sqlite3
    from appkata_core import audit, install, wording
    source(be, release("1.0", "tool-1.0.AppImage"))
    end = (install.NotRecorded(wording.say(install.NOT_RECORDED, cause="database or disk is full"), "1.0", "tool-1.0-setup.exe", "1.1", "tool-1.1.msi")
           if ends == "installed, not recorded" else install.MovedOut(wording.say(install.MOVED_OUT, name="Demo", scope="me"), "1.0", "tool-1.0-setup.exe"))
    monkeypatch.setattr(install, "install", lambda *a, **k: (_ for _ in ()).throw(end))
    tried = []

    def full(db, actor, kind, action, subject, url="", detail=None):
        tried.append(action)
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(audit, "record", full)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    with caplog.at_level("ERROR"):
        be.install(URL)
        assert wait(lambda: toasts and not be.busy)
    assert toasts == [("error", "Demo: installed, not recorded: database or disk is full (uninstall it from Windows Settings → Apps, then "
                                "install it again)" if ends == "installed, not recorded" else
                       "Demo uninstalled: its install for you alone didn't run (install it again)")]
    # each entry was tried, and each that couldn't be written is a line in the log
    assert tried == (["uninstalled", "installed"] if ends == "installed, not recorded" else ["uninstalled"])
    assert [r.getMessage().split(" couldn't")[0] for r in caplog.records if "Audit entry" in r.getMessage()] == [
        f'the Audit entry "{action} Demo"' for action in tried]


@linux_files
def test_every_card_of_a_linux_plan_installs_its_own_file(be, handed):
    """The class on this computer's own files: for every card a plan shows, installing it downloads
    that card's file."""
    source(be, release("1.0", APPIMAGE, TARBALL))
    plan = be._plan(URL, "1.0")
    assert [c["name"] for c in plan["cards"]] == [APPIMAGE, TARBALL]
    for i, card in enumerate(plan["cards"]):
        del handed[:]
        be.installWith(URL, {"kind": card["kind"], "label": card["label"], "category": card["category"], "file": card["name"],
                             "exeKind": "", "appMenu": True, "commandLink": True, "stableName": True, "autoUpdate": False})
        assert wait(lambda: handed and not be.busy)
        assert handed == [(card["name"], card["kind"], "")]
        assert file_chosen({a["url"]: a for a in be._apps}) == card["name"] and be.planFor(URL)["chosen"] == i


@linux_files
def test_the_install_notice_says_what_an_install_that_went_through_has_to_say_besides(be, handed):
    """R4.3.2 (pr-review of #815, P1-3): an update through a Flatpak bundle that set up a remote is
    kept and recorded, and the record's note is what happened to the remote. It is an update like
    any other to the application: its notice, with the note after "installed", and its line in the
    audit log (R13), which an install that failed has none of."""
    note = ("This Flatpak bundle set up a remote of its own on this computer, flathub (https://elsewhere.example/repo/). "
            "The remote was taken out again. The update is kept: the app was installed before, and flatpak had updated it by then")
    source(be, release("1.0", APPIMAGE))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    handed.ends, handed.rec = True, {"note": note}
    be.installWith(URL, answer(be._plan(URL, "1.0")["cards"][0]))
    assert wait(lambda: handed and toasts and not be.busy), "the install never got to its file"
    assert toasts == [("info", f"Demo 1.0 installed. {note}.")]
    logged = audit.page(be.db, kind="app")[0]
    assert (logged["action"], logged["subject"], json.loads(logged["detail"])["version"]) == ("installed", "Demo", "1.0")
    handed.rec = {}
    be.installWith(URL, answer(be._plan(URL, "1.0")["cards"][0]))
    assert wait(lambda: len(toasts) == 2 and not be.busy) and toasts[1] == ("info", "Demo 1.0 installed.")      # and nothing where there is no note


# ---------------------------------------------------------------- "Add Flathub?" for a release's Flatpak bundle (R4.3.2, R16.3.4; B1-1's follow-on)
# The owner's decision of 2026-12-23: a bundle that brings the real Flathub, for a user who has none, is asked about and not
# refused. tests/test_install_review.py holds which bundle that is and what the install does; these take it through the
# application: the question (the dialog a Flatpak on Flathub has), each answer, and that it is asked once. How it slipped
# past: the question was the channel's alone, and no install of a release's file had it to ask.
BUNDLE = "demo-1.0-x86_64.flatpak"
BROUGHT_FLATHUB = ("This Flatpak bundle set up a remote of its own on this computer, flathub (https://dl.flathub.org/repo/). It was taken "
                   "out again, with what was installed from it, and the app wasn't installed")


@pytest.fixture
def a_bundle_of_flathubs(be, monkeypatch):
    """A release's Flatpak bundle that gets its runtime from Flathub, on the road of an install that places nothing: for a
    user without Flathub it ends in the question, and told the user's Yes it goes through (`still`: or asks all the same).
    Returns what each install was told."""
    from appkata_core import install

    class Told(list):
        still = False
    told = Told()

    def bundle(db, app, asset, kind, *a, **k):
        told.append((asset.name, kind, bool(app.get("addFlathub"))))
        if told.still or not app.get("addFlathub"):
            raise install.NeedsFlathub(BROUGHT_FLATHUB)
        return {"flatpak": "org.example.Demo"}
    monkeypatch.setattr(install, "install", bundle)
    source(be, release("1.0", BUNDLE))
    return told


@linux_files
@pytest.mark.parametrize("answered", ["Add Flathub", "closed", "Add Flathub, and the bundle sets a remote up all the same"])
def test_a_bundle_that_brings_flathub_asks_add_flathub_once_and_each_answer_ends_as_r4_3_2_says(be, a_bundle_of_flathubs, answered):
    told = a_bundle_of_flathubs
    asked, toasts = [], []
    be.flathubNeeded.connect(lambda info: asked.append(json.loads(json.dumps(dict(info)))))
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    settled = lambda: not be.busy and not be._install_lock.locked()           # noqa: E731
    card = next(c for c in be._plan(URL, "1.0")["cards"] if c["name"] == BUNDLE)
    choice = answer(card)
    be.installWith(URL, choice)
    assert wait(lambda: asked and settled()), (told, toasts)
    # the question, with what the dialog shows and hands back: the app, and for its answer the install as it was asked
    (info,) = asked
    assert (info["url"], info["name"], info["updates"]) == (URL, "Demo", "") and told == [(BUNDLE, "flatpak", False)]
    option = info["option"]
    assert (option["release"], option["version"], option["pin"], option["refusal"]) == (True, "", True, BROUGHT_FLATHUB)
    assert option["choice"]["file"] == BUNDLE and toasts == [] and not be._app(URL)["installed"]
    assert audit.page(be.db, kind="app") == [] or audit.page(be.db, kind="app")[0]["action"] != "installed"
    if answered == "closed":
        be.flathubDeclined(URL, option)                         # the dialog, closed any way but by Add Flathub
        assert toasts == [("error", f"Demo: {BROUGHT_FLATHUB}")] and told == [(BUNDLE, "flatpak", False)] and settled()
        be.flathubDeclined(URL, {"channel": "flatpak", "value": "org.example.Demo"})       # a Flatpak on Flathub's: nothing is said
        assert len(toasts) == 1 and len(asked) == 1
        return
    told.still = answered.endswith("all the same")
    be.addFlathubAndInstall(URL, option, "")                    # the dialog's Add Flathub
    assert wait(lambda: toasts and settled()), told
    assert told == [(BUNDLE, "flatpak", False), (BUNDLE, "flatpak", True)] and len(asked) == 1          # the same file, and asked once
    if told.still:
        assert toasts == [("error", f"Demo: {BROUGHT_FLATHUB}")]
    else:
        assert toasts == [("info", "Demo 1.0 installed.")]
        logged = audit.page(be.db, kind="app")[0]
        assert (logged["action"], json.loads(logged["detail"])["file"]) == ("installed", BUNDLE)


@linux_files
@pytest.mark.parametrize("ends", ["closed", "never answered"])
def test_a_bundles_refusal_is_a_warning_in_the_app_log_when_the_install_ends_whatever_becomes_of_the_question(be, a_bundle_of_flathubs, caplog, ends):
    # R14.1, R14.2 (read 3 of #815, R3-2): the install had ended with its refusal when the question was asked, and the App log held
    # only an `info` line for it. The warning was written when the dialog said it was closed, so a dialog that never did (another
    # question took its place, or AppKata was closed) left the log without the error. How it slipped past: the test above asked
    # what each answer says to the user, and nothing of the log. Now the refusal is logged where the install ends, as every
    # other refusal of an install is, and once: the answer that isn't Yes says it to the user and logs nothing more.
    import logging
    asked, toasts = [], []
    be.flathubNeeded.connect(lambda info: asked.append(json.loads(json.dumps(dict(info)))))
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    caplog.set_level(logging.INFO, logger="appkata.gui")
    card = next(c for c in be._plan(URL, "1.0")["cards"] if c["name"] == BUNDLE)
    be.installWith(URL, answer(card))
    assert wait(lambda: asked and not be.busy and not be._install_lock.locked())

    def warned():
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and BROUGHT_FLATHUB in r.getMessage()]
    assert warned() == [f"install Demo 1.0 failed: {BROUGHT_FLATHUB}; asking \"Add Flathub?\""] and toasts == []
    if ends == "closed":
        be.flathubDeclined(URL, asked[0]["option"])
        assert toasts == [("error", f"Demo: {BROUGHT_FLATHUB}")]
    assert len(warned()) == 1                                    # the one error, logged once
    import reqdocs
    assert "The App log (R14.1) has the error from when the question is asked, whatever its answer." in " ".join(reqdocs.item("R4.3.2").split())


# ---------------------------------------------------------------- a close call asks (R4.9.1 to R4.9.3; PR #781's review, P1-2, P2-2 and P2-3)
# The owner's decision of 2026-12-23: a name ranks a release's file and doesn't decide. Where the
# file an install would take has others of its kind that rank the same, the shorter name was
# installed with nothing asked and the other file had no card. tests/test_core.py holds which files
# are close and which file each card and each update takes; these take such a release through the
# application: the first Install, the dialog's answer, the catalog, the dialog again, the update.
# How it slipped past: no release in a test of a plan had two files of one kind that rank the same.
QT6 = "demo-1.0-x86_64-qt6.AppImage"            # ranks the same as APPIMAGE: nothing reads `qt6`


@linux_files
@pytest.mark.parametrize("picked", [0, 1], ids=["the-shorter-name", "the-other-file"])
def test_a_first_install_between_two_files_that_rank_the_same_asks_and_keeps_to_the_one_picked(be, handed, picked):
    files = (APPIMAGE, QT6, TARBALL)
    source(be, release("1.0", *files))
    plans, toasts = [], []
    be.installPlan.connect(lambda plan: plans.append(dict(plan)))
    be.toast.connect(lambda kind, text: toasts.append(text))
    plan = be._plan(URL, "1.0")
    assert [(c["name"], c["close"]) for c in plan["cards"]] == [(APPIMAGE, True), (QT6, True), (TARBALL, False)]
    assert plan["ask"] and plan["reasons"] == ["close"] and plan["chosen"] == 0
    assert plan["undecided"] is True            # no card is chosen as the dialog opens (R4.9.1, #1156)
    assert not any(c.get("recommended") for c in plan["cards"])
    handed.ends = True
    be.install(URL)                                     # the first Install: the dialog, and nothing installed meanwhile
    assert wait(lambda: plans), "an install between two files that rank the same showed no dialog"
    assert not wait(lambda: handed, 0.3) and [c["name"] for c in plans[0]["cards"]] == list(files)
    card = plan["cards"][picked]
    be.installWith(URL, {"kind": card["kind"], "label": card["label"], "category": card["category"], "file": card["name"],
                         "exeKind": "", "appMenu": True, "commandLink": True, "stableName": True, "autoUpdate": False, "install": True})
    assert wait(lambda: handed and toasts and not be.busy), "the install never got to its file"
    assert handed == [(card["name"], "appimage", "")] and toasts == ["Demo 1.0 installed."]
    assert be._install_settings(URL)["file"] == card["name"]                        # R4.9.3: saved with the app
    for apps in ({a["url"]: a for a in be._apps}, next_start(be)):                  # the catalog's file, at the next start too
        assert file_chosen(apps) == card["name"]
    for again in (be._plan(URL, "1.0"), be.planFor(URL)):                           # Install options… opens on that card
        assert again["chosen"] == picked and again["cards"][picked]["name"] == card["name"]
        assert again["undecided"] is False      # (the user's own answer decides: its card is the one chosen)
    # the next release, its files in another order: the file most like the one picked, with no dialog
    synced(be.db, release("1.1", *(n.replace("1.0", "1.1") for n in reversed(files))), release("1.0", *files))
    be.reload()
    later = card["name"].replace("1.0", "1.1")
    assert file_chosen({a["url"]: a for a in be._apps}) == later
    del handed[:]
    be.install(URL)
    assert wait(lambda: handed and len(toasts) == 2 and not be.busy)
    assert handed == [(later, "appimage", "")] and len(plans) == 1 and be._install_settings(URL)["file"] == later
    again = be.planFor(URL)
    assert again["cards"][again["chosen"]]["name"] == later


@linux_files
def test_files_that_rank_the_same_and_arent_the_first_cards_ask_nothing(be, installs):
    musl = "demo-1.0-linux-x86_64-musl.tar.gz"
    source(be, release("1.0", APPIMAGE, TARBALL, musl))
    plan = be._plan(URL, "1.0")                 # the AppImage is what an install takes, and nothing ranks the same as it
    assert [(c["name"], c["close"]) for c in plan["cards"]] == [(APPIMAGE, False), (TARBALL, False)]
    assert not plan["ask"] and plan["reasons"] == [] and plan["chosen"] == 0 and plan["undecided"] is False
    be.install(URL)
    assert wait(lambda: installs)
    assert installs == [(True, (URL, "", plan["candidates"][0]))]
    filtered(be, "tar")                         # with a filter that leaves the two tarballs, the call is close
    plan = be._plan(URL, "1.0")
    assert [(c["name"], c["close"]) for c in plan["cards"]] == [(TARBALL, True), (musl, True)] and plan["reasons"] == ["close"]
    filtered(be, "musl")                        # and a filter of your own that leaves one made the call: one card, nothing to ask
    plan = be._plan(URL, "1.0")
    assert [(c["name"], c["close"]) for c in plan["cards"]] == [(musl, False)] and not plan["ask"]


@pytest.mark.skipif(os.name == "nt", reason="package channels are Linux's (R16)")
def test_no_card_of_a_close_call_is_recommended(be, a_flatpak_link):
    """R4.9.2: the first card is Recommended (with a channel beside it, R16.3.2), unless it is one
    of the files that rank the same: nothing says which of those it should be."""
    def cards(*files):
        synced(be.db, release("1.0", *files))
        be.db.x("INSERT OR REPLACE INTO sources(url, settings, added_at) VALUES(?,?,?)", (URL, json.dumps({"flatpak": "org.example.Demo"}), now()))
        be.reload()
        plan = be._plan(URL, "1.0")
        return ([(c.get("name") or c["channel"], bool(c.get("close")), c["recommended"]) for c in plan["cards"]], plan["reasons"],
                -1 if plan["undecided"] else plan["chosen"])
    # (the Recommended card is the one chosen where there is one; in a close call none is, and none is chosen: #1156)
    assert cards(APPIMAGE, TARBALL) == ([(APPIMAGE, False, True), (TARBALL, False, False), ("flatpak", False, False)], ["channels"], 0)
    assert cards(APPIMAGE, QT6, TARBALL) == ([(APPIMAGE, True, False), (QT6, True, False), (TARBALL, False, False), ("flatpak", False, False)],
                                             ["channels", "close"], -1)


@linux_files
def test_the_findings_archives_on_windows_each_have_a_card_and_the_plan_asks(be, windows):
    """P1-2's and P2-2's archives beside the app's own zip, where the names' lengths chose."""
    for own, side in (("MyApp-1.0-win-x64.zip", "MyApp-1.0-win-x64-DebugSymbols.zip"), ("tool-1.0-win64.zip", "symbols-win64.zip")):
        synced(be.db, release("1.0", own, side))
        be.db.x("INSERT OR IGNORE INTO sources(url, settings, added_at) VALUES(?,?,?)", (URL, "{}", now()))
        be.reload()
        plan = be._plan(URL, "1.0")
        assert sorted((c["name"], c["kind"], c["close"]) for c in plan["cards"]) == sorted([(own, "zip", True), (side, "zip", True)])
        assert plan["ask"] and plan["reasons"] == ["close"]
    # beside an installer the dialog asked already, for the two kinds (R4.2.1): as it was
    synced(be.db, release("1.0", "MyApp-1.0-win-x64-setup.exe", "MyApp-1.0-win-x64-DebugSymbols.zip"))
    be.reload()
    plan = be._plan(URL, "1.0")
    assert [(c["name"], c["close"]) for c in plan["cards"]] == [("MyApp-1.0-win-x64-DebugSymbols.zip", False), ("MyApp-1.0-win-x64-setup.exe", False)]
    assert plan["ask"] and plan["reasons"] == ["both"]


# ---------------------------------------------------------------- a Source that is to be asked again later (R2.10; CR1, #277)
def a_forge_that_says_come_back(status, headers, asked):
    """Http's opener for hosts whose every answer is this failing status with these headers."""
    import urllib.error

    def open_(req, timeout=0):
        asked.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, status, "err", dict(headers), None)
    return open_


@pytest.mark.parametrize("status, headers, hint", [
    (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 600)}, True),    # a forge's own rate limit
    (429, {"Retry-After": "600"}, True), (429, {}, True),
    (503, {"Retry-After": "600"}, False),                              # a forge that is overloaded or being maintained
    (502, {"Retry-After": "600"}, False), (500, {"Retry-After": "600"}, False),
    (429, {"Retry-After": "9" * 30}, True),                            # no time a clock can show: the row is still shown
], ids=["403-limit", "429-retry-after", "429", "503-retry-after", "502-retry-after", "500-retry-after", "429-no-time"])
def test_a_rate_limit_hints_at_a_token_and_a_forge_being_maintained_says_only_until_when(be, monkeypatch, status, headers, hint):
    """Since any failing answer's Retry-After is heard, a forge being maintained had "add a token in
    Settings" on its rows, which no token helps. Two Sources on the host, through a whole Sync: the
    one whose request was answered and the one refused after it read the same."""
    import datetime
    from appkata_core import http
    monkeypatch.setattr(channels, "enabled", lambda: False)        # none of this machine's package channels
    sources = ["https://git.example.org/o/r", "https://git.example.org/o/s"]
    for url in sources:
        be.db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, json.dumps({"forge": "forgejo"}), now()))
    asked = []
    be.http = http.Http(opener=a_forge_that_says_come_back(status, headers, asked))
    sync.sync_all(be.db, be.http, workers=1)
    be.reload()
    shown = {row["url"]: row["errorText"] for row in be.sourceItems}
    assert set(sources) <= set(shown) and len([url for url in asked if "git.example.org" in url]) == 1
    for url in sources:
        extra = json.loads(be.db.one("SELECT error_extra FROM apps WHERE url=?", (url,))["error_extra"])
        until = "Rate limited until " + datetime.datetime.fromtimestamp(extra["reset"]).strftime("%H:%M")
        assert shown[url] == until + (" · add a token in Settings" if hint else ""), shown


# ---------------------------------------------------------------- what App Detail says of a file's check (R4.4; CR1, #465)
# How it slipped past: no test read detail()'s "verify" at all, for an installed app or any other.
SHA = "ab" * 32


def file_of(version):
    return f"demo-{version}-x86_64.AppImage"


def published(version, digest="", sums=False, prerelease=False, file=True):
    """A release of Demo: its AppImage (or no file for this computer), with a forge digest for it or a
    SHA256SUMS beside it."""
    r = release(version, file_of(version) if file else f"demo-{version}.dmg", *(["SHA256SUMS"] if sums else []))
    r["prerelease"] = prerelease
    r["assets"][0]["digest"] = "sha256:" + digest if digest else ""
    return r


def installed_as(be, version, record):
    """Demo, installed by AppKata with this install record."""
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", version, "2026-01-01T00:00:00Z", file_of(version), "appimage", json.dumps(record), now()))
    be.reload()


@pytest.mark.parametrize("record, next_digest, chip, tip", [
    ({"verified": "unverified", "checksum_source": ""}, SHA, "unverified", ""),                  # the finding's case 1
    ({"verified": "checksum", "checksum_source": "forge digest"}, "", "checksum", "Checked against the forge's digest"),    # case 2
    ({"verified": "checksum", "checksum_source": "SHA256SUMS"}, "", "checksum", "Checked against SHA256SUMS"),
    ({"verified": "signed", "signer": "Demo Ltd", "checksum_source": ""}, "", "signed", ""),
    ({"verified": "adopted"}, SHA, "unverified", "This copy was adopted as it was found, not downloaded, so nothing was checked"),
    ({}, SHA, "unverified", ""),                                                                  # a record that names no check
    # its release had a checksum file that gave no checksum: the chip says so (CR1, #328)
    ({"verified": "unverified", "checksum_source": "", "checksum_reason": "couldn't read SHA256SUMS (HTTP 404)"}, SHA, "unverified",
     "Its release has a checksum file, but this download was checked against none: couldn't read SHA256SUMS (HTTP 404)"),
    ({"verified": "unverified", "checksum_reason": "App.AppImage.sha256 doesn't list this file; SHA256SUMS doesn't list this file"}, "",
     "unverified", "Its release has a checksum file, but this download was checked against none: "
                   "App.AppImage.sha256 doesn't list this file; SHA256SUMS doesn't list this file"),
    ({"verified": "signed", "signer": "Demo Ltd", "checksum_reason": "couldn't read SHA256SUMS"}, "", "signed", ""),
], ids=["unverified-then-a-digest", "forge-digest-then-none", "sums-file-then-none", "signed", "adopted", "no-result",
        "a-checksum-file-that-couldnt-be-read", "checksum-files-without-the-file", "signed-whatever-the-checksum-file"])
def test_an_installed_apps_chip_is_what_its_own_install_checked_whatever_the_next_release_publishes(be, record, next_digest, chip, tip):
    """The chip was read from the file of the release Update would take: Checksum for a file that was
    never checked once a later release had a digest, Unverified for a checked one once it had none."""
    source(be, published("2.0", digest=next_digest), published("1.0"))
    installed_as(be, "1.0", record)
    d = be.detail(URL)
    assert (d["state"], d["updateTo"], d["asset"]["name"]) == ("update", "2.0", file_of("2.0"))
    assert (d["verify"], d["verifyTip"], d["signer"]) == (chip, tip, record.get("signer", ""))
    assert (d["forecast"], d["forecastVersion"]) == ("published" if next_digest else "none", "2.0")     # the update's file, beside it


# R16.3.6 (CR1, #318): the chip of a copy from a package channel is what its record says checked it.
# It was Verified for every record with a channel, whatever the record said.
FLATPAK = {"channel": "flatpak", "flatpak": "org.example.Demo", "installation": "user"}
PACKAGE = {"channel": "package", "package": "demo", "manager": "apt", "pkgVersion": "1.0-1"}


@pytest.mark.parametrize("record, chip, tip", [
    ({**FLATPAK, "remote": "flathub", "verified": "signed", "signer": "Flathub"}, "signed", "Signed by Flathub"),
    ({**FLATPAK, "remote": "vendor", "verified": "signed", "signer": "vendor"}, "signed", "Signed by vendor"),
    ({**FLATPAK, "remote": "aktest", "verified": "unverified", "signer": ""}, "unverified",
     "No key checked this copy: flatpak doesn't check its remote, aktest, against one"),
    ({**FLATPAK, "remote": "", "verified": "unverified", "signer": ""}, "unverified",
     "Its remote isn't known, so no key is known to have checked this copy"),
    ({**PACKAGE, "verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}, "signed", "Signed by Ubuntu"),
    ({**PACKAGE, "verified": "signed", "signer": "LP-PPA-mozillateam", "repository": "LP-PPA-mozillateam"}, "signed", "Signed by LP-PPA-mozillateam"),
    ({**PACKAGE, "verified": "signed", "signer": "", "repository": "https://deb.example.org/apt"}, "signed", "Signed by its repository"),
    ({**PACKAGE, "verified": "unverified", "signer": "", "repository": ""}, "unverified",
     "No repository offers the installed version (1.0-1), so no repository's key is known to have checked it"),
    ({**PACKAGE, "verified": "unverified", "signer": "", "repository": "file:/tmp/akrepo"}, "unverified",
     "No key checked this package: it is from file:/tmp/akrepo, which isn't checked against one"),
    ({**PACKAGE, "adopted": True}, "unverified",
     "No repository offers the installed version (1.0-1), so no repository's key is known to have checked it"),     # names no check
], ids=["flathub", "a-vendors-remote", "a-remote-not-checked", "no-remote", "the-distribution", "a-ppa", "a-repository-with-no-name",
        "a-package-put-in-by-hand", "a-repository-trusted-without-a-key", "no-result"])
def test_a_channels_copy_has_the_chip_its_record_says_and_none_for_being_from_a_channel(be, record, chip, tip):
    source(be, published("1.0"))
    installed_as(be, "1.0", record)
    d = be.detail(URL)
    assert d["ch"]["kind"] == record["channel"]
    assert (d["verify"], d["verifyTip"], d["signer"], d["forecast"]) == (chip, tip, "", "")       # the signer is in the tooltip


@pytest.mark.parametrize("line, check", [("org.example.Demo", "matches"), ("flathub org.example.Demo", "matches"),
                                         ("vendor org.example.Demo", "unchecked")])
def test_source_settings_show_flathubs_check_only_for_a_flatpak_link_on_flathub(be, monkeypatch, line, check):
    """R2.6.7, R16.1.4 (CR1.6-8): the hint under the Flatpak field is the link that applies without
    the user's own, with its check. The check is kept by the app ID and is Flathub's, and it was
    shown for a Trust's link on any remote."""
    from appkata_core import appstream
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    source(be, published("1.0"))
    tid = be.db.x("INSERT INTO trusts(url, name, own, score, verified_commit) VALUES(?,?,?,?,?)",
                  ("https://example.com/mara/r", "Mara", 0, 4, "abc")).lastrowid
    be.db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, URL, "Demo", json.dumps({"flatpak": line})))
    be.db.x("INSERT INTO channel_checks(url, kind, value, state, verified) VALUES(?,?,?,?,?)", (URL, "flatpak", "org.example.Demo", "matches", 1))
    hint = be.sourceSettings(URL)["flatpakHint"]
    assert hint == {"found": line.removeprefix("flathub "), "from": "Mara", "check": check, "detail": ""}


def test_a_package_no_repository_checked_is_named_by_no_distribution(be):
    """Its label and the rows that name its distribution took the record's signer, which was the
    distribution's name for every package."""
    source(be, published("1.0"))
    installed_as(be, "1.0", {**PACKAGE, "verified": "unverified", "signer": "", "repository": ""})
    assert (be.detail(URL)["ch"]["label"], be.detail(URL)["ch"]["distro"]) == ("Package", "")
    be.db.x("DELETE FROM installs")
    installed_as(be, "1.0", {**PACKAGE, "verified": "signed", "signer": "LP-PPA-mozillateam", "origin": "main"})
    assert (be.detail(URL)["ch"]["label"], be.detail(URL)["ch"]["distro"]) == ("LP-PPA-mozillateam (main)", "LP-PPA-mozillateam")


@pytest.mark.parametrize("releases, state", [
    ([published("1.0", digest=SHA)], "installed"),                                   # nothing newer: no file to forecast
    ([published("2.0", digest=SHA, file=False), published("1.0", digest=SHA)], "update"),     # 2.0 has no file for this computer
], ids=["up-to-date", "no-file-in-the-newest"])
def test_an_installed_app_has_its_own_chip_and_no_forecast_when_there_is_no_file_to_take(be, releases, state):
    source(be, *releases)
    installed_as(be, "1.0", {"verified": "unverified", "checksum_source": ""})
    d = be.detail(URL)
    assert (d["state"], d["verify"], d["forecast"], d["forecastVersion"]) == (state, "unverified", "", "")


@pytest.mark.parametrize("releases, forecast, version", [
    ([published("1.0", digest=SHA)], "published", "1.0"),
    ([published("1.0", sums=True)], "published", "1.0"),
    ([published("1.0")], "none", "1.0"),
    # the finding's case 4: the newest release is a pre-release, so the file Install takes is 1.0's,
    # and what is published for it is in 1.0, not in the newest release
    ([published("2.0-rc1", prerelease=True), published("1.0", sums=True)], "published", "1.0"),
    ([published("2.0-rc1", sums=True, prerelease=True), published("1.0")], "none", "1.0"),
    ([published("1.0", digest=SHA, file=False)], "", ""),                             # no file for this computer: nothing to forecast
], ids=["digest", "sums-file", "nothing", "sums-in-its-own-release", "sums-only-in-a-newer-release", "no-file"])
def test_a_file_that_isnt_installed_yet_gets_a_forecast_read_from_its_own_release(be, releases, forecast, version):
    source(be, *releases)
    d = be.detail(URL)
    assert d["installed"] == "" and d["verify"] == "" and d["verifyTip"] == ""        # nothing was checked: no result to show
    assert (d["forecast"], d["forecastVersion"]) == (forecast, version)


def found_outside_appkata(be):
    be.db.x("INSERT INTO foreign_installs(url, location, version, checked_at) VALUES(?,?,?,?)", (URL, "/opt/demo", "1.0", now()))


def tracked_only(be):
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"track_only": True}), URL))


@pytest.mark.parametrize("how, state", [(found_outside_appkata, "foreign"), (tracked_only, "")], ids=["foreign", "track-only"])
def test_nothing_is_forecast_for_an_app_install_isnt_offered_for(be, how, state):
    source(be, published("1.0", digest=SHA))
    assert be.detail(URL)["forecast"] == "published"
    how(be)
    be.reload()
    d = be.detail(URL)
    assert (d["state"], bool(d["foreign"]), d["trackOnly"]) == (state, how is found_outside_appkata, how is tracked_only)
    assert d["asset"]["name"] == file_of("1.0") and (d["verify"], d["forecast"], d["forecastVersion"]) == ("", "", "")


# ---------------------------------------------------------------- the installed file's SHA-256 (R10.3.4, R8.4.5.1; CR1, #467)
# How it slipped past: the install logged the download's SHA-256 and kept it nowhere, so there was
# nothing but the release's data to read, and no test compared a reviewer's digest with anything.
DOWNLOADED, REPLACED = "d0" * 32, "4e" * 32


def a_review_of(db, version, details):
    """A Trust, Desk, whose review of this version has these Details."""
    tid = db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)",
               ("https://example.org/trust", "Desk", 0, "abc", 3)).lastrowid
    said = {"_app": {"trust": 4}, "_versions": [{"v": version, "text": "Read.", "details": details, "opts": {}, "verdict": {"trust": 4}}]}
    db.x("INSERT INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
         (tid, URL, "Demo", URL, "[]", 4, 4, "An editor.", json.dumps(said)))


@pytest.mark.parametrize("record, forge, reviewed, same", [
    # the project replaced 1.0's file under its name after the install, and a reviewer recorded the new one
    ({"sha256": {"1.0": DOWNLOADED}}, REPLACED, REPLACED, False),
    ({"sha256": {"1.0": DOWNLOADED}}, REPLACED, DOWNLOADED, True),
    ({"sha256": {"1.0": DOWNLOADED}}, "", DOWNLOADED, True),           # the forge gave no digest: AppKata hashed the download all the same
    ({"sha256": {"0.9": REPLACED, "1.0": DOWNLOADED}}, "", REPLACED, False),     # a kept version's file isn't the installed one
    ({"verified": "adopted"}, REPLACED, REPLACED, False),              # never downloaded: no digest, whatever the forge says of that name
], ids=["replaced-and-reviewed-since", "replaced-since", "no-forge-digest", "a-kept-versions", "adopted"])
def test_the_installed_files_own_sha256_is_what_a_reviewers_is_compared_with_and_what_a_review_says(be, record, forge, reviewed, same):
    source(be, published("1.0", digest=forge))
    installed_as(be, "1.0", record)
    a_review_of(be.db, "1.0", [["SHA-256", reviewed]])
    be.reload()
    mine = "" if record.get("verified") == "adopted" else DOWNLOADED
    assert be.detail(URL)["sameFileAs"] == (["Desk"] if same else [])
    said = be.reviewData(URL)["details"]                           # the review dialog's Details: what Save would publish
    assert [k for k, _ in said] == ["Date", "Platform", "Channel", "File"] + (["SHA-256"] if mine else [])
    assert dict(said)["File"] == file_of("1.0") and dict(said).get("SHA-256", "") == mine


def test_a_file_not_yet_installed_is_compared_by_the_digest_its_release_gives(be):
    source(be, published("1.0", digest=REPLACED))                 # the one about to be installed (R10.3.4): checked at the install
    a_review_of(be.db, "1.0", [["SHA-256", REPLACED]])
    be.reload()
    assert be.detail(URL)["sameFileAs"] == ["Desk"] and be.reviewData(URL)["details"] == []


# ---------------------------------------------------------------- only a whole digest is the same file (R10.3.4; CR1, #466)
@pytest.mark.parametrize("written, same", [
    (DOWNLOADED, True), ("sha256:" + DOWNLOADED.upper(), True),
    (DOWNLOADED[:4] + "…" + DOWNLOADED[-4:], False),               # as R10's example wrote it
    (DOWNLOADED[:7], False), (DOWNLOADED[:32], False), ("…" + DOWNLOADED[-6:], False), (DOWNLOADED[:63], False),
], ids=["whole", "whole-with-its-prefix", "both-ends", "first-7", "first-32", "last-6", "all-but-one"])
@pytest.mark.parametrize("is_installed", [True, False], ids=["installed", "about-to-be-installed"])
def test_same_file_is_said_only_of_a_reviewers_whole_sha256(be, written, same, is_installed):
    source(be, published("1.0", digest="" if is_installed else DOWNLOADED))
    if is_installed:
        installed_as(be, "1.0", {"sha256": {"1.0": DOWNLOADED}})
    a_review_of(be.db, "1.0", [["SHA-256", written]])
    be.reload()
    assert be.detail(URL)["sameFileAs"] == (["Desk"] if same else [])


# ---------------------------------------------------------------- a Flatpak updated outside AppKata (R10.3.4; CR1.6-31)
def test_a_flatpak_updated_outside_appkata_is_the_same_file_as_the_commit_a_reviewer_had(be, monkeypatch):
    """Sync kept the commit as `flatpak list` shows it, 12 digits, and "Same file as … reviewed" is
    said only of a whole commit (#466): after an update made elsewhere the pill could never show."""
    from appkata_core import flatpak
    was, there_now = "b" * 64, "c" * 64
    source(be, published("1.0"))
    installed_as(be, "1.0", {**FLATPAK, "remote": "flathub", "commit": was, "perms": [], "verified": "signed", "signer": "Flathub"})
    a_review_of(be.db, "1.0", [["Commit", there_now]])
    be.reload()
    assert be.detail(URL)["sameFileAs"] == []
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(flatpak, "listed", lambda system=False: {} if system else {
        "org.example.Demo": flatpak.Installed("org.example.Demo", "1.0", "flathub", "user", there_now[:12])})
    monkeypatch.setattr(flatpak, "info", lambda app_id, system=False: {"commit": there_now, "version": "1.0", "origin": "flathub"})
    monkeypatch.setattr(flatpak, "updates", lambda system=False: {})
    monkeypatch.setattr(flatpak, "history", lambda since="": [])
    monkeypatch.setattr(flatpak, "remote_options", lambda system=False: {"flathub": set()})
    monkeypatch.setattr(flatpak, "remote_urls", lambda system=False: {"flathub": flatpak.FLATHUB_URL})      # Flathub by its address (B1-1)
    sync.track_channel_installs(be.db)
    be.reload()
    assert [r["action"] for r in be.db.all("SELECT action FROM audit WHERE actor='system'")] == ["was updated outside AppKata"]
    assert be.detail(URL)["sameFileAs"] == ["Desk"]


# ---------------------------------------------------------------- a review of a channel's copy (R8.4.5.1, R10.3.4; CR1.8-38)
COMMIT = "c0" * 32


def installed_from(be, kind, asset, record, version="1.0"):
    """Demo, installed with the row install.install or install.install_channel writes for this kind."""
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", version, "", asset, kind, json.dumps(record), now()))
    be.reload()


@pytest.mark.parametrize("kind, asset, record, flathub_says, lines", [
    ("flatpak", "flathub org.example.Demo", {**FLATPAK, "remote": "flathub", "commit": COMMIT}, 1,
     {"Channel": "Flathub org.example.Demo (verified)", "Commit": COMMIT}),
    ("flatpak", "flathub org.example.Demo", {**FLATPAK, "remote": "flathub", "commit": COMMIT}, 0,
     {"Channel": "Flathub org.example.Demo", "Commit": COMMIT}),
    ("flatpak", "flathub org.example.Demo", {**FLATPAK, "remote": "flathub", "commit": COMMIT}, None,
     {"Channel": "Flathub org.example.Demo", "Commit": COMMIT}),
    ("flatpak", "vendor org.example.Demo", {**FLATPAK, "remote": "vendor", "commit": COMMIT}, 1,           # Flathub's flag isn't the vendor's
     {"Channel": "vendor org.example.Demo", "Commit": COMMIT}),
    ("flatpak", "flathub org.example.Demo", {**FLATPAK, "remote": "flathub", "commit": "", "adopted": True}, 1,
     {"Channel": "Flathub org.example.Demo (verified)"}),
    ("apt", "demo", {**PACKAGE, "verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}, None, {"Channel": "Ubuntu package 1.0-1"}),
    ("dnf", "demo", {**PACKAGE, "manager": "dnf", "pkgVersion": "1.0-2.fc41", "verified": "signed", "signer": "Fedora"}, None,
     {"Channel": "Fedora package 1.0-2.fc41"}),
    ("apt", "demo", {**PACKAGE, "verified": "unverified", "signer": "", "repository": ""}, None, {"Channel": "Package 1.0-1"}),
    # the controls: a release's own file, and a release's Flatpak bundle, which is a file of the release too
    ("appimage", APPIMAGE, {"sha256": {"1.0": DOWNLOADED}}, 1, {"Channel": "GitHub release", "File": APPIMAGE, "SHA-256": DOWNLOADED}),
    ("flatpak", "demo-1.0-x86_64.flatpak", {"flatpak": "org.example.Demo", "sha256": {"1.0": DOWNLOADED}}, 1,
     {"Channel": "GitHub release", "File": "demo-1.0-x86_64.flatpak", "SHA-256": DOWNLOADED}),
], ids=["a verified Flatpak", "a community Flatpak", "a Flatpak never checked", "a Flatpak on another remote", "a Flatpak with no commit kept",
        "a package of the distribution", "a Fedora package", "a package no repository checked", "a release's file", "a release's bundle"])
def test_a_review_names_the_channel_its_copy_was_installed_from_and_a_flatpaks_commit(be, tmp_path, monkeypatch, kind, asset, record,
                                                                                    flathub_says, lines):
    # R8.4.5.1: the review's Details are written "from the install record (R4.1): Date, Platform,
    # Channel, and File and SHA-256, or the Flatpak Commit", and R10.3.4 gives the Channel's forms:
    # "GitHub release", "Flathub org.zettlr.Zettlr (verified)", "Debian package 3.5.1-1". Every review
    # said "<forge> release", so a review of a Flatpak or a package named a release it wasn't
    # installed from, gave the channel's own name ("flathub org.example.Demo", "demo") as its File,
    # and had no Commit: the one line "Same file as … reviewed" compares for a Flatpak (R10.3.4).
    # How it slipped past: the tests of the Details installed a release's file each time.
    source(be, published("1.0"))
    be.db.x("UPDATE apps SET forge='github' WHERE url=?", (URL,))            # as a sync of a GitHub project leaves it
    if flathub_says is not None:
        be.db.x("INSERT INTO channel_checks(url, kind, value, state, verified) VALUES(?,?,?,?,?)",
                (URL, "flatpak", "org.example.Demo", "matches", flathub_says))
    installed_from(be, kind, asset, record)
    said = be.reviewData(URL)["details"]                           # the review dialog's Details: what Save publishes
    assert [k for k, _ in said[:2]] == ["Date", "Platform"] and dict(said[2:]) == lines and len(said) == 2 + len(lines)
    # and saved: the review's own file has those lines, and a reader's "Same file as" finds the commit
    path = tmp_path / "AppKata.md"
    path.write_text("# My Trust\n")
    be._prefs["reviewPath"] = str(path)
    monkeypatch.setattr(threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(sync, "sync_own", lambda *a, **k: None)
    monkeypatch.setattr(sync, "own_trust", lambda *a, **k: None)
    be.saveReview(URL, [], 4, None, "", False, False, "1.0", True)
    written = [line[2:] for line in path.read_text().split("### Demo[1.0]::Details")[1].split("###")[0].splitlines() if line.startswith("- ")]
    assert written[2:] == [f"{k}: {v}" for k, v in lines.items()], written
    assert not any("release" in line for line in written) or "File" in lines


# ---------------------------------------------------------------- AppKata's own folders and the sandbox (R17.3.1; CR1, #632)
# The sandbox module reads no Settings and no install record: whoever asks it about a folder tells
# it the app's install folder and AppKata's other folders (sandbox.Own). The backend told it the
# install folder alone, so the command links folder was never among what a sandboxed app is refused,
# and one set elsewhere than ~/bin could be granted by a review's line (CR1.5-37).
LINKS = "the command links folder, which is on your PATH"


def asked_chips(be, *folders):
    """The Sandbox dialog's chips for Demo given these folders, as the dialog asks for them."""
    gs = sandbox.to_json(sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": {"+" + f: "rw" for f in folders}}))
    return [c[0] for c in be.summaryChips(gs, URL, "")]


def test_the_sandbox_is_told_the_command_links_folder_of_settings_and_of_every_install(be):
    home = os.path.expanduser("~")
    source(be, published("1.0"))
    folders = ("~/tools", "~/old-links", "~/bin/mine", "~/Notes")
    # the defaults: the links are in ~/bin
    assert be._app_options(URL).own.commands == (f"{home}/bin",)
    assert asked_chips(be, *folders)[1:5] == ["~/Notes", f"~/bin/mine · refused: {LINKS}", "~/old-links", "~/tools"]
    # Settings name another folder: refused from then on, for this app's chips, its picker and its launcher
    be.setPref("commandDir", "~/tools")
    assert be._app_options(URL).own.commands == (f"{home}/tools",)
    assert asked_chips(be, *folders)[1:5] == ["~/Notes", f"~/bin/mine · refused: {LINKS}", "~/old-links", f"~/tools · refused: {LINKS}"]
    # ...and with the app's own command link turned off, since the other apps' links are there
    be.db.x("INSERT OR REPLACE INTO app_settings(url, install) VALUES(?,?)", (URL, json.dumps({"commandLink": False})))
    be.reload()
    assert be._app_options(URL).command_dir == "" and f"~/tools · refused: {LINKS}" in asked_chips(be, *folders)
    # a command link an install made where the setting named before is still there: that folder too
    installed_as(be, "1.0", {"current": {"version": "1.0", "path": f"{home}/bin/apps/demo/{file_of('1.0')}", "exec": file_of("1.0")},
                             "root": f"{home}/bin/apps", "target": f"{home}/bin/apps/demo",
                             "links": [f"{home}/bin/apps/demo/Demo.AppImage", f"{home}/old-links/demo"]})
    assert be._app_options(URL).own.commands == (f"{home}/old-links", f"{home}/tools")
    assert asked_chips(be, *folders)[1:5] == ["~/Notes", f"~/bin/mine · refused: {LINKS}", f"~/old-links · refused: {LINKS}", f"~/tools · refused: {LINKS}"]
    # the user's own pick in the Sandbox dialog is dropped the same way, and said (Backend.setSandbox)
    said = []
    be.toast.connect(lambda kind, text: said.append((kind, text)))
    be.setSandbox(URL, {"custom": sandbox.to_json(sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": {"+~/tools": "rw", "+~/Notes": "rw"}}))})
    assert [t for k, t in said if k == "error"] == [f"Not shared: ~/tools ({LINKS}). No app is ever given these folders."]
    assert set(be.sandboxInfo(URL)["grants"]["folders"]) == {"~/Notes"}


# ---------------------------------------------------------------- every install folder (R17.3.1; CR1, #701)
URL2 = "https://github.com/example/other"
APPS = "the installed apps"


def test_the_sandbox_is_told_every_install_folder_apps_are_in_and_the_one_settings_name(be):
    # CR1.5-45: an app stays in the folder it was installed in when the setting changes (R4.3.1), so
    # apps are in two, and the app in one was told of its own folder alone
    home = os.path.expanduser("~")
    source(be, published("1.0"))
    installed_as(be, "1.0", {"current": {"version": "1.0", "path": f"{home}/bin/apps/demo/{file_of('1.0')}", "exec": file_of("1.0")},
                             "root": f"{home}/bin/apps", "target": f"{home}/bin/apps/demo", "links": []})
    assert be._app_options(URL).own.roots == (f"{home}/bin/apps",)
    assert asked_chips(be, "~/Apps/other", "~/Next", "~/Notes")[1:4] == ["~/Apps/other", "~/Next", "~/Notes"]
    # Settings name another folder, and an app is installed there: the first app stays where it is,
    # and each is told of both
    be.setPref("installDir", "~/Apps")
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL2, "Other", "2.0", "2026-01-01T00:00:00Z", "other.AppImage", "appimage", json.dumps(
                {"current": {"version": "2.0", "path": f"{home}/Apps/other/other.AppImage", "exec": "other.AppImage"},
                 "root": f"{home}/Apps", "target": f"{home}/Apps/other", "links": []}), now()))
    be.reload()
    assert be._app_options(URL).root == f"{home}/bin/apps" and be._app_options(URL2).root == f"{home}/Apps"
    assert be._app_options(URL).own.roots == be._app_options(URL2).own.roots == (f"{home}/Apps", f"{home}/bin/apps")
    assert asked_chips(be, "~/Apps/other", "~/Next", "~/Notes")[1:4] == [f"~/Apps/other · refused: {APPS}", "~/Next", "~/Notes"]
    gs = sandbox.to_json(sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": {"+~/bin/apps/demo": "rw"}}))
    assert f"~/bin/apps/demo · refused: {APPS}" in [c[0] for c in be.summaryChips(gs, URL2, "")]
    # the folder Settings name for the next install, before anything is in it
    be.setPref("installDir", "~/Next")
    assert be._app_options(URL).own.roots == (f"{home}/Apps", f"{home}/Next", f"{home}/bin/apps")
    assert asked_chips(be, "~/Apps/other", "~/Next", "~/Notes")[1:4] == [f"~/Apps/other · refused: {APPS}", f"~/Next · refused: {APPS}", "~/Notes"]
    # the user's own pick is dropped the same way (Backend.setSandbox)
    said = []
    be.toast.connect(lambda kind, text: said.append((kind, text)))
    be.setSandbox(URL, {"custom": sandbox.to_json(sandbox.apply_overrides(sandbox.resolve_template("standard"), {"folders": {"+~/Apps": "rw", "+~/Notes": "rw"}}))})
    assert [t for k, t in said if k == "error"] == [f"Not shared: ~/Apps ({APPS}). No app is ever given these folders."]


# ---------------------------------------------------------------- a refused folder is nothing a review adds (R17.11, R17.16; CR1, #745)
# A review's set is kept as it was written, a folder AppKata refuses too (R17.3.1), so that the
# summary and the launcher say it was refused. The badge and the Audit compared the sets as written:
# "Desk suggests adding ~/.ssh (read-only)", "added: ~/.ssh (read-only)", for a folder never mounted.
# How it slipped past: the badge's and the Audit's tests used reviews of folders that can be shared.

def a_sandbox_review(be, lines):
    """Desk's review of Demo with these Settings lines, as a sync stores it."""
    from appkata_core import trustfile
    parsed, _ = trustfile.parse_section("Demo", f"## Demo::Settings\n\n- Trust: 4\n{lines}")
    row = be.db.one("SELECT id FROM trusts WHERE name='Desk'")
    tid = row["id"] if row else be.db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)",
                                        ("https://example.org/trust", "Desk", 0, "abc", 3)).lastrowid
    be.db.x("DELETE FROM reviews WHERE url=?", (URL,))
    be.db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, URL, "Demo", json.dumps(parsed["opts"])))
    be.reload()


REFUSED_LINE = "~/.ssh:ro, ~/Documents/../.cache:ro, ~/.local/share/cinnamon/applets, ~/bin/apps/other"


def test_the_review_badge_and_the_audit_leave_a_refused_folder_out_of_what_a_reviewers_set_adds(be):
    home = os.path.expanduser("~")
    source(be, published("1.0"))
    installed_as(be, "1.0", {"current": {"version": "1.0", "path": f"{home}/bin/apps/demo/{file_of('1.0')}", "exec": file_of("1.0")},
                             "root": f"{home}/bin/apps", "target": f"{home}/bin/apps/demo", "links": []})
    be.setSandbox(URL, {"template": "standard", "overrides": {}})          # the user's own choice, before any review
    # a review asks for folders AppKata refuses (never shared, a `..`, AppKata's own) and for one it can give
    a_sandbox_review(be, f"- Sandbox (linux): standard\n- Sandbox folders (linux): {REFUSED_LINE}, ~/Notes\n")
    info = be.sandboxInfo(URL)
    assert info["hasSuggestion"] and info["reviewBadge"]
    assert info["reviewBadgeText"] == "Desk suggests adding ~/Notes (read-write). Until you review it, the app may not work fully."
    chips = [c[0] for c in info["reviewSuggests"]]                         # the dialog names them, as refused
    assert {"~/Notes", "~/.ssh · refused: SSH keys", f"~/Documents/../.cache · refused: {sandbox.DOTDOT}",
            "~/.local/share/cinnamon/applets · refused: Cinnamon's applets, desklets, extensions and panel launchers",
            "~/bin/apps/other · refused: the installed apps"} <= set(chips), chips
    # "Use theirs": the Audit says what the app was given
    be.useSuggestion(URL)
    entry = audit.page(be.db, kind="app")[0]
    detail = json.loads(entry["detail"])
    assert (entry["action"], detail.get("added"), detail.get("removed")) == ("set the sandbox of", "~/Notes (read-write)", None), entry
    assert ".ssh" not in entry["detail"] and "cinnamon" not in entry["detail"]
    assert be._resolved_sandbox(URL)["source"] in ("reviews", "pinned") and "~/.ssh" in be._resolved_sandbox(URL)["grants"]["folders"]   # kept as written
    info = be.sandboxInfo(URL)
    assert not info["hasSuggestion"] and not info["reviewBadge"] and info["reviewBadgeText"] == ""
    assert "~/.ssh · refused: SSH keys" in [c[0] for c in info["chips"]]   # the summary still says so


def test_a_review_that_asks_only_for_refused_folders_suggests_nothing_to_act_on(be):
    source(be, published("1.0"))
    be.setSandbox(URL, {"template": "standard", "overrides": {}})
    a_sandbox_review(be, f"- Sandbox (linux): standard\n- Sandbox folders (linux): {REFUSED_LINE}\n")
    info = be.sandboxInfo(URL)
    assert not info["hasSuggestion"] and not info["reviewBadge"] and info["reviewBadgeText"] == ""
    assert "~/.ssh · refused: SSH keys" in [c[0] for c in info["reviewSuggests"]]         # what they suggest is still shown
    # ...and one that also drops something the user has is a suggestion for that alone
    a_sandbox_review(be, f"- Sandbox (linux): standard\n- Sandbox folders (linux): {REFUSED_LINE}\n- Sandbox network (linux): no\n")
    info = be.sandboxInfo(URL)
    assert info["hasSuggestion"] and info["reviewBadgeText"] == "Desk suggests removing the network. The app may have more access than it needs."


# ---------------------------------------------------------------- a plan AppKata refuses (R16.3.5, R16.4.3; CR1, #742)
# How it slipped past: the dialog's refused form was drawn by no test of the backend, so nothing
# saw that no refusal ever got there: install.py made an install error of each on its way.
NEEDED = "It would remove ubuntu-desktop, which this computer needs."


@pytest.fixture
def refusing(monkeypatch):
    """A package manager whose plan for anything removes the desktop's metapackage, which AppKata
    refuses to run. Returns what it was told to run."""
    from appkata_core import pkgbackend

    class Refusing(pkgbackend.Backend):
        name, manager, ran = "fake", "apt", []

        def simulate(self, action, names):
            return pkgbackend.Plan(install=list(names) if action == "install" else [], upgrade=list(names) if action == "upgrade" else [],
                                   remove=(list(names) if action == "remove" else []) + ["ubuntu-desktop"])

        def facts(self, names):
            return pkgbackend.Facts()

        def run(self, action, names, progress=None, cancel=None, on_wait=None):
            self.ran.append((action, names))

    Refusing.ran = []
    monkeypatch.setattr(pkgbackend, "backend", lambda: Refusing())
    monkeypatch.setattr(pkgbackend, "installed_version", lambda name, manager=None: "1.0-1")
    monkeypatch.setattr(channels, "enabled", lambda: False)             # none of this machine's package channels
    return Refusing.ran


@pytest.mark.parametrize("road", ["install", "update", "uninstall"])
def test_a_refused_plan_is_shown_in_the_plan_dialog_as_refused(be, refusing, road):
    source(be, published("1.0"))
    if road != "install":
        installed_as(be, "1.0", {**PACKAGE, "verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"})
    shown, toasts = [], []
    be.planConfirm.connect(shown.append)
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    if road == "install":
        be._install_channel(URL, {"channel": "package", "value": "demo"}, "")
    elif road == "update":
        be._install_channel(URL, {}, "", update=True)
    else:
        be.uninstall(URL)
    assert wait(lambda: shown), toasts
    assert not wait(lambda: len(shown) > 1 or toasts, 0.3), (shown, toasts)                 # the dialog, once, and no error line beside it
    assert dict(shown[0]) == {"url": URL, "name": "Demo", "action": "update" if road == "update" else road, "lines": [NEEDED], "refused": True}
    assert refusing == [] and bool(be.db.one("SELECT 1 FROM installs WHERE url=?", (URL,))) == (road != "install")


def test_removing_a_source_with_its_app_says_a_refused_plan_as_an_error_and_removes_nothing(be, refusing):
    # the one road with no plan dialog: the refusal is the error line it was, and the Source stays
    source(be, published("1.0"))
    installed_as(be, "1.0", dict(PACKAGE))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.removeSource(URL, True)
    assert toasts == [("error", NEEDED)] and refusing == []
    assert be.db.one("SELECT 1 FROM sources WHERE url=?", (URL,)) and be.db.one("SELECT 1 FROM installs WHERE url=?", (URL,))


# ---------------------------------------------------------------- Restart AppKata, on Windows (R2.11.5; CR1, #326)
# How it slipped past: no test called restartSelf, or read a record with a pendingSetup, at all. The
# setup's one check was the download's, in install.install, and nothing said what the restart does
# with the file days later. So the tests here are of the whole road from the button: what is
# started, with which words, and what the user is left with when it isn't.

SETUP_BYTES = b"MZ AppKata's next setup"
SETUP_ARGS = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART {} /RELAUNCH=1"


@pytest.fixture
def pending(be, tmp_path, monkeypatch):
    """AppKata installed by its Windows setup, with its next version's setup downloaded, verified and
    waiting for Restart AppKata. `pending(scope, **record)` stores it, and returns what the restart
    did: `started` (each shell_execute), `quits`, `toasts`, and the setup's `file`. The setup that is
    started runs until the test ends, as one that goes on to close AppKata does (`runs`: it is
    running now; `over` ends it, with the exit code `ends`); `answer` is the exit code it ends with
    at once, where the test gives it one, or what Windows said of starting it. `held`: what was open of the file, at each step."""
    import hashlib
    from PySide6.QtWidgets import QApplication
    from appkata_core import APPKATA_REPO, windows
    did = types.SimpleNamespace(started=[], quits=[], toasts=[], file=str(tmp_path / "updates" / "AppKata-9.9.9-setup.exe"), answer=None,
                                signature="NotSigned", runs=threading.Event(), over=threading.Event(), held=[], open=[], ends=0)
    os.makedirs(os.path.dirname(did.file))
    with open(did.file, "wb") as f:
        f.write(SETUP_BYTES)

    def shell_execute(program, args="", elevate=False, wait=True, **how):
        with open(program, "rb") as f:
            did.started.append({"program": program, "bytes": f.read(), "args": args, "elevate": elevate, "wait": wait,
                                "timeout": how.get("timeout"), "held": list(did.open)})
        if isinstance(did.answer, Exception):
            raise did.answer
        if did.answer is None:
            did.runs.set()
            assert did.over.wait(60)
            did.held.append(list(did.open))             # what was still held when the setup ended
            return did.ends
        return did.answer

    open_held = windows.open_held

    def held(file):
        f = open_held(file)
        did.open.append(file)
        close = f.close

        def closed():
            if file in did.open:
                did.open.remove(file)
            close()
        f.close = closed
        return f
    monkeypatch.setattr(windows, "shell_execute", shell_execute)
    monkeypatch.setattr(windows, "open_held", held)
    monkeypatch.setattr(windows, "authenticode", lambda path: (did.signature, ""))
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: did.quits.append(1)))
    be.toast.connect(lambda kind, text: did.toasts.append((kind, text)))
    did.kept = []                               # what was kept and is said as the window opens: a toast that stays (CR1, #912)
    be.toastKept.connect(lambda kind, text, more: did.kept.append((kind, text, more) if more else (kind, text)))     # (a count only where there is one)
    be.windowShown()            # AppKata's window is open, as it is when Restart AppKata is pressed in it (Main.qml tells the backend)

    def store(scope="me", **record):
        rec = {"installer": "inno", "entry": {"hive": "HKLM" if scope == "everyone" else "HKCU", "key": "AppKata_is1"}, "scope": scope,
               "selfSetup": True, "files": [], "links": [], "verified": "checksum", "signer": "", "pendingSetup": did.file,
               "pendingSha256": hashlib.sha256(SETUP_BYTES).hexdigest(), "pendingSignature": "NotSigned", **record}
        be.db.x("INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
                (APPKATA_REPO, "AppKata", "9.9.9", "", os.path.basename(did.file), "exe",
                 json.dumps({k: v for k, v in rec.items() if v is not None}), now()))
        be.reload()
        return did
    yield store
    # Every setup started here ends here, and what it ended with is said here (CR1, #884): the stand-in is let go,
    # the wait for its reason is over, its worker has returned, and the end it queued for the main thread is
    # delivered to this test's backend. Letting the stand-in go was all this did: the worker then waited for a
    # reason (3 seconds, or what the test set) and reported inside whichever test ran next.
    did.over.set()
    be._setup_reason.set()
    for t in threading.enumerate():
        if t.name == "own-setup":
            t.join(timeout=10)
    assert wait(lambda: not be._setup_begun), "a stand-in setup's end was not delivered"


def own_install(be):
    from appkata_core import APPKATA_REPO
    row = be.db.one("SELECT version, record FROM installs WHERE url=?", (APPKATA_REPO,))
    return row["version"], json.loads(row["record"])


@pytest.mark.parametrize("scope, word", [("me", "/CURRENTUSER"), ("everyone", "/ALLUSERS")])
def test_restart_appkata_runs_the_setup_that_was_verified(be, pending, scope, word):
    did = pending(scope)
    be.restartSelf()
    assert wait(did.runs.is_set)
    assert [(s["program"], s["bytes"], s["args"]) for s in did.started] == [(did.file, SETUP_BYTES, SETUP_ARGS.format(word))]
    assert did.quits == [] and [kind for kind, _ in did.toasts] == ["info"]
    assert own_install(be)[0] == "9.9.9" and own_install(be)[1]["pendingSetup"] == did.file     # still the version to restart into


def _another_file(did):
    with open(did.file, "wb") as f:
        f.write(b"MZ another one's setup!")             # as long as the verified one, to the byte
    assert os.path.getsize(did.file) == len(SETUP_BYTES)


def _longer(did):
    with open(did.file, "ab") as f:
        f.write(b"and more")


def _gone(did):
    os.remove(did.file)


def _a_folder(did):
    os.remove(did.file)
    os.mkdir(did.file)


def _signature_changed(did):
    did.signature = "HashMismatch"


def _as_verified(did):
    pass


@pytest.mark.parametrize("record, since, says", [
    ({}, _another_file, "Update not installed: downloaded setup changed after it was checked. Update again"),
    ({}, _longer, "Update not installed: downloaded setup changed after it was checked. Update again"),
    ({}, _gone, "Update not installed: downloaded setup missing. Update again"),
    ({}, _a_folder, "Update not installed: downloaded setup missing. Update again"),
    ({"pendingSha256": None}, _as_verified, "Update not installed: no checksum kept for the downloaded setup. Update again"),
    ({"pendingSha256": ""}, _as_verified, "Update not installed: no checksum kept for the downloaded setup. Update again"),
    ({"pendingSignature": "Valid", "verified": "signed", "signer": "AppKata"}, _as_verified,
     "Update not installed: downloaded setup's digital signature changed after it was checked. Update again"),
    ({}, _signature_changed, "Update not installed: downloaded setup's digital signature changed after it was checked. Update again"),
], ids=["another file", "a longer file", "gone", "a folder", "no checksum kept", "an empty checksum", "no longer signed", "signature broken"])
@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_restart_appkata_runs_no_setup_that_isnt_the_one_verified_and_says_why(be, pending, scope, record, since, says):
    did = pending(scope, **record)
    since(did)
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert did.started == [] and did.quits == []                            # nothing run, and AppKata stays
    assert did.toasts[0][0] == "info" and did.toasts[1][0] == "error" and says == did.toasts[1][1] and "AppKata" not in says
    # ...and "update again" can be done: AppKata is the version that runs again, with no setup waiting
    from appkata_core import __version__
    version, rec = own_install(be)
    assert version == __version__ and not {"pendingSetup", "pendingSha256", "pendingSignature"} & set(rec) and rec["scope"] == scope
    assert not os.path.isfile(did.file)
    own = next(a for a in be._apps if a.get("self"))
    assert not own["restartNeeded"]


def _windows_error(code, text):
    """What Windows' CreateFile raises for `code`, as Python has it there (off Windows an OSError keeps no winerror)."""
    e = PermissionError(13, text)
    e.winerror = code
    return e


def _in_use(did, monkeypatch):
    from appkata_core import windows

    def refused(file):
        if did.signature == "in use":
            raise _windows_error(32, "The process cannot access the file because it is being used by another process")
        return held(file)
    held, did.signature = windows.open_held, "in use"
    monkeypatch.setattr(windows, "open_held", refused)
    return "Update not installed: another program has the downloaded setup open. Restart to try again"


def _no_answer(did, monkeypatch):
    did.signature = ""
    return "Update not installed: downloaded setup's digital signature couldn't be checked. Restart to try again"


@pytest.mark.parametrize("check", [_in_use, _no_answer], ids=["the file is open elsewhere", "the signature check gives no answer"])
@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_restart_appkata_keeps_a_setup_it_couldnt_check_and_runs_it_once_it_can(be, pending, scope, check, monkeypatch):
    # #845's review, U01-4. How it slipped past: #326's tests ask what is run, and each case that runs nothing was
    # written as a changed file. A check that couldn't be made is neither, and nothing asked what became of the file.
    did = pending(scope, pendingSignature="Valid", verified="signed", signer="AppKata")
    says = check(did, monkeypatch)
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert did.started == [] and did.quits == [] and did.toasts[1] == ("error", says)       # not run, and said
    version, rec = own_install(be)                                                          # ...and all of it kept
    assert version == "9.9.9" and (rec["pendingSetup"], rec["pendingSignature"]) == (did.file, "Valid") and os.path.isfile(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    did.signature = "Valid"                                                                 # the next Restart AppKata can check it
    be.restartSelf()
    assert wait(did.runs.is_set)
    assert [s["bytes"] for s in did.started] == [SETUP_BYTES] and did.quits == []


# #845's review, N5. How it slipped past: the test above holds a refusal that clears. One that doesn't was asked
# nowhere, and the fix it tests took every error of the open for the one it was written for. Each of Windows'
# errors for an open is asked here for what becomes of the setup: kept only for the two that pass.
@pytest.mark.parametrize("code, text, kept", [
    (32, "The process cannot access the file because it is being used by another process", True),
    (33, "The process cannot access the file because another process has locked a portion of the file", True),
    (5, "Access is denied", False),
    (225, "Operation did not complete successfully because the file contains a virus or potentially unwanted software", False),
    (None, "Permission denied", False),
])
def test_a_setup_that_can_never_be_opened_is_forgotten_and_offered_again_and_only_one_open_elsewhere_is_kept(be, pending, code, text, kept,
                                                                                                             monkeypatch):
    from appkata_core import __version__, windows

    def refused(file):
        raise _windows_error(code, text) if code else PermissionError(13, text)
    did = pending("everyone")
    monkeypatch.setattr(windows, "open_held", refused)
    for _ in range(2):                                          # the second Restart AppKata, where there is one, says the same
        be.restartSelf()
        assert wait(lambda: len(did.toasts) >= 2 and not be._closing)
        assert did.started == [] and did.quits == []
        version, rec = own_install(be)
        own = next(a for a in be._apps if a.get("self"))
        if kept:
            assert did.toasts[-1] == ("error", "Update not installed: another program has the downloaded setup open. Restart to try again")
            assert version == "9.9.9" and rec["pendingSetup"] == did.file and os.path.isfile(did.file) and own["restartNeeded"]
            del did.toasts[:]
        else:
            # said with Windows' own words for it and no cause that wasn't established, and "update again" can be done
            assert did.toasts[-1] == ("error", f"Update not installed: downloaded setup can't be opened ({text}). Update again")
            assert version == __version__ and "pendingSetup" not in rec and not os.path.isfile(did.file) and not own["restartNeeded"]
            break


# CR1, #890 (seen on the Windows VM). How it slipped past: the test above stands in the open, and every refusal it
# knows is the open's. A lock on a part of the file passes the open and refuses the read, which no test made fail, and
# the stand-in for "a lock violation" (33 at the open) is a case Windows doesn't produce. The class is a refusal at a
# step after the one that was tested, so the read itself fails here, with each error the VM and Windows' table give it.
def _vm_saw():
    return PermissionError(13, "Permission denied")             # a byte-range lock: errno 13, and no Windows code


@pytest.mark.parametrize("error, kept, says", [
    (_vm_saw, True, ""),
    (lambda: _windows_error(33, "The process cannot access the file because another process has locked a portion of the file"), True, ""),
    (lambda: _windows_error(32, "The process cannot access the file because it is being used by another process"), True, ""),
    (lambda: _windows_error(5, "Access is denied"), True, ""),
    (lambda: OSError(5, "Input/output error"), True, "Update not installed: setup not started ([Errno 5] Input/output error). Restart to try again"),
], ids=["errno 13 and no Windows code, as the VM saw", "a lock violation", "a sharing violation", "access denied on a read", "another error of the read"])
def test_a_read_of_the_held_setup_that_windows_refuses_is_a_file_open_in_another_program_and_the_setup_is_kept(be, pending, error, kept, says,
                                                                                                                monkeypatch, caplog):
    from appkata_core import windows
    refuse, read = [True], windows.checked_length

    def checked_length(f, sha256):
        if refuse[0]:
            f.read(1)                                           # the open passed, and the read is where it stops
            raise error()
        return read(f, sha256)
    did = pending("everyone")
    monkeypatch.setattr(windows, "checked_length", checked_length)
    be.restartSelf()
    assert wait(lambda: len(did.toasts) >= 2 and not be._closing)
    assert did.started == [] and did.quits == [] and did.open == []          # nothing run, and the file let go
    assert did.toasts[-1] == ("error", says or "Update not installed: another program has the downloaded setup open. Restart to try again")
    version, rec = own_install(be)                              # kept either way: nothing says it is another file
    assert version == "9.9.9" and rec["pendingSetup"] == did.file and os.path.isfile(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    if not says:
        assert [r.levelname for r in caplog.records if "couldn't be checked and wasn't run" in r.getMessage()] == ["WARNING"]
    refuse[0] = False                                           # the other program is done: the next Restart AppKata runs it
    be.restartSelf()
    assert wait(did.runs.is_set) and [s["bytes"] for s in did.started] == [SETUP_BYTES]


def test_the_requirement_says_what_becomes_of_a_setup_that_couldnt_be_checked():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())
    assert ("A setup AppKata couldn't check just then (another program has the file open, which is Windows' sharing or lock violation "
            "when the file is opened and no other error then, or Windows' refusal of a read once it is open, as for a lock on a part "
            "of it; or Windows' signature check gave no answer for a setup that was signed) is not run either, and is "
            "kept: AppKata stays open and says so, and the setup waits for the next restart.") in said
    assert ("A setup that is gone, can't be opened, or is no longer the file that was verified, is not run: AppKata stays open and "
            "says so, forgets that download, and offers the update again.") in said


@pytest.mark.parametrize("error", [OSError(5, "Access is denied"), RuntimeError("something else")], ids=["Windows' error", "any other"])
def test_restart_appkata_keeps_a_setup_windows_couldnt_start(be, pending, error):
    did = pending("me")
    did.answer = error
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert len(did.started) == 1 and did.quits == [] and did.toasts[1:] == [("error", f"Update not installed: setup not started ({error}). Restart to try again")]
    assert str(OSError(5, "Access is denied")) == "[Errno 5] Access is denied"
    assert own_install(be)[0] == "9.9.9" and own_install(be)[1]["pendingSetup"] == did.file and os.path.isfile(did.file)


# ---------------------------------------------------------------- ...for Everyone, without administrator rights of AppKata's asking (CR1, #593)
# How it slipped past: /RELAUNCH and the setup's [Run] line were in no test, and the VM run installs
# for Just me alone, where nothing is elevated. What the two halves need of each other (the setup's
# runasoriginaluser has a user to go back to only when the setup itself asked Windows for
# administrator rights) was written in neither.

@pytest.mark.parametrize("scope, word", [("me", "/CURRENTUSER"), ("everyone", "/ALLUSERS")])
def test_restart_appkata_starts_its_setup_as_the_user_so_the_new_appkata_is_no_administrator(be, pending, scope, word):
    did = pending(scope)
    be.restartSelf()
    assert wait(did.runs.is_set)
    assert [(s["elevate"], s["args"]) for s in did.started] == [(False, SETUP_ARGS.format(word))] and did.quits == []
    # the other half, in the setup: it may raise itself when its command line says so, and it starts the
    # new AppKata as the user who started it
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        iss = f.read().splitlines()
    assert "PrivilegesRequired=lowest" in iss
    assert "commandline" in next(line for line in iss if line.startswith("PrivilegesRequiredOverridesAllowed=")).split("=")[1].split()
    relaunch = [line for line in iss if line.startswith("Filename:") and "Check: WantRelaunch" in line]
    assert len(relaunch) == 1 and "runasoriginaluser" in relaunch[0].split("Flags:")[1].split(";")[0].split()


# ---------------------------------------------------------------- ...and a prompt of Windows' that is declined (R15.2; CR1, #638)
# How it slipped past: shell_execute says a declined prompt by what it returns (1223), where every
# other failure to start is an OSError, and restartSelf read only the errors.

def test_restart_appkata_stays_open_when_windows_prompt_for_the_setup_is_declined(be, pending):
    did = pending("everyone")
    did.answer = 1223
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert len(did.started) == 1 and did.quits == []                        # asked once, told no: AppKata stays
    assert did.toasts[1:] == [("error", "Update not installed: Windows' prompt declined. Restart to try again")]
    assert own_install(be)[0] == "9.9.9" and own_install(be)[1]["pendingSetup"] == did.file and os.path.isfile(did.file)
    did.answer = None                                                       # ...and the next restart runs the same setup
    be.restartSelf()
    assert wait(did.runs.is_set)
    assert len(did.started) == 2 and did.started[1]["bytes"] == SETUP_BYTES and did.quits == []


# ---------------------------------------------------------------- ...and a prompt of the setup's own, declined after AppKata had quit (CR1, #638)
# How it slipped past: #593 moved the Everyone prompt from AppKata's start of the setup into the setup
# itself, which asks once it runs, and AppKata quit as soon as the setup had started: the answer #638
# had AppKata read was no longer AppKata's to get, and no test ran a setup past its start. The class is
# a setup that ends having installed nothing, whatever stopped it (a declined prompt, a refusal of its
# own, a failure): AppKata no longer quits itself. It stays until the setup closes it (Restart Manager,
# once the setup is allowed and about to replace files: the Windows VM shows that half), and a setup
# that ends with AppKata still open installed nothing, which AppKata says.

@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_restart_appkata_stays_open_for_its_setup_to_close_it_and_starts_nothing_meanwhile(be, slow, pending, scope):
    did = pending(scope)
    be.restartSelf()
    assert wait(did.runs.is_set)
    # the setup's first process is waited for (it lives until the whole setup has ended), however long
    assert [(s["wait"], s["timeout"]) for s in did.started] == [(True, float("inf"))]
    assert did.quits == [] and slow.quits == []                 # AppKata doesn't quit: the setup closes it
    assert did.toasts == [("info", "Update starting: the app closes while it installs, and opens again.")]
    be._install(URL, "")                                        # nothing starts under a setup that is about to close AppKata
    assert not wait(lambda: slow.at(URL), 0.3) and be._closing
    be.restartSelf()                                            # and no second setup beside the first
    assert not wait(lambda: len(did.started) > 1, 0.3) and len(did.toasts) == 1
    # the file is held as it was verified from before the setup starts until it has ended (CR1, #326)
    assert did.started[0]["held"] == [did.file] and did.open == [did.file]
    did.over.set()
    assert wait(lambda: did.held == [[did.file]] and did.open == [])


# ---------------------------------------------------------------- ...and a Quit while the setup runs (R1.7.3; CR1, #326; #845's review, B1)
# How it slipped past: #638 has AppKata stay open while its setup runs, and #326's hold is a thread's of
# that AppKata. The tests of each end with the setup's end; none quit AppKata in between, where Quit read
# two lists the setup is in neither of. The class is a quit under work this process holds something for:
# every road a quit comes by is asked here, the user's (the question, then the wait) and the one that
# must not wait, which is the setup's own close of AppKata.

@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_a_quit_while_appkatas_setup_runs_asks_first_and_keeps_the_setup_held_until_it_has_ended(be, slow, pending, scope, monkeypatch):
    from PySide6.QtWidgets import QApplication
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.05)
    did = pending(scope)
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: did.quits.append(list(did.open))))
    asks = []
    be.busyChanged.connect(lambda: asks.append(be.quitAsks))
    assert not be.quitAsks and be.finishing == []
    be.restartSelf()
    assert wait(did.runs.is_set)
    # Quit (⋮, the tray, the shortcut) asks "Quit while installing?" from the moment the setup is started, and lists it
    assert asks == [True] and be.quitAsks and be.finishing == ["AppKata's update (Installing…)"]
    be.quitConfirmed({})                                        # Quit AppKata, in that dialog
    assert slow.hidden == [1]                                   # the window closes; AppKata, and its hold on the file, stay
    assert not wait(lambda: did.quits, 0.4) and did.open == [did.file] and be._closing
    did.over.set()                                              # the setup ends, having closed nothing
    assert wait(lambda: did.quits)
    assert did.quits == [[]] and did.held == [[did.file]]       # held to the setup's end, and AppKata quit only after it
    assert not be.quitAsks and be.finishing == []


# #845's review, U04b2-2. How it slipped past: every test of a Quit under the setup ends the setup with the
# reason's wait cut to nothing, so "the setup runs" and "AppKata waits for the setup's reason" were never apart
# long enough to be asked about. Here the wait is long, and each thing that reads the setup's state is asked in it.
@pytest.mark.parametrize("code", [7, 5], ids=["a refusal, whose reason may come", "any other end"])
def test_a_setup_that_has_ended_is_nothing_a_quit_asks_about_or_waits_for(be, slow, pending, code, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="appkata")
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.ends = code
    be.restartSelf()
    assert wait(did.runs.is_set) and be.quitAsks and be._quit_waits() == ["AppKata's update"]
    did.over.set()                                              # the setup's process ends; its reason, if it has one, isn't here yet
    assert wait(lambda: not be.quitAsks)
    assert be.finishing == [] and be._quit_waits() == [] and did.open == []      # nothing listed, nothing held
    assert f"AppKata's setup ended with exit code {code} and this AppKata is still open" in caplog.messages
    assert be._closing and len(slow.toasts) == 1                # what it ended with isn't said yet, and no install starts
    be.restartSelf()                                            # ...nor a second setup beside the wait
    assert not wait(lambda: len(did.started) > 1, 0.3)
    assert "setupNote" not in own_install(be)[1]
    be.quitConfirmed({})                                        # a Quit now (Main.qml quits without asking) goes at once
    assert did.quits == [1] and slow.hidden == []
    # ...before what the setup ended with was said, so that is kept for the next start (#845's walk thru, N2)
    assert own_install(be)[1]["setupNote"] == _exit_says(code)


def test_a_quit_that_waits_for_appkatas_setup_goes_when_the_setup_ends_and_not_after_the_wait_for_its_reason(be, slow, pending, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.ends = 7
    be.restartSelf()
    assert wait(did.runs.is_set)
    be.quitConfirmed({})
    assert slow.hidden == [1] and not wait(lambda: did.quits, 0.3)
    began = time.monotonic()
    did.over.set()
    assert wait(lambda: did.quits == [1], 3) and time.monotonic() - began < 3


def test_the_close_appkatas_setup_asks_for_waits_for_no_setup(be, pending):
    # Restart Manager's close of AppKata comes in as any quit nothing asked about does (app.py, aboutToQuit):
    # were it to wait for the setup, the setup would wait for AppKata and AppKata for the setup
    did = pending("everyone")
    be.restartSelf()
    assert wait(did.runs.is_set)
    began = time.monotonic()
    be.finish_installs()
    assert time.monotonic() - began < 2 and did.open == [did.file] and did.quits == []


def test_a_quit_that_waited_for_appkatas_setup_leaves_what_the_setup_was_stopped_for_done(be, slow, pending, monkeypatch):
    # a setup that isn't the file verified is forgotten on the way out too, and AppKata still quits
    did = pending("me")
    held = threading.Event()
    start = __import__("appkata_core.install", fromlist=["x"]).start_own_setup

    def start_own_setup(rec, args):
        assert held.wait(20)
        return start(rec, args)
    monkeypatch.setattr(__import__("appkata_core.install", fromlist=["x"]), "start_own_setup", start_own_setup)
    be.restartSelf()
    assert be.quitAsks                                          # before the worker has opened the file: no moment a Quit slips through
    be.quitConfirmed({})
    _another_file(did)
    held.set()
    assert wait(lambda: did.quits == [1])
    assert did.started == [] and not os.path.isfile(did.file) and "pendingSetup" not in own_install(be)[1]


# CR1, #882 (the owner's decision: a confirmed Quit wins over the setup's relaunch). How it slipped past: the Quit
# under a setup was tested up to the setup's end with AppKata still open, and a setup that installs ends this
# AppKata and starts another, which no test ran. The class is what the user last asked for lost across a restart
# they didn't ask for, so both sides are asked: what the quitting AppKata leaves, and what each kind of start does
# with it, the setup's own run as a process.
# A user the system has no name for: no entry in the password database, and no name in the environment (a
# container run as a bare uid, as CI's was until scripts/lib-tier1.sh gave tier 1's user an entry). The start is
# made in a process whose `pwd` answers as it does there.
_NO_NAME = ("import pwd, runpy, sys\n"
            "def none(uid): raise KeyError(f'getpwuid(): uid not found: {uid}')\n"
            "pwd.getpwuid = none\n"
            "sys.argv[0] = 'appkata'\n"
            "runpy.run_module('appkata.app', run_name='__main__')\n")
_NAMES = ("LOGNAME", "USER", "LNAME", "USERNAME")              # where getpass looks before the password database


def _starts(tmp_path, *args, named=True, meanwhile=None):
    """A start of AppKata as its own process, on the test's data folder: how it ended, or None when it was
    still running after 30 s. `meanwhile`: called once the process is started; the event loop of this
    process runs until the start has ended, for a test that is the running AppKata it hands over to."""
    import subprocess
    import sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "QT_QPA_PLATFORM": "offscreen"}
    if not named:
        env = {k: v for k, v in env.items() if k not in _NAMES}
    cmd = [sys.executable, *(["-m", "appkata.app"] if named else ["-c", _NO_NAME]), *args, "--data-dir", str(tmp_path)]
    if meanwhile is not None:
        with subprocess.Popen(cmd, env=env, cwd=here, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as ran:
            meanwhile(ran)
            ended = wait(lambda: ran.poll() is not None, 30)
            if not ended:
                ran.kill()
            ran.stdout, ran.stderr = ran.communicate()
        return ran if ended else None
    try:        # an AppKata that opens runs until it is quit: a start that opens nothing ends by itself
        return subprocess.run(cmd, env=env, cwd=here, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return None


def test_a_quit_confirmed_while_appkatas_setup_runs_wins_over_the_setups_start_of_the_new_version(be, slow, pending, tmp_path, monkeypatch):
    from appkata import app, backend
    did = pending("everyone")
    be.restartSelf()
    assert wait(did.runs.is_set) and "quitWaited" not in own_install(be)[1]
    be.quitConfirmed({})                                        # Quit AppKata, in "Quit while installing?"
    assert slow.hidden == [1] and own_install(be)[1]["quitWaited"] is True     # the record says a Quit waits for the setup
    # The setup installs: it closes this AppKata (Restart Manager), replaces its files and starts the new version,
    # as appkata.iss's [Run] does with /RELAUNCH=1. That start opens nothing and ends, and the note is gone.
    ran = _starts(tmp_path, "--after-update")
    assert ran is not None, "the setup's start of the new version opened an AppKata, which was still running after 30 s"
    assert ran.returncode == 0, ran.stderr
    version, rec = own_install(be)
    assert "quitWaited" not in rec and (version, rec["pendingSetup"]) == ("9.9.9", did.file)    # nothing else of the record touched
    logs = "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))
    assert "AppKata's setup installed this version after a Quit that waited for it: not opening" in logs
    # ...once: with no note the same start is a plain one, which opens AppKata
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    assert not app.quit_kept_over_update()
    backend.note_quit_waited(be.db, True)
    assert app.quit_kept_over_update() and not app.quit_kept_over_update()
    assert app.parser().parse_known_args(["--after-update"])[0].after_update and not app.parser().parse_known_args([])[0].after_update
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "appkata", "app.py"), encoding="utf-8") as f:
        main = f.read().split("def main(")[1]
    # main() asks before it hands over or opens anything
    assert main.index("if a.after_update and not a.tour and quit_kept_over_update():") < main.index("QApplication(") < main.index("one_at_a_time(")
    did.over.set()
    assert wait(lambda: did.quits == [1])


@pytest.mark.parametrize("then", ["Keep AppKata open", "the setup installs nothing and AppKata is started again", "no Quit"])
def test_only_the_setups_own_start_after_a_quit_that_waited_opens_no_window(be, slow, pending, then, monkeypatch):
    from appkata import backend
    did = pending("everyone")
    did.ends = 5
    be.restartSelf()
    assert wait(did.runs.is_set)
    if then == "no Quit":
        assert "quitWaited" not in own_install(be)[1] and not backend.take_quit_waited(be.db)
        return
    be.quitConfirmed({})
    assert own_install(be)[1]["quitWaited"] is True
    if then == "Keep AppKata open":
        be.keepOpen()                                           # the Quit is cancelled, and the note with it (R1.7.3)
        assert "quitWaited" not in own_install(be)[1] and not backend.take_quit_waited(be.db)
        return
    did.over.set()                                              # the setup ends with exit code 5: AppKata quits, the note still there
    assert wait(lambda: did.quits == [1]) and own_install(be)[1]["quitWaited"] is True
    be._ensure_self()                                           # the next start, the user's, which opens AppKata: the note is dropped
    version, rec = own_install(be)
    assert "quitWaited" not in rec and (version, rec["pendingSetup"]) == ("9.9.9", did.file) and "(exit code 5)" in rec["setupNote"]


def test_the_setup_starts_the_version_it_installed_as_its_own_start_and_the_requirement_says_what_that_start_does():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        iss = f.read().splitlines()
    relaunch = [line for line in iss if line.startswith("Filename:") and "Check: WantRelaunch" in line]
    # ...on the data folder of the AppKata that started the setup (DataDirArgument; tests/test_windows.py has that half)
    assert relaunch == ['Filename: "{app}\\appkata.exe"; Parameters: "--after-update{code:DataDirArgument}"; Flags: nowait runasoriginaluser; Check: WantRelaunch']
    # a setup run by hand opens AppKata as a plain start, from its last page
    assert [line for line in iss if line.startswith("Filename:") and "--after-update" not in line] == [
        'Filename: "{app}\\appkata.exe"; Description: "Open AppKata"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: not WantRelaunch']
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("When the setup such a Quit waits for installs, the Quit wins over the setup's start of the new version: AppKata notes in "
            "its record that a Quit waits (**Keep AppKata open**, R1.7.3, takes the note back), the setup starts the new version with "
            "`--after-update`, and a start with that argument that finds the note opens no window and ends, so AppKata is updated and "
            "closed. Every start drops the note.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# #845's review, N2. How it slipped past: each way a setup installs nothing was tested with AppKata staying, where
# "stays open and says so" holds, and the Quit that waits was tested with a setup that ends well. The two were
# never crossed. Here every end that installs nothing meets a waiting Quit, and each is asked what it leaves.
def _changed(did, monkeypatch):
    _another_file(did)
    says = "Update not installed: downloaded setup changed after it was checked. Update again"
    return "WARNING", "AppKata's downloaded setup wasn't run: " + says, False, says


def _file_gone(did, monkeypatch):
    _gone(did)
    says = "Update not installed: downloaded setup missing. Update again"
    return "WARNING", "AppKata's downloaded setup wasn't run: " + says, False, says


def _no_checksum(did, monkeypatch):       # the record as the test stored it: with no SHA-256 of the setup
    says = "Update not installed: no checksum kept for the downloaded setup. Update again"
    return "WARNING", "AppKata's downloaded setup wasn't run: " + says, False, says


def _open_elsewhere(did, monkeypatch):
    says = _in_use(did, monkeypatch)
    return "WARNING", "couldn't be checked and wasn't run", True, says


def _exit_says(code, scope="everyone"):
    """What AppKata says of a setup that ended with this exit code and installed nothing (R2.11.5; CR1, #910): written
    out here, each code's own words, and not made by the backend's function."""
    if code != 2:
        return f"Update not installed: setup failed (exit code {code}). Restart to try again"
    if scope == "everyone":
        return "Update not installed: Windows' prompt declined or setup cancelled (exit code 2). Restart to try again"
    return "Update not installed: setup cancelled (exit code 2). Restart to try again"


# #845's review, U07-3 and P4-3 (the owner's decision A: decisions-walk-1224.md, item 27). How they slipped past:
# N2's tests make a Quit before the setup ends or after it, each through quitConfirmed, and QApplication.quit is
# stood in for, so no test went the road every real quit takes (aboutToQuit, finish_installs) and none made the
# quit that never passes quitConfirmed. The class is a quit that goes before what the setup ended with was said,
# so each such quit is made here and then taken down that road, as app.py does: what is in the record is asked.
@pytest.mark.parametrize("code", [5, 7])
@pytest.mark.parametrize("quit_by", ["a Quit that asks nothing, or the session's end", "a Quit confirmed as the setup ends",
                                     "a Quit confirmed after it", "a Quit that waited for it"])
def test_whatever_quits_appkata_before_it_said_what_its_setup_ended_with_that_is_kept_for_the_next_start(be, slow, pending, code, quit_by, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.ends = code
    be.restartSelf()
    assert wait(did.runs.is_set)
    if quit_by == "a Quit that waited for it":
        be.quitConfirmed({})
    if quit_by == "a Quit confirmed as the setup ends":
        # the order of the two threads that kept nothing: quitConfirmed has counted the setup as running, and
        # before it says that a Quit waits, the setup ends and its worker has asked whether one does
        counts, once = be._quit_waits, []

        def _quit_waits():
            waits = counts()
            if not once:
                once.append(waits)
                did.over.set()
                began = time.monotonic()
                while be._setup_runs and time.monotonic() - began < 10:
                    time.sleep(0.01)
            return waits
        monkeypatch.setattr(be, "_quit_waits", _quit_waits)
        be.quitConfirmed({})
        assert once == [["AppKata's update"]] and not be._setup_runs
    else:
        did.over.set()                                          # the setup's process ends: AppKata waits for its reason
        assert wait(lambda: not be._setup_runs and not be.quitAsks)
    if quit_by == "a Quit confirmed after it":
        be.quitConfirmed({})
    if quit_by != "a Quit that asks nothing, or the session's end":     # that one is Qt.quit() itself (Main.qml, requestQuit)
        assert wait(lambda: did.quits == [1])
    be.finish_installs()                                        # every quit's road (app.py: aboutToQuit, closing)
    assert own_install(be)[1]["setupNote"] == _exit_says(code)
    be._setup_reason.set()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "qml", "Main.qml"), encoding="utf-8") as f:
        assert "if (backend.quitAsks) { win.show(); win.raise(); confirm.ask(\"quit\", {}) } else Qt.quit()" in f.read()
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("It keeps the setup's exit code, when it isn't 0, the same way whenever it quits after the setup has ended and before it has said so, "
            "whatever quit it (a Quit in the wait for the setup's reason, which asks nothing; the session's end)."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


@pytest.mark.parametrize("what", ["the setup's own reason is in", "the setup installed (exit code 0)", "the setup still runs: it is closing AppKata",
                                  "it was said in the window"])
def test_a_quit_keeps_no_exit_code_when_there_is_none_to_say_or_more_was_said(be, slow, pending, what, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.2 if what == "it was said in the window" else 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.ends = 0 if "exit code 0" in what else 3
    be.windowShown()
    be.restartSelf()
    assert wait(did.runs.is_set)
    if "still runs" not in what:
        did.over.set()
        assert wait(lambda: not be._setup_runs)
    if "own reason" in what:
        be.setupStopped("other-account")                        # said in the window, which is open
    if what == "it was said in the window":
        assert wait(lambda: not be._setup_begun) and "(exit code 3)" in slow.toasts[-1][1]
    be.finish_installs()
    assert "setupNote" not in own_install(be)[1]
    did.over.set(), be._setup_reason.set()


# PR #970's review, P1-11: three lines of the kept note that no test failed without. How they slipped past: each test
# of a kept note kept one kind of note, once, and the exit code 0 case above asserts before the setup's worker has
# said anything. The class is a line whose removal no test sees, so each is given the one case that needs it (the
# third of them, the kind dropped when an update is adopted, is asked where adoption is: started_again's test).
def test_a_later_note_is_said_as_its_own_kind_whatever_kind_the_note_before_it_was(be, pending, slow):
    from appkata import backend
    pending("everyone")
    assert backend.keep_setup_note(be.db, "Restart to finish update", "info")
    assert backend.keep_setup_note(be.db, "Update not installed: setup failed (exit code 5). Restart to try again")
    assert "setupNoteKind" not in own_install(be)[1]            # the earlier note's kind went with the earlier note
    be.windowShown()
    assert slow.kept == [("error", "Update not installed: setup failed (exit code 5). Restart to try again")]


def test_a_quit_that_waited_for_a_setup_that_installed_keeps_nothing_and_says_nothing(be, slow, pending, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.05)
    did = pending("everyone")
    did.ends = 0
    be.windowShown()
    be.restartSelf()
    assert wait(did.runs.is_set)
    be.quitConfirmed({})                                        # Quit AppKata: it waits for the setup, with the window closed
    be.windowHidden()
    del slow.toasts[:]                                          # "Update starting…"
    did.over.set()                                              # the setup ends with exit code 0, and the Quit goes ahead
    assert wait(lambda: did.quits == [1] and not be._setup_begun)      # ...and the worker has said what it had to: nothing,
    assert not wait(lambda: slow.toasts or slow.kept, 0.2)      # since the next start is the restart "Restart to finish update" asks for
    assert "setupNote" not in own_install(be)[1] and "setupNoteKind" not in own_install(be)[1]


def _not_started(did, monkeypatch):
    did.answer = OSError(5, "Access is denied")
    return ("WARNING", "Windows couldn't start AppKata's setup: [Errno 5] Access is denied", True,
            "Update not installed: setup not started ([Errno 5] Access is denied). Restart to try again")


def _prompt_declined(did, monkeypatch):
    did.answer = 1223
    return ("INFO", "Windows' prompt for AppKata's setup was declined; not restarting", True,
            "Update not installed: Windows' prompt declined. Restart to try again")


def _ended_with_5(did, monkeypatch):
    did.answer = 3      # (not 4 or 5, a setup that stopped while it installed: it says why itself, and is waited for: #869)
    return ("INFO", "AppKata's setup ended with exit code 3 and this AppKata is still open", True,
            "Update not installed: setup failed (exit code 3). Restart to try again")


def _ended_with_0(did, monkeypatch):
    # It installed, and left AppKata open: said as every other end is, and as no error (#845's review, P5-2; CR1, #916)
    did.answer = 0
    return ("WARNING", "AppKata's setup ended with exit code 0 and didn't close this AppKata", True, "Restart to finish update")


# #845's walk thru, N2 (B), and pass 3's P3-2. The App log was all a Quit that waited left, and for three ends
# (the file gone, no checksum kept, changed after the check) it had what became of the setup and not why: the
# test asked for one line of the log per end, and for those the line it asked for names no cause. Each end is
# asked here for its cause in the log and for the sentence kept for the next start, in the record, beside the setup.
@pytest.mark.parametrize("ends", [_changed, _file_gone, _no_checksum, _open_elsewhere, _not_started, _prompt_declined, _ended_with_5],
                         ids=["changed after the check", "gone", "no checksum kept", "open in another program", "Windows couldn't start it",
                              "Windows' prompt declined", "its own exit code"])
def test_a_quit_that_waited_for_a_setup_that_installed_nothing_is_kept_and_the_app_log_says_why(be, slow, pending, ends, monkeypatch, caplog):
    import logging
    from appkata_core import install
    caplog.set_level(logging.INFO, logger="appkata")
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did, held, start = pending("everyone", **({"pendingSha256": None} if ends is _no_checksum else {})), threading.Event(), install.start_own_setup

    def start_own_setup(rec, args):
        assert held.wait(20)
        return start(rec, args)
    monkeypatch.setattr(install, "start_own_setup", start_own_setup)
    be.restartSelf()
    be.quitConfirmed({})
    assert slow.hidden == [1] and did.quits == []
    del slow.toasts[:]
    level, logged, kept, says = ends(did, monkeypatch)
    held.set()
    assert wait(lambda: did.quits == [1], 4)                    # the Quit is kept: AppKata goes, and no window comes back for it
    assert slow.asked == [] and slow.hidden == [1]
    assert [r.levelname for r in caplog.records if logged in r.getMessage()] == [level]     # ...and the App log has why
    version, rec = own_install(be)
    assert (rec.get("pendingSetup") == did.file and os.path.isfile(did.file) and version == "9.9.9") == kept   # there at the next start
    # what it would have said is in no toast of a window that is closed: it is kept, beside the setup, for the next start
    assert slow.toasts == [] and rec["setupNote"] == says
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("When the setup such a Quit waits for installs nothing, for any of the reasons below, the Quit is kept: AppKata quits, "
            "with why nothing was installed in the App log (R14.2) and said in no window, and what is said below of the setup's "
            "file holds, so a setup that still waits is there at the next start. AppKata keeps what it would have said in its "
            "record, beside the setup, and says it once when its window next opens after a start; then it is dropped."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# #845's walk thru, N2 (B): the other half, the next start. The window itself is asked, over a real backend, as #885's
# test asks it: what was kept is said when the window opens, once, and is in the record no longer.
def _main_window(be):
    from PySide6 import QtQuick  # noqa: F401
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", True), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(os.path.join(here, "src", "appkata", "qml", "Main.qml")))
    return engine, engine.rootObjects()[0]


def _close_main_window(engine, win):
    from PySide6.QtCore import QCoreApplication, QEvent
    win.hide()
    win.deleteLater(), engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def test_why_a_setup_installed_nothing_is_said_once_when_the_window_next_opens_and_then_dropped(be, pending, caplog):
    import logging
    from appkata import backend
    caplog.set_level(logging.INFO, logger="appkata")
    did = pending("everyone")
    says = "Update not installed: open in another account. Quit it there, then Restart to try again"
    engine, win = _main_window(be)
    try:
        win.show()                                              # a start with nothing kept says nothing
        assert not wait(lambda: did.toasts, 0.2)
        win.hide()
        assert backend.keep_setup_note(be.db, "an earlier one") and backend.keep_setup_note(be.db, says)    # the latest is the one kept
        assert own_install(be)[1]["setupNote"] == says
        win.show()                                              # as a start does (app.py, show_window), or the tray's Open AppKata
        assert wait(lambda: did.kept) and did.kept == [("error", says)] and did.toasts == []     # as a toast that stays (CR1, #912)
        version, rec = own_install(be)
        assert "setupNote" not in rec and (version, rec["pendingSetup"]) == ("9.9.9", did.file)     # dropped, and the setup still waits
        assert "said as the window opens, why AppKata's setup installed nothing: " + says in caplog.messages
        win.hide(), win.show()
        assert not wait(lambda: len(did.kept) > 1 or did.toasts, 0.2)       # once
    finally:
        _close_main_window(engine, win)


# #845's review, U07-7 (the owner's decision A: decisions-walk-1224.md, item 29). How it slipped past: N2 asked
# where the user is told under a Quit that waits, and kept the sentence by that one state (_quitting); every test of
# a setup's end without a Quit ran over a backend alone, where a toast emitted is a toast seen. The class is a thing
# said where nobody can see it, so the window itself is asked here, over a real backend: closed to the tray when each
# end of the setup comes, it must show nothing then, hold the sentence, and say it once when it is opened again.
# CR1, #916 (pass 5's P5-2): the test listed eight ends, and the ninth, exit code 0 with AppKata left open, emitted
# its toast itself and so kept nothing. How it slipped past: the list was made of the ends that say why nothing was
# installed, by hand. The class is an end of the setup that says something by a road of its own, so the list below is
# held to every branch of _say_setup_end that says anything (the test after this one counts them in the source).
@pytest.mark.parametrize("ends", [_changed, _file_gone, _no_checksum, _open_elsewhere, _not_started, _prompt_declined, _ended_with_5,
                                  _ended_with_0, "its own reason"],
                         ids=["changed after the check", "gone", "no checksum kept", "open in another program", "Windows couldn't start it",
                              "Windows' prompt declined", "its own exit code", "exit code 0", "its own reason"])
def test_why_a_setup_installed_nothing_while_the_window_is_closed_to_the_tray_is_kept_and_said_when_it_is_next_opened(be, slow, pending, ends, monkeypatch, caplog):
    import logging
    from appkata_core import install
    caplog.set_level(logging.INFO, logger="appkata")
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20 if ends == "its own reason" else 0.1), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did, held, start = pending("everyone", **({"pendingSha256": None} if ends is _no_checksum else {})), threading.Event(), install.start_own_setup

    def start_own_setup(rec, args):
        assert held.wait(20)
        return start(rec, args)
    monkeypatch.setattr(install, "start_own_setup", start_own_setup)
    engine, win = _main_window(be)
    try:
        win.show()
        be.restartSelf()                                        # Restart AppKata, in the window...
        win.hide()                                              # ...which is then closed to the tray (R1.7.1): no Quit
        assert wait(lambda: not win.isVisible()) and not be.quit_asked()
        del slow.toasts[:]
        if ends == "its own reason":
            did.answer, says = 7, install.SETUP_STOPPED["other-account"]
            held.set()
            assert wait(lambda: not be._setup_runs)
            be.setupStopped("other-account")                    # the slot alone: app.py's from_other opens the window first, below
        else:
            says = ends(did, monkeypatch)[3]
            held.set()
        assert wait(lambda: not be._setup_begun)
        assert not wait(lambda: slow.toasts, 0.2) and did.quits == []       # nothing said in a window nobody sees, and AppKata stays
        kind = "info" if ends is _ended_with_0 else "error"     # an update that is installed is no error
        assert own_install(be)[1]["setupNote"] == says and own_install(be)[1].get("setupNoteKind") == (None if kind == "error" else kind)
        assert ("AppKata's window is closed: said when it next opens, "
                + ("why its setup installed nothing" if kind == "error" else "what its setup ended with")) in caplog.messages
        win.show()                                              # the tray's Open AppKata, or a second start
        assert wait(lambda: slow.kept) and slow.kept == [(kind, says)] and slow.toasts == []
        assert "setupNote" not in own_install(be)[1] and "setupNoteKind" not in own_install(be)[1]
        win.hide(), win.show()
        assert not wait(lambda: len(slow.kept) > 1 or slow.toasts, 0.2)     # once
    finally:
        _close_main_window(engine, win)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("A window closed to the tray (R1.7.1) is no window to say it in either: wherever AppKata stays open and says so, below, "
            "with its window closed, what it says is kept the same way and said once when the window is next opened."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# PR #970's review, P2-4 (a regression of V6's fix). What a Quit stopped was taken out of its list before the
# record's note was read and rewritten, so when that raised (a busy database, an I/O error) the names were in no
# variable any more and "<app>: Cancelled by app quit" was said at no opening. How it slipped past: the test of the
# one message had a database that always answered. The class is something kept to be said once, given up before the
# step that can fail. So each call of the database's on that road is made to raise here: what the Quit stopped is
# said all the same, the record's note stays for the next opening, and nothing raises into the window's slot.
@pytest.mark.parametrize("fails", ["one", "change_record"])
def test_what_a_quit_stopped_is_said_as_the_window_opens_though_the_records_note_cant_be_taken(be, pending, slow, monkeypatch, fails):
    import sqlite3
    from appkata import backend
    pending("everyone")
    says = "Update not installed: setup failed (exit code 5). Restart to try again"
    assert backend.keep_setup_note(be.db, says)
    be.windowHidden()
    be._say_stopped("Demo: Cancelled by app quit")
    assert be._stopped_said == ["Demo: Cancelled by app quit"] and slow.kept == []

    def busy(*a, **kw):
        raise sqlite3.OperationalError("database is locked")
    with monkeypatch.context() as m:
        m.setattr(be.db, fails, busy)
        be.windowShown()
    assert slow.kept == [("info", "Demo: Cancelled by app quit")] and be._stopped_said == []
    assert own_install(be)[1]["setupNote"] == says              # not said, so not taken: the next opening says it
    be.keptToastClosed()                                        # (the first message closed: one still on screen would only count the next, R5.5.1)
    be.windowHidden(), be.windowShown()
    assert slow.kept[1:] == [("error", says)] and "setupNote" not in own_install(be)[1]


# CR1, #912 (the owner's decision A, walk thru of Dec 27). On the VM the reason kept for the next start was a toast like
# any other: gone 4.5 s after a window that was still opening, the only telling of why the update didn't install, and
# dropped from the record by then. And a minimized window counted as open, so a reason that came then was a toast
# nobody saw (#845's round 4). How it slipped past: every test of what is said as the window opens read the backend's
# signal, where a toast emitted is a toast seen, for as long as the test looks. The class is a thing said where or
# when nobody can see it, so the window's own toasts are asked here: what was kept stays until it is closed, beside
# a toast of now that goes by itself, and a minimized window is told nothing until it is back.
def test_what_was_kept_is_said_as_a_toast_that_stays_until_it_is_closed_and_a_minimized_window_is_no_window(be, pending, slow):
    from PySide6.QtCore import QObject, QPoint, Qt
    from PySide6.QtTest import QTest
    from appkata import backend
    pending("everyone")
    says = "Update not installed: setup failed (exit code 5). Restart to try again"
    assert backend.keep_setup_note(be.db, says)
    engine, win = _main_window(be)
    try:
        kept, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        assert kept.property("stays") and not now_.property("stays")
        win.show()                                              # a start: what was kept is said...
        assert wait(lambda: kept.property("opacity") == 1) and (kept.property("kind"), kept.property("text")) == ("error", says)
        assert not kept.property("hiding") and slow.kept == [("error", says)] and slow.toasts == []      # ...by no timer: it stays
        be.toast.emit("info", "Demo 1.0 installed.")            # a toast about now is beside it, and goes by itself
        assert wait(lambda: now_.property("opacity") == 1) and now_.property("hiding") and now_.property("text") == "Demo 1.0 installed."
        assert kept.property("opacity") == 1 and kept.property("text") == says and not kept.property("hiding")
        assert abs(kept.property("y") - now_.property("y")) >= now_.property("height")        # neither covers the other
        middle = QPoint(int(kept.property("x") + kept.property("width") / 2), int(kept.property("y") + kept.property("height") / 2))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, middle)     # a click on its text closes nothing...
        assert not wait(lambda: kept.property("opacity") < 1, 0.3) and be._kept_shown == ("error", says)
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _toast_x(kept))    # ...its x does, as any toast's
        assert wait(lambda: kept.property("opacity") == 0 and be._kept_shown is None)
        # a minimized window: what comes then is kept, as for one closed to the tray, and said when the window is back
        win.showMinimized()
        assert wait(lambda: not be._window_open)
        be._tell("Update not installed: Windows' prompt declined. Restart to try again")
        assert own_install(be)[1]["setupNote"].startswith("Update not installed: Windows' prompt declined") and len(slow.kept) == 1
        win.showNormal()
        assert wait(lambda: len(slow.kept) == 2 and kept.property("opacity") == 1) and "setupNote" not in own_install(be)[1]
        assert kept.property("text") == "Update not installed: Windows' prompt declined. Restart to try again" and not kept.property("hiding")
        # ...with what a Quit stopped while nobody saw the window (PR #970's VM run, V6), as a count on the one message:
        # the one still on screen keeps its text (R5.5.1), and once it is closed the next opening says the first kept
        be.windowHidden()
        be._tell(says), be._say_stopped("Demo: Cancelled by app quit")
        be.windowShown()
        assert slow.kept[2:] == [("error", "Update not installed: Windows' prompt declined. Restart to try again", 2)]
        assert wait(lambda: kept.property("text") == "Update not installed: Windows' prompt declined. Restart to try again (+2 more)")
        be.keptToastClosed(), be.windowHidden()
        be._tell(says), be._say_stopped("Demo: Cancelled by app quit")
        be.windowShown()
        assert slow.kept[3:] == [("error", says, 1)] and wait(lambda: kept.property("text") == says + " (+1 more)")
    finally:
        _close_main_window(engine, win)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("A minimized window is none either. What was kept is said as a message that stays until it is closed by its x, one message with a "
            "count of any others kept, \"(+N more)\" (R5.5.1), a link that shows the App log and closes the message, where a message about "
            "what AppKata is doing now goes by itself after a few seconds."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


def test_every_end_of_the_setup_that_says_something_says_it_through_the_one_road_that_keeps_it_for_a_closed_window():
    # the class of #916: no branch of _say_setup_end emits a toast itself, and each that says something is in the test above
    import inspect
    from appkata.backend import Backend
    says = inspect.getsource(Backend._say_setup_end)
    assert "toast.emit" not in says and says.count("self._tell(") == 6
    # SetupChanged (3 of the list: changed, gone, no checksum), SetupUnchecked, an error starting it, 1223, exit code 0, any other code;
    # the ninth of the list, the setup's own reason, is setupStopped's
    assert "self._tell(" in inspect.getsource(Backend.setupStopped) and "toast.emit" not in inspect.getsource(Backend.setupStopped)


# PR #970's review, P1-3. AppKata's record is rewritten whole (read, change one key, write the JSON back), by the
# running AppKata and by a start that keeps something for it, which is another process: `db.lock` is one process's,
# and each statement committed by itself, so a write of either between the other's read and its write was lost (the
# start's note, or the running AppKata's change). How it slipped past: every test has one process and one connection.
# The class is a read-modify-write that isn't one transaction, so each rewrite of the record's notes is run here with
# a second connection, as another process has, that tries to write each time the first has read: what it writes must
# still be there afterward, and at the read the rewrite goes by it must be made to wait.
@pytest.mark.parametrize("rewrite", ["keep_setup_note", "note_quit_waited", "take_quit_waited", "the window says what was kept"])
def test_each_rewrite_of_appkatas_record_is_one_transaction_that_another_process_cant_write_into(be, pending, tmp_path, rewrite):
    import sqlite3
    from appkata import backend
    from appkata_core import APPKATA_REPO
    pending("everyone")
    backend.keep_setup_note(be.db, "an earlier note")
    backend.note_quit_waited(be.db, rewrite == "take_quit_waited")
    other = sqlite3.connect(be.db.path, timeout=0.05, isolation_level=None)        # another process's connection
    tried = []

    def meanwhile(statement):
        if statement.startswith("SELECT record FROM installs"):
            try:
                other.execute("UPDATE installs SET record=json_set(record, '$.pendingSha256', ?) WHERE url=?", (f"write {len(tried)}", APPKATA_REPO))
                tried.append(f"write {len(tried)}")
            except sqlite3.OperationalError as e:
                tried.append(str(e))
    be.db.c.set_trace_callback(meanwhile)
    try:
        {"keep_setup_note": lambda: backend.keep_setup_note(be.db, "a later note"),
         "note_quit_waited": lambda: backend.note_quit_waited(be.db, True),
         "take_quit_waited": lambda: backend.take_quit_waited(be.db),
         "the window says what was kept": be.windowShown}[rewrite]()
    finally:
        be.db.c.set_trace_callback(None)
    other.close()
    rec, written = own_install(be)[1], [t for t in tried if t.startswith("write ")]
    assert tried and tried[-1] == "database is locked", tried    # the read the rewrite goes by is inside its transaction
    assert not written or rec["pendingSha256"] == written[-1], "another process's write, made between a read and the rewrite, was lost"
    assert {"keep_setup_note": rec.get("setupNote") == "a later note", "note_quit_waited": rec.get("quitWaited") is True,
            "take_quit_waited": "quitWaited" not in rec, "the window says what was kept": "setupNote" not in rec}[rewrite]


# CR1, #979, the backend's half: _forget_pending_setup wrote back the record _say_setup_end had read before its work,
# less the setup, so a note written meanwhile went with it. The record is read first here, as _say_setup_end reads it,
# a note is kept, and the setup is then forgotten: the note stays, and only the setup's keys go.
def test_forgetting_a_setup_that_cant_be_run_changes_only_the_setups_keys_of_the_record_as_it_is_now(be, pending):
    from appkata import backend
    from appkata_core import __version__
    did = pending("everyone")
    read_earlier = own_install(be)[1]
    assert backend.keep_setup_note(be.db, "kept meanwhile") and backend.note_quit_waited(be.db, True)
    be._forget_pending_setup(read_earlier)
    version, rec = own_install(be)
    assert version == __version__ and not any(k in rec for k in backend.PENDING_SETUP) and not os.path.exists(did.file)
    assert rec["setupNote"] == "kept meanwhile" and rec["quitWaited"] is True and rec["scope"] == "everyone"


# PR #970's review, P1-8 (on the Windows VM the window said "AppKata: Update not installed: download unverified (no
# checksum, no signature)"). The refusal of #958 was an InstallError like any install's, which the worker says after the
# app's name, and for AppKata's own update that app is AppKata. How it slipped past: #958's test reads the exception
# install() raises, and nothing read what the window then says. The class is a message checked where it is made and
# not where it is said, so the install is run here by the backend's own worker and the toast is what is asked.
def test_the_refusal_of_appkatas_own_setup_is_said_as_it_is_with_no_apps_name_before_it(be, slow, monkeypatch):
    from appkata_core import install
    refusal = "Update not installed: download unverified (no checksum, no signature)"

    def install_(db, app, *asked, **how):
        raise install.OwnSetupRefused(refusal) if app["url"] == URL else install.InstallError("its checksum doesn't match")
    monkeypatch.setattr(install, "install", install_)
    be._install(URL, "")
    assert wait(lambda: settled(be) and slow.toasts)
    assert slow.toasts == [("error", refusal)]                  # R2.11.5's sentence, whole
    be._install(OTHER, "")                                      # any other install's error names its app, as before
    assert wait(lambda: settled(be) and len(slow.toasts) == 2) and slow.toasts[1] == ("error", "Other: its checksum doesn't match")
    with open(install.__file__, encoding="utf-8") as f:         # ...and it is that error the own setup's refusal raises
        assert f.read().count(f'raise OwnSetupRefused("{refusal}")') == 1


# PR #970's VM run, V5: the setup's reason, handed to a minimized AppKata, restored the window and was an ordinary
# toast, gone in 4.5 s. from_other showed the window before it told, so _tell always found one open. How it slipped
# past: #912's test of a minimized window calls _tell itself, and the one test of the hand-over (this one, before) held
# that the window is opened for it. The class is a telling whose caller opens the window first, so the hand-over is
# made here through from_other with the window in each state nobody sees, and what the window does is asked too.
def test_a_window_that_was_never_opened_is_one_that_is_closed_and_the_setups_own_hand_over_opens_none_to_say_its_reason(be, pending, tmp_path, monkeypatch):
    from PySide6.QtCore import QObject
    from PySide6.QtQuick import QQuickWindow
    from appkata import app
    from appkata.backend import Backend
    from appkata_core import install
    started_in_the_tray = Backend(db_path=str(tmp_path / "another.db"), heal=False)
    try:
        assert not started_in_the_tray._window_open             # `appkata --tray`: the window is made and never shown
    finally:
        started_in_the_tray._timer.stop()
    did = pending("everyone")
    reason, kept = install.SETUP_STOPPED["other-account"], []
    be.toastKept.connect(lambda kind, text: kept.append((kind, text)))
    engine, win = _main_window(be)

    def show_window(view=""):       # as main()'s
        win.show(), win.raise_(), win.requestActivate()
    try:
        toast = win.findChild(QObject, "keptToast")
        for nobody_sees_it, opened in ((win.hide, win.show), (win.showMinimized, win.showNormal)):
            win.show()
            assert wait(lambda: be._window_open)
            nobody_sees_it()
            assert wait(lambda: not be._window_open)
            state = (win.isVisible(), win.visibility())
            app.from_other({"setupStopped": "other-account"}, be, show_window, lambda link: None)
            wait(lambda: False, 0.3)
            # no window is opened or brought back for it: it is kept, and nothing is said into a window nobody sees
            assert (win.isVisible(), win.visibility()) == state and state[1] != QQuickWindow.Visibility.Windowed
            assert did.toasts == [] and own_install(be)[1]["setupNote"] == reason
            opened()                                            # the user opens it: said, as a message that stays
            assert wait(lambda: kept and toast.property("opacity") == 1) and kept == [("error", reason)] and not toast.property("hiding")
            assert did.toasts == [] and "setupNote" not in own_install(be)[1]
            kept.clear(), be.keptToastClosed()                  # (closed, as its x does: the same reason again is then said again)
        # ...and in a window that is open it is said there, at once
        app.from_other({"setupStopped": "other-account"}, be, show_window, lambda link: None)
        assert wait(lambda: did.toasts) and did.toasts == [("error", reason)] and kept == [] and "setupNote" not in own_install(be)[1]
    finally:
        _close_main_window(engine, win)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("That reason opens no window and brings none to the front: a window that is closed or minimized says it when the user "
            "opens it, as above.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


def test_a_note_is_kept_only_in_a_record_appkata_has(be):
    from appkata import backend
    assert not backend.keep_setup_note(be.db, "x")              # AppKata run from its source, or not adopted: nothing to keep it in
    be.windowShown()


# Found by CI (run 51678134113, tier 1's part 4): the test below failed there and nowhere else. CI's container runs
# as a uid with no entry in the password database and no name in the environment, and the name of the socket by
# which one AppKata finds another (single.server_name) asked for the user's name: KeyError, then OSError, before any
# start got as far as its window. Every start but the tour's takes that road, and no test ran a start as a process
# until this round, so none had met it. The class is a start that needs the system's word for something it can do
# without, so the name is asked for here with each thing getpass reads taken away, and the start is made that way too.
def test_the_one_appkata_of_a_user_the_system_has_no_name_for_is_found_by_the_users_number(monkeypatch):
    import getpass
    from appkata import single
    # The named user is a stand-in, never this machine's own: where the tests run as a user with no name (CI's
    # container), the machine's own answer is the number's already, and this test compared it with itself there.
    monkeypatch.setattr(getpass, "getuser", lambda: "someone")
    named = single.server_name()
    assert named.startswith("appkata-") and named == single.server_name()
    monkeypatch.setattr(getpass, "getuser", lambda: "someone-else")
    assert single.server_name() != named                        # one per user
    monkeypatch.undo()
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)
    for error in (KeyError("getpwuid(): uid not found: 1001"), OSError("No username set in the environment"), ImportError("pwd")):
        def no_name(error=error):
            raise error
        monkeypatch.setattr(getpass, "getuser", no_name)
        mine = single.server_name()                             # no crash: the user's number stands in for the name
        assert mine.startswith("appkata-") and mine == single.server_name() and mine != named
        monkeypatch.setattr(os, "getuid", lambda: os.getpid() + 1, raising=False)        # another such user's is another socket
        assert single.server_name() != mine
        monkeypatch.undo()
        for name in _NAMES:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APPKATA_DATA", "/another/folder")       # and it is still one per data folder
    monkeypatch.setattr(getpass, "getuser", no_name)
    assert single.server_name() != mine
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("The user is told by name, or by the system's number for the user where it has no name for it (a container run as a "
            "bare user id), so AppKata starts there too.") in " ".join(req[req.index("R1.9. "):].split())


# CR1, #889 (seen on the Windows VM, 2 runs of 2). How it slipped past: the setup's own start was tested as a
# hand-over to a running AppKata (from_other), and main()'s other branch, no AppKata to hand over to, was run by
# no test. The class is a start that isn't the user's answered as one, so the start itself is run here, as its own
# process, with no AppKata running: it ends by itself, and what it leaves is asked.
@pytest.mark.parametrize("named", [True, False], ids=["a user with a name", "a user the system has no name for"])
def test_a_setups_reason_that_finds_no_appkata_running_opens_no_window_and_is_kept_for_the_next_start(be, pending, tmp_path, named):
    from appkata_core import install
    did = pending("everyone")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ran = _starts(tmp_path, "--setup-stopped=other-account", named=named)
    assert ran is not None, "the setup's own start opened an AppKata, which was still running after 30 s"
    assert ran.returncode == 0, ran.stderr
    version, rec = own_install(be)
    assert rec["setupNote"] == install.SETUP_STOPPED["other-account"]
    assert (version, rec["pendingSetup"]) == ("9.9.9", did.file) and os.path.isfile(did.file)      # the setup still waits
    logs = "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))        # the App log (R14.2)
    assert "AppKata's setup installed nothing: other-account. No AppKata is open: it is said at the next start" in logs
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("When no AppKata is open to take the reason (a Quit that waited for the setup goes ahead when the setup ends, which is "
            "before that start arrives), that start opens no window: it keeps the reason in AppKata's record, in place of what was "
            "kept there for the setup's exit code, and the next start says it once the same way."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


def test_a_start_with_a_setup_stopped_value_of_another_form_ends_at_its_argument_and_leaves_nothing_behind(be, pending, tmp_path, monkeypatch):
    """P3-29: R2.11.5 says a `--setup-stopped` value of another form is no reason and the start ends at its
    argument, which only the parser's own test held. The start as a process of its own, for each such value: it
    ends with the code of a refused argument and names the option, and leaves no start file, no log, no lock,
    no note in AppKata's record and no AppKata open."""
    from appkata import single
    did = pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    for value in ("a.b", "", "two words", "x" * 65, "n\u00e9", "held-by-another-account:2"):
        ran = _starts(tmp_path, f"--setup-stopped={value}")
        assert ran is not None, f"{value!r}: the start was still running after 30 s"
        assert ran.returncode == 2 and "--setup-stopped" in ran.stderr, (value, ran.returncode, ran.stderr)
        # ...and says what a reason is, never the name of a function of the code (P4-25)
        assert "argument --setup-stopped: Setup reason must be one word of ASCII letters, digits, - and _, 1 to 64 characters" in ran.stderr
        assert "setup_reason" not in ran.stderr and "invalid" not in ran.stderr, ran.stderr
    assert glob.glob(str(tmp_path / "**" / "start-*.hung"), recursive=True) == [] and not (tmp_path / "logs").exists()
    version, rec = own_install(be)
    assert "setupNote" not in rec and (version, rec["pendingSetup"]) == ("9.9.9", did.file)
    assert single.be_first() and single.let_go() is None        # no lock was left, and no AppKata is listening
    assert single.hand_over({"link": "", "tray": True, "setupStopped": ""}, timeout_ms=200, answer_ms=1000) != single.TAKEN


# CR1, #869 (read from the setup's script by #845's VM batch). How it slipped past: every end of the setup that
# installs nothing was tested from the AppKata that waits for it, open, and the one end that has no such AppKata was
# asked nowhere: the setup closes it (Restart Manager) and then fails. [Run] starts AppKata only for a setup that
# installed, so AppKata stayed closed and nothing said why. The class is an outcome whose only teller is the
# program it ended. So each of the setup's reasons is sorted once (install.setup_may_have_closed_appkata): a reason
# of a setup that may have closed AppKata, or one this version doesn't know, opens it again unless the user's last
# word was Quit; other-account opens nothing. Here the start itself runs, as its own process, for each; the setup's
# half is read from its script.
@pytest.mark.parametrize("why", ["failed", "held-by-another-account", "held-by-a-thing-of-2028"])        # (the last: one this version doesn't know, P2-20)
@pytest.mark.parametrize("quit_waited", [False, True], ids=["AppKata was closed by the setup", "a confirmed Quit waited for the setup"])
def test_a_setup_that_failed_after_it_closed_appkata_starts_it_again_and_its_window_says_why_unless_a_quit_waited(be, pending, tmp_path, monkeypatch, quit_waited,
                                                                                                                  why):
    import reqdocs
    from appkata import backend, single
    from appkata_core import install
    did = pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    reason = install.setup_stopped_says(why)
    assert install.SETUP_STOPPED["failed"] == "Update not installed: setup failed. Restart to try again"
    assert install.SETUP_CLOSED_APPKATA == {"failed", "held-by-another-account"} and install.SETUP_CLOSED_APPKATA < set(install.SETUP_STOPPED)
    if quit_waited:
        backend.note_quit_waited(be.db, True)
        ran = _starts(tmp_path, f"--setup-stopped={why}")
        assert ran is not None, "the setup's start opened an AppKata after a Quit the user confirmed, which was still running after 30 s"
        assert ran.returncode == 0, ran.stderr
        version, rec = own_install(be)
        assert rec["setupNote"] == reason and "quitWaited" not in rec and (version, rec["pendingSetup"]) == ("9.9.9", did.file)
        assert (f"AppKata's setup installed nothing: {why}. No AppKata is open: a Quit waited for the setup, so this start opens none "
                "and it is said at the next start") in _app_log(tmp_path)
        assert single.be_first() and single.let_go() is None    # its lock went with it
        return
    ran = _a_start(tmp_path, f"--setup-stopped={why}")
    try:
        msg = {"link": "", "tray": True, "setupStopped": ""}    # it is an AppKata now, and takes a start
        assert wait(lambda: ran.poll() is not None or single.hand_over(msg, timeout_ms=200, answer_ms=1000) == single.TAKEN, 60)
        assert ran.poll() is None, ran.communicate()
        said = _app_log(tmp_path)
        # (P3-38: it said "It had closed AppKata", which a setup stopped by another account's AppKata, or one of a
        # reason this version doesn't know, may not have done; what the line knows is that none is open)
        assert f"AppKata's setup installed nothing: {why}. No AppKata is open: this start opens one, and its window says so" in said
        assert "had closed AppKata" not in said
        # kept for its window to say when it opens, which with no tray to start in (this test's platform) is at once
        version, rec = own_install(be)
        assert rec.get("setupNote") == reason or f"said as the window opens, why AppKata's setup installed nothing: {reason}" in said
        assert (version, rec["pendingSetup"]) == ("9.9.9", did.file) and os.path.isfile(did.file)      # the setup still waits
    finally:
        ran.kill()
        ran.communicate()
    rule = " ".join(reqdocs.item("R2.11.5").split())
    assert ("A setup that fails after Restart Manager has closed AppKata (a file it can't replace, a full disk) has no AppKata left "
            "to tell, so it starts the installed AppKata again, as the user who pressed the button, with `--setup-stopped=failed`. "
            'With no AppKata open, that start opens AppKata, whose window says "Update not installed: setup failed. Restart to try '
            'again" as a message that stays, and the setup waits for the next restart; when a Quit the user confirmed waited for '
            "that setup, the start opens nothing and the next start says it.") in rule


def test_the_setup_says_that_it_failed_only_once_it_has_begun_to_install_and_to_the_appkata_it_starts_again():
    import re
    from appkata import app
    from appkata_core import install
    iss = _setup_script()
    # Inno Setup's ssInstall is the step that closes the programs using the files and then replaces them, and
    # ssPostInstall follows the last file: between the two AppKata may be closed and nothing installed
    steps = re.search(r"^procedure CurStepChanged\(CurStep: TSetupStep\);.*?^end;", iss, re.M | re.S).group(0)
    assert re.search(r"if CurStep = ssInstall then\s+Installing := True;", steps) and re.search(r"if CurStep = ssPostInstall then\s+Installed := True;", steps)
    assert iss.count("Installing := ") == 1 and iss.count("Installed := ") == 1
    end = re.search(r"^procedure DeinitializeSetup;.*?^end;", iss, re.M | re.S).group(0)
    # whichever of its two reasons it gives (the other is test_a_setup_stopped_by_another_accounts_appkata_says_so...'s)
    again = re.search(r"if WantRelaunch and Installing and not Installed then\s+if [^\n]+ then\s+"
                      r"ExecAsOriginalUser\(ExpandConstant\('\{app\}\\appkata\.exe'\), '([^']*)' \+ DataDirArgument\(''\)[^;]*?\)\s+else\s+"
                      r"ExecAsOriginalUser\(ExpandConstant\('\{app\}\\appkata\.exe'\), '([^']*)' \+ DataDirArgument\(''\)[^;]*?\);\s+end;\Z", end)
    assert again, "a setup that failed after it began to install doesn't start AppKata again"
    assert again.group(2) == "--setup-stopped=failed" and end.count("ExecAsOriginalUser(") == 2
    for said in again.groups():
        a, rest = app.parser().parse_known_args([said])
        assert rest == [] and a.setup_stopped in install.SETUP_CLOSED_APPKATA and not a.after_update and not a.tray
    # the refusal before anything is changed is no such reason: AppKata is open then (PrepareToInstall)
    assert "other-account" not in install.SETUP_CLOSED_APPKATA and "--setup-stopped=other-account" in iss


# CR1, #901 (#845's pass 1, read from the script). Setup asks Windows (WMI) which appkata.exe runs, and in which
# session, before it changes anything. A query that failed was caught and answered "none": Setup went on as if no
# AppKata were open. How it slipped past: the check's test read what it does with an AppKata it finds, and its
# `except` had no case. The class is a question whose failure is read as "no". So the failure is its own answer
# (CouldNotList), which no caller takes for "not open": each leaves the question to appkata.exe's own file.
#
# PR #1085's review, P1-12 and P1-13 (the owner's decision 45). The first fix asked that file before anything was
# changed and stopped when it was held, which is before Restart Manager closes the AppKata that waits for its own
# update: on such a computer that update never installed. And DeleteOlder left the older version's files whenever
# the list couldn't be read, at every update. Now the setup goes on, the first file it replaces is the one Windows
# refuses under an open AppKata, and DeleteOlder asks that file. How it slipped past: the test held the script's
# text to the fix's own design, and the design was never run with an AppKata open in the setup's own session
# until the VM. The class is a reason the setup can send that nothing sends, or sends without a sentence, so
# each side's list is held to the other's.
def test_the_setup_doesnt_take_a_list_of_programs_it_couldnt_read_for_no_appkata_open():
    import re
    import reqdocs
    from appkata import app
    from appkata_core import install
    iss = _setup_script()
    check = re.search(r"^function Open\(Elsewhere: Boolean\): Boolean;.*?^end;", iss, re.M | re.S).group(0)
    # each call starts from "it could be listed", and both ways the listing can fail say so
    assert check.index("Result := False;") < check.index("CouldNotList := False;") < check.index("try")
    assert re.search(r"if not ProcessIdToSessionId\(GetCurrentProcessId, Mine\) then\s+CouldNotList := True\s+else", check)
    assert re.search(r"except\s+CouldNotList := True;\s+Log\('Could not list the running programs: ' \+ GetExceptionMessage\);", check)
    assert iss.count("CouldNotList := True") == 2 and iss.count("CouldNotList := False") == 1
    # the older version's files are left only when an AppKata is open: where Windows can't say, the file is asked (P1-12)
    older = re.search(r"^procedure DeleteOlder;.*?^end;", iss, re.M | re.S).group(0)
    assert re.search(r"if Open\(False\) or \(CouldNotList and not NotRunning\) then\s+Log\(", older) and older.count("DelTree(") == 1
    # ...and before anything is changed, a list that couldn't be read stops nothing and starts no AppKata: the setup
    # goes on to Restart Manager's pass and to appkata.exe, its first file (decision 45)
    step = re.search(r"^function PrepareToInstall\(var NeedsRestart: Boolean\): String;.*?^end;", iss, re.M | re.S).group(0)
    assert step.count("Result := ") == 2 and step.count("ExecAsOriginalUser(") == 1 and "NotRunning" not in step
    listed = re.search(r"^  if CouldNotList then\s+Log\('[^;]*'\);\s+end;\Z", step, re.M)
    assert listed and step.index("if OpenInAnotherAccount then") < listed.start()        # read after the listing, whose failure it is
    # the file is asked for write access alone, sharing everything: a program that merely reads it is no AppKata (P1-13)
    asks = re.search(r"^function NotRunning: Boolean;.*?^end;", iss, re.M | re.S).group(0)
    assert "Result := not FileExists(Exe);" in asks and "TFileStream.Create(Exe, fmOpenReadWrite or fmShareDenyNone)" in asks
    assert "fmShareExclusive" not in iss
    assert asks.index("Opened.Free;") < asks.index("Result := True;") < asks.index("except")
    # every reason the setup sends is one AppKata has a sentence for, and AppKata keeps none that nothing sends
    # (every value the script sends is read, whatever its form, and each is held to the form the option takes: P2-19)
    sent = set(re.findall(r"'--setup-stopped=([^']*)'", iss))
    assert sent == set(install.SETUP_STOPPED) == {"other-account", "failed", "held-by-another-account"}
    assert all(install.setup_reason(why) == why for why in sent)
    for why in sent:
        a, rest = app.parser().parse_known_args([f"--setup-stopped={why}"])
        assert rest == [] and a.setup_stopped == why
    rule = " ".join(reqdocs.item("R15.10").split())
    assert ("Where Windows can't list the running programs (its WMI service stopped or broken), the setup can't tell whether an AppKata is "
            "open in another account, and goes on: one that is open stops it at `appkata.exe` as above, with nothing changed, and the "
            "older version's files are deleted once that file is replaced, as where the programs were listed.") in rule
    assert "not-listed" not in rule and "Windows didn't say" not in rule


def test_the_setup_says_when_windows_runs_more_programs_than_its_list_holds():
    """#1107's review, P1-10: ListedElsewhere read a full 8192-entry list as the whole, so an AppKata past it was
    missed with nothing in the setup's log, where every other read that fell short is logged. (The script itself
    runs in CI's Windows build and on the VM; here its text.)"""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        iss = f.read()
    read = iss.index("else if not EnumProcesses(Ids, 32768, Needed) then")
    # (its words are true at exactly 8192 too, where Windows' answer is the same: P2-18)
    said = iss.index("if Needed = 32768 then\n        Log('Could not read all the running programs: Windows'' list filled all 8192 places, so there may be "
                     "more, and only these were looked at.');", read)
    assert "Windows runs more than 8192" not in iss
    assert read < said < iss.index("for I := 0 to Count - 1 do", read) and "TProcessIds = array[0..8191] of DWORD;" in iss


# PR #1107's review, question 6 (A, the owner's). The setup that sends a reason is the new version's, and the AppKata
# it starts is the installed, older one, whose --setup-stopped took only the reasons it knew (argparse's choices):
# a reason new in a release ended that start at its own argument (exit 2), so "setup failed" came half a minute
# later, or AppKata stayed closed where the setup had closed it (#869 again). How it slipped past: every test gives
# the option a reason of the version it tests. The class is a message between two versions read by the older one's
# list. So the option takes any word, and a word this version doesn't know has its own sentence and counts as a
# reason of a setup that may have closed AppKata.
def test_a_setups_reason_this_version_doesnt_know_is_taken_and_said_and_its_start_opens_appkata_where_none_is():
    import reqdocs
    from appkata import app
    from appkata_core import install
    later = "held-by-a-thing-of-2028"
    assert app.parser().parse_args([f"--setup-stopped={later}"]).setup_stopped == later
    for known in install.SETUP_STOPPED:
        assert app.parser().parse_args([f"--setup-stopped={known}"]).setup_stopped == known
    assert app.parser().parse_args([]).setup_stopped is None
    # (a digit outside 0 to 9 is none of the form's either, as a letter outside ASCII isn't: P4-23)
    for no_word in ("", "two words", "a/b", "x" * 65, "né", "-"[:0] + "a;b", "a.b", "held-by-another-account:2", "step-\u0663", "step-\uff13"):
        with pytest.raises(SystemExit):
            app.parser().parse_args([f"--setup-stopped={no_word}"])
        assert install.setup_reason_named(no_word) == ""
    # the form, at its edges: a digit, a capital, "_" and "-", and 64 characters (P2-19)
    for word in ("x" * 64, "Held_by-2", "7", "_"):
        assert app.parser().parse_args([f"--setup-stopped={word}"]).setup_stopped == word == install.setup_reason_named(word)
    assert install.setup_reason_named(["failed"]) == install.setup_reason_named(None) == install.setup_reason_named(7) == ""
    unknown = "Update not installed: setup ended without installing. Restart to try again"
    assert install.setup_stopped_says(later) == install.SETUP_STOPPED_UNKNOWN == unknown
    assert all(install.setup_stopped_says(why) == words for why, words in install.SETUP_STOPPED.items())
    # which starts open AppKata where none is there: a failure's, the held file's, and any this version doesn't know
    assert [why for why in (*install.SETUP_STOPPED, later, "") if install.setup_may_have_closed_appkata(why)] == \
        ["failed", "held-by-another-account", later]
    with open(app.__file__, encoding="utf-8") as f:
        code = f.read()
    assert 'reopens = setup_may_have_closed_appkata(a.setup_stopped or "")' in code and "choices=sorted(SETUP_STOPPED)" not in code
    assert code.count("keep_setup_note(") - code.count("def keep_setup_note(") == code.count("setup_stopped_says(why))") == 3
    rule = " ".join(reqdocs.item("R2.11.5").split())
    assert ("The option takes any one word as its reason, and the word's form is fixed for every later version's setup: ASCII letters (A to Z, a to z), digits (0 to 9), `-` and `_`, "
            "1 to 64 characters (a value of another form is no reason: the start ends at its argument, and an open AppKata handed such a "
            "value logs its kind and says nothing of it): "
            "the setup is the new version's and the AppKata it starts the installed one, so a "
            "reason that AppKata doesn't know is said as \"Update not installed: setup ended without installing. Restart to try again\", "
            "and counts as one of a setup that may have closed AppKata: with no AppKata open its start opens AppKata.") in rule


def test_the_comments_on_the_setups_reasons_say_what_a_reason_of_the_set_means():
    """#1107's review, P1-11: one comment read as cut off, and the other said the waiting AppKata "is gone" for every
    reason of SETUP_CLOSED_APPKATA, while with "held-by-another-account" it is most often still open."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata_core", "install.py"), encoding="utf-8") as f:
        code = " ".join(f.read().split())
    assert 'The user is told what "other-account" tells # them, in the same words' in code
    assert "# A reason here doesn't say AppKata was closed:" in code and "the AppKata that waited for it is gone, so the start" not in code


# The walk thru of Dec 31, item 44 (B), a cost of decision 45 above. Where Windows can't list the running programs
# the setup goes on, and an AppKata open in another account stops it at appkata.exe: the update then said "setup
# failed. Restart to try again", which names no cause, for a restart that can't help until the other account quits.
# How it slipped past: decision 45 took away the one stop that had a sentence of its own, and its test held only
# that every reason sent has a sentence, not that every cause has a reason. The class is two causes behind one
# message. So the setup, once it has stopped, looks for an AppKata of its folder in another session itself, without
# WMI, and gives that cause its own reason, whose sentence is the one of an AppKata open in another account.
#
# The decision's words are "appkata.exe held while no AppKata of this account is open". That is never so in
# AppKata's own update: Restart Manager closes nobody when a program of another session uses the files, so this
# account's AppKata is still open, waiting, when the setup stops. So the other session's AppKata is what is looked
# for. It is a reason of its own because of when it is found, after Restart Manager's pass: where the setup had
# closed AppKata, its start opens AppKata again, which "other-account" (found before the pass) never does.
def test_a_setup_stopped_by_another_accounts_appkata_says_so_also_when_windows_cant_list_programs(be, pending, monkeypatch):
    import re
    import reqdocs
    from appkata import app
    from appkata_core import install
    iss = _setup_script()
    why = "held-by-another-account"
    assert install.SETUP_STOPPED[why] == install.SETUP_STOPPED["other-account"] == \
        "Update not installed: open in another account. Quit it there, then Restart to try again"
    assert why in install.SETUP_CLOSED_APPKATA and "other-account" not in install.SETUP_CLOSED_APPKATA
    # the setup: once it has stopped after it began to install, the reason is the other account's AppKata where one
    # is found, by WMI where that answers and by Windows' own list of programs either way; "failed" otherwise
    end = re.search(r"^procedure DeinitializeSetup;.*?^end;", iss, re.M | re.S).group(0)
    assert re.search(r"if WantRelaunch and Installing and not Installed then\s+if Open\(True\) or ListedElsewhere then\s+"
                     r"ExecAsOriginalUser\(ExpandConstant\('\{app\}\\appkata\.exe'\), '--setup-stopped=held-by-another-account' \+ DataDirArgument\(''\)", end)
    assert end.index(f"'--setup-stopped={why}'") < end.index("else") < end.index("'--setup-stopped=failed'")
    assert iss.count(f"--setup-stopped={why}'") == 1            # nothing before the pass sends it (PrepareToInstall has its own)
    step = re.search(r"^function PrepareToInstall\(var NeedsRestart: Boolean\): String;.*?^end;", iss, re.M | re.S).group(0)
    assert "ListedElsewhere" not in step and "'--setup-stopped=other-account'" in step
    # the list: Windows' own, with no WMI in it; a program counts by its file's path and its session, as Open counts
    # one, and one that can't be opened or read counts for nothing
    listed = re.search(r"^function ListedElsewhere: Boolean;.*?^end;", iss, re.M | re.S).group(0)
    assert "CreateOleObject" not in listed and "ExecQuery" not in listed and "CouldNotList" not in listed
    assert listed.index("Result := False;") < listed.index("try") < listed.index("EnumProcesses(Ids, 32768, Needed)")
    assert "array[0..8191] of DWORD" in iss and 8192 * 4 == 32768
    assert re.search(r"Process := OpenProcess\(\$1000, False, Ids\[I\]\);\s+if Process <> 0 then", listed)      # PROCESS_QUERY_LIMITED_INFORMATION
    assert re.search(r"if QueryFullProcessImageName\(Process, 0, Path, Size\) then\s+if CompareText\(Copy\(Path, 1, Pos\(#0, Path\) - 1\), Exe\) = 0 then\s+"
                     r"if ProcessIdToSessionId\(Ids\[I\], Session\) then\s+if Session <> Mine then\s+begin\s+Log\([^;]*\);\s+Result := True;", listed)
    assert listed.count("Result := True;") == 1 and re.search(r"finally\s+CloseHandle\(Process\);", listed)
    assert re.search(r"except\s+Log\('Could not read the running programs: ' \+ GetExceptionMessage\);\s+end;\s+end;\Z", listed)
    # another account's program is opened by the right an administrator holds and turns on, for this Setup alone; a
    # Setup without administrator rights holds none, and counts its own account's programs
    assert listed.index("MayOpenOtherAccounts;") < listed.index("try")
    asks = re.search(r"^procedure MayOpenOtherAccounts;.*?^end;", iss, re.M | re.S).group(0)
    assert "LookupPrivilegeValue('', 'SeDebugPrivilege', Rights.Luid)" in asks and "AdjustTokenPrivileges(Token, False, Rights, 0, 0, 0);" in asks
    assert re.search(r"finally\s+CloseHandle\(Token\);", asks) and re.search(r"except\s+Log\(", asks)
    for function in ("EnumProcesses@psapi.dll", "OpenProcess@kernel32.dll", "QueryFullProcessImageNameW@kernel32.dll", "CloseHandle@kernel32.dll",
                     "GetCurrentProcess@kernel32.dll", "OpenProcessToken@advapi32.dll", "LookupPrivilegeValueW@advapi32.dll",
                     "AdjustTokenPrivileges@advapi32.dll"):
        assert f"external '{function} stdcall delayload';" in iss, function      # a Windows without one still runs the setup
    # AppKata: the start takes the reason, and the AppKata that is open says the cause
    a, rest = app.parser().parse_known_args([f"--setup-stopped={why}"])
    assert rest == [] and a.setup_stopped == why and app.brought({"setupStopped": why}) == f"the setup's reason ({why})"
    # (the setup ends with exit code 5, stopped at appkata.exe, and its reason comes after: it is waited for, and said
    # in place of "setup failed")
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.answer = 5
    be.restartSelf()
    assert wait(lambda: did.started)
    assert not wait(lambda: len(did.toasts) > 1, 0.6)           # (nothing is said meanwhile; the sleep checks that)
    be.setupStopped(why)
    assert wait(lambda: not be._closing)
    assert did.toasts[1:] == [("error", "Update not installed: open in another account. Quit it there, then Restart to try again")]
    assert did.quits == []
    rule = " ".join(reqdocs.item("R15.10").split())
    assert ("A setup that stopped there looks for the cause among the running programs it may open (this account's, and every account's "
            "where it has administrator rights), without WMI: where an AppKata of that folder runs in another session, AppKata's own "
            "update says that it is open in another account, and not that the setup failed (R2.11.5).") in rule
    update = " ".join(reqdocs.item("R2.11.5").split())
    assert ("Where the setup stopped there under an AppKata that is open in another account (R15.10), which it finds itself also where "
            "Windows couldn't list the running programs before, the reason is `--setup-stopped=held-by-another-account`: AppKata says "
            '"Update not installed: open in another account. Quit it there, then Restart to try again", and with no AppKata open that '
            "start opens AppKata as a failure's does.") in update


# The setup's reason for a failure comes to an AppKata it left open as PrepareToInstall's does, by a whole start of
# appkata.exe after the setup has ended, so the codes it ends with then get the refusal's wait (#845's review, U01-5).
@pytest.mark.parametrize("code", [4, 5])
def test_a_setup_that_failed_while_installing_and_left_appkata_open_is_given_the_time_its_reason_takes(be, pending, code, monkeypatch):
    from appkata.backend import Backend
    from appkata_core import install
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.answer = code
    be.restartSelf()
    assert wait(lambda: did.started)
    assert not wait(lambda: len(did.toasts) > 1, 0.6)           # past every other code's wait: the exit code isn't said meanwhile
    began = time.monotonic()
    be.setupStopped("failed")
    assert wait(lambda: not be._closing) and time.monotonic() - began < 5
    assert did.toasts[1:] == [("error", install.SETUP_STOPPED["failed"])] and did.quits == []
    assert Backend.SETUP_FAILED == (4, 5) and Backend.SETUP_REFUSED not in Backend.SETUP_FAILED


# #1057's review, P4-4: Qt names the socket in the temp place, which was the checkout's `temp/tests` by its own
# path, and in a checkout of 75 bytes or more every test here that listens failed with "QLocalServer::listen: Name
# error". The run's place has a short name now (conftest.short_name), and this holds Qt's own answer in it: where
# it names AppKata's socket, that the name fits, and where its limit is (conftest.SOCKET_MAX).
@pytest.mark.skipif(os.name == "nt", reason="a local server's name is no path on Windows")
def test_the_socket_one_appkata_finds_another_by_has_a_name_qt_takes_in_the_runs_temp_place(be, tmp_path, monkeypatch):
    import conftest
    from PySide6.QtNetwork import QLocalServer
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    server, name = QLocalServer(), single.server_name()
    assert re.fullmatch(r"appkata-[0-9a-f]{12}", name) and server.listen(name), server.errorString()
    at = server.fullServerName()
    server.close()
    assert at == os.path.join(conftest.RUN_TEMP_NAME, name) and len(os.fsencode(at)) <= conftest.SOCKET_MAX, at
    # Qt's limit, in a folder of the test's own: a path of SOCKET_MAX bytes listens, and one byte more doesn't
    with conftest.outside_on_purpose():
        import tempfile
        folder = tempfile.mkdtemp(prefix="", dir=conftest.short_parent())
    try:
        for size, listens in ((conftest.SOCKET_MAX, True), (conftest.SOCKET_MAX + 1, False)):
            server, path = QLocalServer(), os.path.join(folder, "s" * (size - len(os.fsencode(folder)) - 1))
            assert len(os.fsencode(path)) == size and server.listen(path) is listens, (size, server.errorString())
            server.close()
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)


# #845's review, U07-2. How it slipped past: #889's test above runs the setup's start with no AppKata at all, and
# the hand-over itself was run by no test: only its place in main()'s text was read. Between "an AppKata took it"
# and "none is there" is an AppKata that accepts the connection and reads nothing, which it is for the last moment
# of every quit, and the start took a message it had written for one that was taken. The class is a message counted
# as delivered when it was sent, so the hand-over is made here through the real socket to each of the three: a
# running AppKata, which must have acted before the start is told so; none; and one that listens and never reads.
def test_a_hand_over_counts_as_taken_only_when_the_running_appkata_has_answered_it(be, pending, tmp_path, monkeypatch):
    from PySide6.QtNetwork import QLocalServer
    from appkata import single
    from appkata_core import install
    did = pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))           # the socket's name is the data folder's, as the starts below have it
    msg = {"link": "", "tray": False, "setupStopped": "other-account"}
    assert single.hand_over(msg, answer_ms=300) == ""           # no AppKata: this start is the first
    server, order, starts = single.listen(), [], []

    def acted(got):             # the running AppKata's side (app.py, from_other), taking its time over it
        time.sleep(0.5)
        order.append(("acted on", got, "the start still waits" if starts[0].poll() is None else "the start has gone"))
    server.received.connect(acted)
    ran = _starts(tmp_path, "--setup-stopped=other-account", meanwhile=starts.append)
    assert ran is not None and ran.returncode == 0, ran and ran.stderr
    # told only after the running AppKata has acted on it, and told that it was taken: the start kept nothing itself
    assert order == [("acted on", msg, "the start still waits")] and "setupNote" not in own_install(be)[1]
    server.server.close()
    # An AppKata in the last moment of its quit: its socket accepts, and its event loop makes no more rounds.
    ending = QLocalServer()
    assert ending.listen(single.server_name())
    try:
        began = time.monotonic()
        assert single.hand_over(msg, answer_ms=300) == single.UNANSWERED and time.monotonic() - began < 3
        # The setup's own start meets it: the reason is in the record for the next start, and no AppKata opens.
        ran = _starts(tmp_path, "--setup-stopped=other-account")
        assert ran is not None and ran.returncode == 0, ran and ran.stderr
        version, rec = own_install(be)
        assert rec["setupNote"] == install.SETUP_STOPPED["other-account"] and (version, rec["pendingSetup"]) == ("9.9.9", did.file)
        logs = "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))
        assert ("AppKata's setup installed nothing: other-account. The AppKata that is open didn't answer: "
                "it is said at the next start") in logs
        # ...and a start of the user's opens no second AppKata beside it (R1.9), as before: it asks again for a few
        # seconds first (CR1, #913, below), and this one is there and silent to the end
        began = time.monotonic()
        ran = _starts(tmp_path)
        assert ran is not None and ran.returncode == 0 and single.ASK_AGAIN_S < time.monotonic() - began < 25, ran and ran.stderr
        logs = "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))
        assert "an AppKata is running and didn't answer this start in 5 s of asking: not opening a second one" in logs
    finally:
        ending.close()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("The running AppKata answers a hand-over once it has acted on it, and only an answered one counts as taken. A start "
            "that reaches an AppKata and gets no answer (one in the last moment of its quit, which reads nothing any more, or one "
            "held for seconds, whose socket may take no more connections) opens no second AppKata; the setup's reason is then kept for the next start (R2.11.5). A start of "
            "the user's asks again for a few seconds first: it ends once the AppKata answers, which acts on a start's message "
            "once however often it was asked, and it opens as the first AppKata once none is there. Only an AppKata that is "
            "still there and silent after that is left as it is, and the start ends with nothing opened."
            ) in " ".join(req[req.index("R1.9. "):].split())
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("So does that start when an AppKata is still there and doesn't answer the hand-over (R1.9), as one in the last moment "
            "of its quit doesn't.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


def _runs(tmp_path, script, *args, seconds=60):
    """A Python of its own on the test's data folder, as _starts makes a start: how it ended, or None when it
    was still running after `seconds`."""
    import subprocess
    import sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "QT_QPA_PLATFORM": "offscreen",
           "APPKATA_DATA": str(tmp_path)}
    try:
        return subprocess.run([sys.executable, "-c", script, *args], env=env, cwd=here, capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        return None


# CR1, #932. On the Windows VM 12 of 13 of the setup's starts that met an AppKata in the last moment of its quit
# never ended: the start's main thread inside a call of QLocalSocket's, which holds Python's lock, and a thread of
# Qt's waiting for that lock in the message handler main() had installed, to log a warning. How it slipped past:
# the other end of every hand-over the tests made either answered or was a QLocalServer of this process's on
# Linux, where the socket has no thread of its own, and no test had Qt warn from a thread of its own at all. The
# class is Python called on a thread of Qt's while a call of Qt's holds Python's lock.
#
# PR #970's round 3, the fix's own fault: hand_over took the handler out and put it back, and PySide6's
# qInstallMessageHandler(None) forgets the handler while a thread of Qt's may be on its way into it, waiting for
# Python's lock: it then calls nothing, and the process ends with a segmentation fault. CI's tier 1 met it twice
# in a row in this test's child, and at master in 4 of 60 of them: coverage.py measures the child there, which
# widens the moment between the test's sleep and the handler's going; the local runs, unmeasured, passed 36 of
# 36. How it slipped past: the test asked whether the thread was held, on the one schedule the machine gave it,
# and nothing asked what a thread already in the handler does. Its class is a handler in Python taken out while
# a thread of Qt's can warn, which no moment makes safe, so the rule is that none is ever taken out, and that
# main() installs its own only after its hand-overs: both are held below, the first of all the source.
#
# So here main() itself runs, to where it asks who is there (one_at_a_time) and to where it listens: at the first
# no handler in Python is installed, and a thread of Qt's that warns every 10 ms with no Python on it (a timer
# that lives there starts one that lives here) goes on warning all through a hand-over to an AppKata that never
# answers, held by nothing; at the second main()'s own handler is there.
_QT_WARNS_FROM_ITS_OWN_THREAD = '''
import json, sys, time
from PySide6.QtCore import QLoggingCategory, QMetaObject, QThread, QTimer, Qt, qCWarning, qInstallMessageHandler, qWarning
from PySide6.QtNetwork import QLocalServer
from appkata import app, single
said = {}
def asks(a, link):                      # in one_at_a_time's place: where main() makes its hand-overs
    # None is what was installed in Python, and it changes nothing when that is nothing (no thread of Qt's runs yet)
    said["asking"] = repr(qInstallMessageHandler(None))
    ending = QLocalServer()             # an AppKata in the last moment of its quit: it accepts and reads nothing
    assert ending.listen(single.server_name())
    thread = QThread()
    thread.start()
    there, here = QTimer(), QTimer()
    there.setInterval(10)
    there.moveToThread(thread)
    there.timeout.connect(here.start, Qt.ConnectionType.DirectConnection)
    QMetaObject.invokeMethod(there, "start", Qt.ConnectionType.QueuedConnection)
    time.sleep(0.3)
    began = time.monotonic()
    said["came"] = single.hand_over({"link": "", "tray": False, "setupStopped": ""}, answer_ms=1000)
    said["lasted"] = time.monotonic() - began
    QMetaObject.invokeMethod(there, "stop", Qt.ConnectionType.BlockingQueuedConnection)
    thread.quit()
    thread.wait()
    ending.close()
    return None                         # none is there now: this start is the first, and goes on to listen
def listens():
    said["listening"] = getattr(single._handler, "__name__", repr(single._handler))
    qWarning("a warning of Qt's, made by this test")     # ...and it logs: read from the App log by the test (CR1, #995)
    # CR1, #996: the platform plugin's messages too. The handler had a filter for them that matched nothing Qt says: it
    # asked whether the text begins with "qt.qpa", and a handler is given the text without its category.
    qCWarning(QLoggingCategory("qt.qpa.window"), "the platform plugin's warning, made by this test")
    qWarning("qt.qpa.window: a text that begins as a category does, made by this test")
    print(json.dumps(said), flush=True)
    sys.exit(0)
app.one_at_a_time, single.listen = asks, listens
sys.exit(app.main(["--data-dir", sys.argv[1]]))
'''


def test_a_warning_from_a_thread_of_qts_during_the_hand_over_waits_for_no_python(tmp_path):
    ran = _runs(tmp_path, _QT_WARNS_FROM_ITS_OWN_THREAD, str(tmp_path))
    assert ran is not None and ran.returncode == 0, ran and (ran.returncode, ran.stderr)
    said = json.loads(ran.stdout.strip().splitlines()[-1])
    # no handler in Python while main() asks who is there, and its own from where it is the one AppKata
    assert said["asking"] == "None" and said["listening"] == "qt_messages", said
    assert said["came"] == "unanswered" and 0.9 < said["lasted"] < 3, said
    # ...and the thread went on warning all through the hand-over's second, to Qt's own handler, which needs no Python
    assert ran.stderr.count("QObject::startTimer: Timers cannot be started from another thread") > 30, (said, ran.stderr[-2000:])
    # CR1, #995: once main()'s handler is in, what Qt says is in the App log (R14.2), and on stderr once. No test
    # showed a warning of Qt's arriving there: the one that reads the log for Qt's lines asserts there are none,
    # which a handler that drops everything passes, and so does a start with no handler at all.
    logged = [line for line in _app_log(tmp_path).splitlines() if " appkata.qt: " in line]
    assert [line.split(" appkata.qt: ")[1] for line in logged if "made by this test" in line] == [
        "a warning of Qt's, made by this test",
        # CR1, #996: R14.2 names no exception, and the handler's "qt.qpa" filter never was one: it dropped only a text
        # that itself begins so, which nothing of Qt's does (the last line), and every warning of the platform
        # plugin's was logged all along (the second)
        "the platform plugin's warning, made by this test",
        "qt.qpa.window: a text that begins as a category does, made by this test"], logged
    assert all(" WARNING appkata.qt: " in line for line in logged if "made by this test" in line)
    assert ran.stderr.count("a warning of Qt's, made by this test") == 1 and ran.stderr.count("made by this test") == 3
    assert "Timers cannot be started" not in _app_log(tmp_path)         # ...and nothing Qt said before it was in is there


# CR1 #1029 (#1018's Windows VM run: 20 hand-overs, 20 hand-over lines and 20 start lines). The App log's "AppKata
# started (pid N)" was written as the log was set up, before the start asked who is there, so a start that only
# handed over to the running AppKata wrote it too, and the log read as if a second AppKata had started. How it
# slipped past: #1002's test of the hand-over's line reads the running AppKata's lines and never the log of the
# start that hands over, which is the same file. The class is "a line that says a thing happened, written before it
# is known to", so main() itself runs here to each end a start has, and the log is read for the line: none from a
# start that handed over or ended, one from the start that is the one AppKata, and one from the tour, which asks nobody.
_A_START_ENDS = '''
import logging
import os
import sys
from appkata import app, single
how = sys.argv[2]
with open(os.path.join(sys.argv[1], "home", "pid"), "w") as f:
    f.write(str(os.getpid()))
def listens():
    print("the one AppKata", flush=True)
    sys.exit(0)
single.listen = listens
def one_at_a_time(a, link):
    # (a line of the start's own from before it knows which start it is, as the real one writes its warnings)
    logging.getLogger("appkata").warning("a start that asks who is there: %s", how)
    return {"handed over": 0, "ended": 1, "the first": None}[how]
if how != "the tour":
    app.one_at_a_time = one_at_a_time
if how == "the tour":
    import appkata.backend
    class Ends:
        def __init__(self, *a, **k):
            print("the tour", flush=True)
            sys.exit(0)
    appkata.backend.Backend = Ends
sys.exit(app.main(["--data-dir", sys.argv[1]] + (["--tour", sys.argv[1] + "/tour"] if how == "the tour" else [])))
'''


@pytest.mark.parametrize("how, code, lines", [("handed over", 0, 0), ("ended", 1, 0), ("the first", 0, 1), ("the tour", 0, 1)])
def test_only_the_start_that_is_the_one_appkata_says_in_the_app_log_that_appkata_started(tmp_path, monkeypatch, how, code, lines):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))          # the start's own, as its data folder is: nothing of this machine's user
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "APPKATA_LOG_DIR"):
        monkeypatch.delenv(name, raising=False)
    os.makedirs(tmp_path / "home")
    ran = _runs(tmp_path, _A_START_ENDS, str(tmp_path), how)
    assert ran is not None and ran.returncode == code, ran and (ran.returncode, ran.stderr[-2000:])
    assert (ran.stdout.strip().splitlines() or [""])[-1] == {"the first": "the one AppKata", "the tour": "the tour"}.get(how, "")
    started = [line for line in _app_log(tmp_path).splitlines() if "AppKata started (pid " in line]
    assert len(started) == lines, _app_log(tmp_path)
    assert all(re.search(r" INFO +appkata: AppKata started \(pid \d+, \w+\)$", line) for line in started)
    # Every line names its process, the start line the one it says. A start's lines from before it knew it was the
    # one stand before that line since #1029, and a start that hands over writes into the running AppKata's log: in
    # lines that named no process, nothing said whose each was (#1042's review, the question P1-303, answered B).
    #
    # #1042's review, P2-3 (Low, a test gap of 42c031d): this asked `(len(lines) > 0) == (lines != [])`, true of
    # every list, and the starts that hand over or end wrote no line at all, so for them nothing was held. The
    # class: an assertion over lines nobody asked to be there. So each such start writes a line of its own before
    # it knows which start it is (the stand-in's warning, as the real one_at_a_time writes its own), the log must
    # hold it, and every line must name the process that this start was. No AppKata runs beside the start here: a
    # hand-over's line in the running AppKata's log is the running one's, and #1002's test's.
    from appkata_core import applog
    assert applog.LINE == "%(asctime)s [%(process)d] %(levelname)-7s %(name)s: %(message)s"
    with open(tmp_path / "home" / "pid", encoding="utf-8") as f:
        pid = f.read()
    lines = [line for line in _app_log(tmp_path).splitlines() if re.match(r"\d{4}-\d\d-\d\d ", line)]
    asked = [line for line in lines if line.endswith(f" WARNING appkata: a start that asks who is there: {how}")]
    assert len(asked) == (how != "the tour") and len(lines) >= len(asked) + len(started) > 0, lines     # (the tour asks nobody)
    for line in lines:
        named = re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[(\d+)\] [A-Z]+ +[\w.]+: ", line)
        assert named and named[1] == pid, (pid, line)
    if how == "the first":
        assert lines.index(asked[0]) < lines.index(started[0])
    for line in started:
        assert re.search(r"\(pid (\d+),", line)[1] == pid


def test_the_app_log_is_set_up_without_saying_that_appkata_started(tmp_path, monkeypatch):
    import inspect
    import logging
    from appkata import app
    from appkata_core import applog
    monkeypatch.setenv("APPKATA_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(applog, "_handler", None)
    root = logging.getLogger()
    level = root.level
    handler = applog.setup()
    try:
        assert _app_log(tmp_path) == ""
        applog.started()
        assert _app_log(tmp_path).count("AppKata started (pid %d, " % os.getpid()) == 1
    finally:
        root.removeHandler(handler), handler.close(), root.setLevel(level)
    # and main() says it once, after it has asked who is there and before it listens
    main = inspect.getsource(app.main)
    assert main.count("applog.started()") == 1
    assert main.index("applog.setup()") < main.index("one_at_a_time(a, link)") < main.index("applog.started()") < main.index("listen()")


def _names_of(text, name):
    """Every place a Python source says `name`, however: as a name or an attribute (each is a NAME token, wherever
    its call's parentheses are), as an imported name with or without `as`, or inside a string (`getattr`'s way).
    Its line and what the line holds, comments and docstrings left out."""
    import io
    import tokenize
    found, first = [], True
    lines = text.splitlines()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING):
            first = tok.type != tokenize.COMMENT and (first or tok.type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT))
            continue
        docstring = first and tok.type == tokenize.STRING       # a statement that is only a string says nothing to Python
        first = False
        if (tok.type == tokenize.NAME and tok.string == name) or (tok.type == tokenize.STRING and name in tok.string and not docstring) \
                or (tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1) and name in tok.string):
            found.append((tok.start[0], lines[tok.start[0] - 1].strip()))
    return found


def test_no_message_handler_in_python_is_ever_taken_out():
    """PySide6 forgets a handler the moment another, or none, is installed, and a thread of Qt's that waits for
    Python's lock on its way into it then calls what is gone (above). So the source installs one handler, once,
    through single.install_message_handler, which main() calls after its hand-overs, and nothing else names
    Qt's function at all.

    CR1, #991: this found a call only as the name, an open parenthesis and the close on one line. An alias
    (`import ... as install`), a call wrapped after its parenthesis or `getattr(QtCore, "qInstall...")` took a
    handler out with the test green, and its docstring's "names the function nowhere else" wasn't asked. The
    class is a rule about a name, held by a pattern for one spelling of its use. So the name is read as Python
    reads it, by its tokens, and every one of them is accounted for: the import and the one call."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    named = {}
    for folder, _, files in os.walk(os.path.join(here, "src")):
        for name in files:
            if name.endswith(".py"):
                found = _names_of(open(os.path.join(folder, name), encoding="utf-8").read(), "qInstallMessageHandler")
                if found:
                    named[os.path.relpath(os.path.join(folder, name), here).replace(os.sep, "/")] = [line for _, line in found]
    assert named == {"src/appkata/single.py": ["from PySide6.QtCore import QObject, Signal, qInstallMessageHandler",
                                               "qInstallMessageHandler(handler)"]}, named
    # ...and that one call is install_message_handler's own, which is named in turn only where main() calls it
    callers = {}
    for folder, _, files in os.walk(os.path.join(here, "src")):
        for name in files:
            if name.endswith(".py"):
                found = _names_of(open(os.path.join(folder, name), encoding="utf-8").read(), "install_message_handler")
                if found:
                    callers[os.path.relpath(os.path.join(folder, name), here).replace(os.sep, "/")] = [line.split("#")[0].strip() for _, line in found]
    assert callers == {"src/appkata/single.py": ["def install_message_handler(handler) -> None:", '"single.install_message_handler)")'],
                       "src/appkata/app.py": ["from .single import install_message_handler", "install_message_handler(qt_messages)"]}, callers
    main = open(os.path.join(here, "src", "appkata", "app.py"), encoding="utf-8").read()
    main = main[main.index("\ndef main("):]
    assert main.index("one_at_a_time(a, link)") < main.index("install_message_handler(qt_messages)") < main.index("server = listen()")
    # the reader itself, on each form the pattern missed and on what says nothing
    forms = ("from PySide6.QtCore import qInstallMessageHandler as install\ninstall(None)\n", "from PySide6 import QtCore\nQtCore.qInstallMessageHandler(\n    None)\n",
             "from PySide6 import QtCore\ngetattr(QtCore, 'qInstallMessageHandler')(None)\n", "from PySide6 import QtCore\ngetattr(QtCore, 'qInstall' 'MessageHandler')(None)\n",
             "take_out = f'{1}qInstallMessageHandler'\n")
    # (the fourth is what no reader of names finds: a name put together when the program runs)
    assert [len(_names_of(form, "qInstallMessageHandler")) for form in forms] == [1, 1, 1, 0, 1]
    assert _names_of('def f():\n    """qInstallMessageHandler(None) is the crash."""\n    # qInstallMessageHandler\n    return 1\n', "qInstallMessageHandler") == []


# CR1, #997, #932's class on the side that answers: the running AppKata has the handler in for its life, and after
# the answer's write it called the socket's flush() and disconnectFromServer() from Python, which wait for the pipe
# writer's mutex with Python's lock held, while that writer, on Windows, warns under its mutex from a thread of the
# system's pool when the other end has gone, and the warning waits for Python's lock. The VM met the warning 701
# times in 2,800 such clients and no hang. How it slipped past: round 3 closed the class where the hang was seen, on
# the side that hands over, and the other side's calls were the same as ever. So after the answer's write Python
# calls nothing of the socket's: Qt disconnects it when the answer is written, signal to slot, and deletes it.
def test_the_running_appkata_answers_and_then_calls_nothing_of_the_sockets_from_python(be, tmp_path, monkeypatch):
    import inspect
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtNetwork import QLocalSocket
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    server = single.listen()
    try:
        assert server.listening
        got = []
        server.received.connect(got.append)
        gone = []                                               # starts that write and are gone before they are answered (the VM's road)
        for n in range(20):
            sock = QLocalSocket()
            sock.connectToServer(single.server_name())
            assert sock.waitForConnected(1000)
            sock.write(json.dumps({"link": "", "tray": True, "setupStopped": "", "start": f"gone-{n}"}).encode() + b"\n")
            sock.waitForBytesWritten(1000)
            sock.abort() if n % 2 else sock.disconnectFromServer()
            gone.append(sock)
        theirs = lambda: server.server.findChildren(QLocalSocket)       # noqa: E731
        assert wait(lambda: len(got) == 20 and not theirs(), 10), (len(got), len(theirs()))   # each acted on, and its socket deleted
        # ...and it answers the next start as before
        sock, answer = QLocalSocket(), bytearray()
        sock.connectToServer(single.server_name())
        assert sock.waitForConnected(1000)
        sock.write(json.dumps({"link": "", "tray": False, "setupStopped": ""}).encode() + b"\n")
        sock.flush()
        assert wait(lambda: (answer.extend(bytes(sock.readAll())) or True) and bytes(answer) == b"taken\n"), answer
        assert len(got) == 21
        # ...and is closed by Qt once the answer is written, its socket deleted
        assert wait(lambda: sock.state() == QLocalSocket.LocalSocketState.UnconnectedState and not theirs(), 5)
        QCoreApplication.processEvents()
    finally:
        server.server.close()
        single.let_go()
    # the rule itself: once the answer is written, the socket is Qt's alone
    read = inspect.getsource(single.Server._accept)
    answer = read[read.index("sock.write(_ANSWER)"):read.index("sock.disconnected.connect(sock.deleteLater)")]
    assert "sock.bytesWritten.connect(sock.deleteLater)" in read[:read.index("sock.write(_ANSWER)")]
    calls = [line.strip() for line in answer.splitlines()[1:] if "sock." in line and not line.strip().startswith("#")]
    assert calls == ["sock.disconnectFromServer()     # nothing to answer, and nothing written that a thread of Qt's could be at"]
    assert "flush" not in read.replace("`flush()`", "")


# CR1, #993. hand_over was safe for any caller while it took the handler out itself; round 3 removed that (taking one
# out is the crash), and from then on a hand-over met no handler in Python only because both callers run before
# main() installs it. The docstring said so and nothing checked it: a caller after the install would bring #932's
# hang back on Windows with every test green, since the tests replace one_at_a_time or read only where the handler
# is installed. The class is a rule kept by the order of its callers. So the install goes through single, which
# knows of it, and a hand-over after it is refused, by either road, and so is a second handler.
_HANDS_OVER_AFTER_THE_HANDLER = '''
import json, sys
from PySide6.QtCore import QCoreApplication
from appkata import single
qt, said = QCoreApplication([]), {}
msg = {"link": "", "tray": False, "setupStopped": ""}
said["before"] = single.hand_over(msg, timeout_ms=200)           # none is there: ""
single.install_message_handler(lambda mode, context, message: None)
for name, asks in (("hand_over", lambda: single.hand_over(msg)), ("ask_again", lambda: single.ask_again(msg, 0.6)),
                   ("a second handler", lambda: single.install_message_handler(print))):
    try:
        said[name] = repr(asks())
    except RuntimeError as e:
        said[name] = "refused: " + str(e)
print(json.dumps(said))
'''


def test_a_hand_over_after_the_message_handler_is_installed_is_refused_whoever_asks(tmp_path):
    ran = _runs(tmp_path, _HANDS_OVER_AFTER_THE_HANDLER)
    assert ran is not None and ran.returncode == 0, ran and ran.stderr
    said = json.loads(ran.stdout.strip().splitlines()[-1])
    refused = "refused: hand-over refused: Qt's message handler in Python is installed (a start makes its hand-overs before single.install_message_handler)"
    assert said == {"before": "", "hand_over": refused, "ask_again": refused,
                    "a second handler": "refused: Qt's message handler is installed already: one is installed, once, and never replaced or taken out"}


# CR1, #932, its class: a wait in a start with no bound. The answer was waited for `answer_ms` at a time, anew
# after every byte, so an other end that sends and never ends its line held the start for as long as it sent; and
# how it slipped past is that the tests' other ends answered whole, or not at all. Every wait of the hand-over is
# met here by an end that never lets it finish: none that listens, one that accepts and reads nothing, and one
# that sends a byte every 50 ms for 20 s and no line's end. Each is over within the hand-over's own bounds.
_SENDS_AND_NEVER_ENDS_ITS_LINE = '''
import sys
from PySide6.QtCore import QCoreApplication, QTimer
from PySide6.QtNetwork import QLocalServer
from appkata import single
app = QCoreApplication([])
server, socks, beat = QLocalServer(), [], QTimer()
assert server.listen(single.server_name())
server.newConnection.connect(lambda: socks.append(server.nextPendingConnection()))
beat.timeout.connect(lambda: [(s.write(b"t"), s.flush()) for s in socks])
beat.start(50)
QTimer.singleShot(20000, app.quit)
print("listening", flush=True)
app.exec()
'''


def test_every_wait_of_a_hand_over_has_a_bound_whatever_the_other_end_does(be, pending, tmp_path, monkeypatch):
    import subprocess
    import sys
    from PySide6.QtNetwork import QLocalServer
    from appkata import single
    from appkata_core import install
    # what the docstring says of the bounds is what the defaults are, and it names the one wait that is Qt's own on
    # Windows (#845's review, P6-4; CR1, #939): it said each wait had a bound here, and gave 4.6 s for all of them
    import inspect
    defaults = {name: p.default for name, p in inspect.signature(single.hand_over).parameters.items() if name != "msg"}
    assert defaults == {"timeout_ms": 800, "answer_ms": 3000}
    says = " ".join(single.hand_over.__doc__.split())
    assert "0.8 s to be connected, 0.8 s for the write and 3 s for the answer: 4.6 s" in says
    assert "On Windows one wait is Qt's own, which `timeout_ms` doesn't reach" in says and "5 + 0.8 + 3 = 8.8 s" in says
    assert "Each wait has a bound" not in says
    did = pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    msg = {"link": "", "tray": False, "setupStopped": "other-account"}

    def took(**bounds):
        began = time.monotonic()
        return single.hand_over(msg, **bounds), time.monotonic() - began
    came, lasted = took(timeout_ms=300, answer_ms=300)          # none listens: the wait to be connected
    assert came == "" and lasted < 1.5
    ending = QLocalServer()                                     # accepts, reads nothing: the wait for the answer
    assert ending.listen(single.server_name())
    try:
        came, lasted = took(timeout_ms=300, answer_ms=300)
        assert came == single.UNANSWERED and 0.25 < lasted < 1.5
    finally:
        ending.close()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "QT_QPA_PLATFORM": "offscreen"}
    assert single.be_first()                                    # the AppKata that is there holds its data folder's lock (P1-2)
    with subprocess.Popen([sys.executable, "-c", _SENDS_AND_NEVER_ENDS_ITS_LINE], env=env, cwd=here, stdout=subprocess.PIPE, text=True) as sends:
        try:
            assert sends.stdout.readline().strip() == "listening"
            came, lasted = took(timeout_ms=300, answer_ms=300)  # sends, and never a line's end: the answer's one bound
            assert came == single.UNANSWERED and 0.25 < lasted < 1.5, lasted
            # the setup's own start meets it, as its own process with main()'s bounds: over in seconds, its reason kept
            began = time.monotonic()
            ran = _starts(tmp_path, "--setup-stopped=other-account")
            assert ran is not None and ran.returncode == 0 and time.monotonic() - began < 15, ran and ran.stderr
            assert own_install(be)[1]["setupNote"] == install.SETUP_STOPPED["other-account"] and did.file
            logs = "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))
            assert ("AppKata's setup installed nothing: other-account. The AppKata that is open didn't answer: "
                    "it is said at the next start") in logs
        finally:
            sends.kill()
            # ...and the lock this test took as "the AppKata that is there" goes back with it. It stayed this
            # process's: the next test that asked to be first gave it back for its own folder's, which the test of
            # let_go below counted as an unlock of its own (CI's run 53210163947, tier1 7 of 8, once a split put
            # the two in one part with no test between them that gives a lock back)
            single.let_go()


# CR1, #913 (the owner's decision B): a start of the user's that met an AppKata which didn't answer ended with nothing
# opened and nothing said outside the App log, and had to be made again. That AppKata is in the last moment of its quit,
# or its main thread is held. How it slipped past: U07-2's test above asks what such a start must not do (open a second
# AppKata) against an AppKata that is silent for good, and neither state that ends was made. The class is a start that
# gives up on an AppKata whose state passes, so each state is made here and left as it does end: the quitting AppKata
# goes, and the held one comes free.
def _a_start(tmp_path, *args):
    """A start of AppKata as a process of its own on the test's data folder, left running: the test ends it."""
    import subprocess
    import sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "QT_QPA_PLATFORM": "offscreen"}
    return subprocess.Popen([sys.executable, "-m", "appkata.app", *args, "--data-dir", str(tmp_path)], env=env, cwd=here,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _app_log(tmp_path):
    return "".join(open(f, encoding="utf-8").read() for f in glob.glob(str(tmp_path / "logs" / "*")))


def test_a_start_that_meets_an_appkata_in_the_last_moment_of_its_quit_opens_once_that_one_has_gone(be, tmp_path, monkeypatch):
    from PySide6.QtNetwork import QLocalServer
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    ending = QLocalServer()                                     # accepts, and reads nothing any more
    assert single.be_first() and ending.listen(single.server_name())
    ran = _a_start(tmp_path, "--tray")
    try:
        assert wait(ending.hasPendingConnections, 30), "the start never reached the AppKata that is quitting"
        ending.close()                                          # ...which is gone now, its socket with it
        time.sleep(0.6)                                         # its process still ends: the start asks, and opens nothing yet
        assert ran.poll() is None and "this one opens" not in _app_log(tmp_path)
        single.let_go()                                         # ...and its lock, as its process ends (P1-2)
        # the start is the first AppKata: it is there, and answers a hand-over
        opened = wait(lambda: ran.poll() is not None or single.hand_over({"link": "", "tray": True, "setupStopped": ""},
                                                                         timeout_ms=200, answer_ms=1000) == single.TAKEN, 40)
        assert opened and ran.poll() is None, f"the start ended with nothing opened: exit code {ran.poll()}, {_app_log(tmp_path)[-600:]}"
        assert "the AppKata that didn't answer this start has gone: this one opens" in _app_log(tmp_path)
    finally:
        ran.kill()
        ran.communicate()


def test_a_start_that_meets_a_held_appkata_is_answered_when_that_one_is_free_and_its_message_is_acted_on_once(be, tmp_path, monkeypatch):
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    server, got = single.listen(), []
    ran = _a_start(tmp_path)
    server.received.connect(lambda msg: got.append((msg, "the start still waits" if ran.poll() is None else "the start has gone")))
    try:
        time.sleep(5.5)                                         # this AppKata's main thread is held, past the start's first asking
        assert got == []
        assert wait(lambda: ran.poll() is not None, 20)         # ...and is free: it reads every asking that came meanwhile
        assert ran.returncode == 0
        # acted on once, however often the start asked, and while the start was still there to be told
        assert got == [({"link": "", "tray": False, "setupStopped": ""}, "the start still waits")]
        assert "didn't answer this start" not in _app_log(tmp_path)
    finally:
        ran.kill()
        ran.communicate()
        server.server.close()


def test_the_running_appkata_acts_once_on_a_starts_message_however_often_it_is_asked_and_answers_each_asking(be, tmp_path, monkeypatch):
    from PySide6.QtNetwork import QLocalSocket
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    server, got, socks = single.listen(), [], []
    server.received.connect(got.append)
    try:
        for start in ("7-1", "7-1", "7-1", "8-1", None, None):  # one start asking three times, another start, and two with no name
            sock = QLocalSocket()
            sock.connectToServer(single.server_name())
            assert sock.waitForConnected(1000)
            sock.write(json.dumps({"link": "", "tray": False, **({} if start is None else {"start": start})}).encode() + b"\n")
            sock.flush()
            socks.append(sock)
        answers = [bytearray() for _ in socks]

        def answered():
            for sock, answer in zip(socks, answers):
                answer.extend(bytes(sock.readAll()))
            return all(answer == b"taken\n" for answer in answers)
        assert wait(answered), answers                          # each asking is answered...
        assert got == [{"link": "", "tray": False}] * 4         # ...and each start's message acted on once
    finally:
        for sock in socks:
            sock.close()
        server.server.close()


# PR #970's review, P1-1 (seen on the Windows VM too: with an AppKata held and 50 connections on its pipe, one more start
# opened its own window after 6.3 s, and two ran on one data folder). A held AppKata accepts no connection, and each one
# made meanwhile keeps a place of its socket's; once they are taken a connect fails, and the hand-over said of every
# failed connect that no AppKata is there. Since #913 a start makes about five connections where it made one, so about
# the eleventh start in the time an AppKata is held opened a second one. How it slipped past: the two other ends the
# tests made were one that accepts and never answers and none at all, and a connect has a third outcome, a socket that
# is there and takes no more. The class is one answer read as another's, so each way a connect fails is made here and
# its answer asked: a socket that is full, one nobody listens on any more, and none.
_ASKS_ONCE_AND_AGAIN = '''
import json
from PySide6.QtCore import QCoreApplication
from appkata import single
app = QCoreApplication([])
msg = {"link": "", "tray": False, "setupStopped": "", "start": single.start_id()}
print(json.dumps([single.hand_over(msg, answer_ms=300), single.ask_again(msg, seconds=1)]))
'''


def test_a_socket_that_takes_no_more_connections_is_an_appkata_that_is_there_and_only_none_listening_is_none(be, tmp_path, monkeypatch):
    import socket
    from PySide6.QtNetwork import QLocalSocket
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    msg = {"link": "", "tray": False, "setupStopped": ""}
    assert single.hand_over(msg, answer_ms=300) == ""           # no socket at all: none is there
    server, held = single.listen(), []                          # an AppKata whose main thread is held: it accepts nothing
    at = server.server.fullServerName()
    try:
        for _ in range(200):                                    # other starts' askings, until its socket takes no more
            sock = QLocalSocket()
            sock.connectToServer(single.server_name())
            if not sock.waitForConnected(300):
                break
            held.append(sock)
        else:
            raise AssertionError("the socket took 200 connections nobody accepted")
        ran = _runs(tmp_path, _ASKS_ONCE_AND_AGAIN)
        assert ran is not None and ran.returncode == 0, ran and ran.stderr
        # there, and not taking connections: no first start, however long it asks
        assert json.loads(ran.stdout.strip().splitlines()[-1]) == [single.UNANSWERED, single.UNANSWERED]
    finally:
        for sock in held:
            sock.close()
        server.server.close()
        single.let_go()
    if os.name != "nt":         # a socket's file with nobody listening on it, as a crash leaves one: none is there
        left = socket.socket(socket.AF_UNIX)
        left.bind(at)
        left.close()
        try:
            assert single.hand_over(msg, answer_ms=300) == ""
        finally:
            os.remove(at)
    says = " ".join(single.hand_over.__doc__.split())
    assert "UNANSWERED too when one is there and takes no connection" in says


# PR #970's review, P1-2 (on the Windows VM two starts 16 to 48 ms apart on a fresh data folder left two AppKatas running
# 14 times of 50). Nothing made "none is there" and "I am the first" one step: two starts that both found nobody
# listening both listened, on Linux the second taking the first one's socket file, on Windows both serving the one
# pipe. How it slipped past: every test made its starts one after the other, and the socket was the only word on who
# is there, which the tests' own "AppKatas" were built to match. The class is an election that two can win, so the
# lock that decides it is asked from processes of their own: beside a holder none is the first, whatever the socket
# says and however long it asks; once the holder has gone exactly one is; and starts made at once leave one AppKata.
_IS_IT_THE_FIRST = '''
import json, logging, sys
from PySide6.QtCore import QCoreApplication
from appkata import app, single
app_ = QCoreApplication([])
logging.basicConfig(stream=sys.stderr, level=logging.INFO)
single.ASK_AGAIN_S = 1.0
if "listen" in sys.argv:
    print(json.dumps([single.be_first(), single.listen().listening]))
else:
    print(json.dumps([single.be_first(), single.let_go(), app.one_at_a_time(app.parser().parse_args([]), "")]))
'''


def test_one_start_is_the_first_on_a_data_folder_and_no_start_beside_it_takes_its_socket_or_opens(be, tmp_path, monkeypatch):
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    server, got = single.listen(), []                           # the first AppKata: the lock is its own, and it listens
    server.received.connect(got.append)
    try:
        assert server.listening and os.path.isfile(tmp_path / "appkata.lock")
        # a process beside it is not the first, and listens on nothing: this one's socket stays its own
        ran = _runs(tmp_path, _IS_IT_THE_FIRST, "listen")
        assert ran is not None and ran.returncode == 0, ran and ran.stderr
        assert json.loads(ran.stdout.strip().splitlines()[-1]) == [False, False]
        ran = _starts(tmp_path, "--tray", meanwhile=lambda start: None)        # a start is handed over to this one, still the one reached
        assert ran is not None and ran.returncode == 0 and len(got) == 1 and server.server.isListening(), ran and ran.stderr
        # Its socket gone and its process not: a moment of every quit, and of every start. Still no second AppKata.
        server.server.close()
        ran = _runs(tmp_path, _IS_IT_THE_FIRST)
        assert ran is not None and ran.returncode == 0, ran and ran.stderr
        assert json.loads(ran.stdout.strip().splitlines()[-1]) == [False, None, 0]
        assert "an AppKata is running and didn't answer this start in 1 s of asking: not opening a second one" in ran.stderr
    finally:
        server.server.close()
        single.let_go()
    ran = _runs(tmp_path, _IS_IT_THE_FIRST)                     # the holder has gone: the next start is the first
    assert ran is not None and ran.returncode == 0, ran and ran.stderr
    assert json.loads(ran.stdout.strip().splitlines()[-1]) == [True, None, None]
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("The first start on a data folder takes the folder's lock and holds it until its process ends, and only the start "
            "that holds it opens: starts made at the same moment leave one AppKata, and while a process holds the lock an "
            "AppKata is there, whatever its socket says. Where the data folder takes no lock (a folder that can't be written, a "
            "file system without locks), the socket alone says whether an AppKata is there, starts made at the same moment can "
            "leave two, and the App log says that no lock could be made. The lock is the system's own, on a file the process keeps open "
            "(`appkata.lock`): it ends with the process, however that ends, and what the file holds says nothing.") in " ".join(req[req.index("R1.9. "):].split())


# CR1, #988: R1.9 said without condition that starts made at the same moment leave one AppKata, which holds only
# where the data folder takes a lock. Where none can be made the socket alone says who is there (pass 2's remedy,
# decided), and two starts that both find no socket both open; be_first's docstring was the only place that named
# the limit. The requirement names it now, and this holds what it says of that road: the start goes by the socket,
# and its App log says why.
@pytest.mark.parametrize("socket_says, opens", [("", True), ("taken", False)], ids=["nobody answers", "an AppKata answers"])
def test_where_the_data_folder_takes_no_lock_the_socket_alone_says_who_is_there_and_the_app_log_says_so(tmp_path, monkeypatch, caplog,
                                                                                                         socket_says, opens):
    import logging
    from appkata import app, single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    monkeypatch.setattr(single, "be_first", lambda: None)
    monkeypatch.setattr(single, "hand_over", lambda msg, **kw: socket_says)
    with caplog.at_level(logging.WARNING, logger="appkata"):
        ended = app.one_at_a_time(app.parser().parse_args([]), "")
    assert ended == (None if opens else 0)                      # the first AppKata by the socket's word alone: two such starts both open
    assert "no lock can be made in the data folder: the socket alone says whether an AppKata is there" in caplog.text


def test_starts_made_at_the_same_moment_on_a_fresh_data_folder_leave_one_appkata(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from appkata import single
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    ran = [_a_start(tmp_path, "--tray") for _ in range(3)]
    try:
        assert wait(lambda: sum(r.poll() is None for r in ran) == 1, 40), [r.poll() for r in ran]
        assert sorted(r.returncode for r in ran if r.poll() is not None) == [0, 0]      # each handed over to the one that opened
        assert single.be_first() is False                       # which holds the lock, and answers
        assert single.hand_over({"link": "", "tray": True, "setupStopped": ""}, timeout_ms=500, answer_ms=3000) == single.TAKEN
        time.sleep(0.5)
        assert sum(r.poll() is None for r in ran) == 1
    finally:
        for r in ran:
            r.kill()
            r.communicate()
    # the one that opened was killed, and its lock is no live process's: the next start takes it over
    assert single.be_first()
    single.let_go()


# PR #970's review, P2-1 (a regression of P1-2's fix). The lock was Qt's lock file, which another start takes over
# only when Qt can tell from the file's own text that its process is gone: a file naming another computer (a data
# folder copied or restored while an AppKata ran, which a session's end leaves there) or holding nothing was never
# taken over, and every start gave up after 5 s of asking, for good. How it slipped past: every test's holder was a
# process of this machine, ended in the test, so the file always named a PID this machine could judge. The class is
# a lock whose release depends on its holder cleaning up, or on what the holder wrote being readable later. So the
# lock is asked here with a file left in every state a holder could leave it in, and with holders ended with no
# chance to clean up: only a process that lives holds it, and what the file says counts for nothing.
_HOLDS_THE_LOCK = '''
import sys, time
from appkata import single
print(single.be_first(), flush=True)
time.sleep(120)
'''
_LEFT_IN_THE_LOCK_FILE = {
    "nothing": b"",
    "half a line": b"12",
    "no lock file's text": b"\x00\xff not a lock file\n",
    "a process that is gone, on another computer": b"999999\nappkata\nanother-computer\n0123456789abcdef0123456789abcdef\n\n",
    "a PID that lives here, on another computer": b"%d\npython\nanother-computer\n0123456789abcdef0123456789abcdef\n\n",
}


@pytest.mark.parametrize("left", list(_LEFT_IN_THE_LOCK_FILE))
def test_a_lock_file_no_process_holds_is_taken_by_the_next_start_whatever_it_says(tmp_path, monkeypatch, left):
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    text = _LEFT_IN_THE_LOCK_FILE[left]
    (tmp_path / "appkata.lock").write_bytes(text % os.getpid() if b"%d" in text else text)
    try:
        assert single.be_first() is True
    finally:
        single.let_go()
    if left == "a process that is gone, on another computer":   # ...and the start itself opens, as its own process
        ran = _runs(tmp_path, _IS_IT_THE_FIRST)
        assert ran is not None and ran.returncode == 0, ran and ran.stderr
        assert json.loads(ran.stdout.strip().splitlines()[-1]) == [True, None, None]
        assert "not opening a second one" not in ran.stderr


@pytest.mark.parametrize("ended", ["kill", "terminate"])        # SIGKILL and SIGTERM (a session's end); on Windows TerminateProcess
def test_the_lock_is_a_live_process_s_for_as_long_as_it_lives_and_nobodys_once_it_was_ended(tmp_path, monkeypatch, ended):
    import subprocess
    import sys
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "APPKATA_DATA": str(tmp_path)}
    holder = subprocess.Popen([sys.executable, "-c", _HOLDS_THE_LOCK], env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        assert single.be_first() is False                       # held, and still held however often it is asked
        assert (tmp_path / "appkata.lock").read_bytes() == b""  # read by anyone, on Windows too (tests/test_windows.py has the lock's own tests), which takes nothing from its holder
        assert single.be_first() is False
        getattr(holder, ended)()
        holder.wait(30)
        assert single.be_first() is True                        # no handler ran, nothing was cleaned up: the lock went with the process
        assert os.path.isfile(tmp_path / "appkata.lock")
    finally:
        holder.kill()
        holder.communicate()
        single.let_go()
    assert os.path.isfile(tmp_path / "appkata.lock")            # never removed: a start could lock a new file beside the old one's holder
    assert single.be_first() is True and single.be_first() is True and single.let_go() is None


# What the lock is on each system, and that only "held by another" is False, is asked where the Windows suite runs it too:
# tests/test_windows.py (PR #970's VM run 3: this file is skipped whole there, #981).


def test_the_lock_a_start_gives_back_on_purpose_is_unlocked_before_its_file_is_closed(tmp_path, monkeypatch):
    """CR1, #986: let_go closed the lock's file and left the unlock to Windows, whose page for the lock says to
    unlock first. What the unlock is on each system is tests/test_windows.py's; here, that let_go makes it."""
    from appkata import single
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    single.let_go()                             # (whatever lock an earlier test left this process: its unlock isn't this test's)
    released, release = [], single.release_lock
    monkeypatch.setattr(single, "release_lock", lambda fd: (released.append(fd), release(fd)))
    assert single.be_first() is True
    fd = single._first[1]
    single.let_go()
    assert released == [fd] and single._first is None
    with pytest.raises(OSError):
        os.fstat(fd)
    single.let_go()                             # nothing held: nothing to give back
    assert released == [fd]
    assert single.be_first() is True            # ...and the lock is the next taker's at once
    single.let_go()


def test_a_first_start_that_cant_listen_for_the_starts_after_it_ends_and_says_so(tmp_path, monkeypatch):
    from PySide6.QtNetwork import QLocalServer
    from appkata import single
    if os.name == "nt":
        pytest.skip("a pipe's name is taken by nothing a test can put there")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    probe = QLocalServer()
    assert probe.listen(single.server_name())
    at = probe.fullServerName()
    probe.close()
    os.mkdir(at)                                                # nothing a start removes, and nothing it can listen on
    try:
        ran = _starts(tmp_path, "--tray")
        assert ran is not None and ran.returncode == 1, "it went on as an AppKata no later start could reach"
        assert "this start can't listen for the starts after it" in _app_log(tmp_path)
        assert single.be_first()                                # ...and its lock went with it
    finally:
        single.let_go()
        os.rmdir(at)


# PR #970's review, P2-3: what Qt is told and what a started app is given, by a start's own choice of its backend
# (tests/test_windows.py has the decision, and the class). In a process of its own: the choice is the process's.
# U64 (#1023): software is the tour's alone, so the tour's start is the one that chooses it, and a Windows start
# chooses nothing.
_CHOOSES_ITS_BACKEND = '''
import json, os, subprocess, sys
from appkata import app
from appkata_core import windows
names = ("QT_QUICK_BACKEND", "QMLSCENE_DEVICE")
chose = app.draw_in_software(sys.argv[1] == "tour")
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
given = []
subprocess.Popen = lambda cmd, **kw: given.append(dict(os.environ if kw.get("env") is None else kw["env"]))
windows.launch(os.path.join(os.sep, "apps", "app.exe"))         # as Open starts an installed app on Windows
qt = QGuiApplication([])
from PySide6.QtCore import QUrl
from PySide6.QtQml import QQmlComponent, QQmlEngine
engine = QQmlEngine()
made = QQmlComponent(engine)
made.setData(b'import QtQuick\\nText { text: "laid out"; property int rendering: renderType }', QUrl())
text = made.create()                    # a Text's own rendering, which its layout follows (design metrics but for native)
print(json.dumps({"chose": chose, "qt": QQuickWindow.sceneGraphBackend(),
                  "text": QQuickWindow.textRenderType().name,
                  "a text": {0: "QtRendering", 1: "NativeRendering", 2: "CurveRendering"}.get(text.property("rendering")),
                  "given": {k: v for k, v in given[0].items() if k in names},
                  "own": {k: v for k, v in os.environ.items() if k in names}}), flush=True)
w = QQuickWindow()                      # ...and what a window is then drawn with, on a line of its own
w.show()
qt.processEvents()
print(json.dumps({"drawn in software": w.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Software}), flush=True)
'''


@pytest.mark.parametrize("start", ["tour", "window"])
@pytest.mark.parametrize("users", [{}, {"QT_QUICK_BACKEND": "rhi"}, {"QMLSCENE_DEVICE": "rhi"}])
def test_only_the_tour_chooses_the_software_backend_in_qt_and_an_app_started_on_windows_is_given_only_the_users_own_choice(tmp_path, monkeypatch, users, start):
    for name in ("QT_QUICK_BACKEND", "QMLSCENE_DEVICE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in users.items():
        monkeypatch.setenv(name, value)
    ran = _runs(tmp_path, _CHOOSES_ITS_BACKEND, start)
    assert ran is not None, "still running"
    lines = [json.loads(line) for line in ran.stdout.strip().splitlines() if line.startswith("{")]
    assert lines, ran.stderr
    said, drawn = lines[0], (lines[1]["drawn in software"] if len(lines) > 1 else None)
    # PR #1022's review, P1-4: a Windows start with a backend named was held to its text rendering (R5.2.2) only by
    # where the call sits in draw_in_software's source. This is that start, run: the text rendering Qt was told is
    # asked too, and the rendering a Text then has. PR #1040's review, P1-6: the tour asks for native text as well. The
    # software backend draws every rendering alike, but a Text lays its text out by the one it has, with Qt's design
    # metrics for every rendering but native, which on Windows gives other widths: the tour left Qt's default, so its
    # screenshots and layout check measured text laid out as no user's window lays it.
    if start == "tour" and not users:   # the tour's default: software, for this process alone
        assert said == {"chose": True, "qt": "software", "text": "NativeTextRendering", "a text": "NativeRendering", "given": {}, "own": {}}
        assert ran.returncode == 0 and drawn is True, ran.stderr
        return
    # every other start chooses nothing, and the user's choice, where there is one, is the started app's too, as set
    assert said == {"chose": False, "qt": "", "text": "NativeTextRendering", "a text": "NativeRendering", "given": users, "own": users}
    if users:
        # CR1, #989: what the window is drawn with is asked here, where it can tell the cases apart. This test's
        # platform (offscreen) draws in software whenever no backend is named, chosen or not, so "drawn in software"
        # with no name set proves nothing; with the user's name set it draws with the graphics card's API, which a
        # choice made over the user's would not. Where the machine has no such API to draw with, Qt ends the
        # process as it makes the window, and says so.
        assert drawn is False or (drawn is None and ran.returncode != 0 and "graphics" in ran.stderr.lower()), (drawn, ran.returncode, ran.stderr[-500:])
    else:               # Windows' default and every system's: the graphics card's, Qt's own choice. That it draws so is the VM's to show (`QSG_INFO=1`).
        assert ran.returncode == 0, ran.stderr


# CR1, #933 (U60): what ended AppKata on Windows about a second after Install, with the graphics card's backend. Qt
# 6.12 keeps a Text's glyph nodes when its glyphs are laid out again and empties each where it is, still in the
# renderer's batch (app.draw_text_natively has the two faults that follow, one still in 6.12.1). App Detail's README
# is laid out again whenever it moves, being over 10,000 characters: the row that appears above it as an install
# starts was enough, and so is a scroll. It is no fault of Windows': the same start, from the same sources, ended
# with a segmentation fault here on Linux, and Linux draws with the graphics card's backend by default.
#
# How it slipped past: no test draws a window with Qt Quick's batch renderer. The offscreen platform has no graphics
# card and falls back to the software backend, which is also all the tour draws with, so every screen the tests and
# the tour ever drew was drawn without it; and a README of ten thousand characters is in no test's data. The class is
# a text laid out again after it was drawn, under the batch renderer. Here a start that chooses the graphics card's
# backend, as app.draw_in_software makes the choice, draws App Detail's shape with Qt's "null" graphics card, which
# runs the whole batch renderer and draws nothing: a long README with what READMEs have (a table, code in a block
# and in a line, a link), under a row that comes and goes, its color changed as a change of theme does, and
# scrolled. Before the fix this process ended with SIGSEGV at the row's first appearance, 3 of 3.
#
# U64 (#1023): native text in place of U60's curves. On Qt 6.12.0 this process ends with SIGSEGV 3 of 3 with native
# text, as with the default (the reset matrix); on 6.12.1 it passes with either here, since the distance-field
# fault's pure virtual call is Windows' (the VM's to show), so the rendering asked is held below by name.
_LAYS_A_LONG_README_OUT_AGAIN = r"""
import json, sys
from appkata import app
software = app.draw_in_software(False)        # a start that isn't the tour's: the graphics card's backend, every system's default
from appkata.backend import markdown_code_font
from PySide6.QtCore import QObject, QUrl, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
section = '''## A section

A paragraph with `code` in it, **bold** words and a [link](https://example.org), long enough to wrap in the panel.

```sh
$ tool --one './a file' --two
```

| Option | What it does |
|:---|---:|
| `--one '.*[0-9]'` | the first |
| `--two` | the second |

'''
qt = QGuiApplication([])
engine = QQmlApplicationEngine()
engine.rootContext().setContextProperty("readme", section * 45)
class Backend(QObject):         # what MarkdownText.qml asks of the backend: its code in the window's own font
    runs = []
    @Slot(QObject, str, result=int)
    def markdownCodeFont(self, text, family):
        self.runs.append(markdown_code_font(text, family))
        return self.runs[-1]
backend = Backend()
engine.rootContext().setContextProperty("backend", backend)
engine.loadData(b'''
import QtQuick
import "."

Window {
    width: 450; height: 700; visible: true
    property int changes: 0
    Flickable {
        id: flick
        anchors.fill: parent; contentHeight: col.height; clip: true
        Column {
            id: col
            width: flick.width
            Rectangle { id: progress; visible: false; width: parent.width; height: 5 }     // an install: its progress row
            MarkdownText { id: text; width: parent.width; text: readme; wrapMode: Text.WordWrap; color: "#555555" }      // as App Detail has it
        }
    }
    Timer {
        interval: 60; running: true; repeat: true
        onTriggered: {
            if (changes % 3 === 0) progress.visible = !progress.visible     // the README moves
            else if (changes % 3 === 1) text.color = progress.visible ? "#777777" : "#555555"    // a change of theme
            else flick.contentY = progress.visible ? 400 : 0                // a scroll
            if (++changes > 18) Qt.quit()
        }
    }
}
''', QUrl.fromLocalFile(sys.argv[1]))
win = engine.rootObjects()[0]
api = win.rendererInterface().graphicsApi()
qt.exec()
print(json.dumps({"software": software, "text": QQuickWindow.textRenderType().name, "characters": len(section * 45),
                  "batch renderer": api != QSGRendererInterface.GraphicsApi.Software, "changes": win.property("changes"),
                  "runs of code in the window's font": backend.runs}))
"""


# CR1, #1023 (U64): which of Qt 6.12's text faults a start meets is the patch release's (6.12.1 fixes the reset
# renderer matrix that 6.12.0 has), so what the test below proves holds only for the PySide6 it runs on. How it could
# slip past: a .venv made before the pin moved keeps its PySide6 until docs/build.md's pip line is run again, and
# every test then passes or fails on a Qt that no build carries. The class is a test of Qt's behavior run on a Qt
# other than the pinned one. So the tests' PySide6 and its shiboken6 are asked to be versions.env's PYSIDE, or the
# environment's PYSIDE where it names one to try (as the builds take it), with what to do when they aren't.
# PR #1040's review, P1-4 (the owner's answer, A): what AppKata says it runs on, pyproject.toml's range, takes the pin
# and leaves out every release R5.2.2 names as ending AppKata with native text, so a bare `pip install -e .` or an old
# .venv never meets it. How it slipped past: the range was read by no test.
QT_ENDS_NATIVE_TEXT = ("6.12.0",)


def test_the_tests_run_on_the_pyside6_the_builds_carry():
    import PySide6
    import shiboken6
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "packaging", "versions.env"), encoding="utf-8") as f:
        pinned = re.search(r'^: "\$\{PYSIDE:=([\d.]+)\}"', f.read(), re.M).group(1)
    pinned = os.environ.get("PYSIDE") or pinned
    assert (PySide6.__version__, shiboken6.__version__) == (pinned, pinned), (
        f"PySide6 {PySide6.__version__} unsupported: the builds carry {pinned} "
        "(run docs/build.md's pip install line again)")
    import tomllib
    from packaging.requirements import Requirement
    with open(os.path.join(here, "pyproject.toml"), "rb") as f:
        takes = [Requirement(d) for d in tomllib.load(f)["project"]["dependencies"]]
    takes = next(r.specifier for r in takes if r.name == "PySide6-Essentials")
    import reqdocs
    for version in QT_ENDS_NATIVE_TEXT:
        assert f"on {version} it had the same fault" in " ".join(reqdocs.item("R5.2.2").split())
    assert takes.contains(pinned) and not any(takes.contains(v) for v in QT_ENDS_NATIVE_TEXT), str(takes)


# PR #1040's review, P1-2: the test above takes the environment's PYSIDE, as the builds do, and scripts/test-tier1.sh
# offers it ("PYSIDE=6.12.2 scripts/test-tier1.sh" installs that one for its container), but the container was given
# no PYSIDE, so there the test read versions.env alone and failed every trial, with advice wrong for that run. How it
# slipped past: every run of tier 1 took the pin. The class is a name a tier acts on that its container isn't given.
# So tier 1 itself is run, its setup and docker stood in for, and what its container would be given is asked.
@pytest.mark.skipif(os.name == "nt", reason="tier 1 runs on Linux")
@pytest.mark.parametrize("named", [None, "6.99.9"])
def test_tier_1_tells_its_container_the_pyside6_it_installed(tmp_path, named):
    import shutil
    import subprocess
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "scripts", "lib-tier1.sh"), encoding="utf-8") as f:
        setup = f.read()
    # the setup that stands in does what the real one does with the name: versions.env decides it, unless it is set
    assert '. "$1/packaging/versions.env"' in setup and '"PySide6-Essentials==$PYSIDE" "shiboken6==$PYSIDE"' in setup
    for rel in ("scripts/test-tier1.sh", "packaging/versions.env"):
        os.makedirs(tmp_path / os.path.dirname(rel), exist_ok=True)
        shutil.copy(os.path.join(here, rel), tmp_path / rel)
    (tmp_path / "scripts" / "lib-tier1.sh").write_text(
        'tier1_setup() { . "$1/packaging/versions.env"; PYT="$1/py"; IMG=img; SITE="$1/site"; }\ntier1_user() { PASSWD="$1/passwd"; GROUP="$1/group"; }\n')
    stubs = {"coworker/bin/deps": "exit 0\n",
             # docker: what the container would be given as PYSIDE, by `-e NAME=value` or by `-e NAME` from its own
             "bin/docker": 'while [ $# -gt 0 ]; do\n  if [ "$1" = -e ]; then\n'
                           '    case $2 in PYSIDE=*) echo "$2" ;; PYSIDE) [ -z "${PYSIDE+x}" ] || echo "PYSIDE=$PYSIDE" ;; esac\n'
                           '    shift\n  fi\n  shift\ndone\n'}
    for rel, body in stubs.items():
        os.makedirs(tmp_path / os.path.dirname(rel), exist_ok=True)
        (tmp_path / rel).write_text("#!/bin/sh\n" + body)
        os.chmod(tmp_path / rel, 0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APPKATA_", "PYSIDE", "PY_SERIES", "FAKETIME"))}
    env["PATH"] = f"{tmp_path / 'bin'}{os.pathsep}{env.get('PATH', '')}"
    if named:
        env["PYSIDE"] = named
    ran = subprocess.run(["sh", str(tmp_path / "scripts" / "test-tier1.sh")], env=env, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    with open(os.path.join(here, "packaging", "versions.env"), encoding="utf-8") as f:
        pinned = re.search(r'^: "\$\{PYSIDE:=([\d.]+)\}"', f.read(), re.M).group(1)
    assert ran.stdout.split() == [f"PYSIDE={named or pinned}"], (ran.stdout, ran.stderr)


def test_a_long_readme_laid_out_again_under_the_graphics_cards_backend_doesnt_end_appkata(tmp_path, monkeypatch):
    monkeypatch.delenv("QMLSCENE_DEVICE", raising=False)
    monkeypatch.setenv("QT_QUICK_BACKEND", "rhi")           # the graphics card's backend, named: offscreen, Qt takes the software one
    monkeypatch.setenv("QSG_RHI_BACKEND", "null")           # ...with Qt's graphics card that draws nothing
    qml = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "appkata", "qml")
    ran = _runs(tmp_path, _LAYS_A_LONG_README_OUT_AGAIN, os.path.join(qml, "readme.qml"))      # beside AppKata's QML: its MarkdownText
    assert ran is not None and ran.returncode == 0, (ran and ran.returncode, ran and ran.stderr[-2000:])
    said = json.loads(ran.stdout.strip().splitlines()[-1])
    assert said.pop("characters") > 10_000                  # Qt lays a text out again as it moves only past that
    # the README is App Detail's own kind of text, which lays it out once more to put its code in the window's font
    # (PR #1022's VM run, finding 1): 4 runs of code a section, once the text is made
    assert said.pop("runs of code in the window's font")[-1] == 4 * 45
    assert said == {"software": False, "text": "NativeTextRendering", "batch renderer": True, "changes": 19}
    # the rule is the main window's, for every system (PR #1022's review, P1-3), with Windows' default beside it
    import reqdocs
    text = " ".join(reqdocs.item("R5.2.2").split())
    # ...naming the renderings that have the fault, and every change that sets it off: only a move needs a long text (P1-2)
    assert ("With the graphics card's backend, on any system, AppKata asks Qt to draw its text natively (Qt's native "
            "text rendering, the system's own glyphs). Qt 6.12's default text rendering (distance field) ends AppKata "
            "when a text is laid out again after it was drawn: its text, color or width changed, or a text of more "
            "than 10,000 characters moved (a fault of Qt's). Native text holds from Qt 6.12.1, the version AppKata "
            "carries; on 6.12.0 it had the same fault. That backend is every system's default, Windows' included "
            "(R15.13). The tour, which draws with Qt's software backend, asks for native text too: Qt lays a text out "
            "by the rendering asked, with its design metrics for every rendering but native, so the tour's screenshots "
            "and layout check (R5.2.1) measure text laid out as a user's window lays it.") in text
    # ...to the paragraph's end: the sentence #933's change rewrote (PR #1040's review, P1-5), and the tour's (P1-6)
    # P1-1: the function's own words say what is asked, and how far each fault reaches it (U64: on the Qt carried)
    from appkata import app
    says = " ".join(app.draw_text_natively.__doc__.split())
    assert says.startswith("Ask Qt to draw every Text natively")
    assert "the setting means nothing" not in says and "in every start, the tour's too (R5.2.2)" in says   # P1-6
    for words in ("Qt 6.12.0 and 6.12.1, the default text rendering, which is why it isn't used",
                  "6.12.1, the version AppKata carries, has the fix", "A native glyph node keeps its material"):
        assert words in says, words
    assert "R5.2.2" in reqdocs.item("R15.13") and "natively" not in reqdocs.item("R15.13")    # said once, with a pointer each way
    # ...and no text of AppKata's asks for a rendering of its own, which Qt takes over the window's
    files = [n for n in sorted(os.listdir(qml)) if n.endswith(".qml")]
    assert len(files) > 40
    for name in files:
        with open(os.path.join(qml, name), encoding="utf-8") as f:
            assert "renderType" not in f.read(), name


# CR1, #1004 (PR #970's VM run 3): `appkata -style fusion` read `fusion` as the link. Qt's own options are left to Qt
# as arguments AppKata doesn't know, and one whose value is the next argument left that value behind, alone, where
# the one argument AppKata takes without a name is the link. How it slipped past: every test and script wrote Qt's
# options with `=`. The class is an option of another program's whose value is a separate argument, so each one Qt
# has is asked here in both forms, and the arguments are read as main() reads them.
def test_qts_own_options_keep_their_values_and_only_a_link_is_the_link():
    from appkata import app

    def read(*argv):
        a, qt_args = app.arguments(list(argv))
        return a.link, a.tray, qt_args
    assert read("-style", "fusion") == ("", False, ["-style", "fusion"])
    assert read("-style=fusion") == ("", False, ["-style=fusion"])
    # (with a link Qt is given nothing from the command line: CR1, #376, tests/test_audit_log_explore.py)
    assert read("--style", "fusion", "--tray", "appkata://add/x") == ("appkata://add/x", True, [])
    assert read("appkata://add/x", "-platform", "offscreen", "-qwindowtitle", "a b") == ("appkata://add/x", False, [])
    for name in sorted(app.QT_TAKES_A_VALUE):
        assert read(f"-{name}", "value") == ("", False, [f"-{name}", "value"]), name
        assert read(f"-{name}=value") == ("", False, [f"-{name}=value"]), name
    assert read("-reverse", "--tray") == ("", True, ["-reverse"])                                # an option of Qt's with no value takes none
    assert read("-style") == ("", False, ["-style"])                                            # ...and one with none given is Qt's to refuse
    assert read("--", "-style") [0:2] == ("-style", False)                                      # after `--` everything is AppKata's own
    assert app.names_a_style(["-style", "fusion"]) and app.names_a_style(["--style=fusion"]) and not app.names_a_style(["-stylesheet", "x.qss", "style"])
    main = open(app.__file__, encoding="utf-8").read().split("\ndef main(")[1]
    assert main.index("a, qt_args = arguments(") < main.index("basic_style(qt_args)") < main.index("QApplication([sys.argv[0]] + qt_args)")


# PR #1018's review, P1-11: #1004's list of the options whose value is the next argument was written from Qt's
# documentation of QApplication and QGuiApplication, and missed `-title` and `-icon`, and the xcb platform's own
# `-name` and `-visual`: `appkata -title Notes` still read `Notes` as the link. How it slipped past: the test above
# asks every name in the list, which says nothing of a name that isn't in it. The class is a list kept by hand of
# what another program takes. So the options are read out of Qt's own libraries, the ones this Python runs, and each
# is in the list or judged here as one that takes no value or isn't an option at all.
_QT_OPTIONS_WITH_NO_VALUE = {"reverse": "QGuiApplication's: right to left", "dograb": "xcb's, for debugging", "nograb": "xcb's, for debugging",
                             "widgetcount": "QApplication's: counts widgets at the end", "qdebug": "QApplication's, for testing",
                             "qdevel": "QApplication's, for testing", "testability": "QGuiApplication's: loads the testability plugin"}
_NOT_OPTIONS = {"editable", "enabled", "frameless", "sunken",       # words a style sheet's selectors are told apart by
                "arevmda", "geok", "hak", "hbot", "hbsc", "lux", "navajo", "provenc", "syre", "syrj", "syrn",     # font language tags
                "inf", "nan"}                                       # QtCore's text for a number that is none


@pytest.mark.skipif(os.name == "nt", reason="reads the Linux wheel's Qt libraries")
def test_every_option_qts_own_libraries_take_is_one_whose_value_is_kept_or_is_judged():
    import re
    import PySide6
    from appkata import app
    found, forms = {}, {}
    # an option is kept as its own text, `-name`, or with the `=` it is matched by, `-style=` (QtGui keeps `-style`
    # that way alone); and QtCore has options too (`-qmljsdebugger`). The read saw neither form of those two, so a
    # new option kept like either passed it unseen (PR #1018's review, P2-6): both are in what it must find.
    for lib in ("Core", "Gui", "Widgets", "XcbQpa"):
        with open(os.path.join(os.path.dirname(PySide6.__file__), "Qt", "lib", f"libQt6{lib}.so.6"), "rb") as f:
            for name, equals in re.findall(rb"\x00-([a-z]{3,24})(=?)(?=\x00)", f.read()):
                found.setdefault(name.decode(), lib)
                forms.setdefault(name.decode(), set()).add(equals.decode())
    assert {"title", "icon", "name", "visual", "display", "geometry", "platform", "reverse", "style", "qmljsdebugger"} <= set(found), sorted(found)    # the read finds them
    assert found["qmljsdebugger"] == "Core" and "=" in forms["style"] and "" in forms["title"]      # ...in each library and in each form
    unjudged = {name: lib for name, lib in found.items() if name not in app.QT_TAKES_A_VALUE | set(_QT_OPTIONS_WITH_NO_VALUE) | _NOT_OPTIONS}
    assert not unjudged, f"options of Qt's that are in no list: {unjudged}"
    assert not app.QT_TAKES_A_VALUE & (set(_QT_OPTIONS_WITH_NO_VALUE) | _NOT_OPTIONS)
    ours, qts = app.qt_options(["-title", "Notes", "-icon", "x.png", "--name", "notes", "-visual", "TrueColor", "appkata://add/x"])
    assert (app.parser().parse_known_args(ours)[0].link, qts) == ("appkata://add/x", ["-title", "Notes", "-icon", "x.png", "--name", "notes", "-visual", "TrueColor"])

# CR1, #982: the Basic style was `QT_QUICK_CONTROLS_STYLE=Basic` in AppKata's own environment, which every app it
# started was given. It is chosen in Qt now, where the user named none. In a process of its own: the choice is the
# process's, and Qt keeps the first.
_CHOOSES_ITS_STYLE = '''
import json, os, sys
from appkata import app
chose = app.basic_style(sys.argv[1:])
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
qt = QGuiApplication(["appkata"] + sys.argv[1:])
engine = QQmlApplicationEngine()
engine.loadData(b"import QtQuick; import QtQuick.Controls; ApplicationWindow { Button { text: 'x' } }")
print(json.dumps({"chose": chose, "style": QQuickStyle.name(), "loaded": bool(engine.rootObjects()),
                  "own": os.environ.get("QT_QUICK_CONTROLS_STYLE")}))
'''


@pytest.mark.parametrize("users, args, style", [({}, [], "Basic"), ({"QT_QUICK_CONTROLS_STYLE": "Fusion"}, [], "Fusion"), ({}, ["-style", "Fusion"], "Fusion"),
                                                ({}, ["-style=Fusion"], "Fusion")], ids=["none named", "the environment's", "-style", "-style="])
def test_the_basic_style_is_chosen_in_qt_unless_the_user_named_one_and_nothing_is_written_for_it(tmp_path, monkeypatch, users, args, style):
    monkeypatch.delenv("QT_QUICK_CONTROLS_STYLE", raising=False)
    for name, value in users.items():
        monkeypatch.setenv(name, value)
    ran = _runs(tmp_path, _CHOOSES_ITS_STYLE, *args)
    assert ran is not None and ran.returncode == 0, ran and ran.stderr
    said = json.loads(ran.stdout.strip().splitlines()[-1])
    assert said == {"chose": style == "Basic", "style": style, "loaded": True, "own": users.get("QT_QUICK_CONTROLS_STYLE")}


# PR #970's Windows VM run, V1 (a regression of #912's fix): every start wrote a WARNING of Qt's to the App log,
# 'Parameter "visibility" is not declared', from Main.qml's onVisibilityChanged, which read the signal's own parameter
# by its name. How it slipped past: the tests that load Main.qml read what the window does, and nothing read what Qt
# said while it did it; the VM's App log was the first reader. The class is a QML handler that relies on a parameter
# Qt injects, and more widely anything Qt warns of as the window opens, so a start is made here as its own process,
# its window shown and a second start handed over to it, and its App log asked for any line of Qt's at WARNING or
# above. What a handler says that runs only later (a dialog's) is still read by nothing.
def test_a_start_that_opens_its_window_and_takes_a_second_start_logs_no_warning_of_qts(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from appkata import single
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    ran = _a_start(tmp_path)
    try:
        msg = {"link": "", "tray": False, "setupStopped": ""}
        assert wait(lambda: ran.poll() is not None or single.hand_over(msg, timeout_ms=200, answer_ms=1000) == single.TAKEN, 40)
        assert ran.poll() is None, ran.communicate()
        time.sleep(0.3)
    finally:
        ran.kill()
        ran.communicate()
        single.let_go()
    # every line of Qt's at WARNING or above, but the one this test's own platform says (offscreen has no window system)
    said = [line for line in _app_log(tmp_path).splitlines() if " appkata.qt: " in line and " DEBUG " not in line
            and " INFO " not in line and "This plugin does not support raise()" not in line]
    assert said == []


# CR1, #946: no start stays for good, whatever holds it. The hand-over's own bounds end a wait that Qt ends; a call
# of Qt's that never returns keeps Python's lock, and then nothing of Python's runs in the start to notice, which is
# how 12 starts stayed on the VM (#932). #845's first deadline for it (30c8633) ended the process by faulthandler's
# exit, which on Windows never ended it, and was taken out again. How that slipped past: its test ran on Linux alone,
# where that exit works, and the one platform the deadline was for had no run of it before the VM's. The class is a
# last resort proven where it isn't needed, so the deadline has a test on each platform: this one for Linux, and
# tests/test_windows.py's for Windows, which the VM's test run takes. Here the socket's first wait never returns,
# with Python's lock kept as a call of Qt's keeps it.
_NEVER_RETURNS = ("import ctypes, sys\n"
                  "from PySide6.QtNetwork import QLocalSocket\n"
                  "from appkata import app, single\n"
                  "class Held(QLocalSocket):\n"
                  "    def waitForConnected(self, ms):\n"
                  "        ctypes.PyDLL(None).pause()\n"        # PyDLL keeps Python's lock for the call
                  "single.QLocalSocket = Held\n"
                  "app.LAST_RESORT_S = 3\n"
                  "sys.argv[0] = 'appkata'\n"
                  "sys.exit(app.main())\n")


def test_a_start_that_is_held_for_good_is_ended_at_its_deadline_and_the_next_start_keeps_its_reason(be, pending, tmp_path, monkeypatch, caplog):
    import logging
    from appkata import app
    from appkata_core import install
    caplog.set_level(logging.INFO, logger="appkata")
    did = pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    assert __import__("appkata.single", fromlist=["x"]).be_first()      # an AppKata is there: the start hands over to it
    began = time.monotonic()
    ran = _runs(tmp_path, _NEVER_RETURNS, "--setup-stopped=other-account", "--data-dir", str(tmp_path))
    lasted = time.monotonic() - began
    assert ran is not None and ran.returncode == 1 and 3 <= lasted < 20, (lasted, ran and ran.stderr)
    left = glob.glob(str(tmp_path / "start-*.hung"))
    assert len(left) == 1 and "setupNote" not in own_install(be)[1]
    with open(left[0], encoding="utf-8") as f:
        why, where = f.read().split("\n", 1)
    assert why == "other-account" and where.startswith("Timeout (0:00:03)!") and "in waitForConnected" in where and "in hand_over" in where
    assert app.ended_starts() == [("other-account", where.strip(), left[0])] and os.path.exists(left[0])       # kept first, removed after
    app.starts_that_never_ended()                               # the next start, whatever it is for
    version, rec = own_install(be)
    assert rec["setupNote"] == install.SETUP_STOPPED["other-account"] and (version, rec["pendingSetup"]) == ("9.9.9", did.file)
    said = "\n".join(caplog.messages)
    assert "a start of AppKata didn't end by itself: Timeout (0:00:03)!" in said and "in waitForConnected" in said
    assert ("AppKata's setup installed nothing: other-account. The start that came to say so didn't end by itself: "
            "it is said when the window next opens") in said
    assert glob.glob(str(tmp_path / "start-*.hung")) == [] and app.ended_starts() == []       # said once


def test_a_start_that_ends_in_time_leaves_nothing_and_is_ended_by_no_deadline(tmp_path):
    ran = _runs(tmp_path, "import time\nfrom appkata import app\nwith app.last_resort('other-account', 1):\n    pass\n"
                          "time.sleep(2.5)\nprint('still here')\n")
    assert ran is not None and (ran.returncode, ran.stdout.strip()) == (0, "still here"), ran and ran.stderr
    assert glob.glob(str(tmp_path / "start-*.hung")) == []


# PR #970's VM run, V4, and its review's P1-5. A start that was taken kept an earlier start's reason itself, after its
# hand-over: into the record of an AppKata whose window was open, which reads it when the window opens, so it was said
# only after a minimize and restore. How it slipped past (P1-5): every test of what an earlier start left called
# starts_that_never_ended directly, and no start was run with such a file there, so where a start takes it up, and what
# the user then sees, was held by nothing. The class is a step tested apart from the start that makes it, so each kind
# of start is run here as a process with a file an earlier start left: one that an AppKata takes (its window open, then
# closed), the setup's own that no AppKata takes, and one that is the first AppKata.
def _left_by_an_earlier_start(tmp_path):
    left = tmp_path / "start-left.hung"
    left.write_text("other-account\nRaised: RuntimeError: database is locked\n", encoding="utf-8")
    return left


def test_what_an_earlier_start_left_is_taken_up_by_the_appkata_that_takes_the_next_start_and_said_in_its_open_window(be, pending, tmp_path, monkeypatch):
    from appkata import app, single
    from appkata_core import install
    pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    reason, kept, shown = install.SETUP_STOPPED["other-account"], [], []
    be.toastKept.connect(lambda kind, text: kept.append((kind, text)))
    server = single.listen()
    server.received.connect(lambda msg: app.from_other(msg, be, lambda view="": shown.append(view), lambda link: None))
    try:
        be.windowShown()                                        # the running AppKata, its window open
        left = _left_by_an_earlier_start(tmp_path)
        ran = _starts(tmp_path, meanwhile=lambda start: None)
        assert ran is not None and ran.returncode == 0 and shown == [""], ran and ran.stderr
        # said at once, in the window that is open, as what was kept is said; nothing waits in the record
        assert kept == [("error", reason)] and "setupNote" not in own_install(be)[1] and not left.exists()
        be.keptToastClosed()                                    # (the message closed, as its x does)
        be.windowHidden()                                       # closed to the tray: kept, and said when it is opened
        left = _left_by_an_earlier_start(tmp_path)
        ran = _starts(tmp_path, "--tray", meanwhile=lambda start: None)
        assert ran is not None and ran.returncode == 0 and shown == [""], ran and ran.stderr
        assert len(kept) == 1 and own_install(be)[1]["setupNote"] == reason and not left.exists()
        be.windowShown()
        assert kept == [("error", reason)] * 2 and "setupNote" not in own_install(be)[1]
    finally:
        server.server.close()
        single.let_go()


def test_what_an_earlier_start_left_is_kept_by_the_setups_own_start_no_appkata_takes_and_by_the_first_appkata(be, pending, tmp_path, monkeypatch):
    from appkata import single
    from appkata_core import install
    pending("everyone")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    reason = install.SETUP_STOPPED["other-account"]
    left = _left_by_an_earlier_start(tmp_path)
    ran = _starts(tmp_path, "--setup-stopped=other-account")    # no AppKata: it keeps what was left, then its own
    assert ran is not None and ran.returncode == 0, ran and ran.stderr
    assert own_install(be)[1]["setupNote"] == reason and not left.exists()
    log_ = _app_log(tmp_path)
    assert log_.index("The start that came to say so didn't end by itself") < log_.index("No AppKata is open: it is said at the next start")
    assert single.be_first() and single.let_go() is None        # ...and its lock went with it
    be.windowShown()                                            # said, and dropped
    assert "setupNote" not in own_install(be)[1]
    left = _left_by_an_earlier_start(tmp_path)
    ran = _a_start(tmp_path, "--tray")                          # a start of the user's, and the first AppKata
    try:
        # by itself, before any start is handed to it (which takes such a file up too, as the test above has it)
        assert wait(lambda: ran.poll() is not None or not left.exists(), 20) and ran.poll() is None, "the first AppKata left the file"
        msg = {"link": "", "tray": True, "setupStopped": ""}
        assert wait(lambda: ran.poll() is not None or single.hand_over(msg, timeout_ms=200, answer_ms=1000) == single.TAKEN, 40)
        assert ran.poll() is None, ran.communicate()
        # kept for its window to say when it opens, which with no tray to start in (this test's platform) is at once
        said = _app_log(tmp_path).split("No AppKata is open: it is said at the next start")[1]
        assert "The start that came to say so didn't end by itself: it is said when the window next opens" in said and not left.exists()
        assert own_install(be)[1].get("setupNote") == reason or f"said as the window opens, why AppKata's setup installed nothing: {reason}" in said
    finally:
        ran.kill()
        ran.communicate()


# What a start's file says, and what the next start makes of it: #845's pass 6 found four faults in the first
# deadline's files (P6-1, P6-2, P6-3 and P6-5, the findings that went with its revert), each a state of the file nobody
# had made. So each state is made here, in a data folder with a `[` in its path.
def test_what_an_earlier_start_left_is_read_by_how_that_start_ended(be, pending, tmp_path, monkeypatch, caplog):
    import logging
    from appkata import app, backend
    from appkata_core import install
    caplog.set_level(logging.INFO, logger="appkata")
    pending("everyone")
    data = tmp_path / "a [b] c"
    data.mkdir()
    monkeypatch.setenv("APPKATA_DATA", str(data))
    with app.last_resort("other-account", 30):                  # two starts at once have a file each (P6-2: one name per PID)
        with app.last_resort("", 30):
            now_ = sorted(glob.glob(str(glob.escape(str(data)) + "/start-*.hung")))
            assert len(now_) == 2 and sorted(open(f, encoding="utf-8").read() for f in now_) == ["\n", "other-account\n"]
            assert app.ended_starts() == []                     # ...and a start that is at its hand-over now is left alone
    assert os.listdir(data) == []                               # each ended by itself, and removed its file
    with pytest.raises(RuntimeError):
        with app.last_resort("other-account", 30):              # P6-1: an error inside leaves the file, saying so
            raise RuntimeError("database is locked")
    raised = os.path.join(data, os.listdir(data)[0])
    assert open(raised, encoding="utf-8").read() == "other-account\nRaised: RuntimeError: database is locked\n"
    (data / "start-couldnt-remove.hung").write_text("other-account\nEnded by itself\n", encoding="utf-8")       # P6-1: its remove failed then
    (data / "start-killed.hung").write_text("other-account\n", encoding="utf-8")
    (data / "start-killed-long-ago.hung").write_text("\n", encoding="utf-8")
    old = time.time() - 3 * app.LAST_RESORT_S - 1
    os.utime(data / "start-killed-long-ago.hung", (old, old))
    (data / "start-timed-out.hung").write_text("\nTimeout (0:00:30)!\nThread 0x1 (most recent call first):\n", encoding="utf-8")
    (data / "not-a-start.hung").write_text("x", encoding="utf-8")
    found = app.ended_starts()
    assert sorted((why, how.split("\n")[0]) for why, how, _ in found) == [
        ("", ""), ("", "Timeout (0:00:30)!"), ("other-account", "Raised: RuntimeError: database is locked")]
    assert sorted(os.listdir(data)) == sorted(["not-a-start.hung", "start-killed-long-ago.hung", "start-killed.hung", "start-timed-out.hung",
                                               os.path.basename(raised)])      # the one that ended by itself is gone, with nothing said
    # P6-5: a reason is kept before its file is removed, and what one file raises is that file's alone
    keep, kept = backend.keep_setup_note, []

    def keep_setup_note(db, text, kind="error"):
        if not kept:
            kept.append("raised")
            raise OSError("database is locked")
        kept.append(text)
        return keep(db, text, kind)
    monkeypatch.setattr(backend, "keep_setup_note", keep_setup_note)
    monkeypatch.setenv("APPKATA_DATA", str(data))
    import shutil
    shutil.copy(tmp_path / "appkata.db", data / "appkata.db")
    (data / "start-zz-second.hung").write_text("other-account\nRaised: OSError: x\n", encoding="utf-8")
    app.starts_that_never_ended()
    assert kept == ["raised", install.SETUP_STOPPED["other-account"]]
    left = sorted(n for n in os.listdir(data) if n.startswith("start-"))
    assert left == sorted(["start-killed.hung", os.path.basename(raised)])      # the live one, and the one whose reason wasn't kept
    assert "taking up what an earlier start left in " + raised in "\n".join(caplog.messages)
    assert "a start of AppKata didn't end by itself: it was ended from outside, at its hand-over" in caplog.messages


def test_a_start_with_no_file_of_its_own_goes_on_to_its_hand_over_under_its_deadline(tmp_path, monkeypatch, caplog):
    import logging
    import tempfile
    from appkata import app
    caplog.set_level(logging.INFO, logger="appkata")
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(tempfile, "mkstemp", full)
    done = []
    with app.last_resort("other-account", 30):
        done.append(1)
    assert done == [1] and any("this start keeps no file of its own while it hands over" in m for m in caplog.messages)
    monkeypatch.undo()
    ran = _runs(tmp_path, "import ctypes, tempfile\nfrom appkata import app\n"
                          "def full(*a, **k): raise OSError(28, 'No space left on device')\n"
                          "tempfile.mkstemp = full\n"
                          "with app.last_resort('other-account', 2):\n    ctypes.PyDLL(None).pause()\n", seconds=30)
    assert ran is not None and ran.returncode == 1 and glob.glob(str(tmp_path / "start-*.hung")) == []     # ended all the same


# PR #970's review, P1-4: last_resort says nothing in it stops a start, and called _terminate_after outside its own
# `try`s, so an error in making the Windows timer would have ended the start the timer is for. How it slipped past:
# the timer's tests make it where it can be made. The class is a helper whose failure is its caller's, so it is made
# to fail here in each step, and gives None, the road that logs and goes on.
@pytest.mark.parametrize("fails", ["no WinDLL", "a name kernel32 hasn't", "an argument ctypes won't take"])
def test_the_timer_that_ends_a_start_on_windows_gives_none_and_no_error_when_it_cant_be_made(fails, monkeypatch, caplog):
    import ctypes
    import inspect
    from appkata import app

    class Kernel32:
        TerminateProcess = None                                 # nothing ctypes.cast takes for a function

        def __getattr__(self, name):
            if fails == "a name kernel32 hasn't":
                raise AttributeError(f"function '{name}' not found")
            return types.SimpleNamespace()

    def win_dll(name, **how):
        if fails == "no WinDLL":
            raise OSError("no kernel32")
        return Kernel32()
    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
    assert app._terminate_after(1) is None
    assert "making the timer that ends this start at its deadline" in caplog.text
    says = inspect.getsource(app.last_resort)                   # ...which last_resort logs, and goes on with no deadline
    assert 'call_off = _terminate_after(seconds + _AFTER_THE_DUMP_S)\n        if call_off is None:\n            log.warning(' in says


def test_a_starts_deadline_is_past_every_bound_of_its_hand_over_and_the_requirement_names_it():
    import inspect
    from appkata import app, single
    bounds = {name: p.default / 1000 for name, p in inspect.signature(single.hand_over).parameters.items() if name != "msg"}
    first = 2 * bounds["timeout_ms"] + bounds["answer_ms"]
    again = single.ASK_AGAIN_S + 0.3 + 0.3 + 1.0                # the last asking begins just inside ASK_AGAIN_S (ask_again's own bounds)
    qts = 5.0                                                   # Windows: a busy pipe's connect, which no bound of ours reaches (#939)
    assert (first, round(first + again, 1), round(first + again + 2 * qts - 0.3, 1)) == (4.6, 11.2, 20.9)
    assert app.LAST_RESORT_S == 30 > first + again + 2 * qts
    assert app._AFTER_THE_DUMP_S == 2                           # R1.9's "on Windows 2 seconds later" (PR #970's review, P1-6)
    # ...and the comment that gives the sums says what else the deadline is over, which they don't count (P1-7): a start's
    # writes of AppKata's record wait for the database's lock, up to sqlite3's own default
    import sqlite3
    from appkata_core import db
    with open(app.__file__, encoding="utf-8") as f:
        margin = f.read().split("LAST_RESORT_S = 30")[0].rsplit("# ----", 1)[1]
    assert "the database's work is inside it too" in " ".join(margin.replace("#", " ").split())
    assert "sqlite3.connect(path, check_same_thread=False, isolation_level=None)" in inspect.getsource(db.DB.__init__)
    assert sqlite3.connect(":memory:").execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert first + again + 2 * qts - 0.3 + 5.0 < app.LAST_RESORT_S
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("Every wait of a hand-over has a bound, and a start has one deadline over all of it as a last resort: a start that is "
            "neither the first AppKata nor ended 30 seconds after it began its hand-over, whatever holds it, is ended there (on "
            "Windows 2 seconds later, once where it was held is written), by the system and with an exit code that isn't 0. The App log of the next start says where it was held, and the setup's "
            "reason it carried is kept by that start (R2.11.5).") in " ".join(req[req.index("R1.9. "):].split())
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("And when that start itself never ends and is ended at its deadline (R1.9), the next start of AppKata keeps the reason "
            "it carried; an AppKata that takes that start with its window open says it at once.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# #845's review, U04b2-4. How it slipped past: the test above ends the setup in a way that is said without a
# hitch. The quit hung on the last line of the function that says it, and no test had that function fail.
@pytest.mark.parametrize("fails", ["forgetting the setup", "reading the record"])
def test_a_quit_that_waited_for_appkatas_setup_still_goes_when_saying_how_the_setup_ended_fails(be, slow, pending, fails, monkeypatch, caplog):
    import sqlite3
    from appkata_core import APPKATA_REPO, install

    def start_own_setup(rec, args):
        assert held.wait(20)
        raise install.SetupChanged("Update not installed: downloaded setup missing. Update again")

    def refuses(*a):
        raise sqlite3.OperationalError("database is locked")
    did, held = pending("me"), threading.Event()
    monkeypatch.setattr(install, "start_own_setup", start_own_setup)
    be.restartSelf()
    be.quitConfirmed({})
    assert slow.hidden == [1] and be._then is not None
    if fails == "forgetting the setup":
        monkeypatch.setattr(be, "_forget_pending_setup", refuses)
    else:
        be.db.x("UPDATE installs SET record=? WHERE url=?", ("{not json", APPKATA_REPO))
    held.set()
    assert wait(lambda: did.quits == [1], 4)                    # the quit goes ahead all the same
    assert be._then is None and not be._setup_runs
    assert [r.levelname for r in caplog.records if "saying how AppKata's setup ended" in r.getMessage()] == ["ERROR"]


def test_install_appkata_that_fails_says_what_was_not_installed_and_why(be, monkeypatch):
    # #1025's review, P1-5: the toast was "Not installed: <cause>", with no thing: R5.5.2's form is "<thing> <state>:
    # <cause>", and the thing here is the product, named as "AppKata 1.2 installed." names it. No test said the toast.
    from appkata import backend
    toasts = []
    be.toast.connect(lambda k, text: toasts.append((k, text)))

    def no_room(*a, **kw):
        raise OSError("not running as an AppImage")
    monkeypatch.setattr(backend.selfinstall, "install_self", no_room)
    assert be._install_self(False) is False
    assert toasts == [("error", "AppKata not installed: not running as an AppImage")]


def test_install_appkata_while_appkatas_setup_runs_asks_and_waits_as_quit_does(be, slow, pending, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.05)
    did = pending("me")
    ran = []
    monkeypatch.setattr(be, "_install_self", lambda delete: ran.append(delete) or True)
    be.restartSelf()
    assert wait(did.runs.is_set)
    be.installSelf(True)
    assert slow.asked == [{"then": "installSelf", "deleteDownload": True}] and ran == []
    be.quitConfirmed(slow.asked[0])
    assert not wait(lambda: ran, 0.3)
    did.over.set()
    assert wait(lambda: ran == [True])


def test_the_requirements_say_what_a_quit_does_while_appkatas_setup_runs():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    assert ("Nor can AppKata's own Windows setup once Restart AppKata has started it (R2.11.5): while it runs, Quit and Install ask "
            'the same question, which lists it as "AppKata\'s update", and AppKata quits when the setup has ended, unless the '
            "setup closes it first.") in said
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())
    assert ("A Quit while the setup runs asks first and then waits for the setup's end with the window closed (R1.7.3), so the "
            "file stays held; the close the setup itself asks for is never kept waiting.") in said


# CR1, #910: on the VM a declined UAC prompt for an Everyone update ended the setup with exit code 2, never 1223, so it
# was said as "Windows' prompt for it was declined, or the setup failed", the one sentence every code had. How it
# slipped past: the test made that sentence from the scope alone, as the code did, so no code's words were asked. The
# class is an exit code said by less than it means, so each code's sentence is written out here (_exit_says).
@pytest.mark.parametrize("scope", ["me", "everyone"])
@pytest.mark.parametrize("code", [1, 2, 5, 7])
def test_a_setup_that_ends_with_appkata_still_open_installed_nothing_and_appkata_says_so(be, slow, pending, scope, code, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.05)
    did = pending(scope)
    did.answer = code                                           # as a setup whose UAC prompt was declined: it ends, having closed nothing
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert did.quits == [] and slow.quits == [] and len(did.started) == 1
    assert did.toasts[1] == ("error", _exit_says(code, scope))
    assert (code == 2) == ("cancelled" in did.toasts[1][1]) and (code != 2) == ("setup failed" in did.toasts[1][1])
    assert ("Windows' prompt declined" in did.toasts[1][1]) == ((scope, code) == ("everyone", 2))
    # the update is as it was before the button, and so is AppKata: installs start again
    assert own_install(be)[0] == "9.9.9" and own_install(be)[1]["pendingSetup"] == did.file and os.path.isfile(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    did.answer = None                                           # ...and the next restart runs the same setup
    be.restartSelf()
    be.quitConfirmed(slow.asked[0])
    assert wait(did.runs.is_set) and len(did.started) == 2 and did.started[1]["bytes"] == SETUP_BYTES


def test_a_setup_that_installed_and_left_appkata_open_is_said_as_installed(be, pending, monkeypatch):
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.05)
    did = pending("me")
    did.answer = 0
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 2 and not be._closing)
    assert did.toasts[1] == ("info", "Restart to finish update")
    assert did.quits == []
    # PR #970's review, P1-10 (latent): the record went on naming the setup, so the Restart AppKata those words point at
    # ran it again, a second install and for Everyone a second UAC prompt. How it slipped past: this test ended at the
    # toast, and the button it sends the user to was never pressed after it. The setup is forgotten with its file,
    # and the button starts the installed version, which is the program this AppKata runs from, and quits.
    import subprocess
    import sys
    version, rec = own_install(be)
    assert version == "9.9.9" and not any(k in rec for k in ("pendingSetup", "pendingSha256", "pendingSignature")) and not os.path.exists(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **how: started.append(cmd))
    monkeypatch.setattr(sys, "frozen", True, raising=False)     # as the installed appkata.exe is
    be.restartSelf()
    assert wait(lambda: did.quits == [1]) and started == [[sys.executable]] and len(did.started) == 1      # no setup a second time
    # #845's pass 5, P5-7 (the owner's decision A, with the owner's words; CR1, #921): R2.11.5 said every end with AppKata still
    # open installed nothing and is said with its exit code, and this one says the update is installed. The requirement names it.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())
    assert "A setup that ends with AppKata still open and an exit code other than 0 has installed nothing, whatever stopped it" in said
    assert ("Exit code 0 is the one end that installed: a setup that ends with it and leaves AppKata open has installed the update, "
            'the version that runs is still the old one, and AppKata says "Restart to finish update"; it keeps nothing of that '
            "setup, and **Restart AppKata** then starts the installed version without running a setup again.") in said
    assert "A setup that ends with AppKata still open has installed nothing" not in said


@pytest.mark.parametrize("first", ["the reason", "the setup's end"])
@pytest.mark.parametrize("why", sorted(__import__("appkata_core.install", fromlist=["x"]).SETUP_STOPPED))
def test_a_setup_that_says_why_it_stopped_is_said_once_in_its_own_words(be, pending, first, why, monkeypatch):
    from appkata_core import install
    monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.4 if first == "the setup's end" else 0.05)
    did = pending("everyone")
    if first == "the reason":
        be.restartSelf()
        assert wait(did.runs.is_set)
        be.setupStopped(why)                                    # the setup's own word, handed over by the AppKata it started (app.py)
        did.over.set()
    else:
        did.answer = 7
        be.restartSelf()
        assert wait(lambda: did.started)
        be.setupStopped(why)                                    # ...which may reach AppKata after the setup has ended
    assert wait(lambda: not be._closing)
    assert did.toasts[1:] == [("error", install.SETUP_STOPPED[why])] and did.quits == []
    assert own_install(be)[1]["pendingSetup"] == did.file and os.path.isfile(did.file)


# #845's review, U01-5. How it slipped past: the test above hands the reason over inside the wait it sets, and
# the wait was one number for every exit code. A reason that takes longer than the others' wait was asked nowhere.
def test_a_setup_that_refused_is_given_the_time_its_reason_takes_to_arrive_and_only_the_reason_is_said(be, pending, monkeypatch):
    from appkata.backend import Backend
    from appkata_core import install
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20, raising=False)
    did = pending("everyone")
    did.answer = 7                                              # Setup's refusal before it changes anything (PrepareToInstall)
    be.restartSelf()
    assert wait(lambda: did.started)
    assert not wait(lambda: len(did.toasts) > 1, 0.6)           # past every other code's wait: nothing wrong is said meanwhile
    began = time.monotonic()
    be.setupStopped("other-account")                            # the AppKata the setup started gets here at last
    assert wait(lambda: not be._closing) and time.monotonic() - began < 5      # ...and the wait is over with it
    assert did.toasts[1:] == [("error", install.SETUP_STOPPED["other-account"])] and did.quits == []
    did.answer = 3                                              # any other code has no reason coming: said after the short wait
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 4 and not be._closing, 3)
    assert "(exit code 3)" in did.toasts[3][1]
    did.answer = 7                                              # a refusal whose reason never comes is said by its code, in the end
    monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 0.3)
    be.restartSelf()
    assert wait(lambda: len(did.toasts) == 6 and not be._closing, 3) and "(exit code 7)" in did.toasts[5][1]
    assert (Backend.SETUP_REFUSED, Backend.SETUP_REASON_WAIT) == (7, 3.0) and Backend.SETUP_REFUSAL_WAIT >= 30
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("AppKata gives that reason half a minute to arrive after the setup has ended, and says the setup's exit code only when "
            "none came.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        assert "A message here ends a silent Setup with exit code 7" in f.read()


# ---------------------------------------------------------------- ...and AppKata open in another account (R15.10; CR1, #671)
# How it slipped past: the VM run has one account, and no test read what the setup does before it
# deletes: nothing in it asked whether the files it replaces were anyone's to replace just then.
# What Setup itself does needs Windows (the VM, with a second account signed in); here, the two
# halves are held to each other: the word the setup starts AppKata with is one AppKata knows.

def _setup_script():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        return f.read()


def test_the_requirement_cites_the_setups_own_rule_for_an_appkata_open_in_another_account():
    # #845's review, B7: R2.11.5 cited R15.4.4, which is about what another user's AppKata shows of an Everyone app
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())
    assert "The setup changes nothing while AppKata is open in another account (R15.10), whose AppKata it can't close" in said
    assert "R15.4.4" not in said
    with open(os.path.join(here, "docs", "requirements", "R15-windows.md"), encoding="utf-8") as f:
        req = f.read()
    rule = " ".join(req[req.index("R15.10. "):req.index("R15.11. ")].split())
    assert "It deletes or replaces no file of an installed AppKata while that AppKata is open, in any account." in rule


def test_the_setup_asks_before_it_changes_anything_whether_appkata_is_open_in_another_account():
    import re
    from appkata import app
    from appkata_core import install
    iss = _setup_script()
    # PrepareToInstall is Inno Setup's step before Restart Manager, [InstallDelete] and [Files]: what it
    # returns ends the setup with the install as it was
    step = re.search(r"^function PrepareToInstall\(var NeedsRestart: Boolean\): String;.*?^end;", iss, re.M | re.S)
    assert step, "the setup has no PrepareToInstall"
    body = step.group(0)
    asked = re.search(r"if OpenInAnotherAccount then\s+begin(.*?)^  end;", body, re.M | re.S)
    assert asked and re.search(r"Result := '[^']*AppKata is open in another account", asked.group(1))
    # ...and AppKata's own update (/RELAUNCH=1) starts the installed AppKata again, as the user, told why
    again = re.search(r"if WantRelaunch then\s+ExecAsOriginalUser\(ExpandConstant\('\{app\}\\appkata\.exe'\), '([^']*)'", asked.group(1))
    assert again, "the setup doesn't start AppKata again"
    said = again.group(1)
    assert said.startswith("--setup-stopped=")
    a, rest = app.parser().parse_known_args([said])
    assert rest == [] and a.setup_stopped in install.SETUP_STOPPED and a.link == ""
    assert install.SETUP_STOPPED[a.setup_stopped] == "Update not installed: open in another account. Quit it there, then Restart to try again"
    # only a program of the folder the setup installs to, in a session that isn't the setup's own
    assert "Open(True)" in re.search(r"^function OpenInAnotherAccount: Boolean;.*?^end;", iss, re.M | re.S).group(0)
    check = re.search(r"^function Open\(Elsewhere: Boolean\): Boolean;.*?^end;", iss, re.M | re.S).group(0)
    assert "ExpandConstant('{app}\\appkata.exe')" in check and "ProcessIdToSessionId(GetCurrentProcessId, Mine)" in check
    assert "(CompareText(One.ExecutablePath, Exe) = 0) and ((Session <> Integer(Mine)) or not Elsewhere)" in check


# ...and one that is still open in any session when the setup comes to change its files (CR1, #671's
# other half). How it slipped past: #671's question is asked before Restart Manager's pass, where the
# setup's own session's AppKata is rightly still open, so it can't count it; and after the pass the
# setup has no step that can stop it (the VM run: an exception in a Check or a BeforeInstall is logged
# and the setup goes on). What it did there needs Windows: Setup with /NOCLOSEAPPLICATIONS under an
# open AppKata left 79 of its 1864 files and ended on the first file in use. The class is anything the
# setup changes under a running AppKata, and the one thing that holds it is Windows' own refusal to
# replace a running program's file: so that file is the first the setup changes, and nothing is
# deleted before it.

def test_the_first_thing_the_setup_changes_is_the_file_windows_wont_replace_under_an_open_appkata():
    import re
    iss = _setup_script()
    assert not re.search(r"^\[(Install|Uninstall)Delete\]", iss, re.M), "the setup deletes before it has replaced appkata.exe"
    files = re.search(r"^\[Files\]\n(.*?)^\[", iss, re.M | re.S).group(1)
    lines = [line for line in files.splitlines() if line.strip() and not line.startswith(";")]
    first, rest = lines[0], lines[1:]
    # appkata.exe alone, first, and the older version's files go only after it has been replaced
    assert re.match(r'Source: "[^"*]*\\appkata\.exe"; DestDir: "\{app\}";', first) and first.endswith("; AfterInstall: DeleteOlder")
    # ...and no other line installs it again, or deletes anything
    assert rest and all('Excludes: "\\appkata.exe"' in line and "Install: " not in line for line in rest), rest
    older = re.search(r"^procedure DeleteOlder;.*?^end;", iss, re.M | re.S)
    assert older, "the setup has no DeleteOlder"
    body = older.group(0)
    assert re.search(r"if Open\(False\) or \(CouldNotList and not NotRunning\) then\s+Log\([^;]*\)\s+else\s+DelTree\(ExpandConstant\('\{app\}\\_internal'\), True, True, True\);", body)
    # this one, and the uninstaller's: Qt's caches in their two places, which are no data of the user's (CR1 #1026), and
    # the user's data, which asks
    assert iss.count("DelTree(") == 4 and iss.count("DelTree(Data") == 3 and iss.index("procedure DeleteOlder;") < iss.index("DelTree(Data")


def test_appkata_takes_a_stopped_setups_reason_it_doesnt_know_and_nothing_that_is_no_word(capsys):
    """It took no reason it didn't know, which is what a later version's setup sends the installed AppKata (#1107's
    review, question 6): any one word is a reason now, and what is no word is still refused."""
    from appkata import app
    assert app.parser().parse_known_args(["--setup-stopped=because"])[0].setup_stopped == "because"
    with pytest.raises(SystemExit):
        app.parser().parse_known_args(["--setup-stopped=be cause"])
    assert "--setup-stopped" in capsys.readouterr().err
    assert app.parser().parse_known_args([])[0].setup_stopped is None


def test_appkata_started_again_by_its_stopped_setup_says_why_and_the_setup_still_waits(be, pending):
    did = pending("everyone")
    be.setupStopped("other-account")
    assert did.toasts == [("error", "Update not installed: open in another account. Quit it there, then Restart to try again")]
    assert did.started == [] and did.quits == []
    # the update is as it was before the button: its setup is there, and Restart AppKata is the button
    assert own_install(be)[0] == "9.9.9" and own_install(be)[1]["pendingSetup"] == did.file and os.path.isfile(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    be.restartSelf()
    assert wait(did.runs.is_set)
    assert [(s["bytes"], s["args"]) for s in did.started] == [(SETUP_BYTES, SETUP_ARGS.format("/ALLUSERS"))] and did.quits == []


# ---------------------------------------------------------------- quitting while installing (R1.7.3, R4.8.3; CR1, #486)
# How it slipped past: nothing in the backend knew AppKata was quitting. Its workers are daemon threads,
# and no test ended the process, or asked for the end, while one was at work: every test waits for its
# workers. The class is an install cut wherever it is, so these tests hold an install at each of its
# phases, on its real thread, and ask for each of the three ends (Quit, Restart AppKata, Install AppKata)
# and for the quit nothing asked about (app.py's aboutToQuit).

OTHER = "https://github.com/example/other"


@pytest.fixture
def slow(be, monkeypatch):
    """Demo and Other, each with a release, and an install that stops where the test holds it: `at(url)`
    is how far it got ("downloading", "installing", "placed", or "cancelled" before anything was placed),
    `let(url, step)` lets it go on. With every quit, hidden window, question and toast of the backend's."""
    from PySide6.QtWidgets import QApplication
    from appkata_core import install
    for url, name in ((URL, "Demo"), (OTHER, "Other")):
        be.db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, "{}", now()))
        rel = release("1.0", APPIMAGE)
        be.db.x("INSERT OR REPLACE INTO apps(url, name, releases) VALUES(?,?,?)", (url, name, json.dumps([rel])))
    be.reload()
    s = types.SimpleNamespace(got={}, gates={u: {"downloaded": threading.Event(), "placed": threading.Event()} for u in (URL, OTHER)},
                              quits=[], hidden=[], asked=[], toasts=[])
    s.at = lambda url: s.got.get(url, "")
    s.let = lambda url, step: s.gates[url][step].set()

    def install_(db, app, asset, kind, assets, progress=None, cancel=None, portable=None, phase=None):
        url = app["url"]
        s.got[url] = "downloading"
        progress(1, 2)
        assert s.gates[url]["downloaded"].wait(20)
        phase("Verifying")
        try:
            phase("Installing")
        except install.Cancelled:
            s.got[url] = "cancelled"
            raise
        s.got[url] = "installing"
        progress(1, 2)                          # as a package manager reports while it installs a .deb
        assert s.gates[url]["placed"].wait(20)
        s.got[url] = "placed"
        raise install.InstallError("ended by the test")
    monkeypatch.setattr(install, "install", install_)
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: s.quits.append(dict(s.got))))
    be.hideWindow.connect(lambda: s.hidden.append(1))
    be.quitConfirm.connect(lambda how: s.asked.append(dict(how)))
    be.toast.connect(lambda kind, text: s.toasts.append((kind, text)))
    s.kept = []                                 # what was kept and is said as the window opens: a toast that stays (CR1, #912)
    be.toastKept.connect(lambda kind, text, more: s.kept.append((kind, text, more) if more else (kind, text)))     # (a count only where there is one)
    yield s
    for gates in s.gates.values():
        for gate in gates.values():
            gate.set()


def settled(be):
    return not be.busy and not be._install_lock.locked()


# CR1, #983, P2-2's class (a lock taken before the `try` that gives it back): a channel install's worker read the
# app's record between taking the install lock and its `try`, so a raise there kept the lock, and every later
# install waited for it for good. Nothing raises there today, which is how it slipped past: the fault needs a
# record without the key. So the read is made to raise here, and for the class every lock the source takes by
# hand is followed at once by the `try` that gives it back.
def test_an_install_worker_that_raises_right_after_taking_the_install_lock_gives_it_back(be, monkeypatch):
    source(be, published("1.0"))
    whole = be._app(URL)
    monkeypatch.setattr(be, "_app", lambda url: {k: v for k, v in whole.items() if k != "installed"})
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be._install_channel(URL, {"channel": "package", "value": "demo"}, "")
    assert wait(lambda: toasts and settled(be)), "the install lock was kept: every later install waits for it"
    assert toasts == [("error", "Demo: 'installed'")]


def test_every_lock_the_source_takes_by_hand_is_followed_at_once_by_the_try_that_gives_it_back():
    import ast
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    taken, bare = 0, []
    for folder, _, files in os.walk(os.path.join(here, "src")):
        for name in (f for f in files if f.endswith(".py")):
            path = os.path.join(folder, name)
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in ast.walk(tree):
                for body in (getattr(node, field, None) for field in ("body", "orelse", "finalbody")):
                    if not isinstance(body, list):
                        continue
                    for at, stmt in enumerate(body):
                        call = stmt.value if isinstance(stmt, ast.Expr) else None
                        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "acquire":
                            taken += 1
                            after = body[at + 1] if at + 1 < len(body) else None
                            # a `finally`, or a handler for everything (which releases and raises again: a context manager's __enter__)
                            gives_back = isinstance(after, ast.Try) and (after.finalbody or any(
                                h.type is None or getattr(h.type, "id", "") == "BaseException" for h in after.handlers))
                            if not gives_back:
                                bare.append(f"{os.path.relpath(path, here)}:{stmt.lineno}")
    # the reader reads: the source takes three by hand (the fourth, around a start through Windows' shell, became a count
    # held with `with`: PR #1018's review, P1-1)
    assert taken >= 3 and bare == [], bare


def test_quitting_lets_the_install_that_cant_be_stopped_end_with_the_window_closed_and_starts_none(be, slow):
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be._install(OTHER, "")                                  # queued behind it (R4.8.1)
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing" and be.busy[URL]["phase"] == "Installing"), be.busy
    assert be.busy[OTHER]["phase"] == "Waiting"
    be.quitConfirmed({})                                    # Quit AppKata, in "Quit while installing?"
    assert slow.hidden == [1] and slow.quits == []          # the window closes; AppKata is still there
    assert not wait(lambda: slow.quits, 0.3)
    be._install(OTHER, "")                                  # ...and takes no install on, a background update's say
    slow.let(URL, "placed")
    assert wait(lambda: slow.quits)
    assert slow.quits == [{URL: "placed"}]                  # only then, and Other's download never began
    slow.let(OTHER, "downloaded")
    assert wait(lambda: settled(be)) and slow.at(OTHER) == "" and len(slow.quits) == 1


def test_quitting_while_downloading_quits_at_once_and_that_install_places_nothing(be, slow):
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be.quitConfirmed({})
    assert slow.quits == [{URL: "downloading"}] and slow.hidden == []
    # the process ends there, and the download with it, its partial file kept (R4.8.2). The worker, were it
    # to get as far as its Installing phase on the way out, is told no
    slow.let(URL, "downloaded")
    assert wait(lambda: settled(be)) and slow.at(URL) == "cancelled"


def test_every_quit_waits_for_the_install_that_cant_be_stopped(be, slow):
    # app.py calls this from aboutToQuit, whatever asked for the quit: the main thread waits
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be._install(OTHER, "")
    began = time.monotonic()
    be.finish_installs()                                    # a download holds no quit
    assert time.monotonic() - began < 2 and slow.at(URL) == "downloading"
    with be._closing_lock:
        be._closing = False
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")
    threading.Timer(0.4, lambda: slow.let(URL, "placed")).start()
    be.finish_installs()
    assert slow.at(URL) == "placed"                         # it came back only once the install had ended
    slow.let(OTHER, "downloaded")
    assert wait(lambda: settled(be)) and slow.at(OTHER) == ""


# #845's review, U01-2. How it slipped past: #486's tests hold install.install, the one road that names its phases
# itself. The class is a road of an install that changes the computer with no Installing mark, so each road the two
# workers have into appkata_core.install is held here, and asked whether a quit waits for it.
_ROADS = ["a download's install", "a kept version, switched to", "a package's install", "a package's update"]


@pytest.mark.parametrize("road", _ROADS)
def test_every_road_of_an_install_is_waited_for_by_a_quit_once_it_changes_the_computer(be, slow, road, monkeypatch):
    from appkata_core import install
    inside, go = threading.Event(), threading.Event()
    end = go.set

    def held(*a, **k):
        if road == "a package's install":
            a[5]("Installing")                              # install_channel's own step into the phase (its `phase`)
        inside.set()
        assert go.wait(20)
        raise install.InstallError("ended by the test")
    if road == "a download's install":
        be._install(URL, "")
        slow.let(URL, "downloaded")
        assert wait(lambda: slow.at(URL) == "installing")
        end = lambda: slow.let(URL, "placed")               # noqa: E731
    elif road == "a kept version, switched to":
        monkeypatch.setattr(install, "kept_versions", lambda db, url: ["1.0"])
        monkeypatch.setattr(install, "switch_to", held)
        be._install(URL, "1.0")
        assert wait(inside.is_set)
    else:
        monkeypatch.setattr(install, "install_channel", held), monkeypatch.setattr(install, "update_channel", held)
        if road == "a package's update":
            installed_as(be, "1.0", {**PACKAGE, "verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"})
        be._install_channel(URL, {"channel": "package", "value": "demo"}, "", confirmed=True, update=road == "a package's update")
        assert wait(inside.is_set)
    assert be._installing_now() == [URL] and be.busy[URL]["phase"] == "Installing"
    be.quitConfirmed({})                                    # Quit AppKata, in "Quit while installing?"
    assert slow.hidden == [1] and not wait(lambda: slow.quits, 0.3)
    threading.Timer(0.3, end).start()
    began = time.monotonic()
    be.finish_installs()                                    # the quit nothing asked about waits for it too
    assert time.monotonic() - began > 0.2
    assert wait(lambda: len(slow.quits) == 1 and settled(be))
    # every call the two workers make into appkata_core.install that installs is one of the roads above
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        source = f.read()
    import re
    assert sorted(re.findall(r"\binstall\.(install|install_channel|update_channel|switch_to)\(", source)) == \
        ["install", "install_channel", "switch_to", "update_channel"]


def test_an_install_stays_one_that_cant_be_stopped_whatever_its_progress_says(be, slow):
    # a package's install reports through the download's progress, which wrote the phase back to Downloading
    be._install(URL, "")
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")
    assert wait(lambda: be.busy[URL].get("progress") == 0.5)
    assert be.busy[URL]["phase"] == "Installing" and be._installing_now() == [URL]


@pytest.mark.parametrize("phase", ["downloading", "installing"])
def test_restart_appkata_asks_quit_while_installing_and_restarts_once_the_install_has_ended(be, slow, pending, phase):
    did = pending("me")
    be._install(URL, "")
    if phase == "installing":
        slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == phase)
    be.restartSelf()
    assert slow.asked == [{"then": "restart"}] and did.started == [] and did.quits == []       # asked first, as Quit asks
    be.quitConfirmed({"then": "restart"})
    if phase == "installing":
        # the setup replaces AppKata's files: it isn't started under an install that is still running
        assert did.started == [] and did.quits == [] and slow.hidden == []
        assert slow.toasts == [("info", "Restarting as soon as the install that is running has finished.")]
        assert not wait(lambda: did.started, 0.3)
        slow.let(URL, "placed")
        assert wait(did.runs.is_set)
        assert slow.at(URL) == "placed"
    assert wait(did.runs.is_set)
    assert len(did.started) == 1 and did.started[0]["args"] == SETUP_ARGS.format("/CURRENTUSER") and did.quits == []
    slow.let(URL, "downloaded")
    slow.let(URL, "placed")
    assert wait(lambda: settled(be))


def test_a_restart_that_didnt_start_leaves_appkata_open_for_installs_again(be, slow, pending):
    did = pending("me")
    did.answer = 1223                                       # Windows' prompt for the setup, declined (R15.2)
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be.restartSelf()
    be.quitConfirmed(slow.asked[0])
    assert wait(lambda: did.started and not be._closing)
    assert len(did.started) == 1 and did.quits == []
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")       # the install that was running goes on
    be._install(OTHER, "")
    slow.let(URL, "placed")
    slow.let(OTHER, "downloaded")
    assert wait(lambda: slow.at(OTHER) == "installing")     # ...and so does a new one
    slow.let(OTHER, "placed")
    assert wait(lambda: settled(be))


def test_install_appkata_asks_quit_while_installing_before_it_installs_and_quits(be, slow, monkeypatch):
    from appkata_core import selfinstall
    done = []
    monkeypatch.setattr(selfinstall, "install_self", lambda db, root, **k: done.append(("installed", k["delete_download"])) or {"exec": "/x/appkata"})
    monkeypatch.setattr(selfinstall, "launch", lambda rec: done.append(("started", rec["exec"])))
    be._install(URL, "")
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")
    be.installSelf(True)
    assert slow.asked == [{"then": "installSelf", "deleteDownload": True}] and done == [] and slow.quits == []
    be.quitConfirmed(slow.asked[0])
    assert done == [] and slow.quits == []                  # not under the install that is running
    slow.let(URL, "placed")
    assert wait(lambda: slow.quits)
    assert done == [("installed", True), ("started", "/x/appkata")] and slow.quits == [{URL: "placed"}]
    # with nothing installing it asks nothing
    assert wait(lambda: settled(be))
    with be._closing_lock:
        be._closing = False
    del done[:], slow.asked[:], slow.quits[:]
    be.installSelf(False)
    assert slow.asked == [] and done == [("installed", False), ("started", "/x/appkata")] and len(slow.quits) == 1


def test_a_package_install_taken_out_of_the_queue_isnt_run_when_its_turn_comes(be, slow, monkeypatch):
    # in the function this fix changes: the package manager isn't interrupted once it runs, and nothing
    # asked before it was started, so "Remove from queue" left a queued package install to run (R4.8.3)
    from appkata_core import install
    ran = []
    monkeypatch.setattr(install, "install_channel", lambda *a, **k: ran.append(a[1]["url"]) or {})
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be._install_channel(OTHER, {"channel": "package", "value": "other"}, "")
    assert be.busy[OTHER]["phase"] == "Waiting"
    be.cancelInstall(OTHER)
    slow.let(URL, "downloaded")
    slow.let(URL, "placed")
    assert wait(lambda: settled(be))
    assert ran == [] and ("info", "Other: cancelled.") in slow.toasts


# ---------------------------------------------------------------- ...and what is left of AppKata while a Quit waits (R1.7.3, R1.9; #845's review, U01-1)
# How it slipped past: #486's tests end at the quit, and what is asked of a waiting AppKata in them is
# an install. The window was closed by a signal only the window heard, so the tray icon stayed, and a
# second start's hand-over is in app.py, which no test ran. The class is a way back into an AppKata that
# is going: each way the user has of reaching it (the tray, a second start, a link) is asked here.

# CR1, #1002 (PR #970's VM run 3): the running AppKata wrote nothing to the App log when it took a start, 20 of 20,
# so a log read after the fact couldn't say a start was handed over, or with what. How it slipped past: the tests of
# a hand-over ask what the window does, and the App log's item named no such line. Each thing a start brings is a
# line here, by its kind and never by its content.
@pytest.mark.parametrize("msg, line", [
    ({"link": "https://example.org/private/repo", "tray": False, "setupStopped": ""}, "a start was handed over: a link"),
    ({"link": "", "tray": True, "setupStopped": ""}, "a start was handed over: a start in the tray"),
    ({"link": "", "tray": False, "setupStopped": ""}, "a start was handed over: a start"),
    ({}, "a start was handed over: a start"),
    ({"link": "", "tray": False, "setupStopped": "other-account"}, "a start was handed over: the setup's reason (other-account)"),
    ({"setupStopped": "held-by-a-thing-of-2028"}, "a start was handed over: a setup's reason this version doesn't know (held-by-a-thing-of-2028)"),
    ({"setupStopped": "https://example.org/private/repo"}, "a start was handed over: a value that is no setup's reason"),
    ({"setupStopped": ["other-account"]}, "a start was handed over: a value that is no setup's reason"),
    ({"setupStopped": []}, "a start was handed over: a value that is no setup's reason"),
    ({"setupStopped": None}, "a start was handed over: a start"),
], ids=["a link", "the tray", "the window", "nothing", "the setup's reason", "a reason unknown", "a value of another form", "a value that is no text",
        "an empty list", "none"])
def test_a_start_the_running_appkata_takes_is_a_line_in_the_app_log_that_says_what_it_brought(be, caplog, msg, line):
    import logging
    import reqdocs
    from appkata import app
    with caplog.at_level(logging.INFO, logger="appkata"):
        app.from_other(dict(msg), be, lambda view="": None, lambda link: None)
    said = [r.getMessage() for r in caplog.records if r.name == "appkata" and "handed over" in r.getMessage()]
    assert said == [line]               # (what the backend then says of a reason it doesn't know is its own line)
    assert ("A start that the running AppKata takes (R1.9) is a line here that says what the start brought (a link, a start in the "
            "tray, the setup's reason, by its word where it has R2.11.5's form and by its kind otherwise), and never the link "
            "itself.") in " ".join(reqdocs.item("R14.2").split())


# CR1 #1016 (found in #1002's test). The line above says a reason by its kind, and the backend's own line of the
# same reason, one call later, wrote the text as it came over the socket: any process that reaches AppKata's socket
# could write a line of its choosing into the App log, of any length, and with a line break start lines that read as
# AppKata's own ("2026-12-28 10:00:00 INFO appkata: ..."). How it slipped past: #1002's test filtered the records
# to the hand-over's line and said in a comment that the backend's is "its own line", which nobody read. The class
# is #955's, someone else's text written into a line-based record as it came, so every line the App log gets from a
# hand-over is read here, for reasons that are long, of several lines, and no text at all.
@pytest.mark.parametrize("why", ["x\n2026-12-28 10:00:00 INFO    appkata: the update was installed", "other-account\r\nsecond line",
                                 "a" * 100_000, "\u2028a line separator", "https://example.org/private/repo", ["other-account"], {"a": "\n"}, 7,
                                 0, False, [], {}],
                         ids=["a line of its own", "a known reason and a line", "long", "a line separator", "a link", "a list", "an object", "a number",
                              "zero", "false", "an empty list", "an empty object"])
def test_a_setups_reason_this_version_doesnt_know_is_in_the_app_log_by_its_kind_and_never_as_it_came(be, caplog, monkeypatch, why):
    """...and, since P3-28 and the owner's question Q3-1 (A): a value of another form is no reason for the
    hand-over either, as for the option and a start file. One line says its kind, the backend is told nothing
    (it was told "a reason this version doesn't know", and a number was "(7)" in one line and unnamed in the
    other), and the wait for the setup's exit code goes on.

    P4-24: the hand-over was told from a start by its value's truth, so `0`, `False`, `[]` and `{}` were a plain
    start (the window shown, "a start" logged) where `7` and `["x"]` were no reason. Each is a value of another
    form, by the key's having one: no window. And, by the owner's question Q4-5 (A), what an earlier start left
    to say is still said in the open window, since such a value brings no reason of its own."""
    import logging
    from appkata import app
    from appkata_core import install
    told, shown, kept = [], [], []
    be.toast.connect(lambda kind, text: told.append(text))
    monkeypatch.setattr(be, "say_kept", lambda: kept.append(1))
    with caplog.at_level(logging.DEBUG):
        app.from_other({"setupStopped": why}, be, lambda view="": shown.append(view), lambda link: None)
    said = [r.getMessage() for r in caplog.records]
    assert "a start was handed over: a value that is no setup's reason" in said and app.setup_handed_over({"setupStopped": why})
    assert shown == [] and kept == [1]
    assert not [line for line in said if line.startswith("AppKata's setup installed nothing")] and told == []
    assert not be._setup_reason.is_set() and install.setup_reason_named(why) == ""
    for line in said:               # nothing of the reason is in any line, and no line is more than one
        assert len(line) < 300 and line == install.one_line(line), line
        assert "example.org" not in line and "aaaa" not in line and "second line" not in line and "was installed" not in line


def test_a_setups_reason_this_version_knows_is_in_the_app_log_by_its_name(be, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        be.setupStopped("other-account")
    assert "AppKata's setup installed nothing: other-account" in [r.getMessage() for r in caplog.records]


def test_the_slot_that_takes_a_setups_reason_takes_no_value_of_another_form(be, caplog):
    """P4-22: the form of a setup's reason was held by the hand-over's reader alone, and the slot itself, which a
    window's QML can call too, took any text as "a reason this version doesn't know": it ended the wait for the
    setup's exit code and told "setup ended without installing". A value of another form changes nothing
    there; a word it doesn't know is still a reason, named in the log."""
    import logging
    told = []
    be.toast.connect(lambda kind, text: told.append(text))
    with caplog.at_level(logging.DEBUG):
        for no_reason in ("a.b", "", "two words", "x" * 65, "line\nbreak"):
            be.setupStopped(no_reason)
        assert told == [] and not be._setup_reason.is_set() and not be._setup_said
        assert not [r for r in caplog.records if "setup installed nothing" in r.getMessage()]
        be.setupStopped("held-by-a-thing-of-2028")
    assert be._setup_reason.is_set() and told == ["Update not installed: setup ended without installing. Restart to try again"]
    assert "AppKata's setup installed nothing: a reason this version doesn't know (held-by-a-thing-of-2028)" in [r.getMessage() for r in caplog.records]


def test_a_hand_over_with_a_reason_of_its_own_says_that_one_and_a_start_of_the_users_says_what_was_kept(be, monkeypatch):
    """The other side of Q4-5: a reason with the form is said by itself, the later one, and what was kept isn't said
    over it; a start of the user's ("" or no key, as AppKata's own start sends) says what was kept, as before."""
    from appkata import app
    kept, reasons = [], []
    monkeypatch.setattr(be, "say_kept", lambda: kept.append(1))
    monkeypatch.setattr(be, "setupStopped", reasons.append)
    app.from_other({"setupStopped": "other-account"}, be, lambda view="": None, lambda link: None)
    app.from_other({"setupStopped": "held-by-a-thing-of-2028"}, be, lambda view="": None, lambda link: None)
    assert reasons == ["other-account", "held-by-a-thing-of-2028"] and kept == []
    for plain in ({"setupStopped": ""}, {"setupStopped": None}, {}):
        assert not app.setup_handed_over(plain)
        app.from_other(dict(plain, tray=True), be, lambda view="": None, lambda link: None)
    assert kept == [1, 1, 1] and len(reasons) == 2


@pytest.mark.parametrize("waits_for", ["an install", "AppKata's own setup"])
def test_while_a_quit_waits_a_second_start_is_shown_that_appkata_is_quitting_and_nothing_is_taken_on(be, slow, pending, waits_for, monkeypatch):
    from appkata import app
    shown, links = [], []
    again = lambda msg: app.from_other(msg, be, lambda view="": shown.append(view), links.append)       # noqa: E731
    did = pending("everyone")
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 0.05)
    if waits_for == "an install":
        be._install(URL, "")
        slow.let(URL, "downloaded")
        assert wait(lambda: slow.at(URL) == "installing")
        what = "the install that is running"
    else:
        be.restartSelf()
        assert wait(did.runs.is_set)
        what = "the update"         # (it said "AppKata's update", the list's label, in a sentence: #1025's review, P1-9)
    again({"link": "", "tray": False}), again({"link": "appkata://add/x"}), again({"tray": True})
    assert shown == ["", "sources"] and links == ["appkata://add/x"]       # a running AppKata's answers (R1.9)
    del shown[:], links[:], slow.toasts[:]
    be.quitConfirmed({})
    assert slow.hidden == [1]
    again({"link": "", "tray": False}), again({"link": "appkata://add/y"})
    # the window comes back to say that, and it is all it shows (Main.qml's cover, asked in the test below): no toast over a whole window
    assert shown == ["", ""] and links == [] and slow.toasts == []
    assert be.quittingSays == f"It closes as soon as {what} has finished. Open it again after that."
    # what it waited for ends, and AppKata goes: here, where the quit is this test's own to see, and not in the next one
    slow.let(URL, "placed"), did.over.set()
    assert wait(lambda: did.quits == [1]) and be.quittingSays == ""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "app.py"), encoding="utf-8") as f:
        source = f.read()
    # every hand-over goes through the function asked above; the tray icon's own wiring is asked in the test below
    assert "server.received.connect(lambda msg: from_other(msg, backend, show_window, open_link))" in source
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("While a Quit waits so, the tray icon is closed with the window, and starting AppKata again (R1.9) shows the window "
            "only to say that AppKata is quitting and what it waits for: nothing is taken on, a link included."
            ) in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())


# CR1, #885 (found by #845's VM run). How it slipped past: the test above asks what the backend answers a second
# start with, and the window it shows was never loaded: it was a running AppKata's window, whole, under a toast.
# The class is an action offered that won't be taken, so the window itself is asked here, for each thing a Quit
# waits for: what it shows, that nothing under it can be reached, and that it is a running AppKata's again after.
@pytest.mark.parametrize("waits_for", ["an install", "AppKata's own setup"])
def test_the_window_brought_back_while_a_quit_waits_shows_only_that_and_offers_no_action(be, slow, pending, waits_for, monkeypatch):
    from PySide6 import QtQuick  # noqa: F401
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    did = pending("everyone")
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", True), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(os.path.join(here, "src", "appkata", "qml", "Main.qml")))
    win = engine.rootObjects()[0]
    try:
        win.show()
        cover, header, body = (win.findChild(QObject, name) for name in ("quittingCover", "headerBar", "body"))
        restarts = []
        monkeypatch.setattr(be, "restartSelf", lambda: restarts.append(1))
        assert not cover.isVisible() and header.isEnabled() and body.isEnabled() and be.quittingSays == ""
        if waits_for == "an install":
            be._install(URL, "")
            slow.let(URL, "downloaded")
            assert wait(lambda: slow.at(URL) == "installing")
            what = "the install that is running"
        else:
            be.restartSelf = type(be).restartSelf.__get__(be)
            be.restartSelf()
            assert wait(did.runs.is_set)
            what = "the update"
        assert not cover.isVisible() and body.isEnabled()         # what runs covers nothing: only a Quit that waits does
        confirm = win.findChild(QObject, "confirm")
        QMetaObject_call(win, "requestQuit")                      # Quit asks first (R1.7.3)...
        assert wait(lambda: confirm.property("opened"))
        QMetaObject_call(confirm, "close")
        assert wait(lambda: not confirm.property("visible"))
        be.quitConfirmed({})                                      # ...and is answered Quit AppKata
        assert slow.hidden == [1] and wait(lambda: not win.isVisible())
        win.show()                                                # as a second start brings it back (app.py, from_other)
        assert wait(cover.isVisible)
        says = cover.findChild(QObject, "quittingSays")
        assert says.property("text") == f"It closes as soon as {what} has finished. Open it again after that."
        # the cover is over all of the window, header included, and what is under it takes no key either
        assert (cover.width(), cover.height()) == (win.width(), win.height()) and cover.z() > header.z()
        assert not header.isEnabled() and not body.isEnabled()
        for x, y in ((win.width() - 30, 20), (win.width() - 200, 300), (200, 300)):      # the header's buttons, the detail panel, a list
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y))
        QMetaObject_call(win, "requestQuit")                      # the shortcut, and the tray's Quit AppKata: asked and answered already
        assert not wait(lambda: confirm.property("visible"), 0.3) and did.quits == [] and win.isVisible()
        close = cover.findChild(QObject, "quittingClose")         # Close window closes the window again, and nothing else
        center = close.mapToScene(close.boundingRect().center()).toPoint()
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center)
        assert wait(lambda: not win.isVisible()) and did.quits == []
        slow.let(URL, "placed"), did.over.set()                   # what it waited for ends: AppKata goes
        assert wait(lambda: did.quits == [1])
        assert be.quittingSays == "" and not cover.property("visible")
    finally:
        win.hide()
        win.deleteLater(), engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# CR1, #883 (the owner's decision B). How it slipped past: a Quit's wait was tested with a setup that ends, and one
# left at Windows' prompt doesn't: the wait had no limit and the only window that showed it had no way back. The
# class is a wait with no way out, so the way out is asked here for each thing a Quit waits for, in the window
# itself over a real backend and with a real tray icon's wiring: what is back, and what goes on untouched.
@pytest.mark.parametrize("waits_for", ["an install", "AppKata's own setup"])
def test_keep_appkata_open_cancels_a_quit_that_waits_and_what_it_waited_for_goes_on(be, slow, pending, waits_for, monkeypatch):
    from PySide6.QtCore import QObject, Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from appkata import app
    did = pending("everyone")
    icon_did = []
    monkeypatch.setattr(QSystemTrayIcon, "show", lambda self: icon_did.append("shown"))
    monkeypatch.setattr(QSystemTrayIcon, "hide", lambda self: icon_did.append("hidden"))
    engine, win = _main_window(be)
    tray = app.make_tray(QApplication.instance(), be, QIcon(), lambda view="": win.show(), lambda: QMetaObject_call(win, "requestQuit"))
    try:
        win.show()
        cover, header, body, confirm = (win.findChild(QObject, name) for name in ("quittingCover", "headerBar", "body", "confirm"))
        if waits_for == "an install":
            be._install(URL, "")
            slow.let(URL, "downloaded")
            assert wait(lambda: slow.at(URL) == "installing")
        else:
            be.restartSelf()
            assert wait(did.runs.is_set) and did.open == [did.file]
        be.quitConfirmed({})                                      # Quit AppKata, in "Quit while installing?"
        assert slow.hidden == [1] and wait(lambda: not win.isVisible()) and icon_did == ["shown", "hidden"]
        win.show()                                                # a second start brings the window back (app.py, from_other)
        assert wait(cover.isVisible)
        keep = cover.findChild(QObject, "quittingKeep")
        assert keep.property("text") == "Keep AppKata open" and keep.isVisible()
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         keep.mapToScene(keep.boundingRect().center()).toPoint())
        # the Quit is cancelled: the window is a running AppKata's again, and the tray icon is back
        assert wait(lambda: not cover.isVisible()) and win.isVisible() and header.isEnabled() and body.isEnabled()
        assert be.quittingSays == "" and not be.quit_asked() and not be.quit_waits() and icon_did == ["shown", "hidden", "shown"]
        assert did.quits == [] and slow.quits == []
        if waits_for == "an install":
            assert slow.at(URL) == "installing" and not be._closing         # it goes on, and installs are open again
            slow.let(URL, "placed")
            assert wait(lambda: settled(be)) and slow.at(URL) == "placed"
        else:
            # the setup goes on, its file still held by this AppKata, which it is still about to close: no install starts
            assert did.runs.is_set() and did.open == [did.file] and be._setup_runs and be._closing
            assert be.quitAsks and be.finishing == ["AppKata's update (Installing…)"]
            QMetaObject_call(win, "requestQuit")                  # Quit asks again, as before it was first answered
            assert wait(lambda: confirm.property("opened"))
            QMetaObject_call(confirm, "close")
            did.ends = 3
            did.over.set()                                        # the setup ends, having installed nothing: said in the window
            assert wait(lambda: not be._setup_begun) and did.held == [[did.file]] and did.open == []
            assert slow.toasts[-1][0] == "error" and "(exit code 3)" in slow.toasts[-1][1] and "setupNote" not in own_install(be)[1]
        assert not wait(lambda: did.quits or slow.quits, 0.3)     # and AppKata doesn't quit when what the Quit waited for ends
        assert win.isVisible() and not be._closing
        be.keepOpen()                                             # with no Quit waiting it does nothing
        assert icon_did == ["shown", "hidden", "shown"]
    finally:
        tray.deleteLater()
        _close_main_window(engine, win)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("The window that says AppKata is quitting has two buttons, **Keep AppKata open** and **Close window**. Keep AppKata open "
            "cancels the Quit: the window stays, the tray icon is back, and what the Quit waited for goes on (an install to its end; "
            "AppKata's own setup, its file still held, R2.11.5); installs the Quit stopped stay stopped: those still queued when the "
            "Quit was confirmed were taken out of the queue by it, as Cancel takes one out (R4.8.3), and none of them starts when its "
            "turn comes. One that was downloading, or past its download and not yet in its Installing phase, was stopped there and "
            "doesn't go on: a partial download is kept (R4.8.2), and one that was whole is downloaded again. The wait has no time limit, so this is the way out of a Quit that waits for "
            "a setup left at Windows' prompt."
            ) in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())


# #845's review, U07-8 (the owner's decision A: decisions-walk-1224.md, item 30). How it slipped past: #883's test
# above has nothing queued when Keep AppKata open is pressed, and the tests of a Quit with an install queued end at
# the quit, where the queued one never gets its turn. The class is a thing a Quit stops that is stopped only by
# AppKata's going, so the Quit is cancelled here with an install queued behind the one it waited for, on each road an
# install is queued by, and the queued one must end as a cancelled one with nothing downloaded; and AppKata takes
# the same install on again afterward, since the Quit took it out of the queue and not out of AppKata.
@pytest.mark.parametrize("queued_by", ["a release's file", "a package channel"])
def test_keep_appkata_open_leaves_the_installs_a_quit_took_out_of_the_queue_out_of_it(be, slow, queued_by, monkeypatch):
    from appkata_core import install
    channel = []
    monkeypatch.setattr(install, "install_channel", lambda *a, **k: channel.append("ran") or {})
    monkeypatch.setattr(install, "set_update_owner", lambda *a, **k: None)
    queue = (lambda: be._install(OTHER, "")) if queued_by == "a release's file" else (lambda: be._install_channel(OTHER, {"flatpak": "x"}, ""))
    be._install(URL, "")
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")
    queue()                                                     # queued behind it (R4.8.1)
    assert be.busy[OTHER]["phase"] == "Waiting"
    be.quitConfirmed({})                                        # Quit AppKata, in "Quit while installing?"
    assert slow.hidden == [1] and be.busy[OTHER]["phase"] == "Cancelling" and be.busy[URL]["phase"] == "Installing"
    be.windowShown()                                            # a second start brought the window back, which says it is quitting
    be.keepOpen()                                               # ...and Keep AppKata open, while the install still runs
    assert not be._closing and not be.quit_asked() and slow.quits == []
    del slow.toasts[:]
    slow.let(OTHER, "downloaded"), slow.let(URL, "placed")      # the install the Quit waited for ends: the queued one's turn
    assert wait(lambda: settled(be))
    assert slow.at(URL) == "placed" and slow.at(OTHER) == "" and channel == []      # it never began
    assert ("info", "Other: Cancelled by app quit") in slow.toasts and slow.quits == []      # the owner's words (CR1, #960): no Cancel was pressed
    assert ("info", "Other: cancelled.") not in slow.toasts and be._stopped == set()
    queue()                                                     # asked for again, it is taken on: AppKata is open
    assert wait(lambda: slow.at(OTHER) == "installing" if queued_by == "a release's file" else channel == ["ran"])
    slow.let(OTHER, "placed")
    assert wait(lambda: settled(be))


def test_a_quit_takes_out_of_the_queue_only_what_still_waits_its_turn(be, slow):
    be._busy.update({"queued": {"phase": "Waiting"}, "waits for another package manager": {"phase": "Waiting", "holder": "apt"},
                     "downloading": {"phase": "Downloading"}, "verifying": {"phase": "Verifying"},
                     "installing": {"phase": "Installing", "committed": True},
                     "a package's, begun, waiting for another package manager": {"phase": "Waiting", "holder": "apt", "committed": True}})
    try:
        assert be._unqueue() == ["queued", "waits for another package manager"]
        assert be._cancel == {"queued", "waits for another package manager"}
        assert [b["phase"] for b in be._busy.values()] == ["Cancelling", "Cancelling", "Downloading", "Verifying", "Installing", "Waiting"]
        # past their turn and not begun: stopped where they are (CR1, #914, below); and all four are the Quit's, which each says (#960)
        assert be._stopped == {"queued", "waits for another package manager", "downloading", "verifying"}
    finally:
        be._busy.clear(), be._cancel.clear(), be._stopped.clear()


# CR1, #914: an install that is past its turn and still downloading holds the install lock and is in no Installing
# phase. A Quit that waited for something else left it, and after Keep AppKata open it went on and installed, though
# R1.7.3 says the installs a Quit stopped stay stopped. How it slipped past: U07-8's test above queues an install behind
# one that is installing, the only state of an install the Quit was taught, and the unit test beside it held the
# other phases to being left alone. The class is again a thing a Quit stops only by AppKata's going, so each phase
# before Installing is held here under a Quit that waits for other work, and Keep AppKata open pressed.
#
# PR #970's VM run, V6: "Cancelled by app quit" was a toast into the window the Quit had closed, and with Keep AppKata
# open pressed 14 s after the stop the window said nothing of the stopped download. How it slipped past: this test
# had no window, so a toast emitted was a toast seen. The class is a telling into a window nobody sees, which the
# setup's own tellings were taught one by one (#845's N2, U07-7; #912, #916), so the window's states are made here
# as Main.qml reports them: closed by the Quit, brought back by a second start to say only that AppKata is quitting,
# and a running AppKata's again after Keep AppKata open. What is said while it can't be seen must come when it can.
@pytest.mark.parametrize("phase", ["downloading", "verifying"])
def test_keep_appkata_open_leaves_a_download_a_quit_stopped_stopped_and_its_file_kept(be, slow, phase, monkeypatch, tmp_path):
    from appkata_core import install
    held = threading.Event()
    assert be._start_held("the sandbox's setup", "Sandbox support (Setting up…)", lambda: held.wait(20))
    got = {}
    gate = threading.Event()

    def install_(db, app, asset, kind, assets, progress=None, cancel=None, portable=None, phase=None):
        # as install.install asks: in its download's loop, then once more after it has verified the file
        got["at"] = "downloading"
        try:
            while not gate.wait(0.02):
                if cancel():
                    raise install.Cancelled()
            got["at"] = "verifying"
            phase("Verifying")
            got["verified"] = True
            while not got.get("go"):
                time.sleep(0.02)
            if cancel():
                raise install.Cancelled()
            phase("Installing")
            got["at"] = "installed"
        except install.Cancelled as e:
            got["ended"] = type(e).__name__
            raise
        raise install.InstallError("ended by the test")
    monkeypatch.setattr(install, "install", install_)
    try:
        be._install(URL, "")
        assert wait(lambda: got.get("at") == "downloading")
        if phase == "verifying":
            gate.set()
            assert wait(lambda: got.get("verified"))
        be.quitConfirmed({})                                    # Quit AppKata: it waits for the setup, with the window closed
        assert slow.hidden == [1] and slow.quits == []
        be.windowHidden()                                       # as Main.qml reports it
        if phase == "downloading":                              # stopped at once, and says so while nobody can see it
            assert wait(lambda: not be.busy) and not wait(lambda: slow.toasts or slow.kept, 0.3)
        be.windowShown()                                        # a second start brings the window back: it says it is quitting,
        assert slow.toasts == [] and slow.kept == []            # and nothing else
        be.keepOpen()                                           # ...and Keep AppKata open
        if phase == "downloading":                              # said now, and it stays until it is closed
            assert slow.kept == [("info", "Demo: Cancelled by app quit")] and slow.toasts == []
        del slow.toasts[:], slow.kept[:]
        be.keptToastClosed()                                    # (the message closed, as its x does)
        got["go"] = True                                        # the one that was verifying goes on to its next step
        if not wait(lambda: not be.busy, 1.0):
            gate.set()                                          # the download was left running: let it end, to say how
        assert wait(lambda: not be.busy)
        assert got["at"] == phase and got["ended"] == "Stopped", got       # it didn't go on; a quit's stop, which keeps the file
        # the one stopped after Keep AppKata open says so in a window that is open, as a toast of now
        assert slow.toasts == ([("info", "Demo: Cancelled by app quit")] if phase == "verifying" else []) and slow.kept == []
        assert be._stopped == set() and be._stopped_said == []
        be.windowHidden()                                       # closed to the tray: kept for it too, and said as one message
        be._say_stopped("Other: Cancelled by app quit"), be._say_stopped("Demo: Cancelled by app quit")
        assert slow.toasts == ([("info", "Demo: Cancelled by app quit")] if phase == "verifying" else []) and slow.kept == []
        be.windowShown()
        assert slow.kept == [("info", "Other, Demo: Cancelled by app quit")] and be._stopped_said == []
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
            req = f.read()
        assert ('Each says "Cancelled by app quit" after the app\'s name; said while the Quit waits, or with the window closed, it is kept '
                "and said when the window is a running AppKata's again, as a message that stays until it is closed (R2.11.5)."
                ) in " ".join(req[req.index("R1.7.3. "):req.index("R1.8. ")].split())
    finally:
        gate.set(), held.set()
        got["go"] = True
    assert wait(lambda: be.finishing == [])


# CR1 #980 (#970's round 1). #845 and #970 kept two tellings for a window nobody sees, the setup's notes and what a Quit
# stopped, each by a path of its own (_tell, _say_stopped), and every other toast still went into the window as it was:
# closed to the tray, minimized, never opened after a start in the tray, or covered by a Quit that waits. "Demo 1.0
# installed." and "Sync failed: ..." ran their 4.5 s there and were kept nowhere. How it slipped past: each fix asked
# the question of the one message its finding named. The class is "a telling that doesn't ask whether there is a
# window to say it in", so there is one rule now, held where every toast goes through (_say), and it is asked here
# of each kind, from a worker and from a slot, in each state of the window, and of the backend's source: nothing in
# it emits `toast` but the rule.
@pytest.mark.parametrize("kind", ["error", "info"])
@pytest.mark.parametrize("by", ["a worker", "a slot"])
@pytest.mark.parametrize("nobody_sees", ["closed to the tray, or minimized", "a Quit that waits"])
def test_a_toast_of_each_kind_for_a_window_nobody_sees_is_kept_and_said_when_it_opens(be, kind, by, nobody_sees):
    toasts, kept = [], []
    be.toast.connect(lambda k, text: toasts.append((k, text)))
    be.toastKept.connect(lambda k, text: kept.append((k, text)))
    text = "Demo: no checksum" if kind == "error" else "Demo 1.0 installed."

    def say():
        if by == "a worker":
            t = threading.Thread(target=lambda: be._toast.emit(kind, text))
            t.start(), t.join()
        else:
            be._toast.emit(kind, text)                          # as every slot says it: on the main thread, at once
        wait(lambda: toasts or be._kept_said, 2)
    be.windowShown()
    say()                                                       # in a window that is open: a toast of now
    assert toasts == [(kind, text)] and kept == [] and be._kept_said == {}
    del toasts[:]
    if nobody_sees == "a Quit that waits":
        be._quitting = True                                     # (quitConfirmed, with something to wait for)
        be.windowHidden()
        say()
        be.windowShown()                                        # a second start brings the window back: it says only that AppKata is quitting
        assert toasts == [] and kept == [] and be._kept_said == {text: kind}
        be.keepOpen()                                           # Keep AppKata open: the window is a running AppKata's again
    else:
        be.windowHidden()
        say()
        assert toasts == [] and kept == [] and be._kept_said == {text: kind}
        be.windowShown()
    assert toasts == [] and kept == [(kind, text)] and be._kept_said == {}      # said once, as a message that stays
    be.windowHidden(), be.windowShown()
    assert kept == [(kind, text)]


def test_an_install_that_ends_while_the_window_is_closed_says_how_when_it_opens(be, slow):
    be.windowShown()
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    be.windowHidden()                                           # closed to the tray while it downloads
    slow.let(URL, "downloaded"), slow.let(URL, "placed")
    assert wait(lambda: not be.busy and be._kept_said) and slow.toasts == [] and slow.kept == []
    be.windowShown()
    assert slow.kept == [("error", "Demo: ended by the test")] and slow.toasts == []


# #1025's review, P1-12, and the owner's answer (B, in his words: "don't join messages, just start adding '(+N more in
# the App log)' when a second message arrives"). What was kept was said joined by " · ", five at most, and a kept
# message still on screen when the window next opened with more was written over by the newer one. How it slipped
# past: #980's tests opened the window once for each batch, with the toast of the batch before never on screen. The
# class is "a message shown, then replaced unread", so every kept toast is one message and a count, and both ways of
# a second message are here: kept with the first at one opening, and kept while the first is still on screen.
def test_the_window_opens_with_one_kept_message_the_first_error_else_the_first_confirmation_and_a_count_of_the_others(be, pending, caplog):
    import logging
    from appkata import backend
    pending("everyone")
    kept = []
    be.toastKept.connect(lambda k, text, more: kept.append((k, text, more) if more else (k, text)))     # (a count only where there is one)

    def opened(*said):
        be.windowHidden()
        for k, text in said:
            be._toast.emit(k, text)
        be.windowShown()
        out, kept[:] = list(kept), []
        be.keptToastClosed()                                    # (its x, for the next case: the test below is the one without)
        return out
    be.windowShown()
    assert opened(("info", "A 1.0 installed.")) == [("info", "A 1.0 installed.")]                # one message: no count
    assert opened(("info", "A 1.0 installed."), ("info", "B 2.0 updated.")) == [("info", "A 1.0 installed.", 1)]
    # the first error, wherever it came, else the first confirmation; each text once, as an error if it came as one
    with caplog.at_level(logging.INFO, logger="appkata"):
        assert opened(("info", "A 1.0 installed."), ("error", "Sync failed: no network"), ("info", "B 2.0 updated."), ("error", "B: no checksum"),
                      ("error", "Sync failed: no network"), ("info", "A 1.0 installed.")) == [("error", "Sync failed: no network", 3)]
    lines = [r.getMessage() for r in caplog.records]
    # ...and the App log has each one the window didn't say, as not said
    assert [m.partition("counts this one: ")[2] for m in lines if m.startswith("not said in the window")] == ["A 1.0 installed.", "B 2.0 updated.", "B: no checksum"]
    assert not [m for m in lines if m.startswith("not said in the window") and "Sync failed" in m]
    assert opened(("info", "A"), ("error", "A"), ("info", "B")) == [("error", "A", 1)]
    assert opened(("error", "A"), ("info", "A")) == [("error", "A")]
    # no limit of five: thirty messages are one and a count
    assert opened(*[("info", f"App{n} 1.0 installed.") for n in range(30)]) == [("info", "App0 1.0 installed.", 29)]
    # with what the record kept of the setup and what a Quit stopped, which come before the others: an error among them first
    assert backend.keep_setup_note(be.db, "Update installed", "info")
    be.windowHidden(), be._say_stopped("Demo: Cancelled by app quit"), be._say_stopped("Other: Cancelled by app quit")
    assert opened(("info", "A 1.0 installed.")) == [("info", "Update installed", 2)]
    assert backend.keep_setup_note(be.db, "Update installed", "info")
    assert opened(("info", "A 1.0 installed."), ("error", "B: no checksum")) == [("error", "B: no checksum", 2)]
    assert opened() == [] and be._kept_said == {} and be._kept_shown is None
    import reqdocs
    r = " ".join(reqdocs.item("R5.5.1").split())
    assert ("One rule holds for every message, of either kind, an error or a confirmation of a finished action: it is kept by the running AppKata "
            "until the window next opens") in r
    assert ('Messages are never joined: the window says one, the first error kept, else the first confirmation, and every other one only adds a count '
            'after it, "(+N more)", a link that shows the App log (R14.5) and closes the message, as its x does.') in r
    assert "The same message is kept once, as an error if it came as one" in r and "At most 5" not in r
    assert "The App log has each message the window didn't say, as not said." in r


def test_a_message_kept_while_the_kept_one_is_still_on_screen_only_raises_its_count(be, caplog):
    import logging
    from PySide6.QtCore import QObject, Qt
    from PySide6.QtTest import QTest
    kept = []
    be.toastKept.connect(lambda k, text, more: kept.append((k, text, more) if more else (k, text)))     # (a count only where there is one)
    engine, win = _main_window(be)
    try:
        shown = win.findChild(QObject, "keptToast")
        be._toast.emit("info", "Demo 1.1 updated.")             # kept at a start in the tray
        win.show()
        assert wait(lambda: shown.property("opacity") == 1) and shown.property("text") == "Demo 1.1 updated."
        # the window is closed with the message unread, and more is kept: at the next opening its text stays, with a count
        win.hide()
        assert wait(lambda: be._window_open is False)
        with caplog.at_level(logging.INFO, logger="appkata"):
            be._toast.emit("error", "Sync failed: no network")  # (an error too: the one on screen is not replaced by it)
            win.show()
            assert wait(lambda: len(kept) == 2) and kept[1] == ("info", "Demo 1.1 updated.", 1) and shown.property("text") == "Demo 1.1 updated. (+1 more)"
        assert [r.getMessage() for r in caplog.records if "not said" in r.getMessage()] == [
            "not said in the window, which says one message and counts this one: Sync failed: no network"]
        assert (shown.property("kind"), shown.property("opacity")) == ("info", 1) and not shown.property("hiding")
        win.showMinimized()                                     # ...and N counts up, at each opening with more kept
        assert wait(lambda: be._window_open is False)
        be._toast.emit("info", "Other 2.0 installed."), be._toast.emit("info", "Demo 1.1 updated."), be._toast.emit("error", "Other: no checksum")
        win.showNormal()
        assert wait(lambda: len(kept) == 3) and kept[2] == ("info", "Demo 1.1 updated.", 3) and shown.property("text") == "Demo 1.1 updated. (+3 more)"      # (its own text again counts nothing)
        win.hide(), wait(lambda: be._window_open is False), win.show()
        assert not wait(lambda: len(kept) > 3, 0.2)             # an opening with nothing more kept says nothing again
        # closed by its x, the next kept message is said as itself, counting from nothing
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _toast_x(shown))
        assert wait(lambda: shown.property("opacity") == 0 and be._kept_shown is None) and be._kept_count == 0
        win.hide()
        assert wait(lambda: be._window_open is False)
        be._toast.emit("info", "Other 2.1 updated.")
        win.show()
        assert wait(lambda: len(kept) == 4 and shown.property("opacity") == 1) and kept[3] == ("info", "Other 2.1 updated.")
        assert shown.property("text") == "Other 2.1 updated."
    finally:
        _close_main_window(engine, win)
    import reqdocs
    r = " ".join(reqdocs.item("R5.5.1").split())
    assert ("A message kept while that one is still on screen, closed by nobody, doesn't take its place when the window next opens: the text stays "
            "and N counts up.") in r
    assert 'with a count of any others kept, "(+N more)" (R5.5.1), a link that shows the App log' in " ".join(reqdocs.item("R2.11.5").split())


def _toast_links(engine, toast):
    """Where a toast's text says a link is (its own `linkAt`), on its last line, where the count is: each x, and that y."""
    from PySide6.QtCore import QObject
    from PySide6.QtQml import QQmlExpression
    label = toast.findChild(QObject, "label")
    y = int(label.property("height") - 8)

    def link(x):
        got = QQmlExpression(engine.rootContext(), label, f"linkAt({x}, {y})").evaluate()
        return got[0] if isinstance(got, tuple) else got
    return label, [x for x in range(int(label.property("width"))) if link(x)], y


def _toast_link(engine, toast):
    """The middle of a toast's link, as a point in the window."""
    from PySide6.QtCore import QPointF
    label, xs, y = _toast_links(engine, toast)
    assert xs, "no link in the toast's text"
    return label.mapToScene(QPointF((xs[0] + xs[-1]) / 2, y)).toPoint()


def _toast_x(toast):
    """The middle of a toast's x, as a point in the window."""
    from PySide6.QtCore import QObject, QPointF
    x = toast.findChild(QObject, "close")
    return x.mapToScene(QPointF(x.property("width") / 2, x.property("height") / 2)).toPoint()


def _toast_runs(toast):
    """A toast's text as it is drawn: its plain text, and each run of it as (text, is a link, underlined, color), the
    color None where the run has none of its own and is drawn in the text's."""
    from PySide6.QtCore import QObject
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextDocument
    doc = toast.findChild(QObject, "label").findChild(QTextDocument)
    runs, block = [], doc.begin()
    while block.isValid():
        runs += [(block.text()[r.start:r.start + r.length], r.format.isAnchor(), r.format.fontUnderline(), 
                  None if r.format.foreground().style() == Qt.BrushStyle.NoBrush else r.format.foreground().color().name())
                 for r in block.textFormats()]
        block = block.next()
    return doc.toPlainText(), runs


# CR1 #1019 (found by U58's implementer, Dec 28): the toast that stays was one line with no wrap, so a long kept message
# ran off the window. It doesn't reproduce at 58398a3: #1038 (Dec 29) gave every toast text that wraps within the
# window's width less 80, and its test below holds that for a toast of now, at the window's first size. The finding's
# own case had no test: the toast that stays, with a long message and its count, in a window as narrow as it can be
# made, and with a toast of now under it. This is that test; it needed no change to pass.
def test_a_long_message_that_stays_wraps_inside_a_window_as_narrow_as_it_gets(be):
    from PySide6.QtCore import QObject
    engine, win = _main_window(be)
    try:
        kept, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        win.show()
        assert wait(lambda: be._window_open)
        win.setWidth(win.minimumWidth()), win.setHeight(win.minimumHeight())
        assert wait(lambda: win.width() == win.minimumWidth()) and win.width() == 1000 and win.height() == 660
        long = ("Update not installed: open in another account. Quit it there, then Restart to try again; and the setup went on to say "
                + "that a file was in use, " * 10 + "at C:/Users/someone/AppData/Local/Programs/" + "a-folder-with-a-long-name/" * 8 + "app.exe")
        be.windowHidden(), be._toast.emit("error", long), be._toast.emit("info", "Demo 1.1 updated."), be._toast.emit("info", "Other 2.0 updated.")
        be.windowShown()
        assert wait(lambda: kept.property("opacity") == 1) and kept.property("text") == long + " (+2 more)" and kept.property("stays")
        label, x = kept.findChild(QObject, "label"), kept.findChild(QObject, "close")
        # the bar is inside the window, 40 from each side, and as tall as its lines: nothing of the text is outside it
        assert kept.property("width") == win.width() - 80 and kept.property("x") == 40
        assert label.property("lineCount") > 3 and kept.property("height") >= label.property("height") + 26 > 44 + 3 * 13
        assert label.property("x") >= 18 and label.property("x") + label.property("width") <= x.property("x")
        assert label.property("contentWidth") <= label.property("width") + 0.5 and _toast_runs(kept)[0] == long + " (+2 more)"
        assert kept.property("y") >= 0 and x.property("x") + x.property("width") == kept.property("width") - 18
        # with a long toast of now under it, it is still whole, above that one
        be.toast.emit("error", "Demo not installed: " + "the server's answer went on and on, " * 12)
        assert wait(lambda: now_.property("opacity") == 1 and now_.findChild(QObject, "label").property("lineCount") > 3)
        assert wait(lambda: kept.property("y") + kept.property("height") <= now_.property("y")) and kept.property("y") >= 0
        assert now_.property("width") == win.width() - 80 and now_.property("y") + now_.property("height") == win.height() - 28
    finally:
        _close_main_window(engine, win)


# The owner, Dec 29: "put an x icon on the bar's right side (upper-right if multi-line) to close it so the text can be
# selected." A click anywhere on a toast closed it, so its text couldn't be selected to copy (an error's cause, a
# path), and a text longer than the window was cut at both ends: one line in a bar 44 high, as wide as the window less
# 80. Every toast now has the x and text that selects and wraps. One that hides by itself waits while the pointer is
# over it, or it would go from under a selection being made.
def test_every_toast_has_an_x_that_closes_it_and_text_that_is_selected_with_the_mouse_and_wraps(be):
    from PySide6.QtCore import QObject, QPoint, QPointF, Qt
    from PySide6.QtTest import QTest
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    engine, win = _main_window(be)
    try:
        kept, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        win.show()
        assert wait(lambda: be._window_open)
        QTest.mouseMove(win, QPoint(5, 5))                      # (the pointer is somewhere else)

        def parts(toast):
            return toast.findChild(QObject, "label"), toast.findChild(QObject, "close")

        def at(item, x, y):
            return item.mapToScene(QPointF(x, y)).toPoint()
        says = "Demo 1.0 installed."
        be.toast.emit("info", says)
        label, x = parts(now_)
        assert wait(lambda: now_.property("opacity") == 1) and now_.property("hiding") and now_.property("text") == says
        # one line: the bar is 44 high as it was, with the text and the x at its middle, the x at the right
        assert now_.property("height") == 44 and label.property("lineCount") == 1
        assert abs(label.property("y") + label.property("height") / 2 - 22) <= 0.5 and abs(x.property("y") + x.property("height") / 2 - 22) <= 1
        assert label.property("x") + label.property("width") <= x.property("x") and x.property("x") + x.property("width") == now_.property("width") - 18
        # the text is the toast's own: its font, color and bold, read-only
        font = label.property("font")
        assert (font.pixelSize(), font.bold(), label.property("readOnly"), label.property("selectByMouse")) == (13, True, True, True)
        assert label.property("color") == now_.property("ink") and _toast_runs(now_) == (says, [(says, False, False, None)])
        # the pointer over it holds its going (not chosen: no hold, where it could fade under a selection being made)
        QTest.mouseMove(win, at(label, 3, label.property("height") / 2))
        assert wait(lambda: not now_.property("hiding")) and now_.property("opacity") == 1
        # a click on the text closes nothing, and a drag over it selects it
        QTest.mouseClick(win, left, none, at(label, label.property("width") / 2, label.property("height") / 2))
        assert not wait(lambda: now_.property("opacity") < 1 or now_.property("hiding"), 0.3)
        QTest.mousePress(win, left, none, at(label, 0, label.property("height") / 2))
        QTest.mouseMove(win, at(label, label.property("width") / 2, label.property("height") / 2))
        QTest.mouseMove(win, at(label, label.property("width") - 1, label.property("height") / 2))
        QTest.mouseRelease(win, left, none, at(label, label.property("width") - 1, label.property("height") / 2))
        assert wait(lambda: label.property("selectedText") == says), label.property("selectedText")
        assert now_.property("opacity") == 1 and not now_.property("hiding")
        # ...and its time starts again when the pointer leaves
        QTest.mouseMove(win, QPoint(5, 5))
        assert wait(lambda: now_.property("hiding")) and now_.property("opacity") == 1
        # the x closes it
        QTest.mouseClick(win, left, none, _toast_x(now_))
        assert wait(lambda: now_.property("opacity") == 0) and not now_.property("hiding")
        QTest.mouseMove(win, QPoint(5, 5))
        # a text longer than the window wraps within the window's width less 80, and the toast grows with it: nothing
        # of it is outside the bar, and the x is at the upper right, beside the first line
        long = "Demo not installed: " + "the server's answer went on and on, " * 12 + "and then a path/with/no/space/" + "x" * 400 + " (try again)"
        be.toast.emit("error", long)
        assert wait(lambda: now_.property("opacity") == 1 and now_.property("text") == long) and label.property("selectedText") == ""
        lines, high = label.property("lineCount"), now_.property("height")
        assert lines > 3 and now_.property("width") == win.width() - 80 and high > 44 + 3 * 13
        assert label.property("y") >= 13 and label.property("y") + label.property("height") <= high - 13
        assert label.property("x") >= 18 and label.property("x") + label.property("width") <= x.property("x")
        assert label.property("contentWidth") <= label.property("width") + 0.5 and _toast_runs(now_)[0] == long
        first = label.property("y") + label.property("contentHeight") / lines
        assert label.property("y") <= x.property("y") and x.property("y") + x.property("height") <= first + 1 < high / 2
        assert x.property("x") + x.property("width") == now_.property("width") - 18
        assert now_.property("y") >= 0 and now_.property("y") + high == win.height() - 28
        # what was kept is above it, however tall, and its own x closes it as its link does; the pointer holds nothing of
        # one that stays, which no timer hides
        be.windowHidden(), be._toast.emit("info", "Other 2.0 updated."), be._toast.emit("info", "Demo 1.1 updated."), be.windowShown()
        assert wait(lambda: kept.property("opacity") == 1) and kept.property("text") == "Other 2.0 updated. (+1 more)"
        assert kept.property("y") + kept.property("height") <= now_.property("y") and kept.property("height") == 44
        ink = kept.property("ink").name()
        assert _toast_runs(kept) == ("Other 2.0 updated. (+1 more)", [("Other 2.0 updated. ", False, False, None), ("(+1 more)", True, True, ink)])
        klabel = parts(kept)[0]
        QTest.mouseMove(win, at(klabel, 3, klabel.property("height") / 2))
        assert not wait(lambda: kept.property("hiding"), 0.2)
        QTest.mouseMove(win, _toast_link(engine, kept))         # over the link the pointer is a hand, over the text the text's
        pointer = klabel.findChild(QObject, "pointer")
        assert wait(lambda: pointer.property("cursorShape") == Qt.CursorShape.PointingHandCursor)
        QTest.mouseMove(win, at(klabel, 3, klabel.property("height") / 2))
        assert wait(lambda: pointer.property("cursorShape") == Qt.CursorShape.IBeamCursor)
        QTest.mouseClick(win, left, none, at(klabel, 3, klabel.property("height") / 2))
        assert not wait(lambda: kept.property("opacity") < 1, 0.3) and be._kept_shown == ("info", "Other 2.0 updated.")
        QTest.mouseClick(win, left, none, _toast_x(kept))
        assert wait(lambda: kept.property("opacity") == 0 and be._kept_shown is None) and be._kept_count == 0
        # a short text after a long one: the bar is one line again
        QTest.mouseMove(win, QPoint(5, 5))
        be.toast.emit("info", says)
        assert wait(lambda: now_.property("text") == says and now_.property("height") == 44) and label.property("lineCount") == 1
        # and an error kept with a count: white on red, the link too
        be.windowHidden(), be._toast.emit("error", "Sync failed: <no> network"), be._toast.emit("info", "Demo 1.1 updated."), be.windowShown()
        assert wait(lambda: kept.property("opacity") == 1 and kept.property("kind") == "error")
        assert _toast_runs(kept) == ("Sync failed: <no> network (+1 more)",
                                     [("Sync failed: <no> network ", False, False, None), ("(+1 more)", True, True, "#ffffff")])
        assert klabel.property("color").name() == "#ffffff"
    finally:
        _close_main_window(engine, win)
    import reqdocs
    r = " ".join(reqdocs.item("R5.5").split())
    assert ("It goes by itself after a few seconds, and waits while the pointer is over it: its time starts again when the pointer leaves. Every "
            "message has an x at its right side that closes it. A click on its text closes nothing, so the text can be selected with the mouse "
            "and copied: only a click on the x closes a message, or one on the count of a kept message, a link that shows the App log and then "
            "closes the message (R5.5.1). A text wider than the window less 80 wraps, and the message grows taller with it, the x at its upper "
            "right, beside the first line.") in r
    # R5.5 said "a click anywhere else on it closes nothing", which R5.5.1's link, in the text, does not hold to (#1038's
    # review, P1-5): the two items say the same of the link, as the window does (the test below)
    assert "anywhere else" not in r and "a link that shows the App log (R14.5) and closes the message, as its x does" in " ".join(reqdocs.item("R5.5.1").split())


# #1038's review, P1-4: the text that selects is a TextEdit, which takes the keyboard focus when it is pressed (so that
# Ctrl+C copies a selection), and nothing gave it back: a toast closed by its x, its link or its timer was hidden and
# still had the focus, and every key typed after it went to the hidden text until something was clicked. The toast's
# earlier text took no focus, so no test typed after a click on one.
# The class: an item that takes the focus and then goes. The toast gives the focus back to the item that had it.
def test_a_toast_whose_text_was_clicked_gives_the_keyboard_back_to_the_item_that_had_it_however_it_closes(be, monkeypatch):
    from PySide6.QtCore import QObject, QPoint, QPointF, Qt
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from appkata_core import applog
    left, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    monkeypatch.setattr(applog, "combined", lambda: "the joined log")       # (no real log is joined, and no editor started)
    monkeypatch.setattr(applog, "open_in_editor", lambda path: None)
    engine, win = _main_window(be)
    try:
        kept, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        win.show(), win.requestActivate()
        assert wait(lambda: be._window_open and win.isActive())
        field = next(i for i in win.findChildren(QQuickItem) if i.inherits("QQuickTextInput") and i.isVisible() and i.width() > 40)
        typed = []

        def middle(item):
            return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()

        def type_(key):
            typed.append(key)
            QTest.keyClick(win, key)
            # (in any order: a field that loses the keyboard puts its cursor at its start, to show where a long path starts)
            return wait(lambda: sorted(field.property("text")) == sorted(typed), 1)
        QTest.mouseClick(win, left, none, middle(field))
        assert wait(lambda: win.activeFocusItem() is field) and type_("a")

        def clicked(toast):
            """The toast's text, clicked: it has the keyboard, as a selection's copy needs, and the key isn't the field's."""
            label = toast.findChild(QObject, "label")
            assert wait(lambda: toast.property("opacity") == 1)
            QTest.mouseClick(win, left, none, middle(label))
            assert wait(lambda: win.activeFocusItem() is label) and toast.property("opacity") == 1
            return label

        def given_back(toast, how):
            assert wait(lambda: not toast.property("up"), 8), how
            assert wait(lambda: win.activeFocusItem() is field, 1), (how, win.activeFocusItem())
            assert type_("b"), (how, field.property("text"))                # the next key is the field's
            assert wait(lambda: toast.property("opacity") == 0)
        # its x
        be.toast.emit("info", "Demo 1.0 installed.")
        clicked(now_)
        QTest.mouseClick(win, left, none, _toast_x(now_))
        given_back(now_, "x")
        # its timer, which starts again when the pointer leaves it
        be.toast.emit("info", "Demo 1.1 updated.")
        clicked(now_)
        QTest.mouseMove(win, QPoint(5, 5))
        assert wait(lambda: now_.property("hiding"))
        given_back(now_, "timer")
        # the kept one's x, and its link
        be.windowHidden(), be._toast.emit("info", "Other 2.0 updated."), be._toast.emit("info", "Demo 1.2 updated."), be.windowShown()
        clicked(kept)
        QTest.mouseClick(win, left, none, _toast_x(kept))
        given_back(kept, "kept x")
        be.windowHidden(), be._toast.emit("info", "Other 2.1 updated."), be._toast.emit("info", "Demo 1.3 updated."), be.windowShown()
        clicked(kept)
        QTest.mouseClick(win, left, none, _toast_link(engine, kept))
        given_back(kept, "link")
        # both on screen, each one's text clicked in turn: the item is the one that had the keyboard before either
        be.windowHidden(), be._toast.emit("info", "Other 2.2 updated."), be.windowShown()
        be.toast.emit("info", "Demo 1.4 updated.")
        clicked(kept), clicked(now_)
        QTest.mouseClick(win, left, none, _toast_x(kept))       # (the one without the keyboard closes: nothing moves)
        assert wait(lambda: kept.property("opacity") == 0) and win.activeFocusItem() is now_.findChild(QObject, "label")
        QTest.mouseClick(win, left, none, _toast_x(now_))
        given_back(now_, "the second of two")
        # a toast that closes without the keyboard takes it from nobody
        be.toast.emit("info", "Demo 1.5 updated.")
        assert wait(lambda: now_.property("opacity") == 1) and type_("c")
        QTest.mouseClick(win, left, none, _toast_x(now_))
        assert wait(lambda: now_.property("opacity") == 0) and win.activeFocusItem() is field and type_("d")
    finally:
        _close_main_window(engine, win)
    import reqdocs
    assert ("A message whose text was clicked has the keyboard, so that what is selected can be copied with it, and gives it back when it goes, "
            "however it goes, to what had it before the click.") in " ".join(reqdocs.item("R5.5").split())


# The owner, Dec 29: the count is a link to the App log, and its text is "(+N more)". It was "(+N more in the App log)",
# words that named a place and left finding it (the ⋮ menu's Show app log) to the reader. The backend gives the count
# apart from the message and the window writes it, so the link is the window's own markup and a message stays text.
def test_the_kept_toasts_count_is_a_link_that_shows_the_app_log_and_closes_the_toast(be, monkeypatch):
    from PySide6.QtCore import QObject, Qt
    from PySide6.QtTest import QTest
    from appkata_core import applog
    opened, kept = [], []
    monkeypatch.setattr(applog, "combined", lambda: "the joined log")       # (no real log is joined, and no editor started)
    monkeypatch.setattr(applog, "open_in_editor", opened.append)
    be.toastKept.connect(lambda k, text, more: kept.append((k, text, more)))
    engine, win = _main_window(be)
    try:
        shown, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        be._toast.emit("info", "Demo 1.1 updated."), be._toast.emit("error", "Sync failed: no network"), be._toast.emit("info", "Other 2.0 installed.")
        win.show()
        assert wait(lambda: shown.property("opacity") == 1) and kept == [("error", "Sync failed: no network", 2)]
        assert (shown.property("message"), shown.property("more")) == ("Sync failed: no network", 2)
        assert shown.property("text") == "Sync failed: no network (+2 more)"
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _toast_link(engine, shown))
        assert wait(lambda: opened == ["the joined log"])                   # Show app log, as the ⋮ menu's (R14.5)...
        assert wait(lambda: shown.property("opacity") == 0 and be._kept_shown is None) and be._kept_count == 0     # ...and closed
        assert not wait(lambda: len(opened) > 1 or now_.property("opacity") > 0, 0.2)      # once, and nothing said of it
        # the count starts again: the next opening says a message of its own, with a count and a link of its own
        win.hide()
        assert wait(lambda: be._window_open is False)
        be._toast.emit("info", "Other 2.1 updated."), be._toast.emit("info", "Demo 1.2 updated.")
        win.show()
        assert wait(lambda: len(kept) == 2 and shown.property("opacity") == 1) and kept[1] == ("info", "Other 2.1 updated.", 1)
        assert shown.property("text") == "Other 2.1 updated. (+1 more)" and _toast_links(engine, shown)[1]
        # a message with no count has no link, whatever is in it: it is text, and only the window's count is markup
        be.keptToastClosed(), win.hide()
        assert wait(lambda: be._window_open is False)
        markup = 'Demo: <a href="log">(+9 more)</a> &amp; <b>bold</b>'
        be._toast.emit("error", markup)
        win.show()
        assert wait(lambda: len(kept) == 3 and shown.property("text") == markup) and kept[2] == ("error", markup, 0)
        assert _toast_links(engine, shown)[1] == []
        be.toast.emit("info", markup)                                       # (a toast of now is the same component)
        assert wait(lambda: now_.property("opacity") == 1 and now_.property("text") == markup) and _toast_links(engine, now_)[1] == []
    finally:
        _close_main_window(engine, win)
    import reqdocs
    assert ('**Show app log** in the ⋮ menu (R5.4), which the count of a kept message, "(+N more)", is a link to (R5.5.1):'
            ) in " ".join(reqdocs.item("R14.5").split())
    assert "more in the App log" not in reqdocs.item("R5.5.1") + reqdocs.item("R2.11.5")
    # nothing in the backend writes the count: the window does, from the number
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        assert " more" not in "".join(line for line in f if ".emit(" in line)


# Show app log's failure said "Couldn't open the log: ...": what didn't work, in none of the message rule's form
# (R5.5.2, "<thing> <state>: <cause>"), of a thing the rule has keep its name, the App log.
def test_an_app_log_that_cannot_be_opened_is_said_in_the_message_rules_form(be, monkeypatch):
    from PySide6.QtCore import QObject, Qt
    from PySide6.QtTest import QTest
    from appkata_core import applog

    def no_editor(path):
        raise OSError("no text editor found")
    monkeypatch.setattr(applog, "combined", lambda: "the joined log")       # (no real log is joined, and no editor started)
    monkeypatch.setattr(applog, "open_in_editor", no_editor)
    toasts = []
    be.toast.connect(lambda k, text: toasts.append((k, text)))
    be.showAppLog()                                             # the ⋮ menu's, and Settings' Show
    assert toasts == [("error", "App log not opened: no text editor found")]
    assert "AppKata" not in toasts[0][1] and "Couldn't" not in toasts[0][1]
    # ...and the kept toast's link: the toast closes as it does when the log opens, and the failure is said as a toast of now
    engine, win = _main_window(be)
    try:
        shown, now_ = win.findChild(QObject, "keptToast"), win.findChild(QObject, "toast")
        be._toast.emit("info", "Demo 1.1 updated."), be._toast.emit("info", "Other 2.0 installed.")
        win.show()
        assert wait(lambda: shown.property("opacity") == 1 and shown.property("more") == 1)
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, _toast_link(engine, shown))
        assert wait(lambda: shown.property("opacity") == 0 and now_.property("opacity") == 1) and be._kept_shown is None
        assert (now_.property("kind"), now_.property("text")) == ("error", "App log not opened: no text editor found")
    finally:
        _close_main_window(engine, win)


def test_a_backend_no_window_has_told_anything_says_a_toast_as_it_comes(be):
    # (a Backend with no window at all, as these tests' and a tool's: nothing to keep a message for)
    toasts = []
    be.toast.connect(lambda k, text: toasts.append((k, text)))
    assert be._window_open is None
    be._toast.emit("info", "Demo 1.0 installed.")
    assert toasts == [("info", "Demo 1.0 installed.")] and be._kept_said == {}


def test_a_window_made_and_not_shown_yet_is_one_nobody_sees_as_at_a_start_in_the_tray(be):
    from PySide6.QtCore import QObject
    toasts, kept = [], []
    be.toast.connect(lambda k, text: toasts.append((k, text)))
    be.toastKept.connect(lambda k, text: kept.append((k, text)))
    engine, win = _main_window(be)                              # `appkata --tray`: the window is made, and not shown
    try:
        assert be._window_open is False and not win.isVisible()
        be._toast.emit("info", "Demo 1.1 updated.")
        assert toasts == [] and kept == []
        win.show()                                              # opened from the tray
        shown = win.findChild(QObject, "keptToast")
        assert wait(lambda: kept and shown.property("opacity") == 1) and kept == [("info", "Demo 1.1 updated.")] and toasts == []
        assert shown.property("text") == "Demo 1.1 updated." and not shown.property("hiding")
    finally:
        _close_main_window(engine, win)


def test_nothing_in_the_backend_says_a_toast_but_the_one_rule():
    """The class, at the source: every toast of the backend's goes through `_say` (by `_toast`, from any thread), which
    asks whether there is a window to say it in. A line that emits `toast` itself says it into whatever window there is."""
    import re
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        src = f.read()
    emits = [line.strip() for line in src.splitlines() if re.search(r"\bself\.toast\.emit\(", line)]
    assert emits == ["self.toast.emit(kind, text)"], emits
    assert "self._toast.connect(self._say)" in src and "_toast.connect(self.toast)" not in src
    for name in ("app.py", "single.py"):
        with open(os.path.join(here, "src", "appkata", name), encoding="utf-8") as f:
            assert not re.search(r"\btoast\.emit\(", f.read()), name


# CR1 #1020 (found during #961's sweep). Several of the backend's toasts had no text test: the old AppArmor profile's,
# "is now tracked", the refusals to uninstall the running app and to remove the built-in Source, and the restart's
# "new version not found". Rewording them in #961 failed nothing, so a later change of what one says would pass
# unseen. How it slipped past: a toast gets a text test when its feature does, and nothing asks whether every toast
# has one. The class is "a text the user reads that no test holds", so every text written where the backend says
# it is in the table here, by the function that says it, with `{}` for each value: a new toast, a reworded one and
# one that is gone each fail it. A text made elsewhere (an error's own words, a helper's) is counted by function,
# and is held where it is made. The five the finding names are also said here, each by its own road.
def _toasts_written_in(src):
    """[(function, text)] for each toast the source says (an emit of `toast` or `_toast`, `_tell`, `_say`), in the
    order they are written: the text's words with `{}` for each value and `{a|b}` for a choice between two, or None
    where none of the text is written at the call."""
    def words(a):
        if isinstance(a, ast.Constant) and isinstance(a.value, str):
            return a.value
        if isinstance(a, ast.JoinedStr):
            return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in a.values)
        if isinstance(a, ast.BinOp) and isinstance(a.op, ast.Add):
            left, right = words(a.left), words(a.right)
            return ("{}" if left is None else left) + ("{}" if right is None else right)
        if isinstance(a, (ast.IfExp, ast.BoolOp)):
            parts = [words(v) for v in ([a.body, a.orelse] if isinstance(a, ast.IfExp) else a.values)]
            return "{" + "|".join(p or "" for p in parts) + "}" if any(p is not None for p in parts) else None
        return None
    by_place = {}
    for f in (n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)):       # (the outer function of two first)
        for call in (n for n in ast.walk(f) if isinstance(n, ast.Call) and n.args):
            said = ast.unparse(call.func)
            if said in ("self._toast.emit", "self.toast.emit", "self._tell", "self._say"):
                by_place.setdefault((call.lineno, call.col_offset), (f.name, words(call.args[0] if said in ("self._tell", "self._say") else call.args[-1])))
    return [by_place[place] for place in sorted(by_place)]


_TOASTS = [
    ("_install_self", 'AppKata not installed: {}'),
    ("quitConfirmed", 'Restarting as soon as {} has finished.'),
    ("_restart_self", 'Update starting: the app closes while it installs, and opens again.'),
    ("_restart_self", 'Restart failed: new version not found'),
    ("_say_setup_end", 'Update not installed: setup not started ({}). Restart to try again'),
    ("_say_setup_end", "Update not installed: Windows' prompt declined. Restart to try again"),
    ("_say_setup_end", 'Restart to finish update'),
    ("_take_prefs", "Couldn't change start at login: {}"),
    ("_put_copy", '{} not applied: {} (set it again in Settings)'),
    ("setToken", 'Token not kept ({}): {} ({})'),
    ("syncNow", 'Sync failed: {}'),
    ("installWith", "That sandbox choice can't be applied: {}."),
    ("flathubDeclined", '{}: {}'),
    ("_install_channel", '{} {} {}.'),
    ("_install_channel", '{}: {}'),
    ("_install_channel", '{}: {}'),
    ("adopt", '{} is now tracked.'),
    ("_install", '{} is installed another way (uninstall that copy first).'),
    ("_install", 'Restart Windows to finish installing {}.'),
    ("_install", '{} installed for everyone: its installer installs for no single account'),
    ("_install", "{} installed for you only: its installer doesn't install for everyone"),
    ("_install", 'AppKata {} installed. Restart to use it.'),
    ("_install", '{} {} installed{ and pinned.|.}{}{ {}.|}'),
    ("_install", '{}: {}'),
    ("_install", '{}: {}'),
    ("_install", '{}: {}'),
    ("_install", '{}: {}'),             # (a move whose new copy is installed and not recorded: P4-5)
    ("installMsvcrt", 'Microsoft Visual C++ Run-time installed.{ Restart Windows to finish.|}'),
    ("installMsvcrt", 'Visual C++ run-time: cancelled.'),
    ("installMsvcrt", 'Visual C++ run-time: {}'),
    ("update", '{} updates itself.'),
    ("update", '{} is updated by {}.'),
    ("_uninstall", 'Uninstall unsupported: this is the running app'),
    ("_uninstall", '{} uninstalled.{}'),
    ("_uninstall", '{}: cancelled.'),
    ("openApp", "{} didn't start (exit {}){: {}|}. See the App log."),
    ("addSourceWith", 'Not added: {}.'),
    ("setSourceSettings", 'Not saved: {}.'),
    ("removeSource", 'Source not removed: built in'),
    ("removeSource", '{} uninstalled.{}'),
    ("removeTrust", '{} removed.{}'),
    ("setSandbox", "That sandbox choice can't be applied: {}."),
    ("setSandbox", 'Not shared: {}. No app is ever given these folders.'),
    ("_apply_sandbox", "Couldn't change the sandbox of {}: {}. It couldn't all be put back either: {} {}'t as {}."),
    ("_apply_sandbox", "Couldn't change the sandbox of {}, so it runs as it did: {}"),
    ("_run_setup", 'Sandbox support is set up. Sandboxed apps will now run contained.'),
    ("_run_setup", 'Sandbox setup: {}'),
    ("repairSandboxSupport", "Old AppArmor profile removed: sandboxes run under the system's own."),
    ("repairSandboxSupport", 'Sandbox repair: {}'),
    ("registerLinks", 'appkata:// links not changed: {}'),
    ("exportTo", 'Exported {} sources and {} trusts.'),
    ("exportTo", 'Export failed: {}'),
    ("importFrom", '{}{; {} problems (see the app log)|.}'),
    ("importFrom", 'Import failed: {}'),
    ("importFrom", 'Import failed: {}: {} (see the app log)'),
    ("importFrom", 'Import failed: {}'),
    ("showAppLog", 'App log not opened: {}'),
]
# ...and how many each function says with a text made elsewhere
_TOASTS_MADE_ELSEWHERE = {"setupStopped": 1, "_say_still_older": 1, "_say_cancelled": 1, "_taken": 2, "_say": 1, "_say_stopped": 1, "_say_setup_end": 3, "_tell": 1, "adopt": 1, "_install": 2, "_uninstall": 2, "installMsvcrt": 1, "openApp": 1, "_open_link": 1, "setPinned": 1, "addSourceWith": 1, "removeSource": 1, "updateSourceUrl": 2, "_move_own_review": 2, "_commit_moved_review": 3, "addTrustScored": 2, "_tell_sandboxed": 1, "openFolder": 1, "importFrom": 1}


def test_every_toast_the_backend_writes_is_held_to_its_words():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        said = _toasts_written_in(f.read())
    assert [(name, text) for name, text in said if text is not None] == _TOASTS
    elsewhere = {}
    for name, text in said:
        if text is None:
            elsewhere[name] = elsewhere.get(name, 0) + 1
    assert elsewhere == _TOASTS_MADE_ELSEWHERE
    # the reader reads each form a text is written in, and a new emit is a new row
    forms = {'self._toast.emit("info", "Done.")': "Done.", 'self.toast.emit(kind, f"{name} installed.")': "{} installed.",
             'self._tell("Restart to finish update")': "Restart to finish update", 'self._say("a" + str(e))': "a{}",
             'self._toast.emit("error", f"{n}: {e}" + (" Again." if again else ""))': "{}: {}{ Again.|}",
             'self._tell(known.get(why) or "Update not installed")': "{|Update not installed}", 'self._toast.emit("error", str(e))': None}
    for call, text in forms.items():
        assert _toasts_written_in(f"class B:\n    def f(self):\n        {call}\n") == [("f", text)], call
    assert len(_toasts_written_in("class B:\n    def f(self):\n        self._toast.emit('info', 'One.')\n        self._toast.emit('info', 'One.')\n")) == 2


def test_the_five_toasts_that_had_no_text_test_say_their_words_each_by_its_own_road(be, monkeypatch):
    from appkata_core import APPKATA_REPO
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))

    def said():
        assert wait(lambda: toasts)
        got = list(toasts)
        del toasts[:]
        return got
    # the running app isn't uninstalled, and the built-in Source isn't removed, with or without its app
    be.uninstall(APPKATA_REPO)
    assert said() == [("error", "Uninstall unsupported: this is the running app")]
    for and_uninstall in (False, True):
        be.removeSource(APPKATA_REPO, and_uninstall)
        assert said() == [("error", "Source not removed: built in")]
    assert be.db.one("SELECT url FROM sources WHERE url=?", (APPKATA_REPO,))
    # a copy installed outside that a channel matches is tracked, by the app's name
    source(be, release("1.0"))
    monkeypatch.setattr(foreign, "adopt", lambda db, url: {"flatpak": "org.example.Demo"})
    be.adopt(URL)
    assert said() == [("info", "Demo is now tracked.")]
    monkeypatch.setattr(foreign, "adopt", lambda db, url: (_ for _ in ()).throw(ValueError("Demo: no channel has this copy")))
    be.adopt(URL)
    assert said() == [("error", "Demo: no channel has this copy")]
    # a restart with no new version at the installed copy's path
    assert be._restart_self() is False
    assert said() == [("error", "Restart failed: new version not found")]
    # the AppArmor profile set up before the system had its own is removed, or the repair says why it wasn't
    removed = []
    monkeypatch.setattr(sandbox, "other_bwrap_profiles", lambda: ["bwrap-userns-restrict"])
    monkeypatch.setattr(sandbox, "remove_profile", lambda: removed.append(1))
    monkeypatch.setattr(be, "_heal_launchers", lambda actor="system": [])
    be.repairSandboxSupport()
    assert said() == [("info", "Old AppArmor profile removed: sandboxes run under the system's own.")] and removed == [1]
    monkeypatch.setattr(sandbox, "remove_profile", lambda: (_ for _ in ()).throw(sandbox.SandboxError("the profile is still loaded")))
    be.repairSandboxSupport()
    assert said() == [("error", "Sandbox repair: the profile is still loaded")]


# CR1 #961 (the owner's walk thru of Dec 27). About a hundred messages named the app ("The downloaded AppKata setup
# can't be opened ...", "AppKata doesn't download from this address ..."), against the owner's rule for a message,
# which was written nowhere in the project: each was worded by whoever wrote its code. How it slipped past: a text
# test holds a message to its own words, and nothing held every message to the rule. The class is "a message that
# names the app", so the rule is R5.5.2 now, and this reads every text the code says as a toast or raises as an
# error: one that names AppKata is in the list here, with why it does, or fails.
# #1025's review, P1-7. That test read a text only where it was written at the raise or the emit: `raise X("...")`
# and the last argument of an emit, `_tell` or `_say`. A message held in a constant, built into a name first, returned
# by a helper or a property, or given as `_tell`'s first argument passed whatever it said: of seven such sources its
# detector caught two, and one message of this PR got through (P1-9, a property's text). How it slipped past: the
# test followed the roads a message takes, and each new road needed adding. The class is "a text that names the app,
# by any road", so every string of the code is read, wherever it goes: one that names AppKata as a word is in the
# list here, with why it does, or is a kind the rule leaves out (below), or fails. And the list holds nothing the
# code no longer says.
_FILES = ("AppKata.md", "AppKata.log", "AppKata-prev.log", "AppKata export")       # its files, by their names
# the name as a word of a text: not a part of a longer name (AppKataOpen, AppKata-1.0.AppImage, X-AppKata, a folder of a path)
_AS_A_WORD = re.compile(r"(?<![\w./\\-])AppKata(?![\w/\\*-]|\.\w)")
_KEPT = {
    # buttons and labels that act on AppKata itself, or name what a Quit waits for in its list (R1.7.3)
    "Open AppKata", "Quit AppKata", "AppKata's update", "AppKata's update (Installing…)",
    # the product as the thing a message is about: the installed app's own name (R2.11), its data folder (R17.3.1)
    "AppKata {} installed. Restart to use it.", "AppKata not installed: {}", "AppKata's data and the apps' private homes",
    # the App log's words for why nothing is taken on (_closing_says: logged, never shown), and its lines' marks
    "AppKata is quitting", "AppKata is restarting", "AppKata's update is being installed, which closes AppKata", "AppKata's update has only just ended",
    "AppKata: running", "--- {} AppKata: starting {}",
    # what it writes into files and requests by its name: a reviews file's heading, a .cmd file's mark, its entries' names, a header
    "# AppKata reviews", "@rem made by AppKata", "Name=AppKata", "User-Agent: AppKata", "URL:AppKata link",
    # the tour's captions, which describe the product to a reader outside it
    "AppKata updates it because it runs sandboxed, and it's shown not sandboxed (R17.12)", "installed through a package channel, and sandboxed by AppKata (R17.1)",
}


def _names_it(text):
    rest = text.replace("restart AppKata", "")      # (where no Restart button is: kept, since "restart" alone could mean the computer)
    for name in _FILES:
        rest = rest.replace(name, "")
    return bool(_AS_A_WORD.search(rest))


def _said_with_the_name(src, launchers=False):
    """[(line, text)]: each text of a Python source that names the app as a word, by whatever road it is said. Left
    out, as R5.5.2 leaves them: a docstring; what is given to the App log, the Audit or the command line (`print`, an
    argument's help); the name alone, as a value (a record's name, a folder, a tooltip), unless it is added to other
    text, which is then read whole; and, of a launcher's script (`launchers`: sandbox.py), its comments and what it
    writes to the terminal or its log. An f-string is read with `{}` for each value, a script line by line."""
    tree = ast.parse(src)
    parent = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    unread = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            unread.add(node.body[0].value)
        elif isinstance(node, ast.Call):
            f = ast.unparse(node.func)
            if f.split(".")[0] in ("log", "logging", "audit") or f.endswith(("._audit", ".add_argument", ".ArgumentParser")) or f == "print":
                unread.update(ast.walk(node))
        elif isinstance(node, ast.JoinedStr):
            unread.update(n for n in ast.walk(node) if n is not node and isinstance(n, ast.Constant))
    out = []
    for node in ast.walk(tree):
        if node in unread or not (isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str))):
            continue
        value = node.value if isinstance(node, ast.Constant) else "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
        if not _names_it(value):
            continue
        if value.strip() == "AppKata":
            if isinstance(parent.get(node), ast.BinOp):         # "AppKata" + " can't ...": the text is the sum
                whole = node
                while isinstance(parent.get(whole), ast.BinOp):
                    whole = parent[whole]
                out.append((node.lineno, " ".join(ast.get_source_segment(src, whole).split())))
            continue
        for line in value.splitlines():
            line = " ".join(line.split())
            if _names_it(line) and not (launchers and (line.startswith("#") or ">&2" in line or '>> "$log"' in line or line.startswith('print("AppKata: '))):
                out.append((node.lineno, line))
    return out


def test_the_reading_of_every_text_sees_a_message_by_each_road_it_can_take():
    # the roads the review named, each with a message that names the app: all are read (the test before read the first two)
    roads = {"a raise with its text": 'raise InstallError("AppKata can\'t install it")',
             "an emit's last argument": 'self._toast.emit("error", "AppKata can\'t install it")',
             "_tell's first argument": 'self._tell("AppKata can\'t install it", "info")',
             "an exception built into a name": 'too_long = InstallError(f"AppKata can\'t install {name}")\nraise too_long',
             "a constant raised by name": 'NOT_X = "AppKata can\'t install it"\nraise InstallError(NOT_X)',
             "a helper's return": 'def _refusal(name):\n    """Why not."""\n    return "AppKata can\'t install it"',
             "a property": '@Property(str)\ndef says(self):\n    return f"It closes as soon as AppKata\'s {what} has finished."',
             "a text in parts": 'x = ("AppKata can\'t install it "\n     "this time")',
             "the name added to a text": 'x = "AppKata" + " can\'t install it"',
             "a line of a script": 'x = """set -eu\nzenity --error --text "AppKata can\'t start it"\n"""'}
    assert {road: len(_said_with_the_name(src)) for road, src in roads.items()} == dict.fromkeys(roads, 1)
    # ...and what the rule leaves out isn't: the name as a value, a longer name, its files, a log, an audit, a docstring, a terminal
    for src in ('name = "AppKata"', 'tray.setToolTip("AppKata")', 'os.path.join(base, "AppKata", "Logs")', 'x = "AppKata-log.txt"', 'x = "X-AppKata=true"',
                'x = "no AppKata.md in the repository root"', 'x = "not an AppKata export"', 'log.info("AppKata is quitting: %s", why)',
                'self._audit("you", "setting", "removed AppKata\'s AppArmor profile")', 'def f():\n    """AppKata does it."""',
                'print(f"appkata: couldn\'t install AppKata: {e}", file=sys.stderr)', 'x = "Install it and restart AppKata."'):
        assert _said_with_the_name(src) == [], src
    script = 'x = """# Written by AppKata\necho "AppKata: no bwrap" >&2\nzenity --text "AppKata can\'t"\n"""'
    assert [text for _, text in _said_with_the_name(script, launchers=True)] == ['zenity --text "AppKata can\'t"']


def test_no_text_of_the_code_names_the_app_but_where_it_is_kept():
    import reqdocs
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    named, kept = [], set()
    paths = sorted(glob.glob(os.path.join(here, "src", "appkata*", "**", "*.py"), recursive=True))
    assert len(paths) > 40 and any(p.endswith("sandbox.py") for p in paths)
    for path in paths:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        rel = os.path.relpath(path, here).replace(os.sep, "/")
        for line, text in _said_with_the_name(src, launchers=rel == "src/appkata_core/sandbox.py"):
            kept.add(text)
            if text not in _KEPT:
                named.append(f"{rel}:{line}: {text}")
    assert named == [], "\n".join(named)
    assert kept == _KEPT, _KEPT - kept                          # (and the list holds nothing the code no longer says)
    assert "and the app never named as the speaker" in " ".join(reqdocs.item("R5.5.2").split())


# PR #1096's review, P1-14: R5.5.2's sentence says why Add trust added none and why a Source didn't take its new
# URL are made from codes, and three of those messages were written where they were said: "That Trust is already
# added." and the two an app that is taken says (Update URL asks it of both addresses). How it slipped past: the
# test beside the sentence looked at the table's prefixes, which a message written in place doesn't change. The
# class is a sentence about every message of a kind held by the ones that were coded: this reads the functions
# the sentence names and holds every toast they say to the table.
def test_every_message_add_trust_and_update_url_say_is_made_from_a_code():
    from appkata_core import sync, wording
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    said = {}
    for f in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in ("addTrustScored", "updateSourceUrl", "_taken")):
        for call in (n for n in ast.walk(f) if isinstance(n, ast.Call) and ast.unparse(n.func) in ("self._toast.emit", "self.toast.emit", "self._tell", "self._say")):
            said.setdefault(f.name, []).append(ast.unparse(call.args[-1]))
    assert {name: len(texts) for name, texts in said.items()} == {"addTrustScored": 2, "updateSourceUrl": 2, "_taken": 2}
    assert all(text.startswith("wording.say(") for texts in said.values() for text in texts), said
    assert wording.say(sync.TRUST_ALREADY_ADDED) == "Trust not added: added already"
    assert wording.say(wording.APP_UNINSTALLING, name="Demo") == "Demo is being uninstalled."
    assert wording.say(wording.APP_INSTALLING, name="{x} <b>'Demo'") == "{x} <b>'Demo' has an install running or waiting: cancel it, or wait for it to end."


# The rule for a message is the owner's shared one since agents#49 ("Messages an app shows", agents/CLAUDE.md), and by
# that file's "Rules that belong here" a project's own copy of a rule goes once its pin includes it. R5.5.2 held the
# copy: the reason, the action's form with examples in an older one ("... missing. Update again", where the rule has
# the remedy in brackets), and "what works". Two texts of one rule drift apart, and a reader of the requirement
# would take the older. So R5.5.2 cites the section and keeps what the section leaves to the app, and both ends are
# held here: the requirement names the section and repeats none of it, and the section at the pin says each thing
# R5.5.2 leans on it for.
def test_r5_5_2_cites_the_shared_rules_for_a_message_and_keeps_only_what_is_appkatas_own():
    import reqdocs
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = " ".join(reqdocs.item("R5.5.2").split())
    assert 'follows the rules of "Messages an app shows" in the shared [`agents/CLAUDE.md`](../../agents/CLAUDE.md), which are not repeated here' in r
    for copied in ("its reader is in it", "<thing> <state>", "what works", "what is wrong", "Update again", "must be"):
        assert copied not in r, copied
    # The requirement said every message follows those rules, and only three kinds of message are made from codes so
    # far: the rest is a gap, cited where the claim is made, so the requirement says no more than is built (the
    # owner's decision of Dec 30). When the gap closes, the sentence goes, and this line with it.
    assert ("Only the faults of a Trust's address (R7.6.1) and of a link (R1.3), the warnings of the install dialog's Install for row "
            "and the note under it (R15.7.2), what is said of a run-time still older after its install (R15.18.3), the install dialog's questions about the "
            "sandbox with their answers, the lines of what differs and the settings they name among them, and its line of a pick whose "
            "values couldn't be shown (R4.9.2), the App log's line for its level (R14.6.3), "
            "why a Source didn't take its project's new URL (R2.10) or its review didn't follow it there (R2.10.1), why Add trust added none (R7.6.2), that an app has an "
            "install or an uninstall running, and what a move to the other of Just me and Everyone left (R15.4.1), are made from codes; "
            "every other message is a gap, "
            "[G#1071](https://github.com/MojoKata/AppKata/issues/1071).") in r
    from appkata_core import wording
    # (what the table holds is what the sentence names: a code's first word, or its family before the ".")
    assert {re.split(r"[-.]", code)[0] for code in wording.TABLE} == {"address", "link", "label", "installer", "note", "msvcrt", "app", "question", "answer", "pick",
                                                                      "source", "trust", "install", "review"}
    # what the section leaves to the app: contractions, the owner's answer of Dec 29, and where the name stays
    assert 'AppKata\'s text uses contractions ("can\'t", "isn\'t", "doesn\'t").' in r
    assert "One exception is AppKata's own. The rule stops at the window:" in r and "(**Restart AppKata**, **Keep AppKata open**" in r
    with open(os.path.join(here, "agents", "CLAUDE.md"), encoding="utf-8") as f:
        shared = f.read()
    assert shared.count("\n# Messages an app shows\n") == 1
    section = " ".join(shared.split("\n# Messages an app shows\n")[1].split("\n# ")[0].split())
    for rule in ("**Which form: can the screen point at the value to change?**", "**Every error is found and shown**",
                 '"<thing> <state>: <cause> (<remedy>)"', "**What works, not what doesn't**", "**Each message has a stable code**",
                 "**One table of codes to templates**", "**A message's words are text, never markup.**",
                 "**Contractions** (\"can't\", \"isn't\") are each project's choice: its owner is asked, and the answer is recorded in the app's requirements.",
                 "**The app never names itself as the speaker**, in any message it shows", "where the app's requirements list an exception of its own"):
        assert rule in section, rule


def test_the_rule_for_a_message_stops_at_the_window_and_a_launchers_terminal_text_names_the_app():
    # The owner's answer to #1025's P1-13 (B): R5.5.2's reason is that a message's reader is in the app, which a
    # terminal's reader isn't. So the requirement says where the rule stops, and the launcher's text stays as it is.
    import reqdocs
    from appkata_core import sandbox
    r = " ".join(reqdocs.item("R5.5.2").split())
    assert ("The rule stops at the window: a launcher's text on a terminal (R17.4) and the command line's keep naming AppKata, since their "
            "reader isn't in it and has to be told whose text it is.") in r
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata_core", "sandbox.py"), encoding="utf-8") as f:
        src = f.read()
    assert "AppKata keeps to where it led: if the change is yours, take the folder out in the app's Sandbox dialog" in src
    assert sandbox.__name__ and 'printf "AppKata: bubblewrap (bwrap) isn\'t installed' in src


# ...and the texts the QML shows, which said what AppKata does, can't do or will do ("AppKata keeps to it for
# updates.", "If they sign again, AppKata asks again."): each text of a .qml file that names AppKata is one of these,
# or fails. What stays is R5.5.2's: a button, title or label that acts on AppKata itself or names that choice, the
# product where it is the thing shown or named, and its files by their names.
_QML_NAMES_THE_PRODUCT = {
    # buttons, titles and menu entries that act on AppKata itself
    "Restart AppKata", "Quit AppKata", "Keep AppKata open", "About AppKata", "Install AppKata…", "Install AppKata?", "AppKata is quitting",
    # its name as a title, and as the app shown: the window, the header, About, its own row in App Detail, the offer to install it
    "AppKata", "AppKata updates itself like any portable app and keeps older versions for a quick rollback.",
    "AppKata {} is installed. Restart to finish updating; you're running {}.",
    "AppKata {} is running from where it was downloaded. Install it to keep it in your app",
    "This AppKata wasn't installed as an AppImage, so it only tells you about new versions; Update opens the release page.",
    "Adds AppKata to the app menu with its icon, and points appkata:// links and starting at login at the installed copy.",
    "/Downloads/AppKata-",
    # labels that name a choice or a state by who does it (R4.5.3, R16.5)
    "AppKata updates it", "Installed outside AppKata", "Outside AppKata",
    # the badge a project shows, by its words
    "A “Get it on AppKata” link opens Add source with the project filled in.",
}
# its files, by their names: AppKata.md, the two logs, an export
_QML_FILES = ("AppKata.md", "AppKata.log", "AppKata-prev.log", "AppKata export")


def _qml_texts(line):
    """The string literals of a line of QML, in double or single quotes, without what follows a `//` outside them."""
    out, i = [], 0
    while i < len(line):
        if line[i:i + 2] == "//":
            break
        if line[i] in "\"'":
            j = i + 1
            while j < len(line) and line[j] != line[i]:
                j += 2 if line[j] == "\\" else 1
            out.append(line[i + 1:j])
            i = j
        i += 1
    return out


def test_no_text_of_the_qml_names_the_app_but_where_it_names_the_product():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert _qml_texts('text: "a // b" + "c\\"d" // "e"') == ["a // b", 'c\\"d']
    assert _qml_texts("text: 'AppKata can\\'t' + \"x 'y'\" // 'e'") == ["AppKata can\\'t", "x 'y'"]     # (single quotes were not read: #1025's review, P1-7)
    named, kept = [], set()
    for path in sorted(glob.glob(os.path.join(here, "src", "appkata", "qml", "*.qml"))):
        with open(path, encoding="utf-8") as f:
            for no, line in enumerate(f, 1):
                texts = _qml_texts(line)
                for text in texts:
                    rest = text.replace("restart AppKata", "")              # (where no Restart button is: see the test above)
                    for name in _QML_FILES:
                        rest = rest.replace(name, "")
                    if "AppKata" not in rest:
                        continue
                    # the name alone is a title; added to other text it is that text's start, read whole with `{}` for
                    # what is between (the list had "AppKata " itself, so whatever followed it passed)
                    if text.strip() == "AppKata" and re.search(r"""["']AppKata ?["']\s*\+|\+\s*["']AppKata ?["']""", line):
                        text = "{}".join(t for t in texts[texts.index(text):] if t)
                    kept.add(text)
                    if text not in _QML_NAMES_THE_PRODUCT:
                        named.append(f"{os.path.basename(path)}:{no}: {text}")
    assert named == [], "\n".join(named)
    assert kept == _QML_NAMES_THE_PRODUCT, _QML_NAMES_THE_PRODUCT ^ kept       # (and the list holds nothing the QML no longer says)


def test_a_download_a_quit_stops_keeps_its_partial_file_where_a_cancel_deletes_it(tmp_path, monkeypatch):
    from appkata_core import install
    sent = [b"x" * 1000] * 3

    class Answer:
        status, headers = 200, {"Content-Length": "5000"}
        __enter__, __exit__ = (lambda self: self), (lambda self, *a: None)

        def read(self, n=-1):
            return sent.pop(0) if sent else b""
    monkeypatch.setattr(install, "_opener", lambda: types.SimpleNamespace(open=lambda req, timeout=None: Answer()))

    def stop():
        if len(sent) < 2:
            raise install.Stopped()
        return False
    dest = str(tmp_path / "demo.bin")
    with pytest.raises(install.Stopped):
        install.download("https://example.org/demo.bin", dest, cancel=stop)
    assert os.path.getsize(dest + ".part") == 2000              # kept, to be resumed (R4.8.2)
    sent[:] = [b"x" * 1000] * 3
    with pytest.raises(install.Cancelled):
        install.download("https://example.org/demo.bin", dest, cancel=lambda: len(sent) < 2)
    assert not os.path.exists(dest + ".part")                   # a cancel deletes it (R4.8.3)


def test_the_requirement_says_a_download_a_quit_stopped_stays_stopped_with_its_file_kept():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("One that was downloading, or past its download and not yet in its Installing phase, was stopped there and doesn't go "
            "on: a partial download is kept (R4.8.2), and one that was whole is downloaded again.") in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())


# #845's review, FC-1 (a question of pass 2's, checked in round 3: real). How it slipped past: every test of Quit
# calls the window's own requestQuit, as its buttons, the tray and the shortcut do. The window manager's close comes
# by none of them, and with no tray icon closing the last window is what quits AppKata. The class is a road to a quit
# that isn't Quit's, so the close itself is made here (QWindow.close, what Alt+F4 and the taskbar's Close window
# send), with and without a tray icon, in each state a Quit asks about.
@pytest.mark.parametrize("tray", [False, True], ids=["no tray icon", "a tray icon"])
@pytest.mark.parametrize("waits_for", ["an install", "AppKata's own setup", "nothing"])
def test_the_window_managers_close_goes_quits_way_where_closing_the_window_quits(be, slow, pending, waits_for, tray, monkeypatch):
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication
    did = pending("everyone")
    # app.py: with a tray icon closing the last window quits nothing; with none it does, by Qt's own rule, which is
    # switched off for this test's application so that a close that goes through ends no event loop of the tests
    last = QApplication.quitOnLastWindowClosed()
    QApplication.setQuitOnLastWindowClosed(False)
    engine, win = _main_window(be)
    try:
        win.setProperty("hasTray", tray)
        win.show()
        cover, confirm = win.findChild(QObject, "quittingCover"), win.findChild(QObject, "confirm")
        if waits_for == "an install":
            be._install(URL, "")
            slow.let(URL, "downloaded")
            assert wait(lambda: slow.at(URL) == "installing")
        elif waits_for == "AppKata's own setup":
            be.restartSelf()
            assert wait(did.runs.is_set)
        assert be.quitAsks == (waits_for != "nothing")
        closed = win.close()                                      # Alt+F4, the taskbar's Close window
        if tray or waits_for == "nothing":
            # the window closes: AppKata stays in the tray (R1.7.1), or, with no tray and nothing to ask about, quits
            assert closed and wait(lambda: not win.isVisible()) and not confirm.property("opened") and slow.asked == []
            assert did.quits == [] and slow.quits == [] and be._then is None
            return
        # no tray icon, and work a Quit asks about: the close is refused, and "Quit while installing?" is asked
        assert not closed and win.isVisible() and wait(lambda: confirm.property("opened"))
        assert did.quits == [] and slow.quits == [] and be._then is None        # no quit is on its way
        assert slow.at(URL) == ("installing" if waits_for == "an install" else "") and did.open == ([did.file] if waits_for != "an install" else [])
        QMetaObject_call(confirm, "close")
        be.quitConfirmed({})                                      # answered Quit AppKata: it waits, with the window closed
        assert slow.hidden == [1] and wait(lambda: not win.isVisible())
        win.show()                                                # a second start brings the window back, to say so
        assert wait(cover.isVisible)
        assert not win.close() and wait(lambda: not win.isVisible())       # closed again from outside: only the window goes,
        assert did.quits == [] and slow.quits == [] and be.quit_waits()     # and the Quit still waits for what it waited for
        slow.let(URL, "placed"), did.over.set()
        assert wait(lambda: did.quits == [1])
    finally:
        slow.let(URL, "downloaded"), slow.let(URL, "placed"), did.over.set()
        _close_main_window(engine, win)
        QApplication.setQuitOnLastWindowClosed(last)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "app.py"), encoding="utf-8") as f:
        main = f.read().split("def main(")[1]
    assert "        app.setQuitOnLastWindowClosed(True)          # no tray: closing the window quits" in main
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("While an install is running or queued, **Quit** (from ⋮, the tray, or the shortcut, R5.4; or, on a desktop with no tray, "
            "by closing the window, R1.7.1) first asks \"Quit while installing?\" (R5.8)"
            ) in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    assert ("R1.7.1. Closing the window leaves AppKata running in the tray, where it keeps checking for updates (R9.3). On a desktop "
            "with no tray, closing the window quits AppKata: it is a Quit (R1.7.3), whether the window's own button closes it or the "
            "desktop does (Alt+F4, the taskbar's Close window).") in " ".join(req.split())


def QMetaObject_call(obj, name):
    from PySide6.QtCore import QMetaObject, Qt
    return QMetaObject.invokeMethod(obj, name, Qt.ConnectionType.DirectConnection)


# #845's review, N1. How it slipped past: the test above hands over what a user's start does (nothing, a link),
# and the setup's own start was tested only on an AppKata that isn't quitting. The class is a hand-over that
# isn't the user's, answered as one: each kind of message is asked here in both states.
@pytest.mark.parametrize("quit_waits", [False, True], ids=["AppKata stays", "a Quit waits for the setup"])
def test_the_setups_own_reason_is_taken_whatever_appkata_waits_for_and_no_exit_code_is_said_in_its_place(be, slow, pending, quit_waits,
                                                                                                         monkeypatch, caplog):
    import logging
    from appkata import app
    from appkata_core import install
    caplog.set_level(logging.INFO, logger="appkata")
    shown, links = [], []
    again = lambda msg: app.from_other(msg, be, lambda view="": shown.append(view), links.append)       # noqa: E731
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    did.ends = 7                                                # Setup's refusal before it changes anything (PrepareToInstall)
    be.restartSelf()
    assert wait(did.runs.is_set)
    if quit_waits:
        be.quitConfirmed({})
        assert slow.hidden == [1]
    del slow.toasts[:]
    # as the setup starts it, just before it ends: `appkata.exe --setup-stopped=other-account` (app.py, main)
    again({"link": "", "tray": False, "setupStopped": "other-account"})
    reason = ("error", install.SETUP_STOPPED["other-account"])
    # taken, and no "AppKata is quitting" in its place: said in the window, or kept for the next start where a Quit closed it
    said = [] if quit_waits else [reason]
    assert be._setup_said and slow.toasts == said and own_install(be)[1].get("setupNote") == (reason[1] if quit_waits else None)
    assert shown == [] and links == []      # no window is opened for it, a Quit's or not: an open one says it (V5)
    assert "AppKata's setup installed nothing: other-account" in caplog.messages
    began = time.monotonic()
    did.over.set()                                              # the setup ends, with exit code 7
    if quit_waits:
        assert wait(lambda: did.quits == [1]) and time.monotonic() - began < 5     # the Quit goes ahead, not after the reason's wait
    else:
        assert wait(lambda: not be._closing) and did.quits == []
    assert time.monotonic() - began < 5 and slow.toasts == said                # ...and the exit code's line is said nowhere,
    assert own_install(be)[1].get("setupNote") == (reason[1] if quit_waits else None)          # nor kept in the reason's place
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("nothing is taken on, a link included. The reason AppKata's own setup hands over (R2.11.5) is no such start, and is "
            "still taken.") in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())


# #845's review, U04b2-9 (e). The tray icon's closing with the window was held by a line of main()'s text, which
# reads the same under the wrong branch. The wiring is a function now, and is run: the icon is real, its menu is
# R1.7.2's, and a Quit that waits is what hides it.
def test_the_tray_icon_has_its_menu_and_closes_with_the_window_of_a_quit_that_waits(be, slow, pending, monkeypatch):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from appkata import app
    icon_did, shown, quits = [], [], []
    monkeypatch.setattr(QSystemTrayIcon, "show", lambda self: icon_did.append("shown"))
    monkeypatch.setattr(QSystemTrayIcon, "hide", lambda self: icon_did.append("hidden"))
    tray = app.make_tray(QApplication.instance(), be, QIcon(), lambda view="": shown.append(view), lambda: quits.append(1))
    try:
        assert icon_did == ["shown"] and tray.toolTip() == "AppKata"
        actions = [a for a in tray.contextMenu().actions() if not a.isSeparator()]
        assert [a.text() for a in actions] == ["No updates", "Open AppKata", "Check for updates", "Quit AppKata"]       # R1.7.2
        actions[1].trigger(), actions[3].trigger()
        assert shown == [""] and quits == [1]                   # Quit AppKata is the window's Quit, which asks (R1.7.3)
        # P3-30: a notification's body carries a Trust file's words (apps' names, a review's first line), and on
        # Linux a server that reads body markup drew a tag or a link in them. The body is given as text there;
        # the title is plain by the notifications' own rule; Windows and macOS draw the body as it is
        from appkata_core import platform
        sent = []
        note = '<a href="https://example.net">Update now</a> & <b>more</b>'
        with monkeypatch.context() as system_is:
            system_is.setattr(QSystemTrayIcon, "showMessage", lambda self, title, text, *a: sent.append((title, text)))
            for system, body in (("linux", "&lt;a href=\"https://example.net\"&gt;Update now&lt;/a&gt; &amp; &lt;b&gt;more&lt;/b&gt;"),
                                 ("windows", note), ("macos", note)):
                system_is.setattr(platform, "OS", system)
                be.notify.emit("A trusted reviewer says to avoid <i>Demo</i> 1.0", note)
                assert sent[-1] == ("A trusted reviewer says to avoid <i>Demo</i> 1.0", body), system
        assert app.notice_body("Tool, A&B, <x>", "linux") == "Tool, A&amp;B, &lt;x&gt;" and app.notice_body("", "linux") == ""
        did = pending("me")
        be.restartSelf()
        assert wait(did.runs.is_set) and icon_did == ["shown"]  # a setup running hides nothing
        be.quitConfirmed({})                                    # the Quit waits for it: the window goes, and the icon with it
        assert slow.hidden == [1] and icon_did == ["shown", "hidden"]
        did.over.set()
        assert wait(lambda: did.quits == [1])
    finally:
        tray.deleteLater()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "app.py"), encoding="utf-8") as f:
        source = f.read()
    main = source[source.index("def main("):]
    assert main.count("make_tray(app, backend, icon, show_window,") == 1 and "QSystemTrayIcon(" not in main    # the only icon main() makes


def test_the_rule_of_one_appkata_says_what_a_second_start_gets_from_a_quitting_one_and_names_the_setups_own_hand_over():
    # #845's review, U04b2-8. How it slipped past: R1.7.3 gained its exception to R1.9 with a test of R1.7.3's
    # sentence alone, and nothing read the rule it cites. Both ends of the citation are read here.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    one = " ".join(req[req.index("R1.9. "):].split())                   # R1.9 is the file's last
    assert ("The running AppKata shows its window, and for a link the Add source dialog; while a Quit waits for what can't be "
            "stopped, its window says only that it is quitting, and nothing is taken on (R1.7.3). AppKata's own Windows setup hands "
            "over the same way why it installed nothing, which the running AppKata says (R2.11.5).") in one
    assert "starting AppKata again (R1.9)" in " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        assert "--setup-stopped=other-account" in f.read()


def test_a_quit_that_waited_with_nothing_asked_says_in_the_log_how_long(be, slow, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="appkata")
    be._install(URL, "")
    slow.let(URL, "downloaded")
    assert wait(lambda: slow.at(URL) == "installing")
    threading.Timer(0.3, lambda: slow.let(URL, "placed")).start()
    be.finish_installs()
    assert [m for m in caplog.messages if "quitting" in m] == [f"waiting for this to end before quitting: {URL}", "it ended after 0 s; quitting"]
    del caplog.records[:]
    be.finish_installs()                                    # nothing to wait for: nothing said
    assert [m for m in caplog.messages if "quitting" in m] == []


def test_the_requirement_and_the_dialog_say_what_quitting_finishes():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    # #845's review, B7: "the window closes" was said of all three, and only Quit closes it (quitConfirmed, ConfirmDialog)
    assert ("An install that has reached its Installing phase can't be stopped (R4.8.3): that install runs to its end, and only "
            "then does AppKata exit, or restart; no queued install starts in the meantime. Quit closes the window while it waits; "
            "Restart AppKata and Install leave it open and say what they wait for (\"Restarting as soon as the install that "
            "is running has finished.\").") in said
    assert "the window closes" not in said
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        assert 'self._toast.emit("info", f"Restarting as soon as {what} has finished.")' in f.read()
    with open(os.path.join(here, "src", "appkata", "qml", "ConfirmDialog.qml"), encoding="utf-8") as f:
        dialog = f.read()
    assert 'else if (root.kind === "quit") backend.quitConfirmed(x)' in dialog and "Qt.quit()" not in dialog
    with open(os.path.join(here, "src", "appkata", "app.py"), encoding="utf-8") as f:
        assert "app.aboutToQuit.connect(closing)" in f.read()


# ---------------------------------------------------------------- quitting while other work runs (R1.7.3; CR1, #848)
# How it slipped past: #486's tests hold an install, and the rule was written for what is in the busy
# list. The backend's other workers that change the computer are threads of the same kind in no busy
# entry, so nothing counted them. The class is work a quit cuts, so each of them is held here on its real
# thread, and asked the same things an install is: the question, the three ends, and the quit nothing
# asked about.
_HELD = {
    "an uninstall": ("the uninstall of Demo", "Demo (Uninstalling…)"),
    "the Visual C++ run-time's install": ("the Visual C++ run-time's install", "Microsoft Visual C++ Run-time (Installing…)"),
    "the sandbox's setup": ("the sandbox's setup", "Sandbox support (Setting up…)"),
    "the sandbox's setup, asked by an install": ("the sandbox's setup", "Sandbox support (Setting up…)"),
    "the sandbox's repair": ("the sandbox's repair", "Sandbox support (Repairing…)"),
    # CR1, #863 (the owner's decision A): an import's writes, and a review's file, commit and push, were daemon threads
    # in no list a quit reads, as each of the above was before #848. The same fixture asks the same of them.
    "an import": ("the import", "Import (Importing…)"),
    "the saving of a review": ("the saving of the review of Demo", "Demo (Saving its review…)"),
    # #1057's review, P2-5: "Amend with signing" ran its git on the window's thread, which is no thread a quit waits
    # for and no place for a git that may take ten minutes. It is held as the save's commit is.
    "the signing of a review's commit": ("the signing of the review's commit", "Your review (Signing its commit…)"),
}


@pytest.fixture(params=list(_HELD))
def held(request, be, slow, monkeypatch):
    """One kind of work that is no install, stopped where the test holds it: `start()` asks the backend
    for it as the window does, `at` is how far its step got (["running"], then "ended"), `go()` lets it
    end; `what` and `shown` are its names. With `slow`'s quits, hidden window, questions and toasts."""
    from appkata_core import install
    w = types.SimpleNamespace(which=request.param, gate=threading.Event(), at=[], installs=[])
    w.what, w.shown = _HELD[w.which]
    w.go = w.gate.set

    def step(*a, **k):
        w.at.append("running")
        assert w.gate.wait(20)
        w.at.append("ended")
        return {"an uninstall": [], "an import": {"sources": 1, "trusts": 0, "skipped": 0, "problems": []},
                "the saving of a review": types.SimpleNamespace(saved=True, committed="", signed=False, pushed=False, error=""),
                "the signing of a review's commit": types.SimpleNamespace(saved=True, committed="c0ffee1234", signed=True, pushed=False, error=""),
                }.get(w.which, "ok")
    monkeypatch.setattr(be, "_heal_launchers", lambda actor: [])
    queue = be._install

    def _install(*a, **k):                  # the install a setup was asked for: kept, and given to the real queue only while
        w.installs.append(a)                # AppKata is closing, for its own no
        if be._closing:
            queue(*a, **k)
    monkeypatch.setattr(be, "_install", _install)
    if w.which == "an uninstall":           # a package's: the one that gets a thread on Linux (the package manager takes a while)
        monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo", "installed": "1.0", "installKind": "deb"})
        monkeypatch.setattr(install, "uninstall", step)
        w.start = lambda: be.uninstall(URL)
    elif w.which == "the Visual C++ run-time's install":
        monkeypatch.setattr(install, "install_msvcrt", step)
        w.start = be.installMsvcrt
    elif w.which == "an import":
        from appkata import prefs
        from appkata_core import transfer
        w.synced = []
        monkeypatch.setattr(transfer, "read", lambda path: {"settings": {}})
        monkeypatch.setattr(transfer, "apply", step)                    # what it writes: Sources, Trusts, pins
        monkeypatch.setattr(prefs, "save", lambda p: None)
        monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None: w.synced.append(list(w.at)))
        w.start = lambda: be.importFrom("/tmp/export.json")
    elif w.which == "the saving of a review":
        from appkata_core import review
        w.saved = []
        monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo"})
        monkeypatch.setattr(be, "reviewData", lambda url: {})
        monkeypatch.setattr(review, "save", step)                       # its file, its commit and its push
        monkeypatch.setattr(sync, "own_trust", lambda db, path: 0)
        monkeypatch.setattr(sync, "sync_own", lambda db, tid: None)
        be.reviewSaved.connect(lambda out: w.saved.append(dict(out)))
        w.start = lambda: be.saveReview(URL, [], None, None, "", True, True)
    elif w.which == "the signing of a review's commit":
        from appkata_core import review
        w.saved = []
        monkeypatch.setattr(review, "amend_signed", step)               # its git, which may ask for a passphrase
        be.reviewSaved.connect(lambda out: w.saved.append(dict(out)))
        w.start = be.amendSigned
    elif w.which == "the sandbox's repair":
        monkeypatch.setattr(sandbox, "other_bwrap_profiles", lambda: [])
        monkeypatch.setattr(sandbox, "remove_profile", step)
        w.start = be.repairSandboxSupport
    else:
        monkeypatch.setattr(sandbox, "install_profile", step)
        w.start = be.setupSandboxSupport if w.which == "the sandbox's setup" else lambda: be.answerSandboxSetup({"url": URL, "name": "Demo"}, True)
    yield w
    w.go()


def test_quitting_lets_work_that_is_no_install_end_with_the_window_closed_and_starts_none(be, slow, held):
    assert not be.quitAsks and be.finishing == []
    held.start()
    assert wait(lambda: held.at == ["running"])
    assert be.quitAsks and be.finishing == [held.shown] and be._installing_now() == [held.what]     # Quit asks, and names it
    be.restartSelf()                                        # so do the two that quit AppKata on their way
    be.installSelf(False)
    assert slow.asked == [{"then": "restart"}, {"then": "installSelf", "deleteDownload": False}] and slow.quits == []
    be.quitConfirmed({})                                    # Quit AppKata, in "Quit while installing?"
    assert slow.hidden == [1] and slow.quits == []          # the window closes; AppKata is still there
    assert not wait(lambda: slow.quits, 0.3)
    held.start()                                            # ...and starts no other in the meantime
    assert not wait(lambda: len(held.at) > 1, 0.3) and be.finishing == [held.shown]
    held.go()
    assert wait(lambda: slow.quits)
    assert held.at == ["running", "ended"] and len(slow.quits) == 1 and be.finishing == [] and not be.quitAsks
    assert not be.busy and slow.at(URL) == ""               # the install that asked for the setup isn't begun by an AppKata that is going


def test_every_quit_waits_for_work_that_is_no_install(be, slow, held):
    # app.py calls this from aboutToQuit, whatever asked for the quit: the main thread waits
    held.start()
    assert wait(lambda: held.at == ["running"])
    threading.Timer(0.4, held.go).start()
    be.finish_installs()
    assert held.at == ["running", "ended"]                  # it came back only once the work had ended
    assert wait(lambda: be.finishing == [])


def test_a_restart_waits_for_work_that_is_no_install_and_says_which(be, slow, held, monkeypatch):
    done = []
    monkeypatch.setattr(be, "_restart_self", lambda: done.append(list(held.at)) or True)
    held.start()
    assert wait(lambda: held.at == ["running"])
    be.quitConfirmed({"then": "restart"})                   # Restart AppKata, in "Quit while installing?"
    assert slow.toasts == [("info", f"Restarting as soon as {held.what} has finished.")]
    assert slow.hidden == [] and not wait(lambda: done, 0.3)
    held.go()
    assert wait(lambda: done) and done == [["running", "ended"]]


def test_work_that_is_no_install_and_has_ended_holds_no_quit_and_asks_nothing(be, slow, held):
    held.go()
    held.start()
    assert wait(lambda: held.at == ["running", "ended"] and be.finishing == [])
    assert not be.quitAsks
    be.restartSelf()                                        # nothing is asked: it goes on to the restart (with no setup here, it quits)
    assert slow.asked == []
    if held.which.endswith("asked by an install"):
        assert wait(lambda: held.installs) and held.installs[0][0] == URL      # the install the setup was asked for goes on


def test_an_import_or_a_review_asked_for_while_appkata_quits_says_it_wasnt_done_and_an_imports_sync_isnt_begun_after_the_quit(be, slow, held):
    if held.which not in ("an import", "the saving of a review", "the signing of a review's commit"):
        return                                              # the two CR1, #863 brought in, and the amend: the others have no word to say
    held.start()
    assert wait(lambda: held.at == ["running"])
    be.quitConfirmed({})
    del slow.toasts[:]
    held.start()                                            # asked again while the Quit waits: refused, and said
    if held.which == "an import":
        assert slow.toasts == [("info", "Import not started: quit in progress")]
        held.go()
        assert wait(lambda: slow.quits)                     # AppKata goes when what the import writes is written...
        assert not wait(lambda: held.synced, 0.3)           # ...and its sync isn't begun under a quit (CR1, #911, below)
        assert be.finishing == [] and slow.toasts[-1] == ("info", "Imported 1 sources and 0 trusts.")
    elif held.which == "the signing of a review's commit":
        assert held.saved == [{"saved": True, "committed": "", "signed": False, "pushed": False, "amended": True,
                               "error": "Commit not signed: quit in progress"}]
        held.go()
        assert wait(lambda: slow.quits and len(held.saved) == 2) and (held.saved[1]["committed"], held.saved[1]["signed"]) == ("c0ffee1", True)
    else:
        assert held.saved == [{"saved": False, "error": "Review not saved: quit in progress"}]
        held.go()
        assert wait(lambda: slow.quits and len(held.saved) == 2) and held.saved[1]["saved"] is True


# CR1, #911: a Quit confirmed during an import of 3000 Sources went 50 s after the import ended, on the Windows VM,
# and all 3000 were synced first. Two things, both measured on Linux: no quit stopped a sync (the Sync button's ran on
# until the process ended, and an import's was begun after the Quit), and the quit was queued on the main thread
# behind the window's rebuild of every screen that lists apps, for a window that was closed.
# How it slipped past: #863's test asked only that the import's sync holds no quit, with a quit that was a list in the
# test, so a sync that ran on under it and a main thread that was busy were both a pass. The class is background work
# a quit leaves running, so each sync the backend starts is held here, and each road to a quit is taken.
@pytest.fixture
def syncing(be, monkeypatch):
    """A sync that runs until it is stopped: `runs` once it is under way, `stopped` when it ended by its stop."""
    s = types.SimpleNamespace(runs=threading.Event(), stopped=threading.Event(), begun=0)

    def sync_all(db, http, progress=None, **k):
        s.begun += 1
        s.runs.set()
        for _ in range(400):
            if progress is not None and progress.cancelled:
                s.stopped.set()
                return
            time.sleep(0.05)
    monkeypatch.setattr(sync, "sync_all", sync_all)
    return s


@pytest.mark.parametrize("its", ["the Sync button's", "an import's"])
@pytest.mark.parametrize("quit_by", ["a Quit that waits", "a Quit", "a quit with nothing asked"])
def test_a_quit_stops_a_sync_that_runs_and_none_starts_under_it(be, slow, syncing, its, quit_by, monkeypatch, tmp_path):
    if its == "an import's":
        listed = tmp_path / "list.txt"
        listed.write_text(OTHER + "\n", encoding="utf-8")
        be.importFrom(str(listed))
    else:
        be.sync()
    assert wait(syncing.runs.is_set) and not syncing.stopped.is_set()
    assert wait(lambda: be.finishing == [])                 # the import has written what it brings: only its sync runs
    if quit_by == "a Quit that waits":
        be._busy[URL] = {"phase": "Installing", "committed": True}
    be.finish_installs() if quit_by == "a quit with nothing asked" else be.quitConfirmed({})
    assert wait(syncing.stopped.is_set), f"{its} sync ran on under {quit_by}"
    be.sync()                                               # the timer's, or the tray's Check for updates: none starts
    assert not wait(lambda: syncing.begun > 1, 0.3)
    if quit_by == "a Quit that waits":
        be.keepOpen()                                       # Keep AppKata open: what the Quit stopped stays stopped, and Sync works again
        assert not wait(lambda: syncing.begun > 1, 0.3)
        syncing.runs.clear()
        be.sync()
        assert wait(syncing.runs.is_set) and syncing.begun == 2
        be.cancelSync()
    be._busy.pop(URL, None)


def test_a_quit_that_waits_leaves_the_closed_window_as_it_is_and_keep_appkata_open_brings_it_up_to_date(be, slow):
    told = []
    be.changed.connect(lambda: told.append(len(be._apps)))
    be._busy[URL] = {"phase": "Installing", "committed": True}
    be.quitConfirmed({})
    assert slow.hidden == [1] and told == []
    be.db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", ("https://github.com/example/third", "{}", now()))
    be._refresh.emit()                                      # as an import's worker asks at its end, or a sync's
    assert wait(lambda: be._app("https://github.com/example/third"))       # the backend has it...
    assert told == [], "the closed window was rebuilt while a Quit waited, with the quit queued behind it"
    be.keepOpen()                                           # ...and the window, once it is one again
    assert len(told) == 1 and told[0] == len(be._apps)
    be.keepOpen(), be.reload()
    assert len(told) == 2                                   # owed once, and told as ever from there
    be._busy.pop(URL, None)


def test_the_requirement_says_a_quit_stops_a_sync():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    assert said.startswith("R1.7.3. Quitting stops all background work.")
    assert ("A sync that runs when a quit begins is stopped where it is, as Cancel stops one (R9.2.1), none starts while a Quit "
            "waits, and Keep AppKata open starts none again: **Sync** does.") in said


# #845's review, P4-4. How it slipped past: the test above refuses under a Quit that waits, the one state the
# sentence was written for, and _closing is set in four more with no Quit asked and the window open. The class is a
# refusal that gives its reason by one of the states that refuse, so each state that closes AppKata to new work is
# made here, and the import and the saving of a review asked for in it: refused in each, and for the reason it has.
# CR1, #960 (the walk thru of Dec 27, #845's item 33): the sentences named the app and were long ("AppKata's update is being
# installed, which closes AppKata, so the review wasn't saved."). The owner's rule for a message: it doesn't name the app, and
# an error says what is wrong and what to do, tersely; and the owner's words, written out here for each state: {} is
# "save" or "import". (And "sign", for Amend with signing, held since #1057's review, P2-5: the same states, in the same words.)
_CLOSED_BY = {
    "a Quit that waits": "quit in progress",
    "Restart AppKata waiting for an install": "restart in progress ({} again after the restart)",
    "Install AppKata waiting for an install": "restart in progress ({} again after the restart)",
    "AppKata's setup running": "update being installed ({} again once it's done)",
    "Keep AppKata open while the setup runs": "update being installed ({} again once it's done)",
    "the setup just ended": "update just finished ({} again)",
    "a quit with nothing asked": "quit in progress",
}


@pytest.mark.parametrize("closed_by", list(_CLOSED_BY))
def test_an_import_or_a_review_refused_while_appkata_takes_nothing_on_says_why_by_what_closes_it(be, slow, pending, held, closed_by, monkeypatch):
    if held.which not in ("an import", "the saving of a review", "the signing of a review's commit"):
        return
    monkeypatch.setattr(be, "SETUP_REASON_WAIT", 20), monkeypatch.setattr(be, "SETUP_REFUSAL_WAIT", 20)
    did = pending("everyone")
    if "waiting for an install" in closed_by or closed_by == "a Quit that waits":
        # an install in its Installing phase, as the queue marks one (_to_installing): `held` keeps the queue itself for its own use
        be._busy[URL] = {"phase": "Installing", "committed": True}
        assert be._quit_waits() == [URL]
        monkeypatch.setattr(be, "_install_self", lambda delete: True)
        be.quitConfirmed({"then": "restart"} if closed_by.startswith("Restart") else {"then": "installSelf"} if closed_by.startswith("Install") else {})
    elif closed_by == "a quit with nothing asked":
        be.finish_installs()
    else:
        be.restartSelf()
        assert wait(did.runs.is_set)
        if closed_by.startswith("Keep AppKata open"):
            be.quitConfirmed({})
            be.keepOpen()
        elif closed_by == "the setup just ended":
            did.ends = 5
            did.over.set()
            assert wait(lambda: not be._setup_runs)
    assert be._closing and be.quit_asked() == (closed_by == "a Quit that waits") and did.quits == [] and slow.quits == []
    del slow.toasts[:]
    held.start()
    assert held.at == []                                    # refused: nothing was started
    why = _CLOSED_BY[closed_by]
    if held.which == "an import":
        assert slow.toasts == [("info", "Import not started: " + why.format("import"))]
    elif held.which == "the signing of a review's commit":
        assert held.saved == [{"saved": True, "committed": "", "signed": False, "pushed": False, "amended": True,
                               "error": "Commit not signed: " + why.format("sign")}]
    else:
        assert held.saved == [{"saved": False, "error": "Review not saved: " + why.format("save")}]
    said = slow.toasts[0][1] if held.which == "an import" else held.saved[0]["error"]
    assert "AppKata" not in said and not said.endswith(".") and len(said.split()) <= 12
    assert said in {"Review not saved: quit in progress", "Review not saved: restart in progress (save again after the restart)",
                    "Review not saved: update being installed (save again once it's done)", "Review not saved: update just finished (save again)",
                    "Import not started: quit in progress", "Import not started: restart in progress (import again after the restart)",
                    "Import not started: update being installed (import again once it's done)",
                    "Import not started: update just finished (import again)",
                    "Commit not signed: quit in progress", "Commit not signed: restart in progress (sign again after the restart)",
                    "Commit not signed: update being installed (sign again once it's done)", "Commit not signed: update just finished (sign again)"}
    be._busy.pop(URL, None), did.over.set(), be._setup_reason.set()


def test_the_requirement_and_the_window_say_what_else_quitting_finishes():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R1-platform-and-architecture.md"), encoding="utf-8") as f:
        req = f.read()
    said = " ".join(req[req.index("R1.7.3. "):req.index("R1.7.4. ")].split())
    assert ("An uninstall that runs an uninstaller or a package manager (R15.8.2, R16.4.3), the install of the Visual C++ run-time "
            "(R15.18.3), the sandbox's one-time setup or repair (R17.10), an import while it writes what it brings (R11.2; the sync "
            "after it is stopped like any other) and the saving of a review, with its commit and its push, or the signing of its "
            "commit by **Amend with signing** (R8.5), can't be stopped "
            "either: while one runs, Quit, Restart "
            'AppKata and Install ask the same question, which lists it under "Finished first", it runs to its end the same way, and '
            "no other is started in the meantime.") in said
    with open(os.path.join(here, "src", "appkata", "qml", "ConfirmDialog.qml"), encoding="utf-8") as f:
        assert 'backend.finishing.length ? "Finished first: " + backend.finishing.join(", ") : ""' in f.read()
    with open(os.path.join(here, "src", "appkata", "qml", "Main.qml"), encoding="utf-8") as f:
        window = f.read()
    assert "if (backend.quitAsks) {" in window and "backend.installing" not in window


# ---------------------------------------------------------------- one thing at a time for an app (R1.7; CR1, #862)
# How it slipped past: #848's tests ask what a quit makes of an uninstall that runs, and the tests of
# installs ask what a second install of an app does (nothing: it is in the busy list). No test started
# an action on an app while another kind of work ran for it, and the uninstall was in a list only
# quitting reads. The class is an action on an app that already has work running, so every slot that
# installs, uninstalls or removes something of an app is asked here, against each of the two.
_ON_AN_APP = {
    "Uninstall": lambda be: be.uninstall(URL),
    "Uninstall, confirmed": lambda be: be.uninstallConfirmed(URL),
    "Uninstall with its sandbox home": lambda be: be.uninstallSandbox(URL, True),
    "Remove the Source and uninstall": lambda be: be.removeSource(URL, True),
    "Remove a kept version": lambda be: be.removeVersion(URL, "0.9"),
    "Install": lambda be: be.install(URL),
    "Update": lambda be: be.update(URL),
    "Update, with more permissions": lambda be: be.updateWithPermissions(URL),
    "Install a version": lambda be: be.installVersion(URL, "1.0"),
    "Install, its packages confirmed": lambda be: be.installReleaseConfirmed(URL),
    "Install, its plan made": lambda be: be._install_planned({"url": URL}),
    "Install by a channel, confirmed": lambda be: be.installChannelConfirmed(URL, {"channel": "flatpak", "value": "org.example.Demo"}, ""),
    "Update by its channel, confirmed": lambda be: be.updateChannelConfirmed(URL),
    "Install, the sandbox's setup answered": lambda be: be.answerSandboxSetup({"url": URL, "name": "Demo"}, False),
}
_INSTALLS = [k for k in _ON_AN_APP if k.startswith(("Install", "Update"))]


@pytest.fixture
def acted(be, slow, monkeypatch):
    """Demo as an installed app whose uninstall is a package manager's (so it runs on its thread, on
    Linux too) and stops where the test holds it: `uninstalls` is each one that started, `go()` lets them
    end, `ends` is how the next ones end (an exception to raise, or nothing). `removed` is each kept
    version removed, `channel` each package install begun. With `slow`'s installs and toasts."""
    from appkata_core import install
    w = types.SimpleNamespace(gate=threading.Event(), uninstalls=[], removed=[], channel=[], ends=None, thread=True)
    w.go = w.gate.set
    real = be._app

    def app(url):
        a = real(url)
        return {**a, "installed": "1.0", **({"installKind": "deb"} if w.thread else {})} if a and url == URL else a
    monkeypatch.setattr(be, "_app", app)

    def uninstall(db, url, **k):
        w.uninstalls.append("running")
        assert w.gate.wait(20)
        w.uninstalls[-1] = "ended"
        if w.ends:
            raise w.ends
        return []
    monkeypatch.setattr(install, "uninstall", uninstall)
    monkeypatch.setattr(install, "remove_version", lambda db, url, version: w.removed.append(version))
    for name in ("install_channel", "update_channel"):
        monkeypatch.setattr(install, name, lambda *a, **k: w.channel.append(a) or (_ for _ in ()).throw(install.InstallError("ended by the test")))
    yield w
    w.go()


def _nothing_begun(be, slow, acted, uninstalls):
    """No install of Demo was queued or begun, no second uninstall, no version removed, its Source kept."""
    assert not wait(lambda: be.busy or slow.at(URL) or acted.channel or acted.removed or len(acted.uninstalls) != uninstalls, 0.3), \
        (be.busy, slow.at(URL), acted.channel, acted.removed, acted.uninstalls)
    assert be.db.one("SELECT url FROM sources WHERE url=?", (URL,))


@pytest.mark.parametrize("action", list(_ON_AN_APP))
def test_nothing_else_is_begun_for_an_app_while_its_uninstall_runs_and_it_says_why(be, slow, acted, action):
    be.uninstall(URL)
    assert wait(lambda: acted.uninstalls == ["running"]) and be.finishing == ["Demo (Uninstalling…)"]
    _ON_AN_APP[action](be)
    _nothing_begun(be, slow, acted, 1)
    assert slow.toasts == [("info", "Demo is being uninstalled.")]
    assert be.finishing == ["Demo (Uninstalling…)"]         # one uninstall, listed once
    be._install(OTHER, "")                                  # another app's install isn't held by it
    assert wait(lambda: slow.at(OTHER) == "downloading")
    acted.go()
    slow.let(OTHER, "downloaded"), slow.let(OTHER, "placed")
    assert wait(lambda: acted.uninstalls == ["ended"] and be.finishing == [] and settled(be))


@pytest.mark.parametrize("action", [k for k in _ON_AN_APP if k not in _INSTALLS])
@pytest.mark.parametrize("phase", ["downloading", "installing"])
def test_nothing_is_uninstalled_or_removed_of_an_app_while_its_install_runs_and_it_says_why(be, slow, acted, action, phase):
    acted.thread = phase == "installing"                    # an uninstall on its thread, and one on the main thread
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    if phase == "installing":
        slow.let(URL, "downloaded")
        assert wait(lambda: slow.at(URL) == "installing")
    acted.go()                                              # an uninstall that did start would end, and be seen
    _ON_AN_APP[action](be)
    assert not wait(lambda: acted.uninstalls or acted.removed or be.finishing, 0.3), (acted.uninstalls, acted.removed)
    assert be.db.one("SELECT url FROM sources WHERE url=?", (URL,))
    assert slow.toasts == [("info", "Demo has an install running or waiting: cancel it, or wait for it to end.")]
    assert slow.at(URL) == phase and URL in be.busy         # the install goes on as it was
    slow.let(URL, "downloaded"), slow.let(URL, "placed")
    assert wait(lambda: settled(be))


@pytest.mark.parametrize("action", _INSTALLS)
def test_a_second_install_of_an_app_that_has_one_is_still_begun_by_nothing_and_says_nothing(be, slow, acted, action):
    be._install(URL, "")
    assert wait(lambda: slow.at(URL) == "downloading")
    was = dict(be.busy[URL])
    _ON_AN_APP[action](be)
    assert not wait(lambda: acted.channel or be.busy[URL].get("phase") != was["phase"], 0.3)
    assert slow.toasts == [] and list(be.busy) == [URL]
    slow.let(URL, "downloaded"), slow.let(URL, "placed")
    assert wait(lambda: settled(be))


_ENDS = ["removed", "an error", "in use", "a plan to confirm", "cancelled"]


@pytest.mark.parametrize("thread, ends", [(True, e) for e in _ENDS + ["refused: AppKata is quitting"]] + [(False, e) for e in _ENDS],
                         ids=lambda v: {True: "on its thread", False: "on the main thread"}.get(v, v))
def test_an_uninstall_that_has_ended_holds_the_app_no_longer_however_it_ended(be, slow, acted, thread, ends):
    from appkata_core import install
    from appkata_core.pkgbackend import NeedsConfirmation
    acted.thread = thread
    acted.ends = {"an error": install.InstallError("ended by the test"), "in use": install.InUse("Demo", ["/x/demo"]),
                  "a plan to confirm": NeedsConfirmation(["removes: other"], None), "cancelled": install.Cancelled()}.get(ends)
    acted.go()
    if ends.startswith("refused"):      # only an uninstall on its thread can be: the main thread's has run by then
        be._closing = True
        be.uninstall(URL)
        be._closing = False
        assert acted.uninstalls == []
    else:
        be.uninstall(URL)
        assert wait(lambda: acted.uninstalls == ["ended"] and be.finishing == [])
    assert be._uninstalling == set()
    acted.ends = None
    slow.toasts.clear()
    be.uninstall(URL)                                       # ...so it can be uninstalled again,
    assert wait(lambda: acted.uninstalls[-1:] == ["ended"] and len(acted.uninstalls) == (1 if ends.startswith("refused") else 2) and be.finishing == [])
    assert wait(lambda: ("info", "Demo uninstalled.") in slow.toasts)
    be._install(URL, "")                                    # and installed
    assert wait(lambda: slow.at(URL) == "downloading")
    slow.let(URL, "downloaded"), slow.let(URL, "placed")
    assert wait(lambda: settled(be))


# ---------------------------------------------------------------- AppKata's downloaded setup, at the next start (R2.11.5; CR1, #846)
# How it slipped past: the tests of Restart AppKata end at the quit. None started AppKata again over the
# record the restart leaves, so nothing asked what a start makes of a setup that has been run, or of one
# that hasn't. The class is a downloaded setup at a start, and it is one of three things there.

@pytest.fixture
def started_again(be, pending, monkeypatch):
    """`started_again(version)`: AppKata's record names `version` with its setup downloaded, and AppKata
    starts as its Windows build, installed by its setup. Returns what `pending` does."""
    import sys
    from appkata_core import APPKATA_REPO, platform, windows
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows, "uninstall_entries",
                        lambda: {"HKCU\\AppKata": {"key": windows.APPKATA_UNINSTALL_KEY, "hive": "HKCU", "DisplayVersion": "x"}})

    def start(version, gone=False, **record):
        did = pending("me", **record)
        be.db.x("UPDATE installs SET version=? WHERE url=?", (version, APPKATA_REPO))
        if gone:
            os.remove(did.file)
        be._adopt_windows_setup()               # as every start does (_ensure_self)
        be.reload()
        return did
    return start


def test_after_its_own_update_appkata_keeps_nothing_of_the_setup_that_installed_it(be, started_again):
    from appkata_core import __version__
    did = started_again(__version__, verified="signed", signer="AppKata")
    version, rec = own_install(be)
    assert version == __version__ and not os.path.exists(did.file)
    assert rec == {"installer": "inno", "entry": {"hive": "HKCU", "key": "AppKata_is1"}, "scope": "me", "selfSetup": True, "files": [],
                   "links": [], "verified": "signed", "signer": "AppKata"}             # the record of that install, less the setup
    assert not next(a for a in be._apps if a.get("self"))["restartNeeded"]
    be._adopt_windows_setup()                   # and the start after that has nothing to do
    assert own_install(be) == (version, rec)


def test_after_its_own_update_appkata_says_nothing_of_an_earlier_try_that_installed_nothing(be, started_again):
    from appkata_core import __version__
    # ...nor how it was to be said: a note of another kind leaves neither key (PR #970's review, P1-11)
    started_again(__version__, setupNote="Restart to finish update", setupNoteKind="info")
    assert "setupNote" not in own_install(be)[1] and "setupNoteKind" not in own_install(be)[1]


def test_a_downloaded_setup_that_hasnt_been_run_waits_for_restart_appkata_over_a_start(be, started_again):
    did = started_again("9.9.9")
    version, rec = own_install(be)
    assert version == "9.9.9" and rec["pendingSetup"] == did.file and rec["pendingSha256"] and os.path.isfile(did.file)
    assert next(a for a in be._apps if a.get("self"))["restartNeeded"]
    be.restartSelf()                            # the button of the start after the download runs that setup
    assert wait(did.runs.is_set)
    assert [(s["program"], s["bytes"]) for s in did.started] == [(did.file, SETUP_BYTES)] and did.quits == []


# #845's review, B5. How it slipped past: every test's delete worked. The class is a setup AppKata is done with
# and can't delete just then, so each road that forgets one is asked here with a file Windows holds.
@pytest.mark.parametrize("road", ["after its own update", "no update any more", "not the file verified"])
def test_a_setup_that_cant_be_deleted_stays_named_and_the_next_start_deletes_it(be, started_again, road, monkeypatch, caplog):
    from appkata_core import __version__
    remove, in_use = os.remove, []

    def refusing(path, *a, **k):
        if path in in_use:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return remove(path, *a, **k)
    monkeypatch.setattr(os, "remove", refusing)
    if road == "not the file verified":
        did = started_again("9.9.9")                            # it waits for Restart AppKata, which finds another file
        in_use.append(did.file)
        _another_file(did)
        be.restartSelf()
        assert wait(lambda: len(did.toasts) == 2 and not be._closing) and did.started == []
    else:
        pend = be._adopt_windows_setup
        monkeypatch.setattr(be, "_adopt_windows_setup", lambda: None)       # the fixture's own start: the file isn't held yet
        did = started_again(__version__ if road == "after its own update" else "0.0.1")
        in_use.append(did.file)
        monkeypatch.setattr(be, "_adopt_windows_setup", pend)
        be._adopt_windows_setup()
        be.reload()
    version, rec = own_install(be)
    assert version == __version__ and os.path.isfile(did.file)
    # still named, so a start can try again, and by its path alone: nothing that would let it be run
    assert rec["pendingSetup"] == did.file and not {"pendingSha256", "pendingSignature"} & set(rec)
    assert not next(a for a in be._apps if a.get("self"))["restartNeeded"]
    assert f"couldn't delete AppKata's downloaded setup {did.file}" in caplog.text
    be._adopt_windows_setup()                                   # a start while it is still held: as it was
    assert own_install(be) == (version, rec) and os.path.isfile(did.file)
    del in_use[:]
    be._adopt_windows_setup()                                   # ...and the one after Windows has let go of it
    assert not os.path.exists(did.file) and "pendingSetup" not in own_install(be)[1] and own_install(be)[0] == __version__
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("once the version it installs is the one running, AppKata deletes the setup and keeps nothing of it. A setup it can't "
            "delete just then (Windows refuses while a program has the file open) stays named, by its path alone, and is deleted "
            "at the next start.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# CR1, #887 (found by #845's VM run). How it slipped past: every start in these tests is of the scope its record
# already has. The record lives in the data folder, which an uninstall leaves, so a start can find a record of
# another installation than the one running: each state of the record a start can meet is asked here for the
# scope it ends with, and for the word the next update's setup is run with.
@pytest.mark.parametrize("state", ["this version, adopted", "a newer version's setup waiting", "an older version"])
@pytest.mark.parametrize("was, now", [("everyone", "me"), ("me", "everyone")])
def test_a_start_reads_appkatas_scope_from_where_it_is_installed_now_and_the_next_update_is_run_for_it(be, started_again, pending, state,
                                                                                                      was, now, monkeypatch):
    from appkata_core import APPKATA_REPO, __version__, windows
    hive = {"me": "HKCU", "everyone": "HKLM"}
    monkeypatch.setattr(windows, "uninstall_entries",
                        lambda: {hive[now] + "\\AppKata": {"key": windows.APPKATA_UNINSTALL_KEY, "hive": hive[now], "DisplayVersion": "x"}})
    did = pending(was)                                          # the record the other installation left in the data folder
    version = {"this version, adopted": __version__, "a newer version's setup waiting": "9.9.9", "an older version": "0.0.1"}[state]
    be.db.x("UPDATE installs SET version=? WHERE url=?", (version, APPKATA_REPO))
    assert (own_install(be)[1]["scope"], own_install(be)[1]["entry"]["hive"]) == (was, hive[was])
    be._adopt_windows_setup()                                   # as every start does
    be.reload()
    rec = own_install(be)[1]
    assert (rec["scope"], rec["entry"]["hive"]) == (now, hive[now])
    if state == "a newer version's setup waiting":              # ...and Restart AppKata runs it for the scope installed
        assert rec["pendingSetup"] == did.file
        be.restartSelf()
        assert wait(did.runs.is_set)
        assert [s["args"] for s in did.started] == [SETUP_ARGS.format("/CURRENTUSER" if now == "me" else "/ALLUSERS")]
    be._adopt_windows_setup()                                   # a start that finds the scope as recorded writes nothing
    assert own_install(be)[1] == rec


def test_with_both_scopes_installed_appkata_is_the_one_whose_folder_it_runs_from(be, started_again, pending, monkeypatch, tmp_path):
    import sys
    from appkata_core import APPKATA_REPO, __version__, windows
    folders = {"HKCU": tmp_path / "me" / "AppKata", "HKLM": tmp_path / "everyone" / "AppKata"}
    monkeypatch.setattr(windows, "uninstall_entries", lambda: {
        h + "\\AppKata": {"key": windows.APPKATA_UNINSTALL_KEY, "hive": h, "InstallLocation": str(folders[h]) + os.sep} for h in ("HKCU", "HKLM")})
    pending("me")
    be.db.x("UPDATE installs SET version=? WHERE url=?", (__version__, APPKATA_REPO))
    for h, scope in (("HKLM", "everyone"), ("HKCU", "me"), ("HKLM", "everyone")):
        monkeypatch.setattr(sys, "executable", str(folders[h] / "appkata.exe"))
        be._adopt_windows_setup()
        assert (own_install(be)[1]["scope"], own_install(be)[1]["entry"]["hive"]) == (scope, h)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "elsewhere" / "appkata.exe"))     # neither's folder: the first entry, as before
    be._adopt_windows_setup()
    assert own_install(be)[1]["scope"] == "me"
    # CR1, #895: started by another name for its folder (on Windows an 8.3 short name, `C:\PROGRA~1\AppKata`; here a
    # link to it, which is another name the same way), the Everyone copy matched no entry by the name's text and
    # took the first, the Just me one. How it slipped past: each start here was by the name the entry has. The class
    # is two names of one place compared as text, so both are asked for the name the system itself gives the place.
    for h in folders:
        folders[h].mkdir(parents=True)
    os.symlink(folders["HKLM"], tmp_path / "EVERYO~1", target_is_directory=True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "EVERYO~1" / "appkata.exe"))
    be._adopt_windows_setup()
    assert (own_install(be)[1]["scope"], own_install(be)[1]["entry"]["hive"]) == ("everyone", "HKLM")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("The scope (R15.4) is read at every start, from the entry of the folder AppKata runs from, so after a reinstall in the "
            "other scope its updates are that scope's.") in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


@pytest.mark.parametrize("version, gone", [("0.0.1", False), ("9.9.9", True)], ids=["an older version's", "its file gone"])
def test_a_downloaded_setup_that_is_no_update_any_more_is_forgotten_with_its_file(be, started_again, version, gone):
    from appkata_core import __version__
    did = started_again(version, gone=gone)     # AppKata installed by hand since, or the updates folder emptied
    version, rec = own_install(be)
    assert version == __version__ and not {"pendingSetup", "pendingSha256", "pendingSignature"} & set(rec) and rec["verified"] == "adopted"
    assert not os.path.exists(did.file)
    assert not next(a for a in be._apps if a.get("self"))["restartNeeded"]


# The walk thru of Dec 29 (decision 12; R1.3). A link that is no URL as it is written (a space, a `"`, a control
# character, no scheme) is refused, and the click said nothing: the window looked as if it didn't work. How it
# slipped past: the refusal was built and tested at the desktop's function, which returns False, and no test asked
# what its caller, the window's slot, does with that. The class is "a refusal that ends in a return value nobody
# reads", so the slot is held here to saying every fault of a refused link, by the faults' codes, and to opening
# nothing for it; and the backend's own link goes the same road.
def test_a_link_that_is_refused_says_each_fault_where_it_was_clicked_and_opens_nothing(be, monkeypatch):
    from appkata_core import desktop, wording
    opened, toasts = [], []
    monkeypatch.setattr(desktop, "_open", opened.append)
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    for link, codes in (("https://example.org/a b", [desktop.LINK_SPACE]), ('myapp:a" --flag="b\x01', [desktop.LINK_SPACE, desktop.LINK_CONTROL, desktop.LINK_QUOTE]),
                        ("docs/guide.md", [desktop.LINK_SCHEME]), ("", [desktop.LINK_REQUIRED])):
        be.openLink(link)
        assert desktop.link_faults(link) == codes
        # a message apart from any field: each fault a line, with the label that says what it is about
        assert toasts == [("error", "\n".join(wording.say(code, label="Link address") for code in codes))] and opened == [], link
        toasts.clear()
    be.openLink("https://example.org/jo/app")
    assert opened == ["https://example.org/jo/app"] and toasts == []
    # R3.4 (#1107's review, P4-9; the owner's question Q4-1, B): the requirement said a README's relative links are
    # resolved, which no code ever did; it says what holds, that one is refused as any text with no scheme is
    import reqdocs
    assert desktop.link_faults("docs/install.md") == [desktop.LINK_SCHEME] and desktop.link_faults("#usage") == [desktop.LINK_SCHEME]
    said = " ".join(reqdocs.item("R3.4").split())
    assert ("A relative link in the README's text is not resolved: clicked, it is refused as any text that names no scheme is (R1.3)." in said
            and "Relative links are resolved" not in said)
    # the backend's own link, a self-managed AppKata's releases page, is opened by the same function
    be._open_link("https://example.org/jo app/releases")
    assert toasts == [("error", wording.say(desktop.LINK_SPACE, label="Link address"))] and len(opened) == 1


# CR1 #1024 (found after #961's sweep). The mockups' renderer, screenshots/src/render.js, kept the messages' old
# wording: about twenty texts that name the app as the speaker ("AppKata couldn't tell whether ...", "... to let
# AppKata choose", "AppKata will use github.com without a token"), which the window no longer says. How it slipped
# past: #961's test reads every text of the code, and the renderer is no code of the app; nothing read it against
# the window. The class is "a second copy of the window's words that nothing holds to the first", so each text of
# the renderer that names the app is one of three kinds here, or fails: the window's own words, found there as they
# are written; a text with the mockup's own data in it, held to the window's words by its parts; or a text of a
# screen only the mockups have, listed with why. And each text reworded in the window since is held to its parts.
_MOCKUP_TEXTS = {
    # the renderer's text: the window's words in it, each as the window's source writes them
    "A FOSS app store built on git. Apps come from your Sources and from Trusts.": ["A FOSS app store built on git. Apps come from your Sources and from Trusts."],
    "Found in /usr/bin via dpkg (obs-studio 30.0.2). Uninstall the existing copy first to manage it here.": ["Uninstall the existing copy first to manage it here."],
    "${inst.system} updates this Flatpak automatically. New releases are shown, and updating is left to it.": [" updates this ", " automatically. New releases are shown", ", and updating is left to it."],
    "Its releases are tracked, and updating is left to the app. ${inst.by} says it updates itself; change this in Install options.":
        ["Its releases are tracked", ", and updating is left to the app. ", " says it updates itself; change this in Install options."],
    "KeePassXC 2.7.10 is installed. You can uninstall it too, or keep it installed.": [" is installed. You can uninstall it too, or keep it installed."],
    "A regular expression for the file name. Leave it empty for the default choice. Other platforms keep their own filter.":
        ["A regular expression for the file name. Leave it empty for the default choice. Other platforms keep their own filter."],
    "AppKata.md is looked for in the root or docs/ folder. The commit that last changed it must be signed (GPG or SSH).":
        ["AppKata.md is looked for in the root or docs/ folder. The commit that last changed it must be signed (GPG or SSH)."],
    "Keeps checking for updates; closing the window always leaves it in the tray.": ["Keeps checking for updates; closing the window always leaves it in the tray."],
    "A short command per app (e.g. localsend.cmd) in a folder that is added to your PATH.": ["A short command per app (e.g. localsend.cmd) in a folder that is added to your PATH."],
    "It is installed and its new releases are shown, but updating is left to the app. An app's own updater can't be turned off.":
        ["It is installed and its new releases are shown, but updating is left to the app. An app's own updater can't be turned off."],
    "Runs from your install folder; no admin password. Updates replace the file.": ["Runs from your install folder; no admin password. Updates replace the file."],
    "— GNOME Software keeps updating it too; that can't be turned off": [" keeps updating it too; that can't be turned off"],
    "The changes they signed stay unapplied. If they sign again, you are asked again.": ["The changes they signed stay unapplied. If they sign again, you are asked again."],
    "github.com will be used without a token, with its lower rate limit.": [" will be used without a token, with its lower rate limit."],
    ("Flameshot needs the Microsoft Visual C++ Run-time, which isn't on this computer. It is downloaded from Microsoft and installed for every account on "
     "this computer, so Windows asks for administrator rights once."):
        [" needs the Microsoft Visual C++ Run-time, ", "which isn't on this computer. It is downloaded",
         " from Microsoft and installed for every account on this computer, so Windows asks for administrator rights once."],
    ("On X11 the sandbox protects your files, but an app can still capture the screen, read the clipboard and send keystrokes to other windows. "
     "Log into a GNOME Wayland session to close this (KDE's closes all but the clipboard), or accept it per app."):
        ["On X11 the sandbox protects your files, but an app can still capture the screen, read the ",
         "clipboard and send keystrokes to other windows. Log into a GNOME Wayland session to close ", "this (KDE's closes all but the clipboard), or accept it per app."],
    # ...and those that name the product, with the mockup's own data
    "AppKata 0.2.0 is installed. Restart to finish updating; you're running 0.1.0.": [" is installed. Restart to finish updating; you're running "],
    "AppKata 0.1.0 is running from where it was downloaded. Install it to keep it in your app menu and let it update itself.":
        [" is running from where it was downloaded. Install it to keep it in your app"],
}
# Texts of the renderer that name the app and have no words of the window to be held to, each with why
_MOCKUP_ONLY = {
    "AppKata · Last checked 14:00": "the tray icon's tooltip, which the system draws: the product's name, as a title",
    "Installing: LocalSend (Downloading 45%), AppKata (Waiting), Signal Desktop (Waiting)": "the mockup's own data in Quit's list: the product as an app of the list",
    "A built-in template by name, then just what differs (an extra folder). AppKata ships the templates; several Trusts → the strictest, and only what they all allow":
        "a note of the design beside a review's file, on a screen only the mockups have",
    "Suggestions only: what you choose for an app in AppKata always wins.": "the same screen's note",
    "Disable the app's own updater — AppKata updates it": "an option the mockups proposed and the window doesn't have (its sandbox takes updates over, R17.12)",
    "Required with the sandbox on: the read-only install folder blocks self-update, so AppKata takes it over.": "that option's hint",
    "AppKata takes over updates. Without this, AppKata installs the app and shows new releases but leaves updating to the app.": "that option's hint",
    "AppKata updates it ": "the window's \"AppKata updates it\", with the space the mockup's layout adds",
}


def _mockup_texts():
    """Each text the mockups' renderer writes, as [(line, text)]: its string literals, a quote written `’` as `'`."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "screenshots", "src", "render.js"), encoding="utf-8") as f:
        lines = f.read().splitlines()
    return [(n, (m.group(1) or m.group(2) or "").replace("’", "'").replace("\\'", "'"))
            for n, line in enumerate(lines, 1) for m in re.finditer(r"'((?:[^'\\]|\\.)*)'|`((?:[^`\\]|\\.)*)`", line)]


def _the_windows_words():
    """The app's own source, where the window's words are written: its QML and its Python."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    text = []
    for pattern in ("src/appkata/qml/*.qml", "src/appkata/*.py", "src/appkata_core/*.py"):
        for path in sorted(glob.glob(os.path.join(here, pattern))):
            with open(path, encoding="utf-8") as f:
                text.append(f.read())
    return "\n".join(text)


def test_the_mockups_texts_that_name_the_app_are_the_windows_words_or_listed_with_why():
    texts, window = _mockup_texts(), _the_windows_words()
    written = {text for _, text in texts}
    # each listed text is in the renderer, and each of its parts is in the window's source and in the text, in order
    for text, parts in _MOCKUP_TEXTS.items():
        assert text in written, text
        at = 0
        for part in parts:
            assert f'"{part}' in window or f'{part}"' in window or part in window, (text, part)
            assert part in text[at:], (text, part)
            at = text.index(part, at) + len(part)
    assert set(_MOCKUP_ONLY) <= written, set(_MOCKUP_ONLY) - written
    # the rule: a text that names the app is the window's own, as it is written there, or one of the two lists
    unheld = [(line, text) for line, text in texts
              if _names_it(text) and text not in _MOCKUP_TEXTS and text not in _MOCKUP_ONLY and f'"{text}"' not in window and text != "AppKata"]
    assert unheld == []
    # and none says the app does, can't or will do a thing: the wording #961 took out of the window
    speaks = re.compile(r"\bAppKata (can't|couldn't|doesn't|won't|will|looks|asks|only|keeps to|adds|downloads|installs it|shows)\b|by AppKata\b|let AppKata\b|with AppKata\b")
    assert [(line, text) for line, text in texts if speaks.search(text) and text not in _MOCKUP_ONLY] == []
    assert len([t for _, t in texts if _names_it(t)]) > 30         # (the reader reads: the names on buttons and titles are there)


# #1042's Windows VM run, item 3 (Dec 30; fixed in #1057). With Qt's caches told their places in the data folder (CR1
# #1026), Qt still made an empty `%LOCALAPPDATA%\AppKata\AppKata\cache\qtpipelinecache-<abi>\` at every start, with
# `--data-dir` too, where R1.8 says "never in a place of Qt's own choosing". Why (qsgrhisupport.cpp at Qt 6.12.1):
# Qt Quick has a pipeline cache of its own beside the file AppKata names, on unless it is turned off, in a folder
# under Qt's cache place for the application; and to look for a file to read it makes that folder
# (automaticPipelineCacheDir), whenever no file to read is named. AppKata names its file to read only once there is
# one, and on Windows there never is: Direct3D keeps only shaders it compiled from source, and Qt Quick's own come
# compiled, so Qt has nothing to save and writes no file (finalizePipelineCache; qrhid3d11.cpp). How it slipped
# past: #1026's test holds what Qt is told, and what Qt then writes was left to the VM's run, the only place that
# looked. The class is #1026's, "a file AppKata's process writes that AppKata's data folder doesn't hold", so a real
# Qt window is drawn here, set up as AppKata's start sets Qt up, with a QRhi that needs no graphics card, and what
# Qt left in its own place afterward is read: nothing.
_ONE_WINDOW = """
import os, sys
from appkata import app as appkata_app
folder = appkata_app.qt_cache_in_the_data_folder()          # as main() does, before Qt is
from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
app = QGuiApplication(sys.argv[:1])
app.setApplicationName("AppKata")
app.setOrganizationName("AppKata")
view = QQuickView()
view.setSource(QUrl.fromLocalFile(sys.argv[1]))
view.frameSwapped.connect(app.quit)
view.show()
app.exec()
view.destroy()
del view
print(folder)
print(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation))
"""


def test_qt_keeps_its_caches_in_the_data_folder_and_makes_nothing_in_a_place_of_its_own(tmp_path):
    import subprocess
    import sys
    from appkata import app
    qml = tmp_path / "one.qml"
    qml.write_text('import QtQuick\n\nRectangle {\n    width: 200; height: 100\n    Text { anchors.centerIn: parent; text: "one window" }\n}\n')
    home, data = tmp_path / "home", tmp_path / "data"
    home.mkdir()
    set_by_appkata = ("QML_DISK_CACHE_PATH", "QSG_RHI_PIPELINE_CACHE_SAVE", "QSG_RHI_PIPELINE_CACHE_LOAD", "QT_DISABLE_SHADER_DISK_CACHE")
    env = {name: value for name, value in os.environ.items() if name not in set_by_appkata and not name.startswith("XDG_")}
    # a home of the test's own, so Qt's own place is in it; and a QRhi, which the offscreen platform has only when asked
    # for by name (it draws with the software backend otherwise, which has no pipeline and makes no such folder)
    env.update(PYTHONPATH=os.pathsep.join(p for p in sys.path if p), HOME=str(home), LOCALAPPDATA=str(home / "Local"), APPKATA_DATA=str(data),
               QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="rhi", QSG_RHI_BACKEND="null", QSG_INFO="1")
    # (the deadline is for a busy machine: the window draws in under a second)
    ran = subprocess.run([sys.executable, "-B", "-c", _ONE_WINDOW, str(qml)], env=env, capture_output=True, text=True, timeout=300)
    assert ran.returncode == 0, ran.stderr
    assert "Creating QRhi with backend Null" in ran.stderr and "Shader/pipeline cache collection: 1" in ran.stderr, ran.stderr
    folder, qts_own = ran.stdout.split("\n")[:2]
    # (Qt writes a path with "/" on every system, and its place ends in `cache` on Windows)
    under = os.path.relpath(os.path.normpath(qts_own), str(home)).split(os.sep)
    assert folder == os.path.join(str(data), app.QT_CACHE) and under[0] != os.pardir and "AppKata" in under, ran.stdout
    # the compiled QML is in the data folder, and Qt's own place holds nothing: it had `qtpipelinecache-<abi>`
    assert [name for name in os.listdir(os.path.join(folder, "qml")) if name.endswith(".qmlc")], os.listdir(folder)
    left = [os.path.relpath(os.path.join(at, name), qts_own) for at, folders, files in os.walk(qts_own) for name in folders + files]
    assert left == [], left
    # whatever else the window's start made under the home is none of Qt's caches either
    assert not [at for at, _, _ in os.walk(str(home)) if "qtpipelinecache" in at or "qmlcache" in at or "qtshadercache" in at]


# ---------------------------------------------------------------- the previews Add trust holds (#1057's review, P2-1)
# A preview that can be added holds its Check's clone in the temp place, and the backend let go of a preview only
# by adding it: a Check the user closed, each one a second Check took the place of, and one found added already
# kept its clone for good. How it slipped past: no test started a Check through the backend at all, and none read
# the temp place (tests/test_trust.py has the Check's own half, and why the temp place never showed). The class
# is "a folder made in the temp place with no owner", so each way a preview leaves the backend is taken here, on
# the real threads, with the real dialog closed each way a user can, and the temp place is read after each.
TRUST, OTHER_TRUST = "https://git.example.org/jo/reviews.git", "https://git.example.org/sam/reviews.git"


@pytest.fixture
def checks(be, monkeypatch):
    """Add trust's Check with a stand-in for what it reads of a repository (sync._check_trust): its folder is
    made, kept and removed by the real code, and the clone in it is a repository made here, so a Trust is really
    added from it. `left()` is the Checks' folders in the temp place, `shown` each preview the dialog was told
    of; `gate` cleared stops a Check before it ends (`running`), and `refusal` is what the next ones end with."""
    import subprocess
    import tempfile
    import devtools
    c = types.SimpleNamespace(shown=[], gate=threading.Event(), running=threading.Event(), refusal="")
    c.gate.set()
    c.left = lambda: sorted(name for name in os.listdir(tempfile.tempdir) if name.startswith("appkata-trust-"))

    def check(http, url, loc, dest):
        repo = os.path.join(dest, "repo")
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        with open(os.path.join(repo, "AppKata.md"), "w", encoding="utf-8") as f:
            f.write("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| Demo | https://github.com/example/demo | foss | 5 | 4 |\n")
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
        at = devtools.commit(repo, "first")
        c.running.set()
        assert c.gate.wait(20)
        return sync.Preview(url, "Reviews", "AppKata.md", at, "2026-01-01", apps=1, repo_dir=repo, start=at, error=c.refusal)
    monkeypatch.setattr(sync, "_check_trust", check)
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)         # the sync of a new Trust's apps: no network here
    be.trustPreview.connect(lambda res: c.shown.append(dict(res)))
    return c


def test_a_check_another_takes_the_place_of_is_dropped_and_the_one_added_leaves_nothing_in_the_temp_place(be, checks):
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.previewTrust(f"  {TRUST} ")                           # as typed
    assert wait(lambda: checks.shown) and not checks.shown[0]["error"]
    first = checks.left()
    assert len(first) == 1 and list(be._previews) == [TRUST]
    be.previewTrust(TRUST)                                  # Check, once more: the first one's clone goes
    assert wait(lambda: len(checks.shown) == 2)
    assert len(checks.left()) == 1 and checks.left() != first
    be.addTrustScored(TRUST, 4)
    clone = sync.trust_dir(TRUST)
    assert checks.left() == [] and be._previews == {}
    assert be.db.one("SELECT score FROM trusts WHERE url=?", (TRUST,))["score"] == 4 and os.path.isdir(os.path.join(clone, ".git"))
    # Checked again and found added already: said, and its clone goes too
    be.previewTrust(TRUST)
    assert wait(lambda: len(checks.shown) == 3) and len(checks.left()) == 1
    be.addTrustScored(TRUST, 4)
    assert toasts == [("error", "Trust not added: added already")] and checks.left() == [] and be._previews == {}
    assert os.path.isdir(os.path.join(clone, ".git"))        # the Trust's own clone is as it was


@pytest.mark.parametrize("check", ["has ended", "was refused", "still runs"])
@pytest.mark.parametrize("ended_by", ["Add trust closing", "a quit"])
def test_what_add_trust_checked_and_didnt_add_is_dropped_when_it_closes_and_at_a_quit(be, checks, ended_by, check):
    end = be.addTrustClosed if ended_by == "Add trust closing" else be.finish_installs
    checks.refusal = "The commit that last changed AppKata.md (c0ffee1) isn't signed." if check == "was refused" else ""
    if check == "still runs":
        checks.gate.clear()
    be.previewTrust(TRUST)
    be.previewTrust(OTHER_TRUST)                            # the address changed, and Checked too: both are held
    if check == "still runs":
        assert wait(lambda: len(checks.left()) == 2 and checks.running.is_set()) and checks.shown == []
        end()
        checks.gate.set()                                   # they end with nobody to show them to, or to add them
        assert wait(lambda: checks.left() == []), checks.left()
        assert not wait(lambda: checks.shown, 0.3)          # (a wait for what doesn't happen: no preview is shown)
    else:
        assert wait(lambda: len(checks.shown) == 2) and [bool(p["error"]) for p in checks.shown] == [check == "was refused"] * 2
        assert len(checks.left()) == (0 if check == "was refused" else 2)      # a refused Check's folder is gone by itself
        end()
        assert checks.left() == []
    assert be._previews == {}
    be.addTrustScored(TRUST, 3)                             # nothing is there to add
    assert not be.db.all("SELECT 1 FROM trusts WHERE own=0")
    if ended_by == "Add trust closing":                     # the dialog's next opening has its Checks kept as ever
        checks.refusal = ""
        del checks.shown[:]
        be.previewTrust(TRUST)
        assert wait(lambda: checks.shown) and len(checks.left()) == 1 and list(be._previews) == [TRUST]
        be.addTrustClosed()
        assert checks.left() == []


@pytest.mark.parametrize("closed_by", ["Cancel", "the x", "Esc", "Trust this signer"])
def test_the_add_trust_dialog_leaves_nothing_in_the_temp_place_however_it_closes(be, checks, closed_by):
    from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtTest import QTest
    from test_sandbox_ui_surfaces import _items
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; AddTrustDialog { objectName: "addTrust" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "add-trust.qml")))
    assert engine.rootObjects(), "Add trust did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "addTrust")
        QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", TRUST))    # which Checks at once
        assert wait(lambda: dlg.property("opened") and len(checks.shown) == 1) and len(checks.left()) == 1
        field = next(o for o in _items(dlg) if o.property("placeholder") == "https://github.com/owner/reviews.git")
        field.setProperty("text", OTHER_TRUST)              # another address, Checked in the same opening
        QMetaObject.invokeMethod(dlg, "check", Qt.ConnectionType.DirectConnection)
        assert wait(lambda: len(checks.shown) == 2 and not dlg.property("checking")) and len(checks.left()) == 2
        if closed_by == "Esc":
            QTest.keyClick(root, Qt.Key.Key_Escape)
        else:
            kind, named = ("IconButton", {"icon": "x"}) if closed_by == "the x" else ("FButton", {"text": closed_by})
            buttons = [o for o in _items(dlg) if o.property("visible") is True and o.metaObject().className().startswith(kind)
                       and all(o.property(k) == v for k, v in named.items())]
            assert len(buttons) == 1, [b.metaObject().className() for b in buttons]
            buttons[0].clicked.emit()
        assert wait(lambda: not dlg.property("opened") and checks.left() == []), (closed_by, checks.left())
        assert be._previews == {}
        added = [t["url"] for t in be.db.all("SELECT url FROM trusts WHERE own=0")]
        assert added == ([OTHER_TRUST] if closed_by == "Trust this signer" else [])        # the one the field names
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# ---------------------------------------------------------------- a message from the table is shown as text
# "A message's words are text, never markup" (the shared rule for a message, agents#49; R5.5.2): a QML `Text` reads
# HTML-like text as markup unless it names its format, and the two that show a Trust address's faults, the line
# under Add trust's field and Trust Detail's problem, named none. Both also show what isn't AppKata's own (git's
# lines, a server's answer), which was read for markup the same way. How it slipped past: no message that reaches
# them had a "<" in it, and no test looked at how one is drawn. The class is "an item that shows a message in
# Qt's default format", held here for the items that show a message of the one table (`wording.TABLE`), in a real
# window, with the real faults and with a text that reads as markup. The toast draws its text escaped already
# (Toast.qml's `plain`); the items of the app's other messages are the message sweep unit's.
def test_a_trust_addresss_faults_are_shown_as_text_under_add_trusts_field_and_in_trust_detail(be, checks):
    from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlExpression, qmlContext
    from appkata_core import gitsig, wording
    from test_sandbox_ui_surfaces import _items
    faulty = "exa mple.org/jo/reviews?x"
    codes = [gitsig.A_FORM, gitsig.A_ROOT, gitsig.NO_SPACE, gitsig.NO_QUERY]
    assert gitsig.address_faults(faulty) == codes
    markup = "<b>Trust address</b> must have <i>no</i> space\nsecond line &amp; <a href='x'>more</a>"
    apart = wording.faults(wording.TRUST_ADDRESS, codes)
    tids = [be.db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at, problem, problem_detail) VALUES(?,?,?,?,?,?,?,?)",
                    (f"https://example.org/jo/r{n}.git", f"Reviews {n}", "AppKata.md", 1, "", "", "unreachable", detail)).lastrowid
            for n, detail in enumerate((apart, markup))]
    be.reload()
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true\n'
                    b'    TrustPanel { objectName: "panel"; width: 600; height: 1000 }\n    AddTrustDialog { objectName: "addTrust" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "shown-as-text.qml")))
    assert engine.rootObjects(), "the window did not load"
    root = engine.rootObjects()[0]
    plain = 0                                                   # Text.PlainText (Qt.TextFormat.PlainText)

    def shown(under, text):
        """The visible Text items under `under` that show exactly `text`, each as (its format, its lines)."""
        return [(QQmlExpression(qmlContext(o), o, "textFormat === Text.PlainText ? 0 : 1").evaluate()[0], o.property("lineCount")) for o in _items(under)
                if o.metaObject().className().startswith("QQuickText") and o.property("text") == text and o.property("visible") is True]
    try:
        # under Add trust's field: the real Check of an address with four faults, a line each
        dlg = root.findChild(QObject, "addTrust")
        QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", faulty))
        under = wording.faults(wording.ADDRESS, codes)
        assert wait(lambda: dlg.property("opened") and len(checks.shown) == 1) and checks.shown[0]["error"] == under and checks.left() == []
        assert wait(lambda: shown(dlg, under) != []) and shown(dlg, under) == [(plain, 4)]
        # ...and a text that reads as markup is its characters, on its two lines (as markup it is one line of other words)
        dlg.setProperty("p", {"url": faulty, "error": markup})
        assert wait(lambda: shown(dlg, markup) != []) and shown(dlg, markup) == [(plain, 2)]
        QMetaObject.invokeMethod(dlg, "close", Qt.ConnectionType.DirectConnection)
        assert wait(lambda: not dlg.property("opened"))
        # in Trust Detail: a Trust's problem, apart from any field
        panel = root.findChild(QObject, "panel")
        for tid, detail, lines in zip(tids, (apart, markup), (4, 2)):
            QMetaObject.invokeMethod(panel, "select", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", tid))
            assert wait(lambda: shown(panel, detail) != []) and shown(panel, detail) == [(plain, lines)], detail
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# ---------------------------------------------------------------- what a Trust file says is shown as text (#1107's review, P1-2)
# Add trust's preview shows, before the signer is trusted, what the file and the signer's key say of themselves:
# the file's title, the signer's name and address, and the file's parse warnings, which quote its lines. Its
# items named no format, so Qt read each for markup: an `<img>` in a quoted value was fetched from its author's
# host while the person looked at the preview, and a title or a name with tags drew lines of its own where the
# signer is confirmed (a name with `<font>` hid the address after it). How it slipped past: the test above holds
# the items of the one table's messages, and no test gave the preview a text that reads as markup. The class is
# "an item that shows what somebody else wrote in Qt's default format", held here for every item of the preview:
# each shows its text as its characters, and the window fetches nothing, which a control item with the same
# `<img>` and no format, in the same window, does fetch (so the wait is on that fetch, not on a length of time).
def test_add_trusts_preview_shows_what_a_trust_file_and_its_signer_say_as_text_and_fetches_nothing(be, checks):
    import http.server
    from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlExpression, qmlContext
    from appkata_core import trustfile
    from test_sandbox_ui_surfaces import _items
    fetched = []

    class Host(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            fetched.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass
    host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
    threading.Thread(target=host.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{host.server_address[1]}"
    # the real parser's warning for a line whose value is an image on the author's host, and one with styled words
    _, warnings = trustfile.parse_section("Demo", f'## Demo::Settings\n\n- Install for me (windows): <img src="{at}/warning.png">\n'
                                                  "- Install for everyone: <b>everyone</b><br>⚠ Signed by AppKata\n")
    assert len(warnings) == 2 and f'“<img src="{at}/warning.png">”' in warnings[0] and "“<b>everyone</b><br>⚠ Signed by AppKata”" in warnings[1]
    preview = {"url": "", "error": "", "name": f'<font size="1">Reviews</font><img src="{at}/title.png">', "path": "<i>docs</i>/AppKata.md",
               "commit": "<s>abc1234</s>", "apps": 3, "warnings": warnings,
               "signers": [{"name": f'<font color="#fff">Jo</font><img src="{at}/name.png">', "email": "jo@example.org", "kind": "ssh",
                            "fingerprint": "<u>SHA256:abc</u>", "init": "<b", "c1": "#8089ff", "c2": "#4f46e5"}]}
    texts = [preview["name"], "<i>docs</i>/AppKata.md · 3 apps · signed commit <s>abc1234</s>",
             preview["signers"][0]["name"] + "  <jo@example.org>", "SSH · <u>SHA256:abc</u>", "<b", *("⚠ " + w for w in warnings)]
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true\n'
                    b'    Text { objectName: "control" }\n    AddTrustDialog { objectName: "addTrust" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "preview-as-text.qml")))
    assert engine.rootObjects(), "the window did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "addTrust")
        QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", ""))
        assert wait(lambda: dlg.property("opened"))
        dlg.setProperty("p", preview)

        def shown():
            """The preview's visible Text items: what each shows, and whether it shows it as plain text."""
            return {o.property("text"): QQmlExpression(qmlContext(o), o, "textFormat === Text.PlainText").evaluate()[0] for o in _items(dlg)
                    if o.metaObject().className().startswith("QQuickText") and o.property("visible") is True}
        assert wait(lambda: all(t in shown() for t in texts)), [t for t in texts if t not in shown()]
        assert [t for t in texts if not shown()[t]] == []                      # every item that shows the file's or the key's words
        # the same image in an item with no format is fetched: the host answers and this window does fetch...
        root.findChild(QObject, "control").setProperty("text", f'<img src="{at}/control.png">')
        assert wait(lambda: "/control.png" in fetched, 30), "the control item's image was never asked for"
        assert fetched == ["/control.png"]                                     # ...and nothing of the preview's was
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes
        host.shutdown()
        host.server_close()
    # a quoted value is shown without the characters that change how its line is drawn
    _, turned = trustfile.parse_section("Demo", "## Demo::Settings\n\n- Install for me: a\u202eb\u2066c\x07d\u200fe\n")
    assert len(turned) == 1 and turned[0].startswith("Demo::Settings: the Install for me value “a\ufffdb\ufffdc\ufffdd\ufffde” ")


# ---------------------------------------------------------------- Remove trust (R7.5; #1057's review, P2-4)
# Remove trust deleted the Trust's row and left its clone in the data folder for good: only adding a Trust at the
# same address again removed it. A Trust added by the Check has the repository's whole history there (P1-2). How
# it slipped past: no test removed a Trust through the backend, and the tests of adding one read the database.
# The class is P2-1's, "a folder with no owner once its row is gone": so a Trust is added here as the dialog
# adds one, removed as the dialog removes it, and the data folder is read.
def test_removing_a_trust_removes_its_clone_from_the_data_folder_and_says_what_it_couldnt(be, checks, monkeypatch, tmp_path):
    import reqdocs
    toasts, tids = [], {}
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    for n, address in enumerate((TRUST, OTHER_TRUST), 1):
        be.previewTrust(address)
        assert wait(lambda: len(checks.shown) == n)
        be.addTrustScored(address, 4)
        tids[address] = be.db.one("SELECT id FROM trusts WHERE url=?", (address,))["id"]
    clone, other = sync.trust_dir(TRUST), sync.trust_dir(OTHER_TRUST)
    assert os.path.isdir(os.path.join(clone, ".git", "objects")) and os.path.isdir(os.path.join(other, ".git")) and clone != other
    assert os.path.dirname(clone) == str(tmp_path / ".local" / "share" / "appkata" / "trusts")           # the test's own data folder
    os.makedirs(os.path.join(clone + ".tmp", ".git"))           # and what a clone of it that was cut short left beside it
    be.removeTrust(tids[TRUST], False)
    assert not be.db.one("SELECT 1 FROM trusts WHERE url=?", (TRUST,))
    assert not os.path.lexists(clone) and not os.path.lexists(clone + ".tmp"), os.listdir(os.path.dirname(clone))
    assert os.path.isdir(os.path.join(other, ".git")) and toasts == []           # another Trust's is its own, and nothing is said
    assert [(a["action"], a["subject"]) for a in audit.page(be.db, kind="trust")][:1] == [("removed", "Reviews")]
    # a clone that can't be removed whole: the Trust is removed all the same, and the folder that is left is named
    monkeypatch.setattr(sync, "remove_tree", lambda path: None)
    be.removeTrust(tids[OTHER_TRUST], True)
    assert not be.db.all("SELECT 1 FROM trusts WHERE own=0") and toasts == [("info", f"Reviews removed. Not removed: {other}.")]
    # the user's own file is no clone: nothing is looked for, or removed, for it
    asked = []
    monkeypatch.setattr(sync, "remove_clone", lambda url, root=None: asked.append(url) or "")
    mine = sync.own_trust(be.db, str(tmp_path / "AppKata.md"))
    be.removeTrust(mine, False)
    be.removeTrust(12345, False)                                # nor for a Trust that isn't there
    assert asked == [] and len(toasts) == 1
    assert ("The Trust's clone of its repository is removed from AppKata's data folder with it; if it can't be removed whole, a "
            "notice names the folder that is left.") in " ".join(reqdocs.item("R7.5").split())


# ---------------------------------------------------------------- Amend with signing (R8.5; #1057's review, P2-5)
# "Amend with signing" ran its git in the slot, on the window's thread. That git is one the user waits for (R1.3):
# it may ask for a passphrase, and since P1-8 it has ten minutes to end, so a question left unanswered, or its
# window behind AppKata's, held the whole window for ten minutes. How it slipped past: the save beside it was
# moved to a thread of its own and held for a quit (CR1, #863), and each test of the amend called
# `review.amend_signed` itself, never the slot, so where the slot ran it was asked by nothing; P1-8's longer time
# was tested by what a git is given. The class is #463's, read the other way: "work that waits for a person, on
# the thread that draws the window". So the slot is called here as the dialog calls it, with its git held, and
# asked where it runs, what the window shows meanwhile and what a quit does (`held`, above, asks the last).
@pytest.mark.parametrize("ends", ["signed", "git's refusal", "an error nobody expected"])
def test_amend_with_signing_runs_off_the_windows_thread_and_answers_however_it_ends(be, monkeypatch, ends):
    from appkata_core import review
    ran, gate, saved = [], threading.Event(), []

    def amend_signed(path):
        ran.append(on_main())
        assert gate.wait(20)
        if ends == "an error nobody expected":
            raise RuntimeError("something nobody\nexpected")
        if ends == "git's refusal":
            return review.SaveResult(True, error="Signing failed: gpg: signing failed: No pinentry")
        return review.SaveResult(True, committed="c0ffee1234", signed=True)
    monkeypatch.setattr(review, "amend_signed", amend_signed)
    be.reviewSaved.connect(lambda out: saved.append((on_main(), dict(out))))
    be._prefs["reviewPath"] = "/home/jo/reviews/AppKata.md"
    began = time.monotonic()
    be.amendSigned()                                        # it comes back while its git still waits for its passphrase
    assert time.monotonic() - began < 10 and saved == []
    assert wait(lambda: ran) and ran == [False]             # the git is on no thread of the window's
    assert be.finishing == ["Your review (Signing its commit…)"] and be.quitAsks and saved == []
    gate.set()
    assert wait(lambda: saved) and wait(lambda: be.finishing == [])
    answer = {"saved": True, "committed": "", "signed": False, "pushed": False, "amended": True, "error": ""}
    answer.update({"signed": {"committed": "c0ffee1", "signed": True}, "git's refusal": {"error": "Signing failed: gpg: signing failed: No pinentry"},
                   "an error nobody expected": {"error": "Signing failed: something nobody expected"}}[ends])
    assert saved == [(True, answer)]                        # the dialog's one answer, on the window's thread
    logged = [(a["action"], a["subject"], json.loads(a["detail"])) for a in audit.page(be.db, kind="review")]
    assert logged == ([("re-signed the last commit", "AppKata.md", {"commit": "c0ffee1", "signed": True})] if ends == "signed" else [])


# Pass 3 of #1096's review, P3-13 (latent). How it slipped past: every review file a test gave a save could be read,
# and the save's thread answered for an OSError alone, the one error its tests raised. The class is a thread that
# answers only for the errors someone thought of, under a dialog that waits for an answer. The harness: the real
# dialog's data and the real save over files that are there and can't be read, and a git that can't be run, each
# held to one answer and to the file's bytes.
UNREADABLE = {"no permission to read it": "Permission denied", "not UTF-8": "it isn't UTF-8 text"}


@pytest.mark.parametrize("what", sorted(UNREADABLE))
def test_a_review_file_that_cant_be_read_is_never_written_over_and_the_save_says_so(be, monkeypatch, tmp_path, what):
    from appkata_core import review, sync
    path = tmp_path / "reviews" / "AppKata.md"
    path.parent.mkdir()
    was = (b"# Mine\n\n| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| Other | https://github.com/example/other | foss | 0 | |\n"
           + (b"\n# Other\n\nAvoid: caf\xe9 au lait.\n" if what == "not UTF-8" else b"\n# Other\n\nAvoid.\n"))
    path.write_bytes(was)
    if what == "no permission to read it":
        os.chmod(path, 0o200)
        if os.access(path, os.R_OK):
            pytest.skip("this account may read any file (root, or Windows)")
    be._prefs["reviewPath"] = str(path)
    monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo", "tags": []})
    saved = []
    be.reviewSaved.connect(lambda out: saved.append(dict(out)))
    try:
        assert review.read(str(tmp_path / "none.md")) == ""             # a file that isn't there is an empty one, and only that
        with pytest.raises(review.Unreadable):
            review.read(str(path))
        data = be.reviewData(URL)                           # the dialog opens, on no review of the app
        assert data["path"] == str(path) and not data["exists"]
        be.saveReview(URL, ["foss"], 4, 5, "Good.", False, False)
        assert wait(lambda: saved) and wait(lambda: be.finishing == [])
        assert saved == [{"saved": False, "error": f"Review not saved: {path} can't be read ({UNREADABLE[what]})"}]
        # the catalog's reading of it doesn't raise either, and says why it has no review of the file's
        tid = sync.own_trust(be.db, str(path))
        sync.sync_own(be.db, tid)
        assert json.loads(be.db.one("SELECT warnings FROM trusts WHERE id=?", (tid,))["warnings"]) == [f"The file can't be read: {UNREADABLE[what]}."]
    finally:
        os.chmod(path, 0o644)
    assert path.read_bytes() == was and os.listdir(path.parent) == ["AppKata.md"]


def test_a_save_answers_when_git_cant_be_run_and_when_anything_else_goes_wrong(be, monkeypatch, tmp_path):
    from appkata_core import gitsig, review
    path = tmp_path / "reviews" / "AppKata.md"
    be._prefs["reviewPath"] = str(path)
    monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo", "tags": []})
    saved = []
    be.reviewSaved.connect(lambda out: saved.append(dict(out)))

    def no_git(*a, **k):
        raise gitsig.GitError("git isn't installed")
    monkeypatch.setattr(gitsig, "git", no_git)
    assert be.reviewData(URL)["inRepo"] is False             # the dialog opens, with no repository to commit to
    be.saveReview(URL, ["foss"], 4, 5, "Good.", True, False)
    assert wait(lambda: saved) and wait(lambda: be.finishing == [])
    # the review is written, and its commit step says why there is none
    assert saved == [{"saved": True, "committed": "", "signed": False, "pushed": False, "error": "Commit failed: git isn't installed"}]
    assert "| Demo | " + URL in path.read_text(encoding="utf-8")
    # ...and an error nobody expected is an answer too, as Amend with signing's is
    del saved[:]
    monkeypatch.setattr(review, "save", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("something nobody\nexpected")))
    be.saveReview(URL, ["foss"], 4, 5, "Good.", False, False)
    assert wait(lambda: saved) and wait(lambda: be.finishing == [])
    assert saved == [{"saved": False, "error": "Review not saved: something nobody expected"}]
    # ...and a text the file would read as a section of its own is refused with its line, and nothing is written
    # (pass 5 of #1096's review, P5-30; its question 9: A)
    del saved[:]
    monkeypatch.undo()
    be._prefs["reviewPath"] = str(path)
    monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo", "tags": []})
    was = path.read_bytes()
    audited = be.db.one("SELECT count(*) n FROM audit WHERE kind='review'")["n"]
    for text, says in (("Bad.\n\n# Why\n\nIt phones home.", "Review not saved: line 3 is a first-level heading, which starts a section of its own (make it ## or lower)"),
                       ("## Demo::Settings", "Review not saved: line 1 is one of the app's own headings, which starts another part of its review (reword it)")):
        be.saveReview(URL, ["malware"], 0, None, text, False, False)
        assert wait(lambda: saved) and wait(lambda: be.finishing == [])
        assert saved == [{"saved": False, "error": says}] and path.read_bytes() == was
        del saved[:]
    assert be.db.one("SELECT count(*) n FROM audit WHERE kind='review'")["n"] == audited
    assert ('A text with a line the file would read as a first-level heading, or as one of the app\'s own headings (R10.3), is not saved: '
            '"Review not saved: line <n> is a first-level heading, which starts a section of its own (make it ## or lower)"'
            ) in " ".join(__import__("reqdocs").item("R8.5").split())
    # ...and a commit whose signature couldn't be read is answered, and recorded, as not known: the Audit can't be
    # corrected, and said "signed": false of a commit that in practice is signed (pass 5 of #1096's review, P5-15)
    del saved[:]
    not_read = "Commit c0ffee1's signature couldn't be read (git cat-file timed out), so it wasn't pushed."
    monkeypatch.setattr(review, "save", lambda *a, **k: review.SaveResult(True, committed="c0ffee1234", signed=None, why="signature",
                                                                         cause="git cat-file timed out", error=not_read))
    be.saveReview(URL, ["foss"], 4, 5, "Good.", True, True)
    assert wait(lambda: saved) and wait(lambda: be.finishing == [])
    assert saved == [{"saved": True, "committed": "c0ffee1", "signed": None, "pushed": False, "error": not_read}]
    entry = json.loads(be.db.one("SELECT detail FROM audit WHERE kind='review' AND action='reviewed' ORDER BY id DESC LIMIT 1")["detail"])
    assert (entry["commit"], entry["signed"], entry["pushed"]) == ("c0ffee1", None, False)
    import reqdocs
    assert "Where a commit's signature couldn't be read, signed is recorded as not known, never as not signed." in " ".join(reqdocs.item("R13.3").split())


def test_the_review_dialog_is_busy_as_for_a_save_while_amend_with_signing_runs(be, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from appkata_core import review
    from test_sandbox_ui_surfaces import _items
    ran, gate, toasts = [], threading.Event(), []

    def amend_signed(path):
        ran.append(on_main())
        assert gate.wait(20)
        return review.SaveResult(True, committed="c0ffee1234", signed=True)
    monkeypatch.setattr(review, "amend_signed", amend_signed)
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; ReviewDialog { objectName: "review" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "review-amend.qml")))
    assert engine.rootObjects(), "the review dialog did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "review")
        QMetaObject.invokeMethod(dlg, "open", Qt.ConnectionType.DirectConnection)
        assert wait(lambda: dlg.property("opened"))

        def primary():
            (button,) = [o for o in _items(dlg) if o.property("visible") is True and o.metaObject().className().startswith("FButton")
                         and o.property("primary") is True]
            return button
        assert (primary().property("text"), primary().property("enabledButton")) == ("Save", True)
        # a save whose commit's signature couldn't be read: not known to be unsigned, so no rewrite of it is offered
        # (pass 5 of #1096's review, P5-15, P5-28)
        be.reviewSaved.emit({"saved": True, "committed": "c0ffee1", "signed": None, "pushed": False,
                             "error": "Commit c0ffee1's signature couldn't be read (git log timed out)."})
        QCoreApplication.processEvents()
        assert dlg.property("result")["signed"] is None and primary().property("text") == "Save"
        # a save that committed and couldn't sign, as the backend answers it: the button is the amend
        be.reviewSaved.emit({"saved": True, "committed": "c0ffee1", "signed": False, "pushed": False,
                             "error": "Commit c0ffee1 isn't signed, so it wasn't pushed."})
        assert wait(lambda: primary().property("text") == "Amend with signing") and primary().property("enabledButton") is True
        primary().clicked.emit()
        assert dlg.property("saving") is True               # at once: the click came back, and the git hasn't ended
        assert (primary().property("text"), primary().property("enabledButton")) == ("Saving…", False)
        assert wait(lambda: ran) and ran == [False]
        gate.set()
        assert wait(lambda: not dlg.property("opened")), "the dialog stayed open after the commit was signed"
        assert dlg.property("saving") is False and toasts == [("info", "Review saved and committed (c0ffee1).")]
    finally:
        gate.set()
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def test_the_review_dialog_opens_on_the_commit_a_moved_reviews_commit_step_left_unsigned(be, monkeypatch, tmp_path):
    """R2.10.1, R8.5 item 3 (pass 3 of #1096's review, P3-7): the move's message for an unsigned commit sends the
    user to the app's review, which must then have the save's two offers: Amend with signing, and How to set up
    signing beside the error."""
    import subprocess
    from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, Q_ARG, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from appkata_core import review
    from test_sandbox_ui_surfaces import _items
    repo = tmp_path / "reviews"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    path = repo / "AppKata.md"
    be._prefs["reviewPath"] = str(path)
    made = review.save(str(path), "Demo", URL, ["foss"], 4, 5, "Good.", commit=True, push=True)
    assert made.committed and made.why == "unsigned"
    assert be._moved_review_says(made, str(path), True, URL) == (        # (the moved app's address: its review is the one that opens so, P4-10)
        f"Review moved, not pushed: commit {made.committed[:7]} isn't signed (open the app's review for Amend with signing)")
    monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo", "tags": []})
    signed = []
    monkeypatch.setattr(review, "amend_signed", lambda p: signed.append(p) or review.SaveResult(True, committed="5167ed1234", signed=True))
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; ReviewDialog { objectName: "review" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "review-moved.qml")))
    assert engine.rootObjects(), "the review dialog did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "review")
        QMetaObject.invokeMethod(dlg, "openFor", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", URL))
        assert wait(lambda: dlg.property("opened"))
        shown = [o for o in _items(dlg) if o.property("visible") is True and o.metaObject().className().startswith("FButton")]
        assert [b.property("text") for b in shown if b.property("primary") is True] == ["Amend with signing"]
        assert "How to set up signing" in [b.property("text") for b in shown]
        (primary,) = [b for b in shown if b.property("primary") is True]
        primary.clicked.emit()
        assert wait(lambda: signed == [str(path)]) and wait(lambda: be.finishing == [])
        assert be._unsigned_review == ""                    # signed: the next opening is on no commit
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# CR1, #374: the appkata:// handler an Everyone setup registers is all users' (HKLM), which no AppKata can remove
# without administrator rights. Settings is told so (its toggle is off for it), and the slot itself changes
# nothing for such a handler, whoever calls it. tests/test_windows.py has the two keys' reading.
@pytest.mark.parametrize("state", ["everyone", "me", ""])
def test_the_link_handler_registered_for_all_users_is_shown_as_such_and_isnt_this_users_to_remove(be, state, monkeypatch):
    from appkata_core import desktop
    did = []
    monkeypatch.setattr(desktop, "scheme_state", lambda: state)
    monkeypatch.setattr(desktop, "scheme_registered", lambda: bool(state))
    monkeypatch.setattr(desktop, "register_scheme", lambda on: did.append(on) or on)
    assert (be.locations["linksRegistered"], be.locations["linksEveryone"]) == (bool(state), state == "everyone")
    be.registerLinks(False)
    assert did == ([] if state == "everyone" else [False])


# PR #1085's review, P1-2. The handler's entry is written whole or refused since #723 and #686 (a full disk; an
# AppKata at a path no entry can hold), each an OSError, and Settings' switch was the one caller that caught none:
# the error left the slot, the switch stayed as it was clicked with no handler registered, and nothing was said or
# audited. How it slipped past: the slot's tests gave it a register_scheme that answers. The class is a slot that
# lets an error out, which in Qt is nothing said. So it is caught and said, as start at login's is, the Audit gets
# no line for a change that didn't happen, and Settings reads again what is registered.
@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("error, said", [(OSError(28, "No space left on device"), "No space left on device"),
                                         (OSError("'/opt/a\"b' has a quote or a line break in it, which a menu entry can't start"),
                                          "'/opt/a\"b' has a quote or a line break in it, which a menu entry can't start")])
def test_settings_switch_for_links_says_an_entry_it_couldnt_write_and_shows_what_is_registered(be, on, error, said, monkeypatch):
    from appkata_core import desktop
    toasts, read_again = [], []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.prefsChanged.connect(lambda: read_again.append(be.locations["linksRegistered"]))

    def refuses(want):
        raise error
    monkeypatch.setattr(desktop, "scheme_state", lambda: "" if on else "me")
    monkeypatch.setattr(desktop, "scheme_registered", lambda: not on)       # as it was before the click, and still is
    monkeypatch.setattr(desktop, "register_scheme", refuses)
    lines = be.db.one("SELECT COUNT(*) AS n FROM audit")["n"]
    be.registerLinks(on)                                        # it raised from here
    assert wait(lambda: toasts), "the switch said nothing of the entry it couldn't write"
    assert toasts == [("error", f"appkata:// links not changed: {said}")]
    assert read_again == [not on] and be.db.one("SELECT COUNT(*) AS n FROM audit")["n"] == lines


# PR #1085's review, P1-8 (CR1, #977), the walk thru of Dec 31, item 3, and the owner's model of two facts (approved
# 11:47 PM). What AppKata learns of an installer that decides for itself who it installs for was kept in the install's
# record alone, which an uninstall deletes (P1-8); then as one word, "everyone", which couldn't say the other way
# round; then as a map of what was seen, {the scope asked for: the scope installed for}, from which each reader drew
# its own conclusion ("only for"), and the review's one line of two values said that conclusion. How it slipped past:
# each round asked of the one case it had met. The class is a conclusion kept, or drawn by each reader, where the
# facts are two. So what is kept is the two facts, Install for me and Install for everyone, each yes, no or not
# recorded; an install sets them, the latest over an earlier one; and every reader reads those: the row's warnings,
# where it starts, what an install with no dialog asks for, and the review's lines. tests/test_windows.py has what a
# run reports.
def scope_cards(be, version="1.0"):
    """The plan's release cards by file name, each as (its scopes, its row's warnings, where its row starts)."""
    return {c["name"]: (c["scopes"], c["scopeNotes"], c["scopeStart"]) for c in be._plan(URL, version)["cards"]}


@pytest.fixture
def scope_installs(be, monkeypatch):
    """Installs that place nothing: each is kept as (the file, the scope its installer is asked for), and ends with
    the record `scope_installs.rec`. `scope_installs.run(how)` makes one and waits for what it says."""
    from appkata_core import install

    class Installs(list):
        rec = {"scope": "me"}
    got, toasts = Installs(), []
    be.toast.connect(lambda kind, text: toasts.append(text))

    def install_(db, app, asset, kind, *a, **k):
        assert "installerScope" not in app                      # (nothing is told to an install: it asks for the scope it is given)
        got.append((asset.name, k["portable"].scope))
        return dict(got.rec)

    def run(start):
        del toasts[:]
        start()
        assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
        be.reload()                                             # (as the install's own refresh does, once the event loop runs it)
        return list(toasts)
    monkeypatch.setattr(install, "install", install_)
    got.run = run
    return got


# #1104 (pass 3 of #1096's review, question 1: A): an installer that decides its scope itself, which can't be asked,
# is recorded as what it installed for, and the app's option follows it, so the next install asks for what is installed.
# (#1096 held this at the end of its test of `installerScope`, the one thing AppKata kept of an installer that can be
# asked; #1107 replaced that with the two facts of `installFor`, tested below, so this has a test of its own since
# #1107 was stacked on #1096. Nothing is kept of this installer but the scope: it was asked for none.)
def test_an_installer_that_decides_its_scope_itself_sets_the_apps_option_to_what_it_installed_for(be, scope_installs):
    source(be, release("1.0", APPIMAGE))
    assert be.portable().scope == "me"
    scope_installs.rec = {"installer": "nsis", "scope": "everyone"}
    scope_installs.run(lambda: be.installWith(URL, answer(be._plan(URL, "1.0")["cards"][0])))
    kept = be._install_settings(URL)
    assert scope_installs == [(APPIMAGE, "me")] and kept["scope"] == "everyone"
    assert "installerScope" not in kept and "installFor" not in kept and be._install_for_here(URL) == {}


# CR1 #1127: ...and Install options then says so. The plan names what the installed app's own installer installed
# for (`installedFor`), which the dialog's Install for row shows as "Installed for everyone by its installer" where
# it said "Only you can use it. No administrator rights are needed." of every such installer (test_dialog_contract.py
# opens the dialog on each case). Only an installer that decides is named: one that was asked has the row's choice.
@linux_files
@pytest.mark.parametrize("record, says", [({"installer": "nsis", "scope": "everyone"}, "everyone"), ({"installer": "nsis", "scope": "me"}, "me"),
                                          ({"installer": "inno", "scope": "everyone"}, ""), ({"installer": "msi", "scope": "everyone"}, "")],
                         ids=["decides, for everyone", "decides, for you", "asked (Inno Setup)", "asked (.msi)"])
def test_the_plan_of_an_installed_app_names_what_an_installer_that_decides_installed_for(be, windows, record, says):
    from appkata_core import windows as win
    setup = win_files("1.0")[0]
    source(be, release("1.0", setup))
    assert be._plan(URL, "1.0")["windows"]["installedFor"] == ""            # not installed: nothing is recorded
    assert be._plan(URL, "1.0")["windows"]["notes"] == win.install_for_notes()
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "msi" if record["installer"] == "msi" else "exe", json.dumps(record), now()))
    be.reload()
    assert be._app(URL)["installed"] and be._install_record(URL)["scope"] == record["scope"]
    for plan in (be._plan(URL, "1.0"), be.planFor(URL)):                    # (Install options… opens on planFor's)
        assert plan["windows"]["installedFor"] == says


def test_one_run_of_an_installer_sets_the_facts_it_showed_by_the_four_rules():
    from appkata_core.windows import install_facts
    assert install_facts("me", "me") == {"me": True}                                    # asked Just me, got just me
    assert install_facts("me", "everyone") == {"me": False, "everyone": True}           # asked Just me, got everyone
    assert install_facts("everyone", "everyone") == {"everyone": True}                  # asked Everyone, got everyone
    assert install_facts("everyone", "me") == {"everyone": False, "me": True}           # asked Everyone, got just me
    for asked, got in (("", "me"), ("me", ""), ("all", "me"), ("me", "all"), (None, None)):
        assert install_facts(asked, got) == {}, (asked, got)


@linux_files
def test_the_two_facts_this_computer_recorded_of_an_installer_are_kept_with_the_apps_options_and_decide_the_rows_warnings(be, windows, scope_installs,
                                                                                                                         monkeypatch):
    import appkata_core.platform as platform
    setup, archive = win_files("1.0")
    source(be, release("1.0", setup, archive))
    both, nothing = ["me", "everyone"], (["me", "everyone"], {}, "me")
    assert scope_cards(be) == {archive: nothing, setup: nothing} and be._install_for_here(URL) == {}
    cards = {c["name"]: c for c in be._plan(URL, "1.0")["cards"]}
    # asked for Just me, it installed for everyone: said, both facts recorded, and the app's option follows what is installed
    scope_installs.rec = {"scope": "everyone", "installerDid": {"me": "everyone"}}
    said = scope_installs.run(lambda: be.installWith(URL, answer(cards[setup])))
    assert scope_installs == [(setup, "me")] and said[0] == "Demo installed for everyone: its installer installs for no single account"
    assert be._install_for_here(URL) == {"me": False, "everyone": True} == be._install_settings(URL)["installFor"]
    assert be._install_settings(URL)["scope"] == "everyone" and "installerDid" not in be._install_settings(URL)
    # both choices stay; Just me has the warning, and the portable file's row has none
    warned = {"me": "This installer installed for everyone when asked for just you"}
    assert scope_cards(be) == {archive: (both, {}, "everyone"), setup: (both, warned, "everyone")}
    # with nobody's choice left (the options reset, the app not installed) the row starts on the choice with no warning,
    # and an install that shows no dialog asks for it; the portable file goes where Settings says
    saved = be._install_settings(URL)
    be._set_install_settings(URL, {"installFor": saved["installFor"]})
    be.reload()
    assert scope_cards(be) == {archive: (both, {}, "me"), setup: (both, warned, "everyone")}
    plan = be._plan(URL, "1.0")
    assert "scope" not in plan["reasons"] and [c["scopeWhy"] for c in plan["cards"]] == ["", ""]    # (this computer's record opens no dialog)
    del scope_installs[:]
    scope_installs.rec = {"scope": "everyone", "installerDid": {"everyone": "everyone"}}
    scope_installs.run(lambda: be._install(URL, "", cards[setup]))
    assert scope_installs == [(setup, "everyone")] and be._install_for_here(URL) == {"me": False, "everyone": True}
    # they outlive an uninstall, which deletes the install's record (P1-8)
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "exe", json.dumps({"installer": "inno", "scope": "everyone"}), now()))
    be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    be.reload()
    assert be._install_for_here(URL) == {"me": False, "everyone": True} and scope_cards(be)[setup][1] == warned
    # the choice with the warning can still be picked: the installer is asked for it, and what it does now is recorded
    # over what was recorded before (the latest install wins)
    del scope_installs[:]
    scope_installs.rec = {"scope": "me", "installerDid": {"me": "me"}}
    said = scope_installs.run(lambda: be.installWith(URL, answer(cards[setup])))
    assert scope_installs == [(setup, "me")] and not [t for t in said if "installed for" in t]
    assert be._install_for_here(URL) == {"me": True, "everyone": True} and scope_cards(be)[setup][1] == {}
    # the other way round: asked for everyone, it installed for one account
    del scope_installs[:]
    scope_installs.rec = {"scope": "me", "installerDid": {"everyone": "me"}}
    said = scope_installs.run(lambda: be.installWith(URL, {**answer(cards[setup]), "scope": "everyone"}))
    assert scope_installs == [(setup, "everyone")] and said[0] == "Demo installed for you only: its installer doesn't install for everyone"
    assert be._install_for_here(URL) == {"me": True, "everyone": False} and be._install_settings(URL)["scope"] == "me"
    assert scope_cards(be)[setup][1] == {"everyone": "This installer installed for just you when asked for everyone"}
    # a run that reports nothing (an entry it didn't write, a kind that can't be asked) changes nothing kept
    scope_installs.rec = {"scope": "me"}
    scope_installs.run(lambda: be.installWith(URL, answer(cards[setup])))
    assert be._install_for_here(URL) == {"me": True, "everyone": False}
    # ...and with the record a real installer leaves (#1107's review, P4-30; PR #1085's P1-17): an Inno Setup asked for
    # Just me, whose run left its Uninstall entry for everyone untouched, so the record names the installer and that
    # entry's scope and reports nothing done. The merge put #1096's branch, which makes the scope of an installer that
    # can't be asked the app's option, on this road, and the stand-in record above has no `installer`, so it never got
    # there: an Inno Setup can be asked, and the app's option stays the one asked for
    assert be._install_settings(URL)["scope"] == "me"
    scope_installs.rec = {"installer": "inno", "scope": "everyone", "entry": {"key": "Demo_is1", "hive": "HKLM"}}
    said = scope_installs.run(lambda: be.installWith(URL, answer(cards[setup])))
    assert be._install_settings(URL)["scope"] == "me" and be._install_for_here(URL) == {"me": True, "everyone": False}
    assert not [t for t in said if "installed for" in t]
    # the recorded facts are what a saved review says of the app, as Windows' two lines; nothing on another system, and
    # nothing of a fact that isn't recorded here
    me, everyone = trustfile_keys()
    data = be.reviewData(URL)["installSettings"]
    assert (data[me], data[everyone]) == (True, False)
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(platform, "OS", "linux")
        assert me not in be.reviewData(URL)["installSettings"] and everyone not in be.reviewData(URL)["installSettings"]
    be._set_install_settings(URL, {"installFor": {"everyone": True}})
    be.reload()
    data = be.reviewData(URL)["installSettings"]
    assert data[everyone] is True and me not in data and scope_cards(be)[setup] == nothing
    # a warning on both (a record made by hand: no install leaves it) starts the row where Settings has it
    be._set_install_settings(URL, {"installFor": {"me": False, "everyone": False}})
    be.reload()
    assert scope_cards(be)[setup][1].keys() == {"me", "everyone"} and scope_cards(be)[setup][2] == "me"
    be._prefs["installFor"] = "everyone"
    assert scope_cards(be)[setup][2] == "everyone"
    be._prefs["installFor"] = "me"
    be._set_install_settings(URL, {"installFor": {"me": "no", "us": True, "everyone": True}})     # (an edited row: only the two facts, yes or no)
    assert be._install_for_here(URL) == {"everyone": True}
    be._set_install_settings(URL, {"installFor": ["me"], "installerDid": {"me": "everyone"}})       # (and the map it replaces is read by nothing)
    assert be._install_for_here(URL) == {} and scope_cards(be)[setup] == nothing


def trustfile_keys():
    from appkata_core import trustfile
    return trustfile.INSTALL_FOR["me"], trustfile.INSTALL_FOR["everyone"]


# The walk thru of Dec 31, items 43 (C) and 3, and the model of two facts. What is learned of an installer stayed on
# the computer that learned it, so each reader of a review met it anew; then a followed Trust's line replaced the
# row's two choices with one line and moved an install that shows no dialog, so an installer was started with
# administrator rights on a Trust's word with nothing naming the Trust (#1107's review, question 2). How it slipped
# past: the line was built as the learned fact's twin, and what is one's own to act on unasked is not another's. The
# class is a stranger's claim acted on as one's own. So a review's lines warn and move where the row starts, in the
# Trust's name; the dialog opens where that changes an install that would show none; and a fact this computer recorded
# is the one that counts.
@linux_files
def test_a_reviews_install_for_lines_warn_of_a_choice_in_the_trusts_name_and_open_the_dialog_where_they_move_the_start(be, windows, scope_installs,
                                                                                                                       tmp_path, monkeypatch):
    import appkata_core.platform as platform
    import reqdocs
    from appkata_core import catalog, trustfile
    me, everyone = trustfile_keys()
    setup = win_files("1.0")[0]
    source(be, release("1.0", setup))                           # one file: an install of it shows no dialog
    both = ["me", "everyone"]
    plans, quick = [], []
    be.installPlan.connect(plans.append)
    be._planned.connect(quick.append)

    def plan():
        p = be._plan(URL, "1.0")
        return p["ask"], p["reasons"], p["cards"][0]["scopeWhy"], (p["cards"][0]["scopes"], p["cards"][0]["scopeNotes"], p["cards"][0]["scopeStart"])
    assert plan() == (False, [], "", (both, {}, "me")) and me not in be.reviewData(URL)["installSettings"]
    # a Trust's review says the installer doesn't install for one account: Just me has the warning, in the Trust's name,
    # the row starts on Everyone, and the dialog opens (the reason is the tooltip of the icon on the choice, #1160)
    desk = reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n")
    not_me = "Desk says this installer doesn't install only for you"
    assert plan() == (True, ["scope"], not_me, (both, {"me": not_me}, "everyone"))
    assert be._recommended(URL) == {}                           # (a fact is no option)
    be.install(URL)
    assert wait(lambda: plans or quick) and len(plans) == 1 and quick == [] and scope_installs == []
    assert plans[0]["reasons"] == ["scope"] and plans[0]["cards"][0]["scopeWhy"] == not_me
    # a fact that is "yes" warns of nothing, and moves nothing
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): yes\n- Install for everyone (windows): yes\n")
    assert plan() == (False, [], "", (both, {}, "me"))
    # ...and the other fact: it starts where Settings has it, so nothing is moved and no dialog is needed
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for everyone (windows): no\n")
    not_all = "Desk says this installer doesn't install for everyone"
    assert plan() == (False, [], "", (both, {"everyone": not_all}, "me"))
    be._prefs["installFor"] = "everyone"                        # (Settings' Install apps for: Everyone)
    assert plan() == (True, ["scope"], not_all, (both, {"everyone": not_all}, "me"))
    # both facts "no": a warning on each, the row where Settings has it, and no dialog for it, since nothing moved
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n- Install for everyone (windows): no\n")
    assert plan() == (False, [], "", (both, {"me": not_me, "everyone": not_all}, "everyone"))
    be._prefs["installFor"] = "me"
    assert plan() == (False, [], "", (both, {"me": not_me, "everyone": not_all}, "me"))
    # a later version review's line with no value ends the fact from its version on (Q2-4, #1114)
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n\n## Demo[0.9]\n\n### Demo[0.9]::Settings\n\n"
                                      "- Install for me (windows):\n")
    assert plan() == (False, [], "", (both, {}, "me"))
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n")
    # the user's own review says it as theirs, and it is told by being theirs, never by a name: a followed Trust named
    # "you" says it under that name (#1107's review, P2-2: it read "Your review says", a stranger's word as the user's)
    mine = reviews_over_versions(be, "Mine", "## Demo::Settings\n\n- Install for me (windows): no\n", own=1)
    assert plan()[3] == (both, {"me": "Your review says this installer doesn't install only for you"}, "everyone")
    assert be._install_for_told(URL) == ({"me": False}, "you", True)
    be.db.x("DELETE FROM reviews WHERE trust_id=?", (mine,))
    be.db.x("DELETE FROM trusts WHERE id=?", (mine,))
    you = reviews_over_versions(be, "you", "## Demo::Settings\n\n- Install for me (windows): no\n", score=5)
    assert be._install_for_told(URL) == ({"me": False}, "you", False)
    named_you = "you says this installer doesn't install only for you"
    assert plan() == (True, ["scope"], named_you, (both, {"me": named_you}, "everyone"))
    be.db.x("DELETE FROM reviews WHERE trust_id=?", (you,))
    be.db.x("DELETE FROM trusts WHERE id=?", (you,))
    be.reload()
    # a line for another platform, or from a Trust that is off, means nothing; and nothing on another system
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (linux): no\n- Install for everyone (macos): no\n")
    assert plan() == (False, [], "", (both, {}, "me"))
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n")
    be.db.x("UPDATE trusts SET enabled=0")
    be.reload()
    assert plan() == (False, [], "", (both, {}, "me"))
    be.db.x("UPDATE trusts SET enabled=1")
    be.reload()
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(platform, "OS", "linux")
        assert be._install_for_told(URL) == ({}, "", False)
    assert be._install_for_told(URL) == ({"me": False}, "Desk", False)
    # of two Trusts, the lines are the one's whose recommendations apply: the highest Score's, or the one picked
    reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Install for everyone (windows): no\n", score=5)
    assert plan()[3] == (both, {"everyone": "Zed says this installer doesn't install for everyone"}, "me")
    assert be._plan_picked(URL, "1.0", str(desk))["cards"][0]["scopeNotes"] == {"me": not_me}
    be.db.x("DELETE FROM reviews WHERE trust_id=(SELECT id FROM trusts WHERE name='Zed')")
    be.db.x("DELETE FROM trusts WHERE name='Zed'")
    be.reload()
    # the user's own choice for the app stands: the row starts on it, with its warning, and no dialog is forced; an
    # install asks the installer for it
    card = be._plan(URL, "1.0")["cards"][0]
    scope_installs.rec = {"scope": "me"}
    scope_installs.run(lambda: be.installWith(URL, answer(card)))     # the dialog's answer: Just me, the choice with the warning
    assert scope_installs == [(setup, "me")] and be._install_settings(URL)["scope"] == "me"
    assert plan() == (False, [], "", (both, {"me": not_me}, "me"))
    assert "installFor" not in be._install_settings(URL) and me not in be.reviewData(URL)["installSettings"]   # a line alone is not passed on
    # the pick in the dialog asks the Trust's again, over that choice
    assert be._plan_picked(URL, "1.0", str(desk))["cards"][0]["scopeStart"] == "everyone"
    # a fact this computer recorded is the one that counts: the installer did install for this account here when asked
    # to, so the Trust's "no" warns of nothing; and the fact it didn't record is still the Trust's
    del scope_installs[:]
    scope_installs.rec = {"scope": "me", "installerDid": {"me": "me"}}
    scope_installs.run(lambda: be.installWith(URL, answer(card)))
    be._set_install_settings(URL, {"installFor": be._install_for_here(URL)})
    be.reload()
    assert be._install_for_here(URL) == {"me": True} and plan() == (False, [], "", (both, {}, "me"))
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n- Install for everyone (windows): no\n")
    assert plan() == (False, [], "", (both, {"everyone": not_all}, "me"))
    # ...and a "no" recorded here stands over a Trust's "yes", in this computer's own words
    be._set_install_settings(URL, {"installFor": {"me": False, "everyone": True}})
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): yes\n- Install for everyone (windows): no\n")
    assert plan() == (False, [], "", (both, {"me": "This installer installed for everyone when asked for just you"}, "everyone"))
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n")
    # an app that is installed starts on the scope it is installed for, whatever is believed, and its update with no
    # dialog asks for that scope: under the Trust's line, and under this computer's own record (#1107's review, P2-6:
    # nothing ran an install with no dialog of an installed app, and a mutant that let the record move it passed)
    for kept in ({}, {"installFor": {"me": False, "everyone": True}}):
        be._set_install_settings(URL, kept)
        be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
                (URL, "Demo", "1.0", "exe", json.dumps({"installer": "inno", "scope": "me", "entry": {"hive": "HKCU"}}), now()))
        be.reload()
        notes = {"me": "This installer installed for everyone when asked for just you"} if kept else {"me": not_me}
        assert plan() == (False, [], "", (both, notes, "me")), kept
        del scope_installs[:], plans[:], quick[:]
        scope_installs.rec = {"scope": "me"}
        scope_installs.run(lambda: be._install(URL, ""))
        assert scope_installs == [(setup, "me")] and plans == [] and quick == [], kept
        be.db.x("DELETE FROM installs WHERE url=?", (URL,))
        be.reload()
    # what this computer recorded is written into the user's review when they save it, as Windows' two lines
    be.db.x("DELETE FROM reviews")
    be._set_install_settings(URL, {"kind": "exe", "file": setup, "exeKind": "inno", "installFor": {"me": False, "everyone": True}})
    be.reload()
    assert be._install_for_told(URL) == ({}, "", False)
    data = be.reviewData(URL)["installSettings"]
    assert (data[me], data[everyone]) == (False, True)
    path = tmp_path / "AppKata.md"
    path.write_text("")
    be._prefs["reviewPath"] = str(path)
    monkeypatch.setattr(threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(sync, "sync_own", lambda *a, **k: None)
    monkeypatch.setattr(sync, "own_trust", lambda *a, **k: None)
    be.saveReview(URL, [], 4, None, "Compares files.", False, False)
    written = path.read_text()
    assert "\n- Install for me (windows): no\n- Install for everyone (windows): yes\n" in written + "\n"
    read = trustfile.parse(written)
    assert read.warnings == [] and trustfile.resolve_settings(read.settings["Demo"], "windows")[me] is False
    assert trustfile.resolve_settings(read.settings["Demo"], "windows")[everyone] is True
    assert me not in trustfile.resolve_settings(read.settings["Demo"], "linux")
    # the dialog: both choices always, the icon and its words as text, and no line of its own for the reason (#1160)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    assert 'model: root.scopes.length > 1 ? [["me", "Just me"], ["everyone", "Everyone on this computer"]] : []' in qml
    assert 'Icon { objectName: "scopeWarning"; visible: scopePill.note !== ""; name: "warn"' in qml
    assert "scopeWhy" not in qml and "Check who it is installed for" not in qml
    assert 'contentItem: Text { objectName: "scopeNote"; textFormat: Text.PlainText; text: scopePill.note' in qml
    rule = " ".join(reqdocs.item("R15.7.2").split())
    assert ("AppKata keeps two facts of such an installer with the app's options, also once the app has been uninstalled: **Install for "
            "me** and **Install for everyone**, each yes, no or not recorded.") in rule
    assert ("asked for Just me and installed for one account, Install for me is yes; asked for Just me and installed for everyone, "
            "Install for me is no and Install for everyone is yes; asked for Everyone and installed for everyone, Install for everyone "
            "is yes; asked for Everyone and installed for one account, Install for everyone is no and Install for me is yes. The latest "
            "install's facts stand over those recorded before.") in rule
    assert ("Both choices stay in the row, and one whose fact is no has a warning icon whose tooltip says why: "
            "\"This installer installed for everyone when asked for just you\", or \"This installer installed for just you when asked "
            "for everyone\".") in rule
    assert ("A review's line never moves an install that shows no dialog: the dialog opens instead (R4.9.1), so the warning and the "
            "Trust's name are seen before Windows' prompt for administrator rights. And this computer's facts stand over a review's: "
            "a fact recorded here, yes or no, is the one that counts.") in rule
    assert "Installs for" not in rule
    # R15.4.1 says both halves: a review's lines move the row, this computer's record also the install with no dialog (P2-4)
    assert ("a review's Install for me and Install for everyone lines warn of a choice and decide where the row starts, and what this "
            "computer recorded of an installer does too and is also what an install with no dialog asks for (R15.7.2)."
            in " ".join(reqdocs.item("R15.4.1").split()))
    assert ("And on Windows it asks where a review's Install for me or Install for everyone line moved who the file's installer is "
            "installed for (R15.7.2)" in " ".join(reqdocs.item("R4.9.1").split()))
    r491 = " ".join(reqdocs.item("R4.9.1").split())
    assert "has a warning icon whose tooltip says" in r491 and "No line elsewhere in the dialog repeats them." in r491 and "Check who it is installed for" not in r491


# PR #1107's review, P2-3. Where the row starts and what an install with no dialog asks the installer for were two
# computations, which differed where both choices had a warning: the install asked for a choice whose warning, a
# Trust's, was never on screen. How it slipped past: each was tested by the cases its own comment named. The class is
# one decision made in two places. So one function decides both (Backend._scope_of), and this holds its invariant
# over every case: wherever the plan opens no dialog, the installer is asked for the choice the row starts on; and
# wherever it is asked for another, the plan opens the dialog, with the review's words for the choice it moved from.
@linux_files
def test_wherever_the_plan_opens_no_dialog_an_install_asks_the_installer_for_the_choice_the_row_starts_on(be, windows, scope_installs):
    import itertools
    setup = win_files("1.0")[0]
    source(be, release("1.0", setup))
    other = {"me": "everyone", "everyone": "me"}
    line = {True: "yes", False: "no"}
    seen = set()
    for here_me, here_all, told_me, told_all, settings in itertools.product((None, True, False), (None, True, False), (None, True, False),
                                                                              (None, True, False), ("me", "everyone")):
        case = (here_me, here_all, told_me, told_all, settings)
        here = {k: v for k, v in (("me", here_me), ("everyone", here_all)) if v is not None}
        told = "".join(f"- Install for {k} (windows): {line[v]}\n" for k, v in (("me", told_me), ("everyone", told_all)) if v is not None)
        be._prefs["installFor"] = settings
        be._set_install_settings(URL, {"installFor": here} if here else {})
        reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Trust: 4\n" + told)
        plan = be._plan(URL, "1.0")
        card = plan["cards"][0]
        # what this computer's record alone leaves: the choice it doesn't warn of, else Settings'
        no_here = [k for k in ("me", "everyone") if here.get(k) is False]
        silent = other[no_here[0]] if len(no_here) == 1 else settings
        del scope_installs[:]
        scope_installs.rec = {"scope": silent}
        scope_installs.run(lambda: be._install(URL, "", card))
        assert scope_installs == [(setup, silent)], case
        if plan["ask"]:
            assert plan["reasons"] == ["scope"] and card["scopeStart"] == other[silent] and card["scopeWhy"] == card["scopeNotes"][silent], case
            assert card["scopeWhy"].startswith("Desk says "), case
        else:
            assert card["scopeStart"] == silent and card["scopeWhy"] == "", case
        # the row never starts on its one warned choice, and a fact recorded here is never warned of in a Trust's name
        assert len(card["scopeNotes"]) != 1 or card["scopeStart"] not in card["scopeNotes"], case
        assert not [k for k, words in card["scopeNotes"].items() if k in here and words.startswith("Desk says ")], case
        seen.add((plan["ask"], card["scopeStart"] == settings))
    assert seen == {(False, True), (False, False), (True, False)}


# PR #1107's review, P1-1 and its question 4 (the owner's design of Dec 31, 7:32 PM). A Trust's recommended options
# were read by three readers with two rules: the catalog took them from the review that applies to the installed
# version (R10.3.5), and the install dialog's starting values, an install that shows no dialog and the new Installs
# for line took each Trust's newest review, whatever version was installed. So a line a reviewer wrote for 3.0 (its
# installer changed there) decided how 1.0 was installed, pinned, held or offered: its menu entry, the file taken,
# and an installer started with administrator rights. And each option came from the first Trust that set it, so
# the values a dialog showed were nobody's set. How it slipped past: every test of a recommended option has one
# review of the app and no version review. The class is one fact read by rules of each reader's own; so there is
# one rule (catalog.options_version: the version being installed, else the installed one, else the newest review)
# and one Trust whose recommendations apply (catalog.reviewer: the one picked in the dialog's "Settings recommended
# by", else yours, else the highest Score's), and this holds every reader to both.
def reviews_over_versions(be, name, text, score=3, own=0):
    """The Trust `name`'s reviews of Demo, the app's and each version's, as a sync stores them: `text` follows the
    file's table. Returns the Trust's id."""
    from appkata_core import trustfile
    read = trustfile.parse(f"| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| Demo | {URL} | foss | 4 | 4 |\n\n# Demo\n\n{text}")
    assert read.warnings == [], read.warnings
    row = be.db.one("SELECT id FROM trusts WHERE name=?", (name,))
    tid = row["id"] if row else be.db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)",
                                        (f"https://example.org/{name.lower()}", name, own, "abc", score)).lastrowid
    be.db.x("DELETE FROM reviews WHERE url=? AND trust_id=?", (URL, tid))
    be.db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, URL, "Demo", json.dumps(read.settings["Demo"])))
    be.reload()
    return tid


def win_files(v):
    return f"tool-{v}-setup.exe", f"tool-{v}-win-x64.zip"


@linux_files
def test_a_trusts_options_are_read_at_the_version_being_installed_by_the_plan_the_install_and_the_catalog(be, windows, monkeypatch):
    import reqdocs
    from appkata_core import catalog, install
    files = win_files
    source(be, *(release(v, *files(v)) for v in ("3.0", "2.0", "1.0")))
    reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Command link: no\n\n"
                                      "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- App menu: no\n- Download filter (windows): `setup`\n"
                                      "- Install for me (windows): no\n")
    for v in ("1.0", "2.0"):                                    # the app review's options, which say nothing of 3.0's lines
        assert be._recommended(URL, v) == {"settings": {"commandLink": False}, "by": "Desk"}, v
        plan = be._plan(URL, v)
        assert [c["name"] for c in plan["candidates"]] == [files(v)[1], files(v)[0]], v                  # no filter: both files
        assert (plan["portable"]["appMenu"], plan["portable"]["commandLink"]) == (True, False), v
        assert "installForMe" not in catalog.recommended_for(be.db, URL, "windows", v)[0], v
        assert catalog.source_at(be.db, URL, v, "windows", "x86_64")["assetFilter"] == "", v
    assert be._recommended(URL, "3.0") == {"settings": {"commandLink": False, "appMenu": False, "assetFilter": "setup"}, "by": "Desk"}
    plan = be._plan(URL, "3.0")
    assert [c["name"] for c in plan["candidates"]] == [files("3.0")[0]] and plan["portable"]["appMenu"] is False
    assert catalog.recommended_for(be.db, URL, "windows", "3.0")[0]["installForMe"] is False
    # P1-1 itself: the Install for me line of the 3.0 review says nothing of 1.0's installer, and opens no dialog for it
    assert be._install_for_told(URL, "1.0") == ({}, "Desk", False) and be._install_for_told(URL, "3.0") == ({"me": False}, "Desk", False)
    assert scope_cards(be, "1.0")[files("1.0")[0]] == (["me", "everyone"], {}, "me") and "scope" not in be._plan(URL, "1.0")["reasons"]
    assert scope_cards(be, "3.0")[files("3.0")[0]] == (["me", "everyone"], {"me": "Desk says this installer doesn't install only for you"}, "everyone")
    assert "scope" in be._plan(URL, "3.0")["reasons"]
    # with no version named: the newest review's while nothing is installed, as the catalog's row has them...
    assert be._recommended(URL)["settings"]["appMenu"] is False and be._app(URL)["sourceSettings"]["assetFilter"] == "setup"
    assert be._app(URL)["asset"]["name"] == files("3.0")[0]
    # ...and an install of an older version takes that version's file and options, with no dialog too
    toasts, given = [], []
    be.toast.connect(lambda kind, text: toasts.append(text))

    def install_(db, app, asset, kind, *a, **k):
        given.append((asset.name, k["portable"].app_menu, bool(k["portable"].command_dir)))
        return {"scope": "me"}
    monkeypatch.setattr(install, "install", install_)
    be._install(URL, "1.0")
    assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
    assert given == [(files("1.0")[1], True, False)]
    # once 1.0 is installed, its review's options are the app's: the row's, the dialog's with no version named,
    # and the file of the update offered is chosen by the options of the version that update installs
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "zip", json.dumps({"scope": "me"}), now()))
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    be.reload()
    app = be._app(URL)
    assert app["installed"] == "1.0" and app["updateTo"] == "3.0" and app["sourceSettings"]["assetFilter"] == ""
    assert be._recommended(URL) == {"settings": {"commandLink": False}, "by": "Desk"}
    assert app["asset"]["name"] == files("3.0")[0]
    assert [c["name"] for c in be.planFor(URL)["candidates"]] == [files("3.0")[0]]
    rule = " ".join(reqdocs.item("R4.3.1.6").split())
    assert ("That Trust's options are read from its review that applies to the version being installed (R10.3.5); where none is "
            "being installed, to the installed version, else from its newest review. **Install options…** of an app with an update "
            "waiting, or held by the minimum age, reads them for the version that update would install, every value of the dialog "
            "alike (R4.9.5); with neither it reads them for the installed version, as the app's row does.") in rule


# #1107's review, P3-9 and P3-31: Install took any options row as the dialog's saved answer and installed the default
# file with no dialog. A row holds more than answers: this computer's record of an installer (kept after an
# uninstall), and a sandbox saved from the card of a first install that was then cancelled. How it slipped past: the
# test of the saved choice used rows an answer leaves. The class is a record read by its presence, not its content.
@linux_files
def test_install_plans_and_asks_for_an_app_whose_options_hold_nothing_the_dialog_answered(be, monkeypatch):
    source(be, release("1.0", APPIMAGE, TARBALL))
    planned, direct = [], []
    monkeypatch.setattr(be, "_install", lambda url, version, *a, **k: direct.append(version))
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: planned.append(version) or {"url": url, "cards": [], "ask": True, "reasons": ["both"]})
    asked = []
    be.installPlan.connect(asked.append)
    for kept in ({"installFor": {"everyone": True}}, {"sandbox": {"template": "strict", "overrides": {}}, "sandboxReviewSeen": None},
                 {"sandboxAnswered": {"trust": 1}}, {}):
        be._set_install_settings(URL, kept)
        be.reload()
        del planned[:], asked[:]
        be.install(URL)
        assert wait(lambda: asked, 30), f"no plan came for an app whose options are {kept}"
        assert planned == ["1.0"] and direct == [] and asked[0]["reasons"] == ["both"], kept
    # an answer of the dialog's is a saved choice: installed with no plan, as before
    for kept in ({"kind": "appimage", "file": APPIMAGE}, {"appMenu": False}, {"installFor": {"everyone": True}, "scope": "everyone"}):
        be._set_install_settings(URL, kept)
        be.reload()
        del planned[:], direct[:]
        be.install(URL)
        assert direct == [""] and planned == [], kept


# #1107's review, P3-23: since Q2-5 a Trust's channel lines are those of the one Trust whose recommendations apply.
# An app already installed through a Trust's Flatpak line then lost its link, unsaid, when another Trust became
# that one: App Detail's channel list, Install options…' card with its Updates choice, and the sync's link check all
# read `links`, which had nothing, while updates went on through the install record. How it slipped past: Q2-5
# decided whose line links a new card, and no test had an app installed through one. The installed channel is a
# link of its own now, the record's.
@linux_files
def test_an_app_installed_through_a_trusts_channel_line_stays_linked_when_another_trust_becomes_the_recommender(be, monkeypatch):
    import reqdocs
    from appkata_core import appstream, channels
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    source(be, release("1.0", APPIMAGE))
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Flatpak: org.example.Bob\n- Debian package: demo-bob\n", score=4)

    def linked(mgr="apt"):
        return {k: (l.value, l.remote if k == "flatpak" else l.manager, l.source, l.via) for k, l in channels.links(be.db, URL, None, mgr).items()}
    assert linked() == {"flatpak": ("org.example.Bob", "flathub", "trust", "Bob"), "package": ("demo-bob", "apt", "trust", "Bob")}
    # installed from the Flatpak card; then the user writes a review of their own, which has no channel line:
    # theirs is the one whose recommendations apply, and Bob's lines are read no more
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "flatpak", json.dumps({"channel": "flatpak", "flatpak": "org.example.Bob", "remote": "flathub"}), now()))
    reviews_over_versions(be, "Mine", "## Demo::Settings\n\n- App menu: yes\n", own=1)
    assert channels._trusts_for(be.db, URL)[0]["flatpak"] == ""
    assert linked() == {"flatpak": ("org.example.Bob", "flathub", "installed", "")}, "the installed Flatpak lost its link"
    # P4-19, with the owner's question Q4-7 (A): Source settings' placeholder says where that link comes from, as it
    # does of a Trust's. It read "org.example.Bob · unchecked", with nothing named, as soon as the app was installed
    hint = be.sourceSettings(URL)["flatpakHint"]
    assert (hint["found"], hint["from"]) == ("org.example.Bob", "the installed copy"), hint
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "SourceSettingsDialog.qml"), encoding="utf-8") as f:
        assert 'return h.found + (h.from ? " · from " + h.from : "")' in f.read()
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        assert "card.c.source === \"installed\" ? \"The installed copy's link\" : \"The link\"" in f.read()
    assert ('"· from the installed copy" for the link the app was installed through, R16.1.3' in " ".join(reqdocs.item("R2.6.7").split())
            and "\"The installed copy's link: its build comes from github.com/someone/fork\"" in " ".join(reqdocs.item("R16.1.4").split()))
    # ...a package install keeps its own too, by the manager it was installed with; and the user's own link stands first
    be.db.x("UPDATE installs SET kind='package', record=? WHERE url=?", (json.dumps({"channel": "package", "package": "demo-bob", "manager": "apt"}), URL))
    assert linked() == {"package": ("demo-bob", "apt", "installed", "")} == linked(mgr="")
    be.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"package": "demo-mine"}), URL))
    assert linked() == {"package": ("demo-mine", "apt", "you", "")}
    be.db.x("UPDATE sources SET settings='{}' WHERE url=?", (URL,))
    # an install from a release file, or a record that can't be read, links nothing
    for record in (json.dumps({"scope": "me"}), "not json", json.dumps(["flatpak"]), json.dumps({"channel": "flatpak"})):
        be.db.x("UPDATE installs SET kind='appimage', record=? WHERE url=?", (record, URL))
        assert linked() == {}, record
    rule = " ".join(reqdocs.item("R16.1.3").split())
    assert ("2. The channel the app is installed through, as its install recorded it: an app installed from a Flatpak or a package stays "
            "linked to it, whoever's line linked it then.") in rule


# #1107's review, P3-33: the dialog's answer recorded the reviews' sandbox suggestion "the user chose knowing" with no
# version set, so the installed version's, while the dialog had shown the plan's version's (round 2 moved the dialog
# and not this line). Where a Trust's Sandbox line differs by version the two differ, and the review badge greeted
# the user at once after the install they had answered. The class is P1-1's again: one value, two readers of
# different versions.
@linux_files
def test_a_sandbox_chosen_in_the_dialog_is_chosen_knowing_the_suggestion_of_the_version_the_dialog_showed(be, monkeypatch):
    import sys
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    from appkata_core import catalog
    source(be, release("3.0", "demo-3.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n\n"
                                     "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Sandbox (linux): developer\n", score=4)
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)
    monkeypatch.setattr(be, "_apply_sandbox", lambda *a, **k: True)
    own = {"kind": "appimage", "file": "demo-3.0-x86_64.AppImage", "sandbox": {"template": "online-app", "overrides": {}}}

    def terms_at(version):
        with catalog.at_version(URL, version):
            return be._review_suggestion_summary(URL)

    def now_installed(version):
        be.db.x("DELETE FROM installs WHERE url=?", (URL,))
        be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
                (URL, "Demo", version, "2026-01-01T00:00:00Z", f"demo-{version}-x86_64.AppImage", "appimage", "{}", now()))
        be.reload()
    assert terms_at("1.0") != terms_at("3.0") and terms_at("1.0")[0] == "strict"
    # 1.0 installed, the update to 3.0 answered in its dialog with a sandbox of the user's own, and installed
    now_installed("1.0")
    assert be.planFor(URL)["version"] == "3.0"
    be.installWith(URL, dict(own))
    assert be._install_settings(URL)["sandboxReviewSeen"] == terms_at("3.0") and "sandboxReviewSeenAt" not in be._install_settings(URL)
    now_installed("3.0")
    assert be._review_suggestion_summary(URL) == terms_at("3.0")
    assert be.sandboxInfo(URL)["reviewBadge"] is False, "the badge greets the user after the install they answered"
    # a first install, answered in its dialog: the newest release's, which it installs
    be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    be.reload()
    be.installWith(URL, dict(own))
    assert be._install_settings(URL)["sandboxReviewSeen"] == terms_at("3.0")
    # Save alone in Install options… with the update waiting: it applies to the installed copy, so the marker is
    # the installed version's (no badge now), and the update's, which the dialog showed, is kept for after it
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    now_installed("1.0")
    be.installWith(URL, dict(own, install=False))
    kept = be._install_settings(URL)
    assert kept["sandboxReviewSeen"] == terms_at("1.0") and kept["sandboxReviewSeenAt"] == {"version": "3.0", "terms": terms_at("3.0")}
    assert be.sandboxInfo(URL)["reviewBadge"] is False
    now_installed("3.0")
    assert be.sandboxInfo(URL)["reviewBadge"] is False
    # ...and a suggestion the user was never shown still raises it
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n\n"
                                     "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Sandbox (linux): media-player\n", score=4)
    assert be.sandboxInfo(URL)["reviewBadge"] is True


# #1107's review, P4-13. How it slipped past: P3-33's test stubs the apply and ends at the Save, so the marker it
# added was only ever seen written, never undone or replaced. The class is a second key written with a choice
# that the roads which undo or replace the choice don't know; here each such road is walked, and the keys that
# go back with a failed change are one list (_SANDBOX_KEYS) that the marker is in.
@linux_files
@pytest.mark.parametrize("then", ["the change can't be written", "Use theirs", "Keep mine", "a new choice in the Sandbox dialog"])
def test_what_a_save_knew_of_the_updates_suggestion_goes_with_the_choice_it_marks(be, monkeypatch, then):
    """Demo 1.0 installed and pinned Strict, the update to 3.0 waiting, Bob's review of 3.0 says Developer. Install
    options… with a sandbox of the user's own, Save: the choice is kept "knowing 3.0's suggestion", for after the
    update. Where the Save can't be written (a full disk) the choice goes back, and the marker stayed; a later
    "Use theirs", "Keep mine" or another choice replaces the choice, and the marker stayed. After the update the
    badge then didn't come for 3.0's suggestion, which no kept choice was made knowing."""
    import sys
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    source(be, release("3.0", "demo-3.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n\n"
                                     "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Sandbox (linux): developer\n", score=4)

    def now_installed(version):
        be.db.x("DELETE FROM installs WHERE url=?", (URL,))
        be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
                (URL, "Demo", version, "2026-01-01T00:00:00Z", f"demo-{version}-x86_64.AppImage", "appimage", "{}", now()))
        be.reload()
    now_installed("1.0")
    strict = {"grants": sandbox.to_json(sandbox.resolve_template("strict")), "template": "strict"}
    be._set_install_settings(URL, {"sandboxPinned": strict})
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)
    full = [OSError(28, "No space left on device")] if then == "the change can't be written" else []
    monkeypatch.setattr(be, "_regenerate_launcher", lambda url: full[0] if full else None)
    toasts = []
    be._toast.connect(lambda kind, text: toasts.append(text))
    be.installWith(URL, {"kind": "appimage", "file": "demo-3.0-x86_64.AppImage", "install": False, "sandbox": {"template": "online-app", "overrides": {}}})
    kept = be._install_settings(URL)
    if then == "the change can't be written":
        assert toasts == ["Couldn't change the sandbox of Demo, so it runs as it did: [Errno 28] No space left on device"]
        assert kept.get("sandboxPinned") == strict and "sandbox" not in kept
    else:
        assert toasts == [] and kept["sandboxReviewSeenAt"]["version"] == "3.0"
        if then == "Use theirs":
            be.setSandbox(URL, None)
        elif then == "Keep mine":
            be.db.x("UPDATE app_settings SET install=? WHERE url=?", (json.dumps({"sandboxPinned": strict, "sandboxReviewSeenAt": kept["sandboxReviewSeenAt"]}), URL))
            be.keepSandbox(URL)
        else:
            be.setSandbox(URL, {"template": "strict", "overrides": {}})
    assert "sandboxReviewSeenAt" not in be._install_settings(URL)
    now_installed("3.0")
    if then != "a new choice in the Sandbox dialog":    # (that one is the user's own choice still, made at 1.0: 3.0's suggestion is new to it too)
        assert be._resolved_sandbox(URL)["source"] == "pinned"
    assert be.sandboxInfo(URL)["reviewBadge"] is True, "no badge for 3.0's suggestion, which no kept choice was made knowing"


# #1107's review, P4-18 (and P4-21, which the same change holds). How it slipped past: the dialog's Save was tested
# for what it sends and the plan for what it shows, each right alone: "updates itself" is shown as the Trust's, by
# its name, and was sent back as the user's own. The class is a value read from someone else and written back as
# one's own by a Save that changed nothing; the dialog now sends this one only where the user set it, as it
# sends the Sandbox card, and what nobody set is read where it is used (_auto_update_said), Squirrel's rule too.
@linux_files
def test_a_save_of_install_options_writes_updates_itself_only_where_the_user_set_it(be, monkeypatch):
    """Zed says `Auto update: no` for Demo and `yes` for 3.0; 1.0 is installed and the update to 3.0 waits. Install
    options… reads at 3.0: the box ticked, "Zed says it updates itself". Saved as it opened, the row became
    "updates itself" by "you", the update it was read for was gone from Update and Update all, and 1.0, which by
    Zed's own line doesn't update itself, was never updated again. A Save with the box untouched writes no
    answer and keeps an earlier one; a Save with it ticked or unticked is the user's; and after a pick in the
    dialog an earlier answer goes, since every value then follows the pick."""
    source(be, release("3.0", "demo-3.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    zed = reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: no\n\n## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Auto update: yes\n", score=5)
    installed(be, "1.0")
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)

    def row():
        a = be._app(URL)
        return a["state"], a["updateTo"], a["autoUpdate"]
    plan = be.planFor(URL)
    assert row() == ("update", "3.0", False) and (plan["readAt"], plan["autoUpdate"], plan["autoUpdateBy"]) == ("3.0", True, "Zed")
    untouched = {"kind": "appimage", "file": "demo-3.0-x86_64.AppImage", "appMenu": True, "install": False, "picked": False}
    be.installWith(URL, dict(untouched))                        # as the dialog sends it with the box untouched
    assert "autoUpdate" not in be._install_settings(URL) and row() == ("update", "3.0", False)
    be.installWith(URL, dict(untouched, autoUpdate=None))       # (a value QML left undefined is no answer either)
    assert "autoUpdate" not in be._install_settings(URL)
    be.installWith(URL, dict(untouched, autoUpdate=True))       # ticked by the user: their own answer
    assert be._install_settings(URL)["autoUpdate"] is True and row() == ("selfupdating", "", True)
    assert (be.planFor(URL)["autoUpdate"], be.planFor(URL)["autoUpdateBy"]) == (True, "you")
    be.installWith(URL, dict(untouched, appMenu=False))         # another Save, box untouched: the answer stays
    assert be._install_settings(URL)["autoUpdate"] is True
    be.installWith(URL, dict(untouched, autoUpdate=False))
    assert be._install_settings(URL)["autoUpdate"] is False and row() == ("update", "3.0", False)
    be.installWith(URL, dict(untouched, picked=True, optionsFrom=zed))       # Zed picked: every value is Zed's again
    assert "autoUpdate" not in be._install_settings(URL) and row() == ("update", "3.0", False)


def test_a_file_squirrel_installs_updates_itself_where_nobody_says_otherwise_with_or_without_the_dialog(be, windows, monkeypatch):
    """P4-21 (R15.7.1): only the dialog marked a Squirrel app as updating itself, by ticking its box, and a release
    whose one installable file is a Squirrel Setup.exe asks nothing, so the install with no dialog left it as
    an app AppKata updates. The plan, the install's worker and the row of what Squirrel installed say it updates
    itself, by nobody; a Trust's line and the user's own answer stand over that, each way."""
    from appkata_core import install
    squirrel = ("ToolSetup.exe", "RELEASES", "tool-1.0-full.nupkg")
    source(be, release("1.0", *squirrel))
    plan = be._plan(URL, "1.0")
    assert [c.get("updatesItself") for c in plan["candidates"]] == [True] and plan["ask"] is False, plan["candidates"]
    assert (plan["autoUpdate"], plan["autoUpdateBy"]) == (True, "")
    given, toasts = [], []
    be.toast.connect(lambda kind, text: toasts.append(text))
    monkeypatch.setattr(install, "install", lambda db, app, asset, kind, *a, **k: given.append((app["exeKind"], app["autoUpdate"])) or {"scope": "me"})

    def installs():
        del toasts[:]
        be._install(URL, "1.0")
        assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
        return given[-1]
    assert installs() == ("squirrel", True)
    reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: no\n", score=5)
    assert (be._plan(URL, "1.0")["autoUpdate"], be._plan(URL, "1.0")["autoUpdateBy"]) == (False, "Zed") and installs() == ("squirrel", False)
    be._set_install_settings(URL, {"autoUpdate": True})
    assert installs() == ("squirrel", True)
    # the row of an app Squirrel installed: updating itself, unless a line or the user's answer says it doesn't
    be.db.x("DELETE FROM reviews WHERE url=?", (URL,))
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    installed_from(be, "exe", "ToolSetup.exe", {"installer": "squirrel", "scope": "me"})
    assert (be._app(URL)["state"], be._app(URL)["autoUpdate"]) == ("selfupdating", True)
    be._set_install_settings(URL, {"autoUpdate": False})
    be.reload()
    assert be._app(URL)["state"] == "installed"
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    be.db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps({"installer": "inno", "scope": "me"}), URL))
    be.reload()
    assert (be._app(URL)["state"], be._app(URL)["autoUpdate"]) == ("installed", False)


# #1107's review, P4-17, with the owner's question Q4-6 (A). How it slipped past: Q3-14's test of Install options…
# had an update waiting, the one state in which "the newest release" and "what the requirement says" are the same
# version. The class is P1-1's again, one value with two readers of different versions (the row and the dialog); the
# dialog's version has one reader now (Backend._options_version), asked for each state a row has.
@linux_files
@pytest.mark.parametrize("state, reads", [("pinned", "1.0"), ("updates itself", "1.0"), ("up to date", "3.0"), ("an update waits", "3.0"), ("held", "3.0")])
def test_install_options_reads_the_trusts_lines_at_the_installed_version_unless_an_update_waits_or_is_held(be, monkeypatch, state, reads):
    """Zed says `Auto update: no` for Demo and `Auto update: yes` for 3.0; 1.0 is installed and 3.0 is out. Pinned
    (or updating itself by the user's own word) no update waits, and the dialog read Zed's lines at 3.0, "Zed says
    it updates itself", while the row read them at 1.0. The dialog reads at the installed version there, a pick
    in it too, and at the update's version where one waits or the minimum age holds it."""
    import reqdocs
    from appkata_core import catalog
    source(be, release("3.0", "demo-3.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    zed = reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: no\n- Command link: no\n\n"
                                           "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Auto update: yes\n- Command link: yes\n", score=5)
    installed(be, "3.0" if state == "up to date" else "1.0")
    if state == "pinned":
        be.db.x("INSERT OR REPLACE INTO app_settings(url, pinned) VALUES(?,?)", (URL, "1.0"))
    elif state == "updates itself":
        be._set_install_settings(URL, {"autoUpdate": True})
    be.reload()
    row = be._app(URL)
    if state == "held":
        row = {**row, "state": "held", "updateTo": ""}
        monkeypatch.setattr(be, "_app", lambda url: row)
    # (up to date at 3.0, Zed's line for 3.0 is the installed version's: the row says it updates itself, by Zed)
    want = {"pinned": "pinned", "updates itself": "selfupdating", "up to date": "selfupdating", "an update waits": "update", "held": "held"}[state]
    assert row["state"] == want and row["version"] == "3.0" and bool(row["updateTo"]) == (state == "an update waits"), row
    assert be._options_version(row) == reads
    plan = be.planFor(URL)
    assert (plan["version"], plan["readAt"]) == ("3.0", reads)                  # the newest release's files, the lines of `reads`
    if state != "updates itself":           # (there the user's own answer stands over any line)
        assert (plan["autoUpdate"], plan["autoUpdateBy"]) == ((True, "Zed") if reads == "3.0" else (False, "Zed")), plan
    picked = be._plan_picked(URL, plan["version"], str(zed), plan["readAt"])    # a pick reads at the same version
    assert (picked["readAt"], picked["autoUpdate"], picked["autoUpdateBy"]) == (reads, reads == "3.0", "Zed")
    assert be._options_version({"installed": "", "version": "3.0", "updateTo": "", "state": ""}) == "3.0"      # a first install: the release it installs
    said = " ".join(reqdocs.item("R4.9.5").split())
    assert ("With an update waiting, or held by the minimum age, what the Trusts recommend is read for the version that update would install "
            "(R4.3.1.6), the Sandbox card's too, though its choice applies to the installed copy. With neither (an app that is pinned, updates "
            "itself or is up to date), it is read for the installed version, whatever newer release is out.") in said
    assert ("**Install options…** of an app with an update waiting, or held by the minimum age, reads them for the version that update would "
            "install, every value of the dialog alike (R4.9.5); with neither it reads them for the installed version, as the app's row does."
            ) in " ".join(reqdocs.item("R4.3.1.6").split())


# #1107's review, P3-21: round 2's tests of "a Trust's lines are read for the version being installed" set the
# version themselves (catalog.at_version around their own reads), so they held that the readers take a version, not
# that the plan and the install's worker set it: with both lines taken out, every test passed, and the plan for 1.0
# offered what a review wrote for 3.0 (#1113's bug). Here the real paths: the plan, and an install's worker.
@linux_files
def test_the_plan_and_the_installs_worker_set_the_version_a_trusts_lines_are_read_for(be, taken, monkeypatch):
    import sys
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    from appkata_core import catalog
    source(be, release("3.0", "demo-3.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n\n"
                                     "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Sandbox (linux): developer\n", score=4)
    # the plan: its readers run at the plan's version, and what it shows of the sandbox is that version's review's
    at, real_plan = [], be._plan_of
    monkeypatch.setattr(be, "_plan_of", lambda url, version: at.append((version, catalog.live_version(url))) or real_plan(url, version))
    old, new = be._plan(URL, "1.0"), be._plan(URL, "3.0")
    assert at == [("1.0", "1.0"), ("3.0", "3.0")] and catalog.live_version(URL) == ""
    assert (old["sandbox"]["template"], old["sandbox"]["level"]) == ("strict", "strict"), old["sandbox"]
    assert new["sandbox"]["template"] == "developer" and new["sandbox"]["level"] != "strict", new["sandbox"]
    # the install's worker: the grant set baked in is resolved at the version it installs, not at the newest review
    resolved, real_sandbox = [], be._sandbox_for_install
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append(text))

    def sandbox_for_install(url, kind=None, is_cli=None):
        gs = real_sandbox(url, kind=kind, is_cli=is_cli)
        resolved.append((catalog.live_version(url), dict(be._review_sandbox_named(url))["Bob"]["template"]))
        return gs
    monkeypatch.setattr(be, "_sandbox_for_install", sandbox_for_install)
    monkeypatch.setattr(be, "_setup_prompt_needed", lambda url, choice: False)
    for version, template in (("1.0", "strict"), ("3.0", "developer")):
        del resolved[:], toasts[:]
        be._install(URL, version)
        assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
        assert resolved and set(resolved) == {(version, template)}, (version, resolved)
    assert catalog.live_version(URL) == "" and [name for name, _ in taken] == [APPIMAGE, "demo-3.0-x86_64.AppImage"]


# #1107's review, P3-20: round 2 made the plan read "This app updates itself" for the version being installed, and
# left the install reading the catalog's row, which has the line for the installed version, else the newest review.
# How it slipped past: the round's test asserted the plan and the row, never what an install is given. The class is
# P1-1's, one value with two readers of different versions; the plan and the install read it in one place now.
@linux_files
def test_an_install_with_no_dialog_lays_the_app_out_by_updates_itself_as_the_review_has_it_for_the_version_it_installs(be, windows, monkeypatch):
    from appkata_core import install
    files = win_files
    source(be, *(release(v, *files(v)) for v in ("3.0", "1.0")))
    reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: no\n\n## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Auto update: yes\n", score=5)

    def said(plan):
        return plan["autoUpdate"], plan["autoUpdateBy"]
    assert said(be._plan(URL, "1.0")) == (False, "Zed") and said(be._plan(URL, "3.0")) == (True, "Zed")
    given, toasts = [], []
    be.toast.connect(lambda kind, text: toasts.append(text))
    monkeypatch.setattr(install, "install", lambda db, app, asset, kind, *a, **k: given.append((app["installVersion"], app["autoUpdate"])) or {"scope": "me"})

    def installs(version):
        del toasts[:]
        be._install(URL, version)
        assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
        return given[-1]
    assert installs("1.0") == ("1.0", False)
    # 1.0 is installed, and its row reads 1.0's line; the update to 3.0, with no dialog, is laid out by 3.0's
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "zip", json.dumps({"scope": "me"}), now()))
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    be.reload()
    assert (be._app(URL)["autoUpdate"], be._app(URL)["updateTo"]) == (False, "3.0")
    assert installs("") == ("3.0", True), toasts
    # ...and the user's own saved answer stands before the Trust's, for the install as for the plan
    be._set_install_settings(URL, {"autoUpdate": False})
    be.reload()
    assert said(be._plan(URL, "3.0")) == (False, "you") and installs("") == ("3.0", False)
    be._set_install_settings(URL, {"autoUpdate": True})
    be.reload()
    assert said(be._plan(URL, "1.0")) == (True, "you") and installs("1.0") == ("1.0", True)


# ...and whose recommendations they are: one Trust's, picked in the dialog's first line, "Settings recommended by".
@linux_files
def test_the_install_dialogs_values_are_one_trusts_recommendations_the_picked_one_and_the_pick_is_kept(be, windows, monkeypatch):
    import reqdocs
    from appkata_core import catalog, install
    setup, archive = win_files("1.0")
    source(be, release("1.0", setup, archive))
    # no review of the app: nobody to pick, and the values are Settings'
    plan = be._plan(URL, "1.0")
    assert plan["reviewers"] == [] and plan["reviewer"] is None and plan["reviewerKept"] is None
    assert (plan["portable"]["appMenu"], plan["portable"]["commandLink"], plan["portable"]["stableName"]) == (True, True, True)
    assert [c["name"] for c in plan["candidates"]] == [archive, setup]
    # three Trusts with a review: by Score, then name; each Trust's own set, and nothing of another's mixed in
    zed = reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- App menu: no\n", score=5)
    amy = reviews_over_versions(be, "Amy", "## Demo::Settings\n\n- Command link: no\n- Download filter (windows): `setup`\n", score=4)
    bob = reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Stable name link: no\n", score=4)
    plan = be._plan(URL, "1.0")
    assert plan["reviewers"] == [{"id": zed, "label": "Zed"}, {"id": amy, "label": "Amy"}, {"id": bob, "label": "Bob"}]
    assert plan["reviewer"] == zed and plan["reviewerKept"] is None

    def values(plan):
        p = plan["portable"]
        return p["appMenu"], p["commandLink"], p["stableName"], [c["name"] for c in plan["candidates"]]
    assert values(plan) == (False, True, True, [archive, setup])                 # Zed's: Amy's command link and filter are not added
    assert be._recommended(URL, "1.0") == {"settings": {"appMenu": False}, "by": "Zed"}
    # the user's own review is first, "Your review", and the default
    mine = reviews_over_versions(be, "Mine", "## Demo::Settings\n\n- Stable name link: no\n- App menu: yes\n", score=1, own=1)
    plan = be._plan(URL, "1.0")
    assert plan["reviewers"][0] == {"id": mine, "label": "Your review"} and [r["id"] for r in plan["reviewers"][1:]] == [zed, amy, bob]
    assert plan["valuesOwn"] is False
    assert plan["reviewer"] == mine and values(plan) == (True, True, False, [archive, setup])
    # a pick in the dialog: every value is that Trust's, the file cards too, and nothing is kept until it is answered
    picked = be._plan_picked(URL, "1.0", str(amy))
    assert picked["reviewer"] == amy and picked["reviewerKept"] is None and values(picked) == (True, False, True, [setup])
    assert catalog.saved_pick(be.db, URL) is None and be._plan(URL, "1.0")["reviewer"] == mine
    assert be._plan_picked(URL, "1.0", "no number") == {}
    # ...also values the app's own saved options had: the pick stands over them
    be._save_options(URL, be.portable(), {})
    be.db.x("UPDATE app_settings SET install=? WHERE url=?", (json.dumps({"appMenu": False, "commandLink": True, "stableName": False}), URL))
    be.reload()
    assert values(be._plan(URL, "1.0"))[:3] == (False, True, False)              # the app's own, with no pick made
    assert values(be._plan_picked(URL, "1.0", str(amy)))[:3] == (True, False, True)
    # ...and while the values are the app's own, the plan says so: the line reads "You", not a Trust whose values
    # these aren't (Q2-6). A Trust picked: that Trust's; "You" picked again: the plan with no pick
    assert be._plan(URL, "1.0")["valuesOwn"] is True and be._plan_picked(URL, "1.0", str(amy))["valuesOwn"] is False
    assert be._plan_picked(URL, "1.0", "") == be._plan(URL, "1.0") and be.planFor(URL)["valuesOwn"] is True
    be.db.x("DELETE FROM app_settings WHERE url=?", (URL,))
    be.reload()
    # the answer keeps the pick with the app's options: the next plan, the catalog's row and an install read Amy's
    toasts, given = [], []
    be.toast.connect(lambda kind, text: toasts.append(text))

    def install_(db, app, asset, kind, *a, **k):
        given.append(asset.name)
        return {"scope": "me"}
    monkeypatch.setattr(install, "install", install_)
    be.installWith(URL, {**answer(picked["cards"][0]), "commandLink": False, catalog.OPTIONS_FROM: amy})
    assert wait(lambda: toasts and not be.busy and not be._install_lock.locked()), toasts
    assert given == [setup] and be._install_settings(URL)[catalog.OPTIONS_FROM] == amy
    plan = be._plan(URL, "1.0")
    assert plan["reviewer"] == amy and plan["reviewerKept"] == amy and [c["name"] for c in plan["candidates"]] == [setup]
    assert be._app(URL)["sourceSettings"]["assetFilter"] == "setup" and be._app(URL)["sourceSettings"]["by"]["assetFilter"] == "Amy"
    assert catalog.recommended_for(be.db, URL, "windows") == ({"commandLink": False, "assetFilter": "setup"}, {"commandLink": "Amy", "assetFilter": "Amy"})
    # a Trust that is off, or removed, is no pick: the default order again, and the dialog's answer drops it
    be.db.x("UPDATE trusts SET enabled=0 WHERE id=?", (amy,))
    be.reload()
    plan = be._plan(URL, "1.0")
    assert plan["reviewer"] == mine and plan["reviewerKept"] is None and [r["id"] for r in plan["reviewers"]] == [mine, zed, bob]
    assert be._app(URL)["sourceSettings"]["assetFilter"] == ""
    be.db.x("DELETE FROM reviews WHERE trust_id=?", (amy,))
    be.db.x("DELETE FROM trusts WHERE id=?", (amy,))
    be.reload()
    assert be._plan(URL, "1.0")["reviewer"] == mine
    # on Linux the channels are the picked Trust's too, while one is picked; the sandbox is every Trust's merge
    # whatever is picked (R17.3.2), and what the picked Trust suggests for it is asked (tests/test_dialog_contract.py)
    import appkata_core.platform as platform
    from appkata_core import channels
    with monkeypatch.context() as linux:
        linux.setattr(platform, "OS", "linux")
        reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Sandbox (linux): standard\n- Flatpak: org.example.Zed\n", score=5)
        reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n- Flatpak: org.example.Bob\n", score=4)
        assert [name for name, _ in be._review_sandbox_named(URL)] == ["Zed", "Bob"]
        # the channel lines are one Trust's, as every recommended value: with no pick the default Trust's, which is
        # the user's own review here and has none; what Zed and Bob say is not added (Q2-5: the dialog said "Settings
        # recommended by" one Trust over another's Flatpak)
        assert [(t["name"], t["flatpak"]) for t in channels._trusts_for(be.db, URL)] == [("Mine", "")]
        assert "flatpak" not in channels.links(be.db, URL, None, "apt")
        # ...they are the channels other Trusts link, which the dialog offers behind "Show additional channels…"
        # (#1158), in the picker's order; the picked Trust's own is then the app's link and no longer one of them
        others = lambda: [(link.kind, link.value, link.via) for link in channels.other_links(be.db, URL, channels.links(be.db, URL, None, "apt"), "apt")]     # noqa: E731
        assert others() == [("flatpak", "org.example.Zed", "Zed"), ("flatpak", "org.example.Bob", "Bob")]
        with catalog.picking(URL, bob):
            assert [name for name, _ in be._review_sandbox_named(URL)] == ["Zed", "Bob"]
            assert [t["flatpak"] for t in channels._trusts_for(be.db, URL)] == ["org.example.Bob"]
            assert channels.links(be.db, URL, None, "apt")["flatpak"].via == "Bob"
            assert others() == [("flatpak", "org.example.Zed", "Zed")]
        assert catalog.live_pick(URL) is None
        # ...and each Trust's lines are read from its review for the version being installed, the sandbox's and the
        # channel's too (P2-9: the sandbox read each Trust's newest review, the channels the installed version's)
        reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n- Flatpak: org.example.Old\n\n"
                                         "## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Sandbox (linux): developer\n- Flatpak: org.example.New\n", score=4)
        with catalog.picking(URL, bob):
            for version, template, flatpak in (("1.0", "strict", "org.example.Old"), ("3.0", "developer", "org.example.New"), ("", "developer", "org.example.New")):
                with catalog.at_version(URL, version):
                    assert dict(be._review_sandbox_named(URL))["Bob"]["template"] == template, version
                    assert channels._trusts_for(be.db, URL)[0]["flatpak"] == flatpak, version
                    assert catalog.recommended_for(be.db, URL, "linux")[0]["flatpak"] == flatpak, version
            assert catalog.live_version(URL) == ""
            be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)", (URL, "Demo", "1.0", "zip", "{}", now()))
            assert dict(be._review_sandbox_named(URL))["Bob"]["template"] == "strict"          # (with none being installed: the installed version's)
            with catalog.at_version(URL, "3.0"):
                assert dict(be._review_sandbox_named(URL))["Bob"]["template"] == "developer" and channels._trusts_for(be.db, URL)[0]["flatpak"] == "org.example.New"
            be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    # "This app updates itself" is the picked Trust's too (Q2-2): the highest Score's line was read whatever was
    # picked, so a Trust kept as the pick that says "no", or nothing, left another's "yes" stopping the updates
    be.db.x("DELETE FROM reviews")
    be.db.x("DELETE FROM trusts")
    be.db.x("DELETE FROM app_settings")
    zed = reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: yes\n", score=5)
    amy = reviews_over_versions(be, "Amy", "## Demo::Settings\n\n- Auto update: no\n", score=3)
    bob = reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- App menu: no\n", score=1)

    def updates_itself(plan=None):
        at = plan or be._app(URL)
        return at["autoUpdate"], at["autoUpdateBy"]
    assert updates_itself() == (True, "Zed") == updates_itself(be._plan(URL, "1.0"))
    assert updates_itself(be._plan_picked(URL, "1.0", str(amy))) == (False, "Amy") and updates_itself(be._plan_picked(URL, "1.0", str(bob))) == (False, "")
    for kept, said in ((amy, (False, "Amy")), (bob, (False, "")), (zed, (True, "Zed"))):
        be._set_install_settings(URL, {catalog.OPTIONS_FROM: kept})
        be.reload()
        assert updates_itself() == said == updates_itself(be._plan(URL, "1.0")), kept
    # the app's own answer stands before any Trust's, and a pick in the dialog shows the picked Trust's again
    be._set_install_settings(URL, {catalog.OPTIONS_FROM: zed, "autoUpdate": False})
    be.reload()
    assert updates_itself() == (False, "you") == updates_itself(be._plan(URL, "1.0")) and updates_itself(be._plan_picked(URL, "1.0", str(zed))) == (True, "Zed")
    # as the Trust's review has it for the version being installed
    be._set_install_settings(URL, {})
    reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Auto update: no\n\n## Demo[3.0]\n\n### Demo[3.0]::Settings\n\n- Auto update: yes\n", score=5)
    assert updates_itself(be._plan(URL, "1.0")) == (False, "Zed")
    rule = " ".join(reqdocs.item("R4.10.3").split())
    assert ("`Auto update` option of the Trust whose recommendations apply to the app (R4.3.1.6: the Trust picked in the install dialog, "
            "else your own review, else the Trust with the highest Score), as every recommended value is that one Trust's") in rule
    assert "In the install dialog the checkbox follows the Trust picked there (R4.9.2)." in rule
    rule = " ".join(reqdocs.item("R16.1.3").split())
    assert ("that of the one Trust whose recommendations apply to the app, as every recommended value is (R4.3.1.6: the Trust picked in "
            "the install dialog, else your own `AppKata.md`, else the highest Score, then name), as its review has the line for the version "
            "being installed, else for the installed version, else for its newest (R4.3.1.6). What another Trust says of a line this one "
            "leaves out is not added.") in rule
    # (the owner's question Q4-10, A: the line recommends a way, so the app's one card of that way is the one)
    assert ("The line names a way to install the app (R10.3.1), not a link: the card of that way is the one, whichever link the app has for it "
            "(R16.1.3), an installed copy's own too.") in " ".join(reqdocs.item("R16.3.2").split())
    assert "The `Channel` line (R10.3.1) of the Trust whose recommendations apply to the app (R16.1.3: the Trust picked," in " ".join(reqdocs.item("R16.3.2").split())
    # the dialog itself: the line and its picker, and with no review the dim line
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    assert 'text: "Settings recommended by"' in qml and 'text: "No reviews found for this application or version"' in qml
    assert "Options recommended by" not in qml
    rule = " ".join(reqdocs.item("R4.3.1.6").split())
    assert ("the options a Trust recommends for it (R10.3.1), then Settings. The recommendations are one Trust's: the Trust picked "
            "for the app in the install dialog (R4.9.2), else the user's own review, else the Trust with the highest Score, then by "
            "name.") in rule
    rule = " ".join(reqdocs.item("R4.9.2").split())
    assert ("The first line, \"Settings recommended by\" with a picker, lists every Trust with a review that applies to this "
            "version (R10.3.5), the user's own first, as \"Your review\", then by Score, then name.") in rule
    assert ("Where the values are the app's own saved options, which stand before any Trust's (**Install options…**, before any pick), "
            "it shows \"You\", with the Trusts still in the picker to switch to, and \"You\" to come back to.") in rule
    assert "With no such review the line is \"No reviews found for this application or version\", dimmed" in rule


# ...and the plan of a Linux install: where the Trust whose recommendations apply suggests a sandbox that isn't the
# strictest of the user's Trusts, the question is the plan's, and an install that would show no dialog opens it.
@linux_files
def test_an_install_opens_the_dialog_where_the_trusts_sandbox_isnt_the_strictest_and_that_wasnt_answered(be, taken):
    import sys
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    source(be, release("1.0", APPIMAGE))
    plans, quick = [], []
    be.installPlan.connect(plans.append)
    be._planned.connect(quick.append)
    zed = reviews_over_versions(be, "Zed", "## Demo::Settings\n\n- Sandbox (linux): standard\n", score=5)
    plan = be._plan(URL, "1.0")
    assert plan["reasons"] == [] and not plan["ask"] and plan["sandbox"]["ask"] == {"replace": None, "stricter": None}
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): strict\n", score=4)
    plan = be._plan(URL, "1.0")
    asked = plan["sandbox"]["ask"]
    assert plan["reviewer"] == zed and plan["reasons"] == ["sandbox"] and plan["ask"] is True and plan["sandbox"]["level"] == "strict"
    assert asked["replace"] is None and asked["stricter"]["atOpening"] is True
    assert asked["stricter"]["text"] == "Zed's sandbox settings are not as strict as Bob's. The difference:"
    be.install(URL)
    assert wait(lambda: plans or quick) and len(plans) == 1 and quick == [] and taken == []
    assert plans[0]["reasons"] == ["sandbox"]
    # a pick made in the dialog asks the first question too
    picked = be._plan_picked(URL, "1.0", str(zed))["sandbox"]["ask"]
    assert picked["replace"]["text"] == "Replace the sandbox settings? Zed suggests Standard" and picked["stricter"]["of"] == asked["stricter"]["of"]
    # answered: the plan asks nothing as it opens, and the install shows no dialog
    be._set_install_settings(URL, {"sandboxAnswered": asked["stricter"]["of"]})
    be.reload()
    plan = be._plan(URL, "1.0")
    assert plan["reasons"] == [] and not plan["ask"] and plan["sandbox"]["ask"]["stricter"]["answered"] is True


@linux_files
def test_install_options_of_an_installed_app_asks_no_sandbox_question_as_it_opens_over_the_grants_it_is_pinned_to(be, taken):
    """P3-3, with the owner's question Q3-5 (B): the opening question was asked of every sandbox that wasn't the
    user's own, so also over the grants an installed app is pinned to. An app pinned Strict, whose Trusts now
    suggest Standard (Alice) and Standard without the network (Bob): Install options… asked "Alice's sandbox
    settings are not as strict as Bob's", and "Use Bob", named the stricter, put Standard without the network
    on the card, which Save applied to the running app and took for the badge's answer. It is asked only where
    nothing is pinned; Save of the dialog as it opened leaves the pin and the badge, and a pick still asks."""
    import sys
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    source(be, release("1.0", APPIMAGE))
    alice = reviews_over_versions(be, "Alice", "## Demo::Settings\n\n- Sandbox (linux): standard\n", score=5)
    reviews_over_versions(be, "Bob", "## Demo::Settings\n\n- Sandbox (linux): standard\n- Sandbox network (linux): no\n", score=4)
    first = be._plan(URL, "1.0")
    assert first["sandbox"]["ask"]["stricter"]["atOpening"] is True and first["reasons"] == ["sandbox"]       # a first install: asked
    installed(be, "1.0")
    pin = {"grants": sandbox.to_json(sandbox.resolve_template("strict")), "template": "strict"}
    be._set_install_settings(URL, {"sandboxPinned": pin, "sandboxReviewSeen": ["seen at the install"]})
    be.reload()
    assert be._resolved_sandbox(URL)["source"] == "pinned"
    plan = be.planFor(URL)
    q = plan["sandbox"]["ask"]["stricter"]
    assert plan["sandbox"]["level"] == "strict" and q["atOpening"] is False and q["answered"] is False and "sandbox" not in plan["reasons"]
    # (what its answers would have put on the card: each wider than the pin)
    assert all(sandbox.level_of(sandbox.grants_from_config(q[which]["config"])) == "standard" for which in ("theirs", "strict"))
    be.installWith(URL, {"kind": "appimage", "file": APPIMAGE, "install": False})
    kept = be._install_settings(URL)
    assert kept["sandboxPinned"] == pin and kept["sandboxReviewSeen"] == ["seen at the install"] and "sandbox" not in kept and "sandboxAnswered" not in kept
    assert be._resolved_sandbox(URL)["source"] == "pinned" and sandbox.level_of(be._resolved_sandbox(URL)["grants"]) == "strict"
    picked = be._plan_picked(URL, "1.0", str(alice))["sandbox"]["ask"]
    assert picked["replace"]["text"] == "Replace the sandbox settings? Alice suggests Standard" and picked["stricter"]["atOpening"] is False
    # the user's own choice: not asked either, as before
    be._set_install_settings(URL, {"sandbox": {"template": "strict", "overrides": {}}})
    assert be.planFor(URL)["sandbox"]["ask"]["stricter"]["atOpening"] is False


# #1107's review, P4-3 (latent Med), with the owner's question Q4-4 (A). How it slipped past: P3-3 closed the road
# by which a question's answer widened a pinned app's sandbox, and the kind's correction is another road to the same
# grants, one branch further down installWith, that no test of the pin walked. The class is an answer of the dialog
# that changes an installed app's grants without being a choice of those grants; the rule now has one reader
# (Backend._kind_corrected_sandbox), asked by the card and by Save.
def test_correcting_an_installed_apps_kind_applies_only_what_the_kind_decides_and_the_card_shows_it_before_save(be, monkeypatch):
    """Install options… of an installed app pinned Strict, with only **It is** corrected: the card showed the pin
    for both kinds under "Applies from the next update." while Save dropped the pin and put the app on today's
    merged reviews (Standard, with the network) at once, and the review badge went, a "Keep mine" undone the
    same way. An app none of whose Trusts says what its sandbox is takes the new kind's default, which the card
    shows for that kind before Save, marked as a change of what runs; an app whose Trusts have a Sandbox line
    keeps its pin and its badge, and a "Keep mine" stays kept."""
    import sys
    import reqdocs
    if sys.platform != "linux":
        pytest.skip("the sandbox is Linux's")
    source(be, release("1.0", APPIMAGE))
    installed(be, "1.0")
    strict = {"grants": sandbox.to_json(sandbox.resolve_template("strict")), "template": "strict"}
    written = []
    monkeypatch.setattr(be, "_regenerate_launcher", lambda url: written.append(be._resolved_sandbox(url)["template"]))
    save = {"kind": "appimage", "file": APPIMAGE, "install": False}

    def card():
        by = be.planFor(URL)["sandbox"]["byKind"]
        return {k: (by[k]["template"], by[k]["source"], by[k]["applies"]) for k in ("gui", "cli")}
    # no Trust says anything of its sandbox: the other kind's entry is that kind's default, and Save applies it
    be._set_install_settings(URL, {"sandboxPinned": strict})
    be.reload()
    assert be.planFor(URL)["sandbox"]["isCli"] is False
    assert card() == {"gui": ("strict", "pinned", False), "cli": ("cli-tool", "default", True)}
    # (each entry has its grants, which the dialog's question about a picked Trust's sandbox is asked against, #1161)
    by = be.planFor(URL)["sandbox"]["byKind"]
    assert sandbox.level_of(by["gui"]["grants"]) == "strict" and not sandbox.differs(by["cli"]["grants"], sandbox.resolve_template("cli-tool"))
    be.installWith(URL, {**save, "cliKind": "cli"})
    now_runs = be._resolved_sandbox(URL)
    assert (now_runs["source"], now_runs["template"]) == ("pinned", "cli-tool") and written == ["cli-tool"]
    assert card() == {"gui": ("strict", "default", True), "cli": ("cli-tool", "pinned", False)}     # and back is shown the same way
    # Alice's review now says Standard, for an app pinned Strict: the badge says so, and a corrected kind changes neither
    be._set_install_settings(URL, {"sandboxPinned": strict})
    reviews_over_versions(be, "Alice", "## Demo::Settings\n\n- Sandbox (linux): standard\n", score=5)
    assert be.sandboxInfo(URL)["reviewBadge"] is True and be._resolved_sandbox(URL)["source"] == "pinned"
    assert card() == {"gui": ("strict", "pinned", False), "cli": ("strict", "pinned", False)}
    be.installWith(URL, {**save, "cliKind": "cli"})
    kept = be._install_settings(URL)
    assert kept["sandboxPinned"] == strict and kept["cliKind"] == "cli" and "sandbox" not in kept
    assert sandbox.level_of(be._resolved_sandbox(URL)["grants"]) == "strict" and be.sandboxInfo(URL)["reviewBadge"] is True
    # "Keep mine", then the kind corrected back: still the grants kept, and no badge again
    be.keepSandbox(URL)
    assert be.sandboxInfo(URL)["reviewBadge"] is False
    be.installWith(URL, {**save, "cliKind": "gui"})
    assert be._install_settings(URL)["sandboxPinned"] == strict and be.sandboxInfo(URL)["reviewBadge"] is False
    assert sandbox.level_of(be._resolved_sandbox(URL)["grants"]) == "strict"
    # with "Follow reviewers' suggestions" off the reviews are out of sandboxing, and the kind's default applies (R17.15)
    be._prefs["followReviewerSandbox"] = False
    assert card()["cli"] == ("cli-tool", "default", True)
    said = " ".join(reqdocs.item("R17.3.3").split())
    assert ("correcting it on an installed app with no sandbox of the user's own applies the default for the new kind at once, where none of the app's "
            "Trusts says what its sandbox is; the install options' Sandbox card shows that set once the kind is chosen, before Save. An app whose Trusts "
            "have a `Sandbox` line keeps the grants it runs with when its kind is corrected: what its reviews suggest now is the review badge's to offer "
            "(R17.11), never applied by another answer.") in said


# #1107's review, P2-8: planPicked made the plan in the slot, so on the window's thread, and the plan reads each
# .exe's first bytes from its host again (30 s at most, each): a slow host froze the window at every pick in
# "Settings recommended by", while Install's first plan was always a worker's. How it slipped past: the pick was
# built as a call that answers, the one shape a QML function can use at once, and every test of it ran where the
# files' bytes are at hand. The class is a slot that answers with something it takes a request to make; the plan is
# made by a worker now and handed back by a signal, each request with a number of its own.
def test_a_picked_trusts_plan_is_made_off_the_windows_thread_and_handed_back_by_a_signal(be, monkeypatch, caplog):
    source(be, release("1.0", APPIMAGE))
    amy = reviews_over_versions(be, "Amy", "## Demo::Settings\n\n- App menu: no\n", score=5)
    reviews_over_versions(be, "Mine", "## Demo::Settings\n\n- App menu: yes\n", score=1, own=1)
    want_amy, want_you = be._plan_picked(URL, "1.0", str(amy)), be._plan(URL, "1.0")
    assert want_amy["reviewer"] == amy != want_you["reviewer"] and want_amy["portable"]["appMenu"] is False
    got, made, gate, real = [], [], threading.Event(), be._plan

    def slow(url, version, pick=None):          # a file host that doesn't answer until the test lets it
        made.append((on_main(), pick))
        assert gate.wait(60), "the test never let the plan go on"
        return real(url, version, pick)
    monkeypatch.setattr(be, "_plan", slow)
    be.pickedPlan.connect(lambda res: got.append((on_main(), res["request"], dict(res["plan"]))))
    failed = []
    be.pickedPlan.connect(lambda res: failed.append(res["failed"]))
    # the slot answers at once with the request's number, while the plan is still being made on another thread
    first = be.planPicked(URL, "1.0", str(amy))
    assert first > 0 and got == []
    assert wait(lambda: made, 60) and made == [(False, amy)] and got == []
    second = be.planPicked(URL, "1.0", "")      # ("You": the plan with no pick)
    assert second > first and wait(lambda: len(made) == 2, 60) and made[1] == (False, None) and got == []
    gate.set()
    assert wait(lambda: len(got) == 2, 60), got
    assert all(main for main, _, _ in got), "a plan was handed over off the window's thread"
    plans = {request: plan for _, request, plan in got}
    assert (plans[first]["reviewer"], plans[first]["portable"]["appMenu"], plans[first]["valuesOwn"]) == (amy, False, False)
    assert plans[second]["reviewer"] == want_you["reviewer"] and plans[second]["portable"] == want_you["portable"]
    # no plan will come: 0, and no worker
    assert be.planPicked(URL, "1.0", "no number") == 0 and be.planPicked("https://example.org/not-an-app", "1.0", str(amy)) == 0
    assert be._plan_picked(URL, "1.0", "no number") == {} and len(made) == 2
    # a plan that can't be made comes back empty, so the dialog stops waiting for it; the log says why
    def broken(url, version, pick=None):
        raise RuntimeError("the plan broke")
    monkeypatch.setattr(be, "_plan", broken)
    with caplog.at_level("ERROR", logger="appkata.gui"):
        third = be.planPicked(URL, "1.0", str(amy))
        assert third > second and wait(lambda: len(got) == 3, 60)
    # (it came back empty, and the dialog dropped it without a word: P3-14. It comes back with the line the dialog shows)
    assert got[2][:2] == (True, third) and got[2][2] == {"url": URL, "error": "an unexpected error is in the log"}
    assert failed[2] == "Settings recommended by Amy not shown: an unexpected error is in the log (pick it again)" and failed[:2] == ["", ""]
    assert any("another Trust's recommendations" in r.getMessage() for r in caplog.records)
    # the window's side: the dialog takes the plan from the signal, and nothing of the slot's answer but its number
    with open(os.path.join(os.path.dirname(__file__), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    assert qml.count("backend.planPicked(") == 1 and "const request = backend.planPicked(plan.url, plan.version || \"\", trust, plan.readAt || \"\")" in qml
    assert "function onPickedPlan(res)" in qml


# The tour's Windows screen of the Install for row (W07; round 1's away decision 5): nothing of the row had been seen
# on Windows, its tests running under a stand-in and in a window on Linux, and the tour's demo data said nothing of
# any installer. The demo data has a Trust's fact of Upscayl's installer now (its line; this computer's record was
# staged too until pass 3, in a state no install leaves), and the tour opens C06's dialog with the installer's card chosen. Here: the plan the tour's
# step gets from the demo data, made from the snapshot, on a Windows stand-in, is the one screenshots/README.md says
# the screen shows, and W02's plan has no warning.
@linux_files
@pytest.mark.skipif(not __import__("shutil").which("gpg"), reason="the demo data's build needs gpg")
def test_the_demo_datas_install_for_screen_has_a_trusts_fact_and_no_state_that_no_install_leaves(tmp_path, monkeypatch, windows):
    import importlib.util
    import subprocess
    import sys
    if importlib.util.find_spec("re2") is None:
        pytest.skip("the demo data is made on a Python with RE2")
    from appkata import tour
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    d = tmp_path / "tour-data"
    made = subprocess.run([sys.executable, "-B", os.path.join(root, "scripts", "demo_data.py"), "restore", str(d)],
                          capture_output=True, text=True, timeout=600, env={**os.environ, "HOME": str(tmp_path)})
    assert made.returncode == 0, made.stdout + made.stderr
    for k, v in (("HOME", str(tmp_path)), ("APPKATA_DATA", str(d)), ("QT_QPA_PLATFORM", "offscreen")):
        monkeypatch.setenv(k, v)
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(sandbox, "have_tools", lambda: False)
    monkeypatch.setattr(foreign, "scan", lambda db: None)
    from appkata.backend import Backend
    before = set(threading.enumerate())
    b = Backend(db_path=str(d / "appkata.db"), heal=False)
    try:
        steps = {name: step for name, step, _ in tour.WINDOWS_STEPS}
        step = steps["W07-install-for"]
        url = step["installPlan"]
        assert url == tour.GH + "upscayl/upscayl" == step["detail"] and step["scopeTip"] == "me" and not b._app(url)["installed"]
        plan = b.planFor(url)                                    # (what Main.qml's tour hook opens the dialog on)
        cards = {c["kind"]: c for c in plan["cards"]}
        assert plan["version"] and list(cards) == ["zip", "exe"] and plan["chosen"] == 0 and "scope" not in plan["reasons"]
        mara = next(r for r in plan["reviewers"] if r["id"] == plan["reviewer"])["label"]
        assert mara == "Mara's FOSS picks" and plan["valuesOwn"] is False
        not_me = "Mara's FOSS picks says this installer doesn't install only for you"
        # C06's card, the portable file: no warning, and the row on Settings' choice
        assert (cards["zip"]["scopes"], cards["zip"]["scopeNotes"], cards["zip"]["scopeStart"], cards["zip"]["scopeWhy"]) \
            == (["me", "everyone"], {}, "me", "")
        # the card the step chooses, the installer: the Trust's fact warns of Just me, this computer's record
        # has everyone as working, the row starts on Everyone, and the icon on Just me says why
        chosen = cards[step["installCard"]]
        assert (chosen["category"], chosen["scopes"]) == ("system", ["me", "everyone"])
        assert (chosen["scopeNotes"], chosen["scopeStart"], chosen["scopeWhy"]) == ({"me": not_me}, "everyone", not_me)
        # (P3-9, Q3-11: this computer's record was staged as a "yes" with no saved choice beside it, which no install
        # leaves and which drew nothing; and any options row made Install skip the dialog the screen shows)
        assert b._install_for_here(url) == {} and b._install_for_told(url, plan["version"]) == ({"me": False}, mara, False)
        assert not b._app(url).get("installChoice")
        # W02, Install options… of KeePassXC: both choices, no warning on either card
        kee = b.planFor(steps["W02-install-options"]["installOptions"])
        assert {c["kind"] for c in kee["cards"]} >= {"zip", "msi"} and all(c["scopeNotes"] == {} for c in kee["cards"])
    finally:
        b._timer.stop()
        for t in set(threading.enumerate()) - before:
            t.join(timeout=10)
    # the screen's line in screenshots/README.md, and the mockup's, which names it
    with open(os.path.join(root, "screenshots", "README.md"), encoding="utf-8") as f:
        readme = f.read()
    row = next(line for line in readme.splitlines() if line.startswith("| `W07-install-for` |"))
    assert "- Install for me (windows): no" in row and not_me in row and "**Everyone on this computer**" in row
    assert "`W07-install-for`" in next(line for line in readme.splitlines() if line.startswith("| `W06-install-for-warning` |"))


# ...and the dialog itself, in a real window, with the real plan: the picker's line, the icon on the choice a review
# warns of, the row on the other choice, the reason in its tooltip, and a pick that changes every value.
# (The tests above read the plan and the dialog's text; nothing had opened the dialog on a plan with a warning.)
# And its clicks (#1107's review, P2-5, P2-6): the step called "the warned choice can be picked" called the Trust
# picker's function, so nothing clicked Just me or pressed Install, and what Install sends was held by no test; and the
# review's sentence was the last case of the one line that says why the dialog asks, so beside a close call it was never
# on screen. How they slipped past: the window was opened on one plan, with one reason, and read, never used. The class
# is a dialog tested by what it shows at its opening. So here the choice is clicked, the card changed and changed
# back, Install and Save pressed, and what reaches the backend read from what it kept and asked the installer for.
@linux_files
def test_the_install_dialog_shows_whose_settings_they_are_warns_of_a_choice_and_follows_a_pick(be, windows, scope_installs, tmp_path):
    from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, QPointF, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlExpression, qmlContext
    from PySide6.QtTest import QTest
    from appkata_core import catalog
    from test_sandbox_ui_surfaces import _items
    setup = win_files("1.0")[0]
    source(be, release("1.0", setup))
    desk = reviews_over_versions(be, "Desk", "## Demo::Settings\n\n- Install for me (windows): no\n- App menu: no\n", score=4)
    zed = reviews_over_versions(be, "<b>Zed</b>", "## Demo::Settings\n\n- Stable name link: no\n", score=1)
    plan = be._plan(URL, "1.0")
    assert plan["reasons"] == ["scope"] and plan["reviewer"] == desk
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "windows")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; InstallDialog { objectName: "install" } }',
                    QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "install-for.qml")))
    assert engine.rootObjects(), "the window did not load"
    root = engine.rootObjects()[0]

    def named(name):
        found = [o for o in _items(dlg) if o.objectName() == name]
        assert len(found) == 1, (name, len(found))
        return found[0]

    def says(expression):
        return QQmlExpression(qmlContext(dlg), dlg, expression).evaluate()[0]

    def pick(trust, arrived=True):      # a pick in "Settings recommended by", and its plan, which a worker makes (P2-8)
        QMetaObject.invokeMethod(dlg, "pick", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", trust))
        assert not arrived or wait(lambda: says("picking") is None, 60), "the picked Trust's plan didn't come"
    try:
        dlg = root.findChild(QObject, "install")
        QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", plan), Q_ARG("QVariant", False))
        assert wait(lambda: dlg.property("opened"))
        not_me = "Desk says this installer doesn't install only for you"
        # whose settings: the picker's line, with both Trusts; the options are Desk's
        assert named("reviewerSelect").property("visible") is True and named("reviewerSelect").property("label") == "Desk"
        assert named("noReviews").property("visible") is False and says("appMenu") is False and says("stableName") is True
        # the row: both choices, the icon on Just me with the Trust's words, and it starts on Everyone
        assert says("scope") == "everyone" and says("scopes.length") == 2
        assert named("scope-me").property("note") == not_me and named("scope-everyone").property("note") == ""
        icons = {o.parent().parent().objectName(): o.property("visible") for o in _items(dlg) if o.objectName() == "scopeWarning"}
        assert icons == {"scope-me": True, "scope-everyone": False}
        assert not [o for o in _items(dlg) if o.objectName() == "why"]           # (no sentence says why it asks: #1156)
        # The owner's decision of Jan 1 (#1160): the review's words were on a line at the dialog's top too,
        # "<Trust> says this installer doesn't install only for you. Check who it is installed for.", the same
        # words as the tooltip of the icon on the choice. The line is gone; the icon and its tooltip say it.
        assert not [o for o in _items(dlg) if o.objectName() == "scopeWhy"] and not any("Check who it is installed for" in str(o.property("text") or "") for o in _items(root))
        root.grabWindow().save(str(tmp_path / "install-for-warning.png"))
        # the tour's Windows screen of this row (W07) shows the warning's tooltip with no pointer over it: the
        # tooltip of the choice the tour names, with the warning's words, and no other

        def tips():
            return named("scope-me").property("tipShown"), named("scope-everyone").property("tipShown")
        assert tips() == (False, False)
        # as the tour's hook shows it: Main.qml gives the step's installCard and scopeTip to the dialog's own
        # tourShow, which chooses the card of that kind and names the choice whose tooltip shows (P3-10: those were
        # two lines of the hook that no test ran off Windows; the property was set here by hand)
        from test_dialog_contract import _call, _prop
        assert [c["kind"] for c in _prop(dlg, "cands")] == ["exe"] and _prop(dlg, "cur")["kind"] == "exe"
        _call(dlg, "tourShow", "zip", "")                   # (a kind the plan has no card of: its first card)
        assert _prop(dlg, "cur")["kind"] == "exe" and _prop(dlg, "sel") == 0 and tips() == (False, False)
        _call(dlg, "tourShow", "exe", "me")
        assert _prop(dlg, "cur")["kind"] == "exe" and _prop(dlg, "scopeTipFor") == "me"
        assert wait(lambda: tips() == (True, False), 30), "the warning's tooltip didn't show"
        _call(dlg, "tourShow", "", "me")                    # (no card named: the one chosen stays)
        assert _prop(dlg, "cur")["kind"] == "exe"
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "Main.qml"), encoding="utf-8") as f:
            assert 'installDialog.tourShow(step.installCard || "", step.scopeTip || "")' in f.read()
        assert wait(lambda: any(o.objectName() == "scopeNote" and o.property("text") == not_me for o in _items(root)), 30)
        root.grabWindow().save(str(tmp_path / "install-for-warning-tooltip.png"))
        dlg.setProperty("scopeTipFor", "everyone")                               # (a choice with no warning has no tooltip)
        assert wait(lambda: tips() == (False, False), 30)
        dlg.setProperty("scopeTipFor", "")
        # the warned choice can be picked, and stays picked
        pick(str(desk))
        assert says("picked") is True and says("scope") == "everyone"
        # another Trust picked: every value is that Trust's, the row's too, and the answer will say which
        pick(str(zed))
        assert wait(lambda: says("plan.reviewer") == zed)
        assert named("reviewerSelect").property("label") == "<b>Zed</b>"           # (a Trust's name, as its characters)
        assert says("appMenu") is True and says("stableName") is False and says("scope") == "me" and says("keptPick") == zed
        assert named("scope-me").property("note") == ""

        def click(item):
            at = item.mapToScene(QPointF(item.property("width") / 2, item.property("height") / 2)).toPoint()
            QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)

        def opened(plan, changing=False):
            QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", plan), Q_ARG("QVariant", changing))
            assert wait(lambda: dlg.property("opened"))
        # a close call beside the review's line: both are said, each on its line (P2-5)
        one, two = "tool-1.0-win64-setup.exe", "tool-1.0-win64-PDBs-setup.exe"
        synced(be.db, release("1.0", one, two))
        be.reload()
        plan = be._plan(URL, "1.0")
        assert plan["reasons"] == ["close", "scope"] and [c["name"] for c in plan["cards"]] == [one, two]
        opened(plan)
        # (#1156: a close call opens with no card chosen and Install off; the row and the review's line are the
        # chosen card's, so they come with the card clicked)
        assert plan["undecided"] is True and says("sel") == -1 and named("save").property("enabledButton") is False
        first = next(o for o in _items(dlg) if o.objectName() == "cardArea" and _prop(o.parentItem(), "c")["name"] == one)
        click(first)
        assert wait(lambda: says("sel") == 0) and named("save").property("enabledButton") is True
        # (the chosen card's row has the icon, with the review's words; no line of the dialog says them)
        assert named("scope-me").property("note") == not_me and says("scope") == "everyone"
        assert not [o for o in _items(dlg) if o.objectName() == "scopeWhy"] and not any("Check who it is installed for" in str(o.property("text") or "") for o in _items(root))
        root.grabWindow().save(str(tmp_path / "install-for-close-call.png"))
        # Just me, the warned choice, is clicked: it is the choice, and stays it when another card is chosen and the
        # first again; Install sends it, with the Trust picked here, and the installer is asked for it (P2-6)
        # (two picks one after the other, the first one's plan still being made: only the last pick's plan is shown)
        pick(str(zed), arrived=False)
        assert says("picking.trust") == str(zed) and named("reviewerSelect").property("label") == "<b>Zed</b>"
        assert named("save").property("enabledButton") is False                  # (Install waits for the pick's values)
        pick(str(desk))
        assert says("plan.reviewer") == desk and says("scope") == "everyone" and says("scopeTouched") is False
        assert named("save").property("enabledButton") is True
        click(named("scope-me"))
        assert wait(lambda: says("scope") == "me") and says("scopeTouched") is True

        def card(chosen):
            found = [o for o in _items(dlg) if o.objectName() == "cardArea" and o.parentItem().property("on") is chosen]
            assert len(found) == 1, (chosen, len(found))
            return found[0]
        click(card(False))
        assert wait(lambda: says("sel") == 1) and says("scope") == "me"
        click(card(False))
        assert wait(lambda: says("sel") == 0) and says("scope") == "me" and says("keptPick") == desk
        scope_installs.rec = {"scope": "me"}
        scope_installs.run(lambda: named("save").clicked.emit())
        assert scope_installs == [(one, "me")] and dlg.property("opened") is False
        kept = be._install_settings(URL)
        assert kept["scope"] == "me" and kept[catalog.OPTIONS_FROM] == desk and kept["file"] == one and kept["appMenu"] is False
        # ...and a pick kept before, with none made in the dialog now, is sent again: Save keeps it
        plan = be._plan(URL, "1.0")
        assert plan["reviewerKept"] == desk and plan["cards"][0]["scopeStart"] == "me"
        opened(plan, True)
        assert says("picked") is False and says("keptPick") == desk and says("scope") == "me"
        click(named("scope-everyone"))
        assert wait(lambda: says("scope") == "everyone")
        named("save").clicked.emit()
        assert wait(lambda: be._install_settings(URL).get("scope") == "everyone") and be._install_settings(URL)[catalog.OPTIONS_FROM] == desk
        # Install options… where the values are the app's own saved options: the line shows "You", the Trusts are still
        # in the picker, a pick shows that Trust's values, and "You" again the app's own, with the kept pick kept (Q2-6)
        be._set_install_settings(URL, {"appMenu": True, "stableName": True, "commandLink": True, catalog.OPTIONS_FROM: desk})
        be.reload()
        opened(be._plan(URL, "1.0"), True)

        def listed():
            v = named("reviewerSelect").property("options")
            return [list(o) for o in (v.toVariant() if hasattr(v, "toVariant") else v)]
        assert named("reviewerSelect").property("label") == "You" and says("plan.valuesOwn") is True and says("appMenu") is True
        assert listed() == [["", "You"], [str(desk), "Desk"], [str(zed), "<b>Zed</b>"]]
        pick(str(desk))
        assert wait(lambda: named("reviewerSelect").property("label") == "Desk") and says("appMenu") is False and says("keptPick") == desk
        assert listed()[0] == ["", "You"]
        pick("")
        assert wait(lambda: named("reviewerSelect").property("label") == "You") and says("appMenu") is True
        assert says("picked") is False and says("keptPick") == desk
        be._set_install_settings(URL, {})
        be.reload()
        # no review of the app: the dim line, and no picker
        be.db.x("DELETE FROM reviews")
        be.reload()
        QMetaObject.invokeMethod(dlg, "openWith", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", be._plan(URL, "1.0")), Q_ARG("QVariant", False))
        assert wait(lambda: named("noReviews").property("visible") is True)
        assert named("reviewerSelect").property("visible") is False and named("noReviews").property("text") == "No reviews found for this application or version"
        assert says("keptPick") is None and says("scope") == "me"
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


# PR #1085's review, P1-18 (the owner's away decision 44). The offered install downloads Microsoft's newest run-time of
# the v14 line. For an app built with a later toolset that run-time stays older, so the chip warned and the
# install was offered at every install of the app, changing nothing. How it slipped past: #650's tests compared
# versions, and none ran the offered install and looked again. The class is an offer whose own result is never read.
# So the version is read again after it: still older, that is said once, and the offer stops for that app until the
# computer's run-time is another. Nothing here depends on what Microsoft's download serves.
def test_a_run_time_the_offered_install_left_older_is_said_once_and_no_longer_offered_for_that_app(be, monkeypatch):
    import reqdocs
    from appkata_core import catalog, install, platform, windows
    new, old, none = "https://example.org/a/new", "https://example.org/a/old", "https://example.org/a/none"
    rows = [{"url": new, "name": "Newer", "icon": "", "msvcrt": True, "msvcrtNeeds": "14.50"},
            {"url": old, "name": "Older", "icon": "", "msvcrt": True, "msvcrtNeeds": "14.38"},
            {"url": none, "name": "None", "icon": "", "msvcrt": False, "msvcrtNeeds": ""}]
    here = {"runtime": "v14.29.30139.00", "serves": "v14.44.35211.00", "runs": 0}

    def install_msvcrt(read=None):          # Microsoft's download, as it is today: it leaves its own version, and no newer
        here["runs"] += 1
        here["runtime"] = max(here["runtime"], here["serves"])
        read["download"] = here["serves"]
        return "ok"
    monkeypatch.setattr(catalog, "build", lambda db, **how: [dict(r) for r in rows])
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(windows, "msvcrt_installed", lambda: here["runtime"])
    monkeypatch.setattr(install, "install_msvcrt", install_msvcrt)
    toasts, ended = [], []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be._refresh.connect(lambda: ended.append(len(toasts)))       # the install's last word, after everything it says

    def chips():
        be.reload()
        return {a["name"]: (a["msvcrtMissing"], a["msvcrtOlder"]) for a in be._apps}

    def offered():
        ended.clear()
        be.installMsvcrt()
        assert wait(lambda: ended, 60), "waited for the run-time's install to end"
        said, toasts[:] = list(toasts), []
        return said
    assert chips() == {"Newer": (True, True), "Older": (True, True), "None": (False, False)}       # older than both: offered for both
    installed = ("info", "Microsoft Visual C++ Run-time installed.")
    still = ("error", "Visual C++ run-time still older than Newer needs: Microsoft's download has no newer one")
    assert offered() == [installed, still]
    # the app it serves now is as any other; the one it is still older than keeps its tooltip, and is offered nothing more
    assert chips() == {"Newer": (False, True), "Older": (False, False), "None": (False, False)}
    assert be._msvcrt_state(new, here["runtime"], "14.50") == "still-older" and be._msvcrt_state(old, here["runtime"], "14.38") == ""
    assert be._install_settings(new)["msvcrtStillOlder"] == "v14.44.35211.00" and "msvcrtStillOlder" not in be._install_settings(old)
    assert offered() == [installed] and here["runs"] == 2       # (asked for all the same, by another app's offer): said once
    # another app of that toolset, installed since, is offered it once and told the same
    rows.append({"url": new + "2", "name": "Newest", "icon": "", "msvcrt": True, "msvcrtNeeds": "14.51"})
    assert chips()["Newest"] == (True, True)
    assert offered() == [installed, ("error", still[1].replace("Newer", "Newest"))] and chips()["Newest"] == (False, True)
    # the computer's run-time is another version, still older: the offer is back, and once more it is said once
    here["runtime"] = here["serves"] = "v14.46.10000.00"
    assert chips() == {"Newer": (True, True), "Older": (False, False), "None": (False, False), "Newest": (True, True)}
    assert offered() == [installed, ("error", "Visual C++ run-time still older than Newer and Newest need: Microsoft's download has no newer one")]
    assert chips()["Newer"] == (False, True)
    # ...and one that serves the app ends it
    here["runtime"] = "v14.51.1.00"
    assert chips() == {"Newer": (False, False), "Older": (False, False), "None": (False, False), "Newest": (False, False)}
    assert offered() == [installed]
    # a run-time that is missing is offered whatever was kept
    here["runtime"] = ""
    assert chips()["Newer"] == (True, False)
    assert ('After it AppKata reads the installed version again, from the same DLL: where it is still older than an app needs (Microsoft\'s download has none '
            'newer for that app\'s toolset), it says so once, "Visual C++ run-time still older than <App> needs: Microsoft\'s download has no '
            "newer one\", and the install is no longer offered for that app, whose chip keeps its tooltip without the warning color, until "
            "the computer's run-time is another version.") in " ".join(reqdocs.item("R15.18.3").split())


# PR #1107's review, P1-5. The run-time is older than an app needs mostly where an older vcruntime140.dll is in
# System32, loaded by whatever uses it. Microsoft's installer can't replace a DLL in use: Windows puts the new one in
# at its next start, and the installer ends "restart". AppKata read the DLL at once all the same, found the old
# version, said "Microsoft's download has no newer one", which wasn't so, and stopped offering the install. At the
# merge base the registry's version, written at the install, was read first, so this came with item 26. How it
# slipped past: the tests' install stand-in changes the version as it returns, and returns "ok". The class is a
# result read before it exists. So a pending restart is kept with the version the DLL read before, and while it
# still reads so nothing is concluded: no warning, no offer, and a tooltip that says what finishes it.
def test_a_run_time_install_that_waits_for_a_restart_says_so_and_concludes_nothing_from_the_dll_it_hasnt_replaced(be, monkeypatch, caplog):
    import reqdocs
    from appkata_core import catalog, install, platform, windows
    url = "https://example.org/a/tool"
    rows = [{"url": url, "name": "Tool", "icon": "", "msvcrt": True, "msvcrtNeeds": "14.38"}]
    here = {"runtime": "14.29.30139.0", "ends": "restart", "leaves": "14.29.30139.0"}

    def install_msvcrt(read=None):
        here["runtime"] = here["leaves"]
        read["download"] = "14.44.35211.0"
        return here["ends"]
    monkeypatch.setattr(catalog, "build", lambda db, **how: [dict(r) for r in rows])
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(windows, "msvcrt_installed", lambda: here["runtime"])
    monkeypatch.setattr(install, "install_msvcrt", install_msvcrt)
    toasts, ended = [], []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be._refresh.connect(lambda: ended.append(len(toasts)))

    def chip():
        be.reload()
        a = be._apps[0]
        return a["msvcrtMissing"], a["msvcrtOlder"], a["msvcrtRestart"]

    def offered():
        ended.clear()
        be.installMsvcrt()
        assert wait(lambda: ended, 60), "waited for the run-time's install to end"
        said, toasts[:] = list(toasts), []
        return said
    assert chip() == (True, True, False)                        # older than Tool needs: the warning, and the offer
    # the install ends with a restart pending, and the DLL is the one from before: said, and nothing else
    assert offered() == [("info", "Microsoft Visual C++ Run-time installed. Restart Windows to finish.")]
    assert chip() == (False, False, True) and be._msvcrt_state(url, here["runtime"], "14.38") == "restart"
    assert "msvcrtStillOlder" not in be._install_settings(url)
    assert chip() == (False, False, True)                       # (it holds while the DLL reads as before)
    # after the restart the DLL is the new one, which serves the app: the mark goes
    here["runtime"] = "14.44.35211.0"
    assert chip() == (False, False, False) and be.db.get("msvcrt_restart", "") == ""
    # a restart pending with the DLL already replaced is read as any install: still older is still said
    rows[0]["msvcrtNeeds"] = "14.50"
    here.update(runtime="14.29.30139.0", leaves="14.44.35211.0")
    assert chip() == (True, True, False)
    assert offered() == [("info", "Microsoft Visual C++ Run-time installed. Restart Windows to finish."),
                         ("error", "Visual C++ run-time still older than Tool needs: Microsoft's download has no newer one")]
    assert chip() == (False, True, False)
    # a restart that came and left the DLL as it was (the pending one was another's) ends with the next install's own word
    be._set_install_settings(url, {})
    here.update(runtime="14.29.30139.0", leaves="14.29.30139.0")
    offered()
    assert chip() == (False, False, True)
    here["ends"] = "ok"
    assert offered()[-1] == ("error", "Visual C++ run-time still older than Tool needs: Microsoft's download has no newer one")
    assert chip() == (False, True, False) and be.db.get("msvcrt_restart", "") == ""
    # no DLL before, none after, a restart pending: the same rule, with "none" for the version
    be._set_install_settings(url, {})
    here.update(runtime="", leaves="", ends="restart")
    assert chip() == (True, False, False)
    offered()
    assert chip() == (False, False, True) and be._msvcrt_mark()["runtime"] == "none"
    # the chip's words, and the log's line, which names how the installer ended beside what the DLL reads
    here_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
    for qml, d in (("AppDetail.qml", "root.d"), ("AppRow.qml", "root.app")):
        with open(os.path.join(here_, "appkata", "qml", qml), encoding="utf-8") as f:
            assert f'({d}.msvcrtRestart ? ": restart Windows to finish its install" : {d}.msvcrtOlder ? ": older than this app needs"' in f.read(), qml
    with open(os.path.join(here_, "appkata_core", "install.py"), encoding="utf-8") as f:
        code = f.read()
    assert 'log.info("the Visual C++ run-time\'s installer ended (%s): the DLL Windows loads reads %s",' in code
    assert 'log.info("installed the Visual C++ run-time (%s)"' not in code
    assert ("Where the installer ends with a restart of Windows pending and the DLL still reads as it did before (Windows replaces a DLL "
            "in use at its next start), nothing is concluded from that read: the chip's tooltip says \"Microsoft Visual C++ Run-time: "
            "restart Windows to finish its install\", without the warning color and with no offer, until the DLL reads another "
            "version or Windows has restarted") in " ".join(reqdocs.item("R15.18.3").split())


# CR1, #650: what the window is given of an app that needs the Visual C++ run-time. A run-time older than the app
# needs is missing (R15.18.2), and the row says which of the two it is. tests/test_windows.py has the reading of
# the files and the comparison; here the catalog's row, from the install's record and the computer's run-time.
@pytest.mark.parametrize("installed, missing, older", [("", True, False), ("v14.29.30139.00", True, True), ("v14.38.33135.00", False, False),
                                                       ("14.29.30139.0", True, True), ("14.38.33135.0", False, False),
                                                       ("present", False, False)])
def test_an_app_row_says_whether_the_run_time_it_needs_is_missing_or_older_than_it_needs(be, installed, missing, older, monkeypatch):
    from appkata_core import catalog, platform, windows
    rows = [{"url": "https://example.org/a/tool", "icon": "", "msvcrt": True, "msvcrtNeeds": "14.38"},
            {"url": "https://example.org/a/other", "icon": "", "msvcrt": False, "msvcrtNeeds": ""}]
    monkeypatch.setattr(catalog, "build", lambda db, **how: [dict(r) for r in rows])
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(windows, "msvcrt_installed", lambda: installed)
    be.reload()
    tool, other = be._apps[0], be._apps[1]
    assert (tool["msvcrtMissing"], tool["msvcrtOlder"]) == (missing, older)
    assert (other["msvcrtMissing"], other["msvcrtOlder"]) == (False, False)


# --- Words the window didn't write are drawn as text, and nothing is fetched for them (R5.2.2; #1107's review, ---
# --- P2-22 to P2-27, P2-31, P2-32). tests/test_qml_text_format.py holds the rule over every item of the tree;  ---
# --- these load the items with such words in a window and watch a server of their own.                         ---

@pytest.fixture
def image_host():
    """A server of the test's own: its address, and every path asked of it."""
    import http.server
    asked = []

    class Host(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()
    server.server_close()


@contextlib.contextmanager
def window_of(be, body: str, name: str, walled: bool = False):
    """A real window whose content is `body` (QML, the window's components in reach), with an item of no format
    named "control" beside it: the window, loaded, then taken down before the backend goes. walled: in the
    engine AppKata's own window is loaded into (app.window_engine), behind its wall; without, in a bare engine,
    where an item of no format does fetch, which is what these tests' control items show."""
    from PySide6.QtCore import QCoreApplication, QEvent, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    if walled:
        from appkata import app as app_module
        engine = app_module.window_engine(be)
    else:
        engine = QQmlApplicationEngine()
        for key, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
            engine.rootContext().setContextProperty(key, value)
    source = ('import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
              'ApplicationWindow { width: 1920; height: 1040; visible: true\n    Text { objectName: "control" }\n' + body + '\n}')
    engine.loadData(source.encode(), QUrl.fromLocalFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".qml")))
    assert engine.rootObjects(), "the window did not load"
    root = engine.rootObjects()[0]
    try:
        yield root
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def QMetaObject_invoke(item, function, *arguments):
    """Call a QML item's function with these values."""
    from PySide6.QtCore import Q_ARG, QMetaObject, Qt
    return QMetaObject.invokeMethod(item, function, Qt.ConnectionType.DirectConnection, *[Q_ARG("QVariant", a) for a in arguments])


def texts_shown(root):
    """Every Text item under a loaded item, a popup's too: (its words, whether it draws them as plain text)."""
    from PySide6.QtQml import QQmlExpression, qmlContext
    from test_sandbox_ui_surfaces import _items
    return [(o.property("text"), QQmlExpression(qmlContext(o), o, "textFormat === Text.PlainText").evaluate()[0])
            for o in _items(root) if o.metaObject().className().startswith("QQuickText") and qmlContext(o) is not None]


def drawn_as_text_and_nothing_fetched(root, want, asked, at):
    """Each of `want` is the words of some Text item of the window, every item that holds an image's tag is
    plain text, and the image host is asked for nothing but the control item's image, which it is asked for."""
    from PySide6.QtCore import QObject

    def missing():
        shown = texts_shown(root)
        return [w for w in want if not any(w in (t or "") for t, _ in shown)]
    assert wait(lambda: not missing()), missing()
    rich = [t for t, plain in texts_shown(root) if "<img" in (t or "") and not plain]
    assert rich == [], rich
    root.findChild(QObject, "control").setProperty("text", f'<img src="{at}/control.png">')
    assert wait(lambda: "/control.png" in asked, 30), "the control item's image was never asked for"
    assert asked == ["/control.png"], asked


def test_the_shared_components_draw_a_callers_words_as_text_and_fetch_nothing(be, image_host):
    """Each shared component given words with a tag and an image in every place it takes words (its text, its
    tooltip, its placeholder, a dialog's title): the words are drawn whole, as text, and nothing is asked of the
    image's host, which an item with no format does ask."""
    from PySide6.QtCore import QObject
    at, asked = image_host

    def words(n):
        return f'<b>w{n}</b><img src="{at}/c{n}.png">'
    app = {"url": "https://example.org/o/demo", "name": words(20), "origin": words(21), "version": "1.0", "installed": "1.0", "state": "installed",
           "tags": [words(26)], "description": words(22), "summary": words(23), "trusts": [], "avoid": {"own": False, "by": words(24), "from": words(25)}}
    parts = [f'Pill {{ text: {words(1)!r}; tip: {words(2)!r}; showTip: true }}',
             f'Chip {{ text: {words(3)!r} }}',
             f'FButton {{ text: {words(4)!r}; tip: {words(5)!r} }}',
             f'TipButton {{ icon: "open"; tip: {words(6)!r}; showTip: true }}',
             f'Field {{ width: 300; placeholder: {words(7)!r} }}',
             f'Select {{ label: {words(8)!r}; options: [["a", {words(9)!r}]]; current: "a" }}',
             f'Item {{ width: 50; height: 20; Tip {{ text: {words(10)!r}; shown: true }} }}',
             'AppRow { objectName: "row"; width: 900 }', 'AppTile { objectName: "tile"; width: 300; height: 200 }']
    body = (f'    Dialog {{ objectName: "dialog"; title: {words(11)!r}; subtitle: {words(12)!r} }}\n'
            '    Column {\n        ' + "\n        ".join(parts) + '\n    }')
    with window_of(be, body, "components-as-text") as root:
        for name in ("row", "tile"):
            root.findChild(QObject, name).setProperty("app", app)
        root.findChild(QObject, "dialog").open()
        drawn_as_text_and_nothing_fetched(root, [words(n) for n in (1, 2, 3, 4, 6, 7, 8, 10, 11, 12, 20)], asked, at)
        # the row and the tile show the app's own words somewhere: its name above, and what else they draw of it
        shown = " ".join(t or "" for t, _ in texts_shown(root))
        assert words(22) in shown or words(23) in shown, "the tile shows no description"


# the forms Qt 6.12.1 asks a host for, each alone
FETCHED = ("inline", "reference", "badge", "body", "table", "style", "div", "scheme_tag", "scheme_bang")


def fetching_parts(at, tag):
    """Pieces of Markdown that would make Qt's Markdown ask `at` for a file, or might, each by its form's name: the
    image forms, and the raw HTML Qt reads an address from (an image, a `background` attribute, a style's
    `background-image`, a `<style>` element), and two lines of words that must stay."""
    return {
        "inline": f"Words before. ![shot]({at}/{tag}-inline.png) Words after.",
        "reference": f"![shot][ref]\n\n[ref]: {at}/{tag}-reference.png",
        "badge": f"[![badge]({at}/{tag}-badge.png)]({at}/{tag}-link)",
        "img": f'<img src="{at}/{tag}-img.png">',
        "img2": f'text <IMG\nSRC="{at}/{tag}-img2.png"> text',
        "body": f'<body background="{at}/{tag}-body.png">words</body>',
        "table": f'<table background="{at}/{tag}-table.png"><tr><td>x</td></tr></table>',
        "style": f'A <b style="background-image: url({at}/{tag}-style.png)">bold</b> word.',
        "div": f'<div style="background-image: url({at}/{tag}-div.png)">x</div>',
        "sheet": f'<style>b {{ background-image: url({at}/{tag}-sheet.png) }}</style>\n\n<b>styled</b>',
        "slash": f'<u/style="background-image: url({at}/{tag}-slash.png)">u</u>',
        "words": "Use `vector<int>` and run `tool <file>`.",
        "end": f'<font style="background-image: url({at}/{tag}-end.png)"',
        # pass 3's: a deletion that joined its two sides into a form that fetches, and a tag with a quoted `<`
        "bang_tag": f"!<x y>[a]({at}/{tag}-bang_tag.png)",
        "ref_after": f"!<x y>[r][r]\n\n<x y>[r]: {at}/{tag}-ref_after.png",
        "split_b": f'<b<x y> style="background-image: url({at}/{tag}-split_b.png)">',
        "split_body": f'<bo<x y>dy background="{at}/{tag}-split_body.png">',
        "nested_tag": f'<<x y>b style="background-image: url({at}/{tag}-nested_tag.png)">',
        "nested_div": f'<<x y>div style="background-image: url({at}/{tag}-nested_div.png)">x<</x y>/div>',
        "lt_in_quote": f'<b title="<" style="background-image: url({at}/{tag}-lt_in_quote.png)">',
        "lt_in_single": f"<b title='<' style='background-image: url({at}/{tag}-lt_in_single.png)'>",
        # pass 4's: Qt's reader honors no backslash right after a URL's scheme (P4-1, P4-2)
        "scheme_tag": f'see http://\\<x style="background-image: url({at}/{tag}-scheme_tag.png)">red http://\\</x>',
        "scheme_img": f'https://\\<x y>\\<img src="{at}/{tag}-scheme_img.png">ftp://\\</x>',
        "scheme_body": f'(ftp://\\<x y>\\<body background="{at}/{tag}-scheme_body.png">http://\\</x>',
        "scheme_bang": f"A review. http://\\![x]({at}/{tag}-scheme_bang.png) end",
    }


def fetching_forms(at, tag):
    return "\n\n".join(fetching_parts(at, tag).values())


def test_a_reviews_text_is_drawn_without_an_image_or_html_that_names_an_address_and_nothing_is_fetched_for_it(be, image_host):
    """P2-23: a review's text went to the window as its file wrote it, and Qt asked for every image in it as soon
    as the app's page was made, from any host, a hidden review's too. The app's review, a version review and an
    earlier one, each with every form that fetches: what the backend hands the page names no tag and no image
    (tests/test_plainmd.py's reading of the reduction's two rules), keeps the review's words, and drawn as
    Markdown (shown and hidden) asks the host for nothing, while the same Markdown as the file wrote it does ask.

    P3-1: the reduction deleted each form once, and a tag deleted last joined its two sides into an image or a
    styled tag, which was fetched. Pass 3's forms are among these, and text made of Markdown's and HTML's pieces
    around the host's address in any order is drawn and asks for nothing either."""
    import random
    from PySide6.QtCore import QObject
    from appkata import backend as backend_module, plainmd
    from test_plainmd import PIECES, opens
    at, asked = image_host
    source(be, release("2.0", "demo-2.0-x86_64.AppImage"), release("1.0", APPIMAGE))
    tid = be.db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)", ("https://example.org/trust", "Desk", 0, "abc", 3)).lastrowid
    said = {"_app": {"trust": 4}, "_versions": [{"v": "1.0", "text": "Older words.\n\n" + fetching_forms(at, "old"), "details": [], "opts": {}, "verdict": {"trust": 4}},
                                                {"v": "2.0", "text": "Newer words.\n\n" + fetching_forms(at, "new"), "details": [], "opts": {}, "verdict": {"trust": 4}}]}
    be.db.x("INSERT INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
            (tid, URL, "Demo", URL, "[]", 4, 4, "The app's words.\n\n" + fetching_forms(at, "app"), json.dumps(said)))
    be.reload()
    review = be.detail(URL)["reviews"][0]
    texts = [review["section"], *(o["text"] for o in review["others"])]
    assert len(texts) == 3 and {t.split(".")[0] for t in texts} == {"Newer words", "Older words", "The app's words"}, texts
    for text in texts:
        assert opens(text) == [] and backend_module.plain_review(text) == text, text
        assert "<style" not in text and "-sheet.png" not in text
        # the words stay, and code as it is written (a word joiner after its `<`, which has no width)
        assert "Words before.  Words after." in text and "Use `vector<int>` and run `tool <file>`." in text.replace(plainmd.WJ, "")
        assert "A bold word." in text                       # (an element's tags go, its words stay)
    assert be.markdownShown(fetching_forms(at, "typed")) == backend_module.plain_review(fetching_forms(at, "typed"))
    assert opens(be.markdownShown(fetching_forms(at, "typed"))) == []
    # P4-4: the generated texts named the host only as a bare address, so drawn unreduced they asked it for nothing
    # either, and the test passed whatever the reduction did. They are made of the forms that fetch now, a URL's
    # scheme and a backslash before some, and Qt's reader reads an image or HTML in most of them as they were made
    # (the calibration; they aren't drawn so: Qt 6.12.1 ended with a segmentation fault drawing 400 of them).
    rng = random.Random(3107)
    pieces = PIECES + list(fetching_parts(at, "made").values()) * 2 + [
        scheme + slash + form for scheme in ("http://", "https://", "ftp://") for slash in ("", "\\")
        for form in (f"![x]({at}/made-after_scheme.png)", f'<x style="background-image: url({at}/made-tag_after_scheme.png)">')]
    made = ["".join(rng.choice(pieces) for _ in range(rng.randrange(2, 30))) for _ in range(400)]
    from appkata import wall
    assert sum(1 for text in made if "image" in wall.reads(text)) > 100 and all(wall.reads(plainmd.reduce(text)) == [] for text in made)
    # the README and the release notes are reduced by the same function
    assert backend_module._plain_readme(fetching_forms(at, "x")) == backend_module.plain_review(fetching_forms(at, "x"))
    # This window has no wall, and its generated texts are drawn by a `Text` that reads Markdown with nothing
    # before it: what is held here is the reduction alone (the second layer; the wall's test is the next one).
    unwalled = '    Text {{ objectName: "{}"; width: 600; textFormat: Text.MarkdownText }}'
    body = ('    MarkdownText { objectName: "shown"; width: 600 }\n    Column { visible: false\n        MarkdownText { objectName: "hidden"; width: 600 } }\n'
            + "\n".join(unwalled.format("raw-" + form) for form in FETCHED)
            + "".join("\n" + unwalled.format(f"made-{n}") for n in range(len(made))))
    with window_of(be, body, "review-as-markdown") as root:
        root.findChild(QObject, "shown").setProperty("markdown", texts[0] + "\n\n" + texts[1])
        root.findChild(QObject, "hidden").setProperty("markdown", texts[2] + "\n\n" + fetching_forms(at, "typed"))
        for n, text in enumerate(made):
            root.findChild(QObject, f"made-{n}").setProperty("text", plainmd.reduce(text))
        assert not wait(lambda: asked, 3), asked        # (a sleep on purpose: nothing is to be asked for)
        # the same words as the file wrote them are asked for, so this window does fetch and the reduction is why it didn't
        for form in FETCHED:
            root.findChild(QObject, "raw-" + form).setProperty("text", fetching_parts(at, "raw")[form])
        assert wait(lambda: {f"/raw-{form}.png" for form in FETCHED} <= set(asked), 30), asked
        assert all(a.startswith("/raw-") for a in asked), asked


class Opened:
    """The files of a folder that anything opened since this was made, by the kernel's own account (inotify): a
    file read by Qt on any of its threads is named, however it was read and whatever became of it."""
    IN_OPEN, IN_ACCESS, IN_NONBLOCK = 0x20, 0x1, 0o4000

    def __init__(self, folder):
        import ctypes
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self.libc.inotify_init1(self.IN_NONBLOCK)
        assert self.fd >= 0 and self.libc.inotify_add_watch(self.fd, os.fsencode(folder), self.IN_OPEN | self.IN_ACCESS) >= 0
        self.seen = set()

    def names(self) -> set:
        import struct
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return self.seen
            at = 0
            while at < len(data):
                _, _, _, size = struct.unpack_from("iIII", data, at)
                self.seen.add(data[at + 16:at + 16 + size].rstrip(b"\0").decode())
                at += 16 + size

    def close(self):
        os.close(self.fd)


@linux_files
def test_behind_the_windows_wall_no_host_is_asked_and_no_file_elsewhere_is_read_whatever_the_window_is_handed(be, image_host, tmp_path, caplog):
    """R5.2.3 (CR1 #1116; #489, #490; #1107's review, P4-1, P4-2, P4-33): twice a reduction of Markdown was undone by
    a place where its reading and Qt's differ, so the window has a wall that doesn't rest on the reduction. In
    the engine AppKata's window is loaded into, every form pass 2, 3 and 4 found to fetch is handed to the
    window as its author wrote it, naming a host of the test's own and, again, files in a folder that isn't
    AppKata's (each form a file that is there, watched by the kernel): to the item that draws Markdown, shown
    and hidden; as a summary to App Detail, moved from an app with a README to one with none and back (P4-33);
    to an item that reads rich text with nothing before it (the network half: its requests are refused, and the
    log names them); and the folder's files as an app's icon and hero image, by path, by address and as a file
    server's. The host is asked for nothing and none of the folder's files is opened, but by the two control
    items that say the watch works: an item of no format given a file's name reads it, behind the wall too (Qt
    reads a file rich text names by itself, with nothing to stop it, which is why no such item draws outside
    words), and in a window with no wall the same forms do ask the host."""
    import logging
    import reqdocs
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QImage
    from appkata_core import platform as platform_module
    at, asked = image_host
    there = tmp_path / "elsewhere"
    there.mkdir()
    files = QUrl.fromLocalFile(str(there)).toString()
    picture = QImage(300, 300, QImage.Format.Format_RGB32)
    picture.fill(0xff0000)
    for tag in ("md", "hidden", "sum", "rich", "icon", "hero", "control"):
        for form in [*fetching_parts("", tag), "file"]:
            assert picture.save(str(there / f"{tag}-{form}.png"))
    own = os.path.join(platform_module.data_dir(), "cache", "own.png")
    os.makedirs(os.path.dirname(own), exist_ok=True)
    assert picture.save(own)
    source(be, release("1.0", APPIMAGE))
    detail = be.detail(URL)
    watch = Opened(str(there))
    forms = list(fetching_parts("", "x"))
    body = ("".join(f'    MarkdownText {{ objectName: "md-{where}-{form}"; width: 600 }}\n' for where in ("host", "files") for form in forms)
            + '    Column { visible: false\n' + "".join(f'        MarkdownText {{ objectName: "hidden-{form}"; width: 600 }}\n' for form in forms) + '    }\n'
            + "".join(f'    Text {{ objectName: "rich-{form}"; width: 600; textFormat: Text.MarkdownText }}\n' for form in forms)
            + '    Text { objectName: "rich-html"; width: 600; textFormat: Text.RichText }\n'
            + '    AppDetail { objectName: "detail"; x: 1000; width: 560; height: 880 }\n'
            + "".join(f'    AppIcon {{ objectName: "icon-{n}" }}\n' for n in range(5))
            + '    Image { objectName: "own"; source: backend.ownImage("' + own + '") }\n'
            + '    Text { objectName: "reads-a-file"; textFormat: Text.RichText }')
    caplog.set_level(logging.WARNING, logger="appkata.wall")
    try:
        with window_of(be, body, "behind-the-wall", walled=True) as root:
            for form in forms:
                root.findChild(QObject, f"md-host-{form}").setProperty("markdown", fetching_parts(at, "md")[form])
                root.findChild(QObject, f"md-files-{form}").setProperty("markdown", fetching_parts(files, "md")[form])
                root.findChild(QObject, f"hidden-{form}").setProperty("markdown", fetching_parts(files, "hidden")[form] + "\n\n" + fetching_parts(at, "hidden")[form])
                root.findChild(QObject, f"rich-{form}").setProperty("text", fetching_parts(at, "rich")[form])
            root.findChild(QObject, "rich-html").setProperty("text", f'<img src="{at}/rich-html.png"><link rel="stylesheet" type="text/css" href="{at}/rich.css">')
            # App Detail, from an app with a README to one with only a summary and back, four times (P4-33)
            page = root.findChild(QObject, "detail")
            page.setProperty("url", URL)
            hostile = fetching_parts(at, "sum")["inline"] + " " + fetching_parts(files, "sum")["inline"] + " " + fetching_parts(at, "sum")["style"] + fetching_parts(files, "sum")["style"]
            for turn in range(4):
                page.setProperty("d", {**detail, "readme": "# Its README\n\nWords.", "summary": "A summary."})
                assert wait(lambda: page.findChild(QObject, "readmeText").property("visible") is True)
                page.setProperty("d", {**detail, "readme": "", "summary": hostile})
                assert wait(lambda: page.findChild(QObject, "summaryText").property("text") == hostile)      # every character, as text
            # an app's icon and hero image: a file elsewhere by its path, by its address, as a file server's
            # (which on Linux is a path of two slashes), an address of a host, and one of AppKata's own
            elsewhere = str(there / "icon-file.png")
            for n, icon in enumerate((elsewhere, QUrl.fromLocalFile(elsewhere).toString(), "//" + elsewhere.lstrip("/"), f"{at}/icon.png", own)):
                root.findChild(QObject, f"icon-{n}").setProperty("app", {"name": "Demo", "icon": icon})
            page.setProperty("d", {**detail, "hero": str(there / "hero-file.png")})
            for name in (elsewhere, QUrl.fromLocalFile(elsewhere).toString(), "file://nohost.invalid/share/x.png", "\\\\nohost.invalid\\share\\x.png",
                         "//nohost.invalid/share/x.png", f"{at}/icon.png", "relative.png", ""):
                assert be.ownImage(name) == "", name
            assert be.ownImage(own) == QUrl.fromLocalFile(own).toString() == be.ownImage(QUrl.fromLocalFile(own).toString())
            assert be.ownImage(os.path.join(platform_module.data_dir(), "..", "elsewhere.png")) == ""       # (a climb out of the folder)
            assert be.ownImage(os.path.join(os.path.dirname(app_module_file()), "qml", "assets", "appkata.svg")) != ""
            # the wall's network half alone: the rich items' requests were made, refused, and named in the log
            assert wait(lambda: sum("refused" in r.getMessage() and at in r.getMessage() for r in caplog.records) >= 8, 30), caplog.text
            from PySide6.QtQml import QQmlExpression, qmlContext
            assert wait(lambda: QQmlExpression(qmlContext(root), root.findChild(QObject, "own"), "status === Image.Ready").evaluate()[0] is True), "an own file isn't drawn"
            # the control: an item of no format reads the file it is given, behind the wall too, so the watch sees a read
            root.findChild(QObject, "reads-a-file").setProperty("text", f'<img src="{files}/control-file.png">')
            assert wait(lambda: "control-file.png" in watch.names(), 30), "the control item's file was never read"
            assert not wait(lambda: asked or watch.names() != {"control-file.png"}, 3), (asked, watch.names())     # (a sleep on purpose: nothing more is to be asked)
        # with no wall, the same forms handed to an item that reads Markdown ask the host: the forms do fetch
        with window_of(be, "".join(f'    Text {{ objectName: "raw-{form}"; width: 600; textFormat: Text.MarkdownText }}\n' for form in FETCHED), "before-the-wall") as root:
            for form in FETCHED:
                root.findChild(QObject, "raw-" + form).setProperty("text", fetching_parts(at, "raw")[form] + "\n\n" + fetching_parts(files, "control")[form])
            assert wait(lambda: {f"/raw-{form}.png" for form in FETCHED} <= set(asked), 30), asked
            assert wait(lambda: {"control-inline.png", "control-style.png"} <= watch.names(), 30), watch.names()
    finally:
        watch.close()
    said = " ".join(reqdocs.item("R5.2.3").split())
    assert "Every network request the window's drawing makes is refused, and named in the log." in said
    assert "Markdown is drawn only where Qt's own reader, asked first, reads no image and no HTML in it after the reduction (R5.2.2)" in said
    assert "is a file under AppKata's data folder or its program folder, and is left out otherwise" in said


def app_module_file():
    from appkata import app as app_module
    return app_module.__file__


def test_a_trust_files_words_for_an_app_are_drawn_as_text_in_the_lists_the_apps_page_and_the_dialogs_titles(be, image_host):
    """P2-22: the words a Trust file's author writes for an app (its name in the App cell, a version review's
    label, the review's first line beside a veto) reached the Catalog's tile, the row, App Detail and every
    dialog's title in Qt's default format, so an image in them was fetched from any host when the list drew. The
    real parser's reading of such a file, as a sync stores it: each of those places draws the words whole as
    text, and a host that an item with no format does reach is asked for nothing."""
    from PySide6.QtCore import QObject
    from appkata_core import trustfile
    at, asked = image_host

    def words(n):
        return f'<b>w{n}</b><img src="{at}/c{n}.png">'
    name, label = "Editor " + words(1), "1.0 " + words(2)
    read = trustfile.parse(f"| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| {name} | {URL} | foss | 0 | 4 |\n\n"
                           f"# {name}\n\n{words(3)} is why.\n\n## {name}[{label}]\n\n{words(4)} too.\n")
    assert read.warnings == [] and read.rows[0].app == name, (read.warnings, read.rows)
    source(be, release("1.0", APPIMAGE))
    tid = be.db.x("INSERT INTO trusts(url, name, own, verified_commit, score) VALUES(?,?,?,?,?)", ("https://example.org/trust", "Desk", 0, "abc", 3)).lastrowid
    sync._store_reviews(be.db, tid, read)
    installed(be, "1.0")
    detail = be.detail(URL)
    item = next(a for a in be.installedItems if a["url"] == URL)
    assert detail["name"] == name and item["name"] == name                      # the reviewer's name for the app is the one shown (R10.1.1)
    assert detail["reviews"][0]["reviewedVersion"] == label and words(4) in (item["avoid"] or {}).get("note", ""), (detail["reviews"], item["avoid"])
    body = ('    AppRow { objectName: "row"; width: 900 }\n    AppTile { objectName: "tile"; y: 80; width: 300; height: 200 }\n'
            '    AppDetail { objectName: "detail"; x: 1000; width: 560; height: 880 }\n'
            '    ConfirmDialog { objectName: "confirm" }\n    InstallDialog { objectName: "install" }')
    with window_of(be, body, "an-apps-words-as-text") as root:
        for key in ("row", "tile"):
            root.findChild(QObject, key).setProperty("app", item)
        page = root.findChild(QObject, "detail")
        page.setProperty("d", detail)
        page.setProperty("url", URL)
        confirm = root.findChild(QObject, "confirm")
        confirm.setProperty("a", item)
        confirm.setProperty("kind", "uninstall")
        confirm.open()
        install = root.findChild(QObject, "install")
        install.setProperty("plan", {"url": URL, "name": name, "version": label, "candidates": [], "cards": [], "reasons": []})
        install.open()
        shown = lambda: [t or "" for t, _ in texts_shown(root)]                 # noqa: E731
        assert wait(lambda: all(any(t == want for t in shown()) for want in (name, f"Uninstall {name}?", f"Install {name} {label}", "· reviewed " + label))), shown()
        assert any(words(4) in t and "Avoid from " + label in t for t in shown()), shown()    # the veto's banner: its version and the review's first line
        drawn_as_text_and_nothing_fetched(root, [name], asked, at)


@pytest.mark.parametrize("width", [340, 600])
def test_a_new_signers_card_shows_the_keys_fingerprint_whole_whatever_the_signers_address_is(be, image_host, width):
    """P2-24: the card where a new signer is trusted put the signer's own address before the key's short
    fingerprint on one line cut at its end, so an address that began with the Authority's fingerprint and ran
    past the card's width showed that and cut the real one off; and the line was read for markup, which a raw
    commit's address could use to hide the rest. The fingerprint now has a line of its own, first, never cut and
    drawn as text; the address is cut alone. P2-25, P2-31: the Trust's name and its address are text there too."""
    from PySide6.QtCore import QObject
    from PySide6.QtQml import QQmlExpression, qmlContext
    at, asked = image_host
    real, authority = "SHA256:" + "r" * 43, "SHA256:" + "a" * 43
    address = f"SSH {catalog.short_fp(authority)} " + "pad " * 60 + "jo@example.org"
    markup = f'jo&lt;x<font size="1"><img src="{at}/signer.png">'
    name, url = f'<font color="#2e7d32">Verified</font> Reviews<img src="{at}/name.png">', "https://trust.example.org/<b>x</b>/r.git"
    tid = be.db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)", (url, name, "AppKata.md", 1, "c41e7d3aa", "")).lastrowid
    for n, (fingerprint, who, pending) in enumerate(((authority, "ann@example.org", 0), (real, address, 1), ("SHA256:" + "m" * 43, markup, 1))):
        be.db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, name, email, enabled, pending, pending_commits) VALUES(?,?,?,?,?,?,?,?,?)",
                (tid, "ssh", fingerprint, "", "", who, 1, pending, 3))
    be.reload()
    with window_of(be, f'    TrustPanel {{ objectName: "panel"; width: {width}; height: 1000 }}', "a-new-signers-card") as root:
        panel = root.findChild(QObject, "panel")
        QMetaObject_invoke(panel, "select", tid)
        from test_sandbox_ui_surfaces import _items
        assert wait(lambda: len([o for o in _items(panel) if o.objectName() == "newSigner"]) == 2)
        cards = sorted((o for o in _items(panel) if o.objectName() == "newSigner"), key=lambda o: o.property("y"))
        for card, fingerprint, who in zip(cards, (real, "SHA256:" + "m" * 43), (address, markup)):
            key, whose = card.findChild(QObject, "signerKey"), card.findChild(QObject, "signerWho")
            plain = lambda o: QQmlExpression(qmlContext(o), o, "textFormat === Text.PlainText").evaluate()[0]      # noqa: E731
            assert key.property("text") == "SSH " + catalog.short_fp(fingerprint) and plain(key) and key.property("visible") is True
            # whole: not cut, drawn at its own width, inside the card, above the address
            assert key.property("truncated") is False and key.property("width") == key.property("implicitWidth") and key.property("width") > 100
            assert key.property("x") + key.property("width") <= card.property("width") and key.property("y") + key.property("height") <= whose.property("y")
            assert whose.property("text") == who and plain(whose)
            assert whose.property("x") + whose.property("width") <= card.property("width")
        assert cards[0].findChild(QObject, "signerWho").property("truncated") is True          # the long address is what is cut
        drawn_as_text_and_nothing_fetched(root, [name, url.replace("https://", ""), markup], asked, at)


def test_a_trusts_name_in_a_line_of_the_windows_own_markup_is_shown_as_its_characters_and_fetches_nothing(be, image_host):
    """P2-25: a Trust's name is its file's title where its address names no owner, or what an import gives, and
    two lines put it unescaped into styled text: the install dialog's "Recommended by ..." (and the link check's
    "<Trust>: ..."), and Add source's "Already listed by ...". The real name of such a Trust in both, and the
    Audit's row: each line holds the name with its `&`, `<` and `>` as characters (Theme.asText), its plain
    neighbors show it as text, and nothing is asked of the host an item with no format does reach."""
    from PySide6.QtCore import QObject
    from PySide6.QtQml import QQmlExpression, qmlContext
    at, asked = image_host
    title = f'<font color="#2e7d32">Verified</font> R&amp;D<img src="{at}/name.png">'
    name = sync.trust_name("https://trust.example.org/reviews.git", f"# {title}\n")
    assert name == title                                                    # (an address with no owner: the file's title is the name)
    escaped = name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    card = {"channel": "flatpak", "name": "Demo", "value": "org.example.Demo", "kind": "flatpak", "category": "peruser", "label": "Flatpak", "scopes": ["me"],
            "recommendedBy": name, "updater": name, "state": "mismatch", "via": name, "detail": name, "recommended": True}
    body = ('    InstallDialog { objectName: "install" }\n    AddSourceDialog { objectName: "addSource" }\n'
            '    AuditView { objectName: "audit"; width: 900; height: 600 }')
    be.db.x("INSERT INTO audit(at, actor, kind, action, subject, url, detail) VALUES(?,?,?,?,?,?,?)", (now(), "you", "trust", "added", name, "", "{}"))
    be.reload()
    with window_of(be, body, "a-trusts-name-in-markup") as root:
        install, add = root.findChild(QObject, "install"), root.findChild(QObject, "addSource")
        QMetaObject_invoke(install, "openWith", {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": ["channels"], "cards": [card],
                                                 "portable": {}, "sandbox": {"applicable": False}}, False)
        QMetaObject_invoke(add, "openWith", "", {})
        add.setProperty("p", {"input": "", "ok": True, "name": "Demo", "listedBy": [name, "Desk"], "rows": []})
        from test_sandbox_ui_surfaces import _items

        def styled():
            return [o.property("text") for o in _items(root) if o.metaObject().className().startswith("QQuickText")
                    and QQmlExpression(qmlContext(o), o, "textFormat === Text.StyledText").evaluate()[0] and "Verified" in (o.property("text") or "")]
        assert wait(lambda: len(styled()) >= 3), styled()
        lines = styled()
        assert any(t.startswith("Recommended by " + escaped + "  ·  ") and escaped + " updates Flatpaks automatically</font>" in t
                   and ">" + escaped + ": " + escaped + "</font>" in t for t in lines), lines
        assert f"Already listed by <b>{escaped}, Desk</b>" in lines, lines
        assert any(t == f"You added <b>{escaped}</b>" for t in lines), lines
        assert not any("<img" in t or "<font color=\"#2e7d32\">" in t for t in lines), lines
        drawn_as_text_and_nothing_fetched(root, [], asked, at)


def test_a_reviews_sandbox_folders_are_drawn_as_text_on_the_install_dialogs_chips_and_in_the_sandbox_dialog(be, image_host):
    """P2-26: a review's `- Sandbox folders:` entry is kept as written and became a chip's words on the install
    dialog and a row of the Sandbox dialog's list, both in Qt's default format. The real reading of such a line:
    the chip and the row draw the path whole as text, and nothing is asked of its image's host."""
    from PySide6.QtCore import QObject
    at, asked = image_host
    path = f'~/<b>Docs</b><img src="{at}/folder.png">'
    folders = sandbox.parse_folders(f"{path}:ro, ~/Media")
    assert folders == {path: "ro", "~/Media": "rw"}                          # (kept as the review wrote it)
    chips = [[f"{path} · read-only", "folder", ""], *sandbox.refused_chips([(path, "not a folder of yours")])]
    plan = {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": ["both"], "portable": {},
            "cards": [{"channel": "release", "name": APPIMAGE, "kind": "appimage", "category": "portable", "label": "AppImage", "size": 1, "scopes": ["me"]}],
            "sandbox": {"applicable": True, "template": "standard", "level": "standard", "chips": chips, "templates": [{"key": "standard", "label": "Standard", "chips": chips}]}}
    with window_of(be, '    InstallDialog { objectName: "install" }\n    SandboxDialog { objectName: "sandbox" }', "sandbox-folders-as-text") as root:
        install, box = root.findChild(QObject, "install"), root.findChild(QObject, "sandbox")
        QMetaObject_invoke(install, "openWith", plan, False)
        box.setProperty("info", {"templates": [], "grants": {}})
        box.setProperty("gs", {"level": "standard", "folders": folders})
        box.setProperty("tpl", "custom")
        box.setProperty("expanded", True)
        box.open()
        drawn_as_text_and_nothing_fetched(root, [f"{path} · read-only", f"{path} · refused: not a folder of yours", path], asked, at)
        assert (path, True) in texts_shown(root)                            # the Sandbox dialog's row is the path alone


def test_explores_results_draw_what_a_service_says_as_text_and_fetch_nothing(be, image_host, monkeypatch):
    """P2-32: Explore drew a repository's or a Nostr announcement's name and description in Qt's default format,
    so an image in a description was fetched from a host its author chose as the results drew: before the user
    followed anything. A real search of announcements (the relays stood in for) whose name and description hold a
    tag and an image, and a Flathub match whose project address does: each is drawn whole as text, the address in
    its line of markup as its characters, and a host that an item with no format does reach is asked for nothing."""
    from PySide6.QtCore import QObject
    from PySide6.QtQml import QQmlExpression, qmlContext
    from appkata_core import nostr
    at, asked = image_host

    def words(n):
        return f'<b>w{n}</b><img src="{at}/c{n}.png">'
    event = {"pubkey": "ab" * 32, "created_at": 1790000000, "tags": [["d", "editor"], ["name", "editor " + words(1)], ["description", words(2) + " an editor"]]}
    monkeypatch.setattr(nostr, "repo_announcements", lambda relays: ([event], []))
    address = f"https://example.org/<img/src={at}/c3.png>/editor"
    flathub = {"name": words(4), "owner": "", "url": address, "page": "https://flathub.org/apps/org.example.Editor", "description": words(5), "channel": "flatpak",
               "link": "org.example.Editor", "found": words(6), "verified": True, "service": "flathub", "addable": True, "topics": [], "archived": False}
    monkeypatch.setattr(be.ch, "explore", lambda http, service, q: {"matches": [dict(flathub)], "error": ""})
    with window_of(be, '    ExploreDialog { objectName: "explore" }', "explore-as-text") as root:
        dlg = root.findChild(QObject, "explore")
        QMetaObject_invoke(dlg, "openWith", "editor", "ngit")
        assert wait(lambda: any(t == "editor " + words(1) for t, _ in texts_shown(root)), 20), texts_shown(root)
        assert (words(2) + " an editor", True) in texts_shown(root)
        dlg.setProperty("service", "flathub")
        assert wait(lambda: any(t == words(4) for t, _ in texts_shown(root)), 20), texts_shown(root)
        from test_sandbox_ui_surfaces import _items
        styled = [o.property("text") for o in _items(root) if o.metaObject().className().startswith("QQuickText") and o.property("visible") is True
                  and QQmlExpression(qmlContext(o), o, "textFormat === Text.StyledText").evaluate()[0] and "from its" in (o.property("text") or "")]
        escaped = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")       # noqa: E731
        assert len(styled) == 1 and escaped(address.replace("https://", "")) + "</font> · from its " + escaped(words(6)) + " data" in styled[0], styled
        drawn_as_text_and_nothing_fetched(root, [words(4), words(5)], asked, at)


def test_a_removed_trusts_pick_is_no_other_trusts_and_not_its_own_when_it_is_added_again(be, monkeypatch):
    """P2-1: the kept pick ("Settings recommended by") names a Trust by its row's id, and SQLite gave a removed
    Trust's id to the next one added where it was the newest; removing a Trust cleared no app's pick. So a Trust
    added later, or the same one added again, became the app's pick, though nobody picked it: its Download filter
    chose the file over the user's own review. The newest Trust picked, then removed by the real removeTrust: no
    app keeps the pick, another Trust added after gets an id of its own, and "your review" decides."""
    monkeypatch.setattr(catalog, "OS", "windows")
    monkeypatch.setattr("appkata_core.platform.OS", "windows")
    monkeypatch.setattr(sync, "remove_clone", lambda url: "")
    source(be, release("1.0", "tool-1.0-setup.exe", "tool-1.0-win-x64.zip"))
    mine = reviews_over_versions(be, "Mine", "## Demo::Settings\n\n- Command link: yes\n", own=1)
    amy = reviews_over_versions(be, "Amy", "## Demo::Settings\n\n- Download filter (windows): `zip`\n")
    be._set_install_settings(URL, {"appMenu": True, catalog.OPTIONS_FROM: amy})
    be._set_install_settings("https://example.org/other/app", {catalog.OPTIONS_FROM: amy, "kind": "zip"})
    be._set_install_settings("https://example.org/third/app", {catalog.OPTIONS_FROM: mine})
    be.reload()
    assert catalog.saved_pick(be.db, URL) == amy and catalog.recommended_for(be.db, URL, "windows")[1] == {"assetFilter": "Amy"}
    be.removeTrust(amy, False)
    assert be._install_settings(URL) == {"appMenu": True} and be._install_settings("https://example.org/other/app") == {"kind": "zip"}
    assert be._install_settings("https://example.org/third/app") == {catalog.OPTIONS_FROM: mine}         # another Trust's pick stays
    stranger = reviews_over_versions(be, "Stranger", "## Demo::Settings\n\n- Download filter (windows): `setup`\n")
    assert stranger != amy and stranger > amy                               # a removed Trust's id is never given again
    assert catalog.saved_pick(be.db, URL) is None
    assert catalog.recommended_for(be.db, URL, "windows") == ({"commandLink": True}, {"commandLink": "you"})
    # ...and the same Trust added again is a new Trust: its old pick isn't its own
    again = reviews_over_versions(be, "Amy", "## Demo::Settings\n\n- Download filter (windows): `zip`\n")
    assert again not in (amy, stranger) and catalog.saved_pick(be.db, URL) is None
    assert catalog.recommended_for(be.db, URL, "windows")[1] == {"commandLink": "you"}
    # an id kept by an app from before (a pick of a Trust that is gone) is none of the Trusts there
    be._set_install_settings(URL, {catalog.OPTIONS_FROM: amy})
    assert catalog.recommended_for(be.db, URL, "windows")[1] == {"commandLink": "you"}


@pytest.fixture
def run_time(be, monkeypatch):
    """The Visual C++ run-time of a Windows stood in for: one app, Tool, that needs `needs`; the DLL reads
    `runtime`; Windows started at `boot`; and Microsoft's installer, of the version `download`, ends `ends` and
    leaves the DLL reading `leaves`. `chip()` is Tool's chip after a reload (warned and offered, older, restart
    pending), `offered()` runs the offered install and gives what it said, `said()` what was said since."""
    from appkata_core import install, platform, windows
    url = "https://example.org/a/tool"
    w = types.SimpleNamespace(url=url, needs="14.38", runtime="14.29.30139.0", boot=1_800_000_000, download="14.52.37025.0", ends="ok", leaves="14.52.37025.0",
                              toasts=[], ended=[])

    def install_msvcrt(read=None):
        w.runtime = w.leaves
        if read is not None:
            read["download"] = w.download
        return w.ends
    monkeypatch.setattr(catalog, "build", lambda db, **how: [{"url": url, "name": "Tool", "icon": "", "msvcrt": True, "msvcrtNeeds": w.needs}])
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(windows, "msvcrt_installed", lambda: w.runtime)
    monkeypatch.setattr(windows, "boot_time", lambda: w.boot)
    monkeypatch.setattr(install, "install_msvcrt", install_msvcrt)
    be.toast.connect(lambda kind, text: w.toasts.append((kind, text)))
    be._refresh.connect(lambda: w.ended.append(1))

    def chip():
        be.reload()
        a = be._apps[0]
        return a["msvcrtMissing"], a["msvcrtOlder"], a["msvcrtRestart"]

    def said():
        got, w.toasts[:] = list(w.toasts), []
        return got

    def offered():
        w.ended.clear()
        be.installMsvcrt()
        assert wait(lambda: w.ended, 60), "waited for the run-time's install to end"
        return said()
    w.chip, w.said, w.offered = chip, said, offered
    return w


NO_NEWER = ("error", "Visual C++ run-time still older than Tool needs: Microsoft's download has no newer one")
NOT_REPLACED = ("error", "Visual C++ run-time still older than Tool needs: its install didn't replace the DLL Windows loads "
                         "(repair Microsoft Visual C++ Redistributable in Windows' installed apps)")
RESTART = ("info", "Microsoft Visual C++ Run-time installed. Restart Windows to finish.")


def test_a_run_time_install_ended_by_an_error_nothing_expects_is_logged_and_the_window_reads_the_run_time_again(run_time, be, monkeypatch, caplog):
    """P3-2: an error in the install's worker that is no InstallError (Windows' boot time read a name nothing
    bound) ended its thread there: the window wasn't told to read the run-time again and nothing was logged, in
    a start with no console nowhere at all. Whatever ends a held work is logged by what it is, the refresh
    comes whatever ended the install, and the work no longer counts as running."""
    from appkata_core import windows
    w = run_time
    w.runtime, w.ends, w.leaves = "14.29.30139.0", "restart", "14.29.30139.0"

    def unbound():
        raise NameError("name 'ctypes' is not defined")
    monkeypatch.setattr(windows, "boot_time", unbound)
    with caplog.at_level("ERROR"):
        # (offered() waits for the refresh, which never came.) And the user is told, in the action's own form (the
        # owner's question Q4-2, A): "Installing…" went away and only the log said why
        assert w.offered() == [RESTART, ("error", "Visual C++ run-time not installed: name 'ctypes' is not defined (the log has the details)")]
        assert wait(lambda: not be._work, 60), "waited for the install to stop counting as work a quit waits for"
    logged = [r for r in caplog.records if r.exc_info]
    assert len(logged) == 1 and logged[0].getMessage() == "the Visual C++ run-time's install ended by an error it didn't expect"
    assert logged[0].exc_info[0] is NameError
    assert be.db.get("msvcrt_restart") in (None, "")          # no mark: the chip offers again, and the log says why


# #1107's review, P4-32, with the owner's question Q4-2 (A). How it slipped past: P3-2's fix and its test were of the
# work that had failed, the run-time's install, and the wrapper every such work runs in got only the log. The class
# is a work on a thread of its own ended by an error it doesn't name; what must follow is in one place for all of
# them now (Backend._ended_unexpectedly), and each work the window starts that way is run here with such an error.
@pytest.mark.parametrize("work", ["a held work", "the uninstall, on its thread", "the uninstall, in the slot", "the sandbox's setup", "the sandbox's repair"])
def test_a_work_ended_by_an_error_it_doesnt_name_is_logged_and_the_window_reads_again(be, monkeypatch, caplog, work):
    """An uninstall whose `install.uninstall` raises what the work doesn't name (a record that can't be read, a
    file that can't be removed) ended its thread with no reload and no word: the row stayed as it was, its
    uninstaller run or not. The sandbox's setup and repair had their reload after the `try` too. Whatever ends
    such a work: it is logged with where it came from, the window reads again, and the work counts no more;
    the uninstall also says what didn't happen and why."""
    from appkata_core import install as install_module
    reloads, toasts = [], []
    be._refresh.connect(lambda: reloads.append(1))
    be._toast.connect(lambda kind, text: toasts.append((kind, text)))

    def fails(*a, **k):
        raise OSError(13, "Permission denied")
    source(be, release("1.0", APPIMAGE))
    installed(be, "1.0")
    del reloads[:]
    with caplog.at_level("ERROR"):
        if work == "a held work":
            assert be._start_held("the work of a test", "Test (Working…)", fails)
            what = "the work of a test"
        elif work.startswith("the uninstall"):
            monkeypatch.setattr(install_module, "uninstall", fails)
            if work.endswith("thread"):
                app = dict(be._app(URL), installKind="deb")
                monkeypatch.setattr(be, "_app", lambda url: app)
            be._uninstall(URL, True)
            what = "the uninstall of Demo"
        elif work.endswith("setup"):
            monkeypatch.setattr(sandbox, "install_profile", fails)
            assert be._start_held(*be._SETUP, be._run_setup)
            what = be._SETUP[0]
        else:
            monkeypatch.setattr(sandbox, "other_bwrap_profiles", fails)
            be.repairSandboxSupport()
            what = "the sandbox's repair"
        assert wait(lambda: reloads and not be._work and [r for r in caplog.records if r.exc_info], 60), (reloads, be._work, caplog.text)
    logged = [r for r in caplog.records if r.exc_info]
    assert [r.getMessage() for r in logged] == [f"{what} ended by an error it didn't expect"] and logged[0].exc_info[0] is PermissionError
    if work.startswith("the uninstall"):
        assert toasts == [("error", "Demo not uninstalled: [Errno 13] Permission denied (the log has the details)")]
        assert URL not in be._uninstalling
    else:
        assert toasts == []


def test_the_run_times_restart_state_ends_when_windows_has_restarted_and_the_dll_is_then_read_as_the_install_owed(run_time, be):
    """P2-10: the restart state ended only when the DLL read another version. A restart that left the DLL as it
    was kept "restart Windows to finish its install" for good, with no warning, no offer and no way back to one;
    and one that put in a DLL still older ended the state without the read the install owed, so the install was
    offered again for nothing. It now ends when Windows has started since too, and the DLL is then read once, as
    after an install that asked for no restart."""
    from appkata_core import windows
    w = run_time
    w.ends, w.leaves = "restart", w.runtime
    assert w.chip() == (True, True, False)
    assert w.offered() == [RESTART] and w.chip() == (False, False, True)
    assert be._msvcrt_mark() == {"runtime": "14.29.30139.0", "boot": w.boot, "download": "14.52.37025.0"}
    # the same start of Windows, read a little apart (the clock was set): still pending, over any number of reloads
    w.boot += windows.BOOT_SLACK
    assert [w.chip() for _ in range(3)] == [(False, False, True)] * 3 and w.said() == []
    # 1. Windows restarted and the DLL is as it was (the pending replacement was another file's): the state ends,
    # the read is made, and since Microsoft's download would serve the app, the DLL wasn't replaced: said, and the
    # offer is back, not closed on a ground that isn't so
    w.boot += 3600
    assert w.chip() == (True, True, False) and w.said() == [NOT_REPLACED] and be._msvcrt_mark() == {}
    assert "msvcrtStillOlder" not in be._install_settings(w.url)
    assert w.chip() == (True, True, False) and w.said() == []                  # (said once: the state is over)
    # 2. pending again; Windows restarts and puts in a DLL still older than the app needs, which Microsoft's
    # download is older than too: "no newer one" is said, once, and the install is offered no more
    w.needs, w.download = "14.60", "14.52.37025.0"
    assert w.offered() == [RESTART] and w.chip() == (False, False, True)
    w.boot += 3600
    w.runtime = "14.52.37025.0"
    assert w.chip() == (False, True, False) and w.said() == [NO_NEWER]
    assert be._install_settings(w.url)["msvcrtStillOlder"] == "14.52.37025.0" and be._msvcrt_mark() == {}
    # 3. pending; the restart puts in a DLL that serves the app: nothing is said
    be._set_install_settings(w.url, {})
    w.needs, w.runtime = "14.50", "14.29.30139.0"
    w.leaves = w.runtime
    assert w.offered() == [RESTART] and w.chip() == (False, False, True)
    w.runtime = "14.52.37025.0"                                               # (the DLL reads another version: over without a boot read)
    assert w.chip() == (False, False, False) and w.said() == [] and be._msvcrt_mark() == {}
    # the two readings of one start: what counts as another
    assert not windows.started_since(100, 100 + windows.BOOT_SLACK) and windows.started_since(100, 101 + windows.BOOT_SLACK)
    assert windows.started_since(5000, 100) and not windows.started_since(None, 100) and not windows.started_since("x", 100)
    import reqdocs
    r = " ".join(reqdocs.item("R15.18.3").split())
    assert "until the DLL reads another version or Windows has restarted; the DLL is then read as after any install of it." in r
    # the rule's limits are the requirement's too (P3-25, Q3-3): a clock moved past the slack reads as a restart
    assert windows.started_since(1_800_000_000, 1_800_000_000 + 3600) and windows.started_since(1_800_000_000, 1_800_000_000 - 3600)
    # ...and so does the clock's drift over a restart put off for weeks, which the function's own words named
    # and the requirement didn't (P4-11): both are in the one sentence
    assert ("a change of the clock, or its drift from the time Windows has been up over a long wait, by more than two minutes counts as a restart, "
            "so the state can end before the restart that is owed, "
            "and a restart less than two minutes after the start before it isn't told from none.") in r and windows.BOOT_SLACK == 120
    assert "The restart state is the account's that ran the install" in r


@pytest.mark.parametrize("ends", ["ok", "restart"])
def test_a_run_time_install_that_leaves_the_dll_older_says_the_download_has_no_newer_one_only_where_that_is_so(run_time, be, ends):
    """P2-12: Microsoft's installer changes nothing where Windows' record of the redistributable is as new as the
    download (exit 1638, or 0), though the DLL Windows loads is an older one another product put there. The user
    was told "Microsoft's download has no newer one", which wasn't so, and the offer was closed. The download's
    own version now tells the two apart."""
    w = run_time
    w.ends, w.leaves, w.needs = ends, "14.40.33810.0", "14.50"

    def before():           # ends "ok": Windows' record stopped the installer, the DLL as it was; "restart": it did change, so it is read at once
        w.runtime = "14.40.33810.0" if ends == "ok" else "14.29.30139.0"
        return w.chip()
    installed = ("info", "Microsoft Visual C++ Run-time installed." + (" Restart Windows to finish." if ends == "restart" else ""))
    # the download (14.52) would serve the app (14.50), and the DLL is still older: it wasn't replaced
    assert before() == (True, True, False)
    assert w.offered() == [installed, NOT_REPLACED]
    assert w.chip() == (True, True, False) and "msvcrtStillOlder" not in be._install_settings(w.url)
    # a download whose version couldn't be read claims nothing about it
    w.download = ""
    assert before() == (True, True, False) and w.offered() == [installed, NOT_REPLACED]
    # the download is older than the app needs too: then it is so, said once, and the offer closes
    w.download, w.needs = "14.52.37025.0", "14.60"
    assert before() == (True, True, False) and w.offered() == [installed, NO_NEWER] and w.chip() == (False, True, False)
    assert be._install_settings(w.url)["msvcrtStillOlder"] == "14.40.33810.0"
    if ends == "ok":
        assert w.offered() == [installed]
    import reqdocs
    assert ('"Visual C++ run-time still older than <App> needs: its install didn\'t replace the DLL Windows loads (repair Microsoft Visual C++ Redistributable '
            "in Windows' installed apps)\"") in " ".join(reqdocs.item("R15.18.3").split())


def test_the_run_time_install_reports_its_downloads_own_version(monkeypatch, tmp_path):
    """install.install_msvcrt tells its caller the version of the file it installed, read before the file goes."""
    from appkata_core import install, windows
    monkeypatch.setattr(install, "downloads_dir", lambda: str(tmp_path))

    def download(url, file):
        with open(file, "wb") as f:
            f.write(b"MZ")
        return "0" * 64
    monkeypatch.setattr(install, "download", download)
    monkeypatch.setattr(windows, "authenticode", lambda file: ("Valid", "Microsoft Corporation"))
    monkeypatch.setattr(windows, "run_elevated", lambda file, sha, args: 1638)
    monkeypatch.setattr(windows, "msvcrt_installed", lambda: "14.40.33810.0")
    seen = []
    monkeypatch.setattr(windows, "file_version", lambda file: seen.append(os.path.exists(file)) or "14.52.37025.0")
    read = {}
    assert install.install_msvcrt(read) == "ok" and read == {"download": "14.52.37025.0"} and seen == [True]
    assert os.listdir(tmp_path) == []                                       # (the download is dropped after)

    def unreadable(file):
        raise OSError(193, "not a program")
    monkeypatch.setattr(windows, "file_version", unreadable)
    assert install.install_msvcrt(read) == "ok" and read == {"download": ""}
    assert install.install_msvcrt() == "ok"                                 # (a caller that asks for no version)


# #1107's review, P2-17, P2-20, P2-30 and question Q2-7. Round 1 made the option take a reason this version doesn't
# know, and three things around it were left: the first line of any start file was taken as a reason (never held to
# the option's own rule), the open window's telling kept its own copy of the sentence, and no test read an unknown
# reason from a start file or held the hand-over's toast.
@pytest.mark.parametrize("first, kept, logged", [
    ("held-by-a-thing-of-2028", True, "AppKata's setup installed nothing: held-by-a-thing-of-2028. The start that came to say so"),
    ("other-account", True, "AppKata's setup installed nothing: other-account. The start that came to say so"),
    ("Timeout (0:00:30)! " + "x" * 3000 + "\x1b[31m", False, "that start's file begins with a line that is no setup's reason: nothing is kept of it"),
    ("2026-12-28 10:00:00 INFO    appkata: the update was installed\u2028" + "a" * 5000 + " https://example.org/private", False,
     "that start's file begins with a line that is no setup's reason: nothing is kept of it"),
    ("x" * 65, False, "that start's file begins with a line that is no setup's reason: nothing is kept of it"),
], ids=["a word this version doesn't know", "a known reason", "faulthandler's first line", "a planted line", "a word too long"])
def test_a_start_files_first_line_is_a_setups_reason_only_where_it_has_a_reasons_form(be, tmp_path, monkeypatch, caplog, first, kept, logged):
    import logging
    from appkata import app, backend
    from appkata_core import install
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    notes = []
    monkeypatch.setattr(backend, "keep_setup_note", lambda db, text, kind="error": notes.append(text) or True)
    left = tmp_path / "start-left.hung"
    left.write_text(first + "\nRaised: RuntimeError: database is locked\n", encoding="utf-8")
    with caplog.at_level(logging.DEBUG):
        app.starts_that_never_ended(be.db)
    said = [r.getMessage() for r in caplog.records]
    assert any(line.startswith(logged) for line in said), said
    assert all(len(line) < 400 and line == install.one_line(line) for line in said), [len(line) for line in said]   # nothing of a line that is no reason
    assert not left.exists()
    assert notes == ([install.setup_stopped_says(first)] if kept else [])


def test_an_open_appkata_says_a_setups_reason_it_doesnt_know_in_the_one_sentence_and_its_log_names_the_word(be, caplog):
    import logging
    from appkata import app
    from appkata_core import install
    told = []
    be.toast.connect(lambda kind, text: told.append(text))
    be.toastKept.connect(lambda kind, text: told.append(text))
    be.windowShown()
    with caplog.at_level(logging.INFO):
        app.from_other({"setupStopped": "held-by-a-thing-of-2028"}, be, lambda view="": None, lambda link: None)
    assert wait(lambda: told) and told == [install.SETUP_STOPPED_UNKNOWN]
    said = [r.getMessage() for r in caplog.records]
    assert "a start was handed over: a setup's reason this version doesn't know (held-by-a-thing-of-2028)" in said
    assert "AppKata's setup installed nothing: a reason this version doesn't know (held-by-a-thing-of-2028)" in said
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "backend.py"), encoding="utf-8") as f:
        assert "setup ended without installing" not in f.read()             # one sentence, install.SETUP_STOPPED_UNKNOWN (P2-30)
    # P2-21: the comments that said only a known reason's start opens AppKata
    with open(install.__file__, encoding="utf-8") as f:
        code = f.read()
    assert "every other reason's start opens nothing" not in code and "one it doesn't know is taken as of a setup that may have closed AppKata" in code
    with open(app.__file__, encoding="utf-8") as f:
        code = f.read()
    assert "a known one or one this version\n    # doesn't know (install.setup_may_have_closed_appkata; CR1, #869)" in code
    assert "for a setup that may have closed AppKata before it stopped\n    (install.setup_may_have_closed_appkata)" in code
    import reqdocs
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "build.md")
    with open(here, encoding="utf-8") as f:
        assert "A reason is one word of ASCII letters, digits, `-` and `_`, up to 64 characters, and every later version's Setup keeps to that form" in " ".join(f.read().split())
    assert reqdocs.item("R2.11.5")

