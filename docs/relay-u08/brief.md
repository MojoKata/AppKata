# Relay brief: CR1's unit U08, Trust signatures and keys

Temporary: `docs/relay-u08/` is deleted before this pull request merges. Read this whole brief,
then `docs/relay-u08/progress.md`, then your batch file. Nothing else from earlier agents.

## Goal

AppKata is the owner's own project, and CR1 is its own code review. This relay fixes the findings of the
schedule's unit **U08, "Trust signatures and keys"** (`docs/remediation/CR1-schedule.json`), on the branch
`cr1-u08-trust`, from master. The code is the Trust's signature checks: what a sync accepts
(`sync.py`, `gitsig.py`, `sshsig.py`), how a Trust's keys are found and read, and the test helpers that sign.
It is the project's most sensitive code: a wrong answer applies a change nobody signed. One agent at a time
fixes one batch. You push nothing and write nothing on GitHub.

| Batch | Findings | What |
|---|---|---|
| 1 | #227 (High), #255, #228 (High) | changes that arrive through a merge commit, the tests of a Trust's history, a URL taken as an option |
| 2 | #229, #230, #254, #169 | SSH signatures: a malformed one, an RSA key's size, the verifiers' tests, what R10.7 says |
| 3 | #252, #449, #840 | the signing helpers out of the product's package, the module's citations, and an SSH signature read strictly |
| 4 | #241 (decided), #242, #625, #623, #262 (decided), #288 | OpenPGP keys: fetched again, a subkey, gpg's home, a multi-key file, where keys are looked for, a missing key's signer |

`docs/relay/` and every `docs/relay-*/` folder but `docs/relay-u08/` belong to others: never read or change them.

Your batch is one file, `docs/relay-u08/batch-N.txt`. Its lines name each finding.
The code at the head of `cr1-u08-trust` is the code you work on: earlier batches' commits are in it.

For each finding of your batch, read:

1. its issue, `gh issue view <n> -R MojoKata/AppKata --json title,body,comments`: the finding, its
    remedy, and the owner's decision where a comment by the owner records one (that decision is the
    remedy wherever it speaks);
2. its record in the schedule (`docs/remediation/CR1-schedule.json`, `findings`): the files, the
    proof and the sort's note;
3. the code and the requirement sections it cites (`docs/requirements/R10-trust-and-the-appkata-md-file.md`
    above all).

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
    the decision says it does. A rule the user or a project can observe (which commits a sync
    accepts, where a key is looked for) belongs in the requirement that covers it, in the same commit:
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

**Begin every shell command with `cd` into this worktree** (`cd /home/dev/kata/AppKata/.claude/worktrees/cr1-u08 && ...`).
The session's working directory can be moved under you between commands, and other checkouts of
this repository are being worked in at the same time: a `git` command run from the wrong folder
would land in another unit's branch.

## What you may change

- **Only** the files your findings' records list, the tests that prove them, and
    `docs/relay-u08/progress.md`. A new test goes in the existing test file the record names; a new test
    file also needs its line in `scripts/areas.py`.
- Before each commit run the guard: `python3 -B agents/skills/review-triage/triage.py guard U08 --base upstream/master`.
    A file it says another unit claims: undo that change and list the finding as still left, with
    the file. A file it says to add to U08's files: keep it and list it under **guard**.
    It always names the files of `docs/relay-u08/` as outside the plan: that is expected, and they are
    not listed.
- Never `docs/remediation/CR1-schedule.json`, never anything under `agents/` or `coworker/`, never
    another file of `docs/relay-u08/`.
- The repository is public: no private project, account or domain name in code, comments or commit
    messages.
- **Your own scratch folder:** `/tmp/claude-1000/s/813355550206/scratchpad/u08-batch-N/` (N your batch),
    and nothing else under the scratchpad: other units' agents work in it at the same time. Remove it
    when you finish.
- Scratch files stay out of the repository. Use `python3 -B` for anything that imports from
    `agents/skills`, so no cache folder is left there.

## Checks before you commit (all must pass)

**CI does the heavy testing; this machine has no room for it** (the owner, 2026-12-22). Locally you run
only these:

1. The test files you touched, run whole, from this worktree's root:
    `APPKATA_SKIPS=tier1 /home/dev/kata/AppKata/.venv/bin/python -m pytest -q <the files>` (`APPKATA_SKIPS=tier1` holds every skip to `tests/skips/tier1.txt`, as CI does: a new test that skips here needs its line there, and one that skips on Windows its line in `tests/skips/windows.txt`). Show each new test failing on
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

1. Commit on `cr1-u08-trust` (never push, never another branch, never amend or rebase):
    one commit per finding, the fix explained in its message, with the finding's number in its
    first line, ending with the line `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
    Never set `user.name` or `user.email` and never pass `--no-gpg-sign`: let git sign it; if
    signing fails, stop and report.
2. Append to `docs/relay-u08/progress.md`, under `## Batch N`, in a commit of its own at the end: the
    files you touched; the counts (fixed, no defect, remedy changed, set aside, still left, new);
    for each finding its outcome, its commit and its test, and how the test was shown failing; the
    listed items, each with its line; **needs your eye** (each commit that changes what the user
    sees or what a requirement says, in a line); **needs a run**; **guard**; then your doubts for
    the coordinator.
3. Your final message to the coordinator: the commits' hashes, the counts and the doubts. Keep it
    short; the progress file holds the detail.

The machine is shared. Leave no process running when you finish.
