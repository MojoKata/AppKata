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
