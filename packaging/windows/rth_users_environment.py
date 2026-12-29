"""PyInstaller runtime hook, the first to run (appkata.spec: a spec's own hooks run before
PyInstaller's): what the user's environment holds under the names the build's start is about to
write, kept for the apps AppKata starts.

PyInstaller's PySide6 hook assigns `QT_PLUGIN_PATH` and `QML2_IMPORT_PATH` outright, into AppKata's
own folder, before any of AppKata's code runs, and `PYSIDE6_OPTION_PYTHON_ENUM` is the build's too.
A user who had set one of them had it gone by then, and an app opened from AppKata got none of it,
where the Start menu gives it the user's (PR #1018's review, P1-6). So this records them as the
AppImage's AppRun records what it sets: `APPKATA_SET` names what the start writes, and
`APPKATA_WAS_<name>` keeps what was there, which `appkata_core.platform.child_env` gives back.
An AppKata started with an AppKata's whole environment has both already, and keeps them.

The standard library alone: nothing of AppKata's is imported this early."""
import os

NAMES = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "PYSIDE6_OPTION_PYTHON_ENUM")


def record(env) -> None:
    if "APPKATA_SET" in env:
        return
    for name in NAMES:
        if name in env:
            env["APPKATA_WAS_" + name] = env[name]
    env["APPKATA_SET"] = " ".join(NAMES)


record(os.environ)
