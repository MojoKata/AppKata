"""Mutation testing's tools (scripts/mutate.py, docs/testing.md "Mutation testing"): what a run
mutates and with which tests, how the baseline's jobs are packed, how mutmut's outcomes are counted,
and the baseline each area keeps in docs/hardening/mutation/.

How it would slip past: mutmut runs only in the mutate workflow, by hand, hours at a time, so a
mistake in the tools around it (a module no job holds, an outcome counted as another, a survivor
kept without its change) shows only in a baseline that is quietly wrong. These run the tools on
small made-up runs instead.

On Windows the file loads, scripts/mutate.py with it, and its tests are skipped: the tools run on
Linux (a run in tier 1's container, the baseline's commands on the development machine), and the
tests are written for that, in paths, line ends and git (issue #710)."""

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_spec = importlib.util.spec_from_file_location("appkata_mutate", os.path.join(ROOT, "scripts", "mutate.py"))
mutate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mutate)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="mutation testing's tools, which run on Linux")


def meta(mutants, rel, codes, name=None):
    """mutmut's .meta file for rel, a change per exit code."""
    path = mutants / f"{rel}.meta"
    path.parent.mkdir(parents=True, exist_ok=True)
    module = re.sub(r"^src\.", "", rel.removesuffix(".py").replace("/", "."))
    keys = {f"{module}.x_{name or 'f'}__mutmut_{i}": c for i, c in enumerate(codes, 1)}
    path.write_text(json.dumps({"exit_code_by_key": keys, "estimated_durations_by_key": {}}))
    return list(keys)


# --- what is mutated, in which jobs ---------------------------------------------------------------


def test_every_python_file_an_area_holds_is_mutated_but_qml_and_the_plugin():
    found = mutate.modules()
    assert found["src/appkata_core/windows.py"][0] == "windows"
    assert found["scripts/areas.py"][0] == "scripts"
    assert "scripts/mutate_plugin.py" not in found
    # nor the message formatter (the owner's decision of Dec 30): a copy of agents' file, held to it byte for byte,
    # whose tests and cases are agents', where a change that survives is settled. The table of AppKata's own
    # messages beside it is mutated as any module, and so is every other file of the area.
    assert mutate.NOT_MUTATED == ["scripts/mutate_plugin.py", "src/appkata_core/messages.py"]
    assert "src/appkata_core/messages.py" not in found and found["src/appkata_core/wording.py"][0] == "store"
    assert all(os.path.isfile(os.path.join(ROOT, m)) for m in mutate.NOT_MUTATED)           # (a name that left would leave nothing out)
    with open(os.path.join(ROOT, "tests", "test_messages.py"), encoding="utf-8") as f:
        assert "def test_the_formatter_is_agents_own_at_the_pin_byte_for_byte():" in f.read()      # what still holds the copy
    assert not [m for m in found if not m.endswith(".py")]
    held = {p for ps in mutate.areas.CODE.values() for p in ps if p.endswith(".py")}
    assert all(any(__import__("fnmatch").fnmatchcase(m, p) for p in held) for m in found)


def test_modules_are_packed_largest_first_and_a_large_one_is_a_job_of_its_own():
    jobs = mutate.pack({"a.py": 700, "b.py": 400, "c.py": 300, "d.py": 1500, "e.py": 200}, 1000)
    assert jobs == [["d.py"], ["a.py", "c.py"], ["b.py", "e.py"]]


def test_the_plan_names_each_areas_jobs_and_holds_every_module_once():
    found = mutate.modules()
    jobs = mutate.plan_jobs(found, ["*"], 1000)
    held = [m for j in jobs for m in j["modules"].split()]
    assert sorted(held) == sorted(found)
    assert {j["area"] for j in jobs} == {a for a, _ in found.values()}
    for j in jobs:
        assert re.fullmatch(rf"{re.escape(j['area'])}-\d+", j["name"])
        assert j["lines"] <= 1000 or len(j["modules"].split()) == 1
    windows = mutate.plan_jobs(found, ["win*"], 1000)      # the area's jobs alone, however many
    assert windows and all(re.fullmatch(r"windows-\d+", j["name"]) for j in windows)


def test_plan_takes_jobs_by_name_and_refuses_one_it_doesnt_have(capsys):
    assert mutate.main(["plan", "--jobs", "trust-1"]) == 0
    jobs = json.loads(capsys.readouterr().out)
    assert [j["name"] for j in jobs] == ["trust-1"]
    assert mutate.main(["plan", "--jobs", "windows-9"]) == 1
    assert mutate.main(["plan", "--modules", "src/appkata_core/nowhere.py"]) == 1


def test_the_workflows_defaults_are_the_plans():
    with open(os.path.join(ROOT, ".github", "workflows", "mutate.yml"), encoding="utf-8") as f:
        text = f.read()
    assert "default: \"14\"" in text and "default: \"1000\"" in text


# --- the trial ------------------------------------------------------------------------------------
#
# A pull request's trial ran a real module (src/appkata_core/versions.py) against the whole suite, which mutmut's
# first pass runs in one process: 9,238 tests in 22 minutes, for 50 lines, and it proved only that a run got to
# its end. The owner's decision of Dec 30: a module made for the trial with its own test as the only tests, every
# outcome planted a known number of times, and the trial failing on any other count, in the job and in the
# gathered record. These hold the trial's parts as they stand; the trial itself runs mutmut, in the workflow.

TRIAL_FILES = ("faux.py", "trial.py", "planted.json")


def _workflow():
    with open(os.path.join(ROOT, ".github", "workflows", "mutate.yml"), encoding="utf-8") as f:
        return f.read()


def test_a_pull_requests_trial_is_the_trials_own_job_and_never_a_module_of_an_area(capsys):
    text = _workflow()
    assert "TRIAL: ${{ github.event_name == 'pull_request' && '--trial' || '' }}" in text
    assert not re.search(r"--modules\s+(src|scripts)/", text)                 # no real module is named for one
    assert mutate.main(["plan", "--trial"]) == 0
    jobs = json.loads(capsys.readouterr().out)
    lines = mutate.code_lines(mutate.ROOT / mutate.TRIAL_MODULE)
    assert jobs == [{"name": "trial-1", "area": "trial", "lines": lines, "size": f"{lines} lines",
                     "modules": "tests/mutate_trial/faux.py"}]  # fmt: skip
    # the trial is no area, and no plan of the areas holds its module: a hand-started run is as it was
    assert mutate.TRIAL_AREA not in mutate.areas.AREAS and mutate.TRIAL_MODULE not in mutate.modules()
    assert mutate.areas.area_of_code(mutate.TRIAL_MODULE) is None
    held = [m for j in mutate.plan_jobs(mutate.modules(), ["*"], 1000) for m in j["modules"].split()]
    assert not [m for m in held if m.startswith("tests/")]
    assert mutate.main(["plan", "--modules", mutate.TRIAL_MODULE]) == 1          # nor does naming it put it in one
    # what a trial depends on starts one: the workflow, the tools, the container, mutmut's pin, the trial's files
    paths = re.search(r"  pull_request:\n    paths:\n((?:      - .*\n)+)", text).group(1)
    assert [p.split("#")[0].strip()[2:] for p in paths.splitlines()] == [
        ".github/workflows/mutate.yml", "scripts/mutate.py", "scripts/mutate_plugin.py", "scripts/test-mutate.sh",
        "scripts/lib-tier1.sh", "packaging/versions.env", "tests/mutate_trial/**"]
    there = [f for f in os.listdir(os.path.join(ROOT, "tests", "mutate_trial")) if f != "__pycache__"]
    assert sorted(there) == sorted(TRIAL_FILES)
    # and its last job gathers the artifact as a real run's is gathered, into a folder of its own, and checks the record
    job = text[text.index("\n  trial:\n"):]
    assert "needs: mutate" in job and "if: github.event_name == 'pull_request'" in job
    assert 'python3 scripts/mutate.py gather "$RUN" --repo "$REPO" --records build/mutate/trial-record\n' in job
    assert "python3 scripts/mutate.py trial build/mutate/trial-record\n" in job
    assert "ref: ${{ github.event.pull_request.head.sha }}" in job           # the commit gather records the run as


def _functions(path):
    import ast

    with open(path, encoding="utf-8") as f:
        return [n.name for n in ast.parse(f.read()).body if isinstance(n, ast.FunctionDef)]


def test_every_outcome_is_planted_in_the_trials_module_each_function_for_one():
    want = mutate.planted()
    assert list(want) == _functions(mutate.ROOT / mutate.TRIAL_MODULE)        # every function, in the module's order
    assert all(len(c) == 1 and all(type(n) is int and n > 0 for n in c.values()) for c in want.values())
    assert {k for c in want.values() for k in c} == {"killed", "survived", "no tests", "timeout", "not run"}
    totals = mutate.totals(want)
    assert list(totals) == list(mutate.COUNTED) and totals["other"] == 0
    # changes whose test run can't start are planted, and any of them ends a run failed, which the trial's run must do
    assert totals["not run"] >= 1 and not hasattr(mutate, "MANY_UNSTARTED")       # no number of them is let pass
    # each function but the one no test reaches is called by the trial's own test, and by nothing else in the tests
    with open(mutate.ROOT / mutate.TRIAL_TEST, encoding="utf-8") as f:
        test = f.read()
    assert {fn for fn in want if f"faux.{fn}(" in test} == {fn for fn, c in want.items() if "no tests" not in c}
    assert '"tests.mutate_trial.faux"' in test                       # loaded by the name mutmut gives its changes' module


def test_the_trials_own_test_passes_on_the_module_as_written_and_tier_1_doesnt_collect_it():
    import fnmatch

    # pytest collects test_*.py and *_test.py (its defaults: pyproject.toml names no other), so none of the trial's
    # files: one of its ids isn't the same in every process, which tier 1's lists of ids couldn't hold
    assert not [f for f in TRIAL_FILES if fnmatch.fnmatch(f, "test_*.py") or fnmatch.fnmatch(f, "*_test.py")]
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
        assert "python_files" not in f.read()
    spec = importlib.util.spec_from_file_location("appkata_mutate_trial", mutate.ROOT / mutate.TRIAL_TEST)
    trial = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trial)
    ran = []
    for name, test in sorted(vars(trial).items()):
        if name.startswith("test_"):
            marks = [m for m in getattr(test, "pytestmark", []) if m.name == "parametrize"]
            for args in ([(v,) for v in marks[0].args[1]] if marks else [()]):
                test(*args)
                ran.append(name)
    assert len(ran) == 5
    # the id that can't be found again is the collecting process's own
    marks = trial.test_unstartable_has_an_id_of_the_process_that_collected_it.pytestmark
    assert marks[0].args == ("collected_by", [os.getpid()])
    assert trial.faux.__name__ == "tests.mutate_trial.faux" and trial.faux.caught.__module__ == "tests.mutate_trial.faux"


def trial_metas(mutants, change=None):
    """mutmut's .meta of the trial's module with every outcome as planted, but `change`'s
    ({function: exit codes})."""
    code = {"killed": 1, "survived": 0, "no tests": 33, "timeout": -24, "not run": 255}
    by_fn = {fn: [code[k] for k, n in c.items() for _ in range(n)] for fn, c in mutate.planted().items()}
    by_fn.update(change or {})
    keys = {f"tests.mutate_trial.faux.x_{fn}__mutmut_{i}": c for fn, cs in by_fn.items() for i, c in enumerate(cs, 1)}
    path = mutants / f"{mutate.TRIAL_MODULE}.meta"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"exit_code_by_key": keys, "estimated_durations_by_key": {}}))
    return keys


def a_trial(work, monkeypatch, change=None, also=None):
    """`run` of the trial's module with a mutmut that ends well, leaving every outcome as planted
    but `change`'s; what it was configured with, and how it ended."""
    seen = {}
    monkeypatch.setattr(mutate, "make_copy", lambda: None)
    monkeypatch.setattr(mutate, "link_mutmut", lambda: None)
    monkeypatch.setattr(mutate, "configure", lambda m, selected, debug, dropped: seen.update(mutate=m, selected=selected))
    monkeypatch.setattr(mutate, "shown", lambda n, generate=False: dict.fromkeys(n, ""))
    monkeypatch.setattr(mutate, "why_unstarted", lambda fn: f"pytest refuses the tests of {fn}")

    def mutmut_ends_well(args):
        (work / "mutmut.log").write_text("Running mutation testing\n")
        trial_metas(work / "copy" / "mutants", change)
        for rel, cs in (also or {}).items():
            meta(work / "copy" / "mutants", rel, cs)
        return 0, False

    monkeypatch.setattr(mutate, "mutmut", mutmut_ends_well)
    return seen, mutate.main(["run", mutate.TRIAL_MODULE])


def test_a_trials_run_uses_its_own_test_alone_and_passes_only_with_every_outcome_as_planted(work, monkeypatch, capsys):
    seen, ended = a_trial(work, monkeypatch)
    out = capsys.readouterr().out
    assert ended == 0 and "the trial passed: every outcome as planted, and the run ended 4, as planted" in out
    # the only tests are the trial's own, so the first pass takes seconds; mutmut mutates under the trial's folder
    assert seen == {"mutate": ["tests/mutate_trial/faux.py"], "selected": ["tests/mutate_trial/trial.py"]}
    assert 'source_paths = ["src", "scripts", "tests/mutate_trial"]' in mutate.settings(seen["mutate"], seen["selected"], "")
    assert 'source_paths = ["src", "scripts"]\n' in mutate.settings(["src/appkata_core/urls.py"], [], "")     # a real run's, as before
    # the run itself stopped on the planted changes whose test run couldn't start, and said so (#1072)
    assert "21 changes' test runs couldn't start (mutmut's exit 255)" in out
    assert "pytest refuses the tests of tests.mutate_trial.faux.x_unstartable" in out
    for row in ("caught       killed          3     3", "missed       survived        3     3",
                "unreached    no tests        2     2", "looping      timeout         3     3",
                "unstartable  not run        21    21", "in all       other           0     0"):
        assert row in out, row
    # any other count fails it, and names the function: a change no test caught
    _, ended = a_trial(work, monkeypatch, {"caught": [1, 0, 1]})
    out = capsys.readouterr().out
    assert ended == 1 and "the trial failed" in out and "  caught: planted killed 3; got killed 2, survived 1" in out
    # ...a function that is gone, or one more than planted
    _, ended = a_trial(work, monkeypatch, {"looping": [], "extra": [1]})
    out = capsys.readouterr().out
    assert ended == 1 and "  looping: planted timeout 3; got nothing" in out and "  extra: planted nothing; got killed 1" in out
    # ...a real module's outcomes beside the trial's
    _, ended = a_trial(work, monkeypatch, also={"src/appkata_core/urls.py": [1]})
    assert ended == 1 and "src/appkata_core/urls.py: a trial mutates its own module alone" in capsys.readouterr().out
    # ...and fewer unstarted changes than planted: the run still ends failed on them, as any run does, but the count is off
    (work / "copy" / "mutants" / "src/appkata_core/urls.py.meta").unlink()
    _, ended = a_trial(work, monkeypatch, {"unstartable": [255] * 3})
    out = capsys.readouterr().out
    assert ended == 1 and "  unstartable: planted not run 21; got not run 3" in out and "the run ended" not in out
    # ...and a run that ends well with none of them isn't as planted either
    _, ended = a_trial(work, monkeypatch, {"unstartable": [1] * 21})
    out = capsys.readouterr().out
    assert ended == 1 and "the run ended 0; planted to end 4 (failed on the changes whose test run couldn't start)" in out


def test_the_trial_fails_where_255_is_read_as_a_timeout(work, monkeypatch, capsys):
    # #1072's fault put back: the planted changes whose test run can't start count as timeouts, so as caught.
    # The trial's planted case is what proves the fix from end to end, in the workflow; here, that it would say so.
    monkeypatch.setitem(mutate.OUTCOME, 255, "timeout")
    _, ended = a_trial(work, monkeypatch)
    out = capsys.readouterr().out
    assert ended == 1 and "  unstartable: planted not run 21; got timeout 21" in out
    assert "in all       timeout         3    24" in out and "in all       not run        21     0" in out


def test_the_trials_module_runs_alone(work, capsys):
    assert mutate.main(["run", mutate.TRIAL_MODULE, "src/appkata_core/urls.py"]) == 2
    assert "runs alone, with its own test: no area's module runs in a trial" in capsys.readouterr().out
    assert not (work / "mutmut.log").exists()


def test_the_trials_record_is_gathered_into_a_folder_of_its_own_and_held_to_what_was_planted(tmp_path, monkeypatch, capsys):
    with open(mutate.ROOT / mutate.TRIAL_MODULE, encoding="utf-8") as f:
        text = f.read()
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: f"blob-{rel}")
    monkeypatch.setattr(mutate, "source", lambda blob: text)
    d = tmp_path / "mutation-trial-1"
    keys = trial_metas(d)
    (d / "job.json").write_text(json.dumps({"name": "trial-1", "area": "trial", "modules": mutate.TRIAL_MODULE}))
    survivors = [k for k, c in keys.items() if c == 0]
    at = text.splitlines().index("def missed(a, b):")
    doc, was = text.splitlines()[at + 1 : at + 3]                # as mutmut shows a change: the function's lines around it
    assert was.startswith("    return a + b + 1  #")
    (d / "survivors.txt").write_text("".join(
        f"# {n}\n def missed(a, b):\n {doc}\n-{was}\n+{was.replace('a + b + 1', c, 1)}\n"
        for n, c in zip(survivors, ["a - b + 1", "a + b - 1", "a + b + 2"])))
    made = {"repo": "o/r", "runs": [7], "commit": "c", "mutmut": "3.8.1"}
    # never among the areas' records: the module is in no area's baseline
    assert mutate.write_baselines([d], made, "c", "o/r") == 1
    assert "the trial's record isn't kept with the areas'" in capsys.readouterr().out
    assert not mutate.baseline_path("trial").exists() and not mutate.survivors_path("trial").exists()
    assert not [p.name for p in mutate.RECORDS.rglob("*trial*")]
    records = tmp_path / "trial-record"
    assert mutate.write_baselines([d], made, "c", "o/r", records) == 0
    assert mutate.trial_record_faults(records, mutate.planted()) == []
    assert mutate.main(["trial", str(records)]) == 0
    assert ("the trial's record is as planted: killed 3, timeout 3, survived 3, no tests 2, not run 21, "
            "each survivor with its line and change") in capsys.readouterr().out
    got = json.loads((records / "baseline-trial.json").read_text())
    assert (got["mutants"], got["timeout"], got["not run"]) == (32, 3, 21)
    line = at + 3
    assert [s["line"] for s in json.loads((records / "survivors" / "trial.json").read_text())] == [line] * 3
    # a record that isn't as planted: a count, a survivor without its change, no record at all
    path = records / "baseline-trial.json"
    path.write_text(json.dumps({**got, "timeout": 24, "not run": 0}))
    (records / "survivors" / "trial.json").write_text(json.dumps(
        [{"name": "n", "file": mutate.TRIAL_MODULE, "function": "missed", "line": None, "removed": [], "added": []}]))
    faults = mutate.trial_record_faults(records, mutate.planted())
    assert len(faults) == 3 and "got mutants 32, killed 3, timeout 24, survived 3, no tests 2" in faults[0]
    assert "the survivors by function: planted {'missed': 3}; got {'missed': 1}" in faults[1]
    assert faults[2] == "survivors without their line or their change: n"
    assert mutate.main(["trial", str(records)]) == 1 and "isn't as planted" in capsys.readouterr().out
    assert mutate.trial_record_faults(tmp_path / "none", mutate.planted())[0].startswith("no record of the trial in ")


def test_gather_and_record_write_where_records_names(tmp_path, monkeypatch):
    d, _ = job(tmp_path, "trial-1", "trial", [mutate.TRIAL_MODULE], {mutate.TRIAL_MODULE: [1]})
    got = []
    monkeypatch.setattr(mutate, "write_baselines", lambda *a: got.append(a) or 0)
    monkeypatch.setattr(mutate, "_git", lambda *a: "c0ffee")
    assert mutate.main(["record", "--from", str(d), "--records", str(tmp_path / "r")]) == 0
    monkeypatch.setattr(mutate, "downloaded", lambda run_id, repo: [d])
    monkeypatch.setattr(mutate.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="a\n"))
    assert mutate.main(["gather", "7", "--repo", "o/r", "--records", str(tmp_path / "r")]) == 0
    assert [a[4] for a in got] == [tmp_path / "r"] * 2 and got[1][2:4] == ("a", "o/r")
    assert mutate.main(["record", "--from", str(d)]) == 0 and len(got[2]) == 4          # the areas' own, unless named


# --- a run's copy and settings --------------------------------------------------------------------


def test_a_run_uses_tier_1s_tests_less_those_it_cant(tmp_path):
    (tmp_path / "tests").mkdir()
    for name in ("test_a.py", "test_b.py", "conftest.py", "parts.py"):
        (tmp_path / "tests" / name).write_text("")
    assert mutate.tests(tmp_path) == ["tests/test_a.py", "tests/test_b.py"]
    text = mutate.settings([], [], "")
    for test in mutate.UNFIT:
        assert os.path.exists(os.path.join(ROOT, test.split("::")[0]))
        assert f'"--deselect", "{test}"' in text


def test_the_copy_holds_the_code_and_links_the_rest(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    for d in ("src/appkata_core", "scripts", "tests", "docs", "build", ".git"):
        (root / d).mkdir(parents=True)
    (root / "src/appkata_core/x.py").write_text("X = 1\n")
    (root / "docs/a.md").write_text("a\n")
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    copy = tmp_path / "work" / "copy"
    monkeypatch.setattr(mutate, "ROOT", root)
    monkeypatch.setattr(mutate, "COPY", copy)
    monkeypatch.setattr(mutate, "MUTANTS", copy / "mutants")
    mutate.make_copy()
    assert (copy / "src/appkata_core/x.py").read_text() == "X = 1\n"
    assert not (copy / "src/appkata_core/x.py").is_symlink()
    assert (copy / "mutants/docs").is_symlink() and (copy / "mutants/docs/a.md").exists()
    assert (copy / "mutants/.git").is_symlink()     # the tests that ask git read the checkout
    assert not any((copy / "mutants" / n).exists() for n in ("build", "src", "pyproject.toml"))


def test_mutmuts_settings_replace_any_earlier_ones():
    text = mutate.settings(["src/appkata_core/windows.py"], ["tests/test_windows.py"],
                           "[tool.pytest.ini_options]\nx = 1\n\n[tool.mutmut]\nold = 1\n")  # fmt: skip
    assert "old = 1" not in text and text.count("[tool.mutmut]") == 1
    assert 'only_mutate = ["src/appkata_core/windows.py"]' in text
    assert 'do_not_mutate = ["scripts/mutate_plugin.py", "src/appkata_core/messages.py"]' in text
    assert 'process_isolation = "forkserver"' in text
    assert "[tool.pytest.ini_options]\nx = 1" in text


def test_only_and_only_file_name_the_changes_to_run(tmp_path):
    f = tmp_path / "only.txt"
    f.write_text("a__mutmut_1\nb__mutmut_2\n")
    args = argparse.Namespace(only=["c__mutmut_*"], only_file=str(f), workers=3)
    cmd = mutate.mutmut_command(args)
    assert cmd[1:] == ["-m", "mutmut", "run", "--max-children", "3", "c__mutmut_*", "a__mutmut_1", "b__mutmut_2"]


def test_a_worker_past_its_share_is_a_runaway():
    assert mutate.runaways({1: ("a", 0.5), 2: ("b", 2.5)}, 2.0) == [2]


# --- outcomes ----------------------------------------------------------------------------------


def test_outcomes_are_counted_by_file_and_the_odd_ones_as_other(tmp_path):
    # killed (1, 3, the watcher's stop), survived (0), no tests (33), timeout (36), not run (none, and a test run
    # that couldn't start, 255), segfault (-11)
    meta(tmp_path, "src/appkata_core/urls.py", [1, 3, mutate.OUT_OF_MEMORY, 0, 33, 36, None, -11, 255])
    meta(tmp_path, "scripts/areas.py", [0])
    by_file, by_fn, survivors = mutate.counted(mutate.codes(tmp_path))
    assert survivors == ["appkata_core.urls.x_f__mutmut_4", "scripts.areas.x_f__mutmut_1"]
    assert mutate.counts(by_file) == {"mutants": 10, "killed": 3, "timeout": 1, "survived": 2, "no tests": 1,
                                      "other": 1, "not run": 2}  # fmt: skip
    assert by_fn["appkata_core.urls.x_f"]["killed"] == 3


# CR1 #1072 (CR1.12-56): mutmut's exit 255 was read as a timeout, and a timeout counts as caught. 255 is what a
# change's worker exits with when its pytest run raised rather than ran (pytest's exit 4: a test id it can't find
# again), so no test ran and nothing caught the change. How it slipped past: the table was copied from mutmut's
# own, which calls 255 a timeout, and the only test of a timeout gave it 36; the baseline of 2026-11-21 then
# counted 1,450 such changes as caught, 1,293 of them the sandbox's, each every change of its function. The class
# is an exit code read as an outcome its run didn't have: so each code mutmut's table gives a timeout is held to
# what makes it one, and a run that holds any such change ends failed rather than as a run that tried them all
# (the owner's decision of Dec 30: one or more, where the first cut let fewer than 20 pass).
def test_mutmuts_exit_255_is_a_test_run_that_couldnt_start_and_never_a_timeout():
    assert mutate.UNSTARTED == 255 and mutate.outcome(255) == "not run"
    # mutmut's own timeouts keep their codes: its own (36), and the signal that ends a change run too long
    # (SIGXCPU, 24: as a shell reads it, as Python reads it, and 128 + 24)
    assert {c for c, what in mutate.OUTCOME.items() if what == "timeout"} == {36, 24, -24, 152}
    # not run is no outcome: it isn't caught, and it doesn't count as tried
    assert not mutate.has_outcome(255) and not mutate.has_outcome(None)
    assert all(mutate.has_outcome(c) for c in (0, 1, 3, 33, 36, -24, -11, mutate.OUT_OF_MEMORY))


def test_each_change_whose_test_run_couldnt_start_is_named_by_function_the_most_first(tmp_path):
    meta(tmp_path, "src/appkata_core/sandbox.py", [255] * 5, name="build_launcher")
    meta(tmp_path, "src/appkata_core/applog.py", [255, 1, 0, 255, 36, None, 255, 255, 255], name="rotate")
    meta(tmp_path, "src/appkata_core/db.py", [1, 255, 0], name="get")
    meta(tmp_path, "src/appkata_core/urls.py", [1, 0, 36, None, -24])
    lost = mutate.unstarted(mutate.codes(tmp_path))
    assert lost == {"appkata_core.applog.x_rotate": ([1, 4, 7, 8, 9], 9), "appkata_core.sandbox.x_build_launcher": ([1, 2, 3, 4, 5], 5),
                    "appkata_core.db.x_get": ([2], 3)}
    assert list(lost) == ["appkata_core.applog.x_rotate", "appkata_core.sandbox.x_build_launcher", "appkata_core.db.x_get"]
    said = mutate.unstarted_report(lost, "pytest says why")
    assert "11 changes' test runs couldn't start (mutmut's exit 255)" in said and "none of them counts as caught" in said
    # each change is named: every one of a function, or which by mutmut's numbers (x_rotate__mutmut_4)
    assert "      5 of     5  appkata_core.sandbox.x_build_launcher: every change\n" in said
    assert "      5 of     9  appkata_core.applog.x_rotate: changes 1, 4, 7-9\n" in said
    assert "      1 of     3  appkata_core.db.x_get: change 2\n" in said
    assert "pytest says why" in said and "--resume" in said
    # every function is named, however many: none is left as "and N more"
    many = {f"m.x_f{i}": ([1], 1) for i in range(40)}
    assert all(f"  m.x_f{i}: every change" in mutate.unstarted_report(many, "") for i in range(40))
    # one alone is said as one
    one = mutate.unstarted_report({"m.x_f": ([3], 4)}, "")
    assert "\n1 change's test run couldn't start (mutmut's exit 255): it is not run, and doesn't count as caught." in one


def test_a_stopped_workers_exit_code_is_read_where_the_signal_doesnt_exist(monkeypatch):
    # Windows' Python has no signal.SIGUSR1 (issue #710: the file didn't load there, so the Windows
    # tier collected no test). It loads, and the exit code a run on Linux gave a worker it stopped
    # still counts as killed.
    import signal

    assert mutate.OUT_OF_MEMORY == -10 and mutate.OUTCOME[-10] == "killed"
    monkeypatch.delattr(signal, "SIGUSR1", raising=False)
    spec = importlib.util.spec_from_file_location("appkata_mutate_no_sigusr1", os.path.join(ROOT, "scripts", "mutate.py"))
    there = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(there)
    assert there.OUT_OF_MEMORY == -10 and there.OUTCOME == mutate.OUTCOME


def test_a_later_directorys_outcome_wins_and_an_outcome_beats_none(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    meta(a, "src/appkata_core/urls.py", [0, None, 1])
    meta(b, "src/appkata_core/urls.py", [1, 0, None])
    codes = mutate.merged([a, b])["src/appkata_core/urls.py"]
    assert list(codes.values()) == [1, 0, 1]
    # a test run that couldn't start is no outcome either (#1072): it replaces none, and an outcome replaces it
    meta(a, "src/appkata_core/urls.py", [0, 255, 1, None])
    meta(b, "src/appkata_core/urls.py", [255, 0, None, 255])
    assert list(mutate.merged([a, b])["src/appkata_core/urls.py"].values()) == [0, 0, 1, 255]


def test_a_diff_is_its_lines_without_headers():
    shown = "--- a\n+++ a\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x + 1\n+    return x - 1"
    assert mutate.hunk(shown) == [" def f(x):", "-    return x + 1", "+    return x - 1"]


def test_a_changes_function_and_line():
    assert mutate.function_of("appkata_core.urls.x_parse__mutmut_8") == "parse"
    assert mutate.function_of("appkata_core.db.xǁStoreǁget__mutmut_7") == "Store.get"
    text = "class Store:\n    def get(self, k):\n        if k:\n            return 1\n        return 2\n"
    diff = [" def get(self, k):", "     if k:", "-        return 1", "+        return None"]
    assert mutate.line_of(text, "Store.get", diff) == 4
    assert mutate.line_of(text, "Store.put", diff) is None


# --- the baseline --------------------------------------------------------------------------------


def job(tmp_path, name, area, modules, codes, survivors=""):
    d = tmp_path / name
    d.mkdir()
    keys = [k for m, c in codes.items() for k in meta(d, m, c, name="parse")]
    (d / "job.json").write_text(json.dumps({"name": name, "area": area, "modules": " ".join(modules)}))
    (d / "survivors.txt").write_text(survivors)
    return d, keys


def test_each_areas_baseline_keeps_its_outcomes_content_and_survivors(tmp_path, monkeypatch):
    text = "def parse(x):\n    return x + 1\n"
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: f"blob-{rel}")
    monkeypatch.setattr(mutate, "source", lambda blob: text)
    diff = "# appkata_core.urls.x_parse__mutmut_2\n def parse(x):\n-    return x + 1\n+    return x - 1\n"
    d1, _ = job(tmp_path, "sources-1", "sources", ["src/appkata_core/urls.py", "src/appkata_core/http.py"],
                {"src/appkata_core/urls.py": [1, 0, 36]}, diff)  # fmt: skip
    d2, _ = job(tmp_path, "trust-1", "trust", ["src/appkata_core/review.py"], {"src/appkata_core/review.py": [1]})
    records = tmp_path / "records"
    made = {"repo": "o/r", "runs": [1], "commit": "c", "mutmut": "3.8.1"}
    assert mutate.write_baselines([d1, d2], made, "c", "o/r", records) == 0
    got = json.loads((records / "baseline-sources.json").read_text())
    assert (got["area"], got["made"], got["mutants"], got["killed"], got["survived"], got["timeout"]) == (
        "sources", made, 3, 1, 1, 1)
    assert "survivors" not in got and got["dropped"] == {}
    # a module mutmut found nothing to change in is kept too, with its content
    assert got["files"]["src/appkata_core/http.py"] == {"content": "blob-src/appkata_core/http.py", "mutants": 0,
                                                       **{k: 0 for k in mutate.COUNTED}}  # fmt: skip
    text = (records / "survivors" / "sources.json").read_text()
    assert json.loads(text) == [{"name": "appkata_core.urls.x_parse__mutmut_2", "file": "src/appkata_core/urls.py",
                                 "function": "parse", "line": 2, "removed": ["    return x + 1"],
                                 "added": ["    return x - 1"]}]  # fmt: skip
    assert text.startswith('[\n{"name"') and text.count("\n") == 3      # a survivor a line
    assert (records / "survivors" / "trust.json").read_text() == "[]\n"
    assert not (records / "sources.json").exists()     # the name a settled record takes later


def test_a_job_run_again_later_is_the_later_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: "b")
    monkeypatch.setattr(mutate, "remade", lambda missing, content: {})       # no copy made here
    monkeypatch.setattr(mutate, "source", lambda blob: "")
    first, again = tmp_path / "1", tmp_path / "2"
    first.mkdir(), again.mkdir()
    d1, _ = job(first, "store-1", "store", ["src/appkata_core/db.py", "src/appkata_core/audit.py"],
                {"src/appkata_core/db.py": [1, 0], "src/appkata_core/audit.py": [0]})  # fmt: skip
    d2, _ = job(again, "store-1", "store", ["src/appkata_core/db.py"], {"src/appkata_core/db.py": [1, 1]})
    j = json.loads((d1 / "job.json").read_text())
    (d1 / "job.json").write_text(json.dumps({**j, "dropped": {"tests/test_x.py::test_y": {"kind": "unknown"}}}))
    records = tmp_path / "records"
    assert mutate.write_baselines([d1, d2], {}, "c", "o/r", records) == 0
    got = json.loads((records / "baseline-store.json").read_text())
    assert (got["killed"], got["survived"], got["dropped"]) == (2, 1, {})
    assert sorted(got["files"]) == ["src/appkata_core/audit.py", "src/appkata_core/db.py"]   # run again for db.py alone


def test_an_area_whose_job_ran_nothing_isnt_written(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: "b")
    d1, _ = job(tmp_path, "store-1", "store", ["src/appkata_core/db.py"], {"src/appkata_core/db.py": [None, None]})
    records = tmp_path / "records"
    assert mutate.write_baselines([d1], {}, "c", "o/r", records) == 1
    assert not (records / "baseline-store.json").exists()
    assert "store-1" in capsys.readouterr().out
    # nor one whose every test run couldn't start (#1072): it ran no test
    d2, _ = job(tmp_path, "trust-1", "trust", ["src/appkata_core/review.py"], {"src/appkata_core/review.py": [255, None, 255]})
    assert mutate.write_baselines([d2], {}, "c", "o/r", records) == 1
    assert not (records / "baseline-trust.json").exists() and "trust-1" in capsys.readouterr().out


def kept():
    """The baselines committed, each with its survivors: (area, record, survivors)."""
    for path in sorted(mutate.RECORDS.glob("baseline-*.json")):
        area = path.stem.removeprefix("baseline-")
        survivors = json.loads(mutate.survivors_path(area).read_text(encoding="utf-8"))
        yield area, json.loads(path.read_text(encoding="utf-8")), survivors


def test_the_baselines_kept_name_files_that_exist_and_add_up():
    assert list(kept()), "no baseline committed"
    for area, record, survivors in kept():
        assert record["area"] == area and area in mutate.areas.AREAS
        assert record["mutants"] == sum(record[k] for k in mutate.COUNTED), area
        assert record["survived"] == len(survivors), area
        for rel, c in record["files"].items():
            assert os.path.exists(os.path.join(ROOT, rel)), (area, rel)
            assert c["mutants"] == sum(c[k] for k in mutate.COUNTED), (area, rel)
        assert {s["file"] for s in survivors} <= set(record["files"]), area
        order = [(s["file"], s["line"] or 0) for s in survivors]
        assert order == sorted(order), area                     # each module's survivors in its order
    on_disk = {p.stem for p in (mutate.RECORDS / "survivors").glob("*.json")}
    assert on_disk == {a for a, _, _ in kept()}


# CR1 #1032 (found by #1025's round 1): a survivor's record in survivors/windows.json quotes `write_shim`'s line as
# it was before #1025 reworded it, so the record no longer matches the code. It is no defect of the record: a record
# holds each module as the run mutated it, a module changed since is stale, and a stale module's survivors keep
# their lines and diffs until its area runs again (the mutation skill, "Staleness": pruning or rewriting them by hand
# would mean guessing what the tool would make of the new code). What would be a defect is such a record with
# nothing saying so, and nothing held that. So this is the invariant: a survivor whose removed lines its module no
# longer has is of a module `mutate.py stale` names as changed since its record, for every area's records.
@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, ".git")), reason="the copy isn't a checkout")
def test_a_survivor_whose_lines_its_module_no_longer_has_is_of_a_module_named_stale():
    stale = {f["module"] for f in mutate.stale_modules() if f["state"] == "changed since"}
    lines, gone = {}, {}
    for area, record, survivors in kept():
        for s in survivors:
            if s["file"] not in lines:
                with open(os.path.join(ROOT, s["file"]), encoding="utf-8") as f:
                    lines[s["file"]] = {line.strip() for line in f.read().splitlines()}
            if not {line.strip() for line in s["removed"]} <= lines[s["file"]]:        # (a method's lines are recorded less their class's indent)
                gone.setdefault(s["file"], []).append(s["name"])
    assert set(gone) <= stale, {file: names[:3] for file, names in gone.items() if file not in stale}
    # the finding's own record is one of them: the line it quotes is gone, and its module is named
    windows = "src/appkata_core/windows.py"
    quoted = [s for _, _, survivors in kept() for s in survivors if s["function"] == "write_shim" and "FileExistsError" in "".join(s["removed"])]
    assert all(s["name"] in gone.get(windows, []) for s in quoted) and (not quoted or windows in stale)


def test_no_baseline_kept_has_a_test_left_out():
    """A test a run leaves out is settled before its baseline is committed: in UNFIT with its real
    reason, or changed so it doesn't depend on the copy (docs/testing.md, "Mutation testing")."""
    for area, record, _ in kept():
        assert record["dropped"] == {}, (area, sorted(record["dropped"]))


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, ".git")), reason="the copy isn't a checkout")
def test_a_files_content_is_its_blob_at_the_commit():
    rel = "scripts/areas.py"
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    if head.returncode:
        pytest.skip("git can't read this checkout here")
    want = subprocess.run(["git", "rev-parse", f"HEAD:{rel}"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    assert mutate.blob_at(head.stdout.strip(), rel, "o/r") == want


def test_the_pin_is_read_from_versions_env():
    assert re.fullmatch(r"\d+\.\d+\.\d+", mutate.mutmut_pin())


def test_main_names_every_command():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "mutate.py"), "--help"],
                       capture_output=True, text=True)  # fmt: skip
    for what in ("run", "summary", "check", "plan", "export", "gather", "record"):
        assert what in p.stdout


# --- the commands, on made-up runs ------------------------------------------------------------------


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    """A work folder of its own, as APPKATA_MUTATE_WORK names one, for every test: a test never
    reaches the real one, which a mutation run running these tests is using (a remake makes the
    copy afresh, and the run's copy went with it)."""
    w = tmp_path / "work"
    monkeypatch.setattr(mutate, "WORK", w)
    monkeypatch.setattr(mutate, "COPY", w / "copy")
    monkeypatch.setattr(mutate, "MUTANTS", w / "copy" / "mutants")
    monkeypatch.setattr(mutate, "USERBASE", w / "userbase")
    (w / "copy" / "mutants").mkdir(parents=True)
    return w


def test_mutmut_and_its_metadata_alone_are_in_the_runs_user_site(tmp_path, work):
    site = tmp_path / "site"
    (site / "mutmut").mkdir(parents=True)
    (site / "mutmut-3.8.1.dist-info").mkdir()
    (site / "click").mkdir()
    mutate.link_mutmut(site / "mutmut")
    linked = mutate.user_site(work / "userbase")
    assert sorted(p.name for p in linked.iterdir()) == ["mutmut", "mutmut-3.8.1.dist-info", "usercustomize.py"]
    assert linked.as_posix().endswith(f"/lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages")


def test_the_logs_spinner_frames_fold_into_their_last():
    text = "Generating mutants\n⠋ Running stats\r⠙ Running stats\r⠹ Running stats\nfailed to collect stats. runner returned 1\n"
    assert mutate.log_lines(text) == ["Generating mutants", "⠹ Running stats", "failed to collect stats. runner returned 1"]
    assert mutate.FIRST_PASS_FAILED.search(text)


def test_a_module_no_area_holds_isnt_run(work, capsys):
    assert mutate.main(["run", "src/appkata_core/nowhere.py"]) == 2
    assert "nowhere.py" in capsys.readouterr().out


def test_summary_counts_the_last_run_and_writes_each_survivors_change(work, monkeypatch, capsys):
    assert mutate.main(["summary"]) == 1                    # no run yet
    names = meta(work / "copy" / "mutants", "src/appkata_core/urls.py", [1, 0, 0], name="parse")
    asked = {}
    monkeypatch.setattr(mutate, "shown", lambda n, generate=False: asked.update(n) or {
        k: "@@ -1 +1 @@\n-    return 1\n+    return 2" for k in n})
    assert mutate.main(["summary"]) == 0
    out = capsys.readouterr().out
    assert "2 of    3  appkata_core.urls.x_parse" in out and "2 survivors" in out
    assert asked == {n: "src/appkata_core/urls.py" for n in names[1:]}
    assert (work / "survivors.txt").read_text() == "".join(f"# {n}\n-    return 1\n+    return 2\n" for n in names[1:])


def test_export_keeps_the_outcomes_the_survivors_and_the_log(work, tmp_path, monkeypatch):
    monkeypatch.setattr(mutate, "_run_pids", lambda: [])
    meta(work / "copy" / "mutants", "src/appkata_core/urls.py", [1, 0])
    meta(work / "copy" / "mutants", "scripts/areas.py", [1])
    (work / "mutmut.log").write_text("log\n")
    # a run stopped before its summary: its survivors' changes can't be shown, their names are kept
    monkeypatch.setattr(mutate, "shown", lambda n, generate=False: (_ for _ in ()).throw(OSError()))
    out = tmp_path / "export"
    assert mutate.main(["export", str(out), "--name", "sources-1", "--area", "sources",
                        "--modules", "src/appkata_core/urls.py"]) == 0  # fmt: skip
    assert json.loads((out / "job.json").read_text()) == {"name": "sources-1", "area": "sources",
                                                          "modules": "src/appkata_core/urls.py"}  # fmt: skip
    assert (out / "src/appkata_core/urls.py.meta").exists() and (out / "scripts/areas.py.meta").exists()
    assert (out / "survivors.txt").read_text() == "# appkata_core.urls.x_f__mutmut_2\n"
    assert (out / "mutmut.log").read_text() == "log\n"
    # after a summary, its survivors.txt is the one kept
    (work / "survivors.txt").write_text("# from the summary\n")
    assert mutate.main(["export", str(out), "--name", "sources-1", "--area", "sources", "--modules", "x"]) == 0
    assert (out / "survivors.txt").read_text() == "# from the summary\n"


def test_check_runs_one_change_against_one_test_file(work, monkeypatch, capsys):
    (work / "copy" / "mutants" / "tests").mkdir()
    ran = {}

    def fake_run(cmd, cwd, env):
        ran.update(cmd=cmd, cwd=cwd, env=env)
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(mutate.subprocess, "run", fake_run)
    assert mutate.main(["check", "appkata_core.urls.x_parse__mutmut_2", "test_mutate.py"]) == 0
    assert "caught" in capsys.readouterr().out
    assert ran["env"]["MUTANT_UNDER_TEST"] == "appkata_core.urls.x_parse__mutmut_2"
    assert "tests/test_mutate.py" in ran["cmd"] and ran["cwd"] == work / "copy" / "mutants"
    assert (work / "copy" / "mutants" / "tests" / "test_mutate.py").exists()     # the test as it is now


def test_record_and_gather_write_each_areas_baseline_of_one_commit(work, tmp_path, monkeypatch):
    d, _ = job(tmp_path, "windows-1", "windows", ["src/appkata_core/windows.py"], {"src/appkata_core/windows.py": [1]})
    got = {}
    monkeypatch.setattr(mutate, "write_baselines", lambda dirs, made, commit, repo: got.update(
        dirs=dirs, made=made, commit=commit, repo=repo) or 0)
    monkeypatch.setattr(mutate, "_git", lambda *a: "c0ffee")
    assert mutate.main(["record", "--from", str(d)]) == 0
    assert got["made"] == {"repo": None, "runs": [], "commit": "c0ffee", "mutmut": mutate.mutmut_pin()}
    assert got["dirs"] == [d]

    monkeypatch.setattr(mutate, "downloaded", lambda run_id, repo: [d])
    heads = {"1": "a", "2": "a", "3": "b"}
    monkeypatch.setattr(mutate.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, stdout=heads[cmd[3]] + "\n"))
    assert mutate.main(["gather", "1", "2"]) == 0
    assert got["made"] == {"repo": mutate.REPO, "runs": [1, 2], "commit": "a", "mutmut": mutate.mutmut_pin()}
    assert got["dirs"] == [d, d] and got["repo"] == mutate.REPO
    assert mutate.main(["gather", "1", "3"]) == 1        # two commits don't add up
    # a fork's run, recorded without the fork's name, as a commit of this repository with its code
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: "same" if commit in ("a", "c0ffee") else "other")
    assert mutate.main(["gather", "1", "--repo", "someone/AppKata", "--same-as", "HEAD"]) == 0
    assert got["made"] == {"repo": "a fork", "runs": [1], "commit": "c0ffee", "mutmut": mutate.mutmut_pin()}
    assert got["repo"] == mutate.REPO
    # runs of two such commits, each with the code of the one recorded (a run resumed after a fix)
    heads["3"] = "a2"
    monkeypatch.setattr(mutate, "blob_at", lambda commit, rel, repo: "same" if commit in ("a", "a2", "c0ffee") else "x")
    assert mutate.main(["gather", "1", "3", "--repo", "someone/AppKata", "--same-as", "HEAD"]) == 0
    assert got["made"]["runs"] == [1, 3] and got["made"]["commit"] == "c0ffee"
    monkeypatch.setattr(mutate, "_git", lambda *a: "beef")
    assert mutate.main(["gather", "1", "--repo", "someone/AppKata", "--same-as", "HEAD"]) == 1


def test_a_runs_artifacts_are_downloaded_once(work, monkeypatch):
    calls = []

    def fake_run(cmd, check):
        calls.append(cmd)
        dest = __import__("pathlib").Path(cmd[cmd.index("-D") + 1])
        (dest / "mutation-store-1").mkdir(parents=True)
        (dest / "mutation-store-1" / "job.json").write_text("{}")

    monkeypatch.setattr(mutate.subprocess, "run", fake_run)
    first = mutate.downloaded("7", "o/r")
    assert [p.name for p in first] == ["mutation-store-1"]
    assert mutate.downloaded("7", "o/r") == first and len(calls) == 1
    assert calls[0][:4] == ["gh", "run", "download", "7"] and "o/r" in calls[0]


def test_the_watcher_finds_no_run_when_none_is_running(work):
    assert mutate._run_pids() == [] and mutate._workers() == {} and mutate._pss_gb() == 0.0


def test_a_run_goes_on_from_an_earlier_ones_outcomes(work, tmp_path):
    earlier = tmp_path / "earlier"
    meta(earlier, "src/appkata_core/urls.py", [1, 0, None])
    meta(earlier, "scripts/areas.py", [None])
    assert mutate.resume(earlier) == 2
    assert mutate.codes(work / "copy" / "mutants") == mutate.codes(earlier)
    # a change whose test run couldn't start has no outcome to carry (#1072): mutmut runs it again, and the rest of
    # what mutmut keeps of a file (each function's hash, by which it keeps an outcome) is carried as it was
    names = meta(earlier, "src/appkata_core/urls.py", [1, 255, 0, 255])
    path = earlier / "src/appkata_core/urls.py.meta"
    path.write_text(json.dumps({**json.loads(path.read_text()), "hash_by_function_name": {"x_f": "h"}}))
    assert mutate.resume(earlier) == 2
    carried = json.loads((work / "copy" / "mutants" / "src/appkata_core/urls.py.meta").read_text())
    assert carried["exit_code_by_key"] == dict(zip(names, [1, None, 0, None])) and carried["hash_by_function_name"] == {"x_f": "h"}
    assert carried["estimated_durations_by_key"] == {}


def test_a_test_failing_in_the_copy_is_named_with_its_traceback_and_kind():
    out = ["....F", "=== short test summary info ===",
           "FAILED tests/test_field_test_plan.py::test_the_plan - AttributeError: 'Constant' object has no attribute 'elts'",
           "1 failed, 206 passed", "ERROR tests/test_x.py::test_y",
           "FAILED tests/test_field_test_plan.py::test_the_plan"]  # fmt: skip
    assert mutate.failed_tests(out) == ["tests/test_field_test_plan.py::test_the_plan", "tests/test_x.py::test_y"]
    assert mutate.failed_tests(["1 passed"]) == []
    shown = ["....F", "=== FAILURES ===", "___ test_the_plan ___", "tests/x.py:84: in _script",
             "    exposure = tuple(e.value for e in node.args[2].elts)",
             "E   AttributeError: 'Constant' object has no attribute 'elts'", "",
             "=== short test summary info ===", "FAILED tests/x.py::test_the_plan"]  # fmt: skip
    trace = mutate.short_trace(shown)
    assert trace.splitlines()[0] == "tests/x.py:84: in _script" and trace.endswith("no attribute 'elts'")
    assert len(mutate.short_trace(["___ t ___", *[f"line {i}" for i in range(50)]]).splitlines()) == mutate.TRACE_LINES
    assert mutate.kind_of(trace) == "reads the mutated source"
    assert mutate.kind_of("fatal: pathspec 'docs/x' is beyond a symbolic link") == "git or links in the copy"
    assert mutate.kind_of("E   subprocess.CalledProcessError: ... returned 1") == "leaks into processes tests start"
    assert mutate.kind_of("E   assert 1 == 2") == mutate.UNKNOWN


def test_a_dropped_tests_unfit_entry_is_printed_unless_unfit_has_it(capsys):
    unfit = next(iter(mutate.UNFIT))
    dropped = {"tests/test_x.py::test_y": {"kind": "reads the mutated source", "trace": "..."}, unfit: {"kind": "x"}}
    assert mutate.unfit_entries(dropped) == ['    "tests/test_x.py::test_y": "reads the mutated source: <why, in a line>",']
    mutate.print_unfit(dropped)
    assert '"tests/test_x.py::test_y"' in capsys.readouterr().out
    mutate.print_unfit({})
    assert capsys.readouterr().out == ""
    # an earlier run kept a line, or the summary's own
    assert mutate.as_kept("FAILED tests/test_x.py::test_y") == {"kind": mutate.UNKNOWN, "trace": ""}
    assert mutate.as_kept("AttributeError: 'Constant' object has no attribute 'elts'")["kind"] == "reads the mutated source"


def test_a_test_failing_on_the_checkout_too_stops_the_run_and_one_failing_in_the_copy_only_is_dropped(work, monkeypatch, capsys):
    passes = {"tests/test_a.py::test_copy": True, "tests/test_b.py::test_real": False}
    rounds = iter([["tests/test_a.py::test_copy"], ["tests/test_b.py::test_real"]])
    monkeypatch.setattr(mutate, "modules", lambda: {"src/appkata_core/urls.py": ("sources", 10)})
    for name in ("make_copy", "link_mutmut", "configure"):
        monkeypatch.setattr(mutate, name, lambda *a, **k: None)
    monkeypatch.setattr(mutate, "tests", lambda: ["tests/test_a.py"])
    monkeypatch.setattr(mutate, "summary", lambda _a: 0)

    def mutmut_fails(args):
        (work / "mutmut.log").write_text("failed to collect stats. runner returned 1\n")
        return 1, False

    monkeypatch.setattr(mutate, "mutmut", mutmut_fails)
    monkeypatch.setattr(mutate, "first_failure", lambda selected, dropped: (next(rounds), "FAILED"))
    monkeypatch.setattr(mutate, "passes_as_written", lambda t: passes[t])
    monkeypatch.setattr(mutate, "traceback_of", lambda t: "E   AttributeError: 'Constant' object has no attribute 'elts'")
    assert mutate.main(["run", "src/appkata_core/urls.py"]) == 3
    out = capsys.readouterr().out
    assert "left out of this run" in out and "a real failure" in out and "tests/test_b.py::test_real" in out
    kept = json.loads((work / mutate.DROPPED_FILE).read_text())
    assert kept == {"tests/test_a.py::test_copy": {"kind": "reads the mutated source",
                                                  "trace": "E   AttributeError: 'Constant' object has no attribute 'elts'"}}


# #1057's trial on d815afc (run 52868008730): mutmut's first pass failed, pytest on the copy named three tests, which
# were left out; the pass failed again ten minutes in, and pytest on the copy then passed every test, so the run
# ended on "failed to collect stats" with no test named, 23 minutes of pytest later. How it slipped past: the run
# took a failure of mutmut's pass to be one pytest's own run on the copy shows too, and every one had been. The
# class is a failure only mutmut's own session has (or one that comes now and then), which only mutmut's log can
# name, and only when told to keep its pytest runs. So the pass is run once more, told so, and what its log names
# is left out as the others are, with its own kind.
def first_passes(work, monkeypatch, logs, copy_fails=()):
    """`run` over a made-up module whose mutmut leaves these logs in turn, a failed first pass where a log says
    so; pytest on the copy fails `copy_fails`. How each mutmut was configured (its debug, the tests left out), and
    how the run ended."""
    configured, logs = [], iter(logs)
    monkeypatch.setattr(mutate, "modules", lambda: {"src/appkata_core/urls.py": ("sources", 10)})
    for name in ("make_copy", "link_mutmut"):
        monkeypatch.setattr(mutate, name, lambda *a, **k: None)
    monkeypatch.setattr(mutate, "configure", lambda m, selected, debug, dropped: configured.append((debug, sorted(dropped))))
    monkeypatch.setattr(mutate, "tests", lambda: ["tests/test_a.py"])
    monkeypatch.setattr(mutate, "summary", lambda _a: 0)
    first_passes.asked_of_the_copy = asked = []
    monkeypatch.setattr(mutate, "first_failure", lambda selected, dropped: asked.append(sorted(dropped)) or (
        [t for t in copy_fails if t not in dropped], "pytest's summary"))
    monkeypatch.setattr(mutate, "passes_as_written", lambda t: True)
    monkeypatch.setattr(mutate, "traceback_of", lambda t: "E   assert 1 == 2")

    def mutmut(args):
        text = next(logs)
        (work / "mutmut.log").write_text(text)
        return (1 if mutate.FIRST_PASS_FAILED.search(text) else 0), False

    monkeypatch.setattr(mutate, "mutmut", mutmut)
    return configured, mutate.main(["run", "src/appkata_core/urls.py"])


QUIET = "⠋ Running stats\r⠙ Running stats\nfailed to collect stats. runner returned 1\n"
NAMED = ("⠋ Running stats\rtests/test_a.py::test_x PASSED [ 40%]\ntests/test_b.py::test_y[a bus that never answers] FAILED [ 41%]\n"
         "failed to collect stats. runner returned 1\n")
WENT_ON = "tests/test_a.py::test_x PASSED [  0%]\n    done\ntests/test_a.py::test_x FAILED [  0%]\n    done\nRunning mutation testing\n"


def test_a_test_that_fails_only_in_mutmuts_own_first_pass_is_named_from_its_log_and_left_out(work, monkeypatch, capsys):
    only_there = "tests/test_b.py::test_y[a bus that never answers]"
    assert mutate.failed_in_first_pass(NAMED) == [only_there] and mutate.failed_in_first_pass(QUIET) == []
    assert mutate.failed_in_first_pass(WENT_ON) == []          # (the pass mutmut makes every test fail in, of a run that went on)
    # the pass fails, pytest on the copy fails nothing: once more with its pytest runs in its log, which names the test;
    # it passes on the checkout, so it is left out, and the run goes on as it was asked to (no debug of its own)
    configured, ended = first_passes(work, monkeypatch, [QUIET, NAMED, WENT_ON])
    out = capsys.readouterr().out
    assert ended == 0 and configured == [(False, []), (True, []), (False, [only_there])]
    assert first_passes.asked_of_the_copy == [[]]              # pytest's own pass over the copy is made once: the pass that names isn't asked of it again
    assert "no test fails in pytest's own run on the copy; mutmut's first pass once more, with its pytest runs in its log:" in out
    assert f"failing in mutmut's own first pass, and not in pytest's on the copy: {only_there}" in out
    kept = json.loads((work / mutate.DROPPED_FILE).read_text())
    assert kept == {only_there: {"kind": "in mutmut's own pass only", "trace": mutate.IN_MUTMUTS_PASS_TRACE}}
    assert mutate.unfit_entries(kept) == [f'    "{only_there}": "in mutmut\'s own pass only: <why, in a line>",']
    # after the tests the copy itself fails were left out, as on d815afc: the same road
    in_copy = "tests/test_core.py::test_reads_the_source"
    configured, ended = first_passes(work, monkeypatch, [QUIET, QUIET, NAMED, WENT_ON], copy_fails=[in_copy])
    assert ended == 0 and configured == [(False, []), (False, [in_copy]), (True, [in_copy]), (False, sorted([in_copy, only_there]))]
    kinds = {t: why["kind"] for t, why in json.loads((work / mutate.DROPPED_FILE).read_text()).items()}
    assert kinds == {in_copy: "unknown", only_there: "in mutmut's own pass only"}
    capsys.readouterr()
    # a failure that doesn't come again: the run goes on, and says that what failed wasn't named
    configured, ended = first_passes(work, monkeypatch, [QUIET, WENT_ON])
    out = capsys.readouterr().out
    assert ended == 0 and configured == [(False, []), (True, [])] and "fails only now and then, and wasn't named" in out
    # one its log doesn't name: the run ends failed, saying so, as it did with no word
    configured, ended = first_passes(work, monkeypatch, [QUIET, QUIET])
    out = capsys.readouterr().out
    assert ended == 1 and configured == [(False, []), (True, [])] and "mutmut's log names no test that failed in its first pass" in out
    # one that fails on the checkout too is a real failure, whoever named it
    monkeypatch.setattr(mutate, "passes_as_written", lambda t: False)
    logs = iter([QUIET, NAMED])
    monkeypatch.setattr(mutate, "mutmut", lambda args: ((work / "mutmut.log").write_text(next(logs)), (1, False))[1])
    assert mutate.main(["run", "src/appkata_core/urls.py"]) == 3 and "a real failure" in capsys.readouterr().out


# The three tests that trial left out, as every run since they were written had to: each reads every module of
# src/ for what its source says (what it imports, which patterns it gives `re`), and read it from the folder the
# test file is in, which in a run is the copy. There the module being mutated is mutmut's file: it imports mutmut,
# which AppKata doesn't, and holds every change at once, where a call of `re` with its pattern replaced is no longer
# the code's own. So each failed in every run of any module, cost the run pytest's whole pass to find, and would have
# stood in every baseline as a test left out. They read the code as written (tests/written.py), as the other
# tests that read source do. Held on a stand-in for a copy: a root whose module is such a file.
def test_the_tests_that_read_every_module_of_src_read_it_as_written_so_a_run_keeps_them(tmp_path, monkeypatch):
    import test_core
    import test_pinned_inputs
    import written

    copy = tmp_path / "copy"
    (copy / "src" / "appkata_core").mkdir(parents=True)
    (copy / "src" / "appkata_core" / "versions.py").write_text(
        "from mutmut.mutation.trampoline import wrap_in_trampoline as _mutmut_mutated, MutantDict\nimport re\n\n\n"
        "def x_key__mutmut_1(name):\n    return re.sub(None, '', name)\n")
    monkeypatch.setenv("APPKATA_WRITTEN_ROOT", os.path.abspath(written.root()))       # as a run names the checkout
    for module in (test_core, test_pinned_inputs):
        monkeypatch.setattr(module, "ROOT", str(copy))
    assert test_pinned_inputs._imported() == set(test_pinned_inputs.IMPORTED)         # no mutmut among them
    test_pinned_inputs.test_appkatas_core_loads_on_the_standard_library_alone()
    test_core.test_no_pattern_from_outside_runs_on_pythons_re()
    # ...and the stand-in is one they would fail on: read from the copy, it imports mutmut and gives `re` what isn't its own
    monkeypatch.setenv("APPKATA_WRITTEN_ROOT", str(copy))
    assert test_pinned_inputs._imported() == {"mutmut"}
    with pytest.raises(AssertionError, match="imported as the module loads"):
        test_pinned_inputs.test_appkatas_core_loads_on_the_standard_library_alone()
    with pytest.raises(AssertionError, match="a pattern that isn't the code's own"):
        test_core.test_no_pattern_from_outside_runs_on_pythons_re()


def a_run(work, monkeypatch, codes):
    """`run` over a made-up module whose mutmut ends well, leaving these exit codes."""
    monkeypatch.setattr(mutate, "modules", lambda: {"src/appkata_core/urls.py": ("sources", 10)})
    for name in ("make_copy", "link_mutmut", "configure"):
        monkeypatch.setattr(mutate, name, lambda *a, **k: None)
    monkeypatch.setattr(mutate, "tests", lambda: ["tests/test_a.py"])
    monkeypatch.setattr(mutate, "shown", lambda n, generate=False: dict.fromkeys(n, ""))

    def mutmut_ends_well(args):
        (work / "mutmut.log").write_text("Running mutation testing\n")
        for fn, cs in codes.items():
            meta(work / "copy" / "mutants", f"src/appkata_core/{fn}.py", cs, name=fn)
        return 0, False

    monkeypatch.setattr(mutate, "mutmut", mutmut_ends_well)
    return mutate.main(["run", "src/appkata_core/urls.py"])


def test_a_run_with_any_change_whose_test_run_couldnt_start_ends_failed_and_says_so(work, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(mutate, "why_unstarted", lambda fn: asked.append(fn) or "pytest refuses them: ERROR: not found")
    many = 20
    assert a_run(work, monkeypatch, {"urls": [255] * many, "http": [1, 0, 36, 255]}) == mutate.UNSTARTED_EXIT == 4
    out = capsys.readouterr().out
    assert f"{many + 1} changes' test runs couldn't start (mutmut's exit 255)" in out
    assert f"{many:5} of {many:5}  appkata_core.urls.x_urls: every change" in out
    assert "    1 of     4  appkata_core.http.x_http: change 4" in out
    assert asked == ["appkata_core.urls.x_urls"] and "pytest refuses them: ERROR: not found" in out     # of the function with the most
    assert out.index("survivors by function") < out.index("couldn't start")           # after the summary: the log's last lines
    # they aren't in the summary's timeouts, nor caught: the table's columns are killed, timeout, ..., not run
    assert re.search(rf"src/appkata_core/urls\.py\s+0\s+0\s+0\s+0\s+0\s+{many}\n", out)
    # one alone is enough (the limit this test holds: one or more): the run went to its end, kept every outcome
    # in its summary, then ends failed naming the change
    assert a_run(work, monkeypatch, {"urls": [1, 1, 255], "http": [1, 0, 36]}) == 4
    out = capsys.readouterr().out
    assert "1 change's test run couldn't start (mutmut's exit 255)" in out and len(asked) == 2
    assert "    1 of     3  appkata_core.urls.x_urls: change 3" in out
    assert re.search(r"src/appkata_core/urls\.py\s+2\s+0\s+0\s+0\s+0\s+1\n", out)
    assert re.search(r"src/appkata_core/http\.py\s+1\s+1\s+1\s+0\s+0\s+0\n", out)
    # none: the run ends as it did, and says nothing of them; a change a stopped job left (no code) isn't one
    assert a_run(work, monkeypatch, {"urls": [1, 0, 36, None], "http": [1, 0, 36]}) == 0
    assert "couldn't start" not in capsys.readouterr().out and len(asked) == 2
    # a run its watcher stopped is that, whatever it left
    monkeypatch.setattr(mutate, "mutmut", lambda args: (-15, True))
    assert mutate.main(["run", "src/appkata_core/urls.py"]) == 1


def test_pytest_is_asked_why_a_functions_tests_cant_start_by_the_ids_the_first_pass_noted(work, monkeypatch):
    fn = "appkata_core.urls.x_parse"
    assert "aren't in mutmut's notes" in mutate.why_unstarted(fn)               # no first pass kept
    ids = ["tests/test_core.py::test_b[4242]", "tests/test_core.py::test_a"]
    (work / "copy" / "mutants" / "mutmut-stats.json").write_text(json.dumps({"tests_by_mangled_function_name": {fn: ids}}))
    seen = {}

    def pytest_says(code, text):
        def run(cmd, cwd, env, **k):
            seen.update(cmd=cmd, cwd=cwd, env=env, listed=(work / "unstarted-tests.txt").read_text())
            return subprocess.CompletedProcess(cmd, code, stdout=text, stderr="")
        monkeypatch.setattr(mutate.subprocess, "run", run)

    pytest_says(4, "\nno tests collected in 0.01s\nERROR: not found: /w/tests/test_core.py::test_b[4242]\n(no match in any of [<Module test_core.py>])\n")
    why = mutate.why_unstarted(fn)
    assert "given the 2 tests of appkata_core.urls.x_parse" in why and "refuses them (its exit 4)" in why
    assert "  ERROR: not found: /w/tests/test_core.py::test_b[4242]" in why and "isn't the same in every process" in why
    # asked as a change's run asks: in the copy, with the plugin, no change in effect, the ids from a file
    assert seen["cwd"] == work / "copy" / "mutants" and seen["env"]["MUTANT_UNDER_TEST"] == ""
    assert seen["listed"] == "tests/test_core.py::test_a\ntests/test_core.py::test_b[4242]\n"
    assert seen["cmd"][-1] == f"@{work / 'unstarted-tests.txt'}" and "scripts.mutate_plugin" in seen["cmd"] and "--collect-only" in seen["cmd"]
    pytest_says(0, "2 tests collected\n")
    assert "finds them when asked afresh (its exit 0)" in mutate.why_unstarted(fn)


def test_passes_as_written_runs_the_test_on_the_checkout(monkeypatch):
    seen = {}
    monkeypatch.setattr(mutate.subprocess, "run", lambda cmd, cwd, env, **k: seen.update(cmd=cmd, cwd=cwd, env=env)
                        or subprocess.CompletedProcess(cmd, 0))  # fmt: skip
    monkeypatch.setenv("MUTANT_UNDER_TEST", "stats")
    assert mutate.passes_as_written("tests/test_x.py::test_y")
    assert seen["cwd"] == mutate.ROOT and "MUTANT_UNDER_TEST" not in seen["env"] and seen["cmd"][-1] == "tests/test_x.py::test_y"


def test_a_dropped_test_is_deselected_and_kept_in_the_baseline(tmp_path, monkeypatch):
    text = mutate.settings([], [], "", dropped={"tests/test_x.py::test_y": {"kind": "unknown", "trace": "why"}})
    assert '"--deselect", "tests/test_x.py::test_y"' in text
    monkeypatch.setattr(mutate, "source", lambda blob: "")
    d, _ = job(tmp_path, "store-1", "store", ["src/appkata_core/db.py"], {"src/appkata_core/db.py": [1]})
    j = json.loads((d / "job.json").read_text())
    (d / "job.json").write_text(json.dumps({**j, "dropped": {"tests/test_x.py::test_y": "why"}}))
    record = mutate.baseline("store", [d], {}, {"src/appkata_core/db.py": "b"})
    assert record["dropped"] == {"tests/test_x.py::test_y": {"kind": "unknown", "trace": "why"}}


# --- inside a run (mutate_plugin) ----------------------------------------------------------------

_pspec = importlib.util.spec_from_file_location("appkata_mutate_plugin", os.path.join(ROOT, "scripts", "mutate_plugin.py"))
plugin = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(plugin)


def test_a_script_runs_under_the_name_mutmut_gives_it_whatever_it_is_imported_as(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    (scripts / "sandbox").mkdir(parents=True)
    (scripts / "sandbox" / "probe.py").write_text("def where():\n    return __name__\n")
    monkeypatch.setattr(plugin, "SCRIPTS", str(scripts))
    assert plugin.canonical(scripts / "sandbox" / "probe.py") == "scripts.sandbox.probe"
    assert plugin.canonical(tmp_path / "other.py") is None
    from importlib.machinery import SourceFileLoader

    # undone after; Python's own, also where mutmut's session (this plugin) has named it already
    current = SourceFileLoader.exec_module
    monkeypatch.setattr(SourceFileLoader, "exec_module", getattr(current, "original", current))
    plugin._named_as_mutmut_names_it()
    plugin._named_as_mutmut_names_it()                     # once only
    spec = importlib.util.spec_from_file_location("some_test_name", scripts / "sandbox" / "probe.py")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        assert module.__name__ == "some_test_name"        # the module keeps the name it was imported by
        assert module.where.__module__ == "scripts.sandbox.probe"     # the name its functions were made under
    finally:
        sys.modules.pop("scripts.sandbox.probe", None)


# #1057's trial on d815afc, the test its second first pass failed on and didn't name:
# tests/test_install_review.py::test_once_appkata_has_started_a_command_it_runs_to_its_end_is_given_the_users_environment,
# which starts a Python and holds every name of its environment to this process's. The run's usercustomize set
# MUTANT_UNDER_TEST back to "" in every Python a test starts during the first pass, so the started one had "" where
# the test's process had "stats". How it slipped past, and the class: USERCUSTOMIZE's comment. A started Python
# keeps the environment it was given, and is given settings of mutmut's that ask nothing of where it runs; the
# trial's own test holds both with the real mutmut, and this holds what the file does, with a stand-in for it.
def test_a_python_a_test_starts_in_the_first_pass_keeps_its_environment_and_is_given_settings_of_its_own(tmp_path):
    (tmp_path / "mutmut").mkdir()
    (tmp_path / "mutmut" / "__init__.py").write_text("")
    (tmp_path / "mutmut" / "configuration.py").write_text("_config = None\n\n\ndef config():\n    return _config\n")
    asks = ("import json, sys\nloaded = 'mutmut.configuration' in sys.modules\nimport mutmut.configuration as c\n"
            "given = c.config()\nprint(json.dumps([os.environ['MUTANT_UNDER_TEST'], loaded, given and vars(given)]))\n")
    for value, settings in (("stats", {"max_stack_depth": -1, "resolved_mutated_source_paths": [], "track_dependencies": False}),
                            ("appkata_core.urls.x_parse__mutmut_1", None), ("fail", None), ("", None)):
        env = {**os.environ, "MUTANT_UNDER_TEST": value, "PYTHONPATH": str(tmp_path)}
        r = subprocess.run([sys.executable, "-c", mutate.USERCUSTOMIZE + asks], env=env, capture_output=True, text=True, check=True)
        # the name as it was given, whatever it is; mutmut's settings only in the first pass, and mutmut not loaded otherwise
        assert json.loads(r.stdout) == [value, value == "stats", settings], (value, r.stdout)
    assert 'os.environ["MUTANT_UNDER_TEST"] =' not in mutate.USERCUSTOMIZE and "os.environ[" not in mutate.USERCUSTOMIZE.replace("os.environ.get", "")


# --- stale ------------------------------------------------------------------------------------------


def test_a_blob_is_gits_name_for_the_content(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("X = 1\n")
    assert mutate.blob(f) == "96766802bd555f14ace322a7f376c4551f1bf5b7"          # `git hash-object` of the same file


def test_stale_names_the_modules_changed_since_their_latest_record_and_those_none_covers(tmp_path, capsys):
    root, records = tmp_path / "repo", tmp_path / "records"
    for rel, text in (("src/appkata_core/urls.py", "U = 1\n"), ("src/appkata_core/http.py", "H = 1\n"),
                      ("src/appkata_core/review.py", "R = 1\n")):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    records.mkdir()
    same = mutate.blob(root / "src/appkata_core/urls.py")

    def keep(name, files):
        (records / name).write_text(json.dumps({"files": {rel: {"content": c} for rel, c in files.items()}}))

    keep("baseline-sources.json", {"src/appkata_core/urls.py": same, "src/appkata_core/http.py": "old"})
    found = mutate.stale_modules(root, records)
    assert {(f["module"], f["state"], f["record"]) for f in found} == {
        ("src/appkata_core/http.py", "changed since", "baseline-sources.json"),
        ("src/appkata_core/review.py", "no record", None)}
    # a settled record (<area>.json) is an area's latest, over its baseline
    keep("sources.json", {"src/appkata_core/urls.py": same, "src/appkata_core/http.py": mutate.blob(root / "src/appkata_core/http.py")})
    assert [f["module"] for f in mutate.stale_modules(root, records)] == ["src/appkata_core/review.py"]
    keep("trust.json", {"src/appkata_core/review.py": mutate.blob(root / "src/appkata_core/review.py")})
    assert mutate.stale_modules(root, records) == []


def test_stale_prints_each_module_and_what_holds_its_counts(monkeypatch, capsys):
    monkeypatch.setattr(mutate, "stale_modules", lambda: [
        {"area": "scripts", "module": "scripts/areas.py", "state": "changed since", "record": "baseline-scripts.json"},
        {"area": "scripts", "module": "scripts/hardening.py", "state": "no record", "record": "baseline-scripts.json"},
        {"area": "qmlx", "module": "x.py", "state": "no record", "record": None}])
    assert mutate.main(["stale"]) == 0
    out = capsys.readouterr().out
    assert "changed since baseline-scripts.json's run" in out
    assert "in no record (baseline-scripts.json doesn't hold it)" in out and out.count("in no record") == 2
    assert "3 modules, in 2 areas" in out
    monkeypatch.setattr(mutate, "stale_modules", lambda: [])
    mutate.main(["stale"])
    assert "every module is as its latest record mutated it" in capsys.readouterr().out


# --- a survivor's change made again -----------------------------------------------------------------


def test_a_survivor_no_job_showed_is_found_and_made_again_from_its_modules_recorded_code(tmp_path, work, monkeypatch):
    diff = "# appkata_core.urls.x_parse__mutmut_2\n def parse(x):\n-    return x + 1\n+    return x - 1\n"
    d, keys = job(tmp_path, "sources-1", "sources", ["src/appkata_core/urls.py"],
                  {"src/appkata_core/urls.py": [0, 0]}, diff + "# appkata_core.urls.x_parse__mutmut_1\n")  # fmt: skip
    assert mutate.unshown([d]) == {"appkata_core.urls.x_parse__mutmut_1": "src/appkata_core/urls.py"}
    monkeypatch.setattr(mutate, "source", lambda blob: f"def parse(x):  # {blob}\n    return x + 1\n")
    monkeypatch.setattr(mutate.importlib.util, "find_spec", lambda name: None)
    ran = []

    def container(cmd, check):
        ran.append(cmd)
        asked = json.loads((work / "remake-in.json").read_text())
        assert asked == {"names": {"appkata_core.urls.x_parse__mutmut_1": "src/appkata_core/urls.py"},
                         "sources": {"src/appkata_core/urls.py": "def parse(x):  # b1\n    return x + 1\n"}}
        (work / "remake-out.json").write_text(json.dumps({"appkata_core.urls.x_parse__mutmut_1": ["-a", "+b"]}))

    monkeypatch.setattr(mutate.subprocess, "run", container)
    got = mutate.remade(mutate.unshown([d]), {"src/appkata_core/urls.py": "b1"})
    assert got == {"appkata_core.urls.x_parse__mutmut_1": ["-a", "+b"]}
    assert ran[0][1].endswith("scripts/test-mutate.sh") and ran[0][2:] == ["remake", "/work/remake-in.json", "/work/remake-out.json"]
    entries = mutate.survivor_entries([d], {"src/appkata_core/urls.py": "b1"}, got)
    assert {e["name"]: (e["removed"], e["added"]) for e in entries}["appkata_core.urls.x_parse__mutmut_1"] == (["a"], ["b"])
    assert mutate.remade({"x": "src/nowhere.py"}, {}) == {}


def test_remake_makes_the_copy_of_the_modules_asked_and_keeps_the_diffs_lines(work, tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(mutate, "make_copy", lambda: made.append("copy"))
    monkeypatch.setattr(mutate, "link_mutmut", lambda: made.append("link"))
    monkeypatch.setattr(mutate, "configure", lambda mutate_, selected: made.append(("configure", mutate_)))
    monkeypatch.setattr(mutate, "shown", lambda names, generate, sources: {
        "a__mutmut_1": "--- f\n+++ f\n@@ -1 +1 @@\n-x\n+y", "a__mutmut_2": ""})
    inp, out = tmp_path / "in.json", tmp_path / "out.json"
    inp.write_text(json.dumps({"names": {"a__mutmut_1": "scripts/a.py", "a__mutmut_2": "scripts/a.py"},
                               "sources": {"scripts/a.py": "def a(): pass\n"}}))  # fmt: skip
    assert mutate.main(["remake", str(inp), str(out)]) == 0
    assert made == ["copy", "link", ("configure", ["scripts/a.py"])]
    assert json.loads(out.read_text()) == {"a__mutmut_1": ["-x", "+y"]}


def test_own_diff_reads_a_change_whose_functions_name_holds_mutmuts_marker(tmp_path):
    mutated = tmp_path / "m.py"
    mutated.write_text(
        "def x__mutmut_pids__mutmut_orig(a):\n    return a + 1\n\n"
        "def x__mutmut_pids__mutmut_2(a):\n    return a - 1\n\n"
        "class K:\n    def xǁKǁget__mutmut_orig(self):\n        return 1\n    def xǁKǁget__mutmut_1(self):\n        return 2\n")
    lines = mutate.hunk(plugin.own_diff("scripts.mutate.x__mutmut_pids__mutmut_2", str(mutated)))
    assert lines == [" def _mutmut_pids(a):", "-    return a + 1", "+    return a - 1"]
    assert mutate.hunk(plugin.own_diff("m.xǁKǁget__mutmut_1", str(mutated))) == [" def get(self):", "-    return 1", "+    return 2"]
    assert plugin.own_diff("m.x_gone__mutmut_1", str(mutated)) == ""
    assert plugin.own_diff("m.x_gone__mutmut_1", str(tmp_path / "none.py")) == ""


def test_an_areas_record_names_the_runs_that_ran_its_jobs(tmp_path):
    a, b = tmp_path / "o_r-1" / "mutation-store-1", tmp_path / "o_r-2" / "mutation-trust-1"
    made = {"repo": "a fork", "runs": [1, 2], "commit": "c"}
    assert mutate.made_by(made, [a]) == {**made, "runs": [1]}
    assert mutate.made_by(made, [a, b])["runs"] == [1, 2]
    assert mutate.made_by({"runs": []}, [a]) == {"runs": []}
