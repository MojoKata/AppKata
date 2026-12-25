"""One AppKata at a time (R1.9): a second start hands its arguments to the running
AppKata over a per-user local socket, is answered, then exits."""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import time

from PySide6.QtCore import QObject, Signal, qInstallMessageHandler
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from appkata_core.platform import data_dir


def _user() -> str:
    """Who the socket is for: the user's name, or the system's number for the user where it has no
    name for it. getpass reads the environment, then the password database, and raises when neither
    has the user: a container run as a bare uid, with no entry and no USER or LOGNAME, which is how
    CI runs the tests. Every start but the tour's asks for the socket's name before anything else,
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


# What a hand-over came to (hand_over): the running AppKata answered that it took the message, or
# one accepted the connection and never answered. "" when no AppKata is there at all.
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

    While the hand-over is made, Qt's messages go to no Python: the handler the caller installed
    (app.py, qt_messages) is taken out, and put back when the socket is gone. Every call of
    QLocalSocket's holds Python's lock for as long as it takes (none of them releases it in PySide6
    6.12, the three waits included: its typesystem releases it for QIODevice's and QAbstractSocket's
    waits, and QLocalSocket's own aren't among them), and a message handler in Python needs that
    lock on whichever thread Qt warns from. On Windows 12 of 13 of the setup's starts that met an
    AppKata in its last moment stayed for good, with no window and nothing logged: the main thread
    in a call of the socket's, and a thread of the system's pool, where Qt reads and writes the
    pipe, waiting for the lock in the handler (CR1, #932; that the call waited for that thread is
    how the two dumps read, without symbols). What Qt says meanwhile goes to stderr, as it does
    with no handler.

    Each wait has a bound, and the answer has one for all of it, however it comes: a wait for
    `answer_ms` after every byte had none, for an other end that sends and never ends its line."""
    theirs = qInstallMessageHandler(None)
    try:
        return _hand_over(msg, timeout_ms, answer_ms)       # the socket is gone when this returns: it is its own
    finally:
        if theirs is not None:
            qInstallMessageHandler(theirs)


def _hand_over(msg: dict, timeout_ms: int, answer_ms: int) -> str:
    sock = QLocalSocket()
    sock.connectToServer(server_name())
    if not sock.waitForConnected(timeout_ms):
        return ""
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


class Server(QObject):
    received = Signal(dict)

    def __init__(self):
        super().__init__()
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(server_name())        # a stale socket from a crash
        self.server.listen(server_name())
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
                    if msg is not None:
                        self.received.emit(msg)     # acted on here and now (app.py, from_other)...
                        sock.write(_ANSWER)         # ...and only then answered: the start that sent it knows it was taken
                        sock.flush()
                    sock.disconnectFromServer()
            sock.readyRead.connect(read)
            if sock.bytesAvailable():
                read()


def listen() -> Server:
    return Server()
