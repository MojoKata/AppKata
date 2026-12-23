# Relay progress: CR1's unit U11, download filters on re2, and picking a release's file

3 batches cover the unit's 8 findings, taken from `docs/remediation/CR1-schedule.json` at
`upstream/master` 0711b0d, stacked on U10's branch `cr1-u10-everyone-folder`.
One agent at a time; the coordinator checks each batch before the next starts, and pushes.

## Batch 1

One finding, #249, fixed in one commit: `557d02e`.

**Files touched** (26): `src/appkata_core/assets.py`, `src/appkata_core/trustfile.py`,
`src/appkata_core/__init__.py`, `src/appkata/backend.py`, `pyproject.toml`, `packaging/versions.env`,
`packaging/windows/appkata.spec`, `packaging/licenses/SOURCES`, `packaging/licenses/re2.txt` (new),
`scripts/build-appimage.sh`, `scripts/build-windows.sh`, `scripts/python-standalone.sh`,
`scripts/test-windows-vm.sh`, `scripts/pins-newest.py`, `scripts/third_party_notices.py`,
`scripts/demo_data.py`, `docs/build.md`, `DEVELOP.md`, R1, R2 and R10, `tests/test_core.py`,
`tests/test_backend.py`, `tests/test_pins_newest.py`, `tests/test_pinned_inputs.py`,
`tests/test_third_party_notices.py`. Not `scripts/lib-tier1.sh`, which the record lists: see the doubts.

**Counts**: fixed 1, no defect 0, remedy changed 0, set aside 0, still left 0, new 1.

### #249: fixed, `557d02e`

Every Download filter is compiled and run in one place, `assets.name_filter`, on RE2 through
google-re2 1.1.20261208 (the RE2 project's own binding, the `re2` module).

- **The binding, picked and checked as far as this machine allows.** PyPI has wheels of it for
  Python 3.14 on both platforms. Linux: one module, statically built, that needs only `libc`, `libm`,
  `libpthread`, `libstdc++` and `libgcc_s` (glibc 2.17 and GLIBCXX 3.4.21 symbols), all in
  `packaging/appimage-host-libs.txt`; it loads on the release's Python 3.14.10 here. Windows: the
  module and `google_re2.libs\msvcp140-<hash>.dll`; it imports `python314.dll`, `VCRUNTIME140*.dll`,
  the UCRT and `dbghelp.dll`, read with `objdump`, not run. pyre2, the other candidate, falls back
  to Python's `re` for what RE2 refuses, which is the fault again. No wheel was missing, so no refine.
- **The pin**: `GOOGLE_RE2` in `packaging/versions.env`. `scripts/pins-newest.py --min-age 14`, run
  2026-12-23 UTC: `google-re2 | pypi | 1.1.20261208 (14 d) | 1.1.20261208 (14 d)`, exit 0.
- **The notices**: `packaging/licenses/re2.txt` was made by `refresh_re2` alone (RE2's tag
  2026-12-08, and Abseil 20250814.1 and pybind11 3.0.0 as its `MODULE.bazel` names them; the module's
  own symbols say `lts_20250814` and pybind11's internals v11). The three lines in
  `packaging/licenses/SOURCES` were appended by hand in the form `refresh` writes.

**Tests, and how each was shown failing**: the tree at `b29167f` exported with `git archive`, the
five test files as `557d02e` has them put over it, run there with the scratch environment below:
28 failed, 148 passed.

| Test | File | On the code before |
|---|---|---|
| `test_a_filter_with_nested_repetition_is_kept_and_ends_at_once_on_a_255_character_name` (the finding's two patterns) | `tests/test_core.py` | each timed out after 30 s (it runs the search in a process of its own, since `re` can't be stopped) |
| `test_the_largest_filter_re2_takes_still_ends_at_once` | `tests/test_core.py` | no `name_filter` |
| `test_a_filter_re2_does_not_take_is_ignored_in_a_trusts_file_with_a_parse_warning` (4 cases), `test_the_parse_warning_of_a_whole_file_names_the_filter_and_shows_a_long_one_cut` | `tests/test_core.py` | the filter was kept, or dropped with no warning |
| `test_every_download_filter_is_compiled_and_run_on_re2`, `test_every_example_filter_is_valid_re2_and_matches_what_it_matched` | `tests/test_core.py` | no `FilterError`, no `name_filter` |
| `test_no_pattern_from_outside_runs_on_pythons_re` (the class) | `tests/test_core.py` | named `assets.py:118`, `trustfile.py:79` and `backend.py:1437` |
| `test_source_settings_refuse_a_filter_that_isnt_valid_re2_and_save_stays_off` (3 cases) | `tests/test_backend.py` | a back-reference and a lookaround gave no `bad` |
| `test_every_module_appkata_imports_is_installed_at_a_pin_wherever_it_runs`, `test_appkatas_core_loads_on_the_standard_library_alone`, `test_demo_data_starts_itself_again_on_the_releases_python_when_this_one_lacks_re2` | `tests/test_pinned_inputs.py` | failed, each on its first claim |
| `test_every_package_installed_by_a_variable_is_in_the_inventory` (now reads every `name==$VAR`) | `tests/test_pins_newest.py` | google-re2 not in the inventory |
| the RE2 part, its section and its texts' version, in the existing tests | `tests/test_third_party_notices.py` | 10 failed |

`test_the_check_finds_a_pattern_from_outside` checks the class test's own scan and passes on both.

**The runs**: `/home/dev/kata/AppKata/.venv` has no google-re2 and nothing was installed into it. The
touched test files ran in a scratch environment,
`/tmp/claude-1000/s/813355550206/scratchpad/u11-batch-1/venv` (the release's Python 3.14.10,
google-re2 1.1.20261208 from its wheel, checked against PyPI's SHA-256, and the project
environment's packages by a `.pth` line): 176 passed. On `.venv` itself the same five files give 16
failures, each "No module named 're2'" where a filter runs. The four document checks pass on
`.venv`: 26 passed.

Both runs above are the ones made again after the coordinator's note, in this batch's own folder
(`scratchpad/u11-batch-1/`: `before/`, `venv/`, `before-run.log`, `after-run.log`). The first ones
used `scratchpad/old` and `scratchpad/venv-re2`; they gave the same failures. Still in the
scratchpad from before the note, all this batch's and none needed again: `old`, `tree`, `notices`,
`venv-re2`, `wheels`, `pypi`, `re2src`, `pyi`, `probe1.py`, `assets.keep` and three `run*.log` files.

### new

- **AppKata's code is started on a Python that isn't the release's** (R1.2: "the tests run
  AppKata's code on it too"): `scripts/tour-data.sh:17` and `scripts/test-layout.sh:17,27,28` (CI's
  tour job) and `scripts/test-windows-vm.sh:161-162` start `scripts/demo_data.py` with the system's
  `python3`; `scripts/test-channels.sh:29` starts `scripts/channels_e2e.py`, and
  `scripts/test-sandbox.sh:114,127,144,157` the `scripts/sandbox/*.py` runs, with a container's own.
  Case: any module the core imports from outside is missing there. It bit this fix (below).

### needs your eye

`557d02e` changes what the user sees and what four requirements say:

- **R2.6.4**, added: "A filter is RE2 syntax, and every filter runs on RE2, yours and one a Trust
  recommends (R10.3.1) alike: the time it takes grows only with the length of a file's name,
  whatever the filter is. A filter RE2 doesn't take isn't valid: one with a back-reference or a
  lookaround, which RE2 leaves out to keep that promise, and one too large for the 1 MiB of memory
  a filter may use."
- **R2.6.7**: "a filter that isn't valid RE2 syntax shows "Not valid RE2 syntax" with RE2's reason,
  and disables **Save**" (it said "an invalid regex disables **Save**"). The dialog's line was
  "Not a valid regular expression: ...".
- **R10.3.1**: the table says "a regex in RE2 syntax, in backticks"; the bullet says a filter that
  isn't valid there "is ignored, with a parse warning that gives the filter and RE2's reason". The
  warning is new: `Zettlr::Settings: the Download filter (linux) “(?<=linux-)x86_64” isn't valid RE2
  syntax (invalid perl operator: (?<=); it's ignored.` A filter over 80 characters is shown cut.
- **R1.6**: the AppImage "carries its Python, PySide6's Qt, RE2 (which runs download filters,
  R2.6.4) and the xcb-util libraries".
- **Filters that were valid and no longer are**: a back-reference, a lookaround, `\Z` (RE2 writes
  `\z`), possessive and atomic groups, `(?#...)` and `(?x)`. And `\w`, `\d`, `\s` and `\b` are ASCII
  in RE2 where Python's were Unicode. Every example in the requirements, the demo data, the tour and
  the tests is valid and matches what it matched (`test_every_example_filter_...`).

### needs a run

- CI on the push: tier 1, both builds, and the tour job, where `scripts/demo_data.py` starts itself
  again on `scripts/python-standalone.sh`'s Python for the first time (tried here only with a
  stand-in for that script).
- `scripts/build-appimage.sh`, then `scripts/test-appimage.sh`: the host libraries check and the
  start on Ubuntu 22.04.
- `scripts/build-windows.sh`, then `scripts/test-windows-vm.sh --tests --e2e`: that PyInstaller puts
  `google_re2.libs\msvcp140-<hash>.dll` where the module looks for it, and that the installed AppKata
  picks a file through a filter.
- `scripts/third_party_notices.py refresh` (the network and Docker): that the whole refresh gives
  `packaging/licenses/re2.txt` and `SOURCES` as committed.
- `scripts/test-sandbox.sh launcher` and `scripts/test-channels.sh`: unchanged scripts, on a Python
  made again with google-re2 and on a container's own without it.

### guard

- `packaging/licenses/re2.txt`: add it to U11's files.
- `scripts/demo_data.py` (a shared file): add it to U11's files.
- `src/appkata_core/__init__.py`: add it to U11's files.

### doubts

1. **`import re2` is inside `name_filter`, not at the top of `assets.py`.** At the top it broke
   every script under **new**: `install` imports `assets`, and the sandbox's launcher writer imports
   `install`, so CI's tour job and the sandbox and channel tiers would have ended in "No module named
   're2'". The files that start them are other units' (`tour-data.sh` U45, `test-layout.sh` U21),
   so they stay as they are. Nothing stands in for RE2: without the module a filter raises.
2. **`scripts/demo_data.py` starts itself again** on the release's Python when started on one with
   no `re2`, since its data has download filters. The plainer way is for `tour-data.sh` and
   `test-layout.sh` to start it on that Python, which this unit may not change.
3. **`scripts/lib-tier1.sh` is unchanged.** Tier 1 runs `python-standalone.sh`'s Python, which now
   has google-re2 itself, so the PySide6 folder needs neither the package nor a new name.
4. **The 1 MiB limit** (`assets.FILTER_MEMORY`) is this fix's, and R2.6.4 now says it. RE2's own
   default is 8 MiB, where the largest pattern takes about 80 ms a name, against 10 ms.
5. **The pin is 14 days old to the day** (published 2026-12-08 04:07 UTC). 1.1.20251105 also has
   Python 3.14 wheels for both platforms, should more age be wanted.
6. **The owner's `.venv` needs** `pip install google-re2==1.1.20261208` (`DEVELOP.md` has the line)
   before its filter tests pass.
7. **Batch 2's #479**: `assets.choose` still raises on a stored filter that isn't valid, now
   `FilterError` (a `ValueError`) where it was `re.error`.
8. **`SourceSettingsDialog.qml:111`** still says "A regular expression for the file name." It isn't
   in the unit's files.
9. **`versions.clean(regex)`** is the one pattern the class test lets through on `re`: no caller
   gives it one. R2.6.2's and R2.6.3's regexes, when built, are patterns from outside too.
10. **`packaging/licenses/msvc-runtime.txt`** is unchanged and names `msvcp140.dll` in general; the
    RE2 section of the Windows notices points to it for the wheel's renamed copy.
11. **The mutation baseline** of `assets.py` and `trustfile.py` is older than this change.

### The coordinator, after batch 1

Checked at `88bead6`: the transcript ran on Fable 5.2 throughout; the touched test files and the four document checks pass in batch 1's re2 environment (202). The guard's three files (`packaging/licenses/re2.txt`, `scripts/demo_data.py`, `src/appkata_core/__init__.py`) are added to U11's files on U06's branch, where every schedule change now goes. U10's branch merged in (`3a6a7dd`, clean); pushed; CI runs tier 1 and both builds.
The new fault is filed as #786 and goes to U21, after this unit. Doubts 1–2 (`import re2` inside `name_filter`; `demo_data.py`'s restart) stand until #786. Doubt 4 (the 1 MiB limit, in R2.6.4) and the needs-your-eye sentences go under Needs your eye. Doubt 5: the 14-day pin stands; the rule is "at least 14 days". Doubt 7: batches 2 and 3 run their tests in `/tmp/claude-1000/s/813355550206/scratchpad/u11-batch-1/venv` (it has google-re2), never by installing into the project's `.venv`. Doubt 8 is batch 2's (#479). Doubt 9 (`SourceSettingsDialog.qml`'s "a regular expression") is right as it stands: RE2's are regular expressions. The Windows bundle (doubt 6) is proven by CI's windows build and the Windows VM run at the unit's end.

## Batch 2

Three findings, each fixed in its own commit: #479 `b4fd4b4`, #145 `086b635`, #182 `f041428`.
Nothing uncommitted was found in the worktree at the start.

**Files touched** (10): `src/appkata/backend.py`, `src/appkata_core/assets.py`,
`src/appkata_core/transfer.py`, `src/appkata_core/trustfile.py`, R2, R4 and R11 (see **guard**),
`tests/test_backend.py`, `tests/test_core.py`, `tests/test_audit_log_explore.py`.

**Counts**: fixed 3, no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

### #479: fixed, `b4fd4b4`

The remedy's two halves, as the finding states them.

- **Nothing that keeps a filter keeps one that isn't valid.** The preview looks at the filter
  before it looks for release files, so Save is off for one whether or not there is a file to try it
  on (the finding's main route). `setSourceSettings` and `addSourceWith` check what they were sent
  (Save follows a preview made 250 ms after the last key): nothing is saved, or no Source is added,
  with a toast. `transfer.apply` adds the Source without each filter that isn't valid, for any
  platform, and gives each as a problem (Import's toast counts them, the App log has them).
- **One that is in the database all the same stops nothing.** `assets.choose` gives no file and the
  reason "the download filter isn't valid RE2 syntax", for that one app. Yours leaves the app with
  no file; a Trust's recommended one is passed over (`catalog.choose_with`, unchanged).
- `assets.filter_fault` is the one check all of them make, a Trust's file too (`trustfile.py`'s own
  copy of it is gone). Its answer is one line of 200 characters at most.

How it slipped past: a filter that isn't valid was only ever shown to the preview, of a Source that
has release files. No test saved one, typed one for a Source with no release, imported one, or
built the catalog on one.

**Tests, and how each was shown failing**: the tree at `a7511d6` exported with `git archive`, the
three test files as `b4fd4b4` has them put over it, run there: 24 failed, 155 passed.

| Test | File | On the code before |
|---|---|---|
| `test_the_preview_says_a_filter_isnt_valid_when_there_is_no_release_file_to_try_it_on` (a Source, and before it is added) | `tests/test_backend.py` | "No release files to try it on yet.", no `bad` |
| `test_source_settings_dont_save_a_filter_that_isnt_valid` (with and without release files) | `tests/test_backend.py` | no toast and the filter stored; with release files `reload()` raised `FilterError` |
| `test_add_source_adds_no_source_with_a_filter_that_isnt_valid` (with and without release files) | `tests/test_backend.py` | the same |
| `test_an_import_adds_a_source_without_its_filter_that_isnt_valid_and_says_so` (Import…, the sync, the reload, the next start) | `tests/test_backend.py` | the reload after the import never ended: the filter was stored |
| `test_a_filter_in_the_database_that_isnt_valid_leaves_its_one_app_with_no_file_and_stops_nothing` (unclosed, a back-reference, a number) | `tests/test_backend.py` | `reload()` raised `FilterError`, or `TypeError` for the number |
| `test_choosing_a_file_with_a_filter_that_isnt_valid_chooses_none_and_raises_nothing` (10 cases) | `tests/test_core.py` | `assets.choose` raised |
| `test_an_import_leaves_out_each_download_filter_that_isnt_valid_and_says_which` | `tests/test_audit_log_explore.py` | no problem given, every filter stored |
| `test_every_download_filter_is_compiled_and_run_on_re2` (changed: `choose` no longer raises; `filter_fault`'s answer is short and one line), `test_a_filter_with_nested_repetition_...` (the message's new name) | `tests/test_core.py` | failed on the message's old name |

### #145: fixed, `086b635`

R4.2's step 1, with the name it had at this commit: "The Source's asset filter (R2.6.4), if set. If
not, the filter a Trust recommends for the app (R10.3.1), unless it matches no file here." No code
changes. `test_r4_2s_first_step_is_the_filters_the_choice_takes_in_their_order`
(`tests/test_core.py`) holds the step to what `catalog.effective_source` and `catalog.choose_with`
do. Shown failing: the tree at `b4fd4b4` with `tests/test_core.py` as `086b635` has it, 1 failed
(the step names no R10.3.1), 58 passed.

### #182: fixed, `f041428`

The remedy's first wording, one name: R2.6.4's heading is "Download filter", and R4.2's step 1 says
"The Source's download filter (R2.6.4)". No id changes. `test_the_download_filter_has_one_name_wherever_it_is_read`
(`tests/test_core.py`): R2.6.4's heading, no "asset filter" in any requirement, the dialog's field,
an `AppKata.md`'s line and `choose`'s reason. Shown failing: the tree at `086b635` with
`tests/test_core.py` as `f041428` has it, 1 failed (R2.6.4 starts "**Asset filter.**"), 59 passed.

**The runs**, all in batch 1's environment (`scratchpad/u11-batch-1/venv`, left in place), nothing
installed anywhere: the three touched test files at `f041428`, 181 passed. The four document checks
and `tests/test_docs_facts.py` (the records' proof for #145 and #182) on the project's `.venv`:
33 passed. The guard passes (exit 0). This batch's scratch folder, `scratchpad/u11-batch-2`, is removed.

### new

- **The install plan lists and picks its files without the Source's download filter**:
  `src/appkata/backend.py:788` (`_plan` calls `assets.candidates`, which takes no filter), while the
  catalog and the install itself use it (`backend.py:1120`, `catalog.choose_with`). Case, run in a
  scratch test: a Source with the filter `\.tar\.gz$` and a release with an AppImage and a
  `.tar.gz`. The catalog's file is the `.tar.gz`; the plan's candidates are both, the AppImage
  chosen, nothing asked; the install then takes the `.tar.gz`. With a filter that matches nothing
  the catalog has no file and the plan still offers both with no error; the install ends in "no
  download for this computer". The install half is read from the code, not run.
- **An import file whose Source has settings of another shape still stops every reload**:
  `src/appkata_core/transfer.py:92` keeps a Source's `settings` that isn't an object (`[1]`, `"x"`,
  `5`) as the file gives it, and `catalog.build` raises `AttributeError` on it
  (`src/appkata_core/catalog.py:201` on, run in a scratch test): #479's end, by the next route. #321
  (U28) validates the import file's types entry by entry, and its list doesn't name `settings`. The
  filter keys are covered here: `asset_filters` that isn't an object is left out with a problem.

### needs your eye

`b4fd4b4` changes what the user sees and what two requirements say:

- **R2.6.4**, added: "A filter that isn't valid is never kept: the dialog doesn't save one
  (R2.6.7), and an import leaves it out (R11.2)."
- **R11.2**, added: "A Source's download filter that isn't valid (R2.6.4) is left out, and the App
  log (R14) says which."
- **The dialog**: for a Source with no release files yet, a filter that isn't valid now shows "Not
  valid RE2 syntax: ..." and Save is off, as R2.6.7 reads (it showed "No release files to try it on
  yet." with Save on).
- **Two toasts**, small interface: "Not saved: the download filter isn't valid RE2 syntax (missing
  ): ()." from Source settings, and "Not added: ..." from Add source, where no Source is added.
- **Import**: the Source is added without the filter. The toast is the one problems already have
  ("Imported 1 sources and 0 trusts; 1 problems (see the app log)"), and the App log's line is
  `import: https://github.com/example/demo: the download filter (linux-x86_64) “(” isn't valid RE2
  syntax (missing ): (); it's left out`. A filter over 80 characters is shown cut.
- **The preview's line under the field** says "the download filter matches nothing" (it said "the
  asset filter matches nothing").
- **RE2's reason is cut at 200 characters and kept to one line**, in the dialog, the toasts, the log
  and batch 1's parse warning of a Trust's file: RE2 quotes the part of the pattern it stopped at.

`086b635` changes what R4.2 says: step 1 as quoted above. `f041428` changes two names: R2.6.4's
heading and R4.2's step 1.

### needs a run

- CI on the push: tier 1 (the whole suite, `tests/test_backend.py` among it) and both builds.
- `scripts/test-windows-vm.sh --tests`: `tests/test_core.py` and `tests/test_audit_log_explore.py`
  on Windows (`tests/test_backend.py` is skipped there).
- The dialog on screen, which no test here drives: Source settings of a Source with no release
  yet, a filter typed that isn't valid, Save off; and Add source with one, which closes and toasts.

### guard

- `docs/requirements/R11-settings.md` (a shared file): add it to U11's files.

### doubts

1. **The import adds the Source and leaves its filter out; it doesn't skip the Source.** The remedy
   says "refuse an invalid filter", the record "skips and reports one": read as the filter. It is
   what a Trust's file does with one (R10.3.1), and a filter for another platform would otherwise
   cost the Source. Skipping the Source is one line's change in `transfer.apply`.
2. **`choose`'s reason is "the download filter isn't valid RE2 syntax"**, where the record's proof
   quotes "the asset filter is not a valid regular expression": written before #249 made it RE2 and
   #182 made it one name. The catalog drops the reason: such an app only shows no download.
3. **The other reason was renamed in #479's commit** ("the download filter matches nothing"), which
   #182's record leaves outside its remedy: it is the line the dialog shows under a field named
   Download filter, in the function #479 changes. `docs/hardening/mutation/survivors/install.json`
   still quotes the old line (a baseline older than this unit, as batch 1's doubt 11).
4. **R11.2 gains a sentence**, in a shared file that U28's findings (#321, #448, #472, #646, #647)
   rewrite later.
5. **`trustfile.py` changes with no change in what it does** but the cut reason: its `_filter_fault`
   became `assets.filter_fault`.
6. **`assets.name_filter` gives `FilterError("not text")`** for a filter that isn't a string (a
   number in a hand-edited database or an import file): RE2's binding raised `TypeError` there.
7. **Add source closes when the Source isn't added**: `AddSourceDialog.qml` closes on Add whatever
   the backend answers, and the toast is all that says it. The file isn't the unit's.
8. **"asset filter" is still in two comments**: `src/appkata_core/catalog.py:422` (a docstring) and
   `scripts/windows_e2e.py:34`. Neither is the unit's file, and no user reads them.
9. **#126 (U15) rewords the same step of R4.2**: its "only the user's own filter can leave an app
   with no file" meets this batch's "unless it matches no file here".
10. **An import file's empty or null `asset_filters`** is dropped with no problem line, as
    `_clean_source_settings` drops an empty one: there is no filter in it to report.

### The coordinator, after batch 2

Checked at `91354fa`: the transcript ran on Fable 5.2 throughout; the guard names only files already added or being added to U11's (`docs/requirements/R11-settings.md` joins them, on U06's branch); the touched test files and the four document checks pass in batch 1's venv (207). Pushed; CI runs tier 1.
New 1 is filed as #788 (Med) and joins batch 3: it is the same picking of a release's file as #301–#303 and #333, so take it with them, through one function for the plan, the catalog and the install. New 2 is filed as #789 and goes to U28, beside #321. Doubts 1–5 stand as written: the import keeps the Source and drops the filter; the reasons' new words; the preview's earlier check; the sentences in R11.2 and R2.6.4; all go under Needs your eye. Doubt 3's mutation survivor line is settled when the unit's review asks for it. Doubt 6 (Add source closes on a refused Source) is not filed: the toast says it, as for every refusal there.

## Batch 3

Five findings, each fixed in its own commit: #301 `0776833`, #302 `96df591`, #303 `d8cf030`,
#333 `449310b`, #788 `be430b8`. Nothing uncommitted was found in the worktree at the start.

**Files touched** (8): `src/appkata_core/assets.py`, `src/appkata_core/install.py`,
`src/appkata_core/catalog.py` (see **guard**), `src/appkata/backend.py`, R4, `tests/test_core.py`,
`tests/test_install_review.py`, `tests/test_backend.py`.

**Counts**: fixed 5, no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

Each "before" below is the earlier commit's tree exported with `git archive`, the touched test
files as the fix's commit has them put over it, and those files run there whole.

### #301: fixed, `0776833`

`win` and `mac` name a platform only as a word of the file's name: no letter before and none
after, and a capital after a small letter starts a word too (`ToolWin64`, `macOS`). The words are
win, windows and winx (`winx64`); mac, macos and macosx. `darwin`, `osx`, `linux` and the
extensions are read as they were. On Windows, `tool_darwin_amd64.zip` beside
`tool_windows_amd64.zip` now gives the Windows file, and `emacs-29.4-x86_64.tar.gz` is a download.

How it slipped past: every test of a choice gave one platform's files, or files that say their
platform by extension; none chose for Windows from a release with a macOS file beside it.

Tests (`tests/test_core.py`), on the tree at `9e77f42`: 25 failed, 81 passed.

| Test | On the code before |
|---|---|
| `test_each_platform_gets_its_own_file_of_a_release_that_has_all_three` (7 releases, both orders) | the finding's two and a third chose the darwin zip on Windows; the camel-case and extension rows pass on both |
| `test_a_platforms_word_inside_another_word_names_no_platform` (17 names: the class) | all 17: darwin was Windows too; twin, wine, rewind were Windows; emacs, machine, macro, stomach were macOS |
| `test_a_file_with_mac_inside_a_word_of_its_name_is_still_chosen` (3) | no download |
| `test_a_platforms_word_names_it_wherever_it_is_a_word_of_the_file_name` (19 words) | `darwin` and `Darwin` named Windows too; the other 17 pass on both: what the fix must keep |

### #302: fixed, `96df591`

Another CPU's name is a word where no letter or digit is beside it, so `_` ends one as `-` and `.`
do. `mips` takes its longer names (mipsel, mipsle, mips64, mips64el, mips64le, mips64r6el). Two
more of the same kind, in the same two patterns, fixed in the commit and said there: `ppc64el`,
Debian's spelling of ppc64le, was no other CPU in any form (`codium_1.126_ppc64el.deb`, in the demo
catalog); and iOS was `\bios\b`, so `tool_ios.zip` was offered to Windows.

How it slipped past: no test named a file for another CPU but arm64 and one win32 after a hyphen.

Tests (`tests/test_core.py`), on the tree at `0776833`: 51 failed, 136 passed.

| Test | On the code before |
|---|---|
| `test_a_file_named_for_another_cpu_is_passed_over_whatever_separates_its_name` (22 names × `_`, `-`, `.`: the class) | 36 failed: all 22 after `_`, and ppc64el and the six longer mips names after `-` and `.` too |
| `test_the_findings_own_names_are_no_download_for_an_x86_64_computer` (13) | each was chosen |
| `test_the_other_cpus_are_the_ones_r4_2_lists` | R4.2 had no such sentence |
| `test_a_cpus_name_inside_another_word_passes_no_file_over` | `tool_ios.zip` was chosen on Windows |

### #303: fixed, `d8cf030`

A side file is told by what it is: by its extension, as before; by debug, debuginfo, debugsource,
dbgsym, symbols, src, source or sources as a word of the name after its first, between `-`, `_`
or `.`; or as an archive named for nothing else (`source.zip`, `source-code.zip`,
`symbols-1.2.tar.gz`). `checksums?` and `^sha\d+sums?` are gone. R4.2 states the rule. All 2087
file names of the demo catalog's releases are told apart as they were (a scratch run of the old
pattern against the new).

How it slipped past: the tests of side files gave side files; none gave an app whose own name
holds one of the words.

Tests (`tests/test_core.py`), on the tree at `96df591`: 13 failed, 207 passed.

| Test | On the code before |
|---|---|
| `test_an_app_whose_own_name_holds_a_side_files_word_gets_its_download` (11 words: the class) | 10 failed, every word but `src` |
| `test_the_findings_own_apps_get_their_downloads_and_real_side_files_stay_passed_over` | sourcegit had no download |
| `test_an_archive_named_for_nothing_but_the_source_or_the_symbols_is_a_side_file` (12) | `src.zip` was chosen before the installer on Windows; the other 11 pass on both |
| `test_r4_2_says_which_files_are_side_files` | R4.2 had no such sentence |
| `test_a_side_file_is_never_the_download_by_a_word_of_its_name_after_the_first` (8 words) | passes on both: what the fix must keep |

### #333: fixed, `449310b`

- **The choice**: with a filter, a native package of another family is one this computer can
  install only where both of that family's tools are on it (`assets.tools_missing`: dpkg-deb and
  apt-get; rpm and dnf). Without them: "no download for Linux x86_64".
- **The install**: asks the same before the download, and raises an `InstallError` that names what
  is missing. The name read checks the exit code and the name, and stops with the tool's last line
  before the package manager is asked for anything, so no record is kept with no package.

How it slipped past: the one test of a filter that picks another family's package asked that it be
chosen, and the tests that install a package (#327) do it where its tools are.

Tests, on the tree at `d8cf030`: 21 failed, 844 passed (`tests/test_core.py` and
`tests/test_install_review.py`, 4 min 45 s).

| Test | File | On the code before |
|---|---|---|
| `test_a_filter_chooses_another_familys_package_only_where_its_tools_are` (4) | `tests/test_core.py` | failed at its `tools` fixture: `assets` asked nothing of the computer |
| `test_a_native_package_needs_its_reader_and_its_package_manager` | `tests/test_core.py` | the same |
| `test_a_package_this_computer_has_no_tools_for_is_refused_before_it_is_downloaded` (6) | `tests/test_install_review.py` | nothing refused it: the download was asked for (the test's stand-in for it fetches nothing, and the install went on to read the file) |
| `test_a_package_whose_name_cant_be_read_is_never_handed_to_the_package_manager` (8) | `tests/test_install_review.py` | no `InstallError`: the package manager was run and a record kept |
| `test_choose_native_and_filters`, `test_r4_2s_first_step_is_the_filters_the_choice_takes_in_their_order` (changed: they take the `tools` fixture) | `tests/test_core.py` | failed at the fixture only; what they assert held before |

The two tests of `tests/test_install_review.py` got their ids after that run; nothing else in them
changed.

### #788: fixed, `be430b8`

One list for the catalog, the plan and the install. `assets.offered` is the one place a filter
narrows a release's files and widens the formats; `choose` and `candidates` both start there.
`catalog.offered_with` is that list with the Source's filter, and the one place a Trust's filter
that leaves nothing is ignored; `choose_with` (the catalog, the install) and the new
`candidates_with` (the plan) read it. `Backend._plan` asks `candidates_with`.

How it slipped past: no test of a plan set a filter, and the plan's reader had no way to take one.

Tests, on the tree at `449310b`: 55 failed, 333 passed (`tests/test_core.py` and
`tests/test_backend.py`).

| Test | File | On the code before |
|---|---|---|
| `test_the_install_plan_shows_what_the_download_filter_leaves_and_the_install_takes_that_file` (the catalog, `_plan`, `planFor`, the install) | `tests/test_backend.py` | the plan had the AppImage and the `.tar.gz`, the AppImage first |
| `test_a_download_filter_that_matches_nothing_gives_the_plan_no_file_as_it_gives_the_catalog_and_the_install` | `tests/test_backend.py` | the plan had both files and no error |
| `test_the_install_plans_files_and_the_installs_file_come_from_one_list` (13 filters × 4 platforms: the class) | `tests/test_core.py` | no `catalog.candidates_with` |
| `test_the_plans_cards_with_a_filter_of_yours_and_with_one_a_trust_recommends` | `tests/test_core.py` | the same |

**The runs**, all in batch 1's environment (`scratchpad/u11-batch-1/venv`, left in place as the
coordinator said), nothing installed anywhere. At `be430b8`: `tests/test_core.py`,
`tests/test_backend.py`, `tests/test_install_review.py` and `tests/test_audit_log_explore.py`
whole, 1041 passed (5 min 4 s). The four document checks and `tests/test_docs_facts.py` on the project's `.venv`:
33 passed. The guard passes (exit 0). This batch's scratch folder, `scratchpad/u11-batch-3`, is
removed.

### new

- **Go's names for another CPU are no other CPU's**: `386`, a bare `arm`, and `armv6`
  (`src/appkata_core/assets.py:22`, `OTHER_ARCH`, and R4.2's list). Case, run:
  `tool_1.0_linux_386.tar.gz`, `tool_1.0_linux_arm.tar.gz` and `tool_linux_armv6.tar.gz` are each
  chosen for an x86_64 Linux computer when the release has no amd64 file; with one, that one wins
  by its score. It is #302's fault for names R4.2 doesn't list, so the fix adds to R4.2's list.
- **Of a release's two `.exe` files, the installer's card installs the portable file**:
  `src/appkata/backend.py:1120` and `src/appkata_core/catalog.py:279` prefer by the card's kind
  alone, and both cards' kind is `exe`. Case: `tool-1.0-portable.exe`, `tool-1.0-setup.exe` and
  `tool-1.0-x64.msi` on Windows. The plan has a card for each of the three (run);
  `choose(..., prefer="exe")` gives `tool-1.0-portable.exe` (run), so picking the setup card
  downloads the portable file, and the install runs it as the installer the card's `exeKind` says
  (read, not run). #788's kind of fault by another route: the test of the class holds a card's
  kind to the first card of that kind, which is what the code does.

### needs your eye

`0776833` (#301) changes which file is chosen, and no requirement's text:

- On Windows, a release's Windows file where its macOS file was taken; on Linux and Windows, a
  file with `mac` inside a word of its name (`emacs`, `machine`, `macro`), which was passed over.
- A name that runs `win` or `mac` into another word in small letters (`toolwin.zip`,
  `appmac.zip`) no longer says its platform: it can't be told from `darwin` or `stomach`.

`96df591` (#302) changes what R4.2 says:

- **R4.2**, step 3: "A file named for another architecture is passed over, unless its name also
  gives this computer's: `aarch64`, `arm64` or `armv8` anywhere in the name; `i386` to `i686`, a
  32-bit `x86` or `win32`, `armhf`, `armv7`, `armel`, `ppc64le` or `ppc64el`, `s390x`, `riscv64`,
  `loong64`, and `mips` with its longer names (`mips64el`), each as a word of the name, with no
  letter or digit beside it (`foo_1.0_i386.deb`)." New in it: `ppc64el`, the longer mips names,
  and where each name is looked for.

`d8cf030` (#303) adds a paragraph to R4.2, after its three steps:

- "A release's side files are never the download, with a filter or without one: a checksum, a
  signature or a list, by its extension (`.sha256`, `.asc`, `.sig`, `.txt`, `.json`, `.yml`,
  `.zsync`, `.blockmap`, `.pdb` and the like), and debug symbols or the source code, by a word of
  the file's name after its first, between `-`, `_` or `.`: `debug`, `debuginfo`, `debugsource`,
  `dbgsym`, `symbols`, `src`, `source` or `sources` (`name-debug.AppImage`, `name-1.0-src.zip`),
  or by an archive named for nothing else (`source.zip`, `symbols-1.2.tar.gz`). An app whose own
  name holds such a word (`sourcegit`, `Debugtron`, `symbols-viewer`) is chosen like any other."

`449310b` (#333) changes what the user sees, small interface, and no requirement's text (doubt 5):

- A filter that picks another family's package where its tools aren't: "No download for Linux
  x86_64", in the catalog and in the filter's preview.
- Two errors of an install, as toasts: "a .rpm package can't be installed on this computer: it has
  no rpm and no dnf; nothing was installed", before the download; and "rpm couldn't read the
  package's name from demo-1.0-1.noarch.rpm: error: not a package; nothing was installed" (the
  tool's last line, cut at 200 characters).

`be430b8` (#788) changes what the install dialog shows, and no requirement's text (R4.9 sends to
R4.2, whose first step is the filter): with a download filter, yours or a Trust's, a card only
for the files the filter leaves, the first of them preselected; and "no download for Linux
x86_64 in 1.0" where it leaves none.

### needs a run

- CI on the push: tier 1 (the whole suite) and both builds.
- `scripts/test-windows-vm.sh --tests --e2e`: `tests/test_core.py` and `tests/test_windows.py` on
  Windows, where the choice for Windows is the one that runs, and `scripts/windows_e2e.py`, which
  chooses its files with `choose`.
- `scripts/test-channels.sh`: `scripts/channels_e2e.py` installs a release's `.deb` through
  `install.install`, so the name read's new check runs on the real `dpkg-deb`.
- The dialog on screen, which no test here drives: Install on a Source whose download filter
  leaves one of a release's two kinds of file.

### guard

- `src/appkata_core/catalog.py` (a shared file): add it to U11's files. `choose_with` is there, and
  #788 names it.

### doubts

1. **#301's words are wider than the remedy's pattern in two ways**: a capital after a small
   letter starts a word (`ToolWin64`, `ToolMac`: names that said their platform before and would
   not under the remedy's `(?<![a-z])`), and `winx` (`mysql-9.0-winx64.zip`).
2. **R4.2 never says that a file named for another platform is passed over**, or which words name
   one. The gap is older than this batch and #301's record lists no requirement, so no sentence
   was written.
3. **#302 rewrote R4.2's sentence**, which its record doesn't list (R4 is in the unit's files):
   ppc64el had to be said, and the sentence now says where each name is looked for.
4. **#303's third rule is mine, not the remedy's**: an archive named for nothing but the source or
   the symbols. Without it `source.zip`, which `^source` passed over, would be chosen before the
   installer on Windows. And the extensions can't decide anything: a file with one of them has no
   installable extension, so it was never a candidate. They stay as the remedy says, and R4.2's
   "by its extension" is true of what happens.
5. **#333 has no requirement sentence.** The rule is in the code alone: with a filter, a package
   of another family only where its two tools are. R2.6.4 doesn't say that a filter widens the
   formats at all, and `.rpm` is unsupported (R1.1, #114), so a sentence would describe what the
   requirements leave out. If one is wanted, R2.6.4: "A filter chooses among the files this
   computer can install: it brings in no package of another family unless that family's tools are
   installed."
6. **On a Debian-family computer that has both `rpm` and `dnf`**, the filter `\.rpm$` still
   chooses the `.rpm`, and dnf installs it: the remedy's "plus those whose tool exists".
7. **#333 asks for the package manager too** (`apt-get`, `dnf`), where the remedy names the name
   read: without it the dry run ends in the same `FileNotFoundError`.
8. **`assets.choose` now looks at the computer** (`shutil.which`) when a filter is set on Linux.
   A test that chooses a `.deb` or `.rpm` by a filter must say which tools there are, as
   `tests/test_core.py`'s `tools` fixture does. A search of `tests/` and `scripts/` found no other.
9. **The Add source dialog's first preview** (`src/appkata/backend.py:1333`) chooses with no
   filter, so for an address a Trust lists with a recommended filter it can name another file than
   the catalog will. Read, not run; the filter field's own preview does apply the Trust's.
10. **`tests/test_install_review.py` takes 4 min 40 s whole** on this machine.
11. **The mutation baseline** of `assets.py`, `catalog.py` and `install.py` is older than these
    changes, as batch 1's doubt 11.

### The coordinator, after batch 3

Checked at `7881a12`: the transcript ran on Fable 5.2 throughout; the guard's one file (`src/appkata_core/catalog.py`, shared) is added to U11's files on U06's branch. The touched test files, `tests/test_backend.py` and the four document checks pass in batch 1's venv (1054).
The two new faults are filed as #791 and #792 and make batch 4: they are in this unit's own files and its own subject. Take #792 first (Med). Doubts 1–7 stand as written. Doubt 1: no R2.6.4 sentence for #333, since `.rpm` isn't supported and R1.1 says so. Doubts 3–5 (R4.2's rewrite, `ppc64el` and `\bios\b`, the `source.zip` rule, #301's wider words) go under Needs your eye. The Windows VM run and the install dialog on screen are made once at the unit's end; `scripts/test-channels.sh` now runs in CI.

## Batch 4

Two findings, each fixed in its own commit: #792 `635aae0`, #791 `6d236e4`. Nothing uncommitted
was found in the worktree at the start. Neither has a record in the schedule: its files and proof
are the issue's.

**Files touched** (8): `src/appkata_core/assets.py`, `src/appkata_core/catalog.py`,
`src/appkata/backend.py`, `src/appkata/qml/InstallDialog.qml` (see **guard**), R4,
`tests/test_core.py`, `tests/test_backend.py`, `tests/test_dialog_contract.py` (see **guard**).

**Counts**: fixed 2, no defect 0, remedy changed 0, set aside 0, still left 0, new 2.

Each "before" below is the earlier commit's tree exported with `git archive`, the touched test
files as the fix's commit has them put over it, and those files run there whole.

### #792: fixed, `635aae0`

The remedy as stated: the install takes the file of the card that was picked, by its name.

- **The dialog sends the card's file** (`file: c.name`, one line of `InstallDialog.qml`). Nothing
  else it sends tells a release's two `.exe` cards apart: both have the kind `exe`.
- **`assets.best` takes it as `picked`**: that file when the release has it; else, in another
  release, the best file of the same card (`assets.same_card`: one kind, where a portable `.exe`
  and an installer `.exe` are two); else the preferred one. A kind alone, with no file named,
  chooses as it did. The install, the catalog (`catalog.py:279`, the finding's other line) and the
  card the dialog opens on all read it.
- **It is saved** with the answer (`file`, a new key of `app_settings.install`), and written again
  after each install, so an update takes the later release's file of the card that was installed.
- **What the answer says an `.exe` is goes with its card's file only** (`assets.exe_kind_saved`).
  It was read for whichever `.exe` was chosen. The finding's other half, in the same two lines:
  where a later release lacked the installed card's file, the other `.exe` was taken and run as
  what the first one was.

How it slipped past: every test of an install's choice had one card of each kind, and #788's test
of the class held a card to the first card of its kind, which is what the code did.

Tests, on the tree at `8447595`: 71 failed, 392 passed (`tests/test_core.py`,
`tests/test_backend.py`, `tests/test_dialog_contract.py`).

| Test | File | On the code before |
|---|---|---|
| `test_installing_a_card_of_the_plan_downloads_that_cards_file_and_the_update_after_it_too` (the three cards of the finding's release, on a Backend made a Windows computer: the dialog's answer, the install, the catalog, the next start, the dialog opened again, the update) | `tests/test_backend.py` | the installer's card: the install was handed `tool-1.0-portable.exe` as `inno`, the finding itself; the other two were handed their file and failed where no `file` is saved |
| `test_an_update_whose_release_lacks_the_installed_cards_file_takes_the_preferred_one_as_what_it_is` | `tests/test_backend.py` | no `file` saved; with that line taken out (a scratch run), the catalog and the install gave `tool-1.1-portable.exe` as `inno`, a system package |
| `test_the_install_dialog_sends_the_file_of_the_card_that_is_chosen` (3 cards, the real dialog) | `tests/test_dialog_contract.py` | the dialog sent no `file` |
| `test_the_install_plans_files_and_the_installs_file_come_from_one_list` (#788's, 13 filters × 4 platforms: now the class, every card of every plan installed by its file, here and in the next release) | `tests/test_core.py` | all 52: `choose_with` took no `picked` |
| `test_each_card_of_a_release_with_a_portable_and_an_installer_exe_installs_its_own_file`, `test_an_update_takes_the_later_releases_file_of_the_card_that_was_installed` (9), `test_what_the_saved_answer_says_an_exe_is_goes_with_its_cards_file_alone` | `tests/test_core.py` | no `picked`, no `exe_kind_saved` |
| `test_r4_9_says_that_a_picked_card_installs_its_own_file_and_what_an_update_takes` | `tests/test_core.py` | R4.9 had no such sentence |
| `test_every_card_of_a_linux_plan_installs_its_own_file` | `tests/test_backend.py` | passes on both: on Linux no two cards share a kind |

Most of the core tests fail on the earlier code for the argument they pass, not for a wrong file:
the earlier code had no way to be told which card. The first backend test is the one that shows the
fault.

### #791: fixed, `6d236e4`

`OTHER_ARCH` and R4.2's list gain Go's names: `386`, `arm` alone, `armv5` and `armv6` (`armv7` was
there; each also with the `l` that `armv7l` had), and `ppc64` alone. Two are words of other things
and are read with a limit, which R4.2 states:

- `386` is a part of a version where a digit and a dot are beside it (`Tool-1.386.0.AppImage`,
  `tool-120.0.6099.386.exe`).
- `arm` alone is no CPU as the first word of the name, which is the app's own
  (`arm-none-eabi-gdb-13.2-linux.tar.gz`): #303's kind of fault, not made again.

In the same line, found when the bare `arm` failed `test_choose_linux_appimage_first`: `arm-64` and
`arm_64` (LocalSend's files, beside `x86-64`) were no CPU's name at all. Such a file was the
download for an x86_64 computer when alone. They are arm64's words now (`ARCH_WORDS`, and R4.2).

How it slipped past: #302's test took every CPU R4.2 lists through every separator, and held the
list to R4.2's, which was short of a naming scheme.

Tests (`tests/test_core.py`), on the tree at `635aae0`: 28 failed, 309 passed.

| Test | On the code before |
|---|---|
| `test_a_file_named_for_another_cpu_is_passed_over_whatever_separates_its_name` (#302's class, with `386`, `arm`, `armv5`, `armv6`, `armv6l` and `ppc64` added: 6 names × 3 separators) | all 18 new cases: each name was chosen |
| `test_a_file_with_gos_name_for_another_cpu_is_no_download_for_an_x86_64_computer` (6 names, on Linux and Windows, with and without an amd64 file) | 5 failed: chosen when alone; `armv7` passes on both |
| `test_the_findings_own_files_are_no_download_for_an_x86_64_linux_computer` | `tool_1.0_linux_386.tar.gz` was chosen |
| `test_arm_64_written_with_a_separator_is_arm64_and_no_bare_arm` (2) | chosen for an x86_64 computer |
| `test_the_other_cpus_are_the_ones_r4_2_lists`, `test_r4_2_gives_gos_names_and_when_they_name_no_cpu` | R4.2 had neither the names nor the sentence |
| `test_gos_words_inside_a_version_or_an_apps_own_name_pass_no_file_over` (19 names) | passes on both: what the fix must keep |

A scratch run over the demo catalog (`tests/data/demo/catalog.json`), before against after: of its
2087 file names on five platforms, 25 (name, platform) pairs are no longer a download when alone,
19 names, each one Syncthing's `386` or `arm` file or LocalSend's `arm-64` file; the file chosen
and the cards of each of its 113 releases are the same on every platform.

**The runs**, all in batch 1's environment (`scratchpad/u11-batch-1/venv`, left in place), nothing
installed anywhere. At `6d236e4`: `tests/test_core.py`, `tests/test_backend.py` and
`tests/test_dialog_contract.py` whole, 510 passed (37 s); `tests/test_qml_slots.py` with them at
`635aae0`, 469 passed. The four document checks on the project's `.venv`: 26 passed (33 with
`tests/test_docs_facts.py`). The guard passes (exit 0). This batch's scratch folder,
`scratchpad/u11-batch-4`, is removed.

### new

- **An installer whose own name holds "portable" or "standalone" is a portable program by its
  name**: `src/appkata_core/assets.py:191` (`exe_hint` searches the words anywhere in the name,
  and "portable" before "setup"). Case, run: `PortableTool-1.0-setup.exe` and
  `Deportable-Setup-1.0.exe` each give `exe_hint` "portable" and `exe_type` "portable" (no markers
  read), and the file is the portable `.exe`'s card, first and Recommended before the `.msi`.
  Where the probe finds no installer's markers, R4.2.1's "its name decides" installs the installer
  as a portable program. #303's kind of fault, for R4.2.1's words.
- **A download filter can't choose a file that is passed over for its CPU's or its platform's
  name**: `src/appkata_core/assets.py:310-319` (`_scored` passes such a file over with a filter as
  without one), against R2.6.4's "overrides automatic asset selection". Case, run: the filter
  `win32` on `foo-1.0-win32.zip` and `foo-1.0-arm64.zip`, on Windows x86_64: "no download for
  Windows x86_64"; the filter `386` on `tool_1.0_linux_386.tar.gz`: the same. It is older than
  this unit for the names that were read (arm64 on x86_64); #302 and #791 add theirs, so a filter
  that chose `foo_1.0_i386.deb` or a Go `386` file no longer does. It may be what is wanted
  ("Only x64 files are chosen", R4.2): then R2.6.4 should say so.

### needs your eye

`635aae0` (#792) changes what the user sees and what R4.9 says:

- **R4.9.2**, first bullet: "One card per kind of file, in order of preference, the first marked
  **Recommended**; on Windows a portable `.exe` and an installer `.exe` are two kinds (R15.3)."
  and, at its end, "**Install** takes the file of the card that is chosen."
- **R4.9.3**: "The answer is saved with the app (the kind of file and the file's name, what an
  `.exe` is, …) and recorded in the Audit. Updates use it without asking: an update takes the
  later release's file of that name, else its file of that kind. If a later release lacks that
  kind of file, the preferred one is used; if that is an `.exe`, it is probed again for what it is
  (R4.2.1)."
- **On Windows**: the installer's card installs the installer; its updates take the installer;
  Install options… opens on its card (it opened on the portable one, and Save kept that).
- **An update whose release lacks the installed card's file** takes the preferred file, as R4.9.3
  read already: after the portable `.exe`, a release with only `setup.exe` and an `.msi` gives the
  `.msi` (it gave `setup.exe`, placed as a portable program); after `setup.exe`, a release with
  only a portable `.exe` and an `.msi` gives the portable `.exe` as a portable program (it ran it
  with Inno Setup's arguments).
- **A release that names its files alike each time** (`tool-setup.exe`) keeps to the file of that
  name at an update, where another file of the same card would now rank first.
- **The catalog's `exeKind` of a file that is no `.exe`** is empty, where it was one left over
  from an earlier `.exe` of the app. Nothing on screen reads it for such a file.

`6d236e4` (#791) changes which file is chosen and what R4.2 says:

- **R4.2**, step 3: "`aarch64`, `arm64`, `arm-64` or `armv8` anywhere in the name; `i386` to
  `i686`, a 32-bit `x86` or `win32`, `armhf`, `armv5` to `armv7`, `armel`, `ppc64`, `ppc64le` or
  `ppc64el`, … (`foo_1.0_i386.deb`). Go's names for two of them are words of the name too: `386`,
  unless it is a part of a version, with a digit and a dot beside it (`Tool-1.386.0.AppImage`),
  and `arm` alone, after the name's first word (`tool_1.0_linux_arm.tar.gz`), since the first word
  is the app's own name (`arm-tool-1.0.AppImage`)."
- **No download** where a release has only such a file: Go's `386`, `arm`, `armv5`, `armv6` or
  `ppc64` file, or an `arm-64` file, on an x86_64 computer; a 32-bit `arm` file on an arm64 one.
  A download filter doesn't bring one back (the second item under **new**).
- **On an arm64 computer** an `arm-64` file is now named for this computer's CPU, so it comes
  before a file that names none.

### needs a run

- CI on the push: tier 1 (the whole suite) and both builds. Not run here, and they read the saved
  answer, the dialog or the choice: `tests/test_windows.py`, `tests/test_layout.py`,
  `tests/test_sandbox_backend.py` and the other `tests/test_sandbox_*.py`,
  `tests/test_demo_promises.py`, `tests/test_tour_rules.py`.
- `scripts/test-windows-vm.sh --tests --e2e`: `tests/test_core.py` on Windows, and
  `scripts/windows_e2e.py`, which chooses its files with `choose`. `tests/test_backend.py`'s tests
  of #792 run on a Backend told it is a Windows computer (the `windows` fixture), on Linux only.
- The dialog on screen, on Windows, which no test here drives: Install on a release with a
  portable and an installer `.exe`, the installer's card picked; then Install options…, which
  should open on that card.

### guard

- `src/appkata/qml/InstallDialog.qml` (a shared file): add it to U11's files. The dialog is what
  names the picked card.
- `tests/test_dialog_contract.py` (a shared file): add it to U11's files. It holds what the real
  dialog sends.

### doubts

1. **`file` is a new key** of what the dialog sends and of the saved answer (`app_settings.install`),
   beside `kind`, which stays: the plan, the sandbox and R4.9.4 read it. The other way was to tell
   the two `.exe` cards apart by `exeKind`, with no new key; it fails where a file's name and its
   contents disagree, or the user said what an unclassified `.exe` is.
2. **Where a file is named, `prefer` is not read**: a release with no file of the picked card gives
   the preferred one, never "another file of that kind". For every kind but `exe` the two are the
   same thing.
3. **An app with no saved answer keeps to its kind alone** (R4.9.4, `inst["kind"]`). The installs
   row has the file's name (`asset`), which could be `picked` there. Not done: every install saves
   its answer, so only a row written by hand or by the demo data comes that way.
4. **An install that needs no dialog** hands the plan's card over as the choice
   (`backend.py:757`), which has `name` and no `file`: it is taken by its kind, and it is the
   plan's first card, which that gives.
5. **The Audit's "chose how to install"** says `.exe` for either `.exe` card: it records the card's
   label. The install's own entry names the file.
6. **#791's limits are mine, not the remedy's**, which says "as words": `386` beside a version's
   dot, and `arm` as the first word. Still read as the CPU: `386` as a build number after a hyphen
   (`tool-1.0-386.exe`), and `arm` as a later word of an app's own name
   (`gcc-arm-none-eabi-10-linux.tar.bz2`, where the name gives no CPU of this computer).
7. **`ppc64` alone and `arm-64` are beyond the issue's list**, each said in the commit. Not added:
   `wasm`, `sparc64`, `armv6hf`, `arm32`, `ppc` and `s390` alone.
8. **#791's commit message says "of the demo catalog's 2087 file names, 25 are no longer a
   download when alone"**: it is 25 (name, platform) pairs, 19 names. The figures above are right.
9. **R4.9.3's "probed again"** is what `_install` does for an `.exe` with no saved answer of its
   own; where the probe and the name say nothing, the installer runs interactively (R4.3.3), with
   no dialog to ask, as before.
10. **The mutation baseline** of `assets.py`, `catalog.py` and `backend.py` is older than these
    changes, as batch 1's doubt 11.

### The coordinator, after batch 4

Checked at `73f173a`: the transcript ran on Fable 5.2 throughout; `tests/test_backend.py`, `tests/test_dialog_contract.py` and the four document checks pass in batch 1's venv (199), with `tests/test_core.py` passed by the batch. The guard's two shared files (`src/appkata/qml/InstallDialog.qml`, `tests/test_dialog_contract.py`) join U11's files on U06's branch. New 1 is filed as #797 (U19, Windows installers); new 2 as #798 with `refine`, the owner's choice whether a filter overrides the CPU and platform rule, kept for the walk thru; this branch keeps the rule as it is. Doubts 1–7 go under Needs your eye where they change what the user sees or a requirement says; doubt 5's figure is put right in the description. The relay is done.
