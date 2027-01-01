# R4. Installing, updating and uninstalling

R4.1. AppKata manages only the apps it installed or adopted. Each install is recorded with:

- Its Source and version.
- The asset it came from, and the SHA-256 of that file as it was downloaded.
- Its install type (R4.3).
- Everything needed to uninstall it.

An adopted copy is one AppKata found and didn't install: a foreign install a package channel
matches exactly, when the user adopts it (R16.4.2), AppKata's own AppImage (R2.11.3) and its own
Windows installation (R2.11.5). It is recorded like an install, marked as adopted, with the copy as
it was found (the Flatpak's app ID or the package's name, AppKata's own file, its Uninstall
registry entry) in place of a downloaded asset: no file was downloaded, so the record has no
SHA-256.

R4.2. **Choosing an asset.** For the current OS and architecture:

1. The Source's download filter (R2.6.4), if set in Source settings. One that matches no file
   chooses none: the app has no download for this computer (R2.10, `NoMatchingAsset`), and neither
   of the next two steps is tried. If none is set, the filter a Trust recommends for the app
   (R10.3.1), unless it matches no file here.
2. Otherwise the pattern the project's manifest gives for this OS and architecture (R2.7.1),
   unless it matches no file here.
3. Otherwise the asset file names are matched to the platform's formats in order of
   preference, then to the architecture. A name with `x86_64`, `x86-64`, `amd64`, `x64`, `win64` or
   `64bit` is this computer's. A file named for another architecture is passed over, unless its
   name also gives this computer's: `aarch64`, `arm64`, `arm-64` or `armv8` anywhere in the name;
   `i386` to `i686`, a 32-bit `x86` or `win32`, `armhf`, `armv5` to `armv7`, `armel`, `ppc64`,
   `ppc64le` or `ppc64el`, `s390x`, `riscv64`, `loong64`, and `mips` with its longer names
   (`mips64el`), each as a word of the name, with no letter or digit beside it
   (`foo_1.0_i386.deb`). Go's names for two of them are words of the name too: `386`, unless it is
   a part of a version, with a digit and a dot beside it (`Tool-1.386.0.AppImage`), and `arm`
   alone, after the name's first word (`tool_1.0_linux_arm.tar.gz`), since the first word is the
   app's own name (`arm-tool-1.0.AppImage`). A file
   named for this computer's architecture comes before one marked `universal`, `all-arch` or
   `noarch`, which comes before one that names none.
   Each of this step's own narrowings, by format and by architecture, is applied only if it
   narrows the list without emptying it.

Only your own filter can leave an app with no file. A Trust's filter, or a manifest's pattern,
that matches no file here, or none this computer can install, is passed over, and so is a
manifest's pattern that isn't a valid filter: the next step chooses. Your own filter is the one set in Source settings. A filter your own review recommends (R10.3.1) is a Trust's here, since a review is written for every computer its file is read on.

A release's side files are never the download, with a filter or without one: a checksum, a
signature or a list, by its extension (`.sha256`, `.asc`, `.sig`, `.txt`, `.json`, `.yml`,
`.zsync`, `.blockmap`, `.pdb` and the like); debug symbols or the source code, by a word of the
file's name after its first, between `-`, `_` or `.`: `debug`, `debuginfo`, `debugsource`,
`dbgsym`, `symbols`, `src`, `source` or `sources` (`name-debug.AppImage`, `name-1.0-src.zip`);
an archive of checksums (zip, tgz or tar), by such a word of its name: `checksum`, `checksums`
or `sha256sums` and its like, `sha512sum` (`name-1.0-checksums.zip`); and an archive named for
nothing but one of these words (`source.zip`, `symbols-1.2.tar.gz`, `checksums.zip`,
`sha256sums.zip`). A checksum word in a file of any other kind is part of the app's name
(`File-Checksum-Tool-1.0-x86_64.AppImage`), and an app whose own name holds one of the words
(`sourcegit`, `Debugtron`, `symbols-viewer`, `Checksum-Tool`) is chosen like any other.

A file whose name is longer than 255 bytes (as UTF-8) is no file of the release to AppKata, and
so never the download: no common file system holds a name that long. It is left out where the
forge's answer is read, the whole name counted, so no filter is asked about it and the install
dialog has no card for it.

Two things a name can hold are not read. A side file's word that runs into another word, with no
`-`, `_` or `.` between them, marks no side file (`name-1.0-DebugSymbols.zip`,
`name-debugsymbols.zip`, `name-withdebug.AppImage`). And the first word of a name is the app's
own, so an archive whose name starts with a side file's word and goes on with more than a version
is a download like any other (`symbols-win64.zip`, `checksums-1.0-windows.zip`), while an app
named for such a word alone has no download in an archive that carries nothing else
(`Checksum-1.6.zip`). A file's name ranks it and doesn't settle what it is: where the file
AppKata would install ranks the same as another of its kind, the install dialog asks (R4.9.1).

Format order on Linux:

1. AppImage
2. Flatpak bundle
3. `.deb` (Debian-family) or `.rpm` (Fedora-family)
4. `.tar.gz` / `.tar.xz`

A tarball is a download only when its name gives Linux, this computer's architecture or
`universal`: one that names none of them is taken for the source code and passed over
(`name-1.2.tar.xz`).

A Linux package wrapped in a `.zip` isn't looked inside: [G#56](https://github.com/MojoKata/AppKata/issues/56).

On Windows, portable first (R15.3): a portable `.zip`, a portable `.exe`, `.msi`, a `.exe`
installer, `.msix`. Only x64 files are chosen.

R4.2.1. **Portable, per-user package or system package.** AppKata decides from the file, without asking:

| File | Install |
|---|---|
| AppImage, `.tar.*` with a program inside, Windows `.zip` with a `.exe` inside | Portable (R4.3.1) |
| Flatpak bundle | Per-user package (R4.3.2): installed for you only, with no admin password |
| `.deb`, `.rpm`, `.msi`, `.msix` | System package (R4.3.3) |
| Windows `.exe` | What the project's manifest says it is, for the one file its `[install]` is said of (R2.7.1). With none, and for every other `.exe`, probed: AppKata reads the file's first megabyte (a ranged download) for Inno Setup, NSIS, WiX and InstallShield markers, which also give the silent-install arguments (R4.3.3); where that read fails and nothing else says what the file is, an installer is run as what the downloaded file's own first megabyte shows, and until then an installed app's file is taken for an installer of the kind it was installed by (R15.4.1). Otherwise its name decides (`portable`, `standalone` → portable; `setup`, `installer` → installer). If neither does, it's **unknown** and the install dialog asks (R4.9). |

R4.3. **Install types.**

R4.3.1. **Portable** (AppImage, tarball, portable `.zip`). Each app gets its own
folder, `<install folder>/<app>/`, holding its versions side by side: an AppImage as its
versioned file (`LocalSend-1.18.2-x86_64.AppImage`: the release's own file name, with the version
added when the name holds none or is another version's, so `Tool-x86_64.AppImage` is kept as
`Tool-x86_64-2.0.AppImage`), an archive unpacked into a folder named after its version (`2.1/`).
A version is written in these names with `_` for each run of characters other than ASCII letters,
digits, `.`, `_`, `+` and `-`, and with `_` before one that starts with a dot (`_..`), so no
version's folder is the app's folder itself, the install folder above it, or hidden. A version that
is a name AppKata keeps in the app's folder itself, in any case (`current`, the link of R4.3.1.2;
`run`, a sandboxed app's launcher, 17.4, and on Windows the link the shortcut of an app for
Everyone starts it through, R15.5), gets `_` before it too (`_current/`), and one that ends as
the folders AppKata makes while it places a version do (`.new`, `.old`) gets `_` after it
(`2.0.old_/`). Two versions whose names come out the same this way (`1.0 beta` and `1.0_beta`)
each keep a place of their own: the one installed later gets `_2` after its name
(`1.0_beta_2/`, `Tool-1.0_beta_2.AppImage`), a third `_3`.

An archive's program, the one its links and its launcher start and its kind is read from (R17.3.3),
is on Linux the executable file the archive's own `.desktop` file starts; else the one named after
the app or its repository, or whose name holds one of those or is held by one (`codium` for
VSCodium); a compiled program before a script; then the one nearest the archive's top. It is never
a shared library, a `.sh` script, or a helper that comes with a program: Chromium's
`chrome-sandbox` and crash handler, or `<program>-bin` beside `<program>`.

The install folder is a setting (R11.1.4); by default it is:

- `~/bin/apps` on Linux, with command links (R4.3.1.3) directly in `~/bin`. Ubuntu, Debian and
  Mint put `~/bin` on the PATH at login when it exists.
- On Windows, by who the app is for (R15.4): `%LOCALAPPDATA%\Programs` for **Just me** (the
  default), `C:\Programs` for **Everyone**. An app for Just me needs no administrator rights.
  For Everyone, Windows asks for them (a UAC prompt, R15.2) when `C:\Programs` is made, at the
  first install for everyone on a computer (R15.4.3), and for the app's shortcut in the
  all-users Start menu: when it is added, when it is deleted, and when a version whose program
  has another file name has it made again (R15.4.2, R15.5).

The install folder and the command links folder (R4.3.1.3) are read the same way: a leading `~`
is the user's home folder, and environment variables are filled in (`$HOME/bin`; on Windows
`%LOCALAPPDATA%\Programs` too).

On Linux no elevation is needed. Changing the install folder applies to new installs: an app
already installed stays in the folder it is in through its updates, and is uninstalled from there.
It goes to the new folder only when it is uninstalled and installed again. Install options
(R4.9.5) shows that folder as the one it installs to; on Windows, a move to the other of Just me
and Everyone (R15.4.1) is a new install, which goes to that one's install folder in Settings.

R4.3.1.1. **App menu.** When on (the default), AppKata adds a launcher: a `.desktop` entry on
Linux, a Start-menu shortcut on Windows (R15.5). On Linux, an app its download shows to be a
command-line tool (R17.3.3) gets none unless the user or a Trust chose the option for it. The
`.desktop` entry starts the app through a small script AppKata keeps for it in its own folder
(`~/.local/share/appkata/menu/<app>`, which runs what the app runs by its own path), run by
`/bin/sh`, the entry's program. So the entry never holds a path in the install folder, and no
install folder is refused for its name: a `%` in it, which an entry must write as `%%`, made GLib's
menus (Cinnamon, GNOME, MATE, Xfce) take the app for one that isn't installed. Nor does a `%` in
the path of AppKata's own folder keep an app out of the menu, and an app starts from the menu where
that folder is on a mount that runs no programs (`noexec`), since the script is only read. Started
from the menu, the app has its own path as its name, as it does started any other way, so a program
that finds its files beside itself starts. The script goes with the entry, and so does the entry's
icon: a file of its own beside the script, copied from the app's icon (R3.2) when the entry is
written, so a Sync or Update URL (R2.10.1) takes nothing from the menu.

R4.3.1.2. **Stable name.** When on (the default), the current version also gets a link with a
stable name next to it: `LocalSend.AppImage` → `LocalSend-1.18.2-x86_64.AppImage`, or
`current` → `2.1/` for an unpacked archive. A file AppKata names after an app (this one, the one
file of an app that updates itself, R4.10.2, and a portable Windows program's `.exe`) has the
ASCII letters and digits of the app's name; an app whose name has none has its folder's name
there (`app.AppImage`). Launchers and command links point at the stable
name, so they keep working across updates; for a sandboxed app they point at its launcher,
`~/bin/apps/<app>/run`, which runs the current version (17.4). (On Windows, `current` is a directory junction,
which needs no extra rights, R15.5.)

R4.3.1.3. **Command links.** When on (the default), AppKata puts a link named after the app
(`localsend`) in the command links folder (default `~/bin`), so the app can be started
from a terminal. On Linux no link is made for a name that is already a command on this computer
(something elsewhere on the `PATH`, or in the system's own folders, answers to it), or that is one of a short
list kept for the system's own commands whether or not they are installed (`python3`, `sudo`, `ssh`,
`git`, the commands AppKata and its sandbox launchers run by name, R17.4): the name is the app's
publisher's to pick, and `~/bin` comes first on the `PATH`. Such an app is installed with its
app-menu entry and no command, and the install says why; its option stays on, so the link is made
at a later update or start of AppKata once the name is free, and a link whose name has since become
a command is removed then. AppKata never replaces or removes a file there that isn't a link it made
(a link that leads into the install folder), whether or not it made a link at that place before: an
install or update stops with an error instead ("… is in the way: not one of this app's links (move
it aside)"), whatever the `PATH` and whether or not that file answers as a command, and
uninstalling leaves it. A change to an installed
app's sandbox, and the launcher AppKata rewrites at its start (R17.4), don't stop there: they are
made in full, without the command link, which is made at a later start or update once its place is
free. On Windows a command link is a `<app>.cmd` file (R15.6).

R4.3.1.4. Uninstalling removes the app's folder (every version), its launcher and its links.

R4.3.1.5. **Older versions.** After an update, AppKata keeps up to *N* previous versions in the
app's folder (Keep older versions, R11.1.4; default 2) and removes older ones. A kept version
reinstalls instantly, without downloading (R5.7.5.1); the user can also remove a kept version
from the version list. Keeping only *N* never removes the file AppKata adopted as its own AppImage
(R2.11.3), which is outside the app's folder: it counts as a previous version like any other, and
when it is no longer kept, only its record goes.

R4.3.1.6. **Per-app options.** The three options above (app menu, stable name, command link) are
copied into each app's own settings when it's installed, so changing Settings later doesn't
change apps already installed. An app's options can be changed from **Install options…** (R4.9.5).
For a new install the starting values are, in order: the app's own saved options, the options a
Trust recommends for it (R10.3.1), then Settings. The recommendations are one Trust's: the Trust picked for the app in the install dialog (R4.9.2), else the user's own review, else the Trust with the highest Score, then by name. Every recommended value is that Trust's, and what another Trust says of an option it leaves out is not added. A pick whose Trust is removed or turned off, or has no review of the app any more, counts as none. That Trust's options are read from its review that applies to the version being installed (R10.3.5); where none is being installed, to the installed version, else from its newest review. **Install options…** of an app with an update waiting reads them for the version that update would install, every value of the dialog alike (R4.9.5). The install dialog, an install that shows no dialog, the file either takes (R4.2) and the catalog all read them so.

R4.3.2. **Flatpak bundle.** Installed with `flatpak install --user`. The record (R4.1) keeps the
ID of the bundle's app as flatpak reports it, never that of a runtime flatpak installs with it, and
only once `flatpak info --user` has it: where flatpak names no app, or doesn't have the one it
named, the install fails and nothing is recorded.

A bundle can name a repository to get its runtime from, and flatpak sets that up as a remote of
the user's without asking. AppKata adds no remote but Flathub (R16.1.2), and a bundle adds none
either: a remote that is there after the install and wasn't before it is taken out again, with
everything installed from it, and the install fails with "This Flatpak bundle set up a remote of
its own on this computer, <remote> (<address>). It was taken out again, with what was installed
from it, and the app wasn't installed". Where flatpak's install failed as well, the error gives
flatpak's own error first. The one remote that stays is the one flatpak keeps the bundle's own app
under. A bundle that names a repository the user already has adds nothing, and
installs.

One remote a bundle sets up is asked about: Flathub's. Where the remote fetches from Flathub's own
repository (R16.1.2) and the user has no remote named `flathub`, AppKata takes it out as above,
with everything installed from it, and asks "Add Flathub?" (R16.3.4). On **Add Flathub** it adds
Flathub as it does there and installs the bundle again, once: a remote that is there after that
install is refused as above, and nothing more is asked. On any other answer the install ends with
the error above, which names the remote. Another question that takes the dialog's place before it
is answered is such an answer. The App log (R14.1) has the error from when the question is asked,
whatever its answer. Nothing is asked where the name `flathub` is another repository's, where the
bundle set up another remote besides Flathub's, where the remote couldn't be taken out again, or
where flatpak didn't install the bundle: each is refused as above. Nor is anything asked for an
app AppKata had installed before: an update flatpak made is kept, as below, and any other end is
refused as above.

An update can't fail so: where the bundle's app was installed before, flatpak has updated it by the
time the remote is there to see, and nothing takes that back. The remote alone is taken out again.
The app stays as flatpak updated it, with what flatpak installed for it from that remote, which
nothing updates from then on, and the update is recorded like any other. The install's notice says
so after "installed": "This Flatpak bundle set up a remote of its own on this computer, <remote>
(<address>). The remote was taken out again. The update is kept: the app was installed before,
and flatpak had updated it by then", and names what flatpak installed from that remote. Where the
remote couldn't be taken out, or flatpak couldn't list the remotes afterward, the notice says that
in its place, and the update is kept and recorded all the same.

R4.3.3. **System packages** (`.deb`, `.rpm`, `.msi`, `.exe` installers, `.msix`).
These need elevation (R1.3). Installers run silently when the installer type is recognized:

| Installer | Silent arguments |
|---|---|
| MSI | `msiexec /i … /qn` |
| Inno Setup | `/VERYSILENT /SUPPRESSMSGBOXES` |
| NSIS | `/S` |
| WiX Burn bundle | `/quiet /norestart` |
| InstallShield | `/s` |
| Squirrel | `--silent` |
| Unrecognized | Runs interactively |

On Windows, who an installer installs for, elevation, exit codes and uninstalling are in R15.4,
R15.7 and R15.8.

R4.4. **Verifying downloads.** Before installing, AppKata:

1. Checks the file against `SHA256SUMS`, `*.sha256` or a forge-provided digest, when one
   exists.
2. On Windows, reads the file's code-signing status, Authenticode (R15.11).

The checksum is a SHA-256: the forge's own digest of the file when it gives one, else the one a
checksum file of the release lists for it. A release can have several, and each is read until one
lists the file: the file's own first (`<file>.sha256`, `<file>.sha256sum`), then the release's
lists (`SHA256SUMS`, `checksums.txt`) in the release's order. A list's line has one of two forms:
`<SHA-256>  <file>`, as `sha256sum` writes it (GNU's form), or `SHA256 (<file>) = <SHA-256>`, as
`shasum --tag` and BSD's `sha256` write it (the BSD form). A list's line is the file's when it
names the file as the release does, or when one of the two gives the file's name alone and the
other a path that ends in it (`./dist/app.AppImage` for `app.AppImage`); a line for a file of that
name in another folder is another file's. When more than one line is the file's and they differ (a
release that names its file `app.bin` beside a list with `linux/app.bin` and `windows/app.bin`), the
list doesn't say which one the file is, and the file passes when its SHA-256 is any of theirs. A checksum of another kind
(`<file>.sha512`, `SHA512SUMS`) is not read.

When a release has checksum files and none of them gives the file's SHA-256, the file is installed
as Unverified, as one whose release publishes none is, and the Unverified chip's tooltip says what
became of each: it couldn't be read, it doesn't list the file, or it is longer than the 1 MB AppKata
reads of it and that part doesn't list the file ("Its release has a checksum file, but this download
was checked against none: couldn't read SHA256SUMS (HTTP 404)").

Downloads are made over `https:` only. A release's file, the first bytes AppKata reads of a
Windows `.exe` to tell its kind (R4.2.1) and a checksum file are fetched from no other kind of
address (`http:`, `file:`, `ftp:`, `data:`), and a redirect is followed only to another `https:`
address. An install whose file is at another kind of address, or is sent on to one, stops and says
so ("Download address unsupported: must be an https: address (…)", or of the address it was sent on to, "a redirect must go to an https: address (…)"); a checksum file
there is one that couldn't be read. The one exception is plain `http:` to this computer itself
(`localhost` or a loopback address, as AppKata's own tests use), never as where a redirect from
`https:` leads, and never through a proxy: such a request is made to this computer directly,
whatever the proxy settings say.

A host name written in another script (`https://exämple.org/app.AppImage`), as it is or in `%`
escapes (`ex%C3%A4mple.org`), is asked for in its
IDNA form (`xn--exmple-cua.org`), as an image's address is (R3.1.1), so it is
downloaded from like any other. A name that IDNA 2003 and IDNA 2008 read as two different hosts
(one with `ß`, `ς` or a zero-width joiner or non-joiner in it) is not downloaded from, and the
install says so, and to write the host in its IDNA 2008 form (`xn--…`), in which it is one host. Nor is a name whose IDNA
form changes when the name is written in lower case (`ȺB.example`), which is no host an image is
asked from either (R3.1.1): the install says so, and written in lower case it is one host, and is downloaded from, where its small letter is one every reading of IDNA maps alike (`ɐ.example` for `Ɐ.example`). Nor is a name with a character that is no letter, mark or digit every reading of IDNA maps alike (a letter IDNA 2003 doesn't know, as in `aꮀb.example`; a symbol; another script's dot), the one rule a Trust's address has too (R7.6.1): written in its IDNA form (`xn--…`) each is one host, and is
downloaded from. Nor is an `https:` address whose host part has a character that ends or divides it written as a `%` escape (`:`, `@`, `/`, `\`, `?`, `#`, `[` or `]`, as in `example.org%3A443`), which Http asks for nowhere either (R3.1.1): the install says so. Only an `https:` address is
read so, and only a name: a host that IDNA would make an address of (full-width digits) is left as
written, and plain `http:` is this computer's by its own words alone. The address a redirect
names is read the same way, and refused or rewritten as a first address is. Nor is an `https:` address with a user part before its host, a host name of more than 253 characters, or a host part in ASCII that is no host name or address and its port (`a+b.example`), none of which Http asks for either (R3.1.1): the install says what works, "Download address unsupported: user name is not allowed", "host name must be less than 254 characters" or "host must be a name or an address:port".

A signature a publisher puts beside a release's file (a GPG `.asc` or `.sig`, a minisign
`.minisig`, a sigstore bundle) is not checked.

The App Detail panel shows the result as a chip: **Verified**, **Checksum** (a checksum only),
or **Unverified**. **Verified** means a signature was checked, by one of three: Windows, for a
file with a valid Authenticode signature (R15.11); flatpak, against the key of the remote a
Flatpak came from; or the package manager, against the keys of the repository a package came
from (R16.3.6). Unverified downloads can still be installed, but for AppKata's own Windows setup (R2.11.5). A failed check blocks the install
and explains why.

A file that is installed with administrator rights (a `.deb` or `.rpm`, R16.8.5; a Windows
installer AppKata elevates, R15.7.5) is in a folder the user's other programs can change, and is
read again after the dry run and the password or UAC prompt. So the command that runs with those
rights takes its own copy of the file, in a folder only administrators can change, compares the
copy's SHA-256 with the one AppKata took of the download, and installs that copy. A file that
changed after AppKata's check is not installed: "the downloaded file changed after it was checked;
nothing was installed".

The chip of an installed app is the result of its own install, kept in its install record: a
later release changes nothing in it. A file that isn't installed yet, the one Install or Update
would take, has not been checked, so its chip is a forecast and is worded as one: **Checksum
published** when that file's own release has a digest for it or a checksum file, **No checksum
published** when it has neither. For an update it shows beside the installed version's chip.

R4.5. **Foreign installs.** An app is **foreign-installed** when AppKata finds it on the system
but didn't install it. AppKata looks for it in:

- The package database (dpkg, rpm, flatpak).
- On Windows, the places listed in R15.12.
- `/Applications` (by bundle ID).
- The Start menu or `.desktop` entries.

The match uses the manifest's IDs, the AppStream ID, or the app name.

R4.5.1. Foreign-installed apps are flagged with an **Installed outside AppKata** badge
wherever they appear: Catalog tiles, the App Detail panel, and Source rows. The badge's
tooltip says where the install was found, and its version if known.

R4.5.2. Foreign-installed apps are never listed in the Apps perspective (R6) and are never managed by
AppKata, unless the user adopts one that a package channel matches exactly (R16.4.2).

R4.5.3. AppKata does not install on top of a foreign install. The Install button is replaced
by a disabled **Installed outside AppKata** button with the note "Uninstall the existing copy
first to manage it here." When a package channel matches it exactly, the button is
**Adopt** instead (R16.4.2).

R4.5.4. Adding a Source for a foreign-installed app is allowed, and the row is flagged
(R7.1.1).

R4.6. **Updating** installs the new version using the same install type, and keeps the
previous version's files until the update succeeds. A portable install that fails leaves nothing
of itself behind: after a first install there is no app folder, link, launcher or app-menu entry;
after an update, or a switch to a kept version, the version that was current still is, with its
links, its launcher and its app-menu entry.

R4.7. **Uninstalling** reverses what AppKata recorded at install (R4.1), after a confirmation.
User data in the home folder is kept. What AppKata recorded and didn't remove is named in the
notice ("<App> uninstalled. Not removed: <path>."): a folder that is no longer inside the install
folder the app was installed into or that couldn't be deleted, and something of the user's where
a command link was (R4.3.1.3).

R4.8. **Install progress.**

R4.8.1. **Phases**: Waiting, Downloading, Verifying, Installing. One install runs at a time;
**Update all** and further installs queue behind it as "Waiting". The progress shows:

- **Apps row**: the phase ("Downloading 45%", "Verifying…", "Waiting") above a progress bar,
  with "41.4 MB of 92.0 MB · 3.4 MB/s" beside it when the row is wide enough. The Update and
  Uninstall buttons give way to an icon-only **Cancel** (✕; for a waiting app, "Remove from the
  queue").
- **App Detail panel**: the Install or Update button shows the phase and percentage, followed by
  a **Cancel** button, a progress bar, and the size and speed.
- **Catalog tile**: the state mark becomes "Installing 45%".
- **Header bar**: a turning sync icon in the Apps segment while anything installs.

R4.8.2. **Resuming.** Downloads go to `<data folder>/downloads/<app>/<file>.part`. `<file>` is
the release's own name for its file, as one file name: what follows its last `/` or `\`, so a
release that names its file as a path (`../../x.tar.gz`) reaches no folder but the app's own, here
and where the file is installed (R4.3.1). A file whose name is then empty, starts with a dot or
holds a control character, or on Windows is one Windows reserves or can't hold (R15.16), isn't
installed, and the install says so. If the
connection breaks, AppKata retries up to three times, continuing from where it stopped with a
Range request, as long as the server still has the same file (`If-Range` with its ETag or
Last-Modified date). Otherwise it starts over. A download that still fails, or that was
interrupted by quitting, is kept and resumed the next time the app is installed or updated.
The checksum (R4.4) is always checked over the whole file. A complete file that isn't installed (its checksum or its
install failed, a quit stopped the install after it, or the install asked first) is deleted: only a partial download is resumed.

R4.8.3. **Cancelling** is possible until the Installing phase starts. It deletes the partial
download and installs nothing.

R4.9. **Install options on the first install.** The first time an app is installed, AppKata
probes the release's files for this computer (R4.2, R4.2.1) and shows a dialog only when a choice
is needed to get the app's settings right:

R4.9.1. **When it asks:** the app also has a package channel on Linux (R16.3.3), or the release
has files of more than one of R4.2.1's three kinds, a portable file, a per-user package (a Flatpak
bundle) and a system package (for example an AppImage and an `.rpm`, or a Flatpak bundle and a
`.deb`), or a Windows `.exe` it couldn't classify, or the call between its files is close: the
file it would install has others of its kind beside it that R4.2 ranks the same, which differ by
words AppKata doesn't read (`Tool-1.0-win64.zip` and `Tool-1.0-win64-PDBs.zip`, or a `.deb` for
each of two Ubuntu releases). A file's name ranks it, and doesn't decide between files that rank
the same: AppKata picks none of them by itself. And on Windows it asks where a review's Install for me or Install for everyone line moved who the file's installer is installed for (R15.7.2), saying "<Trust> says this installer doesn't install only for you. Check who it is installed for." (or the other line's sentence) on a line of its own, whatever else it asks: the warning and the Trust's name are then seen before Windows asks for administrator rights. And on Linux it asks where the Trust whose recommendations apply suggests a sandbox that isn't the strictest of the user's Trusts, which hasn't been answered yet (R4.9.2). Otherwise it installs straight away with the
preferred file.

R4.9.2. **The dialog**, titled "Install <App> <version>":

- The first line, "Settings recommended by" with a picker, lists every Trust with a review that applies to this version (R10.3.5), the user's own first, as "Your review", then by Score, then name. It shows the Trust whose recommendations the dialog's values are (R4.3.1.6). Where the values are the app's own saved options, which stand before any Trust's (**Install options…**, before any pick), it shows "You", with the Trusts still in the picker to switch to, and "You" to come back to. Picking another sets every recommended value from that Trust's review: the file cards (its Download filter and Forge), the three options, on Windows the **Install for** row's starting choice and warnings (R15.7.2), and on Linux the channel; also a value already changed in the dialog. The Sandbox card doesn't follow a pick by itself: what the picked Trust suggests for it is asked (below). Install, or Save, keeps the pick with the app's options, so **Install options…** and later updates read the same Trust's recommendations. With no such review the line is "No reviews found for this application or version", dimmed, and the values come from Settings.
- One card per kind of file, in order of preference, the first marked **Recommended**; on Windows
  a portable `.exe` and an installer `.exe` are two kinds (R15.3). When the call is close
  (R4.9.1), each file that ranks the same as the first card's has a card of its own, right after
  it, and none of those cards is Recommended; where the dialog isn't asking about a channel or
  about R4.2.1's kinds too, it says "Their names don't tell which of this release's
  files for <OS> <arch> is the one to install. Choose one; updates keep to it."
  On Linux,
  one card per package channel too (R16.3.1). Each
  shows the kind (AppImage, `.rpm` package…), a **Portable**, **Per-user package** or **System
  package** chip, what it means ("Runs from your install folder; no admin password. Updates replace
  the file.", "Installed for you only with Flatpak; no admin password." or "Installed for all users
  with dnf; needs your admin password."), the file name and its size.
  **Install** takes the file of the card that is chosen.
- For an unclassified `.exe`: "This file is **A portable program** / **An installer**"; Install
  stays disabled until one is picked.
- For a portable choice: where it will go (`<install folder>/<app>`), and this app's three options
  as checkboxes, **Add to the app menu**, **Stable name link** and **Command `<app>` in
  `<folder>`**, with the starting values R4.3.1.6 gives.
  On Linux the command checkbox is disabled and unticked when no command link would be made for
  the app's name (R4.3.1.3), with the reason as its tooltip ("No command will be added: `ls` is
  already a command on this computer (/usr/bin/ls)."); the option itself stays as it was.
  On Linux, **It is**: "As the download shows" (or "Decide from the download" before it's known), "An
  app with a window" or "A command-line tool" (R17.3.3); choosing one moves the Sandbox card with it.
- On Windows, **Install for**: **Just me** or **Everyone on this computer** (R15.4), each with a warning icon where it is believed not to work for this installer (R15.7.2), when the file
  supports both; otherwise a note saying which one it does.
- On Linux, for an AppImage or a tarball, the **Sandbox** card: the template the app will run under
  and its summary chips, **Change…** (the Sandbox dialog, R17.3), a suggested Off with
  **Use theirs** (R17.3.2), and for an AppImage the cost of unpacking it (R17.7). The card names no Trust but in a suggested Off's line, which says who suggests it (R17.3.2). It starts on what R17.11 gives: across Trusts, R17.3.2's least-privilege combination, whatever Trust is picked. What the Trust in "Settings recommended by" suggests for the sandbox is asked, in a series of questions, each in a dialog of its own, with **Cancel**:
  - When that Trust is changed to one whose review has a Sandbox line: "Replace the sandbox settings? <Trust> suggests <its template, with what the review adds and removes>", answered **Yes** or **No**. No keeps the Sandbox card as it was, and every other value still follows the pick. The first line shows the picked Trust while its questions are asked; Cancel leaves the pick unmade and puts the Trust before back. A pick whose values can't be shown (the release's files can't be listed just then) leaves the dialog as it was and says so under that line: "Settings recommended by <Trust> not shown: <cause> (pick it again)".
  - After Yes, and only where that Trust's sandbox isn't the strictest of the user's Trusts (R17.3.2's combination of them all): where one other Trust accounts for all the difference, "<Trust>'s sandbox settings are not as strict as <Other>'s. The difference:" with what is stricter about <Other>'s, answered **Use <Trust>** or **Use <Other>**; where several do together, "<Trust>'s sandbox settings are not as strict as those of <A> and <B> together. The difference:" with what the combination removes, answered **Use <Trust>** or **Use stricter settings**. **Back** returns to the first question.
  - When the dialog opens, the first question is not asked of the Trust it shows, and the second is asked alone where it applies, hasn't been answered, and the sandbox is neither the user's own choice already nor the grants an installed app is pinned to (R17.11); an install that would show no dialog opens it for that (R4.9.1). Cancel there closes the dialog. Where the first line shows "You", the Trust it is asked of is the one whose recommendations apply to the app (R4.3.1.6): the one the app's options keep, else the default order's. So **Install options…** of an installed app asks about the sandbox only after a pick, and what its Trusts have come to suggest since the install is the review badge's to say (R17.11).

  An answer that puts settings on the card makes them the user's own choice (R17.11), and the answer is kept with the pick, so the dialog doesn't ask again as it opens until what the Trusts suggest for the sandbox changes (the picked Trust's own suggestion, or the combination). An update never asks, and neither does an install of an app that was installed before, which takes its saved options (R4.9.3). For an installed app a changed combination raises the review badge (R17.11).
- **This app updates itself** (R4.10), checked when a Trust says so, with "<Trust> says it updates
  itself", and the hint "It is installed and its new releases are shown, but updating is left to
  the app. An app's own updater can't be turned off." — with, when it will run sandboxed, "While it
  runs sandboxed it can't update itself, so its updates are installed for it." (R4.10.5)
- "You can change this later from the app's ⋯ menu.", **Cancel** and **Install**.

R4.9.3. **The answer is saved** with the app (the kind of file and the file's name, what you said an `.exe`
is, the three portable options, on Linux the app's kind and the sandbox when the card was changed,
and on Windows who it's for) and recorded in the Audit. Updates use it without asking: an update
takes the later release's file of that name, else its file of that kind, and where several files
of that kind rank the same there (R4.9.1), the one of them whose name is most like the saved
file's (after `Tool-1.0-win64-PDBs.zip`, `Tool-1.1-win64-PDBs.zip` and not `Tool-1.1-win64.zip`).
Which name is most like it is judged first by the words the two names share, whatever their case
and numbers apart (`PDBs`, and not `1.1`), as a share of the words they have; and between names
equal in that, by how much of the two names is the same from the start and from the end: a number
that tells two files apart counts where it stands (an Ubuntu 24.04 and an Ubuntu 26.04 `.deb`),
and a version's numbers count nowhere else. If a later release lacks that kind of file, the
preferred one is used; if that is an `.exe`, it is probed again for what it is (R4.2.1).

Of what an `.exe` is, only your own answer is kept: the one to the dialog's question about a file AppKata couldn't classify (R4.9.2). It is said of that file and of each later release's file of its card, and comes before the manifest. What AppKata worked out itself (the project's manifest, the probe, the file's name: R4.2.1) is never kept: it is worked out again at each install and update, so a manifest that says otherwise since counts from the next update. Where nothing says what a later release's `.exe` is, the file of an app installed as a portable program (from an `.exe` or a `.zip`) is taken for one, in the Catalog, in the install dialog and at the install alike. The Catalog's card works an `.exe` out from its name, the manifest and the installed record alone, while the install dialog and the install also read the downloaded file's first megabyte (R4.2.1), so the card may say otherwise than the download then shows: an installer with no word for it in its name is shown as the portable program the app is installed as, and run as an installer. On Windows a copy is of one of four types, each installed and removed its own way: a portable program, an installer `.exe`'s app, an `.msi`'s and an `.msix` package. An update whose file installs as another type than the installed copy is (a portable `.exe` where an installer's app is installed, an `.msi` where an installer `.exe`'s is, an `.msix` where a portable program is, and so on) moves the app to that type as a move to the other of Just me and Everyone goes (R15.4.1): an installer's old copy, or an `.msix` package, is uninstalled first, and a new install that then fails leaves the app uninstalled and says so; a portable old copy is removed once the new one is installed, and a new install that fails leaves it as it was.

R4.9.4. Apps installed before a choice was saved keep to the kind of file they were installed
from.

R4.9.5. The App Detail panel shows how the app is, or would be, installed: a chip such as
"AppImage · portable", "flatpak · per-user package" or "rpm · system package". For installed
apps, the ⋯ menu has **Install options…**, which opens the same dialog with **Save** instead of
Install; changes apply from the next update, except the Sandbox card's, which applies at once
(R17.13). With an update waiting, what the Trusts recommend is read for the version that update would
install (R4.3.1.6), the Sandbox card's too, though its choice applies to the installed copy.

R4.9.6. On Windows, AppKata uninstalls apps installed by their own installer with the uninstall
command it recorded at install (R15.8).

R4.10. **Apps that update themselves.** Some apps download and install their own updates
(electron-updater, Sparkle, their own updaters), on some or all platforms.

R4.10.1. AppKata still finds, installs, tracks and uninstalls them. It doesn't update them: their
state is **Updates itself** (a chip on the Apps row and in the App Detail panel, with "<version>
is out" when a newer release exists), they have no Update button, **Update all** skips them, and
older versions can't be installed from the Versions list.

R4.10.2. A portable app that updates itself is installed as `<install folder>/<app>/<App>.AppImage`
(or an `app` folder for archives), with no version folders, kept versions or `current` link, since
the app replaces its own files.

R4.10.3. **Whether an app updates itself** is a statement about the app, not a switch: AppKata
can't turn an app's own updater on or off, it only steps back. Unticking it means "this app
doesn't update itself", and AppKata then updates it. It comes from, in order: the app's own setting (the **This
app updates itself** checkbox in the install dialog and Install options…, R4.9), then the
`Auto update` option of the Trust whose recommendations apply to the app (R4.3.1.6: the Trust picked in the install dialog, else your own review, else the Trust with the highest Score), as every recommended value is that one Trust's: for this platform, as its review has it for the version being installed, else the installed version, else its newest (R10.3.3; its
`(<platform>)` line, else its line without one; R10.3.1, R7.6.8). In the install dialog the checkbox follows the Trust picked there (R4.9.2).
The App Detail panel says where it came from ("Kenji's app reviews says it updates itself; change
this in Install options.", or "You marked it as updating itself in Install options.").

R4.10.4. Turning off an app's own updater from outside (Syncthing's `STNOUPGRADE`, VSCodium's
`update.mode`, Joplin's preference) so AppKata can update it instead isn't supported; it would need
a recipe per app.

R4.10.5. **While it runs sandboxed** (R17), an app that updates itself can't: its files, and an
AppImage's own file, are read-only. AppKata then updates it as if it didn't update itself — it has
the Update button, Update all includes it, and its next update moves it from the fixed-name layout
of R4.10.2 to version folders — and App Detail and the install dialog say why (R17.12). When its
sandbox is turned Off, it updates itself again, in the fixed-name layout: AppKata renames its
current version to the fixed name of R4.10.2 and removes its kept versions and its `current` link.
