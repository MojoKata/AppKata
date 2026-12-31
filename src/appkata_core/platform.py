"""This machine: OS, architecture, package tools and standard folders."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import platform as _p
import shutil
import stat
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


# ---------------------------------------------------------------- what a started app inherits (CR1, #982)
# What this process wrote into its own environment after it began (set_own): each name, and what was there (None: nothing).
_own: dict[str, str | None] = {}
# What the packaging's start wrote before any of AppKata's code ran (the AppImage's AppRun; the Windows build's
# first hook, packaging/windows/rth_users_environment.py, for what PyInstaller's then write): it names what is set
# in APPKATA_SET, and keeps what the user's environment held under each name in APPKATA_WAS_<name>.
SET_BY_START, WAS = "APPKATA_SET", "APPKATA_WAS_"
# What an AppImage's runtime gives the program in it, which is AppKata and no program AppKata starts.
APPIMAGE_RUNTIME = ("APPIMAGE", "APPDIR", "ARGV0", "OWD")
# What the Windows build's start writes for the program in it, beyond what its first hook records: PyInstaller's
# bootloader's own names, and lists the start puts its own folder into.
FROZEN_PREFIX = "_PYI_"
FROZEN_LISTS = ("PATH",)
# What a library AppKata imports writes into the environment by being imported, where the user's holds none or an
# empty one, and the modules whose import does it: PySide6's own default for its enums (shiboken's support package).
WRITTEN_AT_IMPORT = {"PYSIDE6_OPTION_PYTHON_ENUM": ("PySide6", "shiboken6")}


def set_own(name: str, value: str, unless_set: bool = False) -> None:
    """Write a setting for this process into its environment, and remember what was there, so that
    no app it starts is given it (child_env). `unless_set`: only where the user's environment has
    none of that name. The one way the source writes to the environment: a write anywhere else
    reaches every app started later, as `QT_QUICK_BACKEND=software` did (PR #970's review, P2-3)."""
    if unless_set and name in os.environ:
        return
    _own.setdefault(name, os.environ.get(name))
    os.environ[name] = value


def note_before_imports(env=None, imported=None) -> None:
    """Remember what the user's environment holds under each name an import is about to write
    (`WRITTEN_AT_IMPORT`), as set_own remembers what it writes over, so that child_env gives a
    started program the user's. Called by the `appkata` package as it is first imported, which
    every entry does before any of Qt: `python -m appkata` from source and in the AppImage, and
    the Windows build's own script.

    PySide6 writes `PYSIDE6_OPTION_PYTHON_ENUM=True` at its first import. The Windows build's
    first hook records the name, but AppRun doesn't and a run from source records nothing, so
    there every program AppKata started was given it where the user had none (PR #1018's review,
    P2-7). A name the packaging's start recorded already is left to that record, and one whose
    module is imported already can't be told from the user's own and is left as it is.

    `env` and `imported` are this process's, given by a test."""
    env = os.environ if env is None else env
    imported = sys.modules if imported is None else imported
    for name, modules in WRITTEN_AT_IMPORT.items():
        if name in _own or name in env.get(SET_BY_START, "").split() or any(m in imported for m in modules):
            continue
        _own[name] = env.get(name)


def own_data_dir() -> str:
    """The data folder this start was given with `--data-dir`, "" where it was given none. It is
    this process's own (set_own), so no program it starts is given it in its environment; an
    AppKata it starts, or has its setup start, is given it as that argument again (PR #1018's
    review, P1-4 and P1-5)."""
    return os.environ.get("APPKATA_DATA", "") if "APPKATA_DATA" in _own else ""


def _environment_block(address: int) -> dict[str, str]:
    """The names and values of an environment as Windows keeps one, at that address: UTF-16
    texts `name=value`, each ended by a zero and the last by one more. A name may begin with `=`
    (Windows' own, the folder each drive is at), so its `=` is looked for from the second
    character, as Python does for `os.environ`."""
    units, count = ctypes.cast(address, ctypes.POINTER(ctypes.c_uint16)), 0
    while units[count] or units[count + 1]:
        count += 1
    names = {}
    for entry in ctypes.string_at(address, count * 2).decode("utf-16-le", "surrogatepass").split("\0"):
        name, equals, value = entry[1:].partition("=")
        if entry and equals:
            names[entry[0] + name] = value
    return names


def windows_environment() -> dict[str, str]:
    """Windows' own copy of this process's environment, each name in the case it was set in
    (`Path`, `SystemRoot`, `windir`): what a program started through the shell is given, and
    what one from Explorer has. Python's `os.environ` holds the same names in capitals."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetEnvironmentStringsW.argtypes, kernel32.GetEnvironmentStringsW.restype = [], ctypes.c_void_p
    kernel32.FreeEnvironmentStringsW.argtypes, kernel32.FreeEnvironmentStringsW.restype = [ctypes.c_void_p], ctypes.c_int
    block = kernel32.GetEnvironmentStringsW()
    if not block:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return _environment_block(block)
    finally:
        kernel32.FreeEnvironmentStringsW(block)


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def child_env(env=None, own: dict | None = None, frozen_home: str | None = None, no_case: bool | None = None) -> dict[str, str]:
    """The environment for a program AppKata starts that isn't AppKata: this process's, less what
    AppKata's packaging and its start added for AppKata alone, each name as the user's environment
    had it (CR1, #982). An app opened from AppKata is given what the same app is given from the
    app menu or the Start menu.

    They were all passed on. On Windows an app opened with Open had `QT_PLUGIN_PATH` and
    `QML2_IMPORT_PATH` pointing into AppKata's own folder, `_PYI_ARCHIVE_FILE` and
    `_PYI_PARENT_PROCESS_LEVEL`, AppKata's folder first in `PATH` and
    `QT_QUICK_CONTROLS_STYLE=Basic`, and from the Start menu none of them (PR #970's VM run 2):
    a Qt app then looks for its plugins among another Qt's, and a Qt Quick Controls app that
    names no style draws in Basic. On Linux an app with no launcher had the AppImage's
    `PYTHONPATH`, `PYTHONNOUSERSITE` and `PYTHONDONTWRITEBYTECODE` (a Python program then sees
    none of the user's own packages), and the runtime's `APPIMAGE`, `APPDIR`, `ARGV0` and `OWD`.
    And `--data-dir` reached every one as `APPKATA_DATA`.

    Four kinds, each taken out by what made it:
    - what this process wrote (set_own), or a library it imports wrote at its import
      (note_before_imports): the name is as it was before;
    - what the packaging's start wrote (AppRun; the Windows build's first hook, for Qt's names
      that PyInstaller's hook then assigns): the names in `APPKATA_SET`, each as
      `APPKATA_WAS_<name>` kept it, and those names of AppKata's own;
    - the AppImage runtime's four, where this AppKata is the program of the AppImage they name;
    - the Windows build's (`frozen_home`, PyInstaller's folder): the bootloader's own names, and
      that folder's entries in `PATH`.

    The Windows build's Qt names were judged here by where they point: dropped when into
    PyInstaller's folder. But PyInstaller's hook assigns them outright before AppKata runs, so
    what a user had set was gone by then, and an app was given none of it (PR #1018's review,
    P1-6). They are recorded before that hook now, and given back as AppRun's are: one way for
    both builds.

    On Windows it is made from Windows' own copy of the environment, which has each name in
    the case it was set in, and a name is found in it whatever its case, as Windows finds one.
    It was made from `os.environ`, where Python keeps Windows' names in capitals: an app opened
    by Open had `PATH`, `SYSTEMROOT` and `WINDIR` where Explorer, and a start through the shell,
    give it `Path`, `SystemRoot` and `windir` (PR #1018's Windows VM run at 0a24ee4, item 2).
    Windows itself reads them alike, but a program that lists its environment, or passes it on
    to one that tells them apart, saw other names by the road it was opened.

    `env`, `own` and `frozen_home` are this process's, and `no_case` whether its names have no
    case, given by a test."""
    no_case = OS == "windows" if no_case is None else no_case
    if env is None:
        env = os.environ
        if OS == "windows":
            # Read whole, never halfway through a start's change of it: the swap writes Windows' copy one name at a
            # time (`APPKATA_SET` first, then `PATH` and Qt's names), and a read between two writes saw no
            # `APPKATA_SET` and still the build's `QT_PLUGIN_PATH`, which was then passed on as the user's, #982's
            # fault again; since every command enters the swap (#1027), on any thread, the writes are routine
            # (#1042's review, P1-202). Before the change and after it this gives the same: the user's.
            from .windows import as_a_started_program
            try:
                with as_a_started_program._counting:
                    env = windows_environment()
            except Exception:       # noqa: BLE001 — Python's copy then: the same names and values, in capitals
                pass
    theirs = dict(env)              # a copy: this process's own is never changed here
    cased = {name.upper(): name for name in theirs} if no_case else {}

    def at(name: str) -> str:
        """The name as this environment has it."""
        return cased.get(name.upper(), name) if no_case else name

    def put(name: str, value: str | None) -> str | None:
        """Set the name, or (None) take it out; what it held."""
        held = theirs.get(at(name))
        if value is None:
            theirs.pop(at(name), None)
        else:
            theirs[at(name)] = value            # in its place, where it is there
            if no_case:
                cased.setdefault(name.upper(), name)
        return held

    for name, was in (_own if own is None else own).items():
        put(name, was)
    for name in (put(SET_BY_START, None) or "").split():
        put(name, put(WAS + name, None))
    for name in [n for n in theirs if (n.upper() if no_case else n).startswith(WAS)]:
        del theirs[name]
    appdir = theirs.get("APPDIR") or ""
    if appdir and _inside(os.path.realpath(__file__), os.path.realpath(appdir)):
        for name in APPIMAGE_RUNTIME:
            theirs.pop(name, None)
    home = getattr(sys, "_MEIPASS", None) if frozen_home is None else frozen_home
    if home:
        # Windows' names have no case: the environment may hold `Path`
        for name in list(theirs):
            upper = name.upper()
            if upper.startswith(FROZEN_PREFIX):
                del theirs[name]
            elif upper in FROZEN_LISTS:
                theirs[name] = os.pathsep.join(p for p in theirs[name].split(os.pathsep) if not (p and _inside(p, home)))
    return theirs


# ---------------------------------------------------------------- the data folder's lock (R1.9)
# The byte Windows' lock is on: far past anything the file will hold, and past what a read can ask for. A read is
# refused when the bytes it asks for meet a locked one, and it asks for its buffer's size, at most 4 GB from where
# it is in the file, whatever the file holds.
LOCK_AT = 0x7FFFFFFF00000000


class Overlapped(ctypes.Structure):
    """Windows' OVERLAPPED, which carries the offset of a lock on bytes: two fields the size of a
    pointer, the offset's low and high 32 bits, and a handle. Declared here, with widths that are
    the same on every system (`wintypes.DWORD` is 8 bytes off Windows), so that a test anywhere
    holds its layout (CR1, #1008)."""
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", ctypes.c_uint32),
                ("OffsetHigh", ctypes.c_uint32), ("hEvent", ctypes.c_void_p)]


# The two calls as kernel32 declares them: HANDLE, DWORDs and the OVERLAPPED's address in, BOOL out.
_LOCK_FILE_EX = ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(Overlapped)], ctypes.c_int)
_UNLOCK_FILE_EX = ([ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(Overlapped)], ctypes.c_int)
_LOCK_VIOLATION = 33            # ERROR_LOCK_VIOLATION: another handle has the byte


def _kernel32():
    """kernel32 with its two calls for a lock on bytes declared, and with Windows' error kept for
    `ctypes.get_last_error` (`use_last_error`): without it the error read after a refusal is some
    earlier call's, a held lock is no longer told from no lock at all, and every second start goes
    by the socket alone (the race of PR #970's P1-2)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LockFileEx.argtypes, kernel32.LockFileEx.restype = _LOCK_FILE_EX
    kernel32.UnlockFileEx.argtypes, kernel32.UnlockFileEx.restype = _UNLOCK_FILE_EX
    return kernel32


def _lock_far_byte(fd: int) -> None:
    """Windows' lock on the one byte at LOCK_AT of an open file, for this handle alone and without
    waiting (LockFileEx, which takes the byte's place with the call: the handle's own position
    stays where it is, and UnlockFileEx names the same byte). An OSError when it isn't had: EACCES
    when another handle has it.

    This said `msvcrt.locking` reaches no byte past 2 GB, as the reason for ctypes. It does: after
    a seek to that byte it locks it, and a LockFileEx there by another handle is then refused
    (PR #970's VM run 4; CR1, #1008)."""
    import msvcrt
    at = Overlapped(Offset=LOCK_AT & 0xFFFFFFFF, OffsetHigh=LOCK_AT >> 32)
    exclusive_at_once = 0x2 | 0x1               # LOCKFILE_EXCLUSIVE_LOCK | LOCKFILE_FAIL_IMMEDIATELY
    if not _kernel32().LockFileEx(msvcrt.get_osfhandle(fd), exclusive_at_once, 0, 1, 0, ctypes.byref(at)):
        code = ctypes.get_last_error()
        raise OSError(errno.EACCES if code == _LOCK_VIOLATION else errno.EIO, f"LockFileEx: Windows' error {code}")


def release_lock(fd: int, windows: bool = os.name == "nt") -> None:
    """Give back a lock hold_lock took, on purpose and before the process ends: unlock, then close
    the file. On Windows the unlock is its own call, on the byte that was locked (UnlockFileEx at
    LOCK_AT): a closed handle's locks are the system's to let go, "however, the time it takes for
    the operating system to unlock these locks depends upon available system resources"
    (Microsoft's LockFileEx page, which says to unlock before closing), and a start made right
    after one that gave the lock back would find it held (CR1, #986). An unlock that fails changes
    nothing: the close follows, and is the lock's end as before. `flock`'s lock ends with its
    open file, at the close."""
    try:
        if windows:
            import msvcrt
            at = Overlapped(Offset=LOCK_AT & 0xFFFFFFFF, OffsetHigh=LOCK_AT >> 32)
            _kernel32().UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(at))
    finally:
        os.close(fd)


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


def start_programs_as_the_users() -> None:
    """From now on, every program this process starts through `subprocess` is started as one AppKata starts that
    isn't AppKata: given the user's environment (child_env) where its start names none, and on Windows made inside
    the swap of what a new process inherits whatever it is told (windows.as_a_started_program), which names no
    folder of the build's for Windows' loader. Called once, first thing, by AppKata's start (app.main).

    It is made at `subprocess.Popen`, the one door every start of `subprocess` goes through (`run`, `call`,
    `check_output` and `Popen` itself), so it holds for the commands AppKata runs to their end as for the apps it
    leaves running. #982 gave the apps the user's environment, each at its own start, and the commands kept
    AppKata's own: git, gpg, flatpak, the package manager and PowerShell, about sixty runs in fifteen modules. From
    the AppImage a git credential helper or a hook written in Python then ran with `PYTHONNOUSERSITE=1` and the
    AppImage's `PYTHONPATH`, and on Windows each command looked for its libraries in the build's folder before
    Windows' own (CR1 #1027; #1018's round 2). A rule at each of sixty calls is sixty places to forget it, and
    the next call written is one more: at the door it is one place, and a start that names no environment can't
    be given AppKata's.

    A start that names an environment is given that one, and the source makes each of those from child_env
    (git's and gpg's own names over it, flatpak's languages, a script's values): the tests hold that no start is
    given `os.environ`. The swap is entered for the start alone, never for the command's run: a new process
    takes what it inherits as it is made.

    On Windows it also keeps console programs (git, gpg, PowerShell) from flashing a console window when
    AppKata, a GUI program, runs them."""
    import functools
    import inspect
    import subprocess
    orig = subprocess.Popen.__init__
    if getattr(orig, "_appkata_starts", False):
        return
    env_at = list(inspect.signature(orig).parameters).index("env") - 1       # where `env` is among the arguments after `self`

    @functools.wraps(orig)
    def init(self, *args, **kw):
        from .windows import as_a_started_program
        if OS == "windows" and not kw.get("creationflags"):
            kw["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
        with as_a_started_program():
            # No environment named, or `None` named, by keyword or by position: the user's. `None` to Popen means this
            # process's own, which is what the door is here to stop, and a start that gave it by position was left
            # alone (#1042's review, P1-254). (Made inside the swap: Windows' copy, which it is made from, is whole there.)
            if len(args) > env_at:
                if args[env_at] is None:
                    args = (*args[:env_at], child_env(), *args[env_at + 1:])
            elif kw.get("env") is None:
                kw["env"] = child_env()
            orig(self, *args, **kw)
    init._appkata_starts = True
    subprocess.Popen.__init__ = init


# The names by which an environment tells git which repository it is in: git's own list of them
# (`git rev-parse --local-env-vars`, which git takes out for what a hook starts in another repository) and a
# repository's namespace, less the ones that give git configuration (GITS_CONFIGURATION).
GITS_REPOSITORY = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX", "GIT_NAMESPACE"})
# ...and the names on git's list that are passed on: configuration given by the environment (with the numbered
# `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>` the count counts). It is the user's configuration as `~/.gitconfig`
# is, which every git AppKata runs reads, and names no repository: a mirror or a proxy for a host is set so
# (`url.<base>.insteadOf`), and the demo's build fetches its Trusts that way (scripts/demo_data.py).
GITS_CONFIGURATION = frozenset({"GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"})
# The name by which an environment tells gpg which terminal its agent may ask on: GnuPG's manual has every user
# set it in their shell's startup (`export GPG_TTY=$(tty)`), so an AppKata started from a shell has it. A git that
# signs a commit starts gpg, gpg asks the user's agent for the key's passphrase and names it that terminal, and the
# agent's passphrase program opens the terminal by its name, which a session of its own (git_session) doesn't take
# away: a user whose program asks on a terminal (pinentry-curses, pinentry-tty) was asked there for the passphrase
# of a review's signed commit, while the dialog showed "Saving..." for up to ten minutes (#1057's review, P4-1).
# No git is given the name, so gpg names no terminal: such a program fails where it asked, and one that asks in a
# window does as before. (An agent that was itself started from a shell has that shell's name in its own
# environment, which nothing given to a git reaches.)
GPGS_TERMINAL = frozenset({"GPG_TTY"})


# What keeps a git from asking on a terminal, in every run: git's own question there is off. AppKata is a window,
# and a question on the terminal it was started from, if it has one, is a question nobody sees: the run can only
# wait on it until its time is over (the owner's decision of Dec 30, in place of "as the user has it" where the
# user waits). git_session takes the terminal itself away, for what ssh asks there by itself.
GIT_ASKS_NO_TERMINAL = {"GIT_TERMINAL_PROMPT": "0"}
# What keeps a git from asking its user anything, each a way it can: git's own question on a terminal, the program
# git starts for a password and the one ssh starts (an empty name is no program), and the window of Git Credential
# Manager, the credential helper Git for Windows turns on in its system configuration. That one reads none of the
# first three: it shows its sign-in window whenever it runs in a desktop session, on Linux wherever `DISPLAY` or
# `WAYLAND_DISPLAY` is set, and a Trust whose https repository answers 401 (deleted, renamed away, made private)
# opened it at every background Sync, which nobody asked for and which the run then waited on (CR1 #1046; read from
# GCM's own `docs/environment.md`). A credential that is stored still works with all four.
GIT_NEVER_ASKS = {**GIT_ASKS_NO_TERMINAL, "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never"}
# What a run the user waits for tells ssh: to turn to its password program whatever the session. Left to itself
# OpenSSH starts that program only where the session has a display it reads, and that is `DISPLAY` alone before
# OpenSSH 9.9: on Ubuntu 24.04's 9.6 a Wayland session without `DISPLAY` had no question, and a key's passphrase
# failed where a window could have asked (#1057's review, P4-2; the owner's decision of Dec 30, the walk thru's
# item 15). A git has no terminal (git_session), so the program is the only one who can ask. A user who has set the
# name has said how ssh is to ask, and that stays; a run nobody waits for is given no program and not this either.
SSH_ASKS_WHATEVER_THE_SESSION = {"SSH_ASKPASS_REQUIRE": "force"}


def git_env(settings: dict | None = None, env: dict | None = None, user_waits: bool = False) -> dict[str, str]:
    """The environment of a git AppKata runs: the user's (child_env), without the names that tell git which
    repository it is in (GITS_REPOSITORY) and the one that names gpg a terminal to ask on (GPGS_TERMINAL), with
    what keeps git from asking anything (GIT_NEVER_ASKS), and with the run's own settings over it.

    A git never asks, unless the user started what it is run for and waits for it (`user_waits`: Add trust's
    Check, a review's save and push), where a sign-in window is an answer to what they did. There only a window
    may ask: git's question on a terminal is off as in every run (GIT_ASKS_NO_TERMINAL), and the other three names
    are as the user has them, so Git Credential Manager's window opens, and the password program the user has set
    is the one git and ssh start; ssh is told to start it whatever the session (SSH_ASKS_WHATEVER_THE_SESSION),
    unless the user has said how it is to ask. Every other run is work AppKata started itself (a Sync, a background
    check), and is the default, so a run nobody marked asks nothing (R1.3; the owner's decisions on #1046 and of
    Dec 30). Each run is marked once, where it is called.

    AppKata names the repository of every git it runs (`-C`, a clone's folder, an address), and git reads these
    names before that: started from a shell that has `GIT_DIR` (a hook, a rebase's `exec` line, a tool that sets
    one for a folder), every git of a Trust read and wrote the user's repository in place of the Trust's clone.
    A fetch of a Trust came back with the user's tip, whose file was then judged by that Trust's Authorities, a
    wrong verdict, and the same fetch wrote into the user's repository (#1042's review, P1-255). The user's
    other git names (a proxy, an SSH command, configuration and where it is read from) are the user's
    environment and stay. `env` is a test's: the environment in child_env's place."""
    users = child_env() if env is None else env
    left_out = GITS_REPOSITORY | GPGS_TERMINAL
    as_named = {(name.upper() if OS == "windows" else name): name for name in users}       # (a name is the same in any case on Windows)
    waits = {**{name: value for name, value in SSH_ASKS_WHATEVER_THE_SESSION.items() if name not in as_named}, **GIT_ASKS_NO_TERMINAL}
    return {**{name: value for name, value in users.items() if (name.upper() if OS == "windows" else name) not in left_out},
            **(waits if user_waits else GIT_NEVER_ASKS), **(settings or {})}


def git_session(input: bytes | None = None) -> dict:
    """How every git AppKata runs is started, beside its environment (git_env), as the arguments its start is
    given: in a session of its own, with no terminal, whoever waits for it, and with nothing to read but what
    AppKata gives it (`input`).

    ssh asks by itself, on the terminal of the process that started it: a key's passphrase, a password, whether to
    trust a host it hasn't seen are read from `/dev/tty`, which nothing in GIT_NEVER_ASKS reaches. An AppKata
    started from a terminal, whose background Sync fetched an SSH Trust with a key no agent holds or from a host not
    yet known, printed ssh's question there, and the Sync's git waited on it until its time was over (#1057's
    review, P1-1). In a session of its own a git has no terminal, nor has the ssh it starts: ssh then turns to its
    askpass program. In a run nobody waits for that is none (`SSH_ASKPASS` is empty), and the question fails.
    Where the user waits it is the one the user has, a window, and an agent that holds the key answers before
    any question; with neither, the question fails there too, in place of a question on a terminal that the user
    of a window never sees (R1.3; the owner's decision of Dec 30: only a window may ask). Left to itself ssh
    starts the program only where the session has a display it reads (#1057's review, P4-2), so where the user
    waits git_env tells it to whatever the session, unless the user's `SSH_ASKPASS_REQUIRE` says otherwise.

    A git that was given nothing to read had AppKata's own input, which is the terminal where AppKata was started
    from a shell: a session of its own takes `/dev/tty` away, not a file the process has open. git hands that
    input to the program that signs a commit with an ssh key (`ssh-keygen -Y sign`; a fetch's ssh has git's own
    pipe), and ssh-keygen, with no terminal to open, read the key's passphrase from it, its prompt in the output
    AppKata keeps: the question showed nowhere, the user's password program was never started, and a review's
    signed commit waited its ten minutes, or took what was next typed in that shell (#1057's review, P4-5). So
    a git reads `input`, or nothing (the null device): ssh-keygen then turns to the password program, and fails
    at once where the user has none.

    On Windows only that: a session is POSIX's, and no program AppKata starts there has a console
    (start_programs_as_the_users)."""
    import subprocess
    reads = {"stdin": subprocess.DEVNULL} if input is None else {"input": input}
    return reads if OS == "windows" else {**reads, "start_new_session": True}


def remove_tree(path: str) -> None:
    """Remove a folder of AppKata's own making with all it holds. Whatever can't be removed stays and nothing is
    raised, as with `shutil.rmtree(path, ignore_errors=True)`; on Windows what is only read-only goes too
    (not_read_only).

    For a clone above all: git writes every object of a repository read-only, and on Windows that attribute stops
    a file's removal. A Trust's clone removed the plain way lost its other files and kept its objects, with no
    error, and the new clone was then moved to the Trust's folder, which was still there, and so into it: the
    Trust's gits read the half-removed old one, and a third clone ended in "Destination path ... already exists".
    A failed import's clone stayed too, and each one a forge's file list is read from (#1042's Windows VM run,
    item 5; CR1 #1058)."""
    if OS == "windows":
        shutil.rmtree(path, onexc=not_read_only)       # which takes every error, as ignore_errors does
    else:
        shutil.rmtree(path, ignore_errors=True)


def not_read_only(func, path, exc) -> None:
    """`shutil.rmtree`'s `onexc` for Windows (remove_tree, and install._remove_tree for an app's folder): a file
    or a folder that couldn't be removed has its read-only attribute taken off and is removed again. Whatever
    still fails stays, and is named as not removed by who asked. Never through a link or a junction: the
    attribute would be taken off what it leads to, outside the tree."""
    if func not in (os.unlink, os.rmdir) or not isinstance(exc, PermissionError):
        return
    with contextlib.suppress(OSError):
        if os.path.islink(path) or os.path.isjunction(path):
            return
        os.chmod(path, stat.S_IWRITE)
        func(path)


def desktop_dir() -> str:
    """Where launcher entries go (Linux: ~/.local/share/applications)."""
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
