"""The App log's level is a setting (R14.6): Info, the default, or Debug, which also keeps the debug lines,
AppKata's own and Qt's.

Why it is there: the level was Info for every process, fixed as the log was set up (`applog.setup`), and once
main()'s handler for Qt's messages is in, Qt's debug lines go to the App log and nowhere else. So an installed build
could show none of them, `QSG_INFO=1`'s among them, which say what its window is drawn with: U64's Windows VM runs
needed a build made for the purpose to read them.

What is held here is the one fact, from each side that could let it go: the level a setting names, that Settings'
choice is stored and holds at once for the AppKata that runs, that a start sets what is stored before its first
line as the one AppKata and that one that only hands over reads no setting, that a message of Qt's own, through main()'s own handler, is kept at Debug and not at Info, and that Settings
has the control, with Info chosen until another is.
"""

import json
import logging
import os
import re
import subprocess
import sys

import pytest

from appkata_core import applog
from test_dialog_contract import qapp                   # noqa: F401
from test_sandbox_backend import be                    # noqa: F401

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# a line of the App log (applog.LINE), in its parts: the process, the level, the logger and the words
LINE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \[(\d+)\] ([A-Z]+) +([\w.-]+): (.*)")


def _lines(folder):
    """The App log in `folder`, previous file first: (level, logger, words) of each line. A message of several
    lines (Qt has them) is one, its later lines with its words."""
    found = []
    for name in (applog.PREVIOUS, applog.CURRENT):
        path = os.path.join(str(folder), name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f.read().splitlines():
                    begins = LINE.fullmatch(line)
                    if begins:
                        found.append(begins.group(2, 3, 4))
                    else:
                        assert found, line
                        found[-1] = (*found[-1][:2], found[-1][2] + "\n" + line)
    return found


@pytest.fixture
def app_log(tmp_path, monkeypatch):
    """The App log as a start sets it up, in the test's folder: called, it gives the lines written so far. The
    root logger gets back the level it had, and loses the handler."""
    monkeypatch.setenv("APPKATA_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(applog, "_handler", None)
    root = logging.getLogger()
    level = root.level
    handler = applog.setup()
    yield lambda: _lines(tmp_path / "logs")
    root.removeHandler(handler)
    handler.close()
    root.setLevel(level)


def test_a_setting_names_debug_only_by_its_own_word_and_anything_else_is_info():
    assert (applog.INFO, applog.DEBUG) == ("info", "debug") and applog.LEVELS == {"info": logging.INFO, "debug": logging.DEBUG}
    assert applog.level_of("debug") == "debug"
    # nothing stored, the default, and what only a settings file written by hand holds
    for stored in (None, "", "info", "Debug", "DEBUG", "verbose", 10, True, ["debug"], {"debug": 1}):
        assert applog.level_of(stored) == "info", stored


def test_the_log_is_set_up_at_info_and_a_level_set_holds_from_the_next_line(app_log):
    made = logging.getLogger("appkata.made-by-this-test")
    assert applog.level() == "info" and logging.getLogger().level == logging.INFO
    made.debug("one")
    assert applog.set_level("debug") == "debug" == applog.level() and logging.getLogger().level == logging.DEBUG
    made.debug("two")
    assert applog.set_level("nothing of the kind") == "info" == applog.level() and logging.getLogger().level == logging.INFO
    made.debug("three")
    made.info("four")
    # a level set says nothing by itself (a start's: `started` says it): only what was written at it is there
    assert app_log() == [("DEBUG", "appkata.made-by-this-test", "two"), ("INFO", "appkata.made-by-this-test", "four")]


def test_the_line_that_says_the_level_is_made_from_its_code_and_written_at_info(app_log):
    from appkata_core import wording
    assert applog.LEVEL_SAID == "app-log-level"
    assert [wording.say(applog.LEVEL_SAID, level=name) for name in ("debug", "info")] == ["App log level: Debug", "App log level: Info"]
    applog.set_level("debug", said=True)
    applog.set_level("debug", said=True)            # no change, and no line
    applog.set_level("info", said=True)
    applog.set_level("info", said=True)
    # at Info both, which either level keeps: the one that says the debug lines stop is written after they have
    assert app_log() == [("INFO", "appkata", "App log level: Debug"), ("INFO", "appkata", "App log level: Info")]


def test_a_start_at_debug_says_so_after_its_start_line_and_one_at_info_says_only_that_it_started(app_log):
    applog.started()
    applog.set_level("debug")
    applog.started()
    said = [words for _, _, words in app_log()]
    assert len(said) == 3 and said[0].startswith("AppKata started (pid ") and said[1].startswith("AppKata started (pid ")
    assert said[2] == "App log level: Debug" and all(level == "INFO" and logger == "appkata" for level, logger, _ in app_log())


def test_the_level_chosen_in_settings_is_stored_and_holds_at_once_with_a_line_that_says_so(be, app_log):
    from appkata import prefs
    made = logging.getLogger("appkata.made-by-this-test")
    changed = []
    be.prefsChanged.connect(lambda: changed.append(dict(be.prefs)["appLogLevel"]))
    assert prefs.DEFAULTS["appLogLevel"] == "info" == be.prefs["appLogLevel"] == applog.level()
    made.debug("one, at Info")
    be.setPref("appLogLevel", "debug")               # as Settings' control does
    made.debug("two, at Debug")
    # stored with the other settings, and the level of the process that runs, at once
    assert be.prefs["appLogLevel"] == "debug" == prefs.load()["appLogLevel"] == applog.level() and changed == ["debug"]
    with open(prefs._path(), encoding="utf-8") as f:
        assert json.load(f)["appLogLevel"] == "debug"
    be.setPref("appLogLevel", "debug")               # chosen again: nothing changes, and no line says it did
    be.setPref("appLogLevel", "info")
    made.debug("three, at Info again")
    assert be.prefs["appLogLevel"] == "info" == prefs.load()["appLogLevel"] == applog.level()
    assert app_log() == [("INFO", "appkata", "App log level: Debug"), ("DEBUG", "appkata.made-by-this-test", "two, at Debug"),
                         ("INFO", "appkata", "App log level: Info")]
    # what is no level is stored as the default, never as it came
    be.setPref("appLogLevel", "verbose")
    assert be.prefs["appLogLevel"] == "info" == prefs.load()["appLogLevel"] == applog.level()


def test_settings_shows_the_app_logs_level_info_by_default_and_a_choice_there_is_the_levels_at_once(qapp, be, app_log):
    """The real dialog, offscreen, against the real Backend and the real log: the row in the Data group, its control
    with the two levels and the one that holds, and a choice made in it."""
    from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, Qt, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; SettingsDialog { objectName: "settings" } }',
                    QUrl.fromLocalFile(os.path.join(HERE, "tests", "settings-app-log-level.qml")))
    assert engine.rootObjects(), "Settings did not load"
    root = engine.rootObjects()[0]

    def plain(value):
        return value.toVariant() if hasattr(value, "toVariant") else value

    try:
        dlg = root.findChild(QObject, "settings")
        QMetaObject.invokeMethod(dlg, "show")                       # as Main.qml opens Settings
        control = dlg.findChild(QObject, "appLogLevel")
        assert control is not None and control.property("visible"), "Settings has no control for the App log's level"
        # the two levels, and Info, the default, the one that holds
        assert plain(control.property("options")) == [["info", "Info"], ["debug", "Debug"]] and control.property("label") == "Info"
        # its row, a setting's as every other is (a name and a hint left, the control right), in the Data group under the log's own
        rows = {o.property("label"): o for o in dlg.findChildren(QObject) if isinstance(o.property("label"), str) and isinstance(o.property("hint"), str)}
        row = rows["App log level"]
        assert control.parentItem().parentItem() is row and row.property("visible") and "Debug" in row.property("hint")
        assert rows["App log"].property("y") < row.property("y") < rows["Import and export"].property("y")
        shown = [o.property("text") for o in row.findChildren(QObject) if isinstance(o.property("text"), str)]
        assert shown[:2] == ["App log level", row.property("hint")] and "Info" in shown and "Debug" not in shown

        def pick(key):              # as the control's menu does for the item clicked
            assert QMetaObject.invokeMethod(control, "picked", Qt.ConnectionType.DirectConnection, Q_ARG("QString", key))

        pick("debug")
        assert be.prefs["appLogLevel"] == "debug" == applog.level() and control.property("label") == "Debug"
        pick("info")
        assert be.prefs["appLogLevel"] == "info" == applog.level() and control.property("label") == "Info"
        assert app_log() == [("INFO", "appkata", "App log level: Debug"), ("INFO", "appkata", "App log level: Info")]
        # what is stored and no level shows as what it is taken for (applog.level_of)
        be._prefs["appLogLevel"] = "verbose"
        be.prefsChanged.emit()
        assert control.property("label") == "Info"
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def _wait(done, seconds=120.0):
    """Run the event loop until done() holds, and say whether it did (the deadline is for a busy machine)."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop, poll = QEventLoop(), QTimer()
    poll.timeout.connect(lambda: done() and loop.quit())
    poll.start(5)
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
    poll.stop()
    return bool(done())


def test_the_level_is_this_computers_own_neither_exported_nor_taken_from_a_file(qapp, be, app_log, tmp_path, monkeypatch):
    """R11.2. The class is a level stored that isn't the one that holds: only a start and Settings set it
    (applog.set_level), so an import, which writes the settings it brings straight into the settings file, brings
    none, and an export, which another computer's import reads, holds none."""
    from appkata import prefs
    from appkata_core import sync, transfer
    assert {"reviewPath", "appLogLevel"} <= transfer.SKIP_PREFS         # (the table's sort: tests/test_settings.py has them all)
    assert transfer.export(be.db, {"theme": "dark", "appLogLevel": "debug", "reviewPath": "/home/me/AppKata.md"})["settings"] == {"theme": "dark"}
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None, **k: None)        # (the sync after an import: no Source, nothing asked)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append(kind))
    be.setPref("appLogLevel", "debug")
    be.setPref("theme", "dark")
    be.exportTo(str(tmp_path / "export.json"))                  # the real export, of the real settings
    assert _wait(lambda: toasts) and toasts == ["info"], toasts
    with open(tmp_path / "export.json", encoding="utf-8") as f:
        exported = json.load(f)["settings"]
    assert exported["theme"] == "dark" and "appLogLevel" not in exported and "reviewPath" not in exported
    # a file that names a level all the same (one written by hand) changes neither what is stored nor what holds,
    # and its other settings are taken as before
    for mine, theirs, theme in (("debug", "info", "light"), ("info", "debug", "dark")):
        be.setPref("appLogLevel", mine)
        file = tmp_path / f"{theirs}.json"
        file.write_text(json.dumps({"format": "appkata-export", "version": 1, "sources": [], "trusts": [],
                                    "settings": {"appLogLevel": theirs, "theme": theme}}), encoding="utf-8")
        del toasts[:]
        be.importFrom(str(file))
        assert _wait(lambda: toasts) and toasts == ["info"], toasts
        assert be.prefs["theme"] == theme == prefs.load()["theme"]
        assert be.prefs["appLogLevel"] == mine == prefs.load()["appLogLevel"] == applog.level()
    # ...and no line of the log says a level changed but Settings' own two
    assert [words for _, logger, words in app_log() if logger == "appkata" and words.startswith("App log level")] == [
        "App log level: Debug", "App log level: Info"]


# A start, as a process of its own: main() itself, to where it asks who is there (one_at_a_time) and to where it
# listens, as tests/test_backend.py's starts are made. By then main()'s own handler for Qt's messages is in, and Qt
# speaks through it: a debug line in Qt's default category and one in a category of its own, as `QSG_INFO=1`'s are.
# Then Settings' choice is made, on a real Backend, and Qt speaks again.
_A_START = '''
import logging
import sys
from PySide6.QtCore import QLoggingCategory, qCDebug, qDebug, qWarning
from appkata import app, single
from appkata import prefs
how, then = sys.argv[2], sys.argv[3]
reads, load = [], prefs.load
prefs.load = lambda *a, **k: reads.append(1) or load(*a, **k)
def asks(a, link):                      # in one_at_a_time's place: the start's own lines from before it knows which start it is
    logging.getLogger("appkata").debug("a debug line of the start's own, made by this test")
    logging.getLogger("appkata").info("a line of the start's own, made by this test")
    print("settings read before the start knows which it is:", len(reads), flush=True)
    return 0 if how == "hands over" else None
def listens():                          # in listen's place: the one AppKata, with main()'s handler in
    category = QLoggingCategory("made.by.this.test")
    qDebug("a debug line of Qt's at the level stored, made by this test")
    qCDebug(category, "a debug line of a category of Qt's at the level stored, made by this test")
    if then:
        from appkata.backend import Backend
        backend = Backend(heal=False)
        backend.setPref("appLogLevel", then)
        qDebug("a debug line of Qt's after the change, made by this test")
        qCDebug(category, "a debug line of a category of Qt's after the change, made by this test")
    qWarning("a warning of Qt's, made by this test")
    print("the one AppKata", flush=True)
    sys.exit(0)
app.one_at_a_time, single.listen = asks, listens
sys.exit(app.main(["--data-dir", sys.argv[1]]))
'''
_OWN = ("INFO", "appkata", "a line of the start's own, made by this test")       # ...and never its debug line
_STORED = [("DEBUG", "appkata.qt", "a debug line of Qt's at the level stored, made by this test"),
           ("DEBUG", "appkata.qt", "a debug line of a category of Qt's at the level stored, made by this test")]
_CHANGED = [("DEBUG", "appkata.qt", "a debug line of Qt's after the change, made by this test"),
            ("DEBUG", "appkata.qt", "a debug line of a category of Qt's after the change, made by this test")]
_WARNING = ("WARNING", "appkata.qt", "a warning of Qt's, made by this test")
_DEBUG, _INFO = ("INFO", "appkata", "App log level: Debug"), ("INFO", "appkata", "App log level: Info")


@pytest.mark.parametrize("stored, how, then, lines", [
    # Debug is stored: the level is set once the start is the one AppKata, before it says it started, it says so in
    # the next line, and Qt's debug lines are kept, until Info is chosen, from where they aren't. What the start
    # wrote before it knew which start it is was at Info.
    ({"appLogLevel": "debug"}, "the first", "info", [_OWN, "started", _DEBUG, *_STORED, _INFO, _WARNING]),
    # nothing is stored, as on a first start: Info, as it always was, until Debug is chosen, from where they are kept
    (None, "the first", "debug", [_OWN, "started", _DEBUG, *_CHANGED, _WARNING]),
    ({"appLogLevel": "info"}, "the first", "", [_OWN, "started", _WARNING]),
    # a settings file written by hand: what is no level is Info
    ({"appLogLevel": "verbose"}, "the first", "", [_OWN, "started", _WARNING]),
    ({"appLogLevel": 10}, "the first", "", [_OWN, "started", _WARNING]),
    # a start that only hands over reads no setting: it writes at Info whatever is stored, and nothing of a level
    ({"appLogLevel": "debug"}, "hands over", "", [_OWN]),
], ids=["debug stored, then info", "nothing stored, then debug", "info stored", "no level stored", "a number stored", "debug stored, handed over"])
def test_a_start_sets_the_level_stored_once_it_is_the_one_appkata_and_one_that_hands_over_reads_no_setting(tmp_path, stored, how, then, lines):
    home, data = tmp_path / "home", tmp_path / "data"
    home.mkdir()
    data.mkdir()
    if stored is not None:
        (data / "gui.json").write_text(json.dumps({"theme": "dark", **stored}), encoding="utf-8")
    # a home of the start's own, as its data folder is: nothing of this machine's user
    env = {name: value for name, value in os.environ.items() if not name.startswith("XDG_") and name not in ("APPKATA_LOG_DIR", "QT_LOGGING_RULES")}
    env.update(PYTHONPATH=os.pathsep.join(p for p in sys.path if p), HOME=str(home), LOCALAPPDATA=str(home / "Local"), APPKATA_DATA=str(data),
               QT_QPA_PLATFORM="offscreen")
    # (the deadline is for a busy machine: the start ends in a second or two)
    ran = subprocess.run([sys.executable, "-B", "-c", _A_START, str(data), how, then], env=env, cwd=HERE, capture_output=True, text=True, timeout=300)
    # P1-1: no start has read the settings file by the time it asks who is there, so one that hands over never does
    assert ran.returncode == 0 and ran.stdout.strip().splitlines() == ["settings read before the start knows which it is: 0"] + (
        [] if how == "hands over" else ["the one AppKata"]), (ran.returncode, ran.stdout, ran.stderr[-2000:])
    logged = _lines(data / "logs")
    kept = ["started" if words.startswith("AppKata started (pid ") and (level, logger) == ("INFO", "appkata") else (level, logger, words)
            for level, logger, words in logged]
    # every line there is, in its order: so "AppKata started" is followed by the level only at Debug, and a line of
    # the level stands where the level changed
    assert kept == lines, logged
    # Qt's debug lines go to the App log alone, and what Qt warns of to stderr too, as before
    assert "debug line" not in ran.stderr and ran.stderr.count("made by this test") == (how != "hands over")
    # the choice made in the start is the one the next start finds
    if then:
        assert json.loads((data / "gui.json").read_text(encoding="utf-8"))["appLogLevel"] == then


# What the setting is for (R14.6.1), on the real start: AppKata itself as a process of its own, at Debug, with
# `QSG_INFO=1` in its environment, its window drawn offscreen. Qt's "null" graphics backend runs Qt Quick's own
# renderer and needs no graphics card (the offscreen platform draws in software unless a backend is asked for by
# name), so what Qt Quick says of how the window is drawn is said here as an installed build says it, and it has
# to be in the App log: before the setting it was written nowhere. The Windows VM has the same check with
# Direct3D's name in the line.
def test_a_start_at_debug_with_qsg_info_writes_what_its_window_is_drawn_with_to_the_app_log(tmp_path):
    import time
    home, data = tmp_path / "home", tmp_path / "data"
    home.mkdir()
    data.mkdir()
    (data / "gui.json").write_text(json.dumps({"appLogLevel": "debug"}), encoding="utf-8")
    # a home of the start's own, and no forge to reach: the start asks the network nothing this test waits for
    env = {name: value for name, value in os.environ.items() if not name.startswith("XDG_") and name not in ("APPKATA_LOG_DIR", "QT_LOGGING_RULES")}
    env.update(PYTHONPATH=os.pathsep.join(p for p in sys.path if p), HOME=str(home), LOCALAPPDATA=str(home / "Local"), APPKATA_DATA=str(data), QT_QPA_PLATFORM="offscreen",
               QSG_INFO="1", QT_QUICK_BACKEND="rhi", QSG_RHI_BACKEND="null", http_proxy="http://127.0.0.1:9", https_proxy="http://127.0.0.1:9")

    def drawn_with():
        return [words.splitlines()[0] for level, logger, words in _lines(data / "logs")
                if (level, logger) == ("DEBUG", "appkata.qt") and words.startswith("Creating QRhi with backend ")]

    with open(tmp_path / "stdout.txt", "w") as out, open(tmp_path / "stderr.txt", "w") as err:
        ran = subprocess.Popen([sys.executable, "-B", "-m", "appkata.app", "--data-dir", str(data)], env=env, cwd=HERE, stdout=out, stderr=err)
        try:
            deadline = time.monotonic() + 300         # for a busy machine: the window is drawn in a second or two
            while not drawn_with() and ran.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:
            ran.kill()
            ran.wait()
    said = (tmp_path / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    assert len(drawn_with()) == 1 and drawn_with()[0].startswith("Creating QRhi with backend Null for window "), (
        "the start never wrote what Qt Quick draws its window with to the App log", ran.returncode, _lines(data / "logs")[-20:], said[-2000:])
    # ...after it said it started, and that its level is Debug; and to the App log alone
    words = [words.splitlines()[0] for _, _, words in _lines(data / "logs")]
    started = next(i for i, line in enumerate(words) if line.startswith("AppKata started (pid "))
    assert words[started + 1] == "App log level: Debug" and started + 1 < words.index(drawn_with()[0])
    assert "Creating QRhi" not in said


def test_the_requirements_say_the_setting_as_it_is_built():
    """R14.6, R11.1.8 and R11.2, each sentence held to what it is said of: the two values and the default, when the
    level applies, the log's line, the control's own words, what an export and an import do, and the two files' room."""
    import reqdocs
    from appkata import prefs
    from appkata_core import transfer, wording
    said = {rid: " ".join(reqdocs.item(rid).split()) for rid in ("R14.6", "R14.6.1", "R14.6.2", "R14.6.3", "R14.6.4", "R11.1.8", "R11.2")}
    assert "with two values: **Info**, the default, and **Debug**." in said["R14.6"] and prefs.DEFAULTS["appLogLevel"] == applog.INFO
    assert "as `info` or `debug`; a stored value that is neither is Info." in said["R14.6.2"] and set(applog.LEVELS) == {"info", "debug"}
    assert ("It applies at once to the AppKata that is running, and at each start once the start is the one AppKata (R1.9), before its "
            "\"AppKata started\" (R14.2). A start that hands over to the running AppKata reads no setting, and writes what it has to say at "
            "Info. A save of the settings that fails is a line of the log.") in said["R14.6.2"]
    assert "At Debug it also keeps the debug lines: AppKata's own, and Qt's from the moment Qt's messages go to the App log (R14.2)." in said["R14.6.1"]
    # the log's line, in the table's words
    for name in applog.LEVELS:
        assert f'"{wording.say(applog.LEVEL_SAID, level=name)}"' in said["R14.6.3"], name
    # the control: its row's name, its two values and its hint are the dialog's own
    with open(os.path.join(HERE, "src", "appkata", "qml", "SettingsDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    row = re.search(r'SettingRow \{ label: "App log level"; hint: "([^"]+)"\s*Select \{[^}]*options: \[\["info", "Info"\], \["debug", "Debug"\]\]', qml)
    assert row and "- **App log level** (R14.6): a select with **Info**, the default, and **Debug**." in said["R11.1.8"]
    assert f'"{row[1]}"' in said["R11.1.8"]
    # this computer's own: in no export, and taken from no file
    assert "appLogLevel" in transfer.SKIP_PREFS
    assert ("neither are the settings that are this computer's own: the review file path, the install folders (for me and for everyone), "
            "the command links folder, the App log's level (R14.6)") in said["R11.2"]
    assert "An import takes none of these from a file: each stays as it is on this computer." in said["R11.2"]
    assert "an export holds none, and an import takes none (R11.2)" in said["R14.6.2"]
    # the two files' room, between one file's limit and two, in lines of 133 bytes, which is what a line was with every
    # category of Qt's on (25,374 lines in 3,363,758 bytes, measured for this unit); and a day's lines, one every six
    # seconds, are fewer than one file holds
    assert applog.LIMIT == 2 * 1024 * 1024 and "The two files hold the newest 2 to 4 MB, about 15,000 to 30,000 lines." in said["R14.6.4"]
    assert 15000 <= applog.LIMIT // 133 < 16000 and 30000 <= 2 * applog.LIMIT // 133 < 32000
    assert "fewer than about 15,000 of them, one every six seconds" in said["R14.6.4"] and 24 * 3600 // 6 < applog.LIMIT // 133


def test_the_mockups_data_group_has_the_rows_settings_has_the_level_among_them():
    """#1079's review, P1-2. Settings and R11.1.8 gained the "App log level" row, and the Data group's mockup (X05),
    its renderer's row list and its description kept the group without it. How it slipped past: the renderer's
    texts that name the app are held to the window's (tests/test_backend.py, CR1 #1024), and nothing held its rows
    to the dialog's. The class is "a row of a Settings group that its mockup lacks, or words otherwise", so the
    Data group's rows are read from both, each with its hint, in order."""
    with open(os.path.join(HERE, "src", "appkata", "qml", "SettingsDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    with open(os.path.join(HERE, "screenshots", "src", "render.js"), encoding="utf-8") as f:
        js = f.read()
    # the dialog's rows from the Data group's heading to the dialog's end: the group is the last
    dialog = re.findall(r'SettingRow \{ label: "([^"]+)"; hint: "([^"]*)"', qml[qml.index('Section { id: secData; text: "DATA" }'):])
    # the renderer's, from its heading to the end of the list (a quote is written ’ there)
    listed = js[js.index("['section', 'DATA', 'data'],"):]
    mockup = [(name, hint.replace("’", "'")) for _, name, hint in re.findall(r"\['(info|select)', '([^']*)', '([^']*)'", listed[:listed.index("];")])]
    assert [name for name, _ in dialog] == ["Database", "App log", "App log level", "Import and export"]
    assert mockup == dialog
    # the level's row shows the default, as a select
    assert "['select', 'App log level', 'Debug also keeps debug lines, Qt’s among them, and fills the two files sooner.', 'Info']," in js
    # X05's description names it, and the screens that show the group are made from the list (the images are the renderer's)
    with open(os.path.join(HERE, "screenshots", "README.md"), encoding="utf-8") as f:
        described = next(line for line in f if line.startswith("| `X05-settings-data` |"))
    assert "the App log level, a select at Info (R14.6);" in described
    assert "['X05-settings-data', T => settingsDialog(T, 'relays'), ['dark']]," in js
