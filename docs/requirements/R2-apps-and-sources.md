# R2. Apps and Sources

R2.1. An **app** is identified by a git project URL. An app reaches AppKata in one or both of two ways
(R2.9):

- From a **Source**: a project the user has decided to trust themselves.
- From a **Trust**: a git repository with a reviewer's `AppKata.md` file (R10), which the user
  trusts to provide such information. It is added by its URL (R7.6.1) and weighed by its Score
  (R7.6.8). What the file's Trust column gives one app is that app's Trust value (R10.1.4).

A Source usually represents one app.

R2.2. A Source URL can be:

- A forge project URL, such as `https://github.com/owner/repo`.
- A direct link to a project's releases page (2.5).
- An ngit repository, as `nostr://<npub>/<identifier>` or an `naddr`.

R2.3. **Normalizing URLs.** Before Source URLs are stored or compared, they are normalized:

1. Lowercase the scheme and host.
2. Strip a trailing `/` and `.git`.
3. Map `git@host:owner/repo` to `https://host/owner/repo`.

URLs that are the same after this are the same app.

R2.4. **Finding releases.** AppKata decides how to read a Source's releases as follows.

R2.4.1. Known hosts:

| Host | Releases |
|---|---|
| github.com | `api.github.com/repos/{o}/{r}/releases`. When the API's rate limit is used up (60 requests an hour without a token), github.com's own pages instead: the releases Atom feed, less the bare tags it also lists (one not on the releases page whose own page says it was tagged, not released), each release's assets page (names, sizes, SHA-256 digests) and a shallow, blob-less clone for the file list |
| gitlab.com | `/api/v4/projects/{id}/releases`, including subgroups. Assets are read from `assets.links` and from `/uploads/` links in the release description. |
| codeberg.org | `/api/v1/repos/{o}/{r}/releases` |
| git.sr.ht | The `refs/rss.xml` feed and the files attached to each ref |

R2.4.2. Other hosts are probed in this order:

1. `/api/v1/version` (Gitea or Forgejo).
2. `/api/v4/projects?per_page=1` (GitLab; `/api/v4/version` needs a token).
3. `/api/v3/meta` (GitHub Enterprise).
4. The page's `<meta name="generator">` tag.

The forge type found is stored with the Source.

R2.4.3. **ngit Sources.**

1. AppKata resolves the repository announcement (NIP-34, kind 30617).
2. If one of its `web` or `clone` URLs is on a supported forge, releases come from that
   forge.
3. Otherwise, AppKata uses the release events Zapstore publishes (NIP-82 software
   applications, R2.4.3.1), or an AppKata manifest (R2.7).
4. If neither exists, the Source is **track only** and versions come from tags.

R2.4.3.1. **Zapstore events.** AppKata reads the event format defined by Zapstore (NIP-82):

| Kind | Event | Used for |
|---|---|---|
| 32267 | Software application | Name, summary, icon, images, platforms. Identified by its `d` tag, the app ID. |
| 30063 | Software release | One version of the app, pointing to its assets |
| 3063 | Software asset | One file: `url` (often a Blossom server), `x` (SHA-256), `version`, `f` platform tags such as `linux-x86_64`, and its MIME type and size |

- The legacy kind 1063 (NIP-94 file metadata) is also read, as an asset.
- AppKata finds these events on the repository's relays and on the user's relays (R11.1.4).
- Only events signed by one of the repository's maintainers count.
- The asset's `x` hash is a checksum for verification (R4.4).

R2.4.4. The following hosts have no reliable way to get from a project URL to release files:

- Bitbucket, Gogs, Launchpad, Pagure, Azure DevOps, AWS CodeCommit and Radicle.
- cgit, gitweb and plain git servers.
- Any page not identified by R2.4.2.

They need a direct releases link (R2.5), a manifest (R2.7), the generic HTML source (R2.6.3),
or track only (R2.6.1).

R2.5. **Direct releases link.** A Source may be added with a releases page URL instead of the
project URL, for example `https://host/owner/repo/releases`. The Source then also records the
project URL, which is used for the README and images.

R2.6. **Source settings.** These are optional and set per Source:

R2.6.1. **Track only.** AppKata reports new versions but does not install them.

R2.6.2. **Release selection:**

- Include prereleases. Draft releases are never used.
- A release-title filter regex.
- A version-extraction regex, with the match group to use.
- Use the release date as the version.
- Fall back to older releases when the newest has no suitable asset.

R2.6.3. **Generic HTML source.** For a page that isn't a forge:

1. Collect the page's links and filter them with a regex.
2. Optionally follow a chain of intermediate-link regexes to the download.
3. Optionally extract the version from the page.

When no version string can be found, the version is a pseudo-version: the asset's ETag, or a
hash of its link.

R2.6.4. **Download filter.** A regex for each OS and architecture that chooses the download in
place of AppKata's own choice (R4.2), among the files of the release this computer can run and no
others. A file R4.2 passes over is never the download, whatever the filter matches: one of
another platform, one named for another CPU (on an x64 computer only x64 files are chosen, with a
filter as without one), or a release's side file. A filter that matches only such files leaves
the app with "no download for <OS> <arch>", as a release with no file for this computer does,
where one that matches no file at all says "the download filter matches nothing". What a filter
adds is on Linux alone: the other family's package (an `.rpm` on a Debian-family computer, a
`.deb` on a Fedora-family one), which is among the files only where that family's tools are
installed (`rpm` and `dnf`, `dpkg-deb` and `apt-get`). The dialog edits the filter for the
current platform and keeps the others.
A filter is [RE2 syntax](https://github.com/google/re2/wiki/Syntax), and every filter runs on RE2,
yours and one a Trust recommends (R10.3.1) alike: the time it takes to search a file's name grows
only with the name's length, whatever the filter is. A filter RE2 doesn't take isn't valid: one
with a back-reference or a lookaround, which RE2 leaves out to keep that promise, and one too
large for the 64 KiB of memory a filter may use. Nor is one longer than 256 characters, which
AppKata never gives to RE2. A filter RE2 had no memory to read isn't valid either, until AppKata
is started again: AppKata doesn't have RE2 read it a second time, since RE2 ends the program
after some 30 readings that failed for memory. That is the computer's state and no fault of the
filter's, so AppKata says it as that wherever it says why ("not enough memory to read it (restart
AppKata to have it read)", named there since nothing but a restart of AppKata clears it, R5.5.2), and
loses no filter for it: the one a Source already has
stays, and the dialog saves the Source's other settings beside it (R2.6.7); an import keeps one
as written (R11.2), and so does a Trust's file (R10.3.1); only a new one, typed into the dialog
or given with Add source, isn't kept. Until the restart it chooses no file: an app with such a
filter of your own has no download, and one with a Trust's has AppKata's choice. A filter that
isn't valid for any other reason is never kept: the dialog doesn't save one (R2.6.7), and an
import leaves it out (R11.2). How long the search of one name takes is still the filter's to
set, up to a few milliseconds for the longest name a release's file has (255 bytes, R4.2) within
that memory. So AppKata keeps what a filter answered for a name: each time it puts the list of
apps together, it asks a filter only about the names it didn't ask about the time before, such
as a new release's. Reading a filter before it is run takes time and memory too, which grow with
the filter and not with a name: that is what a filter's length is held to 256 characters for,
AppKata reads each filter once while it runs, and a Trust's file has room for only so much of
them (R10.3.1).

R2.6.5. **Forge type override**, used when detection (R2.4.2) gets it wrong.

R2.6.6. **Pinned** (R9.5.1). Minimum age is a global setting only (R9.5.2).

R2.6.7. **Source settings dialog.** Opened from a Source's ⋯ menu (R7.1.3), or from Add source
before the Source is saved (R7.2). It holds, as label-and-hint rows like Settings (R11.1):

- **Forge**: Detect automatically (showing what was detected), or "Recommended (GitLab)" when a
  Trust recommends one; GitHub, GitHub Enterprise, GitLab, Forgejo, Gitea.
- Track only and Include pre-releases are yours alone. The Forge and Download filter can come from
  a Trust's AppKata.md (R10.3.1): the Forge then shows "Recommended (GitLab)", and the Download
  filter's placeholder and preview use the recommended filter. Leaving them unset keeps later
  recommendations applying.
- **Track only** (R2.6.1), a switch.
- **Include pre-releases**: Default (Settings' value, as On or Off), Yes, No.
- **Download filter for <OS> <arch>** (R2.6.4): a regex field and a live preview of the file it
  picks from the latest release ("The default choice" when empty), or why nothing matches; a
  filter that isn't valid RE2 syntax shows "Not valid RE2 syntax" with RE2's reason, and disables
  **Save**. One AppKata had no memory to read (R2.6.4) shows "Not read" with that reason, and
  disables **Save** only when it isn't the filter the Source already has: that one stays as it
  is, and the other settings are saved.
- On Linux, **Flatpak** (an app ID) and **Package** (a package name) (R16.1.3), with placeholders
  showing the link AppKata found and where from ("org.zettlr.Zettlr · from mara-dev / foss-picks";
  "· from the installed copy" for the link the app was installed through, R16.1.3), and the link
  check's result (R16.1.4).
- **Cancel** and **Save**. Saving records the change in the Audit and syncs the Source again.

The release-selection settings of R2.6.2 but **Include prereleases**, and generic HTML Sources (R2.6.3),
are a gap: [G#55](https://github.com/MojoKata/AppKata/issues/55).

R2.7. **AppKata manifest.** A project may include an optional `.appkata.toml` in its
repository root. It may declare:

- The app's name.
- Its icon and hero image paths.
- Asset patterns for each OS and architecture.
- The install type, and silent-install arguments.

When present, its values take priority over heuristics. Source settings (R2.6) take priority
over the manifest, and so does the answer the install dialog keeps for the app (R4.9.3): the
file you picked, and what you said an `.exe` is where AppKata asked.

R2.7.1. **What the file says.** The manifest is a TOML file. Each key is optional:

| Key | Value | Used for |
|---|---|---|
| `name` | Text, at most 100 characters | The project's own name for the app (R3.5) |
| `icon`, `hero` | A file of the repository, by its path from the root (`data/widget.svg`) | Item 1 of R3.2 and of R3.3 |
| `ids` | A list of at most 8 names an install of the app is known by on a computer: its AppStream or Flatpak ID, its package's name, its name in Windows' list of installed apps | Finding a foreign install (R4.5) |
| `[assets]` | For a platform, a pattern in a download filter's syntax (R2.6.4) that a release's file name matches. A platform is an OS (`linux`, `windows`, `macos`), or an OS and an architecture (`linux-x86_64`, `windows-arm64`: `x86_64` or `arm64`), which comes first | Step 2 of choosing a file (R4.2) |
| `[install]` `type` | `"portable"` or `"installer"`: what the project's Windows `.exe` is | In place of the probe (R4.2.1), for the one file `[install]` is said of, at each install and update: what it says is never kept with the app, so an installed app whose `type` changed moves to the other type at its next update (R4.9.3) |
| `[install]` `silent` | A list of at most 16 arguments that make the project's `.exe` installer run silently | In place of the arguments AppKata knows for the installer's kind, and for an installer it doesn't recognize (R15.7.2), for the one file `[install]` is said of |

```toml
name = "Widget"
icon = "data/widget.svg"
hero = "docs/window.png"
ids = ["org.acme.Widget", "widget"]

[assets]
linux-x86_64 = 'widget-.*-x86_64\.AppImage$'
windows = 'widget-.*-setup\.exe$'

[install]
type = "installer"
silent = ["/S"]
```

The file is the project's own text, as its metainfo is, and is read at each Sync. A Sync that
couldn't fetch it keeps what the last one read: only a file that is gone (the repository no
longer lists it, or it answers "not found") or that is no manifest is one no longer. A list of
files that the forge cut short (a very large repository's) is not the whole repository: the
manifest and the README are then asked for by their names, and only "not found" says one is gone;
a metainfo it doesn't name is not known to be gone either, and what the last Sync took from it
stays (R3.2.1). A Sync that
couldn't list the repository's files likewise keeps all that the last one read from them: the
manifest, the AppStream ID (R3.2.1), the icon, the hero image, the README, and the project's own
name and summary. A file that
isn't TOML, or is longer than 64 KB, is no manifest: TOML is UTF-8, so a file in another
encoding is none, and a byte-order mark at its start is passed over. The manifest read is the default
branch's, and it speaks for every release, older and pinned ones too: its `[assets]` pattern
chooses each release's file, and its `[install]` is said of the one file it describes in each. A value of another type or form than the
table gives is left out alone, and the rest of the file still counts: text with a line break or
a control character in it, an image that is an address, that leaves the repository (`..`) or
that the repository doesn't have, a platform that is none of these. Of `ids`, the first 8 count
and an entry that isn't text is passed over; a `silent` list of more than 16, or with an entry
that isn't one argument, is left out whole, since an installer run with some of its arguments
isn't the silent run. So is one with more than one `/D=` argument: NSIS would read the second as
part of the first one's folder. An image is a path and never
an address, so a manifest sends no request anywhere but the Source's own repository.

A manifest's ID matches any install known by it (R4.5), whatever that install's name: a project
that lists another program's ID shows that program's install as its app's install made outside,
and adopts nothing by it.

`[install]` is said of one file of a release, the project's Windows `.exe`: the one `.exe` of
the release the manifest's own `[assets]` pattern for Windows matches, or, where it gives no such
pattern, the release's only `.exe`. A pattern that matches two or more of a release's `.exe` files
(`\.exe$`) describes none of them in that release. Every other `.exe` is probed (R4.2.1) and run as if the manifest had no
`[install]`: a release may hold a portable `.exe` beside an installer (R4.9.1), and the portable
one is never run as an installer, nor the installer placed as a portable program. So a project
whose releases hold more than one `.exe` gives a pattern that matches the one it describes alone. A manifest's
`"installer"` keeps the kind of an installer AppKata recognizes, which gives the scopes it can be
asked for (R15.7.2). Each silent argument is one argument of the installer's own command line:
none of them is read by a shell. The scope's argument (R15.7.2) follows them. An NSIS installer
reads `/D=`, the folder to install to, to the end of its line: for one (electron-builder's too,
and an installer AppKata doesn't recognize) a `/D=` argument is written last, after the scope's
argument, and as it stands, with no quotes though its path has a space. An `.msi`, which
Windows' own msiexec installs, takes none. The arguments are for installing only: the manifest
has none for an uninstall, so an installer that isn't recognized opens its own windows when its
app is uninstalled (R15.8). An installer that AppKata itself starts with
administrator rights (R15.7.5) takes the manifest's arguments only where each of them is a bare
switch, one with no value (`/SILENT`, `--silent`): an argument with a value could name a file or
a folder for the installer to write as an administrator (`/LOG=`, `/DIR=`, `/D=`), at a path
another account can change. With such an argument in the list, that installer runs with the
arguments AppKata knows for its kind.

R2.9. **Origins.** Every app records where it comes from.

R2.9.1. An app's origin is its Source, one or more Trusts that list it (R10.5), or both. Matching
uses normalized URLs (R2.3).

R2.9.2. A Trust's apps are never copied into Sources. Installing, updating and uninstalling an
app work the same whatever its origin.

R2.9.3. Apps show their origin (R5.7.3, R6.1, R12.4):

- A Source origin uses the branch icon and the word "Source".
- A Trust origin uses the Trust's avatar and name, or a count ("2 trusts").

R2.9.4. A Source that is also listed by Trusts is flagged on its row with the Trusts it is part
of (R7.1.1).

R2.9.5. Wherever a Trust is named as an origin, it links to that Trust. Clicking it opens the
Sources perspective with the Trust selected and its Trust Detail panel open (R7.6.5). The
**Source** pill opens the Sources perspective scrolled to that Source's row, highlighted for a
few seconds.

R2.10. **Errors.** Each Source records its last error, which is shown on its row (R7.1.3):

| Error | Shown as |
|---|---|
| `NoReleases` | "No releases found" |
| `NoMatchingAsset` | "No download for Linux x86_64" (for the current platform) |
| `NoVersion` | "Couldn't read a version" |
| `RateLimited` | "Rate limited until 14:32" (the reset time) |
| `Renamed` | "Moved to …", with an **Update URL** button |
| `Unreachable` | "Couldn't reach the host" |

R2.10.1. **Update URL.** A project that moved is found by its forge's answer, which names it at
another address. **Update URL** gives the Source that address: the Source keeps its settings
(R2.6), the app its pins and the install dialog's answer (R4.9.3), and its icon and hero image
(R3.2, R3.3) until the next Sync, and an installed app stays
installed and is updated from the new address. The change is recorded in the Audit, with both
addresses, and the Source is synced again. The built-in Source (R2.11.1) has no such button.
Your own review of the app (R8.5) goes with the Source: its row in your review file names the new
address, so the app keeps the name, Trust, Rating and recommended settings you gave it, and the
old address is no app of the catalog any more. The file is written as a review's save writes it,
and then follows your Auto-commit and Auto-push settings exactly as a save does (R8.5): it is
committed as `Review <App>` (`Review <App>, <App>` where your file has several reviews at the
address, which all move) with auto-commit on, pushed only if that commit is signed and auto-push
is on, and left written otherwise; nothing else of it changes, its line endings included, but that a file
with no newline at its end gets one (R8.5). A commit step that doesn't end so says it: "Review
moved, not committed: <cause> (commit <file> yourself)", as while AppKata is closing; "Review moved,
not pushed: <cause> (push <file>'s commit yourself)"; where a merge or the like is in progress in
the file's repository (R8.5) "Review moved, not committed: a merge is in progress in <repository>
(finish it, then commit <file> yourself)"; and for a commit that isn't signed "Review
moved, not pushed: commit <id> isn't signed (open the app's review for Amend with signing)", and
the app's review dialog then opens on that commit, with **Amend with signing** and **How to set up
signing**, as after a save (R8.5); it opens so once, and for that app's review alone. A commit that was made, and whose signature then couldn't be
read, isn't pushed either: "Review moved, not pushed: commit <id>'s signature not read: <cause>
(push <file>'s commit yourself)". Where it can't be written (a file you made
read-only is one), the Source has moved
all the same, the review stays at the old address, and a message says "Review not moved to the
new URL: <cause> (change its Source in <file>)". Where your file has a review at the new address
already, both reviews stay as they are, and a message says "Review not moved to the new URL: <new
URL> has one already (remove the one at <old URL> in <file>)", each address as your file writes it.
The button is offered only for a move a forge's rename makes: to a forge's address (R2.2) on the
Source's own host, with a path of URL characters alone. For any other address the forge answers
(a file of this computer, a `nostr:` address, another host, one that holds a space or `<`), the
row says "Moved to …" alone, and the Source stays where it is.
Nothing is changed where a Source or an install would be lost, and a message says why: "Source URL
not updated: <new URL> is a Source already (remove this one)", and, where the app at the new
address (one a Trust lists) and this one are both installed, "Source URL not updated: the app at
<new URL> is installed too (uninstall one of them)". Where only the app at the new address is
installed, it stays as it is, and the Source becomes its Source.

R2.11. **AppKata itself.** AppKata updates itself like any other app.

R2.11.1. Its own repository (`github.com/MojoKata/AppKata`, kept in one place in the code:
`APPKATA_REPO`) is a **built-in Source**. It is always present, its row shows
a "Built in" chip, and **Remove source** is disabled for it.

R2.11.2. AppKata shows in the Apps perspective, with its running version as the installed
version. It has no Uninstall or Open button; the App Detail panel explains why.

R2.11.3. **Run as an AppImage**, AppKata adopts its own file on first start: it records it as the
current version (marked as adopted, so it is never deleted by version retention, R4.3.1.5).
Updates install into the install folder (R4.3.1) like any portable app. After an update AppKata
shows "AppKata X installed. Restart to use it." and a **Restart AppKata** button in its
App Detail panel, which starts the new version and quits.

R2.11.3.1. **First start of a downloaded AppImage.** When the AppImage runs from outside the install
folder (R4.3.1), usually from `~/Downloads`, and AppKata hasn't installed itself yet, it first shows
"Install AppKata?" with the version and where it will go, then:

- **Install** (the default):
  1. Copies itself to `<install folder>/appkata/AppKata-<version>-x86_64.AppImage`, with the
     stable-name link `AppKata.AppImage` (R4.3.1.2), and records that copy as the installed version.
  2. Writes `appkata.desktop` in `~/.local/share/applications/` and its icon in
     `~/.local/share/icons/hicolor/` (scalable and 256 px), pointing at the stable link. The entry's
     name matches the window's desktop file name, so the taskbar shows AppKata's icon. Its program is
     `/bin/sh`, which runs the stable link by its own path with the files opened, so a `%` in the
     install folder's path doesn't keep AppKata out of GLib's menus (Cinnamon, GNOME, MATE, Xfce),
     as it doesn't an app (R4.3.1.1).
  3. Points the `appkata://` handler (R11.3) and the autostart entry (R1.7.4), when on, at the stable
     link, so updates never break them.
  4. Starts the installed copy and quits. With **Delete the downloaded file** (checked) it deletes
     the file it was started from.
- **Run from here**: the AppImage runs where it is, adopted as before, without a menu entry; the
  question isn't asked again. **Install AppKata…** in ⋮ asks it later.

Each file Install writes (the copy, the entry, the icon) is written whole beside its place and
renamed over it, so a write that fails (a full disk, a quota) leaves what was there before, never
part of a file, and nothing beside it. What a write stopped part-way (AppKata killed, the power
gone) left beside them is removed at AppKata's next start, once the process that wrote it is gone,
and the App log (R14) names what was removed.

The step is recorded in the Audit. `appkata --install-self` does the same without asking (for
scripts and tests). An AppImage already in the install folder is never asked about. AppKata isn't
uninstalled from itself (R2.11.2): removing `<install folder>/appkata/`, the desktop entry and the
icon removes it, and the data folder (R1.8) stays until deleted.

R2.11.4. **Run from source (development, R1.2) or from another build**, AppKata only notifies: the
update shows as usual, and **Update** opens the project's releases page instead of installing.

R2.11.5. **Installed with its Windows setup** (R15.10; the path end to end is [G#61](https://github.com/MojoKata/AppKata/issues/61)), AppKata adopts its installation on first
start, from its own Uninstall registry entry. The scope (R15.4) is read at every start, from the entry
of the folder AppKata runs from, so after a reinstall in the other scope its updates are that scope's. It downloads and verifies the new
`AppKata-<version>-setup.exe` like any update, then shows the same **Restart AppKata** button. But a setup of its own that nothing verifies, with no checksum in its release and no valid Authenticode signature (R4.4's Unverified), is refused, where any other app's can still be installed: AppKata says "Update not installed: download unverified (no checksum, no signature)", keeps nothing of it and runs nothing.
Restarting runs the setup silently, for the same scope (R15.4), and the setup starts the new version
when it finishes. AppKata doesn't quit for it: it stays open, starting no install, until the setup,
once it is allowed to install, closes it just before it replaces its files (Windows' Restart Manager).
AppKata starts the setup without administrator rights, for Everyone too: the setup then
asks Windows for them itself (R15.2), with a UAC prompt that names the setup, and the new version
it starts runs as the user, without administrator rights. The setup waits for that restart in AppKata's data folder (R1.8), which the user's other
programs can change, so the restart checks it again: AppKata keeps the SHA-256 and the signature's
status (R15.11) it verified the download with, opens the file shared for reading alone (as R15.7.5
does), reads it once more, starts it, and lets it go only when the setup has ended or has closed AppKata.
A Quit while the setup runs asks first and then waits for the setup's end with the window closed
(R1.7.3), so the file stays held; the close the setup itself asks for is never kept waiting. When the
setup such a Quit waits for installs, the Quit wins over the setup's start of the new version:
AppKata notes in its record that a Quit waits (**Keep AppKata open**, R1.7.3, takes the note back),
the setup starts the new version with `--after-update`, and a start with that argument that finds
the note opens no window and ends, so AppKata is updated and closed. Every start drops the note. When the
setup such a Quit waits for installs nothing, for any of the reasons below, the Quit is kept: AppKata
quits, with why nothing was installed in the App log (R14.2) and said in no window, and what is
said below of the setup's file holds, so a setup that still waits is there at the next start.
AppKata keeps what it would have said in its record, beside the setup, and says it once when its
window next opens after a start; then it is dropped. It keeps the setup's exit code, when it isn't 0, the same way
whenever it quits after the setup has ended and before it has said so, whatever quit it (a Quit in the
wait for the setup's reason, which asks nothing; the session's end). A window closed to the tray
(R1.7.1) is no window to say it in either: wherever AppKata stays open and says so, below, with its
window closed, what it says is kept the same way and said once when the window is next opened. A minimized window is none either. What was kept is said as a message that stays until it is closed by its x, one message with a count of any others kept, "(+N more)" (R5.5.1), a link that shows the App log and closes the message, where a message about what AppKata is doing now goes by itself after a few seconds. A setup that is gone, can't be opened, or is no
longer the file that was verified, is not run: AppKata stays open and says so, forgets that
download, and offers the update again. A setup AppKata couldn't check just then (another program
has the file open, which is Windows' sharing or lock violation when the file is opened and no other
error then, or Windows' refusal of a read once it is open, as for a lock on a part of it; or Windows' signature check gave no answer for a setup that was signed) is not
run either, and is kept: AppKata stays open and says so, and the setup waits for the next restart. A setup that wasn't
signed at the download, or whose signature Windows couldn't check then, was verified by its SHA-256
alone: a signature that checks at the restart changes nothing, and it is run. When Windows asks about the setup before starting it and
is told no (R15.2), nothing is installed: AppKata stays open and says so, and the setup waits for
the next restart. That prompt is Windows' own for a downloaded file, before the setup runs; the UAC
prompt of an update for Everyone is the setup's, below. A setup that ends with AppKata still open and an exit code other than 0 has installed nothing, whatever stopped
it (for Everyone, its own UAC prompt declined; a failure of its own): AppKata stays open, says so
with the setup's exit code and what that code means (2: the setup was cancelled before it installed
anything, which for Everyone is its UAC prompt declined; any other: the setup failed), and the setup waits for the next restart. Exit code 0 is the one end
that installed: a setup that ends with it and leaves AppKata open has installed the update, the version that runs is still the old one,
and AppKata says "Restart to finish update"; it keeps nothing of that setup, and **Restart AppKata** then starts the installed version without running a setup again. The setup changes nothing while AppKata is open in another
account (R15.10), whose AppKata it can't close: it asks before it replaces or deletes a file, ends
with the installed version as it was, and tells the AppKata that waits for it why (it starts `appkata.exe
--setup-stopped=other-account` as the user who pressed the button, which hands the reason over), where it says "Update not installed: open in another account. Quit it there, then Restart to try again" and the setup waits for the next restart. That reason opens no window and brings none to the front: a window that is closed or minimized says it when the user opens it, as above. AppKata gives that reason half a minute to
arrive after the setup has ended, and says the setup's exit code only when none came. When no
AppKata is open to take the reason (a Quit that waited for the setup goes ahead when the setup ends,
which is before that start arrives), that start opens no window: it keeps the reason in AppKata's
record, in place of what was kept there for the setup's exit code, and the next start says it once
the same way. So does that start when an AppKata is still there and doesn't answer the hand-over
(R1.9), as one in the last moment of its quit doesn't. And when that start itself never ends and is
ended at its deadline (R1.9), the next start of AppKata keeps the reason it carried; an AppKata that takes that start with its window open says it at once. Run by hand, the setup says the same
and installs nothing. Nor does it delete or replace a file under an AppKata that is still open in
any session once Restart Manager has had its turn (one that couldn't be closed, or that the setup
was told to leave open): `appkata.exe` is the first file it replaces, which Windows refuses while
that program runs, and it deletes nothing of the older version before that, so the silent setup
ends there with the installed version as it was (R15.10). A setup that fails after Restart Manager
has closed AppKata (a file it can't replace, a full disk) has no AppKata left to tell, so it starts the
installed AppKata again, as the user who pressed the button, with `--setup-stopped=failed`. With no
AppKata open, that start opens AppKata, whose window says "Update not installed: setup failed. Restart to try again"
as a message that stays, and the setup waits for the next restart; when a Quit the user confirmed
waited for that setup, the start opens nothing and the next start says it. An AppKata the setup left
open takes that reason as it takes the one above, and gives it the same half a minute after exit
code 4 or 5, which are the setup's for stopping while it installs. Where the setup stopped there under an AppKata that is open in another account (R15.10), which it finds itself also where Windows couldn't list the running programs before, the reason is `--setup-stopped=held-by-another-account`: AppKata says "Update not installed: open in another account. Quit it there, then Restart to try again", and with no AppKata open that start opens AppKata as a failure's does. The option takes any one word as its reason, and the word's form is fixed for every later version's setup: ASCII letters (A to Z, a to z), digits (0 to 9), `-` and `_`, 1 to 64 characters (a value of another form is no reason: the start ends at its argument, and an open AppKata handed such a value logs its kind and says nothing of it): the setup is the new version's and the AppKata it starts the installed one, so a reason that AppKata doesn't know is said as "Update not installed: setup ended without installing. Restart to try again", and counts as one of a setup that may have closed AppKata: with no AppKata open its start opens AppKata. A downloaded setup that hasn't been run waits for **Restart AppKata** over a quit
and the next start of AppKata; once the version it installs is the one running, AppKata deletes
the setup and keeps nothing of it. A setup it can't delete just then (Windows refuses while a
program has the file open) stays named, by its path alone, and is deleted at the next start.

R2.11.6. **Track only** (R2.6.1) on AppKata's own Source turns this off on every platform: AppKata
then only notifies, as in R2.11.4. Track only and "updates itself" (R4.10) aren't opposites:
both stop AppKata installing an app's updates, but Track only also means AppKata never installs the
app, while an app that updates itself is installed by AppKata and left to update itself.
