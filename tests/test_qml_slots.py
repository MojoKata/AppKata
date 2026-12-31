"""Every Backend slot that takes an object or array from QML, called from QML.

With PySide 6.9 (the venv and the AppImage build) a JS object or array reaches a "QVariant" slot
as a QJSValue, which dict()/list() can't iterate: the install dialog's Save raised TypeError inside
installWith and did nothing (found by tests/test_dialog_contract.py). The same shape existed in
six more slots. Each is called here the way QML calls it -- a QML expression evaluated in an
engine with the real Backend -- and the Python side must see plain data.
"""

import json
import os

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


def kept_by(be, url):
    """Everything the database keeps by this URL, by table."""
    from appkata_core import sync
    return {t: be.db.all(f"SELECT * FROM {t} WHERE url=?", (url,)) for t in ("sources", "apps") + sync.KEPT_BY_URL
            if be.db.one(f"SELECT 1 FROM {t} WHERE url=?", (url,))}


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
    assert be._moved_to(be.db.one("SELECT * FROM apps WHERE url=?", (APPKATA_REPO,))) == MOVED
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
