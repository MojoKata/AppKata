"""The AppKata.md trust file: parsing (R10.1–R10.4) and editing a review (8.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cmp_to_key

from . import versions
from .assets import FILTER_LENGTH, NO_MEMORY, filter_fault
from .urls import try_normalize

COLUMNS = ["app", "source", "tags", "trust", "rating"]
HEADER = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|"
TAG_RE = re.compile(r"^[a-z][a-z0-9]*$")
PREDEFINED_TAGS = ["foss", "donation", "freemium", "saas", "spyware", "malware", "ads", "tracking", "nonfreenet",
                   "nonfreedep", "nonfreeassets", "upstreamnonfree", "knownvuln", "unmaintained", "archived", "nsfw",
                   "reproducible", "signed", "offline", "portable"]
WARNING_TAGS = {"spyware", "malware", "ads", "tracking", "knownvuln"}
TAG_MEANINGS = {
    "foss": "Free and open source", "donation": "The author accepts donations", "freemium": "Free, with paid features",
    "saas": "An account is required to use the app", "spyware": "Collects data about the user without consent",
    "malware": "Harmful or malicious", "ads": "Shows advertising", "tracking": "Telemetry or analytics",
    "nonfreenet": "Relies on a non-free network service", "nonfreedep": "Depends on non-free components",
    "nonfreeassets": "Artwork or data under a non-free license",
    "upstreamnonfree": "Upstream contains non-free parts that are stripped out",
    "knownvuln": "Has a known, unfixed vulnerability", "unmaintained": "No upstream activity for a long time",
    "archived": "The repository is archived", "nsfw": "Adult content", "reproducible": "Reproducible builds verified",
    "signed": "Release binaries are signed or have checksums", "offline": "Works fully without a network",
    "portable": "Runs without installation",
}


# "## <App>::Settings" and "### <App>[<version>]::Settings" (R10.3.1): a review's Trust,
# Rating and Tags, its recommended install options (R4.3.1, R4.10), the Source settings that are about the
# app rather than the user (forge and download filter, R2.6), and its package channels (R16.1.3); Track only
# and pre-releases are personal, so not here. Each line is "- <Option>: <value>" or
# "- <Option> (<platform>): <value>"; a platform line overrides the line without one there.
# "Install for me" and "Install for everyone" are no recommendations but two facts of the app's Windows installer
# (R15.7.2): whether it installs for one account when asked to, and whether it installs for everyone when asked
# to, each "yes" or "no". A line of either with no value clears the fact a review before it carried (INSTALL_FOR,
# CLEARED; the walk thru of Dec 31, approved 11:47 PM, which replaced the one line "Installs for").
SETTINGS_KEYS = {"app menu": "appMenu", "command link": "commandLink", "stable name link": "stableName",
                 "forge": "forge", "download filter": "assetFilter", "auto update": "autoUpdate", "auto updates": "autoUpdate",
                 "install for me": "installForMe", "install for everyone": "installForEveryone",
                 "flatpak": "flatpak", "debian package": "debianPackage", "fedora package": "fedoraPackage", "channel": "channel",
                 "sandbox": "sandbox", "sandbox folders": "sandboxFolders", "sandbox network": "sandboxNetwork",
                 "sandbox sound": "sandboxSound", "sandbox devices": "sandboxDevices", "sandbox services": "sandboxServices",
                 "sandbox mpris name": "sandboxMprisName", "sandbox app folder": "sandboxAppFolder"}
SETTINGS_LABELS = {"appMenu": "App menu", "commandLink": "Command link", "stableName": "Stable name link",
                   "forge": "Forge", "assetFilter": "Download filter", "autoUpdate": "Auto update",
                   "installForMe": "Install for me", "installForEveryone": "Install for everyone",
                   "flatpak": "Flatpak", "debianPackage": "Debian package", "fedoraPackage": "Fedora package", "channel": "Channel",
                   "sandbox": "Sandbox", "sandboxFolders": "Sandbox folders", "sandboxNetwork": "Sandbox network",
                   "sandboxSound": "Sandbox sound", "sandboxDevices": "Sandbox devices", "sandboxServices": "Sandbox services",
                   "sandboxMprisName": "Sandbox MPRIS name", "sandboxAppFolder": "Sandbox app folder"}
SETTINGS_ORDER = ("appMenu", "commandLink", "stableName", "forge", "assetFilter", "autoUpdate", "installForMe", "installForEveryone",
                  "flatpak", "debianPackage", "fedoraPackage", "channel",
                  "sandbox", "sandboxFolders", "sandboxNetwork", "sandboxSound", "sandboxDevices", "sandboxServices",
                  "sandboxMprisName", "sandboxAppFolder")
# The suggested sandbox template, and each kind of grant changed from it (R17.3, R10.3.1); Linux-only.
# Kept equal to sandbox.TEMPLATE_ORDER (a test checks), without importing the sandbox module here.
SANDBOX_TEMPLATES = ("strict", "standard", "offline-editor", "online-app", "messenger", "media-player", "developer", "cli-tool")
# The words each sandbox set line knows, equal to sandbox.LINE_NAMES (a test checks), as above
SANDBOX_SETS = {"sandboxSound": {"play", "record"}, "sandboxDevices": {"camera", "x11", "xwayland"},
                "sandboxServices": {"notifications", "keep-awake", "inhibit", "tray", "media-keys", "mpris", "passwords",
                                    "secrets", "password-service", "secrets-provide"}}
# The app's own MPRIS name (R17.5.1): a bus name below org.mpris.MediaPlayer2, or every name below
# one with a `.*` suffix; equal to sandbox.mpris_name's (a test checks), as above
_MPRIS_NAME = re.compile(r"org\.mpris\.MediaPlayer2(\.[A-Za-z_-][A-Za-z0-9_-]*)+(\.\*)?")
VERDICT = ("trust", "rating", "tags")          # a review's own values, never platform-specific (R10.3.1)
# The two facts of an app's Windows installer, by the choice of the install dialog's Install for row each is about
# (R15.7.2): True ("yes"), False ("no"), or CLEARED, a line with no value, which ends a fact carried from an earlier
# review from its version on (R10.3.2) and is no fact to any reader (resolve_settings leaves it out).
INSTALL_FOR = {"me": "installForMe", "everyone": "installForEveryone"}
CLEARED = ""
CHANNELS = ("release", "flatpak", "package")
FORGE_NAMES = {"github": "github", "github enterprise": "ghe", "ghe": "ghe", "gitlab": "gitlab", "forgejo": "forgejo",
               "codeberg": "forgejo", "gitea": "gitea"}
FORGE_WRITE = {"github": "github", "ghe": "github enterprise", "gitlab": "gitlab", "forgejo": "forgejo", "gitea": "gitea"}
_FLATPAK = re.compile(r"^(?:[A-Za-z0-9_.-]+\s+)?[A-Za-z][\w-]*(?:\.[\w-]+){2,}$")
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")


# Characters a quoted value is shown without: the control characters, the line and paragraph separators, and
# the marks that turn the direction of the text around them (a warning's own words could be made to read
# in another order). Each is shown as U+FFFD.
_UNSHOWN = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def _quoted(value: str) -> str:
    """A file's own value as a parse warning quotes it: its first 80 characters, none of them one that
    changes how the line around it is drawn (_UNSHOWN). It is text wherever it is shown (PR #1107's review,
    P1-2: Add trust's preview named no format for it, and read it for markup)."""
    return _UNSHOWN.sub("\ufffd", value if len(value) <= 80 else value[:80] + "…")


def _named(value: str) -> str:
    """A name or a word of the file as a parse warning repeats it: an app's name, a table cell, a tag. Its
    first 40 characters, shown as a quoted value is (`_quoted`). Every warning of an app's Settings names
    the app, so a name of any length made every such warning that long (#1107's review, P1-13: 52,631
    warnings under a 2,000-character name were 108 MB, kept in the database at every sync)."""
    return _UNSHOWN.sub("\ufffd", value if len(value) <= 40 else value[:40] + "…")


# How many parse warnings of one file are kept; the rest are counted in one last line, "(+N more)", as a
# toast counts the messages it doesn't say (R5.5.1). One line of a file can make a warning, so a file of a
# megabyte made tens of thousands, all stored with its Trust.
WARNINGS_KEPT = 100
_MORE = re.compile(r"^\(\+(\d+) more\)$")


def kept_warnings(warnings: list[str]) -> list[str]:
    """A file's parse warnings as they are kept: the first WARNINGS_KEPT, then "(+N more)" for the rest."""
    more = len(warnings) - WARNINGS_KEPT
    return list(warnings) if more <= 0 else [*warnings[:WARNINGS_KEPT], f"(+{more} more)"]


def warning_count(kept: list[str]) -> int:
    """How many parse warnings a file had, from what is kept of them (`kept_warnings`)."""
    m = _MORE.match(kept[-1]) if kept else None
    return len(kept) - 1 + int(m.group(1)) if m else len(kept)


def shown_warnings(kept: list[str], at_most: int) -> list[str]:
    """What a place with room for `at_most` warnings shows of a file's: the first of them, then "(+N more)"
    for every other the file had, those not kept too."""
    count = warning_count(kept)
    return list(kept[:count]) if count <= at_most else [*kept[:at_most], f"(+{count - at_most} more)"]


def _filter_text(raw: str) -> str:
    """A Download filter line's pattern: best written in backticks, so Markdown leaves it alone."""
    raw = raw.strip()
    return raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] == "`" else raw


# What the Download filters of one file may hold in all, in characters (R10.3.1). Each filter of a
# file is compiled to check it, and what that costs goes by the filter's text, not by the memory it
# may use: RE2 takes a third of a millisecond to read one `\PL`, whatever follows. A file from
# outside can be all filter lines: 300 of them took 2 s and a megabyte of them three and a half
# minutes, at the preview before the file's signature is looked at, and again in the window's own
# thread when the Trust is added (PR #781's review, B1-1). With this room a megabyte of those lines
# takes half a second, and the dearest file found (the room full of `\PL\PL` and one character
# more) 2.4 s, once in a process (assets._compiled); 400 filters of 40 characters fit, no two alike.
FILTER_ROOM = 16384


class _FilterRoom:
    """The Download filters one file has had checked, each with what the check found, and the room
    left for more of them."""

    def __init__(self) -> None:
        self.found: dict[str, str] = {}         # each filter checked: why it isn't valid, "" when it is
        self.left = FILTER_ROOM
        self.full = False

    def fault(self, rx: str) -> str | None:
        """Why this filter isn't valid, "" when it is, or None when the file may not have it checked.
        One the file gave before is answered from here, and costs nothing again; a new one is
        checked when it fits in the room left. The first that doesn't fit closes the room to every
        new filter after it, so a file is read the same way whatever follows.

        The room kept only which filters it had taken, and each line was checked again, a check
        that is free while the cache of compiled filters still has the filter
        (assets.FILTERS_KEPT). The room holds more filters than that cache: a file of 4190, each
        given six times, had every line compiled, 10 s for 0.65 MB (PR #781's review, P2-1)."""
        if len(rx) > FILTER_LENGTH:         # not valid for its length alone, and never compiled: it takes no room
            return filter_fault(rx)
        if rx in self.found:
            return self.found[rx]
        if self.full or len(rx) > self.left:
            self.full = True
            return None
        self.left -= len(rx)
        why = self.found[rx] = filter_fault(rx)         # RE2 syntax (R10.3.1), checked by what runs it
        return why


def _setting_value(key: str, raw: str):
    """A Settings line's value, or None when it isn't valid for that option. A Download filter is
    not read here: its file's room checks it (:class:`_FilterRoom`)."""
    raw = raw.strip()
    if key == "forge":
        return FORGE_NAMES.get(raw.strip("`").lower())
    if key == "flatpak":
        v = " ".join(raw.strip("`").split())
        return v if _FLATPAK.match(v) else None
    if key in ("debianPackage", "fedoraPackage"):
        v = raw.strip("`").strip()
        return v if _PACKAGE.match(v) else None
    if key == "channel":
        v = raw.strip("`").strip().lower()
        return v if v in CHANNELS else None
    if key in INSTALL_FOR.values():      # a fact of the installer: yes or no, and nothing else (R15.7.2)
        return {"yes": True, "no": False}.get(raw.strip("`").strip().lower())
    if key == "sandbox":                 # a template name or "off" (R17.3)
        v = raw.strip("`").strip().lower()
        return v if v in SANDBOX_TEMPLATES or v == "off" else None
    if key == "sandboxFolders":          # kept as written; parsed by sandbox.parse_folders (R17.3.1)
        v = raw.strip("`").strip()
        return v or None
    if key == "sandboxMprisName":
        v = raw.strip("`").strip()
        return v if len(v) <= 255 and _MPRIS_NAME.fullmatch(v) else None
    if key in SANDBOX_SETS:              # kept as written, its known words only; parsed by sandbox.parse_set
        words = [w.strip() for w in raw.strip("`").split(",") if w.strip()]
        ok = [w for w in words if w.lower().lstrip("+-") in SANDBOX_SETS[key] or w.lower() == "none"]
        return ", ".join(ok) or None
    v = raw.split()[0].lower() if raw else ""
    return True if v in ("yes", "true", "on", "1") else False if v in ("no", "false", "off", "0") else None
# platform names in AppKata.md → the internal values (LINUX, WIN, MAC), and back
PLATFORM_NAMES = {"linux": "LINUX", "win": "WIN", "windows": "WIN", "mac": "MAC", "macos": "MAC"}
PLATFORM_WRITE = {"LINUX": "linux", "WIN": "windows", "MAC": "macos"}
PLATFORM_OF_OS = {"linux": "LINUX", "windows": "WIN", "macos": "MAC"}
_SETTING_LINE = re.compile(r"^\s*[-*]\s*([^:(]+?)\s*(?:\(\s*([A-Za-z]+)\s*\))?\s*:\s*(.+?)\s*$")
# ...and a line with no value, which only the installer's two facts read: it clears a carried one (CLEARED)
_EMPTY_LINE = re.compile(r"^\s*[-*]\s*([^:(]+?)\s*(?:\(\s*([A-Za-z]+)\s*\))?\s*:\s*$")


def settings_heading(app: str, version: str = "") -> str:
    return f"### {app}[{version}]::Settings" if version else f"## {app}::Settings"


def _parse_block(lines: list[str], where: str = "", room: _FilterRoom | None = None) -> tuple[dict, dict, list[str]]:
    """A Settings sub-section's lines: (options as {"appMenu": True, …, "platforms": {"WIN": {…}}},
    the review's own Trust/Rating/Tags, parse warnings). Unknown options and platforms are ignored.
    room: its file's room for Download filters; a block read alone has a file's."""
    room = _FilterRoom() if room is None else room
    out: dict = {}
    verdict: dict = {}
    warns: list[str] = []
    for l in lines:
        m = _SETTING_LINE.match(l)
        if not m:
            m = _EMPTY_LINE.match(l)
            key = SETTINGS_KEYS.get(m.group(1).strip().lower()) if m else None
            if key in INSTALL_FOR.values():
                plat = PLATFORM_NAMES.get(m.group(2).lower()) if m.group(2) else None
                if plat:
                    out.setdefault("platforms", {}).setdefault(plat, {})[key] = CLEARED
                elif not m.group(2):
                    out[key] = CLEARED
            continue
        name = m.group(1).strip().lower()
        if name in VERDICT:
            if m.group(2):
                warns.append(f"{where}: a platform on “{_named(m.group(1).strip())}” is ignored.")
                continue
            if name == "tags":
                tags = [t.strip().lower() for t in m.group(3).split(",") if t.strip()]
                bad = [t for t in tags if not TAG_RE.match(t)]
                if bad:
                    warns.append(f"{where}: invalid tag{'s' if len(bad) > 1 else ''} {_named(', '.join(bad))}.")
                    continue
                verdict["tags"] = list(dict.fromkeys(tags))
            else:
                try:
                    verdict[name] = parse_value(m.group(3))
                except ValueError as e:
                    warns.append(f"{where}: “{_named(str(e))}” isn't a value from 0 to 5.")
            continue
        key = SETTINGS_KEYS.get(name)
        if not key:
            continue
        if key == "assetFilter":
            rx = _filter_text(m.group(3))
            shown = _quoted(rx)
            on = f" ({m.group(2)})" if m.group(2) else ""
            had_room = not room.full
            why = room.fault(rx)
            if why is None:              # not compiled, and said once: a file can be all such lines
                if had_room:
                    warns.append(f"{where}: the Download filter{on} “{shown}” is past the {FILTER_ROOM:,} characters a file's "
                                 "Download filters may hold in all; it and every new filter after it are ignored.")
                continue
            if why == NO_MEMORY:
                # Not the filter's fault, and not dropped for it: a file read without it had its
                # reviews stored without it at every sync, until the first sync after a restart
                # (PR #815's review, P2-3). Kept, it chooses no file until then (assets.offered).
                warns.append(f"{where}: the Download filter{on} “{shown}” wasn't read ({why}); it's kept, and not used until then.")
            elif why:                    # said, since the file AppKata picks is then not the reviewer's (CR1 #249)
                warns.append(f"{where}: the Download filter{on} “{shown}” isn't valid RE2 syntax ({why}); it's ignored.")
                continue
            value = rx
        else:
            # (a value of spaces alone is no value: the line clears, as the one that ends at its colon does)
            value = CLEARED if key in INSTALL_FOR.values() and not m.group(3).strip() else _setting_value(key, m.group(3))
            if value is None:
                if key in INSTALL_FOR.values():  # said: "sometimes" or "everyone" reads as a value, and is none
                    shown = _quoted(m.group(3))
                    on = f" ({m.group(2)})" if m.group(2) else ""
                    warns.append(f"{where}: the {SETTINGS_LABELS[key]}{on} value “{shown}” isn't “yes” or “no”, the ones it takes; it's ignored.")
                continue
        if m.group(2):
            plat = PLATFORM_NAMES.get(m.group(2).lower())
            if plat:
                out.setdefault("platforms", {}).setdefault(plat, {})[key] = value
        else:
            out[key] = value
    return out, verdict, warns


# The file's block rules, which are CommonMark's and so GitHub's (R10.1): one function for a heading and one for
# code fences, for every reader and writer of the file. Each of seven places had a rule of its own: a fence was
# any line that starts with three backticks after any whitespace, and a heading `#` at the line's very start
# with any whitespace after it. So a paragraph line such as "```x``` note" (no fence: a backtick fence's info
# string holds no backtick) hid the Trust table or swallowed the next app's section, " # Bar" (a heading) was
# text of the section before it, and "#\u00a0Bar" (a paragraph) started a section: a version was then given the
# Trust's table value where its own review says Avoid, with no warning (pass 4 of #1096's review, P4-26).
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _heading(line: str) -> tuple[int, str] | None:
    """(level, text) of an ATX heading, or None: up to three spaces, one to six `#`, then a space or a tab or the
    line's end. The text is without the spaces and tabs around it and without a closing run of `#` that a space
    or tab comes before ("# C#" is the heading "C#")."""
    m = _HEADING.fullmatch(line)
    if not m:
        return None
    text = (m.group(2) or "").strip(" \t")
    text = re.sub(r"(?:^|[ \t]+)#+$", "", text)
    return len(m.group(1)), text


def _app_heading(line: str) -> str | None:
    """The app a `# <App>` line names (R10.3), or None: a first-level heading with a text."""
    h = _heading(line)
    return h[1] if h and h[0] == 1 and h[1] else None


def _fence_open(line: str) -> tuple[str, int] | None:
    """(the fence's character, its length) where the line opens a fenced code block: up to three spaces, three or
    more backticks with no backtick after them in the line, or three or more tildes."""
    m = _FENCE.fullmatch(line)
    if not m or (m.group(1)[0] == "`" and "`" in m.group(2)):
        return None
    return m.group(1)[0], len(m.group(1))


def _fenced(lines: list[str]) -> bytearray:
    """For each of these lines, whether it is code: a fence's own line or a line inside one. A fence is closed by
    a line of its own character alone, at least as long as the one that opened it, and one never closed runs to
    the end."""
    out, fence, inside = bytearray(len(lines)), None, 0      # (a byte a line: a Trust's file has no bound, see `_lines`)
    for n, line in enumerate(lines):
        if fence is not None and inside and line.strip(" \t") and len(line) - len(line.lstrip(" ")) < inside:
            fence, inside = None, 0         # the list item ended, and its fence with it: this line is read afresh
        if fence is None:
            inside, rest = _in_list_items(line)
            fence = _fence_open(rest)
            if fence is None:
                inside = 0
            out[n] = fence is not None
            continue
        out[n] = True
        m = _FENCE.fullmatch(line[inside:])
        if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip(" \t"):
            fence, inside = None, 0
    return out


# A list item's marker and the spaces after it (CommonMark 5.2): the item's content starts after them, and its
# lines are indented by their width.
_LIST_MARKER = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)]) {1,4}(?! )")


def _in_list_items(line: str) -> tuple[int, str]:
    """(the width of the list markers a line starts with, the line after them): (0, the line) for one that starts
    no list item. A fence opened right after a marker ("- ```") is a fence of that item: its lines are the ones
    indented by the markers' width, to the line that closes it there or to the item's end, which is the first
    line with text that is indented less (:func:`_fenced`).

    The fence rule read a line at the file's top level alone, so a fence on a marker's line was none, and its
    code lines, indented by two, were read as the file's own: since a heading may be indented up to three
    spaces (P4-26), "  # Bar" and "  ### Bar[1.0]::Settings" with "  - Trust: 0" in an example inside such a
    fence were an app's section and a version's verdict, which GitHub shows as code; and the fence's closing
    line, indented, opened a fence that ran on over the sections after it (pass 5 of #1096's review, P5-20,
    P5-21). Other containers (a block quote's, a fence on a later line of an item) are read as before."""
    width = 0
    while (m := _LIST_MARKER.match(line, width)) and m.end() < len(line):
        width = m.end()
    return width, line[width:]


def _section_blocks(app: str, lines: list[str]) -> list[tuple[str, str, int, int]]:
    """The parts of an app's section (R10.3), the lines after its `# <App>` heading:
    (kind, version, start, end). Kinds: "app" (the app review's text), "appsettings", "version"
    (from its `## <App>[<version>]` heading), "details", "vsettings", and "text": other text after a
    Settings or Details list, which belongs to the review before it (its version, or "" for the app)."""
    a = re.escape(app)
    rx_set = re.compile(rf"{a}\s*::\s*Settings", re.I)
    rx_ver = re.compile(rf"{a}\s*\[([^\]]*)\]", re.I)
    rx_sub = re.compile(rf"{a}\s*\[([^\]]*)\]\s*::\s*(Details|Settings)", re.I)
    blocks: list[tuple[str, str, int, int]] = []
    kind, ver, start, owner = "app", "", 0, ""
    code = _fenced(lines)
    for i, line in enumerate(lines):
        if code[i]:
            continue
        level, text = _heading(line) or (0, "")
        if level == 2 and rx_set.fullmatch(text):
            new = ("appsettings", "")
        elif level == 2 and (m := rx_ver.fullmatch(text)):
            new = ("version", m.group(1).strip())
        elif level == 3 and (m := rx_sub.fullmatch(text)):
            new = ("details" if m.group(2).lower() == "details" else "vsettings", m.group(1).strip())
        elif kind in ("appsettings", "details", "vsettings") and level and text:
            new = ("text", owner)
        else:
            continue
        blocks.append((kind, ver, start, i))
        kind, ver, start = new[0], new[1], i
        if kind == "version":
            owner = ver if ver else "\0"
        elif kind == "appsettings":
            owner = ""
    blocks.append((kind, ver, start, len(lines)))
    return blocks


def _details_lines(lines: list[str]) -> list[list[str]]:
    out = []
    for l in lines:
        m = re.match(r"^\s*[-*]\s*([^:]+?)\s*:\s*(.*?)\s*$", l)
        if m:
            out.append([m.group(1), m.group(2)])
    return out


def parse_section(app: str, section: str, room: _FilterRoom | None = None) -> tuple[dict, list[str]]:
    """An app's section (R10.3): ({"text": the app review's text, "opts": its options,
    "verdict": its own Trust/Rating/Tags, "versions": [{"v", "text", "details", "opts", "verdict"}]},
    parse warnings). Version reviews are in file order. room: its file's room for Download filters;
    a section read alone has a file's."""
    room = _FilterRoom() if room is None else room
    lines = _lines(section)
    out = {"text": [], "opts": {}, "verdict": {}, "versions": []}
    vers: dict[str, dict] = {}
    warns: list[str] = []
    subs = []
    for kind, v, s, e in _section_blocks(app, lines):
        if kind == "app":
            out["text"] += lines[s:e]
        elif kind == "text":
            if v == "":
                out["text"] += lines[s:e]
            elif v in vers:
                vers[v]["text"] += lines[s:e]
        elif kind == "appsettings":
            opts, verdict, w = _parse_block(lines[s + 1:e], f"{_named(app)}::Settings", room)
            out["opts"] = merge_settings(out["opts"], {k: x for k, x in opts.items() if k != "platforms"}, "")
            for p, d in (opts.get("platforms") or {}).items():
                out["opts"].setdefault("platforms", {}).setdefault(p, {}).update(d)
            out["verdict"].update(verdict)
            warns += w
        elif kind == "version":
            if not v:
                warns.append(f"“## {_named(app)}[]” names no version; it's ignored.")
            elif v in vers:
                warns.append(f"“{_named(app)}” has two reviews of {_named(v)}; the second is ignored.")
            else:
                vers[v] = {"v": v, "text": lines[s + 1:e], "details": [], "opts": {}, "verdict": {}}
                out["versions"].append(vers[v])
        else:
            subs.append((kind, v, s, e))
    for kind, v, s, e in subs:
        label = "Details" if kind == "details" else "Settings"
        if v not in vers:
            warns.append(f"“### {_named(app)}[{_named(v)}]::{label}” names no review of it; it's ignored.")
        elif kind == "details":
            vers[v]["details"] += _details_lines(lines[s + 1:e])
        else:
            opts, verdict, w = _parse_block(lines[s + 1:e], f"{_named(app)}[{_named(v)}]::Settings", room)
            vers[v]["opts"], vers[v]["verdict"] = opts, verdict
            warns += w
    out["text"] = "\n".join(out["text"]).strip("\n")
    for r in out["versions"]:
        r["text"] = "\n".join(r["text"]).strip("\n")
    return out, warns


def split_settings(app: str, section: str) -> tuple[str, dict]:
    """(the app review's text, its options), without version reviews (R10.3, R10.3.1)."""
    p, _ = parse_section(app, section)
    return p["text"], p["opts"]


def _resolve_block(settings: dict, os_name: str) -> dict:
    out = {k: v for k, v in (settings or {}).items() if k != "platforms" and not k.startswith("_")}
    out.update(((settings or {}).get("platforms") or {}).get(PLATFORM_OF_OS.get(os_name, ""), {}))
    return out


def resolve_settings(settings: dict, os_name: str, version: str | None = None, dates: dict | None = None) -> dict:
    """The options that apply on this platform ("linux", "windows", "macos"): a platform's own
    line wins over the line without one. With version reviews, the options carried to `version`
    (the newest review when None; R10.3.3, R10.3.5)."""
    if (settings or {}).get("_versions"):
        found = review_for(settings, None, version, os_name, dates)["opts"]
    else:
        found = _resolve_block(settings, os_name)
    # a fact of the installer that a line cleared is none here: the line's work was to end what was carried
    return {k: v for k, v in found.items() if not (k in INSTALL_FOR.values() and v == CLEARED)}


def _cmp(a: str, b: str, dates: dict | None) -> int | None:
    """Two versions compared as in R9.4; a version that isn't semver-like by its release's date."""
    c = versions.compare(a, b)
    if c is None and dates and dates.get(a) and dates.get(b):
        c = (dates[a] > dates[b]) - (dates[a] < dates[b])
    return c


def ordered_versions(revs: list[dict], dates: dict | None = None) -> list[dict]:
    return sorted(revs, key=cmp_to_key(lambda x, y: _cmp(x["v"], y["v"], dates) or 0))


def reviews_over_versions(settings: dict, table: dict | None, os_name: str, dates: dict | None = None) -> list[dict]:
    """A Trust's reviews of an app, the app review first, then its version reviews in version order,
    each with the Trust, Rating, Tags and options that apply from its version on (R10.3.3):
    a review's own line, else the value carried from the review before it. The app review without
    its own Trust/Rating/Tags takes them from the earliest version review that has them, else the
    table row; the table row is the newest review's. table: {"trust", "rating", "tags"} or None."""
    s = settings or {}
    vers = ordered_versions(list(s.get("_versions") or []), dates)
    own = dict(s.get("_app") or {})
    for k in VERDICT:
        if k not in own:
            first = next((r["verdict"][k] for r in vers if k in (r.get("verdict") or {})), _NONE)
            if first is not _NONE:
                own[k] = first
            elif table and k in table:
                own[k] = table[k]
    chain = [{"version": "", "text": "", "details": [], "own": dict(s.get("_app") or {}),
              "trust": own.get("trust"), "rating": own.get("rating"), "tags": list(own.get("tags") or []),
              "opts": _resolve_block(s, os_name)}]
    for r in vers:
        prev, mine = chain[-1], r.get("verdict") or {}
        chain.append({"version": r["v"], "text": r.get("text", ""), "details": r.get("details") or [], "own": dict(mine),
                      **{k: (list(mine[k]) if k == "tags" else mine[k]) if k in mine else prev[k] for k in VERDICT},
                      "opts": {**prev["opts"], **_resolve_block(r.get("opts") or {}, os_name)}})
    if table is not None:
        chain[-1].update({k: table[k] for k in VERDICT if k in table})
    return chain


_NONE = object()


def review_for(settings: dict, table: dict | None, version: str | None, os_name: str, dates: dict | None = None,
               chain: list[dict] | None = None) -> dict:
    """A Trust's review that applies to `version` (R10.3.5): its newest version review
    of that version or older, else its app review. A version that can't be placed matches only a
    review of exactly that version, else gets the newest review; None is the newest."""
    chain = chain or reviews_over_versions(settings, table, os_name, dates)
    if version is None or len(chain) == 1:
        return chain[-1] if version is None else chain[0]
    placed = exact = None
    comparable = False
    for r in chain[1:]:
        if r["version"] == version:
            exact = r
        c = _cmp(r["version"], version, dates)
        if c is None:
            continue
        comparable = True
        if c <= 0:
            placed = r
    return placed or exact or (chain[0] if comparable else chain[-1])


def verdict_lines(trust: int | None, rating: int | None, tags: list[str]) -> list[str]:
    out = []
    if trust is not None:
        out.append(f"- Trust: {trust}")
    if rating is not None:
        out.append(f"- Rating: {rating}")
    if tags:
        out.append(f"- Tags: {', '.join(tags)}")
    return out


# options whose right value depends on the platform; the review dialog writes them for this one.
# The Sandbox* lines are Linux-only (R10.3.1), so they're written as this platform's lines too.
SANDBOX_KEYS = ("sandbox", "sandboxFolders", "sandboxNetwork", "sandboxSound", "sandboxDevices", "sandboxServices",
                "sandboxMprisName", "sandboxAppFolder")
PLATFORM_SPECIFIC = {"autoUpdate", "assetFilter", *INSTALL_FOR.values(), *SANDBOX_KEYS}


def merge_settings(old: dict, new: dict, os_name: str) -> dict:
    """The review dialog's options (this computer's, R8.4.7) merged into the file's.
    Auto update and the download filter depend on the platform, so they're written as this
    platform's lines; the others become lines without a platform, and this platform's lines for
    them are dropped so the new values apply here too. Everything else in the file is kept."""
    out = {k: v for k, v in (old or {}).items() if k != "platforms"}
    plats = {p: dict(v) for p, v in ((old or {}).get("platforms") or {}).items()}
    me = PLATFORM_OF_OS.get(os_name, "")
    mine = plats.setdefault(me, {}) if me else {}
    for k, v in new.items():
        if v is None:                     # a line to drop: the sandbox is written whole (review 2, F9)
            out.pop(k, None)
            mine.pop(k, None)
        elif k in PLATFORM_SPECIFIC and me:
            mine[k] = v
        else:
            out[k] = v
            mine.pop(k, None)
    plats = {p: v for p, v in plats.items() if v}
    if plats:
        out["platforms"] = plats
    return out


def options_to_write(full: dict, version: str, new: dict, os_name: str, dates: dict | None = None) -> dict:
    """The options for a review's Settings (R8.4.7): this computer's options merged
    into the review's own lines; for a version review, only those that differ from the values
    carried from the review before it (R10.3.3)."""
    full = full or {}
    if not version:
        return merge_settings({k: v for k, v in full.items() if not k.startswith("_")}, new, os_name)
    vers = list(full.get("_versions") or [])
    mine = next((r for r in vers if r["v"] == version), None)
    others = {**full, "_versions": [r for r in vers if r["v"] != version]}
    carried = review_for(others, None, version, os_name, dates)["opts"] if others["_versions"] else _resolve_block(full, os_name)
    return merge_settings((mine or {}).get("opts") or {}, {k: v for k, v in new.items() if carried.get(k) != v}, os_name)


def _format_value(key: str, v) -> str:
    if key == "assetFilter":
        return f"`{v}`"
    if key == "forge":
        return FORGE_WRITE.get(v, v)
    if key in ("flatpak", "debianPackage", "fedoraPackage", "channel", "sandbox", "sandboxFolders", "sandboxMprisName",
               *SANDBOX_SETS):
        return str(v)
    if key in INSTALL_FOR.values() and v == CLEARED:      # the line with no value, written back as it was read
        return ""
    return "yes" if v else "no"


def settings_rows(settings: dict) -> list[tuple[str, str, str]]:
    """(option, platform or "", line) in the order AppKata writes them: the lines without a
    platform, then each option's platform lines (LINUX, WIN, MAC)."""
    rows = [(k, "", f"- {SETTINGS_LABELS[k]}: {_format_value(k, settings[k])}".rstrip()) for k in SETTINGS_ORDER if k in settings]
    plats = settings.get("platforms") or {}
    for k in SETTINGS_ORDER:
        for p in ("LINUX", "WIN", "MAC"):
            if k in plats.get(p, {}):
                rows.append((k, p, f"- {SETTINGS_LABELS[k]} ({PLATFORM_WRITE[p]}): {_format_value(k, plats[p][k])}".rstrip()))
    return rows


def format_settings(app: str, settings: dict, verdict: list[str] | None = None, version: str = "") -> str:
    rows = list(verdict or []) + [r[2] for r in settings_rows(settings)]
    return settings_heading(app, version) + "\n\n" + "\n".join(rows) if rows else ""


@dataclass
class Row:
    app: str
    source: str               # as written
    url: str                  # normalized (R2.3)
    tags: list[str]
    trust: int | None
    rating: int | None
    line: int = 0


@dataclass
class TrustFile:
    rows: list[Row] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)
    # app → the app review's options, plus "_app" (its own Trust/Rating/Tags) and "_versions" (its
    # version reviews: {"v", "text", "details", "opts", "verdict"}) when there are any (R10.3)
    settings: dict[str, dict] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    has_table: bool = False

    def by_url(self) -> dict[str, Row]:
        return {r.url: r for r in self.rows}


def parse_value(cell: str) -> int | None:
    """0–5, or ⭐/★ repeated (☆ counts as empty); '' is no opinion. Raises ValueError otherwise."""
    s = cell.strip()
    if not s:
        return None
    if re.fullmatch(r"[0-5]", s):
        return int(s)
    if re.fullmatch(r"(?:⭐|★|☆|\ufe0f|\s)+", s):
        n = s.count("⭐") + s.count("★")
        if n > 5 or n + s.count("☆") > 5:
            raise ValueError(s)
        return n
    if s in ("-", "–", "—"):
        return 0
    raise ValueError(s)


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    out, cur, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"; i += 2; continue
        if s[i] == "|":
            out.append(cur.strip()); cur = ""
        else:
            cur += s[i]
        i += 1
    out.append(cur.strip())
    return out


_SEP_CELL = r"[ \t\v\f]*:?-+:?[ \t\v\f]*"
_SEP_ROW = re.compile(rf"[ \t\v\f]*\|?({_SEP_CELL}(?:\|{_SEP_CELL})*)\|?[ \t\v\f]*")


def _sep_cells(line: str) -> int:
    """How many cells a table's delimiter row has, as GitHub reads one (R10.1), or 0 for a line that is none:
    dashes, colons and bars, with spaces and tabs among them (and a vertical tab or a form feed, which cmark-gfm
    takes too). Python's `\\s` was allowed there, which is also a no-break space, U+0085, U+2028 and the like: a
    row padded with one made a table here that GitHub shows as text (pass 3 of #1096's review, P3-30). A cell is
    one dash or more (cmark-gfm's `table_marker`, `[:]?[-]+[:]?`): three were asked for, so a file whose
    delimiter row is `|-|-|-|-|-|`, a table on GitHub, had no table here and a Trust of it no verdict (pass 4,
    P4-3)."""
    m = _SEP_ROW.fullmatch(line)
    return m.group(1).count("|") + 1 if m else 0


def _is_sep(line: str) -> bool:
    return _sep_cells(line) > 0


_HTML_NAMES = ("address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|"
               "fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|link|"
               "main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|"
               "title|tr|track|ul")
_ATTRIBUTE = r"""[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t]*=[ \t]*(?:[^ \t"'=<>`]+|'[^']*'|"[^"]*"))?"""
_OTHER_BLOCK = re.compile(
    r" {0,3}(?:"
    r">"                                                    # a block quote
    r"|(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|$)"                 # a list item
    r"|([-*_])(?:[ \t]*\1){2,}[ \t]*$"                     # a thematic break
    r"|<(?:script|pre|style|textarea)(?:[ \t>]|$)|<!--|<\?|<![A-Za-z]|<!\[CDATA\["           # HTML, CommonMark's kinds 1 to 5
    rf"|</?(?:{_HTML_NAMES})(?:[ \t]|/?>|$)"                                                   # ...6
    rf"|(?:<[A-Za-z][A-Za-z0-9-]*(?:{_ATTRIBUTE})*[ \t]*/?>|</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$"      # ...and 7
    r")", re.I)


def _ends_table(line: str) -> bool:
    """Whether a line after a table's delimiter row ends the table, by GitHub-flavored Markdown's rule: a blank
    line, or one that starts another block (a block quote, a heading, a fence, a list item, a thematic break,
    HTML, or code indented four columns). Every other line is a row of the table, one with no `|` too, which is
    a row of one cell (the spec's example 202)."""
    if not line.strip(" \t") or line.startswith("\t") or line[:4] in ("    ", "   \t", "  \t", " \t"):
        return True
    return bool(_heading(line) or _fence_open(line) or _OTHER_BLOCK.match(line))


# Where a line of the file ends: the one rule, for every reader and writer of it (:func:`_lines`, :func:`_kept`).
_LINE_END = r"\r\n|\n|\r"
_MARK = "\ufeff"           # a byte-order mark, which a file may start with


def _lines(text: str) -> list[str]:
    """A file's lines, as plain strings: the one reader of the file's lines, for what reads it (:func:`parse`, of
    the user's own file and of a Trust's alike) and, with each line's ending beside it, for what writes it
    (:func:`_kept`: :func:`set_review`, :func:`move_review`, and the review a save is given, :func:`_written`),
    so all agree on which line is which.

    A line ends where CommonMark, and so GitHub-flavored Markdown (R10.1), ends one: at a line feed, at a
    carriage return, or at the two together, and nowhere else. `str.splitlines` also ends one at a form feed,
    a vertical tab, U+0085, U+2028, U+2029 and U+001C to U+001E, so a save turned such a character inside
    another review's paragraph into a line break (pass 2 of #1096's review, P2-21). That fix then took a line
    feed alone, and a file whose lines end in a lone carriage return (as GitHub shows it, a table) was one line
    with no table: a Trust of that file lost every verdict, and the user's own had two readers that disagreed
    (pass 3, P3-1).

    Nothing is made per line but the string itself: a Trust's file is parsed at Add trust's Check and at each
    Sync, and a line that was an object with its ending (:class:`_Line`) cost about twenty times the memory, 650
    MB for a file of four million blank lines where it had been 33 (pass 3, P3-10). Only a writer, which works
    on the user's own file, keeps the endings.

    A byte-order mark is not this function's: it splits what it is given and nothing else. The mark is the
    file's, passed over at the file's own start alone, as GitHub does (:func:`_unmarked`, for a reader;
    :func:`_kept`, for a writer). It was taken off here, and so off every text split here: an app's section
    (:func:`parse_section`) and the text a save writes (:func:`_written`). A mark before `## <App>::Settings`
    in the middle of a file, which GitHub shows as a paragraph, made those lines the app review's Settings, and
    a Trust's verdict of a version changed with them (pass 4, P4-1)."""
    lines = re.split(_LINE_END, text or "")
    if not lines[-1]:               # what follows the last line ending, where nothing does
        lines.pop()
    return lines


def _unmarked(text: str) -> str:
    """A file's text without the byte-order mark it starts with, which is no part of its first line, as GitHub
    passes it over: a file saved with one (Windows' Notepad wrote one in UTF-8 before 2019) whose table comes
    first had a first cell of U+FEFF and so no table, a Trust of it gave none of its verdicts, and a save of the
    user's own put a second table before the first (pass 3 of #1096's review, P3-31). Only at the file's start:
    a mark anywhere else is a character of its line (pass 4, P4-1). A writer keeps it as the file's first bytes
    (:func:`_kept`)."""
    return (text or "").removeprefix(_MARK)


def title(text: str) -> str:
    """The file's title, its first first-level heading, or "": read by the file's own rules for a line, the mark it
    may start with, a heading and a fence, as every other reader of it. Add trust's default name was taken with
    a rule of its own (`^#\\s+(.+)$` over the whole text, whose `^` and `$` know the line feed alone): a file of
    lone carriage returns, which :func:`parse` reads, was named by its whole text, and one that starts with a
    byte-order mark by its first app's section (pass 4 of #1096's review, P4-30)."""
    lines = _lines(_unmarked(text))
    code = _fenced(lines)
    return next((named for n, line in enumerate(lines) if not code[n] and (named := _app_heading(line))), "")


def text_lines(text: str) -> list[str]:
    """The lines of a text read from the file (a review's text), by the file's one rule (:func:`_lines`)."""
    return _lines(text)


class _Line(str):
    """A line of the user's own file as a writer read it (:func:`_kept`): its text, and in `end` the line ending
    it had there ("\\n", "\\r\\n", "\\r", or "" for a last line with none). A line a change writes is a plain
    `str`, which has none of its own."""
    end = ""


def _kept(text: str) -> tuple[str, list[str]]:
    """(the byte-order mark a file starts with, or "", and its lines for a writer of it, each with the ending it
    had: :class:`_Line`), split by the readers' one rule (:func:`_lines`): what :func:`_text` makes the file of
    again, the mark first whatever lines a change put before the first."""
    text = text or ""
    mark = _MARK if text.startswith(_MARK) else ""
    parts = re.split(f"({_LINE_END})", text[len(mark):])
    out = []
    for i in range(0, len(parts), 2):
        line = _Line(parts[i])
        line.end = parts[i + 1] if i + 1 < len(parts) else ""
        out.append(line)
    if out and not out[-1] and not out[-1].end:
        out.pop()
    return mark, out


def _written(text: str) -> list[str]:
    """The lines of a text a save writes (the review's own words, its Settings), by the file's one rule for
    where a line ends (:func:`_lines`), each to take the file's own ending (:func:`_text`). They were split
    with `str.splitlines`, so a U+2028 or a form feed the reader had kept inside a paragraph or a Download
    filter became a line break at every save (pass 3 of #1096's review, P3-32)."""
    return _lines(text)


def _text(lines: list[str], mark: str = "") -> str:
    """The file of these lines (R8.5), after the byte-order mark it started with (:func:`_kept`): each line read
    from it with the ending it had, and each line written with
    the file's own, its first line's (a line feed for a file that had none). The file always ends in a line
    ending: a last line that had none gets the file's. A save and a move wrote every line with a line feed and
    the file with one final newline, so a file with Windows' line endings came back changed in every line, and
    one with blank lines at its end without them (pass 2 of #1096's review, question 6: A, and the owner's
    change to it of Dec 31: a final newline is added where it is missing)."""
    own = next((l.end for l in lines if getattr(l, "end", "")), "\n")
    return mark + "".join(str(l) + (getattr(l, "end", "") or own) for l in lines)


def _find_table(lines: list[str]) -> tuple[int, int] | None:
    """(header line, first line after the table) of the trust table, or None: the one finder of it, for the
    reader (:func:`parse`) and the writers (:func:`set_review`, and :func:`move_review` through the reader).

    The table is found as GitHub finds one (R10.1): its header is followed by a delimiter row
    (:func:`_sep_cells`) of as many cells as the header has, and it goes on to the first line that ends it
    (:func:`_ends_table`). No cells were counted, so a five-cell header over `|---|---|`, two paragraphs on
    GitHub, was a table here; and the table ended at the first line with no `|`, a row on GitHub, so a note
    between two rows dropped every row after it, an Avoid among them, with nothing said: such a line is now a
    row of the wrong number of columns, which a parse warning names (R10.2), and the rows after it are read
    (pass 4 of #1096's review, P4-3)."""
    code = _fenced(lines)
    for i, line in enumerate(lines):
        if code[i] or "|" not in line or i + 1 >= len(lines):
            continue
        if [c.lower() for c in _cells(line)] == COLUMNS and _sep_cells(lines[i + 1]) == len(COLUMNS):
            j = i + 2
            while j < len(lines) and not _ends_table(lines[j]):
                j += 1
            return i, j
    return None


def parse(text: str) -> TrustFile:
    tf = TrustFile()
    lines = _lines(_unmarked(text))
    span = _find_table(lines)
    if not span:
        tf.warnings.append("No trust table found (expected the columns App | Source | Tags | Trust | Rating).")
        return tf
    tf.has_table = True
    seen: set[str] = set()
    for n in range(span[0] + 2, span[1]):
        c = _cells(lines[n])
        if not any(c):
            continue
        if len(c) != 5:
            tf.warnings.append(f"Line {n + 1}: expected 5 columns, found {len(c)}.")
            continue
        app, source, tags_s, trust_s, rating_s = c
        if not app:
            tf.warnings.append(f"Line {n + 1}: the App column is empty.")
            continue
        if app.lower() in seen:
            tf.warnings.append(f"Line {n + 1}: “{_named(app)}” is listed twice; the second row is skipped.")
            continue
        url = try_normalize(_unlink(source))
        if not url:
            tf.warnings.append(f"Line {n + 1}: “{_named(source)}” isn't a repository URL.")
            continue
        tags, bad = [], []
        for t in (x.strip().lower() for x in tags_s.split(",")):
            if not t:
                continue
            (tags if TAG_RE.match(t) else bad).append(t)
        if bad:
            tf.warnings.append(f"Line {n + 1}: invalid tag{'s' if len(bad) > 1 else ''} {_named(', '.join(bad))}.")
            continue
        try:
            trust = parse_value(trust_s)
            rating = parse_value(rating_s)
        except ValueError as e:
            tf.warnings.append(f"Line {n + 1}: “{_named(str(e))}” isn't a value from 0 to 5.")
            continue
        seen.add(app.lower())
        tf.rows.append(Row(app, source, url, list(dict.fromkeys(tags)), trust, rating, n + 1))
    # sections: "# <App>" exactly matching an App cell (R10.3)
    rows = {r.app: r for r in tf.rows}
    room = _FilterRoom()         # one for the file: what its Download filters may hold in all (R10.3.1)
    cur, buf = None, []
    def flush():
        if cur is not None:
            if cur in rows:
                p, warns = parse_section(cur, "\n".join(buf).strip("\n"), room)
                tf.warnings.extend(warns)
                tf.sections[cur] = p["text"]
                opts = dict(p["opts"])
                if p["verdict"]:
                    opts["_app"] = p["verdict"]
                if p["versions"]:
                    opts["_versions"] = p["versions"]
                if opts:
                    tf.settings[cur] = opts
                # the table row is the newest review's Trust, Rating and Tags (R10.3.3)
                newest = ordered_versions(p["versions"])[-1]["verdict"] if p["versions"] else p["verdict"]
                row = rows[cur]
                differ = [k for k in VERDICT if k in newest and newest[k] != getattr(row, k)]
                if differ:
                    tf.warnings.append(f"“{_named(cur)}”: the newest review's {', '.join(differ)} differ{'s' if len(differ) == 1 else ''}"
                                       " from the table row; the table row is used.")
            else:
                tf.warnings.append(f"Section “# {_named(cur)}” has no row in the table; it's ignored.")
    code = _fenced(lines)
    for n, line in enumerate(lines):
        if n < span[1]:          # a title above the table isn't a review section
            continue
        named = None if code[n] else _app_heading(line)
        if named:
            flush()
            cur, buf = named, []
        elif cur is not None:
            buf.append(line)
    flush()
    tf.warnings = kept_warnings(tf.warnings)
    return tf


def _unlink(s: str) -> str:
    m = re.fullmatch(r"\[[^\]]*\]\(([^)]+)\)|<([^>]+)>", s.strip())
    return (m.group(1) or m.group(2)) if m else s


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def format_row(app: str, source: str, tags: list[str], trust: int | None, rating: int | None) -> str:
    v = lambda x: "" if x is None else str(x)
    return f"| {_cell(app)} | {_cell(source)} | {', '.join(tags)} | {v(trust)} | {v(rating)} |"


def _source_at(cell: str, old: str, new: str) -> str:
    """A row's Source cell, naming `new` where it named `old`, in the form it was written in: a link keeps its
    text unless the text was the old address itself, an address in angle brackets keeps them, and any other is
    the address alone. The text was replaced whenever it read as any address at all, and much reads as one
    (`urls.try_normalize`: a dot before the first `/`, or a start of `/`, `~`, `./`): "fork of
    github.com/upstream/demo", which names another project, became this one's new address (pass 2 of #1096's
    review, P2-17)."""
    s = cell.strip()
    m = re.fullmatch(r"\[([^\]]*)\]\(([^)]+)\)", s)
    if m:
        return f"[{new if try_normalize(m.group(1)) == old else m.group(1)}]({new})"
    return f"<{new}>" if re.fullmatch(r"<[^>]+>", s) else new


class ReviewAtBoth(Exception):
    """The file has a review at the address a review was to move to (:func:`move_review`): neither is changed.
    `at_old` and `at_new` are the two rows' addresses as the file writes them (a link's, its address), which is
    what a search of the file finds: the message named the normalized addresses, and a row written another way
    (`git@github.com:acme/old.git`) wasn't found by the one it named (pass 4 of #1096's review, question 4: B)."""
    def __init__(self, new: str, at_old: str = "", at_new: str = ""):
        super().__init__(new)
        self.at_old, self.at_new = at_old, at_new


def move_review(text: str, old: str, new: str) -> str | None:
    """The file with the review of the app at `old` moved to `new` (R2.10.1's Update URL): its row's Source names
    the new address, and nothing else of the file changes, in that line or any other: its sections, which
    go by the app's name, are its own still. None where there is nothing to move: no row
    names `old`. A ReviewAtBoth where one names `old` and another `new` already: that one is the user's own
    review of the app at the new address, which is not written over, so both stay, and the caller says so (it
    was None, and nothing told the user their review hadn't followed: the walk thru of Dec 31, item 19).
    Both are normalized addresses (R2.3), as a row's Source is read.

    A review is a row :func:`parse` keeps (R10.2): one it skips (an App listed twice, a bad tag, a Trust or
    Rating outside 0 to 5, an empty App cell) is no review, at either address. Every five-cell row counted: a
    skipped row that named the new address kept the user's review at the old one with nothing said, and a
    skipped row at the old address was moved, and audited as a review that moved (pass 2 of #1096's review,
    P2-18)."""
    mark, lines = _kept(text)
    rows = parse(text or "").rows
    mine = [r.line - 1 for r in rows if r.url == old]
    if not mine:
        return None
    there = next((r for r in rows if r.url == new), None)
    if there:
        raise ReviewAtBoth(new, _unlink(next(r for r in rows if r.url == old).source), _unlink(there.source))
    for n in mine:
        # the Source cell alone, where it stands in the line: between the line's second and third `|` that is
        # no part of a cell (`\\|`), or its first and second where the row starts with none
        bars = [i for i, ch in enumerate(lines[n]) if ch == "|" and (i == 0 or lines[n][i - 1] != "\\")]
        a, b = bars[1:3] if lines[n].lstrip().startswith("|") else bars[0:2]
        cell = lines[n][a + 1:b]
        moved = _Line(lines[n][:a + 1] + cell.replace(cell.strip(), _cell(_source_at(_cells(lines[n])[1], old, new)), 1) + lines[n][b:])
        moved.end = lines[n].end        # the line is the one it was, but for its Source
        lines[n] = moved
    return _text(lines, mark)


def _section_span(lines: list[str], app: str, after: int) -> tuple[int | None, int]:
    """(the `# <App>` heading line, the line after its section), or (None, len): of the sections the reader
    reads (:func:`parse`), which come after the table, whose end is `after`. A title above the table is no
    section to the reader, and was one to this: a file titled `# <App>` lost its title, its introduction and
    its whole table, every other app's row with it, at a save of that app's review, which was written in their
    place (pass 4 of #1096's review, P4-4)."""
    code = _fenced(lines)
    named = [n for n, line in enumerate(lines) if n >= after and not code[n] and _app_heading(line)]
    start = next((n for n in named if _app_heading(lines[n]) == app), None)
    if start is None:
        return None, len(lines)
    return start, next((n for n in named if n > start), len(lines))


def _joined(before: list[str], after: list[str]) -> list[str]:
    """Two runs of a section's lines, with one blank line between them where neither has one there."""
    return before + ([""] if before and after and before[-1].strip() and after[0].strip() else []) + after


def _tidy(lines: list[str]) -> list[str]:
    """No blank lines at either end, and no runs of them (outside code blocks): of the lines a save writes."""
    out, code = [], _fenced(lines)
    for n, l in enumerate(lines):
        if not code[n] and not l.strip() and (not out or not out[-1].strip()):
            continue
        out.append(l)
    while out and not out[-1].strip():
        out.pop()
    return out


class ReviewText(ValueError):
    """A review's text that can't be written as it is typed (:func:`set_review`): its line `line`, counted from 1
    as the dialog's editor shows them, is one the file would read as part of its own structure, a first-level
    heading (`own` false), which starts a section of its own, or one of the app's own headings (`own` true:
    `## <App>::Settings`, `## <App>[<version>]` and the two under it), which starts another part of its review."""
    def __init__(self, line: int, own: bool):
        super().__init__(f"line {line} is {'one of the app' + chr(39) + 's own headings' if own else 'a first-level heading'}")
        self.line, self.own = line, own


def _check_review_text(app: str, section: str) -> None:
    """Refuse a review's text that holds a heading of the file's structure (a ReviewText): a line in a fenced code
    block is text, as everywhere (:func:`_fenced`).

    The writer put the text in the file as typed, and a line `# Notes` in it is a first-level heading: the
    review's Settings, written after the text, then fell under a section "Notes" that has no row and is ignored,
    so the user's own Avoid for a version read as the Trust's value after the next save (pass 5 of #1096's
    review, P5-30; its question 9: A, refuse and keep the text as typed)."""
    lines = _written(section or "")
    code = _fenced(lines)
    for n, line in enumerate(lines):
        if not code[n] and _app_heading(line) is not None:
            raise ReviewText(n + 1, False)
    blocks = _section_blocks(app, lines)
    if len(blocks) > 1:
        raise ReviewText(blocks[1][2] + 1, True)


def set_review(text: str, app: str, source: str, tags: list[str], trust: int | None, rating: int | None,
               section: str, settings: dict | None = None, version: str = "", details: list[list[str]] | None = None,
               dates: dict | None = None) -> str:
    """Write one review, leaving the rest of the file as it was (R8.5): the app review
    (`# <App>` text and `## <App>::Settings`), or with `version` that version review (its text,
    Details and Settings), added after the app's other version reviews in version order. The
    Settings always hold the review's Trust, Rating and Tags (R8.4.7); `settings` are its options.
    The table row is updated when the review is the app's newest; adding the first version review
    first writes the table row's values into `## <App>::Settings` when it has none of its own.
    details: [[line, value]]; None keeps the review's Details.

    "As it was" is byte for byte (:func:`_kept`, :func:`_text`): every line the review isn't keeps its text and
    its line ending, blank lines at the file's end and another app's heading as it is written among them.
    That holds inside the app's own section too: only the lines of the review being saved are written (and
    tidied: no runs of blank lines, none at either end). The section's other reviews, and the blank lines it
    ends with, before the next app's heading or at the file's end, stay as they were read. The whole section
    was rebuilt and tidied, so a save of the file's last review took the blank lines at the file's end, runs of
    blank lines in the app's other version reviews became one, and a review with no text and no verdict got a
    blank line after its heading (pass 3 of #1096's review, P3-12).

    A ReviewText, and nothing made, for a text with a line the file would read as a heading of its own structure
    (:func:`_check_review_text`)."""
    _check_review_text(app, section)
    mark, lines = _kept(text)
    url = try_normalize(source)
    tags = [t.lower() for t in tags]
    span = _find_table(lines)
    if not span:
        intro = ["# AppKata reviews", ""] if not any(l.strip() for l in lines) else []
        lines = intro + _written(HEADER) + [""] + lines
        span = _find_table(lines)
    hit = None
    for n in range(span[0] + 2, span[1]):
        c = _cells(lines[n])
        if len(c) == 5 and (c[0].lower() == app.lower() or (url and try_normalize(_unlink(c[1])) == url)):
            hit = n
            break
    old_row = None
    if hit is not None:
        c = _cells(lines[hit])
        try:
            old_row = {"trust": parse_value(c[3]), "rating": parse_value(c[4]),
                       "tags": [t.strip().lower() for t in c[2].split(",") if t.strip()]}
        except ValueError:
            old_row = None
    start, end = _section_span(lines, app, span[1])
    sec = lines[start + 1:end] if start is not None else []
    tail: list[str] = []            # the blank lines the section ends with: kept, whatever is written before them
    while sec and not sec[-1].strip():
        tail.insert(0, sec.pop())
    blocks = _section_blocks(app, sec)
    have = [v for k, v, _, _ in blocks if k == "version" and v]
    verdict = verdict_lines(trust, rating, tags)
    body = _tidy(_written((section or "").strip("\r\n")))
    if not version:
        mine = [b for b in blocks if b[0] in ("app", "appsettings") or (b[0] == "text" and b[1] == "")]
        keep = [l for i, l in enumerate(sec) if not any(s0 <= i < e0 for _, _, s0, e0 in mine)]
        st = format_settings(app, settings or {}, verdict)
        sec = _joined(_joined(body, _tidy(_written(st)) if st else []), keep)
        newest = not have
    else:
        mine = [b for b in blocks if b[1] == version and b[0] in ("version", "text", "details", "vsettings")]
        old_details = next(([l for l in sec[s0 + 1:e0]] for k, _, s0, e0 in mine if k == "details"), None)
        at = next((s0 for k, _, s0, _ in mine if k == "version"), None)
        if at is None:          # a new review: before the first one of a later version, else at the end
            later = [s0 for k, v, s0, _ in blocks if k == "version" and v and (_cmp(v, version, dates) or 0) > 0]
            at = min(later) if later else len(sec)
        removed = sum(e0 - s0 for _, _, s0, e0 in mine if s0 < at)
        rest = [l for i, l in enumerate(sec) if not any(s0 <= i < e0 for _, _, s0, e0 in mine)]
        at -= removed
        group = [f"## {app}[{version}]", ""] + (body + [""] if body else [])
        if details is not None:
            if details:
                group += [f"### {app}[{version}]::Details", ""] + [f"- {k}: {v}" for k, v in details] + [""]
        elif old_details:
            group += [f"### {app}[{version}]::Details"] + old_details + [""]
        st = format_settings(app, settings or {}, verdict, version)
        if st:
            group += _written(st) + [""]
        sec = _joined(_joined(rest[:at], _tidy(group)), rest[at:])
        if not have and old_row:          # the first version review: the app review keeps its values (R8.5)
            sb = _section_blocks(app, sec)
            aset = next((b for b in sb if b[0] == "appsettings"), None)
            own = _parse_block(sec[aset[2] + 1:aset[3]])[1] if aset else {}
            add = [l for l in verdict_lines(old_row["trust"], old_row["rating"], old_row["tags"])
                   if l.split(":")[0][2:].lower() not in own]
            if add:
                if aset:            # after the heading and a blank line, before the lines the block has
                    first = aset[2] + 1
                    while first < aset[3] and not sec[first].strip():
                        first += 1
                    more = first < aset[3]
                    sec[aset[2] + 1:first] = [""] + add + ([] if more or aset[3] == len(sec) else [""])
                else:
                    first = next((b[2] for b in sb if b[0] == "version"), len(sec))
                    sec[first:first] = ([""] if first and sec[first - 1].strip() else []) + [settings_heading(app), ""] + add + [""]
        newest = all((_cmp(v, version, dates) or 0) <= 0 for v in have if v != version)
    gap = [""] if sec and sec[0].strip() else []        # a blank line after the app's heading, where the section has none
    if start is None:
        if lines and lines[-1].strip():         # a blank line before the new section, where the file ends in none
            lines.append("")
        lines += [f"# {app}"] + gap + sec
    else:
        if not tail and end < len(lines):       # a blank line before the next app's heading, where there was none
            tail = [""]
        lines[start:end] = [lines[start]] + gap + sec + tail
    row = format_row(app, source, tags, trust, rating) if newest or old_row is None else None
    if row:
        if hit is None:
            span = _find_table(lines)
            lines.insert(span[1], row)
        else:
            lines[hit] = row
    return _text(lines, mark)
