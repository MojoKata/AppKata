"""Choosing the release asset for this OS and architecture (R4.2)."""

from __future__ import annotations

import contextlib
import functools
import re
import shutil
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from .forges import Asset

ARCH_WORDS = {
    "x86_64": r"x86[_-]?64|amd64|x64|win64|64bit",
    "arm64": r"aarch64|arm64|(?<![a-z])arm[_-]64|armv8",          # arm-64, as x86-64 is written beside it
}
# Another CPU's name (R4.2) as a word of a file's name: no letter or digit before it and none after,
# so `_` ends a word as `-` and `.` do. `\b` sees no edge between `_` and a letter, and `_` is how
# Debian names every package (name_version_arch.deb) and how many projects name their files:
# foo_1.0_i386.deb, foo_1.0_armhf.deb and tool_1.0_linux_armv7.tar.gz were offered to an x86_64
# computer, and foo_1.0_win32.zip to Windows (CR1 #302). `mips` takes its longer names (mipsel,
# mips64el, mips64le), and ppc64le its Debian spelling, ppc64el.
# Go's tools write their own names into a file's name (GOARCH, and GOARM after `arm`): 386, arm,
# armv5 to armv7 and ppc64. None was here, so tool_1.0_linux_386.tar.gz, tool_1.0_linux_arm.tar.gz
# and tool_linux_armv6.tar.gz were each the download for an x86_64 computer when the release had no
# amd64 file (CR1 #791). Two of them are words of other things too. `386` is a part of a version
# where a digit and a dot are beside it (Tool-1.386.0.AppImage, tool-120.0.6099.386.exe). And
# `arm` alone is no CPU as the first word of the name, which is the app's (arm-none-eabi-gdb).
# Nor is it one in `arm-64`, which is arm64 (ARCH_WORDS) in the names that write x86-64.
OTHER_ARCH = (r"(?<![a-z0-9])(i[3-6]86|(?<!\d\.)386(?!\.\d)|x86(?![_-]?64)|win32|(?<!^)arm|armhf|armv[5-7]l?|armel"
              r"|ppc64(?:le|el)?|s390x|riscv64|loong64|mips(?:64)?(?:r6)?(?:el|le)?)(?![a-z0-9])")
# A release's side files (R4.2), which are never the download, by what they are: a checksum, a
# signature or a list, by its extension; debug symbols or the source code, by a word of the name
# after its first, in a file of any installable kind; the checksums in an archive, by such a word
# of the archive's name; and an archive named for nothing but one of these words (source.zip,
# symbols-1.2.tar.gz, checksums.zip). The words were searched for anywhere in the name, so an app
# whose own name holds one had no download: sourcegit, Debugtron, PixelDebug, symbols-viewer,
# Checksum-Tool (CR1 #303). That fix took the checksum words out whole, since a checksum file has
# no installable extension; an archive of checksums has one, and a .zip comes first on Windows,
# so checksums.zip was the download before the installer beside it, and its install found no
# program in it (PR #781's review, B1-3). An archive named for nothing else had its own, shorter
# list of words, so debuginfo.zip, debugsource-1.0.zip and dbgsym.zip were downloads too: it has
# every word now. The checksum words came back in the one list every kind of file is read by,
# though: debug symbols come as an AppImage or a package and checksums don't, so
# File-Checksum-Tool-1.0-x86_64.AppImage, an app, had no download (B2-4). They are read in an
# archive only.
#
# Whether the name is an archive's is asked once, from the name's start, and then the word is
# looked for. It was asked after each checksum word the name has, by a lookahead that ran to the
# name's end, on Python's `re`: a name of many such words that is no archive cost the square of
# its length, 2.5 s for one of 64,000 characters, each time the catalog was built, in the
# window's own thread. A forge gives a file any name: on GitLab a file linked from a release's
# notes is named by the notes' own text (PR #781's review, P3-1). `.` is any character here, a
# line break too, so a name is read the same whatever it holds. A name of more than 255 bytes is
# no file of a release since (forges.NAME_BYTES; PR #815's review, B2-2); what reads a name here
# stays in proportion to it all the same, whoever gives it one.
SIDE_WORD = r"debug|debuginfo|debugsource|dbgsym|symbols|src|sources?"
SUMS_WORD = r"checksums?|sha\d+sums?"
_ARCHIVE = r"\.(?:zip|tgz|tar\.[a-z0-9]+)$"
SKIP = re.compile(r"\.(sha\d+|sha256sum|md5|asc|sig|minisig|sbom|spdx|json|txt|blockmap|yml|yaml|zsync|sym|pdb|dsym)$"
                  rf"|[-_.]({SIDE_WORD})([-_.]|$)"
                  rf"|^(?=.*{_ARCHIVE}).*?[-_.]({SUMS_WORD})[-_.]"
                  rf"|^({SIDE_WORD}|{SUMS_WORD})([-_.]code)?([-_.]v?\d[\d.]*)?{_ARCHIVE}", re.I | re.S)
UNIVERSAL = re.compile(r"universal|all[-_.]?arch|noarch", re.I)
# A word of a file's name starts with no letter before it and ends with none after, and a capital
# after a small letter starts one too ("ToolWin64", "macOS"). `win` and `mac` are in other words:
# read anywhere, `win` was found in darwin, so on Windows a release's macOS file was a Windows file,
# and chosen before the Windows file beside it; and `mac` in emacs, machine and macro, whose Linux
# and Windows files were passed over as macOS ones (CR1 #301).
_START = r"(?:(?<![a-z])|(?-i:(?<=[a-z])(?=[A-Z])))"
_END = r"(?:(?![a-z])|(?-i:(?<=[a-z])(?=[A-Z])))"
OS_WORDS = {
    "linux": re.compile(r"linux|appimage|\.deb$|\.rpm$|flatpak", re.I),
    "windows": re.compile(rf"{_START}win(?:dows|x)?{_END}|\.exe$|\.msi$|\.msix$", re.I),      # winx64, as win64
    "macos": re.compile(rf"{_START}mac(?:osx?)?{_END}|darwin|osx|\.dmg$|\.pkg$", re.I),
}
OTHER_OS = re.compile(r"android|\.apk$|\.aab$|(?<![a-z0-9])ios(?![a-z0-9])|\.ipa$|freebsd|openbsd|netbsd|haiku", re.I)

# A Download filter (R2.6.4, R10.3.1) is a pattern from outside: a Trust's AppKata.md recommends one,
# for apps you never installed too. It runs on RE2, whose search takes time in proportion to the name
# whatever the pattern is. Python's `re` backtracks, and nothing can stop it: `^(.|.|.)+!$` takes
# 3^28 steps there on a name of 28 characters, each time AppKata picks that app's file (CR1 #249).
# RE2 has no back-references and no lookarounds, so a filter with one isn't valid. FILTER_MEMORY is
# what one filter may use, RE2's `max_mem`: a pattern too large for it isn't valid either, and a
# search that outgrows it goes on in RE2's slower way, still in proportion to the name (the largest
# pattern it takes searches a name of 255 characters in about 4 ms).
# RE2 comes with its Python binding, google-re2 (the `re2` module), which every release carries and
# nothing stands in for: without it no filter runs.
#
# The search is in proportion to the name; compiling a filter is not. RE2 builds a pattern until
# its memory is used up before it calls one too large, so at the 1 MiB this was a line of 38
# characters in a Trust's file cost up to 11 ms, valid or not: 300 such lines 2 s, where `re` took
# 2 ms. A line that wasn't valid was compiled twice, once to check it and once for its warning.
# And the binding keeps the last 128 patterns that compiled and no refusal, so with more filters
# than that every catalog build compiled each of them again, in the window's own thread
# (PR #781's review, B1-1). So the memory is 64 KiB: those lines are too large for it, at a tenth
# of the time or less, and every filter of the requirements, the demo data and the tests is as
# valid as it was. And a filter is compiled once in a process, valid or not (:func:`_compiled`),
# which keeps the last FILTERS_KEPT of them: as many as one file can have of the dearest kind
# found (a Unicode class and one character more, trustfile.FILTER_ROOM). Measured, that is 16 KiB
# a filter and 65 MiB kept; a filter of three such classes keeps 47 KiB, 186 MiB when every one
# kept is such a filter. Nothing may count on a filter still being here: a file has room for
# more filters than this keeps, and knows itself which it has had checked (trustfile._FilterRoom).
#
# The memory bounds what RE2 keeps of a filter, not what it uses to read one. It reads the whole
# text first, and a class such as `\PL` is spread out into its ranges of characters, in every case
# of each letter, before any limit is looked at: about 10 KiB and 45 microseconds for each
# character of a filter that is all such classes, and then "pattern too large". A Trust's file has
# a room for its filters; nothing bounded one filter from an import's file, the Source settings
# dialog or Add source. A filter of 128 KiB took 1.4 GB and 6.5 s there, one of 1 MiB about 11 GB,
# and RE2 holds the interpreter's lock while it reads, so every thread waited (PR #781's review,
# B2-2). So a filter has a length, FILTER_LENGTH, and a longer one isn't valid and is never given
# to RE2: at 256 characters the dearest filter found takes 11 ms and 2.5 MiB to read. A file's
# name has 255 at most, and no example filter of the requirements or the demo data is a quarter
# as long. What that leaves: a megabyte of such filters in an import's file still takes 40 s to
# check, on the import's own thread, 10 ms at a time.
#
# A filter RE2 has no memory to read isn't valid either (NO_MEMORY), and that is an answer kept
# like any other, until AppKata is started again. It was not kept, so that the filter would be
# read again once there was memory. But RE2 doesn't live through many such readings: after 27 to
# 37 that failed in a process (measured, under a limit on its memory), whatever the filter, the
# next ends the process in `std::terminate`, with no traceback and nothing said. As the review
# read it in the binding, RE2 writes an error of its own as a failed reading unwinds ("Stack not
# empty", which `log_errors` doesn't silence), and ends where there is no memory for that
# either. A catalog build asked again for each app that has the filter, and the next build
# again, so a computer short of memory got there within one build (PR #781's review, B3-4). Each
# filter has one try now. What that leaves: as many filters as that, no two alike and none read
# before, each failing its one try.
#
# That answer is the computer's state at one moment and no fault of the filter's, and it was said
# and acted on as a fault: "not valid RE2 syntax (not enough memory to read it)", which names no
# way out, where the way out is to start AppKata again; the Source settings dialog, which opens on
# the Source's own filter, had Save off for every other setting too; an import left the filter
# out for good, and a Trust's file was read without it at every sync until the restart (PR #815's
# review, P2-3). So it has its own words, which say the restart (NO_MEMORY, NOT_READ), and nothing
# that keeps a filter drops one for it: what asks `filter_fault` tells this answer from the
# others. Until the restart it still chooses no file.
FILTER_MEMORY = 1 << 16
FILTER_LENGTH = 256
FILTERS_KEPT = 4096
# ("restart AppKata": it is shown with no Restart button, where "restart" alone, in a message about memory,
# reads as the computer; R5.5.2 keeps the name for that, and #1025's review, P1-4, found it dropped here)
NO_MEMORY = "not enough memory to read it (restart AppKata to have it read)"
NOT_VALID = "the download filter isn't valid RE2 syntax"        # why a release has no file, with a filter that isn't valid
NOT_READ = f"the download filter wasn't read: {NO_MEMORY}"      # and with one RE2 had no memory to read


class FilterError(ValueError):
    """A Download filter that isn't valid: its text is what RE2 says of it, or why it wasn't given
    to RE2."""


@functools.lru_cache(maxsize=FILTERS_KEPT)
def _compiled(pattern: str, memory: int) -> tuple:
    """A filter compiled on RE2 with this much memory, as (it, ""), or (None, why it isn't valid, in
    RE2's words, or NO_MEMORY where RE2 had none to read it). Kept, whichever it is: the same
    filter is asked for by the check that keeps it, by the message about it, and for every app
    that has it each time the catalog is built."""
    # imported here, where it is used: the core's modules load on the standard library alone, which
    # the scripts run on a system's own python3 count on (scripts/sandbox/, scripts/channels_e2e.py)
    import re2
    options = re2.Options()
    options.case_sensitive = False
    options.log_errors = False          # RE2 writes each pattern it refuses to stderr otherwise
    options.max_mem = memory
    # Only a yes or no is asked of a filter, so its groups capture nothing. Left to capture, RE2 is
    # asked for the span of every group at each search, and can't answer from its fast path: the
    # time was the name's length times the pattern's size times its groups, 19 s for a name of 255
    # characters with 8000 groups, where `re` took 3.4 s (PR #781's review, P1-1).
    options.never_capture = True
    try:
        return re2.compile(pattern, options), ""
    except re2.error as e:              # RE2's words, which the binding gives as bytes
        said = e.args[0] if e.args else ""
        return None, said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
    except UnicodeEncodeError:          # half of a surrogate pair, as JSON can carry one
        return None, "a character that isn't valid Unicode"
    except MemoryError:                 # RE2's own: it is not asked to read this filter again (B3-4)
        return None, NO_MEMORY


class _Asked:
    """What was asked of the filters and is kept: whether each is valid, and what each answered for
    each name, since the catalog build before the last one began.

    The catalog is built again at the start, after a sync and after most settings, in the window's
    own thread, and each build asked every app's filter about every file of the app's release.
    Nothing was kept of an answer. So a filter RE2 runs in its slow way, valid and 18 characters
    long (`(a?){1000}a{1000}z`, 0.12 ms a name where a plain one takes a hundredth of that), cost
    a Trust's 300 apps 1.1 s at every build (PR #781's review, B2-1). And the cache of compiled
    filters has none of a round of more filters than it keeps, so a catalog with more distinct
    filters than FILTERS_KEPT had every one compiled again at every build, 4 s each time for 4680
    (P2-1). An answer depends on the filter and the name alone, so a build asks only what is new
    to it: a release that came in, a filter that was changed. The first build of a process asks
    everything once.

    Two rounds are kept and no count: what a build asked, it finds at the next, whatever the size
    of the catalog, and what no build asked again is dropped. A cache of a set size is a cliff
    for a catalog a little larger than it, which is what the finding was."""

    def __init__(self) -> None:
        self.now: dict = {}                     # asked since the last catalog build began
        self.before: dict = {}                  # asked during the build before it
        self.built: dict | None = None          # the filters compiled for the build under way

    def kept(self, key: tuple, ask: Callable):
        """The answer kept under this key; else what `ask` gives now, kept."""
        try:
            return self.now[key]
        except KeyError:
            pass
        try:
            answer = self.before[key]
        except KeyError:
            answer = ask()
        self.now[key] = answer
        return answer


_asked = _Asked()


@contextlib.contextmanager
def catalog_build():
    """Around one build of the catalog (catalog.build). What the build before asked of the filters
    is still known in this one, and what the one before that asked and no one has since is dropped.
    And each filter this build has to compile is compiled once for it, however many apps have the
    filter and whatever the cache of compiled filters keeps: they are held until the build ends."""
    _asked.before, _asked.now, _asked.built = _asked.now, {}, {}
    try:
        yield
    finally:
        _asked.built = None


def _built(pattern: str, memory: int) -> tuple:
    """:func:`_compiled`, through what the catalog build under way holds."""
    built = _asked.built
    if built is None:
        return _compiled(pattern, memory)
    try:
        return built[pattern, memory]
    except KeyError:
        got = built[pattern, memory] = _compiled(pattern, memory)
        return got


def name_filter(pattern: str) -> Callable[[str], bool]:
    """A Download filter (R2.6.4) as a test of a file's name: found anywhere in it, whatever its
    case. The one place a filter is compiled and run, on RE2; FilterError when it isn't valid there.
    Whether it is valid, and what it answers for a name, is asked of RE2 once (:class:`_Asked`)."""
    if not isinstance(pattern, str):    # a stored value of another type, as a file from outside can give one
        raise FilterError("not text")
    if len(pattern) > FILTER_LENGTH:    # before anything is done with its text, or kept of it
        raise FilterError(f"must be {FILTER_LENGTH} characters or less")
    memory = FILTER_MEMORY
    # A filter RE2 had no memory to read isn't valid, as one it refuses isn't: a `MemoryError` went
    # past everything that checks a filter, each of which expects a FilterError, and ended the
    # import's thread with nothing said (B2-2).
    why = _asked.kept((memory, pattern), lambda: _built(pattern, memory)[1])
    if why:
        raise FilterError(why)

    def found(name: str) -> bool:
        rx, why = _built(pattern, memory)
        if rx is None:
            # The cache of compiled filters let this one go, and RE2 had no memory to read it
            # again: it isn't valid from here on, for whoever asks.
            _asked.now[memory, pattern] = why
            raise FilterError(why)
        # the name as bytes: a name with half a surrogate pair is still a name to choose among
        return rx.search(name.encode("utf-8", "replace")) is not None
    return lambda name: _asked.kept((memory, pattern, name), lambda: found(name))


def filter_fault(pattern: str) -> str:
    """Why a Download filter isn't valid, in RE2's words or AppKata's own (its length), or "": what
    everything that keeps a filter asks first (Source settings, Add source, an import, a Trust's
    file), so none is kept that can't run. RE2 quotes the part it stopped at, which can be the whole
    pattern: the answer is a line of 200 characters at most, since it goes into a toast, a parse
    warning and the App log. NO_MEMORY is the one answer that is no fault of the filter's: it
    wasn't read, and isn't until AppKata is started again. What asks tells it apart, and loses no
    filter for it."""
    try:
        name_filter(pattern)
    except FilterError as e:
        return shown(str(e), 200)
    return ""


def shown(text: str, most: int = 80) -> str:
    """A filter, or what RE2 says of one, as a message shows it: cut after `most` characters, and
    with nothing in it that would start a new line or can't be printed."""
    text = "".join(c if c.isprintable() else "?" for c in text[:most + 1])
    return text if len(text) <= most else text[:most] + "…"


@dataclass
class Choice:
    asset: Asset | None
    kind: str            # "appimage" | "flatpak" | "deb" | "rpm" | "tarball" | "zip" | "dmg" | "pkg" | "msi" | "exe" | "msix"
    reason: str = ""
    close: bool = False  # one of several files of its card that rank the same (R4.9.1): a close call, which is the user's


def kind_of(name: str) -> str:
    n = name.lower()
    for ext, k in ((".appimage", "appimage"), (".flatpak", "flatpak"), (".deb", "deb"), (".rpm", "rpm"),
                   (".tar.gz", "tarball"), (".tgz", "tarball"), (".tar.xz", "tarball"), (".tar.bz2", "tarball"),
                   (".tar.zst", "tarball"), (".dmg", "dmg"), (".pkg", "pkg"), (".msi", "msi"), (".msix", "msix"),
                   (".exe", "exe"), (".zip", "zip")):
        if n.endswith(ext):
            return k
    return ""


def preference(os_name: str, family: str = "") -> list[str]:
    if os_name == "linux":
        native = ["deb"] if family == "debian" else ["rpm"] if family == "fedora" else []
        return ["appimage", "flatpak", *native, "tarball"]
    if os_name == "macos":
        return ["dmg", "pkg", "zip"]
    return ["zip", "exe-portable", "msi", "exe", "msix"]       # portable first (R15.3)


def order_key(kind: str, name: str) -> str:
    """A portable .exe ranks apart from an installer .exe (R15.3)."""
    return "exe-portable" if kind == "exe" and exe_hint(name) == "portable" else kind


def same_card(name: str, other: str) -> bool:
    """Whether two files are ones the install dialog shows on one card (R4.9.2): files of one kind,
    where a portable .exe and an installer .exe are two (R15.3). A release's file and the next
    release's file of that kind are, whatever their names; a file of no installable kind is on none."""
    kind = kind_of(name)
    return bool(kind) and order_key(kind, name) == order_key(kind_of(other), other)


def exe_kind_saved(saved: dict, name: str) -> str:
    """What the saved answer of the install dialog says an .exe is (R4.9.3), for this file: said of
    the file the answer names and of a later release's file of its card, and of no other, which is
    looked at for what it is itself. An answer that names no file says it of any .exe. It was read
    for whichever .exe was chosen: a portable program was run with an installer's arguments, and an
    installer placed as a portable program (CR1 #792)."""
    if kind_of(name) != "exe" or (saved.get("file") and not same_card(saved["file"], name)):
        return ""
    return saved.get("exeKind") or ""


def exe_kind_installed(exe_kind: str, record: dict) -> str:
    """What an `.exe` is taken for, given what was worked out of it (`exe_kind`) and the record of the app's
    install ({} for an app that isn't installed): where nothing says what it is, the file of an app installed
    as a portable program is taken for one (R4.9.3), and never run as an installer for want of a name that says
    so. "Installed as a portable program" is a record with a current version that is no installer's and no
    package's, whatever file it was placed from: an `.exe` or a `.zip`. Only an `.exe`'s app counted, so a
    `.zip`'s app whose next release had only an unclassified `.exe` had that file run as an installer, and its
    own folder then removed as the old copy of a move (pass 2 of #1096's review, P2-2). The catalog's card,
    the dialog's and the install all ask here, so they agree."""
    portable = bool(record.get("current")) and not record.get("installer") and not record.get("msix")
    return "portable" if portable and category("exe", exe_kind) == "unknown" else exe_kind


# What installing a native package runs (install.install): the command that reads the package's
# name from the file, and the package manager that installs it.
PACKAGE_TOOLS = {"deb": ("dpkg-deb", "apt-get"), "rpm": ("rpm", "dnf")}


def tools_missing(kind: str) -> list[str]:
    """The commands installing a file of this kind needs that this computer doesn't have; none for
    a kind that needs none. A computer has its own family's. Another family's package is one it
    can install only where both of that family's are there too, which is what a download filter
    may choose such a file by (:func:`choose`) and what the install asks before it downloads one."""
    return [tool for tool in PACKAGE_TOOLS.get(kind, ()) if not shutil.which(tool)]


# Which install methods are portable, and which a package for this user alone (R4.2.1). "exe"
# depends on the file. A Flatpak bundle is installed with `flatpak install --user` (R4.3.2): for
# the user only, with no elevation, so it is no system package (CR1.3-26).
PORTABLE = {"appimage", "tarball", "dmg", "zip"}
PER_USER = {"flatpak"}
SYSTEM = {"deb", "rpm", "pkg", "msi", "msix"}


def category(kind: str, exe_kind: str = "") -> str:
    """"portable", "peruser" (a Flatpak bundle), "system" or "unknown" (a Windows .exe AppKata
    couldn't classify)."""
    if kind == "exe":
        if exe_kind == "portable":
            return "portable"
        return "system" if exe_kind and exe_kind != "unknown" else "unknown"
    return "portable" if kind in PORTABLE else "peruser" if kind in PER_USER else "system"


def exe_hint(name: str) -> str:
    """From the file name: "portable", "installer" or ""."""
    n = name.lower()
    if re.search(r"portable|standalone|no[-_]?install", n):
        return "portable"
    if re.search(r"setup|installer|install[-_.]", n):
        return "installer"
    return ""


def exe_type(name: str, head: bytes = b"", release: list[str] | tuple = ()) -> str:
    """What a Windows .exe is (R4.2.1, R15.7.1): "inno", "nsis", "electron" (NSIS made by
    electron-builder), "squirrel", "wix", "installshield" (installers, found from markers in its first
    bytes and the release's other files), "installer" or "portable" (from its name), or "unknown"."""
    from .windows import exe_kind_from_release
    by_release = exe_kind_from_release(list(release))
    found = ""
    if head:
        for marker, kind in ((b"Inno Setup", "inno"), (b"InnoSetupLdrWindow", "inno"), (b"jrsoftware.org/ishelp", "inno"),
                             (b"NullsoftInst", "nsis"), (b"Nullsoft.NSIS", "nsis"),
                             (b".wixburn", "wix"), (b"InstallShield", "installshield"), (b"Squirrel", "squirrel")):
            if marker in head or marker.decode().encode("utf-16-le") in head:     # newer loaders keep UTF-16 text
                found = kind
                break
    if by_release == "electron" and found in ("nsis", "") and exe_hint(name) != "portable":
        return "electron"
    if by_release == "squirrel" and found in ("squirrel", "") and re.search(r"setup", name, re.I):
        return "squirrel"
    return found or exe_hint(name) or "unknown"


def offered(assets: list[Asset], os_name: str, arch: str, family: str = "", override: str = "",
            invert: bool = False) -> tuple[list, str]:
    """The files of a release this computer can install, best first, each as (score, the length of
    its name, the asset, its kind); or none of them, and why. `override` is a Download filter
    (R2.6.4). This is the one place a filter narrows a release's files and widens the formats, and
    :func:`choose` and :func:`candidates` both start from it: the catalog, the install plan and the
    install read one list. The plan took its files with no filter, so with one set the install
    dialog showed and preselected one file and the install took another (CR1 #788)."""
    if override:
        # A filter that isn't valid chooses no file, for this one app, and raises nothing: nothing
        # that keeps a filter keeps such a one, but this runs for every app each time the catalog is
        # built, at the start too, and one that got into the database all the same stopped every
        # reload and every later start (CR1 #479).
        try:
            matches = name_filter(override)
            assets = [a for a in assets if matches(a.name) != invert]
        except FilterError as e:
            return [], NOT_READ if str(e) == NO_MEMORY else NOT_VALID
        if not assets:
            return [], "the download filter matches nothing"
    order = preference(os_name, family)
    if override:
        # The user picked the file: any format this computer can install will do. A native package
        # of another family is one only where that family's tools are (:func:`tools_missing`). On
        # a Debian-family computer the filter `\.rpm$` chose the .rpm whether or not they were: it
        # was downloaded, and the install ended in a FileNotFoundError for `rpm` (CR1 #333).
        order = order + [k for k in preference(os_name, "debian") + preference(os_name, "fedora")
                         if k not in order and not tools_missing(k)]
    cands = _scored(assets, os_name, arch, order)
    return cands, "" if cands else f"no download for {pretty(os_name)} {arch}"


def best(cands: list, why: str = "", prefer: str = "", picked: str = "") -> Choice:
    """The file to download, of those :func:`offered`. picked: the name of the file whose card was
    picked in the install dialog, or of the file that was installed (R4.9.2, R4.9.3). It is that
    file when it is one of them; else, in another release, the best file of its card
    (:func:`same_card`); else the preferred one. prefer: "portable", "peruser", "system" or a kind
    ("deb"), used when no file is named and one of them is such a file.

    The install took a kind for the card that was picked, and of a release's portable .exe and its
    installer .exe, two cards of one kind, the kind is the first: picking the installer's card
    downloaded the portable file (CR1 #792)."""
    if picked:
        cands = [c for c in cands if c[2].name == picked] or _of_card(cands, picked) or cands
    elif prefer and cands:
        cands = [c for c in cands if c[3] == prefer or category(c[3], exe_type(c[2].name)) == prefer] or cands
    if not cands:
        return Choice(None, "", why)
    _, _, a, k = cands[0]
    return Choice(a, k)


def _of_card(cands: list, picked: str) -> list:
    """The files, of those :func:`offered`, of the card the picked file is on (:func:`same_card`),
    the one to take first: the best of them, and where several rank the same (:func:`of_each_kind`),
    the one of those whose name is most like the picked file's (:func:`_alike`). A release's
    `Tool-2.0-win64.zip` and `Tool-2.0-win64-legacy.zip` rank the same, and the answer that picked
    `Tool-1.0-win64-legacy.zip` is kept at the update (R4.9.3): by the rank alone the update took the
    shorter name, the other file."""
    same = [c for c in cands if same_card(picked, c[2].name)]
    tied = [c for c in same if c[0] == same[0][0]]
    if len(tied) > 1:
        # max() gives the first of those that are as much like it, which is the first by rank.
        # The whole names are judged. They were cut at 255 characters while what judged them grew
        # faster than they do, and the cut dropped the end of a longer name, which is where files
        # that rank the same differ, and of a name that is longer in lower case (PR #815's review,
        # P2-4). The likeness is one pass now, and a release's file has a name of 255 bytes at most
        # (forges.NAME_BYTES).
        alike = _alike(picked.lower())
        like = max(tied, key=lambda c: alike(c[2].name.lower()))
        same = [like] + [c for c in same if c is not like]
    return same


# A word of a file's name, for telling names apart: letters and digits with no mark between them.
_WORD = re.compile(r"[^\W_]+")


def _words(name: str) -> Counter:
    """The words of a file's name that aren't numbers, and how often it has each."""
    return Counter(w for w in _WORD.findall(name) if not w.isdigit())


def _alike(picked: str) -> Callable[[str], tuple]:
    """How much a name is like the picked file's (R4.9.3), as what `max` compares: first the words
    the two names share, numbers left out, as a share of the words they have; then the characters
    the names have in common from the start and, in what is left of them, from the end, as a share
    of their length.

    The words tell `Tool-1.1-win64-PDBs.zip` from `Tool-1.1-win64.zip` after `Tool-1.0-win64-PDBs.zip`
    wherever the release's version stands in the name, and whatever stands between: the version is
    a number, and no word of it counts, so a later version that happens to hold a number of the
    other file's name (`-Ubuntu-24.04` at version 40.24.04) decides nothing. Where the words are
    the same, a number tells the files apart (an Ubuntu 24.04 and an Ubuntu 26.04 `.deb`), and it
    counts where it stands: the names agree further from their ends with the file that has it.
    Both are shares, as SequenceMatcher's ratio was, so a name with a part more is less like it
    for that part: after `Tool-25.32-win64.zip` it is `Tool-13.6-win64.zip`, not `Tool-26.04-13.6-win64.zip`.

    Each is one pass over the name. This was `difflib.SequenceMatcher`'s ratio, which finds the
    longest matching runs again and again: 7 s for three names of 8,000 characters, and with
    the names cut at 255 still up to 105 ms a pair (`abab…` beside `aaaa…`), for each file of the
    release that ranks the same, at every catalog build: 3.6 s for 50 such files, 55 s for 1,000
    (PR #815's review, P2-1). A thousand files of 255 characters take 5 to 9 ms now."""
    words = _words(picked)
    count = sum(words.values())

    def like(name: str) -> tuple:
        its = _words(name)
        both = count + sum(its.values())
        start = 0
        for a, b in zip(picked, name):
            if a != b:
                break
            start += 1
        end = 0
        for a, b in zip(reversed(picked[start:]), reversed(name[start:])):
            if a != b:
                break
            end += 1
        length = len(picked) + len(name)
        return 2 * sum((words & its).values()) / both if both else 0.0, 2 * (start + end) / length if length else 0.0
    return like


def of_each_kind(cands: list) -> list[Choice]:
    """What the install dialog shows a card for (R4.9.2), of the files :func:`offered`, in order of
    preference: the best file of each installable kind, and right after the first of them every
    other file of its kind that ranks the same as it, each of those marked `close`.

    A file's name ranks it (R4.2) and doesn't settle what it is. Two files of one kind with the same
    score differ by words nothing reads (`Tool-1.0-x64.zip` and `Tool-1.0-x64-PDBs.zip`, an
    Ubuntu 24.04 and an Ubuntu 26.04 `.deb`, `symbols-win64.zip` and `tool-1.0-win64.zip`), and
    only the length of their names chose between them: the shorter was the download, with nothing
    asked, and the other had no card. Such a call is the user's (the owner's decision of
    2026-12-23, on PR #781's P1-2, P2-2 and P2-3): each of them has a card, and the plan asks
    (R4.9.1). Only the first card's, the file an install takes when nothing is asked: a later
    kind's has its one card, as before."""
    seen, out = set(), []
    for score, _, a, k in cands:
        key = order_key(k, a.name)
        if key not in seen:
            seen.add(key)
            out.append(Choice(a, k))
        elif len(seen) == 1 and score == cands[0][0]:       # the first kind's files come first in the order, the best of them first
            out[0].close = True
            out.append(Choice(a, k, close=True))
    return out


def candidates(assets: list[Asset], os_name: str, arch: str, family: str = "", override: str = "",
               invert: bool = False) -> list[Choice]:
    """The best file of each installable kind for this computer, in order of preference, with the
    files that rank the same as the first (:func:`of_each_kind`)."""
    return of_each_kind(offered(assets, os_name, arch, family, override, invert)[0])


def choose(assets: list[Asset], os_name: str, arch: str, family: str = "", override: str = "",
           invert: bool = False, prefer: str = "", picked: str = "") -> Choice:
    """The file to download for this computer. prefer, picked: as :func:`best` takes them."""
    return best(*offered(assets, os_name, arch, family, override, invert), prefer, picked)


def _scored(assets: list[Asset], os_name: str, arch: str, order: list[str]) -> list:
    cands = []
    for a in assets:
        n = a.name
        k = kind_of(n)
        key = order_key(k, n)
        if key not in order and k in order:
            key = k
        if not k or key not in order or SKIP.search(n) or OTHER_OS.search(n):
            continue
        other = [o for o, rx in OS_WORDS.items() if o != os_name and rx.search(n)]
        mine = OS_WORDS[os_name].search(n)
        if other and not mine:
            continue
        if k == "zip" and os_name == "linux":
            continue
        arch_hit = re.search(ARCH_WORDS.get(arch, re.escape(arch)), n, re.I)
        other_arch = [x for x, rx in ARCH_WORDS.items() if x != arch and re.search(rx, n, re.I)]
        if other_arch and not arch_hit:
            continue
        if re.search(OTHER_ARCH, n, re.I) and not arch_hit:
            continue
        if k == "tarball" and not (mine or arch_hit or UNIVERSAL.search(n)):
            continue            # "name-1.2.tar.xz" with no platform in its name is the source code
        score = (order.index(key) * 10
                 - (3 if arch_hit else 1 if UNIVERSAL.search(n) else 0)
                 - (2 if mine else 0)
                 + (1 if "portable" in n.lower() and k == "zip" else 0))
        cands.append((score, len(n), a, k))
    cands.sort(key=lambda c: (c[0], c[1]))
    return cands


def pretty(os_name: str) -> str:
    return {"linux": "Linux", "windows": "Windows", "macos": "macOS"}.get(os_name, os_name)


def checksums_for(asset: Asset, assets: list[Asset]) -> list[Asset]:
    """Every file of the release that may hold this asset's SHA-256 (R4.4), in the order they are
    tried: the file's own (`<file>.sha256`, `<file>.sha256sum`), then each list of the release
    (`SHA256SUMS`, `checksums.txt`), as the release orders them. Only SHA-256 is read
    (install.expected_sha256), so a `<file>.sha512` is none of them: it was taken as the checksum
    file, never held 64 digits, and the release's `SHA256SUMS` beside it was not looked at
    (CR1.3-6). A release can have a list for each platform, so all of them are given, not the
    first."""
    names = {a.name.lower(): a for a in assets}
    own = [names[c.lower()] for c in (asset.name + ".sha256", asset.name + ".sha256sum") if c.lower() in names]
    lists = [a for a in assets if a not in own
             and re.match(r"^(sha256sums?|sha256sums\.txt|checksums?(\.txt)?|.*sha256sums?\.txt)$", a.name, re.I)]
    return own + lists


def checksum_for(asset: Asset, assets: list[Asset]) -> Asset | None:
    """The first checksum file that may cover this asset, if the release has one (R4.4)."""
    return next(iter(checksums_for(asset, assets)), None)
