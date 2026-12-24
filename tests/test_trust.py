"""Trust verification against real git repositories (R7.6, R10.7, R10.8)."""

import json
import os
import shutil
import subprocess

import pytest

from appkata_core import devtools, sync
from appkata_core.db import DB
from appkata_core.http import Http

A, B = b"\x11" * 32, b"\x22" * 32
TABLE = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"


def write(repo, text, path="AppKata.md"):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        f.write(text)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    repo = str(tmp_path / "reviews")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    db = DB(str(tmp_path / "data" / "appkata.db"))
    return repo, db, str(tmp_path / "data")


def rows(db, tid):
    return {r["app"]: r for r in db.all("SELECT * FROM reviews WHERE trust_id=?", (tid,))}


def test_ssh_trust_lifecycle(env):
    repo, db, root = env
    write(repo, TABLE + "| LocalSend | https://github.com/localsend/localsend | foss | 5 | 4 |\n")
    devtools.commit(repo, "first", author="Jo", email="jo@desk.coop", ssh_seed=A)
    p = sync.preview_trust(Http(), repo)
    assert not p.error and p.apps == 1 and len(p.signers) == 1
    assert p.signers[0]["kind"] == "ssh" and p.signers[0]["email"] == "jo@desk.coop"
    tid = sync.add_trust(db, p, root)
    assert rows(db, tid)["LocalSend"]["trust"] == 5

    # a change signed by the authority is applied
    write(repo, TABLE + "| LocalSend | https://github.com/localsend/localsend | foss | 4 | 4 |\n")
    devtools.commit(repo, "second", author="Jo", email="jo@desk.coop", ssh_seed=A)
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert rows(db, tid)["LocalSend"]["trust"] == 4 and t["problem"] == ""

    # an unsigned change is not applied, and flagged (R10.8)
    write(repo, TABLE + "| LocalSend | https://github.com/localsend/localsend | foss | 0 | 1 |\n")
    devtools.commit(repo, "sneaky", author="Eve", email="eve@x.org")
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert t["problem"] == "unsigned" and rows(db, tid)["LocalSend"]["trust"] == 4


def test_new_signer_needs_approval(env):
    repo, db, root = env
    write(repo, TABLE + "| Krita | https://invent.kde.org/graphics/krita | foss | 5 | 5 |\n")
    devtools.commit(repo, "first", email="jo@desk.coop", ssh_seed=A)
    tid = sync.add_trust(db, sync.preview_trust(Http(), repo), root)
    write(repo, TABLE + "| Krita | https://invent.kde.org/graphics/krita | foss | 4 | 5 |\n")
    devtools.commit(repo, "by nadia", author="Nadia", email="nadia@desk.coop", ssh_seed=B)
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    pend = db.one("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert t["problem"] == "unknown-signer" and pend["email"] == "nadia@desk.coop" and pend["pending_commits"] == 1
    assert rows(db, tid)["Krita"]["trust"] == 5
    sync.trust_signer(db, tid, pend["fingerprint"])           # R7.6.6
    sync.sync_trust(db, Http(), tid, root)
    assert rows(db, tid)["Krita"]["trust"] == 4
    assert db.one("SELECT problem FROM trusts WHERE id=?", (tid,))["problem"] == ""


def test_disabled_authority_and_rewritten_history(env):
    repo, db, root = env
    write(repo, TABLE + "| Zettlr | https://github.com/Zettlr/Zettlr | foss | 4 | 4 |\n")
    devtools.commit(repo, "first", ssh_seed=A)
    tid = sync.add_trust(db, sync.preview_trust(Http(), repo), root)
    db.x("UPDATE authorities SET enabled=0 WHERE trust_id=?", (tid,))
    write(repo, TABLE + "| Zettlr | https://github.com/Zettlr/Zettlr | foss | 3 | 4 |\n")
    devtools.commit(repo, "second", ssh_seed=A)
    sync.sync_trust(db, Http(), tid, root)
    assert db.one("SELECT problem FROM trusts WHERE id=?", (tid,))["problem"] == "disabled"
    # rewrite history: replace both commits with a new root commit
    db.x("UPDATE authorities SET enabled=1 WHERE trust_id=?", (tid,))
    subprocess.run(["git", "-C", repo, "checkout", "-q", "--orphan", "other"], check=True)
    devtools.commit(repo, "rewritten", ssh_seed=A)
    subprocess.run(["git", "-C", repo, "branch", "-q", "-M", "other", "main"], check=True)
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert t["problem"] == "rewritten" and rows(db, tid)["Zettlr"]["trust"] == 4


def test_unsigned_trust_is_refused(env):
    repo, db, root = env
    write(repo, TABLE + "| X | https://github.com/a/b | | 3 | 3 |\n", "docs/AppKata.md")
    devtools.commit(repo, "unsigned")
    p = sync.preview_trust(Http(), repo)
    assert "isn't signed" in p.error and p.path == "docs/AppKata.md"


# ---------------------------------------------------------------- changes that arrive through a merge (CR1 #227)
def row(app, trust):
    return f"| {app} | https://github.com/example/{app.lower()} | foss | {trust} | 4 |\n"


def git_(repo, *args, check=True):
    p = subprocess.run(["git", "-C", repo, "-c", "commit.gpgsign=false", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                       capture_output=True, text=True)
    assert p.returncode == 0 or not check, (args, p.stderr)
    return p


def merge(repo, branch, text=None, **who):
    """A merge commit of `branch` into the branch checked out (never a fast-forward), committed and
    signed as `devtools.commit` does it. `text` is the merged AppKata.md, where the two sides differ
    in a way git can't join or the merge writes its own."""
    git_(repo, "merge", "--no-ff", "--no-commit", branch, check=text is None)
    if text is not None:
        write(repo, text)
    return devtools.commit(repo, f"Merge branch '{branch}'", **who)


def side(repo, branch, start, text, message, **who):
    """One commit that changes AppKata.md on a new branch from `start`; back on main afterwards."""
    git_(repo, "checkout", "-q", "-b", branch, start)
    write(repo, text)
    c = devtools.commit(repo, message, **who)
    git_(repo, "checkout", "-q", "main")
    return c


def trust_of(env, text, **who):
    """A Trust added at one signed commit: (its id, that commit)."""
    repo, db, root = env
    write(repo, text)
    first = devtools.commit(repo, "first", **who)
    return sync.add_trust(db, sync.preview_trust(Http(), repo), root), first


def synced(env, tid):
    repo, db, root = env
    sync.sync_trust(db, Http(), tid, root)
    return db.one("SELECT * FROM trusts WHERE id=?", (tid,))


@pytest.mark.parametrize("merge_signed", [False, True], ids=["an unsigned merge", "a merge the Authority signed"])
def test_an_unsigned_change_that_arrives_through_a_merge_is_refused_and_stays_refused(env, merge_signed):
    # R10.7: every commit that changed the file is signed by an enabled Authority, the ones on a merged
    # branch too. CR1 #227: the walk left them out, so this change was applied with the Authority's
    # next signed commit. A signed merge doesn't vouch for the unsigned commit below it.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("LocalSend", 5), ssh_seed=A)
    side(repo, "sneaky", first, TABLE + row("LocalSend", 5) + row("Evil", 5), "a row of my own", author="Eve", email="eve@x.org")
    write(repo, "notes\n", "README.md")                       # the main line moves on, so the merge is a real one
    devtools.commit(repo, "notes", ssh_seed=A)
    merge(repo, "sneaky", **({"ssh_seed": A} if merge_signed else {"author": "Eve", "email": "eve@x.org"}))
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and "Eve" in t["problem_detail"], dict(t)
    assert t["verified_commit"] == first and set(rows(db, tid)) == {"LocalSend"}

    # the Authority's next signed change, made on top of the merge, holds the unsigned row
    write(repo, TABLE + row("LocalSend", 4) + row("Evil", 5))
    devtools.commit(repo, "LocalSend 4", ssh_seed=A)
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and t["verified_commit"] == first
    assert set(rows(db, tid)) == {"LocalSend"} and rows(db, tid)["LocalSend"]["trust"] == 5


def test_a_signed_change_that_arrives_through_a_signed_merge_is_applied(env):
    # the harmless side of CR1 #227: a veto signed on a branch and merged was never applied, with no warning
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes", ssh_seed=A)
    m = merge(repo, "veto", ssh_seed=A)
    t = synced(env, tid)
    assert t["problem"] == "" and t["verified_commit"] == m and rows(db, tid)["Xz"]["trust"] == 0


def test_a_signed_change_under_an_unsigned_merge_is_refused_with_the_warning(env):
    # a forge's merge button: the merge is the commit that changed the main line's file, and nobody signed it
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    veto = side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    m = merge(repo, "veto", author="Forge", email="noreply@forge.example")
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and m[:7] in t["problem_detail"], dict(t)
    assert t["verified_commit"] == veto and rows(db, tid)["Xz"]["trust"] == 0     # the signed commit itself is applied


def test_an_unsigned_merge_that_takes_the_file_back_is_refused(env):
    # the merge's file is its second parent's, the old one: git's own history of a path leaves such a
    # merge out and follows that parent, so the veto would be gone with nothing to check
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    git_(repo, "branch", "old", first)
    write(repo, TABLE + row("Xz", 0))
    veto = devtools.commit(repo, "Trust 0 for xz", ssh_seed=A)
    assert synced(env, tid)["verified_commit"] == veto
    git_(repo, "checkout", "-q", "old")
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes", author="Eve", email="eve@x.org")
    git_(repo, "checkout", "-q", "main")
    merge(repo, "old", text=TABLE + row("Xz", 5), author="Eve", email="eve@x.org")
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and t["verified_commit"] == veto and rows(db, tid)["Xz"]["trust"] == 0
    write(repo, TABLE + row("Xz", 5) + row("Krita", 5))
    devtools.commit(repo, "Krita", ssh_seed=A)
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and t["verified_commit"] == veto and rows(db, tid)["Xz"]["trust"] == 0


def test_a_signed_branch_not_built_on_the_applied_change_does_not_replace_it(env):
    # both commits are the Authority's, but the branch's was made before the veto: until a signed merge
    # joins them, the applied file stays the one with the veto
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    veto = devtools.commit(repo, "Trust 0 for xz", ssh_seed=A)
    assert synced(env, tid)["verified_commit"] == veto
    side(repo, "krita", first, TABLE + row("Xz", 5) + row("Krita", 5), "Krita", ssh_seed=A)
    merge(repo, "krita", text=TABLE + row("Xz", 5) + row("Krita", 5), author="Eve", email="eve@x.org")
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and t["verified_commit"] == veto
    assert set(rows(db, tid)) == {"Xz"} and rows(db, tid)["Xz"]["trust"] == 0


def test_adding_a_trust_takes_the_merge_as_the_commit_that_last_changed_the_file(env):
    # R10.7.1, and the same commits as a sync walks: the merge that brought the change in is the last
    # one that changed the file, so it is the one that must be signed, and the one a sync starts from
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    git_(repo, "branch", "before")
    m = merge(repo, "veto", author="Forge", email="noreply@forge.example")
    p = sync.preview_trust(Http(), repo)
    assert "isn't signed" in p.error and m[:7] in p.error, p.error

    git_(repo, "reset", "-q", "--hard", "before")
    m = merge(repo, "veto", ssh_seed=A)
    p = sync.preview_trust(Http(), repo)
    assert not p.error and p.commit == m, (p.error, p.commit)
    tid = sync.add_trust(db, p, root)
    t = synced(env, tid)
    assert t["problem"] == "" and t["verified_commit"] == m and rows(db, tid)["Xz"]["trust"] == 0


@pytest.mark.skipif(not shutil.which("gpg"), reason="gpg not installed")
def test_gpg_trust_with_published_key(env, tmp_path):
    repo, db, root = env
    home = str(tmp_path / "gnupg")
    fpr, pub = devtools.gpg_keygen(home, "Mara Lindqvist <mara@lindqvist.se>")
    write(repo, TABLE + "| KeePassXC | https://github.com/keepassxreboot/keepassxc | foss, offline | 5 | 5 |\n")
    write(repo, pub, ".appkata/keys/mara.asc")
    devtools.commit(repo, "first", author="Mara", email="mara@lindqvist.se", gpg_key=fpr, gnupghome=home)
    p = sync.preview_trust(Http(), repo)
    assert not p.error, p.error
    s = p.signers[0]
    assert s["kind"] == "gpg" and s["fingerprint"] == fpr and s["name"] == "Mara Lindqvist"
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + "| KeePassXC | https://github.com/keepassxreboot/keepassxc | foss | 5 | 4 |\n")
    devtools.commit(repo, "second", author="Mara", email="mara@lindqvist.se", gpg_key=fpr, gnupghome=home)
    sync.sync_trust(db, Http(), tid, root)
    r = rows(db, tid)["KeePassXC"]
    assert r["rating"] == 4 and json.loads(r["tags"]) == ["foss"]


def test_export_includes_trust_score(tmp_path):
    from appkata_core import transfer
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    db.x("INSERT INTO trusts(url, name, path, enabled, added_at) VALUES(?,?,?,?,?)", ("https://example.org/r", "r", "AppKata.md", 1, now()))
    db.x("UPDATE trusts SET score=5")
    assert transfer.export(db, {})["trusts"][0]["score"] == 5


def test_appkata_itself_has_trust_5(tmp_path):
    # R10.6.4: you're running it, so a Trust's lower value (or a veto) doesn't apply
    from appkata_core import APPKATA_REPO, catalog
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)",
               ("https://example.org/r", "r", "AppKata.md", 1, "abc1234", now())).lastrowid
    db.x("INSERT INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
         (tid, APPKATA_REPO, "AppKata", APPKATA_REPO, "[]", 0, 2, "", "{}"))
    a = next(x for x in catalog.build(db) if x["url"] == APPKATA_REPO)
    assert a["trust"] == 5.0 and not a["vetoed"] and a["rating"] == 2
