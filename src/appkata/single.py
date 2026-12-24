"""One AppKata at a time (R1.9): a second start hands its arguments to the running
AppKata over a per-user local socket, then exits."""

from __future__ import annotations

import getpass
import hashlib
import json
import os

from PySide6.QtCore import QObject, Signal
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


def hand_over(msg: dict, timeout_ms: int = 800) -> bool:
    """True when a running AppKata took the message (this start should exit)."""
    sock = QLocalSocket()
    sock.connectToServer(server_name())
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(json.dumps(msg).encode() + b"\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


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
                        self.received.emit(json.loads(buf.decode()))
                    except ValueError:
                        pass
                    sock.disconnectFromServer()
            sock.readyRead.connect(read)
            if sock.bytesAvailable():
                read()


def listen() -> Server:
    return Server()
