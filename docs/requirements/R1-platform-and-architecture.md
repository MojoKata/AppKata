# R1. Platform and architecture

R1.1. AppKata runs on what its tests cover (`docs/testing.md`):

- Linux x86_64:
  - Linux Mint 22.3.
  - LMDE 7, Mint's Debian edition.
  - Ubuntu 24.04 LTS.
  - Ubuntu 26.04 LTS.
  - Ubuntu 22.04 LTS, without the sandbox: the AppImage is built there, for its glibc (2.35), and
    starts there, but sandboxing (R17) isn't tested on it.

  A later Mint or LMDE release joins once the tests move to it. Package channels (R16) use apt and
  Flatpak. Fedora, RHEL, the other RPM-based distributions and openSUSE aren't supported.
- Windows 10 22H2, the last release, with every update up to its end of support, x64. Windows 11
  isn't supported. Earlier Windows 10 releases aren't supported, nor is Windows on arm64.

R1.2. Everything is written in Python, and AppKata runs on the Python its release carries: the
AppImage and the Windows installer each carry one, of one version for
both, with one PySide6, both set in `packaging/versions.env`. Running from source is for development
only, never a way to install AppKata, and uses that same version (`scripts/python-standalone.sh`
fetches it); the tests run AppKata's code on it too. The one exception is what a sandboxed app's launcher
runs on the computer's own `python3`, the file-argument helper and the `xdg-open` shim (R17.6.2,
R17.6.3): they work on the `python3` and `gi` of every platform whose sandbox R1.1 supports, the oldest
being Mint 22.3's and Ubuntu 24.04's 3.12.
The GUI uses PySide6 (Qt 6 with QML) and the `Basic` Qt Quick Controls style; its look is R5.2.

R1.3. AppKata is one desktop-user process with no privileged service. When an install,
update or uninstall needs administrator rights, AppKata asks for them for that action only:

- `pkexec` on Linux.
- UAC on Windows (R15.2).

A program AppKata starts that isn't AppKata (an installed app by **Open**, a setup or an
uninstaller, the editor a log opens in, the file manager a folder opens in, the program a link
opens in) is given the user's environment, as the app menu or the Start menu gives it: what
AppKata's packaging and its own start set for AppKata alone isn't passed
on (the AppImage's Python settings and its runtime's `APPIMAGE`, `APPDIR`, `ARGV0` and `OWD`; the
Windows build's Qt and PyInstaller names, and its own folder in `PATH` and as the first place
Windows looks for a program's libraries; `--data-dir`'s folder), and a name the user had set is as
the user set it. A command AppKata runs to its end and reads (git, gpg, flatpak, the package
manager, PowerShell) is such a program too, and is given the user's environment with the
command's own settings over it. A git AppKata runs is given none of the names by which an
environment tells git which repository it is in (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`
and their like): it reads the repository AppKata names. Configuration the environment gives git
(`GIT_CONFIG_COUNT` and its keys and values) is the user's, and is passed on. No git AppKata runs
asks anything on a terminal, where the user of a window sees no question: git's question there
is off in every run (`GIT_TERMINAL_PROMPT=0`), and every git is started with no terminal (a
session of its own; on Windows no program AppKata starts has a console), so what ssh asks there
by itself (a key's passphrase, a password, whether to trust a host it hasn't seen) finds none.
And a git reads only what AppKata gives it, never AppKata's own input, which is that terminal
where AppKata was started from a shell: the program that signs a commit with an ssh key would
read the key's passphrase there. Nor is gpg named a terminal (a git is given no `GPG_TTY`): the
passphrase of a key that signs a commit is asked by the passphrase program of the user's
gpg-agent, a window on a desktop, and a program that asks on a terminal (pinentry-curses,
pinentry-tty) has none to ask on, so the signing fails with gpg's own reason. A
git AppKata runs for work it starts itself (a Sync, a background check) asks its user nothing at
all: the password programs git and ssh start, and the sign-in window of Git Credential Manager,
the credential helper Git for Windows turns on, are off too (empty `GIT_ASKPASS` and
`SSH_ASKPASS`, `GCM_INTERACTIVE=never`), so ssh's question is asked of nobody and fails, and a
credential that is stored still works. Only in an action the user starts and waits for (Add
trust's **Check**, R7.6.2; a review's save and its push, R8.5) are those three as the user has
them, so only a window may ask there: Git Credential Manager's sign-in window, or the password
program the user has set, which ssh turns to where it has no terminal. There AppKata tells ssh
to use that program whatever the session (`SSH_ASKPASS_REQUIRE=force`): left to itself OpenSSH
starts it only where the session has a display it reads (`DISPLAY` is set; OpenSSH 9.9 takes
`WAYLAND_DISPLAY` alone too, and 9.6, Ubuntu 24.04's, doesn't), so a Wayland session without
`DISPLAY` had no question. A user who has set `SSH_ASKPASS_REQUIRE` has said how ssh is to ask,
and that stays as they have it. Where there is no program to start, ssh's question
fails. An ssh agent that holds
the key works in every run, as a stored credential does. A git the user waits for has ten
minutes to end, time for a sign-in, where one that asks nothing has two, and one that isn't done
by then says how long it waited. AppKata's
own setup is such a program too: an
AppKata it starts is given `--data-dir`'s folder as that argument (R2.11.5).
An AppKata that AppKata starts itself (**Restart AppKata** to a new version, and the installed
copy's first start) begins from the user's environment as well, and is given `--data-dir`'s folder
as that argument.

The program a link opens in is handed the link's address and nothing else. A link is opened as
it is written or not at all: a text with a space, a `"`, a control character, anything else no
URL holds as it is, or no scheme opens nothing, and a character outside ASCII is handed on as
the escapes of its UTF-8. A blank outside ASCII (a no-break space, a line separator, an
ideographic space) is refused as a space is, never escaped. A link that is refused says why
where it was clicked, in a message (R5.5) with each fault it has on a line of its own, never
only the first, each starting "Link address": "must start with a scheme (as https: or mailto:)",
"must have no space", "must have no control character", "must have no '"'", "must have no "<",
">", "\", "^", "`", "{", "|" or "}"", "must have two hex digits after each "%"" and "must have
whole characters only"; a link with nothing in it says "Link address is required" and nothing
else.

R1.4. Git operations use the system `git`, which must be 2.34 or newer for SSH signature
verification. If `git` is missing, AppKata explains how to install it.

R1.5. Nostr access (ngit repositories, NIP-05, kind-0 profiles) uses a configurable list of
relays (R11.1).

R1.6. Distribution:

- Linux: an AppImage, x86_64. It needs no installation and updates itself
  (R2.11.3), and on first start it offers to install itself into the app menu, or runs where it
  is (R2.11.3.1). There is no Flatpak
  of AppKata: the sandbox would have to be opened to the host for portable installs into `~/bin`,
  for package channels (R16) and for PackageKit, which defeats the sandbox and which Flathub is
  unlikely to accept. The AppImage is AppKata's only form on Linux, so there are no `.deb` or
  `.rpm` packages, which would also compete with the package manager over AppKata's own updates
  (R2.11.4). It carries its Python, PySide6's Qt, RE2 (which runs download filters, R2.6.4) and
  the xcb-util libraries Qt's X11 plugin needs, which no Debian-family desktop installs. From the computer it takes only
  libraries every R1.1 distro's desktop installs: glibc, the GCC runtime, zlib, zstd and Brotli,
  GLib, D-Bus, OpenGL and EGL, Fontconfig and FreeType, X11 and XCB, xkbcommon, Wayland, OpenSSL 3
  and Kerberos (GSSAPI), each listed by library in `packaging/appimage-host-libs.txt`. Qt
  also uses GTK 3 for its theme and the desktop portal where the desktop has them, and does without
  them otherwise.
- Windows: a signed Inno Setup installer, for the current user by default, without a UAC prompt
  (R15.10).

R1.7. **Running in the background.** AppKata has a tray icon.

R1.7.1. Closing the window leaves AppKata running in the tray, where it keeps checking for
updates (R9.3). On a desktop with no tray, closing the window quits AppKata: it is a Quit (R1.7.3),
whether the window's own button closes it or the desktop does (Alt+F4, the taskbar's Close window).

R1.7.2. The tray menu has **Open AppKata**, **Check for updates**, an "N updates available"
item that opens the Apps perspective, and **Quit AppKata**.

R1.7.3. Quitting stops all background work. While an install is running or queued, **Quit**
(from ⋮, the tray, or the shortcut, R5.4; or, on a desktop with no tray, by closing the window,
R1.7.1) first asks "Quit while installing?" (R5.8), listing
the installs; so do **Restart AppKata** (R2.11.3) and **Install** in AppKata's own install dialog
(R2.11.3.1), which quit it. Quitting stops them; a partial download is kept and resumed next time
(R4.8.2). An install that has reached its Installing phase can't be stopped (R4.8.3): that install
runs to its end, and only then does AppKata exit, or restart; no queued install starts in the
meantime. Quit closes the window while it waits; Restart AppKata and Install leave it open and say
what they wait for ("Restarting as soon as the install that is running has finished."). While a Quit waits so, the tray icon is closed with the window, and
starting AppKata again (R1.9) shows the window only to say that AppKata is quitting and what it
waits for: nothing is taken on, a link included. The reason AppKata's own setup hands over
(R2.11.5) is no such start, and is still taken. The window that says AppKata is quitting has two
buttons, **Keep AppKata open** and **Close window**. Keep AppKata open cancels the Quit: the window
stays, the tray icon is back, and what the Quit waited for goes on (an install to its end; AppKata's
own setup, its file still held, R2.11.5); installs the Quit stopped stay stopped: those still queued
when the Quit was confirmed were taken out of the queue by it, as Cancel takes one out (R4.8.3), and
none of them starts when its turn comes. One that was downloading, or past its download and not yet
in its Installing phase, was stopped there and doesn't go on: a partial download is kept (R4.8.2), and one that was whole is downloaded again. The wait has no
time limit, so this is the way out of a Quit that waits for a setup left at Windows' prompt. Each says "Cancelled by app quit" after the app's name; said while the Quit waits, or with the window closed, it is kept and said when the window is a running AppKata's again, as a message that stays until it is closed (R2.11.5). A sync that
runs when a quit begins is stopped where it is, as Cancel stops one (R9.2.1), none starts while a Quit
waits, and Keep AppKata open starts none again: **Sync** does. An uninstall that runs an uninstaller or a package manager
(R15.8.2, R16.4.3), the install of the Visual C++ run-time (R15.18.3), the sandbox's one-time
setup or repair (R17.10), an import while it writes what it brings (R11.2; the sync after it is
stopped like any other) and the saving of a review, with its commit and its push, or the signing of
its commit by **Amend with signing** (R8.5), can't be
stopped either: while one runs, Quit, Restart AppKata and
Install ask the same question, which lists it under "Finished first", it runs to its end the same
way, and no other is started in the meantime. Nor can AppKata's own Windows setup once Restart
AppKata has started it (R2.11.5): while it runs, Quit and Install ask the same question, which
lists it as "AppKata's update", and AppKata quits when the setup has ended, unless the setup closes
it first.

R1.7.4. A setting starts AppKata in the tray at login (R11.1.1). It is off by default.

R1.8. Local data (Sources, Trusts, Authorities, release metadata, images, READMEs) is stored
in a SQLite database, `appkata.db`, in the platform's application data folder. The database
schema is versioned and migrated when AppKata starts. The Audit (R13) is kept in the same
database; the App log (R14) is kept in text files.

| | Database and caches | App log (R14.3) |
|---|---|---|
| Linux | `~/.local/share/appkata/` (`$XDG_DATA_HOME`) | `~/.local/state/appkata/` (`$XDG_STATE_HOME`) |
| Windows | `%LOCALAPPDATA%\AppKata\` | `%LOCALAPPDATA%\AppKata\Logs\` |

These follow each platform's convention: per-user, not synced to other machines (Windows
roaming profiles use `%APPDATA%`; AppKata's cache is machine-specific), and logs kept apart from
data where the platform says so. Qt's own caches (compiled QML, the graphics pipeline) are among
the caches on every system: they are kept in the data folder, under `qt-cache`, also when
`--data-dir` names another folder, and never in a place of Qt's own choosing (R15.10).

R1.9. **One AppKata at a time.** Starting AppKata while it's already running (from the app menu,
at login, or by an `appkata://` link, R11.3) hands its arguments to the running AppKata over a
local socket (`QLocalServer`), one per user and data folder, and exits. It is one per data folder so that the tests and the demo can run beside a real copy. The user is told by name, or by the
system's number for the user where it has no name for it (a container run as a bare user id), so
AppKata starts there too. The first start on a data folder takes the folder's lock and holds it until
its process ends, and only the start that holds it opens: starts made at the same moment leave one
AppKata, and while a process holds the lock an AppKata is there, whatever its socket says. Where the data folder takes no lock (a folder that can't be written, a file system without locks), the socket alone says whether an AppKata is there, starts made at the same moment can leave two, and the App log says that no lock could be made. The lock is the system's own, on a file the process keeps open (`appkata.lock`): it ends with the process, however that ends, and what the file holds says nothing. The lock stops no other program reading or copying that file while AppKata runs. The data folder is backed up with AppKata closed: while AppKata runs its database (`appkata.db`, with its `-wal` and `-shm` files) is open and written to, and a copy of the folder made then can stop at those files on Windows, or hold a database that isn't the one AppKata had. The running AppKata shows its window, and for a
link the Add source dialog; while a Quit waits for what can't be stopped, its window says only that
it is quitting, and nothing is taken on (R1.7.3). AppKata's own Windows setup hands over the same
way why it installed nothing, which the running AppKata says (R2.11.5). The running AppKata answers
a hand-over once it has acted on it, and only an answered one counts as taken. A start that reaches
an AppKata and gets no answer (one in the last moment of its quit, which reads nothing any more, or
one held for seconds, whose socket may take no more connections) opens no second AppKata; the setup's reason is then kept for the next start
(R2.11.5). A start of the user's asks again for a few seconds first: it ends once the AppKata
answers, which acts on a start's message once however often it was asked, and it opens as the first
AppKata once none is there. Only an AppKata that is still there and silent after that is left as
it is, and the start ends with nothing opened. Every wait of a hand-over has a bound, and a start
has one deadline over all of it as a last resort: a start that is neither the first AppKata nor
ended 30 seconds after it began its hand-over, whatever holds it, is ended there (on Windows 2 seconds
later, once where it was held is written), by the system and with an exit code that isn't 0. The App log of the next start says where it was held, and the
setup's reason it carried is kept by that start (R2.11.5).
