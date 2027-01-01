"""Sync (R9.2): refresh every Catalog app's releases and metadata, and every Trust."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import logging

from . import audit, channels, forges, gitsig, manifest, metadata, review, trustfile, urls, wording
from .db import DB, now
from .http import Cancelled, Http, NotFound, RateLimited, SourceError, TooLong, Unreachable, gave_no_answer
from .install import one_line
from .platform import data_dir, remove_tree

MAX_IMAGE = 8 << 20
log = logging.getLogger("appkata.sync")


def _cache_path(url: str, root: str | None = None) -> str:
    """Where an app's cache folder is, by its address: the path alone, with nothing made."""
    return os.path.join(root or data_dir(), "cache", hashlib.sha1(url.encode()).hexdigest()[:16])


def cache_dir(url: str, root: str | None = None) -> str:
    d = _cache_path(url, root)
    os.makedirs(d, exist_ok=True)
    return d


def _ext(data: bytes) -> str:
    """The kind of image these bytes are, as the extension its file is kept under; "" for what is
    no image AppKata shows. Only the bytes say: the address's own extension stood in where they
    didn't, so a forge's HTML page for a file (`…/-/blob/main/shot.png`) was kept as `hero.png`,
    and the app showed a broken image where the next in the list would have done (CR1 #284).
    An address needs no extension either (a README's `…/user-attachments/assets/<id>`)."""
    if data[:4] == b"\x89PNG":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    # an SVG is text: its root element, after at most a byte order mark, an XML declaration, a
    # doctype of its own and comments. A page that only has an <svg> somewhere in it is a page.
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"<svg") or (head.startswith((b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in head
                                    and b"<html" not in head and b"<!doctype html" not in head):
        return ".svg"
    return ""


def _save_image(http: Http, url: str, dest_base: str, token_host: str | None = None) -> str:
    """Fetch an image and keep it. The address may be one the project wrote (its metainfo, its
    README) or the forge gave (an avatar), so `token_host` is always the Source's host: Http sends
    that host's token to no other (R9.2.2), opens only http and https, and refuses an address on
    this computer or its local network unless it is that host's.

    The file is written whole or not at all, beside the image's earlier files, which stay: the
    app's row still names one of them until the row that names this one is stored
    (:func:`_drop_older`). They were removed here, first, so a Sync that ended before its row was
    written, by Cancel or an error, left the row naming a file that was gone wherever the new
    image had another extension (CR1 #696)."""
    data = http.bytes(url, token_host=token_host, max_bytes=MAX_IMAGE)
    ext = _ext(data)
    if not ext:
        raise Unreachable("not an image")
    path = dest_base + ext
    fd, part = tempfile.mkstemp(dir=os.path.dirname(dest_base), prefix=".part-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(part, path)
    except BaseException:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    return path


def _drop_older(kept: str, folder: str, which: str) -> None:
    """Remove the earlier files of an image (`icon.png` beside the `icon.svg` that is kept), once
    the app's row names the one kept. One that can't be removed stays, and is no error of the Sync's.
    `which` is the image, "icon" or "hero", in the app's cache `folder`. With none kept (the row
    names no image any more) every file of it goes: a hero that became none left its file in the
    cache with no row naming it (PR #1096's review, P1-9)."""
    name = os.path.basename(kept) if kept and os.path.dirname(os.path.abspath(kept)) == os.path.abspath(folder) else ""
    if kept and not name:       # the row names a file of another folder (a moved app's, R2.10.1): nothing here is known to be older
        return
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for other in names:
        if other != name and other.startswith(which + "."):
            try:
                os.remove(os.path.join(folder, other))
            except OSError as e:
                log.warning("couldn't remove an earlier image %s: %s", os.path.join(folder, other), e)


def rel_to_root(path: str, root: str | None) -> str:
    """Cache paths are stored relative to the data folder, so it can move."""
    return os.path.relpath(path, root or data_dir()) if path else ""


def release_dict(r: forges.Release) -> dict:
    return {"tag": r.tag, "name": r.name, "version": r.version, "date": r.date, "prerelease": r.prerelease,
            "notes": r.notes[:20000], "html_url": r.html_url,
            "assets": [{"name": a.name, "url": a.url, "size": a.size, "digest": a.digest, "content_type": a.content_type}
                       for a in r.assets]}


# ---------------------------------------------------------------- apps
def sync_app(db: DB, http: Http, url: str, root: str | None = None) -> None:
    """Releases, README, icon and hero for one app (Source or Trust-listed; R3, R9.2.3)."""
    src = db.one("SELECT * FROM sources WHERE url=?", (url,)) or {}
    settings = json.loads(src.get("settings") or "{}")
    repo = urls.parse(url)
    old = db.one("SELECT * FROM apps WHERE url=?", (url,)) or {}
    try:
        if repo.kind != "forge":
            raise forges.Unsupported("ngit sources aren't supported yet")
        from .catalog import recommended_for          # a Trust's recommended Source settings (R10.3.1)
        rec = recommended_for(db, url)[0]
        kind = settings.get("forge") or rec.get("forge") or src.get("forge") or old.get("forge") or None
        if not kind:
            kind = forges.detect(http, repo.host)
        f = forges.forge_for(http, repo, kind)
        info = f.info()
        rels = f.releases()
        if not rels and settings.get("track_only"):
            rels = f.tags()
        for r in rels:           # "latest", "nightly", "continuous": moving tags, not versions
            if not any(ch.isdigit() for ch in r.version):
                r.prerelease = True
        rels.sort(key=lambda r: (r.date or "", r.version), reverse=True)
        # A list of the repository's files that couldn't be fetched is not an empty repository:
        # what it holds isn't known. Everything an earlier Sync read from its files stays then
        # (`stale`): the README, the icon and hero, the name and summary, the manifest and the
        # AppStream ID. It was taken as "no files", so one failed request dropped the manifest
        # (its file pattern, install type, arguments and IDs) and the ID, made the icon the
        # owner's avatar and cleared the hero, until a later Sync (PR #1096's review, P1-3).
        # The releases, read above, are this Sync's all the same.
        # A default branch the forge couldn't say (`""`, github.com's pages road without git) is the same state:
        # no list is asked for, and the branch an earlier Sync's addresses were made with stays with them.
        try:
            if not info.default_branch:
                raise Unreachable("the repository's default branch couldn't be read")
            paths = f.tree(info.default_branch)
            stale = False
        except SourceError:
            paths = []
            stale = bool(old.get("raw_base"))       # an earlier Sync read it; a first Sync has nothing to keep
        info.default_branch = info.default_branch or "main"
        # A list the forge cut short (`Files.cut`) is part of the repository: a file it doesn't name isn't known
        # to be gone. What is read by a name of its own is then asked for by that name, "not found" being the
        # answer that says it is gone: the README and the manifest. A metainfo has no one name, so where the part
        # lists none, what an earlier Sync read from it stays (pass 2 of #1096's review, P2-13; `held`, below).
        cut = bool(getattr(paths, "cut", False))
        # (a cut part that holds no file at all, a first page of folders, is an empty list and still a cut one:
        # the README is asked for by its name there too, and was taken as none; P2-13's part that held at pass 3)
        readme, readme_path = f.readme(info.default_branch, paths) if paths or cut else (old.get("readme") or "" if stale else "", "")
        if cut and not readme and not readme_path and old.get("readme"):
            # None of the usual names answers, and the list is a part: a README under another spelling of its name
            # (`ReadMe.md`), which only a whole list names, isn't known to be gone, so the one the last Sync read
            # stays (pass 4 of #1096's review, question 9: B)
            readme = old["readme"]
        raw_base = old["raw_base"] if stale else f.raw_url("", info.default_branch).rstrip("/")
        d = cache_dir(url, root)
        # each starts as the one an earlier Sync kept, and stays that where none of its addresses
        # gives an image now: the hero started empty, so one failed request wrote over a good one (CR1 #284)
        icon = os.path.join(root or data_dir(), old["icon"]) if old.get("icon") else ""
        hero = os.path.join(root or data_dir(), old["hero"]) if old.get("hero") else ""
        meta_info: dict = {}
        read_from = ""          # the metainfo file this Sync read its answer from
        # what the last Sync's metainfo gave, and the file that gave it (`_kept_metainfo`)
        kept_info, kept_file = _kept_metainfo(db, url) if old.get("raw_base") else ({}, "")
        held = False
        meta_paths = metadata.metainfo_paths(paths)[:2]
        for mp in meta_paths:
            try:
                meta_info = metadata.parse_metainfo(f.raw(mp, info.default_branch).decode("utf-8", "replace"))
                if meta_info:
                    read_from = mp
                    break
            except SourceError:
                # there, and not fetched: what it says isn't known. Where it is the file that gave what is kept,
                # the kept values hold its place, and no file behind it in the order is read in its stead (below)
                if kept_info and mp == kept_file:
                    meta_info, held = dict(kept_info), True
                    break
        # A metainfo that isn't read this time and isn't known to be gone says nothing now, which is not "it says
        # nothing": one that is there and couldn't be fetched (`unread`), or a list the forge cut short that names
        # none (`cut`). What the last Sync's metainfo gave then stands in for it (`held`): its ID, name, summary,
        # icon and screenshot, as app_meta keeps them, so every order below runs as on a good Sync.
        #
        # Only its ID was kept at first: the name fell back to the repository's and the images to the next files,
        # until the next good Sync put them back, an app renamed twice (pass 2 of #1096's review, P2-12). The fix
        # kept the row's last name, summary and images, which are whatever won last time and not what the metainfo
        # gave: a manifest gone in the same Sync kept its name, as if the metainfo had said it (pass 3, P3-16);
        # and it held for an unread file alone, so a metainfo past a cut list (GitLab cuts at 1,000 entries) kept
        # its ID and lost the rest (P3-17).
        #
        # The kept values are one file's, and stand in where that file isn't read: it couldn't be fetched, or a cut
        # list doesn't name it. They stood in only where no file at all was read, so a finished metainfo that
        # answered 503 beside its template (`<id>.metainfo.xml` and `.metainfo.xml.in`, as meson projects keep
        # them) gave the template's answer: its placeholders are skipped, so the ID and the name were dropped, and
        # what was kept was written over with the template's images alone (pass 4, P4-17). And they stood in for
        # any file that couldn't be fetched: a metainfo renamed, whose new file answered 503, had the old file's ID
        # and name back (pass 4's question 8: A: another file that isn't read holds nothing).
        if not read_from and not held and kept_info and cut and kept_file not in paths:
            meta_info, held = dict(kept_info), True
        # The project's own manifest (R2.7), from the tree's root: what it declares comes before
        # what is worked out below. One that is gone (the tree doesn't list it, or it answers 404)
        # or can't be read is no manifest. One that is there and couldn't be fetched (a 503, a
        # time-out, a rate limit) is not known to be gone: the one the last Sync read stands, as
        # for the metainfo's ID below. Its images are files of the repository, and only ones the
        # tree lists.
        declared: dict = {}
        if manifest.FILE in paths or cut:
            try:
                # no more of it is read than a manifest may be long: with Http's own limit, a
                # project's 64 MB file was read whole at each Sync before its length was looked at
                # (PR #1096's review, P1-5). A longer one is no manifest (R2.7.1), like one that is gone
                declared = manifest.read(f.raw(manifest.FILE, info.default_branch, max_bytes=manifest.MAX_BYTES))
            except (NotFound, TooLong):
                pass
            except SourceError:
                from .catalog import manifest_for
                declared = manifest_for(db, url)
        declared = {k: v for k, v in declared.items() if k not in ("icon", "hero") or v in paths or cut}
        own = {k: f.raw_url(declared[k], info.default_branch) for k in ("icon", "hero") if k in declared}
        # icon (R3.2): manifest → metainfo → fastlane / icon files → owner avatar
        icon_urls = ([own["icon"]] if "icon" in own else []) + ([meta_info["icon"]] if meta_info.get("icon") else []) + \
            [f.raw_url(p, info.default_branch) for p in metadata.icon_candidates(paths, info.name)[:4]] + \
            ([info.avatar_url] if info.avatar_url else [])
        # (where the metainfo's kept values stand in and gave an icon, nothing after the metainfo's place is tried:
        # its icon's address failing too leaves the icon the last Sync kept, never the next file's or the avatar)
        if held and meta_info.get("icon"):
            icon_urls = icon_urls[:("icon" in own) + 1]
        for iu in [] if stale else icon_urls:
            try:
                icon = _save_image(http, iu, os.path.join(d, "icon"), token_host=repo.host)
                break
            except SourceError:
                continue
        # hero (R3.3): manifest → metainfo screenshot → fastlane feature graphic → README image
        hero_urls = ([own["hero"]] if "hero" in own else []) + ([meta_info["screenshot"]] if meta_info.get("screenshot") else []) + \
            [f.raw_url(p, info.default_branch) for p in metadata.hero_candidates(paths)[:2]] + \
            [metadata.resolve(u, raw_base, os.path.dirname(readme_path)) for u in metadata.readme_images(readme)[:3]]
        if held and meta_info.get("screenshot"):        # as for the icon
            hero_urls = hero_urls[:("hero" in own) + 1]
        if not hero_urls and not stale:                 # the project names no image for one any more: it has none (the generated banner, R3.3)
            hero = ""
        for hu in [] if stale else hero_urls:
            if not hu.startswith("http"):
                continue
            try:
                hero = _save_image(http, hu, os.path.join(d, "hero"), token_host=repo.host)
                break
            except SourceError:
                continue
        # The name and the summary are the project's own text, from its metainfo or its forge; the
        # README's paragraph is already one line. Stored as one line each, since they are shown and
        # written as one: in the lists, and in the app-menu entry (CR1.3-7).
        summary = one_line(metadata.summary(readme, meta_info.get("summary") or info.description))
        meta_name = one_line(meta_info.get("name") or "")
        name = one_line(declared.get("name") or "") or meta_name or one_line(info.name)
        if stale:
            name, summary = old.get("name") or name, old.get("summary") or summary
        with db.tx():
            db.x("""INSERT OR REPLACE INTO apps(url, name, description, summary, readme, raw_base, icon, hero, forge,
                    host, repo, releases, archived, fetched_at, error, error_code, error_extra)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,'{}')""",
                 (url, name, info.description, summary, readme[:200000], raw_base,
                  rel_to_root(icon, root) if icon and os.path.isabs(icon) else icon,
                  rel_to_root(hero, root) if hero and os.path.isabs(hero) else hero, kind, repo.host, repo.path, json.dumps([release_dict(r) for r in rels[:30]]),
                  int(info.archived), now()))
            if src and not src.get("forge"):
                db.x("UPDATE sources SET forge=? WHERE url=?", (kind, url))
            # The AppStream ID links a Flatpak or package (R16.1.3), and the manifest declares what
            # the file choice, the install and a foreign install's match read (R4.2, R4.2.1, R4.5):
            # each as this Sync read it. An ID the metainfo no longer gives, or a manifest that is
            # gone, is kept no longer: a stored ID was never cleared (CR1 #291). Only a metainfo
            # that isn't read and isn't known to be gone leaves what an earlier Sync read from it (`held`:
            # its kept values stood in above, its ID among them), and a list of files that couldn't be
            # fetched (`stale`) leaves both as they are. What the metainfo gave is kept beside its ID, for
            # the next Sync that can't read it.
            appstream_id = meta_info.get("id") or ""
            kept = json.dumps(declared, sort_keys=True) if declared else ""
            gave = json.dumps({**{k: v for k, v in meta_info.items() if v}, _KEPT_FROM: kept_file if held else read_from},
                              sort_keys=True) if any(meta_info.values()) else ""
            if stale:
                pass
            elif appstream_id or kept or gave:
                db.x("INSERT OR REPLACE INTO app_meta(url, appstream_id, manifest, metainfo) VALUES(?,?,?,?)", (url, appstream_id, kept, gave))
            else:
                db.x("DELETE FROM app_meta WHERE url=?", (url,))
        # the row names these two files now: the earlier ones of each go (CR1 #696)
        _drop_older(icon, d, "icon")
        _drop_older(hero, d, "hero")
    except SourceError as e:
        log.warning("%s: %s (%s)", url, e, e.code)
        _failed(db, url, repo, str(e), e.code, dict(e.extra))
    except Exception as e:        # noqa: BLE001 — one app's sync must never end the Sync (CR1 #269)
        # what nothing above expected, such as a forge's answer of another shape (a KeyError, an
        # AttributeError): on this app's row like any other error (R2.10), as the kind for a Source
        # that couldn't be read, and in the app log with its traceback
        log.exception("%s: an unexpected error", url)
        said = f"unexpected error ({type(e).__name__}: {str(e)[:200]}); the app log has the details"
        _failed(db, url, repo, said, Unreachable.code, {"unexpected": type(e).__name__})


_KEPT_FROM = "file"         # in app_meta.metainfo: the path of the metainfo file that gave the values beside it


def _kept_metainfo(db: DB, url: str) -> tuple[dict, str]:
    """(What the app's metainfo gave at the last Sync that read it, the path of the file that gave it): from
    app_meta.metainfo, its ID, name, summary, icon and screenshot addresses. ({}, "") where none is kept, what is
    kept can't be read, or it names no file: what is kept is one file's, and stands in for that file alone."""
    row = db.one("SELECT metainfo FROM app_meta WHERE url=?", (url,)) or {}
    try:
        kept = json.loads(row.get("metainfo") or "{}")
    except ValueError:
        return {}, ""
    if not isinstance(kept, dict) or not isinstance(kept.get(_KEPT_FROM), str) or not kept[_KEPT_FROM]:
        return {}, ""
    return {k: v for k, v in kept.items() if isinstance(v, str) and v and k != _KEPT_FROM}, kept[_KEPT_FROM]


# Everything AppKata keeps of an app by its URL, but its `apps` row and its Source. A Trust's
# reviews are the Trust's own, and name the address its file names; the Audit is never rewritten.
KEPT_BY_URL = ("app_settings", "installs", "app_meta", "foreign_installs", "channel_checks", "forge_answers")


# Why a Source doesn't take its project's new URL, each by its code (wording.TABLE has the words)
URL_BUILT_IN = "source-url-built-in"
URL_TAKEN = "source-url-taken"
URL_BOTH_INSTALLED = "source-url-both-installed"


# Why Add trust added nothing: the address it was given was never Checked, or its Check is gone
TRUST_NOT_CHECKED = "trust-add-not-checked"
TRUST_ALREADY_ADDED = "trust-add-already-added"         # ...or it is a Trust already


class SourceNotMoved(ValueError):
    """Why a Source can't take a new URL (:func:`move_source`), as the code of its message."""


def _images_at(db: DB, old: str, new: str, root: str | None) -> tuple[dict, list[str]]:
    """Copies of a moving app's icon and hero in its new address's cache folder: ({"icon": path, "hero": path} as
    its row is to name them, the files copied from). An image is kept in its app's cache folder, by its
    address (:func:`cache_dir`), and the moved row went on naming the old address's folder: a different
    project that later answers at the old address keeps its images there, and its Sync removes the
    moved app's file of another extension (PR #1096's review, P1-17). One that isn't a file of the old
    folder, or can't be copied, is named as it was.

    The new folder is made where an image is to be copied into it, and making it is part of that copy: it was
    made first, for every move and outside the copy's own failure path, so a folder that couldn't be made (the
    cache not writable, a full disk, a file at its name) ended the move's transaction with an error nothing
    caught: Update URL did nothing and said nothing, for want of a copy the move doesn't need (pass 2 of #1096's
    review, P2-15), and a move of an app with no image left an empty folder."""
    row = db.one("SELECT icon, hero FROM apps WHERE url=?", (old,)) or {}
    base, here, there = root or data_dir(), _cache_path(old, root), _cache_path(new, root)
    named, copied = {}, []
    for which in ("icon", "hero"):
        named[which], stored = row.get(which), row.get(which) or ""
        path = os.path.join(base, stored)
        if not stored or os.path.dirname(os.path.abspath(path)) != os.path.abspath(here) or not os.path.isfile(path):
            continue
        try:
            os.makedirs(there, exist_ok=True)
            fd, part = tempfile.mkstemp(dir=there, prefix=".part-")
            os.close(fd)
            try:
                shutil.copyfile(path, part)
                os.replace(part, os.path.join(there, os.path.basename(path)))
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(part)
                raise
        except OSError as e:
            log.warning("couldn't keep %s at the app's new address: %s", path, e)
            continue
        named[which] = rel_to_root(os.path.join(there, os.path.basename(path)), root)
        copied.append(path)
    return named, copied


def _menu_entries_name(db: DB, url: str, images: list[str], root: str | None = None) -> set[str]:
    """Give the menu entries of the app installed at `url` the icon its row names now, where they name one of
    `images`, files about to be removed; and the ones of `images` an entry still names after that (the row
    names no icon that is there, or the entry couldn't be written), which are then not removed.

    A portable app's app-menu entry names its icon by the cache file's own path, as it was at the install
    (install._desktop_entry), and is written again only by the app's next install or update. Update URL removed
    that file, once the row named its copy at the new address or the new address's own image: the installed
    app showed the desktop's missing-icon image in the app menu until its next update (pass 3 of #1096's review,
    P3-8)."""
    from .install import desktop_value
    row = db.one("SELECT record FROM installs WHERE url=?", (url,))
    app = db.one("SELECT icon FROM apps WHERE url=?", (url,)) or {}
    now_ = os.path.join(root or data_dir(), app["icon"]) if app.get("icon") else ""
    still = set()
    try:
        files = json.loads(row["record"] or "{}").get("files", []) if row else []
    except ValueError:
        files = []
    for entry in (f for f in files if isinstance(f, str) and f.endswith(".desktop")):
        try:
            with open(entry, encoding="utf-8", newline="") as f:
                text = f.read()
        except (OSError, ValueError):
            continue
        named = [p for p in images if f"Icon={desktop_value(p)}\n" in text]
        if not named:
            continue
        if not now_ or not os.path.isfile(now_) or now_ in images:
            still.update(named)
            continue
        for p in named:
            text = text.replace(f"Icon={desktop_value(p)}\n", f"Icon={desktop_value(now_)}\n")
        tmp = entry + ".appkata-tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            shutil.copymode(entry, tmp)
            os.replace(tmp, entry)
        except OSError as e:
            log.warning("couldn't give the menu entry %s its icon's new place: %s", entry, e)
            with contextlib.suppress(OSError):
                os.remove(tmp)
            still.update(named)
    return still


def move_source(db: DB, old: str, new: str, root: str | None = None) -> None:
    """Give a Source its project's new URL (R2.10's Update URL), as one transaction: the Source
    itself with its settings, and everything kept of the app by its URL (its pins and install
    choice, its install, its package links), so the app that was at `old` is the app at `new`.
    What was synced of it goes with it, less its error, until the Sync that follows reads the
    new address: its icon and hero too, as files of the new address's cache folder. SourceNotMoved, and nothing changed, when `new` is a Source already, or both
    addresses have an install: one of the two would be lost.

    Where the new address already has something of its own and no install (a Trust lists it, so
    it was synced, or has a pin), the Source's own is what is kept: it is the app the user has."""
    images, left = {}, []
    with db.tx():
        if db.one("SELECT 1 FROM sources WHERE url=?", (new,)):
            raise SourceNotMoved(URL_TAKEN)
        installed = db.one("SELECT 1 FROM installs WHERE url=?", (old,))
        if installed and db.one("SELECT 1 FROM installs WHERE url=?", (new,)):
            raise SourceNotMoved(URL_BOTH_INSTALLED)
        theirs = not installed and bool(db.one("SELECT 1 FROM installs WHERE url=?", (new,)))
        for table in KEPT_BY_URL:
            if theirs:      # the app at the new address is installed: it stays as it is, with what is kept of it
                db.x(f"DELETE FROM {table} WHERE url=?", (old,))
            elif db.one(f"SELECT 1 FROM {table} WHERE url=?", (old,)):
                db.x(f"DELETE FROM {table} WHERE url=?", (new,))
                db.x(f"UPDATE {table} SET url=? WHERE url=?", (new, old))
        if db.one("SELECT 1 FROM apps WHERE url=?", (new,)):        # synced at its new address already
            # The old row goes, and with it the only names of its icon and hero files: they go too, once the
            # move is done. They stayed in the old address's cache folder, which no Sync comes to again for a
            # project that moved (pass 2 of #1096's review, P2-16).
            gone = db.one("SELECT icon, hero FROM apps WHERE url=?", (old,)) or {}
            here = os.path.abspath(_cache_path(old, root))
            for which in ("icon", "hero"):
                path = os.path.join(root or data_dir(), gone.get(which) or "")
                if gone.get(which) and os.path.dirname(os.path.abspath(path)) == here and os.path.isfile(path):
                    left.append(path)
            db.x("DELETE FROM apps WHERE url=?", (old,))
        else:
            images, left = _images_at(db, old, new, root)
            db.x("UPDATE apps SET url=?, icon=?, hero=?, error=NULL, error_code=NULL, error_extra='{}' WHERE url=?",
                 (new, images["icon"], images["hero"], old))
        db.x("UPDATE sources SET url=?, input_url=? WHERE url=?", (new, new, old))
    # the row names the copies now: the files they were made from go, and what an earlier app at the new address left
    for which in ("icon", "hero") if images else ():
        if images[which]:
            _drop_older(os.path.join(root or data_dir(), images[which]), _cache_path(new, root), which)
    still = _menu_entries_name(db, new, left, root) if left else set()
    for path in left:
        if path in still:           # ...but for one an installed app's menu entry still names
            continue
        try:
            os.remove(path)
        except OSError as e:
            log.warning("couldn't remove an earlier image %s: %s", path, e)
    # A sandboxed app's private home is its app's, by its URL (R17.6), and outlives an uninstall
    # that keeps it: each home that was this app's stays this app's, at its new address.
    from . import sandbox
    owners = os.path.dirname(sandbox.home_owner_path("x"))
    try:
        names = os.listdir(owners)
    except OSError:
        names = []
    # The Source has moved by now (the transaction is done): a record that can't be rewritten (a full
    # disk, a folder that can't be written) is said in the log and passed over, and the rest are still
    # rewritten. It raised from here, so the caller's Audit entry, its reload and its Sync never came,
    # for a Source that was at its new address (PR #1096's review, P1-15).
    for app_id in names:
        try:
            with open(os.path.join(owners, app_id)) as f:
                theirs = f.read().strip() != old
            if not theirs:
                sandbox.record_home_owner(app_id, new)
        except OSError as e:
            log.warning("couldn't record that the private home %s is now the app's at %s: %s", app_id, new, e)


# What Update URL says where the user's own review couldn't follow its Source (R2.10.1), by its code
# (wording.TABLE has the words)
REVIEW_NOT_MOVED = "review-not-moved"
REVIEW_AT_BOTH = "review-not-moved-at-both"
# ...and what the moved review's commit step says where it didn't end in a commit that is pushed when asked (R8.5)
REVIEW_MOVED_NOT_COMMITTED = "review-moved-not-committed"
REVIEW_MOVED_NOT_PUSHED = "review-moved-not-pushed"
REVIEW_MOVED_SIGNATURE_NOT_READ = "review-moved-not-pushed-signature-not-read"
REVIEW_MOVED_UNSIGNED = "review-moved-not-pushed-unsigned"


@dataclass
class ReviewMove:
    """What :func:`move_own_review` did: the apps whose review moved, by name (none where there was no review to
    move, which makes it false), and the commit step's answer where it was asked for."""
    apps: list[str] = field(default_factory=list)
    saved: review.SaveResult | None = None

    def __bool__(self) -> bool:
        return bool(self.apps)


def commit_moved_review(path: str, apps: list[str], push: bool = False) -> review.SaveResult:
    """Commit the review file after a move of these apps' review, by the save's own commit step
    (review.commit_file): as `Review <App>`, or `Review <App>, <App>` where several reviews at the address moved
    together (R2.10.1), pushed only if that commit is signed and `push` is asked (R8.5).

    Where the step finds the file as its last commit has it, the moved review is committed already: a save that
    was written after the move and before this step's turn committed the file, which is the whole file, the
    moved row with it. The answer then names that commit, so the move is recorded with the commit that holds
    it: it answered as if nothing had been committed, and the move had no Audit entry (pass 4 of #1096's
    review, P4-20). That commit is its own step's to push."""
    res = review.commit_file(path, "Review " + ", ".join(apps), push)
    if res.why == "nothing" and not res.committed and not res.error:
        res.committed, res.signed = review.last_commit_of(path)
    return res


def move_own_review(path: str, old: str, new: str, commit: bool = False, push: bool = False) -> ReviewMove:
    """Move the user's own review of the app at `old` to `new`, its Source's new address (R2.10.1's Update
    URL), in the review file at `path`: the file is written by the writer a review's save has (review.write),
    and with `commit` committed, and with `push` pushed, by a save's own step and its rules
    (:func:`commit_moved_review`), which are the user's Auto-commit and Auto-push settings: it was left written
    and never committed, whatever they were (the walk thru of Dec 31, item 18). A path with nothing at it, a link
    that leads nowhere too, has no review.
    What moved (false where there was no review to move). An OSError, or a ValueError for a file that isn't UTF-8, when the
    file can't be read or written: it is then as it was. A trustfile.ReviewAtBoth where the file has a review
    at the new address already: both stay. It is no part of :func:`move_source`'s
    transaction: the caller moves the Source first, and a review that can't follow leaves it moved."""
    if not path or not os.path.exists(path):
        return ReviewMove()
    # by the file's one reader and one writer, as one step no save comes between (review.change)
    was = review.change(path, lambda text: trustfile.move_review(text, old, new))
    if was is None:
        return ReviewMove()
    out = ReviewMove([r.app for r in trustfile.parse(was).rows if r.url == old])
    if commit:
        out.saved = commit_moved_review(path, out.apps, push)
    return out


def _failed(db: DB, url: str, repo: urls.Repo, error: str, code: str, extra: dict) -> None:
    """An app's last error, on its row (R2.10). What an earlier sync stored stays."""
    db.x("""INSERT INTO apps(url, name, host, repo, fetched_at, error, error_code, error_extra) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(url) DO UPDATE SET error=excluded.error, error_code=excluded.error_code,
            error_extra=excluded.error_extra, fetched_at=excluded.fetched_at""",
         (url, repo.name, repo.host, repo.path, now(), error, code, json.dumps(extra)))


# ---------------------------------------------------------------- trusts
def trust_dir(url: str, root: str | None = None) -> str:
    return os.path.join(root or data_dir(), "trusts", hashlib.sha1(url.encode()).hexdigest()[:16])


@dataclass
class Preview:
    """What adding a Trust would accept (R7.6.2), shown before the user confirms."""
    url: str
    name: str
    path: str
    commit: str                                          # the newest signed commit that covers a file of the Trust (R10.7.1)
    date: str
    signers: list[dict] = field(default_factory=list)   # {kind, fingerprint, key, name, email}
    start: str = ""                                      # the commit recorded for the version added (gitsig.Owned.start, R10.7.2)
    apps: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    repo_dir: str = ""
    temp_dir: str = ""                                   # the folder its Check made, which holds `repo_dir`: the preview's own (drop_preview)
    faults: list[str] = field(default_factory=list)        # the code of each fault of an address that is refused (gitsig.address_faults)


def trust_name(url: str, content: str) -> str:
    """What a Trust is called until the user names it: its repository's owner and name, or its file's title (R7.6.3).

    The repository is the address without the `.git` it ends in (R7.6.1), in capitals too, which a Source's
    reading of an address (urls.parse) leaves."""
    repository = url[:-4] if url[-4:].lower() == ".git" else url
    try:
        r = urls.parse(repository)
        if r.kind == "forge":
            return f"{r.owner.split('/')[-1]} / {r.name}" if r.owner else r.name
    except ValueError:
        pass
    return trustfile.title(content) or os.path.basename(repository.rstrip("/"))


@dataclass
class KeyServer:
    """What one Sync knows of the key server: whether a request to it got no answer (it timed out, couldn't
    connect, met the key server's rate limit, or ended in a gateway's HTTP 502, 503 or 504 or in an answer cut short:
    `http.gave_no_answer`). Every Trust of a Sync is given the same one (`sync_all`), and the key server is then asked nothing
    more in that Sync (R10.7.4). Each request has its time limits and is made again after a timeout, about a
    minute for a host that is down, and a sync asks for each OpenPGP Authority with a change to apply, in each
    Trust: a key server that was down held a Sync that long for every one of them. An answer that says no
    (the key isn't there, another HTTP error) is an answer. A 502, 503 or 504 is what stands in front of the key
    server saying that it didn't answer, and Http asks again twice for one, as it does after a timeout: it was
    taken for an answer, so each key of the Sync paid those three requests and their waits (#881's review, B3-3)."""
    no_answer: bool = False


def _key_server(http: Http, fpr: str, server: KeyServer | None = None) -> str:
    """keys.openpgp.org's copy of the key with that fingerprint, "" when it has none or can't be reached, and
    when it gave an earlier request of the same Sync no answer (`server`): it isn't asked then."""
    if server is not None and server.no_answer:
        return ""
    try:
        return http.text(f"https://keys.openpgp.org/vks/v1/by-fingerprint/{fpr.upper()}")
    except SourceError as e:
        if server is not None and gave_no_answer(e):
            server.no_answer = True
        return ""


def _looked(server: KeyServer) -> str:
    """Where a key that wasn't found was looked for, as the Trust's row and the Add trust dialog say it (R10.7.1,
    R10.8): the key server only when it was asked and answered. Once it had given a request of the Sync no answer it
    isn't asked (`_key_server`), and the row of a Trust synced after that still said "looked in .appkata/keys/ and
    keys.openpgp.org", which reads as "the key isn't published there" (#881's review, B3-6). The same was said
    when the request for this very key was the one without an answer, at a sync and in the dialog."""
    return "looked in .appkata/keys/; keys.openpgp.org gave no answer" if server.no_answer else "looked in .appkata/keys/ and keys.openpgp.org"


def _find_signer(http: Http, repo: str, chk: gitsig.Check, published, server: KeyServer | None = None,
                 asked: set[str] | None = None) -> gitsig.Check:
    """Look for the key of an OpenPGP signature that named one AppKata doesn't have (a "nokey" check),
    and check the commit again with it: first among the keys the Trust publishes, which `published()`
    gives, then at keys.openpgp.org. The check made with the key, which is then its signer's `key`;
    `chk` itself when the key is found nowhere.

    `published()` gives the key files that have passed, as the tip has them, at a sync, and the tip's
    whole folder when a Trust is being added (R10.7.1): never a key file nobody stands behind. The
    folder of the commit whose signer is looked for was the one read, whoever pushed it, so a commit
    brought the key it was to be checked with (#839's review, B3-4, and the owner's decision 6.3).

    A signature names the key that made it, and that is a signing subkey for anyone who signs with
    one, while a signer is known by the main key (R10.7.1). So no published key is picked by the
    fingerprint the signature names: each file is tried, gpg says whether it holds the key, and the
    check it then makes names the main key. Picking by fingerprint found no key for a subkey's
    signature, though the key was there (CR1 #242). A file is tried by itself, so what one file
    holds can't get in the way of another's key.

    A file may hold several keys, and the signer's is one of them. The key kept is that one alone,
    with what the place's other copies of it add (`gpg_key_of`), and the signer's name is the one
    gpg read from the key that verified. The whole file used to be kept as the signer's key, and
    Add trust named the signer by the file's first key (CR1 #623).

    The signer's key is cut out of each copy as a Sync cuts its Authorities' keys out
    (`gitsig.gpg_keys_of`): a file costs three gpg runs whatever it holds. Each copy was given whole
    to `gpg_key_of`, which deleted every other key in it, a gpg run each, and a folder within its
    limits holds thousands of small keys (#839's review, P3-1).

    `asked` is given the main fingerprint of a key that was found at the key server: what the key server has of
    that key is then in the key found, and whoever keeps `asked` need not ask for it again (R10.7.4)."""
    places = (published, lambda: [_key_server(http, chk.signer.fingerprint, server)])
    for place in places:
        copies = [copy for copy in place() if copy]
        keys: dict[str, str] = {}         # the place's key for a main key's fingerprint, made once
        for copy in copies:
            got = gitsig.check_commit(repo, chk.commit, [copy])
            fpr = got.signer.fingerprint.upper() if got.status != "nokey" and got.signer else ""
            if fpr and fpr not in keys:
                parts = gitsig.gpg_keys_of({fpr}, copies).get(fpr)
                keys[fpr] = gitsig.gpg_key_of(fpr, [], parts) if parts else ""
            key = keys.get(fpr, "")
            if key:
                got = gitsig.check_commit(repo, chk.commit, [key])
                if got.status != "nokey" and got.signer:
                    got.signer.key = key
                    if asked is not None and place is places[1]:
                        asked.add(fpr)
                    return got
    return chk


def with_key_server(http: Http, fingerprint: str, key: str, server: KeyServer | None = None) -> str:
    """An OpenPGP key with what keys.openpgp.org has of that same key taken in (R10.7.4): "" when that changes
    nothing, which is also when the key server can't be reached or has no copy. For the signers of the commits a
    Trust is added or imported at: whoever adds it then checks those commits again with the key returned, and
    adds no Trust at a commit whose key was revoked there. Neither asked: a new follower took the history's word
    for a key, and whoever can push chooses that history, so a change signed with a key revoked at the key
    server alone was applied, and stayed applied while nothing more was pushed (#881's review, D3-1)."""
    copy = _key_server(http, fingerprint, server)
    taken = gitsig.taken_in(key, fingerprint, [copy]) if copy else ""
    return taken if taken != key else ""


def preview_trust(http: Http, url: str, root: str | None = None) -> Preview:
    """What adding the Trust at `url` would accept, or why it can't be added (`error`). Whatever goes
    wrong is the preview's error: the thread behind Add trust has nobody to pass one on to, and an
    error that wasn't git's (a program that couldn't be started, a folder that couldn't be made) left
    the dialog without an answer (#839's review, B1-2), as one Trust's ended a whole Sync (CR1 #229)."""
    try:
        return _preview_trust(http, url)
    except Exception as e:       # noqa: BLE001 — see above; Cancelled is no Exception
        log.exception("trust %s: its preview couldn't be finished", url)
        return Preview(url, "", "", "", "", error=f"This Trust couldn't be read: {one_line(str(e)) or type(e).__name__}.")


def drop_preview(p: Preview | None) -> None:
    """Remove the folder a preview's Check made in the temp place, with the clone in it: for a preview that isn't
    added (another Check takes its place, Add trust closes, AppKata quits), and for the one `add_trust` has taken
    the clone out of. Nothing for a preview that has none: one with an `error`, or one dropped already."""
    if p is not None and p.temp_dir:
        remove_tree(p.temp_dir)         # a clone's objects are read-only (platform.remove_tree)
        p.temp_dir = p.repo_dir = ""


def _preview_trust(http: Http, url: str) -> Preview:
    """The Check, in a folder of its own in the temp place. That folder is kept for a preview that can be added,
    as its `temp_dir`, and for no other: a refusal, an error and anything raised (a Cancelled too) remove it
    here, with the clone it holds.

    Nothing removed it. Each Check that wasn't added left its clone in the temp place, on Windows a folder that
    nothing empties, and each one that was added left the empty folder; and the Check's clone is whole since it
    is the one git that may ask (R1.3), so a refused Trust left the repository's history there (#1057's review,
    P2-1). The class is "a folder made in the temp place with no owner": this one's owner is the preview, and
    whoever holds a preview drops it (`drop_preview`)."""
    try:
        loc = gitsig.locate(url)
    except gitsig.AddressError as e:     # no address a Trust can have (R7.6.1; CR1 #228): each fault a line under the
        return Preview(url, "", "", "", "", error=e.said(wording.ADDRESS), faults=e.faults)         # dialog's field, whose label is beside it
    dest = tempfile.mkdtemp(prefix="appkata-trust-")
    p = None
    try:
        p = _check_trust(http, url, loc, dest)
        return p
    finally:
        if p is None or p.error:
            remove_tree(dest)
            if p is not None:
                p.repo_dir = ""
        else:
            p.temp_dir = dest


def _check_trust(http: Http, url: str, loc: gitsig.Location, dest: str) -> Preview:
    """What the Trust at `loc` would be added with, read from a clone made in `dest` (`_preview_trust`, whose
    folder that is)."""
    try:
        tip = gitsig.fetch(loc, os.path.join(dest, "repo"), user_waits=True)      # Add trust's Check: the user started it and waits (R1.3)
        repo = os.path.join(dest, "repo")
        path = gitsig.find_file(repo, tip)
        # Each file the Trust is made of, its AppKata.md and each key file, with its owner: the commit that last
        # changed it (R10.7, R10.7.3). A folder over a limit is read not at all, and no Trust is added with it.
        owned = gitsig.Owned(repo, tip, path)
        content = gitsig.show(repo, tip, path)
        tf = trustfile.parse(content)
        p = Preview(url, trust_name(url, content), path, "", "", apps=len(tf.rows), warnings=tf.warnings, repo_dir=repo,
                    start=owned.start())
        asked: set[str] = set()                   # the OpenPGP signers whose key was found at the key server
        server = KeyServer()                      # this preview's: after one request without an answer no more are made
        found: dict[str, str] = {}                # the keys looked for and found, in the folder or at the key server
        renewed: dict[str, str] = {}              # and the ones asked about because the folder's copy is past its date
        checks: dict[str, gitsig.Check] = {}

        def verify(commit: str) -> gitsig.Check:
            """A commit's check, with its OpenPGP key looked for where a Trust publishes keys (R10.7.1)."""
            if commit in checks:
                return checks[commit]
            chk = gitsig.check_commit(repo, commit)
            if chk.status == "nokey" and chk.signer and found:
                # A key found for an earlier one of these commits is tried before it is looked for again: two
                # commits by one key that the folder lacks were two requests to the key server for that key,
                # where R10.7.4 has one (#881's review, B4-1).
                got = gitsig.check_commit(repo, commit, list(found.values()))
                if got.status != "nokey" and got.signer and found.get(gitsig.same_key("gpg", got.signer.fingerprint)):
                    got.signer.key = found[gitsig.same_key("gpg", got.signer.fingerprint)]
                    chk = got
            if chk.status == "nokey" and chk.signer:
                # in the folder as the tip has it: what the Trust would be added with
                chk = _find_signer(http, repo, chk, lambda: gitsig.repo_gpg_keys(repo, tip), server, asked)
                if chk.status != "nokey" and chk.signer and chk.signer.key:
                    found[gitsig.same_key("gpg", chk.signer.fingerprint)] = chk.signer.key
            if chk.status == "bad" and chk.reason == gitsig.EXPIRED and chk.signer and chk.signer.kind == "gpg" and chk.signer.key:
                # The folder's copy of the key is past its date, and the key server may have its new one (R10.7.4):
                # it is asked now, as that key's one request, and the commit checked again. It was asked only once
                # every commit had verified, so a Trust whose owner gave the new date to the key server alone was
                # followed by everyone who had added it, and could be added by no one new (#881's review, D4-1).
                fpr = gitsig.same_key("gpg", chk.signer.fingerprint)
                if fpr not in renewed and fpr not in asked:
                    renewed[fpr] = with_key_server(http, chk.signer.fingerprint, chk.signer.key, server)
                    asked.add(fpr)
                if renewed.get(fpr):
                    # what the key server gave is a key found, too: a later commit signed with a subkey that only
                    # this copy has is tried with it before the subkey is looked for, which was a second request
                    # for the one key, in one order of the two commits (#881's review, B5-1)
                    found[fpr] = renewed[fpr]
                    chk = gitsig.check_commit(repo, commit, [renewed[fpr]])
                    if chk.signer:
                        chk.signer.key = renewed[fpr]
            checks[commit] = chk
            return chk

        # Whether each file passes is a sync's question, asked as a sync asks it (`gitsig.first_waiting`, R10.7.5):
        # nobody is an Authority yet, so a signature only has to verify, and any signed commit is one that may vouch.
        # Who covers a file, of the commits that could, is R10.7.1's and decides only which signers are shown.
        owners = sorted({c for f in owned.files for c in owned.owners[f]}, key=owned.order.__getitem__, reverse=True)
        about: dict[str, str] = {}                # {covering commit: the first file it covers}
        signatures: dict[str, str] = {}
        unsigned: dict[str, gitsig.Check] = {}

        def read(commits: list[str]) -> None:
            signatures.update(gitsig.signatures(repo, [c for c in commits if c not in signatures]))

        def looked(commit: str) -> gitsig.Check:
            """A commit's check, its signature read before it is checked: one without a signature costs no check."""
            read([commit])
            return verify(commit) if signatures[commit] else unsigned.setdefault(commit, gitsig.Check(commit, "unsigned"))

        def verifies(chk: gitsig.Check) -> bool:
            return chk.status == "good" and chk.signer is not None

        def is_signed(commit: str, among: list[str]) -> bool:
            read(among)
            return bool(signatures[commit])

        def where(commit: str, f: str = "") -> str:
            """A commit as a refusal names it, with the file it is about (R10.7.1), as a sync's row does (R10.8): `f`,
            or for a commit that covers files the one it owns, else the first it covers. A key that couldn't be
            found and a signature that didn't verify named the commit alone, of a Trust of up to 65 files
            (#945's review, U01-7)."""
            f = f or next((g for g in owned.files if commit in owned.owners[g]), about.get(commit, ""))
            if commit in owned.owners[f]:
                return f"{commit[:7]}, which last changed {f},"
            return f"{commit[:7]}, which is built on the last change of {f},"
        passed: dict[str, list[str]] = {}         # {file: the commits a sync's search passes it by, with whoever signed}
        covers: dict[str, list[str]] = {}         # {file: the commits that cover it, whose signers are shown}
        for f in owned.files:
            # Each owner of the file in turn, the farthest from the tip first (R10.7.3), and the first that doesn't
            # pass and that nothing vouches for ends it, as a sync's judging ends there: this is a sync's search,
            # the limit of VOUCH_TRIES signatures that don't verify included (decisions 23 and 30). Every
            # owner that no newer one covered was checked before the one refusal: lines that each make the same
            # change give a file an owner each, as many as whoever can push writes without a key, and each was a
            # check, or a request to the key server for a key that isn't there (#945's review, B4-5).
            read(owned.owners[f])
            by: dict[str, gitsig.Check] = {}
            tried: dict[str, tuple[gitsig.Check, int]] = {}
            failing = gitsig.first_waiting(owned, f, looked, verifies, is_signed, by, tried)
            if failing:
                owner = failing.commit
                left = 1 << owned.owners[f].index(owner)
                chk = verify(owner)
                over = next((c for c, (_, on) in tried.items() if on & left), "")
                if chk.status == "unsigned" and over:
                    # a signed commit is built on it, and its signature is what stands in the way: say that
                    owner, chk = over, verify(over)
                if chk.status == "unsigned":
                    p.error = (f"The commit that last changed {f} ({owner[:7]}) isn't signed, and no signed commit is built on it. "
                               "A Trust needs signed changes.")
                elif chk.status == "nokey":
                    p.error = (f"The OpenPGP key {gitsig_short(chk.signer.fingerprint if chk.signer else '')} that signed "
                               f"{where(owner, f)} couldn't be found ({_looked(server)}).")
                else:
                    p.error = f"The signature on {where(owner, f)} couldn't be verified: {chk.reason or chk.status}."
                return p
            # The file passes. Who is shown for it (R10.7.1): for each owner the newest signed owner, of any of the
            # files, that is built on it with the file as it stands and verifies, itself the last of those; where
            # there is none, the commit the search passed it by. Which owners each of the other files' owners is
            # built on is read from one pass a file (`Owned.built`: FWC-1), and the ones that don't verify are
            # VOUCH_TRIES at most for the file here too, counted by themselves: they are tried for what is shown,
            # and decide nothing. Counted with the search's, before it, 16 key files whose owners don't verify
            # used the file's count up under a signed tip, and the Trust was refused (U05-1).
            built = owned.built(f)
            mine = set(owned.owners[f])
            others = [c for c in owners if c not in mine and built.get(c, 0)]
            read(others)
            others = [c for c in others if signatures[c]]
            wrong: set[str] = set()
            passed[f], covers[f] = list(by), []
            for n, owner in enumerate(owned.owners[f]):
                shown = ""
                for c in others:
                    if len(wrong) >= gitsig.VOUCH_TRIES:
                        break
                    if built[c] >> n & 1 and c not in wrong:
                        if verifies(verify(c)):
                            shown = c
                            break
                        wrong.add(c)
                covers[f].append(shown or (owner if owner in by else next(c for c in by if built[c] >> n & 1)))
        # The signers shown become the Trust's Authorities, and a sync, or an import of the Trust's export, then
        # asks the same question with them alone: a commit that names none of their keys is passed over there. So
        # each file is asked about once more, with the signers shown as its Authorities, where it isn't covered by
        # the very commits the search passed it by; a file that wouldn't pass so is covered by those commits
        # instead, whose signers are then shown too. A newest signed owner under 16 signatures that name its
        # signer's key and don't verify covered an owner that the search passed by another commit, or by itself:
        # the Trust was added with signers that halted its first sync from nothing, an import (B6-4).
        kept: set[str] = set()
        while True:
            covering = sorted({c for f in owned.files for c in covers[f]}, key=owned.order.__getitem__)
            shown_keys = {gitsig.same_key(verify(c).signer.kind, verify(c).signer.fingerprint) for c in covering}
            openpgp = gitsig.openpgp_names((verify(c).signer.fingerprint, verify(c).signer.key) for c in covering if verify(c).signer.kind == "gpg")

            def theirs(chk: gitsig.Check) -> bool:
                return verifies(chk) and gitsig.same_key(chk.signer.kind, chk.signer.fingerprint) in shown_keys

            def names_theirs(commit: str, among: list[str]) -> bool:
                read(among)
                return gitsig.names_one_of(signatures[commit], shown_keys, openpgp)
            halting = [f for f in owned.files if f not in kept and not set(passed[f]) <= set(covers[f])
                       and gitsig.first_waiting(owned, f, looked, theirs, names_theirs, {}, {})]
            if not halting:
                break
            for f in halting:
                covers[f] = passed[f]
                kept.add(f)
        for f in owned.files:
            for c in covers[f]:
                about.setdefault(c, f)
        signers: dict[str, dict] = {}
        signed: dict[str, list[str]] = {}         # each signer's commits among them
        for commit in covering:
            chk = verify(commit)
            s = chk.signer
            signers[gitsig.same_key(s.kind, s.fingerprint)] = {
                "kind": s.kind, "fingerprint": s.fingerprint, "key": s.key, "name": s.name or chk.author,
                "email": s.email or chk.author_email, "commit": commit, "date": chk.date}
            signed.setdefault(gitsig.same_key(s.kind, s.fingerprint), []).append(commit)
        p.commit, p.date = covering[-1], verify(covering[-1]).date
        # What the tip's folder says of a signer's key beyond a copy of it: a revocation published by itself, or one
        # by the key's designated revoker (R10.7.4). The commit is checked again with the key as it then is.
        published = gitsig.repo_gpg_keys(repo, tip)
        mine = {fpr: s for fpr, s in signers.items() if s["kind"] == "gpg" and s["key"]}
        for fpr, key in gitsig.revocations_taken({fpr: s["key"] for fpr, s in mine.items()}, published).items():
            chk = gitsig.check_commit(repo, mine[fpr]["commit"], [key])
            if chk.status != "good":
                p.error = f"The signature on {where(chk.commit)} couldn't be verified: {chk.reason or chk.status}."
                return p
            mine[fpr]["key"] = key
        # and what keys.openpgp.org says of it, asked once for each signer's key that wasn't found there (R10.7.4):
        # the history is its pusher's to choose, and the key server's copy isn't. A server that can't be reached,
        # or has no copy, leaves the key as it was found
        for fpr, s in mine.items():
            if renewed.get(fpr):           # asked already: each of the key's commits is checked with what was taken in
                key = gitsig.taken_in(s["key"], s["fingerprint"], [renewed[fpr]])
            else:
                key = "" if s["fingerprint"].upper() in asked else with_key_server(http, s["fingerprint"], s["key"], server)
            for commit in signed[fpr] if key else []:
                chk = gitsig.check_commit(repo, commit, [key])
                if chk.status != "good":
                    p.error = f"The signature on {where(commit)} couldn't be verified: {chk.reason or chk.status}."
                    return p
            s["key"] = key or s["key"]
        p.signers = list(signers.values())
        return p
    except gitsig.KeysOverLimit as e:        # the folder as the tip has it (R10.7.1)
        return Preview(url, "", "", "", "", error=f"{e}.")
    except gitsig.GitError as e:
        return Preview(url, "", "", "", "", error=str(e))


def gitsig_short(fp: str) -> str:
    return fp[-16:] if len(fp) == 40 else fp


def add_trust(db: DB, p: Preview, root: str | None = None) -> int:
    """Create the Trust and its first Authorities (R7.6.2, R10.7.1)."""
    dest = trust_dir(p.url, root)
    remove_tree(dest)           # the clone a Trust of this address had: its objects are read-only (platform.remove_tree)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        shutil.move(p.repo_dir, dest)
    finally:
        drop_preview(p)         # the Check's folder, which the move emptied: the preview is used up, added or not
    start = p.start or p.commit
    content = gitsig.show(dest, start, p.path)
    tf = trustfile.parse(content)
    with db.tx():
        cur = db.x("""INSERT INTO trusts(url, name, path, verified_commit, verified_at, synced_at, warnings, added_at)
                      VALUES(?,?,?,?,?,?,?,?)""", (p.url, p.name, p.path, start, now(), now(), json.dumps(tf.warnings), now()))
        tid = cur.lastrowid
        for s in p.signers:
            db.x("""INSERT INTO authorities(trust_id, kind, fingerprint, key, name, email, first_commit, first_at,
                    last_commit, last_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                 (tid, s["kind"], s["fingerprint"], s["key"], s["name"], s["email"], s["commit"], s["date"], s["commit"], s["date"]))
        _store_reviews(db, tid, tf)
    return tid


def remove_clone(url: str, root: str | None = None) -> str:
    """Remove the clone of the Trust at `url` from the data folder, for a Trust that is removed (R7.5), with what
    a clone of it that was cut short left beside it (`gitsig.fetch`); the folder, when it couldn't be removed
    whole, for whoever removes the Trust to name. Only a Trust added at the same address again removed it, in
    `add_trust`: every other removed Trust's clone stayed in the data folder for good, and one that Add trust's
    Check made is the repository's whole history (#1057's review, P2-4)."""
    dest = trust_dir(url, root)
    remove_tree(dest + ".tmp")
    remove_tree(dest)           # its objects are read-only (platform.remove_tree)
    return dest if os.path.lexists(dest) else ""


def _store_reviews(db: DB, tid: int, tf: trustfile.TrustFile) -> None:
    db.x("DELETE FROM reviews WHERE trust_id=?", (tid,))
    for r in tf.rows:
        db.x("INSERT OR REPLACE INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
             (tid, r.url, r.app, r.source, json.dumps(r.tags), r.trust, r.rating, tf.sections.get(r.app, ""),
              json.dumps(tf.settings.get(r.app, {}))))


def own_trust(db: DB, path: str) -> int:
    """The user's own AppKata.md, always applied (R10.5.1)."""
    row = db.one("SELECT id FROM trusts WHERE own=1")
    if row:
        db.x("UPDATE trusts SET url=?, path=? WHERE id=?", ("file://" + path, path, row["id"]))
        return row["id"]
    return db.x("INSERT INTO trusts(url, name, path, own, added_at) VALUES(?,?,?,1,?)",
                ("file://" + path, "Your reviews", path, now())).lastrowid


def sync_own(db: DB, tid: int) -> None:
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    # by the review file's one reader (review.read), as the dialog, a save and Update URL's move read it: it was
    # read here with universal newlines, so the catalog and the dialog could disagree on which line is which
    # (pass 3 of #1096's review, P3-1)
    # A file that is there and can't be read (no permission, not UTF-8) gives no review, and says why where a
    # Trust's parse warnings are shown: it raised out of whatever had asked, a start among them (P3-13).
    try:
        content, unread = review.read(t["path"]), []
    except review.Unreadable as e:
        log.warning("the review file %s can't be read: %s", t["path"], e.strerror)
        content, unread = "", [f"The file can't be read: {e.strerror}."]
    tf = trustfile.parse(content) if content else trustfile.TrustFile()
    with db.tx():
        _store_reviews(db, tid, tf)
        db.x("UPDATE trusts SET synced_at=?, warnings=? WHERE id=?", (now(), json.dumps(tf.warnings if content else unread), tid))


def follow(http: Http, repo: str, tip: str, path: str, since: str, auths: list[gitsig.Authority],
           key_server: KeyServer, store=None) -> gitsig.Advance:
    """Judge a Trust's tip (`gitsig.judge`) with what is known outside the commits themselves: the key files
    that passed are read into the Authorities' keys, the key server is asked about an Authority's key before a
    change it signed passes, and a key a signature names that isn't at hand is looked for. A sync and an import
    both judge this way (R10.7, R11.2). `auths` is added to (a new signer whose key was found, pending) and
    its keys are brought up to date; `store(authority, key)` is called before an Authority's key changes."""
    def keep(a: gitsig.Authority, key: str) -> bool:
        if not key or key == a.key:
            return False
        if store:
            store(a, key)
        a.key = key
        return True

    def take(paths: list[str]) -> None:
        """What the Trust publishes of its Authorities' OpenPGP keys in the key files that passed, as the tip has
        them, added to their stored keys (R10.7.4). Each file is read once for all the Authorities, and each is
        given only its own key out of it. The key stored when the Authority was added was never read again:
        once its owner extended its expiry date every later commit was "signed by an expired key" for good, and
        a revocation was never seen (CR1 #241)."""
        gpg_auths = [a for a in auths if a.kind == "gpg" and a.key]
        if not gpg_auths:
            return
        published = gitsig.repo_gpg_keys(repo, tip, paths)
        own = gitsig.gpg_keys_of({a.fingerprint.upper() for a in gpg_auths}, published)
        for a in gpg_auths:
            if own.get(a.fingerprint.upper()):
                keep(a, gitsig.taken_in(a.key, a.fingerprint, [], own[a.fingerprint.upper()]))
        # and a revocation published by itself, or made by a key's designated revoker (R10.7.4)
        revoked = gitsig.revocations_taken({a.fingerprint.upper(): a.key for a in gpg_auths}, published)
        for a in gpg_auths:
            keep(a, revoked.get(a.fingerprint.upper(), ""))
    # the keys this sync has the key server's copy of, or asked it for in vain: an Authority's that `fresh` asked
    # for, and a key that was found there when it was looked for by the fingerprint a signature named, which
    # is a subkey's for whoever signs with one. That one was asked for again by its main key's fingerprint,
    # two requests in a sync for one key (#881's review, B3-2)
    asked: set[str] = set()

    def fresh(fingerprint: str) -> bool:
        """The key server's copy of an enabled OpenPGP Authority's key, taken into the stored one before the
        first change of this sync that the key signed passes (R10.7.4); True when the stored key changed.
        Asked once a sync for a key, and never for a key no new change is signed with. The repository was
        the only place a revocation was read from, in a history that whoever can push chooses: a force push
        that dropped the commit publishing it left the key good (#839's review, FWC-1). A key server that
        can't be reached, or has no copy, leaves the stored copy as it is."""
        a = next((a for a in auths if a.kind == "gpg" and a.key and a.enabled and not a.pending
                  and a.fingerprint.upper() == fingerprint.upper()), None)
        if a is None or a.fingerprint.upper() in asked:
            return False
        asked.add(a.fingerprint.upper())
        copy = _key_server(http, a.fingerprint, key_server)
        return bool(copy) and keep(a, gitsig.taken_in(a.key, a.fingerprint, [copy]))
    # The tip is judged again for as long as a key fetched for the commit it halted at may take it further:
    # - a signature whose key isn't at hand: the key is looked for (R10.7.1), in the key files that passed and
    #   then at the key server. An Authority's own key (one with a signing subkey its stored copy doesn't have)
    #   is stored, and the tip judged again; anybody else's makes its owner a new signer to approve, with that
    #   key, once the signature has been checked with it.
    # - an enabled Authority's key that has expired, with no newer copy in the repository: the key
    #   server's copy (R10.7.4).
    # A key that was found used to be checked once and then dropped: the stop stayed what it had
    # been without the key, and an Authority's found key was never stored (CR1 #288).
    tried: set[tuple[str, str]] = set()
    renewed: set[str] = set()                  # the keys past their date whose key server copy was asked for
    # the key files that passed, with the keys as they were at the start, and the checks each passed by
    passed: dict[tuple[str, str], list[gitsig.Check]] = {}
    while True:
        adv = gitsig.judge(repo, tip, path, since, auths, take, fresh, passed)
        s = adv.stopped
        if adv.renew and adv.renew not in renewed:
            # a commit that would vouch for the file is signed by an Authority's key that is past its date: the key
            # server's copy is asked for as it is for an owner such a key signed (R10.7.4), and the tip judged again
            renewed.add(adv.renew)
            if adv.renew.upper() not in asked and fresh(adv.renew):
                continue
        if not (s and s.signer and s.signer.kind == "gpg") or (s.status, s.commit) in tried:
            break
        tried.add((s.status, s.commit))
        if s.status == "nokey":
            # in the key files that passed, never in one nobody stands behind: then the key server
            signer = _find_signer(http, repo, s, lambda: gitsig.repo_gpg_keys(repo, tip, adv.passed), key_server, asked).signer
            if not signer.key:
                break
            a = next((a for a in auths if a.kind == "gpg" and a.fingerprint.upper() == signer.fingerprint.upper()), None)
            if a is None:
                auths.append(gitsig.Authority("gpg", signer.fingerprint, signer.key, enabled=False, pending=True))
            elif not keep(a, gitsig.taken_in(a.key, a.fingerprint, [signer.key])):
                break
        elif s.reason == gitsig.EXPIRED:
            a = next((a for a in auths if a.kind == "gpg" and a.key and a.enabled and not a.pending
                      and a.fingerprint.upper() == s.signer.fingerprint.upper()), None)
            # (once a sync: the key server's copy may be in the stored one already, taken before a change
            # the key signed while it was in its dates, `fresh`)
            if not (a and a.fingerprint.upper() not in asked and fresh(a.fingerprint)):
                break
        else:
            break
    return adv


def sync_trust(db: DB, http: Http, tid: int, root: str | None = None, key_server: KeyServer | None = None) -> None:
    """Fetch a Trust and apply its tip when each of its files passes (R10.7), else say why it halts (R10.8).
    `key_server` is the Sync's, shared by its Trusts; a Trust synced by itself (Trust signer) has its own."""
    key_server = KeyServer() if key_server is None else key_server
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    if t["own"]:
        return sync_own(db, tid)
    dest = trust_dir(t["url"], root)
    try:
        tip = gitsig.fetch(gitsig.locate(t["url"]), dest)      # the address it has is held to R7.6.1 like one typed today
        auths = authorities_for(db, tid)

        def store(a: gitsig.Authority, key: str) -> None:
            db.x("UPDATE authorities SET key=? WHERE trust_id=? AND fingerprint=?", (key, tid, a.fingerprint))
        adv = follow(http, dest, tip, t["path"], t["verified_commit"] or "", auths, key_server, store)
        problem, detail = adv.problem, ""
        if adv.problem == "keys":
            # the tip's keys folder is over a limit (R10.7.1): nothing of it is read, so no file can be judged
            detail = f"{adv.detail}. Nothing is applied while it is."
        elif adv.stopped:
            s = adv.stopped
            where = f"{s.commit[:7]}, which last changed {adv.file}"
            if adv.problem == "unknown-signer" and s.signer:
                if not db.one("SELECT 1 FROM authorities WHERE trust_id=? AND fingerprint=?", (tid, s.signer.fingerprint)):
                    audit.record(db, "sync", "authority", "found a new signer,", s.signer.email or s.signer.name or s.signer.fingerprint,
                                 t["url"], {"trust": t["name"], "key": s.signer.fingerprint, "changes": adv.waiting})
                key = next((a.key for a in auths if a.pending and a.kind == s.signer.kind
                            and gitsig.same_key(a.kind, a.fingerprint) == gitsig.same_key(s.signer.kind, s.signer.fingerprint)), "")
                # A pending signer's "Last signed" is the commit of theirs the Trust halts at (R10.8)
                db.x("""INSERT INTO authorities(trust_id, kind, fingerprint, key, name, email, enabled, pending, first_commit,
                        first_at, last_commit, last_at, pending_commits) VALUES(?,?,?,?,?,?,0,1,?,?,?,?,?)
                        ON CONFLICT(trust_id, fingerprint) DO UPDATE SET pending_commits=excluded.pending_commits,
                        last_commit=excluded.last_commit, last_at=excluded.last_at""",
                     (tid, s.signer.kind, s.signer.fingerprint, s.signer.key or key, s.signer.name or s.author,
                      s.signer.email or s.author_email, s.commit, s.date, s.commit, s.date, adv.waiting))
                detail = f"{s.signer.email or s.author_email} signed {where}"
            elif adv.problem == "no-key" and s.signer:
                detail = (f"The OpenPGP key {gitsig_short(s.signer.fingerprint)} that signed {where}, couldn't be found "
                          f"({_looked(key_server)}). Nothing newer is applied.")
            elif adv.problem == "unsigned" and adv.vouching:
                # A commit built on it names an Authority's key and doesn't verify: the row says which, and why, as
                # Add trust does. It said that no authority had signed a commit built on it, which gave whoever
                # signed one no word of what to mend (#945's review, U01-3; the owner's decision 16: B)
                v = adv.vouching
                detail = (f"{adv.file} was last changed by commit {s.commit[:7]} ({s.author}), which isn't signed, and commit "
                          f"{v.commit[:7]}, which is built on it and names an authority's key, has a signature that doesn't verify: "
                          f"{v.reason or 'bad signature'}. Nothing newer is applied.")
            elif adv.problem == "unsigned":
                detail = (f"{adv.file} was last changed by commit {s.commit[:7]} ({s.author}), which isn't signed, and no authority "
                          "has signed a commit built on it. Nothing newer is applied.")
            elif adv.problem == "disabled":
                detail = f"Commit {where}, is signed by a disabled authority. Nothing newer is applied."
            elif adv.problem == "bad":
                detail = f"Commit {where}: {s.reason or 'bad signature'}. Nothing newer is applied."
        elif adv.problem == "rewritten":
            detail = ("The history was rewritten (force-pushed): the version applied last is no longer part of it. "
                      "Remove this Trust and add it again to confirm its signers.")
        # An Authority's last signed commit is the newest change of theirs in a tip that is applied (R7.6.4, R10.8):
        # `adv.applied`, which has none when the Trust halts
        for chk in adv.applied:
            if chk.status == "good" and chk.signer:
                db.x("UPDATE authorities SET last_commit=?, last_at=? WHERE trust_id=? AND fingerprint=?",
                     (chk.commit, chk.date, tid, chk.signer.fingerprint))
        content = gitsig.show(dest, adv.verified, t["path"]) if adv.verified else ""
        tf = trustfile.parse(content)
        if adv.verified and adv.verified != t["verified_commit"]:
            audit.record(db, "sync", "trust", "applied signed changes from", t["name"], t["url"],
                         {"commit": adv.verified[:7], "apps": len(tf.rows)})
        if problem and problem != (t["problem"] or "") and problem != "unknown-signer":
            audit.record(db, "sync", "trust", "refused a change to", t["name"], t["url"], {"reason": problem, "detail": detail})
        log.info("trust %s: verified %s, problem %r", t["name"], (adv.verified or "")[:7], problem)
        with db.tx():
            _store_reviews(db, tid, tf)
            db.x("UPDATE trusts SET verified_commit=?, verified_at=?, synced_at=?, problem=?, problem_detail=?, warnings=? WHERE id=?",
                 (adv.verified, now() if adv.verified != t["verified_commit"] else t["verified_at"], now(),
                  problem, detail, json.dumps(tf.warnings), tid))
    except gitsig.GitError as e:
        log.warning("trust %s: %s", t["name"], e)
        db.x("UPDATE trusts SET synced_at=?, problem='unreachable', problem_detail=? WHERE id=?", (now(), str(e), tid))
    except Exception as e:       # noqa: BLE001 — anything else is this Trust's problem too, shown on its row: what
        # it had applied is kept, and whoever asked (a Sync with Trusts and apps still to do, the
        # thread behind Trust signer) goes on. One Trust's error ended the whole Sync (CR1 #229).
        log.exception("trust %s: its sync couldn't be finished", t["name"])
        db.x("UPDATE trusts SET synced_at=?, problem='unreachable', problem_detail=? WHERE id=?",
             (now(), f"This Trust couldn't be synced: {one_line(str(e)) or type(e).__name__}", tid))


def authorities_for(db: DB, tid: int) -> list[gitsig.Authority]:
    return [gitsig.Authority(a["kind"], a["fingerprint"], a["key"] or "", bool(a["enabled"]), bool(a["pending"]))
            for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))]


def ensure_assets(db: DB, http: Http, url: str, version: str) -> dict | None:
    """A release's files, fetched now if the last sync didn't (the GitHub fallback only reads the
    newest few releases' files). Returns the release dict, or raises the forge's SourceError: what
    is stored stays as it was."""
    row = db.one("SELECT releases, forge FROM apps WHERE url=?", (url,))
    if not row:
        return None
    rels = json.loads(row["releases"] or "[]")
    rel = next((r for r in rels if r["version"] == version), None)
    if not rel or rel.get("assets"):
        return rel
    repo = urls.parse(url)
    f = forges.forge_for(http, repo, row["forge"] or None)
    if isinstance(f, forges.GitHub):
        # the API's list, and github.com's own page of the release for github.com alone, when its
        # API's limit is used up. Any failure of the API used to end at that page, whichever host
        # the Source is on: a GitHub Enterprise's release got the files, and the digests, of
        # whatever project has its path on github.com (CR1 #265). An error is the caller's to show.
        assets = f.release_assets(rel["tag"])
    else:
        match = next((r for r in f.releases() if r.tag == rel["tag"]), None)
        assets = match.assets if match else []
    rel["assets"] = [{"name": a.name, "url": a.url, "size": a.size, "digest": a.digest, "content_type": a.content_type}
                     for a in assets]
    db.x("UPDATE apps SET releases=? WHERE url=?", (json.dumps(rels), url))
    return rel


def trust_signer(db: DB, tid: int, fingerprint: str) -> None:
    """Accept a pending signer as an Authority (R7.6.6)."""
    db.x("UPDATE authorities SET pending=0, enabled=1, pending_commits=0 WHERE trust_id=? AND fingerprint=?", (tid, fingerprint))


# ---------------------------------------------------------------- everything
@dataclass
class Progress:
    done: int = 0
    total: int = 0
    current: str = ""
    cancelled: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


def catalog_urls(db: DB) -> list[str]:
    srcs = [r["url"] for r in db.all("SELECT url FROM sources")]
    trust_listed = [r["url"] for r in db.all("""SELECT DISTINCT r.url FROM reviews r JOIN trusts t ON t.id=r.trust_id
                                                 WHERE t.enabled=1""")]
    return list(dict.fromkeys(srcs + trust_listed))


def sync_all(db: DB, http: Http, progress: Progress | None = None, root: str | None = None, workers: int = 4,
             on_item=None) -> None:
    """Trusts first (they add Catalog apps), then every app, four hosts at a time (R9.2.1), then the
    package channels. Cancel stops the requests of each step where they are (R9.2.1): a Trust's key
    lookup, an app's sync, a link check (the review's pass 1, P1-B5: it reached only the apps)."""
    progress = progress or Progress()
    trusts = [t["id"] for t in db.all("SELECT id FROM trusts WHERE enabled=1")]
    progress.total = len(trusts)
    key_server = KeyServer()          # this Sync's: once it gave no answer, no Trust after asks it (R10.7.4)
    for tid in trusts:
        if progress.cancelled:
            return
        progress.current = db.one("SELECT name FROM trusts WHERE id=?", (tid,))["name"]
        try:
            # a Trust whose sync it stops keeps what the last Sync stored: nothing of it is stored
            # before its key lookup, the one request Http makes for it
            with http.stopping(lambda: progress.cancelled):
                sync_trust(db, http, tid, root, key_server)
        except Cancelled:
            return
        except Exception:        # noqa: BLE001 — sync_trust puts a Trust's error on its row; this is what it
            # couldn't (a database that can't be written). The Trusts after it and the apps are still synced
            log.exception("trust %s: its sync couldn't be finished", progress.current)
        progress.done += 1
        on_item and on_item()
    apps = catalog_urls(db)
    progress.total += len(apps)

    def one(url: str):
        if progress.cancelled:
            return
        progress.current = url.split("/", 3)[-1]
        try:
            # Cancel stops this app's requests where they are, an answer still being read too
            # (CR1 #296): the app keeps what the last Sync stored, and isn't counted as done
            with http.stopping(lambda: progress.cancelled):
                sync_app(db, http, url, root)
        except Cancelled:
            return
        except Exception:        # noqa: BLE001 — sync_app puts an app's error on its row; this is what
            # it couldn't: an address nothing can parse, a database that can't be written. The apps
            # after it are still synced, and the Sync ends as one does (CR1 #269)
            log.exception("%s: its sync couldn't be finished", url)
        with progress.lock:
            progress.done += 1
        on_item and on_item()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, apps))
    if not progress.cancelled:
        try:
            with http.stopping(lambda: progress.cancelled):
                sync_channels(db, http, progress)
        except Cancelled:
            pass
    db.put("last_sync", now())


# ---------------------------------------------------------------- package channels (R16)
def sync_channels(db: DB, http: Http, progress: Progress | None = None) -> None:
    """Every sync: who updates what (R16.5.2), channel installs still there or changed elsewhere
    (R16.4.1, R16.5.4), pending updates (R16.5.5) and the link checks (R16.1.5). Skipped off Linux and
    inside a Flatpak sandbox (R16.10). Never fails the sync. The Sync's Cancel (`progress`) stops it
    between its steps and between two apps' link checks; sync_all stops a request under way."""
    if not channels.enabled():
        return
    from . import autoupdate
    try:
        det = autoupdate.detect()
        db.put("autoupdate", det.as_dict())
    except Exception:
        log.exception("couldn't read the system's update settings")
    for step, args in ((track_channel_installs, ()), (check_links, (progress,))):
        if progress and progress.cancelled:
            return
        try:
            step(db, http, *args)
        except Exception:
            log.exception("channels: %s failed", step.__name__)


def track_channel_installs(db: DB, http: Http | None = None) -> None:
    """R16.4.1, R16.5.4, R16.5.5, R16.5.6, R16.6.3.

    A copy that was changed outside AppKata is another copy: what checked it is asked again
    (install.channel_verdict, R16.3.6), of the remote a Flatpak now comes from. Its record kept
    the verdict of the copy that was there before, so a distribution's package that a vendor's
    .deb of the same name was put over with `dpkg -i` still read Verified, "Signed by Ubuntu"
    (CR1.6-33). Only then: a copy that didn't change keeps the verdict of its own install, though
    its repository offers a newer version by now and no longer the installed one."""
    from . import autoupdate, flatpak, install, pkgbackend
    rows = [r for r in db.all("SELECT * FROM installs") if json.loads(r["record"] or "{}").get("channel")]
    if not rows:
        return
    # "Not there" is an answer only of a listing that worked (CR1.2-10). A `flatpak list` that
    # failed, a flatpak that isn't on this run's PATH, and a dpkg-query or rpm that failed were
    # each read as nothing being installed: one Sync then deleted every tracked install of that
    # kind and wrote an Audit line for each, which can't be taken back (R13). A copy that
    # couldn't be asked about is left as it is until a Sync that can ask.
    has_fp = flatpak.available()
    # Each installation's copies apart, the user's and the system's (index 0 and 1): a record is
    # held against the copy in its own installation. The two were merged by app ID, the user's copy
    # first, so with an app in both, a record adopted from the system's installation was compared
    # with the user's copy: "updated outside AppKata" for an update of the other copy, its version,
    # commit and remote taken over, its own removal unseen while the other was there, and the
    # other's pending update shown as its own (CR1.6-39).
    listings = [flatpak.listed(system) if has_fp else None for system in (False, True)]
    if None in listings and any(json.loads(r["record"]).get("channel") == "flatpak" for r in rows):
        log.warning("channels: flatpak couldn't list what is installed; its installs are kept as they were")
    fp_updates = [flatpak.updates(system) if listings[system] else {} for system in (False, True)]
    fp_history = None
    mgr = channels.manager()
    pkgs = [json.loads(r["record"])["package"] for r in rows if json.loads(r["record"]).get("channel") == "package"]
    pending = pkgbackend.pending_updates(pkgs, mgr) if pkgs and mgr else {}
    held = set()
    if pkgs and mgr == "apt":
        held = set(autoupdate._out(["apt-mark", "showhold"]).split())
    det = autoupdate.Detection.from_dict(db.get("autoupdate", {}) or {})
    for r in rows:
        rec = json.loads(r["record"])
        url, name = r["url"], r["name"]
        if rec["channel"] == "flatpak":
            system = rec.get("installation") == "system"
            if listings[system] is None:
                continue                   # its installation couldn't be listed
            i = listings[system].get(rec["flatpak"])
            if i is None:
                db.x("DELETE FROM installs WHERE url=?", (url,))
                audit.record(db, "system", "app", "was removed outside AppKata", name, url, {"flatpak": rec["flatpak"]})
                continue
            cur, known = i.commit, rec.get("commit", "")       # `flatpak list` shows a shortened commit
            if cur and known and not (known.startswith(cur) or cur.startswith(known)):
                if fp_history is None:
                    fp_history = flatpak.history()
                # `flatpak history` names each change's installation, "user" or "system": the other
                # copy's updater isn't this one's
                ch = next((c for c in reversed(fp_history) if c.app_id == rec["flatpak"] and "update" in c.change
                           and not (c.installation == "user" if system else c.installation.startswith("system"))), None)
                who = flatpak.tool_name(ch.tool) if ch else ""
                _changed_elsewhere(db, r, rec, i.version, channels.project_version("flatpak", i.version), who,
                                   ch.time if ch else "", det, "flatpak")
                # The whole commit, as an install or an update by AppKata records it. `flatpak list`
                # shows its first 12 digits, and those were kept: a reviewer's commit (R10.3.4) is
                # compared whole, so after an update made elsewhere App Detail could never say
                # "Same file as … reviewed" (CR1.6-31).
                whole = flatpak.info(rec["flatpak"], system).get("commit", "")
                rec["commit"] = whole if whole.startswith(i.commit) else i.commit
                rec["remote"] = i.origin
                rec.update(install.channel_verdict(rec))
            up = fp_updates[system].get(rec["flatpak"])
            if up:
                # asked of the copy's own installation: the user's doesn't have the remote of a copy
                # installed for all users, so "Asks for more" could never show for one (CR1.6-11)
                remote = rec.get("remote") or flatpak.FLATHUB
                # The pending build is the one of the copy's own branch, as `flatpak list` gives
                # it, and so are its permissions and its date. Both were asked for by the app's ID
                # alone, which is the remote's default branch, or nothing where the remote has two
                # branches of the app and no default (pr-review of #779, P1-5).
                new_perms = flatpak.permissions(flatpak.metadata(rec["flatpak"], remote, system=system, branch=i.branch))
                # When the pending build was made: minimum age counts from it (R16.5.7), and
                # `remote-ls --updates` doesn't say. No date was ever read, so a build published
                # today was offered today whatever the setting (CR1.7-31). Asked once for each
                # build; a date that couldn't be read is asked for again at the next sync, and
                # until one is read the hold counts from the sync that first saw the build
                # (`seen`): with no date at all it never ended.
                was = rec.get("pending") or {}
                same = bool(up.get("commit")) and was.get("commit") == up["commit"]
                date = was.get("date", "") if same else ""
                date = date or flatpak.build_date(flatpak.remote_info(rec["flatpak"], remote, system, i.branch))
                rec["pending"] = {"version": up.get("version", ""), "commit": up.get("commit", ""), "date": date,
                                  "seen": was.get("seen") if same and was.get("seen") else now(),
                                  "addedPerms": flatpak.added_permissions(rec.get("perms") or [], new_perms) if new_perms else []}
            else:
                rec.pop("pending", None)
        else:
            ver = pkgbackend.query_installed(rec["package"], rec.get("manager"))
            if ver is None:
                log.warning("channels: couldn't ask whether %s is still installed; its install is kept as it was", rec["package"])
                continue
            if not ver:
                db.x("DELETE FROM installs WHERE url=?", (url,))
                audit.record(db, "system", "app", "was removed outside AppKata", name, url, {"package": rec["package"]})
                continue
            if rec.get("pkgVersion") and ver != rec["pkgVersion"]:
                who, when = autoupdate.last_change(rec.get("manager", ""), rec["package"], ver)
                _changed_elsewhere(db, r, rec, ver, channels.project_version(rec.get("manager", ""), ver), who, when,
                                   det, "package")
                rec["pkgVersion"] = ver
                rec.update(install.channel_verdict(rec))
            if rec["package"] in pending:
                rec["pending"] = {"version": pending[rec["package"]],
                                  "projectVersion": channels.project_version(rec.get("manager", ""), pending[rec["package"]])}
            else:
                rec.pop("pending", None)
            rec["held"] = rec["package"] in held
        db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), url))


def _changed_elsewhere(db: DB, row: dict, rec: dict, raw: str, version: str, who: str, when: str, det, kind: str) -> None:
    """A version AppKata didn't install (R16.5.4)."""
    audit.record(db, "system", "app", "was updated outside AppKata", row["name"], row["url"],
                 {"version": raw, **({"by": who} if who else {})})
    rec["updatedBy"], rec["updatedAt"] = who, when
    state, _ = channels.update_state(rec, det)
    person = not who or who.endswith("(apt)") or who in ("dnf", "flatpak", "AppKata")
    if state == "not-updated" and not person:
        rec["updates"] = "system"          # something updates it after all
    db.x("UPDATE installs SET version=? WHERE url=?", (version or raw, row["url"]))


def check_links(db: DB, http: Http, progress: Progress | None = None) -> None:
    """The link checks, each when its answer can change (R16.1.5). A Sync's Cancel (`progress`)
    stops them before the next app's."""
    from . import appstream, flatpak, pkgbackend
    try:
        cat = appstream.load_cached()
    except OSError:
        cat = None
    mgr = channels.manager()
    has_fp = flatpak.available()
    for url in catalog_urls(db):
        if progress and progress.cancelled:
            return
        found = channels.links(db, url, cat, mgr)
        meta = db.one("SELECT appstream_id FROM app_meta WHERE url=?", (url,)) or {}
        fl, pk = found.get("flatpak"), found.get("package")
        if fl and channels.checkable("flatpak", fl.remote):      # Flathub's checks, for a link on Flathub alone (R16.1.4; CR1.6-8)
            where = flatpak.remote_scope(fl.remote) if has_fp else None     # the installation that has the remote
            commit = flatpak.remote_info(fl.value, fl.remote, where).get("commit", "") if where is not None else ""
            try:
                channels.check_flatpak(db, http, url, fl.value, commit, meta.get("appstream_id", ""))
            except Exception:
                log.exception("checking %s's Flatpak", url)
        if pk:
            try:
                channels.check_package(db, http, url, pk.value, pkgbackend.package_version_available(pk.value, mgr), cat, mgr)
            except Exception:
                log.exception("checking %s's package", url)
