# R5. Main window

R5.1. The main window has four perspectives, chosen from a segmented switcher in the header
bar:

- **Apps**: the default when any app is installed. Shows the apps AppKata installed.
- **Catalog**: the default otherwise. Shows the apps available.
- **Sources**: manages Sources and Trusts.
- **Audit**: the record of key operations (R13).

R5.2. The design goal is a visually delightful, simple interface: generous spacing, soft cards,
clear typography. Dark is the main design target, and both themes use the design tokens in
`Theme.qml`.

R5.2.1. **Design point.** The window is designed for a 1920 × 1080 screen, a 1080p laptop's, with
AppKata maximized on it: whatever that leaves the window, which is 1920 × 1040 beside Windows'
taskbar or Linux Mint's panel at 100% scaling. The screenshots and the tour's layout check are made
at that size, and smaller windows aren't tested.

R5.2.2. **Text.** With the graphics card's backend, on any system, AppKata asks Qt to draw its text
natively (Qt's native text rendering, the system's own glyphs). Qt 6.12's default text rendering
(distance field) ends AppKata when a text is laid out again after it was drawn: its text, color or
width changed, or a text of more than 10,000 characters moved (a fault of Qt's). Native text holds
from Qt 6.12.1, the version AppKata carries; on 6.12.0 it had the same fault. That backend is every
system's default, Windows' included (R15.13). The tour, which draws with Qt's software backend, asks
for native text too: Qt lays a text out by the rendering asked, with its design metrics for every
rendering but native, so the tour's screenshots and layout check (R5.2.1) measure text laid out as
a user's window lays it.

Code in rendered Markdown (a README, release notes, a review, a review's preview) is drawn in the
window's own monospace font, `Theme.qml`'s, the one the window's other monospace text has (Consolas on
Windows, DejaVu Sans Mono elsewhere), with the system's default fixed font only where that one isn't
installed. Qt would give it the system's default fixed font, on Windows Courier New whatever the user
set.

Words AppKata didn't write (a Trust file's, a forge's or a service's, a key's, a folder's) are drawn as
text, every character of them: none is read as markup, whatever is in it, and nothing is fetched for
them. That holds for every place such words show: a row, a tile, a title, a pill, a tooltip, a
placeholder. Markdown (a README, release notes, a review) is drawn without images and without HTML:
an image, a comment, and a style or a script with what it holds are left out; an HTML element's tags
are left out and its words kept; anything else written between `<` and `>` is drawn as it is
written, and code is drawn character for character where AppKata's reading and Markdown's agree on
what is code (they differ inside a list item and a quote, where a tag may then show as its characters
or be left out of code). What is drawn is the same text however many
times it is reduced. The first 60,000 characters of one are read.

R5.2.3. **Nothing is fetched for what the window draws.** The window reads only AppKata's own files.
Nothing it is handed (a README's, a review's or a Trust file's words, an app's icon or hero image) makes
it ask a host for anything, or read a file outside AppKata's own folders, a file server's on Windows
among them (a path that names a server would offer it the account's credentials). Three things hold
that, whatever the words are:

- Every network request the window's drawing makes is refused, and named in the log.
- Markdown is drawn only where Qt's own reader, asked first, reads no image and no HTML in it after the
  reduction (R5.2.2), and as its plain words otherwise.
- An image the window shows that isn't part of the window itself is a file under AppKata's data folder
  or its program folder, and is left out otherwise.

What AppKata itself downloads is under its own rules (R3.1.1): an icon or a hero image is fetched by a
sync into the data folder, and drawn from there.

R5.3. **Header bar.** The window draws its own header bar instead of a system title bar. Dragging
it moves the window, and double-clicking maximizes or restores. It holds:

- The app icon and name.
- The perspective switcher. The Apps segment shows a count badge when updates are available.
- A sync indicator (R9.2).
- The app menu (⋮).
- On Windows, **Minimize** and **Maximize** (**Restore** when maximized) before the close button
  (R15.13).
- A close button, which closes the window to the tray (R1.7.1).

R5.4. **App menu (⋮).** In this order:

1. **Sync** (R9.2), with the time of the last sync as subtext.
2. **Settings…** (R11).
3. The theme: Match system, Dark, Light.
4. **Show app log** (R14.5).
5. **About AppKata**.
   - **Install AppKata…**, after About, only for an AppImage running from outside the install
     folder that wasn't installed (R2.11.3.1).
6. **Close window**.
7. **Quit AppKata**, with its shortcut: Alt+Q, which works anywhere in the window.

R5.4.1. **About AppKata** opens a dialog with the app icon, name and version, a one-line
description, the license (GPL-3.0-or-later), the project link (R2.11.1), the platforms it runs on, what it's built with,
and **Check for updates** (which starts a sync, R9.2) and
**Close** buttons.

R5.5. Errors and confirmations of finished actions are shown in a short-lived message at the
bottom of the window. It goes by itself after a few seconds, and waits while the pointer is over
it: its time starts again when the pointer leaves. Every message has an x at its right side that
closes it. A click on its text closes nothing, so the text can be selected with the mouse and
copied: only a click on the x closes a message, or one on the count of a kept message, a link that
shows the App log and then closes the message (R5.5.1). A text wider than the window less 80
wraps, and the message grows taller with it, the x at its upper right, beside the first line. A
message whose text was clicked has the keyboard, so that what is selected can be copied with it,
and gives it back when it goes, however it goes, to what had it before the click.

R5.5.1. **A window nobody sees.** No message is shown in a window that isn't on screen: one
closed to the tray (R1.7.1), minimized, made and not opened yet after a start in the tray, or
closed by a Quit that waits (R1.7.3). One rule holds for every message, of either kind, an error or a confirmation of a
finished action: it is kept by the running AppKata until the window next opens, and that opening
says what was kept in the one message that stays until it is closed (R2.11.5). Messages are never
joined: the window says one, the first error kept, else the first confirmation, and every other
one only adds a count after it, "(+N more)", a link that shows the App log (R14.5) and closes the
message, as its x does. What was kept of AppKata's own setup
and of what a Quit stopped come before the others in that order. A message kept while that one is
still on screen, closed by nobody, doesn't take its place when the window next opens: the text
stays and N counts up. The App log has each message the window didn't say, as not said. The window
a second start brings back while a Quit waits says what was kept only once that Quit is cancelled.
The same message is kept once, as an error if it came as one. None is dropped on purpose, and none
is kept past the running AppKata: only the setup's are in its record.

R5.5.2. **What a message says.** Every message AppKata shows (a toast, an error, a refusal, a
status line, a dialog's text that says what happened or why not) follows the rules of "Messages
an app shows" in the shared [`agents/CLAUDE.md`](../../agents/CLAUDE.md), which are not repeated
here: the form a message takes, on a value's field or of an action; every error found and shown;
a stable code for each problem, from which its words are made; words that are text, never
markup; and the app never named as the speaker. Only the faults of a Trust's address (R7.6.1)
and of a link (R1.3), the warnings of the install dialog's Install for row and the note under it (R15.7.2), what is said of a run-time still older after its install (R15.18.3), the titles of the cards of the install dialog's Sandbox settings dialog and the labels of what a card changes, the chips that say a media player's name, the settings a line names, and the install dialog's line of a pick whose values couldn't be shown (R4.9.2), the App log's line for its level (R14.6.3), why a Source didn't take its
project's new URL (R2.10) or its review didn't follow it there (R2.10.1), why Add trust added none (R7.6.2), that an app has an install or
an uninstall running, and what a move to the other of Just me and Everyone left (R15.4.1), are made from codes; every other message is a gap,
[G#1071](https://github.com/MojoKata/AppKata/issues/1071). What those rules leave to the app is
this:

AppKata's text uses contractions ("can't", "isn't", "doesn't").

Its name stays where those rules have it stay, which here is on a button or a title that acts on
AppKata itself (**Restart AppKata**, **Keep AppKata open**, "AppKata is quitting"), where it
names the product and not the speaker (its row among the apps, "AppKata 1.2 installed.",
`AppKata.md`, an AppKata export, `AppKata.log`), and in the App log (R14) and the Audit (R13).
One exception is AppKata's own. The rule stops at the window: a launcher's text on a terminal
(R17.4) and the command line's keep naming AppKata, since their reader isn't in it and has to be
told whose text it is. An installed app's own name before a message ("<App>: Cancelled by app
quit") is not the name this rule means.

R5.6. **App Detail panel.** Clicking an app in Apps or Catalog opens a closable App Detail
panel docked to the right. It is the same panel in both perspectives (R5.7).

R5.7. **Contents of the App Detail panel.** From top to bottom:

R5.7.1. A header row with the "APP DETAILS" label, the pencil button (R8.6), a ⋯ menu and the
close button. For installed apps, the ⋯ menu has **Pin** / **Unpin** (R9.5)
and **Open project page**.

R5.7.2. The hero image (R3.3), with the icon overlapping its lower-left corner.

R5.7.3. The name, the project host and path, and a **From** row listing the app's origins
(R2.9). The row shows a "Source" pill if the app is a Source, and one pill per Trust with that
Trust's avatar and name. Each pill links to its Source row or Trust (R2.9.5).

Then the chips that apply:

- Verification (R4.4).
- **Installed outside AppKata** (R4.5).
- Pinned.
- Track only.
- For a channel install (R16): the channel and its publisher ("Flathub · verified"), and who
  updates it (**Updated by the system**, **Not updated automatically**, R16.5.1).

R5.7.4. Action buttons, each an icon plus a word:

- Not installed: **Install**; **Adopt** for an adoptable foreign install (R16.4.2).
- Installed by AppKata: **Update** (only when an update is available, R9.4), **Uninstall**,
  and **Open**.
- While it installs: the phase in the Install or Update button, and **Cancel** (R4.8).

**Open** on a system package (R16.3) starts the app-menu entry the package installed, as the
desktop does (`gio launch`, else `gtk-launch`): the one named after the package when it has several,
never one the menu doesn't show (hidden, meant for other desktops by `OnlyShowIn` or `NotShowIn`, or
for a program that isn't installed, by `TryExec` or its `Exec`); when it installed none, the entry of a program it installed
(Ubuntu's `neovim` installs `nvim`, whose entry is `neovim-runtime`'s). A package's program is often
named otherwise (`libreoffice-writer` installs `lowriter`). A package with no such entry isn't
opened: AppKata says "<App> has no app-menu entry to open it with".

There is no "Add to sources" action for an app that comes from a Trust (R2.9.2).

R5.7.5. Version information:

- The installed version.
- The latest version and its date.
- Whether the update is held back (R9.4).

R5.7.5.1. **Versions**: a list of the app's releases, newest first. Prereleases are left out
unless prereleases are on (R11.1.2) or one is installed.

- It shows the newest available version, the installed version, and up to 5 versions older
  than the lower of the two.
- The installed version has a "▶" marker on its left, the row is tinted in the success
  color, and it says "Installed".
- The newest available version has a "★" after it.
- Every other row has small icon-only buttons on the right, labeled by tooltips: **Install**
  (download icon; **Update**, in the accent color, for the newest when an older one is
  installed). Installing a version older than the newest **pins** the app at that version
  (9.5), so the next sync doesn't upgrade it again; a note under the list says so.
- A version kept in the app's folder (R4.3.1.5) has a **Kept** chip; its install button's tooltip
  says it reinstalls without downloading, and a red trash button (tooltip "Remove this version")
  deletes it.
- When there are more versions, a link-style "Show next 5 older" item extends the list by 5.
- A version's files that the last sync didn't read are fetched when it's installed.

R5.7.6. **Reviews**: the combined Trust and Rating (R10.6), then one row for each Trust that
lists the app. Each row shows:

- The Trust's avatar stack and name. The name links to the Trust (R2.9.5).
- The Trust value (R10.1.4), Rating and tags it gives the app.
- A disclosure arrow that expands the review section (R10.3) as rendered Markdown. A review shows no
  image: one its text names is left out, as in a README, and nothing is fetched for a review's text
  (R5.2.2). The review dialog's preview (R8.4) draws the text the same way.

The first review with a section starts expanded. The user's own review, when there is one,
comes first and is labeled "Your review".

R5.7.7. **Release notes** for the latest version, collapsed after 6 lines.

R5.7.8. The **README** (R3.4).

R5.7.9. The panel scrolls (with a scroll bar) whenever its content is taller than the
window, so long lists of origins, versions and reviews stay reachable.

R5.8. **Confirmations.** Every removal asks first, in a short dialog with **Cancel** and a button
named for the action (red for removals). The ones that ask, with their screenshots:

| Action | Where | The dialog says |
|---|---|---|
| Uninstall (R4.7) | Apps row trash, App Detail | "<App> <version> will be removed. Your settings and documents in your home folder are kept." |
| Remove a kept version (4.3.1.5) | App Detail → Versions | "This kept version will be deleted…" |
| Remove source (R7.3) | Source ⋯ menu | Its own dialog: **Remove and uninstall** / **Remove only** |
| Remove trust (R7.5) | Trust Detail | Its reviews leave the Catalog; installed apps with no other origin are listed, with **Keep updating as my sources** |
| Remove an Authority | Trust Detail (red trash) | "Changes signed only by this key will no longer be accepted…" |
| Trust signer / Ignore (R10.8) | Trust Detail, new signer | What accepting, or ignoring, their changes means |
| Remove a token, a relay | Settings (R11.1.6, R11.1.7) | What AppKata does without it |
| Quit while installing (R1.7.3) | ⋮, tray, Alt+Q | The installs that will stop |
