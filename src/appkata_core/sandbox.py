"""App sandboxing on Linux (R17).

Limits the harm a portable app or AppImage can do once installed, using **bubblewrap** (`bwrap`) and
**xdg-dbus-proxy** — no root, no daemon, no setuid helper of AppKata's own. This module holds:

- the **grant-set** model and the seven built-in **templates** (R17.2, R17.3);
- resolving several Trusts' reviews and the user's choice into one grant set, least-privilege
  (R17.3.2, validated as `scripts/sandbox/merge.py`);
- **AppArmor** detection and the one-time pkexec setup where the kernel restricts unprivileged user
  namespaces (R17.10);
- generating the per-app **launcher** `~/bin/apps/<app>/run` with the resolved grants baked in, the
  filtered **D-Bus proxy**, the `.flatpak-info` **identity** marker, and sandboxed AppImage
  extraction (R17.4–R17.9).

The launcher/proxy shape matches A1.2.3 and the commands validated by
`scripts/sandbox/field-test.sh`.
"""

from __future__ import annotations

import hashlib
import fnmatch
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
import unicodedata
from typing import NamedTuple

from .platform import OS, child_env, data_dir

log = logging.getLogger("appkata.sandbox")

# -------------------------------------------------------------------------- grant-set model (R17.2)

LEVELS = ["off", "standard", "strict"]          # strictness order; "off" is least restrictive
LEVEL_LABELS = {"off": "Off", "standard": "Standard", "strict": "Strict"}

# desktop-services capabilities (R17.5.1) and devices (R17.2.1), for the UI and the proxy mapping
CAP_LABELS = {"notifications": "Notifications", "inhibit": "Screensaver inhibit", "tray": "Tray icon",
              "mpris": "Media keys", "secrets": "Secrets (use)", "secrets-provide": "Secrets (provide)"}
DEVICE_LABELS = {"camera": "Camera", "x11": "X11 apps (XWayland)"}
SOUND_LABELS = {"play": "Play sound", "record": "Record sound"}


def stricter(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


# The app's own MPRIS name (R17.5.1): one bus name below org.mpris.MediaPlayer2, which is where a
# media player is found (`org.mpris.MediaPlayer2.vlc`), or, with a `.*` suffix, that name and every
# name below it (`org.mpris.MediaPlayer2.chromium.*`, for an app that takes a name per instance).
# Never the prefix itself with `.*`, which is every player's name. Each element as xdg-dbus-proxy
# takes one (it exits on a name it refuses, and the app then has no bus): no leading digit.
_MPRIS_NAME = re.compile(r"org\.mpris\.MediaPlayer2(\.[A-Za-z_-][A-Za-z0-9_-]*)+(\.\*)?")


def mpris_name(value) -> str | None:
    """`value` as an app's own MPRIS name, or None when it isn't one."""
    ok = isinstance(value, str) and len(value) <= 255 and _MPRIS_NAME.fullmatch(value)
    return value if ok else None


def blank_grants(level: str = "standard") -> dict:
    return dict(level=level, folders={}, network=False, ports=None, sound=set(),
                devices=set(), caps=set(), mpris_name=None, exec_deny=True, write_app=False)


def normalize(gs: dict) -> dict:
    """A grant set with every key present and the set-valued ones as real sets (JSON gives lists).

    Strict means what R17.2's table says -- a private home only, no network, no bus and so no desktop
    services, the install folder read-only -- so at that level the grants that would widen it are
    dropped here, where every reader of a grant set passes: the launcher, the chips, the badge
    comparisons and the identity marker then agree. (Round three, R3-2: a review saying `Sandbox:
    strict` with a `Sandbox folders` line, or a Strict set customized in the dialog, had the folder
    and the sound sockets bound while the chips also showed a network the launcher never gave.)
    The X11 device grant stays: it is about the display, which every level has."""
    out = blank_grants(gs.get("level", "standard"))
    strict = out["level"] == "strict"
    out["folders"] = {} if strict else _folders(gs.get("folders"))
    out["network"] = False if strict else bool(gs.get("network", False))
    out["ports"] = None if strict else gs.get("ports")
    out["sound"] = set() if strict else set(gs.get("sound") or [])
    out["devices"] = set(gs.get("devices") or []) & ({"x11"} if strict else set(gs.get("devices") or []))
    out["caps"] = set() if strict else set(gs.get("caps") or [])
    # the one MPRIS name Media keys may own, where a review named it; a name is no capability, so
    # without Media keys the set has none
    out["mpris_name"] = mpris_name(gs.get("mpris_name")) if "mpris" in out["caps"] else None
    out["exec_deny"] = bool(gs.get("exec_deny", True))
    out["write_app"] = False if strict else bool(gs.get("write_app", False))      # writable app folder (R17.7.1)
    return out


# A control character in a folder's path (R17.3.1; CR1.5-26): a NUL, a line break, an escape. No
# folder a person names has one, and a NUL is no path at all: os.path.realpath() raised ValueError
# on it in every check, so one line of a review, `Sandbox folders: +~/a<NUL>b`, broke the install
# card and the install of every app the review covers. Such a path is refused, whoever asks, and
# is kept and shown with UNSHOWN where each such character was, so nothing that reads a grant set
# (a chip, the Audit, the launcher's note, the database) meets one; a path with UNSHOWN in it is
# that refused path, read again.
UNSHOWN = "\ufffd"
CONTROL = "not a full path (it has a control character in it, shown as \ufffd)"


def _shown(path: str) -> str:
    """`path` with UNSHOWN where each control character was (Unicode's category Cc)."""
    return "".join(UNSHOWN if unicodedata.category(c) == "Cc" else c for c in path)


def folder_path(path: str) -> str:
    """A folder grant's path as it is kept, shown and mounted (R17.3.1): written from `~` where it
    is in the home and from `/` elsewhere, with no doubled slash, no `.` step and no slash at its
    end, each of which names the same folder to the kernel whatever on the way is a link. A grant
    set's folders are named so wherever one is read (:func:`normalize`), so the chip, the Audit's
    phrase, the review badge and the launcher's mount say one string for one folder, and a folder
    written two ways is one grant. CR1.5-16: a folder was kept and shown as it was written and
    judged and mounted by where it leads, so a review's `~/Documents/../.config/google-chrome/Default`
    read as a folder of Documents. A `..` can't be taken out by its text (after a link it leads
    elsewhere than the text says), so a path with one is refused, whoever asks
    (:func:`protected_folder`), and like any path refused for how it is written, and `$cwd`, it
    stays as it is written, but a control character in it, which is shown as UNSHOWN (CR1.5-26)."""
    path = _shown(path)
    full = os.path.expanduser(path)
    if path == "$cwd" or UNSHOWN in path or os.sep != "/" or not os.path.isabs(full) or ".." in full.split(os.sep):
        return path                     # (a system with another separator has no sandbox, R17.1)
    full = os.sep + os.path.normpath(full).lstrip(os.sep)
    home = os.path.expanduser("~")
    home = os.sep + os.path.normpath(home).lstrip(os.sep) if os.path.isabs(home) else ""
    if home not in ("", os.sep) and (full == home or full.startswith(home + os.sep)):
        return "~" + full[len(home):]
    return full


def _folders(folders: dict | None) -> dict:
    """A grant set's folders, each under its one name (:func:`folder_path`); of a folder written
    two ways with two modes, the read-only one."""
    out: dict = {}
    for path, mode in (folders or {}).items():
        p = folder_path(path)
        out[p] = "ro" if "ro" in (mode, out.get(p)) else mode
    return out


def to_json(gs: dict) -> dict:
    """A grant set with sets turned into sorted lists, for storing in the install record."""
    gs = normalize(gs)
    return dict(level=gs["level"], folders=gs["folders"], network=gs["network"], ports=gs["ports"],
                sound=sorted(gs["sound"]), devices=sorted(gs["devices"]), caps=sorted(gs["caps"]),
                mpris_name=gs["mpris_name"], exec_deny=gs["exec_deny"], write_app=gs["write_app"])


# -------------------------------------------------------------------------- templates (R17.3)

# Each built-in template, as a normalized grant set. folders: {path: "ro"|"rw"}; the actual folder a
# template like offline-editor or developer binds is supplied by the user/review as an override (R17.3.1).
# devices "x11": on a Wayland session, also give XWayland, for apps that can't use Wayland (R17.9) — on
# by default so ordinary apps open; turning it off keeps the app off X11 entirely there.
TEMPLATES: dict[str, dict] = {
    "strict":         dict(level="strict",   folders={},             network=False, ports=None, sound=set(),               devices={"x11"},        caps=set(),                                 exec_deny=True),
    "standard":       dict(level="standard", folders={},             network=True,  ports=None, sound=set(),               devices={"x11"},        caps={"notifications"},                     exec_deny=True),
    "offline-editor": dict(level="standard", folders={},             network=False, ports=None, sound=set(),               devices={"x11"},        caps=set(),                                 exec_deny=True),
    "online-app":     dict(level="standard", folders={},             network=True,  ports=None, sound={"play"},            devices={"x11"},        caps={"notifications"},                     exec_deny=True),
    "messenger":      dict(level="standard", folders={},             network=True,  ports=None, sound={"play", "record"},  devices={"camera", "x11"}, caps={"tray", "notifications", "inhibit"},  exec_deny=True),
    "media-player":   dict(level="standard", folders={},             network=False, ports=None, sound={"play"},            devices={"x11"},        caps={"mpris", "inhibit"},                  exec_deny=True),
    "developer":      dict(level="standard", folders={},             network=True,  ports=None, sound=set(),               devices={"x11"},        caps=set(),                                 exec_deny=False),
    "cli-tool":       dict(level="standard", folders={"$cwd": "rw"}, network=False, ports=None, sound=set(),               devices={"x11"},        caps=set(),                                 exec_deny=False),
}
TEMPLATE_ORDER = ("strict", "standard", "offline-editor", "online-app", "messenger", "media-player", "developer", "cli-tool")

TEMPLATE_LABELS = {"strict": "Strict", "standard": "Standard", "offline-editor": "Offline editor", "online-app": "Online app",
                   "messenger": "Messenger", "media-player": "Media player", "developer": "Developer tool",
                   "cli-tool": "Command-line tool", "off": "Off", "custom": "Custom"}
TEMPLATE_BLURB = {
    "strict": "Private home, no files, no network, no desktop services.",
    "standard": "Network and notifications; private home, no folders of its own.",
    "offline-editor": "Works on a folder you pick (Documents, Pictures…); no network.",
    "online-app": "Network and sound, notifications; no file access beyond its own.",
    "messenger": "Network, camera, microphone, tray and notifications for a chat or call app.",
    "media-player": "Plays a media folder you pick (read-only), keeps the screen awake, media-key controls.",
    "developer": "A projects folder you pick (read-write) and network, for building and running your own code.",
    "cli-tool": "Sees only the directory it's run in; the rest of your home stays hidden.",
    "off": "No sandbox — the app runs with your full account (not recommended).",
    "custom": "Your own mix of access, built from a template.",
}


# The templates made for a folder the user picks (R17.3): its mode, and the user folders (XDG names)
# offered in one click for it. They come with none: which folder is the user's to say (review 2, F10:
# the table promised one and the dialog never asked).
FOLDER_TEMPLATES = {"offline-editor": {"mode": "rw", "suggest": ["DOCUMENTS", "PICTURES"]},
                    "media-player": {"mode": "ro", "suggest": ["MUSIC", "VIDEOS"]},
                    "developer": {"mode": "rw", "suggest": []}}
# The user folders the Files group offers in one click (R17.2.1), by their XDG names
USER_FOLDERS = ("DOCUMENTS", "DOWNLOAD", "PICTURES", "VIDEOS", "MUSIC")


def resolve_template(name: str) -> dict:
    """A built-in template, or `off`, as a fresh grant set."""
    if name == "off":
        return blank_grants("off")
    return normalize(TEMPLATES[name])


GRANT_KEYS = ("level", "folders", "network", "ports", "sound", "devices", "caps", "mpris_name", "exec_deny", "write_app")


def as_overrides(template: str, gs: dict) -> dict:
    """The overrides that make built-in `template` into grant set `gs` (R17.3.1): what a customization
    is saved as, so the app keeps its template's name ("Offline editor · customized", Reset to
    template) rather than becoming "Custom" (review 2, F10). Normalized,
    grants_from_config({"template": template, "overrides": as_overrides(template, gs)}) is gs."""
    base, want = resolve_template(template), normalize(gs)
    ov: dict = {}
    for k in GRANT_KEYS:
        if k == "folders":
            f: dict = {f"+{p}": m for p, m in want["folders"].items() if base["folders"].get(p) != m}
            f.update({f"-{p}": None for p in base["folders"] if p not in want["folders"]})
            if f:
                ov["folders"] = f
        elif want[k] != base[k]:
            ov[k] = sorted(want[k]) if isinstance(want[k], set) else want[k]
    return ov


def _closest_template(gs: dict) -> str:
    """The built-in template at `gs`'s level that takes the fewest changes to become it."""
    n = normalize(gs)
    same = [t for t in TEMPLATE_ORDER if TEMPLATES[t]["level"] == n["level"]] or list(TEMPLATE_ORDER)
    return min(same, key=lambda t: sum(len(v) if isinstance(v, (dict, list)) else 1 for v in as_overrides(t, n).values()))


def as_review(template: str, gs: dict) -> tuple[dict, list[tuple[str, str]]]:
    """The user's own sandbox as a review's Settings options (R10.3.1; review 2, F9): {"sandbox":
    template, "sandboxFolders": "+~/Notes, -$cwd", ...}, each line only where the set differs from
    the template, and [(what, why)] for what a review can't carry (a secret folder, the keyring).
    A merged or bespoke set ("custom") is written as the closest template at its level. The
    Landlock extras (exec_deny, ports) aren't enforced in v1 (R17.18), so they aren't written."""
    n = normalize(gs)
    if n["level"] == "off":
        return {"sandbox": "off"}, []
    kept, refused = strip_secrets(n)
    kept, never = strip_protected(kept)          # never shared, whoever asks (R17.3.1)
    refused += never
    if template not in TEMPLATES or TEMPLATES[template]["level"] != kept["level"]:
        template = _closest_template(kept)
    base, ov = resolve_template(template), as_overrides(template, kept)
    out: dict = {"sandbox": template}
    if "folders" in ov:
        out["sandboxFolders"] = ", ".join(
            (f"-{p[1:]}" if p.startswith("-") else f"{p}" + (":ro" if m == "ro" else "")) for p, m in sorted(ov["folders"].items()))
    if "network" in ov:
        out["sandboxNetwork"] = bool(ov["network"])
    for grant, key in (("sound", "sandboxSound"), ("devices", "sandboxDevices"), ("caps", "sandboxServices")):
        if grant in ov:
            words = LINE_WORDS[grant]
            out[key] = ", ".join([f"+{words[x]}" for x in sorted(kept[grant] - base[grant])] +
                                 [f"-{words[x]}" for x in sorted(base[grant] - kept[grant])])
    if ov.get("mpris_name"):
        out["sandboxMprisName"] = ov["mpris_name"]
    if "write_app" in ov:
        out["sandboxAppFolder"] = bool(ov["write_app"])
    return out, refused


# how each grant reads in a sentence (the Sandbox dialog, the Audit, the review badge, a review)
_PHRASES = {("sound", "play"): "sound", ("sound", "record"): "recording", ("devices", "camera"): "the camera",
            ("devices", "x11"): "X11 apps", ("caps", "notifications"): "notifications",
            ("caps", "inhibit"): "keeping the screen awake", ("caps", "tray"): "a tray icon", ("caps", "mpris"): "media keys",
            ("caps", "secrets"): "saved passwords", ("caps", "secrets-provide"): "the password service"}


def _folder_phrase(path: str, mode: str) -> str:
    return ("the folder it's run in" if path == "$cwd" else path) + (" (read-write)" if mode == "rw" else " (read-only)")


def changes(before: dict, after: dict) -> tuple[list[str], list[str]]:
    """What `after` adds to and removes from `before`, as phrases: (["~/Notes (read-write)", "the
    network"], ["notifications"]). A folder whose mode changed is added with its new mode. The level
    is each caller's to say (the Audit has a field for it, the badge says it first)."""
    a, b = normalize(before), normalize(after)
    added, removed = [], []
    for p, m in sorted(b["folders"].items()):
        if a["folders"].get(p) != m:
            added.append(_folder_phrase(p, m))
    removed += [_folder_phrase(p, m) for p, m in sorted(a["folders"].items()) if p not in b["folders"]]
    if a["network"] != b["network"]:
        (added if b["network"] else removed).append("the network")
    for grant in ("sound", "devices", "caps"):
        added += [_PHRASES.get((grant, x), x) for x in sorted(b[grant] - a[grant])]
        removed += [_PHRASES.get((grant, x), x) for x in sorted(a[grant] - b[grant])]
    # the MPRIS name, where both have Media keys (the capability coming or going is said above): a
    # name takes every other name away, so naming one is less access and dropping it is more
    if "mpris" in a["caps"] & b["caps"] and a["mpris_name"] != b["mpris_name"]:
        if a["mpris_name"] is None:
            removed.append(f"media-player names other than {b['mpris_name']}")
        elif b["mpris_name"] is None:
            added.append("every media-player name")
        else:
            added.append(f"the media-player name {b['mpris_name']}")
            removed.append(f"the media-player name {a['mpris_name']}")
    if a["write_app"] != b["write_app"]:
        (added if b["write_app"] else removed).append("changing its own files")
    return added, removed


def differs(a: dict, b: dict) -> bool:
    """Whether grant set `b` runs differently from `a`: another level, or anything :func:`changes`
    says, the MPRIS name included. What the review badge and "Use theirs" are offered on (R17.11):
    they compared the chips, and no chip showed the MPRIS name then (it has one since Jan 1), so a
    review that named or changed only that was never offered (the review of PR #694, P1-1)."""
    return level_of(a) != level_of(b) or changes(a, b) != ([], [])


def grant_terms(gs: dict) -> list[str]:
    """A grant set in :func:`changes`' words: its level, everything it grants as against nothing, and
    its MPRIS name. Two sets have the same terms exactly where :func:`differs` says they don't: what
    the review badge remembers of a suggestion the user acted on (R17.11)."""
    n = normalize(gs)
    return [n["level"], *changes(blank_grants(n["level"]), n)[0]] + ([f"the media-player name {n['mpris_name']}"] if n["mpris_name"] else [])


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def describe(template: str, gs: dict) -> str:
    """A set as its template and the changes: "Standard, without the network and notifications, with
    ~/Shared (read-write)"; the template's name alone when nothing changed (review 2, F9, F10). Its words are
    from codes (SETTINGS…, wording.TABLE), as the question that names it is (R5.5.2; the owner's question Q3-8, B)."""
    from .wording import say
    if level_of(gs) == "off":
        return say(SETTINGS, template=TEMPLATE_LABELS["off"])
    if template not in TEMPLATES:
        template = _closest_template(gs)
    added, removed = changes(resolve_template(template), gs)
    name = TEMPLATE_LABELS[template]
    if removed and added:
        return say(SETTINGS_WITHOUT_WITH, template=name, removed=_and(removed), added=_and(added))
    if removed:
        return say(SETTINGS_WITHOUT, template=name, removed=_and(removed))
    return say(SETTINGS_WITH, template=name, added=_and(added)) if added else say(SETTINGS, template=name)


# The codes of the install dialog's "Sandbox settings" dialog (R4.9.2; their words are wording.TABLE's): its cards'
# titles (the card as it stands, what the Trust in "Settings recommended by" recommends, and a stricter set among the
# user's other Trusts, one Trust's or several together), and its "What changes" panel with its two groups
# (difference_chips).
CARD_CURRENT, CARD_TRUST = "label.sandbox-current", "label.sandbox-trust-recommends"
CARD_OTHER_STRICTER, CARD_OTHERS_STRICTER = "label.sandbox-other-recommends-stricter", "label.sandbox-others-recommend-stricter"
WHAT_CHANGES, GROUP_ADDS, GROUP_REMOVES = "label.sandbox-what-changes", "label.sandbox-adds", "label.sandbox-removes"
# ...of the chips that say which media players' names a set with Media keys can take (summary_chips), and of the
# settings a line names (describe)
CHIP_EVERY_PLAYER, CHIP_PLAYER = "label.sandbox-every-media-player-name", "label.sandbox-media-player-name"
SETTINGS, SETTINGS_WITHOUT, SETTINGS_WITH = "question.sandbox-settings", "question.sandbox-settings-without", "question.sandbox-settings-with"
SETTINGS_WITHOUT_WITH = "question.sandbox-settings-without-with"


def difference_chips(other: dict, answer: dict, apps_root: str | None = None, own: Own | None = None) -> tuple[list[list], list[list]]:
    """What `answer` adds to and removes from `other`, as the Sandbox card's own chips (:func:`summary_chips`' words,
    icons and tones): (adds, removes), for the two groups of "What changes" in the install dialog's Sandbox settings
    dialog, where `other` is the card as it stands (R4.9.2; the owner's decisions, #1161). "Adds" is what the answer
    gives that the other set doesn't, so a widening is always there; "Removes" what the other gives that the answer
    doesn't. A level that differs is the answer's level chip under Adds and the other's under Removes, and with no
    sandbox on either side that is all there is to say. A folder given with another mode is the answer's chip of it
    under Adds and the other's under Removes, and so is a media player's name that differs.

    The chips are of what a set gives: the card's chips that say something is absent ("No network", "No XWayland",
    "No folder yet") are never in a group, where "Adds: No network" would read as a grant. Every grant has a chip on
    the card (X11 apps and the media player's name too), so every change is one of the card's own chips; a sound
    grant that changes under a chip that stays is that chip. Both lists are empty exactly where :func:`differs`
    says the two run alike."""
    a, b = normalize(other), normalize(answer)
    adds, removes = [], []
    if a["level"] != b["level"]:
        adds.append(summary_chips(blank_grants(b["level"]))[0])
        removes.append(summary_chips(blank_grants(a["level"]))[0])
    if "off" in (a["level"], b["level"]):
        return adds, removes

    def given(n: dict, m: dict) -> list[list]:      # the chips of what `n` gives and `m` doesn't
        only = blank_grants()
        only["folders"] = {p: mode for p, mode in n["folders"].items() if m["folders"].get(p) != mode}
        only["network"] = n["network"] and not m["network"]
        only["sound"] = set(n["sound"]) if n["sound"] - m["sound"] else set()
        only["devices"] = n["devices"] - m["devices"]
        only["caps"] = n["caps"] - m["caps"]
        only["mpris_name"] = n["mpris_name"]
        only["write_app"] = n["write_app"] and not m["write_app"]
        chips = [c for c in summary_chips(only, apps_root, None, own)[1:] if c[0] not in ABSENT_CHIPS]
        # the media player's name, where both have Media keys: each side's own chip of it
        if "mpris" in n["caps"] & m["caps"] and n["mpris_name"] != m["mpris_name"]:
            chips.append(_player_chip(n["mpris_name"]))
        return chips
    adds += given(b, a)
    removes += given(a, b)
    return adds, removes


def _player_chip(name: str | None) -> list:
    """The chip that says which media players' names a set with Media keys can take: the one named, or every name."""
    from .wording import say
    return [say(CHIP_PLAYER, name=name) if name else say(CHIP_EVERY_PLAYER), "play", "track"]


# the card's chips that say what a set doesn't give (summary_chips), which the groups of "What changes" leave out
ABSENT_CHIPS = ("No network", "No XWayland", "No folder yet")


def suggestion_text(current: dict, suggested: dict, who: str = "A reviewer") -> str:
    """The review badge's words (R17.11; review 2's nit: it listed the whole suggestion and never said
    what the difference means): what the suggestion adds and removes, then, with more access, that
    the app may not work fully until reviewed, and with less, that it may have more than it needs."""
    a, b = normalize(current), normalize(suggested)
    if b["level"] == "off":
        return f"{who} suggests running it with no sandbox. Until you review it, the app may not work fully."
    added, removed = changes(a, b)
    clauses = ([f"adding {_and(added)}"] if added else []) + ([f"removing {_and(removed)}"] if removed else [])
    more_level = LEVELS.index(b["level"]) < LEVELS.index(a["level"])
    out = f"{who} suggests"
    if a["level"] != b["level"]:
        out += f" {LEVEL_LABELS[b['level']]} instead of {LEVEL_LABELS[a['level']]}" + ("," if clauses else "")
    if not clauses and a["level"] == b["level"]:
        return ""
    out += (" " + " and ".join(clauses) if clauses else "") + "."
    if added or more_level:
        out += " Until you review it, the app may not work fully."
    if removed or (a["level"] != b["level"] and not more_level):
        out += " The app may have more access than it needs."
    return out


def customized(template: str, gs: dict) -> bool:
    """Whether `gs` differs from the built-in `template` it is named after (a merged or bespoke set,
    "custom", always does)."""
    return template not in TEMPLATES or normalize(gs) != resolve_template(template)


def user_folders(home: str | None = None) -> list[dict]:
    """The user's Documents, Downloads, Pictures, Videos and Music folders, as this system names them
    (`~/.config/user-dirs.dirs`, in the user's language; the English names where it says nothing),
    those that exist and aren't the home itself: [{"key", "label", "path"}], path from `~` (R17.2.1)."""
    home = home or os.path.expanduser("~")
    named = {}
    try:
        with open(os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "user-dirs.dirs")) as f:
            for line in f:
                m = re.match(r'\s*XDG_([A-Z]+)_DIR\s*=\s*"(.*)"\s*$', line)
                if m:
                    named[m.group(1)] = m.group(2).replace("$HOME", home)
    except OSError:
        pass
    english = {"DOCUMENTS": "Documents", "DOWNLOAD": "Downloads", "PICTURES": "Pictures", "VIDEOS": "Videos", "MUSIC": "Music"}
    out = []
    for key in USER_FOLDERS:
        path = os.path.normpath(named.get(key) or os.path.join(home, english[key]))
        if path != os.path.normpath(home) and os.path.isdir(path):
            nice = "~" + path[len(home):] if path.startswith(home.rstrip("/") + "/") else path
            out.append({"key": key, "label": os.path.basename(path), "path": nice})
    return out


# -------------------------------------------------------------------------- overrides (R17.3.1)

def parse_folders(spec: str) -> dict:
    """A `Sandbox folders` value → a folders-override map for :func:`apply_overrides`.

    Comma-separated entries, each a path with an optional `+`/`-` prefix (add to / remove from the
    template's set) and an optional `:ro`/`:rw` suffix (read-only / read-write; read-write by
    default). `- Sandbox folders: +~/Zettlr, ~/Media:ro, -~/Downloads`. A control character in a
    path is no part of what is kept: the entry stands with UNSHOWN in its place, a path every
    check refuses (:func:`protected_folder`; CR1.5-26).
    """
    out: dict = {}
    for raw in (spec or "").split(","):
        entry = _shown(raw.strip())
        if not entry:
            continue
        mode = "rw"
        low = entry.lower()
        if low.endswith(":ro"):
            mode, entry = "ro", entry[:-3].strip()
        elif low.endswith(":rw"):
            mode, entry = "rw", entry[:-3].strip()
        if not entry:
            continue
        if entry[0] == "-":
            out[entry] = None           # "-path" removes; mode ignored
        else:
            out[entry] = mode           # "+path" adds, bare path sets
    return out


def apply_overrides(gs: dict, ov: dict) -> dict:
    """Overrides on a resolved grant set. `folders` entries may be `+path`/`-path`/`path` (R17.3.1);
    other keys replace outright."""
    gs = normalize(gs)
    for k, v in (ov or {}).items():
        if k == "folders":
            added: dict = {}        # each under its one name (folder_path): of one written twice here, the read-only one
            for path, mode in (v or {}).items():
                name = folder_path(path[1:] if path.startswith(("+", "-")) else path)
                if path.startswith("-") or (mode is None and not path.startswith("+")):
                    gs["folders"].pop(name, None)
                else:
                    added[name] = gs["folders"][name] = "ro" if added.get(name) == "ro" else mode or "rw"
        elif k in ("sound", "devices", "caps"):
            if isinstance(v, dict):          # "+x"/"-x" entries change the template's set (R10.3.1, F9)
                cur = set(gs[k])
                for e in v:
                    if e.startswith("+"):
                        cur.add(e[1:])
                    elif e.startswith("-"):
                        cur.discard(e[1:])
                gs[k] = cur
            else:
                gs[k] = set(v or [])
        else:
            gs[k] = v
    return gs


def config_from_review(opts: dict) -> dict | None:
    """A Trust's resolved Settings (R10.3.1) → a sandbox config `{"template", "overrides"}`, or None
    when the review says nothing about the sandbox. `off` is a template name here."""
    name = (opts or {}).get("sandbox")
    if not name:
        return None
    name = str(name).lower()
    if name != "off" and name not in TEMPLATES:
        return None
    overrides: dict = {}
    folders = opts.get("sandboxFolders")
    if folders:
        overrides["folders"] = parse_folders(folders)
    if "sandboxNetwork" in opts:
        overrides["network"] = bool(opts["sandboxNetwork"])
    for key, grant in (("sandboxSound", "sound"), ("sandboxDevices", "devices"), ("sandboxServices", "caps")):
        if opts.get(key):
            overrides[grant] = parse_set(grant, opts[key])
    if mpris_name(opts.get("sandboxMprisName")):
        overrides["mpris_name"] = opts["sandboxMprisName"]
    if "sandboxAppFolder" in opts:
        overrides["write_app"] = bool(opts["sandboxAppFolder"])
    return {"template": name, "overrides": overrides}


# The words a review uses for the set-valued grants (R10.3.1; review 2, F9), each → the grant. Services
# take the names the dialog shows, and the internal ones too.
LINE_NAMES = {
    "sound": {"play": "play", "record": "record"},
    "devices": {"camera": "camera", "x11": "x11", "xwayland": "x11"},
    "caps": {"notifications": "notifications", "keep-awake": "inhibit", "inhibit": "inhibit", "tray": "tray",
             "media-keys": "mpris", "mpris": "mpris", "passwords": "secrets", "secrets": "secrets",
             "password-service": "secrets-provide", "secrets-provide": "secrets-provide"},
}
# ...and the word each grant is written as
LINE_WORDS = {"sound": {"play": "play", "record": "record"}, "devices": {"camera": "camera", "x11": "x11"},
              "caps": {"notifications": "notifications", "inhibit": "keep-awake", "tray": "tray", "mpris": "media-keys",
                       "secrets": "passwords", "secrets-provide": "password-service"}}


def parse_set(grant: str, spec: str):
    """A `Sandbox sound`/`devices`/`services` value → an override for :func:`apply_overrides`: entries
    with `+`/`-` change the template's set ({"+camera": True, "-x11": True}); plain entries, or `none`,
    replace it ([...]). Unknown words are ignored."""
    names = LINE_NAMES[grant]
    entries = [e.strip().lower() for e in str(spec).split(",") if e.strip()]
    if any(e[0] in "+-" for e in entries):
        return {e[0] + names[e[1:]]: True for e in entries if e[0] in "+-" and e[1:] in names}
    return sorted({names[e] for e in entries if e in names})


def config_error(config: dict | None) -> str:
    """Why a sandbox config can't be resolved, or "" when it can: a template must be a built-in
    name or `off`, and a custom set must be a grant set. "custom" is what :func:`choose` *reports*
    as the template name of a merged or bespoke set; it is not a template to resolve (round four,
    R4-1: the dialog sent it back as one, the lookup raised, and the choice was already saved)."""
    if not config:
        return ""
    if not isinstance(config, dict):
        return "not a sandbox config"
    if config.get("custom") is not None:
        return "" if isinstance(config["custom"], dict) else "the custom grant set is not a grant set"
    name = config.get("template", "strict")
    if name == "off" or name in TEMPLATES:
        return ""
    return f"'{name}' is not a sandbox template"


def grants_from_config(config: dict) -> dict:
    """A sandbox config → a grant set. config: `{"template": name, "overrides": {...}}`, or
    `{"custom": <grant set>}` for a bespoke one, or `{"template": "off"}`. Raises ValueError for a
    config :func:`config_error` refuses; callers that store a config check it first."""
    if not config:
        return resolve_template("strict")
    if why := config_error(config):
        raise ValueError(why)
    if config.get("custom") is not None:
        return normalize(config["custom"])
    gs = resolve_template(config.get("template", "strict"))
    return apply_overrides(gs, config.get("overrides", {}))


# -------------------------------------------------------------------------- protected folders (R17.3.1)

# The Chromium family's data folders under ~/.config (R17.3.1): each holds the browser's profiles
# (Default, Profile 1, ...: cookies, history, Login Data), which are secrets, beside its
# NativeMessagingHosts folder, which is never shared. Named one by one: the match is on exact roots.
_CHROMIUM_FAMILY = (("chromium",), ("google-chrome",), ("google-chrome-beta",), ("google-chrome-unstable",),
                    ("BraveSoftware", "Brave-Browser"), ("microsoft-edge",), ("vivaldi",), ("opera",))


def _moved(roots: list[tuple[str, str]], home: str) -> list[tuple[str, str]]:
    """`roots`, and after them each one's place where the environment moves it (R17.3.1): a root
    under ~/.config or ~/.local/share is under $XDG_CONFIG_HOME or $XDG_DATA_HOME too, where the
    variable names another folder. Both places, since a desktop reads the default wherever the
    variable isn't set for it. CR1.5-17: every root was joined to `~`, so for a user who moved them
    the real autostart folder, systemd user units, app-menu entries or keyring were where no list
    looked, and a grant of that place was not refused. The variables are AppKata's own, read when a
    grant is judged and when a launcher is written; one that is no full path is ignored, as the
    desktop ignores it."""
    out = list(roots)
    for var, default in (("XDG_CONFIG_HOME", os.path.join(home, ".config")), ("XDG_DATA_HOME", os.path.join(home, ".local", "share"))):
        base = os.environ.get(var) or ""
        if os.path.isabs(base) and os.path.normpath(base) != os.path.normpath(default):
            out += [(os.path.join(os.path.normpath(base), os.path.relpath(r, default)), what) for r, what in roots if r.startswith(default + os.sep)]
    return list(dict.fromkeys(out))


class Own(NamedTuple):
    """AppKata's own folders beside the install folder of the app a grant is judged for, as Settings
    and the install records name them (this module reads neither): its callers pass one wherever
    they pass `apps_root` (R17.3.1)."""
    commands: tuple[str, ...] = ()     # the command links folder of Settings, and each folder a command link is in
    roots: tuple[str, ...] = ()        # every install folder AppKata has apps in, and the one Settings name for the next


def _protected_roots(apps_root: str | None = None, own: Own | None = None) -> list[tuple[str, str]]:
    """(folder, what it holds) for the folders a grant may never share, nor anything inside or above
    them: AppKata's own areas (installed apps, the data folder with the database and every private
    home), the places that make a program start again later, the user's keys, and the session's
    runtime folder (the real, unfiltered session bus lives there, in a login session; where else
    it can be is :func:`bus_files`'s). The list is of the places known to AppKata, kept by hand: it
    is not complete, and a program it doesn't know can read its code from somewhere else in the
    home (R17.3.1 and R17.17 say so).

    AppKata's own areas are the app's install folder (`apps_root`), the default one whatever Settings
    names, and the command links folders (`own`, and the default one): the links are on PATH, as
    ~/.local/bin is, and each starts an app's launcher or program. CR1.5-37: the list had the app's
    install folder alone, so ~/bin was refused only as the folder above the default ~/bin/apps; with
    the install folder set elsewhere ~/bin and ~/bin/apps, where the earlier installs' launchers
    still are, could be granted, and a command links folder of the user's own (~/tools) always
    could. And they are every other install folder AppKata has apps in (`own.roots`): an app stays
    in the folder it was installed in when the setting changes (R4.3.1), so apps are in two, and
    an app in one could be granted the other read-write, to replace another app's program or
    launcher, which then runs in that app's sandbox, or in none (CR1.5-45)."""
    from .platform import apps_dir, command_dir_default
    home = os.path.expanduser("~")
    h = lambda *parts: os.path.join(home, *parts)      # noqa: E731
    # A folder of `own` that is the home folder, or above it, adds nothing: that folder is never
    # shared as it is, and as a root it would make every folder of the home AppKata's own.
    above_home = lambda d: (os.path.realpath(home) + os.sep).startswith(os.path.realpath(d).rstrip(os.sep) + os.sep)      # noqa: E731
    others = sorted({os.path.expanduser(r) for r in (own or Own()).roots if r and not above_home(r)})
    roots = [(r, "the installed apps") for r in dict.fromkeys([apps_root or apps_dir(), *others, apps_dir()])]
    commands = sorted({os.path.expanduser(c) for c in (*(own or Own()).commands, command_dir_default()) if c})
    roots += [(c, "the command links folder, which is on your PATH") for c in commands if not above_home(c)]
    areas = len(roots) + 1             # AppKata's own areas, the data folder the last of them
    # (the product's own thing, by its name, as R5.5.2 keeps it: "app data" read as the apps' data, and the folder
    # holds AppKata's database, its tokens included; #1025's review, P1-2)
    roots += [(data_dir(), "AppKata's data and the apps' private homes"),
             (h(".config", "autostart"), "autostart entries"),
             (h(".config", "autostart-scripts"), "autostart scripts"),
             (h(".config", "systemd"), "systemd user units"),
             (h(".local", "share", "systemd"), "systemd user units"),
             (h(".local", "share", "applications"), "app-menu entries"),
             (h(".local", "share", "dbus-1"), "D-Bus service activation"),
             (h(".local", "share", "flatpak"), "Flatpak's user installation"),
             (h(".local", "bin"), "programs on your PATH"),
             (h(".config", "environment.d"), "your login environment"),
             (h(".pam_environment"), "your login environment"),
             (h(".config", "plasma-workspace"), "KDE's login and logout scripts"),
             # the desktop's own extension and script folders: code there runs inside the shell at
             # the next login, or as the user from a file manager's menu (round four, R4-9)
             (h(".local", "share", "gnome-shell", "extensions"), "GNOME Shell extensions"),
             (h(".local", "share", "kwin", "scripts"), "KWin scripts"),
             (h(".local", "share", "plasma", "plasmoids"), "Plasma widgets"),
             (h(".local", "share", "nautilus", "scripts"), "file-manager scripts"),
             (h(".local", "share", "kservices5"), "file-manager service menus"),
             (h(".local", "share", "kio", "servicemenus"), "file-manager service menus"),
             (h(".mozilla", "native-messaging-hosts"), "programs Firefox extensions may start"),
             # Mint's file manager has the same script and action folders as Nautilus and KDE; Python's
             # user site runs a .pth file in every Python the user starts without -s (round five, R5-2)
             (h(".local", "share", "nemo", "scripts"), "file-manager scripts"),
             (h(".local", "share", "nemo", "actions"), "file-manager actions"),
             (h(".local", "lib"), "programs and Python modules on your own paths"),
             # More places of the same two kinds, on the desktops AppKata supports (CR1.5-9: the list is
             # kept by hand, and these were not in it, so a review's `Sandbox folders:
             # ~/.local/share/cinnamon` was an ordinary folder). Cinnamon, Mint's desktop, imports its
             # applets, desklets, extensions and search providers from ~/.local/share/cinnamon and
             # starts the panel's own launchers from there and from ~/.cinnamon; bash-completion loads
             # ~/.local/share/bash-completion/completions/<command> at a tab (its two startup files are
             # with the shell's, below); PipeWire's configuration has a list of programs to start; an
             # editor runs its extensions whenever it starts; and Cargo's and Go's folders of programs
             # are on PATH wherever those tools are set up (A1.11 says which of these was run or read).
             (h(".local", "share", "cinnamon"), "Cinnamon's applets, desklets, extensions and panel launchers"),
             (h(".cinnamon"), "Cinnamon's panel launchers"),
             (h(".local", "share", "bash-completion"), "your shell's completion scripts"),
             (h(".config", "pipewire"), "PipeWire's configuration, which can start programs"),
             # WirePlumber, PipeWire's session manager, reads its own file of the same format before
             # the system's, and 0.4 (Mint 22, Ubuntu 24.04) runs its list of programs at each start.
             # The whole folder: which file it reads is its instance's choice (wireplumber.conf,
             # main.conf, policy.conf, bluetooth.conf), 0.5 adds each one's .conf.d fragments, and
             # they decide which modules and scripts it loads (pr-review pass 2 of #735, P2C-1)
             (h(".config", "wireplumber"), "WirePlumber's configuration, which can start programs"),
             # every PulseAudio client (which is every program with sound, on PipeWire too) reads
             # client.conf here: it names the program to start when no sound server answers, and
             # the server to talk to, which can be a socket the app serves. libpulse reads ~/.pulse
             # instead where that older folder exists (pr-review pass 2 of #735, P2B-2)
             (h(".config", "pulse"), "your sound setup, which can start a program or send your sound elsewhere"),
             (h(".pulse"), "your sound setup, which can start a program or send your sound elsewhere"),
             # the desktop's settings database (GSettings in dconf): Cinnamon runs the command of each
             # custom keybinding it lists, at the key, and opens the terminal it names; and the file
             # of the user's folder names, which xdg-user-dir runs as a shell script whenever a
             # program asks it for a folder (pr-review pass 1 of #735, P1-2)
             (h(".config", "dconf"), "your desktop's settings, which name programs to start"),
             (h(".config", "user-dirs.dirs"), "your folders' names, which some programs run as a script"),
             # the user's own menu files, read before the system's: one can add a folder of entries
             # (<AppDir>) from anywhere, and an entry there takes the place of the system's of the
             # same name, in the menu and for the panel's pinned launchers. The whole folder, since
             # Cinnamon makes `applications-merged` in it at every start and each desktop's menu
             # has its own file and merge folder there (pr-review pass 2 of #735, P2-1)
             (h(".config", "menus"), "your app menu's layout, which can add app-menu entries from any folder"),
             # a .thumbnailer file names a command for a kind of file, and the user's are read before
             # the system's: Nemo, Mint's file manager, runs it with no sandbox of its own as it
             # shows a folder that holds such a file (pr-review pass 2 of #735, P2B-1)
             (h(".local", "share", "thumbnailers"), "thumbnailers, which your file manager runs as it shows a folder"),
             (h(".vscode", "extensions"), "your editor's extensions"),
             (h(".vscode-oss", "extensions"), "your editor's extensions"),
             (h(".cargo", "bin"), "programs on your PATH"),
             (h("go", "bin"), "programs on your PATH"),
             (h(".gitconfig"), "your git configuration (hooks, aliases)"),
             (h(".config", "git"), "your git configuration (hooks, aliases)"),
             (h(".ssh"), "SSH keys"),
             (h(".gnupg"), "GPG keys"),
             (os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", "the session's runtime folder")]
    # the files a shell or the session reads at login: a "folder" grant binds a file as readily as
    # a folder, and a line appended to one of these runs as the user at the next login (R17.3.1)
    roots += [(h(f), "your shell's startup files") for f in (
        ".bashrc", ".bash_profile", ".bash_login", ".profile", ".bash_logout",
        # what the distributions' default .bashrc sources in turn: Ubuntu's and Mint's ~/.bash_aliases,
        # Fedora's ~/.bashrc.d/* (round five, R5-2)
        ".bash_aliases", ".bashrc.d",
        # what bash-completion sources as every interactive shell starts, on Mint and Ubuntu by
        # default: its user file, and the one its profile script reads first (CR1.5-9)
        ".bash_completion", ".config/bash_completion",
        ".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zlogout", ".config/fish", ".kshrc", ".cshrc", ".tcshrc")]
    # Readline's file, which every interactive bash reads (and python, gdb, psql): a key bound there
    # to a macro types what the macro says, so Enter can be made to add a command to the line the
    # user wrote and run both (pr-review pass 2 of #735, P2C-2)
    roots.append((h(".inputrc"), "your terminal's key bindings, which can type commands"))
    # ~/.xinputrc: im-config's Xsession hook sources it as the session starts, on the Debian family;
    # ~/.gnomerc: cinnamon-session's own hook sources it at every Cinnamon X11 login, in the same
    # run of Xsession that sources ~/.xsessionrc; ~/.Xsession: Xsession's other name for the user's
    # own session script, run where ~/.xsession is (pr-review pass 2 of #735, P2-2)
    roots += [(h(f), "your session's startup files") for f in (".xsessionrc", ".xprofile", ".xinitrc", ".Xresources", ".xsession",
                                                               ".xinputrc", ".gnomerc", ".Xsession")]
    # a compositor's or a window manager's own configuration starts programs (`exec` lines, an
    # autostart script): the ones R17.9 names, and i3 and Openbox (CR1.5-9)
    roots += [(h(*parts), "your window manager's configuration, which starts programs") for parts in (
        (".config", "sway"), (".sway",), (".config", "i3"), (".i3",), (".config", "hypr"), (".config", "labwc"),
        (".config", "openbox"), (".config", "river"), (".config", "niri"), (".config", "wayfire.ini"))]
    # a browser's native-messaging manifests name programs the browser starts, as the user, on an
    # extension's request; Firefox's folder is above, the Chromium family keeps theirs per profile
    # folder under ~/.config (named one by one: the match is on exact roots, not patterns)
    roots += [(h(".config", *parts, "NativeMessagingHosts"), "programs browser extensions may start") for parts in _CHROMIUM_FAMILY]
    # ...and where the environment moves them (CR1.5-17): the folders of the XDG variables, the keys
    # in $GNUPGHOME, zsh's startup files in $ZDOTDIR and Readline's file where $INPUTRC names it
    # (P2C-2). AppKata's own areas, first in the list, are
    # where they are (the data folder follows XDG_DATA_HOME by itself, platform.data_dir).
    # GnuPG and Readline expand a leading `~` in theirs, so it is expanded here (a quoted `~` in
    # ~/.profile, or a line of environment.d, which expands none, reaches them as it is); the XDG
    # variables' readers and zsh take theirs as written. A $GNUPGHOME or an $INPUTRC that is the
    # home folder or above it adds nothing, as with `own`'s folders: neither program reads a file
    # there for it, and as a root it would make every folder of the home refused. One that names a
    # folder below the home stays a root, $INPUTRC's too, though Readline reads nothing from a
    # folder: skipped, an app granted the folder above could put a file in its place (pr-review
    # pass 3 of #735, P3B-1 and P3-1).
    roots = roots[:areas] + _moved(roots[areas:], home)
    named = lambda var: os.path.expanduser(os.environ.get(var) or "")      # noqa: E731
    if os.path.isabs(keys := named("GNUPGHOME")) and not above_home(keys):
        roots.append((os.path.normpath(keys), "GPG keys"))
    if os.path.isabs(zsh := os.environ.get("ZDOTDIR") or ""):
        roots += [(os.path.join(os.path.normpath(zsh), f), "your shell's startup files") for f in (".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zlogout")]
    if os.path.isabs(rc := named("INPUTRC")) and not above_home(rc):
        roots.append((os.path.normpath(rc), "your terminal's key bindings, which can type commands"))
    return list(dict.fromkeys(roots))


def _bus_keys(address: str):
    """Each key=value of every `unix:` entry of the session bus `address`, in order: the one way
    AppKata reads an address, as libdbus, GIO and sd-bus do and as the launcher's shell does
    (_BUS_BLOCK). A list's entries are split at `;`, an entry's keys at `,`, and a key counts in
    any place among them (PR #694's review, P4-B1b: bus_warning() took `abstract=` as an entry's
    first key alone, so `unix:guid=…,abstract=…`, which the clients connect to, went unwarned). A
    key is named as GDBus names it, unescaped (_bus_key)."""
    for entry in address.split(";"):
        transport, _, keys = entry.partition(":")
        if transport == "unix":
            for key, eq, value in (kv.partition("=") for kv in keys.split(",")):
                if eq:
                    yield _bus_key(key), value


def _bus_key(key: str) -> str:
    """An address's key as GDBus reads it, each %XX unescaped once, and as written where it can't
    unescape one (a `%` not followed by two hex digits, or `%00`: it refuses the entry). GDBus, GIO's
    and so the proxy's and every GTK program's, unescapes a key's name as it unescapes a value, while
    libdbus and sd-bus take it as written: `unix:pa%74h=<socket>` is `path=` to GIO and to no other
    client, and a raw `path=` is `path=` to all three, so the files the unescaped keys name are every
    file a client connects to (PR #694's review, P6-1: matched as written, that socket was in no
    reader's list, and a granted folder showed it). The match after is exact: `PA%54H` isn't `path`."""
    raw = os.fsencode(key)
    if b"%" not in raw or not re.fullmatch(rb"(?:[^%]|%[0-9A-Fa-f]{2})*", raw):
        return key
    name = re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
    return key if b"\0" in name else os.fsdecode(name)


def bus_files(address: str | None = None) -> tuple[list[str], bool]:
    """The socket files the session bus `address` names (AppKata's own DBUS_SESSION_BUS_ADDRESS when
    None), and whether it names none AppKata can't read: the rule the launcher's shell reads an
    address by too (_BUS_BLOCK). Each `unix:` entry of a list and every `path=` key in it (GIO takes
    the last of two, libdbus the first; the key's name unescaped, as GIO reads it, _bus_key), each
    %XX unescaped as the byte it is (a byte that isn't UTF-8 kept as the file system keeps it: PR #694's review, P2-1) before the path is judged, and a
    path ending at an escaped NUL, where the clients that take one end it (libdbus, sd-bus; GIO
    refuses the address). PR #694's review, P3-2: the leading `/` was looked for before the
    unescaping, so `%2F` there dropped the file; P3-B5: a NUL was kept, and every folder check
    raised. A broken escape, a path that isn't absolute and a newline name a file AppKata can't
    read (it can't tell where such a file is). The bus is where its socket is, and that need not
    be the runtime folder: dbus-run-session and dbus-launch put it under /tmp (R17.5), where a
    grant of /tmp, or a tool run there, showed the app the unfiltered bus (the review of PR #694,
    P1-2). An abstract socket has no file, and with no address the bus is the runtime folder's,
    which is protected already."""
    addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "") if address is None else address
    files, readable = [], True
    for key, value in _bus_keys(addr):
        if key != "path":
            continue
        path, rest = b"", os.fsencode(value)
        while rest:
            head, pct, rest = rest.partition(b"%")
            path += head
            if not pct:
                break
            code, rest = rest[:2], rest[2:]
            if not re.fullmatch(rb"[0-9A-Fa-f]{2}", code):
                path = None
                break
            if code == b"00":
                break
            path += bytes([int(code, 16)])
        if path is None or not path.startswith(b"/") or b"\n" in path:
            readable = False
        else:
            files.append(os.fsdecode(path))
    return files, readable


# The system's own places (R17.3.1): no grant shares one, nor anything inside or above one, whoever
# asks. A grant is bound after the sandbox's own /proc, /dev and /tmp, so one of those put the
# host's back over them, and the host's /proc leads to every file of the user's (/proc/<pid>/root);
# /run and /var/run hold the system bus and the container and VM managers' sockets, /tmp and /var/tmp
# other programs' (an ssh agent's, tmux's), and /etc, /usr and /boot are the system itself. CR1.5-5
# (the owner's decision of 2026-11-24): the never-shared list knew the home and the runtime folder
# alone, so a review's `Sandbox folders: /proc:ro` was an ordinary folder, bound as asked. How it
# slipped past: every path the tests granted was under a test's home, and that is under /tmp.
SYSTEM_PLACES = ("/proc", "/sys", "/dev", "/run", "/var/run", "/tmp", "/var/tmp", "/etc", "/usr", "/boot")
# ...but where the desktop mounts a stick or a disk for the user, which is under /run
SYSTEM_MEDIA = ("/run/media", "/var/run/media")
# The places among them that hold the system's live state: a folder in one is handed over by no file
# argument either (R17.6.2), where a folder below the others (/tmp/build, /usr/share/doc) is
SYSTEM_LIVE = ("/proc", "/sys", "/dev", "/run", "/var/run")


def _as_written_and_real(path: str) -> list[str]:
    """A full path as it is written, normalized, and as it resolves here: one path, or two."""
    written = "/" + os.path.normpath(path).lstrip("/")
    return list(dict.fromkeys((written, os.path.realpath(path))))


def _system_roots() -> list[tuple[str, str]]:
    """(folder, the system place it is) for each of SYSTEM_PLACES, as written and as it resolves on
    this machine (/var/run is a link to /run on most): the launcher's list for a command-line
    tool's working directory too (R17.3.3)."""
    roots: dict[str, str] = {}
    for place in SYSTEM_PLACES:
        for r in _as_written_and_real(place):
            roots.setdefault(r, place)
    return list(roots.items())


def system_folder(path: str) -> str:
    """Why a folder grant for the full path `path` is refused as one of the system's places
    (SYSTEM_PLACES), or "": the place itself, anything inside it and anything above it, judged by
    the path as it is written, which is where the grant is mounted in the sandbox, and by where it
    leads, which is what the app is shown (`/proc/self/cwd` leads to AppKata's own working
    directory, and is in /proc all the same). Two things are not refused: what is under /run/media,
    and a folder of the home, which is judged as the home's wherever the home is (a home under
    /tmp, as every test's is, is still a home; one that is `/` is none)."""
    full = os.path.expanduser(path)
    if not os.path.isabs(full) or _shown(path) != path:
        return ""
    homes = [h for h in _as_written_and_real(os.path.expanduser("~")) if h != os.sep]
    within = lambda p, roots: any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in roots)      # noqa: E731
    for p in _as_written_and_real(full):
        if within(p, homes) or within(p, [m for media in SYSTEM_MEDIA for m in _as_written_and_real(media)]):
            continue
        for root, place in _system_roots():
            if within(p, [root]):
                return f"the system's own {place}"
            if within(root, [p]):
                return f"a folder above the system's own {place}"
    return ""


# Why a folder written with a `..` step is refused (R17.3.1): no full path, to a reader
DOTDOT = "not a full path (it has a .. in it: name the folder it leads to)"
# Why every folder grant is refused while AppKata's own session bus names a socket file it can't read
BUS_UNREADABLE = "a folder the session bus's socket could be in (its address names a file that can't be read)"


def protected_folder(path: str, apps_root: str | None = None, own: Own | None = None) -> str:
    """Why a folder grant for `path` is refused, or "" when it may be shared (R17.3.1): a protected
    folder itself, anything inside one, and anything above one — the home folder and `/` included,
    since sharing a parent shares everything beneath it — the system's own places the same way
    (:func:`system_folder`), and the session bus's own socket file and
    anything above it, wherever it is (a folder beside it may be shared), and every folder where
    the address names a socket file that can't be read, which could be in any (the launcher shares
    no folder then either; PR #694's review, P3-2): both are :func:`bus_files`'s. Reviews
    and the Customize picker both go through this; the CLI tool's `$cwd` has its own run-time rule
    (R17.3.3)."""
    if path == "$cwd":
        return ""
    if UNSHOWN in _shown(path):          # a control character, as it is or as it is kept: no path to resolve
        return CONTROL
    # bwrap resolves a bind source from the host's root, realpath() below from AppKata's own working
    # directory: a folder named from neither (`home`, `run/user/1000`, `./x`, an unknown `~user`) would
    # be judged here as one place and bound there as another. Review 2, F1: `Sandbox folders: home`
    # passed as "<cwd>/home" and bound the real /home over the private one.
    if not os.path.isabs(os.path.expanduser(path)):
        return "not a full path (start it with / or ~/)"
    p = os.path.realpath(os.path.expanduser(path))
    home = os.path.realpath(os.path.expanduser("~"))
    if p == home:
        return "your whole home folder"
    if p == "/" or home.startswith(p + os.sep):
        return "everything, your home folder included"
    sockets, readable = bus_files()
    for root, what in _protected_roots(apps_root, own) + [(s, "the session bus's socket") for s in sockets]:
        r = os.path.realpath(root)
        if p == r or p.startswith(r + os.sep):
            return what
        if r.startswith(p + os.sep):
            return f"a folder above {what}"
    if why := system_folder(path):
        return why
    # A `..` is refused whoever asks, however harmless where it leads (what is never shared is said
    # above, by where it leads): the folder is shown as it is written, and `~/Documents/../.cache`
    # reads as a folder of Documents; and it can't be shown by its text without the `..` either,
    # which is another folder than bwrap mounts where a step before the `..` is a link (CR1.5-16).
    if ".." in os.path.expanduser(path).split(os.sep):
        return DOTDOT
    return "" if readable else BUS_UNREADABLE


# -------------------------------------------------------------------------- secrets (R17.3.1, review 2 F8)

def _secret_roots() -> list[tuple[str, str]]:
    """(folder, what it holds) for the folders a *review* may not grant, nor anything inside or above
    them: browsers' and mail clients' profiles, other sandboxes' data (Flatpak's and Snap's apps
    keep theirs here, as AppKata's keep theirs in folders already never shared), credentials for
    clouds, forges and registries, and password stores. The user's own picker may grant them, with
    a warning; a review can't (R17.3.1). The goals promise "secrets stay private"; the never-shared
    list covered ~/.ssh and ~/.gnupg alone (review 2, F8).

    CR1.5-8: of browsers and mail clients the list had Firefox and Thunderbird alone, while R17.3.1
    says "browsers' and mail clients' profiles". A Chromium-family profile lies beside the
    browser's NativeMessagingHosts folder, not above it, so no list named it, and a review's
    `Sandbox folders: ~/.config/google-chrome/Default:ro` was granted as asked, with no warning:
    the history, the bookmarks and the form data in clear, and the cookies and saved logins too
    where the browser has no keyring to encrypt them with. So the family's data folders are here
    whole (their top stays never shared, as the folder above the manifests: that answer comes
    first), with the Firefox forks', Tor Browser's, Evolution's and GNOME Online Accounts'."""
    home = os.path.expanduser("~")
    h = lambda *parts: os.path.join(home, *parts)      # noqa: E731
    browser = "a browser's profiles and saved logins"
    roots = [(h(".mozilla", "firefox"), "Firefox's profiles and saved logins"),
             (h(".config", "mozilla", "firefox"), "Firefox's profiles and saved logins"),      # where it keeps them by the XDG rule
             *[(h(fork), browser) for fork in (".librewolf", ".waterfox", ".floorp", ".zen")],
             (h(".local", "share", "torbrowser"), "Tor Browser and its profile"),
             *[(h(".config", *parts), browser) for parts in _CHROMIUM_FAMILY],
             (h(".thunderbird"), "Thunderbird's mail and saved logins"),
             (h(".config", "evolution"), "Evolution's mail and accounts"),
             (h(".local", "share", "evolution"), "Evolution's mail and accounts"),
             (h(".config", "goa-1.0"), "your online accounts' sign-ins"),
             (h(".var", "app"), "other apps' sandboxed data (Flatpak)"),
             (h("snap"), "other apps' sandboxed data (Snap)"),
             (h(".aws"), "cloud credentials"), (h(".azure"), "cloud credentials"), (h(".config", "gcloud"), "cloud credentials"),
             (h(".kube"), "cluster credentials"), (h(".docker"), "registry credentials"),
             (h(".config", "gh"), "your GitHub token"), (h(".git-credentials"), "your git passwords"),
             (h(".netrc"), "saved passwords for servers"), (h(".npmrc"), "registry tokens"), (h(".pypirc"), "registry tokens"),
             (h(".cargo", "credentials.toml"), "registry tokens"), (h(".cargo", "credentials"), "registry tokens"),
             (h(".config", "rclone"), "cloud storage tokens"), (h(".vault-token"), "a Vault token"),
             (h(".password-store"), "your password store"), (h(".local", "share", "keyrings"), "your keyring"),
             (h(".local", "share", "kwalletd"), "your KDE wallet")]
    return _moved(roots, home)             # ...and where $XDG_CONFIG_HOME and $XDG_DATA_HOME put them (CR1.5-17)


def secret_folder(path: str) -> str:
    """What a folder holds when it is (inside, or above) one of :func:`_secret_roots`, else ""."""
    if path == "$cwd" or not os.path.isabs(os.path.expanduser(path)) or UNSHOWN in _shown(path):
        return ""                        # no full path (a control character in it too): protected_folder() says so
    p = os.path.realpath(os.path.expanduser(path))
    for root, what in _secret_roots():
        r = os.path.realpath(root)
        if p == r or p.startswith(r + os.sep):
            return what
        if r.startswith(p + os.sep):
            return f"a folder above {what}"
    return ""


# The capabilities in the secrets class (R17.3.1, review 2 F8): what a review can never grant
SECRET_CAPS = {"secrets": ("Saved passwords", "a review can't grant the keyring, which holds every saved password"),
               "secrets-provide": ("Password service", "a review can't make an app the password service")}


def strip_secrets(gs: dict) -> tuple[dict, list[tuple[str, str]]]:
    """A review's grant set without its secret folders and keyring capabilities, and [(what, why)] for
    each dropped (R17.3.1)."""
    gs = normalize(gs)
    refused = [(p, f"a review can't grant {why}") for p in sorted(gs["folders"]) if (why := secret_folder(p))]
    for p, _ in refused:
        gs["folders"].pop(p)
    for c in sorted(gs["caps"] & set(SECRET_CAPS)):
        gs["caps"].discard(c)
        refused.append(SECRET_CAPS[c])
    return gs, refused


def refused_chips(refused: list) -> list[list]:
    """Summary chips for folders a review asked for and was refused (:func:`strip_secrets`)."""
    return [[f"{p} · refused: {why}", "ban", "warn"] for p, why in refused or []]


def _links_on_the_way(full: str) -> list[str]:
    """Each link followed on the way to the full path `full`, as the file the link is: the folder it
    lies in resolved, its own name kept; of a loop of links, the first forty."""
    todo, at, links = full.split(os.sep)[::-1], os.sep, []
    while todo:
        name = todo.pop()
        if name in ("", "."):
            continue
        if name == "..":
            at = os.path.dirname(at)
            continue
        step = os.path.join(at, name)
        try:
            target = os.readlink(step)
        except OSError:
            at = step
            continue
        links.append(step)
        if len(links) >= 40:
            break
        if target.startswith(os.sep):
            at = os.sep
        todo.extend(target.split(os.sep)[::-1])
    return links


def refused_folders(gs: dict, apps_root: str | None = None, own: Own | None = None) -> dict[str, str]:
    """Each folder of the grant set `gs` that is not shared, and why (R17.3.1): a never-shared one
    (:func:`protected_folder`), and one that a link in another folder of the set is on the way to.
    A link in a folder the app is given is the app's to make: with ~/Projects read-write and
    ~/Projects/sub/deep granted too, the app put a link where `sub` was, and what the link named was
    mounted at the next launch, the user's keys among it (CR1.5-40). The launcher drops a grant that
    no longer leads where it led when it was judged (:func:`folder_leads`); this is the rule for
    the judging itself, an install's or the user's Save that grants the folder, so that it doesn't
    take the app's link for the folder's place. The
    link is judged by where it lies, not by where it leads or who made it: the user's own link in
    a granted folder is refused the same way, and the folder it names can be granted itself."""
    gs = normalize(gs)
    out = {p: why for p in sorted(gs["folders"]) if (why := protected_folder(p, apps_root, own))}
    shared = {p: os.path.realpath(os.path.expanduser(p)) for p in gs["folders"] if p != "$cwd" and p not in out}
    for p in sorted(shared):
        links = _links_on_the_way(os.path.expanduser(p))
        for other, real in sorted(shared.items()):
            if other != p and any(link.startswith(real.rstrip(os.sep) + os.sep) for link in links):
                out[p] = f"a link in {other}, which the app can change, is on the way to it"
                break
    return out


def strip_protected(gs: dict, apps_root: str | None = None, own: Own | None = None) -> tuple[dict, list[tuple[str, str]]]:
    """A grant set without the folders that are not shared (:func:`refused_folders`), and [(path,
    why)] for each one dropped."""
    gs = normalize(gs)
    refused = sorted(refused_folders(gs, apps_root, own).items())
    for p, _ in refused:
        gs["folders"].pop(p)
    return gs, refused


def folder_leads(gs: dict, kept: dict | None = None) -> dict[str, str]:
    """Where each folder of the grant set `gs` leads, by the folder's name in the set: the place the
    host has it at, every link on the way followed, which a launcher bakes beside the folder and
    holds each launch to (R17.4). `kept`: the answers given when the folders' grants were judged,
    which stand for every folder still in the set; only a folder with none is asked now.

    Where a folder leads is judged when its grant is: at the install that takes it and at the
    user's own Save of the app's sandbox that adds it (a Save judges no folder the app already
    had: one is judged anew by taking it out and granting it again), and the install keeps the
    answers (its record's
    "sandboxLeads", install._sandbox_launcher). It was asked each time a launcher was written, and
    AppKata's start writes a launcher again whenever its text would differ -- which it did as soon
    as a link led a grant elsewhere, the place being part of the text. So the launch that dropped
    the grant was followed by a start that took the link for the folder's place: a tool given
    ~/src/proj/data and run once in ~/src/proj put a link to ~/Documents where `data` was, and read
    the user's documents there from AppKata's next start on (CR1.5-53). :func:`refused_folders`
    knows a link in another folder of the set, and an app can write elsewhere too: where a tool was
    run, a folder it was handed, another app's grant above its own. The working directory ("$cwd")
    is decided at each launch and has no answer here."""
    kept = kept if isinstance(kept, dict) else {}
    return {p: led if isinstance(led := kept.get(p), str) and led else os.path.realpath(os.path.expanduser(p))
            for p in sorted(normalize(gs)["folders"]) if p != "$cwd"}


# -------------------------------------------------------------------------- resolving sources (R17.3.2)

def _intersect_ports(ap, bp):
    """Least-privilege port combination. `None` means unrestricted (all ports), so intersecting it
    with a list yields that list (both sides allow those); two lists give their overlap."""
    if ap is None and bp is None:
        return None
    if ap is None:
        return sorted(set(bp))
    if bp is None:
        return sorted(set(ap))
    return sorted(set(ap) & set(bp))


def _narrower_mpris(a: str | None, b: str | None) -> tuple[bool, str | None]:
    """Two sets' MPRIS names as (whether any name is left to both, the name): None is every name, so
    the other's stands; of two names the one the other covers (`….chromium.*` covers `….chromium`
    and `….chromium.instance7`, as the proxy reads the suffix); and two that name different players
    leave none."""
    if a is None or b is None or a == b:
        return True, a if b is None else b
    covers = lambda wide, narrow: wide.endswith(".*") and (narrow == wide[:-2] or narrow.startswith(wide[:-1]))      # noqa: E731
    if covers(a, b):
        return True, b
    if covers(b, a):
        return True, a
    return False, None


def intersect(a: dict, b: dict) -> dict:
    """The least-privilege combination of two grant sets, across Trusts (R17.3.2): strictest level; a
    folder only if both grant it (read-write only if both do); network/sound/devices/caps the
    intersection, and of two MPRIS names the narrower, with no media keys where they name different
    players; execute-deny if either denies.

    `off` means no sandbox — everything allowed — so it adds no limit of its own: off ∩ X is X. (Its
    grant set is empty only because Off has nothing to configure; taking that literally made a review
    saying "off" strip every grant from the other reviewers' choice.)"""
    a, b = normalize(a), normalize(b)
    if a["level"] == "off":
        return b
    if b["level"] == "off":
        return a
    folders = {}
    for p in set(a["folders"]) & set(b["folders"]):
        folders[p] = "rw" if a["folders"][p] == "rw" and b["folders"][p] == "rw" else "ro"
    caps = a["caps"] & b["caps"]
    named, name = _narrower_mpris(a["mpris_name"], b["mpris_name"])
    if not named:
        caps = caps - {"mpris"}
    return dict(
        level=stricter(a["level"], b["level"]),
        folders=folders,
        network=a["network"] and b["network"],
        ports=_intersect_ports(a["ports"], b["ports"]),
        sound=a["sound"] & b["sound"],
        devices=a["devices"] & b["devices"],
        caps=caps,
        mpris_name=name if "mpris" in caps else None,
        exec_deny=a["exec_deny"] or b["exec_deny"],
        write_app=a["write_app"] and b["write_app"],
    )


def default_template(is_cli: bool, reviewed: bool, unreviewed_default: dict | None = None) -> dict:
    """The default sandbox config by app kind and review state (R17.3.3). A reviewed app with no
    `Sandbox` line of its own uses the fixed baseline — `standard` for a GUI app, `cli-tool` for a
    CLI tool. An unreviewed app uses `unreviewed_default` (the user's Settings → Sandbox default for
    the kind, R17.15) when given, else `strict` for a GUI app and `cli-tool` for a CLI tool.

    `unreviewed_default` applies only to unreviewed apps: a user's chosen default never overrides the
    reviewed baseline, matching "Reviewed apps follow their review" in Settings → Sandbox.
    """
    if reviewed:
        return {"template": "cli-tool" if is_cli else "standard", "overrides": {}}
    if unreviewed_default:
        return dict(unreviewed_default)
    return {"template": "cli-tool" if is_cli else "strict", "overrides": {}}


def resolve(reviews: list[dict] | None = None, user: dict | None = None,
            is_cli: bool = False) -> tuple[str, dict]:
    """The grant set that applies and where it came from (R17.3.2, R17.11): the user's own choice wins;
    else the merged reviews (least-privilege across Trusts); else the default template by app kind.

    `reviews`: each Trust's sandbox config (from :func:`config_from_review`). `user`: a config the
    user chose, or None.
    """
    if user is not None:
        return ("user", grants_from_config(user))
    reviews = [r for r in (reviews or []) if r]
    if not reviews:
        return ("default", grants_from_config(default_template(is_cli, reviewed=False)))
    gs = grants_from_config(reviews[0])
    for r in reviews[1:]:
        gs = intersect(gs, grants_from_config(r))
    return ("reviews", gs)


def choose(user: dict | None, pinned: dict | None, reviews: list[dict], default: dict,
           is_cli: bool = False) -> tuple[str, dict, str]:
    """Which grant set applies to an app, as (source, grant set, template name) (R17.11):

    1. `user` — the config the user chose (install options or App Detail);
    2. `pinned` — the grant set the installed app has been running with (`{"grants", "template"}`).
       Reviews **never** change an installed app's grants on their own: a newer or changed review only
       raises the review badge, and an update keeps the pinned grants, so access is never silently
       widened (A1.12.5);
    3. `reviews` — each Trust's sandbox config, merged least-privilege (a fresh install);
    4. `default` — the default config by app kind and review state (R17.3.3).
    """
    if user is not None:
        return "user", grants_from_config(user), user.get("template", "custom")
    if pinned and pinned.get("grants"):
        return "pinned", normalize(pinned["grants"]), pinned.get("template", "custom")
    reviews = [r for r in reviews if r]
    if reviews:
        _, gs = resolve(reviews=reviews, is_cli=is_cli)
        # A review narrows freely, but never turns the sandbox off by itself: where the merged reviews
        # say Off, the reviewed baseline (`default`) applies and the dialogs offer "Use theirs"
        # (R17.3.2; review 2, F8: one Trust's `Sandbox: off` ran a fresh install unsandboxed).
        if gs["level"] != "off":
            return "reviews", gs, (reviews[0].get("template", "custom") if len(reviews) == 1 else "custom")
    return "default", grants_from_config(default), default.get("template", "strict")


# -------------------------------------------------------------------------- UI summaries

# capability/device → (chip label, icon name from the app's icon set) for the summary chips. A
# chip says what the Sandbox dialog's switch for it says, word for word: one capability, one name
# on every screen (CR1.9-32: two chips had words of their own, "Secrets" and "Keep screen awake")
_CAP_CHIP = {"notifications": ("Notifications", "info"), "inhibit": ("Keep the screen awake", "clock"),
             "tray": ("Tray icon", "panel"), "mpris": ("Media keys", "play"),
             "secrets": ("Saved passwords", "key"), "secrets-provide": ("Password service", "key")}
_DEVICE_CHIP = {"camera": ("Camera", "panel")}


def summary_chips(gs: dict, apps_root: str | None = None, template: str | None = None, own: Own | None = None) -> list[list]:
    """Plain-language chips [label, icon, tone] describing a grant set, for the install card, App
    Detail and the Sandbox dialog (A20/A21/C11). tone is "ok", "warn" or "track". `apps_root`: the
    app's install root, so a refused folder is the same one the launcher refuses (round two, R9: the
    chips checked the default root while the launcher checked the app's, and disagreed under a custom
    install folder), and `own` AppKata's other folders, as the launcher is told them (CR1.5-37).
    `template`: the template the set is named after; one made for a folder the user
    picks says "No folder yet" until it has one (review 2, F10).

    Every grant has a chip, so two sets that run differently never show the same chips (the owner's decision, Jan 1:
    X11 apps, which the card said only by its absence, and the media player's name, which it didn't say, have chips
    wherever a set is shown)."""
    gs = normalize(gs)
    if gs["level"] == "off":
        return [["No sandbox", "ban", "warn"]]
    out = [["Strict · private home", "lock", "ok"] if gs["level"] == "strict" else ["Standard", "shieldCheck", "ok"]]
    if template in FOLDER_TEMPLATES and gs["level"] != "strict" and not any(p != "$cwd" for p in gs["folders"]):
        out.append(["No folder yet", "folder", "warn"])
    refused = refused_folders(gs, apps_root, own)
    for path, mode in sorted(gs["folders"].items()):
        nice = "The folder it's run in" if path == "$cwd" else path
        if why := refused.get(path):                     # never shared, whoever asked (R17.3.1)
            out.append([f"{nice} · refused: {why}", "ban", "warn"])
            continue
        if secret_folder(path):                          # the user's own grant of a secret (R17.3.1): said plainly
            out.append([nice + ("" if mode == "rw" else " · read-only") + " · holds passwords or tokens", "warn", "warn"])
            continue
        out.append([nice + ("" if mode == "rw" else " · read-only"), "folder", "track"])
    out.append(["Network", "globe", "track"] if gs["network"] else ["No network", "ban", "track"])
    # Any sound grant binds the PipeWire/Pulse sockets, and neither stops a client from recording
    # (R17.8): play-only is said plainly, not shown as protection it isn't.
    if "record" in gs["sound"]:
        out.append(["Sound and microphone", "play", "track"])
    elif gs["sound"]:
        out.append(["Sound · can also record", "play", "warn"])
    for d in sorted(gs["devices"]):                 # (X11 apps by the Sandbox dialog's name for it)
        lab, ic = _DEVICE_CHIP.get(d, (DEVICE_LABELS.get(d, d.title()), "panel"))
        out.append([lab, ic, "track"])
    if "x11" not in gs["devices"]:                  # turning it off changes what runs (review 3, R3-15)
        out.append(["No XWayland", "ban", "track"])
    for c in sorted(gs["caps"]):
        lab, ic = _CAP_CHIP.get(c, (CAP_LABELS.get(c, c.title()), "gear"))
        out.append([lab, ic, "track"])
        if c == "mpris":
            out.append(_player_chip(gs["mpris_name"]))
    if gs["write_app"]:
        out.append(["Can change its own files", "warn", "warn"])
    return out


def summary(gs: dict, apps_root: str | None = None, template: str | None = None, own: Own | None = None) -> list[str]:
    """The chip labels alone (for comparisons and compact displays)."""
    return [c[0] for c in summary_chips(gs, apps_root, template, *(() if own is None else (own,)))]


def level_of(gs: dict) -> str:
    return normalize(gs)["level"]


# -------------------------------------------------------------------------- availability & AppArmor (17.10)

PROFILE_PATH = "/etc/apparmor.d/appkata-sandbox"
# bwrap needs the `userns` carve-out where AppArmor restricts unprivileged user namespaces
# (Ubuntu 24.04 / Mint 22). flags=(unconfined) so the profile only grants, never confines (R17.10).
# An AppArmor profile attaches to one executable path, so it names the bwrap that is really installed
# (resolved through symlinks); a profile for /usr/bin/bwrap does nothing for one in /usr/local/bin.
_PROFILE_TEMPLATE = (
    "abi <abi/4.0>,\n"
    "include <tunables/global>\n"
    "profile appkata-sandbox {bwrap} flags=(unconfined) {{\n"
    "  userns,\n"
    "  include if exists <local/appkata-sandbox>\n"
    "}}\n"
)
DEFAULT_BWRAP = "/usr/bin/bwrap"


def bwrap_path() -> str:
    """The bwrap the profile must name: the one every launcher runs (:func:`host_which`), with
    symlinks resolved."""
    found = host_which("bwrap")
    return os.path.realpath(found) if found else DEFAULT_BWRAP


def profile_text(bwrap: str | None = None) -> str:
    return _PROFILE_TEMPLATE.format(bwrap=bwrap or bwrap_path())


PROFILE_TEXT = profile_text(DEFAULT_BWRAP)       # the common case, as the docs show it
_RESTRICT_FLAG = "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
APPARMOR_DIR = "/etc/apparmor.d"

# A profile header that attaches to a bwrap: `profile NAME /usr/bin/bwrap flags=(...) {`, or the
# attachment alone. Rules inside a profile end with a comma, never with a brace, so a rule naming
# bwrap (glycin's `/{,usr/}bin/bwrap mr,`) doesn't match.
_ATTACH_RE = re.compile(r"^\s*(?:profile\s+\S+\s+)?(\S*bin/bwrap)\s*(?:flags=\([^)]*\)\s*)?\{", re.M)

_userns_cache: bool | None = None
_userns_failed_at = 0.0
# A failed probe is asked again after this long: a timeout once mustn't stand for the session (F16).
PROBE_RETRY_S = 60.0
_nested_cache: bool | None = None


def have_tools() -> bool:
    """Whether this system can sandbox at all: bwrap is all a launcher needs. xdg-dbus-proxy only gives
    a Standard app its filtered session bus, and without it the app still runs sandboxed, with no bus
    (:func:`have_bus_filter`; review 2, F12: a missing proxy left every app, Strict too, unsandboxed).
    The bwrap a launcher can run (:func:`host_which`), not just any on AppKata's own PATH."""
    return bool(host_which("bwrap"))


# The xdg-dbus-proxy the launcher runs (R17.5): the one its PATH finds, every link followed, where
# that is under /usr, the one tree the proxy's own sandbox holds, and named xdg-dbus-proxy, so the
# folder it is run from by name holds that file. The launcher's start_proxy matches this pattern in
# a `case`, whose `*` matches across slashes as fnmatch's does, so AppKata's own check and the
# launcher keep one rule (PR #694's review, P3-B1: AppKata counted whatever proxy its PATH found,
# the launcher refused one outside /usr, and every Standard app exited 1 where none would have run
# with no bus and said why).
BUS_FILTER_AT = "/usr/*/xdg-dbus-proxy"


def bus_filter(path: str | None = None) -> tuple[str, bool]:
    """The xdg-dbus-proxy `path` finds first (AppKata's own PATH when None), every link followed, and
    whether the launcher runs it (:data:`BUS_FILTER_AT`); ("", False) where it finds none. One the
    launcher wouldn't run counts as none: a Standard app runs with no session bus, and Settings and
    App Detail name the file (:func:`tools_hints`)."""
    found = shutil.which("xdg-dbus-proxy") if path is None else shutil.which("xdg-dbus-proxy", path=path)
    if not found:
        return "", False
    real = os.path.realpath(found)
    return real, fnmatch.fnmatchcase(real, BUS_FILTER_AT)


def have_bus_filter() -> bool:
    """Whether an xdg-dbus-proxy the launcher runs is here to give a Standard app its filtered session
    bus (R17.5; :func:`bus_filter`)."""
    return bus_filter()[1]


# each tool the sandbox uses -> the package that brings it (the same name on apt and dnf)
TOOL_PACKAGES = {"bwrap": "bubblewrap", "xdg-dbus-proxy": "xdg-dbus-proxy"}


def missing_tools() -> list[str]:
    """The packages of the sandbox's tools this system lacks, in TOOL_PACKAGES' order, as
    :func:`have_tools` and :func:`have_bus_filter` say: xdg-dbus-proxy where none the launcher runs
    is here."""
    return [pkg for exe, pkg in TOOL_PACKAGES.items() if not (have_tools() if exe == "bwrap" else have_bus_filter())]


def tools_hints(missing: list[str], elsewhere: str = "") -> dict:
    """What Settings → Sandbox ("system") and App Detail say about missing tools (R17.10): every
    sandbox needs bubblewrap; a Standard app's desktop services need xdg-dbus-proxy. Each names only
    what is missing, with the command that installs it. "app" is for an app that runs unsandboxed
    for it, "broken" for one that keeps its launcher and so can't start (review 2, F16). Empty when
    nothing is missing. `elsewhere`: the xdg-dbus-proxy the PATH finds where the launcher won't run
    it (:func:`bus_filter`), named in place of "isn't installed" (PR #694's review, P3-B1)."""
    if not missing:
        return {"system": "", "app": "", "broken": ""}
    from .platform import linux_family
    cmd = ("sudo dnf install " if linux_family() == "fedora" else "sudo apt install ") + " ".join(missing)
    elsewhere = elsewhere if "xdg-dbus-proxy" in missing else ""
    if "bubblewrap" in missing:
        what = ("bubblewrap isn't installed" if len(missing) == 1 else
                f"bubblewrap isn't installed, nor xdg-dbus-proxy under /usr (this PATH finds {elsewhere})" if elsewhere else
                "bubblewrap and xdg-dbus-proxy aren't installed")
        it = "it" if len(missing) == 1 else "them"
        return {"system": f"{what}, so apps run without a sandbox. Install {it} ({cmd}) and restart AppKata.",
                "app": f"Running unsandboxed: {what}. Install {it} ({cmd}) and restart AppKata to sandbox it.",
                "broken": f"Can't start: {what}, and it runs sandboxed. Install {it} ({cmd}), "
                          "or set its sandbox to Off to run it unsandboxed."}
    services = "notify, open links or files on this computer, or show a tray icon"
    if elsewhere:
        why = f"the xdg-dbus-proxy this PATH finds, {elsewhere}, is outside /usr, where the bus filter's own sandbox can't run it"
        fix = f"Install xdg-dbus-proxy ({cmd}), have the PATH find /usr/bin's first, and restart AppKata."
        return {"system": f"{why[0].upper()}{why[1:]}, so sandboxed apps get no desktop services: they can't {services}. {fix}",
                "app": f"Runs without desktop services: {why}, so it can't {services}. {fix}", "broken": ""}
    return {"system": f"xdg-dbus-proxy isn't installed, so sandboxed apps get no desktop services: they can't {services}. "
                      f"Install it ({cmd}) and restart AppKata.",
            "app": f"Runs without desktop services: xdg-dbus-proxy isn't installed, so it can't {services}. "
                   f"Install it ({cmd}) and restart AppKata.", "broken": ""}


def userns_restricted() -> bool:
    """Whether this kernel restricts unprivileged user namespaces (the AppArmor case, R17.10)."""
    try:
        with open(_RESTRICT_FLAG) as f:
            return f.read().strip() not in ("", "0")
    except OSError:
        return False


def userns_works(refresh: bool = False) -> bool:
    """A one-off `bwrap --unshare-user` probe: whether bwrap can create a user namespace (R17.10). A
    success stands for the session; a failure is asked again once PROBE_RETRY_S have passed, so one
    timeout doesn't stand for it (review 2, F16), while the UI's many reads of it stay cheap."""
    global _userns_cache, _userns_failed_at
    if _userns_cache is not None and not refresh and (_userns_cache or time.monotonic() - _userns_failed_at < PROBE_RETRY_S):
        return _userns_cache
    bwrap = host_which("bwrap") if OS == "linux" else None      # the one the launchers run, and no other
    if not bwrap:
        _userns_cache, _userns_failed_at = False, time.monotonic()
        return False
    try:
        p = subprocess.run(
            [bwrap, "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
             "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
             "--unshare-user", "--die-with-parent", "--", "/usr/bin/true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        _userns_cache = p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _userns_cache = False
    if not _userns_cache:
        _userns_failed_at = time.monotonic()
    return _userns_cache


def nested_userns_works(refresh: bool = False) -> bool:
    """Whether a program *inside* bwrap can make a user namespace of its own -- what Chromium's and
    Electron's own sandbox needs (R17.10.2). Ubuntu 25.04 and later confine bwrap's children with
    `unpriv_bwrap`, which denies them that, so there it is False (review 2, F2: shown on 26.04, where
    `unshare --user` inside a generated launcher failed). True wherever bwrap itself can't run, or the
    probe can't be made: nothing to adapt to then."""
    global _nested_cache
    if _nested_cache is not None and not refresh:
        return _nested_cache
    unshare = shutil.which("unshare") or ""
    if not userns_works(refresh) or not unshare.startswith("/usr/"):
        _nested_cache = True
        return True
    try:
        p = subprocess.run(
            [host_which("bwrap") or "bwrap", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
             "--symlink", "usr/bin", "/bin", "--proc", "/proc", "--dev", "/dev", "--unshare-user", "--die-with-parent",
             "--", unshare, "--user", "--map-root-user", "/usr/bin/true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        _nested_cache = p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _nested_cache = True
    return _nested_cache


def other_bwrap_profiles(bwrap: str | None = None) -> list[str]:
    """The AppArmor profiles other than AppKata's that attach to a bwrap, by file name: Ubuntu's own
    `bwrap-userns-restrict` since 25.04 (R17.10.2). Two profiles on one path don't combine -- with
    AppKata's loaded beside Ubuntu's, bwrap could create no user namespace at all, live and after a
    reboot (review 2, F2, shown on 26.04) -- so AppKata never installs its own beside one, and removes
    its own when one has arrived (an upgrade). Profiles a `disable/` link switches off don't count."""
    try:
        names = sorted(os.listdir(APPARMOR_DIR))
    except OSError:
        return []
    try:
        disabled = set(os.listdir(os.path.join(APPARMOR_DIR, "disable")))
    except OSError:
        disabled = set()
    mine = os.path.basename(PROFILE_PATH)
    out = []
    for name in names:
        f = os.path.join(APPARMOR_DIR, name)
        if name == mine or name in disabled or not os.path.isfile(f):
            continue
        try:
            with open(f, errors="replace") as fh:
                text = fh.read(1 << 20)
        except OSError:
            continue
        if _ATTACH_RE.search(text):
            out.append(name)
    return out


def support_status() -> dict:
    """System support for sandboxing, for Settings → Sandbox (R17.15) and the per-app indicator.

    status: "ok" (works), "setup-needed" (restricted and the probe fails — needs the profile),
    "conflict" (AppKata's profile sits beside the system's own bwrap profile, as after an upgrade to
    Ubuntu 25.04+, and bwrap can't start: it needs removing, R17.10.2), "unsupported" (no bwrap),
    "n/a" (not Linux). `innerSandbox`: whether an app's own sandbox (Chromium, Electron) can run
    inside AppKata's here (R17.10.2). `busFilter`: whether xdg-dbus-proxy is here; `missing` and
    `toolsHint`/`appToolsHint`/`brokenHint`: the tools that aren't, and what the UI says of them
    (review 2, F12, F16)."""
    if OS != "linux":
        return {"status": "n/a", "tools": False, "restricted": False, "busFilter": False, "missing": [],
                "toolsHint": "", "appToolsHint": "", "brokenHint": ""}
    tools = have_tools()
    works = userns_works()
    missing = missing_tools()
    found, runs = bus_filter()
    hints = tools_hints(missing, found if found and not runs else "")
    base = {"tools": tools, "restricted": userns_restricted(), "profile": is_profile_installed(),
            "otherProfiles": other_bwrap_profiles(), "busFilter": have_bus_filter(), "missing": missing,
            "toolsHint": hints["system"], "appToolsHint": hints["app"], "brokenHint": hints["broken"]}
    if not tools:
        return {**base, "status": "unsupported"}
    if base["profile"] and base["otherProfiles"]:
        return {**base, "status": "conflict"}
    if works:
        return {**base, "status": "ok", "innerSandbox": nested_userns_works()}
    return {**base, "status": "setup-needed"}


def is_profile_installed() -> bool:
    return os.path.exists(PROFILE_PATH)


# The Wayland compositor known to withhold screen capture, the clipboard and input injection from an
# ordinary client: GNOME's mutter (R17.9; shown in the session image, nothing of the kind advertised).
# KDE's kwin hides screencast and fake input from untrusted clients but offers zwlr_data_control --
# the clipboard -- to every client (round seven, R7-1: kwin 5.27, a sandboxed app read what the user
# had copied), so a KDE session gets its own warning. Every other Wayland session gets the full one:
# the wlroots family was confirmed to leak (round 2), and a compositor this code has never heard of is
# not assumed safe. Round five, R5-1: this was a list of seven wlroots names, so sway started from a TTY
# (which sets no XDG_CURRENT_DESKTOP) and any compositor outside the list were reported as clear.
_CLEAR = ("gnome",)
_WLROOTS = ("sway", "hyprland", "wlroots", "river", "wayfire", "labwc", "niri")      # named in the wording


def given_display(env=None) -> str:
    """The display the launcher gives an app in this environment (R17.9): "wayland" when
    $WAYLAND_DISPLAY names a socket in the runtime folder -- the launcher's own test, `[ -e
    "$rt/$WAYLAND_DISPLAY" ]` -- else "x11" when $DISPLAY is set, else "". The warning asks this, not
    $XDG_SESSION_TYPE: a compositor started from a console keeps logind's "tty" there, and sway sets
    only WAYLAND_DISPLAY, DISPLAY and SWAYSOCK (review 3, R3-13: sway from a TTY got no warning)."""
    env = os.environ if env is None else env
    wd = env.get("WAYLAND_DISPLAY", "")
    rt = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if wd and os.path.exists(rt + "/" + wd):
        return "wayland"
    return "x11" if env.get("DISPLAY") else ""


# The Wayland globals that let an ordinary client capture the screen, read and change the clipboard,
# or inject input (R17.9). A compositor that offers one leaks it, whatever the desktop's name says:
# Budgie's and Phosh's sessions list GNOME but run wlroots compositors (review 2, F7).
LEAKING_GLOBALS = {
    "zwlr_screencopy_manager_v1": "capture", "ext_image_copy_capture_manager_v1": "capture",
    "zwlr_data_control_manager_v1": "clipboard", "ext_data_control_manager_v1": "clipboard",
    "zwp_virtual_keyboard_manager_v1": "input", "zwlr_virtual_pointer_manager_v1": "input",
    "org_kde_kwin_fake_input": "input",
}


def compositor_globals(env=None, timeout: float = 2.0) -> set[str] | None:
    """The interfaces the Wayland compositor offers an ordinary client, from one registry round trip
    on the socket the launcher binds (R17.9; review 2, F7: the desktop's name was used instead). None
    when there's no Wayland socket or it doesn't answer. AppKata asks as an ordinary client itself,
    which is what a sandboxed app is to the compositor until the security-context protocol (R17.18)."""
    import socket as _socket
    import struct
    env = os.environ if env is None else env
    wd = env.get("WAYLAND_DISPLAY", "")
    path = (env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") + "/" + wd
    if not wd or not os.path.exists(path):
        return None
    try:
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as c:
            c.settimeout(timeout)
            c.connect(path)
            # wl_display (object 1): get_registry (opcode 1, new id 2), then sync (opcode 0, new id 3)
            c.sendall(struct.pack("=IIIIII", 1, (12 << 16) | 1, 2, 1, (12 << 16) | 0, 3))
            buf, names = b"", set()
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    return None
                buf += chunk
                while len(buf) >= 8:
                    obj, word = struct.unpack_from("=II", buf)
                    size, op = word >> 16, word & 0xFFFF
                    if size < 8:
                        return None
                    if len(buf) < size:
                        break
                    msg, buf = buf[8:size], buf[size:]
                    if obj == 2 and op == 0:          # wl_registry.global(name, interface, version)
                        n = struct.unpack_from("=I", msg, 4)[0]
                        names.add(msg[8:8 + n - 1].decode(errors="replace"))
                    elif obj == 3 and op == 0:        # wl_callback.done: every global has been sent
                        return names
                    elif obj == 1 and op == 0:        # wl_display.error
                        return None
    except (OSError, struct.error):
        return None


def compositor_leaks(env=None) -> set[str] | None:
    """Which of capture, clipboard and input the compositor's globals leak; None when unread."""
    names = compositor_globals(env)
    return None if names is None else {LEAKING_GLOBALS[n] for n in names if n in LEAKING_GLOBALS}


X11_WARNING = {"session": "x11",
               "text": "On X11 the sandbox protects your files, but an app can still capture the screen, read the "
                       "clipboard and send keystrokes to other windows. Log into a GNOME Wayland session to close "
                       "this (KDE's closes all but the clipboard), or accept it per app."}


def session_warning() -> dict:
    """The display-leak warning for the display a sandboxed app is given (R17.9): on X11, and on any
    Wayland compositor other than GNOME/mutter, a sandboxed app can still screenshot, read the
    clipboard and inject input; on KDE the clipboard alone. The desktop's name gives the verdict;
    the compositor's globals can only add to it, never clear one (review 2, F7: Budgie:GNOME and
    Phosh:GNOME, wlroots compositors, were cleared by name). Returns {} when there's nothing to warn
    about: GNOME Wayland whose compositor offers nothing that leaks, or no display at all."""
    if OS != "linux":
        return {}
    given = given_display()
    desk = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if given == "wayland":
        name = desk.split(":")[0] if desk else ""
        leaks = compositor_leaks() or set()
        gnome, kde = any(c in desk for c in _CLEAR), "kde" in desk
        if gnome and not leaks:
            return {}
        if kde and not leaks - {"clipboard"}:
            return {"session": "wayland", "compositor": name, "leak": "clipboard",
                    "text": "On KDE the sandbox protects your files, the screen and your keystrokes, but an app "
                            "can still read and change the clipboard (KWin offers the clipboard-manager protocol "
                            "to every program). The fix (the Wayland security-context protocol) comes later."}
        if gnome and leaks == {"clipboard"}:
            return {"session": "wayland", "compositor": name, "leak": "clipboard",
                    "text": f"On {name} the sandbox protects your files, the screen and your keystrokes, but an app "
                            "can still read and change the clipboard (its compositor offers the clipboard-manager "
                            "protocol to every program). The fix (the Wayland security-context protocol) comes later."}
        where = (f"On {name} (a wlroots compositor)" if any(c in desk for c in _WLROOTS)
                 else f"On {name}" if name else "On this Wayland compositor")
        return {"session": "wayland", "compositor": name,
                "text": f"{where} the sandbox protects your files, but an app can still capture the "
                        "screen, read the clipboard and send keystrokes to other windows: only GNOME is "
                        "known to block all three. The fix (the Wayland security-context protocol) "
                        "comes later."}
    if given == "x11":
        return dict(X11_WARNING)
    return {}


def bus_warning() -> dict:
    """The abstract session-bus warning (R17.9; review 3, R3-8), or {} when there's nothing to say.
    The network grant shares the host's network namespace, and an abstract-namespace socket belongs
    to it: where dbus is 1.12 (Mint 21.3, Ubuntu 22.04, RHEL 9), a session bus started with
    dbus-run-session or dbus-launch is one, and an app with the network grant reaches it directly,
    past the filtering proxy (R17.5). A desktop's own login uses systemd's user bus, a path. An
    `abstract=` key counts in any place among an entry's keys, as the clients read it (_bus_keys;
    PR #694's review, P4-B1b), and an entry the clients don't read (` unix:…`) not at all."""
    if OS != "linux":
        return {}
    addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not any(key == "abstract" for key, _ in _bus_keys(addr)):
        return {}
    return {"text": "This session's bus listens on an abstract socket, which an app with network access can reach "
                    "directly: for such apps the bus filter doesn't hold. A session started by the desktop's own login "
                    "doesn't have this (it comes from dbus-run-session or dbus-launch); until then, keep apps you don't "
                    "trust offline."}


# What the one-time setup runs as root behind pkexec (R17.10): write and load the profile, then run
# the bwrap probe (userns_works') *as the user who asked* (pkexec sets PKEXEC_UID) -- loading a
# profile is not the goal, bwrap working for the user is. If it doesn't, the profile is unloaded and
# removed in the same run, so a failed setup leaves nothing behind (review 2, F2: on Ubuntu 26.04 a
# profile loaded beside Ubuntu's own left bwrap unable to start for anyone, and it stayed, across
# reboots). Its text is the same whatever the paths: the profile's file, its text and the bwrap are
# its arguments, $1 to $3, never part of the script (#689's review, P2-B2: bwrap's path was written
# into a heredoc, and one holding a line break and the heredoc's end ran what followed it as root).
SETUP_SCRIPT = (
    "set -e\n"
    'profile=$1 text=$2 bwrap=$3\n'
    'printf "%s" "$text" > "$profile"\n'
    'apparmor_parser -r "$profile"\n'
    'if [ -n "${PKEXEC_UID:-}" ] && command -v setpriv >/dev/null 2>&1; then\n'
    '  gid=$(getent passwd "$PKEXEC_UID" | cut -d: -f4)\n'
    '  if ! setpriv --reuid="$PKEXEC_UID" --regid="${gid:-$PKEXEC_UID}" --clear-groups -- "$bwrap" --ro-bind /usr /usr'
    ' --symlink usr/lib /lib --symlink usr/lib64 /lib64 --proc /proc --dev /dev --unshare-user --die-with-parent'
    ' -- /usr/bin/true >/dev/null 2>&1; then\n'
    '    apparmor_parser -R "$profile" >/dev/null 2>&1 || true\n'
    '    rm -f "$profile"\n'
    '    echo "the profile loaded, but bwrap still couldn\'t create a user namespace for you, so it was removed again" >&2\n'
    "    exit 3\n"
    "  fi\n"
    "fi\n")
# The paths an AppArmor profile's attachment names as they are: any other character is a glob (`*`,
# `{`, `[`), ends the name (white space) or the rule (a line break), so a bwrap whose real path
# holds one is refused before any prompt, saying why (#689's review, P2-B2).
_PROFILE_NAMES = re.compile(r"/[A-Za-z0-9._+/-]*")


def setup_command(bwrap: str | None = None) -> list[str]:
    """The one-time setup's command (:data:`SETUP_SCRIPT`, with its arguments), for pkexec to run as
    root. Raises SandboxError for a bwrap whose real path a profile can't name as it is."""
    bwrap = bwrap or bwrap_path()
    if not _PROFILE_NAMES.fullmatch(bwrap):
        raise SandboxError(f"bwrap's path, {bwrap!r}, must have only letters, digits and . _ + - / for an AppArmor profile "
                           "to name it, so its profile isn't set up (install bubblewrap from your system's packages, "
                           "sudo apt install bubblewrap, and restart AppKata)")
    return ["/bin/sh", "-c", SETUP_SCRIPT, "appkata-setup", PROFILE_PATH, profile_text(bwrap), bwrap]


def _run_privileged(command: list[str], what: str) -> None:
    """Run `command` as root behind pkexec's one prompt. pkexec is the system's (:data:`HOST_PATH`),
    never one first on AppKata's own PATH, where a login's ~/.local/bin comes first (#689's review,
    P2-B2)."""
    pkexec = shutil.which("pkexec", path=HOST_PATH)
    if not pkexec:
        raise SandboxError("pkexec isn't available to ask for administrator rights")
    try:
        p = subprocess.run([pkexec, *command], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise SandboxError(f"couldn't run the {what}: {e}") from None
    if p.returncode == 126:
        raise SandboxError("the administrator prompt was dismissed")      # pkexec: not authorized / cancelled
    if p.returncode == 127:
        raise SandboxError("pkexec isn't available to ask for administrator rights")
    if p.returncode != 0:
        raise SandboxError((p.stderr or p.stdout or f"the {what} failed").strip().splitlines()[-1])


def install_profile() -> bool:
    """Write and load the AppArmor profile behind a single pkexec prompt (R17.10). Returns True on
    success. Raises SandboxError on failure (declined, no pkexec, parser error, the user's bwrap
    still refused -- then nothing is left installed), and refuses outright where the system has its
    own profile for bwrap (Ubuntu 25.04+, R17.10.2): AppKata's beside it would break bwrap."""
    if OS != "linux":
        raise SandboxError("AppArmor setup is only needed on Linux")
    if others := other_bwrap_profiles():
        raise SandboxError(f"this system has its own AppArmor profile for bwrap ({', '.join(others)}); "
                           "a second profile beside it would stop bwrap working, so none is installed")
    _run_privileged(setup_command(), "AppArmor setup")
    # The script checked as the user; check again from here, in case this process differs.
    if not userns_works(refresh=True):
        raise SandboxError("the AppArmor profile loaded, but bwrap still can't create a user namespace here")
    nested_userns_works(refresh=True)
    return True


def remove_profile() -> bool:
    """Unload and delete AppKata's AppArmor profile behind a single pkexec prompt: the repair for
    status "conflict", AppKata's profile left beside the system's own after an upgrade (R17.10.2)."""
    if OS != "linux":
        raise SandboxError("AppArmor setup is only needed on Linux")
    _run_privileged(["/bin/sh", "-c", 'apparmor_parser -R "$1" >/dev/null 2>&1 || true\nrm -f "$1"\n', "appkata-repair", PROFILE_PATH],
                    "AppArmor repair")
    userns_works(refresh=True)
    nested_userns_works(refresh=True)
    return True


class SandboxError(Exception):
    pass


# -------------------------------------------------------------------------- identity & homes (R17.6, R17.14)

def sandboxes_root() -> str:
    return os.path.join(data_dir(), "sandboxes")


def sandbox_home(app_id: str) -> str:
    """The app's private home, mounted over $HOME (R17.4)."""
    return os.path.join(sandboxes_root(), app_id)


def runs_sandboxed(rec: dict) -> bool:
    """Whether an installed app runs sandboxed: its install record names a launcher, and the
    launcher is there (R17.4). App Detail and the Apps list's R17.12 rule ask it through
    Backend._runs_sandboxed (review 3, R3-27: one read the file, the other only the record)."""
    lp = (rec or {}).get("launcher")
    return bool(lp and os.path.exists(lp))


def app_identity(app_id: str) -> str:
    """The app's stable identity, `io.appkata.<app>` (R17.6). It is also a D-Bus well-known name
    (`--own`) and the document portal's `by-app/<id>` folder, and a bus-name element may not start
    with a digit: xdg-dbus-proxy refuses `--own=io.appkata.7zip` and exits, leaving the app no bus
    at all. Such a slug gets a leading underscore (`io.appkata._7zip`); hyphens are accepted by both."""
    return f"io.appkata.{'_' if app_id[:1].isdigit() else ''}{app_id}"


def identity_path(app_id: str) -> str:
    """Where the app's `.flatpak-info` marker lives on the host. Deliberately *outside* its private home:
    the app can write anything in its home, so a marker there could be swapped for a symlink to a
    host file (bwrap resolves bind sources on the host side, so that file would be bound read-only at
    /.flatpak-info for the app to read, and the next regeneration would overwrite it). The sandbox
    never sees this folder.

    The markers have a folder of their own, `.identity/apps/`: a marker is named by the app's id,
    which is whatever the app's name makes it, and `.identity/` also holds AppKata's own files under
    fixed names (the shims' folder `bin`, the seccomp filter, the file-argument helper). Side by
    side, an app named "bin" had the shims' folder for its marker: its launcher couldn't be written,
    or, installed first, no app's could (CR1.5-13)."""
    return os.path.join(sandboxes_root(), ".identity", "apps", app_id)


def write_flatpak_info(app_id: str, network: bool = False) -> str:
    """The `.flatpak-info` identity marker (R17.6), written at launcher generation and bound in the
    *app's* root only. PipeWire/WirePlumber read it there (the app is a sandboxed client, R17.8), and
    GLib reads it to use the portals and -- from `[Context] shared=network` -- to report the network
    as available, so `network` says whether the app has it. The portals never see it: they look at
    the bus proxy's root, which has no marker, so the app is a host caller to them (R17.6.1).

    Written whole beside the target and renamed over it (:func:`_write_whole`), so a symlink at the
    target is replaced rather than followed. A marker left in the private home by an older AppKata
    is removed (unlinked, never followed)."""
    os.makedirs(sandbox_home(app_id), exist_ok=True)
    legacy = os.path.join(sandbox_home(app_id), ".flatpak-info")
    if os.path.lexists(legacy):
        os.unlink(legacy)
    path = identity_path(app_id)
    for folder in (os.path.dirname(os.path.dirname(path)), os.path.dirname(path)):       # .identity, then its apps/
        os.makedirs(folder, mode=0o700, exist_ok=True)
    return _write_whole(path, flatpak_info_text(app_id, network).encode(), 0o644)


def flatpak_info_text(app_id: str, network: bool = False) -> str:
    """The identity marker's text (:func:`write_flatpak_info`)."""
    return (f"[Application]\nname={app_identity(app_id)}\n\n"
            f"[Instance]\ninstance-id={app_id}\n"
            + ("\n[Context]\nshared=network;\n" if network else ""))


def remove_identity(app_id: str) -> None:
    """Remove the app's identity marker: it belongs with the launcher, not with the private home, so
    an uninstall that keeps the home (R17.14) leaves nothing behind in `.identity/apps/` (round two, R10)."""
    if os.path.lexists(identity_path(app_id)):
        os.unlink(identity_path(app_id))


def home_owner_path(app_id: str) -> str:
    """Where AppKata records which app (its URL) a private home belongs to: beside the homes, never
    inside one, so no sandbox sees or writes it."""
    return os.path.join(sandboxes_root(), ".owners", app_id)


def record_home_owner(app_id: str, url: str) -> None:
    """Say that the private home of `app_id` belongs to the app at `url` (R17.6). It outlives the
    install when an uninstall keeps the home (R17.14), so a later app with the same name can tell the
    home is not its own (review 2, F19)."""
    path = home_owner_path(app_id)
    try:
        with open(path) as f:
            if f.read().strip() == url:
                return
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    _write_whole(path, (url + "\n").encode(), 0o644)


def home_belongs_to_another(app_id: str, url: str) -> bool:
    """Whether a private home already exists for `app_id` and isn't the app at `url`'s: a home an
    uninstall kept, of an app with the same name from another Source. A home with no owner recorded
    (made before owners were) counts as another's -- the safe direction: the worst case is a
    reinstalled app starting with a fresh home under a new id, never an app reading another's."""
    if not os.path.isdir(sandbox_home(app_id)):
        return False
    try:
        with open(home_owner_path(app_id)) as f:
            return f.read().strip() != url
    except OSError:
        return True


def handed_path(app_id: str) -> str:
    """The file that says the app was handed files or folders through the document portal
    (R17.6.2): the file-argument helper makes it beside itself, named after the app's identity,
    before it hands the first one over (:data:`FORWARD_HELPER`'s `noted`). Outside every private
    home, in the folder no sandbox sees. :func:`revoke_documents` reads it and removes it."""
    return os.path.join(sandboxes_root(), ".identity", "handed", app_identity(app_id))


# What the document portal still holds for an app's identity is taken back from the host side, as
# it was handed over: every document the portal lists for the identity loses each permission the
# identity has on it. The document itself stays (another app may have been handed the same file).
# Run by the system's python3, which has python3-gi, as the file-argument helper is; AppKata's own
# Python has none. The portal is never started for the ask: a document handed over lasts as long
# as the portal's process (none is added "persistent"), so where no portal runs nothing is held.
# Exit 0: the identity holds nothing now; anything else: it couldn't be asked, or still holds one.
_REVOKE = """import sys
from gi.repository import Gio, GLib
ident = sys.argv[1]
GONE = ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner")
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)


def call(method, args, answer=None):
    return bus.call_sync("org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents", "org.freedesktop.portal.Documents",
                         method, args, GLib.VariantType(answer) if answer else None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None)


def held():
    return call("List", GLib.Variant("(s)", (ident,)), "(a{say})").unpack()[0]


try:
    docs = held()
except GLib.Error as e:
    if Gio.DBusError.is_remote_error(e) and Gio.DBusError.get_remote_error(e) in GONE:
        sys.exit(0)
    raise
for doc in docs:
    call("RevokePermissions", GLib.Variant("(ssas)", (doc, ident, ["read", "write", "grant-permissions", "delete"])))
sys.exit(1 if held() else 0)
"""


def revoke_documents(app_id: str) -> bool:
    """Take back every file and folder the app was handed through the document portal (R17.6.2,
    R17.14): when it is uninstalled, when it leaves Standard, and before an install is given a
    launcher under its id. The portal keeps what was handed over, with its permission, for as long
    as it runs (the login session), under the app's identity alone: an app uninstalled with its
    home removed frees its id (R17.6), and the next app of that name, from another Source, found
    every file the user had opened with the first one in its `doc/by-app` view, to read and to
    write (CR1.5-25; shown with the real portal, tests/test_sandbox_run.py). Nothing revoked a
    grant, at an uninstall or when the app went to Strict or Off.

    The portal is asked only where :func:`handed_path` says this AppKata's helper handed the app
    something, so an app that was handed nothing costs no process and no bus is touched for it.
    Returns whether the identity holds nothing now. False -- no python3 or python3-gi, no session
    bus, a portal that doesn't answer -- leaves the record in place, so the next call asks again,
    and is logged; the caller goes on."""
    record = handed_path(app_id)
    if OS != "linux" or not os.path.lexists(record):
        return True
    from .platform import apps_dir
    why = "no python3 where the launchers find theirs"
    try:
        if python := host_which("python3"):
            # -I: nothing of the folder AppKata was started in, nor of the user's own site, is loaded
            r = subprocess.run([python, "-I", "-c", _REVOKE, app_identity(app_id)], env={**child_env(), "PATH": host_path(apps_dir())},
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            why = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1] if r.returncode else ""
    except (OSError, subprocess.SubprocessError) as e:
        why = str(e) or type(e).__name__
    if why:
        log.warning("couldn't take back what %s was handed through the document portal: %s", app_identity(app_id), why)
        return False
    os.unlink(record)
    return True


def _give_folders_back(top: str) -> None:
    """Give the owner read, write and search back on every folder of the tree at `top`, `top`
    among them, so that what is in them can be removed. Each folder is opened as itself, by its
    name in the folder above that is already open and never through a link (O_NOFOLLOW), and its
    mode is changed through that descriptor: a link the app left in its home leads nowhere here,
    and nothing outside the tree changes. A file's own mode is left alone: removing a file asks
    its folder. A folder that can't be opened or changed is passed over."""
    stack: list[tuple[int, list[str]]] = []         # the folders open on the way down, each with its names still to visit

    def enter(name: str, parent: int | None = None) -> None:
        try:
            fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        except OSError:
            return
        try:
            mode = os.fstat(fd).st_mode
            if stat.S_ISDIR(mode):
                if mode & 0o700 != 0o700:
                    os.chmod(f"/proc/self/fd/{fd}", stat.S_IMODE(mode) | 0o700)
                inside = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=fd)
                try:
                    stack.append((inside, os.listdir(inside)))
                except OSError:
                    os.close(inside)
        except OSError:
            pass
        finally:
            os.close(fd)

    enter(top)
    while stack:
        fd, names = stack[-1]
        if names:
            enter(names.pop(), fd)
        else:
            os.close(stack.pop()[0])


def remove_sandbox_home(app_id: str) -> bool:
    """Remove the app's private home on uninstall (R17.14), its identity marker and, once the
    home is gone, its owner record. Returns whether the home is gone.

    A private home is its app's to write, so it can hold folders its owner may not open or change:
    Go's module cache is read-only by design, and `mkdir -p a/b; chmod 000 a` is one line for an
    app that means it. Such a tree was left in place without a word, the owner record was removed
    all the same, and a home with no owner is no app's (:func:`home_belongs_to_another`): the data
    the user asked to have deleted stayed, and not even the same app installed again was given it
    (CR1.5-20). Now the folders are made the owner's again (:func:`_give_folders_back`) and the
    removal tried once more; a home that still can't be removed whole keeps its owner record, so it
    stays that app's as a kept home does (R17.6), and the caller is told."""
    home = sandbox_home(app_id)
    shutil.rmtree(home, ignore_errors=True)
    if os.path.lexists(home):
        _give_folders_back(home)
        shutil.rmtree(home, ignore_errors=True)
    remove_identity(app_id)
    if os.path.lexists(home):
        log.warning("couldn't remove the private home %s whole: it stays, with its owner record", home)
        return False
    if os.path.lexists(home_owner_path(app_id)):
        os.unlink(home_owner_path(app_id))
    return True


# -------------------------------------------------------------------------- D-Bus proxy (R17.5)

# A tray icon's bus name is org.kde.StatusNotifierItem-<pid>-<n>. xdg-dbus-proxy only accepts a
# trailing `.*` as a wildcard (`StatusNotifierItem-*` is rejected as an invalid name and the proxy
# exits), so own the exact names an app gets in bwrap's pid namespace: the app is pid 2 (as in
# Flatpak) when exec'd straight, 3 when its AppRun runs it as a child -- and higher for every
# process the AppRun forked before that (a command substitution is one: round six, R6-3, shown with
# a watcher stand-in; the item then had pid 4 and no owned name). Pids 2..6 cover an AppRun that
# forks a few times; n counts icons.
_TRAY_OWNS = [f"--own=org.kde.StatusNotifierItem-{pid}-{n}" for pid in (2, 3, 4, 5, 6) for n in (1, 2, 3)]

_PORTAL = "org.freedesktop.portal.Desktop"
_PORTAL_PATH = "/org/freedesktop/portal/desktop"


def _portal_call(interface: str, obj: str = _PORTAL_PATH) -> str:
    return f"--call={_PORTAL}=org.freedesktop.portal.{interface}.*@{obj}"


def _service_rules(name: str, *paths: str, members: tuple[str, ...] = ("*",), also: tuple[str, ...] = (),
                   signals: bool = True) -> list[str]:
    """xdg-dbus-proxy rules that open a desktop service by its direct name the way the portal is
    opened: the service's own interface (named as its bus name is) on its own objects, and nothing
    else on that name. Never `--talk=NAME`, which is no grant of one service: the proxy gives it to
    the connection that owns NAME -- every object and interface that connection serves, by its
    unique name too, and every signal it broadcasts -- and on Cinnamon the owner of
    org.freedesktop.Notifications is the desktop's own shell. A `standard` app's "Notifications"
    chip reached org.Cinnamon.Eval that way, which ran a command as the user, outside the sandbox
    (CR1.5-3, shown on the Mint 22.3 desktop).

    Beside the interface: Introspectable on the same objects, which `gdbus call` and dbus-python
    type a call's arguments from (without it neither got a Notify to dunst: an int32 guessed for
    its uint32, no guess for its empty list) and Qt's QDBusInterface reads before it gives a
    property; the `also` calls; and the service's own broadcast signals (NotificationClosed,
    ActionInvoked), where `--talk` let every broadcast of the owner in.

    `members` narrows the interface to the calls a capability means, and `signals=False` leaves
    its broadcasts out, where the interface does more than that (the ScreenSaver's, below)."""
    rules = []
    for path in paths:
        rules += [f"--call={name}={name}.{member}@{path}" for member in members]
        rules.append(f"--call={name}=org.freedesktop.DBus.Introspectable.*@{path}")
        rules += [f"--call={name}={method}@{path}" for method in also]
        rules += [f"--broadcast={name}={name}.*@{path}"] if signals else []
    return rules


# What a tray library reads of the watcher before it registers its icon, as real ones were seen to
# (dbus-monitor on a test bus, then each behind a generated launcher): Qt 5.15 and 6.4 Introspect
# the watcher and ask for IsStatusNotifierHostRegistered through Properties.Get, and register no
# icon when either is refused; libayatana-appindicator 0.5.93 makes neither call. GetAll is what a
# GDBus proxy loads its properties with.
_WATCHER_PROPERTIES = ("org.freedesktop.DBus.Properties.Get", "org.freedesktop.DBus.Properties.GetAll")

# capability → the extra xdg-dbus-proxy arguments it adds (A1.2.3.14). Where a portal
# covers the need, the capability opens *both* roads -- the portal interface, which GLib/GTK apps
# take when they see /.flatpak-info, and the direct name the others use -- so the capability is the
# one switch, and an app without it has neither (round three, R3-6: the Notification and Inhibit
# portals were open to every Standard app, so an offline-editor with no "Notifications" chip still
# notified through GLib). A direct name is opened for its service alone (_service_rules).
# Wildcard owns use xdg-dbus-proxy's `.*` suffix (names below a prefix). Media keys' is what an
# app nobody named gets; a named one owns its own name alone (proxy_args).
#
# Keep the screen awake opens the ScreenSaver interface's inhibit pair alone, on both of the objects
# it is on, and none of its signals (CR1.5-44). The same interface has Lock, SetActive,
# SimulateUserActivity, GetActive, GetActiveTime, GetSessionIdleTime, Throttle and ActiveChanged:
# KDE's screen locker serves them (kwin 6.3, where Lock from a sandboxed app with the capability
# locked the screen), and GNOME's and Cinnamon's screensaver proxies declare them and answer
# NotSupported to all but the pair. An app keeping the screen awake makes those two calls alone.
_INHIBIT_MEMBERS = ("Inhibit", "UnInhibit")

# Saved passwords opens the Secret Service alone (CR1.5-43): its five interfaces on its object tree
# (the service at /org/freedesktop/secrets, and below it, as the specification puts them, the
# collections and their aliases, the items, sessions and prompts), the property calls clients make
# (libsecret reads every property through Properties and sets an item's label with Set), the listing,
# and the service's broadcast signals: a changed collection or item, and a prompt's Completed for a
# service that broadcasts it (gnome-keyring sends it to the caller alone, which always passes). Not
# `--talk=org.freedesktop.secrets`: gnome-keyring's connection also serves its own daemon interface
# (the session's SSH agent socket and control folder), its master-password interface on the
# service's own object, and the Secret portal's backend, which an app reached through that word.
_SECRETS, _SECRETS_TREE = "org.freedesktop.secrets", "/org/freedesktop/secrets/*"
_SECRET_INTERFACES = tuple(f"org.freedesktop.Secret.{i}" for i in ("Service", "Collection", "Item", "Session", "Prompt"))
_SECRET_SERVICE_RULES = [*(f"--call={_SECRETS}={i}.*@{_SECRETS_TREE}" for i in _SECRET_INTERFACES),
                         *(f"--call={_SECRETS}=org.freedesktop.DBus.{i}.*@{_SECRETS_TREE}" for i in ("Properties", "Introspectable")),
                         *(f"--broadcast={_SECRETS}={i}.*@{_SECRETS_TREE}" for i in _SECRET_INTERFACES if not i.endswith(("Item", "Session"))),
                         f"--broadcast={_SECRETS}=org.freedesktop.DBus.Properties.PropertiesChanged@{_SECRETS_TREE}"]
CAP_PROXY_ARGS = {
    "notifications": [_portal_call("Notification"), *_service_rules("org.freedesktop.Notifications", "/org/freedesktop/Notifications")],
    "inhibit": [_portal_call("Inhibit"), *_service_rules("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver", "/ScreenSaver",
                                                         members=_INHIBIT_MEMBERS, signals=False)],
    "tray": [*_service_rules("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher", also=_WATCHER_PROPERTIES), *_TRAY_OWNS],
    "mpris": ["--own=org.mpris.MediaPlayer2.*"],
    "secrets": _SECRET_SERVICE_RULES,
    "secrets-provide": ["--own=org.freedesktop.secrets"],
}

# The portal interfaces a sandboxed app may call (R17.5). The portals see the app as a *host* caller
# (the proxy's root carries no .flatpak-info, R17.6.1), and some portals trust a host caller with
# things a sandbox must not get: Background writes the caller's command into ~/.config/autostart,
# DynamicLauncher installs desktop entries, Camera/ScreenCast/RemoteDesktop/Screenshot/Location
# hand over devices and sessions without the sandbox's consent, Documents could export and share
# files, Realtime acts on any of the user's threads, Account reads the user's name and avatar.
# FileChooser is left out too: for a host caller it returns real paths the sandbox cannot open, so
# the app's own dialog is used instead, showing exactly what the sandbox sees (R17.6.3). What
# remains acts on the caller's behalf only, with the user in the loop where it matters, and is what
# a Flatpak app gets too -- except Notification and Inhibit, which come with their capabilities
# (CAP_PROXY_ARGS), so the summary's "Notifications" and "Keep the screen awake" chips are the truth,
# and NetworkMonitor and ProxyResolver, which come with the network grant (below).
# Properties (version probes) are not allowed either. What keeps each toolkit on its own file
# dialog, as shown with real apps behind generated launchers (scripts/test-sandbox.sh filedialogs,
# round four R4-5): GTK3 and Qt up to 6.4 never ask -- they take $XDG_RUNTIME_DIR/flatpak-info or
# GTK_USE_PORTAL as the sign of a sandbox, neither of which the launcher provides; GTK4 and Qt 6.5+
# read /.flatpak-info and do ask -- Qt keeps its own dialog whatever the proxy answers (6.8), GTK
# 4.14 fell back to its own when OpenFile was refused but GTK 4.18 shows none (round six, R6-4),
# so the launcher sets GDK_DEBUG=no-portals and GTK4 never asks.
# Chromium/Electron reads `version` first and cancels its dialog when OpenFile then fails, so for it
# the Properties denial is the one that matters -- keep both denied; nothing here needs `version`.
#
# Two of them tell of the host's network, and come with the network grant alone (CR1.5-28):
# NetworkMonitor says whether and how the host is connected, and ProxyResolver answers Lookup(uri)
# with the desktop's proxy for it -- GIO's resolver writes the proxy's user name and password into
# that answer where the desktop's setting has them. The launcher withholds the proxy variables from
# an app without the grant for that reason (_PROXY_PASSTHROUGH; R17.4), and to such an app the
# portal was the same settings by another road, with nothing else to gain from asking. GLib asks
# all the same, before every connection: build_launcher points it at its own resolver instead.
_PORTALS = ("OpenURI", "Settings", "Print", "Email", "NetworkMonitor", "ProxyResolver", "MemoryMonitor")    # as the filter lists them
NETWORK_PORTAL_INTERFACES = ("NetworkMonitor", "ProxyResolver")
PORTAL_INTERFACES = tuple(i for i in _PORTALS if i not in NETWORK_PORTAL_INTERFACES)                         # for every app on the bus
# the broadcast signals those interfaces emit (replies and the Request/Session signals, which are
# sent to the caller alone, always pass the proxy)
PORTAL_SIGNALS = ("Settings.SettingChanged", "NetworkMonitor.changed", "MemoryMonitor.LowMemoryWarning")


def portal_rules(network: bool = False) -> list[str]:
    """xdg-dbus-proxy `--call`/`--broadcast` rules for the Desktop portal: the interfaces above on
    the portal object -- the two of the host's network only for an app with the network grant --
    plus Request and Session objects (cancel, close), nothing else on that name."""
    opened = [i for i in _PORTALS if network or i not in NETWORK_PORTAL_INTERFACES]
    rules = [_portal_call(i) for i in opened]
    rules += [_portal_call("Request", f"{_PORTAL_PATH}/request/*"), _portal_call("Session", f"{_PORTAL_PATH}/session/*"),
              # the interface listing: `gdbus call` (xdg-open and the shim) types its arguments from it
              f"--call={_PORTAL}=org.freedesktop.DBus.Introspectable.*@{_PORTAL_PATH}"]
    rules += [f"--broadcast={_PORTAL}=org.freedesktop.portal.{s}@{_PORTAL_PATH}" for s in PORTAL_SIGNALS if s.split(".")[0] in opened]
    return rules


# The portals IBus and Fcitx provide for sandboxed apps: with them an app's input method works
# inside (review 2, F15; review 3, R3-18 -- the owner's decision, shown with real IBus in the
# `inputmethod` harness)
INPUT_METHOD_PORTALS = ("org.freedesktop.portal.IBus", "org.freedesktop.portal.Fcitx")


def proxy_args(gs: dict, app_id: str) -> list[str]:
    """The xdg-dbus-proxy filter arguments for a grant set: the safe part of the Desktop portal
    (with the network grant, what it says of the host's network too), the input-method portals
    and the app's own name, plus each granted capability (R17.5, R17.5.1)."""
    gs = normalize(gs)
    args = ["--filter", *portal_rules(gs["network"]), *[f"--talk={n}" for n in INPUT_METHOD_PORTALS], f"--own={app_identity(app_id)}"]
    for cap in sorted(gs["caps"]):
        # Media keys: to the proxy an own is a talk too, on every name the pattern covers, whoever
        # owns it. So the app's own MPRIS name alone where a review gave it; every player's name,
        # and so every other player, only where nobody did (CR1.5-36)
        args += [f"--own={gs['mpris_name']}"] if cap == "mpris" and gs["mpris_name"] else CAP_PROXY_ARGS.get(cap, [])
    return args


def uses_bus(gs: dict) -> bool:
    """Whether the level uses the session bus (Standard does; Strict adds no bus proxy, R17.4)."""
    return normalize(gs)["level"] == "standard"


# -------------------------------------------------------------------------- terminal injection (R17.4)

# A classic-BPF seccomp filter, handed to bwrap with --seccomp, that refuses the two ioctls a sandboxed
# program could use to type into the user's terminal (CVE-2017-5226): TIOCSTI (push input) and
# TIOCLINUX (its console cousin). This replaces bwrap's --new-session, which also guards against it but
# detaches the program from its terminal -- no /dev/tty, no resize or job-control signals -- breaking
# terminal tools. Flatpak does the same. Only the low 32 bits of the request are compared: the kernel's
# ioctl takes an unsigned int, so that is what it acts on. Each ABI a process can make syscalls through
# is covered (x86-64 incl. x32, i386 via int 0x80; aarch64, arm compat); others are allowed through, and
# the launcher falls back to --new-session on a machine whose native ABI isn't listed.
_TIOCSTI, _TIOCLINUX = 0x5412, 0x541C
_AUDIT_ARCH = {"x86_64": 0xC000003E, "i386": 0x40000003, "aarch64": 0xC00000B7, "arm": 0x40000028}
_IOCTL_NR = {"x86_64": (16, 0x40000000 | 514), "i386": (54,), "aarch64": (29,), "arm": (54,)}
_NATIVE = {"x86_64": ("x86_64", "i386"), "aarch64": ("aarch64", "arm")}


def seccomp_filter(machine: str | None = None) -> bytes | None:
    """The compiled filter for this machine's ABIs, or None where none is defined."""
    import struct
    machine = machine or os.uname().machine
    abis = _NATIVE.get(machine)
    if not abis:
        return None
    LD_W_ABS, JEQ, RET = 0x20, 0x15, 0x06
    ALLOW, DENY = 0x7FFF0000, 0x00050000 | 1            # SECCOMP_RET_ALLOW, SECCOMP_RET_ERRNO|EPERM
    prog: list = []                                      # (code, jt label|int, jf label|int, k), labels resolved below
    labels: dict = {}

    def op(code, k, jt=0, jf=0):
        prog.append([code, jt, jf, k])

    op(LD_W_ABS, 4)                                      # seccomp_data.arch
    for abi in abis:
        op(JEQ, _AUDIT_ARCH[abi], jt=f"abi:{abi}")
    op(RET, ALLOW)
    for abi in abis:
        labels[f"abi:{abi}"] = len(prog)
        op(LD_W_ABS, 0)                                  # seccomp_data.nr
        for nr in _IOCTL_NR[abi]:
            op(JEQ, nr, jt="check")
        op(RET, ALLOW)
    labels["check"] = len(prog)
    op(LD_W_ABS, 24)                                     # low 32 bits of args[1], the ioctl request
    op(JEQ, _TIOCSTI, jt="deny")
    op(JEQ, _TIOCLINUX, jt="deny")
    op(RET, ALLOW)
    labels["deny"] = len(prog)
    op(RET, DENY)
    out = b""
    for i, (code, jt, jf, k) in enumerate(prog):
        jt = labels[jt] - i - 1 if isinstance(jt, str) else jt
        jf = labels[jf] - i - 1 if isinstance(jf, str) else jf
        out += struct.pack("=HBBI", code, jt, jf, k)
    return out


def seccomp_path() -> str:
    """Where the filter lives on the host (outside every sandbox), written with the launchers."""
    return os.path.join(sandboxes_root(), ".identity", "seccomp-tty.bpf")


def write_seccomp_filter() -> str | None:
    data = seccomp_filter()
    if data is None:
        return None
    path = seccomp_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    return _write_whole(path, data, 0o644)


# -------------------------------------------------------------------------- file arguments (R17.6.2)

# Runs on the host, from the launcher, when the app was given arguments (R17.6.2). An argument naming a
# file or folder -- a path, a file:// URI, or an option's value (`--file=PATH`, `-oPATH` with a full
# path) -- becomes the path the app finds it at: inside a granted folder, the folder's own mount path
# plus the rest, unless the argument is that path as it is typed (a CLI tool's relative paths in its
# shared folder, an absolute path under the folder's own); outside every granted folder, the document
# portal's re-export of it (Documents.Add + GrantPermissions for a file, AddFull with the
# export-directory flag for a folder, what the file chooser portal does for a pick), at
# $XDG_RUNTIME_DIR/doc/<id>/<name>, where the launcher binds the app's by-app view. Done from the host
# side, it works whatever the portal makes of the sandbox's marker (R17.6.1). Review 2, F6: a relative
# path or `.` from a granted folder reached the private home; review 3, R3-17: a link outside the
# granted folders to a file inside one was passed by the link's path, which the app can't see; R3-16:
# option values and folders were never handed over. Prints the new arguments as data, one a line: a
# "=" first (so an empty argument is still a line), a backslash doubled and a line break as `\n`. The
# launcher reads them word by word and never evaluates them (CR1.5-31: they were printed shell-quoted
# and the launcher ran `eval "set -- $fwd"` on them, so whatever answered to the name python3 wrote a
# line of the launcher's shell). An argument that can't be handed over passes unchanged, and any
# failure of the whole leaves the launcher passing them all unchanged.
# The never-shared list wins over an argument (R17.3.1, R17.6.2; CR1.5-38, the owner's decision of
# 2026-11-23): the helper had no such list, so `tool .` from the home folder, `tool ~/.ssh` or the
# home dropped on a menu entry was exported whole, read-write, right after the launcher said the
# tool couldn't see it. The launcher gives it the list now: the folders of _protected_roots() and
# the private homes, as they are written (resolved here, at each launch), the runtime folder and
# the session bus's socket files as the launcher read them ($bussocks); the home folder is the
# helper's own to find. A file or folder that is one of them, inside one or above one is not handed
# over, judged by where it leads and by each link on the way there (`~/.ssh/config`, a link to a
# file kept elsewhere, is in `~/.ssh`: said so, where the link rule below would name the file it
# leads to as the one to give). The system's own places are not in the list: a file under
# /tmp is handed over like any other (R17.3.3). A folder is another matter (the owner's decisions
# of 2026-11-26, on #735): `tool /tmp`, `tool /proc` and `tool /etc` were exported whole, with
# every other program's sockets or every process's files in them. So an argument that is a folder
# and one of SYSTEM_PLACES, as it is written or as it resolves here, or a folder above one (`/`,
# `/var`), is handed over to no app. Nor is a folder in one of SYSTEM_LIVE (/proc, /sys, /dev,
# /run, /var/run), which hold the system's live state: `/proc/1` and `/proc/self` are a process's
# files, `/dev/shm` every program's shared memory, a folder of /run the system's sockets (the
# first rule alone left them to the argument). The runtime folder, which is in /run, keeps its
# own reason, and what is under SYSTEM_MEDIA is a stick or a disk of the user's, left to an
# argument as it is to a grant. A file in any system place is handed over, and so is a folder
# below the other places (`/tmp/build`, `/usr/share/doc`), which the user named and is no more
# than a folder of theirs. Each refusal is a line of the
# answer, "!" first and then what the launcher says after the app's name, on stderr.
# A file argument is never followed through a link (CR1.5-55, the owner's decision of 2026-11-25).
# A link is the app's to make wherever it can write, and stays on the disk longer than AppKata
# knows the app could write there: an app with ~/Documents read-write put a link to ~/.bashrc where
# report.md was, and the user's opening report.md handed the app ~/.bashrc, read-write (CR1.5-4); an
# app handed ~/proj did the same through the portal's file system (CR1.5-52); and a tool run once in
# ~/src/proj left a link there that `tool ~/src/proj/README.md`, run from elsewhere, was handed the
# target of, as an app was after the next login for a folder it had been handed (CR1.5-55). The
# first two were shut by counting the folders the app is shown now, and what the portal lists for
# it; nothing counts where it could write once. So no link is followed for an app: an argument whose
# path passes through one, at any step, the last included, is handed over as nothing and becomes no
# other path. It passes as typed, with a line that names the link and the file or folder it leads
# to, the path to give instead. That costs the user's own links (a file kept in a dotfiles folder,
# a link on the desktop to a file in a granted folder, which R3-17 had made the file's path there):
# accepted. Two things stand beside it. A link only root can have put there -- root's own, in a
# folder the user can't change, such as a system's /home -> /var/home or /bin -> usr/bin -- is no
# app's and is followed (root's own in a folder the user can change could be moved there by a
# rename, and counts as anyone's). And an argument that is, as it is typed, a path the app is shown
# -- a full path under a granted folder's own, a tool's relative path in its shared folder, neither
# with a ".." -- is left as typed and said nothing of, links and all: the app follows them itself,
# in its own view, where a link out of what it is shown leads nowhere (so a file in ~/Documents
# opens as before where ~/Documents is the user's link to another disk and the grant is of it).
# The kernel's own links under /proc are not followed either, and nothing is said of them:
# /dev/stdin, /dev/stdout and /dev/fd/3 lead through /proc/self/fd, which here is this helper's, and
# the app has its own by inheritance (`tool -o /dev/stdout` must not print a line of AppKata's).
# A bare word, with no "/" in it and neither "." nor "~" first, is a file argument when it names a
# file and never when it names a folder (CR1.5-15, the owner's decision of 2026-11-24): the helper
# can't know a program's own words, and `tool build` or `app help`, run where a folder of that
# name lies, got the folder handed over, read-write, and a path where its word was. `./build` or
# `build/` names the folder. And in its shared folder a tool's relative path stays as typed only
# while it stays in that folder: `../notes.txt` passed unchanged and reached nothing inside.
# What is handed over is the file or folder the argument leads to, opened by that path and named by
# it: the portal names a document after the file its descriptor reaches, so a link to a file
# outside every grant (~/notes.txt -> ~/sync/notes-2024.txt) reached the app under the link's own
# name, a path that isn't there (CR1.5-41).
# A folder handed over is the app's from then on, as a granted one is: the portal's file system
# lets the app make a link in it. An argument was judged by the folders the launcher shows alone,
# so an app handed ~/proj (`editor ~/proj`) put a link to another file of the user's where
# README.md was, and `editor ~/proj/README.md` at a later start handed it that file, read-write
# (CR1.5-52: the road CR1.5-4 shut for a granted folder, open through a folder argument). Now the
# portal is asked what the app holds (List, for its identity), each folder in that answer counts
# as one the app is shown, at the path its document has, and so does a folder handed over by an
# earlier argument of the same start: a file in one becomes its path in that folder's document
# (no second document is made for it). A link in one is followed no more than any other, since
# CR1.5-55. A file handed over can't be made a link: the portal refuses a link, and a folder, in a
# file's document. Where the portal doesn't answer that question nothing is handed over.
# Before the first file or folder is handed over, a file named after the app's identity is made in
# `handed/` beside this helper (handed_path): the portal keeps what an app was handed for the
# session, AppKata takes it back when the app is uninstalled or leaves Standard (revoke_documents),
# and it asks the portal only for an app this file names (CR1.5-25). Where the file can't be made
# nothing is handed over.
# argv: <app identity> <runtime dir> <the folder relative paths resolve in inside, or ""> [visible folder...]
#       -- <the session bus's socket files, one a line> [never-shared folder...] -- <arguments...>
FORWARD_HELPER = """import os, sys, urllib.parse
ident, rt, incwd, rest = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
sep = rest.index("--")
pairs = [(d, os.path.realpath(d)) for d in rest[:sep]]        # (where the app sees it, where the host has it)
rest = rest[sep + 1:]
sep = rest.index("--")
never = [os.path.normpath(n) for n in rest[1:sep] + [rt] + rest[0].split(chr(10)) if n]
args = rest[sep + 1:]
system = @SYSTEM_PLACES@        # the system's own places (R17.3.1): no folder argument hands one over whole
live = @SYSTEM_LIVE@            # ...nor a folder in one of these, which hold the system's live state
media = @SYSTEM_MEDIA@          # ...but what the desktop mounts for the user there
in_place = bool(incwd) and os.path.realpath(incwd) == os.path.realpath(os.getcwd())
said = []


def within(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def follow(path):
    # where `path` leads, as os.path.realpath() finds it, and each link followed on the way there,
    # as the file the link is: the folder it lies in resolved, its own name kept
    todo = os.path.join(os.getcwd(), path).split(os.sep)[::-1]
    at, links = os.sep, []
    while todo:
        name = todo.pop()
        if name in ("", "."):
            continue
        if name == "..":
            at = os.path.dirname(at)
            continue
        step = os.path.join(at, name)
        try:
            target = os.readlink(step)
        except OSError:
            at = step
            continue
        links.append(step)
        if len(links) > 40:
            raise OSError("too many links")
        if target.startswith(os.sep):
            at = os.sep
        todo.extend(target.split(os.sep)[::-1])
    return at, links


def roots(link):
    # whether only root can have put the link there: it is root's own, in a folder the user can't
    # change (one that is root's in a folder of the user's could be moved there by a rename)
    try:
        return os.lstat(link).st_uid == 0 and not os.access(os.path.dirname(link), os.W_OK)
    except OSError:
        return False


def shown(path, uri):
    # whether the argument is, as it is typed, a path the app is shown: a full path under a folder
    # the launcher shows it, by that folder's own path, or a tool's relative path in its shared
    # folder. Read by its text alone, no link followed, so never with a ".." in it
    if ".." in path.split(os.sep):
        return False
    if not os.path.isabs(path):
        return in_place and not uri
    return any(within(os.path.normpath(path), seen) for seen, _ in pairs)


def never_shared(real, links):
    # why the file or folder at `real`, reached through `links`, is handed to no app, or None
    # (R17.3.1): the home folder or a folder above it, or a never-shared folder, what is in one and
    # what is above one
    home = os.path.realpath(os.path.expanduser("~"))
    if real == home:
        return "your whole home folder is never shared with a sandboxed app"
    if within(home, real):
        return "it holds your whole home folder, which is never shared with a sandboxed app"
    if os.path.isdir(real):         # a system place whole, or a folder above one; a file in one is handed over
        for place in system:
            for spot in dict.fromkeys((place, os.path.realpath(place))):
                if real == spot:
                    return place + " is one of the system's own folders, and none of them is handed over whole"
                if within(spot, real):
                    return "it holds " + place + ", one of the system's own folders, and none of them is handed over whole"
    for root in never:              # where it leads now, and by its own name where it is a link
        for spot in (os.path.realpath(root), os.path.join(os.path.realpath(os.path.dirname(root)), os.path.basename(root))):
            if any(within(p, spot) for p in [real] + links):
                return root + " is never shared with a sandboxed app"
            if within(spot, real):
                return "it holds " + root + ", which is never shared with a sandboxed app"
    if os.path.isdir(real):         # a folder in a place that holds the system's live state, where it leads and by each link there
        at = [real] + links
        if not any(within(p, spot) for m in media for spot in (m, os.path.realpath(m)) for p in at):
            for place in live:
                if any(within(p, spot) for spot in (place, os.path.realpath(place)) for p in at):
                    return "it is in " + place + ", one of the system's own folders that hold its live state, and no folder in one is handed over"
    return None


def inside(real):
    for seen, host in pairs:
        if real == host or real.startswith(host + os.sep):
            return seen + real[len(host):]
    for seen, host in earlier():
        if real == host or real.startswith(host + os.sep):
            return seen + real[len(host):]
    return None


def as_file(arg):
    if arg.startswith("file://"):
        u = urllib.parse.urlsplit(arg)
        return (urllib.parse.unquote(u.path), True) if u.netloc in ("", "localhost") else (None, True)
    if "://" in arg:
        return None, False
    return arg, False


bus = None
known = False
held = None


def portal():
    global bus
    from gi.repository import Gio
    if bus is None:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus


def earlier():
    # the folders the app was handed whole and still holds, as the portal lists them for its
    # identity: (where the app sees it, where the host has it), like `pairs`. Asked once, when an
    # argument lies in no folder the launcher shows. False until the portal has answered.
    global held
    if held is None:
        held = False
        try:
            from gi.repository import Gio, GLib
            docs = portal().call_sync(
                "org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents", "org.freedesktop.portal.Documents",
                "List", GLib.Variant("(s)", (ident,)), GLib.VariantType("(a{say})"), Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
            found = []
            for doc in sorted(docs):
                host = os.fsdecode(bytes(docs[doc]).split(bytes(1))[0])
                seen = os.path.join(rt, "doc", doc, os.path.basename(host))
                if os.path.isdir(host) and os.path.isdir(seen) and not never_shared(os.path.realpath(host), []):
                    found.append((seen, os.path.realpath(host)))
            held = found
        except Exception:
            pass
    return held or []


def noted():
    # the file that says this app was handed something, made before the first hand-over
    global known
    if not known:
        if os.sep in ident or ident in ("", ".", ".."):
            raise OSError("no name for the record")
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "handed")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        open(os.path.join(folder, ident), "a").close()
        known = True


def export(path):
    from gi.repository import Gio, GLib
    noted()
    fdl = Gio.UnixFDList.new()
    i = fdl.append(os.open(path, os.O_RDONLY))
    res, _ = portal().call_with_unix_fd_list_sync(
        "org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents", "org.freedesktop.portal.Documents",
        "Add", GLib.Variant("(hbb)", (i, True, False)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 5000, fdl, None)
    doc = res.unpack()[0]
    perms = ["read"] + (["write"] if os.access(path, os.W_OK) else [])
    portal().call_sync("org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents", "org.freedesktop.portal.Documents",
                       "GrantPermissions", GLib.Variant("(ssas)", (doc, ident, perms)), None, Gio.DBusCallFlags.NONE, 5000, None)
    return os.path.join(rt, "doc", doc, os.path.basename(path))


def export_dir(path):
    from gi.repository import Gio, GLib
    noted()
    fdl = Gio.UnixFDList.new()
    i = fdl.append(os.open(path, os.O_PATH | os.O_DIRECTORY))
    perms = ["read"] + (["write"] if os.access(path, os.W_OK) else [])
    res, _ = portal().call_with_unix_fd_list_sync(       # 1: reuse an existing export, 8: export a directory
        "org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents", "org.freedesktop.portal.Documents",
        "AddFull", GLib.Variant("(ahusas)", ([i], 1 | 8, ident, perms)), GLib.VariantType("(asa{sv})"),
        Gio.DBusCallFlags.NONE, 5000, fdl, None)
    seen = os.path.join(rt, "doc", res.unpack()[0][0], os.path.basename(path))
    held.append((seen, path))           # the app's own from here on, for the arguments after this one too
    return seen


def hand(path, uri):
    if not os.path.exists(path):
        return None
    if not uri and os.sep not in path and path[:1] not in (".", "~") and os.path.isdir(path):
        return None                     # a bare word that names a folder: a program's own word as likely as a path
    if shown(path, uri):
        return None                     # already a path the app is shown, as typed: any link on it is the app's to follow
    try:
        real, links = follow(path)
    except OSError:
        return None
    link = next((link for link in links if not roots(link)), None)
    if link and within(link, "/proc"):
        return None                     # a descriptor of the process's own (/dev/stdin): the app has its own, and nothing is said
    seen = None if link else inside(real)
    if seen is not None:
        if in_place and not uri and not os.path.isabs(path) and within(real, os.getcwd()):
            return None                 # a tool's relative path that comes back into its shared folder: as typed
        if os.path.isabs(path) and os.path.normpath(path) == seen:
            return None                 # already the path the app sees
        new = seen
    else:
        try:
            why = never_shared(real, links)
            if link and not why:        # never followed for an app, wherever it leads (CR1.5-55)
                why = link + " is a link, and a file argument is never followed through one (give " + real + " instead)"
            if why:
                line = "runs sandboxed and isn't handed " + path + ": " + why + "."
                if line not in said:
                    said.append(line)
                return None
            if held is False:           # the portal didn't say what the app holds: nothing more is handed to it
                return None
            new = export(real) if os.path.isfile(real) else export_dir(real) if os.path.isdir(real) else None
        except Exception:
            return None
    if new is None:
        return None
    if path.endswith("/") and not new.endswith("/"):
        new += "/"
    return "file://" + urllib.parse.quote(new) if uri else new


def one(arg):
    path, uri = as_file(arg)
    new = hand(path, uri) if path else None
    return arg if new is None else new


out = []
for a in args:
    new = one(a)
    if new == a and a.startswith("--") and "=" in a:
        name, val = a.split("=", 1)
        new = name + "=" + one(val)
    elif new == a and a.startswith("-") and not a.startswith("--") and a[2:3] == "/":
        new = a[:2] + one(a[2:])
    out.append(new)
BS, NL = chr(92), chr(10)
lines = ["!" + line for line in said] + ["=" + a for a in out]
sys.stdout.buffer.write(os.fsencode("".join(line.replace(BS, BS + BS).replace(NL, BS + "n") + NL for line in lines)))
""".replace("@SYSTEM_PLACES@", repr(SYSTEM_PLACES)).replace("@SYSTEM_LIVE@", repr(SYSTEM_LIVE)).replace("@SYSTEM_MEDIA@", repr(SYSTEM_MEDIA))


def forward_path() -> str:
    """Where the file-argument helper lives on the host, written with the launchers."""
    return os.path.join(sandboxes_root(), ".identity", "forward-files.py")


def write_forward_helper() -> str:
    path = forward_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    return _write_whole(path, FORWARD_HELPER.encode(), 0o644)


# -------------------------------------------------------------------------- opening things on the host (R17.6.3)

# `xdg-open` as a sandboxed app sees it, first on its PATH. The desktop's own xdg-open would start the
# host's browser or viewer *inside* the sandbox -- a second Firefox with an empty profile, or nothing
# at all. This one asks the host through the OpenURI portal, which the proxy allows: a URL goes to
# the host's default handler; a file is passed as a file descriptor, and the portal opens the file
# it points to with a host program, asking the user which one as it does for a Flatpak app. That
# works for a file in a granted folder or the hand-over view, which have the same path on both
# sides; a file in the private home reaches the portal as $HOME/<x> -- the private home is mounted
# over $HOME -- where the host has no such file, so the portal refuses it (R17.6.3). GLib-based apps
# reach the same portal on their own (they read /.flatpak-info) -- but only because the launcher
# hides the host's desktop entries from them (R17.4): GLib prefers any handler it can find and asks
# the portal when there is none. Qt calls the portal itself when it sees the marker. This covers the
# rest -- Electron and anything else that runs xdg-open. Options go to the real xdg-open (usage,
# --version).
XDG_OPEN_SHIM = """#!/bin/sh
# Written by AppKata for its sandboxed apps (R17.6.3): opens links and files on the host
# through the OpenURI portal, instead of starting a host program inside the sandbox.
set -u
case "${1:-}" in ""|-*) exec /usr/bin/xdg-open "$@" ;; esac
if [ ! -S "${XDG_RUNTIME_DIR:-/nonexistent}/bus" ]; then      # no bus: its address leads nowhere (R3-33)
  case "${APPKATA_NO_BUS:-}" in                                 # a Standard app has none only where the launcher says why
    no-filter) echo "AppKata: the bus filter (xdg-dbus-proxy) isn't installed, so this app has no desktop services and can't open $1 on this computer (install xdg-dbus-proxy to give it them)." >&2 ;;
    address) echo "AppKata: this session's bus is at an address AppKata's bus filter can't reach (the launcher named it when the app started), so this app has no desktop services and can't open $1 on this computer." >&2 ;;
    *) echo "AppKata: this app runs Strict, with no desktop services, so it can't open $1 on this computer (App Detail > Sandbox to change that)." >&2 ;;
  esac
  exit 3
fi
case "$1" in
  file://*|/*|./*|../*) ;;
  *:*)
    if command -v gdbus >/dev/null 2>&1; then
      exec gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop \\
        --method org.freedesktop.portal.OpenURI.OpenURI "" "$1" '{}' >/dev/null
    elif command -v busctl >/dev/null 2>&1; then
      exec busctl --user call org.freedesktop.portal.Desktop /org/freedesktop/portal/desktop \\
        org.freedesktop.portal.OpenURI OpenURI 'ssa{sv}' "" "$1" 0 >/dev/null
    fi
    echo "AppKata: neither gdbus nor busctl is available to open $1 on the host" >&2; exit 3 ;;
esac
# The Python below exits 0 when the host opened the file (or is still asking), 4 when the host could
# not open it (said on stderr), 5 when the user cancelled; anything else is the call itself failing.
python3 - "$1" <<'PY'
import os, sys, urllib.parse
from gi.repository import Gio, GLib
target = sys.argv[1]
if target.startswith("file://"):
    target = urllib.parse.unquote(urllib.parse.urlsplit(target).path)
fdl = Gio.UnixFDList.new()
i = fdl.append(os.open(target, os.O_RDONLY))
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
# The call returns a Request at once; whether the host could open the file comes later, as the
# Request's Response signal (0 opened, 1 the user cancelled a chooser, 2 failed). Wait for it, as
# GLib does, so a file the host can't locate -- one in this app's private home -- is reported here
# rather than opening nothing in silence (round five, R5-6: shown with the real portal).
token = "appkata%d" % os.getpid()
req = "/org/freedesktop/portal/desktop/request/%s/%s" % (bus.get_unique_name()[1:].replace(".", "_"), token)
loop, result = GLib.MainLoop(), {}
def response(conn, sender, path, iface, signal, params):
    result["code"] = params.unpack()[0]
    loop.quit()
bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request", "Response", req, None,
                     Gio.DBusSignalFlags.NONE, response)
bus.call_with_unix_fd_list_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
    "org.freedesktop.portal.OpenURI", "OpenFile",
    GLib.Variant("(sha{sv})", ("", i, {"handle_token": GLib.Variant("s", token)})), None,
    Gio.DBusCallFlags.NONE, 30000, fdl, None)
GLib.timeout_add_seconds(120, loop.quit)       # a chooser may be up; past that, assume the host has it
loop.run()
code = result.get("code", 0)
if code == 2:
    print("AppKata: the host couldn't open %s. A file in this app's private home isn't visible outside the sandbox; "
          "keep it in a folder the app is given (App Detail > Sandbox) to open it on this computer." % sys.argv[1], file=sys.stderr)
    sys.exit(4)
sys.exit(5 if code == 1 else 0)
PY
st=$?
[ "$st" = 0 ] && exit 0
{ [ "$st" = 4 ] || [ "$st" = 5 ]; } && exit 1
echo "AppKata: couldn't ask the host to open $1 (is python3-gi installed?)" >&2; exit 3
"""

SHIMS_MOUNT = "/run/appkata"            # where the launcher binds the shims, first on the app's PATH


def shims_dir() -> str:
    """The host folder holding the programs the sandbox sees first on its PATH, written with the
    launchers, outside any private home."""
    return os.path.join(sandboxes_root(), ".identity", "bin")


def write_shims() -> str:
    d = shims_dir()
    os.makedirs(d, mode=0o755, exist_ok=True)
    _write_whole(os.path.join(d, "xdg-open"), XDG_OPEN_SHIM.encode(), 0o755)
    return d


# -------------------------------------------------------------------------- the launcher (R17.4)

# environment variables passed through from the host (theming, locale, session), set only when present
_ENV_PASSTHROUGH = (
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LC_NUMERIC", "LC_TIME", "TERM",
    "USER", "LOGNAME", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION",
    "GTK_THEME", "QT_QPA_PLATFORMTHEME", "QT_STYLE_OVERRIDE", "XCURSOR_THEME", "XCURSOR_SIZE",
    "GDK_SCALE", "GDK_DPI_SCALE", "QT_SCALE_FACTOR",
    # the user's regional formats, time zone, Qt's per-screen scaling (Plasma's X11 session sets it)
    # and input method: the session carries them, and an app without them looks or types wrong
    # (review 2, F15; review 3, R3-18 -- the owner's decision)
    "LC_MONETARY", "LC_PAPER", "LC_MEASUREMENT", "LC_ADDRESS", "LC_TELEPHONE", "LC_NAME", "LC_COLLATE",
    "LC_IDENTIFICATION", "TZ", "QT_SCREEN_SCALE_FACTORS", "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_ENABLE_HIGHDPI_SCALING",
    "GTK_IM_MODULE", "QT_IM_MODULE", "XMODIFIERS", "SDL_IM_MODULE",
)
# The proxy settings, passed only to an app with the network grant: they can carry the proxy's
# credentials, and only an app that has the network uses them (review 2, F15). The ProxyResolver
# portal is the same settings by another road, and follows the same grant (NETWORK_PORTAL_INTERFACES).
_PROXY_PASSTHROUGH = ("http_proxy", "https_proxy", "ftp_proxy", "all_proxy", "no_proxy",
                      "HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")
# DBUS_SESSION_BUS_ADDRESS is deliberately NOT passed through: the sandboxed app must reach the
# *filtered* proxy socket, so the launcher sets it explicitly to unix:path=$rt/bus after --clearenv
# (below). Passing the host address through would point the app at the real (unfiltered) bus address.

# The host commands a launcher runs by name -- before and around bwrap, as the user, outside every
# sandbox -- come from these folders alone, whatever PATH the launcher is started with. The user's
# own folders (~/bin, ~/.local/bin) come first on a login's PATH, and ~/bin is where AppKata's own
# command links go, each named after an app: with the caller's PATH, an app named python3, readlink
# or mktemp answered the launcher's own calls (CR1.5-31).
HOST_PATH = "/usr/local/bin:/usr/bin:/bin"
# Every command a launcher runs by name out there, the ones a shell usually has built in among them
# (one that hasn't looks them up like any other). No command link is ever made under one of these
# names (install.RESERVED_COMMANDS); tests/test_sandbox_adversarial.py runs launchers with these
# alone to be found, so a command added to the launcher's text is added here.
HOST_COMMANDS = ("bwrap", "xdg-dbus-proxy", "python3", "id", "mkdir", "stat", "mv", "date", "cat", "flock", "mktemp", "rm",
                 "dirname", "sleep", "readlink", "printf", "echo", "kill", "test", "[", "pwd", "true",
                 "timeout", "gdbus", "busctl")       # Password service's ask of the session bus (_PROVIDE_ASK, R17.5.1)


def host_path(apps_root: str | None = None) -> str:
    """The PATH a launcher written now sets for itself (R17.4): :data:`HOST_PATH`, and after it the
    folder of the bwrap AppKata finds when the system's folders hold none (one the user built, or
    a package manager of their own installed), so a sandbox AppKata reports as working still starts.
    The system's folders stay first, so that folder decides bwrap and nothing the system has. Never
    a folder whose bwrap is something in the install folder or the private homes: that is an app."""
    found = shutil.which("bwrap")
    if not found or shutil.which("bwrap", path=HOST_PATH):
        return HOST_PATH
    folder, real = os.path.dirname(os.path.abspath(found)), os.path.realpath(found)
    for root in ([apps_root] if apps_root else []) + [sandboxes_root()]:
        if (real + os.sep).startswith(os.path.realpath(root) + os.sep):
            return HOST_PATH
    return HOST_PATH if ":" in folder else f"{HOST_PATH}:{folder}"


def host_which(name: str, apps_root: str | None = None) -> str | None:
    """The host command `name` a launcher written now runs (R17.4), as its PATH (:func:`host_path`)
    finds it, or None; `apps_root` is the install folder, the default one when not given. Everything
    AppKata decides about bwrap asks this -- whether it is here, the bwrap the AppArmor profile names
    (R17.10), the probes that say the sandbox works and whether an app's own sandbox can run inside,
    the AppImage kind probe -- so each answer is about the very file the launchers run. They asked
    AppKata's own PATH, where a login's ~/.local/bin comes first: with a newer bwrap of the user's
    there, the setup profiled and the probe passed on that one while every launcher ran the
    system's, which no profile covered (#689's review, P1-4)."""
    if apps_root is None:
        from .platform import apps_dir
        apps_root = apps_dir()
    return shutil.which(name, path=host_path(apps_root))


def bwrap_answers_hold(apps_root: str) -> bool:
    """Whether what AppKata says of this system's bwrap -- :func:`have_tools`, the probes, the bwrap
    the profile names, each asked with the default install folder -- holds for the apps in
    `apps_root`: a launcher written for one finds that same bwrap, or none, as both do but where
    the system's folders hold no bwrap and the one AppKata found is inside `apps_root`, which a
    launcher there never runs (:func:`host_path`). With the install folder set to ~/bin and the
    user's own ~/bin/bwrap, Settings said the sandbox works, an install there was sandboxed, and
    its launcher stopped at "bubblewrap (bwrap) isn't installed" (#689's review, P2-B3)."""
    return OS != "linux" or host_which("bwrap", apps_root) == host_which("bwrap")


def support_status_in(apps_root: str | None) -> dict:
    """:func:`support_status` for the apps in `apps_root`: the install folder Settings names, for
    the system and a new install, or an installed app's own. Where a launcher there finds no bwrap
    (:func:`bwrap_answers_hold`), bubblewrap is missing for them, as on a system without one: the
    status is "unsupported", and the hints say so (R17.4, R17.10)."""
    st = support_status()
    if not apps_root or bwrap_answers_hold(apps_root):
        return st
    missing = ["bubblewrap"] + [m for m in st.get("missing", []) if m != "bubblewrap"]
    hints = tools_hints(missing)
    return {**st, "status": "unsupported", "tools": False, "missing": missing,
            "toolsHint": hints["system"], "appToolsHint": hints["app"], "brokenHint": hints["broken"]}


# The session's runtime folder and its bus, as the launcher finds them, and as AppKata's own ask of
# that bus finds them (password_service_withheld): the same words in both
_RT = 'rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"'
_UPSTREAM = 'upstream="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$rt/bus}"'

_LAUNCHER_HEADER = """#!/bin/sh
# Generated by AppKata for {name}. Do not edit — regenerated on update / settings change (R17.4).
set -eu
# What this script runs itself, before and around bwrap, runs on the host, as you, outside the
# sandbox: each command is the system's own, whatever PATH this was started with (R17.4).
PATH={path}; export PATH
id={id}
{rt}
home={home}
info={info}
appdir={appdir}
exe={exe}
# Without a session runtime folder (no logind session: ssh without one, cron, a bare container)
# nothing below can work -- the proxy socket, the display sockets and the document view all live
# there -- so say which folder is missing rather than fail on the first mkdir.
mkdir -p "$home" "$rt/appkata" || {{ echo "AppKata: can't use the session's runtime folder $rt (XDG_RUNTIME_DIR); the sandbox needs a logged-in session." >&2; exit 1; }}
# Where stderr goes (R14.2). Started by AppKata's Open, it is already this app's log.
# Started from the app menu, a file manager or a shortcut -- the desktop entry passes the word
# --appkata-menu first -- there is no terminal, so nothing would show a refused launch: stderr is
# appended to that same log, rotated at 2 MB like AppKata's own, under a dated line. Started any
# other way (a command link in a terminal or a script) it stays the caller's, so a tool's `2>file`
# and pipelines keep meaning what they say. $logging tells the run-time line below.
log={log}
logging=0
if [ /dev/fd/2 -ef "$log" ]; then
  logging=1
elif [ "${{1:-}}" = --appkata-menu ]; then
  shift
  mkdir -p "${{log%/*}}" 2>/dev/null || true
  if [ "$(stat -c %s "$log" 2>/dev/null || echo 0)" -gt 2097152 ]; then mv -f "$log" "${{log%.log}}-prev.log"; fi
  if printf -- '--- %s AppKata: starting %s (from the menu)\\n' "$(date '+%Y-%m-%d %H:%M:%S')" {qname} >> "$log" 2>/dev/null; then
    exec 2>>"$log"
    logging=1
  fi
fi
# bwrap is the sandbox. Without it the app can't run sandboxed, and AppKata never runs it any other
# way unasked (R17.10; review 2, F16), so say so rather than leave the shell's "not found".
command -v bwrap >/dev/null 2>&1 || {{ printf "AppKata: bubblewrap (bwrap) isn't installed, so %s can't run sandboxed here. Install it, or set its sandbox to Off in AppKata (App Detail > Sandbox).\\n" {qname} >&2; exit 1; }}
{bus}{cwd}{grants}{forward}{note}# The bwrap words decided at run time are prepended to "$@", ahead of the program and its own
# arguments, each word quoted -- so paths and values with spaces or glob characters stay whole.
set -- -- "$appdir/$exe" "$@"
"""

# The session bus (R17.5), read first, Standard apps only: the proxy filters it, and the working
# directory and the folder grants must never show the app its socket file, wherever that lies
# (R17.3.1): dbus-run-session and dbus-launch put it under /tmp, and a tool run in /tmp, or a grant
# of /tmp, showed the app the unfiltered bus (the review of PR #694, P1-2). $bussocks holds every
# socket file the address names, by bus_files()'s rule (PR #694's review, P2-1: the launcher read a
# plain `unix:path=` alone, so a list, `guid=` first or an escaped byte left the file shown): each
# `unix:` entry of a list, every `path=` among its keys (P3-B4: the first alone, and GIO takes the
# last of two), a key's name unescaped first, as GDBus reads it, and matched exactly (_bus_key; P6-1:
# matched as written, `pa%74h=`, which is GIO's `path=`, named no file, and a granted folder or a
# tool's working folder showed its socket), %XX unescaped as a byte, a path ending at an escaped NUL
# as libdbus and sd-bus end it (P3-B4: it counted as unreadable, and the cover never asked); each as `pwd -P` names folders, the
# way the working directory is compared, and a link as its target too; one a line. $busok is 0
# where an entry names a file the launcher can't read (a path that isn't absolute, a broken escape,
# a newline): no working directory and no granted folder is shown then. An abstract socket has no file;
# $busabs is 1 where an entry has an `abstract=` key, as bus_warning() reads it (_bus_keys). $busat is
# the bus the proxy is shown (R17.5), decided from the same keys, so in any order of them (PR #694's
# review, P4-B1a: a case on the whole address took `path=` or `abstract=` as the first key alone, and
# `unix:guid=…,path=…`, which libdbus and GIO read, got no proxy): "file" for one entry with one
# `path=`, absolute, with no escaped byte, and no `abstract=` ($busfile, bound alone for the proxy);
# "abstract" for one entry with `abstract=` and no `path=`; "" for any other, which the proxy can't be
# shown (a list, two paths, of which its GDBus takes the last, an escaped or relative path, a path
# with an abstract name, which no client takes, another transport). $busbare is 1 where a key has no
# `=` (a trailing or doubled comma leaves an empty one, a comma inside a path the rest of it) or
# nothing before it: the key loop skips such a key, as _bus_keys() does, but the proxy's GDBus refuses
# the entry whole, so it is shown nothing (PR #694's review, P5-1: it was given the path and failed
# every connection the app made, with no word; libdbus takes a trailing comma, so the file the path
# names stays in $bussocks). $busesc is 1 where a key's name or value has an escape GDBus can't read
# (a `%` not followed by two hex digits, or an escaped NUL), in whichever key it is: GDBus unescapes
# every name and value, and refuses the entry whole for one (PR #694's review, P5-1's harness:
# `guid=%zz` beside a path, or an abstract name with one, got a proxy that failed every connection,
# with no word; P6-2: so did `g%zz=1` beside a path, the name read alone was the value). libdbus
# takes such a name as written and connects to the path beside it, so its file stays in $bussocks.
_BUS_BLOCK = """# The session bus to filter. With no address set it is where a login session's bus is, which is
# where libdbus and GLib look too (and a default keeps `set -u` from aborting the launcher).
""" + _UPSTREAM + """
# Every socket file the address names, one a line: no working directory or folder of the app's may
# show one, wherever it lies (R17.3.1).
nl='
'
bussocks= busok=1 busabs= busbare= busesc= paths=0 busfile= rest="$upstream;"
while [ -n "$rest" ]; do
  e=${rest%%;*}; rest=${rest#*;}
  case "$e" in unix:*) ;; *) continue ;; esac
  keys="${e#unix:},"
  while [ -n "$keys" ]; do
    p=${keys%%,*}; keys=${keys#*,}
    for v in "${p%%=*}" "${p#*=}"; do
      case "$v" in *%00*|*%|*%?|*%[!0-9A-Fa-f]*|*%?[!0-9A-Fa-f]*) busesc=1 ;; esac
    done
    case "$p" in [!=]*=*) ;; *) busbare=1; continue ;; esac
    # The key's name as GDBus reads it, each %XX unescaped once, then matched exactly. An escaped
    # newline, which `$(...)` would drop, stands as a `%`, which neither name holds; a name it
    # can't unescape is neither.
    k=${p%%=*}
    case "$k" in *%*)
      n=$k; k=
      while [ -n "$n" ]; do
        case "$n" in
          %[0-9A-Fa-f][0-9A-Fa-f]*) x=${n#%}; x=${x%"${x#??}"}; n=${n#%??}
            case "$x" in 00) k=; break ;; 0[aA]) k="$k%" ;; *) k="$k$(printf "\\\\$(printf %o "$((0x$x))")")" ;; esac ;;
          %*) k=; break ;;
          *%*) k="$k${n%%"%"*}"; n=%${n#*%} ;;
          *) k="$k$n"; n= ;;
        esac
      done ;;
    esac
    case "$k" in
      abstract) busabs=1; continue ;;
      path) p=${p#*=}; paths=$((paths+1)); busfile=$p ;;
      *) continue ;;
    esac
    f=
    while [ -n "$p" ]; do
      case "$p" in
        %[0-9A-Fa-f][0-9A-Fa-f]*) x=${p#%}; x=${x%"${x#??}"}; p=${p#%??}
          case "$x" in 00) break ;; 0[aA]) busok=0; f=; break ;; esac
          f="$f$(printf "\\\\$(printf %o "$((0x$x))")")" ;;
        %*) busok=0; f=; break ;;
        *%*) f="$f${p%%"%"*}"; p=%${p#*%} ;;
        *) f="$f$p"; p= ;;
      esac
    done
    case "$f" in /*) ;; *) busok=0; continue ;; esac
    case "$f" in *"$nl"*) busok=0; continue ;; esac
    if d=$(cd "${f%/*}/" 2>/dev/null && pwd -P); then f="${d%/}/${f##*/}"; fi
    bussocks="$bussocks$f$nl"
    if r=$(readlink -f "$f" 2>/dev/null) && [ -n "$r" ] && [ "$r" != "$f" ]; then bussocks="$bussocks$r$nl"; fi
  done
done
# What the proxy is shown of the bus (R17.5), from the same keys, in whatever order they come: one
# entry naming its socket once, by an absolute path with no escaped byte or by an abstract name, and
# no key or value its GDBus refuses the entry for.
busat=
case "$upstream" in
  *";"*) ;;
  *) [ -n "$busbare$busesc" ] || case "$paths$busabs:$busfile" in
       1:/*%*) ;;
       1:/*) busat=file ;;
       01:) busat=abstract ;;
     esac ;;
esac
"""

# File arguments (R17.6.2), Standard apps only -- Strict ones have no bus and so no document portal.
# {visible}: the granted folders (and, for a CLI tool, the directory it runs in), where a file is
# already in view and keeps its real path; the granted folders only where the launcher shows them,
# which it doesn't where the session bus's address names a file it can't read ($busok 0, the cover
# below; PR #694's review, P3-B4), so a file there is handed over instead. build_launcher puts the
# line that decides that ($folders) between the note and the lines that run; _FORWARD_BLOCK is the
# two without it, as tests/test_sandbox_adversarial.py runs them, its folders named outright.
# {never}: the never-shared folders (R17.3.1), which win over an argument: the helper hands over
# nothing that is one, in one or above one, and its answer says why, a line with "!" first for each,
# which is printed after the app's name ({name}) on stderr and is no argument (CR1.5-38).
_FORWARD_NOTE = """# A file or folder the app was given as an argument ("Open with", a drop on the menu entry, `tool
# ~/x.txt`, `--file=~/x.txt`) is a host path: one in a granted folder becomes the path the app sees it
# at, the rest are handed over through the document portal from the host side. Without python3-gi or
# a document portal the arguments pass through unchanged (R17.6.2). The helper's answer is data, one
# argument a line ("=" first, a backslash doubled, a line break as a backslash and n): it is read
# word by word and never evaluated, and replaces the arguments only when it holds as many as there were.
# A file or folder that is a never-shared one (R17.3.1), in one or above one is not handed over,
# whoever names it, nor one whose path passes through a link that isn't root's own: the helper is
# given the list, and a line of its answer with "!" first says why.
"""
_FORWARD_RUN = """if [ $# -gt 0 ] && command -v python3 >/dev/null 2>&1; then
  if fwd=$(python3 {helper} "$id" "$rt" {incwd} {visible} -- "${{bussocks:-}}" {never} -- "$@" 2>/dev/null); then
    n=0
    while IFS= read -r w; do
      case "$w" in =*) n=$((n + 1)) ;; esac
    done <<EOF
$fwd
EOF
    if [ "$n" -eq $# ]; then
      while IFS= read -r w; do
        case "$w" in =*) w=${{w#=}} ;; "!"*) printf '%s %s\\n' {name} "${{w#!}}" >&2; continue ;; *) continue ;; esac
        case "$w" in *\\\\*) w=$(printf '%bx' "$w"); w=${{w%x}} ;; esac
        set -- "$@" "$w"
      done <<EOF
$fwd
EOF
      shift "$n"
    fi
  fi
fi
"""
_FORWARD_BLOCK = _FORWARD_NOTE + _FORWARD_RUN

# Lazy, sandboxed AppImage extraction (R17.7): run the publisher's own runtime inside a Strict bwrap
# that can write only a staging dir. Redone when $appdir (the derived cache) is missing or was made from
# a different file: "$appdir.stamp" records the .AppImage's size, mtime and inode, since the cache is
# named by version only and an .AppImage can be replaced in place (a fixed-name app, a reinstall).
# Launches serialize on "$appdir.lock" (flock, where present) so simultaneous first launches don't
# extract over each other. The runtime decides what it leaves behind, so only a real directory
# squashfs-root is accepted -- a symlink would make the launcher bind whatever it points at.
_EXTRACT_BLOCK = """img={img}
stamp=$(stat -L -c '%s %Y %i' "$img")
if [ ! -d "$appdir" ] || [ "$(cat "$appdir.stamp" 2>/dev/null)" != "$stamp" ]; then
  if command -v flock >/dev/null 2>&1; then exec 9>"$appdir.lock"; flock 9; fi
  if [ ! -d "$appdir" ] || [ "$(cat "$appdir.stamp" 2>/dev/null)" != "$stamp" ]; then
    stg=$(mktemp -d "$appdir.new.XXXXXX")
    bwrap --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \\
      --symlink usr/bin /bin --symlink usr/sbin /sbin --ro-bind /etc /etc --proc /proc --dev /dev --tmpfs /tmp \\
      --ro-bind "$img" "$img" --bind "$stg" "$stg" --chdir "$stg" \\
      --unshare-all --die-with-parent --new-session \\
      --clearenv --setenv HOME "$stg" --setenv PATH /usr/bin:/bin -- "$img" --appimage-extract >/dev/null || {{
      st=$?; rm -rf "$stg"
      echo "AppKata: $img's own runtime couldn't unpack it (exit $st); not running it. A type-1 AppImage or a broken download can't be sandboxed; run it Off or re-download it." >&2
      exit 1
    }}
    if [ -L "$stg/squashfs-root" ] || [ ! -d "$stg/squashfs-root" ]; then
      rm -rf "$stg"
      echo "AppKata: $img didn't unpack to a folder; not running it." >&2
      exit 1
    fi
    rm -rf "$appdir" "$appdir.stamp"; mv "$stg/squashfs-root" "$appdir"; rm -rf "$stg"
    printf '%s\\n' "$stamp" > "$appdir.stamp"
  fi
  exec 9>&-
fi
"""


# Where the system's own bwrap profile (Ubuntu 25.04+, `bwrap-userns-restrict`) confines everything
# bwrap runs, no program inside the sandbox can make a user namespace, and Chromium's own sandbox --
# Electron's too -- needs one; an AppImage's chrome-sandbox isn't setuid to fall back on, so the app
# would refuse to start. There the launcher passes --no-sandbox to a program that brings Chromium's
# sandbox (chrome-sandbox or chrome_crashpad_handler beside it): it stays inside AppKata's sandbox and
# loses only its inner one (R17.10.2; review 2, F2, owner's decision). Decided after the AppImage is
# unpacked, before anything is prepended: "$@" is still `-- program args`.
_INNER_BLOCK = """d=$(dirname "$appdir/$exe")
for f in "$appdir/chrome-sandbox" "$appdir/chrome_crashpad_handler" "$d/chrome-sandbox" "$d/chrome_crashpad_handler"; do
  if [ -e "$f" ]; then
    shift 2
    set -- -- "$appdir/$exe" --no-sandbox "$@"
    break
  fi
done
"""


# A Strict app sees its private home alone: a file or folder named on its command line isn't in view,
# and nothing hands it over (no bus, R17.6.2). Started from a terminal with arguments, it says so,
# rather than a tool failing on every argument in silence (R17.3.3; review 2, F4: shown with a Strict
# tool run from a project folder). Not said where nothing shows stderr.
_STRICT_NOTE = """if [ $# -gt 0 ] && [ -t 2 ]; then
  printf 'AppKata: %s runs Strict: it sees only its own private home, so files and folders named here are not visible to it (App Detail > Sandbox to change that).\\n' {qname} >&2
fi
"""


def _launcher_env(net: bool = False) -> list[str]:
    # Pass through theming/locale/session vars that are set on the host (names are our own fixed list,
    # so the indirect `eval` is safe), and the proxy settings with the network grant. Unset vars are
    # skipped so we never force an empty locale; a var set to "" is passed as "" (one quoted word),
    # never dropped.
    # The names come from the exported environment the launcher was started with, not from its shell's
    # own variables: bash, /bin/sh on RHEL and Fedora, sets TERM=dumb when it is unset, without
    # exporting it (review 3, R3-20: every app started from the menu there got TERM=dumb).
    # `export -p` is the shell's own list of exported variables ("export NAME=..." in dash and in bash
    # as sh, "declare -x NAME=..." in bash otherwise), so no outside program is needed.
    return ['exported=$(export -p)',
            'for v in ' + " ".join(_ENV_PASSTHROUGH + (_PROXY_PASSTHROUGH if net else ())) + '; do',
            '  case "',
            '$exported" in *"',
            'export $v="*|*"',
            'declare -x $v="*) ;; *) continue ;; esac',
            '  eval "val=\\$$v"',
            '  set -- --setenv "$v" "$val" "$@"',
            'done']


# Mount destinations under $HOME land inside the private home, which the app writes freely. bwrap
# resolves a destination through whatever is there, so a symlink the app left at any path component
# (`~/.themes`, `~/bin` above its own version folder, `~/.Xauthority`) is followed on the host side:
# bwrap creates the missing file or folders at the link's target as the user (confirmed on 0.4.0 and
# 0.9.0), or aborts the launch when it can't. A symlink is never legitimate at these paths, so the
# launcher drops any it finds before mounting; `rm` on a link never follows it. A second, already
# running instance could still plant one between this check and bwrap's mounts — bwrap offers no
# fd-based destination to close that — so the guard covers the persistent case, not a live race.
# A folder grant's *source* is the host's real folder, and bwrap follows every link on the way to it
# at each launch. With one grant inside another (~/Projects read-write and ~/Projects/sub/deep), a
# link the app puts where `sub` was lands on the host, in the real ~/Projects, where the guard, which
# walks the private home, never looks; the next launch mounted what the link named: with relative
# links that lead somewhere on both sides (`sub` to a folder `evil` beside it, `evil/deep` to
# `../../.ssh`), the user's real ~/.ssh, at the app's ~/.ssh (CR1.5-40; this note said the source
# side was safe, and the test beside it planted a link to /oldroot, which leads nowhere on the host
# and is skipped whatever bwrap does). So each grant is asked again at every launch, before bwrap
# (_GRANT_FN): mounted only while it leads where it led when the grant was judged, which is
# baked beside it, and dropped with a line on stderr otherwise. Compared with where it led, not
# with the path as written: a grant through the user's own link (~/Documents kept on another disk)
# stands. Where it led is the install's to keep (folder_leads): judged when an install takes the
# grant and when the user's Save of the app's sandbox adds it, and the same in every launcher
# written until the folder is taken out,
# so writing one again never takes the app's link for the place (CR1.5-53: it was asked at each
# writing, and AppKata's start wrote the launcher again as soon as a link had moved a grant). And
# where a grant is judged, one that a link in another granted folder is on the way to is refused
# (refused_folders).
# As with the guard, a second instance still running could put a link there between the asking and
# bwrap's mounts: this covers what an app leaves behind, not a live race.
_GRANT_FN = """# A folder the app was given is mounted only while it leads where it led when the app was given it
# (R17.4): bwrap follows each link on the way to it, and a link put there since -- the app can put
# one in a folder it could write, above another -- would mount whatever the link names. Where it led
# is kept with the install, and is the same in every launcher AppKata writes until you take the
# folder out in the app's Sandbox dialog and give it again, which judges it anew.
# "$1": the folder; "$2": where it led then. The folder's variable ($g1, $g2 ...) is the folder
# while its grant stands and empty once it is dropped: nothing below mounts or counts it then.
leads() {{
  now=$(readlink -m -- "$1" 2>/dev/null) || now=
  [ "$now" = "$2" ] && return 0
  printf "%s runs sandboxed and isn't given %s this time: it led to %s when the app was given it and leads to %s now, so a link on the way there was made or changed since. AppKata keeps to where it led: if the change is yours, take the folder out in the app's Sandbox dialog, save, and give it again, and the folder is judged anew.\\n" {name} "$1" "$2" "${{now:-nowhere that can be followed}}" >&2
  return 1
}}
"""
# Password service (R17.5.1) owns org.freedesktop.secrets only where no other program holds it at
# launch. To the filter a name an app may own is one it may call, whoever holds it, so with the
# keyring (or another password manager) holding the name the app reached that program's whole
# connection, every unlocked password included (CR1.5-46, #707; the owner's decision of 2026-11-24).
# Asked of the session's own bus as the host's tools ask it (gdbus, else busctl), in the proxy's
# start. A name the bus can start a program for counts as held too: the app, which may call the name
# it may own, would start it itself (a call to it, or StartServiceByName), and gnome-keyring installs
# such a file wherever it is installed, running or not (PR #694's review, P2-3). The name counts as
# free only on two answers read as the tool writes them: no owner, and a list of the names the bus
# can start (it always holds the bus's own) without it. Anything else counts as held: a failed ask
# kept the own (P2-2), and so do an answer it can't read and no tool to ask with. `timeout 5` bounds
# each ask whole, the connecting too, which the tools' own --timeout doesn't: a bus that took the
# connection and never spoke held the launch for good (P2-B3); a timeout counts as held. A program
# that takes the name after the launch otherwise is not seen. The ask leaves $why: held, start, ask,
# or empty where the app owns the name. AppKata asks it too, in these words, so the Sandbox dialog
# and App Detail say what a launch here decides (password_service_withheld; PR #694's review, P3-1,
# the owner's decision of 2026-11-25): one rule, as BUS_FILTER_AT is for the proxy.
_PROVIDE_ASK = """  owned= startable= qt= why=ask
  if command -v timeout >/dev/null 2>&1 && command -v gdbus >/dev/null 2>&1; then
    qt="'"
    owned=$(timeout 5 gdbus call --address "$upstream" --timeout 5 --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \\
      --method org.freedesktop.DBus.NameHasOwner org.freedesktop.secrets 2>/dev/null) || owned=
    case "$owned" in "(true,)") owned=true ;; "(false,)") owned=false ;; esac
    [ "$owned" != false ] || startable=$(timeout 5 gdbus call --address "$upstream" --timeout 5 --dest org.freedesktop.DBus \\
      --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.ListActivatableNames 2>/dev/null) || startable=
  elif command -v timeout >/dev/null 2>&1 && command -v busctl >/dev/null 2>&1; then
    qt='"'
    owned=$(timeout 5 busctl --address="$upstream" --timeout=5 call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \\
      NameHasOwner s org.freedesktop.secrets 2>/dev/null) || owned=
    case "$owned" in "b true") owned=true ;; "b false") owned=false ;; esac
    [ "$owned" != false ] || startable=$(timeout 5 busctl --address="$upstream" --timeout=5 call org.freedesktop.DBus /org/freedesktop/DBus \\
      org.freedesktop.DBus ListActivatableNames 2>/dev/null) || startable=
  fi
  case "$owned" in
    true) why=held ;;
    false) case "$startable" in
             *"$qt"org.freedesktop.secrets"$qt"*) why=start ;;
             *"$qt"org.freedesktop.DBus"$qt"*) why= ;;
           esac ;;
  esac
"""
_PROVIDE_CHECK = "  provide=--own=org.freedesktop.secrets\n" + _PROVIDE_ASK + """  case "$why" in
    held) provide=
      printf 'AppKata: another program already provides saved passwords on this session bus (org.freedesktop.secrets), so %s runs without Password service: offering that name through the bus filter would reach that program and the passwords it holds.\\n' {qname} >&2 ;;
    start) provide=
      printf 'AppKata: this session bus can start another program that provides saved passwords (org.freedesktop.secrets), so %s runs without Password service: offering that name through the bus filter would let the app start that program and reach the passwords it holds.\\n' {qname} >&2 ;;
    ask) provide=
      printf 'AppKata: could not ask this session bus whether another program provides saved passwords (org.freedesktop.secrets), so %s runs without Password service: offering that name through the bus filter could reach such a program and the passwords it holds.\\n' {qname} >&2 ;;
  esac
"""

# What the Sandbox dialog's Password service hint and App Detail add where a launch here starts the
# app without it (R17.5.1), by the launcher's reason ($why, _PROVIDE_ASK). A running copy of the app
# that holds the name is a holder like any other to the ask, and a second launch goes without it.
PROVIDE_NOTES = {
    "held": "Not offered here: another program, or a running copy of this app, already provides saved passwords on this "
            "computer, so the app starts without Password service, which would reach that program and every password it holds.",
    "start": "Not offered here: another program that provides saved passwords is installed (such as gnome-keyring) and starts "
             "when an app asks for it, so the app starts without Password service, which could start that program and reach "
             "every password it holds.",
    "ask": "Not offered here: this session's bus couldn't be asked (with gdbus or busctl) whether another program provides "
           "saved passwords, so the app starts without Password service.",
}


def password_service_withheld() -> str:
    """Why a launch here would start an app without Password service (R17.5.1), as its launcher
    decides it: "held" (another program holds org.freedesktop.secrets, or a running copy of the app
    does), "start" (the session bus can start one for it), "ask" (the bus couldn't be asked, or its
    answer couldn't be read), or "" (the name is free, and the app owns it). The launcher's own words
    (_PROVIDE_ASK), run by the system's `sh` on AppKata's own session bus, found as the launcher finds
    it (_RT, _UPSTREAM), with the tools the launcher's PATH finds (:func:`host_path`), not AppKata's
    own: one rule in both places, as :data:`BUS_FILTER_AT` is for the proxy (PR #694's review, P3-1;
    the owner's decision of 2026-11-25: the Sandbox dialog and App Detail say it, not only the app's
    log). Each ask is bounded by `timeout 5`, as at the launch, so a bus that never answers holds
    this ten seconds at most: AppKata asks on a worker, never on the window's thread
    (Backend.askPasswordService; P8-1). "" off Linux, where nothing is sandboxed."""
    if OS != "linux":
        return ""
    from .platform import apps_dir
    script = "set -eu\n" + _RT + "\n" + _UPSTREAM + "\n" + _PROVIDE_ASK + 'printf %s "$why"\n'
    try:
        r = subprocess.run(["/bin/sh", "-c", script], env={**child_env(), "PATH": host_path(apps_dir())},
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "ask"
    return r.stdout if r.returncode == 0 and r.stdout in ("held", "start", "ask", "") else "ask"


_GUARD_FN = """guard() {
  case "$1" in "$HOME"/*) ;; *) return 0 ;; esac
  rel=${1#"$HOME"/}; p=$home
  while [ -n "$rel" ]; do
    case "$rel" in */*) seg=${rel%%/*}; rel=${rel#*/} ;; *) seg=$rel; rel= ;; esac
    [ -n "$seg" ] || continue
    p="$p/$seg"
    if [ -L "$p" ]; then
      echo "AppKata: removing a link the app left at $p (a mount point)." >&2
      rm -f "$p"
    fi
    [ -e "$p" ] || return 0
  done
}
"""

# The CLI-tool template's "$cwd" grant (R17.3.3): the directory the tool is run in, except where that
# would hand over far more than a project folder — the home folder or anything above it (the whole
# home, or the whole filesystem at /), AppKata's own areas (installed apps, other apps' private
# homes), a folder that holds a socket file of the session bus ($bussocks, wherever the session's
# address puts them; any folder, where it names one the launcher can't read), or one of the system's
# own places, a folder in one or a folder above one (SYSTEM_PLACES, as protected_folder() refuses
# them to a grant, with its two exceptions, a folder of the home and what is under /run/media;
# CR1.5-6: a tool run from /tmp or /dev/shm got that whole folder read-write, bound after the
# sandbox's own and over it, with every other program's sockets). There the tool runs in
# its private home instead and says why: in its own words where the system's places alone refuse
# the directory ($cwdsys is 1: nothing before them had). Paths are compared physically
# (`pwd -P`), so a symlinked route to the same place is caught too. The decision is made in the
# header, before the file-argument block, which counts the directory as visible only when it will
# be shared (round three, R3-3: it always counted "$PWD", so a file named from a refused folder was
# neither visible nor handed over). When shared, the bind and a --chdir into it are added after the
# words are fixed; otherwise a --chdir into the private home (bwrap warns if given two).
_CWD_DECIDE = """here=$(pwd -P 2>/dev/null || echo /)
hm=$(cd "$HOME" 2>/dev/null && pwd -P || echo "$HOME")
share=1
[ "$here" = / ] && share=0
for d in "$hm" {protected}; do
  case "$d/" in "$here"/*) share=0 ;; esac
done
[ "${{busok:-1}}" = 1 ] || share=0
rest=${{bussocks:-}}
while [ -n "$rest" ]; do
  d=${{rest%%"$nl"*}}; rest=${{rest#*"$nl"}}
  case "$d/" in "$here"/*) share=0 ;; esac
done
for d in {protected}; do
  case "$here/" in "$d"/*) share=0 ;; esac
done
cwdsys=0
case "$here/" in "$hm"/*|{media}) ;; *)
  for d in {system}; do
    case "$here/" in "$d"/*) cwdsys=1 ;; esac
    case "$d/" in "$here"/*) cwdsys=1 ;; esac
  done ;;
esac
if [ "$cwdsys" = 1 ]; then cwdsys=$share; share=0; fi
cwdvis=
[ "$share" = 1 ] && cwdvis=$here
"""
_CWD_WORDS = """if [ "$share" = 1 ]; then
  guard "$here"
  set -- {bind} "$here" "$here" --chdir "$here" "$@"
else
  set -- --chdir "$HOME" "$@"
  if [ "${{busok:-1}}" = 1 ]; then
    case "$cwdsys" in
      1) printf "%s runs sandboxed and isn't given %s to work in: it is one of the system's own folders ({places}), or in or above one, and those are never shared.\\n" {name} "$here" >&2 ;;
      *) printf "%s runs sandboxed and can't see %s (your home folder or a folder above it, AppKata's own files, a folder like ~/.config, ~/.ssh, ~/.local/bin or the session's runtime folder, or one that holds the session bus).\\n" {name} "$here" >&2 ;;
    esac
    echo "Run it from a project folder, or give it a folder in AppKata (App Detail > Sandbox). A file you name on the command line is handed over either way, unless it is in a never-shared folder of your home (your keys, your startup files, AppKata's own) or named through a link." >&2
  else
    printf "%s runs sandboxed and can't see %s, nor any folder here: this session bus's address (%s) names a socket file that can't be read, which could be there. A file you name on the command line is handed over all the same, unless it is in a never-shared folder of your home or named through a link.\\n" {name} "$here" "$upstream" >&2
  fi
fi
"""


def build_launcher(app_id: str, name: str, appdir: str, exec_rel: str, gs: dict,
                   appimage_path: str | None = None, apps_root: str | None = None,
                   seccomp: str | None = None, log_path: str | None = None, forward: str | None = None,
                   shims: str | None = None, inner_sandbox: bool = True, bus_filter: bool = True,
                   path: str | None = None, own: Own | None = None, leads: dict | None = None) -> str:
    """The text of `~/bin/apps/<app>/run` with the resolved grant set baked in (R17.4). The launcher
    does no run-time policy resolution; its text is exactly what runs (shown in App Detail, audited).

    `appdir`: the app's current version folder (the extracted dir for an AppImage). `exec_rel`: the
    program, relative to `appdir`. `appimage_path`: the kept `.AppImage` (sets APPIMAGE), or None.
    `apps_root`: the install root, which a CLI tool's working-directory grant must never expose, and
    `own`: AppKata's other folders, which it must not either (:class:`Own`); no grant shares one, and
    no file argument hands one over.
    `seccomp`: the terminal-injection filter (:func:`write_seccomp_filter`); without one the program
    runs in a new session instead, safe but cut off from its terminal, and so does the bus proxy,
    which takes the same filter. `log_path`: the app's log
    (:func:`applog.app_log_path`), where the launcher sends its stderr when no terminal shows it.
    `forward`: the file-argument helper (:func:`write_forward_helper`); without one, file arguments
    are passed through as they are. `shims`: the folder of programs the app finds first on its PATH
    (:func:`write_shims`, the portal-aware xdg-open); without one the app gets the desktop's.
    `inner_sandbox`: whether an app's own sandbox (Chromium, Electron) can run inside this one here
    (:func:`nested_userns_works`); where it can't, such an app is started with --no-sandbox (R17.10.2).
    `bus_filter`: whether xdg-dbus-proxy is here (:func:`have_bus_filter`); without it a Standard app
    runs with no session bus, and the files it is given still reach it (R17.10; review 2, F12).
    `path`: the PATH the launcher sets for the host commands it runs, :data:`HOST_PATH` unless given
    (:func:`host_path`); the PATH it is started with never decides what runs out there.
    `leads`: where each granted folder led when its grant was judged, which the launcher holds it
    to at each launch (:func:`folder_leads`, the install's to keep); a folder it doesn't name is
    judged now, as for an app's first launcher.
    """
    from . import applog
    gs, refused = strip_protected(gs, apps_root, own)
    q = shlex.quote
    home = sandbox_home(app_id)
    strict = gs["level"] == "strict"
    cli = "$cwd" in gs["folders"]

    # Standard's file hand-over is the host's document portal, asked from outside the sandbox; only its
    # session bus needs the proxy.
    standard = uses_bus(gs)
    bus = standard and bus_filter
    cwd = ""
    if cli:
        # The same folders a grant may never share (R17.3.1), plus the private homes and the runtime
        # folder as the launcher sees it: "$rt" holds the real session bus, and a bind of it would land
        # after the proxy socket's and put the unfiltered bus back.
        roots = [sandboxes_root()] + [r for r, _ in _protected_roots(apps_root, own)]
        protected = " ".join(q(os.path.realpath(r)) for r in roots) + ' "$rt"'
        # ...and the system's own places, with what is under the media mounts left to the tool
        system = " ".join(q(r) for r, _ in _system_roots())
        media = "|".join(q(m) + "/*" for m in dict.fromkeys(m for media in SYSTEM_MEDIA for m in _as_written_and_real(media)))
        cwd = _CWD_DECIDE.format(protected=protected, system=system, media=media)
    # Each granted folder, and the variable that says at each launch whether its grant stands
    # (_GRANT_FN): asked before the file-argument block, which counts a folder as visible only then.
    granted = [p for p in sorted(gs["folders"]) if p != "$cwd"]
    stands = {p: f"g{i}" for i, p in enumerate(granted, 1)}
    led = folder_leads(gs, leads)
    grants = ""
    if granted:
        grants = _GRANT_FN.format(name=q(name)) + "".join(
            f'{stands[p]}={q(os.path.expanduser(p))}; leads "${stands[p]}" {q(led[p])} || {stands[p]}=\n' for p in granted)
    fwd = ""
    if forward and standard:
        # the working directory counts as visible only when the block above will share it
        visible = ["${folders:+${" + stands[p] + ":+" + q(os.path.expanduser(p)) + "}}" for p in granted] + (['${cwdvis:+"$cwdvis"}'] if cli else [])
        shown = 'folders=1; [ "${busok:-1}" = 1 ] || folders=\n' if any(p != "$cwd" for p in gs["folders"]) else ""
        # where a relative path resolves inside: a CLI tool's shared folder, else nowhere it does outside
        incwd = '"${cwdvis:-}"' if cli else '""'
        # what no argument hands over (R17.3.1): as written, for the helper to resolve at each launch
        never = " ".join(q(r) for r in dict.fromkeys([sandboxes_root()] + [r for r, _ in _protected_roots(apps_root, own)]))
        fwd = _FORWARD_NOTE + shown + _FORWARD_RUN.format(helper=q(forward), incwd=incwd, visible=" ".join(visible),
                                                          never=never, name=q(name))
    # Text that lands in a *comment* is not a shell word, so a newline in it would end the comment
    # and run what follows: the name and a refused path are flattened there, quoted everywhere else.
    c = lambda s: " ".join(str(s).split())         # noqa: E731
    note = _STRICT_NOTE.format(qname=q(name)) if strict else ""
    out = [_LAUNCHER_HEADER.format(name=c(name), qname=q(name), path=q(path or HOST_PATH), id=app_identity(app_id), home=q(home),
                                   rt=_RT, info=q(identity_path(app_id)), appdir=q(appdir), exe=q(exec_rel),
                                   log=q(log_path or applog.app_log_path(app_id)), bus=_BUS_BLOCK if standard else "",
                                   cwd=cwd, grants=grants, forward=fwd, note=note), _GUARD_FN]
    for path, why in refused:            # said in the launcher itself, which App Detail can show
        out.append(f"# Refused folder grant {c(path)}: {c(why)} (R17.3.1).")
    if appimage_path is not None:
        out.append(_EXTRACT_BLOCK.format(img=q(appimage_path)))
    if not inner_sandbox:
        out.append(_INNER_BLOCK)
    if cli:
        bind = "--bind" if gs["folders"]["$cwd"] == "rw" else "--ro-bind"
        out.append(_CWD_WORDS.format(name=q(name), bind=bind, places=", ".join(SYSTEM_PLACES)))
    # A folder grant is judged when the launcher is written, by AppKata's own session bus (a grant
    # that holds its socket is refused above), and this session's bus can be elsewhere: one started
    # by dbus-run-session from a terminal, a later login of another kind. Where this session's socket
    # is inside a granted folder all the same, or is what a grant names, the file is covered, after
    # that grant's bind, so the app never sees the unfiltered bus (R17.3.1). Each grant as the app sees
    # it, and as it really is at the launch: `readlink -f`, which follows a link as bwrap's bind then
    # follows it (where it can't, where it led when the grant was judged); each socket file the
    # address names, but a link, which the folder shows pointing at a file it doesn't (its target is in
    # $bussocks too, and covered where a grant shows it). PR #694's review, P5-B1: the match was on
    # what lies under a grant alone ("$r"/*), so a grant of the socket file itself, or of a link to it
    # (a "folder" grant binds a file as readily as a folder), showed the app the live socket; and the
    # grant's path was resolved when the launcher was written, so a link pointed at the socket's
    # folder later showed it too. Where the
    # address names a file the launcher can't read ($busok 0), that file could be in any of them, at
    # any depth, so each granted folder is shown empty and read-only (a tmpfs over its bind), and a
    # granted socket file is covered, as the working directory is refused then, with a line (PR
    # #694's review, P3-B4: the cover never asked $busok, and an address the clients read past the
    # launcher left a live socket in sight). A file or a folder not there is left as its bind left it.
    if standard and granted:
        cover = ["# A granted folder that holds a socket file of this session's bus all the same: the file covered (R17.3.1).",
                 'if [ "${busok:-1}" = 1 ]; then',
                 '  rest=$bussocks',
                 '  while [ -n "$rest" ]; do',
                 '    s=${rest%%"$nl"*}; rest=${rest#*"$nl"}',
                 '    if [ -S "$s" ] && [ ! -L "$s" ]; then']
        for p in granted:
            dest = os.path.expanduser(p)
            cover.append(f'      [ -z "${stands[p]}" ] || {{ r=$(readlink -f {q(dest)} 2>/dev/null) && [ -n "$r" ] || r={q(led[p])}; '
                         f'case "$s" in "$r"|"$r"/*) set -- --ro-bind /dev/null {q(dest)}"${{s#"$r"}}" "$@" ;; esac; }}')
        cover += ["    fi", "  done", "else",
                  "  # This session's address names a socket file the launcher can't read, which could be in any of them: each shown empty."]
        for p in granted:
            d = q(os.path.expanduser(p))
            cover.append(f'  if [ -z "${stands[p]}" ]; then :; elif [ -S {d} ]; then set -- --ro-bind /dev/null {d} "$@"; elif [ -d {d} ]; then set -- --tmpfs {d} --remount-ro {d} "$@"; fi')
        cover.append(f"  printf \"%s runs sandboxed and can't see the folders it was given (%s): this session bus's address (%s) names a socket file "
                     f"that can't be read, which could be in one of them.\\n\" {q(name)} {q(', '.join(granted))} \"$upstream\" >&2")
        out.append("\n".join(cover + ["fi"]) + "\n")

    # 1. The filtered session-bus proxy (Standard only; Strict adds none).
    if standard and not bus:
        out.append("# No session bus: xdg-dbus-proxy isn't installed here, or not under /usr, where its own sandbox can\n"
                   "# run it (bus_filter), so this Standard app gets none, and no desktop services, until it is (R17.5, R17.10).\n")
    if bus:
        # Password service's own, decided at launch (_PROVIDE_CHECK): the rest of the rules are baked
        provide = "secrets-provide" in gs["caps"]
        pargs = " ".join(shlex.quote(a) for a in proxy_args(gs, app_id) if not (provide and a in CAP_PROXY_ARGS["secrets-provide"]))
        # The socket is named by a hash of the id: a Unix socket path holds 107 bytes, and an id is the
        # app name's slug, of any length (review 3, R3-12: an id past ~60 characters couldn't start).
        tag = hashlib.sha256(app_id.encode()).hexdigest()[:16]
        # the proxy's bwrap takes the terminal-injection filter as the app's does, on a descriptor
        # opened for that command alone; where there is none, a session of its own
        psession, pfilter = ("--seccomp 3", f" 3< {q(seccomp)}") if seccomp else ("--new-session", "")
        out.append(
            f'sock="$rt/appkata/bus-{tag}.$$"\n'
            'rm -f "$sock"\n'
            '# The proxy in its own tmpfs-root bwrap. It reads every message the app chooses to send, so\n'
            '# it is given no more of the host than its work takes (CR1.5-24): /usr and /etc read-only,\n'
            '# its socket folder, where the launcher finds the socket (A1.2.3.12), and "$@", what\n'
            '# reaching this session\'s bus takes. Nothing else of the runtime folder, which holds the\n'
            '# ssh and gpg agents\' sockets and the document portal\'s mount; no pid, IPC, UTS or\n'
            '# cgroup namespace of the host\'s, nor its network where the bus can be reached without;\n'
            '# none of the launcher\'s environment, which a terminal can fill with tokens and keys (its\n'
            '# address and socket are arguments: PATH alone, for bwrap to find it; PR #694\'s review, P1-B2);\n'
            '# and the app\'s own guard against typing into the terminal (R17.4).\n'
            '# The proxy is the one this PATH finds, as AppKata\'s own check finds it, run from its folder\n'
            '# (the PATH it is given). Its sandbox holds /usr alone, so one elsewhere is refused, with a\n'
            '# line that says so (PR #694\'s review, P2-B4: a PATH of /usr/bin:/bin failed one in\n'
            '# /usr/local/bin, or ran the distribution\'s beside it). Where this PATH has none, /usr/bin:/bin.\n'
            '# What a fault in the proxy would still give the app is the bus itself, unfiltered (R17.17).\n'
            '# It carries *no* /.flatpak-info: the portals judge the caller by the proxy\'s root, and\n'
            '# xdg-desktop-portal 1.18+ refuses a marked caller that is not a running Flatpak (R17.6.1),\n'
            '# so the app is a host caller to them and the proxy allows only the portal interfaces safe for one.\n'
            '# Its own pid namespace ends it with bwrap: killing bwrap kills the namespace\'s first\n'
            '# process (bwrap\'s, which keeps --die-with-parent), and with it everything inside. The\n'
            '# proxy\'s own death signal is not enough: the kernel clears it at an exec that changes\n'
            '# the security domain, as entering Ubuntu 25.04+\'s unpriv_bwrap does, and every launch\n'
            '# there left its proxy running (review 2, F2; R17.10.2).\n'
            'start_proxy() {   # "$@": the bwrap words that put this session\'s bus in the proxy\'s sight\n'
            '  pbin=$(command -v xdg-dbus-proxy 2>/dev/null || true)\n'
            '  [ -z "$pbin" ] || pbin=$(readlink -f "$pbin" 2>/dev/null || true)\n'
            '  case "$pbin" in\n'
            f'    {BUS_FILTER_AT}) ppath=${{pbin%/*}} ;;\n'      # the rule AppKata's own check keeps (bus_filter)
            "    '') ppath=/usr/bin:/bin ;;\n"
            f"    *) printf 'AppKata: the session-bus filter this PATH finds, %s, is not an xdg-dbus-proxy under /usr, the one tree its own sandbox holds, so %s cannot run sandboxed here.\\n' \"$pbin\" {q(name)} >&2; exit 1 ;;\n"
            '  esac\n'
            + (_PROVIDE_CHECK.format(qname=q(name)) if provide else '') +
            '  bwrap --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \\\n'
            '    --symlink usr/bin /bin --ro-bind /etc /etc --proc /proc --dev /dev \\\n'
            '    --bind "$rt/appkata" "$rt/appkata" "$@" \\\n'
            '    --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try --clearenv --setenv PATH "$ppath" \\\n'
            f'    --die-with-parent {psession} -- \\\n'
            '    xdg-dbus-proxy "$upstream" "$sock" ' + pargs + (' ${provide:+"$provide"}' if provide else '') + f'{pfilter} &\n'
            '  proxy=$!\n'
            '}\n'
            '# The proxy connects to the bus once for each connection the app makes, from inside its own\n'
            '# bwrap, so the bus has to be in sight there (R17.5). A socket file is bound wherever it lies,\n'
            '# alone and read-only: dbus-run-session and dbus-launch put theirs under /tmp, outside the\n'
            '# runtime folder, and the proxy then made its socket and failed every connection without a\n'
            '# word (CR1.5-18). An abstract socket has no file: it is in the host\'s network namespace,\n'
            '# so the proxy stays in that only then, and has a network of its own otherwise. Either is\n'
            '# read from the address\'s keys in any order ($busat, above: `guid=` can come first). Any\n'
            '# other address is one the launcher can\'t read (a list of addresses, a path with an escaped\n'
            '# byte or a relative one, two paths, of which GDBus takes the last, a path with an abstract\n'
            '# name, which no client takes, another transport), so the proxy couldn\'t be shown its bus:\n'
            '# no proxy then.\n'
            'proxy=\n'
            'case "$busat" in\n'
            '  file) start_proxy --ro-bind-try "$busfile" "$busfile" --unshare-net ;;\n'
            '  abstract) start_proxy ;;\n'
            'esac\n'
            'if [ -z "$proxy" ]; then\n'
            '  # Said plainly, and the app runs with no session bus, as it does where there is none; AppKata\'s\n'
            '  # xdg-open is told why, and says it (PR #694\'s review, P1-B3: it said "runs Strict").\n'
            '  set -- --setenv APPKATA_NO_BUS address "$@"\n'
            f"  printf 'AppKata: the session bus here (%s) is not one the bus filter can reach, so %s runs without a session bus and gets no desktop services.\\n' \"$upstream\" {q(name)} >&2\n"
            'else\n'
            '  # Wait for the socket, but stop early if the proxy died (e.g. no host bus) instead of\n'
            '  # blocking for the full timeout.\n'
            '  i=0; while [ ! -S "$sock" ] && kill -0 "$proxy" 2>/dev/null && [ "$i" -lt 50 ]; do i=$((i+1)); sleep 0.1; done\n'
            '  # Said plainly when it didn\'t start, rather than left to bwrap ("Can\'t find source path").\n'
            '  if [ ! -S "$sock" ]; then\n'
            '    kill "$proxy" 2>/dev/null || true\n'
            f"    printf 'AppKata: the session-bus filter (xdg-dbus-proxy) did not start, so %s cannot run sandboxed here.\\n' {q(name)} >&2\n"
            '    exit 1\n'
            '  fi\n'
            '  # The app\'s bus is the proxy\'s socket. The word lands in "$@", after every baked bind.\n'
            '  set -- --bind "$sock" "$rt/bus" "$@"\n'
            'fi\n')

    # Display: the Wayland socket if present, else X11 with XAUTHORITY (R17.9), decided at run time.
    # On Wayland, X11 (XWayland) is added too when the "x11" device grant allows it, so an app that
    # only speaks X11 still opens; one that speaks Wayland keeps preferring it. The --setenv words land
    # after --clearenv, like everything prepended to "$@".
    out.append(
        'x11=0\n'
        'if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -e "$rt/$WAYLAND_DISPLAY" ]; then\n'
        '  set -- --ro-bind "$rt/$WAYLAND_DISPLAY" "$rt/$WAYLAND_DISPLAY" --setenv WAYLAND_DISPLAY "$WAYLAND_DISPLAY" "$@"\n'
        + ('  [ -n "${DISPLAY:-}" ] && x11=1\n' if "x11" in gs["devices"] else '') +
        'elif [ -n "${DISPLAY:-}" ]; then\n'
        '  x11=1\n'
        'fi\n'
        'if [ "$x11" = 1 ]; then\n'
        '  set -- --ro-bind-try /tmp/.X11-unix /tmp/.X11-unix --setenv DISPLAY "$DISPLAY" "$@"\n'
        '  xa="${XAUTHORITY:-$HOME/.Xauthority}"\n'
        '  if [ -e "$xa" ]; then guard "$xa"; set -- --ro-bind "$xa" "$xa" --setenv XAUTHORITY "$xa" "$@"; fi\n'
        'fi\n')

    # DNS for a network grant: /etc is bound, but on Ubuntu/Mint (systemd-resolved) /etc/resolv.conf is
    # a symlink into /run/systemd/resolve, and NetworkManager may point it into /run too. Bind where it
    # really lives: the resolved directory (stub file and the varlink socket nss-resolve uses), or the
    # one file elsewhere outside /etc and /usr.
    net = gs["network"] and not strict
    if net:
        out.append(
            'rc=$(readlink -f /etc/resolv.conf 2>/dev/null || true)\n'
            'case "$rc" in\n'
            '  /run/systemd/resolve/*) set -- --ro-bind /run/systemd/resolve /run/systemd/resolve "$@" ;;\n'
            '  ""|/etc/*|/usr/*) ;;\n'
            '  *) if [ -e "$rc" ]; then set -- --ro-bind "$rc" "$rc" "$@"; fi ;;\n'
            'esac\n')

    # The host's desktop entries, hidden (R17.6.3). GLib opens a link or file with the default handler
    # it finds and asks the OpenURI portal only when it finds none; /usr is in view, so on a desktop
    # it found firefox.desktop and xed.desktop and started them *inside* the sandbox (round three,
    # R3-1, shown with GLib 2.80). A Flatpak runtime has no desktop entries; an empty tmpfs over each
    # applications folder that exists gives the same. There is no --tmpfs-try, and a folder missing
    # under the read-only /usr can't be created, so only the ones present are masked. The MIME
    # database (/usr/share/mime) stays. These words land in "$@", after the /usr bind.
    out.append('for d in /usr/share/applications /usr/local/share/applications; do\n'
               '  if [ -d "$d" ]; then set -- --tmpfs "$d" "$@"; fi\n'
               'done\n')

    out += _launcher_env(net)
    # Every baked destination that can sit inside the private home (see guard above).
    dests = ['"$HOME/.themes"', '"$HOME/.icons"', '"$HOME/.fonts"', '"$HOME/.config/fontconfig"',
             '"$HOME/.local/share/fonts"', '"$HOME/.local/share/icons"', '"$HOME/.local/share/themes"', '"$appdir"']
    if appimage_path is not None:
        dests.append('"$img"')
    dests += [q(os.path.expanduser(p)) for p in sorted(gs["folders"]) if p != "$cwd"]
    out.append("for d in " + " ".join(dests) + '; do guard "$d"; done')
    # Folder grants: each bound while it stands (_GRANT_FN), the last first, so that in "$@" they
    # are in their order, a folder before one inside it, and before every word above that covers a
    # part of one. $cwd (the CLI-tool template) is the working-directory block's (R17.3.3). The
    # folder is the line's second word, as tests/test_sandbox_properties.py reads a bind's.
    for path in reversed(granted):
        flag = "--bind-try" if gs["folders"][path] == "rw" else "--ro-bind-try"
        p = q(os.path.expanduser(path))
        out.append(f'[ {p} = "${stands[path]}" ] && set -- {flag} {p} {p} "$@"')
    out.append("")

    # 2. The sandboxed app. Fixed args are baked; the run-time ones are in "$@", after them.
    # bwrap always runs as this shell's child, at every level, and its exit status is carried
    # through (set -e would otherwise abort before the teardown). --die-with-parent ties the sandbox
    # to bwrap's *parent*: when the Strict launcher exec'd bwrap, that parent was whatever started
    # the launcher -- AppKata's Open, the desktop shell, `gio launch` -- and the app died the moment
    # it exited (quit AppKata, and every Strict app it had opened vanished: round four, R4-2). The
    # shell waits here, so the parent lives exactly as long as the app.
    # The line AppKata's watcher times the start from (applog.watch): everything above is the
    # launcher's own work -- unpacking an AppImage can take a minute -- and a refusal before this line
    # is reported however long it took; a non-zero exit soon after it is the program dying at start.
    out.append('if [ "$logging" = 1 ]; then printf \'AppKata: running %s (%s)\\n\' "$appdir/$exe" "$(date +%s)" >&2; fi')
    out.append("status=0")
    if seccomp:
        out.append(f"exec 3< {q(seccomp)}")
    parts = [
        "bwrap \\",
        "  --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 \\",
        "  --symlink usr/bin /bin --symlink usr/sbin /sbin --ro-bind /etc /etc \\",
        "  --ro-bind-try /var/cache/fontconfig /var/cache/fontconfig \\",
        '  --proc /proc --dev /dev --dev-bind-try /dev/dri /dev/dri --tmpfs /tmp --dir "$rt" \\',
        # The document portal's hand-over (R17.6): a file the user picks in a portal file chooser is
        # re-exported by xdg-document-portal on its FUSE mount, and the chooser returns the path
        # $rt/doc/<docid>/<name>. The portal's by-app/<id> view holds just this app's documents, so it is
        # bound at $rt/doc, as Flatpak does; without it the returned path doesn't exist in the sandbox
        # and a Standard app can't open any user file at all. The view is a directory as soon as the
        # portal runs, before anything is exported for the id (checked on xdg-desktop-portal 1.20), so
        # a file picked or passed during the app's very first run is visible at once; -try is only for
        # a session with no document portal, where the bind is skipped and nothing else changes.
        *(['  --bind-try "$rt/doc/by-app/$id" "$rt/doc" \\'] if standard else []),
        # The parts of /sys that GPU drivers and libdrm read to identify /dev/dri nodes (drmGetDevices2
        # maps a node's major:minor through /sys/dev/char); without them Mesa falls back to software
        # rendering. Read-only, the same set Flatpak gives every app.
        '  --ro-bind-try /sys/block /sys/block --ro-bind-try /sys/bus /sys/bus --ro-bind-try /sys/class /sys/class \\',
        '  --ro-bind-try /sys/dev /sys/dev --ro-bind-try /sys/devices /sys/devices \\',
        ('  --bind "$home" "$HOME" --bind "$appdir" "$appdir" \\' if gs["write_app"]
         else '  --bind "$home" "$HOME" --ro-bind "$appdir" "$appdir" \\'),
        '  --ro-bind-try "$HOME/.themes" "$HOME/.themes" --ro-bind-try "$HOME/.icons" "$HOME/.icons" \\',
        '  --ro-bind-try "$HOME/.fonts" "$HOME/.fonts" --ro-bind-try "$HOME/.config/fontconfig" "$HOME/.config/fontconfig" \\',
        # ... and where fonts, icons and themes are installed today (the XDG data dir), read-only too
        '  --ro-bind-try "$HOME/.local/share/fonts" "$HOME/.local/share/fonts" \\',
        '  --ro-bind-try "$HOME/.local/share/icons" "$HOME/.local/share/icons" \\',
        '  --ro-bind-try "$HOME/.local/share/themes" "$HOME/.local/share/themes" \\',
    ]
    # Keep the .AppImage itself visible read-only, so an app that reads $APPIMAGE (set below) resolves
    # it rather than a dangling path (R17.7). $img is the extraction block's copy of appimage_path.
    if appimage_path is not None:
        parts.append('  --ro-bind-try "$img" "$img" \\')
    # Camera: the V4L2 devices themselves, which Chromium/Electron and most apps open directly. Without
    # the grant the app has no camera: the Camera portal is not among PORTAL_INTERFACES (for a host
    # caller it hands over devices without the sandbox's consent), so nothing asks (round six, R6-2).
    if "camera" in gs["devices"]:
        out.append('for d in /dev/video* /dev/media*; do\n'
                   '  if [ -c "$d" ]; then set -- --dev-bind "$d" "$d" "$@"; fi\n'
                   'done\n')
    # Sound: the PipeWire and Pulse sockets, the app identified as sandboxed by .flatpak-info (R17.8).
    # PipeWire/WirePlumber don't stop such a client from recording (verified: WirePlumber 0.4.17,
    # PipeWire 1.0.5), so "play" and "record" bind the same sockets; enforcing the split is deferred.
    if gs["sound"]:
        parts.append('  --ro-bind-try "$rt/pipewire-0" "$rt/pipewire-0" \\')
        parts.append('  --ro-bind-try "$rt/pulse/native" "$rt/pulse/native" \\')
    # The identity marker, in the app's root only: PipeWire/WirePlumber take the app for a sandboxed
    # client from it, and GLib takes its portal use and network availability from it. The bus proxy
    # has none (above), so the portals see a host caller. Nothing binds it at $rt/flatpak-info, which
    # is what GTK3, Qt up to 6.4 and xdg-open would read to switch to the portal file chooser; GTK4,
    # Qt 6.5+ and Chromium read this one and then ask the FileChooser portal, which the proxy denies,
    # so each keeps its own dialog (R17.6.3, PORTAL_INTERFACES).
    parts.append('  --ro-bind "$info" /.flatpak-info \\')
    if shims:
        # xdg-open that asks the host through the OpenURI portal (R17.6.3), first on PATH below. At
        # every level: a Strict app has no bus and so nothing to ask, and the shim says so and fails --
        # the desktop's own xdg-open, found in /usr, would start the host's browser inside the sandbox
        # under a desktop it doesn't know (round five, R5-4: shown with a fake firefox and no
        # XDG_CURRENT_DESKTOP; under Cinnamon or GNOME it failed quietly instead).
        parts.append(f'  --ro-bind-try {q(shims)} {SHIMS_MOUNT} \\')
    netarg = " --share-net" if net else ""
    session = "--seccomp 3" if seccomp else "--new-session"      # keep the terminal, refuse injection
    parts.append(f'  --unshare-all{netarg} --die-with-parent {session} \\')
    path_in = (SHIMS_MOUNT + ":" if shims else "") + "/usr/bin:/bin:/usr/sbin:/sbin"
    parts.append(f'  --clearenv --setenv HOME "$HOME" --setenv PATH {path_in} \\')
    parts.append('  --setenv XDG_RUNTIME_DIR "$rt" \\')
    # Why a Standard app has no session bus, where it has none, for AppKata's xdg-open to say (R17.6.3):
    # it took "no bus" for Strict, and a Standard app has none without xdg-dbus-proxy, or in a session
    # whose bus the filter can't reach (the proxy's block says so at run time; PR #694's review, P1-B3).
    # A Strict app is told nothing: no word and no bus is Strict.
    if standard and not bus:
        parts.append('  --setenv APPKATA_NO_BUS no-filter \\')
    # GTK4 reads /.flatpak-info and takes the portal road for its file dialog; the proxy denies the
    # FileChooser portal (for a host caller it returns paths the sandbox can't open, R17.6.3). GTK 4.14
    # fell back to its own dialog when refused; GTK 4.18 shows *no dialog at all* (round six, R6-4,
    # Ubuntu 25.04), and GTK_USE_PORTAL=0 doesn't stop a marked process from asking. GDK_DEBUG=no-portals
    # does: GTK4 then never asks and uses its own dialog, which shows exactly what the sandbox sees.
    # GTK3 ignores the flag and never asked anyway; GLib's own roads (links through OpenURI when no
    # handler is in view, notifications) read the marker, not this, and are unchanged. The cost is
    # GTK4's other portal dialogs (print, color) -- the in-sandbox versions instead.
    parts.append('  --setenv GDK_DEBUG no-portals \\')
    # A Standard app without the network grant is refused the ProxyResolver portal (CR1.5-28), and
    # GLib asks that portal for a proxy before every connection it makes -- one to a server of the
    # app's own on its loopback too -- and fails the connection when the answer is a refusal (shown
    # with GLib 2.80 and 2.84: Gio.SocketClient to 127.0.0.1 inside an offline-editor, AccessDenied).
    # For a sandbox without the network GLib's answer is "direct://" whatever the portal said, so
    # it is told to give that without asking: its built-in resolver, which knows no proxy.
    if standard and not net:
        parts.append('  --setenv GIO_USE_PROXY_RESOLVER dummy \\')
    # Point the app at the filtered proxy, set *after* --clearenv (and keepenv) so bwrap keeps it.
    # Emitted before --clearenv it was wiped; via the env passthrough it took the host bus address.
    # GTK_USE_PORTAL is deliberately not set either: the portal file chooser would answer a host
    # caller with real paths the sandbox cannot open, so apps use their own dialogs (R17.6.3). An
    # app whose own AppRun sets GTK_USE_PORTAL=1 loses its GTK3 file dialog.
    # With no bus (Strict) the address is set all the same, and leads nowhere: unset, with a display,
    # GLib and libdbus *autolaunch* a bus through dbus-launch (dbus-x11, on every Mint and Ubuntu
    # desktop), inside the sandbox, and the first call on it starts the host's portal services from
    # /usr there too -- a Strict app's `gio open` then waited on them (review 3, R3-33).
    parts.append('  --setenv DBUS_SESSION_BUS_ADDRESS "unix:path=$rt/bus" \\')
    if appimage_path is not None:
        parts.append(f'  --setenv APPDIR "$appdir" --setenv APPIMAGE {q(appimage_path)} --setenv ARGV0 "$appdir/$exe" \\')
    if not cli:                      # a CLI tool's --chdir comes from the working-directory block
        parts.append('  --chdir "$HOME" \\')
    parts.append('  "$@" || status=$?')
    out.append("\n".join(parts))

    # 3. Tear down the proxy (only when there is one), and exit as the program did.
    if bus:
        out.append('\nif [ -n "$proxy" ]; then kill "$proxy" 2>/dev/null || true; rm -f "$sock"; fi')
    out.append("exit $status")
    return "\n".join(out) + "\n"


def launcher_path(app_id: str, apps_root: str) -> str:
    return os.path.join(apps_root, app_id, "run")


def launcher_text(app_id: str, name: str, apps_root: str, appdir: str, exec_rel: str, gs: dict,
                  appimage_path: str | None = None, own: Own | None = None, leads: dict | None = None) -> str:
    """The text :func:`write_launcher` writes for these inputs, without writing anything: the
    helpers it refers to live at fixed paths, so the text is a pure function of the app, its grant
    set and four facts about this machine (the seccomp filter's ABI, whether an app's own sandbox can
    run inside, R17.10.2, whether an xdg-dbus-proxy the launcher runs is here, R17.5, R17.10, and a
    bwrap outside the system's folders, :func:`host_path`) -- and, for a folder grant, where its
    folder led when the grant was judged (`leads`, which the install keeps: a link made since
    changes no launcher's text, CR1.5-53), and where AppKata's own session bus has its socket if in it (R17.3.1), and AppKata's
    own folders, which are in every launcher's never-shared list (`apps_root`, `own`) -- and the startup pass can tell a
    launcher an older AppKata wrote -- or one written before the system changed under it, an upgrade
    to Ubuntu 25.04+, the proxy installed since -- from today's (:func:`install.launcher_is_current`,
    round four R4-4)."""
    return build_launcher(app_id, name, appdir, exec_rel, gs, appimage_path, apps_root,
                          seccomp_path() if seccomp_filter() is not None else None,
                          forward=forward_path(), shims=shims_dir(), inner_sandbox=nested_userns_works(),
                          bus_filter=have_bus_filter(), path=host_path(apps_root), own=own, leads=leads)


def _marker_network(gs: dict) -> bool:
    n = normalize(gs)
    return bool(n["network"]) and n["level"] != "strict"


def helpers_current(app_id: str, gs: dict) -> bool:
    """Whether every file the launcher relies on but names only by path holds what AppKata would
    write today: the app's identity marker, the xdg-open shim (and its exec bit), the file-argument
    helper and the seccomp filter. Their contents aren't in the launcher's text, so comparing that
    alone left an older AppKata's shim or marker in place for good (review 2, F5; round four R4-4's
    class). The startup pass rewrites the launcher, and with it these, when any differs (R17.4)."""
    want: list[tuple[str, bytes]] = [
        (identity_path(app_id), flatpak_info_text(app_id, _marker_network(gs)).encode()),
        (os.path.join(shims_dir(), "xdg-open"), XDG_OPEN_SHIM.encode()),
        (forward_path(), FORWARD_HELPER.encode())]
    if (filt := seccomp_filter()) is not None:
        want.append((seccomp_path(), filt))
    for path, data in want:
        try:
            with open(path, "rb") as f:
                if f.read() != data:
                    return False
        except OSError:
            return False
    return os.access(os.path.join(shims_dir(), "xdg-open"), os.X_OK)


def write_launcher(app_id: str, name: str, apps_root: str, appdir: str, exec_rel: str, gs: dict,
                   appimage_path: str | None = None, own: Own | None = None, leads: dict | None = None) -> str:
    """Write `<apps_root>/<app>/run`, the identity marker and the shared helpers it calls, and return
    the launcher path (R17.4). `leads`: where each granted folder led when its grant was judged
    (:func:`folder_leads`); without it each is judged now."""
    write_flatpak_info(app_id, network=_marker_network(gs))
    write_seccomp_filter()
    write_forward_helper()
    write_shims()
    path = launcher_path(app_id, apps_root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Written beside and renamed over, never truncated in place: every running instance of the app
    # is a waiting `sh` with this file open that has yet to read its teardown, and a sandbox change,
    # an update or the startup pass rewrites it while apps run. Truncating the inode made such a shell
    # find EOF (no teardown, exit 0, the socket left behind) or read the new text at its old offset
    # (round five, R5-3). The old inode stays whole for the shells that hold it. Its text is written
    # as the paths' own bytes, UTF-8 or not (#689's review, P4-1: written as text, an install folder
    # whose name isn't UTF-8 stopped a sandboxed app's install with Python's encoding error), by the
    # helper that writes every file here, which removes the file beside when the write fails.
    return _write_whole(path, os.fsencode(launcher_text(app_id, name, apps_root, appdir, exec_rel, gs, appimage_path, own, leads)), 0o755)


def _write_whole(path: str, data: bytes, mode: int) -> str:
    """Write `data` to `path` whole or not at all, as the app-menu files are (install._write_whole,
    imported here when called: install imports this module): beside it, renamed over it, and the
    file beside removed when the write or the rename fails (a full disk). Every file AppKata keeps
    for the sandboxes goes through it: the launcher, its identity marker, the seccomp filter, the
    file-argument helper, the xdg-open shim and a private home's owner record. #689's review,
    P5-B3: the five beside the launcher were written to `<name>.<pid>.tmp` and renamed with nothing
    removing the .tmp on a failure, so each failed write left one in `.identity/`, its `apps/` or
    `bin/`, or `.owners/`, one more for each AppKata process that tried, and nothing removed them."""
    from .install import _write_whole as write
    return write(path, data, mode)


# -------------------------------------------------------------------------- AppImage extraction (R17.7)

def extracted_dir(appdir_parent: str, version: str) -> str:
    """Where a sandboxed AppImage is extracted: beside the kept `.AppImage` (R17.7). Derived cache."""
    from .install import _safe
    return os.path.join(appdir_parent, _safe(version) + ".extracted")


def appimage_exec(extracted: str) -> str:
    """The program to run from an extracted AppImage, relative to the extracted dir (R17.7). The
    AppImage spec puts `AppRun` at the root of squashfs-root, so it's always that. Extraction is
    lazy, in the launcher itself (`_EXTRACT_BLOCK`), so `extracted` need not exist yet."""
    return "AppRun"
