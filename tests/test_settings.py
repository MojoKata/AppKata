"""The settings' one table (appkata_core.settings; R11.1, R11.2), and every road a setting's value takes through it.

#1079's review, P1-3, P1-4 and P1-5. A setting's value was held to nothing: the settings file kept whatever was
written into it, an import wrote a file's settings into it as they came and applied none of them, and which
settings are this computer's own was a list of two in the export's module. How they slipped past: each road had its
own few lines (a start's read, `setPref`, the import's loop, the export's filter), and no test asked of any of them
what a value may be. The class is "a setting's value that got in by a road that doesn't check it, or apply it", so
there is one table, and what is held here is each road against it: the table itself, a start's read, a change in
Settings, an import and an export.
"""

import json
import logging
import os
import sqlite3

import pytest

from appkata_core import applog, audit, desktop, settings, sync, transfer
from test_app_log_level import _wait, app_log            # noqa: F401
from test_dialog_contract import qapp                   # noqa: F401
from test_sandbox_backend import be                    # noqa: F401

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = {"appLogLevel", "reviewPath", "installDir", "installDirEveryone", "commandDir", "selfInstallDeclined", "sandboxSetupDeclined"}


def test_every_setting_is_in_the_table_once_and_is_portable_or_this_computers_own():
    from appkata import prefs
    names = [setting.name for setting in settings.TABLE]
    assert len(names) == len(set(names)) == len(settings.SETTINGS) == 28
    assert set(prefs.DEFAULTS) == set(names) == set(settings.defaults())
    # each in exactly one of the two sets, and this computer's own are these
    assert settings.OWN | settings.PORTABLE == set(names) and not settings.OWN & settings.PORTABLE
    assert settings.OWN == OWN and transfer.SKIP_PREFS is settings.OWN
    assert {setting.name for setting in settings.TABLE if setting.own} == OWN
    # every default is a value its own setting takes, and is the one stored for it
    for setting in settings.TABLE:
        assert settings.checked(setting.name, settings.defaults()[setting.name]) == (prefs.DEFAULTS[setting.name], ""), setting.name
    assert prefs.DEFAULTS["syncHours"] == 6 and prefs.DEFAULTS["appLogLevel"] == "info" and prefs.DEFAULTS["includeDetails"] is None
    # the defaults are the caller's own: a list changed in one is changed in no other
    settings.defaults()["relays"].append("wss://made.by.this.test")
    assert settings.defaults()["relays"] == prefs.DEFAULTS["relays"] == list(settings.SETTINGS["relays"].default)


@pytest.mark.parametrize("name, taken, refused, fault", [
    ("notifications", [True, False], [None, 0, 1, "true", "", [], {}], "isn't true or false"),
    ("includeDetails", [True, False, None], [0, 1, "", "yes", []], "isn't true, false or null"),
    ("theme", ["system", "dark", "light"], ["Dark", "", None, 0, True, ["dark"], {"dark": 1}], "isn't one of system, dark, light"),
    ("sort", ["trust", "rating", "recent", "name"], ["stars", None, 1], "isn't one of trust, rating, recent, name"),
    ("installFor", ["me", "everyone"], ["all", None, True], "isn't one of me, everyone"),
    ("appLogLevel", ["info", "debug"], ["verbose", "Debug", 10, None], "isn't one of info, debug"),
    ("sandboxGuiDefault", ["strict", "standard", "off"], ["cli-tool", "", None], "isn't one of strict, standard, off"),
    ("sandboxCliDefault", ["cli-tool", "strict", "off"], ["standard", "", None], "isn't one of cli-tool, strict, off"),
    # hours, of Settings' choices: text, a number that is no choice, and one past what a timer of Qt's takes
    ("syncHours", [0, 1, 6, 24], ["abc", "6", 1000, -1, 2, 0.5, 6.5, True, False, None, [6], 1e300, float("nan"), float("inf")], "isn't one of 0, 1, 6, 24"),
    ("minAgeDefault", [0, 1, 14, 365], [-1, 366, "14", 1.5, True, None, [], 10 ** 30], "isn't a whole number from 0 to 365"),
    ("keepVersions", [0, 2, 20], [-1, 21, "2", 0.5, False, None], "isn't a whole number from 0 to 20"),
    ("installDir", ["", "~/Apps", "C:\\Apps"], [None, 0, True, ["~/Apps"]], "isn't text"),
    ("relays", [[], ["wss://nos.lol"], ["ws://127.0.0.1:7000", "wss://relay.damus.io"]],
     [None, "wss://nos.lol", ["https://nos.lol"], ["wss://nos.lol", 5], ["wss://"], ["wss://a b"], {"wss://nos.lol": 1}],
     "isn't a list of relay addresses (each ws:// or wss://)"),
])
def test_a_setting_takes_the_values_of_its_kind_and_range_and_says_what_is_wrong_with_any_other(name, taken, refused, fault):
    default = settings.defaults()[name]
    for value in taken:
        assert settings.checked(name, value) == (value, ""), value
    for value in refused:
        assert settings.checked(name, value) == (default, fault), value


def test_a_whole_number_written_with_a_point_is_stored_whole_and_what_is_no_setting_is_said_so():
    for name, value in (("syncHours", 24.0), ("minAgeDefault", 14.0), ("keepVersions", 0.0)):
        got, fault = settings.checked(name, value)
        assert (got, fault) == (int(value), "") and type(got) is int
    assert settings.checked("columns", {"a": 1}) == (None, "is no setting")
    # a list taken is the caller's own, never the one that was given
    given = ["wss://nos.lol"]
    assert settings.checked("relays", given)[0] == given and settings.checked("relays", given)[0] is not given


def _a_start(request, monkeypatch, tmp_path, stored):
    """A start's Backend, with `stored` as the text of the settings file it finds."""
    from appkata import prefs
    monkeypatch.setenv("HOME", str(tmp_path))               # as the fixture's Backend has it
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(v, raising=False)
    os.makedirs(os.path.dirname(prefs._path()), exist_ok=True)
    with open(prefs._path(), "w", encoding="utf-8") as f:
        f.write(stored)
    return request.getfixturevalue("be")


@pytest.mark.parametrize("hours", ["abc", 1000, [6], None, True], ids=repr)
def test_a_start_reads_a_stored_value_its_setting_refuses_as_the_default_and_the_app_log_names_it(request, qapp, app_log, monkeypatch, tmp_path, hours):
    """P1-3, at a start: `syncHours` as text ended the start at `float()`, and 1000 at the timer's start
    (OverflowError), every time, until the file was edited by hand."""
    from appkata import prefs
    backend = _a_start(request, monkeypatch, tmp_path, json.dumps(
        {"syncHours": hours, "theme": "dark", "minAgeDefault": 500, "keepVersions": 3, "relays": "wss://nos.lol", "noSuchSetting": 1}))
    # the start is made, with the timer at the default's interval, and what the file has right is taken
    assert backend.prefs["syncHours"] == 6 and backend._timer.isActive() and backend._timer.interval() == 6 * 3600 * 1000
    assert backend.prefs["theme"] == "dark" and backend.prefs["keepVersions"] == 3 and backend.prefs["minAgeDefault"] == 0
    assert backend.prefs["relays"] == prefs.DEFAULTS["relays"] and "noSuchSetting" not in backend.prefs
    assert set(backend.prefs) == set(prefs.DEFAULTS)
    assert [(level, words) for level, logger, words in app_log() if logger == "appkata.prefs"] == [
        ("WARNING", "settings file: syncHours isn't one of 0, 1, 6, 24; it's at its default"),
        ("WARNING", "settings file: minAgeDefault isn't a whole number from 0 to 365; it's at its default"),
        ("WARNING", "settings file: relays isn't a list of relay addresses (each ws:// or wss://); it's at its default")]


@pytest.mark.parametrize("stored, said", [
    ("[1, 2]", "settings file holds no object: every setting is at its default"),
    ('"dark"', "settings file holds no object: every setting is at its default"),
    ("{not json", "settings file not read (JSONDecodeError: "),
], ids=["a list", "text", "no JSON"])
def test_a_start_with_a_settings_file_that_holds_no_object_has_every_default_and_says_so(request, qapp, app_log, monkeypatch, tmp_path, stored, said):
    from appkata import prefs
    backend = _a_start(request, monkeypatch, tmp_path, stored)
    assert dict(backend.prefs) == prefs.DEFAULTS
    lines = [(level, words) for level, logger, words in app_log() if logger == "appkata.prefs"]
    assert len(lines) == 1 and lines[0][0] == "WARNING" and lines[0][1].startswith(said), lines
    # a read that comes before another of the same start says nothing (app.main's, for the level), and reads the same
    assert prefs.load(say=False) == prefs.DEFAULTS and len([1 for _, logger, _ in app_log() if logger == "appkata.prefs"]) == 1


def test_a_first_start_with_no_settings_file_has_every_default_and_says_nothing(be, app_log):
    from appkata import prefs
    assert not os.path.exists(prefs._path()) and prefs.load() == prefs.DEFAULTS == dict(be.prefs)
    assert [words for _, logger, words in app_log() if logger == "appkata.prefs"] == []


def test_settings_change_of_a_value_its_setting_refuses_changes_nothing_and_the_app_log_says_which(be, app_log):
    from appkata import prefs
    changed = []
    be.prefsChanged.connect(lambda: changed.append(1))
    be.setPref("syncHours", 24)
    assert be.prefs["syncHours"] == 24 == prefs.load()["syncHours"] and be._timer.interval() == 24 * 3600 * 1000 and changed == [1]
    for key, value in (("syncHours", "abc"), ("syncHours", 1000), ("minAgeDefault", -1), ("theme", "blue"), ("columns", {"a": 1})):
        be.setPref(key, value)
    assert be.prefs["syncHours"] == 24 == prefs.load()["syncHours"] and be._timer.interval() == 24 * 3600 * 1000 and changed == [1]
    assert be.prefs["minAgeDefault"] == 0 and be.prefs["theme"] == "system" and "columns" not in be.prefs
    assert set(be.prefs) == set(prefs.DEFAULTS)
    assert [words for level, logger, words in app_log() if level == "WARNING" and logger == "appkata.gui"] == [
        "setting syncHours not changed: it isn't one of 0, 1, 6, 24",
        "setting syncHours not changed: it isn't one of 0, 1, 6, 24",
        "setting minAgeDefault not changed: it isn't a whole number from 0 to 365",
        "setting theme not changed: it isn't one of system, dark, light",
        "setting columns not changed: it is no setting"]
    # a whole number that came with a point is stored whole
    be.setPref("minAgeDefault", 14.0)
    assert be.prefs["minAgeDefault"] == 14 and type(be.prefs["minAgeDefault"]) is int and be.db.get("min_age_default") == 14


def test_a_save_of_the_settings_that_fails_is_a_line_of_the_app_log(be, app_log, monkeypatch):
    """P1-1. `prefs.save` took the error and said nothing: on Windows a replace of the file fails while another
    process has it open, and the setting then held until AppKata ended, and was gone."""
    from appkata import prefs
    be.setPref("theme", "dark")
    assert prefs.load()["theme"] == "dark" and [words for _, logger, words in app_log() if logger == "appkata.prefs"] == []
    replace = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "Access is denied", b)) if b == prefs._path() else replace(a, b))
    be.setPref("theme", "light")
    # the change holds for the AppKata that runs, the file has what it had, and the log says the save failed and why
    assert be.prefs["theme"] == "light" and prefs.load()["theme"] == "dark"
    said = [(level, words) for level, logger, words in app_log() if logger == "appkata.prefs"]
    assert said == [("WARNING", f"settings not saved ([Errno 13] Access is denied: {prefs._path()!r}): a change holds only until the next start")]
    # ...and the next save that works stores it
    monkeypatch.setattr(os, "replace", replace)
    be.setPref("sort", "name")
    assert prefs.load()["theme"] == "light" and prefs.load()["sort"] == "name" and len([1 for _, logger, _ in app_log() if logger == "appkata.prefs"]) == 1


def _import(be, tmp_path, monkeypatch, found, name="theirs.json", says=1):
    """Import a file with `found` as its settings, the real import on its own thread: the toasts it ended with,
    all of them, in the order they were said. `says` is how many it is to end with, the import's own the last: the
    slot stays until that many are in, and a wait for them that runs out fails here, with what did come. The slot
    was gone at the first toast, so the one after an error's was never seen, and a wait for it could only run
    out (#1079's review, P2-2)."""
    monkeypatch.setattr(sync, "sync_all", lambda db, http, progress=None, **k: None)        # (the sync after it: nothing asked)
    toasts = []
    said = lambda kind, text: toasts.append((kind, text))       # noqa: E731
    be.toast.connect(said)
    file = tmp_path / name
    file.write_text(json.dumps({"format": "appkata-export", "version": 1, "sources": [], "trusts": [], "settings": found}), encoding="utf-8")
    be.importFrom(str(file))
    try:
        assert _wait(lambda: len(toasts) >= says), f"waited for {says} toast(s) of the import of {name}, its own the last: it said {toasts}"
    finally:
        be.toast.disconnect(said)
    return toasts


def test_an_import_takes_each_portable_setting_its_check_passes_and_names_each_one_refused_as_a_problem(qapp, be, app_log, tmp_path, monkeypatch):
    """P1-3, in an import: `syncHours` as text, and 1000, were stored as they came, and every later start ended
    on them."""
    from appkata import prefs
    for n, (hours, kept) in enumerate([("abc", 6), (1000, 6), (24, 24), ([1], 24), (True, 24), (6.0, 6)]):
        toasts = _import(be, tmp_path, monkeypatch, {"syncHours": hours, "theme": ("dark", "light")[n % 2]}, f"{n}.json")
        refused = hours not in (24, 6.0)
        assert toasts == [("error", "Imported 0 sources and 0 trusts; 1 problems (see the app log)") if refused else
                          ("info", "Imported 0 sources and 0 trusts.")], hours
        # what is refused is left as it was, here and in the settings file, and the file's other settings are taken
        assert be.prefs["syncHours"] == kept == prefs.load()["syncHours"] and type(be.prefs["syncHours"]) is int
        assert be.prefs["theme"] == ("dark", "light")[n % 2] == prefs.load()["theme"]
        assert be._timer.isActive() and be._timer.interval() == kept * 3600 * 1000
    assert [words for level, logger, words in app_log() if words.startswith("import: ")] == [
        "import: the setting syncHours isn't one of 0, 1, 6, 24; it's left as it is"] * 4
    # ...and the start after it is made, with what the import left
    assert prefs.load() == dict(be.prefs) and [words for _, logger, words in app_log() if logger == "appkata.prefs"] == []
    with open(prefs._path(), encoding="utf-8") as f:
        assert json.load(f)["syncHours"] == 6


@pytest.mark.parametrize("found", [[["theme", "dark"]], "dark", 5, True], ids=repr)
def test_an_imports_settings_that_are_no_object_are_a_problem_of_it_and_none_is_read(qapp, be, app_log, tmp_path, monkeypatch, found):
    """They raised at `.items()`, which ended the import's thread: no toast, no line, no refresh."""
    from appkata import prefs
    assert _import(be, tmp_path, monkeypatch, found) == [("error", "Imported 0 sources and 0 trusts; 1 problems (see the app log)")]
    assert [words for _, _, words in app_log() if words.startswith("import: ")] == ["import: the file's settings aren't an object: none of them is read"]
    assert dict(be.prefs) == prefs.DEFAULTS
    # a file with no settings at all, or none in them, has no problem
    for nothing in (None, {}):
        assert _import(be, tmp_path, monkeypatch, nothing) == [("info", "Imported 0 sources and 0 trusts.")]


def test_an_import_applies_each_setting_it_takes_as_a_change_in_settings_does(qapp, be, app_log, tmp_path, monkeypatch):
    """P1-4. The minimum age and pre-releases were shown in Settings and not used (the catalog reads the database's
    copies), Start in the tray was on with no autostart entry, and the timer kept its interval until the next start."""
    from appkata import prefs
    autostart, taken, changed = [], [], []
    monkeypatch.setattr(desktop, "set_autostart", lambda on: autostart.append(on))
    be._prefsTaken.connect(lambda names: taken.append(list(names)))        # what the window's thread is given to apply
    be.prefsChanged.connect(lambda: changed.append(dict(be.prefs)["minAgeDefault"]))
    assert be.db.get("min_age_default", 0) == 0 and not be.db.get("prereleases", False) and be._timer.interval() == 6 * 3600 * 1000
    theirs = {"minAgeDefault": 14, "prereleases": True, "startInTray": True, "syncHours": 1, "sort": "name", "notifications": False}
    assert _import(be, tmp_path, monkeypatch, theirs) == [("info", "Imported 0 sources and 0 trusts.")]
    # stored, here and in the settings file
    for name, value in theirs.items():
        assert be.prefs[name] == value == prefs.load()[name], name
    # ...and in force: the database's copies, which the catalog reads; the autostart entry; the timer
    assert be.db.get("min_age_default") == 14 and be.db.get("prereleases") is True
    assert autostart == [True]
    assert be._timer.isActive() and be._timer.interval() == 3600 * 1000
    assert taken == [sorted(theirs)] and changed == [14]    # the window's thread has them all, and the window is told once
    # each is in the App log as a change in Settings is
    assert sorted(words for _, logger, words in app_log() if words.startswith("setting ")) == [
        "setting minAgeDefault = 14", "setting notifications = False", "setting prereleases = True", "setting startInTray = True",
        "setting syncHours = 1"]
    # a setting the file brings as it is here already is no change: nothing is applied, the autostart entry least of all
    del autostart[:], taken[:]
    assert _import(be, tmp_path, monkeypatch, {**theirs, "theme": "dark"}, "again.json") == [("info", "Imported 0 sources and 0 trusts.")]
    assert autostart == [] and taken == [["theme"]] and be.prefs["theme"] == "dark" and changed == [14, 14]
    assert be.db.get("min_age_default") == 14 and be._timer.interval() == 3600 * 1000
    # an autostart entry that can't be written is said, as Settings says it
    monkeypatch.setattr(desktop, "set_autostart", lambda on: (_ for _ in ()).throw(OSError("read-only file system")))
    # ...and the import goes on to its end after it: the setting is stored, and the import's own toast is the last
    assert _import(be, tmp_path, monkeypatch, {"startInTray": False}, "off.json", says=2) == [
        ("error", "Couldn't change start at login: read-only file system"), ("info", "Imported 0 sources and 0 trusts.")]
    assert be.prefs["startInTray"] is False is prefs.load()["startInTray"] and taken == [["theme"], ["startInTray"]]


def _a_database_that_refuses_the_copies(be, monkeypatch):
    """The database takes no copy of a setting (pre-releases, the minimum age), as one another process holds
    does, and everything else as before: the list to empty for it to take them again."""
    put, refuses = be.db.put, [True]

    def refusing(key, value):
        if refuses and key in ("prereleases", "min_age_default"):
            raise sqlite3.OperationalError("database is locked")
        put(key, value)
    monkeypatch.setattr(be.db, "put", refusing)
    return refuses


NOT_APPLIED = [("error", "Minimum age not applied: database is locked (set it again in Settings)"),
               ("error", "Include pre-releases not applied: database is locked (set it again in Settings)")]


def _copies_not_written(app_log):
    """The App log's lines for a copy that wasn't written: (the line's own words, whether its traceback is under it)."""
    return [(words.split("\n")[0], "sqlite3.OperationalError: database is locked" in words)
            for level, logger, words in app_log() if level == "ERROR" and logger == "appkata.gui"]


def test_a_copy_the_database_refuses_leaves_settings_change_stored_saved_and_shown(qapp, be, app_log, monkeypatch):
    """P2-3, from Settings. `_take_prefs` wrote the database's copy before it saved the settings and told the
    window, so a database error left the change in memory, unsaved and not shown, and raised out of the slot. How
    it slipped past: no test made a write of `_take_prefs` fail but the autostart entry's, the one that had a
    catch. The class is "a step of applying a setting that fails and takes the steps after it along"."""
    from appkata import prefs
    toasts, changed, taken = [], [], []
    be.toast.connect(lambda kind, text: toasts.append((kind, text)))
    be.prefsChanged.connect(lambda: changed.append(dict(be.prefs)))
    be._prefsTaken.connect(lambda names: taken.append(list(names)))
    refuses = _a_database_that_refuses_the_copies(be, monkeypatch)
    be.setPref("minAgeDefault", 14)
    be.setPref("prereleases", True)
    # each is stored, saved and shown: the window was told once for each, with the value in the settings by then
    assert be.prefs["minAgeDefault"] == 14 == prefs.load()["minAgeDefault"] and be.prefs["prereleases"] is True is prefs.load()["prereleases"]
    assert taken == [["minAgeDefault"], ["prereleases"]]
    assert [(now["minAgeDefault"], now["prereleases"]) for now in changed] == [(14, False), (14, True)]
    # what failed is said, in the window and in the App log, and the database has the copies it had
    assert _wait(lambda: len(toasts) >= 2), f"waited for the two toasts of the copies not written: {toasts}"
    assert toasts == NOT_APPLIED
    assert _copies_not_written(app_log) == [("setting min_age_default stored, its copy in the database not written", True),
                                            ("setting prereleases stored, its copy in the database not written", True)]
    assert be.db.get("min_age_default", 0) == 0 and not be.db.get("prereleases", False)
    # set again once the database takes it, as the toast says: the copy is written
    refuses.clear()
    be.setPref("minAgeDefault", 14)
    be.setPref("prereleases", True)
    assert be.db.get("min_age_default") == 14 and be.db.get("prereleases") is True and toasts == NOT_APPLIED


def test_a_copy_the_database_refuses_leaves_an_imports_other_settings_applied_and_the_import_ends_with_its_toast(qapp, be, app_log, tmp_path, monkeypatch):
    """P2-3, from an import: the first copy refused ended the import's thread, with the settings after it not
    stored, none saved, the window not told, and no toast, refresh or sync."""
    from appkata import prefs
    autostart, taken = [], []
    monkeypatch.setattr(desktop, "set_autostart", lambda on: autostart.append(on))
    be._prefsTaken.connect(lambda names: taken.append(list(names)))
    _a_database_that_refuses_the_copies(be, monkeypatch)
    theirs = {"minAgeDefault": 14, "prereleases": True, "startInTray": True, "syncHours": 1, "sort": "name"}
    assert _import(be, tmp_path, monkeypatch, theirs, says=3) == NOT_APPLIED + [("info", "Imported 0 sources and 0 trusts.")]
    for name, value in theirs.items():
        assert be.prefs[name] == value == prefs.load()[name], name
    # the steps after the ones that failed were made, and the window's thread has them all
    assert autostart == [True] and taken == [sorted(theirs)]
    assert _wait(lambda: be._timer.interval() == 3600 * 1000), "waited for the timer at the interval the import brought"
    assert [words for words, traced in _copies_not_written(app_log) if traced] == [
        "setting min_age_default stored, its copy in the database not written", "setting prereleases stored, its copy in the database not written"]
    assert be.db.get("min_age_default", 0) == 0 and not be.db.get("prereleases", False)


def test_an_import_that_a_database_error_ends_says_so_and_holds_no_quit(qapp, be, app_log, tmp_path, monkeypatch):
    """P2-3's other half: the import's thread caught a file's errors only (OSError, ValueError), so a database
    error anywhere else in it (here the Audit's entry) ended the thread with nothing said."""
    from appkata import prefs
    record = audit.record
    monkeypatch.setattr(audit, "record", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error")))
    assert _import(be, tmp_path, monkeypatch, {"theme": "dark"}) == [("error", "Import failed: OperationalError: disk I/O error (see the app log)")]
    said = [words for level, logger, words in app_log() if level == "ERROR" and logger == "appkata.gui"]
    assert len(said) == 1 and said[0].startswith("import failed\nTraceback") and "sqlite3.OperationalError: disk I/O error" in said[0], said
    # what it took before the error is stored, and the work is no longer one a quit waits for
    assert be.prefs["theme"] == "dark" == prefs.load()["theme"]
    assert _wait(lambda: not be._work), f"waited for the import to be no work a quit waits for: {be._work}"
    # ...and the next import is made
    monkeypatch.setattr(audit, "record", record)
    assert _import(be, tmp_path, monkeypatch, {"theme": "light"}, "next.json") == [("info", "Imported 0 sources and 0 trusts.")]


def test_an_export_holds_the_portable_settings_and_an_import_takes_none_that_is_this_computers_own(qapp, be, app_log, tmp_path, monkeypatch):
    """P1-5. The install folders, the command links folder and the two declined answers were in every export, and
    an import stored them over this computer's own."""
    from appkata import prefs
    assert set(transfer.export(be.db, prefs.load())["settings"]) == settings.PORTABLE
    # whatever the settings hold: one of this computer's own, or no setting at all, is in no export
    assert transfer.export(be.db, {**prefs.load(), "installDir": "/home/me/Apps", "columns": 1})["settings"] == {
        name: value for name, value in prefs.DEFAULTS.items() if name in settings.PORTABLE}
    mine = {"installDir": "/home/me/Apps", "installDirEveryone": "/opt/apps", "commandDir": "/home/me/tools", "selfInstallDeclined": True,
            "sandboxSetupDeclined": True, "appLogLevel": "debug", "reviewPath": ""}
    for name, value in mine.items():
        be.setPref(name, value)
    toasts = []
    be.toast.connect(lambda kind, text: toasts.append(kind))
    be.exportTo(str(tmp_path / "export.json"))                  # the real export, of the real settings
    assert _wait(lambda: toasts) and toasts == ["info"], toasts
    with open(tmp_path / "export.json", encoding="utf-8") as f:
        exported = json.load(f)["settings"]
    assert set(exported) == settings.PORTABLE and not set(exported) & OWN
    # a file that names them all the same (another version's, or written by hand): each stays as it is here, with no
    # problem said, and so does what is no setting
    theirs = {"installDir": "/home/them/Apps", "installDirEveryone": "D:\\Apps", "commandDir": "C:\\Users\\them\\AppData\\Local\\AppKata\\bin",
              "selfInstallDeclined": False, "sandboxSetupDeclined": False, "appLogLevel": "info", "reviewPath": "/home/them/AppKata.md",
              "columns": {"a": 1}, "keepVersions": 5}
    assert _import(be, tmp_path, monkeypatch, theirs) == [("info", "Imported 0 sources and 0 trusts.")]
    for name, value in mine.items():
        assert be.prefs[name] == value == prefs.load()[name], name
    assert be.prefs["keepVersions"] == 5 and "columns" not in be.prefs and applog.level() == "debug"
    be.setPref("appLogLevel", "info")


@pytest.mark.parametrize("typed, relay", [
    ("wss://relay.example.com", "wss://relay.example.com"),
    ("  ws://127.0.0.1:7000\n", "ws://127.0.0.1:7000"),                 # the white space around it is no part of it
    ("wss://relay.example.com wss://nos.lol", ""),                      # two pasted: a space inside
    ("wss://relay.example.com\u00a0x", ""),                             # a no-break space inside
    ("wss://relay.example.com\u0085x", ""),                             # white space to Python and none to JavaScript's \S
    ("wss://", ""), ("https://nos.lol", ""), ("", ""),
], ids=ascii)
def test_settings_plus_takes_a_relay_the_table_takes_and_empties_the_field_only_once_it_is_stored(qapp, be, app_log, typed, relay):
    """P2-1. The "+" was enabled by a pattern of the dialog's own, anchored at its start only, where the table
    holds an address whole (`fullmatch`): text with white space inside enabled it, the click's list was refused, and
    the field was emptied all the same, with nothing in the window. How it slipped past: the test compared the two
    patterns' text, which were alike but for the anchor and the call. The class is "one rule written twice, in two
    languages", so the dialog asks the Backend, which asks the table, and what is held is what each says of a
    string: the real dialog's button, the table, and what a click stores and leaves in the field."""
    from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QUrl
    from PySide6.QtQml import QQmlApplicationEngine
    from appkata import prefs
    engine = QQmlApplicationEngine()
    for name, value in (("backend", be), ("appVersion", "test"), ("themeOverride", ""), ("tourMode", False), ("platformOs", "linux")):
        engine.rootContext().setContextProperty(name, value)
    engine.loadData(b'import QtQuick\nimport QtQuick.Controls.Basic\nimport "../src/appkata/qml"\n'
                    b'ApplicationWindow { width: 1920; height: 1040; visible: true; SettingsDialog { objectName: "settings" } }',
                    QUrl.fromLocalFile(os.path.join(HERE, "tests", "settings-relays.qml")))
    assert engine.rootObjects(), "Settings did not load"
    root = engine.rootObjects()[0]
    try:
        dlg = root.findChild(QObject, "settings")
        QMetaObject.invokeMethod(dlg, "show")                       # as Main.qml opens Settings
        within = dlg.findChildren(QObject)
        field = next(o for o in within if o.property("placeholder") == "wss://relay.example.com")
        plus = next(o for o in within if o.property("tip") == "Add relay")
        had = list(prefs.DEFAULTS["relays"])
        assert not plus.property("enabledButton") and be.prefs["relays"] == had     # nothing typed yet
        field.setProperty("text", typed)
        # the table's word on the address, without the white space around it; the button's is the same
        takes = settings.checked("relays", had + [typed.strip()])[1] == ""
        assert takes == bool(relay) and settings.relay_of(typed) == relay
        assert plus.property("enabledButton") is takes, "the + and the table differ"
        plus.clicked.emit()                                         # a click, also one that got past the button's own test
        if relay:                                                   # stored, saved and listed, and the field is free for the next
            assert be.prefs["relays"] == had + [relay] == prefs.load()["relays"] and field.property("text") == ""
            assert not plus.property("enabledButton")
        else:                                                       # nothing stored, and the text is there to put right
            assert be.prefs["relays"] == had == prefs.load()["relays"] and field.property("text") == typed
        assert [words for level, _, words in app_log() if level in ("WARNING", "ERROR")] == []
    finally:
        root.deleteLater()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # before the backend goes


def test_the_requirements_say_the_settings_table_as_it_is_built():
    """R11.1 and R11.2, each sentence held to the table."""
    import reqdocs
    said = {rid: " ".join(reqdocs.item(rid).split()) for rid in ("R11.1", "R11.2")}
    assert ("Each setting has a kind and a range, which is what its control takes: on or off, one of its choices, a whole number between two "
            "ends (the minimum age 0 to 365 days, Keep older versions 0 to 20), text, or a list of relay addresses.") in said["R11.1"]
    assert {setting.kind for setting in settings.TABLE} == {settings.BOOL, settings.BOOL_OR_NONE, settings.CHOICE, settings.NUMBER, settings.TEXT, settings.RELAYS}
    assert {setting.name: (setting.low, setting.high) for setting in settings.TABLE if setting.kind == settings.NUMBER} == {
        "minAgeDefault": (0, 365), "keepVersions": (0, 20)}
    assert ("A stored value that isn't one its setting takes (a file edited by hand) is the setting's default at that start, and the App log "
            "(R14) names the setting.") in said["R11.1"]
    # this computer's own, each named
    assert ("Tokens are not exported, and neither are the settings that are this computer's own: the review file path, the install folders "
            "(for me and for everyone), the command links folder, the App log's level (R14.6), and whether AppKata's own install and the "
            "sandbox's setup were declined here. An import takes none of these from a file: each stays as it is on this computer.") in said["R11.2"]
    assert settings.OWN == OWN
    assert ("Every other setting is portable: an export holds it, and an import takes it where its value is one the setting takes (R11.1). One "
            "whose value isn't is a problem of the import, which names the setting, and it stays as it is; a file's settings that aren't an "
            "object are a problem too, and none of them is read.") in said["R11.2"]
    assert ("A setting taken that differs from this computer's is applied as a change in Settings is: the interval of Check for updates, "
            "pre-releases, the minimum age and Start in the tray at login hold from the import on.") in said["R11.2"]
    # Settings' own controls take what the table takes: the choices of Check for updates, and the two fields' ends
    with open(os.path.join(HERE, "src", "appkata", "qml", "SettingsDialog.qml"), encoding="utf-8") as f:
        qml = f.read()
    assert 'options: [[0, "Off"], [1, "Every hour"], [6, "Every 6 hours"], [24, "Every day"]]; onPicked: k => backend.setPref("syncHours", parseInt(k))' in qml
    assert settings.SETTINGS["syncHours"].choices == (0, 1, 6, 24)
    assert 'IntValidator { bottom: 0; top: 365 }\n                            onAccepted: backend.setPref("minAgeDefault"' in qml
    assert 'IntValidator { bottom: 0; top: 20 }\n                            onAccepted: backend.setPref("keepVersions"' in qml
    assert logging.getLogger("appkata.prefs").name == "appkata.prefs"
