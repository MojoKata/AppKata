"""The workflows (.github/workflows/, docs/github-workflows.md), read as written: the artifacts each
job keeps with its run, the ones each job takes, and what the release job attaches to the draft.

How it slipped past (CR1, #592): the release job runs only on a v* tag, so no pull request runs it,
and no test read it. It took every artifact of its run (a download with no name) and attached every
file of the folder they landed in (`./*`). Those were the five release files for as long as the run
kept only the `appimage`, `windows` and `signature` artifacts, as at v0.1.0. The coverage report,
the site and the tour joined the run later, each in a pull request whose checks passed, and the next
tag would have failed after its signing was approved.

The class: what a job takes from its run, or hands on, named by something that grows as the workflow
does. The checks read every workflow for it:

- a download names what it takes (`name` or `pattern`), never the whole run;
- what it names is kept by a job it waits for (its `needs`, and theirs), so it is there by then;
- only the release job makes or changes a release: no other job's steps name one (`gh release`, the
  releases' API, a release action), and no other job may write the repository's contents;
- what it gives `gh release create` is the five files `scripts/publish.sh verify` wants (its
  `expect`), each by name, from the three artifacts that hold them.

What no test here shows is the job running: that takes a tag (docs/github-workflows.md, "The draft,
and publishing it").

Two more of the workflows' own rules are read here, each by what it guards against:

- `ci`, the one check the master ruleset requires, holds a merge only for the jobs its RESULTS line
  names: a job added to its `needs` and not there, or a success too few in its test, would let that
  job fail and the check pass; and without `if: always()` a failed job skips `ci`, which a ruleset
  counts as passed;
- a step that tees a script's output to `build/ci-*.log` is followed by `scripts/ci-tail.sh` on that
  log when it fails, so the reason shows on the Checks page (docs/github-workflows.md, "When a job
  fails");
- the CI shortcut (agents/skills/pr-stack/SKILL.md, docs/github-workflows.md, "The CI shortcut"):
  `changes` looks the run's tree up in this workflow's own runs (same_tree.py's default is another
  file's), every job a pull request runs waits for it and is skipped when it found the tree tested
  (a job without the condition would run, or ci-times report, for nothing; one that does the work
  and isn't skipped is what the shortcut saves), and `ci` needs it, passes at once on it, and keeps
  a passing pull request's tree.

The reader below reads the workflows as this repository writes them (two-space YAML: a job's
`needs`, its steps, a step's values, its `with` and `env`, its `|` blocks) and refuses a shape it
doesn't know. A check of a workflow's triggers, its other permissions, its environments or its
secrets (CR1, #609) belongs in this file too, on `jobs()` and `steps()` or on a YAML reader in their
place."""

import fnmatch
import glob
import os
import re
import shlex

import written

DOWNLOAD, UPLOAD = "actions/download-artifact", "actions/upload-artifact"
EXPR = re.compile(r"\$\{\{.*?\}\}")
# a release's files by the artifact that carries each, as the ends of AppKata-<version>-<end>
RELEASED = {"appimage": ["x86_64.AppImage", "x86_64.AppImage.sha256"], "signature": ["x86_64.AppImage.asc"],
            "windows": ["setup.exe", "setup.exe.sha256"]}
RELEASE_FLAGS = {"--draft", "--verify-tag", "--generate-notes"}
RELEASE_VALUED = {"--repo", "--title"}


def _read(rel):
    with open(written.path(rel), encoding="utf-8") as f:
        return f.read()


def workflows():
    """{file name: text} of every workflow."""
    found = sorted(glob.glob(os.path.join(written.root(), ".github", "workflows", "*.y*ml")))
    return {os.path.basename(p): _read(os.path.relpath(p, written.root())) for p in found}


# --- the reader -----------------------------------------------------------------------------------


def _scalar(value):
    value = re.sub(r"(^|\s+)#.*$", "", value).strip()       # less a comment after it
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def jobs(text):
    """{job: its lines}, in the workflow's order."""
    lines = text.splitlines()
    out, name = {}, None
    for line in lines[lines.index("jobs:") + 1:]:
        assert not re.match(r"[^\s#]", line), f"after the jobs: {line}"
        m = re.fullmatch(r"  ([\w-]+):\s*(#.*)?", line)
        if m:
            name = m.group(1)
            out[name] = []
        elif name:
            out[name].append(line)
    return out


def needs(job):
    """The jobs a job names in its `needs`."""
    for line in job:
        m = re.fullmatch(r"    needs:\s*(.*)", line)
        if m:
            value = _scalar(m.group(1))
            assert re.fullmatch(r"\[[\w, -]+\]|[\w-]+", value), line        # a list on the line, or one job
            return [n.strip() for n in value.strip("[]").split(",")]
    return []


def waits_for(text):
    """{job: the jobs that have ended when it starts}: its `needs`, and theirs."""
    named = {job: needs(lines) for job, lines in jobs(text).items()}

    def before(job, seen):
        for n in named[job]:
            if n not in seen:
                seen.add(n)
                before(n, seen)
        return seen

    return {job: before(job, set()) for job in named}


def steps(job):
    """A job's steps, each {key: value}: a value, a map of values (`with`, `env`) or a `|` block's text."""
    found = []
    for line in job[job.index("    steps:") + 1:]:
        if line.startswith("      - "):
            found.append([])
            line = "        " + line[8:]
        if found:
            found[-1].append(line)
        else:
            assert not line.strip() or line.lstrip().startswith("#"), line
    return [_step(lines) for lines in found]


def _step(lines):
    step, key, block = {}, None, None       # block: the lines of the `|` block being read, and its key's depth
    for line in lines:
        depth = len(line) - len(line.lstrip())
        if block and (not line.strip() or depth > block[1]):
            block[0].append(line[block[1] + 2:])
            continue
        block = None
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.fullmatch(r"([\w-]+):(?:\s+(.*))?", line.strip())
        assert m and depth in (8, 10), f"a step's line the reader doesn't know: {line}"
        name, value = m.group(1), _scalar(m.group(2) or "")
        if depth == 8:
            key, into = name, step
        else:
            assert isinstance(step.get(key), dict), f"a step's line the reader doesn't know: {line}"
            into = step[key]
        if value in ("|", "|-", ">", ">-"):
            into[name] = []
            block = (into[name], depth)
        elif value == "" and depth == 8:
            into[name] = {}
        else:
            into[name] = value
    text = lambda v: "\n".join(v) if isinstance(v, list) else v           # noqa: E731
    return {k: {n: text(x) for n, x in v.items()} if isinstance(v, dict) else text(v) for k, v in step.items()}


def _uses(step, action):
    return step.get("uses", "").split("@")[0] == action


def uploads(text):
    """[(job, artifact, path)]: what each job keeps with its run. An upload with no name is `artifact`,
    or its file's own name when it is kept unzipped (`archive: false`)."""
    out = []
    for job, lines in jobs(text).items():
        for step in steps(lines):
            if _uses(step, UPLOAD):
                w = step["with"]
                unnamed = os.path.basename(w["path"]) if w.get("archive") == "false" else "artifact"
                out.append((job, w.get("name") or unnamed, w["path"]))
    return out


def downloads(text):
    """[(job, the download's `with`)]: what each job takes."""
    return [(job, step.get("with", {})) for job, lines in jobs(text).items() for step in steps(lines)
            if _uses(step, DOWNLOAD)]


# --- the checks -----------------------------------------------------------------------------------


def whole_run_downloads(text):
    """The jobs with a download that names nothing: no name, and no pattern or one that starts with
    no name (`*`, `?*`, `[a-z]*`, an expression). It takes every artifact the run holds when it starts,
    or as good as, so whatever a later job keeps."""
    return [job for job, w in downloads(text)
            if not (w.get("name") or re.match(r"[^*?\[]", EXPR.sub("*", w.get("pattern", ""))))]


def out_of_reach(text):
    """The downloads of an artifact kept by no job, or by a job the downloading job doesn't wait for:
    it may not be there yet, or ever. A pattern is held for every artifact it takes, so one that also
    takes the artifact of a job not waited for is found. One from another run (`run-id`) needs only a
    job of the workflow that keeps it. A pattern is read as fnmatch reads it, so one with braces
    matches nothing here: name the artifacts."""
    kept, before, found = uploads(text), waits_for(text), []
    for job, w in downloads(text):
        want = w.get("name") or w.get("pattern")
        if not want:
            continue                                        # whole_run_downloads names it
        by = {j for j, name, _ in kept if fnmatch.fnmatchcase(EXPR.sub("1", name), EXPR.sub("*", want))}
        if not (by if "run-id" in w else by and by <= before[job]):
            found.append(f"{job}: {want}")
    return found


RELEASE_WORDS = re.compile(r"\bgh\b[^\n;|&]*\brelease\s+(create|upload|edit|delete)\b"       # gh, its own options first or not
                           r"|\b(gh\s+api|curl|wget)\b[^\n]*/releases\b")                    # the releases' API


def release_changers(text):
    """The jobs with a step whose words make or change a release: a `gh release` command, a call of
    the releases' API (any, a read too: say so here), or an action with `release` in its name. Words
    are all it reads, and a script a step runs isn't read, so contents_writers holds the same line by
    what a job may do."""
    def changes(step):
        return RELEASE_WORDS.search(step.get("run", "")) or "release" in step.get("uses", "").split("@")[0].lower()

    return [job for job, lines in jobs(text).items() if any(changes(s) for s in steps(lines))]


def _permissions(lines, depth):
    """The `permissions` written at this depth of these lines: {scope: level}, {"*": level} when it
    is one word for every scope, None when there is none."""
    pad = " " * depth
    for at, line in enumerate(lines):
        m = re.fullmatch(pad + r"permissions:\s*(.*)", line)
        if not m:
            continue
        if _scalar(m.group(1)):
            return {"*": _scalar(m.group(1))}
        found = {}
        for below in lines[at + 1:]:
            m = re.fullmatch(pad + r"  ([\w-]+):\s*(.*)", below)
            if m:
                found[m.group(1)] = _scalar(m.group(2))
            elif below.strip() and not below.lstrip().startswith("#"):
                break
        return found
    return None


def contents_writers(text):
    """The jobs that may write the repository's contents, which making or changing a release takes:
    `contents: write`, or every scope's, in the job's own permissions, or in the workflow's when the
    job has none of its own; and every such job of a workflow that sets none, where the repository's
    setting decides. (The workflows' other permissions are CR1's #609.)"""
    lines = text.splitlines()
    top, found = _permissions(lines[:lines.index("jobs:")], 0), []
    for job, own in jobs(text).items():
        may = _permissions(own, 4)
        may = top if may is None else may
        if may is None or may.get("contents", may.get("*")) in ("write", "write-all"):
            found.append(job)
    return found


def _command(run, *start):
    """The words of each command of a script that starts with these, a line ending in `\\` joined to the next."""
    lines = run.replace("\\\n", " ").splitlines()
    return [shlex.split(line)[len(start):] for line in lines if line.split()[:len(start)] == list(start)]


def release_command(run):
    """The tag, the files and the options a script gives `gh release create`, as written: an option
    with its value, or True."""
    (words,) = _command(run, "gh", "release", "create")
    tag, files, options = None, [], {}
    while words:
        word = words.pop(0)
        if word in RELEASE_VALUED:
            options[word] = words.pop(0)
        elif word in RELEASE_FLAGS:
            options[word] = True
        elif word.startswith("-"):
            raise AssertionError(f"gh release create {word}: say here whether a value follows it")
        elif tag is None:
            tag = word
        else:
            files.append(word)
    return tag, files, options


def release_faults(text, publish):
    """What is wrong with a workflow's release job, by publish.sh's text. Nothing, when it takes the
    three artifacts by name into one folder, checks there each file that has a .sha256 against it,
    and gives `gh release create`, as a draft of the tag in this repository, the five files
    `publish.sh verify` expects, each by its name; and each artifact holds its own files of the five
    (RELEASED), by what its job keeps."""
    version, faults = "1.2.3", []
    expect = re.search(r'^\s*expect="([^"\n]*)"', publish, re.M).group(1).replace("$V", version).split()
    carried = {artifact: [f"AppKata-{version}-{end}" for end in ends] for artifact, ends in RELEASED.items()}
    assert sorted(n for held in carried.values() for n in held) == sorted(expect), f"RELEASED isn't publish.sh's {expect}"
    job = steps(jobs(text)["release"])
    taken = [s.get("with", {}) for s in job if _uses(s, DOWNLOAD)]
    (create,) = [s for s in job if "gh release create" in s.get("run", "")]
    run = create["run"]
    if sorted(w.get("name", "") for w in taken) != sorted(RELEASED) or any(set(w) - {"name", "path"} for w in taken):
        faults.append(f"it takes {[w.get('name') or w.get('pattern') or 'every artifact' for w in taken]}")
    if {w.get("path") for w in taken} != {create.get("working-directory")}:
        faults.append("it attaches from a folder other than the one its downloads go to")

    def names(words):       # a script's words as file names of this version, when they are that plainly
        if "v=${GITHUB_REF_NAME#v}" not in [line.strip() for line in run.splitlines()]:
            faults.append("$v isn't the tag's version")
        out = [re.sub(r"^\./", "", w).replace("${v}", version).replace("$v", version) for w in words]
        faults.extend(f"{w} isn't a file's name" for w, n in zip(words, out) if re.search(r"[]$*?\[{}~`]", n))
        return sorted(out)

    tag, files, options = release_command(run)
    if tag != "$GITHUB_REF_NAME":
        faults.append(f"the release is of {tag}")
    # a draft, since publishing is the owner's and can't be taken back; of a tag that is there; and
    # in this repository by name, since the job checks nothing out for gh to tell it from
    for option, value in (("--draft", True), ("--verify-tag", True), ("--repo", "$GITHUB_REPOSITORY")):
        if options.get(option) != value:
            faults.append(f"it isn't made with {option}" + ("" if value is True else f" {value}"))
    if names(files) != sorted(expect):
        faults.append(f"it attaches {files}; publish.sh verify wants {expect}")
    for artifact, held in carried.items():      # each against its own artifact: one's glob can take another's name
        kept = [os.path.basename(p) for _, name, path in uploads(text) if name == artifact for p in path.split()]
        faults.extend(f"{artifact} doesn't hold {n}" for n in held if not any(fnmatch.fnmatchcase(n, k) for k in kept))
    checked = [w for words in _command(run[:run.index("gh release create")], "sha256sum", "-c") for w in words]
    if names(checked) != sorted(n for n in expect if n.endswith(".sha256")):
        faults.append(f"before the release it checks {checked}")
    return list(dict.fromkeys(faults))


def gate_faults(text):
    """What is wrong with ci.yml's `ci` job: nothing, when it runs whatever came before it (`if:
    always()`), its RESULTS holds the result of each job its `needs` names, in that order, its echo
    names them, and its test wants a success for each."""
    lines = jobs(text)["ci"]
    named, faults = needs(lines), []
    if "    if: always()" not in lines:
        faults.append("it doesn't run when a job it needs fails")
    step = steps(lines)[0]          # the check; the steps after it keep the tree (shortcut_faults)
    results = " ".join(f"${{{{ needs.{job}.result }}}}" for job in named)
    if step.get("env", {}).get("RESULTS") != results:
        faults.append(f"RESULTS isn't {results}")
    run = step.get("run", "").splitlines()
    if f'echo "{", ".join(named)}: $RESULTS"' not in run:
        faults.append(f"its echo doesn't name {', '.join(named)}")
    if f'test "$RESULTS" = "{" ".join(["success"] * len(named))}"' not in run:
        faults.append(f"its test doesn't want {len(named)} successes")
    return faults


TEED = re.compile(r"\|\s*tee\s+(?:-a\s+)?(build/ci-[\w.-]+\.log)")


def untailed_logs(text):
    """The logs a step tees a script's output to, `job: log`, with no `if: failure()` step after it
    in its job that runs scripts/ci-tail.sh on that log."""
    found = []
    for job, lines in jobs(text).items():
        found_steps = steps(lines)
        for at, step in enumerate(found_steps):
            for log in TEED.findall(step.get("run", "")):
                tail = re.compile(rf"sh scripts/ci-tail\.sh {re.escape(log)}\s")
                if not any(s.get("if") == "failure()" and tail.match(s.get("run", "") + " ") for s in found_steps[at + 1:]):
                    found.append(f"{job}: {log}")
    return list(dict.fromkeys(found))


SKIPPED = "needs.changes.outputs.tested != 'true'"
OFF_PULL_REQUESTS = ("github.ref_type == 'tag'", "github.event_name == 'push'")


def _job_value(lines, key):
    """A job's own `key: value`, as written, or None."""
    for line in lines:
        m = re.fullmatch(rf"    {key}:\s*(.*)", line)
        if m:
            return _scalar(m.group(1))
    return None


def shortcut_faults(text, path=".github/workflows/ci.yml"):
    """What is wrong with a workflow's CI shortcut: nothing, when `changes` only reads (`contents`
    and `actions`), fetches the head's parents and the submodules, and runs same_tree.py on this
    workflow's own runs; every job but it and `ci` that a pull request runs (an `if` that keeps it to
    a tag or a push runs on none) needs `changes` and is skipped when it found the tree tested; and
    `ci` needs `changes`, passes at once on it, and keeps a pull request's tree as `tested-tree`, with the run
    a shortcut matched beside it (`changes`' `tested_run`, written as `run` where the tree was tested)."""
    found, faults = jobs(text), []
    changes = found.get("changes")
    if changes is None:
        return ["there is no changes job"]
    if _permissions(changes, 4) != {"contents": "read", "actions": "read"}:
        faults.append(f"changes may {_permissions(changes, 4)}")
    first = steps(changes)
    checkout = first[0].get("with", {}) if first and first[0].get("uses", "").startswith("actions/checkout@") else {}
    if (checkout.get("fetch-depth"), checkout.get("submodules")) != ("3", "true"):
        faults.append("changes doesn't check out the head's parents and the submodules")
    runs = [line for st in first for line in st.get("run", "").splitlines() if "same_tree.py" in line]
    if not any(f"--workflow {path}" in line.split("#")[0] for line in runs):
        faults.append(f"changes doesn't look in {path}'s runs")
    for job, lines in found.items():
        if job in ("changes", "ci"):
            continue
        condition = _job_value(lines, "if") or ""
        if any(off in condition for off in OFF_PULL_REQUESTS):
            continue
        if "changes" not in needs(lines) or SKIPPED not in condition:
            faults.append(f"{job} isn't skipped when the tree was tested")
    ci = found["ci"]
    if "changes" not in needs(ci):
        faults.append("ci doesn't need changes")
    first, *rest = steps(ci)
    if first.get("env", {}).get("TESTED") != "${{ needs.changes.result }} ${{ needs.changes.outputs.tested }}" \
            or not first.get("run", "").startswith('if [ "$TESTED" = "success true" ]; then'):
        faults.append("ci doesn't pass at once on a tested tree")
    kept = [st for st in rest if _uses(st, UPLOAD) and st["with"].get("name") == "tested-tree"]
    if not (kept and kept[0].get("if") == "github.event_name == 'pull_request'"):
        faults.append("ci doesn't keep a pull request's tree")
    # a shortcut run names the run it matched: `changes` hands it on, `ci` writes it beside the tree where the tree
    # was tested, and the artifact is the folder that holds both (the pr-stack skill since agents#48)
    wrote = [st for st in rest if "/tested/tree" in st.get("run", "")]
    names = any(line.split("#")[0].strip() == "tested_run: ${{ steps.tested.outputs.tested_run }}" for line in changes) \
        and wrote and wrote[0].get("env", {}).get("TESTED_RUN") == "${{ needs.changes.outputs.tested_run }}" \
        and wrote[0].get("env", {}).get("TESTED") == "${{ needs.changes.outputs.tested }}" \
        and 'if [ "$TESTED" = true ]; then echo "$TESTED_RUN" > "$RUNNER_TEMP/tested/run"; fi' in wrote[0]["run"] \
        and kept and kept[0]["with"].get("path") == "${{ runner.temp }}/tested/"
    if not names:
        faults.append("ci's kept tree doesn't name the run a shortcut matched")
    return faults


# --- the workflows --------------------------------------------------------------------------------


def _parts_named(job):
    """How many parts a job's lines say it runs in, each place they say it: its name, its matrix, APPKATA_PART."""
    text = "\n".join(job)
    name = re.search(r"^    name: tier1 \$\{\{ matrix\.part \}\} of (\d+)$", text, re.M)
    matrix = re.search(r"^        part: \[([\d, ]+)\]$", text, re.M)
    env = re.search(r"^      APPKATA_PART: \$\{\{ matrix\.part \}\}/(\d+)$", text, re.M)
    assert name and matrix and env, "tier1's name, matrix or APPKATA_PART isn't written as this test reads it"
    return int(name[1]), [int(k) for k in matrix[1].split(",")], int(env[1])


def test_tier_1s_parts_are_one_number_wherever_the_workflow_and_the_documents_write_it():
    # CR1, #900: a fifth part. The count is written three times in the job and nothing held them together: a matrix
    # of four over APPKATA_PART=k/5 leaves a fifth of the tests in no job, and every job is green. The class is one
    # fact written in several places, so each place is read here, the documents' too.
    ci = workflows()["ci.yml"]
    name, matrix, env = _parts_named(jobs(ci)["tier1"])
    assert name == env == len(matrix) == 8 and matrix == list(range(1, env + 1))
    for wrong in ("        part: [1, 2, 3, 4, 5, 6, 7]", "        part: [1, 2, 3, 4, 5, 6, 7, 8, 9]", "        part: [0, 1, 2, 3, 4, 5, 6, 7]"):
        name, matrix, env = _parts_named(jobs(_changed(ci, "        part: [1, 2, 3, 4, 5, 6, 7, 8]", wrong))["tier1"])
        assert not (name == env == len(matrix) and matrix == list(range(1, env + 1))), wrong
    doc = " ".join(_read("docs/github-workflows.md").split())
    assert "`changes`, then `tier1` in 8 parts," in doc and "| `tier1 1 of 8` to `8 of 8` |" in doc
    assert "Tier 1 runs as 8 jobs side by side, each `scripts/test-tier1.sh` with `APPKATA_PART=k/8`" in doc
    assert "runs tier 1 (in 8 parts, measured by coverage.py)" in " ".join(_read("docs/testing.md").split())
    assert "of 4" not in doc and "k/4" not in doc and "8 of 8" in doc and "`tier1` in 7" not in doc and "7 of 7" not in doc
    # #845's review, P4-2: the row for a pull request kept the four parts' artifacts, `durations-1` to `-4`, beside
    # "in 5 parts". The lines above ask for the phrases that were known to hold the count and that two old ones are
    # gone, so a place nobody listed passed. Each part uploads one such artifact, named by its number, so the range
    # the documents give is read here and held to the matrix, wherever they write one.
    assert "          name: durations-${{ matrix.part }}" in jobs(ci)["tier1"]
    ranges = re.findall(r"`durations-(\d+)` to `-(\d+)`", doc + " " + " ".join(_read("docs/testing.md").split()))
    parts = _parts_named(jobs(ci)["tier1"])[1]
    assert ranges and set(ranges) == {(str(parts[0]), str(parts[-1]))} == {("1", "8")}, ranges


def test_the_reader_reads_every_job_and_every_artifact_step():
    found = workflows()
    assert set(found) >= {"ci.yml", "mutate.yml"}
    for name, text in found.items():
        assert len(jobs(text)) == len(re.findall(r"^  [\w-]+:", text[text.index("\njobs:\n"):], re.M)) > 0, name
        assert len(uploads(text)) == text.count(f"uses: {UPLOAD}@"), name
        assert len(downloads(text)) == text.count(f"uses: {DOWNLOAD}@"), name
    ci = found["ci.yml"]
    assert ("appimage", "appimage", "releases/AppKata-*-x86_64.AppImage*") in uploads(ci)
    assert ("tour", "tour.html", "build/tour.html") in uploads(ci)                  # the one kept unzipped
    assert ("tier1", "coverage-data-${{ matrix.part }}", "build/tier1/coverage/") in uploads(ci)
    assert ("coverage", {"pattern": "coverage-data-*", "path": "build/coverage-data", "merge-multiple": "true"}) in downloads(ci)
    assert needs(jobs(ci)["release"]) == ["sign"] and needs(jobs(ci)["tour"]) == ["changes"]
    assert waits_for(ci)["release"] >= {"sign", "version", "ci", "appimage", "windows", "tier1"}
    assert needs(jobs(found["mutate.yml"])["mutate"]) == ["plan"]
    cache = steps(jobs(ci)["tier1"])[1]
    assert cache["with"]["path"] == "build/appimage-cache\nbuild/pyside-*" and cache["if"] == "github.ref_type != 'tag'"


def test_a_download_names_what_it_takes_and_a_job_it_waits_for_keeps_it():
    for name, text in workflows().items():
        assert whole_run_downloads(text) == [], f"{name}: a download of every artifact of the run"
        assert out_of_reach(text) == [], f"{name}: a download of what no job before it keeps"


def test_the_release_job_attaches_the_five_files_publish_verifies_from_the_three_artifacts():
    found = workflows()
    assert release_faults(found["ci.yml"], _read("scripts/publish.sh")) == []
    for name, text in found.items():
        assert release_changers(text) == (["release"] if name == "ci.yml" else []), name
        assert contents_writers(text) == (["release"] if name == "ci.yml" else []), name


def test_ci_holds_a_merge_for_every_job_it_needs_and_each_log_has_its_tail():
    ci = workflows()["ci.yml"]
    assert gate_faults(ci) == []
    assert set(needs(jobs(ci)["ci"])) >= {"changes", "tier1", "coverage", "channels", "launcher", "appimage", "windows"}
    for name, text in workflows().items():
        assert untailed_logs(text) == [], name
    # what each check finds: a job needed and not in RESULTS, a success too few, the echo behind,
    # `ci` skipped when a job it needs fails, and a log whose tail step is gone or names another
    needs_line = "    needs: [changes, tier1, coverage, channels, launcher, appimage, windows]\n"
    more = _changed(ci, needs_line, needs_line.replace("windows]", "windows, tour]"))
    assert gate_faults(more) == [
        "RESULTS isn't ${{ needs.changes.result }} ${{ needs.tier1.result }} ${{ needs.coverage.result }} "
        "${{ needs.channels.result }} ${{ needs.launcher.result }} ${{ needs.appimage.result }} ${{ needs.windows.result }} "
        "${{ needs.tour.result }}",
        "its echo doesn't name changes, tier1, coverage, channels, launcher, appimage, windows, tour",
        "its test doesn't want 8 successes"]
    fewer = re.sub(r'(test "\$RESULTS" = ")success ', r"\1", ci)
    assert fewer != ci and gate_faults(fewer) == ["its test doesn't want 7 successes"]
    assert gate_faults(_changed(ci, needs_line + "    if: always()\n",
                                needs_line)) == ["it doesn't run when a job it needs fails"]
    tail = '        run: sh scripts/ci-tail.sh build/ci-channels.log "test-channels.sh ${{ matrix.run }}"\n'
    assert untailed_logs(_changed(ci, tail, tail.replace("ci-channels", "ci-other"))) == ["channels: build/ci-channels.log"]
    assert untailed_logs(_changed(ci, "      - if: failure()\n" + tail, "")) == ["channels: build/ci-channels.log"]


def times_faults(text):
    """What is wrong with ci.yml's `ci-times` job: nothing, when it needs every job `ci` needs (so
    each job of the chain to `ci` has ended when it measures it: docs/github-workflows.md, "CI's
    time"), `ci` doesn't need it (it reports beside `ci`, and holds no merge), and it waits for
    `ci`'s end."""
    found, faults = jobs(text), []
    missing = [n for n in needs(found["ci"]) if n not in needs(found["ci-times"])]
    if missing:
        faults.append(f"ci-times doesn't wait for {', '.join(missing)}")
    if "ci-times" in needs(found["ci"]):
        faults.append("ci waits for ci-times")
    if not any(re.search(r"scripts/ci_times\.py .* --wait \d+", st.get("run", "")) for st in steps(found["ci-times"])):
        faults.append("ci-times doesn't wait for ci's end")
    return faults


def test_ci_times_sees_the_whole_chain_to_ci_and_holds_no_merge():
    ci = workflows()["ci.yml"]
    assert times_faults(ci) == []
    line = "    needs: [changes, tier1, coverage, channels, launcher, appimage, windows]     # ci's own needs (tests/test_workflows.py)\n"
    assert times_faults(_changed(ci, line, "    needs: [changes, tier1]\n")) == [
        "ci-times doesn't wait for coverage, channels, launcher, appimage, windows"]
    gate = "    needs: [changes, tier1, coverage, channels, launcher, appimage, windows]\n"
    assert times_faults(_changed(ci, gate, gate.replace("windows]", "windows, ci-times]"))) == [
        "ci-times doesn't wait for ci-times", "ci waits for ci-times"]
    assert times_faults(_changed(ci, ' --attempt "$GITHUB_RUN_ATTEMPT" --wait 180', ' --attempt "$GITHUB_RUN_ATTEMPT"')) == [
        "ci-times doesn't wait for ci's end"]
    assert "`ci-times` needs\nevery job `ci` needs" in _read("docs/github-workflows.md")


def test_every_job_a_pull_request_runs_is_skipped_when_its_tree_was_tested():
    ci = workflows()["ci.yml"]
    assert shortcut_faults(ci) == []
    # what it finds: a job without the condition, or not waiting for changes; ci not needing it, or
    # not passing on it, or keeping no tree; changes looking in the default workflow's runs, or
    # fetching too little, or writing
    skip = "    needs: [changes]\n    if: needs.changes.outputs.tested != 'true'\n"
    assert ci.count(skip) == 6
    loose = _changed(ci, "    name: channels ${{ matrix.run }}\n" + skip, "    name: channels ${{ matrix.run }}\n    needs: [changes]\n")
    assert shortcut_faults(loose) == ["channels isn't skipped when the tree was tested"]
    alone = _changed(ci, "    name: ${{ matrix.run }}\n" + skip, "    name: ${{ matrix.run }}\n    if: needs.changes.outputs.tested != 'true'\n")
    assert shortcut_faults(alone) == ["launcher isn't skipped when the tree was tested"]
    times = _changed(ci, "    if: ${{ !cancelled() && needs.changes.outputs.tested != 'true' }}\n", "    if: ${{ !cancelled() }}\n")
    assert shortcut_faults(times) == ["ci-times isn't skipped when the tree was tested"]
    ungated = _changed(ci, "    needs: [changes, tier1, coverage, channels, launcher, appimage, windows]\n",
                       "    needs: [tier1, coverage, channels, launcher, appimage, windows]\n")
    assert "ci doesn't need changes" in shortcut_faults(ungated)
    assert shortcut_faults(_changed(ci, 'if [ "$TESTED" = "success true" ]; then', 'if false; then')) == [
        "ci doesn't pass at once on a tested tree"]
    assert shortcut_faults(_changed(ci, "          name: tested-tree\n", "          name: tree\n")) == [
        "ci doesn't keep a pull request's tree", "ci's kept tree doesn't name the run a shortcut matched"]
    # ...or keeping the tree without the run a shortcut matched (agents#48): not handed on, not written, or left out of the artifact
    for was, now in (("      tested_run: ${{ steps.tested.outputs.tested_run }}", "      other: ${{ steps.tested.outputs.tested_run }}"),
                     ('          if [ "$TESTED" = true ]; then echo "$TESTED_RUN" > "$RUNNER_TEMP/tested/run"; fi\n', ""),
                     ("          TESTED_RUN: ${{ needs.changes.outputs.tested_run }}\n", "          TESTED_RUN: ${{ github.run_id }}\n"),
                     ("          path: ${{ runner.temp }}/tested/\n", "          path: ${{ runner.temp }}/tested/tree\n")):
        assert shortcut_faults(_changed(ci, was, now)) == ["ci's kept tree doesn't name the run a shortcut matched"], was
    assert "tested_run={run or ''}" in _read("agents/skills/pr-stack/same_tree.py")         # what `changes` hands on is the script's own output
    assert shortcut_faults(_changed(ci, ' --workflow .github/workflows/ci.yml\n', "\n")) == [
        "changes doesn't look in .github/workflows/ci.yml's runs"]
    assert shortcut_faults(_changed(ci, "          fetch-depth: 3 ", "          fetch-depth: 1 ")) == [
        "changes doesn't check out the head's parents and the submodules"]
    assert shortcut_faults(_changed(ci, "      actions: read        # the runs", "      actions: write        # the runs")) == [
        "changes may {'contents': 'read', 'actions': 'write'}"]
    # the jobs no pull request runs need nothing of it
    assert {"pages", "version", "sign", "release"}.isdisjoint(
        j for j, lines in jobs(ci).items() if "changes" in needs(lines))
    assert shortcut_faults(workflows()["mutate.yml"]) == ["there is no changes job"]
    # #1057's review, P1-7 (a regression of the commit that named the matched run in the artifact): the document
    # gained "a tool follows `run` and never reads a log's words" and kept, two bullets below, the matched run as
    # "`changes` names in its log" with the id handed to coverage_impact.py by hand: two ways written for one thing,
    # and no word of which the tool takes. One account now: the artifact's `run`, which coverage_impact.py --pr N
    # follows (its own tests hold it to that), and the document names no log as the way to the run.
    doc = " ".join(_read("docs/github-workflows.md").split())
    one = ("A skipped run keeps no coverage, tour or site of its own: the run it matched has them, and the skipped run's `tested-tree` artifact "
           "names that run (`run`, above), the one way to it. `scripts/coverage_impact.py --pr N` follows it")
    assert one in doc and "so a tool after what a full run built (its pages, its reports) follows `run`" in doc
    assert "names in its log" not in doc and "takes the matched run by its id" not in doc
    assert 'gh(["run", "download", str(run), "--repo", REPO, "--name", ARTIFACT, "--dir", tmp])' in _read("scripts/coverage_impact.py")
    kept = [st for st in steps(jobs(ci)["ci"]) if _uses(st, UPLOAD)]
    assert [st["with"]["name"] for st in kept] == ["tested-tree"] and 'ARTIFACT = "tested-tree"' in _read("scripts/coverage_impact.py")


# #1057's review, P1-6 (a regression of the trace's own pull request). `appimage-trace` runs on a pull request that
# changes one of the files its `paths` name, and the list left out `scripts/lib-python.sh`, which the AppImage's build
# sources and which picks the Python the AppImage carries: a change of it built another AppImage with no trace. How
# it slipped past: the workflow's run proves its steps, and the paths are the one part of it no run can prove, since
# a path that is missing shows as a run that never started; nothing read the trigger. The class is "a list that
# decides whether a check runs at all, held by nothing": so the list is held here to what the document says (the
# pins, the trim list, the AppImage's build and test scripts, the trace's tools, the workflow), and to what the build
# and the test read by themselves: every file one of them sources is in it.
TRACED = [".github/workflows/appimage-trace.yml", "packaging/versions.env", "packaging/appimage-trim.txt", "scripts/build-appimage.sh",
          "scripts/lib-python.sh", "scripts/test-appimage.sh", "scripts/appimage_trace.sh", "scripts/appimage_trim.py"]


def triggers(text):
    """{event: the paths it is held to} of a workflow's `on:`, as this repository writes one; a shape it doesn't know
    is refused."""
    lines = text.splitlines()
    found, event = {}, None
    for line in lines[lines.index("on:") + 1:]:
        if re.match(r"\S", line):
            break
        named, path = re.fullmatch(r"  (\w+):", line), re.fullmatch(r"      - (\S+)", line)
        if named:
            event = named.group(1)
            found[event] = []
        elif path and event:
            found[event].append(path.group(1))
        else:
            assert line in ("", "    paths:") and (not line or event), f"in on: {line}"
    return found


def sourced(script):
    """The files of the repository a shell script reads into itself (`. "$HERE/<file>"`)."""
    return re.findall(r'(?m)^\. "\$HERE/([^"]+)"', _read(script))


def trace_faults(text):
    faults = []
    on = triggers(text)
    if set(on) != {"workflow_dispatch", "pull_request"} or on.get("workflow_dispatch"):
        faults.append("the trace doesn't run by hand and on a pull request, and on nothing else")
    paths = on.get("pull_request", [])
    faults += [f"a change of {path} runs no trace" for path in TRACED if path not in paths]
    faults += [f"{path} is no file the trace is about" for path in paths if path not in TRACED]
    return faults


def test_the_trim_trace_runs_on_a_change_of_each_file_the_appimage_is_built_and_traced_from():
    trace = workflows()["appimage-trace.yml"]
    assert trace_faults(trace) == []
    assert all(os.path.isfile(written.path(path)) for path in TRACED)
    # what the build and the test read by themselves is in the list: a file one of them comes to source is asked for here
    read = sourced("scripts/build-appimage.sh") + sourced("scripts/test-appimage.sh")
    assert set(read) == {"packaging/versions.env", "scripts/lib-python.sh"} <= set(TRACED), read
    # what it finds: a path dropped, each of them; one that is no file of the trace's; a trigger more or less
    for path in TRACED:
        assert trace_faults(_changed(trace, f"      - {path}\n", "")) == [f"a change of {path} runs no trace"]
    assert trace_faults(_changed(trace, "      - packaging/versions.env\n", "      - packaging/versions.env\n      - src/**\n")) == [
        "src/** is no file the trace is about"]
    for was, now in (("  workflow_dispatch:\n", ""), ("  pull_request:\n", "  push:\n")):
        assert trace_faults(_changed(trace, was, now))[0] == "the trace doesn't run by hand and on a pull request, and on nothing else"
    doc = " ".join(_read("docs/github-workflows.md").split())
    assert ("A pull request that changes `packaging/versions.env`, the trim list, the AppImage's build or test scripts (with "
            "`scripts/lib-python.sh`, which the build reads), the trace's tools or the workflow runs it, and so does Run workflow on the "
            "Actions page.") in doc


# the release job as it was until CR1's #592: every artifact of the run, and every file of the folder
AS_IT_WAS = """\
  release:
    if: github.ref_type == 'tag'
    needs: [sign]
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: write
    steps:
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333  # v8.0.2
        with:
          path: out
          merge-multiple: true
      - working-directory: out
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          ls -l
          sha256sum -c ./*.sha256
          gh release create "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" --draft --verify-tag \\
            --title "AppKata ${GITHUB_REF_NAME#v}" --generate-notes ./*
"""


def _changed(text, old, new):
    assert text.count(old) == 1, f"the workflow has this {text.count(old)} times: {old}"
    return text.replace(old, new)


def test_the_checks_find_each_fault():
    ci, publish = workflows()["ci.yml"], _read("scripts/publish.sh")
    faults = lambda text: " | ".join(release_faults(text, publish))      # noqa: E731

    # as it was: the run's every artifact, and the folder's every file
    was = re.sub(r"(?ms)^  release:\n.*?(?=^  \S|\Z)", lambda m: AS_IT_WAS, ci)
    assert was != ci and whole_run_downloads(was) == ["release"]
    assert "it takes ['every artifact']" in faults(was) and "./* isn't a file's name" in faults(was)
    assert "it attaches ['./*']" in faults(was) and "before the release it checks ['./*.sha256']" in faults(was)
    # the finding's shorter way, which still brings every artifact to the job that may write releases
    glob_only = was.replace("--generate-notes ./*", "--generate-notes ./AppKata-*")
    assert whole_run_downloads(glob_only) == ["release"] and "./AppKata-* isn't a file's name" in faults(glob_only)
    # every artifact, by a pattern
    star = _changed(was, "          path: out\n          merge-multiple: true\n",
                    "          pattern: \"*\"\n          path: out\n          merge-multiple: true\n")
    assert whole_run_downloads(star) == ["release"] and "it takes ['*']" in faults(star)
    # and by a pattern that starts with no name, however it is spelled
    for pattern in ("?*", "[a-z]*", "${{ matrix.any }}"):
        broad = _changed(ci, "          name: coverage\n          path: build/coverage\n",
                         f"          pattern: \"{pattern}\"\n          path: build/coverage\n")
        assert whole_run_downloads(broad) == ["site"], pattern
    # a pattern that takes what its job waits for, and with it the artifact of a job it doesn't wait for
    assert out_of_reach(_changed(ci, "          name: site\n          path: site\n",
                                 "          pattern: si*\n          path: site\n")) == ["pages: si*"]

    # an artifact of a job the release doesn't wait for, and one no job keeps
    tour = _changed(ci, "          name: signature\n          path: out\n", "          name: tour\n          path: out\n")
    assert out_of_reach(tour) == ["release: tour"] and "it takes ['appimage', 'windows', 'tour']" in faults(tour)
    renamed = _changed(ci, "          name: appimage\n          path: releases/", "          name: linux\n          path: releases/")
    assert out_of_reach(renamed) == ["sign: appimage", "release: appimage"]
    assert "appimage doesn't hold AppKata-1.2.3-x86_64.AppImage" in faults(renamed)
    assert out_of_reach(_changed(ci, "    needs: [sign]\n", "    needs: [version]\n")) == [
        "release: appimage", "release: windows", "release: signature"]
    assert out_of_reach(_changed(ci, "    needs: [changes, coverage, tour]\n", "    needs: [changes, coverage]\n")) == ["site: tour"]
    # a fourth artifact beside the three, and a download into another folder
    fourth = _changed(ci, "          name: signature\n          path: out\n",
                      "          name: signature\n          path: out\n"
                      "      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333\n"
                      "        with:\n          name: coverage\n          path: out\n")
    assert out_of_reach(fourth) == [] and "'coverage']" in faults(fourth)
    assert "a folder other than" in faults(_changed(ci, "          name: windows\n          path: out\n",
                                                    "          name: windows\n          path: win\n"))

    # a sixth file, a file short, a file no artifact holds, another version's, and a checksum unchecked
    last = '"AppKata-$v-setup.exe" "AppKata-$v-setup.exe.sha256"\n'
    assert "it attaches [" in faults(_changed(ci, last, last[:-1] + " durations.json\n"))
    assert "it attaches [" in faults(_changed(ci, last, '"AppKata-$v-setup.exe"\n'))
    assert "$OTHER-setup.exe isn't a file's name" in faults(_changed(ci, last, last.replace("$v-setup.exe\"", "$OTHER-setup.exe\"", 1)))
    assert "$v isn't the tag's version" in faults(_changed(ci, "          v=${GITHUB_REF_NAME#v}\n", "          v=$GITHUB_REF_NAME\n"))
    assert "the release is of v1" in faults(_changed(ci, 'gh release create "$GITHUB_REF_NAME"', "gh release create v1"))
    moved = _changed(ci, "          path: releases/AppKata-*-setup.exe*\n", "          path: releases/Setup-*.exe*\n")
    assert "windows doesn't hold AppKata-1.2.3-setup.exe" in faults(moved)
    unchecked = _changed(ci, ' "AppKata-$v-setup.exe.sha256"\n          gh release create', "\n          gh release create")
    assert "before the release it checks ['AppKata-$v-x86_64.AppImage.sha256']" in faults(unchecked)
    # without what makes it a draft, of a tag that is there, in this repository (the job checks nothing out)
    create = 'gh release create "$GITHUB_REF_NAME" --repo "$GITHUB_REPOSITORY" --draft --verify-tag \\\n'
    assert faults(_changed(ci, create, create.replace(" --draft", ""))) == "it isn't made with --draft"
    assert faults(_changed(ci, create, create.replace(" --verify-tag", ""))) == "it isn't made with --verify-tag"
    for repo in ("", " --repo owner/name"):
        other = _changed(ci, create, create.replace(' --repo "$GITHUB_REPOSITORY"', repo))
        assert faults(other) == "it isn't made with --repo $GITHUB_REPOSITORY"
    # the signature's artifact without the .asc, whose name the appimage's glob takes too: the sign job
    # still ends well on the second, and the release job would be the one to fail, after the signing
    for path in ("out/signature.sig", "out/AppKata-*-x86_64.AppImage"):
        unsigned = _changed(ci, "          path: out/AppKata-*-x86_64.AppImage.asc\n", f"          path: {path}\n")
        assert faults(unsigned) == "signature doesn't hold AppKata-1.2.3-x86_64.AppImage.asc"
    assert faults(_changed(ci, "          path: releases/AppKata-*-x86_64.AppImage*\n",
                           "          path: releases/AppKata-*-x86_64.AppImage\n")) == "appimage doesn't hold AppKata-1.2.3-x86_64.AppImage.sha256"

    # a release changed by another job: by gh however it is spelled, by the releases' API, by a release action
    echo = "          f=$(echo AppKata-*-x86_64.AppImage)\n"
    for line in ('gh release upload "$GITHUB_REF_NAME" "$f"', 'gh -R "$GITHUB_REPOSITORY" release create v1 "$f"',
                 'gh api -X POST "repos/$GITHUB_REPOSITORY/releases" -f tag_name=v1',
                 'curl -X POST "$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/releases"'):
        assert release_changers(_changed(ci, echo, echo + f"          {line}\n")) == ["sign", "release"], line
    step = "      - working-directory: out\n        env:\n          SIGNING_KEY:"
    action = _changed(ci, step, f"      - uses: example/upload-release-asset@{'0' * 40}\n" + step)
    assert release_changers(action) == ["sign", "release"]
    # and, since a script that a step runs is never read here, by its permission to: contents: write
    # on another job, every permission on one, or the workflow giving it to the jobs that ask for none
    reads = "      contents: read        # the releases, for their tours\n"
    assert contents_writers(_changed(ci, reads, "      contents: write\n")) == ["site", "release"]
    assert contents_writers(_changed(ci, "    environment: release\n", "    environment: release\n    permissions: write-all\n")) == [
        "sign", "release"]
    for top in ("permissions:\n  contents: write\n", "permissions: write-all\n", ""):
        loose = contents_writers(_changed(ci, "permissions:\n  contents: read\n", top))
        assert "tier1" in loose and "release" in loose and "site" not in loose and "pages" not in loose, top
    assert contents_writers(_changed(ci, "    permissions:\n      contents: write\n", "")) == []
