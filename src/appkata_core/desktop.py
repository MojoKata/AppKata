"""Desktop integration: start in the tray at login (R1.7.4), the appkata:// link
handler (R11.3). Linux and Windows (R15.14); macOS follows with its build."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from urllib.parse import quote

from . import wording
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


def _entry_exec(*words: str, field: str = "%U") -> str:
    """`Exec=` of a desktop entry that starts AppKata itself with `words`, written as every entry AppKata
    writes is (install.desktop_exec), in the form its own menu entry has: `/bin/sh -c 'exec "$0" "$@"'
    "<AppKata>" <words> %U`, or with `field` in the place of `%U`. Both entries here quoted their command as a shell does (`shlex.quote`), which
    is not how an entry is read: single quotes for a path with a space, and a `%` or a backslash as it
    is, so from a folder named `100% apps` neither started ("not found in $PATH"), and with a backslash
    GLib loaded neither (CR1, #686; #689's review, pass 5). GLib refuses a `%` in the entry's own program
    whatever is written, so the program is `/bin/sh` and AppKata its argument. A path no entry can hold
    (a quote, a line break, a byte that isn't UTF-8) is an OSError, and nothing is written."""
    from .install import desktop_exec
    cmd = launch_command()
    try:
        return desktop_exec(cmd[0], *cmd[1:], *words, sh_exec=True, field=field)
    except ValueError as e:
        raise OSError(str(e)) from None


def _write_entry(path: str, text: str) -> None:
    """A desktop entry written whole: beside its place, then renamed over it (install._write_whole), as
    R2.11.3.1 says of every file Install writes. Both entries here were opened for writing in place, so a
    write that failed (a full disk, a quota) left the entry that was there empty or cut short: start at
    login, or appkata:// links, lost with no error naming them (CR1, #723)."""
    from .install import _write_whole
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_whole(path, text.encode("utf-8"), 0o644)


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
        return windows.autostart_on()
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
    _write_entry(p, "[Desktop Entry]\nType=Application\nName=AppKata\nComment=Checks for app updates\n"
                    f"Exec={_entry_exec('--tray')}\nIcon=appkata\nX-GNOME-Autostart-enabled=true\nNoDisplay=true\n")
    return p


def scheme_entry_path() -> str:
    return _apps("appkata-links.desktop")


def scheme_registered() -> bool:
    if OS == "windows":
        return bool(scheme_state())
    return os.path.exists(scheme_entry_path())


def scheme_state() -> str:
    """Whose appkata:// handler is registered: "" for none, "me" for the user's own, and on Windows
    "everyone" where the only one is all users', as an Everyone setup registers it, which Settings
    shows as on and can't turn off (windows.scheme_state; R15.14; CR1, #374)."""
    if OS == "windows":
        from . import windows
        return windows.scheme_state(windows.scheme_get(), windows.scheme_get(everyone=True))
    return "me" if os.path.exists(scheme_entry_path()) else ""


def register_scheme(on: bool) -> bool:
    """appkata://add/<url> opens Add source (R11.3). Returns whether it's registered."""
    if OS == "windows":
        from . import windows
        windows.scheme_set(_win_command(["--"]) + ' "%1"' if on else "")      # exactly one argument after `--`, the link (app.arguments; CR1, #376)
        return on
    if OS != "linux":
        return False
    p = scheme_entry_path()
    if not on:
        if os.path.exists(p):
            os.remove(p)
        return False
    # exactly one argument after `--`, the link (app.arguments; CR1, #376). `%u` is the field code that promises it:
    # a launch with several links starts this entry once for each. With `%U`, every entry's ending until then, one
    # start got them all, which app.arguments refuses: each link was lost, with nothing said (PR #1085's review, P1-1)
    _write_entry(p, "[Desktop Entry]\nType=Application\nName=AppKata\nExec=" + _entry_exec("--", field="%u") + "\nIcon=appkata\n"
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


# What no link's text holds, each a fault of its own: a control character, a space or any other blank, a `"`, the
# other characters a URL never has as they are (`<`, `>`, `\`, `^`, `` ` ``, `{`, `|`, `}`), a `%` that escapes
# nothing, and half of a character. And what every link has: a scheme, of two characters at least (`C:` begins a
# file's path on Windows).
_A_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")
_A_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_A_BLANK = re.compile(r"[^\S\x00-\x1f\x7f-\x9f]")              # (a blank that is no control character: U+0085 is both)
_NOT_IN_A_URL = re.compile(r"[<>\\^`{|}]")
_NO_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HALF_A_CHARACTER = re.compile(r"[\ud800-\udfff]")
# Each fault a link's text can have, by its code. A code is stable: the code, and every test, tells one fault from
# another by it, and the words it is told in are made from it by the one table of codes to templates (`wording.TABLE`),
# so the words can change with nothing else changing (the owner's rule for a message, "Messages an app shows").
# Nothing here writes a fault's words.
LINK_REQUIRED = "link-required"
LINK_SCHEME = "link-no-scheme"
LINK_SPACE = "link-space"
LINK_CONTROL = "link-control-character"
LINK_QUOTE = "link-quote"
LINK_NOT_IN_A_URL = "link-not-in-a-url"
LINK_ESCAPE = "link-escape"
LINK_HALF_A_CHARACTER = "link-half-a-character"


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
        if url:                                 # (never the text, a third party's: the codes of what it is refused for)
            log.warning("a link was not opened: it is not a URL as it is written (%s)", ", ".join(link_faults(url)))
        return False
    try:
        _open(address)
    except OSError as e:
        log.warning("no program was started for a link: %s", e)
        return False
    return True


def link_faults(url: str) -> list[str]:
    """The code of every fault that keeps a link's text from being a link (R1.3), in the order they are told, and
    none for a text that is one. A link has a scheme and none of what no URL holds as it is; a text with nothing
    in it has the one fault, that a link is required. Every fault is found, never only the first: a link that
    is refused says each where it was clicked (`link_refusal`), so mending one never shows the next."""
    if not url:
        return [LINK_REQUIRED]
    found = [] if _A_SCHEME.match(url) else [LINK_SCHEME]
    for code, holds in ((LINK_SPACE, _A_BLANK.search(url)), (LINK_CONTROL, _A_CONTROL.search(url)), (LINK_QUOTE, '"' in url),
                        (LINK_NOT_IN_A_URL, _NOT_IN_A_URL.search(url)), (LINK_ESCAPE, _NO_ESCAPE.search(url)),
                        (LINK_HALF_A_CHARACTER, _HALF_A_CHARACTER.search(url))):
        if holds:
            found.append(code)
    return found


def link_refusal(faults: list[str]) -> str:
    """What a link with these faults says where it was clicked (R1.3): each fault a line, after the label that
    says what it is about ("Link address"), since no field stands beside it."""
    return wording.faults(wording.LINK_ADDRESS, faults)


def link_address(url: str) -> str:
    """What the desktop is handed for a link's text, or "" for a text that is no link, one with a fault
    (link_faults): such a text is refused, never mended, since a link is opened as its writer wrote it or
    not at all. A character outside ASCII is handed on as the escapes of its UTF-8, in a host too (a browser
    reads them back, and makes the name's IDNA form itself): a program that reads its command line in
    Windows' own code page would be given the page's nearest character for one, a `"` for `＂`. So what
    this returns is visible ASCII with no `"`, whatever the text."""
    if link_faults(url):
        return ""
    return re.sub(r"[^\x00-\x7f]+", lambda m: quote(m.group(0), safe=""), url)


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