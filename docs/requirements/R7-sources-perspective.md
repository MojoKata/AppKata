# R7. Sources perspective

R7.1. **Sources list.** The main area of the Sources perspective is a vertical scrolling list
of Sources.

R7.1.1. Each row shows:

- The app's icon and name.
- The Source URL, in monospace.
- **Also in trusts**: when Trusts also list the app (R2.9.4), a pill with their avatars and
  "In 2 trusts". Hovering it lists the Trusts by name, each with **Open**. Clicking it opens the
  Trust when there is one, or keeps the list open when there are several (R2.9.5).
- The detected forge type.
- The latest version and its date, and the installed version if any.
- State chips: Installed, **Installed outside AppKata**, **Built in** (R2.11.1), Pinned, Track only.
- An error, if any (R2.10).
- A ⋯ menu.

R7.1.2. Apps that only Trusts list (R10.5) are not rows here, including installed ones
(R2.9.2).

R7.1.3. The row's ⋯ menu has:

- **Pin** or **Unpin**.
- **Source settings…** (R2.6).
- **Open project page**.
- **Remove source**.

R7.1.4. The title row holds, from left to right after the title: a **Filter** box, an
**Explore** button (R7.7) and the **+ Add source** button.

R7.2. **Adding a Source.** The **+ Add source** button opens a dialog:

1. Enter a URL (R2.2).
2. AppKata detects the forge type (R2.4) and shows a preview: icon, name, latest version and
   the asset it would choose.
3. The user can open **Source settings** to adjust them.
4. **Add** saves the Source. **Add and install** saves the Source and then installs the app as
   **Install** does (R4.9); it is offered when the preview found a download for this computer.

If the app is foreign-installed (R4.5), the preview says so. If Trusts already list the app, the
preview says "Already listed by desk-collective / reviews". Adding it anyway is allowed and
makes it the user's own Source as well.

R7.3. **Removing a Source.**

R7.3.1. If AppKata installed the app, the confirmation offers **Remove and uninstall** and
**Remove only**.

R7.3.2. **Remove only** warns that the app will stay installed but will get no more updates.
This warning appears only when no enabled Trust lists the app. If one does, the dialog instead
says "Also listed by N trusts, so it stays in the Catalog." AppKata never updates an app that
isn't installed.

R7.4. **Pinning** (R9.5.1) is set from a Source's ⋯ menu (R7.1.3), and for any installed app from
the App Detail panel (R5.7.1). Minimum age is set only in Settings (R9.5.2, R11.1.3).

R7.5. **Removing a Trust.** If an installed app has no other origin, the confirmation warns
that the app will get no more updates. It lists them and offers **Keep updating as my sources**, which
adds them as Sources and then removes the Trust. This is the only case where AppKata turns a Trust's app into a Source,
and only when the user asks.

R7.6. **Trust panel.** A collapsible panel on the right side of the Sources perspective lists
the Trusts (R10). When it is collapsed, it becomes a narrow rail with a shield icon and a
warning dot if any Trust needs attention.

R7.6.1. A Trust (R2.1) is added by its git repository URL, which may be the repository root, or
point to a specific `AppKata.md` file. The URL is an `https` or `ssh` URL, or the short SSH form with its
user (`user@host:path`, as in `git@host:path`; any user, and a host that is an IPv6 address in
brackets, `git@[::1]:path`), and nothing else: a `git://` or `http://` URL, a `file://` URL, the
path of a folder or file on this computer and a network share are refused, and so is a `nostr://`
URL until its signatures are checked (R10.7). The `https://` or `ssh://` is written in small
letters: git reads nothing else as that scheme, and takes `SSH://` or `HTTPS://` for the name
of a program it doesn't have. The short form
without a user (`host:path`) is refused too, since what stands before its colon may be a host, an
alias of the user's SSH configuration or, on Windows, a drive: the message says to add the user
or to write an `ssh://` URL. An SSH address is fetched from the host it starts with, as the
user and at the port it names there: git takes the first `@[` anywhere in an address for the
start of a host in brackets, and reads the percent-encoded characters of an `ssh://` URL as the
characters themselves, so an address is refused when its user or host is spelled with anything
but letters, digits, `.`, `-` and `_` (a host that is an IPv6 address in brackets apart), when
its port isn't a number up to 65535, when what follows the host has `@[`, in an `ssh://` URL
written as `%40%5B` too, and when an `ssh://` URL has a percent-encoded control character. The
short form's path doesn't start with `-` and holds no `://`: git starts no ssh for such a path.
A user's letters, with the marks they are written with, and digits are those of any script; a
number that is no digit (`²`, `¼`, `⒈`) is neither.
An `https` address is read the same way: `https://`, a user if it has one, the host and a port
if it has one, each spelled as an SSH address's, and then nothing or `/` and the path. It has no
password, and nothing else before the first `/`: git takes what stands before a later `@` there
for a user and a password, and reads a percent-encoded character in the host as the character
itself, so such an address is fetched from another host than the one it starts with. Every
`https` host that is a name is at most 253 characters, a final dot apart, in parts of 1 to 63
between its dots, as no name is longer or has an empty part: as it is
written, and for one of another script in its IDNA form too. (An SSH address's host is as it is
written, of any length: it may be an alias of the user's SSH configuration.) A host
may be written in another script, in an `https` address alone: with letters, the marks they are
written with, and digits, of any script, where it is one name in every reading of IDNA, and the
address is fetched from that name's IDNA form (`https://münchen.example/reviews` from
`xn--mnchen-3ya.example`). A host is no such name when it has `ß`, `ς`, a zero-width joiner or a
zero-width non-joiner, which IDNA 2003 and IDNA 2008 read apart; when it has a character IDNA
2003 doesn't know, one that Unicode has mapped to another character since IDNA 2003 (five CJK
compatibility ideographs), or one that is written and not seen; when its IDNA form changes with its
case; or when one of its parts, between two dots, starts with a mark, or has `-` at an end or
`--` in its third and fourth places as IDNA maps it, for which IDNA 2008 has no name. A part
that is the IDNA form of
a name taken here (`xn--mnchen-3ya`) is taken beside one of another script, and no other part
that starts `xn--`: such a part is read back, and the host is held to all it is held to with
that name written out. A host of an `https` address written wholly in ASCII is taken as it is
written, within a name's limits, a part of it that starts `xn--` too: no part of it is read back
(`xn--abc.example`). An SSH address's host is written
in ASCII: git gives ssh the host as it is written, and ssh looks that text up as it is, so a host
of another script is written there in its IDNA form. An address is refused before git is run and
before anything on this computer or the network is asked about it, whether it was typed, came from an imported file
(R11.2), or is the address a Trust already has; the Add trust dialog then says which addresses a
Trust can have, and for an address in the form of an SSH one, what an SSH address is held to;
for one that starts `https://`, what an https address is held to, or, when its host is over one
of a name's limits, what works for that limit and nothing else, as "Trust address unsupported:
host name must be less than 254 characters": the host name less than 254 characters or each
part of it less than 64, as it is written or "in its IDNA form", or each part with at least one
character. A signature's reason says what works and quotes nothing of the signature, neither its
key type, its signature type, its hash nor its namespace ("hash must be sha256 or sha512", "key
type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256", "signature type must be rsa-sha2-256 or
rsa-sha2-512 for an ssh-rsa key", "RSA key must be 2048 to 16384 bits", "the RSA key's exponent
must be odd, 3 or more, and 32 bits at most", "namespace must be git", "SSH signature version must
be 1"), in Add trust's message and in a Trust's problem (R10.8). The SSH message and the https one
say that the scheme is written in small letters, and an address whose scheme isn't is told the
one for its form; a limit's message is given only to an address whose scheme is, and says nothing
of it. An `https` host is told a
limit only where it is refused for that limit: a part's 63 as it is written is counted between
IDNA's other dots (`。`, `．`, `｡`) too, as the host's IDNA form is made. The path of an `https` address is the names of folders and
files between `/` and nothing else: an address is refused, before git is run, when its path has a
`?` or a `#`, a part that is `.` or `..`, or a control character, the last two written with `%`
too: "Trust address unsupported: the path of an https address must be the names of folders and files between "/" alone (remove "?" or "#" and what follows it, a "." or ".." part, and a control character written as %00 to %1F or %7F)". A part ends at a `/` or a `\`, written out or
with `%` (`%2F`, `%5C`): `docs/..%2FAppKata.md` is refused as `docs/../AppKata.md` is. A web address of a
file on a forge is read as a browser shows it: the
percent-encoded characters in its branch and its path (`%20` for a space, `%C3%A9` for é) stand
for the characters themselves. Any other `https` address of a file (one that ends in `.md`)
names its repository by a part of its path that is a name followed by `.git` (`name.git`), in
any case: the repository ends at the first such part, and what follows is the file's path in it
(`https://example.org/jo/reviews.git/docs/AppKata.md` is `docs/AppKata.md` in
`https://example.org/jo/reviews.git`). Such a part is read before a forge's words (`blob`, `raw`,
`src/branch`) that stand further on in the path, which are then a folder's name in the file's
path (`https://example.org/jo/reviews.git/assets/raw/photos/AppKata.md` is
`assets/raw/photos/AppKata.md` in `https://example.org/jo/reviews.git`); straight after the part,
the words are the forge's own. Without such a part nothing says where the repository
ends, and the address is refused: "Trust address unsupported: the address of a file must name
its repository with ".git" at its end (https://host/path/name.git/file.md)". When the URL points to a file, that file must exist in the
repository, its name matched without regard to case: AppKata never takes another `AppKata.md` in
its place.

R7.6.2. **Adding a Trust.** The **+ Add trust** button opens a dialog:

1. Enter a URL.
2. For a root URL, AppKata looks for `AppKata.md` in the root, then in `docs/`. The file must
   exist. For a URL that points to a file (R7.6.1) it is that file and no other: when the
   repository has no such file, the dialog says so.
3. AppKata checks that each of the Trust's files, its `AppKata.md` and each key file, is covered
   by a signature (R10.7.1).
4. It shows each signing key: its type, its fingerprint, and the identity it maps to.
5. The user picks the Trust's **Score** (R7.6.8; default 3 stars).
6. The user confirms. The Trust and one **Authority** record per signing key are created.

R7.6.3. **Trust rows** form a vertical scrolling list. Each row shows:

- The Trust's name: the repo owner and name, or the file's title.
- Its Score (R7.6.8) as 1–5 stars in the accent color.
- The number of apps it lists.
- When it was last synced.
- Partly overlapping avatars of its enabled Authorities. After four, a "+N" chip is shown
  instead of more avatars.
- A warning indicator when the Trust needs attention: it has halted (R10.8), a new signer waits
  to be confirmed, or its file has parse warnings (R10.2).

R7.6.4. Hovering an avatar shows a popup with details of the signer:

- Name and avatar.
- Email, or NIP-05 for Nostr keys.
- Key type (GPG, SSH or Nostr) and fingerprint. A Trust has one Authority for a fingerprint, an
  OpenPGP one being the same in capitals and in small letters.
- When the key was first seen, and its **Last signed**: the last commit it signed that was
  applied (R10.8), never one that verified and was not applied.
- Whether it is enabled.

The popup closes by itself about 3 seconds after the pointer leaves.

R7.6.5. **Trust Detail panel.** Clicking a Trust row opens a Trust Detail panel at the bottom
of the Trust panel. Its **X** button closes it. It shows:

- The URL and file path.
- Its **Score** (R7.6.8), with a 1–5 star picker. The user's own file shows a fixed 5 stars.
- The last verified commit.
- The number of apps listed.
- Parse warnings (R10.2).
- A scrolling list of Authorities, each with an avatar, name, key fingerprint, an enable
  switch and a remove button.
- A **Remove trust** button.

R7.6.6. A **new signer** (R10.8) appears in the Authority list as a pending Authority, marked
"New signer · not trusted", with **Trust signer** and **Ignore** buttons.

R7.6.7. **Order.** Wherever Trusts are listed (the Trust panel, the "In N trusts" popup on a
Source row, an app's reviews in the App Detail panel), they are sorted by Score,
highest first, then by name. The user's own file comes first.

R7.6.8. **Score.** Each Trust has a Score from 1 to 5 stars (no 0): how much its reviews count in
the combined score (R10.6.2). A new Trust starts at 3. The user's own `AppKata.md` is fixed at 5.
Changing a Score is recorded in the Audit (R13.3).

R7.7. **Explore.** The **Explore** button opens a dialog for finding projects to add as Sources.

R7.7.1. The first field is a segmented picker like the perspective switcher: **GitHub**,
**GitLab** (gitlab.com), **Codeberg**, **ngit**, and on Linux **Flathub** and the distribution
(R16.2.3). Changing it repeats the search there.

R7.7.2. A search box with a **Search** button. Searches use each service's public search:

| Service | Search |
|---|---|
| GitHub | `api.github.com/search/repositories`; when rate-limited, github.com's own search results (JSON) |
| GitLab | `gitlab.com/api/v4/projects?search=`, ordered by stars |
| Codeberg | `codeberg.org/api/v1/repos/search`, ordered by stars |
| ngit | Repository announcements (NIP-34, kind 30617) from the Nostr relays (R11.1.4), matched on name, description and identifier |

R7.7.3. Each match is a minimal summary: owner and name, description (one line), stars,
language, last activity, and **Archived** or **In your trusts** chips when they apply. Each has
two small icon-only buttons, labeled by tooltips so they don't outweigh the matches:

- **Project page** (open icon): opens it in the browser (tooltip "Open on gitworkshop.dev" for
  ngit).
- **Add source** (plus icon, in the accent color): opens Add source (R7.2) with its URL. When
  the project is already a Source it shows a check, is disabled, and its tooltip says
  "Already a source". For ngit it is disabled until ngit Sources exist (R2.4.3), and its tooltip
  says so.

R7.7.4. Errors (no network, rate limits, unreachable relays) are shown in the results area.
