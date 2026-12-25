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


def _skips_on_windows(node, names):
    # A test's own mark, or a module-level name for one, that skips it on Windows: skipif(os.name == "nt")
    # or skipif(sys.platform == "win32").
    def windows(call):
        return (isinstance(call, ast.Call) and ast.unparse(call.func).endswith("mark.skipif") and call.args
                and ast.unparse(call.args[0]) in ("os.name == 'nt'", "sys.platform == 'win32'"))
    return any(windows(d) or (isinstance(d, ast.Name) and d.id in names) for d in node.decorator_list)


def test_a_test_marked_to_skip_on_windows_is_on_the_windows_list():
    # #845's VM run: N4's new @linux_only test had no line in tests/skips/windows.txt, and only the Windows suite in a
    # VM could tell. The class is a skip that only one tier sees, so the marks are read here, on every platform, from
    # the source: a module skipped whole, or a test marked with skipif on os.name or sys.platform, directly or by a
    # module-level name for the mark. A test the list doesn't allow, whole or by any of its cases, is named.
    missing = []
    conftest.listed.cache_clear()
    for path in sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py"))):
        rel = "tests/" + os.path.basename(path)
        tree = ast.parse(open(path, encoding="utf-8").read())
        names, whole = set(), False
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                fake = ast.FunctionDef(name="", args=None, body=[], decorator_list=[node.value])
                if _skips_on_windows(fake, ()):
                    if node.targets[0].id == "pytestmark":
                        whole = True
                    names.add(node.targets[0].id)
        if whole:
            if not conftest.allows("windows", rel):
                missing.append(f"{rel}  # ...")
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_") \
                    and _skips_on_windows(node, names) and not conftest.allows("windows", f"{rel}::{node.name}") \
                    and not any(t.startswith(f"{rel}::{node.name}[") for t in conftest.listed("windows")):
                missing.append(f"{rel}::{node.name}  # ...")
    conftest.listed.cache_clear()
    assert not missing, "skipped on Windows, and tests/skips/windows.txt doesn't list it:\n" + "\n".join(missing)
