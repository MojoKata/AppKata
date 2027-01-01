# Testing

What runs when, on which environment, and how long it takes. R1.1 promises only what
these environments test (the owner's decision, 2026-10-24). An environment leaves this list, and R1.1,
together; Fedora, RHEL and its rebuilds come back if RPM packaging is taken up again.

## Tiers

| Tier | When | What it's for |
|---|---|---|
| 1 | every change | the whole suite in one container: the gate for every commit (about 2 minutes); CI runs it too, with both builds, on every pull request and push to `master` |
| 2 | before pushing, with a CI build in parallel | fast checks of what most changes can break, side by side (about 5 minutes) |
| 3 | in parallel, "just to be sure" | slower or specialized environments, side by side (about 15 minutes; the two Ubuntu VMs one after the other, since they share files) |

CI ([`github-workflows.md`](github-workflows.md)) runs tier 1 (in 8 parts, measured by coverage.py),
the package channels' containers, the sandbox's `launcher` and `launcher-lmde7` containers, the
Linux screenshot tour with its layout and text checks, the AppImage build and the installer build
on GitHub's runners; its `ci` check gates merging. The package channels' and the launchers'
container runs aren't made by hand before a push: the development machine has no room for heavy
test runs (the owner, 2026-12-22), and CI's run stands for them. The rest of tiers 2 and 3 needs
KVM, a desktop or the shared Windows VM, and runs on the development machine.

Tier 1's container runs as the user who started it, so what it writes in the checkout is that
user's, and its image has no such user. So a run gives the container's user what a login gives
every user AppKata has (`scripts/lib-tier1.sh`, for `scripts/test-tier1.sh` and
`scripts/test-mutate.sh`): a runtime folder (`/run/user/<uid>`, where gpg keeps a home's sockets,
below), and an entry in the user database, the same wherever tier 1 runs (the name `tier1`, and
the home the run is given). Without the entry OpenSSH doesn't start ("No user exists for uid
1001", on CI's runner), and no test could run the real `ssh` or `ssh-keygen` there. Its group
has an entry in the group database too, by the same name: the container runs as the gid that
started it, which the image may have no group for either, and every user AppKata has is in a
group that has a name.

### What each run may skip

Every pytest run a tier makes names its list of the tests it may skip, and why:
`tests/skips/<name>.txt` (`tests/conftest.py`; the walk thru of 2026-10-30, item 2). A skip the list
doesn't name is a failure, and so is a listed test that ran (take it off the list), so a run's
summary line counts both. The lists: `tier1` (CI's too), `launcher-mint22.3` and `launcher-lmde7`
(the containers, CI's too), `launcher-vm-24.04` and `launcher-vm-26.04`, `desktop-mint22.3` and
`desktop-lmde7`, and `windows` (`test-windows-vm.sh --tests`). A run by hand, without `APPKATA_SKIPS`, checks nothing.
A skip that comes and goes with the machine (a VM that can't resolve names, a tool missing from an
image) is a fault of the run, not an entry for the list: the DNS test waits a minute for the
resolver before it skips.

The Windows tier's Python has no PySide6, so a test file that imports it at its top is skipped
there whole, by its `::*` line in `tests/skips/windows.txt`: `tests/test_backend.py` among them,
which holds the rules of a start, a hand-over (R1.9), the window and a Quit (R1.7). No test of the
suite proves those rules on Windows. What stands in for them is the Windows VM run of each pull
request that changes one: its description lists, under "For the Windows VM", what is proven on
the installed build (a start, a second start, a Quit, the setup's restart), and the run's results
are recorded there. A change to such a rule isn't proven on Windows until that run is made.

### Where a run's temp content goes

A test run keeps its temp content under its checkout, in `temp/tests`, which git ignores
(`tests/conftest.py`; the owner's decision of 2026-12-30). It was the system's temp place: one
machine's `/tmp/pytest-of-<user>` held 4.1 GB, outside every project's disk budget, and what one
checkout's tests left there failed another's run.

- `tests/conftest.py` sets `TMPDIR` to `<checkout>/temp/tests` as the suite loads, before pytest
  makes anything, so every pytest run has it, however it was started; on Windows `TEMP` and `TMP`
  too, which programs read there. `scripts/test-tier1.sh` sets it as well, and mounts the folder
  into its container, which sees the rest of the checkout read-only.
- The variable names the place by a short name, not by the checkout's path: a link to it in the
  system's own temp place, `/tmp/appkata/run-<8 characters>`, the run's alone and removed when the
  run's process ends (`conftest.short_name`; a run that was killed leaves its link, which holds
  nothing). Programs name sockets in the temp place, and a socket's path is 106 bytes at most
  as Qt, gpg and its agent take it, one less than Linux does: Qt names a local server's
  `<TMPDIR>/<name>`, AppKata's own is `appkata-<12 hex>`, and by the checkout's path it failed
  to listen ("QLocalServer::listen: Name error") once that path was 75 bytes, which a worktree's
  soon is. By the link the path is 25 bytes and the name, whatever the checkout's, and what is
  made there is in the checkout all the same. On Windows the variables name the place itself:
  a local server's name is no path there.
- pytest's own folders land there (`pytest-of-<user>/pytest-<n>`, each test's `tmp_path` in one).
  pytest keeps its last three runs and removes older ones as a run starts (`pyproject.toml`).
- Python's `tempfile` lands there: each test has a folder of its own for it, `<tmp_path>.temp`
  beside its `tmp_path`, which goes when pytest clears that run.
- A program a test starts is given the variable, so its temp files are in `temp/tests` itself.
  It isn't given the test's own folder, whose path is pytest's and as long as the checkout's:
  the sockets Qt and others name in the temp place need the short name.
- A run fails when `tempfile` made anything outside the place, and names each file with its test
  (Python's audit events `tempfile.mkstemp` and `tempfile.mkdtemp`). A test that needs a folder
  elsewhere (a folder of `/tmp` itself, a path short enough for a socket) says so where it makes
  it, inside `conftest.outside_on_purpose()`.
- The sandbox's tests keep a short folder of the system's temp place instead
  (`conftest.SHORT_PATHS`: `tests/test_sandbox*.py` and the other files the launcher tiers run).
  A Unix socket's path is 107 bytes at most on Linux, those tests lay a session's sockets out under
  `tmp_path` (the bus filter's is `run/appkata/bus-<16 hex>.<pid>`), and under a checkout's
  `temp/tests` the path is past the limit, in tier 1's container too; the sandbox also reads
  `/tmp` as one of the system's places, which some of those tests ask it about. So the folder is
  in the system's own place by its path (`conftest.SHORT_TEMP`: `/tmp`, or `/var/tmp` where that
  can't be written), never in the place a run was started with: `scripts/test-tier1.sh` starts
  its run with `TMPDIR` naming `temp/tests`, which is none of the system's. Each such test's
  folder, `/tmp/appkata/<8 characters>`, is removed with all it holds when the test ends, and once
  more when the run does. A run fails when one is still there at its end, and names each with its
  test: Windows removes no file a process still has open, so a test that leaves its database
  open left its folder behind there, and nothing said so. What a test made read-only in it goes too: the removal changes a mode only
  of what is inside the folder, never of the folder or the place it is in, and never through a
  link. A test that asks for one more folder asks `another_tmp_path`, which is as
  short there.
- What a run keeps in the system's own temp place is under one folder with a fixed name,
  `/tmp/appkata` (`conftest.SHORT_PARENT`): the run's link and the sandbox tests' folders, and
  nothing else. So that share of `/tmp` can be named where a list of folders is asked for, as in
  `.claude/settings.local.json`'s `additionalDirectories`, and a leftover is looked at or removed
  by its path there (`ls /tmp/appkata`, `rm -rf /tmp/appkata/<its name>`). The folder is made
  where it is missing, as open as `/tmp` itself (any user's runs make theirs in it), and never
  removed: other runs' entries are in it.
- A gpg home's sockets are not in the run's place where the system has a runtime folder for its
  user (`/run/user/<uid>`, which a desktop's login gives): gpg keeps them there, however long
  the home's path is. Where there is none gpg keeps them in the home, and it takes no socket's
  name of 107 bytes or more: a home of 87 bytes or more can start no agent, and in one of 95 or
  more AppKata's own runs fail too, which start none. The tests' homes are in the run's place,
  and AppKata's are where `tempfile` says, so their paths are as long as the checkout's. Tier
  1's container, whose user has no login, is given that folder
  (`scripts/lib-tier1.sh`, for `scripts/test-tier1.sh` and `scripts/test-mutate.sh`). On a system
  without one, a home too long fails where a test hands it to a program, naming the home and
  what the system lacks (`conftest.gpg_home_too_long`), and the run's end lists each.
- A run fails when the place gained a folder of Add trust's Check (`appkata-trust-*`) while it
  ran, which a program a test started left there, or another run in the same checkout.
- The Windows tier runs the same tests in the VM's copy of the sources, so its place is that
  copy's `temp\tests` (`%USERPROFILE%\appkata-test\src\temp\tests`), removed with the copy at
  the next run. The copy is under the VM account's own profile for that: some tests ask that no
  other account can rename or replace a folder above theirs, and every folder under
  `C:\Users\Public`, where the copy was, lets each signed-in user do so.
- Where a run can't write its checkout it keeps the system's temp place, and says so before its
  count ("temp place: ..."): the sandbox tiers' containers (`scripts/test-sandbox.sh launcher`) see
  the checkout read-only, run as a user of their own, and are removed with all they wrote when
  the run ends.

### Spelling

AppKata's text is in US English (the owner's rule, in the shared [`agents/CLAUDE.md`](../agents/CLAUDE.md)):
code and its identifiers, comments, documents, test names and UI text. "cancelled" and "cancelling"
are the one exception, and another program's own names and messages stay as it spells them.
[`scripts/spelling.py`](../scripts/spelling.py) holds it:

- `python3 scripts/spelling.py check` lists every British form left in the files git tracks, as
  `file:line:word`, and exits 1 if there are any. `tests/test_spelling.py` runs it in tier 1.
- `python3 scripts/spelling.py fix [PATH...]` rewrites them, keeping each word's case, in every
  tracked text file or only in the paths given. Run it after merging work begun before the rule,
  then read the diff: a string something outside reads (a registry value, a file's name on disk, a
  protocol's word) stays, and goes in the allow list.

The forms, the allow list (each outside text with its reason) and the files not read (recorded
output that quotes text as it was, and other projects' own text) are in
[`scripts/spelling.json`](../scripts/spelling.json).

### Messages made from a code

A message whose problem has a code is made from one table of codes to templates (R5.5.2; "Messages
an app shows" in the shared [`agents/CLAUDE.md`](../agents/CLAUDE.md)):
[`src/appkata_core/wording.py`](../src/appkata_core/wording.py). A call site names a code and its
values and writes no words. The table holds the faults of a Trust's address (R7.6.1) and of a
link (R1.3), and the labels they are told after.

- The formatter, [`src/appkata_core/messages.py`](../src/appkata_core/messages.py), is a copy of
  `agents/messages/messages.py`, since a build carries no submodule. It is never edited here: a
  change goes to agents, and after the pin moves the file is copied again
  (`cp agents/messages/messages.py src/appkata_core/messages.py`). Mutation testing leaves it out
  (`NOT_MUTATED` in `scripts/mutate.py`): agents' own tests and `cases.json` hold it, and a
  change of it that survives is settled there.
- `tests/test_messages.py` holds the copy to the pinned file byte for byte and runs agents' own
  cases (`agents/messages/cases.json`) through it; holds every code a module names to its
  template, and the table to nothing else; and fails on a text of the table that is written in any
  other file of the code, Python or QML.
- A QML `Text` that shows one of these messages sets `textFormat: Text.PlainText`
  (`tests/test_backend.py` reads the two that do, in a real window).

## Environments

Run times are measured where a number is given plainly, and estimated where it says "est.".
Containers run on the test machine's kernel; the VMs on their own. The package channels' and the
sandbox's containers (`scripts/test-channels.sh`, `scripts/test-sandbox.sh`) run each distribution's
image pinned by digest in `packaging/versions.env` (`NOBLE_IMAGE`, `MINT_IMAGE`, `LMDE_IMAGE`), on
the development machine and in CI alike, so a run that goes red has a commit behind it; an image they
build is tagged by its Dockerfile's hash, so a pin that moves builds it afresh. The desktop runs,
which only run on the development machine, take the same pins the same way: `scripts/test-appimage.sh`
each distribution's image (Ubuntu 22.04's is `JAMMY_IMAGE`), and `scripts/test-desktop-vm.sh` the
image its QEMU and disk tools are built from (`NOBLE_IMAGE`).

| # | Environment | Tier | Run time | Disk | Uses: tier, and notes |
|---|---|---|---|---|---|
| 1 | Ubuntu 24.04 LTS | 1, 2, 3 | 2 · 12 · 4 · 4 · 1 · 3 est. min | ~6 GB | **1:** the suite, `scripts/test-tier1.sh` (container, the release's Python and PySide6) · **1:** the suite at the times and in the zones where a test that reads the clock goes wrong, `scripts/test-clock.sh` (seven runs of tier 1, [issue #13](reviews/issue-13-clock.md)) · **2:** the screenshot tour and its checks, `scripts/test-layout.sh` (CI's `tour` job too) · **2:** `scripts/test-sandbox.sh launcher-vm` (a VM: Ubuntu's kernel and user-namespace restriction, AppKata's AppArmor profile) · **3:** the AppImage started on X11 and Wayland (`scripts/test-appimage.sh`, desktops) · **3:** package channels, apt and Flatpak (`scripts/test-channels.sh ubuntu ubuntu-pk`, CI's `channels` job too) |
| 2 | Linux Mint 22.3, the current release | 2, 3 | 3 · 3 · 4 · 5 · 1 est. min | ~45 GB | **2:** `scripts/test-sandbox.sh launcher` (container, with what a stock install has that changes what a sandboxed app meets: dbus-x11, gnome-keyring, Firefox, a display; CI's `launcher` job too) · **2:** the AppImage tour, `--install-self`, host libraries and desktop start (`scripts/test-appimage.sh`) · **3:** a VM installed from the official ISO, `scripts/test-desktop-vm.sh run mint22.3`: in its Cinnamon session, logged in as a user, the stock system reported, the AppImage started as a user starts it, the launcher tests, the field test (`scripts/sandbox/field-test.sh --non-interactive`), screenshots of the session (`build mint22.3` once: 3 min, 8 GB) · **3:** `wayland`, `kwin`, `inputmethod`, `filedialogs`, `consumers` (containers) · **3:** package channels, apt (`scripts/test-channels.sh mint`, CI's `channels` job too) |
| 3 | Ubuntu 22.04 LTS | 2, 3 | 1 · 1 min | ~3 GB | **2:** the AppImage build (`scripts/build-appimage.sh`), on the oldest glibc R1.1 supports (2.35) · **3:** the AppImage started on X11 and Wayland. The sandbox isn't tested here (R1.1) |
| 4 | LMDE 7, the current release | 3 | 4 · 2 · 1 · 2 · 1 min | ~35 GB | **3:** a VM installed from the official ISO, `scripts/test-desktop-vm.sh run lmde7`: the same as Mint's (`build lmde7` once: 2 min, 8 GB) · **3:** `scripts/test-sandbox.sh launcher-lmde7` (CI's `launcher` job too) · **3:** the AppImage started on X11 and Wayland · **3:** `filedialogs-lmde7` (Qt 6.8, GTK 4.18) · **3:** `kwin-lmde7` (Plasma 6) |
| 5 | Windows 10 22H2 | 3 | 2 · 7 min | ~40 GB | **3:** the installer build (`scripts/build-windows.sh`, Wine in a container) · **3:** the VM (`scripts/test-windows-vm.sh --tests --e2e --shots`): install, the suite, end to end, the tour, uninstall. The VM can be shared with the machine's other projects (the coworker protocol, `vms`), and each run starts it from its baseline, so what one run leaves in the guest doesn't reach the next |
| 6 | Ubuntu 26.04 LTS | 3 | 3 min | ~1 GB | **3:** `scripts/test-sandbox.sh launcher-vm26`: the newest sandbox versions (bwrap 0.11.1, portal 1.21), under the system's own bwrap profile |

The AppImage checks are described in [`build.md`](build.md) ("AppImage"), the sandbox runs in
[the sandboxing record](reviews/app-sandboxing-build.md) ("Tests, in four tiers"), the Windows VM in `build.md`
("Windows").

A proof on the Windows VM that presses something while a UAC prompt is up, such as Quit at the
prompt of AppKata's own setup, needs the secure desktop off for its run (`PromptOnSecureDesktop` 0):
with it on, which is Windows' default, nothing else can be pressed while the prompt is up. The run
switches it off itself and puts it back after, as it does every UAC setting it changes.

## What each environment boots with

What the documents say of a system's kernel and its boot-time settings is said here once, as each
VM that boots the system found it: the Ubuntu 24.04 and 26.04 VMs and the Mint 22.3 and LMDE 7
desktop VMs check their own row (`tests/test_booted.py`, review 3, E10). A container can't: it runs
on the test machine's kernel. Ubuntu 22.04 has no row, since the sandbox isn't tested there.

| Environment | Kernel, as tested | Unprivileged user namespaces | AppKata's AppArmor setup (R17.10) |
|---|---|---|---|
| Ubuntu 24.04 LTS | 6.8 | restricted, by Ubuntu's `/usr/lib/sysctl.d/10-apparmor.conf` | needed |
| Linux Mint 22.3 | 6.14 | allowed: Mint's `/etc/sysctl.d/20-apparmor-mint.conf` lifts Ubuntu's restriction | not needed |
| LMDE 7 | 6.12 | allowed: Debian's kernel has no such restriction | not needed |
| Ubuntu 26.04 LTS | 7.0 | restricted, with Ubuntu's own `bwrap-userns-restrict` profile for bwrap | not needed: the system's own profile (R17.10.2) |

## By hand, before a release

The field test's questions need a person at a real desktop: what an app's own file dialog shows,
whether a tray icon appears, the setup's password prompt and the rest of "What it asks the tester"
in [`local-proxy-test-plan.md`](local-proxy-test-plan.md). The desktop VMs (2 and 4 above) run every
automatic check of `scripts/sandbox/field-test.sh` and list these questions as MANUAL. Run it
without `--non-interactive` on real hardware, on Mint 22.3, LMDE 7, Ubuntu 24.04 and Ubuntu 26.04
(it asks the AppArmor setup's questions only where the table above says the setup is needed). It is
step 4 of [`RELEASE.md`](RELEASE.md#4-the-field-test).

### Tracking the runs on GitHub

Set up on 2026-10-30 (the walk thru, item 4), once the repository was published: `scripts/publish.sh
setup` makes the `field-test` label, and `scripts/publish.sh field-test [VERSION]` opens a release's
issues as below. A release's issue can also be opened by hand, from the "Field test of a release"
template (`.github/ISSUE_TEMPLATE/field-test.yml`).

Each release gets one **tracking issue**, and each environment a **sub-issue** of it:

- **The release's issue**, "Field test: <version>", lists the environments above and closes when
  every sub-issue has closed, or when the owner waives one and says why in it.
- **An environment's sub-issue**, "Field test: <version> on <environment>", holds that
  environment's checklist, one box per question the field test asks there (the A1 questions only
  where the setup is needed), and one for a real GPU. Each environment can have its own tester and
  machine, and closes on its own.
- **A run is a comment** on its sub-issue: the run's `report.md`, which is Markdown already
  (`gh issue comment <n> --body-file appkata-fieldtest-…/report.md`), and its `.tar.gz`, attached
  through the web page (`gh` can't attach files). The tester ticks each box the run answered "yes".
- **A "no" is a bug**: its own issue, labeled `bug`, linked from the box it leaves unticked. The
  box is ticked once a later run, after the fix, answers "yes".
- **Review files record the outcome only**: the release's issue number and how it closed.

A [GitHub Project](https://docs.github.com/en/issues/planning-and-tracking-with-projects) over these
issues, with fields for the environment and the result, can follow once there are a few releases.
Discussions and commit statuses fit less well: neither holds a checklist with a state, and a status
can't carry the report.

**How it is set up:**

1. The `field-test` label, on the tracking issues and sub-issues: `publish.sh setup` makes it,
   `publish.sh check` reads it back (GENESIS.md, step 8).
2. The issue template, `.github/ISSUE_TEMPLATE/field-test.yml`, for the release's issue.
3. `scripts/sandbox/field-test.sh --issue-body ENVIRONMENT` prints an environment's checklist from
   the questions the field test itself asks there (`scripts/sandbox/fieldtest_questions.py`), so the
   plan, the script and the issue are one list: E11, in `tests/test_field_test_plan.py`, compares
   the checklist too, and the environments are this file's table.

## Mutation testing

[mutmut](https://github.com/boxed/mutmut) changes AppKata's code one change at a time (a `<` for a
`<=`, a string emptied, a call's argument dropped) and runs the tests on each change. A change some
test fails on is **killed**; one every test passes with **survives**, and shows code the tests run but
don't check. It complements coverage ("Coverage", [`github-workflows.md`](github-workflows.md)),
which says only that a line ran. mutmut can't change QML, so the `qml` area has no mutation run.

[`scripts/mutate.py`](../scripts/mutate.py) holds the tools. mutmut changes the code it tests, so a
run never touches the checkout: it works in a copy (`APPKATA_MUTATE_WORK`, `build/mutate` unless set)
with `src/`, `scripts/` and `tests/` copied and the rest of the repository linked, so the tests read
it as in tier 1. It runs in tier 1's container, on the release's Python and PySide6
(`scripts/test-mutate.sh`, mutmut pinned as `MUTMUT` in `packaging/versions.env`), with all of tier
1's tests but those `UNFIT` names (each with its reason). mutmut runs every test once first, noting
the functions each one reaches, then runs each change against only the tests that reached its
function. Code a test reaches only in a process it starts is out of mutmut's sight: its changes count
as **no tests**.

mutmut stops at the first test that fails in that first pass, without naming it. A run then runs
pytest over the copy itself and runs each test that fails there once more on the checkout, as tier
1 does. A test that fails on the checkout too is a real failure, and stops the run. The others are
left out of the run, and mutmut starts again; the run's export and the area's baseline name each
(`dropped`) with its short traceback and the kind of failure it looks like: reads the mutated source,
git or links in the copy, leaks into processes tests start, or unknown. Where pytest's own run
on the copy fails none, the test failed only in mutmut's pass: in its session alone, or only now
and then. mutmut names it only where its pytest runs are in its log, so the run starts mutmut once
more with them there (as `--debug` does): the test its log names is left out as the others are,
its kind "in mutmut's own pass only", and a pass that doesn't fail again lets the run go on,
saying that what failed wasn't named. `summary` and `gather`
print, for each one `UNFIT` doesn't name, the line to add there. A committed baseline has none left
(`tests/test_mutate.py`): each is settled first, by adding it to `UNFIT` with its real reason or by
changing the test so it doesn't depend on the copy, never by weakening what it checks. A test that
reads a module's source rather than running it reads it as written (`tests/written.py`): in a run,
from the checkout, since the copy's file holds every change at once.
Two things make the copy behave as the checkout for the rest (`scripts/mutate_plugin.py`): a script
runs under the module name mutmut gives its changes (`scripts.areas`), whatever name a test imports
it by, so its changes run at all; and a Python a test starts runs the code as written during the
first pass, where it couldn't count its calls, with the environment it was given, every name of
it (a test that holds a program it starts to its own environment reads them all).

### A run by hand

    sh scripts/test-mutate.sh run src/appkata_core/windows.py src/appkata/winframe.py --workers 3
    sh scripts/test-mutate.sh summary            # the outcomes by file, the survivors by function
    sh scripts/test-mutate.sh check CHANGE tests/test_windows.py   # one change against one test file

A run's container is capped at `APPKATA_MUTATE_MEMORY` (6 GB unless set), swap included. The run
watches its own memory, as PSS: past `--limit` GB it stops, and a change's worker past
`--worker-limit` GB of its own is stopped, that change counted killed. `--only` runs named changes
again, `--debug` puts each of mutmut's pytest runs in its log (a run that fails at its first full
pass names the test there), and `--resume DIR` goes on from an earlier run's `export` folder. Each
survivor's change is written to `survivors.txt` in the work folder.

A change whose test run couldn't start is **not run**, never a timeout. mutmut's worker exits 255
when its pytest run raised rather than ran, as when pytest refuses its arguments: a test id it
can't find again, one that isn't the same in every process (it holds a process id, a temporary
path, a time, an object's address). mutmut's own table calls that a timeout, and a timeout counts
as caught; but no test ran, so nothing caught the change. mutmut's timeouts have their own exit
codes (36, and the signal that ends a change run too long as 24, -24 or 152). One such change may
be the change's own doing, where it breaks pytest's start; a test that can't be started hides every
change of every function it reaches. Either way the change has no outcome, so a run that ends with
any of them, one or more, ends failed (exit 4). It goes to its end first and keeps every outcome;
then, after its summary, it names each such change by its function and mutmut's number for it
(every change of a function, or which of them), and what pytest says when it is given the tests of
the first function by the ids the first pass noted. Once the cause is fixed, `--resume` runs those
changes again: they have no outcome to carry.

### The baseline

The `mutate` workflow ([`.github/workflows/mutate.yml`](../.github/workflows/mutate.yml)) runs every
area at once on GitHub's runners, started by hand (Actions, `mutate`, Run workflow):

- **`plan`** packs each area's modules ([`scripts/areas.py`](../scripts/areas.py)) into jobs of
  about `size` code lines (1000), the largest first; a larger module is a job of its own. Jobs are
  named by area (`store-1`, `scripts-3`), the same for the same tree, so `jobs` runs chosen ones again.
- **Each job** is a `run` of its modules with 4 workers, stopped at 5½ hours so what finished is
  kept (mutmut saves each outcome as it comes), and `export`, kept as its `mutation-<job>` artifact
  for 90 days. At most `parallel` (14) run at once, leaving room for pull requests' checks. A job
  whose run ends failed, as on changes whose test runs couldn't start, fails with its artifact kept.
- **`resume`**, an earlier run's id: each job takes its artifact from that run and runs only the
  changes it left without an outcome (`run --resume`; mutmut keeps an outcome while its function's
  code is the same), so a job out of time goes on where it stopped. Its artifact holds every
  outcome, the earlier ones too.
- A pull request that changes the workflow or these tools runs the trial, below, and no area's module.

A run of every area is 20 jobs and takes about 4 hours. Most jobs take 3 to 30 minutes; the ones
whose code the most tests reach take longest, `store-1` (`db.py` and the rest of the store, about
3¾ hours) and `ui-backend-1` (`backend.py`, about 3 hours). Most jobs stay under 2 GB of memory;
a change that makes the code allocate without end grows its worker until the run stops it at 3 GB
of its own, so a trust job reaches 7½ GB (PSS) at its peak, within the runner's 16.

`scripts/mutate.py gather RUN...` downloads a run's artifacts and writes each area's baseline to
`docs/hardening/mutation/baseline-<area>.json` and its survivors to
`docs/hardening/mutation/survivors/<area>.json`; `record --from DIR...` does the same from a local
run's `export` folders. Runs gathered together must be of one commit, and a later run's outcome for
a change replaces an earlier one's, as a job run again in a later run replaces its tests left out.
A survivor whose change no job kept is shown from mutmut's own mutants made again, with no test
run, of its module as the run mutated it (its recorded blob; `remake`, in tier 1's container). A fork's run (`--repo OWNER/NAME`) is recorded as a fork's,
without its name, and `--same-as COMMIT` records a commit of this repository whose code is the
run's own (checked file by file) in place of the run's: a run started from a branch made only to
start it, with a `push` trigger in its copy of the workflow (GitHub starts a `workflow_dispatch`
only from a workflow on the default branch).

### The trial

The trial proves the tools work from end to end, without a module of AppKata's: the plan makes
its job, mutmut runs in tier 1's container on the release's Python, installed as a real run
installs it, and the outcomes are counted, kept as an artifact and gathered. It runs on a pull
request that changes the workflow, the tools (`scripts/mutate.py`, `scripts/mutate_plugin.py`,
`scripts/test-mutate.sh`), the container (`scripts/lib-tier1.sh`), mutmut's pin
(`packaging/versions.env`) or the trial's own files.

What it mutates is a module made for it, [`tests/mutate_trial/faux.py`](../tests/mutate_trial/faux.py),
and its only tests are that module's own, [`tests/mutate_trial/trial.py`](../tests/mutate_trial/trial.py),
so mutmut's first pass takes seconds, where all of tier 1's tests take over 20 minutes in its one
process, and the whole run about half a minute, half of it the wait for `looping`'s changes to
time out. Each function of the module is planted for one outcome, and
[`tests/mutate_trial/planted.json`](../tests/mutate_trial/planted.json) holds how many of its
changes end in it:

| Function | Outcome | How |
| --- | --- | --- |
| `caught` | killed | its test holds the value |
| `missed` | survived | its test runs it and checks nothing a change moves |
| `unreached` | no tests | no test calls it |
| `looping` | timeout | each change loops until mutmut's limit ends it, about 15 seconds |
| `unstartable` | not run | its one test has an id that holds its process, which pytest can't find again in the process of a change's run, so no run starts (mutmut's exit 255) |

One more test of the trial's starts a Python of its own, away from the run's copy, and holds it to
this process's environment and to the module's code as written: what a run's first pass owes
every Python a test starts. It reaches no function in the test's own process, so it is in no
change's run.

The trial fails unless every function's outcomes are exactly those, in two places:

- **In the job**: `run`, given the trial's module, checks the counts itself and prints them,
  planted and got. Any change that is not run ends a run failed, so the run must also have ended
  failed on the planted ones and named `unstartable`.
- **In the gathered record**: the workflow's `trial` job gathers the job's artifact as a
  hand-started run's is gathered (`gather`), into a folder of its own (`--records`), and
  `scripts/mutate.py trial DIR` holds the record's counts and its survivors, each with its line and
  change, to the same file.

The counts are of the changes mutmut makes, so they move only with the module or with mutmut's
pin: a trial that fails after a pin moved says which function's changes did, and `planted.json`
follows once the new changes are read.

The trial's module is in no area: `plan` leaves it out unless asked (`--trial`, the one job
`trial-1`), a run of it takes no other module, and its record is never written among the areas'
in `docs/hardening/mutation/`. Its test is not one of tier 1's: pytest collects it only when it is
named, since its one id isn't the same in every process. `tests/test_mutate.py` runs the test on
the module as written, and holds the planted table to the module. By hand:

    sh scripts/test-mutate.sh run tests/mutate_trial/faux.py --workers 4
    sh scripts/test-mutate.sh export /work/export --name trial-1 --area trial --modules tests/mutate_trial/faux.py
    python3 scripts/mutate.py record --from build/mutate/export --records build/mutate/trial-record
    python3 scripts/mutate.py trial build/mutate/trial-record

### Reading a baseline

Each area has two files in `docs/hardening/mutation/`. `baseline-<area>.json` holds:

- **`made`**: the repository, the workflow runs and the commit it was made from, and mutmut's version.
- **The counts**: `mutants` (the changes), `killed`, `timeout` (a change that made the tests run past
  mutmut's limit, counted as caught), `survived`, `no tests` (no test reached its function), `other`
  (mutmut's "suspicious", a crash) and `not run` (a job stopped first, or the change's test run
  couldn't start).
- **`files`**: the same counts by file, and each file's `content`, its git blob at that commit:
  a file whose blob differs from the checkout's has changed since, and its counts are out of date.
- **`dropped`**: the tests left out of the area's runs, each with its traceback and kind; none, once settled.

`survivors/<area>.json` holds its survivors, one a line in each module's order: mutmut's name for the
change (`check` takes it), its file, function and line, and the lines it `removed` and `added`.

`scripts/mutate.py stale` names each module whose content (its git blob) isn't what its area's
latest record mutated, and each module an area holds that no record covers; the hardening page
marks those areas "baseline, changed since". Their counts are out of date until the area runs again.
The page shows each area's survivors of its changes, and beside them how many changes are `not run`
where there are any: those have no outcome, so nothing says whether a test catches them, until the
area runs again.

The baseline records the survivors; it doesn't settle them. Each area settles its own (the shared
`mutation` skill, [`agents/skills/mutation/SKILL.md`](../agents/skills/mutation/SKILL.md)): a test
that fails on the change, a change to the code, or `# pragma: no mutate` on the line with the reason
it can't be caught (an equivalent change, say). An area with more than about 200 survivors is
settled in a relay. A settled area runs again (`jobs`) and its baseline is
gathered again.

## Downloaded ISOs

ISOs are shared with the machine's other projects by the
[coworker protocol](https://github.com/MojoKata/coworker) (the `coworker/` submodule;
`coworker/bin/coworker status` first): they live in one folder, `$COWORKER_HOME/downloads` (`~/coworker/downloads` unless
`COWORKER_HOME` says otherwise), each beside its SHA-256 (`<iso>.sha256`), and a project that needs
one claims it with an empty file named after its checkout directory, `<iso>.AppKata` here.
`downloads fetch ISO PROJECT ISO_URL SHA_URL` fetches an ISO into that folder as `ISO.part` (run it
again after a failure and it resumes), checks its SHA-256 against `SHA_URL` (one hash, or a mirror's list naming
the ISO), keeps that as `ISO.sha256`, renames the ISO into place and claims it. When AppKata is done
with one, `scripts/test-desktop-vm.sh release NAME` gives up its claim, and the ISO goes only with
the last claim. Never download an ISO into this repository's folders.

AppKata claims `linuxmint-22.3-cinnamon-64bit.iso` and `lmde-7-cinnamon-64bit.iso`, for the desktop
VMs (`scripts/test-desktop-vm.sh` claims its ISO each time it runs):

    coworker/bin/downloads fetch linuxmint-22.3-cinnamon-64bit.iso AppKata \
        https://pub.linuxmint.io/stable/22.3/linuxmint-22.3-cinnamon-64bit.iso \
        https://pub.linuxmint.io/stable/22.3/sha256sum.txt
    coworker/bin/downloads fetch lmde-7-cinnamon-64bit.iso AppKata \
        https://pub.linuxmint.io/debian/lmde-7-cinnamon-64bit.iso \
        https://pub.linuxmint.io/debian/sha256sum.txt
