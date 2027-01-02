# GitHub Actions: CI, the signed AppImage and the draft release

What [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs, when, and why it is built the
way it is: the CI walk thru's decisions of 2026-10-24. One-time setup (the repository's settings,
the release key) is in [`GENESIS.md`](GENESIS.md); building by hand, in [`build.md`](build.md);
the release checklist, in [`RELEASE.md`](RELEASE.md); what users can check a download against, in
[`gpg.md`](gpg.md).

## What runs when

| Event | Jobs | What it leaves |
|---|---|---|
| A pull request, a push to `master` | `changes`, then `tier1` in 8 parts, `channels` in 3 runs, `launcher` in 2, `tour`, `appimage`, `windows`, then `coverage`, then `site`, `ci` and `ci-times` | the AppImage and `setup.exe`, each with its `.sha256`, unsigned, as the run's artifacts (`appimage`, `windows`; GitHub keeps them 90 days); the Linux screenshots (`tour`, 90 days); the coverage report (`coverage`, 30 days); each part's tests' times (`durations-1` to `-8`, 30 days); the Pages site as this commit would publish it (`site`, 30 days) |
| A pull request whose tree a passing run tested already ("The CI shortcut", below) | `changes`, then `ci`, which passes at once | the tree it tested (`tested-tree`, 30 days), as every pull request's passing run keeps |
| A push to `master` | the same, then `pages` | the site, published at the repository's GitHub Pages ("The Pages site", below), with this push's tour |
| A `v*` tag | the same, built without the caches (but the tour's demo data), and `version`; then, once the owner approves, `sign` and `release` | a **draft** release: the AppImage, its `.sha256` and `.asc`, `setup.exe` and its `.sha256`; the release's tour (`tour`), which the site keeps once the release is published |
| By hand, [`mutate.yml`](../.github/workflows/mutate.yml) (and [the trial](testing.md#the-trial) on a pull request that changes it or its tools) | `plan`, then a `mutate` job per 1000 code lines or so, 14 at once: mutation testing ([`testing.md`](testing.md#mutation-testing)); in a trial, the one job of a module made for it, then `trial`, which gathers its record and holds it to what was planted | each job's outcomes, survivors and log (`mutation-<job>`, 90 days), which `scripts/mutate.py gather` turns into the areas' baselines |
| A pull request that changes the pins, the trim list or its tools, or by hand: [`appimage-trace.yml`](../.github/workflows/appimage-trace.yml) | `trace`: both AppImages built and traced ("The trim's trace", below) | each run's output and the check of it (`appimage-trace`, 30 days) |

All of it runs on GitHub's hosted `ubuntu-24.04` runners, free for a public repository. Each job runs
the script it would run on a development machine, so a CI failure reproduces locally:

| Job | Runs | About |
|---|---|---|
| `changes` | `agents/skills/pr-stack/same_tree.py` on a pull request: whether a passing run tested this tree already ("The CI shortcut", below) | |
| `tier1 1 of 8` to `8 of 8` | `scripts/test-tier1.sh`, a part each, measured ("Tier 1's parts", below) | 4 min each, est. |
| `coverage` | `scripts/coverage_report.py report --check` on the parts' data ("Coverage", below) | ½ min |
| `channels ubuntu`, `ubuntu-pk`, `mint` | `scripts/test-channels.sh`, a run each ("The container runs", below) | 3 min each, est. |
| `launcher`, `launcher-lmde7` | `scripts/test-sandbox.sh`, a run each ("The container runs", below) | 6 min each, est. |
| `tour` | `scripts/tour-data.sh`, `scripts/test-layout.sh`, then `scripts/test-screenshot-text.sh` on its screens ("The tour", below) | |
| `ci-times` | `scripts/ci_times.py` on its own run: CI's time without waits within 7 minutes ("CI's time", below); a part past 5 minutes, or the parts more than 1.4:1 apart, is a warning | |
| `site` | `scripts/coverage_site.py release-tours` and `build` on the coverage report and the tour ("The Pages site", below) | |
| `appimage` | `scripts/build-appimage.sh` | 1 min |
| `windows` | `scripts/build-windows.sh`: PyInstaller and Inno Setup under Wine, in Docker, as the Windows VM tests it (`build.md`, "Windows") | 3 min |
| `ci` | passes at once when `changes` found the tree tested; otherwise only when tier 1's parts, `coverage`, the `channels` and `launcher` runs and both builds did; on a pull request, keeps the tree it passed (`tested-tree`) | |
| `pages` | pushes to `master` only, after `ci` and `site`: publishes the site | |
| `version` | tags only: the tag must be `v` and `__version__` (`src/appkata_core/__init__.py`) | |
| `sign` | tags only, in the `release` environment: signs the AppImage | |
| `release` | tags only: takes the `appimage`, `windows` and `signature` artifacts, each by name, and gives `gh release create --draft` their five files, each by name | |

`ci` is the one check the `master` ruleset requires (GENESIS.md, step 4): a pull request can't
merge while tier 1 fails, an area's coverage falls below its floor, a package channel's or a launcher's
run fails or either build breaks, and jobs can be added without changing the ruleset. `tests/test_workflows.py`
holds `ci` to the jobs it needs: its `RESULTS` line names each, and wants a success of each; and
every job a pull request runs to the CI shortcut ("The CI shortcut", below).
`ci-times`, `tour` and `site` report beside it and don't hold a merge; a `tour` that fails leaves
`site`, and so `pages`, without a run. The rest of tiers 2 and 3 ([`testing.md`](testing.md)), which
need KVM, a desktop or the Windows VM, stays on the development machine: GitHub advises against
self-hosted runners for a public repository, since anyone can open a pull request and run code on
them.

## The CI shortcut

A pull request stacked on another takes `master` in once the one below it is squashed
([`agents/skills/pr-stack/SKILL.md`](../agents/skills/pr-stack/SKILL.md), "The CI shortcut"). The
tree that merge makes is one a passing run already tested, so its run shouldn't wait the whole of
CI again before the owner can merge. The same holds for an empty commit pushed to a branch whose
tree passed.

- **Each pull request's run whose `ci` passes keeps the tree it tested**, `git rev-parse
  'HEAD^{tree}'` of its checkout (the pull request merged into `master`), as the `tested-tree`
  artifact (a file, `tree`, 30 days). A run whose `ci` fails keeps none, so a run after a failure
  runs everything. A run that passed by the shortcut built nothing: its artifact also holds `run`,
  the id of the run whose tree it matched (`changes`' `tested_run`), so a tool after what a full run
  built (its pages, its reports) follows `run`, through a chain of shortcuts if need be, and never
  reads a log's words.
- **`changes`, the run's first job**, looks for its own tree among the trees kept by the finished
  runs of `ci.yml` on the pull request's head commit and the head's parents, whatever each run's own
  conclusion: `agents/skills/pr-stack/same_tree.py` (standard library and `gh`), with `actions: read`
  and `contents: read` only, and `--workflow .github/workflows/ci.yml` (the script's default is
  another file). It checks out three commits deep (the merge, its parents and the head's) with the
  submodules, since the script is in `agents/`. It never fails the run: any doubt answers "not
  tested", and everything runs.
- **Every job a pull request runs waits for `changes`** and is skipped when it answers "tested":
  tier 1's parts, `coverage`, `channels`, `launcher`, `tour`, `site`, `ci-times`, `appimage` and
  `windows`. `ci` needs `changes` and passes at once on it; otherwise it makes its usual check.
- **Pushes to `master` and tags always run in full** (`changes` answers "not tested" for them): the
  site, its tour and a release are built from them.

A skipped run keeps no coverage, tour or site of its own: the run it matched has them, and the
skipped run's `tested-tree` artifact names that run (`run`, above), the one way to it.
`scripts/coverage_impact.py --pr N` follows it: on a head whose run was skipped it reads the
coverage of the run that tested the tree, through a chain of skipped runs, and says which run that
is. Where the chain leads to no run that measured (an artifact past its 30 days, say) it stops,
saying so. `tests/test_workflows.py` holds every job but those that run only on a push or a tag
to the condition, and `ci` to needing `changes`, passing on it and keeping the tree.

## CI's time

The time that matters is the wall time from a run's start to `ci`'s end: that is how long a pull
request waits for its check. Part of it isn't this repository's to change. The organization's plan
runs 20 jobs at once, across all its repositories, and a run here starts 16 jobs as `changes` ends, so
a job waits for a runner whenever other repositories' runs are going, and how long varies from run to
run. A check on the wall time itself would fail on someone else's run.

So `ci-times` ([`scripts/ci_times.py`](../scripts/ci_times.py)) measures **CI's time without
waits**: what the run would take to `ci`'s end if every job started the moment the jobs it needs had
ended. It takes each job's own run time (GitHub's start and end of it, which leave out its wait for a
runner) and the workflow's `needs`, read from [`ci.yml`](../.github/workflows/ci.yml) itself: a job's
finish is the latest finish of the jobs it needs plus its own time, and a matrix's jobs (tier 1's
parts) count as their longest. The figure is `ci`'s finish. Past **7 minutes** the check fails, and it
prints the chain of jobs that sets the figure (`changes`, the slowest tier 1 part, `coverage`, `ci`,
as the workflow stands), which is what to shorten. On run 53220145145 the figure was 5m42s, where the
measured time to `ci`'s end was 9m46s.

Beside the figure it reports what it left out, the time lost to waits (the measured time from the
run's start to `ci`'s end, less the figure), and the most jobs that ran at once. `ci-times` needs
every job `ci` needs (`tests/test_workflows.py` holds it to that), so every job of the chain has
ended when it runs; `ci` itself runs beside it, and the script waits for its end. It reports beside
`ci` and doesn't hold a merge.

## Tier 1's parts

Tier 1 runs as 8 jobs side by side, each `scripts/test-tier1.sh` with `APPKATA_PART=k/8`, which keeps
part k of the tests collected ([`tests/parts.py`](../tests/parts.py)). The parts are split by measured
time: each test weighs what it took in CI, from [`tests/durations/`](../tests/durations/), a file per
area ([`scripts/areas.py`](../scripts/areas.py)), or what a short test of its area takes; the
heaviest go first, each to the part with the least so far. Tests that share a module- or
class-scoped fixture stay in one part. Every part collects the whole suite and makes the same
choice, so a test runs in exactly one part; a time out of date only makes the parts less even.

Each part keeps what its tests took (`APPKATA_DURATIONS=1`, the `durations-k` artifacts).
`scripts/ci_times.py durations RUN` gathers a run's into `tests/durations/`, to refresh the split
after tests are added or moved, or when the parts come apart.

`ci-times` also warns of a part past **5 minutes** (since #1163 a warning, where it was the
failure: the check that fails is "CI's time", above): the parts are then split again, by fresh times
or into more parts. The slowest
part more than **1.4 times** the quickest is a warning: one GitHub runner can be half again as slow as
another at setup and tests alike, so one run can't tell an uneven split from a slow runner, and a
warning that keeps coming back is the sign to refresh the times. Making a test itself quicker is the
owner's call. The count is written three times in [`ci.yml`](../.github/workflows/ci.yml) (the job's
name, its matrix and `APPKATA_PART`), which `tests/test_workflows.py` holds to one number: a matrix
of four over `k/5` would leave a fifth of the tests in no job, with every job green. It went from 4 to 5 when the four parts, at about 16 minutes of tests between them
and some 45 seconds of setup each, sat at the budget and failed it on a slow runner alone (CR1, #900). It went from 5 to 6
when U55's tests brought the five parts to an even 4m46s on average, and two of them past the budget on
slower runners (CR1, #956), from 6 to 7 when six parts each ran a few seconds past it (#1028), and from 7 to 8
when seven came to 4m27s to 5m29s, about 35 minutes between them, so that fresh times alone would have left
each part at the budget (CR1, #1163).
The script runs by hand too, on a run or a pull request (`scripts/ci_times.py --pr N`).

Within a part the tests run one at a time, without pytest-xdist. Measured on GitHub's runners when
a part's tests took about 22 seconds of a job's 70, two or four workers took about a third off the
tests. It hasn't been measured since, and the tests are now nearly all of a part: on run
53220145145 the parts took 3m58s to 4m56s, all but some 20 seconds of each in its test step. Two tests of
`test_sandbox_user_shaped.py` also fail under xdist: the launch their recording bwrap should see
isn't in its log. The parts keep to their 5 minutes without it.

## Coverage

Each part runs its tests under coverage.py (`APPKATA_COVERAGE=1`; the pin is `COVERAGE` in
`packaging/versions.env`, the settings `[tool.coverage.*]` in [`pyproject.toml`](../pyproject.toml)):
lines and branches of `src/` and `scripts/`, in pytest's process and in every Python process the
tests start that inherits its environment (`patch = ["subprocess"]`). A process started with an
environment of its own, or on the system's `python3`, isn't measured.

The `coverage` job combines the parts' data and runs
[`scripts/coverage_report.py`](../scripts/coverage_report.py) `report --check`:

- **By area**: line and branch coverage of each area's code ([`scripts/areas.py`](../scripts/areas.py),
  the same areas as the `area:` labels), in the job's summary and in `summary.md`.
- **A floor per area**, in [`tests/coverage-floor.json`](../tests/coverage-floor.json): an area below
  its floor in lines or branches fails the job, and so `ci`. `coverage_report.py floor` raises each
  floor to a run's measure less **3 lines and 3 branches**, rounded down to a tenth of a point, so
  run-to-run jitter doesn't fail a small area; it never lowers one. A floor is lowered only by hand,
  with the reason in the commit.
- **The changed lines**: of the lines a pull request adds or changes in `src/` and `scripts/`, how
  many tier 1 reaches, and a notice on each of the largest stretches it doesn't, which the pull
  request shows on those lines.
- **The impact on a pull request**: CI can't write to a pull request from a fork (its token only
  reads), so once CI is green its description ends with a **Test coverage impact** section holding
  what [`scripts/coverage_impact.py`](../scripts/coverage_impact.py) `--pr N` prints: each area's
  lines and branches before (master's last run whose `coverage` job passed) and after (the pull
  request's, on its head), for the areas that moved half a point or more and the total always,
  each figure after marked ⭐ from 95 %, 🟢 from 80 %, 🟡 from 60 % and 🔴 under it. A head whose
  run passed by the CI shortcut measured nothing, and the run that tested its tree is read in its
  place ("The CI shortcut", above). Two runs can be compared by id instead
  (`coverage_impact.py BASE_RUN HEAD_RUN`).
- **QML** isn't Python, and coverage.py can't read it: the `qml` area is listed with its file count
  and no figure, and has no floor. Its tests (`test_qml_slots.py`, `test_dialog_contract.py`, the
  layout and theme tests) drive the QML offscreen against a real Backend, which counts in
  `ui-backend`.

Coverage comes from CI's tier 1 only: a floor is raised from the `coverage` artifact of a CI run on
the commit it describes (`gh run download RUN -n coverage -D build/coverage-ci`, then
`coverage_report.py floor build/coverage-ci/totals.json`), never from a local run. The artifact
holds the HTML report (`html/index.html`), `totals.json`, `files.json` (each file's counts) and
coverage.py's own `coverage.json` (each file's lines and branches missed).

## The container runs

The package channels' runs ([`build.md`](build.md#testing-package-channels)) and the sandbox's
launcher runs ([`build.md`](build.md#running-from-source-tests-and-screenshots)) run on every pull
request and push to `master`, since the development machine has no room for heavy test runs (the
owner, 2026-12-22). Each run is a job of its own, a matrix like tier 1's parts: a failure names its
run on the Checks page, and `ci-tail.sh` posts that run's own last lines, which one job running the
runs in turn would bury under the runs after it; and together they take as long as the slowest, not
their sum.

- **`channels ubuntu`, `ubuntu-pk` and `mint`**: `scripts/test-channels.sh RUN`, a `--privileged`
  container of `ubuntu:24.04` or `linuxmintd/mint22.3-amd64` against local repositories only. About
  3 minutes and at most 2 GB of disk each (est.): the image and what the run installs into it.
- **`launcher` and `launcher-lmde7`**: `scripts/test-sandbox.sh RUN`, the generated launchers
  actually run, as an ordinary user, in a Linux Mint 22.3 or an LMDE 7 container, on the release's
  Python (`scripts/python-standalone.sh`, into `build/`; its tarball in `build/appimage-cache`,
  cached as the builds' is), each against its list of skips (`tests/skips/launcher-*.txt`). About 6
  minutes and 3 GB of disk each (est.): the image the script builds from the distribution's (with
  Firefox, gnome-keyring, the portal and Xvfb), and the Python.

A container shares the runner's kernel, and Ubuntu 24.04, the runner's system, restricts
unprivileged user namespaces by default (`kernel.apparmor_restrict_unprivileged_userns`), which
bwrap needs. Mint 22.3 and LMDE 7
boot without the restriction ([`testing.md`](testing.md#what-each-environment-boots-with)), so the
`launcher` job lifts it on its runner first, and prints what the runner had; the restriction is
`launcher-vm`'s to test, on Ubuntu's own kernel in a VM.

The images are the distributions' own, pinned by digest like every other input (`NOBLE_IMAGE`,
`MINT_IMAGE`, `LMDE_IMAGE`; "What the builds take from outside"), so a run that goes red has a
commit behind it; nothing of a run but the Python's tarball is cached. GitHub's runner has some 14 GB
of disk free; each run takes a small part of it, so no run frees the runner's preinstalled
toolchains, and none runs on the development machine instead.

## The tour

The `tour` job makes the Linux screenshots on every run, a pull request's included: every screen of
`src/appkata/tour.py` in both themes, at the design point (1920 × 1040), in tier 1's container
(`scripts/test-layout.sh`, [`build.md`](build.md#running-from-source-tests-and-screenshots)). In order:

1. **The demo data**, `build/tour-data`, by `scripts/tour-data.sh`: as the cache brought it when
   `scripts/demo_data.py` hasn't changed since it was made; made again from its own synced Catalog
   (`demo_data.py remake`, no network) when it has; else built and synced from GitHub with the job's
   token (`GITHUB_TOKEN`: the API's own limit, not the 60 an hour a runner's address shares), and kept
   only when `demo_data.py check` passes; and when that fails, restored from the snapshot in
   `tests/data/demo` (`demo_data.py restore`, no network) with a warning on the run. The cache is
   keyed on `demo_data.py`, so a change to it remakes the data from the entry before; GitHub drops an
   entry unused for 7 days, and the next run syncs afresh. A tag's run uses the cache too: the demo
   data isn't a release input, and a release's tour should show what `master`'s did.
2. **The tour and its layout check**: a text drawn outside its box fails the job.
3. **The screenshot text check**, `scripts/test-screenshot-text.sh` on every screen (tesseract, in a
   container built from tier 1's pinned Ubuntu 24.04, `NOBLE_IMAGE`, so what it reads changes only
   when the pin moves): a private name, another repository's address or a screen it couldn't read fails the
   job, before anything is uploaded.
4. **The `tour` artifact**: `dark/` and `light/`, kept 90 days, so a tag's lasts until its release is
   published and the site takes it. `site` publishes master's.
5. **The `tour.html` artifact**, for a review in the browser: `scripts/tour_page.py` writes one page
   with every screen inlined, those whose bytes differ from master's published tour first, each beside
   master's, then the new ones, the ones gone and, folded away, the rest. It is uploaded unzipped
   (`actions/upload-artifact`'s `archive: false`), so the run's list of artifacts opens it in the
   browser rather than downloading a zip. The screens that show the day (the Audit's) differ from
   master's whenever the two were made on different days. The job's summary, which a pull request's
   checks link to, names the screens that changed and links the page.

The job runs from `~/kata/AppKata`, a link to the checkout, so the paths the screens show read as on
a development machine (`~/kata/AppKata/build/tour-data/…`). In the first hour of a UTC day the tour
shows its times an hour behind UTC, since the Audit's day has no room for today's entries yet
(`demo_data.py offset`). It takes about 7 minutes (the tour 4½, the text check 1½), and isn't part of
`ci`: it holds the site, not a merge.

The Windows screenshots and the mockups stay committed; the Windows VM makes the Windows set
([`build.md`](build.md), "Windows"), never a GitHub runner.

## The trim's trace

`appimage-trace.yml` proves the AppImage's trim (`packaging/appimage-trim.txt`) on a runner, in the
Mint 22.3 desktop image: the demo data as the tour makes it, then the AppImage built twice, trimmed
and with nothing left out (`APPKATA_TRIM=0`), then `scripts/test-appimage.sh`'s `trace` and
`untrimmed` steps ([`build.md`](build.md#linux)). A run fails when AppKata used a file the trim
leaves out. A pull request that changes `packaging/versions.env`, the trim list, the AppImage's
build or test scripts (with `scripts/lib-python.sh`, which the build reads), the trace's tools or
the workflow runs it, and so does Run workflow on the Actions page. It isn't part of `ci`: a failure shows on the pull request's checks, and
holds no merge by itself.

## The Pages site

The repository's GitHub Pages site, at `https://<owner>.github.io/<name>/` (for this repository
https://mojokata.github.io/AppKata/), is built by [`scripts/coverage_site.py`](../scripts/coverage_site.py)
and published by GitHub Actions on each push to `master`. It has three pages:

- **Coverage** (`index.html`): the `coverage` job's figures by area against their floors, each area's
  files linked to their line-by-line report (`report/`), and each area's line and branch coverage
  over the pushes, with the sums *App* (every area but the scripts') and *Overall*. Beside it are
  `history.json`, a point per push (its commit, pull request, totals by area and findings by area),
  and `files.json`.
- **Hardening** (`hardening.html`, [`scripts/hardening.py`](../scripts/hardening.py)): each sweep
  of the review skill ([`REVIEW.md`](REVIEW.md)), a label `sweep:<name>` such as `sweep:CR1`: its
  anchor, the issue with that label and no parent, which is the sweep's own step, and its steps, the
  anchor's sub-issues titled "CR1.n …", each with the pull request GitHub links as closing it (a
  step the review skill cut into parts, "CR1.11 docs (1 of 2)", is shown as one step); each
  step's findings, the issues below it at any depth, with their severity (a body's "severity High",
  "Med" or "Low"), area (the `area:` label, else the step's) and state (open; waiting on the owner
  while it carries `refine`, `dismiss` or `question`; fixed; closed), a question answered (closed,
  and labeled `question`) left out; the coverage and findings by area; and the
  open issues labeled `gap` or `question` that aren't findings. With no sweep label on any issue the
  page shows no sweeps and the rest as usual. It reads the issues, not the project board. Only an
  issue's number, title, labels, state and severity reach the page; its body text doesn't.
  A closed step shows what changed in its areas at its pull request's merge, from the history.
  Each area also shows its mutation testing, from its latest record in `docs/hardening/mutation/`
  (its survivors of its changes), marked "baseline, changed since" when a module has changed since
  that record or isn't in it ([`testing.md`](testing.md#mutation-testing), `mutate.py stale`).
- **Screenshots** (`screenshots/index.html`): the Linux tour ("The tour", above), master's under
  `screenshots/master/`, replaced by each push, and each release's under `screenshots/<version>/`,
  kept; all listed in `screenshots/index.json`. `--screenshots DIR` adds the versions a folder holds
  (`DIR/<version>/…`) and replaces those already published: the `site` job puts its run's `tour`
  artifact in `DIR/master/`, and `coverage_site.py release-tours DIR` puts in `DIR/<version>/` each
  published release's tour the site doesn't hold yet, the `tour` artifact of CI's passing run of its
  tag (`gh run download`, with the job's token and `actions: read`). A release's tour joins the site at
  the first push to `master` after the release is published; one whose run or artifact is gone (90
  days) is named in a warning and left out, and the site is built without it. Each build also writes
  `screenshots/latest/`, a copy of the newest release's tour, or of master's while no release is on
  the site, and names its version as `latest` in `screenshots/index.json`; it is made afresh each
  time, never carried. The README's screenshot is `screenshots/latest/dark/A01-apps.png`, so the
  front page shows what users download once a release exists.

The `site` job builds it on every run, a pull request's included, after `coverage` and `tour`: it
downloads the `coverage` and `tour` artifacts, brings the published releases' tours (`contents: read`,
`actions: read`), reads the issues with the job's token (`issues: read`, `pull-requests: read`),
runs `scripts/public_text.py check` on the pages and keeps the site as the `site` artifact, so a pull
request's site can be downloaded and opened (`gh run download RUN -n site`). A fork's own pushes
skip both jobs (`github.event.repository.fork`): its site would name the fork, which the check refuses,
and a pull request from a fork runs in this repository, so it still builds the site. The `pages` job runs on
a push to `master` only, after `ci` and `site`: it alone has `pages: write` and `id-token: write`,
deploys to the `github-pages` environment, which takes deployments from `master` alone, and publishes
the `site` artifact with `actions/upload-pages-artifact` and `actions/deploy-pages`.

A Pages deployment replaces the whole site, so what the site keeps across pushes lives on the site
itself: each build reads `history.json` and `screenshots/index.json` (and the files it lists) back
from the published site and carries them into the new one, with this commit's point added last (a
commit already there, a run done again, moves to the end). A site that answers with neither file
starts afresh only while there is no site at all; any other failure to read them, or the issues,
fails the job in CI, so a bad moment never starts the history over. A run on `master` never cancels
another that is running (`concurrency`), so each build reads what the one before it published; of
several pushes waiting behind a running one, GitHub keeps only the newest, so the others add no
point.

The repository is `GITHUB_REPOSITORY` in CI. Run by hand, `coverage_site.py build` takes the
repository `APPKATA_REPO` names (`src/appkata_core/__init__.py`), reads the issues with `gh`'s token,
and builds a preview into `build/site/` from a `coverage` artifact:

```sh
gh run download RUN -n coverage -D build/coverage
python3 scripts/coverage_site.py build
```

`APPKATA_SITE` reads the history from another address (a local server, say).

## Signing

The AppImage is signed with the **release key**'s signing subkey, as a separate ASCII-armored
`AppKata-<version>-x86_64.AppImage.asc`. The AppImage's own bytes don't change, so its `.sha256`
describes the same file, and AppKata's updater, which skips `.asc` files (`assets.py`), is
unaffected. The main key stays offline with the owner; GitHub holds only a copy of the subkey, under
a passphrase of its own (GENESIS.md, step 7). A leaked copy is revoked and replaced without changing
the fingerprint users check.

Only the `sign` job sees the key:

- The subkey and its passphrase are secrets of the **`release` environment**, which deploys only for
  `v*` tags and only after the owner approves the run. The approval comes after both builds have
  finished, so the owner approves files whose SHA-256s are known: each build job posts them as a
  `sha256` notice, which `publish.sh release` shows before asking.
- The job checks out nothing and runs nothing it downloads. It takes the `appimage` artifact,
  checks it against its `.sha256`, imports the subkey into a throwaway keyring with the runner's
  own gpg, signs, verifies the signature and keeps the `.asc` as the `signature` artifact.
- The **`tags` ruleset** lets only admins create, move or delete a tag, so a release starts only
  when an admin tags it.

To check a download by hand:

```sh
gpg --import appkata-release-key.asc     # packaging/appkata-release-key.asc, or from keys.openpgp.org
gpg --verify AppKata-<version>-x86_64.AppImage.asc AppKata-<version>-x86_64.AppImage
```

The "Primary key fingerprint" `gpg` names must be the one the README publishes,
`A5C4 FAB7 54C2 34D3 8C98  3D94 02E7 71CD 068A 1ABD` (GENESIS.md step 7). Windows' installer isn't signed yet
(Authenticode needs a certificate, `build.md`, "Signing"); it has its `.sha256`.

## The draft, and publishing it

A published release reaches every AppKata at its next sync, since AppKata takes its own updates from
this repository's releases (R2.11). So CI makes a **draft**, which only the repository's
writers see, and the owner publishes it after the checks no runner can make
([`RELEASE.md`](RELEASE.md#4-the-field-test), 4: the field test by hand, which uses the draft's files).

`scripts/publish.sh` walks through it: `release` tags, waits for the run, shows the two `sha256`
notices, approves the signing and verifies the draft, and `publish` publishes it once the field test
is done. What each command does and refuses is in [`RELEASE.md`](RELEASE.md#8-what-publishsh-does).
`resume`, after a failed run is run again (`gh run rerun RUN`, with or without `--failed`), reads
each `sha256` notice from the attempt that built the file, since a job carried into a new attempt
keeps none.

The run of a tag keeps more than the release's files: the coverage report, the tests' times, the site
and the tour are its artifacts too. So the `release` job takes the three artifacts that hold the
release's files (`appimage`, `windows`, `signature`), each by its name, and names the five files to
`gh release create`; a download that names nothing takes every artifact the run holds, and `./*`
would attach them all. `tests/test_workflows.py`, in tier 1, reads the workflows for it: the
`release` job's downloads and its five files against the five `publish.sh verify` expects; of
every job, that a download names what it takes and that a job it waits for keeps it; and that no
other job makes or changes a release, by its steps' words or by its permissions (`contents: write`
is the `release` job's alone). The job itself runs only on a tag.

With **immutable releases** on (GENESIS.md, step 8), a published release's files and tag can't be
changed, and GitHub adds a release attestation (`gh release verify v<version>`). A bad release is
fixed by a new version, never in place.

## What the builds take from outside

Every input is pinned in [`packaging/versions.env`](../packaging/versions.env), next to the Python
and PySide6 the release carries: the python-build-standalone build and the SHA-256 of its tarball,
appimagetool and the AppImage runtime with their SHA-256s, and the Docker images by digest. pip
installs every package with `--no-deps` and its version, dependencies included. The workflow's
actions are pinned by commit SHA, and the repository refuses an action named any other way
(GENESIS.md, step 5). A pin changes only by a commit, so a release built twice from one
commit takes the same inputs, and a changed input shows in a diff. The container runs CI makes of
the distributions themselves (`channels` and `launcher`, "The container runs") take each distribution's
image by its digest too (the owner, 2026-12-23): a distribution's update reaches them only by the
commit that moves its pin, so a run that goes red always has a commit behind it.

`tests/test_pinned_inputs.py`, in tier 1, reads every file the builds and CI run, the container
runs' scripts among them, and the local desktop runs' (`test-appimage.sh`, `test-desktop-vm.sh`, which
take the same digests), and fails on an input named by something that moves: a URL through `latest` or
`continuous`, an image without its digest, a pip install that leaves a version or a dependency open,
a download pin without its SHA-256 or fetched without a check against it, appimagetool without
`--runtime-file` (without it, it downloads the newest runtime into the AppImage), an action without
its SHA. When it was written it found twelve, all since pinned. Reading the container runs' scripts
too (2026-12-23), it found two more, pinned the same day: the Neovim and Obsidian AppImages that
`test-sandbox.sh`'s `probe`, `gui` and `session` runs (local, the sandboxing experiment's) download
were the newest of the day, and are a fixed release each (`NVIM_URL`, `OBSIDIAN_URL`), checked against
its SHA-256 when it is downloaded and each time it is used; a file that isn't the pinned one stops
the run. Its list of what is still to pin is empty.

To move a pin: a release's asset SHA-256 is in GitHub's API (`gh api
repos/OWNER/NAME/releases/tags/TAG --jq '.assets[] | .name + " " + .digest'`); an image's digest is
the registry's `Docker-Content-Digest` for its tag (or a dated tag `pins-newest.py` chose), read
without a pull: an anonymous token from `auth.docker.io`, then a `HEAD` of
`registry-1.docker.io/v2/REPO/manifests/TAG` that accepts a manifest list. A multi-platform image is
pinned by its list's digest, from which `docker run` takes linux/amd64 on CI's runner; the
`linuxmintd` images are one amd64 image each. An action's SHA is `gh api repos/OWNER/NAME/commits/TAG --jq .sha`. Then run the builds and their tests, as for any
change to them.

## Caches

`build/appimage-cache` (Python, PySide6's wheels, appimagetool, the runtime; the coverage and
`launcher` jobs' Python too), tier 1's PySide6 folder (tier 1's and the tour's) and `build/wine-cache` are cached between runs, keyed on `packaging/versions.env` (and, for
the Windows build, its script and the `icuuc.dll` stand-in's source). A tag's run uses none of these: a
release is built from the pinned sources alone. The tour's demo data, `build/tour-data`, is cached on
tags too, keyed on `scripts/demo_data.py` ("The tour"). The pinned files are checked against their
SHA-256s each time they're used, cached or not.

## When a job fails

GitHub keeps a run's logs in storage that some networks can't reach. Each script step therefore tees
its output to `build/ci-<job>.log`, and when it fails, `scripts/ci-tail.sh` posts its last 40 lines
as one error annotation: the reason shows on the pull request's Checks page and through GitHub's API
(`gh api repos/OWNER/NAME/check-runs/JOB/annotations`). Steps run under `bash -eo pipefail`, so a
script's failure isn't hidden by the `tee`.

## What the workflows don't do

- **Signing Windows' installer** (Authenticode): [G#60](https://github.com/MojoKata/AppKata/issues/60), the code-signing certificate.
- **A signed `SHA256SUMS` covering every file**: [#1056](https://github.com/MojoKata/AppKata/issues/1056). A release has each file's `.sha256` and the
  AppImage's `.asc`, and no list of them all ([`gpg.md`](gpg.md)).
- **macOS**: `build.md`'s hand-off to a Mac stays as it is; a `macos-latest` job could sign and
  notarize once Apple's certificate is in secrets.
- **AppKata checking signatures itself**: it checks a release's `.sha256`, not its `.asc`; checking
  a publisher's signature is [#115](https://github.com/MojoKata/AppKata/issues/115) (`gpg.md`).
