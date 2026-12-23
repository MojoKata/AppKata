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
