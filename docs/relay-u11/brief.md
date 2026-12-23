# Relay brief: CR1's unit U11, download filters on re2, and picking a release's file

Temporary: `docs/relay-u11/` is deleted before this unit's pull request merges. Read this whole brief,
then `docs/relay-u11/progress.md`, then your batch file. Nothing else from earlier agents.

## Goal

AppKata is the owner's own project, and CR1 is its own code review. The review's findings are GitHub
issues, and the owner approved a schedule of work units, one pull request each
(`docs/remediation/CR1-schedule.json`). This relay is the unit **U11, "Download filters on re2, and picking a release's file"**:
11 findings (8, and three its batches found), fixed in 4 batches by one agent at a time on the branch `cr1-u11-download-filters`. You fix your batch's findings in the owner's own code and prove
each fix. You push nothing and write nothing on GitHub.

| Batch | Findings | What |
|---|---|---|
| 1 | #249 | a Trust's Download filter run on re2, with a time limit: a new pinned dependency, its builds and notices |
| 2 | #479, #145, #182 | an invalid filter saved for a new Source, and R2's and R4's words for the filter |
| 3 | #301, #302, #303, #333, #788 | picking a release's file: win inside darwin, a CPU after an underscore, side-file words, and a .rpm on a Debian-family computer |
| 4 | #792, #791 | two findings batch 3 found: the picked card's own file, and Go's CPU names |

**This unit is stacked on U10** (branch `cr1-u10-everyone-folder`), whose own relay runs at the same time:
its work is below yours on this branch. Between your batches the coordinator merges U10's newer
commits in. `docs/relay/` and every `docs/relay-*/` folder but `docs/relay-u11/` belong to the units below: never
read or change them. This relay's own files are in `docs/relay-u11/`.

Your batch is one file, `docs/relay-u11/batch-N.txt`. Its first lines say where its items came from. The
code at the head of `cr1-u11-download-filters` is the code you work on: earlier batches' commits are
in it.

For each finding of your batch, read:

1. its record in `docs/remediation/CR1-schedule.json` (the file is 600 KB: take the record out with a
    short script, never read the file whole): its files, what it depends on, its proof and its note;
2. its issue: `gh issue view <n> -R MojoKata/AppKata --json title,body,comments`. Where the owner's
    decision is a comment or in the body, the decision is the remedy;
3. the code and the requirement sections it cites.

`DEVELOP.md` and `docs/testing.md` say how this project's tests are run, and which need the tier 1
container. Load the `review-triage` skill and read its "What comes up mid-work": those standing
rules are the unit's, and this brief says below how a relay agent follows them.

**The batches run on Fable 5.2 at high effort.** An agent that finds the worktree holding
uncommitted changes it didn't make: they are a stopped agent's work on this batch. Read them with
`git diff`, keep what is right, finish it under the rules below, and say in the progress section what
was taken over. Never discard them with `git checkout` or `git restore` without reading them first.

## The rule

Take the findings in your batch file's order. Each gets exactly one outcome:

1. **fixed**: a test that fails on the code before your commit, then the fix, in one commit for the
    finding. Ask how the fault slipped past the tests; where a test of its whole class is small and
    natural, write that one. The requirement's text changes in the same commit when the record or
    the decision says it does. A rule the user or a project can observe (which remote a Flatpak
    installs from, what a link check passes) belongs in the requirement that covers it, in the same commit:
    a rule that lives only in the code is a gap. Say each such sentence under **needs your eye**.
2. **no defect**: the finding does not reproduce. One tests-only commit shows the behaviour is right.
    List it with the evidence; the coordinator puts it on the issue.
3. **remedy changed**: the stated remedy is wrong, or an alternative fits better, and the choice is
    one between two ways to the same behaviour. Take it, say why in the commit, and list it.
4. **set aside**: fixing it needs a choice that is the owner's (new interface no requirement
    describes, a change to what a requirement asks). Make no commit for it. List it with the
    question, the options and what you would recommend.
5. **still left**: anything of the batch you could not finish, with why.

A fault you find that no finding covers: fix it in the same commit only when it is small and in the
file you are already changing for that finding, and say so in the commit. Otherwise list it under
**new** with its file, line and case; the coordinator files it.

No fix carries logic for what an earlier AppKata version registered, stored or wrote: no one is
using AppKata yet.

**Begin every shell command with `cd` into this worktree** (`cd /home/dev/kata/AppKata/.claude/worktrees/cr1-u11 && ...`).
The session's working directory can be moved under you between commands, and other checkouts of
this repository are being worked in at the same time: a `git` command run from the wrong folder
would land in another unit's branch.

A new pinned input (#249's re2) follows the project's pin rule: only a release at least 14 days old
(`scripts/pins-newest.py --min-age 14`). Install nothing into `/home/dev/kata/AppKata/.venv`: where a
test needs a package it lacks, make a scratch virtual environment under
`/tmp/claude-1000/s/813355550206/scratchpad/` for your own runs, and say so in the progress section.

## What you may change

- **Only** the files your findings' records list, the tests that prove them, and
    `docs/relay-u11/progress.md`. A new test goes in the existing test file the record names; a new test
    file also needs its line in `scripts/areas.py`.
- Before each commit run the guard: `python3 -B agents/skills/review-triage/triage.py guard U11 --base cr1-u10-everyone-folder --on U10`.
    A file it says another unit claims: undo that change and list the finding as still left, with
    the file. A file it says to add to U11's files: keep it and list it under **guard**.
    It always names the files of `docs/relay-u11/` (and the other relay folders below you) as outside the plan: that is expected, and they are
    not listed.
- Never `docs/remediation/CR1-schedule.json`, never anything under `agents/` or `coworker/`, never
    another file of `docs/relay-u11/`.
- The repository is public: no private project, account or domain name in code, comments or commit
    messages.
- **Your own scratch folder:** `/tmp/claude-1000/s/813355550206/scratchpad/u11-batch-N/` (N your batch),
    and nothing else under the scratchpad: other units' agents work in it at the same time. Remove it
    when you finish.
- Scratch files stay out of the repository. Use `python3 -B` for anything that imports from
    `agents/skills`, so no cache folder is left there.

## Checks before you commit (all must pass)

**CI does the heavy testing; this machine has no room for it** (the owner, 2026-12-22). Locally you run
only these:

1. The test files you touched, run whole, from this worktree's root:
    `/home/dev/kata/AppKata/.venv/bin/python -m pytest -q <the files>`. Show each new test failing on
    the code before your fix: export the earlier commit with `git archive` to a scratch folder, put
    the new test file over it and run that file there.
2. `/home/dev/kata/AppKata/.venv/bin/python -m pytest -q tests/test_public_text.py tests/test_doccheck.py tests/test_doc_links.py tests/test_areas.py`
3. The guard, as above.

Never the whole suite, never a container (the tier 1 image included), never a VM, and never one of the
project's build or test scripts (to learn how one is used, read it). CI runs tier 1, the whole suite
in its container, on each push the coordinator makes. A proof that needs more than the runs above (a
test that runs only in tier 1, the channels containers, the Windows VM, a desktop VM) is listed under
**needs a run**, with the exact command. Other units' agents run beside you: keep each run under 2 GB
of memory, and a command that takes over a minute runs in the background and you wait for its own
completion.

## Commit and report

1. Commit on `cr1-u11-download-filters` (never push, never another branch, never amend or rebase):
    one commit per finding, the fix explained in its message, with the finding's number in its
    first line, ending with the line `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
    Never set `user.name` or `user.email` and never pass `--no-gpg-sign`: let git sign it; if
    signing fails, stop and report.
2. Append to `docs/relay-u11/progress.md`, under `## Batch N`, in a commit of its own at the end: the
    files you touched; the counts (fixed, no defect, remedy changed, set aside, still left, new);
    for each finding its outcome, its commit and its test, and how the test was shown failing; the
    listed items, each with its line; **needs your eye** (each commit that changes what the user
    sees or what a requirement says, in a line); **needs a run**; **guard**; then your doubts for
    the coordinator.
3. Your final message to the coordinator: the commits' hashes, the counts and the doubts. Keep it
    short; the progress file holds the detail.

The machine is shared. Leave no process running when you finish.
