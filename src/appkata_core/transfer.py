"""Import and export (R11.2): Sources, Trusts with their Authorities, and settings, as
JSON. Tokens are never exported. A plain text list of URLs can be imported as Sources."""

from __future__ import annotations

import json
import os
import shutil
import tempfile

from . import assets, gitsig, sync, trustfile, urls
from .db import DB, now
from .http import Http

FORMAT = "appkata-export"
VERSION = 1
SKIP_PREFS = {"reviewPath"}          # machine-specific


def export(db: DB, prefs: dict) -> dict:
    trusts = []
    for t in db.all("SELECT * FROM trusts WHERE own=0 ORDER BY id"):
        trusts.append({"url": t["url"], "name": t["name"], "path": t["path"], "enabled": bool(t["enabled"]), "score": t["score"] or 3,
                       "authorities": [{k: a[k] for k in ("kind", "fingerprint", "key", "name", "email")} | {"enabled": bool(a["enabled"])}
                                       for a in db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=0", (t["id"],))]})
    return {"format": FORMAT, "version": VERSION, "exported": now(),
            "sources": [{"url": s["url"], "input_url": s["input_url"], "settings": json.loads(s["settings"] or "{}")}
                        for s in db.all("SELECT * FROM sources ORDER BY added_at, url")],
            "app_settings": [{k: r[k] for k in ("url", "pinned", "min_age")} for r in db.all("SELECT * FROM app_settings")],
            "trusts": trusts,
            "settings": {k: v for k, v in prefs.items() if k not in SKIP_PREFS}}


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
    """Add what's new; existing Sources and Trusts are left as they are. Returns counts and problems."""
    out = {"sources": 0, "trusts": 0, "skipped": 0, "problems": []}
    for s in data.get("sources", []):
        u = urls.try_normalize(s.get("url", ""))
        if not u:
            out["problems"].append(f"not a repository URL: {s.get('url')}")
            continue
        if db.one("SELECT 1 FROM sources WHERE url=?", (u,)):
            out["skipped"] += 1
            continue
        db.x("INSERT INTO sources(url, input_url, settings, added_at) VALUES(?,?,?,?)",
             (u, s.get("input_url") or s["url"], json.dumps(_valid_filters(s.get("settings") or {}, u, out["problems"])), now()))
        out["sources"] += 1
    for r in data.get("app_settings", []):
        db.x("INSERT OR IGNORE INTO app_settings(url, pinned, min_age) VALUES(?,?,?)", (r["url"], r.get("pinned"), r.get("min_age")))
    server = sync.KeyServer()            # the import's: a key server that gave no answer is asked nothing more (R10.7.4)
    for t in data.get("trusts", []):
        if db.one("SELECT 1 FROM trusts WHERE url=?", (t["url"],)):
            out["skipped"] += 1
            continue
        err = _import_trust(db, http, t, root, server)
        if err:
            out["problems"].append(f"{t.get('name') or t['url']}: {err}")
        else:
            out["trusts"] += 1
    return out


def _valid_filters(settings, url: str, problems: list[str]) -> dict:
    """A Source's settings without the download filters that aren't valid RE2 syntax (R2.6.4), each
    one said in `problems`: the Source is added, and AppKata chooses its file where a filter was left
    out. The file may be someone else's, and a filter kept as it came stopped every reload, and every
    later start, once its Source had release files (CR1 #479). Every platform's filter is checked:
    what is kept here is exported again.

    A filter RE2 had no memory to read is kept as written, and said too: it may be as valid as it
    was where it was exported, and left out it was gone for good, for a state of this computer
    that a restart ends (PR #815's review, P2-3). Until then it chooses no file, and stops nothing."""
    if not isinstance(settings, dict):
        return settings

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


def _import_trust(db: DB, http: Http, t: dict, root: str | None, server: sync.KeyServer | None = None) -> str:
    """A Trust from an export keeps its Authorities: its current AppKata.md is accepted when the
    commit that last changed it or its keys folder is signed by one of them (R10.7), and each such
    commit when a merge joined several (R10.7.1). The key server is asked about each OpenPGP Authority
    that signed one of them, as it is when a Trust is added (R10.7.4, `sync.with_key_server`)."""
    try:
        loc = gitsig.locate(t["url"])     # the file may be someone else's: its URL is refused like a typed one (CR1 #228)
    except gitsig.GitError as e:
        return str(e)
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
    try:
        tip = gitsig.fetch(loc, os.path.join(dest, "repo"))
        repo = os.path.join(dest, "repo")
        path = gitsig.find_file(repo, tip, t.get("path") or loc.path)
        commit, last = gitsig.trust_start(repo, tip, gitsig.signed_paths(path))
        # The Authorities are the file's, and so are their keys: each is brought up to date with what the Trust
        # publishes of that same key in its keys folder, as the commit it starts at has it (R10.7.4), before
        # that commit is checked with it. Over a limit nothing of the folder is read, and the Trust isn't added.
        published = gitsig.repo_gpg_keys(repo, commit) if commit else []
        with_key = [a for a in auths if a["kind"] == "gpg" and a.get("key")]
        own = gitsig.gpg_keys_of({a["fingerprint"].upper() for a in with_key}, published) if with_key else {}
        for a in with_key:
            if own.get(a["fingerprint"].upper()):
                a["key"] = gitsig.taken_in(a["key"], a["fingerprint"], [], own[a["fingerprint"].upper()]) or a["key"]
        revoked = gitsig.revocations_taken({a["fingerprint"].upper(): a["key"] for a in with_key}, published) if with_key else {}
        for a in with_key:
            a["key"] = revoked.get(a["fingerprint"].upper(), a["key"])
        # (an SSH fingerprint as it is written; it was compared in capitals, and two that differ in case were one: CR1 #876)
        fps = {gitsig.same_key(a["kind"], a["fingerprint"]) for a in auths if a.get("enabled", True)}
        signed: dict[str, list[str]] = {}         # each signer's commits among them
        last_signed: dict[str, tuple[str, str]] = {}      # and the one of them it signed last, with its date
        renewed: set[str] = set()                 # the Authorities whose key was asked for because it is past its date
        for change in last:
            chk = gitsig.check_commit(repo, change, [a["key"] for a in auths if a["kind"] == "gpg" and a.get("key")])
            if chk.status == "bad" and chk.reason == gitsig.EXPIRED and chk.signer and chk.signer.kind == "gpg":
                # The key as the file and the keys folder have it is past its date, and the key server may have its
                # new one (R10.7.4): it is asked now, as that key's one request, and the change checked again. It
                # was asked only once every change had verified (#881's review, D4-1; `sync._preview_trust`).
                fpr = gitsig.same_key("gpg", chk.signer.fingerprint)
                a = next((a for a in with_key if gitsig.same_key("gpg", a["fingerprint"]) == fpr and fpr in fps), None)
                if a is not None and fpr not in renewed:
                    renewed.add(fpr)
                    a["key"] = sync.with_key_server(http, a["fingerprint"], a["key"], server) or a["key"]
                    chk = gitsig.check_commit(repo, change, [a["key"] for a in auths if a["kind"] == "gpg" and a.get("key")])
            if chk.status != "good" or not chk.signer or gitsig.same_key(chk.signer.kind, chk.signer.fingerprint) not in fps:
                return f"the latest change ({change[:7]}) isn't signed by one of its authorities"
            signed.setdefault(gitsig.same_key(chk.signer.kind, chk.signer.fingerprint), []).append(change)
            last_signed[gitsig.same_key(chk.signer.kind, chk.signer.fingerprint)] = (change, chk.date)
        # and with what keys.openpgp.org has of each OpenPGP Authority's key that signed one of them, asked once for
        # a key: the file's copy and the history's are what their writers chose to give (R10.7.4)
        for a in with_key:
            mine = signed.pop(gitsig.same_key(a["kind"], a["fingerprint"]), [])
            if gitsig.same_key(a["kind"], a["fingerprint"]) in renewed:
                key = a["key"]                # asked already: each of its changes is checked with what was taken in
            else:
                key = sync.with_key_server(http, a["fingerprint"], a["key"], server) if mine else ""
            for change in mine if key else []:
                chk = gitsig.check_commit(repo, change, [key])
                if chk.status != "good":
                    return f"the signature on the latest change ({change[:7]}) couldn't be verified: {chk.reason or chk.status}"
            a["key"] = key or a["key"]
        tf = trustfile.parse(gitsig.show(repo, commit, path))
        final = sync.trust_dir(t["url"], root)
        shutil.rmtree(final, ignore_errors=True)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        shutil.move(repo, final)
        with db.tx():
            tid = db.x("""INSERT INTO trusts(url, name, path, enabled, verified_commit, verified_at, synced_at, warnings, added_at)
                          VALUES(?,?,?,?,?,?,?,?,?)""", (t["url"], t.get("name") or sync.trust_name(t["url"], ""), path,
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
        return ""
    except gitsig.GitError as e:
        return str(e)
    finally:
        shutil.rmtree(dest, ignore_errors=True)
