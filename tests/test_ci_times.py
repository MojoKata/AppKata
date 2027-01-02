"""scripts/ci_times.py, the check on CI's times: CI's time without waits within its budget (a
failure), by the workflow's own `needs` and the jobs GitHub's API lists; tier 1's parts within theirs
and within SPREAD of each other (warnings)."""

import importlib.util
import os

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_spec = importlib.util.spec_from_file_location("ci_times", os.path.join(ROOT, "scripts", "ci_times.py"))
ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ct)

# a workflow of ci.yml's shape: a chain through a matrix's parts and coverage, and jobs beside it
FLOW = """\
name: CI
jobs:
  changes:
    runs-on: ubuntu-24.04
  tier1:
    name: tier1 ${{ matrix.part }} of 3
    needs: [changes]
    strategy:
      fail-fast: false
      matrix:
        part: [1, 2, 3]
    steps:
      - uses: actions/upload-artifact@v7
        with:
          name: durations-${{ matrix.part }}
  coverage:
    needs: [changes, tier1]     # the parts' data
  launcher:
    name: ${{ matrix.run }}
    needs: changes
    strategy:
      matrix:
        run: [launcher, launcher-lmde7]
  windows:
    needs: [changes]
  tour:
    needs: [changes]
  ci-times:
    needs: [changes, tier1, coverage, launcher, windows]
  ci:
    needs: [changes, tier1, coverage, launcher, windows]
    if: always()
  release:
    needs: [ci]
"""


def flow():
    return ct.workflow(FLOW)


def job(name, start, end, conclusion="success", created=None):
    return {"name": name, "started_at": f"2026-11-21T10:{start}Z", "completed_at": end and f"2026-11-21T10:{end}Z",
            "conclusion": conclusion, **({"created_at": f"2026-11-21T10:{created}Z"} if created else {})}


def a_run(**changed):
    """A run with no waits: every job starts as the jobs it needs end."""
    jobs = {"changes": ("00:00", "00:15"), "tier1 1 of 3": ("00:15", "04:15"), "tier1 2 of 3": ("00:15", "04:45"),
            "tier1 3 of 3": ("00:15", "04:30"), "launcher": ("00:15", "04:00"), "launcher-lmde7": ("00:15", "04:40"),
            "windows": ("00:15", "03:15"), "tour": ("00:15", "06:55"), "coverage": ("04:45", "05:11"),
            "ci": ("05:11", "05:16"), **changed}
    return [job(name, *times) for name, times in jobs.items()] + [job("release", "00:00", "00:00", "skipped")]


def test_the_workflow_is_read_for_each_jobs_needs_and_the_names_github_gives_its_jobs():
    found = flow()
    assert found["tier1"] == {"needs": ["changes"], "names": {"tier1 1 of 3", "tier1 2 of 3", "tier1 3 of 3"}}
    assert found["launcher"] == {"needs": ["changes"], "names": {"launcher", "launcher-lmde7"}}
    assert found["coverage"] == {"needs": ["changes", "tier1"], "names": {"coverage"}}       # a step's name is not the job's
    assert found["changes"] == {"needs": [], "names": {"changes"}}
    # a matrix with no name of its own is GitHub's "job (value)"
    unnamed = ct.workflow("jobs:\n  build:\n    strategy:\n      matrix:\n        os: [a, b]\n        py: ['3']\n")
    assert unnamed["build"]["names"] == {"build (a, 3)", "build (b, 3)"}
    # what it can't read is refused, never read as a job with no needs or a name no job has
    for text, said in ((FLOW.replace("    needs: [changes, tier1]     # the parts' data", "    needs:\n      - changes"), "a needs"),
                       (FLOW.replace("        part: [1, 2, 3]", "        include:\n          - part: 1"), "a matrix"),
                       (FLOW.replace("${{ matrix.part }} of 3", "${{ matrix.other }} of 3"), "a name"),
                       (FLOW.replace("    needs: [ci]", "    needs: [sign]"), "release needs sign, which is no job")):
        with pytest.raises(SystemExit, match=said):
            ct.workflow(text)


def test_the_real_workflow_is_the_one_read_and_its_chain_ends_at_ci():
    found = ct.workflow(ct.FLOW.read_text(encoding="utf-8"))
    assert ct.FLOW == ct.ROOT / ".github" / "workflows" / "ci.yml"
    assert found["ci"]["names"] == {"ci"} and "tier1 8 of 8" in found["tier1"]["names"]
    assert found["launcher"]["names"] == {"launcher", "launcher-lmde7"}
    assert found["channels"]["names"] == {"channels ubuntu", "channels ubuntu-pk", "channels mint"}
    # run 53220145145's times, as GitHub gave them: 5m42s, through the slowest part and coverage
    times = {"changes": 15, "tier1 4 of 8": 296, "tier1 8 of 8": 296, "tier1 1 of 8": 238, "coverage": 26, "ci": 5,
             "tour": 400, "site": 30, "windows": 182, "launcher-lmde7": 280, "ci-times": 11}
    total, path = ct.chain(times, found)
    assert total == 342 and [key for key, _, _ in path] == ["changes", "tier1", "coverage", "ci"]


def test_cis_time_is_the_chain_through_the_slowest_part_and_coverage_to_ci():
    lines, todo, warn = ct.report(a_run(), flow())
    assert todo == [] and warn == []
    # changes 15s, the slowest part 4m30s, coverage 26s, ci 5s; tour (6m40s) is beside the chain
    assert lines[0] == "CI's time without waits: 5m16s (at most 7m00s)"
    assert lines[1] == "  changes 0m15s → tier1 (tier1 2 of 3) 4m30s → coverage 0m26s → ci 0m05s"
    assert lines[2] == "measured: 5m16s from the run's start to ci's end, 0m00s of it waits for a runner"
    assert lines[3] == "jobs running at once: 7 at most"
    assert lines[4] == "run: 6m55s from the first job's start to the last one's end"
    assert lines[5].split() == ["6m40s", "tour"]
    assert "tier1: 3 parts, 4m00s to 4m30s, 1.12:1 (at most 1.4:1)" in lines
    assert not any("release" in line for line in lines)
    # the chain is the one that ends last: a launcher slower than the parts and coverage sets it
    lines = ct.report(a_run(**{"launcher-lmde7": ("00:15", "05:30"), "ci": ("05:30", "05:35")}), flow())[0]
    assert lines[:2] == ["CI's time without waits: 5m35s (at most 7m00s)",
                         "  changes 0m15s → launcher (launcher-lmde7) 5m15s → ci 0m05s"]


def test_a_jobs_wait_for_a_runner_is_not_in_the_figure_and_is_reported_beside_it():
    # part 2 waits 3 minutes for a runner, coverage 1, ci 40 seconds; the run began 2 seconds before its first job
    queued = a_run(**{"tier1 2 of 3": ("03:15", "07:45"), "coverage": ("08:45", "09:11"), "ci": ("09:51", "09:56")})
    queued[0]["created_at"] = "2026-11-21T09:59:58Z"
    lines, todo, warn = ct.report(queued, flow())
    assert todo == [] and warn == []
    assert lines[:2] == ["CI's time without waits: 5m16s (at most 7m00s)",
                         "  changes 0m15s → tier1 (tier1 2 of 3) 4m30s → coverage 0m26s → ci 0m05s"]
    assert lines[2] == "measured: 9m58s from the run's start to ci's end, 4m42s of it waits for a runner"
    assert lines[3] == "jobs running at once: 6 at most"        # part 2 started as windows ended, and isn't beside it


def test_past_the_budget_fails_with_the_chain_and_a_part_past_its_time_only_warns():
    assert (ct.BUDGET, ct.PART) == (7 * 60, 5 * 60)
    slow = a_run(**{"tier1 3 of 3": ("00:15", "06:35"), "coverage": ("06:35", "07:01"), "ci": ("07:01", "07:06")})
    lines, todo, warn = ct.report(slow, flow())
    assert todo == ["CI's time without waits is 7m06s, past the 7m00s budget: "
                    "changes 0m15s → tier1 (tier1 3 of 3) 6m20s → coverage 0m26s → ci 0m05s"]
    assert warn == ["tier1 3 of 3: 6m20s, past a part's 5m00s", "tier1: parts from 4m00s to 6m20s, more than 1.4:1"]
    assert any(line.endswith("tier1 3 of 3  ⚠ past a part's time") for line in lines)
    # at the budget it passes; a part past its 5 minutes alone is a warning, and a job that is no part has no such time
    at = a_run(**{"tier1 3 of 3": ("00:15", "06:29"), "coverage": ("06:29", "06:55"), "ci": ("06:55", "07:00"),
                  "windows": ("00:15", "06:00")})
    lines, todo, warn = ct.report(at, flow())
    assert lines[0] == "CI's time without waits: 7m00s (at most 7m00s)" and todo == []
    assert warn == ["tier1 3 of 3: 6m14s, past a part's 5m00s", "tier1: parts from 4m00s to 6m14s, more than 1.4:1"]


def test_a_job_still_running_is_left_out_and_ci_is_waited_for():
    running = [j for j in a_run() if j["name"] != "ci"] + [job("ci", "05:11", None, None), job("ci-times", "05:12", None, None)]
    lines, todo, warn = ct.report(running, flow())
    assert lines[:3] == ["CI's time without waits: 5m11s (at most 7m00s)",
                         "  changes 0m15s → tier1 (tier1 2 of 3) 4m30s → coverage 0m26s",
                         "ci hasn't ended: its own time isn't in the figure, and the waits aren't known"]
    assert todo == [] and not any("ci-times" in line for line in lines)
    # --wait asks again until ci has ended, and gives up at its deadline with what there is
    answers, slept, clock = [running, running, a_run()], [], [0]

    def sleep(s):
        slept.append(s)
        clock[0] += s

    got = ct.run_jobs("1", None, 60, flow(), fetch=lambda: answers.pop(0), sleep=sleep, now=lambda: clock[0])
    assert got == a_run() and slept == [10, 10] and answers == []
    slept.clear()
    assert ct.run_jobs("1", None, 25, flow(), fetch=lambda: running, sleep=sleep, now=lambda: clock[0]) == running
    assert slept == [10, 10, 10]
    slept.clear()
    assert ct.run_jobs("1", None, 0, flow(), fetch=lambda: running, sleep=sleep, now=lambda: clock[0]) == running and slept == []
