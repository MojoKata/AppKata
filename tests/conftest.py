"""The tests a tier may skip (the walk thru of 2026-10-30, item 2; docs/reviews/followups-skips.md).

A tier that sets APPKATA_SKIPS=<name> runs against tests/skips/<name>.txt, the tests it may skip and
why. A skip the list doesn't name is a failure, and so is a listed test that ran, so the list only
shrinks; each counts in the run's summary line, which is what the tiers read. A run by hand,
without APPKATA_SKIPS, checks nothing. A tier without a list yet fails on each skip, and each
failure gives the line the list would need.

How the class slipped past: a test that skips says why and the run still passes, and the tiers'
results were read as counts ("128 passed, 6 skipped"). In one run three VMs couldn't resolve names,
so the test that exists for their DNS skipped, and tier 1 skipped the ISO download test on every
run: its image has no curl.

And every test's own home (issue #718), below: `own_home` and the check of AppKata's files in the real one.
And the run's own temp place, in its checkout (the owner's decision of Dec 30), with every test's own folder in it
(#1057's review, P2-1): `take_tests_temp`, `own_temp`, and the checks of what the run made outside it and of Add
trust's Checks left in it. And a gpg home's sockets, which a run's place is too long for where the system keeps
them in the home (#1057's CI run on 92b24c4): `gpg_home_too_long`. And the run's place by a short name, for
the sockets programs name in the temp place (#1057's review, P4-4): `short_name`.
And the real system, read by every module that reads it as it loads, before a test stands in for another
(#1057's round 3; the owner's decision of Dec 30): READS_THE_SYSTEM, at the end."""

import atexit
import contextlib
import functools
import importlib
import importlib.util
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile

import pytest

import parts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIPS = os.path.join(ROOT, "tests", "skips")


@functools.lru_cache(maxsize=None)
def listed(name):
    """{test id: why it may skip} of a tier's list: a line per test, the reason after "  # "."""
    path = os.path.join(SKIPS, name + ".txt")
    out = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip() and not line.startswith("#"):
                    test, _, why = line.rstrip("\n").partition("  # ")
                    out[test.strip()] = why.strip()
    return out


def case_id(item):
    """A test's id from the repository's root, whichever folder a tier runs pytest from."""
    return os.path.relpath(str(item.path), ROOT).replace(os.sep, "/") + "::" + item.nodeid.partition("::")[2]


def allows(name, test):
    """Whether tier name's list names test: by its id, by its name without the [parameters] (every case
    of a parametrized test), or as <file>::* (every test of a file the tier skips whole, the Windows
    run's Linux-only ones)."""
    entries = listed(name)
    return test in entries or test.split("[")[0] in entries or test.split("::")[0] + "::*" in entries


def verdict(name, test, skipped, why, ran):
    """Why a test's report fails tier name's list, or None: a skip it doesn't list, a listed test that ran."""
    if skipped and not allows(name, test):
        return f"skipped, and tests/skips/{name}.txt doesn't list it:\n{test}  # {why}"
    if ran and allows(name, test):
        return f"tests/skips/{name}.txt lists it as a skip, and it ran: take it off the list"
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    name = os.environ.get("APPKATA_SKIPS")
    if not name or hasattr(report, "wasxfail"):
        return
    why = ""
    if report.skipped:
        why = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        why = " ".join(re.sub(r"^Skipped: ", "", why).split())
    failed = verdict(name, case_id(item), report.skipped, why, report.when == "call" and report.passed)
    if failed:
        report.outcome, report.longrepr = "failed", failed


collected = set()    # the case_id of every test collected, before -k or -m deselects any


def pytest_itemcollected(item):
    collected.add(case_id(item))


_modules = []        # (module, why, verdict) of each module skipped whole, which no test report carries


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    report = (yield).get_result()
    name = os.environ.get("APPKATA_SKIPS")
    if name and report.skipped and isinstance(collector, pytest.Module):
        module = os.path.relpath(str(collector.path), ROOT).replace(os.sep, "/")
        why = " ".join(re.sub(r"^Skipped: ", "", report.longrepr[2]).split())
        failed = verdict(name, module, True, why, False)
        if failed:
            _modules.append(failed)


# CI's parts of tier 1 (tests/parts.py): APPKATA_PART=k/n keeps part k of n of the tests collected,
# and APPKATA_DURATIONS=<file> writes what each test took, for the next split.
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    part = parts.env_part()
    if not part:
        return
    keep = parts.choose([(case_id(item), parts.unit(item)) for item in items], *part, *parts.load())
    config.hook.pytest_deselected(items=[item for item, ok in zip(items, keep) if not ok])
    items[:] = [item for item, ok in zip(items, keep) if ok]


_took = parts.Recorder()


def pytest_runtest_logreport(report):
    if os.environ.get("APPKATA_DURATIONS"):
        _took.add(report.nodeid, report.duration)      # tier 1 runs from the root: the nodeid is the case_id


def pytest_sessionfinish(session, exitstatus):
    _home_changed[:] = home_changes(_home_before, home_state())
    for base in _short_bases:                # (what a test's thread or program made again after its folder went)
        if os.path.lexists(base):
            _remove(base)
    _short_left[:] = [f"{base}  ({_short_bases[base]})" for base in _short_bases if os.path.lexists(base)]
    _temp_left[:] = sorted(checks_left() - _temp_before)
    if _modules or _home_changed or _temp_left or _temp_outside or _gpg_long or _short_left:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if out := os.environ.get("APPKATA_DURATIONS"):
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(json.dumps(_took.written(), indent=1) + "\n")


def pytest_terminal_summary(terminalreporter):
    if RUN_TEMP != TESTS_TEMP:               # (said here, which a quiet run shows too: the tiers' runs are quiet)
        terminalreporter.line(temp_place())
    if _modules:
        terminalreporter.section(f"{len(_modules)} failed: modules skipped whole, against tests/skips/", red=True)
        for line in _modules:
            terminalreporter.line(line)
    if _home_changed:
        terminalreporter.section(f"{len(_home_changed)} failed: AppKata's files in the real home changed during the run"
                                 " (a test wrote there, or another process did)", red=True)
        for line in _home_changed[:40]:
            terminalreporter.line(line)
    if _temp_outside:
        terminalreporter.section(f"{len(_temp_outside)} failed: temp files made outside the run's temp place, {RUN_TEMP}"
                                 " (a test set the temp place back, or named another)", red=True)
        for line in _temp_outside[:40]:
            terminalreporter.line(line)
    if _gpg_long:
        terminalreporter.section(f"{len(_gpg_long)} failed: gpg homes too long for their sockets, which this system keeps in the home"
                                 " (its user has no runtime folder, /run/user/<uid>)", red=True)
        for line in _gpg_long[:40]:
            terminalreporter.line(line)
    if _short_left:
        terminalreporter.section(f"{len(_short_left)} failed: tests' short folders that couldn't be removed from {SHORT_PARENT}"
                                 " (a file in one is still open, or a program a test started is still there)", red=True)
        for line in _short_left[:40]:
            terminalreporter.line(line)
    if _temp_left:
        terminalreporter.section(f"{len(_temp_left)} failed: folders of Add trust's Check left in the run's temp place during"
                                 " the run (a program a test started left them there, or another process did)", red=True)
        for line in _temp_left[:40]:
            terminalreporter.line(line)


def temp_place():
    return (f"temp place: {RUN_TEMP}" + ("" if RUN_TEMP == TESTS_TEMP else f" (the system's: {TESTS_TEMP} can't be written by this run)")
            + ("" if RUN_TEMP_NAME == RUN_TEMP else f", named {RUN_TEMP_NAME}"))


def pytest_report_header(config):
    return temp_place()


# ---- every test's own home (issue #718) ----
# A test ran with the run's HOME: in a container that is a throwaway, on a developer's machine their
# own. The test that builds the demo's Trusts cloned them into ~/.local/share/appkata/trusts on every
# local run, and a launcher, its command link and its menu entry turned up in ~/bin and
# ~/.local/share/applications, and nothing said so. Now each test's home is its own, and a run fails
# when AppKata's files in the real one changed while it ran, whoever wrote them: a fixture of a wider
# scope, a thread a test left running, a test that set HOME back. Or no test at all: the AppKata
# installed there updating an app, another checkout's tests. The check can't tell, so its heading
# says both. What other programs keep in ~/bin and the menu folder is theirs and doesn't count: a
# tool installed there while the tests ran failed a run in which every test passed.
REAL_HOME = os.path.expanduser("~")      # read as the suite loads, before any test has a home of its own
OWNED = ("bin/apps", ".local/share/appkata")     # AppKata's folders in a home: the apps, its data; all that is in them
# what names a home's places, and where a home has each
OWN = {"HOME": "", "XDG_DATA_HOME": ".local/share", "XDG_CONFIG_HOME": ".config", "XDG_CACHE_HOME": ".cache",
       "XDG_STATE_HOME": ".local/state", "APPKATA_DATA": ".local/share/appkata", "APPKATA_APPS": "bin/apps"}


@pytest.fixture(autouse=True)
def own_home(monkeypatch, tmp_path):
    """Every test's home is its tmp_path: HOME, the XDG folders and AppKata's own two variables
    (platform.data_dir, apps_dir) each name the place a home has for it, under tmp_path, so what the
    test, or a program it starts, writes to "~" lands in the folder pytest gives it. Nothing is made
    there until something writes. A test with a made-up user sets that user's HOME and deletes the
    rest (tests/test_sandbox_run.py's Env); a test that needs the real home says so, by setting
    HOME to conftest.REAL_HOME."""
    for var, place in OWN.items():
        monkeypatch.setenv(var, os.path.normpath(os.path.join(str(tmp_path), place)))


def _command_link(path):
    """Whether path is a link into an apps folder (install.py's command link, bin/<app> to
    bin/apps/<app>/...): this home's, or a test's own, which is <its home>/bin/apps too."""
    try:
        target = os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))
    except OSError:                          # not a link
        return False
    parts = target.split(os.sep)
    return ("bin", "apps") in zip(parts, parts[1:])


def _menu_entry(path):
    """Whether path has a name AppKata gives a menu entry: its own appkata.desktop (selfinstall.py),
    an app's appkata-<app>.desktop (install.py), appkata-links.desktop (desktop.py)."""
    name = os.path.basename(path)
    return name == "appkata.desktop" or (name.startswith("appkata-") and name.endswith(".desktop"))


# the folders of a home that AppKata shares with other programs, and which entries of each are its own
SHARED = {"bin": _command_link, ".local/share/applications": _menu_entry}


def home_state(home=REAL_HOME):
    """{path: (kind, size, modified)} of AppKata's files in a home: all that is in its own folders
    (OWNED), and in the folders it shares (SHARED) the command links and the menu entries, not the
    folders themselves or what else is there. A link is itself, not what it names."""
    paths = []
    for top in OWNED:
        root = os.path.normpath(os.path.join(home, top))
        paths += [root] + [os.path.join(d, n) for d, dirs, files in os.walk(root) for n in dirs + files]
    for top, appkatas in SHARED.items():
        folder = os.path.normpath(os.path.join(home, top))
        try:
            paths += [p for p in (os.path.join(folder, n) for n in os.listdir(folder)) if appkatas(p)]
        except OSError:                      # no such folder
            pass
    out = {}
    for path in paths:
        try:
            st = os.lstat(path)
        except OSError:                      # not there, or gone since it was listed
            continue
        out[path] = (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns)
    return out


def home_changes(before, after):
    """What differs between two states of a home, a line each: new, gone, changed."""
    kinds = (("new", after.keys() - before.keys()), ("gone", before.keys() - after.keys()),
             ("changed", {p for p in before.keys() & after.keys() if before[p] != after[p]}))
    return [f"{kind}: {path}" for kind, paths in kinds for path in sorted(paths)]


_home_before = home_state()
_home_changed = []   # the real home's changes over the run, which fail it (pytest_sessionfinish)


# ---- the run's own temp place, in its checkout (the owner's decision of Dec 30; the walk thru's item 20) ----
# A run's temp content was the system's: pytest's own folders (`/tmp/pytest-of-<user>`, 4.1 GB of them on one
# machine on 2026-12-30), what a test's code made with `tempfile`, and what the programs a test starts make. It
# counted against no project's disk budget, nothing of the project's cleaned it, and what one checkout's tests left
# there failed another's run. Now a run's temp place is its checkout's `temp/tests`, which git ignores: `TMPDIR`
# names it before pytest makes anything, so pytest's folders are there (`pytest-of-<user>/pytest-<n>`, the last
# three runs kept: pyproject.toml), Python's `tempfile` is there, and a program a test starts is given it.
# scripts/test-tier1.sh mounts the folder into its container, where the checkout is read-only otherwise.
#
# How it slipped past: a temp place is where nobody looks, and each of the three was given the system's by
# default. Round 2 (below) gave a test's `tempfile` a folder of its own and watched the system's for one kind of
# folder; pytest's own, and the programs', stayed where they were. The class is the home's (issue #718): what a
# run writes outside the place it was given. So the place is given once, here, for all three, and the run fails
# when `tempfile` made anything outside it.
# the temp place the run was started with, read as the suite loads, before the run is given its own: the system's,
# or the one its starter named (`TMPDIR`), as scripts/test-tier1.sh names the run's own in its container
SYSTEM_TEMP = tempfile.gettempdir()
TESTS_TEMP = os.path.join(ROOT, "temp", "tests")
# what names the temp place: Python reads the first of the three that is set, and a program on Windows reads the other two
TEMP_NAMES = ("TMPDIR", "TEMP", "TMP") if os.name == "nt" else ("TMPDIR",)
# The longest path of a Unix socket that every program takes: Qt's local server listens at 106 bytes and not at
# 107 ("QLocalServer::listen: Name error"), and gpg and its agent are the same (below); Linux itself takes 107.
SOCKET_MAX = 106


def systems_own_temp(candidates=("/tmp", "/var/tmp")):
    """The system's own temp place, by its path, whatever names one for this run: the first of `candidates` that
    is a folder this run can write, each of them one of the system's places to the sandbox (sandbox.SYSTEM_PLACES).
    Where none will do, and on Windows, where a user's temp place has no path of its own, the place the run was
    started with (SYSTEM_TEMP)."""
    if os.name != "nt":
        for place in candidates:
            if os.path.isdir(place) and os.access(place, os.W_OK | os.X_OK):
                return place
    return SYSTEM_TEMP


SHORT_TEMP = systems_own_temp()


# ---- what a run keeps in the system's own temp place is under one folder (the owner's decision of Dec 30) ----
# A run keeps two kinds of thing there, for their short paths: the link that names its place (short_name) and each
# SHORT_PATHS test's folder (short_base). They were entries of the system's place itself, `akr-<8 characters>` and
# `ak-<8 characters>` among everything else in `/tmp`, so nothing could name the tests' share of it: a list of the
# folders a session may work in (`.claude/settings.local.json`'s additionalDirectories) had to name `/tmp` whole or
# nothing, and looking at a leftover, or removing one, stopped an agent on a question. Now both are in one folder
# with a fixed name, `<the system's own temp place>/appkata`: the link `run-<8 characters>`, a test's folder
# `<8 characters>`. The folder is made where it is missing and never removed: other runs' entries are in it.
SHORT_PARENT = os.path.join(SHORT_TEMP, "appkata")


def short_parent(parent=None):
    """The one folder of the system's own temp place that holds what runs keep there (SHORT_PARENT), made if it
    is missing, with the system's own mode for such a place (any user's runs make theirs in it, and remove only
    their own), and never removed. One that is there is taken as it is."""
    parent = os.fspath(parent or SHORT_PARENT)
    try:
        os.mkdir(parent)
    except OSError:                          # there already, or it can't be made: whoever makes something in it says which
        return parent
    with contextlib.suppress(OSError):
        os.chmod(parent, 0o1777)
    return parent


# ---- the run's place has a short name (#1057's review, P4-4) ----
# Programs name sockets in the temp place: Qt names a local server's `<TMPDIR>/<name>`, and AppKata's own, by
# which a second start finds the first, is `appkata-<12 hex>` (single.server_name). With the run's place in its
# checkout that path was as long as the checkout's: past SOCKET_MAX once the checkout's path was 75 bytes, which
# a worktree under `.claude/worktrees/` soon is, and the tests of one AppKata finding another then failed with
# "QLocalServer::listen: Name error" and nothing that said why. How it slipped past: the
# checkouts the change was run in were shorter, and the limit was written down as one byte more than Qt takes.
# The class is SHORT_PATHS's once more, "a socket in a folder whose path is long", for a socket a program names
# in the temp place it is told. So the variable names the run's place by a link to it in the system's own temp
# place, `appkata/run-<8 characters>` (short_parent): what is made there is in the checkout as before, and its
# path is 25 bytes and a name, whatever the checkout's is. Qt, Python and the programs a test starts take the name
# as it is given; pytest reads the place behind it, so a test's tmp_path is the checkout's own path.
def short_name(place, short=None):
    """A short name for `place`: a link to it in the runs' folder of the system's own temp place (`short`,
    short_parent()), its name the run's alone and gone when this process ends. The place itself on Windows, where
    a local server's name is no path and a link is an administrator's to make, and where no link can be made."""
    if os.name == "nt":
        return place
    short = short or short_parent()
    for _ in range(100):
        link = os.path.join(short, "run-" + secrets.token_hex(4))
        try:
            os.symlink(place, link)
        except FileExistsError:              # (another run's)
            continue
        except OSError:
            break
        atexit.register(_unlink, link, os.getpid())
        return link
    return place


def _unlink(link, pid):
    if os.getpid() == pid and os.path.islink(link):      # (not as a process a test forked ends)
        os.unlink(link)


def take_tests_temp(place=TESTS_TEMP):
    """Make `place` the run's temp place, for this process and every program it starts, and return the place the
    run has with the name the variable gives it (short_name). Where the checkout can't be written the place is
    the system's, as before, by its own name: the sandbox tiers' containers see the checkout read-only and are
    removed with all they wrote when their run ends (scripts/test-sandbox.sh), and such a run says which place
    it has before its count (pytest_terminal_summary)."""
    try:
        os.makedirs(place, exist_ok=True)
    except OSError:
        return SYSTEM_TEMP, SYSTEM_TEMP
    if not os.access(place, os.W_OK | os.X_OK):
        return SYSTEM_TEMP, SYSTEM_TEMP
    named = short_name(place)
    for name in TEMP_NAMES:
        os.environ[name] = named
    tempfile.tempdir = None                  # (Python read the variable once, for SYSTEM_TEMP: it reads it again)
    # A test's folders are inside this checkout now, and git looks upward from a folder for its repository: a
    # folder of a test that is no repository would be this checkout's to every git run in it. git is told to
    # look no higher than the run's place, where it found none above the system's.
    git_looks_no_higher_than(place)
    return place, named


def git_looks_no_higher_than(place):
    """Every git a test starts looks for its repository no higher than `place` (`GIT_CEILING_DIRECTORIES`, by its
    real path, which is what git compares), beside the places it was told before."""
    os.environ["GIT_CEILING_DIRECTORIES"] = os.pathsep.join([os.path.realpath(place), *filter(None, [os.environ.get("GIT_CEILING_DIRECTORIES")])])


RUN_TEMP, RUN_TEMP_NAME = take_tests_temp()
CHECKS = "appkata-trust-"                # what sync._preview_trust names the folder of a Check


def pytest_configure(config):
    if config.option.basetemp:               # (a run told where pytest's own folders go has that place too)
        _places.append(os.path.abspath(config.option.basetemp))
        # ...and that place may be inside a repository, this checkout's or another: a test's folder there is below a
        # ceiling too, whatever the run's options (#1096's review, P4-21: a test's `git commit --amend` in a folder
        # it took to be in no repository ran in the checkout the run's `--basetemp` was in)
        git_looks_no_higher_than(config.option.basetemp)


def _within(path, folder):
    path, folder = (os.path.normcase(os.path.realpath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


_places = [RUN_TEMP]
_temp_outside = []   # what `tempfile` made outside the run's temp place, each with its test, which fails the run (pytest_sessionfinish)
_on_purpose = []     # (a test that needs a place outside it is inside outside_on_purpose)


def _watch_tempfile(event, args):
    """Python's own word of every temp file and folder `tempfile` makes (an audit event with its path), whoever
    asked for it: a test, AppKata's code, a library. One made outside the run's temp place is written down."""
    if event in ("tempfile.mkstemp", "tempfile.mkdtemp") and not _on_purpose:
        made = os.fsdecode(args[0])
        if not any(_within(made, place) for place in _places):
            _temp_outside.append(f"{made}  ({os.environ.get('PYTEST_CURRENT_TEST', 'outside any test').rpartition(' (')[0] or 'outside any test'})")


sys.addaudithook(_watch_tempfile)


@contextlib.contextmanager
def outside_on_purpose():
    """For the test that needs a temp folder outside the run's place and says so where it makes it: a folder of
    `/tmp` itself, where that is what is tested, or a path short enough for a socket's name."""
    _on_purpose.append(True)
    try:
        yield
    finally:
        _on_purpose.pop()


# ---- the tests whose folders hold sockets keep a short folder of the system's ----
# A Unix socket's path is 107 bytes at most, and the sandbox's tests lay a whole session out in tmp_path: a
# runtime folder, where the launcher names the bus filter's socket (`run/appkata/bus-<16 hex>.<pid>`), a session
# bus, an X server's and a compositor's. Under `/tmp/pytest-of-<user>/pytest-<n>/<test>` those paths were 103 to
# 106 bytes; under a checkout's `temp/tests` they are past the limit wherever the checkout is, the container's
# `/src` too, and 156 of tests/test_sandbox.py's cases failed with "AF_UNIX path too long". Those tests also ask
# the sandbox where a folder is, and `/tmp` is one of the system's places to it. So the tests of SHORT_PATHS keep
# a folder in the system's temp place, as before, but one that goes when the test ends, with all that is in it:
# nothing of a run is left there. Every other test's tmp_path is pytest's own, in the run's place.
#
# Which place (#1057's CI run on 92b24c4): the system's own, by its path (SHORT_TEMP), never the one the run was
# started with. scripts/test-tier1.sh starts its run with `TMPDIR` naming the run's place, so in tier 1's
# container a SHORT_PATHS test's folder was `/src/temp/tests/ak-<8 characters>`: short enough there, and in none
# of the system's places, which three tests of tests/test_sandbox.py ask the sandbox about (a folder below `/tmp`
# is handed over, R17.3.3). How it slipped past: the place was read from the variable (SYSTEM_TEMP), which names
# the system's on a developer's machine and whatever the starter chose anywhere else, and the 33 tests the change
# was run with in the container held none of the three. The class is "the system's place, taken from what the run
# was told": a run started inside another's (tests/test_own_home.py's), or from a shell that names a temp place
# of its own, had the same.
SHORT_PATHS = ("test_sandbox", "test_platform_matrix", "test_booted", "test_channels", "test_launcher_golden")   # a test file's name, or its start



_short_bases = {}    # each SHORT_PATHS test's folder of this run and its test, removed as its test ends and once more as the run does
# The folders of them that are still there when the run ends, each with its test, which fail the run
# (pytest_sessionfinish). #1057's Windows VM run on d815afc found nine in the account's temp place, each a test's
# `t\appkata.db`: Windows removes no file a process has open, the tests' fixture never closed its database, and
# the removal says nothing of what it can't remove. How it slipped past: Linux removes an open file, so no run
# there left one, and a removal that swallows its failure has nothing to show where it fails. The class is a
# cleanup that can fail silently: what it leaves is the run's failure now, by name.
_short_left = []


def has_short_paths(module_name):
    return module_name.rpartition(".")[2].startswith(SHORT_PATHS)


def _remove(folder):
    """Remove a test's folder with all that is in it: what a test made read-only too. What still can't go stays
    (a mount a test left; on Windows, a file a process still has open), and the run's end names it and fails
    (_short_left).

    A mode is changed only of what is inside `folder`, and never through a link. It was changed of whatever
    couldn't be removed and of the folder that held it, so when that was `folder` itself (gone already, a link, a
    folder a program still wrote into, a mount) the system's temp place was set to its owner's alone, and a link
    a test left had the mode of what it named changed (#1057's review, P4-3). How it slipped past: no tier's user
    owns `/tmp`, where the change fails and nothing shows. The class is a cleanup that reaches what it didn't
    make, so what it may touch is said by where it is, here."""
    folder = os.path.abspath(os.fspath(folder))
    if not os.path.lexists(folder):
        return

    def again(function, path, _):
        try:
            for inside in (os.path.dirname(os.fspath(path)), os.fspath(path)):
                if inside.startswith(folder + os.sep) and not os.path.islink(inside):
                    os.chmod(inside, 0o700)
            function(path)
        except OSError:
            pass
    shutil.rmtree(folder, onexc=again)


@pytest.fixture
def short_base(request):
    """The folder a SHORT_PATHS test's folders are in, `<the system's own temp place>/appkata/<8 characters>`
    (short_parent): its own, as pytest's `pytest-<n>` is a run's, and removed with all it holds when the test ends.
    None for any other test."""
    if not has_short_paths(request.module.__name__):
        yield None
        return
    with outside_on_purpose():
        base = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="", dir=short_parent())))
    _places.append(str(base))
    _short_bases[str(base)] = request.node.nodeid
    try:
        yield base
    finally:
        _places.remove(str(base))
        _remove(base)


@pytest.fixture
def tmp_path(tmp_path, short_base):
    """pytest's own tmp_path, in the run's temp place; for a SHORT_PATHS test, the folder `t` of its short_base."""
    if short_base is None:
        return tmp_path
    place = short_base / "t"
    place.mkdir(mode=0o700)
    return place


@pytest.fixture
def another_tmp_path(tmp_path, tmp_path_factory, short_base):
    """One more folder for the test, by a name, each call a new one: `tmp_path_factory.mktemp(name)`, and for a
    SHORT_PATHS test a folder beside its tmp_path, as short."""
    made = []

    def make(name):
        if short_base is None:
            return tmp_path_factory.mktemp(name)
        made.append(short_base / f"{name}{len(made)}")
        made[-1].mkdir(mode=0o700)
        return made[-1]
    return make


# ---- a gpg home's sockets (#1057's CI run on 92b24c4) ----
# gpg-agent names four sockets for a home, the longest `S.gpg-agent.browser`, and gpg and its agent take no socket
# name of 107 bytes or more: the agent doesn't start ("socket name '...' is too long"), and gpg says only that it
# can't connect to it, and exits 2. Where a user has a runtime folder (`/run/user/<uid>`: a desktop's login gives
# one to every user AppKata has) gpg keeps a home's sockets there, however long the home's path is. Where there
# is none it keeps them in the home, and then a home of 87 bytes or more can start no agent, and in one of 95 or
# more the runs that start none fail too (`--no-autostart`, AppKata's own: an import and a deletion exit 2 with
# "can't connect to the gpg-agent: File name too long"). Tier 1's container had none: its user is a number. So 54
# of its tests failed once the run's place was `/src/temp/tests`, 11 bytes more than `/tmp`: 49 of
# tests/test_trust.py that copy a key into a home made with `tempfile` (96 bytes there), 2 that build the demo,
# whose home is two folders below tmp_path (95), and 3 in which AppKata's own home, in the test's temp place
# (100 and 101), gave it no key.
#
# How it slipped past: the same homes were 85, 84 and 89 bytes under `/tmp/pytest-of-<user>`, the first two a
# byte or two within a limit nobody had measured, and every local run had a runtime folder. The class is
# SHORT_PATHS's, "a socket in a folder whose path is long", for sockets a program names by itself: in a home a
# test only hands over, and in the homes AppKata makes where `tempfile` says, which no fixture reaches (a short
# folder for the tests' homes would have left those 3 failing). So the answer is gpg's
# own: tier 1's container gives its user a runtime folder (scripts/lib-tier1.sh), as every system AppKata runs
# on does. And where a run has none (a login without a session, another container), a home too long fails where
# it is handed to a program, naming the home and what is missing, never as gpg's "exit status 2".
GPG_SOCKETS = {False: "S.gpg-agent.browser", True: "S.gpg-agent"}    # the longest name a home's programs use: an agent's, or (True) a run's that starts none
OWN_GPG_HOMES = "appkata-gpg-"           # AppKata's own homes (gitsig.py): it starts no agent in one, which tests/test_trust.py holds it to
_gpg_in_homes = []   # gpg's answer, once asked: whether this system keeps a home's sockets in the home
_gpg_asked = []      # (while gpg is asked: the question starts a program with the home, which isn't asked about in turn)
_gpg_long = []       # the gpg homes too long for their sockets, each with its test, which fail the run (pytest_sessionfinish)


class GpgHomeTooLong(Exception):
    pass


def gpg_keeps_sockets_in(home):
    """Whether gpg keeps the sockets of the home `home` in it, by gpg's own answer (`gpgconf --list-dirs
    socketdir`: the home itself, or a folder of the user's runtime folder). False where there is no gpg to ask."""
    if not shutil.which("gpgconf"):
        return False
    _gpg_asked.append(home)
    try:
        said = subprocess.run(["gpgconf", "--list-dirs", "socketdir"], env={**os.environ, "GNUPGHOME": home}, capture_output=True, text=True).stdout
    finally:
        _gpg_asked.pop()
    return os.path.normpath(said.strip() or os.curdir) == os.path.normpath(home)


def gpg_home_too_long(home):
    """Why the gpg home `home` is too long for its sockets on this system, or "": the longest socket gpg names in
    it has a name gpg won't take, and this system keeps a home's sockets in the home. The system is asked once, at
    the first home that long."""
    home = home.rstrip("/")
    socket = GPG_SOCKETS[os.path.basename(home).startswith(OWN_GPG_HOMES)]
    size = len(os.fsencode(home)) + 1 + len(socket)
    if size <= SOCKET_MAX:
        return ""
    if not _gpg_in_homes:
        _gpg_in_homes.append(gpg_keeps_sockets_in(home))
    if not _gpg_in_homes[0]:
        return ""
    return (f"gpg home too long: {home}/{socket} is {size} bytes, and gpg takes a socket's name of {SOCKET_MAX} at most. This system keeps"
            " a gpg home's sockets in the home: its user has no runtime folder (/run/user/<uid>), which a desktop's login gives"
            " and tier 1's container has (scripts/lib-tier1.sh). Run the tests where there is one, or from a shorter path.")


def _watch_gpg_homes(event, args):
    """Python's own word of every program this process starts (the audit event `subprocess.Popen`, with the
    program's environment), whoever starts it: a test, a helper, AppKata's code. A `GNUPGHOME` too long for its
    sockets stops the start, naming the home, and is written down, so a start whose error something caught fails
    the run too. Not on Windows, where gpg names no socket by a home's path."""
    if event != "subprocess.Popen" or os.name == "nt" or _gpg_asked:
        return
    home = (os.environ if args[3] is None else args[3]).get("GNUPGHOME")
    why = gpg_home_too_long(os.fsdecode(home)) if home and isinstance(home, (str, bytes)) else ""
    if why:
        _gpg_long.append(f"{os.fsdecode(home)}  ({os.environ.get('PYTEST_CURRENT_TEST', 'outside any test').rpartition(' (')[0] or 'outside any test'})")
        raise GpgHomeTooLong(why)


sys.addaudithook(_watch_gpg_homes)


# ---- every test's own temp place (#1057's review, P2-1) ----
# Add trust's Check clones into a folder it makes in the temp place, and a preview that can be added keeps that
# folder until it is added or dropped (sync.drop_preview). A test that reads a preview and adds no Trust is one
# more holder that drops nothing, and Python's temp place was the system's, for every test: 57,535
# `appkata-trust-*` folders stood in one machine's /tmp on 2026-12-30, and the 13 cases of one round's new tests
# added 14, two with a whole clone. Now each test's temp place is its own, beside its tmp_path, and goes when
# pytest clears that; and a run fails when the run's place gained such a folder while it ran, whoever made it: a
# fixture of a wider scope, a program a test started (which has the run's place, not the test's). Or another run
# in this checkout, which the check can't tell apart, so its heading says both.
@pytest.fixture(autouse=True)
def own_temp(monkeypatch, tmp_path):
    """Every test's temp place is a folder of its own, `<tmp_path>.temp`, in the run's (RUN_TEMP): what the test,
    or AppKata's code run in it, makes with `tempfile` lands there. Beside tmp_path, not in it, which is the
    test's home and its to lay out. Python's alone (`tempfile.tempdir`): a program the test starts has the run's
    place (`TMPDIR`), whose path stays short enough for the sockets Qt and others name there. A test that needs
    the system's says so where it makes its folder (outside_on_purpose)."""
    place = str(tmp_path) + ".temp"
    os.mkdir(place)
    monkeypatch.setattr(tempfile, "tempdir", place)
    return place


def checks_left(place=RUN_TEMP):
    """The folders of Add trust's Checks that a temp place holds."""
    try:
        return {os.path.join(place, name) for name in os.listdir(place) if name.startswith(CHECKS)}
    except OSError:                          # no such folder
        return set()


_temp_before = checks_left()
_temp_left = []      # the Checks' folders the run's temp place gained over the run, which fail it (pytest_sessionfinish)


# ---- the real system, read before any test stands in for another (#1057's round 3; the walk thru of Dec 30, item 29) ----
# A module that reads the system once, as it loads, keeps that answer for the life of the process:
# `appkata_core.platform` (`OS`, from `os.name` and `sys.platform`), `appkata_core.windows` (`IS_WINDOWS`), and
# every module that takes `OS` from platform as it loads itself (`from .platform import OS`). A test that stands
# in for the system (`os.name` as "nt", `platform.OS` as "windows") and is the first to name such a module loads
# it under the stand-in, and the module then says "Windows" on Linux to every test after it: #1057's gpg test did
# that to `windows` in a run that selected only some files, where no earlier test had loaded it. How it slipped
# past: a whole run loads every module while it collects the tests, so only a run of some files met it, and it was
# fixed in the one test (97da766). The class is "a module's one reading of the system, made under a test's
# stand-in", so each such module is loaded here, as the suite loads, under the real system, whatever files a run
# selects. tests/test_own_home.py holds the list to a reading of the source.
READS_THE_SYSTEM = ("platform", "windows", "applog", "catalog", "channels", "desktop", "foreign", "install", "sandbox", "selfinstall")
for _module in READS_THE_SYSTEM:
    importlib.import_module("appkata_core." + _module)
# ...and the window's own, wherever there is Qt (the owner's decision of Dec 30; the walk thru's item 5):
# `appkata.tour` reads `os.name` as it loads too, for the steps Windows alone has, and it needs PySide6, which the
# sandbox tiers' Python has none of. It was left to the tests of the tour, which load it at the top of their file,
# so a run of other files whose first test to name it stood in for the system had the other system's steps from
# then on: the same class, kept open for one module. Where PySide6 is present it is loaded here with the rest.
READS_THE_SYSTEM_WITH_QT = ("tour",)
if importlib.util.find_spec("PySide6") is not None:
    for _module in READS_THE_SYSTEM_WITH_QT:
        importlib.import_module("appkata." + _module)
