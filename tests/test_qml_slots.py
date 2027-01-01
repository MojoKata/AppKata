"""Every Backend slot that takes an object or array from QML, called from QML.

With PySide 6.9 (the venv and the AppImage build) a JS object or array reaches a "QVariant" slot
as a QJSValue, which dict()/list() can't iterate: the install dialog's Save raised TypeError inside
installWith and did nothing (found by tests/test_dialog_contract.py). The same shape existed in
six more slots. Each is called here the way QML calls it -- a QML expression evaluated in an
engine with the real Backend -- and the Python side must see plain data.
"""

import json
import os
import shutil

import pytest

pytest.importorskip("PySide6")

from test_sandbox_backend import URL, be        # noqa: E402,F401


@pytest.fixture
def qml(be):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlExpression
    QApplication.instance() or QApplication([])
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("backend", be)
    engine.loadData(b"import QtQuick\nItem {}")
    root = engine.rootObjects()[0]

    def call(js: str):
        e = QQmlExpression(engine.rootContext(), root, js)
        out = e.evaluate()
        assert not e.hasError(), e.error().toString()
        return out
    yield call
    root.deleteLater()
    engine.deleteLater()


def test_install_with_from_qml(qml, be, monkeypatch):
    got = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: got.append(a[2]))
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    qml(f"backend.installWith('{URL}', {{kind: 'appimage', appMenu: true, sandbox: {{template: 'strict', overrides: {{}}}}, scope: undefined}})")
    assert got and got[0]["kind"] == "appimage" and got[0]["sandbox"] == {"template": "strict", "overrides": {}}
    assert be._install_settings(URL)["sandbox"]["template"] == "strict"


def test_set_pref_from_qml(qml, be):
    # a list reaches the slot as a QJSValue, and is stored as a plain one; what is no setting is stored nowhere
    qml("backend.setPref('sort', 'name'); backend.setPref('relays', ['wss://nos.lol', 'ws://127.0.0.1:7000']); backend.setPref('columns', {a: 1, b: [1, 2]})")
    assert be._prefs["sort"] == "name" and be._prefs["relays"] == ["wss://nos.lol", "ws://127.0.0.1:7000"] and type(be._prefs["relays"]) is list
    assert "columns" not in be._prefs


def test_source_settings_from_qml(qml, be, monkeypatch):
    import threading
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)       # no sync over the network
    qml(f"backend.addSourceWith('{URL}', false, {{assetFilter: 'amd64'}})")
    def saved():        # _clean_source_settings files the filter under this platform's key
        return json.loads(be.db.one("SELECT settings FROM sources WHERE url=?", (URL,))["settings"])
    assert "amd64" in saved()["asset_filters"].values()
    qml(f"backend.setSourceSettings('{URL}', {{assetFilter: 'arm64'}})")
    assert "arm64" in saved()["asset_filters"].values() and "amd64" not in saved()["asset_filters"].values()


def test_channel_options_from_qml(qml, be, monkeypatch):
    got = []
    monkeypatch.setattr(be, "_install_channel", lambda url, option, updates, **k: got.append((option, updates, k)))
    qml(f"backend.addFlathubAndInstall('{URL}', {{channel: 'flatpak', id: 'org.example.Demo'}}, 'system')")
    qml(f"backend.installChannelConfirmed('{URL}', {{channel: 'package', name: 'demo'}}, 'appkata')")
    assert got[0][0] == {"channel": "flatpak", "id": "org.example.Demo"} and got[0][2] == {"add_flathub": True}
    assert got[1][0] == {"channel": "package", "name": "demo"} and got[1][2] == {"confirmed": True}


def test_save_review_from_qml(qml, be, monkeypatch):
    import threading
    from types import SimpleNamespace
    from appkata_core import review, sync
    monkeypatch.setattr(threading.Thread, "start", lambda self: self.run())   # the worker, inline
    monkeypatch.setattr(be, "reviewData", lambda url: {})
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo"})
    monkeypatch.setattr(sync, "sync_own", lambda *a, **k: None)
    monkeypatch.setattr(sync, "own_trust", lambda *a, **k: None)
    got = []

    def save(path, name, url, tags, trust, rating, *rest):
        got.append((tags, trust, rating))
        return SimpleNamespace(saved=True, committed="", signed=False, pushed=False, error="")
    monkeypatch.setattr(review, "save", save)
    qml(f"backend.saveReview('{URL}', ['editor', 'markdown'], 4, 5, 'Nice.', false, false, '', false)")
    assert got == [(["editor", "markdown"], 4, 5)]


def test_demo_busy_from_qml(qml, be):
    qml(f"backend.demoBusy('{URL}', {{phase: 'Downloading', progress: 0.5}})")
    assert be._busy[URL]["phase"] == "Downloading"


# ---------------------------------------------------------------- the Sources perspective's own pieces, driven
HARNESS = os.path.join(os.path.dirname(__file__), "qml", "SourcesHarness.qml")
MOVED = "https://github.com/example/demo-studio"


@pytest.fixture
def threads(monkeypatch):
    """No thread is started: what a slot would do on one is kept here, for the test that wants it run."""
    import threading
    kept = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: kept.append(self))
    return kept


@pytest.fixture
def ui(be, threads):
    """A Source's row and the Add source and Add trust dialogs, the real QML against the real Backend."""
    from PySide6.QtCore import QCoreApplication, QEvent, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(HARNESS))
    assert engine.rootObjects(), "the Sources harness did not load"
    root = engine.rootObjects()[0]
    yield root
    root.deleteLater()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def moved_source(be, settings=None, installed=False):
    """The Demo app as a Source whose last Sync found its project moved to MOVED (R2.10's `Renamed`)."""
    from appkata_core.db import now
    be.db.x("INSERT INTO sources(url, input_url, releases_page, forge, settings, added_at) VALUES(?,?,?,?,?,?)",
            (URL, URL + "/releases", 1, "github", json.dumps(settings or {}), now()))
    be.db.x("INSERT INTO apps(url, name, host, repo, releases, error, error_code, error_extra) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", "github.com", "example/demo", "[]", "moved", "Renamed", json.dumps({"new_url": MOVED + "/"})))
    be.db.x("INSERT INTO app_settings(url, pinned, install) VALUES(?,?,?)", (URL, "1.0", json.dumps({"kind": "appimage"})))
    be.db.x("INSERT INTO app_meta(url, appstream_id) VALUES(?,?)", (URL, "org.example.Demo"))
    # ...and a row in every other table that keeps something by an app's URL (tables_by_url holds the list to the schema)
    be.db.x("INSERT INTO foreign_installs(url, location, version, checked_at) VALUES(?,?,?,?)", (URL, "/opt/demo/demo", "0.9", now()))
    be.db.x("INSERT INTO channel_checks(url, kind, value, state, checked_at) VALUES(?,?,?,?,?)", (URL, "flathub", "org.example.Demo", "verified", now()))
    be.db.x("INSERT INTO forge_answers(url, asked, answer, kept, asked_at) VALUES(?,?,?,?,?)", (URL, "example/demo-lib", "moved", 1, now()))
    if installed:
        be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
                (URL, "Demo", "1.0", "appimage", json.dumps({"id": "demo"}), now()))
    be.reload()


def click(ui, item):
    """A click in the middle of an item, where it is once the window has laid it out."""
    from PySide6.QtCore import QCoreApplication, QPointF, Qt
    from PySide6.QtTest import QTest
    QTest.qWaitForWindowExposed(ui)
    QCoreApplication.processEvents()
    QTest.mouseClick(ui, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint())
    QCoreApplication.processEvents()


def row_of(be, url=URL):
    """The Source's row, as the Sources perspective is given it."""
    return next(s for s in be.sourceItems if s["url"] == url)


# Tables with a `url` column that is not an app's own to move: a Trust's address, a Trust's reviews (the Trust's
# own, naming the address its file names), and the Audit, which is never rewritten (sync.KEPT_BY_URL's comment).
NOT_THE_APPS = {"trusts", "reviews", "audit"}


def tables_by_url(be):
    """Every table of the database that has a `url` column, read from the database itself."""
    tables = [r["name"] for r in be.db.all("SELECT name FROM sqlite_master WHERE type='table'")]
    return {t for t in tables if any(c["name"] == "url" for c in be.db.all(f"PRAGMA table_info({t})"))}


def kept_by(be, url):
    """Everything the database keeps by this URL, by table: every table of the schema that keeps something by an
    app's URL, never the list the code moves by (it read sync.KEPT_BY_URL, so a table left out of that list was
    left out of the check too: PR #1096's review, P1-16)."""
    return {t: be.db.all(f"SELECT * FROM {t} WHERE url=?", (url,)) for t in sorted(tables_by_url(be) - NOT_THE_APPS)
            if be.db.one(f"SELECT 1 FROM {t} WHERE url=?", (url,))}


def test_every_table_that_keeps_something_by_an_apps_url_is_one_update_url_moves(be):
    """PR #1096's review, P1-16. The class is a list of tables kept by hand beside the schema: a table keyed by an
    app's URL that is added later and not listed fails here, and moved_source() seeds each, so one that is listed
    and not moved fails the test of the move."""
    from appkata_core import sync
    assert tables_by_url(be) == {"sources", "apps", *sync.KEPT_BY_URL} | NOT_THE_APPS
    assert len(sync.KEPT_BY_URL) == len(set(sync.KEPT_BY_URL)) == 6
    moved_source(be, installed=True)
    assert set(kept_by(be, URL)) == {"sources", "apps", *sync.KEPT_BY_URL}          # each has a row to move


# CR1 #300: R2.10's `Renamed` row is "Moved to …" with an Update URL button, and the row had the words
# alone: a renamed project's Source stayed on its old URL until the user removed it and added the new
# one, losing its settings and pins. How it slipped past: the row's text was built from the error's
# code, and the table's second column ("with an Update URL button") was read as its wording. The class
# is a table cell that names a control and is built as text. The test drives the row itself, and
# holds every row of R2.10's table to what the row shows.
@pytest.mark.parametrize("installed", [False, True], ids=["not-installed", "installed"])
def test_update_url_gives_a_moved_source_its_new_address_with_its_settings_pins_and_install(ui, be, threads, monkeypatch, installed):
    import reqdocs
    from PySide6.QtCore import QObject
    from appkata_core import sync
    from test_sandbox_ui_surfaces import _seen
    settings = {"track_only": True, "asset_filters": {"linux-x86_64": "AppImage"}, "forge": "github"}
    moved_source(be, settings, installed)
    row, button = ui.findChild(QObject, "row"), ui.findChild(QObject, "updateUrl")
    item = row_of(be)
    assert (item["errorText"], item["newUrl"]) == (f"Moved to {MOVED}/", MOVED)
    ui.setProperty("src", item)
    assert button.property("visible") is True and f"Moved to {MOVED}/" in _seen(row) and "Update URL" in _seen(row)
    assert "| `Renamed` | \"Moved to …\", with an **Update URL** button |" in reqdocs.item("R2.10")
    before = kept_by(be, URL)
    from appkata_core import sandbox
    sandbox.record_home_owner("demo", URL)              # a sandboxed app's private home is its app's, by its URL (R17.6)
    sandbox.record_home_owner("other", URL + "-two")
    synced = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url, root=None: synced.append(url))
    monkeypatch.setattr("appkata_core.foreign.scan", lambda db: None)
    click(ui, button)
    # the Source is at its new address, as it was: its settings, its pin and install choice, what was kept of the app, its install
    assert kept_by(be, URL) == {} and set(kept_by(be, MOVED)) == set(before)
    assert set(before) == {"sources", "apps", *sync.KEPT_BY_URL} - (set() if installed else {"installs"})
    after = kept_by(be, MOVED)
    assert after["sources"] == [{**before["sources"][0], "url": MOVED, "input_url": MOVED}] and json.loads(after["sources"][0]["settings"]) == settings
    for table in set(before) - {"sources", "apps"}:
        assert after[table] == [{**r, "url": MOVED} for r in before[table]], table
    assert after["apps"] == [{**before["apps"][0], "url": MOVED, "error": None, "error_code": None, "error_extra": "{}"}]
    assert ("installs" in after) == installed
    # ...and its private home is still its own, one an uninstall kept too (R17.14), and no other app's changes
    with open(sandbox.home_owner_path("demo")) as f, open(sandbox.home_owner_path("other")) as g:
        assert (f.read().strip(), g.read().strip()) == (MOVED, URL + "-two")
    assert not sandbox.home_belongs_to_another("demo", MOVED)
    # an Audit entry says so, and the new address is synced
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["actor"], last["kind"], last["action"], last["subject"], last["url"], json.loads(last["detail"])) == (
        "you", "source", "updated the URL of", "Demo", MOVED, {"from": URL, "to": MOVED})
    assert len(threads) == 1
    threads.pop().run()
    assert synced == [MOVED]
    # the row is the new address's, with no error and no button
    item = row_of(be, MOVED)
    assert (item["url"], item["errorText"], item["newUrl"], item["pinned"], item["trackOnly"]) == (MOVED, "", "", "1.0", True)
    ui.setProperty("src", item)
    assert button.property("visible") is False and "Update URL" not in _seen(row)
    be.updateSourceUrl(MOVED)           # ...and asked again, nothing moves
    assert kept_by(be, MOVED) == after and threads == []


def test_update_url_goes_through_where_a_private_homes_owner_cant_be_rewritten(ui, be, threads, monkeypatch, caplog):
    """PR #1096's review, P1-15: the owners' files are rewritten after the Source has moved, and one that couldn't be
    written raised out of the slot: the Source was at its new address with no Audit entry, no reload and no Sync.
    How it slipped past: the test's owners' folder could always be written. The class is a step after a commit
    that can still fail: the slot's every step after the move is held here with that step failing."""
    import logging
    from appkata_core import sandbox, sync
    if getattr(os, "geteuid", lambda: 0)() == 0:
        pytest.skip("a folder's mode stops no write by this account")
    moved_source(be)
    sandbox.record_home_owner("demo", URL)
    sandbox.record_home_owner("demo-two", URL)
    owners = os.path.dirname(sandbox.home_owner_path("demo"))
    synced = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url, root=None: synced.append(url))
    monkeypatch.setattr("appkata_core.foreign.scan", lambda db: None)
    os.chmod(owners, 0o500)
    try:
        with caplog.at_level(logging.WARNING, logger="appkata"):
            be.updateSourceUrl(URL)
    finally:
        os.chmod(owners, 0o700)
    assert row_of(be, MOVED)["url"] == MOVED and not be.db.one("SELECT 1 FROM sources WHERE url=?", (URL,))        # moved, and the window reloaded
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["action"], last["url"], json.loads(last["detail"])) == ("updated the URL of", MOVED, {"from": URL, "to": MOVED})
    assert len(threads) == 1
    threads.pop().run()
    assert synced == [MOVED]
    said = [r.getMessage() for r in caplog.records if "private home" in r.getMessage()]
    assert len(said) == 2 and all(MOVED in line for line in said) and {"demo", "demo-two"} == {line.split("private home ")[1].split(" ")[0] for line in said}


def test_update_url_goes_through_where_the_new_addresss_cache_folder_cant_be_made(be, threads, monkeypatch, caplog):
    """Pass 2 of #1096's review, P2-15: P1-15's class (a step of the move with no failure path of its own), which
    P1-17's fix brought inside the move's transaction. The move's tests gave every step a disk it could write."""
    from appkata_core import sync
    from appkata_core.platform import data_dir
    moved_source(be)
    old = sync.cache_dir(URL)
    for name in ("icon.svg", "hero.png"):
        with open(os.path.join(old, name), "wb") as f:
            f.write(b"an image")
    named = tuple(os.path.relpath(os.path.join(old, n), data_dir()) for n in ("icon.svg", "hero.png"))
    be.db.x("UPDATE apps SET icon=?, hero=? WHERE url=?", (*named, URL))
    with open(sync._cache_path(MOVED), "w") as f:              # a file is at the new folder's name: it can't be made
        f.write("in the way")
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    # the Source moved, with its Audit entry, and its row names the images where they are
    assert kept_by(be, URL) == {} and "sources" in kept_by(be, MOVED) and toasts == []
    app = be.db.one("SELECT icon, hero FROM apps WHERE url=?", (MOVED,))
    assert (app["icon"], app["hero"]) == named and sorted(os.listdir(old)) == ["hero.png", "icon.svg"]
    assert be.db.one("SELECT action FROM audit ORDER BY id DESC LIMIT 1")["action"] == "updated the URL of"
    assert "couldn't keep" in caplog.text
    # ...and a move of an app with no image makes no folder at all
    os.remove(sync._cache_path(MOVED))
    be.db.x("UPDATE apps SET icon='', hero='', error_code='Renamed', error_extra=? WHERE url=?", (json.dumps({"new_url": URL}), MOVED))
    os.rename(old, old + "-aside")
    be.updateSourceUrl(MOVED)
    assert "sources" in kept_by(be, URL) and not os.path.lexists(sync._cache_path(URL))


def test_a_move_to_an_address_that_is_synced_already_leaves_no_image_of_the_old_row_behind(be, threads, monkeypatch):
    """Pass 2 of #1096's review, P2-16: the branch P1-17's test didn't take (the new address has a row of its own)."""
    from appkata_core import sync
    from appkata_core.platform import data_dir
    moved_source(be)
    old, new = sync.cache_dir(URL), sync.cache_dir(MOVED)
    for folder, names in ((old, ("icon.svg", "hero.png", "notes.txt")), (new, ("icon.png",))):
        for name in names:
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"an image")
    be.db.x("UPDATE apps SET icon=?, hero=? WHERE url=?", (os.path.relpath(os.path.join(old, "icon.svg"), data_dir()),
                                                           os.path.relpath(os.path.join(old, "hero.png"), data_dir()), URL))
    theirs = os.path.relpath(os.path.join(new, "icon.png"), data_dir())
    be.db.x("INSERT INTO apps(url, name, icon) VALUES(?,?,?)", (MOVED, "Demo Studio", theirs))       # a Trust lists it: synced already
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    be.updateSourceUrl(URL)
    assert be.db.one("SELECT 1 FROM apps WHERE url=?", (URL,)) is None
    assert be.db.one("SELECT icon FROM apps WHERE url=?", (MOVED,))["icon"] == theirs and os.listdir(new) == ["icon.png"]
    assert os.listdir(old) == ["notes.txt"]            # the two files the old row named are gone, and nothing else


# Pass 3 of #1096's review, P3-8. How it slipped past: the tests of the move's images held the row and the two cache
# folders, and the moved app of each was not installed, so nothing else named the file that was removed. The class
# is P1-17's, a file kept by a key that changed, seen from its other holder: every holder of the file's path is
# held to a file that is there, in both branches of the move.
#
# Pass 4, P4-12: P3-8's fix kept the old file for an entry that still named it, and nothing removed it after (the
# third case here held it to stay). The entry has an icon file of its own now (install._write_menu_icon), so it is
# no holder of a cache file: the move writes no entry and keeps no file, in every case.
@pytest.mark.parametrize("synced_already, row_has_an_icon", [(False, True), (True, True), (True, False)],
                         ids=["copied", "the-new-address-has-its-own", "the-new-address-has-none"])
def test_an_installed_apps_menu_entry_names_an_icon_that_is_there_after_update_url(be, threads, monkeypatch, tmp_path, synced_already, row_has_an_icon):
    from appkata_core import install, sync
    from appkata_core.install import desktop_value
    from appkata_core.platform import data_dir
    moved_source(be)
    old, new = sync.cache_dir(URL), sync.cache_dir(MOVED)
    with open(os.path.join(old, "icon.svg"), "wb") as f:
        f.write(b"<svg/>")
    be.db.x("UPDATE apps SET icon=? WHERE url=?", (os.path.relpath(os.path.join(old, "icon.svg"), data_dir()), URL))
    if synced_already:
        theirs = ""
        if row_has_an_icon:
            with open(os.path.join(new, "icon.png"), "wb") as f:
                f.write(b"PNG theirs")
            theirs = os.path.relpath(os.path.join(new, "icon.png"), data_dir())
        be.db.x("INSERT INTO apps(url, name, icon) VALUES(?,?,?)", (MOVED, "Demo Studio", theirs))
    # the entry as an install writes it: its icon a copy of the row's, beside its script
    own = install._write_menu_icon("demo-studio", os.path.join(old, "icon.svg"))
    assert own == os.path.join(data_dir(), "menu", "demo-studio.svg") and os.path.dirname(own) not in (old, new)
    entry = tmp_path / "applications" / "appkata-demo-studio.desktop"
    entry.parent.mkdir()
    body = ("[Desktop Entry]\nType=Application\nName=Demo Studio\nExec=/bin/sh /menu/demo-studio %U\n"
            f"Icon={desktop_value(own)}\nCategories=Utility;\nX-AppKata=true\n")
    entry.write_text(body, encoding="utf-8")
    os.chmod(entry, 0o600)
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo Studio", "1.0", "", "demo.AppImage", "appimage", json.dumps({"id": "demo-studio", "files": [own, str(entry)]}), ""))
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    be.updateSourceUrl(URL)
    assert be.db.one("SELECT 1 FROM installs WHERE url=?", (MOVED,))
    # the entry is as it was, and its icon is a file that is there
    assert entry.read_text(encoding="utf-8") == body and open(own, "rb").read() == b"<svg/>"
    assert os.stat(entry).st_mode & 0o777 == 0o600 and os.listdir(entry.parent) == [entry.name]
    # ...and the old address's folder keeps nothing for it: the row's file moved, or went with the row (P4-12)
    assert os.listdir(old) == []
    row = be.db.one("SELECT icon FROM apps WHERE url=?", (MOVED,))["icon"]
    assert (os.path.dirname(os.path.join(data_dir(), row)) == new and os.path.isfile(os.path.join(data_dir(), row))) if row_has_an_icon else row == ""


def test_a_moved_apps_icon_and_hero_move_to_its_new_addresss_cache_folder(be, threads, monkeypatch):
    """PR #1096's review, P1-17: the moved row kept naming files of the old address's cache folder, which a Sync of
    another project at the old address may empty. How it slipped past: the moved app of the tests had no image. The
    class is a file kept by a key that changed: the row is held to files of its own address's folder."""
    import reqdocs
    from appkata_core import sync
    from appkata_core.platform import data_dir
    moved_source(be)
    old = sync.cache_dir(URL)
    for name, data in (("icon.svg", b"<svg/>"), ("hero.png", b"PNG the hero"), ("hero.jpg", b"an earlier hero")):
        with open(os.path.join(old, name), "wb") as f:
            f.write(data)
    new = sync.cache_dir(MOVED)
    with open(os.path.join(new, "icon.png"), "wb") as f:           # what something earlier at the new address left
        f.write(b"another's")
    be.db.x("UPDATE apps SET icon=?, hero=? WHERE url=?", (os.path.relpath(os.path.join(old, "icon.svg"), data_dir()),
                                                           os.path.relpath(os.path.join(old, "hero.png"), data_dir()), URL))
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    be.updateSourceUrl(URL)
    app = be.db.one("SELECT icon, hero FROM apps WHERE url=?", (MOVED,))
    assert (app["icon"], app["hero"]) == tuple(os.path.relpath(os.path.join(new, n), data_dir()) for n in ("icon.svg", "hero.png"))
    assert sorted(os.listdir(new)) == ["hero.png", "icon.svg"] and os.listdir(old) == ["hero.jpg"]      # moved; what no row named stays
    with open(os.path.join(new, "icon.svg"), "rb") as f, open(os.path.join(new, "hero.png"), "rb") as g:
        assert (f.read(), g.read()) == (b"<svg/>", b"PNG the hero")
    # another project's Sync at the old address, with images of its own, takes nothing from the moved app
    sync._drop_older(os.path.join(old, "icon.png"), old, "icon")
    sync._drop_older("", old, "hero")
    assert sorted(os.listdir(new)) == ["hero.png", "icon.svg"]
    assert "and its icon and hero image (R3.2, R3.3) until the next Sync" in " ".join(reqdocs.item("R2.10.1").split())
    # an image the row names that is no file of the app's folder, or is gone, is named as it was
    be.db.x("UPDATE apps SET icon=?, hero=?, error_code='Renamed', error_extra=? WHERE url=?",
            ("elsewhere/icon.png", os.path.relpath(os.path.join(new, "gone.png"), data_dir()), json.dumps({"new_url": URL}), MOVED))
    be.updateSourceUrl(MOVED)
    app = be.db.one("SELECT icon, hero FROM apps WHERE url=?", (URL,))
    assert (app["icon"], app["hero"]) == ("elsewhere/icon.png", os.path.relpath(os.path.join(new, "gone.png"), data_dir()))


# PR #1096's review, P1-18: the row's error line and the Add source card's name, description and "Installed outside"
# line were made plain text here, and no test held them to it: the tests looked for words, which a Text that reads
# them as markup still shows for plain words. How it slipped past: every value a test gave those lines was plain
# words. The class is a text from outside (a forge's answer, a project's name) in a Text of Qt's default format, so
# each line is given a value that reads as markup, and held to showing its characters (#491 is the class window-wide).
def formats_of(under, text):
    """Whether each visible Text under `under` that shows exactly `text` shows it as plain text."""
    from PySide6.QtQml import QQmlExpression, qmlContext
    from test_sandbox_ui_surfaces import _items
    return [bool(QQmlExpression(qmlContext(o), o, "textFormat === Text.PlainText").evaluate()[0]) for o in _items(under)
            if o.metaObject().className().startswith("QQuickText") and o.property("text") == text and o.property("visible") is True]


def test_what_a_forge_and_a_project_say_is_shown_as_its_characters_on_a_sources_row_and_add_sources_card(ui, be, threads, monkeypatch):
    from PySide6.QtCore import QObject
    markup = '<b>Widget</b> <a href="https://evil.example/">here</a><br><img src="x">'
    # the row's error line: where the forge says the project moved to
    moved_source(be)
    be.db.x("UPDATE apps SET error_extra=? WHERE url=?", (json.dumps({"new_url": markup}), URL))
    ui.setProperty("src", row_of(be))
    assert formats_of(ui.findChild(QObject, "row"), "Moved to " + markup) == [True]
    # ...and any other error's own words
    be.db.x("UPDATE apps SET error_code='Unsupported', error=? WHERE url=?", (markup, URL))
    ui.setProperty("src", row_of(be))
    assert formats_of(ui.findChild(QObject, "row"), markup) == [True]
    # Add source's card: the project's name and description, and the install made outside, as the computer names it
    address = "https://github.com/acme/widget"
    out = previewed_by(be, threads, monkeypatch, address, {})
    dlg = dialog(ui, "addSource")
    call(dlg, "openWith", address, {})
    threads.clear()
    be.sourcePreview.emit({**out, "name": "n " + markup, "description": "d " + markup, "foreign": "f " + markup})
    for line in ("n " + markup, "d " + markup, f"Installed outside AppKata (f {markup})"):
        assert formats_of(dlg, line) == [True], line


def test_only_a_moved_sources_row_has_update_url(ui, be, threads):
    """R2.10: of the table's errors, `Renamed` alone has the button."""
    from PySide6.QtCore import QObject
    from test_sandbox_ui_surfaces import _seen
    moved_source(be)
    row, button = ui.findChild(QObject, "row"), ui.findChild(QObject, "updateUrl")
    for code, extra, says in (("NoReleases", {}, "No releases found"), ("RateLimited", {"reset": 0, "status": 403}, "Rate limited until"),
                              ("Unreachable", {}, "moved"), ("NotFound", {"new_url": MOVED}, "Repository not found"),
                              ("Renamed", {"new_url": "not an address"}, "Moved to not an address"), ("Renamed", {}, "Moved to ")):
        be.db.x("UPDATE apps SET error_code=?, error_extra=? WHERE url=?", (code, json.dumps(extra), URL))
        item = row_of(be)
        ui.setProperty("src", item)
        assert item["newUrl"] == "" and button.property("visible") is False and "Update URL" not in _seen(row), code
        assert any(t.startswith(says) for t in _seen(row)), (code, _seen(row))
        before = kept_by(be, URL)
        be.updateSourceUrl(URL)         # and the slot moves nothing for it
        assert kept_by(be, URL) == before and threads == []


# PR #1096's review, P1-13: Update URL took whatever address the Source's forge answered that urls.parse
# could read, which is more than Add source takes: a file of this computer, `nostr:`, another host, a
# machine of the user's own network. How it slipped past: the tests gave the row a forge's address on the
# Source's host, or text that is no address at all. The class is an address from outside taken on the
# check of another road: each kind of address urls.parse reads is here, and none but a rename's has the button.
@pytest.mark.parametrize("answered", [
    "file:///home/me/x", "/home/me/x/y", "~/x/y", "nostr://npub1abc", "nostr:npub1abc", "naddr1abc",
    "https://192.168.1.10/a/b", "https://gitlab.com/example/demo", "https://github.com.evil.example/example/demo", "https://github.com:8443/example/demo",
    "ssh://git@internal.lan.example/a/b", "git@internal.example:a/b", "https://github.com/example/<img src=x>", "https://github.com/example/de mo",
    "https://github.com/example/demo%20two", "https://github.com/example/d\"emo", "https://github.com/a",
    5, None, ["https://github.com/a/b"], {"url": "https://github.com/a/b"},
])
def test_update_url_is_offered_only_for_a_move_on_the_sources_own_forge(ui, be, threads, answered):
    """R2.10.1, R2.2, R9.2.2: the row says where the forge says the project went, and has no button for it."""
    import reqdocs
    from PySide6.QtCore import QObject
    from test_sandbox_ui_surfaces import _seen
    moved_source(be)
    be.db.x("UPDATE apps SET error_extra=? WHERE url=?", (json.dumps({"new_url": answered}), URL))
    row, button = ui.findChild(QObject, "row"), ui.findChild(QObject, "updateUrl")
    item = row_of(be)
    ui.setProperty("src", item)
    assert item["newUrl"] == "" and button.property("visible") is False and "Update URL" not in _seen(row)
    assert item["errorText"] == f"Moved to {answered}" and any(t.startswith("Moved to") for t in _seen(row))
    before = kept_by(be, URL)
    be.updateSourceUrl(URL)
    assert kept_by(be, URL) == before and threads == [] and row_of(be)["url"] == URL
    # ...and a rename, as each forge answers one, has it: on the host, as an address or as the forge's page of it
    for renamed in (MOVED, MOVED + "/", MOVED + ".git", MOVED.replace("https://", "https://GitHub.com/"[:8]).replace("github.com", "GitHub.com"),
                    "https://github.com/New-Owner_2/demo.app~1"):
        assert be._moved_to({"error_code": "Renamed", "error_extra": json.dumps({"new_url": renamed})}, URL), renamed
    said = " ".join(reqdocs.item("R2.10.1").split())
    assert "The button is offered only for a move a forge's rename makes: to a forge's address (R2.2) on the Source's own host" in said


def test_update_url_moves_nothing_where_a_source_or_an_install_would_be_lost(ui, be, threads, monkeypatch):
    from appkata_core import APPKATA_REPO, sync, wording
    from appkata_core.db import now
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    moved_source(be, installed=True)

    def refused(why):
        before = (kept_by(be, URL), kept_by(be, MOVED))
        be.updateSourceUrl(URL)
        assert (kept_by(be, URL), kept_by(be, MOVED)) == before and threads == []
        assert toasts == [("error", why)] and not be.db.one("SELECT 1 FROM audit WHERE action='updated the URL of'")
        del toasts[:]
    # the new address is a Source already
    be.db.x("INSERT INTO sources(url, input_url, settings, added_at) VALUES(?,?,?,?)", (MOVED, MOVED, "{}", now()))
    refused(f"Source URL not updated: {MOVED} is a Source already (remove this one)")
    be.db.x("DELETE FROM sources WHERE url=?", (MOVED,))
    # both addresses have an install (a Trust lists the new one)
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)", (MOVED, "Demo Studio", "2.0", "appimage", "{}", now()))
    refused(f"Source URL not updated: the app at {MOVED} is installed too (uninstall one of them)")
    # an install running or waiting for either
    be.db.x("DELETE FROM installs WHERE url=?", (MOVED,))
    be._busy[URL] = {"phase": "Downloading"}
    before = kept_by(be, URL)
    be.updateSourceUrl(URL)
    assert kept_by(be, URL) == before and [kind for kind, _ in toasts] == ["info"]
    del toasts[:], be._busy[URL]
    # the built-in Source's address is the code's own
    be.db.x("INSERT OR IGNORE INTO sources(url, input_url, settings, added_at) VALUES(?,?,?,?)", (APPKATA_REPO, APPKATA_REPO, "{}", now()))
    be.db.x("INSERT OR REPLACE INTO apps(url, name, releases, error_code, error_extra) VALUES(?,?,?,?,?)",
            (APPKATA_REPO, "AppKata", "[]", "Renamed", json.dumps({"new_url": MOVED})))
    be.reload()
    assert next(s for s in be.sourceItems if s["url"] == APPKATA_REPO)["newUrl"] == ""
    assert be._moved_to(be.db.one("SELECT * FROM apps WHERE url=?", (APPKATA_REPO,)), APPKATA_REPO) == MOVED
    be.updateSourceUrl(APPKATA_REPO)
    assert toasts == [("error", "Source URL not updated: built in")] and kept_by(be, APPKATA_REPO)["sources"][0]["url"] == APPKATA_REPO
    del toasts[:]
    # the app at the new address is installed, and this one isn't: the Source moves, and that app stays as it is
    be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)", (MOVED, "Demo Studio", "2.0", "appimage", "{}", now()))
    be.db.x("INSERT INTO app_settings(url, pinned) VALUES(?,?)", (MOVED, "2.0"))
    be.db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (MOVED, "Demo Studio", "[]"))
    theirs = {t: rows for t, rows in kept_by(be, MOVED).items()}
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    be.updateSourceUrl(URL)
    assert toasts == [] and kept_by(be, URL) == {}
    after = kept_by(be, MOVED)
    assert after.pop("sources")[0]["url"] == MOVED and after == theirs
    assert sorted(wording.codes("source-url-")) == ["source-url-both-installed", "source-url-built-in", "source-url-taken"]


# ---------------------------------------------------------------- Update URL takes the user's own review along (R2.10.1; the walk thru of Dec 31, item 59)
# PR #1096's review, question 3. How it slipped past: Update URL was held to the database's tables that keep
# something by an app's URL (kept_by), and the user's own review is kept by the app's URL in a file, of which the
# `reviews` table is only a reading, left out of that list on purpose as "the Trust's own". The class is what is
# kept by an app's URL outside the tables the move rewrites; the test asks the catalog, where everything kept of
# an app comes together, what the moved app still has and whether the old address is still an app.
OWN_REVIEWS = """# My reviews

| App | Source | Tags | Trust | Rating |
|---|---|---|---|---|
| Other | https://github.com/example/other | foss | 3 | |
| Demo Studio | [the project]({url}) | editor, foss | 4 | 5 |

# Demo Studio

Works well \\| on every desktop.

## Demo Studio::Settings

- Forge: gitlab
- Download filter: `AppImage$`

# Other

Fine.
"""


def own_reviews(be, tmp_path, url=URL):
    """The user's review file with a review of the app at `url`, read into the database as a start reads it."""
    from appkata_core import sync
    path = tmp_path / "reviews" / "AppKata.md"
    path.parent.mkdir()
    path.write_text(OWN_REVIEWS.format(url=url), encoding="utf-8")
    be._prefs["reviewPath"] = str(path)
    sync.sync_own(be.db, sync.own_trust(be.db, str(path)))
    be.reload()
    return path


def reviewed(be, url):
    """What the catalog has of the app at `url` from the user's own review; None where the catalog has no such app."""
    a = next((a for a in be._apps if a["url"] == url), None)
    return a and {"name": a["name"], "trust": a["trust"], "rating": a["rating"], "tags": a["tags"], "own": a["ownReview"],
                  "recommended": a["sourceSettings"]["recommended"], "by": a["sourceSettings"]["recommendedBy"]}


def test_update_url_moves_the_users_own_review_with_the_source(ui, be, threads, monkeypatch, tmp_path):
    from appkata_core import sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    mine = {"name": "Demo Studio", "trust": 4, "rating": 5, "tags": ["editor", "foss"], "own": True,
            "recommended": {"forge": "gitlab", "assetFilter": "AppImage$"}, "by": {"forge": "you", "assetFilter": "you"}}
    assert reviewed(be, URL) == mine and reviewed(be, MOVED) is None
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    # the moved app is the one the user reviewed, and the old address is no app of the catalog's
    assert toasts == [] and reviewed(be, MOVED) == mine and reviewed(be, URL) is None
    assert [r["url"] for r in be.db.all("SELECT url FROM reviews ORDER BY url")] == [MOVED, "https://github.com/example/other"]
    # the file: the row's Source names the new address in the form it was written in, and nothing else changed
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=MOVED)
    assert not os.path.exists(str(path) + ".tmp")
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["action"], json.loads(last["detail"])) == ("updated the URL of", {"from": URL, "to": MOVED, "review": "moved"})
    import reqdocs
    said = " ".join(reqdocs.item("R2.10.1").split())
    assert "Your own review of the app (R8.5) goes with the Source: its row in your review file names the new address" in said
    assert 'a message says "Review not moved to the new URL: <cause> (change its Source in <file>)"' in said
    assert "with both addresses, and that your review moved with it" in " ".join(reqdocs.item("R13.3").split())


def test_update_url_goes_through_where_the_users_own_review_cant_be_saved_and_says_so(ui, be, threads, monkeypatch, tmp_path, caplog):
    from appkata_core import sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    monkeypatch.setattr(shutil, "copymode", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "Access is denied", b)))      # it can't be put in place
    synced = []
    monkeypatch.setattr(sync, "sync_app", lambda db, http, url, root=None: synced.append(url))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    # the move is done, with its Audit entry and its Sync, and the review is where it was, which is said
    assert kept_by(be, URL) == {} and "sources" in kept_by(be, MOVED)
    (said,) = toasts
    assert said[0] == "error" and said[1].startswith("Review not moved to the new URL: ") and said[1].endswith(f" (change its Source in {path})")
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=URL) and reviewed(be, URL)["own"] is True
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["action"], json.loads(last["detail"])) == ("updated the URL of", {"from": URL, "to": MOVED})
    assert len(threads) == 1
    threads.pop().run()
    assert synced == [MOVED] and "wasn't moved" in caplog.text
    assert os.listdir(path.parent) == ["AppKata.md"]            # and nothing is left beside the file (P2-14)


# Pass 2 of #1096's review, P2-14 and question 5. How it slipped past: the review file of every test was a plain
# file with the mode the test run gave it, and the one failure a test made was before the temporary file existed.
# The class is "written as X writes it" said of two copies of a writer: there is one writer now (review.write),
# and each property of the file is held through both of its callers, a save and the move.
def _by_a_save(path):
    from appkata_core import review
    return review.save(str(path), "Demo Studio", URL, ["editor"], 4, 5, "Works.").saved


def _by_the_move(path):
    from appkata_core import sync
    return sync.move_own_review(str(path), URL, MOVED)


@pytest.mark.parametrize("written", [_by_a_save, _by_the_move], ids=["a-save", "the-move"])
def test_the_review_file_is_written_through_its_link_with_its_mode_and_nothing_left_beside_it(tmp_path, monkeypatch, written):
    from appkata_core import review, sync
    repo, home = tmp_path / "reviews-repo", tmp_path / "home"
    repo.mkdir(), home.mkdir()
    real, link = repo / "AppKata.md", home / "AppKata.md"
    real.write_text(OWN_REVIEWS.format(url=URL), encoding="utf-8")
    mode = 0o600 if os.name != "nt" else os.stat(real).st_mode & 0o777
    os.chmod(real, mode)
    try:
        os.symlink(real, link)
    except OSError:
        pytest.skip("this account may not make a link")
    assert written(link)
    # the link is a link still, the file it leads to is the one written, with the mode it had
    assert os.path.islink(link) and os.path.realpath(link) == os.path.realpath(real)
    assert real.read_text(encoding="utf-8") != OWN_REVIEWS.format(url=URL) and os.stat(real).st_mode & 0o777 == mode
    assert os.listdir(repo) == ["AppKata.md"] and os.listdir(home) == ["AppKata.md"]
    # a write that fails once its temporary file is made leaves nothing beside the file, and the file as it was
    was = real.read_bytes()
    real.write_text(OWN_REVIEWS.format(url=URL), encoding="utf-8")
    was = real.read_bytes()
    monkeypatch.setattr(shutil, "copymode", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "Access is denied", b)))
    with pytest.raises(PermissionError):
        written(link)
    assert os.listdir(repo) == ["AppKata.md"] and real.read_bytes() == was
    monkeypatch.undo()
    # a file the user made read-only can't be written (question 5: A): it is refused, and is as it was
    os.chmod(real, 0o444)
    try:
        if os.access(real, os.W_OK):
            pytest.skip("this account may write a read-only file (root)")
        with pytest.raises(PermissionError, match="read-only"):
            written(link)
        assert real.read_bytes() == was and os.listdir(repo) == ["AppKata.md"]
    finally:
        os.chmod(real, 0o644)
    # ...and a link that leads nowhere is no review to move, and a save makes the file it leads to
    os.remove(real)
    if written is _by_the_move:
        assert not sync.move_own_review(str(link), URL, MOVED)
    else:
        assert written(link) and os.path.islink(link) and "Demo Studio" in real.read_text(encoding="utf-8")


@pytest.mark.parametrize("auto_commit, auto_push", [(False, False), (False, True), (True, False), (True, True)],
                         ids=["neither", "push-alone", "commit", "commit-and-push"])
def test_update_urls_moved_review_follows_auto_commit_and_auto_push_as_a_save_does(ui, be, threads, monkeypatch, tmp_path, auto_commit, auto_push):
    """R2.10.1, R8.5 (the walk thru of Dec 31, item 18: C). The move left the file written and never committed,
    whatever the settings: a user whose reviews repository is always committed found it changed."""
    import subprocess
    from appkata_core import review, sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    repo, bare = path.parent, tmp_path / "origin.git"

    def git(*args, at=repo):
        return subprocess.run(["git", "-C", str(at), *args], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    git("remote", "add", "origin", str(bare))
    git("add", "AppKata.md")
    git("commit", "-q", "-m", "Reviews")
    be._prefs["autoCommit"], be._prefs["autoPush"] = auto_commit, auto_push
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    asked, step = [], review.commit_file
    monkeypatch.setattr(review, "commit_file", lambda p, message, push=False: asked.append((message, push)) or step(p, message, push))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=MOVED)          # written at once, whatever the settings
    for thread in list(threads):        # the commit's own thread, which a quit waits for, and the Sync's
        thread.run()
    subjects = git("log", "--format=%s").split("\n")[:-1]
    pushed = subprocess.run(["git", "--git-dir", str(bare), "log", "--format=%s", "main"], capture_output=True, text=True).stdout
    moves = [json.loads(x["detail"]) for x in be.db.all("SELECT detail FROM audit WHERE kind='review' AND action='committed the moved review of'")]
    if not auto_commit:                 # left written: no commit, whatever Auto-push says
        assert subjects == ["Reviews"] and asked == [] and toasts == [] and moves == [] and git("status", "--porcelain").strip() == "M AppKata.md"
    else:                               # the save's own step, with the user's Auto-push; an unsigned commit is never pushed (R8.5)
        assert subjects == ["Review Demo Studio", "Reviews"] and asked == [("Review Demo Studio", auto_push)] and pushed == ""
        sha = git("rev-parse", "HEAD").strip()[:7]
        assert toasts == ([("error", f"Review moved, not pushed: commit {sha} isn't signed (open the app's review for Amend with signing)")]
                          if auto_push else [])
        # ...and the app's review dialog then opens on that commit, as on a save's answer, while it is the last one
        # ...of that app alone: another app's review, and one with no review yet, open on Save (pass 4 of #1096's
        # review, P4-10: every app's dialog opened on the commit, for as long as it was the last one)
        assert be.reviewData("https://github.com/example/other")["result"] is None
        assert (be._unsigned_review != "") == auto_push
        opened_on = be.reviewData(MOVED)["result"]
        assert opened_on == ({"saved": True, "committed": sha, "signed": False, "pushed": False,
                              "error": f"Commit {sha} isn't signed, so it wasn't pushed."} if auto_push else None)
        # ...and for that one opening: after Cancel the app's review opens on Save, as after a save's own answer
        assert be.reviewData(MOVED)["result"] is None and be._unsigned_review == ""
        if auto_push:                   # a commit made since is never the one a dialog opens on
            be._unsigned_review, be._unsigned_review_of = git("rev-parse", "HEAD").strip(), MOVED
            git("commit", "-q", "--allow-empty", "-m", "Another")
            assert be.reviewData(MOVED)["result"] is None and be._unsigned_review == ""
        assert moves == [{"commit": sha, "signed": False, "pushed": False}] and git("status", "--porcelain").strip() == ""
    said = " ".join(reqdocs_item("R2.10.1").split())
    assert ("and then follows your Auto-commit and Auto-push settings exactly as a save does (R8.5): it is committed as `Review <App>` "
            "(`Review <App>, <App>` where your file has several reviews at the address, which all move) with "
            "auto-commit on, pushed only if that commit is signed and auto-push is on, and left written otherwise") in said


def test_update_url_commits_the_moved_review_only_where_a_save_would_a_file_in_a_git_repository(ui, be, threads, monkeypatch, tmp_path):
    """R2.10.1, R8.3, R8.4.6 (pass 3 of #1096's review, P3-3): Auto-commit on, turned on for an earlier file, and
    the review file in no repository. The dialog offers no Auto-commit for such a file, so a save never commits
    it and says nothing of git; the move read the preference alone, and ended in an error and a Reviews entry."""
    from appkata_core import review, sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    assert not review.repo_state(str(path)).in_repo and be.reviewData(URL)["inRepo"] is False
    be._prefs["autoCommit"], be._prefs["autoPush"] = True, True
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    asked = []
    monkeypatch.setattr(review, "commit_file", lambda p, message, push=False: asked.append(message) or review.SaveResult(True))
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    started = len(threads)
    be.updateSourceUrl(URL)
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=MOVED)          # the file is written
    assert len(threads) == started + 1                  # the Sync's thread alone: no commit step is started
    for thread in list(threads):
        thread.run()
    assert asked == [] and toasts == []
    assert be.db.all("SELECT detail FROM audit WHERE kind='review'") == []
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["action"], json.loads(last["detail"])) == ("updated the URL of", {"from": URL, "to": MOVED, "review": "moved"})
    # a git that can't be run is no repository either, as the dialog has it
    from appkata_core import gitsig
    monkeypatch.setattr(gitsig, "git", lambda *a, **k: (_ for _ in ()).throw(gitsig.GitError("git isn't installed")))
    assert be._review_file_in_a_repository(str(path)) is False


MOVED_COMMIT_ENDS = {
    "committed": dict(committed="c0ffee1234", signed=False),
    "committed, signed and pushed": dict(committed="c0ffee1234", signed=True, pushed=True),
    "failed": dict(error="Commit failed: gpg failed to sign the data"),
    "nothing to commit": {},
    # (pass 5 of #1096's review, P5-15: not known is recorded as not known, never as not signed)
    "committed, its signature not read": dict(committed="c0ffee1234", signed=None, why="signature", cause="git cat-file timed out",
                                              error="Commit c0ffee1's signature couldn't be read (git cat-file timed out)."),
}


@pytest.mark.parametrize("ends", sorted(MOVED_COMMIT_ENDS))
def test_the_moved_reviews_audit_entry_is_of_a_commit_that_was_made(ui, be, threads, monkeypatch, tmp_path, ends):
    """R13.3, R13.4 (pass 3 of #1096's review, P3-6): the entry was written whatever the commit step ended with,
    as "You moved <App>"."""
    from appkata_core import audit, review, sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    be._prefs["autoCommit"] = True
    monkeypatch.setattr(be, "_review_file_in_a_repository", lambda p: True)
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    monkeypatch.setattr(review, "commit_file", lambda p, message, push=False: review.SaveResult(True, **MOVED_COMMIT_ENDS[ends]))
    be.updateSourceUrl(URL)
    for thread in list(threads):
        thread.run()
    entries = [(a["action"], a["subject"], a["url"], json.loads(a["detail"])) for a in audit.page(be.db, kind="review")]
    made = MOVED_COMMIT_ENDS[ends].get("committed")
    assert entries == ([("committed the moved review of", "Demo Studio", MOVED,
                         {"commit": "c0ffee1", "signed": MOVED_COMMIT_ENDS[ends].get("signed", False), "pushed": "pushed" in ends})] if made else [])
    assert MOVED_COMMIT_ENDS[ends].get("signed", False) == (None if "not read" in ends else "signed" in ends)
    # the move itself is the Source's entry, whatever the commit ended with
    last = be.db.one("SELECT * FROM audit WHERE kind='source' ORDER BY id DESC LIMIT 1")
    assert (last["action"], json.loads(last["detail"])) == ("updated the URL of", {"from": URL, "to": MOVED, "review": "moved"})
    import reqdocs
    assert ("the commit of a review moved with its Source's URL (R2.10.1: commit, signed, pushed), where one was made"
            in " ".join(reqdocs.item("R13.3").split()))


# Pass 3 of #1096's review, P3-5 and P3-7. How they slipped past: item 18's test ran the commit step to its two
# good ends and one refusal, and read that one as the save's own words. The class is an action with several ends
# of which some say nothing, or say it in words made for another screen. The harness: every end the moved
# review's commit step has, each held to a message of the move's own (or to none, where it did what was asked).
MOVED_COMMIT_SAYS = {
    "committed": (dict(committed="c0ffee1234", signed=False), None),
    "committed and pushed": (dict(committed="c0ffee1234", signed=True, pushed=True), None),
    "nothing to commit": ({}, None),
    "not signed, so not pushed": (dict(committed="c0ffee1234", error="Commit c0ffee1 isn't signed, so it wasn't pushed.", why="unsigned"),
                                  "Review moved, not pushed: commit c0ffee1 isn't signed (open the app's review for Amend with signing)"),
    "the commit failed": (dict(error="Commit failed: gpg failed to sign the data", why="commit", cause="gpg failed to sign the data"),
                          "Review moved, not committed: gpg failed to sign the data (commit {path} yourself)"),
    "the push failed": (dict(committed="c0ffee1234", signed=True, error="Push failed: no route to host", why="push", cause="no route to host"),
                        "Review moved, not pushed: no route to host (push {path}'s commit yourself)"),
    "in no repository by then": (dict(error="The file isn't in a git repository, so it wasn't committed.", why="repository",
                                      cause="it is in no git repository"),
                                 "Review moved, not committed: it is in no git repository (commit {path} yourself)"),
    # (pass 4 of #1096's review, P4-11: the commit is made, and the read of its signature ran out of time)
    "committed, its signature not read": (dict(committed="c0ffee1234", why="signature", cause="git log timed out",
                                               error="Commit c0ffee1's signature couldn't be read (git log timed out), so it wasn't pushed."),
                                          "Review moved, not pushed: commit c0ffee1's signature not read: git log timed out (push {path}'s commit yourself)"),
    # (pass 5 of #1096's review, P5-18: a merge in progress in the file's repository, which a commit would end)
    "a merge in progress": (dict(error="Review not committed: a merge is in progress in /home/jo/reviews (finish it, then save again)",
                                 why="in-progress", cause="a merge is in progress in /home/jo/reviews"),
                            "Review moved, not committed: a merge is in progress in /home/jo/reviews (finish it, then commit {path} yourself)"),
    "an error nobody expected": (RuntimeError("something nobody\nexpected"),
                                 "Review moved, not committed: something nobody expected (commit {path} yourself)"),
    "a restart in progress": (None, "Review moved, not committed: restart in progress (commit {path} yourself)"),
    "a quit with nothing asked": (None, "Review moved, not committed: quit in progress (commit {path} yourself)"),
}


@pytest.mark.parametrize("ends", sorted(MOVED_COMMIT_SAYS))
def test_every_end_of_the_moved_reviews_commit_is_said_in_words_of_the_moves_own(ui, be, threads, monkeypatch, tmp_path, ends):
    from appkata_core import review, sync
    answer, says = MOVED_COMMIT_SAYS[ends]
    moved_source(be)
    path = own_reviews(be, tmp_path)
    be._prefs["autoCommit"], be._prefs["autoPush"] = True, True
    monkeypatch.setattr(be, "_review_file_in_a_repository", lambda p: True)
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)

    def commit_file(p, message, push=False):
        if isinstance(answer, Exception):
            raise answer
        return review.SaveResult(True, **answer)
    monkeypatch.setattr(review, "commit_file", commit_file)
    if answer is None:                  # closed to new work, with the window open or not (Backend._closing)
        with be._closing_lock:
            be._closing = True
        if ends == "a restart in progress":
            be._then = lambda: None
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    for thread in list(threads):
        thread.run()
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=MOVED)          # the review moved, whatever its commit did
    assert toasts == ([("error", says.format(path=path))] if says else [])
    for kind, text in toasts:           # the owner's rule for a message
        assert "AppKata" not in text.replace(str(path), "") and not text.endswith(".")
    assert (be._unsigned_review == "c0ffee1234") == (ends == "not signed, so not pushed")
    assert "as after a save (R8.5); it opens so once, and for that app's review alone." in " ".join(reqdocs_item("R2.10.1").split())
    # a commit that was made is in the Audit, whatever came after it (R13.3)
    audited = [json.loads(x["detail"]) for x in be.db.all("SELECT detail FROM audit WHERE kind='review' AND action='committed the moved review of'")]
    assert bool(audited) == bool(isinstance(answer, dict) and answer.get("committed"))
    said = " ".join(reqdocs_item("R2.10.1").split())
    assert ('A commit step that doesn\'t end so says it: "Review moved, not committed: <cause> (commit <file> yourself)", as while AppKata is '
            'closing; "Review moved, not pushed: <cause> (push <file>\'s commit yourself)"; where a merge or the like is in progress in the '
            'file\'s repository (R8.5) "Review moved, not committed: a merge is in progress in <repository> (finish it, then commit <file> '
            'yourself)"; and for a commit that isn\'t signed "Review moved, '
            'not pushed: commit <id> isn\'t signed (open the app\'s review for Amend with signing)", and the app\'s review dialog then opens on '
            "that commit, with **Amend with signing** and **How to set up signing**, as after a save (R8.5)") in said


def test_two_reviews_at_one_address_move_together_and_are_committed_as_one_commit_that_names_both(ui, be, threads, monkeypatch, tmp_path):
    """R2.10.1 (pass 3 of #1096's review, P3-11): the commit's message for a Source with two reviews was in no
    requirement and no test."""
    import subprocess
    from appkata_core import audit, sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    text = path.read_text(encoding="utf-8")
    table_end = text.index("\n\n", text.index("|---"))
    two = text[:table_end] + f"\n| Demo Two | {URL} | foss | 2 | 3 |" + text[table_end:] + "\n# Demo Two\n\nThe same project, as I knew it.\n"
    path.write_text(two, encoding="utf-8")
    repo = path.parent

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    git("add", "AppKata.md")
    git("commit", "-q", "-m", "Reviews")
    be._prefs["autoCommit"] = True
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    for thread in list(threads):
        thread.run()
    after = path.read_text(encoding="utf-8")
    from appkata_core import trustfile
    assert [(r.app, r.url) for r in trustfile.parse(after).rows if r.url in (URL, MOVED)] == [("Demo Studio", MOVED), ("Demo Two", MOVED)]
    assert len([1 for a, b in zip(two.split("\n"), after.split("\n")) if a != b]) == 2 and len(two.split("\n")) == len(after.split("\n"))
    assert git("log", "--format=%s").split("\n")[:2] == ["Review Demo Studio, Demo Two", "Reviews"] and toasts == []
    sha = git("rev-parse", "HEAD").strip()[:7]
    assert [(a["action"], a["subject"], json.loads(a["detail"])) for a in audit.page(be.db, kind="review")] == [
        ("committed the moved review of", "Demo Studio, Demo Two", {"commit": sha, "signed": False, "pushed": False})]


def reqdocs_item(name):
    import reqdocs
    return reqdocs.item(name)


def test_update_url_says_a_read_only_review_file_wasnt_written(ui, be, threads, monkeypatch, tmp_path):
    from appkata_core import sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    os.chmod(path, 0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this account may write a read-only file (root)")
        be.updateSourceUrl(URL)
    finally:
        os.chmod(path, 0o644)
    assert toasts == [("error", f"Review not moved to the new URL: the file is read-only (change its Source in {path})")]
    assert path.read_text(encoding="utf-8") == OWN_REVIEWS.format(url=URL) and "sources" in kept_by(be, MOVED)
    import reqdocs
    assert "Where it can't be written (a file you made read-only is one), the Source has moved all the same" in " ".join(reqdocs.item("R2.10.1").split())


@pytest.mark.parametrize("source, moved", [
    ("https://github.com/example/demo", "https://github.com/example/demo-studio"),
    ("<https://github.com/example/demo>", "<https://github.com/example/demo-studio>"),
    ("[Demo](https://github.com/example/demo/)", "[Demo](https://github.com/example/demo-studio)"),
    ("[https://github.com/example/demo](https://github.com/example/demo)", "[https://github.com/example/demo-studio](https://github.com/example/demo-studio)"),
    ("github.com/example/demo", "https://github.com/example/demo-studio"),
    # a link's text that isn't the old address is the user's own words, whatever it reads as (P2-17): another
    # project's address, and text that merely parses as an address
    ("[fork of github.com/upstream/demo](https://github.com/example/demo)", "[fork of github.com/upstream/demo](https://github.com/example/demo-studio)"),
    ("[github.com/upstream/demo](https://github.com/example/demo)", "[github.com/upstream/demo](https://github.com/example/demo-studio)"),
    ("[v1.0/stable/builds](https://github.com/example/demo)", "[v1.0/stable/builds](https://github.com/example/demo-studio)"),
    ("[~/notes](https://github.com/example/demo)", "[~/notes](https://github.com/example/demo-studio)"),
    ("[./README](https://github.com/example/demo)", "[./README](https://github.com/example/demo-studio)"),
    ("[github.com/example/demo](https://github.com/example/demo)", "[https://github.com/example/demo-studio](https://github.com/example/demo-studio)"),
])
def test_a_moved_reviews_row_names_the_new_address_in_the_form_it_was_written_in(source, moved):
    from appkata_core import trustfile
    text = f"intro\n\n| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| A \\| B | {source} | foss | ⭐⭐ | |\n\n# A | B\n\nText.\n"
    after = trustfile.move_review(text, URL, MOVED)
    assert after == text.replace(f"| {source} |", f"| {moved} |")
    (row,) = trustfile.parse(after).rows
    assert (row.app, row.url, row.tags, row.trust, row.rating) == ("A | B", MOVED, ["foss"], 2, None)
    # nothing to move: no row names the old address, the file has no table, or the new address has a review of its own
    assert trustfile.move_review(after, URL, MOVED) is None and trustfile.move_review("# Notes\n", URL, MOVED) is None
    both = after.rstrip("\n").replace("\n\n# A", f"\n| Old | {URL} | | 1 | |\n\n# A") + "\n"
    assert len(trustfile.parse(both).rows) == 2
    with pytest.raises(trustfile.ReviewAtBoth):         # a review at each address: neither is written over
        trustfile.move_review(both, URL, MOVED)
    assert trustfile.move_review(both.replace(URL, URL + "-gone"), URL, MOVED) is None       # one at the new address alone: nothing to move


def test_update_url_leaves_both_reviews_where_the_file_has_one_at_the_new_address_and_says_so(ui, be, threads, monkeypatch, tmp_path, caplog):
    """R2.10.1, the walk thru of Dec 31, item 19 (C): both stayed and nothing was said."""
    from appkata_core import sync
    moved_source(be)
    path = own_reviews(be, tmp_path)
    text = path.read_text(encoding="utf-8")
    table_end = text.index("\n\n", text.index("|---"))
    both = text[:table_end] + f"\n| Demo at its new home | {MOVED} | foss | 2 | 3 |" + text[table_end:]
    path.write_text(both, encoding="utf-8")
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.updateSourceUrl(URL)
    # (which one to remove is said: the one at the old address, which no Update URL comes back to; pass 3's question 3, B)
    assert toasts == [("error", f"Review not moved to the new URL: {MOVED} has one already (remove the one at {URL} in {path})")]
    assert path.read_text(encoding="utf-8") == both             # both rows as they were
    assert kept_by(be, URL) == {} and "sources" in kept_by(be, MOVED)       # the Source moved all the same
    last = be.db.one("SELECT * FROM audit ORDER BY id DESC LIMIT 1")
    assert (last["action"], json.loads(last["detail"])) == ("updated the URL of", {"from": URL, "to": MOVED})
    import reqdocs
    assert ('both reviews stay as they are, and a message says "Review not moved to the new URL: <new URL> has one already (remove the one at '
            '<old URL> in <file>)", each address as your file writes it.'
            in " ".join(reqdocs.item("R2.10.1").split()))
    # Pass 4 of #1096's review, question 4 (B): each address is said as its row writes it, which a search of the file
    # finds. The normalized ones were said, and these rows, written in git's short form and as a link, have neither.
    short = lambda url: "git@github.com:" + url.split("github.com/")[1] + ".git"
    written = both.replace(f"| [the project]({URL}) |", f"| {short(URL)} |").replace(f"| {MOVED} |", f"| [its new home]({MOVED}/) |")
    assert f"({URL})" not in written and f"| {MOVED} |" not in written and f"| {short(URL)} |" in written
    path.write_text(written, encoding="utf-8")
    from appkata_core import trustfile
    with pytest.raises(trustfile.ReviewAtBoth) as e:
        trustfile.move_review(written, URL, MOVED)
    assert (e.value.at_old, e.value.at_new) == (short(URL), MOVED + "/")
    del toasts[:]
    assert be._move_own_review(URL, MOVED) is False
    assert toasts == [("error", f"Review not moved to the new URL: {MOVED}/ has one already (remove the one at {short(URL)} in {path})")]
    assert path.read_text(encoding="utf-8") == written


# Pass 2 of #1096's review, P2-18. How it slipped past: the move's tests wrote only rows that are reviews, so "a row
# that names the address" and "a review at the address" were the same thing in each. The class is two readers of
# one file that disagree on what a row is; the harness gives the move every kind of row the file's reader skips
# (R10.2), at each address, and holds the move to what the reader says the file holds.
SKIPPED_ROWS = {"listed twice": "| demo | {at} | | | |", "a bad tag": "| Other | {at} | Bad Tag | 3 | |",
                "a value past 5": "| Other | {at} | foss | 9 | |", "no app": "|  | {at} | foss | 3 | |"}


@pytest.mark.parametrize("skipped", sorted(SKIPPED_ROWS))
def test_the_reviews_move_goes_by_the_reviews_the_file_holds_not_by_every_row_that_names_an_address(skipped):
    from appkata_core import trustfile
    head = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
    mine = f"| Demo | {URL} | foss | 4 | 5 |\n"
    # a row the reader skips, at the new address, is no review there: the user's review moves
    text = head + mine + SKIPPED_ROWS[skipped].format(at=MOVED) + "\n"
    assert [r.url for r in trustfile.parse(text).rows] == [URL]
    after = trustfile.move_review(text, URL, MOVED)
    assert after == text.replace(mine, mine.replace(URL, MOVED)) and MOVED in [r.url for r in trustfile.parse(after).rows]
    # ...and one at the old address is no review to move: the file stays as it is, and nothing is said to have moved
    text = head + (f"| Demo | {MOVED}x | foss | 4 | 5 |\n" if skipped == "listed twice" else "") + SKIPPED_ROWS[skipped].format(at=URL) + "\n"
    assert URL not in [r.url for r in trustfile.parse(text).rows] and trustfile.move_review(text, URL, MOVED) is None


# ---------------------------------------------------------------- Add trust and Add source add what was previewed (R7.6.2, R7.2)
# CR1 #493: both dialogs kept the last preview while the address was edited, and their buttons handed over the
# field's text. Add trust showed one Trust's signers and added another's, or added nothing and closed as if it
# had; Add source added an address no preview had shown. How it slipped past: no harness loaded the two dialogs
# (#512), so nothing typed into one after a Check. The class is a confirmation that acts on what the field holds
# now, not on what was shown. So the dialogs are driven: Checked, edited, and their buttons pressed.
def dialog(ui, name):
    from PySide6.QtCore import QObject
    return ui.findChild(QObject, name)


def call(item, method, *args):
    from PySide6.QtCore import Q_ARG, QCoreApplication, QMetaObject, Qt
    assert QMetaObject.invokeMethod(item, method, Qt.ConnectionType.DirectConnection, *[Q_ARG("QVariant", a) for a in args]), method
    QCoreApplication.processEvents()


def shown(dlg):
    """The preview the dialog shows (its `p`), None with none."""
    p = dlg.property("p")
    p = p.toVariant() if hasattr(p, "toVariant") else p
    return p or None


def button(dlg, text):
    from test_sandbox_ui_surfaces import _items
    return next(o for o in _items(dlg) if o.metaObject().className().startswith("FButton") and o.property("text") == text)


def field_of(dlg):
    """The dialog's one address field."""
    from test_sandbox_ui_surfaces import _items
    (field,) = [o for o in _items(dlg) if o.metaObject().className().startswith("Field_QMLTYPE") and o.property("placeholder").startswith("https://")]
    return field


def typed(ui, dlg, text):
    """Type at the end of the dialog's address field, as the user does: each key an edit."""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import QObject
    field = field_of(dlg)
    box = next(o for o in field.findChildren(QObject) if "TextField" in o.metaObject().className())
    call(box, "forceActiveFocus")
    box.setProperty("cursorPosition", len(field.property("text")))
    for key in text:
        QTest.keyClick(ui, key)
    QCoreApplication.processEvents()
    return field


def a_preview(address, name="Mara's picks"):
    from appkata_core import sync
    return sync.Preview(address, name, "AppKata.md", "c0ffee1234", "2026-01-01", apps=3,
                        signers=[{"kind": "ssh", "fingerprint": "SHA256:" + name, "key": "ssh-ed25519 AAAA", "name": name, "email": "m@example.org"}])


def test_add_trust_adds_the_trust_it_checked_and_an_edit_ends_the_preview(ui, be, threads, monkeypatch):
    from appkata_core import sync
    from test_sandbox_ui_surfaces import _press, _seen
    one, two = "https://example.org/mara/picks.git", "https://example.org/noor/picks.git"
    monkeypatch.setattr(sync, "preview_trust", lambda http, address: a_preview(address, "Mara's picks" if address == one else "Noor's picks"))
    added, toasts = [], []
    monkeypatch.setattr(sync, "add_trust", lambda db, p: (added.append(p), db.x("INSERT INTO trusts(url, name) VALUES(?,?)", (p.url, p.name)).lastrowid)[1])
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    dlg = dialog(ui, "addTrust")
    trust = button(dlg, "Trust this signer")

    def check(address):
        call(dlg, "openWith", address)
        threads.pop().run()
        assert not threads and trust.property("enabledButton") is True
    # the dialog opens with no preview of an earlier one's
    be._previews["https://example.org/stale.git"] = a_preview("https://example.org/stale.git")
    check(one)
    assert set(be._previews) == {one} and "Mara's picks" in _seen(dlg)
    # an edit ends the preview: no signer of the address before it is shown, and nothing can be added
    field = typed(ui, dlg, "x")
    assert field.property("text") == one + "x" and shown(dlg) is None
    assert trust.property("enabledButton") is False and "Mara's picks" not in _seen(dlg)
    # Checked, then another Checked, then the field edited back by hand: the first one's preview is not what is added
    check(two)
    check(one)
    assert set(be._previews) == {one}
    assert shown(dlg)["url"] == one and "Mara's picks" in _seen(dlg)
    # ...and what Trust this signer adds is the address that was Checked, whatever the field holds by now
    field_of(dlg).setProperty("text", two)
    assert trust.property("enabledButton") is True
    _press(dlg, "Trust this signer")
    assert [p.url for p in added] == [one] and toasts == [] and dlg.property("visible") is False
    threads.clear()
    # an address no Check previewed is said, never passed over in silence
    be.addTrustScored("https://example.org/never/checked.git", 3)
    assert toasts == [("error", "Trust not added: address not checked (press Check)")] and len(added) == 1 and not threads


def test_add_source_adds_the_source_it_previewed_and_an_edit_ends_the_preview_at_once(ui, be, threads):
    from test_sandbox_ui_surfaces import _press, _seen
    one, other = "https://github.com/acme/widget", "https://github.com/acme/widget-fork"

    def previewed(address):
        return {"input": address, "ok": True, "url": address, "host": "github.com", "releasesPage": False, "forge": "GitHub", "name": "widget",
                "description": "Boxes", "releases": 2, "version": "1.2.0", "date": "2026-03-01T00:00:00Z", "asset": "widget-1.2.0-x86_64.AppImage",
                "assetSize": 5000000, "assetReason": "", "listedBy": [], "exists": False}
    dlg = dialog(ui, "addSource")
    add, install = button(dlg, "Add source"), button(dlg, "Add and install")
    call(dlg, "openWith", one, {})
    threads.clear()                                                # (the check the dialog starts: its answer is given below)
    be.sourcePreview.emit(previewed(one))
    assert add.property("enabledButton") is True and install.property("enabledButton") is True and "Releases found" in _seen(dlg)
    # an edit ends the preview at once: nothing can be added under the address before it while the next check waits
    field = typed(ui, dlg, "-fork")
    assert shown(dlg) is None and add.property("enabledButton") is False and install.property("enabledButton") is False
    assert "Releases found" not in _seen(dlg)
    # the answer for what the field holds now is this one's preview
    assert field.property("text") == other
    be.sourcePreview.emit(previewed(other))
    assert add.property("enabledButton") is True
    # ...and what Add source adds is what the preview showed, whatever the field holds by now
    field.setProperty("text", "https://github.com/someone/else")
    _press(dlg, "Add source")
    assert [s["url"] for s in be.db.all("SELECT url FROM sources") if "acme" in s["url"] or "someone" in s["url"]] == [other]
    assert dlg.property("visible") is False


# CR1 #494: R7.2's preview is "icon, name, latest version and the asset it would choose", and says when the app
# is foreign-installed. The dialog showed three lines of facts and neither: the slot sent a name the dialog never
# read, and nothing looked for an install made outside. How it slipped past: as #493, no harness loaded the
# dialog, and the slot's result was read by no test. The class is a requirement's list of what a screen shows,
# built in part. So each thing R7.2 lists is looked for in the dialog, from a real answer of the slot.
class AForge:
    """The Widget project, as a forge answers for it."""
    def __init__(self, releases=True):
        from appkata_core import forges
        self.assets = [forges.Asset("widget-1.2.0-x86_64.AppImage", "https://x/widget-1.2.0-x86_64.AppImage", size=5000000)]
        self.rels = [forges.Release(tag="v1.2.0", name="1.2", version="1.2.0", date="2026-03-01T00:00:00Z", prerelease=False, notes="",
                                    html_url="", assets=self.assets)] if releases else []

    def info(self):
        from appkata_core import forges
        return forges.RepoInfo(name="Widget", description="Boxes for your files", default_branch="main")

    def releases(self):
        return self.rels


def previewed_by(be, threads, monkeypatch, address, inventory):
    """What previewSource tells the dialog for this address, on a computer with these installs made outside."""
    from appkata_core import foreign, forges
    monkeypatch.setattr(forges, "detect", lambda http, host: "github")
    monkeypatch.setattr(forges, "forge_for", lambda http, repo, kind: AForge())
    monkeypatch.setattr(foreign, "inventory", lambda: inventory)
    got = []
    be.sourcePreview.connect(got.append)
    be.previewSource(address)
    threads.pop().run()
    be.sourcePreview.disconnect(got.append)
    (out,) = got
    return out


def test_the_add_source_preview_shows_the_apps_icon_name_and_description_and_an_install_made_outside(ui, be, threads, monkeypatch):
    import reqdocs
    from appkata_core import catalog
    from appkata_core.db import now
    from test_sandbox_ui_surfaces import _items, _seen
    address = "https://github.com/acme/widget"
    out = previewed_by(be, threads, monkeypatch, address, {"widget": ("Flatpak org.acme.Widget", "1.1.0"), "gadget": ("dpkg (gadget 1.0)", "1.0")})
    c1, c2 = catalog.colors(address)
    assert {k: out[k] for k in ("ok", "name", "description", "icon", "c1", "c2", "init", "foreign", "version", "asset")} == {
        "ok": True, "name": "Widget", "description": "Boxes for your files", "icon": "", "c1": c1, "c2": c2, "init": "W",
        "foreign": "Flatpak org.acme.Widget", "version": "1.2.0", "asset": "widget-1.2.0-x86_64.AppImage"}
    # the dialog shows each of them: R7.2's "icon, name, latest version and the asset it would choose", and the install made outside
    dlg = dialog(ui, "addSource")
    call(dlg, "openWith", address, {})
    threads.clear()
    be.sourcePreview.emit(out)
    seen = _seen(dlg)
    assert "Widget" in seen and "Boxes for your files" in seen and "Installed outside AppKata (Flatpak org.acme.Widget)" in seen
    assert any("latest 1.2.0" in t for t in seen) and any(t.startswith("widget-1.2.0-x86_64.AppImage") for t in seen)
    (card,) = [o for o in _items(dlg) if o.objectName() == "previewCard"]
    assert card.property("visible") is True
    said = " ".join(reqdocs.item("R7.2").split())
    assert "shows a preview: icon, name, latest version and the asset it would choose" in said and "If the app is foreign-installed (R4.5), the preview says so." in said
    # no install made outside: no such line; and one AppKata made itself is none
    out = previewed_by(be, threads, monkeypatch, address, {"gadget": ("dpkg (gadget 1.0)", "1.0"), "wi": ("Snap wi", "1")})
    assert out["foreign"] == ""
    be.sourcePreview.emit(out)
    assert not [t for t in _seen(dlg) if t.startswith("Installed outside")] and "Widget" in _seen(dlg)
    be.db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)", (address, "Widget", "1.0", "appimage", "{}", now()))
    assert previewed_by(be, threads, monkeypatch, address, {"widget": ("Flatpak org.acme.Widget", "1.1.0")})["foreign"] == ""
    be.db.x("DELETE FROM installs WHERE url=?", (address,))
    # an app a Trust lists is known already: its synced icon, and what the last scan found of it
    be.db.x("INSERT INTO apps(url, name, icon, releases) VALUES(?,?,?,?)", (address, "Widget", "cache/abc/icon.png", "[]"))
    tid = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    be.db.x("UPDATE trusts SET verified_commit='c0ffee' WHERE id=?", (tid,))
    be.db.x("INSERT INTO reviews(trust_id, url, app, trust, rating) VALUES(?,?,?,?,?)", (tid, address, "Widget", 4, 4))
    be.db.x("INSERT INTO foreign_installs(url, location, version, checked_at) VALUES(?,?,?,?)", (address, "rpm (widget 1.0)", "1.0", now()))
    be.reload()
    out = previewed_by(be, threads, monkeypatch, address, {})
    assert out["icon"].replace("\\", "/").endswith("cache/abc/icon.png") and out["foreign"] == "rpm (widget 1.0)" and out["listedBy"] == ["Alice"]
    # a failure of the scan takes nothing from the preview
    from appkata_core import foreign
    be.db.x("DELETE FROM foreign_installs")
    monkeypatch.setattr(foreign, "inventory", lambda: 1 / 0)
    be.previewSource(address)
    got = []
    be.sourcePreview.connect(got.append)
    threads.pop().run()
    assert got[0]["ok"] is True and got[0]["foreign"] == ""
