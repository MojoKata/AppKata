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
