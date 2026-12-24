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

## Batch 4

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start.

**Files touched:** `src/appkata_core/install.py`, `src/appkata/backend.py`, `src/appkata/qml/ConfirmDialog.qml`,
`src/appkata/qml/Main.qml`, `docs/requirements/R1-platform-and-architecture.md`, `tests/test_install_review.py`,
`tests/test_backend.py`, `tests/skips/windows.txt`.

**Counts:** fixed 5, no defect 0, remedy changed 0, set aside 0, still left 0, new 6.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #751 | fixed | `b4a4064` | `tests/test_install_review.py`: `test_an_address_whose_host_name_cant_be_encoded_fails_as_an_address_that_isnt_valid` (9), `test_a_redirect_to_a_host_name_that_cant_be_encoded_fails_the_same_way`, `test_no_address_brings_anything_but_an_install_error_out_of_a_request` (35) | `git archive 0422c9b` with the test file over it: 25 failed (the 9, the redirect, and 15 of the 35, each on Python's own `UnicodeEncodeError`), 20 passed (addresses that were refused or reached no one already) |
| #752 | fixed | `1187a6d` | `tests/test_install_review.py`: `test_nothing_is_fetched_from_an_address_that_isnt_https` (23 more addresses), `test_the_one_host_plain_http_is_used_to_is_this_computer_by_its_own_words` (23 more), `test_plain_http_is_asked_for_only_where_the_whole_host_part_is_this_computer_and_a_port`, `test_a_proxy_is_asked_for_no_plain_http_address_with_this_computers_name_in_its_user_part` (30) | `git archive b4a4064` with the test file over it: 29 failed (8 of the new addresses fetched or sent, 10 of the new hosts read as this computer, the whole-host test, and 10 proxy cases: the proxy was asked and its file was the download), 109 passed |
| #761 | fixed | `6cb8fa7`, and `37cda22` (its line in `tests/skips/windows.txt`, left out of the first) | `tests/test_install_review.py`: `test_a_version_whose_folders_no_one_may_open_or_change_is_removed_whole_and_nothing_outside_it` (3) | `git archive 1187a6d` with the test file over it: all 3 failed (the uninstall returned the app's folder as not removed; after the update and after Remove the version's folder was still there) |
| #848 | fixed | `ca6c75c` | `tests/test_backend.py`: `test_quitting_lets_work_that_is_no_install_end_with_the_window_closed_and_starts_none` (5), `test_every_quit_waits_for_work_that_is_no_install` (5), `test_a_restart_waits_for_work_that_is_no_install_and_says_which` (5), `test_work_that_is_no_install_and_has_ended_holds_no_quit_and_asks_nothing` (5), `test_the_requirement_and_the_window_say_what_else_quitting_finishes` | `git archive 1187a6d` with the test file over it: all 21 failed, 10 of them on the two properties the backend didn't have. With `be.quitAsks` and `be.finishing` read through `getattr` with a default, in the scratch copy alone: 16 failed, each on its own assertion (Quit didn't ask; `finish_installs` came back with the work still running; the restart didn't wait), 5 passed (work that has ended holds nothing, which was right) |
| #856 | fixed | `1e2944a` | `tests/test_install_review.py`: `test_a_download_that_cant_be_written_fails_at_once_as_this_computers_fault_and_not_the_connections` (7), `test_a_connection_that_breaks_is_still_tried_again_and_said_as_one` | `git archive ca6c75c` with the test file over it: the 7 failed ("download failed: [Errno 28] No space left on device; press Update again to resume"); the connection's test passed (it holds what was right) |

The checks before each commit: `tests/test_install_review.py` whole with `APPKATA_SKIPS=tier1` (819 passed at
#751, 896 at #752, 899 at #761, 907 at #856; about 6 minutes each, in the background), `tests/test_backend.py`
whole (216 passed at #848), the four document tests (26 passed; with `tests/test_docs_facts.py` 37, at #761
and #848), and the guard (nothing but `docs/relay-u12/`). Three runs more than the brief's list, for #848's
QML and its workers: `tests/test_dialog_contract.py -k takes_the_place` (16 passed), `tests/test_qml_slots.py`
(6 passed), and `-k "setup or repair or uninstall or msvcrt"` over the seven `tests/test_sandbox_*.py` files
that drive those slots (29 passed, 11 s). And one scratch run, not committed: the real `ConfirmDialog.qml`
asked "quit" with held work shows "Finished first: Demo (Uninstalling…), Sandbox support (Setting up…)", and
with an install beside it "Installing: … (Installing…)" on the line above.

**What each fix is**

1. #751: a `UnicodeError` is taken with http.client's `InvalidURL` as an address that can't be sent
    (`_UNSENDABLE`): `download()` fails at once with the message it has for an address that isn't valid, the
    `.exe` probe gives no bytes, the checksum file "couldn't be read". The remedy's first way (into `_BROKEN`)
    would have retried it three times and said "press Update again to resume"; its second (refuse in
    `_request`) can't see a redirect's or a proxy's name. The tests' `no_network` fixture now encodes a name
    before it refuses it, as the real lookup does: it hid the fault.
2. #752: `_loopback` matches the whole host part (`_ITSELF`): `localhost`, an IPv4 address, or an IPv6 one in
    brackets, then `:digits` or nothing. The remedy's second way ("the whole authority"), so nothing changes
    for `https:` addresses with a user part.
3. #761: `_remove_tree` gives the tree's folders back (`sandbox._give_folders_back`, #395's) and removes
    again, on Linux; the uninstall's loop over the record's folders calls it. Being in the one function, it
    also covers the version an update forgets, a kept version's Remove, the folder a swap set aside and a
    staging folder.
4. #848: `Backend._start_held(what, shown, work)` starts such work on its thread and keeps it in `_work`
    until it ends, under `_closing_lock`; `_installing_now` counts it, so `_close_then` and `finish_installs`
    wait for it. `quitAsks` (bool) and `finishing` (the list's texts) are new properties; `Main.qml`'s
    `requestQuit` reads `quitAsks`. Held: a threaded uninstall, `installMsvcrt`, `setupSandboxSupport`,
    `answerSandboxSetup`'s "Set up now", and (same class, same file, said in the commit)
    `repairSandboxSupport`.
5. #856: `_keeping(path)` around each of `download()`'s own writes in the retry `try` turns its `OSError`
    into `_NotKept`, which the retry doesn't catch. The partial file is closed by hand inside the mark.

**new**

1. `src/appkata_core/install.py`, `_request` (and urllib under it): a host name written in another script
    (`https://exämple.org/x`, not as `xn--…`) is never encoded as IDNA: its Host header is sent as Latin-1
    where that fits, and it fails where it doesn't. Since #751 that is said ("isn't a valid one ('exa☃mple.org'
    can't be encoded: …)"), but such an address is a valid one that AppKata doesn't download from. A
    feature (encode the host in `_request`) more than a fault; forges give `xn--` names.
2. `src/appkata_core/install.py:491`, `one_line`: a lone surrogate (`"\udcff"` in a release's JSON) passes
    through it into the install's error, the toast and the log line, where writing it as UTF-8 fails.
    Seen in #751's tests (the message holds it); the log's failure by reading, not run.
3. `src/appkata_core/install.py`, `download`: its file steps outside the retry `try` still leave as a raw
    `OSError`: removing another address's stale `.part` and `.part.json` before the first request,
    `os.remove(part)` on a 416, reading the part again for its SHA-256, removing the note at the end. The
    backend's catch-all then toasts "<App>: [Errno 13] …" and logs "crashed". #856's sibling.
4. `src/appkata_core/install.py`, `_remove_portable_windows` and `_remove_tree` on Windows: `shutil.rmtree`
    stops at a file with the read-only attribute, so an app (or its archive) that leaves one keeps its
    folder at uninstall: "Not removed: …". #761's sibling for Windows. By reading, not run.
5. `src/appkata/backend.py`, `_uninstall`: nothing refuses a second uninstall of an app while its first
    runs (two uninstallers), nor an install of it meanwhile: an uninstall is in no busy entry (#848 put it
    in a list of its own, which nothing but quitting reads). By reading.
6. `src/appkata/backend.py`, `importFrom` (an import's database writes and its sync) and `saveReview` with
    a push: daemon workers a quit still cuts, and Quit doesn't ask for them. R1.7.3 says "Quitting stops
    all background work", so these may be meant; listed for the choice.

**needs your eye**

1. `ca6c75c` (#848), R1.7.3's new sentence: "An uninstall that runs an uninstaller or a package manager
    (R15.8.2, R16.4.3), the install of the Visual C++ run-time (R15.18.3) and the sandbox's one-time setup
    or repair (R17.10) can't be stopped either: while one runs, Quit, Restart AppKata and Install ask the
    same question, which lists it under "Finished first", it runs to its end the same way, and no other is
    started in the meantime."
2. `ca6c75c` (#848), on screen: "Quit while installing?" is now asked while one of these runs with no
    install, under that same title and text; its list has a second line, "Finished first: Demo
    (Uninstalling…)", "Microsoft Visual C++ Run-time (Installing…)", "Sandbox support (Setting up…)" or
    "Sandbox support (Repairing…)". A new toast when a restart waits for one: "AppKata restarts as soon as
    the uninstall of Demo has finished." (also "the Visual C++ run-time's install", "the sandbox's setup",
    "the sandbox's repair"). While AppKata waits to quit or restart, a click that would start one of them
    does nothing and says nothing, as a click on Install does since #486.
3. `1e2944a` (#856), a new error of an install: "download failed: the file couldn't be written in <the
    downloads folder of the app> (No space left on device)", in place of "… [Errno 28] No space left on
    device; press Update again to resume" after 12 seconds.
4. `b4a4064` (#751), a new error of an install, where Python's own came out: "download failed: an address
    on the way to this file isn't a valid one ('a..b' can't be encoded: label empty); the file's own address
    is https://a..b/x". A path with a character that isn't ASCII and isn't written as percents is said the
    same way ("'GET /☃ HTTP/1.1' can't be encoded: …").
5. `1187a6d` (#752): nothing new on screen. A plain http address of this computer with an empty port or
    one that is no number (`http://127.0.0.1:/x`) is now refused as not https:, where it was an address
    that isn't valid.
6. `6cb8fa7` (#761): nothing new on screen; a folder that was named in "Not removed: …" is removed.

**needs a run**

1. CI's tier 1 and its Windows tests for the six commits. One new test skips on Windows
    (`test_a_version_whose_folders_…`, the Linux install layout: its line is in `tests/skips/windows.txt`);
    none skips in tier 1. If tier 1 runs as root, #761's three cases pass there whatever the code does
    (root opens a folder of mode 000), as #395's do.
2. The Windows VM's `--tests` run (`scripts/test-windows-vm.sh --tests`) must show, of
    `tests/test_install_review.py`: the 9 + 1 + 35 of #751 (the IDNA and Latin-1 codecs' own words are in
    the first test's pattern only as "can't be encoded: …"; the redirect test names "label empty"), #752's
    proxy cases (urllib on Windows reads the proxy from the environment before the registry, which the
    fixture relies on), and #856's 7 (`os.strerror` gives the reason on both systems). Of
    `tests/test_backend.py`: #848's 21, where the uninstall takes its thread by `OS == "windows"`.
3. #848, by hand on a desktop (no script does it): start a `.deb` or `.rpm` app's uninstall and, while the
    package manager's password prompt is open, choose Quit: the dialog must list "Finished first: <App>
    (Uninstalling…)"; confirmed, the window closes, the prompt stays, and AppKata exits once it is answered.
    On the Windows VM the same with an installer's uninstall (its UAC prompt) and with the Visual C++
    run-time's install.
4. #761, by hand or in a sandbox tier: an app run from its launcher that does `mkdir -p a/b; chmod 000 a`
    in its own version folder, then Uninstall: the notice has no "Not removed".

**guard**

Nothing: every changed file is U12's (only `docs/relay-u12/` is named, as expected). `tests/skips/windows.txt`
wasn't named either.

**Doubts**

1. #848: "Quit while installing?" is the title, and its text speaks of downloads and installs, when the only
    thing running is an uninstall or the sandbox's setup. I left both and added the list's line; another
    title for that case is a wording choice I didn't make.
2. #848: R5.8's table (`docs/requirements/R5-main-window.md:145`, not U12's file) still says the dialog shows
    "The installs that will stop": batch 2's *new* 3, now also short of "Finished first".
3. #848: an uninstall that runs on the main thread (a portable app's on Linux) is not held and needs no
    holding: no quit can come while it runs. `finish_installs` waits for held work without a limit, as for
    an install (batch 2's doubt 5): an uninstaller's UAC prompt nobody answers holds the exit.
4. #848: the dialog's line is proven by a string test and one scratch run of the real dialog, not by a
    committed test that opens it: the harness for that is in `tests/test_dialog_contract.py`, not U12's.
5. #761: `install.py` calls `sandbox._give_folders_back`, a private name of another module, since
    `sandbox.py` isn't U12's to give it a public one.
6. #761: the folders are given back wherever `_remove_tree` removes, so also in a staging folder of a
    failed unpack: an archive with a folder of mode 000 no longer leaves `<version>.new` behind. Meant, and
    said in the commit; no test of its own.
7. #751: the message names what couldn't be encoded by the codec's own object, which for a path is the
    whole request line ("'GET /☃ HTTP/1.1'"). Accurate, not pretty.
8. #752: `[::ffff:127.0.0.1]` counts as this computer, as it did (Python calls it loopback, and it
    connects there).
9. #856: after a full disk the partial file stays, as after any failure but a cancel, and takes its room
    until the next try or the app's next install. The message doesn't say so.

## Batch 5

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start.

**Files touched:** `src/appkata/backend.py`, `src/appkata_core/install.py`, `tests/test_backend.py`,
`tests/test_install_review.py`, `tests/test_windows.py` (a stand-in's assertion).

**Counts:** fixed 4 (#861's Windows proof unrun: *needs a run* 2), no defect 0, remedy changed 0 (#862's
remedy kept with its mark held elsewhere: *doubts* 1), set aside 0, still left 0, new 5.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #862 | fixed | `b6c20b9` | `tests/test_backend.py`: `test_nothing_else_is_begun_for_an_app_while_its_uninstall_runs_and_it_says_why` (14), `test_nothing_is_uninstalled_or_removed_of_an_app_while_its_install_runs_and_it_says_why` (10), `test_a_second_install_of_an_app_that_has_one_is_still_begun_by_nothing_and_says_nothing` (9), `test_an_uninstall_that_has_ended_holds_the_app_no_longer_however_it_ended` (11) | `git archive 04a74aa` with the test file over it: 35 failed, 9 passed (the second install, which was right). The 11 of the last test failed only at their line that reads the backend's new `_uninstalling`: they hold that the fix's mark is let go, which the code before had no need of |
| #860 | fixed | `3dfa053` | `tests/test_install_review.py`: `test_a_download_whose_own_file_cant_be_removed_or_read_fails_as_this_computers_fault_naming_it` (7), `test_a_cancelled_download_whose_file_cant_be_removed_is_still_a_cancel_and_the_log_says_what_stayed` (2), `test_no_step_of_a_download_on_its_own_files_brings_anything_but_an_install_error_out_of_it` (4) | `git archive b6c20b9` with the test file over it: all 13 failed, each on Python's own `PermissionError` or `OSError` out of `download()` |
| #859 | fixed | `8bed8b5` | `tests/test_install_review.py`: `test_one_line_gives_text_that_can_be_written_whatever_halves_of_characters_it_was_given` (5), `test_an_install_error_of_an_address_with_half_a_character_is_a_line_the_app_log_keeps` (6), `test_sync_stores_a_project_whose_name_holds_half_a_character` (5), and one assertion more in `test_no_address_brings_anything_but_an_install_error_out_of_a_request` (35) | `git archive 3dfa053` with the test file over it: 18 failed (the 5, the 6, the 5, and the two of the 35 whose address holds a half), 44 passed |
| #861 | fixed; unrun on Windows | `592f364`, and `7dd49e9` (a stand-in of `tests/test_windows.py`, left out of the first: *doubts* 6) | `tests/test_install_review.py`: `test_a_folder_holding_what_its_app_left_read_only_is_removed_whole_and_nothing_outside_it` (6), `test_a_read_only_file_that_still_cant_be_removed_stays_and_the_rest_of_the_tree_goes` | `git archive 8bed8b5` with the test file over it: 4 failed (the three with Windows' rule stood in, and the last), 3 passed (the same trees with no stand-in: on Linux nothing stops their removal; on Windows they are the proof) |

The checks before each commit: `tests/test_backend.py` whole with `APPKATA_SKIPS=tier1` (260 passed at #862);
`tests/test_install_review.py` whole (920 passed at #860, 936 at #859, about 6 minutes each, in the
background; at #861 with `tests/test_windows.py`: 1332 passed, 9 listed skips, 1 failed, see *doubts* 6;
`tests/test_windows.py` whole after `7dd49e9`: 390 passed, 9 listed skips); the four document tests (26
passed each time); and the guard (nothing but `docs/relay-u12/`). One run more than the brief's list, for
#862: `tests/test_sandbox_backend.py -k "install or uninstall or remove"` (16 passed), which drives the
slots that now ask `_taken`.

**What each fix is**

1. #862: `Backend._taken(url)` is the one question an action on an app asks before it starts: an uninstall
    of it runs (`_uninstalling`, a set marked on the main thread before the uninstall starts and cleared in
    the worker's `finally`, or at once when `_start_held` refuses because AppKata is quitting), or an install
    of it runs or waits (`_busy`). Asked by the `install` slot (before it makes a plan), `_install`,
    `_install_channel`, `_uninstall`, `removeSource` with its uninstall, and `removeVersion`.
2. #860: `download()` keeps its checks and its catch of `_NotKept`; the work is `_download()`, in which every
    step on a file is inside `_keeping(path, step)` (`"written"`, `"read"`, `"removed"`), and a removal goes
    through `_gone()` (a file already gone counts as removed). `_NotKept.said()` makes the message.
3. #859: `one_line` replaces every code point of the surrogate range (`_HALF`) with U+FFFD, before it takes
    the control characters out.
4. #861: on Windows `_remove_tree` calls `shutil.rmtree(long_path(path), onexc=_not_read_only)`: where
    `os.unlink` or `os.rmdir` got a `PermissionError`, the path (never a link or a junction) is made
    writable and removed again; every other error is taken as `ignore_errors` took it.
    `_remove_portable_windows` calls `_remove_tree` in place of its own `rmtree`.

Fixed in the commits, same functions (each said in its commit):
- `b6c20b9`: nothing refused an uninstall of an app whose install runs or waits. The window hides
    Uninstall then, but Remove Source's "Remove and uninstall", a plan's confirmation and Remove for a kept
    version reached `install.uninstall` and `remove_version` under the install.
- `3dfa053`: a cancelled download whose partial file or note couldn't be deleted came out as that
    `OSError`, not as `Cancelled`. It is a cancel; the log says which file stayed.
- `8bed8b5`: a menu entry's icon path holding half a character is left out of the entry (as one with a
    control character is); through `desktop_value` it would now have been written as another path.
- `592f364`: the removal of a stale staging folder (`<version>.new`) before a version is unpacked goes
    through `_remove_tree` too.

**new**

1. `src/appkata_core/sync.py:151`, `sync_app`: the forge's `description` is stored as it came (only the
    name and the summary go through `one_line`), so a description with half a character (`"\udcff"` in the
    forge's JSON) still ends the project's sync on `UnicodeEncodeError: surrogates not allowed`, logged as
    "an unexpected error". Seen: #859's sync test failed with it until its description was made plain. The
    README's text and a release's notes and file names go to the database the same way (`readme[:200000]`,
    `json.dumps` of the releases, which escapes them, so those are safe). #859's sibling, not U12's file.
2. `src/appkata/backend.py`, `removeSource(url, False)`: "Remove only" of a Source whose app is being
    installed or uninstalled deletes the Source under the worker, which then records an install of an app
    with no Source (or audits an uninstall of one). `_taken` is asked only where `removeSource` uninstalls.
    By reading. Whether Remove only should be refused then, or the install cancelled, is a choice.
3. `src/appkata/backend.py`, `openApp`: Open is not refused while the app's uninstall runs (the button
    stays). On Windows a program started then is one the uninstaller can't delete, or one deleted under it.
    #862's remedy says "the app's actions"; I held it to what installs, uninstalls or removes.
4. `src/appkata/qml/AppDetail.qml:310` and `AppRow.qml:128` (not U12's files): while an uninstall runs the
    app's Uninstall, Open and Update buttons stay as they are, since the row reads only `backend.busy`.
    A click is answered by the toast. Showing "Uninstalling…" on the row needs those files (and
    `Theme.busyLabel`), or an uninstall's entry in `busy` with a phase the three files know.
5. `src/appkata_core/install.py`, `_remove_path` (its `os.remove`), `windows.remove_shim` and
    `_remove_shortcut`: a single file with the read-only attribute (a kept version that is one file, a
    command link, a shortcut) is removed by `os.remove`, which Windows refuses the same way. `_remove_tree`
    covers folders only. By reading, not run; #861's class for what is no tree.

**needs your eye**

1. `b6c20b9` (#862), two new toasts and no requirement text (*doubts* 2): "Demo is being uninstalled.", for
    Uninstall, Install, Update, a version's Install or Remove, and Remove Source's "Remove and uninstall"
    pressed while the app's uninstall runs; and "Demo has an install running or waiting: cancel it, or wait
    for it to end.", for an uninstall or a version's Remove asked while its install runs or waits (reached
    from Remove Source and from a dialog left open; the app's own Uninstall button is hidden then).
2. `3dfa053` (#860), new errors of an install: "download failed: Tool.AppImage.part couldn't be removed from
    <the app's downloads folder> (Permission denied)", "… .part.json couldn't be removed from …", and
    "… .part couldn't be read in … (Input/output error)", in place of "[Errno 13] Permission denied: '…'"
    toasted as a crash. #856's "the file couldn't be written in …" is unchanged.
3. `3dfa053` (#860): the note that can't be removed **at the end** fails an install whose file is whole and
    in place (the finding's remedy, "say each"); the next try downloads it again. *doubts* 3.
4. `8bed8b5` (#859): a name, a summary, an address or a file name shown or stored through `one_line` has
    "�" (U+FFFD) where the release's text had half a character.
5. `592f364` (#861): nothing new on screen; on Windows a folder that was named in "Not removed: …" for a
    read-only file in it is removed.

**needs a run**

1. CI's tier 1 and its Windows tests for the six commits. No new test skips anywhere (none is added to
    `tests/skips/`): #861's run on both systems, the link in their tree made only where `os.name != "nt"`.
2. #861, the Windows VM's `--tests` run (`scripts/test-windows-vm.sh --tests`), which is its proof. Of
    `tests/test_install_review.py` it must show the 6 of
    `test_a_folder_holding_what_its_app_left_read_only_is_removed_whole_and_nothing_outside_it` passing
    (the three "as this system has it" are the read-only attribute itself: `os.chmod(…, 0o444)` sets it on
    a file, `0o555` on the empty folder), and `test_a_read_only_file_that_still_cant_be_removed_…`. They rest
    on three things about Python on Windows that nothing here ran: that `os.unlink` and `os.rmdir` take
    `dir_fd=None`, that `os.lstat` gives a read-only folder the mode `0o555`, and that `RemoveDirectory`
    refuses a read-only folder (if it doesn't, the stand-in is stricter than Windows and the tests still pass).
    To see the fault first: the same run on `8bed8b5` must fail the three "as this system has it".
3. #861 as the user meets it, on the Windows VM by hand: install a portable app from a `.zip`, set one of
    its files read-only (`attrib +R "<apps folder>\<app>\<version>\<a file>"`), Uninstall: the notice has no
    "Not removed", and the app's folder is gone.
4. #860 and #859 on the Windows VM's `--tests` run: #860's tests fake `os.remove`, `os.path.getsize` and
    `open` by path, compare `os.strerror`'s words on both systems, and its class test closes every file
    it opened before the next step (a file left open can't be removed on Windows, which would show there
    as an `InstallError` the test takes for a failed step: the count of those is only held to be 5 or
    more). #859's log test reads the App log's file back after closing its handler.
5. #862's tests are in `tests/test_backend.py`, which the Windows run skips whole (no PySide6): CI's tier 1
    is their only run besides this machine's.

**guard**

Nothing: every changed file is U12's (only `docs/relay-u12/` is named, as expected).

**Doubts**

1. #862, the remedy's words: "an uninstall takes the app's busy entry as an install does". The uninstall is
    not in `_busy`: that dictionary is the `busy` property the window draws rows from, and an entry there
    with a phase of its own would show a progress bar and a Cancel button (`AppRow.qml`, `AppDetail.qml`:
    "phase !== Installing"), be listed under "Installing:" in "Quit while installing?", and count for
    `installing`. Those QML files aren't U12's. The behaviour the remedy asks (the app's actions refused
    while it runs) is the same; what differs is *new* 4, that the row doesn't show it.
2. #862: no requirement says "one thing at a time for an app", and the rule now lives in the code and two
    toasts. It belongs in R4.7 or R4.8.1 (`docs/requirements/R4-installing-updating-and-uninstalling.md`,
    not U12's file; the record lists none). A sentence for R4.7: "While an app is being uninstalled, nothing
    else is started for it (an install, an update, a second uninstall, a version's removal), and AppKata says
    so; an app with an install running or waiting isn't uninstalled until that has ended or is cancelled."
3. #860, the note at the end: the remedy has every step said as a failure, so an install whose download is
    whole fails for a note that couldn't be deleted. Leaving the note and going on would end the install,
    and the next download of that file would meet the same note at its start, where it is said. I kept the
    remedy; the other way is a different behaviour, so not mine to take.
4. #860: a cancel that can't delete the partial file leaves it, and the next install of that file goes on
    from it. R4.8.3 says cancelling deletes it; the log's line is all that says it didn't.
5. #859's commit message says every message of `install.py` that shows a release's text goes through
    `one_line`. I checked the addresses' messages and the checksum file's name (the tests), not every
    message of the module: a release's text put into an error without `one_line` is still as it came.
    The backend's own log lines and toasts (`a['name']`, from the database) are one-lined at the sync.
6. #861's first commit, `592f364`, was made on a run in which `tests/test_windows.py` had one failure
    (`test_an_app_folder_an_uninstall_couldnt_remove_is_still_refused_…`): its stand-in for `shutil.rmtree`
    asserted `ignore_errors`, and I read the run's last lines after the commit was made. `7dd49e9` corrects
    the stand-in (it holds either form of the call); between the two commits that one test fails.
7. #861: `_not_read_only` takes the attribute off only where the refusal was a `PermissionError` from
    `os.unlink` or `os.rmdir`. A read-only folder Windows won't list is not helped (none that I know of:
    the attribute doesn't stop a listing).
8. #862: the mark is cleared in the worker's `finally`, before the worker's `_refresh` reaches the main
    thread: for that moment the list still shows the app as installed and an Uninstall pressed then starts
    one, which ends as "not installed". As before the fix, and only that moment wide.

## Batch 6 (the VM)

Fable 5.2, high effort. Nothing was taken over: the worktree was clean at the start. This batch had the
Windows 10 VM (`win10`: 22H2, UAC on, an administrator's elevation given without a prompt, the console
session's `limited` task with the filtered token) and built Setup here (`scripts/build-windows.sh`,
Inno Setup 6.7.1). Two Setups were run: "old", CI's `windows` artifact of `880af2d` (run 51512830840,
SHA-256 `7af2c10a…`, checked), and "new", built here; the last one, `6e6e9ebe…`, is built from `2010520`,
and the two commits after it change tests only.

**Files touched:** `src/appkata/backend.py`, `src/appkata_core/install.py`, `packaging/windows/appkata.iss`,
`docs/requirements/R2-apps-and-sources.md`, `docs/requirements/R15-windows.md`, `docs/build.md`,
`tests/test_backend.py`, `tests/test_windows.py`, `tests/test_install_review.py`.

**Counts:** fixed 2 (#638's Everyone case: batch 1's *new* 1; #671's same-session gap: batch 2's *new* 2,
with its remedy changed, see below), no defect 0, set aside 0, still left 0, new 5. Two tests-only commits
for what the VM's run of the suite showed.

| Finding | Outcome | Commit | Tests | Shown failing |
|---|---|---|---|---|
| #638 (Everyone) | fixed, way A | `3b7adff`, and `5b93d2d` (a test of `tests/test_windows.py`, left out of the first: *doubts* 1) | `tests/test_backend.py`: `test_restart_appkata_stays_open_for_its_setup_to_close_it_and_starts_nothing_meanwhile` (2), `test_a_setup_that_ends_with_appkata_still_open_installed_nothing_and_appkata_says_so` (8), `test_a_setup_that_installed_and_left_appkata_open_is_said_as_installed`, `test_a_setup_that_says_why_it_stopped_is_said_once_in_its_own_words` (2), `test_restart_appkata_keeps_a_setup_windows_couldnt_start[any other]`; the restart tests that ended at a quit now end at a setup that runs | `git archive 880af2d` with the test file over it, `-k "restart_appkata or setup or a_restart"`: 39 failed (the 13 new cases, and 26 cases of the tests changed to the new way: each waited for a setup that the code before had started and quit on) |
| #671 (same session) | fixed, remedy changed | `2010520` | `tests/test_backend.py`: `test_the_first_thing_the_setup_changes_is_the_file_windows_wont_replace_under_an_open_appkata`, and `test_the_setup_asks_before_it_changes_anything_whether_appkata_is_open_in_another_account` (its question is now `Open(Elsewhere)`) | `git archive 3b7adff` with the test file over it: both failed. The proof is the VM's (below): the Linux test only holds the script's order |
| #860 | its test corrected | `b56bc1d` | `test_a_cancelled_download_whose_file_cant_be_removed_is_still_a_cancel_and_the_log_says_what_stayed` (2) | the VM's run of the suite on `2010520`: both failed (the expected line had the path's backslashes single, Python writes them doubled) |

The checks before each commit: `tests/test_backend.py` whole with `APPKATA_SKIPS=tier1` (274 passed at
#638, 275 at #671), `tests/test_windows.py` whole (390 passed, 9 listed skips, at `5b93d2d`),
`tests/test_install_review.py` whole (943 passed, at `b56bc1d`), the four document tests with
`tests/test_docs_facts.py` (37 passed), and the guard (nothing but `docs/relay-u12/`).

**The facts, as the VM showed them**

1. **Restart Manager closes AppKata under `/VERYSILENT`** (the fact way A rests on): yes, in all four
    cases. Setup run unelevated in the console session with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART
    /RELAUNCH=1` over a running AppKata: Just me with the window open, Just me in the tray alone
    (`--tray`), Everyone (`/ALLUSERS`: Setup elevates itself, AppKata is not elevated) with the window,
    Everyone in the tray alone. Each time the log has "RestartManager found an application using one of
    our files: appkata.exe", "Shutting down applications using our files.", the old process is gone 6 to
    7 seconds later, Setup's first process ends with 0 only after the whole install, and the new AppKata
    runs.
2. **#593**: the AppKata that an unelevated Setup `/ALLUSERS /RELAUNCH=1` starts is **not elevated**
    (`TokenElevation` 0, a limited token); the one a Setup started with administrator rights starts
    (as `runas` did before `893dfa4`: a task `/rl HIGHEST` in the console) **is** (`TokenElevation` 1, the
    full token). The finding's claim and its fix, both run.
3. **A Setup whose Restart Manager pass fails** (AppKata's process suspended, so it can't answer):
    "Some applications could not be shut down.", "Defaulting to Abort for suppressed message box",
    exit code 5 after 25 seconds, **nothing changed** (1864 files). So batch 2's *new* 2 as it was
    written (a failed close, then `[InstallDelete]`) does not happen in a `/SUPPRESSMSGBOXES` Setup.
4. **A Setup told to leave AppKata open** (`/NOCLOSEAPPLICATIONS`; the wizard's "Do not close the
    applications" is the same road), old Setup, Just me: `[InstallDelete]` ran, "DeleteFile: The
    existing file appears to be in use (5)" four times, Abort, exit code 5, and **79 of 1864 files left**
    (74 of `_internal`'s 1859) under the AppKata still running. That is the gap.
5. **Nothing in `[Code]` can stop Setup after the pass.** A `Check:` on the `[InstallDelete]` line is
    asked once before the pass (for the list of files Restart Manager is given) and again when the line
    is reached; an exception raised in it is logged ("Exception message: Internal error: Expression
    error ...") and Setup goes on to the next entry (`RaiseException` in both calls, `Abort` in the
    first). The same in a `BeforeInstall:` of `[Files]`, for both: logged, and the file is installed
    all the same.
    `CurStepChanged(ssInstall)` does end Setup (`Abort` there: exit code 3, nothing changed) but runs
    before "Shutting down applications". `unins000.exe` is written before the first `[Files]` entry.

**What each fix is**

1. #638, way A. `restartSelf` goes through `_close_then`, so AppKata is closing (no install starts)
    from the button on. `_restart_self` starts a worker that calls `install.start_own_setup`, which now
    waits for the setup's first process (`shell_execute(wait=True, timeout=inf)`, `windows.py`
    untouched) with the download held open the whole time, and returns the exit code. AppKata doesn't
    quit: Setup's pass closes it. What comes back to an AppKata still open goes to `_setup_ended` on the
    main thread: a `SetupChanged` (forgotten, as before), an error starting it, 1223, or an exit code,
    which is toasted unless the setup said why itself (`setupStopped`, through the hand-over; the
    worker waits `SETUP_REASON_WAIT`, 3 seconds, for that). `_setup_runs` keeps a second Restart AppKata
    from starting a second setup.
2. #671, remedy changed. Neither way the progress file named: the `Check:` can't stop Setup (fact 5),
    and closing AppKata from `PrepareToInstall` would have Setup shut programs down by Restart Manager
    calls of its own and still check before the pass that matters. `appkata.exe` is now the first line
    of `[Files]`, alone (the wildcard line excludes it), and `_internal` is deleted by its `AfterInstall`
    (`DeleteOlder`) in place of `[InstallDelete]`. Windows replaces no running program's file, so an
    AppKata of that folder that is still open, in any session, stops Setup at the first file it would
    change. `OpenInAnotherAccount`'s WMI question became `Open(Elsewhere)`; `DeleteOlder` asks
    `Open(False)` for the user who chose "Skip this file" at Setup's box.

**The VM's runs of the fixes** (new Setup; "pressed" is a click on Restart AppKata in the app's details,
with AppKata's record made to say version 9.9.9's setup is downloaded: the file in
`<data>\updates\`, its SHA-256 and `NotSigned`)

1. Just me, Restart AppKata pressed: toast "Starting the AppKata setup: …", the App log's
    "run: …setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /RELAUNCH=1", AppKata closed
    by Setup, the new AppKata started 9 seconds after the press.
2. Everyone, pressed: the same with `/ALLUSERS`; the new AppKata started 11 seconds later, **not
    elevated**; the marker file put in `_internal` as "a file of an older version" gone, 1864 files.
    Run again on the last Setup (`6e6e9ebe…`): the same.
3. **The decline's road**, Just me and Everyone, pressed with a stand-in for the setup that ends with
    exit code 1 having closed nothing (a copy of `whoami.exe`, its SHA-256 and `Valid` in the record):
    AppKata stays open, the App log has "exit code 1" and 3 seconds later "AppKata's setup ended with
    exit code 1 and installed nothing", the toast is "The AppKata setup ended without installing the
    update (exit code 1). Restart AppKata to try again." (seen on the screen for Just me), the record
    still names the setup and Restart AppKata is still the button. **No prompt was declined**: with
    `ConsentPromptBehaviorAdmin` 0 there is none, and I did not change the VM's setting. What Inno
    Setup's first process ends with when its own UAC prompt is declined was not measured; the fix
    reads only that it ended with AppKata still open.
4. The same road with the real Setup: #671's refusal (run 6) ends Setup with 7 one second after the
    press, and the waiting AppKata says the setup's own reason once.
5. #326, pressed with a byte appended to the waiting setup: toast "The downloaded AppKata setup
    changed after AppKata checked it, so it wasn't run; update again.", AppKata open, the record back
    at 0.1.0 with no pending field, the file deleted. And with the stand-in's record saying
    `NotSigned` for a file Windows calls `Valid`: "…digital signature no longer checks as it did…",
    the same end. That run also shows `Get-AuthenticodeSignature` answering (`Valid`) for a file
    AppKata holds open shared for reading alone.
6. #671 with a second account: a temporary local account, its AppKata (`C:\Program Files\AppKata\appkata.exe
    --tray`) started by a scheduled task, so in session 0 while the console is session 1 (not signed in
    by RDP: no client here). The account, its task, its right to run tasks and its profile are removed
    again (the profile needed the VM restarted once).
    - Pressed in the console's AppKata: Setup's exit code 7, both AppKatas untouched (same process ids),
        1865 files (the 1864 and the marker), the App log "AppKata's setup installed nothing:
        other-account" then "ended with exit code 7, having said why", one toast: "AppKata is open in
        another account, so the update wasn't installed. …", Restart AppKata still shown.
    - By hand with no AppKata in the console (`… /ALLUSERS /RELAUNCH=1 /LOG`, unelevated): exit code 7,
        the log's "PrepareToInstall failed: AppKata is open in another account on this computer, …",
        and `appkata.exe --setup-stopped=other-account` running in the console, not elevated.
    - By hand, `/SILENT`: the Preparing to Install page shows the message, and a box with the same.
    - The other account's AppKata ended: the same command installs (exit 0) and starts the new AppKata.
7. #671's same-session gap, new Setup, AppKata open and `/NOCLOSEAPPLICATIONS`: Just me and Everyone,
    exit code 5, **1864 files and the marker still there**, `appkata.exe --version` exits 0 afterwards;
    the log's first "Dest filename" after `unins000.exe` is `appkata.exe`, in use. Without
    `/SUPPRESSMSGBOXES` (`/SILENT`): Setup's own box naming `C:\Program Files\AppKata\appkata.exe`,
    "Try again", "Skip this file (not recommended)", "Cancel installation". AppKata suspended: fact 3's
    end, nothing changed. AppKata closable: the update installs and the marker goes.
8. #861: `tests/test_install_review.py -k read_only` in the VM on `8bed8b5`'s `install.py`: 7 failed
    (the three "as this system has it" among them); on the current code the 6 and the 1 pass. By hand:
    ripgrep installed from its `.zip` through `install.install`, `attrib +R` on its `rg.exe` and on its
    `doc` folder, `install.uninstall`: nothing "not removed", folder and command link gone.
9. The tests the batches listed by name, `-v` in the VM: 130 passed, 6 skipped (a sandbox test the
    selection also took, a listed skip): #753's 1 MB file, #766's three, #751's 9 + 1 + 35, #752's 30 proxy
    cases, #856's 7 + 1, #860's 7 + 4, #859's 5 + 6 + 5, #861's 6 + 1.
10. `sh scripts/test-windows-vm.sh --tests --e2e` on `2010520`: the six real installs PASS; the suite
    3 failed, 3791 passed, 3678 skipped (the three: #860's test twice, and the test `5b93d2d` corrects).
    On the final code (`b56bc1d`, the last Setup): the six real installs PASS; the suite 3794 passed,
    3678 skipped, none failed; Setup's install for the current user, the start and the uninstall PASS.

**new**

1. `packaging/windows/appkata.iss`, `[Run]`: Setup starts AppKata again only when it has installed. A
    Setup that fails **after** its pass has closed AppKata (a file it can't write, a full disk) leaves
    AppKata closed with nothing said: #638's shape, for a failure instead of a decline. Not run. A
    `[Code]` step can't see the failure coming; `DeinitializeSetup` runs at every end and could start
    the installed AppKata with `--setup-stopped=<why>` when `/RELAUNCH=1` and the install didn't succeed.
2. `src/appkata/qml/AppDetail.qml:357` (not U12's file): for AppKata installed by its Windows setup the
    details say "AppKata updates itself like any portable app and keeps older versions for a quick
    rollback." It doesn't there: the setup replaces the one installed version. Seen on the VM's screen.
3. `scripts/test-windows-vm.sh`: no step runs AppKata's own update (an Everyone install, Restart
    AppKata, the refusals). This batch did it by hand, with a click at the button's place on the
    screen. A step needs a way to press the button without a person (for the owner, below).
4. Inno Setup's own: a Setup ended from outside while its "file in use" box is open leaves its
    `is-*.tmp` beside `appkata.exe` (4.4 MB), which no later Setup or uninstall removes. Seen once, of my
    own doing.
5. `src/appkata/backend.py`, `_restart_self`: while the setup runs AppKata is closing, so a click on
    Install or Update does nothing and says nothing for those seconds (as since #486), and after a
    setup that ended without installing, a queued install that was dropped at the press is not put back.

**needs your eye**

1. `3b7adff` (#638), R2.11.5: "AppKata doesn't quit for it: it stays open, starting no install, until
    the setup, once it is allowed to install, closes it just before it replaces its files (Windows'
    Restart Manager)."; "…starts it, and lets it go only when the setup has ended or has closed
    AppKata."; "A setup that ends with AppKata still open has installed nothing, whatever stopped it
    (for Everyone, its own UAC prompt declined; a failure of its own): AppKata stays open, says so
    with the setup's exit code, and the setup waits for the next restart."; and the other account's
    reason now reaches "the AppKata that waits for it".
    What the user sees: AppKata's window stays for the 6 to 10 seconds until Setup closes it, with the
    toast "Starting the AppKata setup: AppKata closes when it installs the update, and opens again.";
    for Everyone the UAC prompt now comes with AppKata still on screen. New toasts: "The AppKata setup
    ended without installing the update (exit code N). Restart AppKata to try again." (Just me), "…the
    update: Windows' prompt for it was declined, or the setup failed (exit code N). …" (Everyone), and
    "The AppKata setup has finished. Quit AppKata and open it again to use the new version." (exit code
    0 with AppKata still open, which I know no way to reach).
2. `2010520` (#671), R15.10's new line: "It deletes or replaces no file of an installed AppKata while
    that AppKata is open, in any account. It closes the one in its own session (Restart Manager). Then
    `appkata.exe` is the first file it replaces, which Windows refuses while an AppKata of that folder
    runs, and the older version's files it no longer has are deleted only after that: where an AppKata
    is still open, a silent setup ends with the installed version as it was (exit code 5), and one run
    by hand says the file is in use and offers to try again (R2.11.5)." R2.11.5 says the same in a
    sentence. `[InstallDelete]` is gone from the script; `docs/build.md` says why.

**needs a run** (what is still unproven)

1. A UAC prompt that is really declined (run 3 says what stood in for it).
2. SmartScreen's warning for a setup with the Mark of the Web (the 1223 branch): no file here has it.
3. #486 and #848 by hand on a desktop (batch 2's 4, batch 4's 3), #766's held file by hand (batch 3's
    3), #761 on Linux (batch 4's 4): not run. `tests/test_backend.py` is skipped whole on Windows, so
    #848's 21 and this batch's tests have CI's tier 1 as their only run besides this machine's.
4. CI's Windows build of the new `appkata.iss` (the Setup here was built by the same script).

**guard**

Nothing: every changed file is U12's (only `docs/relay-u12/` is named, as expected).

**Doubts**

1. `3b7adff` was committed on a run of `tests/test_backend.py` alone; it broke a test of
    `tests/test_windows.py` (#326's, which held the start to `wait=False`), which the VM's run showed
    and `5b93d2d` corrects. Between the two commits that one test fails.
2. The VM proofs of runs 1 to 7 were made on Setups built from the working tree before the two
    commits were split; the last Setup, built from `2010520`, differs from the one they ran on in a
    wider `except` in the worker and in comments, and runs 2 and 10 are on it.
3. Way A makes Restart Manager the only thing that closes AppKata for its own update. A user who has
    set nothing can't turn it off, but the close is Windows' end-of-session message to a Qt program:
    what AppKata does with it (it exits within 7 seconds, `aboutToQuit` and all) is Qt's, and no test
    here holds it. The VM runs are the proof, on Windows 10 22H2 alone.
4. The setup's exit code in the toast is Inno Setup's (1 to 8), which says little to a user. I kept it
    because it is the one fact AppKata has; the decline is named only as a maybe, for Everyone.
5. The 3 second wait for the setup's own reason: a `--setup-stopped` that takes longer to reach
    AppKata (a slow start of `appkata.exe`) gives two toasts, the exit code's and then the reason.
6. `DeleteOlder` deletes `_internal` whole once `appkata.exe` is replaced, as `[InstallDelete]` did:
    a Setup that then fails leaves an install without it, as before. With "Skip this file" chosen for
    `appkata.exe` and AppKata still open, the older files stay and the new ones are written over
    them where Windows lets them be: that user's choice at a box that says "not recommended".
7. The second account's AppKata ran in session 0, by a task, not in a desktop session of its own.
    Setup's question is about the session number alone, so I take it as the same; fast user switching
    itself was not run.
8. The claim `cr1-u12` was made on the VM by this worktree's runs (the claim's name is the checkout
    folder's) and is released at the end.
