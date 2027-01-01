# R14. App log

R14.1. A fixed-size text history of background activity: syncs, downloads, installs, Trust
checks, and anything that went wrong.

R14.2. Error messages, Qt and QML warnings, and the output of commands AppKata runs (git,
package managers, flatpak, pkexec) go here for diagnostics. Secrets (API tokens) never do. Qt's
warnings go here from the moment a start knows it is the one AppKata (R1.9), and in the tour, which
asks nobody, from the moment its application is made. What Qt says before that, while the start
makes its application and asks whether another is running, isn't in the App log. On Linux it goes to stderr. On
Windows, where `appkata.exe` is a windowed program with no stderr of its own, it goes to the
console AppKata was started from, or to where the start's standard error was redirected, and to the
debugger output (what DebugView shows) when AppKata was started with neither (the Start menu,
Explorer). An output the start was given (`> file`, `2> file`) stays the one it was given.
A start that the running AppKata takes (R1.9) is a line here that says what the start brought (a
link, a start in the tray, the setup's reason, by its word where it has R2.11.5's form and by its kind
otherwise), and never the link itself.
A start writes "AppKata started", with its process id and the system, once it knows it is the one
AppKata (R1.9), and the tour, which asks nobody, writes it too. A start that hands over to the
running AppKata, or ends before it knows it is the one AppKata, writes no such line. A start that
is the one AppKata and then can't listen for the starts after it (R1.9), or can't load its window,
has written the line, and ends. Every line names the process that
wrote it, by its process id in brackets after the time (`[4321]`): a start's lines from before it
knew it was the one AppKata stand before its "AppKata started" line, and a start that hands over
writes beside the running AppKata's own.

R14.2.1. An app AppKata launches (R4.3.1.1) writes its own output to `logs/apps/<id>.log` in the
same folder, keyed by the install's own id (R17.6), so two apps with one name each have their own
(appended under a dated line at each launch; past 2 MB the file becomes `<id>-prev.log`), and its
last lines are copied into the App log when it exits. A log an older AppKata kept by name moves to
its install's id at start, unless two installs share the name. A sandboxed app
started from the app menu, a file manager or a shortcut writes its launcher's errors to the same file
(the entry passes `--appkata-menu`; from a terminal or a script, stderr stays the caller's), so a
refused launch leaves the same trace whichever way it was started. If it fails to start — the
launcher's own refusal (a sandbox that couldn't start, an AppImage that didn't unpack, a command-line
tool refusing its folder, R17.3.3) however long the unpacking took, or the program exiting non-zero
within seconds of the launcher starting it — the user is told so, with the last line of output,
instead of nothing happening. An app whose log can't be written (R14.4) is started all the same,
with its output kept nowhere and a line in the App log that says why.

R14.3. The files are in the platform's log folder (R1.8): `~/.local/state/appkata` on Linux
(`$XDG_STATE_HOME`), and `%LOCALAPPDATA%\AppKata\Logs` on Windows.

R14.4. There are two files: **AppKata.log** (current) and **AppKata-prev.log** (previous).
AppKata keeps neither open between two lines, so another program can read or copy them while
AppKata runs, also one that opens a file for readers only (on Windows `Get-FileHash`, or an
archiver), which a file kept open for writing refuses. Such a program can find a file refused for
the moment a line is written. A line AppKata can't write while a program has the file is kept
and written once the file is let go (the newest 2,000; past that, a line says how many were lost).
As AppKata ends it tries such lines for a second more; one the file still refuses then is lost.
Only a file another program has is waited for. Once a start has its log folder (one that was
there, or that it made), a log that can't be written for another reason (a
read-only file or folder, a full disk, a folder that is gone) loses each line at once: the line is
kept nowhere and not tried again, AppKata goes on without it and shows nothing of it, and the
error goes to stderr, where the start has one. A start that finds its log can't be written (its
folder can't be made, or is one another account made and this one can't write, as an AppKata run
with administrator rights leaves it) starts all the same, and says so once, in a message: "App log
not written: Permission denied (…\AppKata\Logs)". A line the file took only a part of (a disk that
fills in the middle of it) keeps its rest, which is written before the next line once the file can
be written, and reports no error, so the file never holds half a line with another after it. Once
the file can be written, the next line is
written, and no line says that any were lost. On Windows, where a read-only file and one another
program has give the same error, AppKata asks Windows which it is.

R14.4.1. When AppKata.log would pass 2 MB:

1. AppKata.log is renamed to AppKata-prev.log, which replaces the previous one in the same step.
2. The next line starts a new AppKata.log.

While another program has either file so that it can't be renamed, nothing is deleted: lines go
on into AppKata.log, past 2 MB, and each line tries again.

R14.5. **Show app log** in the ⋮ menu (R5.4), which the count of a kept message, "(+N more)", is a
link to (R5.5.1):

R14.5.1. Joins the two files, previous first, into `AppKata-log.txt` in the system's temp folder.

R14.5.2. Opens that file in the system's text editor (the desktop's default for text files on
Linux, Notepad on Windows).

R14.6. **App log level.** How much the App log keeps is a setting, in Settings' Data group
(R11.1.8), with two values: **Info**, the default, and **Debug**.

R14.6.1. At Info the log keeps what R14.1 and R14.2 name. At Debug it also keeps the debug lines:
AppKata's own, and Qt's from the moment Qt's messages go to the App log (R14.2). From then on
Qt's debug lines go to the App log alone, never to stderr, and at Info they are kept nowhere.
Debug turns nothing on in Qt: Qt says at debug what the start's environment asks of it, as
`QSG_INFO=1` asks what the window is drawn with, and `QT_LOGGING_RULES` what a category of Qt's
has to say.

R14.6.2. The level is kept with the other settings (R11.1), as `info` or `debug`; a stored value
that is neither is Info. It applies at once to the AppKata that is running, and at each start
once the start is the one AppKata (R1.9), before its "AppKata started" (R14.2). A start that
hands over to the running AppKata reads no setting, and writes what it has to say at Info. A
save of the settings that fails is a line of the log. The level is this computer's own: an export holds none, and an import
takes none (R11.2).

R14.6.3. A change of the level is a line of the log that names the level chosen, "App log level:
Debug" or "App log level: Info", which both levels keep. Choosing the level the log has writes
none. A start at Debug writes the line after its "AppKata started" (R14.2); a start at Info
writes none, and neither does a start that hands over.

R14.6.4. Debug changes neither the two files nor their limit (R14.4.1): it fills them sooner, and
what is older than AppKata-prev.log is gone, as at Info. The two files hold the newest 2 to 4 MB,
about 15,000 to 30,000 lines. So a day's lines are all kept while there are fewer than about
15,000 of them, one every six seconds. Debug alone adds few, and `QSG_INFO=1` about a dozen at
each start. A busy Debug run, one with Qt's categories turned on, keeps far less than a day: with
every category on (`QT_LOGGING_RULES="*.debug=true"`) a start writes about 25,000 lines in its
first three seconds, and the two files then hold the last seconds of it. The files are copied
from their folder (R11.1.8) soon after what is looked for has happened.
