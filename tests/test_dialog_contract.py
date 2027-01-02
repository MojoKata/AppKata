"""The Sandbox and Install dialogs, driven offscreen against a real Backend: the QML-to-backend
contract (R17.3, R17.11).

The backend tests call setSandbox/installWith with hand-written arguments; the dialogs compose
those arguments in QML (template vs custom, "customized", "widened", "touched"), and three review
findings sat exactly there (round two R1, round four R4-1 and R4-3). Here the real QML is loaded
in a window with the real Backend as `backend`, each state the backend can put a dialog in is
opened, the dialog is driven through the same signals a click sends, and the result is read back
from the backend: nothing raises, nothing is refused, and what the backend then reports is what
the dialog showed.
"""

import json
import os
import re
import time

import pytest

pytest.importorskip("PySide6")

from PySide6 import QtQuick                                 # noqa: E402,F401  (rootObjects() as a QQuickWindow, for runs_past)

from appkata_core import sandbox as sb                      # noqa: E402
from appkata_core import trustfile                          # noqa: E402
from test_sandbox_backend import URL, _installed, _review, _review_lines, _tarball_install, be   # noqa: E402,F401

HARNESS = os.path.join(os.path.dirname(__file__), "qml", "DialogHarness.qml")


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ui(qapp, be):
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        ctx.setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(HARNESS))
    assert engine.rootObjects(), "the dialog harness did not load"
    root = engine.rootObjects()[0]
    yield root
    from PySide6.QtCore import QCoreApplication, QEvent
    root.deleteLater()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def _call(obj, name, *args):
    from PySide6.QtCore import Q_ARG, QMetaObject, Qt
    return QMetaObject.invokeMethod(obj, name, Qt.ConnectionType.DirectConnection, *[Q_ARG("QVariant", a) for a in args])


def _dialog(ui, which):
    from PySide6.QtCore import QObject
    return ui.findChild(QObject, which)


def _prop(obj, name):
    """A QML property as plain Python (a JS object comes back as a QJSValue)."""
    v = obj.property(name)
    return v.toVariant() if hasattr(v, "toVariant") else v


def _press(dlg, name):
    from PySide6.QtCore import QObject
    btn = dlg.findChild(QObject, name)
    assert btn is not None, name
    btn.clicked.emit()


def _pick(dlg, select, key):
    from PySide6.QtCore import QObject
    sel = dlg.findChild(QObject, select)
    assert sel is not None, select
    sel.picked.emit(key)


def _second_review(be, template):
    be.db.x("INSERT OR IGNORE INTO trusts(url, name, enabled, score) VALUES(?,?,1,2)", ("https://example.org/trust2", "Bob"))
    parsed, _ = trustfile.parse_section("Demo", f"## Demo::Settings\n\n- Trust: 4\n- Sandbox (linux): {template}\n")
    tid = be.db.one("SELECT id FROM trusts WHERE name='Bob'")["id"]
    be.db.x("INSERT OR REPLACE INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, URL, "Demo", json.dumps(parsed["opts"])))


# every state the backend can open the Sandbox dialog in: (how it comes about, the template shown)
STATES = {
    "unreviewed default": (lambda be: None, "strict"),
    "one review": (lambda be: _review(be, "online-app"), "online-app"),
    "two reviews, merged": (lambda be: (_review(be, "online-app"), _second_review(be, "offline-editor")), "custom"),
    "pinned from merged reviews": (lambda be: (_review(be, "online-app"), _second_review(be, "offline-editor"), _installed(be),
                                               be._pin_sandbox(URL, be._resolved_sandbox(URL, kind="appimage"))), "custom"),
    "user's template": (lambda be: be.setSandbox(URL, {"template": "media-player", "overrides": {}}), "media-player"),
    "user's custom set": (lambda be: be.setSandbox(URL, {"custom": sb.to_json(sb.apply_overrides(sb.resolve_template("standard"), {"network": False}))}), "custom"),
    "off": (lambda be: be.setSandbox(URL, {"template": "off"}), "off"),
}


@pytest.mark.parametrize("state", list(STATES))
def test_saving_the_sandbox_dialog_untouched_keeps_what_it_showed(ui, be, state, monkeypatch):
    # Round four, R4-1: a Save with nothing changed must store exactly what the dialog displayed,
    # whatever the backend called the template ("custom" included), and never be refused.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    setup, template = STATES[state]
    setup(be)
    toasts = []
    be._toast.connect(lambda kind, text: toasts.append((kind, text)))
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    assert _prop(dlg, "tpl") == template, state
    shown = sb.summary(_prop(dlg, "gs"), template=template) if template != "off" else ["No sandbox"]
    _press(dlg, "save")
    info = be.sandboxInfo(URL)                                   # must not raise
    assert not [t for t in toasts if t[0] == "error"], toasts
    assert info["source"] == "user" and [c[0] for c in info["chips"]] == shown, state
    assert not sb.config_error(be._user_sandbox_config(URL))


@pytest.mark.parametrize("key", list(sb.TEMPLATE_ORDER) + ["off"])
def test_picking_a_template_in_the_sandbox_dialog_applies_that_template(ui, be, key, monkeypatch):
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    _review(be, "online-app")
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    _pick(dlg, "templateSelect", key)
    assert _prop(dlg, "tpl") == key and not _prop(dlg, "customized")
    _press(dlg, "save")
    info = be.sandboxInfo(URL)
    assert info["source"] == "user" and info["template"] == key
    want = sb.summary(sb.resolve_template(key), template=key) if key != "off" else ["No sandbox"]
    assert [c[0] for c in info["chips"]] == want


def _hint(dlg, label):
    """What the dialog says under one of its switches."""
    from PySide6.QtCore import QObject
    return next(o.property("hint") for o in dlg.findChildren(QObject) if o.property("label") == label)


def test_a_named_media_player_keeps_its_name_through_the_sandbox_dialog(ui, be, monkeypatch):
    # CR1.5-36: the MPRIS name a review gives an app is part of its grant set, and the dialog has no
    # control for it: it rides in the working set. A Save that dropped it would hand the app every
    # player's name again under the same chips, which is all the untouched-Save test above compares.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    name = "org.mpris.MediaPlayer2.demo"
    _review_lines(be, f"- Sandbox (linux): media-player\n- Sandbox MPRIS name (linux): {name}\n")
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    assert _prop(dlg, "tpl") == "media-player" and _prop(dlg, "gs")["mpris_name"] == name
    assert _hint(dlg, "Media keys") == f"Play/pause and track info on the keyboard and lock screen (MPRIS), under its own player name alone: {name}."
    _call(dlg, "toggleIn", "caps", "mpris", False)               # Media keys off and on again: still its own name
    _call(dlg, "toggleIn", "caps", "mpris", True)
    _call(dlg, "setField", "network", True)                      # and another change beside it
    _press(dlg, "save")
    assert be._user_sandbox_config(URL) == {"template": "media-player", "overrides": {"network": True, "mpris_name": name}}
    args = sb.proxy_args(be._resolved_sandbox(URL)["grants"], "demo")
    assert f"--own={name}" in args and "--own=org.mpris.MediaPlayer2.*" not in args
    _call(dlg, "openFor", URL)                                   # reopened: the same
    assert _prop(dlg, "gs")["mpris_name"] == name
    # the bare template is the user's own set, with no name: the hint says what that reaches, and
    # the dialog offers the reviewer's narrower one, "Use theirs" (the review of PR #694, P1-1: it
    # never showed); the badge stays down, as this was chosen knowing it (R17.11)
    _pick(dlg, "templateSelect", "media-player")
    assert not _prop(dlg, "gs").get("mpris_name")
    assert _hint(dlg, "Media keys") == ("Play/pause and track info on the keyboard and lock screen (MPRIS). It has no player name of its own here "
                                        "(a review gives one), so it may take any, and can reach every other media player that is running.")
    _press(dlg, "save")
    info = be.sandboxInfo(URL)
    assert "--own=org.mpris.MediaPlayer2.*" in sb.proxy_args(be._resolved_sandbox(URL)["grants"], "demo")
    assert f"removing media-player names other than {name}" in info["reviewBadgeText"], info
    assert info["hasSuggestion"] is True and info["reviewBadge"] is False, info
    _call(dlg, "openFor", URL)
    assert _prop(dlg, "info")["hasSuggestion"] is True


def test_the_network_hint_says_what_an_app_without_the_network_can_still_send_out(ui, be, monkeypatch):
    # CR1.5-29: "No network" is an app with no network of its own, not an app that can send nothing
    # out. At Standard the OpenURI portal is open to every app on the bus (R17.5), so an app without
    # the grant can have the desktop open https://elsewhere.example/?d=<what it knows>, and the
    # user's browser fetches it. The design keeps that road (R17.6.3); what was missing is the
    # sentence, which the Network switch now carries, as R17.17 does. A Strict app has no bus and so
    # no such road, and its hint stops where it did. How it slipped past: the hints' evidence table
    # holds each hint to the facts it states, and nothing asks what a switch leaves unsaid.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    _review(be, "offline-editor")
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    assert _prop(dlg, "gs")["level"] == "standard" and not _prop(dlg, "gs")["network"]
    reach = "Let it reach the internet and the local network."
    still = reach + " Without it the app can still ask the desktop to open a link, which may carry what the app knows."
    assert _hint(dlg, "Network") == still
    # the road the hint tells of is the one the filter leaves this app: were OpenURI ever to get a
    # switch of its own, the sentence would be that switch's to say
    grants = be._resolved_sandbox(URL)["grants"]
    assert not grants["network"] and sb._portal_call("OpenURI") in sb.proxy_args(grants, "demo")
    _call(dlg, "setField", "network", True)                      # on, it says what off would still leave
    assert _hint(dlg, "Network") == still
    _pick(dlg, "templateSelect", "strict")                       # no bus: nothing to ask, nothing to say
    assert _prop(dlg, "gs")["level"] == "strict" and _hint(dlg, "Network") == reach
    assert "xdg-dbus-proxy" not in sb.build_launcher("demo", "Demo", "/apps/demo/1", "bin/demo", sb.resolve_template("strict"))


# What the screens add where a launch here starts an app without Password service (R17.5.1), word for
# word: the dialog's hint and App Detail (test_sandbox_ui_surfaces)
PASSWORD_SERVICE = "Offer the secret service (org.freedesktop.secrets) to other apps, e.g. KeePassXC. The app then holds every other app's saved passwords."
NOT_OFFERED = {
    "owned": "Not offered here: another program, or a running copy of this app, already provides saved passwords on this computer, so the "
             "app starts without Password service, which would reach that program and every password it holds.",
    "activatable": "Not offered here: another program that provides saved passwords is installed (such as gnome-keyring) and starts when "
                   "an app asks for it, so the app starts without Password service, which could start that program and reach every "
                   "password it holds.",
    "free": "",
}


def password_bus(tmp_path, monkeypatch, state):
    """This session's bus, as a stand-in gdbus first on the launcher's PATH (sandbox.host_path, which
    AppKata's ask runs with, whatever its own PATH) answers for org.freedesktop.secrets, in
    gdbus's own shapes (test_sandbox's _ANSWERS): "owned" by another program, "activatable" (the bus
    can start one), or "free"; or "hung", a bus that takes the ask and never answers (a stopped or
    wedged dbus-daemon), which the ask's `timeout 5` ends. Returns the file that holds what it was asked."""
    from test_sandbox import _ANSWERS
    import shlex
    fake, asked = tmp_path / "bus-answers", tmp_path / "bus-asked"
    fake.mkdir()
    owner, names = _ANSWERS["gdbus"]
    (fake / "gdbus").write_text(f'#!/bin/sh\necho "$*" >> {shlex.quote(str(asked))}\n' + ("exec sleep 30\n" if state == "hung" else
                                f'case "$*" in *NameHasOwner*) echo {shlex.quote(owner(state == "owned"))} ;; '
                                f'*) echo {shlex.quote(names(["org.freedesktop.secrets"] if state == "activatable" else []))} ;; esac\n'))
    (fake / "gdbus").chmod(0o755)
    from appkata_core import sandbox
    monkeypatch.setattr(sandbox, "HOST_PATH", f"{fake}{os.pathsep}{sandbox.HOST_PATH}")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/bus")
    return asked


def running(done, seconds):
    """Run the event loop, as the window does, until done() holds or `seconds` have passed. Returns
    whether it held, and the longest the GUI thread went between two turns of a 20 ms timer: how long
    the window went without repainting or taking input."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop, last, gaps = QEventLoop(), [time.monotonic()], [0.0]

    def turn():
        now = time.monotonic()
        gaps.append(now - last[0])
        last[0] = now
        if done():
            loop.quit()
    timer = QTimer()
    timer.timeout.connect(turn)
    timer.start(20)
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
    timer.stop()
    return bool(done()), max(gaps)


def answered(be) -> bool:
    """Whether the latest opening's ask of the bus has its answer on the screens (Backend.askPasswordService)."""
    return be._provide_answered == be._provide_opening


def _open(dlg, be, url):
    """Open the Sandbox dialog on `url`, and run the window until the bus's answer is on it: the
    dialog asks on a worker (PR #694's review, P8-1)."""
    _call(dlg, "openFor", url)
    assert running(lambda: answered(be), 15)[0], "the bus's answer never came"


def runs_past(window, start: str) -> list[str] | None:
    """What layout.py finds drawn outside its box among the texts that begin with `start`, once the
    layout has settled (two frames that agree: test_layout's _faults), or None where no such text is
    in view, so the check can't pass on a text scrolled away. The tour never shows these texts (it
    shows a working system), so this is their layout check."""
    from PySide6.QtCore import QCoreApplication
    from appkata import layout
    last = "unsettled"
    for _ in range(20):
        QCoreApplication.processEvents()
        window.grabWindow()
        shown = [t for t in layout._texts(window.contentItem()) if str(t.property("text")).startswith(start)
                 and not layout._shown(t, layout._drawn(t), layout._box(t)[2]).isEmpty()]
        now = [f["line"] for f in layout.faults(window) if f["text"].startswith(start)] if shown else None
        if now == last:
            return now
        last = now
    return last


@pytest.mark.parametrize("state", list(NOT_OFFERED))
def test_the_password_service_hint_says_where_a_launch_here_goes_without_it(ui, be, monkeypatch, tmp_path, state):
    # PR #694's review, P3-1 (the owner's decision of 2026-11-25): the launcher starts an app without
    # Password service where another program holds org.freedesktop.secrets or the bus can start one,
    # gnome-keyring's case wherever it is installed, running or not, and the switch's hint said only
    # what it gives. Now the dialog asks this session's bus when it opens, as the launcher asks it
    # (test_sandbox's harness holds the two to one rule), and the hint says why, on or off.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    asked = password_bus(tmp_path, monkeypatch, state)
    be.setSandbox(URL, {"custom": sb.to_json(sb.apply_overrides(sb.resolve_template("standard"), {"caps": ["secrets-provide"]}))})
    dlg = _dialog(ui, "sandbox")
    _open(dlg, be, URL)
    want = PASSWORD_SERVICE + (" " + NOT_OFFERED[state] if NOT_OFFERED[state] else "")
    assert "secrets-provide" in _prop(dlg, "gs")["caps"] and _hint(dlg, "Password service") == want
    assert f"--address unix:path={tmp_path}/bus" in asked.read_text() and "NameHasOwner org.freedesktop.secrets" in asked.read_text()
    _call(dlg, "scrollTo", "advanced")                            # Customize open, and once its groups are
    runs_past(ui, PASSWORD_SERVICE[:40])                          # laid out, scrolled to the services
    _call(dlg, "scrollTo", "advanced")
    assert runs_past(ui, PASSWORD_SERVICE[:40]) == []
    _call(dlg, "toggleIn", "caps", "secrets-provide", False)     # off, it says so too: before it is switched on
    assert _hint(dlg, "Password service") == want
    be.setSandbox(URL, {"template": "standard", "overrides": {}})  # an app without it is told before it asks for it
    _open(dlg, be, URL)
    assert "secrets-provide" not in _prop(dlg, "gs")["caps"] and _hint(dlg, "Password service") == want
    (tmp_path / "later").mkdir()                                  # and the bus is asked anew at each opening
    later = password_bus(tmp_path / "later", monkeypatch, "free")
    _open(dlg, be, URL)
    assert _hint(dlg, "Password service") == PASSWORD_SERVICE and later.exists()
    later.unlink()                                                # the tour shows a working system's, through
    be.demoSandbox("ok")                                          # its support status, not the machine's running it
    _open(dlg, be, URL)
    assert _hint(dlg, "Password service") == PASSWORD_SERVICE and be.passwordServiceNote == "" and not later.exists()


def test_the_password_service_ask_never_holds_the_window(ui, be, monkeypatch, tmp_path):
    # PR #694's review, P8-1: the dialog asked the bus on the GUI thread as it opened, so a session bus
    # that takes the connection and never answers (a stopped or wedged dbus-daemon) held the window,
    # unpainted and deaf to input, for the ask's five seconds at every opening, for every app. Now it
    # asks on a worker: the dialog opens at once, and the hint takes its words when the answer comes.
    # The words are the latest opening's: an earlier opening's answer, come late, is dropped.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    be.setSandbox(URL, {"custom": sb.to_json(sb.apply_overrides(sb.resolve_template("standard"), {"caps": ["secrets-provide"]}))})
    answers = []

    def ask(withheld=sb.password_service_withheld):
        why = withheld()
        answers.append(why)
        return why
    monkeypatch.setattr(sb, "password_service_withheld", ask)
    hung = password_bus(tmp_path, monkeypatch, "hung")
    dlg = _dialog(ui, "sandbox")
    began = time.monotonic()
    _call(dlg, "openFor", URL)
    assert time.monotonic() - began < 1 and _prop(dlg, "visible")                      # open at once,
    assert _hint(dlg, "Password service") == PASSWORD_SERVICE and not answered(be)      # with no words yet
    assert running(lambda: hung.exists(), 5)[0]                                         # the bus is being asked
    (tmp_path / "owned").mkdir()                                  # opened again while that ask waits,
    owned = password_bus(tmp_path / "owned", monkeypatch, "owned")  # on a bus that answers
    _call(dlg, "openFor", URL)
    want = PASSWORD_SERVICE + " " + NOT_OFFERED["owned"]
    came, gap = running(lambda: _hint(dlg, "Password service") == want, 15)
    assert came and owned.exists() and answers == ["held"], answers                     # its words, with its answer
    came, longest = running(lambda: len(answers) == 2, 15)        # the first ask ends with its five seconds,
    assert came and answers == ["held", "ask"], answers
    running(lambda: False, 0.3)
    assert _hint(dlg, "Password service") == want and answered(be)  # and its late answer is dropped
    assert max(gap, longest) < 1, (gap, longest)                  # the window turned all the while
    be.demoSandbox("ok")                                          # the tour shows a working system's, not
    assert _hint(dlg, "Password service") == PASSWORD_SERVICE     # what this machine's bus said before it


def test_customizing_in_the_sandbox_dialog_round_trips_and_strict_widens(ui, be, monkeypatch):
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    _review(be, "online-app")
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    _call(dlg, "setField", "network", False)                     # what the Network toggle does
    assert _prop(dlg, "customized") and _prop(dlg, "tpl") == "online-app"
    _press(dlg, "save")
    info = be.sandboxInfo(URL)
    # saved as its template plus the change, so it keeps the name (review 2, F10: it became "Custom")
    assert info["source"] == "user" and info["template"] == "online-app" and info["customized"] and info["network"] is False
    assert be._user_sandbox_config(URL) == {"template": "online-app", "overrides": {"network": False}}
    assert "No network" in [c[0] for c in info["chips"]] and "Sound · can also record" in [c[0] for c in info["chips"]]

    _call(dlg, "openFor", URL)                                   # reopened: the template, customized
    assert _prop(dlg, "tpl") == "online-app" and _prop(dlg, "customized")
    _pick(dlg, "templateSelect", "strict")
    _call(dlg, "setField", "folders", {"~/Projects": "rw"})      # a folder added at Strict (R17.2, R3-2)
    assert _prop(dlg, "widened") and _prop(dlg, "tpl") == "standard" and _prop(dlg, "gs")["level"] == "standard"
    # described by what it is, not Standard's blurb ("Network and notifications"; review 2's nit)
    blurb = dlg.findChild(__import__("PySide6.QtCore", fromlist=["QObject"]).QObject, "blurb").property("text")
    assert blurb == "Standard, without the network and notifications, with ~/Projects (read-write).", blurb
    _press(dlg, "save")
    info = be.sandboxInfo(URL)
    assert info["level"] == "standard" and info["folders"] == [{"path": "~/Projects", "mode": "rw"}]


def test_use_theirs_in_the_sandbox_dialog_adopts_the_suggestion(ui, be, monkeypatch):
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": "1.0"})
    _review(be, "offline-editor")
    _installed(be)
    be._pin_sandbox(URL, be._resolved_sandbox(URL, kind="appimage"))
    _review(be, "online-app")                                    # the suggestion changed
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    assert _prop(dlg, "info")["hasSuggestion"] and be.sandboxInfo(URL)["reviewBadge"]
    _press(dlg, "useTheirs")
    info = be.sandboxInfo(URL)
    assert info["network"] is True and not info["reviewBadge"] and not info["hasSuggestion"]


def _plan(be):
    """What Backend.planFor gives the install dialog, for a portable AppImage with its sandbox card."""
    info = be.sandboxInfo(URL)
    return {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": [],
            "cards": [{"channel": "release", "category": "portable", "kind": "appimage", "label": "AppImage"}],
            "portable": {"appMenu": True, "commandLink": True, "stableName": True},
            "sandbox": {"applicable": True, "source": info["source"], "template": info["template"], "level": info["level"],
                        "chips": info["chips"], "grants": info["grants"], "templates": info["templates"],
                        "recommendedBy": info["reviewBy"], "support": info["support"], "extractMb": 0,
                        "suggestsOff": info["suggestsOff"], "freshWarning": info["freshWarning"], "notYet": info.get("notYet", ""),
                        "byKind": {k: {key: (r := be._resolved_sandbox(URL, kind="appimage", is_cli=k == "cli"))[key] if key != "level"
                                       else sb.level_of(r["grants"]) for key in ("template", "source", "level")}
                                   | {"chips": sb.summary_chips(be._resolved_sandbox(URL, kind="appimage", is_cli=k == "cli")["grants"]),
                                      "grants": be._resolved_sandbox(URL, kind="appimage", is_cli=k == "cli")["grants"]}
                                   for k in ("gui", "cli")}},
            "kind": {"detected": "", "choice": be._install_settings(URL).get("cliKind") or ""}}


def test_the_install_dialog_sends_a_sandbox_only_when_the_card_was_touched(ui, be, tmp_path, monkeypatch):
    # Round two R1 / round four R4-3: an untouched card sends no sandbox key (so nothing of the
    # user's is overwritten); a touched one is saved and, on an installed app, applied at once.
    _review(be, "online-app")
    _tarball_install(be, tmp_path)
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append((a, k)))
    be._regenerate_launcher(URL)
    rec = json.loads(be.db.one("SELECT record FROM installs WHERE url=?", (URL,))["record"])
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", _plan(be), True)                      # "Install options…" on the installed app
    assert _prop(dlg, "sandboxTpl") == "online-app" and not _prop(dlg, "sandboxTouched")
    _press(dlg, "save")
    assert installs == [] and "sandbox" not in be._install_settings(URL)
    assert "--share-net" in open(rec["launcher"]).read()

    _call(dlg, "openWith", _plan(be), True)
    _pick(dlg, "sandboxSelect", "strict")
    assert _prop(dlg, "sandboxTouched")
    _press(dlg, "save")
    assert installs == []
    assert be._install_settings(URL)["sandbox"] == {"template": "strict", "overrides": {}}
    assert be.sandboxInfo(URL)["level"] == "strict" and "--share-net" not in open(rec["launcher"]).read()


def test_the_install_dialogs_choice_goes_into_the_install(ui, be, monkeypatch):
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    _review(be, "online-app")
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", _plan(be), False)                     # a first install
    _pick(dlg, "sandboxSelect", "messenger")
    _press(dlg, "save")
    assert len(installs) == 1 and installs[0][2]["sandbox"] == {"template": "messenger", "overrides": {}}
    assert be._install_settings(URL)["sandbox"]["template"] == "messenger"
    assert be.sandboxInfo(URL)["reviewBadge"] is False           # chosen knowing the suggestion (R2)


# How it slipped past (pass 2 of #1096's review, P2-1): the backend's tests answered for the dialog with a value
# it never sends (the card's own category), and no test here pressed Save on a card the dialog asks about. So the
# two sides each passed against a contract the other didn't keep. Here the real dialog's answer goes into the
# real installWith, for each answer to "portable or installer?", and what is kept with the app is read.
@pytest.mark.parametrize("exe_as", ["portable", "installer"])
def test_the_install_dialog_says_which_exe_it_asked_about_and_that_answer_is_kept(ui, be, monkeypatch, exe_as):
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    card = {"channel": "release", "name": "tool-1.0.exe", "kind": "exe", "exeKind": "unknown", "category": "unknown", "label": ".exe",
            "size": 1, "scopes": ["me", "everyone"], "admin": False, "manager": ""}
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": ["exe"],
                            "cards": [card], "portable": {"appMenu": True, "commandLink": True, "stableName": True},
                            "sandbox": {"applicable": False}}, False)
    dlg.setProperty("exeAs", exe_as)
    _press(dlg, "save")
    assert len(installs) == 1
    sent = installs[0][2]
    assert (sent["exeKind"], sent["asked"], sent["category"]) == (exe_as, True, "portable" if exe_as == "portable" else "system")
    assert be._install_settings(URL)["exeKind"] == exe_as               # the user's own answer, kept with the app (R4.9.3)
    assert be._said_what_the_exe_is(sent)
    # ...and a card AppKata classified itself sends its kind back as no answer of the user's: it isn't kept
    _call(dlg, "openWith", {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": [],
                            "cards": [{**card, "name": "tool-1.0-setup.exe", "exeKind": "inno", "category": "system"}],
                            "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False}}, False)
    _press(dlg, "save")
    sent = installs[1][2]
    assert (sent["exeKind"], sent["asked"]) == ("inno", False) and "exeKind" not in be._install_settings(URL)
    # ...while a card that shows the answer the user gave before (the plan's `answered`) sends it back as theirs, so a
    # Save with nothing changed keeps it (pass 3 of #1096's review, P3-19)
    _call(dlg, "openWith", {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": [],
                            "cards": [{**card, "exeKind": "installer", "category": "system", "answered": True}],
                            "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False}}, False)
    _press(dlg, "save")
    sent = installs[2][2]
    assert (sent["exeKind"], sent["asked"]) == ("installer", True) and be._install_settings(URL)["exeKind"] == "installer"


# #1107's review, P4-29 (the walk thru's decision 61). How it slipped past: the answer to "This file is" was tested
# by #1096 in a dialog with no picker, and the picker by #1107 with no .exe that is asked about; the merge kept the
# answer through a pick only by where it put one line (the reset in openWith, not in show), which no test walked.
def test_an_answer_to_this_file_is_stays_through_a_pick_of_a_trust_and_goes_with_the_opening(ui, be, monkeypatch):
    """An unclassified `tool-1.0.exe`, "A portable program" clicked, then another Trust picked in "Settings
    recommended by", whose plan orders the cards otherwise: the answer is still the card's, found by the file's
    name, and Install sends it as the user's own. A new opening starts with no answer."""
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    exe = {"channel": "release", "name": "tool-1.0.exe", "kind": "exe", "exeKind": "unknown", "category": "unknown", "label": ".exe", "size": 1,
           "scopes": [], "admin": False, "manager": "its installer", "scopesAs": {"portable": ["me", "everyone"], "installer": []}}
    archive = {"channel": "release", "name": "tool-1.0-win-x64.zip", "kind": "zip", "category": "portable", "label": ".zip", "size": 1,
               "scopes": ["me", "everyone"]}

    def plan(cards, chosen, reviewer):
        return {"url": URL, "name": "Demo", "version": "1.0", "chosen": chosen, "ask": True, "reasons": ["exe"], "cards": cards,
                "reviewer": reviewer, "reviewerKept": None, "reviewers": [{"id": 1, "label": "Alice"}, {"id": 2, "label": "Bob"}],
                "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False},
                "windows": {"scope": "me", "motw": True, "folderMe": "C:\\Users\\me\\Programs", "folderEveryone": "C:\\Program Files"}}
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan([exe, archive], 0, 1), False)
    assert _prop(dlg, "asksExe") and _prop(dlg, "exeAs") == ""
    _call(dlg, "pickExe", "portable")
    assert _prop(dlg, "exeAs") == "portable"
    _call(dlg, "pickPlanned", plan([archive, exe], 1, 2))               # Bob's plan arrives: the archive first, the .exe chosen
    assert _prop(dlg, "plan")["reviewer"] == 2 and _prop(dlg, "picked") and _prop(dlg, "cur")["name"] == "tool-1.0.exe"
    assert _prop(dlg, "exeAs") == "portable" and _prop(dlg, "portableChoice")
    dlg.setProperty("sel", 0)                                           # a look at the other card and back
    dlg.setProperty("sel", 1)
    assert _prop(dlg, "exeAs") == "portable"
    _press(dlg, "save")
    sent = installs[-1][2]
    assert (sent["file"], sent["exeKind"], sent["asked"], sent["category"], sent["optionsFrom"]) == ("tool-1.0.exe", "portable", True, "portable", 2)
    _call(dlg, "openWith", plan([exe, archive], 0, 1), False)           # a new opening: asked again, nothing answered
    assert _prop(dlg, "exeAs") == "" and _prop(dlg, "asksExe")
    dlg.close()


# Pass 4 of #1096's review, P4-2. How it slipped past: P3-19's test opened an answered card and pressed Save, which
# proves the answer is kept, and asked nothing of the row that is the only place an answer can be given: with the
# kept answer on the card the row was hidden, so the answer could never change. The class: a kept choice shown
# with no way to make it again. The harness: the row itself, on an answered card, with the other answer picked.
@pytest.mark.parametrize("kept, other", [("installer", "portable"), ("portable", "installer")])
def test_the_install_dialog_asks_again_what_an_answered_exe_is_and_the_answer_can_change(ui, be, monkeypatch, kept, other):
    from PySide6.QtCore import QObject
    from test_sandbox_ui_surfaces import _items
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": "1.0"})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    category = {"installer": "system", "portable": "portable"}
    card = {"channel": "release", "name": "tool-1.0.exe", "kind": "exe", "exeKind": kept, "category": category[kept], "label": ".exe",
            "size": 1, "scopes": ["me", "everyone"] if kept == "portable" else [], "admin": False, "manager": "its installer",
            "answered": True, "scopesAs": {"portable": ["me", "everyone"], "installer": []}}
    classified = {**card, "name": "tool-1.0-setup.exe", "exeKind": "inno", "category": "system", "scopes": ["me", "everyone"]}
    del classified["answered"], classified["scopesAs"]
    plan = {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": False, "reasons": [], "cards": [card, classified],
            "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False},
            "windows": {"scope": "me", "motw": True, "folderMe": "C:\\Users\\me\\Programs", "folderEveryone": "C:\\Program Files"}}
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, True)                           # Install options of an installed app
    row, save = dlg.findChild(QObject, "exeQuestion"), dlg.findChild(QObject, "save")
    pill = lambda: next(o for o in _items(dlg) if o.objectName() == "categoryPillOfTheChosen").property("text")
    # the question is there with the kept answer chosen, and the card says what that answer makes of it
    assert row.property("visible") is True and _prop(dlg, "exeAs") == kept and _prop(dlg, "curCategory") == category[kept]
    assert _prop(dlg, "portableChoice") == (kept == "portable") and _prop(dlg, "scopes") == card["scopesAs"][kept]
    assert save.property("enabledButton") is True and pill() == ("Portable" if kept == "portable" else "System package")
    # the other answer, picked in the row: the card, what it can be installed for and the options follow it
    assert {"exeAnswer-portable", "exeAnswer-installer"} <= {o.objectName() for o in _items(dlg)}
    _call(dlg, "pickExe", other)                                 # what a click on the row's other answer does
    assert _prop(dlg, "exeAs") == other and _prop(dlg, "curCategory") == category[other]
    assert _prop(dlg, "portableChoice") == (other == "portable") and _prop(dlg, "scopes") == card["scopesAs"][other]
    assert pill() == ("Portable" if other == "portable" else "System package")
    # a look at the other card and back keeps what was picked; that card, which was worked out, is asked nothing
    dlg.setProperty("sel", 1)
    assert row.property("visible") is False and _prop(dlg, "curCategory") == "system" and _prop(dlg, "scopes") == ["me", "everyone"]
    dlg.setProperty("sel", 0)
    assert row.property("visible") is True and _prop(dlg, "exeAs") == other
    _press(dlg, "save")
    sent = installs[0][2] if installs else None
    kept_now = be._install_settings(URL)
    assert kept_now["exeKind"] == other and kept_now["file"] == "tool-1.0.exe"       # the answer picked is the one kept (R4.9.3)
    assert sent is None or (sent["exeKind"], sent["asked"], sent["category"]) == (other, True, category[other])
    # the dialog opened again starts at the answer a card has, never at the last opening's pick
    _call(dlg, "openWith", plan, True)
    assert _prop(dlg, "exeAs") == kept and row.property("visible") is True
    # Pass 5 of #1096's review, P5-4. How it slipped past: the harness above picked an answer and saved, and never
    # clicked a scope on the way: `scope` outlives the answer it was clicked under. The class: a value kept from a
    # choice that is no longer offered. Here Everyone is clicked under "A portable program", and the answer goes
    # back to "An installer", which can be asked for no scope: what is sent and said is the installed copy's.
    del installs[:]
    _call(dlg, "pickExe", "portable")
    dlg.setProperty("scope", "everyone")                         # what a click on Everyone does
    assert _prop(dlg, "scopes") == ["me", "everyone"] and _prop(dlg, "scopeAsked") == "everyone"
    _call(dlg, "pickExe", "installer")
    assert _prop(dlg, "scopes") == [] and _prop(dlg, "scope") == "everyone" and _prop(dlg, "scopeAsked") == "me"
    assert "reinstalls" not in next(o for o in _items(dlg) if o.objectName() == "footerSays").property("text")
    _press(dlg, "save")
    # what is sent is the installed copy's scope (the plan's), never the click under the other answer: with a record
    # that says "me", as the plan does, `installWith` then has no other scope to reinstall for
    assert [(a[2]["exeKind"], a[2].get("scope")) for a in installs] in ([], [("installer", "me")]), installs
    assert be._install_settings(URL)["exeKind"] == "installer"
    import reqdocs
    assert "You can change this later from the app's ⋯ menu" in " ".join(reqdocs.item("R4.9.2").split())


@pytest.mark.parametrize("picked", [0, 1, 2], ids=["the-portable-exe", "the-msi", "the-installer-exe"])
def test_the_install_dialog_sends_the_file_of_the_card_that_is_chosen(ui, be, monkeypatch, picked):
    # CR1 #792: the dialog sent the card's kind, and a release's portable .exe and its installer
    # .exe are two cards of one kind, so the install took the first of them for either card. It
    # sends the card's own file, which the backend's tests install (tests/test_backend.py).
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    cards = [{"channel": "release", "name": name, "kind": kind, "exeKind": exe_kind, "category": category, "label": label,
              "size": 1, "scopes": ["me"], "admin": category == "system", "manager": "its installer"}
             for name, kind, exe_kind, category, label in (("tool-1.0-portable.exe", "exe", "portable", "portable", ".exe"),
                                                            ("tool-1.0-x64.msi", "msi", "", "system", ".msi installer"),
                                                            ("tool-1.0-setup.exe", "exe", "inno", "system", ".exe"))]
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": ["both"],
                            "cards": cards, "portable": {"appMenu": True, "commandLink": True, "stableName": True},
                            "sandbox": {"applicable": False}}, False)
    dlg.setProperty("sel", picked)
    assert _prop(dlg, "cur")["name"] == cards[picked]["name"]
    _press(dlg, "save")
    assert len(installs) == 1
    sent = installs[0][2]
    assert (sent["file"], sent["kind"], sent["exeKind"]) == (cards[picked]["name"], cards[picked]["kind"], cards[picked]["exeKind"])
    assert be._install_settings(URL)["file"] == cards[picked]["name"]               # saved with the answer (R4.9.3)


def test_a_reviews_off_is_offered_on_the_install_card_and_applied_only_by_a_click(ui, be, monkeypatch):
    # Review 2, F8: a review's `Sandbox: off` no longer applies by itself; the card shows the reviewed
    # baseline and offers "Use theirs", and only that click sends Off.
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    _review(be, "off")
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    dlg = _dialog(ui, "install")
    plan = _plan(be)
    assert plan["sandbox"]["suggestsOff"] and plan["sandbox"]["level"] == "standard"
    _call(dlg, "openWith", plan, False)
    assert _prop(dlg, "sandboxTpl") == "standard"
    _press(dlg, "save")
    assert installs[-1][2].get("sandbox") is None                        # untouched: the baseline, nothing sent
    _call(dlg, "openWith", _plan(be), False)
    from PySide6.QtCore import QObject
    off = dlg.findChild(QObject, "useTheirsOff")
    assert off is not None and off.property("visible")
    dlg.setProperty("sandboxTpl", "off"); dlg.setProperty("sandboxTouched", True)   # what its click does
    _press(dlg, "save")
    assert installs[-1][2]["sandbox"] == {"template": "off"}


def test_the_install_dialogs_kind_choice_moves_the_sandbox_card_and_is_saved(ui, be, monkeypatch):
    # Review 2, F4: the install dialog shows the app's kind as a choice the user can flip, and an
    # untouched Sandbox card follows it (an unreviewed command-line tool: the cli-tool template).
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", _plan(be), False)
    assert _prop(dlg, "sandboxTpl") == "strict" and _prop(dlg, "effKind") == "gui"
    _pick(dlg, "kindSelect", "cli")
    assert _prop(dlg, "sandboxTpl") == "cli-tool" and _prop(dlg, "appMenu") is False and not _prop(dlg, "sandboxTouched")
    _press(dlg, "save")
    assert installs[-1][2]["cliKind"] == "cli" and installs[-1][2].get("sandbox") is None
    assert be._install_settings(URL)["cliKind"] == "cli"
    _call(dlg, "openWith", _plan(be), False)
    assert _prop(dlg, "appKindChoice") == "cli" and _prop(dlg, "sandboxTpl") == "cli-tool"
    _pick(dlg, "kindSelect", "")                                                  # back to what the download shows
    _press(dlg, "save")
    assert "cliKind" not in be._install_settings(URL)


def test_the_install_dialog_sends_updates_itself_only_where_its_box_was_ticked_or_unticked(ui, be, monkeypatch):
    """#1107's review, P4-18: Save sent "This app updates itself" as the dialog showed it, so a Trust's line for the
    version read came back as the user's own answer. It is sent where the box was ticked or unticked here, and
    with it whether a Trust was picked. A card Squirrel installs shows the box ticked where nobody says
    otherwise (R15.7.1), which is what the install takes for it, and that is no answer either."""
    from PySide6.QtCore import QObject
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    sent = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: sent.append(dict(a[2])))
    dlg = _dialog(ui, "install")
    plan = _plan(be)
    plan["autoUpdate"], plan["autoUpdateBy"] = True, "Zed"
    _call(dlg, "openWith", plan, True)
    box = dlg.findChild(QObject, "updatesItself")
    assert box.property("checked") is True and not _prop(dlg, "autoUpdateTouched")
    _press(dlg, "save")
    assert "autoUpdate" not in be._install_settings(URL)               # (Save alone: what was kept of the answer)
    _call(dlg, "openWith", plan, True)
    box.toggle()
    box.toggled.emit()
    assert _prop(dlg, "autoUpdateTouched") and not _prop(dlg, "autoUpdate")
    _press(dlg, "save")
    assert be._install_settings(URL)["autoUpdate"] is False
    be._set_install_settings(URL, {})
    # a card Squirrel installs, with no line and no answer: ticked as it opens, unticked on another card, sent by neither
    plan = _plan(be)
    plan["autoUpdate"], plan["autoUpdateBy"] = False, ""
    plan["cards"] = [dict(plan["cards"][0], name="demo-setup.AppImage", updatesItself=True), dict(plan["cards"][0], name="demo-other.AppImage")]
    _call(dlg, "openWith", plan, False)
    assert box.property("checked") is True
    dlg.setProperty("sel", 1)
    assert box.property("checked") is False
    dlg.setProperty("sel", 0)
    assert box.property("checked") is True and not _prop(dlg, "autoUpdateTouched")
    _press(dlg, "save")
    assert sent and sent[-1].get("autoUpdate") is None and sent[-1]["picked"] is False and "autoUpdate" not in be._install_settings(URL)


def test_install_options_footer_says_the_sandbox_applies_at_the_next_start_where_a_corrected_kind_moves_it(ui, be, monkeypatch):
    """#1107's review, P4-3: Install options… of an installed app said "Applies from the next update." whatever
    **It is** was set to, while Save applied the new kind's sandbox at once. The plan marks the kind whose
    entry Save would apply as a change of what runs (`applies`; tests/test_backend.py holds the plan's side),
    the card moves to that entry, and the footer says when the sandbox applies. A kind whose entry changes
    nothing, and a first install, keep their words."""
    from test_sandbox_ui_surfaces import _items
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": "1.0"})
    dlg = _dialog(ui, "install")
    footer = lambda: next(o for o in _items(dlg) if o.objectName() == "footerSays").property("text")      # noqa: E731
    plan = _plan(be)
    plan["sandbox"]["byKind"]["cli"]["applies"], plan["sandbox"]["byKind"]["gui"]["applies"] = True, False
    _call(dlg, "openWith", plan, True)
    assert _prop(dlg, "effKind") == "gui" and footer() == "Applies from the next update."
    _pick(dlg, "kindSelect", "cli")
    assert _prop(dlg, "sandboxTpl") == "cli-tool" and not _prop(dlg, "sandboxTouched")
    assert footer() == "The sandbox applies the next time it starts; the rest from the next update."
    _pick(dlg, "kindSelect", "gui")
    assert footer() == "Applies from the next update."
    plan["sandbox"]["byKind"]["cli"]["applies"] = False                 # (an app whose Trusts say what its sandbox is: the pin stays)
    _call(dlg, "openWith", plan, True)
    _pick(dlg, "kindSelect", "cli")
    assert footer() == "Applies from the next update."
    plan["sandbox"]["byKind"]["cli"]["applies"] = True
    _call(dlg, "openWith", plan, False)                                 # a first install has its own words
    _pick(dlg, "kindSelect", "cli")
    assert footer() == "You can change this later from the app's ⋯ menu."


@pytest.mark.parametrize("where", ["sandbox dialog", "install options"])
def test_sandboxing_an_app_that_runs_unsandboxed_warns_before_save(ui, be, tmp_path, monkeypatch, where):
    # Review 2, F13: R17.13's warning that the app starts afresh came as a toast after the change was
    # made. It is said above Save now, once a sandboxed choice is picked, and only where it is true:
    # an installed app that runs unsandboxed and has no private home with anything in it
    from test_sandbox_ui_surfaces import _seen
    _tarball_install(be, tmp_path)
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)
    be.setSandbox(URL, {"template": "off"})
    toasts = []
    be._toast.connect(lambda kind, text: toasts.append(text))
    warning = "Sandboxing Demo gives it an empty private home of its own, as if newly installed"

    def pick(key):
        dlg = _dialog(ui, "sandbox" if where == "sandbox dialog" else "install")
        if where == "sandbox dialog":
            _call(dlg, "openFor", URL)
            _pick(dlg, "templateSelect", key)
        else:
            _call(dlg, "openWith", _plan(be), True)
            _pick(dlg, "sandboxSelect", key)
        return dlg
    dlg = pick("off")
    assert not any(warning in t for t in _seen(dlg))                 # Off stays Off: nothing to warn of
    dlg = pick("strict")
    assert any(warning in t for t in _seen(dlg)), _seen(dlg)
    _press(dlg, "save")
    assert be.sandboxInfo(URL)["active"] and not any("fresh" in t or "reset" in t for t in toasts), toasts
    be.setSandbox(URL, {"template": "off"})
    home = sb.sandbox_home(be._app_id(URL))
    os.makedirs(home, exist_ok=True)
    open(os.path.join(home, ".config"), "w").close()                  # it has a home from before: no reset
    assert be.sandboxInfo(URL)["freshWarning"] == ""
    dlg = pick("strict")
    assert not any(warning in t for t in _seen(dlg))
    _call(dlg, "close")


_WHY_NOT_YET = {"bubblewrap missing": ("unsupported", "bubblewrap isn't installed, so apps run without a sandbox. Install it ("),
                "the setup pending": ("setup-needed", "this system needs a one-time setup before the sandbox can run (Set up… in Settings → Sandbox")}


@pytest.mark.parametrize("why", list(_WHY_NOT_YET))
@pytest.mark.parametrize("where", ["sandbox dialog", "install options"])
def test_where_save_cant_sandbox_an_app_yet_the_dialogs_say_when_the_choice_takes_effect(ui, be, tmp_path, monkeypatch, where, why):
    # #689's review, P4-B7: where Save can't sandbox an installed app that runs unsandboxed (no
    # bwrap a launcher in its folder finds, or the system's setup pending), the dialogs said
    # R17.13's warning that Save resets its settings, and Save then left it unsandboxed, the choice
    # saved, with no word that it waits. The owner decided (option B): the warning stays, and a line
    # beside it says the choice takes effect once the sandbox can run for the app, and why (R17.13).
    # Once the sandbox can run, the line goes, and Save sandboxes it. Install options' own line for
    # a pending setup ("installing asks whether to set it up now") isn't said where Save asks nothing.
    from test_sandbox_ui_surfaces import _seen
    _tarball_install(be, tmp_path)
    status, said_why = _WHY_NOT_YET[why]
    host = {"status": status}
    monkeypatch.setattr(sb, "have_tools", lambda: host["status"] != "unsupported")
    monkeypatch.setattr(sb, "support_status", lambda: {"status": host["status"], "tools": host["status"] != "unsupported",
                                                       "missing": ["bubblewrap"] if host["status"] == "unsupported" else [],
                                                       **({"toolsHint": sb.tools_hints(["bubblewrap"])["system"]}
                                                          if host["status"] == "unsupported" else {})})
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)
    be.setSandbox(URL, {"template": "off"})
    warning = "Sandboxing Demo gives it an empty private home of its own, as if newly installed"
    note = "This choice takes effect once the sandbox can run for Demo, which runs unsandboxed until then: " + said_why

    def pick(key):
        dlg = _dialog(ui, "sandbox" if where == "sandbox dialog" else "install")
        if where == "sandbox dialog":
            _call(dlg, "openFor", URL)
            _pick(dlg, "templateSelect", key)
        else:
            _call(dlg, "openWith", _plan(be), True)
            _pick(dlg, "sandboxSelect", key)
        return dlg
    dlg = pick("off")
    assert not any(warning in t or "takes effect" in t for t in _seen(dlg))     # Off: nothing to say
    dlg = pick("strict")
    seen = _seen(dlg)
    assert any(warning in t for t in seen) and any(t.startswith(note) for t in seen), seen
    assert not any("installing asks" in t for t in seen), seen
    _press(dlg, "save")
    assert be._install_settings(URL)["sandbox"]["template"] == "strict"         # the choice is saved
    assert not be.sandboxInfo(URL)["active"] and not os.path.exists(tmp_path / "bin" / "apps" / "demo" / "run")    # and waits, as said
    host["status"] = "ok"                                                       # the sandbox can run for it now
    assert be.sandboxInfo(URL)["notYet"] == ""
    dlg = pick("strict")
    seen = _seen(dlg)
    assert any(warning in t for t in seen) and not any("takes effect" in t for t in seen), seen
    _press(dlg, "save")
    assert be.sandboxInfo(URL)["active"]
    _call(dlg, "close")


@pytest.mark.parametrize("template,button,mode", [("offline-editor", "Documents", "rw"), ("media-player", "Music", "ro"),
                                                  ("developer", None, "rw")])
def test_a_folder_template_offers_its_folder_in_place_and_keeps_its_name(ui, be, monkeypatch, template, button, mode):
    # Review 2, F10: picking offline-editor, media-player or developer asked for no folder, though each
    # promised one, and any customization saved as "Custom". Now the dialog offers the folder in place
    # (one click for the user folders that fit, Other... for any), the summary says "No folder yet"
    # until then, and the choice is saved as the template plus the folder, under the template's name.
    from test_sandbox_ui_surfaces import _seen
    from PySide6.QtCore import QObject, QMetaObject, Qt, QUrl
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    for d in ("Documents", "Pictures", "Music", "Videos", "Code"):
        os.makedirs(os.path.join(be.locations["home"], d), exist_ok=True)
    dlg = _dialog(ui, "sandbox")
    _call(dlg, "openFor", URL)
    _pick(dlg, "templateSelect", template)
    seen = _seen(dlg)
    want = {"offline-editor": ["Documents", "Pictures"], "media-player": ["Music", "Videos"], "developer": []}[template]
    pick = dlg.findChild(QObject, "pickFolder")
    from test_sandbox_ui_surfaces import _items
    offered = [o.property("text") for o in _items(pick) if o.metaObject().className().startswith("FButton")]
    assert "Pick its folder:" in seen and "No folder yet" in seen and sorted(offered) == sorted(want + ["Other…"]), (seen, offered)
    if button:
        next(o for o in _items(pick) if o.metaObject().className().startswith("FButton") and o.property("text") == button).clicked.emit()
        path = "~/" + button
    else:                                                    # a projects folder: Other...
        picker = dlg.findChild(QObject, "folderPicker")
        QMetaObject.invokeMethod(picker, "open", Qt.ConnectionType.DirectConnection)
        picker.setProperty("selectedFolder", QUrl.fromLocalFile(os.path.join(be.locations["home"], "Code")))
        QMetaObject.invokeMethod(picker, "accept", Qt.ConnectionType.DirectConnection)
        path = "~/Code"
    assert _prop(dlg, "gs")["folders"] == {path: mode} and "No folder yet" not in _seen(dlg)
    _press(dlg, "save")
    assert be._user_sandbox_config(URL) == {"template": template, "overrides": {"folders": {"+" + path: mode}}}
    info = be.sandboxInfo(URL)
    assert info["template"] == template and info["customized"] and {"path": path, "mode": mode} in info["folders"]
    _call(dlg, "openFor", URL)                               # reopened: the template, customized, Reset there
    seen = _seen(dlg)
    assert _prop(dlg, "tpl") == template and "· customized" in seen and "Reset to template" in seen
    _call(dlg, "close")


def test_the_install_cards_folder_link_opens_the_dialog_on_its_template_and_adopts_what_is_saved(ui, be, monkeypatch):
    # The install card's "Pick its folder…" (and Customize…) opened the Sandbox dialog on the saved
    # choice, not the card's pick; Install then sent the card's template over what was saved there
    from test_sandbox_ui_surfaces import _seen
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    dlg = _dialog(ui, "install")
    opened = []
    dlg.openSandbox.connect(lambda url, tpl, put: opened.append((url, tpl)))
    _call(dlg, "openWith", _plan(be), False)
    _pick(dlg, "sandboxSelect", "offline-editor")
    assert any("Offline editor works on a folder you pick" in t for t in _seen(dlg)), _seen(dlg)
    text = next(o for o in dlg.findChildren(__import__("PySide6.QtCore", fromlist=["QObject"]).QObject)
                if isinstance(o.property("text"), str) and "works on a folder you pick" in o.property("text"))
    text.linkActivated.emit("#")
    assert opened == [(URL, "offline-editor")]
    be.setSandbox(URL, {"template": "offline-editor", "custom": sb.to_json(
        sb.apply_overrides(sb.resolve_template("offline-editor"), {"folders": {"+~/Documents": "rw"}}))})
    _call(dlg, "sandboxSaved", URL)                          # what Main does when the Sandbox dialog saves
    assert not _prop(dlg, "sandboxTouched") and _prop(dlg, "sandboxTpl") == "offline-editor"
    assert "~/Documents" in [c[0] for c in _prop(dlg, "sbxChips")]
    assert not any("works on a folder you pick" in t for t in _seen(dlg))
    monkeypatch.setattr(be, "_install", lambda *a, **k: None)
    _press(dlg, "save")                                      # an untouched card leaves the saved choice be
    assert be._user_sandbox_config(URL) == {"template": "offline-editor", "overrides": {"folders": {"+~/Documents": "rw"}}}
@pytest.mark.parametrize("key", list(sb.TEMPLATE_ORDER))
def test_the_install_card_shows_each_picked_templates_chips_whole(ui, be, monkeypatch, key):
    # Found while fixing review 2's F10: the template list carried its chips as bare labels, while the
    # card's pills read [label, icon, tone], so once a template was picked each pill showed one letter
    # ("N", "N", "N"). Nothing read what the card draws; this reads every pill it shows.
    from test_sandbox_ui_surfaces import _items
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", _plan(be), False)
    _pick(dlg, "sandboxSelect", key)
    pills = [o.property("text") for o in _items(dlg) if o.metaObject().className().startswith("Pill")
             and o.property("visible") is True and o.property("text")]
    want = sb.summary(sb.resolve_template(key))
    assert sorted(p for p in pills if p in want) == sorted(want), pills


# ---------------------------------------------------------------- the command checkbox (CR1.9-31)

def _real_plan(be, monkeypatch, name, installed=""):
    """What Backend.planFor itself gives the install dialog for an app called `name`, with an
    AppImage as its one download (the other tests here build their plan by hand)."""
    from test_sandbox_backend import _plan_with
    _plan_with(be, monkeypatch, ["App-1.0-x86_64.AppImage"])
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": name, "installed": installed, "version": "1.0", "updateTo": ""})
    return be.planFor(URL)


@pytest.mark.parametrize("name", ["python3", "Git", "ls", "Demo"])
def test_the_install_dialog_offers_no_command_checkbox_to_tick_for_a_name_no_link_is_made_for(ui, be, tmp_path, monkeypatch, name):
    # CR1.9-31: since CR1.5-31 no command link is made for an app named after a command (R4.3.1.3),
    # and the install's notice says why afterward. The dialog didn't know: it still showed
    # "Command <app> in <folder>" as a checkbox to tick. planFor now carries the installer's own
    # answer, and with one the checkbox is disabled and unticked, the reason its tip; the option the
    # dialog sends is what it was, so the link is made once the name is free. A name that is free
    # leaves the checkbox as it was: ticked from the plan, and the user's to change.
    from PySide6.QtCore import QObject
    from appkata_core import install
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    plan = _real_plan(be, monkeypatch, name)
    slug = install.slug(name)
    want = install.command_link_refusal(slug, str(tmp_path / "bin" / slug))
    assert plan["portable"].get("commandRefusal") == want and plan["portable"]["command"] == slug and plan["portable"]["commandLink"] is True
    assert bool(want) is (name != "Demo")
    if name in ("python3", "Git"):
        assert want == f"{slug} is a name kept for the system's own command"
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, False)
    item, box = dlg.findChild(QObject, "commandLink"), dlg.findChild(QObject, "commandLinkBox")
    assert item.property("refusal") == want and item.property("tip") == (f"No command will be added: {want}." if want else "")
    assert box.property("enabled") is (not want) and box.property("checked") is (not want)
    if not want:                                                   # free: the user's to turn off
        box.setProperty("checked", False)
        box.toggled.emit()
        assert _prop(dlg, "commandLink") is False
    _press(dlg, "save")
    assert len(installs) == 1 and installs[0][2]["commandLink"] is bool(want)       # refused: the option stays on


def test_an_installed_apps_own_command_link_does_not_disable_its_checkbox(ui, be, tmp_path, monkeypatch):
    # The other side of the name check: an installed app's own command link is on the PATH too
    # (~/bin comes first on it), and "Install options…" must not take it for someone else's command.
    from PySide6.QtCore import QObject
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    target = _tarball_install(be, tmp_path)
    os.symlink(os.path.join(target, "1.0", "bin", "demo"), tmp_path / "bin" / "demo")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    plan = _real_plan(be, monkeypatch, "Demo", installed="1.0")
    assert plan["portable"].get("commandRefusal") == ""
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, True)
    assert dlg.findChild(QObject, "commandLinkBox").property("enabled") is True
    # and someone else's `demo` there is no refusal either: the install stops at it with its error,
    # on the PATH as off it (R4.3.1.3; #689's review, P1-B2: it was taken for a command already on
    # this computer, the checkbox was unticked, and the install went on without a link)
    os.remove(tmp_path / "bin" / "demo")
    (tmp_path / "bin" / "demo").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "demo").chmod(0o755)
    plan = _real_plan(be, monkeypatch, "Demo", installed="1.0")
    assert plan["portable"]["commandRefusal"] == ""
    # while a `demo` elsewhere on the PATH is one
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.rename(tmp_path / "bin" / "demo", elsewhere / "demo")
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}{os.pathsep}{elsewhere}")
    plan = _real_plan(be, monkeypatch, "Demo", installed="1.0")
    assert plan["portable"]["commandRefusal"] == f"demo is already a command on this computer ({elsewhere / 'demo'})"


# ---------------------------------------------------------------- an installed app's own folder (CR1.3-12)

def test_what_the_dialogs_show_of_an_installed_app_is_the_folder_it_is_in_not_the_one_settings_names_now(be, tmp_path, monkeypatch):
    # CR1.3-12, the owner's decision: an installed app keeps its folder through its updates, and only
    # a new install goes to the folder Settings names now. Whatever the backend says of an installed
    # app's folder was Settings' own: "Installs to" in Install options, the folders a sandbox's
    # chips call never shared, and the launcher's place. They are the app's own folder, from its
    # record, so the chips still judge a folder as the launcher does (round two, R9) once the
    # setting has changed; a new install's are Settings'.
    from appkata_core import install
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    old, new = tmp_path / "bin" / "apps", tmp_path / "elsewhere"
    assert be._app_options(URL).root == be.portable().root == str(old)
    target = _tarball_install(be, tmp_path)
    rec = json.loads(be.db.one("SELECT record FROM installs WHERE url=?", (URL,))["record"])
    be.db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps({**rec, "root": str(old)}), URL))      # as an install records it
    be._prefs["installDir"] = str(new)                               # the setting, changed in Settings
    assert be.portable().root == str(new) and be._app_options(URL).root == str(old)
    plan = _real_plan(be, monkeypatch, "Demo", installed="1.0")
    assert plan["portable"]["folder"] == str(old)
    # (The chips were told apart by their answer, which differed between the two folders. It no
    # longer does: the default install folder, which `old` is, is never shared whatever folder an
    # app is in, CR1.5-37. So the folder the backend judges by is read where it hands it over.)
    gs = sb.to_json({**sb.resolve_template("standard"), "folders": {str(old / "another-app"): "rw"}})
    chips, judged_by = sb.summary_chips, []
    monkeypatch.setattr(sb, "summary_chips", lambda gs, apps_root=None, *a, **k: judged_by.append(apps_root) or chips(gs, apps_root, *a, **k))
    assert be.summaryChips(gs, URL) == chips(gs, str(old)) and judged_by == [str(old)]
    monkeypatch.setattr(sb, "summary_chips", chips)
    _review(be, "online-app")
    be._regenerate_launcher(URL)
    rec = json.loads(be.db.one("SELECT record FROM installs WHERE url=?", (URL,))["record"])
    assert rec["launcher"] == os.path.join(target, "run") and os.path.exists(rec["launcher"]) and not os.path.lexists(new)
    assert be._heal_launchers() == []                                # and it is the launcher AppKata would write today
    # an app that isn't installed goes where Settings says
    be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    assert be._app_options(URL).root == str(new) and _real_plan(be, monkeypatch, "Demo")["portable"]["folder"] == str(new)


# ---------------------------------------------------------------- Settings' Portable apps hint (CR1.9-33)

def test_settings_portable_apps_hint_says_when_its_settings_apply_as_r11_1_4_does():
    # CR1.9-33: since CR1.3-12 an installed app keeps its folder through its updates (R4.3.1), but the
    # hint still said "Changes apply to new installs and updates; apps already installed stay where
    # they are", as R4.3.1 used to. Which settings apply at an update is a rule the user reads in
    # Settings and in R11.1.4: the hint's words are R11.1.4's.
    import re
    root = os.path.join(os.path.dirname(__file__), "..")
    qml = open(os.path.join(root, "src", "appkata", "qml", "SettingsDialog.qml"), encoding="utf-8").read()
    section = qml[qml.index('Section { id: secPortable'):]
    hint = re.search(r'\+ " ([^"]+)" \}', section[:section.index("SettingRow")]).group(1)
    req = open(os.path.join(root, "docs", "requirements", "R11-settings.md"), encoding="utf-8").read()
    r11 = " ".join(req[req.index("R11.1.4. "):req.index("R11.1.4.1. ")].split())
    said = re.search(r'The group\'s hint says when its settings apply: "([^"]+)"', r11)
    assert said and said.group(1) == hint
    assert "updates; apps already installed stay where they are" not in hint
    for setting in ("Command links folder", "Keep older versions"):          # the two it names are rows of the section
        assert f'label: "{setting}"' in section


# ---------------------------------------------------------------- a Flatpak whose remote the user doesn't have (CR1.3-38)

@pytest.mark.parametrize("files", [["App-1.0-x86_64.AppImage"], []], ids=["beside an AppImage", "the only way to install"])
def test_the_card_of_a_flatpak_whose_remote_isnt_set_up_is_shown_and_cant_be_chosen_or_installed(ui, be, monkeypatch, files):
    # R16.3.4, the owner's decision on CR1.11-52: a Flatpak link on a remote other than Flathub
    # that the user doesn't have still gets its card, which says the remote isn't set up. The card
    # could be chosen like any other, and Install then asked "Add Flathub?" again after every Yes.
    # planFor now says why the card can't be installed; the dialog dims it, takes no click on it,
    # and Install is off while it is the one chosen, as when it is the only card. A choice of the
    # Flatpak saved earlier doesn't open the dialog on it.
    from PySide6.QtCore import QObject
    from appkata_core import appstream, channels, flatpak
    from test_channels import TwoInstallations
    from test_sandbox_backend import _plan_with
    from test_sandbox_ui_surfaces import _items, _seen
    why = "The vendor Flatpak remote isn't set up on this computer"
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    fp = TwoInstallations(system=["flathub"])
    monkeypatch.setattr(flatpak, "run", fp)
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    be.db.x("INSERT OR REPLACE INTO sources(url, settings) VALUES(?,?)", (URL, json.dumps({"flatpak": "vendor org.example.Demo"})))
    _plan_with(be, monkeypatch, files)
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": "", "version": "1.0", "updateTo": "",
                                                 "installChoice": {"channel": "flatpak"}})
    plan = be.planFor(URL)
    assert [(c["channel"], c.get("unavailable", "")) for c in plan["cards"]] == [("release", "")] * len(files) + [("flatpak", why)]
    assert plan["chosen"] == 0 and plan["ask"] and not any(c["recommended"] for c in plan["cards"] if c.get("unavailable"))
    sent = []
    monkeypatch.setattr(be, "installWith", lambda *a: sent.append(a))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, False)
    cards = {a.parentItem().property("off"): a.property("enabled") for a in _items(dlg) if a.objectName() == "cardArea"}
    assert cards == ({"": True, why: False} if files else {why: False})             # the card takes no click
    assert why in _seen(dlg)
    save = dlg.findChild(QObject, "save")
    assert save.property("enabledButton") is bool(files)
    dlg.setProperty("sel", len(files))                             # were it the one chosen all the same
    assert _prop(dlg, "cur")["unavailable"] == why and save.property("enabledButton") is False
    _call(dlg, "close")
    assert sent == [] and not fp.ran("install") and not fp.ran("remote-add")


# ---------------------------------------------------------------- a Flatpak bundle from a release (CR1.3-26)

BUNDLE = "Demo-1.0-x86_64.flatpak"


@pytest.mark.parametrize("files, ways, cards", [
    (["Demo-1.0-x86_64.AppImage", BUNDLE], "two", ["Portable", "Per-user package"]),
    ([BUNDLE, "demo_1.0_amd64.deb"], "two", ["Per-user package", "System package"]),
    (["Demo-1.0-x86_64.AppImage", BUNDLE, "demo_1.0_amd64.deb"], "three", ["Portable", "Per-user package", "System package"]),
], ids=["beside an AppImage", "beside a .deb", "beside both"])
def test_the_card_of_a_flatpak_bundle_says_it_is_a_per_user_package_installed_for_you_only(ui, be, monkeypatch, files, ways, cards):
    # R4.2.1, R4.9.1, R4.9.2 and the owner's decision on CR1.3-26: a Flatpak bundle from a release
    # had the System package chip and read "Installed for all users with flatpak --user.", though it
    # is installed for the user only and asks for no password (R4.3.2). It is a kind of its own,
    # "Per-user package", so a release with a bundle and a .deb is a choice the dialog asks about.
    # How it slipped past: no test opened the dialog on a release with a bundle, and the dialog
    # tests built their one card by hand.
    from appkata_core import platform
    from test_sandbox_backend import _plan_with
    from test_sandbox_ui_surfaces import _items, _seen
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    monkeypatch.setattr(platform, "OS", "linux")
    monkeypatch.setattr(platform, "arch", lambda: "x86_64")
    monkeypatch.setattr(platform, "linux_family", lambda: "debian")
    plan = _plan_with(be, monkeypatch, files)
    bundle = next(c for c in plan["cards"] if c["kind"] == "flatpak")
    assert (bundle["category"], bundle["admin"], bundle["label"]) == ("peruser", False, "Flatpak bundle")
    assert plan["ask"] and plan["reasons"] == ["both"]
    assert [c["admin"] for c in plan["cards"] if c["kind"] == "deb"] == [True] * ("demo_1.0_amd64.deb" in files)
    sent = []
    monkeypatch.setattr(be, "installWith", lambda *a: sent.append(_plain(a[1])))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, False)
    seen = set(_seen(dlg))
    assert {t for t in seen if t in ("Portable", "Per-user package", "System package", "Not sure")} == set(cards), seen
    assert "Installed for you only with Flatpak; no admin password." in seen
    assert not any("flatpak --user" in t for t in seen), seen
    assert {t for t in seen if t.startswith("Installed for all users")} \
        == ({"Installed for all users with apt; needs your admin password."} if "System package" in cards else set())
    assert ways and _says_why(seen) == [], seen                 # the cards say what there is to choose: no sentence (#1156)
    import reqdocs
    req = reqdocs.section(4)
    r492 = " ".join(req[req.index("R4.9.2. "):req.index("R4.9.3. ")].split())                # the dialog's words are R4.9.2's
    assert '"Installed for you only with Flatpak; no admin password."' in r492 and "**Per-user package**" in r492
    assert "| Flatpak bundle | Per-user package (R4.3.2)" in req[req.index("R4.2.1. "):req.index("R4.3. ")]
    assert "a per-user package (a Flatpak bundle)" in " ".join(req[req.index("R4.9.1. "):req.index("R4.9.2. ")].split())
    # the chip and the sentence are the bundle's own card's
    card = next(a.parentItem() for a in _items(dlg) if a.objectName() == "cardArea" and _prop(a.parentItem(), "c")["kind"] == "flatpak")
    mine = _seen(card)
    assert "Per-user package" in mine and "System package" not in mine and BUNDLE in mine, mine
    # chosen, it is sent as what it is; no portable options go with it
    dlg.setProperty("sel", plan["cards"].index(bundle))
    assert _prop(dlg, "portableChoice") is False
    _press(dlg, "save")
    assert [(c["kind"], c["category"]) for c in sent] == [("flatpak", "peruser")]


# ---------------------------------------------------------------- a close call (R4.9.1, R4.9.2; PR #781's review, P1-2, P2-2 and P2-3)

@pytest.mark.parametrize("files, os_name, heading", [
    (["OBS-Studio-32.2.2-Windows-x64.zip", "OBS-Studio-32.2.2-Windows-x64-PDBs.zip"], "windows", "close"),
    (["tool-1.0-win64.zip", "symbols-win64.zip"], "windows", "close"),
    (["Demo-1.0-x86_64.AppImage", "Demo-1.0-x86_64-qt6.AppImage", "Demo-1.0-linux-x86_64.tar.gz"], "linux", "close"),
    (["demo_1.0-ubuntu24.04_amd64.deb", "demo_1.0-ubuntu26.04_amd64.deb", "Demo-1.0-linux-x86_64.tar.gz"], "linux", "kinds"),
], ids=["a zip and its PDBs", "P2-2's symbols", "two AppImages", "two packages beside a tarball"])
def test_the_dialog_of_a_close_call_shows_a_card_for_each_file_and_installs_the_one_chosen(ui, be, monkeypatch, files, os_name, heading):
    # The owner's decision of 2026-12-23: a name ranks a file and doesn't decide. Of two files of one
    # kind that rank the same the shorter name was installed with nothing asked, and the other had no
    # card. The plan asks, the dialog says why and shows both by their names, and Install takes the
    # file of the card that is chosen. How it slipped past: no plan in a test had two such files.
    from appkata_core import install, platform
    from test_sandbox_backend import _plan_with
    from test_sandbox_ui_surfaces import _items, _seen
    monkeypatch.setattr(sb, "have_tools", lambda: True)
    monkeypatch.setattr(sb, "support_status", lambda: {"status": "ok"})
    monkeypatch.setattr(platform, "OS", os_name)
    monkeypatch.setattr(platform, "arch", lambda: "x86_64")
    monkeypatch.setattr(platform, "linux_family", lambda: "debian")
    monkeypatch.setattr(install, "head_bytes", lambda url: b"MZ")
    plan = _plan_with(be, monkeypatch, files)
    close = [c["name"] for c in plan["cards"] if c["close"]]
    assert len(close) == 2 and set(close) <= set(files) and plan["ask"] and "close" in plan["reasons"] and plan["chosen"] == 0
    assert plan["undecided"] is True and heading in ("close", "kinds")
    sent = []
    monkeypatch.setattr(be, "installWith", lambda *a: sent.append(_plain(a[1])))
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, False)
    seen = _seen(dlg)
    # The owner's decision of Jan 1 (#1156): no sentence, in any case, and no card chosen where the names don't
    # decide: the first of the tied cards was chosen as the dialog opened, so Install took a file nothing had
    # decided on. Install waits for a card, as it waits for the answer to an unknown .exe's "This file is".
    from PySide6.QtCore import QObject
    assert _says_why(seen) == [], seen
    save = dlg.findChild(QObject, "save")

    def chosen():
        return [_prop(a.parentItem(), "c")["name"] for a in _items(dlg) if a.objectName() == "cardArea" and a.parentItem().property("on")]
    assert (_prop(dlg, "sel"), _prop(dlg, "hasCard"), chosen(), save.property("enabledButton")) == (-1, False, [], False)
    assert not any(t in seen for t in ("Sandbox", "Add to the app menu", "Install for"))      # (a card's own rows wait for the card)
    shown = [_prop(a.parentItem(), "c")["name"] for a in _items(dlg) if a.objectName() == "cardArea"]
    assert sorted(shown) == sorted(c["name"] for c in plan["cards"]) and all(name in seen for name in files)        # a card each, by its file's name
    assert "Recommended" not in seen
    import reqdocs
    r4 = reqdocs.section(4)
    r492 = " ".join(r4[r4.index("R4.9.2. "):r4.index("R4.9.3. ")].split())
    assert "no card is chosen as the dialog opens, and **Install** stays disabled until one is picked" in r492
    assert "The dialog opens with no sentence saying why it asks" in r492 and not _says_why([r492])
    for i, name in enumerate(close):            # none of them is chosen as the dialog opens; either, once chosen, is sent as its own file
        assert (_prop(dlg, "sel"), save.property("enabledButton")) == (-1, False)
        dlg.setProperty("sel", plan["cards"].index(next(c for c in plan["cards"] if c["name"] == name)))
        assert _prop(dlg, "cur")["name"] == name and chosen() == [name] and save.property("enabledButton") is True
        _press(dlg, "save")
        assert len(sent) == i + 1 and (sent[-1]["file"], sent[-1]["kind"]) == (name, plan["cards"][0]["kind"])
        _call(dlg, "openWith", plan, False)
    # a card chosen in a close call stays chosen when the plan is shown again in the same opening (a Trust picked):
    # the pick's plan is undecided too, and the user's click is the answer it lacks
    dlg.setProperty("sel", 1)
    _call(dlg, "picked_", plan, None, None)
    assert (_prop(dlg, "sel"), _prop(dlg, "cur")["name"], save.property("enabledButton")) == (1, plan["cards"][1]["name"], True)
    _call(dlg, "openWith", plan, False)         # ...and a new opening starts with none again
    assert _prop(dlg, "sel") == -1
    # where the answer is the user's own, saved with the app, its card is the one chosen (R4.9.3), and a plan that
    # is certain opens on its card
    _call(dlg, "openWith", {**plan, "undecided": False, "chosen": 1}, True)
    assert (_prop(dlg, "sel"), chosen(), save.property("enabledButton")) == (1, [plan["cards"][1]["name"]], True)
    _call(dlg, "close")



# The sentences the dialog opened with, each saying why it asks (R4.9's, until #1156): none is shown in any case
SAID_WHY = ("Choose one; updates keep to it.", " ways on ", "Their names don't tell which",
            "Whether this download is a portable program or an installer couldn't be told.")


def _says_why(seen):
    return [t for t in seen if any(part in t for part in SAID_WHY)]


@pytest.mark.parametrize("reasons", [[], ["exe"], ["close"], ["close", "exe"], ["both"], ["both", "close"], ["both", "exe", "close"],
                                     ["channels", "close"], ["scope"], ["sandbox"]],
                         ids=lambda v: "+".join(v) or "nothing to ask")
def test_the_install_dialog_opens_with_no_sentence_whatever_it_asks(ui, be, reasons):
    # With no reason to ask, which is how Install options… opens for most apps, the dialog's first
    # line was the unclassified .exe's: "AppKata couldn't tell whether this download is a portable
    # program or an installer", of an AppImage (CR1 #496, its first point). It then had a sentence
    # for each reason and none with nothing to ask. The owner's decision of Jan 1 (#1156): the
    # options shown make clear what there is to decide, so no sentence in any case, and the line
    # itself is gone. Each reason the plan can give is opened here, a first install's and Install
    # options…, and none of the sentences is on screen.
    from PySide6.QtCore import QObject
    from test_sandbox_ui_surfaces import _seen
    card = {"channel": "release", "category": "portable", "kind": "appimage", "label": "AppImage", "close": "close" in reasons}
    plan = {**_plan(be), "reasons": reasons, "os": "Linux x86_64", "undecided": "close" in reasons,
            "cards": [{**card, "name": "Demo-1.0-x86_64.AppImage"}, {**card, "name": "Demo-1.0-x86_64-qt6.AppImage"}]}
    dlg = _dialog(ui, "install")
    for changing in (False, True):              # a first install's dialog, and Install options…
        _call(dlg, "openWith", plan, changing)
        assert dlg.findChild(QObject, "why") is None and _says_why(_seen(dlg)) == []
        assert "Demo-1.0-x86_64.AppImage" in _seen(dlg)                 # (the dialog is up, with its cards)
        assert _prop(dlg, "sel") == (-1 if "close" in reasons else 0)
        _call(dlg, "close")
    with open(os.path.join(os.path.dirname(__file__), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        assert not _says_why([f.read()])


# ---------------------------------------------------------------- the Install for row's note, in every scope case (CR1 #1127, #496)

ME = "Only you can use it. No administrator rights are needed."
ME_ASKED = ME + " An installer that installs only for everyone still asks for them."
EVERYONE = "Every account on this computer can use it. Windows asks for administrator rights once, for the Start-menu shortcut."
EVERYONE_ASKED = "Every account on this computer can use it. Windows asks for administrator rights when it installs."
BY_INSTALLER_EVERYONE = "Installed for everyone by its installer"
BY_INSTALLER_ME = "Installed for you alone by its installer"
DECIDES = "The installer decides who can use it; it may ask for administrator rights"
BOTH = ["me", "everyone"]
# each case the row can be in: (the card's kind, category and scopes, what the installed app's record says its
# installer installed for, the choice clicked, the answer to "This file is") and the one note it shows, "" for no row
FOR_CASES = {
    "a portable program, Just me": (("zip", "portable", BOTH), "", "", "", ME),
    "a portable program, Everyone": (("zip", "portable", BOTH), "", "everyone", "", EVERYONE),
    "an installer to ask, Just me": (("msi", "system", BOTH), "", "", "", ME_ASKED),
    "an installer to ask, Everyone": (("msi", "system", BOTH), "", "everyone", "", EVERYONE_ASKED),
    "only for you": (("msix", "system", ["me"]), "", "", "", ME),
    "only for everyone": (("exe", "system", ["everyone"]), "", "", "", EVERYONE_ASKED),
    "the installer decides, installed for everyone": (("exe", "system", []), "everyone", "", "", BY_INSTALLER_EVERYONE),
    "the installer decides, installed for you": (("exe", "system", []), "me", "", "", BY_INSTALLER_ME),
    "the installer decides, nothing recorded": (("exe", "system", []), "", "", "", DECIDES),
    "an .exe not answered for": (("exe", "unknown", []), "", "", "", ""),
    "an .exe answered An installer": (("exe", "unknown", []), "", "", "installer", DECIDES),
    "an .exe answered A portable program": (("exe", "unknown", []), "", "", "portable", ME),
}


@pytest.mark.parametrize("case", list(FOR_CASES))
@pytest.mark.parametrize("changing", [False, True], ids=["a first install", "Install options"])
def test_the_install_for_rows_note_is_the_one_of_its_scope_case(ui, be, case, changing):
    # CR1 #1127 and #496's second point. For an installer that decides its own scope (no scope to ask it for:
    # other NSIS, WiX Burn, InstallShield) the row said "This installer decides who it's for" and the note under it
    # "Only you can use it. No administrator rights are needed.", which such an installer may contradict on both
    # counts; and after #1104 an NSIS app installed for everyone has that recorded, and Install options still said
    # "Only you can use it". How it slipped past: the note was a ternary beside the row's own, with the installer
    # that decides as its fall-through, and no test opened the dialog on a card with no scope to choose. The class
    # is one fact (the row's case) worked out in two places. So the case is worked out once (`scopeCase`), its
    # words come from wording.py by the plan, and each case is opened here and shows its one note and no other.
    from PySide6.QtCore import QObject
    from appkata_core import windows
    from test_sandbox_ui_surfaces import _seen
    (kind, category, scopes), installed_for, click, answer, says = FOR_CASES[case]
    card = {"channel": "release", "name": "tool-1.0." + kind, "kind": kind, "exeKind": "nsis" if kind == "exe" and category == "system" else "",
            "category": category, "label": "." + kind, "size": 1, "scopes": scopes, "admin": False, "manager": "its installer",
            **({"scopesAs": {"portable": BOTH, "installer": []}} if category == "unknown" else {})}
    plan = {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": [], "cards": [card], "reviewers": [],
            "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False},
            "windows": {"scope": installed_for or "me", "motw": False, "folderMe": "C:\\Users\\me\\Programs", "folderEveryone": "C:\\Program Files",
                        "installedFor": installed_for, "notes": windows.install_for_notes()}}
    notes = set(windows.install_for_notes().values())
    assert notes == {ME, ME_ASKED, EVERYONE, EVERYONE_ASKED, BY_INSTALLER_EVERYONE, BY_INSTALLER_ME, DECIDES}
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, changing)
    if answer:
        _call(dlg, "pickExe", answer)
    if click:
        dlg.setProperty("scopeTouched", True)
        dlg.setProperty("scope", click)
    seen = _seen(dlg)
    assert [t for t in seen if t in notes] == [says] * bool(says), (case, seen)
    assert ("Install for" in seen) is bool(says) and dlg.findChild(QObject, "installFor").property("visible") is bool(says)
    if says in (DECIDES, BY_INSTALLER_EVERYONE, BY_INSTALLER_ME):           # an installer that decides: never a word of who alone can use it, or of no rights needed
        assert "This installer decides who it's for" in seen and not any("No administrator rights" in t or "Only you" in t for t in seen)
    _call(dlg, "close")


def test_the_install_for_row_waits_for_a_card_and_its_note_is_in_the_requirements(ui, be):
    # (a close call, #1156: no card is chosen, so there is no row yet; and R15.7.2 and R4.9.5 say the notes)
    from PySide6.QtCore import QObject
    from appkata_core import windows
    card = {"channel": "release", "kind": "exe", "exeKind": "nsis", "category": "system", "label": ".exe", "size": 1, "scopes": [], "close": True}
    plan = {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "undecided": True, "ask": True, "reasons": ["close"], "reviewers": [],
            "cards": [{**card, "name": "tool-1.0-setup.exe"}, {**card, "name": "tool-1.0-PDBs-setup.exe"}],
            "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False},
            "windows": {"scope": "me", "motw": False, "folderMe": "C:\\P", "folderEveryone": "C:\\E", "installedFor": "", "notes": windows.install_for_notes()}}
    dlg = _dialog(ui, "install")
    _call(dlg, "openWith", plan, False)
    row = dlg.findChild(QObject, "installFor")
    assert _prop(dlg, "scopeCase") == "" and row.property("visible") is False
    dlg.setProperty("sel", 1)
    assert _prop(dlg, "scopeCase") == "installer-decides" and row.property("visible") is True
    assert dlg.findChild(QObject, "scopeSays").property("text") == DECIDES
    _call(dlg, "close")
    import reqdocs
    rule = " ".join(reqdocs.item("R15.7.2").split())
    for words in (BY_INSTALLER_EVERYONE, BY_INSTALLER_ME, DECIDES, "This installer decides who it's for"):
        assert '"' + words + '"' in rule, words
    assert "never that no administrator rights are needed" in rule
    assert "says what it is installed for (R15.7.2)" in " ".join(reqdocs.item("R4.9.5").split())
    # the record that counts: an installer's own that decides its scope, with the scope it installed for
    for record, says in (({"installer": "nsis", "scope": "everyone"}, "everyone"), ({"installer": "wix", "scope": "me"}, "me"),
                         ({"installer": "installshield", "scope": "everyone"}, "everyone"), ({"installer": "unknown", "scope": "me"}, "me"),
                         ({"installer": "nsis"}, ""), ({"installer": "nsis", "scope": "all"}, ""),
                         ({"installer": "msi", "scope": "everyone"}, ""), ({"installer": "inno", "scope": "everyone"}, ""),
                         ({"installer": "electron", "scope": "me"}, ""), ({"installer": "squirrel", "scope": "me"}, ""),
                         ({"current": {"version": "1.0"}, "scope": "everyone"}, ""), ({}, ""), (None, "")):
        assert windows.installer_installed_for(record) == says, record


def _plain(v):
    return v.toVariant() if hasattr(v, "toVariant") else v


@pytest.mark.parametrize("d, says", [
    ({"asset": {"kind": "flatpak", "category": "peruser"}, "assetLabel": "flatpak"}, "flatpak · per-user package"),
    ({"installed": "1.0", "installKind": "flatpak"}, "flatpak · per-user package"),
    ({"asset": {"kind": "rpm", "category": "system"}, "assetLabel": "rpm"}, "rpm · system package"),
    ({"asset": {"kind": "appimage", "category": "portable"}, "assetLabel": "AppImage"}, "AppImage · portable"),
], ids=["a bundle to install", "an installed bundle", "an .rpm", "an AppImage"])
def test_app_detail_says_a_flatpak_bundle_is_a_per_user_package(ui, be, d, says):
    # R4.9.5, CR1.3-26: App Detail's chip, and the note under Install options… in its ⋯ menu,
    # called a bundle a "system package" too.
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, qmlEngine
    from test_sandbox_ui_surfaces import _items, _seen
    made = QQmlComponent(qmlEngine(ui), QUrl.fromLocalFile(os.path.join(os.path.dirname(HARNESS), "..", "..", "src", "appkata", "qml", "AppDetail.qml")))
    detail = made.createWithInitialProperties({"d": {"name": "Demo", "url": URL, **d}, "width": 560, "height": 880})
    assert detail is not None, made.errorString()
    try:
        chips = {t for t in _seen(detail) if t.endswith((" package", " portable"))}
        assert chips == {says}, _seen(detail)
        menu = next(o for o in _items(detail) if o.property("menuWidth") == 240)                 # the ⋯ menu
        note = next(i["note"] for i in _prop(menu, "items") if i["key"] == "opts")
        assert note == (says if "asset" in d else "")
    finally:
        detail.deleteLater()


# PR #1022's Windows VM run, finding 1 (a regression of U60's curve text): with the graphics card's backend, the code
# in App Detail's README, its release notes and a review's preview was drawn faint, with strokes missing ("default"
# read "defaulL", "shell" read "she11"). Qt gives Markdown's code the system's default fixed font, on Windows Courier
# New, whose thin strokes don't survive being drawn as curves; every other text is in the window's own fonts. How it
# slipped past: the null graphics card the crash's test draws with draws nothing, so no test and no screen made off
# Windows ever showed text as curves, and nothing asked which font Markdown's code is in. The class is a text whose
# font Qt chooses, not the window. So every place that shows Markdown is one component (asked of the source), which
# sets its code's font after every change of the text, and the document Qt lays out is asked for the font: in App
# Detail's README, notes and review, at first and after the app changes, and for a text of its own with a font that
# is installed, that its width is that font's.
MARKDOWN = "Use `--shell=default`, as said.\n\n```sh\nhyperfine 'sleep 1'\n```\n\n    indented --too\n\n| a | b |\n|---|---|\n| `c` | d |\n"


def _code_fonts(text_item) -> list:
    """The font families of each run of code in a Text's rendered Markdown, as the document Qt lays out has them."""
    from PySide6.QtGui import QFontDatabase, QTextDocument
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).families()
    doc, out = text_item.findChild(QTextDocument), []
    assert doc is not None, "Qt keeps no document for this Text: the code's font can't be set (backend.markdown_code_font)"
    block = doc.begin()
    while block.isValid():
        out += [r.format.fontFamilies() for r in block.textFormats() if r.format.fontFixedPitch() or fixed[0] in (r.format.fontFamilies() or [])]
        block = block.next()
    return out


def test_markdowns_code_is_drawn_in_the_windows_own_monospace_font_wherever_markdown_is_shown(ui, be):
    import reqdocs
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF
    from PySide6.QtQml import QQmlComponent, qmlEngine
    from PySide6.QtQuick import QQuickItem
    from test_sandbox_ui_surfaces import _items
    qml = os.path.join(os.path.dirname(HARNESS), "..", "..", "src", "appkata", "qml")
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).families()
    made = QQmlComponent(qmlEngine(ui), QUrl.fromLocalFile(os.path.join(qml, "AppDetail.qml")))
    d = {"name": "Demo", "url": URL, "version": "1.0", "readme": MARKDOWN, "notes": MARKDOWN,
         "reviews": [{"name": "A Trust", "avatars": [], "tags": [], "section": MARKDOWN, "others": [{"version": "0.9", "text": MARKDOWN}]}]}
    detail = made.createWithInitialProperties({"d": d, "width": 560, "height": 880})
    assert detail is not None, made.errorString()
    try:
        def shown():
            return [o for o in _items(detail) if isinstance(o, QQuickItem) and o.property("codeFamily") is not None and o.property("text")]
        mono = shown()[0].property("codeFamily")
        assert mono in ("Consolas", "DejaVu Sans Mono")                 # Theme.qml's
        assert len(shown()) == 3                                        # the README, the notes, the open review
        for item in shown():
            assert _code_fonts(item) == [[mono, *fixed]] * 4, item.property("text")     # the span, the block, the indented block, the table's span
        detail.setProperty("d", {**d, "readme": "Now `other` code", "notes": "", "summary": "a `summary` is plain text"})
        assert [_code_fonts(i) for i in shown() if "other" in i.property("text")] == [[[mono, *fixed]]]       # ...and after a change
        detail.setProperty("d", {**d, "readme": ""})                    # no README: the summary, as plain text
        detail.setProperty("d", d)
        assert all(_code_fonts(i) == [[mono, *fixed]] * 4 for i in shown()) and len(shown()) == 3    # ...and of the format
    finally:
        detail.deleteLater()
    # the text is laid out in it: a font that is installed and narrower than the fixed one gives the line its width
    family = next(f for f in QFontDatabase.families()
                  if QFontMetricsF(QFont([f])).horizontalAdvance("iiiiiiiiii") < 0.8 * QFontMetricsF(QFont(fixed)).horizontalAdvance("iiiiiiiiii"))
    one = QQmlComponent(qmlEngine(ui))
    one.setData(b'import QtQuick\nText { text: "`iiiiiiiiii`"; textFormat: Text.MarkdownText }', QUrl.fromLocalFile(HARNESS))
    text = one.create()
    try:
        before = text.property("implicitWidth")
        assert be.markdownCodeFont(text, family) == 1 and text.property("implicitWidth") < 0.9 * before
        assert be.markdownCodeFont(text, family) == 1 and be.markdownCodeFont(None, family) == 0      # again: nothing to change
        text.setProperty("text", "no code")
        assert be.markdownCodeFont(text, family) == 0
    finally:
        text.deleteLater()
    # the class: Markdown is shown by MarkdownText alone, which sets the font at each change
    for name in sorted(os.listdir(qml)):
        if name.endswith(".qml"):
            with open(os.path.join(qml, name), encoding="utf-8") as f:
                source = f.read()
            if name == "MarkdownText.qml":
                for when in ("onTextChanged: setCodeFont()", "Component.onCompleted: setCodeFont()"):
                    assert when in source
                assert "backend.markdownCodeFont(root, codeFamily)" in source and "codeFamily: Theme.mono" in source
                assert "\n    textFormat: Text.MarkdownText\n" in source        # written once, never computed: the font's one time to be set (P4-33)
            else:       # a text of another kind names its own format, and no other item names Markdown's
                assert not re.findall(r"^.*Text\.MarkdownText.*$", source, re.M), name
    assert "Code in rendered Markdown" in reqdocs.item("R5.2.2") and "`Theme.qml`'s" in reqdocs.item("R5.2.2")
    # PR #1040's review, P1-3: the reason given for the rule is what it does. Theme.qml's monospace font is one font on
    # Windows and another elsewhere, so code doesn't look the same on every system: it is in the font the window's
    # other monospace text has on that system, which the requirement and the function name as Theme.qml has them.
    from appkata import backend
    with open(os.path.join(qml, "Theme.qml"), encoding="utf-8") as f:
        windows, elsewhere = re.search(r'mono: Qt\.platform\.os === "windows" \? "([^"]+)" : "([^"]+)"', f.read()).groups()
    for says in (" ".join(reqdocs.item("R5.2.2").split()), " ".join(backend.markdown_code_font.__doc__.split())):
        assert f"the one the window's other monospace text has ({windows} on Windows, {elsewhere} elsewhere)" in says, says
        assert "the same on every system" not in says, says


# CR1 #1033 and #1034 (#1022's VM recheck, Dec 28): two texts of rendered Markdown that were given a way to fit that
# they don't take. The review dialog's preview was as wide as `parent.width`, and a ScrollView's child has the view's
# content for its parent, which is as wide as the child: the first paragraph had no width to wrap at and ran off the
# right edge, its end cut. App Detail's "What's new" was folded with `maximumLineCount: 6`, which a rich text doesn't
# take: the whole notes showed, and Show more changed only its own label. How they slipped past: each was seen with
# short text (the tour's review is a few words, its notes four lines), and no test laid either out with a long one.
# The class is "a text sized by a property that doesn't apply to it", so both are laid out here with long text and
# asked for the size they have: the preview no wider than the view, wrapped; the notes six lines high until Show more.
REVIEW = """import QtQuick
import QtQuick.Controls.Basic
import "../../src/appkata/qml"
ApplicationWindow {
    width: 1920; height: 1040; visible: true
    ReviewDialog { objectName: "review" }
}
"""


def test_a_reviews_preview_wraps_a_long_paragraph_at_the_width_the_dialog_shows(qapp, be):
    from PySide6.QtCore import QCoreApplication, QEvent, QObject, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(REVIEW.encode(), QUrl.fromLocalFile(HARNESS))
    assert engine.rootObjects(), "the review dialog did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = _dialog(root, "review")
        dlg.setProperty("visible", True)
        editor, tabs = dlg.findChild(QObject, "editor"), dlg.findChild(QObject, "tabs")
        view, text = dlg.findChild(QObject, "previewView"), dlg.findChild(QObject, "previewText")
        assert None not in (editor, tabs, view, text)
        one_line = "Works well with PowerShell, the Windows Terminal and cmd.exe"
        long = " ".join([one_line] * 12) + "\n\nA second paragraph, short."
        editor.setProperty("text", one_line)
        tabs.setProperty("preview", True)
        assert running(lambda: view.property("visible") and text.property("width") > 0, 2)
        short = text.property("implicitHeight")
        editor.setProperty("text", long)
        assert running(lambda: text.property("text") == long and text.property("implicitHeight") > short, 2)
        # as wide as the view shows, and every line inside it: the paragraph is several lines, and nothing is past the right edge
        assert 600 < view.property("width") < 780 and text.property("width") == view.property("availableWidth") <= view.property("width")
        assert text.property("contentWidth") <= text.property("width") + 0.5
        assert text.property("implicitHeight") >= 4 * short                     # twelve times the line, in a view some seven wide
        assert view.property("contentWidth") <= view.property("width") + 0.5    # and the view has nothing to scroll sideways
        # A line that doesn't wrap, a command in a code block, is wider than the view: the content is then as wide as
        # the line, so it can be scrolled to, and the paragraph beside it still wraps at the view's width. The content
        # was pinned to the view's width, and the line was cut at the right edge with nothing to scroll (#1042's
        # review, P1-304; #1033's test had no text that doesn't wrap).
        command = "winget install --id Example.App --exact --silent --accept-package-agreements --accept-source-agreements --scope machine --override /quiet"
        editor.setProperty("text", long + "\n\n```\n" + command + "\n```\n")
        assert running(lambda: command in text.property("text") and text.property("contentWidth") > view.property("width"), 2)
        assert text.property("width") == view.property("availableWidth")                         # the text's own width: where a paragraph wraps
        assert view.property("contentWidth") == text.property("contentWidth") > view.property("availableWidth")
        flick = view.property("contentItem")
        assert flick.property("contentWidth") == view.property("contentWidth") and flick.property("contentWidth") > flick.property("width")
        # ...and back to what wraps: nothing to scroll sideways again
        editor.setProperty("text", long)
        assert running(lambda: view.property("contentWidth") <= view.property("width") + 0.5, 2)
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _lines_of(text):
    """Each laid-out line of a Text's rendered Markdown, as (top, bottom) in the item, from its document's layout."""
    from PySide6.QtGui import QTextDocument
    doc, lines = text.findChild(QTextDocument), []
    block = doc.begin()
    while block.isValid():
        layout = block.layout()
        lines += [(layout.position().y() + layout.lineAt(n).y(), layout.position().y() + layout.lineAt(n).y() + layout.lineAt(n).height())
                  for n in range(layout.lineCount())]
        block = block.next()
    return sorted(lines)


# CR1 #1034, and #1042's review, P1-301 and P1-302 (Low, regressions of #1034's fold). The notes were folded at six
# times the font's line spacing, which is no line's edge: the spacing has a fraction (107 px for six at 13 px) and a
# laid-out line is whole pixels (108), so notes of exactly six lines lost a pixel and had Show more with nothing more
# to show; and a heading's line is taller, so GitHub's own notes ("## What's Changed" and bullets) were cut through
# the middle of a bullet. How it slipped past: #1034's test measured with the same font metrics the fold was made
# from, and its notes were thirty lines of one kind, or two. The class: a height computed beside the layout it
# cuts. So the fold is read from the layout (backend.markdownFold), and held here by the layout's own lines: for
# each kind of notes, no line is cut, six lines show, and Show more is there only when there is a seventh.
NOTES = {
    "thirty-wrapping-bullets": "\n".join(f"- change {n} of this release, in words enough to fill a line of the panel and wrap on to a second one" for n in range(30)),
    "exactly-six-lines": "\n".join(f"- fix {n}" for n in range(6)),
    "seven-lines": "\n".join(f"- fix {n}" for n in range(7)),
    "githubs-own": "## What's Changed\n" + "\n".join(f"* Fix {n} by @jo in https://example.org/jo/app/pull/{n}" for n in range(9)) + "\n\n**Full Changelog**: v1...v2",
    "a-heading-and-five-bullets": "## What's Changed\n" + "\n".join(f"* Fix {n}" for n in range(5)),
    "paragraphs": "\n\n".join(f"Paragraph {n}." for n in range(8)),
    "code-and-headings": "# 2.0\n\nNew:\n\n```\napp --new\napp --old\n```\n\n### Fixes\n\n- one\n- two\n- three\n- four",
    "two-lines": "- one fix\n- another",
}
# Two notes of one height whose sixth lines end apart: a heading and seven bullets, the heading second or seventh
# (#1042's review, P2-1)
SAME_HEIGHT = {at: "\n".join([f"* Fix {n}" for n in range(at)] + ["## What's Changed"] + [f"* Fix {n}" for n in range(at, 7)]) for at in (1, 6)}


def test_whats_new_is_six_lines_high_until_show_more_and_short_notes_are_whole(ui, be):
    import reqdocs
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtQml import QQmlComponent, qmlEngine
    qml = os.path.join(os.path.dirname(HARNESS), "..", "..", "src", "appkata", "qml")
    made = QQmlComponent(qmlEngine(ui), QUrl.fromLocalFile(os.path.join(qml, "AppDetail.qml")))
    d = {"name": "Demo", "url": URL, "version": "1.0", "readme": "About it."}
    # the first notes the panel lays out are GitHub's own: Qt's first layout spaces its blocks otherwise (P1-302)
    detail = made.createWithInitialProperties({"d": {**d, "notes": NOTES["githubs-own"]}, "width": 560, "height": 880})
    assert detail is not None, made.errorString()
    try:
        box, text, more = (detail.findChild(QObject, name) for name in ("notes", "notesText", "notesMore"))
        assert None not in (box, text, more)
        assert text.property("font").pixelSize() == 13 and text.property("clip")
        for kind in ["githubs-own", *NOTES]:
            detail.setProperty("d", {**d, "notes": NOTES[kind]})
            assert running(lambda: text.property("text") == NOTES[kind], 2)
            box.setProperty("more", False)
            lines, whole, shown = _lines_of(text), text.property("implicitHeight"), text.property("height")
            ends = sorted({round(bottom, 2) for _, bottom in lines})
            assert len(ends) == {"exactly-six-lines": 6, "seven-lines": 7, "a-heading-and-five-bullets": 6, "two-lines": 2}.get(kind, len(ends)), kind
            if len(ends) <= 6:          # whole, with nothing more to show
                assert shown == whole >= ends[-1] and box.property("fold") == 0 and not more.property("visible"), kind
                continue
            # folded: the first six lines whole, nothing of the seventh, and no line cut
            assert shown == box.property("fold") < whole and more.property("visible") and more.property("text") == "Show more", kind
            assert ends[5] <= shown < ends[5] + 1 and not [line for line in lines if line[0] < shown < line[1] - 0.01], (kind, shown, lines[:8])
            assert sum(bottom <= shown for bottom in ends) == 6, kind
            box.setProperty("more", True)           # (as a click on Show more sets it)
            assert text.property("height") == whole and more.property("text") == "Show less", kind
            box.setProperty("more", False)
            assert text.property("height") == shown and more.property("text") == "Show more", kind
        # the fold follows the notes: the panel is one item whose app changes, and notes as high as the last ones change
        # neither the height nor the width the fold was asked again on, so they kept the last notes' fold: a heading's
        # line cut through its middle again, or the sixth line hidden. How it slipped past: every kind above differs in
        # height from the one before it. The class: a value read from a layout, asked again on less than what the
        # layout is made from (#1042's review, P2-1, Low, a regression of P1-302's fix)
        folds = {}
        for at in (1, 6, 1):
            detail.setProperty("d", {**d, "notes": SAME_HEIGHT[at]})
            assert running(lambda: text.property("text") == SAME_HEIGHT[at], 2)
            lines, shown = _lines_of(text), text.property("height")
            ends = sorted({round(bottom, 2) for _, bottom in lines})
            folds[at] = (text.property("implicitHeight"), ends[5])
            assert len(ends) == 8 and ends[5] <= shown == box.property("fold") < ends[5] + 1, (at, shown, ends)
            assert not [line for line in lines if line[0] < shown < line[1] - 0.01] and sum(bottom <= shown for bottom in ends) == 6, (at, shown, lines)
        assert folds[1][0] == folds[6][0] and folds[1][1] != folds[6][1], folds      # (what the test stands on: one height, two folds)
        # the fold follows the panel's width: narrower, the same notes wrap to more lines and are still cut at a line's edge
        detail.setProperty("d", {**d, "notes": NOTES["seven-lines"]})
        detail.setProperty("width", 300)
        assert running(lambda: text.property("width") < 300, 2)
        lines = _lines_of(text)
        assert not [line for line in lines if line[0] < text.property("height") < line[1] - 0.01]
        assert be.markdownFold(None, 6, 0, 0, "") == 0 and be.markdownFold(text, 0, 0, 0, "") == 0
    finally:
        detail.deleteLater()
    with open(os.path.join(qml, "AppDetail.qml"), encoding="utf-8") as f:
        source = f.read()
    assert not re.search(r"maximumLineCount\s*:", source)        # (which a rich text doesn't take)
    assert "lineSpacing" not in source and "backend.markdownFold(notesText, 6, notesText.implicitHeight, notesText.width, notesText.text)" in source
    assert "**Release notes** for the latest version, collapsed after 6 lines." in " ".join(reqdocs.item("R5.7.7").split())


# ---------------------------------------------------------------- "Add Flathub?" for a release's Flatpak bundle (R4.3.2, R16.3.4; B1-1's follow-on)
# The owner's decision of 2026-12-23: a release's Flatpak bundle that brings the real Flathub, for a user who has none, is
# asked "Add Flathub?", in the dialog a Flatpak on Flathub has and in its words. How it slipped past: the dialog had one
# answer to send, Add Flathub, and its Cancel told the backend nothing, which a Flatpak on Flathub never needed: nothing
# had been done yet. A bundle's install has ended by then, with an error that an answer of no still owes the user. The
# class is a question whose "no" is an answer too: the real dialog is closed each way it can be, for both askers.
CONFIRM = """import QtQuick
import QtQuick.Controls.Basic
import "../../src/appkata/qml"
ApplicationWindow {
    width: 1920; height: 1040; visible: true
    ConfirmDialog { objectName: "confirm" }
}
"""
BROUGHT_FLATHUB = ("This Flatpak bundle set up a remote of its own on this computer, flathub (https://dl.flathub.org/repo/). It was taken "
                   "out again, with what was installed from it, and the app wasn't installed")


@pytest.fixture
def confirm(qapp, be):
    """The real ConfirmDialog in a window, with the real Backend as `backend`: the dialog, and its window."""
    from PySide6.QtCore import QCoreApplication, QEvent, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(CONFIRM.encode(), QUrl.fromLocalFile(HARNESS))         # beside the harness: the same way to the dialogs
    assert engine.rootObjects(), "the confirm dialog did not load"
    root = engine.rootObjects()[0]
    yield _dialog(root, "confirm"), root
    root.deleteLater()
    engine.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("closed_by", ["Add Flathub", "Cancel", "the x", "Esc"])
@pytest.mark.parametrize("asker", ["a release's Flatpak bundle", "a Flatpak on Flathub"])
def test_add_flathub_sends_each_askers_answer_and_a_bundles_no_ends_with_its_installs_error(confirm, be, monkeypatch, asker, closed_by):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from test_sandbox_ui_surfaces import _items, _seen
    confirm, window = confirm
    releases, channels_, toasts = [], [], []
    monkeypatch.setattr(be, "_install", lambda *a, **k: releases.append((a, k)))
    monkeypatch.setattr(be, "_install_channel", lambda *a, **k: channels_.append((a, k)))
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    bundle = asker == "a release's Flatpak bundle"
    option = {"release": True, "version": "", "choice": {"kind": "flatpak", "file": BUNDLE}, "pin": True, "refusal": BROUGHT_FLATHUB} \
        if bundle else {"channel": "flatpak", "value": "org.example.Demo"}
    _call(confirm, "ask", "flathub", {"url": URL, "name": "Demo", "option": option, "updates": ""})
    assert running(lambda: confirm.property("opened"), 5)[0]
    # the same dialog, and its words (R16.3.4), whoever asks
    assert confirm.property("title") == "Add Flathub?" and "Add Flathub" in _seen(confirm) and "Cancel" in _seen(confirm)
    assert ("Demo comes from Flathub, which isn't set up for your account yet. It is added for you only (flatpak remote-add --user "
            "flathub), then the app is installed. No admin password is needed.") in _seen(confirm)
    if closed_by == "Esc":
        QTest.keyClick(window, Qt.Key.Key_Escape)
    else:
        kind, named = ("IconButton", {"icon": "x"}) if closed_by == "the x" else ("FButton", {"text": closed_by})
        buttons = [o for o in _items(confirm) if o.property("visible") is True and o.metaObject().className().startswith(kind)
                   and all(o.property(k) == v for k, v in named.items())]
        assert len(buttons) == 1, [b.metaObject().className() for b in buttons]
        buttons[0].clicked.emit()
    assert running(lambda: not confirm.property("opened") and not confirm.property("visible"), 5)[0], closed_by
    running(lambda: False, 0.1)                                    # and whatever its closing sends
    if closed_by == "Add Flathub" and bundle:                    # the bundle's install again, as it was asked, told to add Flathub
        assert releases == [((URL, "", {"kind": "flatpak", "file": BUNDLE}, True), {"asked": True, "add_flathub": True})]
        assert channels_ == [] and toasts == []
    elif closed_by == "Add Flathub":
        assert channels_ == [((URL, option, ""), {"add_flathub": True})] and releases == [] and toasts == []
    else:                                                       # no: a bundle's install ends with its error, a channel's had not begun
        assert releases == [] and channels_ == [] and toasts == ([("error", f"Demo: {BROUGHT_FLATHUB}")] if bundle else [])


# Read 3 of #815, R3-2: the bundle's refusal was said only when "Add Flathub?" closed. The window has one confirm dialog, and a
# question that comes while another is up takes its place without closing it (`ask()` sets the dialog's kind and calls open() on a
# dialog that is open): the dialog never said `closed`, so the bundle's install ended with nothing said. How it slipped past: the test
# above closes the dialog each way a user can, and no test asked another question of a dialog that was up. The class is an answer
# owed on every way a question ends, where one of the ways is no event of the dialog's: each kind of question that can come from
# outside the dialog while it is up takes the place of both askers' "Add Flathub?", and the refusal is said then, once.
OTHER_URL = "https://example.com/other/app"
OTHERS_REFUSAL = BROUGHT_FLATHUB.replace("flathub (", "mirror (")
TAKES_ITS_PLACE = {
    # the question that comes, as Main.qml asks it → its title, and the button that closes it without its answer
    "another bundle's Add Flathub?": ("flathub", {"url": OTHER_URL, "name": "Other", "updates": "", "option": {
        "release": True, "version": "", "choice": {"kind": "flatpak", "file": "other.flatpak"}, "pin": True, "refusal": OTHERS_REFUSAL}},
        "Add Flathub?", "Cancel"),
    "a Flatpak on Flathub's Add Flathub?": ("flathub", {"url": OTHER_URL, "name": "Other", "updates": "",
                                                        "option": {"channel": "flatpak", "value": "org.example.Other"}}, "Add Flathub?", "Cancel"),
    "a plan": ("plan", {"url": OTHER_URL, "name": "Other", "action": "install", "lines": ["Remove: libfoo"]}, "Install Other?", "Cancel"),
    "a refused plan": ("plan", {"url": OTHER_URL, "name": "Other", "action": "install", "lines": ["Remove: sudo"], "refused": True},
                       "Can't install Other", "Close"),
    "a running app": ("inUse", {"url": OTHER_URL, "name": "Other", "action": "install", "version": "", "programs": ["other.exe"]},
                      "Close Other to continue", "Cancel"),
    "the sandbox's setup": ("sandboxSetup", {"url": OTHER_URL, "name": "Other", "version": "", "choice": {}}, "Set up the sandbox?", "Cancel"),
    "the quit prompt": ("quit", {}, "Quit while installing?", "Cancel"),
    "a question of the user's own": ("removeToken", {"host": "example.com"}, "Remove the token for example.com?", "Cancel"),
}


@pytest.mark.parametrize("taken_by", list(TAKES_ITS_PLACE))
@pytest.mark.parametrize("asker", ["a release's Flatpak bundle", "a Flatpak on Flathub"])
def test_add_flathub_that_another_question_takes_the_place_of_ends_as_one_that_is_closed(confirm, be, monkeypatch, asker, taken_by):
    from test_sandbox_ui_surfaces import _items, _seen
    confirm, window = confirm
    releases, channels_, toasts, declined = [], [], [], []
    monkeypatch.setattr(be, "_install", lambda *a, **k: releases.append((a, k)))
    monkeypatch.setattr(be, "_install_channel", lambda *a, **k: channels_.append((a, k)))
    monkeypatch.setattr(be, "_app", lambda url: {"url": url, "name": "Demo" if url == URL else "Other", "installed": ""})
    monkeypatch.setattr(be, "answerSandboxSetup", lambda *a: None, raising=False)
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    bundle = asker == "a release's Flatpak bundle"
    option = {"release": True, "version": "", "choice": {"kind": "flatpak", "file": BUNDLE}, "pin": True, "refusal": BROUGHT_FLATHUB} \
        if bundle else {"channel": "flatpak", "value": "org.example.Demo"}
    its_error = [("error", f"Demo: {BROUGHT_FLATHUB}")] if bundle else []
    _call(confirm, "ask", "flathub", {"url": URL, "name": "Demo", "option": option, "updates": ""})
    assert running(lambda: confirm.property("opened"), 5)[0] and toasts == []
    kind, args, title, closes = TAKES_ITS_PLACE[taken_by]
    _call(confirm, "ask", kind, args)                           # as Main.qml does for a signal of the backend's, or for a click
    running(lambda: False, 0.1)
    assert toasts == its_error, taken_by                        # said at once, as when it is closed: the install had ended already
    assert confirm.property("title") == title and confirm.property("visible") is True and closes in _seen(confirm)
    # the question that took its place is its own: closed without its answer, it says what it owes and nothing of the one before
    buttons = [o for o in _items(confirm) if o.property("visible") is True and o.metaObject().className().startswith("FButton")
               and o.property("text") == closes]
    assert len(buttons) == 1, _seen(confirm)
    buttons[0].clicked.emit()
    assert running(lambda: not confirm.property("opened") and not confirm.property("visible"), 5)[0]
    running(lambda: False, 0.1)
    assert toasts == its_error + ([("error", f"Other: {OTHERS_REFUSAL}")] if taken_by == "another bundle's Add Flathub?" else [])
    # and a question asked of the closed dialog finds nothing left to say for either
    said = list(toasts)
    _call(confirm, "ask", "quit", {})
    assert running(lambda: confirm.property("opened"), 5)[0]
    running(lambda: False, 0.1)
    assert toasts == said and releases == [] and channels_ == []
    import reqdocs
    assert ("On any other answer the install ends with the error above, which names the remote. Another question that takes the dialog's "
            "place before it is answered is such an answer.") in " ".join(reqdocs.item("R4.3.2").split())


def test_add_flathub_closed_and_asked_again_says_each_refusal_once(confirm, be, monkeypatch):
    # the same bundle's question twice, each closed by Cancel: the first is not said again when the second comes or goes
    from test_sandbox_ui_surfaces import _items
    confirm, window = confirm
    toasts = []
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    option = {"release": True, "version": "", "choice": {"kind": "flatpak", "file": BUNDLE}, "pin": True, "refusal": BROUGHT_FLATHUB}
    for nth in (1, 2):
        _call(confirm, "ask", "flathub", {"url": URL, "name": "Demo", "option": option, "updates": ""})
        assert running(lambda: confirm.property("opened"), 5)[0] and len(toasts) == nth - 1
        cancel = [o for o in _items(confirm) if o.property("visible") is True and o.metaObject().className().startswith("FButton")
                  and o.property("text") == "Cancel"]
        cancel[0].clicked.emit()
        assert running(lambda: not confirm.property("opened") and not confirm.property("visible"), 5)[0]
        running(lambda: False, 0.1)
        assert toasts == [("error", f"Demo: {BROUGHT_FLATHUB}")] * nth


# The owner's decision of Dec 31 (11:28 PM), which replaced #1107's question Q2-1. Round 1 made the Trust picked in
# "Settings recommended by" the only one whose Sandbox line was read: a pick of a careless Trust, or of one with no
# Sandbox line, silently dropped a careful Trust's strict line, against R17.3.2's "One careless reviewer can't widen
# an app". How it slipped past: the pick was built as "every recommended value follows it", and the sandbox's merge is
# no recommended value but a security rule. The class is a wider access taken without the user's own click. So the
# merge stays whatever is picked, and what the picked Trust suggests is asked: "Replace the sandbox settings?", then,
# where that Trust's isn't the strictest, which to use. Since the owner's walk thru of Jan 1 (item 5) the two are one
# dialog of cards, each a whole set. Here what the backend gives that dialog, by its codes.
def _trust(be, name, score, lines):
    """A Trust with a review of Demo whose Settings are `lines`: its id."""
    if not be.db.one("SELECT id FROM trusts WHERE name=?", (name,)):
        be.db.x("INSERT INTO trusts(url, name, enabled, score) VALUES(?,?,1,?)", (f"https://example.org/{name.lower()}", name, score))
    tid = be.db.one("SELECT id FROM trusts WHERE name=?", (name,))["id"]
    parsed, warns = trustfile.parse_section("Demo", f"## Demo::Settings\n\n- Trust: 4\n{lines}")
    assert warns == []
    be.db.x("INSERT OR REPLACE INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, URL, "Demo", json.dumps(parsed["opts"])))
    return tid


def _pick_trust(dlg, trust):
    """A pick in "Settings recommended by", and its plan's arrival: a worker makes it (#1107's review, P2-8)."""
    from test_backend import wait
    _call(dlg, "pick", trust)
    assert wait(lambda: _prop(dlg, "picking") is None, 60), "the picked Trust's plan didn't come"


def _asked(be, trust, picked_now=False):
    """What the plan gives the Sandbox settings dialog to offer for `trust` (the same for a pick and an opening;
    `picked_now` is the callers' own word for which plan they make)."""
    return be._sandbox_choice(URL, trust, be._resolved_sandbox(URL, kind="appimage"))


def _offered(ask):
    """The Sandbox settings dialog as it is drawn: None while it isn't open, else its cards' titles, in order."""
    if not ask.property("opened"):
        return None
    return [c["title"] for c in _prop(ask, "cards")]


def _choice_card(ask, key):
    from test_sandbox_ui_surfaces import _items
    found = [o for o in _items(ask) if o.objectName() == "sandboxCard-" + key]
    assert len(found) == 1, (key, len(found))
    return found[0]


def _choose(ask, key):
    """A click on the card of that key, then OK."""
    from PySide6.QtCore import QObject
    _choice_card(ask, key).clicked.emit()
    ok = ask.findChild(QObject, "sandboxOk")
    assert ok.property("enabledButton") is True
    ok.clicked.emit()


CURRENT = "Your current settings"


def test_what_a_picked_trust_recommends_for_the_sandbox_is_offered_and_the_merge_stays_whatever_is_picked(be, monkeypatch):
    import reqdocs
    from appkata_core import catalog
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n")
    root, own = be._app_options(URL).root, be._app_options(URL).own
    standard, strict = sb.to_json(sb.resolve_template("standard")), sb.to_json(sb.resolve_template("strict"))

    def cards(choice, current):         # what the dialog shows after "Your current settings", against the card as it stands
        return [(c["key"], c["title"]) for c in be.sandboxChoices(URL, choice, current)["cards"]]
    # one Trust: her card, no stricter one, and nothing as the dialog opens
    asked = _asked(be, alice)
    assert asked["stricter"] is None and asked["of"] is None and asked["atOpening"] is False
    theirs = asked["trust"]
    assert (theirs["key"], theirs["code"], theirs["title"]) == ("trust", sb.CARD_TRUST, "Alice recommends")
    assert theirs["config"] == {"template": "standard", "overrides": {}} and theirs["template"] == "standard" and theirs["grants"] == standard
    # (a card shows its whole set, as the Sandbox card would)
    assert theirs["chips"] == sb.summary_chips(sb.resolve_template("standard"), root, "standard", own)
    # ...left out where the card as it stands is her settings already, and then there is no dialog
    assert cards(asked, strict) == [("trust", "Alice recommends")] and cards(asked, standard) == [] and cards(asked, {"level": "off"}) == [("trust", "Alice recommends")]
    found = be.sandboxChoices(URL, asked, strict)
    assert found["current"] == {"key": "current", "code": sb.CARD_CURRENT, "title": CURRENT}
    assert found["labels"] == {"changes": "What changes", "adds": "Adds", "removes": "Removes"}
    # what choosing it changes against the card: the card's own chips, under Adds and Removes (#1161)
    assert (found["cards"][0]["adds"], found["cards"][0]["removes"]) == sb.difference_chips(sb.resolve_template("strict"), sb.resolve_template("standard"), root, own)
    assert found["cards"][0]["adds"] == [["Standard", "shieldCheck", "ok"], ["Network", "globe", "track"], ["Notifications", "info", "track"]]
    assert found["cards"][0]["removes"] == [["Strict · private home", "lock", "ok"]]
    off = be.sandboxChoices(URL, asked, {"level": "off"})["cards"][0]
    assert (off["adds"], off["removes"]) == ([["Standard", "shieldCheck", "ok"]], [["No sandbox", "ban", "warn"]])
    # a second Trust, stricter: the merge is the strictest of the two, whatever Trust is picked (it read the picked
    # Trust alone, and the careless one picked gave its wider set)
    bob = _trust(be, "Bob", 2, "- Sandbox (linux): strict\n")
    merged = be._resolved_sandbox(URL, kind="appimage")
    assert merged["source"] == "reviews" and sb.level_of(merged["grants"]) == "strict"
    for picked in (alice, bob):
        with catalog.picking(URL, picked):
            assert be._resolved_sandbox(URL, kind="appimage") == merged and [n for n, _ in be._review_sandbox_named(URL)] == ["Alice", "Bob"]
    be._set_install_settings(URL, {catalog.OPTIONS_FROM: alice})
    assert be._resolved_sandbox(URL, kind="appimage") == merged
    be._set_install_settings(URL, {})
    # Alice's isn't the strictest, and Bob's accounts for all the difference: a third card, named after Bob, and the
    # dialog is shown as the install dialog opens
    asked = _asked(be, alice)
    stricter = asked["stricter"]
    assert (stricter["key"], stricter["code"], stricter["title"]) == ("stricter", sb.CARD_OTHER_STRICTER, "Bob recommends stricter settings")
    assert sb.level_of(sb.grants_from_config(stricter["config"])) == "strict" and stricter["template"] == "custom"
    assert not sb.differs(sb.grants_from_config(stricter["config"]), merged["grants"])
    assert asked["atOpening"] is True and asked["answered"] is False and asked["trust"]["config"] == {"template": "standard", "overrides": {}}
    assert asked["of"] == {"trust": alice, "theirs": sb.grant_terms(sb.resolve_template("standard")), "strictest": sb.grant_terms(merged["grants"])}
    # ...with each card that isn't the current settings: the strictest is on a first install's card already
    assert cards(asked, merged["grants"]) == [("trust", "Alice recommends")]
    assert cards(asked, sb.to_json(sb.resolve_template("online-app"))) == [("trust", "Alice recommends"), ("stricter", "Bob recommends stricter settings")]
    assert cards(asked, standard) == [("stricter", "Bob recommends stricter settings")]
    # Bob's is the strictest: his card alone, and nothing as the dialog opens
    of_bob = _asked(be, bob)
    assert of_bob["trust"]["title"] == "Bob recommends" and of_bob["stricter"] is None and of_bob["atOpening"] is False
    assert cards(of_bob, merged["grants"]) == []
    # the choice is kept with the app's options: not shown again as the dialog opens, until a suggestion changes
    be.installWith(URL, {"kind": "appimage", "file": "demo.AppImage", "sandboxAnswered": asked["of"], "install": False})
    assert be._install_settings(URL)["sandboxAnswered"] == asked["of"]
    kept = _asked(be, alice)
    assert kept["answered"] is True and kept["atOpening"] is False
    be.installWith(URL, {"kind": "appimage", "file": "demo.AppImage", "install": False})     # (an answer without it keeps the one before)
    assert be._install_settings(URL)["sandboxAnswered"] == asked["of"]
    _trust(be, "Bob", 2, "- Sandbox (linux): strict\n- Sandbox devices (linux): -x11\n")
    again = _asked(be, alice)
    assert again["of"] != asked["of"] and again["answered"] is False and again["atOpening"] is True
    _trust(be, "Bob", 2, "- Sandbox (linux): strict\n")
    be._set_install_settings(URL, {})
    # ...and not as it opens where the sandbox is the user's own choice already; a pick still shows it
    be._set_install_settings(URL, {"sandbox": {"template": "online-app", "overrides": {}}})
    mine = _asked(be, alice)
    assert mine["atOpening"] is False and mine["stricter"] is not None and len(cards(mine, sb.to_json(sb.resolve_template("online-app")))) == 2
    be._set_install_settings(URL, {})
    # several Trusts account for the difference together: "Other trusts recommend stricter settings"
    _trust(be, "Alice", 3, "- Sandbox (linux): online-app\n")
    _trust(be, "Bob", 2, "- Sandbox (linux): online-app\n- Sandbox network (linux): no\n")
    _trust(be, "Cy", 1, "- Sandbox (linux): online-app\n- Sandbox devices (linux): -x11\n")
    asked = _asked(be, alice)
    merged = be._resolved_sandbox(URL, kind="appimage")["grants"]
    assert all(sb.differs(sb.intersect(sb.resolve_template("online-app"), sb.grants_from_config(c)), merged) for _, c in be._review_sandbox_named(URL)[1:])
    assert (asked["stricter"]["code"], asked["stricter"]["title"]) == (sb.CARD_OTHERS_STRICTER, "Other trusts recommend stricter settings")
    assert not sb.differs(sb.normalize(merged), be._suggestion(URL)[0]) and asked["atOpening"] is True
    # (X11 apps has a chip on every card that has it, so the two sets never show the same chips)
    theirs_chips, strict_chips = ([c[0] for c in asked[k]["chips"]] for k in ("trust", "stricter"))
    assert "X11 apps (XWayland)" in theirs_chips and "Network" in theirs_chips
    assert "X11 apps (XWayland)" not in strict_chips and "No XWayland" in strict_chips and "No network" in strict_chips
    [mine] = be.sandboxChoices(URL, asked, merged)["cards"]
    assert mine["key"] == "trust" and mine["adds"] == [["Network", "globe", "track"], ["X11 apps (XWayland)", "panel", "track"]] and mine["removes"] == []
    # the user's own review is "Your review", at the start of a title
    be.db.x("UPDATE trusts SET own=1 WHERE name='Cy'")
    cy = be.db.one("SELECT id FROM trusts WHERE name='Cy'")["id"]
    assert _asked(be, cy)["trust"]["title"] == "Your review recommends"
    _trust(be, "Bob", 2, "- Sandbox (linux): online-app\n")
    assert _asked(be, alice)["stricter"]["title"] == "Your review recommends stricter settings"
    be.db.x("UPDATE trusts SET own=0 WHERE name='Cy'")
    # a review grants no secret folder: the Trust's suggestion is put on the card without it
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n- Sandbox folders (linux): +~/.ssh, +~/Notes\n")
    assert set(sb.normalize(sb.grants_from_config(_asked(be, alice)["trust"]["config"]))["folders"]) >= {"~/.ssh", "~/Notes"} \
        or sb.strip_secrets(sb.grants_from_config(be._review_sandbox_named(URL)[0][1]))[1]

    def without_ssh(gs):                # (what strip_secrets does where ~/.ssh is a secret folder, whatever this home holds)
        kept = sb.normalize(gs)
        return {**kept, "folders": {p: m for p, m in kept["folders"].items() if p != "~/.ssh"}}, [("~/.ssh", "secret")]
    with monkeypatch.context() as secret:
        secret.setattr(sb, "strip_secrets", without_ssh)
        put = _asked(be, alice)["trust"]
    assert set(sb.normalize(sb.grants_from_config(put["config"]))["folders"]) == set(sb.normalize(sb.resolve_template("standard"))["folders"]) | {"~/Notes"}
    # a Trust with no Sandbox line, no Trust, or "Follow reviewers' suggestions" off: nothing is offered
    dee = _trust(be, "Dee", 1, "- App menu: no\n")
    assert _asked(be, dee) is None and _asked(be, None) is None
    be._prefs["followReviewerSandbox"] = False
    assert _asked(be, alice) is None
    be._prefs["followReviewerSandbox"] = True
    assert be.sandboxChoices(URL, None, strict)["cards"] == []

    rule = " ".join(reqdocs.item("R4.9.2").split())
    assert ("The card names no Trust but in a suggested Off's line, which says who suggests it (R17.3.2). It starts on what R17.11 gives: "
            "across Trusts, R17.3.2's least-privilege combination, whatever Trust is picked.") in rule
    assert ("What the Trust in \"Settings recommended by\" recommends for the sandbox is offered, never applied by a pick, in one dialog, "
            "**Sandbox settings**, of cards drawn as the dialog's channel cards are, each a whole set of settings shown as the Sandbox "
            "card's own chips, with one button, **OK**:") in rule
    assert "**Your current settings**, the Sandbox card as it stands in the dialog" in rule
    assert "**<Trust> recommends**, what that Trust's review has in its Sandbox lines; left out where that is the current settings already" in rule
    assert ("**<Other> recommends stricter settings** where one other Trust accounts for all the difference, and **Other trusts recommend "
            "stricter settings** where several do together") in rule
    assert ("Picking a card other than the first opens a panel under the cards, **What changes**: what the card's settings add to the current "
            "settings, under **Adds**, and what they take from them, under **Removes**, as chips again; a group with nothing in it isn't shown. "
            "So more access is always shown, under **Adds**, before it is chosen.") in rule
    assert ("No card is chosen as it opens, and **OK** is off until one is. Its close button and Escape mean **Your current settings**: "
            "closing declines, and the pick of the Trust stays.") in rule
    assert "With no card but the first, nothing would change, and the dialog isn't shown." in rule
    assert ('A chip by which a card says something is absent ("No network") is in no group') in rule
    assert ("so the dialog isn't shown again as it opens until what the Trusts suggest for the sandbox changes (the picked Trust's own "
            "suggestion, or the combination). An update never shows it, and neither does an install of an app that was installed before, which "
            "takes its saved options (R4.9.3). For an installed app a changed combination raises the review badge (R17.11).") in rule
    assert ("A Trust picked in the install dialog's \"Settings recommended by\" (R4.9.2) doesn't change which reviews are merged"
            in " ".join(reqdocs.item("R17.11").split()))
    assert "a sandbox that isn't the strictest of the user's Trusts, which hasn't been chosen from yet (R4.9.2)" in " ".join(reqdocs.item("R4.9.1").split())


# What a card changes, as the Sandbox card's chips (#1161): every grant has a chip wherever a set is shown (the owner's
# walk thru of Jan 1, item 5: X11 apps and the media player's name too), so every grant that differs has a chip in a
# group, a widening is always under "Adds", and no difference is invisible.
def test_what_changes_is_the_cards_chips_and_every_grant_has_one_wherever_a_set_is_shown(be):
    import itertools
    from appkata_core import wording
    root, own = be._app_options(URL).root, be._app_options(URL).own
    tpl = sb.resolve_template
    same = sb.difference_chips(tpl("standard"), tpl("standard"))
    assert same == ([], [])
    wide = sb.apply_overrides(tpl("standard"), {"folders": sb.parse_folders("+~/Notes")})
    tight = sb.apply_overrides(tpl("standard"), {"folders": sb.parse_folders("+~/Notes:ro"), "network": False})
    # a folder given with another mode is each side's own chip of it; the network is under Adds, and "No network" nowhere
    assert sb.difference_chips(tight, wide) == ([["~/Notes", "folder", "track"], ["Network", "globe", "track"]], [["~/Notes · read-only", "folder", "track"]])
    assert sb.difference_chips(wide, tight) == ([["~/Notes · read-only", "folder", "track"]], [["~/Notes", "folder", "track"], ["Network", "globe", "track"]])
    # the level: the answer's under Adds, the other's under Removes; with no sandbox on a side, the level alone
    assert sb.difference_chips(tpl("strict"), tpl("standard"))[1] == [["Strict · private home", "lock", "ok"]]
    assert sb.difference_chips(tpl("messenger"), {"level": "off"}) == ([["No sandbox", "ban", "warn"]], [["Standard", "shieldCheck", "ok"]])
    assert sb.difference_chips({"level": "off"}, tpl("messenger")) == ([["Standard", "shieldCheck", "ok"]], [["No sandbox", "ban", "warn"]])
    # X11 apps: a chip of every set that has it, by the Sandbox dialog's name for it, and "No XWayland" of one without
    x11 = ["X11 apps (XWayland)", "panel", "track"]
    no_x11 = sb.apply_overrides(tpl("standard"), {"devices": sb.parse_set("devices", "-x11")})
    assert all(x11 in sb.summary_chips(tpl(n)) and "No XWayland" not in sb.summary(tpl(n)) for n in sb.TEMPLATE_ORDER)
    assert x11 not in sb.summary_chips(no_x11) and "No XWayland" in sb.summary(no_x11) and x11[0] == sb.DEVICE_LABELS["x11"]
    assert sb.difference_chips(no_x11, tpl("standard")) == ([x11], [])
    assert sb.difference_chips(tpl("standard"), no_x11) == ([], [x11])
    # the media player's name: a chip after "Media keys" of every set with them, the name or "every name"
    player, named = tpl("media-player"), {**tpl("media-player"), "mpris_name": "org.mpris.MediaPlayer2.vlc"}
    other = {**named, "mpris_name": "org.mpris.MediaPlayer2.mpv"}
    every, vlc, mpv = (["Every media-player name", "play", "track"], ["Media-player name org.mpris.MediaPlayer2.vlc", "play", "track"],
                       ["Media-player name org.mpris.MediaPlayer2.mpv", "play", "track"])
    keys = sb.summary(player).index("Media keys")
    assert sb.summary_chips(player)[keys + 1] == every and sb.summary_chips(named)[keys + 1] == vlc and sb.summary(player) != sb.summary(named)
    assert not [c for c in sb.summary(tpl("standard")) if "edia-player name" in c]           # (none without Media keys)
    assert sb.difference_chips(named, player) == ([every], [vlc]) and sb.difference_chips(player, named) == ([vlc], [every])
    assert sb.difference_chips(other, named) == ([vlc], [mpv])
    assert sb.difference_chips(tpl("standard"), named)[0][-2:] == [["Media keys", "play", "track"], vlc]
    assert wording.say(sb.CHIP_PLAYER, name="<b>{x}") == "Media-player name <b>{x}" and wording.say(sb.GROUP_ADDS) == "Adds" and wording.say(sb.GROUP_REMOVES) == "Removes"
    # a sound grant that changes under a chip that stays is that chip
    record, both = {**tpl("standard"), "sound": {"record"}}, {**tpl("standard"), "sound": {"play", "record"}}
    assert sb.summary(record)[2] == sb.summary(both)[2] == "Sound and microphone"
    assert sb.difference_chips(record, both) == ([["Sound and microphone", "play", "track"]], [])
    # every pair of these sets: chips in a group exactly where the two run differently, what `changes` calls added
    # has a chip under Adds, no chip says an absence, and every chip of a group is the set's own chip on its card
    writes = {**tpl("developer"), "write_app": True}
    sets = [tpl(n) for n in sb.TEMPLATE_ORDER] + [wide, tight, no_x11, record, both, named, other, writes, {"level": "off"}]
    for a, b in itertools.product(sets, sets):
        adds, removes = sb.difference_chips(a, b, root, own)
        assert bool(adds or removes) == sb.differs(a, b), (a, b)
        assert not [c for c in adds + removes if c[0] in sb.ABSENT_CHIPS]
        assert [c for c in adds if c not in sb.summary_chips(b, root, None, own)] == [], (a, b)
        assert [c for c in removes if c not in sb.summary_chips(a, root, None, own)] == [], (a, b)
        if "off" not in (sb.level_of(a), sb.level_of(b)):
            assert bool(sb.changes(a, b)[0]) <= bool(adds) and bool(sb.changes(a, b)[1]) <= bool(removes), (a, b)
            # two sets that run differently never show the same chips, save for a sound grant under one chip
            if sb.differs(a, b) and sb.normalize(a)["sound"] == sb.normalize(b)["sound"]:
                assert sb.summary_chips(a, root, None, own) != sb.summary_chips(b, root, None, own), (a, b)


# ...and the dialog. The owner's walk thru of Jan 1, item 5: one "Sandbox settings" dialog of cards in place of the
# two questions (#1157, #1161). How the questions came to be rebuilt: they were built to the issues' words (two
# questions, their answers, the difference against the other answer), and only the mockups, seen by the owner, showed
# that a difference against "the other answer" can't be read without knowing what one has now. The class is a choice
# shown as a difference with no whole to read it against; here every card shows its whole set, and "What changes" is
# always against the current settings. Every case: which cards show, the panel for each pick, the close button and
# Escape, OK off until a pick, no dialog when nothing changes, and the chips every grant has.
def test_the_sandbox_settings_dialog_offers_whole_sets_as_cards_and_puts_the_one_chosen_on_the_card(ui, be, monkeypatch):
    from PySide6.QtCore import QObject
    from PySide6.QtQuick import QQuickItem
    from test_sandbox_ui_surfaces import _items, _seen
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n")
    bob = _trust(be, "Bob", 2, "- Sandbox (linux): strict\n")
    dee = _trust(be, "Dee", 1, "- App menu: no\n")
    root, own = be._app_options(URL).root, be._app_options(URL).own

    def plan(trust, picked_now=False):
        p = _plan(be)
        p["reviewers"] = [{"id": alice, "label": "Alice"}, {"id": bob, "label": "Bob"}, {"id": dee, "label": "Dee"}]
        p["reviewer"], p["reviewerKept"] = trust, be._install_settings(URL).get("optionsFrom")
        p["sandbox"]["ask"] = _asked(be, trust, picked_now)
        return p
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: plan(pick, True))
    dlg = _dialog(ui, "install")
    ask = dlg.findChild(QObject, "sandboxChoice")
    ok = ask.findChild(QObject, "sandboxOk")
    strict_chips = _plan(be)["sandbox"]["chips"]
    standard_chips = sb.summary_chips(sb.resolve_template("standard"), root, "standard", own)
    online_chips = sb.summary_chips(sb.resolve_template("online-app"), root, "online-app", own)
    of = plan(alice)["sandbox"]["ask"]["of"]

    def as_drawn(chips):
        return sorted((c[0], c[1]) for c in chips)

    def drawn():                        # each card as it is drawn: its title, its chips' words and icons, and whether it is the one picked
        out = []
        for c in _prop(ask, "cards"):
            card = _choice_card(ask, c["key"])
            [title] = [o for o in _items(card) if o.objectName() == "sandboxCardTitle"]
            chips = sorted((o.property("text"), o.property("icon")) for o in _items(card) if o.objectName() == "grantChip")
            out.append((title.property("text"), chips, card.property("on")))
        return out

    def panel():                        # "What changes" as it is drawn: None while it isn't shown, else each group's chips
        box = ask.findChild(QObject, "whatChanges")
        if not box.property("visible"):
            return None
        [label] = [o for o in _items(box) if o.objectName() == "whatChangesLabel"]
        assert label.property("text") == "What changes"
        out = {}
        for g in (o for o in _items(box) if o.objectName() == "changesGroup" and isinstance(o, QQuickItem) and o.isVisible()):
            [label] = [o for o in _items(g) if o.objectName() == "changesGroupLabel"]
            out[label.property("text")] = sorted((c.property("text"), c.property("icon")) for c in _items(g) if c.objectName() == "grantChip")
        return out

    def changes(current, chosen):       # what the panel shows of a card with `chosen` over the card as it stands, `current`
        adds, removes = sb.difference_chips(current, chosen, root, own)
        return {label: as_drawn(chips) for label, chips in (("Adds", adds), ("Removes", removes)) if chips}

    def pick_card(key):
        _choice_card(ask, key).clicked.emit()

    def card():
        put = _prop(dlg, "sandboxPut")
        return (_prop(dlg, "sandboxTpl"), bool(_prop(dlg, "sandboxTouched")), put["config"] if put else None, [list(c) for c in _prop(dlg, "sbxChips")])

    def close_button():
        [x] = [o for o in _items(ask) if o.objectName() == "dialogClose"]
        return x
    strict, standard, online = (sb.resolve_template(n) for n in ("strict", "standard", "online-app"))
    as_opened = ("custom", False, None, strict_chips)
    # As the install dialog opens on Alice, whose sandbox isn't the strictest: two cards. Bob's stricter settings are
    # the card's already (a first install's card is the strictest of the Trusts'), so they are "Your current settings"
    _call(dlg, "openWith", plan(alice), False)
    assert dlg.property("opened") and _offered(ask) == [CURRENT, "Alice recommends"] and ask.property("title") == "Sandbox settings"
    # each card shows its whole set, as the Sandbox card's own chips ("No network" and the rest included), drawn by
    # the component that draws the Sandbox card's; no card is chosen, and OK is off until one is
    assert drawn() == [(CURRENT, as_drawn(strict_chips), False), ("Alice recommends", as_drawn(standard_chips), False)]
    assert ("No network", "ban") in as_drawn(strict_chips) and ("X11 apps (XWayland)", "panel") in as_drawn(strict_chips)
    on_card = [o for o in _items(dlg.findChild(QObject, "sandboxChips")) if o.objectName() == "grantChip"]
    assert as_drawn(strict_chips) == sorted((c.property("text"), c.property("icon")) for c in on_card)
    in_dialog = [o for o in _items(ask) if o.objectName() == "grantChip"]
    assert {o.metaObject().className() for o in in_dialog} == {o.metaObject().className() for o in on_card}
    assert _prop(ask, "sel") == -1 and ok.property("enabledButton") is False and panel() is None
    ok.clicked.emit()                   # (a click on it while it is off does nothing)
    assert ask.property("opened") and _prop(dlg, "asking") is not None
    # its one button is OK: no Cancel, no Back, no Yes or No; it has its close button, and Escape closes it
    buttons = [o for o in _items(ask) if isinstance(o, QQuickItem) and o.isVisible() and o.metaObject().indexOfSignal("clicked()") >= 0
               and o.property("text") is not None and o.objectName() != "grantChip"]
    assert [o.property("text") for o in buttons] == ["OK"]
    assert not any(t in ("Cancel", "Back", "Next", "Yes", "No") for t in _seen(ask))
    assert close_button().property("visible") is True
    from PySide6.QtQml import QQmlExpression, qmlContext
    assert all(bool(QQmlExpression(qmlContext(d), d, "(closePolicy & Popup.CloseOnEscape) !== 0").evaluate()[0]) for d in (ask, dlg))
    # picking Alice's card opens "What changes", against the current settings: a widening is shown, under Adds, before
    # it is chosen, and the chips that say an absence are in no group; OK is on
    pick_card("trust")
    assert [c[2] for c in drawn()] == [False, True] and ok.property("enabledButton") is True
    assert panel() == changes(strict, standard) == {"Adds": [("Network", "globe"), ("Notifications", "info"), ("Standard", "shieldCheck")],
                                                    "Removes": [("Strict · private home", "lock")]}
    # ...and picking "Your current settings" shows no panel
    pick_card("current")
    assert [c[2] for c in drawn()] == [True, False] and panel() is None and ok.property("enabledButton") is True
    assert _prop(dlg, "plan")["reviewer"] == alice and card() == as_opened          # (nothing is put on the card before OK)
    # OK on it: the card stays as it was, nothing becomes the user's own, and the choice is kept
    ok.clicked.emit()
    assert not ask.property("opened") and dlg.property("opened") and card() == as_opened and _prop(dlg, "sandboxAnswered") == of
    _press(dlg, "save")
    sent = installs[-1][2]
    assert sent.get("sandbox") is None and sent["sandboxAnswered"] == of
    assert be._install_settings(URL)["sandboxAnswered"] == of and "sandbox" not in be._install_settings(URL)
    # ...so it isn't shown again as the dialog opens
    _call(dlg, "openWith", plan(alice), False)
    assert dlg.property("opened") and _offered(ask) is None
    dlg.close()
    be._set_install_settings(URL, {})
    # "Alice recommends", OK: her settings go on the card as the user's own choice, and Install sends them
    _call(dlg, "openWith", plan(alice), False)
    _choose(ask, "trust")
    assert not ask.property("opened") and card() == ("standard", True, {"template": "standard", "overrides": {}}, [list(c) for c in standard_chips])
    assert _prop(dlg, "sandboxAnswered") == of
    _press(dlg, "save")
    assert installs[-1][2]["sandbox"] == {"template": "standard", "overrides": {}} and be._install_settings(URL)["sandbox"]["template"] == "standard"
    assert be._resolved_sandbox(URL, kind="appimage")["source"] == "user"
    be._set_install_settings(URL, {})
    # the close button means "Your current settings", whatever card was picked: the card stays, the choice is kept,
    # and the install dialog stays open; its own Cancel then sends nothing
    sends = len(installs)
    _call(dlg, "openWith", plan(alice), False)
    pick_card("trust")
    close_button().clicked.emit()
    assert running(lambda: not ask.property("opened"), 5)[0] and dlg.property("opened")
    assert card() == as_opened and _prop(dlg, "sandboxAnswered") == of and _prop(dlg, "asking") is None
    dlg.close()
    assert not dlg.property("opened") and len(installs) == sends and "sandboxAnswered" not in be._install_settings(URL)
    # ...and so does Escape, which closes it as the button does (Popup's close())
    _call(dlg, "openWith", plan(alice), False)
    _call(ask, "close")
    assert running(lambda: not ask.property("opened"), 5)[0] and card() == as_opened and _prop(dlg, "sandboxAnswered") == of
    dlg.close()
    # A pick. Opened on Bob, whose sandbox is the strictest: nothing as it opens
    _call(dlg, "openWith", plan(bob), False)
    assert _offered(ask) is None and card() == as_opened
    # Alice picked: the dialog, and the pick isn't made until it is answered
    _pick_trust(dlg, str(alice))
    assert _offered(ask) == [CURRENT, "Alice recommends"] and _prop(dlg, "plan")["reviewer"] == bob
    assert _prop(ask, "sel") == -1 and ok.property("enabledButton") is False           # (no card is chosen at each opening)
    # closed: the current settings stay, and the pick of the Trust is made all the same
    close_button().clicked.emit()
    assert running(lambda: not ask.property("opened"), 5)[0]
    assert _prop(dlg, "plan")["reviewer"] == alice and _prop(dlg, "picked") is True and card() == as_opened and _prop(dlg, "sandboxAnswered") == of
    # Bob picked back: what he recommends is the current settings, and there is no stricter set, so no card would
    # change anything: no dialog, and the pick is made
    _pick_trust(dlg, str(bob))
    assert _offered(ask) is None and _prop(dlg, "plan")["reviewer"] == bob and card() == as_opened
    # Three cards: a template picked on the card (Online app) is the current settings, Alice recommends Standard, and
    # Bob's Strict is stricter than hers
    dlg.findChild(QObject, "sandboxSelect").picked.emit("online-app")
    _pick_trust(dlg, str(alice))
    assert _offered(ask) == [CURRENT, "Alice recommends", "Bob recommends stricter settings"]
    assert drawn() == [(CURRENT, as_drawn(online_chips), False), ("Alice recommends", as_drawn(standard_chips), False),
                       ("Bob recommends stricter settings", as_drawn(strict_chips), False)]
    pick_card("stricter")
    assert panel() == changes(online, strict) and panel()["Adds"] == [("Strict · private home", "lock")] and len(panel()["Removes"]) >= 4
    pick_card("trust")
    assert panel() == changes(online, standard) and "Adds" not in panel()              # (Standard gives nothing Online app doesn't)
    pick_card("current")
    assert panel() is None
    # ...the stricter one chosen: the strictest settings on the card, as the user's own, and the choice with them
    _choose(ask, "stricter")
    tpl, touched, put, chips = card()
    assert _offered(ask) is None and _prop(dlg, "plan")["reviewer"] == alice and _prop(dlg, "sandboxAnswered") == of
    assert (tpl, touched) == ("custom", True) and sb.level_of(sb.grants_from_config(put)) == "strict" and chips == strict_chips
    # no sandbox on the card ("Off"): her Standard is the level's chip alone, over "No sandbox"
    dlg.findChild(QObject, "sandboxSelect").picked.emit("off")
    _pick_trust(dlg, str(alice))
    assert drawn()[0] == (CURRENT, [("No sandbox", "ban")], False) and len(drawn()) == 3
    pick_card("trust")
    assert panel() == {"Adds": [("Standard", "shieldCheck")], "Removes": [("No sandbox", "ban")]}
    _choose(ask, "current")
    assert card()[:2] == ("off", True) and _prop(dlg, "plan")["reviewer"] == alice
    # the card on Standard, which is what Alice recommends: her card is left out, and Bob's stricter one stays
    dlg.findChild(QObject, "sandboxSelect").picked.emit("standard")
    _pick_trust(dlg, str(alice))
    assert _offered(ask) == [CURRENT, "Bob recommends stricter settings"]
    _choose(ask, "current")
    # a Trust with no Sandbox line picked: no dialog, the pick is made, and the card stays
    _pick_trust(dlg, str(dee))
    assert _offered(ask) is None and _prop(dlg, "plan")["reviewer"] == dee and card()[:3] == ("standard", True, None)
    # a set on the card by a choice here is taken off by another template chosen on the card
    _pick_trust(dlg, str(bob))
    _choose(ask, "trust")
    assert card()[:3] == ("strict", True, {"template": "strict", "overrides": {}})
    _pick(dlg, "sandboxSelect", "media-player")
    assert card()[:3] == ("media-player", True, None)
    # ...whose chips say X11 apps and the media player's name, on the install dialog's own Sandbox card too
    on_card = sorted(o.property("text") for o in _items(dlg.findChild(QObject, "sandboxChips")) if o.objectName() == "grantChip" and o.property("visible"))
    assert {"X11 apps (XWayland)", "Media keys", "Every media-player name"} <= set(on_card) == {c[0] for c in card()[3]}
    _press(dlg, "save")
    assert installs[-1][2]["sandbox"] == {"template": "media-player", "overrides": {}} and installs[-1][2]["optionsFrom"] == bob
    be._set_install_settings(URL, {})
    # the plan shown again under it (another Install click's): the dialog goes with the plan it was of, and the pick
    # isn't made; and it never outlives the install dialog
    _call(dlg, "openWith", plan(bob), False)
    _pick_trust(dlg, str(alice))
    assert _offered(ask) is not None
    _call(dlg, "openWith", plan(bob), False)
    assert running(lambda: _offered(ask) is None, 5)[0] and dlg.property("opened") and _prop(dlg, "plan")["reviewer"] == bob
    assert _prop(dlg, "asking") is None and card() == as_opened and _prop(dlg, "sandboxAnswered") is None
    _pick_trust(dlg, str(alice))
    assert _offered(ask) is not None
    dlg.close()
    assert running(lambda: _offered(ask) is None and not ask.property("visible"), 5)[0] and _prop(dlg, "asking") is None
    # several other Trusts stricter together: the third card is "Other trusts recommend stricter settings"
    be._set_install_settings(URL, {})
    _trust(be, "Alice", 3, "- Sandbox (linux): online-app\n")
    _trust(be, "Bob", 2, "- Sandbox (linux): online-app\n- Sandbox network (linux): no\n")
    _trust(be, "Dee", 1, "- Sandbox (linux): online-app\n- Sandbox devices (linux): -x11\n")
    _call(dlg, "openWith", plan(alice), False)
    assert _offered(ask) == [CURRENT, "Alice recommends"]
    pick_card("trust")
    assert panel() == {"Adds": [("Network", "globe"), ("X11 apps (XWayland)", "panel")]}         # (a group with nothing in it isn't shown)
    _choose(ask, "current")
    dlg.findChild(QObject, "sandboxSelect").picked.emit("standard")
    _pick_trust(dlg, str(alice))
    assert _offered(ask) == [CURRENT, "Alice recommends", "Other trusts recommend stricter settings"]
    _choose(ask, "current")
    dlg.close()
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n")
    _trust(be, "Dee", 1, "- App menu: no\n")
    # Install options… of an installed app, pinned Strict while its Trusts' merge is wider now (P3-3): nothing is
    # shown as it opens, the card shows the pin, and Save sends no sandbox and no answer
    be._set_install_settings(URL, {})
    _trust(be, "Bob", 2, "- Sandbox (linux): standard\n- Sandbox network (linux): no\n")
    be.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
            (URL, "Demo", "1.0", "2026-01-01T00:00:00Z", "demo.AppImage", "appimage", "{}", "2026-01-01T00:00:00Z"))
    pin = {"grants": sb.to_json(sb.resolve_template("strict")), "template": "strict"}
    be._set_install_settings(URL, {"sandboxPinned": pin})
    pinned = plan(alice)
    assert pinned["sandbox"]["source"] == "pinned" and pinned["sandbox"]["ask"]["atOpening"] is False and pinned["sandbox"]["ask"]["stricter"]
    sends = len(installs)
    _call(dlg, "openWith", pinned, True)
    assert dlg.property("opened") and _offered(ask) is None and card()[1:3] == (False, None) and card()[3] == pinned["sandbox"]["chips"]
    _press(dlg, "save")
    assert len(installs) == sends and be._install_settings(URL)["sandboxPinned"] == pin
    assert "sandbox" not in be._install_settings(URL) and "sandboxAnswered" not in be._install_settings(URL)
    be.db.x("DELETE FROM installs WHERE url=?", (URL,))
    # the cards are drawn as the install dialog's channel cards are, by the one component; the chips by the Sandbox
    # card's; and the questions' dialog is gone
    qml = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml")
    with open(os.path.join(qml, "InstallDialog.qml"), encoding="utf-8") as f:
        code = f.read()
    with open(os.path.join(qml, "SandboxChoiceDialog.qml"), encoding="utf-8") as f:
        chooser = f.read()
    assert 'GrantChips { objectName: "sandboxChips"' in code and code.count("ChoiceCard {") == 1 and "model: root.cands\n            ChoiceCard {" in code
    assert chooser.count("ChoiceCard {") == 1 and chooser.count("GrantChips {") == 2 and 'text: "Cancel"' not in chooser
    assert not os.path.exists(os.path.join(qml, "QuestionDialog.qml")) and "QuestionDialog" not in code
    # the card names no Trust but in a suggested Off's line (R17.3.2; P3-17: R4.9.2 said it names none)
    assert "suggested by" not in code and '(root.sbx && root.sbx.recommendedBy ? root.sbx.recommendedBy : "A reviewer") + " suggests running it with no sandbox.' in code


# #1107's review, P2-8, the window's side: the picked Trust's plan comes by a signal, from a worker. The dialog
# names the pick and holds Install while it waits, shows the Sandbox settings dialog when the plan comes, and uses
# only the plan of its last pick, while it is open on the plan the pick was made on.
def test_the_install_dialog_takes_a_picked_trusts_plan_when_it_comes_and_only_its_last_picks(ui, be, monkeypatch):
    import threading
    from PySide6.QtCore import QObject
    from test_backend import wait
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n")
    bob = _trust(be, "Bob", 2, "- Sandbox (linux): strict\n")
    dee = _trust(be, "Dee", 1, "- App menu: no\n")

    def plan(trust, picked_now=False):
        p = _plan(be)
        p["reviewers"] = [{"id": alice, "label": "Alice"}, {"id": bob, "label": "Bob"}, {"id": dee, "label": "Dee"}]
        p["reviewer"], p["reviewerKept"] = trust, None
        p["sandbox"]["ask"] = _asked(be, trust, picked_now)
        return p
    plans = {t: plan(t, True) for t in (alice, bob, dee)}      # (made here: the worker below reads no database)
    gate, made, came = threading.Event(), [], []

    def slow(url, version, pick=None):
        made.append((pick, threading.current_thread() is threading.main_thread()))
        assert gate.wait(60), "the test never let the plan go on"
        return plans[pick]
    monkeypatch.setattr(be, "_plan", slow)
    be.pickedPlan.connect(lambda res: came.append(res["request"]))
    dlg = _dialog(ui, "install")
    ask, select, save = (dlg.findChild(QObject, n) for n in ("sandboxChoice", "reviewerSelect", "save"))

    def state():
        picking = _prop(dlg, "picking")
        return (picking["trust"] if picking else None, _prop(dlg, "plan")["reviewer"], select.property("label"),
                save.property("enabledButton"), _offered(ask))
    _call(dlg, "openWith", plan(bob), False)
    assert state() == (None, bob, "Bob", True, None)
    # a pick: the call is back at once, the picker names the pick and Install waits, the values still Bob's
    _call(dlg, "pick", str(dee))
    assert state() == (str(dee), bob, "Dee", False, None)
    assert wait(lambda: made, 60) and made == [(dee, False)] and came == []
    # another pick while that plan is being made: it is the pick now
    _call(dlg, "pick", str(alice))
    assert state() == (str(alice), bob, "Alice", False, None)
    gate.set()
    assert wait(lambda: len(came) == 2, 60) and len(set(came)) == 2          # (in either order)
    # both plans came: Dee's is left unused, and Alice's arrival shows the Sandbox settings dialog
    # (the picker names the pick while its sandbox is chosen, as mockups C14 to C16 draw it: Q3-7, B, P3-15)
    assert state() == (None, bob, "Alice", True, [CURRENT, "Alice recommends"])
    _call(dlg, "openWith", plan(bob), False)        # the plan shown again: the pick unmade, and the Trust before is back
    assert running(lambda: state() == (None, bob, "Bob", True, None), 5)[0]
    gate.clear()
    _call(dlg, "pick", str(alice))
    gate.set()
    assert wait(lambda: len(came) == 3, 60) and state() == (None, bob, "Alice", True, [CURRENT, "Alice recommends"])
    _choose(ask, "current")
    assert state() == (None, alice, "Alice", True, None) and _prop(dlg, "picked") is True
    # the dialog closed while a pick's plan is being made: the plan is left unused
    gate.clear()
    _call(dlg, "pick", str(dee))
    _call(dlg, "close")
    gate.set()
    assert wait(lambda: len(came) == 4, 60) and not dlg.property("opened") and state()[:2] == (None, alice)
    # ...and so is one that comes after the dialog was opened again, which asks for no plan itself
    _call(dlg, "openWith", plan(bob), False)
    gate.clear()
    _call(dlg, "pick", str(dee))
    assert state()[:4] == (str(dee), bob, "Dee", False)
    _call(dlg, "openWith", plan(bob), False)
    assert state() == (None, bob, "Bob", True, None)
    gate.set()
    assert wait(lambda: len(came) == 5, 60) and state() == (None, bob, "Bob", True, None)
    # no plan will come (a key that is no Trust's): the dialog waits for none
    _call(dlg, "pick", "no number")
    assert state() == (None, bob, "Bob", True, None) and len(made) == 5 and all(not main for _, main in made)
    _call(dlg, "close")


# Pass 3's cases of the install dialog (#1107's review, P3-12 to P3-16), each with the probes' own setup.
def _trusts_of_demo(be, monkeypatch, alice_says="- Sandbox (linux): standard\n", bob_says="- Sandbox (linux): strict\n"):
    """Demo reviewed by Alice, Bob and Dee (who has no Sandbox line): their ids, and plan(trust, picked_now), the
    plan the dialog is given for each, which is also what a pick's worker makes."""
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, alice_says)
    bob = _trust(be, "Bob", 2, bob_says)
    dee = _trust(be, "Dee", 1, "- App menu: no\n")

    def plan(trust, picked_now=False):
        p = _plan(be)
        p["reviewers"] = [{"id": alice, "label": "Alice"}, {"id": bob, "label": "Bob"}, {"id": dee, "label": "Dee"}]
        p["reviewer"], p["reviewerKept"] = trust, be._install_settings(URL).get("optionsFrom")
        p["sandbox"]["ask"] = _asked(be, trust, picked_now)
        return p
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: plan(pick, True))
    return alice, bob, dee, plan


def test_a_plan_opened_over_an_open_sandbox_question_takes_the_question_away_with_the_plan_it_was_of(ui, be, monkeypatch):
    """P3-13: a second Install click's plan, arriving while the first app's sandbox question was up, became the
    dialog's, and the first app's question stayed on screen over it, its answers and Cancel doing nothing. The
    question goes with the plan it was of, as no answer (the dialog stays open on the new plan), and the new
    plan's own is asked. The same holds of the Sandbox settings dialog that took the questions' place."""
    from PySide6.QtCore import QObject
    alice, bob, dee, plan = _trusts_of_demo(be, monkeypatch)
    dlg = _dialog(ui, "install")
    ask = dlg.findChild(QObject, "sandboxChoice")
    less = [CURRENT, "Alice recommends"]
    other = dict(plan(bob), url="https://example.org/a/other", name="Other")
    # the opening question of Demo is up, and Other's plan comes
    _call(dlg, "openWith", plan(alice), False)
    assert _offered(ask) == less and _prop(dlg, "asking")["opening"] is True
    _call(dlg, "openWith", other, False)
    assert running(lambda: not ask.property("opened") and not ask.property("visible"), 5)[0], "Demo's question stayed over Other's dialog"
    assert dlg.property("opened") and _prop(dlg, "plan")["url"] == other["url"] and _prop(dlg, "asking") is None
    # a pick's question is up, and Other's plan comes
    _call(dlg, "openWith", plan(bob), False)
    _pick_trust(dlg, str(alice))
    assert _offered(ask) == less and _prop(dlg, "asking")["opening"] is False
    _call(dlg, "openWith", other, False)
    assert running(lambda: not ask.property("opened") and not ask.property("visible"), 5)[0]
    assert dlg.property("opened") and _prop(dlg, "plan")["url"] == other["url"] and _prop(dlg, "asking") is None
    # ...and a plan with a question of its own, over one that is up: its question is the one asked, and answered
    _call(dlg, "openWith", plan(bob), False)
    _pick_trust(dlg, str(alice))
    _call(dlg, "openWith", plan(alice), False)
    assert running(lambda: _offered(ask) == less, 5)[0] and _prop(dlg, "asking")["opening"] is True
    _choose(ask, "trust")
    assert running(lambda: not ask.property("opened"), 5)[0] and dlg.property("opened") and _prop(dlg, "sandboxPut")["template"] == "standard"
    dlg.close()


def test_a_pick_after_the_kind_was_changed_leaves_an_untouched_sandbox_card_on_the_kind_the_dialog_then_shows(ui, be, monkeypatch):
    """P3-12: a pick set the app's kind back to the plan's and put the card's template back over it. After
    "A command-line tool" and a pick the kind read "As the download shows" while the card's select still said
    Command-line tool, and Install sent the window app's default. An untouched card follows the kind the pick
    leaves; a card with a choice on it keeps the choice."""
    from PySide6.QtCore import QObject
    alice, bob, dee, plan = _trusts_of_demo(be, monkeypatch, alice_says="- Command link: no\n", bob_says="- Stable name: no\n")
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    dlg = _dialog(ui, "install")
    ask = dlg.findChild(QObject, "sandboxChoice")

    def card():
        return _prop(dlg, "appKindChoice"), _prop(dlg, "sandboxTpl"), bool(_prop(dlg, "sandboxTouched")), [list(c) for c in _prop(dlg, "sbxChips")]
    _call(dlg, "openWith", plan(bob), False)
    as_opened = card()
    by_kind = plan(bob)["sandbox"]["byKind"]
    assert as_opened[:3] == ("", by_kind["gui"]["template"], False) and by_kind["cli"]["template"] == "cli-tool" != by_kind["gui"]["template"]
    _pick(dlg, "kindSelect", "cli")
    assert card()[:3] == ("cli", "cli-tool", False)
    _pick_trust(dlg, str(dee))
    assert not ask.property("opened") and _prop(dlg, "plan")["reviewer"] == dee
    assert card() == as_opened, "the card's template stayed a command-line tool's after the pick set the kind back"
    _press(dlg, "save")
    assert installs[-1][2].get("sandbox") is None and not installs[-1][2].get("cliKind")
    # a template picked on the card is a choice: it stays across a pick, whatever the kind goes back to
    _call(dlg, "openWith", plan(bob), False)
    _pick(dlg, "kindSelect", "cli")
    _pick(dlg, "sandboxSelect", "media-player")
    _pick_trust(dlg, str(alice))
    assert card()[:3] == ("", "media-player", True)
    _press(dlg, "save")
    assert installs[-1][2]["sandbox"] == {"template": "media-player", "overrides": {}} and installs[-1][2]["optionsFrom"] == alice


def test_a_picked_trust_whose_plan_cant_be_made_is_said_under_the_picker_and_the_dialog_stays_as_it_was(ui, be, monkeypatch, caplog):
    """P3-14: a picked Trust's plan that came back with an error (the release's files couldn't be listed), or whose
    worker raised, was dropped without a word: the picker named the pick, then the Trust before again, and only
    the log said why. The dialog says it under the picker, in the backend's words (a code of wording's), the
    values stay the Trust's before, Install is released, and the next pick takes the line away."""
    from PySide6.QtCore import QObject
    alice, bob, dee, plan = _trusts_of_demo(be, monkeypatch)
    how = {"dee": "error"}

    def made(url, version, pick=None):
        if pick == dee and how["dee"] == "error":
            return {"url": URL, "error": "no download for Linux x86_64 in 1.0"}
        if pick == dee:
            raise RuntimeError("the worker's own")
        return plan(pick, True)
    monkeypatch.setattr(be, "_plan", made)
    dlg = _dialog(ui, "install")
    ask, select, save, line = (dlg.findChild(QObject, n) for n in ("sandboxChoice", "reviewerSelect", "save", "pickFailed"))

    def state():
        return (select.property("label"), _prop(dlg, "plan")["reviewer"], save.property("enabledButton"), line.property("visible"), line.property("text"))
    _call(dlg, "openWith", plan(bob), False)
    assert state() == ("Bob", bob, True, False, "")
    _pick_trust(dlg, str(dee))
    assert state() == ("Bob", bob, True, True, "Settings recommended by Dee not shown: no download for Linux x86_64 in 1.0 (pick it again)")
    how["dee"] = "raise"
    with caplog.at_level("ERROR"):
        _pick_trust(dlg, str(dee))
    assert state() == ("Bob", bob, True, True, "Settings recommended by Dee not shown: an unexpected error is in the log (pick it again)")
    assert [r.exc_info[0] for r in caplog.records if r.exc_info and "another Trust's recommendations" in r.getMessage()] == [RuntimeError]
    # the next pick takes the line away, and a plan that can be made is shown
    _pick_trust(dlg, str(alice))
    assert state()[3:] == (False, "") and ask.property("opened")
    _choose(ask, "current")
    assert state() == ("Alice", alice, True, False, "")
    # ...and so does the dialog opened again
    how["dee"] = "error"
    _pick_trust(dlg, str(dee))
    assert state()[3] is True
    _call(dlg, "openWith", plan(bob), False)
    assert state() == ("Bob", bob, True, False, "")
    dlg.close()
    # the line names the pick as the picker does, and a plan that was made has none
    assert be._pick_failed("", {}) == "Settings recommended by You not shown: the app is no longer in the catalog (pick it again)"
    assert be._pick_failed(str(bob), plan(bob)) == "" and be._pick_failed("9999", {"url": URL, "error": "x"}).startswith("Settings recommended by that Trust not shown: x")
    be.db.x("UPDATE trusts SET own=1 WHERE id=?", (dee,))
    assert be._pick_failed(str(dee), {"url": URL, "error": "x"}) == "Settings recommended by Your review not shown: x (pick it again)"
    be.db.x("UPDATE trusts SET own=0 WHERE id=?", (dee,))
    import reqdocs
    assert ("A pick whose values can't be shown (the release's files can't be listed just then) leaves the dialog as it was and says so under "
            "that line: \"Settings recommended by <Trust> not shown: <cause> (pick it again)\".") in " ".join(reqdocs.item("R4.9.2").split())


def test_the_sandbox_settings_dialogs_cards_chips_and_ok_lie_inside_it_whatever_the_length_of_a_name_or_a_path(ui, be):
    """P3-11 and P4-12, of the dialog that took the questions' place: a Trust's name and a folder's path are as long
    as their authors made them, and maybe one word. The questions' answers ran out of the dialog's left edge with
    two long names, and their words past its right edge. Here a card's title is broken inside a word where it must
    be, a chip keeps to its card, cut in the middle with the whole as its tip, and OK stays at the dialog's bottom,
    inside it, as "What changes" opens. Measured where each is drawn."""
    from PySide6.QtCore import QObject, QPointF
    from PySide6.QtQuick import QQuickItem
    from test_sandbox_ui_surfaces import _items
    dlg = _dialog(ui, "install")
    ask = dlg.findChild(QObject, "sandboxChoice")
    ok = ask.findChild(QObject, "sandboxOk")
    _call(dlg, "openWith", _plan(be), False)        # (the dialog is the install dialog's own, and is shown over it)
    name, folder = "Desk" + "k" * 146, "/home/jo/" + "deep" * 48
    chips = [["Standard", "shieldCheck", "ok"], [folder + " · read-only", "folder", "track"], ["Network", "globe", "track"]]
    cards = [{"key": "current", "title": "Your current settings", "chips": [["Strict · private home", "lock", "ok"], ["No network", "ban", "track"]]},
             {"key": "trust", "title": f"{name} recommends", "chips": chips, "adds": chips, "removes": [["Strict · private home", "lock", "ok"]]},
             {"key": "stricter", "title": f"{name} recommends stricter settings", "chips": chips[:1], "adds": [], "removes": chips[1:]}]
    _call(ask, "ask", cards, {"changes": "What changes", "adds": "Adds", "removes": "Removes"})
    assert running(lambda: ask.property("opened"), 5)[0]

    def shown(name):
        return [o for o in _items(ask) if isinstance(o, QQuickItem) and o.objectName() == name and o.isVisible()]

    def box(o):                         # where an item is drawn, in the window
        at = o.mapToScene(QPointF(0, 0))
        return (at.x(), at.y(), at.x() + o.width(), at.y() + o.height())
    titles = lambda: shown("sandboxCardTitle")      # noqa: E731
    assert running(lambda: len(titles()) == 3 and all(o.width() > 0 for o in titles()) and titles()[1].property("lineCount") > 1, 60)[0], \
        "the cards' titles were never laid out"
    frame = box(ask.property("contentItem"))

    def inside(o, outer=None):
        a, b = box(o), outer or frame
        return b[0] - 1 <= a[0] and a[2] <= b[2] + 1 and b[1] - 1 <= a[1] and a[3] <= b[3] + 1
    card_items = [o for k in ("current", "trust", "stricter") for o in shown("sandboxCard-" + k)]
    assert len(card_items) == 3 and all(inside(c) for c in card_items)
    assert all(box(a)[3] <= box(b)[1] for a, b in zip(card_items, card_items[1:]))          # one under the other, apart
    for o in titles():
        assert o.property("contentWidth") <= o.width() + 1, (o.property("text")[:20], o.property("contentWidth"), o.width())
    # a chip that names the folder keeps to its card: cut in the middle, the whole path its tip; a short chip is as
    # wide as its words, with no tip
    pills = lambda: [o for o in shown("grantChip")]     # noqa: E731
    assert running(lambda: len(pills()) == 6 and all(o.width() > 0 for o in pills()), 60)[0], "the cards' chips were never laid out"
    [long_chip] = [o for o in pills() if o.property("text") == folder + " · read-only"]
    short_chip = next(o for o in pills() if o.property("text") == "Network")
    assert running(lambda: long_chip.property("cut") is True, 60)[0], long_chip.width()
    assert inside(long_chip, box(card_items[1])) and long_chip.property("tip") == folder + " · read-only"
    assert short_chip.property("cut") is False and short_chip.property("tip") == "" and short_chip.width() < card_items[1].width() / 2
    # OK is the dialog's one button, at its bottom, under the cards; off, since no card is picked
    assert inside(ok) and box(ok)[1] >= box(card_items[-1])[3] and ok.property("enabledButton") is False
    ok_before = box(ok)
    # "What changes" opens under the cards as a card is picked, and OK stays at the bottom, under the panel, in the dialog
    card_items[1].clicked.emit()
    panel = ask.findChild(QObject, "whatChanges")
    assert running(lambda: panel.property("visible") and panel.height() > 0 and len(pills()) == 10 and all(o.width() > 0 for o in pills()), 60)[0], \
        "the panel was never laid out"
    frame = box(ask.property("contentItem"))
    assert running(lambda: box(ok)[1] >= box(panel)[3], 60)[0], (box(ok), box(panel))
    assert inside(ok) and inside(panel) and box(panel)[1] >= box(card_items[-1])[3] and ok.property("enabledButton") is True
    assert box(ok)[1] > ok_before[1]                                                    # (it moved down with the dialog's bottom)
    in_panel = [o for o in _items(panel) if isinstance(o, QQuickItem) and o.objectName() == "grantChip" and o.isVisible()]
    assert len(in_panel) == 4 and all(inside(o, box(panel)) for o in in_panel)
    [cut] = [o for o in in_panel if o.property("text") == folder + " · read-only"]
    assert running(lambda: cut.property("cut") is True, 60)[0] and cut.property("tip") == folder + " · read-only"
    # a card with nothing under one of the groups shows the other alone
    card_items[2].clicked.emit()
    assert running(lambda: [o.property("text") for o in shown("changesGroupLabel")] == ["Removes"], 60)[0]
    # OK says the card picked, from where it stands now
    said = []
    ask.chose.connect(said.append)
    ok.clicked.emit()
    assert said == ["stricter"] and running(lambda: not ask.property("opened"), 5)[0]
    # ...which the mockups' table says as the requirement does
    import reqdocs
    rule = " ".join(reqdocs.item("R4.9.2").split())
    assert "**OK** stays at the dialog's bottom as the panel opens" in rule and "a chip longer than its card is cut in the middle, and shown whole as its tip" in rule
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "screenshots", "README.md"), encoding="utf-8") as f:
        rows = {line.split("|")[1].strip(" `"): line for line in f if line.startswith("| `C1")}
    for row in ("C14-sandbox-settings", "C15-sandbox-settings-stricter", "C16-sandbox-settings-others"):
        assert "**What changes**" in rows[row] and "**OK**" in rows[row] and "**Cancel**" not in rows[row] and "**Yes**" not in rows[row], row
    assert "**Other trusts recommend stricter settings**" in rows["C16-sandbox-settings-others"]
    # P4-12, the line under the picker that says a pick failed: it keeps to the dialog too
    dlg.setProperty("pickFailed", f"Settings recommended by {name} not shown: no download in {folder} (pick it again)")
    failed = dlg.findChild(QObject, "pickFailed")
    assert running(lambda: failed.property("visible") and failed.width() > 0 and failed.property("lineCount") > 1, 60)[0], "the pick-failed line was never laid out"
    assert failed.property("contentWidth") <= failed.width() + 1, (failed.property("contentWidth"), failed.width())
    dlg.close()


def test_the_pickers_own_you_entry_comes_back_to_the_apps_saved_options_and_keeps_what_they_kept(ui, be, monkeypatch):
    """P3-16: the picker's "You" entry had no test. Install options… opened on the app's own saved values shows
    "You" first in the list; a Trust picked there is named and kept by the answer; "You" picked again is the plan
    with no pick, named "You", and the answer keeps what the app's options kept before."""
    from PySide6.QtCore import QObject
    alice, bob, dee, plan = _trusts_of_demo(be, monkeypatch, alice_says="- Command link: no\n", bob_says="- Stable name: no\n")
    be._set_install_settings(URL, {"optionsFrom": bob, "appMenu": True, "commandLink": True, "stableName": True})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))

    def own_or(trust, picked_now=False):
        p = plan(trust, picked_now)
        p["valuesOwn"] = trust is None
        if trust is None:
            p["reviewer"] = bob
        return p
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: own_or(pick, True))
    dlg = _dialog(ui, "install")
    select = dlg.findChild(QObject, "reviewerSelect")

    def shown():
        return select.property("label"), [list(o) for o in _prop(select, "options")][0], bool(_prop(dlg, "picked")), _prop(dlg, "keptPick")
    _call(dlg, "openWith", own_or(None), True)
    assert shown() == ("You", ["", "You"], False, bob)
    _pick(dlg, "reviewerSelect", str(alice))
    assert _prop(dlg, "picking")["trust"] == str(alice) and select.property("label") == "Alice"
    from test_backend import wait
    assert wait(lambda: _prop(dlg, "picking") is None, 60), "Alice's plan didn't come"
    assert shown() == ("Alice", ["", "You"], True, alice)
    _pick(dlg, "reviewerSelect", "")                # the entry itself, as a click on it in the list sends it
    assert _prop(dlg, "picking")["trust"] == "" and select.property("label") == "You"
    assert wait(lambda: _prop(dlg, "picking") is None, 60), "the plan with no pick didn't come"
    assert shown() == ("You", ["", "You"], False, bob)
    _press(dlg, "save")
    assert be._install_settings(URL)["optionsFrom"] == bob
    # a dialog opened on a Trust's values (a first install) has no "You" to come back to
    be._set_install_settings(URL, {})
    _call(dlg, "openWith", own_or(alice), False)
    assert shown()[:2] == ("Alice", [str(alice), "Alice"])
    dlg.close()


def test_the_tours_step_on_the_install_dialog_chooses_the_card_of_its_kind_and_names_the_choice_whose_tip_shows(ui, be):
    """P3-10: the tour's hook chose W07's card and showed its tooltip by two lines of Main.qml that ran in no test
    off Windows. They are the dialog's own tourShow now, which the hook calls with the step's installCard and
    scopeTip: the card of that kind is chosen as a click chooses it, whichever place it has; a kind the plan
    has no card of chooses its first card, and none named leaves the choice; and the choice named is the one
    whose tooltip shows
    (tests/test_backend.py holds that on the real plan of an installer, in a real window)."""
    dlg = _dialog(ui, "install")
    plan = _plan(be)
    plan["cards"] = [dict(plan["cards"][0]), {"channel": "release", "category": "portable", "kind": "tarball", "label": "Tarball"},
                     {"channel": "release", "category": "system", "kind": "deb", "label": "Debian package"}]
    _call(dlg, "openWith", plan, False)
    assert (_prop(dlg, "sel"), _prop(dlg, "cur")["kind"], _prop(dlg, "scopeTipFor")) == (0, "appimage", "")
    for kind, tip, sel in (("deb", "me", 2), ("tarball", "", 1), ("", "everyone", 1), ("exe", "", 0), ("appimage", "me", 0)):
        _call(dlg, "tourShow", kind, tip)
        assert (_prop(dlg, "sel"), _prop(dlg, "cur")["kind"], _prop(dlg, "scopeTipFor")) == (sel, plan["cards"][sel]["kind"], tip), (kind, tip)
    dlg.close()


def test_the_install_dialog_names_who_says_the_app_updates_itself_only_where_a_trust_says_it_does(ui, be):
    """The owner's question Q3-12 (A), P3-22's first case: where the Trust whose recommendations apply says
    `- Auto update: no`, the dialog drew "Amy says it updates itself" under the box her "no" had left unticked.
    The line is drawn only where a Trust says yes; a "no" is the unticked box alone, and the user's own answer
    has no line."""
    from PySide6.QtCore import QObject
    dlg = _dialog(ui, "install")
    line = dlg.findChild(QObject, "updatesItselfBy")
    for says, by, drawn in ((True, "Amy", True), (False, "Amy", False), (True, "you", False), (False, "you", False), (False, "", False)):
        plan = _plan(be)
        plan["autoUpdate"], plan["autoUpdateBy"] = says, by
        _call(dlg, "openWith", plan, False)
        assert (bool(_prop(dlg, "autoUpdate")), line.property("visible")) == (says, drawn), (says, by)
        assert not drawn or line.property("text") == "Amy says it updates itself"
        dlg.close()


# "Customize…" after a card chosen in the Sandbox settings dialog (an answered question, when #1107's round 2 found it): the Sandbox dialog opened from the card's
# template alone, so a suggestion of "Standard, without the network, with ~/Notes" opened as plain Standard, and
# its Save replaced the card's settings with that. It opens on what the card shows.
def test_customize_after_a_chosen_sandbox_card_opens_the_sandbox_dialog_on_what_the_card_shows(ui, be, monkeypatch):
    from PySide6.QtCore import QObject
    from test_sandbox_ui_surfaces import _seen
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    installs = []
    monkeypatch.setattr(be, "_install", lambda *a, **k: installs.append(a))
    os.makedirs(os.path.join(be.locations["home"], "Notes"), exist_ok=True)
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, "- Sandbox (linux): standard\n- Sandbox network (linux): no\n- Sandbox folders (linux): +~/Notes\n")
    bob = _trust(be, "Bob", 2, "- Sandbox (linux): strict\n")

    def plan(trust, picked_now=False):
        p = _plan(be)
        p["reviewers"] = [{"id": alice, "label": "Alice"}, {"id": bob, "label": "Bob"}]
        p["reviewer"], p["reviewerKept"] = trust, be._install_settings(URL).get("optionsFrom")
        p["sandbox"]["ask"] = _asked(be, trust, picked_now)
        return p
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: plan(pick, True))
    dlg, sandbox_dlg = _dialog(ui, "install"), _dialog(ui, "sandbox")
    ask = dlg.findChild(QObject, "sandboxChoice")
    # the harness's two dialogs, joined as Main.qml joins them
    with open(os.path.join(os.path.dirname(__file__), "..", "src", "appkata", "qml", "Main.qml"), encoding="utf-8") as f:
        assert "InstallDialog { id: installDialog; onOpenSandbox: (url, tpl, put) => sandboxDialog.openWith(url, tpl, put) }" in f.read()
    opened = []

    def open_sandbox(url, tpl, put):
        put = put.toVariant() if hasattr(put, "toVariant") else put
        opened.append((url, tpl, put))
        _call(sandbox_dlg, "openWith", url, tpl, put)
    dlg.openSandbox.connect(open_sandbox)
    sandbox_dlg.saved.connect(lambda url: _call(dlg, "sandboxSaved", url))

    theirs = sb.grants_from_config(_asked(be, alice, picked_now=True)["trust"]["config"])
    assert sb.normalize(theirs)["network"] is False and "~/Notes" in sb.normalize(theirs)["folders"]
    assert sb.normalize(sb.resolve_template("standard"))["network"] is True
    # opened on Bob, whose sandbox is the strictest; Alice picked, "Alice recommends": her suggestion is on the card
    _call(dlg, "openWith", plan(bob), False)
    _pick_trust(dlg, str(alice))
    _choose(ask, "trust")
    put = _prop(dlg, "sandboxPut")
    assert put["template"] == "standard" and put["customized"] is True and sb.normalize(put["grants"]) == sb.normalize(theirs)
    card_chips = [c[0] for c in _prop(dlg, "sbxChips")]
    assert "~/Notes" in card_chips, card_chips
    # Customize…: the Sandbox dialog is on Standard with her changes, as the card shows, not on plain Standard
    _call(dlg, "customize")
    assert opened[-1][:2] == (URL, "standard") and opened[-1][2]["config"] == put["config"]
    assert sandbox_dlg.property("opened") and _prop(sandbox_dlg, "tpl") == "standard" and _prop(sandbox_dlg, "customized") is True
    shown = _prop(sandbox_dlg, "gs")
    assert sb.normalize(shown) == sb.normalize(theirs), shown
    assert sb.normalize(shown) != sb.resolve_template("standard") and "· customized" in _seen(sandbox_dlg)
    # ...and its Save keeps them: the card then follows what was saved, and the answer stays with Install's
    _press(sandbox_dlg, "save")
    want = {"template": "standard", "overrides": sb.as_overrides("standard", theirs)}
    assert be._user_sandbox_config(URL) == want and want["overrides"]
    assert _prop(dlg, "sandboxPut") is None and "~/Notes" in [c[0] for c in _prop(dlg, "sbxChips")]
    _press(dlg, "save")
    assert installs[-1][2].get("sandbox") is None and installs[-1][2]["sandboxAnswered"] == plan(alice)["sandbox"]["ask"]["of"]
    assert be._user_sandbox_config(URL) == want
    be._set_install_settings(URL, {})
    # the strictest of the Trusts' on the card ("Bob recommends stricter settings", over a card on another
    # template): opened as those settings too
    _call(dlg, "openWith", plan(bob), False)
    _pick(dlg, "sandboxSelect", "online-app")
    _pick_trust(dlg, str(alice))
    _choose(ask, "stricter")
    _call(dlg, "customize")
    assert _prop(sandbox_dlg, "tpl") == "custom" and sb.level_of(_prop(sandbox_dlg, "gs")) == "strict"
    _call(sandbox_dlg, "close")
    # a Trust that suggests no sandbox, its card chosen: the dialog opens on Off
    _trust(be, "Alice", 3, "- Sandbox (linux): off\n")
    _call(dlg, "openWith", plan(bob), False)
    _pick_trust(dlg, str(alice))
    _choose(ask, "trust")
    assert _prop(dlg, "sandboxTpl") == "off"
    _call(dlg, "customize")
    assert _prop(sandbox_dlg, "tpl") == "off" and sb.level_of(_prop(sandbox_dlg, "gs")) == "off"
    _call(sandbox_dlg, "close")
    # with no answer on the card, the card's own template as before (and no settings with it)
    _call(dlg, "openWith", plan(bob), False)
    _pick(dlg, "sandboxSelect", "media-player")
    _call(dlg, "customize")
    assert opened[-1] == (URL, "media-player", None) and _prop(sandbox_dlg, "tpl") == "media-player" and not _prop(sandbox_dlg, "customized")
    _call(sandbox_dlg, "close")



# The owner's decision of Jan 1 (#1158): with a Trust picked (or the default), the dialog's channel cards are that
# Trust's. Where other Trusts link other channels, a link under the last card, "Show additional channels…"; clicked,
# the withheld cards take its place; and they are withheld again when the Trust changes.
def test_the_channels_other_trusts_link_wait_behind_a_link_and_are_withheld_again_at_a_pick(ui, be, monkeypatch):
    import reqdocs
    from PySide6.QtCore import QObject
    from PySide6.QtQuick import QQuickItem
    from test_sandbox_ui_surfaces import _click, _items, _seen
    monkeypatch.setattr(be, "_app", lambda url: {"url": URL, "name": "Demo", "installed": ""})
    sent = []
    monkeypatch.setattr(be, "installWith", lambda *a: sent.append(a))
    alice = be.db.one("SELECT id FROM trusts WHERE name='Alice'")["id"]
    _trust(be, "Alice", 3, "- App menu: no\n")
    bob = _trust(be, "Bob", 2, "- App menu: no\n")
    flathub = {"channel": "flatpak", "value": "org.example.Demo", "remote": "flathub", "label": "Flathub", "recommended": True, "recommendedBy": "Alice",
               "state": "matches", "verified": True, "updater": ""}
    appimage = {"channel": "release", "category": "portable", "kind": "appimage", "label": "AppImage", "name": "demo.AppImage", "recommended": False}
    other = {"channel": "flatpak", "value": "org.example.Other", "remote": "flathub", "label": "Flathub", "recommended": False, "linkedBy": "Bob",
             "linkedSays": "Recommended by Bob", "state": "unchecked", "verified": None, "updater": ""}
    package = {"channel": "package", "value": "demo", "label": "Ubuntu package", "managerName": "apt", "distro": "Ubuntu", "recommended": False,
               "linkedBy": "Cy", "linkedSays": "Recommended by 2 other trusts", "state": "unchecked", "updater": ""}

    def plan(trust, more):
        return {"url": URL, "name": "Demo", "version": "1.0", "chosen": 0, "ask": True, "reasons": ["channels"], "cards": [flathub, appimage],
                "moreCards": more, "reviewers": [{"id": alice, "label": "Alice"}, {"id": bob, "label": "Bob"}], "reviewer": trust, "reviewerKept": None,
                "portable": {"appMenu": True, "commandLink": True, "stableName": True}, "sandbox": {"applicable": False}}
    monkeypatch.setattr(be, "_plan", lambda url, version, pick=None: plan(pick, [package]))        # (Bob picked: his own is no other channel)
    dlg = _dialog(ui, "install")
    link = dlg.findChild(QObject, "moreChannels")

    def cards():
        drawn = [a.parentItem() for a in _items(dlg) if a.objectName() == "cardArea" and isinstance(a, QQuickItem) and a.parentItem().isVisible()]
        return [(_prop(c, "c")["channel"], _prop(c, "c").get("value", "")) for c in sorted(drawn, key=lambda c: c.mapToScene(c.boundingRect().topLeft()).y())]

    def last_card_ends():
        drawn = [a.parentItem() for a in _items(dlg) if a.objectName() == "cardArea" and a.parentItem().isVisible()]
        return max(c.mapToScene(c.boundingRect().bottomLeft()).y() for c in drawn)
    own, withheld = [("flatpak", "org.example.Demo"), ("release", "")], [("flatpak", "org.example.Other"), ("package", "demo")]
    # no other Trust links another channel: no link
    _call(dlg, "openWith", plan(alice, []), False)
    assert running(lambda: cards() == own, 10)[0] and link.property("visible") is False and "Show additional channels…" not in _seen(dlg)
    dlg.close()
    # two do: the link, under the last card, and none of their cards
    _call(dlg, "openWith", plan(alice, [other, package]), False)
    assert running(lambda: cards() == own and link.property("visible") is True, 10)[0], cards()
    assert link.property("text") == "Show additional channels…" and "Recommended by Bob" not in _seen(dlg)
    assert running(lambda: link.mapToScene(link.boundingRect().topLeft()).y() >= last_card_ends(), 10)[0]
    assert _prop(dlg, "moreShown") is False and [c["value"] for c in _prop(dlg, "more")] == ["org.example.Other", "demo"]
    recommended = _seen(dlg).count("Recommended")         # (the one pill, of the Trust's own card)
    # clicked: the withheld cards in its place, after the Trust's own, each saying whose link it is; none is Recommended
    _click(ui, link)
    assert running(lambda: cards() == own + withheld, 10)[0], (cards(), _prop(dlg, "moreShown"))
    # (the owner's walk thru of Jan 1, item 6: "Recommended by <Trust>", or by how many; it said "Linked by <Trust>")
    assert link.property("visible") is False and {"Recommended by Bob", "Recommended by 2 other trusts"} <= set(_seen(dlg))
    assert not [t for t in _seen(dlg) if "Linked by" in t] and _seen(dlg).count("Recommended") == recommended > 0       # (and no badge of it)
    assert _prop(dlg, "sel") == 0                     # (the card chosen stays chosen)
    # ...and one of them can be chosen and installed, as the card it is
    dlg.setProperty("sel", 2)
    _press(dlg, "save")
    choice = sent[-1][1].toVariant()
    assert choice["channel"] == "flatpak" and choice["option"]["value"] == "org.example.Other" and choice["option"]["linkedBy"] == "Bob"
    # opened again: withheld again
    _call(dlg, "openWith", plan(alice, [other, package]), False)
    assert running(lambda: cards() == own and link.property("visible") is True, 10)[0]
    # shown, then another Trust picked: the link again, with that Trust's other channels behind it
    _click(ui, link)
    assert running(lambda: cards() == own + withheld, 10)[0]
    dlg.setProperty("sel", 3)
    _pick_trust(dlg, str(bob))
    assert running(lambda: _prop(dlg, "plan")["reviewer"] == bob and cards() == own and link.property("visible") is True, 10)[0], cards()
    assert _prop(dlg, "moreShown") is False and _prop(dlg, "sel") == 0
    _click(ui, link)
    assert running(lambda: cards() == own + withheld[1:], 10)[0]
    dlg.close()
    rule = " ".join(reqdocs.item("R4.9.2").split())
    assert ("a link under the last card: **Show additional channels…**. Clicked, it is replaced by a card for each such channel, which says "
            "\"Recommended by <Trust>\", or \"Recommended by 2 other trusts\" (their number) where several Trusts link it, and never has "
            "the **Recommended** badge; a channel several Trusts link has one card.") in rule
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        code = f.read()
    assert "Linked by" not in code and 'text: "Show additional channels…"' in code       # (the link's words are the component's own label)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "screenshots", "README.md"), encoding="utf-8") as f:
        [row] = [line for line in f if line.startswith("| `C17-install-more-channels`")]
    assert '"Recommended by <Trust>"' in row and "Linked by" not in row
    assert 'The cards are withheld again, behind the link, when another Trust is picked in "Settings recommended by".' in rule
    assert "a channel only another Trust links waits behind **Show additional channels…** (R4.9.2)" in " ".join(reqdocs.item("R16.3.1").split())
