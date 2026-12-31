"""The settings (R11.1) as they are kept: one file next to the database, read at a start and written at each change.
Which settings there are, and what each one's value may be, is the table's (`appkata_core.settings`)."""

from __future__ import annotations

import json
import logging
import os

from appkata_core import settings
from appkata_core.platform import data_dir

log = logging.getLogger("appkata.prefs")

DEFAULTS = settings.defaults()


def _path() -> str:
    return os.path.join(data_dir(), "gui.json")


def load(say: bool = True) -> dict:
    """Every setting, each as the settings file has it where its value passes the table's check, else at its default.

    The file is written by AppKata, and by hand, and held what an import brought: a value was taken as it came, so
    one of the wrong kind or out of its range ended the start where it was used (#1079's review, P1-3). Each one
    refused is a line of the App log that names its setting, and so is a file that can't be read or holds no
    object, which was an error of the start where it held a list. `say=False` for a read that comes before
    another of the same start (app.main's, for the App log's level): the lines are the later one's."""
    found = settings.defaults()
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:           # a first start
        return found
    except (OSError, ValueError) as e:
        if say:
            log.warning("settings file not read (%s: %s): every setting is at its default", type(e).__name__, e)
        return found
    if not isinstance(data, dict):
        if say:
            log.warning("settings file holds no object: every setting is at its default")
        return found
    for name, value in data.items():
        if name in settings.SETTINGS:
            found[name], fault = settings.checked(name, value)
            if fault and say:
                log.warning("settings file: %s %s; it's at its default", name, fault)
    return found


def save(prefs: dict) -> None:
    """Write the settings file, whole. A save that fails is a line of the App log: the change holds for the process
    that runs and is gone at its end, and nothing said so (#1079's review, P1-1)."""
    p = _path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(prefs, f, indent=1)
        os.replace(tmp, p)
    except OSError as e:
        log.warning("settings not saved (%s): a change holds only until the next start", e)
