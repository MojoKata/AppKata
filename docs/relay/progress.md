# Relay progress: CR1's unit U06, Flatpak channels and the link checks

5 batches cover the unit's 19 findings, taken from `docs/remediation/CR1-schedule.json` at
`upstream/master` 0711b0d: batch 1 a system-wide Flathub and a system-wide Flatpak; batch 2 a remote
other than Flathub; batch 3 the link checks; batch 4 what Sync does with Flatpak and package records;
batch 5 bundles from a release, the end-to-end test, the demo switch and a review's text.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

Done 2026-12-22 by one agent (Fable 5.2). No uncommitted work was found, so nothing was taken over.
The coordinator's f43e1f3 (the schedule) landed on the branch between #168's commit and #667's.

**Files touched:** `src/appkata_core/flatpak.py`, `src/appkata_core/sync.py`, `src/appkata/channelui.py`,
`docs/requirements/R16-package-channels.md`, `tests/test_channels.py`, `scripts/channels_e2e.py`,
`docs/relay/progress.md`. `src/appkata_core/install.py` is in #415's record and needed no change: its
`has_remote(remote)` is now the user's installation alone.

**Counts:** fixed 3, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.

| Finding | Outcome | Commit | Test (`tests/test_channels.py`) | Shown failing |
|---|---|---|---|---|
| #415 | fixed | 33ae4e0 | `test_a_remote_is_one_installations_and_its_facts_are_asked_of_the_installation_that_has_it`, `test_with_flathub_set_up_for_all_users_alone_add_flathub_is_asked_and_the_install_is_the_users`, `test_a_card_and_the_link_check_read_a_remote_only_the_system_has`, `test_an_update_of_a_flatpak_installed_for_all_users_says_what_more_it_asks_for` | 0c006c0 exported with `git archive`, the new test file put over it: 4 failed, 202 passed |
| #168 | fixed (the requirement's text; the code was right) | 3e3cc3d | `test_a_flatpak_is_changed_in_its_own_installation_by_the_command_the_requirement_gives` (4 roads × 2 installations) | 33ae4e0 exported the same way: 8 failed, 206 passed, each on the requirement's text |
| #667 | fixed, the D-Bus way of the finding's two | 521e151 | `test_uninstalling_a_flatpak_installed_for_all_users_asks_for_the_password_where_one_is_needed` (7 cases) | f43e1f3 exported the same way: 7 failed, 214 passed. Two fail on the code ("a user who types the password": InstallError where the app should go; "a user who dismisses the prompt": the helper was never asked), the other five on R16.4.3's sentence alone |

What the three share is a stub in `tests/test_channels.py`, `TwoInstallations`: a stand-in for
`flatpak.run` that keeps the user's and the system's remotes and apps apart and refuses a command
that names the other one. #667 adds a user polkit doesn't let through unasked, and `SystemHelper`,
a stand-in for flatpak's system helper on the system bus. Later batches can use both.

**Needs your eye**

- 33ae4e0 (#415): with Flathub set up for all users only, "Add Flathub?" is now asked (it never
    was), and Flathub is then added for the user too. Before the answer the card shows the version
    and size from the system's remote. R16.3.4 item 1 gets three sentences saying so; the record
    said no requirement changes, and the brief's rule on observable rules put them there.
- 3e3cc3d (#168): R16.4.3, R16.5.5 and R16.5.6 each say "`--system` in place of `--user`" for a
    Flatpak installed for all users. R16.5.5's table row is longer for it.
- 521e151 (#667): R16.4.3 says that when `flatpak uninstall` fails for a copy installed for all
    users, AppKata asks flatpak's system helper to uninstall it, the desktop shows its password
    prompt, and dismissing it leaves the app installed. The error then shown is the helper's own
    ("couldn't uninstall <app ID>: Flatpak system operation Uninstall not allowed for user").

**Needs a run**

- CI's tier 1 on the push: nothing but `tests/test_channels.py` and the four document checks ran
    here (247 passed at 521e151). `tests/test_docs_facts.py` and `tests/test_requirements_trace.py`,
    which #168's record names, are among what did not run.
- `scripts/test-channels.sh ubuntu`, from this worktree's root (#415): `scripts/channels_e2e.py` has
    a new case, `flathub_for_all_users_alone`, four lines after "adopted and uninstalled". It was
    never run. It adds the local repository as `flathub` with `--system` only, expects
    `NeedsFlathub`, then stands in for the user's Yes by adding the same repository with `--user`
    (the real Flathub doesn't have the test app) and expects a per-user install.
- The Linux Mint 22.3 desktop VM as its ISO installs it (`scripts/test-desktop-vm.sh run mint22.3`
    boots it; the steps below are by hand in its session, from a copy of this branch's `src/`):
    - #415: `python3 -c "import sys; sys.path.insert(0,'src'); from appkata_core import flatpak as f; print(f.has_remote(), f.has_remote(system=True), f.remote_scope(), f.remote_info('org.gnome.Calculator', system=True).get('version'))"`
        should print `False True True` and a version. Then in AppKata, Install on a Flatpak card:
        "Add Flathub?" is asked, and after **Add Flathub** the install works.
    - #667: with a small app installed `--system` (the finding's `org.kata.Tiny`), as a user outside
        the `sudo` group in its own Cinnamon session:
        `python3 -c "import sys; sys.path.insert(0,'src'); from appkata_core import flatpak as f; f.uninstall('org.kata.Tiny', system=True)"`
        should bring up "Authentication Required"; with the password typed the app is gone from
        `flatpak list --system --app`; dismissed, it raises `FlatpakError` and the app stays. As a
        `sudo`-group user the same line returns with no prompt.

**Guard:** nothing but the files of `docs/relay/`.

**New**

- `src/appkata_core/flatpak.py:101` (`installed()`) keeps one copy for an app ID, the user's first,
    and `src/appkata_core/sync.py:540` (`fps.get(rec["flatpak"])`) takes it whatever the record's
    `installation` is. Case: an app adopted from the system's installation that is also installed
    for the user (or the other way round). Sync then holds the record against the other copy: a
    false "was updated outside AppKata" with the other copy's remote, and the recorded copy's
    removal outside AppKata goes unseen while the other is there. Read only, not run.

**Doubts**

1. #667's shape is mine: the command runs first as before, and the helper is asked only when it
    fails for a system copy, on any failure and not only "not allowed for user". The other shape,
    always the helper for a system copy, would change what works today for a `sudo`-group user.
2. The helper's `Uninstall(u flags, s ref, s installation)` and flag 4 are from the finding's own
    `gdbus` and `dbus-monitor` runs. That the helper's uninstall also takes the app's menu entries
    away, and that the repository's objects stay until flatpak next prunes, is from memory of
    flatpak's source. Only the VM run above shows the real thing.
3. A remote other than Flathub that only the system has: `install_channel` now raises
    `NeedsFlathub` at once, where it went on to `flatpak install --user` and failed with flatpak's
    error. That is #430's case (batch 2), and its words "isn't set up on this computer" would be
    wrong where the system has the remote.
4. R16.4.2 still says changing a system copy "needs the administrator password, which flatpak asks
    for itself". For uninstall it is now AppKata that asks flatpak's helper, and the finding's run
    showed an update needing no password under flatpak's own policy. I left the sentence.
5. The same fault may sit in `flatpak update --system --noninteractive -y` where an administrator
    has made polkit ask for updates too. Not reproduced, and flatpak's own policy lets an active
    user through, so it is not listed under New.
6. `flatpak.py` now imports `appkata_core.dbus` at its top, as `pkgbackend.py` does.

### The coordinator, after batch 1

Checked at `71fd0df`: the transcript ran on Fable 5.2 throughout; the guard names only `docs/relay/`; `tests/test_channels.py` and the four document checks pass (247). Pushed; CI runs tier 1.
The new fault is filed as #782 and joins batch 4. Doubts 1 and 4 (#667's fallback to the helper, R16.3.4's three sentences) stand as written and go under Needs your eye. Doubt 2 and #415's and #667's desktop runs wait for the unit's end: the Mint desktop VM runs once, alone, after the last batch. Doubt 3 is for batch 2: a remote other than Flathub that only the system's installation has now raises `NeedsFlathub` at once, so #430's message must not say it isn't set up on this computer. Doubt 6 (`flatpak update --system`) is not filed until it reproduces.

## Batch 2

Done 2026-12-22 by one agent (Fable 5.2). No uncommitted work was found, so nothing was taken over.

**Files touched:** `src/appkata_core/install.py`, `src/appkata_core/channels.py`, `src/appkata_core/sync.py`,
`src/appkata_core/catalog.py`, `src/appkata/channelui.py`, `src/appkata/backend.py`,
`src/appkata/qml/InstallDialog.qml`, `docs/requirements/R16-package-channels.md`, `tests/test_channels.py`,
`tests/test_channel_ui.py`, `tests/test_dialog_contract.py`, `tests/test_backend.py`, `docs/relay/progress.md`.
`src/appkata_core/db.py` is in #412's record and was not changed (see #412 under Remedy changed).

**Counts:** fixed 2, no defect 0, remedy changed 1, set aside 0, still left 0, new 1.

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #430 | fixed, by the owner's decision on #167 | 643b62e | `tests/test_channels.py`: `test_a_flatpak_on_another_remote_is_refused_by_the_remotes_name_where_the_user_doesnt_have_it` (who has the remote × with and without `add_flathub`, 8 cases). `tests/test_channel_ui.py`: `test_the_card_of_a_flatpak_whose_remote_the_user_doesnt_have_is_shown_last_and_says_why` (3), `test_the_card_of_the_flatpak_that_is_installed_can_be_chosen_whoever_has_its_remote`. `tests/test_dialog_contract.py`: `test_the_card_of_a_flatpak_whose_remote_isnt_set_up_is_shown_and_cant_be_chosen_or_installed` (2) | 95850c0 exported with `git archive`, the three test files put over it: 12 failed, 284 passed. Of the 8 in `test_channels.py`, 4 fail on `NeedsFlathub` raised; the 4 where the user has the remote fail only because `install.remote_refusal` isn't there. The 2 dialog cases fail at the plan; with this commit's Python put over the old QML too, they fail at the card (no card takes the "can't be chosen" state) |
| #167 | fixed (the requirement's text; the code was right) | 1e4070c | `tests/test_channels.py`: `test_a_flatpak_is_installed_from_its_links_remote_by_the_command_the_requirement_gives` (a link naming no remote, `flathub`, another) | 643b62e exported the same way: 3 failed, 229 passed, each on R16.3.4's text |
| #412 | remedy changed in one part: no `remote` column | 01758fe | `tests/test_channels.py`: `test_a_flatpak_link_on_another_remote_is_never_checked_against_flathub_nor_shown_by_flathubs_check`. `tests/test_channel_ui.py`: `test_a_flatpak_on_another_remote_is_named_by_its_remote_and_shows_nothing_of_flathubs_check` (2). `tests/test_backend.py`: `test_source_settings_show_flathubs_check_only_for_a_flatpak_link_on_flathub` (3) | 1e4070c exported the same way: 4 failed, 338 passed. The Sync asked Flathub about the other remote's link; its card came first as a verified Flatpak; Source settings' hint read "matches". The fourth, the Flathub case of the `test_channel_ui.py` test, fails on R16.6.1's sentence alone |

At 01758fe the four touched test files pass whole (397), and the four document checks (26).

**Remedy changed**

- #412: "key `channel_checks` by remote as well" is done without a column. Every Flatpak row of the
    table is Flathub's, since nothing else is checked or kept any more, and `channels.get_check`
    takes the link's remote and gives the blank check for any other. The behaviour the record's
    proof asks is there (two links with the same app ID on two remotes don't share an answer: the
    test moves one link from Flathub to another remote and back). A column would have needed a new
    schema version and a step for databases made before it, which the brief rules out; so the
    record's last proof, "a database made before the change opens", has nothing left to prove.

**Needs your eye**

- 643b62e (#430): a Flatpak card whose remote isn't Flathub and isn't the user's is shown dimmed,
    takes no click, and says in the warning colour "The <remote> Flatpak remote isn't set up on this
    computer" (the decision's words, not the record's "The Flatpak remote <name> …"). Install is off
    while it is the card chosen, as when it is the only card. R16.3.4 has a new paragraph for it.
- 643b62e (#430), mine and not in the decision: where only the system's installation has the
    remote, the words are "The <remote> Flatpak remote is set up for all users only, not for you"
    (batch 1's doubt 3). R16.3.4 says so.
- 643b62e (#430), mine and not in the decision: such a card comes last and is never Recommended,
    a Trust's `Channel: flatpak` notwithstanding, "like a channel that failed its link check"
    (R16.3.4's paragraph). Without it the dialog opened on a card that can't be installed.
- 643b62e (#430): the install's own error for such a remote is the same words, as a toast
    ("<App>: The vendor Flatpak remote isn't set up on this computer").
- 1e4070c (#167): R16.3.4 opens "from the remote its link names (R16.1.3), which is Flathub where
    the link names none", step 2's command has `<remote>`, and step 1 starts "For a Flatpak on Flathub:".
- 01758fe (#412): a Flatpak link on another remote is Unchecked everywhere: no Verified/Community
    chip, no "Built by Flathub from", no "· verified" in App Detail, and Source settings' hint
    shows no check. R16.1.4 (a new paragraph), R16.3.1 and R16.6.1 (a sentence and a bullet) say so.
    The record named no requirement file; the brief's rule on observable rules put them there.
- 01758fe (#412): R16.3.2's order now reads "a community Flatpak or one on a remote other than
    Flathub", the place the record's note took.

**Needs a run**

- CI's tier 1 on the push. Here only `tests/test_channels.py`, `tests/test_channel_ui.py`,
    `tests/test_dialog_contract.py`, `tests/test_backend.py` and the four document checks ran.
    `tests/test_docs_facts.py` (in #167's proof), `tests/test_requirements_trace.py`,
    `tests/test_qml_slots.py` and `tests/test_layout.py` are among what did not.
- CI's `tour` job (`scripts/test-layout.sh`): `InstallDialog.qml` changed. No tour screen has such
    a card (the demo facts give no refusal), so the tour only shows the other cards are as before.
- The dimmed card was never seen drawn: the dialog test reads its properties offscreen. In the
    Mint desktop VM at the unit's end, from a copy of this branch: Source settings of any app →
    Flatpak: `vendor org.gnome.Calculator` → Install. The Flatpak card should be last, dimmed,
    with the sentence in the warning colour, no click taking it, and no "Add Flathub?".
- Not needed for these three: `scripts/test-channels.sh`. No flatpak command changed; the one new
    question to flatpak is `flatpak remotes --system`, which batch 1's `has_remote` already asks.

**Guard:** nothing but the files of `docs/relay/`.

**New**

- `src/appkata/backend.py:751` (`install`) with `:938-942` (`_choose_channel`): a channel saved as
    the app's choice isn't used by a later first install. `_choose_channel` saves
    `{"channel": "flatpak"}` before the install starts. When that install fails, is cancelled, or
    "Add Flathub?" is dismissed, or the app is uninstalled later, the next **Install** sees a saved
    choice and calls `_install(url, "")`, which is the release's road (`:1118-1120`): it installs
    the release's file with no dialog, or says "no download for this computer" for an app with only
    a channel. R16.3.3 says the saved channel is used. Read only, not run.

**Doubts**

1. The two things under Needs your eye marked "mine" go past the decision. Either can come out
    without the other: the system-only words are one branch of `install.remote_refusal`, the
    ordering is six lines of `Channels.cards`.
2. The card of the Flatpak that is installed already never gets the refusal (`Channels.refusal`):
    in Install options its card is only where who updates it is chosen, and an adopted copy's
    remote can be the system's alone. Otherwise Save would have been off for it.
3. `channels.get_check`'s `remote` defaults to "" and so to the blank check for a Flatpak, the
    safe side for a reader that forgets it; `check_flatpak`'s defaults to Flathub, so its callers
    and batch 1's stub lambda stand. `sync.check_links` doesn't call it for another remote at all.
4. A remote is Flathub by its name, `flathub`, as everywhere in the code: one named `flathub-beta`
    is another remote and Unchecked, and a remote someone named `flathub` with another address
    would be checked as Flathub. Not changed, not filed.
5. With `APPKATA_DEMO_CHANNELS` no card is refused, and a demo check written for a Flatpak on
    another remote would no longer show its chip on the card (`channels.options` drops it). The
    demo file has none today.
6. `scripts/channels_e2e.py` has no case of a remote other than Flathub, and I added none (the
    file is in no record of this batch). Batch 5's #662 is that test: a second local remote under
    another name, set up for nobody, the user, and all users only, would be the real-flatpak proof
    of #430 and #167.
7. `channelui.py` now imports `appkata_core.install` (for `remote_refusal`), and `channels.py`
    imports `FLATHUB` from `flatpak.py`. Neither made a cycle here; the Windows test run is CI's.

### The coordinator, after batch 2

Checked at `7acfd57`: the transcript ran on Fable 5.2 throughout; the guard names only `docs/relay/`; the four touched test files and the four document checks pass (423). Pushed; CI runs tier 1.
The new fault is filed as #785 and joins batch 5. #412's remedy change (no `remote` column; `get_check` takes the link's remote) stands. Doubts 1–3 (the "set up for all users only" words and the card's place, the installed card without the refusal, #412's sentences in R16) stand as written and go under Needs your eye. Doubt 4's by-hand step joins the Mint desktop VM run at the unit's end. Doubt 5: batch 5's #662 takes the real-flatpak case for a remote other than Flathub where it fits. Every agent now has a scratch folder of its own (the brief says which).

## Batch 3

Done 2026-12-22 by one agent (Fable 5.2). No uncommitted work was found, so nothing was taken over.
The coordinator's f30a3bc (the schedule) was on the branch before #411's commit.

**Files touched:** `src/appkata_core/channels.py`, `docs/requirements/R16-package-channels.md`,
`tests/test_channels.py`, `docs/relay/progress.md`. Nothing else: `sync.check_links` calls the two
checks as before, and `appstream.py`'s YAML reader is used as it is.

**Counts:** fixed 5, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.
Six commits for five findings: #418 has two (see Doubts 1).

| Finding | Outcome | Commit | Test (`tests/test_channels.py`) | Shown failing |
|---|---|---|---|---|
| #411 | fixed, by the owner's decision | bb452e5 | `test_a_flatpaks_link_check_warns_only_of_another_forge_project_and_the_id_and_the_verified_flag_come_first` (12 cases), `test_a_flatpak_that_loses_what_came_before_its_manifest_is_judged_by_its_manifest_again`, `test_a_packages_link_check_warns_only_of_another_forge_project` (4) | f30a3bc exported with `git archive`, the new test file put over it: 15 failed, 235 passed. With this commit's R16 put over it too, 11: 8 of the 12 on the verdict (the four that passed are the four warnings that must stay), the one on losing verification, and 2 of the package's |
| #418 | fixed, by the owner's decision | 047c484, 475b4f8 | `test_a_flatpaks_manifest_matches_only_by_a_source_of_the_apps_own_module` (26 cases at 475b4f8: 9 where the project is named elsewhere, 4 where it is the app's own, 13 with nothing to judge) | bb452e5 exported the same way, at 047c484's 20 cases: 20 failed, 250 passed; with R16 put over it, 16 on the verdict. For 475b4f8: fd55ae9 exported the same way, 9 failed, 304 passed, 7 of them "matches" for a Flatpak built from the fork |
| #417 | fixed | 0547dbb | `test_a_new_builds_manifest_is_judged_from_nothing_of_the_build_before_it` (6), `test_a_flatpak_flathub_no_longer_has_is_not_verified_and_an_outage_keeps_the_flag` (6), `test_a_new_versions_packaging_is_judged_from_nothing_of_the_version_before_it` | 047c484 exported the same way: 13 failed, 270 passed. 6 on the code (four next builds, the 404, the package), 7 on R16.1.5's sentences alone |
| #416 | fixed | e4d2ad0 | `test_a_flatpak_with_no_manifest_isnt_asked_about_again_until_its_next_build` (2), `test_a_manifest_that_couldnt_be_asked_for_is_asked_for_at_the_next_sync` (6), `test_a_package_with_no_metadata_file_isnt_asked_about_again_until_its_next_version` (4), `test_a_packages_metadata_that_couldnt_be_asked_for_is_asked_for_at_the_next_sync` (6) | 0547dbb exported the same way: 9 failed, 292 passed. The Flatpak with a commit and the four packages on the requests counted; the three outages where no commit is known on the manifest never asked for again; the Flatpak with no commit on `commit_seen` alone (that road already asked once) |
| #179 | fixed (the requirement's text; the code was right) | fd55ae9 | `test_a_channel_that_failed_its_link_check_is_never_recommended_whoever_recommends_it` (5), `test_of_two_trusts_channel_lines_the_one_first_by_name_recommends_where_their_scores_are_the_same` | e4d2ad0 exported the same way: 6 failed, 301 passed, each on R16.3.2's text |

At 475b4f8 `tests/test_channels.py` passes whole (313), and the four document checks (26).

What the tests share, for later batches: `_manifest_of` (a YAML manifest from modules and sources),
`_flathub` (the verified flag and a manifest for one app), and `_asks`, an `Http` for one sync whose
routes can be an `OSError` and whose failing answers keep their headers (`fake_http`'s don't).

**Needs your eye**

- bb452e5 (#411): R16.1.4 has a new paragraph, "Only another project on a forge fails a check…".
    A source on a host that is no forge (a tarball on a download host, a home page) no longer
    warns; with only such sources the link is Unchecked.
- bb452e5 (#411), my reading of "the ID and the verified flag come first": it takes **both**. A
    Flatpak whose ID the project's metainfo names and which Flathub says is verified shows
    "Matches the project" whatever its manifest builds from. The verified flag alone, or the ID
    alone, takes no warning away (Doubts 2).
- bb452e5 (#411), mine and in no finding: the app's own project is its address or anything under
    it, in any case of letters. A release file or a tag's archive on a forge of the project's own,
    and a project in a GitLab subgroup, were warnings and now match.
- bb452e5 (#411), mine and in no finding: a package's check goes by the same rule. A spec whose
    `URL` is a home page and whose `Source0` is on a download host was "its packaging points to
    <the home page>" and is Unchecked.
- 047c484 (#418): R16.1.4's table says "the sources of the app's own module (the last one)", and a
    new paragraph says the manifest is read as YAML or JSON, what is no source of the app, and
    that a manifest AppKata can't read, or whose last module is a file of its own, is Unchecked.
- 475b4f8 (#418): YAML with a quoted scalar or a flow collection that runs over lines, a tag or an
    anchor is "can't read": Unchecked, where 047c484 gave two of those a warning.
- 0547dbb (#417): R16.1.5 says an app Flathub no longer has is not verified, and that a new
    build's manifest, and a new version's packaging, are judged afresh. On a card that means the
    "Built by Flathub from <tag>" line and the match can go at a new build.
- 0547dbb (#417): a 404 from Flathub's verification status sets the flag to 0, as the record's
    proof has it, so a link whose ID Flathub never had now shows the **Community** chip where it
    showed none (Doubts 4).
- e4d2ad0 (#416): R16.1.5 has a closing paragraph, "A file that isn't there is an answer too…".
- fd55ae9 (#179): R16.3.2 reads "your own first, then Score, then name", and "comes last and is
    never Recommended, whoever recommends it: a `Channel` line that names it recommends nothing,
    and the order above decides. When it is the only card, no card is Recommended."

**Needs a run**

- CI's tier 1 on the push. Here only `tests/test_channels.py` and the four document checks ran.
    `tests/test_docs_facts.py` (in #179's proof), `tests/test_requirements_trace.py`,
    `tests/test_channel_ui.py`, `tests/test_backend.py` and `tests/test_forges.py` (which stands in
    for `check_package`) are among what did not.
- The manifest reader against real Flathub manifests: every manifest it has read is one a test
    wrote. From this worktree's root, eight requests to `raw.githubusercontent.com`:
    ```
    /home/dev/kata/AppKata/.venv/bin/python -B -c "
    import sys; sys.path.insert(0, 'src')
    from appkata_core import channels
    from appkata_core.http import Http
    for a in ('org.gnome.gedit', 'org.localsend.localsend_app', 'org.keepassxc.KeePassXC', 'org.kde.kate',
              'com.github.tchx84.Flatseal', 'org.gimp.GIMP', 'org.inkscape.Inkscape', 'io.mpv.Mpv'):
        try:
            text = channels._manifest(Http(), a)
            print(a, len(text), channels._read_manifest(text) is not None, channels.parse_manifest(text))
        except Exception as e:
            print(a, type(e).__name__, e)
    "
    ```
    Each line should say `True` and name the app's own source. `False` is a manifest the reader
    refuses (Doubts 3), and an empty list with `True` one whose last module has no address.
- Not needed: `scripts/test-channels.sh`, a VM. No flatpak or package command changed.

**Guard:** nothing but the files of `docs/relay/`.

**New**

- `src/appkata_core/channels.py:495` (`check_package`): a package matched by AppStream keeps
    "Matches the project" after the distribution's AppStream data stops naming the project. Case:
    a sync where `catalog.by_package(name)` no longer has the project's URL and the package's
    version is the one seen: `version_seen == version` returns the kept check, `matches` with
    the detail "AppStream", until the version changes. #417's class, for the one answer that
    isn't the metadata's. Read only, not run.

**Doubts**

1. #418 has two commits. Reading 047c484's YAML reader again after #179, I found manifests it
    read differently from YAML, seven of them to "Matches the project" for a Flatpak built from a
    fork (475b4f8's message lists the seven, and says "six": its count is wrong). With no
    amending allowed, the correction is a commit of its own. The reader now refuses what it knows
    it can't read, but it is no YAML parser, and I can't show there is no eighth. Two things I
    know it doesn't settle: a key written twice
    (the reader takes the last; whether flatpak-builder does was not checked), and a real,
    unused source in the app's own module, which matches by the requirement's own wording, as
    the finding says.
2. #411's "the ID and the verified flag come first" could also be read as either one being
    enough. I took both, for two cases: a Trust that links a verified Flatpak of another project
    (the flag alone would take R16.1.4's own example warning away), and an unverified build
    published under the project's ID. One case goes the other way under any reading: a fork that
    keeps upstream's metainfo ID, added as a Source, now shows upstream's verified Flatpak as
    "Matches the project" where it warned "its build comes from <upstream>".
3. The reader refuses some YAML that is valid: a quoted scalar or a flow collection over several
    lines, a tag, an anchor. Such a Flatpak is Unchecked, where the pattern before #418 would
    have matched it. How many of Flathub's manifests that is, only the run above says.
4. #417's 404 → "not verified" is 0, not "unknown". A mistyped ID, or one on Flathub's API
    under another name, gets "· community" in App Detail and the Community chip. `None` would
    show no chip and rank the same; the record's proof says 0.
5. The match that is the ID's is kept in the manifest's place (`state`, with the detail "same ID
    as the project's metainfo"), since a column for the manifest's own answer would be a new
    schema version. So when the verified flag goes, or the metainfo's ID changes, the manifest is
    read again though the build is the same: one request more, at that sync only. If that read
    meets an outage, the link shows the ID's match for that one sync.
6. Where the remote gives no commit, `commit_seen` is now the word "unknown" once the manifest
    was read (#416's commit says why). Nothing but `check_flatpak` reads the column.
7. `_debian_metadata` still builds only a `main` path, as the finding notes: a package in
    `contrib` or `non-free` gets a 404, is Unchecked, and is now asked about once a version.
8. Each new test's cases that only R16's text fails are counted apart in the table; the rest
    fail on the code.

### The coordinator, after batch 3

Checked at `bee32cb`: the transcript ran on Fable 5.2 throughout; the guard names only `docs/relay/`; `tests/test_channels.py`, `tests/test_channel_ui.py`, `tests/test_docs_facts.py`, `tests/test_requirements_trace.py` and the four document checks pass (364). Pushed; CI runs tier 1.
The manifest reader against eight real Flathub manifests (batch 3's command, run by the coordinator): seven are read (gedit, LocalSend, Kate, Flatseal, GIMP, Inkscape, mpv; mpv's has no source of its own at the top). **org.keepassxc.KeePassXC's is refused** (`_read_manifest` gives None, so the link is Unchecked): its `finish-args` list has comment lines indented deeper than the list's items (`    # X11 + XShm access` above `  - --share=ipc`). That is ordinary YAML, and batch 4 takes it as #418's follow-up: comments anywhere are skipped, with a test from that manifest's shape, and the eight-manifest command run again (it needs `raw.githubusercontent.com`; it's light, run it).
The new fault is filed as #790 and joins batch 4. Doubts 1–6 stand as written; the reader that is no YAML parser, #411's reading of "first", the Community chip on a 404, the changes in the same lines, and R16.1.5's sentences go under Needs your eye.

## Batch 4

Done 2026-12-22 by one agent (Fable 5.2). No uncommitted work was found, so nothing was taken over.

**Files touched:** `src/appkata_core/sync.py`, `src/appkata_core/flatpak.py`, `src/appkata_core/pkgbackend.py`,
`src/appkata_core/catalog.py`, `src/appkata_core/channels.py`, `docs/requirements/R16-package-channels.md`,
`tests/test_channels.py`, `tests/test_backend.py`, `docs/relay/progress.md`. `tests/test_backend.py` is in no
record of this batch: #738's proof asks that App Detail says "Same file", which only the backend's
own tests can show (they are the ones that need PySide6).

**Counts:** fixed 5, no defect 0, remedy changed 1, set aside 0, still left 0, new 5 (three of them
fixed in a finding's commit, two only listed).

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #270 | fixed, by the record's note: two new readers, the old ones as they were | 3d84c7b | `tests/test_channels.py`: `test_sync_removes_an_install_only_when_it_was_told_the_copy_is_gone` (14 cases: 9 ways the question can't be asked, 5 answers that mean "removed") | 02bc5bf exported with `git archive`, the new test file put over it: 21 failed, 21 errors, 285 passed. Of the 14 new cases, 9 fail on the records deleted, and the 5 "removed" ones only on the package manager not being asked in untranslated words (they are the controls). The other 7 failures and the 21 errors are older tests whose stubs replace the two new readers (`flatpak.listed`, `pkgbackend.query_installed`), which that code doesn't have |
| #622 | fixed, by the owner's decision | 934b093 | `tests/test_channels.py`: `test_a_flatpaks_update_is_held_until_its_build_is_the_minimum_age_old` (7), `test_a_held_flatpak_update_is_offered_once_old_enough_and_its_date_is_asked_for_once_a_build`, `test_minimum_age_doesnt_hold_a_packages_update_nor_one_the_system_makes`, `test_flatpak_is_asked_in_its_own_untranslated_words` | 3d84c7b exported the same way: 8 failed, 329 passed. The 4 held cases, the one that goes from held to offered, and the untranslated words; and two older tests that now read the `date` kept in `pending`. The 3 cases that are offered at once, and the package's, pass there: the controls |
| #738 | fixed, by asking `flatpak info` | 9f626a4 | `tests/test_channels.py`: `test_the_commit_kept_after_an_update_made_outside_appkata_is_the_whole_commit` (2). `tests/test_backend.py`: `test_a_flatpak_updated_outside_appkata_is_the_same_file_as_the_commit_a_reviewer_had` | 934b093 exported the same way, both test files put over it: 10 failed, 425 passed. The 3 new ones (12 digits kept; `sameFileAs` empty), and 7 older cases that now read the commit kept too |
| #782 | fixed | 1dbf6fa | `tests/test_channels.py`: `test_with_an_app_in_both_installations_sync_holds_a_record_against_its_own_copy` (a record of the system's installation, and of the user's) | 9f626a4 exported the same way: 2 failed, 339 passed. The system's record at its first step (the other copy's update taken for its own), the user's at the second (the updater named is the other copy's). The later steps (the other copy's pending update, this copy's removal) were not seen failing apart: the test stops at the first |
| #790 | fixed | 9dee0be | `tests/test_channels.py`: `test_a_package_matched_by_appstream_matches_only_while_appstream_names_the_project` (8: what the metadata says in its place × how AppStream stopped naming it) | 1dbf6fa exported the same way: 8 failed, 341 passed, each on "matches · AppStream" kept (the same with this commit's R16 put over it) |
| #418 follow-up | remedy changed: not comments, a quoted scalar that runs over lines | 44a27c4 | `tests/test_channels.py`: `test_keepassxcs_own_manifest_on_flathub_is_read`, `test_a_quoted_scalar_that_runs_over_deeper_lines_is_one_line_folded_as_yaml_folds_it` (11), 14 new cases of `test_a_flatpaks_manifest_matches_only_by_a_source_of_the_apps_own_module` (40 now), one of `test_a_packages_link_check_warns_only_of_another_forge_project` | 9dee0be exported the same way: 48 failed, 328 passed, 29 of them on R16.1.4's new sentence alone; with this commit's R16 put over it, 19 failed, 357 passed, each on the code |

At 44a27c4 `tests/test_channels.py` and `tests/test_backend.py` pass whole (376 and 96), and the four
document checks (26). Two tests of `tests/test_install_review.py` were run beside
them after #270 and #622 (`-k "every_program_appkata_runs or harness_finds"`): the commands the
code runs by name are still all reserved.

What the tests share, for batch 5: `TwoInstallations` now has `broken` (a command that fails for one
installation), `changes` (the lines of `flatpak history`) and a `date` for each offer, which
`remote-info` prints; `_apps_row` gives an app's state, note and update as the Apps view has them,
and `Later` moves that view's clock.

**Remedy changed**

- #418's follow-up: the coordinator's notes give the comments indented deeper than `finish-args`'
    items as what the reader refused. It never refused those (a comment line is dropped before
    anything is read; the new test holds that shape). It refused line 98 of the manifest, a build
    command of the dependency botan: a double-quoted scalar that runs over six lines, which
    475b4f8 refused on purpose. Such a scalar is now read, folded into one line as YAML folds it,
    where every further line is indented deeper than the line it opens on and none is empty; any
    other is refused as before (batch 3's five cases of it still are). The commit says why that
    limit is what keeps the fault 475b4f8 fixed from coming back.

**Needs your eye**

- 3d84c7b (#270): R16.4.1 says "A check that couldn't be made removes nothing: when flatpak or the
    package manager isn't there to ask, its command fails, or the package is in the middle of a
    change, the install stays as it is until a sync that can ask." It also names `flatpak list`
    where it said `flatpak info`: `list` is what runs. The log gets a line when a check is skipped.
- 3d84c7b (#270), mine and in no finding: a package dpkg has unpacked or half configured (a Sync
    during an upgrade) was "removed outside AppKata" too. It is "couldn't ask" now.
- 934b093 (#622): a Flatpak that AppKata updates, whose pending build is younger than the minimum
    age, shows "Held · N days left" in place of the Update button, isn't sorted to the top, and is
    left out of Update all. R16.5.7 stays as it is, by the decision.
- 934b093 (#622), mine and in no requirement: a pending build whose date flatpak doesn't give is
    held the whole minimum age (and asked about again at each Sync), as a release without a date is.
- 934b093 (#622), mine and in no finding: every flatpak command runs with `LC_ALL=C.UTF-8`.
    flatpak's own error line in a toast ("couldn't install …: <flatpak's words>") is then English
    whatever the session's language.
- 1dbf6fa (#782): R16.4.1 says "A Flatpak is checked in the installation AppKata installed or
    adopted it in (R16.4.2): where the same Flatpak is installed both for the user and for all
    users, what happens to the other copy (an update, a removal, a newer build waiting) changes
    nothing of the one AppKata tracks." A copy moved from one installation to the other outside
    AppKata is "removed outside AppKata".
- 9dee0be (#790): R16.1.5 has a line for the AppStream URLs: "every sync, from the distribution's
    AppStream data on this computer, which costs no request. A match they no longer give goes at
    the next sync, and the packaging metadata is judged in its place." A package's "Matches the
    project" can so go, or turn into a warning, between two of its versions.
- 44a27c4 (#418's follow-up): R16.1.4 says "An address is judged as what is fetched:
    `github.com/owner/app/../../someone/fork` names `someone/fork`." A Flatpak or a package whose
    address leaves the project that way was "Matches the project" and is a warning.
- 44a27c4, mine: an address with an encoded slash (`%2f`), a backward slash or white space in it
    counts for nothing, like a home page. `%2e` is read as a dot.
- 44a27c4: batch 3's line "a quoted scalar … that runs over lines … is can't read" now holds only
    for one whose further lines aren't all deeper, or that has an empty line.

**Needs a run**

- CI's tier 1 on the push. Here only `tests/test_channels.py`, `tests/test_backend.py`, the four
    document checks and the two tests named above ran. `tests/test_channel_ui.py`,
    `tests/test_docs_facts.py`, `tests/test_requirements_trace.py`, `tests/test_forges.py` and the
    Windows run are among what did not.
- The real package managers' words, which `pkgbackend.query_installed` reads (#270). rpm's were
    run here (rpm 4.19.1.1: "package x is not installed", exit 1; the same line after "error:
    cannot open Packages database", exit 1, for a database that can't be opened). dpkg-query's are
    from its source and were not run. In the Ubuntu channels container, from a copy of this branch:
    `python3 -c "import sys; sys.path.insert(0,'src'); from appkata_core import pkgbackend as p; print([p.query_installed(n, 'apt') for n in ('bash', 'no-such-package-xyz')], p.query_installed('bash', 'dnf'))"`
    should print `['<a version>', ''] None` (no rpm there).
- `scripts/test-channels.sh ubuntu` and `scripts/test-channels.sh fedora`, from this worktree's
    root: the first run of the changed Sync against a real flatpak. What only it can show:
    `flatpak remote-info` prints the pending build's date as `Date: 2026-09-24 10:00:00 +0000`
    under `LC_ALL=C.UTF-8` (#622; after the script's "a new build is pending" step the record's
    `pending` should hold a `date`), `flatpak info` gives the whole commit (#738), and
    `flatpak history --columns=time,change,ref,commit,installation,tool` names the installation
    `user` or `system` (#782). `scripts/channels_e2e.py` has no case for any of the three and I
    added none: it is in no record of this batch.
- Not needed: a VM.

**Guard:** nothing but the files of `docs/relay/`.

**New**

Fixed in a finding's commit, each small and in a file that finding changes (the commits say so):

- `src/appkata_core/channels.py` (`_address`, `_judge`), in 44a27c4: an address was judged by its
    parts as written, so `https://github.com/victim/app/../../someone/fork` was "a file under the
    project": **"Matches the project", with the tag, for a Flatpak built from the fork**, and for a
    package whose spec or metadata names such an address. Run:
    `git ls-remote https://github.com/flathub/flathub/../../flatpak/flatpak HEAD` gives
    flatpak/flatpak's HEAD (git 2.52, curl 8.12.1; "warning: redirecting to
    https://github.com/flatpak/flatpak/"). It came in with #411's "or anything under it" (bb452e5).
    A wrong trust verdict a packager can cause: the coordinator may want it filed at more than Low.
- `src/appkata_core/channels.py` (`_yaml_lines`), in 44a27c4: a plain `url:` that goes on in the
    next line, indented deeper, is one scalar to YAML and was read as its first line alone. Case:
    `url: https://github.com/victim/app` and under it `/../../someone/fork`. With the curl here it
    builds nothing ("URL rejected: Malformed input", for the space); an older curl was not tried.
- `src/appkata_core/flatpak.py` (`run`), in 934b093: flatpak translates the labels `parse_info`
    reads and the errors `uninstall` and `unmask` read, and was run in the session's language.
    Case: a session in German; an install's record gets no commit or version. Read from flatpak's
    source (its labels are `_("Commit:")`…), not run: no flatpak here.

Listed only:

- `src/appkata_core/sync.py:541` with `src/appkata_core/flatpak.py:399` (`updates`), and
    `src/appkata_core/sync.py:545` with `src/appkata_core/pkgbackend.py:874` (`pending_updates`): a
    `flatpak remote-ls --updates`, `apt list --upgradable` or `dnf check-update` that fails (no
    network, a lock) is read as "nothing newer", and Sync takes `pending` out of every record
    (`sync.py:597`, `:617`). Case: a Sync while offline; "Update available" and the "Held" note go
    until a Sync that can ask. #270's class, for the pending update. Read only, not run.
- `src/appkata_core/pkgbackend.py:611` (`installed_version`), which install, update, uninstall and
    the foreign scan still ask: a failed dpkg-query or rpm, and a package dpkg has unpacked or whose
    triggers are pending ("installed" isn't in "install ok triggers-pending"), are "not installed".
    Case: `install_channel` right after an install whose triggers haven't run records `pkgVersion`
    as "". Read only, not run. Sync no longer asks this reader.

**Doubts**

1. The manifest reader is still no YAML parser. What stands behind the follow-up is a comparison
    with libyaml (PyYAML's `CSafeLoader`, which the system's `python3` has and the project's venv
    doesn't), run from the scratch folder: 3.3 million generated manifests, 249,000 of them YAML
    that loads, 176,000 judged by the reader, none with a verdict other than the one libyaml's
    reading gives; and the seven real manifests kept read the same. It compares the reader with
    YAML, so it can't find a fault of the judging: the dot segments came from reading its output.
    A shorter copy of it is below, since the scratch folder is gone (the counts are from the
    longer one, run with the fork's module last and with the project's last); as a test it would
    need PyYAML where the tests run (`pytest.importorskip("yaml")` would skip it in the venv).
2. 44a27c4's message says curl takes the dot segments out before it asks. What I saw is only what
    the `git ls-remote` above printed: the other repository's HEAD, after a redirect, so it may be
    GitHub that resolves them. `%2e%2e` in their place gave "Not Found" there, and a space was
    refused by curl: reading `%2e` as a dot, and white space as no address, are caution, not
    something seen to fetch.
3. #622: the hold is on the newest build, the only one `flatpak update` installs. A remote that
    publishes more often than the minimum age keeps its app held for good; a release-based app
    falls back to an older release that is old enough, and a Flatpak could only by
    `flatpak update --commit`, which pins it (R16.5.7). I built what the decision says.
4. #622: `_demo_channel_installs` (the tour's demo channels, `backend.py`) works out its own state
    and doesn't apply the hold: with a minimum age set, a demo Flatpak's update is still offered.
5. #622: `LC_ALL=C.UTF-8` is set for every flatpak command, the long ones' progress too. Where the
    system has no such locale flatpak falls back to "C", which is as good for the labels.
6. #270: with flatpak gone from the PATH for good (uninstalled), its records stay in the Apps
    view, and Uninstall from AppKata fails with flatpak's absence. The finding's remedy asks for
    exactly that skip; nothing says when such a record should go.
7. #270: a record is skipped whole when it couldn't be asked about, its pending update and "held"
    flag as they were. For a package I return "couldn't say" for rpm whenever anything is on
    stderr with a failing exit, so an rpm that warns and fails is never "removed".
8. #782: `user` and `system` in `flatpak history`'s installation column are from memory of
    flatpak's source (the tests' recorded line has `user`). The match is loose on purpose: a line
    that names neither still counts as this copy's, so a wrong memory loses no "Updated by".
9. #790: an AppStream catalog with nothing of the distribution's in it is "couldn't ask", and
    keeps the match. One that has the distribution's data without the package drops it.
10. #270 changes the pass over the tracked installs that #654 (U27) also changes: the Flatpaks
    are now two listings by installation (`listings[system]`), and a package is asked through
    `pkgbackend.query_installed`.
11. The stubs: `fake_pkgs` now replaces `pkgbackend.query_installed` too, and three older tests
    replace `flatpak.listed` and `flatpak.info` where they replaced `flatpak.installed`. That is
    why the counts on the code before #270 have errors in them.

### The comparison with libyaml (Doubts 1)

From the worktree's root, with the system's `python3` (PyYAML with libyaml): `python3 -B compare.py 300000 1`
(a count and a seed; 36 seconds here, and "23233 load as YAML, 16401 the reader judged, 0 with
another verdict"). It prints each manifest the reader judges otherwise than
libyaml's reading would be judged, and a last line of counts. On 9dee0be it prints 391 for
`200000 1`, all a plain `url` that runs over lines; on 44a27c4 none.

```python
import random, sys, yaml
sys.path.insert(0, "src")
from appkata_core import channels
V, F = "https://github.com/victim/app", "https://github.com/someone/fork"
BASE = ["app-id: org.evil.App", "modules:", "  - name: unused", "    sources:", "      - type: git", f"        url: {V}", "        tag: v9",
        "  - name: app", "    build-commands:", "      - make", "    sources:", "      - type: git", f"        url: {F}", "        tag: v2"]
NOISE = ["x-note: it", "'is", '"is', "more'", 'isn"t', "x-more: isn't", '- "a \\', '- "a', "- 'a", 'b"', "b'", '# c "', "# c '", "", 'dest: "a',
         'dest: b"', "dest: 'a", "dest: b'", "- type: git", f"url: {V}", f"url: {F}", "sources:", "- name: z", "modules:", "'", '"', "x: 'y", "z'",
         'k: "v\\', 'w\\\\"', '\\"', 'a: ["b', 'c"]', "text", "more text", "-", '"k": "v', "'k': 'v", f'url: "{V}', f"url: '{V}", f'"{V}"', f'{V}"',
         f"{V}'", '"url":', "'url':", '": x', "': x", "- |", "x: |", "x: >-", 'x: "', "x: '", '- "', "- '", "  deeper", "x:", "- x: 'a", '- x: "a',
         'tag: "v2', "tag: 'v2", 'v3"', "v3'", "/../../someone/fork", f"{V}/../../someone/fork", "url:", f'url: "{V}\\', "/x\"", "/x'", '--flag \\',
         '--last"', "--last'", '"a \\', 'b" # c', "- name: late", f"- url: {V}", "type: git", "#", "# url: x"]

def verdict(addresses):
    hit, others = channels._judge(V, addresses)
    return "matches" if hit is not None else "built from " + others[-1] if others else "unchecked"

def yamls(text):
    try:
        data = yaml.load(text, Loader=yaml.CSafeLoader)
    except Exception:
        return None                                   # no build
    mods = data.get("modules") if isinstance(data, dict) else None
    own = mods[-1] if isinstance(mods, list) and mods else None
    srcs = own.get("sources") if isinstance(own, dict) else None
    return [s["url"].strip() for s in (srcs if isinstance(srcs, list) else []) if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"].strip()]

rnd, loads, judged, differ = random.Random(int(sys.argv[2])), 0, 0, 0
for _ in range(int(sys.argv[1])):
    lines = list(BASE)
    for _ in range(rnd.randint(1, 5)):
        lines.insert(rnd.randint(2, len(lines)), " " * rnd.choice((0, 2, 4, 6, 8, 10, 12)) + rnd.choice(NOISE))
    text = "\n".join(lines) + "\n"
    want, got = yamls(text), [s["url"] for s in channels.parse_manifest(text)]
    loads, judged = loads + (want is not None), judged + bool(want is not None and got)
    if want is not None and got and verdict(got) != verdict(want):
        differ += 1
        print(verdict(got), "where libyaml gives", verdict(want), "\n" + text)
print(f"{loads} load as YAML, {judged} the reader judged, {differ} with another verdict than libyaml's reading gives")
```

### The coordinator, after batch 4

Checked at `c92d445`: the transcript ran on Fable 5.2 throughout; the guard names only `docs/relay/`; `tests/test_channels.py`, `tests/test_backend.py`, `tests/test_channel_ui.py` and the four document checks pass (512). Pushed; CI runs tier 1.
Doubt 1: the coordinator's diagnosis of KeePassXC's manifest was wrong; the batch's is right, and all eight manifests now read. Doubt 2's `..` address and the continued plain `url` came in with this branch's own reader (#411, #418) and never reached master: no issue, and the description names both fixes. flatpak's language (`934b093`) was on master: filed as #794, closed by this unit. The two listed faults are filed as #795 and #796 and go to U27, which changes the same loop (#654). Doubts 5–10 stand as written and go under Needs your eye where they change what the user sees or what R16 says; doubt 8's real-tool runs are in CI's channels jobs and the Mint desktop VM run at the unit's end. Batch 5 is the last.

## Batch 5

Done 2026-12-22 by one agent (Fable 5.2). No uncommitted work was found, so nothing was taken over.

**Files touched:** `src/appkata_core/assets.py`, `src/appkata_core/install.py`, `src/appkata/backend.py`,
`src/appkata/channelui.py`, `src/appkata/qml/InstallDialog.qml`, `src/appkata/qml/AppDetail.qml`,
`scripts/channels_e2e.py`, `scripts/demo_data.py` (a docstring),
`docs/requirements/R4-installing-updating-and-uninstalling.md`, `docs/requirements/R16-package-channels.md`,
`tests/test_core.py`, `tests/test_dialog_contract.py`, `tests/test_install_review.py`, `tests/test_channels.py`,
`tests/test_channel_ui.py`, `tests/test_backend.py`, `docs/relay/progress.md`. `tests/test_channels.py` is in
no record of this batch: #556's record says no test reads the script, and its test went there.
`src/appkata_core/catalog.py`, which #324's note names, needed no change.

**Counts:** fixed 6, no defect 0, remedy changed 0, set aside 0, still left 0, new 3 (one fixed in a
finding's commit, two only listed).

| Finding | Outcome | Commit | Test | Shown failing |
|---|---|---|---|---|
| #324 | fixed, by the owner's decision | 79701db | `tests/test_core.py`: `test_a_flatpak_bundle_is_a_per_user_package_and_no_system_package`. `tests/test_dialog_contract.py`: `test_the_card_of_a_flatpak_bundle_says_it_is_a_per_user_package_installed_for_you_only` (3: beside an AppImage, a .deb, both), `test_app_detail_says_a_flatpak_bundle_is_a_per_user_package` (4) | 0eb0418 exported with `git archive`, the two test files put over it: 6 failed, 93 passed. The two that pass are the controls of the App Detail test (an .rpm, an AppImage) |
| #662 | fixed | 2bec54a | `tests/test_install_review.py`: `test_a_flatpak_bundle_is_recorded_under_its_apps_id_whatever_comes_with_it` (6), `test_a_flatpak_bundle_whose_app_flatpak_doesnt_name_or_have_is_not_recorded` (5), `test_a_flatpak_bundle_that_flatpak_refuses_fails_with_flatpaks_own_last_line` | 79701db exported the same way, `-k bundle`: 11 failed, 1 passed. Of the 6, four on the ID recorded (the runtime's, three times; "runtime/org.appkata.Platform/x86_64/1" once) and two (the app alone, an update) only on flatpak not being run in its untranslated words; the 5 on no error raised; the one that passes is the control (flatpak's own refusal) |
| #556 | fixed | 314c1d9 | `tests/test_channels.py`: `test_the_end_to_end_run_fails_where_its_flatpak_half_was_asked_for_and_flatpak_isnt_there` (4) | 2bec54a exported the same way: 1 failed, 379 passed: "flatpak missing" ends "all passed", exit 0. The other three are the controls |
| #423 | fixed, by the owner's decision | 80c1f2e | `tests/test_channel_ui.py`: `test_a_normal_channels_shows_no_made_up_facts_whatever_the_environment_or_the_data_folder_holds` (3), `test_only_the_tours_backend_takes_the_made_up_channel_facts` (2); `test_demo_channels_recommend` puts the facts in as the tour does | 314c1d9 exported the same way: 4 failed, 15 passed. The two with the switch set on the facts shown; "the file alone" on the shipped code naming the switch; "a normal run" on the slot loading the facts. "the tour" passes: the control |
| #737 | fixed | 4b6eaa6 | `tests/test_backend.py`: `test_a_review_names_the_channel_its_copy_was_installed_from_and_a_flatpaks_commit` (10: five Flatpaks, three packages, a release's file, a release's bundle), read from `reviewData` and from the file `saveReview` writes | 80c1f2e exported the same way: 8 failed, 98 passed. The two that pass are the controls (the release's file and bundle) |
| #785 | fixed, at Install's entry (Doubts 6) | a8e7c0f | `tests/test_backend.py`: `test_a_first_install_with_a_channel_saved_goes_through_that_channel` (8: four ways the first install ended × beside an AppImage, the only way to install), `test_a_saved_channel_that_is_no_longer_offered_is_decided_as_a_first_install` | 4b6eaa6 exported the same way: 9 failed, 106 passed. The 8 as the finding says: the release's AppImage taken with no dialog, or "no download for this computer in 1.0". The ninth fails on a difference that was no fault: the release's file was installed there too, chosen by `_install` and not from the plan |

At a8e7c0f the six touched test files pass whole (1251: `test_install_review.py` 638, `test_channels.py` 380,
`test_backend.py` 115, `test_dialog_contract.py` 62, `test_core.py` 37, `test_channel_ui.py` 19), and the four
document checks (26). `test_install_review.py` takes four and a half minutes here.

What the tests share: `flatpak_stub` (`tests/test_install_review.py`), a stand-in `flatpak` program first on
the PATH for a bundle from a release; `a_flatpak_link` (`tests/test_backend.py`), a real Backend with a
Flatpak link and batch 1's `TwoInstallations` behind `flatpak.run` and `flatpak._stream`.

**Needs your eye**

- 79701db (#324): a release's Flatpak bundle has the chip **Per-user package** and the sentence
    "Installed for you only with Flatpak; no admin password." (the decision's words, with a full stop
    like the other cards'). The chip is grey, like System package's.
- 79701db (#324): App Detail's chip and the note under **Install options…** say
    "flatpak · per-user package". R4.9.5 has it as a third example.
- 79701db (#324), what a third kind brings and the decision doesn't say: a release with a bundle
    and a `.deb` (or `.rpm`) and no portable file now opens the install dialog; both were "system"
    before and the bundle was installed unasked. R4.9.1 reads "files of more than one of R4.2.1's
    three kinds … (for example an AppImage and an `.rpm`, or a Flatpak bundle and a `.deb`)".
- 79701db (#324): R4.2.1's heading is "Portable, per-user package or system package", and its
    table's new row "Flatpak bundle | Per-user package (R4.3.2): installed for you only, with no
    admin password".
- 79701db, mine and in no finding: the dialog's opening sentence counts its cards ("This release
    can be installed three ways on Linux x86_64"); it said "two ways" whatever their number.
- 2bec54a (#662): R4.3.2 has two more sentences: the record keeps the ID of the bundle's app as
    flatpak reports it, never a runtime's, and only once `flatpak info --user` has it; "where
    flatpak names no app, or doesn't have the one it named, the install fails and nothing is
    recorded". The record named no requirement file; the brief's rule on observable rules put them there.
- 2bec54a (#662): two new error toasts, "<App>: flatpak didn't say which app it installed, so
    AppKata can't keep track of it" and "<App>: flatpak said it installed <ID>, but <ID> isn't
    installed for you". In the first case flatpak has installed something AppKata has no record of.
- 80c1f2e (#423): nothing the user sees. `APPKATA_DEMO_CHANNELS` does nothing any more.
- 4b6eaa6 (#737): a review's Details for a Flatpak are Date, Platform, Channel ("Flathub
    org.example.Demo (verified)", or "vendor org.example.Demo" for another remote) and Commit; for
    a package Date, Platform and Channel ("Ubuntu package 1.0-1", by the repository that checked
    it; "Package 1.0-1" where none did). Neither has a File line any more: it held the channel's
    own name ("flathub org.example.Demo", "demo"). No requirement changed: the forms are R10.3.4's
    examples.
- a8e7c0f (#785): R16.3.3 has two more sentences: a channel can be saved for an app that isn't
    installed, "**Install** then goes through that channel again without asking; where the channel
    is no longer offered, the install is decided as a first one."

**Needs a run**

- CI's tier 1 on the push. Here only the six touched test files and the four document checks ran.
    `tests/test_docs_facts.py`, `tests/test_requirements_trace.py`, `tests/test_qml_slots.py`,
    `tests/test_layout.py`, `tests/test_sandbox_backend.py`, `tests/test_sandbox_ui_surfaces.py`,
    `tests/test_demo_promises.py`, `tests/test_windows.py` and the Windows run are among what did not.
- CI's `tour` job (`scripts/test-layout.sh`), for #423 and #324: the channel screens C10, A17 and S17
    must still draw their made-up channel facts (the tour's backend is the one made with
    `heal=False`), and `InstallDialog.qml` and `AppDetail.qml` changed. No tour screen has a bundle.
- `scripts/test-channels.sh ubuntu`, from this worktree's root. `scripts/channels_e2e.py` has three
    things that were never run:
    - #556: the check "flatpak is here", first of the Flatpak half. Its proof's other half, by hand:
        the same container with `flatpak` not installed and no `--no-flatpak` must end
        "== FAILED: flatpak is here", exit 1 (in `scripts/test-channels.sh`'s `docker run`, with
        `apt_setup` without `flatpak`; the script itself is U21's and was not changed).
    - #662: `bundle_from_a_release`, after "adopted and uninstalled": a bundle made with
        `flatpak build-bundle` from the local repository, installed by `install.install` with every
        Flatpak of the user's uninstalled first (so its runtime is pulled in from `aktest` and
        printed first), recorded as `org.appkata.Hello`, uninstalled; then once more with the
        runtime there. Seven checks.
    - #430 and #167, as the notes after batch 2 placed it: `another_remote`, before it: the local
        repository as `akother`, set up for nobody, then `--system` only, then `--user`. Three checks.
- The Mint desktop VM at the unit's end, by hand, from a copy of this branch: on an app whose
    release has an AppImage and a `.flatpak`, **Install**: the bundle's card should have the grey
    **Per-user package** chip and its sentence. For #785: choose a Flatpak card with Flathub not set
    up, dismiss "Add Flathub?", press **Install** again: "Add Flathub?" comes back, and no AppImage
    is downloaded.
- Not needed: the Windows VM.

**Guard:** nothing but the files of `docs/relay/`.

**New**

Fixed in a finding's commit, small and in a file that finding changes (the commit says so):

- `src/appkata/qml/InstallDialog.qml:88`, in 79701db: "This release can be installed two ways" over
    three cards. Case: a release with an AppImage, a Flatpak bundle and a `.deb`, which were three
    cards before #324 too.

Listed only:

- `src/appkata/backend.py:1012` (`_install_channel`, its `work`): a channel install cancelled while
    it waits its turn isn't taken out of the queue. The release's road checks first
    (`backend.py:1134`, "if url in self._cancel: raise install.Cancelled()"); this one doesn't.
    Case: two installs queued, **Cancel** on the second, a Flatpak: when its turn comes
    `flatpak install` is started, and `flatpak._stream` ends it at its first line of output: an
    error toast, "<App>: couldn't install <ID>: flatpak failed", where "cancelled" should be said
    and nothing started (R4.8.3). Read only, not run.
- `src/appkata/qml/AppDetail.qml:273` with `docs/requirements/R4-installing-updating-and-uninstalling.md`
    (R4.9.5): the requirement's example of the chip is ".rpm · system package", and the chip says
    "rpm · system package" ("deb · system package"): the kind's name, with no dot. A text that
    differs, either way round. I wrote my own example as the chip shows it ("flatpak · per-user
    package"). Read only.

**Doubts**

1. #324's category is the word "peruser" in the plan and the QML (`category === "peruser"`),
    `assets.PER_USER` in the code. `choose(prefer="system")` no longer takes a bundle; nothing in the
    application calls `choose` with a category (only kinds), so that half of the record's proof is
    the function's alone.
2. #662: what flatpak prints for a bundle is from the finding's own run (flatpak 1.14.6: "Installing
    app/org.appkata.Hello/x86_64/stable"). I take the last `app/` ref, since a bundle holds one app
    and what it needs comes first. `flatpak info`'s "Ref:" line is checked where it is there, and
    an `info` without one is taken as confirming. What `flatpak install` prints when the bundle's
    app is installed already (an update from the next release's bundle) I don't know: "Updating
    app/…" is read the same, and anything without an `app/` ref now fails the install where it
    recorded a guess. Only the channels container shows the real thing, and it has no update case.
3. #662's two e2e functions were written blind: no flatpak here. `flatpak list --columns=application`
    printing no header when piped is the same assumption `flatpak.listed` makes. If
    `bundle_from_a_release` fails for a reason of the script's own, its `finally` puts the runtime
    back so that `flathub_for_all_users_alone` after it is not disturbed.
4. #556's test loads the script into the test process. The script sets `APPKATA_DATA` by default
    and puts `/src/src` on `sys.path` as it loads; the test sets both back (`monkeypatch`).
5. #423: the backend knows the tour by `heal=False`, which is what `app.py` passes for `--tour`
    and nothing else in the application does. A `tour=` argument would say it better, but
    `app.py` is in no record of this unit and six other units change it. The tests' backends are
    made with `heal=False` too, which is how "the tests inject them as the tour does" holds. The
    sibling tour slots (`demoSelfUpdated`, `demoMsvcrt`, `demoSandbox`, `demoBusy`, `demoSelfInstall`)
    are not gated: the record leaves them to #449, and `_staged` is there for it. `--tour` is
    itself a flag of the released program: a run with it and a `demo-channels.json` in the data
    folder shows the made-up facts, as the tour.
6. #785 is fixed in `Backend.install`, not in `_install` as the finding sketched: `_install` is
    also the road of an update and of a chosen version, and the channel's card needs the plan,
    which `install` already makes off the main thread. The behaviour is the remedy's. One thing
    I chose: with a channel saved, the next Install shows no dialog (as a saved kind of file shows
    none). The other reading of R16.3.3 would open the dialog on the saved card.
7. #785, not changed: any saved install setting, not only the dialog's answer, makes Install skip
    the probe (`saved` is the whole `app_settings.install` row). An app that was installed with no
    dialog, given a sandbox of the user's, and uninstalled, is installed next time with no dialog
    even if its release then has two kinds of file. Not listed under New: R4.9 asks "the first
    time an app is installed", and whether that is a first time is the owner's reading.
8. #737: "(verified)" is Flathub's flag as the link check last kept it, not asked anew. A package's
    line doesn't name the package, only its repository and version, as R10.3.4's examples do
    ("Debian package 3.5.1-1"); R10.3.2 says "the Details say which package it was".
9. The mutation baseline for channels (`docs/hardening/mutation/survivors/channels.json`) lists 19
    survivors in `channelui.demo`, which is gone. It was not touched.
10. In the "shown failing" runs, the cases that fail only on a requirement's sentence are none this
    batch: each new test's requirement check comes after its checks of the code.

### The coordinator, after batch 5

Checked at `bb9b5d7`: the transcript ran on Fable 5.2 throughout; the guard names only `docs/relay/`; the six touched test files and the four document checks pass (1277). The three new faults are filed: #802 (the dialog's "two ways", fixed in #324's commit, closed by this unit), #803 (a queued channel install's cancel; U27) and #804 (R4.9.5's chip example; U13). Doubts 1, 5 and 6 (the dialog asks in a new case; no dialog with a channel saved; the review's lines) go under Needs your eye. Doubts 2 and 3 are proven by CI's channels jobs (`another_remote`, `bundle_from_a_release`). The relay is done.
