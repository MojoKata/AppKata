# R16. Package channels (Linux)

AppKata should be one place to find, install and review apps, and still get along with the
distribution's own updates and app stores (GNOME Software, KDE Discover, Mint's Software Manager).
This section adds Flatpak remotes and the distribution's repositories as ways to install an app.
Containers test it (`scripts/test-channels.sh`). Installing an older Flatpak commit from the Versions
list (R16.5.7) is a gap, [G#57](https://github.com/MojoKata/AppKata/issues/57), and so is checking three facts on real systems,
[G#58](https://github.com/MojoKata/AppKata/issues/58).

R16.1. **Channels.**

R16.1.1. An app is still its git project URL (R2.1); what Trusts review doesn't change. A **channel**
is a way to install it:

| Channel | Identified by | Built by | Signed by |
|---|---|---|---|
| **Release** (R2.4, R4.2) | A file in the project's release | The project | The project, sometimes (R4.4) |
| **Flatpak** | A remote (`flathub`) and an app ID | Flathub's build servers, from a manifest kept by the project (verified) or by someone else | The remote's key |
| **Package** | A package name in the distribution's repositories: apt on Debian, Ubuntu and Mint; dnf on Fedora, RHEL, AlmaLinux and Rocky Linux | The distribution's packagers, often with patches | The distribution's keys |

An app may have all three. Channels exist on Linux only.

R16.1.2. A channel that comes from a repository AppKata didn't add (a PPA, a vendor's apt
repository, a Flatpak remote other than Flathub) is shown with that repository's name. AppKata
never adds repositories itself, except Flathub (R16.3.4), and nothing it installs adds one
(R4.3.2). Flathub is the remote named `flathub` that fetches from Flathub's own repository,
`https://dl.flathub.org/repo/`. A remote of that name with any other address is not Flathub:
nothing is read or installed from it as Flathub's (R16.3.4), and nothing is shown as signed by
Flathub for it (R16.3.6).

R16.1.3. **Linking a channel to an app.** The first that applies:

1. The user's own link, set in Source settings (R2.6.7: **Flatpak** and **Package** fields) or
   when adding a Source from Explore (R16.2.4).
2. The channel the app is installed through, as its install recorded it: an app installed from a Flatpak or a
   package stays linked to it, whoever's line linked it then.
3. A Trust's `Flatpak`, `Debian package` or `Fedora package` line (R10.3.1): that of the one Trust whose
   recommendations apply to the app, as every recommended value is (R4.3.1.6: the Trust picked in the install
   dialog, else your own `AppKata.md`, else the highest Score, then name), as its review has the line for the
   version being installed, else for the installed version, else for its newest (R4.3.1.6). What another Trust says of a line this one leaves out is not added. `Debian package` is used on Debian,
   Ubuntu and Mint; `Fedora package` on Fedora, RHEL, AlmaLinux and Rocky Linux.
4. **AppStream** (R16.2.2): a component whose `vcs-browser`, `homepage` or `bugtracker` URL is a
   forge project URL that normalizes (R2.3) to the app's, or whose ID equals the `<id>` in the
   project's own metainfo (R3.2).

A name match alone never links a channel (it can still find a foreign install, R4.5).

R16.1.4. **Checking a link.** AppKata checks every link it uses against what it can fetch:

| Channel | Checked against |
|---|---|
| Flatpak (Flathub) | The ID in the project's own metainfo; Flathub's **verified** flag (the project proved it owns the ID); the build manifest in `github.com/flathub/<id>`, where the sources of the app's own module (the last one) should include the app's git URL |
| Debian package | The AppStream URLs; `Repository` in the package's `debian/upstream/metadata` |
| Fedora package | The AppStream URLs; `URL` and `Source0` in the package's spec on `src.fedoraproject.org` |

The result shows on the channel (R16.3.1, R16.6.1): **Matches the project**, **Unchecked** (nothing
to check against), or, in the warning color, "<Trust> links org.example.App, but its build comes
from github.com/someone/fork"; for the link an installed copy was installed through (R16.1.3), which
names no Trust, "The installed copy's link: its build comes from github.com/someone/fork". A channel
that fails its check is never **Recommended**; it can still be installed.

Only another project on a forge fails a check: the sources of the app's own module, or the
packaging's addresses, name a project on a forge (a public one such as github.com, gitlab.com or
codeberg.org, or the app's own host), and none of them is the app's own project or a file under
it. An address that names no forge project, such as a release tarball on a download host or a home
page, counts for nothing: a channel with only such addresses is **Unchecked**. An address is judged
as what is fetched: `github.com/owner/app/../../someone/fork` names `someone/fork`, and
`github.com:443`, `github.com.`, `www.github.com` and `codeload.github.com` are github.com, under
any scheme and however its letters are written (`HTTPS://`). For a Flatpak, the ID and the verified
flag come first: one whose ID is the one in the project's own metainfo, and which Flathub says is
verified, **Matches the project** whatever its manifest's sources name. The ID alone makes an
Unchecked Flatpak match and takes no warning away, and neither does the verified flag alone.

An address AppKata can't place is not one that counts for nothing: one it can't read, or one on a
forge's host under another name or port (`gist.github.com`, `github.com:8443`), where what is
fetched may be a project's. Where a Flatpak's sources name no project and one of them is such an
address, the link is **Unchecked** and the ID alone doesn't make it match. An address can't be
read when its host or its path has an encoded or a backward slash (`%2F`, `%5C`, `\`), which hosts
read differently, or when there is white space anywhere in it. What follows a `?` or a `#` is no
part of the host or the project, and a slash there doesn't matter: a download host's
`...tar.gz?r=https%3A%2F%2F...` counts for nothing, like any other of its addresses.

A source of the app's own project counts by what it names to build, because a forge serves under a
project's address what was never the project's: a commit of one of its forks, a pull request the
project never took, or a file anyone attached to its tracker. Only a forge's own ways of serving a
project's code count: the repository itself (a git source), a release's file
(`releases/download/...`, GitLab's `-/releases/<tag>/downloads/...`), and the archive or a file of
a tag, a branch or a commit (`archive/...`, `tarball/...`, `zipball/...`, `raw/...`, `blob/...`,
GitLab's `-/archive/...` and `-/raw/...`, and `tar.gz/...` and `zip/...` on GitHub's host for
archives). Any other address under the project's doesn't count: a file attached to an issue or a
comment (`attachments/...` on Forgejo and Gitea, `files/...` and `assets/...` on GitHub,
`uploads/...` on GitLab), a patch of a pull request, a commit or a comparison, a wiki's page.

A release's file counts as it is, and so does a git source that names nothing (it builds the
default branch). Any other name is settled by asking the project's forge what it is, never by how
it looks: a git source's `branch`, `tag` or `commit`, and the name in the address of an archive or
a file (`archive/<name>.tar.gz`, `raw/<name>/...`; what follows the name there is a file inside
it, and is not read), with its percent escapes read as the forge reads them.

- **A tag or a branch** counts when the forge says the project has one of that name, written by
  its name or as `refs/heads/...` or `refs/tags/...`, so a tag `2024` is a tag. The tag of a
  release is one the forge has said already, when the release was fetched (R16.1.5).
- **A commit** given whole (40 or 64 hex digits) counts when the forge says one of the project's
  own branches or tags holds it. GitLab is asked which of them do. GitHub, Forgejo and Gitea are
  asked to compare it with the default branch, then with the tags of the project's three newest
  releases, then with each of its branches. A comparison the forge has no answer for is passed
  over, and the next is asked: a commit on a branch that has no history in common with the default
  branch (one the project keeps apart, for its packaging or its pages) gets no answer there, as a
  commit the forge doesn't have gets none, and counts when that branch or a tag holds it.
- **Anything else doesn't count:** a pull request's ref (`refs/pull/7/head`), a name the forge
  says is no tag and no branch of the project (a commit given by its first digits is one), a name
  git lets no tag or branch have, which a git revision is (`<commit>~0`, `<commit>^0`, `main@{0}`)
  and about which nobody is asked, a name with a `/` in it that isn't written under `heads/` or
  `tags/`, and any name on a forge AppKata can't ask.

At most ten requests are made to the forge for one build, and a name they haven't settled doesn't
count. With no other source of the project the link is **Unchecked**, with no "Built by" line, and
its detail is "a source the project didn't make": like an address that can't be placed, such a
source isn't one that counts for nothing, and the ID alone doesn't make the link match. Where the
forge couldn't be asked about a name (an outage), nothing is said of the build yet, and what the ID
said before stays until the forge answers (R16.1.5).

The manifest is read as YAML or JSON, not searched as text. Only the sources of its last module
are the app's: flatpak-builder builds that module last, on top of the others. What another module
builds from (a dependency), what a comment says and where an update checker looks
(`x-checker-data`) are not sources of the app, and the app's git URL there is no match. A manifest
AppKata can't read, or whose last module is kept in a file of its own, leaves the link
**Unchecked**.

The Flatpak checks are Flathub's own, so they are made only for a link on Flathub. A Flatpak link
on any other remote (R16.1.2) has nothing to check against: it is **Unchecked**, AppKata asks
Flathub nothing about it, and what Flathub says of the same app ID is never shown for it.

R16.1.5. **When the checks run.** Each check runs when its answer can change:

- **Flathub's verified flag:** every sync (R9.2), as a conditional request (`If-None-Match`), so an
  unchanged answer costs almost nothing. Losing verification shows at the next sync, and an app
  Flathub no longer has is not verified.
- **The build manifest:** only when the Flatpak's newest commit on the remote changes, that is,
  when Flathub publishes a new build; between builds the manifest that made it can't change. It is
  read as a raw file (`raw.githubusercontent.com`), not through GitHub's API, so it doesn't use up
  the API's rate limit (R2.4.1). A new build's manifest is judged afresh: the match, the warning
  and the "Built by Flathub from <tag>" of the build before it go unless the new manifest says
  the same. What a source of the project names (R16.1.4) is asked of the app's forge with it,
  through the forge's API: a request or two for a tag or a branch and more for a commit, ten at
  most for one build, each asked once, and none for a build whose sources name nothing to ask about.
  Nor is the forge asked what it has already said. A tag of a release the last fetch kept (R2.4)
  is the project's with nothing asked: the forge gave it with the release. That the project has a
  tag, and that one of its branches or tags holds a commit, is kept for good, so a new build of
  the same sources asks nothing. Any other answer is asked for again at the next build, since it
  can change (a tag is made later, a commit merged, a branch removed), and is kept meanwhile for
  the build it was asked about: a sync after an outage asks only what the forge hadn't answered
  about that build, and the ten requests are the build's across those syncs.
- **The AppStream URLs:** every sync, from the distribution's AppStream data on this computer, which
  costs no request. A match they no longer give goes at the next sync, and the packaging metadata
  is judged in its place.
- **Distribution packaging metadata:** when the package's version in the repositories changes,
  and judged afresh like a new build's manifest.

A file that isn't there is an answer too: a Flatpak with no manifest in `github.com/flathub/<id>`,
or a package with no such metadata, is **Unchecked**, and the file isn't asked for again until the
commit or the version changes. Only a host that couldn't be reached, or that said to come back
later (R9.2.1), is asked again at the next sync: the manifest's, or the forge asked about a name.

R16.2. **Finding apps.**

R16.2.1. Channels don't add apps to the Catalog (R10.5): the Catalog is still the Sources and the
Trusts' apps. An app in the Catalog shows the channels it has (R16.6.1).

R16.2.2. **AppStream catalog.** The distribution publishes AppStream data for its repositories.
AppKata reads it directly; `appstreamcli` isn't needed.

| Distribution | Where | Refreshed by |
|---|---|---|
| Debian, Ubuntu, Mint | `/var/lib/apt/lists/*_dep11_Components-<arch>.yml.gz`, and the icon tarballs next to it | `apt update` |
| Fedora, RHEL, AlmaLinux, Rocky Linux | `/usr/share/swcatalog/xml/` (older releases: `/usr/share/app-info/xmls/`) | Updates to the `appstream-data` package |

Only components that are apps are used: type `desktop-application` or `console-application`.
Left out:

- Every other type (`runtime`, `font`, `codec`, `inputmethod`, `firmware`, `driver`,
  `localization`, `addon`, `service`, `operating-system`).
- Parts of the desktop: components with `<compulsory_for_desktop>`.
- Ubuntu's transitional packages that install a Snap (`firefox`, `chromium-browser`,
  `thunderbird` on releases where they do): a package that depends on `snapd` and whose
  description says it's transitional.

Without a catalog (servers, minimal installs), the distribution's Explore item is disabled, with
the tooltip "No AppStream catalog on this computer".

R16.2.3. **Explore** (R7.7) gains two items after **ngit**: **Flathub** (Flathub's public search API)
and the distribution, named for it (**Ubuntu**, **Fedora**…; the local AppStream catalog, R16.2.2,
offline). A match shows its app ID or package name, summary, Flathub's **Verified** chip, and the
project URL found (R16.1.3), such as "github.com/laurent22/joplin".

R16.2.4. **Adding one as a Source.** An app is still a git project, so **Add source** needs the
project URL: it opens Add source (R7.2) with that URL and the channel link filled in. When no
project URL was found, the button is disabled ("No project link found") and **Enter git URL…**
opens Add source with only the channel link; the user types the project URL, and AppKata checks
the link against it (R16.1.4) before saving.

R16.3. **Installing.**

R16.3.1. **Channel cards.** The install dialog (R4.9) has one card per way to install the app here:
the release files (R4.2.1), then each linked channel; a channel only another Trust links waits behind **Show additional channels…** (R4.9.2). A channel card shows:

- **Flatpak**: "Flathub · <app ID>", a **Verified** or **Community** chip (R16.6.1), "Built by
  Flathub from <tag>" when its manifest says so, "Sandboxed · for you only; no admin password",
  and its download size. A Flatpak on another remote has that remote's name in place of "Flathub"
  (R16.1.2), and neither the chip nor the "Built by" line (R16.1.4).
- **Package**: "<Distribution> package · <name> <version>" and its repository ("universe"),
  "Installed for all users with apt (or dnf); needs your admin password", how far it is behind the
  project ("4 releases behind", R16.7.2), and its size.
- For either: who will update it (R16.5): "Ubuntu updates it automatically" or "Not updated
  automatically", and the result of the link check (R16.1.4).

R16.3.2. **Which card is Recommended.** The `Channel` line (R10.3.1) of the Trust whose
recommendations apply to the app (R16.1.3: the Trust picked, else your own, else the highest
Score, then name), "Recommended by <Trust>". The line names a way to install the app (R10.3.1), not a
link: the card of that way is the one, whichever link the app has for it (R16.1.3), an installed copy's
own too. Otherwise, in this order: a verified Flatpak, the
release files in the order of R4.2, a community Flatpak or one on a remote other than Flathub, the
distribution's package. A channel that failed its link check (R16.1.4) comes last and is never
Recommended, whoever recommends it: a `Channel` line that names it recommends nothing, and the
order above decides. When it is the only card, no card is Recommended.

R16.3.3. **When the dialog asks.** As in R4.9.1, when there is more than one card. The answer (the
channel, or the kind of file) is saved with the app (R4.9.3) and used for updates. Apps with only a
channel and no release files still open the dialog to show what will happen. A channel is saved
before its install starts, so it can be saved for an app that isn't installed: the install failed
or was cancelled, "Add Flathub?" was dismissed, or the app was uninstalled since. **Install** then
goes through that channel again without asking; where the channel is no longer offered, the
install is decided as a first one.

A channel is saved as the card it was chosen from: the Flatpak's app ID and remote, or the
package's name. **Install** goes through it without asking only while the card offered now has the
same ones and its link check (R16.1.4) hasn't failed. Otherwise the install is decided as a first
one, so the dialog shows the card as it is now, with its warning.

R16.3.4. **Installing a Flatpak.** Per user, with no elevation, from the remote its link names
(R16.1.3), which is Flathub where the link names none:

1. For a Flatpak on Flathub: when the Flathub remote isn't configured for the user, AppKata asks
   once, "Add Flathub?", and runs `flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo`.
   A Flathub set up for all users only, as Linux Mint ships it, isn't the user's: the question is
   asked there too. Until it is answered, what the card shows of the Flatpak (R16.3.1) and the
   commit the link check goes by (R16.1.5) are read from the remote the system has.
2. `flatpak install --user --noninteractive <remote> <app ID>`, with its progress shown as in R4.8.
3. The record (R4.1) holds the remote, the ref and the commit.

The same question is asked for a release's Flatpak bundle that gets its runtime from Flathub, where
the user has no remote named `flathub` (R4.3.2): on **Add Flathub**, AppKata runs the command of
step 1 and installs the bundle again.

A remote other than Flathub is never added (R16.1.2), and "Add Flathub?" isn't asked for it. When the
user doesn't have that remote, the Flatpak's card (R16.3.1) is still shown, dimmed, and can't be
chosen. It says why: "The <remote> Flatpak remote isn't set up on this computer", or, where the
remote is set up for all users only, "The <remote> Flatpak remote is set up for all users only, not
for you". Like a channel that failed its link check, the card comes last and is never
**Recommended** (R16.3.2). Should the remote go while the dialog is open, the install fails with
the same words and installs nothing.

A remote of the user's named `flathub` that isn't Flathub (R16.1.2) is treated the same way: the
card of a Flatpak on Flathub is dimmed and says "Your flathub Flatpak remote isn't Flathub: it
fetches from <address>", "Add Flathub?" isn't asked, since the name is taken, and nothing is
installed. What a card shows and the commit the link check goes by (step 1) are never read from
such a remote, the user's or the system's.

R16.3.5. **Installing a package.** Through the package backend (R16.8):

1. A dry run first gives the plan. A plan that only adds the package and its new dependencies
   installs straight away; the dialog's card already said how much it downloads.
2. A plan that removes or downgrades anything, or upgrades packages other than new dependencies,
   is shown in a confirmation listing those packages; **Install** is red and the default is
   **Cancel**. A plan that removes a package marked essential or protected, or a metapackage of
   the desktop (`ubuntu-desktop`, `task-gnome-desktop`, `@workstation-product`…), is refused:
   a dialog titled "Can't install <app>" (or "Can't uninstall <app>", R16.4.3) says what the plan
   would remove ("It would remove ubuntu-desktop, which this computer needs.") and has **Close**
   alone. Nothing is installed, updated or removed.
3. The record holds the package name, the manager, the repository, and whether the package was
   already marked as a dependency (R16.4.3).

R16.3.6. **Verification** (R4.4). flatpak checks a Flatpak's commits against its remote's key, and
apt and dnf check packages against their repositories' keys. AppKata shows **Verified** only for
a copy that was checked so, with the tooltip "Signed by Flathub" or "Signed by Ubuntu" (the
remote's or the repository's own name, as R16.1.2 shows it; "Signed by its repository" when it
gives none):

- A Flatpak, when signature checking is on for the remote it came from. A remote added with
  `--no-gpg-verify`, and the one a bundle installed from a file leaves behind, have it off. A
  remote named `flathub` that isn't Flathub (R16.1.2) counts as having it off: whose key it checks
  against, nobody can say.
- A package, when a repository whose key the package manager checks offers the installed version.
  A version no repository offers (one installed from a file, or one its repository has since
  replaced) was checked against nothing AppKata can tell. Nor was a package of a repository that
  apt is told to trust without a key (its `trusted` option, however the entry spells it), of one
  apt took unsigned, or of one apt doesn't itself say it checked: AppKata asks apt
  (`apt-get indextargets`), and what apt doesn't say counts as not checked. The `trusted` option
  marks the one entry that sets it, a line of a `.list` file or a stanza of a `.sources` file, and
  no other repository of that file. A repository apt did check against its key stays Verified
  where `allow-insecure`, the entry's or apt's own setting, would have let it come unsigned.

Every other copy shows **Unverified**, with where it is from in the tooltip, and its channel is
named **Package** where no repository's name is known (R16.6.1). AppKata asks flatpak and the
package manager each time it installs, adopts (R16.4.2) or updates the copy, and again when a sync
finds the copy changed outside AppKata (R16.5.4), of the remote a Flatpak then comes from; the chip
is their answer, kept in the install record (R4.1). A copy that hasn't changed keeps its chip.

R16.4. **Tracking.**

R16.4.1. **Still installed?** Each sync checks every channel install (`flatpak list`, `dpkg-query`,
`rpm -q`). One removed outside AppKata leaves the Apps perspective, and the Audit records "Removed outside
AppKata" (R13; actor **System**). A check that couldn't be made removes nothing: when flatpak or the
package manager isn't there to ask, its command fails, or the package is in the middle of a change,
the install stays as it is until a sync that can ask. A Flatpak is checked in the installation
AppKata installed or adopted it in (R16.4.2): where the same Flatpak is installed both for the user
and for all users, what happens to the other copy (an update, a removal, a newer build waiting)
changes nothing of the one AppKata tracks.

R16.4.2. **Adopting.** A foreign install (R4.5) that a channel link (R16.1.3) matches exactly (the
Flatpak app ID, or the package name) is adoptable: the disabled **Installed outside AppKata**
button (R4.5.3) becomes **Adopt**, with the tooltip "Track this copy, without
reinstalling". Adopting records it as if AppKata had installed it, adds it to the Apps perspective, and
is recorded in the Audit. A Flatpak installed for all users (`--system`) can be adopted too; changing
it then needs the administrator password, which flatpak asks for itself. Matches by name only stay
foreign.

R16.4.3. **Uninstalling** (R4.7):

- **Flatpak:** `flatpak uninstall --user --noninteractive <app ID>`, with `--system` in place of
  `--user` for one installed for all users (R16.4.2). Told not to ask, flatpak doesn't ask for the
  administrator password either: for a user who may not remove such a copy without it, the command
  fails at once. When it fails for a copy installed for all users, AppKata asks flatpak's system
  helper to uninstall it (`Uninstall` of `org.freedesktop.Flatpak.SystemHelper`, on the system
  bus), which may ask: the desktop shows its password prompt, and dismissing it leaves the app
  installed. The helper is then asked, without another prompt, for what `flatpak uninstall`
  removes with an app: its translations and debug files (`<app ID>.Locale`, `<app ID>.Debug`) and
  the extensions its metadata marks `autodelete`. One of those that can't be removed stays, and
  the app is uninstalled all the same. The app's data in `~/.var/app/<app ID>` is kept, like other
  user data.
- **Package:** a dry run first. When it would remove anything but the package itself, the
  confirmation lists what else goes and the user must confirm; the refusals of R16.3.5 apply. This
  applies to `.deb` and `.rpm` files installed from releases (R4.3.3) too. Packages left unneeded are
  not removed (no autoremove); that is the system's business. A package that was installed as a
  dependency of something else, or that other installed packages need, can't be uninstalled from
  AppKata: the button is disabled with "Other software on this computer needs it".

R16.5. **Updates.**

R16.5.1. **Who updates it.** Each channel install is in one of three states, shown as a chip on its
Apps row and in the App Detail panel:

| State | When | AppKata |
|---|---|---|
| **Updated by the system** | The system updates it automatically (R16.5.2) | Shows new versions ("1.20.0 is out") but has no Update button; **Update all** skips it, as for an app that updates itself (R4.10) |
| **Not updated automatically**, in the warning color | Nothing updates it automatically | Offers its updates like any other app |
| **AppKata updates it** | The user chose so in Install options (R16.5.3) | Offers its updates like any other app |

R16.5.2. **Detecting automatic updates.** AppKata reads the settings of the updaters it knows:

| Updater | Updates | Checked |
|---|---|---|
| unattended-upgrades (Debian, Ubuntu, Mint) | Packages from its allowed origins: by default **security updates only** | `APT::Periodic::Unattended-Upgrade` from `apt-config dump`, the `apt-daily-upgrade.timer`, and whether the package's repository is among `Unattended-Upgrade::Allowed-Origins` / `Origins-Pattern` |
| dnf-automatic (Fedora, RHEL family) | Packages | Its timer is enabled and `apply_updates = yes` (and `upgrade_type`) in its configuration |
| GNOME Software | Flatpaks automatically; packages only download and wait for **Restart & Update** | `org.gnome.software` `download-updates` |
| KDE Discover | Flatpaks and packages, when unattended updates are on | Its unattended-updates setting |
| Mint's Update Manager | Packages and Flatpaks, when its automation is on | Its automation timers and settings |

An updater AppKata doesn't know (a cron job, Ansible) isn't detected; R16.5.4 catches its updates
afterward. Only security updates being automatic counts as **Not updated automatically**,
since app releases don't arrive that way.

R16.5.3. **Choosing.** By default AppKata goes with what it detects, to stay out of the system's
way. **Install options…** (R4.9.5) has **Updates**: **Let the system update it** or **AppKata
updates it**. Choosing AppKata while the system also updates it says so ("GNOME Software
keeps updating it too; that can't be turned off"): like an app's own updater (R4.10.3),
AppKata can step back but can't stop another updater.

R16.5.4. **Updates made elsewhere.** When a sync finds a channel install at a version AppKata didn't
install, it records it in the Audit (actor **System**) and, where the history says who, the App
Detail panel shows "Updated by GNOME Software on 3 Oct". The history comes from
`/var/log/apt/history.log` and `/var/log/unattended-upgrades/`, `dnf history`, and
`flatpak history`. A change made by an automatic updater to an app marked **Not updated automatically**
moves it to **Updated by the system**; a change made by a person (`apt`, `dnf` or `flatpak` run by
hand) doesn't.

R16.5.5. **Finding and installing updates.**

| Channel | New versions | Update |
|---|---|---|
| Flatpak | `flatpak remote-ls --updates --user`, and with `--system` in place of `--user` for the Flatpaks installed for all users (R16.4.2) | `flatpak update --user --noninteractive <app ID>`, with `--system` in place of `--user` for one installed for all users |
| apt | The repositories' lists as they are (`apt list --upgradable`); refreshed when AppKata updates something, through the backend | `apt-get install --only-upgrade <package>`, after a dry run (R16.3.5) |
| dnf | `dnf check-update <package>`, which needs no administrator rights | `dnf upgrade <package>`, after a dry run |

R16.5.6. **Pinning** (R9.5). A Flatpak is pinned with `flatpak mask --user <app ID>` (`--system` in
place of `--user` for one installed for all users, R16.4.2), which also stops GNOME Software and
Discover from updating it; unpinning removes the mask. Packages can't be pinned from AppKata (it
would take `apt-mark hold` or `dnf versionlock`, which change the whole system): **Pin** is disabled
with that explanation. A package already held that way shows **Held by the system** and gets no
Update button.

R16.5.7. **Versions and minimum age.** For a Flatpak, the Versions list (R5.7.5.1) comes from
`flatpak remote-info --log`, an older version installs with `flatpak update --commit=<commit>` and
pins it, and minimum age (R9.5.2) uses the commit's date. The date is the pending build's own, on
the branch the installed copy is on (`flatpak remote-info <remote> <app ID>//<branch>`), whichever
branch is the remote's default; where flatpak gives no date, the build is held for the minimum age
from the sync that first found it pending. For a package, the list shows only what
the repositories offer, older versions can't be installed, and minimum age doesn't apply: the
distribution already decides when a version is ready.

R16.6. **Publisher and permissions.**

R16.6.1. The App Detail panel shows each channel the app has, with who publishes it:

- **Flathub · verified**: published by the project itself.
- **Flathub · community**: packaged by someone else.
- The remote's name alone (R16.1.2), for a Flatpak on a remote other than Flathub: who publishes
  there isn't known.
- **Ubuntu (universe)**, **Fedora**, or the repository's name (R16.1.2); **Package** for a package
  no repository's key checked (R16.3.6), whose repository AppKata can't name.
- The link check (R16.1.4).

These describe the channel, not the app: they never change the app's Trust or Rating (R10.6).

R16.6.2. A Flatpak whose program is downloaded from elsewhere at install time (an extra-data
Flatpak, which wraps someone else's binary) has a chip "Downloads its program from <host>".

R16.6.3. **Flatpak permissions** come from the app's metadata (`flatpak remote-info --show-metadata`,
its `finish-args`) and are shown in plain words: Network, Home folder, Whole file system, Devices,
Display (X11), and named session services. An update that asks for more than the installed version
shows "Asks for more: Home folder" on its row in the warning color; **Update all** skips it, and
updating it asks first. A reviewer's Trust was given for what the app could do before.

R16.7. **Versions across channels.**

R16.7.1. A channel's version is mapped to the project's version, to choose the review (10.3.5) and to
compare with the releases:

- **Flatpak:** the version of the newest `<release>` in the installed commit's metainfo, as
  `flatpak info` shows it.
- **Debian package:** without the epoch (`1:`), the Debian revision (from the last `-`), and
  repack suffixes (`+dfsg…`, `+ds…`, `~…`).
- **rpm:** its `%{VERSION}`.

R16.7.2. The App Detail panel shows both when they differ: "Ubuntu 1.14.0-1 · project 1.18.2 (4
releases behind)", counting the project's releases newer than the mapped version.

R16.8. **The package backend.** apt and dnf are driven in two ways; reading never needs
administrator rights.

R16.8.1. **PackageKit**, when its service is running (as it is on desktop installs of Ubuntu,
Debian, Fedora, Mint and the RHEL family). AppKata talks to it over the system D-Bus with a small
D-Bus client of its own, in pure Python, so no new dependency. (PySide6's QtDBus can't send the
unsigned 64-bit flags PackageKit's methods take.) PackageKit is what GNOME Software and Discover use, so:

- Installs queue behind theirs rather than fighting over the package manager's lock.
- polkit asks for the administrator password and keeps it for a few minutes, so **Update all**
  asks once.
- Progress, cancelling and dry runs (the *simulate* flag) come from PackageKit.

R16.8.2. **The command line**, when PackageKit isn't running (servers, minimal installs), through
`pkexec` (R1.3):

- **apt:** `apt-get` with `DEBIAN_FRONTEND=noninteractive`,
  `-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold` (keep the user's
  configuration files), and `-o APT::Status-Fd` for progress; dry runs with `apt-get -s`, which
  needs no administrator rights.
- **dnf:** `dnf -y`; dry runs with `--assumeno`.
- `pkexec` asks for the password once per action.

R16.8.3. **Busy package manager.** When another program holds the package manager's lock
(unattended-upgrades, a store), the install waits as "Waiting for unattended-upgrades" (the lock
holder's name) for up to 10 minutes, then fails with that reason. **Cancel** works while waiting.

R16.8.4. Reading uses the command line and files: `dpkg-query`, `rpm -q`, `apt list`,
`dnf check-update` and `dnf repoquery`, the AppStream catalog (R16.2.2), and `flatpak` (which never
needs administrator rights for `--user`).

R16.8.5. **A package file from a release** (`.deb`, `.rpm`; R4.3.3) is always installed through
the command line (R16.8.2), also where PackageKit is running: PackageKit takes a file by its
path, reads it as root later, and can't be held to the file AppKata checked. After the dry run
(R16.3.5) one command runs through `pkexec`. AppKata hands it the file already open, and it opens
nothing by the download's path: a link, a device or a FIFO put there is never read as root. It
copies the file, and no more than the length AppKata checked, to a new folder under `/var/cache`
that only root can change, compares the copy's SHA-256 with the download's (R4.4), hands the copy
to `apt-get install` or `dnf install`, and removes the folder. When the two differ, nothing is
installed.

R16.9. **The Audit** (R13) records channel installs, adoptions (R16.4.2), uninstalls, updates, the
**Updates** choice, and what changed outside AppKata (R16.4.1, R16.5.4), with the actor **System**.

R16.10. **Inside a sandbox.** There is no Flatpak of AppKata (R1.6). If AppKata is nonetheless run inside
a Flatpak sandbox (`/.flatpak-info` exists), it can't see the host's packages or Flatpaks, so
channels are off and their Explore items and channel cards are hidden.

R16.11. **Not supported:** openSUSE (zypper), installing Snaps (Snaps are still found as foreign
installs, R4.5), adding vendor repositories, browsing every package of the distribution, and reviews
of a distribution's own revision of a version (10.3.2 reviews the project's versions).
