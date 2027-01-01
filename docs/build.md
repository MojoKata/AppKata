# AppKata — Building

How AppKata's release builds are made and finished for each platform. Requirements are in
[`requirements/`](requirements/README.md) (packaging: R1.6).

Status: the Linux AppImage (`scripts/build-appimage.sh`, `scripts/test-appimage.sh`), the
Windows installer (`scripts/build-windows.sh`, `scripts/test-windows-vm.sh`) and the
macOS hand-off (`scripts/package-macos.sh`, `packaging/macos/mac-sign.sh`) exist. The steps
marked **(planned)** don't exist yet.

## Running from source, tests and screenshots

```sh
git submodule update --init coworker       # with a clone made without --recurse-submodules
coworker/bin/coworker status               # first, on any machine: what it needs, and what waits on a human
"$(scripts/python-standalone.sh)" -m venv .venv    # the release's Python (1.2)
(. packaging/versions.env && .venv/bin/pip install -e . "PySide6-Essentials==$PYSIDE" "shiboken6==$PYSIDE" "google-re2==$GOOGLE_RE2" $PYTEST)   # and its PySide6 and RE2
.venv/bin/python -m pytest                 # unit and integration tests (no network needed)
scripts/test-tier1.sh                      # the same in a container, on a host whose glibc is older than 2.34
scripts/test-clock.sh                      # tier 1 at seven times and zones: the day's start and end, a year's end, UTC+14, UTC-12
scripts/demo_data.py build build/tour-data && scripts/demo_data.py sync build/tour-data \
    && scripts/demo_data.py finish build/tour-data
scripts/tour-data.sh                       # or as CI makes it: kept, remade, synced, else from tests/data/demo
scripts/test-layout.sh                     # the tour in tier 1's container: no text drawn outside its box; screens in build/layout-tour
scripts/render-mockups.sh                  # the mockups made again (screenshots/mocks, screenshots/src/svg), in a container with pinned fonts and resvg
scripts/test-screenshot-text.sh            # after the committed screenshots are made again: no private name or other repository address in them
scripts/test-screenshot-text.sh build/layout-tour/*/*.png   # the same for a Linux tour
```

When `PYSIDE` moves, run the `pip install` line again: a `.venv` keeps the PySide6 it was made with
until then, and the tests fail on any PySide6 but the pinned one, since which of Qt's faults they
meet depends on the patch release (`tests/test_backend.py`).

What the machine needs for these (Qt's system libraries for the `.venv`, bubblewrap and
xdg-dbus-proxy for the sandbox, and the network hosts the scripts reach) is in
`.coworker/deps.json`, read by the [coworker protocol](https://github.com/MojoKata/coworker), which
AppKata carries as the `coworker/` submodule and calls only through it. `coworker/bin/coworker
status` is the first step on any machine. It checks the installed coworker, registers AppKata, and
lists what's waiting on a human, each with its command: installing coworker itself
(`coworker/bin/coworker install`), the host packages (the `sudo` part is the machine owner's), and
the hosts to open on a firewall. Each entry in `deps.json` says why it's there. CI runs the same
step unattended (`COWORKER_UNATTENDED=1`).

Which tests run when, on which environment, and how long each takes is in [`testing.md`](testing.md).
The sandbox's own runs are in containers and VMs (`scripts/test-sandbox.sh`; what each shows is in
[the sandboxing record](reviews/app-sandboxing-build.md), "Tests, in four tiers"): `launcher` (Linux Mint 22.3),
`launcher-lmde7` (LMDE 7), `launcher-vm` (Ubuntu 24.04 under KVM, the AppArmor profile applied),
`launcher-vm26` (Ubuntu 26.04 under its own bwrap profile), and on Mint 22.3 `filedialogs`,
`consumers`, `wayland`, `kwin` and `inputmethod`, with `filedialogs-lmde7` and `kwin-lmde7` on LMDE 7
(real toolkits, the real portal, headless sway, mutter and kwin, PipeWire, IBus and Fcitx 5). Each
verdict harness prints `EXPECTED: ok` or exits 1.
Start the launcher runs after any change to `src/appkata_core/sandbox.py` or `install.py`, and the
verdict harnesses after a change to the proxy rules, the shim, the marker or the launcher's
environment words. CI's `launcher` job runs `launcher` and `launcher-lmde7` on every pull request
([`github-workflows.md`](github-workflows.md#the-container-runs)); the VMs and the harnesses stay on
the development machine.

`--tour DIR` drives the real UI through every screen of the mockups (`src/appkata/tour.py`) and
saves `DIR/{dark,light}/<screen>.png`. It runs offscreen, so it works over SSH and in
containers. Its window is at the design point (R5.2.1): 1920 × 1040 offscreen and, on
Windows, what the screen leaves beside the taskbar (`test-windows-vm.sh` sets the VM's screen to
1920 × 1080 for it). Tier 1's container prefers Nimbus Sans for sans-serif, the font the Linux
screenshots were first taken with, and the Linux screenshots come from it (CI's `tour` job runs
`scripts/test-layout.sh`), so they're the same on any host, even one whose glibc can't run the
release's PySide6. `APPKATA_TOUR_THEMES=dark` limits it to one theme; `--tour-only A01-apps,C01-catalog`
to some screens. On each screen it saves, it checks every visible text against the card, chip,
menu or dialog it is drawn in (`src/appkata/layout.py`). It writes what runs past to
`DIR/layout.txt` and exits 1 if anything does, apart from what `STILL_OUTSIDE` in `tour.py` lists.
Before its first screen it checks the window's wall (R5.2.3; `WallCheck` in `tour.py`) in the build it
runs in, since the wall's network half runs Python on Qt's image thread, which a packaged build has
to be seen doing: an item handed a host's address must be refused and named in the log, and Markdown
and an app's icon that name a picture in a folder that isn't AppKata's must not read it, while a
control item with no wall before it does. `APPKATA_TOUR_UNC` names a picture on a file server to
check the same way (a Windows run), and `APPKATA_TOUR_UNC_CONTROL=1` hands it to the control item
too. The results are `DIR/wall.txt`, and one that doesn't hold is a fault like a text past its box.
`scripts/test-layout.sh` runs it on `build/tour-data` in tier 1's container, into
`build/layout-tour`. Run it after a change to the QML; CI runs it on every pull request, and the
screens it makes are the pull request's `tour` artifact ([`github-workflows.md`](github-workflows.md#the-tour)).
`tests/test_layout.py` opens the Install dialog with long values (Windows' paths, long names) and
checks it the same way in tier 1.

The Audit groups its entries by day, so the tour shows its times in UTC, but in the first hour of a
UTC day an hour behind it, where the day is ending (`scripts/demo_data.py offset`; `stage` would stop
there: today's entries have no room yet); `APPKATA_TOUR_OFFSET=+HH:MM` sets the zone.

`scripts/demo_data.py` runs AppKata's code, and the demo data has download filters, which run on
RE2 (R2.6.4): started on a Python without RE2's binding, such as the system's own `python3`, it
starts itself again on the release's (`scripts/python-standalone.sh`).

`scripts/demo_data.py sync` needs github.com. It syncs again any app whose sync failed (GitHub answers
5xx at times), and stops if one still has: its message would show in the screenshots.
`scripts/demo_data.py check DIR` says so of existing demo data, and `retry DIR` syncs those apps again;
`finish` checks that first. `scripts/test-layout.sh` and the Windows VM's tour first run `stage`,
which sets what the screens show of time as of that day: the minimum age, so that Zettlr's newest
release is held with 4 days to go, and the last sync and the Trusts', 50 minutes back. Then all of `check`:
it also takes each claim `screenshots/README.md` makes about a screen's data (`PROMISES` in the
script), works out what the app shows on Linux and on Windows that day, and stops on a claim the
data doesn't keep, apart from what `STILL_WRONG` lists (review 3, R3-24). Without a token, GitHub's API allows 60 requests
an hour per IP address, shared with everything else on that address; when it runs out,
AppKata reads releases from github.com's pages instead (R2.4.1), so the sync still
completes. `GITHUB_TOKEN=… scripts/demo_data.py sync DIR` uses the API throughout.

`scripts/demo_data.py snapshot DIR` keeps DIR's synced Catalog in the tree, as `tests/data/demo/`:
each app's row as sync left it (its release list as JSON), the AppStream ids, the Sources' forges and
the system's updaters in `catalog.json`, and the icons and hero images under `cache/`. `restore DIR`
builds and finishes from it, as `remake` does from DIR's own Catalog, without the network: CI's
fallback when GitHub can't be synced, and a way to try AppKata offline. Take a new snapshot when
the screens' releases should move, from data that passed `check`.

## Releasing

How a release is made, from the release pull request to publishing the draft, with each command
and what it prints: the owner's steps in [`RELEASE.md`](RELEASE.md), the agent's in
[`RELEASE_AGENT.md`](RELEASE_AGENT.md).

## Overview

| Platform | Built on | Output | Finished on |
|---|---|---|---|
| Linux x86_64 | Linux, in an Ubuntu 22.04 container | AppImage, AppKata's only Linux form (R1.6) | the same; tested in Mint/Ubuntu containers |
| Windows 10 22H2 x64 (Windows 11 isn't supported, R1.1) | Linux (PyInstaller + Inno Setup under Wine, in Docker) | `AppKata-<version>-setup.exe` | the same; tested in a Windows 10 VM; signing needs a code-signing certificate |
| macOS 13+ (universal2) | Linux: unsigned `AppKata.app` | `AppKata-<version>-macos-unsigned.tar.gz` | **a Mac** (an Intel MacBook is fine): `mac-sign.sh` → signed, notarized `AppKata-<version>.dmg` |

Every release file gets a `.sha256` next to it in `releases/`. On a release, CI also signs the
AppImage (`.asc`, [`github-workflows.md`](github-workflows.md)).

## Pinned inputs

Everything the builds, the tests and CI take from outside is pinned, so a release's signature vouches
for inputs the repository names: the Python, PySide6, google-re2 (RE2's own Python binding, which
runs download filters, R2.6.4) and every pip package (each `==` a version, with
`--no-deps`), the Docker images by digest, the AppImage tools by release and SHA-256, and CI's actions
by commit SHA. The mockups' renderer is pinned the same way, though no release holds what it draws:
resvg's two npm packages by version and the registry's integrity, and the fonts it draws with by
their Ubuntu packages' versions ([`scripts/render-mockups.sh`](../scripts/render-mockups.sh)). They live in [`packaging/versions.env`](../packaging/versions.env), in
[`scripts/build-windows.sh`](../scripts/build-windows.sh) (PyInstaller, truststore and PyInstaller's
dependencies) and [`scripts/test-windows-vm.sh`](../scripts/test-windows-vm.sh) (colorama), and in
[`.github/workflows/ci.yml`](../.github/workflows/ci.yml). A pin changes only by a commit;
`tests/test_pinned_inputs.py` fails on an input named by something that moves. The distributions'
images CI's container runs test on (the package channels' and the sandbox's, `scripts/test-channels.sh`
and `scripts/test-sandbox.sh`) are pinned by digest too, here and in CI alike, so a run that goes red
always has a commit behind it (the owner, 2026-12-23;
[`github-workflows.md`](github-workflows.md#what-the-builds-take-from-outside)). The local desktop
runs take the same digests from the same place: `scripts/test-appimage.sh` each distribution's
image, and `scripts/test-desktop-vm.sh` the Ubuntu 24.04 its QEMU and disk tools run on (the
distributions it tests are their ISOs, each checked against its SHA-256). The two apps the sandboxing
experiment's local runs put in a sandbox (`scripts/test-sandbox.sh` `probe`, `gui` and `session`:
Neovim's and Obsidian's AppImages) are pinned there as well, by release and SHA-256, and checked
against it each time they are used.

**The cooldown: a pin moves only to a release at least 14 days old** on the day it is pinned (the
owner, 2026-11-07). A bad release (yanked, broken or malicious) is mostly found and pulled within
days, and the wait keeps the builds off it. "Newest" means newest by version among the releases that
old: PySide6 6.11.3 came out after 6.12.0 and is still the older one. For a Docker image the age is
the day Docker Hub says a tag got it (the registry keeps no publish date, only the day the image was
built, which its builder sets; an image no tag holds any more is dated by that). An image moves to the
newest one its tag holds or held that is 14 days old: what the tag holds now, or one of the
repository's dated tags (`ubuntu:24.04`'s `noble-YYYYMMDD`, `HISTORY` in `pins-newest.py`), since Docker
Hub keeps no history of a tag. Without dated tags (`linuxmintd`'s), a tag that moved less than 14 days
ago keeps its pinned digest.

- **Checked by** [`scripts/pins-newest.py`](../scripts/pins-newest.py): for every pin, its age, the
  newest release old enough to move to, and the newest of all. For a download pinned by its GitHub
  release, only a release that carries the pinned file counts (an Obsidian release is sometimes
  without its AppImage). It exits 1 on a pin younger than 14 days. Preparing a release runs it ([`RELEASE_AGENT.md`](RELEASE_AGENT.md), 1, `pins`), and
  `tests/test_pins_newest.py` holds its list of pins to the files above, so a pin added later is
  checked too.
- **An exception** is the owner's: a security fix that can't wait 14 days, or a release a few days
  short that saves a round of pins (2026-11-08, for 0.1.0: Python 3.14.10, its `tobix/pywine` image
  and pytest 9.2.0, at 12 and 13 days). The commit that pins it says so, and
  `pins-newest.py --allow NAME` passes it until it is old enough.
- **Ceilings** come before age: PySide6 stays below 6.13, since Qt 6.12 is Qt's last version for
  Windows 10 (`packaging/versions.env`), and Python stays in `PY_SERIES`. `tobix/pywine` moves with
  `PYTHON_BUILD`: `build-windows.sh` stops unless the image carries the release's Python.
- **Moving a pin** is a commit of its own, proven like any change: the tiers, the AppImage and the
  installer, and the AppImage trim's trace after a Qt or Python change (`packaging/appimage-trim.txt`).
  The newest eligible release isn't always one that fits: check that it meets what the packages
  that use it require (PyPI's `requires_dist` for each).

## Linux

### AppImage

```sh
scripts/build-appimage.sh      # → releases/AppKata-<version>-x86_64.AppImage + .sha256 (about 63 MB)
scripts/test-appimage.sh       # runs it in Mint containers, checks what it takes from the host, starts it on each 1.1 desktop,
                               # and traces what AppKata uses of it (none of what the build leaves out)
```

`build-appimage.sh`:

1. Downloads the **python-build-standalone** CPython that `packaging/versions.env` pins
   (`PYTHON_BUILD`, R1.2) for x86_64 (glibc 2.17+), and checks it against the SHA-256
   pinned there.
2. Installs **PySide6-Essentials** and its `shiboken6` into it from PyPI, at the version pinned there,
   and **google-re2** (`GOOGLE_RE2`), whose one module holds RE2 and takes from the computer only
   glibc and the GCC runtime; the build stops unless it loads on the container's glibc. It
   adds the five xcb-util libraries Qt's X11 plugin needs and no Debian-family desktop installs
   (`libxcb-cursor`, `-icccm`, `-keysyms`, `-image`, `-render-util`; review 3, R3-32). Then it
   **leaves out what AppKata doesn't use**, as `packaging/appimage-trim.txt` lists it
   (`scripts/appimage_trim.py apply`): Python's IDLE, Tcl/Tk and tkinter, pip, dbm's
   ndbm, pydoc's help texts, headers and shared libpython; PySide6's tools for building Qt programs
   (Designer, Linguist, the QML tools, headers, type descriptions), its type stubs and Qt's test
   modules; the Qt modules, QML modules and plugins AppKata doesn't load (SQL, XML, printing, the
   virtual keyboard, particles, Lottie, most of Qt Labs); the Quick Controls styles other than
   Basic, which AppKata sets; the Wayland compositor side, and the platforms for a screen without a
   desktop session (EGLFS, the frame buffer, VNC); Qt's translations. The build
   stops if a line names nothing in the AppDir (a Qt or Python update renamed the part, which would
   otherwise come back unnoticed), or if a library it keeps links one the list leaves out.
   `APPKATA_TRIM=0` leaves everything in, for the trace below to compare; that build goes to
   `build/AppKata-<version>-untrimmed-x86_64.AppImage`, never to `releases/`.
3. Copies `src/appkata` and `src/appkata_core`, precompiles everything, and adds `AppRun`
   (which sets `PYTHONDONTWRITEBYTECODE`), the desktop entry, the SVG icon and a 256 px PNG rendered
   from it (for the first-start install, R2.11.3.1).
4. Writes the **license files** into `usr/share/licenses/appkata`: AppKata's `LICENSE` as
   `LICENSE.txt`, and `THIRD-PARTY-NOTICES.txt`, every part the AppImage carries that others made
   (Python and the libraries it is built with, Qt, PySide6, ICU, the xcb-util libraries, RE2, and the
   `messages.py` copied into AppKata's own code from EpiphanySoft/agents) with its
   license, the license's text and where its source is ("License files", below). The build stops
   if a library in the AppDir is a part the notices don't give.
5. Packs it with **appimagetool** (run with `--appimage-extract-and-run`, so FUSE isn't needed
   on the build machine), giving it the AppImage runtime with `--runtime-file`, and writes the
   `.sha256`. Without a runtime file appimagetool downloads the newest itself.

Everything the build takes from outside is pinned in `packaging/versions.env` ("Pinned inputs", above): the Python, the
appimagetool release and the runtime, each with its SHA-256 (checked every time it's used), and the
Docker images by digest. A pin changes only by a commit there; `tests/test_pinned_inputs.py` fails
on an input named by a tag or a release that moves (`continuous`, `latest`, an image without its
digest, a pip install without `--no-deps` and a version for each package). Downloads are cached in
`build/appimage-cache`. The build runs in an Ubuntu 22.04 container (`appkata-build-jammy`, from
`JAMMY_IMAGE`): PySide6 6.10 and later need glibc 2.34, which an older build host lacks, and
Ubuntu 22.04's 2.35 is the oldest R1.1 supports, so the result runs on every platform R1.1 names (it
was built on Rocky Linux 9 until RPM support retired). Everything else the AppImage needs it takes
from the desktop: the libraries in `packaging/appimage-host-libs.txt` (R1.6).

`test-appimage.sh` starts a Linux Mint 22.3 container offscreen, checks `--version`, runs part of the
screenshot tour on the demo data (`build/tour-data`, or the folder given), then copies the AppImage
to `/tmp` and runs `--install-self` (R2.11.3.1): it checks the copy and its
`AppKata.AppImage` link in `~/bin/apps/appkata/`, `appkata.desktop`, both icons, and that the
installed copy starts. Screenshots land in `build/appimage-test/`. The tour runs offscreen, so two
more steps check what a desktop session loads (review 3, R3-31, R3-32):

- **hostlibs**: a probe in the Mint 22.3 desktop image loads the X11 and Wayland plugins, the image,
  icon and input-method plugins and Qt's TLS backend; `scripts/appimage_host_libs.py` checks that
  everything they and the tour need from the host is in `packaging/appimage-host-libs.txt`, and that
  each listed one is still needed.
- **desktops**: AppKata started as a user would, on X11 (Xvfb) and on Wayland (weston), in the
  desktop package sets of the platforms R1.1 names: Ubuntu 22.04 and 24.04 (`ubuntu-desktop-minimal`),
  Linux Mint 22.3 and LMDE 7 (`mint-meta-cinnamon`). Each must keep running, load the session's Qt
  plugin, show a window on X11, and load no host library that the desktop's own packages don't
  provide. The images (`appkata-desktop-*`, 2 to 4 GB each) are built once for their recipe, each
  from its distribution's pinned image (`JAMMY_IMAGE`, `NOBLE_IMAGE`, `MINT_IMAGE`, `LMDE_IMAGE`) and
  tagged by the recipe's hash: a pin that moves builds a new one, and the old one stays until
  someone removes it. Until RPM support retired, Fedora 39 and 44, Rocky 9 and Debian 12 ran in
  this step too.

- **trace**: in the Mint 22.3 desktop image, `scripts/appimage_trace.sh` runs the AppImage the ways
  AppKata is used, under `strace`. The runs are the whole tour in both themes offscreen and in the
  dark theme on X11, the first-start screens, AppKata started on X11 and on Wayland, `--version`
  and `--install-self`, and a probe. The probe loads every plugin of the kinds a desktop session
  loads and Qt's TLS backend, and opens the file, folder and message dialogs both as Qt's own and
  as GTK's. Qt and Python load most parts only when they're first used, so a part the build left
  out that's needed after all would show only on the screen, the session or the dialog that uses
  it. `scripts/appimage_trim.py check` fails if any run used a file the list leaves out: opened it,
  mapped it to run, or looked for it and didn't find it. A library that's only opened isn't used:
  Qt opens every plugin in a folder to read its metadata. A line marked `?` is one AppKata looks for
  and does well without (Qt's translations), reported but not failed. Each run is given a session
  bus, as a desktop session has, and 15 minutes, and must end as it should: the sessions still
  running when stopped, the dialogs and TLS working, both tours saving screens, no traceback.
  `tests/test_appimage_trim.py` (tier 1) checks before any build that no QML or PySide6 module
  AppKata imports is on the list.
- **untrimmed** (not run by default): the same trace of the `APPKATA_TRIM=0` build. It lists the
  largest files no run used, the candidates for the list, and fails like `trace` if a run used a
  file the list leaves out. Run it when the list changes or Qt or Python is updated.

CI's `appimage-trace` workflow runs `trace` and `untrimmed` on a GitHub runner whenever a pull
request changes the pins, the trim list or these tools ([`github-workflows.md`](github-workflows.md#the-trims-trace)).

`APPIMAGE_STEPS="mint hostlibs desktops trace"` picks the steps.

appimagetool embeds the static type-2 runtime, so the AppImage needs only `fusermount` or
`fusermount3`, not `libfuse2`: checked on Ubuntu 24.04 with only `fuse3` installed. Without FUSE
at all (some containers), `./AppKata-*.AppImage --appimage-extract-and-run` works too.

### Testing package channels

```sh
scripts/test-channels.sh                 # all runs: ubuntu ubuntu-pk mint
scripts/test-channels.sh ubuntu mint     # some of them
```

Each run starts a disposable container with `--privileged` (flatpak's bubblewrap needs to make
namespaces) and runs `scripts/channels_e2e.py` as root against local repositories only, so no test
needs Flathub. CI's `channels` job runs each on every pull request
([`github-workflows.md`](github-workflows.md#the-container-runs)):

| Run | Image | Covers |
|---|---|---|
| `ubuntu` | ubuntu:24.04 | apt through the command line; a local Flatpak remote with a hand-built runtime and app |
| `ubuntu-pk` | ubuntu:24.04 | apt through PackageKit (`packagekitd` on a private system bus); adopting and uninstalling the distribution's `hello` |
| `mint` | linuxmintd/mint22.3-amd64 | apt through the command line |

The dnf runs (Fedora, Rocky Linux) retired with RPM support (R1.1) and come back with it.

Package steps: install, a pending update, update, the metapackage refusal, the cascade
confirmation, waiting for a held lock, adopting, uninstalling. Flatpak steps: install, a pending
update that adds a permission, update, the version log, mask and unmask, an update made outside
AppKata recorded in the Audit, uninstall, adopting.

### No Flatpak

AppKata isn't built as a Flatpak (R1.6). To do its job from inside the sandbox it would
need the home folder (portable installs into `~/bin`), `--talk-name=org.freedesktop.Flatpak` (to run
host commands with `flatpak-spawn --host`) and `--system-talk-name=org.freedesktop.PackageKit` (package
channels, 16). That is the sandbox opened to the host, which Flathub is unlikely to accept and which
leaves the Flatpak no safer than the AppImage.

### No `.deb` or `.rpm`

A system package would put AppKata in the app menu with no first-run step. But it can't update
itself without competing with the package manager, so AppKata would only notify about its own
updates, unless it also published apt and dnf repositories. The AppImage carries everything AppKata
needs, updates itself (R2.11.3) and offers to install itself into the app menu on first start
(R2.11.3.1), so it is AppKata's only form on Linux (R1.6).

### License files

Both builds carry AppKata's license and the notices of every part they carry that others made
(the walk thru of 2026-10-30, item 1; [`reviews/followups-license-files.md`](reviews/followups-license-files.md)).
`scripts/third_party_notices.py write` puts them together from two sources:

- **`packaging/licenses/`**, made by `scripts/third_party_notices.py refresh` from the sources of the
  versions the builds pin: Qt's (each repository's `qt_attribution.json` and `LICENSES/`, at the tag
  `PYSIDE` names), PySide6's, the Python build's (python-build-standalone's full archive of
  `PYTHON_BUILD`), the ICU in Qt's Linux wheel, what the Windows Python leaves out of its own
  `LICENSE.txt`, and RE2's, with Abseil's and pybind11's, which google-re2's module is built with
  (RE2 of the day `GOOGLE_RE2` ends in, and the versions its `MODULE.bazel` names).
  `packaging/licenses/SOURCES` records the versions; when one in
  `packaging/versions.env` changes, `tests/test_third_party_notices.py` fails until the refresh runs
  (it needs the network and Docker) and its result is committed.
  - `messages.txt` there is the license of code copied into AppKata's own source:
    `src/appkata_core/messages.py`, a copy of `messages/messages.py` of EpiphanySoft/agents, under
    the MIT license. It is the `LICENSE` of the `agents/` submodule at its pin, kept here as the copy
    is kept in `src/`: a build takes nothing from `agents/`, so its notices don't depend on what a
    checkout has there. MIT asks that its copyright line and its text go with every copy, so
    both builds' notices have a section for it, "messages.py, from EpiphanySoft/agents".
    `packaging/licenses/SOURCES` names the copy, and `tests/test_third_party_notices.py` holds the
    kept text to `agents/LICENSE` byte for byte: when the pin moves to another `LICENSE`, copy it
    again (the refresh does).
- **What the build's own inputs carry**, copied as it runs: the xcb-util libraries' Debian copyright
  files, and on Windows the Python's `LICENSE.txt` and truststore's and PyInstaller's licenses.

`scripts/third_party_notices.py check` then takes every library in the build (ELF or PE) to the one
part whose section gives its license, and every Qt library to a module of the Qt repositories the
notices list; the build stops on a library no part takes. A new input that brings a library, or a
Qt module from another repository, needs a part in `PARTS` or a repository in `QT_REPOS` first.
The copied `messages.py` is no library, and neither is truststore: `check` asks for the section of
each and takes no file of the build to it. Code copied into AppKata's source later needs its entry
in `SOURCES` (`COPIED`), its kept text and its part in `PARTS`.

## Windows

### The installer

```sh
scripts/build-windows.sh     # → releases/AppKata-<version>-setup.exe + .sha256 (about 36 MB; 1–2 minutes)
```

1. **PyInstaller under Wine** (`PYWINE_IMAGE` in `packaging/versions.env`, `tobix/pywine` by digest)
   builds the one-folder app `build/windows/dist/AppKata/appkata.exe` from
   `packaging/windows/appkata.spec`, with PyInstaller and its dependencies, PySide6-Essentials,
   `truststore` and google-re2 pinned (the last in `packaging/versions.env`, as the AppImage's is)
   and installed with `--no-deps`. The script first checks that
   the image's Python is `PYTHON_BUILD`'s version, the one the AppImage carries (R1.2). `truststore` makes
   Python check TLS certificates with Windows itself: Python's own check sees only the root
   certificates already in Windows' store, and downloads from GitHub's file host failed without it. It bundles every module of `appkata`
   and `appkata_core` and the QML files (`_internal/appkata/qml`). pip downloads are cached in
   `build/wine-cache`.
   - Qt 6.10+ imports Windows' own ICU (`icuuc.dll`), which Wine lacks.
     Without it Qt won't load under Wine, and PyInstaller's Qt hook warns but collects no Qt
     plugins or QML, so the app can't start. The script compiles a stand-in
     (`packaging/windows/icuuc-stub.c`, MinGW in a `debian:12` container, `MINGW_IMAGE`) into Wine's `system32`
     for the build only.
   - The script stops if the bundle lacks Qt's Windows platform plugin or the Basic controls. It
     also stops if the bundle carries any ICU DLL, the stand-in among them: the installed app
     must use Windows' own ICU.
   - google-re2's wheel for Windows keeps the C++ runtime library its module is linked to outside
     the package, under a name of its own (`google_re2.libs\msvcp140-<hash>.dll`), and the module
     looks for it there. The spec takes that folder as it is, and the script stops if the bundle
     lacks the module (`_internal\re2`) or the library.
2. The script removes the Qt parts AppKata doesn't use (translations, Quick 3D, PDF, the
   virtual keyboard, the software OpenGL fallback), leaving about 135 MB unpacked, and writes the
   **license files** beside `appkata.exe`, where Setup installs them: `LICENSE.txt` and
   `THIRD-PARTY-NOTICES.txt` (Python, Qt, PySide6, RE2, truststore, PyInstaller's bootloader, the Visual
   C++ runtime, and the `messages.py` copied into AppKata's own code from EpiphanySoft/agents; "License
   files", below). The build stops if a library in it is a part they don't give.
3. **Inno Setup under Wine** (`amake/innosetup` by digest, `INNOSETUP_IMAGE`) builds the installer from
   `packaging/windows/appkata.iss` (R15.10):
   - **Just me** by default, with no UAC prompt, into `%LOCALAPPDATA%\Programs\AppKata`
     (`PrivilegesRequired=lowest`). The dialog, or `/ALLUSERS`, installs for **Everyone** into
     `Program Files`.
   - A Start-menu shortcut with the AppUserModelID `AppKata.AppKata`, and the `appkata://`
     handler (`Software\Classes\appkata`, in HKCU or HKLM to match).
   - Its Uninstall entry is `{8E3B9C51-6A2D-4F7E-B1C4-3D5A7E9F0B12}_is1`, which AppKata reads
     to adopt its own installation (R2.11.5). Don't change the `AppId`.
   - `/RELAUNCH=1` starts AppKata again when Setup finishes, even with `/VERYSILENT`; AppKata's
     own updates use it. It starts it with `--after-update`: a start with it opens no window when
     a Quit confirmed while Setup ran waited for Setup (R2.11.5), and is a plain start otherwise. Setup starts it as the user who started Setup (`runasoriginaluser`),
     which it can do only when it asked for administrator rights itself: so AppKata starts Setup
     without them, with `/ALLUSERS` for Everyone, and never elevated (R2.11.5). AppKata stays open
     and waits for Setup's first process, which lives until Setup has ended: Setup's Restart
     Manager pass closes AppKata, and a Setup that ends with AppKata still open installed nothing.
   - Before it changes anything (`PrepareToInstall`), Setup asks Windows whether an `appkata.exe`
     of the folder it installs to runs in another session: another account's AppKata on an
     Everyone install, which Restart Manager can't close. It then installs nothing (exit code 7
     when silent) and, with `/RELAUNCH=1`, starts the installed AppKata again with
     `--setup-stopped=other-account`, which tells the user why (R2.11.5): it hands the reason to
     the AppKata that is waiting for Setup. When none is open (a Quit that waited for Setup has
     gone ahead), that start opens no window and keeps the reason in AppKata's record, for the
     next start to say once.
   - `appkata.exe` is the first line of `[Files]`, alone, and the older version's files
     (`_internal`) are deleted by its `AfterInstall` (`DeleteOlder`), not by `[InstallDelete]`,
     which runs before any file. Windows replaces no running program's file, so an AppKata of
     that folder that is still open after Restart Manager's pass (`/NOCLOSEAPPLICATIONS`, the
     wizard's "Do not close", any session) stops Setup at its first file with nothing changed:
     exit code 5 with `/SUPPRESSMSGBOXES`, the Abort/Retry/Ignore box without. Inno Setup 6.7.1
     has no step of `[Code]` that can stop it there: an exception in a `Check:` or a
     `BeforeInstall:` is logged and Setup goes on (tried in the VM). An AppKata that Restart
     Manager fails to close ends a `/SUPPRESSMSGBOXES` Setup before that, by Inno Setup's own
     default (Abort, exit code 5, nothing changed). With `/RELAUNCH=1`, a Setup that stopped
     once it began to install starts the installed AppKata again to say why (`DeinitializeSetup`):
     with `--setup-stopped=held-by-another-account` where an `appkata.exe` of that folder runs in
     another session, which it looks for in Windows' own list of programs too (`ListedElsewhere`,
     no WMI: the case where `PrepareToInstall` couldn't list them and went on), and with
     `--setup-stopped=failed` otherwise (R2.11.5). A reason is one word of ASCII letters, digits, `-`
     and `_`, up to 64 characters, and every later version's Setup keeps to that form: the
     AppKata it starts is the installed, older one, which takes a word it doesn't know and ends
     at a value of any other form.
   - The uninstaller removes the start-at-login entry, offers to delete `%LOCALAPPDATA%\AppKata`
     (No by default, and kept when silent), and says the apps AppKata installed stay installed.
     The entry and the folder are those of the account the uninstaller runs as: for an Everyone
     install that is whoever answered the UAC prompt. Another account's entry stays, and an
     AppKata that starts in that account removes one whose program is gone (R15.14).

`packaging/windows/appkata.ico` is made from `src/appkata/qml/assets/appkata.svg` with
`.venv/bin/python packaging/windows/make_ico.py`; run it again when the logo changes.

Silent installs, as AppKata's own update and the test use them:

```
AppKata-<version>-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER   (or /ALLUSERS: Setup asks for administrator rights)
```

### Signing (when a certificate is available)

Authenticode-sign `appkata.exe` before step 3 and the installer after it, with `osslsigncode`
or `jsign` and a timestamp server. Until then Windows shows "Unknown publisher", and SmartScreen
warns when the installer is downloaded with a browser.

### Testing in the VM

```sh
scripts/test-windows-vm.sh                    # install, check, uninstall
scripts/test-windows-vm.sh --shots            # also the screenshot tour → screenshots/windows/{dark,light}
scripts/test-windows-vm.sh --shots --tour-only A01-apps,C01-catalog
scripts/test-windows-vm.sh --tests            # also the unit tests, with Python on Windows (pytest's output: build/windows-tests.txt)
scripts/test-windows-vm.sh --e2e              # also real installs from GitHub (scripts/windows_e2e.py)
```

It uses the shared VM (below), starting it if needed, and:

1. Copies the newest `releases/AppKata-*-setup.exe` to `C:\Users\Public\appkata-test`.
2. Installs for the current user, silently, **without administrator rights**. The VM's SSH
   session is elevated, so Setup is run as a scheduled task in the signed-in console session
   with a limited token, as a normal user would run it.
3. Checks the files (including the QML), the HKCU Uninstall entry (and that there's none in
   HKLM), the `appkata://` handler and the Start-menu shortcut, and that `appkata.exe`
   starts and exits cleanly.
4. With `--shots`: copies the demo data (`build/tour-data`, from `scripts/demo_data.py`) with
   its absolute Linux paths rewritten for the VM, runs `appkata.exe --tour` in the console
   session and copies the screenshots back. The tour gets a neutral account's folders,
   `C:\Users\you` (made for the run, removed after), so the paths the screens show are the
   mockups', not the VM's account. The VM's screen is 1920 × 1080 while the tour runs
   (`scripts/windows-display.ps1`, not saved, since the VM can be shared), and the screens must
   come back 1920 × 1040. It prints the tour's `layout.txt` and fails if the tour found a text
   drawn outside its box, after uninstalling. Session 0 (plain SSH) has no real
   display: there the dialogs land off-center. The demo data was made on Linux, so its installed apps show
   Linux file kinds (AppImage, .deb); the Windows-only screens are `W01` to `W03` and `W07` (`WINDOWS_STEPS` in `tour.py`), and the
   Linux-only ones (`LINUX_ONLY` in `tour.py`: the sandbox, package channels, the AppImage's first
   start) are left out.
5. With `--tests`: unpacks the Python the release carries, python-build-standalone's Windows build of
   `PYTHON_BUILD`, checked against `PYTHON_WINDOWS_SHA256` (`packaging/versions.env`), into
   `C:\Users\Public\appkata-py`, adds pytest as `PYTEST` pins it, colorama, truststore and
   google-re2, each pinned, and stops unless that Python is `PYTHON_BUILD`'s version. It makes them again when a pin
   moves (`pin.txt` there). It copies every file git lists but the screenshots' images, the submodules'
   files too (`agents/`, `coworker/`: a test reads `agents/skills/pr-stack/same_tree.py`), into the
   VM account's own profile (`%USERPROFILE%\appkata-test\src`: the tests' temp place is in the copy,
   and under `C:\Users\Public` any signed-in user can replace a folder above a test's, which three
   tests of an install for everyone refuse), and runs the whole suite there. `tests/test_windows.py` has tests that run
   only on Windows: a portable app with its junction, Start-menu shortcut, `.cmd` command link
   on the PATH and a running copy that blocks its update; an app for everyone in locked-down
   folders; the registry entries; Authenticode and the Mark of the Web; which programs need the
   Visual C++ run-time. The trust tests need
   Git for Windows, which `--e2e` installs.
6. With `--e2e`: installs and uninstalls real releases through AppKata's own code: ripgrep
   (portable `.zip`), hyperfine (a `.zip` that needs the Visual C++ run-time: it's flagged, fails to
   start, then AppKata installs Microsoft's run-time, which stays installed, and it starts), WinMerge (Inno Setup, just me), KeePassXC (`.msi`, everyone, signed),
   MarkText (NSIS by electron-builder, just me), and Git for Windows (Inno Setup, everyone; left
   installed). Each checks the scope, the Uninstall entry, the signature, and that the
   uninstall removed it.
7. Uninstalls silently and checks that everything above is gone.

What these can't cover headless: a UAC prompt a person answers, SmartScreen's warning with the
Mark of the Web on, Windows 11's Snap Layouts (only the hit test that enables them is checked),
and Squirrel and `.msix` installs (no small FOSS release to test with).

Windows on arm64 isn't supported (R1.1).

## macOS

The Linux build can't sign for Apple, so the release has two halves.

### 1. On the Linux VM: the hand-off tarball

The macOS build step (planned) assembles `build/macos/AppKata.app`:

- a universal2 (x86_64 + arm64) Python runtime from `python-build-standalone`,
- PySide6 universal2 wheels (`pip download --platform macosx_…_universal2 --only-binary=:all:`),
- AppKata's code, precompiled to `.pyc`, with `PYTHONDONTWRITEBYTECODE=1` set by the
  launcher, because anything written into the bundle after signing breaks the signature,
- a compiled (Mach-O) launcher as `Contents/MacOS/AppKata`, and `Info.plist` and
  `AppKata.icns`; no data files in `Contents/MacOS`.

Then:

```sh
scripts/package-macos.sh            # → releases/AppKata-<version>-macos-unsigned.tar.gz + .sha256
```

It refuses bundles with broken symlinks, warns about bytecode caches, and packs
`AppKata.app`, `mac-sign.sh`, `entitlements.plist` and `README-macos.txt` into one
folder, `AppKata-<version>-macos/`.

### 2. On the Mac: signing, notarizing, the .dmg

**One-time setup on the Mac**

1. `xcode-select --install` (Command Line Tools: `codesign`, `notarytool`, `stapler`).
2. A **Developer ID Application** certificate with its private key (a `.p12` from the Apple
   Developer account) imported into the login keychain. If macOS says it isn't valid, install
   Apple's "Developer ID - G2" intermediate certificate from
   <https://www.apple.com/certificateauthority/>.
3. Notarization credentials, saved in the keychain:
   ```sh
   xcrun notarytool store-credentials appkata-notary --apple-id you@example.com --team-id TEAMID
   ```
   It asks for an app-specific password (appleid.apple.com → Sign-In and Security →
   App-Specific Passwords). An App Store Connect API key works too
   (`NOTARY_KEY`, `NOTARY_KEY_ID`, `NOTARY_ISSUER`).

**Each release**

1. Copy the **`.tar.gz` file and its `.sha256`** to the Mac (AirDrop, USB, `scp` of the
   file). Don't copy an unpacked folder: shared folders and some copy tools drop the
   symlinks the Qt frameworks need.
2. Unpack and check:
   ```sh
   shasum -a 256 -c AppKata-*-macos-unsigned.tar.gz.sha256
   tar -xzf AppKata-*-macos-unsigned.tar.gz
   cd AppKata-*-macos
   ./mac-sign.sh --check --profile appkata-notary
   ```
   `--check` changes nothing. It checks:
   - the Mac (macOS 13+, the Command Line Tools),
   - the bundle (Info.plist, the Mach-O launcher, no broken symlinks, no data files in
     `Contents/MacOS`, both architectures in every binary, free space),
   - the certificate (valid, with a trial signature that needs the timestamp server),
   - the notarization credentials (a call to Apple's notary service).
3. Sign, notarize and build the disk image:
   ```sh
   ./mac-sign.sh --profile appkata-notary
   ```
   After a summary and a confirmation it:
   1. signs every library, framework and executable from the inside out, with the hardened
      runtime and a secure timestamp (`entitlements.plist` for executables),
   2. verifies that every binary has a valid signature, a timestamp and the same Team ID,
   3. notarizes the app and staples its ticket (so it opens offline once copied out of the
      `.dmg`),
   4. builds `AppKata-<version>.dmg` (the app and an Applications shortcut), signs it,
      notarizes it and staples it,
   5. checks both with Gatekeeper (`spctl`: "Notarized Developer ID") and writes the
      `.sha256`.

   Notarization usually takes 1–10 minutes per upload. Everything is logged to
   `mac-sign-<date>.log`.
4. Publish `AppKata-<version>.dmg` and `AppKata-<version>.dmg.sha256`. Opening the `.dmg` on
   another Mac is a good final check.

**When something fails**, the script stops with what went wrong and what to do. It never
publishes anything, and it's safe to run again from the start. Common cases:

| Message | Cause |
|---|---|
| Broken symlinks | The folder was copied instead of the `.tar.gz`. |
| Binaries missing an architecture | A build problem: ask for a new tarball. |
| Certificate isn't valid | The intermediate certificate is missing, or the certificate has expired. |
| Trial signature failed | The keychain is locked, or the timestamp server can't be reached. |
| Notary credentials rejected | The app-specific password changed, or a new Apple agreement needs accepting. |
| Apple rejected the app (Invalid) | Apple's report (`notary-app-<id>.json`) lists each problem; a build fix is needed. |

`./mac-sign.sh --no-notarize` signs and builds the `.dmg` without contacting Apple, for a
local look; it opens only with right-click → Open.

**Testing.** `mac-sign.sh` was exercised on Linux against stubs of the macOS tools (success,
and each failure above). Its first run on a real Mac is the real test. On an Intel Mac, only
the x86_64 half of the app can be run; test the arm64 half on an Apple silicon Mac or a
`macos-14` CI runner.

## Shared Windows test VM

The Windows tests run in a Windows 10 Pro 22H2 VM that the machine's other projects can share, by
the [coworker protocol](https://github.com/MojoKata/coworker) (the `coworker/` submodule;
`coworker/bin/coworker status` first). It is `win10` in `$COWORKER_HOME/vms` (`~/coworker/vms` unless `COWORKER_HOME` says
otherwise; `WINDOWS_VM` names another VM), and its folder's `vm.env` says how to reach it: its
container, SSH port, account and key, the same for every project. `scripts/test-windows-vm.sh` runs
under `vms run`: it claims the VM under the checkout directory's name (`AppKata`) with what
`.coworker/deps.json` says AppKata needs of it (`"vms"`: Windows 10 Pro 22H2, build 10.0.19045 or
later), refuses if another project needs something that can't also hold, holds the VM's lock for the
whole run (another project's run waits, or AppKata's waits for it), starts it if it isn't running
and checks the guest, and stops it at the end if this run started it (`--keep-vm` leaves it
running). AppKata's files go in `C:\Users\Public\appkata-test` and `appkata-py`, and the copy of
the sources the tests run in under the VM account's profile (`appkata-test\src`); the screen size it
sets is put back and not saved, and what it installs it uninstalls, except Git for Windows and the
Visual C++ run-time from `--e2e`.

What the tests need of the VM, and how this one was made:

- **Windows 10 Pro 22H2, unactivated** (a watermark only): not an evaluation, so it doesn't expire.
  An evaluation's licensing service shuts Windows down an hour after each start once its 90 days
  are up, and a Windows 11 Enterprise evaluation build never finished installing.
- **Held on Windows 10 22H2** by Windows Update's target-release policy (`TargetReleaseVersion` 1,
  `ProductVersion` "Windows 10", `TargetReleaseVersionInfo` 22H2): R1.1's Windows 10 floor, with
  Windows 11 never offered.
- **OpenSSH Server** with key sign-in for an administrator account and PowerShell as its shell,
  and a signed-in console session for that account (the tour and the limited-token installs run
  there, through a scheduled task).
- It runs in Docker (`dockurr/windows`, `VERSION=10`, KVM), whose OEM hook installs OpenSSH and
  sets the policy at the end of setup; its screen is on port 8006 (noVNC) and RDP on 3389. Built
  from scratch, setup takes 30 to 60 minutes. The VM's own `README.md` says how to rebuild it,
  keeping its account, key and ports.
