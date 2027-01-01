"""Forge APIs: from a project to its releases, README and files (R2.4)."""

from __future__ import annotations

import html as _html
import re as _re
import subprocess as _sp
from dataclasses import dataclass, field
from urllib.parse import quote

from .http import Http, NotFound, RateLimited, Renamed, Unreachable, Unsupported
from .platform import git_env, git_session, remove_tree
from .urls import Repo
from . import versions


@dataclass
class Asset:
    name: str
    url: str
    size: int = 0
    digest: str = ""          # "sha256:<hex>" when the forge provides one
    content_type: str = ""


# The bytes a release file's name may have, as UTF-8 (R4.2): what a file's name may have on the
# file systems Linux uses (ext4, XFS, Btrfs), and as many characters as one has on Windows at most.
# A forge gives a file a name of any length. GitLab checks a link's name for nothing but that it
# is there, and names a file linked from a release's notes by the notes' own text, a million
# characters of it; Forgejo's and Gitea's limit is their database's, which SQLite doesn't keep;
# and a host of one's own answers what it likes. Everything that reads a name took the whole of
# it: a Download filter, whose search grows with the name by as much as the filter says, took 1 s
# on a name of 64,000 characters and 15 s on one of a million, for a valid filter 18 characters
# long, a Trust's too, in the thread that builds the catalog; on a name of 255 bytes it takes
# 4 ms, which is what R2.6.4 says of it (PR #815's review, B2-2). And each pattern AppKata reads a
# name with had to be kept linear on names no file can have (PR #781's review, P3-1).
#
# So a longer name is no file of the release, from where the forge's answer is read (_files):
# whatever reads a release reads it from here, the Add source preview too, which stores nothing.
# The whole name counts, as the filter and the patterns read it, though a download is saved under
# what follows its last `/`. What that refuses and could be saved: a name whose last part is
# short, and on Windows a name of 255 characters or less that are more bytes than that. Neither
# is a name a project is known to ship.
NAME_BYTES = 255


def _files(found) -> list[Asset]:
    """The files of a release, of those a forge's answer names: all but the ones whose name is
    longer than NAME_BYTES."""
    return [a for a in found if not isinstance(a.name, str)        # not text: not this rule's to judge
            or (len(a.name) <= NAME_BYTES and len(a.name.encode("utf-8", "replace")) <= NAME_BYTES)]


@dataclass
class Release:
    tag: str
    name: str
    version: str
    date: str                 # ISO 8601
    prerelease: bool = False
    notes: str = ""
    assets: list[Asset] = field(default_factory=list)
    html_url: str = ""


@dataclass
class RepoInfo:
    name: str
    description: str = ""
    default_branch: str = "main"
    avatar_url: str = ""
    html_url: str = ""
    archived: bool = False
    topics: list[str] = field(default_factory=list)


class Files(list):
    """A repository's files, by their paths from its root (`Forge.tree`). `cut` says the forge gave only part of
    the list: a very large repository's, which GitHub marks `truncated`, Gitea and Forgejo give a page at a time,
    and GitLab gives in pages that are read up to a limit. A path that isn't in a cut list isn't known to be
    gone: a reader that needs to know asks for the file by its name (sync.sync_app). The part was returned as
    the whole, so a manifest past the cut was "no longer listed", and dropped with its pattern, type, arguments
    and IDs (pass 2 of #1096's review, P2-13)."""
    cut = False


def _part(paths: list[str]) -> Files:
    out = Files(paths)
    out.cut = True
    return out


# git's name for a tree with no files, in a SHA-1 and in a SHA-256 repository
_EMPTY_TREES = frozenset({"4b825dc642cb6eb9a060e54bf8d69288fbee4904",
                          "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"})
# The README's usual names, which a list that was cut short is asked for, and which come first of a list's own; and
# what a root file is named to be one: `readme` in any case, alone or as Markdown, reStructuredText or text, as
# GitHub and GitLab show it. Only the seven names counted, so a `ReadMe.md`, a `README.MD` or a `readme.rst` was
# no README (pass 4 of #1096's review, question 9: B).
README_NAMES = ("README.md", "readme.md", "Readme.md", "README.markdown", "README.rst", "README.txt", "README")
_A_README = _re.compile(r"readme(\.(md|markdown|rst|txt))?", _re.I)
TREE_PAGES = 10         # of a list that comes in pages (GitLab's of 100 entries, Gitea's and Forgejo's of up to 1,000)


class Forge:
    kind = "?"
    label = "?"

    def __init__(self, http: Http, repo: Repo):
        self.http, self.repo = http, repo
        # the form this host's token is sent in is its forge type's, not its name's (CR1 #275)
        http.set_forge(repo.host, self.kind)

    # each forge implements these
    def info(self) -> RepoInfo: raise NotImplementedError
    def releases(self, limit: int = 30) -> list[Release]: raise NotImplementedError
    def tags(self, limit: int = 30) -> list[Release]: raise NotImplementedError
    def tree(self, ref: str) -> list[str]: raise NotImplementedError
    def raw_url(self, path: str, ref: str) -> str: raise NotImplementedError

    def raw(self, path: str, ref: str, max_bytes: int | None = None) -> bytes:
        """A file of the repository. `max_bytes` is the most its reader takes: a longer answer is
        read no further than that, and is http.TooLong (Http's own limit with none given)."""
        limit = {} if max_bytes is None else {"max_bytes": max_bytes}
        return self.http.bytes(self.raw_url(path, ref), token_host=self.repo.host, **limit)

    def readme(self, ref: str, paths: list[str]) -> tuple[str, str]:
        """(markdown, path) of the README at the repository root, or ("", ""): a root file named as one
        (`_A_README`), the usual names first. With a list that was cut short (`Files.cut`), each usual name is
        asked for too, whether or not the part lists it."""
        usual = {name: n for n, name in enumerate(README_NAMES)}
        names = sorted((p for p in paths if "/" not in p and _A_README.fullmatch(p)), key=lambda p: (usual.get(p, len(usual)), p))
        if getattr(paths, "cut", False):
            names += [name for name in README_NAMES if name not in names]
        for name in names:
            try:
                return self.raw(name, ref).decode("utf-8", "replace"), name
            except NotFound:
                continue
        return "", ""


def _git_out(args: list[str]) -> str:
    """What git prints, or "" when it fails: when it isn't installed or can't be started, and when
    it takes over two minutes, too (CR1 #269: those two raised, and ended the Sync).

    It is given what every git AppKata runs is (platform.git_env): the user's environment, with
    no name that tells git which repository it is in, and never a prompt or a sign-in window, nor
    a terminal for ssh to ask on (platform.git_session): it is a Sync's, which nobody waits for.
    It was given three names,
    `GIT_TERMINAL_PROMPT`, `PATH` and `HOME`: behind a proxy the environment names, AppKata's own
    requests went by it and these runs connected directly and came back with no branch, no tags
    and no files, and on Windows git had no `SystemRoot`, `USERPROFILE` or `APPDATA` (CR1 #1027;
    #1042's review, P1-203)."""
    try:
        p = _sp.run(["git", *args], capture_output=True, text=True, timeout=120,
                    env=git_env(), **git_session())
    except (OSError, _sp.TimeoutExpired):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _html_unescape(s: str) -> str:
    return _html.unescape(s)


def _html_to_text(h: str) -> str:
    """Release notes from the Atom feed's HTML, as simple Markdown."""
    t = _re.sub(r"<h[1-6][^>]*>", "\n### ", h)
    t = _re.sub(r"<li[^>]*>", "\n- ", t)
    t = _re.sub(r"<(br|/p|/h[1-6]|/ul|/ol)[^>]*>", "\n", t)
    t = _re.sub(r"<a [^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", r"[\2](\1)", t, flags=_re.S)
    t = _re.sub(r"<(strong|b)>(.*?)</\1>", r"**\2**", t, flags=_re.S)
    t = _re.sub(r"<code>(.*?)</code>", r"`\1`", t, flags=_re.S)
    t = _re.sub(r"<[^>]+>", "", t)
    t = _html.unescape(t)
    return _re.sub(r"\n{3,}", "\n\n", t).strip()


def _ver(tag: str, name: str) -> str:
    v = versions.clean(tag)
    return v if versions.is_semverish(v) or not name else (versions.clean(name) if versions.is_semverish(versions.clean(name)) else v)


class GitHub(Forge):
    """GitHub's REST API, falling back to github.com's own pages and git when the API's rate limit
    is used up (60 requests an hour without a token): the releases Atom feed, each release's assets
    page (names, sizes, SHA-256 digests) and a shallow, blob-less clone for the file list."""
    kind, label = "github", "GitHub"

    def __init__(self, http: Http, repo: Repo, api: str | None = None):
        super().__init__(http, repo)
        self.api = api or ("https://api.github.com" if repo.host == "github.com" else f"https://{repo.host}/api/v3")
        self.base = f"{self.api}/repos/{repo.path}"
        self.web = repo.host == "github.com" and self._api_limited()

    def _api_limited(self) -> bool:
        import time
        reset = self.http.limited.get("api.github.com")
        return bool(reset and reset > time.time())

    def _get(self, url: str):
        data, hdr, final = self.http.json_with_headers(url, token_host=self.repo.host,
                                                       accept="application/vnd.github+json")
        return data

    def _try(self, api_call, web_call):
        if not self.web:
            try:
                return api_call()
            except RateLimited:
                if self.repo.host != "github.com":
                    raise
                self.web = True
        return web_call()

    def info(self) -> RepoInfo:
        return self._try(self._info_api, self._info_web)

    def releases(self, limit: int = 30) -> list[Release]:
        return self._try(lambda: self._releases_api(limit), lambda: self._releases_web(limit))

    def tags(self, limit: int = 30) -> list[Release]:
        return self._try(lambda: self._tags_api(limit), lambda: self._tags_web(limit))

    def tree(self, ref: str) -> list[str]:
        return self._try(lambda: self._tree_api(ref), lambda: self._tree_web(ref))

    def release_assets(self, tag: str) -> list[Asset]:
        """One release's files, for a release that was stored without them (sync.ensure_assets). It
        goes the way every call here does (_try): the API's answer, and github.com's own page of
        the release only for github.com, when its API's limit is used up (R2.4.1). Any other failure
        of the API is the caller's error to show, whichever host it is (CR1 #265)."""
        return self._try(lambda: self._release_assets_api(tag), lambda: self._assets_web(tag)[0])

    # ---- web fallback
    def _page(self, rest: str = "") -> str:
        """An address of this project on github.com's own pages, the one place the pages' host is
        written. The pages stand in for github.com's API and for no other host's (R2.4.1): this
        class is a GitHub Enterprise's too, and any host's whose forge type is set to GitHub, and
        for those the same path on github.com is someone else's project, whose files and digests
        would be taken for the Source's (CR1 #265). So each way to the pages asks here first, and
        for another host is refused before anything is asked of github.com, or of git."""
        if self.repo.host != "github.com":
            raise Unsupported(f"github.com's pages stand in for github.com's API alone, and {self.repo.host} isn't github.com")
        return f"https://github.com/{self.repo.path}{rest}"

    def _info_web(self) -> RepoInfo:
        import re
        data, hdr, final = self.http.request(self._page(), accept="text/html")
        page = data.decode("utf-8", "replace")
        moved = final.rstrip("/").split("github.com/", 1)[-1]
        if moved and moved.lower() != self.repo.path.lower() and moved.count("/") == 1:
            raise Renamed(f"https://github.com/{moved}")
        m = re.search(r'<meta name="description" content="([^"]*)"', page)
        desc = _html_unescape(m.group(1)) if m else ""
        desc = re.sub(r"\s+-\s+" + re.escape(self.repo.path) + r"$", "", desc, flags=re.I)
        if desc.lower().startswith("contribute to " + self.repo.path.lower()):
            desc = ""
        # The default branch is git's to say. Where git gave no answer at all (it isn't installed, it timed out,
        # the network failed: `_git_out` gives "" for each), the branch isn't known, and "" says so: it was taken
        # for `main`, and a Sync then read another branch's files, or none, as the project's (pass 2 of #1096's
        # review, P2-9). An answer that names no branch is still taken for `main`.
        out = _git_out(["ls-remote", "--symref", self._page(), "HEAD"])
        m = re.search(r"ref: refs/heads/(\S+)\s+HEAD", out)
        branch = m.group(1) if m else "main" if out.strip() else ""
        return RepoInfo(name=self.repo.name, description=desc, default_branch=branch,
                        avatar_url=f"https://github.com/{self.repo.owner}.png?size=256", html_url=f"https://github.com/{self.repo.path}",
                        archived="This repository has been archived" in page)

    def _releases_web(self, limit: int) -> list[Release]:
        import re
        import xml.etree.ElementTree as ET
        feed = self._page("/releases.atom")
        try:
            atom = self.http.text(feed)
        except NotFound:
            return []
        ns = {"a": "http://www.w3.org/2005/Atom"}
        try:
            root = ET.fromstring(atom)
        except ET.ParseError:
            return []
        out, stable, pre, pages = [], 0, 0, 0
        released = self._release_tags_web()
        for i, e in enumerate(root.findall("a:entry", ns)[:limit]):
            link = e.find("a:link", ns)
            href = link.attrib.get("href", "") if link is not None else ""
            tag = href.rsplit("/releases/tag/", 1)[-1] if "/releases/tag/" in href else (e.findtext("a:title", "", ns))
            from urllib.parse import unquote
            tag = unquote(tag)
            # the feed lists bare tags too, which the API doesn't count as releases (review 3, R3-23:
            # Upscayl's tag v2.15.1 was its "latest", with no files): one not on the releases page
            # whose own page says "tagged this" is left out
            if released is not None and tag not in released and self._bare_tag_web(tag):
                continue
            title = e.findtext("a:title", "", ns) or tag
            notes = _html_to_text(e.findtext("a:content", "", ns) or "")
            # a prerelease as GitHub marks it on the releases page, else as its tag reads (Upscayl marks
            # v2.10.9 a prerelease, which the API said and the tag didn't)
            pre = released[tag] if released and tag in released else versions.is_prerelease(versions.clean(tag))
            rel = Release(tag=tag, name=title, version=_ver(tag, title), date=e.findtext("a:updated", "", ns),
                          prerelease=pre, notes=notes, html_url=href)
            # files for the newest three stable releases and the newest prerelease, one page request each;
            # an entry with no files (a release with only source, or a bare tag the check above couldn't
            # rule out) doesn't count, up to 8 pages
            if pages < 8 and ((stable < 3 and not rel.prerelease) or (pre < 1 and rel.prerelease)):
                rel.assets, published = self._assets_web(tag)
                pages += 1
                rel.date = published or rel.date
                if rel.assets:
                    stable += not rel.prerelease
                    pre += rel.prerelease
            out.append(rel)
        return out

    def _release_tags_web(self) -> dict[str, bool] | None:
        """The releases on the releases page's first page, each tag with whether it is marked a
        prerelease (the label after its heading), or None if the page can't be read."""
        import re
        from urllib.parse import unquote
        listing = self._page("/releases")          # outside the try: a refusal for another host isn't "no page"
        try:
            page = self.http.text(listing)
        except Exception:      # noqa: BLE001 — without the page, every feed entry is kept, as before
            return None
        prefix = f"/{self.repo.path}/releases/tag/"
        out: dict[str, bool] = {}
        last = None
        for m in re.finditer(re.escape(prefix) + r'([^"?#]+)"|Label--warning[^"]*">\s*Pre-release\s*<', page, re.I):
            if m.group(1):
                last = unquote(_html_unescape(m.group(1)))
                out.setdefault(last, False)
            elif last is not None:
                out[last] = True
        return out

    def _bare_tag_web(self, tag: str) -> bool:
        """Whether the tag has no release: its page says who tagged it, not who released it."""
        its_page = self._page(f"/releases/tag/{quote(tag, safe='')}")
        try:
            page = self.http.text(its_page)
        except Exception:      # noqa: BLE001 — unknown: keep it
            return False
        return "tagged this" in page and "released this" not in page

    def _assets_web(self, tag: str) -> tuple[list[Asset], str]:
        import re
        files = self._page(f"/releases/expanded_assets/{quote(tag, safe='')}")
        try:
            page = self.http.text(files)
        except Exception:      # noqa: BLE001 — a missing assets page just means no assets
            return [], ""
        prefix = f"/{self.repo.path}/releases/download/"
        links = [m for m in re.finditer(r'href="(' + re.escape(prefix) + r'[^"]+)"', page, re.I)]
        assets = []
        for k, m in enumerate(links):
            block = page[m.end(): links[k + 1].start() if k + 1 < len(links) else len(page)]
            path = _html_unescape(m.group(1))
            name = path.rsplit("/", 1)[-1]
            from urllib.parse import unquote
            name = unquote(name)
            dg = re.search(r"sha256:([0-9a-f]{64})", block)
            sz = re.search(r">\s*([\d.]+)\s*(KB|MB|GB|Bytes)\s*<", block)
            size = 0
            if sz:
                size = int(float(sz.group(1)) * {"Bytes": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9}[sz.group(2)])
            assets.append(Asset(name, "https://github.com" + path, size, f"sha256:{dg.group(1)}" if dg else ""))
        dates = re.findall(r'datetime="([^"]+)"', page)
        return _files(assets), min(dates) if dates else ""

    def _tags_web(self, limit: int) -> list[Release]:
        out = _git_out(["ls-remote", "--tags", "--refs", self._page()])
        tags = [line.split("refs/tags/", 1)[1] for line in out.splitlines() if "refs/tags/" in line]
        rels = [Release(tag=t, name=t, version=versions.clean(t), date="") for t in tags]
        rels.sort(key=lambda r: versions.key(r.version) or (), reverse=True)
        return rels[:limit]

    def _tree_web(self, ref: str) -> list[str]:
        """The repository's files, from a clone of it without its files' contents. Unreachable where git couldn't
        give the list: `_git_out` gives "" for every failure (git isn't installed, the clone timed out, the
        network failed), and a clone prints nothing when it goes well either, so the clone is asked what its
        HEAD is, which only a clone that was made can say. The "" was taken for a repository with no files: a
        Sync by this road, the usual one for a user with no token and a few GitHub Sources, then dropped the
        manifest, the AppStream ID, the name, the README and the hero an earlier Sync had read, with no error
        on the row (pass 2 of #1096's review, P2-9; P1-3's part that still held).

        The clone is asked by its own folder (`--git-dir`), never by a search from it: where the temporary folder
        is inside a git work tree (a home kept as a dotfiles repository, with its temporary files under it), a
        clone that failed left an empty folder, git answered for the repository around it, and the list was again
        one of no files (pass 3: what still held of P2-9).

        And a list that comes back empty is one of no files only where the clone's commit has none: its tree is
        git's empty tree, which the clone is asked. `ls-tree`'s own failure after a good clone (its time limit on
        a very large tree, a pack file another program holds, a full disk) is "" too, and was a whole list of no
        files, with the same loss (pass 4, P4-19)."""
        import os
        import tempfile
        project = self._page()
        if not ref:
            raise Unreachable("the repository's default branch couldn't be read, so its files couldn't be listed")
        d = tempfile.mkdtemp(prefix="appkata-tree-")
        try:
            _git_out(["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--no-checkout", "--branch", ref,
                      project, d])
            its = ["--git-dir", os.path.join(d, ".git")]
            if not _git_out([*its, "rev-parse", "--verify", "HEAD"]).strip():
                raise Unreachable("git couldn't list the repository's files")
            listed = _git_out([*its, "ls-tree", "-r", "--name-only", "HEAD"])
            if not listed and _git_out([*its, "rev-parse", "--verify", "HEAD^{tree}"]).strip() not in _EMPTY_TREES:
                raise Unreachable("git couldn't list the repository's files")
            return listed.splitlines()
        finally:
            remove_tree(d)      # a clone's objects are read-only: the plain removal left each one behind on Windows

    # ---- REST API
    def _info_api(self) -> RepoInfo:
        d = self._get(self.base)
        full = d.get("full_name", "")
        if full and full.lower() != self.repo.path.lower():
            raise Renamed(d.get("html_url") or f"https://{self.repo.host}/{full}")
        return RepoInfo(name=d.get("name", self.repo.name), description=d.get("description") or "",
                        default_branch=d.get("default_branch") or "main",
                        avatar_url=(d.get("owner") or {}).get("avatar_url", ""), html_url=d.get("html_url", ""),
                        archived=bool(d.get("archived")), topics=d.get("topics") or [])

    def _releases_api(self, limit: int = 30) -> list[Release]:
        out = []
        for r in self._get(f"{self.base}/releases?per_page={min(limit, 100)}"):
            if r.get("draft"):
                continue
            out.append(Release(
                tag=r.get("tag_name", ""), name=r.get("name") or r.get("tag_name", ""),
                version=_ver(r.get("tag_name", ""), r.get("name") or ""),
                date=r.get("published_at") or r.get("created_at") or "", prerelease=bool(r.get("prerelease")),
                notes=r.get("body") or "", html_url=r.get("html_url", ""),
                assets=_files(Asset(a["name"], a["browser_download_url"], a.get("size", 0), a.get("digest") or "",
                                    a.get("content_type", "")) for a in r.get("assets", []))))
        return out

    def _tags_api(self, limit: int = 30) -> list[Release]:
        return [Release(tag=t["name"], name=t["name"], version=versions.clean(t["name"]), date="")
                for t in self._get(f"{self.base}/tags?per_page={min(limit, 100)}")]

    def _tree_api(self, ref: str) -> list[str]:
        d = self._get(f"{self.base}/git/trees/{quote(ref, safe='')}?recursive=1")
        paths = [t["path"] for t in d.get("tree", []) if t.get("type") == "blob"]
        return _part(paths) if d.get("truncated") else paths

    def _release_assets_api(self, tag: str) -> list[Asset]:
        d = self._get(f"{self.base}/releases/tags/{quote(tag, safe='')}")
        return _files(Asset(a["name"], a["browser_download_url"], a.get("size", 0), a.get("digest") or "") for a in d.get("assets", []))

    def raw_url(self, path: str, ref: str) -> str:
        if self.repo.host == "github.com":
            return f"https://raw.githubusercontent.com/{self.repo.path}/{quote(ref)}/{quote(path)}"
        return f"https://{self.repo.host}/{self.repo.path}/raw/{quote(ref)}/{quote(path)}"


class GitLab(Forge):
    kind, label = "gitlab", "GitLab"

    def __init__(self, http: Http, repo: Repo):
        super().__init__(http, repo)
        self.base = f"https://{repo.host}/api/v4/projects/{quote(repo.path, safe='')}"

    def _get(self, url: str):
        return self.http.json(url, token_host=self.repo.host)

    def info(self) -> RepoInfo:
        d = self._get(self.base)
        full = d.get("path_with_namespace", "")
        if full and full.lower() != self.repo.path.lower():
            raise Renamed(d.get("web_url") or f"https://{self.repo.host}/{full}")
        # The owner's avatar (R3.2): the project's own, and where it has none its namespace's, its
        # group's or its user's, which a GitLab gives as a path on itself or as a whole address.
        # A project with no avatar had no owner's avatar at all (CR1 #281).
        namespace = d.get("namespace")
        avatar = d.get("avatar_url") or (namespace.get("avatar_url") if isinstance(namespace, dict) else "") or ""
        if not isinstance(avatar, str):
            avatar = ""
        elif avatar.startswith("/") and not avatar.startswith("//"):
            avatar = f"https://{self.repo.host}{avatar}"
        return RepoInfo(name=d.get("name", self.repo.name), description=d.get("description") or "",
                        default_branch=d.get("default_branch") or "main", avatar_url=avatar,
                        html_url=d.get("web_url", ""), archived=bool(d.get("archived")), topics=d.get("topics") or [])

    def releases(self, limit: int = 30) -> list[Release]:
        out = []
        for r in self._get(f"{self.base}/releases?per_page={min(limit, 100)}"):
            notes = r.get("description") or ""
            assets = [Asset(link.get("name", ""), link.get("direct_asset_url") or link.get("url", ""))
                      for link in (r.get("assets") or {}).get("links", [])]
            # files uploaded into the release notes: [name](/uploads/<hash>/<file>)
            import re
            for m in re.finditer(r"\[([^\]]+)\]\((/uploads/[^)\s]+)\)", notes):
                assets.append(Asset(m.group(2).rsplit("/", 1)[-1], f"https://{self.repo.host}/{self.repo.path}{m.group(2)}"))
            out.append(Release(tag=r.get("tag_name", ""), name=r.get("name") or r.get("tag_name", ""),
                               version=_ver(r.get("tag_name", ""), r.get("name") or ""),
                               date=r.get("released_at") or r.get("created_at") or "",
                               prerelease=bool(r.get("upcoming_release")), notes=notes,
                               html_url=(r.get("_links") or {}).get("self", ""), assets=_files(assets)))
        return out

    def tags(self, limit: int = 30) -> list[Release]:
        return [Release(tag=t["name"], name=t["name"], version=versions.clean(t["name"]),
                        date=(t.get("commit") or {}).get("created_at", ""))
                for t in self._get(f"{self.base}/repository/tags?per_page={min(limit, 100)}")]

    def tree(self, ref: str) -> list[str]:
        out: list[str] = []
        for page in range(1, TREE_PAGES + 1):
            items = self._get(f"{self.base}/repository/tree?recursive=true&per_page=100&page={page}&ref={quote(ref)}")
            out += [t["path"] for t in items if t.get("type") == "blob"]
            if len(items) < 100:
                return out
        return _part(out)       # the last page read was full: there may be more

    def raw_url(self, path: str, ref: str) -> str:
        return f"https://{self.repo.host}/{self.repo.path}/-/raw/{quote(ref)}/{quote(path)}"


class Gitea(Forge):
    """Gitea and Forgejo (Codeberg) share this API (R2.4.1)."""
    kind, label = "forgejo", "Forgejo"

    def __init__(self, http: Http, repo: Repo, label: str = "Forgejo"):
        super().__init__(http, repo)
        self.label = label
        self.base = f"https://{repo.host}/api/v1/repos/{repo.path}"

    def _get(self, url: str):
        return self.http.json(url, token_host=self.repo.host)

    def info(self) -> RepoInfo:
        d = self._get(self.base)
        full = d.get("full_name", "")
        if full and full.lower() != self.repo.path.lower():
            raise Renamed(d.get("html_url") or f"https://{self.repo.host}/{full}")
        return RepoInfo(name=d.get("name", self.repo.name), description=d.get("description") or "",
                        default_branch=d.get("default_branch") or "main",
                        avatar_url=d.get("avatar_url") or (d.get("owner") or {}).get("avatar_url", ""),
                        html_url=d.get("html_url", ""), archived=bool(d.get("archived")), topics=d.get("topics") or [])

    def releases(self, limit: int = 30) -> list[Release]:
        out = []
        for r in self._get(f"{self.base}/releases?limit={min(limit, 50)}"):
            if r.get("draft"):
                continue
            out.append(Release(tag=r.get("tag_name", ""), name=r.get("name") or r.get("tag_name", ""),
                               version=_ver(r.get("tag_name", ""), r.get("name") or ""),
                               date=r.get("published_at") or r.get("created_at") or "",
                               prerelease=bool(r.get("prerelease")), notes=r.get("body") or "",
                               html_url=r.get("html_url", ""),
                               assets=_files(Asset(a["name"], a["browser_download_url"], a.get("size", 0))
                                             for a in r.get("assets", []))))
        return out

    def tags(self, limit: int = 30) -> list[Release]:
        return [Release(tag=t["name"], name=t["name"], version=versions.clean(t["name"]),
                        date=(t.get("commit") or {}).get("created", ""))
                for t in self._get(f"{self.base}/tags?limit={min(limit, 50)}")]

    def tree(self, ref: str) -> list[str]:
        # The server gives a page of at most its own limit (1,000 entries by default), whatever is asked for, and
        # marks a list that goes on `truncated`: the next page is asked for then.
        out: list[str] = []
        for page in range(1, TREE_PAGES + 1):
            d = self._get(f"{self.base}/git/trees/{quote(ref, safe='')}?recursive=true&per_page=10000" + (f"&page={page}" if page > 1 else ""))
            items = d.get("tree") or []
            out += [t["path"] for t in items if t.get("type") == "blob"]
            if not d.get("truncated"):
                return out
            if not items:
                break
        return _part(out)

    def raw_url(self, path: str, ref: str) -> str:
        return f"https://{self.repo.host}/{self.repo.path}/raw/branch/{quote(ref)}/{quote(path)}"


KNOWN = {"github.com": "github", "gitlab.com": "gitlab", "codeberg.org": "forgejo",
         "invent.kde.org": "gitlab", "gitlab.gnome.org": "gitlab", "salsa.debian.org": "gitlab",
         "gitlab.freedesktop.org": "gitlab", "framagit.org": "gitlab", "gitea.com": "gitea"}
LABELS = {"github": "GitHub", "gitlab": "GitLab", "forgejo": "Forgejo", "gitea": "Gitea", "ghe": "GitHub Enterprise"}


def detect(http: Http, host: str) -> str:
    """The forge type of a host (R2.4.2): known hosts first, then API probes. Each probe asks one
    forge type's API, so the host's token goes with it in that type's form (`forge`): a GitLab or a
    GitHub Enterprise that answers nothing without a token is found too (CR1 #275).

    A probe whose answer isn't that forge's is passed over for the next. One that got no answer at
    all ends the probing with its own error, Unreachable (R2.10), and so does a host that said when
    to come back, with RateLimited (CR1 #277): the other probes would only wait as long, four
    probes with their retries for each app on a host that is down, to say at the end that AppKata
    couldn't tell which forge it runs."""
    if host in KNOWN:
        return KNOWN[host]

    def ask(call, url: str, **kw):
        try:
            return call(url, **kw)
        except RateLimited:
            raise
        except Unreachable as e:
            if e.extra.get("no_answer"):
                raise
        except Exception:
            pass
        return None

    d = ask(http.json, f"https://{host}/api/v1/version", forge="gitea")
    if isinstance(d, dict) and "version" in d:
        return "forgejo" if "forgejo" in str(d).lower() or "+gitea" in str(d.get("version", "")) else "gitea"
    d = ask(http.json, f"https://{host}/api/v4/projects?per_page=1", forge="gitlab")   # /version needs a token; this doesn't
    if isinstance(d, list):
        return "gitlab"
    d = ask(http.json, f"https://{host}/api/v3/meta", forge="ghe")
    if isinstance(d, dict) and ("verifiable_password_authentication" in d or "installed_version" in d):
        return "ghe"
    low = (ask(http.text, f"https://{host}/") or "").lower()
    for marker, kind in (('content="forgejo', "forgejo"), ('content="gitea', "gitea"), ("og:site_name\" content=\"gitlab", "gitlab"),
                         ('content="gitlab', "gitlab")):
        if marker in low:
            return kind
    raise Unsupported(f"couldn't tell which forge {host} runs; set the forge type in Source settings")


def forge_for(http: Http, repo: Repo, kind: str | None = None) -> Forge:
    kind = kind or detect(http, repo.host)
    if kind == "github":
        return GitHub(http, repo)
    if kind == "ghe":
        return GitHub(http, repo, api=f"https://{repo.host}/api/v3")
    if kind == "gitlab":
        return GitLab(http, repo)
    if kind in ("forgejo", "gitea"):
        return Gitea(http, repo, label=LABELS[kind])
    raise Unsupported(f"{kind} isn't supported yet")


def latest(releases: list[Release], include_pre: bool = False) -> Release | None:
    rs = [r for r in releases if include_pre or not r.prerelease]
    if not rs:
        return None
    def k(r: Release):
        vk = versions.key(r.version)
        return (r.date or "", vk is not None, vk or ())
    return max(rs, key=k)
