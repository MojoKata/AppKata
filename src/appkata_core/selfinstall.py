"""AppKata installing itself on the first start of a downloaded AppImage (R2.11.3.1):
a copy in the install folder with the stable-name link, an app-menu entry and icon, and the
appkata:// handler and autostart pointed at the stable link."""

from __future__ import annotations

import contextlib
import glob
import json
import logging
import os
import re
import shutil
import subprocess

from . import APPKATA_REPO, __version__, audit, desktop
from .install import _write_whole, desktop_exec
from .db import DB, now
from .platform import OS, arch

STABLE = "AppKata.AppImage"

log = logging.getLogger("appkata.selfinstall")


def running_appimage() -> str:
    """The AppImage this AppKata runs from, or ""."""
    p = os.environ.get("APPIMAGE", "")
    return os.path.abspath(p) if OS == "linux" and p and os.path.isfile(p) else ""


def target(root: str) -> str:
    return os.path.join(root, "appkata")


def _record(db: DB) -> dict:
    row = db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))
    return json.loads(row["record"] or "{}") if row else {}


def installed(db: DB) -> bool:
    """Whether AppKata has installed itself (its record says so and the stable link is there)."""
    rec = _record(db)
    return bool(rec.get("selfInstalled")) and os.path.exists(rec.get("exec", ""))


def should_ask(db: DB, root: str, declined: bool, image: str | None = None) -> bool:
    """Ask "Install AppKata?": an AppImage running from outside the install folder, not installed,
    and not answered with Run from here."""
    image = running_appimage() if image is None else image
    if not image or declined or installed(db):
        return False
    t = os.path.realpath(target(root))
    return not os.path.realpath(image).startswith(t + os.sep)


def desktop_entry_path() -> str:
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications", "appkata.desktop")


def icon_paths() -> dict[str, str]:
    base = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "icons", "hicolor")
    return {"svg": os.path.join(base, "scalable", "apps", "appkata.svg"), "png": os.path.join(base, "256x256", "apps", "appkata.png")}


def _icon_sources() -> dict[str, str]:
    """The icon from the AppImage's AppDir, else from the package (src/appkata/qml/assets)."""
    out = {}
    appdir = os.environ.get("APPDIR", "")
    for kind, rel in (("svg", "usr/share/icons/hicolor/scalable/apps/appkata.svg"), ("png", "usr/share/icons/hicolor/256x256/apps/appkata.png")):
        p = os.path.join(appdir, rel) if appdir else ""
        if p and os.path.isfile(p):
            out[kind] = p
    if "svg" not in out and own_icon():
        out["svg"] = own_icon()
    return out


def own_icon() -> str:
    """AppKata's icon as its package carries it (src/appkata/qml/assets), or "" where it's missing."""
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "appkata", "qml", "assets", "appkata.svg")
    return p if os.path.isfile(p) else ""


def _render_png(svg: str, dest: str) -> bool:
    """A 256 px PNG of the SVG, through Qt when it's there; best effort."""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtSvg import QSvgRenderer
        if QGuiApplication.instance() is None:          # `--install-self` has no GUI
            from .platform import set_own               # this process's own, as every setting it writes is: the AppKata it
            set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)        # then starts is given the user's (CR1 #1017)
            _render_png.app = QGuiApplication([])
        img = QImage(256, 256, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        QSvgRenderer(svg).render(p)
        p.end()
        return img.save(dest, "PNG")
    except Exception:       # noqa: BLE001  (no Qt, or no GUI: the SVG icon is enough)
        return False


def write_icons() -> list[str]:
    """AppKata's icons, each written whole beside its place and renamed over it, as its menu entry
    is (#689's review, P7-B3: copied in place, so a copy that failed left part of an icon)."""
    src, dst, written = _icon_sources(), icon_paths(), []
    for kind in ("svg", "png"):
        os.makedirs(os.path.dirname(dst[kind]), exist_ok=True)
        if kind in src:
            with open(src[kind], "rb") as f:
                _write_whole(dst[kind], f.read(), 0o644)
            written.append(dst[kind])
        elif kind == "png" and "svg" in src and _render_whole(src["svg"], dst["png"]):
            written.append(dst["png"])
    return written


def _render_whole(svg: str, dest: str) -> bool:
    """:func:`_render_png` to a file beside `dest`, renamed over it once it is written."""
    tmp = f"{dest}.{os.getpid()}.tmp"
    try:
        if _render_png(svg, tmp):
            os.replace(tmp, dest)
            return True
        return False
    finally:
        if os.path.lexists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)


def _exec_value(exec_path: str) -> str:
    """`Exec=` for AppKata's own entry, escaped as every entry's is (:func:`install.desktop_exec`).
    Its program is `/bin/sh`, which runs `exec_path` by its own path with the opened files
    (`sh -c 'exec "$0" "$@"'`): GLib looks for an entry's program before it reads `%%` as `%`, so
    with a `%` in the install folder's path AppKata, its program there, was in no menu of
    Cinnamon, GNOME, MATE or Xfce (#689's review, P4-2), as an app was before #685. Not a script
    of its own, as an app's entry has (`/bin/sh "<script>"`): AppKata's program is an AppImage,
    which sh can't read as a script, and `exec` runs it as it is, with no file to write, record
    or remove. A path it refuses (a quote or a line break in the install folder's name) is an
    OSError, which both callers of :func:`install_self` report."""
    try:
        return desktop_exec(exec_path, sh_exec=True)
    except ValueError as e:
        raise OSError(str(e)) from None


def write_desktop_entry(exec_path: str) -> str:
    """appkata.desktop: its name matches the window's desktop file name (app.setDesktopFileName).
    Written whole beside it and renamed over it (install._write_whole), as an app's entry is, so a
    write that fails (a full disk, a quota) leaves the entry as it was. #689's review, P7-B3: it
    was emptied before it was written, so such a write left AppKata in no app menu.

    It names no `MimeType=`: it is the menu's entry, and no handler of `appkata://` links. With the
    handler registered it said `MimeType=x-scheme-handler/appkata;` too, beside an `Exec=` that ends in
    `%U` with no `--` before it, so a desktop that chose this entry for a link handed AppKata the link as
    any argument, and one that begins with `-` was read as an option: the rule that a link comes only
    after `--` (app.arguments; CR1, #376) held for one of the two entries. The handler is the entry
    desktop.register_scheme writes, which has the `--`; this one can't have it, since the menu starts
    AppKata from it with no link (CR1, #1086)."""
    exec_value = _exec_value(exec_path)
    p = desktop_entry_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _write_whole(p, ("[Desktop Entry]\nType=Application\nName=AppKata\nComment=A FOSS app store built on git\n"
                     f"Exec={exec_value}\nIcon=appkata\nCategories=System;PackageManager;\n"
                     "StartupWMClass=appkata\nTerminal=false\n").encode("utf-8"), 0o755)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", os.path.dirname(p)], capture_output=True)
    return p


def install_self(db: DB, root: str, image: str | None = None, delete_download: bool = False,
                 version: str = __version__, options: dict | None = None) -> dict:
    """Copy the running AppImage into <root>/appkata/, link AppKata.AppImage to it, record it as
    AppKata's installed version, and integrate it with the desktop. Returns the install record.
    The copy is made beside its place (`<copy>.<pid>.tmp`) and renamed over it, and removed when
    it fails (#689's review, P7-B3: a failed copy left a partial `.new` there for good)."""
    image = image or running_appimage()
    if not image:
        raise OSError("not running as an AppImage")
    t = target(root)
    _exec_value(os.path.join(t, STABLE))        # refused before anything is copied, never half-way
    os.makedirs(t, exist_ok=True)
    name = f"AppKata-{version}-{arch()}.AppImage"
    dest = os.path.join(t, name)
    if os.path.realpath(image) != os.path.realpath(dest):
        tmp = f"{dest}.{os.getpid()}.tmp"
        try:
            shutil.copyfile(image, tmp)
            os.chmod(tmp, 0o755)
            os.replace(tmp, dest)
        except BaseException:
            if os.path.lexists(tmp):
                with contextlib.suppress(OSError):      # the copy's own error is the one raised
                    os.remove(tmp)
            raise
    stable = os.path.join(t, STABLE)
    if os.path.lexists(stable):
        os.remove(stable)
    os.symlink(name, stable)
    desktop.LAUNCH_OVERRIDE = stable
    entry = write_desktop_entry(stable)
    icons = write_icons()
    if desktop.scheme_registered():                 # the appkata:// handler and autostart follow the stable link
        desktop.register_scheme(True)
    if desktop.autostart_on():
        desktop.set_autostart(True)
    rec = {"files": [t, entry, *icons], "links": [stable], "root": root, "target": t, "kept": [], "exec": stable,
           "current": {"version": version, "path": dest, "exec": name}, "verified": "adopted", "selfInstalled": True,
           "options": options or {"appMenu": True, "commandLink": False, "stableName": True}}
    db.x("INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
         (APPKATA_REPO, "AppKata", version, "", name, "appimage", json.dumps(rec), now()))
    deleted = False
    if delete_download and os.path.realpath(image) != os.path.realpath(dest):
        try:
            os.remove(image)
            deleted = True
        except OSError:
            pass
    audit.record(db, "you", "app", "installed AppKata", "AppKata", APPKATA_REPO,
                 {"version": version, "to": dest, "from": image, "deletedDownload": deleted or None})
    return rec


def sweep_left_beside(db: DB, root: str) -> list[str]:
    """AppKata's start: remove what a write of AppKata's own install stopped part-way (killed, the
    power gone) left beside its files: `<file>.<pid>.tmp` beside its menu entry, its icons and the
    two entries Settings writes the same way, for start at login and for appkata:// links
    (desktop._write_entry: written in place until CR1's #723, so nothing was left beside them, and
    no sweep looked there once they were; PR #1085's review, P1-7), and
    `AppKata-<version>-<arch>.AppImage.<pid>.tmp`, a copy, in its install folder (the one its record
    names, and `root`'s, where a first install may have stopped). Only one whose process is gone:
    `appkata --install-self` runs beside a running AppKata, and may be writing it. Returns what it
    removed, which the App log names in one line; one it can't remove is logged with why and left
    for the next start (#689's review, P7-B3, P7-B1b)."""
    if OS != "linux":
        return []
    rec = _record(db)
    found = [(f, f[len(p) + 1:-4]) for p in (desktop_entry_path(), *icon_paths().values(), desktop.autostart_path(), desktop.scheme_entry_path())
             for f in glob.glob(glob.escape(p) + ".*.tmp")]
    for folder in dict.fromkeys(f for f in (rec.get("target") if rec.get("selfInstalled") else "", target(root)) if f):
        for f in glob.glob(os.path.join(glob.escape(folder), "AppKata-*.AppImage.*.tmp")):
            m = re.fullmatch(r"AppKata-.+\.AppImage\.([0-9]+)\.tmp", os.path.basename(f))
            found.append((f, m.group(1) if m else ""))
    gone = []
    for f, pid in found:
        if re.fullmatch(r"[0-9]+", pid) and not os.path.isdir(f) and not _runs(int(pid)):
            try:
                os.remove(f)
                gone.append(f)
            except OSError as e:
                log.warning("couldn't remove %s: %s", f, e.strerror or e)
    if gone:
        log.info("removed what a stopped write of AppKata's own install left beside its files: %s", ", ".join(gone))
    return gone


def _runs(pid: int) -> bool:
    """Whether a process `pid` runs, or may: only one there is none of is taken as gone."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):      # another user's, which runs; or no pid at all, so none of AppKata's
        return True
    return True


def launch(rec: dict) -> None:
    """Start the installed copy (the GUI then quits)."""
    start_again(rec["exec"])


def start_again(exe: str) -> None:
    """Start AppKata from this AppKata, which then quits: the installed copy, or the new version at
    a restart. It begins as a start by the user does: with the user's environment, and what this
    start was told that the next is to keep as arguments (`--data-dir`).

    It was given this process's whole environment, the names this process wrote for itself
    (platform.set_own) among them. In the new process those were names the user had set: nothing
    recorded them as its own, so every app it opened was given `QT_FORCE_STDERR_LOGGING` (a Qt
    app then writes its messages to a standard error that goes nowhere) and `--data-dir`'s
    `APPKATA_DATA` (PR #1018's review, P1-5). Begun from the user's environment, the new process
    writes and records its own again, as any start does, and the packaging's start records its
    (AppRun; the Windows build's first hook)."""
    from .platform import child_env, own_data_dir
    kept = ["--data-dir", own_data_dir()] if own_data_dir() else []
    subprocess.Popen([exe, *kept], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_env())
