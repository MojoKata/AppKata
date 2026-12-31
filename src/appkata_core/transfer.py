"""Import and export (R11.2): Sources, Trusts with their Authorities, and settings, as
JSON. Tokens are never exported. A plain text list of URLs can be imported as Sources."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile

from . import assets, gitsig, settings, sync, trustfile, urls, wording
from .db import DB, now
from .http import Http
from .install import one_line
from .platform import remove_tree

log = logging.getLogger("appkata.transfer")

FORMAT = "appkata-export"
VERSION = 1
# The settings that are this computer's own, neither exported nor taken from a file: the table's sort of them
# (`settings.TABLE`), which has why each is. It was a list of this module's own, of two.
SKIP_PREFS = settings.OWN


def export(db: DB, prefs: dict) -> dict:
    trusts = []
    for t in db.all("SELECT * FROM trusts WHERE own=0 ORDER BY id"):
        # (no file is named: an import looks for it, as Add trust does, R7.6.2)
        trusts.append({"url": t["url"], "name": t["name"], "enabled": bool(t["enabled"]), "score": t["score"] or 3,
                       "authorities": [{k: a[k] for k in ("kind", "fingerprint", "key", "name", "email")} | {"enabled": bool(a["enabled"])}
                                       for a in db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=0", (t["id"],))]})
    return {"format": FORMAT, "version": VERSION, "exported": now(),
            "sources": [{"url": s["url"], "input_url": s["input_url"], "settings": json.loads(s["settings"] or "{}")}
                        for s in db.all("SELECT * FROM sources ORDER BY added_at, url")],
            "app_settings": [{k: r[k] for k in ("url", "pinned", "min_age")} for r in db.all("SELECT * FROM app_settings")],
            "trusts": trusts,
            "settings": {k: v for k, v in prefs.items() if k in settings.PORTABLE}}


def settings_of(data: dict) -> tuple[dict, list[str]]:
    """The settings an import takes from the file, each as it is stored, and the problems of the ones it doesn't
    (`settings.from_file`), each as the import returns a problem (`_said`)."""
    taken, problems = settings.from_file(data.get("settings"))
    return taken, [_said(problem) for problem in problems]


def write(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def read(path: str) -> dict:
    """An export file, or a plain list of URLs (one per line; # comments)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("format") == FORMAT:
            return data
        raise ValueError("not an AppKata export")
    except ValueError:
        lines = [l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        good = [l for l in lines if urls.try_normalize(l)]
        if not good:
            raise ValueError("neither an AppKata export nor a list of repository URLs") from None
        return {"format": FORMAT, "version": VERSION, "sources": [{"url": l} for l in good], "trusts": [], "settings": {}}


def apply(db: DB, http: Http, data: dict, root: str | None = None) -> dict:
    """Add what's new; existing Sources and Trusts are left as they are. Returns counts and problems.

    The file may be someone else's, so whatever one entry of it raises is that entry's problem (`_couldnt`), and
    the file's other entries are still imported, as a Sync goes on after one Trust's error (`sync.sync_trust`)
    and Add trust answers with one (`sync.preview_trust`). Only a Trust's GitError was taken so: an entry that is
    no Trust's, one without its address, an Authority without its fingerprint, a disk that is full at the fetch
    each ended the import where it stood, with nothing to show for the entries before it (CR1 #948; a port of
    thousands of digits was one more, #945's review, U01-1). And then only a Trust's: a Source that is a
    string, a pin without its url, and a list of the file that is no list still ended it (#945's review, U05-3
    and F3-2; the owner's decision 31: A). Cancelled is no Exception, and still ends it.

    Each problem is returned as one line of bounded length (`_said`), whatever wrote it and whatever of the file
    it quotes: the App log gets a line for each."""
    out = {"sources": 0, "trusts": 0, "skipped": 0, "problems": []}
    for s in _entries(data, "sources", out):
        try:
            u = urls.try_normalize(s.get("url", ""))
            if not u:
                # (it wrote the url as it came after the words: `None` for no url, nothing for an empty one, and a
                # url's own line breaks: CR1 #955)
                out["problems"].append(f"{_named(s, 'a Source')}: not a repository URL")
                continue
            if db.one("SELECT 1 FROM sources WHERE url=?", (u,)):
                out["skipped"] += 1
                continue
            settings = s.get("settings")
            named = _named({"url": u}, "a Source")          # by its address as it is stored, which is as long as it came
            if settings is not None and not isinstance(settings, dict):
                # A Source's settings are an object, read as one wherever a Source is read. Text, a list or a number
                # was stored as it came, with nothing said, and the Sources list then failed on it
                # (#945's review, F3-1)
                out["problems"].append(f"{named}: its settings aren't an object; they're left out")
                settings = None
            db.x("INSERT INTO sources(url, input_url, settings, added_at) VALUES(?,?,?,?)",
                 (u, s.get("input_url") or s["url"], json.dumps(_valid_filters(settings or {}, named, out["problems"])), now()))
            out["sources"] += 1
        except Exception as e:       # noqa: BLE001 — see above
            _couldnt(out, "a Source", s, e)
    for r in _entries(data, "app_settings", out):
        try:
            if not isinstance(r["url"], str):
                raise TypeError("its url isn't text")
            db.x("INSERT OR IGNORE INTO app_settings(url, pinned, min_age) VALUES(?,?,?)", (r["url"], r.get("pinned"), r.get("min_age")))
        except Exception as e:       # noqa: BLE001
            _couldnt(out, "a pin", r, e)
    server = sync.KeyServer()            # the import's: a key server that gave no answer is asked nothing more (R10.7.4)
    for t in _entries(data, "trusts", out):
        try:
            err = _import_trust(db, http, t, root, server)
        except Exception as e:       # noqa: BLE001
            _couldnt(out, "a Trust", t, e)
            continue
        if err is None:              # there already
            out["skipped"] += 1
        elif err:
            out["problems"].append(f"{_named(t, 'a Trust')}: {err}")
        else:
            out["trusts"] += 1
    out["problems"] = [_said(problem) for problem in out["problems"]]
    return out


# The most characters of an entry's name or address a problem names it by (as `_couldnt` has of an error's text), and
# the most a whole problem has: room for the longest name and the longest of the refusals (an address with two or three
# faults; one with more is cut as any long problem is)
_NAME_MOST = 200
_PROBLEM_MOST = 700
# and the most of a signature's reason a Trust's problem quotes (`_import_trust`): with the commit and the words
# before it, less than the end a problem over its bound keeps
_REASON_MOST = 200


def _said(problem: str) -> str:
    """A problem of the import as it is returned: one line (`one_line`) of `_PROBLEM_MOST` characters at most.
    The file is someone else's, and so is the repository a Trust of it names, and a problem quotes them: a
    Source's url, a Trust's name, a file's name in the repository, what git said. Each place that
    writes a problem took care of what it quotes, or didn't: a Source's url was written as it came, a Trust's
    `path` (read then, and by nothing since #1057's review, P1-4) came back in "no <path> in the repository"
    with its line breaks and 10,000 characters, and
    `importFrom` writes each problem to the App log, where the file's own text then started a line (CR1 #955).
    So it is done here, once, for every problem there is.

    One over the bound keeps its start and its end, with `…` for its middle. A problem names its entry first, then
    quotes what it is about (a path, a file's name, git's line with the whole address in it), and says what is
    wrong last, with the commit: this kept the first 700 characters, so a long path left "the latest change of
    <path> (84511", the commit cut and "isn't signed by one of its authorities" gone, and git's line about a long
    address ended in the address (#965's review, P1-4). What is cut is what is quoted, which is in the middle.

    That holds where what is quoted last is short. A piece that is someone else's and comes last, a signature's
    reason, is bounded where the problem is written (`_import_trust`), so this cut finds the commit and the
    words before it in the end it keeps (P2-3)."""
    return _cut(one_line(problem), _PROBLEM_MOST)


def _cut(line: str, most: int) -> str:
    """`line` in `most` characters at most: as it is, or its start and its end with `…` for its middle."""
    if len(line) <= most:
        return line
    start = (most - 1) // 2
    return line[:start] + "…" + line[len(line) - (most - 1 - start):]


def _entries(data: dict, key: str, out: dict) -> list:
    """The entries the file has under `key`, none when it has no such list. A value that is no list is a problem of
    the import, and nothing of it is read: its parts are no entries, whatever they are."""
    entries = data.get(key)
    if entries is None or isinstance(entries, list):
        return entries or []
    out["problems"].append(f"the file's {key} aren't a list: none of them is read")
    return []


def _named(entry, what: str) -> str:
    """How a problem names an entry of the file: a Trust by its name, any entry by its address, each only where it
    is text that isn't empty, else as `what` ("a Trust", "a Source", "a pin"). Either was taken as it came: a
    name that is an object or a number was written out in Python's form (`{'x': 1}: ...`, `5: ...`), which
    says nothing of which entry it is, where the address beside it would (#945's review, G3-1). It is one line
    of the text, and its first `_NAME_MOST` characters: a name of 5,000 was a problem of 5,219, and left no room
    in a bounded one for what is wrong (CR1 #955)."""
    if isinstance(entry, dict):
        for key in ("name", "url") if what == "a Trust" else ("url",):
            if isinstance(entry.get(key), str) and one_line(entry[key]):
                return one_line(entry[key])[:_NAME_MOST]
    return what


def _couldnt(out: dict, what: str, entry, e: Exception) -> None:
    """One entry of the file raised: it is a problem of the import, with the traceback in the app log."""
    log.error("import: %s couldn't be read", what, exc_info=e)
    out["problems"].append(f"{_named(entry, what)}: it couldn't be read ({type(e).__name__}: {one_line(str(e))[:200]}); the app log has the details")


def _valid_filters(settings: dict, url: str, problems: list[str]) -> dict:
    """A Source's settings without the download filters that aren't valid RE2 syntax (R2.6.4), each
    one said in `problems`, which name the Source as `url`: the Source is added, and AppKata chooses its file where a filter was left
    out. The file may be someone else's, and a filter kept as it came stopped every reload, and every
    later start, once its Source had release files (CR1 #479). Every platform's filter is checked:
    what is kept here is exported again.

    A filter RE2 had no memory to read is kept as written, and said too: it may be as valid as it
    was where it was exported, and left out it was gone for good, for a state of this computer
    that a restart ends (PR #815's review, P2-3). Until then it chooses no file, and stops nothing."""
    def valid(pattern, platform="") -> bool:
        why = assets.filter_fault(pattern)
        if why:
            text = pattern if isinstance(pattern, str) else json.dumps(pattern)
            on = f" ({assets.shown(platform)})" if platform else ""
            if why == assets.NO_MEMORY:
                problems.append(f"{url}: the download filter{on} “{assets.shown(text)}” wasn't read ({why}); it's kept as written")
                return True
            problems.append(f"{url}: the download filter{on} “{assets.shown(text)}” isn't valid RE2 syntax ({why}); it's left out")
        return not why

    kept = dict(settings)
    if isinstance(kept.get("asset_filters"), dict):
        kept["asset_filters"] = {platform: pattern for platform, pattern in kept["asset_filters"].items() if valid(pattern, platform)}
    elif kept.get("asset_filters"):
        problems.append(f"{url}: the download filters aren't given for each platform; they're left out")
        kept["asset_filters"] = {}
    if not kept.get("asset_filters"):
        kept.pop("asset_filters", None)
    if "asset_filter" in kept and not valid(kept["asset_filter"]):
        del kept["asset_filter"]
    return kept


def _import_trust(db: DB, http: Http, t: dict, root: str | None, server: sync.KeyServer | None = None) -> str | None:
    """A Trust from an export keeps its Authorities: its tip is accepted when each of its files, its AppKata.md
    and each key file, passes with them as it would at a sync (R10.7, R11.2; `sync.follow`). The key server is
    asked about each OpenPGP Authority that signed a change of it (R10.7.4). Returns "" for a Trust that was
    added, why it wasn't, or None for one that is there already, which is left as it is.

    The Trust's address is the entry's as it was read (`locate`), and that one is what is looked for among the
    Trusts, what names the clone's folder, and what is stored. An address is read without the white space at its
    ends, and the entry's text was kept as written for those three: `https://…/reviews.git` with a line break
    after it was a second Trust beside the same repository added by Add trust, with a clone of its own, shown and
    exported with the line break (#1057's review, P1-5)."""
    try:
        loc = gitsig.locate(t["url"])     # the file may be someone else's: its URL is refused like a typed one (CR1 #228)
    except gitsig.AddressError as e:      # (each fault it has, in the problem's one line)
        return "; ".join(e.said(wording.TRUST_ADDRESS).split("\n"))
    url = loc.clone_url
    if db.one("SELECT 1 FROM trusts WHERE url=?", (url,)):
        return None
    # An Authority's fingerprint is stored as every other place writes it: an OpenPGP one in capitals, as gpg gives
    # it (`gitsig.same_key`). An export that wrote it in small letters is the same key (CR1 #876) and was stored as
    # written, the one row made from text someone else wrote: a sync's "Last signed" update, by gpg's fingerprint,
    # then matched no row, and the value stayed at the import's commit (#881's review, B4-4).
    auths = [{**a, "fingerprint": gitsig.same_key(a["kind"], a["fingerprint"])} for a in t.get("authorities") or []]
    # One key is one Authority. A file that names a key twice says two things of it (enabled and not, say), and
    # was two rows where the two were an OpenPGP key in capitals and in small letters, and the database's error,
    # which ended the whole import, where they were written alike.
    if len({a["fingerprint"] for a in auths}) != len(auths):            # (the table's rule: a Trust's fingerprints differ)
        return "its authorities name one key twice"
    dest = tempfile.mkdtemp(prefix="appkata-import-")
    final, added = "", False
    try:
        tip = gitsig.fetch(loc, os.path.join(dest, "repo"))
        repo = os.path.join(dest, "repo")
        path = gitsig.find_file(repo, tip)       # looked for, as Add trust looks for it (R7.6.2): an entry names no file
        # The Authorities are the file's, and so are their keys: the tip is judged with them as a sync judges it,
        # the key files first, whose published copies bring each key up to date (R10.7.4). Over a limit nothing
        # of the folder is read, and the Trust isn't added.
        judged = [gitsig.Authority(a["kind"], a["fingerprint"], a.get("key") or "", bool(a.get("enabled", True))) for a in auths]
        adv = sync.follow(http, repo, tip, path, "", judged, server if server is not None else sync.KeyServer())
        if adv.problem == "keys":
            return adv.detail
        if adv.problem:
            change = f"the latest change of {adv.file or path} ({(adv.stopped.commit if adv.stopped else tip)[:7]})"
            if adv.problem == "bad" and adv.stopped and adv.stopped.signer and adv.stopped.reason:
                # The reason quoted the signature, whose writer is whoever pushed the commit: an SSH signature's key
                # type, hash and namespace, of any length ("unsupported key type <400 characters>"). It was written
                # whole, last, where the bound of a problem (`_said`) keeps 350 characters: of a long one those were
                # the key type alone, without the commit or a word of what is wrong (#965's review, P2-3). An SSH
                # signature's reason has since quoted nothing of it, where the reason is made (sshsig, CR1 #971
                # and #1025's P1-11), for Add trust's message and a sync's detail too; this bound stays for a
                # reason from anywhere else.
                return f"the signature on {change} couldn't be verified: {_cut(one_line(adv.stopped.reason), _REASON_MOST)}"
            return f"{change} isn't signed by one of its authorities"
        for a, with_key in zip(auths, judged):
            if with_key.key:
                a["key"] = with_key.key
        commit = adv.verified
        # each Authority's last change among those the tip passed by, with its date
        last_signed = {gitsig.same_key(chk.signer.kind, chk.signer.fingerprint): (chk.commit, chk.date) for chk in adv.applied}
        tf = trustfile.parse(gitsig.show(repo, commit, path))
        final = sync.trust_dir(url, root)
        remove_tree(final)      # the clone a Trust of this address had: its objects are read-only (platform.remove_tree)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        shutil.move(repo, final)
        with db.tx():
            tid = db.x("""INSERT INTO trusts(url, name, path, enabled, verified_commit, verified_at, synced_at, warnings, added_at)
                          VALUES(?,?,?,?,?,?,?,?,?)""", (url, t.get("name") or sync.trust_name(url, ""), path,
                                                       int(t.get("enabled", True)), commit, now(), now(), json.dumps(tf.warnings),
                                                       now())).lastrowid
            db.x("UPDATE trusts SET score=? WHERE id=?", (max(1, min(5, int(t.get("score") or 3))), tid))
            # An Authority's "Last signed" is the last commit it signed that was applied (R7.6.4): of what an import
            # applies, the commits the Trust starts at, as Add trust stores it for its signers (`sync.add_trust`).
            # None was stored, so the popup showed no date and no commit until a sync applied that Authority's next
            # change (#881's review, D3-2). An Authority that signed none of them has none yet.
            for a in auths:
                at = last_signed.get(gitsig.same_key(a["kind"], a["fingerprint"]), (None, None))
                db.x("""INSERT INTO authorities(trust_id, kind, fingerprint, key, name, email, enabled, first_commit, first_at,
                        last_commit, last_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                     (tid, a["kind"], a["fingerprint"], a.get("key", ""), a.get("name", ""), a.get("email", ""),
                      int(a.get("enabled", True)), commit, now(), *at))
            sync._store_reviews(db, tid, tf)
        added = True
        return ""
    except gitsig.GitError as e:
        return str(e)
    finally:
        remove_tree(dest)
        # The clone is in the Trusts folder before the rows are written, and belongs there only with them. Whatever
        # the writing raised (a score that is no number, a name that is no text) rolled the rows back and left
        # the clone, a folder no Trust has, for each such Trust of the file (#945's review, B6-2)
        if final and not added:
            remove_tree(final)
