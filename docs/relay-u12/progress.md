# Relay progress: CR1's unit U12, Windows Setup, AppKata's own update, and quitting

4 batches, from the schedule's U12 (14 findings: 3 Med, 11 Low), stacked on U08 (#839) at `c55c026`.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start.

**Files touched:** `src/appkata/backend.py`, `src/appkata_core/install.py`, `packaging/windows/appkata.iss`
(a comment), `docs/requirements/R2-apps-and-sources.md`, `docs/build.md`, `tests/test_backend.py`,
`tests/test_windows.py`, `tests/test_selfinstall.py`.

**Counts:** fixed 4 (#638 with a case left: see *new* 1 and the doubts), no defect 0, remedy changed 0,
set aside 0, still left 0, new 3.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #326 | fixed | `8823b21` | `tests/test_backend.py`: `test_restart_appkata_runs_the_setup_that_was_verified_and_quits` (2), `test_restart_appkata_runs_no_setup_that_isnt_the_one_verified_and_says_why` (16), `test_restart_appkata_keeps_a_setup_windows_couldnt_start`; `tests/test_windows.py`: `test_appkatas_own_setup_is_recorded_with_the_checksum_and_the_signature_it_was_verified_with` (3), `test_appkatas_own_setup_is_held_from_its_check_until_it_is_started` | `git archive 8d419e9` with the two test files over it: 20 failed (the 16, the 3 and the held one), 3 passed (the two runs of an unchanged setup and the one Windows couldn't start, which hold what was already right) |
| #593 | fixed | `893dfa4` | `tests/test_backend.py`: `test_restart_appkata_starts_its_setup_as_the_user_so_the_new_appkata_is_no_administrator` (2) | `git archive 8823b21` with the test file over it: `[everyone-/ALLUSERS]` failed (`elevate` was True); `[me]` passed |
| #638 | fixed, for what AppKata is told | `e601219` | `tests/test_backend.py`: `test_restart_appkata_stays_open_when_windows_prompt_for_the_setup_is_declined` | `git archive 893dfa4` with the test file over it: failed (AppKata quit) |
| #722 | fixed (tests only) | `875e7fb` | `tests/test_selfinstall.py`: `test_the_png_icon_is_rendered_from_the_svg_where_the_package_has_none`, `test_a_png_render_that_fails_leaves_the_icon_that_was_there_and_nothing_beside_it` | `git archive e601219` with the test file over it and `_render_whole` changed four ways: body `return False` (both failed), the rename taken out (the first), rendered in place (both), the cleanup taken out (the second) |

The checks before each commit: the touched test files whole with `APPKATA_SKIPS=tier1` (565 passed and
9 listed skips for `test_backend.py` + `test_windows.py` at #326, 567 at #593; 194 passed for
`test_backend.py` + `test_selfinstall.py` at #638 and #722), the four document tests and
`tests/test_docs_facts.py` (33 passed), and the guard (nothing but `docs/relay-u12/`).

**What each fix is**

1. #326: the record keeps `pendingSha256` and `pendingSignature` (Authenticode's status) beside
    `pendingSetup`. `install.start_own_setup` opens the file with `windows.open_held` (shared for
    reading alone), reads it against the SHA-256, judges the signature against the recorded status
    (`signature_verdict` of each must match), and starts it before letting it go. A file that is gone,
    can't be held, differs, is no longer signed as it was, or has no SHA-256 in its record raises
    `SetupChanged`: `restartSelf` toasts why, stays open and forgets the download (see *new* 3, fixed
    in the same commit).
2. #593: the finding's stated remedy. `start_own_setup` has no `elevate`; the setup is always started
    with the `open` verb, with `/ALLUSERS` for Everyone, so Setup asks for elevation itself and
    `runasoriginaluser` has a user to go back to.
3. #638: `restartSelf` reads the answer; on 1223 it toasts, stays open and keeps the setup.
4. #722: two tests, no code.

**new**

1. `src/appkata/backend.py`, `restartSelf` (the `QApplication.quit()` after `start_own_setup`), with
    `packaging/windows/appkata.iss:22-23`: since #593, for an Everyone install the UAC prompt is Setup's
    own, asked after AppKata has quit. Declining it leaves AppKata closed with no update and nothing
    said: #638's own case, moved from AppKata into Setup, where AppKata is told nothing (`open` returns
    0 as soon as the unelevated Setup has started). #638's commit covers only a prompt whose answer
    AppKata gets (1223 from `ShellExecuteEx`: SmartScreen's warning for a file with the Mark of the Web,
    or a file that asks by its manifest). Not fixed here: every way I see needs the Windows VM to
    choose between, and one needs `src/appkata_core/windows.py`, which is not U12's. The ways:
    A. AppKata doesn't quit itself: it waits for Setup's first process on a worker thread, and Setup's
        Restart Manager pass closes it once Setup is elevated and installing; a Setup that ends without
        having closed AppKata (declined, failed) is toasted. Needs proof that Restart Manager closes
        AppKata (a Qt tray application) under `/VERYSILENT`, and it fits #671's decision, which already
        counts on that pass. It also holds the download open until Setup has it, closing what *doubts* 1
        leaves of #326.
    B. #593's first alternative instead of its remedy: AppKata keeps `runas` (so 1223 reaches it and
        the file is held across the prompt), `/RELAUNCH` is dropped for Everyone, and an unelevated
        helper AppKata leaves behind starts the new version when Setup exits.
    C. Leave it: the update stays pending, and starting AppKata by hand shows Restart AppKata again.
    I would take A if the VM shows Restart Manager closes AppKata, else B.
2. `src/appkata/backend.py`, `_adopt_windows_setup` (the `row["version"] == APPKATA_VERSION and old.get("entry")`
    return): after a self-update that worked, the record keeps `pendingSetup` (now also `pendingSha256`
    and `pendingSignature`) for good, and the setup file stays in `%LOCALAPPDATA%\AppKata\updates\`
    until the next update's download empties the folder. Nothing reads them once the versions match
    (Restart AppKata is not shown), so it is leftover data, about 36 MB of it. Not touched.
3. Fixed in #326's commit, same function: `restartSelf` said "The downloaded AppKata setup is gone;
    update again." with the record still naming the new version, whose only button is Restart AppKata,
    so there was no update to press. `_forget_pending_setup` now removes the file, takes the three
    pending fields out of the record and sets the row's version back to the running one, so the update
    is offered again. It leaves `verified` and `signer` as the forgotten download set them (what they
    were before is not kept anywhere).

**needs your eye**

1. `8823b21` (#326), R2.11.5: "The setup waits for that restart in AppKata's data folder (R1.8), which
    the user's other programs can change, so the restart checks it again: AppKata keeps the SHA-256 and
    the signature's status (R15.11) it verified the download with, opens the file shared for reading
    alone (as R15.7.5 does), reads it once more, and starts it before letting it go. A setup that is
    gone, or is no longer the file that was verified, is not run: AppKata stays open and says so,
    forgets that download, and offers the update again."
    New toasts: "The downloaded AppKata setup changed after AppKata checked it, so it wasn't run; update
    again.", "AppKata kept no checksum of its downloaded setup, so it wasn't run; update again.", "The
    downloaded AppKata setup can't be read (another program has it open?), so it wasn't run; update
    again.", "The downloaded AppKata setup's digital signature no longer checks as it did, so it wasn't
    run; update again." ("...is gone; update again." was there.)
2. `893dfa4` (#593), R2.11.5: "AppKata starts the setup without administrator rights, for Everyone too:
    the setup then asks Windows for them itself (R15.2), with a UAC prompt that names the setup, and the
    new version it starts runs as the user, without administrator rights." What the user sees: the UAC
    prompt of an Everyone update comes a moment after AppKata's window has closed, not before.
    `docs/build.md` says the same of `/RELAUNCH=1` and of the silent command line.
3. `e601219` (#638), R2.11.5: "When Windows asks about the setup before starting it and is told no
    (R15.2), nothing is installed: AppKata stays open and says so, and the setup waits for the next
    restart." New toast: "Windows' prompt for the AppKata setup was declined, so the update wasn't
    installed. Restart AppKata to try again." (not the finding's words, which named administrator
    rights AppKata no longer asks for).

**needs a run**

1. The unit tests on Windows, where `open_held` is Windows' own: `scripts/test-windows-vm.sh --tests`
    (the new tests of `tests/test_backend.py` and `tests/test_windows.py` run there; the two of
    `tests/test_selfinstall.py` are skipped with their file).
2. #593 and #326 on the Windows VM, which `scripts/test-windows-vm.sh` has no step for (it installs
    for Just me only, and no step answers a UAC prompt; I did not change the script, having no way to
    run it): install a build for Everyone (`AppKata-<v>-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS`
    from an elevated shell), start AppKata as the user, have it download a newer build's setup (or put
    one in `%LOCALAPPDATA%\AppKata\updates\` with `pendingSetup`, `pendingSha256` and
    `pendingSignature` = `NotSigned` in the record and the row's version set to it), press Restart
    AppKata, and answer Setup's UAC prompt at the console (or with the test account set to elevate
    without one). It must show:
    - the new version installed and started, and the new `appkata.exe` at medium integrity: from an
        unelevated PowerShell, `(Get-Process appkata).Path` gives its path (it is empty for an elevated
        process), or Task Manager's "Elevated" column says No;
    - first, on the code before `893dfa4`, that it is elevated: the sort's note says the claim was
        never run;
    - the same restart for Just me still installs and starts the new version;
    - with a byte appended to the waiting setup: the toast, AppKata still open, the update offered again;
    - that `Get-AuthenticodeSignature` answers for a file AppKata holds open shared for reading alone
        (it does in `start_own_setup`; if it can't, a signed setup would be refused, an unsigned one not);
    - what Setup does when its UAC prompt is declined (*new* 1).

**guard**

Nothing: every changed file is U12's (only `docs/relay-u12/` is named, as expected).

**Doubts**

1. #326, what is left: the file is held from the check until Windows has started the setup, and no
    longer. For Everyone, Setup then asks for elevation itself, starting itself again from the same
    path (and from its copy in the user's TEMP folder) after AppKata has quit and let go. A running
    program's file can't be written or deleted, but it can be renamed, so a program of the user's that
    acts in those seconds, between Setup's start and its UAC prompt being answered, could still put
    another file at the path. That is the standing of every installer that asks for administrator
    rights itself (R15.7.5's last paragraph), less the hold "until the installer exits", which AppKata
    can't keep while it quits. *new* 1's way A would close it. The sort's note asks that the issue say
    what is left: this is it.
2. #593 and #638 pull against each other, as the sort's note says: with the stated remedy of #593 the
    decline the finding #638 is about is no longer AppKata's to see. I kept both stated remedies and
    listed the gap (*new* 1) rather than choose a larger design without the VM. #638 should not be
    closed as it stands on its Everyone case.
3. #593's fix is by Inno Setup's documented behaviour, from memory as the finding's is; nothing here
    ran it.
4. #593's test is in `tests/test_backend.py`, not `tests/test_selfinstall.py` as the record says
    (that file is the Linux self-install's and is skipped on Windows). `packaging/windows/appkata.iss`
    and `docs/build.md` are not in #593's record but are U12's files: a comment and two sentences.
5. The signature's recheck compares verdicts (`signed`, `bad`, neither), not the status word: a setup
    whose status goes from `NotSigned` to `UnknownError` still runs when its SHA-256 matches, and one
    that was `Valid` and is no longer (a certificate revoked since) does not. The SHA-256 alone already
    says the bytes are the same; the signature's part is only what Windows now thinks of the signer.
6. `tests/test_selfinstall.py`'s new render test makes a `QGuiApplication` in the test process when
    none is there (as `_render_png` does for `--install-self`); it passed run alone (no application
    yet) and after `tests/test_backend.py` in one run (its `QApplication` already there), but the
    whole suite's order is CI's to show.
