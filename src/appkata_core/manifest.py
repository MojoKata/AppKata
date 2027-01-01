"""A project's own manifest, `.appkata.toml` in its repository's root (R2.7).

What a project says of itself, ahead of what AppKata would work out (its heuristics) and behind
what the user set for the Source (R2.6):

    name = "Widget"
    icon = "data/widget.svg"            # a file of the repository, by its path from the root
    hero = "docs/window.png"
    ids = ["org.acme.Widget", "widget"] # what an install of it is known by on a computer (R4.5)

    [assets]                            # the release file to download (R4.2), a Download filter (R2.6.4)
    linux-x86_64 = 'widget-.*-x86_64\\.AppImage$'
    windows = 'widget-.*-setup\\.exe$'

    [install]                           # what its Windows .exe is (R4.2.1), and how an installer runs silently:
    type = "installer"                  # or "portable"; said of the one file the `windows` pattern matches
    silent = ["/S"]

The file is the project's own text, as its metainfo is. A file that isn't TOML is no manifest, and
a value of another type or form than these is left out alone: the rest of the file still counts.
An image is a path, never an address, so a manifest sends no request anywhere but the Source's own
repository. Nothing of it reaches a shell: the silent arguments are a list, each one argument of
the installer's own command line (windows.installer_command).
"""

from __future__ import annotations

import re
import tomllib

FILE = ".appkata.toml"
MAX_BYTES = 64 << 10        # of the file: a manifest is a few lines
NAME_LENGTH = 100
PATH_LENGTH = 300
ID_LENGTH = 200
IDS = 8
PATTERN_LENGTH = 256        # a Download filter's (assets.FILTER_LENGTH)
ARGUMENT_LENGTH = 200
ARGUMENTS = 16
OS_NAMES = ("linux", "windows", "macos")
ARCH_NAMES = ("x86_64", "arm64")        # as platform.arch() names them
TYPES = ("portable", "installer")

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _text(value, most: int) -> str:
    """A value that is one line of text, of `most` characters at most; "" for any other."""
    if not isinstance(value, str) or _CONTROL.search(value):
        return ""
    value = value.strip()
    return value if len(value) <= most else ""


def _path(value) -> str:
    """A file of the repository by its path from the root, as the forge's tree names it: "" for an
    address, a path that leaves the repository (`..`), or one written with `\\`."""
    path = _text(value, PATH_LENGTH)
    while path.startswith("./"):
        path = path[2:]
    parts = path.split("/")
    if not path or "\\" in path or ":" in parts[0] or any(p in ("", ".", "..") for p in parts):
        return ""
    return path


def _platform(key: str) -> bool:
    """Whether a key of `[assets]` names a platform: an OS, or an OS and an architecture."""
    os_name, dash, cpu = key.partition("-")
    return os_name in OS_NAMES and (cpu in ARCH_NAMES if dash else True)


def read(data: bytes) -> dict:
    """What a manifest's file declares (:func:`parse`), from its bytes as the forge gave them. TOML
    is UTF-8: a file in another encoding isn't TOML, so it is no manifest, and one byte-order mark
    at its start, which some Windows editors write, is not part of its text. The length is the
    file's own. The bytes were decoded with "replace", so a Latin-1 file was kept with U+FFFD in
    its name, and a file with the mark was no manifest with nothing said (PR #1096's review, P1-4)."""
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        return {}
    try:
        return parse(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return {}


def parse(text: str) -> dict:
    """What a manifest declares, as AppKata keeps it: `name`, `icon`, `hero`, `ids`, `assets`
    ({"linux-x86_64": pattern, "linux": pattern}) and `install` ({"type", "silent"}), each only
    where the file gives it in a form that is read. {} for a file that isn't TOML, or is too long."""
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > MAX_BYTES:
        return {}
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}
    out: dict = {}
    name = _text(data.get("name"), NAME_LENGTH)
    if name:
        out["name"] = name
    for key in ("icon", "hero"):
        path = _path(data.get(key))
        if path:
            out[key] = path
    ids = data.get("ids")
    if isinstance(ids, list):
        kept = [i for i in (_text(v, ID_LENGTH) for v in ids[:IDS]) if i]
        if kept:
            out["ids"] = kept
    assets = data.get("assets")
    if isinstance(assets, dict):
        kept = {k: p for k, p in ((k, _text(v, PATTERN_LENGTH)) for k, v in assets.items()) if _platform(k) and p}
        if kept:
            out["assets"] = kept
    install = data.get("install")
    if isinstance(install, dict):
        kept = {}
        if install.get("type") in TYPES:
            kept["type"] = install["type"]
        silent = install.get("silent")
        if isinstance(silent, list) and 0 < len(silent) <= ARGUMENTS:
            args = [_text(v, ARGUMENT_LENGTH) for v in silent]
            # All of them or none: an installer run with some of its arguments isn't the silent run. And one folder
            # to install to at most: `/D=` is written last, as it stands (windows.installer_command), and NSIS
            # reads it to the end of its line, so a second one would be read as part of the first one's folder
            # (pass 2 of #1096's review, question 3: A).
            if all(args) and sum(a.startswith("/D=") for a in args) <= 1:
                kept["silent"] = args
        if kept:
            out["install"] = kept
    return out


def asset_pattern(manifest: dict, os_name: str, cpu: str) -> str:
    """The manifest's pattern for a release's file on this platform (R4.2 item 2): the one for the
    OS and architecture, else the one for the OS; "" with neither."""
    assets = manifest.get("assets") or {}
    return assets.get(f"{os_name}-{cpu}") or assets.get(os_name) or ""


def describes(manifest: dict, name: str, release: list[str] | tuple, cpu: str) -> bool:
    """Whether the manifest's `[install]` table is said of this file of a release (R2.7.1). The
    table describes one program, the project's Windows `.exe`: the one `.exe` of the release its own
    `[assets]` pattern for Windows matches, or, where it gives no such pattern, the release's only
    `.exe`. It is said of no other file: a release may hold a portable `.exe` beside an installer
    (R4.9.1, R15.3), and one `type` said of both ran the portable program as an installer, or placed
    the installer as a portable program (PR #1096's review, P1-1). `release` is the names of the
    release's files; a pattern that can't be read matches no file.

    One file with a pattern too: a pattern is found anywhere in a name, whatever its case, so a broad
    one (`\\.exe$`, to take an `.exe` over the release's `.msi`) matches the portable `.exe` and the
    installer alike, and the table was said of each file the pattern matched, which was P1-1 again
    for such a pattern. A pattern that matches two or more of a release's `.exe` files describes
    none of them there (pass 2 of #1096's review, P2-5)."""
    if not name.lower().endswith(".exe"):
        return False
    exes = [n for n in release if n.lower().endswith(".exe")]
    pattern = asset_pattern(manifest, "windows", cpu)
    if pattern:
        from .assets import FilterError, name_filter
        try:
            matches = name_filter(pattern)
            return [n for n in exes if matches(n)] == [name]
        except FilterError:
            return False
    return exes == [name]


def exe_kind(manifest: dict, probed: str, name: str, release: list[str] | tuple, cpu: str) -> str:
    """What a Windows `.exe` is, with what the manifest says of it ahead of what AppKata found
    (`probed`: assets.exe_type's answer, R4.2.1). The manifest's type is said of one file
    (:func:`describes`), and of that file a "portable" is that. Its "installer" keeps the installer
    AppKata recognized (Inno Setup, NSIS and the others), whose kind gives the scopes it can be
    asked for, and is "installer" where AppKata found none or took the file for a portable program.
    With no type in the manifest, and for every other `.exe`, what was found."""
    said = (manifest.get("install") or {}).get("type") or ""
    if not said or not describes(manifest, name, release, cpu):
        return probed
    if said == "portable":
        return "portable"
    return probed if probed not in ("", "portable", "unknown") else "installer"


def says_portable(manifest: dict, name: str, release: list[str] | tuple, cpu: str) -> bool:
    """Whether the manifest says this file is a portable program: then nothing of the file needs
    reading to know what it is (:func:`exe_kind` gives "portable" whatever was found). Its
    "installer" doesn't say which installer, so the file is still looked at."""
    return (manifest.get("install") or {}).get("type") == "portable" and describes(manifest, name, release, cpu)


def silent(manifest: dict, name: str, release: list[str] | tuple, cpu: str) -> list[str]:
    """The arguments the manifest gives for a silent run of the project's installer `.exe`, for the
    file they are said of (:func:`describes`); [] with none, and for any other file."""
    if not describes(manifest, name, release, cpu):
        return []
    return list((manifest.get("install") or {}).get("silent") or [])
