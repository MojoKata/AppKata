"""Windows decisions (R15), tested on any OS: installer arguments and scopes, exit
codes, Uninstall entries, command links, PATH, folder permissions, names, and file order."""

import os

import pytest

from appkata_core import windows as w
from appkata_core.assets import candidates, choose, exe_type
from appkata_core.forges import Asset

from test_install_review import APP, env, server  # noqa: F401  (fixtures)


_WINREG = __import__("winreg") if os.name == "nt" else None     # Windows' own, whatever a test puts in sys.modules in its place


def _the_users_real_path():
    """The tester's own user PATH on Windows (`HKCU\\Environment`), or None where it has none. Read through
    Windows' own `winreg`, kept from before any test: a test that gives sys.modules a stand-in registry is
    still under this check when it ends, and the check read the stand-in, which has no PATH (the Windows VM's
    run of Dec 31: 8 errors at teardown, of the two tests that have such a stand-in)."""
    winreg = _WINREG
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, "Path")[0]
    except OSError:
        return None


# CR1, #947: each Windows run of these tests left a `...\pytest-N\test_command_links0` on the tester's real user
# PATH: test_command_links wrote a command link with nothing standing in for the PATH, and took nothing out (54
# entries on the VM). How it slipped past: nothing looked at the PATH after a test. The class is a test that changes
# the tester's own account, so on Windows every test of this file is held to leaving the user PATH as it found it,
# and the one that failed says so by its name.
@pytest.fixture(autouse=True)
def the_users_path_is_left_as_it_was():
    if os.name != "nt":
        yield
        return
    before = _the_users_real_path()
    yield
    after = _the_users_real_path()
    assert after == before, f"this test changed the tester's own user PATH: {before!r} became {after!r}"


def test_safe_names():
    assert w.safe_name("con") == "_con" and w.safe_name("NUL.txt") == "_NUL.txt" and w.safe_name("com1") == "_com1"
    assert w.safe_name("console") == "console"
    assert w.safe_name("app.") == "app_" and w.safe_name("app ") == "app_"
    assert w.safe_name('a<b>:c"d|e?f*') == "a_b_c_d_e_f_"


# How it slipped past (CR1, #365): the test above asks for the forms the rule was written from, a
# reserved word alone or straight before a dot. Windows' own rule is wider: the part before the
# first dot, less the spaces that end it, and the words include the console's two other names and
# COM and LPT with a superscript digit. The class is a rule of Windows' restated from memory, so
# this one is held to another statement of it, Python's own (ntpath.isreserved).
def test_safe_names_follow_windows_own_rule_for_a_devices_name():
    import ntpath
    import reqdocs
    said = reqdocs.item("R15.16")
    for word in ("`CON`", "`PRN`", "`AUX`", "`NUL`", "`CONIN$`", "`CONOUT$`", "`COM1`–`COM9`", "`LPT1`–`LPT9`", "`¹`, `²` or `³`"):
        assert word in said, word
    for name, safe in [("con .txt", "_con .txt"), ("NUL  .tar.gz", "_NUL  .tar.gz"), ("aux ", "_aux_"), ("CONIN$", "_CONIN$"),
                       ("conout$.log", "_conout$.log"), ("COM¹", "_COM¹"), ("lpt².txt", "_lpt².txt"), ("Com³ .x", "_Com³ .x"), ("prn . ", "_prn_")]:
        assert w.safe_name(name) == safe and w.RESERVED.match(name) and not w.RESERVED.match(safe), name
    for name in ("console", "con1", "com0", "com10", "lpt", "con-.txt", "a con.txt", "con x.txt", "CONIN", "CONIN$$", "COM⁴", "nul_.txt", ".con", "x.con"):
        assert w.safe_name(name) == name and not w.RESERVED.match(name), name
    words = ["con", "PRN", "Aux", "nul", "CONIN$", "conout$", "com", "LPT"] + [f"{port}{n}" for port in ("COM", "lpt") for n in "0123456789¹²³⁴"]
    names = [word + end for word in words for end in ("", ".txt", " ", "  ", " .txt", "  .a.b", ".", " .", "x", "-", " x.txt", "$", "..lnk")]
    assert len(names) == 468 and sum(w.safe_name(n) != n for n in names) > 200
    for name in names:
        assert (w.safe_name(name) == name) is (not ntpath.isreserved(name)), name      # only what Windows reserves is renamed
        assert not ntpath.isreserved(w.safe_name(name)), name                          # and what it is renamed to is no device


def test_installer_arguments_by_scope():
    prog, args, elev = w.installer_command("msi", "", r"C:\d\x.msi", "me", r"C:\d\msi.log")
    assert prog == "msiexec.exe" and "/qn" in args and "MSIINSTALLPERUSER=1" in args and '/l*v "C:\\d\\msi.log"' in args and not elev
    assert w.installer_command("msi", "", "x.msi", "everyone")[1].endswith("ALLUSERS=1") and w.installer_command("msi", "", "x.msi", "everyone")[2]
    assert w.installer_command("exe", "inno", "s.exe", "me") == ("s.exe", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER", False)
    assert w.installer_command("exe", "inno", "s.exe", "everyone") == ("s.exe", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS", True)
    assert w.installer_command("exe", "electron", "s.exe", "me") == ("s.exe", "/S /currentuser", False)
    assert w.installer_command("exe", "electron", "s.exe", "everyone") == ("s.exe", "/S /allusers", True)
    # the installer decides who it's for: no scope argument, no forced elevation
    assert w.installer_command("exe", "nsis", "s.exe", "everyone") == ("s.exe", "/S", False)
    assert w.installer_command("exe", "squirrel", "s.exe", "me") == ("s.exe", "--silent", False)
    # unrecognized: interactive
    assert w.installer_command("exe", "installer", "s.exe", "me") == ("s.exe", "", False)


def test_scopes_offered():
    assert w.scopes("zip") == ["me", "everyone"] and w.scopes("exe", "portable") == ["me", "everyone"]
    assert w.scopes("msi") == ["me", "everyone"] and w.scopes("exe", "inno") == ["me", "everyone"]
    assert w.scopes("exe", "electron") == ["me", "everyone"]
    assert w.scopes("msix") == ["me"] and w.scopes("exe", "squirrel") == ["me"]
    assert w.scopes("exe", "nsis") == [] and w.scopes("exe", "wix") == []


def test_exit_codes():
    assert [w.exit_meaning(c) for c in (0, 3010, 1641, 1602, 1223, 1618, 1603)] == \
        ["ok", "restart", "restart", "cancelled", "cancelled", "busy", "failed"]


def test_installers_known_by_their_release():
    assert w.exe_kind_from_release(["App-Setup-1.2.exe", "latest.yml", "App-Setup-1.2.exe.blockmap"]) == "electron"
    assert w.exe_kind_from_release(["Setup.exe", "RELEASES", "App-1.2-full.nupkg"]) == "squirrel"
    assert w.exe_kind_from_release(["App-1.2.exe"]) == ""
    nsis = b"xx NullsoftInst yy"
    assert exe_type("App-Setup-1.2.exe", nsis, ["App-Setup-1.2.exe", "latest.yml"]) == "electron"
    assert exe_type("App-Setup-1.2.exe", nsis, []) == "nsis"
    assert exe_type("App-Setup.exe", b"", ["App-Setup.exe", "RELEASES", "App-1-full.nupkg"]) == "squirrel"
    assert exe_type("App-1.2-portable.exe", b"", ["App-1.2-portable.exe", "latest.yml"]) == "portable"
    assert exe_type("x.exe", b"Inno Setup Setup Data", ["latest.yml"]) == "inno"
    assert exe_type("Git-2.56.0-64-bit.exe", "..InnoSetupLdrWindow..".encode("utf-16-le")) == "inno"      # Inno Setup 6.3+


def entry(hive, key, name, version="1.0", **kw):
    return {"hive": hive, "key": key, "wow32": False, "DisplayName": name, "DisplayVersion": version, **kw}


def test_finding_the_entry_an_installer_made():
    before = {"HKCU\\a": entry("HKCU", "a", "Other App")}
    new = entry("HKCU", "kpx", "KeePassXC", "2.7.9")
    after = {**before, "HKCU\\kpx": new}
    assert w.changed_entry(before, after, ["KeePassXC"]) == new
    # an update changes the version of an existing entry
    upd = entry("HKCU", "kpx", "KeePassXC", "2.7.10")
    assert w.changed_entry(after, {**before, "HKCU\\kpx": upd}, ["KeePassXC"]) == upd
    # several changes: the one named like the app; none matching and several: unknown
    other = entry("HKLM", "vc", "Microsoft Visual C++ 2015-2022 Redistributable")
    both = {**before, "HKCU\\kpx": new, "HKLM\\vc": other}
    assert w.changed_entry(before, both, ["KeePassXC"]) == new
    assert w.changed_entry(before, both, ["Something"]) is None
    assert w.changed_entry(before, before, ["KeePassXC"]) is None
    assert w.entry_id(entry("HKLM", "{X}", "n", wow32=True)) == "HKLM32\\{X}"


def test_an_installer_that_puts_back_the_same_version_still_has_its_entry(monkeypatch, tmp_path):
    """CR1, #999: Git's setup run where Git already is at that version changes no Uninstall entry,
    and with no record of that install nothing was recorded: the app couldn't be uninstalled."""
    import re
    import reqdocs
    git = entry("HKLM", "Git_is1", "Git", "2.47.1", Publisher="The Git Development Community")
    there = {"HKCU\\a": entry("HKCU", "a", "Other App"), "HKLM\\Git_is1": git}
    assert w.changed_entry(there, dict(there), ["Git", "git"]) == git
    # known by the app's name, whole or without the version or architecture it ends in; nothing looser
    for display in ("Git version 2.47.1", "Git 2.47.1 (x64)", "git (64-bit)"):
        named = {"HKLM\\Git_is1": entry("HKLM", "Git_is1", display, "2.47.1")}
        assert w.changed_entry(named, dict(named), ["Git", "git"]) == named["HKLM\\Git_is1"], display
    for display in ("GitHub Desktop", "Git LFS", "TortoiseGit", ""):
        named = {"HKCU\\x": entry("HKCU", "x", display)}
        assert w.changed_entry(named, dict(named), ["Git", "git"]) is None, display
    assert w.changed_entry(there, dict(there), ["", "-"]) is None
    # two entries by that name: which is the installer's isn't known; a hidden one isn't the app's
    twice = {**there, "HKCU\\Git_is1": entry("HKCU", "Git_is1", "Git", "2.47.1")}
    assert w.changed_entry(twice, dict(twice), ["Git", "git"]) is None
    hidden = {**there, "HKLM\\{G}": entry("HKLM", "{G}", "Git", "2.47.1", SystemComponent=1)}
    assert w.changed_entry(hidden, dict(hidden), ["Git", "git"]) == git
    # ...ever: alone by that name it is still a part of something else, which the scan for outside installs doesn't
    # count either, so nothing said the app was there (PR #1037's review, P1-7; the owner's answer A)
    only_hidden = {"HKLM\\{G}": hidden["HKLM\\{G}"]}
    assert w.changed_entry(only_hidden, dict(only_hidden), ["Git"]) is None
    assert w.changed_entry({**only_hidden, "HKCU\\a": there["HKCU\\a"]}, {**only_hidden, "HKCU\\a": there["HKCU\\a"]}, ["Git", "git"]) is None
    for value in (1, "1", 2):
        part = {"HKLM\\{G}": {**hidden["HKLM\\{G}"], "SystemComponent": value}}
        assert w.changed_entry(part, dict(part), ["Git"]) is None, value
    shown = {"HKLM\\{G}": {**hidden["HKLM\\{G}"], "SystemComponent": 0}}
    assert w.changed_entry(shown, dict(shown), ["Git"]) == shown["HKLM\\{G}"]
    monkeypatch.setattr(w, "uninstall_entries", lambda: only_hidden)        # what the scan makes of it: nothing
    monkeypatch.setattr(w, "powershell", lambda *a, **kw: "[]")
    monkeypatch.setattr(w, "start_menu", lambda scope: str(tmp_path / scope))
    monkeypatch.setenv("ProgramData", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path)), monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert w.inventory() == {}
    assert "A hidden entry (`SystemComponent`) is never taken by its name" in re.sub(r"\s+", " ", reqdocs.item("R15.8.1"))
    # a hidden entry the app's record has is the app's still, and one the installer changed is taken when it is all that changed
    assert w.changed_entry(only_hidden, dict(only_hidden), ["Git"], only_hidden["HKLM\\{G}"]) == only_hidden["HKLM\\{G}"]
    assert w.changed_entry({}, dict(only_hidden), ["Git"]) == only_hidden["HKLM\\{G}"]
    # an entry the installer did change comes first, as before
    new = entry("HKCU", "kpx", "Git Extras", "1.0")
    assert w.changed_entry(there, {**there, "HKCU\\kpx": new}, ["Git", "git"]) == new


def _installer_ran(monkeypatch, tmp_path, entries, prev, app=None, before=None):
    """install.py's record of an installer run that changed no Uninstall entry: `entries` are
    there before and after it. With `before`, those were there before it and `entries` after:
    a run that made or changed one."""
    import types
    from appkata_core import install
    listed = iter([] if before is None else [before])
    monkeypatch.setattr(w, "uninstall_entries", lambda: {k: dict(e) for k, e in next(listed, entries).items()})
    monkeypatch.setattr(w, "run_held", lambda file, sha256, prog, args="": 0)
    return install._run_installer(app or {"name": "Foo", "repo": "x/foo"}, str(tmp_path / "Foo-Setup.exe"), "0" * 64, "exe", "inno",
                                  types.SimpleNamespace(scope="me"), prev, str(tmp_path))


# CR1, #977 (seen on the Windows VM: WinMerge chosen "Just me" went to Program Files, after the dialog had said no
# administrator rights are needed). An Inno Setup whose script allows no other scope takes /CURRENTUSER and
# installs for everyone all the same. How it slipped past: the scope was tested by the switch AppKata passes, and
# what the installer did with it was read only for the card. The class is a request taken for its result. AppKata
# can't read the installer's own rule from the file, so it is learned from the result, kept with the install, and
# asked for outright from then on.
#
# PR #1085's review, P1-17 and P1-8. "The result" was whatever all-users entry the install ended up with, also one the
# run didn't write (found by the app's name, or the record's own), and "from then on" ended at an uninstall, which
# deletes the record it was kept in. How they slipped past: this test's first case was itself an entry that was there
# before the run, and no case had the app uninstalled between two installs. The class is a fact learned from more
# than what was seen, and kept in less than what it is said to last. So only an entry the run made or changed
# teaches it (tests/test_backend.py has where AppKata keeps it).
#
# The walk thru of Dec 31, item 3. "Learned" was one case, everyone when asked for Just me, kept as its conclusion and
# then acted on by the run itself (asked for everyone, whatever the user chose). The row now keeps both choices, so a
# run asks for the scope it is given and reports what the installer did with it, either way round; the readers of
# that are the backend's (tests/test_backend.py).
def test_an_installer_run_asks_for_the_scope_it_is_given_and_reports_what_the_installer_did_with_it(monkeypatch, tmp_path):
    import types
    import reqdocs
    from appkata_core import install
    machine, mine = entry("HKLM", "Foo_is1", "Foo", "1.0"), entry("HKCU", "Foo_is1", "Foo", "1.0")
    ran = []
    monkeypatch.setattr(w, "run_elevated", lambda file, sha256, args, **how: ran.append(("elevated", args)) or 0)
    held = w.run_held
    rec = _installer_ran(monkeypatch, tmp_path, {"HKLM\\Foo_is1": machine}, {}, before={})      # asked for Just me, installed for everyone
    assert rec["scope"] == "everyone" and rec["installerDid"] == {"me": "everyone"} and ran == []
    # an installer that did as it was asked is reported so (what this computer saw stands over a review's line)
    assert _installer_ran(monkeypatch, tmp_path, {"HKCU\\Foo_is1": mine}, {}, before={})["installerDid"] == {"me": "me"}
    # asked for everyone, which AppKata starts with administrator rights from its own copy: for everyone, or for one account

    def for_everyone(entries, prev, before):
        listed = iter([before])
        monkeypatch.setattr(w, "uninstall_entries", lambda: {k: dict(e) for k, e in next(listed, entries).items()})
        return install._run_installer({"name": "Foo", "repo": "x/foo"}, str(tmp_path / "Foo-Setup.exe"), "0" * 64, "exe", "inno",
                                      types.SimpleNamespace(scope="everyone"), prev, str(tmp_path))
    rec = for_everyone({"HKLM\\Foo_is1": machine}, {}, {})
    assert ran == [("elevated", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS")] and rec["installerDid"] == {"everyone": "everyone"}
    rec = for_everyone({"HKCU\\Foo_is1": mine}, {}, {})
    assert rec["scope"] == "me" and rec["installerDid"] == {"everyone": "me"} and len(ran) == 2
    # nothing the record or the app is told moves what is asked for: the scope given is the scope asked
    told = {"name": "Foo", "repo": "x/foo", "installerScope": "everyone", "installerDid": {"me": "everyone"}}
    rec = _installer_ran(monkeypatch, tmp_path, {"HKCU\\Foo_is1": mine}, {"installerDid": {"me": "everyone"}}, told, before={})
    assert rec["installerDid"] == {"me": "me"} and len(ran) == 2                      # (asked for Just me: not elevated by AppKata)
    # a kind that can't be asked for either scope reports nothing
    monkeypatch.setattr(w, "uninstall_entries", lambda: {"HKLM\\Foo_is1": dict(machine)})
    nsis = install._run_installer({"name": "Foo", "repo": "x/foo"}, str(tmp_path / "Foo-Setup.exe"), "0" * 64, "exe", "nsis",
                                  types.SimpleNamespace(scope="me"), {}, str(tmp_path))
    assert nsis["scope"] == "everyone" and "installerDid" not in nsis and len(ran) == 2
    # P1-17: an entry this run didn't write teaches nothing of its installer. One of the app's name that was there,
    # untouched, is the app's entry (#999) and its scope, and so is the record's own
    for prev in ({}, {"entry": dict(machine)}):
        untouched = _installer_ran(monkeypatch, tmp_path, {"HKLM\\Foo_is1": machine}, prev)
        assert untouched["scope"] == "everyone" and untouched["entry"] == machine and "installerDid" not in untouched, prev
    # ...and one the run changed (a new version) does, as one it made
    newer = entry("HKLM", "Foo_is1", "Foo", "1.1")
    rec = _installer_ran(monkeypatch, tmp_path, {"HKLM\\Foo_is1": newer}, {"entry": dict(machine)}, before={"HKLM\\Foo_is1": machine})
    assert rec["installerDid"] == {"me": "everyone"} and rec["entry"] == newer
    monkeypatch.setattr(w, "run_held", held)
    # what the dialog says before it runs, and after
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "qml", "InstallDialog.qml"), encoding="utf-8") as f:
        dialog = f.read()
    assert 'root.scopes[0] === "everyone" ? "Everyone: this installer installs for everyone"' in dialog
    # (the note under the row is the row's case's, its words from wording.py since CR1 #1127: an installer asked for Just me)
    assert 'if (scopes.length > 1) return scope === "everyone" ? everyone : portableChoice ? "me" : "me-asked"' in dialog
    assert w.install_for_notes()["me-asked"] == ("Only you can use it. No administrator rights are needed. "
                                                 "An installer that installs only for everyone still asks for them.")
    assert w.install_for_notes()["me"] == "Only you can use it. No administrator rights are needed."
    assert 'scopes.length > 1 ? scope : scopes.length === 1 ? scopes[0]' in dialog and 'scope: root.win ? root.scopeAsked : undefined,' in dialog
    assert 'root.scopes.length === 1 ? "me"' not in dialog
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        backend = f.read()
    assert 'offered = ["everyone"]' not in backend                # (both choices stay, with a warning on one)
    assert """self._toast.emit("info", f"{a['name']} installed for everyone: its installer installs for no single account")""" in backend
    assert """self._toast.emit("info", f"{a['name']} installed for you only: its installer doesn't install for everyone")""" in backend
    rule = " ".join(reqdocs.item("R15.7.2").split())
    assert ('When that happens (the installer made or changed an entry of the other scope than the one it was asked for) the install says '
            '"<App> installed for everyone: its installer installs for no single account", or "<App> installed for you only: its '
            'installer doesn\'t install for everyone", and the app is recorded as for the scope it was installed for. AppKata keeps two facts '
            "of such an installer with the app's options, also once the app has been uninstalled: **Install for me** and **Install for "
            "everyone**, each yes, no or not recorded.") in rule
    assert ("The row starts on the choice that has no warning (with none, or with one on both that no fact of this computer decided, "
            "where Settings has it; with one on both and one of them this computer's own, on the other choice), unless the user "
            "chose one for the app or the app is installed, and an install that shows no dialog asks the installer for the choice this "
            "computer's own facts leave; so an installer that installs only for everyone is started with administrator rights by AppKata "
            "itself (R15.7.5).") in rule


# CR1, #1003 (seen on the Windows VM). WinMerge's portable zip was recorded with WinMerge32BitPluginProxy.exe as its
# program: every .exe whose name holds the app's counted alike, and the first one the folder listed was taken.
# How it slipped past: the tests' archives have one program. The class is a pick among equals left to the order
# a folder is listed in. So the pick is ranked to the end (the name, how near it is, the depth, the alphabet),
# and held here to WinMerge's own layout and to the other shapes an archive has.
def test_a_portable_apps_program_is_the_one_nearest_the_apps_name_whatever_order_the_folder_lists_them_in(tmp_path, monkeypatch):
    from appkata_core import install

    def archive(name, files):
        root = tmp_path / name
        for f in files:
            (root / f).parent.mkdir(parents=True, exist_ok=True)
            (root / f).write_bytes(b"MZ")
        return str(root)

    def picked(root, names):
        found = set()
        for order in (sorted, lambda fs: sorted(fs, reverse=True)):        # whatever order the folder is listed in
            real = os.walk
            monkeypatch.setattr(os, "walk", lambda top, real=real, order=order: [(d, ds, order(fs)) for d, ds, fs in real(top)])
            try:
                found.add(os.path.relpath(install._find_exe(root, names), root).replace(os.sep, "/"))
            finally:
                monkeypatch.setattr(os, "walk", real)
        assert len(found) == 1, found
        return found.pop()
    winmerge = archive("winmerge", ["WinMerge/WinMerge32BitPluginProxy.exe", "WinMerge/WinMergeU.exe", "WinMerge/Frhed/Frhed.exe",
                                    "WinMerge/WinIMerge/WinIMerge.exe", "WinMerge/Commands/jq/jq.exe", "WinMerge/Merge7z/7z.dll"])
    assert picked(winmerge, ["WinMerge", "winmerge"]) == "WinMerge/WinMergeU.exe"
    exact = archive("exact", ["tool/tool-cli.exe", "tool/bin/Tool.exe", "tool/toolbox.exe"])
    assert picked(exact, ["Tool", "tool"]) == "tool/bin/Tool.exe"                    # the app's own name, wherever it is
    held = archive("held", ["VSCodium/bin/tunnel.exe", "VSCodium/Codium.exe", "VSCodium/a.exe"])
    assert picked(held, ["VSCodium", "vscodium"]) == "VSCodium/Codium.exe"           # a name the app's holds
    none = archive("none", ["app/zz.exe", "app/deep/aa.exe", "app/bb.exe", "app/unins000.exe", "app/updater.exe", "app/crashpad_handler.exe"])
    assert picked(none, ["Something Else", "else"]) == "app/bb.exe"                  # the top first, then the alphabet; never a helper
    spaced = archive("spaced", ["My Tool/My-Tool.exe", "My Tool/mytool64.exe"])
    assert picked(spaced, ["My Tool", "my_tool"]) == "My Tool/My-Tool.exe"           # without case or punctuation
    with pytest.raises(install.InstallError, match="couldn't find the program in the archive"):
        install._find_exe(archive("empty", ["x/readme.txt", "x/unins000.exe"]), ["x"])


# CR1, #981: tests/test_backend.py is skipped whole on Windows (the VM's tier 1 has no PySide6), so no rule of a
# start, a hand-over, the window or a Quit runs in the Windows suite, and nothing said what proves them there.
# Giving the VM's Python PySide6 is a unit of its own (the owner's away decision of Dec 30 on #1079's skip list;
# #1058 has what fails with it). Until then docs/testing.md says what stands in, and is held to the list here.
def test_testing_md_says_what_stands_in_on_windows_for_the_test_files_that_need_pyside6():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "tests", "skips", "windows.txt"), encoding="utf-8") as f:
        whole = [line.split("::*")[0] for line in f if "::*" in line and "No module named 'PySide6'" in line]
    assert "tests/test_backend.py" in whole and len(whole) >= 3, whole
    with open(os.path.join(here, "docs", "testing.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split())
    assert ("The Windows tier's Python has no PySide6, so a test file that imports it at its top is skipped there whole, by its `::*` "
            "line in `tests/skips/windows.txt`: `tests/test_backend.py` among them, which holds the rules of a start, a hand-over "
            "(R1.9), the window and a Quit (R1.7). No test of the suite proves those rules on Windows.") in said
    assert ('What stands in for them is the Windows VM run of each pull request that changes one: its description lists, under "For the '
            'Windows VM", what is proven on the installed build') in said


def test_a_reinstall_that_changes_no_entry_keeps_the_apps_recorded_entry(monkeypatch, tmp_path):
    """R15.8.1 (PR #1037's review, P1-1): the entry recorded with the install is the app's. A
    first install can take one whose name only holds the app's ("Foo Tool", a setup for the user
    beside a machine-wide "Foo"), and an installer that then puts the same version back changes
    no entry: the name-only guess came first, the record took the other product's entry and its
    scope, and Uninstall would have run that one's uninstaller."""
    own, other = entry("HKCU", "{A}", "Foo Tool", "1.0"), entry("HKLM", "Foo_is1", "Foo", "1.0")
    there = {"HKCU\\{A}": own, "HKLM\\Foo_is1": other}
    rec = _installer_ran(monkeypatch, tmp_path, there, {"entry": dict(own)})
    assert rec["entry"] == own and rec["scope"] == "me"
    assert w.changed_entry(there, dict(there), ["Foo", "foo"], own) == own
    # what the entry says now is recorded, not what the record held of it
    assert w.changed_entry(there, dict(there), ["Foo", "foo"], {"hive": "HKCU", "key": "{A}"}) == own
    # a recorded entry that is gone: the one by the app's name, as with no record
    assert w.changed_entry({"HKLM\\Foo_is1": other}, {"HKLM\\Foo_is1": other}, ["Foo", "foo"], own) == other
    assert _installer_ran(monkeypatch, tmp_path, {"HKLM\\Foo_is1": other}, {"entry": dict(own)})["entry"] == other
    assert _installer_ran(monkeypatch, tmp_path, {"HKLM\\Foo_is1": other}, {})["scope"] == "everyone"
    # a record with an entry that names no key (never written so) is no entry to keep
    assert w.changed_entry(there, dict(there), ["Foo", "foo"], {"DisplayName": "Foo Tool"}) == other
    # and an entry the installer did change still comes before the recorded one
    newer = entry("HKLM", "Foo_is1", "Foo", "1.1")
    assert w.changed_entry(there, {**there, "HKLM\\Foo_is1": newer}, ["Foo", "foo"], own) == newer


def _registry(monkeypatch, keys: dict):
    """Windows' Uninstall keys as `keys` has them, {(hive, 32-bit view, key): values}, on any OS."""
    import sys
    import types

    class Key:
        def __init__(self, at):
            self.at = at

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(parent, sub, reserved=0, access=0):
        if not isinstance(parent, Key):
            at = (parent, bool(access & reg.KEY_WOW64_32KEY))
            if sub != w.UNINSTALL or not [k for k in keys if k[:2] == at]:
                raise FileNotFoundError(2, sub)
            return Key(at)
        if (*parent.at, sub) not in keys:
            raise FileNotFoundError(2, sub)
        return Key((*parent.at, sub))

    def enum_key(key, i):
        subs = [k[2] for k in keys if k[:2] == key.at]
        if i >= len(subs):
            raise OSError(259, "No more data is available")
        return subs[i]

    def query(key, name):
        if name not in keys[key.at]:
            raise FileNotFoundError(2, name)
        return keys[key.at][name], 0
    reg = types.SimpleNamespace(HKEY_CURRENT_USER="HKCU", HKEY_LOCAL_MACHINE="HKLM", KEY_READ=0x20019, KEY_WOW64_64KEY=0x100,
                                KEY_WOW64_32KEY=0x200, OpenKey=open_key, EnumKey=enum_key, QueryValueEx=query)
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(w, "IS_WINDOWS", True)


@pytest.mark.parametrize("name", [5, b"Git", ["Git", "x"], None], ids=["a number", "bytes", "a list", "nothing"])
def test_an_uninstall_entry_whose_name_isnt_text_is_an_entry_without_one(monkeypatch, tmp_path, name):
    """R15.8.1, R15.12 (PR #1037's review, P1-2): the registry holds what any program wrote, and a
    DisplayName may be a number (REG_DWORD), bytes (REG_BINARY) or a list (REG_MULTI_SZ). Every
    reader of the entries took it for text: one such key of an unrelated program made a
    same-version install raise after its installer ran, and the scan for outside installs with it.
    A value that isn't the text its field holds is left out where the entries are read."""
    odd = {"DisplayName": name, "DisplayVersion": 7, "UninstallString": b"x", "QuietUninstallString": ["a"], "InstallLocation": 1,
           "DisplayIcon": 2, "Publisher": 3, "WindowsInstaller": 1, "SystemComponent": 0}
    _registry(monkeypatch, {("HKLM", False, "Odd"): odd,
                            ("HKLM", True, "Git_is1"): {"DisplayName": "Git", "DisplayVersion": "2.47.1", "UninstallString": "C:\\Git\\unins000.exe"},
                            ("HKCU", False, "Tool"): {"DisplayName": "Tool", "WindowsInstaller": 1, "SystemComponent": 1}})
    there = w.uninstall_entries()
    git = {"hive": "HKLM", "key": "Git_is1", "wow32": True, "DisplayName": "Git", "DisplayVersion": "2.47.1", "UninstallString": "C:\\Git\\unins000.exe"}
    assert there == {"HKLM\\Odd": {"hive": "HKLM", "key": "Odd", "wow32": False, "WindowsInstaller": 1, "SystemComponent": 0}, "HKLM32\\Git_is1": git,
                     "HKCU\\Tool": {"hive": "HKCU", "key": "Tool", "wow32": False, "DisplayName": "Tool", "WindowsInstaller": 1, "SystemComponent": 1}}
    # each reader of every entry: the entry an installer left as it was, an entry by its name, and what is installed
    assert w.changed_entry(there, dict(there), ["Git", "git"]) == git
    assert w.find_entry(there, ["Git"]) == git
    monkeypatch.setattr(w, "powershell", lambda *a, **kw: "[]")
    monkeypatch.setattr(w, "start_menu", lambda scope: str(tmp_path / scope))
    monkeypatch.setenv("ProgramData", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path)), monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert w.inventory() == {"git": ("Windows apps (Git)", "2.47.1")}


@pytest.mark.parametrize("display, forms", [
    # the version or architecture a name ends in goes, in any of the ways setups write them
    ("Git", {"git"}), ("Git version 2.47.1", {"gitversion2471", "git"}), ("Git 2.47.1 (x64)", {"git2471x64", "git"}),
    ("WinMerge 2.16.58.2 x64", {"winmerge216582x64", "winmerge"}), ("git (64-bit)", {"git64bit", "git"}), ("Tool (X64)", {"toolx64", "tool"}),
    ("7-Zip 24.08 (x64)", {"7zip2408x64", "7zip"}), ("KeePassXC 2.7.9", {"keepassxc279", "keepassxc"}), ("Tool 1.2 (x86)", {"tool12x86", "tool"}),
    ("Tool (32-bit) ", {"tool32bit", "tool"}), ("Notepad 2", {"notepad2", "notepad"}), ("Paint Tool 2.0", {"painttool20", "painttool"}),
    # a number or an architecture inside a name is part of it: nothing after it is a version
    ("Paint 3D", {"paint3d"}), ("Notepad 2 Plus", {"notepad2plus"}), ("Microsoft 365 Apps for enterprise - en-us", {"microsoft365appsforenterpriseenus"}),
    ("Foo x64 Tools", {"foox64tools"}), ("Foo (64-bit) Helper", {"foo64bithelper"}), ("Windows 10 Update Assistant", {"windows10updateassistant"}),
    ("Foo 3D Studio", {"foo3dstudio"}), ("Python 3 Docs", {"python3docs"}),
    # and inside one that ends in a version too, only the end goes
    ("Python 3 Docs 1.2", {"python3docs12", "python3docs"}), ("Foo x64 Tools 2.0 (x64)", {"foox64tools20x64", "foox64tools"}),
    ("2.0", {"20"}), ("", set()), ("--", set()),
])
def test_an_entrys_name_is_known_whole_and_without_the_version_or_architecture_it_ends_in(monkeypatch, tmp_path, display, forms):
    """R15.8.1, R15.12 (PR #1037's review, P1-3; CR1, #363's first half): the cut went from the
    first number or architecture anywhere in a name to its end, so "Paint 3D" was also "paint"
    and "Notepad 2 Plus" "notepad": another product, said to be installed outside AppKata
    (inventory), and since #999 the entry a same-version install recorded and would uninstall."""
    import reqdocs
    import re
    assert "whole or without the version or architecture it ends in" in re.sub(r"\s+", " ", reqdocs.item("R15.8.1"))
    assert w._name_forms(display) == forms
    there = {"HKLM\\x": entry("HKLM", "x", display)}
    for name in ("Paint", "Notepad", "Microsoft", "Foo", "Windows", "Python", "Git", "Tool"):
        assert (w.changed_entry(there, dict(there), [name]) is not None) == (w._norm(name) in forms), name
    monkeypatch.setattr(w, "uninstall_entries", lambda: there)
    monkeypatch.setattr(w, "powershell", lambda *a, **kw: "[]")
    monkeypatch.setattr(w, "start_menu", lambda scope: str(tmp_path / scope))
    monkeypatch.setenv("ProgramData", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path)), monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert set(w.inventory()) == forms


def test_an_entry_left_as_it_was_isnt_taken_by_a_name_of_one_or_two_letters(monkeypatch, tmp_path):
    """R15.8.1, R4.5 (PR #1037's review, P1-5): the scan for outside installs matches no name under
    three letters, so nothing says beforehand that such an app is installed, and its name or its
    repository's ("go", of x/go) is too little to say an entry the installer didn't touch is the
    app's: "Go 1.22" was recorded for an app Foo of x/go, and would have been uninstalled."""
    import re
    import reqdocs
    from appkata_core import foreign
    go = entry("HKLM", "{Go}", "Go 1.22", "1.22")
    there = {"HKLM\\{Go}": go, "HKCU\\qt": entry("HKCU", "qt", "Qt"), "HKCU\\r": entry("HKCU", "r", "R 4.4.1"), "HKCU\\vlc": entry("HKCU", "vlc", "VLC 3.0")}
    for names in (["Foo", "go"], ["Go", "go"], ["Go!", "x"], ["Q.t", "foo"], ["R", "r"], ["", "-"]):
        assert w.changed_entry(there, dict(there), names) is None, names
    assert "entry" not in {k: v for k, v in _installer_ran(monkeypatch, tmp_path, there, {}, {"name": "Foo", "repo": "x/go"}).items() if v}
    assert w.changed_entry(there, dict(there), ["Go", "vlc"]) == there["HKCU\\vlc"]         # three letters are a name
    # the same minimum as the scan's: an app under it is never found installed outside AppKata either
    assert w.NAME_MIN == 3
    monkeypatch.setattr(foreign, "inventory", lambda: {"go": ("Windows apps (Go 1.22)", "1.22"), "vlc": ("Windows apps (VLC 3.0)", "3.0")})
    monkeypatch.setattr(foreign, "adoptable", lambda db, urls: {})
    from appkata_core.db import DB
    db = DB(str(tmp_path / "appkata.db"))
    db.x("INSERT INTO apps(url, name, repo, releases) VALUES(?,?,?,?)", ("https://example.org/x/go", "Foo", "x/go", "[]"))
    db.x("INSERT INTO apps(url, name, repo, releases) VALUES(?,?,?,?)", ("https://example.org/x/vlc", "Player", "x/vlc", "[]"))
    foreign.scan(db)
    assert [r["url"] for r in db.all("SELECT url FROM foreign_installs")] == ["https://example.org/x/vlc"]
    # a recorded entry is the app's whatever its name's length, and so is one the installer changed
    assert w.changed_entry(there, dict(there), ["Go", "go"], go) == go
    assert w.changed_entry(there, {**there, "HKLM\\{Go}": {**go, "DisplayVersion": "1.23"}}, ["Go", "go"])["DisplayVersion"] == "1.23"
    assert "A name under three letters is none" in re.sub(r"\s+", " ", reqdocs.item("R15.8.1"))


def test_uninstall_commands():
    assert w.split_command('"C:\\P F\\unins000.exe" /SILENT') == ("C:\\P F\\unins000.exe", "/SILENT")
    assert w.split_command("C:\\Apps\\x\\uninst.exe") == ("C:\\Apps\\x\\uninst.exe", "")
    quiet = entry("HKCU", "k", "A", QuietUninstallString='"C:\\a\\u.exe" /quiet')
    assert w.uninstall_command(quiet) == ("C:\\a\\u.exe", "/quiet", False)
    msi = entry("HKLM", "{12345678-1234-1234-1234-123456789ABC}", "A", UninstallString="MsiExec.exe /X{12345678-1234-1234-1234-123456789ABC}",
                WindowsInstaller=1)
    assert w.uninstall_command(msi) == ("msiexec.exe", "/x {12345678-1234-1234-1234-123456789ABC} /qn /norestart", True)
    inno = entry("HKCU", "x_is1", "A", UninstallString='"C:\\a\\unins000.exe"')
    assert w.uninstall_command(inno, "inno") == ("C:\\a\\unins000.exe", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART", False)
    nsis = entry("HKLM", "A", "A", UninstallString='"C:\\Program Files\\A\\Uninstall A.exe" /currentuser')
    assert w.uninstall_command(nsis, "electron") == ("C:\\Program Files\\A\\Uninstall A.exe", "/currentuser /S", True)
    sq = entry("HKCU", "app", "A", UninstallString='"C:\\Users\\u\\AppData\\Local\\app\\Update.exe" --uninstall')
    assert w.uninstall_command(sq, "squirrel") == ("C:\\Users\\u\\AppData\\Local\\app\\Update.exe", "--uninstall -s", False)


def test_path_edits():
    assert w.path_with("C:\\a;C:\\b", "C:\\x") == "C:\\a;C:\\b;C:\\x"
    assert w.path_with("C:\\a;C:\\x", "C:\\x") == "C:\\a;C:\\x"
    assert w.path_with("", "C:\\x") == "C:\\x"
    assert w.path_without("C:\\a;C:\\x;C:\\b", "C:\\x") == "C:\\a;C:\\b"


def test_command_links(tmp_path, monkeypatch):
    _UserPath(monkeypatch)                                          # never the tester's own PATH (CR1, #947)
    text = w.shim_text("C:\\Programs\\localsend\\current\\localsend.exe")
    assert text.startswith(w.SHIM_MARK) and '@"C:\\Programs\\localsend\\current\\localsend.exe" %*' in text
    p = w.write_shim(str(tmp_path), "localsend", "C:\\x.exe")
    assert os.path.basename(p) == "localsend.cmd"
    w.write_shim(str(tmp_path), "localsend", "C:\\y.exe")         # its own: replaced
    (tmp_path / "mine.cmd").write_text("@echo hello\r\n")
    # (#1025's review, P1-3: the refusal says why this file stops it, that it isn't the app's, and what to do; it said
    # only "exists already; not replacing it", here, of a junction's place and of a command link's on Linux)
    said = f"{tmp_path / 'mine.cmd'} is in the way: not one of this app's links (move it aside)"
    with pytest.raises(FileExistsError) as e:
        w.write_shim(str(tmp_path), "mine", "C:\\z.exe")             # someone else's: never
    assert str(e.value) == said == w.in_the_way(str(tmp_path / "mine.cmd"))
    with pytest.raises(FileExistsError) as e:
        w.make_junction(str(tmp_path), str(tmp_path / "mine.cmd"))  # nor a junction where something is
    assert str(e.value) == said
    from appkata_core import install
    assert install._link_refusal(str(tmp_path / "mine.cmd")) == said
    import reqdocs
    assert '("… is in the way: not one of this app\'s links (move it aside)")' in " ".join(reqdocs.item("R4.3.1.3").split())
    w.remove_shim(p)
    assert not os.path.exists(p)


def test_removing_a_command_link_leaves_a_file_the_user_put_in_its_place(windows_road, env, server, tmp_path, monkeypatch):
    # CR1, #369: write_shim never replaces a .cmd without AppKata's first line, and remove_shim deleted whatever was
    # at the recorded path: the user's own wrapper of the same name went at the app's next update that no longer
    # wanted the link, and at its uninstall. How it slipped past: the test removed only AppKata's own link. The
    # class is a path from a record taken for what was once written there, so both callers are run here.
    from appkata_core import install
    taken = []
    monkeypatch.setattr(w, "remove_from_user_path", taken.append)
    mine = tmp_path / "bin" / "mine.cmd"
    mine.parent.mkdir()
    mine.write_bytes(b"@echo my own script\r\n")
    w.remove_shim(str(mine))
    assert mine.read_bytes() == b"@echo my own script\r\n" and taken == []         # left, and its folder on the PATH
    root, base = server
    for removed_by in ("an update without the link", "the uninstall"):
        a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
        p = install.Portable(folder=str(tmp_path / "apps"), stable_name=True, command_dir=str(tmp_path / "bin"))
        rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a, "zip", [a], portable=p)
        (link,) = rec["shims"]
        assert w.is_shim(link)
        with open(link, "wb") as f:
            f.write(b"@echo off\r\nrem my wrapper\r\ntool.exe --quiet %*\r\n")           # the user's own, in its place
        if removed_by == "the uninstall":
            install.uninstall(env, APP["url"])
        else:
            a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
            rec = install.install(env, {**APP, "name": "Tool", "installVersion": "2.0"}, a2, "zip", [a2],
                                  portable=install.Portable(folder=str(tmp_path / "apps"), stable_name=True))
            assert rec["shims"] == []
            install.uninstall(env, APP["url"])
        with open(link, "rb") as f:
            assert f.read() == b"@echo off\r\nrem my wrapper\r\ntool.exe --quiet %*\r\n", removed_by
        os.remove(link)
    assert taken == []


class _UserPath:
    """A stand-in for the user's PATH (`HKCU\\Environment`), edited by windows.py's own rules."""

    def __init__(self, monkeypatch, value=""):
        self.value = value
        monkeypatch.setattr(w, "_user_path", self.update)

    def update(self, change):
        before, self.value = self.value, change(self.value)
        return self.value != before

    @property
    def folders(self):
        return [f for f in self.value.split(";") if f]


def test_the_last_command_link_takes_its_folder_off_the_path_only_when_appkata_put_it_there(tmp_path, monkeypatch):
    # CR1, #360: the folder came off the PATH with the last command link whoever had put it there. The command links
    # folder is a setting: pointed at a folder the user had on the PATH already, with their own programs in it, the
    # last link took their entry with it. How it slipped past: every test's folder was one AppKata had added. The
    # class is undoing what was never done, so what AppKata did is recorded, and the undo asks the record.
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    theirs, ours, default = str(tmp_path / "Tools"), str(tmp_path / "links"), w.command_dir_default()
    path = _UserPath(monkeypatch, f"C:\\Windows;{theirs}")
    for folder in (theirs, ours):
        one, two = w.write_shim(folder, "one", "C:\\one.exe"), w.write_shim(folder, "two", "C:\\two.exe")
        assert folder in path.folders
        w.remove_shim(one)
        assert folder in path.folders                           # not the last one
        with open(os.path.join(folder, "mine.cmd"), "wb") as f:
            f.write(b"@echo mine\r\n")                          # (the user's own .cmd beside them is no command link)
        w.remove_shim(two)
    assert path.folders == ["C:\\Windows", theirs] and w.path_added() == []       # theirs stays; AppKata's own went
    # the record outlasts the process, one folder at a time, and a folder is known by its name whatever its case
    w.write_shim(ours, "one", "C:\\one.exe")
    assert w.path_added() == [ours] and os.listdir(tmp_path / "data") == ["path-added.json"] and w.added_to_path(ours + os.sep)
    w.write_shim(ours, "two", "C:\\two.exe")
    assert w.path_added() == [ours]
    w.remove_shim(os.path.join(ours, "one.cmd"))
    w.remove_shim(os.path.join(ours, "two.cmd"))
    assert ours not in path.folders and w.path_added() == []
    # the default folder is AppKata's own: it comes off with no record of it (a record that was lost)
    w.write_shim(default, "one", "C:\\one.exe")
    os.remove(tmp_path / "data" / "path-added.json")
    w.remove_shim(os.path.join(default, "one.cmd"))
    assert path.folders == ["C:\\Windows", theirs]
    (tmp_path / "data" / "path-added.json").write_text("{not json")                 # a record that can't be read names none
    assert w.path_added() == [] and not w.added_to_path(theirs)
    import reqdocs
    assert "only if AppKata had added it" in " ".join(reqdocs.item("R15.6").split())


def test_a_command_link_is_written_in_the_code_page_cmd_reads_it_in_with_each_percent_sign_doubled(tmp_path, monkeypatch):
    # CR1, #348: the .cmd was written as UTF-8 with the program's path as it is. cmd.exe reads a batch file in the
    # computer's OEM code page, so "ö" arrived as two other characters and the link of every account named so said
    # "The system cannot find the path specified"; and it expands a % in the file, in quotes too.
    program = "C:\\Users\\Jörg\\AppData\\Local\\Programs\\100% Juice\\current\\tool.exe"
    written = b'@rem made by AppKata\r\n@"C:\\Users\\J\x94rg\\AppData\\Local\\Programs\\100%% Juice\\current\\tool.exe" %*\r\n'
    assert w.shim_bytes(program, "cp850") == w.shim_bytes(program, "cp437") == written
    assert w.shim_text("C:\\a%b%\\x.exe") == '@rem made by AppKata\r\n@"C:\\a%%b%%\\x.exe" %*\r\n'
    # a letter the code page has none for: the path by Windows' short names, and where there is none, or the volume
    # keeps none (Windows then answers with the path as it is), no link and the reason
    theirs = "C:\\Users\\Женя\\tool.exe"
    assert w.shim_bytes(theirs, "cp866") == '@rem made by AppKata\r\n@"C:\\Users\\Женя\\tool.exe" %*\r\n'.encode("cp866")
    assert w.shim_bytes(theirs, "cp850", short=lambda p: "C:\\Users\\6A3F~1\\tool.exe") == b'@rem made by AppKata\r\n@"C:\\Users\\6A3F~1\\tool.exe" %*\r\n'
    for answer in ("", theirs):
        with pytest.raises(w.NoCommandLink) as e:
            w.shim_bytes(theirs, "cp850", short=lambda p: answer)
        assert str(e.value) == "the Command Prompt's code page (850) can't write C:\\Users\\Женя\\tool.exe, and Windows has no short name for it"
    # the file is those bytes, and one written in any code page is known as the app's own again by its first line
    monkeypatch.setattr(w, "oem_encoding", lambda: "cp850")
    monkeypatch.setattr(w, "add_to_user_path", lambda folder: None)             # (never the tester's own PATH: #947)
    p = w.write_shim(str(tmp_path / "bin"), "tool", program)
    with open(p, "rb") as f:
        assert f.read() == written
    assert w.is_shim(p) and w.write_shim(str(tmp_path / "bin"), "tool", "C:\\x.exe") == p
    monkeypatch.setattr(w, "short_path", lambda p: "")
    with pytest.raises(w.NoCommandLink):
        w.write_shim(str(tmp_path / "none"), "tool", theirs)
    assert not os.path.exists(tmp_path / "none")                                # ...and nothing was made for it
    (tmp_path / "bin" / "mine.cmd").write_bytes(b"\xff\xfe@rem made by AppKata\r\n")
    assert not w.is_shim(str(tmp_path / "bin" / "mine.cmd")) and not w.is_shim(str(tmp_path / "bin" / "gone.cmd"))
    import reqdocs
    r15_6 = " ".join(reqdocs.item("R15.6").split())
    assert "written in the code page `cmd.exe` reads it in" in r15_6 and "each `%` in the path doubled" in r15_6


def test_an_app_whose_path_no_command_link_can_be_written_for_is_installed_without_one_and_says_why(windows_road, env, server, tmp_path, monkeypatch):
    # CR1, #348: the one path no .cmd can name (a letter outside the code page, on a volume without short names) is
    # no failed install: the app is there with its shortcut, and the record says why it has no command (R4.3.1.3).
    from appkata_core import install
    root, base = server
    monkeypatch.setattr(w, "oem_encoding", lambda: "cp850")
    monkeypatch.setattr(w, "short_path", lambda p: "")
    apps = tmp_path / "Женя" / "apps"
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder=str(apps), app_menu=True, stable_name=True, command_dir=str(tmp_path / "bin"))
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a, "zip", [a], portable=p)
    assert rec["shims"] == [] and not os.path.exists(tmp_path / "bin") and len(windows_road["made"]) == 1 and os.path.exists(rec["exec"])
    assert rec["commandRefused"] == f"the Command Prompt's code page (850) can't write {rec['exec']}, and Windows has no short name for it"
    monkeypatch.setattr(w, "short_path", lambda p: "C:\\6A3F~1\\tool.exe")      # (short names since: the next update makes it)
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert "commandRefused" not in rec and rec["shims"] == [str(tmp_path / "bin" / "tool.cmd")]
    install.uninstall(env, APP["url"])


# CR1, #687 (found by the session that fixed #407). The owner's decision on #407 names no system: no command link
# for a name that is already a command, or a reserved one, and the install says why. Its check was written into
# Linux's activation alone, so Windows wrote `<app>.cmd` for any name. How it slipped past: the rule was a step of
# one system's road and not a question each road asks. So Windows' road asks it too, in its own terms (PATHEXT's
# endings, the Command Prompt's built-in commands), at an install and at AppKata's start, and says the same words.
#
# PR #1085's review, P1-16 and P1-3. That check read the PATH of the running AppKata, which is whatever started it
# said, and told the link's own file from a command by the spelling of its path. A start from a terminal with more
# on its PATH, or a PATH that names the links folder another way, removed a working link, and the next start wrote
# it again. How they slipped past: the test gave the check one PATH, the process's own, and named the links folder
# one way. The class is "this computer" asked of this process. So the PATH is the one Windows keeps for the user
# and the computer, the link is the same file however it is reached, and the test's process has a PATH of its own
# that must not count.
def test_on_windows_no_command_link_is_made_for_a_name_that_is_a_command_or_a_reserved_one(windows_road, env, server, tmp_path, monkeypatch):
    import reqdocs
    from appkata_core import install
    j, git_cmd, tools_ = os.path.join, "C:\\Git\\cmd", "C:\\Tools"
    there = {j("C:\\Git\\cmd", "hub.EXE"), j("C:\\Tools", "tool.BAT"), j("C:\\Links", "mine.CMD"), j("C:\\Tools", "notes.txt")}
    path = 'C:\\Empty;"C:\\Git\\cmd";;C:\\Tools; C:\\Links'

    def ask(name):
        return install.command_link_refusal_windows(name, j("c:\\links", name + ".cmd"), path, ".COM;.EXE;.BAT;.CMD", lambda p: p in there,
                                                    lambda a, b: False)
    for name in ("git", "python3", "Python3", "ssh", "cmd", "CMD", "dir", "Start", "powershell", "winget", "nul", "COM1", "lpt9"):
        assert ask(name) == f"{name} is a name kept for the system's own command", name
    assert ask("hub") == f"hub is already a command on this computer ({j(git_cmd, 'hub.EXE')})"
    assert ask("tool") == f"tool is already a command on this computer ({j(tools_, 'tool.BAT')})"
    assert ask("mine") == ""                                    # the link's own file is no other command
    assert ask("notes") == "" and ask("free") == ""             # an ending PATHEXT doesn't have starts nothing
    # P1-3: the link's own file reached by another spelling of its folder (a short name, a junction, a `subst` drive) is still
    # the link, by what the disk says of the two; a file that only has its name, in a folder that is another, is a command
    short, drive, link_at = j("C:\\LINKS~1", "mine.CMD"), j("L:\\", "mine.CMD"), j("c:\\links", "mine.cmd")
    asked = []

    def same(a, b):
        asked.append((a, b))
        if a == j("C:\\Gone", "mine.CMD"):
            raise FileNotFoundError(a)
        return a in (short, drive)

    def by(path, more=()):
        return install.command_link_refusal_windows("mine", link_at, path, ".COM;.EXE;.BAT;.CMD", lambda p: p in {*there, short, drive, *more}, same)
    assert by("C:\\LINKS~1;L:\\;C:\\Links") == "" and asked == [(short, link_at), (drive, link_at)]      # (its own spelling asks nothing)
    other = j("C:\\Tools", "mine.CMD")
    assert by("C:\\LINKS~1;C:\\Tools", [other]) == f"mine is already a command on this computer ({other})"
    gone = j("C:\\Gone", "mine.CMD")                              # one the disk can't compare is not shown to be the link
    assert by("C:\\Gone", [gone]) == f"mine is already a command on this computer ({gone})"
    # the road: an app whose name a program on the PATH answers to is installed without the link, and says why
    root, base = server
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "tool.EXE").write_text("")
    # P1-16: the PATH is the one Windows keeps for the computer and the user. This AppKata's own, as a terminal with a
    # tool's shell gives it, has a `tool.EXE` of its own from here on, and an ending Windows' PATHEXT doesn't have
    theirs = tmp_path / "a terminal's own"
    theirs.mkdir()
    (theirs / "tool.EXE").write_text("")
    (tools / "tool.PY").write_text("")
    monkeypatch.setenv("PATH", str(theirs))
    monkeypatch.setenv("PATHEXT", ".PY;.EXE")
    kept = {"path": ";".join([str(tools), str(tmp_path / "bin again")]), "pathext": ".COM;.EXE;.CMD"}
    monkeypatch.setattr(w, "new_process_variable", lambda name: kept[name.lower()])
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, stable_name=True, command_dir=str(tmp_path / "bin"))
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    rec = install.install(env, app, a, "zip", [a], portable=p)
    link = str(tmp_path / "bin" / "tool.cmd")
    said = f"tool is already a command on this computer ({tools / 'tool.EXE'})"
    assert rec["shims"] == [] and not os.path.exists(link) and rec["commandRefused"] == said
    assert len(windows_road["made"]) == 1 and os.path.exists(rec["exec"])       # installed all the same, with its shortcut
    assert rec["options"]["commandLink"] is True                                # the option stays on

    def record():
        import json
        return json.loads(env.one("SELECT record FROM installs WHERE url=?", (APP["url"],))["record"])
    assert not install.refresh_command_link(env, app, p) and record()["commandRefused"] == said     # nothing changed: nothing stored
    os.remove(tools / "tool.EXE")                               # the name is free: AppKata's next start writes the link
    assert install.refresh_command_link(env, app, p)
    assert record()["shims"] == [link] and "commandRefused" not in record() and w.is_shim(link)
    assert not install.refresh_command_link(env, app, p)
    # P1-3: the links folder is on that PATH under another name too (a junction to it): the link it finds there is the
    # app's own, and no start removes it
    if os.name == "nt":
        w.make_junction(str(tmp_path / "bin"), str(tmp_path / "bin again"))
    else:
        os.symlink(tmp_path / "bin", tmp_path / "bin again")
    assert os.path.isfile(tmp_path / "bin again" / "tool.cmd") and install.command_link_refusal_windows("tool", link) == ""
    assert not install.refresh_command_link(env, app, p) and record()["shims"] == [link] and w.is_shim(link)
    (tools / "tool.COM").write_text("")                         # ...and a command of that name installed since takes it away again
    assert install.refresh_command_link(env, app, p)
    assert record()["shims"] == [] and not os.path.exists(link)
    assert record()["commandRefused"] == f"tool is already a command on this computer ({tools / 'tool.COM'})"
    with open(link, "w") as f:                                  # the user's own file at the link's place is never removed
        f.write("@echo mine\n")
    os.remove(tools / "tool.COM")
    assert install.refresh_command_link(env, app, p) and "in the way" in record()["commandRefused"] and open(link).read() == "@echo mine\n"
    os.remove(link)
    install.uninstall(env, APP["url"])
    rule = " ".join(reqdocs.item("R15.6").split())
    assert ("As on Linux (R4.3.1.3), no command link is made for a name that is already a command on this computer (a file with one "
            "of `PATHEXT`'s endings, such as `git.exe`, in a folder of the PATH or in Windows' system folder), or that is kept for "
            "the system's own commands whether or not they are installed") in rule.replace(
                "; the PATH is the computer's and the user's as Windows keeps them, which a terminal opened afterward gets, and not the one "
                "AppKata itself was started with; the link's own file is no such command, by whatever path a folder of the PATH reaches it", "")
    assert "and not the one AppKata itself was started with" in rule and "by whatever path a folder of the PATH reaches it" in rule
    if os.name == "nt":                                          # Windows' own: the computer's PATH has its system folder, whatever this
        monkeypatch.setenv("PATH", str(tmp_path))                # process was started with, and PATHEXT its endings
        monkeypatch.setenv("PATHEXT", ".PY")
        folders = [os.path.normcase(os.path.normpath(f)) for f in NEW_PROCESS_VARIABLE("Path").split(";") if f]
        assert os.path.normcase(os.path.normpath(SYSTEM_FOLDER())) in folders and os.path.normcase(str(tmp_path)) not in folders
        assert not any("%" in f for f in folders) and ".EXE" in NEW_PROCESS_VARIABLE("PATHEXT").upper().split(";")
        assert NEW_PROCESS_VARIABLE("AppKata no such variable") == ""
    assert install.WINDOWS_RESERVED_COMMANDS.isdisjoint(n for n in install.WINDOWS_RESERVED_COMMANDS if n != n.lower())


# The walk thru of Dec 31, item 28 (B). Windows' list of names no command link takes had its shells and tools, and
# not the optional parts of Windows a user reaches by name in a terminal: its OpenSSH tools, the Linux subsystem's
# commands and the terminal. Five of the eight were refused all the same, through R4.3.1.3's list, which is Linux's
# and holds them for Linux's reasons; `ssh-keygen`, `wsl` and `wt` were free, so on a computer without that part an
# app of the name got the command, and answered for a part of Windows that isn't installed.
# How it slipped past: #687's list was written from the commands AppKata itself runs and the Command Prompt's own,
# and what is kept "whether or not they are installed" was never asked of Windows' optional parts. So Windows' own
# list holds all eight by itself, and a link made before a name was kept goes at AppKata's next start.
# (#1107's review, question 7: the requirement names a class, "its OpenSSH tools, its Linux subsystem's commands", and
# the list held eight names of it; `ssh-keyscan`, `wslconfig` and `wslg` were free, and `ssh-add` held only by Linux's list)
WINDOWS_OPTIONAL_PARTS = ("ssh", "scp", "sftp", "ssh-keygen", "ssh-agent", "ssh-add", "ssh-keyscan", "wsl", "wslconfig", "wslg", "bash", "wt")


def test_on_windows_no_command_link_takes_the_name_of_its_ssh_tools_its_linux_subsystem_or_its_terminal(windows_road, env, server, tmp_path,
                                                                                                         monkeypatch):
    import json
    import re
    import reqdocs
    from appkata_core import install
    monkeypatch.setattr(install, "RESERVED_COMMANDS", frozenset())      # Windows' own list holds them, whatever Linux's does

    def ask(name):
        return install.command_link_refusal_windows(name, os.path.join("c:\\links", name + ".cmd"), "C:\\Empty", ".COM;.EXE;.BAT;.CMD",
                                                    lambda p: False, lambda a, b: False)
    for name in WINDOWS_OPTIONAL_PARTS:
        assert name in install.WINDOWS_RESERVED_COMMANDS, name
        for said in (name, name.upper(), name.capitalize()):    # none of them is installed here: kept all the same
            assert ask(said) == f"{said} is a name kept for the system's own command", said
    assert ask("ssh-copy-id") == "" and ask("wtf") == ""        # the names themselves, and nothing that starts with one
    # the start-time check (#687): a link of such a name, made while the name was free, goes at AppKata's next start
    root, base = server
    monkeypatch.setattr(w, "new_process_variable", lambda name: {"path": str(tmp_path / "none"), "pathext": ".COM;.EXE;.CMD"}[name.lower()])
    a = Asset(_plain_zip(root, "1.0", "wt.exe"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, stable_name=True, command_dir=str(tmp_path / "bin"))
    app = {**APP, "name": "wt", "installVersion": "1.0"}
    link = str(tmp_path / "bin" / "wt.cmd")
    with monkeypatch.context() as before:
        before.setattr(install, "WINDOWS_RESERVED_COMMANDS", install.WINDOWS_RESERVED_COMMANDS - set(WINDOWS_OPTIONAL_PARTS))
        rec = install.install(env, app, a, "zip", [a], portable=p)
        assert rec["shims"] == [link] and w.is_shim(link) and "commandRefused" not in rec
        assert not install.refresh_command_link(env, app, p)    # as it was: the link stays

    def record():
        return json.loads(env.one("SELECT record FROM installs WHERE url=?", (APP["url"],))["record"])
    assert install.refresh_command_link(env, app, p)
    assert record()["shims"] == [] and not os.path.exists(link)
    assert record()["commandRefused"] == "wt is a name kept for the system's own command"
    assert record()["options"]["commandLink"] is True and not install.refresh_command_link(env, app, p)
    install.uninstall(env, APP["url"])
    rule = " ".join(reqdocs.item("R15.6").split())
    assert ("and on Windows also the Command Prompt's built-in commands (`dir`, `copy`, `start`), the shells and tools of Windows (`cmd`, "
            "`powershell`, `winget`, `reg`), its OpenSSH tools, its Linux subsystem's commands and its terminal (`ssh`, `scp`, `sftp`, "
            "`ssh-keygen`, `ssh-agent`, `ssh-add`, `ssh-keyscan`, `wsl`, `wslconfig`, `wslg`, `bash`, `wt`) and the device names (`con`, `nul`).") in rule
    listed = rule[rule.index("its OpenSSH tools"):rule.index("and the device names")]
    assert set(re.findall(r"`([^`]+)`", listed)) == set(WINDOWS_OPTIONAL_PARTS)


ME = "S-1-5-21-1-2-3-1001"


def rule(sid, rights, inh=3, prop=0, kind="Allow"):
    return {"sid": sid, "rights": rights, "type": kind, "inh": inh, "prop": prop}


FULL, RX = 0x1F01FF, 0x1200A9


def test_folder_permissions():
    app = {"owner": ME, "protected": True, "rules": [rule(ME, FULL), rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX)]}
    assert w.acl_problem(app, ME, root=False) == ""
    assert "inherits" in w.acl_problem({**app, "protected": False}, ME, root=False)
    assert "another account" in w.acl_problem({**app, "owner": "S-1-5-21-9-9-9-1002"}, ME, root=False)
    loose = {**app, "rules": app["rules"] + [rule(w.AUTH_USERS, 0x1301BF)]}       # Modify
    assert w.AUTH_USERS in w.acl_problem(loose, ME, root=False)
    root = {"owner": w.ADMINS, "protected": True,
            "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.CREATOR_OWNER, 0x10000000, prop=2),
                      rule(w.USERS, RX), rule(w.USERS, w.APPEND_DATA, inh=0)]}
    assert w.acl_problem(root, ME, root=True) == ""
    # Windows' default for C:\: Authenticated Users may change everything created under it
    default = {**root, "protected": True, "rules": root["rules"] + [rule(w.AUTH_USERS, 0x1301BF, prop=2)]}
    assert w.acl_problem(default, ME, root=True) != ""
    # creating folders is fine on the Programs folder itself, not on an app's folder
    assert w.acl_problem({**app, "rules": app["rules"] + [rule(w.USERS, w.APPEND_DATA, inh=0)]}, ME, root=False) != ""
    # the Programs folder is every account's to install into (CR1, #343): Administrators' is fine for each of them, and one
    # account's own is nobody's to rely on, its owner's included, as is one that grants one account more than the others
    other = "S-1-5-21-9-9-9-1002"
    assert w.acl_problem(root, other, root=True) == "" and w.acl_problem({**root, "owner": w.SYSTEM}, other, root=True) == ""
    assert w.acl_problem({**root, "owner": ME}, ME, root=True) == "it belongs to your account and not to Administrators"
    assert w.acl_problem({**root, "owner": ME}, other, root=True) == "it belongs to another account"
    assert w.acl_problem({**root, "rules": root["rules"] + [rule(ME, FULL)]}, ME, root=True) == "your account can change it"
    assert w.acl_problem({**root, "rules": root["rules"] + [rule(ME, FULL)]}, other, root=True) == f"another account ({ME}) can change it"
    assert w.acl_problem(app, ME, root=False) == "" and w.acl_problem(app, other, root=False) == "it belongs to another account"
    # a grant to OWNER RIGHTS is the owner's own and names no other account: whose the folder is is asked first, as it was
    owners = [rule(w.OWNER_RIGHTS, FULL)]
    assert w.acl_problem({**root, "rules": root["rules"] + owners}, other, root=True) == ""
    assert w.acl_problem({**app, "rules": app["rules"] + owners}, ME, root=False) == ""
    assert w.acl_problem({**app, "rules": app["rules"] + owners}, other, root=False) == "it belongs to another account"
    assert w.acl_problem({**root, "owner": ME, "rules": root["rules"] + owners}, ME, root=True) == "it belongs to your account and not to Administrators"
    assert w.acl_problem({**root, "rules": root["rules"] + owners + [rule(ME, FULL)]}, ME, root=True) == "your account can change it"


def test_mark_of_the_web_text():
    assert w.zone_identifier("https://x/y.exe") == "[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://x/y.exe\r\n"


def test_signature_verdicts():
    assert w.signature_verdict("Valid") == "signed"
    assert w.signature_verdict("HashMismatch") == "bad"
    assert w.signature_verdict("NotSigned") == "" and w.signature_verdict("NotTrusted") == "" and w.signature_verdict("") == ""


def A(name, size=1):
    return Asset(name=name, url="https://h/" + name, size=size)


def test_windows_prefers_portable_files():
    rel = [A("App-1.2-x64.msi"), A("App-Setup-1.2.exe"), A("App-1.2-win-x64.zip"), A("App-1.2-portable.exe"), A("App-1.2.msix"),
           A("App-1.2-x86_64.AppImage"), A("App-1.2-linux.tar.gz")]
    kinds = [(c.kind, c.asset.name) for c in candidates(rel, "windows", "x86_64")]
    assert kinds == [("zip", "App-1.2-win-x64.zip"), ("exe", "App-1.2-portable.exe"), ("msi", "App-1.2-x64.msi"),
                     ("exe", "App-Setup-1.2.exe"), ("msix", "App-1.2.msix")]
    assert choose(rel, "windows", "x86_64").asset.name == "App-1.2-win-x64.zip"
    assert choose([A("App-Setup-1.2.exe"), A("App-1.2-x64.msi")], "windows", "x86_64").asset.name == "App-1.2-x64.msi"
    assert choose([A("App-Setup-1.2.exe"), A("App-1.2-portable.exe")], "windows", "x86_64").asset.name == "App-1.2-portable.exe"
    # Linux is unchanged
    assert choose(rel, "linux", "x86_64").asset.name == "App-1.2-x86_64.AppImage"


def test_long_paths():
    if os.name == "nt":
        assert w.long_path("C:\\x" + "\\x" * 130).startswith("\\\\?\\C:\\") and w.long_path("C:\\short") == "C:\\short"
    else:
        assert w.long_path("/x" * 200) == "/x" * 200


# ---------------------------------------------------------------- on Windows itself (the test VM)
on_windows = pytest.mark.skipif(os.name != "nt", reason="needs Windows")


def _the_users_own(folder) -> str:
    """On Windows: make a folder of the test's this session's user's own, and hand back the user's SID. pytest makes its folders
    as Python makes one for its user alone, with a grant to OWNER RIGHTS and none that names the user, and a session with
    administrator rights, as the test VM's is, makes them Administrators'. Such a folder gives the user nothing without those
    rights (R15.4.3; read 3 of #815, R3-3), so no Everyone folder is made in it; as the user's own it is the user's to make
    folders in, by that grant (read 5 of #815, L1).
    The grant is set again once the folder has its new owner: Windows turns a grant to OWNER RIGHTS into one that is only for
    what is made in the folder when the owner changes, so that a new owner is given nothing by it (the first run on Windows
    with this helper: the owner was the user, and the folder gave the user nothing)."""
    me = w.read_acl(str(folder))[1]
    for asked in (["/setowner", f"*{me}"], ["/grant:r", f"*{w.OWNER_RIGHTS}:(OI)(CI)F"]):
        done = w.run_hidden(["icacls", str(folder), *asked])
        assert done.returncode == 0, (asked, done.stdout + done.stderr)
    acl = w.read_acl(str(folder))[0]
    assert acl["owner"] == me and w.makes_folders(acl, w.user_sids(acl, me)), acl
    return me


ALL_USERS_PROGRAMS = getattr(w, "all_users_programs", None)
# how the script with administrator rights reads where the all-users Start menu is: the computer's own registration of it, its two
# names filled in from the registry and from Windows' system folder (test_the_all_users_start_menu_is_where_windows_says_it_is)
MENU_STEP = ("$menu = Filled (Registered '%s' 'Common Programs') 'ProgramData' (Filled (Registered '%s' 'ProgramData') 'SystemDrive' "
             "([Environment]::SystemDirectory.Substring(0, 2)))" % (w.SHELL_FOLDERS, w.PROFILE_LIST))
DRIVE_ROOT, DRIVE_TYPE = getattr(w, "drive_root", lambda path: ""), getattr(w, "drive_type", None)


@pytest.fixture
def winenv(tmp_path, monkeypatch, env):
    """Start menus inside the test folder, so nothing lands in the real ones. The all-users one is
    where Windows says it is and nowhere the environment says (CR1, #784), so what stands in for
    it is Windows' answer (all_users_programs), on Windows too: the tests whose step with
    administrator rights is a stand-in make their "shortcuts" there. `ProgramData` names the
    same folder, and is read by nothing that makes or deletes a shortcut. A test that runs the
    real script puts Windows' own answer back, and cleans up in the real Start menu."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))
    menu = str(tmp_path / "programdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    monkeypatch.setattr(w, "all_users_programs", lambda: menu, raising=False)
    return env


def _tool_zip(root, version: str) -> str:
    """A portable app: a copy of Windows' ping.exe, which can be left running."""
    import shutil
    import zipfile
    name = f"tool-{version}-win-x64.zip"
    src = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "PING.EXE")
    with zipfile.ZipFile(root / name, "w") as z:
        z.write(src, f"tool-{version}/tool.exe")
    return name


@on_windows
def test_portable_zip_for_me(winenv, server, tmp_path):
    """Junction, Start-menu shortcut, .cmd command link on the PATH, files in use, uninstall (R15.5, R15.6, R15.9)."""
    import subprocess
    import time
    from appkata_core import install
    root, base = server
    bin_dir = str(tmp_path / "bin")
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, stable_name=True, command_dir=bin_dir, keep=1)
    app = {**APP, "name": "Tool"}
    try:
        n = _tool_zip(root, "1.0")
        a = Asset(n, f"{base}/{n}")
        rec = install.install(winenv, {**app, "installVersion": "1.0"}, a, "zip", [a], portable=p)
        cur = os.path.join(rec["target"], "current")
        assert w.is_junction(cur) and os.path.realpath(cur).endswith("1.0")
        assert rec["exec"] == os.path.join(cur, "tool-1.0", "tool.exe")
        lnk = os.path.join(w.start_menu("me"), "Tool.lnk")
        assert rec["shortcuts"][0]["path"] == lnk and os.path.exists(lnk)
        shim = os.path.join(bin_dir, "tool.cmd")
        assert rec["shims"] == [shim] and rec["exec"] in open(shim).read()
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            assert bin_dir in winreg.QueryValueEx(k, "Path")[0]
        out = subprocess.run(["cmd", "/c", shim, "-n", "1", "127.0.0.1"], capture_output=True)
        assert out.returncode == 0

        # running from its folder: no update until it's closed
        proc = subprocess.Popen([rec["exec"], "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
        time.sleep(1)
        assert any(x.lower().endswith("tool.exe") for x in w.processes_in(rec["target"]))
        n2 = _tool_zip(root, "1.1")
        a2 = Asset(n2, f"{base}/{n2}")
        with pytest.raises(install.InUse):
            install.install(winenv, {**app, "installVersion": "1.1"}, a2, "zip", [a2], portable=p)
        proc.kill(); proc.wait(); time.sleep(0.5)
        rec = install.install(winenv, {**app, "installVersion": "1.1"}, a2, "zip", [a2], portable=p)
        assert os.path.realpath(cur).endswith("1.1") and os.path.isdir(os.path.join(rec["target"], "1.0"))   # kept
        assert os.path.exists(lnk)      # the user's own shortcut: written again, to the program's new path through `current`
        assert os.path.samefile(w.shortcut_targets(lnk)[os.path.normcase(lnk)], rec["exec"]) and not os.path.lexists(os.path.join(rec["target"], "run"))

        install.uninstall(winenv, APP["url"])
        assert not os.path.exists(rec["target"]) and not os.path.exists(lnk) and not os.path.exists(shim)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            assert bin_dir not in winreg.QueryValueEx(k, "Path")[0]

        # two apps of one name (CR1, #320), with Windows' own shortcuts, read by its own PowerShell: each has its own,
        # uninstalling one leaves the other's, and the user's own shortcut at the name is neither written over nor removed
        first, second = ({**APP, "name": "Notes", "url": f"https://example.org/{who}/notes", "repo": f"{who}/notes"} for who in ("first", "second"))
        n3 = _tool_zip(root, "3.0")
        a3 = Asset(n3, f"{base}/{n3}")
        one = install.install(winenv, {**first, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)
        two = install.install(winenv, {**second, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)
        plain, own, beside = (os.path.join(w.start_menu("me"), x + ".lnk") for x in ("Notes", "Notes (notes-2)", "Notes (notes)"))
        assert [x["path"] for x in one["shortcuts"]] == [plain] and [x["path"] for x in two["shortcuts"]] == [own]
        assert w.shortcut_is_for(plain, one["target"]) and w.shortcut_is_for(own, two["target"])
        assert not w.shortcut_is_for(plain, two["target"]) and not w.shortcut_is_for(own, one["target"])
        install.uninstall(winenv, first["url"])
        assert not os.path.exists(plain) and w.shortcut_is_for(own, two["target"]) and os.path.isfile(two["exec"])
        ping = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "PING.EXE")
        w.make_shortcut(plain, ping)
        one = install.install(winenv, {**first, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)
        assert [x["path"] for x in one["shortcuts"]] == [beside] and w.shortcut_is_for(beside, one["target"])
        assert w.shortcut_targets(plain)[os.path.normcase(plain)].lower() == ping.lower()
        install.uninstall(winenv, first["url"])
        install.uninstall(winenv, second["url"])
        assert os.listdir(w.start_menu("me")) == ["Notes.lnk"] and w.shortcut_targets(plain)[os.path.normcase(plain)].lower() == ping.lower()

        # a command link to a program under a folder named with a letter outside ASCII and a %, started by cmd.exe
        # itself (CR1, #348); and under one with a letter the code page has none for, by Windows' short names
        import shutil
        for folder in ("Jörg 100% Juice", "Женя"):
            (tmp_path / folder).mkdir()
            program = str(tmp_path / folder / "tool.exe")
            shutil.copy(ping, program)
            try:
                program.encode(w.oem_encoding())
                held = True
            except UnicodeEncodeError:
                held = w.short_path(program) != program             # (a volume that keeps no short names)
            if held:
                link = w.write_shim(bin_dir, "odd", program)
                out = subprocess.run(["cmd", "/c", link, "-n", "1", "127.0.0.1"], capture_output=True)
                assert out.returncode == 0, (folder, out.stdout, out.stderr)
                w.remove_shim(link)
            else:
                with pytest.raises(w.NoCommandLink):
                    w.write_shim(bin_dir, "odd", program)
    finally:
        w.remove_from_user_path(bin_dir)


@on_windows
def test_portable_zip_for_everyone(winenv, server, tmp_path, monkeypatch):
    """The everyone folder and the app's folder are locked down; the all-users shortcut (R15.4.3, R15.5).
    The shortcut is made and deleted by the real script, so in Windows' own all-users Start menu
    (CR1, #784: the script is told no folder), under the names Tool and the crafted one below."""
    from appkata_core import install
    monkeypatch.setattr(w, "all_users_programs", ALL_USERS_PROGRAMS)
    root, base = server
    _the_users_own(tmp_path)                                    # where the user could make a folder without administrator rights
    p = install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone", app_menu=True, command_dir="")
    n = _tool_zip(root, "2.0")
    a = Asset(n, f"{base}/{n}")
    rec = install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.0"}, a, "zip", [a], portable=p)
    assert rec["scope"] == "everyone" and rec["target"].startswith(str(tmp_path / "Programs"))
    for folder, is_root in ((str(tmp_path / "Programs"), True), (rec["target"], False)):
        acl, me = w.read_acl(folder)
        assert w.acl_problem(acl, me, is_root) == "", folder
        assert not is_root or acl["owner"] == w.ADMINS          # the Everyone folder is Administrators', made by the script (CR1, #343)
        # and it grants what R15.4.3's items 1 and 2 say, to those accounts and no other (CR1, #367): with nobody able
        # to change it, a folder that other accounts can't read or run from would have passed the line above
        assert acl["protected"] is True and _grants(acl) == _granted(is_root, me), folder
    lnk = os.path.join(w.start_menu("everyone"), "Tool.lnk")
    assert os.path.exists(lnk) and rec["shortcuts"][0]["elevated"]
    # An update leaves the all-users shortcut as it is, and asks Windows for nothing (CR1, #799). This archive's folder is
    # named after its version, so the program's path through `current` is another now: the shortcut starts it through
    # `run`, a junction to the folder the program is in, which leads to the new version's.
    start = os.path.join(rec["target"], "run", "tool.exe")
    assert rec["shortcuts"][0]["target"] == start and w.is_junction(os.path.dirname(start)) and os.path.dirname(start) in rec["links"]
    assert os.path.samefile(start, os.path.join(rec["target"], "2.0", "tool-2.0", "tool.exe"))
    assert os.path.samefile(w.shortcut_targets(lnk)[os.path.normcase(lnk)], start)
    with open(lnk, "rb") as f:
        made = f.read(), os.stat(lnk).st_mtime_ns
    elevated, shell_execute = [], w.shell_execute
    monkeypatch.setattr(w, "shell_execute", lambda *a, **how: (elevated.append(a) if how.get("elevate") else None, shell_execute(*a, **how))[1])
    n = _tool_zip(root, "2.0.0.1")
    a = Asset(n, f"{base}/{n}")
    rec = install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.0.0.1"}, a, "zip", [a], portable=p)
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    with open(lnk, "rb") as f:
        assert elevated == [] and (f.read(), os.stat(lnk).st_mtime_ns) == made and rec["shortcuts"][0]["target"] == start
    assert os.path.samefile(start, os.path.join(rec["target"], "2.0.0.1", "tool-2.0.0.1", "tool.exe")) and w.shortcut_is_for(lnk, rec["target"])
    assert w.run_hidden([start, "-n", "1", "127.0.0.1"]).returncode == 0           # and the program starts by the shortcut's path
    # someone loosens the app folder (CR1, #339): its update is refused with nothing placed, and the folder is left as
    # loose as it was, never set right: what another account put in it meanwhile would stay. Uninstalling removes it.
    w.run_hidden(["icacls", rec["target"], "/grant", f"*{w.AUTH_USERS}:(OI)(CI)M"])
    acl, me = w.read_acl(rec["target"])
    assert w.acl_problem(acl, me, False) == f"another account ({w.AUTH_USERS}) can change it"
    n = _tool_zip(root, "2.0.1")
    a = Asset(n, f"{base}/{n}")
    with pytest.raises(install.InstallError) as refused:
        install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.0.1"}, a, "zip", [a], portable=p)
    assert str(refused.value) == f"{rec['target']} isn't safe for apps for everyone: another account ({w.AUTH_USERS}) can change it; {w.NOT_SET_RIGHT}"
    assert w.read_acl(rec["target"])[0] == acl and not os.path.exists(os.path.join(rec["target"], "2.0.1")) and os.path.exists(lnk)
    assert winenv.one("SELECT version FROM installs")["version"] == "2.0.0.1"
    install.uninstall(winenv, APP["url"])
    assert not os.path.exists(lnk) and not os.path.exists(rec["target"])
    # another account's junction where the app's folder goes, to a folder of the user's (CR1, #338): the install is
    # refused, that folder's owner and permissions are as they were, and nothing is unpacked into it
    target, mine = rec["target"], tmp_path / "Documents"
    mine.mkdir()
    (mine / "letter.txt").write_text("mine")
    before = w.read_acl(str(mine))[0]
    w.make_junction(str(mine), target)
    n = _tool_zip(root, "2.2")
    a = Asset(n, f"{base}/{n}")
    with pytest.raises(install.InstallError, match="isn't safe for apps for everyone: it is a junction or another kind of link") as refused:
        install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.2"}, a, "zip", [a], portable=p)
    assert str(refused.value).startswith(target + " ") and w.is_junction(target) and os.listdir(mine) == ["letter.txt"]
    assert w.read_acl(str(mine))[0] == before and not os.path.exists(lnk) and winenv.all("SELECT url FROM installs") == []
    w.remove_link(target)
    assert not os.path.lexists(target) and os.listdir(mine) == ["letter.txt"]
    # the folders above (CR1, #340): under a folder that every signed-in account may rename, the Everyone folder is refused
    # before it is made, with that folder's name; directly under the system drive's root, as Windows sets it up, it is used
    shared = tmp_path / "shared"
    shared.mkdir()
    w.run_hidden(["icacls", str(shared), "/grant", f"*{w.AUTH_USERS}:(OI)(CI)M"])
    n = _tool_zip(root, "2.3")
    a = Asset(n, f"{base}/{n}")
    under = install.Portable(folder_everyone=str(shared / "Programs"), scope="everyone", app_menu=True, command_dir="")
    with pytest.raises(install.InstallError) as refused:
        install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.3"}, a, "zip", [a], portable=under)
    assert str(refused.value) == (f"{shared / 'Programs'} isn't safe for apps for everyone: the folder {shared} above it can be renamed or "
                                  f"replaced by another account ({w.AUTH_USERS})")
    assert os.listdir(shared) == [] and not os.path.exists(lnk) and winenv.all("SELECT url FROM installs") == []
    at_the_root = os.path.join(os.path.splitdrive(os.environ.get("SystemRoot", "C:\\Windows"))[0] + os.sep, f"AppKata test {os.getpid()}")
    assert not os.path.lexists(at_the_root) and w.above_refusal(at_the_root) == ""
    try:
        rec = install.install(winenv, {**APP, "name": "Tool", "installVersion": "2.3"}, a, "zip", [a],
                              portable=install.Portable(folder_everyone=at_the_root, scope="everyone", app_menu=True, command_dir=""))
        assert os.path.dirname(rec["target"]) == at_the_root and os.path.exists(lnk)
        acl, me = w.read_acl(at_the_root)
        assert acl["owner"] == w.ADMINS and w.acl_problem(acl, me, True) == "" and _grants(acl) == _granted(True, me)
        install.uninstall(winenv, APP["url"])
        assert os.listdir(at_the_root) == [] and not os.path.exists(lnk)
    finally:
        import shutil
        shutil.rmtree(at_the_root, ignore_errors=True)
    # an app its project named as cmd.exe would read more than a name (CR1, #337): its shortcut is added and
    # deleted all the same, under a name of shortcut_name()'s few characters, and no command of the name's ran
    crafted = "x&mkdir %PUBLIC%_appkata_marker&%CMDCMDLINE%"
    marker = os.environ.get("PUBLIC", "C:\\Users\\Public") + "_appkata_marker"
    n = _tool_zip(root, "2.1")
    a = Asset(n, f"{base}/{n}")
    rec = install.install(winenv, {**APP, "name": crafted, "installVersion": "2.1"}, a, "zip", [a], portable=p)
    lnk = os.path.join(w.start_menu("everyone"), "x_mkdir _PUBLIC__appkata_marker__CMDCMDLINE_.lnk")
    assert rec["shortcuts"][0]["path"] == lnk and os.path.exists(lnk)
    install.uninstall(winenv, APP["url"])
    assert not os.path.exists(lnk) and not os.path.exists(rec["target"]) and not os.path.exists(marker)


def test_the_testing_guide_says_what_a_proof_at_a_uac_prompt_needs():
    # CR1, #959 (the owner's decision B, walk thru of Dec 27): #882's and #883's "Quit while the prompt is up" proofs were
    # run with the secure desktop off, which only #845's description said. The next run looks in docs/testing.md.
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "testing.md"), encoding="utf-8") as f:
        guide = " ".join(f.read().split())
    assert ("A proof on the Windows VM that presses something while a UAC prompt is up, such as Quit at the prompt of AppKata's own "
            "setup, needs the secure desktop off for its run (`PromptOnSecureDesktop` 0): with it on, which is Windows' default, "
            "nothing else can be pressed while the prompt is up. The run switches it off itself and puts it back after, as it does "
            "every UAC setting it changes.") in guide
    assert guide.index("the Windows VM in `build.md` (\"Windows\").") < guide.index("A proof on the Windows VM that presses something")


# CR1, #946: a start's last resort (app.last_resort), on the platform it is for. #845's first one ended the process by
# faulthandler's exit, which on Windows never ended it (shiboken's exit code waits for Python's lock), and its one test
# ran on Linux, where that exit works: the class is a last resort proven where it isn't needed. So here the process is
# held as a call of Qt's that never returns holds it, with Python's lock kept, and Windows' own timer must end it. No
# Qt is in it: the deadline needs none, and the VM's test Python has none.
def _a_python(tmp_path, script, seconds=60):
    import subprocess
    import sys
    import appkata_core
    src = os.path.dirname(os.path.dirname(os.path.abspath(appkata_core.__file__)))
    env = {**os.environ, "PYTHONPATH": src, "APPKATA_DATA": str(tmp_path)}
    return subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=seconds)


@on_windows
def test_on_windows_a_start_held_with_pythons_lock_kept_is_ended_at_its_deadline_and_leaves_its_reason(tmp_path, monkeypatch):
    import glob
    import time
    from appkata import app
    began = time.monotonic()
    ran = _a_python(tmp_path, "import ctypes\nfrom appkata import app\nwith app.last_resort('other-account', 2):\n"
                              "    ctypes.PyDLL('kernel32').Sleep(60000)\n")       # PyDLL keeps Python's lock for the call
    lasted = time.monotonic() - began
    # ended by TerminateProcess from the timer, a moment after the deadline: TRUE in the exit code's lowest byte, and never 0
    assert ran.returncode != 0 and ran.returncode & 0xFF == 1 and 2 + app._AFTER_THE_DUMP_S <= lasted < 30, (ran.returncode, lasted, ran.stderr)
    left = glob.glob(os.path.join(glob.escape(str(tmp_path)), "start-*.hung"))
    assert len(left) == 1
    with open(left[0], encoding="utf-8") as f:
        why, how = f.read().split("\n", 1)
    assert why == "other-account" and how.startswith("Timeout (0:00:02)!") and "Ended by itself" not in how
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    assert app.ended_starts() == [("other-account", how.strip(), left[0])]


@on_windows
def test_on_windows_a_start_that_ends_in_time_calls_its_timer_off(tmp_path):
    import glob
    ran = _a_python(tmp_path, "import time\nfrom appkata import app\nwith app.last_resort('other-account', 1):\n    pass\n"
                              "time.sleep(1 + app._AFTER_THE_DUMP_S + 2)\nprint('still here')\n")
    assert (ran.returncode, ran.stdout.strip()) == (0, "still here"), ran.stderr
    assert glob.glob(os.path.join(glob.escape(str(tmp_path)), "start-*.hung")) == []


# CR1, #349: "Settings shows the value's real state, because Task Manager can also turn it off" (R15.14), and only
# the Run value was read. Task Manager's Startup tab leaves that value and writes its own switch beside it. How it
# slipped past: the test wrote and read the entry through AppKata's own two functions. The class is a state that
# two programs keep, read from one of them; the rule is a function of both values, asked here with each.
@pytest.mark.parametrize("command, approved, on", [
    ('"C:\\AppKata\\appkata.exe" --tray', None, True),
    ('"C:\\AppKata\\appkata.exe" --tray', bytes([2] + [0] * 11), True),
    ('"C:\\AppKata\\appkata.exe" --tray', bytes([6] + [0] * 11), True),
    ('"C:\\AppKata\\appkata.exe" --tray', bytes([3, 0, 0, 0, 0x5a, 0x1c, 0x7b, 0x4d, 0x2e, 0x39, 0xdd, 0x01]), False),
    ('"C:\\AppKata\\appkata.exe" --tray', bytes([7] + [0] * 11), False),
    ('"C:\\AppKata\\appkata.exe" --tray', b"", True),
    ("", None, False), ("", bytes([2] + [0] * 11), False), ("", bytes([3] + [0] * 11), False)])
def test_start_at_login_is_on_when_its_run_value_is_there_and_task_manager_hasnt_turned_it_off(command, approved, on, monkeypatch):
    from appkata_core import desktop
    assert w.autostart_enabled(command, approved) is on
    monkeypatch.setattr(desktop, "OS", "windows")
    monkeypatch.setattr(w, "autostart_get", lambda: command)
    monkeypatch.setattr(w, "autostart_approved", lambda: approved)
    assert desktop.autostart_on() is on                             # what Settings shows (backend: autostartOn)
    import reqdocs
    assert "`Explorer\\StartupApproved\\Run`" in reqdocs.item("R15.14")


# CR1, #374 (the owner's decision, 2026-11-24). The setup registers the appkata:// handler under HKA, which is HKLM
# for Everyone, and Settings read HKCU alone: with an Everyone install the handler worked and Settings showed it
# off. How it slipped past: the handler was tested where AppKata writes it (HKCU), and the setup's own key was
# read by nothing. The class is a state two writers make and one of them is read for. So the state is a function
# of both keys, each case of the two sorted once, and Settings is given it.
_HANDLER = r'"C:\Program Files\AppKata\appkata.exe" -- "%1"'


@pytest.mark.parametrize("mine, everyones, state", [(_HANDLER, "", "me"), ("", _HANDLER, "everyone"), (_HANDLER, _HANDLER, "me"), ("", "", "")],
                         ids=["the user's own", "all users' alone", "both", "neither"])
def test_settings_reads_the_all_users_link_handler_too_and_shows_it_as_one_it_cant_turn_off(mine, everyones, state, monkeypatch):
    import sys
    import types
    import reqdocs
    from appkata_core import desktop
    keys = {("HKCU", r"Software\Classes\appkata\shell\open\command"): mine, ("HKLM", r"Software\Classes\appkata\shell\open\command"): everyones}

    class Key:
        def __init__(self, at):
            self.at = at

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(root, sub, *more):
        if not keys.get((root, sub)):
            raise FileNotFoundError(2, sub)
        return Key((root, sub))
    monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
        HKEY_CURRENT_USER="HKCU", HKEY_LOCAL_MACHINE="HKLM", OpenKey=open_key, QueryValueEx=lambda key, name: (keys[key.at], 1)))
    assert (w.scheme_get(), w.scheme_get(everyone=True)) == (mine, everyones)
    assert w.scheme_state(mine, everyones) == state
    monkeypatch.setattr(desktop, "OS", "windows")
    assert desktop.scheme_state() == state and desktop.scheme_registered() is bool(state)
    # what Settings is given of it (backend.locations), and what its row does with it
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        assert '"linksRegistered": desktop.scheme_registered(), "linksEveryone": desktop.scheme_state() == "everyone",' in f.read()
    with open(os.path.join(here, "src", "appkata", "qml", "SettingsDialog.qml"), encoding="utf-8") as f:
        row = f.read().split('SettingRow { label: "Open appkata:// links"')[1].split("SettingRow {")[0]
    assert "Toggle { checked: !!root.loc.linksRegistered; enabled: !root.loc.linksEveryone;" in row
    assert '(root.loc.linksEveryone ? " On for all users: turning it off needs administrator rights." : "")' in row
    rule = " ".join(reqdocs.item("R15.14").split())
    assert "What AppKata itself writes of this is under HKCU and needs no UAC prompt; an Everyone setup registers the link handler under HKLM." in rule
    assert ('Settings reads both. A handler registered for all users alone shows as on, with "On for all users: turning it off needs '
            "administrator rights.\" in the row's hint, and the switch can't be changed.") in rule
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        assert r'Root: HKA; Subkey: "Software\Classes\appkata\shell\open\command";' in f.read()


# CR1, #603: the uninstaller removes the start-at-login entry of the account it runs as. An Everyone install
# uninstalled through an administrator's account left the user's own entry, and every other account's, naming an
# appkata.exe that was gone. As the owner decided, the documents say whose entry goes, and AppKata drops an entry
# whose program is gone when it starts. The rule is a function of the value and of what is on the disk.
@pytest.mark.parametrize("command, there, stale", [
    ('"C:\\Program Files\\AppKata\\appkata.exe" --tray', False, True),
    ('C:\\Program Files\\AppKata\\appkata.exe --tray', False, True),
    ('"C:\\Program Files\\AppKata\\appkata.exe"', False, True),
    ('"C:\\Program Files\\AppKata\\appkata.exe" --tray', True, False),
    ('C:\\Program Files\\AppKata\\appkata.exe --tray', True, False),
    ('"C:\\Python\\pythonw.exe" -m appkata --tray', True, False),
    ("", False, False), ("appkata.exe --tray", False, False)])
def test_a_start_at_login_entry_is_stale_when_the_program_it_starts_is_gone(command, there, stale, monkeypatch):
    asked = []

    def exists(path):
        asked.append(path)
        return there
    assert w.autostart_stale(command, exists) is stale
    assert asked in ([], ["C:\\Program Files\\AppKata\\appkata.exe"], ["C:\\Python\\pythonw.exe"])
    # a start clears a stale one and leaves any other (on Windows; elsewhere there is no such entry)
    removed = []
    monkeypatch.setattr(w, "IS_WINDOWS", True)
    monkeypatch.setattr(w, "autostart_get", lambda: command)
    monkeypatch.setattr(w, "autostart_set", removed.append)
    monkeypatch.setattr(w.os.path, "isfile", lambda path: there)
    assert w.clear_stale_autostart() is stale and removed == ([""] if stale else [])
    monkeypatch.setattr(w, "IS_WINDOWS", False)
    assert w.clear_stale_autostart() is False
    import reqdocs
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "src", "appkata", "backend.py"), encoding="utf-8") as f:
        start = f.read()
    assert start.index("self._adopt_windows_setup()\n") < start.index("windows.clear_stale_autostart()") < start.index("# ---------------------------------------------------------------- installing itself")
    assert "removed when an AppKata next starts in that account" in " ".join(reqdocs.item("R15.14").split())
    assert "The start-at-login entry (R15.14) it removes is that account's too" in " ".join(reqdocs.item("R15.10").split())


# CR1, #1001: scripts/test-windows-vm.sh wrote build/src-tests.zip before any step had made build/, unless the VM's
# Python had to be fetched, which made it on its way: --tests failed in a fresh checkout. How it slipped past: every
# checkout it had run in had a build/ from a build. The class is a step that relies on an earlier step's side
# effect, so the folder is made once, before the first line that names it, and that order is held here.
def test_the_windows_vm_script_makes_its_build_folder_before_any_step_writes_in_it():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "scripts", "test-windows-vm.sh"), encoding="utf-8") as f:
        lines = f.read().split("\n")
    made = lines.index('mkdir -p "$HERE/build"')
    code = [(n, line) for n, line in enumerate(lines) if not line.lstrip().startswith("#")]
    import re
    uses = [n for n, line in code if re.search(r'\$HERE/build/| build/|"\$[TWC][/".]', line)]      # (T, W and C are folders and files in it)
    assert uses and made < min(uses), lines[min(uses)]
    assert not any(line.strip().startswith(("exit", "exec")) for n, line in code if made < n < min(uses))       # and nothing skips it


@on_windows
def test_registering_with_windows():
    import winreg
    from appkata_core import desktop
    before_run, before_scheme, before_approved = w.autostart_get(), w.scheme_get(), w.autostart_approved()
    try:
        desktop.set_autostart(True)
        assert desktop.autostart_on() and "--tray" in w.autostart_get()
        # turned off as Task Manager does it (CR1, #349): the Run value stays, and Settings turns it on again
        import winreg
        off = bytes([3, 0, 0, 0, 0x5a, 0x1c, 0x7b, 0x4d, 0x2e, 0x39, 0xdd, 0x01])
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, w.STARTUP_APPROVED) as k:
            winreg.SetValueEx(k, "AppKata", 0, winreg.REG_BINARY, off)
        assert w.autostart_get() and w.autostart_approved() == off and not desktop.autostart_on()
        desktop.set_autostart(True)
        assert desktop.autostart_on() and w.autostart_approved() is None
        desktop.set_autostart(False)
        assert not desktop.autostart_on()
        # an entry whose program is gone is cleared by a start, and one whose program is there stays (CR1, #603)
        import sys
        w.autostart_set('"C:\\Program Files\\AppKata gone\\appkata.exe" --tray')
        assert w.clear_stale_autostart() and w.autostart_get() == ""
        w.autostart_set(f'"{sys.executable}" --tray')
        assert not w.clear_stale_autostart() and w.autostart_get() == f'"{sys.executable}" --tray'
        assert desktop.register_scheme(True) and desktop.scheme_registered() and w.scheme_get().endswith(' -- "%1"')           # (CR1, #376; run by Python here, the program before it is `pythonw.exe -m appkata`)
        desktop.register_scheme(False)
        assert not desktop.scheme_registered()
    finally:
        w.autostart_set(before_run)
        if before_approved is not None:         # the tester's own switch for the entry, as it was
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, w.STARTUP_APPROVED) as k:
                winreg.SetValueEx(k, "AppKata", 0, winreg.REG_BINARY, before_approved)
        if before_scheme:
            w.scheme_set(before_scheme)


@on_windows
def test_signatures_and_mark_of_the_web(tmp_path):
    notepad = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "notepad.exe")
    status, _ = w.authenticode(notepad)
    assert w.signature_verdict(status) == "signed"
    f = tmp_path / "unsigned.exe"
    f.write_bytes(b"MZ not really a program")
    assert w.signature_verdict(w.authenticode(str(f))[0]) == ""
    w.mark_of_web(str(f), "https://example.org/unsigned.exe")
    assert "ZoneId=3" in open(str(f) + ":Zone.Identifier").read()


@on_windows
def test_uninstall_entries_are_read():
    entries = w.uninstall_entries()
    assert entries and all({"hive", "key"} <= set(e) for e in entries.values())


# ---------------------------------------------------------------- a portable install that fails part-way (CR1.3-15)
@pytest.fixture
def windows_road(winenv, monkeypatch):
    """install.py's Windows road on any OS, with a Start-menu shortcut that is a plain file and
    nothing written to the user's PATH. Off Windows a junction is a symbolic link. Returns the
    calls that made a shortcut, and `refuse`: what the next one fails with."""
    from appkata_core import install
    road = {"made": [], "refuse": None}

    def make_shortcut(lnk, target, elevate=False, description="", folder=""):
        if road["refuse"]:
            error, road["refuse"] = road["refuse"], None
            raise error
        os.makedirs(os.path.dirname(lnk), exist_ok=True)
        with open(lnk, "w", encoding="utf-8") as f:     # as _programs_read reads it (a path under "Женя", on Windows: cp1252 has no such letter)
            f.write(target)
        road["made"].append(lnk)

    def make_junction(target, link):
        if os.path.islink(link):
            os.remove(link)
        os.symlink(target, link)

    monkeypatch.setattr(w, "make_shortcut", make_shortcut)
    monkeypatch.setattr(w, "shortcut_targets", _programs_read, raising=False)       # which program each of them starts (#320)
    monkeypatch.setattr(w, "add_to_user_path", lambda folder: None)
    monkeypatch.setattr(w, "remove_from_user_path", lambda folder: None)
    if os.name != "nt":
        monkeypatch.setattr(install, "OS", "windows")
        monkeypatch.setattr(w, "make_junction", make_junction)
    return road


def _plain_zip(root, version: str, program: str = "tool.exe") -> str:
    """A release's archive as many are made: its one folder is named after the version, so the
    program's path inside it is another with each version."""
    import zipfile
    name = f"tool-{version}-win-x64.zip"
    with zipfile.ZipFile(root / name, "w") as z:
        z.writestr(f"tool-{version}/{program}", "MZ, and not a program")
    return name


@pytest.mark.parametrize("update", [False, True], ids=["a first install", "an update"])
@pytest.mark.parametrize("refused", ["the shortcut", "the command link", "the command link, after the check"])
def test_a_refused_portable_install_leaves_everything_as_it_was(windows_road, env, server, tmp_path, monkeypatch, refused, update):
    # CR1.3-15, Windows' side: a Start-menu shortcut Windows wouldn't make, or someone else's
    # <app>.cmd where the command link goes, stopped the install after the version's folder and the
    # `current` junction were made, and the record is stored last: a first install left them with no
    # record, an update left `current` on the new version under the old version's record. The .cmd
    # is now looked at before anything is placed; a refusal that only shows later is taken back.
    from appkata_core import install
    from test_install_review import _changed, _left
    root, base = server
    apps, theirs = tmp_path / "apps", tmp_path / "their-bin"
    theirs.mkdir()
    (theirs / "tool.cmd").write_bytes(b"@echo mine\r\n")
    app = {**APP, "name": "Tool"}
    # without the stable name each version's program has its own path, so an update makes the shortcut again
    stable = refused != "the shortcut"
    good = install.Portable(folder=str(apps), stable_name=stable, command_dir=str(tmp_path / "bin"), keep=2)
    if update:
        a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
        rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=good)
        assert len(windows_road["made"]) == 1 and rec["shims"] == [str(tmp_path / "bin" / "tool.cmd")]
        assert os.path.realpath(apps / "tool" / "current").endswith("1.0") is stable
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    before = _left(tmp_path, env)
    p = good
    if refused == "the shortcut":
        windows_road["refuse"], match = OSError("Access is denied"), "couldn't add the Start-menu shortcut: Access is denied"
    elif refused == "the command link":
        p, match = install.Portable(folder=str(apps), command_dir=str(theirs), keep=2), "is in the way: not one of this app's links"
    else:
        real, failed, match = w.write_shim, [], "appeared since"

        def write_shim(folder, name, program):
            if not failed:
                failed.append(1)
                raise FileExistsError("appeared since")
            return real(folder, name, program)
        monkeypatch.setattr(w, "write_shim", write_shim)
    with pytest.raises(install.InstallError, match=match):
        install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert _changed(before, _left(tmp_path, env)) == {}
    assert (theirs / "tool.cmd").read_bytes() == b"@echo mine\r\n" and os.path.lexists(apps / "tool") is update
    if update:                                                  # and the app is whole: it updates, and uninstalls
        assert os.path.realpath(apps / "tool" / "current").endswith("1.0") is stable
        a3 = Asset(_plain_zip(root, "3.0"), f"{base}/tool-3.0-win-x64.zip")
        rec = install.install(env, {**app, "installVersion": "3.0"}, a3, "zip", [a3], portable=good)
        assert [k["version"] for k in rec["kept"]] == ["1.0"] and os.path.isdir(apps / "tool" / "3.0")
        install.uninstall(env, APP["url"])
        assert not os.path.lexists(apps / "tool") and not os.path.exists(tmp_path / "bin" / "tool.cmd")
        assert not any(os.path.exists(lnk) for lnk in windows_road["made"])


@pytest.mark.parametrize("name,exe", [("日本語アプリ", "app.exe"), ("Приложение 2", "2.exe"), ("Demo Tool", "DemoTool.exe")])
def test_a_portable_program_is_named_after_its_app_or_by_the_apps_id(windows_road, env, server, tmp_path, monkeypatch, name, exe):
    # CR1.3-39, Windows' side: a portable .exe is kept under the app's name without what isn't an
    # ASCII letter or digit, and an app whose name has none had a program named just `.exe`.
    from appkata_core import install
    monkeypatch.setattr(w, "authenticode", lambda path: ("NotSigned", ""))
    root, base = server
    (root / "tool-1.0-portable.exe").write_bytes(b"MZ, and not a program")
    a = Asset("tool-1.0-portable.exe", f"{base}/tool-1.0-portable.exe")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "bin"))
    rec = install.install(env, {**APP, "name": name, "exeKind": "portable", "installVersion": "1.0"}, a, "exe", [a], portable=p)
    assert rec["current"]["exec"] == os.path.join("1.0", exe) and os.listdir(rec["current"]["path"]) == [exe]
    assert os.path.basename(rec["exec"]) == exe and os.path.exists(rec["exec"])
    install.uninstall(env, APP["url"])
    assert not os.path.lexists(rec["target"])


@pytest.mark.parametrize("name,exe", [("Con", "_Con.exe"), ("AUX", "_AUX.exe"), ("Com 1", "_Com1.exe"), ("nul!", "_nul.exe"),
                                      ("Console", "Console.exe"), ("Com 10", "Com10.exe")])
def test_a_portable_program_of_an_app_named_as_a_device_has_a_name_windows_accepts(windows_road, env, server, tmp_path, monkeypatch, name, exe):
    # R15.16: "App folder and file names avoid the names Windows reserves ... by adding `_`". The
    # app's folder and its Start-menu shortcut did; its portable program was the name's letters and
    # digits as they came, so an app named Con had `Con.exe`, which Windows reads as the console
    # whatever the extension. Found beside CR1.3-39, in the same expression.
    from appkata_core import install
    monkeypatch.setattr(w, "authenticode", lambda path: ("NotSigned", ""))
    root, base = server
    (root / "tool-1.0-portable.exe").write_bytes(b"MZ, and not a program")
    a = Asset("tool-1.0-portable.exe", f"{base}/tool-1.0-portable.exe")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "bin"))
    rec = install.install(env, {**APP, "name": name, "exeKind": "portable", "installVersion": "1.0"}, a, "exe", [a], portable=p)
    assert os.listdir(rec["current"]["path"]) == [exe] and not w.RESERVED.match(exe) and w.safe_name(exe) == exe
    assert os.path.basename(rec["exec"]) == exe and open(rec["exec"], "rb").read() == b"MZ, and not a program"
    install.uninstall(env, APP["url"])
    assert not os.path.lexists(rec["target"])


# ---------------------------------------------------------------- the Visual C++ run-time (R15.18)
def make_pe(path, dlls, delay=(), pe32plus=True):
    """A minimal Windows program whose import tables name `dlls` (and delay-loaded `delay`)."""
    import struct
    rva, off = 0x1000, 0x200
    n_desc, n_delay = len(dlls) + 1, (len(delay) + 1) if delay else 0
    names, name_rva = b"", []
    base = rva + 20 * n_desc + 32 * n_delay
    for d in list(dlls) + list(delay):
        name_rva.append(base + len(names))
        names += d.encode() + b"\0"
    data = b"".join(struct.pack("<IIIII", 0, 0, 0, r, 0) for r in name_rva[:len(dlls)]) + b"\0" * 20
    if delay:
        data += b"".join(struct.pack("<IIIIIIII", 1, r, 0, 0, 0, 0, 0, 0) for r in name_rva[len(dlls):]) + b"\0" * 32
    data += names
    opt_size = 240 if pe32plus else 224
    dd = 112 if pe32plus else 96
    opt = bytearray(opt_size)
    struct.pack_into("<H", opt, 0, 0x20B if pe32plus else 0x10B)
    struct.pack_into("<I", opt, dd - 4, 16)
    struct.pack_into("<II", opt, dd + 8, rva, 20 * n_desc)
    if delay:
        struct.pack_into("<II", opt, dd + 13 * 8, rva + 20 * n_desc, 32 * n_delay)
    coff = struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, opt_size, 0x22)
    sect = struct.pack("<8sIIIIIIHHI", b".idata", len(data), rva, len(data), off, 0, 0, 0, 0, 0x40000040)
    head = b"MZ" + b"\0" * 0x3A + struct.pack("<I", 0x40) + b"PE\0\0" + coff + bytes(opt) + sect
    with open(path, "wb") as f:
        f.write(head + b"\0" * (off - len(head)) + data)


def test_reading_a_programs_imports(tmp_path):
    p = tmp_path / "tool.exe"
    make_pe(p, ["KERNEL32.dll", "VCRUNTIME140.dll", "api-ms-win-crt-runtime-l1-1-0.dll"], delay=["MSVCP140.dll"])
    assert w.pe_imports(str(p)) == ["KERNEL32.dll", "VCRUNTIME140.dll", "api-ms-win-crt-runtime-l1-1-0.dll", "MSVCP140.dll"]
    make_pe(tmp_path / "old.exe", ["USER32.dll"], pe32plus=False)
    assert w.pe_imports(str(tmp_path / "old.exe")) == ["USER32.dll"]
    (tmp_path / "notes.exe").write_bytes(b"not a program")
    assert w.pe_imports(str(tmp_path / "notes.exe")) == [] and w.pe_imports(str(tmp_path / "missing.exe")) == []


def test_which_apps_need_the_runtime(tmp_path):
    needs, carries, static = tmp_path / "needs", tmp_path / "carries", tmp_path / "static"
    for d in (needs, carries, static):
        (d / "bin").mkdir(parents=True)
    make_pe(needs / "bin" / "hyperfine.exe", ["KERNEL32.dll", "VCRUNTIME140.dll"])
    make_pe(carries / "bin" / "app.exe", ["KERNEL32.dll", "MSVCP140.dll", "VCRUNTIME140_1.dll"])
    for dll in ("MSVCP140.dll", "vcruntime140_1.dll"):         # the app brings its own copies, beside the program
        (carries / "bin" / dll).write_bytes(b"MZ")
    make_pe(static / "bin" / "rg.exe", ["KERNEL32.dll", "ntdll.dll"])
    assert w.needs_msvcrt(str(needs)) and not w.needs_msvcrt(str(carries)) and not w.needs_msvcrt(str(static))
    # CR1, #364: only a copy Windows would find counts as carried (R15.18.1). A copy anywhere in the app's tree
    # did, and this test held that: the program in bin\, its DLLs one folder up. Windows looks in the program's own
    # folder, never beside or above it, so such an app got no chip and didn't start without the run-time.
    for where in ("", "redist", os.path.join("bin", "extra")):
        app = tmp_path / ("copies in " + (where or "the folder above").replace(os.sep, " "))
        (app / "bin").mkdir(parents=True)
        (app / where).mkdir(parents=True, exist_ok=True)
        make_pe(app / "bin" / "app.exe", ["KERNEL32.dll", "MSVCP140.dll"])
        (app / where / "msvcp140.dll").write_bytes(b"MZ")
        assert w.needs_msvcrt(str(app)), where
    # a library is loaded for a program: its imports are met from its own folder, and from the folder of a
    # program beside or above it; never from a folder that has no program, or from one below
    lib = tmp_path / "lib"
    (lib / "plugins" / "imageformats").mkdir(parents=True)
    make_pe(lib / "app.exe", ["KERNEL32.dll"])
    make_pe(lib / "plugins" / "imageformats" / "qjpeg.dll", ["KERNEL32.dll", "VCRUNTIME140.dll"])
    assert w.needs_msvcrt(str(lib))
    (lib / "plugins" / "vcruntime140.dll").write_bytes(b"MZ")          # in a folder between, where no program is
    assert w.needs_msvcrt(str(lib))
    (lib / "vcruntime140.dll").write_bytes(b"MZ")                      # beside the program above it
    assert not w.needs_msvcrt(str(lib))
    os.remove(lib / "vcruntime140.dll")
    (lib / "plugins" / "imageformats" / "VCRUNTIME140.DLL").write_bytes(b"MZ")     # in its own folder
    assert not w.needs_msvcrt(str(lib))
    make_pe(lib / "app.exe", ["KERNEL32.dll", "VCRUNTIME140.dll"])     # ...which is no place Windows looks in for the program
    assert w.needs_msvcrt(str(lib))
    import reqdocs
    assert "a copy elsewhere in the app's folders (one level up, in a `redist` folder) doesn't count" in " ".join(reqdocs.item("R15.18.1").split())
    assert w.MSVC_DLL.match("vcruntime140_1.dll") and w.MSVC_DLL.match("MSVCP140_ATOMIC_WAIT.dll") and not w.MSVC_DLL.match("msvcrt.dll")
    assert w.exit_meaning(1638) == "ok"          # vc_redist: a newer one is already installed


def set_linker(path, major, minor):
    """Write a linker's version into a test program's header, as a linker does."""
    with open(path, "r+b") as f:
        f.seek(0x40 + 24 + 2)           # make_pe's: PE at 0x40, the optional header after 24 bytes, its version after the magic
        f.write(bytes([major, minor]))


# CR1, #650 (the owner's decision, #100, 2026-11-23). Any installed run-time counted as present, however old: the
# code asked only whether the registry's Version was empty. How it slipped past: "present" was a yes or no from the
# day it was written, and R15.18's "at least as new as the app's" had no code and no test. The class is a version
# requirement answered by presence. So what an app needs is read from its files (the fact the finding left open:
# the linker's version is the toolset's, which is Microsoft's own floor for the run-time), recorded with the
# install, and compared, each state sorted once (msvcrt_state).
def test_a_run_time_older_than_the_app_needs_counts_as_missing_and_what_it_needs_is_read_from_its_files(tmp_path):
    import reqdocs
    app = tmp_path / "app"
    (app / "plugins").mkdir(parents=True)
    make_pe(app / "tool.exe", ["KERNEL32.dll", "VCRUNTIME140.dll"])
    assert w.pe_linker(str(app / "tool.exe")) == (0, 0) and w.msvcrt_needed(str(app)) == "14.0"     # no toolset named: any run-time
    set_linker(app / "tool.exe", 14, 29)
    assert w.pe_linker(str(app / "tool.exe")) == (14, 29) and w.msvcrt_needed(str(app)) == "14.29"
    make_pe(app / "plugins" / "new.dll", ["MSVCP140_ATOMIC_WAIT.dll"], pe32plus=False)
    set_linker(app / "plugins" / "new.dll", 14, 38)             # the newest of the files that need it
    assert w.pe_linker(str(app / "plugins" / "new.dll")) == (14, 38) and w.msvcrt_needed(str(app)) == "14.38"
    make_pe(app / "static.exe", ["KERNEL32.dll"])
    set_linker(app / "static.exe", 14, 44)                      # ...and of no file that doesn't
    make_pe(app / "go.exe", ["VCRUNTIME140.dll"])
    set_linker(app / "go.exe", 3, 0)                            # another linker's number is no toolset's
    make_pe(app / "mingw.dll", ["vcruntime140.dll"])
    set_linker(app / "mingw.dll", 2, 41)
    assert w.msvcrt_needed(str(app)) == "14.38" and w.needs_msvcrt(str(app))
    (app / "notes.dll").write_bytes(b"not a program")
    (app / "cut.exe").write_bytes(b"MZ" + b"\0" * 0x3A + b"\x40\0\0\0")
    assert w.pe_linker(str(app / "notes.dll")) is None and w.pe_linker(str(app / "cut.exe")) is None
    assert w.pe_linker(str(app / "missing.exe")) is None
    none = tmp_path / "none"
    none.mkdir()
    make_pe(none / "rg.exe", ["KERNEL32.dll"])
    assert w.msvcrt_needed(str(none)) == "" and not w.needs_msvcrt(str(none))
    # the installed one against it: as the DLL's version reads (and as the registry wrote one), and a DLL with none
    for installed, needed, state in [
            ("", "14.38", "missing"), ("", "", "missing"),
            ("v14.0.24215.01", "14.38", "older"), ("14.29.30139.0", "14.38", "older"), ("14.37.32822", "14.38", "older"),
            ("14.38.33135.0", "14.38", ""), ("14.44.35211.0", "14.38", ""),
            ("v14.38.33135.00", "14.38", ""), ("v14.40.33810.00", "14.38", ""), ("v14.44.35211.00", "14.0", ""),
            ("v14.9.1.0", "14.10", "older"), ("v14.10.1.0", "14.9", ""),          # numbers, not text
            ("v15.0.1.0", "14.44", ""),
            ("present", "14.38", ""), ("v14.0.24215.01", "", ""), ("v14.29.30139.00", "what", "")]:
        assert w.msvcrt_state(installed, needed) == state, (installed, needed)
    rule = " ".join(reqdocs.item("R15.18.2").split())
    assert ('A run-time older than the app needs counts as missing: the chip warns, its tooltip says "Microsoft Visual C++ Run-time: '
            'older than this app needs", and the install is offered.') in rule
    assert "A DLL with no version resource, or one whose version is all zeros, has no version AppKata reads, and serves any app." in rule
    assert "missing, or older than the app needs (R15.18.2), AppKata offers **Install the Visual C++ run-time**" in " ".join(reqdocs.item("R15.18.3").split())
    # the chip, on the row and in the panel, and the dialog's reason
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for file, of in (("AppRow.qml", "app"), ("AppDetail.qml", "d")):
        with open(os.path.join(here, "src", "appkata", "qml", file), encoding="utf-8") as f:
            chip = f.read()
        assert (f'tip: "Microsoft Visual C++ Run-time" + (root.{of}.msvcrtRestart ? ": restart Windows to finish its install" : root.{of}.msvcrtOlder ? ": older than this app needs" : '
                f'root.{of}.msvcrtMissing ? ": not installed" : "")') in chip
        assert f"backend.msvcrtNeeded({{ url: root.{of}.url, name: root.{of}.name, older: !!root.{of}.msvcrtOlder }})" in chip
    with open(os.path.join(here, "src", "appkata", "qml", "ConfirmDialog.qml"), encoding="utf-8") as f:
        assert '(args.older ? "and the one on this computer is older than it needs. The latest is downloaded"' in f.read()


def test_an_install_records_the_run_time_its_app_needs(tmp_path):
    from appkata_core import install
    app = tmp_path / "app"
    app.mkdir()
    make_pe(app / "tool.exe", ["VCRUNTIME140.dll"])
    set_linker(app / "tool.exe", 14, 36)
    rec = {"current": {"path": str(app)}, "msvcrtNeeds": "14.44"}
    install._note_msvcrt(rec)
    assert (rec["msvcrt"], rec["msvcrtNeeds"]) == (True, "14.36")
    (app / "vcruntime140.dll").write_bytes(b"MZ")               # the next version carries it: nothing is needed, and no version stays
    install._note_msvcrt(rec)
    assert rec["msvcrt"] is False and "msvcrtNeeds" not in rec
    with open(install.__file__, encoding="utf-8") as f:
        source = f.read()
    assert source.count("_note_msvcrt(rec)") == 2 and "windows.needs_msvcrt(" not in source      # both placings of a portable app


# The walk thru of Dec 31, item 26 (D). The run-time's version came from the registry's `VC\\Runtimes\\x64` key, the
# redistributable's record of its own last install, and System32's DLL was only looked for without that key
# ("present", no version). So the version compared was not always the one of the file Windows gives an app: a DLL
# another product replaced, or removed, changed nothing the chip read. How it slipped past: #650 asked for a version
# and took the first place that had one, and no test named which file an app is served. The class is a fact read from
# a record about a thing in place of the thing. So the one source is the DLL Windows loads, read by a stand-in here
# (and by Windows itself in test_runtime_on_real_programs, and on the VM against the installed redistributable).
def test_the_run_times_version_comes_only_from_the_dll_windows_loads(tmp_path, monkeypatch):
    import ntpath
    import sys
    import reqdocs
    system = str(tmp_path / "System32")
    dll = ntpath.join(system, "vcruntime140.dll")
    read, files = [], set()
    here = {"version": "14.44.35211.0"}

    def file_version(path):
        read.append(path)
        return here["version"]

    def no_folder():
        raise OSError("Windows names no system folder")
    with monkeypatch.context() as m:
        m.setattr(w, "IS_WINDOWS", True)
        m.setattr(w, "system_folder", lambda: system)
        m.setattr(w, "file_version", file_version)
        m.setattr(os.path, "isfile", lambda p: p in files)
        m.setitem(sys.modules, "winreg", None)                  # the registry isn't read: importing it fails here
        assert w.msvcrt_installed() == "" and read == []        # no DLL: not installed, whatever else says
        assert w.msvcrt_state(w.msvcrt_installed(), "14.38") == "missing"
        files.add(dll)
        assert w.msvcrt_installed() == "14.44.35211.0" and read == [dll]
        assert w.msvcrt_state(w.msvcrt_installed(), "14.38") == "" and w.msvcrt_state(w.msvcrt_installed(), "14.50") == "older"
        here["version"] = "14.29.30139.0"                       # the DLL is another: so is the answer, at once
        assert w.msvcrt_state(w.msvcrt_installed(), "14.38") == "older"
        here["version"] = ""                                    # a DLL with no version resource serves any app
        assert w.msvcrt_installed() == "present" and w.msvcrt_state("present", "14.50") == ""
        m.setattr(w, "system_folder", no_folder)
        assert w.msvcrt_installed() == ""
        m.setattr(w, "system_folder", lambda: system)
        m.setattr(w, "IS_WINDOWS", False)
        assert w.msvcrt_installed() == ""
    assert not hasattr(w, "VC_RUNTIME_KEY")
    with open(w.__file__, encoding="utf-8") as f:
        source = f.read()
    reader = source[source.index("def msvcrt_installed("):source.index("def msvcrt_state(")]
    assert "import winreg" not in reader and "SystemRoot" not in reader
    rule = " ".join(reqdocs.item("R15.18.2").split())
    assert ("The installed run-time is the DLL Windows loads for an app, `vcruntime140.dll` in `System32`, and its version is that "
            "file's own (its version resource's file version): AppKata reads no other record of it, and without that DLL the run-time "
            "is missing.") in rule
    assert "Runtimes" not in rule and "it is compared with the first two numbers of the DLL's version." in rule
    assert "After it AppKata reads the installed version again, from the same DLL:" in " ".join(reqdocs.item("R15.18.3").split())


@on_windows
def test_runtime_on_real_programs(tmp_path):
    import shutil
    import sys
    home = os.path.dirname(sys.executable)          # Python for Windows imports the run-time, and carries it
    dll = next(f for f in os.listdir(home) if f.lower().startswith("python3") and f.lower().endswith(".dll") and f.lower() != "python3.dll")
    assert any(w.MSVC_DLL.match(d) for d in w.pe_imports(os.path.join(home, dll)))
    assert not w.needs_msvcrt(home)
    shutil.copy(os.path.join(home, dll), tmp_path / dll)  # the same library without the run-time beside it
    assert w.needs_msvcrt(str(tmp_path))
    # the walk thru of Dec 31, item 26, on real files: Windows' own reading of a version resource is what .NET reads
    # of the same file, for a library of Windows' and for the run-time this Python carries; a file with no version
    # resource has none; and this computer's run-time is read without failing, as a version or as none
    def net_says(file):                 # (read as scripts/windows_e2e.py reads it, each answer through w.reading_said: P2-14, P2-15)
        said = subprocess.run([os.path.join(w.system_folder(), "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-Command",
                               "$v = (Get-Item -LiteralPath $env:READ).VersionInfo; "
                               "'{0}.{1}.{2}.{3}' -f $v.FileMajorPart, $v.FileMinorPart, $v.FileBuildPart, $v.FilePrivatePart"],
                              env={**os.environ, "READ": file}, capture_output=True, text=True, timeout=120)
        return w.reading_said(said.returncode, said.stdout, said.stderr)
    import re
    import subprocess
    kernel = os.path.join(w.system_folder(), "kernel32.dll")
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", w.file_version(kernel)) and w.file_version(kernel) == net_says(kernel)
    # P2-13, each file held to the one answer. Of a file that is no whole program (kernel32.dll and this Python's
    # run-time, each damaged every way damaged_copies has), Windows itself says "no version resource", as recorded
    # on the VM on Jan 1 2027: that is why AppKata reads the file's headers first, raises, and counts such a
    # run-time as missing. The try/except that took either answer is gone
    carried_runtime = os.path.join(home, "vcruntime140.dll")
    for source in [kernel] + ([carried_runtime] if os.path.isfile(carried_runtime) else []):
        with open(source, "rb") as f:
            data = f.read()
        stem = os.path.basename(source)[:-4]
        headers, sections = pe_parts(data)
        resources = next(start + size for name, start, size in sections if name == ".rsrc")
        assert resources < len(data) and {"before-rsrc.dll", "mid-rsrc.dll"} <= set(damaged_copies(data))
        for name, cut in damaged_copies(data).items():
            path = str(tmp_path / (stem + "-" + name))
            with open(path, "wb") as f:
                f.write(cut)
            if len(cut) >= resources:           # (cut past its resources: Windows still reads the version there)
                assert name in ("before-last.dll", "mid-last.dll", "less-one.dll") and sections[-1][0] != ".rsrc", path
                assert w.windows_file_version(path) == w.windows_file_version(source) != "", path
            else:
                assert w.windows_file_version(path) == "", (path, "Windows' own answer of it is no longer \"no version resource\"")
            with pytest.raises(OSError) as e:
                w.file_version(path)
            assert e.value.errno == 193 and "not a whole program" in e.value.strerror, (path, e.value)
            assert w.version_or_present(path, w.file_version) == "", path
        # ...and a copy that lost only what follows its last section (a signature) is whole, with the file's version
        if len(data) > sections[-1][1] + sections[-1][2]:
            path = str(tmp_path / (stem + "-no-signature.dll"))
            with open(path, "wb") as f:
                f.write(data[:sections[-1][1] + sections[-1][2]])
            assert w.file_version(path) == w.file_version(source) != "", path
    # a whole program with no version resource, made here: Windows says so, and it is "present", which serves any app
    make_pe(tmp_path / "made.dll", ["KERNEL32.dll", "VCRUNTIME140.dll"])
    made = str(tmp_path / "made.dll")
    assert w.windows_file_version(made) == "" and w.file_version(made) == "" and w.version_or_present(made, w.file_version) == "present"
    with pytest.raises(OSError) as e:       # a file that isn't there
        w.file_version(str(tmp_path / "missing.dll"))
    assert e.value.errno == 2 and w.version_or_present(str(tmp_path / "missing.dll"), w.file_version) == ""
    system = os.path.join(w.system_folder(), "vcruntime140.dll")
    if os.path.isfile(system):          # (Windows' own reading of the same file is the check: the line before it repeated the code)
        assert w.msvcrt_installed() == w.reading_expected(net_says(system))      # ("present" where Windows prints 0.0.0.0: P2-14)
    else:
        assert w.msvcrt_installed() == ""
    # CR1, #650, on real files: the library names the toolset that made it, a 14.x, and that is what the app needs
    made = w.pe_linker(os.path.join(home, dll))
    assert made and made[0] == 14, made
    assert w.msvcrt_needed(str(tmp_path)) == "%d.%d" % made
    # the run-time this Python carries is at least as new as the toolset that made it (Microsoft's own rule, which
    # is what makes the linker's version a floor), read from the carried DLL's version resource by PowerShell
    carried = os.path.join(home, "vcruntime140.dll")
    if os.path.isfile(carried):
        said = w.file_version(carried)
        assert said == net_says(carried) and w.msvcrt_state(said, "%d.%d" % made) == "", (said, made)


# PR #1107's review, P1-9. The end-to-end script, which runs on a real Windows, held the DLL's version to the
# redistributable's own record of its install, all three numbers: the equality item 26 says doesn't always hold. On
# a computer with a vcruntime140.dll and no such record, or a DLL with no version, a correct AppKata failed, and the
# script's first failure ends its run, so no later app was reached. How it slipped past: it was written beside the
# one VM it ran on, where the two agree. It runs only there, so here its text: the check is against Windows' own
# reading of the same file, and the record decides nothing (P2-15; P3-35: the script's own words still said its
# first two numbers were held).
def test_the_end_to_end_script_holds_the_run_times_version_to_windows_reading_of_the_dll_not_to_the_redistributables_record():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "scripts", "windows_e2e.py"), encoding="utf-8") as f:
        script = f.read()
    assert 'said = windows_reads(os.path.join(windows.system_folder(), "vcruntime140.dll"))' in script
    assert 'check(read == windows.reading_expected(said),' in script                   # (the mapping is windows.py's: P2-14)
    # the record is printed and held to nothing: all three of its numbers, then its first two, each failed a correct reading (P2-15)
    assert "== recorded," not in script and "== recorded[:2]," not in script
    assert 'print("      note: the redistributable recorded no version of its own' in script
    assert "first two numbers" not in script
    # P3-34: the download's own version, which decides what is said where the DLL is still older, is read from
    # Microsoft's real bundle by the run, and held to a version's form (never to the DLL's, P2-15)
    assert "meaning = install.install_msvcrt(took)" in script and 'check(version_form(took.get("download")),' in script
    assert "install.install_msvcrt()\n                        check(bool(" not in script
    names = {}
    exec(script[script.index("def version_form("):script.index("def check(")], names)
    form = names["version_form"]
    assert form("14.52.37025.0") and not any(form(v) for v in ("", None, "14.52", "14.52.37025.x", "present", 14))
    compile(script, "windows_e2e.py", "exec")


# The owner's decision of Dec 31, 6:51 PM: the offered run-time comes from Microsoft's vs/18 link, the v14
# Redistributable (14.52 that day), which serves every v14 app. The vs/17 link is Visual Studio 2022's, whose 14.4x
# stays older than an app built with a later toolset needs: the "still older" case of P1-18, made rare.
# #1107's review, question Q2-3 (B): the vc14 link, which Microsoft's page names as the latest supported v14's and
# which leads to the vs/18 link today, so R15.18.3's "the newest" holds by the link's own name.
def test_the_offered_run_time_is_microsofts_v14_redistributable():
    import reqdocs
    assert w.VC_REDIST_URL == "https://aka.ms/vc14/vc_redist.x64.exe"
    rule = " ".join(reqdocs.item("R15.18.3").split())
    assert ("`vc_redist.x64.exe` (`https://aka.ms/vc14/vc_redist.x64.exe`, Microsoft's link for the latest supported v14 Redistributable, "
            "which serves every app of a v14 toolset)") in rule
    assert "vs/17" not in reqdocs.text() and "vs/18" not in reqdocs.text() and "**Microsoft Visual C++ v14 Redistributable**, x64" in " ".join(reqdocs.text().split())
    assert w.msvcrt_state("14.52.37025.0", "14.50") == "" and w.msvcrt_state("14.44.35211.0", "14.50") == "older"


# PR #1107's review, P1-6. The rules file_version decides (the structure's signature, a version of all zeros, a block
# too short, the split into four numbers) were in one body with its three calls into Windows, so they ran only on
# Windows, where one test reads real files: none of all zeros, none with another signature. Returning "0.0.0.0" for
# zeros, which the owner's decision 13 reads as no version, passed every test. How it slipped past: the module's own
# rule ("the decisions are pure functions, tested on any OS") wasn't kept for a function written around ctypes. The
# class is a decision that only one system's tests can reach; so it is a function of the bytes Windows hands over.
def test_the_version_in_a_version_resources_fixed_part_is_read_by_rules_every_systems_tests_hold():
    import struct
    import reqdocs

    def block(signature, high, low, more=b"\0" * 36):
        return struct.pack("<IIII", signature, 0x00010000, high, low) + more
    real = block(0xFEEF04BD, (14 << 16) | 44, (35211 << 16) | 0)            # vcruntime140.dll of the 14.44 redistributable
    assert len(real) == 52 and w.fixed_file_version(real) == "14.44.35211.0"
    assert w.fixed_file_version(real[:16]) == "14.44.35211.0"               # (the version is its first sixteen bytes)
    assert w.fixed_file_version(block(0xFEEF04BD, 0, 0)) == ""              # all zeros: no version (decision 13), never "0.0.0.0"
    assert w.fixed_file_version(block(0xFEEF04BD, 0, 1)) == "0.0.0.1"       # (any number in it is one)
    # a block that isn't a fixed part is told from one of no version (None, not ""): a damaged resource's, which
    # file_version raises for, so the run-time counts as missing and the log says why (P2-16)
    assert w.fixed_file_version(block(0xFEEF04BE, (14 << 16) | 44, 0)) is None       # another structure's signature
    assert w.fixed_file_version(block(0xBD04EFFE, (14 << 16) | 44, 0)) is None       # (the signature in the other byte order)
    assert w.fixed_file_version(real[:15]) is None and w.fixed_file_version(b"") is None  # too short for a version
    with open(w.__file__, encoding="utf-8") as f:
        reader = f.read()
    assert 'raise OSError(0, "the version resource\'s fixed part isn\'t one", path)' in reader
    assert 'raise OSError(0, "Windows couldn\'t read the version resource\'s fixed part", path)' in reader
    assert '(ctypes.FormatError(error).strip() if error else "") or "Windows couldn\'t read the file\'s version"' in reader
    assert w.fixed_file_version(block(0xFEEF04BD, (65535 << 16) | 65535, (65535 << 16) | 65535)) == "65535.65535.65535.65535"
    assert w.fixed_file_version(block(0xFEEF04BD, (14 << 16) | 0, 65535)) == "14.0.0.65535"      # a low word of 65535 is the last number's
    # a version of no number AppKata reads serves any app, and the first two numbers are what is compared
    assert w.msvcrt_state(w.fixed_file_version(real), "14.38") == "" and w.msvcrt_state(w.fixed_file_version(real), "14.50") == "older"
    assert w.msvcrt_state(w.fixed_file_version(block(0xFEEF04BD, 0, 0)) or "present", "14.50") == ""
    rule = " ".join(reqdocs.item("R15.18.2").split())
    assert "the first two numbers of the DLL's version" in rule
    # (P1-8: the requirement named only "no version resource", and the decision on all zeros was in the code alone)
    assert "A DLL with no version resource, or one whose version is all zeros, has no version AppKata reads, and serves any app." in rule


# PR #1107's review, P1-7. file_version gave "" for a file with no version resource and for every failure of the
# read, and msvcrt_installed made every "" a run-time "of a version nothing says", which serves any app: a
# vcruntime140.dll cut short by a failed copy, which Windows can't load, showed no warning and no offer. With the
# registry's key no longer read (item 26) the DLL's read decides alone. How it slipped past: the one value "" stood
# for two answers. The class is a failure read as the harmless case; so the error is told apart (Windows' three
# "no version resource" errors), and the rest is no run-time, said in the log.
def test_a_runtime_dll_whose_version_windows_cant_read_counts_as_missing_and_one_with_no_version_as_present(caplog):
    import reqdocs
    assert [e for e in (0, 2, 5, 32, 193, 1812, 1813, 1814, 1815) if w.no_version_resource(e)] == [1812, 1813, 1814]
    dll = r"C:\Windows\System32\vcruntime140.dll"
    assert w.version_or_present(dll, lambda path: "14.44.35211.0") == "14.44.35211.0"
    assert w.version_or_present(dll, lambda path: "") == "present" and w.msvcrt_state("present", "14.50") == ""
    assert caplog.text == ""

    def damaged(path):
        raise OSError(193, "%1 is not a valid Win32 application", path)
    with caplog.at_level("WARNING"):
        assert w.version_or_present(dll, damaged) == "" and w.msvcrt_state("", "14.0") == "missing"
    assert "the Visual C++ run-time counts as missing: Windows couldn't read the version of " + dll in caplog.text and "193" in caplog.text
    with open(w.__file__, encoding="utf-8") as f:
        code = f.read()
    assert "    return version_or_present(dll, file_version)\n" in code and "return unread()" in code       # (what runs on Windows only)
    assert ("A DLL that isn't a whole program (it has no program's headers, or one of its sections ends past the file's end, as after "
            "a copy cut short), or whose version Windows can't read for another reason, counts as missing, and the log says why; "
            "Windows itself reports a file cut short as one with no version resource, so AppKata reads the file's headers for it."
            in " ".join(reqdocs.item("R15.18.2").split()))


def pe_parts(data):
    """(Where a program's headers end, [(a section's name, where its bytes start, how many)])."""
    import struct
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    count, optional = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
    table = pe + 24 + optional
    return table + 40 * count, [(data[at:at + 8].rstrip(b"\0").decode("ascii"), *struct.unpack_from("<II", data, at + 16)[::-1])
                                for at in range(table, table + 40 * count, 40)]


def damaged_copies(data):
    """A program's bytes damaged each way a cut-short copy or a wrong file is: {name: bytes}. Where the cut takes
    any of the program's resources (its `.rsrc` section) or more, Windows 10 22H2 answers a version read of the
    copy as it answers one of a whole program with no version resource (recorded on the VM, Jan 1 2027, for
    kernel32.dll and vcruntime140.dll: 1812 of the first three here, 1813 of the rest); where the cut is past the
    resources, it still reads the version."""
    headers, sections = pe_parts(data)
    first, last = sections[0], sections[-1]
    out = {"zeros.dll": b"MZ" + b"\0" * 200, "empty.dll": b"", "text.dll": b"not a program\r\n" * 40,
           "headers.dll": data[:headers], "half.dll": data[:(last[1] + last[2]) // 2],
           "mid-first.dll": data[:first[1] + first[2] // 2], "before-last.dll": data[:last[1]],
           "mid-last.dll": data[:last[1] + last[2] // 2], "less-one.dll": data[:last[1] + last[2] - 1]}
    for name, start, size in sections:
        if name == ".rsrc":
            out.update({"before-rsrc.dll": data[:start], "mid-rsrc.dll": data[:start + size // 2]})
    return out


# #1107's review, P2-13. P1-7's fix rested on one assumption, that Windows reports a file it can't read as a program
# with an error other than its three "no version resource" ones, and the one Windows test of a damaged file took
# either answer. Recorded on the VM (Windows 10 22H2, Jan 1 2027), the assumption is false: Windows answers 1812 of
# "MZ" and zeros, of an empty file and of text, and 1813 of a library cut to its headers, to half its length, or
# before or within its resources, which is what it answers of a whole program with no version resource. So a
# vcruntime140.dll cut short by a failed copy was still "present", a run-time that serves every app. How it
# slipped past: the fix was written from the documentation, which names none of the function's errors, and proven
# with a made-up error; the test that met a real damaged file accepted both outcomes. The class is a rule about
# another system's answer that no run on that system decided. Whole is told by the file now (pe_damage), on any
# system, and the Windows test (test_runtime_on_real_programs) holds each file to the one answer.
def test_a_runtime_dll_that_is_no_whole_program_counts_as_missing_whatever_windows_says_of_its_version(tmp_path, monkeypatch, caplog):
    make_pe(tmp_path / "whole.dll", ["KERNEL32.dll", "VCRUNTIME140.dll"], delay=["MSVCP140.dll"])
    whole = (tmp_path / "whole.dll").read_bytes()
    headers, sections = pe_parts(whole)
    assert len(sections) == 1 and sections[0][1] + sections[0][2] == len(whole) and w.pe_damage(whole, len(whole)) == ""
    assert w.pe_head(str(tmp_path / "whole.dll")) == (whole[:headers] if headers > 4096 else whole[:4096], len(whole))
    # what follows the last section (a signature) is not asked for, and a program of no section is whole
    assert w.pe_damage(whole[:headers], len(whole) + 4096) == ""
    none = bytearray(whole[:headers])
    none[none.index(b"PE\0\0") + 6] = 0
    assert w.pe_damage(bytes(none), len(none)) == ""
    asked = []

    def windows_says(path):             # Windows' recorded answer of each of these files: no version resource
        asked.append(os.path.basename(path))
        return ""
    monkeypatch.setattr(w, "windows_file_version", windows_says)
    copies = damaged_copies(whole)
    why = {"zeros.dll": "it has no program's header (PE)", "empty.dll": "it has no program's header (MZ)",
           "text.dll": "it has no program's header (MZ)", "headers.dll": "its .idata section ends at byte",
           "half.dll": "its headers end past the file's end", "mid-first.dll": "its .idata section ends at byte",
           "before-last.dll": "its .idata section ends at byte", "mid-last.dll": "its .idata section ends at byte",
           "less-one.dll": f"its .idata section ends at byte {len(whole)}, past the file's end at {len(whole) - 1}"}
    assert sorted(why) == sorted(copies)
    for name, data in copies.items():
        path = tmp_path / name
        path.write_bytes(data)
        assert w.pe_damage(*w.pe_head(str(path))).startswith(why[name]), (name, w.pe_damage(*w.pe_head(str(path))))
        with pytest.raises(OSError) as e:
            w.file_version(str(path))
        assert e.value.errno == 193 and e.value.strerror.startswith("not a whole program: " + why[name]), (name, e.value)
        caplog.clear()
        with caplog.at_level("WARNING"):
            assert w.version_or_present(str(path), w.file_version) == "" and w.msvcrt_state("", "14.0") == "missing", name
        assert "the Visual C++ run-time counts as missing" in caplog.text and "not a whole program" in caplog.text, name
    assert asked == []                  # (Windows isn't asked of a file that is no whole program)
    # a whole program: what Windows reads of it decides, a version, or none ("present", which serves any app)
    assert w.file_version(str(tmp_path / "whole.dll")) == "" and w.version_or_present(str(tmp_path / "whole.dll"), w.file_version) == "present"
    monkeypatch.setattr(w, "windows_file_version", lambda path: "14.44.35211.0")
    assert w.version_or_present(str(tmp_path / "whole.dll"), w.file_version) == "14.44.35211.0"
    # a section table past the first 4096 bytes is read too, and a file that isn't there raises as before
    far = bytearray(whole)
    far[0x3C:0x40] = (8192).to_bytes(4, "little")
    moved = bytes(far[:0x40]) + b"\0" * (8192 - 0x40) + whole[0x40:]
    (tmp_path / "far.dll").write_bytes(moved)
    data, size = w.pe_head(str(tmp_path / "far.dll"))
    assert size == len(moved) and len(data) == 8192 + headers - 0x40 and w.pe_damage(data, size) == ""
    with pytest.raises(OSError) as e:
        w.file_version(str(tmp_path / "missing.dll"))
    assert e.value.errno == 2
    # a file shorter than a program's first header, with its first two letters or without
    for short in (b"MZ", b"MZ" + b"\0" * 61, b"M", b"\0" * 63):
        assert w.pe_damage(short, len(short)) == "it has no program's header (MZ)", short
        (tmp_path / "short.dll").write_bytes(short)
        assert w.pe_head(str(tmp_path / "short.dll")) == (short, len(short))
    assert w.pe_damage(b"MZ" + b"\0" * 62, 64) == "it has no program's header (PE)"
    with open(w.__file__, encoding="utf-8") as f:
        code = f.read()
    assert "    cut = pe_damage(*pe_head(path))\n    if cut:\n        raise OSError(193," in code


def test_a_pe_header_placed_far_into_a_large_file_is_no_programs_and_the_file_isnt_read_to_it(tmp_path, monkeypatch):
    """P3-26: `pe_head` read up to where the first header says the PE header is, bounded by the file's length
    alone: a 200 MB file with its PE header 4096 bytes before its end was read whole, twice. A file of that
    shape (sparse here), and one with the header just past the limit: the first 4096 bytes are all that is read,
    and it counts as no program; a header at the limit is still read, with its section table."""
    import builtins
    import struct
    got = []
    real_open = builtins.open

    class Counted:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def read(self, n=-1):
            data = self.f.read(n)
            got.append(len(data))
            return data

        def seek(self, at):
            return self.f.seek(at)
    monkeypatch.setattr(w, "open", lambda path, mode="r", **k: Counted(real_open(path, mode, **k)), raising=False)

    def program(name, pe, size, sections=3):
        with real_open(tmp_path / name, "wb") as f:
            f.write(b"MZ" + b"\0" * 58 + struct.pack("<I", pe))
            f.seek(pe)
            f.write(b"PE\0\0" + struct.pack("<HH", 0x8664, sections) + b"\0" * 12 + struct.pack("<HH", 240, 0x22))
            f.truncate(size)
        return str(tmp_path / name)
    size = 64 * 1024 * 1024
    for name, pe in (("end.dll", size - 4096), ("past.dll", w.PE_HEADER_WITHIN + 1)):
        del got[:]
        data, length = w.pe_head(program(name, pe, size))
        assert (len(data), length, got) == (4096, size, [4096]), (name, len(data), got)
        assert w.pe_damage(data, length) == "it has no program's header (PE)"
    del got[:]
    data, length = w.pe_head(program("at.dll", w.PE_HEADER_WITHIN, size))
    end = w.PE_HEADER_WITHIN + 24 + 240 + 40 * 3
    assert (len(data), length, got) == (end, size, [4096, w.PE_HEADER_WITHIN + 24, end]) and w.pe_damage(data, length) == ""
    # the most a file can make it read: the limit and a full section table
    del got[:]
    data, _ = w.pe_head(program("most.dll", w.PE_HEADER_WITHIN, size, sections=65535))
    assert max(got) == len(data) == w.PE_HEADER_WITHIN + 24 + 240 + 40 * 65535 < 4 * 1024 * 1024


def test_boot_time_reads_windows_own_uptime_and_its_windows_lines_run_on_any_system(monkeypatch):
    """P3-2: `boot_time` read `ctypes`, which this module imports only inside its other functions, so on Windows
    it raised NameError, in the thread of a run-time install that ended with a restart pending: no restart mark,
    no refresh, nothing logged. Every test stood the function in. Its Windows lines run here with Windows' call
    stood in, so a name they read and nothing binds fails on any system (tests/test_names_bound.py holds the
    class)."""
    import ctypes
    import time
    import types
    asked = []

    def ticks():
        asked.append(ticks.restype)
        return 5_000_000            # milliseconds: up for 5000 s
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=types.SimpleNamespace(GetTickCount64=ticks)), raising=False)
    monkeypatch.setattr(w, "IS_WINDOWS", True)
    before = int(time.time())
    assert before - 5001 <= w.boot_time() <= int(time.time()) - 5000 and asked == [ctypes.c_ulonglong]
    monkeypatch.setattr(w, "IS_WINDOWS", False)
    assert w.boot_time() == 0 and len(asked) == 1


@on_windows
def test_on_windows_boot_time_is_a_moment_before_now_and_two_readings_are_one_start_of_windows():
    """P3-2, P3-34: Windows' own reading, which no test or script had called."""
    import time
    one, two = w.boot_time(), w.boot_time()
    assert isinstance(one, int) and 0 < one <= time.time() and time.time() - one < 20 * 365 * 86400, one
    assert not w.started_since(one, two) and w.started_since(one, two + w.BOOT_SLACK + 1)


# ---------------------------------------------------------------- an installer run with administrator rights (R15.7.5; CR1, #327)
# How it slipped past: the installer tests stopped at the command's words (test_installer_arguments_by_scope),
# and nothing asked which file Windows is handed with administrator rights. It was the download itself,
# in a folder any program of the user's can write, started after the check and the UAC prompt.
def _elevated_values(args: str) -> dict:
    """What the script Windows is asked to elevate holds: its values, read back from its own text."""
    import base64
    import re
    script = base64.b64decode(args.split("-EncodedCommand ")[1]).decode("utf-16-le")
    said = {name: base64.b64decode(value).decode("utf-8") for name, value in re.findall(r"\$(\w+) = V '([A-Za-z0-9+/=]*)'", script)}
    numbers = {name: int(value) for name, value in re.findall(r"\$(\w+) = \[(?:int|long)\](\d+)", script)}       # $len, $owner, $held, $logh
    return {**said, **numbers, "msi": re.search(r"\$msi = \$(true|false)", script).group(1) == "true", "script": script}


SYSTEM_FOLDER, SHELL_EXECUTE, POWERSHELL, HANDLE_OF = w.system_folder, w.shell_execute, w.powershell, getattr(w, "handle_of", None)
ASKER_SID = w.asker_sid
NEW_PROCESS_VARIABLE = w.new_process_variable


@pytest.fixture(autouse=True)
def windows_system_folder(monkeypatch):
    """Off Windows there is no Windows to name its system folder (windows.system_folder asks it, and
    reads no environment value in its place), so the tests that go as far as starting a program get
    a stand-in for it. On Windows it is Windows' own answer. The stand-in is spelled as Windows spells
    its answer, `system32` in small letters: with `System32` here, a test that compared the letters'
    case passed off Windows and failed on it (the Windows run of 7f353c1)."""
    if os.name != "nt":
        monkeypatch.setattr(w, "system_folder", lambda: "C:\\Windows\\system32")


@pytest.fixture
def installer_road(windows_road, monkeypatch):
    """The installers' road on any OS: no signature, no Uninstall entries, and Windows' own start of a
    program replaced by `started`, the calls, each answered with `road["code"]` or, for the script
    that runs with administrator rights, by what that script would find. It is told no path
    (CR1, #768): `handles` are the files AppKata held open as it asked, by the numbers it handed
    over (handle_of's stand-in), and the script's stand-in takes one over as the script does, from
    this process alone and only while it is held open. Then the file's own SHA-256, from its
    start, is compared with the one it was given. An `.msi` it starts leaves `road["log"]` as its
    log in the file it was handed for one. `swap` is what happens to the download, by its path,
    after AppKata's check and before the script reads."""
    import hashlib
    road = {"started": [], "code": 0, "swap": None, "log": None, "handles": {}}

    def handle_of(f):
        road["handles"][1000 + 4 * len(road["handles"])] = f
        return 1000 + 4 * (len(road["handles"]) - 1)

    def taken(v, number):
        f = road["handles"].get(number)
        return f if v["owner"] == os.getpid() and f is not None and not f.closed else None

    def shell_execute(program, args="", elevate=False, wait=True, cwd="", show=1, timeout=3600):
        road["started"].append({"program": program, "args": args, "elevate": elevate, "show": show})
        if not elevate:
            return road["code"]
        v = _elevated_values(args)
        assert "src" not in v and "logto" not in v, "the script is told a path of the user's"
        if road["swap"]:
            road["swap"](road["handles"][v["held"]].name)
        f = taken(v, v["held"])
        if f is None:
            return w.NOT_STARTED                                  # what it can't take over, it makes no copy of
        f.seek(0)
        if hashlib.sha256(f.read(v["len"] + 1)).hexdigest() != v["want"]:
            return w.CHANGED
        log = taken(v, v["logh"])
        if v["msi"] and log is not None and road["log"] is not None:
            log.write(road["log"].encode("utf-16"))             # msiexec's log (`log`), into the file AppKata made for it
            log.flush()
        return road["code"]
    monkeypatch.setattr(w, "handle_of", handle_of, raising=False)
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    monkeypatch.setattr(w, "authenticode", lambda path: ("NotSigned", ""))
    monkeypatch.setattr(w, "uninstall_entries", lambda: {})
    monkeypatch.setattr(w, "processes_in", lambda folder: [])
    return road


ODD = "Demo's $(tool) `setup` ‘1.0’"            # a name PowerShell would read as more than text, were it pasted in


@pytest.mark.parametrize("kind, exe_kind, args", [
    ("msi", "", "/qn /norestart ALLUSERS=1"),
    ("exe", "inno", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS"),
    ("exe", "electron", "/S /allusers"),
])
def test_an_installer_for_everyone_is_started_by_the_script_that_copies_and_checks_it(installer_road, env, server, tmp_path, kind, exe_kind, args):
    import hashlib
    import urllib.parse
    from appkata_core import install
    root, base = server
    name, data = f"{ODD}.{kind}", b"MZ, an installer as its release published it"
    (root / name).write_bytes(data)
    a = Asset(name, f"{base}/{urllib.parse.quote(name)}", len(data))
    rec = install.install(env, {**APP, "installVersion": "1.0", "exeKind": exe_kind}, a, kind, [a],
                          portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone"))
    (started,) = installer_road["started"]                    # one start, and it is not of the downloaded file
    assert started["elevate"] and started["show"] == 0
    # the PowerShell in the folder Windows names, as Windows spells it (`system32` there): never by the letters' case
    assert started["program"] == w.system_folder() + "\\WindowsPowerShell\\v1.0\\powershell.exe"
    assert started["args"].startswith("-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand ")
    v = _elevated_values(started["args"])
    folder = os.path.join(install.downloads_dir(), rec["id"])
    assert v["name"] == name and v["want"] == hashlib.sha256(data).hexdigest() and v["len"] == len(data)
    assert v["argl"] == args and v["msi"] is (kind == "msi")
    # it is told no path (#768): the download is the file AppKata had open as it asked, handed over by this process and a number,
    # and so is the file an .msi's log is handed back in (#741), of which msiexec is told nothing
    held = installer_road["handles"]
    assert v["owner"] == os.getpid() and held[v["held"]].name == os.path.join(folder, name) and held[v["held"]].mode == "rb"
    assert (held[v["logh"]].name, held[v["logh"]].mode) == (os.path.join(folder, "msi.log"), "xb") if kind == "msi" else v["logh"] == 0
    assert all(f.closed for f in held.values())               # and held no longer than the script ran
    told = {k: x for k, x in v.items() if k != "script"}
    assert set(told) == {"want", "name", "argl", "msi", "len", "owner", "held", "logh"} and not any(str(tmp_path) in str(x) for x in told.values())
    assert not any(odd in v["script"] for odd in ("Demo", "$(tool)", "‘", folder))         # its values are base64, not pasted text
    assert rec["sha256"] == {"1.0": v["want"]} and rec["installer"] == (exe_kind or "msi")


@pytest.mark.parametrize("kind, exe_kind, scope, program, args", [
    ("msi", "", "me", "msiexec.exe", '/i "{file}" /qn /norestart /l*v "{log}" ALLUSERS=2 MSIINSTALLPERUSER=1'),
    ("exe", "inno", "me", "{file}", "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER"),
    ("exe", "nsis", "everyone", "{file}", "/S"),                 # it decides for itself, and asks Windows itself if it needs to
    ("exe", "installer", "me", "{file}", ""),
])
def test_an_installer_appkata_doesnt_elevate_is_started_as_before(installer_road, env, server, tmp_path, kind, exe_kind, scope, program, args):
    from appkata_core import install
    root, base = server
    name = f"setup.{kind}"
    (root / name).write_bytes(b"MZ")
    a = Asset(name, f"{base}/{name}", 2)
    rec = install.install(env, {**APP, "installVersion": "1.0", "exeKind": exe_kind}, a, kind, [a],
                          portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope=scope))
    folder = os.path.join(install.downloads_dir(), rec["id"])
    said = {"file": os.path.join(folder, name), "log": os.path.join(folder, "msi.log")}
    assert installer_road["started"] == [{"program": program.format(**said), "args": args.format(**said), "elevate": False, "show": 1}]


def _replaced(path):
    with open(path, "wb") as f:
        f.write(b"MZ, another installer")


@pytest.mark.parametrize("swap, code, error", [
    (_replaced, 0, "the downloaded file changed after it was checked; nothing was installed"),
    (None, "NOT_STARTED", "Windows couldn't make the administrators' copy of the installer or start it; nothing was installed"),
    (None, 1223, ""),                                           # declined at the UAC prompt: cancelled (R15.7.3)
    (None, 1603, "the installer exited with code 1603"),
], ids=["swapped after the check", "no copy", "declined", "the installer failed"])
def test_an_installer_that_isnt_the_file_that_was_checked_is_not_started(installer_road, env, server, tmp_path, swap, code, error):
    from appkata_core import install
    root, base = server
    (root / "setup.msi").write_bytes(b"MZ, an installer as its release published it")
    a = Asset("setup.msi", f"{base}/setup.msi", 44)
    installer_road.update(swap=swap, code=getattr(w, code) if isinstance(code, str) else code)
    with pytest.raises(install.Cancelled if not error else install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "1.0"}, a, "msi", [a],
                        portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone"))
    assert not error or str(e.value) == error
    assert len(installer_road["started"]) == 1 and not env.one("SELECT 1 FROM installs")


# How it slipped past (#780's pass 1, B1-2): #327's tests ask which file Windows is handed with
# administrator rights where AppKata asks for them itself, and hold every other installer to "as
# before": the download's own path, its words, and nothing of the file between AppKata's check and
# the installer's last moment. R15.7.5 said so too ("started from the downloads folder"). But an
# installer whose manifest asks for administrator rights gets them all the same, by Windows' own
# prompt for the path, in a folder any program of the user's can change. The class is a file that
# is checked and then handed on by its path, and the tests of it asked only the road that says
# "elevated": this one asks every start of a downloaded installer what is held at that moment.
OPEN_HELD = getattr(w, "open_held", None)


@pytest.fixture
def held_road(installer_road, monkeypatch):
    """The installers' road, with what AppKata held open (open_held) and when: `held` is each file
    by its path, and `at_start` says of each start which of them were open then, and how far
    each had been read."""
    held, at_start = [], []

    def open_held(file):
        f = OPEN_HELD(file)
        held.append((file, f))
        return f

    start = w.shell_execute

    def shell_execute(program, args="", **how):
        at_start.append([(file, f.closed or f.tell()) for file, f in held])
        return start(program, args, **how)
    monkeypatch.setattr(w, "open_held", open_held, raising=False)
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    installer_road.update(held=held, at_start=at_start)
    return installer_road


@pytest.mark.parametrize("kind, exe_kind, scope", [
    ("exe", "nsis", "everyone"), ("exe", "wix", "everyone"), ("exe", "installshield", "me"), ("exe", "installer", "me"),     # they decide for themselves
    ("exe", "inno", "me"), ("exe", "electron", "me"), ("exe", "squirrel", "me"), ("msi", "", "me"),                           # asked for Just me
])
def test_an_installer_appkata_doesnt_elevate_is_started_with_its_download_held_open_until_it_exits(held_road, env, server, tmp_path, kind, exe_kind, scope):
    import hashlib
    from appkata_core import install
    root, base = server
    name, data = f"setup.{kind}", b"MZ, an installer as its release published it"
    (root / name).write_bytes(data)
    a = Asset(name, f"{base}/{name}", len(data))
    rec = install.install(env, {**APP, "installVersion": "1.0", "exeKind": exe_kind}, a, kind, [a],
                          portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope=scope))
    file = os.path.join(install.downloads_dir(), rec["id"], name)
    (started,) = held_road["started"]
    assert not started["elevate"] and file in (started["program"], started["args"].split('"')[1] if kind == "msi" else "")
    # as Windows was asked to start it, the download was open, read to its end for the check, and nothing else was held
    assert held_road["at_start"] == [[(file, len(data))]]
    assert [(path, f.closed) for path, f in held_road["held"]] == [(file, True)]          # and let go once the installer had exited
    assert rec["sha256"] == {"1.0": hashlib.sha256(data).hexdigest()} and not os.path.exists(file)


def _removed(path):
    os.remove(path)


def _a_folder(path):
    os.remove(path)
    os.mkdir(path)


@pytest.mark.parametrize("kind, exe_kind", [("exe", "nsis"), ("exe", "installer"), ("exe", "inno"), ("msi", "")])
@pytest.mark.parametrize("swap, error", [
    (_replaced, "the downloaded file changed after it was checked; nothing was installed"),
    (_removed, "couldn't run the installer: "), (_a_folder, "couldn't run the installer: "),
], ids=["other bytes", "gone", "a folder"])
def test_an_installer_appkata_doesnt_elevate_isnt_started_when_its_download_is_no_longer_the_file_that_was_checked(held_road, env, server, tmp_path, monkeypatch,
                                                                                                             kind, exe_kind, swap, error):
    """Between AppKata's checks of the download (its checksum, then its signature) and the start, a
    program of the user's puts another file at its path, or takes it away: nothing is started,
    and the install fails with what R15.7.5 says, R4.4's message for a file that changed."""
    import re
    import reqdocs
    from appkata_core import install
    r4, r15 = (re.sub(r"\s+", " ", reqdocs.item(rid)) for rid in ("R4.4", "R15.7.5"))
    last = r15[r15.index("An installer that AppKata starts without administrator rights"):]
    assert ("is started from the downloads folder: the UAC prompt is then Windows' own for that file, and names its publisher. AppKata can't tell "
            "which installer will ask, so every installer it starts without administrator rights is started with its download held open: AppKata "
            "opens the file shared for reading alone, reads it once more for its SHA-256, and keeps it open until the installer exits.") in last
    assert "A download that changed after AppKata's check is not started, and the install fails with R4.4's message." in last
    assert ("One that can't be opened so (it is gone, a folder is at its path, or another program has it open to write to it or to delete it) is not "
            'started either, and the install fails with "couldn\'t run the installer" and Windows\' reason.') in last
    if swap is _replaced:
        assert error == re.search(r"A file that changed after AppKata's check is not installed: \"([^\"]+)\"", r4).group(1) == _refusal(w.CHANGED)
    root, base = server
    name = f"setup.{kind}"
    (root / name).write_bytes(b"MZ, an installer as its release published it")
    a = Asset(name, f"{base}/{name}", 44)
    monkeypatch.setattr(w, "authenticode", lambda path: (swap(path), ("NotSigned", ""))[1])        # after the last check AppKata makes of it
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "1.0", "exeKind": exe_kind}, a, kind, [a],
                        portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="me"))
    assert str(e.value) == error if swap is _replaced else str(e.value).startswith(error)
    assert held_road["started"] == [] and not env.one("SELECT 1 FROM installs")
    assert all(f.closed for _, f in held_road["held"])


def test_a_download_is_held_shared_for_reading_alone_and_nobody_writes_to_it_deletes_it_or_renames_it_meanwhile(tmp_path, monkeypatch):
    """open_held() and run_held() themselves. Off Windows, what Windows would be asked, by stand-ins
    for Python's own two modules for it: the file to read, shared for reading alone, and only one
    that is there. On Windows itself (the test VM) it is held for real: a copy of cmd.exe is the
    installer, and while it is held, and as it is started, every way of changing the file or its
    path fails, and it starts all the same."""
    import hashlib
    import shutil
    import sys
    import types
    folder = tmp_path / "downloads" / "demo-tool"
    folder.mkdir(parents=True)
    setup, other = folder / "setup one.exe", folder / "other.exe"
    other.write_bytes(b"MZ, another installer")
    assert w.FILE_SHARE_READ == 1                                # and neither FILE_SHARE_WRITE (2) nor FILE_SHARE_DELETE (4)
    if os.name != "nt":
        setup.write_bytes(b"MZ, an installer as its release published it")
        sha = hashlib.sha256(setup.read_bytes()).hexdigest()
        asked, closed, refuse = [], [], []

        def create_file(*args):
            asked.append(args)
            return os.open(args[0], os.O_RDONLY)                 # an OSError for a file that is gone, as CreateFileW's is

        def open_osfhandle(handle, flags):
            if refuse:
                raise OSError(9, "no file for it")
            return handle
        winapi = types.SimpleNamespace(CreateFile=create_file, CloseHandle=lambda h: (closed.append(h), os.close(h)), GENERIC_READ=0x80000000,
                                       OPEN_EXISTING=3, NULL=0)
        with monkeypatch.context() as m:
            m.setattr(w, "IS_WINDOWS", True)
            m.setitem(sys.modules, "_winapi", winapi)
            m.setitem(sys.modules, "msvcrt", types.SimpleNamespace(open_osfhandle=open_osfhandle))
            with w.open_held(str(setup)) as f:
                assert f.mode == "rb" and w.checked_length(f, sha) == 44
            assert asked == [(str(setup), 0x80000000, 1, 0, 3, 0, 0)] and f.closed and not closed
            with pytest.raises(OSError):
                w.open_held(str(folder / "gone.exe"))
            refuse.append(True)                                 # a handle Python can't make a file of is closed, not left held
            with pytest.raises(OSError):
                w.open_held(str(setup))
            assert len(closed) == 1
    else:
        shutil.copy(os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "cmd.exe"), setup)
        sha = hashlib.sha256(setup.read_bytes()).hexdigest()
    changes = {"written to": lambda: open(setup, "r+b").close(), "added to": lambda: open(setup, "ab").close(), "deleted": lambda: os.remove(setup),
               "renamed": lambda: os.rename(setup, folder / "away.exe"), "replaced": lambda: os.replace(other, setup),
               "its folder renamed": lambda: os.rename(folder, folder.parent / "away"),
               "the folder above renamed": lambda: os.rename(folder.parent, tmp_path / "away")}
    starts = []

    def start(program, args="", **how):
        """As Windows is asked to start it, and so until it exits: nothing of it can be changed. Then Windows itself starts it."""
        starts.append((program, args, how.get("cwd")))
        if os.name != "nt":
            return 3010
        for what, change in changes.items():
            with pytest.raises(OSError):
                change()
                pytest.fail(f"while it was held, the download was {what}")
        assert setup.read_bytes()[:2] == b"MZ"                   # reading it is all that anyone may
        return SHELL_EXECUTE(program, args, **{**how, "show": 0})
    monkeypatch.setattr(w, "shell_execute", start)
    assert w.run_held(str(setup), sha, str(setup), "/d /c exit 3010") == 3010
    assert starts == [(str(setup), "/d /c exit 3010", str(folder))]
    assert w.run_held(str(setup), sha.upper(), str(setup), "/d /c exit 7") == (7 if os.name == "nt" else 3010)
    assert w.run_held(str(setup), "ab" * 32, str(setup), "/d /c exit 7") == w.CHANGED and len(starts) == 2      # not the file that was checked: not started
    for gone in (folder / "gone.exe", folder):
        with pytest.raises(OSError):
            w.run_held(str(gone), sha, str(gone), "")
    assert len(starts) == 2 and hashlib.sha256(setup.read_bytes()).hexdigest() == sha and other.exists()
    if os.name != "nt":
        return
    with open(setup, "ab"):                                     # a program that has it open to write to: it can't be held, so it isn't started
        with pytest.raises(OSError):
            w.run_held(str(setup), sha, str(setup), "/d /c exit 7")
    assert len(starts) == 2
    for what, change in changes.items():                        # and once the installer has exited, it is the user's file again
        if what in ("written to", "added to"):
            change()
    os.replace(other, setup)
    os.rename(folder.parent, tmp_path / "away")


def test_the_visual_cpp_runtime_is_started_by_the_same_script_held_to_the_file_whose_signature_was_read(installer_road, env, monkeypatch):
    import hashlib
    from appkata_core import install
    data = b"MZ, vc_redist as Microsoft published it"

    def download(url, dest, *a, **k):
        with open(dest, "wb") as f:
            f.write(data)
        return hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(install, "download", download)
    monkeypatch.setattr(w, "authenticode", lambda path: ("Valid", "Microsoft Corporation"))
    monkeypatch.setattr(w, "msvcrt_installed", lambda: "14.40")
    assert install.install_msvcrt() == "ok"
    (started,) = installer_road["started"]
    v = _elevated_values(started["args"])
    assert started["elevate"] and started["program"].replace("\\", "/").endswith("/powershell.exe")
    assert (v["name"], v["argl"], v["msi"], v["want"]) == ("vc_redist.x64.exe", "/install /quiet /norestart", False, hashlib.sha256(data).hexdigest())
    installer_road["started"].clear()
    installer_road["swap"] = _replaced                           # swapped between the signature check and the start
    with pytest.raises(install.InstallError, match="changed after it was checked"):
        install.install_msvcrt()


# How it slipped past (found answering pass 3's P3-4): every test of an install that fails left a
# file at the download's path that could be removed, so nothing asked what the user is told when it
# can't be. The removal runs as the install's own error is on its way out, and its failure took
# that error's place: "[Errno 21] Is a directory", or Windows' own words for a file another program
# holds, where the install's reason should be. The class is a cleanup step that can fail in an
# install's last lines; the two that remove a download are held here.
#
# What is in the way comes once the installer has exited, when AppKata no longer holds the
# download open: the stand-in put the folder there from inside the start of the installer, which
# is while the file is held (R15.7.5), and Windows lets nobody remove a file that is held. So on
# Windows the test's own removal failed, "[WinError 32] The process cannot access the file because
# it is being used by another process", and the install said that. The test never ran there
# between #780, which made the hold, and its merge.
@pytest.mark.parametrize("in_the_way", ["a folder at its path", "a file that can't be removed"])
def test_a_download_that_cant_be_removed_takes_nothing_from_what_the_install_says(installer_road, env, server, tmp_path, monkeypatch, caplog, in_the_way):
    import hashlib
    import logging
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.install")
    remove = os.remove

    def block(path):
        """After this, the download at `path` can't be removed: as a folder, or as Windows refuses a file that is held."""
        if in_the_way == "a folder at its path":
            remove(path)
            os.mkdir(path)
        else:
            def held(p, *a, **k):
                if p == path:
                    raise PermissionError(13, "held by another program", p)
                remove(p, *a, **k)
            monkeypatch.setattr(os, "remove", held)

    # an installer that fails: the install says why, whatever becomes of the file it ran
    root, base = server
    (root / "setup.exe").write_bytes(b"MZ")
    a = Asset("setup.exe", f"{base}/setup.exe", 2)
    run_held = w.run_held
    monkeypatch.setattr(w, "run_held", lambda file, *args, **how: (run_held(file, *args, **how), block(file))[0])
    installer_road["code"] = 1603
    with pytest.raises(install.InstallError, match="^the installer exited with code 1603$"):
        install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, a, "exe", [a],
                        portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="me"))
    file = os.path.join(install.downloads_dir(), "demo-tool", "setup.exe")
    assert not env.one("SELECT 1 FROM installs") and f"couldn't remove the download {file}: " in caplog.text
    monkeypatch.setattr(os, "remove", remove)
    monkeypatch.setattr(w, "run_held", run_held)

    # the Visual C++ run-time: installed is installed, and a refusal is said as it is
    data = b"MZ, vc_redist as Microsoft published it"
    file = os.path.join(install.downloads_dir(), "vc_redist.x64.exe")

    def download(url, dest, *a, **k):
        if os.path.isdir(dest):
            os.rmdir(dest)
        with open(dest, "wb") as f:
            f.write(data)
        block(dest)
        return hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(install, "download", download)
    monkeypatch.setattr(w, "authenticode", lambda path: ("Valid", "Microsoft Corporation"))
    monkeypatch.setattr(w, "msvcrt_installed", lambda: "14.40")
    monkeypatch.setattr(w, "run_elevated", lambda file, sha256, args="", **how: installer_road["code"])
    for code, said in ((0, "ok"), (w.CHANGED, "the downloaded file changed after it was checked; nothing was installed")):
        installer_road["code"] = code
        caplog.clear()
        if code:
            with pytest.raises(install.InstallError) as e:
                install.install_msvcrt()
            assert str(e.value) == said
        else:
            assert install.install_msvcrt() == said
        assert f"couldn't remove the download {file}: " in caplog.text
        monkeypatch.setattr(os, "remove", remove)


def test_the_administrators_side_starts_only_the_file_that_was_checked_from_a_folder_of_its_own(tmp_path):
    """The script that runs with administrator rights. On any system, what its text must hold to,
    since it runs with nothing to rely on but Windows' own files. On Windows itself (the test VM's
    session has administrator rights, so UAC doesn't ask) it is run: a copy of cmd.exe is the
    installer, which writes down where it runs from and who may change that folder."""
    import hashlib
    import re
    import shutil
    script = w.elevated_script("setup.exe", "ab" * 32, 44, "/S", False, 4321, 708)
    assert not re.search(r"\b[A-Z][a-z]+-[A-Z][A-Za-z]+\b", script)              # no cmdlet: one could come from the user's own modules
    assert "$env:" not in script and "%" not in script                         # nor a folder the user's environment names
    assert "'O:BAG:BAD:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)'" in script          # the folder: Administrators' and SYSTEM's, nothing inherited
    steps = [script.index(step) for step in ("$from = Taken $held", "::CreateDirectory($dir, $only)", "$out.Write($buf, 0, $n)", "ComputeHash($in)",
                                             "if ($got -ne $want)", "[Diagnostics.Process]::Start($start)", "[IO.Directory]::Delete($dir, $true)")]
    assert steps == sorted(steps)                                              # taken over, made, copied, hashed, compared, then started; removed after
    assert script.count("$copy") >= 4 and "$src" not in script and "$start.FileName = $from" not in script       # only the copy is ever started
    if os.name != "nt":
        return
    setup = tmp_path / "setup one.exe"
    shutil.copy(os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "cmd.exe"), setup)
    sha = hashlib.sha256(setup.read_bytes()).hexdigest()
    where, acl = tmp_path / "where.txt", tmp_path / "acl.txt"
    assert w.run_elevated(str(setup), sha, f'/d /c "cd>{where}&icacls .>{acl}"') == 0
    ran_in = where.read_text().strip()
    temp = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "Temp")
    assert os.path.dirname(ran_in).lower() == temp.lower() and os.path.basename(ran_in).startswith("AppKata-")
    assert not os.path.exists(ran_in)                             # the copy's folder is gone when the installer is done
    grants = [line for line in acl.read_text(errors="replace").splitlines() if ":(" in line]
    assert len(grants) == 2 and all("(OI)(CI)(F)" in g for g in grants), grants          # Administrators and SYSTEM, no one else
    assert sorted(g.split(":(")[0].split("\\")[-1] for g in grants) == ["Administrators", "SYSTEM"], grants
    # the file changed after its check (a byte added): not started
    with open(setup, "ab") as f:
        f.write(b"\0")
    again = tmp_path / "again.txt"
    assert w.run_elevated(str(setup), sha, f'/d /c "cd>{again}"') == w.CHANGED and not again.exists()
    assert w.run_elevated(str(tmp_path / "gone.exe"), sha, "") == w.NOT_STARTED
    # an installer's own exit code comes back
    sha = hashlib.sha256(setup.read_bytes()).hexdigest()
    assert w.run_elevated(str(setup), sha, "/d /c exit 3010") == 3010


# How it slipped past (pass 2 of the unit's own review): the test above asks that a copy is made
# before it is hashed, and never how the user's path is opened or how much of it is copied. Round 1
# bounded what root reads on Linux (P1-2: a link, a device or an endless file at the download's
# path) and left the same step on Windows as it was: `[IO.File]::Copy`, which follows a link and
# copies whatever it reaches, whole, into the administrators' folder. The class is one rule kept on
# one system's road and not the other's: R15.7.5 now says for Windows what R16.8.5 says for Linux.
#
# And again (CR1, #768): round 2 had the script open the path itself with a flag that keeps Windows
# from following a link at the file's own name, R15.7.5 said "following no link put at its path",
# and the test asked for that flag. The flag says nothing of the folders above the file, which are
# the user's too, and Linux's road had never opened the path as root at all. The class is the same
# one, a step with administrator rights that opens a path of the user's: the test now holds the
# script to being told no path, for the download and for the log it hands back alike.
def test_the_administrators_side_opens_nothing_by_the_downloads_path_and_copies_no_more_than_was_checked(tmp_path, monkeypatch):
    """On any system, what the script's text must hold to, and what AppKata hands it. On Windows
    itself it is run (the test VM's session has administrator rights): the downloads folder as a
    junction, a link at the download's path, a longer and a shorter file, a pipe, a number that
    is no open file, a folder at the download's path, and a file of more than one read."""
    import hashlib
    import re
    import shutil
    import reqdocs
    said = re.sub(r"\s+", " ", reqdocs.item("R15.7.5"))
    assert ("It opens nothing by the download's path, as R16.8.5 does on Linux: AppKata, which runs as the user, opens the download and checks "
            "it, and the script takes over that open file from AppKata. So no link is followed with administrator rights, at the download's "
            "own name or in a folder above it.") in said
    assert "the script opens nothing by that path either" in said and "#768" not in said
    setup = tmp_path / "downloads" / "setup one.exe"
    setup.parent.mkdir()
    setup.write_bytes(b"MZ" + b"\0" * 70000)
    sha = hashlib.sha256(setup.read_bytes()).hexdigest()
    with monkeypatch.context() as m:
        asked, held = [], []
        m.setattr(w, "handle_of", lambda f: held.append(f) or 700 + 4 * len(held), raising=False)
        m.setattr(w, "shell_execute", lambda program, args="", **how: asked.append((args, [f.closed for f in held])) or 0)
        assert w.run_elevated(str(setup), sha.upper(), "/S", msi=True, log_file=str(tmp_path / "downloads" / "msi.log")) == 0
        v = _elevated_values(asked[0][0])
        script = v["script"]
        assert "src" not in v and "logto" not in v, "the script is told a path of the user's"
        # it is told this process and two numbers: the download, open to read, and a new file for the log, both held open
        # while the script runs and no longer. No path is among its values, and its text opens none of the user's.
        assert (v["owner"], v["held"], v["logh"], v["name"], v["len"]) == (os.getpid(), 704, 708, "setup one.exe", 70002)
        assert [(f.name, f.mode) for f in held] == [(str(setup), "rb"), (str(tmp_path / "downloads" / "msi.log"), "xb")]
        assert asked[0][1] == [False, False] and all(f.closed for f in held)
        assert not any(str(tmp_path) in str(x) for k, x in v.items() if k != "script")
        assert not os.path.exists(tmp_path / "downloads" / "msi.log")          # a log nothing was written into is none
        for opens in ("CreateFileW", "[IO.File]::Copy", "$src", "$logto", "[IO.File]::Open(", "[IO.File]::Create(", "[IO.File]::OpenWrite("):
            assert opens not in script, opens
        assert [m.group(1) for m in re.finditer(r"\[IO\.File(?:Stream)?\]::(?:new|OpenRead)\((\$\w+)", script)] == ["$from", "$copy", "$copy", "$mlog", "$to"]
        # taken over from AppKata's process alone (0x40: to duplicate a handle of it), with the access AppKata's own handle has (2)
        assert "$theirs = $file::new($k::OpenProcess(0x40, $false, $owner), $true)" in script
        assert "if (-not $k::DuplicateHandle($theirs.DangerousGetHandle(), [IntPtr]$h, $mine, [ref]$got, 0, $false, 2)) { throw 'handle' }" in script
        # only a file on a disk, of the length AppKata checked, from its start, and no more of it than that length and one byte
        assert "$len = [long]70002\n" in script
        steps = [script.index(step) for step in ("$code = %d\ntry {" % w.NOT_STARTED, "if ($theirs.IsInvalid) { throw 'process' }", "$from = Taken $held",
                                                 "if ($k::GetFileType($from) -eq 1) {", "if ($in.Length -eq $len) {",
                                                 "[void]$in.Seek(0, [IO.SeekOrigin]::Begin)", "$left = $len + 1", "while ($left -gt 0) {",
                                                 "$in.Read($buf, 0, [int][Math]::Min($left, [long]$buf.Length))", "$left -= $n",
                                                 "[IO.File]::OpenRead($copy)", "if ($got -ne $want) { $code = %d }" % w.CHANGED,
                                                 # the log: into the file it was handed, when that is a file on a disk
                                                 "$to = Taken $logh", "if ($k::GetFileType($to) -eq 1) {", "$in.CopyTo($out)")]
        assert steps == sorted(steps)
        # the length is that of the very bytes whose SHA-256 was checked: a file that already isn't those is
        # refused before Windows is asked, and so is one that can't be read
        with open(setup, "ab") as f:
            f.write(b"\0")
        assert w.run_elevated(str(setup), sha, "/S") == w.CHANGED and w.run_elevated(str(tmp_path / "gone.exe"), sha, "/S") == w.NOT_STARTED
        assert w.run_elevated(str(tmp_path), sha, "/S") == w.NOT_STARTED and len(asked) == 1
        # something at the log's name: no file is made or handed over for it, and the script asks msiexec for no log
        (tmp_path / "downloads" / "msi.log").write_text("theirs")
        assert w.run_elevated(str(setup), hashlib.sha256(setup.read_bytes()).hexdigest(), "", msi=True, log_file=str(tmp_path / "downloads" / "msi.log")) == 0
        assert _elevated_values(asked[1][0])["logh"] == 0 and (tmp_path / "downloads" / "msi.log").read_text() == "theirs"
        assert script.index("if ($msi -and $logh) {") < script.index("$mlog = [IO.Path]::Combine($dir, 'msi.log')") < script.index("if ($mlog) {")
    if os.name != "nt":
        return
    real, ran = tmp_path / "real" / "setup two.exe", tmp_path / "ran.txt"
    real.parent.mkdir()
    shutil.copy(os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "cmd.exe"), real)
    data = real.read_bytes()
    sha, args = hashlib.sha256(data).hexdigest(), f'/d /c "cd>{ran}"'

    def handed(path, length=len(data), owner=os.getpid(), number=None):
        """The script's exit code for a file opened here, as the user, read to its end as AppKata
        reads one it checks, and handed to it; or for `number` in its place."""
        with open(path, "rb") as f:
            f.read()
            return w.run_script_elevated(w.elevated_script("setup.exe", sha, length, args, False, owner, number or w.handle_of(f)))
    # the downloads folder is a junction, and the download's own name a link: AppKata follows both, as the user, to the very
    # bytes that were checked, and the script, which is told no path, starts its own copy of them
    w.make_junction(str(real.parent), str(tmp_path / "junction"))
    assert w.run_elevated(str(tmp_path / "junction" / "setup two.exe"), sha, args) == 0 and ran.exists()
    os.remove(ran)
    os.symlink(real, tmp_path / "setup three.exe")
    assert w.run_elevated(str(tmp_path / "setup three.exe"), sha, args) == 0 and ran.exists()
    os.remove(ran)
    # a longer file, whose first bytes are the checked ones, and a shorter one
    longer, shorter = tmp_path / "setup four.exe", tmp_path / "setup five.exe"
    longer.write_bytes(data + b"\0" * (3 << 20))
    shorter.write_bytes(data[:-1])
    for other in (longer, shorter):
        assert handed(other) == w.CHANGED and not ran.exists()
    # what it is handed is no file on a disk (a pipe): not what was checked. No open file at all, or no such process: nothing to take over
    r, wr = os.pipe()
    import msvcrt
    assert handed(real, number=msvcrt.get_osfhandle(r)) == w.CHANGED and not ran.exists()
    os.close(r), os.close(wr)
    assert handed(real, number=0x7FFFFFF0) == w.NOT_STARTED and handed(real, owner=0x7FFFFFF0) == w.NOT_STARTED and not ran.exists()
    # a folder at the path can't be opened as a file
    assert w.run_elevated(str(tmp_path), sha, args) == w.NOT_STARTED and not ran.exists()
    # the file itself: read from its start, though AppKata's own reading of it stopped at its end
    assert handed(real) == 0 and ran.exists()
    os.remove(ran)
    # and the checked file itself is copied whole and started: one of more than one read (cmd.exe with 3 MB after it)
    assert w.run_elevated(str(longer), hashlib.sha256(longer.read_bytes()).hexdigest(), args) == 0 and ran.exists()


# How it slipped past (pass 3 of the unit's own review, P3-4): round 2 gave R15.7.5's step 2 new
# words for which message a refused download gets, and the tests above ask the code for its message
# and the script for its exit code, each by a text of the test's own. Nothing read the requirement,
# so its "no such file" took in a download that can't be opened at all, which the code answers
# with the other message. The class is a requirement that says which message a failure gets with
# no test asking it: this one takes each message from the requirement's own words.
def _gone(path):
    os.remove(path)


def _gone_while_held(path):
    """Removed from its path while AppKata holds it open. The open file outlives that, where a
    file that is open can be removed. Windows lets nobody remove one that is held so (AppKata's
    open shares it for reading and writing, never for deleting), so there the removal is refused
    and the file stays at its path: the first run on Windows after #780 had this test's own
    `os.remove` fail the install, "[WinError 32] The process cannot access the file because it is
    being used by another process"."""
    if os.name == "nt":
        with pytest.raises(PermissionError):
            os.remove(path)
        assert os.path.isfile(path)
    else:
        os.remove(path)


def _a_folder(path):
    os.remove(path)
    os.mkdir(path)


@pytest.mark.parametrize("swap, case, when", [
    (_gone, "it is gone", "before Windows is asked"), (_a_folder, "a folder is at its path", "before Windows is asked"),
    (_replaced, "", "before Windows is asked"), (_replaced, "", "once the script runs"),
    ("closed", "that the script can't take over from AppKata", "once the script runs"),
    (_gone_while_held, "gone from its path, and still the open file", "once the script runs"),
], ids=["gone", "a folder", "other bytes", "other bytes, once the script runs", "not handed over", "gone, once the script runs"])
def test_a_download_that_cant_be_opened_as_a_file_fails_with_the_message_r15_7_5_gives_it(installer_road, env, server, tmp_path, monkeypatch,
                                                                                         swap, case, when):
    """What R15.7.5's step 2 says of a download that can't be opened as a file, of one the script
    can't take over, and of one whose bytes are others, is what the install fails with: where
    AppKata opens and reads the file before Windows is asked, and where the script that runs with
    administrator rights takes it over (here its stand-in, which answers as the script's text
    does). What becomes of the download's path once AppKata holds the file open changes nothing:
    the script is told no path, and reads the file that was checked (on Windows the path can't
    be emptied in that time: _gone_while_held)."""
    import re
    import reqdocs
    from appkata_core import install
    r4, r15 = (re.sub(r"\s+", " ", reqdocs.item(rid)) for rid in ("R4.4", "R15.7.5"))
    step = r15[r15.index(" 2. "):r15.index(" 3. ")]
    changed = re.search(r"A file that changed after AppKata's check is not installed: \"([^\"]+)\"", r4).group(1)
    assert re.search(r"When they differ, or what it was handed was no such file, it starts nothing, and the install fails with R4\.4's message\.", step)
    unopened = re.search(r"A download that can't be opened as a file \(([^)]+)\), or (that the script can't take over from AppKata), isn't known to "
                         r"have changed: nothing is started, and the install fails with \"([^\"]+)\"", step)
    assert unopened, step
    still = case.startswith("gone from its path")
    assert not case or still or case in re.split(r", or |, ", unopened.group(1)) + [unopened.group(2)]
    said = "" if still else unopened.group(3) if case else changed
    assert {changed, unopened.group(3)} == {_refusal(w.CHANGED), _refusal(w.NOT_STARTED)}
    assert still or said == _refusal(w.NOT_STARTED if case else w.CHANGED)

    root, base = server
    (root / "setup.msi").write_bytes(b"MZ, an installer as its release published it")
    a = Asset("setup.msi", f"{base}/setup.msi", 44)
    if when == "before Windows is asked":
        run_elevated = w.run_elevated
        monkeypatch.setattr(w, "run_elevated", lambda file, *args, **how: (swap(file), run_elevated(file, *args, **how))[1])
    elif swap == "closed":                                      # AppKata no longer holds the file open: nothing to take over
        installer_road["swap"] = lambda path: [f.close() for f in installer_road["handles"].values()]
    else:
        installer_road["swap"] = swap

    def run():
        return install.install(env, {**APP, "installVersion": "1.0"}, a, "msi", [a],
                               portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone"))
    if still:
        assert run()["installer"] == "msi" and env.one("SELECT 1 FROM installs")
    else:
        with pytest.raises(install.InstallError) as e:
            run()
        assert str(e.value) == said and not env.one("SELECT 1 FROM installs")
    assert len(installer_road["started"]) == int(when != "before Windows is asked")
    # the script itself: it leaves with NOT_STARTED unless it gets as far as comparing, and what it can't take over gets no further
    script = w.elevated_script("setup.msi", "ab" * 32, 44, "", True, 4321, 708)
    steps = [script.index(part) for part in ("$code = %d\ntry {" % w.NOT_STARTED, "if ($theirs.IsInvalid) { throw 'process' }",
                                             "::DuplicateHandle($theirs.DangerousGetHandle(),", "{ throw 'handle' }", "$from = Taken $held",
                                             "if ($k::GetFileType($from) -eq 1) {", "if ($got -ne $want) { $code = %d }" % w.CHANGED)]
    assert steps == sorted(steps) and script.count("$code = %d" % w.CHANGED) == 1


def _refusal(code: int) -> str:
    """The message an install fails with for what run_elevated() says of a file it didn't start."""
    from appkata_core import install
    with pytest.raises(install.InstallError) as e:
        install._elevated_refusal(code)
    return str(e.value)


def test_the_program_windows_is_asked_to_elevate_is_in_the_folder_windows_names(tmp_path, monkeypatch):
    """Pass 1 of #732, P1-3 (the walk thru of 2026-11-26, item 5.1): R15.7.5 has AppKata ask Windows to
    elevate Windows PowerShell, and system_powershell() took the folder it is in from `SystemRoot`, a
    value of AppKata's environment and so not Windows' own word. With `SystemRoot` and `windir` naming
    another folder: the program is the one in the system folder Windows itself names
    (GetSystemDirectoryW), and when Windows names none, nothing is asked to be elevated. Windows is a
    stand-in here; the test after this one asks Windows itself."""
    import ctypes
    monkeypatch.setattr(w, "system_folder", SYSTEM_FOLDER)      # the code's own, whatever the stand-in above
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setenv("SystemRoot", str(elsewhere))
    monkeypatch.setenv("windir", str(elsewhere))
    answers = ["D:\\Win\\System32"]

    def GetSystemDirectoryW(buf, size):
        if not answers[0]:
            return 0
        buf.value = answers[0]
        return len(answers[0])
    kernel32 = type("kernel32", (), {"GetSystemDirectoryW": staticmethod(GetSystemDirectoryW)})
    monkeypatch.setattr(ctypes, "windll", type("windll", (), {"kernel32": kernel32}), raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda *a: OSError(31, "no system folder"), raising=False)
    assert w.system_powershell() == "D:\\Win\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    asked = []
    monkeypatch.setattr(w, "shell_execute", lambda program, args="", **how: asked.append((program, how["elevate"])) or 0)
    assert w.run_script_elevated("exit 0") == 0
    assert asked == [("D:\\Win\\System32\\WindowsPowerShell\\v1.0\\powershell.exe", True)]
    answers[0] = ""                                 # Windows names no folder: no program from anywhere else
    with pytest.raises(OSError):
        w.system_powershell()
    with pytest.raises(OSError):
        w.run_script_elevated("exit 0")
    assert len(asked) == 1


@on_windows
def test_on_windows_the_elevated_program_is_windows_own_whatever_the_environment_says(tmp_path, monkeypatch):
    """The same of Windows itself: with `SystemRoot` and `windir` set to a folder of the test's that has
    a powershell.exe of its own, system_powershell() is the one in Windows' system folder, which the
    test reads from the machine's own registry (HKLM), another way than the code's."""
    import winreg
    fake = tmp_path / "System32" / "WindowsPowerShell" / "v1.0"
    fake.mkdir(parents=True)
    (fake / "powershell.exe").write_bytes(b"MZ")
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
        root = winreg.QueryValueEx(k, "SystemRoot")[0]
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setenv("windir", str(tmp_path))
    got = w.system_powershell()
    assert os.path.normcase(got) == os.path.normcase(os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
    assert os.path.isfile(got) and os.path.getsize(got) > 2


# ---------------------------------------------------------------- no script with administrator rights reads the environment (read 5 of #815, L4)
# How it slipped past: 137d3c1 took the all-users Start menu's folder out of the shell's hands, since the shell answers by the
# environment of whoever asks, and held that one script's text to no such call. The class it named is a folder "asked of Windows
# itself" on the trust of the call's name, in a script with administrator rights; the installer's script had the other one,
# `GetFolderPath('Windows')` for the folder its copy is made and run under, and no test read that script for it. So the class
# gets its harness: every script AppKata hands to Windows to run with administrator rights is found by the code's own calls,
# and each one's text is held to no call into the shell for a folder and no read of the environment. Windows' folder is the
# one above its system folder, which Windows itself names (GetSystemDirectoryW; .NET's `[Environment]::SystemDirectory`).
# `DoNotExpandEnvironmentNames` is the one such word a script may hold: it is how the registry is read with nothing filled in.
OF_THE_ENVIRONMENT = r"GetFolderPath|env:|EnvironmentVariable|(?<!DoNot)ExpandEnvironment|GetTempPath|SpecialFolder"


def _elevated_scripts() -> dict:
    """Every script AppKata builds to run with administrator rights, by the function that builds it: found in the code itself,
    as what each call of run_script_elevated() is handed, so a script that is new is read here too or fails here."""
    import ast
    import pathlib
    built = set()
    for file in sorted(pathlib.Path(w.__file__).parent.parent.rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            made = {t.id: n.value for n in ast.walk(fn) if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
            for call in ast.walk(fn):
                if not (isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", "")) == "run_script_elevated"):
                    continue
                handed = call.args[0]
                handed = made.get(handed.id, handed) if isinstance(handed, ast.Name) else handed
                assert isinstance(handed, ast.Call), (file.name, fn.name)       # a script is built by a function, by name, where it is run
                built.add(getattr(handed.func, "id", getattr(handed.func, "attr", "")))
            # and nothing else is started with administrator rights but by that one function, or as a program of its own (an installer)
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and any(k.arg == "elevate" and getattr(k.value, "value", None) is True for k in call.keywords):
                    assert (file.name, fn.name) == ("windows.py", "run_script_elevated"), (file.name, fn.name)
    assert built == {"elevated_script", "all_users_script", "everyone_folder_script"}, built
    return {
        "the installer's, for a .exe": w.elevated_script("setup.exe", "0" * 64, 1, "/S", False, 1, 2),
        "the installer's, for an .msi with a log": w.elevated_script("setup.msi", "0" * 64, 1, "/qn", True, 1, 2, 3),
        "the all-users shortcut's, to make one": w.all_users_script("Tool.lnk", "C:\\Programs\\tool\\tool.exe", "A tool", "C:\\Programs\\tool"),
        "the all-users shortcut's, to delete one": w.all_users_script("Tool.lnk", folder="C:\\Programs\\tool"),
        "the Everyone folder's": w.everyone_folder_script("C:\\Programs", SIDS, [w.ADMINS]),
    }


def test_no_script_with_administrator_rights_asks_the_shell_for_a_folder_or_reads_the_environment():
    """Every script that runs with administrator rights, by its text, in any case (PowerShell reads `$ENV:` as `$env:`): no
    `GetFolderPath`, no `$env:` or `${env:` or `Env:` drive, no `ExpandEnvironment...`, no variable read through .NET, no
    temporary folder of the environment's. And the installer's copy is made under the folder above Windows' system folder."""
    import re
    scripts = _elevated_scripts()
    for which, script in scripts.items():
        found = re.findall(OF_THE_ENVIRONMENT, script, re.I)
        assert found == [], (which, found)
    # the pattern does find each of them, in any case, and leaves the registry's own option alone
    for text in ("[Environment]::GetFolderPath('Windows')", "[environment]::getfolderpath('windows')", "$env:windir", "$ENV:SystemRoot",
                 "${env:windir}", "Env:\\windir", "[Environment]::ExpandEnvironmentVariables($x)", "EXPANDENVIRONMENTSTRINGS",
                 "[Environment]::GetEnvironmentVariable('windir')", "[IO.Path]::GetTempPath()", "[Environment+SpecialFolder]::Windows"):
        assert re.search(OF_THE_ENVIRONMENT, text, re.I), text
    assert not re.search(OF_THE_ENVIRONMENT, "[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames", re.I)
    for which in ("the installer's, for a .exe", "the installer's, for an .msi with a log"):
        assert scripts[which].count("$dir = ") == 1 and ("$dir = [IO.Path]::Combine([IO.Path]::GetDirectoryName([Environment]::SystemDirectory), "
                                                         "'Temp', 'AppKata-' + [Guid]::NewGuid().ToString('N'))") in scripts[which], which


# ---------------------------------------------------------------- the all-users Start menu's shortcut (R15.4.2, R15.5; CR1, #337)
# How it slipped past: every test of the Windows road on another system replaces make_shortcut whole
# (windows_road), and the one test that makes an all-users shortcut for real runs only on Windows,
# for an app named Tool. So nothing asked what Windows is handed, with administrator rights, for a
# name the app's own project chose. The class is text of the project's choosing that reaches a
# command line run with those rights: `everyone_road` keeps every program started on the road of a
# portable app for everyone, and the tests hold each one started elevated, whatever it is for.
def _said(args: str) -> dict:
    """What a script Windows is asked to elevate holds: its values, read back from its own text,
    and its text with those values taken out."""
    import base64
    import re
    script = base64.b64decode(args.split("-EncodedCommand ")[1]).decode("utf-16-le")
    said = {name: base64.b64decode(value).decode("utf-8") for name, value in re.findall(r"\$(\w+) = V '([A-Za-z0-9+/=]*)'", script)}
    return {**said, "script": script, "text": re.sub(r"V '[A-Za-z0-9+/=]*'", "V ''", script)}


def _programs_read(*where: str) -> dict:
    """shortcut_targets()' stand-in: the stand-ins' shortcuts are plain files that hold their
    program's path, read here for a `.lnk` and for every `.lnk` under a folder."""
    out = {}
    for p in where:
        found = [os.path.join(d, f) for d, _, names in os.walk(p) for f in names] if os.path.isdir(p) else [p] if os.path.isfile(p) else []
        for f in found:
            if f.lower().endswith(".lnk"):
                with open(f, encoding="utf-8") as h:
                    out[os.path.normcase(os.path.normpath(f))] = h.read()
    return out


def _through_run(rec: dict) -> str:
    """The path the all-users shortcut of an app for everyone starts its program by (R15.5; CR1,
    #799): through `run`, the junction in the app's folder to the folder the program is in."""
    return os.path.join(rec["target"], "run", os.path.basename(rec["exec"]))


def _programs_of(env: dict) -> str:
    """A stand-in's answer to the PowerShell of shortcut_targets(): the same, handed back as
    that script does, base64 of JSON."""
    import base64
    import json
    return base64.b64encode(json.dumps(_programs_read(*env["AK_WHERE"].split("|"))).encode("utf-8")).decode("ascii")


@pytest.fixture
def everyone_road(winenv, monkeypatch):
    """The road of a portable app for everyone on any OS, with the shortcut functions the code's own.
    Windows' part is a stand-in: `powershell` (the user's own, which makes the user's own .lnk) writes
    a file where it is told to, the folders' permissions are taken as right, and what is started with
    administrator rights is kept in `elevated` and answered with `code` after doing what its
    script's values say: a shortcut of the name it is told made in the all-users Start menu, or
    deleted from it. One that is already at the name is deleted, to be made again or for good,
    only when it is the app's, as the script holds it: it starts a program in the folder the
    script is told, and the folder that one is in is a folder for everyone's apps, which
    `for_everyone` answers: here any folder that is there and no link, and by its owner and
    permissions on the `folders` road below. Any other is left, and the answer is NOT_OURS. The
    script for the Everyone folder (R15.4.3) is answered by `folder_step`, which `folders` below
    fills in. `code` is one exit code for every step, or one for each: {"folder": 5, "shortcut": 0},
    or a list, the answers of the steps to come in turn (it is emptied, and a step after its last is answered 0).
    `waiting` is called while a script's UAC prompt waits, before the script does anything: what
    a program of the user's does meanwhile is a test's to give.

    Each script holds a path it is told to a disk fixed in the computer before anything else
    (`Fixed`; CR1, #800), and so do the stand-ins (`fixed`), by what Windows says of the drive:
    `drives` is that answer by the drive's root, for a test to give ({"C:\\": 4}: a network drive),
    and any other drive is Windows' own answer, off Windows a fixed disk. Off Windows the test's
    folders have no drive: each counts as on `C:\\`, and a path Windows writes is read as it is."""
    from appkata_core import install
    road = {"elevated": [], "started": [], "powershell": [], "code": 0, "folder_step": lambda v: 0, "drives": {}, "waiting": lambda: None,
            "for_everyone": lambda top: os.path.isdir(top) and not os.path.islink(top) and not w.is_junction(top),
            "owner_of": lambda app: ME,           # who owns an app's folder: the asking account, unless a test says another (#810)
            "granted": lambda app: [ME]}          # ...and whom its own entries give full control: that account, as AppKata sets it

    def drive_root(path):
        return DRIVE_ROOT(path) or ("C:\\" if os.name != "nt" and path.startswith("/") and not path.startswith("//") else "")

    def drive_type(root):
        return road["drives"].get(root) or (DRIVE_TYPE(root) if os.name == "nt" else 3)

    def fixed(path):
        return bool(drive_root(path)) and drive_type(drive_root(path)) == 3

    def powershell(script, env=None, timeout=120):
        if "AK_WHERE" in (env or {}):                           # which program a shortcut starts: read, and nothing made
            return _programs_of(env)
        road["powershell"].append({"script": script, "env": dict(env or {})})
        if (env or {}).get("AK_LNK"):
            with open(env["AK_LNK"], "w", encoding="utf-8") as f:
                f.write(env["AK_T"])
        return ""

    def shell_execute(program, args="", elevate=False, wait=True, cwd="", show=1, timeout=3600):
        step = {"program": program, "args": args, "elevate": elevate, "show": show}
        road["started"].append(step)
        if not elevate:
            return 0
        road["elevated"].append(step)
        if "-EncodedCommand " not in args:
            return road["code"]
        v = _said(args)
        road["waiting"]()
        if isinstance(road["code"], list):
            code = road["code"].pop(0) if road["code"] else 0
        else:
            code = road["code"].get("folder" if "folder" in v else "shortcut", 0) if isinstance(road["code"], dict) else road["code"]
        if code:
            return code
        if "folder" in v:
            return road["folder_step"](v) if fixed(v["folder"]) else 1
        assert "dest" not in v, "the script is told a path, and makes or deletes what is there"
        if os.path.basename(v["name"]) != v["name"] or ":" in v["name"] or not v["name"].endswith(".lnk"):
            return 1                                            # a name with a path in it, or no .lnk: refused by the script itself
        if v.get("target") and not fixed(v["target"]):
            return 1                                            # a program on no disk fixed in the computer: no shortcut to it
        dest = os.path.join(w.start_menu("everyone"), v["name"])       # the script asks Windows where that is, as AppKata does
        if os.path.exists(dest):
            with open(dest, encoding="utf-8") as f:
                starts = f.read()
            app = v["in"].rstrip(os.sep)
            if not app or not fixed(app) or not starts.startswith(app + os.sep) or os.path.dirname(os.path.dirname(app)) == os.path.dirname(app):
                return w.NOT_OURS                               # it starts no program in the app's folder, or that is on no fixed disk
            import re
            asker = re.search(r"if \(-not '([^']*)'\) \{ throw 'not the apps' \}", v["script"]).group(1)
            if not asker:
                return w.NOT_OURS                               # or the script is told no account to hold the folder to
            if os.path.lexists(app):                            # (a folder that is gone is nobody's: its shortcut starts nothing)
                if os.path.islink(app) or w.is_junction(app):
                    return w.NOT_OURS                           # or that folder is a link, which is asked before it is opened
                if road["owner_of"](app) not in (asker, w.ADMINS) or asker not in road["granted"](app):
                    return w.NOT_OURS                           # or that folder isn't the asking account's own (#810)
            if not road["for_everyone"](os.path.dirname(app)):
                return w.NOT_OURS                               # or that folder is in no folder for everyone's apps
            os.remove(dest)
        if v.get("target"):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(v["target"])
        return 0

    def make_junction(target, link):
        if os.path.islink(link):
            os.remove(link)
        os.symlink(target, link)

    monkeypatch.setattr(w, "powershell", powershell)
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    monkeypatch.setattr(w, "asker_sid", lambda: ME)
    monkeypatch.setattr(w, "secure_folder", lambda path, root, recorded=False: None)
    # ...and its asking half, which a move calls on its own before the old copy goes: a Programs folder that is right
    monkeypatch.setattr(w, "check_programs_folder", lambda path: None)
    monkeypatch.setattr(w, "processes_in", lambda folder: [])
    monkeypatch.setattr(w, "drive_root", drive_root, raising=False)
    monkeypatch.setattr(w, "drive_type", drive_type, raising=False)
    if os.name != "nt":
        monkeypatch.setattr(install, "OS", "windows")
        monkeypatch.setattr(w, "make_junction", make_junction)
    return road


def _held(step: dict, folder: bool = False) -> dict:
    """A program started with administrator rights for the all-users Start menu, or with `folder`
    for the Everyone folder (R15.4.3), is Windows' own PowerShell by its full path, and its command
    line is the same few words and one base64 text whatever the app or the folder is named: no
    cmd.exe, and no character of a name. Returns what its script holds."""
    import ntpath
    import re
    assert step["elevate"] and step["show"] == 0
    assert step["program"] == w.system_powershell() and ntpath.isabs(step["program"])
    assert ntpath.basename(step["program"]).lower() == "powershell.exe" and "cmd" not in step["program"].lower()
    assert re.fullmatch(r"-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand [A-Za-z0-9+/=]+", step["args"])
    v = _said(step["args"])
    # the script's text is one text: only its base64 values differ
    assert v["text"] == re.sub(r"V '[A-Za-z0-9+/=]*'", "V ''", w.everyone_folder_script("x", []) if folder else w.all_users_script(""))
    assert "cmd" not in v["text"].lower() and "%" not in v["text"] and "$env:" not in v["text"]
    assert not re.search(r"\b[A-Z][a-z]+-[A-Z][A-Za-z]+\b", v["text"])            # no cmdlet: .NET alone, as R15.7.5's script
    return v


CRAFTED = ["Tool&calc&%CMDCMDLINE%", "a^b(c)!d"]              # #337's: cmd.exe expands %...% before it reads a quote


@pytest.mark.parametrize("name, shortcut", list(zip(CRAFTED, ["Tool_calc__CMDCMDLINE_", "a_b_c__d"])))
def test_an_apps_name_is_no_part_of_a_command_line_run_with_administrator_rights(everyone_road, env, server, tmp_path, name, shortcut):
    """A portable app for everyone, with a Start-menu entry, named by its project as cmd.exe would
    read more than a name: the all-users shortcut is added at install and deleted at uninstall by
    a script whose text holds no name, under a name of shortcut_name()'s few characters."""
    import re
    from appkata_core import install
    root, base = server
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone", app_menu=True, command_dir="")
    rec = install.install(env, {**APP, "name": name, "installVersion": "1.0"}, a, "zip", [a], portable=p)
    lnk = os.path.join(w.start_menu("everyone"), shortcut + ".lnk")
    assert rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": _through_run(rec)}]
    with open(lnk, encoding="utf-8") as f:
        assert f.read() == _through_run(rec)
    assert re.fullmatch(r"[A-Za-z0-9 ._-]+\.lnk", os.path.basename(lnk)) and w.shortcut_name(name, "everyone") == shortcut
    install.uninstall(env, APP["url"])
    assert not os.path.exists(lnk) and not os.path.lexists(rec["target"])
    added, removed = everyone_road["elevated"]                 # all that was started with administrator rights
    assert _held(added)["name"] == os.path.basename(lnk) == _held(removed)["name"]
    assert everyone_road["started"] == everyone_road["elevated"]


@pytest.mark.parametrize("name", CRAFTED + ["x' & calc & '", "a\u202eexe.txt", "50%"])
def test_the_elevated_step_adds_and_deletes_only_a_shortcut_named_by_the_few_characters(everyone_road, tmp_path, caplog, name):
    """The two functions themselves. A shortcut under a name that isn't shortcut_name()'s for
    everyone is no shortcut of AppKata's: to add one is refused before anything is made or Windows
    is asked, and to delete one asks Windows nothing and deletes nothing (since #784; the path to
    delete was a value of the script's like any other, whatever the record named)."""
    import logging
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    menu = w.start_menu("everyone")
    os.makedirs(menu)
    lnk = os.path.join(menu, name + ".lnk")
    with open(lnk, "w") as f:
        f.write("a shortcut")
    w.remove_shortcut(lnk, elevate=True)
    assert everyone_road["elevated"] == [] and os.path.exists(lnk)
    assert f"not removing {lnk} with administrator rights: it is no shortcut of AppKata's in the all-users Start menu" in caplog.text
    with pytest.raises(ValueError, match="not a shortcut in the all-users Start menu"):
        w.make_shortcut(lnk, str(tmp_path / "tool.exe"), elevate=True)
    with pytest.raises(ValueError):
        w.make_shortcut(os.path.join(menu, name), str(tmp_path / "tool.exe"), elevate=True)        # no .lnk at all
    assert everyone_road["elevated"] == [] and not everyone_road["powershell"] and os.listdir(menu) == [name + ".lnk"]
    good = os.path.join(menu, w.shortcut_name(name, "everyone") + ".lnk")          # the name AppKata gives it: added, and deleted
    app = tmp_path / "Programs" / "tool"
    app.mkdir(parents=True)
    w.make_shortcut(good, str(app / "tool.exe"), elevate=True, folder=str(app))
    assert os.path.exists(good)
    assert w.remove_shortcut(good, elevate=True, folder=str(app)) == 0
    added, removed = everyone_road["elevated"]
    assert _held(added)["name"] == os.path.basename(good) == _held(removed)["name"] and os.listdir(menu) == [name + ".lnk"]
    assert _held(added)["in"] == str(app) == _held(removed)["in"]
    w.remove_shortcut(good, elevate=True, folder=str(app))       # none there: Windows isn't asked
    assert len(everyone_road["elevated"]) == 2


# How it slipped past (CR1, #784; found reading #337's fix): #337 and #370 asked what the step with
# administrator rights is handed of the app's name and of the user's files, and the test above said
# outright that "a shortcut to delete is whatever path the record names". Nothing asked where that
# path comes from: an install's record, and a folder named by AppKata's environment, both of which
# any program of the user's can write. The class is a value such a program can write that a step
# with administrator rights acts on as a path: the script is told a name, asks Windows for the
# folder, and each place a path could come from is a row here.
@pytest.mark.parametrize("named", ["a file of Windows' own", "a shortcut in another folder", "a shortcut in a folder inside the Start menu",
                                   "a shortcut there that AppKata would not have named so", "the Start menu, as the environment names it"])
def test_an_edited_record_has_nothing_deleted_with_administrator_rights_outside_the_all_users_start_menu(everyone_road, env, server, tmp_path,
                                                                                                        monkeypatch, caplog, named):
    """#784's case: an app for everyone is installed, and a program of the user's writes another
    path into its record as the shortcut to delete with administrator rights (or names another
    `ProgramData` to AppKata). Uninstalling deletes no such file, and asks Windows for nothing."""
    import json
    import logging
    import re
    import reqdocs
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert ("The script is told that file name and no folder to make or delete it in: it asks Windows itself where the all-users Start menu is, "
            "as AppKata does, and refuses a name with a path in it. So it makes or deletes a shortcut in that folder and nowhere else, whatever "
            "an install's record says, and AppKata asks it to delete only a shortcut that is directly in that folder under a name AppKata "
            "gives one.") in said
    root, base = server
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone", app_menu=True, command_dir="")
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a, "zip", [a], portable=p)
    menu = w.start_menu("everyone")
    lnk = os.path.join(menu, "Tool.lnk")
    (added,) = everyone_road["elevated"]
    v = _held(added)
    assert {k: v[k] for k in v if k not in ("script", "text")} == {"name": "Tool.lnk", "target": _through_run(rec), "desc": APP["summary"],
                                                                   "in": rec["target"]}
    assert rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": _through_run(rec)}] and os.path.exists(lnk)
    victim = {"a file of Windows' own": tmp_path / "Windows" / "System32" / "drivers" / "etc" / "hosts",
              "a shortcut in another folder": tmp_path / "Desktop" / "Tool.lnk",
              "a shortcut in a folder inside the Start menu": tmp_path / "programdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Tool.lnk",
              "a shortcut there that AppKata would not have named so": tmp_path / "programdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Tool (2).lnk",
              "the Start menu, as the environment names it": tmp_path / "other" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Tool.lnk"}[named]
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text("not AppKata's")
    if named.endswith("as the environment names it"):
        monkeypatch.setenv("ProgramData", str(tmp_path / "other"))         # read by nothing that makes or deletes a shortcut
        assert w.start_menu("everyone") == menu
    rec["shortcuts"][0]["path"] = str(victim)
    env.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), APP["url"]))
    install.uninstall(env, APP["url"])
    assert victim.read_text() == "not AppKata's" and len(everyone_road["elevated"]) == 1 and env.all("SELECT url FROM installs") == []
    assert f"not removing {victim} with administrator rights: it is no shortcut of AppKata's in the all-users Start menu" in caplog.text
    # and the script, handed such a path as its name by anything else, refuses it before it asks where the Start menu is
    # (run on Windows in test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file)
    script = w.all_users_script(str(victim))
    steps = [script.index(step) for step in (
        "if (($name.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0) -or (-not $name.EndsWith('.lnk', [StringComparison]::Ordinal)) -or "
        "($name.Length -lt 5)) { throw 'no name' }", MENU_STEP, "$dest = [IO.Path]::Combine($menu, $name)",
        "[IO.File]::Delete($dest)")]
    assert steps == sorted(steps) and script.count("$dest = ") == 1 and script.count("V '") == 4 and script.count("::Delete(") == 1


# How it slipped past (what was left of CR1, #784): #784's test named, as the shortcut to delete,
# files outside the all-users Start menu and one in it under a name AppKata gives none. A shortcut
# of another program's that is directly in that folder, under a name AppKata could give, was the
# row it left out, and the step deleted it. The class is #784's own, a value a program of the
# user's can write that a step with administrator rights acts on, with one more value in it: which
# of the shortcuts in that folder the step takes for the app's, and, once the step asks that by the
# app's folder, that folder. Each is edited here in an install's record, and the script is asked
# again around AppKata's own check, with every folder it could be told.
@pytest.mark.parametrize("edited", ["the shortcut's path", "the shortcut's path, and the app's folder to match"])
def test_another_programs_shortcut_in_the_all_users_start_menu_is_neither_deleted_nor_replaced_with_administrator_rights(folders, env, server,
                                                                                                                       tmp_path, caplog, edited):
    """An app for everyone is installed, and a program of the user's writes into its record, as the
    shortcut to delete with administrator rights, another program's own shortcut in the all-users
    Start menu (Firefox.lnk: a name AppKata gives an app called Firefox), then that program's
    folder as the app's too. Uninstalling leaves that shortcut. With the path alone edited,
    AppKata sees that it starts no program of the app's and asks Windows nothing; with the folder
    edited to match, the script is asked, and leaves it: the folder is in no folder for
    everyone's apps."""
    import json
    import logging
    import re
    import reqdocs
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    assert ("A shortcut that is already at the name is another program's unless it is the app's own, and the script asks that itself before it "
            "replaces or deletes one: it is told the app's folder, and leaves a shortcut that starts no program in it. It leaves it too when "
            "that folder isn't in a folder for everyone's apps, by what the script reads of the folder: Administrators or Windows own it, it "
            "has permissions of its own, and Users may make folders in it (R15.4.3, item 1). So no other program's shortcut is replaced or "
            "deleted with administrator rights, whatever the record names as the app's shortcut or its folder."
            ) in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    root, base = server
    programs, theirs = tmp_path / "Programs", tmp_path / "Program Files" / "Mozilla Firefox"
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a, "zip", [a], portable=p)
    menu = w.start_menu("everyone")
    own, firefox = os.path.join(menu, "Tool.lnk"), os.path.join(menu, "Firefox.lnk")
    theirs.mkdir(parents=True)                                  # another program, installed where Windows keeps programs
    (theirs / "firefox.exe").write_text("MZ")
    for folder in (theirs, theirs.parent):
        folders["acl"][str(folder)] = {"owner": w.TRUSTED_INSTALLER, "protected": True, "rules": [
            rule(w.TRUSTED_INSTALLER, FULL), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL), rule(w.USERS, RX)]}
    with open(firefox, "w", encoding="utf-8") as f:
        f.write(str(theirs / "firefox.exe"))
    assert w.all_users_name(firefox) == "Firefox.lnk" and folders["for_everyone"](str(programs)) and not folders["for_everyone"](str(theirs.parent))
    asked = len(folders["elevated"])
    edit = json.loads(json.dumps(rec))
    edit["shortcuts"][0]["path"] = firefox
    if edited.endswith("to match"):
        edit["shortcuts"][0]["target"] = edit["target"] = str(theirs)
    env.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(edit), APP["url"]))
    install.uninstall(env, APP["url"])
    with open(firefox, encoding="utf-8") as f:
        assert f.read() == str(theirs / "firefox.exe")
    assert os.listdir(theirs) == ["firefox.exe"] and env.all("SELECT url FROM installs") == []
    steps = folders["elevated"][asked:]
    if edited.endswith("to match"):
        (step,) = steps                                         # asked, and told that folder: the script itself left it
        v = _held(step)
        assert (v["name"], v["target"], v["in"]) == ("Firefox.lnk", "", str(theirs))
        assert (f"{firefox} wasn't removed: by what the step with administrator rights found, it starts no program of an app for everyone "
                f"in {theirs}") in caplog.text
    else:
        assert steps == []                                      # AppKata's own look at it: Windows isn't asked
        assert f"not removing {firefox}: it starts no program in {rec['target']}, so it is no shortcut AppKata made for that app" in caplog.text
    # the script, around AppKata's own check: whatever folder it is told, it neither deletes that shortcut nor makes one in its place
    mine = programs / "mine"                                    # any account may make a folder in the Everyone folder
    mine.mkdir()
    for told in (rec["target"], str(mine), str(programs), str(theirs), str(theirs.parent), str(tmp_path), os.path.abspath(os.sep), ""):
        for target in ("", str(mine / "evil.exe")):
            assert w.run_script_elevated(w.all_users_script("Firefox.lnk", target, folder=told)) == w.NOT_OURS, told
            with open(firefox, encoding="utf-8") as f:
                assert f.read() == str(theirs / "firefox.exe")
    with pytest.raises(OSError) as left:
        w.make_shortcut(firefox, str(mine / "evil.exe"), elevate=True, folder=str(mine))
    assert str(left.value) == "a shortcut of that name that isn't this app's is in the all-users Start menu; not replacing it"      # as the user reads it
    # and the app's own shortcut, which the edited record no longer names, is deleted when it is asked for by the app's folder
    assert os.path.exists(own) and w.run_script_elevated(w.all_users_script("Tool.lnk", folder=str(theirs))) == w.NOT_OURS
    with open(own, "w", encoding="utf-8") as f:                 # (the uninstall removed the app's folder: a shortcut to a program in one)
        f.write(str(mine / "tool.exe"))
    assert w.remove_shortcut(own, elevate=True, folder=str(mine)) == 0 and not os.path.exists(own)
    # what the script's text does, in its order: which program the shortcut starts is read and compared as text, then the
    # folder it is told is asked whose it is (#810), the folder above it is looked at, and only then is anything deleted
    script = w.all_users_script("Firefox.lnk", folder=str(theirs))
    order = [script.index(step) for step in (
        "if ([IO.File]::Exists($dest)) {", f"$code = {w.NOT_OURS}", "$starts = [string]$shell.CreateShortcut($dest).TargetPath",
        "if ((-not $starts) -or (-not (Fixed $in))) { throw", "$app = [IO.DirectoryInfo]::new([IO.Path]::GetFullPath($in))", "$top = $app.Parent",
        "if ((-not $top) -or (-not $top.Parent)) { throw",
        "if (-not [IO.Path]::GetFullPath($starts).StartsWith($app.FullName.TrimEnd('\\') + '\\', [StringComparison]::OrdinalIgnoreCase)) { throw",
        f"if (-not '{ME}') {{ throw 'not the apps' }}", "if ($app.Exists) {",
        "if (([int]$app.Attributes -band 0x400) -ne 0) { throw 'not the apps' }",
        "$mine = $app.GetAccessControl([Security.AccessControl.AccessControlSections]'Access, Owner')",
        f"if (@('{ME}', '{w.ADMINS}') -notcontains $mine.GetOwner($sid).Value) {{ throw 'not the apps' }}",
        f"if (($r.IdentityReference.Value -eq '{ME}') -and ([int]$r.AccessControlType -eq 0) -and "
        "(([int]$r.FileSystemRights -band 0x1F01FF) -eq 0x1F01FF)) { $own = $true }",
        "if (-not $own) { throw 'not the apps' }",
        "if ((-not $top.Exists) -or (([int]$top.Attributes -band 0x400) -ne 0)) { throw", "$sec = $top.GetAccessControl(",
        f"if (@('{w.ADMINS}', '{w.SYSTEM}', '{w.TRUSTED_INSTALLER}') -notcontains $sec.GetOwner($sid).Value) {{ throw",
        f"if (($r.IdentityReference.Value -eq '{w.USERS}') -and ([int]$r.AccessControlType -eq 0) -and ([int]$r.InheritanceFlags -eq 0) -and "
        "(([int]$r.FileSystemRights -band 4) -ne 0)) { $may = $true }",
        "if ((-not $sec.AreAccessRulesProtected) -or (-not $may)) { throw",
        "$code = 1\n        [IO.File]::SetAttributes($dest, [IO.FileAttributes]::Normal)\n        [IO.File]::Delete($dest)", "if ($target) {", "$code = 0")]
    assert order == sorted(order) and script.count("::Delete(") == 1 and script.count("$in") == 3 and script.count("$app.") == 5


# CR1, #810 (#780's review, P1-3: what was left of #784). The script's test of "the app's own shortcut" was that it
# starts a program in the folder it is told, in a folder for everyone's apps: every app for everyone passes it for
# its own folder, whichever account installed it, and both the shortcut's name and the folder come from a record
# any program of the user's can write. How it slipped past: #784's cases were shortcuts of other programs, and no
# case was another account's app, which is an app for everyone like the asker's own. The class is "one of ours"
# asked where "mine" was meant. So the folder is held to its owner, which a record can't write: the account whose
# AppKata asks. Here Beta is another account's app, and Alpha's record is edited to name Beta's shortcut and folder.
#
# PR #1085's review, P1-9, P1-10, P1-11, P1-14 and P1-15, all of that fix. The owner was compared with the owner of what
# the asking process makes, which differs with and without administrator rights (P1-15) and is the same for every account
# with them (P1-14); it was read by a program started for it (P1-10), from a folder not yet asked whether it is a link
# (P1-9); and with no owner to name, AppKata still showed the prompt of a step that could only leave the shortcut, and the
# uninstall went on (P1-11), which this test asserted. How they slipped past: the fix's test had one asker and one way to
# run it, and took the leftover shortcut for the safe answer. The class is a test of "mine" by something that isn't the
# account: so the folder's own entry for the account is asked, and each case here is an account and how its AppKata runs.
def test_another_accounts_app_for_everyone_keeps_its_shortcut_whatever_an_edited_record_names(everyone_road, env, server, tmp_path, caplog, monkeypatch):
    import json
    import logging
    import re
    import reqdocs
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    root, base = server
    programs = tmp_path / "Programs"
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    rec = install.install(env, {**APP, "name": "Alpha", "installVersion": "1.0"}, a, "zip", [a], portable=p)
    menu = w.start_menu("everyone")
    alpha = os.path.join(menu, "Alpha.lnk")
    assert rec["shortcuts"][0]["path"] == alpha and os.path.exists(alpha)
    beta, theirs = programs / "beta", os.path.join(menu, "Beta.lnk")       # installed for everyone by another account
    beta.mkdir()
    (beta / "beta.exe").write_text("MZ")
    with open(theirs, "w", encoding="utf-8") as f:
        f.write(str(beta / "beta.exe"))
    other = "S-1-5-21-9-9-9-1002"
    everyone_road["owner_of"] = lambda app: other if os.path.samefile(app, beta) else ME
    # the step itself, told Beta's shortcut and Beta's folder: it leaves the shortcut, to delete and to replace
    assert w.remove_shortcut(theirs, elevate=True, folder=str(beta)) == 0 and os.path.exists(theirs)
    assert f"{theirs} wasn't removed: by what the step with administrator rights found" in caplog.text
    with pytest.raises(OSError, match="a shortcut of that name that isn't this app's is in the all-users Start menu; not replacing it"):
        w.make_shortcut(theirs, str(beta / "evil.exe"), elevate=True, folder=str(beta))
    assert open(theirs, encoding="utf-8").read() == str(beta / "beta.exe")
    # PR #1085's review, P1-14: Beta installed from an AppKata run with administrator rights, as this account's runs too.
    # Administrators own both accounts' folders alike, and the folder's own entry still names the account that installed it
    everyone_road["owner_of"] = lambda app: w.ADMINS
    everyone_road["granted"] = lambda app: [other] if os.path.samefile(app, beta) else [ME]
    assert w.remove_shortcut(theirs, elevate=True, folder=str(beta)) == 0 and os.path.exists(theirs)
    # P1-15: ...and this account's own app, installed from an AppKata with administrator rights and asked for from one without
    # (the folder is Administrators', the asker's own things the account's), is still its own: its shortcut goes, and is made again
    start = rec["shortcuts"][0]["target"]
    assert w.remove_shortcut(alpha, elevate=True, folder=rec["target"]) == 0 and not os.path.exists(alpha)
    w.make_shortcut(alpha, start, elevate=True, folder=rec["target"])
    w.make_shortcut(alpha, start, elevate=True, folder=rec["target"])          # (over its own, which the script deletes first)
    assert open(alpha, encoding="utf-8").read() == start
    # a folder this account owns that names it in no entry of its own is not one its AppKata made
    everyone_road["owner_of"], everyone_road["granted"] = (lambda app: ME), (lambda app: [])
    assert w.remove_shortcut(alpha, elevate=True, folder=rec["target"]) == 0 and os.path.exists(alpha)
    everyone_road["owner_of"] = lambda app: other if os.path.samefile(app, beta) else ME
    everyone_road["granted"] = lambda app: [other] if os.path.samefile(app, beta) else [ME]
    # P1-9: the folder is asked whether it is a link before its security is read, which Windows reads where a link leads. The
    # app's own `run` junction passes every test of the text: the app's shortcut starts a program in it
    script = w.all_users_script("Alpha.lnk", folder=rec["target"])
    there, link, read = (script.index(step) for step in (
        "if ($app.Exists) {", "if (([int]$app.Attributes -band 0x400) -ne 0) { throw 'not the apps' }", "$app.GetAccessControl("))
    assert there < link < read and script.count("$app.GetAccessControl(") == 1 and script.count("$app.") == 5, script.count("$app.")
    assert f"if (-not '{ME}') {{ throw 'not the apps' }}" in script[:there]
    run = os.path.join(rec["target"], "run")
    assert (os.path.islink(run) or w.is_junction(run)) and start.startswith(run + os.sep)
    caplog.clear()
    assert w.remove_shortcut(alpha, elevate=True, folder=run) == 0 and os.path.exists(alpha)
    assert f"{alpha} wasn't removed: by what the step with administrator rights found" in caplog.text
    # a shortcut into a folder that is gone starts nothing, and goes as it did before #810: nothing is there to be another's
    gone, dead = programs / "gone", os.path.join(menu, "Gone.lnk")
    with open(dead, "w", encoding="utf-8") as f:
        f.write(str(gone / "gone.exe"))
    assert w.remove_shortcut(dead, elevate=True, folder=str(gone)) == 0 and not os.path.exists(dead)
    # P1-11: an AppKata that can't name its account asks nothing of Windows, since the step could only leave the shortcut: no
    # prompt, an error that says so, and an uninstall that stops with the app installed as it was (R15.5)
    asked = len(everyone_road["elevated"])
    monkeypatch.setattr(w, "asker_sid", lambda: "")
    unnamed = "Windows didn't say which account is asking, so the shortcut was left as it is"
    with pytest.raises(OSError) as e:
        w.remove_shortcut(alpha, elevate=True, folder=rec["target"])
    assert str(e.value) == unnamed == w.NO_ASKER
    with pytest.raises(OSError) as e:
        w.make_shortcut(alpha, start, elevate=True, folder=rec["target"])
    assert str(e.value) == unnamed
    with pytest.raises(install.InstallError) as e:
        install.uninstall(env, APP["url"])
    assert str(e.value) == f"couldn't remove the Start-menu shortcut {alpha}: {unnamed}"
    assert len(everyone_road["elevated"]) == asked, "a UAC prompt for a step that could only leave the shortcut"
    assert open(alpha, encoding="utf-8").read() == start and os.path.isfile(start)
    assert json.loads(env.one("SELECT record FROM installs WHERE url=?", (APP["url"],))["record"])["shortcuts"] == rec["shortcuts"]
    # ...and the script holds it itself, whatever AppKata asked first: told no account, it leaves what is at the name
    assert w.run_script_elevated(w.all_users_script("Alpha.lnk", folder=rec["target"], asker="")) == w.NOT_OURS and os.path.exists(alpha)
    # a shortcut that isn't there yet is nobody's: it is made with no account named
    fresh = os.path.join(menu, "Fresh.lnk")
    w.make_shortcut(fresh, start, elevate=True, folder=rec["target"])
    assert os.path.exists(fresh) and len(everyone_road["elevated"]) == asked + 2
    os.remove(fresh)
    monkeypatch.setattr(w, "asker_sid", lambda: ME)
    # the finding's case, whole: Alpha's record names Beta's shortcut and Beta's folder, and Alpha is uninstalled
    rec["shortcuts"] = [{"path": theirs, "elevated": True, "target": str(beta / "beta.exe")}]
    rec["target"] = str(beta)
    env.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), APP["url"]))
    try:
        install.uninstall(env, APP["url"])
    except (install.InstallError, OSError):
        pass                    # what an uninstall of such a record does as the user is not asked here
    assert os.path.exists(theirs) and open(theirs, encoding="utf-8").read() == str(beta / "beta.exe")
    assert ("Nor is another account's app's: the script also leaves a shortcut when the app's folder isn't the asking account's own, "
            "which is one that gives that account full control by an entry of its own, as AppKata sets on an app's folder when it makes "
            "it, and that the account or Administrators owns. So an app another account installed for everyone is never taken for this "
            "account's, whichever of them ran AppKata with administrator rights. The account is read from AppKata's own token; where "
            "Windows doesn't say it, AppKata asks for no administrator rights and the shortcut stays, with the app installed as it was."
            ) in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    # P1-10: the account is this process's own word. It is read from its token, no program is started for it, and only a
    # SID's own characters go into the script, whatever the reader is made to answer
    def no_program(*args, **how):
        raise AssertionError(f"a program was started to read the account: {args}")
    monkey = {ME: ME, "S-1-5-32-544": "S-1-5-32-544", ME + "\r\n": "", "'; Remove-Item C:\\ -Recurse #": "", "": "", "S-1-": "", "Everyone": ""}
    monkeypatch.setattr(w, "asker_sid", ASKER_SID)
    monkeypatch.setattr(w, "IS_WINDOWS", True)
    for starter in ("powershell", "run_hidden", "shell_execute", "run_script_elevated"):
        monkeypatch.setattr(w, starter, no_program)
    for answer, read in monkey.items():
        monkeypatch.setattr(w, "token_user", lambda answer=answer: answer, raising=False)
        assert ASKER_SID() == read, answer
        assert f"if (-not '{read}') {{ throw 'not the apps' }}" in w.all_users_script("Alpha.lnk", folder=str(beta), asker=answer), answer

    def fails():
        raise OSError(5, "Access is denied")
    monkeypatch.setattr(w, "token_user", fails, raising=False)
    assert ASKER_SID() == "" and "couldn't read which account AppKata runs as" in caplog.text


# CR1, #811 (#780's review, P1-4). The shortcut's place was made from the app's name as it is at each update, and
# the recorded place counted only when the new name gives it: a renamed app's update made the all-users shortcut
# again and deleted the old one, two prompts, for a program with the same file name. How it slipped past: #799's
# three causes of a shortcut made again were all in the program's path, and no test changed the app's name between
# two versions. The class is a place AppKata recorded, worked out anew from something that can change.
def test_a_renamed_app_for_everyone_keeps_its_shortcut_at_an_update_and_asks_for_nothing(everyone_road, env, server, tmp_path):
    import re
    import reqdocs
    from appkata_core import install
    root, base = server
    a1, a2 = (Asset(_plain_zip(root, v), f"{base}/tool-{v}-win-x64.zip") for v in ("1.0", "2.0"))
    p = install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone", app_menu=True, command_dir="")
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    menu = w.start_menu("everyone")
    old, new = os.path.join(menu, "Tool.lnk"), os.path.join(menu, "Tool Pro.lnk")
    assert rec["shortcuts"] == [{"path": old, "elevated": True, "target": _through_run(rec)}]
    asked = len(everyone_road["elevated"])
    rec = install.install(env, {**APP, "name": "Tool Pro", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)     # the project renamed it
    assert len(everyone_road["elevated"]) == asked, [_said(s["args"]).get("name") for s in everyone_road["elevated"][asked:]]
    assert rec["shortcuts"] == [{"path": old, "elevated": True, "target": _through_run(rec)}] and os.path.exists(old) and not os.path.exists(new)
    # a shortcut at the recorded place that is no longer the app's own is not kept: the new name's place is used
    with open(old, "w", encoding="utf-8") as f:
        f.write(str(tmp_path / "elsewhere" / "other.exe"))
    assert install._shortcut_path({**rec, "shortcuts": [{"path": old, "elevated": True, "target": "x"}]}, "Tool Pro", "tool", "everyone",
                                  rec["target"], _through_run(rec)) == new
    with open(old, "w", encoding="utf-8") as f:
        f.write(_through_run(rec))
    # installed again, it has the new name
    install.uninstall(env, APP["url"])
    assert not os.path.exists(old)
    rec = install.install(env, {**APP, "name": "Tool Pro", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert [x["path"] for x in rec["shortcuts"]] == [new] and os.path.exists(new)
    install.uninstall(env, APP["url"])
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert ("An app its project renames keeps the all-users shortcut it has, under the name it was installed by, while that shortcut is "
            "the app's own: its update makes none under the new name and deletes none, so it asks for nothing. The shortcut takes the "
            "new name when the app is installed again.") in said


def test_a_renamed_app_for_just_me_has_its_shortcut_follow_the_name(windows_road, env, server, tmp_path):
    # (#811's other half: in the user's own Start menu nothing asks, so the shortcut is the app's name as it is now)
    from appkata_core import install
    root, base = server
    a1, a2 = (Asset(_plain_zip(root, v), f"{base}/tool-{v}-win-x64.zip") for v in ("1.0", "2.0"))
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, stable_name=True, command_dir="")
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    (old,) = [x["path"] for x in rec["shortcuts"]]
    rec = install.install(env, {**APP, "name": "Tool Pro", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    (new,) = [x["path"] for x in rec["shortcuts"]]
    assert os.path.basename(old) == "Tool.lnk" and os.path.basename(new) == "Tool Pro.lnk" and os.path.exists(new) and not os.path.exists(old)
    install.uninstall(env, APP["url"])


# How it slipped past (the first run on Windows after #780): #784's test of this gave Windows a stand-in off Windows
# (a SHGetFolderPathW that answers whatever `ProgramData` names) and on Windows asked the real one in a process that had asked
# before, whose first answer the shell keeps. Asked first with another `ProgramData`, as the test alone does, it failed:
# "OSError: [Errno -2147024893] Windows names no all-users Start menu". And the script, started with that environment, made the
# shortcut in the environment's folder and said it had, or failed where that folder wasn't there. The class is "asked of
# Windows itself" taken on trust of the call's name: what a call into Windows reads is asked on Windows, with every value it
# could read from the environment set to another (ProgramData, ALLUSERSPROFILE, SystemDrive), of AppKata and of the script.
def test_the_all_users_start_menu_is_where_windows_says_it_is(tmp_path, monkeypatch):
    """all_users_programs() reads the computer's own registration of the all-users Programs
    folder, and fills in `ProgramData` and `SystemDrive` from the registry and from Windows'
    system folder, whatever the environment names; with no such registration there is no folder
    from anywhere else. On Windows itself, in a session with administrator rights (the script is
    run): the answer is compared with the folder Windows keeps beside the registration, read
    another way than the code's, with the environment naming other folders that are there, and
    the script makes its shortcut in that folder and in none of the environment's. Then the
    registry is a stand-in, on any system."""
    import re
    import reqdocs
    assert ("Neither reads anything of it from the environment, which is whatever started AppKata, or the user's own settings, said "
            "(`ProgramData`, `SystemDrive`)") in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    monkeypatch.setattr(w, "all_users_programs", ALL_USERS_PROGRAMS)
    elsewhere, drive = tmp_path / "elsewhere", tmp_path / "drive"
    for top in (elsewhere, drive / "ProgramData"):
        (top / "Microsoft" / "Windows" / "Start Menu" / "Programs").mkdir(parents=True)
    for name, value in (("ProgramData", elsewhere), ("ALLUSERSPROFILE", elsewhere), ("SystemDrive", drive)):
        monkeypatch.setenv(name, str(value))
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            kept = winreg.QueryValueEx(k, "Common Programs")[0]
        assert os.path.normcase(w.all_users_programs()) == os.path.normcase(kept) == os.path.normcase(w.start_menu("everyone"))
        assert str(tmp_path) not in w.all_users_programs() and os.path.isdir(kept)
        assert str(tmp_path) not in w.registered(w.SHELL_FOLDERS, "Common Programs") + w.registered(w.PROFILE_LIST, "ProgramData")
        name = f"AppKata test {os.getpid()} menu.lnk"
        ping = os.path.join(w.system_folder(), "PING.EXE")
        try:
            assert w.run_script_elevated(w.all_users_script(name, ping)) == 0
            assert os.path.isfile(os.path.join(kept, name))
            assert [files for top in (elsewhere, drive) for _, _, files in os.walk(top) if files] == []
        finally:
            if os.path.exists(os.path.join(kept, name)):
                os.remove(os.path.join(kept, name))
    values = {(w.PROFILE_LIST, "ProgramData"): "%SystemDrive%\\ProgramData",
              (w.SHELL_FOLDERS, "Common Programs"): "%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs"}
    asked = []

    def registered(key, value):
        asked.append((key, value))
        if values.get((key, value)) is None:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return values[(key, value)]
    monkeypatch.setattr(w, "registered", registered)
    monkeypatch.setattr(w, "system_folder", lambda: "D:\\Windows\\system32")
    monkeypatch.setattr(w, "drive_type", lambda root: {"D:\\": w.DRIVE_FIXED, "E:\\": w.DRIVE_FIXED, "N:\\": 4}[root])
    assert w.all_users_programs() == w.start_menu("everyone") == "D:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"
    assert asked == [(w.PROFILE_LIST, "ProgramData"), (w.SHELL_FOLDERS, "Common Programs")] * 2
    assert w.filled("%programdata%\\Start Menu", "ProgramData", "D:\\Data") == "D:\\Data\\Start Menu" == w.filled("D:\\Data\\Start Menu", "ProgramData", "E:")
    assert w.filled("%ProgramData%\\%ProgramData%", "ProgramData", "D:\\Data") == "D:\\Data\\%ProgramData%"       # once: what is left is refused
    assert w.filled("C:\\İ\\%ProgramData%\\x", "ProgramData", "D:") == "C:\\İ\\D:\\x"                    # a letter that lowers to two moves nothing
    assert w.filled("%ProgramData%", "ProgramData", "D:\\1\\g<0>") == "D:\\1\\g<0>"                          # the value is taken as it is
    assert w.filled("%\u017fystemDrive%\\x", "SystemDrive", "D:") == "%\u017fystemDrive%\\x"                  # ASCII letters only ("ſ" isn't "s"): left, and refused
    for registration, menu in (("%PROGRAMDATA%\\Microsoft\\Windows\\Start Menu\\Programs", "D:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"),
                               ("E:\\All Users\\Start Menu\\Programs", "E:\\All Users\\Start Menu\\Programs")):
        values[(w.SHELL_FOLDERS, "Common Programs")] = registration
        assert w.start_menu("everyone") == menu
    # no folder: a name Windows' registration doesn't have (which only the environment could fill in), no registration, one that
    # is no text, a folder on a server or on a drive that isn't fixed in the computer, a path that isn't whole
    for registration in ("%ALLUSERSPROFILE%\\Microsoft\\Windows\\Start Menu\\Programs", "%ProgramData%\\%USERNAME%\\Programs", "%ProgramData%\\%ProgramData%",
                         None, "", "\\\\server\\share\\Start Menu\\Programs", "N:\\Start Menu\\Programs", "Start Menu\\Programs"):
        values[(w.SHELL_FOLDERS, "Common Programs")] = registration
        with pytest.raises(OSError, match="Windows names no all-users Start menu"):
            w.start_menu("everyone")
    values[(w.SHELL_FOLDERS, "Common Programs")] = "%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs"
    for data in ("%ALLUSERSPROFILE%", None, ""):
        values[(w.PROFILE_LIST, "ProgramData")] = data
        with pytest.raises(OSError, match="Windows names no all-users Start menu"):
            w.start_menu("everyone")
    assert w.start_menu("me").endswith(os.path.join("Microsoft", "Windows", "Start Menu", "Programs"))     # the user's own is as it was
    # the script reads it the same way, and nothing of the environment: no call into the shell for a folder, no variable
    script = w.all_users_script("Tool.lnk", "C:\\Programs\\tool\\tool.exe", "A tool", "C:\\Programs\\tool")
    assert script.count(MENU_STEP) == 1 and script.count("$menu = ") == 1
    assert "if ((-not $menu) -or ($menu.IndexOf([char]37) -ge 0) -or (-not (Fixed $menu))) { throw 'no menu' }" in script[script.index(MENU_STEP):]
    # a name in a registration is between two percent signs, which the script's text has none of (_held): it makes them (37)
    assert "$name = [string]::Concat([char]37, $name, [char]37)\n    $at = $text.IndexOf($name, [StringComparison]::OrdinalIgnoreCase)" in script
    assert "[string]$k.GetValue($value, '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)" in script
    assert "::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64).OpenSubKey($key)" in script
    assert not re.search(r"GetFolderPath|\$env:|EnvironmentVariable|ExpandEnvironment(Variables|Strings)|CurrentUser", script)


def test_the_all_users_shortcut_is_named_by_the_apps_letters_digits_and_a_few_more():
    """R15.5's rule for the all-users Start menu, and that the user's own menu keeps the name."""
    import re
    import reqdocs
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert "keeps the name's letters, digits and spaces, `.`, `-` and `_`, with `_` for each other character (\"Notepad++\" is \"Notepad__\" there)" in said
    for name, everyone in [("Notepad++", "Notepad__"), ("Demo Tool 2.0_x-y", "Demo Tool 2.0_x-y"), ("C# (beta) & co!", "C_ _beta_ _ co_"),
                           ("日本語アプリ", "日本語アプリ"), ("Приложение 2", "Приложение 2"), ("हिन्दी", "हिन्दी"), ("Cafe\u0301", "Cafe\u0301"),
                           ("a\u202eexe.txt", "a_exe.txt"), ("a\u00a0b\tc", "a_b_c"), ('a<b>:c"d|e?f*', "a_b__c_d_e_f_"), ("50%", "50_"),
                           ("con", "_con"), ("NUL.txt", "_NUL.txt"), ("app.", "app_"), ("app ", "app_"), ("", "_"), ("..", "_"), ("/\\", "__")]:
        assert w.shortcut_name(name, "everyone") == everyone, name
        assert w.shortcut_name(everyone, "everyone") == everyone             # and a name it gives is one it keeps
        assert w.shortcut_name(name, "me") == w.shortcut_name(name) == w.safe_name(name)


# How it slipped past (CR1, #359): nothing made an all-users shortcut off Windows (above), and on
# Windows the test looks at the Start menu, never at the folder the shortcut was built in. The
# class is what a step leaves behind when it ends, however it ends: asked here of every ending.
# (Since #370 the shortcut is made by the step with administrator rights, and no folder is made.)
@pytest.mark.parametrize("ending", ["done", "failed", "declined"])
def test_an_all_users_shortcut_leaves_nothing_in_the_temporary_folder(everyone_road, tmp_path, monkeypatch, ending):
    import tempfile
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    lnk, target = os.path.join(w.start_menu("everyone"), "Tool.lnk"), str(tmp_path / "Programs" / "tool" / "current" / "tool.exe")
    everyone_road["code"] = {"failed": 1, "declined": 1223}.get(ending, 0)
    if ending == "done":
        w.make_shortcut(lnk, target, elevate=True, description="A tool")
        with open(lnk, encoding="utf-8") as f:
            assert f.read() == target
    else:           # a declined prompt is no failure: it is Declined, which is no OSError (R15.2; CR1, #347)
        with pytest.raises(w.Declined if ending == "declined" else OSError) as e:
            w.make_shortcut(lnk, target, elevate=True, description="A tool")
        assert not os.path.exists(lnk) and (ending == "declined" or e.value.errno == 1)
    assert os.listdir(temp) == []


# How it slipped past (CR1, #370): as #337's, nothing asked what the step with administrator rights
# is handed. It was a .lnk in the user's temp folder, which any program of the user's can replace
# while the UAC prompt waits, and the step copied whatever was there to every account's Start menu.
# The class is a file the user's programs can change that a step with administrator rights takes on
# trust (R15.7.5's, for an installer): here the step is handed no file at all.
def test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file(everyone_road, tmp_path, monkeypatch):
    """On any system: what make_shortcut hands the step, and what the script's text does with it.
    On Windows itself (the test VM's session has administrator rights, so UAC doesn't ask) the
    script is run, and the shortcut it made is read back."""
    import json
    import re
    import tempfile
    import reqdocs
    assert ("The script makes the shortcut itself, from the program's path and the description: it is handed no file from a folder the user's "
            "other programs can change.") in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    app = tmp_path / "Programs" / "demo-tool"                   # the app's own folder, in a folder for everyone's apps
    app.mkdir(parents=True)
    program = str(app / "tool.exe")
    lnk, about = os.path.join(w.start_menu("everyone"), "Demo Tool.lnk"), "It's a “tool” & more: 100% $(x) `y` " + "z" * 300
    seen = []

    def shell_execute(program, args="", **how):
        seen.append(sorted(os.listdir(temp)))                    # what is in the temp folder as Windows is asked
        return stand_in(program, args, **how)
    stand_in = w.shell_execute
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    w.make_shortcut(lnk, program, elevate=True, description=about, folder=str(app))
    (made,) = everyone_road["elevated"]
    v = _held(made)
    assert {k: v[k] for k in v if k not in ("script", "text")} == {"name": "Demo Tool.lnk", "target": program, "desc": about[:250], "in": str(app)}
    assert seen == [[]] and os.listdir(temp) == [] and not everyone_road["powershell"]      # no file made for it, by anything of the user's
    script = v["script"]
    assert "::Copy(" not in script and "::Move(" not in script and "$src" not in script
    steps = [script.index(step) for step in (MENU_STEP, "$dest = [IO.Path]::Combine($menu, $name)",
                                             "[Activator]::CreateInstance([Type]::GetTypeFromProgID('WScript.Shell', $true))",
                                             "if ([IO.File]::Exists($dest)) {", "[IO.File]::Delete($dest)",
                                             "[void][IO.Directory]::CreateDirectory($menu)",
                                             "$s = $shell.CreateShortcut($dest)", "$s.TargetPath = $target",
                                             "$s.WorkingDirectory = [IO.Path]::GetDirectoryName($target)", "$s.IconLocation = $target + ',0'",
                                             "$s.Description = $desc", "$s.Save()", "$code = 0")]
    assert steps == sorted(steps)
    # to delete, it is told the shortcut's name and the app's folder, by which it tells the app's own, and nothing else
    assert w.remove_shortcut(lnk, elevate=True, folder=str(app)) == 0
    v = _held(everyone_road["elevated"][1])
    assert {k: v[k] for k in v if k not in ("script", "text")} == {"name": "Demo Tool.lnk", "target": "", "desc": "", "in": str(app)}
    assert not os.path.exists(lnk)
    if os.name != "nt":
        return
    monkeypatch.setattr(w, "shell_execute", SHELL_EXECUTE)       # Windows itself, from here: its own all-users Start menu (#784),
    monkeypatch.setattr(w, "powershell", POWERSHELL)            # under a name of this test's own, removed whatever happens
    monkeypatch.setattr(w, "asker_sid", ASKER_SID)          # (the stand-in road names a made-up account)
    monkeypatch.setattr(w, "all_users_programs", ALL_USERS_PROGRAMS)
    import shutil
    menu = w.start_menu("everyone")
    lnk, other, third, fourth = (os.path.join(menu, f"AppKata test {os.getpid()}{n}.lnk") for n in ("", " other", " third", " fourth"))
    read = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AK_LNK); @{t=$s.TargetPath; w=$s.WorkingDirectory; d=$s.Description;"
            " a=$s.Arguments; i=$s.IconLocation} | ConvertTo-Json -Compress")

    def same(a, b):                                             # Windows may hand a path back in its long form
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    ping = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "PING.EXE")
    everyone, plain = str(tmp_path / "Everyone"), str(tmp_path / "plain" / "tool")
    try:
        assert str(tmp_path) not in menu and not any(os.path.exists(x) for x in (lnk, other, third, fourth))
        me = _the_users_own(tmp_path)
        w.make_everyone_folder(everyone, w.user_sids(*w.read_acl(str(tmp_path))))       # a folder for everyone's apps, as its own script makes one (R15.4.3),
        app = os.path.join(everyone, "demo-tool")               # and an app's folder in it, with its program
        os.mkdir(app)
        w.protect(app, me)                                      # (as secure_folder does for the folder it makes: its entry for the account)
        program = shutil.copy(ping, os.path.join(app, "tool.exe"))
        for description in ("It's a tool & more: 100% $(x) `y` " + "z" * 300, ""):      # the second time over the first one's shortcut,
            w.make_shortcut(lnk, program, elevate=True, description=description, folder=app)     # which is the app's own: replaced
            d = json.loads(w.powershell(read, {"AK_LNK": lnk}))
            assert same(d["t"], program) and same(d["w"], app) and d["a"] == ""
            assert d["d"] == description[:250] and d["i"].endswith(",0") and same(d["i"][:-2], program)
        # a name with a path in it, handed to the script by anything: nothing is made there, and nothing deleted
        mine = tmp_path / "mine.lnk"
        mine.write_text("mine")
        for name in (str(mine), "..\\" + os.path.basename(lnk), os.path.splitdrive(menu)[0] + os.path.basename(lnk), os.path.basename(lnk)[:-4]):
            assert w.run_script_elevated(w.all_users_script(name, folder=app)) == 1, name
            assert w.run_script_elevated(w.all_users_script(name, program, folder=app)) == 1, name
        assert mine.read_text() == "mine" and os.path.exists(lnk) and not os.path.exists(os.path.join(os.path.dirname(menu), os.path.basename(lnk)))
        # Another program's shortcut in that Start menu, under a name AppKata could give one (what was left of #784): made
        # here by the script, to Windows' own ping. Whatever the script is told is the app's folder, it neither deletes that
        # shortcut nor makes another in its place. And one that starts a program in a folder that is in no folder for
        # everyone's apps (a plain folder of this test's, which inherits its permissions) is no app's either.
        os.makedirs(plain)
        elsewhere = shutil.copy(ping, os.path.join(plain, "tool.exe"))
        assert w.run_script_elevated(w.all_users_script(os.path.basename(other), ping)) == 0
        assert w.run_script_elevated(w.all_users_script(os.path.basename(third), elsewhere)) == 0
        for name, starts, told in ((other, ping, [app, everyone, os.path.dirname(ping), os.path.dirname(os.path.dirname(ping)),
                                                  os.path.splitdrive(ping)[0] + os.sep, plain, ""]),
                                   (third, elsewhere, [plain, os.path.dirname(plain), app, ""])):
            for folder in told:
                assert w.run_script_elevated(w.all_users_script(os.path.basename(name), folder=folder)) == w.NOT_OURS, (name, folder)
                assert w.run_script_elevated(w.all_users_script(os.path.basename(name), program, folder=folder)) == w.NOT_OURS, (name, folder)
            assert same(json.loads(w.powershell(read, {"AK_LNK": name}))["t"], starts)
        assert w.remove_shortcut(other, elevate=True, folder=app) == 0 and os.path.exists(other)       # and AppKata doesn't ask for it
        with pytest.raises(OSError, match="a shortcut of that name that isn't this app's is in the all-users Start menu; not replacing it"):
            w.make_shortcut(other, program, elevate=True, folder=app)
        # CR1, #810: the app's own shortcut, once its folder is another account's (here Windows' own, SYSTEM): left, to
        # delete and to replace, and the app's again when the folder is this account's
        import subprocess
        asker = w.asker_sid()
        assert asker == me == w.token_user() and asker != w.SYSTEM
        with monkeypatch.context() as none:                     # read from this process's own token: no program is started for it (P1-10)
            for starter in ("powershell", "run_hidden", "shell_execute"):
                none.setattr(w, starter, lambda *args, **how: pytest.fail(f"a program was started to read the account: {args}"))
            assert w.asker_sid() == asker
        owner = w.read_acl(app)[0]["owner"]
        assert owner in (asker, w.ADMINS)

        def icacls(*args):
            done = subprocess.run(["icacls", app, *args], capture_output=True, text=True)
            assert done.returncode == 0, (args, done.stdout, done.stderr)

        def left():
            assert w.run_script_elevated(w.all_users_script(os.path.basename(lnk), folder=app)) == w.NOT_OURS
            assert w.remove_shortcut(lnk, elevate=True, folder=app) == 0 and os.path.exists(lnk)
            with pytest.raises(OSError, match="a shortcut of that name that isn't this app's is in the all-users Start menu; not replacing it"):
                w.make_shortcut(lnk, program, elevate=True, folder=app)
        via = os.path.join(everyone, "by-a-link")
        try:
            icacls("/setowner", "*" + w.SYSTEM)
            left()
            # PR #1085's review, P1-15: as an AppKata run with administrator rights makes it, and as one run without does. Each
            # is this account's, whichever of the two asks: the shortcut is the app's, and is replaced
            for whose in (w.ADMINS, asker):
                icacls("/setowner", "*" + whose)
                w.make_shortcut(lnk, program, elevate=True, folder=app)
            # P1-14: ...but not once the folder's own entry for the account is gone, whoever owns it (Administrators own what
            # every account's AppKata with administrator rights makes)
            for whose in (w.ADMINS, asker):
                icacls("/setowner", "*" + whose)
                icacls("/remove:g", "*" + asker)
                left()
                icacls("/grant", f"*{asker}:(OI)(CI)F")
            # P1-9: the app's folder by a junction to it, as the app's own `run` is one: a shortcut that starts its program
            # through the junction is left, since the folder the script is told is a link, whatever is where it leads
            w.make_junction(app, via)
            assert w.run_script_elevated(w.all_users_script(os.path.basename(fourth), os.path.join(via, "tool.exe"))) == 0
            assert same(json.loads(w.powershell(read, {"AK_LNK": fourth}))["t"], os.path.join(via, "tool.exe"))
            assert w.run_script_elevated(w.all_users_script(os.path.basename(fourth), folder=via)) == w.NOT_OURS and os.path.exists(fourth)
            # P1-11: told no account, the script leaves the app's own shortcut too
            assert w.run_script_elevated(w.all_users_script(os.path.basename(lnk), folder=app, asker="")) == w.NOT_OURS and os.path.exists(lnk)
        finally:
            if os.path.lexists(via):
                os.rmdir(via)
            icacls("/setowner", "*" + owner)
            icacls("/grant", f"*{asker}:(OI)(CI)F")
        assert w.remove_shortcut(lnk, elevate=True, folder=app) == 0
        assert not os.path.exists(lnk) and os.path.exists(other) and os.path.exists(third)
    finally:
        for old in (lnk, other, third, fourth):
            if os.path.exists(old):
                os.remove(old)


# How it slipped past (CR1, #347): no test can answer a UAC prompt (#59), and the stand-ins that
# answer for one were asked only what make_shortcut raises: the test above held a declined prompt to
# an OSError with errno 1223, the fault itself, and nothing asked what an install or an uninstall
# does with that answer, or with the one remove_shortcut dropped. The class is the answer of a step
# with administrator rights that its caller doesn't read, or reads as something else: each answer
# (declined, failed) of the all-users shortcut's step is asked here of every action that takes it
# (a first install, an update, a move to Just me, an uninstall), and each must leave the app as it was.
@pytest.mark.parametrize("answer", [1223, 5], ids=["declined", "failed"])
def test_the_all_users_shortcuts_prompt_declined_cancels_and_its_step_failing_is_an_error_with_the_app_as_it_was(everyone_road, env, server, tmp_path,
                                                                                                                 answer):
    """R15.2: "Declining the prompt cancels the action." For Everyone the Start-menu shortcut is
    added and deleted with administrator rights (R15.5). A declined prompt is install.Cancelled
    ("cancelled"), a step that failed an InstallError that says what couldn't be done, and either
    way nothing is left of what the action had begun: a first install leaves no folder and no
    record, and an update, a move and an uninstall leave the folder, the junction, the shortcut
    and the record as they were."""
    import re
    import reqdocs
    from appkata_core import install
    from test_install_review import _changed, _left
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert "Declining the prompt at install cancels the install, and what it had placed is removed." in said
    assert ("At uninstall the shortcut is deleted before anything else, so declining that prompt, or a shortcut Windows wouldn't delete, leaves "
            "the app installed as it was.") in said
    root, base = server
    programs, mine = tmp_path / "Programs", tmp_path / "apps"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, stable_name=False, command_dir="")
    app = {**APP, "name": "Tool"}
    lnk = os.path.join(w.start_menu("everyone"), "Tool.lnk")

    def refused(action, why):
        asked, before = len(everyone_road["elevated"]), _left(tmp_path, env)
        everyone_road["code"] = {"shortcut": answer}
        with pytest.raises(install.InstallError) as e:
            action()
        everyone_road["code"] = 0
        assert isinstance(e.value, install.Cancelled) is (answer == 1223), e.value
        assert str(e.value) == ("cancelled" if answer == 1223 else why)
        assert _changed(before, _left(tmp_path, env)) == {}
        steps = everyone_road["elevated"][asked:]
        assert len(steps) == 1 and _held(steps[0])["name"] == "Tool.lnk"       # Windows was asked once, and nothing after its answer
        return steps[0]

    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    added = "couldn't add the Start-menu shortcut: [Errno 5] couldn't add the shortcut to the all-users Start menu"
    refused(lambda: install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p), added)
    assert not os.path.lexists(programs / "tool") and not os.path.exists(lnk) and env.all("SELECT url FROM installs") == []
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    with open(lnk, encoding="utf-8") as f:
        assert f.read() == _through_run(rec) and rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": _through_run(rec)}]
    # its update, to a version whose program has another file name: the one thing left that makes the all-users shortcut
    # again at an update (CR1, #799: it was every update of this app, whose versions each have a path of their own)
    a2 = Asset(_plain_zip(root, "2.0", "tool2.exe"), f"{base}/tool-2.0-win-x64.zip")
    refused(lambda: install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p), added)
    assert env.one("SELECT version FROM installs")["version"] == "1.0" and not os.path.lexists(programs / "tool" / "2.0")
    # moved to Just me (R15.4.1): the new copy is in place when the old one's shortcut is to go, and is taken back
    removed = f"couldn't remove the Start-menu shortcut {lnk} with administrator rights"
    me = install.Portable(folder=str(mine), scope="me", app_menu=True, stable_name=False, command_dir="")
    step = refused(lambda: install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=me), removed)
    assert _held(step)["target"] == "" and not os.path.lexists(mine / "tool") and not os.path.exists(os.path.join(w.start_menu("me"), "Tool.lnk"))
    step = refused(lambda: install.uninstall(env, APP["url"]), removed)
    assert _held(step)["target"] == "" and os.path.isfile(rec["exec"]) and os.path.exists(lnk)
    assert install.uninstall(env, APP["url"]) == []             # and with the prompt answered, it is uninstalled whole
    assert not os.path.lexists(programs / "tool") and not os.path.exists(lnk) and env.all("SELECT url FROM installs") == []


# ---------------------------------------------------------------- a prompt declined at an update that had made a shortcut (R15.2, R15.5; #780's review, P1-5)
# How it slipped past (found by a scratch run, in #780's review): the test above answers every step
# of an action alike (`code` was one number, or one for each kind of step), and each of its actions
# has one prompt. So no action was stopped between two steps with administrator rights, and
# nothing asked what the take-back does, and asks, once the user has said no. The class is an
# action of more than one such step, cancelled part of the way: what its earlier steps made has
# to be in the record that is taken back, and the take-back is the stored record's own, under
# nothing of the cancelled action's. `code` takes the answers in turn now, and the one action
# found with two prompts (an update under a new name of the app, #811) is stopped at each.
#
# Since #811's fix a renamed app keeps its shortcut, and no action of AppKata's has two such steps. The take-back
# is still held to an action that would, here and in the test below: the shortcut's place is made to follow the
# app's name as it did (_place_follows_the_name), which gives the same two steps.
def _place_follows_the_name(monkeypatch):
    from appkata_core import install
    real = install._shortcut_path

    def by_name(rec, *more):        # the record's shortcuts as no all-users ones, which is all #811's rule keeps
        return real({**rec, "shortcuts": [{**x, "elevated": False} for x in rec.get("shortcuts", [])]}, *more)
    monkeypatch.setattr(install, "_shortcut_path", by_name)


@pytest.mark.parametrize("answers, asked, left", [
    # the prompt to make the shortcut under the new name, declined: nothing was made, and nothing more is asked
    ([1223], ["make Tool Pro.lnk"], ["Tool.lnk"]),
    # made, then the prompt to delete the old one declined: Windows is asked once more, to delete the one the update made
    ([0, 1223], ["make Tool Pro.lnk", "delete Tool.lnk", "delete Tool Pro.lnk"], ["Tool.lnk"]),
    # ... and that prompt declined too: the take-back's own answer is dropped, which is #812's, and it asks nothing after it
    ([0, 1223, 1223], ["make Tool Pro.lnk", "delete Tool.lnk", "delete Tool Pro.lnk"], ["Tool Pro.lnk", "Tool.lnk"]),
])
def test_a_prompt_declined_at_an_update_leaves_the_shortcut_the_app_had_and_asks_only_to_delete_one_the_update_made(everyone_road, env, server, tmp_path,
                                                                                                                 answers, asked, left, monkeypatch):
    """An app for everyone is updated to a version under another name of the app, the program's
    file name the same: one prompt for the shortcut of the new name, one to delete the old one.
    Each is declined in turn. The update is cancelled, the app is the version it was with the
    shortcut its record names, which the user declined to have deleted, and after a "no" Windows
    is asked for administrator rights only to delete the shortcut the update had made."""
    import json
    _place_follows_the_name(monkeypatch)
    import re
    import reqdocs
    from appkata_core import install
    assert ("Declining a prompt at an update cancels the update, and the app keeps the shortcut its record names: AppKata then asks for "
            "administrator rights only to delete a shortcut the cancelled update had made.") in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert "Declining the prompt cancels the action." in re.sub(r"\s+", " ", reqdocs.item("R15.2"))
    root, base = server
    programs, menu = tmp_path / "Programs", w.start_menu("everyone")
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    a1, a2 = (Asset(_plain_zip(root, v), f"{base}/tool-{v}-win-x64.zip") for v in ("1.0", "2.0"))
    rec = install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    lnk = os.path.join(menu, "Tool.lnk")
    had = [{"path": lnk, "elevated": True, "target": _through_run(rec)}]
    assert rec["shortcuts"] == had and os.listdir(menu) == ["Tool.lnk"]
    before = len(everyone_road["elevated"])
    everyone_road["code"] = list(answers)
    with pytest.raises(install.Cancelled):
        install.install(env, {**APP, "name": "Tool Pro", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    steps = [_held(step) for step in everyone_road["elevated"][before:]]
    assert [("make " if v["target"] else "delete ") + v["name"] for v in steps] == asked and everyone_road["code"] == []
    assert everyone_road["started"] == everyone_road["elevated"]
    row = env.one("SELECT name, version, record FROM installs")
    stored = json.loads(row["record"])
    assert (row["name"], row["version"]) == ("Tool", "1.0") and stored["shortcuts"] == had and stored["current"] == rec["current"]
    assert _named_as_stored(env) == ("Tool", "1.0", ["Tool.lnk"])
    assert sorted(os.listdir(menu)) == left and not os.path.lexists(programs / "tool" / "2.0")
    with open(lnk, encoding="utf-8") as f:                      # the shortcut the app had: there, and starting the version that is installed
        assert f.read() == _through_run(rec) and "1.0" in os.path.realpath(_through_run(rec))
    # with every prompt answered the same update goes through: the shortcut of the new name is the app's, and the old one is gone
    everyone_road["code"] = 0
    rec = install.install(env, {**APP, "name": "Tool Pro", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert os.listdir(menu) == ["Tool Pro.lnk"] and [x["path"] for x in rec["shortcuts"]] == [os.path.join(menu, "Tool Pro.lnk")]
    assert _named_as_stored(env) == ("Tool Pro", "2.0", ["Tool Pro.lnk"])
    assert install.uninstall(env, APP["url"]) == [] and os.listdir(menu) == []


# How it slipped past (#780's last check, K1-1; found by a scratch run): P1-5's fix takes the name in
# an install's row for the name its stored record's shortcut was placed under, and the test above
# stores its records by an install alone, which writes the two together. switch_to activates a kept
# version under the name the app has now, and stored the record without the name. The class is a
# row whose columns are written apart, by one writer of several: `_named_as_stored` holds the pair
# to one another after each action that stores a record of an app for everyone here (an install,
# an update under a new name, a switch, a switch and an update that were cancelled), in this test
# and in the one above.
def _named_as_stored(env) -> tuple:
    """An install's row, whose name is the name its record's all-users shortcut was placed under: the name, the version and the
    record's shortcuts by their file names."""
    import json
    row = env.one("SELECT name, version, record FROM installs")
    shortcuts = [os.path.basename(x["path"]) for x in json.loads(row["record"])["shortcuts"]]
    assert shortcuts == [w.shortcut_name(row["name"], "everyone") + ".lnk"], (row["name"], shortcuts)
    return row["name"], row["version"], shortcuts


@pytest.mark.parametrize("answers", [[1223], [1223, 0, 1223]])
def test_a_switch_to_a_kept_version_stores_the_apps_new_name_so_a_cancelled_update_after_it_is_taken_back_without_a_prompt(everyone_road, env, server,
                                                                                                                         tmp_path, answers, monkeypatch):
    """K1-1's case: the project renames its app, and the user switches to a kept version, which
    gives the app the shortcut of its new name. An update to a version whose program has another
    file name then asks to make the shortcut again (R15.5), and that prompt is declined. The
    update is cancelled, the app keeps the shortcut its record names, and Windows is asked for
    nothing more: no shortcut of the old name is made, and the recorded one isn't deleted."""
    import json
    _place_follows_the_name(monkeypatch)
    import re
    import reqdocs
    from appkata_core import install
    assert ("Declining a prompt at an update cancels the update, and the app keeps the shortcut its record names: AppKata then asks for "
            "administrator rights only to delete a shortcut the cancelled update had made.") in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    root, base = server
    programs, menu = tmp_path / "Programs", w.start_menu("everyone")
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    a1, a2 = (Asset(_plain_zip(root, v), f"{base}/tool-{v}-win-x64.zip") for v in ("1.0", "2.0"))
    a3 = Asset(_plain_zip(root, "3.0", "tool3.exe"), f"{base}/tool-3.0-win-x64.zip")
    install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    install.install(env, {**APP, "name": "Tool", "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert _named_as_stored(env) == ("Tool", "2.0", ["Tool.lnk"]) and os.listdir(menu) == ["Tool.lnk"]

    def asked(action, cancelled=False):
        """What Windows was asked to do with administrator rights for one action, in order."""
        before = len(everyone_road["elevated"])
        if cancelled:
            with pytest.raises(install.Cancelled):
                action()
        else:
            action()
        return [("make " if v["target"] else "delete ") + v["name"] for v in map(_held, everyone_road["elevated"][before:])]
    renamed = {**APP, "name": "Tool Pro"}
    # a switch whose prompt is declined changes nothing: the row's name with the rest
    everyone_road["code"] = [1223]
    assert asked(lambda: install.switch_to(env, renamed, "1.0", p), cancelled=True) == ["make Tool Pro.lnk"]
    assert _named_as_stored(env) == ("Tool", "2.0", ["Tool.lnk"]) and os.listdir(menu) == ["Tool.lnk"]
    # the switch: the kept version is the app's, under its new name, in the menu, in the record and in the row
    everyone_road["code"] = 0
    asked(lambda: install.switch_to(env, renamed, "1.0", p))
    assert _named_as_stored(env) == ("Tool Pro", "1.0", ["Tool Pro.lnk"]) and os.listdir(menu) == ["Tool Pro.lnk"]
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    lnk = stored["shortcuts"][0]["path"]
    with open(lnk, encoding="utf-8") as f:
        starts = f.read()
    # the update, its one prompt declined: nothing else is asked, and the answers a take-back would have used up are still there
    everyone_road["code"] = list(answers)
    assert asked(lambda: install.install(env, {**renamed, "installVersion": "3.0"}, a3, "zip", [a3], portable=p), cancelled=True) == ["make Tool Pro.lnk"]
    assert everyone_road["code"] == answers[1:] and everyone_road["started"] == everyone_road["elevated"]
    assert _named_as_stored(env) == ("Tool Pro", "1.0", ["Tool Pro.lnk"]) and os.listdir(menu) == ["Tool Pro.lnk"]
    assert json.loads(env.one("SELECT record FROM installs")["record"]) == stored and not os.path.lexists(programs / "tool" / "3.0")
    with open(lnk, encoding="utf-8") as f:                      # the shortcut the app had: as it was, starting the version that is installed
        assert f.read() == starts == _through_run(stored) and "1.0" in os.path.realpath(starts)
    # with the prompt answered the same update goes through, and the uninstall leaves no shortcut of either name
    everyone_road["code"] = 0
    assert asked(lambda: install.install(env, {**renamed, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)) == ["make Tool Pro.lnk"]
    assert _named_as_stored(env) == ("Tool Pro", "3.0", ["Tool Pro.lnk"]) and os.listdir(menu) == ["Tool Pro.lnk"]
    assert install.uninstall(env, APP["url"]) == [] and os.listdir(menu) == []


# How it slipped past (CR1, #320): every test of Windows' road installs one app, into a Start menu
# that is empty. A command link is checked for AppKata's first line before it is replaced (R15.6),
# and has its test; the shortcut was checked for nothing, and nothing put one in its way. The class
# is a place AppKata writes that is named by the app's name, while an install is kept by its id:
# here two apps of one name are installed side by side, nothing either one's record names is the
# other's, and each action on one (an update, an uninstall) leaves all of the other's in place.
@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_two_apps_of_one_name_have_a_shortcut_each_and_one_that_isnt_the_apps_own_is_neither_replaced_nor_removed(everyone_road, env, server, tmp_path,
                                                                                                                  monkeypatch, caplog, scope):
    import logging
    import re
    import reqdocs
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert ("A shortcut is an app's own when it starts a program in that app's folder. When a shortcut of the app's name is already there and "
            "isn't the app's own (another app of the same name has it, or the user made it), this app's is named `<Name> (<app>)`, with its "
            "folder's name (R4.3.1): `Notes (notes-2)`, which in the all-users Start menu is `Notes _notes-2_`, by the rule below. It keeps "
            "that name, also once the other shortcut is gone. AppKata replaces and removes only an app's own shortcut: uninstalling one of "
            "two apps of a name leaves the other's, and a shortcut that was put in the place of the app's is left where it is.") in said
    monkeypatch.setattr(w, "add_to_user_path", lambda folder: None)
    monkeypatch.setattr(w, "remove_from_user_path", lambda folder: None)
    root, base = server
    # without the stable name each version's program has its own path, so an update makes the shortcut again
    p = install.Portable(folder=str(tmp_path / "apps"), folder_everyone=str(tmp_path / "Programs"), scope=scope, app_menu=True, stable_name=False,
                         command_dir=str(tmp_path / "bin"))
    first, second = ({**APP, "name": "Notes", "url": f"https://example.org/{who}/notes", "repo": f"{who}/notes"} for who in ("first", "second"))
    menu, second_name = w.start_menu(scope), "Notes (notes-2)" if scope == "me" else "Notes _notes-2_"
    plain = os.path.join(menu, "Notes.lnk")

    def put(app, version, program="tool.exe"):
        a = Asset(_plain_zip(root, version, program), f"{base}/tool-{version}-win-x64.zip")
        return install.install(env, {**app, "installVersion": version}, a, "zip", [a], portable=p)

    def starts(lnk):
        with open(lnk, encoding="utf-8") as f:
            return f.read()

    def through(rec):                                           # the path its shortcut starts the program by
        return rec["exec"] if scope == "me" else _through_run(rec)

    def names(rec):
        return {rec["target"], *rec["links"], *rec["shims"], *(x["path"] for x in rec["shortcuts"])}
    one = put(first, "1.0")
    two = put(second, "1.0")
    own = os.path.join(menu, second_name + ".lnk")
    assert (one["id"], two["id"]) == ("notes", "notes-2") and names(one) & names(two) == set()
    assert one["shortcuts"] == [{"path": plain, "elevated": scope == "everyone", "target": through(one)}] and starts(plain) == through(one)
    assert two["shortcuts"] == [{"path": own, "elevated": scope == "everyone", "target": through(two)}] and starts(own) == through(two)
    two = put(second, "2.0")                                     # an update keeps the second app's own, under the name it has
    assert [x["path"] for x in two["shortcuts"]] == [own] and starts(own) == through(two) != starts(plain) == through(one)
    one = put(first, "2.0")
    assert [x["path"] for x in one["shortcuts"]] == [plain] and starts(plain) == through(one) and starts(own) == through(two)
    assert install.uninstall(env, first["url"]) == []            # uninstalling one leaves all of the other's
    assert not os.path.exists(plain) and not os.path.lexists(one["target"]) and all(os.path.lexists(x) for x in names(two))
    two = put(second, "3.0")                                     # and the other keeps its name, with the plain one free
    assert [x["path"] for x in two["shortcuts"]] == [own] and starts(own) == through(two) and not os.path.exists(plain)
    # a shortcut of the user's own at the app's name: an app installed now is named beside it, and it is left as it is
    theirs = str(tmp_path / "my notes.exe")
    with open(plain, "w", encoding="utf-8") as f:
        f.write(theirs)
    one = put(first, "1.0")
    beside = os.path.join(menu, ("Notes (notes)" if scope == "me" else "Notes _notes_") + ".lnk")
    assert one["id"] == "notes" and [x["path"] for x in one["shortcuts"]] == [beside] and starts(beside) == through(one) and starts(plain) == theirs
    # a shortcut put in the place of the app's since: an uninstall leaves it, and so does an update, which writes at the other name
    with open(own, "w", encoding="utf-8") as f:
        f.write(theirs)
    asked = len(everyone_road["elevated"])
    assert install.uninstall(env, second["url"]) == []
    assert starts(own) == theirs and not os.path.lexists(two["target"]) and len(everyone_road["elevated"]) == asked     # and Windows isn't asked
    assert f"not removing {own}: it starts no program in {two['target']}, so it is no shortcut AppKata made for that app" in caplog.text
    with open(beside, "w", encoding="utf-8") as f:
        f.write(theirs)
    # both names taken, at an update that has a shortcut to make (its program has another name: for everyone, the one
    # update that makes the shortcut again; #799): nothing is replaced, and nothing placed is left
    with pytest.raises(install.InstallError) as e:
        put(first, "2.0", "notes.exe")
    assert str(e.value) == f"couldn't add the Start-menu shortcut: {plain} and {beside} are there and aren't this app's; not replacing them"
    assert starts(plain) == starts(beside) == theirs and not os.path.lexists(os.path.join(one["target"], "2.0"))
    os.remove(plain)
    one = put(first, "2.0", "notes.exe")                         # with the plain name free again, the app's goes there
    assert [x["path"] for x in one["shortcuts"]] == [plain] and starts(plain) == through(one) and starts(beside) == theirs
    assert install.uninstall(env, first["url"]) == []
    assert sorted(os.listdir(menu)) == sorted(os.path.basename(x) for x in (beside, own)) and starts(own) == starts(beside) == theirs
    assert env.all("SELECT url FROM installs") == []


def test_remove_shortcut_hands_back_the_answer_of_the_step_with_administrator_rights(everyone_road, tmp_path):
    """0 when nothing is left to remove (none there, the user's own removed, the all-users one
    deleted, or one that isn't AppKata's left alone); else the step's own answer, 1223 for a
    declined prompt, with the shortcut still there."""
    menu, app = w.start_menu("everyone"), tmp_path / "Programs" / "tool"
    os.makedirs(menu)
    app.mkdir(parents=True)
    lnk, own, other = os.path.join(menu, "Tool.lnk"), tmp_path / "Tool.lnk", os.path.join(menu, "Tool (2).lnk")
    for path in (lnk, own, other):
        with open(path, "w") as f:
            f.write(str(app / "tool.exe"))
    assert w.remove_shortcut(str(tmp_path / "none.lnk")) == 0 == w.remove_shortcut(os.path.join(menu, "None.lnk"), elevate=True, folder=str(app))
    assert w.remove_shortcut(str(own), folder=str(app)) == 0 and not own.exists()
    assert w.remove_shortcut(other, elevate=True, folder=str(app)) == 0 and os.path.exists(other) and everyone_road["elevated"] == []
    for answer in (1223, 1):
        everyone_road["code"] = answer
        assert w.remove_shortcut(lnk, elevate=True, folder=str(app)) == answer and os.path.exists(lnk)
    everyone_road["code"] = 0
    assert w.remove_shortcut(lnk, elevate=True, folder=str(app)) == 0 and not os.path.exists(lnk) and len(everyone_road["elevated"]) == 3


def test_a_start_menu_shortcut_whose_program_is_gone_is_no_install(winenv, tmp_path, monkeypatch, caplog):
    """R15.12, and #347's third part: the shortcut of an app for everyone that outlived the app
    showed it as installed outside AppKata to every account, and AppKata then refused to install
    it. On any system the shortcuts are the stand-ins' plain files; on Windows they are real ones,
    made and read by Windows' own PowerShell."""
    import logging
    import re
    import reqdocs
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    assert ("Start-menu shortcuts, the user's and all users'. A shortcut whose program is no longer on the disk isn't counted."
            in re.sub(r"\s+", " ", reqdocs.item("R15.12")))
    mine, everyones, programs = w.start_menu("me"), w.start_menu("everyone"), tmp_path / "programs"
    programs.mkdir()

    def powershell(script, env=None, timeout=120):
        if "AK_WHERE" in (env or {}):
            return _programs_of(env)
        raise OSError(1, "no such command here")                # the Store's apps
    if os.name != "nt":
        monkeypatch.setattr(w, "powershell", powershell)
        monkeypatch.setattr(w, "uninstall_entries", lambda: {})

    def shortcut(menu, name, program=None):
        path = os.path.join(menu, name + ".lnk")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if program is None:
            program = str(programs / (re.sub(r"\W", "", name) + ".exe"))
            with open(program, "wb") as f:
                f.write(b"MZ")
        if os.name == "nt":
            w.make_shortcut(path, program)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(program)
        return path, program
    live, kept = shortcut(mine, "AppKata Test Live")
    dead, gone = shortcut(mine, os.path.join("A Suite", "AppKata Test Dead"))
    theirs, gone_too = shortcut(everyones, "AppKata Test Everyone's")
    def same(a, b):                                             # Windows may hand a path back in its long form
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    one = w.shortcut_targets(live)
    assert list(one) == [os.path.normcase(live)] and same(one[os.path.normcase(live)], kept)
    read = w.shortcut_targets(mine, everyones, str(tmp_path / "no such folder"))
    assert sorted(read) == sorted(os.path.normcase(x) for x in (live, dead, theirs))
    assert all(same(read[os.path.normcase(x)], y) for x, y in ((live, kept), (dead, gone), (theirs, gone_too)))
    names = {"appkatatestlive": live, "appkatatestdead": dead, "appkatatesteveryones": theirs}
    found = w.inventory()
    assert {k: found[k] for k in names} == {k: (path, "") for k, path in names.items()}       # each program is there: each is counted
    os.remove(gone)
    os.remove(gone_too)
    found = w.inventory()
    assert found["appkatatestlive"] == (live, "") and "appkatatestdead" not in found and "appkatatesteveryones" not in found
    assert all(os.path.exists(x) for x in (live, dead, theirs))              # nothing is deleted for it: the shortcuts stay
    if os.name != "nt":
        # a shortcut that names no file, and one whose program is on a server, which isn't asked after: counted as before
        shortcut(mine, "AppKata Test Store App", "")
        shortcut(mine, "AppKata Test On A Server", "\\\\server\\share\\tool.exe")
        found = w.inventory()
        assert "appkatateststoreapp" in found and "appkatatestonaserver" in found and "appkatatestdead" not in found

    def unread(*where):
        raise OSError(1, "PowerShell failed")
    monkeypatch.setattr(w, "shortcut_targets", unread)          # and when the shortcuts can't be read, every one counts, as it did
    found = w.inventory()
    assert "appkatatestdead" in found and "appkatatesteveryones" in found and "appkatatestlive" in found
    assert "the Start menus' shortcuts are all counted, their programs unread: [Errno 1] PowerShell failed" in caplog.text


# How it slipped past (CR1, #741; found by reading, beside #327): the tests of the script that runs
# with administrator rights ask which file it starts and never what that file is told to write.
# msiexec was told, with those rights, to write its log in the downloads folder, at a path any
# program of the user's can put something at first. The class is a path of the user's that a
# program with administrator rights writes at: the arguments handed over name none, the log is
# written in the administrators' folder, and its copy is made only where nothing is.
@pytest.mark.parametrize("there", ["nothing", "an earlier run's log", "a folder"])
def test_an_msi_for_everyone_logs_in_the_administrators_folder_and_its_log_is_handed_back(installer_road, env, server, tmp_path, monkeypatch, caplog,
                                                                                         there):
    import logging
    import re
    import reqdocs
    from appkata_core import install
    caplog.set_level(logging.WARNING, logger="appkata.install")
    root, base = server
    (root / "setup.msi").write_bytes(b"MZ, an installer as its release published it")
    a = Asset("setup.msi", f"{base}/setup.msi", 44)
    folder = os.path.join(install.downloads_dir(), "demo-tool")
    log = os.path.join(folder, "msi.log")
    os.makedirs(folder)
    if there == "an earlier run's log":
        with open(log, "w", encoding="utf-16") as f:
            f.write("MSI (c): an earlier run\n")
    elif there == "a folder":
        os.mkdir(log)
    installer_road.update(code=1603, log="MSI (c): this run\n" * 50 + "MainEngineThread is returning 1603\n")
    with pytest.raises(install.InstallError, match="^the installer exited with code 1603$"):
        install.install(env, {**APP, "installVersion": "1.0"}, a, "msi", [a],
                        portable=install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone"))
    (started,) = installer_road["started"]
    v = _elevated_values(started["args"])
    held = installer_road["handles"]
    assert held[v["held"]].name == os.path.join(folder, "setup.msi") and v["argl"] == "/qn /norestart ALLUSERS=1"
    if there == "a folder":                                     # nothing is replaced: the install says what it has to, without the log
        assert v["logh"] == 0 and len(held) == 1               # and no file was made or handed over for one
        assert "msiexec log (end)" not in caplog.text and f"couldn't remove an earlier msiexec log {log}: " in caplog.text and os.path.isdir(log)
    else:
        assert (held[v["logh"]].name, held[v["logh"]].mode) == (log, "xb")       # a new file, made by AppKata as the user (#768)
        assert "msiexec log (end):\n" in caplog.text and "MainEngineThread is returning 1603" in caplog.text
        assert caplog.text.count("this run") == 39 and "an earlier run" not in caplog.text

    # the script: msiexec's log is in the folder only administrators can change, and after the installer is
    # done it is copied into the file the script was handed for it, which it opens by no path (#768)
    script = w.elevated_script("setup.msi", "ab" * 32, 44, "/qn /norestart ALLUSERS=1", True, 4321, 708, 712)
    steps = [script.index(step) for step in ("::CreateDirectory($dir, $only)", "if ($msi -and $logh) {", "$mlog = [IO.Path]::Combine($dir, 'msi.log')",
                                             "$argl = '/l*v \"' + $mlog + '\" ' + $argl", "$start.Arguments = '/i \"' + $copy + '\" ' + $argl",
                                             "[Diagnostics.Process]::Start($start)", "$code = $p.ExitCode", "if ($mlog) {", "[IO.File]::OpenRead($mlog)",
                                             "$to = Taken $logh", "if ($k::GetFileType($to) -eq 1) {",
                                             "$out = [IO.FileStream]::new($to, [IO.FileAccess]::Write)", "$in.CopyTo($out)",
                                             "[IO.Directory]::Delete($dir, $true)")]
    assert steps == sorted(steps)
    said = re.sub(r"\s+", " ", reqdocs.item("R15.7.5"))
    assert ("An `.msi` writes its log in that folder, never at a path the user's other programs can change. Afterward the script copies the log "
            "into a file beside the download that AppKata made for it, as the user and only as a new file, and holds open: the script opens "
            "nothing by that path either. Where something is at the log's name already, a link among them, there is no log") in said
    assert script.count("$logh") == 3 and "$logto" not in script and "$src" not in script and "msi.log" not in script.replace("$dir, 'msi.log'", "")
    assert _elevated_values("-EncodedCommand " + _encoded(script))["logh"] == 712
    assert _elevated_values("-EncodedCommand " + _encoded(w.elevated_script("setup.exe", "ab" * 32, 44, "/S", False, 4321, 708)))["logh"] == 0
    if os.name != "nt":
        return
    # Windows itself (the test VM's session has administrator rights): msiexec, for a file that is no package
    import hashlib
    monkeypatch.setattr(w, "shell_execute", SHELL_EXECUTE)
    monkeypatch.setattr(w, "handle_of", HANDLE_OF)
    setup, mine, theirs = tmp_path / "no package.msi", tmp_path / "mine" / "msi.log", tmp_path / "theirs.txt"
    setup.write_bytes(b"not a package")
    mine.parent.mkdir()
    sha = hashlib.sha256(setup.read_bytes()).hexdigest()

    def run():
        return w.run_elevated(str(setup), sha, w.msi_arguments("everyone"), msi=True, log_file=str(mine))
    code = run()
    assert w.exit_meaning(code) == "failed" and code not in (w.CHANGED, w.NOT_STARTED, 1)
    assert "Verbose logging started" in mine.read_text(encoding="utf-16", errors="replace")
    theirs.write_text("theirs")                                 # a link at the log's name isn't followed, a file there isn't replaced
    os.remove(mine)
    os.symlink(theirs, mine)
    assert run() == code and theirs.read_text() == "theirs" and os.path.islink(mine)
    os.remove(mine)
    mine.write_text("mine")
    assert run() == code and mine.read_text() == "mine"


def _encoded(script: str) -> str:
    import base64
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


# ---------------------------------------------------------------- the protected folders (R15.4.3; CR1, #338)
# How it slipped past: nothing ran secure_folder() off Windows (the roads above put a stand-in in its
# place), and the one test on Windows gave it folders AppKata had just made. So nothing asked what
# is at the folder's path when it is someone else's doing: a junction, whose owner and permissions
# Windows reads and sets at the folder it leads to, or a folder that was simply there first. The
# class is a path in a folder other accounts may make things in, taken for the folder AppKata
# means: `folders` runs the code's own secure_folder() on any system over real folders and links,
# with only Windows' reading and setting of permissions stood in for, and keeps which folders
# those were asked of.
SECURE_FOLDER = w.secure_folder
CHECK_PROGRAMS_FOLDER = w.check_programs_folder


def _as_protected(root: bool, me: str = ME) -> dict:
    """A folder's owner and permissions as R15.4.3's items 1 and 2 have them, as read_acl() returns them: the Everyone
    folder as the script with administrator rights leaves it, Administrators', and an app's as protect() leaves it, `me`'s."""
    if root:
        return {"owner": w.ADMINS, "protected": True, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.CREATOR_OWNER, FULL, prop=2),
                                                               rule(w.USERS, RX), rule(w.USERS, w.APPEND_DATA, inh=0)]}
    return {"owner": me, "protected": True, "rules": [rule(me, FULL), rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX)]}


def _as_made(me: str = ME) -> dict:
    """A folder as Windows makes one at the root of the system drive: its maker's, inheriting
    permissions that let every account make folders in it and change what is in it."""
    return {"owner": me, "protected": False, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX),
                                                      rule(w.AUTH_USERS, 0x1301BF, prop=2), rule(w.AUTH_USERS, w.APPEND_DATA, inh=0)]}


def _as_made_above() -> dict:
    """A folder above the Everyone folder as the script with administrator rights makes one that wasn't there (R15.4.3's item 1)."""
    return {"owner": w.ADMINS, "protected": True, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX)]}


# The user's SIDs on the `folders` road, as Windows tells them of an account that has answered no UAC prompt: the account's own,
# Users and every signed-in account (Administrators isn't among them, whoever the account is), and as the script is told them
SIDS = sorted([ME, w.USERS, w.AUTH_USERS])
WHO = ",".join(SIDS)
# what Windows applies to a folder besides the permissions read_acl() reads: a label the session is below, which lets it write
# nothing there, and an entry with a condition. The stand-in keeps each as a key of the folder's own, and only Windows' answer sees it
WINDOWS_ALONE = ("label", "conditional")


def _windows_lets(acl: dict, me: str, groups, deny_only=()) -> bool:
    """Windows' own answer to "may this session make a folder in this one", stood in for (`folders`): its access check, written
    here apart from the code's reading. A label or a conditional denial refuses. Then the entries for the folder itself, in their
    order, and the first that settles "create folders" (4) does: a denial that names the user, a group of the user's or one that
    only takes rights away from the user, or a grant that names the user or a group Windows counts for the user. An entry for
    OWNER RIGHTS is the folder's owner's: Windows reads it for whoever that is."""
    if acl.get("label") or acl.get("conditional"):
        return False
    mine = {me, *groups}
    for r in acl["rules"]:
        if r["prop"] & 2 or not r["rights"] & 4:
            continue
        whose = acl["owner"] if r["sid"] == "S-1-3-4" else r["sid"]
        if r["type"] == "Deny" and whose in mine | set(deny_only):
            return False
        if r["type"] == "Allow" and whose in mine:
            return True
    return False


@pytest.fixture
def folders(everyone_road, monkeypatch):
    """R15.4.3 on any OS: on the road of an app for everyone, secure_folder() is the code's own
    again, and Windows' part of it is a stand-in. `acl` keeps each folder's owner and permissions
    by its path, as read_acl() returns them: a folder it has nothing for is as Windows made it
    (_as_made), and one that is gone is forgotten. protect() sets what R15.4.3 says of an app's
    folder, and the script with administrator rights is answered by doing what it does: the
    Everyone folder made, Administrators' with item 1's permissions, with the folders above it
    that aren't there, and no folder that is there touched: with anything at the Everyone
    folder's name it makes nothing and fails (CR1, #793).
    It goes as the script goes (CR1, #807; #780's review, B1-C1): from the drive's root down, each
    folder above by its own name, a link among them stopping it, and a folder that isn't there
    made by a call that fails when anything is at its name. `racing` is called with such a folder
    between the script's look at it and its making it: what a program of the user's puts there
    in that moment is a test's to give.
    `asked` is every folder whose owner and permissions were read ("read"), set by AppKata
    ("set") or handed to that script ("elevated"), in order; the reads of the folders above the
    Everyone folder are kept apart, in `above`. `me` is the account AppKata runs as, and `groups`
    the groups Windows counts for it, as read_acl() tells them. The folders themselves are real,
    and so are the links among them (_link).
    The script makes its first folder only inside one that gives the user it is told of "create
    folders" (#815's review, P1-1), and so does the stand-in, by the code's own rule over that
    folder's permissions as they are when the script runs: `given` keeps each folder asked.
    Before the prompt Windows itself is asked whether the user could make a folder there (read 3
    of #815, R3-4 and R3-5), and its answer is stood in for by _windows_lets(), which is no part
    of the code: `windows` keeps each folder asked, with how many steps had been started with
    administrator rights by then. `deny_only` is the groups that only take rights away from the
    user, as deny_only_sids() tells them."""
    road = everyone_road
    road.update(acl={}, asked=[], above=[], given=[], windows=[], me=ME, groups=[w.USERS, w.AUTH_USERS], deny_only=[], root="",
                racing=lambda folder: None)

    def known(path):
        for gone in [p for p in road["acl"] if not os.path.isdir(p)]:
            del road["acl"][gone]
        return road["acl"].get(path)

    def read_acl(path):
        road["above" if path in _above(road["root"]) else "asked"].append(("read", path))
        acl = known(path) or _as_made(road["me"])               # its owner and permissions: what Windows applies besides isn't read (_windows_lets)
        return {**{k: acl[k] for k in acl if k not in WINDOWS_ALONE}, "groups": list(road["groups"])}, road["me"]

    def lets_make_folders(path):
        road["windows"].append((path, len(road["elevated"])))
        return _windows_lets(known(path) or _as_made(road["me"]), road["me"], road["groups"], road["deny_only"])

    def secure_folder(path, root, recorded=False):
        if root:
            road["root"] = path                                 # the Everyone folder: what is above it is above both
        return SECURE_FOLDER(path, root, recorded)

    def protect(path, me, root=False):
        assert me == road["me"]
        road["asked"].append(("set", path))
        road["acl"][path] = {**_as_protected(root, me), "owner": (known(path) or _as_made(me))["owner"]}

    def folder_step(v):
        path, first = v["folder"], []
        road["asked"].append(("elevated", path))

        def made(folder):
            if not first:                                       # the first folder it makes: is the one it goes into the user's to make folders in?
                first.append(os.path.dirname(folder))
                road["given"].append(first[0])
                if not w.makes_folders(known(first[0]) or _as_made(road["me"]), v["who"].split(","), v["only"].split(",")):
                    return False
            road["racing"](folder)
            try:
                os.mkdir(folder)                                # a new folder, or none: whatever is at the name by now stops the script
            except FileExistsError:
                return False
            return True
        for above in _above(path)[-2::-1]:                      # each folder above, from the drive's root down, by its own name
            if os.path.islink(above) or w.is_junction(above):
                return 1                                        # a link is opened as what it is and never followed: it stops the script
            if not os.path.lexists(above):
                if not made(above):
                    return 1
                road["acl"][above] = _as_made_above()
            elif not os.path.isdir(above):
                return 1
        if not made(path):                                      # the Everyone folder itself: made, or nothing is done
            return 1
        road["acl"][path] = _as_protected(True)
        return 0

    def for_everyone(top):
        """As the shortcut's script holds a folder for everyone's apps: no link, Administrators' or Windows' own, with
        permissions of its own, and Users may make folders in it by a grant for that folder alone."""
        acl = known(top)
        return bool(acl) and not os.path.islink(top) and not w.is_junction(top) and acl["owner"] in (w.ADMINS, w.SYSTEM, w.TRUSTED_INSTALLER) \
            and acl["protected"] and any(r["sid"] == w.USERS and r["type"] == "Allow" and not r["inh"] and r["rights"] & 4 for r in acl["rules"])

    road["folder_step"], road["for_everyone"] = folder_step, for_everyone
    monkeypatch.setattr(w, "read_acl", read_acl)
    monkeypatch.setattr(w, "lets_make_folders", lets_make_folders)
    monkeypatch.setattr(w, "deny_only_sids", lambda: list(road["deny_only"]))
    monkeypatch.setattr(w, "protect", protect)
    monkeypatch.setattr(w, "secure_folder", secure_folder)
    monkeypatch.setattr(w, "check_programs_folder", CHECK_PROGRAMS_FOLDER)   # its asking half, the code's own too
    return road


def _above(path) -> list:
    """The folders above a folder, the nearest first, up to the root of its drive."""
    out, at = [], str(path)
    while at and os.path.dirname(at) != at:
        at = os.path.dirname(at)
        out.append(at)
    return out


def _link(target, link) -> None:
    """What an account can make in a folder it may make folders in, and point where it likes: a
    junction on Windows, a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _tree(top) -> dict:
    """Every folder, file and link under `top`: a file with what it holds, a link with where it leads."""
    out = {}
    for d, dirs, names in os.walk(top):
        for n in dirs + names:
            p = os.path.join(d, n)
            if os.path.islink(p) or w.is_junction(p):
                out[os.path.relpath(p, top)] = "-> " + os.readlink(p)
            elif os.path.isdir(p):
                out[os.path.relpath(p, top)] = "a folder"
            else:
                with open(p, "rb") as f:
                    out[os.path.relpath(p, top)] = f.read()
    return out


def _r15_4_3() -> str:
    import re
    import reqdocs
    return re.sub(r"\s+", " ", reqdocs.item("R15.4.3"))


@pytest.mark.parametrize("which", ["the Everyone folder", "the Everyone folder, leading nowhere", "a folder above the Everyone folder",
                                   "the app's folder", "the app's folder, leading nowhere", "the folder of an app that is installed"])
def test_a_folder_for_everyone_that_is_a_link_or_reached_through_one_is_refused_before_anything_is_read_set_or_made(folders, tmp_path, which):
    said = _r15_4_3()
    assert "Neither folder may be a junction or another kind of link, or have a path that leads through one." in said
    assert "So this is asked before either is read or set, and such a folder is refused." in said
    assert "a folder it refuses stops the install with an error naming the folder, and installs nothing" in said
    theirs, programs = tmp_path / "theirs", tmp_path / "Programs"
    theirs.mkdir()
    if which.startswith("the Everyone folder"):
        path, link, root = programs, programs, True
    elif which == "a folder above the Everyone folder":
        path, link, root = tmp_path / "shared" / "Programs", tmp_path / "shared", True
    else:
        w.secure_folder(str(programs), root=True)
        assert folders["asked"] == [("elevated", str(programs)), ("read", str(programs))]
        path, link, root = programs / "tool", programs / "tool", False
    _link(theirs, link)
    if which.endswith("leading nowhere"):
        os.rmdir(theirs)
    del folders["asked"][:]
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(path), root=root, **({"recorded": True} if which == "the folder of an app that is installed" else {}))
    why = str(refused.value)
    assert why.startswith(f"{path} isn't safe for apps for everyone: ")
    if path == link:
        assert why.endswith(": it is a junction or another kind of link, which whoever made it can point at another folder")
    else:                                                       # and says where it leads, as Windows spells that folder
        said, leads = why.split(": its path leads through a link, to ")
        assert said == f"{path} isn't safe for apps for everyone" and os.path.normcase(leads) == os.path.normcase(theirs / "Programs")
    assert folders["asked"] == []                               # no folder's owner or permissions were read or set, by anyone
    assert (os.path.islink(link) or w.is_junction(link)) and (not theirs.exists() or os.listdir(theirs) == [])      # and nothing was made


@pytest.mark.parametrize("planted", ["a folder", "a folder with a program in it", "a file", "a junction to a folder of the user's", "a junction to nothing"])
def test_an_app_for_everyone_is_never_installed_into_a_folder_that_was_there_before_its_first_install(folders, env, server, tmp_path, planted):
    """`C:\\Programs` lets every account make folders in it, and an app's folder has the name anyone
    can work out. Whatever another account put there first stops the install, with the folder's
    name: nothing of it is set, adopted or unpacked into, and only its owner is read, for the
    error's words (a link's not even that). Once it is gone the app installs into a folder
    AppKata makes, and its update goes into that one."""
    from appkata_core import install
    assert ("A first install makes the app's folder itself. An app folder that is already there, with no app AppKata installed in it, is "
            "refused and never adopted.") in _r15_4_3()
    root, base = server
    programs, mine = tmp_path / "Programs", tmp_path / "Documents"
    target = programs / "tool"
    for folder in (programs, mine):
        folder.mkdir()
    (mine / "letter.txt").write_text("mine")
    folders["acl"][str(programs)] = _as_protected(True)         # as AppKata left it when it made it
    if planted.startswith("a folder"):
        target.mkdir()
        if planted.endswith("a program in it"):
            (target / "current" / "tool-1.0").mkdir(parents=True)
            (target / "current" / "tool-1.0" / "tool.exe").write_text("theirs")
    elif planted == "a file":
        target.write_text("theirs")
    else:
        _link(mine, target)
    link = planted.startswith("a junction")
    if planted.endswith("to nothing"):
        os.remove(mine / "letter.txt")
        os.rmdir(mine)
    before = _tree(tmp_path / "Programs"), mine.exists() and _tree(mine)
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "1.0"}, a, "zip", [a], portable=p)
    assert str(refused.value) == f"{target} isn't safe for apps for everyone: " + (
        "it is a junction or another kind of link, which whoever made it can point at another folder" if link else ALREADY_THERE)
    assert (_tree(tmp_path / "Programs"), mine.exists() and _tree(mine)) == before          # nothing placed, nothing removed
    # the Everyone folder's, and of what is at the app's place only whose it is, unless it is a link: nothing was set there
    assert folders["asked"] == [("read", str(programs))] + [("read", str(target))] * (not link)
    assert env.all("SELECT url FROM installs") == [] and folders["started"] == [] and not os.path.exists(w.start_menu("everyone"))
    del folders["asked"][:]

    if link or planted == "a file":
        w.remove_link(str(target))
    else:
        import shutil
        shutil.rmtree(target)
    rec = install.install(env, {**app, "installVersion": "1.0"}, a, "zip", [a], portable=p)
    assert rec["target"] == str(target) and os.path.isdir(target) and not os.path.islink(target)
    assert folders["asked"] == [("read", str(programs)), ("read", str(target)), ("set", str(target)), ("read", str(target))]
    with open(rec["exec"]) as f:
        assert f.read() == "MZ, and not a program"
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    rec = install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)        # its update: the folder its record names
    assert rec["target"] == str(target) and os.path.isdir(target / "2.0") and folders["asked"][4:] == [("read", str(programs)), ("read", str(target))]
    install.uninstall(env, APP["url"])
    assert os.listdir(programs) == []


@pytest.mark.parametrize("ending", ["the shortcut can't be added", "the UAC prompt is declined", "it is cancelled"])
def test_a_first_install_for_everyone_that_fails_or_is_cancelled_removes_the_folder_it_made(folders, env, server, tmp_path, monkeypatch, ending):
    """The other half of refusing a folder that is already there (CR1, #338): what a first install
    leaves when it doesn't finish is no folder, so the next try is a first install again and
    isn't refused for the last one's folder."""
    from appkata_core import install
    assert "A first install that fails or is cancelled removes the app folder it made." in _r15_4_3()
    root, base = server
    programs = tmp_path / "Programs"
    target, real, stop = programs / "tool", install._place, [ending == "it is cancelled"]
    w.secure_folder(str(programs), root=True)                   # the Everyone folder is there, from an earlier install
    del folders["asked"][:], folders["elevated"][:]

    def place(*args, **kw):
        if stop[0]:
            assert os.path.isdir(target)                        # the folder is made by now
            raise install.Cancelled()
        return real(*args, **kw)
    monkeypatch.setattr(install, "_place", place)
    folders["code"] = {"the shortcut can't be added": 5, "the UAC prompt is declined": 1223}.get(ending, 0)
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    with pytest.raises(install.InstallError) as e:
        install.install(env, app, a, "zip", [a], portable=p)
    assert isinstance(e.value, install.Cancelled) is (ending != "the shortcut can't be added")       # declined is cancelled (#347)
    assert ("set", str(target)) in folders["asked"] and len(folders["elevated"]) == (not stop[0])
    assert os.listdir(programs) == [] and env.all("SELECT url FROM installs") == []
    stop[0], folders["code"] = False, 0
    rec = install.install(env, app, a, "zip", [a], portable=p)
    assert rec["target"] == str(target) and os.path.isdir(target / "1.0") and os.path.exists(rec["shortcuts"][0]["path"])


# How it slipped past (CR1, #339): the one test of a loosened folder, on Windows, loosened it, had it
# set right and asked acl_problem() of the folder again, which reads the folder's own owner and
# permissions: the question the repair had just answered. What was in the folder was never looked
# at. The class is a check that reads one object and vouches for what is under it; the owner's
# decision takes the vouching away: an app's folder is protected when it is made, and one found
# loose later is refused.
def _loosened(acl: dict, how: str) -> dict:
    if how == "it inherits its permissions again":
        return {**acl, "protected": False}
    if how == "Administrators own it, and another account may change it":
        acl = {**acl, "owner": w.ADMINS}
    return {**acl, "rules": acl["rules"] + [rule(w.AUTH_USERS, 0x1301BF)]}         # Modify


LOOSENED = ["another account may change it", "it inherits its permissions again", "Administrators own it, and another account may change it"]


@pytest.mark.parametrize("how", LOOSENED)
def test_a_loosened_folder_for_everyone_is_refused_and_never_set_right_the_apps_and_the_everyone_folder(folders, tmp_path, how):
    said = _r15_4_3()
    assert ("An app folder is given its permissions once, when it is made: one whose permissions were loosened is refused, whoever owns it, "
            "because setting it right would keep whatever another account put in it meanwhile. The error says to uninstall the app and "
            "install it again, which removes the folder and makes a new one.") in said
    programs, tool = str(tmp_path / "Programs"), str(tmp_path / "Programs" / "tool")
    w.secure_folder(programs, root=True)
    w.secure_folder(tool, root=False)                           # made now: protected
    assert folders["acl"] == {programs: _as_protected(True), tool: _as_protected(False)}
    w.secure_folder(tool, root=False, recorded=True)            # and found so at its update
    assert [what for what, path in folders["asked"] if path == tool] == ["read", "set", "read", "read"]
    loose = folders["acl"][tool] = _loosened(_as_protected(False), how)
    del folders["asked"][:], folders["elevated"][:]
    problem = "it inherits permissions that let other accounts change it" if "inherits" in how else f"another account ({w.AUTH_USERS}) can change it"
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(tool, root=False, recorded=True)
    assert str(refused.value) == f"{tool} isn't safe for apps for everyone: {problem}; {w.NOT_SET_RIGHT}"
    assert folders["asked"] == [("read", tool)] and folders["acl"][tool] is loose               # read once, and set by nothing
    # the Everyone folder the same (CR1, #793): read once, and set by nothing, the script with administrator rights included
    was = folders["acl"][programs] = _loosened(_as_protected(True), how)
    del folders["asked"][:]
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(programs, root=True)
    assert str(refused.value) == f"{programs} isn't safe for apps for everyone: {problem}; {NEVER_CHANGED}"
    assert folders["asked"] == [("read", programs)] and folders["acl"][programs] is was and folders["elevated"] == []


@pytest.mark.parametrize("how", LOOSENED)
def test_an_update_stops_at_an_app_folder_that_was_loosened_and_uninstalling_removes_what_was_put_in_it(folders, env, server, tmp_path, how):
    """#339's case through the install: while the folder is loose another account puts a file
    beside the program. The update is refused with the folder's name, places nothing and changes
    nothing, the file included; uninstalling and installing again is a new folder without it."""
    import json
    from appkata_core import install
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    target, lnk = rec["target"], rec["shortcuts"][0]["path"]
    loose = folders["acl"][target] = _loosened(folders["acl"][target], how)
    theirs = os.path.join(os.path.dirname(rec["exec"]), "version.dll")
    with open(theirs, "w") as f:
        f.write("theirs")

    def left():
        return _tree(programs), _tree(os.path.dirname(lnk)), [dict(r) for r in env.all("SELECT * FROM installs")]
    before, asked, elevated = left(), len(folders["asked"]), len(folders["elevated"])
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert str(refused.value).startswith(f"{target} isn't safe for apps for everyone: ") and str(refused.value).endswith(f"; {w.NOT_SET_RIGHT}")
    assert left() == before and os.path.exists(theirs) and folders["acl"][target] is loose
    assert folders["asked"][asked:] == [("read", str(programs)), ("read", target)] and len(folders["elevated"]) == elevated
    assert json.loads(env.one("SELECT record FROM installs")["record"])["current"]["version"] == "1.0"
    install.uninstall(env, APP["url"])
    assert os.listdir(programs) == []
    rec = install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert rec["target"] == target and folders["acl"][target] == _as_protected(False) and not os.path.exists(theirs)
    assert "version.dll" not in " ".join(_tree(programs))


# How it slipped past (the owner's decision of 2026-12-23 on a doubt of #338's fix; no finding):
# #339's refusal sends the user to "uninstall the app and install it again", and the test above
# has that uninstall remove what another account put in the folder. The user's own rights remove
# only what that account left for them to delete. A folder the uninstall couldn't remove whole
# then met #338's refusal, written for a folder someone planted: "no app AppKata installed is in
# it", and nothing of what to do. Each refusal had its test, and no test followed one refusal's
# advice into the next. The class is an error whose advice ends at another error: here the advice
# is walked to its end, with an uninstall that meets what it can't delete.
def _cant_delete(monkeypatch, kept: str):
    """What an uninstall meets at a file that isn't the user's to delete, another account's in a
    folder of that account's making: shutil.rmtree, told to take every error (ignore_errors, or
    install's `onexc`, which on Windows removes again what was only read-only, CR1.4-74), removes
    the rest of the tree, and the file stays with the folders it is in. Windows' refusal is the
    stand-in here.
    Returns shutil's own rmtree, to remove the tree as an account that may."""
    import shutil
    from appkata_core import install
    real = shutil.rmtree

    def rmtree(path, ignore_errors=False, **kw):
        top = str(path)[4:] if str(path).startswith("\\\\?\\") else str(path)       # install's long path, on Windows
        if not os.path.normcase(kept).startswith(os.path.normcase(top) + os.sep):
            return real(path, ignore_errors=ignore_errors, **kw)
        assert ignore_errors or kw.get("onexc") is install._not_read_only
        for d, dirs, names in os.walk(top, topdown=False):
            for n in names + dirs:
                p = os.path.join(d, n)
                if os.path.islink(p) or w.is_junction(p) or not os.path.isdir(p):
                    if os.path.normcase(p) != os.path.normcase(kept):
                        os.remove(p)
                elif not os.listdir(p):
                    os.rmdir(p)
    monkeypatch.setattr(shutil, "rmtree", rmtree)
    return real


def test_an_app_folder_an_uninstall_couldnt_remove_is_still_refused_and_the_error_says_what_removing_it_takes(folders, env, server, tmp_path, monkeypatch):
    """#339's advice, followed to its end: the app's folder was loose, another account put a file
    of its own in it, and the update was refused with "uninstall the app and install it again".
    The uninstall removes the app and can't remove that file, so the folder stays. Installing
    again is refused, as R15.4.3 has it of a folder that is already there: the error names the
    folder, says to remove it, and says that this needs administrator rights. Nothing of the
    folder is read but whose it is, nothing is set or placed, and no prompt is shown. Once the
    folder is gone the app installs."""
    from appkata_core import install
    said = _r15_4_3()
    assert ("An app folder that is already there, with no app AppKata installed in it, is refused and never adopted. When another account "
            "owns it, the error says so: that account may have installed an app of the same name for everyone. Otherwise the error says to "
            "remove the folder. A folder that an uninstall left behind, because something in it couldn't be removed, is refused the same "
            "way, and the error says that removing it then needs administrator rights.") in said
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    target, lnk = rec["target"], rec["shortcuts"][0]["path"]
    folders["acl"][target] = _loosened(folders["acl"][target], "another account may change it")
    theirs = os.path.join(target, "1.0", "plugins", "theirs.dll")
    os.makedirs(os.path.dirname(theirs))
    with open(theirs, "w") as f:
        f.write("theirs")
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert str(refused.value).endswith("; setting it right would keep whatever was put in it meanwhile, so uninstall the app and install it again")
    as_administrator = _cant_delete(monkeypatch, theirs)
    left = install.uninstall(env, APP["url"])
    # the app is gone, its shortcut and its record with it; the folder is still there, with that file alone, and the uninstall says so
    assert env.all("SELECT url FROM installs") == [] and not os.path.exists(lnk) and left == [target]
    assert _tree(target) == {"1.0": "a folder", os.path.join("1.0", "plugins"): "a folder", os.path.join("1.0", "plugins", "theirs.dll"): b"theirs"}
    before, started = _tree(programs), len(folders["started"])
    del folders["asked"][:]
    for version, a in (("2.0", a2), ("1.0", a1)):               # ... and install it again: refused, each time
        with pytest.raises(install.InstallError) as refused:
            install.install(env, {**app, "installVersion": version}, a, "zip", [a], portable=p)
        assert str(refused.value) == (f"{target} isn't safe for apps for everyone: it is already there, and none of your installs is in it "
                                      "(remove it to install the app here, which needs administrator rights where an uninstall couldn't remove it)")
    assert w.ALREADY_THERE == ALREADY_THERE and str(refused.value) == f"{target} isn't safe for apps for everyone: {ALREADY_THERE}"
    assert folders["asked"] == [("read", str(programs)), ("read", target)] * 2 and len(folders["started"]) == started        # no prompt
    assert _tree(programs) == before and env.all("SELECT url FROM installs") == [] and not os.path.exists(lnk)
    as_administrator(target)                                    # removed, as the error says: the next install is a first one again
    rec = install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert rec["target"] == target and folders["acl"][target] == _as_protected(False) and len(folders["started"]) == started + 1
    assert "theirs.dll" not in " ".join(_tree(programs)) and os.path.exists(lnk)


# ---------------------------------------------------------------- which folder is used, made or refused (R15.4.3; CR1, #373)
# The gap: refusing a folder that is another account's is all R15.4.3 has against a folder planted
# where everyone's apps go, and no test held it, nor the line that decides between setting a
# folder right and refusing it, nor that a refusal reaches the install before anything is placed.
# (Since #793 no folder that is there is set right: the line is between using one and refusing it.)
# acl_problem() was tested as a function of what it is handed, and secure_folder() ran only on
# Windows, on folders AppKata had made. The class is a decision whose every answer but "fine" had
# no test: the table below is the whole decision, each answer with what was read and set for it,
# and the test after it is each refusal through an install.
OTHER = "S-1-5-21-9-9-9-1002"                # another account of this computer
ALREADY_THERE = ("it is already there, and none of your installs is in it (remove it to install the app here, "
                 "which needs administrator rights where an uninstall couldn't remove it)")
ANOTHERS_THERE = "it is already there and belongs to another account, which may have installed an app in it"
ANOTHERS = "it belongs to another account"
MINE = "it belongs to your account and not to Administrators"
LOOSE = f"another account ({w.AUTH_USERS}) can change it"
# what the refusal of an Everyone folder that is there, and not as AppKata makes one, goes on to say (CR1, #793)
NEVER_CHANGED = "a folder that is already there is never changed (remove it, or choose another folder for everyone's apps in Settings)"


@pytest.mark.parametrize("root, found, owner, loose, outcome", [
    # the Everyone folder is Administrators' (#343): made when it isn't there, by the script with administrator rights and never
    # by AppKata. One that is there is used as it is found or refused, whoever owns it, and set right by nothing (#793)
    (True, "missing", ME, False, "made"),
    (True, "there", ME, False, f"{MINE}; {NEVER_CHANGED}"),
    (True, "there", ME, True, f"{MINE}; {NEVER_CHANGED}"),
    (True, "there", w.ADMINS, False, "used"),
    (True, "there", w.ADMINS, True, f"{LOOSE}; {NEVER_CHANGED}"),
    (True, "there", w.SYSTEM, False, "used"),
    (True, "there", w.SYSTEM, True, f"{LOOSE}; {NEVER_CHANGED}"),
    (True, "there", w.TRUSTED_INSTALLER, False, "used"),
    (True, "there", w.TRUSTED_INSTALLER, True, f"{LOOSE}; {NEVER_CHANGED}"),
    (True, "there", OTHER, False, f"{ANOTHERS}; {NEVER_CHANGED}"),
    (True, "there", OTHER, True, f"{ANOTHERS}; {NEVER_CHANGED}"),
    # an app's folder: made by its first install, and from then on used as it is found or refused
    (False, "missing", ME, False, "made"),
    # one that is there and in no record of this account is refused whoever owns it, in the words for whose it is (#780's review, P1-6)
    (False, "there", ME, False, ALREADY_THERE),
    (False, "there", ME, True, ALREADY_THERE),
    (False, "there", w.ADMINS, False, ALREADY_THERE),
    (False, "there", w.SYSTEM, False, ALREADY_THERE),
    (False, "there", OTHER, False, ANOTHERS_THERE),
    (False, "there", OTHER, True, ANOTHERS_THERE),
    (False, "in a record, and missing", ME, False, "made"),
    (False, "in a record", ME, False, "used"),
    (False, "in a record", w.ADMINS, False, "used"),
    (False, "in a record", w.SYSTEM, False, "used"),
    (False, "in a record", ME, True, f"{LOOSE}; {w.NOT_SET_RIGHT}"),
    (False, "in a record", w.ADMINS, True, f"{LOOSE}; {w.NOT_SET_RIGHT}"),
    (False, "in a record", w.SYSTEM, True, LOOSE),
    (False, "in a record", OTHER, False, ANOTHERS),
    (False, "in a record", OTHER, True, ANOTHERS),
])
def test_which_folder_for_everyone_is_used_which_is_made_and_which_is_refused(folders, tmp_path, root, found, owner, loose, outcome):
    assert "A folder owned by another account is refused." in _r15_4_3() and w.NEVER_CHANGED == NEVER_CHANGED
    programs = tmp_path / "Programs"
    path = str(programs if root else programs / "tool")
    if not root:
        w.secure_folder(str(programs), root=True)
    if not found.endswith("missing"):
        os.mkdir(path)
        acl = {**_as_protected(root), "owner": owner}
        folders["acl"][path] = was = _loosened(acl, "another account may change it") if loose else acl
    del folders["asked"][:], folders["elevated"][:]

    def secure():
        w.secure_folder(path, root=root, recorded=found.startswith("in a record"))
    if outcome == "used":
        secure()
        assert folders["asked"] == [("read", path)] and folders["acl"][path] is was
    elif outcome == "made" and root:
        secure()
        assert folders["asked"] == [("elevated", path), ("read", path)] and os.path.isdir(path)
        assert folders["acl"][path] == _as_protected(True) and w.acl_problem(folders["acl"][path], ME, True) == ""
        v = _held(folders["elevated"][-1], folder=True)       # what the script was handed: the folder, the user's SIDs, and nothing else
        assert {k: v[k] for k in v if k not in ("script", "text")} == {"folder": path, "who": WHO, "only": ""} and len(folders["elevated"]) == 1
    elif outcome == "made":
        secure()
        assert folders["asked"] == [("read", path), ("set", path), ("read", path)] and os.path.isdir(path)
        assert folders["acl"][path] == {**_as_protected(root), "owner": owner} and w.acl_problem(folders["acl"][path], ME, root) == ""
    else:
        with pytest.raises(PermissionError) as refused:
            secure()
        assert str(refused.value) == f"{path} isn't safe for apps for everyone: {outcome}"         # the error names the folder
        assert folders["asked"] == [("read", path)]             # its owner and permissions were read, once, and nothing set it
        assert folders["acl"][path] is was and os.listdir(path) == []
    assert len(folders["elevated"]) == (root and outcome == "made")             # no prompt for a folder that is used as it is, or refused


@pytest.mark.parametrize("refused", ["the Everyone folder is another account's", "the Everyone folder is the user's own",
                                     "Administrators' Everyone folder, loosened", "an Everyone folder the script made, that isn't Administrators' afterward",
                                     "the app's folder has become another account's"])
def test_an_install_for_everyone_that_is_refused_at_a_folder_names_it_and_places_nothing(folders, env, server, tmp_path, monkeypatch, refused):
    """R15.4.3: "a folder it refuses stops the install with an error naming the folder, and installs
    nothing", through install.install: the error is the install's own, and afterward the folders,
    the all-users Start menu and the installs are as they were."""
    from appkata_core import install
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    if refused.startswith("the app's folder"):
        rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
        folder = rec["target"]
        folders["acl"][folder] = {**folders["acl"][folder], "owner": OTHER}
        why, read = f"{folder} isn't safe for apps for everyone: {ANOTHERS}", [("read", str(programs)), ("read", folder)]
    elif refused.startswith("an Everyone folder the script made"):
        folder = str(programs)                                  # it isn't there, and the script hands back a folder that is the user's:
        folders["folder_step"] = lambda v: folders["asked"].append(("elevated", v["folder"])) or os.mkdir(v["folder"]) or 0
        why, read = f"{folder} isn't safe for apps for everyone: {MINE}; {NEVER_CHANGED}", [("elevated", folder), ("read", folder)]
    else:                                                       # one that is there, and not as AppKata makes it: nobody is asked to change it
        programs.mkdir()
        folder = str(programs)
        if refused.startswith("Administrators'"):
            folders["acl"][folder] = _loosened(_as_protected(True), "another account may change it")
            why, read = f"{folder} isn't safe for apps for everyone: {LOOSE}; {NEVER_CHANGED}", [("read", folder)]
        elif refused.endswith("the user's own"):
            folders["acl"][folder] = _as_made()
            why, read = f"{folder} isn't safe for apps for everyone: {MINE}; {NEVER_CHANGED}", [("read", folder)]
        else:
            folders["acl"][folder] = {**_as_protected(True), "owner": OTHER}
            why, read = f"{folder} isn't safe for apps for everyone: {ANOTHERS}; {NEVER_CHANGED}", [("read", folder)]
    was = folders["acl"].get(folder)

    def left():
        return _tree(programs), os.path.exists(w.start_menu("everyone")) and _tree(w.start_menu("everyone")), \
            [dict(r) for r in env.all("SELECT * FROM installs")], [n for _, _, names in os.walk(install.downloads_dir()) for n in names]
    before, asked, started = left(), len(folders["asked"]), len(folders["started"])
    with pytest.raises(install.InstallError) as error:
        install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert str(error.value) == why and folder in why
    assert left() == before and folders["acl"].get(folder) is was
    assert folders["asked"][asked:] == read and len(folders["started"]) == started + refused.startswith("an Everyone folder the script made")


# ---------------------------------------------------------------- an Everyone folder that is there is never changed (R15.4.3; CR1, #793)
# How it slipped past: #343's step was built to its decision's words ("made or repaired"), and its
# tests handed it the folders the decision had in mind: one AppKata had made as the user's, and one
# loosened since. Each was the folder the setting was meant to name. Nothing asked what the step
# does when the setting names a folder that is something else's, and the setting is in AppKata's
# own data, which any program of the user's can write, as an install's record is (#784) and as the
# path of a share was (#800). The class is a step with administrator rights that changes what a
# value of the user's side names. Here the step changes nothing that is there, held three ways:
# the script's text has no call that reads or sets the owner or permissions of anything
# (test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there,
# which on Windows runs the script against folders that are there); the stand-in makes a new
# folder or fails, as the script does; and below, each kind of folder the setting can name goes
# through the install and through the script alone, with what the folder is, and holds, compared.
THERE = {
    # #793's own case: a folder some installer made, as many under `C:\Program Files` are
    "an installer's folder, Administrators' and inheriting its permissions": (
        {"owner": w.ADMINS, "protected": False, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX)]},
        "it inherits permissions that let other accounts change it"),
    "a folder of the user's own, as Windows makes one": (_as_made(), MINE),
    "an Everyone folder as AppKata has one made, loosened since": (_loosened(_as_protected(True), "another account may change it"), LOOSE),
    "a folder of Windows' own, loosened": ({**_loosened(_as_protected(True), "another account may change it"), "owner": w.TRUSTED_INSTALLER}, LOOSE),
    "another account's folder": (_as_made(OTHER), ANOTHERS),
}


@pytest.mark.parametrize("there", list(THERE))
def test_an_everyone_folder_that_is_already_there_and_isnt_right_is_refused_and_changed_by_nothing(folders, env, server, tmp_path, there):
    """#793's case, through the install: the Everyone setting names a folder that is there, with
    another program's files in it. The install stops with an error that names the folder and
    says what to do, and Windows is asked for nothing: no prompt. The script itself, run all
    the same, makes nothing at a name that is taken and says it couldn't. Either way the folder's
    owner, its permissions and what it holds are as they were. With another folder chosen, the
    app installs there."""
    from appkata_core import install
    said = _r15_4_3()
    assert ("So a `C:\\Programs` that is there and isn't as item 1 makes it (the user's own, or Administrators' with permissions that were "
            "loosened) is refused too, with no UAC prompt, and never set right.") in said
    assert "The error says to remove the folder, or to choose another folder for everyone's apps in Settings (R11.1.4)." in said
    assert "is set right by the script" not in said and w.NEVER_CHANGED == NEVER_CHANGED
    root, base = server
    named = tmp_path / "Vendor"
    (named / "bin").mkdir(parents=True)
    (named / "bin" / "vendor.exe").write_text("theirs")
    was, problem = THERE[there]
    folders["acl"][str(named)] = was
    assert w.acl_problem(was, ME, True) == problem
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    before = _tree(named)
    with pytest.raises(install.InstallError) as refused:
        install.install(env, app, a, "zip", [a], portable=install.Portable(folder_everyone=str(named), scope="everyone", app_menu=True, command_dir=""))
    assert str(refused.value) == f"{named} isn't safe for apps for everyone: {problem}; {NEVER_CHANGED}"
    # its owner and permissions were read, once; nothing was started, with administrator rights or without; and it is as it was
    assert folders["asked"] == [("read", str(named))] and folders["started"] == []
    assert folders["acl"] == {str(named): was} and folders["acl"][str(named)] is was and _tree(named) == before
    assert env.all("SELECT url FROM installs") == [] and not os.path.exists(w.start_menu("everyone"))
    # the script, whatever AppKata asked first
    with pytest.raises(OSError) as couldnt:
        w.make_everyone_folder(str(named), SIDS)
    assert str(couldnt.value) == f"couldn't make {named}, the folder for everyone's apps, with administrator rights"
    assert len(folders["elevated"]) == 1 and folders["acl"][str(named)] is was and _tree(named) == before
    del folders["asked"][:], folders["started"][:], folders["elevated"][:]
    # another folder chosen, which isn't there: made, with the one prompt, and the first one still as it was
    chosen = tmp_path / "Programs"
    rec = install.install(env, app, a, "zip", [a], portable=install.Portable(folder_everyone=str(chosen), scope="everyone", app_menu=False, command_dir=""))
    assert os.path.isdir(os.path.join(rec["target"], "1.0")) and os.path.dirname(rec["target"]) == str(chosen)
    assert folders["asked"][:2] == [("elevated", str(chosen)), ("read", str(chosen))] and len(folders["elevated"]) == 1
    assert folders["acl"][str(named)] is was and _tree(named) == before and folders["acl"][str(chosen)] == _as_protected(True)


# ---------------------------------------------------------------- whose the Everyone folder is (R15.4.3; CR1, #343)
# How it slipped past: every test handed acl_problem() an Everyone folder that Administrators own,
# and the folder AppKata made was never that: made without administrator rights, it was its
# maker's. And every test ran as one account, the one that made the folder. So nothing asked what
# the second account of a computer finds: a folder that is "another account's", refused for good.
# The class is a stand-in that is kinder than what the code leaves behind: in `folders` a folder's
# owner and permissions are what the step that made it gave it, and the account is one of the
# road's values, so the same folders can be come back to as another account.
def test_every_account_installs_for_everyone_into_a_folder_that_administrators_own(folders, env, server, tmp_path, monkeypatch):
    """#343's case, through the install: the first install for everyone on a computer has the
    Everyone folder made with administrator rights, before anything is placed, also with no
    Start-menu shortcut asked for. Another account then installs an app of its own into the same
    folder, with no prompt, and each account's update finds both folders as they should be."""
    from appkata_core import install
    said = _r15_4_3()
    assert "Every account of the computer may install for everyone, so `C:\\Programs` is no one account's" in said
    assert "Administrators own it, and it is made with administrator rights" in said and "without a UAC prompt" not in said
    assert ("That is one prompt, at the first install for everyone on a computer, before anything is placed, also for an app without a "
            "Start-menu shortcut. Later installs for everyone, by any account, find the folder as it should be and have no prompt for it.") in said
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=False, command_dir="")
    mine, theirs = {**APP, "name": "Tool"}, {**APP, "name": "Other Tool", "url": APP["url"] + "-other", "repo": "demo/other"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    real, before_placing = install._place, []

    def place(*args, **kw):
        before_placing.append(list(folders["asked"]))
        return real(*args, **kw)
    monkeypatch.setattr(install, "_place", place)
    rec = install.install(env, {**mine, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    tool = rec["target"]
    made = [("elevated", str(programs)), ("read", str(programs)), ("read", tool), ("set", tool), ("read", tool)]
    assert folders["asked"] == made == before_placing[0] and rec["shortcuts"] == []
    (step,) = folders["started"]                                # the one program started, and with administrator rights
    v = _held(step, folder=True)
    assert v["folder"] == str(programs) and "me" not in v
    assert folders["acl"] == {str(programs): _as_protected(True), tool: _as_protected(False)}

    folders["me"] = OTHER                                       # another account of the computer, and its own app
    rec = install.install(env, {**theirs, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    other = rec["target"]
    assert os.path.dirname(other) == str(programs) and other != tool and os.path.isdir(os.path.join(other, "1.0"))
    assert folders["asked"][5:] == [("read", str(programs)), ("read", other), ("set", other), ("read", other)]
    assert folders["acl"][other] == _as_protected(False, OTHER) and len(folders["started"]) == 1          # no prompt
    rec = install.install(env, {**theirs, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)        # its update
    assert os.path.isdir(os.path.join(other, "2.0")) and folders["asked"][9:] == [("read", str(programs)), ("read", other)]
    # the first account's app is the first account's alone to update: to the second, its folder is another account's
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**mine, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert str(refused.value) == f"{tool} isn't safe for apps for everyone: {ANOTHERS}"
    folders["me"] = ME
    install.install(env, {**mine, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert os.path.isdir(os.path.join(tool, "2.0")) and len(folders["started"]) == 1 and folders["acl"][str(programs)] == _as_protected(True)


# How it slipped past (#780's review, P1-6; found by reading): the table above had the row, an app's
# folder that is there and another account's, with the words the code gave it, "no app AppKata
# installed is in it": the table was written from the code, and its one install by a second
# account (the test above) is of another app, in the first account's own database. The class is a
# refusal whose words say more than was read. So the row is held to what is so (whose the folder
# is, read before the words are chosen), and the case is run as it happens: two accounts, each
# with a database of its own, and one app.
def test_a_second_accounts_install_for_everyone_of_an_app_another_account_has_says_whose_the_folder_is(folders, env, server, tmp_path):
    """One account installs Tool for everyone, with no Start-menu shortcut. To another account's
    AppKata that app is unknown, and its own install of Tool goes by the same id into the same
    folder: it is refused, as R15.4.3 has it, and the error says that the folder is another
    account's, never that no app AppKata installed is in it. Nothing of the first account's app
    is changed, and the first account still updates it."""
    from appkata_core import install
    assert ("An app folder that is already there, with no app AppKata installed in it, is refused and never adopted. When another account "
            "owns it, the error says so: that account may have installed an app of the same name for everyone.") in _r15_4_3()
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=False, command_dir="")
    app = {**APP, "name": "Tool"}
    a1, a2 = (Asset(_plain_zip(root, v), f"{base}/tool-{v}-win-x64.zip") for v in ("1.0", "2.0"))
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    tool, row = rec["target"], dict(env.one("SELECT * FROM installs"))
    before = _tree(programs), dict(folders["acl"])
    env.x("DELETE FROM installs")                               # another account, with a database of its own: no install of Tool in it
    folders["me"] = OTHER
    del folders["asked"][:]
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    assert str(refused.value) == f"{tool} isn't safe for apps for everyone: {ANOTHERS_THERE}"
    assert (w.ALREADY_THERE, w.ANOTHERS_THERE) == (ALREADY_THERE, ANOTHERS_THERE)
    assert folders["asked"] == [("read", str(programs)), ("read", tool)] and len(folders["started"]) == 1         # whose it is, and no prompt
    assert (_tree(programs), folders["acl"]) == before and env.all("SELECT url FROM installs") == []
    folders["me"] = ME                                          # the first account again: the app is its own, and its update goes in
    env.x("INSERT INTO installs(%s) VALUES(%s)" % (", ".join(row), ", ".join("?" * len(row))), tuple(row.values()))
    rec = install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert rec["target"] == tool and os.path.isdir(os.path.join(tool, "2.0"))


# How it slipped past (CR1, #225): R4.3.1 and R15.4 each say when a portable app takes administrator
# rights, and the document checks hold a reference to an item that exists, never two items to one
# another. R4.3.1 said of both folders "Neither needs administrator rights. No elevation is
# needed", while R15.4.2 and the code had the all-users shortcut behind UAC, and since #343 the
# Everyone folder too. The class is one fact of the code said in two requirements: here R4.3.1's
# sentence is read beside R15.4.2's cells, and both beside what the road asks Windows to elevate.
# The same class again (#780's last round): #799 left one update that asks, for a version whose
# program has another file name, and said so in R15.5, while the cell went on saying "UAC at
# install and uninstall only" and R4.3.1 "when it is added and when it is deleted": the test of
# #799 asked for the cell's old words beside the update that contradicts them. The road here was
# asked an install and an uninstall and never an update: it is asked one of each kind now.
def test_r4_says_when_a_portable_app_takes_administrator_rights_as_r15_does_and_as_the_road_asks_for_them(folders, env, server, tmp_path):
    import re
    import reqdocs
    from appkata_core import install
    r4, r15 = (re.sub(r"\s+", " ", reqdocs.item(item)) for item in ("R4.3.1", "R15.4.2"))
    assert ("An app for Just me needs no administrator rights. For Everyone, Windows asks for them (a UAC prompt, R15.2) when `C:\\Programs` is "
            "made, at the first install for everyone on a computer (R15.4.3), and for the app's shortcut in the "
            "all-users Start menu: when it is added, when it is deleted, and when a version whose program has another file name has it made "
            "again (R15.4.2, R15.5).") in r4 and "set right" not in r4
    assert "Neither needs administrator rights" not in r4 and "No elevation is needed" not in r4 and "On Linux no elevation is needed." in r4
    assert "UAC when `C:\\Programs` is made |" in r15 and "set right" not in r15 and "install and uninstall only" not in r15
    assert "| The all-users Start menu; UAC at install and uninstall, and when a version's program has another file name (R15.5) |" in r15
    assert "Only a version whose program has another file name has the shortcut made again, with a prompt." in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    root, base = server
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    a3 = Asset(_plain_zip(root, "3.0", "tool3.exe"), f"{base}/tool-3.0-win-x64.zip")
    tool, other = {**APP, "name": "Tool"}, {**APP, "name": "Other Tool", "url": APP["url"] + "-other", "repo": "demo/other"}

    def asked(action):
        """What Windows was asked to run with administrator rights for one action: "folder" or "shortcut", in order."""
        before = len(folders["elevated"])
        action()
        assert folders["started"] == folders["elevated"]        # and nothing else was started
        return ["folder" if "folder" in _said(step["args"]) else "shortcut" for step in folders["elevated"][before:]]
    me = install.Portable(folder=str(tmp_path / "apps"), scope="me", app_menu=True, command_dir="")
    assert asked(lambda: install.install(env, {**tool, "installVersion": "1.0"}, a1, "zip", [a1], portable=me)) == []
    assert asked(lambda: install.install(env, {**tool, "installVersion": "2.0"}, a2, "zip", [a2], portable=me)) == []
    assert asked(lambda: install.install(env, {**tool, "installVersion": "3.0"}, a3, "zip", [a3], portable=me)) == []
    assert asked(lambda: install.uninstall(env, tool["url"])) == []
    p = install.Portable(folder_everyone=str(tmp_path / "Programs"), scope="everyone", app_menu=True, command_dir="")
    assert asked(lambda: install.install(env, {**tool, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)) == ["folder", "shortcut"]
    assert asked(lambda: install.install(env, {**other, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)) == ["shortcut"]
    # an update asks for nothing, but for the one whose program has another file name: its shortcut is made again
    assert asked(lambda: install.install(env, {**tool, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)) == []
    assert asked(lambda: install.install(env, {**tool, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)) == ["shortcut"]
    assert asked(lambda: install.uninstall(env, other["url"])) == ["shortcut"]
    assert asked(lambda: install.uninstall(env, tool["url"])) == ["shortcut"]
    assert os.listdir(tmp_path / "Programs") == [] and os.listdir(w.start_menu("everyone")) == []


# ---------------------------------------------------------------- a file where the Everyone folder goes (R15.4.3; CR1, #821)
# How it slipped past: #793's tests put each kind of folder at the name the setting gives, and
# "isn't there" was asked as "is no folder", so a file at the name went the road of a folder to
# make: Windows' prompt for administrator rights, and then the script's failure, which is the
# only way it could end since #793 (the script makes nothing at a name that is taken). The class:
# asking Windows to elevate a step whose outcome is already known. Here the same question as the
# stand-in's and the script's own is asked first: is anything at the name.
def test_a_file_where_the_everyone_folder_goes_is_refused_with_no_prompt(folders, env, server, tmp_path):
    from appkata_core import install
    said = _r15_4_3()
    assert "So is a file at that name, where the script could only fail after its prompt." in said
    root, base = server
    programs = tmp_path / "Programs"
    programs.write_bytes(b"not a folder")
    refusal = f"{programs} isn't safe for apps for everyone: what is at its path is a file and no folder; {NEVER_CHANGED}"
    assert w.NOT_A_FOLDER == "what is at its path is a file and no folder"

    def nothing_done():
        return (folders["asked"], folders["elevated"], folders["started"], folders["acl"], programs.read_bytes()) == ([], [], [], {}, b"not a folder")
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(programs), root=True)
    assert str(refused.value) == refusal and type(refused.value) is PermissionError and nothing_done()
    # through the install: its own error, nothing placed, and Windows asked for nothing
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    with pytest.raises(install.InstallError) as stopped:
        install.install(env, app, a, "zip", [a], portable=p)
    assert str(stopped.value) == refusal and nothing_done()
    assert env.all("SELECT url FROM installs") == [] and not os.path.exists(w.start_menu("everyone"))
    # the script, were it asked all the same, makes nothing at a name that is taken: what the prompt would have led to
    with pytest.raises(OSError) as couldnt:
        w.make_everyone_folder(str(programs), SIDS)
    assert str(couldnt.value) == f"couldn't make {programs}, the folder for everyone's apps, with administrator rights"
    assert programs.read_bytes() == b"not a folder" and len(folders["elevated"]) == 1
    del folders["asked"][:], folders["started"][:], folders["elevated"][:]
    # removed, as the error says: the folder is made, with the one prompt
    programs.unlink()
    rec = install.install(env, app, a, "zip", [a], portable=install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=False, command_dir=""))
    assert os.path.dirname(rec["target"]) == str(programs) and folders["asked"][:2] == [("elevated", str(programs)), ("read", str(programs))]
    assert len(folders["elevated"]) == 1 and folders["acl"][str(programs)] == _as_protected(True)


@pytest.mark.parametrize("ending, error", [("declined", "cancelled"), ("failed", "couldn't make {folder}, the folder for everyone's apps, "
                                                                                  "with administrator rights")])
def test_an_everyone_folder_that_isnt_made_stops_the_install_before_anything_is_placed(folders, env, server, tmp_path, ending, error):
    """R15.2: declining the prompt cancels the action. And a script that couldn't do it is an
    error naming the folder. Either way nothing is placed and nothing is made: AppKata itself
    makes no Everyone folder. (One that is there has no prompt to decline: it is used or refused.)"""
    from appkata_core import install
    root, base = server
    programs = tmp_path / "Programs"
    folders["code"] = {"folder": 1223 if ending == "declined" else 1}
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    with pytest.raises(install.Cancelled if ending == "declined" else install.InstallError) as stopped:
        install.install(env, {**APP, "name": "Tool", "installVersion": "1.0"}, a, "zip", [a], portable=p)
    assert str(stopped.value) == error.format(folder=programs) and type(stopped.value) in (install.Cancelled, install.InstallError)
    (step,) = folders["started"]
    assert _held(step, folder=True)["folder"] == str(programs)
    assert folders["asked"] == [] and folders["acl"] == {} and not programs.exists() and env.all("SELECT url FROM installs") == []
    assert not os.path.exists(w.start_menu("everyone"))


def _asked_of_the_script(sddl: str) -> tuple:
    """A folder as the script with administrator rights makes it (its security descriptor, in
    Windows' own notation), in the words of _granted(): its owner, whether inherited permissions
    are off, and what it grants."""
    import re
    owner, flags, aces = re.fullmatch(r"O:(\w\w)G:\w\wD:(\w*)((?:\([^()]*\))+)", sddl).groups()
    who = {"BA": w.ADMINS, "SY": w.SYSTEM, "CO": w.CREATOR_OWNER, "BU": w.USERS}
    grants = []
    for kind, inherited, rights, _, _, sid in (ace.split(";") for ace in re.findall(r"\(([^()]*)\)", aces)):
        assert kind == "A"
        grants.append((who[sid], {"FA": "full control", "0x1200a9": "read and run", "0x4": "create folders"}[rights],
                       {"": ITSELF, "OICI": ALL, "OICIIO": BELOW}[inherited]))
    return who[owner], "P" in flags, sorted(grants)


def test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there(everyone_road, tmp_path, monkeypatch):
    """On any system: what the step is handed, and what its script's text does with it. On
    Windows itself (the test VM's session has administrator rights, so UAC doesn't ask) the
    script is run, and the folders it made are read back; and so is each folder that was
    there, which it leaves as it was (CR1, #793)."""
    import re
    said = _r15_4_3()
    assert ("The script makes `C:\\Programs` owned by Administrators, turns off inherited permissions and grants: Administrators and SYSTEM full "
            "control; Users read, run, and create folders (this folder only); CREATOR OWNER full control of subfolders. Folders above it that "
            "aren't there are made too, for Administrators and SYSTEM to change and Users to read and run.") in said
    assert ("The script of item 1 only makes `C:\\Programs`: it changes no folder that is already there, and with anything at that name it "
            "makes nothing.") in said
    programs = str(tmp_path / "shared" / "Programs")
    w.make_everyone_folder(programs, SIDS)
    (step,) = everyone_road["elevated"]
    v = _held(step, folder=True)
    # the folder, and the user's SIDs: whose "create folders" it looks for where it makes its first folder (#815's review, P1-1),
    # with those of the groups that only take rights away from the user, here none (read 3 of #815, R3-4)
    assert {k: v[k] for k in v if k not in ("script", "text")} == {"folder": programs, "who": WHO, "only": ""}
    told = _said("-EncodedCommand " + _encoded(w.everyone_folder_script(programs, SIDS, [w.ADMINS, GUESTS])))
    assert (told["who"], told["only"]) == (WHO, f"{w.ADMINS},{GUESTS}")
    script = v["script"]
    # what it sets is R15.4.3's item 1 and Administrators as the owner; a folder above is theirs to change and Users' to read
    assert _asked_of_the_script(w.EVERYONE_SDDL) == (w.ADMINS, True, _granted(True, ME))
    assert _asked_of_the_script(w.ABOVE_SDDL) == (w.ADMINS, True, _grants(_as_made_above()))
    assert _grants(_as_protected(True)) == _granted(True, ME) and w.acl_problem(_as_protected(True), OTHER, True) == ""
    steps = []
    for step in (                                               # each after the one before it: the question comes twice
        "if (-not (Fixed $folder)) { throw 'no fixed drive' }",     # on a disk fixed in the computer, before anything is opened (#800)
        "$names = $folder.Substring(3).Split('\\')", "{ throw 'no name' }",
        f"$own.SetSecurityDescriptorSddlForm('{w.EVERYONE_SDDL}', $parts)", f"$above.SetSecurityDescriptorSddlForm('{w.ABOVE_SDDL}', $parts)",
        # the way to it (#807; #780's review, B1-C1): the drive's root, then each folder above by its own name inside the one before,
        # opened as what it is, and one that isn't there made there, for Administrators and SYSTEM to change and Users to read
        "$in = Opened ([IntPtr]::Zero) ('\\??\\' + $folder.Substring(0, 3)) 7 $null", "$asked = $false",
        "$next = Opened ($in.DangerousGetHandle()) ($names[$i]) 3 $null", "if (-not $next) {",
        # before the first folder it makes, the folder it holds open is asked whether it gives the user "create folders" (#815's review, P1-1)
        "if (-not ($asked -or (Given $in))) { throw 'not given' }", "$asked = $true",
        "$next = Opened ($in.DangerousGetHandle()) ($names[$i]) 3 $above", "$in = $next",
        # the folder itself: made inside the folder above it, which is held open, with its owner and permissions as it is made, or not at all;
        # and asked the same first, where no folder above was made
        "if (-not ($asked -or (Given $in))) { throw 'not given' }", "[void](Opened ($in.DangerousGetHandle()) ($names[-1]) 3 $own)",
        "$code = 0", "} catch { }", "exit $code"):
        assert step in script[steps[-1] + 1 if steps else 0:], step
        steps.append(script.index(step, steps[-1] + 1 if steps else 0))
    assert steps == sorted(steps) and script.count("$code = ") == 2
    # every folder it makes comes after that question: the two calls that make one are the two above, each behind it
    assert [line.strip() for line in script.splitlines() if re.search(r"Opened .* \$(above|own)\)?$", line.strip())] == [
        "$next = Opened ($in.DangerousGetHandle()) ($names[$i]) 3 $above", "[void](Opened ($in.DangerousGetHandle()) ($names[-1]) 3 $own)"]
    assert script.count("if (-not ($asked -or (Given $in))) { throw 'not given' }") == 2 and script.count("$asked = ") == 2
    # and that is all it does with the folder (#793). No folder that is there is given an owner or permissions: nothing sets those of
    # anything, and the two descriptions it holds go only to the call that makes a folder. The folder itself is asked for by its name
    # once, to be made (`$own`), and never as one that is there. It names no account by its SID, and the SIDs it is told are the
    # user's, compared with those a folder's grants name: there is no owner it would take a folder from (#780's review, P1-1)
    for call in ("SetAccessControl", "GetAccessControl", "GetOwner", "SetOwner", "DirectoryInfo", "S-1-", "SetSecurity", "SetNamedSecurity", "NtSetSecurity"):
        # (OWNER RIGHTS, which `Given` reads an entry for as the folder's owner's, is the one SID in it, and is no account)
        assert call not in script.replace("SetSecurityDescriptorSddlForm(", "").replace(f"'{w.OWNER_RIGHTS}'", ""), call
    assert script.count(w.OWNER_RIGHTS) == 1 and w.OWNER_RIGHTS == "S-1-3-4"
    assert script.count("SetSecurityDescriptorSddlForm(") == 2 and script.count("$make.GetSecurityDescriptorBinaryForm()") == 1
    assert [line.strip() for line in script.splitlines() if "$names[-1]" in line] == ["[void](Opened ($in.DangerousGetHandle()) ($names[-1]) 3 $own)"]
    assert re.findall(r"\$(\w+) = V '", script) == ["folder", "who", "only"] and not re.search(r"\$me\b", script)
    # `Given`: the owner and the permissions of the folder that is held open, read from it (5: the owner, 1, and the DACL, 4) and from
    # no path, in their order, and the first entry that settles it does, as Windows reads them (read 3 of #815, R3-4): "create
    # folders" (4) denied to one of the SIDs it is told, the user's or a group's that only takes rights away from the user, or
    # granted for the folder itself (8: only for what is made in it) to one of the user's. A denial that names anyone else says
    # nothing. An entry for OWNER RIGHTS is read as one that names the folder's owner (read 5 of #815, L1), and a folder whose owner
    # isn't read gives nothing. `$who` and `$only` are used there alone
    given = script[script.index("    function Given($h) {"):script.index("    $in = Opened ([IntPtr]::Zero)")]
    assert [line.strip() for line in script.splitlines() if "$who" in line] == ["$who = V '@WHO@'".replace("@WHO@", w._b64(WHO)), "$sids = $who.Split(',')"]
    assert [line.strip() for line in script.splitlines() if "$only" in line and not line.strip().startswith("#")] == [
        "$only = V ''", "$takes = $sids + $only.Split(',')"]
    assert "$sids = $who.Split(',')" in given and script.count("NtQuerySecurityObject(") == 1 and "$folder" not in given and "$names" not in given
    assert "if ($k::NtQuerySecurityObject($h, 5, $sd, $size, $mem::AllocHGlobal(4)) -ne 0) { throw 'not read' }" in given
    entries = [line.strip() for line in given[given.index("$all = "):].splitlines()]
    assert entries == [
        "$all = [Security.AccessControl.RawSecurityDescriptor]::new($bytes, 0)",
        "if (-not $all.Owner) { throw 'not read' }",
        "foreach ($a in $all.DiscretionaryAcl) {",
        "if (($a -isnot [Security.AccessControl.CommonAce]) -or $a.IsCallback -or (([int]$a.AceFlags -band 8) -ne 0)) { continue }",
        "$named = $a.SecurityIdentifier.Value",
        "if ($named -eq 'S-1-3-4') { $named = $all.Owner.Value }",
        "if (([int]$a.AceQualifier -eq 1) -and (($a.AccessMask -band 0x50000004) -ne 0) -and ($takes -contains $named)) { return $false }",
        "if (([int]$a.AceQualifier -eq 0) -and (($a.AccessMask -band 4) -ne 0) -and ($sids -contains $named)) { return $true }",
        "}", "$false", "}"] and 0x50000004 == w._DENIES_FOLDERS and w.APPEND_DATA == 4
    assert given.count("SecurityIdentifier") == 1 and given.count("$named") == 5 and given.count(".Owner") == 2
    for code, error in ((1223, w.Declined), (1, OSError)):      # declined at the prompt, and a script that couldn't
        everyone_road["code"] = code
        with pytest.raises(error) as e:
            w.make_everyone_folder(programs, SIDS)
        assert code == 1223 or str(e.value) == f"couldn't make {programs}, the folder for everyone's apps, with administrator rights"
    if os.name != "nt":
        return
    monkeypatch.setattr(w, "shell_execute", SHELL_EXECUTE)       # Windows itself, from here
    monkeypatch.setattr(w, "powershell", POWERSHELL)
    monkeypatch.setattr(w, "asker_sid", ASKER_SID)          # (the stand-in road names a made-up account)
    monkeypatch.setattr(w, "secure_folder", SECURE_FOLDER)
    monkeypatch.setattr(w, "check_programs_folder", CHECK_PROGRAMS_FOLDER)
    me = _the_users_own(tmp_path)
    mine, _ = w.read_acl(str(tmp_path))
    who = w.user_sids(mine, me)                                 # the user's SIDs, as secure_folder() has them told: none of them gives
    held = w.admin_only_sids(mine, me)                          # something only with administrator rights, which this session may have
    assert w.makes_folders(mine, who) and me in who and not any(w.admin_only(sid) for sid in who) and set(who) | set(held) == {me, *mine["groups"]}
    # The groups that only take rights away from this session, from its own token: none of them is among the groups .NET tells of,
    # and Windows' own list of the session's groups has both (whoami, whose SIDs are the same in any language). With them the
    # folder is still this session's to make folders in, and Windows itself says so of it (read 3 of #815, R3-4 and R3-5)
    only = w.deny_only_sids()
    listed = set(re.findall(r"S-1-[0-9-]+", w.run_hidden(["whoami", "/groups", "/fo", "csv", "/nh"]).stdout))
    assert only == sorted(set(only)) and all(re.fullmatch(r"S-1-[0-9-]+", sid) for sid in only) and not set(only) & set(who)
    # whoami leaves one group out, which .NET tells of: the account's primary group where the computer is in no domain, None
    # (the computer's own SID, which the account's starts with, and 513). The first run on Windows after #815's read 3 failed
    # on it here: "Extra items in the left set: 'S-1-5-21-...-513'"
    none = me.rsplit("-", 1)[0] + "-513"
    assert set(only) <= listed and set(mine["groups"]) - {none} <= listed and listed
    assert w.makes_folders(mine, who, only) and w.makes_folders(mine, who, sorted({*only, *held})) and w.lets_make_folders(str(tmp_path)) is True
    with pytest.raises(OSError):
        w.lets_make_folders(str(tmp_path / "not there"))           # no folder to ask Windows of: no answer, and never a yes
    # (in _grants' own order, which is sorted: written in another, this list failed the first run on Windows that got this far)
    above = sorted([(w.ADMINS, "full control", ALL), (w.SYSTEM, "full control", ALL), (w.USERS, "read and run", ALL)])
    w.make_everyone_folder(programs, who, only)                      # neither it nor the folder above it is there
    for folder, grants, is_root in ((programs, _granted(True, me), True), (os.path.dirname(programs), above, False)):
        acl, _ = w.read_acl(folder)
        assert (acl["owner"], acl["protected"], _grants(acl)) == (w.ADMINS, True, grants), folder
        assert not is_root or w.acl_problem(acl, me, True) == ""
    w.secure_folder(programs, root=True)                        # and as it should be: used
    made = w.read_acl(programs)[0]

    def left_as_it_is(folder, problem):
        """A folder that is there and isn't as the script makes one (#793): AppKata refuses it with what to do, and the script,
        run all the same, makes nothing at its name and says it couldn't. Its owner, its permissions and what is in it stay."""
        before = w.read_acl(folder)[0], _tree(folder)
        with pytest.raises(PermissionError) as refused:
            w.secure_folder(folder, root=True)
        assert str(refused.value) == f"{folder} isn't safe for apps for everyone: {problem}; {NEVER_CHANGED}"
        with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
            w.make_everyone_folder(folder, who)
        assert (w.read_acl(folder)[0], _tree(folder)) == before
    with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
        w.make_everyone_folder(programs, who)                        # the one it made itself: made once, and never again
    assert w.read_acl(programs)[0] == made
    plain = str(tmp_path / "plain")                             # a folder as Windows makes one, inheriting what is above it, with a file in it
    os.mkdir(plain)
    (tmp_path / "plain" / "theirs.txt").write_text("theirs")
    problem = w.acl_problem(w.read_acl(plain)[0], me, True)
    assert problem != ""
    left_as_it_is(plain, problem)
    w.run_hidden(["icacls", programs, "/grant", f"*{w.AUTH_USERS}:(OI)(CI)M"])                 # Administrators', and loosened
    assert w.read_acl(programs)[0] != made
    left_as_it_is(programs, f"another account ({w.AUTH_USERS}) can change it")
    # a link, and a file, at the path: the script changes nothing and says it couldn't
    theirs, link, file = tmp_path / "theirs", str(tmp_path / "link"), tmp_path / "file"
    theirs.mkdir()
    file.write_text("a file")
    before = w.read_acl(str(theirs))[0]
    w.make_junction(str(theirs), link)
    for path in (link, str(file)):
        with pytest.raises(OSError):
            w.make_everyone_folder(path, who)
    assert w.read_acl(str(theirs))[0] == before and w.is_junction(link) and file.read_text() == "a file"
    # a junction where a folder above goes, as one put there while the prompt waited (#807), and a file there: nothing is opened
    # or made through either, whether the folders beyond are there or not (#780's review, B1-C1)
    for path in (os.path.join(link, "Programs"), os.path.join(link, "deeper", "Programs"), os.path.join(str(file), "Programs")):
        with pytest.raises(OSError):
            w.make_everyone_folder(path, who)
    assert os.listdir(theirs) == [] and w.read_acl(str(theirs))[0] == before and file.read_text() == "a file"
    os.mkdir(theirs / "Programs")                               # one that is there beyond the junction: left as it is
    inside = w.read_acl(str(theirs / "Programs"))[0]
    with pytest.raises(OSError):
        w.make_everyone_folder(os.path.join(link, "Programs"), who)
    assert w.read_acl(str(theirs / "Programs"))[0] == inside and os.listdir(theirs) == ["Programs"]
    w.remove_link(link)
    # a folder that doesn't give the user "create folders" (#815's review, P1-1), as Windows' own and an installer's are: Administrators'
    # and SYSTEM's to change, Users' to read. This session has administrator rights, so the script could make a folder in it, and by
    # its own question it doesn't: told the SIDs of a user who has answered no prompt, it makes nothing there, directly or under a
    # folder it would have to make first, and the folder is as it was. Told Administrators' among them, it does.
    closed = tmp_path / "closed"
    closed.mkdir()
    assert w.run_hidden(["icacls", str(closed), "/inheritance:r", "/grant:r", f"*{w.ADMINS}:(OI)(CI)F", f"*{w.SYSTEM}:(OI)(CI)F",
                         f"*{w.USERS}:(OI)(CI)RX"]).returncode == 0
    was, unprivileged = w.read_acl(str(closed))[0], sorted({me, w.USERS, w.AUTH_USERS})
    assert w.above_problem(was, me) == "" and not w.makes_folders(was, unprivileged)
    # Windows' own answer is for this session as it is: no for a user who has answered no prompt, yes with administrator rights,
    # as the test VM's session has. The permissions' answer is for the user without them, whatever the session has: no. So the
    # Everyone folder is refused there in either session (read 3 of #815, R3-3: with administrator rights it was made), in the
    # words of every such refusal. Asking made and changed nothing
    assert w.lets_make_folders(str(closed)) is (w.ADMINS in held) and not w.makes_folders(was, who, only)
    assert not w.makes_folders(was, who, sorted({*only, *held})) and os.listdir(closed) == [] and w.read_acl(str(closed))[0] == was
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(closed / "Programs"), root=True)
    assert str(refused.value) == f"{closed / 'Programs'} isn't safe for apps for everyone: the folder {closed} above it {w.NOT_YOURS_TO_MAKE_IN}"
    assert os.listdir(closed) == [] and w.read_acl(str(closed))[0] == was
    for path in (closed / "Programs", closed / "deeper" / "Programs"):
        with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
            w.make_everyone_folder(str(path), unprivileged)
        assert os.listdir(closed) == [] and w.read_acl(str(closed))[0] == was
    # the script goes by the SIDs it is told and by nothing of its own session: told Administrators' among the user's, which
    # AppKata never tells it (user_sids), it makes the folder
    w.make_everyone_folder(str(closed / "Programs"), sorted({*who, w.ADMINS}))
    assert w.acl_problem(w.read_acl(str(closed / "Programs"))[0], me, True) == "" and w.read_acl(str(closed))[0] == was
    # and a denial of it to a group of the session's counts, administrator rights or none: with "create folders" denied to every
    # signed-in account, Windows itself says no, the permissions read the same, and nothing is made, by the script or with a prompt
    denied = tmp_path / "denied"
    denied.mkdir()
    assert w.run_hidden(["icacls", str(denied), "/deny", f"*{w.AUTH_USERS}:(AD)"]).returncode == 0
    assert w.lets_make_folders(str(denied)) is False and not w.makes_folders(w.read_acl(str(denied))[0], who, only)
    with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
        w.make_everyone_folder(str(denied / "Programs"), who, only)
    assert os.listdir(denied) == []
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(denied / "Programs"), root=True)
    assert str(refused.value) == f"{denied / 'Programs'} isn't safe for apps for everyone: the folder {denied} above it {w.NOT_YOURS_TO_MAKE_IN}"
    # a denial that names another account says nothing of this session (read 3 of #815, R3-4: it was refused): with "create folders"
    # denied to Guests, which this session is not in, Windows says yes, the permissions read the same, and the folder is made, by
    # the script alone and through secure_folder(). Told that Guests only takes rights away from the user, the script makes nothing
    assert GUESTS not in who and GUESTS not in only and GUESTS not in listed
    others = tmp_path / "denied to Guests"
    others.mkdir()
    _the_users_own(others)
    assert w.run_hidden(["icacls", str(others), "/deny", f"*{GUESTS}:(AD)"]).returncode == 0
    theirs = w.read_acl(str(others))[0]
    assert any(r["type"] == "Deny" and r["sid"] == GUESTS and r["rights"] & w.APPEND_DATA for r in theirs["rules"])
    assert w.lets_make_folders(str(others)) is True and w.makes_folders(theirs, who, only)
    with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
        w.make_everyone_folder(str(others / "Refused"), who, [*only, GUESTS])
    assert os.listdir(others) == []
    w.make_everyone_folder(str(others / "By the script"), who, only)
    w.secure_folder(str(others / "Programs"), root=True)
    for made_there in ("By the script", "Programs"):
        assert w.acl_problem(w.read_acl(str(others / made_there))[0], me, True) == ""
    assert sorted(os.listdir(others)) == ["By the script", "Programs"] and w.read_acl(str(others))[0] == theirs


# ---------------------------------------------------------------- the script's own way to the Everyone folder (R15.4.3; CR1, #807; #780's review, B1-C1)
# How it slipped past: every refusal of a link was AppKata's own, asked before the prompt
# (link_problem), and the tests of the script gave it a link only where the folder itself goes.
# Nothing asked what the script meets on the way when the way has changed since AppKata looked:
# while the prompt waits (#807, found by reading), or between two of the script's own statements
# (B1-C1, found by reading in #780's review). The class is a script with administrator rights
# that does something at a path which it, or AppKata, looked at earlier: what was looked at has
# to be what is used. So the stand-in is given what a program of the user's does in each of
# those two moments (`waiting`, `racing`), the script's text is held to going by open folders
# alone (each use of the path it is told is listed, and no call that takes a path opens or
# makes a folder), and on Windows the script itself is run against a junction on the way
# (test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there).
def test_the_everyone_folders_script_follows_no_link_on_its_way_and_makes_a_folder_only_inside_one_it_holds_open(folders, tmp_path):
    """What the script is, by its text, and what comes of a link on its way, with the stand-in
    going as the script goes: a folder above swapped for a link while the prompt waits, whether
    a folder of the Everyone folder's name is beyond it or not, a folder put at that name
    meanwhile, and a link put where a folder is about to be made."""
    import shutil
    assert ("The script of item 1 runs after the UAC prompt, so it asks again itself, as it goes: from the drive's root down it opens each "
            "folder above `C:\\Programs` by that folder's own name, inside the folder before it, which it keeps open, and it follows no "
            "link: a folder above that is one stops it. A folder that isn't there it makes inside the folder it holds open, as a new "
            "folder or not at all: one that is at the name by then, a link too, stops it, and nothing is made through it.") in _r15_4_3()
    script = w.everyone_folder_script("C:\\Apps\\For everyone\\Programs", SIDS)
    body = script[script.index("\n$code = "):]
    # every use of the path it is told: the hold, the folders' names and the drive's root. The folder itself is made by its own name,
    # inside the folder above it, and is never asked for by its path (#793; #780's review, P1-2 and K1-2)
    assert [line.strip() for line in body.splitlines() if "$folder" in line] == [
        "if (-not (Fixed $folder)) { throw 'no fixed drive' }", "$names = $folder.Substring(3).Split('\\')",
        "$in = Opened ([IntPtr]::Zero) ('\\??\\' + $folder.Substring(0, 3)) 7 $null"]
    # nothing else takes a path: no folder is opened, asked for or made by one, and what is made is made by the call below alone
    assert "CreateDirectory" not in script and "[IO.Directory]::" not in script and "[IO.File]::" not in script and script.count("[IO.Path]::") == 1
    # a name is one folder's own: not empty, `.` or `..`, not one Windows would cut the end of, with no separator and no stream's colon in it
    assert "if ((-not $n) -or ($n.TrimEnd('. ') -cne $n) -or ($n.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0)) { throw 'no name' }" in script
    # Opened: inside the folder it is handed (RootDirectory), what is there (FILE_OPEN, 1) or, to make, only what isn't (FILE_CREATE, 2),
    # a directory (1) as what it is (FILE_OPEN_REPARSE_POINT, 0x200000); the link's mark is read from the open folder; and all are kept open.
    # It is opened to list, to go through, and to read its attributes and its permissions (0x20000, for `Given`): with no right to change it
    assert script.count("NtCreateFile(") == 1 and "$mem::WriteIntPtr($oa, $word, $in)" in script
    assert "$st = $k::NtCreateFile([ref]$got, 0x1200A1, $oa, $io, [IntPtr]::Zero, 0x80, $share, $new, 0x204021, [IntPtr]::Zero, 0)" in script
    assert 0x1200A1 == 0x100000 | 0x20000 | 0x80 | 0x20 | 0x1 and not 0x1200A1 & (w.WRITE_BITS | w.REPLACE_BITS)
    assert 0x204021 & 0x200000 and 0x204021 & 1 and "$new = 1 " in script and "if ($make) { $new = 2 }" in script and "$new = 3" not in script
    assert "if (-not $k::GetFileInformationByHandle($h, $info)) { throw 'not read' }" in script
    assert "if (($mem::ReadInt32($info) -band 0x400) -ne 0) { throw 'a link' }" in script and "$held.Add($h)" in script
    # and it is still Windows' own PowerShell calling .NET alone, with no cmdlet and nothing of the environment (_held)
    _held({"program": w.system_powershell(), "args": "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand "
           + _encoded(script), "elevate": True, "show": 0}, folder=True)

    def refused(path):
        """The install's check stops at the script, which did nothing: no folder it was to make is there."""
        del folders["asked"][:], folders["elevated"][:]
        with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
            w.secure_folder(str(path), root=True)
        assert len(folders["elevated"]) == 1 and ("elevated", str(path)) in folders["asked"] and folders["asked"][-1] == ("elevated", str(path))

    def swapped(folder, target):
        """What a program of the user's does to a folder of the user's own: another one, by a link, in its place."""
        def swap():
            shutil.rmtree(folder)
            _link(target, folder)
        return swap
    # while the prompt waits, a folder above becomes a link (#807): the Everyone folder isn't there yet, and nothing is made beyond the link
    theirs, shared = tmp_path / "theirs", tmp_path / "shared"
    theirs.mkdir(), shared.mkdir()
    folders["waiting"] = swapped(shared, theirs)
    refused(shared / "Programs")
    assert os.listdir(theirs) == [] and os.path.realpath(shared) == os.path.realpath(theirs)
    # ... and with a folder of the Everyone folder's name beyond the link: it is left as it is
    others, mine = tmp_path / "others", tmp_path / "mine"
    (others / "Programs").mkdir(parents=True), mine.mkdir()
    folders["acl"][str(others / "Programs")] = was = _as_made(OTHER)
    folders["waiting"] = swapped(mine, others)
    refused(mine / "Programs")
    assert folders["acl"] == {str(others / "Programs"): was} and _tree(others) == {"Programs": "a folder"}
    # while the prompt waits, a folder is put where the Everyone folder goes (#793): AppKata found none, the script was asked to make
    # one, and it makes nothing at a name that is taken and sets nothing on what is there
    late = tmp_path / "late" / "Programs"
    late.parent.mkdir()
    folders["waiting"] = late.mkdir
    refused(late)
    assert folders["acl"] == {str(others / "Programs"): was} and os.listdir(late) == []
    folders["waiting"] = lambda: None
    # between the script's look at a folder that isn't there and its making it, a link is put at the name (B1-C1): a folder above ...
    apps = tmp_path / "apps"
    apps.mkdir()
    folders["racing"] = lambda folder: _link(theirs, folder) if folder == str(apps / "x") else None
    refused(apps / "x" / "Programs")
    assert os.listdir(theirs) == [] and os.listdir(apps) == ["x"] and os.path.realpath(apps / "x") == os.path.realpath(theirs)
    # ... and the Everyone folder itself
    folders["racing"] = lambda folder: _link(theirs, folder) if folder == str(apps / "y" / "Programs") else None
    refused(apps / "y" / "Programs")
    assert os.listdir(theirs) == [] and os.listdir(apps / "y") == ["Programs"]
    assert os.path.realpath(apps / "y" / "Programs") == os.path.realpath(theirs)
    assert folders["acl"] == {str(others / "Programs"): was, str(apps / "y"): _as_made_above()}       # `y` was made, Administrators', and nothing else
    # with nothing in its way the same script makes them all
    folders["racing"] = lambda folder: None
    w.secure_folder(str(apps / "z" / "deeper" / "Programs"), root=True)
    assert folders["acl"][str(apps / "z" / "deeper" / "Programs")] == _as_protected(True) and folders["acl"][str(apps / "z")] == _as_made_above()


# ---------------------------------------------------------------- the folders above the Everyone folder (R15.4.3; CR1, #340)
# How it slipped past: R15.4.3 said "both folders", the code checked both, and every test put the
# Everyone folder in a folder of the test's own and asked about those two. That the folder is a
# setting, and so can be under a folder that is anyone's, was no test's case. The class is a check
# of a path that reads the last folder and takes the way there on trust (#338 was the links on
# that way; this is who may rename the folders on it): `folders` keeps which folders above were
# read, and the rule for one is a table of the folders Windows itself makes.
EVERYONE = "S-1-1-0"
MODIFY = 0x1301BF
# the root of the system drive as Windows sets it up: other accounts may make folders in it, and change what they made
SYSTEM_DRIVE = {"owner": w.TRUSTED_INSTALLER, "protected": True, "rules": [
    rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX), rule(w.AUTH_USERS, MODIFY, prop=2), rule(w.AUTH_USERS, w.APPEND_DATA, inh=0)]}
# a folder as Windows makes one on a data drive: it inherits Modify for every account that is signed in, on itself too
ON_A_DATA_DRIVE = {"owner": ME, "protected": False, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.AUTH_USERS, MODIFY), rule(w.USERS, RX)]}
REPLACED_BY = "can be renamed or replaced by another account (%s)"
# How it slipped past (the first run on Windows after #780): the table above_problem() was held to had the folders Windows makes,
# and none that grants by OWNER RIGHTS (S-1-3-4), which is no account: its grant is the folder's own owner's. Python makes a
# folder for its user alone so (`os.mkdir` with mode 0o700, since its fix of CVE-2024-4030), which is how pytest makes the tests'
# folders, and what is made in one inherits the grant: on Windows every install for everyone under a test's folder was refused,
# "can be renamed or replaced by another account (S-1-3-4)". Off Windows the folders' permissions are stand-ins, and no Windows
# run came between #780 and its merge. The class is a SID that names no account read as one: CREATOR OWNER has its rows, and
# OWNER RIGHTS has them now, here and in acl_problem()'s test; on Windows the folder is made, below.
PRIVATE = {"owner": w.ADMINS, "protected": True, "rules": [rule(w.OWNER_RIGHTS, FULL), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL)]}


@pytest.mark.parametrize("acl, problem", [
    (SYSTEM_DRIVE, ""),
    ({**SYSTEM_DRIVE, "protected": False}, ""),
    ({"owner": w.SYSTEM, "protected": True, "rules": [rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL), rule(w.USERS, RX), rule(EVERYONE, RX)]}, ""),
    ({"owner": ME, "protected": False, "rules": [rule(ME, FULL), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL)]}, ""),
    ({"owner": w.ADMINS, "protected": True, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX)]}, ""),
    (ON_A_DATA_DRIVE, REPLACED_BY % w.AUTH_USERS),
    ({**ON_A_DATA_DRIVE, "rules": [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.AUTH_USERS, MODIFY, prop=2), rule(w.USERS, RX)]}, ""),
    ({**ON_A_DATA_DRIVE, "rules": [rule(w.AUTH_USERS, MODIFY, kind="Deny"), rule(w.USERS, RX)]}, ""),
    ({**ON_A_DATA_DRIVE, "owner": OTHER}, "belongs to another account"),
    ({**SYSTEM_DRIVE, "owner": OTHER}, "belongs to another account"),
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(OTHER, MODIFY, inh=0)]}, REPLACED_BY % OTHER),
    # other accounts may make files and folders in it and write what they may; each right that renames it or replaces what is in it is refused
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.USERS, RX | 0x2 | 0x4 | 0x10 | 0x100)]}, ""),
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.USERS, 0x40, inh=0)]}, REPLACED_BY % w.USERS),          # delete subfolders and files
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.USERS, 0x10000)]}, REPLACED_BY % w.USERS),             # delete
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(EVERYONE, 0x40000)]}, REPLACED_BY % EVERYONE),           # change permissions
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(EVERYONE, 0x80000)]}, REPLACED_BY % EVERYONE),           # take ownership
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.CREATOR_OWNER, 0x10000000)]}, REPLACED_BY % w.CREATOR_OWNER),
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.CREATOR_OWNER, 0x10000000, prop=2)]}, ""),
    # a grant to OWNER RIGHTS is the folder's own owner's, whoever that is, and the owner is asked first (PRIVATE, above)
    (PRIVATE, ""),
    ({**PRIVATE, "owner": ME, "protected": False}, ""),
    ({**PRIVATE, "owner": OTHER}, "belongs to another account"),
    ({**PRIVATE, "rules": PRIVATE["rules"] + [rule(w.AUTH_USERS, MODIFY)]}, REPLACED_BY % w.AUTH_USERS),
], ids=["the system drive's root", "the same, inheriting", "C:\\Users", "the user's own folder", "one the script made", "a folder made on a data drive",
        "Modify only for what is made in it", "Modify denied", "another account's, on a data drive", "another account's", "Modify for one other account",
        "others may make files and folders in it", "delete subfolders and files", "delete", "change permissions", "take ownership",
        "full control for CREATOR OWNER", "the same, for what is made in it",
        "full control for OWNER RIGHTS, Administrators'", "the same, the user's and inherited", "the same, another account's",
        "the same, and Modify for every account"])
def test_which_folder_above_the_everyone_folder_is_relied_on_and_which_is_refused(acl, problem):
    assert w.above_problem(acl, ME) == problem
    # and it is not the rule for the Everyone folder itself: the system drive's root is no folder to put everyone's apps in
    assert w.acl_problem(SYSTEM_DRIVE, ME, True) != "" and w.above_problem(_as_made_above(), OTHER) == ""


@on_windows
def test_a_folder_that_grants_its_owner_by_owner_rights_is_relied_on_above_the_everyone_folder(tmp_path):
    """On Windows itself, in a session with administrator rights or without: a folder with the
    permissions Python gives one it makes for its user alone, set here by icacls so that it is so
    whatever Python does, and a folder made in it, which inherits them. Each is read as Windows
    has it, and relied on above an Everyone folder: its owner is this session's user or
    Administrators, and OWNER RIGHTS names nobody else."""
    private = tmp_path / "private"
    (private / "inside").mkdir(parents=True)
    done = w.run_hidden(["icacls", str(private), "/inheritance:r", "/grant:r", f"*{w.OWNER_RIGHTS}:(OI)(CI)F", f"*{w.SYSTEM}:(OI)(CI)F",
                         f"*{w.ADMINS}:(OI)(CI)F"])
    assert done.returncode == 0, done.stdout + done.stderr
    for folder, protected in ((private, True), (private / "inside", False)):
        acl, me = w.read_acl(str(folder))
        assert acl["protected"] is protected and acl["owner"] in (me, w.ADMINS)
        assert sorted((r["sid"], r["rights"], r["type"]) for r in acl["rules"]) == sorted((sid, FULL, "Allow") for sid in (w.OWNER_RIGHTS, w.SYSTEM, w.ADMINS))
        assert w.above_problem(acl, me) == "", folder
    assert w.above_refusal(str(private / "inside" / "Programs")) == ""


@on_windows
def test_on_windows_an_entry_for_owner_rights_gives_and_denies_create_folders_to_the_folders_owner(tmp_path):
    """On Windows itself (read 5 of #815, L1), in a session that may give a folder to Administrators, as the test VM's may: three
    folders with permissions set by icacls, and an owner set by it too, so that each is so whatever the session's own default is.
    The script is told the SIDs of a user who has answered no UAC prompt, and goes by those alone: it has administrator rights,
    so Windows would let it make a folder in each.

    The user's own, as Python makes one for its user alone (OWNER RIGHTS, SYSTEM and Administrators, and the user named nowhere):
    Windows lets the session make a folder in it, the permissions read the same, and the script, which reads the owner from the
    folder it holds open, makes one there. The same folder given to Administrators: it gives the user nothing, and the script
    makes nothing. And the user's own with "create folders" denied to OWNER RIGHTS before a grant to the user: Windows itself
    says no, the permissions read the same, and the script makes nothing."""
    me = w.read_acl(str(tmp_path))[1]
    who = sorted({me, w.USERS, w.AUTH_USERS})
    grants = [f"*{sid}:(OI)(CI)F" for sid in (w.OWNER_RIGHTS, w.SYSTEM, w.ADMINS)]

    def folder(name, owner, *more):
        at = tmp_path / name
        at.mkdir()
        for asked in (["/setowner", f"*{owner}"], ["/inheritance:r", "/grant:r", *grants], *more):
            done = w.run_hidden(["icacls", str(at), *asked])
            assert done.returncode == 0, (asked, done.stdout + done.stderr)
        acl = w.read_acl(str(at))[0]
        assert acl["owner"] == owner and acl["protected"] and w.above_problem(acl, me) == ""
        return at, acl

    def refused(at, acl):
        assert not w.makes_folders(acl, who) and not w.makes_folders(acl, who, w.deny_only_sids())
        for path in (at / "Programs", at / "deeper" / "Programs"):
            with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
                w.make_everyone_folder(str(path), who)
        assert os.listdir(at) == [] and w.read_acl(str(at))[0] == acl
    mine, acl = folder("mine", me)
    assert sorted((r["sid"], r["rights"], r["type"]) for r in acl["rules"]) == sorted((sid, FULL, "Allow") for sid in (w.OWNER_RIGHTS, w.SYSTEM, w.ADMINS))
    assert w.lets_make_folders(str(mine)) is True and w.makes_folders(acl, who) and w.makes_folders(acl, who, w.deny_only_sids())
    w.make_everyone_folder(str(mine / "deeper" / "Programs"), who)
    assert w.acl_problem(w.read_acl(str(mine / "deeper" / "Programs"))[0], me, True) == "" and w.read_acl(str(mine))[0] == acl
    refused(*folder("Administrators'", w.ADMINS))
    denied, acl = folder("denied", me, ["/grant", f"*{me}:(OI)(CI)F"], ["/deny", f"*{w.OWNER_RIGHTS}:(AD)"])
    assert [(r["sid"], r["type"]) for r in acl["rules"]][0] == (w.OWNER_RIGHTS, "Deny") and (me, "Allow") in [(r["sid"], r["type"]) for r in acl["rules"]]
    assert w.lets_make_folders(str(denied)) is False
    refused(denied, acl)


@pytest.mark.parametrize("which", ["the folder it is in", "a folder further up"])
@pytest.mark.parametrize("found", ["the Everyone folder isn't there", "the Everyone folder is there, and as it should be"])
def test_an_everyone_folder_under_a_folder_another_account_can_replace_is_refused_before_anything_is_made(folders, env, server, tmp_path, which, found):
    """#340's case, through the install: the Everyone folder is set to a folder under one that
    every account may rename. The install stops with an error naming that folder, before the
    Everyone folder is read or made and before Windows is asked for anything. With
    that folder no one else's to replace, the app installs, and every folder above was read, up
    to the root, at the install and again at the update."""
    from appkata_core import install
    said = _r15_4_3()
    assert "AppKata checks both folders and every folder above them, and a folder it refuses stops the install with an error naming the folder" in said
    assert ("Every folder above it, up to the root of its drive, is checked at each install for everyone: one that belongs to another account, "
            "or that another account may rename, delete, delete from, or set the permissions of, is refused, because that account could put a "
            "folder of its own in its place. The error names that folder and `C:\\Programs`.") in said
    assert "other accounts may make things in it: the root of the system drive as Windows sets it up passes" in said
    root, base = server
    shared = tmp_path / "shared"
    programs = shared / "Programs" if which == "the folder it is in" else shared / "apps" / "for everyone" / "Programs"
    if found.endswith("isn't there"):
        programs.parent.mkdir(parents=True)
    else:
        programs.mkdir(parents=True)
        folders["acl"][str(programs)] = _as_protected(True)
    folders["acl"][str(shared)] = ON_A_DATA_DRIVE
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    before = _tree(shared)
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    assert str(refused.value) == f"{programs} isn't safe for apps for everyone: the folder {shared} above it " + REPLACED_BY % w.AUTH_USERS
    up_to_shared = _above(programs)[:_above(programs).index(str(shared)) + 1]
    assert folders["above"] == [("read", folder) for folder in up_to_shared]            # the nearest first, as far as the one refused
    assert folders["asked"] == [] and folders["started"] == [] and _tree(shared) == before and env.all("SELECT url FROM installs") == []

    # the user's own, with every signed-in account's Modify taken off and the user's own rights left
    folders["acl"][str(shared)] = {**ON_A_DATA_DRIVE, "rules": [r for r in ON_A_DATA_DRIVE["rules"] if r["sid"] != w.AUTH_USERS] + [rule(ME, FULL)]}
    del folders["above"][:]
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    every = [("read", folder) for folder in _above(programs)]
    # an Everyone folder that is to be made has the folder it is made in read once more, for whose "create folders" it gives (P1-1)
    once_more = [("read", str(programs.parent))] if found.endswith("isn't there") else []
    assert folders["above"] == every + once_more and os.path.dirname(every[-1][1]) == every[-1][1] and len(every) > len(up_to_shared)
    assert os.path.isdir(os.path.join(rec["target"], "1.0")) and folders["acl"][str(programs)] == _as_protected(True)
    install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)             # at each install: its update too
    assert folders["above"] == every + once_more + every
    # and the same folder, loose again, stops the next update with nothing placed
    folders["acl"][str(shared)] = ON_A_DATA_DRIVE
    a3 = Asset(_plain_zip(root, "3.0"), f"{base}/tool-3.0-win-x64.zip")
    with pytest.raises(install.InstallError, match="isn't safe for apps for everyone: the folder .* above it can be renamed or replaced"):
        install.install(env, {**app, "installVersion": "3.0"}, a3, "zip", [a3], portable=p)
    assert not os.path.exists(os.path.join(rec["target"], "3.0")) and env.one("SELECT version FROM installs")["version"] == "2.0"


def test_the_folders_above_that_arent_there_are_made_by_the_script_and_one_that_cant_be_read_is_refused(folders, tmp_path, monkeypatch):
    """A folder above the Everyone folder that isn't there has no owner to read: the script with
    administrator rights makes it, Administrators', and the next install reads it as any other.
    One whose owner and permissions can't be read is refused, and named."""
    assert "A folder above that isn't there yet is made by the script of item 1." in _r15_4_3()
    programs = tmp_path / "new" / "deeper" / "Programs"
    w.secure_folder(str(programs), root=True)
    there = [("read", folder) for folder in _above(tmp_path / "new")]                             # only those that are there,
    assert folders["above"] == there + there[:1] and folders["given"] == [str(tmp_path)]            # and the nearest once more (P1-1)
    assert folders["asked"] == [("elevated", str(programs)), ("read", str(programs))]
    assert folders["acl"][str(tmp_path / "new")] == folders["acl"][str(tmp_path / "new" / "deeper")] == _as_made_above()
    del folders["above"][:], folders["asked"][:]
    folders["me"] = OTHER                                       # to any account, they are folders to rely on
    w.secure_folder(str(programs), root=True)
    assert folders["above"] == [("read", folder) for folder in _above(programs)] and folders["asked"] == [("read", str(programs))]
    read = w.read_acl

    def read_acl(path):
        if path == str(tmp_path / "new"):
            raise OSError(1, "Attempted to perform an unauthorized operation.")
        return read(path)
    monkeypatch.setattr(w, "read_acl", read_acl)
    del folders["asked"][:]
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(programs), root=True)
    assert str(refused.value) == (f"{programs} isn't safe for apps for everyone: the folder {tmp_path / 'new'} above it can't be checked "
                                  "(Attempted to perform an unauthorized operation.)")
    assert folders["asked"] == []


# ---------------------------------------------------------------- where the Everyone folder is made (R15.4.3; #815's review, P1-1)
# How it slipped past: #793's tests asked what the step does to a folder that is there, of each
# kind the setting can name (THERE), and #340's who can replace a folder above. Both took the
# folder the step makes for harmless wherever it goes: in every test the Everyone folder that
# wasn't there went into a folder of the user's own. Nothing asked what a new folder with item 1's
# permissions is inside a folder that only administrators can make things in, which #340's rule
# passes as a folder above: it is Administrators', and nobody can replace it. The class is a step
# with administrator rights that does, for a value of the user's side, what the user couldn't do
# there. Here its invariant (it makes a folder every account can make folders in only where the
# user could make a folder) is held over the folders Windows and installers make, each given by
# what it grants and under a name that says nothing (no folder is named in the code): through
# the install, through the script's stand-in alone, which asks by the code's own rule as the
# script asks (`folders`), with the folder closed while the prompt waits, and for a session that
# has administrator rights. On Windows the script itself is run against such a folder
# (test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there).
GENERIC_ALL, GENERIC_RX = 0x10000000, -0x60000000             # as .NET hands the two words Windows keeps for what is made in a folder
APP_PACKAGES, RESTRICTED_PACKAGES = "S-1-15-2-1", "S-1-15-2-2"


def _windows_own() -> dict:
    """`C:\\Program Files`, `C:\\Program Files (x86)` and `C:\\Windows` as Windows sets them up: the three have one owner and
    the same permissions. TrustedInstaller's; SYSTEM and Administrators may change them, Users and the Store's apps read and run."""
    return {"owner": w.TRUSTED_INSTALLER, "protected": True, "rules": [
        rule(w.TRUSTED_INSTALLER, FULL, inh=0), rule(w.TRUSTED_INSTALLER, GENERIC_ALL, inh=2, prop=2),
        rule(w.SYSTEM, MODIFY, inh=0), rule(w.SYSTEM, GENERIC_ALL, prop=2), rule(w.ADMINS, MODIFY, inh=0), rule(w.ADMINS, GENERIC_ALL, prop=2),
        rule(w.USERS, RX, inh=0), rule(w.USERS, GENERIC_RX, prop=2), rule(w.CREATOR_OWNER, GENERIC_ALL, prop=2),
        rule(APP_PACKAGES, RX, inh=0), rule(APP_PACKAGES, GENERIC_RX, prop=2),
        rule(RESTRICTED_PACKAGES, RX, inh=0), rule(RESTRICTED_PACKAGES, GENERIC_RX, prop=2)]}


# folders that don't give a user who has answered no UAC prompt "create folders": #340's rule passes each as a folder above
CLOSED = {
    "C:\\Program Files": _windows_own(),
    "C:\\Program Files (x86)": _windows_own(),
    "C:\\Windows": _windows_own(),
    "a folder that is TrustedInstaller's alone to change": {"owner": w.TRUSTED_INSTALLER, "protected": True, "rules": [
        rule(w.TRUSTED_INSTALLER, FULL), rule(w.SYSTEM, RX), rule(w.ADMINS, RX), rule(w.USERS, RX), rule(APP_PACKAGES, RX)]},
    # P1-1's own case: `C:\Program Files\<an app>`, inheriting what Program Files gives to what is made in it
    "an installer's folder in Program Files": {"owner": w.ADMINS, "protected": False, "rules": [
        rule(w.TRUSTED_INSTALLER, FULL, inh=2), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL), rule(w.USERS, RX), rule(w.CREATOR_OWNER, GENERIC_ALL, prop=2),
        rule(APP_PACKAGES, RX), rule(RESTRICTED_PACKAGES, RX)]},
    "a folder above that the script made": _as_made_above(),
}
# and folders that do
OPEN = {
    "the system drive's root": SYSTEM_DRIVE,
    "a folder of the user's own": {"owner": ME, "protected": False, "rules": [rule(ME, FULL), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL)]},
    "a folder as Windows makes one at that root": _as_made(),
}
NOT_YOURS_TO_MAKE_IN = ("doesn't let you make folders in it, and the folder for everyone's apps is made, with administrator rights, only where "
                        "you could make a folder yourself (choose another folder for everyone's apps in Settings)")
DENIED = "create folders is denied"


def _private(owner: str) -> dict:
    """A folder as Python makes one for its user alone (`os.mkdir` with mode 0o700, as pytest makes the tests' own): its owner's
    by a grant to OWNER RIGHTS, SYSTEM's and Administrators', with no grant that names the user."""
    return {"owner": owner, "protected": True, "rules": [rule(w.OWNER_RIGHTS, FULL), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL)]}


LOCAL_ADMIN = "S-1-5-114"                   # "a local account and member of Administrators"
BACKUP_OPERATORS, DOMAIN_ADMINS, DOMAIN_USERS = "S-1-5-32-551", "S-1-5-21-7-8-9-512", "S-1-5-21-7-8-9-513"
# (read 3 of #815, R3-3) the groups of a session with administrator rights, as Windows tells them, and the SIDs AppKata then looks for: the user's without them
ADMIN_GROUPS = [w.USERS, w.AUTH_USERS, w.ADMINS, LOCAL_ADMIN]
ELEVATED = w.user_sids({"groups": ADMIN_GROUPS}, ME)


@pytest.mark.parametrize("acl, who, given", [
    *[(acl, SIDS, False) for acl in CLOSED.values()],
    *[(acl, SIDS, True) for acl in OPEN.values()],
    # a grant gives it when it names the user or a group of the user's, and is for the folder itself
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(OTHER, FULL)]}, SIDS, False),
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(EVERYONE, MODIFY)]}, SIDS, False),      # a group Windows didn't count for the user
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(EVERYONE, MODIFY)]}, SIDS + [EVERYONE], True),
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(ME, FULL, prop=2)]}, SIDS, False),      # only for what is made in it
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(ME, w.APPEND_DATA, inh=0)]}, SIDS, True),
    ({**_windows_own(), "rules": _windows_own()["rules"] + [rule(ME, 0x2 | 0x10 | 0x100)]}, SIDS, False),      # files, and no folders
    ({"owner": ME, "protected": True, "rules": []}, SIDS, False),                                    # its owner, given nothing
    # a session that has administrator rights is given nothing by them (read 3 of #815, R3-3: Administrators was among its SIDs, so
    # it passed Program Files): its SIDs are the user's without the groups of administrators, as user_sids() hands them
    (_windows_own(), ELEVATED, False),
    (CLOSED["a folder that is TrustedInstaller's alone to change"], ELEVATED, False),
    (SYSTEM_DRIVE, ELEVATED, True),
    (_private(w.ADMINS), ELEVATED, False),               # and an owner that is such a group is nobody the user is
    # a denial of it counts where it names the user or a group of the user's, and stands before the grant; one of another right, or
    # only for what is made in the folder, doesn't. One that names another account says nothing of the user (read 3 of #815, R3-4: it
    # refused whoever it named). Administrators is another account's group for a user who isn't in it, and a group that only takes
    # rights away for an administrator who has answered no prompt: below, the same denials with that group told
    ({**SYSTEM_DRIVE, "rules": [rule(w.AUTH_USERS, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, False),
    ({**SYSTEM_DRIVE, "rules": [rule(ME, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, False),
    ({**SYSTEM_DRIVE, "rules": [rule(OTHER, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, True),
    ({**SYSTEM_DRIVE, "rules": [rule(w.ADMINS, 0x40000000, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, True),
    ({**SYSTEM_DRIVE, "rules": [rule(w.ADMINS, GENERIC_ALL, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, True),
    ({**SYSTEM_DRIVE, "rules": [rule(w.AUTH_USERS, 0x10000, kind="Deny")] + SYSTEM_DRIVE["rules"]}, SIDS, True),
    ({**SYSTEM_DRIVE, "rules": [rule(w.AUTH_USERS, MODIFY, kind="Deny", prop=2)] + SYSTEM_DRIVE["rules"]}, SIDS, True),
    # the entries count in their order, as Windows reads them: a grant before the denial gives it, a denial before the grant takes it
    ({**SYSTEM_DRIVE, "rules": SYSTEM_DRIVE["rules"] + [rule(w.AUTH_USERS, w.APPEND_DATA, kind="Deny")]}, SIDS, True),
    ({**SYSTEM_DRIVE, "rules": [rule(w.USERS, RX), rule(ME, w.APPEND_DATA, kind="Deny"), rule(w.AUTH_USERS, w.APPEND_DATA, inh=0)]}, SIDS, False),
    # an entry for OWNER RIGHTS is one that names the folder's owner (read 5 of #815, L1: it was read as nobody's): a grant gives it
    # to the user who owns the folder, as Python's own folder for its user alone does, and to nobody where another account or a
    # group that isn't the user's owns it; a denial takes it from the user who owns the folder, and says nothing of anyone else
    (_private(ME), SIDS, True),
    (_private(OTHER), SIDS, False),
    (_private(w.ADMINS), SIDS, False),
    ({**_private(ME), "rules": [rule(w.OWNER_RIGHTS, FULL, prop=2), rule(w.SYSTEM, FULL), rule(w.ADMINS, FULL)]}, SIDS, False),
    ({"owner": ME, "protected": True, "rules": [rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny"), rule(ME, FULL), rule(w.ADMINS, FULL)]}, SIDS, False),
    ({"owner": OTHER, "protected": True, "rules": [rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny"), rule(w.AUTH_USERS, MODIFY)]}, SIDS, True),
    ({"owner": ME, "protected": True, "rules": [rule(ME, FULL), rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny")]}, SIDS, True),
], ids=[*CLOSED, *OPEN, "full control for another account", "Modify for a group that isn't the user's", "the same, for one that is",
        "full control for the user, only for what is made in it", "create folders for the user, this folder only", "create files for the user",
        "the user's own, with no grant", "Program Files, with administrator rights", "TrustedInstaller's alone, with administrator rights",
        "the system drive's root, with administrator rights", "OWNER RIGHTS, the owner is Administrators, with administrator rights",
        "create folders denied to the user's group", "create folders denied to the user", "create folders denied to another account",
        "writing denied to Administrators", "everything denied to Administrators", "delete denied", "Modify denied only for what is made in it",
        "a grant before the denial", "a denial before the grant",
        "OWNER RIGHTS, the owner is the user", "OWNER RIGHTS, the owner is another account", "OWNER RIGHTS, the owner is Administrators",
        "OWNER RIGHTS, only for what is made in it", "create folders denied to OWNER RIGHTS, the owner is the user",
        "create folders denied to OWNER RIGHTS, the owner is another account", "a grant to the user before a denial to OWNER RIGHTS"])
def test_which_folder_gives_the_user_create_folders(acl, who, given):
    assert w.makes_folders(acl, who) is given
    # told a group that only takes rights away from the user, a denial that names it counts, and a grant that names it gives nothing
    # (a denial to OWNER RIGHTS names the folder's owner)
    named = {acl["owner"] if r["sid"] == w.OWNER_RIGHTS else r["sid"]
             for r in acl["rules"] if r["type"] == "Deny" and not r["prop"] & 2 and r["rights"] & w._DENIES_FOLDERS}
    assert w.makes_folders(acl, who, [w.ADMINS]) is (given and (w.ADMINS in who or w.ADMINS not in named))
    assert w.makes_folders(acl, who, [GUESTS, OTHER]) is (given and OTHER not in named)
    assert not w.makes_folders({**acl, "rules": [rule(w.ADMINS, FULL)]}, [ME], [w.ADMINS])
    assert w.above_problem(acl, ME) == "" or acl["rules"][-1]["sid"] in (OTHER, EVERYONE) or acl["owner"] == OTHER     # #340's rule says nothing of it
    # a folder whose owner wasn't read gives nothing, by any entry: the script stops there too ('not read')
    assert not w.makes_folders({k: acl[k] for k in acl if k != "owner"}, who) and not w.makes_folders({**acl, "owner": ""}, who)
    # whose SIDs those are: the user's own and the groups Windows counts for the user, as read_acl() hands them, in one order
    assert w.user_sids({"groups": [w.USERS, w.AUTH_USERS]}, ME) == SIDS == sorted(SIDS) and w.user_sids({}, ME) == [ME]
    assert w.user_sids({"groups": [w.USERS, ME, w.USERS]}, ME) == sorted([ME, w.USERS]) and w.NOT_YOURS_TO_MAKE_IN == NOT_YOURS_TO_MAKE_IN
    assert ELEVATED == SIDS and w.ADMINS not in who


# ---------------------------------------------------------------- "without administrator rights" (R15.4.3; read 3 of #815, R3-3)
# How it slipped past: P1-1's rule was "the user could make a folder there", asked of the session AppKata runs in, and its table
# had the case as a pass: "Program Files, with administrator rights". An AppKata started with administrator rights (Run as
# administrator, or on a computer with UAC turned off) has Administrators among its SIDs, so it made a folder for every
# account inside one only administrators can make things in, by a setting any program of the user's can write. The class is a
# rule about the user answered by the rights of the session, which can be more than the user's. So the rule names whose
# rights count: the user's without the groups that give something only with administrator rights, in one place
# (admin_only), and every session's SIDs are held to it here, the stand-in's sessions on the `folders` road and, on Windows,
# the test VM's own, which has those rights.


@pytest.mark.parametrize("sid, only_with_them", [
    (w.ADMINS, True), (LOCAL_ADMIN, True), (w.SYSTEM, True), (w.TRUSTED_INSTALLER, True),
    # the operators' groups of the computer, and a domain's administrators' groups, by the last number of the SID
    *[(f"S-1-5-32-{n}", True) for n in (547, 548, 549, 550, 551, 554, 556, 569)],
    *[(f"S-1-5-21-7-8-9-{n}", True) for n in (498, 512, 516, 517, 518, 519, 520, 521, 553)],
    # and those that give a user what they give without them: the account itself (the built-in Administrator's too, whose rights are
    # its group's), Users, Guests, Remote Desktop Users, every signed-in account, everyone, a domain's users, "a local account"
    (ME, False), (OTHER, False), ("S-1-5-21-7-8-9-500", False), (w.USERS, False), ("S-1-5-32-546", False), ("S-1-5-32-555", False),
    (w.AUTH_USERS, False), ("S-1-1-0", False), (DOMAIN_USERS, False), ("S-1-5-113", False), ("S-1-5-4", False), (w.CREATOR_OWNER, False),
    (w.OWNER_RIGHTS, False), ("S-1-5-21-7-8-9-5120", False), ("S-1-5-21-7-8-512", False), ("S-1-5-32-5440", False), ("", False), (None, False),
])
def test_which_sids_give_something_only_with_administrator_rights(sid, only_with_them):
    assert w.admin_only(sid) is only_with_them
    # the SIDs a grant can name to give the user something have none of them, the account's own least of all (AppKata run as SYSTEM);
    # each is among those a denial can name instead, as a group that only takes rights away from the user is
    session = {"groups": [w.USERS, sid, w.AUTH_USERS] if sid else [w.USERS, w.AUTH_USERS]}
    assert w.user_sids(session, ME) == sorted({ME, w.USERS, w.AUTH_USERS} | ({sid} if sid and not only_with_them else set()))
    assert w.admin_only_sids(session, ME) == ([sid] if only_with_them else [])
    if sid:
        assert (sid in w.user_sids({"groups": [w.USERS]}, sid)) is (not only_with_them)
        assert w.admin_only_sids({"groups": [w.USERS]}, sid) == ([sid] if only_with_them else [])
    assert w.admin_only_sids({}, ME) == [] and w.admin_only_sids({"groups": [w.ADMINS, LOCAL_ADMIN, w.ADMINS]}, ME) == [LOCAL_ADMIN, w.ADMINS]


@pytest.mark.parametrize("groups", [ADMIN_GROUPS, [w.USERS, w.AUTH_USERS, BACKUP_OPERATORS], [DOMAIN_USERS, w.USERS, w.AUTH_USERS, DOMAIN_ADMINS, w.ADMINS]],
                         ids=["an administrator of the computer", "a backup operator", "a domain's administrator"])
def test_an_appkata_with_administrator_rights_makes_the_everyone_folder_only_where_the_user_could_without_them(folders, tmp_path, groups):
    """R3-3's case, through secure_folder(): the session has administrator rights, so Windows lets it make a folder anywhere an
    administrator can. Inside a folder only administrators can make things in, the Everyone folder is refused all the same,
    with no prompt and nothing made, in the words every such refusal has. Where the user is given "create folders" without
    those rights it is made, and the script is told the user's SIDs without the administrators' groups, which it is told
    among those that only take rights away: a denial that names one still counts."""
    said = _r15_4_3()
    assert ("And the folder has to give the user that right without administrator rights: AppKata reads its permissions too, and counts "
            "for the user none of the groups that give something only with administrator rights (SYSTEM and TrustedInstaller, which are never "
            "a user's, and those Windows itself keeps out of an administrator's session until a UAC prompt is answered: Administrators, "
            "the operators' groups and a domain's administrators' groups). So an AppKata that runs with administrator rights, or on a computer with UAC turned off, makes "
            "no `C:\\Programs` in a folder that only administrators can make things in. Both have to say yes.") in said
    folders["groups"] = groups
    mine = sorted({ME, *groups} - {w.ADMINS, LOCAL_ADMIN, BACKUP_OPERATORS, DOMAIN_ADMINS})
    theirs = sorted({*groups} & {w.ADMINS, LOCAL_ADMIN, BACKUP_OPERATORS, DOMAIN_ADMINS})
    held = theirs[0]                                            # one of the session's groups that give something only with those rights
    closed = {
        **CLOSED,
        "a folder that is that group's to make folders in": {
            "owner": w.ADMINS, "protected": True, "rules": [rule(w.ADMINS, FULL), rule(held, RX | w.APPEND_DATA), rule(w.USERS, RX)]},
        "Administrators' own, by OWNER RIGHTS": _private(w.ADMINS),
        "the system drive's root, with create folders denied to that group": {
            **SYSTEM_DRIVE, "rules": [rule(held, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]},
    }
    for n, (which, shape) in enumerate(closed.items()):
        top = tmp_path / f"closed {n}"
        top.mkdir()
        folders["acl"][str(top)] = shape
        del folders["windows"][:]
        with pytest.raises(PermissionError) as refused:
            w.secure_folder(str(top / "Programs"), root=True)
        assert str(refused.value) == f"{top / 'Programs'} isn't safe for apps for everyone: the folder {top} above it {NOT_YOURS_TO_MAKE_IN}", which
        assert (folders["elevated"], folders["started"], folders["given"], _tree(top)) == ([], [], [], {}), which
        assert folders["windows"] == [(str(top), 0)], which
    # Windows itself would have let this session: that is what the rule no longer goes by alone
    assert _windows_lets(_windows_own(), ME, groups) is _windows_lets(_private(w.ADMINS), ME, groups) is (w.ADMINS in groups)
    assert _windows_lets(closed["a folder that is that group's to make folders in"], ME, groups)
    for n, (which, shape) in enumerate(OPEN.items()):
        top = tmp_path / f"open {n}"
        top.mkdir()
        folders["acl"][str(top)] = shape
        del folders["elevated"][:], folders["given"][:]
        w.secure_folder(str(top / "Programs"), root=True)
        v = _held(folders["elevated"][-1], folder=True)
        assert {k: v[k] for k in v if k not in ("script", "text")} == {"folder": str(top / "Programs"), "who": ",".join(mine), "only": ",".join(theirs)}, which
        assert len(folders["elevated"]) == 1 and folders["given"] == [str(top)] and folders["acl"][str(top / "Programs")] == _as_protected(True)
    # and with a group that only takes rights away from the session beside them, both are told
    folders["deny_only"] = [GUESTS, theirs[-1]]
    top = tmp_path / "open again"
    top.mkdir()
    folders["acl"][str(top)] = SYSTEM_DRIVE
    w.secure_folder(str(top / "Programs"), root=True)
    assert _held(folders["elevated"][-1], folder=True)["only"] == ",".join(sorted({GUESTS, *theirs}))


def _for_everyone_to_make_folders_in(folders: dict) -> list:
    """Each folder the road knows that every account can make folders in: Users are given "create folders" in it."""
    return sorted(p for p, acl in folders["acl"].items()
                  if any(r["sid"] == w.USERS and r["type"] == "Allow" and not r["prop"] & 2 and r["rights"] & 4 for r in acl["rules"]))


@pytest.mark.parametrize("where", ["directly in it", "under folders in it that aren't there"])
@pytest.mark.parametrize("closed", list(CLOSED))
def test_an_everyone_folder_is_refused_with_no_prompt_where_the_user_couldnt_make_a_folder(folders, env, server, tmp_path, closed, where):
    """P1-1's case, through the install: the Everyone setting names a folder that isn't there,
    inside one that only administrators can make things in. The install stops with an error that
    names that folder and says what to do, and Windows is asked for nothing: no prompt. The
    script itself, run all the same, asks the folder it holds open and makes nothing. And a folder
    that was the user's to make folders in when AppKata asked, and is closed by the time the
    prompt is answered, stops the script too. With another folder chosen, the app installs there."""
    from appkata_core import install
    said = _r15_4_3()
    assert ("`C:\\Programs` is made only where the user could make a folder too, without administrator rights. Item 1 lets every account make "
            "folders in it, and it is a setting: made inside a folder that only administrators can make things in (one under `C:\\Program Files`, say), it would open "
            "that folder to every account, by the user's own UAC prompt. So when `C:\\Programs` isn't there, the nearest folder above it "
            "that is there has to let the user make a folder in it, as the root of the system drive does as Windows sets it up.") in said
    assert ("A folder that fails either is refused, with no UAC prompt: the error names that folder and `C:\\Programs`, says that the folder \"doesn't "
            "let you make folders in it\", and says to choose another folder for everyone's apps in Settings (R11.1.4). No folder is named "
            "in this rule: Windows' own folders and an installer's are refused by what they grant.") in said
    assert ("so the script refuses only a folder that changed while the UAC prompt waited: one that did stops it, and nothing is made. "
            "A `C:\\Programs` that is there is not asked this, because nothing is made.") in said
    root, base = server
    top = tmp_path / "somewhere"                                # its name says nothing: what it grants is all that is read
    (top / "bin").mkdir(parents=True)
    (top / "bin" / "theirs.exe").write_text("theirs")
    folders["acl"][str(top)] = shape = CLOSED[closed]
    assert w.above_problem(shape, ME) == "" and w.link_problem(str(top)) == ""          # every check there was passes it
    programs = top / "Programs" if where == "directly in it" else top / "plugins" / "more" / "Programs"
    refusal = f"{programs} isn't safe for apps for everyone: the folder {top} above it {NOT_YOURS_TO_MAKE_IN}"
    before = _tree(top)

    def nothing_done():
        return (folders["asked"], folders["started"], folders["given"], folders["acl"], _tree(top)) == ([], [], [], {str(top): shape}, before)
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(str(programs), root=True)
    assert str(refused.value) == refusal and type(refused.value) is PermissionError and nothing_done()
    # Windows was asked of that folder, with nothing started, and said no: the folder's permissions were not read for it after that
    assert folders["windows"] == [(str(top), 0)] and folders["above"][0] == ("read", str(top)) and folders["above"].count(("read", str(top))) == 1
    assert '"doesn\'t let you make folders in it"' in said and NOT_YOURS_TO_MAKE_IN.startswith("doesn't let you make folders in it, ")
    # through the install: its own error, nothing placed, and Windows asked for nothing
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    with pytest.raises(install.InstallError) as stopped:
        install.install(env, app, a, "zip", [a], portable=install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir=""))
    assert str(stopped.value) == refusal and nothing_done()
    assert env.all("SELECT url FROM installs") == [] and not os.path.exists(w.start_menu("everyone"))
    # the script, whatever AppKata asked first: told the user's SIDs, it asks the folder it holds open before it makes one, and makes none
    with pytest.raises(OSError) as couldnt:
        w.make_everyone_folder(str(programs), SIDS)
    assert str(couldnt.value) == f"couldn't make {programs}, the folder for everyone's apps, with administrator rights"
    assert len(folders["elevated"]) == 1 and folders["given"] == [str(top)] and folders["acl"] == {str(top): shape} and _tree(top) == before
    # while the prompt waits: the folder was the user's to make folders in when AppKata asked, and is this one when the script runs
    del folders["asked"][:], folders["started"][:], folders["elevated"][:], folders["given"][:]
    folders["acl"][str(top)] = OPEN["a folder of the user's own"]
    folders["waiting"] = lambda: folders["acl"].update({str(top): shape})
    with pytest.raises(OSError) as couldnt:
        w.secure_folder(str(programs), root=True)
    assert str(couldnt.value) == f"couldn't make {programs}, the folder for everyone's apps, with administrator rights"
    assert len(folders["elevated"]) == 1 and folders["given"] == [str(top)] and folders["acl"] == {str(top): shape} and _tree(top) == before
    assert _for_everyone_to_make_folders_in(folders) == []
    folders["waiting"] = lambda: None
    del folders["asked"][:], folders["started"][:], folders["elevated"][:], folders["given"][:]
    # another folder chosen, as the error says: made, with the one prompt, and the first one still as it was
    chosen = tmp_path / "Programs"
    rec = install.install(env, app, a, "zip", [a], portable=install.Portable(folder_everyone=str(chosen), scope="everyone", app_menu=False, command_dir=""))
    assert os.path.dirname(rec["target"]) == str(chosen) and folders["asked"][:2] == [("elevated", str(chosen)), ("read", str(chosen))]
    assert len(folders["elevated"]) == 1 and folders["given"] == [str(tmp_path)] and folders["acl"][str(chosen)] == _as_protected(True)
    assert folders["acl"][str(top)] is shape and _tree(top) == before


@pytest.mark.parametrize("session", ["a user who has answered no prompt", "a session with administrator rights"])
@pytest.mark.parametrize("where", ["directly in it", "under folders in it that aren't there"])
@pytest.mark.parametrize("there", [*CLOSED, *OPEN])
def test_the_step_with_administrator_rights_makes_a_folder_for_everyone_only_where_the_user_could_make_one(folders, tmp_path, there, where, session):
    """The invariant, over every kind of folder and both sessions: the script alone, and then
    AppKata's own check, which refuses with no prompt exactly where the script would make
    nothing. A folder every account can make folders in comes to be only where the user is given
    "create folders" already, and a folder that is there is never asked: it is used as it is."""
    shape = {**CLOSED, **OPEN}[there]
    folders["groups"] = [w.USERS, w.AUTH_USERS] + ([w.ADMINS, LOCAL_ADMIN] if session.endswith("administrator rights") else [])
    who = w.user_sids({"groups": folders["groups"]}, ME)
    # whether the user could make a folder there without administrator rights, read here from the grants alone (no folder above
    # denies anything): in a session that has them too (read 3 of #815, R3-3), whose SIDs are the user's without Administrators
    could = any(r["type"] == "Allow" and r["sid"] in SIDS and not r["prop"] & 2 and r["rights"] & 4 for r in shape["rules"])
    assert could == (there in OPEN) and who == SIDS
    top = tmp_path / "somewhere"
    top.mkdir()
    folders["acl"][str(top)] = shape
    programs = top / "Programs" if where == "directly in it" else top / "plugins" / "more" / "Programs"
    opened = [str(top)] if _for_everyone_to_make_folders_in(folders) else []           # none is every account's to make folders in by Users' own grant
    assert opened == []
    try:
        w.make_everyone_folder(str(programs), who)              # the script alone, whatever AppKata asked first
        made = True
    except OSError:
        made = False
    assert made == could and folders["given"] == [str(top)] and _for_everyone_to_make_folders_in(folders) == ([str(programs)] if could else [])
    assert could or (_tree(top) == {} and folders["acl"] == {str(top): shape})
    if made:                                                    # as it was, for AppKata's own check
        import shutil
        shutil.rmtree(top / (programs.relative_to(top).parts[0]))
    del folders["asked"][:], folders["elevated"][:], folders["given"][:], folders["above"][:]
    try:
        w.secure_folder(str(programs), root=True)
        used = True
    except PermissionError as refused:
        used = False
        assert str(refused) == f"{programs} isn't safe for apps for everyone: the folder {top} above it {NOT_YOURS_TO_MAKE_IN}"
    assert used == could and len(folders["elevated"]) == could and folders["given"] == ([str(top)] if could else [])
    assert _for_everyone_to_make_folders_in(folders) == ([str(programs)] if could else [])
    if not could:
        return
    # the folder is there now, and as it should be: used by this account and by another, with no prompt and nothing asked of the folder
    # it is in but who can replace it, whatever that folder gives them (one the script made above gives a user no "create folders").
    # (Under a folder of this account's own, another account is refused for whose that folder is: #340's rule.)
    for me in (ME, OTHER) if shape["owner"] != ME else (ME,):
        folders["me"], folders["groups"] = me, [w.USERS, w.AUTH_USERS]
        del folders["asked"][:], folders["given"][:]
        w.secure_folder(str(programs), root=True)
        assert folders["asked"] == [("read", str(programs))] and len(folders["elevated"]) == 1 and folders["given"] == []


# ---------------------------------------------------------------- Windows itself says whether the user could make a folder (R15.4.3; read 3 of #815, R3-4 and R3-5)
# How it slipped past: P1-1's rule was AppKata's own reading of the folder's permissions, and its table gave a denial one answer
# whoever it named: the groups .NET tells of leave out those that only take rights away from the user, so no denial could be read
# as somebody else's. A folder that gives the user "create folders" and denies it to Guests, or to one other account, was refused
# (R3-4), though the user could make a folder there. And a reading of the plain entries sees neither a label nor an entry with a
# condition, so a folder Windows lets the user write nothing in passed, with the prompt (R3-5). The class is a rule of Windows'
# restated in AppKata's own words, which then answers for fewer cases than Windows does. Here the question is Windows' to
# answer, before the prompt, and the table gives each kind of folder with Windows' answer beside the permissions' own: who is
# denied (the user, a group of the user's, a group that only takes rights away, another account), in which order, and what the
# permissions don't show. The script still reads the permissions of the folder it holds open (it has administrator rights, so
# Windows would let it), now in their order and with a denial counted only where it names the user's: AppKata reads them the
# same way before the prompt, so a prompt is never followed by the script's own refusal of a folder that didn't change.
GUESTS = "S-1-5-32-546"
_OPEN_TO_ME = [rule(w.ADMINS, FULL), rule(w.SYSTEM, FULL), rule(w.USERS, RX), rule(ME, w.APPEND_DATA, inh=0)]
MAKES = {
    # the folder the Everyone folder would be made in, and the groups that only take rights away from the user → whether it is made
    "an allow to the user": ({"owner": w.ADMINS, "protected": True, "rules": _OPEN_TO_ME}, [], True),
    "a deny to the user": ({**SYSTEM_DRIVE, "rules": [rule(ME, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [], False),
    "a deny to a group of the user's": ({**SYSTEM_DRIVE, "rules": [rule(w.AUTH_USERS, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [], False),
    "a deny to a group that only takes rights away from the user": (
        {**SYSTEM_DRIVE, "rules": [rule(w.ADMINS, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [w.ADMINS], False),
    "the same deny, for a user who isn't in that group": (
        {**SYSTEM_DRIVE, "rules": [rule(w.ADMINS, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [], True),
    "a deny to another account": ({**SYSTEM_DRIVE, "rules": [rule(OTHER, w.APPEND_DATA, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [], True),
    "a deny to Guests": ({**SYSTEM_DRIVE, "rules": [rule(GUESTS, MODIFY, kind="Deny")] + SYSTEM_DRIVE["rules"]}, [], True),
    "a folder only administrators can write": (_windows_own(), [], False),
    "a grant of the folder's own before a denial it inherits": (
        {"owner": w.ADMINS, "protected": False, "rules": _OPEN_TO_ME + [rule(w.AUTH_USERS, w.APPEND_DATA, kind="Deny")]}, [], True),
    "a denial before the grant": (
        {"owner": w.ADMINS, "protected": False, "rules": [rule(w.AUTH_USERS, w.APPEND_DATA, kind="Deny")] + _OPEN_TO_ME}, [], False),
    # an entry for OWNER RIGHTS names the folder's owner (read 5 of #815, L1): the user's own folder that gives it so was refused,
    # though Windows let the user make a folder there
    "a grant to OWNER RIGHTS, in the user's own folder": (_private(ME), [], True),
    "the same, in Administrators' folder": (_private(w.ADMINS), [], False),
    "the same, in Administrators' folder, a group that only takes rights away from the user": (_private(w.ADMINS), [w.ADMINS], False),
    "a deny to OWNER RIGHTS, in the user's own folder": (
        {"owner": ME, "protected": True, "rules": [rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny")] + _OPEN_TO_ME}, [], False),
    "a deny to OWNER RIGHTS, in Administrators' folder": (
        {"owner": w.ADMINS, "protected": True, "rules": [rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny")] + _OPEN_TO_ME}, [], True),
    "the same deny, where Administrators only takes rights away from the user": (
        {"owner": w.ADMINS, "protected": True, "rules": [rule(w.OWNER_RIGHTS, w.APPEND_DATA, kind="Deny")] + _OPEN_TO_ME}, [w.ADMINS], False),
    # what the permissions don't show (R3-5): they give the user "create folders", and Windows lets the user make nothing there
    "a label the session is below": ({**SYSTEM_DRIVE, "label": "high: no write up"}, [], False),
    "a denial with a condition": ({**SYSTEM_DRIVE, "conditional": "deny create folders"}, [], False),
}


@pytest.mark.parametrize("case", list(MAKES))
def test_windows_itself_is_asked_before_the_prompt_whether_the_user_could_make_a_folder(folders, tmp_path, case):
    shape, deny_only, could = MAKES[case]
    said = _r15_4_3()
    assert ("So when `C:\\Programs` isn't there, the nearest folder above it that is there has to let the user make a folder in it, as the "
            "root of the system drive does as Windows sets it up. Windows itself is asked, before the UAC prompt: AppKata opens that folder "
            "for the right to make a folder in it (\"create folders\") and nothing else, in its own session, so every rule Windows applies "
            "counts. A denial of it counts where it names the user or a group of the user's, and not where it names another account.") in said
    assert ("The script of item 1 runs with administrator rights, so Windows would let it: before the first folder it makes, it reads the "
            "permissions of the folder it holds open instead, in their order, for a grant of \"create folders\" to the user or to a "
            "group of the user's, with no denial of it to them before it. A grant or a denial to the folder's owner as such (OWNER RIGHTS) "
            "is read as one that names whoever owns the folder, so one whose owner is Administrators gives the user nothing by it. "
            "AppKata reads them the same way before the prompt, so the script "
            "refuses only a folder that changed while the UAC prompt waited: one that did stops it, and nothing is made.") in said
    folders["deny_only"] = deny_only
    top = tmp_path / "somewhere"
    top.mkdir()
    folders["acl"][str(top)] = shape
    assert w.above_problem(shape, ME) == ""                     # every check there was passes it
    programs = top / "Programs"
    if could:
        w.secure_folder(str(programs), root=True)
        v = _held(folders["elevated"][-1], folder=True)       # the one prompt, and what its script was told of the user
        assert {k: v[k] for k in v if k not in ("script", "text")} == {"folder": str(programs), "who": WHO, "only": ",".join(deny_only)}
        assert len(folders["elevated"]) == 1 and folders["given"] == [str(top)] and folders["acl"][str(programs)] == _as_protected(True)
    else:
        with pytest.raises(PermissionError) as refused:
            w.secure_folder(str(programs), root=True)
        assert str(refused.value) == f"{programs} isn't safe for apps for everyone: the folder {top} above it {NOT_YOURS_TO_MAKE_IN}"
        assert (folders["elevated"], folders["started"], folders["given"], _tree(top)) == ([], [], [], {})      # no prompt, and nothing made
    assert folders["windows"] == [(str(top), 0)]                # Windows was asked of that folder, once, before anything was started
    if set(shape) & set(WINDOWS_ALONE):
        return                                                  # the script reads the permissions alone: Windows' answer is what refuses these
    # the script alone, whatever AppKata asked first: by the permissions of the folder it holds open, it makes a folder exactly there
    del folders["elevated"][:], folders["given"][:]
    try:
        w.make_everyone_folder(str(top / "more" / "Programs"), SIDS, deny_only)
        made = True
    except OSError:
        made = False
    assert made == could and folders["given"] == [str(top)] and os.path.isdir(top / "more") == could


# ---------------------------------------------------------------- what the folders grant (R15.4.3's items 1 and 2; CR1, #367)
# How it slipped past: the test on Windows asked acl_problem() of the two folders, which says who
# else can change a folder and nothing of what the folder must grant: one that Users can't read,
# or that lost Administrators' full control, passes it. The class is a rule with two halves (who
# may not, who must) tested by the half the code checks itself. _granted() is the other half in
# R15.4.3's words, and three things are held to it: what protect() asks of icacls for an app's
# folder, and what the script with administrator rights sets on the Everyone folder (since #343:
# test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there),
# on any
# system; the stand-in the tests above use; and on Windows what read_acl() finds on both folders
# after an install (test_portable_zip_for_everyone).
ALL, BELOW, ITSELF = "this folder, subfolders and files", "subfolders and files only", "this folder only"


def _granted(root: bool, me: str) -> list:
    """What R15.4.3 says a folder for everyone grants: item 1 for the Everyone folder, item 2 for an app's."""
    if root:
        return sorted([(w.ADMINS, "full control", ALL), (w.SYSTEM, "full control", ALL), (w.USERS, "read and run", ALL),
                       (w.USERS, "create folders", ITSELF), (w.CREATOR_OWNER, "full control", BELOW)])
    return sorted([(me, "full control", ALL), (w.ADMINS, "full control", ALL), (w.SYSTEM, "full control", ALL), (w.USERS, "read and run", ALL)])


def _grants(acl: dict) -> list:
    """A folder's rules, as read_acl() returns them, in the same words: who, what, and on what.
    Synchronize comes with every grant and isn't counted; full control of what is made later can
    be kept as the generic right (0x10000000) and is the same grant."""
    out = []
    for r in acl["rules"]:
        rights = int(r["rights"]) & 0xFFFFFFFF & ~0x100000
        what = {0x0F01FF: "full control", 0x10000000: "full control", 0x0200A9: "read and run", w.APPEND_DATA: "create folders"}.get(rights, hex(rights))
        on = {(3, 0): ALL, (3, 2): BELOW, (0, 0): ITSELF}.get((r["inh"], r["prop"]), f"inherited as {r['inh']}, {r['prop']}")
        out.append((r["sid"], what if r["type"] == "Allow" else f"{r['type']}: {what}", on))
    return sorted(out)


def _asked_of_icacls(grant: str) -> tuple:
    """One of icacls' `/grant` words, `*<SID>:(OI)(CI)(IO)F`, in the same words."""
    import re
    sid, words = re.fullmatch(r"\*(S-[0-9-]+):((?:\([A-Z]+\))*[A-Z]*)", grant).groups()
    *flags, right = re.findall(r"[A-Z]+", words)
    return (sid, {"F": "full control", "RX": "read and run", "AD": "create folders"}[right],
            {(): ITSELF, ("OI", "CI"): ALL, ("OI", "CI", "IO"): BELOW}[tuple(flags)])


def test_an_apps_folder_for_everyone_is_given_the_grants_r15_4_3_names_and_no_other(monkeypatch):
    import subprocess
    said = _r15_4_3()
    assert ("turns off inherited permissions and grants: Administrators and SYSTEM full control; Users read, run, and create folders "
            "(this folder only); CREATOR OWNER full control of subfolders.") in said
    assert "It grants the installing user, Administrators and SYSTEM full control, and Users read and run." in said
    ran, path = [], "C:\\Programs\\tool"
    found = {**_as_protected(False), "rules": _as_protected(False)["rules"] + [rule(w.AUTH_USERS, 0x1301BF), rule(OTHER, FULL), rule(OTHER, RX, inh=0)]}

    def run_hidden(cmd, **kw):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(w, "run_hidden", run_hidden)
    monkeypatch.setattr(w, "read_acl", lambda folder: (found, ME))
    w.protect(path, ME)
    (program, folder, inheritance, replace, *grants), remove = ran
    assert [program, folder, inheritance, replace] == ["icacls", path, "/inheritance:r", "/grant:r"]         # inherited permissions off
    assert sorted(_asked_of_icacls(g) for g in grants) == _granted(False, ME) and len(grants) == 4
    assert remove == ["icacls", path, "/remove", f"*{w.AUTH_USERS}", f"*{OTHER}"]         # whoever else had a rule of its own there
    for root in (True, False):
        # the stand-in of the tests above is held to the same, and nobody else can change a folder that grants just this
        assert _grants(_as_protected(root)) == _granted(root, ME) and w.acl_problem(_as_protected(root), ME, root) == ""
        loose = {**_as_protected(root), "rules": _as_protected(root)["rules"] + [rule(w.AUTH_USERS, 0x1301BF)]}
        assert _grants(loose) != _granted(root, ME)
        as_windows_keeps_it = {**_as_protected(root), "rules": [{**r, "rights": {FULL: 0x10000000 if r["prop"] else FULL}.get(r["rights"], r["rights"] | 0x100000)}
                                                                for r in _as_protected(root)["rules"]]}
        assert _grants(as_windows_keeps_it) == _granted(root, ME)
        for lost in range(len(_as_protected(root)["rules"])):   # and a folder that lost any one grant isn't taken for it
            rules = [r for i, r in enumerate(_as_protected(root)["rules"]) if i != lost]
            assert _grants({"rules": rules}) != _granted(root, ME)


# ---------------------------------------------------------------- a disk fixed in this computer (R15.4.3; CR1, #800)
# How it slipped past (found by reading, in this unit's batch 4): every test put the Everyone folder
# in the test's own folder, on the computer's disk. #338 asked what is on the way to the folder
# (links) and #340 who may replace the folders above it; where the path starts was taken for
# granted, and it is a setting: `\\server\share\Programs` was read by AppKata as the user, then
# opened by the script as whoever answered the UAC prompt. The class is a path out of AppKata's own
# data (a setting, an install's record) that a script with administrator rights does something
# with. So every value each such script is told is listed here as a path or as none, a script
# that is told a new one fails until it is listed, and each path's first use in its script is the
# hold. The rule itself is a table of the forms Windows has for a path.
NO_LETTER = "its path starts at no drive's letter (it names a server, or starts with \\\\), and apps for everyone go on a disk that is fixed in this computer"
NOT_FIXED = "%s is %s, and apps for everyone go on a disk that is fixed in this computer"
HOLD = "function Fixed([string]$p) { [regex]::IsMatch($p, '^[A-Za-z]:\\\\') -and ([IO.DriveInfo]::new($p.Substring(0, 3)).DriveType -eq [IO.DriveType]::Fixed) }"


@pytest.mark.parametrize("path, kind, problem", [
    ("C:\\Programs", 3, ""),
    ("d:/Apps/For everyone", 3, ""),
    ("E:\\", 3, ""),
    # a server, however it is written, and every other path that starts with two separators: Windows isn't asked about any of them
    ("\\\\server\\share\\Programs", None, NO_LETTER),
    ("//server/share/Programs", None, NO_LETTER),
    ("\\\\localhost\\C$\\Programs", None, NO_LETTER),
    ("\\\\?\\UNC\\server\\share\\Programs", None, NO_LETTER),
    ("\\\\?\\C:\\Programs", None, NO_LETTER),
    ("\\\\.\\C:\\Programs", None, NO_LETTER),
    ("\\\\?\\GLOBALROOT\\Device\\Mup\\server\\share\\Programs", None, NO_LETTER),
    ("\\\\?\\Volume{4c1b02c1-d990-11dc-99ae-806e6f6e6963}\\Programs", None, NO_LETTER),
    # a path that isn't whole
    ("C:Programs", None, NO_LETTER), ("Programs", None, NO_LETTER), ("\\Programs", None, NO_LETTER), ("", None, NO_LETTER),
    # a drive by its letter that is no disk fixed in the computer
    ("Z:\\Programs", 4, NOT_FIXED % ("Z:\\", "a network drive")),
    ("e:\\Programs", 2, NOT_FIXED % ("E:\\", "a removable drive")),
    ("F:\\Programs", 5, NOT_FIXED % ("F:\\", "a CD or DVD drive")),
    ("R:\\Programs", 6, NOT_FIXED % ("R:\\", "a RAM disk")),
    ("Q:\\Programs", 1, NOT_FIXED % ("Q:\\", "no drive that is there")),
    ("Y:\\Programs", 0, NOT_FIXED % ("Y:\\", "a drive Windows can tell nothing of")),
])
def test_a_folder_for_everyone_is_on_a_disk_fixed_in_this_computer_by_its_drives_letter(monkeypatch, path, kind, problem):
    """R15.4.3's rule for where a folder for everyone's apps may be, as drive_problem() has it:
    the path's own text, then what Windows says of the drive (GetDriveTypeW, a stand-in here)."""
    import ctypes
    said = _r15_4_3()
    assert ("Both folders are on a disk that Windows reports as fixed in this computer, named by its drive's letter (`C:\\Programs`).") in said
    assert ("So a folder on a server (`\\\\server\\share\\Programs`, or a network drive by its letter), on a removable drive, a CD or a RAM disk, "
            "or whose path starts with `\\\\` in any other form (`\\\\?\\C:\\Programs`), is refused before anything else is asked of it: before it "
            "is checked or made, and before a script with administrator rights is told its path.") in said
    asked = []

    def GetDriveTypeW(root):
        asked.append(root)
        return kind
    kernel32 = type("kernel32", (), {"GetDriveTypeW": staticmethod(GetDriveTypeW)})
    monkeypatch.setattr(ctypes, "windll", type("windll", (), {"kernel32": kernel32}), raising=False)
    assert w.drive_problem(path) == problem
    assert asked == ([] if kind is None else [path[0].upper() + ":\\"])         # Windows is told a drive's root, and no more of the path
    assert w.DRIVE_FIXED == 3 and (kind is None) == (w.drive_root(path) == "")


@pytest.mark.parametrize("kind, what", [(4, "a network drive"), (2, "a removable drive"), (1, "no drive that is there")])
@pytest.mark.parametrize("found", ["the Everyone folder isn't there", "the Everyone folder is there, and as it should be"])
def test_an_everyone_folder_on_no_fixed_disk_is_refused_before_anything_of_it_is_read_made_or_asked_of_windows(folders, env, server, tmp_path,
                                                                                                              monkeypatch, found, kind, what):
    """#800's case, through the install: the setting names a folder on a drive that is no disk
    fixed in the computer. The install stops with an error naming the folder and the drive: no
    folder's owner or permissions are read, none above it, nothing is made, and Windows is
    asked for nothing with administrator rights. An app that is installed there is not updated
    either, and stays as it was. And a path that names a server, or starts with `\\\\` in another
    form, is refused the same way for either folder, with nothing made anywhere."""
    from appkata_core import install
    root, base = server
    programs = tmp_path / "Programs"
    if not found.endswith("isn't there"):
        programs.mkdir()
        folders["acl"][str(programs)] = _as_protected(True)
    drive = w.drive_root(str(programs))
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="")
    app = {**APP, "name": "Tool"}
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    folders["drives"][drive] = kind

    def left():
        return _tree(programs) if programs.exists() else None, os.path.exists(w.start_menu("everyone"))
    before = left()
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    assert str(refused.value) == f"{programs} isn't safe for apps for everyone: " + NOT_FIXED % (drive, what)
    assert folders["asked"] == [] and folders["above"] == [] and folders["started"] == []
    assert left() == before and env.all("SELECT url FROM installs") == []
    # the drive a fixed disk: installed; and when it no longer is one, the update stops before anything is placed
    del folders["drives"][drive]
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=p)
    assert os.path.isdir(os.path.join(rec["target"], "1.0"))
    folders["drives"][drive] = kind
    del folders["asked"][:], folders["above"][:], folders["started"][:]
    before = left()
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=p)
    assert str(refused.value) == f"{programs} isn't safe for apps for everyone: " + NOT_FIXED % (drive, what)
    assert folders["asked"] == [] and folders["above"] == [] and folders["started"] == []
    assert left() == before and before[1] and env.one("SELECT version FROM installs")["version"] == "1.0"
    # an app's folder alone on such a drive (its record names it): refused by its own name, after the Everyone folder passed
    del folders["drives"][drive]
    elsewhere = "Z:\\Programs\\tool"
    folders["drives"]["Z:\\"] = kind
    with pytest.raises(PermissionError) as refused:
        w.secure_folder(elsewhere, root=False, recorded=True)
    assert str(refused.value) == f"{elsewhere} isn't safe for apps for everyone: " + NOT_FIXED % ("Z:\\", what)
    # and a path that starts at no drive's letter, for either folder: nothing is read or asked, and nothing made where AppKata runs
    monkeypatch.chdir(tmp_path)
    before = sorted(os.listdir(tmp_path))
    del folders["asked"][:], folders["above"][:], folders["started"][:]
    for form in ("\\\\server\\share\\Programs", "\\\\?\\UNC\\server\\share\\Programs", "\\\\?\\C:\\Programs", "\\\\.\\C:\\Programs"):
        for as_root, path in ((True, form), (False, form + "\\tool")):
            for recorded in (False, True)[:1 if as_root else 2]:
                with pytest.raises(PermissionError) as refused:
                    w.secure_folder(path, root=as_root, recorded=recorded)
                assert str(refused.value) == f"{path} isn't safe for apps for everyone: {NO_LETTER}"
    assert folders["asked"] == [] and folders["above"] == [] and folders["started"] == [] and sorted(os.listdir(tmp_path)) == before


def test_each_script_with_administrator_rights_holds_every_path_it_is_told_to_a_fixed_disk_before_it_does_anything_with_one(everyone_road, tmp_path,
                                                                                                                           monkeypatch, caplog):
    """The class (above): the three scripts AppKata has Windows elevate, each value they are told
    listed as a path or as none, and each path's first use the hold, which is one text in both
    scripts that are told a path. Then what the callers make of a script that refused, with the
    stand-ins answering as the scripts do. On Windows itself the scripts are run: a folder named
    through the computer's own share or as a device is made by neither, nor a shortcut to a
    program named so."""
    import logging
    import re
    import reqdocs
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    assert ("The scripts that run with administrator rights (item 1's, and the shortcut's of R15.5) ask the same themselves of every path "
            "they are told, before they do anything with one.") in _r15_4_3()
    assert ("The program's path and the app's folder are each held to a disk fixed in this computer by the script too (R15.4.3, item 3): it "
            "makes no shortcut to a program anywhere else, and leaves one whose app's folder is anywhere else."
            ) in re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    scripts = {"the installer's": w.elevated_script("setup.exe", "0" * 64, 1, "/S", True, 1, 2, 3),
               "the all-users shortcut's": w.all_users_script("Tool.lnk", "C:\\Programs\\tool\\tool.exe", "A tool", "C:\\Programs\\tool"),
               "the Everyone folder's": w.everyone_folder_script("C:\\Programs", SIDS)}
    paths, no_paths = {"folder", "target", "in"}, {"want", "name", "argl", "desc", "who", "only"}
    told = {which: re.findall(r"\$(\w+) = V '", script) for which, script in scripts.items()}
    assert told == {"the installer's": ["want", "name", "argl"], "the all-users shortcut's": ["name", "target", "desc", "in"],
                    "the Everyone folder's": ["folder", "who", "only"]}
    for which, script in scripts.items():
        assert set(told[which]) <= paths | no_paths, which        # a value new to a script: is it a path?
        assert script.count(HOLD) == (1 if paths & set(told[which]) else 0) and script.count("function Fixed(") == script.count(HOLD), which
        body = script[script.index("\n$code = "):]               # after the values are read
        for value in paths & set(told[which]):
            first = re.search(r"\$" + value + r"\b", body)
            assert body[first.start() - len("(Fixed "):first.end() + 1] == f"(Fixed ${value})", (which, value)
            line = body[body.rindex("\n", 0, first.start()) + 1:body.index("\n", first.start())]
            assert line.strip().startswith("if (") and line.rstrip().endswith("{ throw 'no fixed drive' }") or "{ throw 'not the apps' }" in line
    # the shortcut's script: a program anywhere else is refused whole, before the Start menu is asked for; an app's folder
    # anywhere else makes a shortcut that is at the name another's, which is left (NOT_OURS), and nothing above it is opened
    script = scripts["the all-users shortcut's"]
    order = [script.index(step) for step in (
        "if (-not (Fixed $target) -and $target) { throw 'no fixed drive' }", MENU_STEP,
        "if ([IO.File]::Exists($dest)) {", f"$code = {w.NOT_OURS}", "if ((-not $starts) -or (-not (Fixed $in))) { throw 'not the apps' }",
        "$app = [IO.DirectoryInfo]::new([IO.Path]::GetFullPath($in))", "$top.Exists", "$s.TargetPath = $target")]
    assert order == sorted(order)

    # what the callers make of it (the stand-ins hold a path as the scripts do, by `drives`)
    programs, menu = tmp_path / "Programs", w.start_menu("everyone")
    app = programs / "tool"
    app.mkdir(parents=True)
    lnk = os.path.join(menu, "Tool.lnk")
    drive = w.drive_root(str(tmp_path))
    w.make_shortcut(lnk, str(app / "tool.exe"), elevate=True, folder=str(app))
    everyone_road["drives"][drive] = 4
    with pytest.raises(OSError, match="couldn't make .*, the folder for everyone's apps, with administrator rights"):
        w.make_everyone_folder(str(tmp_path / "Elsewhere"), SIDS)
    assert not os.path.lexists(tmp_path / "Elsewhere")
    other = os.path.join(menu, "Other.lnk")
    with pytest.raises(OSError, match="couldn't add the shortcut to the all-users Start menu"):
        w.make_shortcut(other, str(app / "tool.exe"), elevate=True, folder=str(app))
    assert not os.path.exists(other)
    assert w.remove_shortcut(lnk, elevate=True, folder=str(app)) == 0 and os.path.exists(lnk)      # left, and said in the App log
    assert f"{lnk} wasn't removed: by what the step with administrator rights found" in caplog.text
    del everyone_road["drives"][drive]
    assert w.remove_shortcut(lnk, elevate=True, folder=str(app)) == 0 and not os.path.exists(lnk)
    if os.name != "nt":
        return
    monkeypatch.setattr(w, "shell_execute", SHELL_EXECUTE)       # Windows itself, from here
    monkeypatch.setattr(w, "powershell", POWERSHELL)
    monkeypatch.setattr(w, "asker_sid", ASKER_SID)          # (the stand-in road names a made-up account)
    monkeypatch.setattr(w, "secure_folder", SECURE_FOLDER)
    monkeypatch.setattr(w, "check_programs_folder", CHECK_PROGRAMS_FOLDER)
    monkeypatch.setattr(w, "all_users_programs", ALL_USERS_PROGRAMS)
    monkeypatch.setattr(w, "drive_root", DRIVE_ROOT)
    monkeypatch.setattr(w, "drive_type", DRIVE_TYPE)
    local = str(tmp_path / "By another name")
    letter, rest = os.path.splitdrive(local)
    assert w.drive_type(w.drive_root(local)) == w.DRIVE_FIXED and w.drive_problem(local) == ""
    unused = next(c + ":\\" for c in "QRSTUVWXYZ" if not os.path.exists(c + ":\\"))
    assert w.drive_type(unused) == 1
    forms = [f"\\\\localhost\\{letter[0]}$" + rest, f"\\\\127.0.0.1\\{letter[0]}$" + rest, f"\\\\?\\UNC\\localhost\\{letter[0]}$" + rest,
             "\\\\?\\" + local, "\\\\.\\" + local, unused + "Programs"]
    who = w.user_sids(*w.read_acl(str(tmp_path)))
    for form in forms:                                          # the computer's own disk by other names, and a drive that isn't there
        assert w.drive_problem(form) != "", form
        assert w.run_script_elevated(w.everyone_folder_script(form, who)) == 1, form     # the script itself, whatever AppKata asked first
        with pytest.raises(PermissionError, match="isn't safe for apps for everyone: "):
            w.secure_folder(form, root=True)
        assert not os.path.lexists(local), form
    name = f"AppKata test {os.getpid()} fixed.lnk"
    try:
        ping = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "PING.EXE")
        for form in (f"\\\\localhost\\{os.path.splitdrive(ping)[0][0]}$" + os.path.splitdrive(ping)[1], "\\\\?\\" + ping):
            assert w.run_script_elevated(w.all_users_script(name, form, folder=os.path.dirname(ping))) == 1, form
            assert not os.path.exists(os.path.join(w.start_menu("everyone"), name)), form
    finally:
        if os.path.exists(os.path.join(w.start_menu("everyone"), name)):
            os.remove(os.path.join(w.start_menu("everyone"), name))


# ---------------------------------------------------------------- the all-users shortcut at an update (R15.4.2, R15.5; CR1, #799)
# How it slipped past (found by a scratch run, in this unit's batch 4): the test of an update on
# Windows asked that the shortcut is there after it, under a comment that it "points through
# `current`: unchanged", with an archive whose folder is named after its version: the shortcut had
# been written again, to another path. Off Windows the roads were asked what an install and an
# uninstall have Windows elevate (#225's test), never what an update does; and #347's test of a
# declined prompt at an update got its prompt from this fault. The class is R15.4.2's cell read
# as what it is, a list of the actions that may ask for administrator rights: here every action on
# an installed app (an update, another, a kept version made current again, an uninstall) is asked
# what it has Windows elevate, for each way a version's program gets a path of its own.
@pytest.mark.parametrize("cause", ["the archive's folder is named after its version", "the stable name is off", "the app updates itself"])
def test_an_update_leaves_the_all_users_shortcut_as_it_is_and_asks_for_no_administrator_rights(folders, env, server, tmp_path, cause):
    """An app for everyone is installed, updated twice, taken back to a kept version, updated to
    a version whose program has another name, and uninstalled. Windows is asked for
    administrator rights at the install (the folder, the shortcut), for the one update that
    changes the program's name, and at the uninstall: no other step asks, and the shortcut's
    file is the one that was made, starting the current version's program through `run`."""
    import re
    import reqdocs
    from appkata_core import install
    said = re.sub(r"\s+", " ", reqdocs.item("R15.5"))
    assert ("The all-users shortcut starts the program through `run`, a second junction in the app's folder, which leads to the folder the "
            "program is in (`C:\\Programs\\<app>\\run\\<Program>.exe`), whatever the stable name option says. At an update, and when a kept "
            "version is made current again, AppKata points `run` at that version's program, which takes no rights, so the shortcut stays as "
            "it was made and no update asks for administrator rights for it (R15.4.2): not when the archive's own folder is named after its "
            "version, not with the stable name off, and not for an app that updates itself. Only a version whose program has another file "
            "name has the shortcut made again, with a prompt.") in said
    assert ("It is made at install. The all-users shortcut doesn't change on updates (below). The user's own is written again, which takes "
            "no rights, when an update changes the program's path") in said
    assert ("The all-users Start menu; UAC at install and uninstall, and when a version's program has another file name (R15.5)"
            ) in re.sub(r"\s+", " ", reqdocs.item("R15.4.2"))
    assert "and on Windows the link the shortcut of an app for Everyone starts it through, R15.5" in re.sub(r"\s+", " ", reqdocs.item("R4.3.1"))
    root, base = server
    programs = tmp_path / "Programs"
    p = install.Portable(folder_everyone=str(programs), scope="everyone", app_menu=True, command_dir="", stable_name=cause != "the stable name is off")
    app = {**APP, "name": "Tool", **({"autoUpdate": True} if cause == "the app updates itself" else {})}
    lnk = os.path.join(w.start_menu("everyone"), "Tool.lnk")

    def asked(action):
        """What Windows was asked to run with administrator rights for one action ("folder" or "shortcut", in order), and what the action returned."""
        before = len(folders["elevated"])
        done = action()
        assert folders["started"] == folders["elevated"]        # and nothing else was started
        return ["folder" if "folder" in _said(step["args"]) else "shortcut" for step in folders["elevated"][before:]], done

    def put(version, program="tool.exe", portable=p):
        a = Asset(_plain_zip(root, version, program), f"{base}/tool-{version}-win-x64.zip")
        return install.install(env, {**app, "installVersion": version}, a, "zip", [a], portable=portable)

    def shortcut():
        """The shortcut's own file: the path it starts, and when and as which file it was written."""
        with open(lnk, encoding="utf-8") as f:
            return f.read(), os.stat(lnk).st_mtime_ns, os.stat(lnk).st_ino

    steps, rec = asked(lambda: put("1.0"))
    assert steps == ["folder", "shortcut"]
    run = os.path.join(rec["target"], "run")
    start, made = os.path.join(run, "tool.exe"), shortcut()
    assert rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": start}] and made[0] == start
    assert (os.path.islink(run) or w.is_junction(run)) and run in rec["links"]
    assert (os.path.lexists(os.path.join(rec["target"], "current"))) is (cause == "the archive's folder is named after its version")
    first = os.path.realpath(start)
    assert first == os.path.realpath(os.path.join(rec["target"], rec["current"]["exec"])) and os.path.isfile(first) and "tool-1.0" in first
    for version in ("2.0", "3.0"):
        steps, rec = asked(lambda: put(version))
        assert steps == [], version                             # an update: Windows is asked for nothing,
        assert shortcut() == made and rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": start}]         # the shortcut is the file it was,
        now = os.path.realpath(start)                           # and the path it holds leads to this version's program, which is elsewhere
        assert now == os.path.realpath(os.path.join(rec["target"], rec["current"]["exec"])) and os.path.isfile(now) and f"tool-{version}" in now
    if cause != "the app updates itself":                       # a kept version made current again (R4.3.1.5): the same
        steps, rec = asked(lambda: install.switch_to(env, app, "2.0", p))
        assert steps == [] and shortcut() == made and "tool-2.0" in os.path.realpath(start) and rec["shortcuts"][0]["target"] == start
    # the one update that has the shortcut made again: its program has another file name
    steps, rec = asked(lambda: put("4.0", "tool4.exe"))
    renamed = os.path.join(run, "tool4.exe")
    assert steps == ["shortcut"] and shortcut()[0] == renamed and rec["shortcuts"] == [{"path": lnk, "elevated": True, "target": renamed}]
    assert os.path.realpath(renamed) == os.path.realpath(os.path.join(rec["target"], rec["current"]["exec"])) and os.path.isfile(renamed)
    steps, left = asked(lambda: install.uninstall(env, APP["url"]))
    assert steps == ["shortcut"] and left == [] and os.listdir(programs) == [] and os.listdir(w.start_menu("everyone")) == []
    # for Just me nothing of this: the shortcut starts the program as the app's record has it, and there is no `run`
    me = install.Portable(folder=str(tmp_path / "apps"), scope="me", app_menu=True, command_dir="", stable_name=p.stable_name)
    steps, rec = asked(lambda: put("1.0", portable=me))
    assert steps == [] and [x["target"] for x in rec["shortcuts"]] == [rec["exec"]] and not os.path.lexists(os.path.join(rec["target"], "run"))


def test_an_app_that_updates_itself_has_its_command_link_and_its_shortcut_removed_when_its_update_turns_them_off(windows_road, env, server, tmp_path):
    """What the same lines of #799 held: an app that updates itself (R4.10.2) started each update
    AppKata ran from a record that named no shortcut and no command link, so one whose option
    had been turned off since (R4.3.1.6) stayed where it was, and no record named it any more.
    The record's own are carried now, and what the update no longer wants is removed."""
    from appkata_core import install
    root, base = server
    app = {**APP, "name": "Tool", "autoUpdate": True}
    on = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, command_dir=str(tmp_path / "bin"))
    off = install.Portable(folder=str(tmp_path / "apps"), app_menu=False, command_dir="")
    a1 = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    rec = install.install(env, {**app, "installVersion": "1.0"}, a1, "zip", [a1], portable=on)
    (shim,), (lnk,) = rec["shims"], [x["path"] for x in rec["shortcuts"]]
    assert rec["selfUpdating"] and os.path.exists(shim) and os.path.exists(lnk) and windows_road["made"] == [lnk]
    # CR1, #176: R15.6 gave the command link's target only through `current`, which such an app doesn't have. It is
    # the program its shortcut starts, in the `app` folder, and R15.5 and R15.6 say so now.
    import reqdocs
    program = os.path.join(rec["target"], "app") + os.sep
    with open(shim, "rb") as f, open(lnk) as shortcut:
        assert f.read().decode().split("\r\n")[1].startswith(f'@"{program}') and shortcut.read().startswith(program)
    assert not os.path.lexists(os.path.join(rec["target"], "current"))
    assert '`@"<install folder>\\<app>\\app\\<Program>.exe" %*`' in reqdocs.item("R15.6")
    assert "every other portable app on Windows has a `current`" in " ".join(reqdocs.item("R15.5").split())
    a2 = Asset(_plain_zip(root, "2.0"), f"{base}/tool-2.0-win-x64.zip")
    rec = install.install(env, {**app, "installVersion": "2.0"}, a2, "zip", [a2], portable=off)
    assert rec["shims"] == [] and rec["shortcuts"] == [] and not os.path.exists(shim) and not os.path.exists(lnk)
    assert install.uninstall(env, APP["url"]) == [] and not os.path.lexists(rec["target"])


# ---------------------------------------------------------------- the Store's apps, when Windows is slow (R15.12; CR1, #801)
# How it slipped past (found by reading, in this unit's batch 4): the one test that runs inventory()
# off Windows answers the Store's question with an OSError, one of the two errors that were caught,
# and on Windows the answer comes in time. The call has a time limit, and what a time limit raises
# was no case. The class is a call to another program whose every way of not answering (it can't
# be started, it fails, it takes too long, it answers something else) should end the same way for
# its caller: each is a row here, and the rest of the scan is asked for after each.
def _unanswered(how: str):
    import subprocess
    return {"Windows takes too long": subprocess.TimeoutExpired(["powershell.exe"], 60), "PowerShell can't be started": FileNotFoundError(2, "No such file"),
            "PowerShell fails": OSError(1, "Get-AppxPackage : The service cannot be started"), "the answer is no JSON": "Name Version",
            "the answer is no list of packages": '["Vendor.App"]'}[how]


@pytest.mark.parametrize("how, said", [
    ("Windows takes too long", "the Microsoft Store's apps aren't counted: Windows didn't list them in 60 seconds"),
    ("PowerShell can't be started", "the Microsoft Store's apps aren't counted: [Errno 2] No such file"),
    ("PowerShell fails", "the Microsoft Store's apps aren't counted: [Errno 1] Get-AppxPackage : The service cannot be started"),
    ("the answer is no JSON", "the Microsoft Store's apps aren't counted: Expecting value"),
    ("the answer is no list of packages", "the Microsoft Store's apps aren't counted: not a list of packages"),
])
def test_a_scan_for_foreign_installs_goes_on_without_the_stores_apps_when_windows_doesnt_list_them(winenv, tmp_path, monkeypatch, caplog, how, said):
    """R15.12: the Uninstall entries and the Start menus' shortcuts are in the inventory whatever
    becomes of the question for the Store's apps, which is asked with a limit of 60 seconds;
    and when it is answered, they are in it too. Windows is a stand-in here, on Windows as well."""
    import json
    import logging
    import re
    import reqdocs
    caplog.set_level(logging.WARNING, logger="appkata.windows")
    assert ("Store and `.msix` apps (`Get-AppxPackage`). When Windows doesn't list them within a minute, or can't be asked, the scan goes on "
            "without them and says so in the App log.") in re.sub(r"\s+", " ", reqdocs.item("R15.12"))
    asked, answer = [], [_unanswered(how)]

    def powershell(script, env=None, timeout=120):
        if "AK_WHERE" in (env or {}):                           # which program each shortcut starts
            return _programs_of(env)
        asked.append((script.split(" ")[0], timeout))
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]
    monkeypatch.setattr(w, "powershell", powershell)
    monkeypatch.setattr(w, "uninstall_entries", lambda: {"HKLM\\Paint": {"key": "Paint", "DisplayName": "Paint Tool 2.0", "DisplayVersion": "2.0"}})
    lnk = os.path.join(w.start_menu("me"), "AppKata Test Editor.lnk")
    os.makedirs(os.path.dirname(lnk))
    with open(lnk, "w", encoding="utf-8") as f:
        f.write("")                                             # a shortcut that names no file: counted
    found = w.inventory()
    assert asked == [("Get-AppxPackage", 60)] and said in caplog.text
    assert found["painttool"] == ("Windows apps (Paint Tool 2.0)", "2.0") and found["appkatatesteditor"] == (lnk, "")
    assert not [where for where, _ in found.values() if where.startswith("Microsoft Store")]
    caplog.clear()
    answer[0] = json.dumps([{"Name": "Vendor.Sketcher", "Version": "3.1"}])     # and answered: counted with the rest, and nothing said
    found = w.inventory()
    assert found["sketcher"] == ("Microsoft Store (Vendor.Sketcher)", "3.1") and found["painttool"][1] == "2.0" and "appkatatesteditor" in found
    assert "the Microsoft Store" not in caplog.text


def test_an_app_is_found_installed_by_its_entrys_name_without_the_version_it_ends_in_whatever_its_case(winenv, tmp_path, monkeypatch):
    """R15.12, R4.5 (PR #1037's review, P1-4): what the scan for outside installs knows an
    Uninstall entry by changed with #999's fix and no test held it: Inno Setup's own
    "<name> version <x>" was "gitversion", and an architecture in capitals wasn't cut. Both are
    the app's name now, so a Catalog app of that name is shown as installed outside AppKata; a
    name with a number inside it is no other app's."""
    import re
    import reqdocs
    from appkata_core import foreign
    assert ("The Uninstall registry (HKCU, and HKLM 64-bit and 32-bit), which also covers winget installs. An entry's name is known whole, and "
            "without the version or architecture it ends in (\"Git version 2.47.1\" is Git), its case and punctuation "
            "ignored.") in re.sub(r"\s+", " ", reqdocs.item("R15.12"))
    monkeypatch.setattr(w, "uninstall_entries", lambda: {
        "HKLM\\Git_is1": entry("HKLM", "Git_is1", "Git version 2.47.1", "2.47.1"), "HKCU\\tool": entry("HKCU", "tool", "Tool (X64)", "3.0"),
        "HKLM\\gimp": entry("HKLM", "gimp", "GIMP 2.10.38 (64-BIT)", "2.10.38"), "HKLM\\paint": entry("HKLM", "paint", "Paint 3D", "6.0"),
        "HKLM\\{H}": entry("HKLM", "{H}", "Hidden Part 1.0", SystemComponent=1),
        "HKCU\\own": entry("HKCU", w.APPKATA_UNINSTALL_KEY, "Katalog 0.1.0", "0.1.0")})
    monkeypatch.setattr(w, "powershell", lambda *a, **kw: "[]")
    monkeypatch.setattr(w, "start_menu", lambda scope: str(tmp_path / scope))
    monkeypatch.setenv("HOME", str(tmp_path)), monkeypatch.setenv("USERPROFILE", str(tmp_path))
    git, tool, gimp = ("Windows apps (Git version 2.47.1)", "2.47.1"), ("Windows apps (Tool (X64))", "3.0"), ("Windows apps (GIMP 2.10.38 (64-BIT))", "2.10.38")
    assert w.inventory() == {"git": git, "gitversion2471": git, "tool": tool, "toolx64": tool, "gimp": gimp, "gimp2103864bit": gimp,
                             "paint3d": ("Windows apps (Paint 3D)", "6.0")}
    # and so the scan: by an app's name or its repository's, Git and Tool are installed outside AppKata, Paint isn't
    monkeypatch.setattr(foreign, "OS", "windows")
    monkeypatch.setattr(foreign, "adoptable", lambda db, urls: {})
    db = winenv
    for url, name, repo in (("https://example.org/a/git", "Git", "a/git"), ("https://example.org/b/tool-win", "The Tool", "b/Tool"),
                            ("https://example.org/c/paint", "Paint", "c/paint"), ("https://example.org/d/hidden", "Hidden Part", "d/hidden")):
        db.x("INSERT INTO apps(url, name, repo, releases) VALUES(?,?,?,?)", (url, name, repo, "[]"))
    foreign.scan(db)
    assert {(r["url"], r["location"], r["version"]) for r in db.all("SELECT url, location, version FROM foreign_installs")} == {
        ("https://example.org/a/git", *git), ("https://example.org/b/tool-win", *tool)}


# ---------------------------------------------------------------- AppKata's own setup, from its download to the restart (R2.11.5; CR1, #326)
# The setup is verified when it is downloaded and run when the user restarts AppKata, from a folder
# any program of the user's can write in. The record kept its path and not what had been verified,
# so the restart had nothing to hold the file to.

def _own_setup_downloaded(env, server, monkeypatch, status="NotSigned", signer="", checksum=True):
    """AppKata's own setup, downloaded as an update: with its `.sha256` beside it, as every release of AppKata has
    (docs/RELEASE.md), unless `checksum` is False."""
    import hashlib
    from appkata_core import install
    monkeypatch.setattr(install, "OS", "windows")
    monkeypatch.setattr(w, "authenticode", lambda path: (status, signer))
    root, base = server
    (root / "AppKata-9.9.9-setup.exe").write_bytes(b"MZ the new setup")
    a = Asset("AppKata-9.9.9-setup.exe", base + "/AppKata-9.9.9-setup.exe")
    assets = [a]
    if checksum:
        (root / "AppKata-9.9.9-setup.exe.sha256").write_text(hashlib.sha256(b"MZ the new setup").hexdigest() + "  AppKata-9.9.9-setup.exe\n")
        assets.append(Asset("AppKata-9.9.9-setup.exe.sha256", base + "/AppKata-9.9.9-setup.exe.sha256"))
    return install.install(env, {**APP, "selfSetup": True}, a, "exe", assets)


# CR1, #979 (found in #970's round 1, after P1-3). The own setup's record was written whole from `prev`, the record as
# it was when the install began, so what another process wrote to it during the download, a start's kept reason, was
# gone. How it slipped past: P1-3's test asks the rewrites of the record's notes, and this write is install()'s. The
# class is still a record read at one time and written whole at another, so a note is written here while the download
# is being verified, and must be there beside the setup afterward.
def test_the_own_setups_record_keeps_what_another_process_wrote_while_it_was_downloaded(env, server, monkeypatch):
    import json
    import sqlite3
    from appkata_core import install
    from appkata_core.db import now
    env.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
          (APP["url"], APP["name"], "1.0", "", "", "exe", json.dumps({"installer": "inno", "scope": "me", "selfSetup": True}), now()))

    def meanwhile(path):        # as a start does from its own process (app.py, setup_stopped_unheard)
        other = sqlite3.connect(env.path, timeout=5, isolation_level=None)
        other.execute("UPDATE installs SET record=json_set(record, '$.setupNote', 'kept meanwhile') WHERE url=?", (APP["url"],))
        other.close()
        return "NotSigned", ""
    rec = _own_setup_downloaded(env, server, monkeypatch)
    assert rec["pendingSetup"] and "setupNote" not in rec       # nothing written meanwhile: as it was
    monkeypatch.setattr(w, "authenticode", meanwhile)
    a = Asset("AppKata-9.9.9-setup.exe", server[1] + "/AppKata-9.9.9-setup.exe")
    rec = install.install(env, {**APP, "selfSetup": True}, a, "exe", [a, Asset(a.name + ".sha256", a.url + ".sha256")])
    row = env.one("SELECT version, asset, record FROM installs WHERE url=?", (APP["url"],))
    stored = json.loads(row["record"])
    assert stored == rec and stored["setupNote"] == "kept meanwhile" and stored["scope"] == "me"
    assert stored["pendingSetup"] and stored["pendingSha256"] and stored["verified"] == "checksum" and row["asset"] == a.name


# CR1, #933 (the owner's standing approval). On the Windows 10 VM AppKata crashed in Qt Quick's batch renderer as an
# install started, and not with Qt Quick's software backend, which only the tour used, so U56 made software Windows'
# default. What set the crash off is Qt 6.12's (U60): a text laid out again after it was drawn, App Detail's README as
# the install's row appeared above it. U64 (#1023) draws text natively on Qt 6.12.1, which holds (tests/test_backend.py
# draws one, and has the class), and lifts that default: every start but the tour's draws with the graphics card's
# backend on every system, the way it was asked here for each kind of start, with the way back the environment is.
# How Windows' default could come back unseen: a start that tells Windows apart. So the decision takes no platform,
# and the source of the choice is asked to name none.
#
# PR #970's review, P2-3 (a regression of that default): it was made by writing `QT_QUICK_BACKEND=software` into the
# process's own environment, which every app started from it is given, so a Qt Quick app opened on Windows drew in
# software too. How it slipped past: the test asked what the start's environment held, the fault itself, and nothing
# asked what a started app is given. The class is a setting meant for this process alone, written where what it
# starts inherits it. So the choice is asked as a decision that writes nothing (here), as what Qt was told and what a
# started app's environment holds (tests/test_backend.py, a process of its own), and for the class every write to the
# environment in the source is listed below with what it means for a started app: a new one fails until it is judged.
def test_appkata_draws_with_the_graphics_cards_backend_on_every_system_but_in_the_tour_unless_the_environment_names_one():
    import inspect
    import re
    import reqdocs
    from appkata import app
    said = {}
    for tour in (True, False):
        for given in (None, {"QT_QUICK_BACKEND": "rhi"}, {"QMLSCENE_DEVICE": "rhi"}, {"QT_QUICK_BACKEND": ""}):
            env = dict(given or {})
            said[tour, given and next(iter(given.items()))] = app.draws_in_software(tour, env=env)
            assert env == (given or {})                         # a decision: nothing is written
    assert not any(v for k, v in said.items() if k[1])          # the user's name for a backend wins, even an empty one
    assert [said[True, None], said[False, None]] == [True, False]     # the tour alone draws in software
    for f in (app.draws_in_software, app.draw_in_software):     # ...on every system: no platform is asked
        assert list(inspect.signature(f).parameters) == ["tour", "env"]
        code = inspect.getsource(f).split('"""')[-1]
        assert not re.search(r"os\.name|sys\.platform|platform\.|windows|\bnt\b", code, re.I), code
    with open(app.__file__, encoding="utf-8") as f:
        main = f.read().split("def main(")[1]
    assert main.count("draw_in_software(bool(a.tour))") == 1
    assert main.index("draw_in_software(") < main.index("QApplication(") < main.index("QQmlApplicationEngine()")   # before any window
    assert main.count("QT_QUICK_BACKEND") == 0                  # ...and chosen nowhere else
    # CR1, #990: Qt reads both names and what AppKata sets in Qt outranks both, so a start with either set must leave
    # the choice alone, which the requirement can say only if it names both: each name the code takes is in its text
    said = " ".join(reqdocs.item("R15.13").split())
    assert app.BACKEND_NAMED_BY == ("QT_QUICK_BACKEND", "QMLSCENE_DEVICE") and all(f"`{name}`" in said for name in app.BACKEND_NAMED_BY)
    assert ("On Windows, as on every system, AppKata draws its window with the graphics card's backend, Qt Quick's "
            "default (Direct3D 11 on Windows), unless `QT_QUICK_BACKEND`, or Qt's older name for it, `QMLSCENE_DEVICE`, "
            "is set in the environment, which chooses another. An app AppKata starts is given no backend the user "
            "didn't set. How text is drawn with the graphics card's backend is R5.2.2's.") in said
    assert "software" not in said                               # Windows' software default is gone from the text too
    chooses = open(app.__file__, encoding="utf-8").read().split("def draw_in_software(")[1].split("\ndef ")[0]
    assert chooses.count("draw_text_natively()") == 1          # ...made where the backend is chosen, for every start, software's too
    assert chooses.index("draw_text_natively()") < chooses.index("if not draws_in_software(") < chooses.index('setSceneGraphBackend("software")')


# Every name the source writes to its own process's environment, which every app started later is given, and why that
# one may be: (file, name). Anything else is a setting for this process alone, to be made some other way (P2-3).
_WRITTEN_TO_THE_ENVIRONMENT = {
    # the one way to write a setting of this process's own: it remembers what was there, and no started app is given it
    # (platform.set_own and child_env; CR1, #982). `--data-dir` and the tour's platform are written through it.
    ("appkata_core/platform.py", "(a name made at run time)"),
    # Windows' own copy of this process's environment, for the moment of a start through the shell, where it is made the
    # started program's and put back (windows.as_a_started_program): the one write that is for a started app
    ("appkata_core/windows.py", "(a name made at run time)"),
}


# CR1, #985: this test stands for P2-3's class, and found a write only as `os.environ[...]`, a method of `os.environ`,
# an attribute call of `putenv`, or the environment under a name assigned from it in the same file. It found none of
# Qt's `qputenv`, Windows' `SetEnvironmentVariableW` through ctypes, a bare `putenv` after `from os import putenv`,
# `os.environ |= {...}`, `from os import environ`, or a parameter defaulted to the environment: a new write in any of
# those forms passed, and reached every app AppKata starts, as P2-3 did. How it slipped past: the reader was written
# from the one form the fault had. The class is a list kept by a reader that knows fewer forms than the language
# has. So the reader follows the environment by what it is, under any name, judges a function that writes one by
# its name wherever that comes from, and where it can't follow a use (the environment given on by position,
# returned, kept in an attribute, a name spelled in a string) it says so, which fails the test until that use is
# written another way or judged here. It is asked on each form first (the test after this one).
# Functions that write a process's environment, by name, wherever the name comes from: os's, Qt's, the C runtime's, Windows'.
_ENV_WRITERS = {"putenv", "unsetenv", "qputenv", "qunsetenv", "setenv", "_putenv", "_putenv_s", "_wputenv", "_wputenv_s",
            "SetEnvironmentVariableW", "SetEnvironmentVariableA", "SetEnvironmentStringsW"}
_ENV_WRITES = {"setdefault", "update", "pop", "popitem", "clear", "__setitem__", "__delitem__", "__ior__"}      # a mapping's methods that change it
_ENV_READS = {"get", "items", "keys", "values", "copy", "__contains__", "__getitem__", "__iter__", "__len__"}
_ENV_COPIES = {"dict", "list", "sorted", "set", "frozenset", "tuple", "len", "bool", "iter", "any", "all"}          # calls that only read what they are given
_ENV_NAMES = {"environ", "environb"}
_ENV_CANT = "(the environment, used in a way this test can't judge)"


def _environment_writes(text: str, rel: str) -> set:
    """Every place a Python source writes its process's environment, or may: (file, the name written)."""
    import ast
    tree = ast.parse(text)
    parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = set()

    def name(node):
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else "(a name made at run time)"

    def direct(node):               # `os.environ`, or `environ` itself where it was imported
        return (isinstance(node, ast.Attribute) and node.attr in _ENV_NAMES) or (isinstance(node, ast.Name) and node.id in imported)

    def may_be(value):              # the environment, or it on one side of an `if` or an `or`: not a copy of it
        sides = [value.body, value.orelse] if isinstance(value, ast.IfExp) else value.values if isinstance(value, ast.BoolOp) else [value]
        return any(direct(side) or (isinstance(side, (ast.IfExp, ast.BoolOp)) and may_be(side)) for side in sides)

    # the environment under another name: imported so, a parameter that is it by default or by its name, a name assigned from it
    imported = {a.asname or a.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for a in node.names if a.name in _ENV_NAMES}
    scopes = {}                     # each function (and the module): the names that may be the environment in it

    def scope_of(node):
        while node in parent and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.Module)):
            node = parent[node]
        return node

    def also(scope):
        if scope not in scopes:
            names = set()
            if not isinstance(scope, ast.Module):
                a = scope.args
                params = a.posonlyargs + a.args + a.kwonlyargs
                defaults = [None] * (len(a.posonlyargs + a.args) - len(a.defaults)) + a.defaults + a.kw_defaults
                names |= {p.arg for p, d in zip(params, defaults) if p.arg in ("env", "environ") or (d is not None and may_be(d))}
                names |= also(scope_of(parent[scope])) - {p.arg for p in params if p.arg not in names}
            for node in ast.walk(scope):
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None and scope_of(node) is scope \
                        and (may_be(node.value) or _is(node.value, names)):
                    names |= {t.id for t in (node.targets if isinstance(node, ast.Assign) else [node.target]) if isinstance(t, ast.Name)}
            scopes[scope] = names
        return scopes[scope]

    def _is(node, names):
        return direct(node) or (isinstance(node, ast.Name) and node.id in names) or (isinstance(node, (ast.IfExp, ast.BoolOp)) and any(
            _is(side, names) for side in ([node.body, node.orelse] if isinstance(node, ast.IfExp) else node.values)))

    functions = {node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def _takes_it(call, at):
        to = functions.get(getattr(call.func, "id", None))
        params = to.args.posonlyargs + to.args.args if to else []
        return at < len(params) and params[at].arg in ("env", "environ")

    for node in ast.walk(tree):
        # a function that writes the environment, named in any way: called, imported, kept, or spelled in a string
        if (isinstance(node, ast.Attribute) and node.attr in _ENV_WRITERS) or (isinstance(node, ast.Name) and node.id in _ENV_WRITERS) \
                or (isinstance(node, ast.alias) and node.name in _ENV_WRITERS) or (isinstance(node, ast.Constant) and node.value in _ENV_WRITERS | _ENV_NAMES):
            call = parent.get(node)
            if isinstance(call, ast.Attribute) and call.attr in ("argtypes", "restype"):
                continue                                        # ctypes' declaration of it: the call is found where it is made
            called = isinstance(call, ast.Call) and call.func is node
            found.add((rel, name(call.args[0]) if called and call.args else "(all of it)" if called else _ENV_CANT))
            continue
        if isinstance(node, (ast.IfExp, ast.BoolOp)) or not _is(node, also(scope_of(node))):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            continue                                            # the name's own assignment: judged by what is assigned
        use, above = node, parent.get(node)
        while isinstance(above, (ast.IfExp, ast.BoolOp)):       # one side of an `if` or an `or`: judged where that is used
            use, above = above, parent.get(above)
        if isinstance(above, ast.Attribute) and above.value is use:
            call = parent.get(above)
            if above.attr in _ENV_WRITES:
                found.add((rel, name(call.args[0]) if isinstance(call, ast.Call) and call.args else "(all of it)"))
            elif above.attr in _ENV_NAMES or (isinstance(node, ast.Attribute) and node is use and node.attr in _ENV_NAMES and above.attr in _ENV_READS):
                pass
            elif above.attr not in _ENV_READS:
                found.add((rel, _ENV_CANT))
        elif isinstance(above, ast.Subscript) and above.value is use:
            if not isinstance(above.ctx, ast.Load):
                found.add((rel, name(above.slice)))
        elif isinstance(above, (ast.AugAssign, ast.Delete)) or (isinstance(above, (ast.Assign, ast.AnnAssign)) and use is not above.value):
            found.add((rel, "(all of it)"))                     # `os.environ |= ...`, `del os.environ`, `os.environ = ...`
        elif isinstance(above, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = above.targets if isinstance(above, ast.Assign) else [above.target]
            if not all(isinstance(t, ast.Name) for t in targets):
                found.add((rel, _ENV_CANT))                         # kept somewhere this test doesn't follow (an attribute, an item)
        elif isinstance(above, ast.Compare) or isinstance(above, ast.arguments) or (isinstance(above, ast.Dict) and use in above.values) \
                or (isinstance(above, ast.keyword) and above.arg in ("env", "environ")) or isinstance(above, (ast.For, ast.comprehension)) \
                or (isinstance(above, ast.Call) and getattr(above.func, "id", None) in _ENV_COPIES and use in above.args) \
                or (isinstance(above, ast.Attribute) and above.attr in _ENV_NAMES):
            pass                                                # read, copied, or given on as `env=` to what is judged in its own place
        elif isinstance(above, ast.Call) and use in above.args and _takes_it(above, above.args.index(use)):
            pass                                                # given by position to a function of this file that takes it as `env`
        else:
            found.add((rel, _ENV_CANT))                             # passed on by position, returned, kept: no reader of names can follow it
    return found


_FORMS_OF_A_WRITE = [      # each form of a write, and what the reader says of it
    ('import os\nos.environ["X"] = "1"\n', {"X"}),
    ('import os\ndel os.environ["X"]\n', {"X"}),
    ('import os\nos.environ.setdefault("X", "1")\n', {"X"}),
    ('import os\nos.putenv("X", "1")\n', {"X"}),
    # ...and the forms the test's first reader found none of (CR1, #985)
    ('from PySide6.QtCore import qputenv\nqputenv("X", b"1")\n', {"X", _ENV_CANT}),
    ('import ctypes\nctypes.windll.kernel32.SetEnvironmentVariableW("X", "1")\n', {"X"}),
    ('from os import putenv\nputenv("X", "1")\n', {"X", _ENV_CANT}),
    ('from os import putenv as put\nput("X", "1")\n', {_ENV_CANT}),
    ('import os\nos.environ |= {"X": "1"}\n', {"(all of it)"}),
    ('from os import environ\nenviron["X"] = "1"\n', {"X"}),
    ('from os import environ as e\ne["X"] = "1"\n', {"X"}),
    ('import os\ndef f(env=os.environ):\n    env["X"] = "1"\n', {"X"}),
    ('import os\ndef f(given=os.environ):\n    given.update(X="1")\n', {"(all of it)"}),
    ('def f(env=None):\n    env.pop("X")\n', {"X"}),
    ('import os\ne = os.environ\ne.clear()\n', {"(all of it)"}),
    ('import os\ndef f(env=None):\n    env = os.environ if env is None else env\n    env["X"] = "1"\n', {"X"}),
    # what no reader of names can follow fails as it stands, until it is written another way or judged
    ('import os\ngetattr(os, "putenv")("X", "1")\n', {_ENV_CANT}),
    ('import os\nvars(os)["environ"]["X"] = "1"\n', {_ENV_CANT}),
    ('import os\ndef f(x):\n    x["X"] = "1"\nf(os.environ)\n', {_ENV_CANT}),
    ('import os\nclass C:\n    def __init__(self):\n        self.env = os.environ\n', {_ENV_CANT}),
    ('import os\ndef f():\n    return os.environ\n', {_ENV_CANT}),
    ('import os\nput = os.putenv\n', {_ENV_CANT}),
]
_FORMS_OF_A_READ = [       # reads, copies, and the environment given on to what is judged in its own place: nothing
    'import os\nx = os.environ.get("X")\ny = os.environ["X"]\nz = "X" in os.environ\n',
    'import os\ncopy = dict(os.environ)\ncopy["X"] = "1"\ndel copy["Y"]\n',
    'import os\nenv = {**os.environ, "X": "1"}\n',
    'import os, subprocess\nsubprocess.run(["x"], env=os.environ)\nsubprocess.run(["x"], env={**os.environ, "X": "1"})\n',
    'import os\ndef f(env=None):\n    env = os.environ if env is None else env\n    return env.get("X"), [k for k in env], g(env)\ndef g(env):\n    return "X" in env\n',
    'import os\nfor name in os.environ:\n    pass\nnames = sorted(os.environ)\n',
    'import os\nx = {k: v for k, v in os.environ.items() if k != "X"}\n',
    'import ctypes\nk = ctypes.WinDLL("kernel32")\nk.SetEnvironmentVariableW.argtypes = []\nk.SetEnvironmentVariableW.restype = int\n',
]


def test_the_reader_of_environment_writes_finds_each_form_of_one_and_no_read():
    for text, names in _FORMS_OF_A_WRITE:
        assert {name for _file, name in _environment_writes(text, "a.py")} == names, text
    for text in _FORMS_OF_A_READ:
        assert _environment_writes(text, "a.py") == set(), text


def test_no_setting_for_appkata_alone_is_written_to_the_environment_its_started_apps_are_given():
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    found = set()
    for folder, _dirs, files in os.walk(src):
        for file in (f for f in files if f.endswith(".py")):
            path = os.path.join(folder, file)
            with open(path, encoding="utf-8") as f:
                found |= _environment_writes(f.read(), os.path.relpath(path, src).replace(os.sep, "/"))
    assert found == _WRITTEN_TO_THE_ENVIRONMENT


# CR1 #1026 (#1022's VM run, Dec 28). On Windows Qt wrote its QML cache and its graphics pipeline cache to
# `%LOCALAPPDATA%\\AppKata\\AppKata\\cache`, its own place for an application of this name: also when `APPKATA_DATA` or
# `--data-dir` names another data folder, where the default one was then made only to hold a cache, and AppKata's
# uninstaller left the folder behind whatever was answered about the data. How it slipped past: R1.8 says where the
# database and caches are and nothing asked where Qt's own are; the VM's run found them by listing what an uninstall
# left. The class is "a file AppKata's process writes that AppKata's data folder doesn't hold", and for Qt's two
# caches each is told its place under the data folder before Qt is, which this holds off Windows by what Qt is told;
# the uninstaller's part is read from its script. What Qt then writes, and what an uninstall leaves, is the VM's.
def test_on_windows_qts_caches_are_kept_in_the_data_folder_and_the_uninstaller_removes_them(monkeypatch, tmp_path):
    import inspect
    from appkata import app
    from appkata_core import platform
    users = {"USERNAME": "u", "LOCALAPPDATA": str(tmp_path / "Local")}
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    for given, data in (({}, None), ({"APPKATA_DATA": str(tmp_path / "demo")}, str(tmp_path / "demo"))):
        monkeypatch.setattr(os, "environ", {**users, **given})
        monkeypatch.setattr(platform, "_own", {})
        monkeypatch.setattr(platform, "data_dir", lambda: data or str(tmp_path / "Local" / "AppKata"))
        folder = app.qt_cache_in_the_data_folder()
        assert folder == os.path.join(data or str(tmp_path / "Local" / "AppKata"), "qt-cache") and os.path.isdir(folder)
        assert os.environ["QML_DISK_CACHE_PATH"] == os.path.join(folder, "qml")
        assert os.environ["QSG_RHI_PIPELINE_CACHE_SAVE"] == os.path.join(folder, "pipeline.bin")
        assert "QSG_RHI_PIPELINE_CACHE_LOAD" not in os.environ                  # nothing to read yet: Qt warns of a file that isn't there
        # ...and the caches Qt keeps by itself, in a place of its own that nothing can name, are off: with no file to
        # read named, Qt Quick made `qtpipelinecache-<abi>` there at every start to look for one (#1042's Windows VM
        # run, item 3; tests/test_backend.py draws a window and reads what Qt left)
        assert os.environ["QT_DISABLE_SHADER_DISK_CACHE"] == "1"
        assert platform.child_env(frozen_home="") == {**users, **given}         # this process's own: no started program is given them
        # the next start reads what this one saved
        with open(os.path.join(folder, "pipeline.bin"), "wb") as f:
            f.write(b"cache")
        monkeypatch.setattr(os, "environ", {**users, **given})
        monkeypatch.setattr(platform, "_own", {})
        assert app.qt_cache_in_the_data_folder() == folder and os.environ["QSG_RHI_PIPELINE_CACHE_LOAD"] == os.path.join(folder, "pipeline.bin")
        assert platform.child_env(frozen_home="") == {**users, **given}
    # a place the user named for one is the user's, and a started program is given it
    monkeypatch.setattr(os, "environ", {**users, "QML_DISK_CACHE_PATH": "D:\\qml"})
    monkeypatch.setattr(platform, "_own", {})
    app.qt_cache_in_the_data_folder()
    assert os.environ["QML_DISK_CACHE_PATH"] == "D:\\qml" and platform.child_env(frozen_home="")["QML_DISK_CACHE_PATH"] == "D:\\qml"
    monkeypatch.setattr(os, "environ", {**users, "QT_DISABLE_SHADER_DISK_CACHE": "0"})
    monkeypatch.setattr(platform, "_own", {})
    app.qt_cache_in_the_data_folder()
    assert os.environ["QT_DISABLE_SHADER_DISK_CACHE"] == "0" == platform.child_env(frozen_home="")["QT_DISABLE_SHADER_DISK_CACHE"]
    # a data folder that can't be made changes nothing: Qt keeps its own place
    monkeypatch.setattr(os, "environ", dict(users))
    monkeypatch.setattr(platform, "_own", {})
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(platform, "data_dir", lambda: str(tmp_path / "file" / "under-a-file"))
    assert app.qt_cache_in_the_data_folder() == "" and os.environ == users
    # main() does it on every system, once the data folder is known and before Qt is. It was Windows' alone, and on
    # Linux Qt kept its compiled QML in `~/.cache/AppKata/AppKata`, with `--data-dir` too, where R1.8's table has
    # "Database and caches" in the data folder (#1042's review, the question P1-205, answered A for the owner's review)
    main = inspect.getsource(app.main)
    assert main.count("qt_cache_in_the_data_folder()") == 1
    call = main.index("\n    qt_cache_in_the_data_folder()\n")                      # at main's own level: under no `if`
    assert main.index('set_own("APPKATA_DATA"') < call < main.index("from PySide6.QtCore import")
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "requirements", "R1-platform-and-architecture.md"),
              encoding="utf-8") as f:
        r1 = " ".join(f.read().split())
    assert ("Qt's own caches (compiled QML, the graphics pipeline) are among the caches on every system: they are kept in the data folder, under "
            "`qt-cache`, also when `--data-dir` names another folder, and never in a place of Qt's own choosing (R15.10).") in r1
    # the uninstaller removes both places before it asks about the data, and in a silent uninstall
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        iss = f.read()
    step = iss[iss.index("if CurUninstallStep = usPostUninstall then"):]
    assert app.QT_CACHE == "qt-cache"
    for removed in ("DelTree(Data + '\\qt-cache', True, True, True);", "DelTree(Data + '\\AppKata\\cache', True, True, True);"):
        assert step.index("Data := ExpandConstant('{localappdata}\\AppKata');") < step.index(removed) < step.index("if DirExists(Data) and not UninstallSilent then")
    with open(os.path.join(here, "docs", "requirements", "R15-windows.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split())
    assert ("Qt's caches (compiled QML, the graphics pipeline) are kept in the data folder, under `qt-cache`, also when `--data-dir` names another "
            "folder, and the uninstaller removes them from `%LOCALAPPDATA%\\AppKata` whatever is answered.") in said
    # ...and then the two folders, each only where it is empty (Inno Setup's RemoveDir removes no other), Qt's own
    # first, before the question: an emptied data folder is gone and nothing is asked. The two lines were in no
    # requirement and no test, so taking them out broke nothing the repository knew of (#1042's review, P1-257).
    order = ["Data := ExpandConstant('{localappdata}\\AppKata');", "DelTree(Data + '\\qt-cache', True, True, True);",
             "DelTree(Data + '\\AppKata\\cache', True, True, True);", "RemoveDir(Data + '\\AppKata');", "RemoveDir(Data);",
             "if DirExists(Data) and not UninstallSilent then"]
    assert [step.count(line) for line in order] == [1] * 6 and [step.index(line) for line in order] == sorted(step.index(line) for line in order)
    assert step.count("RemoveDir(") == 2 and step.count("DelTree(") == 3              # (the third is the data's, after its question)
    assert ("A `%LOCALAPPDATA%\\AppKata` that is empty once they are gone is removed with them, and nothing is then asked about the "
            "data.") in said
    # whose `%LOCALAPPDATA%`: the uninstalling account's, which is what Inno Setup's `{localappdata}` is, for the data's
    # question as for the caches (#1042's review, the question P1-206, answered A for the owner's review)
    assert step.count("{localappdata}") == 1 and "{userappdata}" not in step and "{commonappdata}" not in step
    assert ("`%LOCALAPPDATA%` is here the folder of the account the uninstaller runs as: where an Everyone install is uninstalled through "
            "another account's administrator rights, it is that account's data and caches that are offered and removed, and those of the "
            "account that used AppKata stay.") in said


# CR1 #1017 (found by U61's implementer). Two leftovers of #982, which made `platform.set_own` the one way the source
# writes its own environment and moved the style from the environment into Qt. `--install-self` still wrote
# `QT_QPA_PLATFORM` with `os.environ.setdefault`, listed above as an exception "that starts AppKata, and no app":
# the AppKata it starts is a program it starts, and was given `offscreen` where the user's environment named no
# platform. And the AppImage trace's probe still set `QT_QUICK_CONTROLS_STYLE=Basic` "as AppKata sets it", which
# AppKata no longer does, so the trace didn't run Qt as AppKata starts it. How it slipped past: the exception was
# judged by what it starts, with no test of what that is given, and nothing reads the trace against app.py. The
# class is #982's own, and the list above now has no exception; the trace's probe is held to app.py's way.
def test_install_selfs_platform_is_this_processs_own_and_the_appimage_trace_chooses_the_style_as_appkata_does(monkeypatch):
    import ast
    import inspect
    from appkata import app
    from appkata_core import platform, selfinstall
    render = inspect.getsource(selfinstall._render_png)
    assert 'set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)' in render and "os.environ" not in render
    # what the write is to the AppKata `--install-self` then starts: the user's own, with a platform named or none
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    for users in ({"HOME": "/home/u"}, {"HOME": "/home/u", "QT_QPA_PLATFORM": "wayland"}):
        monkeypatch.setattr(os, "environ", dict(users))
        monkeypatch.setattr(platform, "_own", {})
        platform.set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)
        assert os.environ.get("QT_QPA_PLATFORM") == users.get("QT_QPA_PLATFORM", "offscreen")
        assert platform.child_env(frozen_home="") == users
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "scripts", "appimage_trace.sh"), encoding="utf-8") as f:
        probe = f.read().split("cat > /tmp/probe.py <<'PY'\n")[1].split("\nPY\n")[0]
    tree = ast.parse(probe)
    assert _environment_writes(probe, "probe.py") == set()
    chosen = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Call) and "setStyle" in ast.unparse(n.func)]
    assert chosen == ["QQuickStyle.setStyle('Basic')"] and 'QQuickStyle.setStyle("Basic")' in inspect.getsource(app.basic_style)
    # ...before the application is made, as app.main does
    assert probe.index("QQuickStyle.setStyle(") < probe.index("QApplication([])")


# CR1, #982, on Windows: an app opened with Open was given AppKata's own environment (PR #970's VM run 2;
# tests/test_install_review.py has the finding, its class and what an app's environment is). Windows starts an app
# two ways. The program itself takes an environment. The shell's start (ShellExecuteEx, for a download Windows
# marked, and for every setup and uninstaller) takes none and gives the new program this process's, so for as long
# as that call lasts Windows' own copy of this process's environment is the app's, and Python's copy, which
# AppKata reads, is never touched. Both are asked with stand-ins here; the VM's run reads a started app's own.
def _as_the_windows_build(monkeypatch, tmp_path):
    import sys
    home = str(tmp_path / "AppKata" / "_internal")
    monkeypatch.setattr(sys, "_MEIPASS", home, raising=False)
    from test_install_review import the_windows_builds_start
    # a user with a Qt of their own: its plugin path is the user's, in AppKata's environment the build's, and a started app's the user's again
    user = {"USERNAME": "u", "PATH": os.pathsep.join([str(tmp_path / "bin"), str(tmp_path / "Qt" / "plugins")]), "QT_QUICK_BACKEND": "rhi",
            "QT_PLUGIN_PATH": str(tmp_path / "Qt" / "plugins")}
    appkata = the_windows_builds_start(user, home)
    assert appkata["QT_PLUGIN_PATH"] == os.path.join(home, "PySide6", "plugins")
    monkeypatch.setattr(os, "environ", dict(appkata))
    from appkata_core import platform
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    return user, appkata


def test_an_app_opened_on_windows_by_its_program_is_given_the_users_environment(monkeypatch, tmp_path):
    import subprocess
    from appkata_core import platform, windows
    user, appkata = _as_the_windows_build(monkeypatch, tmp_path)
    monkeypatch.setattr(platform, "_own", {})
    platform.set_own("APPKATA_DATA", str(tmp_path / "demo"))
    given = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: given.append((cmd, kw.get("env"))))
    windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), ["--new"])
    assert given == [([os.path.join(str(tmp_path), "apps", "app.exe"), "--new"], user)]
    assert os.environ == {**appkata, "APPKATA_DATA": str(tmp_path / "demo")}       # AppKata's own is as it was


# PR #1018's Windows VM run at 0a24ee4, item 2: an app opened by Open had 16 of its names in capitals (`PATH`,
# `SYSTEMROOT`, `WINDIR`) where Explorer, and a start through the shell, give it `Path`, `SystemRoot`, `windir`:
# child_env copied `os.environ`, where Python keeps Windows' names in capitals, and the start by its program passes
# that copy. How it slipped past: every test of child_env gives it an environment written in the test, in one case,
# and compares names as Python has them; the first VM run compared values by name without case. The class is a copy
# of the system's own table taken from a library's view of it. So the environment is made here from Windows' own
# copy, stood in for with names as Windows has them, each kind of AppKata's own in a case other than the one it was
# written in; the reader of that copy is given a block as Windows lays one out; and on Windows the real one is read.
def test_an_app_opened_on_windows_has_its_names_in_the_case_windows_has_them(monkeypatch, tmp_path):
    import ctypes
    import subprocess
    from appkata_core import platform, windows
    home = str(tmp_path / "AppKata" / "_internal")
    bin_, mine = str(tmp_path / "bin"), str(tmp_path / "Qt" / "plugins")
    users = {"=C:": "C:\\Users\\u", "Path": bin_, "SystemRoot": "C:\\WINDOWS", "windir": "C:\\WINDOWS", "ComSpec": "C:\\WINDOWS\\system32\\cmd.exe",
             "USERNAME": "u", "Qt_Plugin_Path": mine, "qt_qpa_platform": "windows"}
    # ...and AppKata's: the build's folders first in `Path`, Qt's name assigned by PyInstaller's hook over the user's
    # (kept by the first hook, which Python gave the name in capitals), the bootloader's own, `--data-dir`'s, a write
    # of this start over a name the user had in small letters
    windows_copy = {**users, "Path": os.pathsep.join([os.path.join(home, "PySide6"), home, bin_]), "Qt_Plugin_Path": os.path.join(home, "PySide6", "plugins"),
                    "APPKATA_SET": "QT_PLUGIN_PATH QML2_IMPORT_PATH", "APPKATA_WAS_QT_PLUGIN_PATH": mine,
                    "QML2_IMPORT_PATH": os.path.join(home, "PySide6", "qml"), "_PYI_ARCHIVE_FILE": "x", "_pyi_parent_process_level": "1",
                    "APPKATA_DATA": "D:\\demo", "qt_qpa_platform": "offscreen"}
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(windows_copy))
    monkeypatch.setattr(os, "environ", {name.upper(): value for name, value in windows_copy.items()})      # as Python has it
    monkeypatch.setattr(platform, "_own", {"APPKATA_DATA": None, "QT_QPA_PLATFORM": "windows"})
    assert list(platform.child_env(frozen_home=home).items()) == list(users.items())       # each name as Windows has it, in its order
    given = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: given.append(kw.get("env")))
    monkeypatch.setattr(__import__("sys"), "_MEIPASS", home, raising=False)
    # the swap's writes to the process's own Windows environment and DLL folder are stood in for: on Windows the real
    # ones would leave this test's stand-in environment in the pytest process (#1018's VM recheck)
    monkeypatch.setattr(windows, "_set_for_new_processes", lambda name, value: None)
    monkeypatch.setattr(windows, "_set_dll_folder", lambda folder: None)
    monkeypatch.setattr(windows, "_dll_folder", lambda: home)
    windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"))
    assert given == [users]                                                                 # Open, by its program
    # a name of AppKata's own that the user's environment has none of is taken out whatever its case, and one put back
    # that isn't there is put back as it was written
    assert platform.child_env({"Path": "a", "appkata_data": "x", "APPKATA_Set": "LANG tz", "appkata_was_lang": "C", "TZ": "UTC"},
                              own={"APPKATA_DATA": None, "Shell": "cmd"}, frozen_home="") == {"Path": "a", "Shell": "cmd", "LANG": "C"}
    # where Windows' copy can't be read, Python's is what there is: the same names and values, in capitals
    monkeypatch.setattr(platform, "windows_environment", lambda: (_ for _ in ()).throw(OSError("kernel32")))
    assert platform.child_env(frozen_home=home) == {name.upper(): value for name, value in users.items()}
    # off Windows a name's case is part of it
    monkeypatch.setattr(platform, "OS", "linux")
    assert platform.child_env({"Path": "a", "PATH": "b", "lang": "C"}, own={"path": None, "LANG": None}, frozen_home="") == {"Path": "a", "PATH": "b", "lang": "C"}
    # the reader: a block as Windows lays it out (UTF-16, each text ended by a zero, the last by two)
    entries = ["=C:=C:\\Users\\u", "Path=C:\\bin;D:\\b", "windir=C:\\WINDOWS", "Empty=", "A=b=c", "Name=caf\u00e9 \U0001f600", "novalue"]
    block = ctypes.create_string_buffer("".join(e + "\0" for e in entries).encode("utf-16-le") + b"\0\0")
    assert platform._environment_block(ctypes.addressof(block)) == {"=C:": "C:\\Users\\u", "Path": "C:\\bin;D:\\b", "windir": "C:\\WINDOWS", "Empty": "",
                                                                   "A": "b=c", "Name": "caf\u00e9 \U0001f600"}
    assert platform._environment_block(ctypes.addressof(ctypes.create_string_buffer(b"\0\0\0\0"))) == {}
    if os.name == "nt":         # Windows' own: Python's names and values, and a name that isn't in capitals
        monkeypatch.undo()
        real = platform.windows_environment()
        assert {name.upper(): value for name, value in real.items() if not name.startswith("=")} == \
            {name: value for name, value in os.environ.items() if not name.startswith("=")}
        assert any(name != name.upper() for name in real), sorted(real)


def test_an_msix_app_opened_on_windows_is_started_by_a_powershell_given_the_users_environment(monkeypatch, tmp_path):
    # PR #1018's review, P1-12: the third road, which the audit of starts didn't see (tests/test_install_review.py has
    # the class). PowerShell's `Start-Process` starts the app, so what PowerShell is given is the app's to inherit.
    import subprocess
    from appkata_core import install, platform, windows
    user, appkata = _as_the_windows_build(monkeypatch, tmp_path)
    monkeypatch.setattr(platform, "_own", {})
    platform.set_own("APPKATA_DATA", str(tmp_path / "demo"))
    ran = []
    monkeypatch.setattr(windows, "run_hidden", lambda cmd, **how: ran.append((cmd[0], cmd[-1], how["env"])) or subprocess.CompletedProcess(cmd, 0, "", ""))
    install._launch_windows("Demo", {"msix": "Demo_1.0.0.0_x64__abc"})
    assert len(ran) == 1 and ran[0][0] == "powershell.exe" and "Start-Process ('shell:AppsFolder" in ran[0][1]
    assert ran[0][2] == {**user, "AK_N": "Demo_1.0.0.0_x64__abc"}               # the user's, and the one value the script reads
    # a command of AppKata's own, read to its end, is given the user's too: it was this process's (CR1 #1027)
    windows.powershell("Get-AppxPackage", {"AK_N": "x"})
    assert ran[1][2] == {**user, "AK_N": "x"} and "APPKATA_DATA" in os.environ and "APPKATA_DATA" not in ran[1][2]

# CR1 #1027, on Windows (#1018's round 2): the commands AppKata runs to their end (git, gpg, PowerShell's own, through
# windows.run_hidden and applog.run) inherited the build's folder for Windows' loader as every started program did
# before #1018, and AppKata's own environment with it. #1018 cleared the folder "for every program AppKata starts",
# each start inside the swap by its own `with`, and a command was no start there. How it slipped past: the test
# above lists the roads that start a program, and held a command to taking nothing away. The class is the one that
# test names, what a new process inherits that no argument of its start carries, and its home for `subprocess` is
# now the door every start goes through (platform.start_programs_as_the_users), run here with stand-ins: at each
# start no folder is named and the environment is the user's, and after it both are AppKata's again.
def test_every_start_of_subprocess_is_made_inside_the_swap_with_the_users_environment_once_appkata_has_started(monkeypatch, tmp_path):
    import inspect
    import subprocess
    from appkata_core import platform, windows
    user, appkata, theirs = _the_shell(monkeypatch, tmp_path, lambda info, theirs: True)
    home = str(tmp_path / "AppKata" / "_internal")
    named, calls, started = [home], [], []
    monkeypatch.setattr(windows, "_dll_folder", lambda: named[0] or "")
    monkeypatch.setattr(windows, "_set_dll_folder", lambda folder: (calls.append(folder), named.__setitem__(0, folder)))
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", True)
    monkeypatch.setattr(platform, "OS", "windows")

    def made(self, args, bufsize=-1, executable=None, stdin=None, stdout=None, stderr=None, preexec_fn=None, close_fds=True, shell=False,
             cwd=None, env=None, **how):        # Python's own start of a process, which is not made here: its first arguments, as it names them
        self._child_created, self.returncode = False, 0
        started.append((args[0], named[0], windows.as_a_started_program.in_flight, env, how.get("creationflags"), dict(theirs)))
    pythons = subprocess.Popen.__init__
    monkeypatch.setattr(subprocess.Popen, "__init__", made)         # (put back after the test, with what is made of it below)
    platform.start_programs_as_the_users()
    door = subprocess.Popen.__init__
    platform.start_programs_as_the_users()                          # a second call adds nothing
    assert subprocess.Popen.__init__ is door and door is not made
    users = platform.child_env()
    assert users == {**user} and "QT_PLUGIN_PATH" in appkata and appkata != user
    # a command that names no environment: the user's, no console window, no folder for the loader at its start
    subprocess.Popen(["git", "--version"], stdout=subprocess.PIPE)
    assert started == [("git", None, 1, users, 0x08000000, user)]
    assert calls == [None, home] and named[0] == home and windows.as_a_started_program.in_flight == 0 and theirs == appkata
    # one that names its own (git's names over the user's, as gitsig.git makes it) is given that one, inside the swap too
    del started[:], calls[:]
    own = {**users, "GIT_TERMINAL_PROMPT": "0"}
    subprocess.Popen(["git", "fetch"], env=own)
    assert started == [("git", None, 1, own, 0x08000000, user)] and calls == [None, home]
    # a program left running keeps the flags it names, and a start inside the swap already (windows.launch) is counted
    del started[:], calls[:]
    with windows.as_a_started_program():
        subprocess.Popen(["app.exe"], creationflags=windows.DETACHED_PROCESS, env=users)
    assert started == [("app.exe", None, 2, users, windows.DETACHED_PROCESS, user)] and calls == [None, home]
    # an environment given by position is the caller's as well
    del started[:]
    subprocess.Popen(["gpg"], -1, None, None, None, None, None, True, False, None, {"GNUPGHOME": "x"})
    assert started == [("gpg", None, 1, {"GNUPGHOME": "x"}, 0x08000000, user)]
    assert list(inspect.signature(made).parameters)[:12] == list(inspect.signature(pythons).parameters)[:12]     # (the stand-in's are Python's own)
    # a start that fails leaves nothing swapped
    def fails(self, args, bufsize=-1, executable=None, stdin=None, stdout=None, stderr=None, preexec_fn=None, close_fds=True, shell=False,
              cwd=None, env=None, **how):
        raise FileNotFoundError(2, "no such program")
    monkeypatch.setattr(subprocess.Popen, "__init__", fails)
    platform.start_programs_as_the_users()
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(["gone.exe"])
    assert named[0] == home and windows.as_a_started_program.in_flight == 0 and theirs == appkata


@pytest.mark.parametrize("ends", ["started", "refused", "raises"])
def test_a_start_through_the_shell_gives_the_program_the_users_environment_and_this_process_keeps_its_own(monkeypatch, tmp_path, ends):
    import ctypes
    from appkata_core import platform, windows
    user, appkata = _as_the_windows_build(monkeypatch, tmp_path)
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(windows, "IS_WINDOWS", True)
    theirs, seen = dict(appkata), []            # Windows' own copy of this process's environment: what a new process is given

    def set_(name, value):
        theirs.pop(name, None) if value is None else theirs.__setitem__(name, value)

    def shell_execute_ex(info):
        seen.append(dict(theirs))
        assert os.environ == appkata                            # Python's copy, which AppKata reads, is never the app's
        if ends == "raises":
            raise OSError("the shell")
        return ends == "started"
    monkeypatch.setattr(windows, "_set_for_new_processes", set_)
    shell32 = type("shell32", (), {"ShellExecuteExW": staticmethod(shell_execute_ex)})
    monkeypatch.setattr(ctypes, "windll", type("windll", (), {"shell32": shell32, "kernel32": object()}), raising=False)
    monkeypatch.setattr(ctypes, "GetLastError", lambda: 1223, raising=False)
    if ends == "raises":
        with pytest.raises(OSError, match="the shell"):
            windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True)
    else:       # a marked download's start (launch), and a setup's or an uninstaller's are the same call
        windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True)
        assert windows.shell_execute("setup.exe", "/S", wait=False) == (0 if ends == "started" else 1223)
    assert seen and all(given == user for given in seen)        # the program's: the user's, with nothing of AppKata's own
    assert theirs == appkata and os.environ == appkata          # ...and put back, however the start ended
    assert windows.as_a_started_program.in_flight == 0
    # where this process holds nothing of its own, nothing is changed
    monkeypatch.setattr(os, "environ", dict(user))
    theirs.clear(), theirs.update(user)
    monkeypatch.setattr(windows, "_set_for_new_processes", lambda *a: pytest.fail("nothing to change"))
    with windows.as_a_started_program():
        pass


# PR #1018's review, P1-1 and P1-2: the swap was one at a time, behind a lock held for the whole of ShellExecuteEx,
# which lasts as long as Windows' own prompt for the start is open. Open runs on the window's thread, and the zone
# warning for a marked file is a dialog on that thread whose message loop takes the window's clicks: a second Open
# then ran inside the first, waited for a lock its own thread held, and AppKata hung for good. And while another
# thread's start waited at its prompt (an install's setup at SmartScreen's), an Open waited with it, the window
# frozen. How it slipped past: the swap's test ran one start to its end, and asserted the lock was held. The class is
# a lock held across a call into the system that can wait for the user, taken on the thread that draws the window.
# Every start through the shell wants the same environment, so the starts in flight are counted: the first makes
# Windows' copy the started program's, the last puts it back, and none waits for another. Both ways in are run here,
# each on a thread of its own so that a start that waits fails the test instead of hanging it.
def _the_shell(monkeypatch, tmp_path, shell_execute_ex):
    import ctypes
    from appkata_core import platform, windows
    user, appkata = _as_the_windows_build(monkeypatch, tmp_path)
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(windows, "IS_WINDOWS", True)
    theirs = dict(appkata)                      # Windows' own copy of this process's environment
    monkeypatch.setattr(windows, "_set_for_new_processes", lambda name, value: theirs.pop(name, None) if value is None else theirs.__setitem__(name, value))
    shell32 = type("shell32", (), {"ShellExecuteExW": staticmethod(lambda info: shell_execute_ex(info, theirs))})
    monkeypatch.setattr(ctypes, "windll", type("windll", (), {"shell32": shell32, "kernel32": object()}), raising=False)
    monkeypatch.setattr(ctypes, "GetLastError", lambda: 0, raising=False)
    return user, appkata, theirs


def test_a_start_through_the_shell_made_inside_another_on_the_same_thread_goes_ahead(monkeypatch, tmp_path):
    import threading
    from appkata_core import windows
    seen, depth = [], [0]

    def shell_execute_ex(info, theirs):
        depth[0] += 1
        seen.append((depth[0], "given", dict(theirs)))
        if depth[0] < 3:        # the prompt's own message loop runs the window's click: Open again, and once more inside that
            windows.launch(os.path.join(str(tmp_path), "apps", f"other{depth[0]}.exe"), through_shell=True)
            seen.append((depth[0], "after the one inside", dict(theirs)))      # this start's prompt is still open
        depth[0] -= 1
        return True
    user, appkata, theirs = _the_shell(monkeypatch, tmp_path, shell_execute_ex)
    click = threading.Thread(target=lambda: windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True), daemon=True)
    click.start()
    click.join(10)
    assert not click.is_alive(), "the second Open waits for the first, on the thread the first runs on"
    assert [(d, what) for d, what, _ in seen] == [(1, "given"), (2, "given"), (3, "given"), (2, "after the one inside"), (1, "after the one inside")]
    assert all(given == user for _, _, given in seen)           # each is given the user's, and an inner one's end puts nothing back
    assert theirs == appkata and windows.as_a_started_program.in_flight == 0       # the last one out does


def test_a_start_through_the_shell_never_waits_for_another_threads_start_at_its_prompt(monkeypatch, tmp_path):
    import threading
    from appkata_core import windows
    at_the_prompt, answered, seen = threading.Event(), threading.Event(), []

    def shell_execute_ex(info, theirs):
        file = info._obj.lpFile                 # the structure ShellExecuteEx is handed, by reference
        seen.append((file, dict(theirs)))
        if file == "setup.exe":          # an install's setup, on its worker, at SmartScreen's prompt
            at_the_prompt.set()
            assert answered.wait(20)
            seen.append(("setup.exe, answered", dict(theirs)))
        return True
    user, appkata, theirs = _the_shell(monkeypatch, tmp_path, shell_execute_ex)
    worker = threading.Thread(target=lambda: windows.shell_execute("setup.exe", "/S", wait=False), daemon=True)
    worker.start()
    try:
        assert at_the_prompt.wait(10)
        app = os.path.join(str(tmp_path), "apps", "app.exe")
        click = threading.Thread(target=lambda: windows.launch(app, through_shell=True), daemon=True)      # Open, on the window's thread
        click.start()
        click.join(10)
        assert not click.is_alive(), "Open waits, and the window with it, until the other start's prompt is answered"
        assert seen == [("setup.exe", user), (app, user)]
        assert theirs == user and windows.as_a_started_program.in_flight == 1      # the setup's start is still in flight: nothing is put back under it
    finally:
        answered.set()
        worker.join(10)
    assert not worker.is_alive() and seen[-1] == ("setup.exe, answered", user)
    assert theirs == appkata and os.environ == appkata and windows.as_a_started_program.in_flight == 0
    # a start whose swap fails changes nothing for the ones after it: what it wrote is put back, and it isn't counted
    wrote = []

    def refuses(name, value):
        wrote.append((name, value))
        if len(wrote) == 2:
            raise OSError("SetEnvironmentVariableW")
        theirs.pop(name, None) if value is None else theirs.__setitem__(name, value)
    monkeypatch.setattr(windows, "_set_for_new_processes", refuses)
    with pytest.raises(OSError, match="SetEnvironmentVariableW"):
        windows.launch(app, through_shell=True)
    assert theirs == appkata and windows.as_a_started_program.in_flight == 0 and len(seen) == 3


# PR #1018's review, P1-3: the swap takes the build's own folders (PyInstaller's, and PySide6's in it) out of the
# `PATH` of Windows' copy, and Windows' loader reads that copy: a Qt plugin loaded for the first time while a
# start's prompt is open looks there for the Qt libraries it is linked to, and finds none. The swap's own text said
# nothing of AppKata's sees the change. How it slipped past: the swap was judged by who reads the environment's
# names, and the loader reads `PATH` without anyone's asking. The class is a change to a copy others read, judged
# by this source's readers alone. A library whose name is in the process is looked for nowhere, so the build's own
# are loaded before the first change, each once and none a second time. Windows' part is the VM's to show (a
# plugin loaded with a prompt open); here the order and the choice are held with stand-ins.
def test_the_builds_own_libraries_are_in_the_process_before_the_first_start_through_the_shell_changes_path(monkeypatch, tmp_path):
    from appkata_core import windows
    loads = []

    def shell_execute_ex(info, theirs):
        loads.append(("a start", theirs.get("PATH")))
        return True
    user, appkata, theirs = _the_shell(monkeypatch, tmp_path, shell_execute_ex)
    home = tmp_path / "AppKata" / "_internal"
    (home / "PySide6" / "plugins" / "tls").mkdir(parents=True)
    for name in ("PySide6/Qt6Core.dll", "PySide6/Qt6Svg.DLL", "PySide6/Qt6Network.dll", "PySide6/msvcp140.dll", "PySide6/broken.dll",
                 "PySide6/QtCore.pyd", "PySide6/plugins/tls/qopensslbackend.dll", "libssl-3-x64.dll", "python312.dll", "_ssl.pyd"):
        (home / name).write_bytes(b"")
    in_the_process = {"qt6core.dll", "msvcp140.dll", "python312.dll"}         # Windows' names have no case

    def load(path):
        loads.append(("loaded", os.path.relpath(path, home).replace(os.sep, "/"), theirs.get("PATH")))
        if path.endswith("broken.dll"):
            raise OSError("not a library")
        return path
    monkeypatch.setattr(windows, "_own_libraries", [])
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", False)
    real = windows.load_own_libraries
    monkeypatch.setattr(windows, "load_own_libraries", lambda: real(loaded=lambda name: name.lower() in in_the_process, load=load))
    windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True)
    windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True)
    # each library of the two folders that no loaded module has the name of, by its full path, Qt's folder first;
    # no plugin (it is loaded by its path when used), no Python module, and none twice
    assert [l[1] for l in loads if l[0] == "loaded"] == ["PySide6/Qt6Network.dll", "PySide6/Qt6Svg.DLL", "PySide6/broken.dll", "libssl-3-x64.dll"]
    # ...all of them while `PATH` still had the build's folders, before the first start, and once for the process
    assert [l[0] for l in loads] == ["loaded"] * 4 + ["a start"] * 2
    assert all(l[2] == appkata["PATH"] for l in loads if l[0] == "loaded") and all(l[1] == user["PATH"] for l in loads if l[0] == "a start")
    assert str(home) in appkata["PATH"] and str(home) not in user["PATH"]
    assert windows._own_libraries == [str(home / "PySide6" / "Qt6Network.dll"), str(home / "PySide6" / "Qt6Svg.DLL"), str(home / "libssl-3-x64.dll")]
    # one that fails to load stops no start, nor does the loading itself
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", False)
    monkeypatch.setattr(windows, "load_own_libraries", lambda: (_ for _ in ()).throw(RuntimeError("the loader")))
    windows.launch(os.path.join(str(tmp_path), "apps", "app.exe"), through_shell=True)
    assert [l[0] for l in loads].count("a start") == 3 and theirs == appkata
    # where this isn't the build there is nothing to load, and off Windows nothing is asked of it
    assert real(home="") == []
    monkeypatch.setattr(windows, "IS_WINDOWS", False)
    assert real(home=str(home)) == []
    assert "Windows' loader" in windows.as_a_started_program.__doc__       # the swap's text names the one reader this process has
    import reqdocs
    assert ("Starts made at the same moment share that change and none waits for another's prompt from Windows; AppKata's own "
            "libraries are loaded before the first one, so none is looked for in the user's `PATH` meanwhile."
            ) in " ".join(reqdocs.item("R15.16").split())


# PR #1018's Windows VM run at 0a24ee4, item 1: the Windows build's start (PyInstaller's bootloader) names its folder to
# Windows' loader (SetDllDirectoryW), a new process inherits that whatever environment it is given, and nothing put it
# back: every program AppKata started looked in ...\AppKata\_internal before Windows' own folder for a library asked
# for by name (the C++ runtime, OpenSSL, SQLite, Python), where the same program from Explorer has no such folder. How
# it slipped past: #982 asked what a started program is given and read the environment alone, as did every test and
# the first VM run; the folder for the loader is no name in it. The class is what a new process inherits from this
# one that no argument of its start carries, and it has one home, the swap around a start (as_a_started_program), so
# every road is held to be inside it: each is run here with stand-ins for Windows' two calls, and the source's own
# starts in windows.py are read for it.
def test_no_started_program_inherits_the_builds_folder_for_windows_loader(monkeypatch, tmp_path):
    import ast
    import inspect
    import subprocess
    from appkata_core import applog, windows
    seen = []

    def shell_execute_ex(info, theirs):
        seen.append(("the shell", named[0]))
        if inside:                              # a prompt's own message loop runs another start, which ends first
            inside.pop()()
            seen.append(("the shell, after the one inside", named[0]))
        return True
    user, appkata, theirs = _the_shell(monkeypatch, tmp_path, shell_execute_ex)
    home = str(tmp_path / "AppKata" / "_internal")
    named, calls, inside = [home], [], []         # the folder this process has named for Windows' loader
    monkeypatch.setattr(windows, "_dll_folder", lambda: named[0] or "")
    monkeypatch.setattr(windows, "_set_dll_folder", lambda folder: (calls.append(folder), named.__setitem__(0, folder)))
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", False)
    said = windows.load_own_libraries.__doc__
    monkeypatch.setattr(windows, "load_own_libraries", lambda: seen.append(("the build's own are loaded", named[0])))
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: seen.append((os.path.basename(cmd[0]), named[0])))
    monkeypatch.setattr(windows, "run_hidden", lambda cmd, **kw: seen.append((cmd[0], named[0])) or subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(applog, "OS", "windows")
    from appkata_core import desktop
    monkeypatch.setattr(desktop, "OS", "windows")
    monkeypatch.setattr(os, "startfile", lambda what: seen.append(("the shell's own start", named[0])), raising=False)
    app = os.path.join(str(tmp_path), "apps", "app.exe")
    roads = {
        "Open, by its program": lambda: windows.launch(app),
        "Open, through the shell": lambda: windows.launch(app, through_shell=True),
        "a setup or an uninstaller": lambda: windows.shell_execute("setup.exe", "/S", wait=False),
        "an MSIX app's PowerShell": lambda: windows.powershell("Start-Process x", started=True),
        "the editor a log opens in": lambda: applog.open_in_editor(str(tmp_path / "AppKata.log")),
        # CR1 #1015: the two roads through `os.startfile`, the shell's own start, which #1018 left outside the swap
        "the file manager a folder opens in": lambda: desktop.open_folder(str(tmp_path / "apps")),
        "the program a link opens in": lambda: desktop.open_link("https://example.org/jo/app"),
    }
    for road, start in roads.items():
        del seen[:], calls[:]
        start()
        starts = [s for s in seen if s[0] != "the build's own are loaded"]
        assert len(starts) == 1 and starts[0][1] is None, (road, seen)      # at its start no folder is named: Windows' own order
        assert calls == [None, home] and named[0] == home, (road, calls)    # ...and after it the build's is, for AppKata's own loads
        assert windows.as_a_started_program.in_flight == 0
    # the build's own libraries were in the process before the folder was first taken away, once
    del seen[:], calls[:]
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", False)
    monkeypatch.setattr(os, "environ", dict(user))      # nothing of the environment to change: the folder alone asks for them
    theirs.clear(), theirs.update(user)
    windows.launch(app)
    windows.launch(app)
    assert seen == [("the build's own are loaded", home), ("app.exe", None), ("app.exe", None)] and calls == [None, home, None, home]
    # starts in flight together are counted: a start inside another, and one inside that, take nothing away twice,
    # and the folder is named again only when the last of them leaves
    del seen[:], calls[:]
    inside += [lambda: (windows.launch(app), seen.append(("in flight", windows.as_a_started_program.in_flight, list(calls)))),
               lambda: windows.launch(app, through_shell=True)]
    windows.shell_execute("setup.exe", "/S", wait=False)
    assert seen == [("the shell", None), ("the shell", None), ("app.exe", None), ("in flight", 2, [None]),
                    ("the shell, after the one inside", None), ("the shell, after the one inside", None)]
    assert calls == [None, home] and named[0] == home and windows.as_a_started_program.in_flight == 0
    # a start that raises puts it back too
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: (_ for _ in ()).throw(OSError("no such program")))
    with pytest.raises(OSError, match="no such program"):
        windows.launch(app)
    assert named[0] == home and windows.as_a_started_program.in_flight == 0
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: seen.append((os.path.basename(cmd[0]), named[0])))
    # a command of AppKata's own, run to its end, enters no swap of its own for its whole run: its start alone is
    # inside one, made at the door every start of `subprocess` goes through (the test after this one; CR1 #1027)
    del calls[:]
    windows.powershell("Get-AppxPackage")
    assert calls == []
    # where no folder is named (a run from source) nothing is set, and Windows refusing either call stops no start
    named[0] = None
    windows.launch(app)
    assert calls == []
    monkeypatch.setattr(windows, "_dll_folder", lambda: (_ for _ in ()).throw(OSError("kernel32")))
    windows.launch(app)
    named[0] = home
    monkeypatch.setattr(windows, "_dll_folder", lambda: home)
    monkeypatch.setattr(windows, "_set_dll_folder", lambda folder: (_ for _ in ()).throw(OSError("kernel32")))
    del seen[:]
    windows.launch(app)
    assert seen == [("app.exe", home)] and windows.as_a_started_program._folder == ""       # not taken away, so not put back
    # the class: each start windows.py makes itself (a process left running, the shell's call, the PowerShell given a
    # started program's environment) is written inside the swap
    tree = ast.parse(inspect.getsource(windows))
    swapped = {id(n) for w in ast.walk(tree) if isinstance(w, ast.With) and any("as_a_started_program" in ast.unparse(i.context_expr) for i in w.items)
               for n in ast.walk(w)}
    starts = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and
              (getattr(n.func, "attr", "") in ("Popen", "ShellExecuteExW", "startfile") or
               (getattr(n.func, "id", "") == "run_hidden" and "child_env" in ast.unparse(n)))]
    assert len(starts) == 3 and all(id(n) in swapped for n in starts), [ast.unparse(n)[:60] for n in starts if id(n) not in swapped]
    assert "SetDllDirectoryW" in windows.as_a_started_program.__doc__ and "SetDllDirectoryW" in said
    import reqdocs
    assert ("nor is AppKata's own folder the first place Windows looks for a started program's libraries, which is Windows' own "
            "order, as from Explorer") in " ".join(reqdocs.item("R15.16").split())
    assert "its own folder in `PATH` and as the first place Windows looks for a program's libraries" in " ".join(reqdocs.item("R1.3").split())

# PR #1018's review, P1-4: with every started program given the user's environment, AppKata's own setup lost
# `--data-dir`'s folder, which had reached it as `APPKATA_DATA`, and so did the AppKatas the setup starts: the
# reason of `--setup-stopped` went to the default folder, where no AppKata waited for it, and `--after-update`
# opened the new version there. How it slipped past: #982's fix was asked what an app is given, and one started
# program starts AppKata again. The class is something that reached a program by the environment alone, lost when
# the environment is made the user's. What an AppKata is to keep goes by argument: AppKata tells its setup the
# folder, and the setup gives it to each AppKata it starts. Setup's own part is the VM's (an update from an
# AppKata on a folder of its own); here each half is held to the other's words.
def test_appkatas_own_setup_is_told_data_dirs_folder_and_gives_it_to_each_appkata_it_starts(env, server, monkeypatch, tmp_path):
    import re
    import reqdocs
    from appkata import app
    from appkata_core import install, platform
    rec = _own_setup_downloaded(env, server, monkeypatch)
    started = []
    monkeypatch.setattr(w, "authenticode", lambda path: ("NotSigned", ""))
    monkeypatch.setattr(w, "shell_execute", lambda program, args="", **how: started.append(args) or 0)
    folder = os.environ["APPKATA_DATA"]
    monkeypatch.setattr(platform, "_own", {"APPKATA_DATA": None})       # this AppKata was started with `--data-dir`
    assert platform.own_data_dir() == folder and "APPKATA_DATA" not in platform.child_env(frozen_home="")
    assert install.start_own_setup(rec, "/VERYSILENT /RELAUNCH=1") == 0
    monkeypatch.setattr(platform, "_own", {})                           # ...and with none: nothing is added
    assert platform.own_data_dir() == "" and install.start_own_setup(rec, "/VERYSILENT /RELAUNCH=1") == 0
    assert started == [f'/VERYSILENT /RELAUNCH=1 /DATADIR="{folder}"', "/VERYSILENT /RELAUNCH=1"]
    # the setup's half: the name it reads is the one AppKata writes, and every start it makes of AppKata takes the argument
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "windows", "appkata.iss"), encoding="utf-8") as f:
        iss = f.read()
    assert "ExpandConstant('{param:DATADIR|}')" in iss and "Result := ' --data-dir \"' + Folder + '\"';" in iss
    starts = [line.strip() for line in iss.splitlines() if re.search(r"^Filename:.*Check: WantRelaunch|ExecAsOriginalUser\(", line.strip())]
    assert len(starts) == 4 and "--after-update{code:DataDirArgument}" in starts[0] and "'--setup-stopped=other-account' + DataDirArgument('')" in starts[1]
    assert "'--setup-stopped=held-by-another-account' + DataDirArgument('')" in starts[2]       # (the walk thru of Dec 31, item 44)
    assert "'--setup-stopped=failed' + DataDirArgument('')" in starts[3]        # (CR1, #869)
    # ...which is one AppKata's own start knows beside each of the setup's words
    for word in ("--after-update", "--setup-stopped=other-account", "--setup-stopped=held-by-another-account", "--setup-stopped=failed"):
        assert app.parser().parse_args([word, "--data-dir", folder]).data_dir == folder
    assert ("AppKata's own setup is such a program too: an AppKata it starts is given `--data-dir`'s folder as that argument (R2.11.5)."
            ) in " ".join(reqdocs.item("R1.3").split())

# CR1, #958 (the owner's decision B, walk thru of Dec 27). AppKata's own update kept, and at Restart AppKata ran, a
# setup nothing verified: no checksum in its release and no Authenticode signature, which is R4.4's rule for any app
# ("Unverified downloads can still be installed") applied to the one file that replaces the program doing the
# checking, with administrator rights for Everyone. How it slipped past: the test below held exactly that, an
# unsigned setup with no checksum recorded as "unverified" and kept. The class is a rule for every app applied to
# AppKata's own, so each way a setup is or isn't verified is made here: kept with a checksum or a valid signature,
# refused with neither, whatever the signature's state is short of valid.
@pytest.mark.parametrize("status", ["NotSigned", "", "UnknownError", "NotTrusted"])
def test_appkatas_own_setup_that_nothing_verifies_is_refused_and_not_kept(env, server, monkeypatch, tmp_path, status):
    import re
    import reqdocs
    from appkata_core import install
    from appkata_core.platform import data_dir
    with pytest.raises(install.OwnSetupRefused) as e:       # the error the window says as it is (test_backend.py, P1-8)
        _own_setup_downloaded(env, server, monkeypatch, status, checksum=False)
    assert str(e.value) == "Update not installed: download unverified (no checksum, no signature)"
    assert env.one("SELECT record FROM installs WHERE url=?", (APP["url"],)) is None        # nothing recorded: no setup waits
    kept = [os.path.join(folder, f) for folder, _, files in os.walk(data_dir()) for f in files if f.lower().endswith((".exe", ".part"))]
    assert kept == []                                           # ...and nothing of it is kept, to be run or resumed
    r = re.sub(r"\s+", " ", reqdocs.item("R2.11.5"))
    assert ("But a setup of its own that nothing verifies, with no checksum in its release and no valid Authenticode signature "
            "(R4.4's Unverified), is refused, where any other app's can still be installed: AppKata says \"Update not installed: "
            "download unverified (no checksum, no signature)\", keeps nothing of it and runs nothing.") in r
    assert "Unverified downloads can still be installed, but for AppKata's own Windows setup (R2.11.5)." in re.sub(r"\s+", " ", reqdocs.item("R4.4"))


def test_appkatas_own_setup_with_a_valid_signature_and_no_checksum_is_verified_and_kept(env, server, monkeypatch):
    rec = _own_setup_downloaded(env, server, monkeypatch, "Valid", "AppKata", checksum=False)
    assert (rec["verified"], rec["signer"], rec["pendingSignature"]) == ("signed", "AppKata", "Valid") and os.path.isfile(rec["pendingSetup"])


@pytest.mark.parametrize("status, signer, verified", [("NotSigned", "", "checksum"), ("Valid", "AppKata", "signed"), ("", "", "checksum")])
def test_appkatas_own_setup_is_recorded_with_the_checksum_and_the_signature_it_was_verified_with(env, server, monkeypatch, status, signer, verified):
    import hashlib
    import json
    rec = _own_setup_downloaded(env, server, monkeypatch, status, signer)
    assert rec["pendingSha256"] == hashlib.sha256(b"MZ the new setup").hexdigest()
    assert (rec["pendingSignature"], rec["verified"], rec["signer"]) == (status, verified, signer)
    stored = json.loads(env.one("SELECT record FROM installs WHERE url=?", (APP["url"],))["record"])
    assert stored == rec and open(rec["pendingSetup"], "rb").read() == b"MZ the new setup"


def test_appkatas_own_setup_is_held_from_its_check_until_it_has_ended(env, server, monkeypatch):
    # what is downloaded is what start_own_setup starts, and it holds the file as open_held gives it
    # across the read, the signature's check, the start and the setup's whole run, which it waits
    # for without a limit (CR1, #638): each of them sees it open
    from appkata_core import install
    rec = _own_setup_downloaded(env, server, monkeypatch)
    did, held = [], []
    opened = w.open_held

    def open_held(file):
        held.append(opened(file))
        did.append(("held", file))
        return held[-1]

    def authenticode(path):
        did.append(("signature", path, held[-1].closed))
        return "NotSigned", ""

    def shell_execute(program, args="", elevate=False, wait=True, **how):
        did.append(("started and waited for", program, args, elevate, wait, how.get("timeout"), held[-1].closed))
        return 0
    monkeypatch.setattr(w, "open_held", open_held)
    monkeypatch.setattr(w, "authenticode", authenticode)
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    file = rec["pendingSetup"]
    assert install.start_own_setup(rec, "/VERYSILENT") == 0
    assert did == [("held", file), ("signature", file, False),
                   ("started and waited for", file, "/VERYSILENT", False, True, float("inf"), False)]
    assert held[0].closed                                       # and let go once the setup has ended
    del did[:]
    with open(file, "ab") as f:
        f.write(b"!")
    with pytest.raises(install.SetupChanged, match="changed after it was checked"):
        install.start_own_setup(rec, "/VERYSILENT")
    assert did == [("held", file)] and held[1].closed           # read as held, and nothing asked of Windows about another file

    def refused(file):
        e = PermissionError(13, "The process cannot access the file because it is being used by another process")
        e.winerror = refused.code                               # as Python has Windows' error there
        raise e
    monkeypatch.setattr(w, "open_held", refused)
    # ...which says nothing of the file: not run, and no SetupChanged, whose end is the file deleted (#845's review, U01-4)
    for refused.code in (32, 33):
        with pytest.raises(install.SetupUnchecked, match="another program has the downloaded setup open. Restart to try again"):
            install.start_own_setup(rec, "/VERYSILENT")
    assert not issubclass(install.SetupUnchecked, install.SetupChanged) and os.path.isfile(file)
    # ...and only Windows' word for "open elsewhere" is that: an open refused for good is no setup to keep (#845's review, N5)
    for refused.code in (5, 225, 2, None):
        with pytest.raises(install.SetupChanged, match="can't be opened .*. Update again") as e:
            install.start_own_setup(rec, "/VERYSILENT")
        assert "another program" not in str(e.value)
    assert install._OPEN_ELSEWHERE == (32, 33)

    def gone(file):
        raise FileNotFoundError(2, "The system cannot find the file specified")
    monkeypatch.setattr(w, "open_held", gone)                   # gone between the look and the open: that is the file's own news
    with pytest.raises(install.SetupChanged, match="downloaded setup missing. Update again"):
        install.start_own_setup(rec, "/VERYSILENT")


@pytest.mark.parametrize("recorded, now, ends", [
    ("Valid", "", "unchecked"),                 # the check gave no answer: nothing is known of the file
    ("Valid", "Valid", "run"),
    ("Valid", "NotSigned", "changed"),          # an answer, and another one: the file's signature no longer checks
    ("Valid", "NotTrusted", "changed"),
    ("Valid", "HashMismatch", "changed"),
    ("NotSigned", "HashMismatch", "changed"),
    ("NotSigned", "", "run"),                   # no signature to lose: judged by its checksum alone, as it was
    ("", "", "run"),
    ("", "NotSigned", "run"),
    # #845's review, N3: no verdict at the download (not signed, not trusted, no answer) and Valid now, with the
    # SHA-256 the same, is the file that was verified, and better verified. Each was deleted as a changed setup:
    # the table had one such row, written as the code answered it, and none for a download whose check gave no answer.
    ("NotSigned", "Valid", "run"),
    ("", "Valid", "run"),
    ("NotTrusted", "Valid", "run"),
    ("NotTrusted", "NotSigned", "run"),
    ("", "HashMismatch", "changed"),            # ...and a signature that is broken now stops it, whatever it was
    ("NotTrusted", "HashMismatch", "changed"),
    ("NotTrusted", "", "run"),
])
def test_a_signature_check_that_gives_no_answer_is_no_changed_setup(env, server, monkeypatch, recorded, now, ends):
    # #845's review, U01-4. How it slipped past: the recheck's tests gave it an answer each time; windows.authenticode's
    # own failure ("", "") was read as a verdict, the same one NotSigned has. Every pair of then and now is asked here.
    from appkata_core import install
    rec = {**_own_setup_downloaded(env, server, monkeypatch), "pendingSignature": recorded}
    started = []
    monkeypatch.setattr(w, "authenticode", lambda path: (now, ""))
    monkeypatch.setattr(w, "shell_execute", lambda program, args="", **how: started.append(program) or 0)
    if ends == "run":
        assert install.start_own_setup(rec, "/VERYSILENT") == 0 and started == [rec["pendingSetup"]]
    else:
        with pytest.raises(install.SetupUnchecked if ends == "unchecked" else install.SetupChanged) as e:
            install.start_own_setup(rec, "/VERYSILENT")
        assert type(e.value) is (install.SetupUnchecked if ends == "unchecked" else install.SetupChanged) and started == []
        assert ("Restart to try again" in str(e.value)) == (ends == "unchecked")
        assert ("Update again" in str(e.value)) == (ends == "changed") and "AppKata" not in str(e.value)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        req = f.read()
    assert ("A setup that wasn't signed at the download, or whose signature Windows couldn't check then, was verified by its SHA-256 "
            "alone: a signature that checks at the restart changes nothing, and it is run."
            ) in " ".join(req[req.index("R2.11.5. "):req.index("R2.11.6. ")].split())


# ---------------------------------------------------------------- the data folder's lock (R1.9)
# PR #970's VM run 3, finding 1 (pass 3's P3-3, #987). The lock was Windows' on the file's first byte, on a handle
# open for writing. A lock of Windows' on bytes is no word to the others as `flock` is: it refuses every read that
# asks for those bytes, and a handle open for writing refuses whoever opens the file for readers only. So while
# AppKata ran, no program read `appkata.lock`, and one that held any bytes (it is never emptied) couldn't be copied:
# Explorer, robocopy and Copy-Item stopped at it, and a backup of the data folder broke.
# How it slipped past: the lock's tests were made on Linux, whose lock stops no read, with a stand-in for Windows
# that only wrote down that it was called, and they are in tests/test_backend.py, which the Windows suite skips
# whole (no PySide6 in its Python, #981): no test of the lock ever ran where the lock is Windows'. The class is a
# lock that also locks what others read. So the lock is in a module the Windows suite loads, and it is asked two
# ways: by processes, on whichever system the suite runs (on Windows that is the lock itself), and on every system
# with a stand-in that keeps Windows' two rules, as the VM showed them, and refuses what Windows refused.
_OLD_LINES = b"4364\nappkata\nTESTERW-O0QD1QP\n3c9d15eb-724e-4004-a5d6-8738468b0f44\n"     # an older AppKata's (Qt's lock file)
_HOLDS_THE_LOCK = "import sys, time; from appkata_core import platform; print(platform.hold_lock(sys.argv[1])[0], flush=True); time.sleep(120)"


@pytest.mark.parametrize("holds, ended", [(b"", "kill"), (_OLD_LINES, "terminate")], ids=["empty, killed", "an older AppKata's lines, terminated"])     # on Windows both are TerminateProcess
def test_the_data_folders_lock_is_one_processs_and_its_file_stays_readable_and_copyable(tmp_path, holds, ended):
    import shutil
    import subprocess
    import sys
    from appkata_core import platform
    path = tmp_path / "data" / "appkata.lock"
    path.parent.mkdir()
    path.write_bytes(holds)
    (path.parent / "appkata.db").write_bytes(b"beside it")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    holder = subprocess.Popen([sys.executable, "-c", _HOLDS_THE_LOCK, str(path)], env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        assert platform.hold_lock(str(path)) == (False, -1)     # a second taker is refused while the first lives
        assert path.read_bytes() == holds                       # ...and the file is anyone's to read
        with open(path, "rb") as f:
            assert f.read(1 << 20) == holds
        assert shutil.copyfile(path, tmp_path / "one") and (tmp_path / "one").read_bytes() == holds
        shutil.copytree(path.parent, tmp_path / "backup")       # ...and to copy, alone and with its folder
        assert sorted(os.listdir(tmp_path / "backup")) == ["appkata.db", "appkata.lock"] and (tmp_path / "backup" / "appkata.lock").read_bytes() == holds
        if os.name == "nt":                                     # Windows' own copy, which stopped at the file even when it was empty
            ran = subprocess.run(["cmd", "/c", "copy", "/y", str(path), str(tmp_path / "cmd.lock")], capture_output=True, text=True)
            assert ran.returncode == 0 and (tmp_path / "cmd.lock").read_bytes() == holds, ran.stdout + ran.stderr
        assert platform.hold_lock(str(path)) == (False, -1)     # none of which took anything from its holder
        getattr(holder, ended)()
        holder.wait(30)
        got, fd = platform.hold_lock(str(path))                 # the lock went when its holder ended, with nothing cleaned up
        assert got is True and fd >= 0
        assert platform.hold_lock(str(path)) == (False, -1)     # ...and is this process's now, on that one open file
        os.close(fd)
        got, fd = platform.hold_lock(str(path))
        assert got is True
        os.close(fd)
    finally:
        holder.kill()
        holder.communicate()
    assert path.read_bytes() == holds                           # never written, never removed
    import reqdocs
    # CR1, #1006: the sentence went on "so a copy of the data folder made then is whole", which the lock can't give:
    # the folder holds a database that is being written (#1005). It says what the lock gives, of the lock's file alone.
    said = " ".join(reqdocs.item("R1.9").split())
    assert "The lock stops no other program reading or copying that file while AppKata runs. " in said
    assert "is whole" not in said


class _WindowsFiles:
    """Windows' two rules for a file others have open, as VM run 3 showed them on `appkata.lock`
    (09-item9-P3-3-*): a program that opens a file for readers only (`ReadAllBytes`, `Get-FileHash`) is
    refused while any handle is open for writing (a sharing violation, 0x80070020); and a read is
    refused when the bytes it asks for, which is the size of its buffer and not what the file holds,
    meet a locked byte of another handle's (a lock violation, 0x80070021). A copy reads the whole
    file, and nothing of an empty one. It stands in for what the lock calls on Windows: kernel32's
    `LockFileEx` and `msvcrt.get_osfhandle`, and `msvcrt.locking`, which the lock was before."""
    SHARING, LOCKED = 32, 33

    def __init__(self, monkeypatch):
        import ctypes
        import sys
        import types
        self.handles, self.error = {}, 0        # fd: [path, open for writing, [(first byte, bytes) locked]]
        opens, closes = os.open, os.close

        def opened(path, flags, *a, **k):
            fd = opens(path, flags, *a, **k)
            if os.fspath(path).endswith("appkata.lock"):
                self.handles[fd] = [os.fspath(path), bool(flags & (os.O_RDWR | os.O_WRONLY)), []]
            return fd

        self.closed_locked = []                 # each handle closed with a lock still on it: its locks are let go when Windows gets to it

        def closed(fd):
            gone = self.handles.pop(fd, None)   # a handle's locks go with it
            if gone and gone[2]:
                self.closed_locked.append(gone[2])
            closes(fd)
        monkeypatch.setattr(os, "open", opened)
        monkeypatch.setattr(os, "close", closed)
        monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(get_osfhandle=lambda fd: fd, locking=self.locking, LK_NBLCK=2))
        # kernel32 as ctypes gives it: a call is made as its `argtypes` and `restype` say, which are whatever was set on it,
        # and Windows' error is kept for `get_last_error` only where the library was asked for with `use_last_error`
        # (CR1, #1008: the stand-in took any arguments and any library, so no test off Windows saw the binding)
        self.asked, self.kept_error = [], False

        class Call:
            argtypes = restype = None

            def __init__(call, does):
                call.does = does

            def __call__(call, *args):
                self.asked.append((call.does.__name__, call.argtypes, call.restype))
                return call.does(*args)

        def win_dll(name, use_last_error=False):
            assert name == "kernel32"
            self.kept_error = use_last_error
            return types.SimpleNamespace(LockFileEx=Call(self.lock_file_ex), UnlockFileEx=Call(self.unlock_file_ex))
        monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: self.error if self.kept_error else 0, raising=False)

    def _met(self, path, first, n, but=None):
        return any(first < at + m and at < first + n for fd, h in self.handles.items() if h[0] == path and fd != but for at, m in h[2])

    @staticmethod
    def _offset(overlapped):
        """The offset an OVERLAPPED carries, read as Windows reads it, from its bytes: two pointers, then the low and
        the high 32 bits, then a handle. Never by the fields' names, which say nothing of where they are."""
        import ctypes
        import struct
        at = overlapped._obj                    # ctypes.byref's
        raw = ctypes.string_at(ctypes.addressof(at), ctypes.sizeof(at))
        assert len(raw) == struct.calcsize("PPIIP")
        _internal, _internal_high, low, high, _event = struct.unpack("PPIIP", raw)
        return low | high << 32

    def lock_file_ex(self, handle, flags, reserved, low, high, overlapped):
        first, n = self._offset(overlapped), low | high << 32
        assert flags == 3 and reserved == 0 and n > 0           # for this handle alone, and without waiting
        if self.error not in (0, self.LOCKED):                  # the system's other refusals (set by the test)
            return 0
        if self._met(self.handles[handle][0], first, n, but=handle):
            self.error = self.LOCKED
            return 0
        self.handles[handle][2].append((first, n))
        self.error = 0
        return 1

    def unlock_file_ex(self, handle, reserved, low, high, overlapped):
        assert reserved == 0
        locked, this = self.handles[handle][2], (self._offset(overlapped), low | high << 32)
        if this not in locked:                  # only a range that was locked, by its own bounds: else Windows' error 158
            return 0
        locked.remove(this)
        return 1

    def locking(self, fd, mode, n):             # LockFile at the handle's own position: the lock as it was
        import errno
        first = os.lseek(fd, 0, os.SEEK_CUR)
        if self._met(self.handles[fd][0], first, n, but=fd):
            raise OSError(errno.EACCES, "Permission denied")
        self.handles[fd][2].append((first, n))

    def reads(self, path, for_readers_only=False, buffer=4096):
        """Another program's read of the whole file, `buffer` bytes asked for at a time."""
        path = os.fspath(path)
        if for_readers_only and any(h[1] for h in self.handles.values() if h[0] == path):
            raise PermissionError(self.SHARING, "being used by another process")
        size, at = os.path.getsize(path), 0
        while True:
            if self._met(path, at, buffer):
                raise PermissionError(self.LOCKED, "another process has locked a portion of the file")
            if at >= size:
                return size
            at += min(buffer, size - at)

    def copies(self, path, buffer=1 << 20):
        return self.reads(path, buffer=buffer) if os.path.getsize(path) else 0


def _the_binding_is_windows_own(win, platform):
    """CR1, #1008: what the lock's calls into kernel32 are declared as, which on Windows decides what they do. The
    stand-in took any arguments, read the offset by its fields' names and gave the error whatever the library was
    asked for with, so the four cases passed with `use_last_error` dropped (a held lock then reads as no lock at
    all), and would with OVERLAPPED's fields in another order. Off Windows nothing else can ask: CI has no Windows
    runner. So the structure is the module's own, with widths that are every system's, and held here by its bytes."""
    import ctypes
    pointer, o = ctypes.sizeof(ctypes.c_void_p), platform.Overlapped
    assert ctypes.sizeof(o) == 3 * pointer + 8                  # 32 bytes on 64-bit Windows, 20 on 32-bit
    assert [(name, getattr(o, name).offset, getattr(o, name).size) for name, _ in o._fields_] == [
        ("Internal", 0, pointer), ("InternalHigh", pointer, pointer), ("Offset", 2 * pointer, 4), ("OffsetHigh", 2 * pointer + 4, 4),
        ("hEvent", 2 * pointer + 8, pointer)]
    handle, dword, at, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(o), ctypes.c_int
    assert win.kept_error is True                               # the error read after a refusal is that call's
    assert win.asked and all(call in (("lock_file_ex", [handle, dword, dword, dword, dword, at], boolean),
                                      ("unlock_file_ex", [handle, dword, dword, dword, at], boolean)) for call in win.asked), win.asked


@pytest.mark.parametrize("holds", [b"", _OLD_LINES], ids=["empty", "an older AppKata's lines"])
def test_windows_lock_on_the_data_folder_is_on_no_byte_a_read_can_ask_for_and_on_a_handle_for_reading(tmp_path, monkeypatch, holds):
    import errno
    from appkata_core import platform
    win = _WindowsFiles(monkeypatch)
    path = str(tmp_path / "appkata.lock")
    with open(path, "wb") as f:
        f.write(holds)
    # the stand-in says of the lock as it was what the VM said: no read at all, and no copy of a file that holds bytes
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    win.locking(fd, 2, 1)
    for reader in ({"for_readers_only": True}, {}):
        with pytest.raises(PermissionError) as e:
            win.reads(path, **reader)
        assert e.value.errno == (win.SHARING if reader else win.LOCKED)
    if holds:
        with pytest.raises(PermissionError):
            win.copies(path)
    else:
        assert win.copies(path) == 0
    os.close(fd)
    # the lock as it is
    got, fd = platform.hold_lock(path, windows=True)
    assert got is True and platform.hold_lock(path, windows=True) == (False, -1)        # one holder, asked without waiting
    (opened, writes, locked), = win.handles.values()
    assert not writes and locked == [(platform.LOCK_AT, 1)]
    _the_binding_is_windows_own(win, platform)
    for buffer in (1, 4096, 1 << 20, 0x7FFFFFFF, 0xFFFFFFFF):   # up to the most one ReadFile can ask for
        assert win.reads(path, for_readers_only=True, buffer=buffer) == len(holds)
        assert win.reads(path, buffer=buffer) == len(holds) and win.copies(path, buffer=buffer) == len(holds)
    assert platform.LOCK_AT >= 1 << 62          # ...whatever the file comes to hold: no read from inside it reaches the byte
    with open(path, "rb") as f:
        assert f.read() == holds                # nothing is written to take it, and the far byte makes the file no longer
    os.close(fd)
    assert win.handles == {} and win.closed_locked[-1] == [(platform.LOCK_AT, 1)]       # closed alone: its lock was still on it
    closed_locked = len(win.closed_locked)
    got, fd = platform.hold_lock(path, windows=True)            # the handle's end is the lock's
    assert got is True
    # CR1, #986: given back on purpose, the byte that was locked is unlocked before the file is closed. Closed alone,
    # the lock is Windows' to let go when it gets to it, and Microsoft's page says to unlock first.
    platform.release_lock(fd, windows=True)
    assert win.handles == {} and len(win.closed_locked) == closed_locked and win.asked[-1][0] == "unlock_file_ex"
    with pytest.raises(OSError):
        os.fstat(fd)                            # ...and closed
    _the_binding_is_windows_own(win, platform)
    got, fd = platform.hold_lock(path, windows=True)
    assert got is True
    win.handles[fd][2].clear()                  # an unlock that Windows refuses (the range isn't locked) still closes the file
    platform.release_lock(fd, windows=True)
    with pytest.raises(OSError):
        os.fstat(fd)
    assert win.handles == {}
    win.error = 5                               # any other refusal of the system's: no lock can be made here (the socket alone says who is there)
    assert platform.hold_lock(path, windows=True) == (None, -1) and win.handles == {}
    if os.name != "nt":
        import fcntl
        fd = os.open(tmp_path / "f", os.O_RDWR | os.O_CREAT)    # ...as on a file system that has none, on Linux
        try:
            monkeypatch.setattr(fcntl, "flock", lambda *a: (_ for _ in ()).throw(OSError(errno.ENOLCK, "no locks")))
            assert platform._lock(fd, windows=False) is None
        finally:
            os.close(fd)
    assert platform.hold_lock(str(tmp_path / "no such folder" / "appkata.lock")) == (None, -1)


# CR1, #1005 (PR #970's VM run 4): the App log was open for writing for AppKata's whole life. On Windows a program
# that opens a file for readers only is refused while any handle is open for writing, so `Get-FileHash` read neither
# log while AppKata ran and `Compress-Archive` of the folder stopped at them. How it slipped past: the log's tests
# read the file from the process that writes it, on Linux, where an open file refuses nobody. The class is a file
# others read that is kept open by its writer (the start lock's file was the first, #987). So every file the
# handler opens is followed here: each is closed again before the line's `emit` returns, through a rotation too.
def test_the_app_log_is_open_only_while_a_line_is_written(tmp_path, monkeypatch):
    import builtins
    import logging
    import reqdocs
    from appkata_core import applog
    opened = []

    def opens(path, *a, **k):
        f = builtins.open(path, *a, **k)
        opened.append(f)
        return f
    monkeypatch.setattr(applog, "open", opens, raising=False)
    h = applog.TwoFileHandler(str(tmp_path), limit=300)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.open-per-line")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    try:
        assert all(f.closed for f in opened)                    # none from its making
        for i in range(20):
            lg.info("line %03d %s", i, "x" * 40)
            assert opened and all(f.closed for f in opened), i  # ...and none after any line
            assert open(tmp_path / "AppKata.log").read().endswith(f"line {i:03d} {'x' * 40}\n")    # which is in the file by then
        cur, prev = tmp_path / "AppKata.log", tmp_path / "AppKata-prev.log"
        assert prev.exists() and os.path.getsize(cur) <= 300 and os.path.getsize(prev) <= 300      # rotated meanwhile, as ever
        if os.name != "nt":
            assert [os.stat(f).st_mode & 0o777 for f in (cur, prev)] == [0o600, 0o600]              # each new file the user's alone
        os.remove(cur)                                          # removed by another program meanwhile: the next line makes it anew
        lg.info("after")
        assert cur.read_text() == "after\n" and all(f.closed for f in opened)
        if os.name != "nt":
            assert os.stat(cur).st_mode & 0o777 == 0o600
    finally:
        lg.removeHandler(h)
        h.close()
    assert not hasattr(h, "f")
    assert ("AppKata keeps neither open between two lines, so another program can read or copy them while AppKata runs, also "
            "one that opens a file for readers only") in " ".join(reqdocs.item("R14.4").split())
    assert ("The data folder is backed up with AppKata closed: while AppKata runs its database (`appkata.db`, with its `-wal` "
            "and `-shm` files) is open and written to, and a copy of the folder made then can stop at those files on Windows, or "
            "hold a database that isn't the one AppKata had.") in " ".join(reqdocs.item("R1.9").split())


# PR #1018's review, P1-7 and P1-10: the same sharing rule from the other side. While a readers-only program has
# AppKata.log (`Get-FileHash`, an archiver), Windows refuses the open each line makes, and the line was dropped;
# and R14.4 read as if such a reader were never refused, which holds only between two lines. How it slipped past:
# #1005's test asked what a reader is refused, on a system where nothing refuses anyone, and never what the writer
# is. The class is a file two programs open, tested from one side. So the open is refused here as Windows refuses
# it, for one line, for many, and for good, and every line is asked for afterward, in order.
def _the_log_is_on_windows(monkeypatch, why=32):
    """The App log as on Windows, for a test off it: Python's `open` gives "Permission denied" for a file another
    program has and for one that is read-only alike, and Windows, asked why (applog._why_refused), says `why`: 32
    for a file another program has, which is what these tests' refusals are."""
    from appkata_core import applog
    asked = []
    monkeypatch.setattr(applog, "OS", "windows")
    monkeypatch.setattr(applog, "_why_refused", lambda path: (asked.append(path), why() if callable(why) else why)[1])
    return asked


def test_a_line_the_app_log_cant_write_while_another_program_has_the_file_is_kept_and_written_after(tmp_path, monkeypatch):
    import builtins
    import logging
    import reqdocs
    from appkata_core import applog
    _the_log_is_on_windows(monkeypatch)             # where a program can have the file: off Windows none does (CR1 #1035)
    held, timers = [False], []

    def opens(path, *a, **k):
        if held[0] and os.path.basename(path) == "AppKata.log" and a[:1] == ("ab",):
            raise PermissionError(13, "The process cannot access the file because it is being used by another process", path)
        return builtins.open(path, *a, **k)

    class Timer:        # the handler's own, stood in for: started, and run when the test says so
        def __init__(self, seconds, what):
            self.seconds, self.what, self.started, self.cancelled = seconds, what, False, False
            timers.append(self)

        def start(self):
            self.started = True

        def cancel(self):
            self.cancelled = True
    monkeypatch.setattr(applog, "open", opens, raising=False)
    monkeypatch.setattr(applog.threading, "Timer", Timer)
    monkeypatch.setattr(applog, "KEPT", 5)
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=100000), []
    h.handleError = lost.append
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.held")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "AppKata.log"
    try:
        lg.info("line 1")
        held[0] = True                          # a reader has the file: one line, then two more
        lg.info("line 2")
        assert cur.read_text(encoding="utf-8") == "line 1\n" and lost == []                     # not in the file, and not dropped
        assert len(timers) == 1 and timers[0].started and timers[0].seconds == applog.AGAIN
        lg.info("line 3"), lg.info("line 4")
        assert len(timers) == 1                 # one wait for them all
        held[0] = False                         # the reader lets go: the next line brings them, in order
        lg.info("line 5")
        assert cur.read_text(encoding="utf-8") == "".join(f"line {i}\n" for i in range(1, 6)) and lost == []
        timers.pop().what()                     # the wait's end finds nothing kept, and starts no other
        assert timers == [] and cur.read_text(encoding="utf-8").count("\n") == 5
        # with no line to come, the wait's end writes them; while the file is still held it waits again
        held[0] = True
        lg.info("line 6")
        timers.pop().what()
        assert len(timers) == 1 and "line 6" not in cur.read_text(encoding="utf-8")
        held[0] = False
        timers.pop().what()
        assert cur.read_text(encoding="utf-8").endswith("line 5\nline 6\n") and timers == []
        # held for longer than the newest KEPT lines: those are written, after a line of how many were lost
        held[0] = True
        for i in range(7, 15):
            lg.info("line %d", i)
        held[0] = False
        h.flush()                               # as logging does when the process ends
        assert cur.read_text(encoding="utf-8").endswith("line 6\n3 lines lost: the log file couldn't be written\n" + "".join(f"line {i}\n" for i in range(10, 15)))
        lg.info("line 15")
        assert cur.read_text(encoding="utf-8").endswith("line 14\nline 15\n") and cur.read_text(encoding="utf-8").count("lines lost") == 1 and lost == []
        held[0] = True                          # ...and a close writes what it can, and leaves no wait behind
        lg.info("line 16")
        held[0] = False
    finally:
        lg.removeHandler(h)
        h.close()
    assert cur.read_text(encoding="utf-8").endswith("line 15\nline 16\n") and timers[-1].cancelled
    assert ("Such a program can find a file refused for the moment a line is written. A line AppKata can't write while a program "
            "has the file is kept and written once the file is let go (the newest 2,000; past that, a line says how many were lost)."
            ) in " ".join(reqdocs.item("R14.4").split())
    assert applog.KEPT == 5 and "KEPT = 2000 " in open(applog.__file__, encoding="utf-8").read()


# PR #1018's review, P2-1: the backlog took every error of the file for another program's hold. With the disk full,
# or the log's folder gone or on a mount that takes no write, no line reached logging's own report any more, a timer
# tried the file four times a second for the process's life, and the line of how many were lost named another
# program. How it slipped past: P1-7's test refused the open in the one way a hold does, and its timer was a
# stand-in that never ran out. The class is a retry that asks neither why it failed nor how often. So each error a
# write can meet is given here, for one line and for good, and the timer is counted.
@pytest.mark.parametrize("error, kept", [
    (PermissionError(13, "The process cannot access the file because it is being used by another process"), True),
    (OSError(28, "No space left on device"), False), (FileNotFoundError(2, "No such file or directory"), False),
    (OSError(30, "Read-only file system"), False), (OSError(5, "Input/output error"), False)], ids=lambda v: getattr(v, "strerror", None))
def test_only_another_programs_hold_keeps_a_line_of_the_app_log_and_the_wait_for_it_ends(tmp_path, monkeypatch, error, kept):
    import builtins
    import logging
    from appkata_core import applog
    _the_log_is_on_windows(monkeypatch)             # where a program can have the file: off Windows none does (CR1 #1035)
    fails, timers = [False], []

    def opens(path, *a, **k):
        if fails[0] and os.path.basename(path) == "AppKata.log" and a[:1] in (("a",), ("ab",)):
            raise error
        return builtins.open(path, *a, **k)

    class Timer:
        def __init__(self, seconds, what):
            self.what = what
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass
    monkeypatch.setattr(applog, "open", opens, raising=False)
    monkeypatch.setattr(applog.threading, "Timer", Timer)
    monkeypatch.setattr(applog, "KEPT", 3)
    monkeypatch.setattr(applog, "AGAIN_TRIES", 4)
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=100000), []
    h.handleError = lambda record: lost.append(record.getMessage())
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.which-error")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "AppKata.log"
    try:
        lg.info("line 1")
        fails[0] = True
        lg.info("line 2"), lg.info("line 3")
        if not kept:            # each is lost as a line was before there was a backlog: logging says so, nothing waits
            assert lost == ["line 2", "line 3"] and timers == [] and h._kept == []
            fails[0] = False
            lg.info("line 4")
            assert cur.read_text(encoding="utf-8") == "line 1\nline 4\n" and "lines lost" not in cur.read_text(encoding="utf-8")
            # ...and lines another program's hold had kept stay kept through it, in order
            hold = PermissionError(13, "being used by another process")
            monkeypatch.setattr(applog, "open", lambda path, *a, **k: (_ for _ in ()).throw(hold) if fails[0] == "held" and a[:1] in (("a",), ("ab",))
                                else opens(path, *a, **k), raising=False)
            fails[0] = "held"
            lg.info("line 5")
            fails[0] = True
            lg.info("line 6")
            timers.pop().what()                                 # the wait's end meets the other error too: nothing raised, nothing lost
            assert lost == ["line 2", "line 3", "line 6"] and timers == []
            fails[0] = False
            lg.info("line 7")
            assert cur.read_text(encoding="utf-8") == "line 1\nline 4\nline 5\nline 7\n"
            return
        assert lost == [] and len(timers) == 1
        for tried in range(1, 5):                               # held for good: the wait runs out after AGAIN_TRIES in a row
            assert len(timers) == 1, tried
            timers.pop().what()
        assert timers == [] and h._timer is None
        lg.info("line 4")                                       # a line tries by itself, and starts no wait again
        assert timers == [] and lost == []
        for i in range(5, 8):
            lg.info("line %d", i)
        fails[0] = False                                        # let go: the next line brings the newest KEPT, and the lost line names no program
        lg.info("line 8")
        assert cur.read_text(encoding="utf-8") == "line 1\n4 lines lost: the log file couldn't be written\nline 6\nline 7\nline 8\n"
        fails[0] = True                                         # ...and after a write that went through, a hold is waited for anew
        lg.info("line 9")
        assert len(timers) == 1
        fails[0] = False
    finally:
        lg.removeHandler(h)
        h.close()
    assert cur.read_text(encoding="utf-8").endswith("line 8\nline 9\n")
    assert "AGAIN_TRIES = 240 " in open(applog.__file__, encoding="utf-8").read()

# CR1 #1035 (#1018's round 2). The rule that tells a hold from any other error took every PermissionError for one.
# Python's `open` gives a file another program has as "Permission denied", and a read-only log folder or file as the
# same error (off Windows it means nothing else). So a log that can never be written was waited on as if a program
# would let it go: its lines kept and tried again four times a second for a minute, up to 2,000 of them, and nothing
# said until the first was lost. How it slipped past: P2-1's test above gives each error a write can meet but this
# one, and the rule's own text said the two "are taken the same way". The class is "two causes told apart by an error
# that is the same for both", so the one who knows is asked: Windows, why the file can't be opened. Held here: each
# answer Windows can give, with Python's one error for all of them; that Windows is asked about the log's own file;
# and a log made read-only for real, off Windows, where nobody holds a file.
@pytest.mark.parametrize("why, kept", [(32, True), (33, True), (0, True), (5, False), (19, False), (2, False), (3, False), ("can't be asked", True)],
                         ids=["a sharing violation", "a lock violation", "it opens now", "access is denied", "write-protected", "no such file",
                              "no such folder", "Windows can't be asked"])
def test_a_log_windows_says_is_read_only_loses_its_line_at_once_and_one_another_program_has_is_waited_for(tmp_path, monkeypatch, why, kept):
    import builtins
    import logging
    from appkata_core import applog

    def answer():
        if why == "can't be asked":
            raise OSError("kernel32")
        return why
    asked, refuses, timers = _the_log_is_on_windows(monkeypatch, answer), [False], []

    def opens(path, *a, **k):
        if refuses[0] and os.path.basename(path) == "AppKata.log" and a[:1] == ("ab",):
            raise PermissionError(13, "Permission denied", path)            # what Python's open says of either
        return builtins.open(path, *a, **k)
    monkeypatch.setattr(applog, "open", opens, raising=False)
    monkeypatch.setattr(applog.threading, "Timer", lambda *a: timers.append(a) or type("Timer", (), {"start": lambda self: None, "cancel": lambda self: None})())
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=100000), []
    h.handleError = lambda record: lost.append(record.getMessage())
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.why-refused")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "AppKata.log"
    try:
        lg.info("line 1")
        refuses[0] = True
        lg.info("line 2"), lg.info("line 3")
        assert asked == [str(cur)] * 2                          # Windows is asked about the log's own file, once a refusal
        if kept:
            assert lost == [] and len(h._kept) == 2 and len(timers) == 1
        else:                                                   # lost at once, and logging says so: nothing kept, nothing waits
            assert lost == ["line 2", "line 3"] and h._kept == [] and timers == []
        refuses[0] = False
        lg.info("line 4")
        assert cur.read_text(encoding="utf-8") == ("line 1\nline 2\nline 3\nline 4\n" if kept else "line 1\nline 4\n")
    finally:
        lg.removeHandler(h)
        h.close()
    # the rule: an error with Windows' own code is judged by it and nothing is asked; any other error is no hold
    del asked[:]
    for code, held in ((32, True), (33, True), (5, False), (2, False)):
        e = PermissionError(13, "as a rename's error has it")
        e.winerror = code
        assert applog._held(e, str(cur)) is held
    assert not applog._held(OSError(28, "No space left on device"), str(cur)) and asked == []
    # and off Windows a PermissionError is a file that can't be written: nobody is asked, and nothing waits
    monkeypatch.setattr(applog, "OS", "linux")
    assert not applog._held(PermissionError(13, "Permission denied"), str(cur)) and asked == []


# (On Windows too for the file: a file's mode is its read-only attribute there, which refuses an open for writing,
# and Windows is then really asked why (`_why_refused`, which says 5). The test was skipped there whole, "a file made
# read-only by its mode, which Windows doesn't have", which is so of a folder alone: #1042's review, P1-306.)
@pytest.mark.parametrize("what", ["the file", pytest.param("the folder", marks=pytest.mark.skipif(
    os.name == "nt", reason="a folder made read-only by its mode, which Windows doesn't have"))])
def test_a_read_only_app_log_loses_its_line_at_once_and_waits_for_nothing(tmp_path, monkeypatch, what):
    import logging
    import stat
    from appkata_core import applog
    if getattr(os, "geteuid", lambda: 1)() == 0:
        pytest.skip("root writes a file whatever its mode says")
    timers = []
    monkeypatch.setattr(applog.threading, "Timer", lambda *a: timers.append(a) or type("Timer", (), {"start": lambda self: None, "cancel": lambda self: None})())
    h, lost = applog.TwoFileHandler(str(tmp_path / "logs"), limit=100000), []
    h.handleError = lambda record: lost.append(record.getMessage())
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.read-only")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "logs" / "AppKata.log"
    try:
        lg.info("line 1")
        if what == "the file":
            os.chmod(cur, stat.S_IREAD)
        else:
            os.remove(cur)
            os.chmod(tmp_path / "logs", 0o500)
        with pytest.raises(PermissionError):
            open(cur, "ab")
        for i in (2, 3, 4):
            lg.info("line %d", i)
        assert lost == ["line 2", "line 3", "line 4"] and timers == [] and h._kept == [] and h._lost == 0
        os.chmod(tmp_path / "logs", 0o700)
        if what == "the file":
            os.chmod(cur, stat.S_IREAD | stat.S_IWRITE)
        lg.info("line 5")                       # writable again: the next line is written, and no line says any were kept and lost
        assert cur.read_text(encoding="utf-8") == ("line 1\n" if what == "the file" else "") + "line 5\n"
    finally:
        os.chmod(tmp_path / "logs", 0o700)
        lg.removeHandler(h)
        h.close()


# #1042's review, P1-306 (Low, a regression: a test gap of #1035's). Every test of the hold rule stands in for
# `_why_refused`, and one reads its source: none called it, so its ctypes signature, its handle check and the code it
# reads back were held by nothing, on the one system it is for. How it slipped past: #1035 left "what Windows
# answers" to a manual VM run. The class: a call into the system that only a stand-in ever answers. So Windows
# itself is asked here, about each kind of file the rule tells apart, and the real handler is run against a real hold.
@on_windows
def test_on_windows_the_real_question_tells_a_file_another_program_has_from_one_that_cant_be_written(tmp_path, monkeypatch):
    import ctypes
    import logging
    import stat
    from ctypes import wintypes
    from appkata_core import applog
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [ctypes.c_void_p], wintypes.BOOL

    def held(path):
        """Open the file as a program that shares it for reading alone: nobody else writes it meanwhile."""
        handle = kernel32.CreateFileW(str(path), 0x80000000, 0x0001, None, 3, 0x0080, None)      # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING
        assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
        return handle
    timers = []
    monkeypatch.setattr(applog.threading, "Timer", lambda *a: timers.append(a) or type("Timer", (), {"start": lambda self: None, "cancel": lambda self: None})())
    h, lost = applog.TwoFileHandler(str(tmp_path / "logs"), limit=100000), []
    h.handleError = lambda record: lost.append(record.getMessage())
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.the-real-question")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "logs" / "AppKata.log"
    try:
        lg.info("line 1")
        assert applog._why_refused(str(cur)) == 0                                   # it opens: nothing in the way
        assert applog._why_refused(str(tmp_path / "logs" / "none.log")) == 2         # and nothing is made by asking
        assert not (tmp_path / "logs" / "none.log").exists()
        # another program has it and shares no writing: Python says "Permission denied", Windows says 32, the line is kept
        handle = held(cur)
        try:
            with pytest.raises(PermissionError) as e:
                open(cur, "ab")
            assert getattr(e.value, "winerror", None) is None or e.value.winerror == 32
            assert applog._why_refused(str(cur)) == 32 and applog._held(PermissionError(13, "Permission denied"), str(cur))
            lg.info("line 2")
            assert lost == [] and len(h._kept) == 1 and len(timers) == 1
        finally:
            assert kernel32.CloseHandle(handle)
        lg.info("line 3")                                                           # let go: the kept line first, then this one
        assert cur.read_text(encoding="utf-8") == "line 1\nline 2\nline 3\n" and lost == [] and h._kept == []
        # read-only: Windows says 5, which is no hold, and the line is lost at once
        os.chmod(cur, stat.S_IREAD)
        try:
            assert applog._why_refused(str(cur)) == 5 and not applog._held(PermissionError(13, "Permission denied"), str(cur))
            lg.info("line 4")
            assert lost == ["line 4"] and h._kept == []
        finally:
            os.chmod(cur, stat.S_IREAD | stat.S_IWRITE)
        lg.info("line 5")                                                           # writable again
        assert cur.read_text(encoding="utf-8") == "line 1\nline 2\nline 3\nline 5\n"
    finally:
        lg.removeHandler(h)
        h.close()


def test_windows_is_asked_why_with_every_sharing_allowed_and_nothing_made():
    """What `_why_refused` asks of Windows, read from its source: the file as it is (never made), to add to it, with
    reading, writing and deleting all shared, so the question itself holds the file against nobody; and the code
    Windows keeps for the call is the answer. The VM's run asks Windows itself."""
    import ast
    import inspect
    from appkata_core import applog
    source = inspect.getsource(applog._why_refused)
    # (for writing, GENERIC_WRITE, which is what Python's own open of the log asks: it asked FILE_APPEND_DATA alone,
    # 0x0004, a question a file may answer otherwise than the open it is asked about: #1042's review, P1-305)
    assert "write, share_all, open_existing, normal = 0x40000000, 0x0007, 3, 0x0080" in source and "0x0004" not in source
    assert "kernel32.CreateFileW(path, write, share_all, None, open_existing, normal, None)" in source
    assert 'ctypes.WinDLL("kernel32", use_last_error=True)' in source and "return ctypes.get_last_error() or 5" in source
    assert "kernel32.CloseHandle(handle)" in source
    calls = [ast.unparse(n.func) for n in ast.walk(ast.parse(inspect.getsource(applog.TwoFileHandler._write_kept).lstrip())) if isinstance(n, ast.Call)]
    assert "_held" in calls and "_held(e, self.path)" in inspect.getsource(applog.TwoFileHandler._write_kept)
    assert ("A line AppKata can't write while a program has the file is kept and written once the file is let go"
            ) in " ".join(__import__("reqdocs").item("R14.4").split())


# PR #1018's review, P2-2: the kept lines were written as one text through a buffer, which passes a long one to the
# file in pieces. An error after the first piece left it in the file and every line still kept, so the next try
# wrote the whole again and the first part was in the file twice, once more for each such try. How it slipped past:
# every refusal in P1-7's test is of the open, which writes nothing. The class is a write tried again whole after a
# part of it went through. So the file here takes a part and then fails, cut at a line's end, inside a line and
# inside a character, for a hold and for a full disk, and each line is asked for once afterward.
@pytest.mark.parametrize("error", [PermissionError(13, "The process cannot access the file because another process has locked a portion of the file"),
                                   OSError(28, "No space left on device")], ids=lambda e: e.strerror[:20])
@pytest.mark.parametrize("takes", [[21], [30], [35, 0], [3, 5, 2], [7, 14, 21, 40]], ids=str)
def test_what_the_app_log_took_of_its_kept_lines_before_an_error_is_never_written_twice(tmp_path, monkeypatch, error, takes):
    import builtins
    import logging
    from appkata_core import applog
    _the_log_is_on_windows(monkeypatch)             # where a program can have the file: off Windows none does (CR1 #1035)
    budget, wrote, hold = [], [], PermissionError(13, "The process cannot access the file because it is being used by another process")

    class File:         # the log's file: takes what the budget says of each write, or fails as it says
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def write(self, data):
            if not budget:
                return self.f.write(data)
            n = budget.pop(0)
            if isinstance(n, OSError):
                raise n
            wrote.append(n)
            return self.f.write(data[:n])

    def opens(path, *a, **k):
        f = builtins.open(path, *a, **k)
        return File(f) if os.path.basename(path) == "AppKata.log" and a[:1] == ("ab",) else f
    monkeypatch.setattr(applog, "open", opens, raising=False)
    monkeypatch.setattr(applog.threading, "Timer", lambda *a: type("Timer", (), {"start": lambda self: None, "cancel": lambda self: None})())
    monkeypatch.setattr(applog, "KEPT", 4)
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=100000), []
    h.handleError = lambda record: lost.append(record.getMessage())
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.part-written")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur = tmp_path / "AppKata.log"
    line = lambda i: f"line {i} caf\u00e9 \u20ac{'x' * 8}\n"             # 21 bytes with the newline, two characters of more than one
    try:
        lg.info(line(0)[:-1])
        budget[:] = [hold] * 3                  # held outright: three lines kept, nothing in the file
        for i in (1, 2, 3):
            lg.info(line(i)[:-1])
        for n in takes:                         # then a try takes that much and fails, and so does each try after it
            budget[:] = [n, error]
            h.flush()
        budget[:] = [5, 1, 0, 3]                # short writes with no error are gone on with: one try
        lg.info(line(4)[:-1])
        assert budget == []
    finally:
        lg.removeHandler(h)
        h.close()
    assert cur.read_bytes() == "".join(map(line, range(5))).encode(), cur.read_bytes()     # each line once, whole, in order
    assert lost == [] and wrote
    # with more kept than KEPT, the lost line is begun and cut with them: said once, whole
    h = applog.TwoFileHandler(str(tmp_path / "more"), limit=100000)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg.addHandler(h)
    try:
        budget[:] = [hold] * 6
        for i in range(6):
            lg.info(line(i)[:-1])
        for n in takes:
            budget[:] = [n, error]
            h.flush()
    finally:
        lg.removeHandler(h)
        h.close()
    assert (tmp_path / "more" / "AppKata.log").read_bytes() == ("2 lines lost: the log file couldn't be written\n" + "".join(map(line, range(2, 6)))).encode()
    # the line of the moment, when the error isn't a hold: lost whole and said so, or kept from its cut; never half and gone
    if not applog._held(error):
        h, lost = applog.TwoFileHandler(str(tmp_path / "now"), limit=100000), []
        h.handleError = lambda record: lost.append(record.getMessage())
        h.setFormatter(logging.Formatter("%(message)s"))
        lg.addHandler(h)
        try:
            budget[:] = [error]
            lg.info("gone")
            budget[:] = [4, error]
            lg.info("cut here")
            lg.info("and after")
        finally:
            lg.removeHandler(h)
            h.close()
        assert lost == ["gone"] and (tmp_path / "now" / "AppKata.log").read_text(encoding="utf-8") == "cut here\nand after\n"


# PR #1018's review, P2-3: logging flushes and closes the handler once, as the process ends. With another program
# still at the file then, the one try failed, the timer was cancelled, and the kept lines went with the process
# with nothing to say so, where R14.4 read as if they were always written: often the lines looked for, why AppKata
# quit and what its setup ended with. How it slipped past: P1-7's test let the file go before it closed the handler.
# The class is a retry whose last chance is its shortest. So the handler is closed here with the file held for a
# part of the close's second, for all of it, and with an error no wait helps.
@pytest.mark.parametrize("held_for, written, waits", [(0, True, 0), (1, True, 0), (2, True, 1), (5, True, 4), (99, False, 4), ("the disk is full", False, 0)])
def test_lines_kept_when_the_app_log_closes_are_tried_for_a_second_and_r14_4_says_the_rest_is_lost(tmp_path, monkeypatch, held_for, written, waits):
    import builtins
    import logging
    import reqdocs
    from appkata_core import applog
    _the_log_is_on_windows(monkeypatch)             # where a program can have the file: off Windows none does (CR1 #1035)
    held, slept = [0], []

    def opens(path, *a, **k):
        if held[0] and os.path.basename(path) == "AppKata.log" and a[:1] == ("ab",):
            if held[0] == "the disk is full":
                raise OSError(28, "No space left on device")
            held[0] -= 1
            raise PermissionError(13, "The process cannot access the file because it is being used by another process", path)
        return builtins.open(path, *a, **k)
    monkeypatch.setattr(applog, "open", opens, raising=False)
    monkeypatch.setattr(applog.threading, "Timer", lambda *a: type("Timer", (), {"start": lambda self: None, "cancel": lambda self: None})())
    monkeypatch.setattr(applog.time, "sleep", slept.append)
    h = applog.TwoFileHandler(str(tmp_path), limit=100000)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.kept-at-the-end")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    lg.info("started")
    held[0] = 2
    lg.info("update: the setup ended with 7"), lg.info("quit")       # a reader has the file as AppKata ends
    held[0] = held_for                      # ...and for that many tries more
    lg.removeHandler(h)
    h.flush(), h.close()                    # as logging does at the process's end: one flush (a try), one close
    assert (tmp_path / "AppKata.log").read_text(encoding="utf-8") == "started\n" + ("update: the setup ended with 7\nquit\n" if written else "")
    assert slept == [applog.AGAIN] * waits and applog.AGAIN * (applog.CLOSE_TRIES - 1) == 1.0       # a second at most, and none where it can't help
    assert ("A line AppKata can't write while a program has the file is kept and written once the file is let go (the newest 2,000; "
            "past that, a line says how many were lost). As AppKata ends it tries such lines for a second more; one the file still "
            "refuses then is lost.") in " ".join(reqdocs.item("R14.4").split())


# PR #1018's review, P1-8: the rotation deleted the previous log and then renamed the current one, neither step
# guarded. A program holding either file (`Get-Content -Wait`, an archiver) made one of them fail at the 2 MB mark,
# and the line was lost, and each line after it the same way, until the program let go; and the delete had already
# happened where it was the rename that failed. Of two AppKatas that both found the file full, the second deleted
# the full log the first had just made the previous one. How it slipped past: the rotation's tests rotate a file
# nothing else has, in one process. The class is two steps on a file others hold, the first one undoing what the
# second was to replace. So the rename is refused here as Windows refuses it, and as another's rotation leaves it,
# and every line and the previous log are asked for afterward.
def test_a_rotation_of_the_app_log_that_is_refused_deletes_nothing_and_loses_no_line(tmp_path, monkeypatch):
    import logging
    import reqdocs
    from appkata_core import applog
    replace, refuse, tried = os.replace, [None], []

    def replaces(src, dst):
        if os.path.basename(str(src)) == "AppKata.log":
            tried.append(os.path.basename(str(dst)))
            if refuse[0] == "held":
                raise PermissionError(13, "The process cannot access the file because it is being used by another process", str(dst))
            if refuse[0] == "another's rotation":       # the other AppKata's rename, a moment before this one's
                replace(src, dst)
                raise FileNotFoundError(2, "No such file or directory", str(src))
        return replace(src, dst)
    monkeypatch.setattr(applog.os, "replace", replaces)
    monkeypatch.setattr(applog.os, "remove", lambda path: pytest.fail(f"deleted {path}"))
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=290), []           # five lines of 50, and the sixth would pass it
    h.handleError = lost.append
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.rotation-refused")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    cur, prev = tmp_path / "AppKata.log", tmp_path / "AppKata-prev.log"
    line = lambda i: f"line {i:03d} {'x' * 40}\n"
    try:
        for i in range(8):                      # one rotation, as ever: the previous log is the first five lines
            lg.info(line(i)[:-1])
        assert tried == ["AppKata-prev.log"] and prev.read_text() == "".join(map(line, range(5))) and cur.read_text() == "".join(map(line, range(5, 8)))
        refuse[0] = "held"                      # a program has one of the two: the rename is refused at each line from here
        for i in range(8, 14):
            lg.info(line(i)[:-1])
        assert len(tried) == 5 and lost == []                                   # tried again at each line past the limit
        assert prev.read_text() == "".join(map(line, range(5)))                 # nothing deleted
        assert cur.read_text() == "".join(map(line, range(5, 14))) and os.path.getsize(cur) > 290      # ...and no line lost: it goes on, past the limit
        refuse[0] = None                        # let go: the next line rotates, and the previous log is the whole of that one
        lg.info(line(14)[:-1])
        assert prev.read_text() == "".join(map(line, range(5, 14))) and cur.read_text() == line(14) and lost == []
        for i in range(15, 19):                 # full again, and another AppKata rotates it first
            lg.info(line(i)[:-1])
        refuse[0] = "another's rotation"
        before = cur.read_text()
        lg.info(line(19)[:-1])
        assert before == "".join(map(line, range(14, 19))) and prev.read_text() == before and cur.read_text() == line(19) and lost == []   # this line starts the new one
        if os.name != "nt":
            assert os.stat(cur).st_mode & 0o777 == 0o600
    finally:
        lg.removeHandler(h)
        h.close()
    assert ("While another program has either file so that it can't be renamed, nothing is deleted: lines go on into AppKata.log, "
            "past 2 MB, and each line tries again.") in " ".join(reqdocs.item("R14.4.1").split())

# PR #1018's review, P2-4: R14.4.1's steps still read "the previous log is deleted" and then "renamed", the two
# steps P1-8's fix made one, beside a new paragraph saying a refused rename deletes nothing: the section said both.
# How it slipped past: P1-8's text test read the paragraph it added and not the steps it changed the meaning of.
# The class is a requirement's list left as it was under a fix to what it lists. So the steps are held to the
# rotation's own: one call, and the item's numbers as the code cites them.
def test_r14_4_1s_steps_are_the_rotations_own_one_rename_that_replaces_the_previous_log():
    import ast
    import inspect
    import re
    import reqdocs
    from appkata_core import applog
    said = " ".join(reqdocs.item("R14.4.1").split())
    assert ("When AppKata.log would pass 2 MB: 1. AppKata.log is renamed to AppKata-prev.log, which replaces the previous one in the "
            "same step. 2. The next line starts a new AppKata.log. While another program has either file") in said
    assert "deleted, if it exists" not in said and "3." not in said
    rotate = ast.parse(inspect.getsource(applog.TwoFileHandler._rotate).lstrip()).body[0]
    calls = [ast.unparse(n) for n in ast.walk(rotate) if isinstance(n, ast.Call)]
    assert calls == ["os.replace(self.path, self.prev)"]          # the one step, which is what the item's first step says
    cited = set(re.findall(r"14\.4\.1\.\d", inspect.getsource(applog)))
    assert cited == {"14.4.1.1", "14.4.1.2"}                      # ...and the source cites no step the item no longer has

# PR #1018's review, P1-9: a line holding half a character (a lone surrogate: a file name that isn't UTF-8, read
# by `os.listdir`; text read with `surrogateescape`) can't be made UTF-8, so the handler's own measuring and its
# write both raised, and the line was dropped with a logging error. How it slipped past: the one test of such a line
# (an install's address, tests/test_install_review.py) logs a message its caller had already made safe. The class
# is text from outside written with a strict encoding. So every kind of half is written here, alone and at the
# 2 MB mark, where the line is measured.
@pytest.mark.parametrize("text", ["a\udcffb", "\ud800", "caf\udcc3\udca9 \udfff", "plain"], ids=ascii)
def test_a_line_with_half_a_character_is_written_to_the_app_log_with_its_escape(tmp_path, text):
    import logging
    from appkata_core import applog
    h, lost = applog.TwoFileHandler(str(tmp_path), limit=250), []
    h.handleError = lost.append
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("test.half-a-character")
    lg.addHandler(h); lg.setLevel(logging.INFO); lg.propagate = False
    try:
        lg.warning("couldn't remove %s", text)
        lg.info("the next line")
        for i in range(6):                      # ...and through a rotation, which measures the line
            lg.info("%s %s", text, "x" * 40)
    finally:
        lg.removeHandler(h)
        h.close()
    assert lost == []
    written = (tmp_path / "AppKata-prev.log").read_bytes() + (tmp_path / "AppKata.log").read_bytes()
    shown = text.encode("utf-8", "backslashreplace")
    assert written.startswith(b"couldn't remove " + shown + b"\nthe next line\n") and written.count(shown) == 7
    assert written.decode("utf-8") and (text == "plain" or b"\\ud" in written)       # valid UTF-8, the half as its escape

def test_the_app_log_item_says_where_qts_first_messages_go_on_each_system():
    # PR #970's VM run 3, finding 3: R14.2 said "goes to stderr alone" of what Qt says before a start is the one
    # AppKata, which was read from Linux. The windowed appkata.exe has no stderr: the VM found the line in the
    # debugger output when Explorer started it, and nowhere when cmd did, which the sentence then wrote down as
    # the rule (CR1, #1007). No test can ask a windowed program's output here, so this holds the sentence to what
    # the start does (below), and the VM's run to the sentence.
    import reqdocs
    said = " ".join(reqdocs.item("R14.2").split())
    assert ("isn't in the App log. On Linux it goes to stderr. On Windows, where `appkata.exe` is a windowed program with no stderr "
            "of its own, it goes to the console AppKata was started from, or to where the start's standard error was redirected, and "
            "to the debugger output (what DebugView shows) when AppKata was started with neither (the Start menu, Explorer). An "
            "output the start was given (`> file`, `2> file`) stays the one it was given.") in said
    assert "stderr alone" not in said and "nowhere" not in said
    # CR1, #992: the sentence named only the asking as the time Qt's messages miss the App log, and "the one AppKata"
    # as when they reach it. Qt's own handler has them from the making of QApplication, which is before the start
    # asks; and the tour is never the one AppKata (it hands over to nobody), yet its warnings are logged from its
    # application on. Both are in the sentence, and in main()'s order, which the sentence is read from.
    assert ("Qt's warnings go here from the moment a start knows it is the one AppKata (R1.9), and in the tour, which asks nobody, "
            "from the moment its application is made. What Qt says before that, while the start makes its application and asks "
            "whether another is running, isn't in the App log.") in said
    from appkata import app
    with open(app.__file__, encoding="utf-8") as f:
        main = f.read().split("\ndef main(")[1]
    made, asks, installs = main.index("app = QApplication("), main.index("ended = one_at_a_time(a, link)"), main.index("install_message_handler(qt_messages)")
    assert made < asks < installs
    assert main[made:installs].count("if not a.tour:") == 1 and "if not a.tour:" in main[made:asks]     # the tour asks nobody, and is logged from here too


# CR1, #1007: started from a console, the windowed appkata.exe put the console on Python's sys.stderr alone. Qt's own
# handler, which has what Qt says until AppKata's is in, writes to the C runtime's standard error where it sees a
# console, and that was no file: the line was lost (PR #970's VM run 3: not on the console, not in the debugger
# output, not in the App log). And both of Python's outputs were replaced whenever standard output was none, one the
# start was given among them (VM run 4's table: with `2> file` only the first line was in the file). How it slipped
# past: main()'s first lines run on Windows alone, in a program with no console, which no test starts; the VM's run
# was the first to read a console. The class is an output with more than one owner (Python's object, the C
# runtime's stream, Qt's choice between it and the debugger), of which one was set. So the start's first lines are
# a function, asked here for every start the VM's table has, with stand-ins for the three calls into Windows.
@pytest.mark.parametrize("stdout, stderr, console, did", [
    (None, None, True, "stdout, stderr, the C runtime's stderr, Qt told"),      # cmd, plain
    (None, "a file", True, "stdout, Qt told"),                                  # cmd, `2> file`: the file stays standard error
    ("a file", None, True, "stderr, the C runtime's stderr, Qt told"),          # cmd, `> file`
    ("a file", "a file", True, "Qt told"),                                      # both given: no console is asked for
    (None, None, False, ""),                                                    # Explorer, the Start menu: the debugger output, as before
    (None, "a file", False, "Qt told"),                                         # Start-Process -RedirectStandardError
], ids=["cmd", "cmd 2> file", "cmd > file", "both given", "no console", "stderr given, no console"])
def test_a_windows_start_puts_the_console_on_every_output_it_has_none_of_and_qt_writes_where_python_does(monkeypatch, stdout, stderr, console,
                                                                                                         did):
    import sys
    from appkata import app
    from appkata_core import platform
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(os, "environ", {"USERNAME": "u"})
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    asked, reopened = [], []
    said = app.use_the_console(attach=lambda: asked.append(1) or console, c_stderr_to_console=lambda: reopened.append(1) or True,
                               opens=lambda name, mode: (name, mode))
    assert said == did
    assert len(asked) == (stdout is None or stderr is None)             # a console is asked for only for an output that is none
    assert sys.stdout == (("CONOUT$", "w") if stdout is None and console else stdout)
    assert sys.stderr == (("CONOUT$", "w") if stderr is None and console else stderr)
    assert len(reopened) == (stderr is None and console)                # the C runtime's, where Qt writes: with Python's, never alone
    # Qt is told to write to standard error wherever the start has one, and no app it starts is told so
    assert os.environ.get("QT_FORCE_STDERR_LOGGING") == ("1" if sys.stderr is not None else None)
    assert platform.child_env(frozen_home="") == {"USERNAME": "u"}
    # nothing here stops a start
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    def fails():
        raise OSError("no such call")
    assert app.use_the_console(attach=fails, c_stderr_to_console=fails, opens=lambda name, mode: (name, mode)) == ""
    assert app.use_the_console(attach=lambda: True, c_stderr_to_console=fails, opens=lambda name, mode: (name, mode)) == "stdout, stderr, Qt told"


# #1042's review, P1-C211 (security, Med, latent): Git for Windows' gpg was looked for under whatever
# `git --exec-path` printed. A git that failed or printed nothing left that empty, and the file looked for was then
# `usr\bin\gpg.exe` under AppKata's current folder: a planted one went on to verify a Trust's signatures. Its exit
# code was never read, and a git that didn't end in its time left as a TimeoutExpired. How it slipped past: no test
# called git_gpg (a Windows run has a real Git, which answers). The class is test_trust.py's: a program whose answer
# is trusted, found by a rule that reads the current folder. Its other half, the PATH, is held there.
def test_git_for_windows_gpg_is_found_only_under_the_folder_git_names(monkeypatch, tmp_path):
    import subprocess
    here, git = tmp_path / "started in", tmp_path / "Git"
    for root in (here, git):
        (root / "usr" / "bin").mkdir(parents=True)
        (root / "usr" / "bin" / "gpg.exe").write_text("")
    (git / "mingw64" / "libexec" / "git-core").mkdir(parents=True)
    monkeypatch.chdir(here)
    answers = []
    monkeypatch.setattr(w, "run_hidden", lambda cmd, **kw: answers.pop(0)(cmd, kw))

    def git_says(out, code=0):
        def run(cmd, kw):
            assert cmd == ["git", "--exec-path"] and kw["timeout"] == 10
            # (git writes UTF-8; read as text it is decoded as Windows does, strictly and in its own code page: P1-262 below)
            raw = out.encode("utf-8")
            return subprocess.CompletedProcess(cmd, code, raw.decode("cp1252") if kw.get("text", True) else raw, "" if kw.get("text", True) else b"")
        return run

    def raises(error):
        def run(cmd, kw):
            raise error
        return run
    exec_path = str(git / "mingw64" / "libexec" / "git-core")
    for answer in (git_says(""), git_says("\n"), git_says("", 1), git_says(exec_path + "\n", 1), git_says(".\n"), git_says("usr\n"),
                   git_says(os.path.join("..", "Git", "mingw64") + "\n"), raises(FileNotFoundError(2, "no git")),
                   raises(subprocess.TimeoutExpired(["git", "--exec-path"], 10))):
        answers.append(answer)
        assert w.git_gpg() == ""
    answers.append(git_says(exec_path + "\n"))
    found = w.git_gpg()
    assert found == str(git / "usr" / "bin" / "gpg.exe") and os.path.isabs(found)
    answers.append(git_says(exec_path.replace(os.sep, "/") + "\n"))               # git writes its folder with `/`
    assert w.git_gpg() == found
    os.remove(found)
    answers.append(git_says(exec_path + "\n"))
    assert w.git_gpg() == "" and answers == []                                    # none under git's folder: not the current folder's
    # #1042's review, P1-262 (Low, latent, an additional finding): git's answer is UTF-8, and was read as text in
    # Windows' code page, strictly. A folder with an accent was then another folder, where no gpg is ("gpg isn't
    # installed"), and one with a byte that code page has no character for raised UnicodeDecodeError out of the check,
    # as any error of the run but an OSError did. How it slipped past: no test called git_gpg, and Git's own folder
    # is ASCII on the VM. The class: a program's output read in a coding it wasn't written in.
    for user in ("Jos\u00e9", "\u00c1ngel", "\u0399\u03c9\u03ac\u03bd\u03bd\u03b1", "\u00d0or\u00f0e \u00cf"):
        root = tmp_path / user / "Git"
        (root / "usr" / "bin").mkdir(parents=True)
        (root / "usr" / "bin" / "gpg.exe").write_text("")
        (root / "mingw64" / "libexec" / "git-core").mkdir(parents=True)
        answers.append(git_says(str(root / "mingw64" / "libexec" / "git-core") + "\n"))
        assert w.git_gpg() == str(root / "usr" / "bin" / "gpg.exe"), user
    for error in (subprocess.CalledProcessError(1, ["git"]), subprocess.SubprocessError("no answer")):
        answers.append(raises(error))
        assert w.git_gpg() == ""
    answers.append(lambda cmd, kw: subprocess.CompletedProcess(cmd, 0, b"\xff\xfe not a path \x81", b""))        # bytes that are no UTF-8: no folder
    assert w.git_gpg() == "" and answers == []
    monkeypatch.undo()
    assert w.run_hidden([__import__("sys").executable, "-c", "print('text')"]).stdout.strip() == "text"                  # a command's output is text, as before
    assert w.run_hidden([__import__("sys").executable, "-c", "print('bytes')"], text=False).stdout.strip() == b"bytes"
    import reqdocs
    assert ("On every system the gpg that verifies a signature is one in a folder the user's PATH names by an absolute path, or Git for "
            "Windows' own under the folder git names: never one in the folder AppKata was started in, unless the PATH names that "
            "folder so.") in " ".join(reqdocs.item("R15.15").split())


# #1042's review, P1-202 (Low, a regression: #1027 made every start on every thread enter the swap). On Windows
# child_env is made from Windows' own copy of the environment, which a start's swap changes one name at a time in
# sorted order, `APPKATA_SET` first. A child_env made on another thread between two of those writes saw no
# `APPKATA_SET` and still the build's `PATH`, `QML2_IMPORT_PATH` and `QT_PLUGIN_PATH`, and passed them on as the
# user's: Restart during a Sync could hand the new AppKata the build's Qt paths, which it then records as the user's
# own. How it slipped past: every test of the swap is one thread's, and reads the copy before or after it. The class
# is a table changed in steps and read by someone who takes no part in the change. So a reader is started here
# between every two writes, of the change and of the putting back, and each must come back with the user's.
def test_an_environment_made_while_a_start_changes_windows_copy_is_the_users_whole(monkeypatch, tmp_path):
    import sys
    import threading
    from appkata_core import platform, windows
    home = str(tmp_path / "AppKata" / "_internal")
    bin_ = str(tmp_path / "bin")
    users = {"Path": bin_, "SystemRoot": "C:\\WINDOWS", "USERNAME": "u"}
    copy = {**users, "Path": os.pathsep.join([os.path.join(home, "PySide6"), home, bin_]), "APPKATA_SET": "QT_PLUGIN_PATH QML2_IMPORT_PATH",
            "QT_PLUGIN_PATH": os.path.join(home, "PySide6", "plugins"), "QML2_IMPORT_PATH": os.path.join(home, "PySide6", "qml"),
            "_PYI_ARCHIVE_FILE": "x", "APPKATA_DATA": "D:\\demo"}
    monkeypatch.setattr(platform, "OS", "windows")
    monkeypatch.setattr(windows, "IS_WINDOWS", True)
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(copy))
    monkeypatch.setattr(os, "environ", {name.upper(): value for name, value in copy.items()})          # as Python has it
    monkeypatch.setattr(platform, "_own", {"APPKATA_DATA": None})
    monkeypatch.setattr(sys, "_MEIPASS", home, raising=False)
    monkeypatch.setattr(windows, "_dll_folder", lambda: "")
    monkeypatch.setattr(windows, "load_own_libraries", lambda: None)
    monkeypatch.setattr(windows.as_a_started_program, "_own_loaded", True)
    assert platform.child_env() == users
    read, readers, writes = [], [], []

    def reader():
        read.append(platform.child_env())

    def write(name, value):
        """One write to Windows' copy, as the swap makes it, and then a reader on another thread, given time to read."""
        at = next((n for n in copy if n.upper() == name.upper()), name)
        if value is None:
            copy.pop(at, None)
        else:
            copy[at] = value
        writes.append(name)
        readers.append(threading.Thread(target=reader, daemon=True))
        readers[-1].start()
        readers[-1].join(0.15)
    monkeypatch.setattr(windows, "_set_for_new_processes", write)
    with windows.as_a_started_program():
        changed = list(writes)
        assert platform.child_env() == users == dict(copy)                 # inside the swap the copy is the user's, whole
    for thread in readers:
        thread.join(10)
    assert not any(thread.is_alive() for thread in readers)
    assert "APPKATA_SET" in changed and len(changed) >= 5 and len(writes) == 2 * len(changed)       # the change, and the putting back
    assert len(read) == len(writes) and all(env == users for env in read), [env for env in read if env != users][:1]
    assert {name.upper(): value for name, value in copy.items()} == os.environ          # and AppKata's own is as it was
    # the door makes a start's environment inside the swap, where the copy is whole
    door = inspect_source(platform.start_programs_as_the_users)
    assert door.index("with as_a_started_program():") < door.index("child_env()") < door.index('kw["env"] = child_env()') < door.index("orig(self, *args, **kw)")


def inspect_source(what) -> str:
    import inspect
    return inspect.getsource(what)


def test_windows_own_reading_of_a_version_is_mapped_to_appkatas_answer_in_one_place_and_a_failed_reader_raises():
    """#1107's review, P2-14 and P2-15: the Windows test held the run-time's reading to PowerShell's as it came,
    where PowerShell prints `0.0.0.0` for a DLL with no usable version and a correct reading is "present"; the
    end-to-end script mapped that itself, took a failed PowerShell's empty answer for "no version", and failed a
    correct reading where the DLL and the redistributable's record are of different releases. The mapping and
    reading of PowerShell's answer are windows.py's now, used by both; here their rules, which hold on any system."""
    import re
    assert w.reading_expected("0.0.0.0") == "present" and w.reading_expected("14.44.35211.0") == "14.44.35211.0"
    assert w.reading_expected("0.0.0.1") == "0.0.0.1"
    assert w.reading_said(0, "14.44.35211.0\r\n", "") == "14.44.35211.0" and w.reading_said(0, "0.0.0.0\n", "") == "0.0.0.0"
    for code, out, err, words in ((1, "", "Get-Item : Cannot find path", "Get-Item : Cannot find path"), (0, "", "", "it said nothing"),
                                  (0, "...", "", "..."), (5, "14.44.35211.0", "", "14.44.35211.0")):
        with pytest.raises(OSError, match=re.escape(words)):
            w.reading_said(code, out, err)
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    with open(os.path.join(here, "scripts", "windows_e2e.py"), encoding="utf-8") as f:
        script = f.read()
    assert "check(read == windows.reading_expected(said)," in script and "return windows.reading_said(said.returncode, said.stdout, said.stderr)" in script
    assert "the same release as the DLL's" not in script and 'said != "0.0.0.0"' not in script      # the record is printed, and held to nothing
    with open(__file__, encoding="utf-8") as f:
        assert f.read().count("w.msvcrt_installed() == w.reading_expected(net_says(system))") == 2       # (the test, and this line)



# ---------------------------------------------------------------- a move to the other of Just me and Everyone (R15.4.1; CR1, #1106)
# How it slipped past: every test of a move was of a portable app, whose new copy is placed before the old one goes
# (the one above), and the installers' tests each ran one installer once, over a registry that is always empty
# (installer_road). So no test ran two starts of one app's installers in a row, and nothing asked what is installed
# and what the record says after the second one fails. The class is an action of several steps that can't all be
# taken back, and the harness for it is a registry that the starts change (registry_road): each start writes or
# removes its Uninstall entry as its installer would, each can be answered with its own exit code, and after
# every outcome the test compares the entries that are there with the record AppKata keeps.
@pytest.fixture
def registry_road(installer_road, monkeypatch):
    """installer_road, with Windows' list of installed apps kept as the starts change it: an installer that ends
    well writes its Uninstall entry (HKLM where it was started with administrator rights, HKCU otherwise; an
    `.msi` one of Windows Installer's), and an uninstaller that ends well removes the entry it is of. `answers`
    are the exit codes of the next starts, in order (0 once they are used up), and `also_removes` makes an
    installer take the other hive's entry out itself, as electron-builder's does."""
    road = installer_road
    road.update(entries={}, answers=[], also_removes=False)
    inner = w.shell_execute

    def entry(hive, msi):
        key = "{12345678-1234-1234-1234-123456789ABC}" if msi else "DemoTool_is1"
        return {"hive": hive, "key": key, "wow32": False, "DisplayName": "Demo Tool", "DisplayVersion": "1.0",
                "UninstallString": "MsiExec.exe /X" + key if msi else f'"C:\\{hive}\\Demo Tool\\unins000.exe"',
                **({"WindowsInstaller": 1} if msi else {})}

    def shell_execute(program, args="", elevate=False, **how):
        road["code"] = road["answers"].pop(0) if road["answers"] else 0
        hive = "HKLM" if elevate else "HKCU"
        removes = os.path.basename(program.replace("\\", "/")).startswith("unins") or args.startswith("/x ")
        if removes:                 # an uninstaller is started as it is, with Windows asked where its entry is everyone's
            road["started"].append({"program": program, "args": args, "elevate": elevate, "show": how.get("show", 1)})
            code = road["code"]
        else:
            code = inner(program, args, elevate, **how)
        if w.exit_meaning(code) in ("ok", "restart"):
            if removes:
                road["entries"] = {k: e for k, e in road["entries"].items() if e["hive"] != hive}
            else:
                msi = program == "msiexec.exe" or (elevate and _elevated_values(args)["msi"])
                if road["also_removes"]:
                    road["entries"] = {}
                e = entry(hive, msi)
                road["entries"][w.entry_id(e)] = e
        return code
    monkeypatch.setattr(w, "shell_execute", shell_execute)
    monkeypatch.setattr(w, "uninstall_entries", lambda: {k: dict(e) for k, e in road["entries"].items()})
    return road


def _installed_by(env) -> dict:
    """What AppKata's record says is installed: {} with no record, else its scope and its Uninstall entry's id."""
    import json
    row = env.one("SELECT record FROM installs")
    rec = json.loads(row["record"]) if row else {}
    return {"scope": rec["scope"], "entry": w.entry_id(rec["entry"])} if rec else {}


def _installer_of(server, kind):
    root, base = server
    name = f"setup.{kind}"
    (root / name).write_bytes(b"MZ, an installer")
    return Asset(name, f"{base}/{name}", 16)


def _what_ran(road) -> list[str]:
    """The starts, each by what it is: "install" or "uninstall", and "as administrator" where Windows was asked."""
    out = []
    for s in road["started"]:
        removes = os.path.basename(s["program"].replace("\\", "/")).startswith("unins") or s["args"].startswith("/x ")
        out.append(("uninstall" if removes else "install") + (" as administrator" if s["elevate"] else ""))
    return out


@pytest.mark.parametrize("kind", ["exe", "msi"])
@pytest.mark.parametrize("code, raised", [(1223, "Cancelled"), (5, "InstallError")], ids=["declined", "failed"])
def test_a_move_whose_old_copy_cant_be_uninstalled_ends_with_the_app_as_it_was(registry_road, env, server, tmp_path, kind, code, raised):
    from appkata_core import install
    a = _installer_of(server, kind)
    app = {**APP, "installVersion": "1.0", "exeKind": "inno"}
    install.install(env, app, a, kind, [a], portable=install.Portable(scope="everyone"))
    was, entries = _installed_by(env), list(registry_road["entries"])
    assert was["scope"] == "everyone" and entries == [was["entry"]]
    registry_road["answers"] = [code]
    with pytest.raises(getattr(install, raised)) as e:
        install.install(env, app, a, kind, [a], portable=install.Portable(scope="me"))
    assert type(e.value) is getattr(install, raised)
    # the old copy's uninstaller is the first start and the last: no new install ran, and the record is as it was
    assert _what_ran(registry_road) == ["install as administrator", "uninstall as administrator"]
    assert list(registry_road["entries"]) == entries and _installed_by(env) == was


@pytest.mark.parametrize("kind", ["exe", "msi"])
def test_a_move_uninstalls_an_installers_old_copy_and_then_installs_the_new_one(registry_road, env, server, tmp_path, kind):
    from appkata_core import install
    a = _installer_of(server, kind)
    key = "DemoTool_is1" if kind == "exe" else "{12345678-1234-1234-1234-123456789ABC}"
    app = {**APP, "installVersion": "1.0", "exeKind": "inno"}
    install.install(env, app, a, kind, [a], portable=install.Portable(scope="me"))
    rec = install.install(env, app, a, kind, [a], portable=install.Portable(scope="everyone"))
    # never the new copy beside the old: an installer finds its earlier install by its own ID (the VM's WinMerge)
    assert _what_ran(registry_road) == ["install", "uninstall", "install as administrator"]
    assert list(registry_road["entries"]) == ["HKLM\\" + key] and "note" not in rec
    assert _installed_by(env) == {"scope": "everyone", "entry": "HKLM\\" + key}
    # and back, where the old copy's uninstaller is the one that asks Windows
    install.install(env, app, a, kind, [a], portable=install.Portable(scope="me"))
    assert _what_ran(registry_road)[3:] == ["uninstall as administrator", "install"]
    assert list(registry_road["entries"]) == ["HKCU\\" + key] and _installed_by(env) == {"scope": "me", "entry": "HKCU\\" + key}


@pytest.mark.parametrize("kind", ["exe", "msi"])
@pytest.mark.parametrize("to, code, said", [("everyone", 1223, "everyone"), ("everyone", 1603, "everyone"), ("me", 1223, "you alone"),
                                            ("me", 5, "you alone")],
                         ids=["everyone-declined", "everyone-failed", "me-cancelled", "me-failed"])
def test_a_move_whose_new_install_doesnt_run_leaves_the_app_uninstalled_with_no_record_and_says_so(registry_road, env, server, tmp_path,
                                                                                                    kind, to, code, said):
    from appkata_core import install, wording
    a = _installer_of(server, kind)
    app = {**APP, "installVersion": "1.0", "exeKind": "inno"}
    install.install(env, app, a, kind, [a], portable=install.Portable(scope="me" if to == "everyone" else "everyone"))
    assert _installed_by(env)["scope"] != to
    registry_road["answers"] = [0, code]
    with pytest.raises(install.MovedOut) as e:
        install.install(env, app, a, kind, [a], portable=install.Portable(scope=to))
    assert str(e.value) == wording.say(install.MOVED_OUT, name="Demo Tool", scope=to)
    assert str(e.value) == f"Demo Tool uninstalled: its install for {said} didn't run (install it again)"
    assert (e.value.version, e.value.file) == ("1.0", a.name)           # the copy that was uninstalled, for the Audit (R13.3)
    assert [x.split(" as ")[0] for x in _what_ran(registry_road)] == ["install", "uninstall", "install"]
    # nothing is installed, and no record says otherwise: the record is true, which is what #1106 asked for
    assert registry_road["entries"] == {} and _installed_by(env) == {}
    # ...and Install again installs it, as a first install
    registry_road["started"].clear()
    install.install(env, app, a, kind, [a], portable=install.Portable(scope=to))
    assert len(registry_road["started"]) == 1 and _installed_by(env)["scope"] == to and len(registry_road["entries"]) == 1


def test_a_move_runs_no_uninstaller_for_a_copy_that_is_uninstalled_already(registry_road, env, server, tmp_path):
    from appkata_core import install
    a = _installer_of(server, "exe")
    app = {**APP, "installVersion": "1.0", "exeKind": "inno"}
    install.install(env, app, a, "exe", [a], portable=install.Portable(scope="me"))
    registry_road["entries"].clear()                # uninstalled from Windows' Settings since
    rec = install.install(env, app, a, "exe", [a], portable=install.Portable(scope="everyone"))
    assert _what_ran(registry_road) == ["install", "install as administrator"] and "note" not in rec
    assert list(registry_road["entries"]) == ["HKLM\\DemoTool_is1"] and _installed_by(env) == {"scope": "everyone", "entry": "HKLM\\DemoTool_is1"}


@pytest.mark.parametrize("new", ["portable", "installer"])
@pytest.mark.parametrize("lacks, cause", [("entry", "no uninstall command is known"), ("command", "its Uninstall entry has no uninstall command")])
def test_a_move_over_a_copy_with_no_uninstall_command_goes_on_and_says_the_old_copy_stayed(registry_road, env, server, tmp_path, lacks, cause, new):
    import json
    from appkata_core import install, wording
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "unknown"}, setup, "exe", [setup], portable=p)
    rec = json.loads(env.one("SELECT record FROM installs")["record"])
    rec["entry"] = None if lacks == "entry" else {k: v for k, v in rec["entry"].items() if k != "UninstallString"}
    env.x("UPDATE installs SET record=?", (json.dumps(rec),))          # as an installer that left no Uninstall entry is recorded (#1103)
    registry_road["started"].clear()
    if new == "portable":           # its next release is a portable file
        rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
        assert registry_road["started"] == [] and os.path.isfile(rec["exec"])
    else:                           # or it is moved to Everyone
        rec = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup],
                              portable=dataclasses_replace(p, scope="everyone"))
        assert _what_ran(registry_road) == ["install as administrator"]
    assert rec["note"] == wording.say(install.EARLIER_NOT_UNINSTALLED, cause=cause)
    assert rec["note"] == f"Earlier copy not removed: {cause} (uninstall it from Windows Settings → Apps)"
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    assert "note" not in stored and install._type_installed(stored) == new and stored["scope"] == rec["scope"]
    assert env.one("SELECT version FROM installs")["version"] == ("2.0" if new == "portable" else "1.0")


def test_a_move_over_a_copy_with_no_uninstall_command_keeps_its_record_where_the_new_install_doesnt_run(registry_road, env, server, tmp_path):
    import json
    from appkata_core import install
    setup = _installer_of(server, "exe")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=install.Portable(scope="me"))
    rec = {**json.loads(env.one("SELECT record FROM installs")["record"]), "entry": None}
    env.x("UPDATE installs SET record=?", (json.dumps(rec),))
    registry_road["answers"] = [1223]
    with pytest.raises(install.Cancelled) as e:         # the old copy is still installed: no "uninstalled", and its record stays
        install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=install.Portable(scope="everyone"))
    assert type(e.value) is install.Cancelled and json.loads(env.one("SELECT record FROM installs")["record"]) == rec


def dataclasses_replace(obj, **changes):
    import dataclasses
    return dataclasses.replace(obj, **changes)


# The invariant of a move (pass 2 of #1096's review, P2-4): no uninstaller is started after the new installer. With
# the new copy first, the old copy's uninstaller ran on whatever entry had the old one's id, and an installer that
# writes the very entry the old copy had (it decides its own scope), under a display name that isn't the app's,
# had the copy it had just installed uninstalled, with a record that said installed. The harness is
# registry_road with an installer that always writes one entry, whoever starts it and however it is named.
def test_no_uninstaller_is_started_after_a_moves_new_installer_whatever_entry_it_writes(registry_road, env, server, tmp_path, monkeypatch):
    from appkata_core import install
    inner = w.shell_execute

    def always_for_everyone(program, args="", elevate=False, **how):
        code = inner(program, args, elevate, **how)
        removes = os.path.basename(program.replace("\\", "/")).startswith("unins") or args.startswith("/x ")
        if not removes and w.exit_meaning(code) == "ok":
            registry_road["entries"].clear()
            registry_road["entries"]["HKLM\\AcmeSuite"] = {
                "hive": "HKLM", "key": "AcmeSuite", "wow32": False, "DisplayName": "Acme Suite", "DisplayVersion": "1.0",
                "UninstallString": '"C:\\HKLM\\Acme Suite\\unins000.exe"'}
        return code
    monkeypatch.setattr(w, "shell_execute", always_for_everyone)
    a = _installer_of(server, "exe")
    app = {**APP, "name": "Widget", "repo": "acme/widget", "installVersion": "1.0", "exeKind": "nsis"}
    first = install.install(env, app, a, "exe", [a], portable=install.Portable(scope="me"))
    assert first["scope"] == "everyone" and w.entry_id(first["entry"]) == "HKLM\\AcmeSuite"
    # Install options, Save with nothing changed: the same version again, asked for Just me. An installer that
    # decides its scope itself isn't moved for the scope it wasn't asked (#1104; pass 3's question 1, A): one install
    rec = install.install(env, app, a, "exe", [a], portable=install.Portable(scope="me"))
    ran = _what_ran(registry_road)
    assert ran == ["install", "install"]
    assert not any(x.startswith("uninstall") for x in ran[ran.index("install", 1):])        # the invariant
    assert list(registry_road["entries"]) == ["HKLM\\AcmeSuite"] and w.entry_id(rec["entry"]) == "HKLM\\AcmeSuite"
    assert _installed_by(env) == {"scope": "everyone", "entry": "HKLM\\AcmeSuite"}


# #1104 (PR #1096's review, P1-20; pass 3's question 1: A). How it slipped past: the moves' tests ran installers of a
# kind that can be asked for a scope, so the scope on record was always one AppKata had chosen, and the one test of
# an installer that decides (above) held that no uninstaller runs after the new installer, with the uninstall before
# it taken as given. The class is a recorded value compared with an asked one where nothing was asked. The harness:
# each kind that can't be asked, installed for everyone under Just me as such an installer does, and updated twice.
@pytest.mark.parametrize("exe_kind", ["nsis", "wix", "installshield", "installer", "unknown"])
def test_an_installer_that_decides_its_own_scope_is_updated_with_no_uninstall_between(registry_road, env, server, tmp_path, monkeypatch, exe_kind):
    from appkata_core import install
    assert w.scopes("exe", exe_kind) == []              # a kind that can't be asked
    inner = w.shell_execute

    def for_everyone_whatever_is_asked(program, args="", elevate=False, **how):
        code = inner(program, args, elevate, **how)
        if w.exit_meaning(code) == "ok" and not os.path.basename(program.replace("\\", "/")).startswith("unins"):
            registry_road["entries"].clear()
            registry_road["entries"]["HKLM\\DemoTool"] = {
                "hive": "HKLM", "key": "DemoTool", "wow32": False, "DisplayName": "Demo Tool",
                "DisplayVersion": str(len(registry_road["started"])), "UninstallString": '"C:\\HKLM\\Demo Tool\\unins000.exe"'}
        return code
    monkeypatch.setattr(w, "shell_execute", for_everyone_whatever_is_asked)
    a = _installer_of(server, "exe")
    for version in ("1.0", "1.1", "1.2"):               # installed under the default Just me, and updated twice
        rec = install.install(env, {**APP, "installVersion": version, "exeKind": exe_kind}, a, "exe", [a], portable=install.Portable(scope="me"))
        assert rec["scope"] == "everyone" and _installed_by(env) == {"scope": "everyone", "entry": "HKLM\\DemoTool"}
    assert _what_ran(registry_road) == ["install", "install", "install"]
    assert env.one("SELECT version FROM installs")["version"] == "1.2" and list(registry_road["entries"]) == ["HKLM\\DemoTool"]
    # a kind that can be asked is still moved when it is asked for the other scope (R15.4.1)
    assert install._scope_is_asked("exe", "inno") and install._scope_is_asked("msi", "") and install._scope_is_asked("zip", "")
    assert not install._scope_is_asked("exe", exe_kind) and not install._scope_is_asked("msix", "")
    import reqdocs
    said = " ".join(reqdocs.item("R15.4.1").split())
    assert ("An installer AppKata can't ask for a scope (R15.7.2's table: \"The installer decides\") is never moved for a scope: what it installed "
            "for is recorded and becomes the app's setting, and its update is an update.") in said
    # P4-26: "decides its scope itself" was R15.7.2's word too for an installer that can be asked and may not
    # obey (WinMerge's Inno Setup), which the code does move; R15.4.1 names the ones that can't be asked, and
    # the kind that can is moved as before
    assert "decides its scope itself" not in said and "may still decide for itself" in " ".join(reqdocs.item("R15.7.2").split())
    assert install._scope_is_asked("exe", "inno")


# Pass 4 of #1096's review, P4-9. How it slipped past: every test hands the install the kind of its `.exe`, as if the
# probe before the download always read the file; the probe answers nothing for every failure, and "nothing" is
# the kind #1104 made "decides its own scope". The class: a failed read taken for a reading. The harness: the
# kind a failed probe gives ("unknown"), over an installed Inno Setup copy, with a file whose bytes say what it is.
@pytest.mark.parametrize("bytes_say", ["inno", "nothing"])
def test_a_scope_change_of_an_app_whose_installer_the_probe_couldnt_read_is_still_a_move(registry_road, env, server, tmp_path, monkeypatch,
                                                                                        bytes_say):
    import json
    from appkata_core import install
    root, base = server
    (root / "DemoTool-2.0.exe").write_bytes(b"MZ" + b"\0" * 64 + (b"Inno Setup Setup Data (6.2.0)" if bytes_say == "inno" else b"a program"))
    a, old = Asset("DemoTool-2.0.exe", f"{base}/DemoTool-2.0.exe"), _installer_of(server, "exe")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, old, "exe", [old], portable=install.Portable(scope="me"))
    assert _installed_by(env) == {"scope": "me", "entry": "HKCU\\DemoTool_is1"}
    # Install options, Everyone, Save: the probe of the new file failed, so nothing says what it is
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "unknown"}, a, "exe", [a], portable=install.Portable(scope="everyone"))
    # a move, as for the Inno Setup app it is: the copy for Just me is uninstalled, and none stands beside the new one
    assert _what_ran(registry_road)[:2] == ["install", "uninstall"] and len(registry_road["started"]) == 3
    assert list(registry_road["entries"]) == ([w.entry_id(rec["entry"])] if rec.get("entry") else [])
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    if bytes_say == "inno":         # run as what its own bytes say: silently, for the scope the user chose
        assert stored["installer"] == "inno" and _installed_by(env) == {"scope": "everyone", "entry": "HKLM\\DemoTool_is1"}
        assert _what_ran(registry_road) == ["install", "uninstall", "install as administrator"]
    else:                           # one nothing classifies, run as such
        assert stored["installer"] == "unknown"
    assert install._kind_for_a_scope({"installer": "inno"}, "exe", "unknown") == "inno"
    assert install._kind_for_a_scope({"installer": "inno"}, "exe", "nsis") == "nsis"
    assert install._kind_for_a_scope({"installer": "msi"}, "exe", "unknown") == "unknown"
    assert install._kind_for_a_scope({"current": {}}, "exe", "") == "" and install._kind_for_a_scope({"installer": "inno"}, "msi", "") == ""
    import reqdocs
    assert ("where that read fails and nothing else says what the file is, an installer is run as what the downloaded file's own first "
            "megabyte shows") in " ".join(reqdocs.item("R4.2.1").split())


@pytest.mark.parametrize("new, said", [("msix", "you alone"), ("msi", "everyone")])
def test_a_move_whose_new_install_doesnt_run_says_whom_the_new_install_was_for(registry_road, env, server, tmp_path, monkeypatch, new, said):
    """R15.4.1 (pass 3 of #1096's review, P3-26): the scope the app was asked for was said, "for everyone" of a
    package, which installs for the user alone."""
    from appkata_core import install
    setup = _installer_of(server, "exe")
    everyone = install.Portable(scope="everyone")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=everyone)
    root, base = server
    (root / f"tool-2.0.{new}").write_bytes(b"MZ, an installer")
    if new == "msix":               # a package by its own file, which a move reads before the old copy goes (question 4 of pass 5)
        _a_package(root, "tool-2.0.msix")
    a = Asset(f"tool-2.0.{new}", f"{base}/tool-2.0.{new}")
    # its next release is of another type, asked for everyone as the app is: the package can't be installed (an
    # untrusted signer), and the `.msi`'s own prompt is declined
    monkeypatch.setattr(w, "msix_add", lambda file: (_ for _ in ()).throw(OSError(1, "the package's signer isn't trusted")), raising=False)
    registry_road["answers"] = [0, 1223]
    with pytest.raises(install.MovedOut) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": ""}, a, new, [a], portable=everyone)
    assert str(e.value) == f"Demo Tool uninstalled: its install for {said} didn't run (install it again)"
    assert registry_road["entries"] == {} and _installed_by(env) == {}
    # (an installer of a kind that is for the user alone, or that is known to install for everyone, is said the same way)
    assert install._scope_of_the_new_copy({"exeKind": "squirrel"}, "exe", everyone) == "me"
    # (...and one that can be asked for either is said by the scope asked, which is what _run_installer asks it for,
    # whatever the app is told of it: #1096 had "everyone" here of one learned to install for everyone, which was then
    # started so; #1107 asks an installer for the scope the user chose, R15.7.2, and the two were stacked)
    for asked in ("me", "everyone"):
        assert install._scope_of_the_new_copy({"exeKind": "inno", "installerScope": "everyone"}, "exe", install.Portable(scope=asked)) == asked
    assert install._scope_of_the_new_copy({"exeKind": "portable"}, "exe", everyone) == "everyone"


# Pass 4 of #1096's review, P4-6 (its question 1: B). How it slipped past: P3-26's test ran the two kinds whose
# scope is known (a package, an `.msi`) and asserted "me" of none that decides for itself. The class: a message
# that says what nothing knows. The harness: every kind `windows.scopes` can't ask, moved to from an `.msi` for
# everyone with the new installer's own prompt declined, and the words read.
@pytest.mark.parametrize("exe_kind", ["nsis", "wix", "installshield", "installer", "unknown"])
def test_a_move_to_an_installer_that_decides_its_scope_and_doesnt_run_names_no_one(registry_road, env, server, tmp_path, monkeypatch, exe_kind):
    from appkata_core import install
    assert w.scopes("exe", exe_kind) == []
    msi, setup = _installer_of(server, "msi"), _installer_of(server, "exe")
    everyone = install.Portable(scope="everyone")
    install.install(env, {**APP, "installVersion": "1.0"}, msi, "msi", [msi], portable=everyone)
    registry_road["answers"] = [0, 1223]            # the `.msi`'s uninstall, then the new installer's own prompt, declined
    with pytest.raises(install.MovedOut) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": exe_kind}, setup, "exe", [setup], portable=everyone)
    assert str(e.value) == "Demo Tool uninstalled: its install didn't run (install it again)"
    assert registry_road["entries"] == {} and _installed_by(env) == {}
    for scope in ("me", "everyone"):
        assert install._scope_of_the_new_copy({"exeKind": exe_kind}, "exe", install.Portable(scope=scope)) == ""
    import reqdocs
    assert ("""or, of an installer AppKata can't ask, for whom nothing is known, "<App> uninstalled: its install didn't run """
            """(install it again)\"""") in " ".join(reqdocs.item("R15.4.1").split())


@pytest.mark.parametrize("fails", ["the record's write", "the registry's read", "the record's write, and every read after it"])
def test_an_error_after_a_moves_new_installer_ran_is_not_an_uninstall(registry_road, env, server, tmp_path, monkeypatch, fails):
    """R15.4.1, R13.3 (pass 3 of #1096's review, P3-23): an error once the new copy was installed was taken for a
    new install that didn't run: "uninstalled" was said, and audited, of an app that is installed."""
    import sqlite3
    from appkata_core import install, wording
    a = _installer_of(server, "exe")
    app = {**APP, "installVersion": "1.0", "exeKind": "inno"}
    install.install(env, app, a, "exe", [a], portable=install.Portable(scope="me"))
    if fails.startswith("the record's write"):
        real, read, failed = env.x, env.one, []

        def x(sql, args=()):
            if sql.lstrip().startswith("INSERT OR REPLACE INTO installs"):
                failed.append(sql)
                raise sqlite3.OperationalError("database is locked")
            return real(sql, args)

        def one(sql, args=()):
            # (pass 5 of #1096's review, P5-7: the old copy's version and file were read after the failure, from the
            # database that had just failed; where that read failed too, the Audit's entry named neither)
            if failed and fails.endswith("every read after it"):
                raise sqlite3.OperationalError("disk I/O error")
            return read(sql, args)
        monkeypatch.setattr(env, "x", x)
        monkeypatch.setattr(env, "one", one)
    else:
        entries, reads = w.uninstall_entries, []

        def uninstall_entries():
            reads.append(len(registry_road["started"]))
            if len(registry_road["started"]) == 3:          # after the new installer ended
                raise OSError(5, "Access is denied")
            return entries()
        monkeypatch.setattr(w, "uninstall_entries", uninstall_entries)
    with pytest.raises(install.InstallError) as e:
        install.install(env, app, a, "exe", [a], portable=install.Portable(scope="everyone"))
    assert type(e.value) is install.NotRecorded and not isinstance(e.value, install.MovedOut)
    cause = "database is locked" if fails.startswith("the record's write") else "[Errno 5] Access is denied"
    assert str(e.value) == f"installed, not recorded: {cause} (uninstall it from Windows Settings → Apps, then install it again)"
    assert str(e.value) == wording.say(install.NOT_RECORDED, cause=cause)
    assert _what_ran(registry_road) == ["install", "uninstall", "install as administrator"]
    assert list(registry_road["entries"]) == ["HKLM\\DemoTool_is1"]         # the new copy is installed
    monkeypatch.undo()
    # Pass 4, P4-5. How it slipped past: the test above read the words and never followed them: what the next Sync
    # makes of a copy with no record (one installed another way, by its entry's name, which an install refuses
    # until it is uninstalled: R4.5.3), and what the Audit is given. The end names both copies for the Audit
    # (tests/test_backend.py has its entries), the old record is gone, and the remedy is the one that Sync leaves open.
    assert (e.value.version, e.value.file, e.value.new_version, e.value.new_file) == ("1.0", "setup.exe", "1.0", "setup.exe")
    assert _installed_by(env) == {}
    import reqdocs
    assert ("says \"<App>: installed, not recorded: <cause> (uninstall it from Windows Settings → Apps, then install it again)\"; the Audit "
            "records the old copy's uninstall and the new copy's install (R13.3)") in " ".join(reqdocs.item("R15.4.1").split())


# Pass 4 of #1096's review, P4-35. How it slipped past: every start the moves' tests answered had ended, with a code;
# none raised the wait's own limit, which leaves the installer running. The class is P3-23's: an end after the new
# installer started that is taken for one before it. The harness: the start's wait running out, in a move and in a
# plain install, with what is said and what the record says.
def test_an_installer_still_open_at_the_waits_limit_is_not_a_move_that_didnt_run(registry_road, env, server, tmp_path, monkeypatch):
    from appkata_core import install, wording
    msi, setup = _installer_of(server, "msi"), _installer_of(server, "exe")
    me = install.Portable(scope="me")
    install.install(env, {**APP, "installVersion": "1.0"}, msi, "msi", [msi], portable=me)
    held = w.run_held

    def still_open(file, sha256, program, args="", **how):
        if program != "msiexec.exe" and not os.path.basename(program.replace("\\", "/")).startswith("unins"):
            raise TimeoutError(f"{os.path.basename(program)} didn't finish")       # as shell_execute says at its limit
        return held(file, sha256, program, args, **how)
    monkeypatch.setattr(w, "run_held", still_open)
    # its next release is an installer nothing classifies, which runs with its wizard showing: a move to the other type.
    # Nothing knows whether the open installer will install: the app is uninstalled, and the message says what to do
    # if it does (pass 5 of #1096's review, question 3: B; it was "installed, not recorded", with an install audited)
    with pytest.raises(install.MovedOut) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "unknown"}, setup, "exe", [setup], portable=me)
    assert str(e.value) == wording.say(install.MOVED_OUT_STILL_OPEN, name="Demo Tool")
    assert str(e.value) == ("Demo Tool uninstalled: its new installer was still open after an hour (if it installs the app, uninstall "
                            "that copy from Windows Settings → Apps, then install it again)")
    assert (e.value.version, e.value.file, e.value.why) == ("1.0", "setup.msi", "its move's new installer was still open after an hour")
    assert _installed_by(env) == {} and registry_road["entries"] == {}         # the `.msi`'s copy went first; no record says it is there
    # with no old copy removed it is the install's own error, and nothing is recorded or said of an uninstall
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "unknown"}, setup, "exe", [setup], portable=me)
    assert type(e.value) is install.StillOpen and str(e.value) == "its installer was still open after an hour"
    assert _installed_by(env) == {}
    # ...and a start that never was (Windows refused it) is still "couldn't run the installer"
    monkeypatch.setattr(w, "run_held", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "Access is denied")))
    with pytest.raises(install.InstallError, match="couldn't run the installer: .*Access is denied"):
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "unknown"}, setup, "exe", [setup], portable=me)
    import reqdocs
    assert ("Where the new installer is still open after an hour, which AppKata never ends, nothing knows whether it will install the app: "
            "AppKata keeps no record of it, and says \"<App> uninstalled: its new installer was still open after an hour (if it installs "
            "the app, uninstall that copy from Windows Settings → Apps, then install it again)\"; the Audit records the old copy's "
            "uninstall.") in " ".join(reqdocs.item("R15.4.1").split())


# Pass 4 of #1096's review, what held of P3-24. How it slipped past: the test below had one refusal of the folder for
# everyone, the one the fix asked first (a link), and every other one was inside `secure_folder`, which the road
# stands in for whole. The class: a check that is only reachable with the step that changes something. The harness:
# each refusal `check_programs_folder` can give, through a move, with what ran and the record read.
@pytest.mark.parametrize("refused", ["the command link's place", "the folder for everyone", "a folder above it", "a file at its name",
                                     "one that can't be made", "one that was loosened"])
def test_a_refusal_of_the_new_portable_copy_known_beforehand_stops_the_move_before_the_old_copy_is_uninstalled(registry_road, env, server,
                                                                                                             tmp_path, monkeypatch, refused):
    """R15.4.1, R15.4.3, R15.6 (pass 3 of #1096's review, P3-24): the installer's copy was uninstalled first, and the
    refusal that followed left the app uninstalled, with "uninstalled: its install didn't run" in place of its words."""
    import json
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server)
    links = tmp_path / "bin"
    p = install.Portable(folder=str(tmp_path / "apps"), folder_everyone=str(tmp_path / "Programs"), command_dir=str(links), scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    was, record = _installed_by(env), env.one("SELECT record FROM installs")["record"]
    if refused == "the command link's place":           # a file of the user's own, where the link would go
        links.mkdir()
        (links / "demo-tool.cmd").write_text("@echo mine\n")
        names = str(links / "demo-tool.cmd")
    else:                                               # for everyone now, in a Programs folder that is refused as it is found
        p = dataclasses_replace(p, scope="everyone")
        names, made = str(tmp_path / "Programs"), []
        # the code's own asking, over this folder: each thing it asks of Windows answered here, and nothing made
        monkeypatch.setattr(w, "check_programs_folder", CHECK_PROGRAMS_FOLDER)
        monkeypatch.setattr(w, "link_problem", lambda path: "it is a link" if os.path.islink(path) else "")
        monkeypatch.setattr(w, "drive_problem", lambda path: "")
        monkeypatch.setattr(w, "above_refusal", lambda path: "another account can rename a folder above it" if refused == "a folder above it" else "")
        monkeypatch.setattr(w, "make_refusal", lambda path: ("you couldn't make a folder where it goes", [], []))
        monkeypatch.setattr(w, "make_everyone_folder", lambda *a: made.append(a))
        monkeypatch.setattr(w, "read_acl", lambda path: ({"owner": ME}, ME))
        monkeypatch.setattr(w, "acl_problem", lambda acl, me, root: "Users may change it")
        if refused == "the folder for everyone":        # a link
            (tmp_path / "elsewhere").mkdir()
            os.symlink(tmp_path / "elsewhere", tmp_path / "Programs", target_is_directory=True)
            names += " isn't safe for apps for everyone: it is a link"
        elif refused == "a folder above it":
            names += " isn't safe for apps for everyone: another account can rename a folder above it"
        elif refused == "a file at its name":
            (tmp_path / "Programs").write_text("a file\n")
            names += f" isn't safe for apps for everyone: {w.NOT_A_FOLDER}; {w.NEVER_CHANGED}"
        elif refused == "one that can't be made":       # it isn't there, and the user couldn't make a folder where it goes
            names += " isn't safe for apps for everyone: you couldn't make a folder where it goes"
        else:                                           # it is there, and not as Administrators keep one
            (tmp_path / "Programs").mkdir()
            names += f" isn't safe for apps for everyone: Users may change it; {w.NEVER_CHANGED}"
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    assert not isinstance(e.value, install.MovedOut) and names in str(e.value), str(e.value)
    assert refused == "the command link's place" or (str(e.value) == names and not made)
    import reqdocs
    assert ("What refuses a new portable copy whatever becomes of the old one (something of the user's where its command link goes, "
            "R4.3.1.3; a folder for everyone that is refused as it is found, R15.4.3) is asked before the old copy is uninstalled, and "
            "ends the move the same way, in its own words.") in " ".join(reqdocs.item("R15.4.1").split())
    # no uninstaller was started, and the app is as it was
    assert _what_ran(registry_road) == ["install"] and _installed_by(env) == was and list(registry_road["entries"]) == [was["entry"]]
    assert env.one("SELECT record FROM installs")["record"] == record and json.loads(record)["installer"] == "inno"


# Pass 5 of #1096's review, question 2 (A). How it slipped past: the test above holds every refusal of the Programs
# folder, each of which makes nothing, and the one step that asks the user, its making, stayed after the uninstall.
# The class is P3-24's: what can end the move, asked after the step that can't be undone. The harness: a Programs
# folder that isn't there, its prompt declined and accepted, with the order of the prompt and the uninstall.
@pytest.mark.parametrize("prompt", ["declined", "accepted"])
def test_a_move_to_a_portable_copy_for_everyone_makes_the_programs_folder_before_the_old_copy_is_uninstalled(registry_road, env, server, tmp_path,
                                                                                                            monkeypatch, prompt):
    import json
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server)
    programs = tmp_path / "Programs"
    p = install.Portable(folder=str(tmp_path / "apps"), folder_everyone=str(programs), command_dir="", scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    was, record = _installed_by(env), env.one("SELECT record FROM installs")["record"]
    order = []

    def make(path, *who):               # the script that runs with administrator rights, and its prompt
        order.append("the Programs folder's prompt")
        if prompt == "declined":
            raise w.Declined("the prompt for administrator rights was declined")
        os.mkdir(path)
    monkeypatch.setattr(w, "check_programs_folder", CHECK_PROGRAMS_FOLDER)
    monkeypatch.setattr(w, "secure_folder", lambda path, root, recorded=False: SECURE_FOLDER(path, root=True) if root else os.makedirs(path, exist_ok=True))
    for name, answer in (("link_problem", ""), ("drive_problem", ""), ("above_refusal", ""), ("acl_problem", "")):
        monkeypatch.setattr(w, name, lambda *a, answer=answer: answer)
    monkeypatch.setattr(w, "make_refusal", lambda path: ("", [ME], []))
    monkeypatch.setattr(w, "read_acl", lambda path: ({"owner": ME}, ME))
    monkeypatch.setattr(w, "make_everyone_folder", make)
    uninstall = install._uninstall_for_a_move
    monkeypatch.setattr(install, "_uninstall_for_a_move", lambda *a: order.append("the old copy's uninstall") or uninstall(*a))
    moved = lambda: install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program],
                                    portable=dataclasses_replace(p, scope="everyone"))
    if prompt == "declined":            # the move is cancelled, and the app is as it was: no uninstaller was started
        with pytest.raises(install.Cancelled):
            moved()
        assert order == ["the Programs folder's prompt"] and not programs.exists()
        assert _what_ran(registry_road) == ["install"] and _installed_by(env) == was and list(registry_road["entries"]) == [was["entry"]]
        assert env.one("SELECT record FROM installs")["record"] == record
    else:                               # the folder is made first, then the old copy goes, then the new one is placed in it
        rec = moved()
        assert order == ["the Programs folder's prompt", "the old copy's uninstall"] and _what_ran(registry_road) == ["install", "uninstall"]
        assert rec["scope"] == "everyone" and os.path.dirname(rec["target"]) == str(programs) and registry_road["entries"] == {}
        assert json.loads(env.one("SELECT record FROM installs")["record"])["target"] == rec["target"]
    import reqdocs
    assert ("The folder for everyone is made then too, where it isn't there: its prompt, declined, ends the move with the app as it was."
            ) in " ".join(reqdocs.item("R15.4.1").split())


# Pass 5 of #1096's review, question 4 (A). How it slipped past: the refusals asked before a move's uninstall were
# the ones of where the new copy goes, and what the downloaded file is was read by the step that places it, after
# the uninstall. The class is P3-24's again. The harness: each download that shows by itself that it can't be
# installed, in a move from an installer's copy, with what ran and the record read.
@pytest.mark.parametrize("download", ["no package", "no archive", "an archive with an unsafe path", "an archive with no program"])
def test_a_download_that_shows_it_cant_be_installed_stops_the_move_before_the_old_copy_is_uninstalled(registry_road, env, server, tmp_path,
                                                                                                     monkeypatch, download):
    import zipfile
    from appkata_core import install
    monkeypatch.setattr(w, "powershell", lambda *a, **k: pytest.fail("PowerShell was run for a file that can't be installed"))
    root, base = server
    setup = _installer_of(server, "exe")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    was, record = _installed_by(env), env.one("SELECT record FROM installs")["record"]
    name, kind = ("tool-2.0.msix", "msix") if download == "no package" else ("tool-2.0.zip", "zip")
    if download in ("no package", "no archive"):
        (root / name).write_bytes(b"MZ, and neither a package nor an archive")
    else:
        with zipfile.ZipFile(root / name, "w") as z:
            z.writestr("../outside.exe" if download.endswith("an unsafe path") else "readme.txt", "MZ")
    new = Asset(name, f"{base}/{name}")
    with pytest.raises(Exception) as e:         # noqa: B017, PT011 (whatever a plain install of the file says, said here)
        install.install(env, {**APP, "installVersion": "2.0"}, new, kind, [new], portable=p)
    assert not isinstance(e.value, (install.MovedOut, install.NotRecorded)), e.value
    says = {"no package": "the file is no .msix package; nothing was installed", "no archive": "File is not a zip file",
            "an archive with an unsafe path": "unsafe path in the archive: ../outside.exe",
            "an archive with no program": "couldn't find the program in the archive"}[download]
    assert str(e.value) == says
    # no uninstaller was started, the app is as it was, and nothing of the trial stays in the downloads' folder
    assert _what_ran(registry_road) == ["install"] and _installed_by(env) == was and list(registry_road["entries"]) == [was["entry"]]
    assert env.one("SELECT record FROM installs")["record"] == record
    assert not [n for folder, _, names in os.walk(install.downloads_dir()) for n in names + [os.path.basename(folder)] if n == "trial"]
    import reqdocs
    assert ("So is what the downloaded file itself shows: a file that is no `.msix` package, and an archive that doesn't open, holds an "
            "unsafe path or names no program, end the move with the app as it was, in the install's own words."
            ) in " ".join(reqdocs.item("R15.4.1").split())


@pytest.mark.parametrize("now_installed", ["", "Demo.Tool_1.1.0.0_x64__abc123", "Demo.Tool_1.0.0.0_x64__abc123"],
                         ids=["removed-from-Settings", "updated-outside", "as-recorded"])
def test_a_package_that_was_removed_or_updated_outside_is_no_bar_to_a_move_or_an_uninstall(registry_road, env, server, tmp_path, monkeypatch,
                                                                                            now_installed):
    """R15.4.1, R15.7.4 (pass 3 of #1096's review, P3-25): the recorded full name, which holds the version, was
    removed, and Remove-AppxPackage fails for a package that isn't installed."""
    import json
    from appkata_core import install
    recorded, removed = "Demo.Tool_1.0.0.0_x64__abc123", []

    def remove(name):               # as PowerShell answers for a package that isn't installed
        if name != now_installed:
            raise OSError(1, "Remove-AppxPackage : Deployment failed with HRESULT: 0x80073CF1, Package was not found.")
        removed.append(name)
    monkeypatch.setattr(w, "msix_add", lambda file: "Demo.Tool", raising=False)
    monkeypatch.setattr(w, "msix_full_name", lambda name: recorded, raising=False)
    monkeypatch.setattr(w, "msix_remove", remove, raising=False)
    monkeypatch.setattr(w, "msix_installed", lambda full: now_installed, raising=False)
    root, base = server
    (root / "tool-1.0.msix").write_bytes(b"PK, a package")
    package, setup = Asset("tool-1.0.msix", f"{base}/tool-1.0.msix"), _installer_of(server, "exe")
    p = install.Portable(scope="me")
    install.install(env, {**APP, "installVersion": "1.0"}, package, "msix", [package], portable=p)
    assert json.loads(env.one("SELECT record FROM installs")["record"])["msix"] == recorded
    # its next release is an installer: the package that is there goes, whatever its version, and one that isn't is passed over
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert removed == ([now_installed] if now_installed else []) and "note" not in rec
    assert _installed_by(env) == {"scope": "me", "entry": "HKCU\\DemoTool_is1"} and _what_ran(registry_road) == ["install"]
    # ...and Uninstall of such a record goes through the same way
    env.x("UPDATE installs SET record=?", (json.dumps({"id": "demo-tool", "msix": recorded, "scope": "me"}),))
    del removed[:]
    install.uninstall(env, APP["url"])
    assert removed == ([now_installed] if now_installed else []) and env.one("SELECT 1 FROM installs") is None


# Pass 4 of #1096's review, P4-8. How it slipped past: P3-25's test answered the new lookup with a name or with
# none, and the only failure any stand-in for PowerShell raised was an OSError, a run that ended badly; a run that
# doesn't end raises another kind. The class: a call that can fail two ways caught for one. The harness: each
# PowerShell run of a package's removal timing out, through Uninstall and through a move, with what is said and
# the record read.
@pytest.mark.parametrize("slow, said", [("the lookup", "Windows didn't list its packages in 120 seconds"),
                                        ("the removal", "Windows didn't remove the package in 10 minutes")])
def test_a_packages_lookup_or_removal_that_doesnt_end_is_said_in_words_and_the_record_stays(registry_road, env, server, tmp_path, monkeypatch,
                                                                                           slow, said):
    import json
    import subprocess
    from appkata_core import install
    recorded = "Demo.Tool_1.0.0.0_x64__abc123"

    def powershell(script, env=None, timeout=120, **k):
        if ("Remove-AppxPackage" in script) == (slow == "the removal"):
            raise subprocess.TimeoutExpired(["powershell.exe", "-NoProfile", "-Command", script], timeout)
        return recorded + "\r\n"
    monkeypatch.setattr(w, "powershell", powershell)
    record = json.dumps({"id": "demo-tool", "msix": recorded, "scope": "me"})
    env.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
          (APP["url"], APP["name"], "1.0", "", "tool-1.0.msix", "msix", record, ""))
    # Uninstall: an error in words, which the backend says, and the app is as it was
    with pytest.raises(install.InstallError) as e:
        install.uninstall(env, APP["url"])
    assert str(e.value) == said and "powershell" not in str(e.value)
    assert env.one("SELECT record FROM installs")["record"] == record
    # a move from it (its next release is an installer): it ends there, before the new installer is started
    setup = _installer_of(server, "exe")
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=install.Portable(scope="me"))
    assert str(e.value) == said and not isinstance(e.value, (install.MovedOut, install.NotRecorded))
    assert env.one("SELECT record FROM installs")["record"] == record and _what_ran(registry_road) == []
    # a run that ended badly is said with Windows' own line, as before
    monkeypatch.setattr(w, "powershell", lambda *a, **k: (_ for _ in ()).throw(OSError(1, "Access is denied.")))
    with pytest.raises(install.InstallError, match="Windows couldn't remove the package: .*Access is denied"):
        install.uninstall(env, APP["url"])


def _a_package(root, name="tool-2.0.msix", manifest='<Package xmlns="urn:x"><Identity Name="Demo.Tool" Version="2.0.0.0"/></Package>'):
    import zipfile
    with zipfile.ZipFile(root / name, "w") as z:
        z.writestr("AppxManifest.xml", manifest)
    return name


# What still held of pass 3's P3-23 at pass 4, with P4-34 (latent). How it slipped past: every test stood in for
# the package's install as one call that answers or fails, so nothing failed between its two PowerShell runs, and
# no test gave it a file to read. The class is P3-23's (an end after the new copy is installed taken for one
# before it) and P4-8's (a failure of another kind than the one caught). The harness: the real two steps over a
# stand-in for PowerShell, each failing each way, in a move from an installer's copy and in a first install.
# Pass 5 of #1096's review, P5-1. How it slipped past: this test's "the add, slowly" held the time-out to the words
# of an add that didn't run, which is what the code did, and not to what is so: PowerShell is ended at the limit
# and Windows' own service may still add the package. The class is P4-35's, a wait that ran out taken for a step
# that didn't happen. The harness: the add running out of time with the package then there, not there, the old
# one still there (an update), and the question failing too.
@pytest.mark.parametrize("fails, how", [("the lookup", "badly"), ("the lookup", "slowly"), ("the add", "badly"), ("the add", "slowly"),
                                        ("the add", "slowly, and the package is there"), ("the add", "slowly, and nothing can be asked")])
def test_a_package_whose_add_succeeded_is_installed_whatever_the_lookup_of_its_name_then_does(registry_road, env, server, tmp_path, monkeypatch,
                                                                                               fails, how):
    import json
    import subprocess
    from appkata_core import install, wording
    ran = []

    def powershell(script, env=None, timeout=120, **k):
        ran.append("add" if "Add-AppxPackage" in script else "lookup")
        if (ran[-1] == "add") == (fails == "the add"):
            if how.startswith("slowly"):
                raise subprocess.TimeoutExpired(["powershell.exe", "-Command", script], timeout)
            raise OSError(1, "Deployment failed with HRESULT: 0x80073CF3")
        if fails == "the add" and how == "slowly":                  # asked after the add's time ran out: no such package
            return "\r\n"
        if fails == "the add" and how.endswith("nothing can be asked"):
            raise OSError(1, "Access is denied")
        return "Demo.Tool_2.0.0.0_x64__abc123\r\n"
    monkeypatch.setattr(w, "powershell", powershell)
    root, base = server
    package = Asset(_a_package(root), f"{base}/tool-2.0.msix")
    setup, me = _installer_of(server, "exe"), install.Portable(scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=me)
    if how.endswith("the package is there"):
        # the add ran out of time and Windows added the package all the same: installed, and recorded (P5-1)
        rec = install.install(env, {**APP, "installVersion": "2.0"}, package, "msix", [package], portable=me)
        assert ran == ["add", "lookup"] and (rec["msix"], rec["scope"]) == ("Demo.Tool_2.0.0.0_x64__abc123", "me")
        stored = lambda: env.one("SELECT version, record FROM installs")
        assert json.loads(stored()["record"])["msix"] == rec["msix"] and _what_ran(registry_road) == ["install", "uninstall"]
        # ...and an update of it whose add runs out of time with the old package still the one there didn't run
        del ran[:]
        with pytest.raises(install.InstallError) as e:
            install.install(env, {**APP, "installVersion": "2.1"}, package, "msix", [package], portable=me)
        assert type(e.value) is install.InstallError and str(e.value) == "Windows didn't add the package in 30 minutes"
        assert ran == ["add", "lookup"] and (stored()["version"], json.loads(stored()["record"])["msix"]) == ("2.0", rec["msix"])
        return
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0"}, package, "msix", [package], portable=me)
    assert _what_ran(registry_road) == ["install", "uninstall"] and registry_road["entries"] == {} and _installed_by(env) == {}
    if how.endswith("nothing can be asked"):
        # not known: it counts as installed, as an installer still open at its limit does
        assert type(e.value) is install.NotRecorded and ran == ["add", "lookup"]
        assert str(e.value) == wording.say(install.NOT_RECORDED, cause="Windows didn't add the package in 30 minutes")
    elif fails == "the add":        # the package isn't installed: the move left the app uninstalled, and says so
        assert type(e.value) is install.MovedOut and ran == (["add", "lookup"] if how == "slowly" else ["add"])
        assert str(e.value) == "Demo Tool uninstalled: its install for you alone didn't run (install it again)"
    else:                           # it is: installed and not recorded, with what Windows didn't do
        assert type(e.value) is install.NotRecorded and ran == ["add", "lookup"]
        cause = ("Windows didn't list its packages in 120 seconds" if how == "slowly"
                 else "Windows couldn't name the package it installed: [Errno 1] Deployment failed with HRESULT: 0x80073CF3")
        assert str(e.value) == wording.say(install.NOT_RECORDED, cause=cause)
        assert (e.value.version, e.value.new_version, e.value.new_file) == ("1.0", "2.0", "tool-2.0.msix")
    # a first install (nothing uninstalled before it) says the failure itself, in words
    del ran[:]
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0"}, package, "msix", [package], portable=me)
    assert type(e.value) is install.InstallError and "powershell" not in str(e.value)
    import reqdocs
    assert ("or a package's add ran past its 30 minutes and Windows couldn't then be asked whether the package is there: asked, a package "
            "that is there is installed and recorded, and one that isn't is an install that didn't run)") in " ".join(reqdocs.item("R15.4.1").split())
    if fails == "the add":
        assert str(e.value) == ("Windows didn't add the package in 30 minutes" if how.startswith("slowly")
                                else "Windows couldn't install the package: [Errno 1] Deployment failed with HRESULT: 0x80073CF3")


@pytest.mark.parametrize("file", ["no archive", "no manifest", "a manifest that is no XML", "a manifest that names no package"])
def test_a_download_that_is_no_msix_package_is_said_so_and_nothing_is_run(registry_road, env, server, tmp_path, monkeypatch, file):
    import zipfile
    from appkata_core import install
    monkeypatch.setattr(w, "powershell", lambda *a, **k: pytest.fail("PowerShell was run for a file that is no package"))
    root, base = server
    if file == "no archive":
        (root / "tool-2.0.msix").write_bytes(b"MZ, and no package")
    elif file == "no manifest":
        with zipfile.ZipFile(root / "tool-2.0.msix", "w") as z:
            z.writestr("tool.exe", "MZ")
    else:
        _a_package(root, manifest="<Package" if file.endswith("no XML") else '<Package><Identity Version="1"/></Package>')
    with pytest.raises(w.NotAPackage):
        w.msix_name(str(root / "tool-2.0.msix"))
    package = Asset("tool-2.0.msix", f"{base}/tool-2.0.msix")
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0"}, package, "msix", [package], portable=install.Portable(scope="me"))
    assert type(e.value) is install.InstallError and str(e.value) == "the file is no .msix package; nothing was installed"
    assert env.one("SELECT 1 FROM installs") is None


def test_the_package_installed_now_is_asked_for_by_its_name_and_publisher(monkeypatch):
    asked = []
    monkeypatch.setattr(w, "powershell", lambda script, env=None, **k: asked.append((script, env)) or "Demo.Tool_1.1.0.0_x64__abc123\r\n")
    assert w.msix_installed("Demo.Tool_1.0.0.0_x64__abc123") == "Demo.Tool_1.1.0.0_x64__abc123"
    (script, by), = asked
    assert by == {"AK_N": "Demo.Tool", "AK_A": "x64", "AK_P": "abc123"}
    assert "Get-AppxPackage -Name $env:AK_N" in script and "$_.PublisherId -eq $env:AK_P" in script
    # ...and by its architecture, as its full name has it, whatever its version: a package installed in two
    # architectures is two of one name and publisher, and the other one was given (the owner's decision 7 of Dec 31)
    assert "($_.PackageFullName -split '_')[2] -eq $env:AK_A" in script and "Version" not in script
    assert "Remove" not in script
    del asked[:]
    w.msix_installed("Demo.Tool_1")             # a name that isn't a full one: by its name alone
    assert asked[0][1] == {"AK_N": "Demo.Tool", "AK_A": "", "AK_P": ""}
    # the filter itself, as PowerShell would apply it, over a framework installed for two architectures
    installed = ["Microsoft.VCLibs.140.00_14.0.33519.0_x86__8wekyb3d8bbwe", "Microsoft.VCLibs.140.00_14.0.33519.0_x64__8wekyb3d8bbwe"]

    def get_appx_package(script, env=None, **k):
        assert "$_.PublisherId -eq $env:AK_P" in script and "-split '_')[2] -eq $env:AK_A" in script
        found = [full for full in installed if full.split("_")[0] == env["AK_N"]
                 and (not env["AK_P"] or full.split("_")[-1] == env["AK_P"]) and (not env["AK_A"] or full.split("_")[2].lower() == env["AK_A"].lower())]
        return (found[0] if found else "") + "\r\n"
    monkeypatch.setattr(w, "powershell", get_appx_package)
    assert w.msix_installed("Microsoft.VCLibs.140.00_14.0.30704.0_x64__8wekyb3d8bbwe") == installed[1]      # another version, its own architecture
    assert w.msix_installed("Microsoft.VCLibs.140.00_14.0.30704.0_x86__8wekyb3d8bbwe") == installed[0]
    assert w.msix_installed("Microsoft.VCLibs.140.00_14.0.30704.0_arm64__8wekyb3d8bbwe") == ""


# ---------------------------------------------------------------- an app whose .exe became the other type (R4.9.3; the walk thru of Dec 31, item 57)
# How it slipped past: an update was only ever tested with the type its app was installed as (the saved kind made
# sure of it), so no test installed over a record of the other type, and nothing asked what became of the old
# copy. The class is the one above, a second install of an app that isn't the first one's update in place, and
# registry_road holds it the same way: the entries that are there and the files on disk, against the record.
def _portable_exe_of(server, version="2.0"):
    root, base = server
    name = f"tool-{version}-portable.exe"
    (root / name).write_bytes(b"MZ, and not a program")
    return Asset(name, f"{base}/{name}")


def test_an_installers_app_whose_exe_became_portable_is_uninstalled_and_then_placed(registry_road, env, server, tmp_path, monkeypatch):
    import json
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    was = _installed_by(env)
    assert was == {"scope": "me", "entry": "HKCU\\DemoTool_is1"}
    # its uninstaller declined: nothing is placed, and the app is as it was
    registry_road["answers"] = [1223]
    with pytest.raises(install.Cancelled) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    assert type(e.value) is install.Cancelled and _what_ran(registry_road) == ["install", "uninstall"]
    assert _installed_by(env) == was and list(registry_road["entries"]) == ["HKCU\\DemoTool_is1"] and not os.path.lexists(tmp_path / "apps" / "demo-tool")
    assert env.one("SELECT version FROM installs")["version"] == "1.0"
    # its uninstaller run and the portable copy not placed: uninstalled, with no record, and nothing of the new copy left
    place = install._place
    monkeypatch.setattr(install, "_place", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(install.MovedOut) as e:
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    assert str(e.value) == "Demo Tool uninstalled: its install for you alone didn't run (install it again)"
    assert _what_ran(registry_road)[2:] == ["uninstall"] and registry_road["entries"] == {} and env.one("SELECT 1 FROM installs") is None
    assert not os.path.lexists(tmp_path / "apps" / "demo-tool")
    # and with both run, the app is the portable program alone, its uninstaller run before anything was placed
    monkeypatch.setattr(install, "_place", place)
    install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    registry_road["started"].clear()
    seen = []
    monkeypatch.setattr(install, "_place", lambda *a, **k: (seen.append(dict(registry_road["entries"])), place(*a, **k))[1])
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    assert _what_ran(registry_road) == ["uninstall"] and seen == [{}] and registry_road["entries"] == {}
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    assert "installer" not in stored and "entry" not in stored and os.path.isfile(rec["exec"]) and stored["current"] == rec["current"]
    assert env.one("SELECT version FROM installs")["version"] == "2.0"
    assert install.uninstall(env, APP["url"]) == [] and not os.path.lexists(rec["target"])


def test_a_portable_app_whose_exe_became_an_installer_is_installed_and_then_its_folder_removed(registry_road, env, server, tmp_path):
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    assert os.path.isfile(was["exec"]) and was["shortcuts"]
    # its installer fails: the portable copy is there whole, and is what the record holds
    registry_road["answers"] = [1603]
    with pytest.raises(install.InstallError):
        install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert os.path.isfile(was["exec"]) and os.path.exists(was["shortcuts"][0]["path"]) and registry_road["entries"] == {}
    assert env.one("SELECT version FROM installs")["version"] == "1.0"
    # and with it run, the app is the installer's alone
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert _installed_by(env) == {"scope": "me", "entry": "HKCU\\DemoTool_is1"} and "note" not in rec and "current" not in rec
    assert not os.path.lexists(was["target"]) and not os.path.exists(was["shortcuts"][0]["path"])


def test_a_type_is_another_between_any_two_of_a_portable_program_an_installer_an_msi_and_an_msix():
    import itertools
    from appkata_core import install
    records = {"portable": {"current": {"path": "x"}, "target": "t"}, "installer": {"installer": "inno", "entry": {}},
               "msi": {"installer": "msi", "entry": {}}, "msix": {"msix": "Demo.Tool", "scope": "me"}}
    files = {"portable": [("exe", "portable"), ("zip", "")], "msi": [("msi", "")], "msix": [("msix", "")],
             "installer": [("exe", "inno"), ("exe", "nsis"), ("exe", "installer"), ("exe", "unknown"), ("exe", "")]}
    assert {t: install._type_installed(r) for t, r in records.items()} == {t: t for t in records}
    # every pair once: the same type is none, and any other is (the question's cases among them: an installer
    # .exe to an .msi and back, a portable program to an .msix and back)
    for was, now_ in itertools.product(records, files):
        for kind, exe_kind in files[now_]:
            assert install._other_type(records[was], kind, exe_kind) is (was != now_), (was, kind, exe_kind)
    assert not install._other_type({}, "exe", "inno") and not install._other_type({"pendingSetup": "x"}, "msi", "")
    assert not install._other_type(records["portable"], "appimage", "")         # no Windows type


@pytest.mark.parametrize("was, now_", [("exe", "msi"), ("msi", "exe"), ("msix", "exe"), ("msix", "zip"), ("zip", "msix"), ("exe", "msix")])
def test_an_update_to_a_file_of_another_type_leaves_one_copy_the_new_one(registry_road, env, server, tmp_path, monkeypatch, was, now_):
    import json
    from appkata_core import install
    root, base = server
    packages = []
    monkeypatch.setattr(w, "msix_add", lambda file: packages.append("Demo.Tool_1") or "Demo.Tool_1", raising=False)
    monkeypatch.setattr(w, "msix_full_name", lambda name: name, raising=False)
    monkeypatch.setattr(w, "msix_remove", lambda name: packages.remove(name), raising=False)
    monkeypatch.setattr(w, "msix_installed", lambda name: name if name in packages else "", raising=False)

    def file_of(kind, version):
        if kind == "zip":
            return Asset(_plain_zip(root, version), f"{base}/tool-{version}-win-x64.zip")
        (root / f"setup-{version}.{kind}").write_bytes(b"MZ, an installer")
        if kind == "msix":          # a package by its own file, which a move reads before the old copy goes
            return Asset(_a_package(root, f"setup-{version}.msix"), f"{base}/setup-{version}.msix")
        return Asset(f"setup-{version}.{kind}", f"{base}/setup-{version}.{kind}", 16)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    a1, a2 = file_of(was, "1.0"), file_of(now_, "2.0")
    first = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "inno"}, a1, was, [a1], portable=p)
    assert install._type_installed(first) == {"exe": "installer", "zip": "portable"}.get(was, was)
    registry_road["started"].clear()
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, a2, now_, [a2], portable=p)
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    assert install._type_installed(stored) == {"exe": "installer", "zip": "portable"}.get(now_, now_) and "note" not in rec
    # one copy is installed, the one the record holds: no entry, package or folder of the old one is left
    assert len(registry_road["entries"]) == (now_ in ("exe", "msi")) and len(packages) == (now_ == "msix")
    assert os.path.isdir(tmp_path / "apps" / "demo-tool") == (now_ == "zip")
    if was in ("exe", "msi"):       # an installer's old copy went first
        assert _what_ran(registry_road)[0] == "uninstall"
    assert env.one("SELECT version, kind FROM installs")["kind"] == now_


# ---------------------------------------------------------------- a move removes the old copy alone (pass 2 of #1096's review, P2-3, P2-6, P2-8)
# How they slipped past: every move's test gave the new copy a place of its own (another folder, no command link),
# and a stand-in installer that writes a registry entry and no file, so removing "the old copy" could delete
# anything and the tests saw the old copy gone. The class is a removal that is wider than what it is of. The
# harness: registry_road with an installer that installs into a folder, and after each move a look at what the
# new record names, which must all be there.
def _installs_into(road, monkeypatch, folder, files=("Demo Tool.exe", "unins000.exe")):
    """Make road's installer put its program in `folder`, as a per-user installer does in its default folder."""
    inner = w.shell_execute

    def shell_execute(program, args="", elevate=False, **how):
        code = inner(program, args, elevate, **how)
        removes = os.path.basename(program.replace("\\", "/")).startswith("unins") or args.startswith("/x ")
        if not removes and w.exit_meaning(code) == "ok":
            os.makedirs(folder, exist_ok=True)
            for f in files:
                with open(os.path.join(folder, f), "w", encoding="utf-8") as out:
                    out.write("MZ, installed")
        return code
    monkeypatch.setattr(w, "shell_execute", shell_execute)


def test_a_portable_apps_move_to_an_installer_that_installs_into_its_folder_leaves_the_installers_files(registry_road, env, server, tmp_path,
                                                                                                        monkeypatch):
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me")
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    folder = was["target"]
    held = sorted(os.listdir(folder))
    assert held and os.path.isfile(was["exec"])
    _installs_into(registry_road, monkeypatch, folder)          # Inno Setup's and electron-builder's default, by the app's name
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    # the portable copy is gone, the installer's is whole, and nothing is said of a copy that stayed
    assert sorted(os.listdir(folder)) == ["Demo Tool.exe", "unins000.exe"] and not set(held) & set(os.listdir(folder))
    assert "note" not in rec and _installed_by(env) == {"scope": "me", "entry": "HKCU\\DemoTool_is1"}
    assert not os.path.exists(was["shortcuts"][0]["path"])


@pytest.mark.parametrize("what, cause", [("the folder", "its folder couldn't be deleted"), ("a link", "its link couldn't be removed"),
                                         ("running", "it is running")])
def test_a_portable_old_copy_that_cant_be_removed_after_an_installers_install_is_said_with_it(registry_road, env, server, tmp_path, monkeypatch,
                                                                                            what, cause):
    import json
    from appkata_core import install, wording
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "bin"), scope="me")
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    stays = was["target"]
    if what == "the folder":            # as Windows' removal leaves what another program holds open, with no error
        monkeypatch.setattr(install, "_remove_tree", lambda path: None)
    elif what == "a link":              # its command link, which is outside its folder
        monkeypatch.setattr(w, "remove_shim", lambda path: (_ for _ in ()).throw(PermissionError(13, "Access is denied", path)))
        stays, = was["shims"]
    else:                               # started while its installer ran
        monkeypatch.setattr(w, "processes_in", lambda folder: ["tool.exe"] if len(registry_road["started"]) else [])
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert rec["note"] == wording.say(install.EARLIER_NOT_DELETED, cause=cause, folder=stays)
    assert rec["note"] == f"Earlier copy not removed: {cause} (delete {stays})"
    # the install went through: the installer's copy is the one the record holds, and the note is said once
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    assert "note" not in stored and _installed_by(env) == {"scope": "me", "entry": "HKCU\\DemoTool_is1"}
    assert os.path.lexists(stays) and (what != "a link" or not os.path.lexists(was["target"]))


def test_each_part_of_a_portable_old_copy_that_stays_is_named(registry_road, env, server, tmp_path, monkeypatch):
    """R15.4.1 (pass 5 of #1096's review, question 1: B). The install's note named the first part it found that
    stayed, and it is the only place the parts are named: the record that named them is replaced. How it slipped
    past: the test above makes one part stay at a time. Here the folder and the command link both stay."""
    import json
    from appkata_core import install, wording
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "bin"), scope="me")
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    (shim,) = was["shims"]
    monkeypatch.setattr(install, "_remove_tree", lambda path: None)
    monkeypatch.setattr(w, "remove_shim", lambda path: (_ for _ in ()).throw(PermissionError(13, "Access is denied", path)))
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert rec["note"] == (f"Earlier copy not removed: its folder couldn't be deleted (delete {was['target']}); "
                           f"its link couldn't be removed (delete {shim})")
    assert rec["note"] == "; ".join([wording.say(install.EARLIER_NOT_DELETED, cause="its folder couldn't be deleted", folder=was["target"]),
                                     wording.say(install.EARLIER_ALSO, cause="its link couldn't be removed", folder=shim)])
    assert os.path.lexists(was["target"]) and os.path.lexists(shim)
    assert "note" not in json.loads(env.one("SELECT record FROM installs")["record"])
    import reqdocs
    assert ("the install says the same message after either kind of new copy, naming each part that stayed, one after another "
            "(\"Earlier copy not removed: <cause> (delete <folder>); <cause> (delete <link>)\").") in " ".join(reqdocs.item("R15.4.1").split())


def test_an_installer_that_writes_its_own_shortcut_where_the_portable_copys_was_keeps_it_after_the_move(registry_road, env, server, tmp_path,
                                                                                                       monkeypatch):
    """R15.4.1 (pass 3 of #1096's review, P3-21): the installer installs into the portable copy's folder and writes
    its Start-menu shortcut at the old shortcut's path, as electron-builder's per-user installer does."""
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me", app_menu=True)
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    (shortcut,) = was["shortcuts"]
    lnk, folder = shortcut["path"], was["target"]
    assert os.path.isfile(lnk) and install._still_starts(shortcut)
    _installs_into(registry_road, monkeypatch, folder)
    inner = w.shell_execute

    def with_its_shortcut(program, args="", elevate=False, **how):
        code = inner(program, args, elevate, **how)
        if w.exit_meaning(code) == "ok" and not os.path.basename(program.replace("\\", "/")).startswith("unins"):
            w.make_shortcut(lnk, os.path.join(folder, "Demo Tool.exe"))        # the installer's own, at the same name
        return code
    monkeypatch.setattr(w, "shell_execute", with_its_shortcut)
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "electron"}, setup, "exe", [setup], portable=p)
    assert "note" not in rec and sorted(os.listdir(folder)) == ["Demo Tool.exe", "unins000.exe"]
    assert os.path.isfile(lnk) and w.shortcut_targets(lnk)[os.path.normcase(lnk)] == os.path.join(folder, "Demo Tool.exe")
    assert install._still_starts(shortcut) is False     # it is the installer's by now, and no more the old record's


# Pass 4 of #1096's review, P4-7 and its question 3 (A). How it slipped past: P3-21's test read the shortcut back
# through a stand-in that answers with the very text it was made with, where the shell writes a program's path
# its own way, and no test made the read fail. The class is what held of P2-8: one file under two spellings
# compared as text. The harness: the old copy's program named through a link to its folder in the record and by
# its real path in the shell's answer, and a shortcut whose read fails, each through a move to an installer.
@pytest.mark.parametrize("read", ["another spelling", "fails"])
def test_an_old_shortcut_is_removed_whatever_way_its_program_is_spelled_and_one_that_cant_be_read_is_named(registry_road, env, server, tmp_path,
                                                                                                          monkeypatch, read):
    from appkata_core import install, wording
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    (tmp_path / "real-apps").mkdir()
    os.symlink(tmp_path / "real-apps", tmp_path / "apps", target_is_directory=True)        # the apps folder, reached through a link
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me", app_menu=True)
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    (shortcut,) = was["shortcuts"]
    lnk = shortcut["path"]
    assert str(tmp_path / "apps") in shortcut["target"] and os.path.isfile(lnk)
    stand_in = w.shortcut_targets

    def as_the_shell_writes_it(*where):
        if read == "fails":
            raise OSError(1, "PowerShell failed")
        return {at: os.path.realpath(starts) if starts else "" for at, starts in stand_in(*where).items()}
    monkeypatch.setattr(w, "shortcut_targets", as_the_shell_writes_it)
    assert install._still_starts(shortcut) is (None if read == "fails" else True)
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert not os.path.lexists(was["target"])                   # the old copy's folder, and its program, are gone
    if read == "fails":         # kept, since nothing tells whose it is, and named for the user to remove
        assert os.path.isfile(lnk)
        assert rec["note"] == wording.say(install.EARLIER_NOT_DELETED, cause="its Start-menu shortcut couldn't be read", folder=lnk)
        assert rec["note"] == f"Earlier copy not removed: its Start-menu shortcut couldn't be read (delete {lnk})"
    else:                       # removed: no Start-menu entry is left that starts a program which is gone
        assert not os.path.lexists(lnk) and "note" not in rec


def test_a_portable_copys_own_shortcut_goes_with_it_where_the_installer_writes_none(registry_road, env, server, tmp_path, monkeypatch):
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me", app_menu=True)
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    (shortcut,) = was["shortcuts"]
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    assert "note" not in rec and not os.path.lexists(shortcut["path"]) and not os.path.lexists(was["target"])


def test_a_moved_apps_command_link_stays_where_its_folder_is_named_another_way(everyone_road, env, server, tmp_path):
    """What still held of P2-8 at pass 3: the command links folder under another spelling (a junction, here a link
    to it) is the same folder, and the link the new record names there was deleted as the old copy's."""
    import dataclasses
    import json
    from appkata_core import install
    root, base = server
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    links, alias = tmp_path / "bin", tmp_path / "bin-alias"
    me = install.Portable(folder=str(tmp_path / "apps"), folder_everyone=str(tmp_path / "Programs"), scope="me", command_dir=str(links))
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    first = install.install(env, app, a, "zip", [a], portable=me)
    assert first["shims"] and all(os.path.isfile(s) for s in first["shims"])
    try:
        os.symlink(links, alias, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make a link")
    rec = install.install(env, app, a, "zip", [a], portable=dataclasses.replace(me, scope="everyone", command_dir=str(alias)))
    stored = json.loads(env.one("SELECT record FROM installs")["record"])
    assert stored["shims"] and all(s.startswith(str(alias)) for s in stored["shims"]) and stored["shims"] != first["shims"]
    assert all(os.path.isfile(s) for s in stored["shims"]) and "note" not in rec


def test_a_portable_old_copy_under_a_folder_at_a_drives_root_is_removed_by_a_move(registry_road, env, server, tmp_path, monkeypatch):
    """R15.4.1 (pass 3 of #1096's review, P3-27, latent): `realpath("D:\\\\")` ends in the separator, so `root + os.sep`
    matched no folder under it: the old copy stayed, and nothing was said. Here the root's path is given the
    separator a drive's root has."""
    from appkata_core import install
    setup, program = _installer_of(server, "exe"), _portable_exe_of(server, "1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir="", scope="me", app_menu=False)
    was = install.install(env, {**APP, "installVersion": "1.0", "exeKind": "portable"}, program, "exe", [program], portable=p)
    real = os.path.realpath
    at_a_root = real(str(tmp_path / "apps"))
    monkeypatch.setattr(os.path, "realpath", lambda path, **k: at_a_root + os.sep if real(path, **k) == at_a_root else real(path, **k))
    rec = install.install(env, {**APP, "installVersion": "2.0", "exeKind": "inno"}, setup, "exe", [setup], portable=p)
    monkeypatch.undo()
    assert not os.path.lexists(was["target"]) and "note" not in rec


def test_a_portable_app_moved_to_everyone_and_back_keeps_its_command_link(everyone_road, env, server, tmp_path):
    import dataclasses
    import json
    from appkata_core import install
    root, base = server
    a = Asset(_plain_zip(root, "1.0"), f"{base}/tool-1.0-win-x64.zip")
    links = str(tmp_path / "bin")
    me = install.Portable(folder=str(tmp_path / "apps"), folder_everyone=str(tmp_path / "Programs"), scope="me", command_dir=links)
    app = {**APP, "name": "Tool", "installVersion": "1.0"}
    first = install.install(env, app, a, "zip", [a], portable=me)
    assert first["shims"] and all(os.path.isfile(s) for s in first["shims"])
    for scope in ("everyone", "me"):
        rec = install.install(env, app, a, "zip", [a], portable=dataclasses.replace(me, scope=scope))
        stored = json.loads(env.one("SELECT record FROM installs")["record"])
        # what the record names is there: the command link, at the one path both copies have it at
        assert rec["scope"] == scope and stored["shims"] == first["shims"] and all(os.path.isfile(s) for s in stored["shims"])
        assert os.path.isfile(rec["exec"]) and all(os.path.exists(x["path"]) for x in stored["shortcuts"]) and "note" not in rec
    assert not os.path.lexists(os.path.join(str(tmp_path / "Programs"), os.path.basename(first["target"])))      # the copy for everyone is gone
