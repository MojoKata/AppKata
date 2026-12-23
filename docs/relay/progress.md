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
