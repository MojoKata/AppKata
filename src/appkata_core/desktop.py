"""Desktop integration: start in the tray at login (R1.7.4), the appkata:// link
handler (R11.3). Linux and Windows (R15.14); macOS follows with its build."""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from urllib.parse import quote

from .platform import OS, child_env

log = logging.getLogger("appkata.desktop")


# AppKata's stable-name link once it has installed itself (R2.11.3.1), so the appkata://
# handler and autostart survive updates
LAUNCH_OVERRIDE = ""


def launch_command() -> list[str]:
    """How to start this AppKata: its installed stable link, the AppImage itself, or Python and the package."""
    if LAUNCH_OVERRIDE and os.path.exists(LAUNCH_OVERRIDE):
        return [LAUNCH_OVERRIDE]
    if os.environ.get("APPIMAGE"):
        return [os.environ["APPIMAGE"]]
    if getattr(sys, "frozen", False):           # the Windows build: appkata.exe
        return [sys.executable]
    exe = sys.executable
    if OS == "windows":                         # no console window for a run from source
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        exe = w if os.path.exists(w) else exe
    return [exe, "-m", "appkata"]


def _win_command(extra: list[str]) -> str:
    return subprocess.list2cmdline(launch_command() + extra)


def _config(*parts: str) -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), *parts)


def _apps(*parts: str) -> str:
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications", *parts)


def autostart_path() -> str:
    if OS == "windows":
        return "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\AppKata"
    return _config("autostart", "appkata.desktop")


def autostart_on() -> bool:
    """Whether AppKata really starts at login (Task Manager can turn it off on Windows)."""
    if OS == "windows":
        from . import windows
        return bool(windows.autostart_get())
    return os.path.exists(autostart_path())


def set_autostart(on: bool) -> str:
    """Write or remove the autostart entry; returns its path ("" where unsupported)."""
    if OS == "windows":
        from . import windows
        windows.autostart_set(_win_command(["--tray"]) if on else "")
        return autostart_path()
    if OS != "linux":
        return ""
    p = autostart_path()
    if not on:
        if os.path.exists(p):
            os.remove(p)
        return p
    os.makedirs(os.path.dirname(p), exist_ok=True)
    cmd = " ".join(shlex.quote(c) for c in launch_command() + ["--tray"])
    with open(p, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=AppKata\nComment=Checks for app updates\n"
                f"Exec={cmd}\nIcon=appkata\nX-GNOME-Autostart-enabled=true\nNoDisplay=true\n")
    return p


def scheme_entry_path() -> str:
    return _apps("appkata-links.desktop")


def scheme_registered() -> bool:
    if OS == "windows":
        from . import windows
        return bool(windows.scheme_get())
    return os.path.exists(scheme_entry_path())


def register_scheme(on: bool) -> bool:
    """appkata://add/<url> opens Add source (R11.3). Returns whether it's registered."""
    if OS == "windows":
        from . import windows
        windows.scheme_set(_win_command([]) + ' "%1"' if on else "")
        return on
    if OS != "linux":
        return False
    p = scheme_entry_path()
    if not on:
        if os.path.exists(p):
            os.remove(p)
        return False
    os.makedirs(os.path.dirname(p), exist_ok=True)
    cmd = " ".join(shlex.quote(c) for c in launch_command())
    with open(p, "w") as f:
        f.write("[Desktop Entry]\nType=Application\nName=AppKata\nExec=" + cmd + " %u\nIcon=appkata\n"
                "NoDisplay=true\nMimeType=x-scheme-handler/appkata;\n")
    if shutil.which("xdg-mime"):
        subprocess.run(["xdg-mime", "default", os.path.basename(p), "x-scheme-handler/appkata"], capture_output=True)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", os.path.dirname(p)], capture_output=True)
    return True


def parse_link(arg: str) -> str:
    """The Source URL in appkata://add/<url-encoded url>, or ""."""
    from urllib.parse import unquote
    if not arg.startswith("appkata://add/"):
        return ""
    return unquote(arg[len("appkata://add/"):])


def open_folder(path: str) -> None:
    """The file manager, at that folder (made where there is none)."""
    os.makedirs(path, exist_ok=True)
    _open(path)


# What no link's text holds: a space or any other blank, a control character, a `"`, the other characters a URL
# never has as they are (`<`, `>`, `\`, `^`, `` ` ``, `{`, `|`, `}`), and a `%` that escapes nothing.
_NOT_IN_A_LINK = re.compile(r'[\x00-\x20"<>\\^`{|}\x7f-\x9f]|\s|%(?![0-9A-Fa-f]{2})')


def open_link(url: str) -> bool:
    """The user's program for a link, their browser for a web address; False, and nothing started, for a text
    that is no link as it is written (link_address). The one road by which AppKata opens a link, from its
    window as from its own code (Backend.openLink).

    What the desktop is handed is never the text but its address in visible ASCII, which nothing in it can
    end. A README, the notes of a release and a review are a third party's text, and Windows' shell writes
    the address into the registered program's command line as it gets it (`"app.exe" "%1"`): a `"` in a
    link's raw text added arguments of the link's own (#1042's review, P1-251; Qt's own open, which this
    replaced in #1015, encoded the text or opened nothing). One rule on every system, though `xdg-open` and
    `open` take the address as one argument."""
    address = link_address(url)
    if not address:
        if url:
            log.warning("a link was not opened: it is not a URL as it is written")       # (never the text: a third party's)
        return False
    try:
        _open(address)
    except OSError as e:
        log.warning("no program was started for a link: %s", e)
        return False
    return True


def link_address(url: str) -> str:
    """What the desktop is handed for a link's text, or "" for a text that is no link. A link has a scheme
    (two characters at least: `C:` begins a file's path on Windows) and none of what no URL holds as it is
    (_NOT_IN_A_LINK): such a text is refused, never mended, since a link is opened as its writer wrote it or
    not at all. A character outside ASCII is handed on as the escapes of its UTF-8, in a host too (a browser
    reads them back, and makes the name's IDNA form itself): a program that reads its command line in
    Windows' own code page would be given the page's nearest character for one, a `"` for `＂`. So what
    this returns is visible ASCII with no `"`, whatever the text."""
    if not re.match(r"[A-Za-z][A-Za-z0-9+.-]+:", url) or _NOT_IN_A_LINK.search(url):
        return ""
    try:
        return re.sub(r"[^\x00-\x7f]+", lambda m: quote(m.group(0), safe=""), url)
    except UnicodeEncodeError:              # half of a surrogate pair: no character
        return ""


def _open(what: str) -> None:
    """Hand a folder or a link to the desktop, which starts the user's program for it. That program is one
    AppKata starts that isn't AppKata, so it is given the user's environment (platform.child_env), and on
    Windows it is started inside the swap of what a new process inherits whatever it is told
    (windows.as_a_started_program): `os.startfile` is the shell's own start, which takes no environment.

    The file manager and a browser started fresh for a link were given AppKata's own: the AppImage's Python
    names, the Windows build's Qt paths, and that build's folder for Windows' loader. A folder was opened here
    with no environment named, and a link by Qt (`Qt.openUrlExternally`, `QDesktopServices.openUrl`), which
    starts `xdg-open`, or asks Windows' shell, from this process as it is (CR1 #1015; #982's class)."""
    if OS == "windows":
        from .windows import as_a_started_program
        with as_a_started_program():
            os.startfile(what)          # noqa: S606
    elif OS == "macos":
        subprocess.Popen(["open", what], env=child_env())
    else:
        subprocess.Popen(["xdg-open", what], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env=child_env())