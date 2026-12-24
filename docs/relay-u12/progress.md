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

## Batch 2

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start.

**Files touched:** `packaging/windows/appkata.iss`, `src/appkata/app.py`, `src/appkata/backend.py`,
`src/appkata/qml/Main.qml`, `src/appkata/qml/ConfirmDialog.qml`, `src/appkata_core/install.py` (a word list),
`docs/requirements/R1-platform-and-architecture.md`, `docs/requirements/R2-apps-and-sources.md`,
`docs/requirements/R15-windows.md`, `docs/build.md`, `tests/test_backend.py`, `tests/test_docs_facts.py`.

**Counts:** fixed 4 (#671's setup half unrun: see *needs a run* 1 and 2), no defect 0, remedy changed 0
(two remedies kept with a detail changed: *doubts* 1 and 4), set aside 0, still left 0, new 3.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #671 | fixed; what Setup does is unrun | `ed4ca65` | `tests/test_backend.py`: `test_the_setup_asks_before_it_changes_anything_whether_appkata_is_open_in_another_account`, `test_appkata_takes_no_reason_for_a_stopped_setup_that_it_doesnt_know`, `test_appkata_started_again_by_its_stopped_setup_says_why_and_the_setup_still_waits` | `git archive a9009b6` with the test file over it: the 3 failed, 178 passed |
| #486 | fixed | `f55c04d` | `tests/test_backend.py`: `test_quitting_lets_the_install_that_cant_be_stopped_end_with_the_window_closed_and_starts_none`, `test_quitting_while_downloading_quits_at_once_and_that_install_places_nothing`, `test_every_quit_waits_for_the_install_that_cant_be_stopped`, `test_an_install_stays_one_that_cant_be_stopped_whatever_its_progress_says`, `test_restart_appkata_asks_quit_while_installing_and_restarts_once_the_install_has_ended` (2), `test_a_restart_that_didnt_start_leaves_appkata_open_for_installs_again`, `test_install_appkata_asks_quit_while_installing_before_it_installs_and_quits`, `test_a_package_install_taken_out_of_the_queue_isnt_run_when_its_turn_comes`, `test_the_requirement_and_the_dialog_say_what_quitting_finishes` | `git archive ed4ca65` with the test file over it: 1 failed and 9 errors, the errors being the fixture's (the backend had no `hideWindow`). With those two lines of the fixture made to pass over a missing signal, in the scratch copy alone: all 10 failed, each on its own assertion (the queue's: the package install ran) |
| #658 | fixed | `d4db8db` | `tests/test_docs_facts.py`: the fact "the processors Setup installs on, and the one R15.10 says it does" in `test_every_fact_the_documents_state_is_what_the_code_says_but_the_listed`, and `test_the_harness_catches_setup_installing_on_a_processor_the_documents_say_it_refuses` (4) | `git archive f55c04d` with the test file over it: 5 failed, 6 passed |
| #846 | fixed | `5d695ef` | `tests/test_backend.py`: `test_after_its_own_update_appkata_keeps_nothing_of_the_setup_that_installed_it`, `test_a_downloaded_setup_that_hasnt_been_run_waits_for_restart_appkata_over_a_start`, `test_a_downloaded_setup_that_is_no_update_any_more_is_forgotten_with_its_file` (2) | `git archive d4db8db` with the test file over it: 3 failed; `[its file gone]` passed (it holds what was already right) |

The checks before each commit: `tests/test_backend.py` whole with `APPKATA_SKIPS=tier1` (181 passed at #671,
191 at #486, 195 at #846), `tests/test_docs_facts.py` whole (11 passed at #658), the four document tests with
`tests/test_docs_facts.py` (33, then 37 passed), and the guard (nothing but `docs/relay-u12/`). One run more
than the brief's list, for the QML I changed: `tests/test_dialog_contract.py -k takes_the_place` (16 passed, 13 s),
which opens the real `ConfirmDialog.qml` and asks it "quit".

**What each fix is**

1. #671: `appkata.iss` gains `PrepareToInstall`, which asks WMI for every `appkata.exe` whose path is
    `{app}\appkata.exe` and whose session isn't Setup's own (`ProcessIdToSessionId`). One found: it returns
    its message (a silent Setup then ends with exit code 7, nothing changed), and with `/RELAUNCH=1` first
    starts the installed AppKata as the user with `--setup-stopped=other-account`. `app.py` takes the
    argument (its reasons are `install.SETUP_STOPPED`) and gives it to `backend.setupStopped` once the
    window is up, or hands it to an AppKata already running; the slot toasts. The record is untouched.
2. #486: a worker's step into its Installing phase goes through `Backend._to_installing`, under a lock the
    quit takes too, and marks its busy entry `committed`. `_close_then(then)` sets `_closing` (no install
    starts, a queued one ends at its turn, one reaching that step ends as cancelled with nothing placed) and
    calls `then` once nothing is committed. `quitConfirmed` is the dialog's answer, for Quit (window hidden
    while it waits), Restart AppKata and Install AppKata (window stays, a toast). `restartSelf` and
    `installSelf` emit `quitConfirm` while anything is busy. `finish_installs`, called by `app.py` from
    `aboutToQuit` with window and tray hidden, waits on the main thread for a committed install: the rule
    for a quit nothing asked about.
3. #658: both architecture lines are `x64os`; R15.10 names the refusal; `test_docs_facts.py` holds them together.
4. #846: `_adopt_windows_setup` classifies a downloaded setup at each start: the one that installed the
    running version (file deleted, three fields out), a newer version's still there (waits), anything else
    (forgotten with the adoption, file deleted).

**new**

1. `src/appkata/backend.py`, `uninstall` (its `threading.Thread(target=work, daemon=True)` for Windows and
    package uninstalls), `installMsvcrt` and `_run_setup` (the sandbox's one-time setup): daemon workers
    that are in no `_busy` entry. Quitting cuts them wherever they are, "Quit while installing?" isn't asked
    for them, and Restart AppKata starts the setup under them. #486's class (a worker cut at quit) for what
    isn't an install; #486 and its decision speak of installs only, so nothing was changed. The fix would be
    the same mark: these workers counted by `_installing_now`.
2. `packaging/windows/appkata.iss`: an `appkata.exe` in Setup's **own** session that Restart Manager fails
    to close (one that doesn't answer, or under `/VERYSILENT` one that refuses) still ends in #671's state:
    `[InstallDelete]` runs, the first file in use is answered Abort. `PrepareToInstall` can't count it: it
    runs before Restart Manager's pass, when that AppKata is legitimately still open. Inno Setup has no
    `[Code]` step between the pass and `[InstallDelete]`; the ways I see are a `Check:` on the
    `[InstallDelete]` line that raises (unrun, and how Setup ends then is undocumented), or closing AppKata
    from `PrepareToInstall` itself (a named mutex or the single-instance socket) and then counting every
    session. Needs the VM to choose.
3. `docs/requirements/R5-main-window.md:145` (R5.8's table, not U12's file): "Quit while installing (R1.7.3)
    | ⋮, tray, Alt+Q | The installs that will stop". Since #486 the dialog is also asked by Restart AppKata
    and Install AppKata, and says which install is finished first. The row isn't wrong, only short.

Fixed in the commits, same functions (each said in its commit):
- `f55c04d`: a queued channel install taken out of the queue ("Remove from queue") ran all the same when
    its turn came (`_install_channel` asked nothing before starting the package manager, which isn't
    interrupted); and a `.deb`/`.rpm` install's progress wrote its phase back to "Downloading".
- `5d695ef`: the first start after a download that wasn't followed by Restart AppKata adopted the running
    version over the record: the button went, the update was offered as new, the setup file stayed unnamed.

**needs your eye**

1. `ed4ca65` (#671), R2.11.5: "The setup changes nothing while AppKata is open in another account
    (R15.4.4), whose AppKata it can't close: it asks before it replaces or deletes a file, ends with the
    installed version as it was, and starts that AppKata again (`appkata.exe --setup-stopped=other-account`)
    for the user who pressed the button, where it says "AppKata is open in another account" and the setup
    waits for the next restart. Run by hand, the setup says the same and installs nothing."
    New command-line argument: `--setup-stopped WHY` (one reason, `other-account`). New toast: "AppKata is
    open in another account, so the update wasn't installed. Quit AppKata in that account, then Restart
    AppKata to try again." Setup's own message (its Preparing page when run by hand): "AppKata is open in
    another account on this computer, so it can't be replaced. Quit AppKata in that account (or sign that
    account out), then run this setup again." `docs/build.md` gains the step's bullet.
2. `f55c04d` (#486), R1.7.3: "...listing the installs; so do **Restart AppKata** (R2.11.3) and **Install** in
    AppKata's own install dialog (R2.11.3.1), which quit it. Quitting stops them; a partial download is kept
    and resumed next time (R4.8.2). An install that has reached its Installing phase can't be stopped
    (R4.8.3): the window closes, that install runs to its end, and only then does AppKata exit, or restart;
    no queued install starts in the meantime."
    The dialog's text: "A download is stopped, and picks up where it left off the next time you install or
    update. An install that has already started can't be stopped: it is finished first, with the window
    closed, and AppKata quits when it ends." (for a restart: "...it is finished first, and AppKata restarts
    when it ends."). Its button: "Quit AppKata", "Restart AppKata" or "Install and restart". New toast, when
    a restart waits: "AppKata restarts as soon as the install that is running has finished." A `.deb` or
    `.rpm` shows "Installing" while its package manager runs, not "Downloading".
3. `d4db8db` (#658), R15.10: "It refuses Windows on arm64 (`ArchitecturesAllowed=x64os`, R1.1), Windows 11's
    included, which could run the x64 AppKata by emulation."
4. `5d695ef` (#846), R2.11.5: "A downloaded setup that hasn't been run waits for **Restart AppKata** over a
    quit and the next start of AppKata; once the version it installs is the one running, AppKata deletes the
    setup and keeps nothing of it." What the user sees: Restart AppKata is still there after AppKata was
    quit and started again without it (before, the update was offered as new and downloaded again).

**needs a run**

1. CI's Windows build (Inno Setup under Wine, `scripts/build-windows.sh`): it compiles `appkata.iss`, whose
    new `[Code]` (two `external` declarations, the WMI calls, `PrepareToInstall`) nothing here compiled.
2. #671 on the Windows VM, the finding's own run: install for Everyone from an elevated shell, open AppKata
    in the console session, sign a second account in (RDP from a container), open AppKata there, then in
    the first session quit AppKata and run, **unelevated** as the button now does (#593),
    `AppKata-<v>-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS /RELAUNCH=1 /LOG=...`. It must show:
    - Setup's exit code 7, its log with "AppKata is open in another account: ... runs in session 2", and
        `C:\Program Files\AppKata` still holding its 1862 files;
    - AppKata running again in session 1, unelevated, its window up with the toast; with `pendingSetup` in
        its record (a real downloaded update), Restart AppKata still shown;
    - the second session's AppKata untouched; after it quits, the same command installs and starts the new version;
    - with one account only, for Just me and for Everyone: the update installs as before (the WMI query
        answers and counts nothing, also unelevated);
    - run by hand without `/VERYSILENT`: the Preparing page shows the message and nothing is installed.
3. #658: the usual `scripts/test-windows-vm.sh` on the 22H2 VM, that Setup built with `x64os` still installs
    on x64. The refusal on arm64 can't be run (no arm64 Windows).
4. #486, by hand on a desktop (no script does it): start an install that takes a while in its Installing
    phase (a `.deb` through the package manager, or a Windows installer), choose Quit and confirm: the
    window and the tray icon go, the `appkata` process stays until the install has ended, and the app shows
    as installed by AppKata at the next start. The same with Restart AppKata while an update of AppKata waits.
5. CI's whole suite for the QML (`tests/test_dialog_contract.py`, `tests/test_qml_slots.py`, the tour): I ran
    only the one selection named above.

**guard**

Nothing: every changed file is U12's (only `docs/relay-u12/` is named, as expected).

**Doubts**

1. #671, where the check sits: the decision says "after Restart Manager's pass"; it is in
    `PrepareToInstall`, before it, and counts other sessions only. Inno Setup documents `PrepareToInstall`
    as called before it looks for files in use, and has no step between the pass and `[InstallDelete]`; the
    pass closes nothing in another session whenever it runs, so for the finding's case the answer is the
    same. What "after the pass" would add, a same-session AppKata the pass failed to close, is *new* 2. All
    of this is from Inno Setup's documentation as I remember it, and none of the Pascal Script was run:
    `Found.ItemIndex(I)`, `VarIsNull`, the two `external` lines and exit code 7 are the parts to watch.
2. #671, Just me: without administrator rights WMI gives no path for another account's process, so none is
    counted. Another account can't normally run an install in this user's profile, so I left it.
3. #671: the AppKata that Setup starts again finds no running AppKata only because the one that pressed the
    button has quit. For Everyone a UAC prompt lies between; for Just me (where the check finds nothing
    anyway) it doesn't. Were batch 1's *new* 1 taken its way A (AppKata waits for Setup instead of
    quitting), the relaunch reaches the running AppKata through the single-instance hand-over, which
    `app.py` now passes the reason through.
4. #486, the remedy's "set the cancel flag of every busy app": no flag is set. Cancel deletes the partial
    download (`install.download`, R4.8.3), and R1.7.3 and the decision keep it. A download ends with the
    process, as before; what is new is that nothing can step from there into Installing once AppKata is
    closing. The schedule's proof line ("every busy app's cancel flag is set") is not what the tests show.
5. #486: `finish_installs` waits without a limit, on the main thread, as the decision says ("runs to its
    end"). An installer that waits for a person (a UAC or password prompt) holds AppKata's exit until it is
    answered; at a Windows sign-out that is a program that doesn't end. A quit that isn't Qt's (SIGINT, a
    kill) is not covered.
6. #486: with Restart AppKata confirmed while an install runs, the window stays open and shows a toast
    until the install ends; nothing else on screen says a restart is pending, and there is no way to call
    it off but to wait. I thought it small; it is the owner's to see.
7. #846's second case changes more than the finding asked (the update is no longer forgotten at the next
    start). I took it as the same lines and the same leftover, and because #638's and #671's "the setup
    waits for the next restart" were otherwise true only until AppKata was started again.
8. `tests/skips/windows.txt` lists `tests/test_backend.py::*` (no PySide6 in the Windows test run), so no
    test of this file, batch 1's or mine, runs on the VM: batch 1's *needs a run* 1 holds for
    `tests/test_windows.py` alone.

## Batch 3

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start.

**Files touched:** `src/appkata_core/install.py`, `tests/test_install_review.py`.

**Counts:** fixed 4, no defect 0, remedy changed 0, set aside 0, still left 0, new 4.

| Finding | Outcome | Commit | Tests (`tests/test_install_review.py`) | Shown failing |
|---|---|---|---|---|
| #749 | fixed | `c2ab861` | `test_a_file_is_found_in_a_checksum_list_by_the_releases_name_for_it_or_by_its_own` (13) | `git archive 02cabb8` with the test file over it: 7 failed (every case of a release naming its file as a path that the list has), 6 passed (a plain name, backslashes listed the same way on Linux, and the three lines that aren't the file's) |
| #750 | fixed | `97c4377` | `test_a_digest_with_no_file_name_is_a_files_checksum_only_in_that_files_own_checksum_file` (44: 11 releases, 4 line endings) | `git archive c2ab861` with the test file over it: 24 failed (the 6 releases with a bare digest in a list), 20 passed (the digest in the file's own checksum file, which was right) |
| #753 | fixed | `5c44e67` | `test_a_checksum_file_of_1_mb_is_read_at_once_whatever_its_lines_hold`, `test_the_lines_of_a_checksum_list_that_name_a_file` (22) | `git archive 97c4377` with the test file over it: the 1 MB test failed, stopped at its 120 s with the finding's shape, the first, still being read; the 22 passed (they hold what a line names, which the fix must not change) |
| #766 | fixed | `3393716` | `test_a_download_with_something_that_isnt_a_file_at_one_of_its_paths_fails_naming_it_and_asks_for_nothing` (12 on Linux, 6 on Windows), `test_a_download_replaces_a_file_at_its_path_and_one_it_cant_replace_fails_naming_it`, `test_an_install_whose_download_has_a_folder_at_its_path_fails_as_an_install_error_that_names_it` | `git archive 5c44e67` with the test file over it: all 14 failed (`IsADirectoryError` raw at the path and at `.part.json`, "tried again, as if the connection had broken" at `.part`, `PermissionError` raw at the move) |

The checks before each commit: `tests/test_install_review.py` whole with `APPKATA_SKIPS=tier1` (693 passed at
#749, 737 at #750, 760 at #753, 774 at #766; about 5.5 minutes each, in the background), the four document
tests (26 passed each time), and the guard (nothing but `docs/relay-u12/`).

**What each fix is**

1. #749: `_sha256_in` compares a list's name with the release's as each is written (`/` for `\`, no leading
    `./`: `_listed_as`), and when no line has the whole name, by the file name each ends in. The whole name
    goes first, so of two files of one name in two folders each gets its own line.
2. #750: `_sha256_in(text, name, own)`: a digest alone counts only with `own`, which `expected_sha256` sets
    for `<file>.sha256` and `<file>.sha256sum` (the names `assets.checksums_for` puts first), compared
    without case as it does.
3. #753: each line is split once at its first run of spaces (`line.split(None, 1)`, the finding's first
    remedy); the first part is the digest when it is 64 hex digits, the rest the name, right-stripped, one
    leading `*` off. The bare digest is found by `text.strip()`. No pattern runs over a line's spaces.
4. #766: `download()` asks `_in_the_way` about its three paths (the file, `.part`, `.part.json`) before the
    first request: anything `lstat` doesn't call a regular file is an `InstallError` naming it and its path.
    The move into place is in a `try`: an `OSError` there is an `InstallError` with the system's reason.

**new**

1. `src/appkata_core/assets.py:620`, `checksums_for` (not U12's file): #749's sibling. The file's own
    checksum file is looked for under the release's whole name for the file plus `.sha256`, so for a file
    the release names `dist/App.AppImage` a checksum file named `App.AppImage.sha256` is none of its
    checksum files: installed Unverified with no reason given (it isn't even "couldn't be read").
    `expected_sha256`'s `own` follows the same names on purpose, so the two change together.
2. `src/appkata_core/install.py:416`, `_sha256_in`: when no line has the release's whole name and two lines
    end in the same file name with different digests (`arm64/App.AppImage` and `x86_64/App.AppImage`, the
    release naming its file `App.AppImage`), the first is taken, and the other platform's file is stopped as
    not matching its checksum. As it was before #749 (the list's side was always cut to its last part); the
    right answer there is probably "doesn't list this file", which is a change to what R4.4's check does.
3. `src/appkata_core/install.py:250` and `:280`, `download`: a local failure writing the partial file (disk
    full, no permission in the downloads folder) is an `OSError` inside the `try`, so it is taken as a
    broken connection: three more tries with their waits, then "download failed: [Errno 28] No space left
    on device; press Update again to resume". #766's class (a local file fault said as something else), for
    a case no folder check sees.
4. `src/appkata_core/install.py:383`, `_sha256_in`: a checksum file in the BSD form
    (`SHA256 (App.AppImage) = <digest>`, what `shasum --tag` and BSD's `sha256` write) gives
    nothing: "SHA256SUMS doesn't list this file". Held as it is by `test_the_lines_of_a_checksum_list_that_name_a_file`.
    A feature more than a fault; R4.4 names no line format.

Fixed in the commits, same function (each said in its commit):
- `3393716`: a folder at `<path>.part` was retried four times as a broken connection (or failed raw where
    the address had changed), and one at `<path>.part.json` failed raw. The one check covers the three paths.
- `5c44e67`: nothing else, but one edge moved: a line whose name is only `*` names no file (it named a file
    called `*`).

**needs your eye**

1. `97c4377` (#750): a release of **one** file whose `SHA256SUMS` or `checksums.txt` holds the digest alone
    is now installed Unverified ("SHA256SUMS doesn't list this file") where it was checked. That is the
    finding's remedy ("never in a list"). No requirement text changed: see *doubts* 1.
2. `3393716` (#766), two new messages the user sees as the install's error:
    "download failed: a folder is at <path>, where AppKata keeps this download; move or delete it, then try
    again" (also "something that isn't a file is at ...", for a link or a device), and "download failed: the
    file that was downloaded couldn't replace the one at <path> (<the system's reason>); close a program
    that has it open, or delete it, then try again".
3. `c2ab861` (#749): nothing new on screen; a file named as a path now shows as checked where its list has it.

**needs a run**

1. CI's tier 1 and its Windows tests for the four commits. The new tests have no skip on any system (none
    is added to `tests/skips/`); on Windows the first #766 test runs its 6 folder cases only (no link, no
    named pipe), by its parameters and not by a skip.
2. The Windows VM's `--tests` run (`scripts/test-windows-vm.sh --tests`) must show
    `test_a_checksum_file_of_1_mb_is_read_at_once_whatever_its_lines_hold` passing (it starts a second
    Python with `PYTHONPATH` set to `src`), and the three #766 tests: `lstat` of a folder, and
    `install()` ending with the folder still there after `_drop` fails on it.
3. #766's held file is faked in the test (`os.replace` raising `PermissionError`). The real thing, on the
    Windows VM by hand: start an app's install, and once `<data>\downloads\<app>\<file>` exists hold it open
    from another program without delete sharing (PowerShell `[IO.File]::Open(path, 'Open', 'Read', 'None')`),
    then install again: the toast must be the second message above, with Windows' own reason in it.

**guard**

Nothing: both changed files are U12's (only `docs/relay-u12/` is named, as expected).

**Doubts**

1. R4.4's text is unchanged, and two rules now live in the code alone: that a digest with no file name is
    read only from the file's own checksum file (#750), and that a list's line is the file's by the
    release's whole name first, then by the file name it ends in (#749). The records list no requirement
    file, and `docs/requirements/R4-installing-updating-and-uninstalling.md` is in thirteen other units'
    files and none of U12's, so I didn't touch it. A sentence I would add after "in the release's order":
    "A line names the file by the release's name for it or by the file name that ends in; a digest with no
    file name counts only in the file's own checksum file."
2. #749, how wide the second match is: `dist/App.AppImage` is found on a line `out/linux/App.AppImage`
    (another folder, the same file name). The remedy says "by the file's own name", and a list made in a
    build folder does name it that way; the cost is *new* 2's case.
3. #766: a link at the download's path is refused like a folder, though `os.replace` would have replaced
    it. The remedy says "anything but a regular file"; a link at `.part` is the one that matters (the
    download was written through it).
4. #766: after the held-file failure the complete `.part` stays. The next try sends a Range request past
    its end: a server that answers 416 has the download start over, one that answers 206 with nothing
    (the tests' server) uses the part as it is. Either way it ends right; the first costs a second download.
5. #766: `install()` still runs `_drop` on the path after the failure, so a folder there logs "couldn't
    remove the download ..." once more. Harmless, and it is the line that says why it is still there.
6. #753's test stops its child at 120 s and fails a shape that took over 5 s; a read is a few
    milliseconds, so I don't expect a loaded CI machine to reach either.
