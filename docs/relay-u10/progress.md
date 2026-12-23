# Relay progress: CR1's unit U10, Windows, the Everyone folder and its elevated step

4 batches cover the unit's 15 findings, taken from `docs/remediation/CR1-schedule.json` at
`upstream/master` 0711b0d, stacked on U06's branch `cr1-u06-flatpak-channels`.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

Fable 5.2, 2026-12-22. Nothing was taken over: the worktree was clean at 83b97c6.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `tests/test_windows.py`,
`docs/requirements/R15-windows.md`, and this file.

**Counts:** fixed 5, no defect 0, remedy changed 0, set aside 0, still left 0, new 3 (one of them fixed
in #741's commit).

After the last commit: `tests/test_windows.py` 70 passed, 7 skipped (the 7 that need Windows, as
before); the four document tests 26 passed; the guard names only `docs/relay-u10/`.

### The findings

Each test was shown failing by exporting the commit before the fix with `git archive` to a scratch
folder, putting the new `tests/test_windows.py` over it and running that file there.

| Finding | Outcome | Commit | Tests | Failing before |
|---|---|---|---|---|
| #337 | fixed | 0b7f2af | `test_an_apps_name_is_no_part_of_a_command_line_run_with_administrator_rights` (2 names), `test_the_elevated_step_takes_a_path_of_any_name_as_a_value_and_adds_only_a_name_of_the_few_characters` (5 names), `test_the_all_users_shortcut_is_named_by_the_apps_letters_digits_and_a_few_more`; on Windows, more of `test_portable_zip_for_everyone` | on 83b97c6: 8 failed, 54 passed (the program started elevated was `cmd.exe`) |
| #365 | fixed | bcc6761 | `test_safe_names_follow_windows_own_rule_for_a_devices_name` | on 0b7f2af, with R15's new words copied over so that the code's rule is what fails: 1 failed (`con .txt` came back unchanged), 62 passed |
| #359 | fixed | 3768575 | `test_an_all_users_shortcut_leaves_nothing_in_the_temporary_folder` (4 endings; 3 since #370) | on bcc6761: 4 failed (`appkata-lnk-…` left), 63 passed |
| #370 | fixed | 3e66ce7, and dda8585 (tests only) | `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file` | on 3768575: it failed (the step was handed `src`, a file in the temp folder), with 3 tests that use the same stand-in, which follows the script's values: 4 failed, 63 passed |
| #741 | fixed | d2fee9e | `test_an_msi_for_everyone_logs_in_the_administrators_folder_and_its_log_is_handed_back` (3 cases), and `test_an_installer_for_everyone_is_started_by_the_script_that_copies_and_checks_it` changed (3 cases) | on 3e66ce7, with R15's new words copied over: 6 failed, 64 passed |

How they are one design: the elevated step for the all-users Start menu is now a script for Windows'
own PowerShell, started as R15.7.5's is (`run_script_elevated`), with its values as base64
(`windows.all_users_script`). #337 made it that, still copying a `.lnk` from the temp folder; #359
removed that folder in a `finally`; #370 has the script make the shortcut itself, so the folder and
#359's `finally` are gone and #359's test stays. Of #370's two ways, the first (made inside the
elevated step): the other needs administrator rights to make its folder.

### New

1. **Fixed in d2fee9e, in the lines #741 changes.** `src/appkata_core/install.py:1273` (as it was): a
    folder at `<downloads>/<app>/msi.log` made a failed `.msi` install, elevated or not, end with
    `IsADirectoryError` where "the installer exited with code N" belongs. The log is now read only
    when it is a file, and a read that fails is logged.
2. **Not fixed.** `src/appkata_core/windows.py:657` (`remove_shortcut`) and `:49` (`start_menu`): the
    elevated step makes or deletes at whatever path AppKata hands it. The folder comes from
    AppKata's environment (`ProgramData`), and the path to delete from the install's record
    (`install.py:1223`, `:1435`, `:2136`). Case: a record whose shortcut is
    `{"path": "C:\\Windows\\System32\\drivers\\etc\\hosts", "elevated": true}`: uninstalling deletes
    that file with administrator rights, behind the UAC prompt the user expects. It was so before
    the batch (`del /f /q "<path>"`). A remedy: the script is told only the name and asks Windows
    for the folder itself (`[Environment]::GetFolderPath('CommonPrograms')`), as
    `system_folder()` does for System32; the Windows VM's test then can't stand in for the
    all-users Start menu through `ProgramData`. Not small, and the test's design is a choice.
3. **Not fixed; for #768 (batch 3).** `src/appkata_core/windows.py:405-416`, the copy of an `.msi`'s
    log that #741's script hands back at `$logto`: the open follows no link at the log's own name,
    and does follow one in the folders above it, as the download's open does. R15.7.5's step 3
    says so ("as the download's (step 1)"). #768's remedy should cover `$logto` as it covers `$src`.

### Needs your eye

- 0b7f2af (#337): the UAC prompt for the all-users shortcut names **Windows PowerShell**; it named
    Windows Command Processor. R15.5 has a new bullet for it, and R15.2 a clause.
- 0b7f2af (#337): in the **all-users** Start menu the shortcut's file name, which is what the Start
    menu shows, keeps the name's letters, digits and spaces, `.`, `-` and `_`, with `_` for each
    other character: "Notepad++" is "Notepad__", "Foo (beta)" is "Foo _beta_". Letters and digits
    of any script stay (日本語アプリ), with their marks. **Just me keeps the name as it was.** R15.5.
- bcc6761 (#365): R15.16's list of reserved names gains `CONIN$`, `CONOUT$`, `COM` and `LPT` with
    `¹`, `²`, `³`, and "with spaces before" the extension. A release's file with such a name is now
    refused (R4.8.2), and a shortcut for an app named so gets the `_`.
- 3e66ce7 (#370): R15.5 gains "The script makes the shortcut itself, from the program's path and
    the description: it is handed no file from a folder the user's other programs can change."
- d2fee9e (#741): R15.7.5's step 3 says where an `.msi`'s log is written and how its copy is handed
    back. When something is already at the log's name, a failed `.msi` for everyone is reported
    without the installer's output in the App log. Two new lines can appear in the App log:
    "couldn't remove an earlier msiexec log …" and "couldn't read msiexec's log …".

### Needs a run

None of the PowerShell this batch wrote has run anywhere: the whole of `_ALL_USERS`
(`windows.py:605`) and the log's lines in `_ELEVATED` (`:389-393`, `:405-416`). The Windows VM:

    sh scripts/test-windows-vm.sh --tests

What to look at in it, all in `tests/test_windows.py`:

- `test_portable_zip_for_everyone`: the all-users shortcut made and deleted by the new script, and
    now a second app named `x&mkdir %PUBLIC%_appkata_marker&%CMDCMDLINE%` (#337's proof).
- `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file`,
    its Windows part: the script is run and the shortcut read back (target, folder, icon,
    description, no arguments), twice over the same path, then deleted.
- `test_an_msi_for_everyone_logs_in_the_administrators_folder_and_its_log_is_handed_back`, its
    Windows part: msiexec on a file that is no package; then with a link and with a file at the
    log's name. It takes two things of msiexec on trust: that it exits with a code AppKata reads
    as failed, and that its log starts "=== Verbose logging started".
- The tests that run on any system, on Windows itself (the new ones make files named
    `Tool&calc&%CMDCMDLINE%.lnk`, `x' & calc & '.lnk` and one with U+202E in its name).

Answering a UAC prompt needs a person (#59): the VM's session already has administrator rights.

### Guard

Nothing: it names only the files of `docs/relay-u10/`.

### Doubts

1. **The PowerShell is unrun** (above). What I would check first on the VM:
    `[Activator]::CreateInstance([Type]::GetTypeFromProgID('WScript.Shell', $true))` and its
    `CreateShortcut`; `CreateFileW` with `CREATE_NEW` (1) and `FILE_FLAG_OPEN_REPARSE_POINT` for the
    log's copy; msiexec's exit code and log for a non-package.
2. **Where the few characters apply.** Only the all-users shortcut is held to them (that name is
    what reaches the elevated step); Just me is unchanged. And "letters, digits" is Unicode's
    (categories L, M, N), not ASCII's. Either is one line in `windows.shortcut_name` if the owner
    wants the other.
3. `make_shortcut(..., elevate=True)` raises `ValueError`, not `OSError`, for a name that isn't
    `shortcut_name()`'s: `install.py` always names the shortcut through it, so it is a programming
    error and not something to report to the user as a failed shortcut.
4. **bcc6761's message cites R4.4** for the refusal of a release's file name. It is R4.8.2. Not
    amended, as the brief rules.
5. **dda8585 is a second commit for #370**, tests only: the Windows part compared a description
    with curly quotes read back through PowerShell's output, whose encoding is the console's.
6. #741's copy is the whole log, as msiexec wrote it, and AppKata still reads its last 40 lines.
7. No test was added or renamed that is skipped off Windows (the Windows parts are inside tests
    that run everywhere and return early), so `tests/skips/tier1.txt` and `windows.txt` need no line.
8. For batch 4: `windows.shortcut_name(name, scope)` is now the one place the shortcut is named
    (#320), and a declined prompt is as it was (#347): `make_shortcut` raises `OSError(1223,
    "cancelled")`, `remove_shortcut` drops the script's exit code.
9. The mutation baseline of `windows.py` is stale by these changes; nothing was done about it.
10. **The scratchpad is shared with the other units' agents.** My first run on the earlier code
    (8:52 PM) used `scratchpad/before`, and another agent was using that name: I removed and
    re-made that folder once, so that agent's run at that minute may have seen my tree, as mine
    saw its. Every run after that used a folder of this batch's own, removed at the end.

### The coordinator, after batch 1

Checked at `c084565`: the transcript ran on Fable 5.2 throughout; the guard names only the relay folders; `tests/test_windows.py` and the four document checks pass (96 passed, 7 skipped). U06's newer commits merged in (`71a1746`, clean). Pushed; CI runs tier 1.
New 2 is filed as #784 (Med) and joins batch 3, beside #768. New 3 is for batch 3: #768's fix covers the log's copy-back (`$logto`) as well as the download (`$src`). Doubt 2 (the restricted name characters for the all-users shortcut alone; "letters" meaning any script) stands as written and goes under Needs your eye. Doubt 3's wrong citation stays in the commit, and the description cites R4.8.2. The Windows VM run (`sh scripts/test-windows-vm.sh --tests`) is made once, alone, after the last batch. Doubt 6: the mutation baseline is settled when the unit's review asks for it. Doubt 7: every agent now has a scratch folder of its own (the brief says which).

## Batch 2

Fable 5.2, 2026-12-22. Nothing was taken over: the worktree was clean at d22057d.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `tests/test_windows.py`,
`docs/requirements/R15-windows.md`, and this file.

**Counts:** fixed 4 (#373 and #367 are test gaps: their commits are tests only), no defect 0, remedy
changed 0, set aside 0, still left 0, new 0.

After the last commit: `tests/test_windows.py` 119 passed, 7 skipped (the 7 that need Windows, as
before); the four document tests 26 passed; the guard names only `docs/relay-u10/`.

### The findings

"Before" is the commit before the fix, exported with `git archive` to this batch's scratch folder,
with the new `tests/test_windows.py` and R15's new words copied over it, and that file run there.

| Finding | Outcome | Commit | Tests | Failing before |
|---|---|---|---|---|
| #338 | fixed | f8e361e | `test_a_folder_for_everyone_that_is_a_link_or_reached_through_one_is_refused_before_anything_is_read_set_or_made` (6 cases), `test_an_app_for_everyone_is_never_installed_into_a_folder_that_was_there_before_its_first_install` (5), `test_a_first_install_for_everyone_that_fails_or_is_cancelled_removes_the_folder_it_made` (3); on Windows, a junction in `test_portable_zip_for_everyone` | on d22057d: 11 failed (the 6 and the 5: nothing raised, or the app was installed through the link), 73 passed. The 3 of the last test passed before too: see below |
| #339 | fixed | 6e6c595 | `test_a_loosened_app_folder_is_refused_and_never_set_right_and_the_everyone_folder_still_is` (3), `test_an_update_stops_at_an_app_folder_that_was_loosened_and_uninstalling_removes_what_was_put_in_it` (3); on Windows, the loosened folder in `test_portable_zip_for_everyone` | on f8e361e: 6 failed (nothing raised: the folder was set right), 84 passed |
| #373 | fixed (tests only) | 14b3584 | `test_which_folder_for_everyone_is_used_which_is_set_right_and_which_is_refused` (23 rows), `test_an_install_for_everyone_that_is_refused_at_a_folder_names_it_and_places_nothing` (4) | a test gap, so they pass on the code as it is. Shown by 8 faults put into a scratch copy of 6e6c595, each failing some of the 27: the repair's owner test always true (5 failed), the user alone (3), SYSTEM too (1); the last refusal dropped (12); `acl_problem()` without its owner rule (6); `_secure_target()` swallowing the error (4) or not called on the versioned road (4); a folder not protected when it is made (3) |
| #367 | fixed (tests only) | 1fc376d | on Windows, the grants of both folders in `test_portable_zip_for_everyone`; on any system `test_a_folder_for_everyone_is_given_the_grants_r15_4_3_names_and_no_other` (2) | the Windows part can't run here. The other: 6 faults put into `protect()`'s grants in a scratch copy of 14b3584, the whole file run on each: 1 failed for each of 5 (Users without read and run on either folder, "create folders" inherited by subfolders, CREATOR OWNER on the folder itself, Administrators missing), 2 with inheritance left on; nothing else in the file failed for any of them |

What `secure_folder(path, root, recorded)` does now (`windows.py:821`):

1. `link_problem(path)` first: a junction or any other reparse point (`lstat`), or a path that ends
    elsewhere than asked (`realpath`), is refused before anything is read, set or made. It is asked
    of a folder that isn't there yet too, so none is made through a link above it.
2. The Everyone folder is made when missing, as before. An app's folder is made by `os.mkdir`: when
    something is already there and no record names it (`recorded` false: a first install), refused.
3. `link_problem` again, then owner and permissions as before, with one change: only the Everyone
    folder is ever set right. An app's folder is protected when this call made it and only checked
    after that; a loosened one the user or Administrators own is refused with `NOT_SET_RIGHT` added.

**#338's second half** ("a failed or cancelled first install removes the folder it made") was already
so: `_undo_portable` (`install.py:1465`) has removed the folder of a failed first install since #313's
fix. The test of it is new, passes on d22057d, and is what holds it from here: with the refusal, a
folder left behind would refuse every retry.

### Needs your eye

- f8e361e (#338): R15.4.3 item 3 is three bullets now. Three new refusals, each "`<folder>` isn't safe
    for apps for everyone: …": "it is a junction or another kind of link, which whoever made it can
    point at another folder"; "its path leads through a link, to `<where>`"; "it is already there, and
    no app AppKata installed is in it".
- f8e361e (#338): what the user meets of it. An Everyone folder whose path goes through a junction or
    symbolic link is refused, and so is one on a `subst` or mapped drive, or typed with a short
    (8.3) name, since Windows gives all of those another final path. And an app folder that an
    uninstall couldn't remove whole stops the next Everyone install of that app until it is removed.
- 6e6c595 (#339): a loosened app folder is no longer set right; the update stops. R15.4.3 item 3 says
    why, and the error ends "; setting it right would keep whatever was put in it meanwhile, so
    uninstall the app and install it again". **That advice is mine, not the decision's**: the
    decision says the install stops with an error naming the folder. It is one constant
    (`windows.NOT_SET_RIGHT`) and one sentence of R15.4.3.
- 6e6c595 (#339): "whoever owns it" covers an app folder Administrators own, which was set right
    before as the user's was. The decision names "a loosened app folder the user owns".

### Needs a run

Nothing of this batch has run on Windows. The Windows VM:

    sh scripts/test-windows-vm.sh --tests

What to look at, all in `tests/test_windows.py`:

- `test_portable_zip_for_everyone`, in its order: (1) **#367**, the grants of both folders against
    `_granted()`. This is the line that says whether `icacls /grant:r` keeps both of Users' grants
    on the Everyone folder (`windows.py:782-783`). If Users' "read and run" is missing there, the
    fix to `protect()` is #367's: I changed nothing in `protect()`, having no way to see which
    form icacls keeps. (2) **#339**, the loosened folder: the update refused, the folder as loose
    as it was. (3) **#338**, a junction where the app's folder goes, to a folder with a file in it:
    refused, that folder's permissions as they were.
- The new tests that run on any system make real junctions on Windows (`_link`:
    `_winapi.CreateJunction`) and use Windows' own `lstat` and `realpath`, with only `read_acl` and
    `protect` stood in for. `link_problem()` rests on two things I couldn't run:
    `os.lstat(path).st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT` for a junction, and
    `os.path.realpath()` giving back the path asked for (case aside) for a plain folder under the
    test's temp folder.

### Guard

Nothing: it names only the files of `docs/relay-u10/`.

### Doubts

1. **`realpath` can refuse a folder that is nobody's link** (Needs your eye, the second line). The
    compare ignores case and nothing else. If short names should pass, `GetLongPathNameW` on the
    path before the compare is the way; I left it out as more unrun Windows code.
2. **The check is made at a moment**: nothing holds the folders open between the check and the
    placing (the finding's alternative). Inside a protected Everyone folder another account can
    neither remove nor rename the user's folder, and the app's folder is made by the call that
    checks it, so I see no window there; the folders above are #340's.
3. **For batch 3 (#343, #340).** The Everyone folder's rows of #373's table
    (`test_which_folder_for_everyone_…`, the first 11) and the stand-in's owner (`_as_made`,
    `_as_protected`: the user) are today's rule and change with #343. `_granted(True, …)` is item 1 as
    it reads now. If the elevated step sets the Everyone folder's permissions itself, #367's
    question about icacls goes away for that folder, and the VM's assertion then tests that step.
    `secure_folder` still makes the Everyone folder with `os.makedirs`, missing parents included.
    `link_problem` already refuses a link anywhere above either folder; #340's rule for the folders
    above is about their owner and permissions.
4. `_was_there()` (`install.py:1580`, `:1600`) reads whether the app's folder exists before the
    Everyone folder is checked, which takes a PowerShell call. A folder another account makes in
    between is refused by `os.mkdir`, and `_undo_portable` then counts it as the install's own and
    tries to remove it. I found no harm: it removes only what the user may delete, follows no link,
    and errors are ignored. Not changed.
5. An app's folder that a record names and that is a file now reaches `read_acl` as it is. Before,
    `os.makedirs` raised there. Either way the install fails; the message differs.
6. `_secure_target(portable, target, prev)` takes the stored record; "a record names it" is
    `prev.get("current")`, the same test that picks `prev["target"]` as the folder two lines above
    each call.
7. As in batch 1: no test was added that is skipped off Windows, so the skip lists need no line;
    and the mutation baseline of `windows.py` and `install.py` is stale by these changes.
8. The scratch folder `u10-batch-2` is removed. Nothing is left running.

### The coordinator, after batch 2

Checked at `e7e88d0`: the transcript ran on Fable 5.2 throughout; the guard names only the relay folders; `tests/test_windows.py` and the four document checks pass (145 passed, 7 skipped). U06's newer commits merged in (`4962705`; the schedule's conflict settled by keeping both sides: U10's #784 and U06's placements). Pushed; CI runs tier 1.
Doubts 1 and 2 wait for the Windows VM run at the unit's end; if Users' read and run is missing from the Everyone folder there, the fix is #367's, in this unit. Doubts 3 and 4 (a `subst` or mapped drive or an 8.3 name refused; #339's advice to uninstall and install again) go under Needs your eye. Doubt 5 (a leftover app folder blocks the next Everyone install of that app) is kept as it is and taken to the owner's walk thru when the pull requests are ready. Doubt 7 is for batch 3: #373's Everyone-folder rows and the stand-in's owner change with #343, and `secure_folder` making missing parents with `os.makedirs` is #340's and #768's ground. Doubts 8 and 9 stand as written.

## Batch 3

Fable 5.2, 2026-12-22. Nothing was taken over: the worktree was clean at a037e5b.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `tests/test_windows.py`,
`docs/requirements/R15-windows.md`, and this file.

**Counts:** fixed 4, no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

After the last commit: `tests/test_windows.py` 153 passed, 7 skipped (the 7 that need Windows, as
before); the four document tests 26 passed; the guard names only `docs/relay-u10/`.

### The findings

"Before" is the commit before the fix, exported with `git archive` to this batch's scratch folder,
with the new `tests/test_windows.py` and R15's new words copied over it, and that file run there.

| Finding | Outcome | Commit | Tests | Failing before |
|---|---|---|---|---|
| #343 | fixed | 066615c | `test_every_account_installs_for_everyone_into_a_folder_that_administrators_own`, `test_an_everyone_folder_that_isnt_made_administrators_stops_the_install_before_anything_is_placed` (4), `test_the_everyone_folder_is_made_and_set_right_by_a_script_with_administrator_rights` (with a Windows half), new lines in `test_folder_permissions`, and the Everyone folder's rows of #373's table, which changed | on a037e5b: 20 failed, 104 passed. The install ones fail on what happened: the folder was read and set by AppKata where the script is expected, and a declined or failed step "DID NOT RAISE"; `acl_problem` returned "" for a folder the user owns |
| #340 | fixed | c0a46b2 | `test_which_folder_above_the_everyone_folder_is_relied_on_and_which_is_refused` (18 rows), `test_an_everyone_folder_under_a_folder_another_account_can_replace_is_refused_before_anything_is_made` (4), `test_the_folders_above_that_arent_there_are_made_by_the_script_and_one_that_cant_be_read_is_refused`; on Windows, two cases in `test_portable_zip_for_everyone` | on 066615c: 23 failed, 124 passed. The 4 through the install "DID NOT RAISE InstallError"; no folder above was read; the 18 rows fail for want of the function |
| #768 | fixed | 0a8be07 | `test_the_administrators_side_opens_nothing_by_the_downloads_path_and_copies_no_more_than_was_checked` (it replaces `…opens_the_download_once_follows_no_link…`; with a Windows half), and the installers' road, whose stand-in for the script now takes over open files and is told no path: 17 more tests run on it | on c0a46b2: 19 failed, 128 passed, each on "the script is told a path of the user's" (`'src' not in {'src': '…/downloads/demo-tool/setup.msi', …}`) |
| #784 | fixed | 6b074d4 | `test_an_edited_record_has_nothing_deleted_with_administrator_rights_outside_the_all_users_start_menu` (5), `test_the_all_users_start_menu_is_where_windows_says_it_is`, `test_the_elevated_step_adds_and_deletes_only_a_shortcut_named_by_the_few_characters` (5; it replaces `…takes_a_path_of_any_name_as_a_value…`), and the everyone road's stand-in, which is told a name | on 0a8be07: 31 failed, 122 passed: 30 on "the script is told a path, and makes or deletes what is there", 1 for want of `all_users_programs`. And with the stand-in following the script as it was (a scratch copy only): the new test's file was deleted in 4 of its 5 cases, and the fifth followed `ProgramData` |

What each one is now:

- **#343.** `secure_folder(root=True)` never makes or sets the Everyone folder itself. A missing
    one, the user's own, or Administrators' loosened goes to `make_everyone_folder`
    (`windows.py:959`): a third script for Windows' own PowerShell (`_EVERYONE_FOLDER`, `:917`), run
    as the other two are. It sets one security descriptor (`EVERYONE_SDDL`, `:915`: Administrators as
    owner, item 1's grants) as it makes the folder, or on one that is there, is no link and is the
    user's or Administrators'. `acl_problem(root=True)` passes only Administrators', SYSTEM's or
    TrustedInstaller's, the same for every account. `protect()` lost its Everyone-folder half and
    its `root` argument. A declined prompt is `windows.Declined`, which `_secure_target` turns into
    `install.Cancelled`.
- **#340.** `above_refusal(path)` (`:1025`), asked by `secure_folder` of the Everyone folder after the
    links and before anything is read, made or asked of Windows: each folder above that is there,
    the nearest first, by `above_problem` (`:997`). The rule: it belongs to the user, Administrators,
    SYSTEM or TrustedInstaller, and no one else has, on the folder itself, "delete subfolders and
    files" (0x40), DELETE, WRITE_DAC, WRITE_OWNER or GENERIC_ALL. Inherit-only grants and Deny rules
    aren't counted; making files and folders in it is allowed.
- **#768.** The finding's remedy. `run_elevated` opens the download as the user, checks it from that
    open file and holds it open; for an `.msi` it also makes the log's file (`open(…, "xb")`). The
    script gets AppKata's process id and the two handles' numbers and takes each over
    (`OpenProcess(0x40)`, `DuplicateHandle`), then holds it to a file on a disk, the length and the
    SHA-256 as before, read from its start. `$src` and `$logto` are gone: its values are a file name,
    a SHA-256, arguments and numbers. New 3 of batch 1 (the log's copy) is covered by the same.
- **#784.** The finding's remedy. `all_users_script(name, …)` is told the `.lnk`'s name; the script
    refuses one with any character Windows allows in no file name, and asks
    `[Environment]::GetFolderPath('CommonPrograms')`. `all_users_programs()` (`:57`) asks Windows the
    same from Python (SHGetFolderPathW), and `start_menu("everyone")` is that. `remove_shortcut`
    with `elevate` asks Windows only for a `.lnk` directly in that folder under a name
    `shortcut_name()` gives (`all_users_name`, `:715`); anything else is left and logged.

### New

1. **Not fixed; it came with #343's fix, and the choice is the owner's.** `src/appkata_core/windows.py:917-945`
    (`_EVERYONE_FOLDER`) and `:1086` (`secure_folder`): the script sets the owner and the permissions of
    whatever folder the **Install apps for everyone in** setting names, when that folder is there
    and is the user's or Administrators'. The setting is in AppKata's own data, which any program of
    the user's can write, as #784's record is. Case: the setting is changed to a folder some
    installer made (many under `C:\Program Files` are Administrators'); the next install for
    everyone has the UAC prompt the user expects, and the script replaces that folder's permissions
    with item 1's: Users may now make folders in it, and own what they make there. A folder that
    isn't there is only made (wherever the setting says).
    The question: does the script ever change a folder that is already there?
    - A. No: it only makes the folder. One that is there and isn't right (the user's own, or
        loosened) is refused, as an app folder is (#338, #339); the user removes it or picks
        another. R15.4.3 loses "is set right", and the decision's "or repaired".
    - B. As it is now (the decision's words): the user's and Administrators' are set right.
    I would recommend A.
2. **Not fixed.** `src/appkata_core/windows.py:746` (`remove_shortcut`) and `:715`: what is left of
    #784. A record edited to name another app's shortcut that is directly in the all-users Start
    menu (`…\Programs\Firefox.lnk`, with `"elevated": true`) still has Uninstall delete it with
    administrator rights: the name is one AppKata could give, and the script can't tell whose the
    shortcut is. Bounded to `.lnk` files in that one folder. A remedy would need the shortcut to
    say it is AppKata's (its target under the Everyone folder, or a mark in it), read by the
    script before it deletes.

### Needs your eye

- 066615c (#343): **a new UAC prompt.** The first install for everyone on a computer asks for
    administrator rights for the folder, naming Windows PowerShell, before anything is placed, also
    with no Start-menu shortcut. With a shortcut that install has **two prompts** (the folder's, then
    the shortcut's: the shortcut's target is known only once the app is placed). R15.2 names the
    third script, R15.4.2's table says "UAC when `C:\Programs` is made or set right", and R15.4.3's
    opening, items 1 and 2 and the last bullet of item 3 are rewritten.
- 066615c (#343): declining that prompt cancels the install. A script that couldn't: "couldn't make
    or set right `<folder>`, the folder for everyone's apps, with administrator rights". Two new
    reasons after "isn't safe for apps for everyone:": "it belongs to your account and not to
    Administrators" and "your account can change it".
- 066615c (#343): a folder the user made by hand and set as the Everyone folder becomes
    Administrators' at the first install: the user can no longer rename or delete it without
    administrator rights. (See New 1.)
- 066615c (#343): "Folders above it that aren't there are made too, for Administrators and SYSTEM to
    change and Users to read and run" (R15.4.3 item 1) is mine: the decision says nothing of them.
    Before, AppKata made them with whatever they inherited.
- c0a46b2 (#340): R15.4.3 item 3 has a new bullet, and its first line says "both folders and every
    folder above them". New errors: "`<Everyone folder>` isn't safe for apps for everyone: the
    folder `<above>` above it can be renamed or replaced by another account (`<SID>`)", "… belongs
    to another account", "… can't be checked (`<why>`)". **Which rights count is mine**; the record
    says it needs the VM to get right.
- c0a46b2 (#340): a folder above that the installing user owns passes for that user, and is
    "another account's" to every other. So an Everyone folder under one user's own folder (the
    Windows VM's tests put it in the temp folder) works for that account alone.
- 0a8be07 (#768): R15.7.5's steps 1 to 3 are reworded, and no longer point at #768. Two things
    change for the user: a link at the download's own name is now followed, by AppKata as the user,
    and the install goes on when it leads to the bytes that were checked (it failed with R4.4's
    message); and with something already at the log's name, msiexec is asked for no log at all.
- 6b074d4 (#784): R15.5 gains three sentences ("The script is told that file name and no folder
    …"). Uninstalling an app whose record names a shortcut that isn't AppKata's in the all-users
    Start menu leaves that file, says nothing to the user, and logs "not removing … with
    administrator rights".

### Needs a run

Nothing of this batch has run on Windows: three scripts changed or new, and two calls through
ctypes. The Windows VM:

    sh scripts/test-windows-vm.sh --tests

**On the VM the tests now write outside their temp folder**, each cleaned up in a `finally`: the real
all-users Start menu (`Tool.lnk`, `x_mkdir _PUBLIC__appkata_marker__CMDCMDLINE_.lnk`,
`AppKata test <pid>.lnk`), since the script is told no folder; and a folder `AppKata test <pid>` at
the system drive's root (#340's proof). What to look at, all in `tests/test_windows.py`:

- `test_the_everyone_folder_is_made_and_set_right_by_a_script_with_administrator_rights`, its
    Windows half: `_EVERYONE_FOLDER` whole. The folder and a missing folder above it made, each
    with its owner and grants read back; a plain folder and a loosened one set right; a junction
    and a file left alone.
- `test_portable_zip_for_everyone`: the Everyone folder is Administrators' with item 1's grants
    (this was #367's open question about icacls: the script now sets them, and `protect()` no longer
    touches that folder); **#340**: `above_refusal` against real folders (the test's temp folder up
    to `C:\`), an Everyone folder under a folder granting Authenticated Users Modify refused, and
    one directly under the system drive's root installed and removed.
- `test_the_administrators_side_opens_nothing_by_the_downloads_path_and_copies_no_more_than_was_checked`,
    its Windows half: the downloads folder as a junction; a link at the download's name; a longer
    and a shorter file; a pipe's handle (CHANGED); a number that is no handle and a process id
    that is no process (NOT_STARTED); a file handed over after being read to its end.
- `test_the_administrators_side_starts_only_the_file_that_was_checked_from_a_folder_of_its_own` and
    `test_an_msi_for_everyone_logs_in_the_administrators_folder_and_its_log_is_handed_back`, their
    Windows halves, unchanged: they now run the handed-over files.
- `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file`,
    its Windows half: the shortcut in Windows' own all-users Start menu, and four names with a
    path in them refused by the script (exit code 1, nothing made or deleted).
- `test_the_all_users_start_menu_is_where_windows_says_it_is`: `all_users_programs()` against the
    registry's "Common Programs".

What the VM can't show: a second account (the stand-in carries it); a standard user whose prompt
an administrator answers, which is the one case that needs `EnterDebugMode` in #768's script; a
declined prompt (#59).

### Guard

Nothing: it names only the files of `docs/relay-u10/`.

### Doubts

1. **The PowerShell is unrun**, and this batch changed the one script that had run (`_ELEVATED`,
    proven in U04). What I would check first on the VM:
    - `_ELEVATED` (`windows.py:364`): `DefinePInvokeMethod` for `DuplicateHandle` with
        `[IntPtr].MakeByRefType()` and the call with `[ref]$got`; `$file::new(…)` on a type held in a
        variable; a function (`Taken`) defined inside the `try`; `[IntPtr]$h` from a `[long]`;
        `[IO.FileStream]::new($from, Read)` over a duplicated handle whose position is at the
        file's end, then `Seek(0)`.
    - `_EVERYONE_FOLDER` (`:917`): `SetSecurityDescriptorSddlForm(sddl, 'Access, Owner, Group')`
        with hex rights in the SDDL (`0x1200a9`, `0x4`); `DirectoryInfo.SetAccessControl` setting the
        owner to Administrators; `[Collections.Generic.Stack[string]]`.
    - `_ALL_USERS` (`:678`): `GetFolderPath('CommonPrograms')`, `IndexOfAny(GetInvalidFileNameChars())`.
    - `all_users_programs()` (`:57`): `SHGetFolderPathW` through ctypes, a 260-character buffer.
2. **New 1**: I built what the decision says and would not have chosen it.
3. **#340's rule lets the installing user own a folder above**, as the finding's remedy does ("the
    owner and no-write-for-others rule"). Stricter, and the same for every account as #343's is,
    would be Administrators, SYSTEM and TrustedInstaller alone; then an Everyone folder under the
    user's profile is refused, the VM's temp folder with it.
4. **Each folder above costs one PowerShell start** (`read_acl`) at every install for everyone: one
    for `C:\Programs`, about eight under the VM's temp folder. One call could read them all.
5. **For batch 4.** `R4-installing-updating-and-uninstalling.md:72` says of both folders "Neither
    needs administrator rights", which #343 made untrue for Everyone: it is #225's sentence.
    `windows.Declined` now exists and `_secure_target` maps it to `Cancelled`; #347's shortcut still
    raises `OSError(1223, "cancelled")`, and `remove_shortcut` still drops the script's exit code.
    `make_shortcut(elevate=True)` and `remove_shortcut(elevate=True)` take a path and hand over
    `all_users_name(lnk)`; #320's two apps sharing a shortcut meet there.
6. **`run_elevated` holds the download open** while the installer runs, without sharing delete: no
    other program can remove or rename it meanwhile, and `_drop` runs after. Its handle is
    duplicated into the elevated process with the access AppKata's own has (read).
7. **The script's name check is not `shortcut_name()`'s** (letters, digits and a few): it refuses
    what is no file name. AppKata's own check is the stricter one, made before Windows is asked.
8. **`checked_length` takes an open file now**, and `elevated_script`'s and `all_users_script`'s
    arguments changed; nothing outside `windows.py` and the tests called them.
9. **How #768's and #784's tests fail before**: by the stand-ins' own assertion that the script is
    told no path, since a stand-in can't follow a path it isn't given. For #784 the scratch run
    above is the behaviour itself.
10. Three tests were renamed (`…given_the_grants…` to `test_an_apps_folder_…`, and the two named in
    the table); no skip list named them. No test was added that is skipped off Windows.
11. As before: the mutation baseline of `windows.py` and `install.py` is stale by these changes.
12. The scratch folder `u10-batch-3` is removed. Nothing is left running.

### The coordinator, after batch 3

Checked at `519070c`: the transcript ran on Fable 5.2 throughout; the guard names only the relay folders; `tests/test_windows.py` and the four document checks pass (179 passed, 7 skipped). U06's checked commits merged in (`633e268`; the schedule taken from U06's branch, which now holds every placement). Pushed; CI runs tier 1.
New 1 is the owner's choice: filed as #793 with `refine`, kept out of this unit's commits (the branch keeps #343's decision as built) and taken to the owner's walk thru when the pull requests are ready. New 2 is #784's own remainder, so batch 4 takes it as #784's follow-up: before it deletes, the elevated script checks that the shortcut is AppKata's (its target is under the Everyone folder), and refuses one that isn't; a test with another app's shortcut named in a record. Doubts 1, 2 and 4 wait for the Windows VM run at the unit's end, which runs the VM tests' real all-users Start menu and the folder at the drive's root. Doubt 3 (#343's extra UAC prompts) and doubt 4's rule for the folders above go under Needs your eye. Doubt 6's three points are batch 4's.

## Batch 4

Fable 5.2, 2026-12-22. Nothing was taken over: the worktree was clean at 3d66a63. #793's question
was left alone: the branch keeps #343's decision as built.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `tests/test_windows.py`,
`docs/requirements/R15-windows.md`, `docs/requirements/R4-installing-updating-and-uninstalling.md`, and
this file.

**Counts:** fixed 4 (#347, #320, #225 and #784's follow-up), no defect 0, remedy changed 0, set aside
0, still left 0, new 3.

After the last commit: `tests/test_windows.py` 162 passed, 7 skipped (the 7 that need Windows, as
before); the four document tests 26 passed (`tests/test_docs_facts.py` too, 7); the guard names only
`docs/relay-u10/`.

### The findings

"Before" is the commit before the fix, exported with `git archive` to this batch's scratch folder,
with the new `tests/test_windows.py` and the requirements' new words copied over it, and that file
run there.

| Finding | Outcome | Commit | Tests | Failing before |
|---|---|---|---|---|
| #347 | fixed | 99ac6f2 | `test_the_all_users_shortcuts_prompt_declined_cancels_and_its_step_failing_is_an_error_with_the_app_as_it_was` (declined, failed), `test_remove_shortcut_hands_back_the_answer_of_the_step_with_administrator_rights`, `test_a_start_menu_shortcut_whose_program_is_gone_is_no_install` (with a Windows half), and two tests that held the fault: `…leaves_nothing_in_the_temporary_folder[declined]`, `…fails_or_is_cancelled_removes_the_folder_it_made[the UAC prompt is declined]` | on 3d66a63: 6 failed, 151 passed. Declined at a first install: `InstallError("couldn't add the Start-menu shortcut: [Errno 1223] cancelled")` where Cancelled is expected; the failed case reaches the uninstall, which "DID NOT RAISE"; `remove_shortcut` returned None. The inventory test fails for want of `shortcut_targets`; with those lines taken out (a scratch copy only) it fails on the behaviour: `'appkatatestdead' not in found` |
| #320 | fixed | 16b58e3 | `test_two_apps_of_one_name_have_a_shortcut_each_and_one_that_isnt_the_apps_own_is_neither_replaced_nor_removed` (me, everyone); on Windows, new lines at the end of `test_portable_zip_for_me` | on 99ac6f2: 2 failed, 157 passed: both records name the one `Notes.lnk` |
| #225 | fixed | 9409462 | `test_r4_says_when_a_portable_app_takes_administrator_rights_as_r15_does_and_as_the_road_asks_for_them` | on 16b58e3: 1 failed (R4.3.1 has no such sentence), 159 passed |
| #784's follow-up | fixed | d0d2bf3, and fbf4d66 (the refusal's wording, two comments) | `test_another_programs_shortcut_in_the_all_users_start_menu_is_neither_deleted_nor_replaced_with_administrator_rights` (2), the Windows half of `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file`, and the everyone road's stand-in, which follows the script | on 9409462: 32 failed, 130 passed, on the script's new value (`in`) and answer (`NOT_OURS`). The behaviour itself, in a scratch test on 9409462's own test file and stand-in: with the record's shortcut path and app folder both edited, `Firefox.lnk` was deleted by the step; with the path alone it was not (#320's check, a commit earlier) |

What each one is now:

- **#347.** The finding's remedy, all three parts. `make_shortcut` raises `windows.Declined` for 1223,
    and `_activate_windows` turns it into `Cancelled`; `_undo_portable` takes back what was placed, as
    for any install that stops. `remove_shortcut` returns the step's exit code (0 when nothing is left
    to remove), and `install._remove_shortcut` (`install.py:1267`) reads it: 1223 is `Cancelled`,
    another code an `InstallError`. The shortcut goes before anything else of the app, at uninstall,
    at a move to Just me and where an install drops a shortcut. `windows.inventory()` reads which
    program each shortcut starts (`shortcut_targets`, `windows.py:835`: one PowerShell, as the user,
    for both menus) and leaves out one whose program is not on the disk.
- **#320.** The finding's remedy. A shortcut is an app's own when it starts a program in that app's
    folder (`windows.shortcut_is_for`, `:850`). `install._shortcut_path` (`install.py:1240`) picks
    `<Name>.lnk`, or `<Name> (<id>).lnk` when the first is there and isn't the app's own; the place the
    record names comes first. `remove_shortcut` is told the app's folder and leaves, with a line in
    the log, a shortcut that starts no program in it.
- **#225.** R4.3.1's text alone, made to agree with R15.4.2 as it is on this branch: the record's
    note still has "the two folders need no administrator rights", which #343 made untrue for
    Everyone, so the sentence names the folder's prompt and the shortcut's.
- **#784's follow-up.** As the coordinator's note says, with one thing added. The script
    (`_ALL_USERS`, `windows.py:691`) is told the app's folder, and deletes a shortcut already at the
    name, to make it again or for good, only when that one starts a program in the folder. The
    folder it is told comes from the same record as the name, so it also holds the folder to what
    it reads itself: the folder above it is one for everyone's apps (Administrators', SYSTEM's or
    TrustedInstaller's, permissions of its own, and an Allow for Users of "create folders" on that
    folder alone, which is item 1's grant). Else it exits with `NOT_OURS` and changes nothing.

### New

1. **Not fixed.** `src/appkata_core/install.py:1215` (`_activate_windows`) and `:1637` (`install`): an
    update makes the all-users shortcut again, with a UAC prompt, whenever the program's path
    changes: the archive's inner folder carries the version (`tool-1.0/tool.exe`, then
    `tool-2.0/tool.exe`: the path through `current` changes with it), the stable name is off, or
    the app updates itself, whose fresh record carries no `shortcuts` (`:1637`), so the shortcut is
    made at every update AppKata runs. R15.4.2 says "UAC at install and uninstall only", and R15.5
    "It is made at install and doesn't change on updates". A scratch run: three installs of one app
    for everyone, three prompts, in each of the three cases (the third cause by reading). Since
    #347 a decline there cancels the update; before, it failed it.
2. **Not fixed; read only.** `src/appkata_core/windows.py:1033` (`_EVERYONE_FOLDER`): the script opens,
    with administrator rights, the folder the **Install apps for everyone in** setting names
    (`[IO.DirectoryInfo]::new($folder)`, `.Exists`, the folders above it). The setting is in
    AppKata's own data, as #793's is. Case: it is changed to `\\server\share\Programs`; AppKata's own
    checks read that path as the user, and the script then reads it as the account that answered
    the UAC prompt, which is #768's harm when that account is another one. A remedy: the script
    holds the path to a local, fixed drive before it opens anything.
3. **Not fixed; read only.** `src/appkata_core/windows.py:1383` (`inventory`): the Store's apps are
    asked for with a 60 second limit, and `subprocess.TimeoutExpired` is neither of the two
    errors caught there (`OSError`, `ValueError`), so a slow `Get-AppxPackage` ends the whole scan
    with that error. Not traced to what its callers do with it. (The new read of the shortcuts,
    a few lines above, catches it.)

### Needs your eye

- 99ac6f2 (#347): declining the all-users shortcut's prompt now says "<app>: cancelled." where an
    install said "couldn't add the Start-menu shortcut: [Errno 1223] cancelled", and at uninstall
    **the app stays installed**, where it was uninstalled with its shortcut left behind. A step
    that failed stops the uninstall too: "couldn't remove the Start-menu shortcut `<path>` with
    administrator rights". R15.5 gains two sentences ("Declining the prompt at install cancels the
    install …").
- 99ac6f2 (#347): R15.12 gains "A shortcut whose program is no longer on the disk isn't counted."
    A shortcut that names no file, or a program on a server, counts as before. Each scan for
    foreign installs on Windows starts one more PowerShell.
- 16b58e3 (#320): R15.5 has a new bullet. The second app of a name is `Notes (notes-2)` in the
    user's Start menu and **`Notes _notes-2_` in the all-users one**, by #337's rule for that menu
    (the remedy's form, passed through it; `Notes - notes-2` would be one line). "It keeps that
    name, also once the other shortcut is gone" is mine. A user's own shortcut under the app's name
    is left, and so is one put in the place of the app's: an uninstall leaves it, says nothing and
    logs "not removing …". With both names taken: "couldn't add the Start-menu shortcut: `<a>` and
    `<b>` are there and aren't this app's; not replacing them".
- 9409462 (#225): R4.3.1: "An app for Just me needs no administrator rights. For Everyone, Windows
    asks for them (a UAC prompt, R15.2) when `C:\Programs` is made, at the first install for
    everyone on a computer, or has to be set right (R15.4.3), and for the app's shortcut in the
    all-users Start menu, when it is added and when it is deleted (R15.4.2, R15.5)." and "On Linux
    no elevation is needed." The remedy's "(and installers)" is left out: they are no portable
    install (R4.3.3, R15.7).
- d0d2bf3 (#784's follow-up): R15.5 gains four sentences ("A shortcut that is already at the name is
    another program's unless it is the app's own …"). **What makes a folder one for everyone's apps
    to the script is mine**: its owner, permissions of its own, and the grant that lets Users make
    folders in it. An app for everyone in a folder an administrator set up another way keeps its
    all-users shortcut at uninstall, with a line in the log and nothing said to the user.

### Needs a run

Nothing of this batch has run on Windows: one script changed (`_ALL_USERS`) and one new, run as the
user (`_TARGETS`). The Windows VM:

    sh scripts/test-windows-vm.sh --tests

What to look at, all in `tests/test_windows.py`:

- `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file`,
    its Windows half, rewritten: a real folder for everyone's apps (`make_everyone_folder`) with an
    app's folder and program in it; the app's shortcut made twice over (the second replaces the
    first, which is the script's check passing); another program's shortcut (to Windows' own
    `PING.EXE`) and one to a program in a plain folder, each refused with `NOT_OURS` for every folder
    the script is told (the app's, the Everyone folder, System32, `C:\Windows`, the drive's root,
    none), to delete and to replace. It makes three shortcuts in the real all-users Start menu
    (`AppKata test <pid>`, `… other`, `… third`), removed in a `finally`.
- `test_portable_zip_for_everyone`: every uninstall in it now passes the script's check (the
    shortcut starts a program in the app's folder, in the Everyone folder the other script made),
    also under the folder at the drive's root.
- `test_portable_zip_for_me`: its new last part (#320), two apps named Notes with real shortcuts,
    and the user's own shortcut at the name; and every uninstall before it, which now reads the
    shortcut first (`shortcut_is_for`).
- `test_a_start_menu_shortcut_whose_program_is_gone_is_no_install`, its Windows half: real
    shortcuts in the test's own Start menus, read by `_TARGETS`, and `inventory()` before and after
    their programs are deleted.

What the VM can't show: a declined prompt (#59), so #347's two cancels rest on the stand-in.

### Guard

Nothing: it names only the files of `docs/relay-u10/`.

### Doubts

1. **The PowerShell is unrun.** What I would check first on the VM:
    - `_ALL_USERS` (`windows.py:691`): `$shell.CreateShortcut($dest).TargetPath` read from a shortcut
        that is there; `[IO.DirectoryInfo]::new(…).Parent`; `GetAccessControl('Access, Owner')` and
        `GetAccessRules($true, $false, [SecurityIdentifier])`, with `[int]` of `AccessControlType`,
        `InheritanceFlags` and `FileSystemRights`; `-notcontains` over the three owners.
    - `_TARGETS` (`:826`): `$env:AK_WHERE.Split('|')`, `Get-ChildItem -LiteralPath … -Recurse -Force
        -File -Filter *.lnk`, and a hashtable through `ConvertTo-Json -Compress` to base64.
2. **How a path is written.** Both checks compare the program a shortcut starts with the app's
    folder as text. If Windows hands a shortcut's program back in another form than AppKata wrote
    (a short name made long), `shortcut_is_for` falls back to `os.path.realpath` of both, and the
    script passes both through `[IO.Path]::GetFullPath`, which I believe makes short names long
    and have not run. A false "not the app's" leaves the shortcut and logs it; the tests on the
    VM run under the temp folder, where a short name is likeliest.
3. **What AppKata can't read it doesn't remove.** When PowerShell can't be asked, `shortcut_is_for`
    is false: an uninstall then leaves the shortcut, with a log line, and `inventory()` counts every
    shortcut as it did before. For Just me that can show the uninstalled app as installed outside
    AppKata until the user deletes the shortcut.
4. **An uninstall can now be stopped by the step failing** (exit code 1), each time it is tried,
    where it went on before: the remedy's "an error when it is another failure". The script now
    makes its `WScript.Shell` object to delete too, to read the shortcut.
5. **The follow-up's any-system test proves the stand-in**, which follows the script (`for_everyone`
    in the `folders` road reads the stand-in's owner and permissions). The script's own proof is
    the VM's. Its text is held by an ordered list of its steps.
6. **An Everyone folder that is a drive's root** (the setting as `D:\`) is no folder for everyone's
    apps to the shortcut's script, which wants a folder above it: such an app's all-users shortcut
    would be left at uninstall. I took a drive's root out so that no program on the drive counts
    as an app's.
7. **Cost.** On Windows an install that finds a shortcut at the name, and every uninstall of an app
    with one, starts one PowerShell to read it; a foreign scan one more.
8. `make_shortcut`, `remove_shortcut` and `all_users_script` take the app's folder (`folder=`), and
    `remove_shortcut` returns a number. Nothing outside `windows.py`, `install.py` and the tests
    called them. `install._remove_shortcut` also turns an `OSError` from deleting the user's own
    shortcut into an `InstallError` (said in #347's commit).
9. **fbf4d66 is a second commit for the follow-up**: the refusal's wording and two comments.
10. `tests/test_windows.py`'s stand-ins changed for every test on the two roads: shortcuts are read
    (`_programs_read`), and the everyone road's step refuses a shortcut that isn't the app's.
11. No test was added or renamed that is skipped off Windows (the Windows parts are inside tests
    that run everywhere, or lines in `test_portable_zip_for_me`), so the skip lists need no line.
    As before, the mutation baseline of `windows.py` and `install.py` is stale by these changes.
12. The scratch folder `u10-batch-4` is removed. Nothing is left running.

### The coordinator, after batch 4

Checked at `1bb8fd2`: the transcript ran on Fable 5.2 throughout; the guard names only the relay folders; `tests/test_windows.py` and the four document checks pass (188 passed, 7 skipped). U06's pushed head merged in. Pushed; CI runs tier 1.
The three new faults are filed as #799, #800 and #801 and make batch 5: they are in this unit's own files and on its subject. Take #800 first (it holds the path before #799's work touches the same script). #800 is independent of #793's open question (whether an existing folder is ever set right): hold the path to a local fixed drive either way, and leave #793 as built. Doubt 3 (the folder above an app's folder must be one for everyone's apps) stands and goes under Needs your eye with doubts 5 and 7 (uninstall now stops on the step's failure; the second app's all-users name `Notes _notes-2_`; R4.3.1's prompts). Doubts 1, 2, 4 and 6 wait for the Windows VM run at the unit's end.

## Batch 5

Fable 5.2, 2026-12-22. Nothing was taken over: the worktree was clean at 41ef6a7. #793's question
was left alone: the script still sets right a folder that is there, as #343's decision has it.

**Files touched:** `src/appkata_core/windows.py`, `src/appkata_core/install.py`, `tests/test_windows.py`,
`docs/requirements/R15-windows.md`, `docs/requirements/R4-installing-updating-and-uninstalling.md`, and
this file.

**Counts:** fixed 3 (#800, #799, #801), no defect 0, remedy changed 0, set aside 0, still left 0,
new 5 (three of them fixed in their finding's commit).

After the last commit: `tests/test_windows.py` 199 passed, 7 skipped (the 7 that need Windows, as
before); the four document tests 26 passed (`tests/test_docs_facts.py` too, 7, after #799's change to
R4); the guard names only `docs/relay-u10/`. Every commit is signed.

### The findings

The three had no record in the schedule: their files and proof are the issues'. "Before" is the
commit before the fix, exported with `git archive` to this batch's scratch folder, with the new
`tests/test_windows.py` and the requirements' new words copied over it, and that file run there.

| Finding | Outcome | Commit | Tests | Failing before |
|---|---|---|---|---|
| #800 | fixed | 29b6d2f, and 50e3d87 (R15.4.3's sentence made exact, and a docstring; no code) | `test_a_folder_for_everyone_is_on_a_disk_fixed_in_this_computer_by_its_drives_letter` (21 rows), `test_an_everyone_folder_on_no_fixed_disk_is_refused_before_anything_of_it_is_read_made_or_asked_of_windows` (6), `test_each_script_with_administrator_rights_holds_every_path_it_is_told_to_a_fixed_disk_before_it_does_anything_with_one` (with a Windows half), and steps added to two tests of the scripts' text | on 41ef6a7: 31 failed, 159 passed. The 21 rows for want of `drive_problem`; the class test and the 3 of the two changed tests on the scripts' text (no hold in either); the 6 through the install on what happened: the script was asked, where a refusal before it is expected. With the stand-in following the script as it was (a scratch copy only), those 6 are "DID NOT RAISE InstallError": the app was installed on the drive |
| #799 | fixed | 80545ce, and 5714e60 (tests only) | `test_an_update_leaves_the_all_users_shortcut_as_it_is_and_asks_for_no_administrator_rights` (the 3 causes), `test_an_app_that_updates_itself_has_its_command_link_and_its_shortcut_removed_when_its_update_turns_them_off`; on Windows, new lines in `test_portable_zip_for_everyone` and one in `test_portable_zip_for_me`; and five tests that named the shortcut's path changed with it | on 29b6d2f: 13 failed, 180 passed, each on the shortcut's path (`…/1.0/tool-1.0/tool.exe` where `…/run/tool.exe` is expected). The behaviour itself, in a scratch test on 29b6d2f: three installs of one app for everyone asked for `[folder, shortcut], [shortcut], [shortcut]` in each of the three cases, and `[folder, shortcut], [], []` with the fix. 5714e60's test on 29b6d2f: 1 failed (the command link is still there) |
| #801 | fixed | a6550e7 | `test_a_scan_for_foreign_installs_goes_on_without_the_stores_apps_when_windows_doesnt_list_them` (5 rows) | on 5714e60: 5 failed, 194 passed. The finding's row raises `subprocess.TimeoutExpired` out of `inventory()`; "no list of packages" raises `AttributeError`; the other three fail on the App log's line, which wasn't written |

What each one is now:

- **#800.** The finding's remedy. `windows.drive_problem(path)` (`windows.py:1054`) is the first
    thing `secure_folder` asks (`:1251`), of the Everyone folder and of the app's folder: the path
    starts at a drive's letter (`drive_root`, from the text alone: nothing is opened), and Windows
    says that drive is a fixed disk (`drive_type`: GetDriveTypeW through ctypes). Every path that
    starts with two separators is refused whole, `\\?\C:\…` and `\\.\…` with `\\server\share` and
    `\\?\UNC\…`, and so is a path that isn't whole. The scripts hold a path themselves by one
    function, `Fixed` (`_FIXED`, `:1032`: the same text test, then `[IO.DriveInfo]`'s DriveType): the
    Everyone folder's before it opens anything (`:1089`), exit code 1.
- **#799.** The finding's remedy, by its second way. For Everyone the shortcut starts the program
    through `run`, a second junction in the app's folder, to the folder the current version's
    program is in (`install._start_link`, `install.py:1245`): `C:\Programs\<app>\run\<Program>.exe`.
    It is one of the record's links, so every activation points it anew (an install, an update,
    `switch_to`, a failed update taken back), and the shortcut's recorded path no longer changes
    with the version. An app that updates itself carries its record's `shortcuts` and `shims`
    through an update (`:1671`). Just me is as it was. The first way ("the `current` link's own
    program path") is what the code already did: the path through `current` is the one that
    changes, and with the stable name off there is no `current`.
- **#801.** The finding's remedy. The timeout is caught (`windows.py:1461`), the scan goes on, and
    the App log says "the Microsoft Store's apps aren't counted: Windows didn't list them in 60
    seconds". The two errors that were caught are logged the same way: they were dropped silently.

### New

1. **Fixed in 29b6d2f, in the file #800 changes.** `src/appkata_core/windows.py:694` (`_ALL_USERS`): the
    shortcut's script is told two paths out of the same data, the program and the app's folder,
    and did with them as told: it opened the folder above the app's (`$top.Exists`, its owner and
    permissions) and saved a shortcut to the program, wherever they were. It holds both by `Fixed`
    (`:701`, `:709`): no shortcut is made to a program anywhere else (exit code 1), and a shortcut at
    the name whose app's folder is anywhere else is left (`NOT_OURS`), as one in no folder for
    everyone's apps already was.
2. **Fixed in 80545ce, test in 5714e60.** `src/appkata_core/install.py:1637` (as it was): the fresh
    record of an app that updates itself named no `shortcuts` and no `shims`, so a Start-menu
    shortcut or a command link whose option had been turned off since stayed on the disk at its
    update, and no record named it afterwards. Case: installed with a command link, updated with
    the option off: `<bin>\tool.cmd` is still there. Both scopes.
3. **Fixed in a6550e7, in the lines #801 changes.** `src/appkata_core/windows.py:1453` (as it was): an
    answer from Get-AppxPackage that is JSON and no list of packages (`["Vendor.App"]`) raised
    `AttributeError` out of `inventory()`, uncaught as the timeout was.
4. **Not fixed.** `src/appkata_core/windows.py:1093` and `:1105` (`_EVERYONE_FOLDER`): what is left of
    #800. The script's hold is on the path's text, and it asks only the folder itself whether it
    is a link; the folders above it were asked by AppKata (`link_problem`), before the prompt.
    Case: the Everyone folder is `D:\apps\Programs`, `D:\apps` is the user's own (which #340's
    rule allows), and Windows lets that account make symbolic links (Developer Mode, or the
    privilege); a program of the user's replaces `D:\apps` with a symbolic link to
    `\\server\share` while the UAC prompt waits, and the script, as the account that answers,
    opens `\\server\share\Programs`. A junction can't lead to a server, so without that right
    there is no case. A remedy: the script asks each folder above that is there, from the
    drive's root down, for the same attribute (0x400) before it opens the folder. Read only.
5. **Not fixed; not in this unit's files.** `src/appkata/backend.py:1362-1367` and `:1518-1523`: the
    worker threads started after a Source or a Trust is added call `sync.sync_app` and
    `foreign.scan` with nothing around them. Any error from either ends the thread before
    `_refresh.emit()` and `_added.emit()`: the list isn't refreshed, the added app isn't offered
    for install, and nothing is said. #801's timeout was one way in; an `OSError` from the scan's
    own folders (`os.listdir` of Scoop's or Chocolatey's) is another. The sync's worker (`:710`)
    has a handler and reports "Sync failed: …". Read only.

### Needs your eye

- 29b6d2f, 50e3d87 (#800): R15.4.3's item 3 has a new first bullet, and the links' bullet says "asked
    before either is read or set" where it said "asked first". New errors, each after "`<folder>`
    isn't safe for apps for everyone:": "its path starts at no drive's letter (it names a server, or
    starts with \\), and apps for everyone go on a disk that is fixed in this computer", and
    "`Z:\` is a network drive, and …" (also "a removable drive", "a CD or DVD drive", "a RAM disk",
    "no drive that is there", "a drive Windows can tell nothing of").
- 29b6d2f (#800): **what counts as fixed is Windows' word** (DRIVE_FIXED): a USB disk that reports
    itself as fixed passes; a RAM disk and anything removable don't. And an Everyone folder typed
    as `\\?\C:\Programs` is refused, though it is the computer's own disk: the rule refuses every
    path that starts with `\\`. An install for everyone on a network or removable drive worked
    before, where the folder's permissions could be set, and is refused now.
- 29b6d2f (#800): R15.5 gains "The program's path and the app's folder are each held to a disk
    fixed in this computer by the script too (R15.4.3, item 3) …".
- 80545ce (#799): **a new name in the folder of every app for everyone with a shortcut: `run`**, a
    junction beside `current`, also with the stable name option off and for an app that updates
    itself (R4.10.2 says such an app has no `current`; it now has `run` when it is for everyone).
    R15.5's last bullet has four new sentences, R4.3.1 names the second use of `run`. The name is
    the sandboxed launcher's on Linux: it was already one no version's folder takes, and Windows
    has no such launcher.
- 80545ce (#799): **one update still asks**: a version whose program has another file name
    (`tool.exe`, then `tool4.exe`) has the shortcut made again, with a prompt. R15.5 says so;
    R15.4.2's cell still reads "UAC at install and uninstall only".
- 80545ce (#799): R15.5 said of every shortcut "It is made at install and doesn't change on
    updates". **For Just me that wasn't so and still isn't**: the user's own shortcut is written
    again, with no prompt, when the program's path changes. The bullet now says that. I left
    Just me alone: there the stable name option decides whether a link is made, and nothing asks
    for rights. `run` for both would be one line less in `_activate_windows`, and a taskbar pin
    made from the user's shortcut would then outlast such an update.
- 80545ce (#799): the shortcut's working folder and icon are the program's through `run`, so a
    program reads its own path as `…\<app>\run\<Program>.exe`, where it read
    `…\current\<folder>\<Program>.exe`.
- a6550e7 (#801): R15.12 gains "When Windows doesn't list them within a minute, or can't be asked,
    the scan goes on without them and says so in the App log." A new line can appear in the App
    log on every scan of a computer where Get-AppxPackage fails ("the Microsoft Store's apps
    aren't counted: …"): it was silent.

### Needs a run

Nothing of this batch has run on Windows, and **`Fixed` is now in the way of every step with
administrator rights for the Everyone folder and the all-users shortcut**: if its PowerShell is
wrong, every install for everyone fails at the folder ("couldn't make or set right …") or at the
shortcut. The Windows VM:

    sh scripts/test-windows-vm.sh --tests

What to look at, all in `tests/test_windows.py`:

- Every test that runs the two scripts, unchanged, now passes through `Fixed` on a real path:
    `test_the_everyone_folder_is_made_and_set_right_by_a_script_with_administrator_rights`,
    `test_the_all_users_shortcut_is_made_by_the_step_with_administrator_rights_from_values_and_no_file`,
    `test_portable_zip_for_everyone`.
- `test_each_script_with_administrator_rights_holds_every_path_it_is_told_to_a_fixed_disk_before_it_does_anything_with_one`,
    its Windows half: `drive_type` on the temp folder's drive (3) and on a letter that isn't there
    (1); the Everyone folder's script and `secure_folder` on the computer's own disk named
    through its share (`\\localhost\C$\…`, `\\127.0.0.1\C$\…`, `\\?\UNC\localhost\C$\…`), as a
    device (`\\?\C:\…`, `\\.\C:\…`) and on the missing drive: exit code 1 and nothing made; the
    shortcut's script with PING.EXE named through the share and as a device: exit code 1, and
    no `AppKata test <pid> fixed.lnk` in the real all-users Start menu.
- `test_portable_zip_for_everyone`, its new lines after the first install (**#799**): the shortcut's
    program is `<app>\run\tool.exe`, `run` is a junction, the program starts by that path; an
    update to `2.0.0.1` (the archive's folder is `tool-2.0.0.1`) starts nothing with
    administrator rights, leaves the `.lnk`'s bytes and time as they were, and `run` leads to the
    new version. The later lines of that test now start from version `2.0.0.1`.
- `test_portable_zip_for_me`: one new line after its update: the user's shortcut was written again
    to the new path, and there is no `run`.
- `test_a_scan_for_foreign_installs_…` (5): Windows is a stand-in on Windows too; it should pass as here.

What the VM can't show: a network, removable or RAM drive (the stand-in's `drives`, and the table
with GetDriveTypeW stood in for); a second account answering the prompt.

### Guard

Nothing: it names only the files of `docs/relay-u10/`.

### Doubts

1. **The PowerShell is unrun.** What I would check first on the VM:
    - `_FIXED` (`windows.py:1032`): `[regex]::IsMatch($p, '^[A-Za-z]:\\')` on a path as
        `os.path.abspath` writes it; `[IO.DriveInfo]::new('C:\').DriveType -eq [IO.DriveType]::Fixed`,
        and the same on a letter that is no drive (I expect `NoRootDirectory`, no exception);
        `if (-not (Fixed $target) -and $target)` read as `(-not (Fixed $target)) -and $target`.
    - `drive_type()` (`:1045`): `GetDriveTypeW` through ctypes with `c_wchar_p`.
    - A drive made with `subst` reports its real drive's kind (fixed); `link_problem` already
        refuses one, since batch 2.
2. **#799's way is mine.** The issue offers "the `current` link's own program path, or a stable
    launcher"; the first is what changes, so I built the second, as a junction: it needs no
    program of AppKata's, and the shortcut keeps the program's own icon and folder. A `.cmd`
    launcher would have neither and would flash a console. If the owner would rather not have
    `run` appear with the stable name off, the alternative I see is to accept the prompt there.
3. **A shortcut put in the place of an app's is noticed less often.** `_shortcut_path` reads a
    shortcut only when it has one to write. For Everyone the path no longer changes at an update,
    so an update no longer finds that another's shortcut is at the recorded name (it found it
    only when the path changed). The uninstall still does, and leaves it. #320's test of two
    taken names now updates to a program of another name to get there.
4. **#347's test of a prompt declined at an update got its prompt from #799's fault.** It now
    updates to a program of another file name, the one update that still asks.
5. **`make_shortcut(elevate=True)` asks Windows before the script refuses** a program on no fixed
    disk: with an edited record the user answers a prompt for a step that then fails ("couldn't
    add the shortcut to the all-users Start menu"). An install never gets that far, since
    `secure_folder` refuses the app's folder first; `switch_to` and an options change don't call
    `secure_folder`.
6. **AppKata itself still asks, as the user, whether the app's folder is there** before
    `secure_folder` runs (`check_not_running`, `_was_there` in `install()`), also when the record
    names one on a server. That is the user's own account reading a path its own programs chose;
    R15.4.3's sentence (50e3d87) says "before it is checked or made, and before a script with
    administrator rights is told its path", which is what holds.
7. **50e3d87 is a second commit for #800** (the requirement's sentence and a docstring), and
    **5714e60 a second for #799** (tests only): no amends.
8. **How #800's install tests fail before**: by the stand-ins' own hold, since a stand-in for a
    script refuses what the script refuses. The scratch run in the table is the behaviour itself.
9. The tests' stand-in for a drive (`everyone_road`): off Windows the test's folders have no drive,
    so each counts as on `C:\`, and `drives` gives a drive's kind. On Windows `drive_root` and
    `drive_type` are Windows' own unless a test gives a kind.
10. #801's callers were read, not run: what a sync and an added Source did with the timeout is in
    the commit's message from `appkata/backend.py`'s text.
11. No test was added or renamed that is skipped off Windows (the Windows parts are inside tests
    that run everywhere, or lines in the two `test_portable_zip_…`), so the skip lists need no
    line. `_plain_zip` takes the program's file name now. As before, the mutation baseline of
    `windows.py` and `install.py` is stale by these changes.
12. The scratch folder `u10-batch-5` is removed. Nothing of mine is left running.

### The coordinator, after batch 5

Checked at `2bb7b93`: the transcript ran on Fable 5.2 throughout; the guard names only the relay folders; `tests/test_windows.py` and the four document checks pass. The two unfixed faults are filed: #807 (the folders above, while the prompt waits: what is left of #800, for this unit's review round) and #808 (the add workers' missing handler; U29). Doubts 2–5 go under Needs your eye: the new `run` junction; a different program name still prompts at an update (R15.4.2's cell to be brought in line in the review round); Just me's shortcut; the drives #800 now refuses. Doubts 1, 6 and 7 wait for the Windows VM run, made once, alone, before the pull request is ready. The relay is done.
