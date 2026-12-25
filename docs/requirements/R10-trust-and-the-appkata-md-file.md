# R10. Trust and the AppKata.md file

R10.1. **The Trust table.** The load-bearing content of an `AppKata.md` file is the first
GitHub-flavoured Markdown table whose header row is `App | Source | Tags | Trust | Rating`.
Header matching ignores case and surrounding spaces. A title and introduction may come before
the table.

R10.1.1. **App**: the name of the application. Names must be unique within a file.

R10.1.2. **Source**: the git URL for the app. Rows are matched to Sources by normalized URL
(R2.3).

R10.1.3. **Tags**: a comma-separated list of tags (R10.4).

R10.1.4. **Trust**: how trustworthy the reviewer considers the app.

- `0`–`5`, or `⭐`, `★` or `☆` repeated up to 5 times. `☆` counts as empty.
- **0** tells the reviewer's audience to avoid the app (R10.6.1).
- An empty cell means no opinion.

R10.1.5. **Rating**: the reviewer's subjective rating, `0`–`5` stars, written the same way as
Trust. 0 is just a low rating. An empty cell means no opinion.

R10.2. **Parse warnings.** Invalid rows are skipped and reported as parse warnings on the
Trust (R7.6.3, R7.6.5). This includes:

- A duplicate App name.
- A bad tag.
- A Trust or Rating value that isn't 0–5.
- A version review without a version (`## <App>[]`), or two for the same version.
- A `::Details` or `::Settings` sub-section whose heading names no review in the section.
- A platform on a Trust, Rating or Tags line.
- The newest review's Trust, Rating or Tags differing from the table row (R10.3.3).

R10.3. **Review sections.** Below the table, each `# <App>` heading starts that app's section. The
heading text must exactly match the App column. A row without a section is valid. A section
without a row is ignored, with a parse warning.

A section holds the review of the app as a whole and, optionally, reviews of particular versions
(R10.3.2). Only these headings have a meaning; any other heading is part of the review text around
it:

| Heading | Holds |
|---|---|
| `# <App>` | The **app review**: text about the app, for no particular version |
| `## <App>::Settings` | The app review's settings (R10.3.1) |
| `## <App>[<version>]` | A **version review**: text about that version (10.3.2) |
| `### <App>[<version>]::Details` | What the reviewer had installed when writing it (R10.3.4) |
| `### <App>[<version>]::Settings` | What changes from that version on (R10.3.3) |

The file is already `AppKata.md`, so the headings don't repeat "AppKata". A reviewer writes the app
review first, then its settings, then version reviews oldest first; AppKata writes them in that
order, but reading them doesn't depend on it.

```
| App | Source | Tags | Trust | Rating |
|---|---|---|---|---|
| Zettlr | https://github.com/Zettlr/Zettlr | foss, donation, portable, signed | 5 | 4 |

# Zettlr

A Markdown editor for long-form writing, with citations.

## Zettlr::Settings

- Trust: 4
- Rating: 4
- Tags: foss, donation, portable
- Download filter (linux): `x86_64\.AppImage$`
- Auto update (linux): no
- Auto update (windows): yes

## Zettlr[3.5.1]

Release files are now signed, and the Linux AppImage updates itself.

### Zettlr[3.5.1]::Details

- Date: 2026-09-14
- Platform: linux x86_64
- Channel: GitHub release
- File: Zettlr-3.5.1-x86_64.AppImage
- SHA-256: 3c1f6a0b52d94e87c1a35f08b7e2d6490fa13c58e7b204d96c8a1f3075be9e07

### Zettlr[3.5.1]::Settings

- Trust: 5
- Tags: foss, donation, portable, signed
- Auto update (linux): yes
```

Here Zettlr 3.5.1 and later have Trust 5, Rating 4 (carried forward) and update themselves on
Linux too; versions before 3.5.1 have Trust 4.

R10.3.1. **Settings.** A `## <App>::Settings` sub-section (and a version's `### <App>[<version>]::Settings`)
is a list of `- <Option>: <value>` lines: the review's Trust, Rating and Tags (R10.3.3), the app's
recommended install options, the Source settings that describe the app (forge and download filter,
R2.6), and its package channels (R16.1.3). Track only and Include pre-releases are personal
preferences, so they aren't part of it. A line may name a platform, `- <Option> (<platform>): <value>`,
which overrides the line without one on that platform.

| Option | Value | Meaning |
|---|---|---|
| Trust | 0–5, as in the table | The review's Trust (R10.3.3) |
| Rating | 0–5, as in the table | The review's Rating |
| Tags | comma-separated tags | The review's tags, as a whole list |
| App menu | yes / no | Add a launcher (R4.3.1.1) |
| Command link | yes / no | A command in the command links folder (R4.3.1.3) |
| Stable name link | yes / no | The stable-name link (R4.3.1.2) |
| Forge | `github`, `github enterprise`, `gitlab`, `forgejo` (or `codeberg`), `gitea` | The forge type override (R2.6.5) |
| Download filter | a regex in RE2 syntax, in backticks | The download filter (R2.6.4) |
| Auto update | yes / no (`Auto updates` is read too) | The app updates itself (R4.10) |
| Flatpak | an app ID, optionally after a remote: `org.zettlr.Zettlr`, `flathub org.zettlr.Zettlr` | The app's Flatpak (R16.1.3); the remote defaults to `flathub` |
| Debian package | a package name | The app's package on Debian, Ubuntu and Mint (R16.1.3) |
| Fedora package | a package name | The app's package on Fedora, RHEL, AlmaLinux and Rocky Linux (R16.1.3) |
| Channel | `release`, `flatpak` or `package` | The way to install the app the reviewer recommends (R16.3.2) |
| Sandbox | a template name (`standard`, `offline-editor`, `online-app`, `messenger`, `media-player`, `developer`, `cli-tool`, `strict`) or `off` | The suggested sandbox template (R17.3) |
| Sandbox folders | paths, comma-separated; `+`/`-` prefixes add to / remove from the template's set; `:ro` marks read-only | Folder grants (R17.2, R17.3) |
| Sandbox network | yes / no | Whether the app may use the network (R17.2) |
| Sandbox sound | `play`, `record`, comma-separated; `+`/`-` prefixes add to / remove from the template's | Sound (R17.8) |
| Sandbox devices | `camera`, `x11`, the same way | Devices (R17.2.1, R17.9) |
| Sandbox services | `notifications`, `keep-awake`, `tray`, `media-keys`, `passwords`, `password-service`, the same way | Desktop-services capabilities (R17.5.1); a review can't grant the last two (R17.3.1) |
| Sandbox MPRIS name | a bus name below `org.mpris.MediaPlayer2`, as `org.mpris.MediaPlayer2.vlc`; with a `.*` suffix, that name and every name below it (`org.mpris.MediaPlayer2.chromium.*`), for an app that takes a name per instance | The app's own media-player name: the one name its `media-keys` service may own (R17.5.1). Without the line it may own any |
| Sandbox app folder | yes / no | The writable app folder (R17.7.1) |

Trust, Rating and Tags take no platform; a platform on them is ignored, with a parse warning.
The `Sandbox*` lines are Linux-only; on other platforms they're ignored.

- A **Download filter** is written in backticks so Markdown leaves its `\`, `*` and `_` alone. It
  is RE2 syntax, as every download filter is (R2.6.4): one that isn't valid there, such as one
  with a back-reference or a lookaround, or one longer than a filter may be, is ignored, with a
  parse warning that gives the filter and the reason. One AppKata had no memory to read (R2.6.4)
  is kept, with a parse warning that says so, and isn't used until AppKata is started again. The
  Download filters of one file may hold 16,384 characters in all, where a filter the file gives
  more than once counts once and one longer than a filter may be takes none of them: the first
  that would take them past that, and every new filter after it, is ignored, with one parse
  warning that gives that first filter.
  An unknown forge is ignored. So is a **Sandbox MPRIS name**
  that isn't one name below `org.mpris.MediaPlayer2` (the prefix alone with `.*`, which is every
  player's name, is none).
- **Recommended Source settings** apply to an app on this platform unless you set your own in
  Source settings (R2.6.7), with the same Trust order as the other options (R4.3.1.6): yours, then
  the highest Score, then name. They also apply to apps that only Trusts list. A recommended
  Download filter that matches no file here is ignored; your own isn't.
- **Platforms** are `linux`, and `win` or `windows`, without case; a line may also name `mac` or
  `macos`. Such a line never applies on Linux or Windows, but AppKata keeps it: rewriting the file
  writes it back, as `macos`, with the other platforms' lines. AppKata writes `linux`, `windows` and
  `macos`.
- **Which line applies:** within one Settings sub-section, the line for this platform if there is
  one, else the line without a platform. Across reviews, see R10.3.3. With no line at all,
  AppKata's own default applies (Settings, R11.1).
- Unknown options and unknown platforms are ignored.
- **The review dialog** (R8.4.7) writes this computer's options: App menu, Command link, Stable
  name link and Forge as lines without a platform, and **Auto update** (when you chose it) and the
  **Download filter** (this platform's, from Source settings) as this platform's lines, e.g.
  `- Download filter (linux): \`x86_64\.AppImage$\``, since their right value depends on the
  platform. It keeps the file's other lines, and drops this platform's lines for the options it
  writes without a platform, so the new values apply here too.

Options are matched without case; unknown ones are ignored. For people who trust the file, the
install options are a recommendation: they become the starting values when they install that app
(R4.3.1.6), and the install dialog says who recommended them ("Options recommended by mara-dev /
foss-picks"). Settings sub-sections aren't part of the review text shown in the App Detail panel.

R10.3.2. **Version reviews.** A `## <App>[<version>]` sub-section says "I reviewed this version". It
holds for that version and every later one, until a later version review says otherwise.

- The version is the project's own version, as its releases name it (`1.2.3`), without a leading
  `v`. A package's version (`1.2.3-4`, `1:1.2.3-1ubuntu2`) isn't used; the Details say which
  package it was (R10.3.4), and package versions are mapped to the project's version (16.7).
- The text is optional. A heading with only a Settings sub-section changes the verdict from that
  version on, for example to warn against a release the reviewer never installed:
  `## xz[5.6.0]` with `- Trust: 0`, then `## xz[5.6.2]` with `- Trust: 4`.
- There are no version ranges: a sequence of version reviews describes them.

R10.3.3. **Values over versions.** Each review (the app review, then the version reviews in version
order) has a Trust, Rating, Tags and options:

1. A review's value for an option is its own line, after resolving its platform lines (R10.3.1),
   else the value carried from the review before it. A version review sets only what changes.
2. The app review's own lines are those in `## <App>::Settings`. When it has no Trust, Rating or
   Tags line, it takes them from the earliest version review that has one, else from the table
   row.
3. **The table row is the newest review's Trust, Rating and Tags.** If the newest review's Settings
   give different values, the table row wins, with a parse warning: what people read in the table
   is what AppKata uses for the newest versions.
4. AppKata, when it writes a review (8.5), always writes Trust, Rating and Tags into that
   review's Settings and updates the table row when it's the newest, so the fallbacks in 2 matter
   only for hand-written files.

R10.3.4. **Details.** A `### <App>[<version>]::Details` sub-section is a list of facts about what the
reviewer had installed. Every line is optional; unknown lines are kept and shown as written.

| Line | Example |
|---|---|
| Date | `2026-09-14`, the day the review was written |
| Platform | `linux x86_64`, `windows x64` |
| Channel | `GitHub release`, `Flathub org.zettlr.Zettlr (verified)`, `Debian package 3.5.1-1`, `Fedora package 3.5.1-2.fc41` |
| File | The release file installed |
| SHA-256 | Its digest |
| Commit | The Flatpak commit installed |

Details never change scores. When the reviewer's SHA-256 or Flatpak commit equals the one about to
be installed, or the one installed, the App Detail panel says "Same file as <Trust> reviewed".
Only a whole one can be equal: all 64 hexadecimal digits. A shortened one (`3c1f…9e07`, or its first
digits alone) is kept as written and never gets that pill, since many files share it.

R10.3.5. **Which review applies to a version.** For a version *v*, a Trust's review is its newest
version review whose version is *v* or older, else its app review. Versions are compared as in R9.4;
a version that isn't semver-like is placed by its release's date when the release is known, and
otherwise matches only a version review of exactly that version. An installed version that can't be
placed gets the newest review.

R10.4. **Tags** describe characteristics of the app that the reviewer wants to surface.

R10.4.1. A tag starts with a letter, followed by letters and digits. Tags are case-insensitive
and are stored and shown in lowercase.

R10.4.2. Predefined tags:

| Tag | Meaning |
|---|---|
| `foss` | Free and open source |
| `donation` | The author accepts donations |
| `freemium` | Free, with paid features |
| `saas` | An account is required to use the app |
| `spyware` | Collects data about the user without consent |
| `malware` | Harmful or malicious |
| `ads` | Shows advertising |
| `tracking` | Telemetry or analytics, including opt-out ones |
| `nonfreenet` | Relies on a non-free network service |
| `nonfreedep` | Depends on non-free libraries or components |
| `nonfreeassets` | Artwork, sound or data under a non-free license |
| `upstreamnonfree` | The upstream source contains non-free parts that are stripped out |
| `knownvuln` | Has a known, unfixed security vulnerability |
| `unmaintained` | No upstream activity for a long time |
| `archived` | The upstream repository is archived or read-only |
| `nsfw` | Adult content |
| `reproducible` | Reproducible builds have been verified |
| `signed` | Release binaries are signed or have checksums |
| `offline` | Works fully without a network |
| `portable` | Runs without installation |

R10.4.3. **Warning tags** are `spyware`, `malware`, `ads`, `tracking` and `knownvuln`. They are
shown in the warning colour wherever tags appear.

R10.5. **The Catalog's apps.** The Catalog lists every Source, plus every app listed in the
`AppKata.md` of an enabled Trust whose latest change is verified (R10.7). An app that is a
Source and is also listed by Trusts, or is listed by several Trusts, appears once, with all its
origins (R2.9).

R10.5.1. The user's own `AppKata.md` (R8.1) is always treated as an enabled Trust. Its rows
count toward R10.6, without signature checks.

R10.5.2. Trusts are added only by the user. There is no default or starter Trust, and AppKata
works with Sources alone and no Trusts.

R10.6. **Combined score** for an app, across the enabled Trusts that list it:

R10.6.1. **Veto.** If any enabled Trust gives the app a Trust of 0, the app is **vetoed**.

R10.6.2. Otherwise, its Trust is the average of the Trust values given, and its Rating is the
average of the Rating values given, both weighted by each Trust's Score (R7.6.8): a 5-star
Trust's review counts five times as much as a 1-star Trust's. Score doesn't affect the veto. Both are shown to one decimal place, with the number of
reviewers.

R10.6.3. An app that no Trust reviews is **Unreviewed**. It has no score, and it is not
vetoed.

R10.6.4. **AppKata itself** (R2.11) always has a combined Trust of 5: you're running it. Its Trusts'
Trust values, including a 0, don't change that; its Rating is combined as usual.

R10.6.5. **Scores for a version.** Each Trust's Trust, Rating and tags are those of its review for a
version (10.3.5), and are combined as above for that version:

- **Catalog** tiles and the App Detail panel of an app that isn't installed: the latest release,
  the one **Install** would install. Vetoed apps (R12.6) are those vetoed for it.
- **Apps** rows and the App Detail panel of an installed app: the installed version. When it's
  vetoed, the row has a red **Avoid** pill and the panel a red banner, "A trusted reviewer says to
  avoid the version you have (5.6.1)", with the reviewer, the version their review starts at, and
  **Update to 5.6.2** when a newer release isn't vetoed. A sync that newly vetoes an installed
  version shows a system notification, "A trusted reviewer says to avoid xz 5.6.1".
- An **update** to a vetoed version shows "Avoid" next to it and is left out of **Update all**.
- The **Versions** list (R5.7.5.1): each version's combined Trust, and avoided versions dimmed.
- Each review row in the App Detail panel (R5.7.6) says which version the review is of ("reviewed
  2.0.1"), and its earlier reviews are under a collapsed "Earlier reviews (2)".

R10.7. **Signed changes.** Every commit that changed `AppKata.md` or the Trust's keys folder
(`.appkata/keys/`, R10.7.1) since the last verified commit must be signed by an enabled Authority
of the Trust. Accepted signature types:

- **GPG**, verified against the Authority's public key.
- **SSH**, verified by AppKata itself against the Authorities' public keys. An SSH signature
  carries the key it was made with: the commit is accepted when the signature verifies with that
  key and the key is an enabled Authority's, by its fingerprint. An SSH fingerprint is compared
  as it is written: it is base64, where a capital and a small letter are different digits (an
  OpenPGP fingerprint is hex digits, the same key in either case). No `allowed_signers` file is
  built and OpenSSH isn't used, because `ssh-keygen -Y` needs OpenSSH 8.2+ and some supported
  systems ship older ones.
- **Nostr**, for ngit Trusts, where the repository state event is signed by a maintainer's
  npub.

X.509 is not supported. Signatures are verified locally; the forge's "Verified" badge is not
used.

The SSH key types that are checked are Ed25519, RSA and ECDSA P-256. An RSA key is one of 2048
to 16384 bits, the largest OpenSSH takes, with a public exponent of at most 32 bits. A signature
made with any other SSH key (ECDSA P-384 or P-521, a hardware-backed `sk-` key, DSA, an RSA key
outside those sizes) can't be verified: the change counts as one whose signature doesn't verify
(R10.8) and is not applied, and such a key can't become an Authority. An Ed25519 key that is
one of the curve's eight points of small order is no key, though OpenSSH takes it: a signature
anyone can write verifies with one. A signature that names such a key can't be read (R10.8),
however the point is written, and names no signer.

R10.7.1. When a Trust is added (R7.6.2), the commit that last changed `AppKata.md` or the keys
folder, whichever changed later, must be signed. Its signing keys become the first Authorities,
trusted on first use after the user confirms them. When branches that each changed the file or the
folder were joined by a merge that left both as every one of them had them, several commits
changed them last: each of them must be signed, and the signing keys of all of them are shown.

An OpenPGP Authority is a main key, known by that key's fingerprint. A commit signed with one of
the key's signing subkeys is signed by that Authority, and it is the main key's fingerprint and
user ID that are shown, when a Trust is added and for a new signer (R10.8).

An SSH signature carries the key it was made with (R10.7). An OpenPGP signature only names its
key, by a fingerprint, so AppKata looks for that key, in two places and in this order:

1. **The Trust's own repository.** A Trust publishes its signers' public keys in the folder
   `.appkata/keys/` at the root of its repository: armored OpenPGP public keys in files named
   `*.asc` or `*.pub`, one key or several to a file, in the folder or a folder below it. The command
   that writes such a file is
   `gpg --armor --export-options export-minimal --export <fingerprint> > .appkata/keys/<name>.asc`.
   `export-minimal` leaves out the signatures other people put on the key: AppKata doesn't read
   them, and with them a key's file can be larger than one that is read. A revocation is published
   in the same folder and the same kind of file (R10.7.4). Files of any other name, and keys that
   aren't armored, are not read.

   The folder is signed like `AppKata.md`: a commit that changes anything in it must be signed by
   an enabled Authority (R10.7), and one that isn't stops the Trust as an unsigned change to the
   file does (R10.8). So the folder is read only as a verified commit has it: as the last verified
   commit has it, at a sync, and as the commit the Trust would start at has it, when a Trust is
   added or imported (R11.2). It is never read as the tip of the branch has it, and never as the
   commit whose signer is looked for has it. A key that a commit publishes is found for the commits
   after it, once that commit is verified: a new signer's key is published by an Authority, in a
   commit before the signer's first, and a signer whose own commit adds their key is looked for at
   the key server.

   At most 64 of these files, none of more than 256 KiB, and 1 MiB of them in all, are what the
   folder may hold. Over one of those limits nothing in it is read, since no part of it can stand
   for the whole, and no commit can be checked with the keys of a folder that wasn't read. So a
   Trust can't be added or imported at a commit that has such a folder, whatever kind of key signed
   it, and at a sync the Trust stops at that commit, as it does at a change whose signature doesn't
   verify (R10.8), though an Authority signed it: its row shows the limit and the commit, the
   changes verified before it are applied, and that commit and the ones after it are not. A commit
   keeps its folder whatever later commits do, so that stop doesn't end when a later commit clears
   the folder: it ends when the commit is made again within the limits, which the last verified
   commit under it allows (R10.7.2).
2. **keys.openpgp.org**, when the repository doesn't hold the key. AppKata asks it over HTTPS for
   the key with the fingerprint the signature names
   (`https://keys.openpgp.org/vks/v1/by-fingerprint/<fingerprint>`). That fingerprint is all the
   request says: not the Trust, its URL or the commit. As with any request, the key server also
   learns the address it came from and when. It is asked when a Trust is added, and at each Sync
   for as long as a change of a Trust is signed by a key that hasn't been found (R10.8); R10.7.4
   has the other times it is asked, each about a key AppKata has: a signer's when a Trust is added
   or imported, and an Authority's own. What the signer's own commit has in its keys folder, a
   folder over its limits too, is not read and decides nothing here: the key server is asked, and
   the key found there makes its owner a new signer to confirm (R10.8).

Finding a key proves nothing by itself, wherever it was found: the commit's signature must verify
with it, and the user must confirm the key, when the Trust is added or as a new signer (R10.8). Of
a file of several keys only the signer's key is kept. When the key is found in neither place the
Trust is not added, and the dialog says which key was looked for and where.

R10.7.2. **Rewritten history.** If the last verified commit is no longer an ancestor of the
branch, for example after a force-push, the change is treated as unsigned.

R10.7.3. **Merges.** A commit changed `AppKata.md` when its file differs from the file of any
of its parents, and it changed the keys folder when what it has there differs from what any of
its parents has: what this section says of the file holds for the folder too, and for the two
together. So the commits of a merged branch are checked like those on the main line, and so is a
merge commit that chose between its parents or wrote its own.

A merge that brings nothing new needs no signature. That is a merge whose file is the file of one
of its parents, where every other parent either has that same file or brought no change of its
own: none of the commits it adds to that parent's history changed the file. The line of the
parent whose file it is has been checked commit by commit, and the merge added nothing to it. A
forge's merge button makes such a merge when it joins work that didn't touch the file, also from a
branch begun before the file's last change, and when it brings a branch's signed change into a
main line that didn't change the file meanwhile.

Every other merge is a change, and is treated as unsigned unless an Authority signed it, a forge's
merge button's too: one that joins changes made on two sides, one that keeps one side's file over
a change another side made (the old file put back over a newer one), and one that writes a file
no parent has. A merge that an Authority signed doesn't vouch for an unsigned commit it brings in.
The version applied is always built on the one applied before it: a signed commit on a branch that
no signed merge has joined to that one doesn't replace it.

R10.7.4. **An OpenPGP key that changes.** An OpenPGP key changes after an Authority was added: its
owner gives it a later expiry date, adds a signing subkey to it, or revokes it. So the copy of the
key AppKata keeps for an Authority is brought up to date. At every sync AppKata reads the keys the
Trust publishes in the `.appkata/keys/` folder of its repository, as the last verified commit has
it and then as each commit it verifies has it, in the order of the history (R10.7.1), and adds to
its own copy what a published copy of the same key holds that its own doesn't. What a key's owner
publishes so counts from the commit that publishes it: the changes after that commit are checked
with it, and a change before it in the history was checked without it, so a revocation doesn't
take back a change its key signed under the commit that publishes it. A change on a branch beside
that commit, neither under it nor built on it, is checked too with what the commit takes away from
the key that signed it (a revocation of the key or of a signing subkey, an earlier end date),
whichever of the two the history lists first: a change signed by a revoked key counts only under
the commit that publishes the revocation, never on a branch beside it. That is said of the changes
a sync has yet to apply: a change that an earlier sync applied stays applied when the revocation
of its key arrives afterwards on a branch beside it, since the version applied never goes back
(R10.7.3), and the revocation counts for the key's changes from then on. What the commit adds to a
key, a signing subkey or a later date, counts in the history's order alone: for the changes listed
after the commit, and not for a change on a branch beside it that the history lists first. Such a
change stops the Trust as one whose key isn't found or has expired (R10.8), and it is applied once
the key server has that copy of the key (R10.7.1, and below). When a Trust stops at a change
(R10.8), a change that wasn't reached may be such a publication, unless it is built on the change
the Trust stopped at; so the version applied is then the last verified one that every such change
is built on. The commit that publishes a copy is checked like any other, with the copy AppKata has
by then: the owner of a revoked key publishes the revocation in a commit signed with that key,
which AppKata's copy doesn't yet know as revoked, or another Authority publishes it; and a key
that is already past its date in AppKata's copy can't sign the commit that brings its later date,
which is published while the key is in its dates, or by another Authority, or found at the key
server (below). A copy is of the same key when its main key has the Authority's fingerprint; no
other key is taken for it, whatever name it carries. Only what the key's owner signed with that
key is added, and nothing is ever taken away: an older copy doesn't undo a revocation or bring an
earlier expiry date back. That holds for each of the key's subkeys too: a signing subkey its owner
retired, by revoking it or by giving it an end date that has passed, stays retired, and stays in
AppKata's copy as such, whatever older copy is published afterwards.

The key server is asked as well (R10.7.1). Before a change signed by an enabled Authority's
OpenPGP key is applied, AppKata asks keys.openpgp.org for that key, by the Authority's
fingerprint, and takes its copy in the same way: once in a sync for a key, and only in a sync that
has a change by that key that isn't applied yet. Whoever can push to the Trust's repository
chooses the history a follower is given, and can leave out the commit that publishes a revocation;
the key server's copy is not theirs to choose. What is found there has no commit it counts from:
it counts for every change by that key that isn't applied yet, so a key revoked there signs no
such change, the commit in which its owner publishes that revocation neither. It is asked in that
way too when a Trust is added or imported (R11.2), once for each OpenPGP key that signed a commit
the Trust would start at, and no Trust is added at a commit whose key is revoked there. When the
key server can't be reached or has no copy, AppKata's own copy is the one used. A key server that
gave no answer (a request timed out, couldn't connect, met its rate limit, or ended in HTTP 502,
503 or 504 or in an answer cut short) is asked nothing more in that Sync or import. When a change is signed by an enabled Authority's expired key
and the repository has no newer copy, the key server is asked the same way, unless this sync asked
for that key already. A change signed by a key or a subkey that has expired or was revoked, as the
copy then stands, counts as one whose signature doesn't verify (R10.8).

A revocation is published as the revoked key's export, or by itself: the revocation certificate
gpg makes with a key (`gpg --gen-revoke`, or the one gpg keeps for a key in `openpgp-revocs.d`), in
a file of the keys folder named like a key's. Such a block holds no key, so it is offered to
AppKata's copy of each OpenPGP Authority's key in turn, each in a keyring of its own, and gpg takes
it only for the key whose owner made it. A block that holds a key is read as that key and never
meets the copy of another.

A key's owner publishes its revocation themselves in this order: the revocation certificate is
written into the keys folder as it is (the one gpg keeps in `openpgp-revocs.d` has a colon before
its first line, which is taken out), without being imported into the owner's own keyring; the
commit that adds it is signed with the key; and only then is the certificate imported
(`gpg --import`). gpg signs with no key it holds a revocation of, so an owner who imports it first
can no longer sign the commit that publishes it. The other way is for another Authority of the
Trust to publish the certificate, in a commit that Authority signs: the owner then signs nothing.
Once keys.openpgp.org has the revocation as well, a follower that hasn't applied the owner's own
commit stops at it (above), while another Authority's commit is applied whenever it is synced.

A key may name a **designated revoker**, another key that is allowed to revoke it. That revoker's
revocation (`gpg --desig-revoke`, published as gpg writes it or inside the revoked key's export)
counts when the revoker's key is known: published in the keys folder, or the key of another
Authority of the Trust. AppKata checks it in a keyring of its own that holds just the key and its
revoker's, and from then on keeps the revoker's key with its copy of the Authority's key, so the
key stays revoked whatever the folder holds later and whoever is an Authority later. While the
revoker's key is in neither place the revocation can't be checked, and doesn't count.

R10.8. **Unsigned changes and unknown signers.**

- A change that is unsigned, or signed by a disabled or removed Authority, is **not applied**.
  AppKata keeps using the last verified version, and the Trust row shows a warning.
- A change whose signature doesn't verify is not applied either, with the same warning: one that
  doesn't match the commit, one whose own end date has passed (an OpenPGP signature may carry
  one, apart from its key's), and one that can't be read at all (cut short, or not what its format
  asks). Such a signature names no new signer.
- A Trust that can't be synced, for one of these reasons or any other, says so on its row and
  doesn't hold back the Sync of the other Trusts or of the apps.
- A change signed by a key that isn't an Authority, with a signature that verifies, is also not
  applied. The key appears in the Trust Detail panel as a pending new signer (R7.6.6). Choosing
  **Trust signer** adds it as an Authority and applies the change.
- A change signed with an OpenPGP key that AppKata can't find (R10.7.1) is not applied either,
  and the Trust row's warning names the key, the commit and where it was looked for: the key
  server only when it answered. Nothing has verified the signature, so nobody is shown as a new
  signer, whatever author the commit names. The key is looked for again at each Sync. Once it is
  found, its owner is a pending new signer as above; when it is an Authority's own key, in a
  newer copy than AppKata had (R10.7.4), that copy is kept and the change is applied.
- Disabling an Authority doesn't affect commits verified before it was disabled.

R10.9. **Authority identities.**

- **Nostr keys**: the kind-0 profile gives the name, avatar and NIP-05.
- **GPG and SSH keys**: the key's user ID or the commit author gives the name and email; the
  avatar comes from the forge account that owns the key where the forge exposes it, otherwise
  an identicon generated from the fingerprint.
