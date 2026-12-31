"""One AppKata at a time (R1.9): the first start on a data folder takes its lock and keeps it for
its life, and a second start hands its arguments to that AppKata over a per-user local socket, is
answered, then exits."""

from __future__ import annotations

import collections
import getpass
import hashlib
import json
import os
import time

from PySide6.QtCore import QObject, Signal, qInstallMessageHandler
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from appkata_core.db import private_dir
from appkata_core.platform import data_dir, hold_lock, release_lock


def _user() -> str:
    """Who the socket is for: the user's name, or the system's number for the user where it has no
    name for it. getpass reads the environment, then the password database, and raises when neither
    has the user: a container run as a bare uid, with no entry and no USER or LOGNAME, which is how
    some containers and service accounts run AppKata (CI ran the tests so, until tier 1's container
    gave its user an entry: scripts/lib-tier1.sh). Every start but the tour's asks for the socket's
    name before anything else,
    so there AppKata ended at every start with Python's own error and no window (a KeyError; an
    OSError since Python 3.13; an ImportError where there is no password database). The number is
    as much one user's as the name is. Where there is neither (Windows with no USERNAME), the data
    folder, which is the user's own, still tells one user's AppKata from another's."""
    try:
        return getpass.getuser()
    except (KeyError, OSError, ImportError):
        return f"uid {os.getuid()}" if hasattr(os, "getuid") else ""


def server_name() -> str:
    """Per user and per data folder, so test and demo copies run side by side."""
    key = f"{_user()}|{data_dir()}".encode()
    return "appkata-" + hashlib.sha1(key).hexdigest()[:12]


# ---------------------------------------------------------------- which start is the first (R1.9)
_first: tuple[str, int] | None = None       # the lock this process holds: its file, and the open file the lock is on


def be_first() -> bool | None:
    """Make this process the one AppKata of its data folder, and say whether it is: True when it
    holds the folder's lock (now, or since an earlier call), False when another process does, and
    None when no lock can be made there (a folder that can't be written, a file system without
    locks), which is logged by the caller and leaves the socket as the only word on who is there.

    The lock is what makes "none is there" and "I am the first" one step. The socket alone never
    did: two starts that both found nobody listening both listened. On Linux the second removed
    the first one's socket file and took every later hand-over, the first running on unreachable;
    on Windows both served the one pipe, and each hand-over went to whichever Windows picked
    (PR #970's review, P1-2; on the Windows VM two starts 16 to 48 ms apart left two AppKatas
    running 14 times of 50). And a socket says less than who is there: one that is full, or closed
    a moment before its process ends, is an AppKata still (P1-1).

    It is the system's lock on `appkata.lock` in the data folder, on a file this process keeps open
    (platform.hold_lock: `flock`; on Windows a lock on one byte far past the file's end, on a handle
    for reading, so that the file stays anyone's to read and to copy). The system lets it go when the process
    ends, however it ends, and never before: a start that can't take it is beside a live process
    every time, and one that can is beside none. So what the file holds, or that it is there,
    says nothing, and it is never removed: removing it would let a start lock a new file of that
    name beside the holder of the old one.

    It was Qt's lock file (QLockFile), which says who holds it by what the holder wrote in the
    file, and is taken over only when Qt can tell from that text that the process is gone. A file
    that names another computer (a data folder copied or restored while AppKata ran, which a
    session's end leaves there), or that holds nothing, was never taken over: every start then
    asked for 5 s and opened nothing, with a line in the App log its only word, until the user
    removed the file (PR #970's review, P2-1)."""
    global _first
    path = os.path.join(data_dir(), "appkata.lock")
    if _first is not None:
        if _first[0] == path:
            return True
        let_go()                # another data folder's (a test's): one process is one folder's AppKata
    try:
        private_dir(data_dir())
    except OSError:
        return None
    got, fd = hold_lock(path)
    if got:
        _first = (path, fd)
    return got


def let_go() -> None:
    """Give the data folder's lock back before the process ends: a start that held it to keep
    something and opens no AppKata (app.py, the setup's own start). The file stays (be_first).
    Unlocked, then closed (platform.release_lock): the next start may be made at once, and is to
    find the lock free. An AppKata that quits gives nothing back by hand: its lock is its
    process's to the end (R1.9), so that no start opens beside a process that is still ending."""
    global _first
    if _first is not None:
        fd, _first = _first[1], None
        release_lock(fd)


# ---------------------------------------------------------------- Qt's messages in Python, and the hand-overs they must not meet
_handler = None         # the handler in Python for Qt's messages that this process installed (install_message_handler)


def install_message_handler(handler) -> None:
    """Install the process's one handler in Python for Qt's messages (app.py's, R14.2): once, for
    the process's life, and after its last hand-over. The one place the source installs one, so
    that hand_over knows of it.

    A second one is refused: installing another, or none, makes PySide forget the first while a
    thread of Qt's may be on its way into it, and the process ends with a segmentation fault
    (hand_over has it; PR #970's round 3)."""
    global _handler
    if _handler is not None:
        raise RuntimeError("Qt's message handler is installed already: one is installed, once, and never replaced or taken out")
    _handler = handler
    qInstallMessageHandler(handler)


# What a hand-over came to (hand_over): the running AppKata answered that it took the message, or
# one is there and never answered (it accepted the connection, or its socket takes no more). "" when
# no AppKata is there at all.
TAKEN, UNANSWERED = "taken", "unanswered"
_ANSWER = b"taken\n"


def hand_over(msg: dict, timeout_ms: int = 800, answer_ms: int = 3000) -> str:
    """Hand a start's message to the running AppKata. TAKEN when it answered that it took it, which
    it does once it has acted on it (Server): this start should exit. "" when none is running, and
    this start is the first. UNANSWERED when one accepted the connection and gave no answer in
    `answer_ms`: it is there, so this start is no first start, and whether the message was acted on
    isn't known. An AppKata accepts connections until its process ends, which is a moment after its
    event loop has made its last round, and a message written in that moment is read by nobody.
    Measured at the socket, from the first hand-over that wasn't answered until no AppKata was
    there: 420 ms on the Windows 10 VM (one quit; #845's VM run of round 4), and on Linux 65 to
    100 ms in six of eight quits and more than a second in the other two (main() returns about
    20 ms after the last round, and the process ends when Python has).
    Written counted as taken, so the reason AppKata's own setup hands over (`--setup-stopped`) was
    lost there, in no record and no log, and the next start said the exit code's sentence in its
    place (#845's review, U07-2). An AppKata whose main thread is held for longer than `answer_ms`
    gives no answer either, and reads the message when it is free.

    UNANSWERED too when one is there and takes no connection: an AppKata that is held accepts none,
    and each one made meanwhile keeps a place of its socket's after its start has gone (50, Qt's
    `listenBacklog`: on Linux the listen backlog, on Windows the pipe's listening instances). Once
    they are taken a connect fails, and every failed connect was read as "none is there": about the
    eleventh start in the time an AppKata was held opened a second one beside it, on the same data
    folder (PR #970's review, P1-1; on the Windows VM with 50 connections on the pipe). So "" is
    said only of the two errors that mean nobody listens, no socket of that name or one nobody has
    open, and any other failure to connect is an AppKata that is there.

    A hand-over is made while Qt's messages go to no Python: the caller installs its handler for
    them (app.py, qt_messages; install_message_handler) only once its hand-overs are over, and
    one asked for after that is refused with a RuntimeError. Every call of QLocalSocket's
    holds Python's lock for as long as it takes (none of them releases it in PySide6 6.12, the three
    waits included: its typesystem releases it for QIODevice's and QAbstractSocket's waits, and
    QLocalSocket's own aren't among them), and a message handler in Python needs that lock on
    whichever thread Qt warns from. On Windows 12 of 13 of the setup's starts that met an AppKata
    in its last moment stayed for good, with no window and nothing logged: the main thread in a
    call of the socket's, and a thread of the system's pool, where Qt reads and writes the pipe,
    waiting for the lock in the handler (CR1, #932; that the call waited for that thread is how the
    two dumps read, without symbols). What Qt says meanwhile goes where Qt writes with no
    handler: stderr on Linux, and on Windows the debugger output or nowhere (R14.2).

    This function took the caller's handler out itself and put it back after, and that ended the
    process now and then: installing None (`qInstallMessageHandler`) makes PySide forget the
    handler at once, and a thread of Qt's that was already on its way into it, waiting for
    Python's lock, called what was no longer there when it got the lock (a segmentation fault, with
    nothing written; PR #970's round 3, met by CI's tier 1 in 2 to 4 of 60 starts that coverage.py
    measured, and every time when the thread waits as the handler goes). A handler in Python can't
    be taken out safely while any thread of Qt's may warn, so none is: it is installed late, once.

    Each wait this function makes has a bound, and the answer has one for all of it, however it
    comes: a wait for `answer_ms` after every byte had none, for an other end that sends and never
    ends its line. With both at their defaults that is 0.8 s to be connected, 0.8 s for the write
    and 3 s for the answer: 4.6 s.

    On Windows one wait is Qt's own, which `timeout_ms` doesn't reach: `connectToServer` connects
    there before it returns (qlocalsocket_win.cpp, Qt 6.10 and 6.12), and when the pipe is busy,
    which is every listening instance of the server's holding a connection nobody has read, it
    waits in `WaitNamedPipe` for up to 5 s, then tries once more, and only when an instance came
    free in that time. `waitForConnected` waits for nothing there and only says whether that
    connected. So a busy pipe has two outcomes: an instance came free, and the hand-over can take
    5 + 0.8 + 3 = 8.8 s; or none did, and it is UNANSWERED after those 5 s. It is rare, and it is
    Qt's wait: this text said every wait had a bound of this function's, which on Windows that one
    hasn't (#845's review, P6-4; CR1, #939)."""
    _before_the_handler()
    return _hand_over(msg, timeout_ms, answer_ms)       # the socket is gone when this returns: it is its own


def _before_the_handler() -> None:
    """Refuse a hand-over once this process has a handler in Python for Qt's messages. Safe for any
    caller, and not by its callers' order: hand_over took the handler out itself, which is the
    crash its docstring has, and since then only main()'s order kept a hand-over and the handler
    apart, with nothing to check it. A caller after the install (ask_again once the window is
    open, an action that asks the running AppKata something) would be #932's hang, with every
    test passing (CR1, #993)."""
    if _handler is not None:
        raise RuntimeError("hand-over refused: Qt's message handler in Python is installed (a start makes its hand-overs before "
                           "single.install_message_handler)")


# How a connect fails when no AppKata is there: no socket of that name, or one nobody listens on (a crash's).
_NOBODY_LISTENS = (QLocalSocket.LocalSocketError.ServerNotFoundError, QLocalSocket.LocalSocketError.ConnectionRefusedError)


def _hand_over(msg: dict, timeout_ms: int, answer_ms: int) -> str:
    sock = QLocalSocket()
    sock.connectToServer(server_name())
    if not sock.waitForConnected(timeout_ms):
        return "" if sock.error() in _NOBODY_LISTENS else UNANSWERED
    sock.write(json.dumps(msg).encode() + b"\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    answer, until = bytearray(), time.monotonic() + answer_ms / 1000
    while not answer.endswith(b"\n"):
        if not sock.bytesAvailable():
            left = int((until - time.monotonic()) * 1000)
            if left <= 0 or not sock.waitForReadyRead(left):        # never a wait of 0 or less: -1 is Qt's "for ever"
                break
        elif time.monotonic() > until:
            break
        answer.extend(bytes(sock.readAll()))
    sock.disconnectFromServer()
    return TAKEN if bytes(answer) == _ANSWER else UNANSWERED


# For how long a start of the user's that met an AppKata which didn't answer asks again (ask_again), and how
# long it waits between two askings.
ASK_AGAIN_S = 5.0
_ASK_EVERY_S = 0.25


def start_id() -> str:
    """A name for this start, which its message carries (`start`): the running AppKata acts once on a
    start's message, however often the start asks (Server)."""
    return f"{os.getpid()}-{time.time_ns()}"


def ask_again(msg: dict, seconds: float | None = None) -> str:
    """Hand the same message over again, for `seconds` (ASK_AGAIN_S), after a hand-over that wasn't
    taken while an AppKata is there, and say what it came to as hand_over does: TAKEN once the
    AppKata answers, "" once none is there, and UNANSWERED when one is still there and silent at
    the end.

    "None is there" is the data folder's lock, which this start then holds (be_first): it is the
    first AppKata from that moment, and no other start that asks meanwhile is. The socket's word
    for it counts only where no lock can be made.

    An AppKata that doesn't answer is in one of two states. In the last moment of its quit it reads
    nothing any more and is gone within a second or so (hand_over has the measurements): the start
    that met it then ended with nothing opened, said nothing outside the App log, and had to be made
    again by the user. Or its main thread is held for longer than the first wait, and it answers
    when it is free (CR1, #913, the owner's decision B). So the start asks until one of the two is
    over, and only an AppKata that is there and silent after all that is left as it is, with no
    second one beside it (R1.9).

    Each asking is a new connection, and an AppKata that was held reads them all when it is free:
    the message's `start` (start_id) lets it act on the first and only answer the rest. Each wait is
    short, so that a quitting AppKata's end is seen soon after it."""
    _before_the_handler()       # at once, and not only when an asking is made: the lock may be this start's first
    until = time.monotonic() + (ASK_AGAIN_S if seconds is None else seconds)
    while True:
        left = until - time.monotonic()
        if left <= 0:
            return UNANSWERED
        time.sleep(min(_ASK_EVERY_S, left))
        first = be_first()
        if first:
            return ""
        came = hand_over(msg, timeout_ms=300, answer_ms=max(1, int(min(1.0, until - time.monotonic()) * 1000)))
        if came == TAKEN or (came == "" and first is None):
            return came


class Server(QObject):
    received = Signal(dict)

    def __init__(self):
        super().__init__()
        # the starts whose message was acted on (its `start`): one that asks again (ask_again) is answered and
        # not acted on twice. The last few are all that can still be asking.
        self._acted = collections.deque(maxlen=64)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        # Only the process that holds the data folder's lock listens, or one that could make no lock: never one
        # beside the first AppKata. Its removal of "a stale socket from a crash" took the first one's live socket
        # on Linux, where Qt's listen replaces the socket's file besides, and on Windows a pipe's name is served
        # by as many as listen on it (P1-2). False: the caller ends (app.py), since no start could reach it.
        self.listening = False
        if be_first() is not False:
            QLocalServer.removeServer(server_name())        # a stale socket from a crash
            self.listening = self.server.listen(server_name())
        self.server.newConnection.connect(self._accept)

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            buf = bytearray()

            def read(sock=sock, buf=buf):
                buf.extend(bytes(sock.readAll()))
                if buf.endswith(b"\n"):
                    try:
                        msg = json.loads(buf.decode())
                    except ValueError:
                        msg = None
                    if isinstance(msg, dict):
                        start = msg.pop("start", None)
                        if start is None or start not in self._acted:
                            self.received.emit(msg)     # acted on here and now (app.py, from_other)...
                            if start is not None:
                                self._acted.append(start)
                        # ...and only then answered: the start that sent it knows it was taken. The write is the last
                        # call Python makes on this socket: Qt deletes it, which closes it, once the answer is written
                        sock.bytesWritten.connect(sock.deleteLater)
                        sock.write(_ANSWER)
                    else:
                        sock.disconnectFromServer()     # nothing to answer, and nothing written that a thread of Qt's could be at
            # What follows the answer's write is Qt's own, connected signal to slot, with no Python in it: to
            # `deleteLater`, which is a slot of Qt's (`disconnectFromServer` is none, and PySide makes one of it in
            # Python, or for a socket Qt made, as these are, makes none and warns). It was
            # `flush()` and `disconnectFromServer()` called from here, each of which waits for the pipe writer's mutex
            # with Python's lock held; and on Windows that writer warns from a thread of the system's pool, under
            # its mutex, when the start at the other end has gone ("QWindowsPipeWriter: write failed."), which with
            # the handler in (this AppKata has it for its life) waits for Python's lock: each for the other, and an
            # AppKata held for good, there and silent to every later start. #932's class, on the answering side
            # (CR1, #997). PR #970's VM run 3 met the warning for every client that closed 1 to 7 ms after its
            # write, 701 lines over 2,800 clients, and no hang: the moment is narrow, and nothing bounds it.
            # The socket is deleted when it is disconnected: each one stayed, the server's, for the AppKata's life.
            sock.disconnected.connect(sock.deleteLater)
            sock.readyRead.connect(read)
            if sock.bytesAvailable():
                read()


def listen() -> Server:
    return Server()
