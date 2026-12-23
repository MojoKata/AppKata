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
