"""This machine: OS, architecture, package tools and standard folders."""

from __future__ import annotations

import errno
import os
import platform as _p
import shutil
import sys

OS = "windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else "linux"


def arch() -> str:
    m = _p.machine().lower()
    if m in ("x86_64", "amd64", "x64"):
        return "x86_64"
    if m in ("aarch64", "arm64", "armv8l"):
        return "arm64"
    return m


def linux_family() -> str:
    """'debian', 'fedora' or '' from /etc/os-release (which native package format fits)."""
    try:
        with open("/etc/os-release") as f:
            data = dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
    except OSError:
        return ""
    ids = (data.get("ID", "") + " " + data.get("ID_LIKE", "")).replace('"', "").lower().split()
    if any(i in ("debian", "ubuntu", "linuxmint") for i in ids):
        return "debian"
    if any(i in ("fedora", "rhel", "centos", "rocky", "almalinux", "suse", "opensuse") for i in ids):
        return "fedora"
    return ""


def has(tool: str) -> bool:
    return shutil.which(tool) is not None


def data_dir() -> str:
    """Database, caches and trust clones (R1.8)."""
    if override := os.environ.get("APPKATA_DATA"):
        return os.path.abspath(override)
    if OS == "windows":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "AppKata")
    if OS == "macos":
        return os.path.expanduser("~/Library/Application Support/AppKata")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "appkata")


# ---------------------------------------------------------------- the data folder's lock (R1.9)
# The byte Windows' lock is on: far past anything the file will hold, and past what a read can ask for. A read is
# refused when the bytes it asks for meet a locked one, and it asks for its buffer's size, at most 4 GB from where
# it is in the file, whatever the file holds.
LOCK_AT = 0x7FFFFFFF00000000


def _lock_far_byte(fd: int) -> None:
    """Windows' lock on the one byte at LOCK_AT of an open file, for this handle alone and without
    waiting (LockFileEx; `msvcrt.locking` reaches no byte past 2 GB). An OSError when it isn't had:
    EACCES when another handle has it."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                    ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
    kernel32.LockFileEx.restype = wintypes.BOOL
    at = Overlapped(Offset=LOCK_AT & 0xFFFFFFFF, OffsetHigh=LOCK_AT >> 32)
    exclusive_at_once = 0x2 | 0x1               # LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY
    if not kernel32.LockFileEx(msvcrt.get_osfhandle(fd), exclusive_at_once, 0, 1, 0, ctypes.byref(at)):
        code = ctypes.get_last_error()
        raise OSError(errno.EACCES if code == 33 else errno.EIO, f"LockFileEx: Windows' error {code}")      # 33: ERROR_LOCK_VIOLATION


def _lock(fd: int, windows: bool = os.name == "nt") -> bool | None:
    """Take the system's own lock on an open file, without waiting: True when this process has it,
    False when another open file has (a live process's, always), None when the file takes no lock
    (a file system without them)."""
    try:
        if windows:
            _lock_far_byte(fd)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as e:
        # held by another: EWOULDBLOCK from flock (EACCES on some file systems), EACCES from Windows
        return False if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES) else None


def hold_lock(path: str, windows: bool = os.name == "nt") -> tuple[bool | None, int]:
    """Open a lock file, making it when it isn't there, and take the system's lock on it without
    waiting: (True, the open file) when this process has it, for as long as that file is open;
    (False, -1) when another process has; (None, -1) when no lock can be made there (a folder that
    can't be written, a file system without locks). Nothing is written to the file, and it is never
    removed (single.be_first has why).

    The lock stops nobody reading or copying the file, which a backup of the data folder does while
    AppKata runs. On Linux and macOS no lock does (`flock` is a word between those who ask for it).
    Windows' lock on bytes is kept by the system against every read that asks for them, and a handle
    open for writing refuses whoever opens the file for readers only. The lock was on the file's
    first byte, on a handle open for writing: while AppKata ran no other program read the file
    (`Get-Content`, `Get-FileHash`, Python's `read_bytes()`, `cmd /c copy`, even of an empty one),
    and one that held any bytes, an older AppKata's lines or a restored file's, which it keeps
    since it is never emptied, stopped every copy: Explorer with "Error 0x80070021", robocopy with
    ERROR 33, 48 of the data folder's 49 files copied (PR #970's VM run 3, finding 1; #987). So on
    Windows the file is opened for reading only and the lock is on one byte no read reaches
    (LOCK_AT), which locks as well: a lock needn't be on bytes that are there. `flock` keeps its
    handle open for writing, which a file system that makes it from a lock on bytes asks of an
    exclusive one (NFS)."""
    try:
        fd = os.open(path, (os.O_RDONLY if windows else os.O_RDWR) | os.O_CREAT, 0o600)     # not inherited by what this process starts (PEP 446)
    except OSError:
        return None, -1
    got = _lock(fd, windows)
    if got:
        return True, fd
    os.close(fd)
    return got, -1


def apps_dir(scope: str = "me") -> str:
    """Where portable apps are installed (R4.3.1); on Windows for "me" or "everyone" (R15.4)."""
    if override := os.environ.get("APPKATA_APPS"):
        return os.path.abspath(override) if scope != "everyone" else os.path.abspath(override) + "-everyone"
    if OS == "windows":
        from . import windows
        return windows.programs_for_everyone() if scope == "everyone" else windows.programs_for_me()
    if OS == "macos":
        return os.path.expanduser("~/Applications")
    return os.path.expanduser("~/bin/apps")


def command_dir_default() -> str:
    """Where command links go (R4.3.1.3, R15.6)."""
    if OS == "windows":
        from . import windows
        return windows.command_dir_default()
    return "~/bin"


def use_system_certificates() -> None:
    """Verify TLS certificates with the operating system, as browsers do. On Windows, Python's own
    check sees only the root certificates already in Windows' store, while Windows fetches missing
    ones on demand, so downloads from some hosts would fail (R15)."""
    if OS == "linux":
        return
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        import logging
        logging.getLogger("appkata").warning("truststore is missing: using Python's own certificate check")


def quiet_subprocesses() -> None:
    """On Windows, keep console programs (git, gpg, PowerShell) from flashing a console window
    when AppKata, a GUI program, runs them."""
    if OS != "windows":
        return
    import subprocess
    orig = subprocess.Popen.__init__
    if getattr(orig, "_appkata_quiet", False):
        return

    def init(self, *args, **kw):
        if not kw.get("creationflags"):
            kw["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
        orig(self, *args, **kw)
    init._appkata_quiet = True
    subprocess.Popen.__init__ = init


def desktop_dir() -> str:
    """Where launcher entries go (Linux: ~/.local/share/applications)."""
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
