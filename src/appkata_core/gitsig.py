"""Trust repositories: fetching them and judging each file AppKata uses of one, its AppKata.md and its key
files, by its owner, the commit that last changed it (R7.6.2, R10.7, R10.8). Uses the system git; SSH signatures are checked in
pure Python (sshsig), OpenPGP ones with gpg in a keyring that holds only the Trust's keys."""

from __future__ import annotations

import encodings.idna
import hashlib
import ipaddress
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import urllib.parse
from dataclasses import dataclass, field

from . import sshsig
from .http import _IDNA_DOTS, _LONGEST_NAME, _LONGEST_PART, _a_host
from .platform import child_env, git_env, git_session, remove_tree

GIT_TIMEOUT = 120
# ...and of a git the user started and waits for (`user_waits`), which may ask them to sign in (R1.3): a person's
# time, where GIT_TIMEOUT is a machine's. A sign-in in a browser with a second factor, or an askpass window left a
# moment, ended at two minutes in "git clone timed out", its window still open (#1057's review, P1-8).
USER_WAITS_TIMEOUT = 600
GPG_TIMEOUT = 60                # one gpg run, and git's one run of gpg for a commit (verify-commit)
# What is read of the keys a Trust publishes (R10.7.1): so many files, none over a size, so much in all
KEY_FILES, KEY_FILE_BYTES, KEY_BYTES = 64, 256 * 1024, 1024 * 1024
KEYS_FOLDER = ".appkata/keys"   # where a Trust publishes its signers' OpenPGP keys, at the root of its repository (R10.7.1)


class GitError(Exception):
    pass


class KeysOverLimit(GitError):
    """A Trust's `.appkata/keys/` holds more than is read of one (R10.7.1); its text says where and which limit."""


def git(repo: str | None, *args: str, env: dict | None = None, check: bool = True, input: bytes | None = None,
        timeout: int | None = None, cwd: str | None = None, user_waits: bool = False) -> str:
    """What a git run prints. It ends by `timeout` seconds, or where none is named by GIT_TIMEOUT, or by
    USER_WAITS_TIMEOUT where the user waits for it (`user_waits`): the mark that lets a run ask also gives it the
    time an answer takes. A run that isn't done by then is a GitError, and a marked one says how long it waited."""
    if timeout is None:
        timeout = USER_WAITS_TIMEOUT if user_waits else GIT_TIMEOUT
    cmd = ["git"] + (["-C", repo] if repo else []) + list(args)
    # the user's environment, as every program AppKata starts is given, without the names that tell git which
    # repository it is in, with what keeps git from asking anything unless the user waits for this run
    # (platform.git_env), and with git's own settings over it; and no terminal for ssh to ask on, unless the user
    # waits (platform.git_session)
    e = git_env({"LC_ALL": "C", **(env or {})}, user_waits=user_waits)
    try:
        p = subprocess.run(cmd, capture_output=True, env=e, input=input, timeout=timeout, **({"cwd": cwd} if cwd else {}),
                           **git_session(user_waits=user_waits))
    except FileNotFoundError:
        raise GitError("git isn't installed" + (": install Git for Windows (winget install Git.Git)" if os.name == "nt" else "")) from None
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out" + (f" after {timeout // 60} minutes" if user_waits else "")) from None
    if check and p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace").strip().splitlines()
        import logging
        logging.getLogger("appkata.git").warning("git %s failed: %s", " ".join(args[:3]), " | ".join(msg[-3:]))
        raise GitError(msg[-1] if msg else f"git {args[0]} failed")
    return p.stdout.decode("utf-8", "replace")


def _run(cmd: list[str], what: str, timeout: float, **kwargs) -> subprocess.CompletedProcess:
    """A program run with its output kept and a time to end by: a GitError when it hasn't ended by then.
    Every program this module starts goes through this or `git`, and each git among them is given
    platform.git_env and platform.git_session: what they read (a repository, its
    keys, its signatures) is somebody else's, and a run that nothing ended held the Sync of every
    Trust and app, which Cancel couldn't stop (#839's review, B1-3)."""
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        raise GitError(f"{what} timed out") from None


def git_version() -> tuple[int, ...]:
    try:
        m = re.search(r"(\d+)\.(\d+)", git(None, "--version"))
    except GitError:
        return ()
    return tuple(int(x) for x in m.groups()) if m else ()


# ---------------------------------------------------------------- a Trust's address
@dataclass
class Location:
    clone_url: str           # what git clones: an https or ssh URL, or the short SSH form (user@host:path), of a repository's root


class AddressError(GitError):
    """A Trust's address that is refused (R7.6.1), with every fault it has, never only the first: `faults` holds
    the code of each (`ADDRESS_FAULTS`), and an address that is missing has the one, that it is required. `said`
    writes each in its words ("must end ..."), one a line, after the label that ties them to the value: "Address"
    under Add trust's field, whose own label stands beside it, and "Trust address" where the message stands apart
    from the field (a Trust's problem, an import's), which is the error's own text."""

    def __init__(self, faults: list[str]):
        self.faults = list(faults)
        super().__init__(self.said("Trust address"))

    def said(self, label: str) -> str:
        return "\n".join(f"{label} {ADDRESS_FAULTS[fault]}" for fault in self.faults)


# What a Trust's address may be (R7.6.1): the root of a git repository, as an https or an ssh URL or in the short
# SSH form with its user (user@host:path), that ends in ".git", and nothing else. Nothing that starts with "-",
# which git would read as an option, and no "<helper>::<address>", which runs the program git-remote-<helper>.
# No white space and no control character anywhere in it: `\S` took a NUL, and a program can't be started with
# one in an argument, which Python says with a ValueError that nothing here expected (#839's review, B1-2).
#
# An address is read once, piece by piece (`_read`), and each piece is held to its rule there, so that every fault
# an address has is found and told (`faults`), and what is taken is what git is given. Patterns read it before,
# one for each form, and an address no pattern took was told the whole of what its form is held to.
#
# The scheme is in small letters, here and for ssh: git reads no other as a scheme. `SSH://host/x` and `HTTPS://host/x`
# are to git the remote helper `SSH` or `HTTPS`, a program `git-remote-SSH` that isn't there, so a Trust added with
# one was accepted and could never be fetched (CR1 #922).
#
# An SSH address names who signs in and where, and git reads that out of the text in its own way (connect.c): it
# takes the first "@[" anywhere in the text for the start of a host in brackets, takes a port from those brackets,
# and reads an `ssh://` URL's percent-encoded characters as the characters themselves before any of that. So
# `git@example.org:jo/x@[evil.example]:y` and `ssh://example.org/x%40%5Bevil.example:2222%5D/y` were fetched from
# evil.example, and so were `ssh://example.org?@evil.example/x` and `ssh://example.org%40evil.example/x`, which
# end ssh's host argument in "@evil.example" (#881's review, B4-2). The class is an address git reads as another
# host than its reader does, so what is read here is what git gives ssh: the user and the host are spelled with
# letters, digits, ".", "-" and "_" alone (the host may be an IPv6 address in brackets instead), the port is a
# number, and nothing after the host holds "@[".
# (a user's and a host's letters and digits are ASCII's in the patterns, which take any character outside ASCII beside
# them: what such a user must be is `_a_user`'s to say, and what such a host, `_a_host`'s)
_USER = re.compile(r"(?:[A-Za-z0-9_.]|[^\x00-\x7f])(?:[A-Za-z0-9_.-]|[^\x00-\x7f])*")
_HOST = re.compile(r"(?:[A-Za-z0-9_]|[^\x00-\x7f])(?:[A-Za-z0-9._-]|[^\x00-\x7f])*")
_HOST6 = re.compile(r"\[[0-9A-Fa-f:.]+\]")
# (the port: digits, however many, whose number `_is_port` holds to 65535, which is git's own rule. At most five
# digits were taken, so `:000022`, port 22 to git and to ssh, was refused where R7.6.1 allows it: CR1 #928)
_PORT = re.compile(r"[0-9]+")
# An https address is read as strictly: a user if it has one, the host and a port if it has one, in the same
# spelling, and then "/" and the path. Any text after "https://" was taken, and git (curl) reads the host out of
# that text in its own way: what stands before the last "@" ahead of the first "/" is a user and a password, a
# "\\" counts as a "/", and percent-encoded characters in the host stand for themselves. So
# `https://example.org@evil.example/x`, `https://example.org\\@evil.example/x`, `https://example.org:443@evil.example/x`
# and `https://%65vil.example/x` were fetched from evil.example, and `https://example.org%2eevil.example/x` from
# example.org.evil.example (CR1 #923: B4-2's class, asked of git as tests/test_trust.py asks it). A password has no
# place in an address that is stored, shown and exported, and with one the text before the "@" may be a host and
# its port: it is refused.
#
# The short form names its user, whoever that is. Without one (host:path) it was taken too, and what is before the
# colon is then git's to read: a host, an alias of the user's SSH configuration, or a drive of this computer on
# Windows (`C:\folder`, `c:/folder`). One letter and a colon was refused for that; a digit, "_" or a letter
# outside ASCII before the colon was not, and nothing said which of them Git for Windows reads as a drive
# (#839's review, P5-3). With a user before it (`git@c:path`, `git@1:path`) it is a host to every git.
# A host that is an IPv6 address is written in brackets there (`git@[::1]:path`), and git reads that as SSH on every
# platform: its first colon has no slash before it, and what starts it is no drive (connect.c's
# `url_is_local_not_ssh`), and git takes the brackets off for ssh (#881's review, C3-1). What stands in the
# brackets is an IPv6 address and nothing else: git also takes `[host:port]` there, and any text at all.
_SHORT_FORM = re.compile(r"[^@/:\\]+@")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACE = re.compile(r"[^\S\x00-\x1f\x7f]")              # white space that is no control character
_CONTROL_ESCAPED = re.compile(r"%(?:[01][0-9A-Fa-f]|7[Ff])")
_SLASH_ESCAPED = re.compile(r"%(?:2[Ff]|5[Cc])")

# Each fault an address can have, by its code. A code is stable: the code, and every test, tells one fault from
# another by it, and the words a fault is told in are made from it (`ADDRESS_FAULTS`), so the words can change, or
# be translated, with nothing else changing (the owner's rule for a message, "Messages an app shows").
REQUIRED = "address-required"
A_FORM = "address-no-form"
HTTPS_IN_SMALL_LETTERS = "address-https-in-capitals"
SSH_IN_SMALL_LETTERS = "address-ssh-in-capitals"
A_USER = "address-user"
NO_PASSWORD = "address-password"
AN_HTTPS_HOST = "address-https-host"
AN_SSH_HOST = "address-ssh-host"
# (an https host over one of a name's limits is told that limit, and nothing else of its host: `_over_a_limit`. #953
# and #963 gave a host its limits and the one message there was said nothing of them, so an address that met every
# point it named was refused with it, #965's review, P1-3; the limits were then added to it, which made it 480
# characters that its reader had to find the one fault in, P2-1)
HOST_TOO_LONG = "address-host-too-long"
HOST_TOO_LONG_AS_SENT = "address-host-too-long-in-idna"
PART_TOO_LONG = "address-host-part-too-long"
PART_TOO_LONG_AS_SENT = "address-host-part-too-long-in-idna"
EMPTY_PART = "address-host-part-empty"
A_PORT = "address-port"
A_PATH = "address-no-path"
A_SHORT_PATH = "address-no-short-path"
A_SHORT_PATHS_START = "address-short-path-start"
NO_SCHEME_IN_A_SHORT_PATH = "address-short-path-scheme"
NO_HOST_IN_BRACKETS_AFTER_ITS_HOST = "address-brackets-after-host"
# ...and what holds of an address whatever its form, and is told of one whose start is no form's too
A_ROOT = "address-must-end-in-git"
NO_SPACE = "address-space"
NO_CONTROL = "address-control-character"
NO_QUERY = "address-query"
NO_FRAGMENT = "address-fragment"
NO_ESCAPED_SLASH = "address-escaped-slash"
NO_DOT_PARTS = "address-dot-part"
# What each is told in, after its label (`AddressError.said`): in the owner's form for a message about a value, what
# a correct one is or has ("must ..."), never what this one is over or lacks. In the order faults are told: as the
# address is read, then what holds of the whole of it.
ADDRESS_FAULTS = {
    REQUIRED: "is required",
    A_FORM: "must start with https://, ssh:// or user@",
    HTTPS_IN_SMALL_LETTERS: "must start with https:// in small letters",
    SSH_IN_SMALL_LETTERS: "must start with ssh:// in small letters",
    A_USER: 'must have a user of letters, digits, ".", "_" and "-", with no "-" first',
    NO_PASSWORD: "must have no password",
    AN_HTTPS_HOST: ('must have a host of letters, digits, ".", "-" and "_" (a letter, digit or "_" first) that is one name in every '
                    "reading of IDNA, or an IPv6 address in brackets"),
    AN_SSH_HOST: 'must have a host of ASCII letters, digits, ".", "-" and "_" (a letter, digit or "_" first), or an IPv6 address in brackets',
    HOST_TOO_LONG: "must have a host name of less than 254 characters",
    HOST_TOO_LONG_AS_SENT: "must have a host name of less than 254 characters in its IDNA form",
    PART_TOO_LONG: "must have host name parts of less than 64 characters",
    PART_TOO_LONG_AS_SENT: "must have host name parts of less than 64 characters in their IDNA form",
    EMPTY_PART: "must have at least one character in each part of its host name",
    A_PORT: "must have a port that is a number up to 65535",
    A_PATH: 'must have "/" and a path after its host',
    A_SHORT_PATH: 'must have ":" and a path after its host (user@host:path)',
    A_SHORT_PATHS_START: 'must have a path that starts with no "-", ":" or "//"',
    NO_SCHEME_IN_A_SHORT_PATH: 'must have no "://" after its host',
    NO_HOST_IN_BRACKETS_AFTER_ITS_HOST: 'must have no "@[" after its host',
    A_ROOT: "must be a git repository root URL (ending in .git)",
    NO_SPACE: "must have no space",
    NO_CONTROL: "must have no control character (as %00 to %1F or %7F too)",
    NO_QUERY: 'must have no "?"',
    NO_FRAGMENT: 'must have no "#"',
    NO_ESCAPED_SLASH: 'must have no escaped "/" or "\\" (%2F, %5C)',
    NO_DOT_PARTS: 'must have no "." or ".." part in its path (as %2E too)',
}


def _a_user(user: str) -> bool:
    """Whether a user the patterns took is one an address may have (R7.6.1): each character outside ASCII is a
    letter, a mark or a digit (Unicode's L, M and Nd), of any script. git gives a user to ssh, and to curl, as it
    is written, so nothing more is asked of it than of what it is spelled with. `\\w` stood in the pattern: every
    number, so `a⒈b@example.org:x` and `a¼b` were taken, and no marks, so a user in Hindi was refused: what B4-3
    found of the host, left in the user (#945's review, B6-5)."""
    return all(c.isascii() or unicodedata.category(c)[0] in "LM" or unicodedata.category(c) == "Nd" for c in user)


# What a host must be, `_a_host`, is Http's rule (`http._a_host`), the one function for a Trust's address, every request
# of Http's and a download's host, with a name's two limits (`_LONGEST_NAME`, `_LONGEST_PART`). It stood here, and
# Http brought it in from this module inside a function, the network layer reading the Trust's, with the 253
# written in both (CR1 #968).


def _over_a_limit(host: str) -> str:
    """Which of a name's limits a host the https pattern took, a name and no address in brackets, is over, as the
    code of what its writer is told (R7.6.1), "" when it is over none: the first of the whole name's 253 characters as it is
    written, a part with nothing in it, a part's 63 as it is written, a part's 63 in its IDNA form, and the whole
    name's 253 in that form. `_a_host` refuses a host for each (`http._a_name_as_sent`, `http._fits`); this says which,
    for the refusal's message alone, and takes or refuses nothing. A host in ASCII that the pattern took is
    refused for nothing else, so it always has one.

    Each limit as it is written is asked before any form is made, so no codec makes the form of a host longer
    than a name or of a part longer than a part of one (P1-1).

    A part's IDNA form is made by the steps Python's codec takes (`encodings.idna.ToASCII`), which is what refuses
    the host (`http._a_name_as_sent`), and a host with a part that has no form by them is over no limit in its
    IDNA form: it has none. The form was made by nameprep and Punycode alone, which make one of two kinds of part
    the codec has none for: one that starts `xn--` and isn't in ASCII, and one nameprep maps to nothing (a soft
    hyphen). So `xn--` and 59 `ü`, 63 characters and no part of any name, was told its part is over 63
    characters in its IDNA form, and shortened to the limit it was refused as before (CR1 #972).

    A host's parts are what stands between its `.`, as the rule that refuses reads them (`http._a_host`), for which
    IDNA's other dots (`。`, `．`, `｡`) are characters no host is spelled with. The host was split at all four here,
    as the codec splits it, so `。example.org` was told it has two dots with nothing between them: it has one such
    dot, and by the rule none. A part that holds one has no IDNA form as one part, and the host is told no limit
    in that form (CR1 #973).

    A part's 63 as it is written is the one limit counted between all four dots, since that is where the rule
    that refuses counts it (`http._idna`), so every limit told is one the host is refused for. It was counted
    between `.` alone, with the rest: 40 `a`, `。` and 23 `a` was told a part is over 63 characters, and the rule
    refuses that host for its `。` alone, as it does with one `a` fewer, and takes it with `.` in its place. Such
    a host is told no limit (#1011's review, P1-4; the owner's answer, B). The name's 253 as it is written stays
    as the rule counts it: a final `.` apart, and any other dot a character.

    The name's 253 in its IDNA form is counted with that form's final `.` apart too, whatever made it. It was left
    out only where the host's last part is empty, and nameprep ends a part's form in a dot of its own: `co.` of
    `㏇`, `..` of `‥`. So a host of 252 characters whose last part is `㏇`, 254 in its IDNA form and 253 as the
    rule counts it, was told it is over 253 there, and the rule refuses it for its `㏇` alone (CR1 #1013)."""
    if len(host) - host.endswith(".") > _LONGEST_NAME:
        return HOST_TOO_LONG
    parts = host.split(".")
    if "" in parts[:-1]:                                    # (what follows a final dot is no part)
        return EMPTY_PART
    if any(len(part) > _LONGEST_PART for part in _IDNA_DOTS.split(host)):
        return PART_TOO_LONG
    sent = []
    for part in parts:
        form = part                                         # (a part in ASCII is its own form, as it is written)
        if not part.isascii():
            try:
                form = encodings.idna.nameprep(part)
            except UnicodeError:                            # no part of a name at all: that is what is wrong with it, and no limit
                return ""
            if not form or not form.isascii() and form.lower().startswith("xn--") or _IDNA_DOTS.search(part):
                return ""                                   # (nor is one mapped to nothing, one outside ASCII that starts as a form does, or one the codec reads as two)
            if not form.isascii():
                form = "xn--" + form.encode("punycode").decode("ascii")
        sent.append(form)
    if any(len(form) > _LONGEST_PART for form in sent):
        return PART_TOO_LONG_AS_SENT
    joined = ".".join(sent)                                 # (its final dot apart whatever made it, as the rule counts it: CR1 #1013)
    return HOST_TOO_LONG_AS_SENT if len(joined) - joined.endswith(".") > _LONGEST_NAME else ""


def _is_port(digits: str) -> bool:
    """Whether a port's digits write a number up to 65535, however many they are (R7.6.1). The digits are counted
    before they are read: Python reads no number of more than 4,300 digits, and says so with a ValueError, which
    no caller of `locate` takes for a refused address, so one Trust's port of 4,400 digits ended a whole
    import (#945's review, U01-1)."""
    digits = digits.lstrip("0")
    return len(digits) <= 5 and int(digits or "0") <= 65535


@dataclass
class _Read:
    """An address as it is read (`_read`): its form ("https", "ssh" for an `ssh://` URL, "short" for
    `user@host:path`, "" for a start that is none of them), whom it names and where, each as it is written (the
    host without its brackets), what follows the host (None for nothing), and each fault that keeps git from
    being given it as an address of that form."""
    form: str = ""
    user: str = ""
    host: str = ""
    port: str = ""
    path: str | None = None
    faults: list[str] = field(default_factory=list)


def _read(u: str) -> _Read:
    """Read an address once, piece by piece (R7.6.1): the scheme or the short form's `user@`, then the user, the host
    and the port as git reads them, then what follows the host. A piece that isn't what its rule takes is a fault,
    and the reading goes on to the next piece, so every fault is found. No pattern runs over the whole text, and
    each piece is read once, whatever its length."""
    r = _Read()
    start = u[:8].lower()
    if start == "https://":
        r.form, rest = "https", u[8:]
        if not u.startswith("https://"):
            r.faults.append(HTTPS_IN_SMALL_LETTERS)
    elif start.startswith("ssh://"):
        r.form, rest = "ssh", u[6:]
        if not u.startswith("ssh://"):
            r.faults.append(SSH_IN_SMALL_LETTERS)
    elif _SHORT_FORM.match(u):
        r.form, rest = "short", u
    else:
        r.faults.append(A_FORM)
    a_host = AN_HTTPS_HOST if r.form == "https" else AN_SSH_HOST
    if r.form == "short":
        user, _, where = rest.partition("@")            # (the user ends at the first "@", as git reads it)
        named, password = True, False
    elif r.form:
        # what stands before the first "/" names who and where; of that, what stands before the last "@" is the user,
        # and a password after a ":" there, as git (curl) reads an https one
        authority, slash, path = rest.partition("/")
        r.path = slash + path if slash else None
        userinfo, at, where = authority.rpartition("@")
        user, colon, _ = userinfo.partition(":")
        named, password = bool(at), bool(colon)
    if r.form:
        if named and not (_USER.fullmatch(user) and _a_user(user)):
            r.faults.append(A_USER)
        if password:
            r.faults.append(NO_PASSWORD)
        r.user = user if named else ""
        if where.startswith("["):
            # a host in brackets is an IPv6 address and nothing else, with a port or the short form's path after it
            host, bracket, after = where.partition("]")
            host, colon, rest = host + bracket, after[:1] == ":", after[1:]
            if not (_HOST6.fullmatch(host) and _an_ipv6(host[1:-1])) or after and not colon:
                r.faults.append(a_host)
            r.host = host[1:-1]
        else:
            host, colon, rest = where.partition(":")
            if r.form == "short" and not colon:         # (a short form with no ":": its host ends where a path would start)
                host = host.partition("/")[0]
            if not (_HOST.fullmatch(host) and _a_host(host, idna=r.form == "https")):
                # (a host over one of a name's limits is told that limit alone, where it is an https host but for it)
                r.faults.append(r.form == "https" and _HOST.fullmatch(host) and _over_a_limit(host) or a_host)
            r.host = host
        if r.form == "short":
            r.path = rest if colon else None
        elif colon:
            if not (_PORT.fullmatch(rest) and _is_port(rest)):          # git takes no such number for a port: it stays in the host it gives ssh
                r.faults.append(A_PORT)
            r.port = rest
    if r.form == "ssh":
        if r.path is None:
            r.faults.append(A_PATH)
        else:
            # what git reads after the host: a URL's percent-encoded characters as themselves
            read = urllib.parse.unquote(r.path, encoding="latin-1")
            if "@[" in read:
                r.faults.append(NO_HOST_IN_BRACKETS_AFTER_ITS_HOST)
            if _CONTROL.search(read):
                r.faults.append(NO_CONTROL)
    elif r.form == "short":
        if not r.path:
            r.faults.append(A_SHORT_PATH)
        else:
            # The short form's path, as git reads it: one that starts with "-" is "a strange pathname" it won't hand
            # to ssh, and with "://" anywhere in the address git takes what stands before it for a protocol's name.
            # For both it starts no ssh at all, so the address was taken and the Trust then failed with git's own
            # line where the dialog says which addresses a Trust can have (CR1 #927). A URL's path may hold either.
            if r.path.startswith(("-", ":", "//")):
                r.faults.append(A_SHORT_PATHS_START)
            if "://" in r.path:
                r.faults.append(NO_SCHEME_IN_A_SHORT_PATH)
            if "@[" in r.path:
                r.faults.append(NO_HOST_IN_BRACKETS_AFTER_ITS_HOST)
    if _SPACE.search(u):                                # (white space and control characters, wherever they stand)
        r.faults.append(NO_SPACE)
    if _CONTROL.search(u) and NO_CONTROL not in r.faults:
        r.faults.append(NO_CONTROL)
    return r


def _an_ipv6(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return True


def https_target(u: str) -> tuple[str, str, str] | None:
    """Whom an https address names as its user, and the host and port it is fetched from (R7.6.1), "" for no user and
    for no port, the host without its brackets: None when `u` is no https address git can be given. The host is
    returned as it is written, and the host and the port name where git connects for that address
    (tests/test_trust.py asks git itself): at the host as written, or, for one written with letters outside ASCII,
    at its IDNA form, which git maps it to itself (`münchen.example` is `xn--mnchen-3ya.example` to git, and
    full-width letters are the plain ones). Nothing here makes that form: a caller that wants the name git
    connects to has the host's IDNA form to make (it said "the host as IDNA maps it" of what is returned, which is
    the text: #945's review, B4-4). Such a host is taken on purpose, as a download's is: it is the same host
    written another way, never another one (FWC-2; the owner's decision 19: A), which `_a_host` holds it to.

    It says who and where, and nothing of the path: an address a Trust can have is a repository's root besides
    (`address_faults`)."""
    r = _read(u)
    return (r.user, r.host, r.port) if r.form == "https" and not r.faults else None


def ssh_target(u: str) -> tuple[str, str, str] | None:
    """Whom an SSH address signs in as, at which host and port (R7.6.1), "" for no user and for no port, the host
    without its brackets: None when `u` is no SSH address git can be given. It is what git gives ssh for that
    address, each of the three as written (tests/test_trust.py asks git itself). As `https_target`, it says
    nothing of what the path is beyond what changes whom git signs in as, and where."""
    r = _read(u)
    return (r.user, r.host, r.port) if r.form in ("ssh", "short") and not r.faults else None


def address_faults(u: str) -> list[str]:
    """The code of every fault the address `u` has as a Trust's (R7.6.1), in the order they are told, and none for
    one a Trust can have. An address that is missing has the one, that it is required: there is nothing to check further.

    An address is the root of a repository, whatever its form: it ends in `.git`, in any case, with nothing after
    it, and has no `?`, no `#`, no control character written with `%`, and no `/` or `\\` written with `%`. Those
    are asked of the whole text, so an address whose start is no form's is told them with that. An https address
    has a path, with no part that is `.` or `..`.

    - A Trust was added by the address of a file in its repository too: a forge's page of it (`/blob/main/...`),
      or a path after a `name.git` part. Each reading of such an address was a rule about where the repository
      ends, found by the cases that broke it (CR1 #1010, #1042's review P1-102, P1-152), and AppKata signs and
      pushes to a Trust's repository, which a file's address says nothing of. So an address is the repository's
      and nothing else (the owner's decision of Dec 29), and its file is looked for (R7.6.2).
    - A `?` or a `#`: one before the `.git` went into the address git was given (`https://example.org/a#/jo/reviews.git`
      asked the host for `/a`: #1042's review, P1-C151).
    - An escaped `/` or `\\`: a part of the path was split at the `/` as written and read decoded, so `..%2F` stood
      where `../` is refused, and the rule that then refused a `.` or `..` part beside an escaped slash still took one
      between plain names (#1042's review, P2-2). Every one is refused: no repository's path needs it.
    - A `.` or `..` part of an https path, written out or with `%2e`: sent on for the server to read."""
    if not u:
        return [REQUIRED]
    r = _read(u)
    found = set(r.faults)
    if r.form == "https" and r.path is None:
        found.add(A_PATH)
    if u[-4:].lower() != ".git":
        found.add(A_ROOT)
    if _CONTROL_ESCAPED.search(u):
        found.add(NO_CONTROL)
    if "?" in u:
        found.add(NO_QUERY)
    if "#" in u:
        found.add(NO_FRAGMENT)
    if _SLASH_ESCAPED.search(u):
        found.add(NO_ESCAPED_SLASH)
    if r.form == "https" and r.path:
        # (a part is read as it is used, decoded, and ends at a "/" or a "\\" there too: each part once, no pattern over the path)
        for part in r.path.split("/"):
            if (part in (".", "..") or "%" in part or "\\" in part) and not {".", ".."}.isdisjoint(re.split(r"[/\\]", urllib.parse.unquote(part))):
                found.add(NO_DOT_PARTS)
                break
    return sorted(found, key=list(ADDRESS_FAULTS).index)


def locate(url: str) -> Location:
    """A Trust's address is the root of a git repository (R7.6.1): an `https` or `ssh` URL, or the short SSH form
    with its user, that ends in `.git`, and nothing else. Anything else is refused with an AddressError, which
    names every fault it has, before git sees it and before anything on this computer is asked about it, whether it
    is typed in the Add trust box, comes from an imported file somebody else wrote, or is the address a Trust
    already has:

    - text that starts with "-" was read by `git clone` as an option (`--upload-pack=<command>` runs the
      command: CR1 #228);
    - `git://` and `http://` carry a repository with nothing that says whose it is or that it arrived as sent;
    - a folder or a file on this computer, `file://`, and a network path were looked up before any check:
      on Windows, looking whether `\\\\host\\share` exists signs the user in to that host, so an imported file's
      writer got the user's name and a response to their password (#839's review, P1-4). No path is looked
      at any more, the user's own neither (the owner's decision 5 on #839);
    - the short SSH form without a user (`host:path`) is a host, an alias or a drive, as git reads it (above),
      and so is one with its host in brackets (`[::1]:path`);
    - `nostr://` waits for its own signature check (R10.7)."""
    u = url.strip() if isinstance(url, str) else ""
    found = address_faults(u)
    if found:
        raise AddressError(found)
    return Location(u)


def fetch(loc: Location, dest: str, user_waits: bool = False) -> str:
    """Clone or update a Trust repository into dest; return the commit at the tip of its default branch: an
    address names a repository and no branch of it (R7.6.1). With `user_waits` the git that reaches the
    repository may ask the user to sign in (Add trust's Check); a Sync's never does (R1.3).

    A run nobody waits for clones without the files (`--filter=blob:none`) and fetches each one it then reads:
    every git of it asks nothing, the later ones as the clone. Where the user waits the clone takes everything,
    so it is the one git that reaches the repository, and the one that may ask. It left the files out there too,
    and each read after it (the Trust's file, a key file) was a git that fetched from the repository in a run
    that never asks: a sign-in kept nowhere answered the clone, and the Check then ended in git's "could not
    fetch <sha> from promisor remote" (#1057's review, P1-2)."""
    if os.path.isdir(os.path.join(dest, ".git")) or os.path.isfile(os.path.join(dest, "HEAD")):
        git(dest, "fetch", "--quiet", "--prune", "--force", "origin", "+refs/heads/*:refs/remotes/origin/*", user_waits=user_waits)
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tmp"
        remove_tree(tmp)        # what a clone that failed left: its objects are read-only (platform.remove_tree)
        # "--": what follows is the repository and the folder, whatever they start with (CR1 #228).
        # It runs in a new, empty folder: `git clone` looks for its repository argument as a path before it reads it
        # as an address, and found one in AppKata's own working directory, where a folder named `git@example.org:jo`
        # was cloned, no ssh started, for the Trust at that address (CR1 #924). No address a Trust can have starts
        # with "/", so in an empty folder nothing is there to find.
        empty = tempfile.mkdtemp(prefix="appkata-clone-")
        try:
            git(None, "clone", "--quiet", "--no-checkout", *([] if user_waits else ["--filter=blob:none"]), "--", loc.clone_url,
                os.path.abspath(tmp), cwd=empty, user_waits=user_waits)
        finally:
            shutil.rmtree(empty, ignore_errors=True)
        os.replace(tmp, dest)
    tip = git(dest, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD^{commit}", check=False).strip()
    if not tip:      # no origin/HEAD (e.g. a local clone): use the default branch
        head = git(dest, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False).strip()
        tip = git(dest, "rev-parse", (head or "refs/remotes/origin/main") + "^{commit}", check=False).strip() or \
              git(dest, "rev-parse", "refs/remotes/origin/master^{commit}").strip()
    return tip


def find_file(repo: str, tip: str) -> str:
    """A Trust's file in its repository: AppKata.md in the root, then in docs/ (R7.6.2). It is looked for, for
    every Trust, however it is added: nothing names another file. An address named one until it became a
    repository's root (R7.6.1), and an import's entry still did, by its `path`: any file of the repository, which
    Add trust of the same address never gave, and an entry written before the repository moved its AppKata.md
    into docs/ was refused where Add trust found the file (#1057's review, P1-4). The names are
    asked for as they are (`-z`): in git's lines for people a path that holds a character outside
    ASCII, a quote or a backslash is written in quotes with escapes (#839's review, P2-3)."""
    files = set(git(repo, "ls-tree", "-r", "-z", "--name-only", tip).split("\0")) - {""}
    for cand in ("AppKata.md", "docs/AppKata.md"):
        if cand in files:
            return cand
    lower = {f.lower(): f for f in sorted(files, reverse=True)}
    for cand in ("appkata.md", "docs/appkata.md"):
        if cand in lower:
            return lower[cand]
    raise GitError("no AppKata.md in the repository root or docs/ folder")


def show(repo: str, commit: str, path: str) -> str:
    return git(repo, "show", f"{commit}:{path}")


def _history(repo: str, revs: list[str], paths: list[str]) -> tuple[dict[str, list[str]], dict[str, dict[str, list[str]]]]:
    """({commit: its parents} of the commits `git rev-list` gives for `revs`, {commit: {parent: the files, at or
    under `paths`, that the commit has otherwise than that parent}} of the commits that differ from a parent), both
    parents before children. A commit with no parent that has something at `paths` differs from "". A file one
    of the two doesn't have differs too.

    Two git runs, whatever the history holds: the commits, and then every commit compared with each of its
    parents in one `diff-tree`, which is given a line for each pair and answers each with the commit's name
    (`--always`), followed by what differs. The names are asked for as they are (`-z`): in git's lines for
    people a path that holds a character outside ASCII, a quote or a backslash is written in quotes with
    escapes, which is no file's name (#839's review, P2-3). Telling which merges bring nothing new ran git
    several times for each merge: a history of 1600 such merges, which anyone who can push makes without a key,
    held every sync for 40 seconds (CR1 #874).

    Of each file that differs git is asked for the kind of difference and the name alone (`--name-status`: a
    letter, and then the name, whatever it is), and its answer is read from one end to the other with one
    text kept for a name, however often it comes. The whole of git's line was asked for (the modes and the two
    objects' names, a hundred characters a file) and cut into all its parts at once: for a history in which
    every commit changes 65 files that was most of 1.3 GB at 39,001 commits (#945's review, U01-4)."""
    parents = {line.split()[0]: line.split()[1:]
               for line in git(repo, "rev-list", "--topo-order", "--reverse", "--parents", *revs, "--").splitlines() if line}
    if not parents:
        return {}, {}
    pairs = [(c, p) for c, above in parents.items() for p in above or [""]]
    out = git(repo, "--literal-pathspecs", "diff-tree", "--stdin", "--always", "--root", "-r", "--no-renames", "--name-status", "-z",
              "--", *paths, input="".join(f"{c} {p}".rstrip() + "\n" for c, p in pairs).encode())
    differs: dict[str, dict[str, list[str]]] = {}
    named: dict[str, str] = {}

    def fields():
        start = 0
        while start < len(out):
            end = out.find("\0", start)
            end = len(out) if end < 0 else end
            yield out[start:end]
            start = end + 1
    at, read = -1, fields()
    for one in read:
        if not one:
            continue
        if len(one) < 40:                   # the kind of difference (a letter), and after it the file's name
            name = next(read, None)
            if at < 0 or name is None:
                break
            c, p = pairs[at]
            differs.setdefault(c, {}).setdefault(p, []).append(named.setdefault(name, name))
        else:                               # the next pair's answer starts with its commit's name
            at += 1
            if at >= len(pairs) or one != pairs[at][0]:
                break
    else:
        if at == len(pairs) - 1:
            return parents, differs
    raise GitError("git's comparison of the Trust's commits couldn't be read")       # not one answer for each pair asked


def _changes(parents: dict[str, list[str]], differs: dict[str, list[str]], since: str = "") -> set[str] | None:
    """The commits of `parents` that changed what `differs` is about (R10.7.3): a commit of one parent, or
    none, that differs from it, and a merge that differs from a parent unless it brings nothing new. `parents`
    is a whole history, or the commits of `since..tip`. None when a merge's answer can't be told from those.

    A merge brings nothing new when what it has is what one of its parents has, and each other parent either
    has the same or brought no change of its own: every commit in that parent's history that changed
    anything is in the history of the first one too. Such a merge
    made no choice and wrote nothing: it has what its parent's line already had, checked commit by commit.

    Every other merge is a change: one whose content is another parent's change undone (the old file
    taken back over a veto), one that joins two changes, one that writes its own. #227's remedy counted
    every merge that differs from a parent, so the merge button's commit for work that never touched the
    file stopped a Trust whenever the work's branch was older than the file's last change (the owner's
    decision 1 on #839).

    One pass, parents before children, with no git run: each commit carries the set of the changes in its
    history, as the bits of a number, and a merge's question is whether one parent's set holds another's.
    A set is dropped once the last child of its commit has been seen.

    Of `since..tip` the pass has only the changes above `since`. What lies under `since` is in the history of
    every commit built on `since`, so a parent that is built on it has every change there that another parent
    could bring: the merge button's merge into a line that has `since`, for a branch however old, is told from
    these commits. A parent that isn't built on `since` has of that part what lies under the commits its
    history leaves `since..tip` at (`outside`): no less than another parent that leaves at no other commits
    and isn't built on `since` either. Anything else is not told (None)."""
    merges = [c for c, above in parents.items() if len(above) > 1 and c in differs]
    if not any(len(differs[c]) < len(parents[c]) for c in merges):
        return set(differs)             # no merge has what only some of its parents have: every one that differs chose or wrote
    children: dict[str, int] = {}
    for above in parents.values():
        for p in above:
            children[p] = children.get(p, 0) + 1
    changes: dict[str, None] = {}
    # of a commit's history, itself too: its changes among `parents` (bit n is the nth change), the commits outside
    # `parents` it comes to (bit n is the nth of `outside`), and whether `since` is in it
    under: dict[str, tuple[int, int, bool]] = {}
    outside: dict[str, int] = {}

    def has(p: str) -> tuple[int, int, bool]:
        if p in parents:
            return under[p]
        return (0, 0, True) if p == since else (0, 1 << outside.setdefault(p, len(outside)), False)

    def new_to(kept: tuple[int, int, bool], others: list[tuple[int, int, bool]]) -> bool | None:
        """Whether one of `others` has a change that `kept` hasn't; None when that isn't told."""
        if any(mine & ~kept[0] for mine, _, _ in others):
            return True
        if kept[2] or not any(on or out & ~kept[1] for _, out, on in others):
            return False
        return None
    for c, above in parents.items():
        of = {p: has(p) for p in above}
        mine, out, on = 0, 0, False
        for p in above:
            mine, out, on = mine | of[p][0], out | of[p][1], on or of[p][2]
        differ = differs.get(c, [])
        if differ and len(above) > 1 and len(differ) < len(above):
            # what it has is what the parents it doesn't differ from have: nothing new when one of those has every
            # change the differing ones brought
            told = [new_to(of[kept], [of[other] for other in differ]) for kept in above if kept not in differ]
            if False not in told and None in told:
                return None
            changed = False not in told
        else:
            changed = bool(differ)
        if changed:
            mine |= 1 << len(changes)
            changes[c] = None
        under[c] = (mine, out, on)
        for p in above:
            children[p] -= 1
            if not children[p]:
                under.pop(p, None)
    return set(changes)


def _state(repo: str, commit: str, paths: list[str]) -> list[str]:
    """What a commit has at each of `paths`, as git names it (a file's or a folder's object); nothing for a
    path it doesn't have. Two commits with the same answer have the same file and the same folder."""
    return sorted(entry for entry in git(repo, "ls-tree", "-z", commit, "--", *paths).split("\0") if entry)


class Owned:
    """The files AppKata uses of a Trust, as the commit `tip` has them, and each one's owners (R10.7, R10.7.3):
    its AppKata.md at `path`, and each key file of its keys folder (`key_files`, whose KeysOverLimit this
    passes on). `since` is the commit recorded for the version applied last, in the tip's history, "" for none.
    A key file that version had and the tip hasn't is one of the files too (`removed`): its owner is the commit
    that removed it, and somebody answers for that as for any change of a key file (R10.7.1).

    A file's owner is the commit that last changed it. It is found on the way down from the tip, through the
    commits that have the file as the tip has it: a commit that differs from each of its parents, and a merge
    that chose (`_changes`: one that joins two changes, one that keeps one parent's file over another's
    change, one that writes its own). A merge that brings nothing new is passed through, to the parents that
    have its file. Lines that each made the same change and were joined with no choice give several owners.
    Git's own answer for a path (`git log -1 -- path`) leaves out a merge whose file is one parent's and
    follows that parent alone, which hides a merge that takes the file back to an old state.

    An owner that is part of the version applied last isn't named: such a file passed when that version was
    applied (R10.7), so only the owners among the commits of `since..tip` are kept (`owners`). The way to them
    (`way`) and what each commit on it is built on (`built`) are worked out when asked, for a file whose owner
    doesn't pass by itself, and kept for the file asked about last alone: each is as large as the history, and
    a Trust has up to 65 files.

    It costs two git runs, or four, whatever the history holds (`_history`): four when a merge's answer can't
    be told from `since..tip` (`_changes`), and the whole history is read. Nothing here checks a signature."""

    def __init__(self, repo: str, tip: str, path: str, since: str = ""):
        self.repo, self.tip, self.path, self.since = repo, tip, path, since
        self.keys = key_files(repo, tip)
        has = {key for key, _ in self.keys}
        try:
            self.removed = [key for key, _ in key_files(repo, since) if key not in has] if since else []
        except KeysOverLimit:           # (no version is applied with such a folder)
            self.removed = []
        # the key files first: they are judged first (R10.7.4)
        self.files = sorted([*has, *self.removed]) + [path]
        self.owners: dict[str, list[str]] = {}          # a file's owners that aren't applied yet, the farthest from the tip first (`order`)
        self._pairs: list[tuple[str, str]] = []         # each (commit, parent) that differ in one of the files
        self._at: dict[str, tuple[int, ...]] = {}       # {file: which of `_pairs` differ in it}
        self._way: tuple[str, dict[str, list[str]]] = ("", {})      # (the file asked about last, its `way`)
        self._built: tuple[str, dict[str, int]] = ("", {})          # (the file asked about last, its `built`)
        revs = [f"{since}..{tip}" if since else tip]
        self.parents, differs = _history(repo, revs, [path, KEYS_FOLDER])
        self._applied: set[str] = set()                 # the applied version's commits, when the whole history was read
        self.order = self._order()
        if not self._find(differs, since):
            # a merge of `since..tip` has what a parent has whose history leaves out part of what lies under `since`,
            # and another parent's has more of that part: whether it chose is a question about the whole history
            self.parents, differs = _history(repo, [tip], [path, KEYS_FOLDER])
            todo = [since]
            while todo:
                c = todo.pop()
                if c not in self._applied:
                    self._applied.add(c)
                    todo.extend(self.parents.get(c, []))
            self.order = self._order()
            self._find(differs, "")

    def _order(self) -> dict[str, int]:
        """{commit: its place among the commits read}, the tip last: the order everything here that takes one commit
        before another goes by (a file's `owners`, `above`, Add trust's covering commits, what a tip is applied by). A commit's place is set by the most steps
        there are from the tip down to it, the more the earlier, and between two with the same number by their
        ids. So a commit comes after every commit it is built on, and the order is a function of the history
        alone. It was git's listing (`rev-list --topo-order`), in which the order of a merge's parents says
        which of two lines that meet at the merge is listed nearer the tip: 16 signatures that don't verify
        on one line were tried before an Authority's commit on the other, or after it, by that order, and the
        same tip was applied or halted (#945's review, B4-1). And of a file's owners on two such lines the
        first, which a halt names, was the one or the other (B4-2)."""
        steps: dict[str, int] = {}
        for c in reversed(self.parents):            # children before parents (git lists a parent before its children)
            mine = steps.setdefault(c, 0)
            for p in self.parents[c]:
                if p in self.parents and steps.get(p, -1) <= mine:
                    steps[p] = mine + 1
        return {c: n for n, c in enumerate(sorted(steps, key=lambda c: (-steps[c], c)))}

    def _find(self, differs: dict[str, dict[str, list[str]]], since: str) -> bool:
        """Fill `owners` from the commits read; False when a merge's answer can't be told from them.

        Files that differ at the same places have the same changes and the same owners, so they are told together,
        once (`_changes`), and nothing of one group is kept while the next is told. Each file had its own record
        of the places, and each group its changes, kept until the last file was done, with a way for every file:
        a history made for it (decision 5's, with each of 64 key files changed at places of its own) took 1.3 GB
        at 39,001 commits (#945's review, U01-4; the owner's decision 17: B). What is kept for a file is the
        numbers of the pairs that differ in it, one tuple for the files of a group."""
        pairs: list[tuple[str, str]] = []
        at: dict[str, list[int]] = {f: [] for f in self.files}
        for c, of in differs.items():
            for p, files in of.items():
                n = len(pairs)
                pairs.append((c, p))
                for f in files:
                    if f in at:
                        at[f].append(n)
        groups: dict[tuple[int, ...], list[str]] = {}
        for f in self.files:
            groups.setdefault(tuple(at.pop(f)), []).append(f)
        self._pairs, self._at, self._way, self._built = pairs, {}, ("", {}), ("", {})
        found: dict[str, list[str]] = {}
        for places, files in groups.items():
            mine = self._differs(places)
            changes = _changes(self.parents, mine, since)
            if changes is None:
                return False
            owners = self._down(mine, changes)[0]
            for f in files:
                found[f], self._at[f] = owners, places
        self.owners = {f: found[f] for f in self.files}
        return True

    def _differs(self, places: tuple[int, ...]) -> dict[str, list[str]]:
        """{commit: the parents it differs from} at those of `_pairs`."""
        mine: dict[str, list[str]] = {}
        for n in places:
            c, p = self._pairs[n]
            mine.setdefault(c, []).append(p)
        return mine

    def _down(self, mine: dict[str, list[str]], changes) -> tuple[list[str], dict[str, list[str]]]:
        """(the owners, the farthest from the tip first (`order`), the way to them) of a file that differs as `mine`
        says, from the tip down: `changes` holds the commits that changed it."""
        owners, ways, todo = [], {}, [self.tip]
        while todo:
            c = todo.pop()
            if c in ways or c not in self.parents or c in self._applied:        # seen, or of the applied version
                continue
            # an owner's way ends at it; any other commit has the file of the parents it doesn't differ from
            ways[c] = [] if c in changes else [p for p in self.parents[c] if p not in mine.get(c, ())]
            if c in changes:
                owners.append(c)
            todo.extend(ways[c])
        return sorted(owners, key=self.order.__getitem__), ways

    def way(self, f: str) -> dict[str, list[str]]:
        """{commit that has the file `f` as the tip has it: the parents that do too}, from the tip down to the
        file's owners. On that way a commit changed the file exactly when it is one of the owners, so it is told
        again from them, without `_changes`."""
        if self._way[0] != f:
            self._way = ("", {})            # (the last one goes before this one is made)
            self._way = (f, self._down(self._differs(self._at[f]), set(self.owners[f]))[1])
        return self._way[1]

    def above(self, f: str) -> list[str]:
        """The commits that have the file `f` as the tip has it and aren't its owners, the tip's side first
        (`order`): the ones that can vouch for it (R10.7.5)."""
        owners = set(self.owners[f])
        return sorted((c for c in self.way(f) if c not in owners), key=self.order.__getitem__, reverse=True)

    def built(self, f: str) -> dict[str, int]:
        """{commit that has `f` as the tip has it: the owners of `f` it is built on with no change to the file
        between}, an owner itself too: the ones a signature on the commit vouches for (R10.7.5), as the bits of a
        number, bit n for `owners[f][n]`. Worked out once for a file, in one pass up its ways, parents first:
        whoever asks of many commits pays for no walk each (#945's review, F1, B2-5 and FWC-1)."""
        if self._built[0] != f:
            self._built = ("", {})
            ways, bit = self.way(f), {c: 1 << n for n, c in enumerate(self.owners[f])}
            on: dict[str, int] = {}
            for c in self.parents:
                if c in ways:
                    on[c] = bit.get(c, 0)
                    for p in ways[c]:
                        on[c] |= on.get(p, 0)
            self._built = (f, on)
        return self._built[1]

    def start(self) -> str:
        """The commit to record for this version once it is applied (R10.7.2): the owner of the files, and for
        several owners the oldest commit that has all of them, and `since`, in its history: the merge that
        joined them. When several commits joined them, none before another, it is the oldest that has all of
        those, and so on up: one commit, whatever the order of any merge's parents, and the tip at the latest.

        It is moved only by a rewrite of the history the files' changes are in. Recorded at the tip, any commit
        at all, about anything, a Trust was "rewritten" for good once that commit's author amended it and
        pushed again (#839's review, B2-2). The files of that commit are the tip's, or it is the tip."""
        want = list(dict.fromkeys(c for f in self.files for c in self.owners[f]))
        if not want:
            return self.since or self.tip
        if self.since:
            want.append(self.since)
        while len(want) > 1:
            bit, every = {c: 1 << n for n, c in enumerate(want)}, (1 << len(want)) - 1
            has: dict[str, int] = {}            # which of `want` a commit has in its history, itself too (parents come first)
            oldest = []
            for c, above in self.parents.items():
                has[c] = bit.get(c, 0)
                for p in above:
                    has[c] |= has.get(p, bit.get(p, 0))         # (`since` is a parent outside `since..tip`)
                if has[c] == every and not any(has.get(p) == every for p in above):
                    oldest.append(c)
            want = oldest or [self.tip]
        start = want[0]
        if start != self.tip:
            try:
                same = key_files(self.repo, start) == self.keys and _state(self.repo, start, [self.path]) == _state(self.repo, self.tip, [self.path])
            except GitError:
                same = False
            if not same:
                return self.tip
        return start


def is_ancestor(repo: str, a: str, b: str) -> bool:
    return _run(["git", "-C", repo, "merge-base", "--is-ancestor", a, b], "git merge-base", GIT_TIMEOUT, env=git_env(),
                **git_session()).returncode == 0


# ---------------------------------------------------------------- signatures
@dataclass
class Signer:
    kind: str                 # "ssh" | "gpg"
    fingerprint: str          # "SHA256:…" or 40 hex digits
    key: str = ""             # SSH key line / armored OpenPGP key (when known)
    name: str = ""
    email: str = ""


@dataclass
class Check:
    commit: str
    status: str               # "good" | "unsigned" | "bad" | "nokey"
    signer: Signer | None = None
    author: str = ""
    author_email: str = ""
    date: str = ""
    reason: str = ""


def _split_commit(raw: bytes) -> tuple[bytes, str]:
    """(signed payload, signature) — git signs the commit object minus its gpgsig header."""
    lines = raw.split(b"\n")
    out, sig, i, in_headers = [], [], 0, True
    while i < len(lines):
        line = lines[i]
        if in_headers and line == b"":
            in_headers = False
        if in_headers and (line.startswith(b"gpgsig ") or line.startswith(b"gpgsig-sha256 ")):
            sig.append(line.split(b" ", 1)[1])
            i += 1
            while i < len(lines) and lines[i].startswith(b" "):
                sig.append(lines[i][1:])
                i += 1
            continue
        out.append(line)
        i += 1
    return b"\n".join(out), b"\n".join(sig).decode("utf-8", "replace")


def check_commit(repo: str, commit: str, gpg_keys: list[str] | None = None) -> Check:
    """Check one commit's signature. SSH: any valid signature identifies its key. OpenPGP: only
    keys in gpg_keys can be checked (others report 'nokey' with the issuer fingerprint)."""
    raw = _run(["git", "-C", repo, "cat-file", "commit", commit], "git cat-file", GIT_TIMEOUT, check=True, env=git_env(),
               **git_session()).stdout
    meta = git(repo, "log", "-1", "--format=%an%x00%ae%x00%cI", commit).strip().split("\x00")
    base = dict(commit=commit, author=meta[0], author_email=meta[1] if len(meta) > 1 else "",
                date=meta[2] if len(meta) > 2 else "")
    payload, sig = _split_commit(raw)
    if not sig:
        return Check(status="unsigned", **base)
    if sshsig.ARMOR_BEGIN in sig:
        # A signature that can't be read is a bad one like any that doesn't match (R10.8). sshsig says
        # so with an SshSigError; any other error of the kinds parsing raises is taken the same way,
        # since the bytes are their writer's choice and an error passed on from here ended the Sync
        # of every Trust and app (CR1 #229).
        try:
            blob = sshsig.verify(sig, payload, "git")
        except (ValueError, struct.error) as e:
            try:
                blob = sshsig.signer_blob(sig)
                signer = Signer("ssh", sshsig.fingerprint(blob), sshsig.key_line(blob))
            except (ValueError, struct.error):
                signer = None
            reason = str(e) if isinstance(e, sshsig.SshSigError) else sshsig.UNREADABLE
            return Check(status="bad", signer=signer, reason=reason, **base)
        return Check(status="good", signer=Signer("ssh", sshsig.fingerprint(blob), sshsig.key_line(blob),
                                                   meta[0], base["author_email"]), **base)
    if "BEGIN PGP SIGNATURE" in sig:
        return _check_gpg(repo, commit, gpg_keys or [], base)
    return Check(status="bad", reason="signature must be SSH or OpenPGP", **base)     # an X.509 one, say (R10.8)


def gpg_program() -> str:
    """gpg on the user's PATH, else Git for Windows' own (R15.15): always a file by its absolute path, or "".

    The program that says whether a Trust's signatures are good is never one found in the current folder.
    `shutil.which("gpg")` looked there: on Windows first of all, whatever the PATH, and anywhere for a PATH
    with an empty or relative entry; and `windows.git_gpg` gave `usr\\bin\\gpg.exe` under the current folder
    when git printed nothing. A `gpg.exe` in the folder AppKata was started in (a Downloads folder, from a
    terminal) then verified every OpenPGP signature (#1042's review, P1-C211). So the PATH is walked here, its
    absolute entries alone, in its order: the PATH the program is then started with (platform.child_env)."""
    found = program_on_the_path("gpg")
    if not found and os.name == "nt":
        from .windows import git_gpg
        found = git_gpg()
    return found if os.path.isabs(found) else ""


def program_on_the_path(name: str) -> str:
    """The first file of that name a user may run in the folders the user's PATH names by an absolute path, or
    "". An empty entry, `.` and any other relative one are the current folder's and are passed over, and the
    current folder is searched only where the PATH names it so."""
    users = {key.upper(): value for key, value in child_env().items()}             # (Windows' own names are `Path` and the like)
    ends = [e for e in users.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if e] if os.name == "nt" else [""]
    for folder in users.get("PATH", "").split(os.pathsep):
        if not os.path.isabs(folder):
            continue
        for end in ends:
            found = os.path.join(folder, name + end)
            if os.path.isfile(found) and os.access(found, os.X_OK):
                return found
    return ""


def _gpg(gpg: str, home: str, *args: str, input: bytes = b"") -> subprocess.CompletedProcess:
    """gpg in a home of AppKata's own, and without starting an agent there. Every gpg run here goes
    through this or is git's own under the same GNUPGHOME: one that ran without a home read a Trust's
    key under the user's gpg.conf, and made the user's ~/.gnupg where there was none (CR1 #625).
    A run that takes longer than GPG_TIMEOUT is a GitError, which ends that Trust's check."""
    return _run([gpg, "--batch", "--quiet", "--no-autostart", *args], "gpg", GPG_TIMEOUT, input=input,
                env={**child_env(), "GNUPGHOME": home})


# In a stored key: what follows is not the Authority's key but the key of a designated revoker that revoked it
# (R10.7.4). gpg reads neither this line nor anything else outside the armor, so a stored key is still a key file.
REVOKER = "\nIts designated revoker's key, whose revocation of it was verified:\n"
EXPIRED = "the signing key has expired"     # a bad signature's reason that a newer copy of the key can clear (R10.7.4)


def _check_gpg(repo: str, commit: str, keys: list[str], base: dict) -> Check:
    gpg = gpg_program()
    if not gpg:
        return Check(status="nokey", reason="gpg isn't installed", **base)
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        env = {"GNUPGHOME": home}
        revoked = []                    # the keys a designated revoker revoked, each with that revoker's key (REVOKER)
        for k in keys:
            own, *revokers = k.split(REVOKER)
            _gpg(gpg, home, "--import", input=own.encode())
            if revokers:
                revoked.append((own, revokers))
        out = _run(["git", "-C", repo, "-c", f"gpg.program={gpg}", "verify-commit", "--raw", commit], "git verify-commit", GPG_TIMEOUT,
                   env=git_env(env), **git_session()).stderr.decode("utf-8", "replace")   # gpg status lines
        status = git(repo, "-c", f"gpg.program={gpg}", "log", "-1", "--format=%G?%x00%GF%x00%GP%x00%GS", commit, env=env).strip().split("\x00")
        code = status[0]
        fpr = (status[2] if len(status) > 2 and status[2] else status[1] if len(status) > 1 else "").upper()
        if not fpr:
            m = re.search(r"ERRSIG \S+ \S+ \S+ \S+ \S+ \S+ ([0-9A-F]{40})", out) or \
                re.search(r"(?:VALIDSIG|NO_PUBKEY) ([0-9A-F]{16,40})", out)
            fpr = m.group(1) if m else ""
        signer_uid = status[3] if len(status) > 3 else ""
        name, email = _uid(signer_uid)
        signer = Signer("gpg", fpr, "", name or base["author"], email or base["author_email"]) if fpr else None
        if code in ("G", "U"):
            # A key that its designated revoker revoked is one gpg knows as revoked only beside the revoker's key.
            # So the commit is checked once more for each such key, in a home that holds that key and its
            # revoker's and nothing else (R10.7.4): there the revoker's key meets no other key AppKata keeps.
            for own, revokers in revoked:
                if _status_in(repo, commit, gpg, [own, *revokers]) == "R":
                    return Check(status="bad", signer=signer, reason="the signing key was revoked", **base)
            return Check(status="good", signer=signer, **base)
        if code == "E":
            return Check(status="nokey", signer=signer, reason="the signing key isn't known", **base)
        if code == "Y":
            return Check(status="bad", signer=signer, reason=EXPIRED, **base)
        if code == "X":
            # the signature's own end date has passed (its signer gave it one), with a key that is in
            # its dates: no copy of the key changes that. It had the expired key's reason, so each
            # Sync asked the key server for an Authority's key because of it (#839's review, B1-6)
            return Check(status="bad", signer=signer, reason="the signature has expired", **base)
        if code == "R":
            return Check(status="bad", signer=signer, reason="the signing key was revoked", **base)
        return Check(status="bad", signer=signer, reason="the signature doesn't match", **base)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _status_in(repo: str, commit: str, gpg: str, keys: list[str]) -> str:
    """git's one letter for a commit's signature (%G?), checked in a gpg home made for it that holds `keys`."""
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        for k in keys:
            _gpg(gpg, home, "--import", input=k.encode())
        return git(repo, "-c", f"gpg.program={gpg}", "log", "-1", "--format=%G?", commit, env={"GNUPGHOME": home},
                   timeout=GPG_TIMEOUT).strip()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _uid(uid: str) -> tuple[str, str]:
    m = re.match(r"^(.*?)\s*<([^>]+)>", uid or "")
    return (m.group(1), m.group(2)) if m else (uid or "", "")


def _main_keys(listing: bytes) -> list[str]:
    """The fingerprints of the main keys in one of gpg's --with-colons listings: for each `pub:` record
    the first `fpr:` record after it, before its first subkey's or the next key's.

    gpg writes other records between the two: a key that names a designated revoker has an `rvk:`
    line for each. The fingerprint was taken only from the line straight after `pub:`, so such a key
    was in no list: its signature's key "couldn't be found" at Add trust, and as an Authority's it
    took in no published copy, a revocation neither (#839's review, B3-2). This is the only place
    one of gpg's listings is read; a signature's signer comes from git's own fields."""
    mains, of_main = [], False
    for line in listing.decode("utf-8", "replace").splitlines():
        record = line.split(":")
        if record[0] in ("pub", "sub", "sec", "ssb"):
            of_main = record[0] == "pub"
        elif record[0] == "fpr" and of_main and len(record) > 9:
            mains.append(record[9].upper())
            of_main = False
    return mains


# The most keys `_one_key` names in one `gpg --delete-keys` run. A command line holds only so much: Windows'
# is 32,767 characters, and a fingerprint with its space is 41, so 500 of them are 20,500 and leave room for
# the program's path and its options. The tests set it lower to reach a second run (#839's review, B4-1).
_DELETE_RUN = 500


def _one_key(gpg: str, want: str, copy: str, packets: bytes = b"") -> str:
    """The key with the main fingerprint `want` out of one armored block, alone; "" when it isn't in it.
    `packets` are more of the same home's reading: keys as gpg exports them without armor."""
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        for given in (copy.encode(), packets):
            if given:
                _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=given)
        mains = _main_keys(_gpg(gpg, home, "--with-colons", "--list-keys").stdout)
        if want not in mains:
            return ""
        # The others go in as few runs as a command line holds (_DELETE_RUN), not in a run each: a file may
        # hold thousands of small keys within the folder's limits (#839's review, P3-1).
        others = [other for other in mains if other != want]
        for at in range(0, len(others), _DELETE_RUN):
            if _gpg(gpg, home, "--yes", "--delete-keys", *others[at:at + _DELETE_RUN]).returncode != 0:
                return ""
        # export-clean, not export-minimal: minimal leaves an expired subkey out whole, and with it the
        # end date its owner gave it (see gpg_key_of)
        out = _gpg(gpg, home, "--armor", "--export-options", "export-clean", "--export")
        return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else ""
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _packets(data: bytes) -> list[tuple[int, int, int, int]] | None:
    """(tag, where it starts, the length of its header, the length of its body) of each OpenPGP packet in
    `data`, one after another; None when they aren't laid out as gpg writes them. Every packet says its
    own length (RFC 4880, 4.2)."""
    out, at, end = [], 0, len(data)
    while at < end:
        first = data[at]
        if not first & 0x80 or at + 1 >= end:
            return None
        if first & 0x40:                                  # the new format: the length in 1, 2 or 5 bytes
            tag, one = first & 0x3F, data[at + 1]
            if one < 192:
                head, size = 2, one
            elif one < 224 and at + 2 < end:
                head, size = 3, ((one - 192) << 8) + data[at + 2] + 192
            elif one == 255 and at + 6 <= end:
                head, size = 6, int.from_bytes(data[at + 2:at + 6], "big")
            else:                                         # a length given in parts: no key packet has one
                return None
        else:                                             # the old format: the length in 1, 2 or 4 bytes
            tag, width = (first >> 2) & 0xF, 1 << (first & 3)
            if width == 8 or at + 1 + width > end:        # no length at all
                return None
            head, size = 1 + width, int.from_bytes(data[at + 1:at + 1 + width], "big")
        if at + head + size > end:                        # cut short
            return None
        out.append((tag, at, head, size))
        at += head + size
    return out


def _fingerprint(body: bytes) -> str:
    """The fingerprint of the key in a key packet's body, upper case; "" for a version whose fingerprint isn't
    made here (4 and 5 are)."""
    size = len(body)
    return (hashlib.sha1(b"\x99" + size.to_bytes(2, "big") + body).hexdigest() if body[:1] == b"\x04" and size < 65536 else
            hashlib.sha256(b"\x9a" + size.to_bytes(4, "big") + body).hexdigest() if body[:1] == b"\x05" else "").upper()


def _key_blocks(packets: bytes) -> dict[str, bytes]:
    """{main key's fingerprint: that key's packets} of keys as gpg exports them without armor, one
    after another; {} when they aren't laid out as gpg writes keys. A key starts at a public-key
    packet (tag 6) and runs to the next one.
    A key of a version whose fingerprint isn't made here (4 and 5 are) is left out."""
    blocks: dict[str, bytes] = {}
    start, fpr = 0, ""
    listed = _packets(packets)
    if listed is None or (listed and listed[0][0] != 6):          # not gpg's layout, or something before the first key
        return {}
    for tag, at, head, size in listed:
        if tag == 6:
            if fpr:
                blocks[fpr] = packets[start:at]
            start, fpr = at, _fingerprint(packets[at + head:at + head + size])
    if fpr:
        blocks[fpr] = packets[start:]
    return blocks


_ARMORED = re.compile(r"^-----BEGIN PGP PUBLIC KEY BLOCK-----\r?\n(.*?)^-----END PGP PUBLIC KEY BLOCK-----[ \t]*\r?\n?", re.S | re.M)
KEY_REVOCATION = 0x20           # the class of the signature a key is revoked with (RFC 4880, 5.2.1)


def _unarmored(block: str) -> bytes:
    """The packets inside one armored block: its lines after the headers' empty line, up to the checksum's."""
    import base64
    import binascii
    _, _, body = block.replace("\r\n", "\n").partition("\n\n")
    lines = [line.strip() for line in body.splitlines()]
    try:
        return base64.b64decode("".join(line for line in lines if line and not line.startswith(("=", "-"))), validate=True)
    except (binascii.Error, ValueError):
        return b""


def _is_revocation(data: bytes, packet: tuple[int, int, int, int]) -> bool:
    tag, at, head, size = packet
    body = data[at + head:at + head + size]
    return tag == 2 and len(body) > 2 and ((body[0] in (4, 5, 6) and body[1] == KEY_REVOCATION) or
                                           (body[0] == 3 and body[2] == KEY_REVOCATION))


def revocation_blocks(copies: list[str]) -> list[str]:
    """The armored blocks in `copies` that hold a key's revocation and no key: key revocation signatures alone,
    which is the certificate gpg makes with a key (`gpg --gen-revoke`, and the file in `openpgp-revocs.d`
    without its colon). Such a block doesn't say whose key it revokes. Any other block holds a key (what
    `gpg --desig-revoke` writes is one: the revoked key, cut down), or isn't one gpg wrote.

    A published revocation was read only as part of the revoked key's export: its owner's certificate, the
    thing gpg hands them for the day the key is lost, is a block gpg can't import by itself, so it was
    never applied and the revoked key went on verifying (#839's review, B3-1; the owner's decision 8.1)."""
    out = []
    for copy in copies:
        for m in _ARMORED.finditer(copy or ""):
            data = _unarmored(m.group(0))
            listed = _packets(data) if data else None
            if listed and all(_is_revocation(data, packet) for packet in listed):
                out.append(m.group(0))
    return out


def _has_revocation(key: str) -> bool:
    """Whether an armored key carries a key revocation signature, its owner's or anybody's (not checked here)."""
    for m in _ARMORED.finditer(key or ""):
        data = _unarmored(m.group(0))
        if any(_is_revocation(data, packet) for packet in _packets(data) or []):
            return True
    return False


def _key_state(gpg: str, want: str, keys: list[str]) -> tuple[str, list[str], list[str]]:
    """(gpg's validity letter for the main key `want`, the fingerprints of its designated revokers, the main keys
    there are) in a home made for it that holds `keys`; the letter is "r" for a revoked key, "" when the key isn't there."""
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        for k in keys:
            _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=k.encode())
        listing = _gpg(gpg, home, "--with-colons", "--list-keys").stdout.decode("utf-8", "replace")
    finally:
        shutil.rmtree(home, ignore_errors=True)
    state, revokers, mains = "", [], []
    validity, named, of_main = "", [], False
    for line in listing.splitlines():
        record = line.split(":")
        if record[0] in ("pub", "sub", "sec", "ssb"):
            of_main = record[0] == "pub"
            if of_main:
                validity, named = (record[1] if len(record) > 1 else "") or "-", []
        elif record[0] == "rvk" and of_main and len(record) > 9:
            named.append(record[9].upper())
        elif record[0] == "fpr" and of_main and len(record) > 9:
            mains.append(record[9].upper())
            if record[9].upper() == want:
                state, revokers = validity, named
            of_main = False
    return state, revokers, mains


def _with_revocations(gpg: str, want: str, own: str, blocks: list[str]) -> str:
    """The key `own` (main key `want`) with what the revocation `blocks` add to it, in a home that holds only
    that key: gpg takes a revocation certificate in only beside the key it is for, and checks its owner's
    with that key. `own` as it was when nothing is added or anything else got in."""
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=own.encode())
        if _main_keys(_gpg(gpg, home, "--with-colons", "--list-keys").stdout) != [want]:
            return own
        for block in blocks:
            _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=block.encode())
        if _main_keys(_gpg(gpg, home, "--with-colons", "--list-keys").stdout) != [want]:
            return own
        out = _gpg(gpg, home, "--armor", "--export-options", "export-clean", "--export")
        return out.stdout.decode("utf-8", "replace") if out.returncode == 0 and out.stdout else own
    finally:
        shutil.rmtree(home, ignore_errors=True)


def revocations_taken(keys: dict[str, str], published: list[str]) -> dict[str, str]:
    """What the published files add to the stored OpenPGP keys `keys` ({main key's fingerprint, upper case: the
    stored key}) beyond a copy of the key itself, which `gpg_keys_of` reads: the stored keys that change.

    1. A revocation published by itself (`revocation_blocks`) is added to the key it is for (R10.7.4).
    2. A key that carries a revocation gpg doesn't count is looked at once more: when the key names a designated
       revoker, and that revoker's key is another of `keys` or in the published files, the two are put in a
       home of their own, and if gpg there knows the key as revoked the revoker's key is kept behind the stored
       key (REVOKER), so every later check of that key's signatures has it (`_check_gpg`). A designated
       revoker's revocation counted only where the revoker's key happened to be in the keyring that checked a
       commit: for a revoker who is an Authority of the same Trust (#839's review, round 3; decision 8.2).
    Nothing here is ever taken away again: a key stays revoked whatever the folder holds later."""
    gpg, out = gpg_program(), {}
    if not gpg:
        return out
    blocks = revocation_blocks(published)
    for fpr, stored in keys.items():
        own, *revokers = stored.split(REVOKER)
        if blocks and own:
            own = _with_revocations(gpg, fpr, own, blocks)
        if not revokers and _has_revocation(own):
            state, named, _ = _key_state(gpg, fpr, [own])
            if state != "r" and named:
                found = {n: keys[n].split(REVOKER)[0] for n in named if n != fpr and keys.get(n)}
                missing = {n for n in named if n != fpr and n not in found}
                for n, parts in (gpg_keys_of(missing, published) if missing else {}).items():
                    found[n] = gpg_key_of(n, [], parts)
                for n in named:
                    # the revoker's key alone, then the key: nothing else is in that home
                    if found.get(n) and _key_state(gpg, fpr, [found[n], own])[0] == "r":
                        revokers = [found[n]]
                        break
        new = REVOKER.join([own, *revokers])
        if new != stored:
            out[fpr] = new
    return out


def taken_in(stored: str, fingerprint: str, copies: list[str], parts: list[str | bytes] = ()) -> str:
    """A stored key with what `copies` and `parts` say of the same key added (`gpg_key_of`); what is kept behind
    it (REVOKER) stays behind it. "" when there is no such key at all."""
    own, *revokers = (stored or "").split(REVOKER)
    merged = gpg_key_of(fingerprint, [own, *copies], parts)
    return REVOKER.join([merged, *revokers]) if merged else ""


def gpg_keys_of(fingerprints: set[str], copies: list[str]) -> dict[str, list[str | bytes]]:
    """For each of `fingerprints` (main keys', upper case) that the armored `copies` hold: that key
    alone, out of each copy that holds it, once for each form it has there. These are `gpg_key_of`'s
    `parts`: what a Trust's published files say of each of its Authorities' keys.

    A copy is read once, in a home of its own, for however many keys are looked for in it: it is
    imported, its main keys listed, and when one of them is looked for, everything exported and cut
    into its keys here (`_key_blocks`), by the lengths gpg wrote. Each key found is then one
    Authority's alone, known by its own main key's fingerprint, made here from that key's packet,
    so a key that only names another's main key as its subkey is never taken for it. Round 1 read
    a file once to learn which Authorities' keys it held, and then gave it whole to `gpg_key_of`
    for each of them: a file with every Authority's key, which anyone who can push can make of
    public keys, still cost a full pass (six gpg runs) for each Authority, at every Sync (#839's
    review, B1-1). A key the cut doesn't give (its version's fingerprint isn't made here) is taken
    out the long way, by `_one_key`."""
    gpg, out = gpg_program(), {}
    for copy in copies if gpg else []:
        if not copy:
            continue
        home = tempfile.mkdtemp(prefix="appkata-gpg-")
        try:
            os.chmod(home, 0o700)
            _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=copy.encode())
            held = fingerprints & set(_main_keys(_gpg(gpg, home, "--with-colons", "--list-keys").stdout))
            if not held:
                continue
            export = _gpg(gpg, home, "--export-options", "export-clean", "--export")
            blocks = _key_blocks(export.stdout) if export.returncode == 0 else {}
        finally:
            shutil.rmtree(home, ignore_errors=True)
        for fpr in sorted(held):
            part = blocks.get(fpr) or _one_key(gpg, fpr, copy)
            if part and part not in out.setdefault(fpr, []):
                out[fpr].append(part)
    return out


def gpg_key_of(fingerprint: str, copies: list[str], parts: list[str | bytes] = ()) -> str:
    """The one OpenPGP key whose main key has `fingerprint`, armored, holding everything the armored
    `copies` say of it; "" when none of them holds that key (or gpg isn't there). `parts` are more
    of what is said of it: the key alone already, as `gpg_keys_of` gives it.

    This is how a stored key takes in a newer copy (R10.7.4), and how one key is taken out of a file
    that holds several. gpg does the merging, in homes made for it: it takes a later expiry date, a
    new subkey or a revocation only with the main key's own signature on it, so a copy from anywhere
    can add only what the key's owner wrote, and adding never takes away: an older copy doesn't undo a
    revocation. Other people's signatures on the key are left out, so the key stays small whoever
    hung what on a published copy: `import-minimal` drops them coming in, and `export-clean` going
    out, in a home that holds no key of theirs to check them with.

    A subkey is kept with what its owner last said of it, an end date that has passed too. The export
    was `export-minimal`, which leaves an expired subkey out whole: a signing subkey its owner had
    retired by a date in the past stayed valid in the stored copy, one that reached its date was "a
    key that couldn't be found", and an older published copy brought it back with no date at all
    (#839's review, P1-1 and P1-2).

    Each copy is read in a home of its own, and every other key in it deleted before the export, so
    only that key's packets ever meet. Asking gpg for the fingerprint isn't enough: it exports any key
    that has it among its *subkeys* too, and anybody can make a key of their own that names someone's
    main key as its subkey; with such a key already in a home, gpg refuses to import the real one."""
    gpg, want = gpg_program(), fingerprint.upper()
    if not gpg or not want:
        return ""
    alone = [part for part in (_one_key(gpg, want, copy) for copy in copies if copy) if part]
    texts = alone + [part for part in parts if isinstance(part, str)]
    packets = b"".join(part for part in parts if isinstance(part, bytes))
    return _one_key(gpg, want, "".join(texts), packets) if len(texts) > 1 or packets else "".join(texts)


def key_files(repo: str, commit: str) -> list[tuple[str, str]]:
    """(path, git's name for its content) of each key file a Trust publishes in .appkata/keys/, as that commit
    has them (R10.7.1): the files named *.asc or *.pub, in the folder or below it, in the order of their paths.
    `.gpg` was read by name too, though a file of that name is a binary key, which was then dropped by the
    check for armor: the name is no longer one a key is published under (CR1 #262).

    The folder has limits, since gpg parses every file of it: KEY_FILES such files, none of more than
    KEY_FILE_BYTES, and KEY_BYTES of them in all. Every file was read whole, whatever its size and however many
    there were (#839's review, P1-5, B1-1). A file's size is asked before it is read; in a clone made without
    its files git still fetches the file to say it, once, into the clone.

    A folder over one of those limits is read not at all: a KeysOverLimit, and the Trust halts while its tip
    has it (`judge`). The limits used to take the first files in the order of their paths and leave the rest
    unread with a line in the log, so files named to sort first hid the one that held an Authority's
    revocation, and the revoked key's changes were applied (#839's review, B2-1a). No part of the folder can
    stand for all of it: which part is read would be its writer's choice."""
    def over(what: str) -> KeysOverLimit:
        return KeysOverLimit(f"The keys folder (.appkata/keys/) is over its limits at {commit[:7]}: {what}")
    # The files as git has them, each "<mode> <type> <object>\t<path>" and ended by a NUL (`-z`): in its lines
    # for people git writes a path that holds a character outside ASCII, a quote or a backslash in quotes
    # with escapes, which ends in no `.asc`, so a key file of such a name was never read (#839's review,
    # P2-3). A file is then asked for by its object, so no name is ever part of what git is told.
    files = []
    for entry in git(repo, "ls-tree", "-r", "-z", commit, "--", KEYS_FOLDER + "/").split("\0"):
        about, _, path = entry.partition("\t")
        if about.split()[1:2] == ["blob"] and path.endswith((".asc", ".pub")):
            files.append((path, about.split()[2]))
    if len(files) > KEY_FILES:
        raise over(f"it has {len(files)} key files (at most {KEY_FILES})")
    sizes = git(repo, "cat-file", "--batch-check=%(objectsize)", check=False,
                input="".join(f"{blob}\n" for _, blob in files).encode()).splitlines() if files else []
    # A file git doesn't give (its answer is "<object> missing", or an error: an object the clone hasn't
    # got and couldn't fetch) ends the read like a limit does: it was left out, whatever it held (B2-1a's class).
    if len(sizes) != len(files) or not all(size.isdigit() for size in sizes):
        raise GitError("a key file in .appkata/keys/ couldn't be read")
    largest = max((int(size) for size in sizes), default=0)
    if largest > KEY_FILE_BYTES:
        raise over(f"one of its key files has {largest} bytes (at most {KEY_FILE_BYTES})")
    if sum(int(size) for size in sizes) > KEY_BYTES:
        raise over(f"its key files have {sum(int(size) for size in sizes)} bytes in all (at most {KEY_BYTES})")
    return sorted(files)


def repo_gpg_keys(repo: str, commit: str, only: list[str] | None = None) -> list[str]:
    """The armored keys a Trust publishes in .appkata/keys/, as that commit has them (`key_files`, with its
    limits): of every key file, or of those at the paths `only`. At a sync `only` are the key files that have
    passed (R10.7.1): a key is never taken from a file no Authority stands behind."""
    out = [git(repo, "cat-file", "blob", blob) for path, blob in key_files(repo, commit) if only is None or path in only]
    return [k for k in out if "BEGIN PGP PUBLIC KEY" in k]


# ---------------------------------------------------------------- following a Trust's history
@dataclass
class Authority:
    kind: str
    fingerprint: str
    key: str = ""
    enabled: bool = True
    pending: bool = False      # a new signer the user hasn't approved: still unknown (R7.6.6)


def same_key(kind: str, fingerprint: str) -> str:
    """What two keys of one kind are compared by: an OpenPGP fingerprint is hex digits, the same key in either
    case, and is compared in capitals; an SSH one is `SHA256:` and base64, where a capital and a small letter
    are different digits, and is compared as it is. Every fingerprint was put in capitals, so two SSH keys
    whose fingerprints differ only in case were one Authority (CR1 #876)."""
    return fingerprint.upper() if kind == "gpg" else fingerprint


@dataclass
class Advance:
    """What judging a Trust's tip came to (R10.7, R10.8)."""
    verified: str                     # the commit recorded for the version to use: the tip's when it is applied, else as it was
    checks: list[Check] = field(default_factory=list)
    stopped: Check | None = None      # the commit the Trust halts at: the owner of `file` that didn't pass
    problem: str = ""                 # "" | "unsigned" | "unknown-signer" | "no-key" | "disabled" | "bad" | "keys" | "rewritten"
    detail: str = ""                  # for "keys": the limit the tip's keys folder is over
    # the checks of the commits the tip's files passed by, owners and commits that vouched, when the tip is applied
    applied: list[Check] = field(default_factory=list)
    file: str = ""                    # the file that didn't pass
    passed: list[str] = field(default_factory=list)       # the key files that passed: what a key may be looked for in
    waiting: int = 0                  # how many owners that didn't pass are signed by the key `stopped` is signed by
    # the fingerprint of an enabled OpenPGP Authority whose key, past its date, signed a commit that would vouch for
    # `file`: a newer copy of that key may let the file pass (R10.7.4), as it may for an owner the key signed
    renew: str = ""
    # a commit built on `stopped` whose signature names an enabled Authority's key and doesn't verify, the tip's side
    # first: what stands in the way of a file that would pass by it (R10.7.5, R10.8)
    vouching: Check | None = None


# How many signatures that name an Authority's key and don't verify are tried for one file before no more
# commits are asked to vouch for it (R10.7.5). Each is a gpg run or a signature checked in Python, and whoever
# can push writes as many commits with such a signature as they like, with no key.
VOUCH_TRIES = 16


def _subpackets(area: bytes) -> list[tuple[int, bytes]]:
    """(type, content) of each subpacket of an OpenPGP signature (RFC 4880, 5.2.3.1); what can't be read ends it."""
    out, at = [], 0
    while at < len(area):
        one = area[at]
        if one < 192:
            size, at = one, at + 1
        elif one < 255 and at + 1 < len(area):
            size, at = ((one - 192) << 8) + area[at + 1] + 192, at + 2
        elif one == 255 and at + 5 <= len(area):
            size, at = int.from_bytes(area[at + 1:at + 5], "big"), at + 5
        else:
            break
        if size < 1 or at + size > len(area):
            break
        out.append((area[at] & 0x7F, area[at + 1:at + size]))
        at += size
    return out


def signature_names(sig: str) -> tuple[str, str]:
    """(kind, the key a commit's signature says it was made with) without checking it: ("ssh", the fingerprint
    of the key it carries), ("gpg", the fingerprint its issuer subpacket names, or the 16 digits of a key ID
    when it names only that), ("", "") for anything else. This only chooses which commits are worth a check
    (`judge`): what it returns proves nothing."""
    try:
        if sshsig.ARMOR_BEGIN in sig:
            return "ssh", sshsig.fingerprint(sshsig.signer_blob(sig))
        m = re.search(r"-----BEGIN PGP SIGNATURE-----.*?-----END PGP SIGNATURE-----", sig, re.S)
        data = _unarmored(m.group(0)) if m else b""
        for tag, at, head, size in _packets(data) or []:
            body = data[at + head:at + head + size]
            if tag != 2:
                continue
            if body[:1] == b"\x03" and len(body) >= 15:
                return "gpg", body[7:15].hex().upper()
            if body[:1] == b"\x04" and len(body) >= 8:
                hashed = int.from_bytes(body[4:6], "big")
                unhashed = int.from_bytes(body[6 + hashed:8 + hashed], "big")
                named = ""
                for kind, content in _subpackets(body[6:6 + hashed]) + _subpackets(body[8 + hashed:8 + hashed + unhashed]):
                    if kind == 33 and len(content) > 1:
                        return "gpg", content[1:].hex().upper()
                    if kind == 16 and len(content) == 8:
                        named = named or content.hex().upper()
                return ("gpg", named) if named else ("", "")
    except (ValueError, struct.error, IndexError):
        pass
    return "", ""


def key_fingerprints(key: str) -> set[str]:
    """The fingerprints of the main key and the subkeys in an armored OpenPGP key, read from its packets with no
    gpg run: what a signature made with that key may name (`signature_names`)."""
    out = set()
    for m in _ARMORED.finditer(key or ""):
        data = _unarmored(m.group(0))
        for tag, at, head, size in _packets(data) or []:
            if tag in (6, 14):
                out.add(_fingerprint(data[at + head:at + head + size]))
    return out - {""}


def signatures(repo: str, commits: list[str]) -> dict[str, str]:
    """{commit: its signature, "" for none} of `commits`, read in one git run however many they are."""
    if not commits:
        return {}
    out = _run(["git", "-C", repo, "cat-file", "--batch"], "git cat-file", GIT_TIMEOUT, input="".join(f"{c}\n" for c in commits).encode(),
               env=git_env(), **git_session()).stdout
    found, at = {}, 0
    for c in commits:
        end = out.find(b"\n", at)
        about = out[at:end].split() if end >= 0 else []
        if len(about) != 3 or about[1] != b"commit" or not about[2].isdigit():
            raise GitError("git's answer about the Trust's commits couldn't be read")
        size = int(about[2])
        found[c] = _split_commit(out[end + 1:end + 1 + size])[1]
        at = end + 1 + size + 1
    return found


def openpgp_names(keys) -> set[str]:
    """The fingerprints a signature by one of these OpenPGP keys may name: each (fingerprint, key)'s own, and
    those of the key's subkeys as the copy has them."""
    names: set[str] = set()
    for fingerprint, key in keys:
        names |= {fingerprint.upper()} | key_fingerprints(key.split(REVOKER)[0])
    return names


def names_one_of(sig: str, keys: set[str], openpgp: set[str]) -> bool:
    """Whether a commit's signature names one of these keys: an SSH key of `keys` (each as `same_key` writes it),
    or one of the OpenPGP fingerprints `openpgp` (`openpgp_names`), which a signature may name by its last 16
    digits. Read from the signature, with nothing checked."""
    kind, name = signature_names(sig)
    if kind == "ssh":
        return name in keys
    if kind == "gpg":
        return any(fpr == name or (len(name) == 16 and fpr.endswith(name)) for fpr in openpgp)
    return False


def first_waiting(owned: Owned, f: str, check, passes, named, by: dict[str, Check], tried: dict[str, tuple[Check, int]]) -> Check | None:
    """The check of the first of a file's owners, the farthest from the tip first (`Owned.order`, which the
    history alone sets: R10.7.3), that doesn't pass and that no commit vouches for; None when every owner passes.
    `by` gets the commits the file passes by, and `tried` the commits that would vouch and didn't verify, each
    with its check and the owners it is built on (`Owned.built`).

    This is the one search there is (R10.7.5). A sync and an import make it with the Trust's enabled Authorities
    (`judge`), and Add trust with whoever signed, nobody being an Authority yet (`sync.preview_trust`):
    `check(commit)` gives a commit's check, `passes(check)` says whether it is a signature that counts, and
    `named(commit, among)` whether the commit's signature names a key that could count, read with nothing
    checked (the signatures of `among` may be read with it, in one run). Add trust had a pass of its own over
    the owners, with the limit below counted its own way: it refused a Trust that a sync applied, and added
    one that an import of its export refused (#945's review, U05-1 and B6-4; the owner's decision 30: A).

    It stops at the first owner: the Trust halts at that owner whatever the others are, and each further owner is
    a check that whoever can push sets the number of, with lines that each make the same change. Every owner was
    checked before anything else was asked, at every sync of a Trust that halts (#945's review, B2-6; the
    owner's decision 18: B).

    An owner that doesn't pass by itself passes by the newest commit built on it whose signature names such a
    key and verifies (R10.7.5). Which owners a commit is built on is read from the history, with no signature:
    a commit built on another owner alone can't vouch for this one whatever its signature says, so it is passed
    over before anything of it is read or checked. Every commit that named an Authority's key was checked
    first, and one that verified and vouched for nothing counted for nothing: commits an Authority had signed
    elsewhere, merged in by whoever can push, were a check each at every sync (#945's review, F1). So a check
    that verifies always vouches, and the ones that don't are VOUCH_TRIES at most, for the file."""
    built: dict[str, int] = {}
    above: list[str] = []
    vouched = 0                     # the owners, as bits, that a commit found to vouch is built on
    for n, owner in enumerate(owned.owners[f]):
        chk = check(owner)
        if passes(chk):
            by[owner] = chk
            continue
        # A commit found for an owner before this one vouches for this one too when it is built on it, and nothing
        # more is read. The commits above were gone through first, for each such owner, to list the ones built
        # on it: K owners under one commit that vouches for them all cost K times the commits above them, at
        # the sync that applies the tip (#945's review, P2-F1).
        if vouched >> n & 1:
            continue
        if not built:
            built, above = owned.built(f), owned.above(f)
        # the commits built on this owner, the tip's side first; one that didn't verify for another owner isn't tried again
        among = [c for c in above if built[c] >> n & 1 and c not in tried]
        for c in among:
            if len(tried) >= VOUCH_TRIES:
                return chk
            if not named(c, among):
                continue
            vouching = check(c)
            if passes(vouching):
                by[c] = vouching
                vouched |= built[c]
                break
            tried[c] = (vouching, built[c])
        else:
            return chk
    return None


def judge(repo: str, tip: str, path: str, since: str, authorities: list[Authority], take=None, fresh=None,
          passed: dict[tuple[str, str], list[Check]] | None = None) -> Advance:
    """Judge the tip of a Trust file by file (R10.7): its AppKata.md at `path` and each key file of its keys
    folder, each by its owner, the commit that last changed it (`Owned`). The tip is applied when every file
    passes, and the Trust halts at the first that doesn't: `stopped` is that file's owner, and nothing of the
    tip is applied. The history is only how an owner is found. Every change since the last verified commit
    used to be walked and checked in the history's order, with rules of its own for branches beside a
    publication, walks that stopped and keys a refused commit had published (#899: the owner's model).

    A file passes when each of its owners that isn't applied yet (`since` is the commit recorded for the
    version applied last, "" for none) is signed by an enabled Authority, or has a commit built on it that
    has the file as the tip has it and that an enabled Authority signed: that Authority vouches for the file
    as it stands (R10.7.5). Such a commit is looked for from the tip down, among the commits whose signature
    names an enabled Authority's key (`signature_names`), until one verifies or VOUCH_TRIES of them didn't. Only
    a commit built on an owner that still waits is looked at (`Owned.built`): no other can vouch for the file.
    An OpenPGP signature is checked with the keys the `authorities` carry, a pending one's too:
    "unknown-signer" is a signature that verified, by a key that is no Authority yet, and "no-key" one whose
    key isn't among them.

    The key files are judged first, with the keys as they are when this starts (R10.7.4). `take(paths)` is then
    called with the key files that passed: it reads them, as the tip has them, into the keys the `authorities`
    carry. A key file that didn't pass is judged again after that, and so on until no further one passes; then
    AppKata.md is judged with the keys as they then are. So what a key file publishes counts wherever in the
    history it was published, a revocation above all: git lists two commits that neither is built on in an
    order the writer of the merge that joins them chooses, and a change signed with a stolen key was checked
    before the revocation was read wherever that order put it first (CR1 #873).

    The tip must be built on `since`: when it isn't, the history was rewritten (R10.7.2). A keys folder over
    one of its limits at the tip is problem "keys": nothing of such a folder is read (R10.7.1).

    `passed` holds the key files that passed when this same tip was judged before in the same sync, each as
    (its path, its owners) with the checks it passed by, and is added to: a sync judges again once it has found
    a key for the commit a Trust halted at, and a key file passes with the keys as they were when the sync
    started, not with what that file, or another, has published since. Judged again with those, the commit in
    which a key's owner publishes its revocation, signed with that key, stopped the Trust at itself (found with
    CR1 #873). The checks are kept with it because they are part of what the tip is applied by (`applied`): kept
    as a set of names, a key file that had passed in an earlier judging was in no later one's `applied`, and
    its signer's Last signed didn't move (#945's review, B2-1).

    `fresh(fingerprint)` is called before a commit that an enabled OpenPGP Authority's key signed passes:
    it brings that key up to date from outside the repository (the key server's copy, R10.7.4) and says whether
    the key the `authorities` carry changed by it. The commit is then checked again, and it is that check that
    counts: a key revoked there signs no change that isn't applied yet. Whoever can push chooses the history a
    follower sees, so a force push that dropped the commit publishing a revocation kept the key good for every
    follower who hadn't synced it (#839's review, FWC-1). It is the caller's to ask once for a key however
    many commits it signed.

    A check is a verdict only with the keys as they are when the judging ends. Whenever a key changes, by `take`
    or by `fresh`, every check made before is dropped, and each file that hadn't passed is judged once more
    (`turn`), a key file too, until a round changes no key: so a tip gets one answer whichever of its files is
    come to first. Of a file's owners the judging stops at the first that doesn't pass (`owners_waiting`), with
    a check made with the keys as they are; where a newer copy of its key would clear that check, the sync
    looks for the key of the commit it halted at and judges again (`sync.follow`), so a sync gives one answer
    whichever owner comes first. Only the commit that asked `fresh` was checked again: a
    change signed with a subkey that the key server's copy brought kept its "no-key" when it had been checked
    before the change that asked, and the Trust halted or not by the names of two key files and by the order of
    a file's two owners (#945's review, U01-6)."""
    if since and not is_ancestor(repo, since, tip):
        return Advance(verified=since, problem="rewritten")
    res = Advance(verified=since)
    try:
        owned = Owned(repo, tip, path, since)
    except KeysOverLimit as e:
        res.problem, res.detail = "keys", str(e)
        return res
    enabled = {same_key(a.kind, a.fingerprint) for a in authorities if a.enabled and not a.pending}
    known = {same_key(a.kind, a.fingerprint) for a in authorities if not a.pending}
    checked: dict[str, Check] = {}        # each commit's check with the keys as they are; emptied when they change
    turn = 0                              # how often the keys have changed: a result from before a change is made again
    used: dict[str, dict[str, Check]] = {}        # {file: the commits it passed by}
    expired: dict[str, str] = {}          # {file: the Authority whose expired key signed a commit that would vouch for it}
    refused: dict[str, list[tuple[Check, int]]] = {}      # {file: the commits that would vouch and don't verify, with `built`}
    signed: dict[str, str] = {}           # commits' signatures, read when a file's owner doesn't pass
    named: dict[str, set[str]] = {}       # the fingerprints a signature by an enabled OpenPGP Authority may name

    def keys() -> list[str]:
        return [a.key for a in authorities if a.kind == "gpg" and a.key]

    def changed() -> None:
        """The keys changed: no check made with them as they were is kept."""
        nonlocal turn
        turn += 1
        checked.clear()
        named.clear()

    def check(c: str) -> Check:
        if c not in checked:
            chk = check_commit(repo, c, keys())
            if (fresh and chk.status == "good" and chk.signer.kind == "gpg" and chk.signer.fingerprint.upper() in enabled
                    and fresh(chk.signer.fingerprint)):
                changed()
                chk = check_commit(repo, c, keys())
            checked[c] = chk
        return checked[c]

    def good(chk: Check) -> bool:
        return chk.status == "good" and same_key(chk.signer.kind, chk.signer.fingerprint) in enabled

    def problem(chk: Check) -> str:
        fpr = same_key(chk.signer.kind, chk.signer.fingerprint) if chk.signer else ""
        if chk.status == "unsigned":
            return "unsigned"
        if chk.status == "good":
            return "disabled" if fpr in known else "unknown-signer"
        # A signature that names a key none of `authorities` has: nothing was verified, so nobody
        # is a new signer yet, whatever name the commit carries. It was an unknown signer, offered
        # for trusting under the commit author's name (CR1 #288).
        return "no-key" if chk.status == "nokey" and fpr else "bad"

    def names_an_authority(c: str, among: list[str]) -> bool:
        """Whether a commit's signature names an enabled Authority's key, a subkey of an OpenPGP one too: read
        from the signature, with nothing checked. The signatures of `among` are read with it, in one run."""
        if c not in signed:
            signed.update(signatures(repo, [other for other in among if other not in signed]))
        if "gpg" not in named:
            named["gpg"] = openpgp_names((a.fingerprint, a.key) for a in authorities if a.kind == "gpg" and a.enabled and not a.pending)
        return names_one_of(signed[c], enabled, named["gpg"])

    def waits(f: str) -> list[Check]:
        """The checks of a file's owners that don't pass, none when the file passes (R10.7, R10.7.5): with the
        keys as they are at its end, so it starts again when a key changed on the way."""
        while True:
            at = turn
            used[f] = {}
            failing = owners_waiting(f, used[f])
            if turn == at:
                return failing

    def owners_waiting(f: str, by: dict[str, Check]) -> list[Check]:
        """The check of the first of a file's owners that doesn't pass and that no commit vouches for, none when
        every owner passes (`first_waiting`, with the enabled Authorities). `by` gets the commits the file passes by."""
        tried: dict[str, tuple[Check, int]] = {}
        failing = first_waiting(owned, f, check, good, names_an_authority, by, tried)
        refused[f] = list(tried.values())
        for vouching, _ in refused[f]:
            if vouching.status == "bad" and vouching.reason == EXPIRED and vouching.signer and vouching.signer.kind == "gpg":
                expired.setdefault(f, vouching.signer.fingerprint)
        return [failing] if failing else []

    passed = {} if passed is None else passed

    def earlier(f: str) -> tuple[str, str]:
        return f, " ".join(owned.owners[f])
    waiting = [f for f in owned.files if f != path]
    while True:
        while waiting:
            at = turn
            now = [f for f in waiting if earlier(f) in passed or not waits(f)]
            new = [f for f in now if earlier(f) not in passed]         # (the others were read when they passed, in this sync)
            for f in now:
                # what it passed by, then or now: the checks made when it passed are the ones that count
                used[f] = {chk.commit: chk for chk in passed.setdefault(earlier(f), list(used.get(f, {}).values()))}
            if not now and turn == at:
                break
            res.passed += now
            waiting = [f for f in waiting if f not in now]
            if take and new:
                had = keys()
                take(list(res.passed))
                if keys() != had:
                    changed()
        at = turn
        halted = [(f, waits(f)) for f in [*waiting, path]]
        if turn == at:          # (else a key changed while these were judged: the ones judged before it are judged again)
            break
    halted = [(f, failing) for f, failing in halted if failing]
    if halted:
        res.file, failing = halted[0]
        res.stopped, res.problem = failing[0], problem(failing[0])
        signer = same_key(res.stopped.signer.kind, res.stopped.signer.fingerprint) if res.stopped.signer else ""
        res.waiting = len({chk.commit for _, failing in halted for chk in failing
                           if chk.signer and same_key(chk.signer.kind, chk.signer.fingerprint) == signer})
        res.checks = [res.stopped]
        res.renew = expired.get(res.file, "")
        at = 1 << owned.owners[res.file].index(res.stopped.commit)
        res.vouching = next((chk for chk, on in refused.get(res.file, []) if on & at), None)
        return res
    res.verified = owned.start()
    by = {c: chk for f in owned.files for c, chk in used.get(f, {}).items()}
    res.applied = sorted(by.values(), key=lambda chk: owned.order[chk.commit])
    res.checks = list(res.applied)
    return res
