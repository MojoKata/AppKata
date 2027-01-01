"""Every test's own home (tests/conftest.py, issue #718): what a test writes to "~" lands in its
tmp_path, and a run fails when AppKata's files in the real home changed while it ran.

How it slipped past: tier 1 and CI run in containers, whose home is thrown away with them, so where
a test wrote never showed. On a developer's machine the same tests ran with that person's HOME:
tests/test_demo_remake.py built the demo's Trusts into ~/.local/share/appkata/trusts on every run
(54 clones by 2026-11-25), and a launcher, its command link and its menu entry appeared in ~/bin
and ~/.local/share/applications. The class: a test that reaches what the machine's user owns
because nothing gave it a place of its own. The fixture gives every test one; the check at the
end of a run is for what the fixture can't hold: a fixture of a wider scope, a thread a test left
running, a test that set HOME back.

And the run's own temp place, with every test's own folder in it (the owner's decision of Dec 30; #1057's
review, P2-1), at the end: the same rule for what a run makes with `tempfile`, which lands in its checkout's
`temp/tests`, and for the folder Add trust's Check makes there.

And the real system, which every module that reads it as it loads has read before a test stands in for another
(the owner's decision of Dec 30), last."""

import ast
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

import conftest
import devtools
from appkata_core import platform

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def _under(path, folder):
    return os.path.commonpath([os.path.abspath(path), str(folder)]) == str(folder)


def test_what_a_test_writes_to_its_home_lands_in_its_tmp_path(tmp_path):
    places = [platform.data_dir(), platform.apps_dir()]
    if os.name != "nt":       # Windows asks its own variables for a home, not HOME: there AppKata's two are what count
        places += [platform.desktop_dir(), os.path.expanduser("~"), os.path.expanduser("~/bin")]
    for place in places:
        assert _under(place, tmp_path), place                    # before anything is written
    trusts = os.path.join(platform.data_dir(), "trusts", "someone")
    os.makedirs(trusts)
    assert (tmp_path / ".local" / "share" / "appkata" / "trusts" / "someone").is_dir()
    if os.name != "nt":       # and a program the test starts has the same home
        subprocess.run(["sh", "-c", "mkdir -p ~/.local/share/appkata/sandboxes/demo ~/bin/apps/demo"], check=True)
        assert (tmp_path / ".local" / "share" / "appkata" / "sandboxes" / "demo").is_dir()
        assert (tmp_path / "bin" / "apps" / "demo").is_dir()


def test_a_homes_changes_are_named_and_only_those_of_appkatas_own_files(tmp_path):
    home = tmp_path / "someone"
    menu, data = home / ".local" / "share" / "applications", home / ".local" / "share" / "appkata"
    for d in ("bin/apps/demo", ".local/share/applications", ".config"):
        (home / d).mkdir(parents=True)
    (home / "bin" / "tool").write_text("a tool\n")
    (home / "bin" / "apps" / "demo" / "run").write_text("#!/bin/sh\n")
    (menu / "other.desktop").write_text("[Desktop Entry]\nName=Another program\n")
    (menu / "appkata-links.desktop").write_text("[Desktop Entry]\n")
    links = os.name != "nt"       # a command link is a symbolic link, which Windows keeps for administrators
    if links:
        os.symlink(str(home / "bin" / "apps" / "demo" / "run"), home / "bin" / "demo")
    before = conftest.home_state(str(home))
    assert conftest.home_changes(before, conftest.home_state(str(home))) == []

    # another program's files: elsewhere in the home, and in the two folders AppKata shares with them
    (home / ".config" / "other.conf").write_text("not AppKata's\n")
    (home / "notes.txt").write_text("nor this\n")
    (home / "bin" / "tool").write_text("a tool, changed\n")
    (home / "bin" / "my-own-tool").write_text("installed meanwhile\n")
    (menu / "other.desktop").unlink()
    (menu / "mimeinfo.cache").write_text("[MIME Cache]\n")
    (menu / "appkatalog.desktop").write_text("[Desktop Entry]\nName=Only named alike\n")
    if links:
        os.symlink("/usr/bin/true", home / "bin" / "true")                      # a link, and not into an apps folder
    assert conftest.home_changes(before, conftest.home_state(str(home))) == []

    # AppKata's own: its data, an app's files, the menu entries it names, the command links to its apps
    (data / "trusts").mkdir(parents=True)                                       # the data folder wasn't there
    (menu / "appkata-demo.desktop").write_text("[Desktop Entry]\n")
    (menu / "appkata.desktop").write_text("[Desktop Entry]\n")
    (menu / "appkata-links.desktop").write_text("[Desktop Entry]\nName=Links\n")
    (home / "bin" / "apps" / "demo" / "run").unlink()
    new = [data, data / "trusts", menu / "appkata-demo.desktop", menu / "appkata.desktop"]
    gone = [home / "bin" / "apps" / "demo" / "run"]
    if links:
        (home / "bin" / "demo").unlink()
        os.symlink("apps/fresh/run", home / "bin" / "fresh")                    # relative, to this home's apps
        os.symlink(str(tmp_path / "a-test" / "bin" / "apps" / "leaked" / "run"), home / "bin" / "leaked")   # to a test's own
        new += [home / "bin" / "fresh", home / "bin" / "leaked"]
        gone += [home / "bin" / "demo"]
    changes = conftest.home_changes(before, conftest.home_state(str(home)))
    # a folder that gained or lost an entry counts as changed too, by its time; the test holds what is certain
    assert sorted(c for c in changes if not c.startswith("changed: ")) == sorted(
        [f"new: {p}" for p in new] + [f"gone: {p}" for p in gone])
    assert f"changed: {menu / 'appkata-links.desktop'}" in changes
    assert not [c for c in changes if c.endswith(("tool", "true", "other.desktop", "mimeinfo.cache", "appkatalog.desktop"))]
    assert not [c for c in changes if c.split(": ")[1] in (str(home / "bin"), str(menu))]     # nor the shared folders themselves


INNER = '''import os
import conftest


def test_writes_to_its_own_home():
    os.makedirs(os.path.join(os.environ["APPKATA_DATA"], "trusts", "someone"))


def test_another_program_writes_in_the_real_home():        # as another process would meanwhile: the check can't tell who wrote
    for folder, name in (("bin", "my-own-tool"), (os.path.join(".local", "share", "applications"), "other.desktop")):
        os.makedirs(os.path.join(conftest.REAL_HOME, folder), exist_ok=True)
        with open(os.path.join(conftest.REAL_HOME, folder, name), "w") as f:
            f.write("not AppKata's\\n")


def test_reaches_the_real_home():
    os.makedirs(os.path.join(conftest.REAL_HOME, ".local", "share", "appkata", "trusts", "leaked"))
    os.makedirs(os.path.join(conftest.REAL_HOME, "bin", "apps", "leaked"))
'''


def _run(tmp_path, *tests, inner=INNER, checkout=None, name="test_inner.py", system=None, plugin=True, also=()):
    """pytest on INNER's tests (all of them when none is named), in a file of that `name`, with tests/conftest.py
    as its plugin, by a user whose home is tmp_path/real, on a system whose temp place is tmp_path/temp, or the
    folder `system`. With `checkout`, the plugin is a copy of conftest.py in that folder's `tests`, as a checkout
    has it, so the run's own temp place is that folder's `temp/tests`; pytest is then told no place for its own
    folders, and has the run's. Without `plugin`, pytest alone, as a run had it before conftest.py did what is
    asked about. `also` is more folders its Python imports from (where this run's PySide6 is)."""
    real = tmp_path / "real"
    real.mkdir(exist_ok=True)
    system = system or tmp_path / "temp"
    os.makedirs(system, exist_ok=True)
    (tmp_path / name).write_text(inner)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")           # its own settings: tmp_path is in a checkout, whose settings pytest would find above it
    plugins, own = os.path.join(ROOT, "tests"), ["--basetemp", str(tmp_path / "inner-tmp")]
    if checkout is not None:
        plugins, own = str(checkout / "tests"), []
        if not os.path.isdir(plugins):
            os.makedirs(plugins)
            for plugin_file in ("conftest.py", "parts.py"):
                shutil.copy(os.path.join(ROOT, "tests", plugin_file), plugins)
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPKATA_")}    # no list, part or measuring of the outer run's
    env.update(HOME=str(real), USERPROFILE=str(real), PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.pathsep.join([plugins, os.path.join(ROOT, "src"), *also]),
               **dict.fromkeys(conftest.TEMP_NAMES, str(system)))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *(["-p", "conftest"] if plugin else []), *own,
                        *([f"{name}::{t}" for t in tests] or [name])],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr, real


HEADING = " failed: AppKata's files in the real home changed during the run"       # " failed" is what the tiers read


def test_a_run_that_changed_the_real_home_fails_and_one_that_kept_to_its_own_passes(tmp_path):
    rc, out, real = _run(tmp_path, "test_writes_to_its_own_home")
    assert rc == 0 and "1 passed" in out, out
    assert not (real / ".local").exists()                        # its trusts went to the test's tmp_path
    rc, out, real = _run(tmp_path)
    leaked = [real / ".local" / "share" / "appkata" / "trusts" / "leaked", real / "bin" / "apps" / "leaked"]
    assert all(p.is_dir() for p in leaked)
    assert rc == 1 and "3 passed" in out, out                    # no test failed: the run did
    assert HEADING in out and "another process" in out, out      # and says who else it may have been
    for p in leaked:
        assert f"new: {p}" in out, out
    assert "my-own-tool" not in out and "other.desktop" not in out, out


def test_another_programs_files_appearing_in_the_shared_folders_dont_fail_the_run(tmp_path):
    # P2-1 of pull request #717's review: the check counted ~/bin and the menu folder whole, so a tool
    # installed there while the tests ran failed a run in which every test passed, and named no cause.
    rc, out, real = _run(tmp_path, "test_writes_to_its_own_home", "test_another_program_writes_in_the_real_home")
    assert (real / "bin" / "my-own-tool").is_file() and (real / ".local" / "share" / "applications" / "other.desktop").is_file()
    assert rc == 0 and "2 passed" in out and HEADING not in out, out


# ---- the run's own temp place, and every test's folder in it (the owner's decision of Dec 30; #1057's review, P2-1) ----
# How it slipped past: as with the home, nothing showed where a test wrote. The temp place was the system's for
# every run: pytest's own folders, Python's `tempfile`, the programs a test starts. So the folder each Add
# trust's Check made there and nobody removed was one among a machine's thousands, and 4.1 GB of pytest's
# folders stood beside them. The class is the home's: a test that reaches what the machine's user owns because
# nothing gave it a place of its own.
def test_the_runs_temp_place_is_its_checkouts_and_a_tests_own_is_a_folder_in_it(tmp_path, own_temp):
    # this run's: the checkout's temp/tests, which git ignores, named by the variable for every program a test starts
    assert conftest.TESTS_TEMP == os.path.join(conftest.ROOT, "temp", "tests")
    with open(os.path.join(conftest.ROOT, ".gitignore"), encoding="utf-8") as f:
        assert "/temp/" in f.read().split()
    assert conftest.RUN_TEMP in (conftest.TESTS_TEMP, conftest.SYSTEM_TEMP)
    if conftest.RUN_TEMP == conftest.TESTS_TEMP:
        assert [os.environ[name] for name in conftest.TEMP_NAMES] == [conftest.RUN_TEMP_NAME] * len(conftest.TEMP_NAMES)
        # ...by a short name, a link to it in the runs' folder of the system's own temp place, which leaves a socket
        # named in it room whatever the checkout's path (P4-4); on Windows, where a local server's name is no path, by its own
        named = conftest.RUN_TEMP_NAME
        if os.name == "nt":
            assert named == conftest.TESTS_TEMP
        else:
            assert os.path.islink(named) and os.path.realpath(named) == os.path.realpath(conftest.TESTS_TEMP)
            assert os.path.dirname(named) == conftest.SHORT_PARENT and re.fullmatch(r"run-[0-9a-f]{8}", os.path.basename(named))
            assert len(os.fsencode(named)) + len("/appkata-") + 12 <= conftest.SOCKET_MAX == 106
    else:               # a run that can't write its checkout keeps the system's (a sandbox tier's container)
        assert not os.access(conftest.TESTS_TEMP, os.W_OK) and conftest.RUN_TEMP_NAME == conftest.RUN_TEMP
    assert conftest.TEMP_NAMES == (("TMPDIR", "TEMP", "TMP") if os.name == "nt" else ("TMPDIR",))
    # pytest's own folders are in it, and so is the test's own, beside its tmp_path
    assert conftest._within(tmp_path, conftest.RUN_TEMP) and conftest._within(own_temp, conftest.RUN_TEMP)
    assert tempfile.gettempdir() == own_temp == str(tmp_path) + ".temp" and own_temp != conftest.RUN_TEMP
    assert os.listdir(own_temp) == [] and not os.path.exists(tmp_path / "temp")        # beside the test's home, not in it
    made = tempfile.mkdtemp(prefix=conftest.CHECKS)
    with tempfile.TemporaryDirectory(prefix="appkata-kind-") as other:
        assert os.path.dirname(made) == os.path.dirname(other) == own_temp
    assert conftest.checks_left(own_temp) == {made} and made not in conftest.checks_left()
    assert conftest.checks_left(os.path.join(own_temp, "no such folder")) == set()
    # ...and a program the test starts has the run's: the variable, and so Python's own answer there
    said = subprocess.run([sys.executable, "-c", "import os, tempfile; print(os.environ.get('TMPDIR')); print(tempfile.gettempdir())"],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    if conftest.RUN_TEMP == conftest.TESTS_TEMP:
        assert said == [conftest.RUN_TEMP_NAME, conftest.RUN_TEMP_NAME], said
    # what is within a place: the place, and what is under it, never a folder that only starts with its name
    for inside in (own_temp, os.path.join(own_temp, "a", "b")):
        assert conftest._within(inside, own_temp)
    for outside in (own_temp + "x", os.path.dirname(own_temp), str(tmp_path)):
        assert not conftest._within(outside, own_temp)
    # pytest keeps its last three runs' folders, every test's (the settings docs/testing.md names)
    import tomllib
    with open(os.path.join(conftest.ROOT, "pyproject.toml"), "rb") as f:
        settings = tomllib.load(f)["tool"]["pytest"]["ini_options"]
    assert (settings["tmp_path_retention_count"], settings["tmp_path_retention_policy"]) == (3, "all")
    with open(os.path.join(conftest.ROOT, "scripts", "test-tier1.sh"), encoding="utf-8") as f:
        tier1 = f.read()
    # the tier 1 command names the place too, and gives its container the one folder of the checkout it may write
    assert 'TESTS_TEMP="$HERE/temp/tests"\nmkdir -p "$TESTS_TEMP"\n' in tier1 and "-e TMPDIR=/src/temp/tests \\\n" in tier1
    assert '-v "$HERE:/src:ro" -v "$TESTS_TEMP:/src/temp/tests" ' in tier1


INNER_TEMP = '''import os
import subprocess
import sys
import tempfile
import conftest


def test_makes_its_temp_files_in_its_own_place(tmp_path):
    os.mkdir(os.path.join(tempfile.mkdtemp(prefix="appkata-trust-"), "repo"))
    with tempfile.NamedTemporaryFile(dir=str(tmp_path)):                 # in its home, which is in the run's place too
        pass


def test_a_program_it_starts_has_the_runs_temp_place():
    said = subprocess.run([sys.executable, "-c", "import os, tempfile; print(os.environ['TMPDIR']); print(tempfile.gettempdir())"],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    assert said == [conftest.RUN_TEMP_NAME, conftest.RUN_TEMP_NAME] and conftest.RUN_TEMP == conftest.TESTS_TEMP, said
    assert os.path.realpath(conftest.RUN_TEMP_NAME) == os.path.realpath(conftest.RUN_TEMP)
    if os.name == "nt":
        assert os.environ["TEMP"] == os.environ["TMP"] == conftest.RUN_TEMP_NAME == conftest.RUN_TEMP


def test_another_program_writes_in_the_systems_temp_place():
    for name in ("appkata-trust-abc", "pytest-of-someone", "trust-notes"):
        os.mkdir(os.path.join(conftest.SYSTEM_TEMP, name))


def test_says_that_it_needs_the_systems_temp_place():
    with conftest.outside_on_purpose():
        os.rmdir(tempfile.mkdtemp(prefix="short-", dir=conftest.SYSTEM_TEMP))
    assert conftest._on_purpose == []


def test_sets_the_temp_place_back():
    tempfile.tempdir = conftest.SYSTEM_TEMP
    os.mkdir(os.path.join(tempfile.mkdtemp(prefix="appkata-trust-"), "repo"))


def test_names_the_systems_temp_place():
    with tempfile.NamedTemporaryFile(prefix="named-", dir=conftest.SYSTEM_TEMP):
        pass


def test_a_program_it_starts_leaves_a_checks_folder():
    subprocess.run([sys.executable, "-c", "import tempfile; tempfile.mkdtemp(prefix='appkata-trust-')"], check=True)


def test_has_the_systems_temp_place():
    up = os.path.dirname
    assert conftest.RUN_TEMP == conftest.SYSTEM_TEMP == up(up(up(tempfile.gettempdir()))) != conftest.TESTS_TEMP     # (pytest's own folders are there too)
    assert conftest.RUN_TEMP_NAME == conftest.RUN_TEMP                       # by its own name, as it was started with
'''
OUTSIDE_HEADING = " failed: temp files made outside the run's temp place, "
TEMP_HEADING = " failed: folders of Add trust's Check left in the run's temp place during the run"
KEPT = ("test_makes_its_temp_files_in_its_own_place", "test_a_program_it_starts_has_the_runs_temp_place",
        "test_another_program_writes_in_the_systems_temp_place", "test_says_that_it_needs_the_systems_temp_place")


def test_a_run_whose_temp_files_land_outside_its_checkouts_temp_place_fails_and_one_that_kept_to_it_passes(tmp_path):
    system, checkout = tmp_path / "temp", tmp_path / "checkout"
    place = checkout / "temp" / "tests"
    # a run that kept to its place: its tests' temp files, pytest's own folders, and what a program it starts is given
    rc, out, _ = _run(tmp_path, *KEPT, inner=INNER_TEMP, checkout=checkout)
    assert rc == 0 and "4 passed" in out and OUTSIDE_HEADING not in out and TEMP_HEADING not in out and "temp place:" not in out, out
    assert sorted(os.listdir(system)) == ["appkata-trust-abc", "pytest-of-someone", "trust-notes"]      # nothing of the run's is in the system's
    (pytests,) = os.listdir(place)                                # pytest's own folder, and nothing else: no program left anything
    assert pytests.startswith("pytest-of-") and os.listdir(place / pytests) and not (tmp_path / "inner-tmp").exists()
    # ...and what stands in the system's place is none of the run's, a Check's folder there too: another checkout's run
    # no longer fails this one
    # a run whose tempfile lands outside: no test fails, the run does, and names each file with its test
    rc, out, _ = _run(tmp_path, "test_makes_its_temp_files_in_its_own_place", "test_sets_the_temp_place_back", "test_names_the_systems_temp_place",
                      inner=INNER_TEMP, checkout=checkout)
    (leaked,) = [name for name in os.listdir(system) if name.startswith("appkata-trust-") and name != "appkata-trust-abc"]
    assert rc == 1 and "3 passed" in out, out
    assert "2" + OUTSIDE_HEADING + str(place) in out, out
    assert f"{system / leaked}  (test_inner.py::test_sets_the_temp_place_back)" in out, out
    assert f"{system / 'named-'}" in out and "(test_inner.py::test_names_the_systems_temp_place)" in out, out
    assert "short-" not in out and "appkata-trust-abc" not in out and TEMP_HEADING not in out, out
    # a program a test starts has the run's place and not the test's own: a Check's folder it leaves there fails the run
    rc, out, _ = _run(tmp_path, "test_makes_its_temp_files_in_its_own_place", "test_a_program_it_starts_leaves_a_checks_folder",
                      inner=INNER_TEMP, checkout=checkout)
    (left,) = [name for name in os.listdir(place) if name.startswith("appkata-trust-")]
    assert rc == 1 and "2 passed" in out, out
    assert "1" + TEMP_HEADING in out and "another process" in out and str(place / left) in out and OUTSIDE_HEADING not in out, out
    # ...and what was there before a run is none of its
    rc, out, _ = _run(tmp_path, "test_makes_its_temp_files_in_its_own_place", inner=INNER_TEMP, checkout=checkout)
    assert rc == 0 and "1 passed" in out and TEMP_HEADING not in out, out
    # pytest keeps the last three runs' folders: this was the fourth
    assert sorted(name for name in os.listdir(place / pytests) if name[7:].isdigit()) == ["pytest-1", "pytest-2", "pytest-3"], os.listdir(place / pytests)


INNER_GIT = '''import subprocess


def test_its_folder_is_in_no_repository(tmp_path):
    r = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    assert r.returncode != 0 and "not a git repository" in r.stderr, r.stdout + r.stderr
'''


def test_a_tests_folder_is_in_no_repository_where_the_run_is_told_a_place_inside_one(tmp_path):
    # #1096's review, P4-21: the ceiling git was given was the run's own temp place alone, so a run told
    # `--basetemp` inside a repository had every test's folder in that repository, and a test that amends "in no
    # repository" amended the checkout's last commit. Here the place pytest is told is inside a repository of the
    # test's own.
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    rc, out, _ = _run(tmp_path, inner=INNER_GIT)
    assert rc == 0 and "1 passed" in out, out
    assert (tmp_path / "inner-tmp").is_dir() and (tmp_path / ".git").is_dir()      # (the place was inside the repository)


def test_a_run_that_cant_write_its_checkout_keeps_the_systems_temp_place_and_says_so(tmp_path):
    checkout = tmp_path / "checkout"
    _run(tmp_path, "test_makes_its_temp_files_in_its_own_place", inner=INNER_TEMP, checkout=checkout)
    shutil.rmtree(checkout / "temp")

    def keeps_the_systems():
        rc, out, _ = _run(tmp_path, "test_makes_its_temp_files_in_its_own_place", "test_has_the_systems_temp_place", inner=INNER_TEMP, checkout=checkout)
        assert rc == 0 and "2 passed" in out and OUTSIDE_HEADING not in out, out
        place = checkout / "temp" / "tests"                      # nothing of the run's is in it: pytest's own folders are in the system's
        assert (not place.is_dir() or os.listdir(place) == []) and [name for name in os.listdir(tmp_path / "temp") if name.startswith("pytest-of-")]
        # ...and the run says which place it has, before its count, quiet as it is
        assert f"temp place: {tmp_path / 'temp'} (the system's: {place} can't be written by this run)\n" in out, out
    # a place that can't be made: a file stands where its folder would
    (checkout / "temp").write_text("")
    keeps_the_systems()
    (checkout / "temp").unlink()
    # ...and one that is there and can't be written, as a container sees a checkout mounted read-only (a mode
    # stands in for the mount, where a mode stops this user)
    (checkout / "temp" / "tests").mkdir(parents=True)
    os.chmod(checkout / "temp" / "tests", 0o555)
    try:
        if not os.access(checkout / "temp" / "tests", os.W_OK):
            keeps_the_systems()
    finally:
        os.chmod(checkout / "temp" / "tests", 0o755)


# ---- the tests whose folders hold sockets keep a short folder of the system's (conftest.SHORT_PATHS) ----
# Found as the run's temp place moved into the checkout: 156 cases of tests/test_sandbox.py failed with "AF_UNIX
# path too long", since a launcher names the bus filter's socket 42 bytes below its runtime folder and the tests
# make that folder in tmp_path. How it would have slipped past: the paths were 103 to 106 bytes of the 107 a
# socket's name may have, under `/tmp/pytest-of-<user>`, and nothing said so; any longer place breaks them. The
# class is "a test whose folders must be short, in a place that is long", so those tests are named
# (SHORT_PATHS) and given a short folder that goes when the test ends.
INNER_SHORT = '''import os
import socket
import tempfile
import conftest


def test_lays_a_session_out_in_its_folder(tmp_path, another_tmp_path):
    base = tmp_path.parent
    assert (tmp_path.name, str(base.parent), len(base.name)) == ("t", os.path.realpath(conftest.SHORT_PARENT), 8)
    assert conftest.SHORT_PARENT == os.path.join(conftest.SHORT_TEMP, "appkata")      # the runs' one folder there, by a fixed name
    if os.name != "nt":                                   # the system's own place, which this run was not started with
        assert conftest.SHORT_TEMP in ("/tmp", "/var/tmp") and not conftest._within(base, conftest.SYSTEM_TEMP)
    assert os.environ["HOME"] == str(tmp_path) and tempfile.gettempdir() == str(tmp_path) + ".temp"
    os.rmdir(tempfile.mkdtemp())                         # its own temp place is in the folder too: nothing of it counts as outside
    if hasattr(socket, "AF_UNIX"):                        # where a launcher names its bus filter's socket, as deep and as long
        at = tmp_path / "run" / "appkata" / ("bus-" + "0" * 16 + ".1234567")
        at.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(at))
    again = [another_tmp_path("again"), another_tmp_path("again")]
    assert [str(p) for p in again] == [str(base / "again0"), str(base / "again1")] and all(p.is_dir() for p in again)
    (tmp_path / "read-only").mkdir()
    (tmp_path / "read-only" / "file").write_text("x")
    os.chmod(tmp_path / "read-only", 0o500)              # what a test made read-only goes with the rest
    with open(os.environ["WHERE"], "w") as f:
        f.write(str(base))


def test_has_pytests_own_folder(tmp_path, another_tmp_path):
    assert conftest._within(tmp_path, conftest.RUN_TEMP) and conftest._within(another_tmp_path("again"), conftest.RUN_TEMP)
'''


def test_a_sandbox_tests_folder_is_a_short_one_of_the_systems_that_goes_when_the_test_ends(tmp_path, monkeypatch):
    checkout, where = tmp_path / "checkout", tmp_path / "where"
    monkeypatch.setenv("WHERE", str(where))
    # The inner run is started with a temp place named for it, as scripts/test-tier1.sh names the run's own in its
    # container (#1057's CI run on 92b24c4: three tests of tests/test_sandbox.py had their folder there, in none
    # of the system's places): a folder of this test's, long and in no system place. The short folder is in the
    # system's own place all the same, by its path. On Windows a temp place has no path of its own, and the one
    # the run is started with is the system's: a folder as short as a real one, said so, and removed here.
    started, systems = str(tmp_path / "temp"), os.path.realpath(conftest.SHORT_TEMP)
    if os.name == "nt":
        with conftest.outside_on_purpose():
            started = systems = os.path.realpath(tempfile.mkdtemp(prefix="ak-system-", dir=conftest.SHORT_TEMP))
    try:
        rc, out, _ = _run(tmp_path, "test_lays_a_session_out_in_its_folder", inner=INNER_SHORT, checkout=checkout, name="test_sandbox_inner.py", system=started)
        assert rc == 0 and "1 passed" in out and OUTSIDE_HEADING not in out, out
        base = where.read_text()
        # in the runs' one folder of the system's place, which stays when the test's own folder goes: other runs' are in it
        assert os.path.dirname(base) == os.path.join(systems, "appkata") and not os.path.lexists(base) and os.path.isdir(os.path.dirname(base))
        # nothing of the run is in the place it was started with: pytest's own folders are in the checkout
        assert os.listdir(started) == ([] if os.name != "nt" else ["appkata"]) and (os.name != "nt" or os.listdir(os.path.dirname(base)) == [])
    finally:
        if os.name == "nt":
            shutil.rmtree(started, ignore_errors=True)
    # which place is the system's own: the first of its paths this run can write, whatever names a temp place for
    # the run, and one the sandbox reads as the system's; where none will do, the place the run was started with
    there, file = tmp_path / "there", tmp_path / "a-file"
    there.mkdir()
    file.write_text("")
    if os.name != "nt":
        from appkata_core import sandbox
        assert conftest.systems_own_temp((str(tmp_path / "none"), str(file), str(there), "/tmp")) == str(there)
        assert conftest.SHORT_TEMP == conftest.systems_own_temp() and conftest.SHORT_TEMP in ("/tmp", "/var/tmp")
        assert {"/tmp", "/var/tmp"} <= set(sandbox.SYSTEM_PLACES)
    assert conftest.systems_own_temp((str(tmp_path / "none"), str(file))) == conftest.SYSTEM_TEMP
    assert os.name != "nt" or conftest.systems_own_temp((str(there),)) == conftest.SYSTEM_TEMP
    # ...and any other test file's tests have pytest's own folders, in the run's place
    rc, out, _ = _run(tmp_path, "test_has_pytests_own_folder", inner=INNER_SHORT, checkout=checkout)
    assert rc == 0 and "1 passed" in out, out
    # which files: the sandbox's, by their names' start, and each file a launcher tier's command runs
    assert conftest.has_short_paths("test_sandbox") and conftest.has_short_paths("test_sandbox_run") and conftest.has_short_paths("tests.test_booted")
    assert not conftest.has_short_paths("test_trust") and not conftest.has_short_paths("test_own_home") and not conftest.has_short_paths("sandbox_helpers")
    named = set()
    for script in ("scripts/test-sandbox.sh", "scripts/sandbox/vm-launcher.sh", "scripts/sandbox/vm-desktop.sh"):
        with open(os.path.join(conftest.ROOT, script), encoding="utf-8") as f:
            named |= {name for line in f if not line.lstrip().startswith("#") for name in re.findall(r"tests/(test_\w+)\.py", line)}     # (a comment names a test too)
    assert len(named) >= 7 and {"test_sandbox_run", "test_platform_matrix", "test_booted", "test_channels"} <= named
    assert all(conftest.has_short_paths(name) for name in named), sorted(name for name in named if not conftest.has_short_paths(name))
    # and every test file whose tests name a runtime folder of their own is one of them
    for path in glob.glob(os.path.join(conftest.ROOT, "tests", "test_*.py")):
        with open(path, encoding="utf-8") as f:
            if "XDG_RUNTIME" + "_DIR" in f.read():                  # (written in two, so this file is none of them)
                assert conftest.has_short_paths(os.path.basename(path)[:-3]), path


# #1057's Windows VM run on d815afc: nine of a run's short folders were still in the account's temp place after it,
# each a test's `t\\appkata.db`. Windows removes no file a process has open, the fixture that made the database never
# closed it (tests/test_channels.py's, which closes it now), and the removal swallowed what it couldn't remove. How
# it slipped past, and the class: conftest._short_left's comment. Held by a run inside a run whose test leaves a file
# that can't be removed, as an open one can't be on Windows: the run fails and names the folder with its test.
INNER_LEFT = '''import os


def test_leaves_a_file_that_cant_be_removed(tmp_path):
    (tmp_path / "appkata.db").write_text("x")
    real = os.unlink

    def unlink(path, *args, **kwargs):                  # as Windows answers for a file a process has open
        if os.path.basename(os.fspath(path)) == "appkata.db":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process", os.fspath(path))
        return real(path, *args, **kwargs)
    os.unlink = unlink                                  # (for the rest of the run, as the open file is)
    with open(os.environ["WHERE"], "w") as f:
        f.write(str(tmp_path.parent))


def test_leaves_nothing(tmp_path):
    (tmp_path / "appkata.db").write_text("x")
    with open(os.environ["WHERE"], "w") as f:
        f.write(str(tmp_path.parent))
'''


@pytest.mark.skipif(os.name == "nt", reason="the stand-in for a file Windows won't remove is of how POSIX removes a folder")
def test_a_run_fails_naming_the_short_folders_it_couldnt_remove(tmp_path, monkeypatch):
    checkout, where = tmp_path / "checkout", tmp_path / "where"
    monkeypatch.setenv("WHERE", str(where))
    heading = f" failed: tests' short folders that couldn't be removed from {conftest.SHORT_PARENT}"
    rc, out, _ = _run(tmp_path, "test_leaves_nothing", inner=INNER_LEFT, checkout=checkout, name="test_sandbox_inner.py")
    assert rc == 0 and "1 passed" in out and heading not in out and not os.path.lexists(where.read_text()), out
    rc, out, _ = _run(tmp_path, "test_leaves_a_file_that_cant_be_removed", inner=INNER_LEFT, checkout=checkout, name="test_sandbox_inner.py")
    base = where.read_text()
    try:
        assert rc == 1 and "1 passed" in out, out               # no test fails: the run does
        assert "1" + heading in out and f"{base}  (test_sandbox_inner.py::test_leaves_a_file_that_cant_be_removed)" in out, out
        assert os.path.dirname(base) == conftest.SHORT_PARENT and os.path.exists(os.path.join(base, "t", "appkata.db"))
    finally:
        conftest._remove(base)                                  # (this run's own to remove, by its path)
    assert not os.path.lexists(base)


# The owner's decision of Dec 30 (the walk thru's item 1): what a run keeps in the system's own temp place was an
# entry of that place for each thing, `/tmp/ak-<8 characters>` for a test's folder and `/tmp/akr-<8 characters>`
# for the run's link, so no list of the folders a session may work in could name the tests' share of `/tmp`. Both
# are under one folder with a fixed name now. Held by the folder: where it is, that it is made where it is missing,
# as open as the system's place, that one standing there is taken as it is, and that both kinds of thing go in it;
# the run inside a run above holds that a test's folder goes and the folder stays.
def test_what_a_run_keeps_in_the_systems_temp_place_is_under_one_folder_made_if_missing(tmp_path, monkeypatch):
    assert conftest.SHORT_PARENT == os.path.join(conftest.SHORT_TEMP, "appkata")
    assert os.name == "nt" or conftest.SHORT_PARENT in ("/tmp/appkata", "/var/tmp/appkata")
    assert conftest.short_parent() == conftest.SHORT_PARENT
    assert conftest.RUN_TEMP != conftest.TESTS_TEMP or os.path.isdir(conftest.SHORT_PARENT)      # this run's, made for its link
    parent = tmp_path / "system-temp" / "appkata"
    parent.parent.mkdir()
    mode = lambda path: oct(os.stat(path).st_mode & 0o7777)          # noqa: E731
    assert conftest.short_parent(parent) == str(parent) and parent.is_dir()
    if os.name != "nt":
        assert mode(parent) == "0o1777"                              # as /tmp is: any user's runs make theirs in it
        os.chmod(parent, 0o700)
    (parent / "another-runs").mkdir()
    assert conftest.short_parent(parent) == str(parent) and os.listdir(parent) == ["another-runs"]
    assert os.name == "nt" or mode(parent) == "0o700"                # one that stands there is taken as it is
    monkeypatch.setattr(conftest, "SHORT_PARENT", str(parent))
    if os.name != "nt":                                              # the run's link goes in it, by its name
        link = conftest.short_name(str(tmp_path))
        assert os.path.dirname(link) == str(parent) and re.fullmatch(r"run-[0-9a-f]{8}", os.path.basename(link)), link
        assert os.readlink(link) == str(tmp_path)
        os.unlink(link)
    # where it can't be made, nothing is, and the place keeps its own name
    (tmp_path / "a-file").write_text("")
    monkeypatch.setattr(conftest, "SHORT_PARENT", str(tmp_path / "a-file" / "appkata"))
    assert conftest.short_parent() == str(tmp_path / "a-file" / "appkata") and not os.path.lexists(conftest.SHORT_PARENT)
    assert conftest.short_name(str(tmp_path)) == str(tmp_path)


# #1057's review, P4-3: the folder's removal set the mode of whatever couldn't be removed and of the folder that
# held it, so a short folder that was gone, a link, or still written into left the system's temp place its
# owner's alone, where the run's user owns that place. Held on a stand-in for the system's place, with each case
# the review names, a link a test left inside, and what the handler is for: what a test made read-only still goes.
@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes, and links a user may make")
def test_removing_a_tests_short_folder_changes_no_mode_outside_it_and_none_through_a_link(tmp_path, monkeypatch):
    system, others = tmp_path / "system-temp", tmp_path / "somebody-elses"
    system.mkdir()
    os.chmod(system, 0o1777)                                         # as /tmp is
    others.mkdir()
    (others / "kept").write_text("x")
    os.chmod(others, 0o755)
    mode = lambda path: oct(os.stat(path).st_mode & 0o7777)          # noqa: E731
    unchanged = lambda: (mode(system), mode(others), os.listdir(others)) == ("0o1777", "0o755", ["kept"])      # noqa: E731
    # a folder that is gone already: nothing to do, and nothing of the place it was in is touched
    conftest._remove(system / "ak-gone")
    assert unchanged()
    # a folder that is a link (to somebody else's folder): it isn't followed, and what it names keeps its mode
    os.symlink(others, system / "ak-link")
    conftest._remove(system / "ak-link")
    assert unchanged() and os.path.islink(system / "ak-link")
    # a folder that can't be removed at the end (a program still writes into it, a mount): it stays, as it was
    base = system / "ak-busy"
    (base / "t").mkdir(parents=True)
    os.chmod(base, 0o750)
    real = os.rmdir
    monkeypatch.setattr(os, "rmdir", lambda path, *args, **kw: (_ for _ in ()).throw(OSError("busy")) if os.fspath(path) == str(base) else real(path, *args, **kw))
    conftest._remove(base)
    monkeypatch.undo()
    assert unchanged() and os.listdir(base) == [] and mode(base) == "0o750"
    # what the handler is for: a folder a test made read-only goes with what it holds, a pathlib path or a string,
    # and a link in it goes without the mode of what it names changing
    for base in (system / "ak-full", str(system / "ak-text")):
        made = os.path.join(base, "t", "read-only")
        os.makedirs(os.path.join(made, "deeper"))
        with open(os.path.join(made, "deeper", "file"), "w") as f:
            f.write("x")
        os.symlink(others, os.path.join(made, "a-link"))
        os.symlink(others / "kept", os.path.join(made, "deeper", "a-links-file"))
        os.chmod(os.path.join(made, "deeper"), 0o500)
        os.chmod(made, 0o500)
        conftest._remove(base)
        assert not os.path.lexists(base) and unchanged()
    assert sorted(os.listdir(system)) == ["ak-busy", "ak-link"]


# ---- the run's place has a short name (conftest.short_name; #1057's review, P4-4) ----
# Qt names a local server's socket in the temp place, and with the run's place in its checkout the tests of one
# AppKata finding another failed once the checkout's path was 75 bytes ("QLocalServer::listen: Name error"). How it
# slipped past, and the class: conftest's comment. Held by a run in a checkout whose path is longer than any
# socket's name, which names a socket where Qt names AppKata's and finds it in the checkout; by what a name is
# where no link can be made; and, in tests/test_backend.py, by Qt's own listening in this run's place.
INNER_NAME = '''import os
import socket
import subprocess
import sys
import tempfile
import conftest


def test_names_a_socket_in_the_temp_place():
    named, name = os.environ[conftest.TEMP_NAMES[0]], "appkata-" + "0" * 12        # as Qt names AppKata's (single.server_name)
    assert named == conftest.RUN_TEMP_NAME and conftest.RUN_TEMP == conftest.TESTS_TEMP and (os.name == "nt" or len(conftest.RUN_TEMP) > 150)
    said = subprocess.run([sys.executable, "-c", "import os, sys, tempfile; print(os.environ[sys.argv[1]]); print(tempfile.gettempdir())", conftest.TEMP_NAMES[0]],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    assert said == [named, named], said                    # a program the test starts has the name, and Python takes it as it is
    if os.name != "nt":
        at = os.path.join(named, name)
        assert len(os.fsencode(at)) <= conftest.SOCKET_MAX and len(os.fsencode(named)) == len("/run-12345678") + len(conftest.SHORT_PARENT), at
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(at)
        assert os.path.exists(os.path.join(conftest.RUN_TEMP, name))       # in the checkout, by the place's own path
        os.unlink(at)
        try:
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtNetwork import QLocalServer
        except ImportError:                                  # (a Python without Qt: the sandbox tiers', a run inside tier 1's)
            pass
        else:
            app, server = QCoreApplication.instance() or QCoreApplication([]), QLocalServer()
            assert server.listen(name), server.errorString()
            assert server.fullServerName() == at and os.path.exists(os.path.join(conftest.RUN_TEMP, name))
            server.close()
    with tempfile.NamedTemporaryFile() as f:                 # the test's own temp place, and pytest's folders, are the checkout's own paths
        assert conftest._within(f.name, conftest.RUN_TEMP) and f.name.startswith(conftest.RUN_TEMP)
    with open(os.environ["WHERE"], "w") as f:
        f.write(named)
'''


def test_the_runs_temp_place_has_a_name_short_enough_for_a_socket_whatever_its_checkouts_path(tmp_path, monkeypatch):
    # (on Windows, where no socket is named by a path, a path that long is past what a file's may be: the checkout is short)
    checkout, where = tmp_path / ("a-checkout-" + "c" * (0 if os.name == "nt" else 150)) / "checkout", tmp_path / "where"
    monkeypatch.setenv("WHERE", str(where))
    rc, out, _ = _run(tmp_path, inner=INNER_NAME, checkout=checkout)
    assert rc == 0 and "1 passed" in out and OUTSIDE_HEADING not in out, out
    named, place = where.read_text(), str(checkout / "temp" / "tests")
    (pytests,) = os.listdir(place)                               # pytest's own folders, and no socket left
    assert pytests.startswith("pytest-of-")
    if os.name == "nt":
        assert named == place
        return
    # the name was the run's alone, in the runs' folder of the system's own temp place, and went with the run
    assert os.path.dirname(named) == conftest.SHORT_PARENT and re.fullmatch(r"run-[0-9a-f]{8}", os.path.basename(named)) and not os.path.lexists(named)
    # a name: a link in the folder asked for, another where one is taken, and the place itself where none can be made
    short = tmp_path / "short"
    short.mkdir()
    names = iter(["11111111", "11111111", "22222222", "33333333"])
    monkeypatch.setattr(conftest.secrets, "token_hex", lambda n: next(names))
    first, second = conftest.short_name(place, short), conftest.short_name(place, short)
    assert (first, second) == (str(short / "run-11111111"), str(short / "run-22222222")) and os.readlink(first) == os.readlink(second) == place
    assert conftest.short_name(place, tmp_path / "no-such-folder") == place
    # ...and it goes when the run's process ends, not when a process a test forked does
    conftest._unlink(first, os.getpid() + 1)
    assert os.path.islink(first)
    conftest._unlink(first, os.getpid())
    conftest._unlink(first, os.getpid())                         # (gone already: nothing to do)
    assert not os.path.lexists(first) and os.path.isdir(place)   # the link, never the place
    conftest._unlink(second, os.getpid())


# ---- a gpg home's sockets (conftest.gpg_home_too_long; #1057's CI run on 92b24c4) ----
# Found in CI's tier 1: 54 tests failed with gpg's "exit status 2" once the run's place was the checkout's, since
# the container's user had no runtime folder and gpg then keeps a home's sockets in the home. How it slipped
# past, and the class: conftest's comment. Held three ways: what counts as too long, with gpg's answer stood in
# for; a run on a system that keeps the sockets in the home, which fails by the home's name; and gpg itself in a
# home longer than any socket's name, which works wherever a tier runs.
def _home_of(folder, size, name=""):
    """A gpg home in `folder` whose path is `size` bytes, its last part starting with `name`."""
    return os.path.join(str(folder), name + "g" * (size - len(os.fsencode(str(folder))) - 1 - len(name)))


def test_a_gpg_home_is_too_long_only_where_its_sockets_are_kept_in_it_and_the_longest_has_no_name_left(tmp_path, monkeypatch):
    folder = "/a/place/of/tests"
    for kept_in_the_home in (True, False):
        monkeypatch.setattr(conftest, "_gpg_in_homes", [kept_in_the_home])
        # a home a test hands over: its agent's longest socket; AppKata's own, in which no agent starts: the agent's own
        for name, socket, fits in (("", "S.gpg-agent.browser", 86), (conftest.OWN_GPG_HOMES, "S.gpg-agent", 94)):
            assert conftest.gpg_home_too_long(_home_of(folder, fits, name)) == conftest.gpg_home_too_long(_home_of(folder, fits, name) + "/") == ""
            home = _home_of(folder, fits + 1, name)
            why = conftest.gpg_home_too_long(home)
            if not kept_in_the_home:
                assert why == "" and conftest.gpg_home_too_long(_home_of(folder, 400, name)) == ""
                continue
            assert why.startswith(f"gpg home too long: {home}/{socket} is 107 bytes, and gpg takes a socket's name of 106 at most. "), why
            assert "its user has no runtime folder (/run/user/<uid>)" in why and "scripts/lib-tier1.sh" in why
    # the system is asked once, at the first home that long, and by gpg's own word of where it keeps that home's sockets
    asked = []
    monkeypatch.setattr(conftest, "_gpg_in_homes", [])
    monkeypatch.setattr(conftest, "gpg_keeps_sockets_in", lambda home: asked.append(home) or True)
    short, long = _home_of(folder, 86), _home_of(folder, 120)
    assert conftest.gpg_home_too_long(short) == "" and asked == []
    assert conftest.gpg_home_too_long(long) and conftest.gpg_home_too_long(long + "x") and asked == [long]
    monkeypatch.undo()
    if shutil.which("gpgconf") and os.name != "nt":
        runtime = [base for base in ("/run", "/var/run") if os.path.isdir(f"{base}/user/{os.getuid()}")]      # where gpg looks for one
        assert conftest.gpg_keeps_sockets_in(long) == (not runtime) and conftest._gpg_asked == [], runtime
    # tier 1's container, and a mutation run's, give their user the runtime folder: its own, and no one else's
    for name in ("test-tier1.sh", "test-mutate.sh"):
        with open(os.path.join(conftest.ROOT, "scripts", name), encoding="utf-8") as f:
            (run,) = [line for line in f if line.startswith("exec docker run ")]
        assert ' --user "$(id -u):$(id -g)" --tmpfs "/run/user/$(id -u):mode=700,uid=$(id -u),gid=$(id -g)" ' in run, run


INNER_GPG = '''import os
import subprocess
import sys
import conftest

conftest._gpg_in_homes[:] = [os.environ["KEPT_IN_THE_HOME"] == "1"]      # gpg's answer, stood in for: the system this run is on


def _start(home):
    return subprocess.run([sys.executable, "-c", "print('started')"], env={**os.environ, "GNUPGHOME": str(home)}, capture_output=True, text=True).stdout


def test_hands_a_program_a_gpg_home_in_its_folder(tmp_path):
    assert _start(tmp_path / ("g" * 120)) == "started\\n"


def test_hands_one_over_where_the_error_is_caught(tmp_path):
    try:
        _start(tmp_path / ("h" * 120))
    except Exception:
        pass


def test_hands_a_program_a_short_gpg_home_and_appkata_its_own():
    assert _start("/tmp/a-short-home") == _start("/tmp/" + "g" * 81) == _start("/tmp/appkata-gpg-" + "g" * 77) == "started\\n"
'''
GPG_HEADING = " failed: gpg homes too long for their sockets, which this system keeps in the home"


def test_a_run_whose_gpg_homes_are_too_long_for_their_sockets_fails_by_their_names_where_the_system_keeps_them_in_the_home(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    # a system with a runtime folder, as every tier has: a home of any length is handed over
    monkeypatch.setenv("KEPT_IN_THE_HOME", "0")
    rc, out, _ = _run(tmp_path, inner=INNER_GPG, checkout=checkout)
    assert rc == 0 and "3 passed" in out and GPG_HEADING not in out and "gpg home too long" not in out, out
    # a system without one: the start is stopped, and says which home, how long, and what the system lacks
    monkeypatch.setenv("KEPT_IN_THE_HOME", "1")
    rc, out, _ = _run(tmp_path, inner=INNER_GPG, checkout=checkout)
    if os.name == "nt":                  # (not on Windows, where gpg names no socket by a home's path: no home is asked about)
        assert rc == 0 and "3 passed" in out and GPG_HEADING not in out, out
        return
    assert rc == 1 and "1 failed, 2 passed" in out, out
    (why,) = re.findall(r"^E +conftest\.GpgHomeTooLong: (gpg home too long: \S+/g{120}/S\.gpg-agent\.browser is \d+ bytes, and gpg takes a socket's name of 106 at most\. .*)$", out, re.M)
    assert "has no runtime folder" in why and str(checkout / "temp" / "tests") in why, why
    # ...and the run fails for a start whose error was caught too, by the home and its test; a short home, and
    # AppKata's own within its longer limit, are none of them
    assert "2" + GPG_HEADING in out and "(test_inner.py::test_hands_one_over_where_the_error_is_caught)" in out, out
    assert len(re.findall(r"^\S+/[gh]{120}  \(test_inner\.py::test_hands_\w+\)$", out, re.M)) == 2 and "a-short-home" not in out and "appkata-gpg-" not in out, out


@pytest.mark.skipif(not shutil.which("gpg"), reason="needs gpg")
def test_gpg_works_in_a_home_longer_than_a_sockets_name_wherever_a_tier_runs(tmp_path):
    home = _home_of(tmp_path, max(140, len(os.fsencode(str(tmp_path))) + 12))
    if os.environ.get("APPKATA_SKIPS") == "tier1":           # tier 1's container (scripts/test-tier1.sh): its user has a runtime folder
        assert not conftest.gpg_keeps_sockets_in(home), "tier 1's user has no runtime folder: gpg keeps a home's sockets in the home"
    if os.name != "nt" and conftest.gpg_keeps_sockets_in(home):      # a system without one: stopped by the home's name, not by gpg's "exit status 2"
        with pytest.raises(conftest.GpgHomeTooLong, match="gpg home too long: " + re.escape(home)):
            devtools.gpg_keygen(home, "Long <long@example.org>")
        assert [line.startswith(home + "  (") for line in conftest._gpg_long] == [True]
        del conftest._gpg_long[:]                            # (this test's own, asked for)
        return
    try:                                                     # a key is made, which starts the home's agent, and a run that starts none reads it
        fpr, pub = devtools.gpg_keygen(home, "Long <long@example.org>")
        listed = subprocess.run(["gpg", "--batch", "--quiet", "--no-autostart", "--with-colons", "--list-keys"], env={**os.environ, "GNUPGHOME": home},
                                capture_output=True, text=True, check=True).stdout
        assert f"fpr:::::::::{fpr}:" in listed and "BEGIN PGP PUBLIC KEY BLOCK" in pub
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": home}, capture_output=True)


# ---- the user tier 1's container runs as (scripts/lib-tier1.sh; #1057's review, P5-1) ----
# Found in CI's tier 1: the first test to run the real OpenSSH (test_trust's, of when ssh turns to the user's
# password program) failed at its first step. The container ran as a bare uid, and OpenSSH stops where the user
# database has no such user ("No user exists for uid 1001"). How it slipped past: the image has a user of its own
# at 1000, a developer's usual uid, so a local run of tier 1 had an entry, and CI's, at 1001, had none. The class
# is the one above: what a login gives every user AppKata has and the container's user lacked, first the runtime
# folder, now the entry. Held three ways: the file the setup writes, with docker stood in for, for a uid the image
# knows and one it doesn't; what the two runs' containers are given; and, in tier 1 itself, who the user is there
# and that OpenSSH starts.
#
# The owner's decision of Dec 30 (the walk thru's item 17): the user's group had no entry, since OpenSSH asks for
# none and nothing had failed for it, so the container's user was in a group with a number and no name. The same
# class once more, closed before something fails for it: the group database is the image's with one line for the
# container's gid, made, mounted and held the same three ways.
@pytest.mark.skipif(os.name == "nt", reason="tier 1 runs on Linux")
@pytest.mark.parametrize("known", [False, True], ids=["a uid the image has no user for", "a uid the image has a user for"])
def test_tier_1s_user_database_is_the_images_with_one_entry_for_the_user_its_container_runs_as(tmp_path, known):
    uid, gid, checkout = os.getuid(), os.getgid(), tmp_path / "checkout"
    others = [f"root:x:{uid + 1}:0:root:/root:/bin/bash", f"nobody:x:{uid + 2}:65534:nobody:/nonexistent:/usr/sbin/nologin"]
    # the image's: its own users, one of them with the name the run's user is given, and in one case one with its uid
    images = [others[0], f"tier1:x:{uid + 3}:{gid}::/home/tier1:/bin/sh", *([f"ubuntu:x:{uid}:{gid}:Ubuntu:/home/ubuntu:/bin/bash"] if known else []), others[1]]
    (tmp_path / "image").write_text("".join(line + "\n" for line in images))
    # ...and its groups: one with the name the run's group is given, and in one case one with its gid
    other_groups = [f"root:x:{gid + 1}:", f"nogroup:x:{gid + 2}:"]
    groups = [other_groups[0], f"tier1:x:{gid + 3}:someone", *([f"ubuntu:x:{gid}:"] if known else []), other_groups[1]]
    (tmp_path / "image-groups").write_text("".join(line + "\n" for line in groups))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "docker").write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$ASKED"\ncase $ANSWERS in fails) exit 1 ;; nothing) exit 0 ;; esac\n'
                                             'case "$*" in */etc/group) [ "$ANSWERS" != no-groups ] || exit 1; cat "$IMAGE-groups" ;; *) cat "$IMAGE" ;; esac\n')
    (tmp_path / "bin" / "docker").chmod(0o755)

    def setup(answers):
        env = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}", "ASKED": str(tmp_path / "asked"), "IMAGE": str(tmp_path / "image"),
               "ANSWERS": answers}
        return subprocess.run(["sh", "-c", 'set -eu; . "$1"; IMG=img; tier1_user "$2"; printf "%s %s" "$PASSWD" "$GROUP"', "sh",
                               os.path.join(conftest.ROOT, "scripts", "lib-tier1.sh"), str(checkout)], env=env, capture_output=True, text=True, timeout=60)
    # an image that can't be asked, or says nothing: the setup stops and says so, and no file is left for a run to take
    for answers in ("fails", "nothing", "no-groups"):                # (the last: its users are read, its groups can't be)
        ran = setup(answers)
        assert ran.returncode != 0 and ran.stdout == "", (answers, ran)
        assert f"tier1: img's /etc/{'group' if answers == 'no-groups' else 'passwd'} can't be read" in ran.stderr, (answers, ran)
        assert not checkout.exists() or os.listdir(checkout / "build") == []
    ran = setup("")
    assert (ran.returncode, ran.stdout, ran.stderr) == (0, f"{checkout / 'build' / 'tier1.passwd'} {checkout / 'build' / 'tier1.group'}", ""), ran
    users, its_groups = "run --rm img cat /etc/passwd", "run --rm img cat /etc/group"
    assert (tmp_path / "asked").read_text().splitlines() == [users, users, users, its_groups, users, its_groups]
    # the image's other users as they were, and one line for this uid and for the name: the run's own, last
    assert (checkout / "build" / "tier1.passwd").read_text().splitlines() == [*others, f"tier1:x:{uid}:{gid}::/tmp/home:/bin/sh"]
    # ...and its other groups as they were, and one line for this gid and for the name, which lists no member
    assert (checkout / "build" / "tier1.group").read_text().splitlines() == [*other_groups, f"tier1:x:{gid}:"]
    assert sorted(os.listdir(checkout / "build")) == ["tier1.group", "tier1.passwd"]


def test_tier_1s_container_and_a_mutation_runs_are_given_the_user_and_group_databases_and_tier_1s_user_is_in_them():
    for name in ("test-tier1.sh", "test-mutate.sh"):
        with open(os.path.join(conftest.ROOT, "scripts", name), encoding="utf-8") as f:
            text = f.read()
        (run,) = [line for line in text.splitlines() if line.startswith("exec docker run ")]
        # mounted over the container's own, read-only, and the entry's home (lib-tier1.sh's) is the HOME the run is given
        assert ' --user "$(id -u):$(id -g)" ' in run and ' -v "$PASSWD:/etc/passwd:ro" ' in run and " -e HOME=/tmp/home " in text[text.index(run):], run
        assert ' -v "$GROUP:/etc/group:ro" ' in run, run
        assert text.count('\ntier1_user "$HERE"\n') == 1 and text.index('\ntier1_setup "$HERE"\n') < text.index('\ntier1_user "$HERE"\n') < text.index(run)
    if os.environ.get("APPKATA_SKIPS") != "tier1":           # tier 1's container (scripts/test-tier1.sh): who its user is
        return
    import pwd
    me = pwd.getpwuid(os.getuid())                           # (a KeyError where the user has no entry)
    assert (me.pw_name, me.pw_gid, me.pw_gecos, me.pw_dir) == ("tier1", os.getgid(), "", "/tmp/home"), me
    assert [user.pw_name for user in pwd.getpwall() if user.pw_uid == os.getuid() or user.pw_name == "tier1"] == ["tier1"]
    import grp
    mine = grp.getgrgid(me.pw_gid)                           # (a KeyError where the group has no entry)
    assert (mine.gr_name, mine.gr_gid, mine.gr_mem) == ("tier1", os.getgid(), []), mine
    assert [group.gr_name for group in grp.getgrall() if group.gr_gid == os.getgid() or group.gr_name == "tier1"] == ["tier1"]
    assert subprocess.run(["id", "-gn"], capture_output=True, text=True, timeout=60).stdout.strip() == "tier1"
    ran = subprocess.run(["ssh", "-V"], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0 and "OpenSSH" in ran.stderr, ran      # it was "No user exists for uid 1001", and 255


# The walk thru's item 19 (the owner's decision of Dec 30): `single._user` said that a user with no entry "is how CI
# runs the tests", which stopped being true of tier 1 the day its container gave its user one (above), and a comment
# that says what was true is how the next reader gets it wrong. It says who such a user is now. The module is in a
# mutation baseline, which reads stale for the edit: accepted with the decision.
def test_the_note_on_a_user_with_no_entry_says_what_is_true_now_that_tier_1s_has_one():
    import written
    with open(written.path("src/appkata/single.py"), encoding="utf-8") as f:
        (user,) = [node for node in ast.parse(f.read()).body if isinstance(node, ast.FunctionDef) and node.name == "_user"]
    said = " ".join(ast.get_docstring(user).split())
    assert "which is how CI runs the tests" not in said
    assert ("a container run as a bare uid, with no entry and no USER or LOGNAME, which is how some containers and service accounts run "
            "AppKata (CI ran the tests so, until tier 1's container gave its user an entry: scripts/lib-tier1.sh)") in said
    with open(os.path.join(conftest.ROOT, "scripts", "lib-tier1.sh"), encoding="utf-8") as f:
        assert 'echo "tier1:x:$(id -u):$(id -g)::/tmp/home:/bin/sh"' in f.read()         # the entry the note speaks of


# ---- the real system, read before any test stands in for another (#1057's round 3; the owner's decision of Dec 30) ----
# How it slipped past, and the class: conftest.READS_THE_SYSTEM's comment. Held three ways: a reading of the source
# for every module that reads the system as it loads, each of which conftest loads; what each of them says in this
# run; and a run of one test that stands in for the system and is the first to name them.
READ_AT_LOAD = {("os", "name"), ("_os", "name"), ("sys", "platform"), ("_sys", "platform"), ("platform", "system"), ("sys", "getwindowsversion")}
TAKEN_AT_LOAD = {"OS", "IS_WINDOWS"}         # a module's own copy of the answer, taken from the module that read it


def _reads_the_system_as_it_loads(tree):
    """Whether a module's source reads the system as the module loads: outside every function's body (a
    function's decorators and its arguments' defaults run at load too), it names `os.name`, `sys.platform` or
    their like, or it takes platform's `OS` or windows' `IS_WINDOWS` for its own."""
    def at_load(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            parts = [*getattr(node, "decorator_list", []), *node.args.defaults, *(d for d in node.args.kw_defaults if d)]
            return any(at_load(part) for part in parts)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and (node.value.id, node.attr) in READ_AT_LOAD:
            return True
        if isinstance(node, ast.ImportFrom) and any(alias.name in TAKEN_AT_LOAD for alias in node.names):
            return True
        return any(at_load(child) for child in ast.iter_child_nodes(node))
    return at_load(tree)


def test_the_reading_finds_a_module_that_reads_the_system_as_it_loads_and_no_other():
    reads = {"import os\nIS_WINDOWS = os.name == 'nt'\n", "import sys\nif sys.platform == 'darwin':\n    X = 1\n", "from .platform import OS, arch\n",
             "from .windows import IS_WINDOWS\n", "import os\ndef f(windows=os.name == 'nt'):\n    pass\n", "import os\nclass C:\n    sep = ';' if os.name == 'nt' else ':'\n",
             "import platform\nSYSTEM = platform.system()\n"}
    asks = {"import os\ndef f():\n    return os.name == 'nt'\n", "def f():\n    from .platform import OS\n    return OS\n", "from .platform import arch, child_env\n",
            "import os\nSEP = os.sep\nf = lambda: os.name\n", "from . import platform\ndef f():\n    return platform.OS\n"}
    assert all(_reads_the_system_as_it_loads(ast.parse(text)) for text in reads)
    assert not any(_reads_the_system_as_it_loads(ast.parse(text)) for text in asks)


def test_every_module_that_reads_the_system_as_it_loads_is_loaded_under_the_real_one_as_the_suite_loads():
    found = set()
    for path in glob.glob(os.path.join(conftest.ROOT, "src", "appkata*", "*.py")):
        with open(path, encoding="utf-8") as f:
            if _reads_the_system_as_it_loads(ast.parse(f.read())):
                found.add((os.path.basename(os.path.dirname(path)), os.path.basename(path)[:-3]))
    assert len(glob.glob(os.path.join(conftest.ROOT, "src", "appkata*", "*.py"))) > 40
    assert {name for package, name in found if package == "appkata_core"} == set(conftest.READS_THE_SYSTEM), sorted(found)
    # ...and the window's one, which needs Qt and is loaded wherever PySide6 is present (the walk thru's item 5)
    assert {name for package, name in found if package == "appkata"} == set(conftest.READS_THE_SYSTEM_WITH_QT) == {"tour"}, sorted(found)
    # each is loaded, and says what this system is: none is left believing a test's stand-in
    real = "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else "linux"
    for name in conftest.READS_THE_SYSTEM:
        module = sys.modules["appkata_core." + name]
        assert getattr(module, "OS", real) == real and getattr(module, "IS_WINDOWS", os.name == "nt") == (os.name == "nt"), name
    assert sys.modules["appkata_core.platform"].OS == real and sys.modules["appkata_core.windows"].IS_WINDOWS == (os.name == "nt")


INNER_SYSTEM = '''import os
import sys


def test_stands_in_for_the_system_and_is_the_first_to_name_the_modules(monkeypatch):
    real = os.name == "nt"
    monkeypatch.setattr(os, "name", "posix" if real else "nt")
    from appkata_core import install, platform, windows
    assert windows.IS_WINDOWS == real and (platform.OS == "windows") == real and install.OS == platform.OS
'''


# The walk thru's item 5 (the owner's decision of Dec 30): `appkata.tour` was the one module of the class left out
# of conftest's list, since it needs Qt, and was loaded only by the tests of the tour as a run collected them. A run
# of other files whose first test to name it stood in for the system then had the other system's steps in it from
# there on. It is loaded with the rest wherever PySide6 is present. Held as the others are: what it says in this
# run, and a run of one test that stands in for the system and is the first to name it, with conftest and without.
INNER_TOUR = '''import os


def test_stands_in_for_the_system_and_is_the_first_to_name_the_tour(monkeypatch):
    real = os.name == "nt"
    monkeypatch.setattr(os, "name", "posix" if real else "nt")
    from appkata import tour
    assert any(name == "W01-close-app" for name, _, _ in tour.STEPS) == real      # the steps Windows alone has
    assert any(name == "A21-sandbox-dialog" for name, _, _ in tour.STEPS) != real    # ...and Linux's own
'''


def test_the_tour_is_loaded_under_the_real_system_as_the_suite_loads_wherever_qt_is(tmp_path):
    import importlib.util
    if importlib.util.find_spec("PySide6") is None:              # a Python without Qt (the sandbox tiers'): nothing to load
        assert "appkata.tour" not in sys.modules
        return
    tour = sys.modules["appkata.tour"]                           # loaded by conftest, whatever files this run selected
    assert any(name == "W01-close-app" for name, _, _ in tour.STEPS) == (os.name == "nt")
    import PySide6
    qt = [os.path.dirname(os.path.dirname(PySide6.__file__))]    # this run's PySide6, for the run inside it
    rc, out, _ = _run(tmp_path, inner=INNER_TOUR, also=qt)
    assert rc == 0 and "1 passed" in out, out
    # ...where pytest alone, with nothing loaded beforehand, has the tour read the stand-in (or fail to load under it)
    rc, out, _ = _run(tmp_path, inner=INNER_TOUR, plugin=False, also=qt)
    assert rc == 1 and "1 failed" in out, out


def test_a_test_that_stands_in_for_the_system_first_leaves_no_module_believing_it(tmp_path):
    rc, out, _ = _run(tmp_path, inner=INNER_SYSTEM)
    assert rc == 0 and "1 passed" in out, out
    # ...where pytest alone, with nothing loaded beforehand, has the modules read the stand-in (or fail to load under it)
    rc, out, _ = _run(tmp_path, inner=INNER_SYSTEM, plugin=False)
    assert rc == 1 and "1 failed" in out, out
