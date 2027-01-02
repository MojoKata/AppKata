#!/usr/bin/env python3
"""A CI run's times (docs/github-workflows.md, "CI's time", "Tier 1's parts").

The figure it checks is CI's time without waits: what the run would take from its start to `ci`'s
end if every job started the moment the jobs it needs had ended. A job's finish is the latest finish
of the jobs it `needs` (read from .github/workflows/ci.yml) plus its own run time, from GitHub's
start and end of it; a matrix's jobs (tier1 1 of 8 ...) count as their longest. Past BUDGET the check
fails, and says the chain of jobs that sets the figure: that chain is what to shorten. The time a job
waits for a runner isn't in it: the organization's runners are shared with its other repositories'
runs, so the waits vary with what else runs, and no change here moves them. They are reported beside
it (the measured time to `ci`'s end less the figure), with the most jobs running at once.

Warnings, not failures: a tier 1 part past PART (the parts are then split again, by fresh times,
`durations`, or into more parts), and parts further apart than SPREAD (the slowest over the
quickest): one GitHub runner can be half again as slow as another at setup and tests alike, so a
single run can't tell an uneven split from a slow runner; a warning that keeps coming back is the
sign to refresh the times. A change to what a test does to make it quicker is the owner's to decide.

    scripts/ci_times.py [RUN | --pr N] [--attempt A] [--wait SECONDS]

With no argument, the run on the current branch's last pushed commit. The CI job `ci-times` runs it
on its own run, beside `ci`, whose end it waits for (--wait). It reads GitHub's API through the gh CLI.

    scripts/ci_times.py durations [RUN | --pr N]

gathers what each test took in a run (its `durations-*` artifacts) into tests/durations/, a file per
area, by which CI splits tier 1 into parts (tests/parts.py): refreshed when the check finds the parts
uneven, or when tests are added or moved."""

import argparse
import datetime as dt
import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ.get("GITHUB_REPOSITORY", "MojoKata/AppKata")
WORKFLOW = "CI"
FLOW = ROOT / ".github" / "workflows" / "ci.yml"
END = "ci"          # the job whose end is CI's: the one check a merge waits for
BUDGET = 7 * 60     # seconds: CI's time without waits, to the end of END
PART = 5 * 60       # seconds: a part past it is split further (a warning)
SPREAD = 1.4        # the slowest part over the quickest: past it, the parts are split again
OF = re.compile(r"^(.*?) (\d+) of (\d+)\b")


def gh(*args):
    return subprocess.run([shutil.which("gh") or "gh", *args], capture_output=True, text=True, check=True).stdout


def seconds(start, end):
    if not start or not end:
        return None
    a, b = (dt.datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (start, end))
    return int((b - a).total_seconds())


def clock(s):
    return "—" if s is None else f"{s // 60}m{s % 60:02d}s"


def workflow(text):
    """{job: {"needs": the jobs it names, "names": what GitHub calls its jobs}} of a workflow as this
    repository writes one (two-space YAML, `needs` on one line, a matrix of lists on a line each): a
    job's own key, its `name`, or its name for each of its matrix's values. A shape it doesn't know
    is refused, since a job read wrong would be left out of the chain without a word."""
    lines = text.splitlines()
    found, job, matrix = {}, None, False
    for line in lines[lines.index("jobs:") + 1:]:
        line = re.sub(r"\s+#.*$", "", line)
        if m := re.fullmatch(r"  ([\w-]+):", line):
            job = found[m[1]] = {"needs": [], "name": None, "matrix": {}}
            matrix = False
        elif job is None:
            continue
        elif m := re.fullmatch(r"    needs:\s*(.*)", line):
            if not re.fullmatch(r"\[[\w, -]+\]|[\w-]+", m[1]):
                raise SystemExit(f"{FLOW.name}: a needs this script can't read: {line.strip()}")
            job["needs"] = [n.strip() for n in m[1].strip("[]").split(",")]
        elif m := re.fullmatch(r"    name:\s*(.*)", line):
            job["name"] = m[1].strip("'\"")
        elif line == "      matrix:":
            matrix = True
        elif matrix and (m := re.fullmatch(r"        ([\w-]+):\s*\[(.*)\]", line)):
            job["matrix"][m[1]] = [v.strip().strip("'\"") for v in m[2].split(",")]
        elif matrix and line.strip():
            if line.startswith("        "):
                raise SystemExit(f"{FLOW.name}: a matrix this script can't read: {line.strip()}")
            matrix = False
    out = {}
    for key, job in found.items():
        names = set()
        for values in itertools.product(*job["matrix"].values()):
            name = job["name"] or (f"{key} ({', '.join(values)})" if values else key)
            for var, value in zip(job["matrix"], values):
                name = re.sub(r"\$\{\{\s*matrix\.%s\s*\}\}" % re.escape(var), value, name)
            names.add(name)
        if any("${{" in name for name in names):
            raise SystemExit(f"{FLOW.name}: a name this script can't read: {job['name']}")
        unknown = [n for n in job["needs"] if n not in found]
        if unknown:
            raise SystemExit(f"{FLOW.name}: {key} needs {', '.join(unknown)}, which is no job")
        out[key] = {"needs": job["needs"], "names": names}
    return out


def chain(times, flow, end=END):
    """CI's time without waits, and the chain that sets it: [(job, the member that took longest or
    None, its seconds), ...] from the first job to `end`. `times` is {GitHub's job name: seconds} of
    the jobs that ran to their end; a job that didn't run (skipped) takes no time, and passes on the
    finish of the jobs it needs."""
    own, finish = {}, {}
    for key, job in flow.items():
        ran = [(times[n], n) for n in sorted(job["names"]) if times.get(n) is not None]
        own[key] = max(ran, key=lambda r: r[0]) if ran else (0, None)

    def at(key):
        if key not in finish:
            finish[key] = 0        # a workflow's needs have no cycle: GitHub refuses one
            finish[key] = max((at(n) for n in flow[key]["needs"]), default=0) + own[key][0]
        return finish[key]

    total, path, key = at(end), [], end
    while key is not None:
        s, member = own[key]
        if member is not None:
            path.append((key, member if member != key else None, s))
        key = max(flow[key]["needs"], key=at, default=None)
    return total, path[::-1]


def peak(ran):
    """The most jobs running at once: a job that ends as another starts isn't beside it."""
    marks = sorted([(j["started_at"], 1) for j in ran] + [(j["completed_at"], -1) for j in ran])
    most = now = 0
    for _, step in marks:
        now += step
        most = max(most, now)
    return most


def report(jobs, flow):
    """The run's lines, what fails the check (CI's time without waits past BUDGET) and what it warns
    of (each part past PART, and each family of parts, tier1 1 of 3 ..., whose slowest is more than
    SPREAD times its quickest). `flow` is workflow()'s reading of the run's workflow."""
    ran = [j for j in jobs if j.get("conclusion") not in ("skipped", None) and j.get("started_at")
           and j.get("completed_at")]
    times = {j["name"]: seconds(j["started_at"], j["completed_at"]) for j in ran}
    total, path = chain(times, flow)
    said = " → ".join(f"{key}{f' ({member})' if member else ''} {clock(s)}" for key, member, s in path)
    ended = [j["completed_at"] for j in ran if j["name"] in flow[END]["names"]]
    lines = [f"CI's time without waits: {clock(total)} (at most {clock(BUDGET)})", f"  {said or '—'}"]
    todo = [f"CI's time without waits is {clock(total)}, past the {clock(BUDGET)} budget: {said}"] if total > BUDGET else []
    warn = []
    if ended:
        began = min(j.get("created_at") or j["started_at"] for j in jobs if j.get("created_at") or j.get("started_at"))
        wall = seconds(began, ended[0])
        lines.append(f"measured: {clock(wall)} from the run's start to {END}'s end, {clock(max(wall - total, 0))} of it waits for a runner")
    else:
        lines.append(f"{END} hasn't ended: its own time isn't in the figure, and the waits aren't known")
    lines.append(f"jobs running at once: {peak(ran)} at most")
    starts = [j["started_at"] for j in ran]
    ends = [j["completed_at"] for j in ran]
    lines.append(f"run: {clock(seconds(min(starts), max(ends)) if ran else None)} from the first job's start to the last one's end")
    families = {}
    for name, s in times.items():
        if (m := OF.match(name)) and s:
            families.setdefault(m[1], []).append((name, s))
    parts = {name for ps in families.values() for name, _ in ps}
    for name, s in sorted(times.items(), key=lambda kv: -(kv[1] or 0)):
        mark = "  ⚠ past a part's time" if name in parts and s is not None and s > PART else ""
        lines.append(f"  {clock(s):>8}  {name}{mark}")
    warn += [f"{n}: {clock(s)}, past a part's {clock(PART)}" for ps in families.values() for n, s in ps if s > PART]
    for family, ps in sorted(families.items()):
        ts = [s for _, s in ps]
        if len(ts) > 1:
            lines.append(f"{family}: {len(ts)} parts, {clock(min(ts))} to {clock(max(ts))}, "
                         f"{max(ts) / min(ts):.2f}:1 (at most {SPREAD}:1)")
            if max(ts) > SPREAD * min(ts):
                warn.append(f"{family}: parts from {clock(min(ts))} to {clock(max(ts))}, more than {SPREAD}:1")
    return lines, todo, warn


def run_jobs(run, attempt, wait, flow, fetch=None, sleep=time.sleep, now=time.monotonic):
    """The run's jobs. With `wait`, asked again until END has ended or `wait` seconds have passed:
    `ci-times` runs beside `ci`, whose own time is the figure's last part."""
    path = f"repos/{REPO}/actions/runs/{run}" + (f"/attempts/{attempt}" if attempt else "") + "/jobs?per_page=100"
    fetch = fetch or (lambda: json.loads(gh("api", path))["jobs"])
    deadline = now() + (wait or 0)
    while True:
        jobs = fetch()
        if any(j["name"] in flow[END]["names"] and j.get("completed_at") for j in jobs) or now() >= deadline:
            return jobs
        sleep(10)


def find_run(pr):
    if pr is not None:
        sha = gh("pr", "view", str(pr), "-R", REPO, "--json", "headRefOid", "-q", ".headRefOid")
    else:
        sha = subprocess.run([shutil.which("git") or "git", "rev-parse", "@{push}"], cwd=ROOT,
                             capture_output=True, text=True).stdout
    runs = json.loads(gh("api", f"repos/{REPO}/actions/runs?head_sha={sha.strip()}"))
    found = [r for r in runs["workflow_runs"] if r["name"] == WORKFLOW]
    if not found:
        raise SystemExit(f"no {WORKFLOW} run for {sha.strip()[:7]} yet")
    return str(found[0]["id"])


def _parts_module():
    spec = importlib.util.spec_from_file_location("appkata_parts", ROOT / "tests" / "parts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def durations(argv=None):
    p = argparse.ArgumentParser(prog="scripts/ci_times.py durations", description="what each test took")
    p.add_argument("run", nargs="?", help="a run id; by default the current branch's last run")
    p.add_argument("--pr", type=int, help="the run on a pull request's head")
    args = p.parse_args(argv)
    run = args.run or find_run(args.pr)
    parts = _parts_module()
    with tempfile.TemporaryDirectory() as tmp:
        gh("run", "download", run, "-R", REPO, "-p", "durations-*", "-D", tmp)
        files = sorted(Path(tmp).rglob("*.json"))
        if not files:
            raise SystemExit(f"run {run} kept no durations")
        found = parts.gathered([json.loads(f.read_text()) for f in files])
    found.pop("none", None)        # a test in no area: tests/test_areas.py fails on it
    parts.write(found)
    named = sum(len(d["tests"]) for d in found.values())
    print(f"tests/durations/: {len(found)} areas, {named} tests named, from {len(files)} parts of run {run}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="scripts/ci_times.py", description=__doc__.split("\n\n")[0])
    p.add_argument("run", nargs="?", help="a run id; by default the current branch's last run")
    p.add_argument("--pr", type=int, help="the run on a pull request's head")
    p.add_argument("--attempt", type=int, help="the run's attempt (by default its latest)")
    p.add_argument("--wait", type=int, default=0, metavar="SECONDS", help=f"wait this long for {END} to end (by default not at all)")
    args = p.parse_args(argv)
    run = args.run or find_run(args.pr)
    flow = workflow(FLOW.read_text(encoding="utf-8"))
    lines, todo, warn = report(run_jobs(run, args.attempt, args.wait, flow), flow)
    text = "\n".join([f"CI run {run}", *lines, "",
                      *(["past the budget:", *(f"  {t}" for t in todo)] if todo else ["within the budget"]),
                      *(["a part to split, a slow runner or stale times (warnings):", *(f"  {w}" for w in warn)] if warn else [])])
    print(text)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write("## CI times\n\n```\n" + text + "\n```\n")
        for t in todo:
            print(f"::error title=ci-times::{t}")
        for w in warn:
            print(f"::warning title=ci-times::{w}")
    return 1 if todo else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["durations"]:
        sys.exit(durations(sys.argv[2:]))
    sys.exit(main())
