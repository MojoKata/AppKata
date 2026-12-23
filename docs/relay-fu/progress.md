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
