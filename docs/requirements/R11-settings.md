# R11. Settings

R11.1. **Settings** (from ⋮) is a scrolling dialog. Each setting is a row: its name and a short
hint on the left, its control on the right. Every control (switches, fields, folder buttons,
selects, list buttons) ends on the same right edge. Changes apply immediately; the dialog has only a
**Close** button. The settings are kept in one file in the data folder (R1.8), read at each start.
Each setting has a kind and a range, which is what its control takes: on or off, one of its
choices, a whole number between two ends (the minimum age 0 to 365 days, Keep older versions 0 to
20), text, or a list of relay addresses. A stored value that isn't one its setting takes (a file
edited by hand) is the setting's default at that start, and the App log (R14) names the setting.
The groups, in order:

R11.1.1. **General**: the theme (Match system, Dark, Light; the same choice as in ⋮), **Start in
the tray at login** (R1.7.4; an autostart entry that runs `appkata --tray`; on Windows, R15.14), and **Open
appkata:// links** (R11.3).

R11.1.2. **Reviews**: the path to the user's `AppKata.md` (a text field and an icon-only folder button, tooltip "Browse…"), and the
default auto-commit and auto-push choices (R8.3; push requires commit).

R11.1.3. **Updates**:

- Check for updates: Off, Every hour, Every 6 hours, Every day.
- Notify me about updates.
- Include pre-releases, for apps without their own setting.
- Minimum age in days, for every app (R9.5.2). This is the only place it is set.

R11.1.4. **Portable apps** (R4.3.1): the install folder (with an icon-only folder button, tooltip "Browse…"), Add to the app menu,
Stable name for the current version, Command links, the command links folder, and **Keep older
versions** (per app; default 2). These are the defaults copied into each newly installed app
(R4.3.1.6).

The group's hint says when its settings apply: "New installs take these settings. An app already
installed stays in its folder and keeps the options it was installed with (its Install options
change them); the command links folder and Keep older versions apply to it at its next update."
(R4.3.1: an installed app keeps its folder; R4.3.1.3, R4.3.1.5.)

On Windows the group also has **Install apps for** (Just me, Everyone; R15.4), and two install
folders in place of one: **For me** (default `%LOCALAPPDATA%\Programs`) and **For everyone**
(default `C:\Programs`). The command links folder defaults to `%LOCALAPPDATA%\AppKata\bin`
(R15.6).

R11.1.4.1. **List settings** (tokens, relays) look the same: each item has a red, icon-only
trash button (tooltip "Remove") on the right; the add row ends with an icon-only "+" button
(tooltip "Add token", "Add relay"), enabled once the fields are valid. These buttons line up on
the right edge of the dialog.

R11.1.5. **Sandbox** (Linux; R17.15): system support with **Set up…** and **Repair…**, the warnings
for the session (R17.9), the default template for new apps by kind, following the reviewers'
suggestions, the review badge, the built-in templates and the sandbox home folders.

R11.1.6. **Accounts and tokens**: one row per host with a token, showing only its last four
characters and a trash button; then a host field, a hidden token field and a "+" button. The help
text explains that tokens raise rate limits (GitHub allows 60 requests an hour without one),
are only sent to their own host, and are never exported.

A token belongs to one address. The host is entered as a Source's address has it: its name, and
its port when the forge is on one (`git.example.org:3000`); a name alone means the default port.
The host field's placeholder is "host or host:port", and the help text says how a forge on its own
port is entered. A whole address pasted into the field is kept as its host, with the port it
writes out and no other: `http://git.lan/o/r` is kept as `git.lan`, as its Source's host is, and
`git.lan:80` and `http://git.lan:80/o/r` as `git.lan:80`; a port written `:443` is the same as none. A row,
and the Audit's line for a token, show its host in its own script, as a Source's address has it
(`übung.lan`), while the token is kept under the host in the form it is sent (`xn--bung-zra.lan`),
the one every rule compares (R9.2.2).

Tokens are kept in the database (R1.8). On Linux the data folder and the log folder (R14.3) are
the user's own account's alone (mode 0700), and so is the database file (0600); one that is there
already and wider is narrowed when AppKata starts.

R11.1.7. **Nostr relays** (R1.5): the relay list, each with a trash button, and a field and "+"
button to add one (`wss://…`).

R11.1.8. **Data**: where AppKata keeps its files (R1.8), each with an icon-only folder button
(tooltip "Open folder"), and how much its log keeps:

- **Database**: the SQLite file.
- **App log**: the log folder (R14.3), and an icon-only external-link button (tooltip "Show")
  that opens the log (R14.5).
- **App log level** (R14.6): a select with **Info**, the default, and **Debug**. The choice
  applies at once and at each start. Its hint says what Debug costs: "Debug also keeps debug
  lines, Qt's among them, and fills the two files sooner."
- **Import and export** (R11.2): **Import…** (download icon) and **Export…** (floppy-disk icon).

R11.2. **Import and export.** Sources (with their settings), pins, Trusts (with
their Authorities and Scores) and settings are exported to a JSON file. Tokens are not exported,
and neither are the settings that are this computer's own: the review file path, the install
folders (for me and for everyone), the command links folder, the App log's level (R14.6), and
whether AppKata's own install and the sandbox's setup were declined here. An import takes none of
these from a file: each stays as it is on this computer. Every other setting is portable: an
export holds it, and an import takes it where its value is one the setting takes (R11.1). One
whose value isn't is a problem of the import, which names the setting, and it stays as it is; a
file's settings that aren't an object are a problem too, and none of them is read. A setting
taken that differs from this computer's is applied as a change in Settings is: the interval of
Check for updates, pre-releases, the minimum age and Start in the tray at login hold from the
import on. Importing adds what isn't already there and leaves existing Sources and
Trusts as they are. An imported Trust is accepted only if each of its files, its `AppKata.md`
and each key file, passes with its exported Authorities as it would at a sync (R10.7); when one
doesn't, the import's problem names the file and the commit. An imported Trust whose file names
one key twice among its Authorities, an OpenPGP fingerprint in capitals and in small letters
being one key, isn't added, and the file's other Trusts are. An imported Trust's address is held
to what a typed one is (R7.6.1), and its problem names each fault of it, each starting "Trust
address". Its file is looked for as Add trust looks for it (R7.6.2): an entry of the file names
none, and an export writes none. A Trust of the file that can't be
read, for whatever reason, is a problem of the import, which goes on with the file's other
Trusts. So is a Source or a pin that can't be read, and a list of the file's Sources, pins or
Trusts that isn't a list: the import goes on with what is left, and its message says how many
problems there were, which the App log (R14) names. Each problem is one line there, of 700
characters at most, and names its entry by its name or address, 200 characters of it at most, or
where that is no text as what it is (`a Source`, `a pin`, `a Trust`). A longer problem keeps its
start and its end, with `…` for its middle: the entry it names, and what is wrong with it. The
reason it quotes of a signature that couldn't be verified is 200 characters of that at most, kept
the same way, so a long one leaves the commit and what is wrong in place.
A Source's settings that aren't an object
are left out, and the Source is added without them. A Source's download filter that isn't
valid (R2.6.4) is left out, and the App log (R14) says which. One AppKata had no memory to read
is kept as written (R2.6.4), and the App log says that too. A plain text file of URLs (one per
line, `#` for comments) can also be imported as Sources. Import and export are recorded in the
Audit (R13).

R11.3. **Deep links.** `appkata://add/<url-encoded source URL>` opens the Sources perspective and
the Add Source dialog with the URL filled in. On Linux, **Open appkata:// links** registers
AppKata as the desktop's handler for `appkata:` links; on Windows, see R15.14.
