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
