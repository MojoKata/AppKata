"""Application startup: window, tray icon (R1.7) and the screenshot tour."""

from __future__ import annotations

import argparse
import contextlib
import faulthandler
import logging
import os
import signal
import sys
import tempfile
import time
import traceback

from appkata_core import __version__

QML_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qml")


SETUP_REASON_FORM = "Setup reason must be one word of ASCII letters, digits, - and _, 1 to 64 characters"


def setup_reason_option(word: str) -> str:
    """`--setup-stopped`'s value as the option takes it: a setup's reason (install.setup_reason), and for a
    value of another form the words that say what a reason is. argparse shows a ValueError of a `type=`
    function only as "invalid setup_reason value: 'a.b'", which names a function of the code and not what a
    correct value looks like, so the sentence setup_reason raises was shown to nobody (#1107's review, P4-25)."""
    from appkata_core.install import setup_reason
    try:
        return setup_reason(word)
    except ValueError:
        raise argparse.ArgumentTypeError(SETUP_REASON_FORM) from None


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="appkata", description="AppKata: a FOSS app store built on git.")
    ap.add_argument("--data-dir", help="use this folder for the database and caches (tests and demos)")
    ap.add_argument("--theme", choices=["system", "dark", "light"], help="override the saved theme for this run")
    ap.add_argument("--tray", action="store_true", help="start in the tray without opening the window")
    ap.add_argument("--tour", metavar="DIR", help="save screenshots of each screen to DIR and exit")
    ap.add_argument("--tour-only", default="", metavar="NAMES", help="with --tour: only these screens (comma-separated)")
    ap.add_argument("--install-self", action="store_true",
                    help="install this AppImage into the install folder and the app menu, then exit (R2.11.3.1)")
    ap.add_argument("--setup-stopped", type=setup_reason_option, metavar="WHY",     # (any word: a later setup's reason too, R2.11.5)
                    help="say why AppKata's own setup installed nothing: the setup starts AppKata with it (R2.11.5)")
    ap.add_argument("--after-update", action="store_true",
                    help="open no window if Quit was confirmed while AppKata's own setup ran: the setup starts AppKata with it (R2.11.5)")
    ap.add_argument("--version", action="version", version=f"appkata {__version__}")
    ap.add_argument("link", nargs="?", default="", help="an appkata://add/<url> link (R11.3)")
    return ap


# Qt's own options that take their value as the next argument (QApplication's and QGuiApplication's, and the xcb
# platform's own, Qt 6.12), by name, without their dash. Each is taken with `=` too (`-style=fusion`), which is one
# argument and needs no list. `title` and `icon` (QGuiApplication's, on xcb) and `name` and `visual` (the xcb
# platform's) were missing, and `appkata -title Notes` read `Notes` as the link (PR #1018's review, P1-11): a
# test reads the options out of Qt's own libraries now, and a new one fails it until it is put here or judged.
QT_TAKES_A_VALUE = frozenset({"style", "stylesheet", "platform", "platformpluginpath", "platformtheme", "plugin", "qwindowgeometry",
                              "qwindowicon", "qwindowtitle", "session", "display", "geometry", "qmljsdebugger",
                              "title", "icon", "name", "visual"})


def qt_options(argv: list[str]) -> tuple[list[str], list[str]]:
    """The arguments less Qt's own options that have their value apart, and those options with
    their values, for Qt. `-style fusion` lost its value: `-style` was left to Qt as an argument
    AppKata doesn't know, and `fusion`, alone, was read as the link (CR1, #1004). Qt takes two
    dashes as one. Everything after `--` is AppKata's own."""
    ours, qts, at = [], [], 0
    while at < len(argv):
        arg = argv[at]
        if arg == "--":
            ours += argv[at:]
            break
        if arg.startswith("-") and arg.lstrip("-") in QT_TAKES_A_VALUE and len(arg) - len(arg.lstrip("-")) <= 2 and at + 1 < len(argv):
            qts += [arg, argv[at + 1]]
            at += 2
        else:
            ours.append(arg)
            at += 1
    return ours, qts


def arguments(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """AppKata's own arguments, read, and the ones that are Qt's, as main() takes them.

    A link is handed over by the program that was clicked in: the registered command is `appkata -- "<link>"`
    (R11.3, R15.14), and Windows' shell writes the link into it as it gets it. So after `--` there is exactly one
    argument, the link, and anything else is refused, with nothing started: a link with a `"` in it ended its
    own argument, and what followed was read as options, AppKata's (`--data-dir \\\\host\\share`, `--tour`,
    `--install-self`) and, each one AppKata doesn't know, Qt's, among them `-platformpluginpath`, which loads
    libraries from the folder it names (CR1, #376). And with a link, however it came, Qt is given nothing from
    the command line: its options there are left out."""
    ap = parser()
    argv = list(argv)
    if "--" in argv and len(argv) - argv.index("--") != 2:
        ap.error("after -- goes exactly one argument, the link")
    ours, with_values = qt_options(argv)
    a, rest = ap.parse_known_args(ours)
    return a, ([] if a.link else with_values + rest)


def brought(msg: dict) -> str:
    """What a start handed over, for the App log's line of it (from_other): what kind of thing,
    never the thing itself. A link names a Source the user may not want in a log, and what the
    message holds is whatever the other end wrote. The setup's reason is said by its name only
    where it has the form a setup's reason has (install.setup_reason_named): one this version knows,
    or a word it doesn't, which an update that didn't install is then diagnosed by. A value of another
    form is no reason (R2.11.5), and is said to be that."""
    from appkata_core.install import SETUP_STOPPED, setup_reason_named
    if setup_handed_over(msg):
        named = setup_reason_named(msg["setupStopped"])
        return f"the setup's reason ({named})" if named in SETUP_STOPPED else \
            f"a setup's reason this version doesn't know ({named})" if named else "a value that is no setup's reason"
    if msg.get("link"):
        return "a link"
    return "a start in the tray" if msg.get("tray") else "a start"


def setup_handed_over(msg: dict) -> bool:
    """Whether a hand-over is one of AppKata's own setup: it has a value for `setupStopped` that isn't none. A
    start of the user's has "" there (one_at_a_time), or no such key. It was asked by the value's truth, so `0`,
    `False`, `[]` and `{}` were a plain start, with the window shown, while `7` and `["x"]` were a value that is
    no setup's reason: one rule's two sides for values of one kind (#1107's review, P4-24)."""
    return msg.get("setupStopped") not in ("", None)


def from_other(msg: dict, backend, show_window, open_link) -> None:
    """What the running AppKata does with what a second start hands over (R1.9): its window, and for a
    link the Add source dialog. While a Quit waits for an install to end (R1.7.3) the window says so and
    nothing is taken on: it came back as a running AppKata's, whose Install and Update did nothing, and
    went when the install ended (#845's review, U01-1).

    The reason AppKata's own setup hands over (`--setup-stopped`, R2.11.5) is no start of the user's,
    and is taken first, whatever AppKata waits for: asked after the quitting, it was answered as a
    second start while a Quit waited for that very setup, the reason was dropped, and the setup's exit
    code was said half a minute later in its place (#845's review, N1). A Quit that waits for the setup
    goes ahead when the setup's process ends, without waiting for its reason (backend._restart_self),
    so the window stays closed; a reason that gets here before that is in the App log and is kept for
    the next start to say, and one that comes after AppKata has gone finds no AppKata to hand over to
    (setup_stopped_unheard; #845's review, P3-1; CR1, #889).

    What earlier starts left that didn't end by themselves is taken up here too, by the AppKata the
    start was handed to, and first, so that a reason this start brings is the later one. The start
    did it itself after its hand-over was taken: the reason went into the record of an AppKata whose
    window was open already, which reads the record when its window opens, so it was said only after
    a minimize and restore (PR #970's VM run, V4); and it was a second process writing that record
    (P1-3). Kept here, it is said at once in a window that is open (backend.say_kept), and when the
    window next opens otherwise.

    The setup's reason opens no window and brings none to the front: it is said in a window that is
    open, and kept for one that is closed to the tray or minimized, which says it when the user
    opens it, as a message that stays (backend._tell; R2.11.5). The window was shown for it first:
    a minimized AppKata came up over whatever the user was doing, and the one telling of why the
    update didn't install was a toast that went after 4.5 s (PR #970's VM run, V5).

    Each hand-over that is acted on is a line in the App log, saying what it brought (brought).
    There was none: of 20 hand-overs taken on the VM none was logged, so a log read after the
    fact couldn't say that a start was handed over, or with what (CR1, #1002). A start that asks
    again is acted on once (single.Server), and is one line.

    A setup's reason is held to its form here as the option and a start file's first line hold it
    (install.setup_reason_named; R2.11.5): a value of another form (`a.b`, a list, a number) is no
    reason. It is in the log by its kind, and nothing is told and no wait for the setup's exit code
    ends by it. It was taken as a reason this version doesn't know, told as one, and the two log
    lines named a number differently, one "(7)" and one not (#1107's review, P3-28; the owner's
    question Q3-1, A). Such a hand-over brings no reason of its own, so what an earlier start left to
    say is still said in a window that is open: the words are that start's, not this value's (the
    owner's question Q4-5, A). They waited for the window's next opening behind any `setupStopped`."""
    from appkata_core.install import setup_reason_named
    logging.getLogger("appkata").info("a start was handed over: %s", brought(msg))
    starts_that_never_ended(backend.db)
    why = setup_reason_named(msg.get("setupStopped")) if setup_handed_over(msg) else ""
    if setup_handed_over(msg):
        if why:
            backend.setupStopped(why)
    elif backend.says_quitting():
        show_window()
    elif msg.get("link"):
        show_window("sources")
        open_link(msg["link"])
    elif not msg.get("tray"):
        show_window()
    if not why:         # a reason of its own is the later one, and is said by itself
        backend.say_kept()


def setup_stopped_unheard(why: str, running: bool = False) -> int:
    """`appkata --setup-stopped=<why>` with no AppKata running to hand the reason to: the one that
    waited for the setup has quit (a Quit that waited for it goes when the setup's process ends, which
    on Windows is before this start gets here). The reason is kept in AppKata's record, beside the
    setup, for the next start to say once, and no window opens: this start was a first start, and
    opened a whole AppKata to say it, after the user had confirmed Quit (R2.11.5; CR1, #889).

    `running`: an AppKata accepted the hand-over and didn't answer it (single.hand_over), which is
    one in its last moments, quitting. The reason is kept the same way: that AppKata read nothing, the
    start took its message for delivered, and the reason was in no record (#845's review, U07-2). An
    AppKata that was only slow to answer says the reason itself when it gets to it, and the next
    opening of its window says it once more from the record: twice rather than never."""
    import logging
    from appkata_core.db import DB
    from appkata_core.install import setup_stopped_says
    from appkata_core.platform import data_dir
    from .backend import keep_setup_note
    os.makedirs(data_dir(), exist_ok=True)
    kept = keep_setup_note(DB(os.path.join(data_dir(), "appkata.db")), setup_stopped_says(why))
    logging.getLogger("appkata").warning("AppKata's setup installed nothing: %s. %s: %s", why,
                                         "The AppKata that is open didn't answer" if running else "No AppKata is open",
                                         "it is said at the next start" if kept else "AppKata has no record to keep it in")
    return 0


# ---------------------------------------------------------------- a start's last resort (R1.9; CR1, #946)
# How long a start may take, from before its hand-over until it is the first AppKata or has ended, before it is
# ended (last_resort). Well past all a hand-over's waits: 4.6 s for the first asking (single.hand_over), 5 s of
# asking again (single.ASK_AGAIN_S) and the last asking's own 1.6 s make 11.2 s; on Windows a busy pipe adds Qt's
# own 5 s to a connect (CR1, #939), which is 8.8 s for the first asking and 20.9 s with such a connect in the last
# asking too.
# The deadline is over more than the hand-over: the database's work is inside it too, where a start keeps a reason in
# AppKata's record (setup_stopped_unheard, starts_that_never_ended), each a transaction that waits up to SQLite's
# 5 s for another process's write to end. The sums above count none of it; one such wait fits beside the 20.9 s, and
# a start held longer by the database is ended like any other, its reason in its file for the next start.
LAST_RESORT_S = 30
# On Windows the process is ended this long after its deadline, which is when where it was is written.
_AFTER_THE_DUMP_S = 2
_TIMEOUT, _RAISED, _ENDED = "Timeout (", "Raised: ", "Ended by itself"      # how a start's file says the start ended
_STALE_S = 3 * LAST_RESORT_S        # a start's file with no end in it and this old: the start was ended from outside


def _terminate_after(seconds: float):
    """Windows: end this process `seconds` from now, with no code of Python's and no exit code of a
    DLL's run for it, and give back what calls that off. None where it couldn't be set up.

    It is a timer of Windows' own timer queue whose callback is `TerminateProcess` itself, called
    by a thread of the system's pool with the two arguments a timer's callback gets: what the timer
    was made with, which here is the handle that means "this process", and TRUE. So the deadline
    needs neither Python's lock nor any thread of Python's, which is the case it is for: a call of
    Qt's that never returns keeps the lock, and no Python runs. And the process ends as
    TerminateProcess ends one, with no DLL told: #845's first watchdog ended it by faulthandler's
    `_exit`, which on Windows runs the DLLs' exit code, where shiboken waits for Python's lock in a
    process whose other threads are already gone; the process stayed for good, a start with no
    window that `taskkill /F` couldn't end (CR1, #946; three of three on the Windows 10 VM).

    The exit code is what TerminateProcess is given, the callback's second argument: TRUE, a
    BOOLEAN, so 1 in its lowest byte, and the calling convention says nothing of the bytes above
    it. It is no fixed number, and never 0.

    None too for anything that goes wrong in setting it up (a name kernel32 hasn't, an argument
    ctypes won't take): last_resort calls this outside its own `try`s and says nothing stops a
    start, so an error here would have ended the start it is the deadline of (PR #970's review,
    P1-4). Nothing known raises one."""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateTimerQueueTimer.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                                   wintypes.DWORD, wintypes.DWORD, wintypes.ULONG]
        kernel32.CreateTimerQueueTimer.restype = wintypes.BOOL
        kernel32.DeleteTimerQueueTimer.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE]
        kernel32.DeleteTimerQueueTimer.restype = wintypes.BOOL
        WT_EXECUTEONLYONCE, WT_EXECUTEINTIMERTHREAD = 0x8, 0x20
        this_process = ctypes.c_void_p(-1)              # GetCurrentProcess()'s value, which needs no handle opened or closed
        timer = wintypes.HANDLE()
        if not kernel32.CreateTimerQueueTimer(ctypes.byref(timer), None, ctypes.cast(kernel32.TerminateProcess, ctypes.c_void_p),
                                              this_process, int(seconds * 1000), 0, WT_EXECUTEONLYONCE | WT_EXECUTEINTIMERTHREAD):
            return None
    except Exception:           # noqa: BLE001
        logging.getLogger("appkata").exception("making the timer that ends this start at its deadline")
        return None
    return lambda: kernel32.DeleteTimerQueueTimer(None, timer, None)


@contextlib.contextmanager
def last_resort(why: str, seconds: float | None = None):
    """A start ends by a deadline of its own, whatever holds it (R1.9; CR1, #946): what is done
    inside is over in `seconds` (LAST_RESORT_S), or the process is ended there. Every wait of a
    hand-over has its bound, and this is for what those don't reach and isn't known: a call of
    Qt's that never returns keeps Python's lock, so no Python runs on any thread to notice, which
    is how 12 starts stayed on the VM with no window (CR1, #932). So nothing of the deadline is
    Python's when it comes. On Linux it is faulthandler's watchdog, a thread of C's, which writes
    where every thread was and ends the process with exit code 1. On Windows faulthandler writes
    the same and ends nothing (its exit never ends there), and a timer of Windows' own ends the
    process a moment after (_terminate_after).

    A start that is ended so can say nothing by then, so it says it first: `why`, the reason
    AppKata's own setup gave it (`--setup-stopped`; "" for any other start), is the first line of a
    file of this start's own in the data folder, under a name no other start has. The file's next
    lines say how the start ended: where its threads were (faulthandler's, at the deadline), the
    error that came out of what was done inside, or that it ended by itself, after which it is
    removed. The next start reads what is left (ended_starts, starts_that_never_ended), so a
    reason isn't lost with the start that had it (R2.11.5).

    Nothing here stops a start: with no file (a full disk, a folder that can't be written) it goes
    on under its deadline alone, and with no deadline (Windows refusing the timer) it goes on as
    it did before there was one. Each is in the App log."""
    import logging
    from appkata_core.db import private_dir
    from appkata_core.platform import data_dir
    log = logging.getLogger("appkata")
    seconds = LAST_RESORT_S if seconds is None else seconds
    f = path = call_off = None
    try:
        private_dir(data_dir())
        fd, path = tempfile.mkstemp(prefix="start-", suffix=".hung", dir=data_dir())
        f = os.fdopen(fd, "w", encoding="utf-8")
        f.write(why + "\n")
        f.flush()
    except OSError as e:
        log.warning("this start keeps no file of its own while it hands over: %s", e)
    out = f
    try:
        if out is None:         # the watchdog needs a file to write to, whatever becomes of what it writes
            out = open(os.devnull, "w", encoding="utf-8")
        faulthandler.dump_traceback_later(seconds, exit=os.name != "nt", file=out)
    except (OSError, ValueError, RuntimeError) as e:
        log.warning("this start can't write where it is at its deadline%s: %s", "" if os.name == "nt" else ", and has none", e)
    if os.name == "nt":
        call_off = _terminate_after(seconds + _AFTER_THE_DUMP_S)
        if call_off is None:
            log.warning("this start has no deadline: Windows made no timer for it")
    ended = _ENDED
    try:
        yield
    except BaseException as e:
        if not isinstance(e, (SystemExit, GeneratorExit)):
            ended = _RAISED + "".join(traceback.format_exception_only(type(e), e)).strip()
        raise
    finally:
        faulthandler.cancel_dump_traceback_later()
        if call_off is not None:
            call_off()
        if out is not None and out is not f:
            out.close()
        if f is not None:
            with contextlib.suppress(OSError, ValueError):
                f.write(ended + "\n")
                f.close()
            if ended == _ENDED:
                with contextlib.suppress(OSError):      # one that can't be removed says it ended by itself, and is dropped later
                    os.remove(path)


def ended_starts(stale_s: float = _STALE_S) -> list[tuple[str, str, str]]:
    """What earlier starts left that didn't end by themselves (last_resort): for each, the setup's
    reason it had (or ""), how it ended, and its file, which the caller removes once it has kept
    the reason: removed first, a reason was lost when keeping it failed (#845's pass 6, P6-5).
    How it ended is where its threads were at its deadline, the error that came out of it, or ""
    for one that was ended from outside while it was at its hand-over: a file with nothing after
    the reason that is older than any start can be. A younger one is a start's that is at its
    hand-over now, and is left alone. A file that says its start ended by itself is one that
    couldn't be removed then, and is removed here and not reported: such a file was taken for a
    start killed at its hand-over, and its reason said a second time (P6-1).

    The data folder is read by its entries and not by a pattern: its path is the user's own
    choice, and one with a `[` in it matched nothing (P6-3)."""
    from appkata_core.platform import data_dir
    found = []
    try:
        entries = sorted(e.path for e in os.scandir(data_dir()) if e.name.startswith("start-") and e.name.endswith(".hung"))
    except OSError:
        return found
    for path in entries:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                why, _, how = f.read().partition("\n")
            how = how.strip()
            if how.endswith(_ENDED) and _TIMEOUT not in how and _RAISED not in how:
                os.remove(path)
            elif how or time.time() - os.path.getmtime(path) >= stale_s:
                found.append((why.strip(), how, path))
        except OSError:         # another start has it, or it is gone
            continue
    return found


def starts_that_never_ended(db=None) -> None:
    """Take up what earlier starts left that didn't end by themselves (ended_starts): the App log
    says how each ended, and the reason AppKata's own setup gave it is kept in AppKata's record
    for the window to say when it next opens, as setup_stopped_unheard keeps it. That start could
    do neither. Each file is removed once that is done, and whatever one of them raises is logged
    and is that file's alone: nothing here ends the start that runs it (#845's pass 6, P6-5).

    Who does it: the start that is the first AppKata, before its window opens; the running AppKata
    for a start it takes (from_other, with its own `db`); and the setup's own start that no AppKata
    took, before it keeps its own reason. A start that is taken leaves them to the AppKata that
    took it."""
    import logging
    from appkata_core.install import setup_reason_named, setup_stopped_says
    log = logging.getLogger("appkata")
    try:
        left = ended_starts()
    except Exception:           # noqa: BLE001
        log.exception("reading what earlier starts left")
        return
    for why, how, path in left:
        try:
            log.warning("a start of AppKata didn't end by itself: %s", how or "it was ended from outside, at its hand-over")
            # The file's first line is a setup's reason only where it has a reason's form (the option's own rule,
            # install.setup_reason): one this version doesn't know too. Any other first line is none: a start whose
            # reason never reached the file begins with what came after it (faulthandler's "Timeout (0:00:30)!"),
            # and the file is whatever is in the data folder. It was kept as a reason and said by the next window,
            # and written into the log as it came, of any length (#1107's review, P2-17)
            if why and not setup_reason_named(why):
                log.warning("that start's file begins with a line that is no setup's reason: nothing is kept of it")
            elif why:
                from appkata_core.db import DB
                from appkata_core.platform import data_dir
                from .backend import keep_setup_note
                kept = keep_setup_note(db or DB(os.path.join(data_dir(), "appkata.db")), setup_stopped_says(why))
                log.warning("AppKata's setup installed nothing: %s. The start that came to say so didn't end by itself: %s", why,
                            "it is said when the window next opens" if kept else "AppKata has no record to keep it in")
            os.remove(path)
        except Exception:       # noqa: BLE001
            log.exception("taking up what an earlier start left in %s", path)


def one_at_a_time(a, link: str):
    """R1.9, for every start but the tour's: hand this start over to the AppKata that is running.
    Its exit code when the start ends here, or None when it is the first AppKata, and opens. All
    of it under the start's own deadline (last_resort).

    Which start is the first is the data folder's lock (single.be_first), taken before anything
    is asked of the socket: the start that holds it is the one AppKata, and every other start
    hands over, however close the two were made (PR #970's review, P1-2). While another process
    holds it an AppKata is there, whatever its socket says: a start asks again until it is
    answered or the lock is its own."""
    import logging
    from appkata_core.install import setup_may_have_closed_appkata
    from .single import ASK_AGAIN_S, TAKEN, ask_again, be_first, hand_over, let_go, start_id
    msg = {"link": link, "tray": bool(a.tray), "setupStopped": a.setup_stopped or "", "start": start_id()}
    # The setup's own start with a reason of a setup that may have closed AppKata, a known one or one this version
    # doesn't know (install.setup_may_have_closed_appkata; CR1, #869): as a start of the user's below, it opens
    # AppKata when none is there, with its reason kept for the window to say.
    reopens = setup_may_have_closed_appkata(a.setup_stopped or "")
    with last_resort(a.setup_stopped or ""):
        first = be_first()
        if first is None:
            logging.getLogger("appkata").warning("no lock can be made in the data folder: the socket alone says whether an AppKata is there")
        handed = "" if first else hand_over(msg)
        there = handed or (first is False and "its lock is held")      # an AppKata is there
        if handed == TAKEN:     # ...which took up what earlier starts left as it took this one (from_other)
            return 0
        # The setup's own start, and no AppKata that took its reason: none is running, or one is and gave no
        # answer (it is in its last moments, or held). Kept for the next start either way (R2.11.5; U07-2),
        # after what earlier starts left: this start's reason is the later one.
        if a.setup_stopped and not reopens:
            try:
                starts_that_never_ended()
                return setup_stopped_unheard(a.setup_stopped, running=bool(there))
            finally:
                let_go()        # it opens no AppKata: the lock it kept the reason under is the next start's
        if there:
            # A start of the user's, and an AppKata that is there and didn't answer: it is in the last moment
            # of its quit, or held, or has the lock and doesn't listen yet. This start asks again for a few
            # seconds, and is the first AppKata once none is there. It ended here with nothing opened and
            # nothing said, to be made again (CR1, #913).
            handed = ask_again(msg)
            if handed == TAKEN:
                return 0
            if handed:          # still there, and silent: no second one beside it (R1.9)
                logging.getLogger("appkata").warning("an AppKata is running and didn't answer this start in %.0f s of asking: "
                                                     "not opening a second one", ASK_AGAIN_S)
                if reopens:     # ...and the setup's reason is kept for that one's next start, as any reason is (U07-2)
                    starts_that_never_ended()
                    return setup_stopped_unheard(a.setup_stopped, running=True)
                return 0
            logging.getLogger("appkata").info("the AppKata that didn't answer this start has gone: this one opens")
        starts_that_never_ended()       # the first AppKata: what earlier starts left is said as its window opens
        if reopens and not setup_closed_appkata(a.setup_stopped):
            let_go()            # a Quit the user confirmed waited for that setup: this start opens no AppKata
            return 0
    return None


def setup_closed_appkata(why: str) -> bool:
    """`appkata --setup-stopped=<why>` for a setup that may have closed AppKata before it stopped
    (install.setup_may_have_closed_appkata), with no AppKata running: whether this start opens AppKata. It
    does, as the AppKata the user had open before pressing Restart AppKata, and its window says the
    reason once, which is kept in AppKata's record for it as every reason with no window to be said
    in is (R2.11.5; CR1, #869). It doesn't when a Quit the user confirmed waited for that setup,
    which AppKata's record says (backend.quitConfirmed): the Quit is kept, the reason waits for the
    next start, and the note of the Quit is dropped, as every start drops it."""
    import logging
    from appkata_core.db import DB
    from appkata_core.install import setup_stopped_says
    from appkata_core.platform import data_dir
    from .backend import keep_setup_note, take_quit_waited
    os.makedirs(data_dir(), exist_ok=True)
    db = DB(os.path.join(data_dir(), "appkata.db"))
    kept = keep_setup_note(db, setup_stopped_says(why))
    quit_waited = take_quit_waited(db)
    logging.getLogger("appkata").warning(
        "AppKata's setup installed nothing: %s. No AppKata is open: %s%s", why,
        "a Quit waited for the setup, so this start opens none and it is said at the next start" if quit_waited
        else "this start opens one, and its window says so",
        "" if kept else " (AppKata has no record to keep it in)")
    return not quit_waited


def quit_kept_over_update() -> bool:
    """`appkata --after-update`, as AppKata's own setup starts the version it has installed
    (appkata.iss, [Run], with /RELAUNCH=1): whether this start ends here, opening nothing. It does when
    a Quit the user confirmed waited for that setup, which AppKata's record says (backend.quitConfirmed):
    the setup went on to close that AppKata and install, and its relaunch opened AppKata again after the
    user's last word was Quit (R2.11.5; CR1, #882). The note is for this start alone, and is dropped."""
    import logging
    from appkata_core.db import DB
    from appkata_core.platform import data_dir
    from .backend import take_quit_waited
    os.makedirs(data_dir(), exist_ok=True)
    if not take_quit_waited(DB(os.path.join(data_dir(), "appkata.db"))):
        return False
    logging.getLogger("appkata").info("AppKata's setup installed this version after a Quit that waited for it: not opening")
    return True


def notice_body(text: str, os_name: str | None = None) -> str:
    """A desktop notification's body as the system is given it, so that its words are drawn as text. On Linux
    the body goes to the desktop's notification server unchanged, and a server that reads body markup (GNOME
    Shell, KDE, dunst) takes `<b>`, `<i>`, `<u>` and `<a href>` in it as markup: the body carries apps' names and
    a review's first line, a Trust file's words, so a note of `<a href="…">Update now</a>` drew as a link in a
    notice that says a trusted reviewer warns (#1107's review, P3-30). `&`, `<` and `>` are written as that
    markup writes the characters themselves. Windows and macOS draw the body as text: it goes as it is. The
    title is plain text by the notifications' own rule, and goes as it is everywhere. A server with no body
    markup draws the three characters' written forms: rare in an app's name, and text either way."""
    from appkata_core.platform import OS
    if (OS if os_name is None else os_name) != "linux":
        return text
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_tray(app, backend, icon, show_window, request_quit):
    """The tray icon with its menu (R1.7.2), shown and wired to the backend. `request_quit` is the
    window's Quit, which asks while something installs (R1.7.3). A function of its own, as from_other
    is, so that a test has the wiring itself and not its text in main() (#845's review, U04b2-9)."""
    from PySide6.QtWidgets import QMenu, QSystemTrayIcon
    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip("AppKata")
    menu = QMenu()
    upd = menu.addAction("")
    upd.triggered.connect(lambda: show_window("apps"))
    menu.addAction("Open AppKata").triggered.connect(lambda: show_window())
    menu.addAction("Check for updates").triggered.connect(backend.sync)
    menu.addSeparator()
    menu.addAction("Quit AppKata").triggered.connect(lambda: request_quit())

    def refresh_tray() -> None:
        n = backend.updateCount
        upd.setText(f"{n} update{'s' if n != 1 else ''} available" if n else "No updates")
        upd.setEnabled(bool(n))
    backend.changed.connect(refresh_tray)
    refresh_tray()
    tray.setContextMenu(menu)
    tray.menu = menu            # the icon doesn't own its menu: it lives as long as the icon does
    tray.activated.connect(lambda reason: show_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    backend.notify.connect(lambda title, text: tray.showMessage(title, notice_body(text), icon))
    tray.messageClicked.connect(lambda: show_window("apps"))
    tray.show()
    # a Quit that waits for an install closes the window and the tray icon with it: the icon stayed, with
    # its Open AppKata, on an AppKata that takes nothing on and is about to go (R1.7.3; #845's review, U01-1)
    backend.hideWindow.connect(tray.hide)
    backend.showWindow.connect(tray.show)       # ...and is back when that Quit is cancelled (Keep AppKata open; CR1, #883)
    return tray


# Qt's own names for a backend the user chose: where either is in the environment, the choice is the user's.
BACKEND_NAMED_BY = ("QT_QUICK_BACKEND", "QMLSCENE_DEVICE")


def draws_in_software(tour: bool, env=None) -> bool:
    """Whether this start draws with Qt Quick's software backend: only the tour does, as ever, unless
    the environment names a backend (`QT_QUICK_BACKEND`, or Qt's older `QMLSCENE_DEVICE`). Every
    other start, on every system, draws with the graphics card's backend, Qt's default (R15.13), or
    the one the environment names.

    On the Windows 10 VM AppKata crashed in Qt Quick's batch renderer as an install started (CR1,
    #933), and with the software backend, which has no such renderer, it didn't, so U56 drew every
    Windows start in software. What sets it off is Qt's: a Text whose glyphs are drawn again keeps
    its glyph nodes to use them again, and they are left in the renderer's batches in a state it
    can't use (draw_text_natively has the two faults). With native text on Qt 6.12.1 neither
    reaches a start (U64, #1023): on the VM, from sources, 25 busy changes and a whole README's
    scroll with no crash, at 43 frames a second, where curve text (U60) drew 17 to 23 and the
    software backend 28, all the screen capture that counted them could see (PR #1022's VM run)."""
    env = os.environ if env is None else env
    return tour and not any(name in env for name in BACKEND_NAMED_BY)


def draw_text_natively() -> None:
    """Ask Qt to draw every Text natively (its native text rendering: the glyphs the system's own
    rasterizer makes, in a texture), in every start, the tour's too (R5.2.2). Before the first
    window is made, and for this process alone.

    Qt 6.12 keeps a Text's glyph nodes when its glyphs are laid out again (the text, its color or
    its width changed, or a text of more than 10,000 characters moved: App Detail's README, when
    the row above it appears as an install starts, and at every step of a scroll), and uses them
    again. Each kept node is first emptied where it is, still in the scene graph and in the
    renderer's batch (`QSGInternalTextNode::recycle`), and two things go wrong for the batch renderer:

    - a distance-field glyph node's material is deleted and the node still points at it, so the
      next node of that Text to be given its new material is compared with a deleted one
      (`Batch::isMaterialCompatible`): a pure virtual call on Windows, which ends the process
      (CR1, #933). Qt 6.12.0 and 6.12.1, the default text rendering, which is why it isn't used;
    - its place in the renderer (its matrix) is forgotten and, where the Text became a batch root,
      never set again: an access violation as its bounds are worked out. Qt 6.12.0, the default
      and the native text rendering; 6.12.1, the version AppKata carries, has the fix (#1023).

    A native glyph node keeps its material when it is used again, so the first fault doesn't reach
    it, and on 6.12.1 the second doesn't either. Qt draws color fonts (emoji) and bitmap fonts
    natively whatever is asked, so native is also the one rendering every glyph is drawn in.

    The software backend, the tour's, has no batch renderer, so neither fault reaches it, but the
    setting is the layout's too: a Text takes its rendering from it whatever the backend, and lays
    its text out with Qt's design metrics for every rendering but native (qquicktext.cpp). On
    Windows those give other glyph advances than the whole-pixel ones native text has, so a tour
    that left Qt's default measured, in its screenshots and its layout check (R5.2.1), text laid
    out as no user's window lays it (PR #1040's review, P1-6). So the tour asks for native text as
    well.

    U60 (PR #1022) drew text as curves instead, which hold on 6.12.0 too, but on the Windows VM a
    long README then scrolled at 17 to 23 frames a second and Markdown's code in Courier New broke
    up; from sources on 6.12.1, native text held through 25 busy changes and a whole README's
    scroll, at 43 frames a second (#1023)."""
    from PySide6.QtQuick import QQuickWindow
    QQuickWindow.setTextRenderType(QQuickWindow.TextRenderType.NativeTextRendering)


def draw_in_software(tour: bool, env=None) -> bool:
    """Choose Qt Quick's software backend where this start draws with it (draws_in_software), and
    say whether it was chosen; every start, the tour's too, draws its text natively
    (draw_text_natively), and so lays it out alike. Before the first window is made.

    The choice is made in Qt, for this process alone, and nothing is written to the environment.
    It was `QT_QUICK_BACKEND=software` in AppKata's own environment, which every app AppKata
    starts is given: a Qt Quick app opened from AppKata on Windows drew in software too, slower
    and with the parts that need the graphics card blank, while the same app from the Start menu
    was fine (PR #970's review, P2-3). Qt takes what is set here over the environment's names,
    so it is set only where neither is there."""
    draw_text_natively()
    if not draws_in_software(tour, env):
        return False
    from PySide6.QtQuick import QQuickWindow
    QQuickWindow.setSceneGraphBackend("software")
    return True


def _attach_console() -> bool:
    import ctypes
    return bool(ctypes.windll.kernel32.AttachConsole(-1))        # ATTACH_PARENT_PROCESS


def _c_stderr_to_console() -> bool:
    """Open the console as the C runtime's own standard error, unbuffered: `freopen("CONOUT$", "w",
    stderr)` in the runtime Qt and Python share (ucrtbase). A windowed program starts with a
    standard error that is no file at all, and Python's `sys.stderr` is another object."""
    import ctypes
    ucrt = ctypes.CDLL("ucrtbase")
    ucrt.__acrt_iob_func.argtypes, ucrt.__acrt_iob_func.restype = [ctypes.c_uint], ctypes.c_void_p
    ucrt.freopen.argtypes, ucrt.freopen.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p], ctypes.c_void_p
    ucrt.setvbuf.argtypes, ucrt.setvbuf.restype = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_size_t], ctypes.c_int
    c_stderr = ucrt.__acrt_iob_func(2)
    if not ucrt.freopen(b"CONOUT$", b"w", c_stderr):
        return False
    ucrt.setvbuf(c_stderr, None, 4, 0)          # _IONBF: a line is on the console when it is written
    return True


def use_the_console(attach=_attach_console, c_stderr_to_console=_c_stderr_to_console, opens=open) -> str:
    """Windows, at the very start: give the windowed `appkata.exe`, which starts with no output of
    its own, the console it was started from, for each of its two outputs that is none. Says what
    it did, for a test: "" when nothing was to do.

    - An output the start was given (`> file`, `2> file`, `Start-Process -RedirectStandard...`)
      stays what it was given. Both were replaced by the console whenever standard output was
      none, so with `2> file` everything after Qt's first line left the file for the console
      (PR #970's VM run 4).
    - Where standard error is none, the console is put on Python's `sys.stderr` and on the C
      runtime's, which is where Qt's own handler writes what Qt says before AppKata's handler is
      in (R14.2). Only Python's was: Qt saw a console, wrote to a standard error that was no
      file, and the line was lost, on the console of all places (CR1, #1007; `-style=nosuch`
      from cmd).
    - Qt's own handler writes to standard error only where it sees a console, and otherwise to
      the debugger output, whatever standard error is. So where this start has a standard error
      (the console's, or one it was given) Qt is told to use it (`QT_FORCE_STDERR_LOGGING`, this
      process's own: platform.set_own): a start with both outputs given and no console had its
      first line in the debugger output and the rest in the file.

    Nothing here stops a start: with no console to attach to, or a C runtime that won't reopen
    its standard error, the start goes on as it was."""
    from appkata_core.platform import set_own
    did = []
    if sys.stdout is None or sys.stderr is None:
        try:
            attached = attach()
        except Exception:       # noqa: BLE001
            attached = False
        if attached:
            if sys.stdout is None:
                sys.stdout = opens("CONOUT$", "w")
                did.append("stdout")
            if sys.stderr is None:
                sys.stderr = opens("CONOUT$", "w")
                did.append("stderr")
                try:
                    if c_stderr_to_console():
                        did.append("the C runtime's stderr")
                except Exception:       # noqa: BLE001
                    pass
    if sys.stderr is not None:
        set_own("QT_FORCE_STDERR_LOGGING", "1", unless_set=True)
        did.append("Qt told")
    return ", ".join(did)


def names_a_style(qt_args: list[str]) -> bool:
    """Whether the arguments left to Qt name a style (`-style=fusion`, `-style fusion`; Qt takes
    two dashes as one)."""
    return any(arg.lstrip("-") == "style" or arg.lstrip("-").startswith("style=") for arg in qt_args if arg.startswith("-"))


def basic_style(qt_args: list[str], env=None) -> bool:
    """Choose Qt Quick Controls' Basic style, which AppKata's own controls are drawn for, unless the
    user named one (`QT_QUICK_CONTROLS_STYLE`, or Qt's `-style`), and say whether it was chosen.
    Before any QML is loaded.

    In Qt, for this process alone, as the backend is (draw_in_software). It was
    `QT_QUICK_CONTROLS_STYLE=Basic` in AppKata's own environment, which every app AppKata starts
    was given: a Qt Quick Controls app that names no style in its code drew in Basic when opened
    from AppKata, and in its platform's style from the app menu (CR1, #982, #634). What is set
    here wins over the environment and the argument in Qt, so it is set only where neither is."""
    env = os.environ if env is None else env
    if "QT_QUICK_CONTROLS_STYLE" in env or names_a_style(qt_args):
        return False
    from PySide6.QtQuickControls2 import QQuickStyle
    QQuickStyle.setStyle("Basic")
    return True


QT_CACHE = "qt-cache"       # Qt's own caches, in the data folder (packaging/windows/appkata.iss removes it by this name)


def qt_cache_in_the_data_folder() -> str:
    """Have Qt keep its caches in AppKata's data folder, under `qt-cache`, and return that folder. Before the
    application is made.

    Qt wrote its QML cache and its graphics pipeline cache to its own place for an application of this name
    (`%LOCALAPPDATA%\\AppKata\\AppKata\\cache` on Windows, `~/.cache/AppKata/AppKata` on Linux), wherever the data folder is: an AppKata given `--data-dir`
    (or `APPKATA_DATA`) made the default data folder all the same, to hold a cache, and AppKata's uninstaller
    left the folder behind (CR1 #1026; #1022's VM run). Qt has no one setting for the place, so each cache is
    told its own: the QML cache its folder, and the pipeline cache its file, which is read only once there is one
    (Qt warns of a file to load that isn't there). They are settings of this process's own, written as each is
    (set_own), so no program AppKata starts is given them, and one the user set stays the user's.

    Qt's shader caches of its own making are turned off besides (`QT_DISABLE_SHADER_DISK_CACHE`): they have no
    setting for their place. Qt Quick keeps a pipeline cache by itself, beside the file named here, in
    `qtpipelinecache-<abi>` under its own cache place, and makes that folder just to look for a file to read
    whenever none is named (qsgrhisupport.cpp, automaticPipelineCacheDir; Qt 6.12.1). With the file to save named
    and none yet to read, every start made the folder, empty, in the place this function is there to keep Qt out
    of, with `--data-dir` too (#1042's Windows VM run, item 3; a first start on Linux did the same). The setting
    turns off that cache, and the one Qt's OpenGL programs have in the same place, and leaves the file named here
    in use: Qt collects for a named file whatever the setting says.

    There may never be a file. Qt writes one at the window's end only when it has something to keep, which on
    Windows it has not: Direct3D's cache holds the shaders Qt compiled from source while it ran, and Qt Quick's own
    come compiled (qrhid3d11.cpp, compileHlslShaderSource). AppKata draws with no shader of its own, so there
    `pipeline.bin` isn't written, and that is no fault."""
    from appkata_core.platform import data_dir, set_own
    folder = os.path.join(data_dir(), QT_CACHE)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:             # a data folder that can't be written: Qt keeps its own place, as before
        return ""
    set_own("QML_DISK_CACHE_PATH", os.path.join(folder, "qml"), unless_set=True)
    pipeline = os.path.join(folder, "pipeline.bin")
    set_own("QSG_RHI_PIPELINE_CACHE_SAVE", pipeline, unless_set=True)
    if os.path.isfile(pipeline):
        set_own("QSG_RHI_PIPELINE_CACHE_LOAD", pipeline, unless_set=True)
    set_own("QT_DISABLE_SHADER_DISK_CACHE", "1", unless_set=True)
    return folder


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        use_the_console()
    a, qt_args = arguments(sys.argv[1:] if argv is None else list(argv))
    from appkata_core.platform import set_own, start_programs_as_the_users
    start_programs_as_the_users()       # before anything is started: every program, a command run to its end too (R1.3)
    if a.data_dir:              # this process's own, as each name set here is: no app it starts is given it (platform.child_env)
        set_own("APPKATA_DATA", os.path.abspath(a.data_dir))

    if a.install_self:          # before the one-AppKata hand-off (R1.9): it never reaches a running AppKata
        return install_self()

    if a.tour and os.name != "nt":
        set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)
    # Before Qt is: its caches are AppKata's data, where the data folder is, on every system (R1.8). It was Windows'
    # alone, and on Linux Qt kept its compiled QML in `~/.cache/AppKata/AppKata`, with `--data-dir` too (#1042's
    # review, the question P1-205, answered A).
    qt_cache_in_the_data_folder()
    basic_style(qt_args)        # in Qt, never in the environment

    from PySide6.QtCore import QMetaObject, Q_ARG, QTimer, QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from PySide6 import QtQuick  # noqa: F401  (registers QQuickWindow for rootObjects())
    draw_in_software(bool(a.tour))          # in Qt, never in the environment: that is every started app's too

    from .backend import Backend
    from appkata_core import applog
    import logging
    applog.setup()
    from PySide6.QtCore import QtMsgType
    qtlog = logging.getLogger("appkata.qt")
    levels = {QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.INFO, QtMsgType.QtWarningMsg: logging.WARNING,
              QtMsgType.QtCriticalMsg: logging.ERROR, QtMsgType.QtFatalMsg: logging.CRITICAL}

    def qt_messages(mode, context, message):        # Qt and QML warnings go to the App log (R14.2), the platform plugin's too
        # Each at its own level, and the App log's level (R14.6, applog.set_level) decides what is kept: Qt's debug
        # lines only at Debug (`QSG_INFO=1`'s, a QML `console.log`), asked of the logger at each message, so a change
        # in Settings holds from the next one. They go to the App log alone, never to stderr.
        qtlog.log(levels.get(mode, logging.INFO), "%s", message)
        if mode != QtMsgType.QtDebugMsg:
            print(message, file=sys.stderr)

    if os.name == "nt":
        import ctypes
        from appkata_core.platform import use_system_certificates
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AppKata.AppKata")    # R15.14
        use_system_certificates()
    if a.after_update and not a.tour and quit_kept_over_update():       # a confirmed Quit wins over the setup's relaunch (R2.11.5)
        return 0
    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("AppKata")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("AppKata")
    app.setDesktopFileName("appkata")
    icon = QIcon(os.path.join(QML_DIR, "assets", "appkata.svg"))
    app.setWindowIcon(icon)
    app.setQuitOnLastWindowClosed(False)            # closing the window leaves AppKata in the tray (R1.7.1)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    from appkata_core.desktop import parse_link
    link = parse_link(a.link)
    server = None
    if not a.tour:          # one AppKata at a time (R1.9)
        from .single import listen
        ended = one_at_a_time(a, link)
        if ended is not None:
            return ended
    # The one AppKata from here on, and only now is the level Settings stores set, before this start's own first line
    # (R14.6.2). A start that hands over reads no setting: it writes at Info, the few lines it has. Every start read
    # the settings file before it asked who is there, and on Windows a file that is open for reading can't be
    # replaced, which is how the running AppKata saves a setting: a link opened, or the Start menu's entry clicked
    # again, at that moment lost the save (#1079's review, P1-1). The file alone is read, which needs no database
    # and no Backend, whose own read says what the file has wrong.
    from . import prefs
    applog.set_level(prefs.load(say=False).get("appLogLevel"))
    applog.started()        # a start that handed over, or ended, has said nothing of starting (R14.2)
    # Qt's messages come to Python only from here on, once every hand-over of this start is over, and the handler
    # stays for the process's life: it is installed once and never taken out. A hand-over is made with none in
    # Python (single.hand_over has why, CR1 #932), and it was installed before them and taken out around each
    # one, which is no safe thing to do in PySide6 (6.12): a thread of Qt's that is on its way into the handler,
    # waiting for Python's lock, calls the one PySide has just forgotten when it gets the lock, and the process
    # ends with a segmentation fault (PR #970's round 3; CI's tier 1 met it, in a start it measures). So what Qt
    # says while QApplication is made and the start asks who is there goes where Qt writes with no handler, and
    # never to the App log (R14.2). On Linux that is stderr. On Windows it is the start's standard error where it
    # has one, the console it was started from or a file it was given (use_the_console), and for the windowed
    # appkata.exe started with neither (Explorer, the Start menu) the debugger output alone (OutputDebugString,
    # what DebugView shows; PR #970's VM run 3, finding 3: `-style=nosuch`, which QApplication warns of as it is made).
    from .single import install_message_handler
    install_message_handler(qt_messages)        # through single, which refuses a hand-over from here on (CR1, #993)
    if not a.tour:
        server = listen()
        if not server.listening:        # no later start could reach this AppKata, and it would never know
            logging.getLogger("appkata").error("this start can't listen for the starts after it (%s): it ends", server.server.errorString())
            return 1

    backend = Backend(heal=not a.tour)
    engine = window_engine(backend, a.theme or "", bool(a.tour))
    engine.load(QUrl.fromLocalFile(os.path.join(QML_DIR, "Main.qml")))
    if not engine.rootObjects():
        return 1
    win = engine.rootObjects()[0]
    frame = None
    if os.name == "nt" and not a.tour:          # R15.13
        try:
            from .winframe import WinFrame
            frame = WinFrame(win)
            app.installNativeEventFilter(frame)
        except Exception:       # noqa: BLE001  (a plain frameless window still works)
            logging.getLogger("appkata").exception("window frame")
    win.setProperty("windowButtons", os.name == "nt")

    def show_window(view: str = "") -> None:
        if view:
            win.setProperty("view", view)
        win.show(); win.raise_(); win.requestActivate()

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable() and not a.tour:
        tray = make_tray(app, backend, icon, show_window, lambda: QMetaObject.invokeMethod(win, "requestQuit"))
    else:
        app.setQuitOnLastWindowClosed(True)          # no tray: closing the window quits
    win.setProperty("hasTray", tray is not None)

    def closing() -> None:      # every quit: an install that can't be stopped ends first, with the window closed (R1.7.3)
        win.hide()
        if tray is not None:
            tray.hide()
        backend.finish_installs()
    app.aboutToQuit.connect(closing)

    if a.tour:
        from .tour import Tour
        tour = Tour(win, backend, a.tour, only=a.tour_only)
        tour.start()
    elif a.tray and tray is not None:
        win.hide()
    else:
        show_window()
    def open_link(url: str) -> None:
        QTimer.singleShot(400, lambda: QMetaObject.invokeMethod(win, "openDeepLink", Q_ARG("QVariant", url)))
    if link:
        open_link(link)
    say_log_not_written(applog.unwritable(), a.tour, backend._toast.emit, QTimer.singleShot)
    if server is not None:
        server.received.connect(lambda msg: from_other(msg, backend, show_window, open_link))     # a second start (R1.9)
    return app.exec()


def window_engine(backend, theme: str = "", tour: bool = False):
    """The QML engine the window is loaded into: behind the window's wall before anything is loaded (wall.put_up:
    every network request of the window's drawing is refused, R5.2.3), with the names the window's QML reads.
    main() loads Main.qml into it; it is a function of its own so that a test loads the window's items into the
    same engine and holds the wall there."""
    from PySide6.QtQml import QQmlApplicationEngine
    from . import wall
    engine = QQmlApplicationEngine()
    wall.put_up(engine)
    ctx = engine.rootContext()
    ctx.setContextProperty("backend", backend)
    ctx.setContextProperty("appVersion", __version__)
    ctx.setContextProperty("themeOverride", theme)
    ctx.setContextProperty("tourMode", tour)
    ctx.setContextProperty("platformOs", sys.platform)
    return engine


def say_log_not_written(why: str, tour, say, later) -> bool:
    """The one thing the App log can't say itself: that it can't be written, and why (R14.4; CR1, #886).
    Said once a start, as a message in the window, in R14.4's words, and not on the tour, whose
    screenshots are of AppKata as it is with nothing wrong. `why` is applog.unwritable()'s answer at
    the start, "" for a log that can be written. `say` shows a message (the window's toast) and
    `later(ms, call)` runs a call once the window has had its first moments (QTimer.singleShot):
    a message said before the window is there is seen by nobody. Returns whether one is to be said.

    It was two lines of main(), which no test starts: their test searched app.py's text for the
    line (PR #1085's review, P1-6)."""
    if tour or not why:
        return False
    later(1500, lambda: say("error", f"App log not written: {why}"))
    return True


def install_self() -> int:
    """`appkata --install-self`: what Install does in the first-start dialog, without asking."""
    from appkata_core import selfinstall
    from appkata_core.db import DB
    from appkata_core.install import Portable
    from appkata_core.platform import data_dir
    from . import prefs as prefs_mod
    if not selfinstall.running_appimage():
        print("appkata: --install-self works only when running as an AppImage", file=sys.stderr)
        return 1
    p = prefs_mod.load()
    root = Portable(folder=p.get("installDir") or "").root
    os.makedirs(data_dir(), exist_ok=True)
    try:
        rec = selfinstall.install_self(DB(os.path.join(data_dir(), "appkata.db")), root)
    except OSError as e:
        print(f"appkata: couldn't install AppKata: {e}", file=sys.stderr)
        return 1
    print(rec["exec"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
