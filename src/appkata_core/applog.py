"""The App log (R14): background activity, errors and command output, in two text
files of at most 2 MB each: AppKata.log (current) and AppKata-prev.log (previous). How much it
keeps is a setting, Info or Debug (R14.6)."""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time

from .db import private_dir, private_file
from .platform import OS, child_env
from .wording import say

LIMIT = 2 * 1024 * 1024
KEPT = 2000             # the lines kept while another program has the file, the newest (TwoFileHandler)
AGAIN = 0.25            # seconds until kept lines are tried again with no new line to bring them
AGAIN_TRIES = 240       # ...and how often in a row (a minute): past that they wait for the next line
CLOSE_TRIES = 5         # the tries as the log closes, `AGAIN` apart (a second in all), while the file is still held
CURRENT, PREVIOUS = "AppKata.log", "AppKata-prev.log"


_SHARING_VIOLATION, _LOCK_VIOLATION = 32, 33        # Windows' codes for a file, or a part of one, that another program has


def _why_refused(path: str) -> int:
    """Windows' own code for why a file can't be opened for writing, as Python opens it to add to it, 0 where it can (now): 32
    while another program has it and doesn't share it for writing, 5 ("Access is denied") for a
    file or a folder that is read-only or not the user's to write. Asked of Windows itself, with
    every sharing allowed and nothing made: Python's own `open` says "Permission denied" for both."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.c_void_p]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [ctypes.c_void_p], wintypes.BOOL
    # With the access the open that failed asked for: Python's `open(path, "ab")` is the C runtime's open for
    # writing, which asks GENERIC_WRITE. It asked for FILE_APPEND_DATA alone, so a file the user may add to and
    # not write (an ACL that grants the one right) opened here, which counts as a hold, while every real open was
    # denied: its lines were kept and tried again for a minute, #1035's own case (#1042's review, P1-305).
    write, share_all, open_existing, normal = 0x40000000, 0x0007, 3, 0x0080     # GENERIC_WRITE; read, write and delete; OPEN_EXISTING
    handle = kernel32.CreateFileW(path, write, share_all, None, open_existing, normal, None)
    if handle in (None, ctypes.c_void_p(-1).value):                           # INVALID_HANDLE_VALUE
        return ctypes.get_last_error() or 5
    kernel32.CloseHandle(handle)
    return 0


def _held(error: OSError, path: str = "") -> bool:
    """Whether the log file refused an open or a write because another program has it: Windows'
    sharing and lock violations (32 and 33). A full disk, a folder that is gone or a mount that
    takes no write is not, and neither is a folder or a file that is read-only.

    Windows' own calls say which it is (a rename's error has the code). Python's `open` and a
    file's `write` don't: they give a hold as a PermissionError, "Permission denied", and a
    read-only folder or file as the same one. Every PermissionError was taken for a hold, so a log
    that can never be written was waited on as if a program would let it go: its lines kept and
    tried again four times a second for a minute, up to 2,000 of them, and nothing said until the
    first was lost (CR1 #1035). So for such an error Windows is asked why the file can't be opened
    (`_why_refused`): a hold where it says so, or where it now opens (the hold has gone, or was a
    lock on a part of the file, which an open doesn't meet), and none where it says anything
    else. Where Windows can't be asked, it is taken for a hold, as before. Off Windows no program
    holds a file against another, and a PermissionError is a file that can't be written."""
    code = getattr(error, "winerror", None)
    if code is not None:
        return code in (_SHARING_VIOLATION, _LOCK_VIOLATION)
    if not isinstance(error, PermissionError) or OS != "windows":
        return False
    try:
        return _why_refused(path) in (0, _SHARING_VIOLATION, _LOCK_VIOLATION)
    except Exception:       # noqa: BLE001 — logging must never break the app
        return True


def log_dir() -> str:
    if override := os.environ.get("APPKATA_LOG_DIR"):
        return os.path.abspath(override)
    if os.environ.get("APPKATA_DATA"):
        return os.path.join(os.path.abspath(os.environ["APPKATA_DATA"]), "logs")
    if OS == "windows":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "AppKata", "Logs")
    if OS == "macos":
        return os.path.expanduser("~/Library/Logs/AppKata")
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "appkata")


class TwoFileHandler(logging.Handler):
    """Writes AppKata.log; at the limit, replaces AppKata-prev.log with it and starts a new one
    (R14.4.1).

    The file is opened for each line and closed after it: none is kept open between two lines
    (R14.4). It was open for writing for AppKata's whole life, and on Windows a program that opens
    a file for readers only (`Get-FileHash`, .NET's `ReadAllBytes`, an archiver) is refused for as
    long as any handle is open for writing, whatever sharing that handle allows: such a program
    read neither log while AppKata ran, and `Compress-Archive` of the folder stopped at them
    (CR1, #1005; PR #970's VM run 4).

    The same rule from the other side: while such a program has the file, Windows refuses this
    handler's own open, and the line of that moment was dropped (PR #1018's review, P1-7). So a
    line the file doesn't take is kept, in order and with its own time, and written with the
    next line, or `AGAIN` seconds on where none comes, and at the handler's flush and close:
    the newest `KEPT` of them, and past that a line of how many were lost.

    Only that refusal keeps a line (`_held`). Every error did: with the disk full, or the log's
    folder gone or on a mount that takes no write, no line reached logging's own report of a
    lost line any more, a timer tried the file four times a second for the process's life, and
    the line of how many were lost gave another program as the cause (PR #1018's review, P2-1).
    Any other error drops its line through `handleError`, as before there was a backlog; the
    timer gives up after `AGAIN_TRIES` in a row and leaves what is kept to the next line; and
    the lost line names no program.

    What is kept is each line's bytes, and what the file took of them is kept no longer. They
    were written as one text through a buffer, which passes a long one to the file in pieces: an
    error after the first of them (the disk full; a lock on a part of the file) left that part
    in the file and every line still kept, and the next try wrote all of it again, the first
    part twice (P2-2 of the same review). The bytes now go to the file itself, which says how
    many it took, and a line cut there is kept from where it was cut.

    As the process ends, logging flushes and closes the handler once. Lines kept then went with
    the process, and no line said so: often the ones looked for, why AppKata quit or what its
    setup ended with (P2-3). The close now tries `CLOSE_TRIES` times, `AGAIN` apart, while the
    file is held; what is refused after that is lost, as R14.4 says."""

    def __init__(self, folder: str, limit: int = LIMIT):
        super().__init__()
        self.folder, self.limit = folder, limit
        self.path = os.path.join(folder, CURRENT)
        self.prev = os.path.join(folder, PREVIOUS)
        self._lock = threading.Lock()
        self._kept: list[bytes] = []           # lines the file didn't take yet, oldest first, as their bytes
        self._lost = 0                         # ...and how many more there were than KEPT
        self._timer: threading.Timer | None = None
        self._tries = 0                        # the timer's tries in a row that the file refused
        # A log that can't be written is no reason not to start (R14.4): the folder is one another account made (an
        # AppKata run with administrator rights left `Logs` to Administrators alone), can't be made, or isn't the
        # user's to narrow. Making it raised from here, through setup() and out of main(): AppKata didn't start,
        # with "Unhandled exception in script" (CR1, #886). The start goes on, each line is lost as any line the
        # file refuses is, and `unwritable` says why, for the start to tell (`unwritable()`).
        self.unwritable = ""
        try:
            private_dir(folder)                # the log names the user's Sources, paths and commands (CR1 #434)
            if os.path.exists(self.prev):
                private_file(self.prev)
            private_file(self.path)            # made here, the user's alone, and opened by each line
            with open(self.path, "ab"):        # ...as this asks, for a start to know of a log it can't write
                pass
        except OSError as e:
            if not _held(e, self.path):        # (another program's hold is no fault of the log's: its lines are kept)
                self.unwritable = f"{e.strerror or e} ({folder})"

    def _size(self) -> int:
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self._bytes(self.format(record) + "\n")
            with self._lock:
                self._kept.append(line)
                if len(self._kept) > KEPT:
                    self._lost += len(self._kept) - KEPT
                    del self._kept[:-KEPT]
                try:
                    self._write_kept()
                except OSError:                 # not another program's hold: this line is lost, and logging says so
                    if not (self._kept and self._kept[-1] is line):
                        return                  # ...unless the file took a part of it: the rest is kept, for a whole line
                    del self._kept[-1]
                    raise
        except Exception:      # noqa: BLE001 — logging must never break the app
            self.handleError(record)

    @staticmethod
    def _bytes(text: str) -> bytes:
        """A line as the file holds it: the system's line ending, and half a character (a lone
        surrogate, as in a file name that isn't UTF-8) as its escape: the line was dropped for
        it, with a logging error (PR #1018's review, P1-9)."""
        return text.replace("\n", os.linesep).encode("utf-8", "backslashreplace")

    def _write_kept(self) -> bool:
        """Write every kept line, with the handler's lock held; False when another program has
        the file (`_held`), and they stay kept. Any other error of the file is raised."""
        parts = list(self._kept)
        if self._lost:
            lost = logging.LogRecord("appkata.log", logging.WARNING, "", 0, "%d lines lost: the log file couldn't be written",
                                     (self._lost,), None)
            parts.insert(0, self._bytes(self.format(lost) + "\n"))
        data, wrote = b"".join(parts), 0
        try:
            size = self._size()
            if size + len(data) > self.limit and size > 0:
                try:
                    self._rotate()
                except FileNotFoundError:       # another AppKata's rotation took the file first: these lines start the new one
                    pass
                except OSError:                 # a program has one of the two files: the lines go on in this one, past its
                    pass                        # limit, and the next line tries again
            if not os.path.exists(self.path):       # a new one after a rotation, or one removed meanwhile: the user's alone
                private_file(self.path)
            with open(self.path, "ab", buffering=0) as f:       # no buffer: each write says how much the file took
                while wrote < len(data):
                    wrote += f.write(data[wrote:]) or 0
        except OSError as e:
            if wrote:                               # what the file took is kept no longer, and is never written twice
                rest = []
                for part in parts:
                    if wrote >= len(part):
                        wrote -= len(part)
                    else:
                        rest.append(part[wrote:])       # a line cut there goes on from the cut
                        wrote = 0
                self._kept[:], self._lost = rest, 0     # the lost line is the first: begun, it is among them
                if not rest:                            # all of it was in the file before the error (the close's)
                    self._tries = 0
                    return True
            if not _held(e, self.path):
                raise
            if self._timer is None and self._tries < AGAIN_TRIES:   # with no line to come, they are tried again from here
                self._timer = threading.Timer(AGAIN, self._again)
                self._timer.daemon = True
                self._timer.start()
            return False
        del self._kept[:]
        self._lost = 0
        self._tries = 0
        return True

    def _again(self) -> None:
        with self._lock:
            self._timer = None
            self._tries += 1
            if self._kept:
                with contextlib.suppress(OSError):      # what is kept stays so, for the next line to bring
                    self._write_kept()

    def _flush(self) -> bool:
        """Write what is kept, if the file takes it now; True where it is held, so a later try may do."""
        with self._lock:
            if self._kept:
                with contextlib.suppress(OSError):
                    return not self._write_kept()
            return False

    def flush(self) -> None:
        """Write what is kept, if the file takes it now (logging calls this as the process ends)."""
        self._flush()

    def close(self) -> None:
        """The last chance for what is kept: tried for a second while another program has the file."""
        tries = CLOSE_TRIES
        while self._flush() and (tries := tries - 1):
            time.sleep(AGAIN)
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        super().close()

    def _rotate(self) -> None:
        """AppKata.log becomes AppKata-prev.log, in one step that takes the old one's place
        (14.4.1.1); the next line opens the new one (14.4.1.2). Nothing is closed for
        it: the file is open only while a line is written.

        The previous log was deleted first, and then the rename tried. A program that has either
        file without letting it be renamed or deleted (`Get-Content -Wait`, an archiver) made one
        of the two fail, with the line lost and every line after it; and of two AppKatas that both
        found the file full, the second deleted the full log the first had just made the previous
        one, and then found nothing to rename (PR #1018's review, P1-8). Now a rename that fails
        has deleted nothing, and the caller keeps writing."""
        os.replace(self.path, self.prev)


# A line of the App log: when, which process, how grave, whose, and what. The process is there since a start says
# "AppKata started" only once it is the one AppKata (#1029): what it writes before that (what earlier starts left,
# that no lock can be made, "this one opens") stands before its start line, and a start that hands over writes into
# the running AppKata's log, in lines that named no process (#1042's review, the question P1-303, answered B).
LINE = "%(asctime)s [%(process)d] %(levelname)-7s %(name)s: %(message)s"
_handler: TwoFileHandler | None = None


# The App log's level (R14.6): how much it keeps, by the name Settings stores (the `appLogLevel` setting). Info is
# what the log kept before there was a choice. Debug also keeps the debug lines, AppKata's own and Qt's: Qt's come
# through the one handler for its messages (app.py's qt_messages), which writes each to the "appkata.qt" logger at
# its own level, so the root logger's level is the one place that decides, for both.
INFO, DEBUG = "info", "debug"
LEVELS = {INFO: logging.INFO, DEBUG: logging.DEBUG}
LEVEL_SAID = "app-log-level"        # the line that says the level, by its code (wording.TABLE)


def level_of(stored: object) -> str:
    """The level a stored setting names: Debug where it says so, and Info for anything else (nothing stored, or a
    settings file written by hand)."""
    return DEBUG if stored == DEBUG else INFO


def level() -> str:
    """The level this process's App log keeps now."""
    return DEBUG if logging.getLogger().getEffectiveLevel() <= logging.DEBUG else INFO


def set_level(stored: object, said: bool = False) -> str:
    """Have the App log keep what the level a setting names keeps, from this call on, and return that level.

    The one place the level is set, for a start (app.main, with what is stored, once the start is the one AppKata
    and before its first line as that) and for a change in Settings (Backend.setPref, at once). It was Info for every process, fixed as the log was set up,
    and Qt's debug lines were written nowhere once Qt's messages came to the App log: an installed build could show
    none of what `QSG_INFO=1` says of how its window is drawn.

    A change in Settings is `said`: a line with the level chosen, at Info, which both levels keep, so whoever reads
    the log later knows from where its debug lines are whole and where they stop. A start says nothing here:
    `started` says it, in the line after the one that says AppKata started."""
    name = level_of(stored)
    changed = name != level()
    logging.getLogger().setLevel(LEVELS[name])
    if said and changed:
        say_level()
    return name


def say_level() -> None:
    logging.getLogger("appkata").info("%s", say(LEVEL_SAID, level=level()))


def setup() -> TwoFileHandler:
    """The App log's handler, made once and added to the root logger, at Info: a start sets the stored level next
    (`set_level`)."""
    global _handler
    if _handler:
        return _handler
    _handler = TwoFileHandler(log_dir())
    _handler.setFormatter(logging.Formatter(LINE, "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.addHandler(_handler)
    root.setLevel(LEVELS[INFO])
    if _handler.unwritable and sys.stderr is not None:      # (a windowed start has none: its window says it, app.main)
        print(f"App log not written: {_handler.unwritable}", file=sys.stderr)
    return _handler


def unwritable() -> str:
    """Why this process's App log can't be written, as its setup found it, or "": the start says it, once, where
    the user sees it (R14.4), since the log can't."""
    return _handler.unwritable if _handler else ""


def started() -> None:
    """The line that says AppKata started, written once a start knows it is the one AppKata (R1.9), or is the
    tour, which asks nobody. It was written as the log was set up, before the start asked who is there: a start
    that only handed over to the running AppKata left "AppKata started (pid N)" beside that AppKata's line of the
    hand-over, so the log read as if a second AppKata had started, once for every hand-over (CR1 #1029; 20 of
    20 on the Windows VM).

    A start at Debug says so in the line after it (R14.6): at Info, the default, the log reads as it always did."""
    logging.getLogger("appkata").info("AppKata started (pid %d, %s)", os.getpid(), sys.platform)
    if level() == DEBUG:
        say_level()


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """subprocess.run that logs the command and its output (R14.2)."""
    lg = logging.getLogger("appkata.cmd")
    lg.info("$ %s", " ".join(cmd))
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    for stream, text in (("out", p.stdout), ("err", p.stderr)):
        for line in (text or "").splitlines()[-200:]:
            lg.info("  %s| %s", stream, line)
    if p.returncode:
        lg.warning("  exit %d", p.returncode)
    return p


APP_LOG_LIMIT = LIMIT
GRACE = 10.0


def app_log_path(app_id: str) -> str:
    """Where a launched app's own output goes: logs/apps/<id>.log, one file per install, keyed by the
    install's own id (install.app_id_of, unique among installs), appended to at each launch and
    replaced by <id>-prev.log past APP_LOG_LIMIT (R14.2.1). Review 2, F14: it was keyed by
    the name, so two "Notes" from two Sources shared one log, and one's failed start could be
    reported with the other's line. A file rather than a pipe: the app outlives AppKata, and a pipe
    whose reader is gone would end an app the moment it next wrote a line. The generated launcher
    bakes this path in and writes its own stderr there when nothing else shows it (the app menu, a
    shortcut), so a refused launch leaves the same trace whichever way the app was started; it was
    opened fresh per launch before, so a second instance truncated the first's live output."""
    import re
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", app_id).strip("-") or "app"
    return os.path.join(log_dir(), "apps", safe + ".log")


def adopt_name_logs(installs: list[tuple[str, str]]) -> None:
    """Move each log an older AppKata kept by app name (logs/apps/<name>.log and its -prev) to its
    install's id, given [(id, name)] of every install. A name two installs share keeps its old log,
    unsplit: its lines are both apps'. Nothing is moved over a log the id already has (R14.2.1)."""
    names = [n for _, n in installs]
    for app_id, name in installs:
        if names.count(name) > 1:
            continue
        for old, new in ((app_log_path(name), app_log_path(app_id)),
                         (app_log_path(name)[:-4] + "-prev.log", app_log_path(app_id)[:-4] + "-prev.log")):
            if old != new and os.path.exists(old) and not os.path.exists(new):
                try:
                    os.replace(old, new)
                except OSError:
                    pass


def open_app_log(app_id: str, name: str):
    """(path, file) for a launch: the install's log opened for appending, rotated past the limit, with
    a dated header line naming the app written — the same rotation and header the launcher itself
    does when it is the one redirecting (R14.2)."""
    import time
    path = app_log_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if os.path.getsize(path) > APP_LOG_LIMIT:
            os.replace(path, path[:-4] + "-prev.log")
    except OSError:
        pass
    f = open(path, "a", encoding="utf-8", errors="replace")
    f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} AppKata: starting {name}\n")
    f.flush()
    return path, f


# The generated launcher's own line just before the program runs, with the epoch second: what the
# watcher measures the grace period from, so a first launch that unpacked an AppImage for a minute
# first still reports the program dying at start, and a refusal before this line is reported however
# long it took (see watch()).
RUNNING_MARK = "AppKata: running"


def _running_at(logfile: str, since: int) -> float | None:
    """The epoch second of the last RUNNING_MARK line written after offset `since`, or None."""
    import re
    try:
        with open(logfile, "rb") as f:
            f.seek(since)
            text = f.read(1 << 20).decode("utf-8", "replace")
    except OSError:
        return None
    found = re.findall(r"^" + re.escape(RUNNING_MARK) + r" .*\((\d+)\)$", text, re.M)
    return float(found[-1]) if found else None


def tail_of(path: str, lines: int = 8) -> list[str]:
    """The last non-empty lines of a text file (at most the last 4 KB of it)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [l.rstrip() for l in text.splitlines() if l.strip()][-lines:]


def watch(proc: subprocess.Popen, name: str, logfile: str, on_failed=None, grace: float = GRACE,
          since: int = 0, launcher: bool = False) -> threading.Thread:
    """Wait for a launched program in the background; copy the end of its output into the App log
    when it exits, and report a launch that fails by calling `on_failed(code, last_lines)` (from the
    watching thread). Sandboxed launches fail in new ways — bwrap refused, an AppImage that didn't
    unpack, a CLI tool told it can't see its folder — and every one of them vanished into /dev/null
    before. A program run directly "failed to start" when it exits non-zero within `grace` seconds.
    A generated launcher (`launcher=True`) writes RUNNING_MARK just before the program runs: a
    non-zero exit with no mark after offset `since` is the launcher's own refusal, reported however
    long it took (a first launch unpacks the AppImage first, longer than any grace); one within
    `grace` of the mark is the program dying at start; a later one is a crash, logged only."""
    import time
    lg = logging.getLogger("appkata.app")
    started = time.monotonic()

    def failed_at_start() -> bool:
        if not launcher:
            return time.monotonic() - started < grace
        ran = _running_at(logfile, since)
        return ran is None or time.time() - ran < grace + 1       # the mark has whole seconds

    def follow():
        code = proc.wait()
        tail = tail_of(logfile)
        for line in tail:
            lg.info("%s| %s", name, line)
        if code:
            lg.warning("%s exited with %d (its output: %s)", name, code, logfile)
            if on_failed and failed_at_start():
                on_failed(code, tail)
        else:
            lg.info("%s exited (its output: %s)", name, logfile)
    t = threading.Thread(target=follow, name=f"watch {name}", daemon=True)
    t.start()
    return t


def combined() -> str:
    """Both files, oldest first, joined into one temp file (R14.5.1); returns its path."""
    d = log_dir()
    out = os.path.join(tempfile.gettempdir(), "AppKata-log.txt")
    with open(out, "w", encoding="utf-8") as o:
        for name in (PREVIOUS, CURRENT):
            p = os.path.join(d, name)
            if os.path.exists(p):
                with open(p, encoding="utf-8", errors="replace") as f:
                    o.write(f.read())
    return out


def open_in_editor(path: str) -> None:
    """The system's text editor (R14.5.2), started as any program AppKata starts that isn't AppKata:
    with the user's environment (platform.child_env), and on Windows inside the swap of what a new
    process inherits whatever it is told (windows.as_a_started_program)."""
    if OS == "windows":
        from .windows import as_a_started_program
        with as_a_started_program():
            subprocess.Popen(["notepad.exe", path], env=child_env())
    elif OS == "macos":
        subprocess.Popen(["open", "-t", path], env=child_env())
    else:       # the desktop's default app for text files
        subprocess.Popen(["xdg-open", path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_env())
