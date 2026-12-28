"""The tests each tier may skip (tests/conftest.py, tests/skips/; the walk thru of 2026-10-30, item 2):
the verdict on a test's report, that every tier runs against a list, and that each list names tests
that exist, each with its reason. docs/reviews/followups-skips.md has what the lists caught."""

import ast
import glob
import os
import re

import conftest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LISTS = sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(ROOT, "tests", "skips", "*.txt")))


def test_a_skip_the_list_doesnt_name_fails_and_so_does_a_listed_test_that_ran(monkeypatch, tmp_path):
    (tmp_path / "t.txt").write_text("# a tier\ntests/test_a.py::test_listed  # needs Windows\ntests/test_b.py  # no PySide6\n")
    # The list is patched for the verdicts alone, inside the test: the report of this test is judged
    # by conftest's hook after its body, against the real list, and a list read while SKIPS still
    # named tmp_path stayed in listed's cache, empty, for every test after it in the process
    # (tier 1 in parts: two listed Windows-only skips of the same part failed as unlisted).
    with monkeypatch.context() as m:
        m.setattr(conftest, "SKIPS", str(tmp_path))
        conftest.listed.cache_clear()
        try:
            assert conftest.verdict("t", "tests/test_a.py::test_listed", True, "needs Windows", False) is None
            assert conftest.verdict("t", "tests/test_a.py::test_other", False, "", True) is None
            assert conftest.verdict("t", "tests/test_b.py", True, "no PySide6", False) is None
            assert conftest.verdict("t", "tests/test_a.py::test_other", True, "no network", False) == \
                "skipped, and tests/skips/t.txt doesn't list it:\ntests/test_a.py::test_other  # no network"
            assert conftest.verdict("t", "tests/test_a.py::test_listed", False, "", True) == \
                "tests/skips/t.txt lists it as a skip, and it ran: take it off the list"
            assert conftest.verdict("none", "tests/test_a.py::test_listed", True, "x", False).startswith("skipped")
        finally:
            conftest.listed.cache_clear()
    conftest.listed.cache_clear()


def test_every_tier_runs_against_a_list():
    for script in ("scripts/test-tier1.sh", "scripts/test-sandbox.sh", "scripts/sandbox/vm-launcher.sh",
                   "scripts/sandbox/vm-desktop.sh", "scripts/test-windows-vm.sh"):
        text = open(os.path.join(ROOT, script), encoding="utf-8").read()
        assert text.count("pytest") and "APPKATA_SKIPS" in text, f"{script} runs pytest without APPKATA_SKIPS"
    assert {"tier1", "launcher-mint22.3", "launcher-lmde7", "launcher-vm-24.04", "launcher-vm-26.04", "windows"} <= set(LISTS)
    assert [n for n in LISTS if n.startswith("desktop-")], "the desktop VMs' lists"


def test_each_listed_test_exists_and_says_why_it_may_skip():
    for name in LISTS:
        conftest.listed.cache_clear()
        for test, why in conftest.listed(name).items():
            path, _, rest = test.partition("::")
            assert os.path.isfile(os.path.join(ROOT, path)), f"{name}: {test}: no such file"
            func = re.sub(r"\[.*\]$", "", rest.split("::")[-1]) if rest else ""
            if func and func != "*":
                assert re.search(rf"^\s*(async )?def {re.escape(func)}\(", open(os.path.join(ROOT, path), encoding="utf-8").read(), re.M), \
                    f"{name}: {test}: no such test"
            assert why, f"{name}: {test} says no reason"
    conftest.listed.cache_clear()


def test_each_listed_case_is_one_pytest_collects():
    # A case's id after the test's name, [...], is pytest's making: pytest 9.2.0 named a long string
    # parameter "script1", so the Windows list's entry for it no longer matched, and only the
    # Windows tier, which skips it, could tell (the 0.1.0 re-cut, 2026-11-08); the check above drops
    # the [...]. Every file pytest collected this run is held to it: a whole run, as tier 1's, all.
    have = conftest.collected
    assert "tests/test_skip_lists.py::test_each_listed_case_is_one_pytest_collects" in have
    files = {t.split("::")[0] for t in have}
    for name in LISTS:
        conftest.listed.cache_clear()
        for test in conftest.listed(name):
            if test.endswith("]") and test.split("::")[0] in files:
                assert test in have, f"tests/skips/{name}.txt: {test}: pytest collects no such case"
    conftest.listed.cache_clear()


# the test modules each tier's run takes: tier 1 and Windows take tests/ whole, the others what their
# scripts name (test_tiers_take_the_modules_listed holds the scripts to it)
LAUNCHER = ["test_sandbox_run.py", "test_sandbox_exposure.py", "test_sandbox_one_fact.py", "test_sandbox_user_shaped.py"]
TAKES = {"tier1": None, "windows": None, "launcher": LAUNCHER + ["test_platform_matrix.py"],
         "launcher-vm": LAUNCHER + ["test_booted.py"], "desktop": LAUNCHER + ["test_booted.py", "test_channels.py"]}
# tests that may skip in every tier, each with why; the rest of the class is a test that never runs
# (docs/reviews/followups-skips.md). The test fails on anything new, and on a listed test some tier runs.
NEVER_RUN = {
    "tests/test_sandbox_state.py::test_freeze_todays_state_when_asked":
        "a tool, not a check: docs/RELEASE_AGENT.md's 'Prepare a release' runs it with UPDATE_STATE",
}


def _takes(name):
    return next(v for k, v in sorted(TAKES.items(), key=lambda kv: -len(kv[0])) if name.startswith(k))


def test_tiers_take_the_modules_listed():
    for script, kind in (("scripts/test-sandbox.sh", "launcher"), ("scripts/sandbox/vm-launcher.sh", "launcher-vm"),
                         ("scripts/sandbox/vm-desktop.sh", "desktop")):
        lines = open(os.path.join(ROOT, script), encoding="utf-8").read().splitlines()
        at = next(i for i, line in enumerate(lines) if "APPKATA_SKIPS" in line and not line.lstrip().startswith("#"))
        run = [lines[at]]
        while run[-1].rstrip().endswith("\\"):           # the command, to its last continued line
            run.append(lines[at + len(run)])
        run = "\n".join(run)
        assert sorted(set(re.findall(r"tests/(test_\w+\.py)", run))) == sorted(TAKES[kind]), script


def test_every_test_some_tier_skips_another_runs():
    never = set()
    for test in conftest_listed_all():
        file = test.split("::")[0].split("/")[-1]
        runs = [n for n in LISTS if (_takes(n) is None or file in _takes(n)) and not conftest.allows(n, test)]
        if not runs:
            never.add(test)
    conftest.listed.cache_clear()
    assert sorted(never - set(NEVER_RUN)) == [], "skipped by every tier that takes them"
    assert sorted(set(NEVER_RUN) - never) == [], "listed as never run, but a tier runs them"


def conftest_listed_all():
    conftest.listed.cache_clear()
    return sorted({t for n in LISTS for t in conftest.listed(n)})


def test_a_listed_name_covers_each_case_of_a_parametrized_test(monkeypatch):
    """A parametrized test's cases have ids with their parameters ("…[1-1-True]"), which no list line
    named, so a tier that skipped one failed on it (#14's test_resume_… on Windows, where there's no
    sh): the test's name alone now covers its cases, and no other test."""
    monkeypatch.setattr(conftest, "listed", lambda name: {"tests/test_a.py::test_x": "why"})
    assert conftest.allows("windows", "tests/test_a.py::test_x[1-1-True]")
    assert conftest.allows("windows", "tests/test_a.py::test_x")
    assert not conftest.allows("windows", "tests/test_a.py::test_x_more[1]")
    assert not conftest.allows("windows", "tests/test_b.py::test_x[1]")


# ---------------------------------------------------------------- a mark that skips on Windows is on the Windows list
# #845's VM run: N4's new @linux_only test had no line in tests/skips/windows.txt, and only the Windows suite in a VM
# could tell. The class is a skip that only one tier sees, so the marks are read here, on every platform, from the
# source. The first check read a mark by its spelling, `os.name == "nt"` and `sys.platform == "win32"`, two of the five
# ways the suite writes one: `not sys.platform.startswith("linux")`, `install.OS == "windows"` and
# `platform.OS != "linux"` marked 18 tests it never saw (CR1, #915). How that slipped past: the check was tried on the
# mark that had been missed, and on no other. So a mark is judged by its condition: each is worked out with Windows'
# values stood in (_ON_WINDOWS), whatever it is spelled with, and a condition that names the platform in a way this
# can't work out fails the check, so a new form is taught to it and is never passed over. What can't be judged from
# the source (a tool that may be missing: `shutil.which("gpg")`, `_bwrap_ok()`) stays the Windows run's own to find.
_ON_WINDOWS = {"os.name": "nt", "sys.platform": "win32", "os.sep": "\\", "os.pathsep": ";"}
_NAMES_THE_PLATFORM = re.compile(r"\bos\.(name|sep|pathsep|uname)\b|\bsys\.platform\b|\bOS\b|\bIS_(WINDOWS|LINUX)\b|\bplatform\.\w+\(|getwindowsversion")
_CANT_SAY = object()        # a value the source doesn't give: a tool that is there or isn't, a probe


class _NotRead(Exception):
    """A condition names the platform in a form _on_windows can't work out."""


def _on_windows(node):
    """What an expression of a skip's condition comes to on Windows: its value, or _CANT_SAY for what the source
    doesn't give. A _NotRead when it names the platform and can't be worked out."""
    text = ast.unparse(node)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        items = [_on_windows(item) for item in node.elts]
        return _CANT_SAY if any(item is _CANT_SAY for item in items) else tuple(items)
    if isinstance(node, (ast.Attribute, ast.Name)):
        if text in _ON_WINDOWS:
            return _ON_WINDOWS[text]
        if text.split(".")[-1] == "OS":                     # appkata_core.platform's, by whatever name it was imported
            return "windows"
        if text.split(".")[-1] in ("IS_WINDOWS", "IS_LINUX"):
            return text.endswith("IS_WINDOWS")
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _on_windows(node.operand)
        return _CANT_SAY if value is _CANT_SAY else not value
    elif isinstance(node, ast.BoolOp):
        values = [_on_windows(value) for value in node.values]
        decides = isinstance(node.op, ast.Or)               # one true value decides an `or`, one false value an `and`
        if any(value is not _CANT_SAY and bool(value) == decides for value in values):
            return decides
        return _CANT_SAY if any(value is _CANT_SAY for value in values) else not decides
    elif isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right, op = _on_windows(node.left), _on_windows(node.comparators[0]), node.ops[0]
        if left is _CANT_SAY or right is _CANT_SAY:
            return _CANT_SAY
        if isinstance(op, (ast.Eq, ast.NotEq)):
            return (left == right) == isinstance(op, ast.Eq)
        if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (tuple, str)):
            return (left in right) == isinstance(op, ast.In)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("startswith", "endswith", "lower") \
            and not node.keywords:
        on, args = _on_windows(node.func.value), [_on_windows(arg) for arg in node.args]
        if isinstance(on, str) and _CANT_SAY not in args:
            return getattr(on, node.func.attr)(*args)
    if _NAMES_THE_PLATFORM.search(text):
        raise _NotRead(text)
    return _CANT_SAY


def _condition(mark):
    """The condition of a `pytest.mark.skipif(...)`, or None for anything else. One written as a string is read as
    pytest reads it."""
    if not (isinstance(mark, ast.Call) and ast.unparse(mark.func).endswith("mark.skipif") and mark.args):
        return None
    first = mark.args[0]
    return ast.parse(first.value, mode="eval").body if isinstance(first, ast.Constant) and isinstance(first.value, str) else first


def _skips_on_windows(marks, names):
    """Whether one of these marks skips on Windows: a skipif whose condition holds there, a module-level name for
    one (`names`), or a list of them, as a `pytestmark` and a `pytest.param(..., marks=...)` may have."""
    for mark in marks:
        if isinstance(mark, (ast.List, ast.Tuple)):
            if _skips_on_windows(mark.elts, names):
                return True
        elif isinstance(mark, ast.Name):
            if names.get(mark.id):
                return True
        elif (condition := _condition(mark)) is not None:
            if _on_windows(condition) is True:
                return True
        elif isinstance(mark, ast.Call):        # parametrize: a case's own marks
            cases = [kw.value for call in ast.walk(mark) if isinstance(call, ast.Call) and ast.unparse(call.func).endswith("param")
                     for kw in call.keywords if kw.arg == "marks"]
            if cases and _skips_on_windows(cases, names):
                return True
    return False


def _module_skips_on_windows(tree):
    """A module that skips itself as it is imported: `if <condition>: pytest.skip(..., allow_module_level=True)`."""
    for node in tree.body:
        if isinstance(node, ast.If) and _on_windows(node.test) is True and any(
                isinstance(call, ast.Call) and ast.unparse(call.func).endswith("pytest.skip")
                and any(kw.arg == "allow_module_level" for kw in call.keywords) for stmt in node.body for call in ast.walk(stmt)):
            return True
    return False


def _unlisted_windows_skips(tests, allows, listed):
    """The tests under `tests` that a mark skips on Windows and the Windows list doesn't allow, each as the line the
    list lacks; and the conditions that couldn't be read (_NotRead), each with its file."""
    missing, unread = [], []
    for path in sorted(glob.glob(os.path.join(tests, "test_*.py"))):
        rel = "tests/" + os.path.basename(path)
        tree = ast.parse(open(path, encoding="utf-8").read())
        try:
            names, whole = {}, _module_skips_on_windows(tree)
            for node in tree.body:
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    skips = _skips_on_windows([node.value], names) if isinstance(node.value, (ast.Call, ast.List, ast.Tuple, ast.Name)) else False
                    names[node.targets[0].id] = skips
                    whole = whole or (skips and node.targets[0].id == "pytestmark")
            if whole:
                if not allows(rel):
                    missing.append(f"{rel}::*  # ...")
                continue

            def tests_of(body, outer):
                for node in body:
                    if isinstance(node, ast.ClassDef):
                        yield from tests_of(node.body, outer + node.decorator_list)
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                        yield node.name, outer + node.decorator_list
            for name, marks in tests_of(tree.body, []):
                if _skips_on_windows(marks, names) and not allows(f"{rel}::{name}") \
                        and not any(t.startswith(f"{rel}::{name}[") for t in listed):
                    missing.append(f"{rel}::{name}  # ...")
        except _NotRead as e:
            unread.append(f"{rel}: {e}")
    return missing, unread


def test_a_test_marked_to_skip_on_windows_is_on_the_windows_list():
    conftest.listed.cache_clear()
    missing, unread = _unlisted_windows_skips(os.path.join(ROOT, "tests"), lambda test: conftest.allows("windows", test),
                                              conftest.listed("windows"))
    conftest.listed.cache_clear()
    assert not unread, ("a skip's condition names the platform in a form this check can't work out: teach _on_windows the "
                        "form, so that no mark is passed over:\n" + "\n".join(unread))
    assert not missing, "skipped on Windows, and tests/skips/windows.txt doesn't list it:\n" + "\n".join(missing)


# Each way a condition is written, with what it comes to on Windows: True skips there, False doesn't, None is what the
# source doesn't say, and "not read" is a platform test in a form that has to be taught first.
_CONDITIONS = {
    "os.name == 'nt'": True, "sys.platform == 'win32'": True, "not sys.platform.startswith('linux')": True,
    "install.OS == 'windows'": True, "platform.OS != 'linux'": True, "sys.platform != 'linux'": True, "OS != 'linux'": True,
    "sys.platform in ('win32', 'cygwin')": True, "sys.platform not in ('linux', 'darwin')": True, "windows.IS_WINDOWS": True,
    "os.name == 'nt' or not shutil.which('sh')": True, "not shutil.which('sh') or sys.platform.startswith('win')": True,
    "os.name != 'nt'": False, "sys.platform.startswith('linux')": False, "install.OS == 'linux'": False, "not IS_WINDOWS": False,
    "os.name != 'nt' and not shutil.which('sh')": False, "sys.platform == 'darwin'": False,
    "not shutil.which('gpg')": None, "not _bwrap_ok()": None, "not os.environ.get('APPKATA_BOOTED')": None,
    "os.name == 'nt' and not shutil.which('sh')": None, "not os.path.exists(os.path.join(ROOT, '.git'))": None,
    "platform.system() == 'Windows'": "not read", "sys.getwindowsversion().major < 10": "not read",
    "os.name.upper() == 'NT'": "not read", "sys.platform[:3] == 'win'": "not read", "hasattr(os, 'getuid') and os.uname()": "not read",
}


def test_a_skips_condition_is_judged_by_what_it_comes_to_on_windows_however_it_is_written():
    for text, comes_to in _CONDITIONS.items():
        try:
            got = _on_windows(ast.parse(text, mode="eval").body)
            got = None if got is _CANT_SAY else got
        except _NotRead:
            got = "not read"
        assert got is comes_to or got == comes_to == "not read", f"{text}: {got!r}"
    # every condition the suite's own marks have is one of the forms above, so the table is what the check is held to
    used = set()
    for path in glob.glob(os.path.join(ROOT, "tests", "test_*.py")):
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            if (condition := _condition(node)) is not None and _NAMES_THE_PLATFORM.search(ast.unparse(condition)):
                used.add(ast.unparse(condition))
    assert used <= set(_CONDITIONS), sorted(used - set(_CONDITIONS))


# Each place a mark is written, in a tests folder made for it: with its line on the list nothing is named, and with
# the line taken off the test is. The five spellings ride along, one to a place.
_MARKED = {
    "test_a.py::*": "import sys, pytest\npytestmark = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='x')\ndef test_x(): pass\n",
    "test_b.py::*": "import pytest\nfrom appkata_core import platform\npytestmark = [pytest.mark.slow, pytest.mark.skipif(platform.OS != 'linux', reason='x')]\n"
                    "def test_x(): pass\n",
    "test_c.py::*": "import os, pytest\nif os.name == 'nt':\n    pytest.skip('x', allow_module_level=True)\ndef test_x(): pass\n",
    "test_d.py::test_x": "import pytest\nfrom appkata_core import install\n@pytest.mark.skipif(install.OS == 'windows', reason='x')\ndef test_x(): pass\n",
    "test_e.py::test_x": "import sys, pytest\nlinux_only = pytest.mark.skipif(sys.platform == 'win32', reason='x')\n@linux_only\ndef test_x(): pass\n",
    "test_f.py::test_x": "import os, pytest\n@pytest.mark.skipif(os.name == 'nt', reason='x')\nclass TestIt:\n    def test_x(self): pass\n",
    "test_g.py::test_x": "import sys, pytest\n@pytest.mark.parametrize('n', [1, pytest.param(2, marks=pytest.mark.skipif(sys.platform != 'linux', reason='x'))])\n"
                         "def test_x(n): pass\n",
    "test_h.py::test_x": "import sys, pytest\n@pytest.mark.skipif(\"sys.platform == 'win32'\", reason='x')\ndef test_x(): pass\n",
}
_NOT_MARKED = ("import os, shutil, pytest\non_windows = pytest.mark.skipif(os.name != 'nt', reason='needs Windows')\n"
               "@on_windows\ndef test_w(): pass\n@pytest.mark.skipif(not shutil.which('gpg'), reason='needs gpg')\ndef test_t(): pass\n"
               "if os.name != 'nt':\n    pass\n")


def test_a_mark_that_skips_on_windows_is_found_wherever_it_is_written_and_named_when_the_list_lacks_it(tmp_path):
    for test, source in _MARKED.items():
        (tmp_path / test.split("::")[0]).write_text(source, encoding="utf-8")
    (tmp_path / "test_z.py").write_text(_NOT_MARKED, encoding="utf-8")
    every = {"tests/" + test for test in _MARKED}

    def check(lines):
        return _unlisted_windows_skips(str(tmp_path), lambda test: test in lines or test.split("::")[0] + "::*" in lines, lines)
    assert check(every) == ([], [])
    for line in sorted(every):
        assert check(every - {line}) == ([f"{line}  # ..."], []), line
    assert check({line + "[2]" if line.endswith("test_g.py::test_x") else line for line in every}) == ([], [])     # by one of its cases
    (tmp_path / "test_y.py").write_text("import platform, pytest\n@pytest.mark.skipif(platform.system() == 'Windows', reason='x')\n"
                                        "def test_x(): pass\n", encoding="utf-8")
    assert check(every) == ([], ["tests/test_y.py: platform.system()"])
