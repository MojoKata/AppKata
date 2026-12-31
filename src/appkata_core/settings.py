"""The settings (R11.1), in one table: each with its default, its kind and range, and whether it is portable or
this computer's own (R11.2).

Every road a setting's value takes goes through `checked`: a start's read of the settings file (`prefs.load`), a
change in Settings (`Backend.setPref`) and an import (`from_file`). A value was held to nothing on any of them: the
settings file kept whatever was written into it, and an import wrote a file's settings into it as they came, so
`"syncHours": "abc"` in an export someone sent, or 1000, which is more than a timer of Qt's takes, ended every later
start where the timer is set (#1079's review, P1-3).

And each setting is sorted once, as portable or this computer's own: an export holds the portable ones and an
import takes only those (`PORTABLE`, `OWN`). The second kind was a list of two in `transfer`, the review file's path
and the App log's level, while the install folders, the command links folder and the two answers given about this
computer's setup went into every export, and an import stored them over this computer's own (P1-5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import applog
from .platform import command_dir_default

# a setting's kinds: what `checked` holds a value to
BOOL, BOOL_OR_NONE, CHOICE, NUMBER, TEXT, RELAYS = "bool", "bool or none", "choice", "number", "text", "relays"
# A relay's address, whole: ws:// or wss://, then no white space to its end. The one place the rule is written:
# Settings' "+" asks it of the table (`relay_of`, by `Backend.isRelay` and `addRelay`).
RELAY = re.compile(r"wss?://\S+")


@dataclass(frozen=True)
class Setting:
    name: str
    default: object
    kind: str
    choices: tuple = ()             # a CHOICE's values
    low: int = 0                    # a NUMBER's range, both ends in it
    high: int = 0
    own: bool = False               # this computer's own: in no export, and taken from no file (R11.2)

    def take(self, value) -> tuple[object, str]:
        """`value` as it is stored and "", or the default and what is wrong with the value, as the end of a
        sentence that starts with the setting's name. A whole number written as 6.0 is stored as 6: a number from
        QML may come as either."""
        if self.kind == BOOL and isinstance(value, bool):
            return value, ""
        if self.kind == BOOL:
            return self.default, "isn't true or false"
        if self.kind == BOOL_OR_NONE:
            return (value, "") if value is None or isinstance(value, bool) else (self.default, "isn't true, false or null")
        if self.kind in (CHOICE, NUMBER):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            whole = isinstance(value, int) and not isinstance(value, bool)
            if self.kind == NUMBER:
                return (value, "") if whole and self.low <= value <= self.high else (
                    self.default, f"isn't a whole number from {self.low} to {self.high}")
            # (a choice is text or a whole number, so True is never the choice 1, nor a list a choice at all)
            if (whole or isinstance(value, str)) and value in self.choices:
                return value, ""
            return self.default, "isn't one of " + ", ".join(str(choice) for choice in self.choices)
        if self.kind == TEXT:
            return (value, "") if isinstance(value, str) else (self.default, "isn't text")
        if self.kind == RELAYS:
            if isinstance(value, list) and all(isinstance(relay, str) and RELAY.fullmatch(relay) for relay in value):
                return list(value), ""
            return list(self.default), "isn't a list of relay addresses (each ws:// or wss://)"
        raise ValueError(f"{self.name}: no such kind of setting as {self.kind}")


def _bool(name: str, default: bool, own: bool = False) -> Setting:
    return Setting(name, default, BOOL, own=own)


def _choice(name: str, *choices, own: bool = False) -> Setting:
    """A setting with Settings' choices for it, the first the default."""
    return Setting(name, choices[0], CHOICE, choices=choices, own=own)


def _text(name: str, default: str = "", own: bool = False) -> Setting:
    return Setting(name, default, TEXT, own=own)


# Every setting there is, once. This computer's own (`own=True`) are a place on this computer (a file's or a
# folder's path, which names its account), an answer given about this computer's setup (a setup declined here), and
# the App log's level, chosen to look into this AppKata (R14.6). The rest are choices of how AppKata behaves, which
# hold on any computer.
TABLE = (
    _choice("theme", "system", "dark", "light"),
    _bool("trustPanelOpen", True),
    _choice("sort", "trust", "rating", "recent", "name"),
    _text("reviewPath", own=True),
    _bool("autoCommit", False),
    _bool("autoPush", False),
    # Settings' choices (R11.1.3), in hours, 0 for Off. The timer takes them in milliseconds as a 32-bit number,
    # which is 596 hours at most.
    Setting("syncHours", 6, CHOICE, choices=(0, 1, 6, 24)),
    _bool("notifications", True),
    _bool("startInTray", False),
    Setting("minAgeDefault", 0, NUMBER, low=0, high=365),       # days, as Settings' field takes them
    _bool("prereleases", False),
    _text("installDir", own=True),
    _bool("appMenu", True),
    _bool("stableName", True),
    _bool("commandLinks", True),
    _text("commandDir", command_dir_default(), own=True),
    Setting("keepVersions", 2, NUMBER, low=0, high=20),         # per app, as Settings' field takes them
    _choice("installFor", "me", "everyone"),
    _text("installDirEveryone", own=True),
    Setting("includeDetails", None, BOOL_OR_NONE),              # None until the review dialog's box is first set
    _bool("selfInstallDeclined", False, own=True),
    _choice("appLogLevel", applog.INFO, applog.DEBUG, own=True),
    _choice("sandboxGuiDefault", "strict", "standard", "off"),
    _choice("sandboxCliDefault", "cli-tool", "strict", "off"),
    _bool("followReviewerSandbox", True),
    _bool("sandboxReviewBadge", True),
    _bool("sandboxSetupDeclined", False, own=True),
    Setting("relays", ("wss://relay.ngit.dev", "wss://gitnostr.com", "wss://nos.lol", "wss://relay.damus.io"), RELAYS),
)
SETTINGS = {setting.name: setting for setting in TABLE}
OWN = frozenset(name for name, setting in SETTINGS.items() if setting.own)
PORTABLE = frozenset(SETTINGS) - OWN


def defaults() -> dict:
    """Every setting at its default: a dict of the caller's own, its lists too."""
    return {name: list(setting.default) if setting.kind == RELAYS else setting.default for name, setting in SETTINGS.items()}


def checked(name: str, value) -> tuple[object, str]:
    """`value` as the setting `name` stores it and "", or the setting's default and what is wrong: with the value,
    as the end of a sentence that starts with the setting's name, or that there is no such setting."""
    setting = SETTINGS.get(name)
    if setting is None:
        return None, "is no setting"
    return setting.take(value)


def relay_of(typed) -> str:
    """The relay address in what was typed into Settings' field, without the white space around it, or "" where
    that is no address a list of relays takes.

    Settings' "+" had a pattern of its own, in QML: anchored at its start only, where the table holds an address
    whole, so text with white space inside (two addresses pasted, a no-break space) enabled the button, and the
    click's list was refused and the field emptied (#1079's review, pass 2, P2-1). A second pattern anchored at
    both ends would still be a second rule, and in another language: U+0085 is white space to Python's `\\S` and
    none to JavaScript's. So the button and its click both ask here."""
    if not isinstance(typed, str):
        return ""
    address = typed.strip()
    return "" if SETTINGS["relays"].take([address])[1] else address


def from_file(found) -> tuple[dict, list[str]]:
    """The settings an import takes from a file's `settings`, and the problems of the rest (R11.2).

    Taken: each portable setting whose value passes its check, as it is stored. A portable one that doesn't is a
    problem that names it, and never the value, which is someone else's text of any length. One that is this
    computer's own, or no setting at all (another version's), is left out with nothing said, as it always was.
    A `settings` that is no object is a problem too, as a list of the file that is no list is (`transfer._entries`):
    it raised at `.items()`, which ended the import's thread with nothing said after its Sources and Trusts were in."""
    if found is None:
        return {}, []
    if not isinstance(found, dict):
        return {}, ["the file's settings aren't an object: none of them is read"]
    taken, problems = {}, []
    for name, value in found.items():
        if name in PORTABLE:
            value, fault = SETTINGS[name].take(value)
            if fault:
                problems.append(f"the setting {name} {fault}; it's left as it is")
            else:
                taken[name] = value
    return taken, problems
