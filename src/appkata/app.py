"""Application startup: window, tray icon (R1.7) and the screenshot tour."""

from __future__ import annotations

import argparse
import os
import signal
import sys

from appkata_core import __version__

QML_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qml")


def parser() -> argparse.ArgumentParser:
    from appkata_core.install import SETUP_STOPPED
    ap = argparse.ArgumentParser(prog="appkata", description="AppKata: a FOSS app store built on git.")
    ap.add_argument("--data-dir", help="use this folder for the database and caches (tests and demos)")
    ap.add_argument("--theme", choices=["system", "dark", "light"], help="override the saved theme for this run")
    ap.add_argument("--tray", action="store_true", help="start in the tray without opening the window")
    ap.add_argument("--tour", metavar="DIR", help="save screenshots of each screen to DIR and exit")
    ap.add_argument("--tour-only", default="", metavar="NAMES", help="with --tour: only these screens (comma-separated)")
    ap.add_argument("--install-self", action="store_true",
                    help="install this AppImage into the install folder and the app menu, then exit (R2.11.3.1)")
    ap.add_argument("--setup-stopped", choices=sorted(SETUP_STOPPED), metavar="WHY",
                    help="say why AppKata's own setup installed nothing: the setup starts AppKata with it (R2.11.5)")
    ap.add_argument("--after-update", action="store_true",
                    help="open no window if Quit was confirmed while AppKata's own setup ran: the setup starts AppKata with it (R2.11.5)")
    ap.add_argument("--version", action="version", version=f"appkata {__version__}")
    ap.add_argument("link", nargs="?", default="", help="an appkata://add/<url> link (R11.3)")
    return ap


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
    (setup_stopped_unheard; #845's review, P3-1; CR1, #889)."""
    if msg.get("setupStopped"):
        if not backend.quit_asked():
            show_window()
        backend.setupStopped(str(msg["setupStopped"]))
    elif backend.says_quitting():
        show_window()
    elif msg.get("link"):
        show_window("sources")
        open_link(msg["link"])
    elif not msg.get("tray"):
        show_window()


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
    from appkata_core.install import SETUP_STOPPED
    from appkata_core.platform import data_dir
    from .backend import keep_setup_note
    os.makedirs(data_dir(), exist_ok=True)
    kept = keep_setup_note(DB(os.path.join(data_dir(), "appkata.db")), SETUP_STOPPED[why])
    logging.getLogger("appkata").warning("AppKata's setup installed nothing: %s. %s: %s", why,
                                         "The AppKata that is open didn't answer" if running else "No AppKata is open",
                                         "it is said at the next start" if kept else "AppKata has no record to keep it in")
    return 0


def starts_that_never_ended() -> None:
    """What an earlier start left that didn't end by itself and was ended at its deadline
    (single.last_resort), or from outside while it was at its hand-over: the App log says where it
    was, and the reason AppKata's own setup gave it is kept in AppKata's record for the window to
    say when it next opens, as setup_stopped_unheard keeps it. That start could do neither: nothing
    of Python's ran in it any more (CR1, #932)."""
    import logging
    from appkata_core.install import SETUP_STOPPED
    from .single import ended_starts
    log = logging.getLogger("appkata")
    for why, where in ended_starts():
        log.warning("a start of AppKata didn't end by itself: %s", where or "it was ended from outside, at its hand-over")
        if why in SETUP_STOPPED:
            from appkata_core.db import DB
            from appkata_core.platform import data_dir
            from .backend import keep_setup_note
            kept = keep_setup_note(DB(os.path.join(data_dir(), "appkata.db")), SETUP_STOPPED[why])
            log.warning("AppKata's setup installed nothing: %s. The start that came to say so didn't end by itself: %s", why,
                        "it is said when the window next opens" if kept else "AppKata has no record to keep it in")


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
    backend.notify.connect(lambda title, text: tray.showMessage(title, text, icon))
    tray.messageClicked.connect(lambda: show_window("apps"))
    tray.show()
    # a Quit that waits for an install closes the window and the tray icon with it: the icon stayed, with
    # its Open AppKata, on an AppKata that takes nothing on and is about to go (R1.7.3; #845's review, U01-1)
    backend.hideWindow.connect(tray.hide)
    backend.showWindow.connect(tray.show)       # ...and is back when that Quit is cancelled (Keep AppKata open; CR1, #883)
    return tray


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt" and sys.stdout is None:      # the windowed appkata.exe: print to the console it was started from
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w")
            sys.stderr = open("CONOUT$", "w")
    ap = parser()
    a, qt_args = ap.parse_known_args(argv)
    if a.data_dir:
        os.environ["APPKATA_DATA"] = os.path.abspath(a.data_dir)

    if a.install_self:          # before the one-AppKata hand-off (R1.9): it never reaches a running AppKata
        return install_self()

    if a.tour:
        if os.name != "nt":
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")

    from PySide6.QtCore import QMetaObject, Q_ARG, QTimer, QUrl
    from PySide6.QtGui import QIcon
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from PySide6 import QtQuick  # noqa: F401  (registers QQuickWindow for rootObjects())

    from .backend import Backend
    from appkata_core import applog
    import logging
    applog.setup()
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    qtlog = logging.getLogger("appkata.qt")
    levels = {QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.INFO, QtMsgType.QtWarningMsg: logging.WARNING,
              QtMsgType.QtCriticalMsg: logging.ERROR, QtMsgType.QtFatalMsg: logging.CRITICAL}

    def qt_messages(mode, context, message):        # Qt and QML warnings go to the App log (R14.2)
        if message.startswith("qt.qpa"):
            return
        qtlog.log(levels.get(mode, logging.INFO), "%s", message)
        if mode != QtMsgType.QtDebugMsg:
            print(message, file=sys.stderr)
    qInstallMessageHandler(qt_messages)

    if os.name == "nt":
        import ctypes
        from appkata_core.platform import quiet_subprocesses, use_system_certificates
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AppKata.AppKata")    # R15.14
        quiet_subprocesses()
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
        from .single import TAKEN, hand_over, last_resort, listen
        starts_that_never_ended()
        # No start stays for good with no window: whatever holds this one before it is the first
        # AppKata or has ended, the start ends at a deadline of its own (CR1, #932).
        with last_resort(a.setup_stopped or ""):
            handed = hand_over({"link": link, "tray": bool(a.tray), "setupStopped": a.setup_stopped or ""})
            if handed == TAKEN:
                return 0
            # The setup's own start, and no AppKata that took its reason: none is running, or one is and gave no
            # answer (it is in its last moments, or held). Kept for the next start either way (R2.11.5; U07-2).
            if a.setup_stopped:
                return setup_stopped_unheard(a.setup_stopped, running=bool(handed))
            if handed:              # an AppKata is there and didn't answer: no second one beside it (R1.9)
                logging.getLogger("appkata").warning("an AppKata is running and didn't answer this start: not opening a second one")
                return 0
        server = listen()

    backend = Backend(heal=not a.tour)
    engine = QQmlApplicationEngine()
    ctx = engine.rootContext()
    ctx.setContextProperty("backend", backend)
    ctx.setContextProperty("appVersion", __version__)
    ctx.setContextProperty("themeOverride", a.theme or "")
    ctx.setContextProperty("tourMode", bool(a.tour))
    ctx.setContextProperty("platformOs", sys.platform)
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
    if server is not None:
        server.received.connect(lambda msg: from_other(msg, backend, show_window, open_link))     # a second start (R1.9)
    return app.exec()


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
