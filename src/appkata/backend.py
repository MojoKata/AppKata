"""The QML-facing backend: lists for each perspective, actions, and background work."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import traceback

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

import logging

from appkata_core import applog, audit, catalog, desktop, explore, foreign, install, review, sandbox, selfinstall, sync, transfer, trustfile, urls
from appkata_core import settings as settings_table
from appkata_core import versions as vcmp
from appkata_core.catalog import authority_view, short_fp
from appkata_core.db import DB, now
from appkata_core.forges import Asset
from appkata_core.http import IN_IDNA_2008, LIMIT_STATUSES, Http, SourceError, token_host_shown, token_key, two_hosts
from appkata_core import APPKATA_REPO, __version__ as APPKATA_VERSION
from appkata_core.platform import data_dir

from . import prefs as prefs_mod, wall
from .channelui import Channels
from appkata_core.pkgbackend import NeedsConfirmation as PackageNeedsConfirmation, Refused as PackageRefused

log = logging.getLogger("appkata.gui")

# what AppKata's record keeps of its own downloaded setup until it is run (install.install, R2.11.5)
PENDING_SETUP = ("pendingSetup", "pendingSha256", "pendingSignature")
# ...and, beside it, why that setup installed nothing when no window was there to say it in: one
# sentence, said once when AppKata's window next opens, then dropped (R2.11.5; keep_setup_note)
# The most messages kept for a window nobody sees (Backend._say), beside the setup's and a Quit's own
SETUP_NOTE = "setupNote"
SETUP_NOTE_KIND = "setupNoteKind"       # the kind of toast it is said as, where that isn't an error's
# ...and that a Quit the user confirmed waited for that setup: when the setup then installs and starts
# the new AppKata, that start opens no window (R2.11.5; note_quit_waited, take_quit_waited)
QUIT_WAITED = "quitWaited"


def note_quit_waited(db, waited: bool) -> None:
    """Write, or take back, in AppKata's record that a confirmed Quit waits for AppKata's own setup.
    Whether it changed the record. One transaction, as every rewrite of that record is
    (db.change_record): a start writes it too, from another process."""
    def change(rec):
        if bool(rec.get(QUIT_WAITED)) == waited:
            return None
        return {**rec, QUIT_WAITED: True} if waited else {k: v for k, v in rec.items() if k != QUIT_WAITED}
    return db.change_record(APPKATA_REPO, change) is not None


def take_quit_waited(db) -> bool:
    """Whether AppKata's record says a confirmed Quit waited for its own setup, which every start
    asks and no start leaves there: the note is dropped. It is for one start alone, the one the
    setup makes of the version it installed (app.py, quit_kept_over_update), and any other start
    finds it only when that setup installed nothing, where it means nothing any more. The start that
    takes the note out is the one that found it."""
    row = db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))
    try:
        waited = bool(row and json.loads(row["record"] or "{}").get(QUIT_WAITED))
    except (ValueError, AttributeError):
        return False
    return waited and note_quit_waited(db, False)


def keep_setup_note(db, text: str, kind: str = "error") -> bool:
    """Keep why AppKata's own setup installed nothing in AppKata's record, beside the setup, for the
    window to say when it next opens (Backend.windowShown). For an outcome that has no window to be
    said in: a Quit waited for the setup with the window closed, the window was closed to the tray,
    or the setup's reason found no AppKata running (app.py, setup_stopped_unheard). The latest one
    is the one kept, with the kind of toast it is (`kind`). False when AppKata has no record."""
    def change(rec):
        rec[SETUP_NOTE] = text
        rec.pop(SETUP_NOTE_KIND, None)
        if kind != "error":
            rec[SETUP_NOTE_KIND] = kind
        return rec
    return db.change_record(APPKATA_REPO, change) is not None


def _plain_readme(md: str) -> str:
    """A README or release notes as the window draws them (R3.4, R5.2.2): Markdown with no image and no HTML, so
    nothing is fetched for it. plainmd has the two rules its text holds, and the wall asks Qt's own reader
    whether it reads an image or HTML in what comes out, and draws no text it does (wall.shown; R5.2.3)."""
    return wall.shown(md or "")


def plain_review(md: str) -> str:
    """A review's text as the window draws it (R5.7.6): Markdown reduced as a README is, so a review shows no image
    and nothing is fetched for its words, whoever wrote them (#1107's review, P2-23, P3-1). Every place that draws
    a review takes its text through this: App Detail's rows, the earlier reviews, the review dialog's preview."""
    return wall.shown(md or "")


def markdown_fold(text_item, lines: int) -> float:
    """The height at which a Qt Quick Text's rendered Markdown shows its first `lines` lines whole and nothing of
    the next: the bottom of that line as the text is laid out, at the item's own width and fonts. 0 where the
    text has no more lines than that, and where Qt keeps no document for it: nothing to fold.

    "What's new" was folded at six times the font's line spacing, a number that is no line's edge: the font's
    spacing has a fraction (17.6875 at 13 px, 107 for six) and a laid-out line is whole pixels (18, 108 for six),
    so notes of exactly six lines were cut by a pixel and offered Show more for nothing; and a heading's line
    is taller than the text's (GitHub's "## What's Changed"), so the fold went through the middle of a bullet
    (#1042's review, P1-301 and P1-302). Read from the layout, the fold is a line's own edge whatever its
    lines are: a heading, code, an image, the space between blocks.

    A line is counted once by where it ends, so the cells of a table's row are one line."""
    from PySide6.QtGui import QTextDocument
    doc = text_item.findChild(QTextDocument) if text_item is not None else None
    if doc is None or lines < 1:
        return 0.0
    ends, block = set(), doc.begin()
    while block.isValid():
        layout = block.layout()
        at = layout.position().y()
        for n in range(layout.lineCount()):
            line = layout.lineAt(n)
            ends.add(round(at + line.y() + line.height(), 2))
        block = block.next()
    ends = sorted(ends)
    return float(-(-ends[lines - 1] // 1)) if len(ends) > lines else 0.0


def markdown_code_font(text_item, family: str) -> int:
    """Have the code in a Qt Quick Text's rendered Markdown (a code span, a code block) drawn in
    `family`, and say how many runs of code it has (R5.2.2). Qt gives Markdown's code the system's
    default fixed font, which on Windows is Courier New whatever the user set (qwindowstheme.cpp),
    a font of thin strokes: drawn as curves, as U60 drew text with the graphics card's backend, it
    filled a glyph's outline as it is, with no hinting to bring a stroke up to a pixel, and at the
    README's size it was faint with strokes missing, "default" read as "defaulL" (PR #1022's Windows
    VM run, finding 1). Text is drawn natively now (app.draw_text_natively), and code stays in the
    window's own monospace font, `Theme.mono`, the one the window's other monospace text has (Consolas on
    Windows, DejaVu Sans Mono elsewhere), by the owner's decision (U64). The system's font stays the
    fallback where `family` isn't installed.

    A Text has no property for it: the font is set in the document Qt keeps for a rich text, a
    QTextDocument that is a child of the item, which Qt makes again from the Markdown at every
    change of the text. So MarkdownText.qml calls this after each one, and the text is laid out
    once more. Where Qt keeps no such document the code stays in the system's font, and 0 says so."""
    from PySide6.QtCore import QMetaObject
    from PySide6.QtGui import QFontDatabase, QTextCharFormat, QTextCursor, QTextDocument
    doc = text_item.findChild(QTextDocument) if text_item is not None else None
    if doc is None or not family:
        return 0
    fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).families()
    ours = [family] + [f for f in fixed if f != family]
    to = QTextCharFormat()
    to.setFontFamilies(ours)
    cursor, runs, changed = QTextCursor(doc), 0, False
    block = doc.begin()
    while block.isValid():
        for r in block.textFormats():
            has = r.format.fontFamilies() or []
            if has not in (fixed, ours):        # Qt marks a code span as fixed pitch and a code block not: both have the font
                continue
            runs += 1
            if has != ours:
                cursor.setPosition(block.position() + r.start)
                cursor.setPosition(block.position() + r.start + r.length, QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(to)
                changed = True
        block = block.next()
    if changed:
        QMetaObject.invokeMethod(text_item, "forceLayout")
    return runs


_TONES: dict[str, str] = {}


def icon_tone(path: str) -> str:
    """'light' or 'dark': which plate an icon reads best on. Transparent icons with light glyphs
    (white logos) need a dark plate; dark glyphs need a light one; opaque icons look fine on either."""
    if not path:
        return ""
    if path in _TONES:
        return _TONES[path]
    from PySide6.QtGui import QImage
    img = QImage(path)
    tone = ""
    if not img.isNull():
        img = img.scaled(48, 48)
        total = lum = opaque = 0.0
        for y in range(img.height()):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                a = c.alphaF()
                total += 1
                if a > 0.05:
                    opaque += a
                    lum += a * (0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF())
        if opaque and opaque / total < 0.75:          # mostly transparent: the glyph decides
            tone = "dark" if lum / opaque > 0.6 else "light" if lum / opaque < 0.35 else ""
    _TONES[path] = tone
    return tone


def _plain(v):
    """A QML argument as plain Python. With PySide 6.9 a JS object or array reaches a "QVariant"
    slot as a QJSValue, which dict()/list() can't iterate; a scalar arrives converted. Every slot
    that takes a QVariant from QML goes through this (found by tests/test_dialog_contract.py: the
    install dialog's Save raised TypeError inside installWith and did nothing)."""
    return v.toVariant() if hasattr(v, "toVariant") else v


class Backend(QObject):
    changed = Signal()
    syncChanged = Signal()
    prefsChanged = Signal()
    busyChanged = Signal()
    toast = Signal(str, str)                     # kind, text
    # the same, for what was kept to be said: it stays until it is closed (windowShown). Its count of the others kept
    # goes apart from the message: the window writes "(+N more)" after it, as a link to the App log (R5.5.1)
    toastKept = Signal(str, str, int)
    sourcePreview = Signal("QVariant")
    trustPreview = Signal("QVariant")
    reviewSaved = Signal("QVariant")
    notify = Signal(str, str)                    # title, text (tray)
    exploreResults = Signal("QVariant")
    installPlan = Signal("QVariant")
    pickedPlan = Signal("QVariant")              # {request, plan, failed}: the plan planPicked was asked for (R4.9.2)
    inUse = Signal("QVariant")                   # {url, name, action, version}: "Close <App> to continue" (R15.9)
    _inUse = Signal("QVariant")
    msvcrtNeeded = Signal("QVariant")            # {url, name}: offer the Visual C++ run-time (R15.18.3)
    flathubNeeded = Signal("QVariant")           # {url, name, option, updates}: "Add Flathub?" (R16.3.4)
    planConfirm = Signal("QVariant")             # {url, name, action, lines, refused, ...}: a package plan to confirm (R16.3.5, R16.4.3)
    permsNeeded = Signal(str)                    # url: its update asks for more permissions (R16.6.3)
    sandboxSetupNeeded = Signal("QVariant")      # {url, name, version, choice, ...}: "Set up the sandbox?" (R17.10)
    quitConfirm = Signal("QVariant")             # {then}: "Quit while installing?", asked by Restart AppKata and Install AppKata (R1.7.3)
    hideWindow = Signal()                        # quitting waits for an install to end: the window closes now (R1.7.3)
    showWindow = Signal()                        # ...and that Quit was cancelled: the window and the tray icon are back (keepOpen)
    _setupThenInstall = Signal("QVariant")
    _setupEnded = Signal(object)                 # AppKata's own setup ended with AppKata still open: its exit code, or why it didn't start
    _planned = Signal("QVariant")                # {url, choice}: a first install with nothing to ask, from its plan's worker (R4.9.1);
                                                 # or {url, channel, updates}: one through the channel saved as the app's choice (R16.3.3)
    _added = Signal(str)                         # url: "Add and install", once the new Source is synced (R7.2)
    _flathubNeeded = Signal("QVariant")
    _planConfirm = Signal("QVariant")
    _msvcrtNeeded = Signal("QVariant")
    auditChanged = Signal()
    _refresh = Signal()
    _prefsTaken = Signal(object)                 # settings were stored, here or on a worker's thread: their names (_prefs_taken)
    _synced = Signal(object)                     # a sync's worker is done: what was to follow the sync (a callable, or None)
    _toast = Signal(str, str)
    _quitStopped = Signal(str)                   # a worker's: its install ended as one a Quit stopped (_say_stopped)
    passwordServiceNoteChanged = Signal()
    _passwordServiceAnswered = Signal(int, str)  # an opening's number, and its ask's answer: from its worker (R17.5.1)

    _pick_requests = 0                           # planPicked's requests so far: each one's number is its own

    def __init__(self, db_path: str | None = None, heal: bool = True):
        super().__init__()
        # heal=False is the screenshot tour's backend (app.py --tour), and a test's: a staged world.
        # Only such a backend takes the tour's made-up channel facts (demoChannels; CR1.6-19).
        self._staged = not heal
        self.root = data_dir()
        self.db = DB(db_path or os.path.join(self.root, "appkata.db"))
        self._prefs = prefs_mod.load()
        self.http = Http(self.db.get("tokens", {}))
        self._apps: list[dict] = []
        self._search, self._tag = "", ""
        self._busy: dict[str, dict] = {}
        self._install_lock = threading.Lock()      # one install at a time; the rest wait (R4.8.1)
        self._cancel: set[str] = set()
        self._stopped: set[str] = set()     # the downloads a Quit that waits has stopped (_unqueue): no cancel, the file stays
        self._stopped_said: list[str] = []  # what such installs said with no window to say it in (_say_stopped)
        # Quitting, or restarting (R1.7.3): no install starts and none enters its Installing phase, and the
        # one that is in it runs to its end before AppKata goes (_close_then, finish_installs). The lock makes
        # "is anything installing?" and a worker's step into that phase one question (_to_installing).
        self._closing = False
        self._closing_lock = threading.Lock()
        self._then = None           # what follows the install that is finishing: quit, restart, install AppKata
        self._quitting = False      # a Quit waits for it, with the window and the tray icon closed (says_quitting)
        # The window is on screen (windowShown, windowHidden): not at a start in the tray, where it is made and
        # not shown (Main.qml says so as it is made). None until a window has said either: a Backend with no
        # window at all, which has nothing to keep a message for (_say).
        self._window_open: bool | None = None
        # what was to be said while nobody saw the window, kept for its next opening (_say): each text once,
        # with its kind, in the order they first came
        self._kept_said: dict[str, str] = {}
        # the kept message the window says now, (kind, text), until its toast is closed (keptToastClosed),
        # and how many more its "(+N more)" counts (_say_kept)
        self._kept_shown: tuple[str, str] | None = None
        self._kept_count = 0
        # AppKata's own setup is running, started by Restart AppKata, and closes this AppKata when it
        # installs (_restart_self); and whether it has said why it didn't (setupStopped)
        # AppKata's own setup (_restart_self): begun from Restart AppKata until what it ended with has been said
        # (_setup_ended), and running for the first part of that, until its process has ended
        self._setup_begun = self._setup_runs = self._setup_said = False
        # (its exit code, AppKata's record then) from the setup's end until what it ended with has been said
        self._setup_over: tuple | None = None
        self._setup_reason = threading.Event()      # the setup has said why it installed nothing (setupStopped)
        # what is at work that is no install and can't be stopped either (_start_held): (what it is, as a
        # sentence names it; how "Quit while installing?" lists it)
        self._work: list[tuple[str, str]] = []
        self._uninstalling: set[str] = set()    # the apps an uninstall is running for (_taken)
        self._preview_assets: dict[str, list] = {}
        self._sync = sync.Progress()
        self._syncing = False
        # the syncs that follow an import, while they run; and whether a quit has stopped every sync (_stop_syncs)
        self._import_syncs: list[sync.Progress] = []
        self._syncs_stopped = False
        self._changed_owed = False      # the catalog changed while a Quit waited, and the window wasn't told (reload)
        # Add trust's previews that can still be added, by the address each was Checked for, and which opening of
        # the dialog they belong to: each holds its Check's clone in the temp place until it is added or dropped
        # (_keep_preview, _drop_previews)
        self._previews: dict[str, sync.Preview] = {}
        self._previews_lock = threading.Lock()
        self._previews_opening = 0
        # what the screens add where a launch here starts an app without Password service (R17.5.1):
        # the answer to the latest opening's ask of the bus, the openings' count, and the one answered
        self._provide_note, self._provide_opening, self._provide_answered = "", 0, 0
        self._passwordServiceAnswered.connect(self._password_service_answered)
        self._refresh.connect(self.reload)
        self._prefsTaken.connect(self._prefs_taken)
        self._synced.connect(self._after_sync)
        self._toast.connect(self._say)
        self._quitStopped.connect(self._say_stopped)
        self._inUse.connect(self.inUse)
        self._msvcrtNeeded.connect(self.msvcrtNeeded)
        self._flathubNeeded.connect(self.flathubNeeded)
        self._planConfirm.connect(self.planConfirm)
        self._setupThenInstall.connect(self._install_after_prompt)
        self._setupEnded.connect(self._setup_ended)
        self._planned.connect(self._install_planned)
        self._added.connect(self.install)
        self.busyChanged.connect(self._settle)      # from a worker's thread it is queued: _settle runs on this one
        self.ch = Channels(self.db, os.path.dirname(os.path.abspath(db_path)) if db_path else self.root)
        self._ensure_own_trust()
        self._ensure_self()
        self.reload()
        # e.g. bwrap installed since these apps were (R17.10). Off the UI thread: deciding whether
        # anything needs healing can run the bwrap probe (up to 15 s on a stuck system). Not for the
        # tour (heal=False): its world is staged, and this machine's tools mustn't change it.
        if heal:
            threading.Thread(target=self._heal_launchers_at_startup, name="heal launchers", daemon=True).start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._background_sync)
        self._arm_timer()

    def _audit(self, actor: str, kind: str, action: str, subject: str, url: str = "", detail=None) -> None:
        audit.record(self.db, actor, kind, action, subject, url, detail)
        self.auditChanged.emit()

    def _audit_after_saying(self, actor: str, kind: str, action: str, subject: str, url: str = "", detail=None) -> None:
        """An Audit entry of an end that is already said to the user, written where it can be: a write that fails
        is a line in the log, and never an error of the work that ended. For an end whose own cause may be the
        database (a move's "installed, not recorded" comes chiefly from a write of it that failed)."""
        try:
            self._audit(actor, kind, action, subject, url, detail)
        except Exception:       # noqa: BLE001 (whatever the database says: the message is said, and the thread ends as it would)
            log.exception("the Audit entry \"%s %s\" couldn't be written: %s", action, subject, detail)

    # ---------------------------------------------------------------- data
    def _ensure_self(self) -> None:
        """AppKata is a built-in Source (R2.11). Run as an AppImage, it adopts that file as
        installed by AppKata, so it can update itself like any portable app."""
        if not self.db.one("SELECT 1 FROM sources WHERE url=?", (APPKATA_REPO,)):
            self.db.x("INSERT INTO sources(url, input_url, settings, added_at) VALUES(?,?,?,?)",
                      (APPKATA_REPO, APPKATA_REPO, json.dumps({"builtin": True}), now()))
        image = os.environ.get("APPIMAGE")
        if image and os.path.isfile(image) and not self.db.one("SELECT 1 FROM installs WHERE url=?", (APPKATA_REPO,)):
            p = self.portable()
            rec = {"files": [], "links": [], "root": p.root, "target": os.path.join(p.root, "appkata"), "kept": [], "exec": image,
                   "current": {"version": APPKATA_VERSION, "path": image, "exec": image, "external": True}, "verified": "adopted",
                   "options": {"appMenu": p.app_menu, "commandLink": bool(p.command_dir), "stableName": p.stable_name}}
            self.db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
                      (APPKATA_REPO, "AppKata", APPKATA_VERSION, "", os.path.basename(image), "appimage", json.dumps(rec), now()))
            log.info("adopted the running AppImage %s", image)
        self._adopt_windows_setup()
        try:                            # a start-at-login entry left by an AppKata that is gone (R15.14; CR1, #603)
            from appkata_core import windows
            windows.clear_stale_autostart()
        except OSError as e:
            log.warning("the start-at-login entry wasn't looked at: %s", e)
        take_quit_waited(self.db)       # a start that opens AppKata: a Quit that waited for its setup is over (R2.11.5)
        if selfinstall.installed(self.db):          # links and autostart follow the stable link (R2.11.3.1)
            desktop.LAUNCH_OVERRIDE = json.loads(self.db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))["record"])["exec"]

    # ---------------------------------------------------------------- installing itself (R2.11.3.1)
    @Property("QVariant", notify=changed)
    def selfInstallOffer(self):
        """{version, image, dest} when AppKata can install itself, else null; `ask` when it should ask now."""
        image = selfinstall.running_appimage() or (getattr(self, "_demo_self_install", "") or "")
        if not image or (not getattr(self, "_demo_self_install", "") and selfinstall.installed(self.db)):
            return None
        root = self.portable().root
        if not getattr(self, "_demo_self_install", "") and os.path.realpath(image).startswith(os.path.realpath(selfinstall.target(root)) + os.sep):
            return None
        return {"version": APPKATA_VERSION, "image": image, "folder": selfinstall.target(root),
                "dest": os.path.join(selfinstall.target(root), selfinstall.STABLE),
                "ask": bool(getattr(self, "_demo_self_install", "")) or selfinstall.should_ask(self.db, root, bool(self._prefs.get("selfInstallDeclined")), image)}

    @Slot(bool)
    def installSelf(self, delete_download: bool) -> None:
        if self._busy or self._work or self._setup_runs:    # it quits this AppKata: ask as Quit does (R1.7.3; CR1, #486)
            self.quitConfirm.emit({"then": "installSelf", "deleteDownload": bool(delete_download)})
            return
        self._install_self(delete_download)

    def _install_self(self, delete_download: bool) -> bool:
        """Install AppKata, start that one and quit this one. True when this AppKata quits."""
        p = self.portable()
        try:
            rec = selfinstall.install_self(self.db, p.root, delete_download=delete_download,
                                           options={"appMenu": True, "commandLink": False, "stableName": True})
        except OSError as e:
            self._toast.emit("error", f"AppKata not installed: {e}")     # the product, as the thing (R5.5.2)
            return False
        self.auditChanged.emit()
        log.info("installed itself to %s", rec["exec"])
        selfinstall.launch(rec)
        return self._quit()

    # ---------------------------------------------------------------- quitting (R1.7.3; CR1, #486)
    # Every worker is a daemon thread, which dies wherever it is when the process ends. For a download that
    # is what R1.7.3 asks: its partial file stays, and is resumed. For an install in its Installing phase it
    # was a version folder half placed that no record names, or a package manager or installer left to
    # finish with no record of what it installed. So quitting closes the window and lets that one install
    # end: nothing new starts, nothing else reaches its Installing phase, and only then does AppKata go.
    #
    # An install is not all that a quit cut. An uninstall on its own thread (an uninstaller, a package
    # manager), the Visual C++ run-time's install and the sandbox's setup and repair were daemon threads
    # too, in no busy entry: quitting cut them wherever they were (an uninstaller run and the app's record
    # still there; a profile half installed), "Quit while installing?" wasn't asked for them, and Restart
    # AppKata started the new setup under them (CR1, #848). They are held the same way (_start_held): asked
    # about, finished first, and none started once AppKata is closing.
    #
    # So are an import while it writes what it brings (Sources, Trusts and settings, with the database half
    # written if it is cut) and the saving of a review, which writes the Trust's file, commits and pushes: a
    # quit cut them too, and nothing asked (CR1, #863). The sync that follows an import is a sync like any
    # other, and is stopped by a quit as any is.

    def _installing_now(self) -> list[str]:
        """What can no longer be stopped: the app whose install is in its Installing phase (R4.8.3), at
        most one (R4.8.1), then the other work that is held (_start_held), each by its name. The install by
        the mark _to_installing leaves and not by the phase's name: a package install that then waits for
        another package manager to finish shows as Waiting again, and is no less begun."""
        return [url for url, b in self._busy.copy().items() if b.get("committed")] + [what for what, _ in list(self._work)]

    # AppKata's own setup, while it runs (_restart_self), as a quit the user asks for names it and as
    # "Quit while installing?" lists it.
    _OWN_SETUP = ("AppKata's update", "AppKata's update (Installing…)")

    def _quit_waits(self) -> list[str]:
        """What a quit the user asks for waits for (Quit, Install AppKata): what can't be stopped, and
        AppKata's own setup while it runs (R2.11.5). The setup is verified and then held open by this
        process, and only for as long as this process lives, so a Quit that ended AppKata under a setup
        still at Windows' prompt let go of the file with the setup yet to read it, for another to be put
        in its place (CR1, #326; #845's review, B1). Only while it runs: once its process has ended the
        file is let go, and what is left is AppKata's wait for the setup's reason (_restart_self), which
        is nothing a quit finishes first. That wait counted as the setup, so for up to half a minute
        after a setup had ended Quit asked "Quit while installing?", listed "AppKata's update
        (Installing…)", and held with the window closed (#845's review, U04b2-2). The setup is in no list finish_installs reads: the
        close the setup itself asks for (Restart Manager) comes in through aboutToQuit, and waiting there
        for a setup that waits for AppKata to close would hold both for good."""
        return self._installing_now() + ([self._OWN_SETUP[0]] if self._setup_runs else [])

    def _start_held(self, what: str, shown: str, work) -> bool:
        """Start `work` on a thread of its own as work a quit waits for (R1.7.3): `what` names it in a
        sentence ("the uninstall of Demo"), `shown` in "Quit while installing?"'s list. Not while AppKata
        is closing: False, and nothing is started. Under the lock _close_then and finish_installs take, as
        _to_installing is, so the work is either seen by them or never starts."""
        held = (what, shown)
        with self._closing_lock:
            if self._closing:
                log.info("%s: not started, %s", what, self._closing_says())
                return False
            self._work.append(held)
        self.busyChanged.emit()

        def run():
            try:
                work()
            except Exception:       # noqa: BLE001
                self._ended_unexpectedly(what)
            finally:
                with self._closing_lock:
                    self._work.remove(held)
                self.busyChanged.emit()         # queued from here: _settle runs on the main thread
        threading.Thread(target=run, daemon=True).start()
        return True

    def _ended_unexpectedly(self, what: str) -> None:
        """Called where an error nothing expected has just ended a piece of work (`what`: "the uninstall of
        Demo"): it is in the log, with where it came from, before the thread ends (a start with no console has
        nowhere else to say it, and the run-time's install ended so unheard: #1107's review, P3-2), and the
        window reads everything again, its settings too, since the work may have changed part of what it shows.
        Every work a quit waits for ends here (_start_held), and the uninstall that runs in the slot. The
        reload was the run-time install's alone, so an uninstall ended by an error it doesn't name left its row
        as it was, its uninstaller run or not, until some other reload (P4-32)."""
        log.exception("%s ended by an error it didn't expect", what)
        self._refresh.emit()
        self.prefsChanged.emit()

    @staticmethod
    def _cause(e: BaseException) -> str:
        """An unexpected error as the cause in a message: its words on one line, or its kind where it has none."""
        return install.one_line(str(e)) or type(e).__name__

    def _closing_says(self) -> str:
        """Why AppKata takes nothing on while it is closing (_closing), as the start of a sentence, for
        what is refused then and has a word to say (an import, the saving of a review). A Quit is one
        reason of four, and the only one with the window closed: Restart AppKata or Install waiting
        for an install to end, AppKata's own setup running (after Restart AppKata, and still after
        Keep AppKata open), and that setup just ended, its reason awaited, close AppKata to new work
        with its window open and no Quit asked. Each was said as "AppKata is quitting", to a user who
        hadn't quit, or had just chosen Keep AppKata open (#845's review, P4-4)."""
        if self._quitting:
            return "AppKata is quitting"
        if self._then is not None:
            return "AppKata is restarting"
        if self._setup_runs:
            return "AppKata's update is being installed, which closes AppKata"
        if self._setup_begun:
            return "AppKata's update has only just ended"
        return "AppKata is quitting"        # a quit with nothing asked (finish_installs)

    def _refused_says(self, what: str, again: str) -> str:
        """What is said of work that was refused because AppKata takes nothing on (_closing): `what`
        wasn't done ("Review not saved"), then which of the four states refused it, and for the three
        that pass, when to do it `again` ("save"). In the owner's words, and by the owner's rule for a
        message: it doesn't name the app, and an error says what is wrong and what to do, tersely.
        These said "AppKata is quitting, so the review wasn't saved." and the like (CR1, #960; the
        walk thru of Dec 27, #845's item 33). The states are _closing_says's, which the App log has."""
        state, when = self._refused_why()
        return f"{what}: {state}" + (f" ({again} again{when})" if when is not None else "")

    def _refused_why(self) -> tuple[str, str | None]:
        """(which of the four states refuses new work, in _refused_says's words; and when the three that pass
        do, as the end of "(save again ...)": None for a quit, which doesn't)."""
        if self._quitting:
            return "quit in progress", None
        if self._then is not None:
            return "restart in progress", " after the restart"
        if self._setup_runs:
            return "update being installed", " once it's done"
        if self._setup_begun:
            return "update just finished", ""
        return "quit in progress", None     # a quit with nothing asked (finish_installs)

    @Property("QVariant", notify=busyChanged)
    def finishing(self):
        """What "Quit while installing?" lists beside the installs: the work a quit finishes first that is
        no install, as it is shown ("Demo (Uninstalling…)")."""
        return [shown for _, shown in list(self._work)] + ([self._OWN_SETUP[1]] if self._setup_runs else [])

    @Property(bool, notify=busyChanged)
    def quitAsks(self) -> bool:
        """Whether Quit asks first (R1.7.3): an install is running or queued, held work is running, or
        AppKata's own setup is (R2.11.5)."""
        return bool(self._busy or self._work or self._setup_runs)

    def _taken(self, url: str, say_install: bool = True) -> bool:
        """Whether this app has an uninstall running, or an install running or queued: the one question
        every action that installs, uninstalls or removes something of an app asks before it starts
        (R1.7), and it says which. An install is in the busy list, where the window sees it and hides the
        app's buttons; an uninstall was in no list an app's actions read, so a second Uninstall ran a
        second uninstaller beside the first, and an Install went ahead under it (CR1, #862).
        `say_install`: an install asking about an install says nothing, as it never did."""
        from appkata_core import wording
        a = self._app(url)
        name = a["name"] if a else "The app"
        if url in self._uninstalling:
            self._toast.emit("info", wording.say(wording.APP_UNINSTALLING, name=name))
            return True
        if url in self._busy:
            if say_install:
                self._toast.emit("info", wording.say(wording.APP_INSTALLING, name=name))
            return True
        return False

    def _to_installing(self, url: str, **more) -> None:
        """A worker's step into its Installing phase, on its own thread. Not while AppKata is closing: the
        install ends here as a cancelled one, with nothing placed. Under the lock _close_then and
        finish_installs take, so an install is either seen as Installing by them or never gets there."""
        with self._closing_lock:
            if url in self._stopped:        # a Quit stopped it, and Keep AppKata open doesn't start it again (_unqueue)
                raise install.Stopped()
            if self._closing:
                log.info("%s: not installed, %s", url, self._closing_says())
                raise install.Cancelled()
            self._busy[url] = {**self._busy.get(url, {}), "phase": "Installing", "committed": True, **more}

    def _quit(self) -> bool:
        from PySide6.QtWidgets import QApplication
        QApplication.quit()
        return True

    def _close_then(self, then) -> None:
        """Stop what can be stopped, and call `then` once nothing is in its Installing phase and AppKata's
        own setup isn't running (_quit_waits): now, when nothing is. `then` says whether AppKata quits; when
        it doesn't (the restart couldn't start), installs are open again."""
        with self._closing_lock:
            self._closing = True
        self._then = then
        self._settle()

    @Slot()
    def _settle(self) -> None:
        if self._then is None or self._quit_waits():
            return
        then, self._then = self._then, None
        if not then():
            with self._closing_lock:
                self._closing = False

    def _waited_for(self, waits: list[str]) -> str:
        """What a quit or a restart waits for first, as a sentence names it: "the update" for
        AppKata's own setup, whose label in the "Quit while installing?" list (`_OWN_SETUP`) names
        the app, as a label may and a message doesn't (R5.5.2). One place for both sentences: the
        restart's toast said "the update" and the quitting window "AppKata's update" (#1025's
        review, P1-9)."""
        return "the install that is running" if waits[0] in self._busy else "the update" if waits[0] in self._OWN_SETUP else waits[0]

    @Slot("QVariant")
    def quitConfirmed(self, how) -> None:
        """Quit AppKata in "Quit while installing?": what was asked for goes on once the install that can't
        be stopped has ended. For Quit the window closes at once; for a restart it stays, and says so."""
        how = dict(_plain(how) or {})
        waits = self._quit_waits()
        if how.get("then") in ("restart", "installSelf"):
            if waits:
                what = self._waited_for(waits)
                self._toast.emit("info", f"Restarting as soon as {what} has finished.")
            delete = bool(how.get("deleteDownload"))
            self._close_then(self._restart_self if how["then"] == "restart" else lambda: self._install_self(delete))
            return
        if waits:
            log.info("quitting once this has ended: %s", ", ".join(waits))
            self._quitting = True
            if self._setup_runs:
                # The setup may yet install, and then starts the new AppKata: the user's last word was Quit, and
                # AppKata opened again (CR1, #882). The record says a Quit waited, and that start reads it.
                note_quit_waited(self.db, True)
            self._unqueue()                 # the installs behind it are out of the queue from here, Keep AppKata open or not
            self.busyChanged.emit()         # the window, should a second start bring it back, shows only that (quittingSays)
            self.hideWindow.emit()
        elif self._setup_over:              # its setup has ended and AppKata goes before saying what it ended with
            self._keep_exit_code()
        self._stop_syncs()                  # a sync is stopped where it is, and stays so (CR1, #911)
        self._close_then(self._quit)

    def _unqueue(self) -> list[str]:
        """Take every install that still waits its turn out of the queue, as Cancel takes one out
        (cancelInstall; R4.8.3), for a Quit that was confirmed and waits (R1.7.3): each ends as a
        cancelled one when its turn comes, having downloaded nothing. A Quit only closed AppKata to
        them (_closing), which a queued install looks at when its turn comes, and its turn comes
        after the install the Quit waits for has ended: by then Keep AppKata open, which can be
        pressed only before that, had opened AppKata again, so every Keep AppKata open let every
        queued install run, where R1.7.3 says the installs a Quit stopped stay stopped (#845's
        review, U07-8, the owner's decision A). Not an install in its Installing phase, which is what
        the Quit waits for (a package's shows as Waiting again while another package manager runs,
        and is no less begun).

        An install past its turn and not yet in that phase, downloading or verifying, is stopped
        too, where it is (_stopped): it was left to go on until AppKata ended, so under a Quit that
        waited for something else and was then cancelled, it went on and installed, one more install
        a Quit had stopped that didn't stay stopped (CR1, #914). Its stop is a quit's and no cancel:
        a partial download is kept and resumed by the next install of it (R1.7.3, R4.8.2); a whole
        one, stopped while it was verified, is not kept, since no download reads it again.
        Returns what was taken out of the queue."""
        busy = self._busy.copy().items()
        out = [url for url, b in busy if b.get("phase") == "Waiting" and not b.get("committed")]
        for url in out:
            self.cancelInstall(url)
        if out:
            self._stopped.update(out)       # each says so when its turn comes: "Cancelled by app quit" (_cancelled_says)
            log.info("out of the queue, as the Quit stops them: %s", ", ".join(out))
        under_way = [url for url, b in busy if url not in out and not b.get("committed") and url not in self._cancel]
        if under_way:
            with self._closing_lock:        # as _to_installing reads it: stopped here, or already installing
                under_way = [url for url in under_way if not self._busy.get(url, {}).get("committed")]
                self._stopped.update(under_way)
            log.info("stopped where they are, a partial download kept, as the Quit stops them: %s", ", ".join(under_way))
        return out

    def _stop_syncs(self) -> None:
        """A quit stops every sync where it is, as Cancel stops one (cancelSync; R1.7.3, R9.2.1): the
        Sync button's and the timer's, and the one that follows an import; and none starts from here
        (syncNow, importFrom) until Keep AppKata open. A quit stopped none: each ran on until the
        process ended, and the one after an import was begun after the Quit that waited for the
        import, with no stop at all. On the Windows VM, a Quit confirmed during an import of 3000
        Sources saw all 3000 synced before AppKata went, 50 s later (CR1, #911). Under the lock
        importFrom's worker takes, so an import's sync is either stopped here or never starts."""
        with self._closing_lock:
            self._syncs_stopped = True
            for progress in [self._sync, *self._import_syncs]:
                progress.cancelled = True

    def _cancelled_says(self, url: str, name: str) -> str:
        """What an install that ended as a cancelled one says: one a confirmed Quit took out of the
        queue or stopped (_unqueue) says so, in the owner's words (CR1, #960), since the user
        pressed no Cancel for it; the installed app's name stays."""
        return f"{name}: Cancelled by app quit" if url in self._stopped else f"{name}: cancelled."

    def _say_cancelled(self, url: str, name: str) -> None:
        """A worker's: say that its install ended as a cancelled one, the Quit's own way when the
        Quit stopped it (_say_stopped)."""
        if url in self._stopped:
            self._quitStopped.emit(self._cancelled_says(url, name))
        else:
            self._toast.emit("info", self._cancelled_says(url, name))

    def _say(self, kind: str, text: str) -> None:
        """Say a message of the backend's, the one rule for every toast (R5.5.1): in the window, or,
        while nobody sees the window, kept and said when it next opens (_say_kept), as one message
        that stays. Nobody sees a window that is closed to the tray, minimized, made and not shown
        yet (a start in the tray), or closed by a Quit that waits; what was kept is then said once
        that Quit is cancelled (keepOpen), not in the window a second start brings back to say that
        AppKata is quitting (windowShown). Every toast comes here, a worker's and a slot's alike
        (`_toast`, which runs this on the backend's thread); the setup's notes and what a Quit
        stopped were kept by paths of their own (_tell, _say_stopped), and every other toast ran its
        4.5 s in a window nobody saw: "Demo 1.0 installed.", "Sync failed: ..." (CR1 #980).

        Both kinds are kept, an error and a confirmation; the same message once, where it first
        came, and as an error if it came as one: the message is its text, so one text that came as
        both kinds was said twice (#1025's review, P1-6). The opening says one of them and counts
        the others (_say_kept). Kept by this AppKata alone, as what a Quit stopped is: the next
        start has nothing to say of them.

        A Backend no window has told anything (`_window_open` None) has no window whose opening
        would say what was kept, so its toast is said as it comes."""
        if self._window_open is not False:
            self.toast.emit(kind, text)
            return
        if self._kept_said.get(text) != "error":
            self._kept_said[text] = kind
        log.info("AppKata's window is closed: kept for when it next opens, %s", text)

    def _say_stopped(self, text: str) -> None:
        """Say that a Quit stopped an install ("<app>: Cancelled by app quit"): in the window, or,
        where there is none to say it in, kept until there is one (_say_kept). A Quit that waits
        has closed the window, and the window a second start brings back says only that AppKata is
        quitting: the toast ran its few seconds there, and after Keep AppKata open, pressed 14 s
        later on the Windows VM, the window said nothing of the download that was stopped
        (PR #970's VM run, V6). Kept by this AppKata alone, and not in its record: when the Quit
        goes ahead, the next start has nothing to say of what the user quit."""
        if self._quitting or not self._window_open:
            self._stopped_said.append(text)
            log.info("AppKata's window is closed: said when it next opens, %s", text)
        else:
            self._toast.emit("info", text)

    @Slot()
    def keepOpen(self) -> None:
        """Keep AppKata open, in the window of a Quit that waits (Main.qml): the Quit is cancelled.
        The window and the tray icon are back, and what the Quit waited for goes on as it would have
        without it: an install to its end, AppKata's own setup still running, its file still held by
        this AppKata (_restart_self), and installs open again unless that setup is about to close it.
        A Quit that waited for a setup left at Windows' prompt waited for good, unseen, and the one
        window that showed it had no way back (CR1, #883). The installs that were queued when the
        Quit was confirmed were taken out of the queue by it (_unqueue), and stay out (R1.7.3)."""
        if not self._quitting:
            return
        log.info("the Quit is cancelled (Keep AppKata open); it waited for %s", ", ".join(self._quit_waits()) or "nothing any more")
        self._quitting, self._then = False, None
        note_quit_waited(self.db, False)        # the setup's relaunch opens AppKata again, as with no Quit (CR1, #882)
        with self._closing_lock:
            self._closing = self._setup_begun       # its own setup still closes AppKata when it installs
            self._syncs_stopped = False             # Sync works again; the syncs the Quit stopped stay stopped
        self.busyChanged.emit()         # the window is a running AppKata's again (quittingSays), and Quit asks again
        if self._changed_owed:          # what changed while the window was closed (reload)
            self._changed_owed = False
            self.changed.emit()
        self.showWindow.emit()
        self.say_kept()                 # in the window that was open, saying only that AppKata is quitting: what that Quit stopped

    def quit_asked(self) -> bool:
        """Whether a Quit was confirmed with something to wait for: the window is closed from then until
        AppKata goes, the moment between the end of what it waited for and the quit included."""
        return self._quitting

    def quit_waits(self) -> bool:
        """Whether a Quit is waiting, with the window and the tray icon closed, for what can't be stopped."""
        return bool(self._quitting and self._quit_waits())

    @Property(str, notify=busyChanged)
    def quittingSays(self) -> str:
        """What the window says, and all it shows, while a Quit waits for what can't be stopped (R1.7.3),
        or "": a second start of AppKata brings the window back in that time (says_quitting). It came
        back whole under a toast that went after a few seconds, with every button of a running AppKata
        on an AppKata that takes nothing on: Restart AppKata, pressed there, did nothing (CR1, #885).
        The class is an action offered that won't be taken, so the window offers none (Main.qml)."""
        waits = self._quit_waits()
        if not (self._quitting and waits):
            return ""
        return f"It closes as soon as {self._waited_for(waits)} has finished. Open it again after that."

    def says_quitting(self) -> bool:
        """Whether a Quit is waiting for what can't be stopped: a second start of AppKata hands over to
        this one for as long as it is there (R1.9; app.py, from_other), and the window it brings back
        is one that says only that (quittingSays), closes by itself and takes nothing on."""
        if not self.quit_waits():
            return False
        log.info("started again while quitting: the window says it waits for %s", ", ".join(self._quit_waits()))
        return True

    def finish_installs(self) -> None:
        """Every quit ends here, whatever asked for it (app.py, aboutToQuit): wait, on the main thread and
        with the window closed, for an install in its Installing phase and for held work (_start_held).
        Most often there is none: Quit and Restart AppKata have waited for it already (_close_then).
        Never for AppKata's own setup: a quit that gets here while it runs with nothing asked is the
        setup's own, closing AppKata to replace its files (Restart Manager), or the session's end, and a
        Quit of the user's has waited for the setup before it got here (_quit_waits).

        And here what AppKata's setup ended with is kept for the next start, when AppKata goes before
        _setup_ended has said it (_keep_exit_code): on the quit's own road, whatever led to it. It was
        kept by the two places that saw such a quit coming, the worker when a Quit already waited and
        quitConfirmed when the setup had already ended, and two quits came by neither (#845's review):
        - a Quit confirmed as the setup ends: quitConfirmed counts the setup as running and so keeps
          nothing, the worker then reads _quitting before quitConfirmed has set it and keeps nothing,
          and the Quit goes at once (U07-3);
        - a Quit in the wait for the setup's reason, which asks nothing (quitAsks) and so is the
          window's own Qt.quit(), never quitConfirmed; and the session's end (P4-3, the owner's
          decision A).
        The exit code was in the App log alone then, said nowhere and kept nowhere."""
        with self._closing_lock:
            self._closing = True
        self._stop_syncs()
        self._drop_previews()       # a preview nobody added: its Check's clone doesn't outlive AppKata in the temp place
        if self._setup_over:
            self._keep_exit_code()
        waits, began = self._installing_now(), time.monotonic()
        if waits:
            log.info("waiting for this to end before quitting: %s", ", ".join(waits))
        while self._installing_now():
            time.sleep(0.05)
        if waits:
            log.info("it ended after %.0f s; quitting", time.monotonic() - began)

    @Slot()
    def declineSelfInstall(self) -> None:
        """Run from here: don't ask again; ⋮ → Install AppKata… still offers it."""
        self.setPref("selfInstallDeclined", True)
        self.changed.emit()

    @Slot(str)
    def demoSelfInstall(self, image: str) -> None:
        """The tour: offer to install AppKata from a pretend download (R2.11.3.1)."""
        if getattr(self, "_demo_self_install", "") != image:
            self._demo_self_install = image
            self.changed.emit()

    def _adopt_windows_setup(self) -> None:
        """Installed with its Windows setup, AppKata adopts that installation (R2.11.5)."""
        from appkata_core.platform import OS
        if OS != "windows" or not getattr(sys, "frozen", False):
            return
        from appkata_core import windows
        # The entry of the installation this AppKata runs from: Just me and Everyone each have one, under the
        # same key in HKCU and in HKLM, and both can be there. The first found was taken, which is HKCU's.
        mine = [x for x in windows.uninstall_entries().values() if x["key"] == windows.APPKATA_UNINSTALL_KEY]
        # Each folder by the name Windows itself has for it (realpath: its long names, through any link): a start
        # by a short name, `C:\PROGRA~1\AppKata\appkata.exe`, matched neither entry by its text and took the
        # first, so the Everyone copy's record said "me", and its next update would have been run with
        # /CURRENTUSER (CR1, #895).
        def place(folder: str) -> str:
            return os.path.normcase(os.path.realpath(folder))
        here = place(os.path.dirname(os.path.abspath(sys.executable)))
        e = next((x for x in mine if x.get("InstallLocation") and place(x["InstallLocation"]) == here), mine[0] if mine else None)
        if not e:
            return
        scope = "everyone" if e["hive"] == "HKLM" else "me"
        row = self.db.one("SELECT version, record FROM installs WHERE url=?", (APPKATA_REPO,))
        old = json.loads(row["record"] or "{}") if row else {}
        # The scope is where AppKata is installed now, read at every start, and not what the record says. The
        # record is in the user's data folder, which outlives an uninstall: after Everyone was uninstalled and
        # Just me installed at the same version, the record was adopted already and kept "everyone" with
        # HKLM's entry, so the next update's setup would have been run with /ALLUSERS (CR1, #887).
        if row and old.get("entry") and (old.get("scope"), old["entry"].get("hive")) != (scope, e["hive"]):
            log.info("AppKata is installed for %s now (its record said %s): the record follows", scope, old.get("scope"))
            old = self.db.change_record(APPKATA_REPO, lambda rec: {**rec, "entry": e, "scope": scope}) or old
        # A downloaded setup of AppKata's own (pendingSetup, with what it was verified by) is one of three
        # things at a start, and each start says which (CR1, #846):
        # - the one that installed the version now running: done with. Its fields stayed in the record for
        #   good, and its file (about 36 MB) in the updates folder until the next update's download;
        # - a newer version's, still there: it waits for Restart AppKata, and the record is left as it is.
        #   It was adopted over instead, at the first start after the download: the button went, and the
        #   file stayed with no record naming it;
        # - anything else (its file gone, or AppKata installed by hand since, as another version): forgotten
        #   with the adoption below, and its file deleted.
        waiting = old.get("pendingSetup") or ""
        if row and old.get("entry"):
            if row["version"] == APPKATA_VERSION:
                if waiting:
                    def done_with(rec):
                        kept = self._without_setup(rec)
                        kept.pop(SETUP_NOTE, None)      # why an earlier try installed nothing: it is installed now
                        kept.pop(SETUP_NOTE_KIND, None)
                        return kept if kept != rec else None
                    kept = self.db.change_record(APPKATA_REPO, done_with) or old
                    if "pendingSetup" not in kept:
                        log.info("AppKata %s is installed: its downloaded setup %s is deleted", APPKATA_VERSION, waiting)
                return
            if waiting and os.path.isfile(waiting) and vcmp.newer(row["version"], APPKATA_VERSION):
                return
        rec = {"installer": "inno", "entry": e, "scope": scope, "selfSetup": True,
               "verified": "adopted", "files": [], "links": [], **{k: v for k, v in self._without_setup(old).items() if k in PENDING_SETUP}}
        self.db.x("INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
                  (APPKATA_REPO, "AppKata", APPKATA_VERSION, "", "", "exe", json.dumps(rec), now()))
        log.info("adopted AppKata %s installed by its setup (%s)", APPKATA_VERSION, rec["scope"])

    @staticmethod
    def _without_setup(rec: dict) -> dict:
        """AppKata's record less its downloaded setup, whose file is deleted. A file that can't be deleted
        just now stays named, by its path alone: nothing runs a setup with no SHA-256 kept
        (install.start_own_setup), and the next start, which finds it in the record, deletes it then.
        Windows refuses the delete while a program has the file open, and the setup that just installed
        this AppKata can be one: its first process still runs when it starts the new AppKata. The record
        forgot the setup all the same, and its 36 MB stayed in the updates folder with no start to try
        again, until the next update's download (#845's review, B5)."""
        path = rec.get("pendingSetup") or ""
        kept = {k: v for k, v in rec.items() if k not in PENDING_SETUP}
        try:
            if path:
                os.remove(path)
        except OSError as e:
            if os.path.lexists(path):
                log.warning("couldn't delete AppKata's downloaded setup %s: %s", path, e)
            if os.path.isfile(path):            # a folder there is no setup, and no start could delete it
                kept["pendingSetup"] = path
        return kept

    def _forget_pending_setup(self, rec: dict) -> None:
        """AppKata's downloaded setup can't be run (install.start_own_setup): AppKata is again the
        version that runs, with its update to install, so "update again" is there to press. The
        record went on naming the new version, whose only button was Restart AppKata, and that
        one could only say the same again.

        Only the setup's keys go, from the record as it is now and in one transaction
        (db.change_record). `rec`, which the caller read before its own work, was written back
        whole less the setup, and what another process had written meanwhile went with it
        (CR1, #979; P1-3's class). It is read here for the log line alone."""
        log.warning("AppKata's downloaded setup %s is not run and is forgotten", rec.get("pendingSetup"))
        self.db.change_record(APPKATA_REPO, self._without_setup)
        self.db.x("UPDATE installs SET version=? WHERE url=?", (APPKATA_VERSION, APPKATA_REPO))
        self.reload()

    @Slot()
    def restartSelf(self) -> None:
        """Start the newly installed AppKata and quit this one (R2.11.3)."""
        if self._setup_begun:           # its setup is running, and closes this AppKata: no second one beside it
            return
        if self._busy or self._work:    # it quits this AppKata: ask as Quit does (R1.7.3; CR1, #486)
            self.quitConfirm.emit({"then": "restart"})
            return
        self._close_then(self._restart_self)

    # How long a setup that has ended is given to say why it installed nothing (seconds): it says so
    # through an AppKata it starts just before it ends (--setup-stopped), which takes a moment to get here.
    # A setup that refused before it changed anything (exit code 7, appkata.iss's PrepareToInstall) is the
    # one that has a reason to say, and the AppKata that brings it is a whole start of appkata.exe: on a
    # slow disk, or with the new process being scanned, that is more than the 3 seconds all of them got,
    # and the exit code's line, wrong for it, was said first and the reason after it (#845's review,
    # U01-5). The wait ends when the reason is here, so the longer one costs only a setup that never says.
    # A setup that stopped while it installed says why too (appkata.iss's DeinitializeSetup, `failed`), and most
    # often to no AppKata, having closed this one; one it left open (Restart Manager couldn't close it, and the
    # first file was in use) waits for that reason as for a refusal's, so the exit code's line isn't said before
    # it (CR1, #869). Inno Setup's exit codes for it: 4, a fatal error while installing, and 5, an install the
    # user or an error's default answer ended.
    SETUP_REASON_WAIT = 3.0
    SETUP_REFUSAL_WAIT = 30.0
    SETUP_REFUSED = 7
    SETUP_FAILED = (4, 5)

    def _restart_self(self) -> bool:
        """True when this AppKata is closing: it quits, or (Windows) its setup is running and closes it."""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))
        rec = json.loads(row["record"] or "{}") if row else {}
        if rec.get("pendingSetup"):         # Windows: run the new setup silently; it starts AppKata again (R2.11.5)
            # AppKata doesn't quit: the setup closes it (Restart Manager), once it is allowed to install and
            # just before it replaces a file. AppKata quit as soon as the setup had started, and for Everyone
            # the setup asks for administrator rights after that (CR1, #593): a prompt that was declined, or
            # a setup that stopped for any other reason, left AppKata closed with no update and nothing said
            # (CR1, #638). So a worker starts the setup and waits for it, and a setup that ends with this
            # AppKata still open has installed nothing (_setup_ended). Until then AppKata is closing: no
            # install starts under a setup that is about to end it.
            if self._setup_begun:
                return True
            self._setup_begun, self._setup_runs, self._setup_said, self._setup_over = True, True, False, None
            self._setup_reason.clear()
            self.busyChanged.emit()         # Quit asks from here on (quitAsks), and lists the setup
            scope = "/ALLUSERS" if rec.get("scope") == "everyone" else "/CURRENTUSER"

            def work() -> None:
                try:
                    # only while it is still the file that was verified when it was downloaded (CR1, #326), and never
                    # elevated by AppKata: for Everyone the setup asks Windows itself, so the new AppKata it starts
                    # runs as the user (CR1, #593)
                    end = install.start_own_setup(rec, f"/VERYSILENT /SUPPRESSMSGBOXES /NORESTART {scope} /RELAUNCH=1")
                    if end != 1223:     # 1223: nothing was started (Windows' own warning for the file, declined: _say_setup_end)
                        # It has ended and its file is let go: Quit asks nothing for it from here, and a Quit
                        # that waited for it goes ahead now (_settle, queued to the main thread), with the exit
                        # code in the App log. Installs stay closed until _setup_ended has said the rest.
                        log.info("AppKata's setup ended with exit code %s and this AppKata is still open", end)
                        # That Quit ends AppKata before _setup_ended is reached, so what it would have said is
                        # kept from here for the next start, unless the setup's own reason is in already. A
                        # reason that comes later, to this AppKata or to none, takes its place (R2.11.5; CR1, #889).
                        self._setup_over = (end, rec)
                        if self._quitting:
                            self._keep_exit_code()
                        self._setup_runs = False
                        self.busyChanged.emit()
                        self._setup_reason.wait(self.SETUP_REFUSAL_WAIT if end in (self.SETUP_REFUSED, *self.SETUP_FAILED) else self.SETUP_REASON_WAIT)
                except Exception as e:      # noqa: BLE001  (whatever kept it from starting is said, and AppKata is open again)
                    end = e
                self._setupEnded.emit(end)
            threading.Thread(target=work, daemon=True, name="own-setup").start()
            self._toast.emit("info", "Update starting: the app closes while it installs, and opens again.")
            return True
        # ...or the one this AppKata is, installed by its setup with no setup waiting: the setup installed and
        # left this AppKata open (_say_setup_end, exit code 0), and the new version is at the same path
        exe = rec.get("exec", "") or (sys.executable if rec.get("selfSetup") and getattr(sys, "frozen", False) else "")
        if not exe or not os.path.exists(exe):
            self._toast.emit("error", "Restart failed: new version not found")
            return False
        log.info("restarting into %s", exe)
        selfinstall.start_again(exe)            # as a start by the user: nothing this process set for itself goes with it
        return self._quit()

    def _setup_ended(self, end) -> None:
        """AppKata's own setup is not running and this AppKata is still open, so nothing was installed:
        say why, and be open for installs again. `end` is what the worker got: the setup's exit code,
        1223 when Windows' own prompt for the file was declined, or the error that kept it from starting.
        With a Quit waiting for the setup (_quit_waits) the order is another (#845's review, N2, P3-1):
        - a setup that ended with an exit code let that Quit go from the worker, when its process ended
          and before the wait for its reason (_restart_self), so AppKata has quit and this is not reached:
          the App log has the worker's line with the exit code, and the worker kept the sentence for the
          next start. A reason that arrives after AppKata has gone is kept by the start that brings it
          (app.py, setup_stopped_unheard; CR1, #889);
        - 1223 and an error that kept the setup from starting come here with AppKata still running, its
          window closed: every branch says its cause in the App log and keeps its sentence for the next
          start in place of the toast (_tell), and AppKata quits from the signal at the end.
        The user's Quit is kept either way, and the next start still has the setup (R2.11.5).
        The setup waits for the next Restart AppKata, one that couldn't be checked too (SetupUnchecked),
        but one that is no longer the file that was verified."""
        self._setup_begun = self._setup_runs = False
        self._setup_over = None
        if self._then is None:          # no quit waits for it (_quit_waits): open for installs again
            with self._closing_lock:
                self._closing = False
        # Whatever saying it runs into (the record unreadable, the database refusing the write that forgets a
        # changed setup), a quit that waited for the setup still goes ahead: it settles only from the signal
        # below, which was this function's last line, so an error before it left AppKata running unseen, its
        # window and tray icon closed, for good (#845's review, U04b2-4).
        try:
            self._say_setup_end(end)
        except Exception:               # noqa: BLE001  (logged, and the quit is not held by it)
            log.exception("saying how AppKata's setup ended (%r)", end)
        finally:
            self.busyChanged.emit()     # Quit asks nothing for it now, and a quit that waited for it goes ahead (_settle)

    def _say_setup_end(self, end) -> None:
        row = self.db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))
        rec = json.loads(row["record"] or "{}") if row else {}
        if isinstance(end, install.SetupChanged):
            # the cause, which three of them had in no log: the file gone, no checksum kept, changed after the
            # check. The line that forgets the setup says what became of it, not why (#845's review, P3-2)
            log.warning("AppKata's downloaded setup wasn't run: %s", end)
            self._forget_pending_setup(rec)
            self._tell(str(end))
        elif isinstance(end, install.SetupUnchecked):       # not run, and kept: it says nothing of the file
            log.warning("AppKata's downloaded setup couldn't be checked and wasn't run: %s", end)
            self._tell(str(end))
        elif isinstance(end, Exception):
            if isinstance(end, OSError):    # in the App log as every other end is (R2.11.5)
                log.warning("Windows couldn't start AppKata's setup: %s", end)
            else:
                log.error("starting AppKata's setup: %r", end)
            self._tell(f"Update not installed: setup not started ({end}). Restart to try again")
        elif end == 1223:
            # Windows asked about the setup before starting it and was told no: it started nothing, and says
            # so by its answer and not by an error (CR1, #638). Declining cancels the restart (R15.2).
            # The one prompt that ends so is Windows' own for the file, before any process of the setup's
            # exists: its warning for a downloaded file (the Mark of the Web, R15.7), which
            # windows.shell_execute returns as 1223. It is not the prompt for administrator rights of an
            # update for Everyone: the setup is started without them and asks Windows itself, so that
            # prompt, declined, ends the setup's own process, with Inno Setup's exit code 2, which is said
            # below (_exit_code_says). On the Windows 10 VM a declined UAC prompt gave 2 four times of
            # four and never 1223 (CR1, #910).
            log.info("Windows' prompt for AppKata's setup was declined; not restarting")
            self._tell("Update not installed: Windows' prompt declined. Restart to try again")
        elif self._setup_said:
            log.info("AppKata's setup ended with exit code %s, having said why", end)
        elif end == 0:
            # It installed, and didn't close this AppKata: the version that runs is the old one until a restart
            # (R2.11.5). Said through _tell as every other end is, so that a window closed to the tray has it when
            # it is next opened: this one emitted its toast itself, into a window nobody saw, and kept nothing
            # (#845's review, P5-2; CR1, #916). Not under a Quit that waits: the next start is that restart.
            log.warning("AppKata's setup ended with exit code 0 and didn't close this AppKata")
            # The setup has done its work, so it is forgotten, its file with it: the record names the installed
            # version and no setup, and Restart AppKata starts that version (_restart_self). It went on naming
            # the setup, so the button "Restart to finish update" points at ran the setup a second time, for
            # Everyone with a second UAC prompt (PR #970's review, P1-10).
            self.db.change_record(APPKATA_REPO, self._without_setup)
            if not self._quitting:
                self._tell("Restart to finish update", "info")
        else:
            # the setup's own prompt for administrator rights declined (Everyone), or a failure of its own
            log.warning("AppKata's setup ended with exit code %s and installed nothing", end)
            self._tell(self._exit_code_says(end, rec))

    # Inno Setup's exit code for a setup that was cancelled before it installed anything, which is how its
    # own prompt for administrator rights ends when it is declined (an update for Everyone).
    SETUP_CANCELLED = 2

    @classmethod
    def _exit_code_says(cls, end, rec: dict) -> str:
        """What is said of a setup that ended with an exit code and installed nothing (R2.11.5), by what the
        code means. Exit code 2 is Inno Setup's for a setup cancelled before it installed anything, and
        for Everyone that is the setup's own UAC prompt, declined; any other is a failure of the setup's.
        One sentence stood for all of them, for Everyone "Windows' prompt for it was declined, or the
        setup failed", which is less than the code says, and the branch that said a declined prompt
        outright (1223) was one a declined UAC prompt never reached (CR1, #910)."""
        if end == cls.SETUP_CANCELLED:
            why = "Windows' prompt declined or setup cancelled" if rec.get("scope") == "everyone" else "setup cancelled"
        else:
            why = "setup failed"
        return f"Update not installed: {why} (exit code {end}). Restart to try again"

    def _keep_exit_code(self) -> None:
        """Keep, for the next start, what AppKata's setup ended with: for a quit that goes before
        _setup_ended has said it. Not exit code 0, which installed, and not when the setup's own reason
        is in, which says more. Under the database's lock, as setupStopped sets that, so that of the two
        the reason is the one kept, whichever thread comes first."""
        with self.db.lock:
            over = self._setup_over
            if over and over[0] != 0 and not self._setup_said:
                keep_setup_note(self.db, self._exit_code_says(*over))

    def _tell(self, text: str, kind: str = "error") -> None:
        """Say why AppKata's own setup installed nothing: in the window, or, where there is no window
        to say it in, kept in AppKata's record for the window to say once when it next opens
        (R2.11.5; windowShown). There is none while a Quit waits with the window closed
        (quitConfirmed): it was a toast in a hidden window of an AppKata about to go, so the user who
        had pressed Restart AppKata and then Quit was never told (#845's review, N2). Nor while the
        window is closed to the tray (R1.7.1) with no Quit: the toast ran its few seconds in a window
        nobody saw, and nothing was kept for the window's next opening (#845's review, U07-7, the
        owner's decision A). With no record to keep it in, which a setup's AppKata always has, it is
        a toast after all."""
        if self._quitting:
            keep_setup_note(self.db, text, kind)
        elif not self._window_open and keep_setup_note(self.db, text, kind):
            log.info("AppKata's window is closed: said when it next opens, %s",
                     "why its setup installed nothing" if kind == "error" else "what its setup ended with")
        else:
            self._toast.emit(kind, text)

    @Slot()
    def windowShown(self) -> None:
        """AppKata's window has opened (Main.qml): what was kept for it is said, once, and dropped. That
        is why AppKata's own setup installed nothing, where it had no window to be said in (R2.11.5;
        keep_setup_note): at a start, or when a window closed to the tray, or minimized, is opened
        again. Not while a Quit waits: that window says only that AppKata is quitting.

        It is said as a toast that stays until it is closed (toastKept), where a toast about what
        AppKata is doing now goes by itself after a few seconds. What was kept is about an earlier
        run, or a time nobody was looking, and it is said as the window is still opening: as an
        ordinary toast it was gone in 4.5 s, the only telling of why the update didn't install, and
        the record had dropped it (CR1, #912, the owner's decision A)."""
        self._window_open = True
        if not self._quitting:
            self._say_kept()

    def say_kept(self) -> None:
        """Say what was kept for the window in a window that is open now: for what is kept while it
        is open by something that isn't this AppKata's own telling, which is what an earlier start
        left, taken up for a start this AppKata took (app.py, from_other). It stayed in the record
        until the window was next opened, in front of a window that was open (PR #970's VM run, V4)."""
        if self._window_open and not self._quitting:
            self._say_kept()

    def _say_kept(self) -> None:
        """Say what was kept for the window, once, as one message that stays (toastKept): what the
        record has of AppKata's own setup, what a Quit stopped while there was no window to say it
        in (_say_stopped), and every other message of that time (_say), in that order.

        One message and a count, never several joined (the owner's answer to #1025's review, P1-12:
        "don't join messages, just start adding '(+N more in the App log)' when a second message
        arrives"). The window says the first error among them, else the first of them; every other
        one only counts, in "(+N more)" after it, which the window writes from the count given
        apart from the message, as a link that runs Show app log (showAppLog) and closes the toast
        (the owner, Dec 29: "reduce the text to '(+N more)'", the count a link to the App log).
        While that toast is still on screen
        (it stays until it is closed, through any closing and opening of the window:
        keptToastClosed), what is kept meanwhile is not said in its place at the next opening, as
        it was (`keptToast.show` wrote the newer text over one nobody had closed): the text stays
        and N counts up. The App log has each message that only counted, as not said. They were
        joined by " · " up to five, with a count of those dropped (CR1 #980): a line as long as the
        window, of which the first was read.

        What a Quit stopped is in no record, only in this AppKata's list, so the list is emptied
        only once the record's work is over, and that work's failing ends neither: the list was
        emptied first, and a record that couldn't be read or rewritten then (a busy database, an
        I/O error) raised with the names in no variable, said at no opening (PR #970's review,
        P2-4). The record's note stays where it is then, for the next opening."""
        said = {}

        def take(rec):
            if SETUP_NOTE not in rec:
                return None
            said["text"], said["kind"] = rec.pop(SETUP_NOTE), rec.pop(SETUP_NOTE_KIND, None)
            return rec
        try:
            row = self.db.one("SELECT record FROM installs WHERE url=?", (APPKATA_REPO,))
            if row and SETUP_NOTE in (row["record"] or ""):     # no transaction for the window's every opening
                self.db.change_record(APPKATA_REPO, take)
        except Exception:       # noqa: BLE001
            log.exception("reading what the record kept for the window: it stays there for the next opening")
            said = {}           # nothing was taken from the record: a rewrite that raised wrote nothing
        stopped, self._stopped_said = self._stopped_said, []
        if stopped:
            names = [text.rpartition(": Cancelled by app quit")[0] for text in stopped]
            stopped = [f"{', '.join(names)}: Cancelled by app quit"]
        text = said.get("text")
        kind = said["kind"] if said.get("kind") in ("info", "error") else "error" if said else "info"
        # ...and every other message that came while nobody saw the window (_say), after those two
        others, self._kept_said = self._kept_said, {}
        kept = ([(kind, str(text))] if text is not None else []) + [("info", t) for t in stopped] + [(k, t) for t, k in others.items()]
        if not kept:
            return
        first = self._kept_shown is None
        if first:
            self._kept_shown = next((m for m in kept if m[0] == "error"), kept[0])
            self._kept_count = 0
            kept.remove(self._kept_shown)
            if text is not None and self._kept_shown[1] == str(text):
                log.info("said as the window opens, %s: %s", "why AppKata's setup installed nothing" if kind == "error"
                         else "what AppKata's setup ended with", text)
        unsaid = list(dict.fromkeys(t for _, t in kept if t != self._kept_shown[1]))
        for t in unsaid:
            log.info("not said in the window, which says one message and counts this one: %s", t)
        self._kept_count += len(unsaid)
        if first or unsaid:
            self.toastKept.emit(self._kept_shown[0], self._kept_shown[1], self._kept_count)

    @Slot()
    def keptToastClosed(self) -> None:
        """The message that stays was closed, by its x or by its count's link (Main.qml): the next
        opening with something kept says a message of its own, and counts from nothing."""
        self._kept_shown, self._kept_count = None, 0

    @Slot()
    def windowHidden(self) -> None:
        """AppKata's window has closed (Main.qml): to the tray, or for a Quit that waits, or it is
        minimized. Until it opens again there is no window to say anything in (_tell)."""
        self._window_open = False

    @Slot(str)
    def setupStopped(self, why: str) -> None:
        """AppKata's own setup installed nothing and started AppKata again, saying why (`--setup-stopped`,
        app.py), which reaches this AppKata, still open: the user who pressed Restart AppKata is told.
        The setup still waits, so the button is there to press again (R2.11.5; CR1, #671).

        A reason has a reason's form (install.setup_reason_named; R2.11.5), known here or not, and the App log
        names it by its word. A value of another form is no reason, and changes nothing here: nothing is told,
        and the wait for the setup's exit code goes on. The hand-over's line has said its kind already
        (app.brought). The slot holds that itself, whoever calls it: it took any value as a reason this version
        doesn't know, ended the wait and told the user the sentence for one, with the form held only by
        its one caller (#1107's review, P4-22). What came over AppKata's socket was once written as it came:
        any process that reaches the socket could put a line of its choosing into the App log, as long as it
        liked and with line breaks of its own, each one starting a line that reads as AppKata's (CR1 #1016)."""
        named = install.setup_reason_named(why)
        if not named:
            return
        with self.db.lock:              # the worker's own note for a Quit that waits, if it comes, comes before this one
            self._setup_said = True
        self._setup_reason.set()
        log.warning("AppKata's setup installed nothing: %s", named if named in install.SETUP_STOPPED else
                    f"a reason this version doesn't know ({named})")
        self._tell(install.setup_stopped_says(named))           # (the one sentence for a reason this version doesn't know: P2-30)

    @Property(str, constant=True)
    def selfUrl(self):
        return APPKATA_REPO

    @Slot(int, int)
    def setTrustScore(self, tid: int, score: int) -> None:
        """A Trust's Score, 1–5 stars, weights its reviews (R10.6.2)."""
        score = max(1, min(5, int(score)))
        t = self.db.one("SELECT name, url, own FROM trusts WHERE id=?", (tid,))
        if not t or t["own"]:
            return
        self.db.x("UPDATE trusts SET score=? WHERE id=?", (score, tid))
        self._audit("you", "trust", "set the Score of", t["name"], t["url"], {"score": score})
        self.reload()

    def _ensure_own_trust(self) -> None:
        p = self._prefs.get("reviewPath")
        if p:
            tid = sync.own_trust(self.db, p)
            sync.sync_own(self.db, tid)

    @Slot()
    def reload(self) -> None:
        self._apps = catalog.build(self.db, runs_sandboxed=self._runs_sandboxed)
        from appkata_core.platform import OS
        runtime = ""
        if OS == "windows" and any(a.get("msvcrt") for a in self._apps):
            from appkata_core.windows import msvcrt_installed
            runtime = msvcrt_installed()
            self._msvcrt_settle(runtime)        # (before the chips: a restart state that is over is read as its install owed)
        demo_rt = getattr(self, "_demo_msvcrt", set())
        for a in self._apps:
            if a["url"] in demo_rt:             # the tour (R15.18)
                a["msvcrt"] = True
            # missing, or older than the app needs, which counts as missing (R15.18.2; CR1, #650), unless the offered
            # install has already left it older for this app: then the chip still says older, and offers nothing
            state = self._msvcrt_state(a["url"], runtime, a.get("msvcrtNeeds", "")) if a.get("msvcrt") else ""
            a["msvcrtMissing"] = bool(a.get("msvcrt") and (a["url"] in demo_rt or state in ("missing", "older")))
            a["msvcrtOlder"] = state in ("older", "still-older") and a["url"] not in demo_rt
            a["msvcrtRestart"] = state == "restart" and a["url"] not in demo_rt       # its install waits for a restart of Windows
            a["iconTone"] = icon_tone(a["icon"])
            if a.get("self") and getattr(self, "_demo_self_updated", False):     # the tour: just after a self-update
                a.update(installed=a["version"], state="installed", updateTo="", restartNeeded=True, selfManaged=True)
        if self.ch.fake and self.ch.fake.get("installs"):
            self._demo_channel_installs()
        # While a Quit waits, the window is closed and shows only that when it is brought back (quittingSays):
        # it isn't told, and Keep AppKata open tells it (keepOpen). Telling it rebuilds every screen that lists
        # apps, on this thread, and the quit is queued behind that: the Catalog makes a tile for each app, about
        # 10 ms and 1.4 MB each, so after an import of 3000 Sources a Quit that had waited for the import went
        # half a minute after it (CR1, #911; measured on Linux at 250, 500 and 1000 Sources).
        if self._quitting:
            self._changed_owed = True
        else:
            self.changed.emit()

    def _demo_channel_installs(self) -> None:
        """The tour alone (demoChannels): show some apps as installed from a package channel, from
        the tour's made-up channel facts, without touching the database (R16)."""
        from appkata_core.autoupdate import Detection
        det = Detection.from_dict(self.ch.fake.get("autoupdate") or {})
        for url, ov in self.ch.fake["installs"].items():
            a = self._app(url)
            if not a:
                continue
            meta = self.db.one("SELECT releases FROM apps WHERE url=?", (url,)) or {}
            releases = [r for r in json.loads(meta.get("releases") or "[]") if not r.get("prerelease")]
            idx = min(int(ov.get("release", 0)), max(0, len(releases) - 1))
            version = ov.get("version") or (releases[idx]["version"] if releases else "")
            rec = dict(ov["record"])
            if ov.get("pendingRelease") is not None and releases:
                rec["pending"] = {**(rec.get("pending") or {}), "version": releases[int(ov["pendingRelease"])]["version"],
                                  "projectVersion": releases[int(ov["pendingRelease"])]["version"]}
            chk = ((self.ch.fake.get("checks") or {}).get(url) or {}).get(rec["channel"])
            chv = catalog.channel_view(rec, version, releases, det, chk)
            state, upd = "installed", ""
            if chv["updates"] == "system":
                state = "system"
            elif chv["updates"] != "held" and chv["pending"]:
                state, upd = "update", chv["pending"]
            a.update(installed=version, installKind=rec["channel"], ch=chv, state=state, updateTo=upd, foreign="",
                     permsGrow=bool(chv["addedPerms"]), held="", pinned="", tourTip=bool(ov.get("tip")),
                     newer=bool(state == "system" and releases and vcmp.newer(releases[0]["version"], version)))

    @Slot(bool)
    def demoChannels(self, on: bool) -> None:
        """The tour alone: made-up channel facts from <data folder>/demo-channels.json
        (scripts/demo_data.py) for its channel screens. A backend that isn't the tour's does nothing
        here, whatever its data folder holds: the facts are links, link checks and a Recommended card
        nobody made, and Install on such a card is real (CR1.6-19)."""
        if not self._staged:
            return
        from .channelui import load_demo_file
        want = load_demo_file(self.ch.data_dir) if on else None
        if bool(self.ch.fake) != bool(want):
            self.ch.fake = want
            self.reload()

    def _sorted(self) -> list[dict]:
        return catalog.sort(self._apps, self._prefs.get("sort", "trust"))

    @Property("QVariant", notify=changed)
    def catalogItems(self):
        items, _ = catalog.visible(self._sorted(), self._search, self._tag)
        return items

    @Property(int, notify=changed)
    def vetoedShown(self):
        return catalog.visible(self._apps, self._search, self._tag)[1]

    @Property(int, notify=changed)
    def catalogCount(self):
        return len([a for a in self._apps if not a["vetoed"]])

    @Property(str, notify=changed)
    def search(self):
        return self._search

    @Property(str, notify=changed)
    def tag(self):
        return self._tag

    @Slot(str)
    def setSearch(self, s: str) -> None:
        if s != self._search:
            self._search = s
            self.changed.emit()

    @Slot(str)
    def setTag(self, t: str) -> None:
        self._tag = "" if t == self._tag else t
        self.changed.emit()

    @Slot(str)
    def selectTag(self, t: str) -> None:
        """A tag chip clicked on a tile or review: filter the Catalog by it (R12.2)."""
        self._tag = t
        self.changed.emit()

    @Property("QVariant", notify=changed)
    def topTags(self):
        counts: dict[str, int] = {}
        for a in self._apps:
            if not a["vetoed"]:
                for t in a["tags"]:
                    counts[t] = counts.get(t, 0) + 1
        return [t for t, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    @Property("QVariant", notify=changed)
    def installedItems(self):
        inst = [a for a in self._apps if a["state"] in ("installed", "update", "held", "pinned", "selfupdating", "system")]
        return sorted(inst, key=lambda a: (a["state"] != "update", a["name"].lower()))

    @Property(int, notify=changed)
    def updateCount(self):
        return len([a for a in self._apps if a["state"] == "update"])

    @Property("QVariant", notify=changed)
    def sourceItems(self):
        by = {a["url"]: a for a in self._apps}
        out = []
        for s in self.db.all("SELECT * FROM sources ORDER BY added_at, url"):
            a = by.get(s["url"])
            if not a:
                continue
            st = json.loads(s["settings"] or "{}")
            meta = self.db.one("SELECT error, error_code, error_extra FROM apps WHERE url=?", (s["url"],)) or {}
            builtin = bool(st.get("builtin")) or s["url"] == APPKATA_REPO
            out.append({**a, "trackOnly": bool(st.get("track_only")), "inputUrl": s["input_url"],
                        "errorText": self._error_text(meta), "builtin": builtin,
                        # a project that moved: where to, for the row's Update URL (R2.10); the built-in Source's is the code's own
                        "newUrl": "" if builtin else self._moved_to(meta, s["url"])})
        return out

    @staticmethod
    def _moved_to(meta: dict, url: str) -> str:
        """The address a `Renamed` error names for the Source at `url`, as a Source's own (urls.parse), where
        Update URL may take the Source there (R2.10.1); "" for any other error, or an address it may not.

        The address is what the Source's forge answered, and a forge's rename stays on the forge: Update URL
        takes only a forge's address (as Add source does: no local path, no `nostr:`), on the Source's own
        host, whose path is URL characters alone. Any address urls.parse read was taken, so one answer
        from the forge and one click made a path of this computer, another host, or a machine of the user's
        own network the Source's address, which every later Sync then asked as the Source's own host, the
        one a redirect is refused (R9.2.2; PR #1096's review, P1-13)."""
        if (meta.get("error_code") or "") != "Renamed":
            return ""
        try:
            new = urls.parse(str(json.loads(meta.get("error_extra") or "{}").get("new_url") or ""))
            own = urls.parse(url)
        except (ValueError, TypeError, AttributeError):
            return ""
        if new.kind != "forge" or own.kind != "forge" or new.host != own.host or not re.fullmatch(r"[A-Za-z0-9._~/-]+", new.path):
            return ""
        return new.url

    def _error_text(self, meta: dict) -> str:
        code = meta.get("error_code") or ""
        if not code:
            return ""
        extra = json.loads(meta.get("error_extra") or "{}")
        if code == "RateLimited":
            import datetime as dt
            t = dt.datetime.fromtimestamp(extra.get("reset", 0)).strftime("%H:%M")
            # the hint is for a forge's own rate limit, which a token raises. A forge that is
            # overloaded or being maintained says when to come back as well (a 503 with a
            # Retry-After), and no token changes that: its row says until when, and no more
            # (CR1 #277)
            hint = " · add a token in Settings" if extra.get("status") in (None, *LIMIT_STATUSES) else ""
            return f"Rate limited until {t}{hint}"
        if code == "Renamed":
            return f"Moved to {extra.get('new_url', '')}"
        return {"NoReleases": "No releases found", "NotFound": "Repository not found",
                "Unsupported": meta.get("error") or "Not supported yet"}.get(code, meta.get("error") or code)

    @Property("QVariant", notify=changed)
    def trustItems(self):
        out = []
        for t in sorted(self.db.all("SELECT * FROM trusts"), key=catalog.trust_order):
            auths = [authority_view(a) for a in catalog.authorities(self.db, t["id"])]
            enabled = [a for a in auths if a["enabled"] and not a["pending"]]
            n = self.db.one("SELECT COUNT(*) n FROM reviews WHERE trust_id=?", (t["id"],))["n"]
            warn = bool(t["problem"]) or any(a["pending"] for a in auths) or bool(json.loads(t["warnings"] or "[]"))
            out.append({"id": t["id"], "name": t["name"], "url": t["url"], "own": bool(t["own"]), "apps": n,
                        "synced": t["synced_at"] or "", "avatars": enabled or [catalog.avatar_for(t["name"], t["name"])],
                        "warn": warn, "nostr": t["url"].startswith("nostr:"), "enabled": bool(t["enabled"]),
                        "score": catalog.trust_score(t)})
        return out

    @Slot(str, result="QVariant")
    def detail(self, url: str):
        a = next((x for x in self._apps if x["url"] == url), None)
        if not a:
            return {}
        meta = self.db.one("SELECT * FROM apps WHERE url=?", (url,)) or {}
        releases = json.loads(meta.get("releases") or "[]")
        latest = releases[0] if releases else {}
        revs = []
        rows = self.db.all("""SELECT r.*, t.name tname, t.name name, t.own, t.score FROM reviews r JOIN trusts t ON t.id=r.trust_id
                              WHERE r.url=? AND t.enabled=1""", (url,))
        from appkata_core.platform import OS
        dates = catalog.release_dates(releases)
        shown = a["installed"] if a["installed"] and a["state"] != "foreign" else (a["version"] or None)
        same = []           # (Trust, SHA-256, Flatpak commit, version) from each review's Details (R10.3.4)
        for r in sorted(rows, key=catalog.trust_order):
            auths = [authority_view(x) for x in catalog.authorities(self.db, r["trust_id"], include_pending=False) if x["enabled"]]
            chain = catalog.review_chain(r, OS, dates)
            cur = trustfile.review_for({}, None, shown, OS, dates, chain=chain)     # the review for this version (10.6.5)
            others = [{"version": x["version"] or "Any version", "trust": x["trust"], "rating": x["rating"], "tags": x["tags"],
                       "text": plain_review(x["text"] if x["version"] else (r["section"] or "")),
                       "date": next((d[1] for d in x["details"] if d[0].lower() == "date"), ""),
                       "newer": bool(x["version"] and cur["version"] and (vcmp.compare(x["version"], cur["version"]) or 0) > 0)}
                      for x in reversed(chain) if x is not cur and (x["version"] or x["text"] or r["section"])]
            text = cur["text"] if cur["version"] else (r["section"] or "")
            det = {k.lower(): v for k, v in cur.get("details") or []}
            same.append((r["tname"] if not r["own"] else "you", det.get("sha-256", ""), det.get("commit", ""), cur["version"]))
            revs.append({"trustId": r["trust_id"], "name": "Your review" if r["own"] else r["tname"], "own": bool(r["own"]),
                         "avatars": auths or [catalog.avatar_for(r["tname"], r["tname"])], "trust": cur["trust"],
                         "rating": cur["rating"], "tags": cur["tags"], "section": plain_review(text),
                         "reviewedVersion": cur["version"], "others": others,
                         "othersLabel": ("Other reviews" if any(o["newer"] for o in others) else "Earlier reviews") + f" ({len(others)})",
                         "score": catalog.trust_score(r)})
        asset = a.get("asset") or {}
        irow = self.db.one("SELECT record FROM installs WHERE url=?", (url,)) if a["installed"] else None
        irec = json.loads(irow["record"] or "{}") if irow else {}
        # An installed app's chip is what its own install checked, as its record keeps it, whatever
        # a later release publishes (R4.4; CR1, #465). A copy AppKata adopted was never downloaded,
        # so nothing of it was checked. A channel's copy is Verified where its record says flatpak
        # or the package manager checked it against a repository's key, and not for being from a
        # channel (R16.3.6; CR1, #318).
        verify = signer = verify_tip = ""
        if irec.get("channel"):
            verify, verify_tip = _channel_check(irec)
        elif irow:
            verify = irec["verified"] if irec.get("verified") in ("signed", "checksum") else "unverified"
            how = irec.get("checksum_source", "")
            if verify == "signed":
                signer = irec.get("signer", "")
            elif verify == "checksum" and how:
                verify_tip = "Checked against " + ("the forge's digest" if how == "forge digest" else how)
            elif irec.get("verified") == "adopted":
                verify_tip = "This copy was adopted as it was found, not downloaded, so nothing was checked"
            elif verify == "unverified" and irec.get("checksum_reason"):
                # its release has a checksum file that gave no checksum: said, not passed over (CR1, #328)
                verify_tip = "Its release has a checksum file, but this download was checked against none: " + irec["checksum_reason"]
        # The file Install or Update would take hasn't been checked: a forecast, worded as one, of
        # what its own release publishes for it. That release isn't always the newest one (a
        # pre-release, a minimum age), so it is found by the file. Nothing is forecast where
        # neither is offered: a copy installed outside AppKata, a Track only app, a channel's
        # update, an AppKata that only tells of its releases.
        forecast = forecast_of = ""
        if a["installed"]:
            offered = a["updateTo"] and not a.get("ch") and not (a.get("self") and (not a.get("selfManaged") or a.get("trackOnly")))
        else:
            offered = not a["foreign"] and not a.get("trackOnly")
        if asset and offered:
            rel = _release_of(releases, asset)
            forecast = "published" if (asset.get("digest") or self._has_sums(rel, asset)) else "none"
            forecast_of = rel.get("version", "")
        size = asset.get("size") or 0
        # versions (R5.7.5): stable releases, plus the installed one if it's a prerelease
        include_pre = bool(self.db.get("prereleases", False))
        vers = [r for r in releases if include_pre or not r.get("prerelease") or r["version"] == a["installed"]]
        newest = a["updateTo"] or a["version"]
        kept = set(install.kept_versions(self.db, url))
        vscore = catalog.version_scores(self.db, url, [r["version"] for r in vers]) if rows else {}
        versions = [{"version": r["version"], "date": r["date"], "installed": r["version"] == a["installed"], "kept": r["version"] in kept,
                     "newest": r["version"] == newest, "files": len(r.get("assets") or []), "tag": r.get("tag", ""),
                     "trust": (vscore.get(r["version"]) or (None, False))[0], "avoided": (vscore.get(r["version"]) or (None, False))[1]}
                    for r in vers]
        inst_i = next((i for i, v in enumerate(versions) if v["installed"]), -1)
        new_i = next((i for i, v in enumerate(versions) if v["newest"]), 0)
        mine = {}
        if a["installed"] and a["state"] != "foreign" and not a.get("self"):    # the installed version's score (R10.6.5)
            mine = {"trust": a["installedTrust"], "rating": a["installedRating"], "vetoed": a["installedVetoed"]}
        # the file or Flatpak commit a reviewer had is the one here (R10.3.4)
        mine_sha = mine_commit = ""
        if a["installed"] and a["state"] != "foreign":
            # the installed file's own digest, from its install record: the release's file of that
            # name can have been replaced since (CR1, #467)
            mine_sha, mine_commit = install.installed_sha256(irec, a["installed"]), irec.get("commit", "")
        else:
            mine_sha = (asset.get("digest") or "").removeprefix("sha256:")
        same_as = [t for t, sha, com, _ in same if (sha and _same_digest(sha, mine_sha)) or (com and _same_digest(com, mine_commit))]
        chans, blocker = [], ""
        if self.ch.enabled and not a.get("self"):
            try:
                chans = self.ch.summary(url)
                if a.get("ch") and a["ch"]["kind"] == "package" and not self.ch.fake:
                    blocker = install.uninstall_blocker(irec)
            except Exception:      # noqa: BLE001 — never break the panel
                log.exception("channels for %s", url)
        return {**a, **mine, "readme": _plain_readme(meta.get("readme") or ""),
                "channels": chans, "uninstallBlocker": blocker or (a.get("ch") or {}).get("blocker", ""),
                "sameFileAs": same_as, "notes": _plain_readme(latest.get("notes") or ""),
                "versions": versions, "versionsShown": max(inst_i, new_i) + 1 + 5,
                "reviews": revs, "releases": [{"version": r["version"], "date": r["date"], "prerelease": r["prerelease"]} for r in releases[:15]],
                "verify": verify, "signer": signer, "verifyTip": verify_tip, "forecast": forecast, "forecastVersion": forecast_of,
                "scope": irec.get("scope", ""),
                "reportedVersion": irec.get("reported", "") if irec.get("reported") and irec.get("reported") != a["installed"] else "",
                "assetLabel": (asset.get("kind") or "").replace("appimage", "AppImage").replace("tarball", "tar.gz"),
                "size": f"{size / 1e6:.0f} MB" if size else "", "archived": bool(meta.get("archived")),
                "sandbox": self.sandboxInfo(url)}

    def _has_sums(self, rel: dict, asset: dict) -> bool:
        from appkata_core.assets import checksum_for
        if not asset:
            return False
        assets = [Asset(**x) for x in rel.get("assets", [])]
        a = next((x for x in assets if x.name == asset.get("name")), None)
        return bool(a and checksum_for(a, assets))

    @Slot(int, result="QVariant")
    def trustDetail(self, tid: int):
        t = self.db.one("SELECT * FROM trusts WHERE id=?", (tid,))
        if not t:
            return {}
        auths = [authority_view(a) for a in catalog.authorities(self.db, tid)]
        n = self.db.one("SELECT COUNT(*) n FROM reviews WHERE trust_id=?", (tid,))["n"]
        warnings = json.loads(t["warnings"] or "[]")
        return {**t, "own": bool(t["own"]), "apps": n, "warnings": warnings, "warningCount": trustfile.warning_count(warnings),
                "score": catalog.trust_score(t),
                "authorities": auths, "verifiedShort": (t["verified_commit"] or "")[:7]}

    # ---------------------------------------------------------------- prefs
    @Property("QVariant", notify=prefsChanged)
    def prefs(self):
        return self._prefs

    @Slot(str, "QVariant")
    def setPref(self, key: str, value) -> None:
        """A change in Settings, or by a choice made elsewhere in the window: stored and applied at once (R11.1).
        The value is held to what the setting takes (`settings.checked`), as a start's read of the settings file
        and an import are; one refused changes nothing, and the App log says which. No control gives one: a
        control whose text may be none its setting takes asks first (`isRelay`)."""
        value, fault = settings_table.checked(key, _plain(value))
        if fault:
            log.warning("setting %s not changed: it %s", key, fault)
            return
        self._take_prefs({key: value})

    @Slot(str, result=bool)
    def isRelay(self, typed: str) -> bool:
        """Whether what is typed into Settings' relay field is an address the setting takes, the white space
        around it aside: what enables its "+" (`settings.relay_of`, the one rule; R11.1.7)."""
        return bool(settings_table.relay_of(typed))

    @Slot(str, result=bool)
    def addRelay(self, typed: str) -> bool:
        """Settings' "+" for a relay: the address typed joins the list, stored and applied as any change in
        Settings is. Says whether it did, so the "+" empties its field only then, as a token's does (`setToken`):
        the field was emptied after every click, also one whose text the table refused (#1079's review, pass 2,
        P2-1)."""
        address = settings_table.relay_of(typed)
        relays, fault = settings_table.checked("relays", list(self._prefs.get("relays") or []) + [address])
        if not address or fault:
            return False
        self._take_prefs({"relays": relays})
        return True

    def _take_prefs(self, values: dict) -> None:
        """Store settings and apply them: the one road a value takes into the settings, for a change in Settings
        (`setPref`) and for an import (`importFrom`), with values that passed the table's check.

        An import wrote the settings it brought into the settings file and did nothing else, so the minimum age
        and pre-releases it brought were shown in Settings and not used (the catalog reads the database's copy,
        which only `setPref` wrote), Start in the tray was on with no autostart entry, and the timer kept the
        interval it had until the next start (#1079's review, P1-4).

        On any thread, for an import's worker: what is stored and what is written (the settings file, the
        database's copies, the autostart entry, the App log's lines) is done here, so it is finished before a
        quit that waits for the import (R1.7.3). What needs the window's thread follows on it (`_prefs_taken`):
        at once for a change in Settings, which is on it, and queued from a worker.

        In this order: every value stored and the settings file saved, then what each one is applied by, then the
        window's thread told, whatever became of the step before. The database's copies were written first, key by
        key, with the save and the signal after the last: a database error (a full disk, a database another
        process holds) left the change in memory, unsaved and not shown, with every later key of the call not
        stored at all (#1079's review, pass 2, P2-3). So a copy that can't be written is a line of the App log
        and a toast that names its setting, as the autostart entry's is, and the rest goes on. The window's
        thread is told last because its reload reads those copies, and from Settings it runs at once."""
        for key, value in values.items():
            if key == "appLogLevel":        # at once, for the AppKata that runs, with a line that says so (R14.6); a start
                value = applog.set_level(value, said=True)      # sets what is stored itself (app.main)
            self._prefs[key] = value
            if key in ("installDir", "installDirEveryone", "installFor", "appMenu", "stableName", "commandLinks", "commandDir", "relays", "startInTray",
                       "prereleases", "minAgeDefault", "syncHours", "notifications"):
                log.info("setting %s = %r", key, value)
        prefs_mod.save(self._prefs)
        try:
            for key, value in values.items():
                if key == "prereleases":
                    self._put_copy("Include pre-releases", "prereleases", bool(value))
                if key == "minAgeDefault":
                    self._put_copy("Minimum age", "min_age_default", int(value or 0))
                if key == "startInTray":
                    try:
                        desktop.set_autostart(bool(value))
                    except OSError as e:
                        self._toast.emit("error", f"Couldn't change start at login: {e}")
                if key == "reviewPath" and value:
                    self._audit("you", "setting", "chose the review file", str(value))
        finally:
            self._prefsTaken.emit(sorted(values))

    def _put_copy(self, label: str, key: str, value) -> None:
        """Write the database's copy of a setting, which the catalog reads (`_take_prefs`); `label` is the
        setting's name in Settings. One that can't be written is said, and nothing is raised: the setting is
        stored, and the catalog goes by the copy it had until the setting is set again."""
        try:
            self.db.put(key, value)
        except sqlite3.Error as e:
            log.error("setting %s stored, its copy in the database not written", key, exc_info=e)
            self._toast.emit("error", f"{label} not applied: {install.one_line(str(e))[:200]} (set it again in Settings)")

    def _prefs_taken(self, keys: list) -> None:
        """Settings were stored (`_take_prefs`): what the window's thread does of it. The window reads them again,
        the catalog is sorted or read again where one of them decides it, and the timer runs at its interval."""
        self.prefsChanged.emit()
        if "sort" in keys:
            self.changed.emit()
        if "syncHours" in keys:
            self._arm_timer()
        if "reviewPath" in keys and self._prefs.get("reviewPath"):
            self._ensure_own_trust()
        if {"prereleases", "minAgeDefault"} & set(keys) or ("reviewPath" in keys and self._prefs.get("reviewPath")):
            self.reload()

    @Slot(str, str, result=bool)
    def setToken(self, host: str, token: str) -> bool:
        """A token is kept for one address (R11.1.6): the host as a Source's is written, with its
        port when the forge is on one, which is the key Http looks it up under (token_key). None is
        kept for a name IDNA 2003 and IDNA 2008 read apart, which is two hosts (two_hosts): it was
        kept under its IDNA 2003 form, another host (the review's pass 7, P7-1). Says whether it
        kept or removed the token, so Settings' "+" empties its field only then and a refused token
        isn't lost (the review's pass 12, P12-2)."""
        host = token_key(host)
        reason = token and two_hosts(host)
        if reason:
            # (the form Http's own refusal of such a name has, "<thing> <state> (<host>): <cause> (<action>)": it said
            # "No token kept for <host>: ...; typed in its IDNA 2008 form (xn--…), it is", the words #1030 took out of
            # every other refusal of such a name: #1042's review, P1-106)
            self._toast.emit("error", f"Token not kept ({host}): {reason} ({IN_IDNA_2008})")
            return False
        t = self.db.get("tokens", {})
        if token:
            t[host] = token
        else:
            t.pop(host, None)
        self.db.put("tokens", t)
        self.http.tokens = t
        # said as Settings' row shows it, in its script (token_host_shown; the review's pass 8, P8-1)
        self._audit("you", "setting", "set an API token for" if token else "removed the API token for", token_host_shown(host))
        self.prefsChanged.emit()
        return True

    # ---------------------------------------------------------------- sync
    @Property(bool, notify=syncChanged)
    def syncing(self):
        return self._syncing

    @Property(int, notify=syncChanged)
    def syncDone(self):
        return self._sync.done

    @Property(int, notify=syncChanged)
    def syncTotal(self):
        return self._sync.total

    @Property(str, notify=syncChanged)
    def syncCurrent(self):
        return self._sync.current

    @Property(str, notify=syncChanged)
    def lastSync(self):
        return self.db.get("last_sync", "") or ""

    def _arm_timer(self) -> None:
        h = float(self._prefs.get("syncHours") or 0)
        self._timer.stop()
        if h > 0:
            self._timer.start(int(h * 3600 * 1000))

    def _background_sync(self) -> None:
        before = self.updateCount
        avoided = {a["url"]: a["installed"] for a in self._apps if a.get("installedVetoed")}
        def done():
            if self._prefs.get("notifications", True) and self.updateCount > before:
                names = [a["name"] for a in self.installedItems if a["state"] == "update"]
                self.notify.emit(f"{len(names)} app update{'s' if len(names) != 1 else ''} available", ", ".join(names[:4]))
            if self._prefs.get("notifications", True):        # an installed version newly avoided (R10.6.5)
                for a in self._apps:
                    if a.get("installedVetoed") and avoided.get(a["url"]) != a["installed"]:
                        self.notify.emit(f"A trusted reviewer says to avoid {a['name']} {a['installed']}", (a.get("avoid") or {}).get("note", ""))
        self.syncNow(done)

    @Slot()
    def sync(self) -> None:
        self.syncNow()

    def syncNow(self, after=None) -> None:
        if self._syncing or self._syncs_stopped:        # one at a time, and none under a quit (_stop_syncs)
            return
        self._syncing = True
        self._sync = sync.Progress()
        self.syncChanged.emit()

        def work():
            try:
                sync.sync_all(self.db, self.http, self._sync, on_item=lambda: self.syncChanged.emit())
                foreign.scan(self.db)
            except Exception as e:        # noqa: BLE001 — a sync must never take the app down
                traceback.print_exc()
                self._toast.emit("error", f"Sync failed: {e}")
            finally:
                self._syncing = False
                self.syncChanged.emit()
                # `after` rides in the signal, which Qt queues to the main thread: a timer made on
                # this thread never fires, since the thread has no event loop (CR1, #464)
                self._synced.emit(after)
        threading.Thread(target=work, daemon=True).start()

    def _after_sync(self, after) -> None:
        """On the main thread, once a sync's worker is done: the catalog with what the sync found,
        then what was to follow it."""
        self.reload()
        if after:
            after()

    @Slot()
    def cancelSync(self) -> None:
        self._sync.cancelled = True

    # ---------------------------------------------------------------- installs
    @Property("QVariant", notify=busyChanged)
    def busy(self):
        return self._busy

    def _app(self, url: str) -> dict | None:
        return next((a for a in self._apps if a["url"] == url), None)

    @Slot(str)
    def install(self, url: str) -> None:
        """Install, or update. The first install probes the release and asks only when there's a
        real choice to make (R4.9); later installs reuse the saved choice.

        A saved choice of a channel is saved before its install starts (R16.3.3), so an app can have
        one and not be installed: the install failed or was cancelled, "Add Flathub?" was dismissed,
        or the app was uninstalled since. Install then goes through that channel again, with what
        the channel offers now. It took the release's road, which knows files only: the release's
        file was installed with no dialog, or an app with only a channel had "no download for this
        computer" (CR1.8-41). Where the channel is no longer offered, the install is decided as a
        first one.

        And so it is where the card offered now isn't the one the choice was made of, or failed
        its link check since (`_saved_card`): the choice was kept as "flatpak" or "package" alone,
        so whatever card of that kind a changed link offered later was installed with no dialog,
        another app ID, another remote or a build its check warns of (pr-review of #779, P1-3)."""
        a = self._app(url)
        if not a or self._taken(url, say_install=False):
            return
        saved = a.get("installChoice") or {}
        # A saved choice is what the dialog's answer left: one of its own keys. The options row also holds what
        # AppKata keeps beside them (this computer's record of the installer, a sandbox saved from the card of an
        # install that was then cancelled), and any row at all counted as an answer: Install then took the
        # default file with no dialog, for an app nobody had answered for (#1107's review, P3-9, P3-31)
        answered = any(k in saved for k in self._PORTABLE_KEYS + self._CHANNEL_KEYS)
        channel = "" if a["installed"] else saved.get("channel") or ""
        if a["installed"] or (answered and not channel):
            self._install(url, "")
            return
        def work():
            plan = self._plan(url, a["version"])
            card = self._saved_card(saved, plan.get("cards") or [])
            if card is not None:
                self._planned.emit({"url": url, "channel": card, "updates": saved.get("updates", "")})
            elif plan.get("error") or not plan["ask"]:
                choice = plan["candidates"][plan["chosen"]] if plan.get("candidates") else None
                # handed over by a signal, which Qt queues to the main thread: a timer made on this
                # thread never fires, since the thread has no event loop (CR1, #463)
                self._planned.emit({"url": url, "choice": choice})
            else:
                self.installPlan.emit(plan)
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _saved_card(saved: dict, cards: list, installed: bool = False) -> dict | None:
        """The card, of those offered now, that the saved choice of a channel was made of (R16.3.3):
        the same channel with the same app ID and remote, or the same package, that can be
        installed (R16.3.4) and whose link check didn't fail (R16.1.4). None where there is no such
        card. `installed`: the card of the copy that is installed, whatever its check says now."""
        from appkata_core.channels import MISMATCH
        return next((c for c in cards if saved.get("channel") and c.get("channel") == saved["channel"] and not c.get("unavailable")
                     and c.get("value") == saved.get("value")
                     and (saved["channel"] != "flatpak" or (c.get("remote") or "") == (saved.get("remote") or ""))
                     and (installed or c.get("state") != MISMATCH)), None)

    def _install_planned(self, info) -> None:
        info = dict(_plain(info))
        if info.get("channel"):          # the channel saved as the app's choice (R16.3.3)
            self._install_channel(info["url"], dict(info["channel"]), info.get("updates") or "")
            return
        self._install(info["url"], "", info.get("choice") or None)

    @Slot(str, result="QVariant")
    def planFor(self, url: str):
        """The same probe for "Install options…" on an installed app (and the tour): the newest release's files,
        with the Trusts' lines read at the version R4.3.1.6 names for it (_options_version)."""
        a = self._app(url)
        return self._plan(url, a["updateTo"] or a["version"], read_at=self._options_version(a)) if a else {}

    @staticmethod
    def _options_version(row: dict) -> str:
        """The version Install options… reads a Trust's lines at (R4.3.1.6, R4.9.5), from the app's row: the
        update that waits, or that the minimum age holds, which is what the next update installs (the owner's
        questions Q3-14, B and Q4-6, A); with neither, the installed version, as the row itself reads; for an
        app that isn't installed, the newest release. It was the newest release whenever one was out, so for a
        pinned app and one that updates itself the dialog read another version's lines than the row: "updates
        itself", the Download filter's cards, the Install for row, the channel lines and the sandbox's
        questions (#1107's review, P4-17). The dialog, a pick in it and Save all ask here."""
        if row.get("updateTo"):
            return row["updateTo"]
        if row.get("state") == "held" or not row.get("installed"):
            return row.get("version") or ""
        return row["installed"]

    @Slot(str, str, "QVariant", result=int)
    @Slot(str, str, "QVariant", str, result=int)
    def planPicked(self, url: str, version: str, trust, read_at: str = "") -> int:
        """Asks for the plan again with another Trust picked in the dialog's "Settings recommended by" (R4.9.2;
        _plan_picked). It is made on a worker thread, as install() makes the first one, and handed back by
        pickedPlan as {"request", "plan", "failed"}; the answer here is that request's number, which tells the dialog its
        own pick's plan from an earlier pick's, or 0 where no plan will come (no such app, a trust that is no
        number). Made in the slot, it ran on the window's thread, where the plan reads up to 1 MiB of each .exe
        from its host with a 30 s timeout: a slow host froze the window at every pick (#1107's review, P2-8).
        A plan that can't be made comes back with "failed", the line the dialog then shows in place of the
        pick ("Settings recommended by <Trust> not shown: <cause> (pick it again)", a code of wording's): it came
        back empty or with an error nobody read, the picker went back to the Trust before and nothing said why
        (#1107's review, P3-14). read_at: the version the dialog's plan read the Trusts' lines at (its `readAt`),
        where that isn't `version`: a pick reads at the same one."""
        if self._trust_picked(trust) is None or not self._app(url):
            return 0
        self._pick_requests += 1
        request = self._pick_requests

        def work():
            try:
                plan = self._plan_picked(url, version, trust, **({"read_at": read_at} if read_at and read_at != version else {}))
            except Exception:
                log.exception("the install options of %s with another Trust's recommendations", url)
                plan = {"url": url, "error": "an unexpected error is in the log"}
            # handed over by a signal, which Qt queues to the main thread (as install() hands its plan over)
            self.pickedPlan.emit({"request": request, "plan": plan, "failed": self._pick_failed(trust, plan)})
        threading.Thread(target=work, daemon=True, name="picked-plan").start()
        return request

    @staticmethod
    def _trust_picked(trust):
        """The picker's key as a pick: a Trust's id, "" for the picker's "You", None for anything else."""
        if trust == "":
            return ""
        try:
            return int(trust)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _exe_kind(a: dict, asset, assets: list) -> str:
        """What a release's `.exe` is (R4.2.1): what the project's manifest says of it, else what its
        first megabyte and its name show. The file is read only where that can change the answer: a
        manifest's "portable" settles it, and the megabyte was downloaded all the same, at each
        opening of the install dialog and each install, and thrown away (PR #1096's review, P1-10)."""
        from appkata_core import manifest
        from appkata_core.assets import exe_type
        from appkata_core.platform import arch
        declared, names = a.get("manifest") or {}, [x.name for x in assets]
        if manifest.says_portable(declared, asset.name, names, arch()):
            return "portable"
        return manifest.exe_kind(declared, exe_type(asset.name, install.head_bytes(asset.url), names), asset.name, names, arch())

    def _pick_failed(self, trust, plan: dict) -> str:
        """What the dialog says of a picked Trust whose plan couldn't be made (R4.9.2; wording's `pick-failed`),
        or "" for a plan that was: the Trust as the picker names it, and the plan's own error as the cause."""
        from appkata_core import wording
        if plan.get("url") and not plan.get("error"):
            return ""
        picked = self._trust_picked(trust)
        row = self.db.one("SELECT name, own FROM trusts WHERE id=?", (picked,)) if isinstance(picked, int) else None
        name = "You" if picked == "" else "Your review" if row and row["own"] else row["name"] if row else "that Trust"
        return wording.say(catalog.PICK_FAILED, trust=name, cause=plan.get("error") or "the app is no longer in the catalog")

    def _plan_picked(self, url: str, version: str, trust, read_at: str = "") -> dict:
        """The plan with the Trust of id `trust` picked (R4.9.2): every recommended value is that Trust's, the
        file cards too, whatever the app's saved options or the dialog had. trust "": the picker's "You", which
        is the plan with no pick made, the app's own saved options again. {} for an app that isn't there, and
        for a trust that is no number."""
        trust = self._trust_picked(trust)
        if trust is None or not self._app(url):
            return {}
        other = {"read_at": read_at} if read_at and read_at != version else {}           # (named only where it is another version)
        return self._plan(url, version, **other) if trust == "" else self._plan(url, version, trust, **other)

    def _install_for_here(self, url: str) -> dict:
        """What this computer recorded of the app's installer (R15.7.2): {"me": whether it installs for one
        account when asked to, "everyone": whether it installs for everyone when asked to}, each True or False,
        and absent where no install here showed it. An install sets them (windows.install_facts, of what
        install._run_installer reports of a run that made or changed the app's Uninstall entry), the latest
        over an earlier one's. Kept with the app's options, so they outlive an uninstall, which deletes the
        install's record: R15.7.2's "from then on" is not "while it is installed" (PR #1085's review, P1-8)."""
        kept = self._install_settings(url).get("installFor")
        return {k: v for k, v in kept.items() if k in ("me", "everyone") and isinstance(v, bool)} if isinstance(kept, dict) else {}

    def _install_for_told(self, url: str, version: str = "") -> tuple[dict, str, bool]:
        """What a review says of the app's Windows installer, in its Settings (`- Install for me (windows): no`,
        `- Install for everyone (windows): yes`; R10.3.1): (the two facts as _install_for_here has them, the
        Trust's name, whether the review is the user's own). The review is the one whose recommendations apply
        to the app (catalog.recommender), as it has the lines for `version`, the version being installed
        (catalog.options_version: read from the newest review, a line written for a later version decided an
        older one's install; #1107's review, P1-1). The user's own is told by the Trust being theirs, never by
        its name: a followed Trust named "you" had its line shown as "Your review says" (#1107's review, P2-2).
        It is about Windows' installers: nothing on another system."""
        from appkata_core.platform import OS
        one = catalog.recommender(self.db, url, OS, version) if OS == "windows" else None
        if not one:
            return {}, "", False
        told = {c: one["options"][k] for c, k in trustfile.INSTALL_FOR.items() if isinstance(one["options"].get(k), bool)}
        return told, one["name"], bool(one["own"])

    def _scope_row(self, url: str, version: str = "") -> dict:
        """The dialog's Install for row for an installer that can be asked for either scope (R15.7.2): both
        choices stay, and one whose fact is "no" has a warning, which says why ("notes": {choice: the words}).
        This computer's recorded fact wins; for a fact not recorded here, the review's counts, in the Trust's
        name. So a choice the installer did install for here has no warning from a review's line. "review":
        the choices whose warning is a review's. "start": the choice the row starts on where nobody chose
        one, the one that isn't warned ("" with no warning, or with one on both); "startHere": the same by
        this computer's facts alone, which is what an install that shows no dialog asks for (_scope_of). A
        choice with a warning can still be picked: the installer is then asked for it, and what it does is
        recorded."""
        from appkata_core import windows as w, wording
        here, (told, by, own) = self._install_for_here(url), self._install_for_told(url, version)
        other = {"me": "everyone", "everyone": "me"}
        saw = {"me": w.DID_EVERYONE_FOR_ME, "everyone": w.DID_ME_FOR_EVERYONE}
        mine, trust = {"me": w.OWN_SAYS_NOT_ME, "everyone": w.OWN_SAYS_NOT_EVERYONE}, {"me": w.TRUST_SAYS_NOT_ME, "everyone": w.TRUST_SAYS_NOT_EVERYONE}
        notes, review = {}, []
        for choice in ("me", "everyone"):
            if here.get(choice) is False:
                notes[choice] = wording.say(saw[choice])
            elif choice not in here and told.get(choice) is False:
                notes[choice] = wording.say(mine[choice]) if own else wording.say(trust[choice], trust=by)
                review.append(choice)

        def start(warned: list) -> str:
            return other[warned[0]] if len(warned) == 1 else ""
        return {"notes": notes, "review": review, "start": start(list(notes)), "startHere": start([c for c in notes if c not in review])}

    def _scope_of(self, url: str, version: str, kind: str, exe_kind: str, chosen: str, settings: str) -> dict:
        """Who a file of this kind is installed for, for the plan and for the install alike (R15.7.2): the one
        place that decides it. They were two computations, which differed where both choices had a warning, so
        an install with no dialog asked for a choice whose warning was never on screen (#1107's review, P2-3).
        chosen: the user's choice for the app or the scope it is installed for, which nothing moves; settings:
        where it goes with nothing believed of the installer (Settings' Install apps for).
        "start": where the dialog's row starts: the choice that isn't warned, and with a warning on both the
        one this computer's own record leaves, else `settings`. "silent": what an install that shows no dialog
        asks the installer for: the same by this computer's record alone, since a review's line moves no
        install unseen. "why": where the two differ, the review's warning on the choice such an install would
        have asked for: the plan then opens the dialog (R4.9.1), so wherever no dialog opens, "start" is
        "silent". "notes", "review": the row's warnings (_scope_row); none for a file that isn't an installer
        that can be asked for either scope, which goes where `settings` says."""
        from appkata_core.assets import category
        from appkata_core.platform import OS
        from appkata_core.windows import scopes
        asked = OS == "windows" and category(kind, exe_kind) == "system" and {"me", "everyone"} <= set(scopes(kind, exe_kind))
        row = self._scope_row(url, version) if asked else {"notes": {}, "review": [], "start": "", "startHere": ""}
        start = chosen or row["start"] or row["startHere"] or settings
        silent = chosen or row["startHere"] or settings
        return {"notes": row["notes"], "review": row["review"], "start": start, "silent": silent,
                "why": row["notes"].get(silent, "") if start != silent else ""}

    def _plan(self, url: str, version: str, pick=None, read_at: str = "") -> dict:
        """What the install dialog shows for `version`. pick: the Trust picked in the dialog just now (its id),
        whose recommendations then stand over the app's saved options; with no pick, the app's own apply.
        read_at: the version the Trusts' lines are read at where it isn't the one whose files are shown
        (Install options… of an app with no update waiting: _options_version); the plan says it as `readAt`."""
        with catalog.picking(url, pick), catalog.at_version(url, read_at or version):
            other = {"read_at": read_at} if read_at and read_at != version else {}       # (named only where it is another version)
            return {**self._plan_of(url, version, **other), "readAt": read_at or version}

    def _plan_of(self, url: str, version: str, read_at: str = "") -> dict:
        from appkata_core.assets import category, exe_kind_installed, exe_kind_saved, same_card
        from appkata_core.platform import OS, arch, linux_family
        a = self._app(url) or {}
        out = {"url": url, "name": a.get("name", ""), "version": version, "candidates": [], "chosen": 0, "ask": False,
               "reasons": [], "os": {"linux": "Linux", "windows": "Windows", "macos": "macOS"}[OS] + " " + arch()}
        try:
            rel = sync.ensure_assets(self.db, self.http, url, version)
        except SourceError as e:
            return {**out, "error": str(e)}
        assets = [Asset(**x) for x in (rel or {}).get("assets", [])]
        saved = a.get("installChoice") or {}
        p = self.portable()
        # with the Source's download filter, as the catalog and the install choose (R4.2; CR1 #788): the one
        # the reviews recommend for this version (catalog.options_version)
        # who it's for, where nothing is believed of an installer: the app's own option, the scope it is installed
        # for, or Settings' (_app_options). `chose`: it is one of the first two, which no belief moves
        plain = self._app_options(url, version=version)
        chose = bool(self._installed_scope(url) or (catalog.live_pick(url) is None and saved.get("scope")))
        found = catalog.reviewers_of(self.db, url, OS, version)
        one = catalog.reviewer(found, catalog.saved_pick(self.db, url))
        # "Settings recommended by" (R4.9.2): the Trusts with a review, and the one whose recommendations these are
        out["reviewers"] = [{"id": r["id"], "label": "Your review" if r["own"] else r["name"]} for r in found]
        out["reviewer"] = one["id"] if one else None
        # ...and whether the dialog's values are the app's own saved options, which stand before any Trust's
        # (R4.3.1.6): Install options… of an app that was installed or answered for, until a Trust is picked here.
        # The line then says "You", not a Trust whose values these aren't (#1107's review, question Q2-6)
        out["valuesOwn"] = catalog.live_pick(url) is None and any(k in saved for k in ("appMenu", "stableName", "commandLink"))
        kept = self._install_settings(url).get(catalog.OPTIONS_FROM)
        out["reviewerKept"] = kept if any(r["id"] == kept for r in found) else None      # (a removed Trust's pick is dropped)
        source = catalog.source_at(self.db, url, version, OS, arch())
        for ch in catalog.candidates_with(source, assets, OS, arch(), linux_family()):
            ek, answered = "", False
            if ch.kind == "exe":
                # The user's own answer about this file's card comes first, as the catalog's card and the install
                # read it (R4.9.3), and the card says that it is one (`answered`), so the dialog sends it back as
                # the user's and a Save keeps it. The plan worked the file out from the manifest and the probe
                # alone: where a manifest had since said otherwise, Install options showed the other kind, and a
                # Save with nothing changed threw the kept answer away, so the next update moved the app to the
                # other type (pass 3 of #1096's review, P3-19).
                ek = exe_kind_saved(saved, ch.asset.name)
                answered = bool(ek)
                # else: look inside the file for an installer's markers (R4.2.1); the project's manifest says first,
                # of the file it describes (R2.7.1)
                ek = ek or exe_kind_installed(self._exe_kind(a, ch.asset, assets), self._install_record(url))
            cat = category(ch.kind, ek)
            from appkata_core.windows import scopes
            offered = scopes(ch.kind, ek) if OS == "windows" else []
            # Install for (R15.4): where the row starts for this card, its warnings, and the review's warning
            # that moved the start, which opens the dialog (_scope_of, the one place that decides them)
            row = self._scope_of(url, version, ch.kind, ek, plain.scope if chose else "", plain.scope)
            # what each answer to "This file is" can be installed for, for a card the dialog asks about: one
            # nothing classifies, or one answered before, whose answer the dialog lets the user change (P4-2)
            asks = {"scopesAs": {said: scopes("exe", said) if OS == "windows" else [] for said in ("portable", "installer")}} \
                if ch.kind == "exe" and (answered or cat == "unknown") else {}
            out["candidates"].append({"scopes": offered, "scopeNotes": row["notes"], "scopeStart": row["start"], "scopeWhy": row["why"],
                                      **({"answered": True} if answered else {}), **asks,
                "name": ch.asset.name, "kind": ch.kind, "exeKind": ek, "category": cat, "size": ch.asset.size,
                "label": {"appimage": "AppImage", "tarball": "tar archive", "zip": "zip archive", "flatpak": "Flatpak bundle",
                          "exe": ".exe", "deb": ".deb package", "rpm": ".rpm package", "msi": ".msi installer", "msix": ".msix package",
                          "dmg": "disk image", "pkg": ".pkg installer"}.get(ch.kind, ch.kind),
                "admin": cat == "system", "close": ch.close,
                "manager": {"deb": "apt", "rpm": "dnf", "flatpak": "Flatpak"}.get(ch.kind, "its installer")})
            if ch.kind == "exe" and ek in ("squirrel", "electron"):       # updates itself (R15.7.1)
                out["candidates"][-1]["updatesItself"] = ek == "squirrel"
        # package channels next to the release's files (R16.3.1)
        releases = json.loads((self.db.one("SELECT releases FROM apps WHERE url=?", (url,)) or {}).get("releases") or "[]")
        out["cards"] = self.ch.cards(url, out["candidates"], releases) if self.ch.enabled and OS == "linux" \
            else [{"channel": "release", **c} for c in out["candidates"]]
        # ...and the channels other Trusts link, which the dialog shows behind "Show additional channels…" (R4.9.2, #1158)
        out["moreCards"] = self.ch.more_cards(url, releases) if self.ch.enabled and OS == "linux" else []
        if self.ch.fake:
            out["os"] = self.ch.fake.get("os", out["os"])
        if not out["cards"]:
            return {**out, "error": f"no download for {out['os']} in {version}"}
        cats = {c["category"] for c in out["candidates"]}
        if len(cats - {"unknown"}) > 1:
            out["reasons"].append("both")
        if "unknown" in cats:
            out["reasons"].append("exe")
        if any(c["channel"] != "release" for c in out["cards"]):
            out["reasons"].append("channels")      # R16.3.3
        # A close call (R4.9.1): the file an install would take with nothing asked has others of its
        # kind beside it that rank the same, each on a card of its own (assets.of_each_kind). The
        # names rank the files and don't decide between them, so the dialog asks, and no card of
        # them is Recommended: nothing here says which it should be
        if any(c["close"] for c in out["candidates"]):
            out["reasons"].append("close")
        for c in out["cards"]:
            if c.get("close") and c.get("recommended"):
                c["recommended"] = False
        out["ask"] = bool(out["reasons"])
        want, file = saved.get("kind"), saved.get("file") or ""
        # never a card that can't be installed (R16.3.4): the saved channel's remote may be gone
        # since. Nor one that isn't the card the choice was made of, or that failed its check
        # since: the dialog then opens as a first install's does (R16.3.3; P1-3)
        of_choice = self._saved_card(saved, out["cards"], bool(a.get("installed")))
        out["chosen"] = next((i for i, c in enumerate(out["cards"]) if c is of_choice), None)
        answered_for = out["chosen"] is not None        # the card is the one of the user's own saved answer
        if out["chosen"] is None:
            # the card of the saved answer's file, which is the file an install takes (R4.9.3). By
            # its kind alone, Install options… of an app installed from the installer .exe opened
            # on the portable .exe's card, and Save kept that one (CR1 #792). And of a card's files
            # that rank the same, each on a card, it is the one an install takes: that file's own
            # card, or in a later release the card whose file is most like it (assets.best)
            takes = catalog.choose_with(source, assets, OS, arch(), linux_family(), "", file).asset if file else None
            mine = (lambda c: same_card(file, c.get("name") or "")) if file else (lambda c: want and c.get("kind") == want)
            kept = next((i for i, c in enumerate(out["cards"]) if takes and mine(c) and c.get("name") == takes.name),
                        next((i for i, c in enumerate(out["cards"]) if mine(c)), None))
            answered_for = kept is not None
            out["chosen"] = 0 if kept is None else kept
        # No card is chosen as the dialog opens where the call is close and no answer of the user's says which
        # (R4.9.1: "AppKata picks none of them by itself"): `undecided`, and Install waits for a card to be picked.
        # `chosen` stays the card the rest of the plan is made for (its Sandbox card, who updates it). The first of
        # the tied cards was chosen, so Install took a file nothing had decided on (the owner's decision, #1156)
        out["undecided"] = not answered_for and bool(out["cards"][out["chosen"]].get("close"))
        # An install that would show no dialog opens it where a review's line moved who the chosen file is
        # installed for (R4.9.1): the row's warning, with the Trust's name, is then seen before any prompt of
        # Windows for administrator rights. Only a review's line: what this computer recorded is its own. The
        # card's "scopeWhy" holds the words, which the dialog shows as the tooltip of the warning icon on that
        # choice of the Install for row (its "scopeNotes"), and on no line of their own (#1160)
        picked = out["cards"][out["chosen"]] if out["cards"] else {}
        if OS == "windows" and picked.get("channel") == "release" and picked.get("scopeWhy"):
            out["reasons"].append("scope")
            out["ask"] = True
        out["updates"] = saved.get("updates", "")
        out["distro"] = self.ch.distro if self.ch.enabled else ""
        eff = self._app_options(url, version=version)
        out["portable"] = {"folder": eff.root, "appMenu": eff.app_menu, "commandLink": bool(eff.command_dir),
                           "stableName": eff.stable_name, "commandDir": self._prefs.get("commandDir") or "~/bin",
                           "command": self._app_id(url), "commandRefusal": self._command_link_refusal(url), "keep": p.keep}
        # "This app updates itself" (R4.10.3): the app's own saved answer, else what the Trust whose recommendations
        # these are says for this version, which a pick in the dialog changes with every other value (Q2-2)
        first = out["candidates"][out["chosen"]] if out["chosen"] < len(out["candidates"]) else {}
        out["autoUpdate"], out["autoUpdateBy"] = self._auto_update_said(url, saved, read_at or version, squirrel=bool(first.get("updatesItself")))
        # the Sandbox card (R17.3, C11): the chosen template, its live summary, and the disk cost of
        # unpacking an AppImage when it's sandboxed (R17.7).
        chosen_card = out["cards"][out["chosen"]] if out["cards"] else {}
        if OS == "linux" and chosen_card.get("kind") in ("appimage", "tarball"):
            r = self._resolved_sandbox(url, kind=chosen_card["kind"]) or {}
            gs = r.get("grants") or sandbox.to_json(sandbox.resolve_template("strict"))
            img_mb = (next((c["size"] for c in out["candidates"] if c.get("kind") == "appimage"), 0) or 0) / 1e6
            out["sandbox"] = {"applicable": True, "source": r.get("source", "default"),
                              "template": r.get("template", "strict"), "level": sandbox.level_of(gs),
                              "chips": sandbox.summary_chips(gs, eff.root, r.get("template"), eff.own) + sandbox.refused_chips(r.get("refused")),
                              "grants": gs, "suggestsOff": self._suggests_off(url),
                              "templates": self.sandboxTemplates,
                              "isCli": self._is_cli(url), "appImage": chosen_card["kind"] == "appimage",
                              "recommendedBy": self._sandbox_reviewer(url),         # (who suggests Off, for "Use theirs")
                              "support": self._sb_support(self._app_options(url).root), "sessionWarning": self._sb_session_warning(),
                              "freshWarning": self._fresh_warning(url), "notYet": self._not_yet_note(url),
                              "extractMb": round(img_mb * 2.5) if chosen_card["kind"] == "appimage" and sandbox.level_of(gs) != "off" else 0}
            # the app's kind (R17.3.3, review 2 F4): what the download showed, the user's own choice, and
            # the card as each kind would have it, so the dialog's kind choice moves the card live
            # For an installed app the entry of the kind it doesn't have is what Save applies where the user
            # corrects the kind to it (_kind_corrected_sandbox), and `applies` says that this changes what the
            # app runs with, for the footer. Both entries were the pin, whatever Save then did: the card stayed
            # on Strict under "Applies from the next update." while Save put the app on today's merged reviews,
            # with the network, at once (#1107's review, P4-3).
            by_kind, runs_as = {}, self._is_cli(url)
            for k in ("gui", "cli"):
                rk = self._resolved_sandbox(url, kind=chosen_card["kind"], is_cli=k == "cli") or {}
                corrected = self._kind_corrected_sandbox(url, k == "cli", chosen_card["kind"]) if (k == "cli") != runs_as else None
                if corrected is not None:
                    corrected["moves"] = sandbox.normalize(corrected["grants"]) != sandbox.normalize(rk.get("grants") or gs)
                    rk = corrected
                gk = rk.get("grants") or gs
                by_kind[k] = {"template": rk.get("template", "strict"), "level": sandbox.level_of(gk), "source": rk.get("source", "default"),
                              "applies": bool(rk.get("moves")), "grants": gk,
                              "chips": sandbox.summary_chips(gk, eff.root, own=eff.own) + sandbox.refused_chips(rk.get("refused"))}
            out["sandbox"]["byKind"] = by_kind
            # what the Trust whose recommendations these are suggests for the sandbox is asked, never applied by
            # a pick (R4.9.2): after a pick, and as the dialog opens, which an install with no dialog then does
            out["sandbox"]["ask"] = self._sandbox_questions(url, out["reviewer"], r, catalog.live_pick(url) is not None)
            if (out["sandbox"]["ask"]["stricter"] or {}).get("atOpening"):
                out["reasons"].append("sandbox")
                out["ask"] = True
            out["kind"] = {"detected": self._detected_kind(url), "choice": self._install_settings(url).get("cliKind") or ""}
        else:
            out["sandbox"] = {"applicable": False}
        if OS == "windows":
            # "Installs to" for each scope the dialog offers: an installed app's own folder for its
            # scope, Settings' for a new install or a move to the other (R4.3.1, R15.4.1; CR1.8-36)
            # `installedFor`: what the installed app's own installer installed for, where it is one that decides
            # its scope itself; `notes`: the row's note for each case (R15.7.2; CR1 #1127, #496)
            from appkata_core import windows as _win
            out["windows"] = {"scope": eff.scope, "motw": eff.motw,
                              "installedFor": _win.installer_installed_for(self._install_record(url)) if a.get("installed") else "",
                              "notes": _win.install_for_notes(),
                              "folderEveryone": dataclasses.replace(eff, scope="everyone").root,
                              "folderMe": dataclasses.replace(eff, scope="me").root}
        return out

    # the install dialog's own keys in app_settings.install: how to install (R4.9.3) and the package
    # channel (R16.3). Everything else in that row — the sandbox pin, the "seen" marker, the user's
    # sandbox choice — belongs to other code and survives a dialog answer.
    # `file` is the name of the picked card's file: the install takes that file, and an update the
    # later release's file of its card, where the kind alone names the first of two .exe cards (CR1 #792)
    # `optionsFrom` is the Trust picked in "Settings recommended by" (catalog.OPTIONS_FROM), kept for later installs
    _PORTABLE_KEYS = ("kind", "file", "exeKind", "appMenu", "commandLink", "stableName", "autoUpdate", "scope", "motw", "cliKind",
                      catalog.OPTIONS_FROM)
    # `value` and `remote` are the picked channel card's own: the Flatpak's app ID and remote, or the
    # package's name. A later Install goes through the channel unasked only for that card (R16.3.3; P1-3)
    _CHANNEL_KEYS = ("channel", "updates", "value", "remote")

    @staticmethod
    def _said_what_the_exe_is(c: dict) -> bool:
        """Whether an answer of the install dialog says what its `.exe` is as the user's own choice (R4.9.3): the
        card was one AppKata couldn't classify, where the dialog asks "portable or installer?", which the dialog
        says in a key of its own, `asked`. Every other card's `exeKind` is what AppKata worked out (the manifest,
        the probe), which the dialog sends back as it got it.

        It was read from the answer's `category` being "unknown", a value the dialog never sends: for the card it
        asked about it sends what the answer made of it, "portable" or "system". So no answer was ever kept: the
        next update worked the file out again, a manifest came before the user's answer, and a file nothing
        classifies was run as an installer (pass 2 of #1096's review, P2-1).

        Only the user's choice is kept with the app. What was worked out was kept too, as if it were an answer,
        and then came before the manifest at every update: a project that changed its `.exe` from an installer to
        a portable program, and said so, had the program run with the installer's arguments from then on
        (PR #1096's review, question 1; the walk thru of Dec 31, item 57)."""
        return bool(c.get("exeKind")) and c.get("asked") is True

    def _install_record(self, url: str) -> dict:
        """The record of the app's install: {} for an app that isn't installed, or whose record can't be read."""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        try:
            rec = json.loads(row["record"] or "{}") if row else {}
        except ValueError:
            return {}
        return rec if isinstance(rec, dict) else {}

    def _answer_install_dialog(self, url: str, answer: dict) -> None:
        """Replace the install dialog's keys in the app's settings row with this answer, keeping the
        rest. Regression (A1.12.5, R17.11): the row was rewritten from the dialog's fields alone, so
        re-saving Install options dropped `sandboxPinned`, `sandboxReviewSeen` and a `sandbox` choice
        the dialog didn't send (it only sends the card when it was touched), and the next install
        re-pinned from the current reviews — the silent widening the pin exists to prevent."""
        saved = self._install_settings(url)
        for k in self._PORTABLE_KEYS + self._CHANNEL_KEYS:
            saved.pop(k, None)
        saved.update(answer)
        self._set_install_settings(url, saved)

    @Slot(str, "QVariant")
    def installWith(self, url: str, choice) -> None:
        """The install dialog's answer: saved for updates, then installed (R4.9.3)."""
        c = dict(_plain(choice))
        if c.get("channel") in ("flatpak", "package"):        # a package channel (R16.3)
            self._choose_channel(url, c)
            return
        kind_was = self._is_cli(url)
        before_options = self._resolved_sandbox(url)          # what the Audit compares a sandbox change with (R17.16)
        settings_before = self._install_settings(url)         # what goes back if it can't be applied (P5-3)
        # "This app updates itself" is an answer only where the user ticked or unticked the box (the dialog sends it
        # then alone, as it sends the Sandbox card only where it was touched). It was sent at every Save, as read
        # for the version the dialog read at, and kept as the user's own: a Save with nothing changed, at an
        # update whose review says "yes", marked the installed copy as updating itself, and it was never updated
        # again (#1107's review, P4-18). An answer of an earlier Save stays, unless a Trust was picked in this
        # one: every value then follows the pick (R4.9.2).
        if c.get("autoUpdate") is None:
            c.pop("autoUpdate", None)
            if not c.get("picked") and "autoUpdate" in settings_before:
                c["autoUpdate"] = settings_before["autoUpdate"]
        saved = {k: c[k] for k in self._PORTABLE_KEYS if k in c and not (k == "cliKind" and c[k] not in ("cli", "gui"))}
        if not self._said_what_the_exe_is(c):
            saved.pop("exeKind", None)          # what AppKata found the file to be is found again at each install (R4.9.3)
        if c.get("sandbox") is not None and sandbox.config_error(c["sandbox"]):
            self._toast.emit("error", f"That sandbox choice can't be applied: {sandbox.config_error(c['sandbox'])}.")
            c.pop("sandbox")
        if c.get("sandbox") is not None:         # the Sandbox card's choice, when the user changed it (R17.11)
            saved["sandbox"] = dict(c["sandbox"])
            # the dialog asks about the reviewers' suggestion where it isn't what the card shows, so this choice
            # was made knowing it: the review badge must not greet the user after the install (R17.11).
            # The suggestion known is the one the dialog showed, which is the plan's version's (planFor's, the
            # version an install of it installs); read here with no version it was the installed version's, and
            # where a review's Sandbox line differs by version the badge was raised at once after the very
            # install the user answered (#1107's review, P3-33). Save alone, with an update waiting, applies to
            # the installed copy: the badge compares at the installed version until the update is made, so that
            # version's suggestion is the marker, and the one the dialog showed is kept for after the update.
            row = self._app(url) or {}
            installs = c.get("install", True) or not row.get("installed")
            shown = (row.get("updateTo") or row.get("version") or "") if installs else self._options_version(row)
            with catalog.at_version(url, shown):
                seen_shown = self._review_suggestion_summary(url)
            if installs or shown == row.get("installed"):
                saved["sandboxReviewSeen"] = seen_shown
                saved.pop("sandboxReviewSeenAt", None)          # (an earlier Save's marker was of the choice this one replaces)
            else:
                saved["sandboxReviewSeen"] = self._review_suggestion_summary(url)
                saved["sandboxReviewSeenAt"] = {"version": shown, "terms": seen_shown}
        if isinstance(c.get("sandboxAnswered"), dict):
            # the dialog's question about a Trust whose sandbox isn't the strictest was answered, for what the
            # Trusts suggest now: kept with the pick, so it isn't asked again until a suggestion changes (R4.9.2)
            saved["sandboxAnswered"] = dict(c["sandboxAnswered"])
        self._answer_install_dialog(url, saved)
        a = self._app(url)
        self._audit("you", "app", "chose how to install", a["name"] if a else url, url,
                    {"as": c.get("label") or c.get("kind"), "portable": c.get("category") == "portable"})
        self.reload()
        if c.get("install", True):
            self._install(url, "", c)
        elif a and a.get("installed") and c.get("scope") and c["scope"] != self._installed_scope(url):
            self._install(url, a["installed"], c, pin=False)     # for someone else now: reinstall it (R15.4.1)
        elif (a and a.get("installed") and not a.get("foreign") and c.get("sandbox") is None and kind_was != self._is_cli(url)
              and self._user_sandbox_config(url) is None):
            # the user corrected the app's kind (R17.3.3): with no sandbox of their own, the default for
            # that kind applies now, as a choice in the dialog would (review 2, F4). Only what the kind
            # decides: where the app's Trusts say what its sandbox is, the grants it is pinned to stay, and
            # what the reviews have come to suggest since the install stays the review badge's to say
            # (R17.11). The pin was dropped here and today's merged reviews pinned in its place, so a
            # correction of the kind alone widened what the app ran with, with nothing shown, and cleared the
            # badge, a deliberate "Keep mine" undone too (#1107's review, P4-3; the owner's question Q4-4, A).
            before = self._resolved_sandbox(url)
            corrected = self._kind_corrected_sandbox(url, self._is_cli(url))
            if corrected is not None:
                self._pin_sandbox(url, corrected)
            if self._apply_sandbox(url, settings_before, self._SANDBOX_KEYS + ("cliKind",)):     # else both went back (P5-3)
                r = self._resolved_sandbox(url)
                self._audit("you", "app", "set the sandbox of", a["name"], url,
                            self._sandbox_detail(url, before, r, kind="command-line tool" if self._is_cli(url) else "app"))
            self.reload()
        elif c.get("sandbox") is not None and a and a.get("installed") and not a.get("foreign"):
            # Install options... on an installed app: the sandbox choice applies now, as the Sandbox
            # dialog's does, and is audited like it (R17.16). Round four, R4-3: it was saved and shown
            # in App Detail as in force while the launcher kept the old grants until the next update.
            if self._apply_sandbox(url, settings_before):       # else the choice went back with it (P5-3)
                r = self._resolved_sandbox(url)
                self._audit("you", "app", "set the sandbox of", a["name"], url, self._sandbox_detail(url, before_options, r))
            self.reload()

    # ---------------------------------------------------------------- package channels (R16)
    def _choose_channel(self, url: str, c: dict) -> None:
        a = self._app(url)
        opt = dict(c.get("option") or {})
        saved = {"channel": c["channel"], "value": opt.get("value") or "",
                 **({"remote": opt["remote"]} if c["channel"] == "flatpak" and opt.get("remote") else {}),
                 **({"updates": c["updates"]} if c.get("updates") else {}),
                 **({catalog.OPTIONS_FROM: c[catalog.OPTIONS_FROM]} if c.get(catalog.OPTIONS_FROM) is not None else {})}
        self._answer_install_dialog(url, saved)
        self._audit("you", "app", "chose how to install", a["name"] if a else url, url,
                    {"as": c.get("label") or c["channel"], **({"updates": c["updates"]} if c.get("updates") else {})})
        if not c.get("install", True):          # Install options…: who updates it (R16.5.3)
            if a and a.get("ch") and c.get("updates"):
                install.set_update_owner(self.db, url, c["updates"])
            self.reload()
            return
        self.reload()
        self._install_channel(url, opt, c.get("updates", ""))

    @Slot(str, "QVariant", str)
    def addFlathubAndInstall(self, url: str, option, updates: str) -> None:
        """The answer to "Add Flathub?" (R16.3.4). Asked for a release's Flatpak bundle (R4.3.2),
        whose `option` says so, it adds Flathub and installs the bundle again, with what the
        install was asked the first time."""
        option = dict(_plain(option))
        if option.get("release"):
            self._install(url, option.get("version") or "", option.get("choice") or None, option.get("pin", True), asked=True,
                          add_flathub=True)
            return
        self._install_channel(url, option, updates, add_flathub=True)

    @Slot(str, "QVariant")
    def flathubDeclined(self, url: str, option) -> None:
        """ "Add Flathub?" ended without its answer: the dialog was closed, or another question
        took its place (ConfirmDialog's `ended`). For a Flatpak on Flathub nothing was done and
        nothing is said (R16.3.4). For a release's Flatpak bundle (R4.3.2) the install had ended
        already, as it does for any remote a bundle sets up: its error is said now. The App log
        has it since the install ended (:meth:`_install`), so it is not logged again here."""
        option = dict(_plain(option) or {})
        if option.get("release") and option.get("refusal"):
            name = (self._app(url) or {}).get("name") or url
            log.info("install %s: \"Add Flathub?\" was not answered with Add Flathub", name)
            self._toast.emit("error", f"{name}: {option['refusal']}")

    @Slot(str, "QVariant", str)
    def installChannelConfirmed(self, url: str, option, updates: str) -> None:
        """Install after the user confirmed a plan that changes other packages (R16.3.5)."""
        self._install_channel(url, dict(_plain(option)), updates, confirmed=True)

    def _install_channel(self, url: str, option: dict, updates: str, confirmed: bool = False, add_flathub: bool = False,
                         update: bool = False) -> None:
        from appkata_core.pkgbackend import NeedsConfirmation, PackageError, Refused
        a = self._app(url)
        if not a or self._closing or self._taken(url, say_install=False):
            return
        self._cancel.discard(url)
        self._busy[url] = {"phase": "Waiting", "progress": 0.0, "got": 0, "total": 0, "speed": 0}
        self.busyChanged.emit()

        def prog(frac, *_):
            f = frac if isinstance(frac, float) and frac <= 1 else 0.0
            self._busy[url] = {**self._busy.get(url, {}), "phase": "Installing", "progress": f}
            self.busyChanged.emit()

        def phase(name):
            if name == "Installing":
                self._to_installing(url)
            else:
                self._busy[url] = {**self._busy.get(url, {}), "phase": name}
            self.busyChanged.emit()

        def waiting(holder):
            self._busy[url] = {**self._busy.get(url, {}), "phase": "Waiting", "holder": holder}
            self.busyChanged.emit()

        def work():
            self._install_lock.acquire()
            try:        # at once: whatever is raised after the lock is taken gives it back (CR1, #983)
                was = a["installed"]
                # taken out of the queue while it waited its turn (R4.8.3), or AppKata is quitting (R1.7.3). The
                # package manager isn't interrupted once it runs, so a queued install that was cancelled went on
                # and installed: nothing asked here, as _install does
                if url in self._cancel or self._closing:
                    raise install.Cancelled()
                # ...and while it waits for another package manager to finish, quitting is a cancel too
                cancel = lambda: url in self._cancel or (self._closing and self._busy.get(url, {}).get("phase") == "Waiting")
                if update:
                    self._to_installing(url)        # update_channel names no phase: it is one from its start
                    rec = install.update_channel(self.db, url, prog, cancel, waiting, confirmed)
                else:
                    rec = install.install_channel(self.db, a, option, prog, cancel, phase, waiting, confirmed, add_flathub)
                    if updates:
                        install.set_update_owner(self.db, url, updates)
                row = self.db.one("SELECT version FROM installs WHERE url=?", (url,)) or {}
                self._audit("you", "app", "updated" if update else "installed", a["name"], url,
                            {"version": row.get("version", ""), "from": was or None,
                             "channel": rec.get("flatpak") and "Flatpak " + rec["flatpak"] or rec.get("package") and f"{rec.get('manager')} {rec['package']}"})
                self._toast.emit("info", f"{a['name']} {row.get('version', '')} {'updated' if update else 'installed'}.")
            except install.NeedsFlathub:
                self._flathubNeeded.emit({"url": url, "name": a["name"], "option": option, "updates": updates})
            except NeedsConfirmation as e:
                self._planConfirm.emit({"url": url, "name": a["name"], "action": "update" if update else "install",
                                        "lines": list(e.lines), "option": option, "updates": updates})
            except Refused as e:
                self._planConfirm.emit({"url": url, "name": a["name"], "action": "update" if update else "install",
                                        "lines": [str(e)], "refused": True})
            except install.Cancelled:
                self._say_cancelled(url, a["name"])
            except (install.InstallError, PackageError, SourceError) as e:
                log.warning("channel install %s failed: %s", a["name"], e)
                self._toast.emit("error", f"{a['name']}: {e}")
            except Exception as e:      # noqa: BLE001
                log.exception("channel install %s crashed", a["name"])
                self._toast.emit("error", f"{a['name']}: {e}")
            finally:
                self._install_lock.release()
                self._cancel.discard(url)
                self._stopped.discard(url)
                self._busy.pop(url, None)
                self.busyChanged.emit()
                self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def updateChannelConfirmed(self, url: str) -> None:
        self._install_channel(url, {}, "", confirmed=True, update=True)

    @Slot(str)
    def adopt(self, url: str) -> None:
        """Track a copy installed outside AppKata that a channel matches exactly (R16.4.2)."""
        a = self._app(url)
        try:
            rec = foreign.adopt(self.db, url)
        except (ValueError, install.InstallError) as e:
            self._toast.emit("error", str(e))
            return
        self._audit("you", "app", "adopted", a["name"] if a else url, url,
                    {"channel": rec.get("flatpak") and "Flatpak " + rec["flatpak"] or f"{rec.get('manager')} {rec.get('package')}"})
        self._toast.emit("info", f"{a['name'] if a else 'The app'} is now tracked.")
        self.reload()

    @Slot(str)
    def uninstallConfirmed(self, url: str) -> None:
        self._uninstall(url, True)

    def _installed_scope(self, url: str) -> str:
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        return json.loads(row["record"] or "{}").get("scope", "me") if row else ""

    @Slot(str, str)
    def installVersion(self, url: str, version: str) -> None:
        """Install a chosen (usually older) version, and pin it there (R5.7.5)."""
        self._install(url, version)

    @Slot(str)
    def installReleaseConfirmed(self, url: str) -> None:
        """Install a release's .deb or .rpm after confirming the packages it changes (R16.3.5)."""
        self._install(url, "", None, confirmed=True)

    def _install(self, url: str, version: str, choice=None, pin: bool = True, confirmed: bool = False,
                 asked: bool = False, add_flathub: bool = False) -> None:
        a = self._app(url)
        if not a or self._closing or self._taken(url, say_install=False):
            return
        if not asked and self._setup_prompt_needed(url, choice):     # the first need: ask before installing (R17.10)
            self.sandboxSetupNeeded.emit({"url": url, "name": a["name"], "version": version, "choice": choice or {},
                                          "pin": pin, "confirmed": confirmed,
                                          "waitingNote": self._sb_support().get("waitingNote", "")})
            return
        if a.get("self") and (not a.get("selfManaged") or a.get("trackOnly")):   # notify only (R2.11.4, R2.11.6)
            self._open_link(url + "/releases")
            return
        if a["foreign"]:
            self._toast.emit("error", f"{a['name']} is installed another way (uninstall that copy first).")
            return
        if a.get("ch"):                    # installed from a package channel: update through it (R16.5.5)
            self._install_channel(url, {}, "", update=True)
            return
        target = version or a["updateTo"] or a["version"]
        was = a["installed"]
        had = self._sandbox_state(url)            # (a launcher, a fresh home): what this install may change (R17.13)
        self._cancel.discard(url)
        self._busy[url] = {"phase": "Waiting", "progress": 0.0, "got": 0, "total": 0, "speed": 0}
        self.busyChanged.emit()
        started = [0.0, 0]          # time and bytes of the last speed sample

        def prog(got, total):
            t = time.monotonic()
            b = self._busy.get(url, {})
            if b.get("committed"):      # a package manager's progress, once installing (a .deb, an .rpm): no download's,
                self._busy[url] = {**b, "progress": got / total if total else b.get("progress", 1.0)}   # and it stays Installing
                self.busyChanged.emit()
                return
            speed = b.get("speed", 0)
            if t - started[0] >= 0.5:
                speed = (got - started[1]) / (t - started[0]) if started[0] else 0
                started[0], started[1] = t, got
            self._busy[url] = {"phase": "Downloading", "progress": got / total if total else 0.0, "got": got, "total": total,
                               "speed": speed}
            self.busyChanged.emit()

        def phase(name):
            if name == "Installing":
                self._to_installing(url, progress=1.0)
            else:
                self._busy[url] = {**self._busy.get(url, {}), "phase": name, "progress": 1.0}
            self.busyChanged.emit()

        def cancel() -> bool:
            if url in self._stopped:        # a Quit's stop, which keeps the download (_unqueue)
                raise install.Stopped()
            return url in self._cancel

        def work():
            # the version being installed, for every reader of a Trust's options on this thread that is given none:
            # the reviews' sandbox lines are this version's (catalog.at_version; #1107's review, P2-9)
            reading = contextlib.ExitStack()
            reading.enter_context(catalog.at_version(url, target))
            self._install_lock.acquire()
            try:
                if url in self._cancel or self._closing:
                    raise install.Cancelled()
                started[0] = time.monotonic()
                self._busy[url] = {**self._busy[url], "phase": "Downloading"}
                self.busyChanged.emit()
                rel = sync.ensure_assets(self.db, self.http, url, target)
                from appkata_core.assets import exe_kind_saved
                from appkata_core.platform import OS, arch, linux_family
                assets = [Asset(**x) for x in (rel or {}).get("assets", [])]
                saved = dict(choice or {}) or a.get("installChoice") or {}
                prefer = saved.get("kind") or a.get("installKind") or ""
                # the file of the card that was picked, by its name, and at an update the release's
                # file of that card (R4.9.2, R4.9.3). By the card's kind alone, the installer .exe's
                # card downloaded the portable .exe, the first of that kind, and what the card said
                # an .exe is was said of that other file (CR1 #792)
                # ...with the download filter, and below the options, that the reviews recommend for the version
                # being installed (catalog.options_version)
                ch = catalog.choose_with(catalog.source_at(self.db, url, target, OS, arch()), assets, OS, arch(), linux_family(), prefer,
                                         saved.get("file") or "")
                if not rel or not ch.asset:
                    raise install.InstallError(f"no download for this computer in {target}")
                ek = exe_kind_saved(saved, ch.asset.name)
                # what is kept with the app (R4.9.3): the user's own answer, given now or kept from before, and never
                # what this install worked out, which the next one works out again
                said = ek if not choice or self._said_what_the_exe_is(saved) else ""
                if ch.kind == "exe" and not ek:
                    # the install dialog's answer, then the project's manifest, then what the file shows (R4.2.1, R2.7)
                    # ...and where nothing says what this release's file is, it is taken for what the installed copy
                    # is, a portable program (R4.9.3), as the catalog's card and the dialog's take it
                    from appkata_core.assets import exe_kind_installed
                    ek = exe_kind_installed(self._exe_kind(a, ch.asset, assets), self._install_record(url))
                port = self._app_options(url, choice, target)
                if OS == "windows":
                    # Who it's for, as the dialog's row would start (R15.7.2, _scope_of): the user's choice or
                    # the scope it is installed for, else, where nobody chose (an install that shows no dialog,
                    # of an app not installed), the choice this computer's record of the installer leaves. Only
                    # this computer's: a review's line moves no install that shows no dialog, which opens the
                    # dialog instead (_plan_of). And only an installer that can be asked for either scope; a
                    # portable app goes where Settings says
                    port = dataclasses.replace(port, scope=self._scope_of(url, target, ch.kind, ek, saved.get("scope") or self._installed_scope(url),
                                                                          port.scope)["silent"])
                sbx = self._sandbox_for_install(url, kind=ch.kind)    # the grant set to bake in (R17.4, R17.11)
                refused = self._command_refused(url)      # before: a refusal is said when it is news (R4.3.1.3)
                rec, facts = {}, {}
                if pin and target in install.kept_versions(self.db, url):      # a kept version: no download (R4.3.1.5)
                    # ...and no phase of switch_to's own: it is an install that can't be stopped from its start
                    # (`current`, the links, the menu entry and the record are changed one after the other), as
                    # update_channel is. Without the mark a quit, or Restart AppKata, went ahead in the middle
                    # of it, and "Quit while installing?" listed it as a download (#845's review, U01-2)
                    phase("Installing")
                    install.switch_to(self.db, {**a, "sandbox": sbx}, target, port, rel["date"])
                else:
                    # the app's kind is known once its files are placed (R17.3.3, review 2 F4): install()
                    # asks for the grant set again with it, and drops a command-line tool's menu entry
                    # when that option was only Settings' default
                    ck = self._install_settings(url).get("cliKind")
                    rec = install.install(self.db, {**a, "date": rel["date"], "installVersion": target, "exeKind": ek,
                                                    "autoUpdate": self._updates_itself({"autoUpdate": self._auto_update_said(
                                                        url, self._install_settings(url), target, squirrel=ch.kind == "exe" and ek == "squirrel")[0]}, sbx),
                                                    "selfSetup": bool(a.get("self")),
                                                    "sandbox": sbx, "confirmed": confirmed, "addFlathub": add_flathub,
                                                    "sandbox_for_kind": lambda is_cli, k=ch.kind: self._sandbox_for_install(url, kind=k, is_cli=is_cli),
                                                    "menuFromDefault": self._menu_from_default(url, choice, a, target),
                                                    **({"cliKind": ck} if ck in ("cli", "gui") else {})},
                                          ch.asset, ch.kind, assets, prog, cancel=cancel, portable=port,
                                          phase=phase)
                    if rec.get("restart"):
                        self._toast.emit("info", f"Restart Windows to finish installing {a['name']}.")
                    did = rec.get("installerDid") if isinstance(rec.get("installerDid"), dict) else {}
                    facts = {}
                    for asked, got in did.items():
                        from appkata_core.windows import install_facts
                        facts.update(install_facts(asked, got))
                        if got != asked and got in ("me", "everyone"):
                            # asked for one scope, and its installer installed for the other: said, and the app's
                            # option follows what is installed, so the next install asks for what it will get
                            # (CR1, #977; the other way round by the walk thru of Dec 31, item 3)
                            if got == "everyone":
                                self._toast.emit("info", f"{a['name']} installed for everyone: its installer installs for no single account")
                            else:
                                self._toast.emit("info", f"{a['name']} installed for you only: its installer doesn't install for everyone")
                            port = dataclasses.replace(port, scope=got)
                    if not did and rec.get("installer") and rec.get("scope") in ("me", "everyone") and rec["scope"] != port.scope:
                        # An installer that decides its scope itself (it can't be asked): what it installed for is
                        # the app's option from now on, as for the one above, so the dialog shows what is
                        # installed and the next install asks for what it will get (#1104).
                        from appkata_core import windows as _windows
                        if "everyone" not in _windows.scopes(ch.kind, ek):
                            port = dataclasses.replace(port, scope=rec["scope"])
                    if rec.get("msvcrt"):
                        from appkata_core.windows import msvcrt_installed
                        state = self._msvcrt_state(url, msvcrt_installed(), rec.get("msvcrtNeeds", ""))
                        if state in ("missing", "older"):
                            self._msvcrtNeeded.emit({"url": url, "name": a["name"], "older": state == "older"})
                if "appMenu" in (rec.get("options") or {}):       # what install() applied (a tool's menu entry dropped)
                    port.app_menu = bool(rec["options"]["appMenu"])
                self._save_options(url, port, {"kind": ch.kind, "file": ch.asset.name, "exeKind": said,
                                               # the facts this run showed of the installer, over those an earlier
                                               # run recorded (_install_for_here)
                                               **({"installFor": {**self._install_for_here(url), **facts}} if facts else {})})
                self._settle_sandbox(url, ch.kind, had if was else None)
                action = "updated" if was and not version else "installed" if pin else "reinstalled"
                if version and pin:      # an older version stays put until unpinned
                    self.db.x("INSERT INTO app_settings(url, pinned) VALUES(?,?) ON CONFLICT(url) DO UPDATE SET pinned=excluded.pinned",
                              (url, target))
                self._audit("you", "app", action, a["name"], url, {"version": target, "from": was or None, "file": ch.asset.name,
                                                                    "pinned": bool(version and pin),
                                                                    **({"launcher": h} if (h := self._launcher_hash(url)) else {})})
                if a.get("self"):
                    self._toast.emit("info", f"AppKata {target} installed. Restart to use it.")
                else:
                    # with what the install has to say besides: an update through a Flatpak bundle that set up
                    # a remote, which is kept and recorded while the remote is taken out (R4.3.2)
                    # ("and pinned" of a version that was asked for and pinned, above: the move Install options makes
                    # asks for the installed version and pins nothing, and was said to have: P2-19 of #1096's review)
                    self._toast.emit("info", f"{a['name']} {target} installed" + (" and pinned." if version and pin else ".")
                                     + self._command_note(self._command_refused(url), refused)
                                     + (f" {rec['note']}." if rec.get("note") else ""))
            except PackageNeedsConfirmation as e:          # a .deb/.rpm that changes other packages (R16.3.5)
                self._planConfirm.emit({"url": url, "name": a["name"], "action": "install-release", "lines": list(e.lines)})
            except PackageRefused as e:
                self._planConfirm.emit({"url": url, "name": a["name"], "action": "install-release", "lines": [str(e)], "refused": True})
            except install.NeedsFlathub as e:
                # A Flatpak bundle that gets its runtime from Flathub, for a user without Flathub (R4.3.2): "Add Flathub?" is
                # asked, once, with what this install was asked, and its error's words for an answer that isn't Yes. After
                # the Yes the same answer from the install is its error: the question never comes again (CR1.3-38's class).
                # The install has ended with its refusal either way, and the App log says so here, as a warning like any
                # install's error (R14.1): the question's answer may never come (read 3 of #815, R3-2).
                if add_flathub:
                    log.warning("install %s %s failed: %s", a["name"], target, e)
                    self._toast.emit("error", f"{a['name']}: {e}")
                else:
                    log.warning("install %s %s failed: %s; asking \"Add Flathub?\"", a["name"], target, e)
                    self._flathubNeeded.emit({"url": url, "name": a["name"], "updates": "", "option": {
                        "release": True, "version": version, "choice": dict(choice or {}), "pin": pin, "refusal": str(e)}})
            except install.Stopped:
                log.info("install %s %s stopped by the Quit; a partial download is kept", a["name"], target)
                self._quitStopped.emit(f"{a['name']}: Cancelled by app quit")
            except install.Cancelled:
                log.info("install %s %s cancelled", a["name"], target)
                self._say_cancelled(url, a["name"])
            except install.InUse as e:
                log.info("install %s %s waits: running from %s", a["name"], target, e.programs)
                self._inUse.emit({"url": url, "name": a["name"], "action": "install", "version": version,
                                  "programs": [os.path.basename(x) for x in e.programs]})
            except install.MovedOut as e:
                # a move that left the app uninstalled (R15.4.1): its words are whole, the app's name among them
                log.warning("install %s %s failed: %s", a["name"], target, e)
                # The install that failed is no Audit entry (R13.3), and the uninstall before it didn't fail: the
                # Audit's last word on the app was its install, with nothing to say it is gone, or since when
                # (pass 2 of #1096's review, P2-7). Recorded as Uninstall records one, with why.
                # It is said first, and each entry is written where it can be: see NotRecorded's end below (P5-2).
                self._toast.emit("error", str(e))
                self._audit_after_saying("you", "app", "uninstalled", a["name"], url,
                                         {"version": e.version, "file": e.file, "why": e.why})
            except install.NotRecorded as e:
                # a move whose new copy is installed and couldn't be recorded (R15.4.1): the old copy was uninstalled
                # and a new one installed, and the Audit says both, each with why it is there (R13.3). It was a
                # plain error, which is no entry: the Audit's last word on the app was its old copy's install
                # (pass 4 of #1096's review, P4-5).
                # The message is said first, and each entry is written where it can be. The entries came first, plain
                # writes of the database, and this end comes chiefly from that database failing (locked, a full disk):
                # the first write raised here, inside the handler, so the thread ended with a traceback and the user,
                # whose old copy was uninstalled and whose new one has no record, was told nothing: not the one
                # message that says to uninstall it from Windows Settings first (pass 5 of #1096's review, P5-2).
                log.warning("install %s %s failed: %s", a["name"], target, e)
                self._toast.emit("error", f"{a['name']}: {e}")
                self._audit_after_saying("you", "app", "uninstalled", a["name"], url,
                                         {"version": e.version, "file": e.file, "why": "its move's new install was not recorded"})
                self._audit_after_saying("you", "app", "installed", a["name"], url,
                                         {"version": e.new_version, "from": e.version or None, "file": e.new_file, "why": "by a move, and not recorded"})
            except install.OwnSetupRefused as e:
                # said as it is: after the app's name, as below, it read "AppKata: Update not installed: ...", the
                # name a message leaves out, and not the sentence R2.11.5 gives (PR #970's review, P1-8; the VM run)
                log.warning("install %s %s failed: %s", a["name"], target, e)
                self._toast.emit("error", str(e))
            except (install.InstallError, SourceError) as e:
                log.warning("install %s %s failed: %s", a["name"], target, e)
                self._toast.emit("error", f"{a['name']}: {e}")
            except Exception as e:      # noqa: BLE001
                log.exception("install %s %s crashed", a["name"], target)
                self._toast.emit("error", f"{a['name']}: {e}")
            finally:
                reading.close()
                self._install_lock.release()
                self._cancel.discard(url)
                self._stopped.discard(url)
                self._busy.pop(url, None)
                self.busyChanged.emit()
                self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    def _msvcrt_state(self, url: str, runtime: str, needs: str) -> str:
        """What the installed run-time is to the app at `url` (windows.msvcrt_state: "", "missing" or "older"),
        and two more: "still-older", for a run-time older than the app needs that the offered install has already
        left so (_msvcrt_left_older), and "restart", for one that is missing or older while the offered install
        waits for a restart of Windows (_msvcrt_restart). The install is offered for "missing" and "older" alone
        (R15.18.3)."""
        from appkata_core.windows import msvcrt_state
        state = msvcrt_state(runtime, needs)
        waits = self._msvcrt_restart(runtime)
        if state in ("missing", "older") and waits:
            return "restart"
        if state == "older" and self._install_settings(url).get("msvcrtStillOlder") == runtime:
            return "still-older"
        return state

    def _msvcrt_mark(self) -> dict:
        """The restart state the offered install of the run-time left, as kept: {"runtime": what the DLL read
        before it ("none" for no DLL), "boot": when Windows had started, "download": the version of Microsoft's
        file that was installed}, or {} with none."""
        try:
            kept = json.loads(self.db.get("msvcrt_restart", "") or "{}")
        except ValueError:
            return {}
        return kept if isinstance(kept, dict) and kept.get("runtime") else {}

    def _msvcrt_restart(self, runtime: str, pending: bool | None = None, download: str = "") -> bool:
        """Whether the offered install of the run-time ended with a restart of Windows pending that hasn't
        happened yet. Microsoft's installer can't replace a DLL some program has loaded: Windows puts the new one
        in at its next start, and until then the DLL reads as it did before. So the version it read before that
        install is kept, with when Windows had started (`pending` True; "none" for no DLL), and the restart is
        pending while the DLL still reads so and Windows hasn't started since; an install that ends with none
        pending (`pending` False) drops the mark. Read at once, the old DLL made AppKata say "Microsoft's
        download has no newer one", which wasn't so, and stop offering the install (#1107's review, P1-5).

        The state ends in _msvcrt_settle, at the next reload after the DLL reads another version or Windows has
        started again. It ended only when the DLL read another version: a restart that left the DLL as it was kept
        "restart Windows" for good with no offer and no way back to one, and one that put in a DLL still older
        was never read as its install owed (P2-10). The mark is this account's: another account of the computer
        reads the DLL by the usual rule until the restart (R15.18.3; P2-11)."""
        from appkata_core import windows
        if pending is not None:
            self.db.put("msvcrt_restart", json.dumps({"runtime": runtime or "none", "boot": windows.boot_time(), "download": download}) if pending else "")
            return pending
        kept = self._msvcrt_mark()
        return bool(kept) and kept["runtime"] == (runtime or "none") and not windows.started_since(kept.get("boot"), windows.boot_time())

    def _msvcrt_settle(self, runtime: str) -> None:
        """End a restart state that is over (_msvcrt_restart), and make the read its install owed, once: the DLL
        as it is now, against every app that needs the run-time, said as after an install that asked for no
        restart (_say_still_older). So a DLL the restart left still older is said, and the chip then offers the
        install again only where that could help."""
        kept = self._msvcrt_mark()
        if not kept or self._msvcrt_restart(runtime):
            return
        self.db.put("msvcrt_restart", "")
        log.info("the Visual C++ run-time's restart state ended: the DLL Windows loads reads %s (it read %s before the install)",
                 runtime or "none", kept["runtime"])
        self._say_still_older(*self._msvcrt_left_older(str(kept.get("download") or ""), runtime))

    def _msvcrt_left_older(self, download: str, runtime: str | None = None) -> tuple[list[str], list[str]]:
        """After the offered install of the run-time: the names of the apps it is still older than, in two lists.
        First those Microsoft's download is older than too (`download`: the version of the file that was
        installed): each is kept with the run-time's version in the options AppKata keeps for the app, so the
        install is offered for that app again only once the computer's run-time is another (R15.18.3), and an
        app named here before, for the same run-time, is not named again: it is said once. Then those the
        download would serve, or whose download's version isn't known: the install didn't replace the DLL
        Windows loads (Windows' record of the redistributable is as new as the download, so its installer
        changed nothing: exit 1638, or 0), which is said, and the offer stays. They were all told "Microsoft's
        download has no newer one" and closed, which for the second list wasn't so (#1107's review, P2-12).

        The download is Microsoft's newest v14 Redistributable. An app built with a toolset later than the
        download's counts that run-time as older for good: the chip warned and the install was
        offered at every install of the app, changing nothing (PR #1085's review, P1-18)."""
        from appkata_core.windows import msvcrt_installed, msvcrt_state
        runtime = msvcrt_installed() if runtime is None else runtime
        closed, unreplaced = [], []
        for a in list(self._apps):
            if not a.get("msvcrt") or msvcrt_state(runtime, a.get("msvcrtNeeds", "")) != "older":
                continue
            name = a.get("name") or a["url"]
            if not download or msvcrt_state(download, a.get("msvcrtNeeds", "")) != "older":
                unreplaced.append(name)
                continue
            saved = self._install_settings(a["url"])
            if saved.get("msvcrtStillOlder") != runtime:
                saved["msvcrtStillOlder"] = runtime
                self._set_install_settings(a["url"], saved)
                closed.append(name)
        if closed or unreplaced:
            log.warning("the Visual C++ run-time is %s after its install (Microsoft's download is %s), still older than %s need",
                        runtime, download or "of no version read", ", ".join(closed + unreplaced))
        return closed, unreplaced

    def _say_still_older(self, closed: list[str], unreplaced: list[str]) -> None:
        """The run-time is still older than these apps need, after its install (_msvcrt_left_older's two lists)."""
        from appkata_core import windows, wording
        for code, names in ((windows.MSVCRT_NO_NEWER, closed), (windows.MSVCRT_NOT_REPLACED, unreplaced)):
            if names:
                who = names[0] if len(names) == 1 else f"{names[0]} and {names[1]}" if len(names) == 2 else f"{len(names)} apps"
                self._toast.emit("error", wording.say(code, apps=who, many="no" if len(names) == 1 else "yes"))

    @Slot()
    def installMsvcrt(self) -> None:
        """Microsoft's Visual C++ run-time, for every app that needs it (R15.18.3)."""
        def work():
            try:
                from appkata_core.windows import msvcrt_installed
                before, read = msvcrt_installed(), {}
                meaning = install.install_msvcrt(read)
                self._audit("you", "app", "installed", "Microsoft Visual C++ Run-time", "", {"from": "Microsoft"})
                self._toast.emit("info", "Microsoft Visual C++ Run-time installed." +
                                 (" Restart Windows to finish." if meaning == "restart" else ""))
                # a restart pending, and the DLL as it was: the new one is in place only after it, so nothing is
                # concluded from this one (P1-5). With the DLL already another, or no restart asked, the usual read
                download = str(read.get("download") or "")
                waits = self._msvcrt_restart(before, meaning == "restart" and msvcrt_installed() == before, download)
                if not waits:
                    self._say_still_older(*self._msvcrt_left_older(download))
            except install.Cancelled:
                self._toast.emit("info", "Visual C++ run-time: cancelled.")
            except install.InstallError as e:
                self._toast.emit("error", f"Visual C++ run-time: {e}")
            except Exception as e:      # noqa: BLE001
                # an error nothing here names (the signature's check timing out, say): the user is told the
                # install didn't happen and why, as for any action that fails (the owner's question Q4-2, A).
                # "Installing…" went away and only the log said why. It goes on to the log (_ended_unexpectedly)
                from appkata_core import wording
                self._toast.emit("error", wording.say(install.RUNTIME_NOT_INSTALLED, cause=self._cause(e)))
                raise
            finally:
                # whatever ended it, the window reads the run-time again: an error nothing here expects left the
                # chip as it was before the install, with nothing said (P3-2; _start_held logs it)
                self._refresh.emit()
        self._start_held("the Visual C++ run-time's install", "Microsoft Visual C++ Run-time (Installing…)", work)

    @Slot(str)
    def cancelInstall(self, url: str) -> None:
        """Stop a download (its partial file is deleted) or take a waiting app out of the queue (R4.8.3)."""
        if url in self._busy:
            self._cancel.add(url)
            if self._busy[url].get("phase") == "Waiting":
                self._busy[url] = {**self._busy[url], "phase": "Cancelling"}
                self.busyChanged.emit()

    @Property(bool, notify=busyChanged)
    def installing(self) -> bool:
        return bool(self._busy)

    @Slot(str)
    def update(self, url: str) -> None:
        a = self._app(url)
        if a and a["state"] == "selfupdating":
            self._toast.emit("info", f"{a['name']} updates itself.")
            return
        if a and a["state"] == "system":
            self._toast.emit("info", f"{a['name']} is updated by {a['ch'].get('updatesBy') or 'the system'}.")
            return
        if a and a.get("permsGrow"):           # asks first (R16.6.3)
            self.permsNeeded.emit(url)
            return
        self.install(url)

    @Slot(str)
    def updateWithPermissions(self, url: str) -> None:
        """The user accepted an update that asks for more permissions (R16.6.3)."""
        self.install(url)

    @Slot()
    def updateAll(self) -> None:
        """Queues every update; they install one at a time (R4.8.1). Apps that update
        themselves aren't in it (R4.10.1)."""
        for a in [x for x in self._apps if x["state"] == "update" and not x.get("trackOnly") and not x.get("updateAvoided")
                  and not x.get("permsGrow")]:          # an update asking for more permissions asks first (R16.6.3)
            self.install(a["url"])

    @Slot(str)
    def uninstall(self, url: str) -> None:
        self._uninstall(url, False)

    def _uninstall(self, url: str, confirmed: bool, remove_home: bool = False) -> None:
        from appkata_core.pkgbackend import NeedsConfirmation, Refused
        a = self._app(url)
        if url == APPKATA_REPO:
            self._toast.emit("error", "Uninstall unsupported: this is the running app")
            return
        if self._taken(url):        # its uninstall already runs, or an install of it does (CR1, #862)
            return
        self._uninstalling.add(url)
        def work():
            try:
                ver = a["installed"] if a else ""
                left = install.uninstall(self.db, url, confirmed=confirmed, remove_sandbox=remove_home)
                self._pin_sandbox(url, None)        # a reinstall resolves its sandbox afresh (R17.11)
                self._audit("you", "app", "uninstalled", a["name"] if a else url, url, {"version": ver})
                self._toast.emit("info", f"{a['name'] if a else 'App'} uninstalled.{self._left_note(left)}")
            except NeedsConfirmation as e:          # it would remove other packages too (R16.4.3)
                self._planConfirm.emit({"url": url, "name": a["name"] if a else "", "action": "uninstall", "lines": list(e.lines)})
            except Refused as e:
                self._planConfirm.emit({"url": url, "name": a["name"] if a else "", "action": "uninstall", "lines": [str(e)],
                                        "refused": True})
            except install.Cancelled:
                self._toast.emit("info", f"{a['name'] if a else 'App'}: cancelled.")
            except install.InUse as e:
                self._inUse.emit({"url": url, "name": a["name"] if a else "", "action": "uninstall", "version": "",
                                  "programs": [os.path.basename(x) for x in e.programs]})
            except install.InstallError as e:
                self._toast.emit("error", str(e))
            except Exception as e:      # noqa: BLE001
                # an error the uninstall doesn't name (a record that can't be read, a file that can't be removed):
                # said, as any action's failure is (Q4-2, A), and then logged with the window read again
                from appkata_core import wording
                self._toast.emit("error", wording.say(install.NOT_UNINSTALLED, name=a["name"] if a else "App", cause=self._cause(e)))
                raise
            finally:
                self._uninstalling.discard(url)
                self._refresh.emit()        # whatever ended it: its uninstaller may have run (P4-32)
        from appkata_core.platform import OS
        name = a["name"] if a else "an app"
        if OS == "windows" or (a and (a.get("ch") or a.get("installKind") in ("deb", "rpm"))):
            # installers, UAC and package managers take a while: on a thread, which a quit waits for (R1.7.3)
            if not self._start_held(f"the uninstall of {name}", f"{name} (Uninstalling…)", work):
                self._uninstalling.discard(url)     # AppKata is quitting: it never started
        else:
            try:
                work()
            except Exception:       # noqa: BLE001  (as a held work's is: the slot ends, and the window goes on)
                self._ended_unexpectedly(f"the uninstall of {name}")

    @Slot(str)
    def openApp(self, url: str) -> None:
        a = self._app(url)
        name = a["name"] if a else "The app"

        def failed(code: int, tail: list[str]) -> None:       # from the watching thread: _toast, like every worker
            why = next((l for l in reversed(tail) if l), "")
            self._toast.emit("error", f"{name} didn't start (exit {code})" + (f": {why}" if why else "") + ". See the App log.")
        try:
            install.launch(self.db, url, on_failed=failed)
        except install.InstallError as e:
            self._toast.emit("error", str(e))

    @Slot(str, bool)
    def setPinned(self, url: str, on: bool) -> None:
        a = self._app(url)
        ver = a["installed"] if a else ""
        if a and a.get("ch"):              # a Flatpak is masked; a package can't be pinned (R16.5.6)
            try:
                install.set_pinned(self.db, url, on)
            except install.InstallError as e:
                self._toast.emit("error", str(e))
                return
        self.db.x("INSERT INTO app_settings(url, pinned) VALUES(?,?) ON CONFLICT(url) DO UPDATE SET pinned=excluded.pinned",
                  (url, ver if on else None))
        self._audit("you", "app", "pinned" if on else "unpinned", a["name"] if a else url, url, {"version": ver} if on else None)
        self.reload()


    # ---------------------------------------------------------------- sources
    @Slot(str)
    def previewSource(self, text: str) -> None:
        def work():
            out = {"input": text}
            try:
                repo = urls.parse(text)
                out.update(url=repo.url, host=repo.host, releasesPage=repo.releases_page)
                if repo.kind != "forge":
                    raise SourceError("ngit sources come in a later version")
                from appkata_core import forges
                kind = forges.detect(self.http, repo.host)
                f = forges.forge_for(self.http, repo, kind)
                info = f.info()
                rels = f.releases()
                rel = forges.latest(rels)
                from appkata_core.assets import choose
                from appkata_core.platform import OS, arch, linux_family
                ch = choose(rel.assets, OS, arch(), linux_family()) if rel else None
                self._preview_assets[repo.url] = {"assets": list(rel.assets) if rel else [], "forge": kind}
                listed = [t["name"] for t in self.db.all("""SELECT t.name FROM reviews r JOIN trusts t ON t.id=r.trust_id
                                                             WHERE r.url=? AND t.own=0""", (repo.url,))]
                # the preview's card (R7.2): the app's icon where a Sync has kept one (an app a Trust lists), else the
                # generated tile, which is all that is known of an icon before the Source is added (R3.2 item 6)
                c1, c2 = catalog.colors(repo.url)
                out.update(icon=(self._app(repo.url) or {}).get("icon") or "", c1=c1, c2=c2, init=catalog.initials(info.name or repo.name),
                           foreign=self._installed_outside(repo.url, [info.name, repo.name]))
                out.update(ok=True, forge=forges.LABELS.get(kind, kind), name=info.name, description=info.description,
                           releases=len(rels), version=rel.version if rel else "", date=rel.date if rel else "",
                           asset=ch.asset.name if ch and ch.asset else "", assetSize=(ch.asset.size if ch and ch.asset else 0),
                           assetReason=ch.reason if ch else "no releases", listedBy=listed,
                           exists=bool(self.db.one("SELECT 1 FROM sources WHERE url=?", (repo.url,))))
            except (ValueError, SourceError) as e:
                out.update(ok=False, error=str(e))
            except Exception as e:        # noqa: BLE001 — the dialog waits for an answer (CR1 #269)
                # as a Sync does: a forge's answer of another shape ended this thread, and the Add
                # source dialog was never told
                log.exception("previewing %s: an unexpected error", text)
                out.update(ok=False, error=f"unexpected error ({type(e).__name__}: {str(e)[:200]}); the app log has the details")
            self.sourcePreview.emit(out)
        threading.Thread(target=work, daemon=True).start()

    def _installed_outside(self, url: str, names: list[str]) -> str:
        """Where an app that is being previewed is installed outside AppKata (R4.5, R7.2), "" where it isn't:
        what the last scan found for an app the catalog already has, else this computer's installs by the
        app's names, as the scan matches them once the Source is added (three letters at least). Its IDs
        (R2.7.1, R3.2.1) are read at the first Sync, so the row's flag may find what this didn't."""
        row = self.db.one("SELECT location FROM foreign_installs WHERE url=?", (url,))
        if row:
            return row["location"] or ""
        if self.db.one("SELECT 1 FROM installs WHERE url=?", (url,)):
            return ""
        try:
            found = foreign.inventory()
        except Exception:      # noqa: BLE001 — a scan that fails takes nothing from the preview
            log.exception("looking for an install of %s made outside", url)
            return ""
        for key in (foreign._norm(n) for n in names):
            if len(key) >= 3 and key in found:
                return found[key][0]
        return ""

    @Slot(str, bool, "QVariant")
    def addSourceWith(self, text: str, and_install: bool, settings) -> None:
        """Add a Source, with the Source settings chosen in the Add source dialog (R7.2)."""
        try:
            repo = urls.parse(text)
        except ValueError as e:
            self._toast.emit("error", str(e))
            return
        given = dict(_plain(settings) or {})
        why = _filter_fault(given)
        if why:
            self._toast.emit("error", f"Not added: {why}.")
            return
        self.db.x("INSERT OR IGNORE INTO sources(url, input_url, releases_page, settings, added_at) VALUES(?,?,?,?,?)",
                  (repo.url, text, int(repo.releases_page), json.dumps(_clean_source_settings(given)), now()))
        self._audit("you", "source", "added", repo.path or repo.url, repo.url, {"from": text} if text != repo.url else None)
        def work():
            sync.sync_app(self.db, self.http, repo.url)
            foreign.scan(self.db)
            self._refresh.emit()
            if and_install:
                self._added.emit(repo.url)         # queued behind the reload: the new app is in the catalog by then
        self.reload()
        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- Source settings (R2.6)
    @Slot(str, result="QVariant")
    def sourceSettings(self, url: str):
        """A Source's settings for the Source settings dialog, with what it means on this computer."""
        from appkata_core import forges
        from appkata_core.platform import OS, arch
        src = self.db.one("SELECT settings, forge FROM sources WHERE url=?", (url,))
        st = json.loads(src["settings"] or "{}") if src else {}
        meta = self.db.one("SELECT forge FROM apps WHERE url=?", (url,)) or {}
        detected = (src or {}).get("forge") or meta.get("forge") or (self._preview_assets.get(url) or {}).get("forge") or ""
        key = f"{OS}-{arch()}"
        rec, rec_by = catalog.recommended_for(self.db, url, OS)       # a Trust's recommendation (R10.3.1)
        pre_default = bool(self._prefs.get("prereleases"))
        return {"url": url, "exists": bool(src), "forge": st.get("forge", ""), "detected": forges.LABELS.get(detected, detected),
                "trackOnly": bool(st.get("track_only", False)), "prereleases": st.get("prereleases"),
                "prereleasesDefault": bool(pre_default),
                "assetFilter": (st.get("asset_filters") or {}).get(key, st.get("asset_filter", "")),
                "recommended": {k: rec[k] for k in ("forge", "assetFilter") if k in rec},
                "recommendedBy": {k: rec_by[k] for k in ("forge", "assetFilter") if k in rec_by},
                "platform": {"linux": "Linux", "windows": "Windows", "macos": "macOS"}[OS] + " " + arch(),
                "forges": [["", "Detect automatically"]] + [[k, v] for k, v in forges.LABELS.items()],
                **self._channel_settings(url, st)}

    def _channel_settings(self, url: str, st: dict) -> dict:
        """Source settings' Flatpak and Package fields (R2.6.7, R16.1.3): yours, and what
        applies without yours, with where it comes from and its check."""
        if not self.ch.enabled:
            return {"channels": False}
        from appkata_core import channels as chmod
        found = {}
        try:
            found = self.ch.links(url, ignore_mine=True)
        except Exception:      # noqa: BLE001
            log.exception("channel links for %s", url)
        def hint(kind):
            l = found.get(kind)
            if not l:
                return {"found": "", "from": "", "check": "", "detail": ""}
            c = chmod.get_check(self.db, url, kind, l.value, l.remote)
            return {"found": (l.remote + " " + l.value) if kind == "flatpak" and l.remote != "flathub" else l.value,
                    # (where it comes from, R2.6.7: the install's own record has no Trust's name, and the placeholder
                    # dropped "from <Trust>" for nothing as soon as the app was installed: #1107's review, P4-19)
                    "from": l.via if l.source == "trust" else "AppStream" if l.source == "appstream" else
                            "the installed copy" if l.source == "installed" else "",
                    "check": c.get("state", ""), "detail": c.get("detail", "")}
        return {"channels": True, "flatpak": st.get("flatpak", ""), "package": st.get("package", ""),
                "flatpakHint": hint("flatpak"), "packageHint": hint("package"), "distro": self.ch.distro}

    def _source_assets(self, url: str) -> list:
        from appkata_core.forges import Asset
        row = self.db.one("SELECT releases FROM apps WHERE url=?", (url,))
        for r in json.loads(row["releases"] or "[]") if row and row["releases"] else []:
            if r.get("assets") and not r.get("prerelease"):
                return [Asset(**x) for x in r["assets"]]
        return list((self._preview_assets.get(url) or {}).get("assets") or [])

    @Slot(str, str, result="QVariant")
    def previewAssetFilter(self, url: str, rx: str):
        """Which file the download filter picks from the latest release (R2.6.4), or that it isn't
        valid RE2 syntax, as what runs it takes it: said first, since Save follows it (R2.6.7) and a
        Source with no release files yet has nothing else to say of a filter (CR1 #479). One RE2
        had no memory to read is said as that, and is `bad` only when it isn't the filter the
        Source already has: Save keeps that one beside the other settings (:func:`_filter_fault`)."""
        from appkata_core.assets import NO_MEMORY, choose, filter_fault
        from appkata_core.platform import OS, arch, linux_family
        why = filter_fault(rx or "")
        if why == NO_MEMORY:
            return {"file": "", "note": f"Not read: {why}", "bad": rx != self._kept_filter(url)}
        if why:
            return {"file": "", "note": f"Not valid RE2 syntax: {why}", "bad": True}
        assets = self._source_assets(url)
        if not assets:
            return {"file": "", "note": "No release files to try it on yet."}
        rec, rec_by = catalog.recommended_for(self.db, url, OS)
        if not rx:
            # empty: a Trust's recommended filter applies (R10.3.1), then the pattern of the project's
            # manifest (R2.7), then AppKata's own choice, as the catalog and the install choose (R4.2)
            from appkata_core import manifest
            eff = {"assetFilter": rec.get("assetFilter", ""), "by": {"assetFilter": rec_by.get("assetFilter", "")},
                   "manifestFilter": manifest.asset_pattern(catalog.manifest_for(self.db, url), OS, arch())}
            ch = catalog.choose_with(eff, assets, OS, arch(), linux_family())
            return {"file": ch.asset.name if ch.asset else "", "note": "" if ch.asset else ch.reason, "kind": ch.kind,
                    **({"recommended": rec["assetFilter"], "by": rec_by.get("assetFilter", "")} if rec.get("assetFilter") else {})}
        ch = choose(assets, OS, arch(), linux_family(), rx or "")
        return {"file": ch.asset.name if ch.asset else "", "note": "" if ch.asset else ch.reason, "kind": ch.kind}

    def _kept_filter(self, url: str) -> str:
        """The download filter a Source has for this platform, as it is stored; "" with none."""
        from appkata_core.platform import OS, arch
        src = self.db.one("SELECT settings FROM sources WHERE url=?", (url,))
        st = json.loads(src["settings"] or "{}") if src else {}
        return catalog.asset_filter(st if isinstance(st, dict) else {}, OS, arch()) or ""

    @Slot(str, "QVariant")
    def setSourceSettings(self, url: str, settings) -> None:
        src = self.db.one("SELECT settings FROM sources WHERE url=?", (url,))
        if not src:
            return
        given = dict(_plain(settings))
        why = _filter_fault(given, self._kept_filter(url))
        if why:
            self._toast.emit("error", f"Not saved: {why}.")
            return
        cur = json.loads(src["settings"] or "{}")
        new = _clean_source_settings({**cur, **given})
        self.db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps(new), url))
        a = self._app(url)
        changed = {k: new.get(k) for k in set(cur) | set(new) if cur.get(k) != new.get(k)}
        self._audit("you", "source", "changed the settings of", a["name"] if a else url, url, changed or None)
        self.reload()
        def work():
            sync.sync_app(self.db, self.http, url)
            self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    @Slot(str, bool)
    def removeSource(self, url: str, and_uninstall: bool) -> None:
        if url == APPKATA_REPO:
            self._toast.emit("error", "Source not removed: built in")
            return
        left = []
        if and_uninstall:
            if self._taken(url):    # no second uninstall beside one that runs, and none under an install (CR1, #862)
                return
            try:
                left = install.uninstall(self.db, url)
            except (install.InstallError, PackageRefused) as e:     # a refused plan is said here as it was: no dialog on this road
                self._toast.emit("error", str(e))
                return
        a = self._app(url)
        if left:                                    # what the uninstall didn't remove is said here too (R4.7)
            self._toast.emit("info", f"{a['name'] if a else 'The app'} uninstalled.{self._left_note(left)}")
        self.db.x("DELETE FROM sources WHERE url=?", (url,))
        self._audit("you", "source", "removed", a["name"] if a else url, url, {"uninstalled": True} if and_uninstall else None)
        if and_uninstall:
            self._audit("you", "app", "uninstalled", a["name"] if a else url, url)
        self.reload()

    @Slot(str)
    def updateSourceUrl(self, url: str) -> None:
        """A Source row's Update URL (R2.10): the Source of a project that moved takes the address its forge
        gave (the `Renamed` error's), with its settings, its pins and its install, and is synced there. The
        address is the one the last Sync stored, never one the window hands in."""
        from appkata_core import wording
        src = self.db.one("SELECT settings FROM sources WHERE url=?", (url,))
        new = self._moved_to(self.db.one("SELECT error_code, error_extra FROM apps WHERE url=?", (url,)) or {}, url)
        if not src or not new or new == url:
            return
        if url == APPKATA_REPO or json.loads(src["settings"] or "{}").get("builtin"):
            self._toast.emit("error", wording.say(sync.URL_BUILT_IN, url=new))
            return
        if self._taken(url) or self._taken(new):
            return
        a = self._app(url)
        try:
            sync.move_source(self.db, url, new)
        except sync.SourceNotMoved as e:
            self._toast.emit("error", wording.say(str(e), url=new))
            return
        # ...and the user's own review of it goes with it, by a failure path of its own: the Source has moved
        with_review = self._move_own_review(url, new)
        self._audit("you", "source", "updated the URL of", a["name"] if a else url, new,
                    {"from": url, "to": new, **({"review": "moved"} if with_review else {})})
        self.reload()
        def work():
            sync.sync_app(self.db, self.http, new)
            foreign.scan(self.db)
            self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    def _move_own_review(self, old: str, new: str) -> bool:
        """Move the user's own review of the app at `old` to its Source's new address (R2.10.1): its line in
        the review file, written as a review's save writes the file, and from that its row. Whether a review
        was moved. One that can't be saved stays where it is and is said: the Source's move is done, and is
        not taken back for it.

        The review stayed at the old address: the moved app lost the name, Trust, Rating and recommended
        settings the user had given it, and the old address came back in the catalog as an app the user's
        own reviews list (PR #1096's review, question 3; the walk thru of Dec 31, item 59)."""
        from appkata_core import wording
        path = self._prefs.get("reviewPath") or ""
        try:
            moved = sync.move_own_review(path, old, new)
        except trustfile.ReviewAtBoth as e:
            # the file has the user's review of the app at the new address too: neither is written over, and the
            # one at the old address would else stay behind with nothing said (the walk thru of Dec 31, item 19)
            log.warning("the review of %s wasn't moved to %s in %s: the file has a review at both", old, new, path)
            self._toast.emit("error", wording.say(sync.REVIEW_AT_BOTH, url=e.at_new or new, old=e.at_old or old, path=path))
            return False
        except (OSError, ValueError) as e:
            log.warning("the review of %s wasn't moved to %s in %s: %s", old, new, path, e)
            self._toast.emit("error", wording.say(sync.REVIEW_NOT_MOVED, path=path, cause=getattr(e, "strerror", None) or str(e)))
            return False
        if moved:
            sync.sync_own(self.db, sync.own_trust(self.db, path))
            # Committed where a save would commit it: with Auto-commit on and the file in a git repository, which
            # is what the review dialog offers Auto-commit for (R8.3, R8.4.6). The preference alone was read, so
            # with a review file in no repository every Update URL ended in "The file isn't in a git repository,
            # so it wasn't committed.", which a save of the same file never says (pass 3 of #1096's review, P3-3).
            if self._prefs.get("autoCommit") and self._review_file_in_a_repository(path):
                self._commit_moved_review(path, moved.apps, new, bool(self._prefs.get("autoPush")))
        return bool(moved)

    def _review_file_in_a_repository(self, path: str) -> bool:
        """Whether the review file is in a git repository, by the rule the review dialog's state has
        (review.repo_state): where git can't say (not installed, out of time), it is in none, as the dialog has it."""
        from appkata_core import gitsig
        try:
            return review.repo_state(path).in_repo
        except gitsig.GitError as e:
            log.warning("the review file's repository wasn't read: %s", e)
            return False

    def _commit_moved_review(self, path: str, apps: list, url: str, push: bool) -> None:
        """Commit, and push, the review file after Update URL moved a review in it, as a review's save does with
        the user's Auto-commit and Auto-push settings (R2.10.1, R8.5): by the save's own step, on a thread of its
        own that a quit waits for, as a save's is (its git may ask the user, and is never run on the window's
        thread). A commit it made is recorded in the Audit, and every other end is said, by a code of its own
        that names the review (`_moved_review_says`).

        Two ends said nothing: a commit refused because AppKata is closing with its window open (a restart
        waiting, its own setup running), where a save refused the same way says "Review not saved: ...", and an
        error outside the commit step's own handling; the user with Auto-commit on found the file changed and
        uncommitted (pass 3 of #1096's review, P3-5). The others were the review dialog's words as a bare
        message, with neither of the dialog's offers for a commit that isn't signed (P3-7).

        The Audit's entry is of the commit, and only of one that was made (R13.3, R13.4): the review's move is
        the Source's entry already ("review": "moved"). It was written whatever the step ended with, a failure
        and nothing to commit too, as "You moved <App>", which said neither that it was the review nor that it
        was committed (pass 3 of #1096's review, P3-6)."""
        from appkata_core import wording
        name = ", ".join(apps)

        def work():
            try:
                res = sync.commit_moved_review(path, apps, push)
            except Exception as e:       # noqa: BLE001
                log.exception("the moved review of %s wasn't committed", name)
                self._toast.emit("error", wording.say(sync.REVIEW_MOVED_NOT_COMMITTED, path=path,
                                                      cause=" ".join(str(e).split()) or type(e).__name__))
                return
            if res.committed:
                self._audit("you", "review", "committed the moved review of", name, url,
                            {"commit": res.committed[:7], "signed": res.signed, "pushed": res.pushed})
            said = self._moved_review_says(res, path, push, url)
            if said:
                log.warning("the moved review of %s: %s", name, res.error or said)
                self._toast.emit("error", said)
        if not self._start_held(f"the saving of the moved review of {name}", f"{name} (Saving its review…)", work):
            log.info("the moved review of %s is written and not committed: %s", name, self._closing_says())
            self._toast.emit("error", wording.say(sync.REVIEW_MOVED_NOT_COMMITTED, cause=self._refused_why()[0], path=path))

    # the commit of the user's reviews that a moved review's commit step made and didn't sign, for the review
    # dialog to open on (reviewData): its whole id, "" when there is none
    _unsigned_review = ""
    _unsigned_review_of = ""        # ...and the address of the app whose review moved, which is the one it is shown for

    def _moved_review_says(self, res: review.SaveResult, path: str, push: bool = True, url: str = "") -> str:
        """What the moved review's commit step is said to have ended with, "" where it did what was asked: the
        words are the move's own, naming the review, what didn't happen, why, and what to do (R2.10.1).

        A commit that isn't signed is never pushed (R8.5, item 3), and a save then offers Amend with signing and
        How to set up signing in the review dialog. The move has no dialog open, so its message sends the user
        to the app's review, which opens on that commit with both offers for as long as it is the last one of
        the reviews' repository (reviewData)."""
        from appkata_core import wording
        if res.why == "unsigned":
            self._unsigned_review, self._unsigned_review_of = res.committed, url
            return wording.say(sync.REVIEW_MOVED_UNSIGNED, commit=res.committed[:7])
        if res.why == "signature":          # committed, and whether it is signed wasn't read: not pushed for that (P4-11)
            return wording.say(sync.REVIEW_MOVED_SIGNATURE_NOT_READ, commit=res.committed[:7], cause=res.cause, path=path) if push else ""
        if res.why == "push":
            return wording.say(sync.REVIEW_MOVED_NOT_PUSHED, cause=res.cause, path=path)
        if res.why == "in-progress":        # a merge or the like in the file's repository: nothing is committed into it (P5-18)
            return wording.say(sync.REVIEW_MOVED_IN_PROGRESS, cause=res.cause, path=path)
        if res.error:
            return wording.say(sync.REVIEW_MOVED_NOT_COMMITTED, cause=res.cause or res.error, path=path)
        return ""

    def _unsigned_result(self, st: review.RepoState, url: str = "") -> dict | None:
        """The answer of a commit step that left the reviews' last commit unsigned, as the review dialog shows
        one (its error, How to set up signing, and Save as Amend with signing): the moved review's, while that
        commit is still the repository's last. None otherwise, and then it is forgotten.

        It is the moved app's own, for one opening of its review, as a save's answer is its dialog's for as long
        as that is open: it is handed to the dialog that opens for the app at `url`, and forgotten with that.
        It was handed to every app's dialog for as long as the commit was the last one: a user who opened
        another app's review to write it found "committed locally", which was false of that app, and Amend with
        signing in place of Save (pass 4 of #1096's review, P4-10)."""
        from appkata_core import gitsig
        sha = self._unsigned_review
        if not sha or not st.in_repo or url != self._unsigned_review_of:
            return None
        self._unsigned_review = self._unsigned_review_of = ""       # this opening's, and no later one's
        try:
            head = gitsig.git(st.top, "rev-parse", "HEAD", check=False).strip()
        except gitsig.GitError:
            return None
        if head != sha:
            return None
        return {"saved": True, "committed": sha[:7], "signed": False, "pushed": False,
                "error": f"Commit {sha[:7]} isn't signed, so it wasn't pushed."}

    @Slot(str, result="QVariant")
    def trustsListing(self, url: str):
        rows = self.db.all("""SELECT t.id, t.name, t.own, t.score, r.trust, r.rating FROM reviews r JOIN trusts t ON t.id=r.trust_id
                              WHERE r.url=? AND t.own=0 AND t.enabled=1""", (url,))
        return [{"id": t["id"], "name": t["name"], "trust": t["trust"], "rating": t["rating"], "score": catalog.trust_score(t),
                 "avatars": [authority_view(x) for x in catalog.authorities(self.db, t["id"], False) if x["enabled"]][:1]}
                for t in sorted(rows, key=catalog.trust_order)]          # Score, then name (R7.6.7)

    # ---------------------------------------------------------------- trusts
    # A preview that can be added holds its Check's clone in the temp place (sync.Preview.temp_dir), and whoever
    # holds a preview drops it (sync.drop_preview). Here that is `_previews`, so every way out of it is one of
    # four: added (addTrustScored, where `add_trust` moves the clone to the Trust's folder), replaced by another
    # Check of the same address (_keep_preview), the dialog closed (addTrustClosed), AppKata quit
    # (finish_installs). A preview only ever left it when it was added, so a Check the user closed, and each one
    # a second Check replaced, kept its clone for good (#1057's review, P2-1).

    def _keep_preview(self, opening: int, address: str, p: sync.Preview) -> bool:
        """Keep the preview of a Check for the Add trust that asked for it, in place of the one that dialog had
        for the address, which is dropped. Not for a dialog that has closed since (`opening`), or an AppKata
        that has quit: False, and the preview is dropped, since nothing would add it."""
        with self._previews_lock:
            kept = opening == self._previews_opening
            old = self._previews.pop(address, None) if kept else p
            if kept:
                self._previews[address] = p
        sync.drop_preview(old)
        return kept

    def _drop_previews(self) -> None:
        """Drop every preview held, and those of the Checks still running when they end (_keep_preview)."""
        with self._previews_lock:
            self._previews_opening += 1
            held = list(self._previews.values())
            self._previews.clear()
        for p in held:
            sync.drop_preview(p)

    @Slot()
    def addTrustOpened(self) -> None:
        """Add trust has opened: it starts with no preview, whatever an earlier one Checked (CR1 #493)."""
        self._drop_previews()

    @Slot()
    def addTrustClosed(self) -> None:
        """Add trust has closed (AddTrustDialog.qml, however it closed): what it Checked and didn't add is dropped."""
        self._drop_previews()

    @Slot(str)
    def previewTrust(self, text: str) -> None:
        opening = self._previews_opening
        def work():
            p = sync.preview_trust(self.http, text.strip())
            if not self._keep_preview(opening, text.strip(), p):
                return                  # its dialog is closed: nothing shows it, and nothing could add it
            self.trustPreview.emit({"url": text.strip(), "error": p.error, "name": p.name, "path": p.path,
                                    "commit": p.commit[:7], "apps": p.apps,
                                    "warnings": trustfile.shown_warnings(p.warnings, 3),       # the first three, and "(+N more)"
                                    "signers": [{**s, "shortFp": short_fp(s["fingerprint"]),
                                                 **catalog.avatar_for(s["name"] or s["email"], s["fingerprint"])} for s in p.signers]})
        threading.Thread(target=work, daemon=True).start()

    @Slot(str, int)
    def addTrustScored(self, text: str, score: int) -> None:
        """Add the Trust the dialog previewed, by the address its preview was Checked under (`url` of what
        previewTrust told the dialog). An address with no preview is said, never passed over in silence: the
        dialog closed as if a Trust had been added (CR1 #493)."""
        from appkata_core import wording
        with self._previews_lock:
            p = self._previews.pop(text.strip(), None)
        if not p:
            self._toast.emit("error", wording.say(sync.TRUST_NOT_CHECKED))
            return
        if p.error:
            return
        if self.db.one("SELECT 1 FROM trusts WHERE url=?", (p.url,)):
            sync.drop_preview(p)
            self._toast.emit("error", wording.say(sync.TRUST_ALREADY_ADDED))
            return
        tid = sync.add_trust(self.db, p)
        self.db.x("UPDATE trusts SET score=? WHERE id=?", (max(1, min(5, int(score))), tid))
        self._audit("you", "trust", "added", p.name, p.url, {"file": p.path, "commit": p.commit[:7], "apps": p.apps, "score": score})
        for s in p.signers:
            self._audit("you", "authority", "added", s["name"] or s["email"], p.url,
                        {"trust": p.name, "key": s["fingerprint"], "type": s["kind"]})
        self.reload()
        def work():
            for u in [r["url"] for r in self.db.all("SELECT url FROM reviews WHERE trust_id=(SELECT MAX(id) FROM trusts)")]:
                if not self.db.one("SELECT 1 FROM apps WHERE url=? AND error IS NULL", (u,)):
                    sync.sync_app(self.db, self.http, u)
            foreign.scan(self.db)
            self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    @Slot(int, result="QVariant")
    def trustRemoval(self, tid: int):
        """What removing a Trust affects (R7.5): installed apps it is the only origin of."""
        t = self.db.one("SELECT name, url FROM trusts WHERE id=?", (tid,)) or {}
        alone = [{"url": a["url"], "name": a["name"], "installed": a["installed"]} for a in self._apps
                 if a["installed"] and not a["src"] and not a.get("self")
                 and [r["trust_id"] for r in self.db.all("SELECT trust_id FROM reviews WHERE url=?", (a["url"],))] == [tid]]
        apps = self.db.one("SELECT COUNT(*) n FROM reviews WHERE trust_id=?", (tid,))["n"]
        return {"id": tid, "name": t.get("name", ""), "url": t.get("url", ""), "apps": apps, "alone": alone}

    @Slot(int, bool)
    def removeTrust(self, tid: int, keep_as_sources: bool = False) -> None:
        """Remove a Trust. With keep_as_sources, its installed apps that have no other origin become
        Sources first, so they keep getting updates (R7.5). Its clone in the data folder goes with it
        (sync.remove_clone), and what of it can't be removed is said, as an uninstall says it."""
        info = self.trustRemoval(tid)
        cloned = bool(self.db.one("SELECT 1 FROM trusts WHERE id=? AND own=0", (tid,)))    # the user's own file has none
        if keep_as_sources:
            for a in info["alone"]:
                self.db.x("INSERT OR IGNORE INTO sources(url, input_url, added_at) VALUES(?,?,?)", (a["url"], a["url"], now()))
                self._audit("you", "source", "added", a["name"], a["url"], {"kept from": info["name"]})
        with self.db.tx() as db:         # the Trust and every app's pick of it, together (catalog.forget_picks)
            catalog.forget_picks(db.c, tid)
            db.c.execute("DELETE FROM trusts WHERE id=?", (tid,))
        left = sync.remove_clone(info["url"]) if cloned else ""
        if info["name"]:
            self._audit("you", "trust", "removed", info["name"], info["url"],
                        {"kept as sources": [a["name"] for a in info["alone"]]} if keep_as_sources and info["alone"] else None)
        if left:
            log.warning("trust %s: removed, and its clone couldn't be removed whole: %s", info["url"], left)
            self._toast.emit("info", f"{info['name'] or 'Trust'} removed.{self._left_note([left])}")
        self.reload()

    @Slot(int, str, bool)
    def setAuthorityEnabled(self, tid: int, fp: str, on: bool) -> None:
        self.db.x("UPDATE authorities SET enabled=? WHERE trust_id=? AND fingerprint=?", (int(on), tid, fp))
        self._audit_authority(tid, fp, "enabled" if on else "disabled")
        self.reload()

    @Slot(int, str)
    def removeAuthority(self, tid: int, fp: str) -> None:
        self._audit_authority(tid, fp, "removed")
        self.db.x("DELETE FROM authorities WHERE trust_id=? AND fingerprint=?", (tid, fp))
        self.reload()

    @Slot(int, str)
    def trustSigner(self, tid: int, fp: str) -> None:
        sync.trust_signer(self.db, tid, fp)
        self._audit_authority(tid, fp, "approved the new signer")
        def work():
            sync.sync_trust(self.db, self.http, tid)
            self._refresh.emit()
        threading.Thread(target=work, daemon=True).start()

    @Slot(int, str)
    def ignoreSigner(self, tid: int, fp: str) -> None:
        self.db.x("UPDATE authorities SET pending_commits=0 WHERE trust_id=? AND fingerprint=?", (tid, fp))
        self._audit_authority(tid, fp, "ignored the new signer")
        self.reload()

    def _audit_authority(self, tid: int, fp: str, action: str) -> None:
        a = self.db.one("SELECT a.name, a.email, a.kind, t.name tname, t.url FROM authorities a JOIN trusts t ON t.id=a.trust_id "
                        "WHERE a.trust_id=? AND a.fingerprint=?", (tid, fp))
        if a:
            self._audit("you", "authority", action, a["name"] or a["email"] or fp, a["url"], {"trust": a["tname"], "key": fp})

    # ---------------------------------------------------------------- reviews
    @Slot(str, result="QVariant")
    def reviewData(self, url: str):
        a = self._app(url) or {}
        path = self._prefs.get("reviewPath") or ""
        from appkata_core import gitsig
        none = {"exists": False, "tags": [], "trust": None, "rating": None, "section": ""}
        try:
            cur = review.current(path, a.get("name", ""), url) if path else none
        except review.Unreadable as e:
            # the dialog opens on no review of the app, and a save says why it can't be one: this raised, and the
            # dialog never opened (pass 3 of #1096's review, P3-13)
            log.warning("the review file %s can't be read: %s", path, e.strerror)
            cur = none
        try:
            st = review.repo_state(path) if path else review.RepoState()
        except gitsig.GitError as e:                # git isn't installed, or a run of it was out of time
            log.warning("the review file's repository wasn't read: %s", e)
            st = review.RepoState()
        known = list(dict.fromkeys(trustfile.PREDEFINED_TAGS + sorted({t for x in self._apps for t in x["tags"]})))
        opts = {}
        inst = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        if inst:
            opts = json.loads(inst["record"] or "{}").get("options") or {}
        if not opts and a.get("installChoice"):
            opts = {k: a["installChoice"][k] for k in ("appMenu", "commandLink", "stableName") if k in a["installChoice"]}
        if "autoUpdate" in (a.get("installChoice") or {}):         # only when you chose it (R4.10.3)
            opts = {**opts, "autoUpdate": bool(a["installChoice"]["autoUpdate"])}
        from appkata_core.platform import OS, arch
        src = self.db.one("SELECT settings FROM sources WHERE url=?", (url,))
        ss = json.loads(src["settings"] or "{}") if src else {}
        # your Source settings for this app (R2.6) are written too, the ones you set
        if ss.get("forge"):        # Track only and pre-releases are personal, so they aren't written (R10.3.1)
            opts["forge"] = ss["forge"]
        if (ss.get("asset_filters") or {}).get(f"{OS}-{arch()}"):
            opts["assetFilter"] = ss["asset_filters"][f"{OS}-{arch()}"]
        # what this computer recorded of the app's installer travels too, as the Source settings that describe
        # the app do: a reader's first install then starts on the choice that works, with the other one's
        # warning (R10.3.1, R15.7.2). Only a fact recorded here: a line the file has of the other stays as it is
        if OS == "windows":
            here = self._install_for_here(url)
            opts.update({key: here[choice] for choice, key in trustfile.INSTALL_FOR.items() if choice in here})
        rv = self._review_versions(url, a, cur)
        sbx = self._review_sandbox_lines(url)
        return {**cur, **rv, "installSettings": opts, "settingsHeading": trustfile.settings_heading(a.get("name", "")),
                "sandboxSettings": sbx["settings"] if sbx else None, "sandboxLine": sbx["summary"] if sbx else "",
                "sandboxRefused": [list(x) for x in sbx["refused"]] if sbx else [],
                "settingsLabels": trustfile.SETTINGS_LABELS, "app": a.get("name", ""), "url": url, "path": path, "inRepo": st.in_repo, "remote": st.remote,
                "branch": st.branch, "signs": st.signs, "signFormat": st.format, "signKey": st.key, "knownTags": known,
                "tagMeanings": trustfile.TAG_MEANINGS, "autoCommit": bool(self._prefs.get("autoCommit")),
                "autoPush": bool(self._prefs.get("autoPush")), "defaultDir": os.path.expanduser("~"),
                "result": self._unsigned_result(st, url)}

    def _review_sandbox_lines(self, url: str) -> dict | None:
        """The user's own sandbox for `url` as their review's lines (R10.3.1, R8.4.7; review 2, F9): only a
        choice of their own, not one from the reviews or the default, as "Auto update" is written only
        when chosen (R4.10.3). {"settings": every Sandbox option, None for a line to drop, so the
        sandbox is written whole; "summary": what a reader gets, read back from those lines;
        "refused": [(what, why)] a review can't carry}. None when there is nothing of the user's."""
        r = self._resolved_sandbox(url)
        if not r or r["source"] != "user":
            return None
        opts, refused = sandbox.as_review(r["template"], r["grants"])
        back = sandbox.grants_from_config(sandbox.config_from_review(opts))
        return {"settings": {k: opts.get(k) for k in trustfile.SANDBOX_KEYS},
                "summary": sandbox.describe(opts["sandbox"], back), "refused": refused}

    def _installed_channel(self, url: str, a: dict, rec: dict) -> str:
        """A review's Channel line for the installed copy (R10.3.4): where it was installed from.
        "Flathub org.zettlr.Zettlr (verified)" for a Flatpak, by its remote, with Flathub's verified
        flag as the link check keeps it; "Ubuntu package 3.5.1-1" for a package, by the repository
        that checked it, where one did; "GitHub release" for a release's file. Every review said
        "<forge> release", so one of a Flatpak or a package named a release it wasn't installed
        from, with the channel's name as its File and no Commit (CR1.8-38)."""
        from appkata_core import channels
        if rec.get("channel") == "flatpak":
            remote = rec.get("remote") or "flathub"
            verified = channels.get_check(self.db, url, "flatpak", rec.get("flatpak", ""), remote).get("verified")
            return f"{'Flathub' if remote == 'flathub' else remote} {rec.get('flatpak', '')}".strip() + (" (verified)" if verified else "")
        if rec.get("channel") == "package":
            return f"{rec.get('signer') or 'Package'}{' package' if rec.get('signer') else ''} {rec.get('pkgVersion', '')}".strip()
        forge = {"github": "GitHub", "gitlab": "GitLab", "forgejo": "Forgejo", "gitea": "Gitea"}.get(a.get("forge", ""), "")
        return f"{forge} release".strip()

    def _review_versions(self, url: str, a: dict, cur: dict) -> dict:
        """The review dialog's Version select (R8.4.1.1) and Details (R8.4.5.1): each choice
        with the review it loads, or the values a new review of it starts from."""
        from appkata_core.platform import OS, arch
        meta = self.db.one("SELECT releases FROM apps WHERE url=?", (url,)) or {}
        releases = json.loads(meta.get("releases") or "[]")
        dates = catalog.release_dates(releases)
        full = cur.get("full") or {}
        table = {"trust": cur.get("trust"), "rating": cur.get("rating"), "tags": cur.get("tags") or []} if cur.get("exists") else None
        chain = trustfile.reviews_over_versions(full, table, OS, dates) if cur.get("exists") else []
        mine = {x["version"]: x for x in chain[1:]}
        inst = a.get("installed") if a.get("state") not in ("foreign", "") and not a.get("self") else ""
        include_pre = bool(self.db.get("prereleases", False))
        vs = [r["version"] for r in releases if include_pre or not r.get("prerelease") or r["version"] == inst]
        vs += [v for v in mine if v not in vs]
        def date_of(x):
            return next((d[1] for d in x["details"] if d[0].lower() == "date"), "")
        choices, load = [], {}
        for v in [""] + vs:
            x = mine.get(v) if v else (chain[0] if chain else None)
            note = " · ".join(n for n, on in (("Installed", v and v == inst), ("Reviewed", bool(v and x))) if on)
            choices.append({"key": v, "text": v or "Any version", "note": note})
            if x is not None and (v or cur.get("exists")):
                load[v] = {"exists": True, "trust": x["trust"], "rating": x["rating"], "tags": x["tags"],
                           "text": x["text"] if v else cur.get("section", ""), "date": date_of(x)}
            else:
                base = trustfile.review_for({}, None, v, OS, dates, chain=chain) if chain else None
                load[v] = {"exists": False, "trust": base["trust"] if base else None, "rating": base["rating"] if base else None,
                           "tags": base["tags"] if base else [], "text": "",
                           "from": base["version"] if base else "", "fromDate": date_of(base) if base else ""}
        if inst:
            default = inst
        elif mine and vs:
            default = vs[0]
        else:
            default = ""
        details = []
        irow = self.db.one("SELECT * FROM installs WHERE url=?", (url,)) if inst else None
        if irow:
            rec = json.loads(irow["record"] or "{}")
            details = [["Date", now()[:10]], ["Platform", f"{OS} {arch()}"], ["Channel", self._installed_channel(url, a, rec)]]
            if rec.get("channel") == "flatpak":
                if rec.get("commit"):
                    details.append(["Commit", rec["commit"]])
            elif rec.get("channel") != "package":           # a release's file: a channel's copy is no file of the release
                if irow["asset"]:
                    details.append(["File", irow["asset"]])
                sha = install.installed_sha256(rec, irow["version"])     # the file that was installed (CR1, #467)
                if sha:
                    details.append(["SHA-256", sha])
        pref = self._prefs.get("includeDetails")
        return {"versionChoices": choices, "versionReviews": load, "defaultVersion": default, "installedVersion": inst,
                "details": details, "includeDetails": bool(irow) if pref is None else bool(pref)}

    @Slot(str, "QVariant", "QVariant", "QVariant", str, bool, bool, str, bool)
    @Slot(str, "QVariant", "QVariant", "QVariant", str, bool, bool, str, bool, bool)
    def saveReview(self, url, tags, trust, rating, section, commit, push, version="", include_details=False,
                   include_sandbox=True) -> None:
        tags, trust, rating = _plain(tags), _plain(trust), _plain(rating)
        a = self._app(url) or {}
        path = self._prefs.get("reviewPath")
        def norm(v):
            return None if v is None or v == "" or (isinstance(v, (int, float)) and v < 0) else int(v)
        def work():
            from appkata_core import wording
            try:
                from appkata_core.platform import OS
                rd = self.reviewData(url)
                meta = self.db.one("SELECT releases FROM apps WHERE url=?", (url,)) or {}
                dates = catalog.release_dates(json.loads(meta.get("releases") or "[]"))
                # this computer's options become the lines without a platform; other platforms' lines stay (R10.3.1);
                # a version review writes only what differs from the review before it (R8.4.7)
                # and the user's own sandbox, whole, unless "Include my sandbox" is off (review 2, F9)
                new = {**(rd.get("installSettings") or {}), **((rd.get("sandboxSettings") or {}) if include_sandbox else {})}
                opts = trustfile.options_to_write(rd.get("full") or {}, version or "", new, OS, dates) or None
                details = None
                if version and version == rd.get("installedVersion"):
                    details = rd.get("details") if include_details else None
                res = review.save(path, a.get("name", url), url, list(tags or []), norm(trust), norm(rating), section or "",
                                  commit, push, opts, version or "", details, dates)
                out = {"saved": res.saved, "committed": res.committed[:7], "signed": res.signed, "pushed": res.pushed, "error": res.error}
                self._audit("you", "review", "reviewed", a.get("name", url), url,
                            {"version": version or None, "trust": norm(trust), "rating": norm(rating), "tags": list(tags or []),
                             "commit": res.committed[:7] or None, "signed": res.signed if res.committed else None, "pushed": res.pushed})
            except review.Unreadable as e:          # the file is as it was: nothing is written over one that can't be read
                out = {"saved": False, "error": wording.say(review.NOT_SAVED_UNREADABLE, path=path, cause=e.strerror)}
            except trustfile.ReviewText as e:       # ...nor a text the file would read as another section or part (P5-30)
                out = {"saved": False, "error": wording.say(review.NOT_SAVED_OWN_HEADING if e.own else review.NOT_SAVED_HEADING, line=e.line)}
            except OSError as e:
                out = {"saved": False, "error": f"Couldn't write {path}: {e}"}
            except Exception as e:       # noqa: BLE001
                # Whatever else goes wrong is the answer's error, as Amend with signing's is: the thread has nobody
                # else to pass one on to, and the dialog waits on "Saving…" for an answer (P3-13).
                log.exception("the saving of the review of %s couldn't be finished", a.get("name", url))
                out = {"saved": False, "error": wording.say(review.NOT_SAVED, cause=" ".join(str(e).split()) or type(e).__name__)}
            try:
                sync.sync_own(self.db, sync.own_trust(self.db, path))
            except Exception:            # noqa: BLE001
                log.exception("the reviews of %s weren't read again after the save", path)
            self.reviewSaved.emit(out)
            self._refresh.emit()
        # its file, its commit and its push are finished before a quit (R1.7.3; CR1, #863)
        name = a.get("name") or "an app"
        if not self._start_held(f"the saving of the review of {name}", f"{name} (Saving its review…)", work):
            self.reviewSaved.emit({"saved": False, "error": self._refused_says("Review not saved", "save")})

    _AMEND = ("the signing of the review's commit", "Your review (Signing its commit…)")       # as _start_held names it

    @Slot()
    def amendSigned(self) -> None:
        """Sign the last commit of the user's reviews again ("Amend with signing", R8.5), as a review's save makes
        its commit: on a thread of its own, held for a quit (R1.7.3), its answer the dialog's `reviewSaved`.

        Its git ran here, on the window's thread. It is one the user waits for (R1.3), which may ask for a
        passphrase and has ten minutes to end since P1-8: a question left unanswered, or its window behind
        AppKata's, held the whole window for that long, where the save beside it never held it (#1057's review,
        P2-5). Whatever goes wrong is the answer's error: the thread has nobody else to pass one on to, and the
        dialog waits for an answer."""
        path = self._prefs.get("reviewPath")
        out = {"saved": True, "committed": "", "signed": False, "pushed": False, "error": "", "amended": True}

        def work():
            try:
                res = review.amend_signed(path)
                if res.committed:
                    self._audit("you", "review", "re-signed the last commit", os.path.basename(path or ""), "",
                                {"commit": res.committed[:7], "signed": res.signed})
                    self._unsigned_review = ""          # the commit the dialog opened on is no more (_unsigned_result)
                out.update(committed=res.committed[:7], signed=res.signed, error=res.error)
            except Exception as e:       # noqa: BLE001 — see above
                log.exception("the signing of the review's commit couldn't be finished")
                out["error"] = f"Signing failed: {' '.join(str(e).split()) or type(e).__name__}"
            self.reviewSaved.emit(out)
        if not self._start_held(*self._AMEND, work):
            self.reviewSaved.emit({**out, "error": self._refused_says("Commit not signed", "sign")})

    # ---------------------------------------------------------------- settings (R11)
    def portable(self) -> install.Portable:
        p = self._prefs
        from appkata_core.platform import command_dir_default
        return install.Portable(folder=p.get("installDir") or "", app_menu=bool(p.get("appMenu", True)),
                                stable_name=bool(p.get("stableName", True)),
                                command_dir=(p.get("commandDir") or command_dir_default()) if p.get("commandLinks", True) else "",
                                keep=int(p.get("keepVersions", 2) or 0), scope=p.get("installFor") or "me",
                                folder_everyone=p.get("installDirEveryone") or "")

    def _own_folders(self) -> sandbox.Own:
        """AppKata's own folders that no sandboxed app is given, beyond the install folder of the app
        asked about (R17.3.1, sandbox.Own): the command links folder Settings names, whether or
        not the app has a link there (the other apps' links are), and each folder an installed app's
        command link is in today, which is an earlier setting's until the app is next updated
        (CR1.5-37: no list had the command links folder, so one set elsewhere than ~/bin could be
        granted to an app, which then replaces a command the user runs). And every install folder
        AppKata has apps in, with the one Settings name for the next install: an app keeps the
        folder it was installed in (R4.3.1), so there can be several, and an app in one was told
        of its own alone and could be granted another's (CR1.5-45)."""
        from appkata_core.platform import command_dir_default
        commands = {install.Portable(command_dir=self._prefs.get("commandDir") or command_dir_default()).command_folder}
        roots = {self.portable().root}
        for row in self.db.all("SELECT record FROM installs"):
            rec = json.loads(row["record"] or "{}")
            commands |= {os.path.dirname(link) for link in rec.get("links", []) if os.path.dirname(link) != rec.get("target")}
            if rec.get("current") and rec.get("root"):
                roots.add(rec["root"])
        return sandbox.Own(commands=tuple(sorted(commands)), roots=tuple(sorted(roots)))

    def _recommended(self, url: str, version: str = "") -> dict:
        """Install options recommended in a Trust's AppKata.md file (R10.3.1): those of the Trust picked for the
        app (in the dialog just now, else the one its options keep, else yours, else the highest Score's), as
        its review has them for `version`, the version being installed (without one the installed version's,
        else the newest: catalog.options_version, the one rule of every reader). "by" is that Trust."""
        from appkata_core.platform import OS
        rec, by = catalog.recommended_for(self.db, url, OS, version)
        # (the two facts of its installer are no options, R15.7.2)
        out = {k: v for k, v in rec.items() if k != "autoUpdate" and k not in trustfile.INSTALL_FOR.values()}
        return {"settings": out, "by": by[next(iter(out))]} if out else {}

    def _app_options(self, url: str, choice: dict | None = None, version: str = "") -> install.Portable:
        """The portable options for one app: its own (saved at install), else a Trust's recommendation
        for `version` (the version being installed; _recommended), else Settings (R4.3.1.6). While a Trust
        is picked in the install dialog (catalog.picking), that Trust's stand over the app's own (R4.9.2)."""
        p = self.portable()
        p.others = self._own_folders()
        a = self._app(url) or {}
        own = dict(choice or {}) or a.get("installChoice") or {}
        rec = self._recommended(url, version).get("settings", {})
        if catalog.live_pick(url) is not None:
            own = {k: v for k, v in own.items() if k not in ("appMenu", "stableName", "commandLink", "scope")}
        def pick(k, default):
            return own[k] if k in own else rec[k] if k in rec else default
        p.app_menu = bool(pick("appMenu", p.app_menu))
        p.stable_name = bool(pick("stableName", p.stable_name))
        from appkata_core.platform import command_dir_default
        p.command_dir = (self._prefs.get("commandDir") or command_dir_default()) if pick("commandLink", bool(p.command_dir)) else ""
        # who it's for and Mark of the Web are about this computer: never a Trust's (R15.4.1, R15.11.1)
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        rec = json.loads(row["record"] or "{}") if row else {}
        p.scope = own.get("scope") or rec.get("scope") or p.scope
        p.motw = bool(own.get("motw", rec.get("motw", False)))
        # an installed app keeps the folder it is in, whatever Settings names now (R4.3.1): the
        # dialog's "Installs to", the folders a sandbox never shares and the launcher all mean it.
        # It is the folder of the scope it is installed for: one for the other scope (Windows,
        # R15.4.1) is a new install, which goes where Settings says (CR1.8-36).
        if rec.get("current") and rec.get("root"):
            if (rec.get("scope") or "me") == "everyone":
                p.folder_everyone = rec["root"]
            else:
                p.folder = rec["root"]
        return p

    def _command_refused(self, url: str) -> str:
        """Why the installed app at `url` got no command link though its option is on (R4.3.1.3: its
        name is already a command here, or a reserved one), or "" when it has one or wants none."""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        return (json.loads(row["record"] or "{}") if row else {}).get("commandRefused", "")

    def _command_link_refusal(self, url: str) -> str:
        """Why installing or updating the app at `url` would make no command link, or "" when it
        would make one (R4.3.1.3): its name is already a command on this computer, or one kept for
        the system's own. It is the installer's own answer (:func:`install.command_link_refusal`),
        asked before the install for the install dialog, which showed a checkbox to tick for a
        link that would not be made, the reason coming only in the notice afterward (CR1.9-31).
        What is at the link's own place is no refusal: the app's own command link, from an earlier
        install, or something of the user's, at which the install stops with its error instead
        (#689's review, P1-B2). Linux only: Windows' command links are `.cmd` files (R15.6)."""
        from appkata_core.platform import OS, command_dir_default
        if OS != "linux":
            return ""
        name = self._app_id(url)
        folder = install.Portable(command_dir=self._prefs.get("commandDir") or command_dir_default()).command_folder
        return install.command_link_refusal(name, os.path.join(folder, name))

    @staticmethod
    def _command_note(why: str, before: str = "") -> str:
        """What an install's notice adds when it made no command link (R4.3.1.3): the reason, said
        when it is news -- a first install, or a reason that changed -- and not at every update."""
        return f" No command was added: {why}." if why and why != before else ""

    @staticmethod
    def _left_note(left: list[str]) -> str:
        """What an uninstall's notice adds when something the app's record names is still there
        (R4.7): a folder that isn't AppKata's to remove or couldn't be deleted, the user's own file
        where a command link was (R4.3.1.3), the private home the user asked to have removed
        where it couldn't be removed whole (R17.14; CR1.5-20). The app's row is gone by then, so
        this is the one place it is said (CR1.3-12)."""
        return f" Not removed: {', '.join(left)}." if left else ""

    def _save_options(self, url: str, port: install.Portable, extra: dict | None = None) -> None:
        """Copy the options an app was installed with into its own settings (R4.3.1.6)."""
        row = self.db.one("SELECT install FROM app_settings WHERE url=?", (url,))
        cur = json.loads(row["install"] or "{}") if row and row["install"] else {}
        cur.update({"appMenu": port.app_menu, "commandLink": bool(port.command_dir), "stableName": port.stable_name,
                    "scope": port.scope, "motw": port.motw}, **(extra or {}))
        if not cur.get("exeKind"):
            cur.pop("exeKind", None)        # kept only as the user's own answer, and of the file it was said of (R4.9.3)
        self.db.x("INSERT INTO app_settings(url, install) VALUES(?,?) ON CONFLICT(url) DO UPDATE SET install=excluded.install",
                  (url, json.dumps(cur)))

    # ---------------------------------------------------------------- sandboxing (R17)
    def _sb_session_warning(self) -> dict:
        if getattr(self, "_demo_sandbox", "") in ("x11", "setup"):
            return dict(sandbox.X11_WARNING)       # the product's own text (review 2, F7: the tour kept an old one)
        if getattr(self, "_demo_sandbox", "") == "ok":
            return {}                              # a session nothing leaks from (GNOME on Wayland)
        return sandbox.session_warning()

    def _sb_support(self, root: str | None = None) -> dict:
        # `declined`: "Not now" was answered at an install, so installs don't ask (R17.10); `waitingNote`:
        # what the setup will sandbox, said before its password prompt (R17.13; review 2, F13). Asked
        # of a launcher in `root`, an app's install folder, or the one Settings names (R17.4; #689's
        # review, P2-B3)
        st = {**sandbox.support_status_in(root or self.portable().root), "declined": bool(self._prefs.get("sandboxSetupDeclined"))}
        if getattr(self, "_demo_sandbox", "") == "setup":
            st = {**st, "status": "setup-needed", "tools": True}
        if st.get("status") == "setup-needed":
            st["waitingNote"] = self._sandboxed_note([(n, f) for _, n, f in self._waiting_for_sandbox()], waiting=True)
        if getattr(self, "_demo_sandbox", "") in ("x11", "ok"):         # the tour's sandboxed state: a working system
            st = {**st, "status": "ok", "tools": True}
        if getattr(self, "_demo_sandbox", "") in ("x11", "setup", "ok"):  # the tour: a machine with both tools,
            st = {**st, "busFilter": True, "missing": [], "toolsHint": "", "appToolsHint": "", "brokenHint": "",
                  "passwordServiceWithheld": ""}      # and no other program that provides saved passwords (R17.5.1)
        return st

    def _is_cli(self, url: str, eff: install.Portable | None = None) -> bool:
        """A command-line tool (R17.3.3): the user's own choice in Install options (`cliKind`), else
        what the download showed (`appKind`, appkind.detect: a `.desktop` saying Terminal=true, or a
        program that links no display library), else an app. Review 2, F4: it was "a command link
        and no app-menu entry", which Settings' defaults never produced, so every tool ran Strict."""
        choice = self._install_settings(url).get("cliKind")
        if choice in ("cli", "gui"):
            return choice == "cli"
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        return (json.loads(row["record"] or "{}") if row else {}).get("appKind") == "cli"

    def _detected_kind(self, url: str) -> str:
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        return (json.loads(row["record"] or "{}") if row else {}).get("appKind") or ""

    def _menu_from_default(self, url: str, choice: dict | None, a: dict, version: str = "") -> bool:
        """Whether this install's app-menu option is only Settings' default -- not the user's (an
        install dialog answer, a saved option) nor a Trust's: then a command-line tool gets none."""
        saved = dict(choice or {}) or a.get("installChoice") or {}
        return "appMenu" not in saved and "appMenu" not in self._recommended(url, version).get("settings", {})

    def _app_id(self, url: str) -> str:
        """The name an app's folder, launcher, identity and private home are keyed on: the id its
        install recorded (unique among installs, R6-1), else the name's slug (not yet installed, or
        a record from before ids were recorded)."""
        a = self._app(url) or {}
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        return install.app_id_of(json.loads(row["record"] or "{}") if row else {}, {"name": a.get("name", "app")})

    def _sandbox_kind(self, url: str) -> str:
        """The portable kind for sandboxing (R17.1), from the chosen asset or how it was installed."""
        a = self._app(url) or {}
        return (a.get("installKind") or (a.get("asset") or {}).get("kind") or "")

    def _review_sandbox_configs(self, url: str) -> list[dict]:
        """Each enabled Trust's suggested sandbox config (R17.3.2), highest Score first; only reviews
        whose Settings carry a Sandbox line."""
        return [c for _, c in self._review_sandbox_named(url)]

    def _review_sandbox_named(self, url: str) -> list[tuple[str, dict]]:
        """(reviewer name, sandbox config) for each enabled Trust with a Sandbox line, highest Score first."""
        return [(s["name"], s["config"]) for s in self._review_sandboxes(url)]

    def _review_sandboxes(self, url: str) -> list[dict]:
        """Each enabled Trust's suggested sandbox for the app, yours first, then by Score: {"id", "name" ("you" for
        yours), "own", "config"}; only Trusts whose review has a Sandbox line. Every Trust's, whatever Trust is
        picked in "Settings recommended by": the merge across Trusts is the sandbox's rule (R17.3.2), and a pick
        is made for the file and the options. Round 1 read the picked Trust alone here, so a pick of a careless
        Trust, or of one with no Sandbox line, dropped a careful Trust's strict line (#1107's review, question
        Q2-1). What a picked Trust suggests is asked instead (_sandbox_questions)."""
        from appkata_core.platform import OS
        # each Trust's lines from its review for the version being installed (catalog.at_version), else the installed
        # version, else its newest: the one rule of every reader of a Trust's options (R10.3.1; #1107's review, P2-9)
        return [{"id": r["id"], "name": r["name"], "own": r["own"], "config": cfg}
                for r in catalog.reviewers_of(self.db, url, OS) if (cfg := sandbox.config_from_review(r["options"]))]

    def _sandbox_questions(self, url: str, trust, resolved: dict, picked_now: bool) -> dict:
        """The install dialog's two questions about the sandbox of the Trust whose recommendations its values are
        (R4.9.2), as {"replace", "stricter"}, each with no question (its value None) while it isn't asked. trust: that Trust's id; resolved: the
        sandbox the plan's card shows (_resolved_sandbox); picked_now: the plan is made for a Trust picked in the
        dialog just now.

        "replace", only for a pick made just now, of a Trust whose review has a Sandbox line: "Replace the
        sandbox settings? <Trust> suggests <its template, with what it adds and removes>", answered Yes or No.
        Yes puts the Trust's suggestion on the Sandbox card, as the user's own choice; No leaves the card.

        "stricter", where that Trust's suggestion isn't the strictest of the user's Trusts, which is R17.3.2's
        merge of them all: "<Trust>'s sandbox settings are not as strict as <Other>'s. The difference:" where
        one other Trust's, merged with it, is that merge, answered "Use <Trust>" or "Use <Other>"; else "...as
        those of <A> and <B> together", answered "Use <Trust>" or "Use stricter settings". After a pick it
        follows a Yes. As the dialog opens it is asked alone ("atOpening"): where it wasn't answered yet for
        what the Trusts suggest now ("of", kept as the app's `sandboxAnswered` by the dialog's answer) and the
        sandbox is neither the user's own choice already nor the grants an installed app is pinned to. Then an
        install that would show no dialog opens it (_plan_of). A suggestion that changes later is another "of":
        asked again at the next first install, as the review badge is raised again (R17.11).

        Over pinned grants it was asked too, at every Install options… of an installed app: its answers put the
        Trust's suggestion or today's merge on the card, either of which can be wider than the pin (a review
        loosened since the install), Save applied it at once and cleared the review badge, and Cancel closed the
        dialog, so nothing else could be changed there without an answer. Running access was widened by the
        answer to a question that named only what it removed (#1107's review, P3-3; the owner's question Q3-5, B).
        What the Trusts suggest since an install is the review badge's to say; a pick still asks both questions,
        whose first names what the Trust suggests.

        Each shows what its first answer, the Trust's settings, adds and removes against its other answer, as the
        Sandbox card's own chips in two groups (sandbox.difference_chips; the owner's decision, #1161), so a widening
        is seen before it is chosen: "groups" [{"code", "label" ("Adds", "Removes"), "chips"}], a group with no chip
        left out. "stricter" has them here, against the strictest settings. "replace" is asked against the card as
        it stands in the open dialog, which only the dialog knows (a template picked on it, an answer's settings):
        the dialog asks for its groups as it asks the question (sandboxDifference).

        Each has "code", "text", "answers" [{"code", "text", "primary"}], and what its answer puts on the card:
        "config" (a sandbox choice as installWith takes it), "template" (the card's select), "chips", and for
        the Sandbox dialog that "Customize…" opens from the card, "grants" and "customized" as sandboxInfo has them. A
        review grants no secret folder (R17.3.1): the Trust's suggestion is given without them. Nothing is asked while
        "Follow reviewers' suggestions" is off (R17.15)."""
        from appkata_core import wording
        none = {"replace": None, "stricter": None}
        if trust is None or not self._prefs.get("followReviewerSandbox", True):
            return none
        found = self._review_sandboxes(url)
        mine = next((s for s in found if s["id"] == trust), None)
        if not mine:
            return none
        eff = self._app_options(url)

        def grants(s: dict) -> dict:
            gs = sandbox.grants_from_config(s["config"])
            return gs if sandbox.level_of(gs) == "off" else sandbox.strip_secrets(gs)[0]

        def card(gs: dict, template: str) -> dict:
            if sandbox.level_of(gs) == "off":
                return {"config": {"template": "off"}, "template": "off", "chips": [["No sandbox", "ban", "warn"]],
                        "grants": sandbox.to_json(gs), "customized": False}
            named = template in sandbox.TEMPLATES
            return {"config": {"template": template, "overrides": sandbox.as_overrides(template, gs)} if named
                    else {"custom": sandbox.to_json(gs)},
                    "template": template if named else "custom",
                    "chips": sandbox.summary_chips(gs, eff.root, template if named else None, eff.own),
                    # for the Sandbox dialog, which "Customize…" opens on what the card shows (sandboxInfo's words)
                    "grants": sandbox.to_json(gs), "customized": sandbox.customized(template, gs)}

        def name(s: dict, first: bool = False) -> str:
            return ("Your review" if first else "your review") if s["own"] else s["name"]

        def answer(code: str, primary: bool = False, **values) -> dict:
            return {"code": code, "text": wording.say(code, **values), "primary": primary}
        theirs, template = grants(mine), mine["config"].get("template", "custom")
        out = dict(none)
        if picked_now:
            code = sandbox.ASK_REPLACE
            out["replace"] = {"code": code, "text": wording.say(code, trust=name(mine, True), settings=sandbox.describe(template, theirs)),
                              "answers": [answer(sandbox.YES, True), answer(sandbox.NO)], **card(theirs, template)}
        merged, _ = self._suggestion(url)
        if merged is None or not sandbox.differs(theirs, merged):
            return out
        others = [s for s in found if s is not mine]
        one = next((s for s in others if not sandbox.differs(sandbox.intersect(theirs, grants(s)), merged)), None)
        adding = [s for s in others if sandbox.differs(theirs, sandbox.intersect(theirs, grants(s)))]
        if one:
            code = sandbox.ASK_LESS_STRICT_THAN_ONE
            text = wording.say(code, trust=name(mine, True), other=name(one))
            answers = [answer(sandbox.USE_TRUST, trust=name(mine)), answer(sandbox.USE_TRUST, True, trust=name(one))]
        else:
            code = sandbox.ASK_LESS_STRICT_THAN_SEVERAL
            names = [name(s) for s in adding]
            text = wording.say(code, trust=name(mine, True), others=", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0])
            answers = [answer(sandbox.USE_TRUST, trust=name(mine)), answer(sandbox.USE_STRICTER, True)]
        of = {"trust": trust, "theirs": sandbox.grant_terms(theirs), "strictest": sandbox.grant_terms(merged)}
        answered = self._install_settings(url).get("sandboxAnswered") == of
        strict = card(merged, "custom")
        out["stricter"] = {"code": code, "text": text, "answers": answers, "of": of,
                           **self._difference_groups(*sandbox.difference_chips(merged, theirs, eff.root, eff.own)),
                           "answered": answered, "atOpening": not answered and resolved.get("source") not in ("user", "pinned"),
                           "theirs": card(theirs, template), "strict": strict,
                           # the card shows the strictest already (a first install's, from the reviews): "Use stricter
                           # settings" as the dialog opens then leaves it as it is, and nothing becomes the user's own
                           "strictIsShown": not sandbox.differs(sandbox.normalize(resolved["grants"]), merged) if resolved.get("grants") else False}
        return out

    @staticmethod
    def _difference_groups(adds: list, removes: list) -> dict:
        from appkata_core import wording
        return {"groups": [{"code": code, "label": wording.say(code), "chips": chips}
                           for code, chips in ((sandbox.GROUP_ADDS, adds), (sandbox.GROUP_REMOVES, removes)) if chips]}

    @Slot(str, "QVariant", "QVariant", result="QVariant")
    def sandboxDifference(self, url: str, answer, other):
        """The groups of chips a question of the install dialog shows (R4.9.2): what the grant set `answer` adds to
        and removes from `other`, the Sandbox card's as it stands in the dialog (_sandbox_questions)."""
        eff = self._app_options(url)
        a, o = _plain(answer), _plain(other)
        return self._difference_groups(*sandbox.difference_chips(dict(o) if o else {}, dict(a) if a else {}, eff.root, eff.own))

    def _auto_update_said(self, url: str, saved: dict, version: str, squirrel: bool = False) -> tuple[bool, str]:
        """Whether the app updates itself, and who said so (R4.10.3), for the install of `version`: the app's own
        saved answer ("you"), else the `Auto update` line of the Trust whose recommendations apply, as its review
        has it for that version (its name), else yes by nobody for a file Squirrel installs (`squirrel`; R15.7.1),
        else no and nobody. The plan and the install both read it here. Squirrel's rule was the dialog's alone,
        a box it ticked itself, so an install that shows no dialog, the ordinary one for such an app, left the
        app as one AppKata updates, with an Update button over an app that updates itself (#1107's review,
        P4-21). The
        install read the catalog's row, which has the line for the installed version, else the newest: an update
        with no dialog to a version whose review says "yes" was laid out in version folders, as an app AppKata
        updates, under a plan that said it updates itself (#1107's review, P3-20)."""
        from appkata_core.platform import OS
        if "autoUpdate" in saved and catalog.live_pick(url) is None:
            return bool(saved["autoUpdate"]), "you"
        says = catalog.recommender(self.db, url, OS, version)
        if says and "autoUpdate" in says["options"]:
            return bool(says["options"]["autoUpdate"]), says["trust"]
        return bool(squirrel), ""

    @staticmethod
    def _updates_itself(a: dict, sbx: dict | None) -> bool:
        """Whether the install is laid out for an app that updates itself (R4.10.2): not while it runs
        sandboxed, where its own updater can't write its files and AppKata updates it (R17.12; review
        2, F3). `sbx`: the grant set the launcher gets, None when it runs Off or can't be sandboxed."""
        return bool(a.get("autoUpdate")) and not (sbx and sandbox.level_of(sbx) != "off")

    def _suggests_off(self, url: str) -> bool:
        """Whether the merged reviews suggest no sandbox (shown, never applied by itself, R17.3.2)."""
        suggested, _ = self._suggestion(url)
        return suggested is not None and sandbox.level_of(suggested) == "off"

    def _sandbox_reviewer(self, url: str) -> str:
        """Who suggested the sandbox (the highest-Score Trust with a Sandbox line), for the labels."""
        named = self._review_sandbox_named(url)
        return named[0][0] if named else ""

    def _user_sandbox_config(self, url: str) -> dict | None:
        """The sandbox the user chose for this app (install options or App Detail), or None (R17.11)."""
        row = self.db.one("SELECT install FROM app_settings WHERE url=?", (url,))
        saved = json.loads(row["install"] or "{}") if row and row["install"] else {}
        cfg = saved.get("sandbox")
        if cfg is not None and (why := sandbox.config_error(cfg)):     # a row an older AppKata poisoned (R4-1)
            log.warning("ignoring the saved sandbox choice for %s: %s", url, why)
            return None
        return cfg

    def _resolved_sandbox(self, url: str, kind: str | None = None, is_cli: bool | None = None, unpinned: bool = False) -> dict | None:
        """The grant set that applies and where it came from (R17.11, :func:`sandbox.choose`): the user's
        choice, else the grants the installed app was pinned to, else merged reviews, else the default by
        kind. Returns {"source", "grants", "template"} or None when the app can't be sandboxed (not
        Linux, or not a portable AppImage/tarball). unpinned: the set with no pin in its way, which is what a
        corrected kind asks for (_kind_corrected_sandbox)."""
        from appkata_core.platform import OS
        kind = kind if kind is not None else self._sandbox_kind(url)
        if OS != "linux" or kind not in ("appimage", "tarball"):
            return None
        # AppKata itself, adopted as installed when it runs as an AppImage (R2.11), is never sandboxed:
        # it installs apps, runs package managers and pkexec, and writes the install folder (R17.1).
        # Review 3, R3-6: the heal pass gave it a Strict launcher with no network.
        if url == APPKATA_REPO:
            return None
        is_cli = self._is_cli(url) if is_cli is None else is_cli
        user = self._user_sandbox_config(url)
        installed = bool(self.db.one("SELECT 1 FROM installs WHERE url=?", (url,)))
        pinned = self._install_settings(url).get("sandboxPinned") if installed and not unpinned else None
        # "Follow reviewers' suggestions" off (R17.15) takes the reviews out of sandboxing altogether:
        # neither their Sandbox lines nor the reviewed baseline apply, so the user's own default for
        # the kind does. Round two, R6: the baseline still applied with the pref off.
        follow = bool(self._prefs.get("followReviewerSandbox", True))
        reviews = self._review_sandbox_configs(url) if follow else []
        reviewed = follow and bool(self.db.one("""SELECT 1 FROM reviews r JOIN trusts t ON t.id=r.trust_id
                                                  WHERE r.url=? AND t.enabled=1""", (url,)))
        default = sandbox.default_template(is_cli, reviewed=reviewed,
                                           unreviewed_default=self._kind_default_config(is_cli))
        src, gs, template = sandbox.choose(user, pinned, reviews, default, is_cli)
        refused = []
        if src == "reviews":            # a review can't grant a secret folder (R17.3.1, review 2 F8)
            gs, refused = sandbox.strip_secrets(gs)
        return {"source": src, "grants": sandbox.to_json(gs), "template": template, "refused": refused}

    def _kind_corrected_sandbox(self, url: str, is_cli: bool, kind: str | None = None) -> dict | None:
        """What an installed app with no sandbox of the user's own runs with once its kind is corrected to
        `is_cli` (R17.3.3), as _resolved_sandbox gives a set: the default for that kind, for an app none of
        whose Trusts says what its sandbox is (the user's own default for the kind, or the reviewed baseline).
        None where the correction changes no grants: an app that isn't installed or has a sandbox of the
        user's own, and an app whose Trusts have a Sandbox line, which keeps the grants it is pinned to: a
        reviewed set doesn't follow the kind, and adopting what the reviews suggest now is the review
        badge's road, never a side effect of another answer (R17.11). The one reader of this rule: the
        install dialog's card for the other kind and Save both ask here, so the card shows what Save does."""
        if self._user_sandbox_config(url) is not None or not self.db.one("SELECT 1 FROM installs WHERE url=?", (url,)):
            return None
        if self._prefs.get("followReviewerSandbox", True) and self._review_sandbox_configs(url):
            return None
        return self._resolved_sandbox(url, kind=kind, is_cli=is_cli, unpinned=True)

    def _suggestion(self, url: str) -> tuple[dict | None, list]:
        """The merged reviews' suggestion as a grant set, without the secret folders a review can't
        grant, and those refused [(path, why)]; (None, []) when no review says anything (R17.11)."""
        reviews = self._review_sandbox_configs(url)
        if not reviews:
            return None, []
        gs = sandbox.resolve(reviews=reviews, is_cli=self._is_cli(url))[1]
        return sandbox.strip_secrets(gs) if sandbox.level_of(gs) != "off" else (gs, [])

    def _given(self, url: str, gs: dict | None) -> dict | None:
        """The grant set `gs` as the app at `url` is really given it: without the folders AppKata
        refuses, judged as the app's launcher judges them (R17.3.1). A set is kept as it was written,
        a refused folder too, so that the summary and the launcher can say it was refused; but where
        two sets are compared for what one adds, such a folder is nothing either of them gives. The
        review badge said "suggests adding ~/.ssh (read-only)" and the Audit "added: ~/.ssh
        (read-only)" of a folder that is never mounted, and a review asking for nothing else stood
        as a suggestion that adopting never settled (CR1.8-39)."""
        if gs is None or sandbox.level_of(gs) == "off":
            return gs
        opts = self._app_options(url)
        return sandbox.strip_protected(gs, opts.root, opts.own)[0]

    def _suggested_template(self, url: str) -> str | None:
        """The template the reviews suggest, when one review does; merged ones are "custom" (R17.3.2)."""
        cfgs = self._review_sandbox_configs(url)
        return cfgs[0].get("template") if len(cfgs) == 1 else None

    def _install_settings(self, url: str) -> dict:
        row = self.db.one("SELECT install FROM app_settings WHERE url=?", (url,))
        return json.loads(row["install"] or "{}") if row and row["install"] else {}

    def _set_install_settings(self, url: str, saved: dict) -> None:
        self.db.x("INSERT INTO app_settings(url, install) VALUES(?,?) ON CONFLICT(url) DO UPDATE SET install=excluded.install",
                  (url, json.dumps(saved)))

    def _pin_sandbox(self, url: str, r: dict | None) -> None:
        """Record the grant set an installed app now runs with, so later reviews can't change it (R17.11)."""
        saved = self._install_settings(url)
        if r:
            saved["sandboxPinned"] = {"grants": r["grants"], "template": r["template"]}
        else:
            saved.pop("sandboxPinned", None)
        self._set_install_settings(url, saved)

    def _kind_default_config(self, is_cli: bool) -> dict:
        """The user's chosen default template for this kind (Settings → Sandbox, R17.15)."""
        key = "sandboxCliDefault" if is_cli else "sandboxGuiDefault"
        name = self._prefs.get(key) or ("cli-tool" if is_cli else "strict")
        return {"template": name, "overrides": {}}

    def _runs_sandboxed(self, url: str, rec: dict | None = None) -> bool:
        """Whether the installed app runs sandboxed (R17.4): its launcher is there. App Detail's pill,
        the Apps list's R17.12 rule (catalog.build) and the empty-home warning all ask here. The tour
        stages a working system, healed: an installed app whose sandbox isn't Off runs sandboxed.
        Review 3, R3-27: the tour forced App Detail's answer alone, and the Apps list read only the
        record's launcher, so A09 showed Syncthing sandboxed and updating itself."""
        row = self.db.one("SELECT kind, record FROM installs WHERE url=?", (url,))
        if not row:
            return False
        if getattr(self, "_demo_sandbox", "") in ("x11", "ok"):
            r = self._resolved_sandbox(url, kind=row["kind"])
            return bool(r) and sandbox.level_of(r["grants"]) != "off"
        return sandbox.runs_sandboxed(json.loads(row["record"] or "{}") if rec is None else rec)

    def _sandbox_state(self, url: str) -> tuple[bool, bool]:
        """(whether the installed app runs sandboxed, whether sandboxing it now would give it an empty
        private home) -- before an install, an update or a heal changes it (R17.13)."""
        if self._runs_sandboxed(url):
            return True, False
        try:
            return False, not os.listdir(sandbox.sandbox_home(self._app_id(url)))
        except OSError:
            return False, True

    def _fresh_warning(self, url: str) -> str:
        """What the Sandbox dialog and Install options say above Save when a sandboxed choice would give
        an installed app that runs unsandboxed its first private home (R17.13; review 2, F13: a toast said
        it after the change was made)."""
        a = self._app(url) or {}
        if not a.get("installed") or a.get("foreign") or self._sandbox_state(url) != (False, True):
            return ""
        return (f"Sandboxing {a.get('name', 'it')} gives it an empty private home of its own, as if newly installed: "
                "its settings and accounts will look reset, and paths it remembers may point nowhere. Your files aren't touched.")

    def _not_yet_note(self, url: str) -> str:
        """What the Sandbox dialog and Install options say above Save, beside R17.13's warning, when a
        sandboxed choice is picked for an installed app that Save can't sandbox now: it has no
        launcher, and the sandbox can't run for it (a launcher in its install folder would find no
        bwrap, R17.4; the system's one-time setup is pending, or it needs a repair, R17.10). The
        choice is saved and takes effect once the sandbox can run for the app; the note says so,
        with why, in the words App Detail and Settings use. "" where Save sandboxes it, or it has a
        launcher already (kept whatever this system can do, R17.10). It is the gate
        :meth:`_sandbox_for_install` keeps, asked of what App Detail shows (`_sb_support` for the
        app's own folder). #689's review, P4-B7: the dialogs warned that Save would reset the app's
        settings, and Save then left it unsandboxed, with no word that the choice waits."""
        a = self._app(url) or {}
        if not a.get("installed") or a.get("foreign") or url == APPKATA_REPO:
            return ""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        if not row or json.loads(row["record"] or "{}").get("launcher"):
            return ""
        st = self._sb_support(self._app_options(url).root)
        why = {"unsupported": st.get("toolsHint") or "bubblewrap isn't installed, so apps run without a sandbox.",
               "setup-needed": "this system needs a one-time setup before the sandbox can run (Set up… in Settings → Sandbox; "
                               "it asks for your password once).",
               "conflict": "the AppArmor profile set up before this system's upgrade conflicts with the system's own "
                           "(Repair… in its App Detail removes the old one)."}.get(st.get("status"))
        if not why:
            return ""
        return f"This choice takes effect once the sandbox can run for {a.get('name', 'it')}, which runs unsandboxed until then: {why}"

    def _waiting_for_sandbox(self) -> list[tuple[str, str, bool]]:
        """(url, name, starts fresh) of each installed app that would run sandboxed but has no launcher
        yet, and would get one that starts (:meth:`_launcher_can_start`): what a setup, or tools
        installed since, will sandbox (R17.10, R17.13)."""
        out = []
        for row in self.db.all("SELECT url, name, record FROM installs ORDER BY name"):
            a = self._app(row["url"])
            if row["url"] == APPKATA_REPO or not a or a.get("foreign"):
                continue
            r = self._resolved_sandbox(row["url"])
            if r and sandbox.level_of(r["grants"]) != "off" and self._launcher_can_start(row["url"], json.loads(row["record"] or "{}")):
                launcher, fresh = self._sandbox_state(row["url"])
                if not launcher:
                    out.append((row["url"], a["name"], fresh))
        return out

    def _launcher_can_start(self, url: str, rec: dict) -> bool:
        """Whether the app at `url` (its install record `rec`, {} before a first install) has a
        launcher, or one written for it now would start: a launcher in its install folder finds the
        bwrap AppKata's answers are about (R17.4). One that has none and whose launcher wouldn't runs
        Off whatever this system can do. Asked by AppKata's start before it gives an app a launcher,
        by an install deciding to sandbox, and by what the setup is said to sandbox, so what is said
        is what is done (#689's review, P3-B1: Settings said the setup sandboxes an app in ~/bin that
        the start then left unsandboxed)."""
        return bool(rec.get("launcher")) or sandbox.bwrap_answers_hold(self._app_options(url).root)

    @staticmethod
    def _sandboxed_note(items: list[tuple[str, bool]], waiting: bool) -> str:
        """[(name, starts fresh)] said as setup entry points say what they will sandbox (`waiting`), or
        as the notice once they are (R17.13). Empty for none."""
        if not items:
            return ""
        def both(xs):
            return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]
        names = [n for n, _ in items]
        fresh = [n for n, f in items if f]
        kept = [n for n, f in items if not f]
        one = len(items) == 1
        if waiting:
            head = (f"Setting it up sandboxes {names[0]}, which runs unsandboxed until then." if one else
                    f"Setting it up sandboxes the {len(items)} apps that run unsandboxed until then: {both(names)}.")
        else:
            head = f"Now sandboxed, since this system can sandbox them: {both(names)}." if not one else \
                   f"{names[0]} now runs sandboxed, since this system can sandbox it."
        if fresh and not kept:
            tail = (" It starts" if one else " They start") + " with fresh settings; your files aren't touched."
        elif fresh:
            tail = (f" {both(fresh)} start{'s' if len(fresh) == 1 else ''} with fresh settings; {both(kept)} "
                    f"keep{'s' if len(kept) == 1 else ''} the ones from an earlier sandbox. Your files aren't touched.")
        else:
            tail = (" It keeps" if one else " They keep") + " the settings from an earlier sandbox."
        return head + tail

    def _tell_sandboxed(self, items: list[tuple[str, str, bool]], actor: str) -> None:
        """A notice and an Audit entry for each installed app that has just been sandboxed for the
        first time by something other than the user's own choice in a dialog (R17.13, R17.16)."""
        if not items:
            return
        for url, name, fresh in items:
            self._audit(actor, "app", "sandboxed", name, url,
                        self._sandbox_detail(url, None, self._resolved_sandbox(url), **{"fresh settings": fresh}))
        self._toast.emit("info", self._sandboxed_note([(n, f) for _, n, f in items], waiting=False))

    def _settle_sandbox(self, url: str, kind: str, had: tuple[bool, bool] | None) -> None:
        """After an install or update: pin the grant set it now runs with, with the kind the download
        showed (R17.11); and when this update sandboxed an app that ran unsandboxed (`had`, the state
        before; None for a first install), say so (R17.13)."""
        self._pin_sandbox(url, self._resolved_sandbox(url, kind=kind))
        if had and not had[0] and self._sandbox_state(url)[0]:
            a = self._app(url) or {}
            self._tell_sandboxed([(url, a.get("name", url), had[1])], "you")

    def _sandbox_for_install(self, url: str, kind: str | None = None, is_cli: bool | None = None) -> dict | None:
        """The grant set (as JSON) to bake into the launcher at install, or None for Off/unsupported.
        An app that has a launcher keeps one whatever the support check says now: an update, a
        rollback or a sandbox change on a broken host writes it, and a start that then fails is
        reported (R14.2.1), so only the user's own Off unsandboxes it (R17.10; review 2, F16: the
        launcher was removed and the app ran with the real home until a later start healed it)."""
        r = self._resolved_sandbox(url, kind=kind, is_cli=is_cli)
        if not r or sandbox.level_of(r["grants"]) == "off":
            return r["grants"] if r else None
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        rec = json.loads(row["record"] or "{}") if row else {}
        if rec.get("launcher"):
            return r["grants"]
        if not sandbox.have_tools() or sandbox.support_status()["status"] in ("setup-needed", "conflict"):
            return None            # can't sandbox here yet: run Off (the UI warns, R17.10, R17.10.2)
        if not self._launcher_can_start(url, rec):
            return None            # nor in its install folder, where its launcher would find no bwrap (R17.4)
        return r["grants"]

    @Property("QVariant", notify=prefsChanged)
    def sandboxSupport(self):
        """System support, defaults and the session warning for Settings → Sandbox (R17.15, R17.9)."""
        st = self._sb_support()
        return {**st, "sessionWarning": self._sb_session_warning(), "busWarning": sandbox.bus_warning(),
                "guiDefault": self._prefs.get("sandboxGuiDefault") or "strict",
                "cliDefault": self._prefs.get("sandboxCliDefault") or "cli-tool",
                "followReviewers": bool(self._prefs.get("followReviewerSandbox", True)),
                "reviewBadge": bool(self._prefs.get("sandboxReviewBadge", True)),
                "templates": self.sandboxTemplates}

    @Property("QVariant", constant=True)
    def sandboxTemplates(self):
        """The built-in templates for the dropdowns (R17.3)."""
        return [{"key": n, "label": sandbox.TEMPLATE_LABELS[n], "blurb": sandbox.TEMPLATE_BLURB[n],
                 "chips": sandbox.summary_chips(sandbox.resolve_template(n), template=n),   # [label, icon, tone], as every chip
                 "folder": sandbox.FOLDER_TEMPLATES.get(n),          # made for a folder the user picks (F10)
                 "grants": sandbox.to_json(sandbox.resolve_template(n))} for n in sandbox.TEMPLATE_ORDER]

    @Slot(str, "QVariant", result=str)
    def describeSandbox(self, template: str, grants) -> str:
        """A set as its template and its changes, for the Sandbox dialog's description of a customized
        one: "Standard, without the network and notifications, with ~/Shared (read-write)" (the
        widened-Strict nit of review 2: it showed Standard's own blurb over a set with neither)."""
        g = _plain(grants)
        return sandbox.describe(template, dict(g) if g else {}) if template in sandbox.TEMPLATES else ""

    @Slot("QVariant", result="QVariantList")
    @Slot("QVariant", str, result="QVariantList")
    @Slot("QVariant", str, str, result="QVariantList")
    def summaryChips(self, grants, url: str = "", template: str = ""):
        """Live summary chips for a grant set the Sandbox dialog is editing (R17.3); `url` names the
        app, so a refused folder is judged against its install root, as the launcher does; `template`
        the template it is named after (a folder template says "No folder yet", F10)."""
        grants = _plain(grants)
        opts = self._app_options(url) if url else None
        return sandbox.summary_chips(dict(grants) if grants else {}, opts and opts.root, template or None, opts and opts.own)

    @Property(str, notify=passwordServiceNoteChanged)
    def passwordServiceNote(self) -> str:
        """What the Sandbox dialog's Password service hint adds, and App Detail for an app that has
        it, where a launch here starts the app without it (R17.5.1): the answer to the latest
        opening's ask of the bus (askPasswordService). "" where the app would own the name, and
        until that answer comes."""
        return self._provide_note

    @Slot()
    def askPasswordService(self) -> None:
        """Ask this session's bus what a launch here decides for Password service, as the launcher
        asks it (sandbox.password_service_withheld; PR #694's review, P3-1): the Sandbox dialog as it
        opens, App Detail as it opens on an app that has it. On a worker (P8-1): a bus that takes the
        connection and never answers holds the ask its five seconds, and held the window as long, at
        every opening and at every reload of App Detail, whose binding asked again. The note is empty
        until the answer comes, through a queued signal with the opening's number, so a late answer
        to an earlier opening is dropped; a reload reads the note and asks nothing. The tour's support
        status (_sb_support) is a working system's rather than the machine running it: its answer
        is taken here, and nothing is asked."""
        self._provide_opening += 1
        opening = self._provide_opening
        st = self._sb_support()
        if "passwordServiceWithheld" in st:
            self._password_service_answered(opening, st["passwordServiceWithheld"])
            return
        self._show_password_service_note("")
        threading.Thread(target=lambda: self._passwordServiceAnswered.emit(opening, sandbox.password_service_withheld()),
                         name="password service ask", daemon=True).start()

    def _password_service_answered(self, opening: int, why: str) -> None:
        if opening != self._provide_opening:        # an earlier opening's: the latest one's is on its way
            return
        self._provide_answered = opening
        self._show_password_service_note(sandbox.PROVIDE_NOTES.get(why, ""))

    def _show_password_service_note(self, note: str) -> None:
        if note != self._provide_note:
            self._provide_note = note
            self.passwordServiceNoteChanged.emit()

    @Slot(str, result="QVariant")
    def sandboxInfo(self, url: str):
        """Everything App Detail and the Sandbox dialog need for one app (R17.3, R17.9, R17.11)."""
        r = self._resolved_sandbox(url)
        if r is None:
            return {"applicable": False}
        gs = r["grants"]
        is_cli = self._is_cli(url)
        opts = self._app_options(url)                # the chips judge refused folders as the launcher does
        root, own = opts.root, opts.own
        suggested, srefused = self._suggestion(url)
        # what each set gives: a folder AppKata refuses is nothing a suggestion adds (CR1.8-39)
        given, offered = self._given(url, gs), self._given(url, suggested)
        a = self._app(url) or {}
        # whether the app really runs sandboxed: its launcher exists. An app installed while the system
        # couldn't sandbox runs Off until then, whatever its grants say (R17.10).
        active = self._runs_sandboxed(url)
        return {"applicable": True, "source": r["source"], "template": r["template"], "active": active,
                "level": sandbox.level_of(gs), "levelLabel": sandbox.LEVEL_LABELS[sandbox.level_of(gs)],
                "chips": sandbox.summary_chips(gs, root, r["template"], own) + sandbox.refused_chips(r.get("refused")), "grants": gs, "isCli": is_cli,
                # named after its template, with changes: "Offline editor · customized" (review 2, F10)
                "customized": sandbox.customized(r["template"], gs), "userFolders": sandbox.user_folders(),
                "folders": [{"path": p, "mode": m} for p, m in sorted(sandbox.normalize(gs)["folders"].items())],
                "network": sandbox.normalize(gs)["network"],
                "sound": sorted(sandbox.normalize(gs)["sound"]), "devices": sorted(sandbox.normalize(gs)["devices"]),
                "caps": sorted(sandbox.normalize(gs)["caps"]), "execDeny": sandbox.normalize(gs)["exec_deny"],
                "capLabels": sandbox.CAP_LABELS, "deviceLabels": sandbox.DEVICE_LABELS, "soundLabels": sandbox.SOUND_LABELS,
                "templates": self.sandboxTemplates, "support": self._sb_support(root),
                "freshWarning": self._fresh_warning(url), "notYet": self._not_yet_note(url), "launcherHash": self._launcher_hash(url),
                "sessionWarning": self._sb_session_warning(),
                # only an app that has the network can reach an abstract session bus (R17.9, R3-8)
                "busWarning": sandbox.bus_warning() if sandbox.normalize(gs)["network"] else {},
                "reviewSuggests": sandbox.summary_chips(suggested, root, self._suggested_template(url), own) + sandbox.refused_chips(srefused)
                                  if suggested is not None else [],
                # a review's Off is a suggestion the user adopts with "Use theirs", never applied by itself (R17.3.2)
                "suggestsOff": suggested is not None and sandbox.level_of(suggested) == "off",
                # the badge stands until the user acts on *this* suggestion: adopts it, keeps their own
                # grants, or saves a choice of their own knowing it (R17.11); a later, different suggestion
                # raises it again. Without that, a user who deliberately chose otherwise had it forever.
                # With "Follow reviewers' suggestions" off there is nothing to act on, so no badge; the
                # dialog still shows what they suggest, and "Use theirs" stays an explicit choice (R17.15).
                # Both are decided on what runs, not on the chips: no chip shows the MPRIS name, and a
                # review that named only that was never offered (the review of PR #694, P1-1).
                "reviewBadge": bool(self._prefs.get("sandboxReviewBadge", True)
                                    and self._prefs.get("followReviewerSandbox", True) and suggested is not None
                                    and sandbox.differs(given, offered)
                                    and not self._review_seen(url, sandbox.grant_terms(suggested))),
                # a suggestion that differs from what's in force: the dialog offers to adopt it
                "hasSuggestion": suggested is not None and sandbox.differs(given, offered),
                "reviewBy": self._sandbox_reviewer(url),
                # the badge's words: what the suggestion adds and removes, and what that means (R17.11)
                "reviewBadgeText": sandbox.suggestion_text(given, offered, self._sandbox_reviewer(url) or "A reviewer")
                                   if suggested is not None else "",
                "appImage": self._sandbox_kind(url) == "appimage",
                "home": sandbox.sandbox_home(self._app_id(url)),
                # a private home on disk, at any level: the uninstall dialog offers to delete it (R17.14)
                "hasHome": os.path.isdir(sandbox.sandbox_home(self._app_id(url))),
                "installed": bool(a.get("installed")),
                "selfUpdating": bool(a.get("autoUpdate")),
                # Chromium/Electron apps run without their own sandbox where the system's bwrap
                # profile forbids it inside AppKata's (R17.10.2); App Detail says so for such an app
                "ownSandbox": self._brings_own_sandbox(url)}

    def _brings_own_sandbox(self, url: str) -> bool:
        """Whether the installed program brings Chromium's sandbox (chrome-sandbox or
        chrome_crashpad_handler beside it): the launcher's test (R17.10.2), made here on the files.
        An AppImage is known once it has been unpacked, at its first sandboxed launch."""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        rec = json.loads(row["record"] or "{}") if row else {}
        cur = rec.get("current") or {}
        if not cur.get("path") or not rec.get("target"):
            return False
        appdir, exec_rel, _ = install._launcher_program(rec, rec["target"])
        dirs = {appdir, os.path.dirname(os.path.join(appdir, exec_rel))}
        return any(os.path.exists(os.path.join(d, f)) for d in dirs for f in ("chrome-sandbox", "chrome_crashpad_handler"))


    def _launcher_hash(self, url: str) -> str:
        """The first 16 hex digits of the SHA-256 of the app's launcher text, or "" when it has none:
        what the Audit records of a launcher (R17.4; review 2, F11), of its bytes as written."""
        data = self._launcher_bytes(url)
        return hashlib.sha256(data).hexdigest()[:16] if data else ""

    def _sandbox_detail(self, url: str, before: dict | None, after: dict | None, **extra) -> dict:
        """An Audit entry's detail for a sandbox change (R17.16; review 2, F11: it said only the template
        and level, so a folder added read "set the sandbox of X · Custom · standard"): the template as
        the dialog names it, the level, what was added and removed, and the launcher it wrote: a hash
        of its text and the set it was written for (R17.4). Both sets as the app is given them: a
        folder AppKata refuses is not among what was added (CR1.8-39)."""
        off = sandbox.resolve_template("off")
        bg, ag = (before or {}).get("grants") or off, (after or {}).get("grants") or off
        bg, ag = self._given(url, bg), self._given(url, ag)
        tpl = (after or {}).get("template") or "off"
        label = sandbox.TEMPLATE_LABELS.get(tpl, tpl) + (" · customized" if tpl in sandbox.TEMPLATES and sandbox.customized(tpl, ag) else "")
        added, removed = sandbox.changes(bg, ag)
        out = {"template": label, "level": sandbox.level_of(ag),
               **({"added": ", ".join(added)} if added else {}), **({"removed": ", ".join(removed)} if removed else {})}
        if h := self._launcher_hash(url):
            out.update({"launcher": h, "written for": sandbox.describe(tpl, ag)})
        out.update(extra)
        return out

    def _launcher_bytes(self, url: str) -> bytes:
        """The app's launcher as it is on disk, b"" when it has none. It holds its paths as their own
        bytes, UTF-8 or not (#689's review, P4-1)."""
        row = self.db.one("SELECT record FROM installs WHERE url=?", (url,))
        rec = json.loads(row["record"] or "{}") if row else {}
        lp = rec.get("launcher")
        if lp and os.path.exists(lp):
            try:
                with open(lp, "rb") as f:
                    return f.read()
            except OSError:
                pass
        return b""

    @Slot(str, result=str)
    def sandboxLaunchCommand(self, url: str) -> str:
        """The generated launcher text, for "Show the launch command" (R17.4): a byte of a path that
        isn't UTF-8 is shown as the replacement character."""
        return self._launcher_bytes(url).decode("utf-8", "replace")

    @Slot(str, result=str)
    def markdownShown(self, text: str) -> str:
        """Markdown as the window draws it, for the one item that draws Markdown (MarkdownText.qml): reduced, and
        only what Qt's own reader reads no image and no HTML in (wall.shown; R5.2.3). What detail() hands the
        page has been through it already and comes back as it is; the review dialog's preview gives it what is
        being typed."""
        return wall.shown(text or "")

    @Slot(str, result=str)
    def ownImage(self, path: str) -> str:
        """The address an `Image` reads for `path`: a file under AppKata's own folders, else "" (wall.own_image;
        R5.2.3). Every image the window draws that isn't written in its own files is asked for here."""
        return wall.own_image(path)

    @Slot(QObject, str, result=int)
    def markdownCodeFont(self, text_item, family: str) -> int:
        """Markdown's code in the window's own monospace font (markdown_code_font; R5.2.2)."""
        return markdown_code_font(text_item, family)

    @Slot(QObject, int, float, float, str, result=float)
    def markdownFold(self, text_item, lines: int, _height: float, _width: float, _text: str) -> float:
        """Where a rendered Markdown text is folded after so many lines, or 0 for one that has no more
        (markdown_fold; R5.7.7). The height, the width and the text are the item's, given so that a binding asks
        again when any of them changes: the answer is read from the text's own layout. The text is among them
        because another text may be as high and as wide and have its lines end elsewhere, and kept the last one's
        fold (#1042's review, P2-1)."""
        return markdown_fold(text_item, lines)

    @Slot(str, "QVariant")
    def setSandbox(self, url: str, config) -> None:
        """Save the user's sandbox choice and, if installed, regenerate the launcher (R17.4, R17.11, R17.16).

        config: {"template": name|"off", "overrides": {...}} or {"custom": grant set}, or null to
        clear the user's choice and fall back to reviews/default.
        """
        a = self._app(url)
        config = _plain(config)
        cfg = dict(config) if config else None
        if cfg and (why := sandbox.config_error(cfg)):      # refused before anything is written (R4-1)
            self._toast.emit("error", f"That sandbox choice can't be applied: {why}.")
            return
        if cfg and cfg.get("custom") is not None:      # a picked folder AppKata never shares (R17.3.1)
            opts = self._app_options(url)
            kept, refused = sandbox.strip_protected(cfg["custom"], opts.root, opts.own)
            if refused:
                cfg["custom"] = sandbox.to_json(kept)
                self._toast.emit("error", "Not shared: " + "; ".join(f"{p} ({why})" for p, why in refused)
                                 + ". No app is ever given these folders.")
        if cfg and cfg.get("custom") is not None and cfg.get("template") in sandbox.TEMPLATES:
            # a template customized in the dialog: saved as it plus the changes, so it keeps its name
            # and Reset to template (review 2, F10: it became "Custom")
            cfg = {"template": cfg["template"], "overrides": sandbox.as_overrides(cfg["template"], cfg["custom"])}
        row = self.db.one("SELECT install FROM app_settings WHERE url=?", (url,))
        saved = json.loads(row["install"] or "{}") if row and row["install"] else {}
        settings_before = json.loads(json.dumps(saved))         # what goes back if it can't be applied (P5-3)
        before = self._resolved_sandbox(url)
        if cfg is None:             # back to the reviewers' suggestion / the default: adopt it now (R17.11)
            saved.pop("sandbox", None)
            saved.pop("sandboxPinned", None)
        else:
            saved["sandbox"] = cfg
        saved["sandboxReviewSeen"] = self._review_suggestion_summary(url)      # chosen knowing it (R17.11)
        saved.pop("sandboxReviewSeenAt", None)      # ...and only it: what an earlier Save knew of a later version went with that choice (P4-13)
        self._set_install_settings(url, saved)
        r = self._resolved_sandbox(url)
        if cfg is None and a and a.get("installed"):
            self._pin_sandbox(url, r)
        if a and a.get("installed") and not a.get("foreign") and not self._apply_sandbox(url, settings_before):
            self.reload()           # the choice went back with the change, and a failed change isn't audited (R13.3)
            return
        self._audit("you", "app", "set the sandbox of", a["name"] if a else url, url, self._sandbox_detail(url, before, r))
        self.reload()

    def _review_seen(self, url: str, terms: list) -> bool:
        """Whether the user has acted on the reviews' suggestion `terms` (sandbox.grant_terms) for this app: it is
        the one their last choice was made knowing (`sandboxReviewSeen`), or the one Install options… showed them
        for the version that is installed now (`sandboxReviewSeenAt`, kept by a Save made while that version was
        an update still waiting)."""
        kept = self._install_settings(url)
        at = kept.get("sandboxReviewSeenAt")
        installed = self.db.one("SELECT version FROM installs WHERE url=?", (url,))
        return terms == kept.get("sandboxReviewSeen") or bool(isinstance(at, dict) and installed and at.get("version") == installed["version"]
                                                               and at.get("terms") == terms)

    def _review_suggestion_summary(self, url: str) -> list | None:
        """The merged reviews' suggestion in the terms the badge compares (sandbox.grant_terms), or None
        when no review says anything."""
        suggested, _ = self._suggestion(url)
        return sandbox.grant_terms(suggested) if suggested is not None else None

    @Slot(str)
    def useSuggestion(self, url: str) -> None:
        """"Use theirs" (R17.11): adopt the reviewers' suggestion. A suggestion of Off becomes the user's
        own choice, since a review never turns the sandbox off by itself (R17.3.2, review 2 F8); any
        other clears the user's choice and pins the merged reviews."""
        suggested, _ = self._suggestion(url)
        if suggested is not None and sandbox.level_of(suggested) == "off":
            self.setSandbox(url, {"template": "off"})
        else:
            self.setSandbox(url, None)

    @Slot(str)
    def keepSandbox(self, url: str) -> None:
        """"Keep mine" on the review badge (R17.11): the app keeps its grants and the badge clears for
        this suggestion; a later, different one raises it again."""
        saved = self._install_settings(url)
        saved["sandboxReviewSeen"] = self._review_suggestion_summary(url)
        saved.pop("sandboxReviewSeenAt", None)      # (this suggestion is the one kept against: P4-13)
        self._set_install_settings(url, saved)
        a = self._app(url)
        suggested, _ = self._suggestion(url)
        self._audit("you", "app", "kept the sandbox of", a["name"] if a else url, url,
                    {"suggested": ", ".join(sandbox.summary(suggested, (opts := self._app_options(url)).root, own=opts.own) if suggested is not None else [])})
        self.reload()

    def _regenerate_launcher(self, url: str) -> Exception | None:
        """Rewrite ~/bin/apps/<app>/run for the current grant set, without reinstalling (R17.4).
        Every road here keeps where each granted folder led when its grant was judged, the
        user's own Save of the app's sandbox (:meth:`_apply_sandbox`) as AppKata's start and the
        setup do: only a folder new to the set is judged, and one is judged anew by taking it out
        and granting it again (install._sandbox_launcher; CR1.5-53, and the owner's decision of
        2026-11-26 on #735: the Save judged every folder anew, so a link put on a kept grant's
        way became the grant at the next Save made for any other reason).
        Returns None, or the error that kept it from being written: the app is then as it was,
        install.rewrite_launcher having put the change back (#689's review, P4-B3), or, where even
        that couldn't be done, an install.NotPutBack that names what isn't (P5-2). An error AppKata
        doesn't expect is logged with its traceback and returned the same way, so the Sandbox
        dialog's Save still puts the choice back (:meth:`_apply_sandbox`) and refreshes the window,
        and AppKata's start goes on to the next app (C-1: only InstallError and OSError were caught,
        and any other error left both half-way)."""
        a = self._app(url)
        if not a:
            return None
        gs = self._sandbox_for_install(url)
        try:
            install.rewrite_launcher(self.db, {**a, "sandbox": gs}, self._app_options(url))
        except (install.InstallError, OSError) as e:
            log.warning("couldn't regenerate the launcher for %s: %s%s", url, e,
                        f"; not put back: {', '.join(e.left)}" if isinstance(e, install.NotPutBack) else "")
            return e
        except Exception as e:      # noqa: BLE001
            log.exception("couldn't regenerate the launcher for %s", url)
            return e
        return None

    # the keys of an app's settings row that say which sandbox it runs with (R17.11): the user's
    # choice, the grant set it was pinned to, and the review suggestion it was chosen knowing
    # (`sandboxReviewSeenAt` marks the choice as `sandboxReviewSeen` does, for the version an update will install:
    # it goes back with the choice too, and a later choice takes it away. It outlived both, so after the update
    # the badge didn't come for a suggestion no kept choice was made knowing: #1107's review, P4-13)
    _SANDBOX_KEYS = ("sandbox", "sandboxPinned", "sandboxReviewSeen", "sandboxReviewSeenAt")

    def _apply_sandbox(self, url: str, settings_before: dict, keys: tuple[str, ...] = _SANDBOX_KEYS) -> bool:
        """A sandbox choice the user has just saved for an installed app, applied now (R17.4).
        Returns whether it was. Where it can't be (a full disk), the app runs as it did
        (install.rewrite_launcher takes the change back, #689's review, P4-B3), a toast says why, and
        the choice goes back with it: the app's settings get back the `keys` they had before the
        Save (`settings_before`; a corrected kind's too, whose default the change was), so App
        Detail and the Sandbox dialog show the sandbox the app runs with, the same Save made again
        makes the change, and the caller writes no Audit entry, a failed change being none (R13.3).
        Where the change couldn't all be put back either (install.NotPutBack), the toast names what
        isn't as it was rather than saying the app runs as it did (P5-2).

        #689's review, P5-3: the choice stayed saved, so App Detail and the dialog showed it as in
        force (Strict and no network, while the app ran with the network), the Audit's row named the
        old launcher's hash as written for it, and a failed Off stayed sandboxed under "Off", which
        AppKata's start never rewrites."""
        e = self._regenerate_launcher(url)      # a folder the app already had keeps where it led; one the Save adds is judged (R17.4)
        if e is None:
            return True
        saved = self._install_settings(url)
        for k in keys:
            if k in settings_before:
                saved[k] = settings_before[k]
            else:
                saved.pop(k, None)
        self._set_install_settings(url, saved)
        name, why = (self._app(url) or {}).get("name", url), str(e) or type(e).__name__
        if isinstance(e, install.NotPutBack):
            one = len(e.left) == 1
            parts = e.left[0] if one else ", ".join(e.left[:-1]) + " and " + e.left[-1]
            self._toast.emit("error", f"Couldn't change the sandbox of {name}: {why}. It couldn't all be put back either: "
                                      f"{parts} {'isn' if one else 'aren'}'t as {'it was' if one else 'they were'}.")
        else:
            self._toast.emit("error", f"Couldn't change the sandbox of {name}, so it runs as it did: {why}")
        return False

    def _heal_launchers_at_startup(self) -> None:
        """The startup pass, on its own thread: remove what a sandbox change or a write stopped
        part-way left beside an app's files and the files its launcher shares with the others
        (install.sweep_left_beside) and beside AppKata's own (selfinstall.sweep_left_beside), each
        app's in a line of the App log, warm the bwrap probe (a 15 s timeout at worst) so the
        first App Detail or Settings → Sandbox on the UI thread finds the answer cached, then give any
        app installed while the system couldn't sandbox its launcher, then make or remove the command
        links whose names have been freed or taken since (:meth:`_refresh_command_links`). Regression
        (round two, R5): the heal pass only probed when something needed healing, so on an ordinary
        start — every launcher in place — the probe still ran on the UI thread, the very thing moving
        it here was for."""
        changed = False
        try:            # what a change or a write stopped part-way left beside an app's files (#689's review, P6-B2)
            install.sweep_left_beside(self.db)
        except Exception:           # never let this block startup
            log.exception("couldn't remove what a stopped change left beside the apps' files")
        try:            # and beside AppKata's own, where the process that wrote it is gone (P7-B3)
            selfinstall.sweep_left_beside(self.db, self.portable().root)
        except Exception:           # nor this
            log.exception("couldn't remove what a stopped write left beside AppKata's own files")
        try:
            sandbox.userns_works()
            # logs an older AppKata kept by name move to their install's id, before the heal pass
            # rewrites the launchers that name them (R14.2.1; review 2, F14)
            applog.adopt_name_logs([(install.app_id_of(json.loads(r["record"] or "{}"), {"name": r["name"]}), r["name"])
                                    for r in self.db.all("SELECT name, record FROM installs")])
            changed = bool(self._heal_launchers())
        except Exception:           # never let this block startup
            log.exception("couldn't regenerate sandbox launchers")
        try:
            changed = self._refresh_command_links() or changed
        except Exception:           # nor this
            log.exception("couldn't refresh the command links")
        if changed:
            self._refresh.emit()

    def _refresh_command_links(self) -> bool:
        """AppKata's start, for every portable app it installed (R4.3.1.3): a command link that wasn't
        made, its name being a command here or its place the user's, is made once both are free, and
        one whose name has since become a command is removed, the record saying why. Every app, run
        sandboxed or not, and whether or not this system can sandbox: the heal pass above reaches only
        a sandboxed app whose launcher isn't today's, which was the only road here (#689's review,
        P1-1). Returns whether any record changed."""
        changed = False
        for row in self.db.all("SELECT url FROM installs"):
            if row["url"] == APPKATA_REPO:         # AppKata itself: its own install makes no command link
                continue
            a = self._app(row["url"])
            if not a or a.get("foreign"):          # not AppKata's to touch
                continue
            try:
                changed = install.refresh_command_link(self.db, a, self._app_options(row["url"])) or changed
            except (install.InstallError, OSError) as e:
                log.warning("couldn't refresh the command link of %s: %s", row["url"], e)
        return changed

    def _heal_launchers(self, actor: str = "system") -> list[str]:
        """Give every installed app that should be sandboxed, but was installed while this system
        couldn't (AppArmor setup pending, or bwrap missing), its launcher now that it can (R17.10) --
        and every app whose launcher is not the one AppKata would write today (one an older AppKata
        wrote before a launcher fix, a hand-edited one, or one written before xdg-dbus-proxy was
        installed) the current text (R17.4; round four, R4-4: a launcher that existed was never looked
        at again). Returns the URLs
        regenerated. Nothing happens until sandboxing actually works here. An app installed outside
        AppKata (foreign, R4.5) is left alone, as setSandbox leaves it. The apps sandboxed for the first
        time are named in a notice and audited, by `actor` (R17.13; review 2, F13: nothing said so).

        A rewrite that can't be written (a full disk) leaves the app as it was (install.rewrite_launcher
        puts it back) and is neither audited nor returned: _regenerate_launcher has logged why, a
        failed operation being no Audit entry (R13.3), and the next start tries again (R17.4).
        #689's review, P6-1: its result was dropped, so a launcher put back was audited as "rewrote
        the launcher of" with the hash of the old one, at every start while the failure lasted.

        Where it couldn't all be put back either (install.NotPutBack) and the launcher it wrote is
        the one left, that launcher is today's text and runs, and the next start finds it current:
        it is audited and returned as a rewrite is, with its hash, and the App log has what isn't as
        it was. #689's review, P7-1: every failure was skipped, so that launcher was one no Audit
        entry named, at that start or any later one."""
        todo, undo, done = [], [], []
        for row in self.db.all("SELECT url, record FROM installs"):
            rec = json.loads(row["record"] or "{}")
            if not rec.get("current"):
                continue
            if row["url"] == APPKATA_REPO:         # never sandboxed: undo a launcher an older AppKata gave it (R3-6)
                if rec.get("launcher"):
                    undo.append(row["url"])
                continue
            a = self._app(row["url"])
            if not a or a.get("foreign"):          # nothing to regenerate from, or not AppKata's to touch
                continue
            r = self._resolved_sandbox(row["url"])
            if not r or sandbox.level_of(r["grants"]) == "off":
                continue
            if not self._launcher_can_start(row["url"], rec):
                continue           # in a folder whose launcher would find no bwrap: it runs Off (R17.4)
            if not install.launcher_is_current(rec, {**a, "sandbox": r["grants"]}, self._app_options(row["url"])):
                todo.append(row["url"])
        for url in undo:
            if self._regenerate_launcher(url) is None:
                log.info("AppKata runs unsandboxed again: removed the launcher an older version gave it")
                done.append(url)
        if not todo or not sandbox.have_tools() or sandbox.support_status()["status"] != "ok":
            return done
        first = []
        for url in todo:
            had, fresh = self._sandbox_state(url)
            before = self._launcher_bytes(url)
            e = self._regenerate_launcher(url)
            if e is not None and not (isinstance(e, install.NotPutBack) and self._launcher_bytes(url) != before):
                continue           # as it was, and logged; no Audit entry (R13.3)
            done.append(url)
            if e is not None:      # the launcher it wrote stays, and runs: audited as written (P7-1)
                log.warning("the launcher written for %s couldn't be put back: it runs as written", url)
            log.info("brought the launcher of %s up to today's text" if had else "sandboxed %s now that this system supports it", url)
            if not had and self._sandbox_state(url)[0]:
                first.append((url, (self._app(url) or {}).get("name", url), fresh))
            elif had:          # an older AppKata's launcher, or a hand-edited one: one entry per app (R17.16, F11)
                r = self._resolved_sandbox(url)
                self._audit(actor, "app", "rewrote the launcher of", (self._app(url) or {}).get("name", url), url,
                            {"by": f"AppKata {APPKATA_VERSION}", "launcher": self._launcher_hash(url),
                             "written for": sandbox.describe(r["template"], self._given(url, r["grants"])) if r else ""})
        self._tell_sandboxed(first, actor)
        return done

    @Slot()
    def setupSandboxSupport(self) -> None:
        """The one-time AppArmor setup behind a single pkexec prompt (R17.10): Settings' Set up… and App
        Detail's Enable…. Asking for it clears a "Not now" given at an install (review 2, F12)."""
        self.setPref("sandboxSetupDeclined", False)
        self._start_held(*self._SETUP, self._run_setup)

    _SETUP = ("the sandbox's setup", "Sandbox support (Setting up…)")       # as _start_held names it

    def _run_setup(self) -> bool:
        """The setup itself, on a worker thread; whether it worked."""
        ok = False
        try:
            sandbox.install_profile()
            self._heal_launchers("you")     # apps installed meanwhile ran Off; sandbox them now
            self._audit("you", "setting", "enabled system sandbox support", "AppArmor", "",
                        {"profile": sandbox.PROFILE_PATH})
            self._toast.emit("info", "Sandbox support is set up. Sandboxed apps will now run contained.")
            ok = True
        except sandbox.SandboxError as e:
            self._toast.emit("error", f"Sandbox setup: {e}")
        finally:                        # whatever ended it (P4-32)
            self.prefsChanged.emit()
            self._refresh.emit()
        return ok

    def _setup_prompt_needed(self, url: str, choice=None) -> bool:
        """Whether installing `url` is the sandbox's first need (R17.10; review 2, F12): a fresh install
        that would run sandboxed, on a system that blocks bwrap until the one-time setup, and no "Not
        now" given at an earlier install."""
        a = self._app(url)
        if not a or a.get("installed") or a.get("foreign") or self._prefs.get("sandboxSetupDeclined"):
            return False
        r = self._resolved_sandbox(url, kind=(choice or {}).get("kind") or None)
        if not r or sandbox.level_of(r["grants"]) == "off":
            return False
        return sandbox.have_tools() and self._sb_support(self._app_options(url).root)["status"] == "setup-needed"

    @Slot("QVariant", bool)
    def answerSandboxSetup(self, info, now: bool) -> None:
        """The first-need prompt's answer (R17.10). "Set up now" runs the setup, then installs, sandboxed
        if it worked. "Not now" installs it to run Off and is remembered, so later installs don't ask;
        Set up… and Enable… still can, and clear it. Either way the Audit says so."""
        info = dict(_plain(info))
        if not now:
            self.setPref("sandboxSetupDeclined", True)
            self._audit("you", "setting", "put off system sandbox support", "AppArmor", info.get("url", ""),
                        {"installing": info.get("name", "")})
            self._install_after_prompt(info)
            return
        self.setPref("sandboxSetupDeclined", False)

        def work():
            self._run_setup()
            self._setupThenInstall.emit(info)
        self._start_held(*self._SETUP, work)

    def _install_after_prompt(self, info) -> None:
        info = dict(_plain(info))
        self._install(info["url"], info.get("version") or "", info.get("choice") or None,
                      info.get("pin", True), info.get("confirmed", False), asked=True)

    @Slot()
    def repairSandboxSupport(self) -> None:
        """Remove AppKata's AppArmor profile where the system now has its own for bwrap (an upgrade to
        Ubuntu 25.04+, status "conflict", R17.10.2): with both loaded bwrap starts for no one."""
        def work():
            try:
                others = sandbox.other_bwrap_profiles()
                sandbox.remove_profile()
                self._heal_launchers("you")     # apps that couldn't start get today's launcher, under the system's profile
                self._audit("you", "setting", "removed AppKata's AppArmor profile", "AppArmor", "",
                            {"profile": sandbox.PROFILE_PATH, "system profile": ", ".join(others)})
                self._toast.emit("info", "Old AppArmor profile removed: sandboxes run under the system's own.")
            except sandbox.SandboxError as e:
                self._toast.emit("error", f"Sandbox repair: {e}")
            finally:                    # whatever ended it (P4-32)
                self.prefsChanged.emit()
                self._refresh.emit()
        self._start_held("the sandbox's repair", "Sandbox support (Repairing…)", work)

    @Slot(str, bool)
    def uninstallSandbox(self, url: str, remove_home: bool) -> None:
        """Uninstall, optionally deleting the app's private sandbox home (R17.14)."""
        self._uninstall(url, False, remove_home=remove_home)

    @Slot(str, str)
    def removeVersion(self, url: str, version: str) -> None:
        a = self._app(url)
        if self._taken(url):
            return
        try:
            install.remove_version(self.db, url, version)
        except install.InUse as e:
            self.inUse.emit({"url": url, "name": a["name"] if a else "", "action": "removeVersion", "version": version,
                             "programs": [os.path.basename(x) for x in e.programs]})
            return
        self._audit("you", "app", "removed a kept version of", a["name"] if a else url, url, {"version": version})
        self.reload()

    @Property("QVariant", notify=prefsChanged)
    def locations(self):
        from appkata_core.platform import OS, apps_dir, command_dir_default
        return {"windows": OS == "windows", "defaultInstallDirEveryone": apps_dir("everyone"),
                "installDirEveryone": install.Portable(scope="everyone", folder_everyone=self._prefs.get("installDirEveryone") or "").root,
                "defaultCommandDir": command_dir_default(), "autostartOn": desktop.autostart_on(),
                "database": self.db.path, "dataDir": self.root, "logDir": applog.log_dir(),
                "logFile": os.path.join(applog.log_dir(), applog.CURRENT), "defaultInstallDir": apps_dir(),
                "installDir": self.portable().root, "home": os.path.expanduser("~"),
                "sandboxDir": sandbox.sandboxes_root(),
                "linksRegistered": desktop.scheme_registered(), "linksEveryone": desktop.scheme_state() == "everyone",
                "autostartFile": desktop.autostart_path()}

    @Property("QVariant", notify=prefsChanged)
    def tokenHosts(self):
        """Settings' rows (R11.1.6): each token's host in its script, as a Source's address has it,
        where its key is in the form it is sent (token_host_shown; the review's pass 8, P8-1)."""
        rows = [{"host": token_host_shown(h), "hint": "••••" + t[-4:] if len(t) > 4 else "••••"} for h, t in self.db.get("tokens", {}).items()]
        return sorted(rows, key=lambda row: row["host"])

    @Slot(str)
    def openFolder(self, path: str) -> None:
        try:
            desktop.open_folder(os.path.dirname(path) if os.path.isfile(path) else path)
        except OSError as e:
            self._toast.emit("error", str(e))

    @Slot(str)
    def openLink(self, url: str) -> None:
        """Open a link in the user's program for it: every link the window opens (an app's page, a README's
        and the notes' links, a Source's page, a guide). The program is started as any AppKata starts, with
        the user's environment (desktop.open_link), which Qt's own `Qt.openUrlExternally` doesn't do (CR1 #1015)."""
        self._open_link(url)

    def _open_link(self, url: str) -> None:
        """The one function by which the backend opens a link, the window's (openLink) and its own. A text that
        is no link as it is written is refused (R1.3), and says so where it was clicked: it opened nothing
        without a word, and a click that does nothing reads as a window that doesn't work (the walk thru of
        Dec 29, decision 12). Each fault is a line, with the label that says what it is about, since a link
        has no field to stand under."""
        faults = desktop.link_faults(url)
        if faults:
            self._toast.emit("error", desktop.link_refusal(faults))
            return
        desktop.open_link(url)

    @Slot(bool)
    def registerLinks(self, on: bool) -> None:
        if not on and desktop.scheme_state() == "everyone":     # all users' (R15.14): not this user's to remove, and Settings' toggle is off for it
            self.prefsChanged.emit()
            return
        # An entry that can't be written (a full disk, or an AppKata at a path no entry can hold: a quote, a line break)
        # is said, as start at login's is, and Settings is told to read again what is registered: the error left the
        # slot, so the switch stayed as it was clicked, on with no handler, and nothing was said. Nothing changed, so
        # the Audit gets no line (PR #1085's review, P1-2).
        try:
            ok = desktop.register_scheme(on)
        except OSError as e:
            log.warning("couldn't %s appkata:// links: %s", "register" if on else "unregister", e)
            self._toast.emit("error", f"appkata:// links not changed: {e.strerror or e}")
            self.prefsChanged.emit()
            return
        self._audit("you", "setting", "registered appkata:// links" if ok else "unregistered appkata:// links", "appkata://")
        self.prefsChanged.emit()

    @Slot(str)
    def exportTo(self, path: str) -> None:
        try:
            data = transfer.export(self.db, self._prefs)
            transfer.write(path, data)
            self._audit("you", "setting", "exported settings to", path, "", {"sources": len(data["sources"]), "trusts": len(data["trusts"])})
            self._toast.emit("info", f"Exported {len(data['sources'])} sources and {len(data['trusts'])} trusts.")
        except OSError as e:
            self._toast.emit("error", f"Export failed: {e}")

    @Slot(str)
    def importFrom(self, path: str) -> None:
        """Import Sources, Trusts and settings from a file (R11.2), then sync. What it writes is
        finished before a quit (R1.7.3; CR1, #863); the sync after it is its own thread's, no more
        held by a quit than any sync, and stopped by one as any sync is: it isn't begun after a quit
        that waited for the import (_stop_syncs; CR1, #911)."""
        def work():
            try:
                data = transfer.read(path)
                res = transfer.apply(self.db, self.http, data)
                # The portable settings the file brings, each held to what its setting takes; one refused is a
                # problem of the import. Each that differs from this computer's is stored and applied as a change
                # in Settings is (_take_prefs); this computer's own stay as they are (R11.2).
                brought, refused = transfer.settings_of(data)
                res["problems"] = res["problems"] + refused
                differ = {k: v for k, v in brought.items() if self._prefs.get(k) != v}
                if differ:
                    self._take_prefs(differ)
                self._audit("you", "setting", "imported settings from", path, "",
                            {"sources": res["sources"], "trusts": res["trusts"], "skipped": res["skipped"], "problems": len(res["problems"])})
                for p in res["problems"]:
                    log.warning("import: %s", p)
                msg = f"Imported {res['sources']} sources and {res['trusts']} trusts" + (f"; {res['skipped']} already here" if res["skipped"] else "")
                self._toast.emit("error" if res["problems"] else "info", msg + (f"; {len(res['problems'])} problems (see the app log)" if res["problems"] else "."))
            except (OSError, ValueError) as e:
                self._toast.emit("error", f"Import failed: {e}")
                self._refresh.emit()
                return
            except Exception as e:      # noqa: BLE001
                # Anything else, a database error among them (the Audit's entry, a table of the import's): the
                # import ends as one that failed, with its traceback in the App log, as an entry of the file that
                # raises is a problem of the import (transfer._couldnt). It ended the thread with nothing said, no
                # refresh and no sync (#1079's review, pass 2, P2-3).
                log.error("import failed", exc_info=e)
                self._toast.emit("error", f"Import failed: {type(e).__name__}: {install.one_line(str(e))[:200]} (see the app log)")
                self._refresh.emit()
                return
            self._refresh.emit()
            progress = sync.Progress()
            with self._closing_lock:
                if self._syncs_stopped:
                    log.info("the import's sync isn't begun: a quit stops every sync")
                    return
                self._import_syncs.append(progress)
            threading.Thread(target=synced, args=(progress,), daemon=True, name="import-sync").start()

        def synced(progress):
            try:
                sync.sync_all(self.db, self.http, progress)
            except (OSError, ValueError) as e:
                self._toast.emit("error", f"Import failed: {e}")
            finally:
                with self._closing_lock:
                    self._import_syncs.remove(progress)
            self._refresh.emit()
        if not self._start_held("the import", "Import (Importing…)", work):
            self._toast.emit("info", self._refused_says("Import not started", "import"))

    # ---------------------------------------------------------------- audit, explore, log
    @Slot(int, str, str, result="QVariant")
    def auditPage(self, before: int, kind: str, text: str):
        """R13.4: pages of 100, newest first, loaded as the list scrolls."""
        out = []
        for r in audit.page(self.db, before, 100, kind, text):
            try:
                d = json.loads(r["detail"]) if r["detail"] else {}
            except ValueError:
                d = {"note": r["detail"]}
            out.append({**r, "details": [[k, v if isinstance(v, str) else json.dumps(v)] for k, v in (d or {}).items()
                                          if v is not None and v != [] and v != ""]})
        return out

    @Property(int, notify=auditChanged)
    def auditCount(self):
        return audit.count(self.db)

    @Property("QVariant", notify=changed)
    def exploreServices(self):
        """Explore's picker: the forges, ngit, and on Linux Flathub and the distribution (R7.7.1, R16.2.3)."""
        out = [{"key": k, "label": v, "enabled": True, "tip": ""} for k, v in explore.SERVICES]
        if self.ch.enabled:
            out.append({"key": "flathub", "label": "Flathub", "enabled": True, "tip": ""})
            ok = self.ch.catalog_available()
            out.append({"key": "distro", "label": self.ch.distro or "Distribution", "enabled": ok,
                        "tip": "" if ok else "No AppStream catalog on this computer"})
        return out

    @Slot(str, str)
    def explore(self, service: str, q: str) -> None:
        def work():
            if service in ("flathub", "distro"):
                res = self.ch.explore(self.http, service, q)
            else:
                res = explore.search(self.http, service, q, self._prefs.get("relays") or None)
            mine = {s["url"] for s in self.db.all("SELECT url FROM sources")}
            listed = {r["url"] for r in self.db.all("SELECT DISTINCT url FROM reviews")}
            for m in res["matches"]:
                n = urls.try_normalize(m["url"]) if m["url"] else None
                m["isSource"] = n in mine
                m["listed"] = n in listed
            self.exploreResults.emit({"service": service, "q": q, **res})
        threading.Thread(target=work, daemon=True).start()

    @Slot()
    def showAppLog(self) -> None:
        """R14.5: both log files, joined into a temp file, opened in the text editor."""
        log.info("showing the app log")
        try:
            applog.open_in_editor(applog.combined())
        except OSError as e:
            self._toast.emit("error", f"App log not opened: {e}")

    # ---------------------------------------------------------------- tour hooks
    @Slot(bool)
    def demoSelfUpdated(self, on: bool) -> None:
        if getattr(self, "_demo_self_updated", False) != on:
            self._demo_self_updated = on
            self.reload()

    @Slot(str)
    def demoMsvcrt(self, url: str) -> None:
        """The tour: show an app as needing the Visual C++ run-time, which is missing (R15.18)."""
        want = {url} if url else set()
        if getattr(self, "_demo_msvcrt", set()) != want:
            self._demo_msvcrt = want
            self.reload()

    @Slot(str)
    def demoSandbox(self, mode: str) -> None:
        """The tour: force a sandbox state the offscreen run can't show for real — "x11" (the session
        warning), "setup" (AppArmor setup needed), "ok" (a working system, no warning: every other
        screen, so none shows the machine running the tour), or "" (none)."""
        if getattr(self, "_demo_sandbox", "") != mode:
            self._demo_sandbox = mode
            self._provide_opening += 1          # what this machine's bus said, or will, stays off its screens
            self._show_password_service_note("")
            self.reload()               # the Apps list's R17.12 rule asks _runs_sandboxed too
            self.prefsChanged.emit()
            self.changed.emit()

    @Slot()
    def demoClearBusy(self) -> None:
        if self._busy:
            self._busy.clear()
            self.busyChanged.emit()

    @Slot(str, "QVariant")
    def demoBusy(self, url: str, value) -> None:
        if value:
            self._busy[url] = dict(_plain(value))
        else:
            self._busy.pop(url, None)
        self.busyChanged.emit()


def _channel_check(rec: dict) -> tuple[str, str]:
    """(chip, tooltip) for a copy from a package channel, from its install record (R16.3.6):
    Verified with who signed it, or Unverified with where the copy is from."""
    if rec.get("verified") == "signed":
        return "signed", "Signed by " + (rec.get("signer") or "its repository")
    if rec.get("channel") == "flatpak":
        if rec.get("remote"):
            return "unverified", f"No key checked this copy: flatpak doesn't check its remote, {rec['remote']}, against one"
        return "unverified", "Its remote isn't known, so no key is known to have checked this copy"
    if rec.get("repository"):
        return "unverified", f"No key checked this package: it is from {rec['repository']}, which isn't checked against one"
    version = f" ({rec['pkgVersion']})" if rec.get("pkgVersion") else ""
    return "unverified", f"No repository offers the installed version{version}, so no repository's key is known to have checked it"


def _release_of(releases: list[dict], asset: dict) -> dict:
    """The release that `asset`, a file as the catalog offers it, is a file of; {} when none is."""
    return next((r for r in releases if any(x.get("name") == asset.get("name") and x.get("url") == asset.get("url")
                                            for x in r.get("assets") or [])), {})


def _same_digest(theirs: str, mine: str) -> bool:
    """A SHA-256 or a Flatpak commit from a review's Details is this one (R10.3.4): the same 64
    hexadecimal digits, all of them. A shortened one ("3c1f…9e07", a digest's first digits) is no
    match, whatever it starts and ends with: a file that shares that much of a digest is made in
    minutes, and the pill says a reviewer had this very file (CR1, #466)."""
    theirs, mine = (theirs or "").strip().lower().removeprefix("sha256:"), (mine or "").strip().lower().removeprefix("sha256:")
    return bool(re.fullmatch(r"[0-9a-f]{64}", theirs)) and theirs == mine


def _filter_fault(given: dict, kept: str = "") -> str:
    """Why Source settings as a dialog gives them aren't kept, or "": their download filter isn't
    valid RE2 syntax (R2.6.4). The dialog's Save is off for such a filter (R2.6.7), but it follows a
    preview made a moment after the last key; what is kept is checked here, whatever was sent. Kept,
    one stopped every reload and every later start (CR1 #479).

    kept: the filter the Source already has. The dialog opens on it and sends it back with every
    Save, so while it is one RE2 had no memory to read, no other setting of the Source could be
    saved without clearing it (PR #815's review, P2-3). That one stays as it is, and the rest is
    kept; a new filter that wasn't read isn't kept, and the reason says the restart."""
    from appkata_core.assets import NO_MEMORY, filter_fault
    rx = given.get("assetFilter") or ""
    why = filter_fault(rx)
    if why == NO_MEMORY:
        return "" if rx == kept else f"the download filter wasn't read ({why})"
    return f"the download filter isn't valid RE2 syntax ({why})" if why else ""


def _clean_source_settings(st: dict, track_default: bool = False) -> dict:
    """Source settings as stored (R2.6): the download filter is kept per platform; Track
    only only when it differs from what applies anyway."""
    from appkata_core.platform import OS, arch
    out = {k: v for k, v in st.items() if k not in ("assetFilter", "trackOnly")}
    if "trackOnly" in st:
        out["track_only"] = bool(st["trackOnly"])
    if "assetFilter" in st:
        filters = dict(out.get("asset_filters") or {})
        filters[f"{OS}-{arch()}"] = st["assetFilter"] or ""
        out["asset_filters"] = {k: v for k, v in filters.items() if v}
        out.pop("asset_filter", None)
    if out.get("prereleases") is None:
        out.pop("prereleases", None)
    if not out.get("forge"):
        out.pop("forge", None)
    if "track_only" in out and bool(out["track_only"]) == track_default:
        out.pop("track_only", None)
    if not out.get("asset_filters"):
        out.pop("asset_filters", None)
    for k in ("flatpak", "package"):          # the user's own channel links (R16.1.3)
        if k in out and not str(out[k] or "").strip():
            out.pop(k)
        elif k in out:
            out[k] = " ".join(str(out[k]).split())
    return out
