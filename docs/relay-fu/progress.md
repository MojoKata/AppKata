# Relay progress: CR1's follow-ups to U06, U10 and U11 (U51)

4 batches, from the owner's walk thru of 2026-12-23 and the open findings of #779's pass 2 and #780's last check, stacked on #781 at `ec784bb`.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

U06's channels: B1-1 (High), P1-3, P2-2, P2-6, F4-1. Fable 5.2, high. Dec 23, 1:32 AM to 2:20 AM.

At the batch's head (`bbd4e83`): `tests/test_channels.py`, `tests/test_install_review.py`, `tests/test_channel_ui.py`,
`tests/test_backend.py`, `tests/test_dialog_contract.py` and `tests/test_core.py` run whole, 1758 passed; the four
document checks, 26 passed; the guard as doubt 2 has it. No container, VM, build script or whole suite was run.

**Files touched:** `src/appkata_core/flatpak.py`, `src/appkata_core/install.py`, `src/appkata_core/channels.py`,
`src/appkata/backend.py`, `src/appkata/channelui.py` (a docstring), `scripts/channels_e2e.py`,
`docs/requirements/R16-package-channels.md`, `docs/requirements/R4-installing-updating-and-uninstalling.md`,
`tests/test_channels.py`, `tests/test_install_review.py`, `tests/test_channel_ui.py`, `tests/test_backend.py`.

**Counts:** fixed 5, no defect 0, remedy changed 0, set aside 0, still left 0, new 3.

### The findings

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| B1-1 (High) | fixed: the record's (b) and (c) | `a0db254` | `tests/test_install_review.py`: `test_a_flatpak_bundle_leaves_no_remote_behind_but_its_apps_own` (7 cases), `test_a_flatpak_bundle_isnt_installed_where_flatpak_cant_list_the_remotes`; `tests/test_channels.py`: `test_flathub_is_the_remote_named_flathub_that_fetches_from_flathubs_own_repository` (10 addresses), `test_a_remote_of_another_name_is_no_flathub_at_flathubs_address_either`, `test_nothing_is_installed_or_read_from_a_remote_that_has_flathubs_name_and_isnt_flathub` (6); `tests/test_channel_ui.py`: `test_the_card_of_a_flathub_flatpak_says_so_where_the_users_flathub_remote_isnt_flathub` | `git archive 00c45c3`, the four test files over it: 8 + 18 failed. The bundle's: "DID NOT RAISE InstallError" (the remote stays, the app is installed). Flathub's: the card's facts read from the other repository, `KeyError: 'unavailable'`, and the new functions missing |
| P1-3 | fixed: decision 3 | `d1fb1d9` | `tests/test_backend.py`: `test_a_saved_channel_is_installed_unasked_only_for_the_card_it_was_chosen_from` (4 × 2) | `git archive a0db254`, the test file over it: 8 failed (`KeyError: 'value'`, what is saved). With that one line out of the scratch copy, the six changed cases fail on the behaviour: "Demo 9.0 installed" / "Demo 1.0 installed" with one plan, no dialog |
| P2-2 | fixed: decision 4 | `8b6da83` | `tests/test_channels.py`: `test_the_id_alone_doesnt_match_a_build_from_a_source_the_project_didnt_make` (5), `test_while_the_forge_cant_be_asked_about_a_commit_what_the_id_said_stays` (3); `test_a_source_of_the_apps_own_project_counts_by_what_it_names_to_build` expects the new detail | `git archive d1fb1d9`, the test file over it: 8 failed, `('matches', "same ID as the project's metainfo")` for `('unchecked', "a source the project didn't make")` |
| P2-6 | fixed: the remedy as written | `d358930` | `tests/test_channels.py`: `test_flatpak_is_asked_in_its_own_untranslated_words_and_fetches_the_users_languages` (12 sessions, 5 new; each held to GLib's answer for the session's own environment) | `git archive 8b6da83`, the test file over it: 10 failed on the `LANGUAGE` given. With that check out of the scratch copy, the record's four sessions fail on what GLib fetches: `['de']` for `['de', 'fr']`, `['en']` for `['de', 'en']`, `[]` for `['de']` twice |
| F4-1 | fixed: the remedy as written (tests only) | `bbd4e83` | `tests/test_channels.py`: `test_a_pending_builds_date_and_permissions_are_those_of_the_copys_own_branch` | A scratch plugin makes each sync wait until the next whole second has begun: as written (`git archive d358930`) the three cases fail, each a second apart; with the date read once they pass under the same plugin |

B1-1 took (b) of the record's "(a) or (b)", with (c): with `--no-deps` flatpak installs the app without
looking for its runtime (`add_deps` returns at once, flatpak 1.14.6 `flatpak-transaction.c:2572`), so AppKata
would have to find and install runtimes itself. (b) leaves the command as it is and holds the outcome.
flatpak's side was read again in its 1.14.6 source (fetched to scratch): the bundle's repository is set up
before the remote of the bundle's own app, that one is `no-enumerate` and named `<last part of the ID>-origin`,
and a repository file can't make a `no-enumerate` remote.

### Needs your eye

- `a0db254` (B1-1): **R4.3.2** gains a paragraph: a bundle adds no remote; one that is new after the install
    is taken out with everything installed from it, and the install fails with "This Flatpak bundle set up a
    remote of its own on this computer, <remote> (<address>). AppKata took it out again, with what was
    installed from it, and didn't install the app". Two more messages exist only in the code: the one for a
    remote that couldn't be taken out ("... and AppKata couldn't take all of it out again: <names> is still
    there. The app was not installed"), and "flatpak couldn't list your remotes and apps ... nothing was installed".
- `a0db254` (B1-1): **R16.1.2** now says "nothing it installs adds one (R4.3.2)" and "Flathub is the remote
    named `flathub` that fetches from Flathub's own repository, `https://dl.flathub.org/repo/`. A remote of
    that name with any other address is not Flathub". The address is compared exactly (but for its last
    slash): a user whose `flathub` remote points at a mirror of Flathub is told it isn't Flathub.
- `a0db254` (B1-1): **R16.3.4** gains a paragraph: the card of a Flathub Flatpak is dimmed with "Your flathub
    Flatpak remote isn't Flathub: it fetches from <address>", "Add Flathub?" isn't asked, nothing is installed,
    and nothing a card or the link check shows is read from such a remote. **R16.3.6**: such a remote "counts
    as having [signature checking] off", so its copies are Unverified.
- `d1fb1d9` (P1-3): **R16.3.3** gains a paragraph: "A channel is saved as the card it was chosen from: the
    Flatpak's app ID and remote, or the package's name. **Install** goes through it without asking only while
    the card offered now has the same ones and its link check (R16.1.4) hasn't failed. Otherwise the install
    is decided as a first one". The dialog then opens on a first install's pick, not on the saved channel's card.
- `8b6da83` (P2-2): **R16.1.4**: a link whose only source of the project doesn't count is Unchecked with the
    detail "a source the project didn't make", which the ID alone doesn't match; "Where the forge couldn't be
    asked about a commit (an outage), nothing is said of the build yet, and what the ID said before stays
    until the forge answers". Links that read "Matches the project" by their ID alone can now read Unchecked.
- `d358930` (P2-6): no requirement (untraced, as the finding says). flatpak now runs with a `LANGUAGE` made
    of the session's own locales wherever the session set none.

### New

- **A copy from a remote named `flathub` that isn't Flathub is still labelled Flathub's.** A Flatpak installed
    outside AppKata from such a remote and then adopted (`src/appkata_core/foreign.py`, `adopt`), or one sync
    finds changed (`src/appkata_core/sync.py:579`, `rec["remote"] = i.origin`), keeps `remote: flathub` in its
    record, so `src/appkata_core/catalog.py:156-163` (`channel_view`) labels it "Flathub · verified" or
    "· community" and shows Flathub's link check for it. Since `a0db254` its chip is Unverified and AppKata
    installs nothing from such a remote, but the label is by the name alone. Fixing it needs the record to
    keep what the remote was, which is outside B1-1's files' small change.
- **flatpak adds a bundle's own key to the remote of a copy that is already installed.** flatpak 1.14.6,
    `common/flatpak-dir.c:9982-9997` (`flatpak_dir_ensure_bundle_remote`): where the bundle's app is already
    installed for the user, its origin is reused and the bundle's GPG key is imported into that remote
    ("otherwise the pull will fail"). So a release's signed bundle of an app the user has from Flathub adds
    its key to the user's `flathub` remote. `install._install_bundle` (`src/appkata_core/install.py`) doesn't
    see it: no remote is new. Read only, not run; the remote still fetches from Flathub's own address, so
    probably Low.
- **A question for the owner: a bundle that needs Flathub, where the user has none of their own.** The usual
    release bundle names Flathub as its runtime's repository. Where Flathub is set up for all users only (Linux
    Mint as shipped), flatpak adds it as the user's remote, and since `a0db254` AppKata takes it out and the
    bundle doesn't install until the user has Flathub of their own. A: keep it so (as committed; the message
    names the remote and its address). B: where the remote the bundle brought is Flathub by name and address,
    ask "Add Flathub?" (R16.3.4's question), add it AppKata's own way on Yes, and install the bundle again.
    Recommend B, as a change of its own: it is a new step in the release road, and R4.3.2 would say so.

### Needs a run

- `scripts/test-channels.sh ubuntu` (CI's `channels` job; the one run with flatpak, Ubuntu 24.04's 1.14.6).
    `scripts/channels_e2e.py` has two changes that were never run here: `a_bundle_that_brings_a_remote`, the
    real proof of B1-1 (a bundle built with `--runtime-repo`, installed by flatpak alone, where the remote
    `flathub` must appear, then through AppKata, where it must not and nothing is installed), and
    `flathub_for_all_users_alone`, which now gives the local repository's address as Flathub's for its part,
    since Flathub is known by its address.
- Every existing bundle install in that run also proves that the remote of a bundle's own app is listed as
    `no-enumerate` by the flatpak there: if it weren't, `bundle_from_a_release` would fail with the new message.
- Not run: that gettext ignores `LANGUAGE` while `LC_MESSAGES` is C (P2-6). The review's checker ran it;
    the test here holds the languages GLib gives, not flatpak's words.

### Guard

Nothing to add: every file of this batch is in U51's `files`.

### Doubts

1. **The work pad of #779 went away mid-batch.** `/home/dev/kata/AppKata/review/pr-779/` was there at 1:32 AM
    and gone at 1:34 AM (#779 had merged as `ff4e259`, and another session's cleanup removed the pad). B1-1's
    record had been read whole by then. P2-6's and F4-1's were read from pass 2's line comments on #779. **P1-3's
    and P2-2's records were never read**: both were done from decisions 3 and 4 alone, and each defect was
    reproduced by its test before the fix. If the pad is kept anywhere, check them against it (P1-3 "with B1-4
    joined" in particular: B1-4 was not seen).
2. **The guard stops before any change of this batch**: "tests/test_ci_times.py is outside U51's plan, and U38
    claims it", and the same of `tests/test_workflows.py`, both from the merges below this branch. Its output
    was the same after every commit here.
3. **The shared venv has no `re2`** (google-re2, U11's dependency): without it 104 tests of `tests/test_core.py`
    and 19 of `tests/test_backend.py` fail there, each with "No module named 're2'", whatever this batch
    changed. The runs here had the pinned wheel (`packaging/versions.env`) in the batch's scratch folder on
    `PYTHONPATH`; the venv itself was left as it is.
4. **B1-1 holds the outcome after the fact.** While the bundle installs, the remote is there, and an AppKata
    killed in that time leaves it (Flathub by its address still holds then). A remote the user adds by hand
    during those seconds would be taken for the bundle's.
5. **P2-2's detail is shown nowhere**, as "a source it can't place" isn't: the screens show a detail only for
    a mismatch. The link just reads Unchecked.
6. **P1-3 and a choice saved earlier**: one saved without an app ID matches no card, so the dialog opens once
    (no logic for an earlier form, as the brief says).
7. `#779` merged to master while this batch ran: these commits are on its head as this branch had it (`2d02dcf`).

### The coordinator, after batch 1

Checked at `897a32a`: the transcript ran on Fable 5.2 throughout. The project's `.venv` now has google-re2 1.1.20261208 (U11's pin), so every later batch runs its tests there with no `PYTHONPATH` trick. Doubt 1: the coordinator removed #779's work pad at its cleanup while this batch still read it; my slip. Decisions 3 and 4 in `docs/relay-fu/decisions.md` are the whole of P1-3's and P2-2's remedy (P1-3's "with B1-4 joined" is the second Install running another app ID, which decision 3's card match covers), so nothing is lost. #780's and #781's pads stay until this relay ends. Doubt 3: the guard's U38 lines (`tests/test_ci_times.py`, `tests/test_workflows.py`) came with master's #783 through the merges below; ignore them. Doubt 5 (a bundle that needs Flathub where the user has none) is the owner's: asked; the branch keeps A (as committed) until the answer. Doubt 6 (Flathub's address compared exactly; a mirror isn't Flathub) goes under Needs your eye. The two listed faults are filed as #817 and #818 (U27).

## Batch 2

U06's link check: decision 12, P2-1, P2-1b, P2-3, P2-4, P2-5. Fable 5.2, high. Dec 23, 2:22 AM to 3:04 AM.

At the batch's head (`a651356`): `tests/test_channels.py` run whole, 578 passed; the four document checks, 26 passed;
the guard as batch 1's doubt 2 has it (the two U38 lines, nothing else). After decision 12's commit, once:
`tests/test_backend.py`, `tests/test_core.py`, `tests/test_channel_ui.py`, `tests/test_install_review.py` and
`tests/test_dialog_contract.py`, to see whether a Sync's new requests reached them: all passed, none changed.
No container, VM, build script or whole suite was run.

**Files touched:** `src/appkata_core/channels.py`, `docs/requirements/R16-package-channels.md`, `tests/test_channels.py`.

**Counts:** fixed 6, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.

### The findings

"Before" is a `git archive` tree of the commit named, with the new test file over it, and the new R16 text too,
so that a case fails on what the code does and not on a sentence that isn't there yet.

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| decision 12 | fixed: as decided, with the choices under doubts 1 to 4 | `5462d5b` | `tests/test_channels.py`: `test_a_source_of_the_apps_own_project_counts_by_what_it_names_to_build` (51 sources now, 52 in its commit, each with what GitHub was asked), `test_the_forge_is_asked_each_question_once_and_ten_at_most_about_one_build`, `test_forgejo_and_gitea_are_asked_about_a_name_and_to_compare_a_commit` (2), `test_whose_a_commit_is_is_asked_of_the_apps_own_forge_and_an_outage_leaves_it_for_the_next_sync` (GitLab's names, a forge of no known type, the type from the last fetch) | `e2a6aa7`: 37 of the 52 fail, with the three others. The decision's own cases: `archive/2024.tar.gz` is `unchecked` for `matches`; a tag the project doesn't have is `matches` for `unchecked`; a commit at the newest release's tag, and one on another branch, `unchecked` for `matches`; Forgejo's tag `matches` with nothing asked |
| P2-1 | fixed: the remedy as written (escapes decoded; a name git lets no ref have is nobody's, which is the operators and the alternative's "what a ref name may hold" together) | `dfddd26` | `test_a_commit_written_as_a_git_revision_or_in_percent_escapes_is_no_name_of_the_projects` (17 of its 21 cases) | `5462d5b`: 17 fail. `%61rchive/<commit>~0.tar.gz` is `matches`; a tag written `v%32` is `unchecked`; the rest are asked about as tags of that spelling (`/git/ref/tags/<commit>%7E0`) where nothing is to be asked. `e2a6aa7`: 16 are `matches`, the finding itself, the git ones with "Built by" `<commit>~0` |
| P2-1b | fixed by `5462d5b` and `dfddd26` (one fix with P2-1, as both findings say); its own cases in a tests-only commit | `f52b194` | the same test, its four cases of GitHub's host for archives | `e2a6aa7`: 4 fail, each `matches`. `5462d5b`: 4 fail on what is asked. They pass on `dfddd26` |
| P2-3 | fixed: the remedy as written | `75ee6cc` | `test_only_a_forges_own_ways_of_serving_a_projects_code_count` (16 paths that don't count, 6 that do) | `f52b194`: 10 fail, 9 of them `matches`: Forgejo's and Gitea's `attachments/<uuid>`, GitLab's job artifacts, `compare/main...someone:fork.patch`, a wiki's page, `releases/tag/v2`, `archive` alone |
| P2-4 | fixed: the remedy as written | `1541346` | `test_an_encoded_slash_after_an_addresss_path_doesnt_make_it_one_that_cant_be_read` (12) | `75ee6cc`: 7 fail, each `unchecked: "a source it can't place"`, the finding's SourceForge address among them |
| P2-5 | fixed by `5462d5b` ("with one rule", as decision 12 has it); its own cases in a tests-only commit | `a651356` | `test_a_folder_or_file_of_hex_digits_inside_a_tags_tree_is_no_commit` (12) | `e2a6aa7`: 12 fail, 8 of them `unchecked` for `matches` (the finding's `raw/<tag>/data/icons/64/app.png` and `patches/add.patch`). They pass on `5462d5b` |

What decision 12's commit does, in short: `_names` gives, for a source of the project, the names to ask about, read
where the forge reads them; `_Forge` asks (GitHub `git/ref/tags|heads/<name>`, GitLab `repository/tags|branches/<name>`,
Forgejo and Gitea `tags|branches/<name>`; a commit: GitLab's refs call, the others `compare/<base>...<commit>` with
`HEAD`, the tags of the three newest releases in `apps.releases`, then the branches), keeps each answer, and stops
at ten requests for the build. The answers' forms were checked against the forges themselves, read only and
without a token (see Needs a run).

### Needs your eye

- `5462d5b` (decision 12): **R16.1.4**'s paragraph on what a source names is rewritten: "Any other name is settled
    by asking the project's forge what it is, never by how it looks", then three points (a tag or a branch; a
    commit; anything else), then "At most ten requests are made to the forge for one build, and a name they
    haven't settled doesn't count". **R16.1.5**: "What a source of the project names (R16.1.4) is asked of the
    app's forge with it, through the forge's API: a request or two for a tag or a branch and more for a commit,
    ten at most for one build, each asked once".
- `5462d5b`: what a user can see change. A link whose manifest names **a tag the project doesn't have** is now
    Unchecked. A build pinned to **a commit on a release branch or at a release's tag** now matches on GitHub, and
    one pinned to a commit can match on **Forgejo and Gitea** at all. **Any name on a forge AppKata can't ask**
    (no type from the Source, from the last fetch, or from the host) no longer counts: `tag: v2` there read
    "Matches the project" and is now Unchecked, "a source the project didn't make", which the ID alone doesn't
    match either. Only a release's file, and a git source that names nothing, count there.
- `5462d5b`: **the link check now uses the forge's API**, where it used none but for a commit: one request for
    the usual build (a tag), ten for the worst. On GitHub without a token that is the 60 an hour a Sync's own
    requests share (R2.4.1). A limit reached is an outage: the question waits for the next sync.
- `dfddd26` (P2-1): **R16.1.4** gains "with its percent escapes read as the forge reads them", and among what
    doesn't count "a name git lets no tag or branch have, which a git revision is (`<commit>~0`, `<commit>^0`,
    `main@{0}`) and about which nobody is asked".
- `75ee6cc` (P2-3): **R16.1.4** gains "or a file anyone attached to its tracker. Only a forge's own ways of
    serving a project's code count: ..." with the list, and "Any other address under the project's doesn't
    count: ...". Two real habits this ends: a GitLab project's tarball kept under `uploads/<secret>/` (many
    do that for their releases), and a Forgejo or Gitea release's file given by its `attachments/<uuid>`
    address, are now Unchecked, and the ID alone doesn't match them. The release forms that count are four:
    `releases/download/<tag>/<file>`, GitHub's `releases/latest/download/<file>`, GitLab's
    `releases/<tag>/downloads/<file>` and `releases/permalink/latest/downloads/<file>`; the last three are
    mine to have added to the remedy's one.
- `1541346` (P2-4): **R16.1.4** gains "An address can't be read when its host or its path has an encoded or a
    backward slash (`%2F`, `%5C`, `\`) ... What follows a `?` or a `#` is no part of the host or the project".
    A fork's archive with such a query is a warning again (it was Unchecked).

### New

- **An address of a forge's API or package registry is read as "another project".**
    `src/appkata_core/channels.py:254` (`project_of`): `https://gitlab.com/api/v4/projects/123/packages/generic/app/1.0/app.tar.gz`
    is the project `gitlab.com/api/v4`, and `https://codeberg.org/api/packages/owner/generic/app/1.0/app.tar.gz` is
    `codeberg.org/api/packages`, so a Flatpak (or a package) built from its own project's package registry gets
    the warning "its build comes from gitlab.com/api/v4", and is never Recommended. Run here with `project_of`
    and `_judge` alone; the same before this batch. R16.1.4 says only another project on a forge fails a check.
    Whether such an address counts for nothing or can't be placed is a choice, so it isn't fixed here.

### Needs a run

- Nothing here needs a container or a VM: the link check's tests are fakes of the forges, and CI's tier 1 runs
    them with the whole suite.
- What no CI job proves is that the forges answer as the fakes do. Run here once, read only, without a token,
    from a scratch script calling `_Forge.made` (Dec 23, 3:02 AM): on github.com/cli/cli a tag, a tag's
    archive, a branch's archive, a file of a tag and the commit of `v2.40.0` count (1, 1, 2, 1 and 1 requests),
    `tag: v2.40` doesn't (2), the head of its unmerged pull request 15416 as an archive doesn't after 10
    requests, and `<that commit>~0` doesn't with none; on codeberg.org/forgejo/forgejo a tag, a branch with a
    `/` and the commit of `v9.0.0` (on no default branch: `compare/HEAD`, then `compare/v9.0.0`) count, and a
    commit it doesn't have doesn't (1). gitlab.com's `repository/tags/<name>` and `branches/<name>` were asked
    with curl (200 with `name`, 404). Also checked on github.com: `raw/pull/<n>/head/...` is 404,
    `archive/heads/<branch>.tar.gz` and `archive/tags/<tag>.tar.gz` are served, `archive/<tag>.tgz` isn't.
- Not run: a Gitea that isn't Forgejo, a GitHub Enterprise, flatpak-builder itself.

### Guard

Nothing to add: the three files are in U51's `files`.

### Doubts

1. **Decision 12's numbers and order are mine.** "A fixed number of calls" is ten for one build, all its
    sources and names together. "The release's tag" is the tags of the three newest releases the last fetch
    kept (`apps.releases`); the check isn't told which release a Flatpak's build is of. The order is the
    default branch, those tags, then the branches as the forge lists them (GitHub's first 100, Forgejo's first
    50): a commit only a late branch of a many-branched project holds fails closed.
2. **A forge that can't be asked.** The decision doesn't say; I read "never by its shape" as "then it doesn't
    count", as R16.1.4 already had it of a commit. The type is the Source's, else the one the last fetch found
    (`apps.forge`, new here), else the host's own, so it is mostly an app that never synced, Bitbucket and
    sourcehut. If the owner would rather keep round 1's rule there, it is one branch in `_Forge.made`.
3. **A name with a `/` still counts only under `heads/` or `tags/`** (`release/2.x` doesn't;
    `refs/heads/release/2.x` does). Asking would settle that the project has such a branch, but git and GitHub
    look a name up under `refs/` first (`pull/7/head` is the pull request's), and which names others can make
    there isn't a list AppKata has. Round 1's rule and its sentence are kept.
4. **P2-1b and P2-5 are tests-only commits.** Decision 12's rule fixes both in its own commit, as the decision
    says of P2-5 and as P2-1b's "one fix with P2-1" allows; I gave each its commit and its failing run on
    `e2a6aa7` to keep one commit a finding. Decision 12's commit also kept round 1's reading of "any other
    path" for one commit, so that P2-3's commit is the one that takes it out.
5. **An outage that an address can choose.** Forgejo's compare answers with every commit and file of the
    difference, with no paging (353 KB for 93 commits; one far comparison answered 504 here). A commit far from
    every base may time out at each sync, which is an outage: nothing is kept, and by decision 4 what the ID
    said stays. GitHub's is asked for an empty page. A 400 or 422 from a forge is read as "no such thing", so
    nothing rests on that.
6. **The requests could be fewer**: a tag the last fetch kept as a release's could count unasked, since the
    forge said so then. Not done: the decision says to ask, and it would make the test of every usual build
    one of the shortcut.
7. **Existing tests changed with decision 12**, beyond the table: `LINK_CHECKS`'s "its own project on a forge
    of its own" builds from a release's file now (a tag there can't be asked about), the GitLab subgroup's case
    and `test_the_apps_own_host_is_the_one_that_is_reached_too` name nothing, and the gedit, KeePassXC and
    LocalSend tests have their forge's answer for the tag they name, with the request in the lists they hold.
8. **About 35 requests to api.github.com from this machine without a token** between 2:28 AM and 3:02 AM
    (the probes and the one live run), of the 60 an hour its address has.
9. `raw/<name>/...` and `blob/<name>/...` ask about the first part alone (or the parts after `refs/heads/` or
    `refs/tags/`, each length in turn). A forge that would read a longer name there isn't ruled out by a
    request; on GitHub `raw/pull/<n>/head/...` is 404.

### The coordinator, after batch 2

Checked at `0cb00de`: the transcript ran on Fable 5.2 throughout; `tests/test_channels.py` and the four document checks pass (604); the guard shows only the two U38 lines. The new fault is filed as #819 (U27). Doubts 1–3, 5 and 7 stand and go under Needs your eye: ten requests a build and the three newest release tags; a forge that can't be asked makes a name not count; names with a `/`; Forgejo's unpaged compare (an outage keeps the ID's match); GitLab `uploads/` and Forgejo `attachments/` release files now Unchecked. Doubt 6 (the forge requests the link check now spends: up to ten a build against GitHub's 60 an hour without a token) joins batch 4 as decision 12's follow-up: keep an answer for a commit or tag across syncs (a commit's answer doesn't change), and count a release tag the last fetch already holds without asking. Doubt 10's two leftover `gpg-agent` processes are an older test run's, not this relay's; left alone.

## Batch 3

U10's Windows: #793 (decision 5), decision 6, B1-2 (decision 7), K1-1. Fable 5.2, high. Dec 23, 3:06 AM to 3:22 AM.

**One of the four is done, and three are still left for one reason: this branch doesn't hold #780's last round.**
`cr1-followups` holds #780 as it was at `ed585c3`. The five commits of #780's round 1 (`eb8359d`, `f9cf2f4`,
`4774260`, `582366c`, `fa6e1ce`) are on `origin/cr1-u10-everyone-folder` (head `091904f`) and in neither #781
(`ec784bb`) nor this branch (`git merge-base --is-ancestor fa6e1ce HEAD` fails). The three items are changes to
that round's own code, so they wait for the merge, which is the coordinator's (see Still left and doubt 1).

At the batch's head (`6ddd1af`): `tests/test_windows.py` run whole, 220 passed, 7 skipped (the 7 need Windows);
the four document checks, 26 passed; the guard as under Guard. No container, VM, build script or whole suite
was run, and no PowerShell or Windows call was run anywhere.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `docs/requirements/R15-windows.md`,
`tests/test_windows.py`.

**Counts:** fixed 1, no defect 0, remedy changed 0, set aside 0, still left 3, new 1.

### The findings

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #793 (decision 5) | still left | none | none | see Still left |
| decision 6 | still left | none | none | see Still left |
| B1-2 (decision 7) | fixed: the record's B, as decided | `6ddd1af` | `tests/test_windows.py`: `test_an_installer_appkata_doesnt_elevate_is_started_with_its_download_held_open_until_it_exits` (8 kinds and scopes), `test_an_installer_appkata_doesnt_elevate_isnt_started_when_its_download_is_no_longer_the_file_that_was_checked` (3 swaps × 4 installers), `test_a_download_is_held_shared_for_reading_alone_and_nobody_writes_to_it_deletes_it_or_renames_it_meanwhile` | `git archive 37533e8`, the test file and the new R15 text over it: 21 failed. 8 with nothing held as the installer is started (`[[]]` for `[[(<the download>, 44)]]`); 12 with "DID NOT RAISE InstallError" (the swapped file, the missing one and the folder are each started); 1 on `FILE_SHARE_READ`, which isn't there |
| K1-1 | still left | none | none | see Still left |

What B1-2's commit does: `windows.open_held` opens the download through `_winapi.CreateFile` with
`GENERIC_READ`, share mode `FILE_SHARE_READ` alone and `OPEN_EXISTING`, and makes a Python file of the handle
(`msvcrt.open_osfhandle`); `windows.run_held` reads it once more for its SHA-256 (`checked_length`, as
`run_elevated` does), returns `CHANGED` when it differs, and otherwise calls `shell_execute` as before and keeps
the file open until that returns. `install._run_installer` calls it wherever it doesn't elevate. Off Windows
`open_held` only opens the file, and the test of what Windows is asked uses stand-ins for `_winapi` and `msvcrt`.

### Still left

- **#793 (decision 5).** The existing-folder branch to take out is in `_EVERYONE_FOLDER`, which `eb8359d`
    rewrote around `NtCreateFile` and open folders (`Opened`, `fa6e1ce:src/appkata_core/windows.py:1131`); here
    the script is still the one before it (`[IO.Directory]::CreateDirectory`, `windows.py:1127-1156` now). A fix
    made on this text would have to be made again, by hand, in a PowerShell script nobody here can run, when
    round 1 comes in. The same of its tests (`test_the_everyone_folder_is_made_and_set_right_...`, changed by
    `eb8359d` and `fa6e1ce`) and of R15.4.3, whose paragraphs round 1 also changed.
- **Decision 6.** The refusal it words is the one `4774260` (P1-6) rewrote: `already_there`
    (`fa6e1ce:src/appkata_core/windows.py:1295`) isn't here, and `secure_folder` still says "it is already there,
    and no app AppKata installed is in it" for every owner (`windows.py:1318` now).
- **K1-1.** It is a regression of `f9cf2f4`, which isn't here: the take-back's
    `SELECT name FROM installs` (`fa6e1ce:src/appkata_core/install.py:1568`) doesn't exist on this branch, where
    the take-back still takes the name from `app`. The record's case can't fail here (its own check ran it on
    `ed585c3`'s code: "the take-back asks nothing"), so no test could be shown failing.

### Needs your eye

- `6ddd1af` (B1-2): **R15.7.5**'s last paragraph gains: "AppKata can't tell which installer will ask, so every
    installer it starts without administrator rights is started with its download held open: AppKata opens the
    file shared for reading alone, reads it once more for its SHA-256, and keeps it open until the installer
    exits. While it is held, Windows lets no other program write to the file, delete it, rename it or replace
    it, or rename or delete a folder above it: not while Windows' prompt waits, and not while the installer
    runs. A download that changed after AppKata's check is not started, and the install fails with R4.4's
    message. One that can't be opened so (it is gone, a folder is at its path, or another program has it open
    to write to it or to delete it) is not started either, and the install fails with "couldn't run the
    installer" and Windows' reason."
- `6ddd1af`: what a user can see change. **Every** installer AppKata starts unelevated is held, not only one
    that turns out to ask for rights: NSIS, WiX Burn, InstallShield, an unknown `.exe`, Squirrel, and Inno Setup,
    electron-builder and an `.msi` for Just me. An install now **fails where another program has the download
    open to write** at that moment ("couldn't run the installer: [WinError 32] The process cannot access the
    file because it is being used by another process"); it used to start. No message is new: the changed file's
    is R4.4's, the other is the installer road's own.

### New

- **A junction that was already in the downloads path can be pointed elsewhere while the file is held.**
    `src/appkata_core/install.py:1599-1601` (`tmpdir = downloads/<app>`, `os.makedirs(tmpdir, exist_ok=True)`)
    and `src/appkata_core/windows.py:604` (`run_held`, which starts the installer by the download's path). The
    hold keeps the file, and every real folder above it, from being changed or renamed. It doesn't keep a
    junction on the way from being set to another folder, since nothing is renamed and no handle is on the
    junction itself. Case: a program of the user's makes `downloads\<app>` a junction to a folder of its own
    before the install; AppKata downloads through it, checks and holds the file there; while Windows' prompt
    waits the program points the junction at another folder with a `setup.exe` of its own, and what Windows
    starts by the path is that one, if Windows starts the path anew after consent (as B1-2 itself, not
    established). Read only, nothing run. It needs the program to be there before the download, which B1-2's
    case doesn't. A remedy, not made because nothing here can run it: start the installer by the path Windows
    gives for the held handle (`GetFinalPathNameByHandleW`), in which no folder is a link and none can become
    one while the file below it is open; or refuse a download whose path leads through a link, as
    `link_problem` does for a folder for everyone's apps (that one would refuse a profile that is reached
    through a junction). Probably Low, as B1-2.

### Needs a run

- `sh scripts/test-windows-vm.sh --tests` (the Windows VM; `tests/test_windows.py` there). For B1-2 it must show:
    - `test_a_download_is_held_shared_for_reading_alone_...` on Windows itself, which no run here reached: a
        copy of `cmd.exe` held by `run_held`, and as it is started the file can't be opened to write (`r+b`,
        `ab`), deleted, renamed or replaced, nor its folder or the folder above renamed (each an `OSError`),
        while it can still be read; Windows starts it all the same and its exit code comes back (3010, 7);
        another SHA-256 gives `CHANGED` and nothing started; a missing file and a folder are an `OSError`;
        a file another handle has open to append can't be held; and once it has exited all of it works again.
        This is the only proof that `_winapi.CreateFile` takes these seven values on the release's Python
        (3.14), that a handle opened so reads as bytes through `msvcrt.open_osfhandle`, and that Windows 10
        22H2 refuses the rename of a folder above an open file.
    - The two install-level tests with the real `open_held` (a stand-in starts the installer there): the
        download held as the start is asked, closed after, and removed by the install's own cleanup.
    - Every existing test of the installers' road still passing with the real hold, among them
        `test_a_download_that_cant_be_removed_takes_nothing_from_what_the_install_says`.
- `sh scripts/test-windows-vm.sh --e2e` (`scripts/windows_e2e.py`): WinMerge, an Inno Setup installer for Just
    me, is now started with its download held. It must install as before: the one real installer in any run
    that reads its own file while AppKata holds it.
- Not shown by any run there is: an NSIS, WiX Burn or InstallShield installer held (none is in the e2e); an
    `.msi` for Just me, where msiexec opens the held file (KeePassXC's goes the elevated road); Windows' own
    UAC prompt for a held file (the VM's session has administrator rights, so none shows: G#59); SmartScreen
    reading a held file that has the Mark of the Web.

### Guard

Nothing to add for this batch: its four files are in U51's `files`. The guard stops on the two U38 lines of
batch 1's doubt 2, and says to add `.github/workflows/ci.yml`, `agents`, `docs/github-workflows.md`,
`docs/testing.md` and `tests/test_sandbox_backend.py`: none is a file this batch changed (they come with the
merges below).

### Doubts

1. **The merge this batch waited for.** `git merge-tree --write-tree HEAD fa6e1ce` is clean on `6ddd1af` (and
    was on `37533e8`): #780's round 1 alone comes in without a conflict, B1-2's commit included (its tests
    are at `tests/test_windows.py:824-1009`, above every hunk of that round, and its code is beside
    `run_elevated`, which the round didn't touch). `origin/cr1-u10-everyone-folder` whole (`091904f`, which
    took master and #779's squash in) conflicts in six files, `docs/remediation/CR1-schedule.json` and five
    of U06's that batches 1 and 2 changed. I made no merge: the brief gives them to the coordinator, the
    stack's order is #780, #781, then this branch, and the choice of what to take in changes what #815 shows
    as its own. Once round 1 is below, #793, decision 6 and K1-1 are a batch of their own.
2. **Nothing of B1-2 ran on Windows**, and its premise is the record's, read and not run: that Windows starts
    whatever is at the path once the user consents. The fix holds whichever way that is.
3. **Installers that write to their own file would now fail or misbehave.** None of the kinds AppKata knows is
    known to (they open themselves to read), and one that deletes itself when done only fails to. An `.msi`
    for Just me is held while msiexec, and Windows Installer's service for a per-machine package, read it: I
    expect a read-only open with read sharing, as when several computers install one package from a share,
    and didn't see it run.
4. **`_winapi` is Python's private module**, as the record names it. Before Python 3.12 its `CreateFile` took
    the path as bytes in the system's code page; the release's Python is 3.14 (`packaging/versions.env`). If
    that worries, `ctypes` and `CreateFileW` are a few lines more in `open_held` and nothing else changes.
5. **No retry** when the hold meets a sharing violation: a scanner that has the new file open exclusively for
    a moment fails that install, and Install again works. A wait of a second or two would be easy to add, and
    gives a program that wants to keep writing nothing, since it must still let go.
6. **The hold ends when the started process exits**, or at `shell_execute`'s hour. An installer that hands
    over to another process and exits (Squirrel's) is held only as long as the first one.
7. **#326** (AppKata's own setup, run at Restart from the `updates` folder, elevated for an Everyone install)
    is the same class and open; `run_held` as written doesn't fit it, since that start doesn't wait.
8. `open_held` leaves out `os.O_BINARY`: Python's own `open()` reads a descriptor as bytes on Windows
    (it sets the mode itself, as `subprocess` relies on), and the flag doesn't exist off Windows, where the
    stand-in test runs the same lines.

### The coordinator, after batch 3

Checked at `2c7438f`: the transcript ran on Fable 5.2 throughout; `tests/test_windows.py` and the four document checks pass. B1-2 is fixed (`6ddd1af`); #793, decision 6 and K1-1 were left because this branch held #780 only as of `ed585c3`: the coordinator's slip, set right now. #780's head (`091904f`) is merged in: its six conflicts were in files U10 never touched, where this branch's side already held #779's final change, and what came in is exactly U10's last round (`ed585c3..fa6e1ce`, patch-ids equal). So batch 3b takes the three left items now, on top of `eb8359d`'s rewritten `_EVERYONE_FOLDER`, `4774260`'s refusal and `f9cf2f4`'s take-back. The new fault (a junction already in the downloads path, pointed elsewhere while the file is held) is filed for U19. Doubts 1–5 stand: 2 and 3 (every unelevated installer is held, an `.msi` for Just me too; no retry when another program has the download open) go under Needs your eye; 1 and 4 are the Windows VM run's.

## Batch 3b

Batch 3's three items left, on U10's last round: #793 (decision 5), decision 6, K1-1. Fable 5.2, high. Dec 23, 3:26 AM to 3:56 AM.

At the batch's head (`fbec769`): `tests/test_windows.py` run whole, 236 passed, 7 skipped (the 7 need Windows); the four
document checks, 26 passed; the guard as under Guard. After K1-1's fix, once: `tests/test_install_review.py`, whose tests
call `switch_to`, 660 passed. No container, VM, build script or whole suite was run, and no PowerShell or Windows call
was run anywhere.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `docs/requirements/R15-windows.md`,
`docs/requirements/R4-installing-updating-and-uninstalling.md`, `tests/test_windows.py`.

**Counts:** fixed 3, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.

### The findings

"Before" is a `git archive` tree of the commit named, with the new test file and the new requirement text over it.

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #793 (decision 5) | fixed: the owner's A | `43d88df` | `tests/test_windows.py`: new, `test_an_everyone_folder_that_is_already_there_and_isnt_right_is_refused_and_changed_by_nothing` (5 kinds of folder, #793's installer's folder among them); the Everyone folder's rows of `test_which_folder_for_everyone_is_used_which_is_made_and_which_is_refused` (8 of 11 change); `test_an_install_for_everyone_that_is_refused_at_a_folder_names_it_and_places_nothing` (4 cases); `test_a_loosened_folder_for_everyone_is_refused_and_never_set_right_the_apps_and_the_everyone_folder` (3); `test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there` (the script's text, and its Windows half); a folder put at the name while the prompt waits, in `test_the_everyone_folders_script_follows_no_link_...` | `5658b7d`: 44 failed. Most for want of the new constant, so twice more in scratch with that one line added to the old code: 25 failed, the old code asking Windows to elevate the script for a folder that is there; and with the stand-in following the old script, the behaviour itself: "DID NOT RAISE InstallError" for the installer's folder, the user's own and the loosened one (the app was installed into each, the folder given item 1's permissions), "DID NOT RAISE PermissionError" for the three loosened Everyone folders |
| decision 6 | fixed: as decided | `ee05494` | new, `test_an_app_folder_an_uninstall_couldnt_remove_is_still_refused_and_the_error_says_what_removing_it_takes`; the four rows of the table for an app folder that is there; `test_an_app_for_everyone_is_never_installed_into_a_folder_that_was_there_before_its_first_install` (3 of 5) | `43d88df`: 9 failed. The new test goes all the way on the old code (the update refused, the uninstall leaving the folder and reporting it) and fails on the words: "...no app AppKata installed is in it" and no more |
| K1-1 | fixed: the remedy as written | `fbec769` | new, `test_a_switch_to_a_kept_version_stores_the_apps_new_name_so_a_cancelled_update_after_it_is_taken_back_without_a_prompt` (the check's two answer lists); `_named_as_stored` also in P1-5's test | `ee05494`: 2 failed, on the pair: the row says `Tool`, its record's shortcut is `Tool Pro.lnk`. With that check out of the scratch copy, on the behaviour: asked `make Tool Pro.lnk`, `make Tool.lnk`, `delete Tool Pro.lnk` for the one prompt expected, the check's own probe |

What #793's commit does: `_EVERYONE_FOLDER` ends, after the folders above, with the one call that makes the folder
inside the folder it holds open (`FILE_CREATE`: a new folder or a failure), so with anything at the name it exits with 1.
`$me`, `@ADMINS@`, `DirectoryInfo`, `GetAccessControl` and `SetAccessControl` are gone from it; the script is told the
folder alone. `secure_folder` asks for the script only where no folder is at the path; one that is there is read once
and used or refused. `everyone_folder_script(path)` and `make_everyone_folder(path)` lose their `me`.

### Needs your eye

- `43d88df` (#793): **R15.4.3** item 3's last point: "The script of item 1 only makes `C:\Programs`: it changes no folder
    that is already there, and with anything at that name it makes nothing. So a `C:\Programs` that is there and isn't
    as item 1 makes it (the user's own, or Administrators' with permissions that were loosened) is refused too, with no
    UAC prompt, and never set right. `C:\Programs` is a setting: a script that set right whatever folder the setting
    names would give every account "create folders" in an Administrators' folder of the setting's choosing, by the
    user's own UAC prompt. The error says to remove the folder, or to choose another folder for everyone's apps in
    Settings (R11.1.4)." **R15.4.2**'s cell reads "UAC when `C:\Programs` is made", and **R4.3.1** loses "or has to be
    set right".
- `43d88df`: the new words, on every refusal of an Everyone folder for its owner or permissions: "`<folder>` isn't safe
    for apps for everyone: `<what is wrong>`; AppKata changes no folder that is already there, so remove it, or choose
    another folder for everyone's apps in Settings". **That advice is mine**: the decision says "the user removes it or
    picks another", and the message is where the user learns it. It is one constant (`windows.NEVER_CHANGED`). The
    script's own failure now reads "couldn't make `<folder>`, the folder for everyone's apps, with administrator rights".
- `43d88df`: what a user can meet. **An Everyone folder made before #343**, by AppKata without administrator rights (the
    user's own), is refused now where it was set right: "it belongs to your account and not to Administrators; ...".
    No one has such a folder but the owner's own machines and the test VM (`C:\Programs` there, if an earlier run left
    one). And a folder the user made by hand for the setting is refused: AppKata has to make it itself.
- `ee05494` (decision 6): **R15.4.3** item 3 gains "Otherwise the error says to remove the folder. A folder that an
    uninstall left behind, because something in it couldn't be removed, is refused the same way, and the error says
    that removing it then needs administrator rights." The words, for every app folder that is there with no record
    and isn't another account's: "`<folder>` isn't safe for apps for everyone: it is already there, and no app AppKata
    installed is in it; remove it to install the app here, which needs administrator rights where an uninstall
    couldn't remove it". See doubt 1 for "where".
- `fbec769` (K1-1): no requirement changes. `installs.name` now changes at a switch to a kept version, as it does at
    an update: nothing shown reads it but an uninstall's and a launch's messages.

### New

- **A file where the Everyone folder goes costs a UAC prompt that can only fail.** `src/appkata_core/windows.py`,
    `secure_folder`'s `if not os.path.isdir(path): make_everyone_folder(path)`: with a file at the setting's path (no
    link, so `link_problem` passes) Windows is asked to elevate the script, which makes nothing at a name that is
    taken, and the install fails with "couldn't make `<path>`, the folder for everyone's apps, with administrator
    rights". The same before this batch (the old script's `Exists` was false for a file). Since #793 the outcome is
    known before the prompt: `os.path.lexists(path)` and no folder is a refusal AppKata can give itself, with the
    words of a folder that is there. Low; not fixed here, as it is a new refusal and its words.

### Needs a run

- `sh scripts/test-windows-vm.sh --tests` (the Windows VM; `tests/test_windows.py` there). For this batch it must show:
    - **The trimmed script runs at all**: `_EVERYONE_FOLDER` lost eight lines and one value, and nothing here parsed
        it. Every install for everyone that finds no Everyone folder goes through it.
    - `test_the_everyone_folder_is_made_by_a_script_with_administrator_rights_that_changes_no_folder_that_is_there`,
        its Windows half, rewritten here and never run: the folder and a missing folder above made, with owner and
        grants read back, then used; the script run again on the folder it made (an `OSError`, the folder as it was);
        a folder as Windows makes one, with a file in it, refused by `secure_folder` with "`<what is wrong>`; AppKata
        changes no folder that is already there, ..." and left as it was by the script run all the same (owner,
        permissions and the file compared); the folder the script made, loosened with `icacls`, refused with "another
        account (S-1-5-11) can change it; ..." and left as loose as it was; then a link, a file and a junction on the
        way, as before. The test asks only that the plain folder has *a* problem: which one depends on who owns what
        the VM's session makes.
    - `test_portable_zip_for_everyone`: the Everyone folder made by the script, Administrators', with item 1's grants
        (#367), under `tmp_path` and at the drive's root (#340).
    - `test_each_script_with_administrator_rights_holds_every_path_...`, its Windows half: the script still exits
        with 1 for each form of a path on no fixed disk.
    - `test_the_all_users_shortcut_is_made_by_the_step_...`: it makes its Everyone folder with `make_everyone_folder`.
    - Decision 6's and K1-1's tests run there with the road's stand-ins and real junctions: decision 6's
        `_cant_delete` reads install's long path (`\\?\`) there, which no run here reached.
- **If the VM has a `C:\Programs` (or an Everyone folder in a test's reach) that an earlier AppKata made as the
    user's own**, an install for everyone into it is refused now. No test here uses a fixed folder: each makes its own
    under `tmp_path`, and `scripts/windows_e2e.py`'s `appkata-e2e-Programs` is used by no portable app for everyone.
- Not shown by any run there: a second account (decision 6's "another account's file" is a stand-in for what the
    user may not delete); a declined UAC prompt (K1-1's rests on the stand-in, as P1-5's: #59).

### Guard

Nothing to add for this batch: its five files are in U51's `files`. The guard's output is batch 3's, line for line:
the two U38 lines, and `.github/workflows/ci.yml`, `agents`, `docs/github-workflows.md`, `docs/testing.md` and
`tests/test_sandbox_backend.py` to add, none of them changed here.

### Doubts

1. **Decision 6's "needs administrator rights" is said with a "where".** The refusal can't tell a folder an uninstall
    left from one the user made by hand, which the user can delete without them, so the words are "remove it to
    install the app here, which needs administrator rights where an uninstall couldn't remove it". The decision's own
    words are flatter ("says removing it needs administrator rights"). If the owner wants them flat it is one
    constant, `windows.ALREADY_THERE`, and one sentence of R15.4.3.
2. **Another account's app folder gets no such advice** (`ANOTHERS_THERE`, `4774260`'s words, unchanged): it may be
    that account's installed app, and telling this user to remove it with administrator rights would be telling them
    to remove another's app. A leftover of *another account's* uninstall is refused in those words too.
3. **#793's advice is on every refusal of the Everyone folder's owner or permissions**, another account's folder
    included ("it belongs to another account; AppKata changes no folder that is already there, so remove it, or choose
    another folder ..."). "Choose another" is the half that fits there. The refusals for a link, a drive and a folder
    above are unchanged.
4. **Nothing of the script ran.** Its last statement was the old script's `else` branch, unchanged, and the lines
    above it are untouched; what was removed is the `$me` value, the `if ($at.Exists)` branch and its braces. The
    test holds the text's order and that it has no call that reads or sets an owner or permissions.
5. **A folder that is there and right is still used**, whoever made it: Administrators' (or Windows' own), permissions
    of its own, nobody else able to change it. `C:\Program Files\Vendor` as an installer protects it would pass, and
    the app folder's `mkdir` there then fails for want of "create folders". Nothing is changed by anyone; the same
    before this batch.
6. **Existing tests changed with #793**, beyond the table: four are renamed (`..._is_made_and_which_is_refused`,
    `test_a_loosened_folder_for_everyone_...`, `test_an_everyone_folder_that_isnt_made_stops_...`, the script's test),
    the declined-or-failed test lost its "the user's own" half (no prompt is asked there now), and the `folders`
    stand-in's script makes or fails. #343's decision still says "or repaired" on its issue: the decision's comment
    on #793 says it loses that, and nothing in the repository quotes it.
7. `tests/test_install_review.py` was run once though this batch didn't touch it (K1-1 changes what `switch_to`
    stores, and its tests are the ones that call it on Linux): 4 minutes 44, in the background, under 2 GB.
8. The scratch folder `fu-batch-3b` is removed. The run of `tests/test_install_review.py` left a `gpg-agent`
    (`test_review_commit_and_push_...`, started 3:49 AM), which I stopped by its PID; the older one of that test's
    (`pytest-32426`, with its `scdaemon`) is not this batch's and was left alone. Nothing of this batch is running.

### The coordinator, after batch 3b

Checked at `a3dcc8c`: the transcript ran on Fable 5.2 throughout; `tests/test_windows.py` and the four document checks pass (262 passed, 7 skipped). The new fault is filed as #821 and joins batch 4 (it is in this unit's files and small). Doubts 1–3 (decision 6's conditional words, #793's advice, another account's folder) go under Needs your eye; 4–6 are the Windows VM run's to settle; 7's older `gpg-agent` is not this relay's.

## Batch 4

U11's release files and two follow-ups: #798 (decision 8), decision 9, decision 12's follow-up, #821. Fable 5.2, high. Dec 23, 3:58 AM to 4:48 AM.

At the batch's head (`24b6a3b`): `tests/test_core.py`, `tests/test_backend.py`, `tests/test_dialog_contract.py`,
`tests/test_channels.py` and `tests/test_windows.py` run whole, 1532 passed, 7 skipped (the 7 need Windows); the four
document checks, 26 passed; the guard as under Guard. Once each, to see whether a change reached them, files this
batch didn't touch: `tests/test_install_review.py` (660 passed), `tests/test_channel_ui.py`,
`tests/test_sandbox_backend.py`, `tests/test_layout.py`, `tests/test_tour_data.py`, `tests/test_tour_rules.py`,
`tests/test_requirements_trace.py` and `tests/test_demo_remake.py`: all passed, none changed. No container, VM, build
script or whole suite was run, and no forge was asked anything.

**Files touched:** `src/appkata_core/assets.py`, `src/appkata_core/catalog.py` (a docstring), `src/appkata_core/channels.py`,
`src/appkata_core/db.py`, `src/appkata_core/windows.py`, `src/appkata/backend.py`, `src/appkata/qml/InstallDialog.qml`,
`docs/requirements/R2-apps-and-sources.md`, `docs/requirements/R4-installing-updating-and-uninstalling.md`,
`docs/requirements/R15-windows.md`, `docs/requirements/R16-package-channels.md`, `tests/test_core.py`,
`tests/test_backend.py`, `tests/test_dialog_contract.py`, `tests/test_channels.py`, `tests/test_windows.py`.

**Counts:** fixed 4, no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

### The findings

"Before" is a `git archive` tree of the commit named, with the new test files and the new requirement text over it.

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #798 (decision 8) | fixed: the owner's A (the sentence; no code) | `9941252` | `tests/test_core.py`: `test_a_filter_that_names_another_cpus_or_platforms_file_gives_no_download` (19 files, on Linux, Windows and macOS), `test_r2_6_4_says_a_filter_chooses_among_the_files_this_computer_can_run` | `723fb1e`: 1 failed, the sentence's test ("overrides" is still there). The 19 behaviour cases pass on it, as the decision has it: the code stays |
| decision 9 | fixed: as decided, with the readings under doubts 1 to 4 | `e79e182` | `tests/test_core.py`: `test_files_of_one_kind_that_rank_the_same_each_have_a_card_and_are_marked_close` (14 releases), `test_the_findings_side_files_are_cards_beside_the_apps_own_file_and_never_the_only_card`, `test_an_update_takes_of_the_files_that_rank_the_same_the_one_most_like_the_file_that_was_picked` (9), `test_an_ubuntu_releases_package_is_kept_at_each_update`, `test_r4_2_says_what_a_name_holds_that_isnt_read_and_r4_9_that_a_close_call_is_asked`, and the class test `test_the_install_plans_files_and_the_installs_file_come_from_one_list` over a second release (52 more); `tests/test_backend.py`: `test_a_first_install_between_two_files_that_rank_the_same_asks_and_keeps_to_the_one_picked` (2), `test_files_that_rank_the_same_and_arent_the_first_cards_ask_nothing`, `test_no_card_of_a_close_call_is_recommended`, `test_the_findings_archives_on_windows_each_have_a_card_and_the_plan_asks`; `tests/test_dialog_contract.py`: `test_the_dialog_of_a_close_call_shows_a_card_for_each_file_and_installs_the_one_chosen` (4), `test_the_install_dialog_says_why_it_asks_and_nothing_when_it_has_nothing_to_ask` (8) | `9941252`: 38 failed, most for want of the new `close` field or of the dialog line's object name. With that one field added to the scratch copy, 33: 25 on the behaviour (one card where two are expected, `[('symbols-win64.zip', False)]`; the update taking the shorter name, `'symbols-win64.zip'` for `'tool-1.1-win64.zip'` and `KeePassXC-2.8.0-Win64.zip` for the LegacyWindows one; the plan with no reason to ask), and the 8 of the dialog's first line still for want of its name. That line was read by a scratch test before the fix: "AppKata couldn't tell whether this download is a portable program or an installer." with nothing to ask |
| decision 12's follow-up | fixed: both halves of the coordinator's note, with doubts 7 to 10 | `16cfaea` | `tests/test_channels.py`: `test_a_tag_of_a_release_the_last_fetch_kept_is_the_projects_and_nothing_is_asked` (9 sources), `test_only_a_tag_the_last_fetch_kept_counts_unasked_and_only_on_a_forge_that_can_be_asked`, `test_what_the_forge_said_for_good_isnt_asked_at_the_next_build_and_the_rest_is`, `test_gitlab_and_forgejo_keep_what_they_said_for_good_too`, `test_a_sync_after_an_outage_asks_only_what_the_forge_hadnt_answered_about_that_build` (3 outages); 17 existing cases and the Forgejo test expect nothing asked about the release tag `v2` | `e79e182`: 34 failed, 20 of them existing cases with their new expectations. The release's tag is asked about (`['/git/ref/tags/v2'] == []`, and `unchecked` where the fake GitHub has no such tag); a tag and a commit answered at one build are asked about again at the next (`/git/ref/tags/2024`, GitLab's `refs`). The outage's tests fail there for want of the table; with the table alone added to the scratch copy, the sync after the outage asks all six questions again where three are left |
| #821 | fixed: the remedy as written | `24b6a3b` | `tests/test_windows.py`: `test_a_file_where_the_everyone_folder_goes_is_refused_with_no_prompt` | `16cfaea`: 1 failed, for want of the new constant; with that one line added to the scratch copy, on the behaviour: `OSError: couldn't make <path>, the folder for everyone's apps, with administrator rights`, after the step was asked for |

What decision 9's commit does: `assets.of_each_kind` gives each file that ranks the same as the first card's (the same
score, the same card) a card of its own right after it, each marked `close`; `Backend._plan` then has the reason
`close` and asks, and marks none of those cards Recommended. `assets.best` takes, of a later release's files of the
saved file's card that rank the same, the one whose name is most like the saved one (`_of_card`, difflib's ratio);
`_plan` opens Install options… on that card. `InstallDialog.qml` has a first line for the reason.

What the follow-up's commit does: `_Forge` asks by question (`tags v2`, `holds HEAD <commit>`, `refs <commit>`,
`branches`) and keeps what it read of each answer in a new table, `forge_answers` (url, asked, answer, build, kept):
`kept` for good where the answer is that the project has a tag or that a commit is held (a row `commit <sha>`),
else with the build it was asked about, until `check_flatpak` has judged that build (`_Forge.judged`). A release's
tag in `apps.releases` counts in `_Forge.known` before anything is asked.

### Needs your eye

- `9941252` (#798): **R2.6.4**'s first sentences: a filter "chooses the download in place of AppKata's own choice
    (R4.2), among the files of the release this computer can run and no others. A file R4.2 passes over is never the
    download, whatever the filter matches: one of another platform, one named for another CPU (on an x64 computer only
    x64 files are chosen, with a filter as without one), or a release's side file." It gives the two messages
    ("no download for <OS> <arch>", "the download filter matches nothing"), and one thing no requirement said: "What a
    filter adds is on Linux alone: the other family's package (an `.rpm` on a Debian-family computer, a `.deb` on a
    Fedora-family one), which is among the files only where that family's tools are installed" (CR1 #333's rule).
- `e79e182` (decision 9): **R4.2** gains "Two things a name can hold are not read": a side file's word that runs into
    another word marks no side file (`name-1.0-DebugSymbols.zip`); the first word of a name is the app's own, so
    `symbols-win64.zip` is a download and an app named for such a word alone has none in `Checksum-1.6.zip`; "A file's
    name ranks it and doesn't settle what it is". And a sentence that was in the code alone: "A tarball is a download
    only when its name gives Linux, this computer's architecture or `universal`".
- `e79e182`: **R4.9.1** gains the fourth reason to ask, "or the call between its files is close: the file it would
    install has others of its kind beside it that R4.2 ranks the same ... AppKata picks none of them by itself".
    **R4.9.2**: each such file "has a card of its own, right after it, and none of those cards is Recommended", and the
    dialog's line, "AppKata can't tell by their names which of this release's files for <OS> <arch> is the one to
    install. Choose one; AppKata keeps to it for updates." **R4.9.3**: an update takes, of several files of that kind
    that rank the same, "the one of them whose name is most like the saved file's".
- `e79e182`: what a user meets. In the demo catalog a first install now asks for **OBS Studio on a Debian-family
    computer** (its `.deb` for Ubuntu 24.04 and for 26.04), and the dialogs of **KeePassXC and OBS Studio on Windows**
    have a second zip card (`...-Win64-LegacyWindows.zip`, `...-x64-PDBs.zip`). Any release with two files of its
    first kind that no word tells apart asks: a gnu and a musl tarball where there is no AppImage, a package for each
    distribution release.
- `e79e182`: **Install options… no longer opens with "AppKata couldn't tell whether this download is a portable program
    or an installer."** for an app there is nothing to ask about (it said so of every AppImage). That line is the
    unclassified `.exe`'s alone now. A fault no finding covered, in the binding this commit changed.
- `16cfaea` (decision 12's follow-up): **R16.1.5** gains "Nor is the forge asked what it has already said. A tag of a
    release the last fetch kept (R2.4) is the project's with nothing asked ... That the project has a tag, and that
    one of its branches or tags holds a commit, is kept for good ... Any other answer is asked for again at the next
    build ... a sync after an outage asks only what the forge hadn't answered about that build, and the ten requests
    are the build's across those syncs." **R16.1.4**: "The tag of a release is one the forge has said already, when
    the release was fetched". The usual build, a git source at a release's tag, costs no request now.
- `16cfaea`: a new table, `forge_answers`, made by the schema's `CREATE TABLE IF NOT EXISTS`: no schema version,
    nothing migrated.
- `24b6a3b` (#821): **R15.4.3** gains "So is a file at that name, where the script could only fail after its prompt."
    The words: "`<folder>` isn't safe for apps for everyone: what is at its path is a file and no folder; AppKata
    changes no folder that is already there, so remove it, or choose another folder for everyone's apps in Settings".

### New

- **No card is marked Recommended where no channel is beside the release's files.** `src/appkata/channelui.py:134`
    (`return [{"channel": "release", **f} for f in release_files]`, an app with no link) and
    `src/appkata/backend.py:849` (off Linux, and with channels off): the cards have no `recommended`, which only
    `channels.options` sets, so the dialog shows the pill on none of them. R4.9.2 says "the first marked
    **Recommended**", and R15.3 "the install dialog asks, with the portable file **Recommended**": on Windows it never
    is. Run here: a plan of a zip and an `.msi` on Windows, and of an AppImage and a `.deb` on Linux with channels
    off, each `recommended: None` on both cards and no "Recommended" among the dialog's texts. Low.
- **Two things rank a release's file that no requirement says.** `src/appkata_core/assets.py:505-506` (`_scored`):
    a file whose name gives this platform's word ranks two before one that doesn't, and a `.zip` with `portable` in
    its name ranks one behind a `.zip` without. R4.2 gives the order by the CPU's name alone, and R15.3 says portable
    files come first. By the second, `Tool-x64-DebugSymbols.zip` beside `Tool-x64-portable.zip` is the download with
    nothing asked (one point apart, so no close call); by the first, `symbols-win64.zip` beside `tool-1.0-x64.zip`.
    Whether each is said in R4.2 or taken out is a choice, and #813's corpus is the gate for a name rule. Low.

### Needs a run

- CI's tier 1 (the whole suite) for every test file not run here.
- `sh scripts/test-windows-vm.sh --tests`: `test_a_file_where_the_everyone_folder_goes_is_refused_with_no_prompt` on
    Windows itself (the stand-in's road, with Windows' own paths and `os.path.lexists`), beside what batches 3 and 3b
    listed. Nothing of #821 needs the script to run: the point is that it isn't asked.
- The tour (CI's `tour` job for Linux; `sh scripts/test-windows-vm.sh --shots` for Windows), each screen viewed: the
    install dialogs on Windows that show KeePassXC or OBS Studio have one card more, and every Install options…
    screen of an app with nothing to ask (C11 on Linux) has lost its first line.
- Not run, and no run here could: that the forges still answer as decision 12's fakes do. The follow-up changes
    which questions are asked, not how.

### Guard

Nothing to add for this batch: its sixteen files are in U51's `files`. The guard's output is batch 3's, line for
line: the two U38 lines, and `.github/workflows/ci.yml`, `agents`, `docs/github-workflows.md`, `docs/testing.md` and
`tests/test_sandbox_backend.py` to add, none of them changed here.

### Doubts

1. **Decision 9's "close" is mine: the same score.** What R4.2 ranks (this CPU's name before `universal` before
    none) and the two unstated ranks under New are not close calls. So two of the review's shapes are still installed
    unasked: a side file whose name gives more of the platform than the app's own (`symbols-win64.zip` beside
    `tool-1.0-x64.zip`), and `...-DebugSymbols.zip` beside `...-portable.zip`. A margin of two points would ask about
    both, and in the demo catalog also about syncthing's `illumos` tarball beside its `linux` one.
2. **"Kinds that can't both be right" is read as R4.9.1's existing reason** (files of more than one of R4.2.1's three
    kinds), under which the review's own cases, an archive of symbols beside an installer, were asked already, the
    archive first. No code was added for it. A zip of symbols beside a portable `.exe` (two cards, both portable) is
    still installed unasked. If the owner meant more, it is one more reason in `Backend._plan`.
3. **Only the first card's close files have cards**: the file an install takes when nothing is asked. With every
    kind's, vscodium's dialog in the demo catalog had six cards on Linux (four tarballs) and five on Windows, and
    localsend's gained its CLI's. So a later card's file is still the shorter name of those that rank the same.
4. **The first of the close cards is the one chosen as the dialog opens**, and Install is on at once: only the
    Recommended mark is withheld. "Rather than picking one" could mean no card chosen until the user picks, as an
    unclassified `.exe` holds Install off; that is a change to how the dialog keeps its choice, not made.
5. **"Most like" is difflib's ratio of the two names**, lower-cased, the first by rank where two are as much like
    it. It keeps the demo catalog's three across versions; a project that renames its files gets the first by rank.
6. **Decision 12's follow-up keeps no "no" for good**, where the coordinator's note has "(a commit's answer doesn't
    change)": a commit nothing holds today can be merged tomorrow, and a tag made later. A "no" is kept until its
    build is judged, which is what an outage needs. If it is to be kept longer, it is `for_good` in `_Forge`.
7. **A "yes" is kept for good and never taken back**: not when the tag is deleted or the branch rewritten, and it
    is the app's address's, so it outlives a change of the Source's forge type. Rows are never removed with a
    Source, as `channel_checks`'s aren't.
8. **A release's tag counts unasked for every release the last fetch kept**, a deleted tag's too, on any forge that
    can be asked. On a forge of no known type it doesn't count, as no name does there.
9. **Two Flatpak links of one app share what is kept for a build**: starting the one's check drops the other's
    unfinished answers. It costs requests in that rare case, and no answer is used for the wrong build.
10. **Existing tests changed with the follow-up**: 17 cases in three tables and three lines of the Forgejo test
    expect nothing asked about `v2`, their `apps` row's release (`_released`), and the GitLab and the Forgejo tests
    clear what is kept for good before each case, so each still asks as the first. With decision 9, the class test of
    the plan's and the install's one list picks only names a card or the first release can give.
11. **#798's sentence says more than the decision's words**: what a filter adds (the other family's package), without
    which "among the files this computer can run" would not be true of R4.2 as written.
12. **#821's words end in #793's constant**, as the issue asks, which speaks of a folder: "what is at its path is a
    file and no folder; AppKata changes no folder that is already there, so remove it, ...". The first half is
    `windows.NOT_A_FOLDER`.
13. `tests/test_windows.py` whole takes 72 s and ran once in the foreground before that was seen; the later runs
    were in the background.
14. The scratch folder `fu-batch-4` is removed. The run of `tests/test_install_review.py` left a `gpg-agent`
    (`pytest-32950`, started 4:38 AM) with its `scdaemon`, which I stopped by its PID; the older one (`pytest-32426`)
    is not this batch's and was left alone. Nothing of this batch is running.

### The coordinator, after batch 4

Checked at `1cdf189`: the transcript ran on Fable 5.2 throughout; the main touched files and the four document checks pass together. The two new items are filed: #822 (no card Recommended without a channel beside it; U22) and #823 (two unstated ranks in `_scored`; U52, to be decided with #813's corpus). Doubts 1–6 and 9 go under Needs your eye, above all doubt 5: OBS on a Debian-family computer now asks on first install, KeePassXC and OBS on Windows show a second zip card, and the tour's screens change and need viewing. The relay is done.
