"""Installing, updating and uninstalling (R4): AppImage, tarball, Flatpak bundle, .deb
and .rpm on Linux; portable .zip and .exe, installers (.msi, .exe) and .msix on Windows (R15).
macOS installers follow."""

from __future__ import annotations

import configparser
import contextlib
import glob
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from functools import partial

import logging
import threading

from . import applog, appkind, flatpak, manifest, pkgbackend, sandbox, wording
from .pkgbackend import NeedsConfirmation, PackageError, Refused
from .assets import checksums_for, shown, tools_missing
from .db import DB, now
from .forges import Asset
from .http import UA
from .platform import OS, apps_dir, arch, child_env, data_dir, desktop_dir
from .platform import not_read_only as _not_read_only       # Windows' rule for what is read-only, an app's files or a clone's


log = logging.getLogger("appkata.install")


class InstallError(Exception):
    pass


class OwnSetupRefused(InstallError):
    """AppKata's own update, refused (R2.11.5). Its words are the whole of what the user reads: every
    other install's error is said after the app's name, and here that app is AppKata, which a message
    never names (CR1, #960)."""


class Cancelled(InstallError):
    def __init__(self):
        super().__init__("cancelled")


# What a move (to the other of Just me and Everyone, or to the other type) says where it didn't end as a plain install (R15.4.1), each
# by its code (wording.TABLE has the words)
MOVED_OUT = "install-moved-out"
# (...or its new installer was started and is still open at the limit of the wait: nothing knows whether it installs)
MOVED_OUT_STILL_OPEN = "install-moved-out-still-open"
# (a move's new copy is installed, its old one gone, and the record of it couldn't be stored)
NOT_RECORDED = "install-not-recorded"
EARLIER_NOT_UNINSTALLED = "install-earlier-copy-not-uninstalled"
EARLIER_NOT_DELETED = "install-earlier-copy-not-deleted"
EARLIER_ALSO = "install-earlier-copy-not-deleted-also"       # (...and each further part of it that stayed, after the first)
# ...and what an install of the run-time or an uninstall says where an error nothing expected ended it (the cause; the
# log has where it came from)
RUNTIME_NOT_INSTALLED = "install-runtime-not-installed"
NOT_UNINSTALLED = "install-app-not-uninstalled"


class MovedOut(InstallError):
    """A move (to the other of Just me and Everyone, or to the other type) that ended with the app not installed
    (R15.4.1): its old copy, an installer's, went first, and the new install then didn't run. Its words are the
    whole of what the user reads, the app's name among them. `version` and `file` are the copy that was
    uninstalled, as its record had them, for the Audit (R13.3)."""
    def __init__(self, message: str, version: str = "", file: str = "", why: str = "its move's new install didn't run"):
        super().__init__(message)
        self.version, self.file = version, file
        self.why = why              # why the old copy's uninstall is in the Audit, in the entry's words


class StillOpen(InstallError):
    """An installer that was started and is still open at the limit of the wait (an hour), most often a wizard
    waiting on the user. It is never ended, being no program of AppKata's, and nothing knows whether it will
    install the app."""


class NotRecorded(InstallError):
    """A move that ended with the app installed and no record of it (R15.4.1): its old copy went first, the new
    one was installed, and what failed came after (the record's write, the registry's read). Said after the
    app's name, as an install's error is. `version` and `file` are the copy that was uninstalled, as its record
    had them, and `new_version` and `new_file` the copy that is installed, for the Audit, which records both
    (R13.3)."""
    def __init__(self, message: str, version: str = "", file: str = "", new_version: str = "", new_file: str = ""):
        super().__init__(message)
        self.version, self.file, self.new_version, self.new_file = version, file, new_version, new_file


class NoUninstaller(InstallError):
    """An installed copy that has no uninstaller to run (:func:`_uninstall_windows`). `cause` is that alone,
    without the remedy the message ends in, for a message that gives its own."""
    def __init__(self, message: str, cause: str):
        super().__init__(message)
        self.cause = cause


class Stopped(Cancelled):
    """Stopped by a quit and not by Cancel (R1.7.3): nothing is installed, as for a cancel, and a
    partial download is kept to be resumed (R4.8.2), where a cancel deletes it (R4.8.3). The `cancel`
    an install is given raises it, in place of answering, where it is asked."""


class InUse(InstallError):
    """Windows can't replace a running program's files (R15.9)."""
    def __init__(self, name: str, programs: list[str]):
        self.name, self.programs = name, programs
        super().__init__(f"close {name} to continue")


class NotPutBack(InstallError):
    """A sandbox change that failed and couldn't all be put back either (:func:`rewrite_launcher`):
    its message is the change's own error, and `left` names the parts of the app that aren't as
    they were, as the user knows them ("its launcher", "its app-menu entry"), so nothing says the
    app runs as it did (R17.4; #689's review, P5-2)."""
    def __init__(self, why: str, left: list[str]):
        self.left = left
        super().__init__(why)


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "app"
    if OS == "windows":
        from .windows import safe_name
        s = safe_name(s)
    return s


def app_id_of(rec: dict, app: dict) -> str:
    """The name everything about an installed app is keyed on -- its folder under the install root,
    the launcher, the desktop entry and command link, the `io.appkata.<id>` identity, the private
    home: the id recorded at install (unique among installs), else the name's slug for a record
    written before ids were recorded. Round six, R6-1: two Sources' apps with one name shared all
    of it -- one launcher ran the other's program with its grants, one private home held both."""
    return rec.get("id") or slug(app["name"])


def new_app_id(db: DB, url: str, name: str) -> str:
    """An id for a fresh install: the name's slug, or `<slug>-2`, `-3`... when another install
    already holds it, or a private home an uninstall kept belongs to another app (review 2, F19: the
    next "Notes" from another Source got the freed id, and with it the first one's home and tokens).
    The same app reinstalled finds its own kept home again."""
    base = slug(name)
    taken = set()
    for r in db.all("SELECT url, name, record FROM installs WHERE url<>?", (url,)):
        taken.add(app_id_of(json.loads(r["record"] or "{}"), {"name": r["name"]}))
    cand, n = base, 1
    while cand in taken or (OS == "linux" and sandbox.home_belongs_to_another(cand, url)):
        n += 1
        cand = f"{base}-{n}"
    return cand


def check_not_running(folder: str, name: str) -> None:
    """Stop before touching a folder that a running program comes from (R15.9)."""
    if OS != "windows" or not folder or not os.path.isdir(folder):
        return
    from . import windows
    if procs := windows.processes_in(folder):
        raise InUse(name, procs)


class NotFetched(InstallError):
    """An address AppKata doesn't download from (R4.4): any that isn't https:."""


class TwoHosts(NotFetched):
    """...or one whose host name is two different hosts (:func:`_host_as_sent`)."""


class EscapedHost(NotFetched):
    """...or one whose host part has a character that ends or divides a host written as a `%` escape
    (:func:`_host_as_sent`)."""


class UnsupportedHost(NotFetched):
    """...or one whose host part is more than a host and its port, or no host Http asks for: a user
    part before it, a name of more than 253 characters, or what is no name and no address
    (:func:`_host_as_sent`)."""


# A character that ends an address's host part or divides it (`:` before a port, `@` after a user, `/`, `\`,
# `?` and `#` where it ends, `[` and `]` around an IPv6 address), written as a `%` escape.
_ESCAPED_IN_HOST = re.compile("%(3a|40|2f|5c|3f|23|5b|5d)", re.IGNORECASE)


# The whole of an address's host part when it names this computer and nothing else: `localhost` or
# an address written out (IPv4 as it is, IPv6 in brackets), then a port in digits or none.
_ITSELF = re.compile(r"(?:(?P<name>localhost)|(?P<v4>[0-9.]+)|\[(?P<v6>[0-9a-f:.]+)\])(?::[0-9]+)?", re.ASCII | re.IGNORECASE)


def _loopback(host: str) -> bool:
    """Whether a request's host, as urllib has it (`name`, `name:port`, `[address]:port`), is this
    computer itself by its own words: `localhost`, or a loopback address written out, and nothing
    beside it but a port. urllib's host is everything up to the path, a user part included, and
    the name was read as what stands before its last colon: of `127.0.0.1:80@example.org` that is
    `127.0.0.1`, so `http://127.0.0.1:80@example.org/x` passed as this computer's own, and a proxy
    from the environment was asked for it and fetched it from example.org over plain http, which
    R4.4 refuses (CR1.3-58). The whole host is matched now: anything more in it (a user part, a
    second colon, a port that is no number) and it isn't this computer by its own words."""
    m = _ITSELF.fullmatch(host)
    if not m:
        return False
    if m["name"]:
        return True
    try:
        return (ipaddress.IPv4Address(m["v4"]) if m["v4"] else ipaddress.IPv6Address(m["v6"])).is_loopback
    except ValueError:
        return False


def _refusal(req: urllib.request.Request, sent_on_by: urllib.request.Request | None = None) -> str:
    """Why a request isn't made, or "" (R4.4): AppKata downloads over https: only. Plain http: is
    used to this computer itself and nowhere else (the tests' own servers), and never as where a
    redirect from https: leads. What is judged is urllib's own reading of the address, `req.type`
    and `req.host`, which is what it connects by."""
    host = req.host or ""
    if req.type == "https" and host:
        return ""
    if req.type == "http" and _loopback(host) and (sent_on_by is None or sent_on_by.type == "http"):
        return ""
    shown = one_line(req.full_url)[:200]
    if sent_on_by is not None:
        return f"Download address unsupported: a redirect must go to an https: address ({shown})"
    return f"Download address unsupported: must be an https: address ({shown})"


def _host_as_sent(url: str) -> str:
    """An address with its host name as it is sent: a name written in another script
    (`https://exämple.org/x`) in its IDNA form (`xn--exmple-cua.org`), which is ASCII, and the rest
    of the address as written. urllib sends a host as it came, and http.client writes the Host
    header in Latin-1 while the lookup takes the name's IDNA form: a name outside Latin-1 couldn't
    be sent at all ("isn't a valid one (… can't be encoded)"), and one inside it reached its server
    under a Host header that server doesn't know. Such an address is a valid one, and AppKata
    didn't download from it (CR1, #858).

    The form is http.py's (`_sent`), the one Http asks a forge by, so a host is one host to both.
    A name IDNA 2003 and IDNA 2008 read apart (`straße.example`: http.two_hosts) has no one form
    and is refused, as Http refuses it: its lookup took the IDNA 2003 form, `strasse.example`,
    which is another domain, and the file came from there. A name with no IDNA form at all (an
    empty part, a part over 63 characters, half a character) is left as written, and fails where it
    is sent, as an address that isn't a valid one (_UNSENDABLE). So is anything that is no plain
    `name[:port]` after an optional user part: an address in brackets, or one urllib can't split.

    Nor is a name whose IDNA form changes with its case, which Http doesn't ask for either
    (http._a_name_as_sent): with a letter Unicode 3.2 hadn't, such as `Ⱥ`, IDNA 2003 leaves the
    capital as it is, so `ȺB.example` is `xn--b-jza.example` as written and `xn--b-ems.example` in
    lower case. A download took the lower-cased one, a browser's, while Http refused the name, and
    R4.4 reads a download's host as R3.1.1 reads an image's: one rule for every request (#845's
    review, U07-6, the owner's decision A). Written in lower case it is one host, and is asked for.

    The host is read with its `%` escapes decoded, as Http reads one (R3.1.1) and as urllib sends
    it: a request's host is the host part unquoted, and the lookup, the name TLS checks and the
    Host header all have that. Read as written, a host in escapes was ASCII and so was passed over:
    `https://stra%C3%9Fe.example/x` was fetched from `strasse.example` where `straße.example` was
    refused, and `https://ex%C3%A4mple.org/x` still went out under a Latin-1 Host header (#845's
    review, U07-1). The form written back has no `%` in it, so what is judged here is what is sent.

    A host part with one of the characters that end or divide it written as an escape
    (_ESCAPED_IN_HOST) is refused, as Http refuses it (`http._a_host_and_port`): the address is
    split where those characters are written, and urllib splits the host part again after it has
    decoded it. So `https://ex%C3%A4mple.org%3A443/x` was one name here, `exämple.org:443`, which
    has no IDNA form and was left as written, and a host and its port to urllib, which connected
    to `exämple.org` under a Latin-1 Host header, #858's fault, with a `%` still in what was sent
    (#845's review, P5-3; CR1, #917). No such address is a host and a port to every reader.

    Only an `https:` address is rewritten, and only to a name. IDNA folds more than scripts: the
    full-width digits of `１２７.0.0.1` become `127.0.0.1`, and full-width letters `localhost`. Plain
    `http:` is allowed to this computer alone and by its own words (:func:`_loopback`), so such a
    host, rewritten, would have passed as this computer's own; and a name that becomes an address
    is no name. Both are left as written, and are refused or fail as they did."""
    from .http import _LONGEST_NAME, _a_host_and_port, _a_name, _a_name_as_sent, _idna, _sent, one_name, two_hosts
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError:
        return url
    before, slashes, rest = url.partition("//")
    if parts.scheme.lower() != "https" or not host or not slashes or not rest.startswith(parts.netloc):
        return url
    user, at, host_port = parts.netloc.rpartition("@")
    if at:
        # A user part, which Http refuses in every address (R3.1.1). urllib makes it part of the host it looks
        # up (`user@example.org`), so no such address was ever downloaded from, and an escaped divider before
        # the `@` passed the check below, which reads what follows it: `https://good.example%2f@evil.example/x`
        # (PR #970's review, P1-13). Not said back: it may be a password.
        raise UnsupportedHost("Download address unsupported: user name is not allowed")
    if escaped := _ESCAPED_IN_HOST.search(host_port):
        raise EscapedHost(f"Download address unsupported: host has an escaped '{urllib.parse.unquote(escaped[0])}' "
                          f"({escaped[0]}; write the host without escapes)")
    written, colon, port = host_port.partition(":")
    name = urllib.parse.unquote(written)        # as urllib sends it: Request.host is the host part with its escapes decoded
    too_long = UnsupportedHost(f"Download address unsupported: host name must be less than {_LONGEST_NAME + 1} characters")
    if len(name) - name.endswith(".") > _LONGEST_NAME:
        raise too_long
    if name.isascii():
        # A host in ASCII that a request would be sent for is held to Http's rule as well
        # (http._a_host_and_port): an address in brackets, or a name in letters, digits, `-` and `_` between
        # dots, then a port in digits or none. It was passed over as written, so a download took
        # `a+b.example`, `exa%25mple.org`, a port in escapes and a name of 254 characters, each of which Http
        # refuses (P1-12; the one host rule of #945 and #964). What no request is sent for is left as written,
        # and fails as an address that isn't a valid one, with that failure's own words (_UNSENDABLE): a name
        # with no IDNA form, a port that is no number, a space or a control character.
        if not _a_host_and_port(host_port) and _is_sent(name, port):
            raise UnsupportedHost("Download address unsupported: host must be a name or an address:port")
        return url
    if why := two_hosts(name):
        raise TwoHosts(f"Download address unsupported ({one_line(url)[:200]}): {why} (write the host in its IDNA 2008 form, xn--…)")
    try:
        sent = _sent(name.lower())
    except UnicodeError:
        return url
    if not _a_name(sent):
        return url
    try:
        as_written = _idna(name).lower()
    except UnicodeError:
        as_written = ""
    if as_written != sent.lower():
        # the owner's words for it (CR1, #960): the name as it is written and the name in lower case, which is the
        # one looked up, are two different hosts
        raise TwoHosts("Download address unsupported: host name capitalization matches two hosts (use lower case or xn-- form)")
    # ...and only a name that Http's own test takes as it was written. _a_name reads the form that is sent, and
    # lets every final dot go; Python's codec makes dots of `‥`, `…` and `︰` after it has looked for empty parts,
    # so `https://b‥/x` was rewritten to `https://b../x` and sent, where Http refuses the host and the docstring
    # says a name with an empty part is left as written (#845's review, P5-4; CR1, #918). _a_name stays beside it:
    # alone, Http's test would have full-width `１２７.0.0.1` rewritten to an address.
    if not _a_name_as_sent(name):
        if len(sent) - sent.endswith(".") > _LONGEST_NAME:      # in the form it is sent: it failed at sending, with no words
            raise too_long
        return url
    # A name that is sent is one name in every reading of IDNA, as a Trust's https host and every host of Http's
    # is (http.one_name): `aꮀb.example` was sent as `xn--ab-jh1i.example`, where git and a browser connect to
    # `xn--ab-cbm.example` (CR1, #950).
    if not one_name(name):
        raise TwoHosts("Download address unsupported: host name is read as another host, or none, by other programs "
                       "(use its xn-- form)")
    return before + slashes + user + at + sent + colon + port + rest[len(parts.netloc):]


def _is_sent(name: str, port: str) -> bool:
    """Whether urllib sends a request for a host part in ASCII, its name's escapes decoded: not for
    one http.client or the name's encoding refuses first (:func:`_host_as_sent`)."""
    from .http import _idna
    if re.search(r"[\x00-\x20\x7f\[\]]", name + port) or not re.fullmatch("[0-9]*", urllib.parse.unquote(port)):
        return False
    try:
        _idna(name)
    except UnicodeError:
        return False
    return True


def _request(url: str, headers: dict | None = None) -> urllib.request.Request:
    """The request for an address a release gave, refused when AppKata doesn't download from it
    (:func:`_refusal`). A release's file, the first bytes of an .exe and a checksum file were each
    opened as they came, by urllib's default opener: `file:///proc/self/cwd/<path>` copied a file
    of the user's into the app's folder as "the download", `ftp:` and `data:` worked as well, and
    a file at a plain `http:` address, or at an `https:` one that redirected to `http:`, was
    fetched without a word, for whoever sat on the network to replace (CR1.3-10). The host is
    asked for in its IDNA form (:func:`_host_as_sent`)."""
    try:
        req = urllib.request.Request(_host_as_sent(url), headers={"User-Agent": UA, **(headers or {})})
    except ValueError:              # no scheme at all
        raise NotFetched(f"Download address unsupported: must be an https: address ({one_line(url)[:200]})") from None
    if why := _refusal(req):
        raise NotFetched(why)
    return req


class _Redirects(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to an address :func:`_refusal` allows after the one that sent it
    there: from https: to https:, never down to http:. And its host is read by the one host rule, as
    a first address's is (:func:`_host_as_sent`): refused with the same words, or asked for in its
    IDNA form. Only the scheme was judged, so a server could send a download on to every host part
    a first address is refused for (an escaped divider, a user part, a name that is two hosts, one
    of 254 characters), and a name in another script went out as it was written (PR #970's review,
    P1-17)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            newurl = _host_as_sent(newurl)
        except NotFetched:
            fp.close()
            raise
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (why := _refusal(new, sent_on_by=req)):
            fp.close()
            raise NotFetched(why)
        return new


class _Proxies(urllib.request.ProxyHandler):
    """The environment's proxies, for every request but plain http: to this computer itself, which is
    made to it directly. R4.4's one exception is judged on the address (:func:`_refusal`), and a proxy
    is another computer: with `http_proxy` set and no `no_proxy` naming them, `http://localhost:…/x`
    and the loopback addresses were sent to the proxy as plain http, and the file was whatever the
    proxy's own localhost, or anyone on the way to the proxy, answered (#845's review, U01-6)."""

    def proxy_open(self, req, proxy, type):
        if req.type == "http" and _loopback(req.host or ""):
            return None             # no proxy for it: the next handler opens it, at the address itself
        return super().proxy_open(req, proxy, type)


def _opener() -> urllib.request.OpenerDirector:
    """What every request of this module is made with: urllib's default opener without its file:,
    ftp: and data: handlers, so nothing but http(s) is opened even past :func:`_request`, and with
    :class:`_Redirects` for urllib's own redirect rule. Made for each request, as the environment's
    proxies are then (:class:`_Proxies`)."""
    opener = urllib.request.OpenerDirector()
    for handler in (_Proxies(), urllib.request.UnknownHandler(), urllib.request.HTTPHandler(),
                    urllib.request.HTTPSHandler(), urllib.request.HTTPDefaultErrorHandler(), _Redirects(),
                    urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


# What a connection that breaks raises, while a request is made or its answer read: an OSError, or
# one of http.client's own, which are no OSErrors. An answer sent in chunks has no length to fall
# short of, so its break is only ever an `IncompleteRead`, and one caught nowhere: no retry, no
# resume, and "IncompleteRead(65536 bytes read)" shown as a crash (CR1.3-16). One of them is no
# break: `InvalidURL`, of an address http.client won't send at all, which download() says as that
# (_UNSENDABLE).
_BROKEN = (OSError, http.client.HTTPException)

# What an address that can't be sent at all raises, with no connection made for it: http.client's
# `InvalidURL` (a space or a control character in it, a port that is no number), and a
# `UnicodeError` of a host name that can't be encoded, which is a ValueError and none of _BROKEN.
# The name is encoded twice on its way, as a Host header (Latin-1) and for its lookup (IDNA, which
# takes no empty label and none over 63 characters), so `https://a..b/x` and a name in another
# script each came out of download(), head_bytes() and expected_sha256() as Python's own
# UnicodeEncodeError, caught by nothing on the way up (CR1.3-57). So did a path with a character
# that isn't ASCII and isn't written as percents: the request's first line is encoded too.
_UNSENDABLE = (http.client.InvalidURL, UnicodeError)


def _why_unsendable(e: BaseException) -> str:
    if isinstance(e, UnicodeEncodeError) and isinstance(e.object, str):
        return f"{one_line(e.object)[:200]!r} can't be encoded: {one_line(e.reason)[:200]}"
    return one_line(str(e))[:200]


def _how_it_broke(e: BaseException) -> str:
    if isinstance(e, http.client.IncompleteRead):
        return "the connection closed before the whole file had come"
    if isinstance(e, http.client.HTTPException):
        return f"the server's answer couldn't be read ({type(e).__name__})"
    return str(e)


class _NotKept(Exception):
    """What a download keeps on this computer, its partial file or the note beside it, couldn't be
    written, read or removed (`step`): `error` at `path`. No OSError, on purpose: it is no
    connection that broke (_BROKEN)."""
    def __init__(self, path: str, error: OSError, step: str = "written"):
        self.path, self.error, self.step = path, error, step
        super().__init__(f"{path}: {error}")

    def said(self) -> str:
        """As the install's error says it: the folder and the system's reason, and for a step that
        isn't the write, which of the download's files it was."""
        folder, why = os.path.dirname(self.path), self.error.strerror or self.error
        if self.step == "written":
            return f"download failed: the file couldn't be written in {folder} ({why})"
        return (f"download failed: {one_line(os.path.basename(self.path))[:200]} couldn't be {self.step} "
                f"{'from' if self.step == 'removed' else 'in'} {folder} ({why})")


@contextlib.contextmanager
def _keeping(path: str, step: str = "written"):
    """Around a step of download() on one of its own files at `path`: its OSError is this
    computer's (a full disk, a folder that can't be written), and leaves as :class:`_NotKept`. The
    same `try` reads the answer, whose OSError is a connection that broke and is tried again, and
    the two were one: a full disk was asked for the file three more times, with their waits, and
    then said as "download failed: [Errno 28] No space left on device; press Update again to
    resume" (CR1.3-72).

    The steps outside that `try` are marked too, by what they do (`step`: "removed", "read"): the
    stale partial file and note of another address removed before the first request, the partial
    file measured, a stale one removed on a 416, the whole file read again for its SHA-256, and the
    note removed at the end. Each left as Python's own OSError, which nothing on the way up takes
    for an install's failure: "<App>: [Errno 13] Permission denied: '...'" as a toast, and
    "crashed" with a traceback in the log (CR1.3-75)."""
    try:
        yield
    except OSError as e:
        raise _NotKept(path, e, step) from None


def _gone(path: str) -> None:
    """Remove one of download()'s own files, if it is there. Its failure is :class:`_NotKept`."""
    with _keeping(path, "removed"):
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)


def downloads_dir() -> str:
    """Where partial downloads wait to be resumed (R4.8.2)."""
    from .platform import data_dir
    return os.path.join(data_dir(), "downloads")


def download(url: str, dest: str, progress=None, cancel=None, timeout: float = 60, retries: int = 3) -> str:
    """Download to dest through dest + ".part", resuming a broken or earlier download with a Range
    request when the server still has the same file (R4.8.2). Returns the SHA-256 hex
    digest of the whole file. Cancelling deletes the partial file; other failures keep it, and so
    does a stop that is a quit's (:class:`Stopped`, which `cancel` raises). A
    failure to write, read or remove one of its own files is this computer's and no broken
    connection (:func:`_keeping`): it isn't tried again, and the install error names the folder
    and the system's reason. Only
    from an https: address, through every redirect (:func:`_request`, R4.4): :class:`NotFetched`
    otherwise, before anything here is touched. With anything but a file at one of its three paths
    (:func:`_in_the_way`), or a file at `dest` that can't be replaced, it fails as an install
    error that names the path, the first before anything is asked for."""
    _request(url)
    part, meta_path = dest + ".part", dest + ".part.json"
    for path in (dest, part, meta_path):
        if what := _in_the_way(path):
            raise InstallError(f"download failed: {what} is at {path}, where this download is kept "
                               "(move or delete it, then try again)")
    try:
        meta = json.load(open(meta_path)) if os.path.exists(part) else {}
    except (OSError, ValueError):
        meta = {}
    try:
        return _download(url, dest, part, meta_path, meta, progress, cancel, timeout, retries)
    except _NotKept as e:                       # this computer's fault: asking again changes nothing, and what came stays
        raise InstallError(e.said()) from None


def _download(url: str, dest: str, part: str, meta_path: str, meta: dict, progress, cancel, timeout: float, retries: int) -> str:
    """download()'s own work, every step of it on one of its files marked (:func:`_keeping`)."""
    if meta.get("url") != url:                  # a different file: start over
        meta = {"url": url}
        for f in (part, meta_path):
            _gone(f)
    attempt = 0
    while True:
        with _keeping(part, "read"):
            got = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {}
        if got and meta.get("validator"):
            headers.update({"Range": f"bytes={got}-", "If-Range": meta["validator"]})
        try:
            with _opener().open(_request(url, headers), timeout=timeout) as r:
                resumed = r.status == 206
                if not resumed:
                    got = 0
                validator = r.headers.get("ETag") or r.headers.get("Last-Modified") or ""
                if validator and not validator.startswith("W/"):     # a weak ETag can't resume (RFC 9110)
                    meta["validator"] = validator
                    with _keeping(meta_path), open(meta_path, "w") as mf:
                        json.dump(meta, mf)
                try:
                    length = max(0, int(r.headers.get("Content-Length") or 0))
                except ValueError:              # no number: no length, as http.client reads it
                    length = 0
                total = got + length if length else 0
                with _keeping(part):
                    f = open(part, "ab" if resumed else "wb")
                try:
                    while True:
                        if cancel and cancel():
                            raise Cancelled()
                        chunk = r.read(1 << 16)         # the connection's, alone outside _keeping
                        if not chunk:
                            break
                        with _keeping(part):
                            f.write(chunk)
                        got += len(chunk)
                        if progress:
                            progress(got, total)
                    with _keeping(part):
                        f.close()                       # what a write left for the close fails here (a full disk, a quota)
                finally:
                    if not f.closed:
                        with contextlib.suppress(OSError):      # the error on its way out is the one that is said
                            f.close()
                if total and got < total:
                    raise OSError(f"the connection closed after {got} of {total} bytes")
            break
        except Stopped:                         # a quit's stop: the partial file stays, to be resumed (R4.8.2)
            raise
        except Cancelled:
            for f in (part, meta_path):         # a file that can't be deleted makes it no less a cancel: it is said in the log
                try:
                    _gone(f)
                except _NotKept as e:
                    log.warning("the cancelled download's %s couldn't be removed: %s", f, e.error)
            raise
        except urllib.error.HTTPError as e:
            if e.code == 416 and got:           # the part is stale or already complete: start over
                _gone(part)
                attempt += 1
                if attempt <= retries:
                    continue
            raise InstallError(f"download failed: HTTP {e.code}") from None
        except _UNSENDABLE as e:                # no connection that broke: trying again asks nothing new, and nothing came to resume
            # whose address it is, the error alone says: the file's own, one it was sent on to, or a proxy's from the user's settings
            raise InstallError(f"download failed: an address on the way to this file isn't a valid one ({_why_unsendable(e)}); "
                               f"the file's own address is {one_line(url)[:200]}") from None
        except _BROKEN as e:
            attempt += 1
            if attempt > retries:
                raise InstallError(f"download failed: {_how_it_broke(e)}; press Update again to resume") from None
            log.warning("download of %s broke at %d bytes (%s); resuming", url, got, _how_it_broke(e))
            time.sleep(min(10, 2 * attempt))
    h = hashlib.sha256()
    with _keeping(part, "read"):
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    try:
        os.replace(part, dest)
    except OSError as e:                        # Windows: another program has the file at `dest` open
        raise InstallError(f"download failed: the file that was downloaded couldn't replace the one at {dest} "
                           f"({e.strerror or e}); close a program that has it open, or delete it, then try again") from None
    _gone(meta_path)
    return h.hexdigest()


def _in_the_way(path: str) -> str:
    """What is at a path :func:`download` writes a file of its own to and can't: "a folder", or
    whatever else is no file ("" for a file, which it replaces, and for nothing). A download that
    can't be removed as an install ends stays where it is (:func:`_drop`), and it can be a folder;
    the next download of that app went ahead, fetched the whole file, and ended at the move over
    that path with Python's own words for it ("[Errno 21] Is a directory: '...x.part' -> '...x'"),
    and with the folder at the partial file's path it was tried four times first, as if the
    connection had broken (CR1.3-62). A link is no file here either: the download would be written
    to where it leads."""
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return ""
    return "" if stat.S_ISREG(mode) else "a folder" if stat.S_ISDIR(mode) else "something that isn't a file"


def head_bytes(url: str, n: int = 1 << 20, timeout: float = 30) -> bytes:
    """The first n bytes of a download (a Range request), to see what a .exe is (R4.2.1). None of
    an address AppKata doesn't download from (:func:`_request`)."""
    try:
        with _opener().open(_request(url, {"Range": f"bytes=0-{n - 1}"}), timeout=timeout) as r:
            return r.read(n)
    except (*_BROKEN, *_UNSENDABLE, NotFetched):
        return b""


_SUMS_MAX = 1 << 20        # how much of a checksum file is read


def expected_sha256(asset: Asset, assets: list[Asset]) -> tuple[frozenset[str], str, str]:
    """(the SHA-256s, source, why not) of the checksum to compare with: the forge digest, or what
    the first of the release's checksum files that lists this file gives for it (R4.4), which is
    one value but for a list that names more than one file the release's name fits (_sha256_in):
    the file passes when its own is any of them. An empty set when there is nothing to compare with. Each one is tried
    (assets.checksums_for): the first found was the only one read, so a list for another
    platform's files, or one of another kind of digest, left a file Unverified that the next list
    covered (CR1.3-6).

    With no checksum to give, `why not` says what became of each checksum file the release has:
    one that couldn't be read, doesn't list the file, or is longer than what is read of it. The
    install goes on Unverified as R4.4 allows, and it went on saying nothing, as if the release
    published none (CR1.3-29). "" when the release has none. A checksum file at an address AppKata
    doesn't download from (:func:`_request`) is one that couldn't be read."""
    if asset.digest.startswith("sha256:"):
        return frozenset({asset.digest.split(":", 1)[1].lower()}), "forge digest", ""
    why = []
    for sums in checksums_for(asset, assets):
        name = one_line(sums.name)[:80]         # the release's own text, on its way to a tooltip
        try:
            with _opener().open(_request(sums.url), timeout=30) as r:
                data = r.read(_SUMS_MAX + 1)
        except TwoHosts:
            why.append(f"couldn't read {name}: its address's host name is two different hosts")
            continue
        except EscapedHost:
            why.append(f"couldn't read {name}: its address's host has an escaped character that ends or divides a host")
            continue
        except UnsupportedHost:
            why.append(f"couldn't read {name}: its address's host part is no host and its port")
            continue
        except NotFetched:
            why.append(f"couldn't read {name}: it isn't at an https: address")
            continue
        except urllib.error.HTTPError as e:
            why.append(f"couldn't read {name} (HTTP {e.code})")
            continue
        except (*_BROKEN, *_UNSENDABLE):
            why.append(f"couldn't read {name}")
            continue
        cut = len(data) > _SUMS_MAX
        text = data[:_SUMS_MAX].decode("utf-8", "replace")
        if cut:                                 # never a line that was cut: its name may be another file's start
            text = text[:text.rfind("\n") + 1]
        # the file's own checksum file, as assets.checksums_for finds it, and no list
        own = sums.name.lower() in (asset.name.lower() + ".sha256", asset.name.lower() + ".sha256sum")
        if found := _sha256_in(text, asset.name, own):
            return found, sums.name, ""
        why.append(f"{name} is longer than 1 MB, and its first 1 MB doesn't list this file" if cut
                   else f"{name} doesn't list this file")
    return frozenset(), "", "; ".join(why)


_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")
_BSD_SHA256 = "SHA256 ("          # how a line of the BSD form starts: `SHA256 (<name>) = <digest>`


def _listed_as(name: str) -> str:
    """A file's name as a checksum list and a release each write it, to compare the two: `/` between
    its parts whichever system wrote it, and no `./` before it."""
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    return name


def _sha256_in(text: str, name: str, own: bool = False) -> frozenset[str]:
    """The SHA-256s a checksum file's text gives for the release's file `name`: its lines', or, in
    the file's `own` checksum file (`<file>.sha256`, `<file>.sha256sum`), the one value it holds
    when it holds nothing else. An empty set when it has none.

    Most often one. More when more than one line is the file's by the rule below, each with its own
    value: a release that names its file by the name alone (`app.bin`, as a GitHub asset is) beside
    a list made over the build's tree, with `linux/app.bin` and `windows/app.bin`. The list doesn't
    say which of the two the release's file is, and it was held to the first line's value: when it
    was the other file, its install stopped as not matching a checksum the list does give for a
    file of that name (#845's review, N4). So every value is returned and the file passes when its
    SHA-256 is one of them: each is one the list publishes for a file of that name, and a file that
    is none of them is still stopped. Giving none would install it Unverified, which is weaker.

    A digest alone names no file, and only the name of the file it is in says whose it is. In a
    list (`SHA256SUMS`, `checksums.txt`) it was taken as the checksum of whichever file was looked
    for: every file of the release was held to it, and all but one were stopped as not matching
    their checksum where the list simply doesn't name them (CR1.3-56).

    A line is the file's when it names it as the release does, and otherwise when the two names end
    in the same file name: a list made in the build's folder names `./dist/app.AppImage` what the
    release calls `app.AppImage`, and a release can name its file as a path (a GitLab link's name is
    free text) that its list gives whole or by the file's own name. Only the list's side was cut to
    its last part, and compared with the release's name whole, so a file the release named
    `dist/app.AppImage` was found on no line, however the list wrote it, and was installed
    Unverified beside a list that had it (CR1.3-55). The whole name goes first, so of two files of
    one name in two folders each gets its own line. The file name alone decides only where one of
    the two names is nothing else: between two paths it made `linux/app.bin`'s line the line of
    `windows/app.bin`, which the list doesn't name, and that file was held to the other's digest
    and stopped as not matching its checksum (#845's review, U01-3).

    Each line is split at its first run of spaces, once, and nothing here is matched by a pattern
    that can try a line's spaces more than one way: the pattern that read a line (the digest,
    spaces, the name, then spaces to the end) took a time that grew with the square of a run of
    spaces inside a name, 4 seconds at 40,000 of them and some 40 minutes at the 1 MB that is read,
    in the install's thread and holding every other one (CR1.3-59).

    A line is in one of the two forms the checksum tools write: `<digest>  <name>` (sha256sum; GNU's
    form) or `SHA256 (<name>) = <digest>` (`shasum --tag`, BSD's `sha256`; the BSD form). Only the
    first was read, so a release whose list is in the second was told "SHA256SUMS doesn't list this
    file" and installed Unverified beside a list that has it (CR1, #855). The BSD form is cut at its
    last `) = `, once, for the same reason: a name can hold one."""
    lines = []
    for line in text.splitlines():
        words = line.split(None, 1)             # the digest, then the name with what follows it
        if len(words) == 2 and _SHA256_HEX.fullmatch(words[0]):
            listed = words[1].rstrip()
            if listed := listed[1:] if listed.startswith("*") else listed:      # sha256sum's mark of a file read as binary
                lines.append((_listed_as(listed), words[0].lower()))
        elif (tagged := line.strip()).startswith(_BSD_SHA256):
            listed, cut, digest = tagged[len(_BSD_SHA256):].rpartition(") = ")
            if cut and listed and _SHA256_HEX.fullmatch(digest):
                lines.append((_listed_as(listed), digest.lower()))
    mine = _listed_as(name)

    def by_its_own_name(listed: str) -> bool:
        return ("/" not in listed or "/" not in mine) and listed.rsplit("/", 1)[-1] == mine.rsplit("/", 1)[-1]
    for same in (lambda listed: listed == mine, by_its_own_name):
        if found := frozenset(digest for listed, digest in lines if same(listed)):
            return found
    return frozenset({text.strip().lower()} if own and _SHA256_HEX.fullmatch(text.strip()) else ())


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_NOT_UTF8 = re.compile("[\udc80-\udcff]")     # a byte that isn't UTF-8, as Python gives it (a surrogate escape)


# Half of a character: a code point of UTF-16's surrogate range, which is text only as one of a
# pair and which Python keeps alone ("\udcff" in a release's JSON is one, and so is a byte that
# isn't UTF-8, _NOT_UTF8)
_HALF = re.compile("[\ud800-\udfff]")


def one_line(text: str) -> str:
    """Text someone else wrote (a project's name or summary, a review's), as one line: every control
    character and line separator becomes a space, and each run of whitespace one space. A value
    written into a line-based file, a menu entry above all, then can't end its line and start
    another (CR1.3-7: a summary's line break put the project's own `Exec=` into the entry).

    And as text that can be written: half of a character (:data:`_HALF`) becomes U+FFFD, the
    replacement character. Kept, it went with the text into an install's error, its toast and its
    log line, a menu entry and the database, and writing it as UTF-8 fails: the App log lost the
    line that said why an install failed, and a project whose name held one couldn't be synced
    (CR1.3-74). What a caller stores without this function is still as it came."""
    return " ".join(_CONTROL.sub(" ", _HALF.sub("\ufffd", text or "")).split())


def desktop_value(text: str) -> str:
    """`text` as a string value of a desktop entry: one line, a backslash doubled (the Desktop Entry
    Specification's escapes: `\\s`, `\\n`, `\\t`, `\\r`, `\\\\`)."""
    return one_line(text).replace("\\", "\\\\")


# The program an app's menu entry starts, its script the first argument (#689's review, P3-2): a
# path GLib finds whatever AppKata's own folder holds or where it is mounted
MENU_SHELL = "/bin/sh"
# What /bin/sh runs for AppKata's own entry (:func:`desktop_exec`'s `sh_exec`): the program, its
# first argument, by its own path, with the rest (#689's review, P4-2)
SH_EXEC = 'exec "$0" "$@"'


def _exec_word(text: str) -> str:
    """`text` as one double-quoted word of `Exec=`, as the Desktop Entry Specification asks: `\\`,
    `"`, `$` and a backtick escaped, a `%` doubled (its backslashes are doubled again with the rest
    of the value, :func:`desktop_exec`)."""
    return '"' + re.sub(r'([\\$`"])', r"\\\1", text).replace("%", "%%") + '"'


def desktop_exec(exec_path: str, *words: str, through_sh: bool = False, sh_exec: bool = False, field: str = "%U") -> str:
    """The value of `Exec=` that starts `exec_path` with AppKata's own `words` and the opened files
    (`field`: `%U`, every one of them in one start, or `%u`, one start for each, which an entry that
    takes exactly one asks for), written as the Desktop Entry Specification asks: the path in double quotes with `\\`, `$`
    and a backtick escaped, a `%` doubled, and then every backslash doubled again, as in any string
    value. With `through_sh`, the entry's program is `/bin/sh` (:data:`MENU_SHELL`) and `exec_path`,
    a script, its first argument. With `sh_exec`, the program is `/bin/sh` too, and `exec_path`, a
    program that needn't be a script (AppKata's own AppImage), the first argument of
    `sh -c 'exec "$0" "$@"'` (:data:`SH_EXEC`), which runs it by its own path with the rest: GLib
    looks for the entry's program before it reads `%%` as `%`, so a `%` in the path of the program
    itself kept the entry out of its menus (#689's review, P4-2), and as an argument it is read as
    `%` when GLib starts the entry. A path with a quote or a control character (a line break) is
    refused with ValueError: no entry starts such a path, and nothing is written for it. So is one
    with a byte that isn't UTF-8, which an entry, UTF-8 text, can't hold (#689's review, P3-B3)."""
    if '"' in exec_path or _CONTROL.search(exec_path):
        raise ValueError(f"{one_line(exec_path)!r} has a quote or a line break in it, which a menu entry can't start")
    if _NOT_UTF8.search(exec_path):
        raise ValueError(f"{exec_path!r} has a byte that isn't UTF-8 in it, which a menu entry can't hold")
    lead = [MENU_SHELL, "-c", _exec_word(SH_EXEC)] if sh_exec else [MENU_SHELL] if through_sh else []
    if field not in ("%U", "%u"):
        raise ValueError(f"{field!r} is no field code for what an entry opens")
    return " ".join([*lead, _exec_word(exec_path), *words, field]).replace("\\", "\\\\")


def _menu_exec(exec_path: str, *words: str) -> str:
    """:func:`desktop_exec` of an app's script (:func:`_menu_link_path`), run by `/bin/sh`, as an
    install's step: a path no menu entry can start stops the install."""
    try:
        return desktop_exec(exec_path, *words, through_sh=True)
    except ValueError as e:
        raise InstallError(f"couldn't add the app-menu entry: {e}") from None


def _menu_entry_path(app_id: str) -> str:
    return os.path.join(desktop_dir(), f"appkata-{app_id}.desktop")


def _menu_links_dir() -> str:
    """Where the small scripts app-menu entries start are kept: AppKata's own folder (R4.3.1.1)."""
    return os.path.join(data_dir(), "menu")


def _menu_link_path(app_id: str) -> str:
    """The small script an app's menu entry starts (:func:`_write_menu_link`), named after the app's
    id (R4.3.1.1). The entry's `Exec=` holds this path, never one in the install folder: a `%`
    there, written `%%` as the Desktop Entry Specification asks, made GLib take the app for one that
    isn't installed -- it looks for the program before it reads `%%` as `%` -- and the app had no
    entry in the menus of Cinnamon, GNOME, MATE or Xfce (#685, the owner's decision: the entry
    starts the app through a link in AppKata's own folder, and nothing is refused). An id has no
    `%` (:func:`slug`). The entry's program is `/bin/sh`, and this path its argument
    (:func:`_menu_exec`): as the program, a `%` in AppKata's own folder hid the app the same way,
    and on a home mounted noexec the script couldn't be run, where `sh` only reads it (#689's
    review, P3-2)."""
    return os.path.join(_menu_links_dir(), app_id)


def _write_menu_link(target: str, app_id: str) -> str:
    """Write the script an app's menu entry starts through `/bin/sh` (:func:`_menu_link_path`): two
    lines that run `target`, what the app runs (its stable name, program or sandbox launcher), by
    its own path, with the words the entry passes. Returns its path.

    A script and not a symbolic link (#689's review, P2-1): started through a link, an app that runs
    unsandboxed had the link as its `$0`, so a program that finds its files beside `"$0"` (a start
    script's `. "$(dirname "$0")/lib.sh"`) looked for them in AppKata's menu folder, and didn't
    start from the menu while Open started it. The path is quoted for `sh` whatever it holds (a
    `%`, a quote, a line break), and written as its own bytes, UTF-8 or not (P3-B3: written as
    text, an install folder whose name isn't UTF-8 stopped the install). The script is written
    whole beside its place and renamed over it (:func:`_write_whole`), so what is at its place is
    replaced and never written through, an app started by the one before keeps reading that, and
    a write that fails leaves it."""
    path = _menu_link_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return _write_whole(path, os.fsencode(f'#!/bin/sh\nexec {shlex.quote(target)} "$@"\n'), 0o755)


def _menu_icon_path(app_id: str, icon: str) -> str:
    """Where an app's menu entry keeps its own icon (:func:`_write_menu_icon`): beside its script in AppKata's
    own folder, named after the app's id with the image's own ending, which a desktop reads the image's kind
    from. An id has no dot (:func:`slug`), so the name is no app's script."""
    ending = os.path.splitext(icon)[1].lower()
    return os.path.join(_menu_links_dir(), app_id + (ending if re.fullmatch(r"\.[a-z0-9]{1,5}", ending) else ".icon"))


def _write_menu_icon(app_id: str, icon: str) -> str:
    """Give an app's menu entry an icon file of its own: a copy of `icon`, the image the app's row names (a file
    of the cache), written whole (:func:`_write_whole`) at :func:`_menu_icon_path`. Returns the copy's path, or
    "" where the row names no icon or its file can't be read: the entry then names none.

    The entry named the cache's file by its own path, and the cache is the Sync's: a Sync whose icon came back
    as another kind removed the file the entry named (pass 4 of #1096's review, P4-33), and Update URL, which
    moves the images to the new address's folder, either rewrote the entry or kept the old file for it, which
    nothing then ever removed (P4-12). The copy is the install's: listed in its record with the entry, written
    again with it (an update, a sandbox change, a kept version), and removed with it, by the uninstall or when
    the entry goes or names another."""
    if not icon:
        return ""
    try:
        with open(icon, "rb") as f:
            data = f.read()
    except OSError as e:
        log.info("no icon for the app-menu entry of %s: %s", app_id, e)
        return ""
    path = _menu_icon_path(app_id, icon)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return _write_whole(path, data, 0o644)


def _write_whole(path: str, data: bytes, mode: int) -> str:
    """Write `data` to `path` whole or not at all: to a file beside it, then renamed over it, as a
    launcher is (sandbox.write_launcher), so a reader (the menu, an `sh` running the file) finds the
    old file or the new one and never a part of either, and a write that fails (a full disk, a
    quota) leaves the old one as it was. What is at `path`, a link included, is replaced and never
    written through. Returns `path`. #689's review, P3-B4: an app's menu script was removed and its
    entry truncated before they were written, so a failed write left an empty file, which the menu
    starts with "Exec format error", at an update, a sandbox change or AppKata's start."""
    tmp = f"{path}.{os.getpid()}.tmp"
    if os.path.lexists(tmp):
        os.remove(tmp)
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.remove(tmp)
        raise
    return path


def _is_menu_file(path: str) -> bool:
    """Whether `path`, named in an install's record, is one of its app-menu files: an entry (AppKata's
    own, by name and folder), the script it starts (:func:`_write_menu_link`) or the icon it names
    (:func:`_write_menu_icon`), which is beside the script."""
    folder = os.path.dirname(path)
    return (folder == desktop_dir() and os.path.basename(path).startswith("appkata-")) or folder == _menu_links_dir()


def _desktop_entry(app_id: str, name: str, exec_path: str, icon: str, summary: str, launcher: bool = False) -> str:
    """The app-menu entry, starting `exec_path`, an app's script (:func:`_menu_link_path`), through
    `/bin/sh` (:func:`_menu_exec`). For a sandbox
    launcher (`launcher=True`) Exec passes the word --appkata-menu first: started this way nothing
    shows stderr, so the launcher keeps its own in logs/apps/<id>.log, where a refused launch is then
    found (R14.2.1, R17.4).

    The name and the summary are the project's own text (its metainfo, its README, a review), and
    the path is AppKata's: each is written as one escaped line (:func:`desktop_value`,
    :func:`desktop_exec`), so the entry holds AppKata's keys and no other."""
    exec_value = _menu_exec(exec_path, *(["--appkata-menu"] if launcher else []))
    path = _menu_entry_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    icon = "" if _CONTROL.search(icon) or _HALF.search(icon) else icon      # a path the entry can't hold: no icon, never another path
    text = ("[Desktop Entry]\nType=Application\n"
            f"Name={desktop_value(name) or app_id}\nComment={desktop_value(one_line(summary)[:120])}\nExec={exec_value}\n"
            + (f"Icon={desktop_value(icon)}\n" if icon else "") + "Categories=Utility;\nX-AppKata=true\n")
    return _write_whole(path, text.encode("utf-8"), 0o755)        # whole or not at all, as its script (P3-B4)


def _find_exe(root: str, names: list[str]) -> str:
    """The program of an unpacked Windows archive (R15.5): what its shortcut and its command link
    start. Among its `.exe` files, never an uninstaller, an updater, a crash handler or a helper,
    in this order, as :func:`_find_executable` ranks a name:

    1. the one named as the app or its repository, compared without case or punctuation;
    2. one whose name holds such a name, the nearest to it first (the fewest letters more:
       `WinMergeU.exe` before `WinMerge32BitPluginProxy.exe`);
    3. one whose name such a name holds;
    4. then the one nearest the archive's top, then by alphabet.

    Every name that held the app's counted alike, and the first the folder listed won: WinMerge's
    archive was recorded with `WinMerge32BitPluginProxy.exe`, so Open started a helper (CR1, #1003)."""
    want = [w for w in map(_squash, names) if w]
    exes = [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.lower().endswith(".exe")
            and not re.search(r"unins|update|crash|helper", f, re.I)]
    if not exes:
        raise InstallError("couldn't find the program in the archive")

    def rank(p: str) -> tuple:
        n = _squash(os.path.splitext(os.path.basename(p))[0])
        by_name = (0 if n in want else 1 if any(w in n for w in want)
                   else 2 if len(n) > 2 and any(n in w for w in want) else 3)
        more = min(len(n) - len(w) for w in want if w in n) if by_name == 1 else 0
        return by_name, more, p.count(os.sep), p.lower()
    return min(exes, key=rank)


# what comes with a program and is never the program itself: Chromium's sandbox helper and crash
# handler (every Electron app has both beside its program), and `<program>-bin` beside `<program>`
_HELPER = re.compile(r"^chrome[-_]sandbox$|crashpad", re.I)


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _exec_program(desktop: str) -> str:
    """The file name of the program a `.desktop` file's `Exec=` starts, "" when it can't be told: the
    first word that isn't `env` or one of its `NAME=value` words, without its folder (an archive's
    entry names its program as it would be installed: `codium`, `/usr/share/codium/codium`). The
    file is someone else's: nothing is read through a link, or of a file over 1 MB."""
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        if os.path.islink(desktop) or os.path.getsize(desktop) > 1 << 20:
            return ""
        cp.read(desktop, encoding="utf-8")
        words = shlex.split(cp.get("Desktop Entry", "Exec", fallback=""))
    except (configparser.Error, OSError, UnicodeDecodeError, ValueError):
        return ""
    if words and os.path.basename(words[0]) == "env":
        words = words[1:]
        while words and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
    return os.path.basename(words[0]) if words else ""


def _is_elf(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def _find_executable(root: str, names: list[str]) -> str:
    """The program of an unpacked archive (R4.3.1): what its links, its menu entry and its launcher
    start, and what its kind is read from. Among its executable files, in this order (CR1.3-17: by
    name alone, then depth and alphabet, VSCodium's program was `chrome-sandbox`):

    1. one the archive's own `.desktop` file starts (:func:`_exec_program`);
    2. by name: the app's or the repository's name, then a name that holds one of them, then a name
       one of them holds (`codium` in VSCodium), compared without case or punctuation;
    3. a compiled program (ELF) before a script;
    4. the one nearest the archive's top, then by alphabet.

    Never a shared library, a `.sh` or `.desktop` file, or a helper (:data:`_HELPER`)."""
    want = [w for w in map(_squash, names) if w]        # no name (an app with no repository) matches nothing
    found, started = [], set()
    for dp, dn, fn in os.walk(root):
        runs = []
        for f in fn:
            p = os.path.join(dp, f)
            if f.endswith(".desktop"):
                started.add(_exec_program(p))
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or not (st.st_mode & stat.S_IXUSR) or f.endswith((".so", ".sh")) or ".so." in f:
                continue
            runs.append(f)
        found += [(f, os.path.join(dp, f)) for f in runs
                  if not (_HELPER.search(f) or (f.endswith("-bin") and f[:-4] in runs))]
    cands = []                                          # ranked once every .desktop file has been read
    for f, p in found:
        n = _squash(f)
        by_name = (0 if n in want else 1 if any(w in n for w in want)
                   else 2 if len(n) > 2 and any(n in w for w in want) else 3)
        cands.append((f not in started, by_name, p.count(os.sep), p))
    if not cands:
        raise InstallError("couldn't find the program in the archive")
    first = min(c[:2] for c in cands)                   # only the files that could be picked are opened
    return min((not _is_elf(c[3]), c[2], c[3]) for c in cands if c[:2] == first)[2]


def _folder(path: str) -> str:
    """A folder as Settings holds it (R11.1.4, what the user typed or picked), as the path it names:
    `~` and `$VARIABLES` (on Windows `%VARIABLES%` too) expanded, and absolute. The one reading
    of every such folder: the install folder was read this way and the command links folder with
    `~` alone, so one typed as `$HOME/bin` was a folder named `$HOME` under whatever AppKata's
    working directory was, and the link in it (CR1.3-32)."""
    return os.path.abspath(os.path.expandvars(os.path.expanduser(path)))


@dataclass
class Portable:
    """Where and how apps are installed (R4.3.1, R11.1.4, R15.4)."""
    folder: str = ""              # each app gets <folder>/<app>/ (default: platform.apps_dir())
    app_menu: bool = True         # add a .desktop entry / Start-menu shortcut
    stable_name: bool = True      # <App>.AppImage → the versioned file, so launchers survive updates
    command_dir: str = ""         # a folder on PATH for a command link per app ("" = none)
    keep: int = 2                 # older versions kept for a quick rollback
    scope: str = "me"             # Windows: "me" or "everyone" (R15.4)
    folder_everyone: str = ""     # Windows: where apps for everyone go (default C:\Programs)
    motw: bool = False            # Windows: Mark of the Web on downloads (R15.11.1)
    others: sandbox.Own = sandbox.Own()      # AppKata's folders beyond this app's own, for `own` below (the backend's to say)

    @property
    def root(self) -> str:
        if OS == "windows" and self.scope == "everyone":
            return _folder(self.folder_everyone) if self.folder_everyone else apps_dir("everyone")
        return _folder(self.folder) if self.folder else apps_dir()

    @property
    def command_folder(self) -> str:
        """The command links folder as a path (R4.3.1.3), or "" when the app gets no command link."""
        return _folder(self.command_dir) if self.command_dir else ""

    @property
    def own(self) -> sandbox.Own:
        """AppKata's own folders that no sandboxed app is given, beside `root` (R17.3.1): what the
        chips and the launcher are told with it. They are `others`, which whoever knows Settings
        and the other installs fills in, and the folder this app's own command link goes in: the
        command links folder was in no never-shared list, so one set elsewhere than ~/bin could be
        granted, or a tool run in it given it (CR1.5-37). The other install folders AppKata has
        apps in are `others`' to name (CR1.5-45)."""
        return self.others._replace(commands=tuple(dict.fromkeys(c for c in (*self.others.commands, self.command_folder) if c)))


def _where_it_is(rec: dict, portable: "Portable") -> "Portable":
    """`portable` for an app that is installed, `rec` being its record: its install folder is the
    one it was installed into, whatever Settings names now (R4.3.1: an installed app keeps its
    folder through its updates, and only a new install goes to the new one). Every step that
    reads the folder from the options -- the record's root, the launcher's place and the folder it
    protects, which links are AppKata's -- then means the folder the app is in. An update kept the
    files where they were and took the rest from Settings: the record's root became the new
    folder, so uninstalling left every version on disk, and a sandboxed app's launcher was written
    to <new folder>/<app>/run (CR1.3-12)."""
    root = rec.get("root") if rec.get("current") else ""
    return replace(portable, folder=root, folder_everyone=root) if root else portable


def _points_into(link: str, roots: tuple[str, ...]) -> bool:
    """Whether `link` is a symbolic link that leads into one of `roots`: a link AppKata made there
    (R4.3.1.3). One whose target is gone still counts, by where it led. This is the one test of
    "a link AppKata made", for a link it is about to replace and for one it is about to remove: a
    path in an install's record says where AppKata once made a link, not what is there today
    (CR1.3-11: the user's own link at a recorded path was removed by the next update, and by
    uninstalling)."""
    if not os.path.islink(link):
        return False
    dest = os.path.realpath(link) + os.sep
    return any(dest.startswith(os.path.realpath(r) + os.sep) for r in roots if r)


def _remove_links(links: list[str], own: tuple[str, ...]) -> None:
    """Remove the links an install's record names, each only while it is still a link AppKata made
    (:func:`_points_into` `own`, the install folders). Whatever else is at a recorded path now is
    the user's, and stays (R4.3.1.3, R4.7)."""
    for link in links:
        if _points_into(link, own):
            os.remove(link)


def _link_refusal(link: str, own: tuple[str, ...] | None = None) -> str:
    """Why :func:`_link` makes no link at `link`, or "": what is already there is replaced only when
    it is a link, and with `own` (the install folders: a command link's case, R4.3.1.3) only one
    that leads into them: the user's own `~/bin/tool -> /opt/tool` was replaced like any link
    (CR1.5-31)."""
    if os.path.lexists(link) and (not os.path.islink(link) or (own is not None and not _points_into(link, own))):
        from .windows import in_the_way     # (one text for every link's place, a `.cmd` file's and a junction's too)
        return in_the_way(link)
    return ""


def _link(target: str, link: str, own: tuple[str, ...] | None = None) -> str:
    """Point `link` at `target` (relative when they share a folder); returns the link path. Refused
    with an InstallError where :func:`_link_refusal` says why."""
    os.makedirs(os.path.dirname(link), exist_ok=True)
    if why := _link_refusal(link, own):
        raise InstallError(why)
    if os.path.islink(link):
        os.remove(link)
    rel = os.path.relpath(target, os.path.dirname(link)) if os.path.dirname(target) == os.path.dirname(link) else target
    os.symlink(rel, link)
    return link


# Names that never become a command link, whether or not this computer has such a command today
# (R4.3.1.3): a command link is named after an app, and its publisher picks the name. They are the
# commands a sandbox launcher runs by name (sandbox.HOST_COMMANDS), the ones AppKata itself runs by
# name (tests/test_install_review.py collects those from the code and holds them here: gio and
# gtk-launch, which Open on a system package runs, came in without, #689's review, P1-2), the shells
# and interpreters, and the commands that take a password or hold credentials, where a stand-in
# answering in the user's terminal does the most harm. One of them that isn't installed today may
# be tomorrow, and the link would then be ahead of it. The list is short on purpose: any other name
# is refused only while it is a command here (:func:`command_link_refusal`).
RESERVED_COMMANDS = frozenset(sandbox.HOST_COMMANDS) | frozenset((
    "git", "gpg", "pkexec", "flatpak", "snap", "apt", "apt-get", "apt-cache", "apt-config", "apt-mark", "dpkg", "dpkg-deb",
    "dpkg-query", "dnf", "rpm", "systemctl", "unshare", "xdg-open", "xdg-mime", "update-desktop-database", "gnome-software",
    "gio", "gtk-launch", "gsettings",
    "sh", "bash", "dash", "env", "python", "python3",
    "sudo", "su", "doas", "passwd", "ssh", "scp", "sftp", "ssh-add", "ssh-agent", "gpg2"))


def command_link_refusal(name: str, link: str) -> str:
    """Why AppKata makes no command link called `name` at `link` (R4.3.1.3), or "" when it may: the
    name is kept for the system's own commands (:data:`RESERVED_COMMANDS`), or it already is a
    command on this computer -- something elsewhere on the PATH, or in the system's folders,
    answers to it. The app is then installed with its app-menu entry and no command, and the
    install says why (the owner's decision on CR1.5-31: the link put an app named python3, readlink
    or sudo first on the PATH, ahead of the real one). What is at `link` itself doesn't count,
    whatever it is: a link of AppKata's own there is this app's command from an earlier install,
    and anything else there is the user's, which :func:`_link_refusal` answers for (an install or
    update stops at it, :func:`_check_before_placing`). The folders after it are still looked in,
    so a command of that name further on the PATH is found while the app's own link is in place,
    first on it (AppKata's start asks this of a link it made, :func:`refresh_command_link`).
    #689's review, P1-B2: the user's own program at `link`, its folder on the PATH, answered as a
    command, so an install went on without a link where the same file off the PATH stopped it; the
    owner decided that it stops the install either way, as it did before the name check."""
    if name in RESERVED_COMMANDS:
        return f"{name} is a name kept for the system's own command"
    folders = [d for d in os.environ.get("PATH", "").split(os.pathsep) + (sandbox.HOST_PATH + ":/usr/sbin:/sbin").split(":") if d]
    for folder in folders:
        found = shutil.which(name, path=folder)
        if found and not (os.path.realpath(os.path.dirname(found)) == os.path.realpath(os.path.dirname(link))
                          and os.path.basename(found) == os.path.basename(link)):
            return f"{name} is already a command on this computer ({found})"
    return ""


# Windows' own, beside the names above (R15.6): the Command Prompt's built-in commands, for which it never runs a
# file, the shells and the tools AppKata starts by name there, the ones that give or take rights, and the
# device names, which no file can have. Compared without regard to case, as Windows reads a command.
# Windows' OpenSSH tools, the Linux subsystem's commands and the terminal are here by themselves, whatever the
# list above holds for Linux: they are optional parts of Windows, so on a computer without one the name was free,
# and a link of that name answered for a part of Windows that isn't installed (the walk thru of Dec 31, item 28).
WINDOWS_RESERVED_COMMANDS = frozenset({
    "assoc", "break", "call", "cd", "chdir", "cls", "color", "copy", "date", "del", "dir", "echo", "endlocal", "erase", "exit",
    "for", "ftype", "goto", "if", "md", "mkdir", "mklink", "move", "path", "pause", "popd", "prompt", "pushd", "rd", "rem", "ren",
    "rename", "rmdir", "set", "setlocal", "shift", "start", "time", "title", "type", "ver", "verify", "vol",
    "cmd", "powershell", "pwsh", "explorer", "winget", "msiexec", "reg", "regedit", "schtasks", "where", "tar", "curl",
    "wscript", "cscript", "rundll32", "regsvr32", "runas", "icacls", "takeown", "net", "sc",
    "ssh", "scp", "sftp", "ssh-keygen", "ssh-agent", "ssh-add", "ssh-keyscan", "wsl", "wslconfig", "wslg", "bash", "wt",
    "con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))})


def command_link_refusal_windows(name: str, link: str, path: str | None = None, pathext: str | None = None,
                                 isfile=os.path.isfile, samefile=os.path.samefile) -> str:
    """Why AppKata makes no command link `<name>.cmd` at `link` on Windows (R15.6, R4.3.1.3), or "" when it
    may, in :func:`command_link_refusal`'s words: the name is kept for the system's own commands
    (:data:`RESERVED_COMMANDS`, :data:`WINDOWS_RESERVED_COMMANDS`), or a file in a folder of the PATH, or in
    Windows' system folder, already answers to it with one of PATHEXT's endings (`git.exe`, `python3.bat`).
    The file at `link` itself doesn't count. The owner's decision on #407 names no system, and its check was
    Linux's alone: Windows wrote `<app>.cmd` for any name. The command links folder is last on the user's
    PATH there, so such a link shadowed nothing, and it answered for a command that isn't installed (`git`,
    `python3`) and for the reserved names (CR1, #687).

    The PATH and PATHEXT are the ones Windows gives a program it starts for the user from now on, which
    is where R15.6 says the command is found (windows.new_process_variable), and not this AppKata's own:
    a start from a terminal whose PATH held more removed a working link, and the next start from the Start
    menu wrote it again (PR #1085's review, P1-16).

    The link's own file is told by what it is, not by how its path is spelled: a folder of the PATH that
    names the command links folder another way (a junction or a `subst` drive to it, a short name) finds
    the app's own `<name>.cmd`, which is the same file as the one at `link`, as Linux's check takes its
    own link by where the folders lead. Compared as text alone, each start removed the link and the next
    wrote it again (P1-3). A link that isn't written yet is the same file as nothing.

    `path` and `pathext` are Windows' own, and `isfile` and `samefile` the disk's, unless a test gives its
    own."""
    import ntpath
    if name.lower() in RESERVED_COMMANDS or name.lower() in WINDOWS_RESERVED_COMMANDS:
        return f"{name} is a name kept for the system's own command"
    from . import windows
    folders = (windows.new_process_variable("Path") if path is None else path).split(";")
    if path is None:
        folders.append(windows.system_folder())
    endings = [e for e in ((windows.new_process_variable("PATHEXT") if pathext is None else pathext) or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    at = ntpath.normcase(ntpath.normpath(link))

    def the_link(found: str) -> bool:
        if ntpath.normcase(ntpath.normpath(found)) == at:
            return True
        try:
            return bool(samefile(found, link))
        except OSError:             # nothing is at `link`, or one of the two can't be asked: not shown to be the link
            return False
    for folder in folders:
        folder = folder.strip().strip('"')
        if not folder:
            continue
        for ending in endings:
            found = os.path.join(folder, name + ending)
            if isfile(found) and not the_link(found):
                return f"{name} is already a command on this computer ({found})"
    return ""


def _safe(v: str) -> str:
    """A version as one name, or a part of one, in an app's folder (R4.3.1): a version's own
    folder, the version in an AppImage's file name, the folder an AppImage is extracted to
    (sandbox.extracted_dir). Never empty, and never starting with a dot: the dots were kept, so
    a release whose version was `..` had the install folder itself for its version's folder, and
    :func:`_place` emptied it, every app AppKata installed; `.` was the app's own folder, with its
    kept versions (CR1.3-9). A version is what the host that answers as the forge says it is."""
    s = re.sub(r"[^A-Za-z0-9._+-]+", "_", v or "unknown")
    if s.startswith("."):
        s = "_" + s
    if OS == "windows":
        from .windows import safe_name
        s = safe_name(s)
    return s


# What AppKata keeps in an app's folder beside its versions' folders: the link to the current
# version (R4.3.1.2; a junction on Windows, R15.5) and a sandboxed app's launcher (R17.4), whose
# name on Windows is the junction an app for everyone's shortcut starts it through (R15.5).
_KEPT_NAMES = ("current", "run")
# How the folders AppKata makes beside a version's own end, while it places one (:func:`_place`):
# the version being unpacked, and the one whose place it takes, set aside (:func:`_aside`).
_KEPT_ENDS = (".new", ".old")


def _version_folder(version: str) -> str:
    """The name of the folder one version of an archive is unpacked into (R4.3.1): the version as a
    name (:func:`_safe`), with `_` before one that is a name AppKata keeps in the app's folder
    itself (:data:`_KEPT_NAMES`), in any case, as Windows compares names (R15.16). A release whose
    version was the word "current" asked for its folder at the link's own place, and one named
    "run" at the launcher's: the first couldn't be installed, the second couldn't be installed
    sandboxed, or sandboxed after (CR1.3-47). And with `_` after one that ends as the folders made
    while a version is placed do (:data:`_KEPT_ENDS`): installing 2.0 began by removing what was at
    `2.0.new`, and what was at `2.0.old` next, so a version named 2.0.new or 2.0.old was deleted
    there, kept or in use, whether or not the install then succeeded. An AppImage's version is in
    its file's name, which is none of these."""
    name = _safe(version)
    if name.lower() in _KEPT_NAMES:
        name = "_" + name
    if name.lower().endswith(_KEPT_ENDS):
        name += "_"
    return name


def _file_name(name: str) -> str:
    """The name a release's file is downloaded and kept under: its own, as one file name. The name
    is the release author's text (a GitLab release link's is free text, a Gitea or Forgejo
    attachment's is its uploader's, and a host that answers as a forge sends what it likes), and it
    was used as a path as it came: `../../../x.tar.gz` was downloaded over a file three folders
    above the app's download folder, moved to a place outside the app's folder with the executable
    bit set, and deleted there when the install failed; a name starting with `/` dropped
    AppKata's folder altogether (CR1.3-8).

    So every path is made from what this returns: the part after the last `/` or `\\` (both, on
    every system: a release is made for all of them). What is left is refused when it is no file's
    name: empty, `.` or `..`; one starting with a dot (a hidden file, and never an installable
    one); one holding a control character; on Windows one it reserves or can't hold (R15.16; a
    `:` among them, which names a drive or a stream of another file)."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    bad = not base or base.startswith(".") or bool(_CONTROL.search(base))
    if OS == "windows" and not bad:
        from .windows import safe_name
        bad = safe_name(base) != base
    if bad:
        raise InstallError(f"the release's file has a name that can't be used ({one_line(name or '')[:120]!r}); "
                           "nothing was installed")
    return base


def _in_folder(folder: str, name: str) -> str:
    """`name` as a path directly in `folder`, refused when the two joined are anywhere else. Every
    name that reaches a path here is cleaned where it comes in (:func:`_file_name`, :func:`_safe`);
    this is the check at the place of use, before anything is written, moved or deleted there, so
    a name that got past them some day stops here."""
    path = os.path.join(folder, name)
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(folder):
        raise InstallError(f"{name!r} isn't a name in {folder}; nothing was installed")
    return path


def _extract(kind: str, file: str, dest: str) -> None:
    os.makedirs(dest)
    if kind == "tarball":
        with tarfile.open(file) as tf:
            tf.extractall(dest, filter="data")
        return
    import zipfile
    if OS == "windows":
        from .windows import long_path
        dest = long_path(dest)          # deep archives (R15.16)
    with zipfile.ZipFile(file) as z:
        for m in z.infolist():          # no paths outside the folder
            if m.filename.startswith(("/", "\\")) or ".." in m.filename.replace("\\", "/").split("/"):
                raise InstallError(f"unsafe path in the archive: {m.filename}")
        for m in z.infolist():          # zipfile drops Unix permissions; keep the executable bit
            path = z.extract(m, dest)
            mode = (m.external_attr >> 16) & 0o777
            if mode and not m.is_dir():
                os.chmod(path, mode)


def _appimage_name(asset_name: str, version: str, versioned: bool = False) -> str:
    """The file name one version of an AppImage is kept under (R4.3.1): the release's own when it
    holds the version (`LocalSend-1.18.2-x86_64.AppImage`) or a version in a spelling of its own
    (a number with a dot in it: `Tool-26.11.AppImage` of the release 2026.11), else that name
    with the version added (`Tool-x86_64.AppImage` -> `Tool-x86_64-2.0.AppImage`). `versioned`
    adds it whatever the name holds: :func:`_place` asks for that when the name is another
    version's. Many projects release every version under one name, and each update then replaced
    the installed version's file with its own: nothing was kept to go back to (CR1.3-13)."""
    holds = version and re.search(rf"(?<![0-9])(?<![0-9]\.){re.escape(version)}(?!\.?[0-9])", asset_name)
    if not versioned and (holds or re.search(r"[0-9]\.[0-9]", asset_name)):
        return asset_name
    stem, ext = os.path.splitext(asset_name)
    return f"{stem}-{_safe(version)}{ext}"


def _file_stem(app: dict, target: str) -> str:
    """The app's name in the name of a file AppKata names after it: `LocalSend.AppImage`, the stable
    name (R4.3.1.2) and the one file of an app that updates itself (R4.10.2), and a portable Windows
    program's `.exe`. It is the name's ASCII letters and digits. An app whose name has none
    (日本語アプリ) got a file named just `.AppImage` or `.exe`: hidden on Linux, and no name at all.
    It gets the app's id (:func:`app_id_of`), which is the name of its folder, `target`
    (CR1.3-39). On Windows it is never a device's name (R15.16), as the app's folder and its
    Start-menu shortcut aren't: an app named Con, Aux or COM 1 had its portable program kept as
    `Con.exe`, which Windows reads as the console."""
    stem = re.sub(r"[^A-Za-z0-9]+", "", app["name"]) or os.path.basename(target)
    if OS == "windows":
        from .windows import safe_name
        stem = safe_name(stem)
    return stem


def _not_anothers(path: str, others: tuple[str, ...]) -> str:
    """`path`, the place a version's name gives it, or the first of that name with `_2`, `_3`...
    after it (before an AppImage's extension) that is the place of none of the app's other
    versions, `others`. A version's name in a path isn't the version (:func:`_safe`): 1.0 beta and
    1.0_beta are both `1.0_beta`, `current` and `_current` both `_current`, and on Windows 1.0-RC
    and 1.0-rc are one folder. The later one was unpacked over the earlier, which was then no
    longer there to go back to, and its entry among the kept versions named the later one's files
    (CR1.3-52). The record keeps each version's path, so nothing reads a version back from a name."""
    same = (lambda x: os.path.normcase(x).lower()) if OS == "windows" else (lambda x: x)
    taken = {same(o) for o in others}
    stem, ext = os.path.splitext(path) if path.lower().endswith(".appimage") else (path, "")
    n, free = 1, path
    while same(free) in taken:
        n += 1
        free = f"{stem}_{n}{ext}"
    return free


def _aside(path: str) -> str:
    """Where :func:`_swap_in` keeps what was at `path` until the install has succeeded."""
    return path + ".old"


def _swap_in(staging: str, dest: str) -> None:
    """Put what was made at `staging` at `dest`. What is at `dest` already is the installed version
    -- an app that updates itself has one fixed name (R4.10.2), and a version installed again has
    its own -- and it is set aside (:func:`_aside`), not deleted: R4.6 keeps the previous version's
    files until the update succeeds. :func:`install` removes it once the record is stored, and
    :func:`_undo_portable` puts it back when a later step fails. A failure here puts it back at
    once (CR1.3-13: the installed version was deleted first, and the new one placed after)."""
    aside = _aside(dest)
    _remove_path(aside)                         # one that a crash left
    had = os.path.lexists(dest)
    if had:
        os.replace(dest, aside)
    try:
        os.replace(staging, dest)
    except BaseException:
        if had:
            os.replace(aside, dest)
        raise


def _place(kind: str, file: str, app: dict, target: str, version: str, asset_name: str, fixed: bool = False,
           others: tuple[str, ...] = ()) -> dict:
    """Put one version in the app's folder (R4.3.1): {version, path, exec} where path is
    the versioned file or folder and exec is relative to the app folder. `fixed`: an app that
    updates itself gets <App>.AppImage or an "app" folder instead (R4.10.2). `others`: where the
    app's other versions are, none of which this one may take the place of.

    All or nothing: the version is made beside its place and renamed into it (:func:`_swap_in`),
    so a download that can't be moved or unpacked leaves what is installed as it was."""
    os.makedirs(target, exist_ok=True)
    names = [app["name"], app.get("repo", "").rsplit("/", 1)[-1]]
    if kind == "appimage":
        dest = _in_folder(target, _file_stem(app, target) + ".AppImage" if fixed else _appimage_name(asset_name, version))
        if not fixed and dest in others:        # another version's own file, whatever the name seems to hold
            dest = _not_anothers(_in_folder(target, _appimage_name(asset_name, version, versioned=True)), others)
        staging = dest + ".new"
        _remove_path(staging)
        try:
            shutil.move(file, staging)
            os.chmod(staging, 0o755)
            _swap_in(staging, dest)
        except BaseException:
            _remove_path(staging)
            raise
        return {"version": version, "path": dest, "exec": os.path.basename(dest)}
    vdir = _in_folder(target, "app") if fixed else _not_anothers(_in_folder(target, _version_folder(version)), others)
    staging = vdir + ".new"
    _remove_tree(staging)                       # one that a crash left
    try:
        if kind == "exe":                      # a portable Windows program
            os.makedirs(staging)
            exe = os.path.join(staging, _file_stem(app, target) + ".exe")
            shutil.move(file, exe)
        else:
            _extract(kind, file, staging)
            exe = _find_exe(staging, names) if OS == "windows" else _find_executable(staging, names)
        _swap_in(staging, vdir)
    except BaseException:                  # an archive that can't be unpacked, has no program or can't be put in
        _remove_tree(staging)              # place: nothing of it stays (CR1.3-15)
        raise
    return {"version": version, "path": vdir, "exec": os.path.relpath(exe.replace(staging, vdir, 1), target)}


def _apply_kind(rec: dict, app: dict, portable: "Portable", kind: str, target: str, prev: dict) -> "Portable":
    """The app's kind (R17.3.3), decided from the version just placed, before the launcher and the
    app-menu entry are written (review 2, F4: "a command link and no menu entry" decided it before,
    which Settings' defaults never produced, so every tool ran Strict and saw nothing).

    `rec["appKind"]` records what the download says ("cli" or "gui"; the previous version's when this
    one can't tell). The user's own choice, `app["cliKind"]`, wins over it. With the kind known, the
    caller's `app["sandbox_for_kind"](is_cli)` gives the grant set to bake in (an unreviewed tool gets
    the cli-tool template), and a command-line tool gets no menu entry when the menu option came
    from Settings' default rather than from the user or a Trust (`app["menuFromDefault"]`)."""
    if OS != "linux" or kind not in ("appimage", "tarball"):
        return portable
    detected = appkind.detect(kind, rec["current"], target) or prev.get("appKind")
    if detected:
        rec["appKind"] = detected
    is_cli = (app.get("cliKind") or detected) == appkind.CLI
    if callable(app.get("sandbox_for_kind")):
        app["sandbox"] = app["sandbox_for_kind"](is_cli)
    if is_cli and app.get("menuFromDefault") and portable.app_menu:
        portable = replace(portable, app_menu=False)
    return portable


def _leave_fixed_layout(cur: dict, target: str) -> dict:
    """The current version of an app that updated itself (R4.10.2: one fixed-name file or an `app`
    folder), renamed into the versioned layout as AppKata starts updating it -- because it now runs
    sandboxed and can't update itself (R17.12; review 2, F3). An AppImage's fixed name is exactly where
    the versioned layout's stable-name link goes, so left in place it stopped the update ("exists and
    isn't a link"). Returns the entry as it is now, kept with the version it was."""
    path = cur.get("path", "")
    if path.lower().endswith(".appimage") and os.path.isfile(path) and not os.path.islink(path):
        stem = os.path.basename(path)[:-len(".AppImage")]
        new = os.path.join(target, f"{stem}-{_safe(cur.get('version', ''))}.AppImage")
        if not os.path.lexists(new):
            os.replace(path, new)
            return {**cur, "path": new, "exec": os.path.basename(new)}
    return cur


def _enter_fixed_layout(rec: dict, app: dict, portable: "Portable", target: str) -> tuple[list[dict], tuple[str, str, str]]:
    """The reverse of :func:`_leave_fixed_layout`: an app in version folders goes back to the
    fixed-name layout of R4.10.2 (one `<App>.AppImage`, or an `app` folder), as its sandbox is
    turned Off and it updates itself again (R4.10.5, R17.12; the owner's decision on CR1.11-41:
    nothing moved it back, so its own updater found version folders, a stable link and kept
    versions it knew nothing of). The current version is renamed to the fixed name and the record
    says so; `rec` is changed, nothing is stored. A kept version at that name (the `app` folder
    the app had before AppKata updated it) is set aside for it, as :func:`_swap_in` does.

    Returns what the caller removes once the record is stored (:func:`_forget`: the kept versions,
    where they are now), and (the fixed name, the name before, what was set aside or ""), to take
    back if a later step fails. Refused, before anything is changed, when something else is at the
    fixed name: neither a link AppKata made nor one of the app's own versions."""
    cur, kept, own = rec["current"], rec.get("kept", []), (portable.root, os.path.dirname(target))
    appimage = cur["path"].lower().endswith(".appimage") and not os.path.isdir(cur["path"])
    fixed = os.path.join(target, _file_stem(app, target) + ".AppImage" if appimage else "app")
    aside = ""
    if fixed != cur["path"]:
        if os.path.lexists(fixed) and not _points_into(fixed, own) and fixed not in [k["path"] for k in kept]:
            raise InstallError(f"{fixed} is where the app's own file goes, and something else is there; not replacing it")
        _remove_links(rec.get("links", []), own)        # the stable link is exactly where an AppImage's fixed name is
        _swap_in(cur["path"], fixed)
        aside = _set_aside({"path": fixed})
    inner = os.path.relpath(os.path.join(target, cur["exec"]), cur["path"])        # the program, inside an unpacked archive
    rec.update(current={**cur, "path": fixed, "exec": os.path.normpath(os.path.join(os.path.basename(fixed), inner))},
               kept=[], selfUpdating=True)
    return [k for k in kept if k["path"] != fixed] + ([{"path": aside}] if aside else []), (fixed, cur["path"], aside)


# _activate removes and re-creates the stable link, the menu entry, the command link and the
# launcher; two of them at once (the startup heal pass on its thread and a sandbox change on the UI
# thread, or an install on a worker) raced on the links -- "File exists: '1.0' -> .../current" --
# and the loser's regeneration was skipped (round five, found by tests/test_sandbox_threads.py).
_ACTIVATE_LOCK = threading.RLock()


def _as_its_row_is(db: DB, app: dict) -> dict:
    """The app as it was handed to an install, with the icon its row names now: what the menu entry's icon is
    copied from when the entry is written (:func:`_write_menu_icon`; R4.3.1.1).

    `app` is the catalog's snapshot from the moment Update was clicked, and the entry is written after the
    download and the wait for the install's turn. A Sync in between that brought the icon as another kind
    (`icon.png`, now `icon.svg`) had removed the snapshot's file: the entry was written with no icon, and the
    earlier copy, still good, was removed as no file of the new record (pass 5 of #1096's review, P5-17; its
    question 6: B). A row that names no icon leaves the snapshot's, whose file is read or isn't as before."""
    try:
        row = db.one("SELECT icon FROM apps WHERE url=?", (app["url"],))
    except Exception as e:      # noqa: BLE001 (no icon is worth an install's failure: the snapshot's is tried)
        log.warning("couldn't read the icon %s's row names now: %s", app.get("name", app["url"]), e)
        return app
    icon = (row or {}).get("icon")
    if not icon:
        return app
    return {**app, "icon": icon if os.path.isabs(icon) else os.path.join(data_dir(), icon)}


def _activate(rec: dict, app: dict, portable: "Portable", target: str) -> None:
    """Point the stable name, the app-menu entry and the command link at rec["current"]."""
    if OS == "windows":
        return _activate_windows(rec, app, portable, target)
    with _ACTIVATE_LOCK:
        _activate_linux(rec, app, portable, target)


def _activate_linux(rec: dict, app: dict, portable: "Portable", target: str) -> None:
    cur, app_id = rec["current"], app_id_of(rec, app)
    own = (portable.root, os.path.dirname(target))
    _remove_links(rec.get("links", []), own)      # the previous version's links
    rec["links"] = []
    # The app-menu entries the record names (AppKata's own, by name and folder), and the scripts they
    # start, leave the record here. One written below comes back into it; one that isn't -- the
    # option was turned off, or the new version is a command-line tool -- is removed there, not just
    # forgotten: it stayed in the desktop's menu, in no record, past uninstall (CR1.3-14).
    entries = [f for f in rec.get("files", []) if _is_menu_file(f)]
    rec["files"] = [f for f in rec.get("files", []) if f not in entries]
    run = os.path.join(target, cur["exec"])
    if portable.stable_name and OS != "windows":       # symlinks need extra rights on Windows
        if cur["path"].lower().endswith(".appimage"):      # LocalSend.AppImage → LocalSend-1.18.2-x86_64.AppImage
            stable = os.path.join(target, _file_stem(app, target) + ".AppImage")
            if stable != cur["path"]:
                run = _link(cur["path"], stable)
                rec["links"].append(stable)
        else:                                               # <app>/current → <app>/<version>
            link = _link(cur["path"], os.path.join(target, "current"))
            rec["links"].append(link)
            run = os.path.join(link, os.path.relpath(os.path.join(target, cur["exec"]), cur["path"]))
    # The sandbox launcher (R17.4): when the app is sandboxed, the app-menu entry and the command link
    # point at ~/bin/apps/<app>/run, not the program itself, so every way AppKata starts it is sandboxed.
    launch_target = _sandbox_launcher(rec, app, portable, target, run) or run
    rec["exec"] = launch_target
    if target not in rec["files"]:
        rec["files"].insert(0, target)
    if rec.get("selfInstalled"):          # AppKata's own appkata.desktop points at the stable link (R2.11.3.1)
        pass
    elif portable.app_menu:               # the entry starts the app through a script in AppKata's own folder (#685)
        rec["files"].append(_write_menu_link(launch_target, app_id))
        # the entry's icon is a file of its own, beside its script: never the cache's, which a Sync may remove (P4-33)
        icon = _write_menu_icon(app_id, app.get("icon") or "")
        if icon:
            rec["files"].append(icon)
        rec["files"].append(_desktop_entry(app_id, app["name"], _menu_link_path(app_id), icon,
                                           app.get("summary", ""), launcher=launch_target != run))
    for old in entries:
        if old not in rec["files"]:
            _remove_path(old)
    rec.pop("commandRefused", None)
    if portable.command_dir:
        # The command is named after the app, so its publisher picks the name: none is made for a name
        # that is already a command here, or a reserved one, and the record says why (R4.3.1.3). The
        # option stays as chosen, so the command comes once the name is free. Never an error: the
        # app is installed either way, with its app-menu entry.
        #
        # Nor is a place the user has taken (a file, or a link that isn't AppKata's) an error here:
        # the record says why there is no link, and the place is left alone. An install, an update
        # and a switch to a kept version stop at such a place before they change anything
        # (_check_before_placing), whatever the PATH (#689's review, P1-B2), so it is the reason
        # here too. By this step the launcher is rewritten, and the launcher is the
        # enforcement (R17.4): a sandbox change and the startup pass, which come straight here,
        # stopped with the new launcher and menu entry on disk and their record not stored, so
        # AppKata started the app by the old record (CR1.3-46), and taking a failed install back
        # stopped half-way at the same place.
        link = os.path.join(portable.command_folder, app_id)
        if why := _link_refusal(link, own) or command_link_refusal(app_id, link):
            rec["commandRefused"] = why
            log.info("no command link %s: %s", link, why)
        else:
            rec["links"].append(_link(launch_target, link, own))
    rec["options"] = {"appMenu": portable.app_menu, "commandLink": bool(portable.command_dir), "stableName": portable.stable_name}


def _sandbox_launcher(rec: dict, app: dict, portable: "Portable", target: str, prog: str) -> str:
    """Generate (or remove) the per-app sandbox launcher and return its path, or "" when the app runs
    Off (R17.4, R17.7). The resolved grant set is `app["sandbox"]`, baked in by the backend;
    an absent/Off/unsupported sandbox leaves the program running directly, as before. Whether this
    system can sandbox is the backend's to decide: an app that has a launcher keeps it on a broken
    host (R17.10; review 2, F16: a missing tool here removed it)."""
    app_id = app_id_of(rec, app)
    gs = app.get("sandbox")
    lp = sandbox.launcher_path(app_id, portable.root)
    if OS != "linux" or not gs or sandbox.level_of(gs) == "off":
        rec.pop("sandbox", None)
        rec.pop("sandboxLeads", None)
        rec.pop("launcher", None)
        if os.path.exists(lp):
            os.remove(lp)
        if OS == "linux":
            sandbox.remove_identity(app_id)        # the marker goes with the launcher (R10, round four R4-7)
            sandbox.revoke_documents(app_id)       # and what it was handed as a Standard app is taken back (R17.14)
        return ""
    # What the document portal holds for the app's identity is taken back when the app leaves
    # Standard, and before an install that had no launcher is given one: the holder of an identity
    # starts with nothing an earlier one was handed, also where the uninstall couldn't ask the
    # portal (R17.14; CR1.5-25). It costs nothing for an app that was handed nothing.
    # An update's record carries the launcher of the record before it (install()), so it is no
    # first launcher and takes nothing back (CR1.5-56).
    if not rec.get("launcher") or not sandbox.uses_bus(gs):
        sandbox.revoke_documents(app_id)
    appdir, exec_rel, appimage_path = _launcher_program(rec, target)
    # Where each granted folder leads is judged when its grant is, and kept in the record: a folder
    # the record has an answer for keeps it in every launcher written again (an update, a switch,
    # AppKata's start, the user's own Save of the sandbox), and only a folder with none is asked
    # now -- at the install that takes the grant, at an app's first launcher, and at the Save that
    # adds the folder. A folder taken out of the set loses its answer with that Save, so granting
    # it again judges it anew. Asked at each writing, a link an app had put on a grant's way became
    # the folder's place at AppKata's next start (R17.4; CR1.5-53); asked for every folder at each
    # Save, it became that at the user's next Save made for any other reason (the owner's decision
    # of 2026-11-26 on #735).
    leads = sandbox.folder_leads(gs, rec.get("sandboxLeads"))
    launcher = sandbox.write_launcher(app_id, app["name"], portable.root, appdir, exec_rel, gs, appimage_path, portable.own, leads)
    if app.get("url"):
        sandbox.record_home_owner(app_id, app["url"])      # the home outlives an uninstall that keeps it (F19)
    rec["sandbox"] = sandbox.to_json(gs)
    rec.pop("sandboxLeads", None)
    if leads:
        rec["sandboxLeads"] = leads
    rec["launcher"] = launcher
    return launcher


def _launcher_program(rec: dict, target: str) -> tuple[str, str, str | None]:
    """(appdir, program relative to it, the kept .AppImage or None) the launcher runs for the
    current version: an AppImage is extracted and run through AppRun (R17.7), a tarball as it is."""
    cur = rec["current"]
    if cur["path"].lower().endswith(".appimage"):
        appdir = sandbox.extracted_dir(target, cur["version"])
        return appdir, sandbox.appimage_exec(appdir), cur["path"]
    return cur["path"], os.path.relpath(os.path.join(target, cur["exec"]), cur["path"]), None


def launcher_is_current(rec: dict, app: dict, portable: "Portable") -> bool:
    """Whether the launcher on disk is the one AppKata would write today for this app and grant
    set (`app["sandbox"]`). The launcher is the enforcement (R17.4), and only an install, an update
    or a sandbox change rewrote it, so one written by an older AppKata -- before a launcher fix --
    kept running as written (round four, R4-4); the startup pass uses this to catch up, and it
    restores a hand-edited launcher the same way. False when there is no launcher or no grant set.
    Where a granted folder leads is no part of the question: the launcher holds where it led when
    its grant was judged, which the record keeps (`sandboxLeads`), so a link made on a grant's way
    since makes no launcher stale (CR1.5-53).
    The launcher is compared as the bytes it is written as, its paths UTF-8 or not (#689's review,
    P4-1)."""
    lp = rec.get("launcher")
    gs = app.get("sandbox")
    if not lp or not os.path.exists(lp) or not gs or not rec.get("current") or not rec.get("target"):
        return False
    portable = _where_it_is(rec, portable)
    appdir, exec_rel, appimage_path = _launcher_program(rec, rec["target"])
    want = os.fsencode(sandbox.launcher_text(app_id_of(rec, app), app["name"], portable.root, appdir, exec_rel, gs, appimage_path, portable.own,
                                             rec.get("sandboxLeads")))
    try:
        with open(lp, "rb") as f:
            if f.read() != want:
                return False
    except OSError:
        return False
    # ... and the files it calls by path: an older AppKata's shim or marker is as stale (review 2, F5)
    return sandbox.helpers_current(app_id_of(rec, app), gs)


def _activate_windows(rec: dict, app: dict, portable: "Portable", target: str) -> None:
    """Windows (R15.5, R15.6): `current` is a directory junction, the app menu entry a
    Start-menu shortcut made once (for everyone, with administrator rights), the command link a .cmd.

    The all-users shortcut starts the program through `run`, a junction of its own
    (:func:`_start_link`), so no update has to make it again: only an administrator can."""
    from . import windows
    cur, app_id = rec["current"], app_id_of(rec, app)
    for l in rec.get("links", []):
        windows.remove_link(l)
    rec["links"] = []
    run = os.path.join(target, cur["exec"])
    if portable.stable_name and os.path.isdir(cur["path"]):
        link = os.path.join(target, "current")
        windows.make_junction(cur["path"], link)
        rec["links"].append(link)
        run = os.path.join(link, os.path.relpath(os.path.join(target, cur["exec"]), cur["path"]))
    rec["exec"] = run
    if target not in rec.setdefault("files", []):
        rec["files"].insert(0, target)
    want = []
    if portable.app_menu:
        elevated = portable.scope == "everyone"
        start = _start_link(rec, target) if elevated else run
        lnk = _shortcut_path(rec, app["name"], app_id, portable.scope, target, start)
        old = next((x for x in rec.get("shortcuts", []) if x["path"] == lnk), None)
        if not old or old.get("target") != start or not os.path.exists(lnk):
            try:
                windows.make_shortcut(lnk, start, elevate=elevated, description=app.get("summary", ""), folder=target)
            except windows.Declined:        # the prompt for the all-users Start menu, declined: a cancel, and no
                raise Cancelled() from None     # failure (R15.2; CR1, #347); what was placed is taken back (_undo_portable)
            except OSError as e:
                raise InstallError(f"couldn't add the Start-menu shortcut: {e}") from None
        want.append({"path": lnk, "elevated": elevated, "target": start})
    # The record names what is in the Start menu at every step: the shortcut made above, and each old one until it is
    # removed. A removal can stop here (its prompt declined, R15.2), and the take-back goes by this list: it named the
    # old shortcuts alone until all were removed, so one the stopped update had made, with administrator rights, was
    # in no record and no take-back or uninstall removed it (#780's review, P1-5).
    old = [x for x in rec.get("shortcuts", []) if x["path"] not in [w["path"] for w in want]]
    rec["shortcuts"] = want + old
    for x in old:
        _remove_shortcut(x, target)
        rec["shortcuts"] = [y for y in rec["shortcuts"] if y is not x]
    shims = []
    rec.pop("commandRefused", None)
    if portable.command_dir:
        # No command link for a name that is a command here already, or a reserved one, as on Linux (R4.3.1.3,
        # R15.6; CR1, #687). A program whose path the Command Prompt's code page can't write, by its short names
        # either, gets none as well. The record says why, and the app is installed either way, with its
        # shortcut. Something of the user's at the link's place is an error.
        if why := command_link_refusal_windows(app_id, os.path.join(portable.command_folder, app_id + ".cmd")):
            rec["commandRefused"] = why
            log.info("no command link for %s: %s", app_id, why)
        else:
            try:
                shims.append(windows.write_shim(portable.command_folder, app_id, run))
            except windows.NoCommandLink as e:
                rec["commandRefused"] = str(e)
                log.info("no command link for %s: %s", app_id, e)
            except FileExistsError as e:
                raise InstallError(str(e)) from None
    for old in rec.get("shims", []):
        if old not in shims:
            windows.remove_shim(old)
    rec["shims"] = shims
    rec["options"] = {"appMenu": portable.app_menu, "commandLink": bool(portable.command_dir), "stableName": portable.stable_name}


def _start_link(rec: dict, target: str) -> str:
    """The path an app for everyone's Start-menu shortcut starts its program by (R15.5): through
    `run`, a junction in the app's folder that leads to the folder the current version's program
    is in, made or pointed there now. Returns `<app's folder>\\run\\<Program>.exe`.

    The all-users shortcut is made and changed with administrator rights only, so the path it
    holds must outlast every update. It held the program's path as it was at the install, which
    changes with the version whenever the archive's own folder is named after it
    (`current\\tool-1.0\\tool.exe`, then `current\\tool-2.0\\tool.exe`) and at every update
    with the stable name off, which has no `current`: each such update made the shortcut again,
    with a UAC prompt, where R15.4.2 said "UAC at install and uninstall only" (CR1, #799). The
    junction is the user's to point anew, as `current` is, in a folder only the user and
    administrators can change (R15.4.3); it is one of the record's links, and goes and comes
    with them. What is left to change the shortcut is the program's own file name, and R15.4.2
    names it."""
    from . import windows
    program = os.path.join(target, rec["current"]["exec"])
    link = os.path.join(target, "run")          # no version's folder has that name (_KEPT_NAMES)
    try:
        windows.make_junction(os.path.dirname(program), link)
    except OSError as e:
        raise InstallError(f"couldn't add the Start-menu shortcut: {e}") from None
    rec["links"].append(link)
    return os.path.join(link, os.path.basename(program))


def _shortcut_path(rec: dict, name: str, app_id: str, scope: str, target: str, run: str) -> str:
    """Where an app's Start-menu shortcut goes (R15.5): `<Name>.lnk`, or `<Name> (<id>).lnk` when
    the first is a shortcut that isn't this app's, each as Windows takes the name for that Start
    menu (windows.shortcut_name). `target` is the app's folder, `run` the program the shortcut
    is to start.

    Everything else of an install is kept by its id, and the shortcut by the app's name, which
    two Sources' apps can share and the user's own shortcut can have: the second app's install
    wrote over the first one's shortcut, and each one's uninstall removed the one the other still
    recorded (CR1, #320). A shortcut is this app's when it starts a program in the app's own
    folder (windows.shortcut_is_for), and AppKata writes only where nothing is or such a one is.
    The place its record names comes first, so an app keeps the name it was given, also once the
    other app of that name is gone: one that is there and starts `run`, as the record says, is
    not written again, and so not read.

    For everyone, the shortcut the record names is kept whatever the app is called now, while it
    is there and the app's own. The place was made from the name as it is at each update, and
    the recorded one counted only as one of the two places that name gives: an app its project
    renamed ("Tool" to "Tool Pro") had `Tool Pro.lnk` made and `Tool.lnk` deleted at its next
    update, each with a prompt for administrator rights, for a program with the same file name,
    where R15.4.2 has UAC at install and uninstall only (CR1, #811). It takes the new name when
    the app is installed again. A shortcut of the user's own Start menu follows the name: making
    and removing one there asks for nothing."""
    from . import windows
    try:        # the all-users Start menu is where Windows says it is, never where the environment does (CR1, #784)
        menu = windows.start_menu(scope)
    except OSError as e:
        raise InstallError(f"couldn't add the Start-menu shortcut: {e}") from None
    places = [os.path.join(menu, windows.shortcut_name(n, scope) + ".lnk") for n in (name, f"{name} ({app_id})")]
    had = {x["path"]: x for x in rec.get("shortcuts", [])}
    if scope == "everyone":
        for lnk, x in had.items():
            if (x.get("elevated") and lnk not in places and os.path.normcase(os.path.dirname(lnk)) == os.path.normcase(menu)
                    and os.path.lexists(lnk) and (x.get("target") == run or windows.shortcut_is_for(lnk, target))):
                return lnk
    for lnk in [p for p in places if p in had] + places:
        if not os.path.lexists(lnk) or (lnk in had and had[lnk].get("target") == run) or windows.shortcut_is_for(lnk, target):
            return lnk
    raise InstallError(f"couldn't add the Start-menu shortcut: {places[0]} and {places[1]} are there and aren't this app's; not replacing them")


def _remove_shortcut(x: dict, target: str) -> None:
    """Remove a Start-menu shortcut a record names (R15.5), or stop: an app for everyone has its
    shortcut deleted with administrator rights, and declining that prompt cancels what asked for
    it (R15.2), as a shortcut that couldn't be deleted fails it. The answer was dropped: an
    uninstall whose prompt was declined went on to remove the app and its record, and the
    shortcut stayed in every account's Start menu, for an administrator to delete (CR1, #347).
    `target` is the app's folder: a shortcut that starts no program in it is another's by now,
    and stays (CR1, #320)."""
    from . import windows
    try:
        code = windows.remove_shortcut(x["path"], x.get("elevated", False), folder=target)
    except (OSError, TimeoutError) as e:
        raise InstallError(f"couldn't remove the Start-menu shortcut {x['path']}: {e}") from None
    if code == 1223:
        raise Cancelled()
    if code:
        raise InstallError(f"couldn't remove the Start-menu shortcut {x['path']} with administrator rights")


def _secure_target(portable: "Portable", target: str, prev: dict) -> None:
    """Apps for everyone live in folders only their owner and administrators can change (R15.4.3).
    `prev` is the app's stored record: one with a current version names `target`, the folder the
    app is in. With none this is a first install, which makes the folder: one already there is
    refused, and so is either folder as a link (CR1, #338). The folder a first install made goes
    again when the install fails or is cancelled (:func:`_undo_portable`), so the next try isn't
    refused for the last one's folder.

    The Programs folder itself is Administrators', so that every account may install into it: it
    is made with administrator rights, before anything is placed (CR1, #343), and declining that
    prompt cancels the install (R15.2). One that is already there is used as it is or refused,
    never changed (CR1, #793)."""
    if OS != "windows" or portable.scope != "everyone":
        return
    from . import windows
    try:
        windows.secure_folder(portable.root, root=True)
        windows.secure_folder(target, root=False, recorded=bool(prev.get("current")))
    except windows.Declined:
        raise Cancelled() from None
    except (PermissionError, OSError) as e:
        raise InstallError(str(e)) from None


def _run_installer(app: dict, file: str, sha256: str, kind: str, exe_kind: str, portable: "Portable", prev: dict, tmpdir: str,
                   declared: list[str] | None = None, installed=None) -> dict:
    """Run a Windows installer for the app's scope, and find the Uninstall entry it made (R15.7, R15.8).
    `installed()` is called once the installer has ended well, before its entry is looked for: from then on the
    app is installed, whatever fails after.
    `declared` is the silent arguments the project's manifest gives for this file (manifest.silent, R2.7.1).
    `sha256` is the downloaded file's, as AppKata checked it: an installer started with administrator
    rights is started from a copy that is held to it, and any other from the download itself, held
    open and read against it once more, until the installer exits (R15.7.5)."""
    from . import windows
    scope = portable.scope if portable.scope in windows.scopes(kind, exe_kind) else "me"
    # An installer of a kind that can be asked for either scope may still decide for itself: WinMerge's Inno Setup
    # takes `/CURRENTUSER` and asks Windows for administrator rights all the same (its script allows no other
    # scope), and another installs for one account whatever it is asked. AppKata can't read that from the file, so
    # each run reports what the installer did with the scope it was asked for (`installerDid`, below), which is
    # kept with the app's options as two facts of the installer (windows.install_facts) and shown in the dialog's
    # Install for row before the next run (R15.7.2; CR1, #977, and the walk thru of Dec 31, item 3). The installer is asked for the scope the user chose, also one the
    # row warns of: what is believed of it moves the row's starting choice, never the choice made.
    msi_log = os.path.join(tmpdir, "msi.log") if kind == "msi" else ""
    # the project's manifest may give its installer's silent arguments (R2.7), ahead of the ones AppKata knows
    prog, args, elevate = windows.installer_command(kind, exe_kind, file, scope, msi_log, declared)
    before = windows.uninstall_entries()
    try:
        if elevate:
            # an .msi's log is written where only administrators can, and handed back at msi_log where nothing is:
            # so not an earlier run's (CR1, #741)
            if msi_log and os.path.lexists(msi_log):
                try:
                    os.remove(msi_log)
                except OSError as e:
                    log.warning("couldn't remove an earlier msiexec log %s: %s", msi_log, e)
            code = windows.run_elevated(file, sha256, windows.msi_arguments(scope) if kind == "msi" else args, msi=kind == "msi", log_file=msi_log)
        else:
            code = windows.run_held(file, sha256, prog, args)
    except TimeoutError:
        # The installer was started and is still open at the limit of the wait (an hour: one nothing classifies
        # runs with its wizard showing). It is not ended, being no program of AppKata's, and it may yet install the
        # app, or be cancelled: nothing knows which. That is an end of its own (StillOpen), which a move whose old
        # copy went first says as it is: "uninstalled: its new installer was still open after an hour (if it
        # installs the app, uninstall that copy ...)". It was first "uninstalled: its install didn't run", said and
        # audited with the wizard still open (pass 4 of #1096's review, P4-35), and then "installed, not
        # recorded", with an install in the Audit, of an app nothing knew to be installed (pass 5, question 3: B).
        raise StillOpen("its installer was still open after an hour") from None
    except OSError as e:
        raise InstallError(f"couldn't run the installer: {e}") from None
    _elevated_refusal(code)
    meaning = windows.exit_meaning(code)
    if meaning == "cancelled":
        raise Cancelled()
    if meaning == "busy":
        raise InstallError("another installation is running. Try again when it's finished")
    if meaning == "failed":
        try:                # a log that isn't there, or can't be read (a folder at its name), takes nothing from the error
            if msi_log and os.path.isfile(msi_log):
                with open(msi_log, encoding="utf-16", errors="replace") as f:
                    log.warning("msiexec log (end):\n%s", "".join(f.readlines()[-40:]))
        except OSError as e:
            log.warning("couldn't read msiexec's log %s: %s", msi_log, e)
        raise InstallError(f"the installer exited with code {code}")
    if installed:
        installed()
    after = windows.uninstall_entries()
    entry = windows.changed_entry(before, after, [app["name"], app.get("repo", "").rsplit("/", 1)[-1]], prev.get("entry"))
    # Whether this run made or changed that entry (new, or with a new version): only then does the entry say what
    # this installer did. One that was there untouched is the app's by its name or its record alone, and an all-users
    # one of those made AppKata say the installer "installs for no single account" and warn of Just me at every later
    # install, of an installer that did as it was asked (PR #1085's review, P1-17).
    at = next((k for k, e in after.items() if e is entry), "")
    wrote = bool(at) and (at not in before or before[at].get("DisplayVersion") != entry.get("DisplayVersion"))
    entry = entry or prev.get("entry")
    rec = {"installer": exe_kind if kind == "exe" else "msi", "entry": entry, "restart": meaning == "restart"}
    if entry:
        rec["scope"] = "everyone" if entry["hive"] == "HKLM" else "me"
        rec["reported"] = str(entry.get("DisplayVersion") or "")
        # ...and only of an installer that can be asked for either: {the scope asked for: the scope it installed for}
        if wrote and {"me", "everyone"} <= set(windows.scopes(kind, exe_kind)):
            rec["installerDid"] = {scope: rec["scope"]}
    else:
        log.warning("%s can't be uninstalled here: no Uninstall entry found (uninstall it from Windows Settings → Apps)", app["name"])
    return rec

class SetupChanged(InstallError):
    """AppKata's own downloaded setup isn't the file that was verified (:func:`start_own_setup`)."""


class SetupUnchecked(InstallError):
    """AppKata's own downloaded setup couldn't be checked just now (:func:`start_own_setup`): nothing
    says it is another file, so it isn't run and it is kept."""


# Windows' errors for a file another program has open in a way that keeps this one out: a sharing
# violation, and a lock on part of it. They pass when that program is done.
_OPEN_ELSEWHERE = (32, 33)


def _read_refused(e: OSError) -> bool:
    """Whether an error reading a file that is open is another program's hold on it: a
    PermissionError (errno 13, EACCES; Windows' lock violation reaches Python as one, with or
    without Windows' own code), or Windows' sharing or lock violation by its code."""
    return isinstance(e, PermissionError) or getattr(e, "winerror", None) in _OPEN_ELSEWHERE


def start_own_setup(rec: dict, args: str) -> int:
    """Start AppKata's own downloaded setup (R2.11.5), `rec` being AppKata's install record, and
    wait for it to end; only while it is still the file that was verified when it was downloaded. That was once, and the
    setup then waits in the updates folder, which any program of the user's can write in, until
    the user restarts AppKata: it was run from there on its path alone, with nothing checked again
    (CR1, #326). So the file is opened and held as it is (windows.open_held), read once more for
    the SHA-256 the record keeps, its signature judged once more against the record's, and started
    while it is held, until the setup has ended or has closed AppKata: no other program writes to it
    or puts another in its place between the check and the start, nor while the setup, which reads
    its files out of it and for Everyone starts itself again with administrator rights, still needs it.

    The wait is for the setup's first process, which lives until the whole setup has ended (Inno
    Setup's loader waits for the setup it starts, the elevated one too) and ends with its exit
    code. A setup that installs closes AppKata first (Restart Manager), so this returns only to an
    AppKata the setup didn't close: it installed nothing (a declined prompt of its own, a refusal,
    a failure), and the caller says so (CR1, #638). It was started and not waited for, AppKata
    quitting at once: what the setup then did, no one was there to hear.

    It is started with the user's own rights, never with the `runas` verb, for Everyone too: the
    setup then asks Windows for administrator rights itself (appkata.iss: `PrivilegesRequired=lowest`,
    with `/ALLUSERS` on its command line), and keeps a first process that runs as the user, which
    is the one its `runasoriginaluser` starts the new AppKata from. Started elevated, the setup had
    no user to go back to, and the new AppKata ran with the administrator's rights, as did every
    installer and app started from it (CR1, #593). Returns the setup's exit code, or 1223 when Windows' prompt for the
    file was declined and nothing started. A SetupChanged when the file is gone, is another file, or
    its record keeps no SHA-256 to hold it to: nothing was started. An OSError when Windows
    couldn't start it.

    A SetupUnchecked when the check itself couldn't be made: another program has the file open
    to write to or to delete (a virus scan, a backup), or Windows' signature check gave no answer
    (PowerShell failed or ran out of time) where the record has the setup as signed. Neither says
    anything about the file, whose SHA-256, where it was read, is the one verified: both ended as
    a setup that had changed, which is deleted and downloaded again (#845's review, U01-4). It
    isn't run, since no check passed, and it waits for the next restart.

    Of the errors opening the file, only Windows' own word for "open elsewhere" is that
    (_OPEN_ELSEWHERE), since it passes. Every other one was taken for it too: a file Windows denies
    access to, or one a virus scanner blocks, lasts, so the setup was kept and refused at every
    Restart AppKata, each time naming a cause that wasn't established, with no "update again" to end
    it (#845's review, N5). Those are a setup that can't be run: a SetupChanged, as before.

    Of the errors reading the file once it is open, a refusal is "open elsewhere" too
    (_read_refused): a PermissionError, whatever Windows' code, or its sharing or lock violation.
    A program that holds a lock on a part of the file doesn't fail the open: the read is where
    Windows refuses, and Python has it as errno 13 with no Windows code at all (seen on the VM, a
    byte-range lock on a read handle). The read was outside the open's `try`, so that came out as
    Windows failing to start the setup: kept, as it should be, and said as "Couldn't start the
    AppKata setup: [Errno 13] Permission denied" (CR1, #890). The open passed, so the file is this
    user's to read, and a refusal after that is another program's hold, which passes."""
    from . import windows
    setup, want = rec.get("pendingSetup") or "", rec.get("pendingSha256") or ""
    if not os.path.isfile(setup):
        raise SetupChanged("Update not installed: downloaded setup missing. Update again")
    if not want:
        raise SetupChanged("Update not installed: no checksum kept for the downloaded setup. Update again")
    try:
        held = windows.open_held(setup)
    except FileNotFoundError:           # gone since the look above
        raise SetupChanged("Update not installed: downloaded setup missing. Update again") from None
    except OSError as e:
        log.warning("couldn't hold %s: %s", setup, e)
        if getattr(e, "winerror", None) in _OPEN_ELSEWHERE:
            raise SetupUnchecked("Update not installed: another program has the downloaded setup open. Restart to try again") from None
        raise SetupChanged(f"Update not installed: downloaded setup can't be opened ({e.strerror or e}). Update again") from None
    with held as f:
        try:
            length = windows.checked_length(f, want)
        except OSError as e:
            if not _read_refused(e):
                raise
            log.warning("couldn't read %s, which is open: %s", setup, e)
            raise SetupUnchecked("Update not installed: another program has the downloaded setup open. Restart to try again") from None
        if length is None:
            raise SetupChanged("Update not installed: downloaded setup changed after it was checked. Update again")
        status, _ = windows.authenticode(setup)
        # Its bytes are the ones downloaded (the SHA-256 just read), so the signature is asked one thing: has
        # the file lost what it was verified by? A setup recorded as signed must still be; one recorded with
        # no verdict (not signed, not trusted, or no answer from Windows at the download) was verified by its
        # checksum alone and has no signature to lose, so only a signature that is broken now stops it. The
        # two verdicts were compared for being the same, and Valid now against no verdict then, a file
        # unchanged and better verified, was deleted as a changed setup (#845's review, N3).
        was, now = windows.signature_verdict(rec.get("pendingSignature") or ""), windows.signature_verdict(status)
        if now == "bad" or was == "bad" or (was == "signed" and now != "signed"):
            log.warning("%s: its signature was %r when it was downloaded and is %r now", setup, rec.get("pendingSignature"), status)
            if not status:              # Windows' check gave no answer (windows.authenticode logs why)
                raise SetupUnchecked("Update not installed: downloaded setup's digital signature couldn't be checked. Restart to try again")
            raise SetupChanged("Update not installed: downloaded setup's digital signature changed after it was checked. Update again")
        return windows.shell_execute(setup, own_setup_arguments(args), elevate=False, wait=True, timeout=float("inf"))


def own_setup_arguments(args: str) -> str:
    """The setup's arguments, with the data folder this AppKata was started with (`--data-dir`), if
    any, as `/DATADIR="<folder>"`: the setup gives it, as `--data-dir`, to each AppKata it starts
    (appkata.iss, DataDirArgument).

    The setup is started as any program is, with the user's environment, which has nothing of
    `--data-dir` (platform.child_env), and the AppKatas it starts are given the setup's. So from
    an AppKata on a folder of its own, the setup's `--setup-stopped` start looked for the AppKata
    of the default folder, found none, and kept the reason there, where the one waiting for it
    never read it; and `--after-update` opened AppKata on the default folder (PR #1018's review,
    P1-4). No folder's name holds a `"` on Windows, and Inno Setup reads a quoted value to its
    closing quote, a backslash before it included."""
    from .platform import own_data_dir
    folder = own_data_dir()
    return f'{args} /DATADIR="{folder}"' if folder else args


# Why AppKata's own setup installed nothing, as the setup says it to the AppKata it starts again
# (`appkata.exe --setup-stopped=<why>`, packaging/windows/appkata.iss), and what AppKata then tells
# the user (R2.11.5). The setup stops before it changes anything, so the version that was installed
# is whole and its downloaded setup still waits for Restart AppKata (CR1, #671).
SETUP_STOPPED = {
    "other-account": "Update not installed: open in another account. Quit it there, then Restart to try again",
    "failed": "Update not installed: setup failed. Restart to try again",
    # the same cause, found once the setup had stopped at appkata.exe: where Windows couldn't list the running programs
    # before anything was changed, the setup went on, and "setup failed" named no cause, for a restart that can't help
    # until the other account quits (the walk thru of Dec 31, item 44). The user is told what "other-account" tells
    # them, in the same words: the cause and what to do are the same, and only when the setup found it differs
    "held-by-another-account": "Update not installed: open in another account. Quit it there, then Restart to try again",
}
# The reasons of a setup that stopped after Restart Manager's pass, which comes before the first file and may have
# closed AppKata. Where it did, the AppKata that waited for the setup is gone, so the start that brings such a
# reason opens AppKata again where none is there, and says it; every other reason this version knows opens
# nothing, and one it doesn't know is taken as of a setup that may have closed AppKata
# (setup_may_have_closed_appkata; app.one_at_a_time). The setup started AppKata again only from [Run], which runs only when it installed: one that
# failed after the pass (a file it can't replace, a full disk) left AppKata closed with nothing said (CR1, #869).
# A reason here doesn't say AppKata was closed: with "held-by-another-account" Restart Manager closes nobody (a
# program of another session uses the files), so this account's AppKata is most often still open and takes the
# reason by hand-over, and only with none there does the start open one. "other-account" is no such reason,
# which is why they are two: the one is found after the pass, the other before it.
SETUP_CLOSED_APPKATA = frozenset({"failed", "held-by-another-account"})
# What AppKata says of a reason it doesn't know. The setup that sends a reason is the new version's, and the
# AppKata it starts is the installed, older one: a reason new in a release is one the AppKata that hears it first
# has never heard of. Its option took only the reasons it knew, so that start ended at its own argument, with
# "setup failed" half a minute later or AppKata left closed where the setup had closed it (#1107's review,
# question 6). So the option takes any word, and a word this version doesn't know is said in these words, as a
# reason of a setup that may have closed AppKata: its start opens AppKata again where none is there.
SETUP_STOPPED_UNKNOWN = "Update not installed: setup ended without installing. Restart to try again"


def setup_reason(word: str) -> str:
    """The reason of `--setup-stopped=<why>` as its option reads it: any word of ASCII letters (A to Z, a to z),
    digits (0 to 9), "-" and "_", 64 characters at most, known here or not. Anything else is no reason a setup sends
    (ValueError): a letter outside ASCII too, which "letters" alone didn't say (#1107's review, P3-27)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", word or ""):
        raise ValueError("a setup's reason is one word of ASCII letters, digits, - and _")
    return word


def setup_reason_named(why) -> str:
    """A setup's reason as a line of the App log may name it: the word itself where it has the form a setup
    sends (setup_reason: one bounded word, known here or not), else "". Whatever else comes as a reason, over
    AppKata's socket or as a start file's first line, is named by its kind alone, never as it came (CR1 #1016;
    #1107's review, P2-17)."""
    try:
        return setup_reason(why) if isinstance(why, str) else ""
    except ValueError:
        return ""


def setup_stopped_says(why: str) -> str:
    """What the user is told of the setup's reason `why` (R2.11.5): its sentence, or the one for a reason this
    version doesn't know."""
    return SETUP_STOPPED.get(why, SETUP_STOPPED_UNKNOWN)


def setup_may_have_closed_appkata(why: str) -> bool:
    """Whether the start that brings the setup's reason `why` opens AppKata again where none is there: a reason of
    a setup that stopped after it may have closed AppKata (SETUP_CLOSED_APPKATA), or one this version doesn't
    know, of which nothing says the setup hadn't."""
    return bool(why) and (why in SETUP_CLOSED_APPKATA or why not in SETUP_STOPPED)


def _note_msvcrt(rec: dict) -> None:
    """Record with the install whether the app placed needs the Visual C++ run-time (R15.18.1), and the
    oldest one that serves it, which the installed one is compared with (R15.18.2; CR1, #650)."""
    from . import windows
    needed = windows.msvcrt_needed(rec["current"]["path"])
    rec["msvcrt"] = bool(needed)
    rec.pop("msvcrtNeeds", None)
    if needed:
        rec["msvcrtNeeds"] = needed


def _elevated_refusal(code: int) -> None:
    """Raise for what windows.run_elevated() and run_held() say of a file they didn't start (R15.7.5)."""
    from . import windows
    if code == windows.CHANGED:
        raise InstallError("the downloaded file changed after it was checked; nothing was installed")
    if code == windows.NOT_STARTED:
        raise InstallError("Windows couldn't make the administrators' copy of the installer or start it; nothing was installed")


def _retain(rec: dict, keep: int) -> list[dict]:
    """Keep up to `keep` older versions in the record (R4.3.1.5), and return the rest: the caller
    removes them (:func:`_forget`) once the record that no longer names them is stored. They were
    deleted here, before that: an update whose record then couldn't be stored kept its previous
    record, which named versions that were gone (CR1.3-13)."""
    kept, out, rest = rec.get("kept", []), [], []
    seen = {rec["current"]["path"]}
    for k in kept:
        if k["path"] in seen or not os.path.lexists(k["path"]):
            continue
        seen.add(k["path"])
        (out if len(out) < max(0, keep) else rest).append(k)
    rec["kept"] = out
    return rest


def _forget(versions: list[dict]) -> None:
    """Remove versions no record names any more: each one's file or folder, and a sandboxed
    AppImage's unpacked copy (R17.7). Never a file AppKata adopted rather than placed. The record
    is stored by now, so one that can't be removed is logged, and fails nothing: it is in the app's
    folder, and goes with it."""
    for k in versions:
        if not k.get("external"):
            try:
                _remove_path(k["path"])
                _remove_extracted(k)
            except OSError as e:
                log.warning("couldn't remove %s: %s", k["path"], e)


def _set_aside(cur: dict) -> str:
    """Where the installed version that `cur`, just placed, took the place of is kept for now
    (:func:`_swap_in`), or "" when it took no version's place."""
    return _aside(cur["path"]) if os.path.lexists(_aside(cur["path"])) else ""


def _remove_extracted(k: dict) -> None:
    """Drop a kept AppImage version's derived extraction cache (R17.7)."""
    if k.get("path", "").lower().endswith(".appimage"):
        cache = sandbox.extracted_dir(os.path.dirname(k["path"]), k.get("version", ""))
        for p in (cache, cache + ".stamp", cache + ".lock"):
            _remove_path(p)


def _remove_path(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        _remove_tree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _remove_tree(path: str) -> None:
    """Remove a folder AppKata made, with whatever is in it (a deep archive's paths too, R15.16).

    An app's folder is the app's to write when it runs unsandboxed, and an archive's folders come
    with the modes the archive gave them, so it can hold folders their owner may not open or
    change: `mkdir -p a/b; chmod 000 a` is one line. Such a tree stayed, whole or in part: the
    uninstall named it as not removed, and an update or Remove left a version no record names
    any more without a word (CR1.3-61). As for the private home (CR1.5-20), its folders are made
    the owner's again, never through a link, and the removal is tried once more. Linux only: on
    Windows a folder's own mode keeps nothing in it.

    What does on Windows is the read-only attribute, which stops the removal of the file or the
    folder that has it: an app, or its archive, that leaves one kept its folder at uninstall
    ("Not removed: ..."), and so did a version an update or Remove forgets (CR1.4-74). There the
    attribute is taken off what couldn't be removed and that one is removed again
    (`platform.not_read_only`, which a Trust's clone is removed with too)."""
    if OS == "windows":
        from .windows import long_path
        shutil.rmtree(long_path(path), onexc=_not_read_only)       # which takes every error, as ignore_errors does
        return
    shutil.rmtree(path, ignore_errors=True)
    if OS == "linux" and os.path.lexists(path):
        sandbox._give_folders_back(path)
        shutil.rmtree(path, ignore_errors=True)


def _check_before_placing(prev: dict, app: dict, portable: "Portable", app_id: str, target: str, kind: str = "") -> None:
    """Refuse now, before anything is placed or changed, the install :func:`_activate` would refuse
    after: a command link's place that holds something AppKata didn't make (R4.3.1.3, R15.6), and an
    app-menu entry that can't start the script it starts the app through. The files, the stable link
    and the menu entry were in place by the time the last step refused, with no record of them
    (CR1.3-15). What only shows later (a Start-menu shortcut Windows won't make) is taken back by
    :func:`_undo_portable`.

    Nothing is refused here that `_activate` would do: an app's kind is known once it is placed, and
    a command-line tool gets no menu entry when that option was Settings' default (`_apply_kind`),
    so the entry is checked only when it is sure to be written. The entry holds the path of the
    app's script in AppKata's own folder (:func:`_menu_link_path`), never the install folder's, so
    no install folder is refused for it (#685), and as the argument of `/bin/sh`, so a `%` in
    AppKata's own folder is none either (#689's review, P3-2)."""
    if OS == "windows":
        from . import windows
        shim = os.path.join(portable.command_folder, app_id + ".cmd") if portable.command_dir else ""
        if shim and os.path.exists(shim) and not windows.is_shim(shim):
            raise InstallError(windows.in_the_way(shim))
        return
    tool_maybe = bool(app.get("menuFromDefault")) and OS == "linux" and kind in ("appimage", "tarball")
    if portable.app_menu and not prev.get("selfInstalled") and not tool_maybe:
        _menu_exec(_menu_link_path(app_id))
    if portable.command_dir:
        # Something of the user's at the command link's place stops it, whether or not a link would
        # be made for the name (R4.3.1.3; #689's review, P1-B2: their own program there, its folder
        # on the PATH, was taken for a command that is already on this computer, and the install
        # went on without the link).
        if why := _link_refusal(os.path.join(portable.command_folder, app_id), (portable.root, os.path.dirname(target))):
            raise InstallError(why)


def _options_of(rec: dict, portable: "Portable") -> "Portable":
    """The options an installed app's record was activated with, as a Portable (the rest is
    `portable`'s): its install folder, its three options (R4.3.1.6) and the folder its command link
    is in."""
    opts, target = rec.get("options") or {}, rec.get("target", "")
    folders = [os.path.dirname(l) for l in rec.get("links", []) if os.path.dirname(l) != target] + \
              [os.path.dirname(x) for x in rec.get("shims", [])]
    return replace(_where_it_is(rec, portable), scope=rec.get("scope") or portable.scope,
                   app_menu=bool(opts.get("appMenu")), stable_name=bool(opts.get("stableName")),
                   command_dir=(folders[0] if folders else portable.command_dir) if opts.get("commandLink") else "")


def _undo_portable(db: DB, app: dict, rec: dict, prev: dict, portable: "Portable", target: str, was: dict) -> None:
    """Take back a portable install, or a switch to a kept version, that failed after it began
    changing things, so what is on the disk is what the records say (R4.1, R4.6; CR1.3-15: the record
    is stored last, and a refusal at the command link left the files, the stable link, the launcher
    and the menu entry of an app AppKata had no record of, or the new version's under the previous
    version's record).

    `rec` is the record as far as the failed attempt wrote it, `prev` the stored one ({} for a first
    install), `was` what was there before (:func:`_was_there`), with what the attempt set aside or
    renamed since. A first install: its links, its menu
    entry, its launcher and marker and its folder go (a folder or a private home that was there
    before stays). An update: the new version's files go, and the previous version's stable link,
    launcher, menu entry and command link are made again as its record has them (`_activate`, with
    the record's own options); an app that ran unsandboxed loses the private home the attempt made
    for it (#689's review, P4-B3), so it is still one that has none (R17.13). Never raises: the
    install's own error is the one to report."""
    try:
        with _ACTIVATE_LOCK:
            app_id, new = app_id_of(rec, app), rec.get("current") or {}
            old = {k.get("path") for k in [prev.get("current") or {}] + prev.get("kept", [])}
            if OS == "windows":
                from . import windows
                for x in rec.get("shortcuts", []):
                    if x not in prev.get("shortcuts", []):
                        windows.remove_shortcut(x["path"], x.get("elevated", False), folder=target)
                for x in rec.get("shims", []):
                    if x not in prev.get("shims", []):
                        windows.remove_shim(x)
                for l in rec.get("links", []):
                    windows.remove_link(l)
            else:
                _remove_links(rec.get("links", []), (portable.root, os.path.dirname(target)))
                made = [f for f in rec.get("files", []) if _is_menu_file(f)]       # with the entry's icon, whatever its name
                for menu in dict.fromkeys([_menu_entry_path(app_id), _menu_link_path(app_id), *made]):
                    if not prev.get("selfInstalled") and menu not in prev.get("files", []):
                        _remove_path(menu)
                if rec.get("launcher") and rec["launcher"] != prev.get("launcher"):
                    _remove_path(rec["launcher"])
            if was.get("aside") and os.path.lexists(was["aside"]):
                _remove_path(new["path"])       # the new version took the installed one's place (a fixed name,
                os.replace(was["aside"], new["path"])       # the same version again): that one goes back
            elif new.get("path") and new["path"] not in old:
                _remove_path(new["path"])
                _remove_extracted(new)
            if not prev.get("current"):
                if OS == "linux":
                    sandbox.remove_identity(app_id)
                    if not was["home"]:
                        sandbox.remove_sandbox_home(app_id)
                if not was["target"] and os.path.realpath(target).startswith(os.path.realpath(portable.root) + os.sep):
                    _remove_tree(target)
                return
            for moved, back in was.get("renamed", []):      # _leave_fixed_layout's rename
                if os.path.lexists(moved) and not os.path.lexists(back):
                    os.replace(moved, back)
            again = json.loads(json.dumps(prev))
            as_stored = {**app, "sandbox": prev.get("sandbox")}
            if OS == "windows":
                # The stored record's shortcut is where the app's name put it when the record was stored, and it is
                # made again there, which asks for nothing while it is there. Under the name the app has now (its
                # project renamed it, and this was that update) the take-back made a shortcut of the new name and
                # deleted the recorded one, each with a prompt, for a user who had just declined one (#780's review,
                # P1-5): after "No", the old shortcut was deleted anyway. Every write of a record that can place a
                # shortcut writes the name with it (an install, switch_to), so the row's name is that name (K1-1).
                stored = db.one("SELECT name FROM installs WHERE url=?", (app["url"],))
                as_stored["name"] = stored["name"] if stored else app["name"]
            _activate(again, _as_its_row_is(db, as_stored), _options_of(prev, portable), target)
            if OS == "linux" and was.get("home") is False and not prev.get("launcher"):
                sandbox.remove_sandbox_home(app_id)         # made by the attempt's launcher, with its owner
            db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(again), app["url"]))
    except Exception:       # noqa: BLE001
        log.exception("couldn't take back all of %s's failed install in %s", app.get("name"), target)


def _type_installed(rec: dict) -> str:
    """The type a Windows install's record is of (R4.9.3): "msix", "msi", "installer" (an installer `.exe`'s),
    "portable", or "" for a record that is none of them."""
    if rec.get("msix"):
        return "msix"
    if rec.get("installer"):
        return "msi" if rec["installer"] == "msi" else "installer"
    return "portable" if rec.get("current") else ""


def _type_of_file(kind: str, exe_kind: str) -> str:
    """The type a Windows file installs as, in :func:`_type_installed`'s words ("" for a kind that is none of
    them). An `.exe` is what `exe_kind` says, and one nothing classifies is run as an installer."""
    if kind == "exe":
        return "portable" if exe_kind == "portable" else "installer"
    return {"zip": "portable", "msi": "msi", "msix": "msix"}.get(kind, "")


def _other_type(prev: dict, kind: str, exe_kind: str) -> bool:
    """Whether a Windows file of this kind installs as another type than the installed copy is (`prev`, its
    record), of the four a copy can be: a portable program, an installer `.exe`'s app, an `.msi`'s and an
    `.msix` package (R4.9.3). Each is installed and removed its own way, so an update from one to another
    that went on from the old record left the old copy installed with no record of it: an installer's beside
    the `.msi`'s product, a portable program's folder beside an `.msix` package."""
    was, now_ = _type_installed(prev), _type_of_file(kind, exe_kind)
    return bool(was and now_) and was != now_


def _refused_whatever_the_old_copy(app: dict, portable: "Portable", app_id: str, kind: str) -> None:
    """Refuse a move's new portable copy for what doesn't depend on its old copy's removal (R15.4.1), making
    nothing: what :func:`_check_before_placing` refuses, and for Everyone every refusal of the Programs folder
    (windows.check_programs_folder: on no fixed disk, a link, a folder above it that another account can change,
    a file at its name, one that is there and not Administrators' or loosened, one that can't be made where the
    user could make a folder too; R15.4.3), and an app's folder that is a link, is reached through one, or is on
    no disk fixed in the computer. Only the app's own folder as it is made or read (a folder already there,
    which an installer's uninstall may itself remove) comes after, as before.

    And one thing is made: the Programs folder for everyone, where it isn't there (windows.secure_folder, with
    its prompt for administrator rights). It was made after the old copy's uninstall, so a declined prompt left
    the app uninstalled; here a declined prompt is the move cancelled, with the app as it was (pass 5 of #1096's
    review, question 2: A). Where the uninstall then fails, an empty Programs folder of Administrators' stays,
    which the next install for everyone would have made."""
    target = os.path.join(portable.root, app_id)
    _check_before_placing({}, app, portable, app_id, target, kind)
    if OS == "windows" and portable.scope == "everyone":
        from . import windows
        try:
            if windows.check_programs_folder(portable.root) is not None:
                windows.secure_folder(portable.root, root=True)
        except windows.Declined:
            raise Cancelled() from None
        except (PermissionError, OSError) as e:
            raise InstallError(str(e)) from None
        if why := windows.drive_problem(target) or windows.link_problem(target):
            raise InstallError(f"{target} isn't safe for apps for everyone: {why}")


def _refused_by_the_download(app: dict, kind: str, file: str, tmpdir: str) -> None:
    """Refuse a move's new copy for what its downloaded file itself shows, before the old copy is uninstalled
    (R15.4.1): an `.msix` that is no package (windows.msix_name reads its manifest, and runs nothing), and an
    archive that doesn't open, holds an unsafe path or names no program. An archive is asked by the install's own
    steps (:func:`_extract`, then the search for its program), into a folder of the download's that is removed
    again: one rule for what an archive must be, here and where it is placed.

    Each was found only when the new copy was installed, after the old copy's uninstaller had run: the move
    ended "<App> uninstalled: its install ... didn't run (install it again)", its cause in the log alone, and
    the next install said it (pass 5 of #1096's review, question 4: A). What only Windows can say (a package it
    won't add, an installer that fails) still ends the move with the app uninstalled."""
    if kind == "msix":
        from . import windows
        try:
            windows.msix_name(file)
        except windows.NotAPackage as e:
            log.warning("%s is no .msix package: %s", os.path.basename(file), e)
            raise InstallError("the file is no .msix package; nothing was installed") from None
    elif kind in ("zip", "tarball"):
        trial = os.path.join(tmpdir, "trial")
        _remove_tree(trial)
        try:
            _extract(kind, file, trial)
            names = [app["name"], app.get("repo", "").rsplit("/", 1)[-1]]
            (_find_exe if OS == "windows" else _find_executable)(trial, names)
        finally:
            _remove_tree(trial)


def _scope_is_asked(kind: str, exe_kind: str) -> bool:
    """Whether Just me or Everyone is AppKata's to choose for a file of this kind (R15.7.2): a portable file's,
    an `.msi`'s and an installer's that takes an argument for it. Only then is another scope than the installed
    copy's a move (R15.4.1)."""
    if OS != "windows":
        return False
    from . import windows
    return "everyone" in windows.scopes(kind, exe_kind)


def _kind_for_a_scope(prev: dict, kind: str, exe_kind: str) -> str:
    """The installer kind by which "can its scope be asked" is decided before the download: the file's, as it
    was worked out (`exe_kind`), or, where nothing says what an `.exe` is, that of the installer the installed
    copy was installed by (`prev`, its record).

    "Nothing says" is "unknown", and a probe that failed is that too: the ranged read of the file's first
    megabyte answers nothing for a timeout, a broken connection or a refused range, and logs none of it. An
    Inno Setup installer whose name says nothing was then "one that decides its scope itself": a change of
    Install for was no move, the installer ran as one AppKata doesn't know, with its wizard and no argument for
    a scope, and the scope it took was saved over the one the user had just chosen (pass 4 of #1096's review,
    P4-9). What the file itself is, is read from the download before it is run (:func:`_kind_of_the_download`)."""
    if kind == "exe" and (exe_kind or "unknown") == "unknown" and (prev.get("installer") or "unknown") not in ("msi", "unknown"):
        return prev["installer"]
    return exe_kind


def _kind_of_the_download(exe_kind: str, file: str, name: str, names: list[str]) -> str:
    """What an installer `.exe` is run as: what was worked out before its download (`exe_kind`), or, where that
    is nothing ("unknown"), what the downloaded file's own first megabyte says by the same markers (R4.2.1). The
    probe before the download reads that megabyte over the network and can fail; the file on disk can't be
    missed, and is the very file that is run."""
    if (exe_kind or "unknown") != "unknown":
        return exe_kind
    from .assets import exe_type
    try:
        with open(file, "rb") as f:
            found = exe_type(name, f.read(1 << 20), names)
    except OSError as e:
        log.warning("couldn't read %s to see which installer it is: %s", file, e)
        return "unknown"
    if found in ("unknown", "portable", "installer"):       # (its name said nothing before, and says nothing new)
        return "unknown"
    log.info("%s is %s's installer by its own bytes; nothing said so before its download", name, found)
    return found


def _was_there(app_id: str, target: str) -> dict:
    """What a first install must leave when it fails (:func:`_undo_portable`): whether the app's
    folder was there before it, and a private home an earlier uninstall kept (R17.14)."""
    return {"target": os.path.lexists(target), "home": OS == "linux" and os.path.isdir(sandbox.sandbox_home(app_id))}


def install(db: DB, app: dict, asset: Asset, kind: str, assets: list[Asset], progress=None, cancel=None,
            portable: Portable | None = None, phase=None) -> dict:
    """Install one app's chosen asset. Returns the install record (also stored). `phase(name)` is
    told "Verifying" and "Installing" after the download (R4.8.1). An app that updates
    itself (app["autoUpdate"], R4.10) goes into its folder without a version number."""
    portable = portable or Portable()
    if app.get("foreign"):
        raise InstallError("installed another way (uninstall that copy first)")   # R4.5.3
    if kind in ("deb", "rpm") and tools_missing(kind):
        # Asked before the download. The file can be another family's package, chosen by a download
        # filter or kept as the install's kind from a computer that had the tools: `rpm` or
        # `dpkg-deb` was run without a look, and the user got Python's FileNotFoundError in a toast,
        # after the download (CR1 #333).
        raise InstallError(f"a .{kind} package can't be installed on this computer: it has no "
                           f"{' and no '.join(tools_missing(kind))}; nothing was installed")
    # The file's name on this computer (R4.8.2): the release's own, as one file name, for the
    # download, the place it is installed to and what is deleted when it fails. `asset.name`, the
    # release's, is what the record keeps: it is what the release's checksums and the next sync name.
    name = _file_name(asset.name)
    rel_version = app.get("installVersion") or app.get("updateTo") or app.get("version", "")
    prev_row = db.one("SELECT record, version, asset FROM installs WHERE url=?", (app["url"],))
    prev = json.loads(prev_row["record"] or "{}") if prev_row else {}
    # the installed copy's version and file, for the Audit's entry of a move that ends with it uninstalled: read
    # here, with the record, and never at that end, which can be the database failing (`NotRecorded`, `_moved_out`)
    old_was = {"version": prev_row["version"] or "", "asset": prev_row["asset"] or ""} if prev_row else {"version": "", "asset": ""}
    # the install's own id (R6-1): kept across updates, unique among installs for a fresh one
    app_id = prev.get("id") or (app_id_of(prev, app) if prev.get("current") else new_app_id(db, app["url"], app["name"]))
    moving_from = {}
    # (an .msix is for the user alone, whoever the app is asked for: its update is none to another scope)
    # ...and neither is the update of an installer that decides its scope itself (windows.scopes gives it no
    # choice to be asked for): what it installed for is learned from what it did and recorded (R15.7.2), while
    # the app's options may still hold what was asked. That difference was taken for a move, so every update of
    # a per-machine NSIS app installed under the default Just me was an elevated uninstall and a fresh install,
    # two prompts, and one that then failed left the app uninstalled (#1104; PR #1096's review, P1-20; round 2's
    # move order brought the uninstall back, pass 3's question 1: A).
    other_scope = (prev.get("scope", "me") != portable.scope and not (prev.get("msix") and kind == "msix")
                   and _scope_is_asked(kind, _kind_for_a_scope(prev, kind, app.get("exeKind") or "")))
    if OS == "windows" and prev and not app.get("selfSetup") and (other_scope or _other_type(prev, kind, app.get("exeKind") or "")):
        # For someone else now (R15.4.1), or as another type than it is installed as, which the project's file
        # has become since (R4.9.3): a move, which installs afresh and leaves no old copy. An
        # update that changed type went on from the old record: an installer's copy stayed installed with no
        # record of it, beside the portable program, and a portable program's folder, shortcut and links beside
        # the installer's.
        moving_from, prev = prev, {}
        check_not_running(moving_from.get("target", ""), app["name"])
    # An installer's old copy goes first, whatever is installed after it (R15.4.1; the owner's order of Dec 31).
    # The new copy first (#1106) doesn't hold for an installer: one finds its earlier install by its own ID
    # whatever scope it is asked for, so the two never stand side by side. Seen with WinMerge's real installers
    # (Inno Setup): the copy for Everyone was installed over the one for Just me, in the user's own folder; the
    # one for Just me refused to run beside the one for Everyone (exit code 5); and a move back ran the old
    # copy's uninstaller on the one copy there was, which left nothing installed under a record that said it
    # was. What #1106 was for is kept another way, the record staying true: where the new install then fails
    # or is declined, the record is deleted and the message says the app is uninstalled (`gone`, below).
    # A portable old copy is a folder of AppKata's own, which a new copy does stand beside: it goes last.
    old_first = _type_installed(moving_from) in ("installer", "msi", "msix")
    gone = False            # the old copy was removed for the move, and no record of a new one is stored yet
    placed: list = []       # ...and the new copy is one nothing takes back (an installer's, a package's), and is in place
    said = ""               # what the install says of an old copy that stayed
    old_files: list[str] = []
    portable = _where_it_is(prev, portable)        # an update: the app stays in the folder it is in (R4.3.1)
    tmpdir = os.path.join(downloads_dir(), app_id)          # kept when a download breaks, to resume it
    file = _in_folder(tmpdir, name)
    os.makedirs(tmpdir, exist_ok=True)
    check_not_running(prev.get("target", ""), app["name"])
    ok = False
    signer = status = ""
    undo = None             # takes a portable install back, from its first change until its record is stored
    retired: list[dict] = []        # the versions the new record no longer names: removed once it is stored (R4.6)
    try:
        log.info("downloading %s", asset.url)
        got = download(asset.url, file, progress, cancel)
        log.info("downloaded %s (%d bytes, sha256 %s)", name, os.path.getsize(file), got)
        if phase:
            phase("Verifying")
        want, how, why_not = expected_sha256(asset, assets)
        if want and got not in want:
            raise InstallError(f"the download doesn't match its checksum ({how}); nothing was installed")
        verified = "checksum" if want else "unverified"
        if why_not:
            log.warning("%s was checked against no checksum: %s", name, why_not)
        if OS == "windows":
            from . import windows
            if portable.motw:            # R15.11.1
                windows.mark_of_web(file, asset.url)
            if kind in ("exe", "msi", "msix"):          # Authenticode (R15.11)
                status, who = windows.authenticode(file)
                verdict = windows.signature_verdict(status)
                if verdict == "bad":
                    raise InstallError("the file's digital signature doesn't match it (it was changed after it was "
                                       "signed); nothing was installed")
                if verdict == "signed":
                    verified, signer = "signed", who
        if cancel and cancel():
            raise Cancelled()
        if app.get("selfSetup") and OS == "windows" and kind == "exe":
            # AppKata's own setup runs when the user restarts AppKata (R2.11.5)
            if verified == "unverified":
                # ...but not one that nothing verifies: no checksum of its release's and no Authenticode signature.
                # Any other app's Unverified download can still be installed (R4.4); this file replaces the program
                # that checks every other download, and runs with administrator rights for Everyone. Every release
                # of AppKata has a checksum beside each file, so an honest one is never Unverified: only one made
                # wrongly, or tampered with. It was kept with the hash of whatever came, and run at the restart
                # (CR1, #958, the owner's decision B). It is not kept: the file is deleted on the way out.
                log.warning("%s is AppKata's own setup and nothing verifies it (%s): not kept, and not run", name,
                            why_not or "its release has no checksum for it, and it has no valid signature")
                raise OwnSetupRefused("Update not installed: download unverified (no checksum, no signature)")
            from .platform import data_dir
            updates = os.path.join(data_dir(), "updates")
            os.makedirs(updates, exist_ok=True)
            for old in os.listdir(updates):
                os.remove(os.path.join(updates, old))
            pending = _in_folder(updates, name)
            shutil.move(file, pending)
            # ...which can be days later, from a folder any program of the user's can write in: the record
            # keeps what was verified, and the restart holds the file to it (start_own_setup; CR1, #326)
            setup = {"pendingSetup": pending, "pendingSha256": got, "pendingSignature": status, "verified": verified, "signer": signer}
            # Only the setup's own keys change, in the record as it is now and in one transaction (db.change_record):
            # written whole from `prev`, the record as it was when this install began, it undid what another
            # process had written during the download, a start's kept reason (CR1, #979; P1-3's class).
            rec = db.change_record(app["url"], lambda now_: {**now_, **setup}) if prev_row and not moving_from else None
            if rec is not None:
                db.x("UPDATE installs SET name=?, version=?, date=?, asset=?, kind=?, installed_at=? WHERE url=?",
                     (app["name"], rel_version, app.get("date", ""), asset.name, kind, now(), app["url"]))
            else:               # no record yet, or one that is another installation's: this one's begins here
                rec = {**prev, **setup}
                db.x("""INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at)
                        VALUES(?,?,?,?,?,?,?,?)""",
                     (app["url"], app["name"], rel_version, app.get("date", ""), asset.name, kind, json.dumps(rec), now()))
            ok = True
            return rec
        if phase:
            phase("Installing")
        if old_first:
            # What would refuse the new copy whatever becomes of the old one is asked first, with the app as it
            # is: something of the user's where its command link goes, a Programs folder for everyone that is
            # refused as it is found. Each was asked after the uninstall, so a refusal known beforehand left the app
            # uninstalled, after a prompt for the uninstall, and its own words (which name the file or folder to
            # see to) were replaced by "uninstalled: its install didn't run", with the same refusal waiting for
            # the next try (pass 3 of #1096's review, P3-24).
            if kind in ("appimage", "tarball", "zip") or (kind == "exe" and app.get("exeKind") == "portable"):
                _refused_whatever_the_old_copy(app, portable, app_id, kind)
            # ...and so is what the downloaded file itself shows, which no uninstall changes either
            _refused_by_the_download(app, kind, file, tmpdir)
            # one that fails or is declined ends the move here, with the app as it was
            try:
                _uninstall_for_a_move(app["name"], moving_from)
                gone = True
            except NoUninstaller as e:
                # A copy AppKata has no uninstall command for (its installer left no Uninstall entry, #1103) can never
                # be removed here, so a move that waited for it could never happen: every update of such an app to a
                # portable file placed the new copy, found no way to remove the old one and took the new one back.
                # The move goes on, the old copy stays for the user to remove, and the install says so (pass 2 of
                # #1096's review, question 1: A). It is still there, so the record stays until the new one is stored.
                said = _not_removed(moving_from, e)
        elif moving_from:
            # what the old copy's folder holds now is the old copy: what the new install puts there isn't (below)
            old_files = _names_in(moving_from.get("target", ""))
        rec: dict = {"id": app_id, "files": [], "links": [], "verified": verified, "checksum_source": how,
                     **({"checksum_reason": why_not} if why_not else {}), "root": portable.root,
                     **({"selfInstalled": True} if prev.get("selfInstalled") else {}),
                     "signer": signer, "motw": portable.motw}
        if prev.get("sandboxLeads"):        # an update judges no granted folder anew (_sandbox_launcher; CR1.5-53)
            rec["sandboxLeads"] = prev["sandboxLeads"]
        if OS == "windows":
            rec["scope"] = portable.scope
        portable_kind = kind in ("appimage", "tarball", "zip") or (kind == "exe" and app.get("exeKind") == "portable")
        if portable_kind and prev.get("launcher"):
            # An update is no first launcher: the app that had one is the same holder of its id, and
            # keeps what the document portal holds for it (_sandbox_launcher; CR1.5-56, #767: the
            # fresh record had no launcher, so every update of a Standard app took back the files
            # it had been handed). A fresh install has no record before it, under a freed id too.
            rec["launcher"] = prev["launcher"]
        if portable_kind and app.get("autoUpdate"):
            # it replaces its own files, so no version folders, kept versions or current link (R4.10.2)
            target = prev.get("target") if prev.get("current") else os.path.join(portable.root, app_id)
            check_not_running(target, app["name"])
            _check_before_placing(prev, app, portable, app_id, target, kind)
            was = _was_there(app_id, target)
            undo = partial(_undo_portable, db, app, rec, prev, portable, target, was)
            _secure_target(portable, target, prev)
            rec.update(target=target, files=prev.get("files", []), links=prev.get("links", []), kept=[], selfUpdating=True)
            if OS == "windows":         # its Start-menu shortcut and its command link are the ones it has: the fresh record
                # named neither, so each update AppKata ran made the shortcut again, for everyone with a UAC prompt, and
                # one whose option had been turned off since was never removed (CR1, #799)
                rec.update(shortcuts=prev.get("shortcuts", []), shims=prev.get("shims", []))
            rec["current"] = _place(kind, file, app, target, rel_version, name, fixed=True)
            was["aside"] = _set_aside(rec["current"])
            # the versions it had go once this one is installed, not before it is placed (R4.6)
            retired = [old for old in ([prev["current"]] + prev.get("kept", []) if prev.get("current") else [])
                       if old["path"] != rec["current"]["path"]]
            if OS == "windows" and portable.motw:
                windows.mark_tree(rec["current"]["path"], asset.url)
            if OS == "windows":
                _note_msvcrt(rec)
            portable = _apply_kind(rec, app, portable, kind, target, prev)
            _activate(rec, _as_its_row_is(db, app), replace(portable, stable_name=False, keep=0), target)
        elif portable_kind:
            # a portable app keeps its versions side by side in its own folder (R4.3.1)
            target = prev.get("target") if prev.get("current") else os.path.join(portable.root, app_id)
            check_not_running(target, app["name"])
            _check_before_placing(prev, app, portable, app_id, target, kind)
            was = _was_there(app_id, target)
            undo = partial(_undo_portable, db, app, rec, prev, portable, target, was)
            _secure_target(portable, target, prev)
            if prev.get("selfUpdating") and prev.get("current"):
                left = _leave_fixed_layout(prev["current"], target)
                was["renamed"] = [(left["path"], prev["current"]["path"])] if left["path"] != prev["current"]["path"] else []
                prev = {**prev, "current": left}
            rec.update(target=target, links=prev.get("links", []), files=prev.get("files", []),
                       shortcuts=prev.get("shortcuts", []), shims=prev.get("shims", []),
                       kept=([prev["current"]] if prev.get("current") else []) + prev.get("kept", []))
            rec["current"] = _place(kind, file, app, target, rel_version, name,
                                    others=tuple(k["path"] for k in rec["kept"] if k.get("version") != rel_version))
            was["aside"] = _set_aside(rec["current"])
            if OS == "windows" and portable.motw:
                windows.mark_tree(rec["current"]["path"], asset.url)
            if OS == "windows":           # R15.18
                _note_msvcrt(rec)
            portable = _apply_kind(rec, app, portable, kind, target, prev)
            _activate(rec, _as_its_row_is(db, app), portable, target)
            # This very version's earlier copy, where it is at another place than the new one (the
            # release renamed its file, or the place its name gives was another version's then,
            # :func:`_not_anothers`), is no previous version to keep: it stayed among the kept ones,
            # so the Versions list offered the installed version as one to go back to.
            again = [k for k in rec["kept"] if k.get("version") == rel_version and k["path"] != rec["current"]["path"]
                     and not k.get("external")]
            rec["kept"] = [k for k in rec["kept"] if k not in again]
            retired = _retain(rec, portable.keep) + again
        elif kind in ("exe", "msi") and OS == "windows":     # an installer (R15.7)
            # the manifest's silent arguments are said of one file of the release, as its type is (R2.7.1)
            declared = manifest.silent(app.get("manifest") or {}, asset.name, [x.name for x in assets], arch())
            exe_kind = _kind_of_the_download(app.get("exeKind") or "unknown", file, asset.name, [x.name for x in assets]) if kind == "exe" else ""
            rec.update(_run_installer(app, file, got, kind, exe_kind or "unknown", portable, prev, tmpdir, declared,
                                      installed=lambda: placed.append(kind)))
        elif kind == "msix" and OS == "windows":            # R15.7.4
            # In two steps, the add and then the question of the package's full name, which the record keeps: the
            # package is installed once the first has ended, and is marked so between them. The two were one call
            # marked after it, so a lookup that failed once `Add-AppxPackage` had succeeded ended a move as
            # "uninstalled: its install for you alone didn't run", with the package installed (what still held of
            # pass 3's P3-23 at pass 4 of #1096's review). And each failure is said in words: a file that is no
            # package, and a run that didn't end in its time, were neither an `OSError`, and reached the user as
            # Python's own ("File is not a zip file", PowerShell's command line: P4-34, P4-8).
            from . import windows
            added = ""
            try:
                package = windows.msix_add(file)
            except windows.NotAPackage as e:
                log.warning("%s is no .msix package: %s", name, e)
                raise InstallError("the file is no .msix package; nothing was installed") from None
            except subprocess.TimeoutExpired as e:
                # The add ran past its 30 minutes: PowerShell is ended, and the deployment is Windows' own
                # service's, which PowerShell only waited on and which may go on and add the package. So Windows
                # is asked once whether the package is there: another full name than the one installed before is
                # the new package, placed and recorded; none, or the old one still, is an add that didn't run;
                # and a lookup that fails too leaves it not known, which counts as installed (in a move,
                # "installed, not recorded"). The time-out was taken for an add that didn't run: a move then deleted the record
                # and said "uninstalled ... (install it again)", though nothing had asked whether the package
                # was added, and the next Sync found it as one installed another way (pass 5, P5-1).
                slow = _package_error("install the package", "add the package", e)
                try:
                    added = windows.msix_full_name(windows.msix_name(file))
                except (OSError, subprocess.SubprocessError) as again:
                    log.warning("%s: %s, and whether it is there couldn't be read: %s", app["name"], slow,
                                _package_error("name the package", "list its packages", again))
                    placed.append(kind)
                    raise InstallError(slow) from None
                if not added or added == prev.get("msix"):
                    raise InstallError(slow) from None
                log.warning("%s: %s, and the package is there all the same: %s", app["name"], slow, added)
            except (OSError, subprocess.SubprocessError) as e:
                raise InstallError(_package_error("install the package", "add the package", e)) from None
            placed.append(kind)
            try:
                rec.update(msix=added or windows.msix_full_name(package), scope="me")
            except (OSError, subprocess.SubprocessError) as e:
                raise InstallError(_package_error("name the package it installed", "list its packages", e)) from None
        elif kind in ("exe", "msi"):
            raise InstallError("installers run only on Windows")
        elif kind == "flatpak":
            rec["flatpak"], said = _install_bundle(file, bool(app.get("addFlathub")), bool(prev.get("flatpak")))
            if said:                    # an update flatpak had made before AppKata could refuse the bundle (R4.3.2)
                rec["note"] = said
                log.warning("%s: %s", app["name"], said)
        elif kind in ("deb", "rpm"):
            # Through the package manager's command line, dry run first (R16.3.5), and never
            # PackageKit: the command that runs as root installs its own copy of this file, and
            # only when the copy is the file whose SHA-256 was just taken (R4.4, R16.8.5).
            read = ["dpkg-deb", "-f", file, "Package"] if kind == "deb" else ["rpm", "-qp", "--qf", "%{NAME}", file]
            named = subprocess.run(read, capture_output=True, text=True)
            pkg = named.stdout.strip()
            if named.returncode or not pkg:
                # A file that isn't a package, or one the tool can't read: the name was taken as
                # "", the package manager was run on the file all the same, and the record kept no
                # package, so Uninstall removed nothing and dropped the record (CR1 #333).
                why = shown((named.stderr.strip().splitlines() or [""])[-1], 200)
                raise InstallError(f"{read[0]} couldn't read the package's name from {name}"
                                   f"{': ' + why if why else ''}; nothing was installed")
            be = pkgbackend.Cli("apt" if kind == "deb" else "dnf")
            try:
                be.install_file(file, got, app.get("confirmed", False), progress, cancel, app.get("onWait"), package=pkg)
            except (NeedsConfirmation, Refused):        # each has its dialog (:func:`_apply`)
                raise
            except PackageError as e:
                raise InstallError(str(e)) from None
            rec["package"], rec["manager"] = pkg, be.manager
        else:
            raise InstallError(f"installing {kind} files isn't supported on {OS} yet")
        if moving_from and not old_first and undo:
            # a portable old copy, and the new one is portable too: it is taken back when the old one can't be
            # removed, and the app is as it was
            said = _remove_earlier_copy(app["name"], moving_from, rec, old_files)
        # the downloaded file's own SHA-256, under its version, beside those of the versions that are kept
        sums = prev.get("sha256") or {}
        rec["sha256"] = {**{k["version"]: sums[k["version"]] for k in rec.get("kept", []) if k.get("version") in sums}, rel_version: got}
        log.info("installed %s %s as %s", app["name"], rel_version, kind)
        db.x("""INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at)
                VALUES(?,?,?,?,?,?,?,?)""",
             (app["url"], app["name"], rel_version, app.get("date", ""), asset.name, kind, json.dumps(rec), now()))
        gone = False
        if moving_from and not old_first and not undo:
            # A portable old copy, and the new one is an installer's, which nothing takes back: its record is stored,
            # so what is installed is what AppKata says is, and an old copy that can't be removed is said with the
            # install (R15.4.1).
            try:
                said = _remove_earlier_copy(app["name"], moving_from, rec, old_files)
            except InstallError as e:
                said = _not_removed(moving_from, e)
        if said:                # said once, with the install, and not kept
            log.warning("%s: %s", app["name"], said)
            rec = {**rec, "note": said}
        undo = None
        ok = True
        _forget(retired + ([{"path": _aside(rec["current"]["path"])}] if rec.get("current") else []))
        return rec
    except Stopped:
        # A quit's stop: a partial download stays, to be resumed (R1.7.3, R4.8.2), which is download()'s own
        # doing: the `.part` and its validator are still there. A stop past the download finds a whole file,
        # which goes with the rest below.
        if gone:
            _moved_out(db, app, old_was, _scope_of_the_new_copy(app, kind, portable), "stopped by a quit")
        raise
    except Cancelled:
        ok = True                               # download() already removed the partial file
        if gone:
            _moved_out(db, app, old_was, _scope_of_the_new_copy(app, kind, portable), "cancelled or declined")
        raise
    except Exception as e:      # noqa: BLE001
        if gone and isinstance(e, StillOpen):
            _moved_out(db, app, old_was, "", e, MOVED_OUT_STILL_OPEN)
        if gone and placed:
            # The old copy went and the new one is installed: what failed came after (the registry's read once
            # the installer had ended, the record's write: a locked database, a full disk). It was taken for a new
            # install that didn't run: the record deleted, "uninstalled" said and audited, with the app installed
            # (pass 3 of #1096's review, P3-23). The old copy's record goes where it can, since that copy is gone,
            # and the error says what is so and what to do, which is what the next Sync leaves possible: with no
            # record it finds the new copy as one installed another way, and an install is refused until that
            # copy is uninstalled (R4.5.3), so "install it again" alone held only until then; and it is an end of
            # its own (NotRecorded), which the Audit records as the uninstall and the install it was, where a plain
            # error is no entry (pass 4, P4-5).
            # The old copy's version and file are the ones read at the start (`old_was`). They were read here, inside
            # the `try` of a database that had just failed: where that read failed too, and the Audit's write then
            # went through, the uninstall's entry named no version and no file (pass 5, P5-7).
            log.exception("%s is installed, and its record couldn't be stored", app["name"])
            try:
                db.x("DELETE FROM installs WHERE url=?", (app["url"],))
            except Exception:       # noqa: BLE001 (the database is what failed: its row can't go either)
                log.exception("%s's record couldn't be deleted either: it names a copy that is uninstalled", app["name"])
            raise NotRecorded(wording.say(NOT_RECORDED, cause=one_line(str(e)) or type(e).__name__),
                              old_was["version"], old_was["asset"], rel_version, asset.name) from None
        if gone:
            _moved_out(db, app, old_was, _scope_of_the_new_copy(app, kind, portable), e)
        raise
    finally:
        if undo:
            undo()                              # it failed before its record was stored (R4.6)
        if ok:
            shutil.rmtree(tmpdir, ignore_errors=True)
        elif os.path.exists(file):
            # Complete, and not installed: bad (checksum, install), or a Quit's stop or a question came after
            # the download. No download reads a whole file, only a `.part` with its validator (download), so
            # it is never "resumed" or used "by Install again", as two branches here kept it for: the next
            # install downloaded it all again, and until one succeeded the file stayed in the downloads
            # folder (PR #970's review, P1-9 and P1-15).
            _drop(file)


def _install_bundle(file: str, add_flathub: bool = False, had_it: bool = False) -> tuple[str, str]:
    """Install a Flatpak bundle for the user and give its app's ID (R4.3.2), with no remote left
    behind that the bundle brought (R16.1.2). With the ID, what the install has to say besides:
    "" but for an update that is kept, below. `add_flathub` is the user's answer to "Add
    Flathub?", further below, and `had_it` whether AppKata had installed the app before.

    A bundle can name a repository for its runtime (`flatpak build-bundle --runtime-repo=<URL>`),
    and `flatpak install` sets that up as a remote of the user's before it installs anything: told
    `--noninteractive` or `-y` it asks nobody, prints nothing of it, and leaves the remote there
    even when the install then fails. It names the remote after the file the address ends in, so
    a release's bundle that named `https://elsewhere.example/flathub.flatpakrepo` left a user
    without Flathub of their own, as Linux Mint ships it, a remote `flathub` that isn't Flathub,
    and AppKata installed every Flathub app after it from there, labeled Flathub's and signed
    (pr-review of #779, B1-1); any other name a link can use (R16.1.3) could be taken the same way.

    So the user's remotes are read before and after, and what the bundle added is taken out again,
    with everything installed from it. All but the one remote flatpak keeps the bundle's own app
    under: that one is marked `no-enumerate`, which no repository a bundle names can be, and where
    the app is known it is the app's own origin. The install then fails, and says which remote it
    was. A bundle that names a repository the user already has adds nothing, and installs as
    before. How it slipped past: every test of a bundle stood in for `flatpak install` alone, and
    none asked what else the command leaves behind.

    An update is the one install that can't fail so (pr-review of #815, P1-3). The bundle of an app
    that is installed updates it, and by the time the remotes are read again the app is at the new
    version, which nothing here takes back: the app stayed, the error said "didn't install the
    app", and no record was stored, so AppKata went on showing the version before and offering
    the update, which flatpak then refused as installed already. What the app runs on by then
    may be from the remote the bundle brought: taken out, it left the app with nothing to run on,
    or flatpak refused ("it is needed for") and the error said the app was not installed. So at
    an update the remote alone is taken out. The app stays as flatpak updated it, with what
    flatpak installed for it, the install is recorded as the update it was, and what happened is
    said with it. How it slipped past: the update's case in the test asked that the app was still
    there, and not what version AppKata held it at or what the error said of it.

    One remote is asked about (R4.3.2, R16.3.4; B1-1's follow-on, the owner's decision of
    2026-12-23): Flathub's. A bundle whose runtime is Flathub's names Flathub's own repository,
    and for a user without Flathub flatpak sets that up like any other. It was refused like any
    other too, by an error that called Flathub "a remote of its own", though Flathub is the one
    remote AppKata adds itself, when the user says so. So where every remote the bundle brought
    fetches from Flathub's own repository (`flatpak.is_flathub`: by its address, whatever it is
    named) and the user had no remote named `flathub`, the remote is taken out as any other, with
    what came from it, and the install ends in NeedsFlathub, which carries the refusal's words:
    the question is asked, as for a Flatpak on Flathub. On Yes the install comes here again with
    `add_flathub`: Flathub is added AppKata's own way first (`flatpak.add_flathub`), and the
    bundle installed again, once. flatpak then finds the repository among the user's remotes and
    sets none up; a remote that is there afterward all the same is refused as any other, with
    nothing asked. Not asked about: Flathub's name at another address, Flathub among other
    remotes, a user whose `flathub` is another repository (adding Flathub adds nothing while the
    name is taken, R16.3.4), a remote that couldn't be taken out, and an update, which is kept as
    above. How it slipped past: B1-1's tests gave a bundle's remote every name and one address,
    somewhere else's, never the repository AppKata itself adds.

    The question is asked only where the answer can change the outcome (read 3 of #815, R3-1):
    flatpak installed the bundle, and AppKata had not installed its app before (`had_it`). It
    was asked whatever flatpak's install had said: an update that failed ("Unable to connect")
    ended in "Add Flathub?", though an update is never asked, and so did a first install that
    failed, whose own error then came only after the Yes, from the install made again. An install
    that failed says its own error at once now, flatpak's first and then what became of the
    remote, for any remote: the remote's words alone had hidden why nothing was installed. How it
    slipped past: every case of a bundle that brings Flathub was an install flatpak made."""
    if add_flathub and not flatpak.has_remote():
        try:
            flatpak.add_flathub()
        except flatpak.FlatpakError as e:
            raise InstallError(str(e)) from None
    before, had = flatpak.remote_facts(), flatpak.listed()
    if before is None or had is None:
        raise InstallError("flatpak couldn't list your remotes and apps, so what a bundle would add to them isn't known; "
                           "nothing was installed")
    p = flatpak.run(["install", "--user", "-y", "--noninteractive", file])
    app_id, failed = "", None
    try:
        if p.returncode:
            raise InstallError(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "flatpak install failed")
        app_id = _bundle_app(p.stdout + "\n" + p.stderr)
    except InstallError as e:
        failed = e
    after = flatpak.remote_facts()
    new = {name: fact for name, fact in (after or {}).items() if name not in before}
    own = flatpak.info(app_id).get("origin", "") if app_id and new else ""
    added = {name: url for name, (url, options) in new.items()
             if "no-enumerate" not in options or (app_id and name != own)}
    if after is not None and not added:
        if failed:
            raise failed
        return app_id, ""
    # The bundle's app goes too, where this install brought it: nothing is recorded for it, and
    # what it runs on may be from the remote that is taken out. An app that was there already
    # and that flatpak says it updated stays, and so does the update.
    updated = bool(app_id) and app_id in had
    kept = "The update is kept: the app was installed before, and flatpak had updated it by then"
    if app_id and not updated:
        flatpak.run(["uninstall", "--user", "--noninteractive", "-y", app_id])
    if after is None and updated:
        return app_id, ("flatpak couldn't list your remotes after it installed the bundle, so what the bundle added "
                        f"to them isn't known. `flatpak remotes --user` lists them. {kept}")
    if after is None:
        raise InstallError("flatpak couldn't list your remotes after it installed the bundle, so what the bundle added "
                           "to them isn't known, and the app wasn't kept. `flatpak remotes --user` lists them")

    def theirs() -> list[str]:
        listed = flatpak.run(["list", "--user", "--all", "--columns=ref,origin"])
        rows = [line.partition("\t") for line in listed.stdout.splitlines()] if listed.returncode == 0 else []
        return [ref.strip() for ref, _, origin in rows if ref.strip() and origin.strip() in added]

    refs = theirs()
    if refs and not updated:            # at an update they are what the updated app runs on
        flatpak.run(["uninstall", "--user", "--noninteractive", "-y", *refs])
    for name in added:
        flatpak.run(["remote-delete", "--user", "--force", name])
    now_there = flatpak.remote_facts()
    still = [name for name in added if now_there is None or name in now_there]
    what = ", ".join(f"{shown(name)} ({shown(url, 200) or 'no address'})" for name, url in added.items())
    if updated and still:
        return app_id, (f"This Flatpak bundle set up a remote of its own on this computer, {what}, which couldn't be "
                        f"taken out again: {', '.join(shown(one) for one in still)} is still there. {kept}")
    if updated:
        with_it = f", with what it installed for the app from that remote, which nothing updates now: {shown(', '.join(refs), 300)}"
        return app_id, (f"This Flatpak bundle set up a remote of its own on this computer, {what}. The remote was taken "
                        f"out again. {kept}{with_it if refs else ''}")
    left = still + theirs()
    own_error = f"{str(failed).rstrip('.')}. " if failed else ""       # why flatpak's install failed, before what the bundle left
    if left:
        raise InstallError(f"{own_error}This Flatpak bundle set up a remote of its own on this computer, {what}, and not all of it "
                           f"could be taken out again: {', '.join(shown(one) for one in left)} is still there. "
                           "The app was not installed")
    refusal = (f"{own_error}This Flatpak bundle set up a remote of its own on this computer, {what}. It was taken out again, "
               "with what was installed from it, and the app wasn't installed")
    # Flathub's own repository, and the user has no Flathub: "Add Flathub?" (R16.3.4), where adding it is what the install
    # lacks. That is an install flatpak made, of an app AppKata hadn't installed before, and one not yet made again.
    asks = failed is None and not had_it and not add_flathub
    if asks and flatpak.FLATHUB not in before and all(flatpak.is_flathub(url) for url in added.values()):
        raise NeedsFlathub(refusal)
    raise InstallError(refusal)


def _bundle_refs(printed: str) -> list[str]:
    """The IDs of the apps `flatpak install` says it installed or updated, in the order it printed
    them: each `app/<ID>/<arch>/<branch>` ref. flatpak prints one line a ref, "Installing
    runtime/org.kde.Platform/x86_64/6.9" then "Installing app/org.example.App/x86_64/stable", and
    words the line by the language while the ref stays as it is. A runtime's ref is no app's."""
    return re.findall(r"(?<![\w./-])app/([A-Za-z_][\w-]*(?:\.[\w-]+)+)/[^/\s]*/[^/\s]+", printed)


def _bundle_app(printed: str) -> str:
    """The ID of the app a Flatpak bundle held (R4.3.2), which the record keeps for Uninstall and
    Open (R4.1, R4.7): from flatpak's own `app/` ref, then asked of flatpak, which must have that
    app installed for the user. The ID was guessed as the first word with two dots in what flatpak
    printed, and a bundle that pulls in its runtime prints the runtime first: the record held
    the runtime's ID, so Uninstall failed ("it is needed for" the app) and Open ran the runtime;
    and output that matched nothing left an empty ID, whose record Uninstall deleted with the
    Flatpak still installed (CR1.3-44). No ID that flatpak doesn't confirm reaches a record."""
    refs = _bundle_refs(printed)
    if not refs:
        raise InstallError("flatpak didn't say which app it installed, so it can't be tracked")
    app_id = refs[-1]              # what a bundle needs is installed before the bundle's own app
    inf = flatpak.info(app_id)
    if not inf or not inf.get("ref", f"app/{app_id}/").startswith(f"app/{app_id}/"):
        raise InstallError(f"flatpak said it installed {app_id}, but {app_id} isn't installed for you")
    return app_id


def kept_versions(db: DB, url: str) -> list[str]:
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    rec = json.loads(row["record"] or "{}") if row else {}
    return [k["version"] for k in rec.get("kept", []) if os.path.lexists(k["path"])]


def installed_sha256(rec: dict, version: str) -> str:
    """The SHA-256 of the file this version of an installed app was installed from, as AppKata
    computed it over the download (R10.3.4, R8.4.5.1; CR1, #467): what a reviewer's digest is
    compared with and what a review's Details say, never what the forge reports now for a file of
    that name, which the project can have replaced since. The record keeps one for each version it
    has, so a kept version made current again (:func:`switch_to`) has that of its own file. ""
    for a copy AppKata didn't download: one it adopted, or one from a package channel."""
    return (rec.get("sha256") or {}).get(version, "")


def switch_to(db: DB, app: dict, version: str, portable: "Portable", date: str = "") -> dict:
    """Make a kept older version current again, without downloading (R4.3.1.5).

    The app's name is stored with the record, as an install stores it: the version is activated
    under the name the app has now, so its Start-menu shortcut on Windows is that name's, and a
    later update that fails is taken back under the name in the app's row (:func:`_undo_portable`).
    The record alone was stored: after the project renamed its app and the user switched to a
    kept version, the row still held the old name, and a cancelled update's take-back made a
    shortcut of that name and deleted the one the record names, each with a prompt (#780's last
    check, K1-1)."""
    row = db.one("SELECT * FROM installs WHERE url=?", (app["url"],))
    rec = json.loads(row["record"] or "{}")
    k = next((x for x in rec.get("kept", []) if x["version"] == version), None)
    if not k or not os.path.lexists(k["path"]):
        raise InstallError(f"{version} isn't kept")
    portable = _where_it_is(rec, portable)
    check_not_running(rec.get("target", ""), app["name"])
    stored = json.loads(row["record"] or "{}")
    _check_before_placing(stored, app, portable, app_id_of(rec, app), rec["target"])
    rec["kept"] = [rec["current"]] + [x for x in rec["kept"] if x is not k]
    rec["current"] = k
    try:
        _activate(rec, _as_its_row_is(db, app), portable, rec["target"])
        retired = _retain(rec, max(portable.keep, len(rec["kept"])))
        db.x("UPDATE installs SET name=?, version=?, date=?, record=?, installed_at=? WHERE url=?",
             (app["name"], version, date or row["date"], json.dumps(rec), now(), app["url"]))
    except BaseException:           # the version that was current is current again, as its record says (CR1.3-15)
        _undo_portable(db, app, rec, stored, portable, rec["target"], {})
        raise
    _forget(retired)
    return rec


def rewrite_launcher(db: DB, app: dict, portable: "Portable") -> dict:
    """Regenerate ~/bin/apps/<app>/run for the current version and grant set, without reinstalling
    (R17.4): used when the user changes an installed app's sandbox, and by AppKata's start for a
    launcher that is not today's. `app["sandbox"]` is the resolved grant set (or None/Off to drop
    the launcher). The launcher is written with where each granted folder led when its grant was
    judged, as the record keeps it, and only a folder new to the set is judged now, the user's
    own Save included (:func:`_sandbox_launcher`; CR1.5-53).

    An app that updates itself (`app["autoUpdate"]`, R4.10) and has a launcher is in version
    folders, where AppKata updated it (R17.12). When its sandbox is turned Off here it updates
    itself again, so it goes back to the fixed-name layout of R4.10.2, without its kept versions
    (R4.10.5). If a step after the rename fails, the layout, the links, the launcher and the
    record are put back as they were. An app in that layout has no `current` link whatever the
    options say, here as at its install.

    Whatever step fails, the app is put back as it was, and the error is raised for the caller to
    report: its launcher, its app-menu script and entry, its command link and its private home
    (#689's review, P4-B3: the sandbox turned Off and the entry's write failing on a full disk
    left the launcher removed under a record that still named it, the script running the program,
    the entry passing it --appkata-menu and no command link, and nothing repaired it). What the
    change can replace or remove is kept first (:func:`_keep_aside`), so putting it back renames,
    links and removes, and writes nothing (:func:`_put_back`). #689's review, P5-2: the take-back
    activated the stored record again, which wrote the same files on the disk that had just
    refused one, so on a disk that stays full it failed at the same write, and left the command
    link removed and a private home the change made. Where even that can't put something back,
    the error is a :class:`NotPutBack` that names it."""
    with _ACTIVATE_LOCK:                # nothing else activates the app between what is kept and the change
        row = db.one("SELECT * FROM installs WHERE url=?", (app["url"],))
        if not row:
            return {}
        rec = json.loads(row["record"] or "{}")
        if not rec.get("current") or OS != "linux":
            return rec
        portable = _where_it_is(rec, portable)
        stored, target, gs, app_id = json.loads(row["record"]), rec["target"], app.get("sandbox"), app_id_of(rec, app)
        retired, moved, was, kept = [], None, _was_there(app_id, rec["target"]), {"files": {}, "links": {}}
        try:
            _keep_aside(kept, stored, app_id, portable)        # before anything changes
            try:
                if (app.get("autoUpdate") and rec.get("launcher") and (not gs or sandbox.level_of(gs) == "off")
                        and not rec.get("selfUpdating") and not rec.get("selfInstalled")):
                    retired, moved = _enter_fixed_layout(rec, app, portable, target)
                if rec.get("selfUpdating"):
                    portable = replace(portable, stable_name=False, keep=0)
                _activate(rec, _as_its_row_is(db, app), portable, target)
                db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), app["url"]))
            except BaseException as e:
                left = []
                if moved:               # back in version folders, under the record that says so
                    fixed, before, aside = moved
                    try:
                        if os.path.lexists(fixed) and not os.path.lexists(before):
                            os.replace(fixed, before)
                        if aside and os.path.lexists(aside) and not os.path.lexists(fixed):
                            os.replace(aside, fixed)
                    except OSError:
                        log.exception("couldn't move %s back to %s", fixed, before)
                        left.append("the folder of its current version")
                left += _put_back(kept, rec, stored, app_id, portable, target, was)
                if left and isinstance(e, Exception):
                    raise NotPutBack(str(e) or type(e).__name__, left) from e
                raise
        finally:
            _drop_aside(kept)
    if moved:                   # a sandboxed AppImage's unpacked copies: it runs Off now (R17.7)
        for k in [stored["current"]] + stored.get("kept", []):
            _remove_extracted(k)
    _forget(retired)
    return rec


def _keep_aside(kept: dict, rec: dict, app_id: str, portable: "Portable") -> None:
    """Keep in `kept` what a sandbox change can replace or remove (:func:`rewrite_launcher`), so
    that putting it back writes nothing (:func:`_put_back`): the launcher, its identity marker, the
    private home's owner record and the app-menu files, each as a hard link beside its place
    (`<path>.<pid>.was`, removed by :func:`_drop_aside`; what a change or a write stopped part-way
    left beside it is removed first, :func:`_sweep_beside`), or as its bytes where the file system
    makes no hard links; a path with nothing there as None; and the links `rec` names, by their
    targets. Filled as it goes, so what it made is dropped if it stops part-way."""
    paths = _kept_paths(rec, app_id, portable.root)
    _sweep_beside(paths)                # what an earlier change or write couldn't remove
    for p in paths:
        if os.path.islink(p):
            kept["files"][p] = ("link", os.readlink(p))
        elif os.path.isfile(p):
            aside = f"{p}.{os.getpid()}.was"
            try:
                os.link(p, aside, follow_symlinks=False)
                kept["files"][p] = ("aside", aside)
            except OSError:             # a file system with no hard links: its bytes, written back if need be
                with open(p, "rb") as f:
                    kept["files"][p] = ("bytes", f.read(), os.stat(p).st_mode & 0o7777)
        elif not os.path.lexists(p):
            kept["files"][p] = None
    kept["links"].update({link: os.readlink(link) for link in rec.get("links", []) if os.path.islink(link)})


def _kept_paths(rec: dict, app_id: str, root: str) -> list[str]:
    """The files of an installed app, `rec` its record and `root` its install folder, that a sandbox
    change can replace or remove (:func:`_keep_aside`): its launcher, its identity marker, its
    private home's owner record and its app-menu files."""
    paths = [rec.get("launcher"), sandbox.launcher_path(app_id, root), sandbox.identity_path(app_id),
             sandbox.home_owner_path(app_id), _menu_link_path(app_id), _menu_entry_path(app_id)]
    return list(dict.fromkeys(p for p in paths + [f for f in rec.get("files", []) if _is_menu_file(f)] if p))


def _shared_paths() -> list[str]:
    """The files every launcher write writes beside the app's own (sandbox.write_launcher), which
    belong to no app: the seccomp filter, the file-argument helper and the xdg-open shim."""
    return [sandbox.seccomp_path(), sandbox.forward_path(), os.path.join(sandbox.shims_dir(), "xdg-open")]


def _sweep_beside(paths: list[str], kinds: tuple[str, ...] = ("was", "tmp")) -> list[str]:
    """Remove what a process stopped part-way (killed, the power gone) left beside these files: a
    hard link a sandbox change kept (`<path>.<pid>.was`, :func:`_keep_aside`) and a file a write
    hadn't finished (`<path>.<pid>.tmp`, :func:`_write_whole`), of the `kinds` asked for; nothing
    else beside them. Called with the activation lock held, so no change or write of this process
    is under way. Returns what it removed; one it can't remove is logged with why (R14.2) and left
    for the next time. #689's review, P6-B2: only the app's next sandbox change removed a .was, and
    nothing a .tmp, so an uninstall left the old menu script and entry, identity marker and owner
    record beside where they were. P7-B1a: a removal that failed was logged without its reason."""
    gone = []
    for p in paths:
        for kind in kinds:
            for left in glob.glob(glob.escape(p) + ".*." + kind):
                if re.fullmatch(r"[0-9]+", left[len(p) + 1:-len(kind) - 1]) and not os.path.isdir(left):
                    try:
                        os.remove(left)
                        gone.append(left)
                    except OSError as e:
                        log.warning("couldn't remove %s: %s", left, e.strerror or e)
    return gone


def sweep_left_beside(db: DB) -> list[str]:
    """AppKata's start: remove what a process stopped part-way left beside the files of every
    portable app it installed (:func:`_sweep_beside`), as the app's next sandbox change and its
    uninstall do, and beside the files all the sandboxed apps' launchers share
    (:func:`_shared_paths`: a write's `.tmp` only, nothing keeping them aside). The App log gets a
    line for each app whose files it removed something beside, naming what, and one for the shared
    files. Returns what it removed. #689's review, P7-B1b: the start removed them and said nothing
    of it, though it logs each launcher and command link it changes; P7-B2: the shared files are
    written the same way at every launcher write, and no sweep reached what a stopped one left."""
    if OS != "linux":
        return []
    gone = []
    with _ACTIVATE_LOCK:
        for row in db.all("SELECT name, record FROM installs ORDER BY name"):
            rec = json.loads(row["record"] or "{}")
            if rec.get("current") and rec.get("target"):
                here = _sweep_beside(_kept_paths(rec, app_id_of(rec, {"name": row["name"]}),
                                                 rec.get("root") or os.path.dirname(rec["target"])))
                if here:
                    log.info("removed what a stopped change or write left beside the files of %s: %s", row["name"], ", ".join(here))
                gone += here
        here = _sweep_beside(_shared_paths(), ("tmp",))
        if here:
            log.info("removed what a stopped write left beside the files every sandboxed app's launcher uses: %s", ", ".join(here))
        gone += here
    return gone


def _put_back(kept: dict, rec: dict, prev: dict, app_id: str, portable: "Portable", target: str, was: dict) -> list[str]:
    """Put back what a failed sandbox change replaced or removed (:func:`_keep_aside`), by renames,
    links and removals, each step whatever the one before did: the links the change made removed,
    each kept file renamed back to its place and each file the change made removed, the links the
    stored record `prev` names pointed at their targets again, and a private home the change made
    for an app that runs unsandboxed removed, so it is still one that has none (R17.13). `rec` is
    the record as far as the change wrote it. Returns the parts that couldn't be put back, as
    :class:`NotPutBack` names them; [] when all was."""
    left: list[str] = []
    own = (portable.root, os.path.dirname(target))
    launcher = {prev.get("launcher"), sandbox.launcher_path(app_id, portable.root), sandbox.identity_path(app_id)}

    def part(path: str) -> str:
        if path in launcher:
            return "its launcher"
        if path == sandbox.home_owner_path(app_id):
            return "its private home"
        if _is_menu_file(path):
            return "its app-menu entry"
        return "its stable name link" if os.path.dirname(path) == target else "its command link"

    def step(name: str, fn) -> None:
        try:
            fn()
        except Exception:       # noqa: BLE001 -- the change's own error is the one raised; this one is named
            log.exception("couldn't put back %s of %s", name, app_id)
            if name not in left:
                left.append(name)

    def restore(path: str, k) -> None:
        if k is None:
            _remove_path(path)                      # the change made it
        elif k[0] == "aside":
            if not (os.path.lexists(path) and os.path.samestat(os.lstat(path), os.lstat(k[1]))):
                os.replace(k[1], path)              # the file as it was, where the change replaced or removed it
        elif k[0] == "link":
            _relink(path, k[1])
        elif not (os.path.isfile(path) and not os.path.islink(path) and _read(path) == k[1]):
            _write_whole(path, k[1], k[2])

    for link in [l for l in rec.get("links", []) if l not in kept["links"]]:
        step(part(link), lambda link=link: _remove_links([link], own))
    for path, k in kept["files"].items():
        step(part(path), lambda path=path, k=k: restore(path, k))
    # a menu file the change made under a name nothing kept: the entry's icon, where the row names another kind now
    for path in [f for f in rec.get("files", []) if _is_menu_file(f) and f not in kept["files"]]:
        step(part(path), lambda path=path: _remove_path(path))
    for link, to in kept["links"].items():
        step(part(link), lambda link=link, to=to: _relink(link, to))
    home = sandbox.sandbox_home(app_id)
    if was.get("home") is False and not prev.get("launcher") and os.path.isdir(home):
        step("its private home", lambda: shutil.rmtree(home))
    return left


def _relink(link: str, to: str) -> None:
    """Point `link` at `to` again, as it pointed before (:func:`_put_back`), replacing a link a
    change put there; anything else at its place is not AppKata's to replace."""
    if os.path.islink(link) and os.readlink(link) == to:
        return
    if os.path.lexists(link) and not os.path.islink(link):
        raise OSError(f"{link} isn't a link")
    if os.path.lexists(link):
        os.remove(link)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(to, link)


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _drop_aside(kept: dict) -> None:
    """Remove the hard links :func:`_keep_aside` made that are still beside their files: after the
    change was written, or put back. One it can't remove is logged with why (R14.2; #689's review,
    P7-B1a) and goes at the next sweep (:func:`_sweep_beside`)."""
    for k in kept["files"].values():
        if k and k[0] == "aside" and os.path.lexists(k[1]):
            try:
                os.remove(k[1])
            except OSError as e:
                log.warning("couldn't remove %s: %s", k[1], e.strerror or e)


def refresh_command_link(db: DB, app: dict, portable: "Portable") -> bool:
    """The command link's step of an activation (:func:`_activate_linux`), alone, as AppKata starts
    (R4.3.1.3): a link that wasn't made, its name being a command or its place the user's, is made
    once the name and the place are free; a link whose name has since become a command is removed
    (only while it is AppKata's), and the record says why. Whether the app runs sandboxed, and
    whether this system can sandbox, change nothing here, and nothing else of the app is touched: a
    link already in place stays as it is. The start rewrote only a sandboxed app's launcher, and only
    one not up to date, so a link came back, or went from ahead of a newly installed command, only
    at the app's next update (#689's review, P1-1). `portable` is the app's options (the link's folder is
    the one its record names, else theirs); its record's own options say whether it has a command.
    Returns whether the record changed; it is stored then.

    On Windows the link is a `.cmd` (R15.6): one whose name has become a command, or is reserved, is
    removed, and one that wasn't made for its name is written once the name is free (CR1, #687)."""
    if OS not in ("linux", "windows"):
        return False
    with _ACTIVATE_LOCK:
        row = db.one("SELECT record FROM installs WHERE url=?", (app["url"],))
        rec = json.loads(row["record"] or "{}") if row else {}
        if not rec.get("current") or not rec.get("target") or not rec.get("exec") or rec.get("selfInstalled"):
            return False
        p = _options_of(rec, portable)
        if not p.command_dir:
            return False
        before = json.dumps(rec, sort_keys=True)
        if OS == "windows":
            from . import windows
            app_id = app_id_of(rec, app)
            link = os.path.join(p.command_folder, app_id + ".cmd")
            shims = list(rec.get("shims", []))
            if why := command_link_refusal_windows(app_id, link):
                if link in shims:
                    windows.remove_shim(link)       # (only while it is one AppKata wrote)
                    shims.remove(link)
                rec["commandRefused"] = why
            elif link not in shims and rec.get("commandRefused"):
                try:
                    shims.append(windows.write_shim(p.command_folder, app_id, rec["exec"]))
                    rec.pop("commandRefused", None)
                except windows.NoCommandLink as e:
                    rec["commandRefused"] = str(e)
                except FileExistsError as e:        # the user's file is there now: left, and said
                    rec["commandRefused"] = str(e)
            rec["shims"] = shims
            if json.dumps(rec, sort_keys=True) == before:
                return False
            db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), app["url"]))
            log.info("command link %s: %s", link, rec.get("commandRefused") or "made")
            return True
        app_id, own = app_id_of(rec, app), (p.root, os.path.dirname(rec["target"]))
        link = os.path.join(p.command_folder, app_id)
        links = list(rec.get("links", []))
        if why := _link_refusal(link, own) or command_link_refusal(app_id, link):
            if link in links:
                _remove_links([link], own)
                links.remove(link)
            rec["commandRefused"] = why
        else:
            if not os.path.lexists(link):
                _link(rec["exec"], link, own)
            if link not in links:
                links.append(link)
            rec.pop("commandRefused", None)
        rec["links"] = links
        if json.dumps(rec, sort_keys=True) == before:
            return False
        db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), app["url"]))
        log.info("command link %s: %s", link, rec.get("commandRefused") or "made")
        return True


def remove_version(db: DB, url: str, version: str) -> None:
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    rec = json.loads(row["record"] or "{}")
    for k in [x for x in rec.get("kept", []) if x["version"] == version]:
        check_not_running(k["path"] if os.path.isdir(k["path"]) else "", version)
        _remove_path(k["path"])
        _remove_extracted(k)
        rec["kept"].remove(k)
    db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), url))


def uninstall(db: DB, url: str, confirmed: bool = False, progress=None, cancel=None, on_wait=None,
              remove_sandbox: bool = False) -> list[str]:
    """Reverse what install recorded (R4.7). User data in the home folder is kept. A
    package whose removal takes other packages with it raises NeedsConfirmation unless `confirmed`,
    and one whose removal would take what the computer needs raises Refused (:func:`_apply`).
    `remove_sandbox`: also delete the app's private sandbox home (R17.14).

    Returns what the record names and is still there afterward, for the caller to say: only what
    is AppKata's is removed (a folder inside the install folder the app was installed into, a link
    that leads there, R4.3.1.3), and a folder can fail to delete. The app's row goes either way,
    and nothing said what stayed (CR1.3-12: every version of an app, once its record's root was
    another folder). The private home is in it when it was to be removed and couldn't be removed
    whole (R17.14; CR1.5-20)."""
    row = db.one("SELECT * FROM installs WHERE url=?", (url,))
    if not row:
        return []
    rec = json.loads(row["record"] or "{}")
    if rec.get("package"):
        # a dry run first: anything else it would remove is shown first, and some removals are refused
        # (R16.4.3)
        why = uninstall_blocker(rec)
        if why:
            raise InstallError(why)
        if pkgbackend.installed_version(rec["package"], rec.get("manager")):
            _apply(pkgbackend.backend(), "remove", [rec["package"]], confirmed, progress, cancel, on_wait)
    if rec.get("msix"):
        _remove_package(rec["msix"])
    elif rec.get("installer"):
        _uninstall_windows(row["name"], rec)
    if OS == "windows" and rec.get("target"):
        _remove_portable_windows(rec, row["name"])
    if rec.get("flatpak"):
        try:
            flatpak.uninstall(rec["flatpak"], system=rec.get("installation") == "system")
        except flatpak.FlatpakError as e:
            raise InstallError(str(e)) from None
    _remove_links(rec.get("links", []), (rec.get("root") or apps_dir(), os.path.dirname(rec.get("target") or "")))
    root = os.path.realpath(rec.get("root") or apps_dir())
    for f in rec.get("files", []):
        if os.path.isdir(f) and os.path.realpath(f).startswith(root + os.sep):
            _remove_tree(f)
        elif os.path.isfile(f) and (os.path.basename(f).startswith("appkata-") or _is_menu_file(f)):
            os.remove(f)
    left = [p for p in dict.fromkeys(rec.get("files", []) + rec.get("links", [])) if os.path.lexists(p)]
    if left:
        log.warning("uninstalling %s left %s in place", row["name"], ", ".join(left))
    db.x("DELETE FROM installs WHERE url=?", (url,))
    if OS == "linux":                           # only once the app itself is gone, not before a step can fail
        app_id = app_id_of(rec, {"name": row["name"]})
        sandbox.remove_identity(app_id)          # goes with the launcher; the home may stay (R17.14)
        sandbox.revoke_documents(app_id)         # what it was handed is no later app's of that id (R17.14; CR1.5-25)
        if remove_sandbox and not sandbox.remove_sandbox_home(app_id):
            left.append(sandbox.sandbox_home(app_id))       # said like the rest that stayed; it is still this app's (CR1.5-20)
        if rec.get("current") and rec.get("target"):     # what a stopped change or write left beside its files (P6-B2)
            with _ACTIVATE_LOCK:
                _sweep_beside(_kept_paths(rec, app_id, rec.get("root") or os.path.dirname(rec["target"])))
    return left


def install_msvcrt(read: dict | None = None) -> str:
    """Download Microsoft's Visual C++ run-time, check it's signed by Microsoft, and install it for
    everyone (R15.18.3). Returns "ok" or "restart". `read`, when given, is told the download's own version
    ("download": the file's, "" where it has none to read), which says what the install could bring at most:
    where the DLL Windows loads is still older than an app needs after it, that tells a download that is too
    old from a DLL the install didn't replace (#1107's review, P2-12)."""
    from . import windows
    folder = downloads_dir()
    os.makedirs(folder, exist_ok=True)
    file = os.path.join(folder, "vc_redist.x64.exe")
    try:
        got = download(windows.VC_REDIST_URL, file)
        status, signer = windows.authenticode(file)
        if status != "Valid" or signer != "Microsoft Corporation":
            raise InstallError("the Visual C++ run-time download isn't signed by Microsoft; nothing was installed")
        if read is not None:
            try:
                read["download"] = windows.file_version(file)
            except OSError as e:
                read["download"] = ""
                log.warning("couldn't read the version of the Visual C++ run-time download: %s", e)
        try:        # with administrator rights: from a copy held to the file whose signature was just read (R15.7.5)
            code = windows.run_elevated(file, got, "/install /quiet /norestart")
        except (OSError, TimeoutError) as e:
            raise InstallError(f"couldn't run the Visual C++ run-time installer: {e}") from None
        _elevated_refusal(code)
        meaning = windows.exit_meaning(code)
        if meaning == "cancelled":
            raise Cancelled()
        if meaning == "busy":
            raise InstallError("another installation is running. Try again when it's finished")
        if meaning == "failed":
            raise InstallError(f"the Visual C++ run-time installer exited with code {code}")
        # (with a restart pending the DLL is still the one from before: it is not "the version installed")
        log.info("the Visual C++ run-time's installer ended (%s): the DLL Windows loads reads %s",
                 "a restart of Windows finishes it" if meaning == "restart" else "done", windows.msvcrt_installed() or "none")
        return meaning
    finally:
        if os.path.exists(file):
            _drop(file)


def _drop(file: str) -> None:
    """Remove a download that is not to be used again. One that can't be removed (a folder is at
    its path, or Windows holds the file for another program) stays and is logged: this runs as an
    install ends, and what the install itself says, its error or that it is done, is what the user
    is told. A failure here took its place."""
    try:
        os.remove(file)
    except OSError as e:
        log.warning("couldn't remove the download %s: %s", file, e)


def _remove_portable_windows(rec: dict, name: str) -> None:
    """A portable app's shortcut, command link, junction and folder (R4.3.1.4, R15.5, R15.6). The
    shortcut goes first: for an app for everyone Windows asks for administrator rights, and when
    that prompt is declined, or the shortcut can't be deleted, nothing has been removed yet and
    the app is as it was (:func:`_remove_shortcut`)."""
    from . import windows
    check_not_running(rec.get("target", ""), name)
    for x in rec.get("shortcuts", []):
        _remove_shortcut(x, rec.get("target", ""))
    for x in rec.get("shims", []):
        windows.remove_shim(x)
    for l in rec.get("links", []):
        windows.remove_link(l)
    rec["shortcuts"], rec["shims"], rec["links"] = [], [], []
    root = os.path.realpath(rec.get("root") or apps_dir())
    t = rec.get("target", "")
    if t and os.path.isdir(t) and os.path.realpath(t).startswith(root + os.sep):
        _remove_tree(t)                         # with what the app left read-only in it (CR1.4-74)


def _remove_package(full_name: str) -> None:
    """Remove the `.msix` package a record names (R15.7.4), as it is installed now: the version that is there,
    which is another than the recorded one where the package was updated outside AppKata, and nothing where it
    was removed from Windows' Settings since, which is no failure, as an installer's entry that is gone is none
    (R15.4.1). The recorded full name, which holds the version, was handed to `Remove-AppxPackage`, which fails
    for a package that isn't installed: every move of such an app failed, "with the app as it was", and so did
    its Uninstall, under a record of a package that wasn't there (pass 3 of #1096's review, P3-25)."""
    from . import windows
    try:
        there = windows.msix_installed(full_name)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(_package_error("remove the package", "list its packages", e)) from None
    if there:
        try:
            windows.msix_remove(there)
        except (OSError, subprocess.SubprocessError) as e:
            raise InstallError(_package_error("remove the package", "remove the package", e)) from None


def _package_error(could: str, slow: str, e: Exception) -> str:
    """What an install or an uninstall says of a PowerShell run for a package that failed (R15.7.4): what Windows
    couldn't do (`could`) with its own last line, or, for a run that didn't end in its time, what Windows didn't
    do (`slow`) and in how long.
    A run's time limit raises `subprocess.TimeoutExpired`, which is no `OSError`: the lookup of the package that
    is installed now (`Get-AppxPackage`, slow on some computers: CR1, #801) let it through, so an Uninstall ended
    with a traceback and nothing said, and a move with PowerShell's whole command line in a toast (pass 4 of
    #1096's review, P4-8)."""
    if isinstance(e, subprocess.TimeoutExpired):
        limit = f"{e.timeout / 60:g} minutes" if e.timeout >= 600 else f"{e.timeout:g} seconds"
        return f"Windows didn't {slow} in {limit}"
    return f"Windows couldn't {could}: {e}"


def _uninstall_for_a_move(name: str, old: dict) -> None:
    """Uninstall an installer's copy or an `.msix` package (`old`, its record) ahead of the move's new install
    (R15.4.1), an installer's by its own uninstaller. None is run where the copy's Uninstall entry is gone already (uninstalled from Windows'
    Settings since): there is no copy to remove, and the move goes on."""
    from . import windows
    if old.get("msix"):             # a package, which Windows removes (R15.7.4)
        _remove_package(old["msix"])
        return
    entry = old.get("entry")
    if entry and windows.entry_id(entry) not in windows.uninstall_entries():
        return
    _uninstall_windows(name, old)


def _scope_of_the_new_copy(app: dict, kind: str, portable: "Portable") -> str:
    """Whom a move's new copy is installed for, which is what is said of one that didn't run (R15.4.1): a
    package is the user's alone (R15.7.4), an installer's is the scope :func:`_run_installer` runs it for (Just me
    for a kind that is for the user alone), and a portable copy's is the one asked. The scope the app was
    asked for was said of all three: "its install for everyone didn't run" of an `.msix`, which installs for the
    user alone (pass 3 of #1096's review, P3-26).

    "" for an installer that decides its scope itself (`windows.scopes` gives it none to ask: plain NSIS, WiX,
    InstallShield, one nothing classifies): nothing knows whom it would have installed for, and the message then
    names no one. "me" was said of each, so an app installed for everyone whose next installer, a per-machine
    one, was declined read "its install for you alone didn't run" (pass 4, P4-6; its question 1: B)."""
    exe_kind = app.get("exeKind") or "unknown"
    if OS != "windows" or kind not in ("exe", "msi", "msix") or (kind == "exe" and exe_kind == "portable"):
        return portable.scope
    from . import windows
    asked = windows.scopes(kind, exe_kind)
    if not asked:
        return ""
    return portable.scope if portable.scope in asked else "me"


def _moved_out(db: DB, app: dict, was: dict, scope: str, why: object, code: str = MOVED_OUT) -> None:
    """End a move whose old copy was uninstalled and whose new install then didn't run (R15.4.1): nothing of the
    app is installed, so no record says it is, and the message says what is so, in place of the install's own
    error (`why`, which the log keeps). `scope` is the new install's (:func:`_scope_of_the_new_copy`), and `was`
    the old copy's version and file as the install read them at its start. `code` is the message's: the new
    install didn't run, or (MOVED_OUT_STILL_OPEN) its installer is still open, and may yet install the app."""
    log.warning("%s is uninstalled: its old copy was removed for the move, and the new install didn't run: %s", app["name"], why)
    db.x("DELETE FROM installs WHERE url=?", (app["url"],))
    if code == MOVED_OUT_STILL_OPEN:
        raise MovedOut(wording.say(code, name=app["name"]), was["version"], was["asset"],
                       "its move's new installer was still open after an hour") from None
    raise MovedOut(wording.say(MOVED_OUT, name=app["name"], scope=scope), was["version"], was["asset"]) from None


def _names_in(folder: str) -> list[str]:
    """What a folder holds, by name: [] for one that isn't there or can't be read."""
    try:
        return os.listdir(folder) if folder and os.path.isdir(folder) else []
    except OSError:
        return []


def _remove_earlier_copy(name: str, old: dict, new: dict, old_files: list[str]) -> str:
    """Remove the portable copy a move leaves behind, once the new one is installed (R15.4.1): `old` is its
    record, `new` the new copy's, and `old_files` what the old copy's folder held before the new install began.
    (An installer's old copy never comes here: it is uninstalled before the new install,
    :func:`_uninstall_for_a_move`.)

    It raises while nothing is removed yet: the app is running (InUse), or its Start-menu shortcut's prompt was
    declined or failed, as :func:`_remove_portable_windows` stops there. After that it goes on, and returns what
    the install is to say of the parts that stayed ("" when none did): a new portable copy taken back then would
    leave the app with neither copy whole. Each part that stayed is named, its folder, each command link and
    each shortcut that couldn't be read: the note named the first it found and no other, and it is the only
    place they are named, since the record that named them is replaced (pass 5 of #1096's review, question 1: B).

    Only the old copy goes, never what is the new copy's:

    - A shortcut, command link or link the new record names too stays. A portable app moved between Just me and
      Everyone has its command link at one path for both, and the removal of the old copy deleted the link the
      new copy had just written, and took its folder off the PATH (pass 2 of #1096's review, P2-8).
    - A Start-menu shortcut goes only while it still starts the program the old record made it for. An installer
      that installs into the old copy's folder and writes its own shortcut at the same name (electron-builder's
      per-user installer: `<Programs>\\<name>.lnk`) had it deleted, as one that "starts a program in that folder",
      and the app had no Start-menu entry (pass 3, P3-21).
    - Of the folder, what it held before the new install goes, and the folder itself when that leaves it empty.
      It was deleted whole, and the folder of a portable app for Just me is the one Inno Setup's and
      electron-builder's per-user installers install into by default (`%LOCALAPPDATA%\\Programs\\<name>`, names
      that differ only in case being one on Windows): the installer's new copy went with the old one, under a
      record that said it was installed (P2-3).

    A folder that can't be deleted was never said: Windows' removal takes every error (:func:`_remove_tree`),
    and the install said "installed" alone; and an OSError removing a link ended an install that had gone
    through as an error (P2-6)."""
    from . import windows
    target = old.get("target", "")
    check_not_running(target, name)
    unread = []             # the old copy's shortcuts that can't be read: kept, and said (below)
    for x in old.get("shortcuts", []):
        if x in new.get("shortcuts", []):
            continue
        starts = _still_starts(x)
        if starts is None:
            unread.append(x["path"])
        elif starts:
            _remove_shortcut(x, target)
    # (the same file under another spelling of its folder is the same file: other letters' case, a junction or a
    # `subst` drive to the command links folder. Compared as text, the old path was "not the new copy's", and the
    # file the new record names was deleted with nothing said: what still held of P2-8 at pass 3)
    where = lambda path: os.path.normcase(os.path.realpath(path))
    theirs = {where(x) for x in new.get("shims", []) + new.get("links", [])}
    links = [(x, windows.remove_shim) for x in old.get("shims", []) if where(x) not in theirs] + \
            [(l, windows.remove_link) for l in old.get("links", []) if where(l) not in theirs]
    for path, remove in links:
        try:
            remove(path)
        except OSError as e:
            log.warning("couldn't remove %s of %s's earlier copy: %s", path, name, e)
    # (inside the folder its apps are in: a root that is a drive's own, `D:\\`, ends in the separator already, and
    # `root + os.sep` matched nothing under it, so an old copy under a Just me folder at a drive's root was never
    # removed, with nothing said: pass 3 of #1096's review, P3-27)
    stayed: list[tuple[str, str]] = []          # (why, which file or folder) of each part that is still there
    root = os.path.realpath(old.get("root") or apps_dir())
    if target and os.path.isdir(target) and os.path.realpath(target).startswith(root.rstrip(os.sep) + os.sep):
        for n in old_files:
            try:
                if windows.is_junction(os.path.join(target, n)):
                    os.rmdir(os.path.join(target, n))
                else:
                    _remove_path(os.path.join(target, n))       # with what the app left read-only in it (CR1.4-74)
            except OSError as e:
                log.warning("couldn't remove %s of %s's earlier copy: %s", n, name, e)
        now_in = _names_in(target)
        if not now_in:
            with contextlib.suppress(OSError):
                os.rmdir(target)
        if os.path.isdir(target) and (not now_in or set(now_in) & set(old_files)):
            stayed.append(("its folder couldn't be deleted", target))
        # ...and a folder that holds only what came since is the new copy's by now: it stays, and nothing is said
    for path, remove in links:          # one outside the folder that is still there, and still the old copy's
        if os.path.lexists(path) and (remove is windows.remove_link or windows.is_shim(path)):
            stayed.append(("its link couldn't be removed", path))
    # A shortcut of the old copy that couldn't be read is kept, since nothing tells whose it is by now, and it is
    # named, as a link that can't be removed is: it had a line in the log alone, and a Start-menu entry that
    # starts a program which is deleted by now stayed with nothing said (pass 4 of #1096's review, question 3: A).
    for path in unread:
        if os.path.lexists(path):
            stayed.append(("its Start-menu shortcut couldn't be read", path))
    if not stayed:
        return ""
    # one message, each part after the first in the same form: "Earlier copy not removed: <cause> (delete <folder>);
    # <cause> (delete <link>)"
    return "; ".join([wording.say(EARLIER_NOT_DELETED, cause=stayed[0][0], folder=stayed[0][1])]
                     + [wording.say(EARLIER_ALSO, cause=why, folder=path) for why, path in stayed[1:]])


def _still_starts(x: dict) -> bool | None:
    """Whether a Start-menu shortcut a record names still starts the program that record made it for
    (`x["target"]`): one that starts another by now is another's, though it be a program in the same folder.
    None for a shortcut that can't be read, of which neither is known.

    The two programs are the same by their names or, for one on a disk, by their real paths, as
    `windows.shortcut_is_for` compares them: the shell writes a program's path its own way (a short 8.3 name, the
    folder behind a junction or a `subst` drive). They were compared as text alone, so a shortcut that still
    starts the old copy's program under another spelling was kept, and its program deleted with the old folder:
    a dead Start-menu entry, with nothing said (pass 4 of #1096's review, P4-7)."""
    from . import windows
    at = os.path.normcase(os.path.normpath(x["path"]))
    try:
        starts = windows.shortcut_targets(x["path"]).get(at, "")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.warning("couldn't read which program %s starts: %s", x["path"], e)
        return None
    made_for = x.get("target") or ""
    if not starts or not made_for:
        return False
    same = lambda p: os.path.normcase(os.path.normpath(p))
    real = lambda p: os.path.normcase(os.path.realpath(p))
    return same(starts) == same(made_for) or (not starts.startswith("\\\\") and real(starts) == real(made_for))


def _not_removed(old: dict, why: InstallError) -> str:
    """What an install says of the old copy its move couldn't remove, after the new one is installed."""
    cause = "it is running" if isinstance(why, InUse) else getattr(why, "cause", "") or str(why)
    if old.get("installer"):
        return wording.say(EARLIER_NOT_UNINSTALLED, cause=cause)
    return wording.say(EARLIER_NOT_DELETED, cause=cause, folder=old.get("target", ""))


def _uninstall_windows(name: str, rec: dict) -> None:
    """Run the uninstaller recorded from the app's Uninstall entry (R15.8.2)."""
    from . import windows
    entry = rec.get("entry")
    if OS != "windows" or not entry:
        raise NoUninstaller(f"no uninstall command is known for {name} (uninstall it from Windows Settings → Apps)",
                            "no uninstall command is known")
    prog, args, elevate = windows.uninstall_command(entry, rec.get("installer", ""))
    if not prog:
        raise NoUninstaller(f"{name}'s Uninstall entry has no uninstall command; uninstall it from Windows Settings → Apps",
                            "its Uninstall entry has no uninstall command")
    try:
        code = windows.shell_execute(prog, args, elevate=elevate)
    except (OSError, TimeoutError) as e:
        raise InstallError(f"couldn't run the uninstaller: {e}") from None
    meaning = windows.exit_meaning(code)
    if meaning == "cancelled":
        raise Cancelled()
    if meaning == "failed":
        raise InstallError(f"the uninstaller exited with code {code}")
    eid = windows.entry_id(entry)
    for _ in range(60):             # NSIS uninstallers finish from a copy of themselves
        if eid not in windows.uninstall_entries():
            return
        time.sleep(1)
    raise InstallError(f"{name} is still listed in Windows Settings → Apps after its uninstaller ran")


def launch(db: DB, url: str, on_failed=None, grace: float = applog.GRACE):
    """Start the installed app. Its output goes to logs/apps/<id>.log (appended; the generated
    launcher writes there itself when started from the menu, so every way of starting the app leaves
    the same trace), its last lines into the App log when it exits, and `on_failed(code, last_lines)`
    is called when it fails to start (R14.2, :func:`applog.watch`): a sandboxed launch can
    fail before the app runs — bwrap refused, the AppImage didn't unpack, a CLI tool refused its
    folder — and the user should see why rather than nothing happening. Returns the watching thread
    for a portable app (tests join it), else None.

    Every road gives the app the user's environment and nothing of AppKata's own (platform.child_env;
    CR1, #982): the plain start here, `flatpak run`, a package's menu entry (_launch_package), and on
    Windows the program itself or the shell's start of it (windows.launch)."""
    row = db.one("SELECT * FROM installs WHERE url=?", (url,))
    if not row:
        raise InstallError("not installed")
    rec = json.loads(row["record"] or "{}")
    if OS == "windows":
        return _launch_windows(row["name"], rec)
    if rec.get("exec"):
        app_id, marked = app_id_of(rec, {"name": row["name"]}), bool(rec.get("launcher"))
        try:
            logfile, out = applog.open_app_log(app_id, row["name"])
        except OSError as e:
            # The app's log can't be had (the log folder is one this account can't write, or a file is in its way): the
            # app is started all the same, its output discarded, and the App log says why (R14.2.1). Since a start goes
            # on without a log folder it can't write (R14.4; CR1, #886), this is reachable, and the error left Open's
            # slot: the app didn't start and nothing was said (PR #1085's review, P1-5). With no file to find the
            # launcher's mark in, a launch that fails is told by its time alone.
            log.warning("%s's output isn't kept: %s (%s)", row["name"], e.strerror or e, applog.app_log_path(app_id))
            logfile, out, marked = os.devnull, open(os.devnull, "ab"), False
        with out:
            since = out.tell()
            p = subprocess.Popen([rec["exec"]], start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=subprocess.STDOUT, env=child_env())
        return applog.watch(p, row["name"], logfile, on_failed, grace, since=since, launcher=marked)
    elif rec.get("flatpak"):
        subprocess.Popen(["flatpak", "run", rec["flatpak"]], start_new_session=True, env=child_env())
    elif rec.get("package"):
        from .platform import linux_family
        _launch_package(row["name"], rec["package"], rec.get("manager") or ("apt" if linux_family() == "debian" else "dnf"))


_SPACE = " \t\n\r\f"           # what GLib's key file reader takes for white space (g_ascii_isspace: no \v)
# A key's name as GLib's g_key_file_is_key_name allows it: no `=`, `[` or `]`, not ending in a space,
# and a locale in brackets of letters and digits (any script's), `_`, `-`, `.` and `@`. GLib steps over
# a character's continuation bytes (0x80-0xBF) with it, valid or not, so one after an allowed
# character is taken with it, and one first in the locale isn't (#689's review, P4-B4: a lone such
# byte refused the whole file, which GLib loads and the menu shows).
_KEY = re.compile(r"[^=\[\]]*[^=\[\] ](\[(?:[\w.@-][\udc80-\udcbf]*)*\])?")
_ESCAPES = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}


def _key_file(path: str) -> dict | None:
    """The keys of a desktop entry's [Desktop Entry] group, {key: value as written}, read as GLib
    reads a key file (`g_key_file_load_from_file`), or None where GLib loads no entry from the file.
    The file is bytes, split at each line break; a carriage return before one is dropped, and the
    last line keeps its own; a NUL ends a line (GLib reads each as a C string). A line's leading
    white space is dropped; an empty line or one starting with `#` is a comment; a `[group]` line,
    white space after it allowed, starts a group, and a group named twice is one; any other line is
    `key=value`, `=` the one delimiter, white space around it dropped, keys as written (case
    counts), a key given twice its last value. A line that is none of these, a key before the first
    group or one GLib's key names don't allow (a space before its locale's bracket among them), a
    group name with a bracket or a control character, an `Encoding` other than UTF-8 in the first
    group, and a first group other than [Desktop Entry], and GLib refuses the file; so does it here
    (#689's review, P2-2: the file was read with configparser, which folds keys to lower case, takes
    an indented line for more of the line before it, `:` for `=`, and `;` for a comment). A byte
    that isn't UTF-8 refuses no file: GLib checks a value when it is asked for as a string, and has
    none then (:func:`_key_string`), so such bytes are kept as they are (surrogate escapes) and a
    key's or a group's name may hold them (P3-1: the whole file was refused, and Open passed over an
    entry the menu shows for a Latin-1 Comment[fr]). White space is GLib's, which a vertical tab
    isn't."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > 1 << 20:
            return None
        with open(path, "rb") as f:
            lines = f.read().decode("utf-8", "surrogateescape").split("\n")
    except OSError:
        return None
    groups: dict[str, dict] = {}
    keys = None
    for i, line in enumerate(lines):
        if line.endswith("\r") and i < len(lines) - 1:
            line = line[:-1]
        line = line.split("\x00", 1)[0].lstrip(_SPACE)
        if not line or line.startswith("#"):
            continue
        if m := re.fullmatch(r"\[([^\]]*)\][ \t]*", line):
            if not m.group(1) or re.search(r"[\[\x00-\x1f\x7f]", m.group(1)):
                return None
            keys = groups.setdefault(m.group(1), {})
            continue
        key, eq, value = line.partition("=")
        key = key.rstrip(_SPACE)
        if not eq or keys is None or not _KEY.fullmatch(key):
            return None
        value = value.lstrip(_SPACE)
        if key == "Encoding" and keys is next(iter(groups.values())) and value.lower() != "utf-8":
            return None
        keys[key] = value
    return groups["Desktop Entry"] if groups and next(iter(groups)) == "Desktop Entry" else None


def _key_string(value: str | None, as_list: bool = False):
    """A key file's string value as GLib's `g_key_file_get_string` has it, its escapes (`\\s`, `\\n`,
    `\\t`, `\\r`, `\\\\`) turned back into what they stand for; with `as_list`, its list
    (`g_key_file_get_string_list`), split at each `;` but an escaped one. None for no value, one
    holding any other escape, or one with a byte that isn't UTF-8 (:func:`_key_file`), as GLib has
    no value then."""
    if value is None or _NOT_UTF8.search(value):
        return None
    pieces, piece, i = [], "", 0
    while i < len(value):
        c = value[i]
        if c == "\\":
            nxt = value[i + 1:i + 2]
            if nxt in _ESCAPES:
                piece += _ESCAPES[nxt]
            elif as_list and nxt == ";":
                piece += ";"
            else:
                return None
            i += 2
            continue
        if as_list and c == ";":
            pieces.append(piece)
            piece = ""
        else:
            piece += c
        i += 1
    if not as_list:
        return piece
    return pieces + ([piece] if piece else [])


def _shown_on_this_desktop(only: list[str] | None, never: list[str] | None) -> bool:
    """Whether an entry is for this desktop by its `OnlyShowIn` and `NotShowIn` lists (None: no such
    key): the names in $XDG_CURRENT_DESKTOP, in their order, the first one either list names
    deciding; with none named, it is shown unless it has `OnlyShowIn`, even an empty one (the
    Desktop Entry Specification, as GLib reads it)."""
    for desktop in (d for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d):
        if desktop in (only or []):
            return True
        if desktop in (never or []):
            return False
    return only is None


def _runs(path: str) -> bool:
    """Whether GLib takes `path` for a program (g_file_test's IS_EXECUTABLE, not a folder)."""
    return os.access(path, os.X_OK) and not os.path.isdir(path)


def _found_program(program: str, working_dir: str | None = None) -> str | None:
    """Where GLib 2.80 finds `program` (`g_find_program_for_path`, which GDesktopAppInfo asks of an
    entry's `TryExec` and of the first word of its `Exec`, `working_dir` the entry's `Path`), or
    None: a relative path is taken from `working_dir` first where there is one; a path, or a
    relative one with a `/`, is tried as it is, from the working directory; failing that, a
    program not named by an absolute path is looked for in each folder of the PATH (an empty one
    is the working directory, none at all `/bin:/usr/bin:.`), a relative one joined to
    `working_dir` again. So `./prog` and `../bin/prog` are found on the PATH (#689's review,
    P4-3: only the working directory was looked in, and Open passed over an entry the menu shows
    and starts)."""
    path = os.path.join(working_dir, program) if working_dir and not os.path.isabs(program) else program
    if os.path.isabs(path) or os.sep in program:
        if _runs(path):
            return os.path.join(os.getcwd(), path)
        if os.path.isabs(program):
            return None
    search = os.environ.get("PATH")
    for folder in ("/bin:/usr/bin:." if search is None else search).split(os.pathsep):
        candidate = os.path.join(folder, program) if folder else program
        if working_dir and not os.path.isabs(candidate):
            candidate = os.path.join(working_dir, candidate)
        if _runs(candidate):
            return os.path.join(os.getcwd(), candidate)
    return None


def _exec_argv(command: str) -> list[str] | None:
    """The words of an entry's `Exec`, split as GLib splits it (`g_shell_parse_argv`), or None where
    GLib can't, and then loads no entry: a quote left open, a backslash or a `#` ending it, nothing
    in it. White space is a space, a tab or a line break, so a carriage return or a vertical tab is
    part of a word; a `#` that starts it or follows a space or a line break begins a comment to the
    end of the line; outside quotes a backslash takes the next character as it is, and drops a
    line break; single quotes take everything up to the next; inside double quotes a backslash
    escapes only `"`, `\\`, `$`, a backtick and a line break, and is kept before anything else.
    #689's review, P4-B5: shlex.split, which splits at a carriage return, knows no comment and
    keeps a backslash before `$` in double quotes, took `Exec=prog` and a carriage return for
    `prog`, which GLib looks for as `prog` and the carriage return, and doesn't show."""
    tokens, token, quote, odd, i, n = [], "", "", False, 0, len(command)
    while i < n:
        c = command[i]
        if quote == "\\":            # the character after a backslash outside quotes
            if c != "\n":
                token += "\\" + c
            quote = ""
        elif quote == "#":           # a comment, to the end of its line, the line break too
            while i < n and command[i] != "\n":
                i += 1
            quote = ""
            if i == n:
                break
            c = command[i]
        elif quote:                  # in quotes, kept as written; a double quote after an odd run of backslashes doesn't end them
            if c == quote and not (quote == '"' and odd):
                quote = ""
            token += c
        elif c in " \t\n":
            if token:
                tokens.append(token)
            token = ""
        elif c in "'\"":
            token, quote = token + c, c
        elif c == "\\" or (c == "#" and (i == 0 or command[i - 1] in " \n")):
            quote = c
        else:
            token += c
        odd = not odd if c == "\\" else False
        i += 1
    if token:
        tokens.append(token)
    return [_unquoted(t) for t in tokens] if tokens and not quote else None


def _unquoted(word: str) -> str:
    """One word of an `Exec` as :func:`_exec_argv` found it, its quotes and escapes taken off as
    GLib takes them (`g_shell_unquote`)."""
    out, i, n = [], 0, len(word)
    while i < n:
        c = word[i]
        if c == "\\":
            if i + 1 < n and word[i + 1] != "\n":
                out.append(word[i + 1])
            i += 2
        elif c == "'":
            end = word.index("'", i + 1)
            out.append(word[i + 1:end])
            i = end + 1
        elif c == '"':
            i += 1
            while word[i] != '"':
                if word[i] == "\\" and word[i + 1] in '"\\`$\n':
                    i += 1
                out.append(word[i])
                i += 1
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _installed_program(word: str, working_dir: str | None = None) -> bool:
    """Whether the program an entry names (`TryExec`, the first word of `Exec`) is here to run, as
    GLib finds it (:func:`_found_program`, `working_dir` the entry's `Path`)."""
    return _found_program(word, working_dir) is not None


def _menu_entry(path: str):
    """The [Desktop Entry] group of an app-menu entry the desktop's menu shows here, or None: not an
    application, hidden (`NoDisplay`, `Hidden`), for other desktops than this one (`OnlyShowIn`,
    `NotShowIn`), its program not installed (`TryExec`, or the first word of `Exec`), or not
    readable. These are the Desktop Entry Specification's rules as GLib applies them, which is what
    the menus of the desktops AppKata supports read entries with (R5.7.4; #689's review, P1-B4: only
    `NoDisplay` and `Hidden` were read, and a package's entry for KDE alone was opened on GNOME),
    the file read as GLib reads it (:func:`_key_file`), and its booleans as GLib's: `true` or `1`,
    white space after it allowed, and anything else not true (P2-2: `NoDisplay=1` was shown, and
    `NoDisplay=True` hidden), `Exec` split as GLib splits it (:func:`_exec_argv`) and a program
    found as GLib finds it (:func:`_found_program`, from the entry's `Path` first; P4-B5, P4-3)."""
    entry = _key_file(path)
    if entry is None or _key_string(entry.get("Type")) != "Application":
        return None
    if any(entry.get(k, "").rstrip(_SPACE) in ("true", "1") for k in ("NoDisplay", "Hidden")):
        return None
    if not _shown_on_this_desktop(_key_string(entry.get("OnlyShowIn"), True), _key_string(entry.get("NotShowIn"), True)):
        return None
    folder = _key_string(entry.get("Path"))
    if (try_exec := _key_string(entry.get("TryExec"))) and not _installed_program(try_exec, folder):
        return None
    if command := _key_string(entry.get("Exec")):
        words = _exec_argv(command)
        if not words or not _installed_program(words[0], folder):
            return None
    return entry


def _package_entries(package: str, manager: str) -> list[str]:
    """The app-menu entries that open a system package (R5.7.4's Open): the `.desktop` files it put in
    an `applications` folder that the menu shows, the one named after the package first. A package
    that ships none may have its program's entry in another of its family (neovim's `nvim.desktop`
    is neovim-runtime's): then the entries in the system's applications folders whose program is a
    file the package installed."""
    cmd = ["dpkg-query", "-L", package] if manager == "apt" else ["rpm", "-ql", package]
    if not shutil.which(cmd[0]):
        return []
    try:
        listed = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []
    stem = lambda p: os.path.basename(p)[:-len(".desktop")]       # noqa: E731
    own = [p for p in listed if p.endswith(".desktop") and os.path.basename(os.path.dirname(p)) == "applications"
           and _menu_entry(p) is not None]
    if own:
        return sorted(own, key=lambda p: (_squash(package) not in _squash(stem(p)), stem(p)))
    files = {os.path.realpath(p) for p in listed if os.path.isfile(p)}
    found = []
    for folder in _APPLICATIONS:
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".desktop"))
        except OSError:
            continue
        for name in names:
            entry = _menu_entry(os.path.join(folder, name))
            words = (_exec_argv(_key_string(entry.get("Exec")) or "") or []) if entry is not None else []
            while words and (os.path.basename(words[0]) == "env" or re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0])):
                words = words[1:]
            program = words and _found_program(words[0], _key_string(entry.get("Path")))
            if program and os.path.realpath(program) in files:
                found.append(os.path.join(folder, name))
    return found


# where the system's app-menu entries are, for a package's program whose entry another package ships
_APPLICATIONS = ("/usr/share/applications", "/usr/local/share/applications")


def _launch_package(name: str, package: str, manager: str) -> None:
    """Open for a system package: its own app-menu entry, started as the desktop starts it (`gio
    launch`, else `gtk-launch`). Its name says nothing of its program's (`libreoffice-writer` installs
    `lowriter`; `openssh-clients`, `ssh`), and a program named after it may be another package's
    (CR1.3-21)."""
    entries = _package_entries(package, manager)
    if not entries:
        raise InstallError(f"{name} has no app-menu entry to open it with")
    if shutil.which("gio"):
        cmd = ["gio", "launch", entries[0]]
    elif shutil.which("gtk-launch"):
        cmd = ["gtk-launch", os.path.basename(entries[0])]
    else:
        raise InstallError(f"couldn't open {name}: neither gio nor gtk-launch is on this computer")
    subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=child_env())


def _launch_windows(name: str, rec: dict) -> None:
    from . import windows
    try:
        if rec.get("exec"):
            windows.launch(rec["exec"], through_shell=bool(rec.get("motw")))
            return
        if rec.get("msix"):
            windows.powershell("$p=Get-AppxPackage | ? PackageFullName -eq $env:AK_N | Select -First 1;"
                               "$id=@((Get-AppxPackageManifest $p).Package.Applications.Application)[0].Id;"
                               "Start-Process ('shell:AppsFolder\\' + $p.PackageFamilyName + '!' + $id)", {"AK_N": rec["msix"]},
                               started=True)        # the app's start: the user's environment, as every road's (CR1, #982)
            return
        icon = ((rec.get("entry") or {}).get("DisplayIcon") or "").split(",")[0].strip('"')
        if icon.lower().endswith(".exe") and os.path.isfile(icon) and not re.search(r"unins|uninstall", icon, re.I):
            windows.launch(icon)
            return
    except OSError as e:
        raise InstallError(f"couldn't start {name}: {e}") from None
    raise InstallError(f"open {name} from the Start menu")


# ---------------------------------------------------------------- package channels (R16)
class NeedsFlathub(InstallError):
    """The Flathub remote isn't configured for this user: ask "Add Flathub?" first (R16.3.4).

    For a release's Flatpak bundle that gets its runtime from Flathub (R4.3.2), `refusal` is what
    the install ends with when the answer isn't Yes, and what the error says to a caller that
    asks nobody: the words of any remote a bundle brings (:func:`_install_bundle`)."""
    def __init__(self, refusal: str = ""):
        super().__init__(refusal or "Flathub isn't set up on this computer")
        self.refusal = refusal


def _apply(be, action: str, names: list[str], confirmed: bool, progress, cancel, on_wait) -> None:
    """Have the package backend install, upgrade or remove, after its dry run (R16.3.5, R16.4.3).
    Two of its answers go to the caller as they are, for the plan dialog: a plan that needs the
    user's OK (`NeedsConfirmation`), and one AppKata refuses because it would remove what the
    computer needs (`Refused`). Every other failure is an install error. `Refused` was made one
    too, so the dialog that shows a refused plan, in red and with Close alone, was never reached:
    the refusal was a line in a toast (CR1.3-53)."""
    try:
        be.apply(action, names, confirmed=confirmed, progress=progress, cancel=cancel, on_wait=on_wait)
    except (NeedsConfirmation, Refused):
        raise
    except PackageError as e:
        raise InstallError(str(e)) from None


def uninstall_blocker(rec: dict) -> str:
    """Why a package can't be uninstalled from AppKata, or "" (R16.4.3)."""
    if not rec.get("package") or not pkgbackend.installed_version(rec["package"], rec.get("manager")):
        return ""
    be = pkgbackend.backend()
    facts = be.facts([rec["package"]])
    if rec["package"] in facts.auto or rec.get("wasAuto"):
        return "Other software on this computer needs it"
    if facts.blocked([rec["package"]]):
        return "This computer needs it"
    return ""


def channel_verdict(rec: dict) -> dict:
    """What checked the copy a channel's record is of, as the record keeps it (R16.3.6): asked of
    flatpak and the package manager each time the copy is installed, adopted or updated, never
    taken as given. A Flatpak is "signed" when its remote is one flatpak checks against the
    remote's key, a package when a repository whose key is checked offers the installed version;
    `signer` is that remote or repository. Otherwise "unverified", and `repository` is the
    package's unkeyed repository, if it has one."""
    if rec.get("channel") == "flatpak":
        remote = rec.get("remote", "")
        if flatpak.checks_signatures(remote, rec.get("installation") == "system"):
            return {"verified": "signed", "signer": "Flathub" if remote == flatpak.FLATHUB else remote}
        return {"verified": "unverified", "signer": ""}
    return pkgbackend.signed_by(rec["package"], rec.get("manager"))


def remote_refusal(remote: str) -> str:
    """Why no Flatpak can be installed from this remote, or "" (R16.3.4): a remote other than
    Flathub that the user's own installation doesn't have. AppKata adds no remote but Flathub
    (R16.1.2), and installs a Flatpak for the user alone, which a remote set up for all users
    only can't serve. The install raised NeedsFlathub for such a remote, so the user was asked
    "Add Flathub?", and asked again after each Yes: adding Flathub doesn't add the remote, and
    nothing ever named the one that was missing (CR1.3-38). The install dialog's card says the
    same words and can't be chosen (channelui.Channels.cards).

    And for Flathub, a remote of the user's that has its name and isn't it (R16.1.2): a Flathub
    link is never installed from there, and "Add Flathub?" can't help while the name is taken."""
    if remote == flatpak.FLATHUB:
        # Flathub by its address, never by its name alone (R16.1.2; pr-review of #779, B1-1)
        url = flatpak.not_flathub()
        return "" if url is None else f"Your flathub Flatpak remote isn't Flathub: it fetches from {shown(url, 200) or 'nowhere'}"
    if flatpak.has_remote(remote):
        return ""
    if flatpak.has_remote(remote, system=True):
        return f"The {remote} Flatpak remote is set up for all users only, not for you"
    return f"The {remote} Flatpak remote isn't set up on this computer"


def install_channel(db: DB, app: dict, option: dict, progress=None, cancel=None, phase=None, on_wait=None,
                    confirmed: bool = False, add_flathub: bool = False) -> dict:
    """Install from a Flatpak remote or the distribution's repositories (R16.3.4, R16.3.5).
    `option` is a card from channels.options(). Returns the install record (also stored)."""
    from . import channels
    if app.get("foreign"):
        raise InstallError("installed another way (adopt or uninstall that copy first)")   # R4.5.3, R16.4.2
    if phase:
        phase("Installing")
    if option["channel"] == "flatpak":
        remote = option.get("remote") or flatpak.FLATHUB
        if why := remote_refusal(remote):
            raise InstallError(why)
        if not flatpak.has_remote(remote):         # Flathub, the one remote AppKata adds (R16.1.2)
            if not add_flathub:
                raise NeedsFlathub()
            flatpak.add_flathub()
        meta = flatpak.metadata(option["value"], remote)
        try:
            got = flatpak.install(option["value"], remote, progress, cancel)
        except flatpak.FlatpakError as e:
            raise InstallError(str(e)) from None
        rec = {"channel": "flatpak", "flatpak": got.app_id, "remote": remote, "commit": got.commit,
               "installation": "user", "branch": got.branch,
               "perms": flatpak.permissions(meta), "extraData": flatpak.extra_data_host(meta)}
        rec.update(channel_verdict(rec))
        raw, kind, asset = got.version, "flatpak", f"{remote} {got.app_id}"
        version = channels.project_version("flatpak", got.version) or got.version
    elif option["channel"] == "package":
        be = pkgbackend.backend()
        name = option["value"]
        _apply(be, "install", [name], confirmed, progress, cancel, on_wait)
        raw = pkgbackend.installed_version(name, be.manager)
        rec = {"channel": "package", "package": name, "manager": be.manager, "pkgVersion": raw,
               "origin": option.get("origin", "")}
        rec.update(channel_verdict(rec))
        kind, asset = be.manager, name
        version = channels.project_version(be.manager, raw)
    else:
        raise InstallError(f"unknown channel {option.get('channel')}")
    db.x("""INSERT OR REPLACE INTO installs(url, name, version, date, asset, kind, record, installed_at)
            VALUES(?,?,?,?,?,?,?,?)""", (app["url"], app["name"], version, "", asset, kind, json.dumps(rec), now()))
    log.info("installed %s %s from %s", app["name"], raw, option["channel"])
    return rec


def update_channel(db: DB, url: str, progress=None, cancel=None, on_wait=None, confirmed: bool = False,
                   commit: str = "") -> dict:
    """Update a channel install (R16.5.5); a Flatpak `commit` installs that older build and
    pins it (R16.5.7)."""
    from . import channels
    row = db.one("SELECT * FROM installs WHERE url=?", (url,))
    if not row:
        raise InstallError("not installed")
    rec = json.loads(row["record"] or "{}")
    system = rec.get("installation") == "system"
    if rec.get("channel") == "flatpak":
        old = rec.get("perms") or []
        try:
            inf = flatpak.update(rec["flatpak"], system, commit, progress, cancel)
            if commit:
                flatpak.mask(rec["flatpak"], system)
        except flatpak.FlatpakError as e:
            raise InstallError(str(e)) from None
        rec["commit"] = inf.get("commit", rec.get("commit", ""))
        rec["perms"] = flatpak.permissions(flatpak.installed_metadata(rec["flatpak"], system)) or old
        raw = inf.get("version", "")
        version = channels.project_version("flatpak", raw) or row["version"]
    elif rec.get("channel") == "package":
        be = pkgbackend.backend()
        _apply(be, "upgrade", [rec["package"]], confirmed, progress, cancel, on_wait)
        raw = pkgbackend.installed_version(rec["package"], rec.get("manager"))
        rec["pkgVersion"] = raw
        version = channels.project_version(rec.get("manager", ""), raw)
    else:
        raise InstallError("not installed from a channel")
    rec.pop("pending", None)
    rec.update(channel_verdict(rec))        # of the copy that is installed now
    db.x("UPDATE installs SET version=?, record=?, installed_at=? WHERE url=?", (version, json.dumps(rec), now(), url))
    return rec


def set_pinned(db: DB, url: str, pinned: bool) -> None:
    """A Flatpak is pinned with flatpak mask, which stops every updater (R16.5.6); packages can't be."""
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    rec = json.loads(row["record"] or "{}") if row else {}
    if rec.get("channel") == "package":
        raise InstallError("packages can't be pinned: that would change the whole system")
    if rec.get("channel") == "flatpak":
        try:
            (flatpak.mask if pinned else flatpak.unmask)(rec["flatpak"], rec.get("installation") == "system")
        except flatpak.FlatpakError as e:
            raise InstallError(str(e)) from None


def set_update_owner(db: DB, url: str, owner: str) -> None:
    """Install options → Updates: "system" or "appkata" (R16.5.3)."""
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    if not row:
        return
    rec = json.loads(row["record"] or "{}")
    rec["updates"] = owner
    db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), url))
