# Relay brief: CR1's follow-ups to U06, U10 and U11

Temporary: `docs/relay-fu/` is deleted before this pull request merges. Read this whole brief,
then `docs/relay-fu/decisions.md`, then `docs/relay-fu/progress.md`, then your batch file. Nothing else from earlier agents.

## Goal

AppKata is the owner's own project, and CR1 is its own code review. Its units U06 (#779), U10 (#780) and
U11 (#781) are a stack of pull requests that, by the owner's decision of 2026-12-23 (the pr-stack skill),
take no more fixes. Everything still open on them is fixed here, on the branch `cr1-followups`, stacked on
#781 (U11), in the schedule as unit **U51**: the owner's walk-thru answers (`docs/relay-fu/decisions.md`,
the remedy wherever it speaks), the findings of #779's pass 2, one of #780's last check, and two decided
issues (#793, #798). One agent at a time fixes one batch. You push nothing and write nothing on GitHub.

| Batch | Items | What |
|---|---|---|
| 1 | B1-1 (High), P1-3, P2-2, P2-6, F4-1 | U06's channels: a bundle's quietly added remote, a saved channel, the ID rule's reach, flatpak's languages, a flaky test |
| 2 | decision 12, P2-1, P2-1b, P2-3, P2-4, P2-5 | U06's link check: a commit or name in an address is settled by asking the forge, never by its shape |
| 3 | #793 (decision 5), decision 6, B1-2 (decision 7), K1-1 | U10's Windows: the elevated step only makes the Everyone folder, the leftover folder's message, the installer held open, a renamed app's switch |
| 4 | #798 (decision 8), decision 9 | U11's release files: a filter among runnable files only, what R4.2 doesn't read, and the plan asking when the top candidates are close |

**This branch is stacked on #781**, which is stacked on #780 and #779: their work is below yours. The
coordinator merges their newer heads (or master, as they land) in between your batches. `docs/relay/`
and every `docs/relay-*/` folder but `docs/relay-fu/` belong to others: never read or change them.

Your batch is one file, `docs/relay-fu/batch-N.txt`. Its lines name each item and where its record is.
The code at the head of `cr1-followups` is the code you work on: earlier batches' commits are in it.

For each item of your batch, read:

1. its record where the batch file says: a pr-review finding's record is in a work pad of the main checkout
    (`/home/dev/kata/AppKata/review/pr-779/` or `pr-780/`: `pass-1.json`, `pass-2.json`, and the unit files
    with each checker's verdict, whose corrections are the claim as it stands); a decided issue's is
    `gh issue view <n> -R MojoKata/AppKata --json title,body,comments`, where the owner's decision is a comment;
2. the owner's decision in `docs/relay-fu/decisions.md`, which is the remedy wherever it speaks;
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

**Begin every shell command with `cd` into this worktree** (`cd /home/dev/kata/AppKata/.claude/worktrees/cr1-fu && ...`).
The session's working directory can be moved under you between commands, and other checkouts of
this repository are being worked in at the same time: a `git` command run from the wrong folder
would land in another unit's branch.

## What you may change

- **Only** the files your findings' records list, the tests that prove them, and
    `docs/relay-fu/progress.md`. A new test goes in the existing test file the record names; a new test
    file also needs its line in `scripts/areas.py`.
- Before each commit run the guard: `python3 -B agents/skills/review-triage/triage.py guard U51 --base origin/cr1-u11-download-filters --on U11`.
    A file it says another unit claims: undo that change and list the finding as still left, with
    the file. A file it says to add to U51's files: keep it and list it under **guard**.
    It always names the files of `docs/relay-fu/` (and the other relay folders below you) as outside the plan: that is expected, and they are
    not listed.
- Never `docs/remediation/CR1-schedule.json`, never anything under `agents/` or `coworker/`, never
    another file of `docs/relay-fu/`.
- The repository is public: no private project, account or domain name in code, comments or commit
    messages.
- **Your own scratch folder:** `/tmp/claude-1000/s/813355550206/scratchpad/fu-batch-N/` (N your batch),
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

1. Commit on `cr1-followups` (never push, never another branch, never amend or rebase):
    one commit per finding, the fix explained in its message, with the finding's number in its
    first line, ending with the line `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
    Never set `user.name` or `user.email` and never pass `--no-gpg-sign`: let git sign it; if
    signing fails, stop and report.
2. Append to `docs/relay-fu/progress.md`, under `## Batch N`, in a commit of its own at the end: the
    files you touched; the counts (fixed, no defect, remedy changed, set aside, still left, new);
    for each finding its outcome, its commit and its test, and how the test was shown failing; the
    listed items, each with its line; **needs your eye** (each commit that changes what the user
    sees or what a requirement says, in a line); **needs a run**; **guard**; then your doubts for
    the coordinator.
3. Your final message to the coordinator: the commits' hashes, the counts and the doubts. Keep it
    short; the progress file holds the detail.

The machine is shared. Leave no process running when you finish.
