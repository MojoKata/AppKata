"""Package channels (R16.1): which Flatpak and which distribution package an app has,
whether each link checks out against the project, how a package's version maps to the project's,
and which way to install is recommended."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from . import urls, versions
from .db import DB, now
from .flatpak import FLATHUB
from .http import Http, NotFound, SourceError
from .platform import OS, linux_family

FLATHUB_API = "https://flathub.org/api/v2"
RAW = "https://raw.githubusercontent.com"
MATCHES, UNCHECKED, MISMATCH = "matches", "unchecked", "mismatch"


def in_own_flatpak() -> bool:
    """AppKata runs inside a Flatpak sandbox (there's no Flatpak of AppKata, but it can be run in one):
    channels are off there (R16.10)."""
    return os.path.exists("/.flatpak-info")


def enabled() -> bool:
    return OS == "linux" and not in_own_flatpak()


def manager() -> str:
    """"apt" or "dnf" for this computer's distribution, or ""."""
    fam = linux_family()
    return {"debian": "apt", "fedora": "dnf"}.get(fam, "")


def distro_name() -> str:
    """"Ubuntu", "Fedora", "Linux Mint"… for labels (R16.2.3, R16.3.1)."""
    from .autoupdate import os_release
    name = os_release().get("NAME", "").replace(" GNU/Linux", "").strip()
    if name.endswith(" Linux") and not name.startswith("Linux"):        # "Fedora Linux" → "Fedora"
        name = name[:-6]
    return name or "Distribution"


# ---------------------------------------------------------------- Trusts' lines (R10.3.1)
def _trusts_for(db: DB, url: str) -> list[dict]:
    """A Trust's channel lines for an app (`Flatpak`, `Debian package`, `Fedora package`, `Channel`, as trustfile
    parses them): those of the one Trust whose recommendations apply to the app (catalog.recommender: the Trust
    picked for it, else yours, else the highest Score's, then name), as its review has them for the version being
    installed, else the installed version, else its newest (R16.1.3, R4.3.1.6). None or one: what another Trust
    says of a line this one leaves out is not added, as for every recommended value. They were the first Trust's
    that had each line, read at the installed version, so the dialog said "Settings recommended by" one Trust over
    another's Flatpak, and a line written for a later version was offered for an older one (#1107's review,
    question Q2-5 and P2-9). Only a Trust that is yours or whose file was verified: another's lines aren't read."""
    from .catalog import recommender
    one = recommender(db, url, "linux")
    t = db.one("SELECT name, own, score, verified_commit FROM trusts WHERE id=? AND enabled=1", (one["id"],)) if one else None
    if not t or not (t["own"] or t["verified_commit"] is not None):
        return []
    o = one["options"]
    ch = str(o.get("channel") or "").lower()
    return [{"name": t["name"], "own": t["own"], "score": t["score"], "flatpak": str(o.get("flatpak") or ""),
             "debian": str(o.get("debianPackage") or ""), "fedora": str(o.get("fedoraPackage") or ""),
             "channel": ch if ch in ("release", "flatpak", "package") else ""}]


# ---------------------------------------------------------------- links (R16.1.3)
@dataclass
class Link:
    kind: str                 # "flatpak" | "package"
    value: str                # app ID, or package name
    remote: str = "flathub"   # for a Flatpak
    manager: str = ""         # for a package: "apt" | "dnf"
    source: str = ""          # "you" | "installed" | "trust" | "appstream"
    via: str = ""             # the Trust's name, or the AppStream component ID
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "value": self.value, "remote": self.remote, "manager": self.manager,
                "source": self.source, "via": self.via}


def _flatpak_value(v: str) -> tuple[str, str]:
    parts = v.split()
    return (parts[0], parts[1]) if len(parts) >= 2 else ("flathub", parts[0] if parts else "")


def links(db: DB, url: str, catalog=None, mgr: str | None = None, ignore_mine: bool = False) -> dict[str, Link]:
    """The app's Flatpak and package, the first that applies of: yours (Source settings), the channel
    the app is installed through, a Trust's lines, AppStream (R16.1.3). A name match alone never links.
    `ignore_mine`: what would apply without yours (Source settings' placeholders, R2.6.7).

    The installed channel is the install record's, whoever's line linked it when it was installed: since a
    Trust's lines are those of the one Trust whose recommendations apply (Q2-5), an app installed through
    Bob's Flatpak line lost the link as soon as another Trust became that one (the user's own review of it,
    a higher Score's), unsaid: App Detail listed no channel, Install options… had no card of the installed
    Flatpak and no Updates choice, and the link was no longer checked, while updates still went through
    the record (#1107's review, P3-23)."""
    mgr = manager() if mgr is None else mgr
    out: dict[str, Link] = {}
    src = None if ignore_mine else db.one("SELECT settings FROM sources WHERE url=?", (url,))
    mine = json.loads(src["settings"] or "{}") if src else {}
    if mine.get("flatpak"):
        remote, app_id = _flatpak_value(mine["flatpak"])
        out["flatpak"] = Link("flatpak", app_id, remote, source="you")
    if mine.get("package") and mgr:
        out["package"] = Link("package", mine["package"], manager=mgr, source="you")
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    try:
        rec = json.loads(row["record"] or "{}") if row else {}
    except ValueError:
        rec = {}
    rec = rec if isinstance(rec, dict) else {}
    if rec.get("channel") == "flatpak" and rec.get("flatpak") and "flatpak" not in out:
        out["flatpak"] = Link("flatpak", str(rec["flatpak"]), str(rec.get("remote") or "flathub"), source="installed")
    if rec.get("channel") == "package" and rec.get("package") and "package" not in out and (rec.get("manager") or mgr):
        out["package"] = Link("package", str(rec["package"]), manager=str(rec.get("manager") or mgr), source="installed")
    for t in _trusts_for(db, url):
        if "flatpak" not in out and t["flatpak"]:
            remote, app_id = _flatpak_value(t["flatpak"])
            out["flatpak"] = Link("flatpak", app_id, remote, source="trust", via=t["name"])
        pkg = t["debian"] if mgr == "apt" else t["fedora"] if mgr == "dnf" else ""
        if "package" not in out and pkg:
            out["package"] = Link("package", pkg, manager=mgr, source="trust", via=t["name"])
    if catalog is not None and ("flatpak" not in out or "package" not in out):
        meta = db.one("SELECT appstream_id FROM app_meta WHERE url=?", (url,))
        aid = (meta or {}).get("appstream_id") or ""
        comps = list(catalog.by_project(url))
        if aid:
            c = catalog.by_id(aid)
            comps += [c] if c else []
            comps += [x for x in catalog.components if x.bundle and x.id.lower().removesuffix(".desktop") == aid.lower().removesuffix(".desktop")]
        for c in comps:
            if c.bundle and "flatpak" not in out:
                out["flatpak"] = Link("flatpak", c.id.removesuffix(".desktop"), c.origin or "flathub",
                                      source="appstream", via=c.id)
            elif not c.bundle and c.package and "package" not in out and mgr:
                out["package"] = Link("package", c.package, manager=mgr, source="appstream", via=c.id,
                                      extra={"origin": c.origin})
    return out


def other_links(db: DB, url: str, found: dict[str, Link], mgr: str | None = None) -> list[Link]:
    """The channels other Trusts link for the app that `found`, its own links (:func:`links`), doesn't have: another
    Flatpak (its app ID and remote) or another package than the one linked, or one where the app has none. They
    are no link of the app's (R16.1.3 keeps to the one Trust whose recommendations apply): the install dialog
    offers them behind "Show additional channels…" (R4.9.2; the owner's decision, #1158). Each Trust but that one,
    in the order the dialog lists them (yours, then by Score, then name), as its review has the lines for the
    version being installed; only a Trust that is yours or whose file was verified, as for every line read. A
    channel two Trusts link is the first one's, and `extra["by"]` names each Trust that links it, in that order,
    for the words of its card (:func:`recommended_by`)."""
    from .catalog import recommender, reviewers_of
    mgr = manager() if mgr is None else mgr
    one = recommender(db, url, "linux")

    def key(link: Link) -> tuple:
        return (link.kind, link.value, link.remote if link.kind == "flatpak" else "")
    have = {key(link) for link in found.values()}
    out: list[Link] = []
    theirs_by_key: dict[tuple, Link] = {}
    for r in reviewers_of(db, url, "linux"):
        if one and r["id"] == one["id"]:
            continue
        t = db.one("SELECT name, own, verified_commit FROM trusts WHERE id=? AND enabled=1", (r["id"],))
        if not t or not (t["own"] or t["verified_commit"] is not None):
            continue
        o, theirs = r["options"], []
        if o.get("flatpak"):
            remote, app_id = _flatpak_value(str(o["flatpak"]))
            theirs.append(Link("flatpak", app_id, remote, source="trust", via=t["name"]))
        pkg = str(o.get("debianPackage") or "") if mgr == "apt" else str(o.get("fedoraPackage") or "") if mgr == "dnf" else ""
        if pkg:
            theirs.append(Link("package", pkg, manager=mgr, source="trust", via=t["name"]))
        for link in theirs:
            if link.value and key(link) in theirs_by_key:
                theirs_by_key[key(link)].extra["by"].append(t["name"])
            elif link.value and key(link) not in have:
                have.add(key(link))
                link.extra["by"] = [t["name"]]
                theirs_by_key[key(link)] = link
                out.append(link)
    return out


# The codes of what a card of such a channel says of who links it (R4.9.2; their words are wording.TABLE's): the one
# Trust, or how many where several do.
RECOMMENDED_BY, RECOMMENDED_BY_OTHERS = "label.channel-recommended-by", "label.channel-recommended-by-others"


def recommended_by(names: list[str]) -> str:
    """What the card of a channel other Trusts link says of them (:func:`other_links`' `extra["by"]`): "Recommended
    by <Trust>", or "Recommended by 2 other trusts" where several link it (the owner's walk thru of Jan 1, item 6;
    it said "Linked by <Trust>", the first one's name)."""
    from .wording import say
    return say(RECOMMENDED_BY, trust=names[0]) if len(names) == 1 else say(RECOMMENDED_BY_OTHERS, n=len(names))


def recommended_channel(db: DB, url: str) -> tuple[str, str]:
    """(channel, Trust name) from the `Channel` line of the Trust whose recommendations apply (R16.3.2), or ("", "")."""
    for t in _trusts_for(db, url):
        if t["channel"]:
            return t["channel"], t["name"]
    return "", ""


# ---------------------------------------------------------------- link checks (R16.1.4, R16.1.5)
def checkable(kind: str, remote: str) -> bool:
    """Whether there is anything to check a link against (R16.1.4): a package's, and a Flatpak's
    on Flathub. A Flatpak's check is Flathub's own (its verified flag, the manifest it builds
    from), so it says nothing of the build another remote offers under the same app ID."""
    return kind != "flatpak" or remote == FLATHUB


def get_check(db: DB, url: str, kind: str, value: str, remote: str = "") -> dict:
    """A link's check as it is kept, or the blank one: Unchecked, with no verified flag. `remote`
    is a Flatpak link's own, and only a link on Flathub has a check (`checkable`): for any other
    remote, and where none is named, the answer is the blank one whatever is kept for the app ID.
    The check was kept and read by the app ID alone, so a link `vendor org.example.App` was shown
    with what Flathub says of org.example.App, "vendor · verified", "Matches the project" and
    "Built by Flathub from <tag>", and ranked first as a verified Flatpak, though the build it
    installs is the other remote's, which nobody checked (CR1.6-8)."""
    blank = {"url": url, "kind": kind, "value": value, "state": UNCHECKED, "detail": "", "verified": None, "etag": "",
             "commit_seen": "", "version_seen": "", "tag": "", "built_from": "", "checked_at": None}
    if not checkable(kind, remote):
        return blank
    return db.one("SELECT * FROM channel_checks WHERE url=? AND kind=? AND value=?", (url, kind, value)) or blank


def _save_check(db: DB, c: dict) -> dict:
    c["checked_at"] = now()
    db.x("""INSERT OR REPLACE INTO channel_checks(url, kind, value, state, detail, verified, etag, commit_seen,
            version_seen, tag, built_from, checked_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
         (c["url"], c["kind"], c["value"], c["state"], c["detail"], c["verified"], c["etag"], c["commit_seen"],
          c["version_seen"], c["tag"], c.get("built_from", ""), c["checked_at"]))
    return c


_FORGES = ("github.com", "gitlab.com", "codeberg.org", "gitlab.gnome.org", "invent.kde.org", "gitlab.freedesktop.org",
           "git.sr.ht", "salsa.debian.org", "bitbucket.org")
# Other names a forge's host is reached under, where git and curl fetch the same project: only the
# ones seen to. `www.gitlab.com` is no such name (it leads to GitLab's own site, not to the forge).
_ALSO = {"www.github.com": "github.com", "codeload.github.com": "github.com"}
_PORTS = {"http": 80, "https": 443, "git": 9418, "ssh": 22}
SAME_ID = "same ID as the project's metainfo"
NOT_PLACED = "a source it can't place"      # an Unchecked Flatpak's detail: the ID alone doesn't make this one match
NOT_MADE = "a source the project didn't make"       # another: a source under the project's address that doesn't count, nor this one
NO_COMMIT = "unknown"       # a check's commit_seen for a manifest read where the remote gave no commit
BY_APPSTREAM = "AppStream"  # a package check's detail where the match is the AppStream URLs' and not the packaging metadata's


def _forge(host: str) -> bool:
    return host in _FORGES or host.startswith(("gitlab.", "git.", "codeberg."))


def _host(host: str, scheme: str = "") -> str:
    """A host as it is reached, or "" for one this reader can't say that of: in lower case, without
    the dot that ends an absolute name and without the port its scheme uses anyway, and a forge's
    other name (`_ALSO`) as the forge. Any other port stays, as `urls.parse` keeps an app's own.
    A host that isn't a plain name (a `%`, letters beyond ASCII, an address in brackets) is none:
    curl decodes the one and maps the other, each to a name that isn't the one written."""
    m = re.fullmatch(r"([a-z0-9_-]+(?:\.[a-z0-9_-]+)*)\.?(?::([0-9]*))?", host.lower()) if host.isascii() else None
    if not m:
        return ""
    port = int(m.group(2)) if m.group(2) else None
    name = m.group(1) if port in (None, _PORTS.get(scheme)) else f"{m.group(1)}:{port}"
    return _ALSO.get(name, name)


def _address(u: str) -> tuple[str, list[str]]:
    """(host, the path's parts) of a download or repository address, or ("", []) for one that
    can't be read.

    The parts are those of what is fetched: curl, and git through it, take the dot segments out of
    an address before they ask for it (RFC 3986, 5.2.4). They were kept as parts, so
    `<the project>/../../someone/fork` was "a file under the project" and a Flatpak built from the
    fork matched it. A `%2e` counts as the dot some read it as, and an address with an encoded or
    a backward slash, which hosts read differently, or with white space in it, is none.

    The slashes are looked for in the host and the path, where the host and the project are read.
    They were looked for in the whole address, so a download whose query has one, as
    SourceForge's `...tar.gz?r=https%3A%2F%2Fsourceforge.net%2F...` has, was an address that can't
    be read, which takes the ID's match away, where it is a download host's and counts for
    nothing (pr-review of #779, P2-4).

    The host is the one that is reached (`_host`). It was compared as written: `github.com:443`,
    `github.com.`, `www.github.com` and `codeload.github.com` were hosts of their own and no
    forge's, so a fork's address spelled with one named no project at all (pr-review of #779,
    P1-1).

    The scheme is read in any case, as curl and git read it (RFC 3986, 3.1), and whatever it is:
    only `http`, `https` and `git`, in lower case, were read, so `HTTPS://github.com/someone/fork`
    was no address at all (P1-2)."""
    u = (u or "").strip().strip("'\"")
    if re.search(r"\s|[\x00-\x1f\x7f]", u) or re.search(r"%2f|%5c|\\", re.split(r"[?#]", u, maxsplit=1)[0], re.I):
        return "", []
    m = re.match(r"^([a-z][a-z0-9+.-]*)://(?:[^/@?#]*@)?([^/?#]+)(?:/([^?#]*))?", u, re.I)
    scp = None if m else re.match(r"^(?:[\w.-]+@)?([\w.-]+):([^/?#][^?#]*)", u, re.A)
    host = _host(m.group(2), m.group(1).lower()) if m else _host(scp.group(1)) if scp else ""
    if not host:
        return "", []
    parts: list[str] = []
    for part in ((m.group(3) or "") if m else scp.group(2)).split("/"):
        dots = re.sub("%2e", ".", part, flags=re.I)
        if dots == "..":
            del parts[-1:]
        elif dots not in ("", "."):
            parts.append(part)
    return host, parts


def _beside_a_forge(host: str, own_host: str = "") -> bool:
    """Whether a host that is no forge is one's host all the same, under a name or a port this
    reader doesn't know: `gist.github.com`, `github.com:8443`, and the same of the app's own host.
    What is fetched there may be a project's, and which one isn't for this reader to say."""
    name = host.partition(":")[0]
    return any(name == forge or name.endswith("." + forge)
               for forge in (*_FORGES, *([own_host.partition(":")[0]] if own_host else [])))


def project_of(u: str, own_host: str = "") -> str:
    """The forge project a download or repository URL belongs to, normalized, or "": an address
    on a host that is no forge (a download host, a home page) names no project (CR1.6-7). A forge
    is one of `_FORGES`, a host named like one, or `own_host`, the app's own. The project is the
    path up to a part ending in `.git`, or up to GitLab's `/-/`, so that a project in a subgroup is
    named whole; otherwise its first two parts."""
    host, parts = _address(u)
    if not (_forge(host) or (own_host and host == own_host)):
        return ""
    cut = next((i + 1 for i, part in enumerate(parts) if part.endswith(".git")), 0) or (parts.index("-") if "-" in parts else 0)
    parts = parts[:max(cut, 2)]
    if len(parts) < 2:
        return ""
    return urls.try_normalize(f"https://{host}/{'/'.join(parts).removesuffix('.git')}") or ""


def _judge(url: str, addresses: list[str], counts=None) -> tuple[int | None, list[str], bool]:
    """What a build's sources, or a packaging's addresses, say of the app at `url` (R16.1.4):
    (which of them is the first of the app's own project, or None; the other forge projects they
    name; whether one of them is an address this reader can't place). The app's own is its
    project's address or anything under it (a release's file, an archive of a tag), on its own
    host, whatever that host is, and in whatever case: a forge's paths are the same project in
    any. An address that names no forge project is neither. One that can't be placed is one that
    can't be read (`_address`), or one on a forge's host under another name or port
    (`_beside_a_forge`): it may name a project, so it doesn't count for nothing.

    `counts(i, rest)`, where given, says whether address `i` of the app's own project, with
    `rest` the parts of its path after the project's, is one that counts (`check_flatpak`): one
    that doesn't is neither the app's own nor another project's."""
    try:
        app = urls.parse(url)
    except ValueError:
        app = None
    own_host = app.host if app and app.kind == "forge" else ""
    own_path = app.path.lower().split("/") if own_host else []
    hit, others, doubt = None, [], False
    for i, a in enumerate(addresses):
        host, parts = _address(a)
        under = [part.lower() for part in parts[:len(own_path)]]
        if under:
            under[-1] = under[-1].removesuffix(".git")
        if own_host and host == own_host and under == own_path:
            if hit is None and (counts is None or counts(i, parts[len(own_path):])):
                hit = i
        elif project_of(a, own_host):
            others.append(project_of(a, own_host))
        elif not host or (not _forge(host) and host != own_host and _beside_a_forge(host, own_host)):
            doubt = True
    return hit, others, doubt


_WHOLE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.I)       # a commit given whole: SHA-1's digits, or SHA-256's
_ARCHIVED = re.compile(r"\.(?:tar(?:\.\w+)?|tgz|tbz2?|tb2|txz|zip|bundle|gz|bz2)$", re.I)      # the endings a forge gives the archive of a name
_NAMED_WHOLE = ("tarball", "zipball", "tar.gz", "zip", "legacy.tar.gz", "legacy.zip")      # GitHub's, and its host for archives': `<form>/<name>`
_ASKS = 10          # the most requests to the app's forge about one build's sources (R16.1.5)
# What git lets no branch's or tag's name hold (git-check-ref-format): a space or a control
# character, `~ ^ : ? * [ \`, `..`, `@{`, `//`, a part that starts with a dot or ends in `.lock`,
# a `/` or a dot at its end, a `/` at its start, and `@` alone.
_NO_REFS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|(?:^|/)\.|\.lock(?:/|$)|^/|[/.]$|^@$")

Reading = tuple[str, tuple[str, ...]]       # a name, and the kinds of ref it may be (`heads`, `tags`); no kind: a commit given whole


def _asked_as(name: str, first: str = "tags") -> Reading | None:
    """How a name in a source is asked of the forge: the name, and the kinds of ref it may be in
    the order they are asked, or no kind for a commit given whole. None for a name that is nobody's
    branch or tag however the forge answers.

    flatpak-builder looks a git source's name up among the refs the remote lists: as it is, then
    under `refs/`, under `refs/tags/` and under `refs/heads/` (`lookup_full_ref`), and a forge reads
    the name in an archive's address the same way (GitHub serves `archive/heads/main.tar.gz` and
    `archive/pull/7/head.tar.gz`). So a name written under `heads/` or `tags/`, with `refs/` or
    without, is that branch or that tag. Any other name under `refs/` is another's ref
    (`refs/pull/7/head`), and any other name with a `/` in it is looked for under `refs/` first,
    where it is no branch and no tag (`pull/7/head`). A name of 40 or 64 hex digits is a commit to
    git before it is any ref's name.

    A name that git lets no branch or tag have (`_NO_REFS`) is neither, and nobody is asked: git
    and a forge read `<commit>~0`, `<commit>^0` and `<commit>@{0}` as revisions, each that commit,
    so a fork's commit or a pull request's written so was fetched under the project's address as
    the commit itself is (pr-review of #779, P2-1)."""
    short = name.removeprefix("refs/")
    for kind in ("heads", "tags"):
        if short.startswith(kind + "/"):
            return (short[len(kind) + 1:], (kind,)) if _a_refs_name(short[len(kind) + 1:]) else None
    if short != name or "/" in name:
        return None
    if _WHOLE.fullmatch(name):
        return name.lower(), ()
    return (name, (first, "tags" if first == "heads" else "heads")) if _a_refs_name(name) else None


def _a_refs_name(name: str) -> bool:
    return bool(name) and not _NO_REFS.search(name)


def _in_a_path(tail: list[str], kind: str) -> list[Reading | None]:
    """The readings of the name that a file's address starts with, `raw/<name>/<the file's path>`:
    the address doesn't say where a name written under `refs/heads/` or `refs/tags/` ends, so each
    length is one, but for the last part, which is the file's. Any other name is its first part
    alone. Forgejo and Gitea say what the name is (`raw/branch/<name>/...`, `raw/tag/...`,
    `raw/commit/...`), and serve any object of the repository as `raw/blob/<its digits>`."""
    if kind in ("forgejo", "gitea") and tail[0] in ("branch", "tag", "commit", "blob"):
        if tail[0] in ("commit", "blob"):
            return [_asked_as(tail[1])] if tail[0] == "commit" and len(tail) > 2 and _WHOLE.fullmatch(tail[1]) else []
        under, parts = ("heads" if tail[0] == "branch" else "tags"), tail[1:]
    elif tail[0] == "refs":
        if tail[1:2] not in (["heads"], ["tags"]):
            return []
        under, parts = tail[1], tail[2:]
    else:
        return [_asked_as(tail[0])] if len(tail) > 1 else []
    return [_asked_as(f"refs/{under}/" + "/".join(parts[:n])) for n in range(1, len(parts))]


def _a_releases_file(tail: list[str]) -> bool:
    """Whether a path after `releases/` is a file of one of the project's releases, which only
    the project can put there: `download/<tag>/<file>` (GitHub, Forgejo, Gitea),
    `latest/download/<file>` (GitHub), `<tag>/downloads/<file>` and
    `permalink/latest/downloads/<file>` (GitLab)."""
    return len(tail) >= 3 and (tail[0] == "download" or tail[:2] == ["latest", "download"] or tail[1] == "downloads"
                               or (tail[:3] == ["permalink", "latest", "downloads"] and len(tail) >= 4))


def _names(src: dict, rest: list[str], kind: str = "") -> list[list[Reading]] | None:
    """What a source of the app's own project names to build (R16.1.4), as what its forge is to be
    asked: one entry for each name the source gives, the entry that name's readings, and the name
    is the project's when the forge says one of them is. [] for a source that names nothing (the
    default branch, a release's file); None for one with a name that has no reading (another's
    ref, a commit given by its first digits), and for an address that is none of a forge's ways
    of serving a project's own code. `rest` is the address's path after the project's, `kind` the
    forge's type.

    A name is never judged by how it looks (the owner's decision 12 on pr-review of #779). It
    was: a name with no `/` that wasn't all hex digits was "the project's own tag or branch",
    unasked, and a part of a path that was hex digits was a commit. So `<a fork's commit>~0`,
    which a forge and git read as that commit, was the project's own name (P2-1), a tag `2024` was
    a commit given by its first digits (round 1's open point), and so was a folder `64` inside a
    tag's tree (P2-5).

    A git source names its `branch`, else its `tag`, else its `commit`, else the default branch,
    as flatpak-builder takes them (`get_branch`); where a name is given with a `commit`,
    flatpak-builder holds the name to that commit, so the name is what is built.

    An archive or a file names what the forge reads in its path: the name after `archive/` without
    the archive's ending (GitLab: `archive/<name>/<a file's name>`), the one after `tarball/`,
    `zipball/` and the forms of GitHub's host for archives (`tar.gz/`, `zip/`), and the one a path
    after `raw/` or `blob/` starts with (`_in_a_path`). What follows it there is a file inside
    that name's tree, and is not read. Both are asked of every source, whatever type it says it
    is: neither may be got round by the other.

    Those, the repository itself and a release's file are the addresses that count. Any other
    path under the project's doesn't (pr-review of #779, P2-3): it counted unless a part of it
    was hex digits or a pull request's, and a forge serves under a project's address what anyone
    can put there. On Forgejo and Gitea a file attached to an issue or a comment is
    `<project>/attachments/<uuid>`, so a Flatpak built from an archive a stranger attached to the
    project's tracker was "Matches the project"; GitHub's `files/<id>/...` and GitLab's
    `uploads/<secret>/...` didn't count only because their ids are digits.

    The path is read as the forge reads it, its percent escapes decoded: `%5E0` is `^0`, and
    `%38%36...` the digits of a commit (P2-1). A part that isn't UTF-8 once decoded names nothing
    this reader can ask about."""
    from urllib.parse import unquote_to_bytes
    try:
        rest = [unquote_to_bytes(part).decode("utf-8") for part in rest]
    except UnicodeDecodeError:
        return None
    readings: list[list[Reading | None]] = []
    name, commit = src.get("branch") or src.get("tag") or "", src.get("commit") or ""
    if name:
        readings.append([_asked_as(name, "heads" if src.get("branch") else "tags")])
    elif commit:
        readings.append([_asked_as(commit) if _WHOLE.fullmatch(commit) else None])
    dashed = rest[:1] == ["-"]                                    # GitLab's `/-/archive/...`
    gitlab, rest = kind == "gitlab" or dashed, rest[1:] if dashed else rest
    form, tail = (rest[0], rest[1:]) if rest else ("", [])
    if (not rest and not dashed) or (form == "releases" and _a_releases_file(tail)):
        pass                                                      # the repository itself, or a release's file: nothing more is named
    elif form == "archive" and tail:
        readings.append([_asked_as("/".join(tail[:-1]) if gitlab and len(tail) > 1 else _ARCHIVED.sub("", "/".join(tail)))])
    elif form in _NAMED_WHOLE and tail:
        readings.append([_asked_as("/".join(tail))])
    elif form in ("raw", "blob") and tail:
        readings.append(_in_a_path(tail, kind))
    else:
        return None
    names = [[reading for reading in of_one if reading] for of_one in readings]
    return names if all(names) else None


class _Spent(Exception):
    """The forge was asked `_ASKS` times about one build."""


class _Forge:
    """The app's own forge, asked what the names in one build's sources are (R16.1.4, R16.1.5):
    whether the project has a branch or a tag of a name, and whether one of its branches or tags
    holds a commit. Each question is one request to the forge's API, asked once. After `_ASKS`
    requests about one build nothing more is asked and nothing more counts (`_Spent`). An outage is
    the caller's (SourceError): the question stays open.

    The forge's type is the one the app's Source has, else the one found when the app was last
    fetched, else the host's own (`forges.KNOWN`). A forge of no known type can't be asked.

    What is asked is as little as the forge has already said (the owner's decision 12, its
    follow-up): the link check uses the same 60 requests an hour a sync has on GitHub without a
    token (R2.4.1), and it asked about every name again at each new build, which on Flathub is
    every rebuild of the same sources, and from the start after every outage.

    - A tag of a release the last fetch kept (`apps.releases`) is the project's, and nothing is
      asked: the forge gave it with the release.
    - An answer that can't become wrong is kept for good (`forge_answers`): that the project has
      a tag of a name, and that one of its branches or tags holds a commit. A later build that
      names the same tag or commit asks nothing.
    - Any other answer is kept for the build it was asked about, until that build is judged
      (:meth:`judged`): a sync after an outage asks only what wasn't answered yet, and the `_ASKS`
      requests are the build's across those syncs. It is the next build's to ask again: a tag can
      be made later, a commit merged, a branch removed."""

    def __init__(self, db: DB, http: Http, url: str, build: str = ""):
        from urllib.parse import quote
        from .forges import KNOWN
        self.db, self.http, self.url, self.build, self.app = db, http, url, build, urls.parse(url)
        host, path = self.app.host, self.app.path
        kept = {table: db.one(f"SELECT * FROM {table} WHERE url=?", (url,)) or {} for table in ("sources", "apps")}
        self.kind = kept["sources"].get("forge") or kept["apps"].get("forge") or KNOWN.get(host) or ""
        github = "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"
        self.api = {"github": f"{github}/repos/{path}", "ghe": f"{github}/repos/{path}",
                    "gitlab": f"https://{host}/api/v4/projects/{quote(path, safe='')}/repository",
                    "forgejo": f"https://{host}/api/v1/repos/{path}", "gitea": f"https://{host}/api/v1/repos/{path}"}.get(self.kind, "")
        # the tags of the project's releases, as the last fetch kept them, the newest first: each is
        # the project's own, and the newest are where a build pinned to a commit most often is
        try:
            releases = json.loads(kept["apps"].get("releases") or "[]")
        except ValueError:
            releases = []
        released = [r["tag"] for r in releases if isinstance(r, dict) and isinstance(r.get("tag"), str) and _a_refs_name(r["tag"])]
        self.released, self.tags = set(released), released[:3]
        # What the forge said before: for good, or about this build while it wasn't judged yet. An
        # answer about another build that was never judged goes, unless it is one for good.
        db.x("DELETE FROM forge_answers WHERE url=? AND kept=0 AND build IS NOT ?", (url, build))
        db.x("UPDATE forge_answers SET build=NULL WHERE url=? AND build IS NOT ?", (url, build))
        rows = db.all("SELECT asked, answer, build FROM forge_answers WHERE url=?", (url,))
        self.said = {r["asked"]: json.loads(r["answer"]) for r in rows}
        self.left = _ASKS - sum(r["build"] is not None for r in rows)       # each answer still kept for this build was a request about it

    def _keep(self, asked: str, answer, for_good: bool, requested: bool = True) -> None:
        self.said[asked] = answer
        self.db.x("INSERT OR REPLACE INTO forge_answers(url, asked, answer, build, kept, asked_at) VALUES(?,?,?,?,?,?)",
                  (self.url, asked, json.dumps(answer), self.build if requested else None, int(for_good), now()))

    def judged(self) -> None:
        """The build is judged: the answers kept for it alone go, and those for good stay."""
        self.db.x("DELETE FROM forge_answers WHERE url=? AND kept=0", (self.url,))
        self.db.x("UPDATE forge_answers SET build=NULL WHERE url=?", (self.url,))

    def _ask(self, asked: str, path: str, read, for_good=lambda answer: False):
        """The answer to one question, `asked`, as `read` gives it from what the forge's API
        answers at `path`: from what is kept, else by a request, and then kept. `read` is given
        None where the forge says there is no such thing (404, or that it can't read what it was
        asked: 400, 422)."""
        if asked not in self.said:
            if self.left <= 0:
                raise _Spent()
            self.left -= 1
            accept = {"accept": "application/vnd.github+json"} if self.kind in ("github", "ghe") else {}
            try:
                d = self.http.json(self.api + path, token_host=self.app.host, forge=self.kind, **accept)
            except NotFound:
                d = None
            except SourceError as e:
                if e.extra.get("status") not in (400, 422):
                    raise
                d = None
            answer = read(d)
            self._keep(asked, answer, bool(for_good(answer)))
        return self.said[asked]

    def known(self, kind: str, name: str) -> bool:
        """Whether the project is known to have this tag with nothing asked now: a release the
        last fetch kept has it, or the forge said so before."""
        return kind == "tags" and (name in self.released or self.said.get(f"tags {name}") is True)

    def has(self, kind: str, name: str) -> bool:
        """Whether the forge says the project has a branch (`heads`) or a tag (`tags`) of exactly this name."""
        from urllib.parse import quote
        if self.known(kind, name):
            return True
        tag = lambda answer: kind == "tags" and answer is True          # noqa: E731 — that the project has a tag is kept for good
        if self.kind in ("github", "ghe"):
            return self._ask(f"{kind} {name}", f"/git/ref/{kind}/{quote(name, safe='/')}",
                             lambda d: isinstance(d, dict) and d.get("ref") == f"refs/{kind}/{name}", tag)
        return self._ask(f"{kind} {name}", f"/{'branches' if kind == 'heads' else 'tags'}/{quote(name, safe='' if self.kind == 'gitlab' else '/')}",
                         lambda d: isinstance(d, dict) and d.get("name") == name, tag)

    def _holds(self, base: str, commit: str) -> bool | None:
        """Whether `base`, a branch or a tag of the project (or `HEAD`, its default branch), holds
        `commit`, by the forge's comparison of the two; None where it knows no such two. GitHub
        says `behind` or `identical` of a commit the base holds; Forgejo and Gitea list the
        commits the base lacks, which are none."""
        from urllib.parse import quote
        github = self.kind in ("github", "ghe")

        def read(d) -> bool | None:
            if not isinstance(d, dict):
                return None
            if github:
                return d.get("status") in ("behind", "identical")
            return type(d.get("total_commits")) is int and d["total_commits"] == 0 and d.get("commits") == []
        # GitHub: a page after the first, so no list of files comes with the answer
        return self._ask(f"holds {base} {commit}", f"/compare/{quote(base, safe='/')}...{commit}" + ("?per_page=1&page=2" if github else ""), read)

    def holds(self, commit: str) -> bool:
        """Whether the forge says one of the project's own branches or tags holds `commit`, which
        is given whole (R16.1.4). GitLab is asked for the branches and tags that hold it. GitHub,
        Forgejo and Gitea have no such question, so they are asked to compare: with the default
        branch, then with the tags of the project's newest releases, then with each of its
        branches, as far as `_ASKS` goes. That a commit is held is kept for good: it is asked
        about once, whatever build names it later."""
        if self.said.get(f"commit {commit}") is True:
            return True
        held = self._held(commit)
        if held:
            self._keep(f"commit {commit}", True, True, requested=False)
        return held

    def _held(self, commit: str) -> bool:
        if self.kind == "gitlab":
            return self._ask(f"refs {commit}", f"/commits/{commit}/refs?type=all&per_page=1", lambda d: isinstance(d, list) and bool(d))
        github = self.kind in ("github", "ghe")
        # A comparison the forge has no answer for (None) says nothing of the next one, so each is
        # asked: GitHub answers 404 for a commit it doesn't have and for one that has no history
        # in common with the base, as a commit on a branch the project keeps apart from its
        # default branch has, and nothing but the answer's words tells the two apart (#815's P1-2).
        if self._holds("HEAD", commit) or any(self._holds(tag, commit) for tag in self.tags):
            return True

        def tips(d) -> dict:
            return {b["name"]: b["commit"].get("sha" if github else "id") if isinstance(b.get("commit"), dict) else None
                    for b in (d if isinstance(d, list) else []) if isinstance(b, dict) and isinstance(b.get("name"), str) and b["name"]}
        branches = self._ask("branches", "/branches?per_page=100" if github else "/branches?limit=50", tips)
        return commit in branches.values() or any(self._holds(branch, commit) for branch in branches)

    def made(self, src: dict, rest: list[str]) -> bool:
        """Whether a source of the app's own project, `rest` its path after the project's, builds
        what the project made: every name it gives is one of the project's own."""
        names = _names(src, rest, self.kind)
        if not names:
            return names is not None                # nothing named counts, and nothing is asked
        if not self.api:
            return False                            # a forge this can't ask

        def is_the_projects(name: str, kinds: tuple[str, ...]) -> bool:
            if not kinds:
                return self.holds(name)
            # what is known with nothing asked comes first, whichever kind the name is asked as first
            return any(self.known(kind, name) for kind in kinds) or any(self.has(kind, name) for kind in kinds)

        try:
            return all(any(is_the_projects(*reading) for reading in of_one) for of_one in names)
        except _Spent:
            return False


def _yaml_scan(line: str) -> tuple[str | None, str]:
    """One line of YAML without its comment, or None when it is more than this reader reads: a
    quoted scalar or a flow collection still open at the line's end, a tag, an anchor, a `? ` key.
    With it, the quote of a quoted scalar that is still open at the line's end, or "".
    A quote or a bracket opens one only where a scalar starts, as YAML has it: after a list item's
    dash, after a key's colon, and anywhere after `[ { , :` inside a flow collection. A `#` starts
    a comment only after a space."""
    quote, depth, start, lead, i = "", 0, True, True, 0
    while i < len(line):
        ch, after = line[i], line[i + 1:i + 2]
        if quote:
            if quote == '"' and ch == "\\":
                i += 1
            elif ch == quote and quote == "'" and after == "'":
                i += 1
            elif ch == quote:
                quote, start = "", False
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            line = line[:i]
            break
        elif ch in " \t":
            pass
        elif ch == "-" and lead and after in ("", " ", "\t"):
            pass                                              # a list item's dash: its scalar starts after it
        elif start and (ch in "!&" or (ch == "?" and after in ("", " ", "\t"))):
            return None, ""
        elif ch in "'\"" and start:
            quote, lead = ch, False
        elif ch in "[{" and (start or depth):
            depth, lead, start = depth + 1, False, True
        elif ch in "]}" and depth:
            depth, start = depth - 1, False
        else:
            start = (ch == ":" and (depth > 0 or after in ("", " ", "\t"))) or (ch == "," and depth > 0)
            lead = False
        i += 1
    return (None if quote or depth else line.rstrip()), quote


def _yaml_line(line: str) -> str | None:
    return _yaml_scan(line)[0]


def _yaml_folded(raws: list[str], k: int) -> tuple[str | None, int]:
    """The line `raws[k]`, in which a quoted scalar opens and doesn't close, with the lines the
    scalar runs over folded into it as YAML folds them: a line break is one space, with the white
    space around it gone, and in a double-quoted scalar a `\\` before the break takes the break
    away. Returns that one line, without its comment, and the index of the line after the scalar;
    (None, k) when this reader doesn't read it.

    It reads only a scalar whose further lines are all indented deeper than the line it opens on,
    and none of them empty. A line that only looks like the start of a quoted scalar is the second
    line of a plain one (`key: it` and, under it and deeper, `'is`): YAML reads on as text until a
    line that isn't deeper than the key, and a reader that took the quote at its word would read
    on to the next quote, wherever that is, and lose the modules between. Lines deeper than the
    one with the quote are text either way, so folding them hides nothing YAML reads. KeePassXC's
    own manifest on Flathub has such a scalar, a build command of a dependency, and was refused
    whole for it (CR1.6-14's follow-up)."""
    line = raws[k]
    indent = len(line) - len(line.lstrip(" "))
    quote = _yaml_scan(line)[1]
    while quote:
        k += 1
        if k >= len(raws) or not raws[k].strip() or len(raws[k]) - len(raws[k].lstrip(" ")) <= indent:
            return None, k
        escaped = quote == '"' and (len(line) - len(line.rstrip("\\"))) % 2 == 1
        line = (line[:-1] if escaped else line.rstrip(" \t") + " ") + raws[k].lstrip(" \t")
        done, quote = _yaml_scan(line)
        if done is not None:
            return done, k + 1
    return None, k


def _yaml_lines(text: str) -> list[str] | None:
    """A YAML document's lines as `appstream._yaml_block` reads them: the first document alone,
    without comments and without the text of a block scalar (`|`, `>`). None when the document
    holds what that reader would take line by line and YAML doesn't (`_yaml_scan`): this is no
    YAML parser, and what it can't read it doesn't judge. A manifest is its packager's own, and a
    line that only looks like a source, inside a quoted scalar that runs over lines, would have
    been read as one (CR1.6-14)."""
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]", text):
        return None                                           # line ends that are YAML's and not ours, or ours and not YAML's
    out: list[str] = []
    block = None
    raws = re.split(r"\r\n|\r|\n", text)
    k = 0
    while k < len(raws):
        raw, k = raws[k], k + 1
        if block is not None:
            if not raw.strip() or len(raw) - len(raw.lstrip(" ")) > block:
                continue                                      # the block scalar's own text
            block = None
        if raw.rstrip() in ("---", "...") or raw.startswith("--- "):
            if out:
                break                                         # the next document
            continue
        if raw.startswith("%") and not out:
            continue                                          # a directive before the document
        line, quote = _yaml_scan(raw)
        if line is None and quote:
            line, k = _yaml_folded(raws, k - 1)                # a quoted scalar that runs over lines
        if line is None:
            return None
        if not line.strip():
            continue
        # a block scalar: `key: |`, `- |`, with its chomping and indentation marks. Its text is every
        # line after it that is indented deeper than the key, or than the dash of a bare item. One
        # with neither on its line is the value of a key above it, which this doesn't look for.
        m = re.match(r"^((?:\s*-(?=\s))*)(\s*)(?:(\S.*?):\s+)?([|>][0-9+-]{0,2})$", line)
        if m:
            if not m.group(1) and not m.group(3):
                return None
            block = len(m.group(1)) + len(m.group(2)) if m.group(3) else len(m.group(1)) - 1
            line = line[:m.start(4)] + '""'
        # A plain `url` that goes on in lines indented deeper than its key is one scalar to YAML,
        # the lines joined by a space, and what is fetched is the whole of it. Its first line
        # alone was read: the project's address, with the way out of it (`/../../someone/fork`)
        # on the next line, was the project's.
        m = re.match(r"^(\s*(?:-\s+)*)url\s*:\s+[^\s'\"\[{|>*]", out[-1]) if out else None
        if m and len(line) - len(line.lstrip(" ")) > len(m.group(1)):
            out[-1] += " " + line.strip()
            continue
        out.append(re.sub(r"""^(\s*(?:-\s+)*)(["'])([\w.-]+)\2(?=\s*:(?:\s|$))""", r"\1\3", line))        # "url": is url:
    return out


def _json(text: str):
    """A manifest in JSON, with the comments json-glib lets flatpak-builder's have."""
    bare = re.sub(r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*', lambda m: m.group(0) if m.group(0).startswith('"') else " ", text, flags=re.S)
    return json.loads(bare)


def _read_manifest(text: str):
    """A flatpak-builder manifest, YAML or JSON, as the build reads it; None when it can't be read."""
    from . import appstream
    try:
        if text.lstrip().startswith(("{", "/*", "//")):
            return _json(text)
        lines = _yaml_lines(text)
        if not lines:
            return None
        return appstream._yaml_block(lines, 0, len(lines[0]) - len(lines[0].lstrip(" ")))[0]
    except (ValueError, RecursionError):
        return None


def parse_manifest(text: str) -> list[dict]:
    """The sources of the app's own module in a flatpak-builder manifest (YAML or JSON), as
    [{"type", "url", "tag", "commit", "branch"}]: the app's own module is the last one, which flatpak-builder
    builds last, on top of the others. Nothing else in the file is a source of the app: not a
    module before it or inside it (a dependency), not `x-checker-data` (where an update checker
    looks), not a comment (R16.1.4; CR1.6-14, as the owner decided it). The file was read with
    one pattern over its whole text, and any `url:` anywhere was a source: a Flatpak built from a
    fork matched the project by a comment that named it, and the fork went unnamed. The manifest
    is its packager's own, the party the check is about. One that can't be read has no sources."""
    data = _read_manifest(text)
    modules = data.get("modules") if isinstance(data, dict) else None
    own = modules[-1] if isinstance(modules, list) and modules else None
    sources = own.get("sources") if isinstance(own, dict) else None
    out = []
    for src in sources if isinstance(sources, list) else []:
        if isinstance(src, dict) and isinstance(src.get("url"), str) and src["url"].strip():
            out.append({"type": str(src.get("type") or ""), "url": src["url"].strip(),
                        **{key: str(src.get(key) or "").strip() for key in ("tag", "commit", "branch")}})
    return out


def _verified_flag(http: Http, app_id: str, etag: str) -> tuple[bool | None, str]:
    """Flathub's verified flag as a conditional request: (flag, etag); flag None when unchanged or
    unreachable (R16.1.5). An app Flathub doesn't have (it left, or its ID changed) is not verified:
    its 404 was taken for an outage, and the flag it had was kept for good (CR1.6-13)."""
    try:
        data, hdr, _ = http.request(f"{FLATHUB_API}/verification/{app_id}/status",
                                    headers={"If-None-Match": etag} if etag else None)
    except NotFound:
        return False, ""
    except SourceError:            # unreachable, or 304 Not Modified: keep what we knew
        return None, etag
    try:
        d = json.loads(data.decode("utf-8"))
    except ValueError:
        return None, etag
    return bool(d.get("verified")), hdr.get("etag", "")


def _manifest(http: Http, app_id: str) -> str:
    for ext in ("yml", "yaml", "json"):
        try:
            return http.text(f"{RAW}/flathub/{app_id}/HEAD/{app_id}.{ext}")
        except NotFound:
            continue
    raise NotFound(f"no manifest for {app_id}")


def check_flatpak(db: DB, http: Http, url: str, app_id: str, remote_commit: str = "", metainfo_id: str = "",
                  remote: str = FLATHUB) -> dict:
    """R16.1.4: the metainfo ID, Flathub's verified flag (every sync), and the build
    manifest's sources (only when the remote's commit changed). For a link on Flathub alone: one
    on another `remote` stays Unchecked, and nothing is asked of Flathub or kept for it.

    The ID and the verified flag come first (CR1.6-7, as the owner decided it): a Flatpak whose ID
    the project's own metainfo names, and which Flathub says is verified, matches whatever the
    manifest's sources name. Otherwise the manifest decides, and only another project on a forge
    is a warning (`_judge`); the ID alone makes an Unchecked link match, and takes no warning away.
    The manifest was judged first and the ID only for a link still Unchecked, and every address
    counted as a project: gedit's verified Flatpak, built from its own tarball on
    download.gnome.org, was shown as built elsewhere and came last.

    The ID alone speaks for no build with a source under the project's address that doesn't count
    (`NOT_MADE`), as the owner decided it (pr-review of #779, P2-2): a fork's commit the forge says
    isn't the project's, a pull request's ref, a commit given by its first digits. Such a source
    counted for nothing, as a download host's does, so an unverified Flatpak that kept the
    project's ID and built from a fork's commit served under the project's own address read
    "Matches the project". Where the forge couldn't be asked, nothing is kept of the build, and
    what the ID said before stays until it can be."""
    c = get_check(db, url, "flatpak", app_id, remote)
    if not checkable("flatpak", remote):
        return c
    was_verified = c.get("verified")
    flag, c["etag"] = _verified_flag(http, app_id, c.get("etag") or "")
    if flag is not None:
        c["verified"] = int(flag)
    own_id = bool(metainfo_id) and metainfo_id.removesuffix(".desktop").lower() == app_id.lower()
    first = own_id and bool(c["verified"])
    # An answer that was the ID's is kept in the manifest's place, so what the manifest said isn't
    # known any more. When the ID no longer gives that answer (the Flatpak lost its verified flag,
    # R16.1.5, or the project's metainfo names another ID), the manifest is read again.
    again = c["state"] == MATCHES and c["detail"] == SAME_ID and not first and (bool(was_verified) or not own_id)
    if again:
        c["state"], c["detail"], c["commit_seen"] = UNCHECKED, "", ""
    # The manifest is read once for each build: when the remote's commit isn't the one seen, and,
    # where no commit is known (no flatpak here, or no such remote), once. What is seen is kept
    # only when the question was answered, and "there is no manifest" is an answer (CR1.6-12): a
    # 404 was an error like an outage, so the three names were asked for again at every sync for
    # good. Only an outage or a rate limit leaves the question for the next sync. Where no commit
    # is known that wasn't so: the one try was counted whatever became of it.
    seen = c.get("commit_seen") or ""
    if again or (remote_commit != seen if remote_commit else not seen):
        try:
            try:
                text = _manifest(http, app_id)
            except NotFound:
                text = ""                                     # no manifest: nothing to judge
            srcs = parse_manifest(text)
            # A source of the app's own project counts by what it names to build: a release's
            # file, a branch or a tag the forge says the project has, or a commit the forge says
            # one of those holds. It counted by its address alone, and a forge serves under a
            # project's address what was never the project's: a pull request's commit to a git
            # source pinned to it, or to its ref, and a fork's commit as an archive (pr-review of
            # #779, P1-6 and C1-2). The forge is asked here, once for each build, as the manifest is.
            not_made: list[int] = []         # the sources under the project's address that don't count
            forge: list[_Forge] = []         # the app's own, once a source of the project is there to ask about

            def counts(i: int, rest: list[str]) -> bool:
                forge[:] = forge or [_Forge(db, http, url, remote_commit)]
                made = forge[0].made(srcs[i], rest)
                if not made:
                    not_made.append(i)
                return made

            hit, others, doubt = _judge(url, [s["url"] for s in srcs], counts)
            for asked in forge:
                asked.judged()             # every question was answered: what the forge said of this build alone has served
            others = [p for p in others if not p.startswith("https://github.com/flathub/")]
            # A newly read manifest is judged from nothing. What the build before it gave was kept
            # wherever this one didn't say otherwise: a manifest with no source to judge left
            # "Matches the project · Built by Flathub from v1" standing for a build that no longer
            # says so, and a mismatch kept the tag of the build before it (CR1.6-13).
            c["state"], c["detail"], c["tag"], c["built_from"] = UNCHECKED, "", "", ""
            if hit is not None:
                c["state"] = MATCHES
                c["tag"] = "" if srcs[hit].get("branch") else srcs[hit].get("tag") or ""        # a branch is built before a tag
                c["built_from"] = c["tag"] or (srcs[hit].get("commit") or "")[:10]
            elif others:
                c["state"], c["detail"] = MISMATCH, f"its build comes from {others[-1].split('://', 1)[1]}"
            elif not_made:
                c["detail"] = NOT_MADE
            elif doubt:
                c["detail"] = NOT_PLACED
            c["commit_seen"] = remote_commit or seen or NO_COMMIT
        except SourceError:
            pass                   # GitHub unreachable: keep what we knew (UNCHECKED at first), and ask at the next sync
    # The ID alone speaks for a build whose sources name no project anywhere. Not for one with a
    # source that can't be placed: its address counted for nothing, so a fork's Flatpak that kept
    # the project's ID matched by spelling its host `github.com:443` (pr-review of #779, P1-1). Nor
    # for one with a source under the project's address that the project didn't make (P2-2).
    if own_id and c["state"] != MATCHES and (first or (c["state"] == UNCHECKED and c["detail"] not in (NOT_PLACED, NOT_MADE))):
        c["state"], c["detail"] = MATCHES, SAME_ID
    return _save_check(db, c)


def _deb_source(pkg: str) -> str:
    from .pkgbackend import _text
    m = re.search(r"^Source:\s*(\S+)", _text(["apt-cache", "show", "--no-all-versions", pkg]), re.M)
    return m.group(1) if m else pkg


def _debian_metadata(http: Http, src: str) -> str:
    d = http.json(f"https://sources.debian.org/api/src/{src}/")
    vers = [v.get("version") for v in d.get("versions", []) if v.get("version")]
    if not vers:
        raise NotFound(src)
    prefix = src[:4] if src.startswith("lib") else src[:1]
    return http.text(f"https://sources.debian.org/data/main/{prefix}/{src}/{vers[0]}/debian/upstream/metadata")


def _fedora_spec(http: Http, src: str) -> str:
    return http.text(f"https://src.fedoraproject.org/rpms/{src}/raw/rawhide/f/{src}.spec")


def spec_urls(spec: str) -> list[str]:
    """URL and Source0 from an rpm spec, with %{name}, %{url} and simple %global macros expanded."""
    macros = {}
    for m in re.finditer(r"^%(?:global|define)\s+(\w+)\s+(.+)$", spec, re.M):
        macros[m.group(1)] = m.group(2).strip()
    nm = re.search(r"^Name:\s*(\S+)", spec, re.M)
    if nm:
        macros["name"] = nm.group(1)
    um = re.search(r"^URL:\s*(\S+)", spec, re.M | re.I)
    if um:
        macros["url"] = um.group(1)

    def expand(s: str) -> str:
        for _ in range(4):
            s = re.sub(r"%\{\??(\w+)\}", lambda m: macros.get(m.group(1), m.group(0)), s)
        return s
    out = [expand(macros["url"])] if "url" in macros else []
    sm = re.search(r"^Source0?:\s*(\S+)", spec, re.M | re.I)
    if sm:
        out.append(expand(sm.group(1)))
    return out


def check_package(db: DB, http: Http, url: str, name: str, version: str, catalog=None, mgr: str | None = None) -> dict:
    """R16.1.4 for a package: the AppStream URLs, then the packaging's own metadata
    (Debian's debian/upstream/metadata, Fedora's spec), read again only when the version changes.

    The AppStream URLs are this computer's own data, asked at every sync (R16.1.5), and a match
    they gave lasts only while they give it. It was kept with the version it was seen at, like the
    metadata's answer, so after the distribution's AppStream data stopped naming the project the
    package still read "Matches the project" until its next version (CR1.6-40). When they no
    longer give it the metadata is judged, as for a package AppStream never named. AppStream data
    that isn't there to ask (none loaded, or none of the distribution's in it) takes nothing away."""
    mgr = manager() if mgr is None else mgr
    c = get_check(db, url, "package", name)
    if catalog is not None:
        for comp in catalog.by_package(name):
            if url in comp.project_urls():
                c["state"], c["detail"] = MATCHES, BY_APPSTREAM
                c["version_seen"] = version
                return _save_check(db, c)
        if c["state"] == MATCHES and c["detail"] == BY_APPSTREAM and catalog.available:
            c["state"], c["detail"], c["version_seen"] = UNCHECKED, "", ""
    if c.get("version_seen") == version and c.get("checked_at"):
        return c
    try:
        try:
            if mgr == "apt":
                text = _debian_metadata(http, _deb_source(name))
                found = [m.group(1) for m in re.finditer(r"^Repository(?:-Browse)?:\s*(\S+)", text, re.M)]
            else:
                found = spec_urls(_fedora_spec(http, name))
        except NotFound:
            # no such file, as for most Debian packages: nothing to judge, and nothing to ask for
            # again until the next version. It was asked for at every sync for good (CR1.6-12).
            found = []
        # as for a Flatpak's sources (CR1.6-7): a home page or a download host names no project,
        # and was a warning, "its packaging points to wiki.gnome.org/Apps/Gedit"
        hit, others, _ = _judge(url, found)
        c["state"], c["detail"] = UNCHECKED, ""       # a new version's packaging is judged from nothing, as a new build's manifest is (CR1.6-13)
        if hit is not None:
            c["state"] = MATCHES
        elif others:
            c["state"], c["detail"] = MISMATCH, f"its packaging points to {others[0].split('://', 1)[1]}"
        c["version_seen"] = version
    except SourceError:
        pass
    return _save_check(db, c)


# ---------------------------------------------------------------- versions (R16.7)
def project_version(kind: str, version: str) -> str:
    """A channel's version as the project's (R16.7.1)."""
    v = (version or "").strip()
    if kind in ("apt", "deb", "debian"):
        v = v.split(":", 1)[1] if re.match(r"^\d+:", v) else v
        if "-" in v:
            v = v.rsplit("-", 1)[0]
        v = re.split(r"[+~](?:dfsg|ds|repack|really|git|nmu|deb|ubuntu)", v, maxsplit=1)[0]
        v = re.sub(r"[+~]$", "", v)
    elif kind in ("dnf", "rpm", "fedora"):
        v = v.split(":", 1)[1] if re.match(r"^\d+:", v) else v
        if "-" in v and re.search(r"-[^-]*\.(?:fc|el|mga|suse)\d*", v + "."):
            v = v.rsplit("-", 1)[0]
        elif re.match(r"^[\d.]+-\d+(\.\w+)*$", v):
            v = v.rsplit("-", 1)[0]
    return versions.clean(v)


def releases_behind(releases: list[dict], version: str) -> int:
    """How many of the project's stable releases are newer than `version` (R16.7.2)."""
    if not version:
        return 0
    return sum(1 for r in releases if not r.get("prerelease") and r.get("version")
               and versions.compare(r["version"], version) == 1)


# ---------------------------------------------------------------- the install dialog's cards (R16.3.1, R16.3.2)
def channel_card(link: Link, chk: dict, facts: dict | None = None) -> dict:
    """A channel's card for the install dialog (R16.3.1): the link, its check (R16.1.4) and what is known of the
    channel now (`facts`: version, size…)."""
    return {"channel": link.kind, "value": link.value, "remote": link.remote, "manager": link.manager,
            "source": link.source, "via": link.via, "state": chk.get("state", UNCHECKED),
            "detail": chk.get("detail", ""), "verified": chk.get("verified"), "builtFrom": chk.get("built_from", ""),
            **(facts or {})}


def options(db: DB, url: str, release_files: list[dict], found: dict[str, Link], checks: dict[str, dict] | None = None,
            facts: dict[str, dict] | None = None) -> list[dict]:
    """Every way to install the app here, Recommended first. `release_files` are the release's cards
    in the order of R4.2; `checks` the link checks by kind; `facts` what's known about each channel
    (version, size…), passed through."""
    checks = checks or {}
    facts = facts or {}
    cards: list[dict] = []
    fl = found.get("flatpak")
    pk = found.get("package")
    # a Flatpak on a remote other than Flathub has no check, whatever the caller found for its app
    # ID: no chip, no "Built by Flathub", and a community Flatpak's place in the order (CR1.6-8)
    flc = checks.get("flatpak", {}) if fl and checkable("flatpak", fl.remote) else {}
    pkc = checks.get("package", {})

    def chan(kind: str, link: Link, chk: dict) -> dict:
        return channel_card(link, chk, facts.get(kind))

    verified_fp = fl and flc.get("verified") and flc.get("state") != MISMATCH
    if verified_fp:
        cards.append(chan("flatpak", fl, flc))
    cards += [{"channel": "release", **f} for f in release_files]
    if fl and not verified_fp:
        cards.append(chan("flatpak", fl, flc))
    if pk:
        cards.append(chan("package", pk, pkc))
    cards.sort(key=lambda c: c.get("state") == MISMATCH)          # a failed check comes last
    rec, by = recommended_channel(db, url)
    if rec:
        i = next((i for i, c in enumerate(cards) if c["channel"] == rec and c.get("state") != MISMATCH), None)
        if i is not None:
            cards.insert(0, cards.pop(i))
            cards[0]["recommendedBy"] = by
    for i, c in enumerate(cards):
        c["recommended"] = i == 0 and c.get("state") != MISMATCH
    return cards


# ---------------------------------------------------------------- who updates it (R16.5.1)
def update_state(rec: dict, det, releases: list[dict] | None = None) -> tuple[str, str]:
    """("system", who) | ("not-updated", "") | ("appkata", "") | ("held", "") for a channel install."""
    from . import autoupdate
    if rec.get("held"):
        return "held", ""
    if rec.get("updates") == "appkata":
        return "appkata", ""
    if rec.get("channel") == "flatpak":
        who = autoupdate.flatpak_owner(det)
    elif rec.get("channel") == "package":
        who = autoupdate.package_owner(det, rec.get("manager", ""), releases)
    else:
        return "appkata", ""
    if rec.get("updates") == "system":
        return "system", who or "the system"
    return ("system", who) if who else ("not-updated", "")
