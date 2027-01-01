"""Trust verification against real git repositories (R7.6, R10.7, R10.8)."""

import contextlib
import inspect
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

import pytest

import devtools
import reqdocs
import written
from test_install_review import no_gpg_agent_outlives_its_test  # noqa: F401  (every test here is held to it: CR1, #892)
from appkata_core import gitsig, sshsig, sync, wording
from appkata_core.db import DB
from appkata_core.http import Http, NotFound, RateLimited, SourceError, Unreachable

A, B = b"\x11" * 32, b"\x22" * 32
TABLE = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"


def write(repo, text, path="AppKata.md"):
    full = os.path.join(repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as f:
        f.write(text)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)


def staged(repo, text, path):
    """A file put into the next commit without being written to the folder: one whose name no folder may hold (a
    line break or 500 characters, on Windows), which git holds all the same. (`write` after it, before the
    commit, would take it out again: its `add -A` stages what the folder has.)"""
    blob = subprocess.run(["git", "-C", repo, "hash-object", "-w", "--stdin"], input=text.encode(), capture_output=True, check=True).stdout.decode().strip()
    subprocess.run(["git", "-C", repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", "100644", blob, path], check=True)


class Repo(str):
    """A test's repository: the folder its commits are made in. `url` is the address it is served at, which is
    what a Trust is added with: a Trust's address is an https or ssh URL, never a folder (R7.6.1)."""
    url = ""


@pytest.fixture(scope="session")
def served(tmp_path_factory):
    """The tests' repositories, served to git over HTTPS on this computer (devtools.GitServer)."""
    server = devtools.git_server(str(tmp_path_factory.getbasetemp()), str(tmp_path_factory.mktemp("served")))
    yield server
    server.close()


@pytest.fixture
def serve(served, monkeypatch):
    """serve(folder): the folder as a Repo with its address, for a git that trusts the tests' server."""
    for name, value in served.env.items():
        monkeypatch.setenv(name, value)

    def as_repo(folder):
        repo = Repo(folder)
        repo.url = served.url(folder)
        return repo
    return as_repo


@pytest.fixture
def env(tmp_path, monkeypatch, serve):
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    repo = serve(str(tmp_path / "reviews"))
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    db = DB(str(tmp_path / "data" / "appkata.db"))
    return repo, db, str(tmp_path / "data")


@pytest.fixture(autouse=True)
def no_real_key_server(monkeypatch):
    """No test asks keys.openpgp.org itself. A sync asks it about an OpenPGP Authority's key before that key's
    change is applied (R10.7.4), so a test that syncs such a change gives the sync a stand-in (`KeyServer`): one
    that passed an Http would send a test key's fingerprint there, and pass or fail by its answer."""
    sent, real = [], Http.text

    def text(self, url, *args, **kwargs):
        if "keys.openpgp.org" not in url:
            return real(self, url, *args, **kwargs)
        sent.append(url)
        raise SourceError("the tests ask no real key server")
    monkeypatch.setattr(Http, "text", text)
    yield
    assert not sent, sent


def rows(db, tid):
    return {r["app"]: r for r in db.all("SELECT * FROM reviews WHERE trust_id=?", (tid,))}


def test_ssh_trust_lifecycle(env):
    repo, db, root = env
    write(repo, TABLE + "| LocalSend | https://github.com/localsend/localsend | foss | 5 | 4 |\n")
    devtools.commit(repo, "first", author="Jo", email="jo@desk.coop", ssh_seed=A)
    p = sync.preview_trust(Http(), repo.url)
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
    tid = sync.add_trust(db, sync.preview_trust(Http(), repo.url), root)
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
    tid = sync.add_trust(db, sync.preview_trust(Http(), repo.url), root)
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
    assert t["problem_detail"] == ("The history was rewritten (force-pushed): the version applied last is no longer part of it. "
                                   "Remove this Trust and add it again to confirm its signers.")
    # nothing that is pushed afterward ends it, an Authority's signed change neither (R10.7.2)
    write(repo, TABLE + row("Zettlr", 1))
    devtools.commit(repo, "after the rewrite", ssh_seed=A)
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert t["problem"] == "rewritten" and rows(db, tid)["Zettlr"]["trust"] == 4
    assert "nothing that is pushed afterward ends the halt, short of that commit coming back" in " ".join(reqdocs.item("R10.7.2").split())
    # the user reassesses it: removed and added again, with its signers to confirm
    db.x("DELETE FROM authorities WHERE trust_id=?", (tid,))
    db.x("DELETE FROM reviews WHERE trust_id=?", (tid,))
    db.x("DELETE FROM trusts WHERE id=?", (tid,))
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and len(p.signers) == 1
    assert rows(db, sync.add_trust(db, p, root))["Zettlr"]["trust"] == 1


def test_unsigned_trust_is_refused(env):
    repo, db, root = env
    write(repo, TABLE + "| X | https://github.com/a/b | | 3 | 3 |\n", "docs/AppKata.md")
    devtools.commit(repo, "unsigned")
    p = sync.preview_trust(Http(), repo.url)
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
    """One commit that changes AppKata.md on a new branch from `start`; back on main afterward."""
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
    return sync.add_trust(db, sync.preview_trust(Http(), repo.url), root), first


def owners(repo, tip, file="AppKata.md", since=""):
    """The owners of one of a Trust's files that aren't part of the version applied at `since` (R10.7.3)."""
    return gitsig.Owned(repo, tip, "AppKata.md", since).owners[file]


def synced(env, tid):
    repo, db, root = env
    sync.sync_trust(db, KeyServer(), tid, root)       # a key server that has no key: a sync asks it of an OpenPGP Authority's
    return db.one("SELECT * FROM trusts WHERE id=?", (tid,))


@pytest.mark.parametrize("merge_signed", [False, True], ids=["an unsigned merge", "a merge the Authority signed"])
def test_an_unsigned_change_that_arrives_through_a_merge_waits_for_an_authority_to_vouch_for_it(env, merge_signed):
    # The contributor flow (R10.7.5, the owner's model, #899): a change needs no signature of its own. The file's
    # owner is the contributor's commit on the merged branch (CR1 #227: a walk of the first parents never saw it),
    # and it passes once an Authority signs a commit built on it that has the file as it stands: the merge that
    # brings it in, or the next commit on top. Until then the Trust halts at it. This was "a signed merge doesn't
    # vouch for the unsigned commit below it" under the walk of every change.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("LocalSend", 5), ssh_seed=A)
    sneaky = side(repo, "sneaky", first, TABLE + row("LocalSend", 5) + row("Evil", 5), "a row of my own", author="Eve", email="eve@x.org")
    write(repo, "notes\n", "README.md")                       # the main line moves on, so the merge is a real one
    devtools.commit(repo, "notes", ssh_seed=A)
    m = merge(repo, "sneaky", **({"ssh_seed": A} if merge_signed else {"author": "Eve", "email": "eve@x.org"}))
    assert owners(repo, m, since=first) == [sneaky]            # the merge brings nothing new: the owner is the branch's commit
    t = synced(env, tid)
    if merge_signed:
        assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", sneaky) and set(rows(db, tid)) == {"LocalSend", "Evil"}
        return
    assert (t["problem"], t["problem_detail"]) == ("unsigned", (
        f"AppKata.md was last changed by commit {sneaky[:7]} (Eve), which isn't signed, and no authority has signed a commit "
        "built on it. Nothing newer is applied.")), dict(t)
    assert t["verified_commit"] == first and set(rows(db, tid)) == {"LocalSend"}
    # an Authority's signed commit on top that doesn't touch the file vouches for it as it stands
    write(repo, "read and agreed\n", "README.md")
    devtools.commit(repo, "read", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", sneaky) and set(rows(db, tid)) == {"LocalSend", "Evil"}
    assert "This is how a contribution arrives." in " ".join(reqdocs.item("R10.7.5").split())


def test_a_signed_change_that_arrives_through_a_signed_merge_is_applied(env):
    # the harmless side of CR1 #227: a veto signed on a branch and merged was never applied, with no warning
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    veto = side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes", ssh_seed=A)
    merge(repo, "veto", ssh_seed=A)
    t = synced(env, tid)         # (the merge brings nothing new, so the last change is the branch's commit: R10.7.3)
    assert t["problem"] == "" and t["verified_commit"] == veto and rows(db, tid)["Xz"]["trust"] == 0


def test_an_unsigned_merge_that_joins_two_signed_changes_is_refused_with_the_warning(env):
    # a forge's merge button over two changes of the file: the merge is the commit that made the joined file, and
    # nobody signed it
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    side(repo, "krita", first, TABLE + row("Xz", 5) + row("Krita", 5), "Krita", ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    veto = devtools.commit(repo, "Trust 0 for xz", ssh_seed=A)
    m = merge(repo, "krita", text=TABLE + row("Xz", 0) + row("Krita", 5), author="Forge", email="noreply@forge.example")
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and m[:7] in t["problem_detail"], dict(t)
    # nothing of that tip is applied, the signed change under the merge neither: a Trust is applied whole (R10.7)
    assert veto != first and t["verified_commit"] == first and rows(db, tid)["Xz"]["trust"] == 5


# ---------------------------------------------------------------- a merge that brings nothing new (the owner's decision 1 on #839)
# #227's remedy took every merge whose file differs from a parent's for a change, the merge button's commit for
# work that never touched the file too: with the work's branch older than the file's last change, the Trust stopped
# as "unsigned" at a commit nobody could have signed. A merge is a change when it chose between its parents or
# wrote its own; one that has what one parent has, where no other parent brought a change, is none (R10.7.3).
# How it slipped past: the remedy's tests merged only branches that changed the file. The class is "a commit
# taken for a change by how it differs, not by what it brought", so each shape of merge is here: both orders of
# its parents, three parents, and each way a merge still makes a choice.
def unrelated(repo, branch, start, **who):
    """A branch from `start` with one commit that isn't about AppKata.md; back on main afterward."""
    git_(repo, "checkout", "-q", "-b", branch, start)
    write(repo, f"{branch}\n", f"{branch}.txt")
    c = devtools.commit(repo, f"work on {branch}", **who)
    git_(repo, "checkout", "-q", "main")
    return c


def joined(repo, branches, parents, text=None, **who):
    """The branches merged into main in one merge commit, or main merged into the one branch and main moved there:
    the same merge with its parents the other way round."""
    if parents == "the other one first":
        (branch,) = branches
        git_(repo, "checkout", "-q", branch)
        m = merge(repo, "main", text, **who)
        git_(repo, "checkout", "-q", "main")
        git_(repo, "reset", "-q", "--hard", m)
        return m
    git_(repo, "merge", "--no-ff", "--no-commit", *branches, check=text is None)
    if text is not None:
        write(repo, text)
    return devtools.commit(repo, "Merge " + ", ".join(branches), **who)


FORGE = {"author": "Forge", "email": "noreply@forge.example"}


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
def test_the_merge_button_for_unrelated_work_from_an_older_base_needs_no_signature(env, parents):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    work = unrelated(repo, "feature", first, author="Eve", email="eve@x.org")   # begun before the file's next change
    write(repo, TABLE + row("Xz", 0))
    veto = devtools.commit(repo, "Trust 0 for xz", ssh_seed=A)
    m = joined(repo, ["feature"], parents, **FORGE)
    assert gitsig.show(repo, m, "AppKata.md") != gitsig.show(repo, work, "AppKata.md")           # what made it "a change"
    assert owners(repo, m, since=first) == [veto]
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", veto) and rows(db, tid)["Xz"]["trust"] == 0
    write(repo, TABLE + row("Xz", 1))                   # and the Trust goes on above the merge
    nxt = devtools.commit(repo, "next", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", nxt) and rows(db, tid)["Xz"]["trust"] == 1
    p = sync.preview_trust(Http(), repo.url)                # a Trust is added over such a merge at the signed change under it
    assert not p.error and p.commit == nxt, p.error
    git_(repo, "reset", "-q", "--hard", m)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.commit, p.start or p.commit) == (veto, veto), p.error
    r = " ".join(reqdocs.item("R10.7.3").split())
    assert "A merge that brings nothing new to the file leaves its owner as it was." in r
    assert "A merge is the owner when it chose the file's content" in r and "Nobody need sign it." in r


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
def test_a_merge_that_brings_a_signed_branchs_change_in_needs_no_signature_and_an_unsigned_one_is_still_refused(env, parents):
    # the branch's commit is the change, walked and checked like any other; the merge above it added nothing
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    veto = side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes")
    m = joined(repo, ["veto"], parents, **FORGE)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", veto) and rows(db, tid)["Xz"]["trust"] == 0
    sneaky = side(repo, "sneaky", m, TABLE + row("Xz", 0) + row("Evil", 5), "a row of my own", author="Eve", email="eve@x.org")
    write(repo, "more notes\n", "README.md")
    devtools.commit(repo, "more notes")
    joined(repo, ["sneaky"], parents, **FORGE)
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and sneaky[:7] in t["problem_detail"] and t["verified_commit"] == veto
    assert set(rows(db, tid)) == {"Xz"}


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("keeps", ["its own side's file", "the file from before both", "a file of its own"])
def test_a_merge_that_chooses_or_writes_the_file_needs_a_signature(env, parents, keeps):
    # the branch brought a signed change, and so did main: whatever the merge has is a choice somebody made
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    krita = side(repo, "krita", first, TABLE + row("Xz", 5) + row("Krita", 5), "Krita", ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    veto = devtools.commit(repo, "Trust 0 for xz", ssh_seed=A)
    text = {"its own side's file": TABLE + row("Xz", 5) + row("Krita", 5) if parents == "the other one first" else TABLE + row("Xz", 0),
            "the file from before both": TABLE + row("Xz", 5), "a file of its own": TABLE + row("Xz", 0) + row("Krita", 5)}[keeps]
    m = joined(repo, ["krita"], parents, text, **FORGE)
    assert veto != krita and owners(repo, m, since=first) == [m]        # the merge chose: it is the file's owner
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and m[:7] in t["problem_detail"], dict(t)
    # nothing of the tip is applied, neither side's signed change: the answer no longer depends on which side the
    # history lists first (CR1 #875: it was "0 or 5")
    assert (t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == (first, 5)
    assert "isn't signed" in sync.preview_trust(Http(), repo.url).error
    git_(repo, "reset", "-q", "--hard", veto)           # the same merge, signed by the Authority
    git_(repo, "branch", "-f", "krita", krita)
    m = joined(repo, ["krita"], "its own first", text, ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", m) and gitsig.show(repo, m, "AppKata.md") == text


def test_a_merge_of_three_needs_a_signature_only_when_it_chooses(env):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    unrelated(repo, "one", first)
    unrelated(repo, "two", first)
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", ssh_seed=A)
    m = joined(repo, ["one", "two"], "", **FORGE)       # two branches of unrelated work, from before the change
    assert len(git_(repo, "rev-list", "--parents", "-1", m).stdout.split()) == 4
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", four) and rows(db, tid)["Xz"]["trust"] == 4
    # one of three brings a signed change and the two others nothing: the merge has that branch's file
    three = side(repo, "three", m, TABLE + row("Xz", 3), "Trust 3", ssh_seed=A)
    unrelated(repo, "four", first)
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes")
    m = joined(repo, ["three", "four"], "", **FORGE)
    assert gitsig.show(repo, m, "AppKata.md") == TABLE + row("Xz", 3)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", three) and rows(db, tid)["Xz"]["trust"] == 3
    # one of three brings a signed change, and the merge keeps main's file over it: a choice
    five = side(repo, "five", m, TABLE + row("Xz", 0), "Trust 0", ssh_seed=A)
    unrelated(repo, "six", first)
    m = joined(repo, ["five", "six"], "", TABLE + row("Xz", 3), **FORGE)
    t = synced(env, tid)
    assert t["problem"] == "unsigned" and m[:7] in t["problem_detail"]
    assert five != three and (t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == (three, 3)       # nothing of that tip


# ---------------------------------------------------------------- what telling a merge that brings nothing new costs (CR1 #874)
# The rule above ran git several times for each merge, and for a merge that joins an old side branch once more over
# all of the main line below it: 40 seconds a sync for a history of 1600 such merges, which a pusher makes without
# a key. How it slipped past: every merge test has a merge or two, and none counts what a walk runs. The class is
# "a cost that grows with what somebody else wrote", as with the keys in a file (P3-1): so the git runs of each
# road that reads the history are counted here for two sizes of it, and must be the same. And since the rule is
# now worked out in one pass over the history, it is held to the requirement's own words on generated histories.
def imported(folder, commits):
    """A repository made in `folder` from `commits`, each (the indexes of its parents, {path: text}: all it has
    of the Trust's paths): the commits' names, in that order. Made by `git fast-import`, one run for all."""
    lines = []
    for n, (parents, files) in enumerate(commits):
        lines.append(f"commit refs/heads/c{n}\nmark :{n + 1}\ncommitter A <a@example.com> {1700000000 + n} +0000\ndata 2\nc\n\n")
        lines += [f"{'merge' if k else 'from'} :{p + 1}\n" for k, p in enumerate(parents)]
        lines.append("deleteall\n" + f"M 100644 inline n{n}.txt\ndata 2\nx\n\n")           # work of its own, about nothing
        lines += [f"M 100644 inline {path}\ndata {len(text.encode())}\n{text}\n" for path, text in sorted(files.items())]
    subprocess.run(["git", "init", "-q", "-b", "main", folder], check=True)
    marks = os.path.join(folder, ".git", "marks")
    subprocess.run(["git", "-C", folder, "fast-import", "--quiet", "--export-marks=" + marks], input="".join(lines).encode(), check=True)
    with open(marks) as f:
        names = dict(line.split() for line in f)
    return [names[f":{n + 1}"] for n in range(len(commits))]


def git_runs(monkeypatch):
    """The programs AppKata runs from here on, each as its command."""
    real, seen = subprocess.run, []
    monkeypatch.setattr(gitsig.subprocess, "run", lambda cmd, *args, **kw: (seen.append(cmd), real(cmd, *args, **kw))[1])
    return seen


def many_merges(shape, n):
    """A history of `n` merges after its first commit, as `imported` takes it: each joins into the main line
    an unsigned commit from the root that changed the file ("old side branches"), or a branch of work about
    something else begun at the main line's tip ("unrelated work", after the file's one more change)."""
    file = {"AppKata.md": TABLE + row("Xz", 5)}
    commits = [([], file)]
    if shape == "unrelated work":
        file = {"AppKata.md": TABLE + row("Xz", 4)}
        commits.append(([0], file))
    for k in range(n):
        main = len(commits) - 1
        if shape == "old side branches":
            file = {"AppKata.md": TABLE + row("Xz", 5) + row(f"App{k}", 5)}
            commits += [([0], file), ([main, main + 1], file)]
        else:
            commits += [([main], file), ([main, main + 1], file)]
    return commits


@pytest.mark.parametrize("shape", ["old side branches", "unrelated work"])
def test_a_history_of_many_merges_costs_finding_the_owners_the_same_few_git_runs_as_one_of_a_few(tmp_path, monkeypatch, shape):
    counts = {}
    for n in (6, 48):
        repo = str(tmp_path / str(n))
        names = imported(repo, many_merges(shape, n))
        root, top = names[0], names[-1]
        seen = git_runs(monkeypatch)
        counts[n] = []
        for call in (lambda: gitsig.Owned(repo, top, "AppKata.md"), lambda: gitsig.Owned(repo, top, "AppKata.md", root),
                     lambda: gitsig.Owned(repo, top, "AppKata.md").start(),
                     lambda: gitsig.judge(repo, top, "AppKata.md", root, [gitsig.Authority("ssh", SshKeys().fingerprint(0))])):
            del seen[:]
            got = call()
            counts[n].append(len(seen))
            assert all(cmd[0] == "git" for cmd in seen)
        monkeypatch.undo()
        # and what they answer: the last merge chose its side's file over the main line's changes, and is the owner;
        # no merge of unrelated work is, and the owner is the file's one change
        owner = top if shape == "old side branches" else names[1]
        assert owners(repo, top) == owners(repo, top, since=root) == [owner]
        assert (got.problem, got.verified, got.stopped.commit, got.file) == ("unsigned", root, owner, "AppKata.md")
    # the keys folder's list, the commits and their comparison, and the folder's list at `since`; the commit to record
    # also asks what it and the tip have; judging also asks whether `since` is under the tip and checks the owner
    assert counts[6] == counts[48] and all(runs <= most for runs, most in zip(counts[48], [3, 4, 6, 8])), counts
    # (under the walk of every change they were 241, 241, 247 and 244 at 48 for the side branches)


def test_the_merge_button_for_a_branch_begun_before_the_last_change_costs_only_the_commits_after_it(tmp_path, monkeypatch):
    # The work in Python, which the test above doesn't count: the commits read. A merge that has what only some of
    # its parents have stays in `since..tip` until the next change, and for each such merge every walk read the
    # Trust's whole history, the part under `since` too (#881's review, U01-2). How it slipped past: the cost test
    # counts git's runs in two shapes, neither with such a merge above `since`. So: the same merges over a short
    # and a long history under `since`, and the commits read are those of `since..tip` in both.
    sides, read = 4, {}
    for depth in (3, 60):
        old, now = {"AppKata.md": TABLE + row("Xz", 5)}, {"AppKata.md": TABLE + row("Xz", 4)}
        commits = [([], old)] + [([0], old) for _ in range(sides)]           # the root, and work begun there about something else
        for n in range(depth):
            commits.append(([len(commits) - 1 if n else 0], old))            # the main line
        commits.append(([len(commits) - 1], now))                           # the file's last change
        since = len(commits) - 1
        for k in range(sides):
            commits.append(([len(commits) - 1, 1 + k], now))                # the merge button, for each of them
        repo = str(tmp_path / str(depth))
        names = imported(repo, commits)
        real, held = gitsig._history, []
        monkeypatch.setattr(gitsig, "_history", lambda *args: (held.append(real(*args)), held[-1])[1])
        seen = git_runs(monkeypatch)
        assert owners(repo, names[-1], since=names[since]) == []
        got = gitsig.judge(repo, names[-1], "AppKata.md", names[since], [gitsig.Authority("ssh", SshKeys().fingerprint(0))])
        assert (got.verified, got.problem, got.checks) == (names[since], "", [])
        read[depth] = [len(parents) for parents, _ in held]
        assert len(seen) == 9 and all(cmd[0] == "git" for cmd in seen)     # four for each, and whether `since` is under the tip
        monkeypatch.undo()
        # what it answers is what the whole history says, which is read where no `since` is given
        assert owners(repo, names[-1]) == [names[since]]
    assert read[3] == read[60] == [2 * sides, 2 * sides], read             # the branches' commits and their merges
    # (they were [8, 13, 8, 13] and [8, 70, 8, 70]: the whole history again for each)


def built_on(got, f, commit):
    """The owners of `f` that `commit` is built on with no change to the file between, as a set: what `Owned.built`
    gives as the bits of a number, read for the tests, which name owners. An empty set for a commit that doesn't
    have the file as the tip has it (CR1 #967).

    It was a method of `Owned`, in the product, with no caller there: Add trust and a sync read `built`'s bits
    (#965's review, P2-5). How it slipped past: it came with #945, whose own code reads the bits, and the tests
    asked the set, ten times, which kept the method looking used; one test counted its calls, always none.
    The class is "code of the product that only its tests run", so
    `test_each_method_of_owned_is_asked_by_the_product` holds each of `Owned`'s methods to a caller in src."""
    on = got.built(f).get(commit, 0)
    return {c for n, c in enumerate(got.owners[f]) if on >> n & 1}


def product_sources() -> dict[str, str]:
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    sources = {}
    for folder, _, files in os.walk(src):
        for name in files:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    sources[os.path.relpath(os.path.join(folder, name), src)] = f.read()
    return sources


def methods_of_owned_nothing_asks(sources: dict[str, str]) -> list[str]:
    """The methods of `Owned` that no function of the product calls, outside the class or from a method that is
    called so, read from its syntax: a method is asked where a function outside the class calls it on a value that
    is an `Owned` there, one it made (`owned = Owned(...)`) or was given as one (`owned: Owned`), and a method only
    the class calls counts when one that calls it does (making one calls `__init__`).

    It holds no more than that. Calls are followed inside the class and not outside it, so a function of src that
    calls a method counts whether or not anything calls that function: a method whose one caller nothing runs is
    not named (CR1 #1014)."""
    import ast
    asked, calls = set(), {}
    for text in sources.values():
        tree = ast.parse(text)
        own = set()
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Owned"):
            own |= set(ast.walk(cls))
            for m in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
                calls[m.name] = {n.func.attr for n in ast.walk(m) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "self"}
        for f in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n not in own):
            a = f.args
            is_one = {arg.arg for arg in a.posonlyargs + a.args + a.kwonlyargs if arg.annotation is not None
                      and re.search(r"\bOwned\b", ast.unparse(arg.annotation))}
            for n in ast.walk(f):
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and re.fullmatch(r"(\w+\.)?Owned", ast.unparse(n.value.func)):
                    is_one |= {t.id for t in n.targets if isinstance(t, ast.Name)}
                    asked.add("__init__")
            asked |= {n.func.attr for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                      and isinstance(n.func.value, ast.Name) and n.func.value.id in is_one}
    reached, more = set(), asked & set(calls)
    while more:
        reached |= more
        more = {name for m in more for name in calls[m] if name in calls} - reached
    return sorted(set(calls) - reached)


def test_each_method_of_owned_is_asked_by_the_product():
    """P2-5's class test, by the syntax of src. It looked for the text `.<name>(` anywhere in src, which is there for
    `start` 23 times apart from `Owned`'s (`t.start()`, `m.start(4)`, `tour.start()`), and for `way` only in
    `Owned`'s own body: with both callers of `Owned.start` taken out it passed, and it would pass a method that
    only the class calls from a method nothing calls (CR1 #974). How it slipped past: the search was written for
    the one method it was made for, `built_on`, whose name is nowhere else. The class is "a check by a name's
    text, where the name is a common word", so the check reads calls on an `Owned` value, and is itself held, below,
    to naming a method whose callers are taken out."""
    sources = product_sources()
    methods = [name for name, value in vars(gitsig.Owned).items() if callable(value) and not name.startswith("__")]
    assert {"built", "way", "start", "above", "_order", "_find", "_differs", "_down"} == set(methods)
    assert methods_of_owned_nothing_asks(sources) == []
    # with the two callers of `start` taken out, `start` is named, though `.start(` is still written in src
    core = os.path.join("appkata_core", "")
    assert sources[core + "sync.py"].count("owned.start()") == sources[core + "gitsig.py"].count("owned.start()") == 1
    without = {name: text.replace("owned.start()", '""') for name, text in sources.items()}
    assert methods_of_owned_nothing_asks(without) == ["start"] and re.search(r"\.start\(", "".join(without.values()))
    # and with those of `built` and `above`, so is `way`, which only the two of them call: `self.way(` is still there
    without = {name: re.sub(r"\bowned\.(built|above)\(f\)", "{}", text) for name, text in sources.items()}
    assert methods_of_owned_nothing_asks(without) == ["above", "built", "way"] and re.search(r"\.way\(", "".join(without.values()))
    # a method of another class by the same name, or a call on a value that is no `Owned`, asks nothing of it
    made_up = {"a.py": "class Owned:\n    def __init__(self):\n        self.go()\n    def go(self): pass\n    def start(self): pass\n    def idle(self): self.idle()\n",
               "b.py": "import a\nclass Other:\n    def run(self, t, owned: 'a.Owned'):\n        t.start()\n        self.start()\n"}
    assert methods_of_owned_nothing_asks(made_up) == ["__init__", "go", "idle", "start"]
    made_up["b.py"] += "def make():\n    owned = a.Owned()\n    return owned\n"
    assert methods_of_owned_nothing_asks(made_up) == ["idle", "start"]
    made_up["b.py"] += "def use(owned: a.Owned):\n    return owned.start()\n"
    assert methods_of_owned_nothing_asks(made_up) == ["idle"]


def test_the_owned_check_counts_a_caller_nothing_calls_and_says_so():
    """CR1 #1014 (#1011's pass 1). The check's first line said it finds the methods "no code of the product reaches",
    and it follows calls only inside the class: `use` above, which nothing calls, is what takes `start` off its list.
    P2-5's class was code of the product that only its tests run, and a caller nothing runs is that case one level
    up, so the line promised the class's whole answer where the check gives one level of it. How it slipped past: the
    rewrite (#974) narrowed what the text search passed, and its first line kept the search's claim. The class is
    "a check that says more than it holds", as #1012's, so what it holds is in its own words and is held here: a
    caller nothing calls counts, and one through an attribute doesn't (which only fails the test, the safe side)."""
    doc = " ".join(methods_of_owned_nothing_asks.__doc__.split())
    assert doc.startswith("The methods of `Owned` that no function of the product calls, outside the class or from a method that is called so,")
    assert "a function of src that calls a method counts whether or not anything calls that function" in doc and "reaches" not in doc
    owned = "class Owned:\n    def start(self): pass\n    def way(self): pass\n    def built(self): self.way()\n"
    assert methods_of_owned_nothing_asks({"a.py": owned}) == ["built", "start", "way"]
    dead = "import a\ndef dead(owned: 'a.Owned'):\n    owned.start()\n    owned.built()\n"
    assert "dead(" not in (owned + dead).replace("def dead(", "")                    # nothing calls it
    assert methods_of_owned_nothing_asks({"a.py": owned, "b.py": dead}) == []
    held = "import a\nclass Holder:\n    def __init__(self, owned: 'a.Owned'):\n        self.owned = owned\n    def go(self):\n        self.owned.start()\n"
    assert methods_of_owned_nothing_asks({"a.py": owned, "b.py": held}) == ["built", "start", "way"]


def test_a_files_owners_are_the_requirements_rule_on_generated_histories(tmp_path, monkeypatch):
    # R10.7.3, word for word, on the histories' own record of what each commit has, for the file and for a key file
    # each by itself: a commit changed a file when its file differs from each parent's, a merge when it differs
    # from any parent's unless it has what one parent has while every other parent has the same or adds no commit
    # that changed the file to that parent's history; and a file's owners are the first such commits on the way
    # down from the tip through the commits that have the file as the tip has it.
    import random
    r = " ".join(reqdocs.item("R10.7.3").split())
    assert "where every other parent either has that same file or brought no change of its own: none of the commits it adds" in r
    assert "no commit between it and the tip changed the file" in r
    rng = random.Random(874)
    files = ["AppKata.md", ".appkata/keys/jo.asc"]
    asked, several, told = 0, 0, {"from since..tip": 0, "from the whole history": 0}
    real = gitsig._changes

    def changes(parents, differs, since=""):
        got = real(parents, differs, since)
        if since and any(len(differs.get(c, [])) not in (0, len(above)) for c, above in parents.items() if len(above) > 1):
            told["from the whole history" if got is None else "from since..tip"] += 1      # with a merge whose answer is asked
        return got
    monkeypatch.setattr(gitsig, "_changes", changes)
    for case in range(24):
        commits = [([], {"AppKata.md": "0\n"})]
        for n in range(1, 30):
            parents = rng.sample(range(n), min(n, rng.choice([1, 1, 1, 2, 2, 3])))
            if rng.random() < 0.5:
                parents[0] = n - 1                  # mostly lines, so that branches get long enough to matter
                parents = list(dict.fromkeys(parents))
            has = dict(commits[rng.choice(parents)][1])              # what one of its parents has,
            if rng.random() < (0.2 if len(parents) > 1 else 0.4):   # or something of its own
                has[rng.choice(files)] = f"{rng.randrange(4)}\n"
            elif rng.random() < 0.1:
                has.pop(".appkata/keys/jo.asc", None)
            commits.append((parents, has))
        under, changed = [], {f: [] for f in files}
        for n, (parents, has) in enumerate(commits):
            under.append({n}.union(*(under[p] for p in parents)))
            for f in files:
                mine = has.get(f)
                if len(parents) < 2:
                    changed[f].append(any(mine != commits[p][1].get(f) for p in parents) if parents else mine is not None)
                else:
                    nothing_new = any(mine == commits[kept][1].get(f) and all(
                        commits[other][1].get(f) == mine or not any(changed[f][c] for c in under[other] - under[kept])
                        for other in parents if other != kept) for kept in parents)
                    changed[f].append(any(mine != commits[p][1].get(f) for p in parents) and not nothing_new)

        def owned(top, f, applied):
            found, seen, todo = set(), set(), [top]
            while todo:
                c = todo.pop()
                if c in seen or c in applied:
                    continue
                seen.add(c)
                if changed[f][c]:
                    found.add(c)
                else:
                    todo += [p for p in commits[c][0] if commits[p][1].get(f) == commits[c][1].get(f)]
            return sorted(found)
        names = imported(str(tmp_path / str(case)), commits)
        # from every commit under the tip for some of them: a merge above `since` is told from `since..tip` where it
        # can be, whatever lies under `since` (#881's review, U01-2)
        widest = max(range(30), key=lambda n: len(under[n]))
        every = [(widest, since) for since in sorted(under[widest])]
        for top, since in [(29, None), (29, 0)] + [(top, rng.choice(sorted(under[top]))) for top in rng.sample(range(10, 30), 6)] + every:
            got = gitsig.Owned(str(tmp_path / str(case)), names[top], "AppKata.md", names[since] if since is not None else "")
            # (a key file that the applied version had and the tip hasn't is judged too: by the commit that removed it)
            had = commits[since][1] if since is not None else {}
            assert got.files == [f for f in reversed(files) if f in commits[top][1] or f in had]
            for f in got.files:
                want = owned(top, f, under[since] if since is not None else set())
                assert sorted(got.owners[f]) == sorted(names[c] for c in want), (case, top, since, f)
                found = [names.index(c) for c in got.owners[f]]         # parents before children
                assert all(a not in under[b] or a == b for k, b in enumerate(found) for a in found[k + 1:])
                several += len(want) > 1
                # and a commit that has the file as the tip has it is built on the owners under it by that way alone:
                # the ones the rule finds from that commit down (`Owned.built`, one pass for all of them)
                for c in got.way(f):
                    assert commits[names.index(c)][1].get(f) == commits[top][1].get(f)
                    assert built_on(got, f, c) <= set(got.owners[f]) & {names[k] for k in under[names.index(c)]}
                    below = owned(names.index(c), f, under[since] if since is not None else set())
                    assert built_on(got, f, c) == {names[k] for k in below}, (case, top, since, f, c)
            asked += 1
    assert asked > 24 * (8 + 15) and min(told.values()) > 50 and several > 5, (asked, told, several)       # both ways, against the same record


# What #881's review found with no test (B2-4): the reading of git's comparison where its answer isn't one for each
# pair asked, and a commit that names one parent twice. How they slipped past: the walk's tests ask what it answers
# for histories git wrote, never what it does with an answer that is short, long or out of step.
@pytest.mark.parametrize("answer", ["a line short", "a line more", "about another commit", "what git said"])
def test_a_comparison_that_isnt_one_answer_for_each_pair_asked_is_an_error_and_never_a_history(tmp_path, monkeypatch, answer):
    file = {"AppKata.md": TABLE + row("Xz", 5)}
    repo = str(tmp_path / "repo")
    names = imported(repo, [([], file), ([0], {"AppKata.md": TABLE + row("Xz", 4)}), ([1], file)])
    real = gitsig.git

    def git(repo, *args, **kw):
        out = real(repo, *args, **kw)
        if "diff-tree" not in args or answer == "what git said":
            return out
        fields = out.split("\0")              # each pair's answer starts with its commit's name (`-z`)
        said = [n for n, field in enumerate(fields) if field in names]
        if answer == "a line short":
            return "\0".join(fields[:said[-1]])
        return out + fields[said[0]] + "\0" if answer == "a line more" else out.replace(names[1], names[2])
    monkeypatch.setattr(gitsig, "git", git)
    if answer == "what git said":
        assert owners(repo, names[2]) == [names[2]] and owners(repo, names[1]) == [names[1]]
        return
    for since in ("", names[0]):
        with pytest.raises(gitsig.GitError, match="git's comparison of the Trust's commits couldn't be read"):
            owners(repo, names[2], since=since)
    with pytest.raises(gitsig.GitError, match="comparison"):          # and nothing is judged by it
        gitsig.judge(repo, names[2], "AppKata.md", names[0], [gitsig.Authority("ssh", SshKeys().fingerprint(0))])


@pytest.mark.parametrize("has", ["its parent's file", "a file of its own"])
def test_a_commit_that_names_one_parent_twice_is_a_change_only_when_it_differs_from_it(tmp_path, has):
    old, new = {"AppKata.md": TABLE + row("Xz", 5)}, {"AppKata.md": TABLE + row("Xz", 0)}
    repo = str(tmp_path / "repo")
    names = imported(repo, [([], old), ([0], old), ([1, 1], old if has == "its parent's file" else new), ([2], old)])
    assert git_(repo, "rev-list", "--parents", "-1", names[2]).stdout.split() == [names[2], names[1], names[1]]
    # (a file of its own: the commit after it put the old file back, and is the owner)
    assert owners(repo, names[3], since=names[0]) == ([] if has == "its parent's file" else [names[3]])
    assert owners(repo, names[3]) == [names[0] if has == "its parent's file" else names[3]]
    assert owners(repo, names[2]) == [names[0] if has == "its parent's file" else names[2]]
    got = gitsig.judge(repo, names[3], "AppKata.md", names[0], [gitsig.Authority("ssh", SshKeys().fingerprint(0))])
    assert (got.verified, got.problem, got.stopped.commit if got.stopped else "") == \
        ((names[0], "", "") if has == "its parent's file" else (names[0], "unsigned", names[3]))


# ---------------------------------------------------------------- merges over the keys folder alone (CR1 #875)
# R10.7.3 holds for the keys folder as for the file, and every merge test above writes the file. The class is "a
# rule said of two things and tested on one": each way a merge chooses is here with the folder alone, in both
# orders of its parents.
KEY_FILE = ".appkata/keys/jo.asc"


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
def test_an_unsigned_merge_that_leaves_a_key_file_out_is_refused(env, parents):
    # A key file is published in a signed commit (a revocation is one), and the merge of an older branch that never
    # had it leaves it out: the publication undone, by a commit nobody signed. A key file the applied version had
    # and the tip hasn't is one of the Trust's files still, owned by the commit that removed it (R10.7.1): here the
    # merge, which chose the side without it (CR1 #875).
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    unrelated(repo, "feature", first, author="Eve", email="eve@x.org")
    write(repo, "a key, revoked\n", KEY_FILE)
    published = devtools.commit(repo, "the key, revoked", ssh_seed=A)
    assert synced(env, tid)["verified_commit"] == published
    git_(repo, "checkout", "-q", "main" if parents == "its own first" else "feature")
    git_(repo, "merge", "--no-ff", "--no-commit", "feature" if parents == "its own first" else "main")
    git_(repo, "rm", "-q", "-f", KEY_FILE)
    m = devtools.commit(repo, "Merge, without the key", author="Eve", email="eve@x.org")
    git_(repo, "checkout", "-q", "main")
    git_(repo, "reset", "-q", "--hard", m)
    assert gitsig.key_files(repo, m) == [] and [path for path, _ in gitsig.key_files(repo, published)] == [KEY_FILE]
    assert gitsig.show(repo, m, "AppKata.md") == gitsig.show(repo, published, "AppKata.md")       # the file is as it was
    got = gitsig.Owned(repo, m, "AppKata.md", published)
    assert (got.removed, got.owners) == ([KEY_FILE], {KEY_FILE: [m], "AppKata.md": []})
    for _ in range(2):
        t = synced(env, tid)
        assert (t["problem"], t["problem_detail"]) == ("unsigned", (
            f"{KEY_FILE} was last changed by commit {m[:7]} (Eve), which isn't signed, and no authority has signed a commit "
            "built on it. Nothing newer is applied."))
        assert t["verified_commit"] == published
    # (a Trust that is added has no version applied: the files it is added with are the tip's)
    assert not sync.preview_trust(Http(), repo.url).error
    said = " ".join(reqdocs.item("R10.7.1").split())
    assert "A key file that the version applied last had and the tip hasn't was removed" in said
    # and an Authority who signs on top answers for it (R10.7.5)
    write(repo, "notes\n", "README.md")
    top = devtools.commit(repo, "read", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", m) and top != m


def key_merge(repo, parents, files, **who):
    """`nadia` merged into main, or main into `nadia` and main moved there, with `files` ({path: text, None for
    a file left out}) written over what git made of the two sides."""
    git_(repo, "checkout", "-q", "main" if parents == "its own first" else "nadia")
    git_(repo, "merge", "--no-ff", "--no-commit", "nadia" if parents == "its own first" else "main", check=False)
    for path, text in files.items():
        if text is None:
            git_(repo, "rm", "-q", "-f", path)
        else:
            write(repo, text, path)
    m = devtools.commit(repo, "Merge", **who)
    git_(repo, "checkout", "-q", "main")
    git_(repo, "reset", "-q", "--hard", m)
    return m


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("keeps", ["its own side's file", "the file from before both", "a file of its own"])
def test_a_merge_that_chooses_or_writes_a_key_file_needs_a_signature(env, parents, keeps):
    # R10.7.3 for a key file as for AppKata.md: each side changed the same key file in a signed commit, so whatever
    # the merge has of it is a choice somebody made, and the merge is that file's owner
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, "jo's key\n", KEY_FILE)
    base = devtools.commit(repo, "jo's key", ssh_seed=A)
    assert synced(env, tid)["verified_commit"] == base
    git_(repo, "checkout", "-q", "-b", "nadia", base)
    write(repo, "jo's key, with a later date\n", KEY_FILE)
    later = devtools.commit(repo, "a later date", ssh_seed=A)
    git_(repo, "checkout", "-q", "main")
    write(repo, "jo's key, revoked\n", KEY_FILE)
    revoked = devtools.commit(repo, "revoked", ssh_seed=A)
    text = {"its own side's file": "jo's key, with a later date\n" if parents == "the other one first" else "jo's key, revoked\n",
            "the file from before both": "jo's key\n", "a file of its own": "jo's key, neither\n"}[keeps]
    m = key_merge(repo, parents, {KEY_FILE: text}, **FORGE)
    assert owners(repo, m, KEY_FILE, base) == [m] and owners(repo, m, since=base) == [] and later != revoked
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"]) == ("unsigned", (
        f"{KEY_FILE} was last changed by commit {m[:7]} (Forge), which isn't signed, and no authority has signed a commit "
        "built on it. Nothing newer is applied."))
    assert t["verified_commit"] == base
    assert sync.preview_trust(Http(), repo.url).error == \
        f"The commit that last changed {KEY_FILE} ({m[:7]}) isn't signed, and no signed commit is built on it. A Trust needs signed changes."
    git_(repo, "reset", "-q", "--hard", revoked)        # the same merge, signed by the Authority
    git_(repo, "branch", "-f", "nadia", later)
    m = key_merge(repo, "its own first", {KEY_FILE: text}, ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", m)


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("keeps", ["both sides' files", "its own side's file alone", "neither side's file"])
def test_a_merge_that_takes_each_key_file_as_the_side_that_changed_it_has_it_needs_no_signature(env, parents, keeps):
    # Each side published a key file of its own in a signed commit. Of each file the merge has what one parent has,
    # and the other parent brought no change to that file: the merge brings nothing new to either, and each file's
    # owner is the commit that published it (R10.7.3, said of each file by itself). A file the merge leaves out was
    # never part of a version applied, and isn't one of the Trust's files. Under the walk the folder was one thing,
    # and this merge "joined two changes" of it.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    git_(repo, "checkout", "-q", "-b", "nadia", first)
    write(repo, "nadia's key\n", ".appkata/keys/nadia.asc")
    nadia = devtools.commit(repo, "nadia's key", ssh_seed=A)
    git_(repo, "checkout", "-q", "main")
    write(repo, "jo's key\n", KEY_FILE)
    jo = devtools.commit(repo, "jo's key", ssh_seed=A)
    mine, theirs = (KEY_FILE, ".appkata/keys/nadia.asc") if parents == "its own first" else (".appkata/keys/nadia.asc", KEY_FILE)
    dropped = {"both sides' files": [], "its own side's file alone": [theirs], "neither side's file": [mine, theirs]}[keeps]
    m = key_merge(repo, parents, {path: None for path in dropped}, **FORGE)
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    by = {KEY_FILE: [jo], ".appkata/keys/nadia.asc": [nadia]}
    assert got.owners == {"AppKata.md": [], **{path: by[path] for path in by if path not in dropped}}
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"]) == ("", "")
    # recorded at the owner, and for two owners at the merge that joined them (R10.7.2)
    assert t["verified_commit"] == {"both sides' files": m, "its own side's file alone": by[mine][0], "neither side's file": first}[keeps]
    assert not sync.preview_trust(Http(), repo.url).error


@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
def test_the_merge_button_needs_no_signature_where_only_the_keys_folder_changed_meanwhile(env, parents):
    # unrelated work from before the folder's last change, and a branch's signed change to the folder brought into
    # a main line that didn't change it: neither merge brings anything new to the folder
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    unrelated(repo, "feature", first, author="Eve", email="eve@x.org")
    write(repo, "jo's key\n", KEY_FILE)
    jo = devtools.commit(repo, "jo's key", ssh_seed=A)
    m = joined(repo, ["feature"], parents, **FORGE)
    assert owners(repo, m, KEY_FILE, first) == [jo] and owners(repo, m, since=first) == []
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", jo)
    git_(repo, "checkout", "-q", "-b", "nadia", m)
    write(repo, "nadia's key\n", ".appkata/keys/nadia.asc")
    nadia = devtools.commit(repo, "nadia's key", ssh_seed=A)
    git_(repo, "checkout", "-q", "main")
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes")
    m = joined(repo, ["nadia"], parents, **FORGE)
    assert owners(repo, m, ".appkata/keys/nadia.asc", jo) == [nadia] and owners(repo, m, KEY_FILE, jo) == []
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", nadia)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.commit, p.start or p.commit) == (nadia, nadia), p.error
    assert "What this section says holds for `AppKata.md` and for each key file alike." in " ".join(reqdocs.item("R10.7.3").split())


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
    back = tip(repo)
    assert owners(repo, back, since=veto) == [back]           # the merge is the owner, though it wrote nothing of its own
    t = synced(env, tid)
    # the old file is the one the Authority signed at `first`: that commit isn't built on the merge, and vouches
    # for nothing of it (R10.7.5)
    assert gitsig.show(repo, back, "AppKata.md") == gitsig.show(repo, first, "AppKata.md")
    assert t["problem"] == "unsigned" and back[:7] in t["problem_detail"]
    assert t["verified_commit"] == veto and rows(db, tid)["Xz"]["trust"] == 0
    # an Authority who changes the file on top of it is its owner from then on, and answers for all of it (R10.7.5)
    write(repo, TABLE + row("Xz", 5) + row("Krita", 5))
    krita = devtools.commit(repo, "Krita", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", krita) and rows(db, tid)["Xz"]["trust"] == 5
    r = " ".join(reqdocs.item("R10.7.3").split())
    assert "leaves out a merge that kept an older parent's file; AppKata's doesn't" in r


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
    # R10.7.1, and the same commits as a sync walks: a merge that wrote the file is the last one that changed it,
    # so it is the one that must be signed, and the one a sync starts from
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    side(repo, "veto", first, TABLE + row("Xz", 0), "Trust 0 for xz", ssh_seed=A)
    write(repo, TABLE + row("Xz", 5) + row("Krita", 5))
    devtools.commit(repo, "Krita", ssh_seed=A)
    git_(repo, "branch", "before")
    both = TABLE + row("Xz", 0) + row("Krita", 5)
    m = merge(repo, "veto", text=both, author="Forge", email="noreply@forge.example")
    p = sync.preview_trust(Http(), repo.url)
    assert "isn't signed" in p.error and m[:7] in p.error, p.error

    git_(repo, "reset", "-q", "--hard", "before")
    m = merge(repo, "veto", text=both, ssh_seed=A)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and p.commit == m, (p.error, p.commit)
    tid = sync.add_trust(db, p, root)
    t = synced(env, tid)
    assert t["problem"] == "" and t["verified_commit"] == m and rows(db, tid)["Xz"]["trust"] == 0


# ---------------------------------------------------------------- two commits that each changed the file last (#839's review, P1-3)
# Two branches each bring AppKata.md to the same text and a merge that changes nothing joins them: both commits
# changed the file last. Adding a Trust checked the one git happened to list last, which the order of the merge's
# parents sets. How it slipped past: #227's tests of Add trust had one last change, a merge that wrote the file.
# The class is "an answer taken from one of several equals", so each test below runs with both orders.
def twice(repo, second, parents, before=None):
    """`first` signed by A, then two commits on two branches that each bring the file to Trust 1, the first
    signed by A and the second as `second` says, joined by an unsigned merge that changes nothing, its parents
    in the order `parents` names. `before` is an older commit on the second one's branch. (first, c, d, the merge)."""
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    git_(repo, "checkout", "-q", "-b", "other")
    if before:
        write(repo, TABLE + row("Xz", 3))
        devtools.commit(repo, "an older change", **before)
    write(repo, TABLE + row("Xz", 1))
    d = devtools.commit(repo, "Trust 1, again", **second)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 1))
    c = devtools.commit(repo, "Trust 1", ssh_seed=A)
    if parents == "the other one first":
        git_(repo, "checkout", "-q", "other")
        merge(repo, "main")
        git_(repo, "checkout", "-q", "main")
        git_(repo, "reset", "-q", "--hard", "other")
    else:
        merge(repo, "other")
    return first, c, d, tip(repo)


ORDERS = pytest.mark.parametrize("parents", ["its own first", "the other one first"])


@ORDERS
def test_adding_a_trust_checks_every_commit_that_last_changed_the_file(env, parents):
    repo, db, root = env
    first, c, d, m = twice(repo, {}, parents)                         # the second one isn't signed
    assert set(owners(repo, m)) == {c, d}
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == (f"The commit that last changed AppKata.md ({d[:7]}) isn't signed, and no signed commit is built on it. "
                       "A Trust needs signed changes."), p.error
    assert not p.signers
    assert "A file with several owners (R10.7.3) needs each of them covered" in " ".join(reqdocs.item("R10.7.1").split())
    assert "Each of them must pass: none stands for the others" in " ".join(reqdocs.item("R10.7.3").split())


@ORDERS
@pytest.mark.parametrize("before", [None, {}], ids=["", "over an older unsigned change"])
def test_a_trust_added_at_two_last_changes_has_both_signers_and_its_first_sync_has_nothing_to_say(env, parents, before):
    repo, db, root = env
    first, c, d, m = twice(repo, {"ssh_seed": B}, parents, before)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error, p.error
    assert {s["fingerprint"]: s["commit"] for s in p.signers} == {SshKeys().fingerprint(0): c, SshKeys().fingerprint(1): d}
    assert p.commit in (c, d)                       # a signed commit is the one shown
    tid = sync.add_trust(db, p, root)
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", m) and rows(db, tid)["Xz"]["trust"] == 1
    write(repo, TABLE + row("Xz", 2))               # and the Trust goes on from there
    nxt = devtools.commit(repo, "next", ssh_seed=B)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", nxt) and rows(db, tid)["Xz"]["trust"] == 2


@ORDERS
def test_an_import_checks_every_commit_that_last_changed_the_file(env, parents):
    from appkata_core import transfer
    repo, db, root = env
    first, c, d, m = twice(repo, {"ssh_seed": B}, parents)
    keys = SshKeys()
    both = [{"kind": "ssh", "fingerprint": keys.fingerprint(who), "key": keys.key(who)} for who in (0, 1)]
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": both[:1]}]}, root)
    assert out["trusts"] == 0 and out["problems"] == [f"Reviews: the latest change of AppKata.md ({d[:7]}) isn't signed by one of its authorities"]
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": both}]}, root)
    assert out["trusts"] == 1 and not out["problems"], out
    tid = db.one("SELECT id FROM trusts")["id"]
    # each of the two is the last commit its signer signed that was applied (R7.6.4; #881's review, D3-2)
    assert {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities")} == {keys.fingerprint(0): c, keys.fingerprint(1): d}
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", m) and rows(db, tid)["Xz"]["trust"] == 1


# With several last changes the Trust started at the branch's tip, whatever commit that was: one about anything, by
# anybody, which its author may amend and push again as nobody may a commit of the file's history. It was then no
# ancestor of the branch, and every sync said the history was rewritten (#839's review, B2-2). How it slipped
# past: P1-3's tests added the Trust with the merge at the tip. The class is "a place in the history kept that the
# file's history doesn't hold in place", so the tests put a commit on top and rewrite it, for each way a Trust starts.
def amended(repo):
    """The tip made again with another message (what `git commit --amend` and a forced push do); the new tip."""
    git_(repo, "commit", "-q", "--amend", "--allow-empty", "-m", "docs: notes, reworded")
    return tip(repo)


@ORDERS
@pytest.mark.parametrize("how", ["added", "imported"])
def test_a_trust_started_at_several_last_changes_goes_on_when_a_commit_above_them_is_rewritten(env, parents, how):
    from appkata_core import transfer
    repo, db, root = env
    first, c, d, m = twice(repo, {"ssh_seed": B}, parents)
    write(repo, "notes\n", "NOTES.md")
    top = devtools.commit(repo, "docs: notes")                        # unsigned, and not about AppKata.md
    assert gitsig.Owned(repo, top, "AppKata.md").start() == m and set(owners(repo, top)) == {c, d}
    if how == "added":
        tid = sync.add_trust(db, sync.preview_trust(Http(), repo.url), root)
    else:
        keys = SshKeys()
        both = [{"kind": "ssh", "fingerprint": keys.fingerprint(who), "key": keys.key(who)} for who in (0, 1)]
        out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": both}]}, root)
        assert out["trusts"] == 1 and not out["problems"], out
        tid = db.one("SELECT id FROM trusts")["id"]
    assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == m        # the merge that joined them
    assert amended(repo) != top
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", m) and rows(db, tid)["Xz"]["trust"] == 1
    write(repo, TABLE + row("Xz", 2))
    nxt = devtools.commit(repo, "next", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("", nxt) and rows(db, tid)["Xz"]["trust"] == 2
    # a rewrite of what the Trust stands on is still one (R10.7.2)
    git_(repo, "reset", "-q", "--hard", c)
    t = synced(env, tid)
    assert t["problem"] == "rewritten" and t["verified_commit"] == nxt and rows(db, tid)["Xz"]["trust"] == 2


def test_a_trust_starts_where_its_last_changes_are_all_joined_whichever_merge_did_it_first(env):
    # the two last changes joined twice, by two merges that a third joins: neither of the two is before the
    # other, so the start is the commit that has both, whichever way round its parents are
    repo, db, root = env
    first, c, d, m1 = twice(repo, {"ssh_seed": B}, "its own first")
    git_(repo, "checkout", "-q", "-b", "again", d)
    m2 = merge(repo, c)
    for mine, theirs in ((m1, m2), (m2, m1)):
        git_(repo, "checkout", "-q", "-B", "main", mine)
        m3 = merge(repo, theirs)
        write(repo, "notes\n", "NOTES.md")
        top = devtools.commit(repo, "docs: notes")
        start = gitsig.Owned(repo, top, "AppKata.md").start()
        assert (start, set(owners(repo, top))) == (m3, {c, d})
        assert gitsig.show(repo, start, "AppKata.md") == gitsig.show(repo, top, "AppKata.md")
        assert owners(repo, top, since=start) == []
    assert gitsig.Owned(repo, m1, "AppKata.md").start() == m1 and gitsig.Owned(repo, c, "AppKata.md").start() == c and owners(repo, c) == [c]


def test_one_commit_is_the_last_change_when_the_others_are_under_it(env):
    # a merge that wrote the file is the one last change (the test above this section), and so is a commit
    # built on another: only commits that no other change is built on count
    repo, db, root = env
    first, c, d, m = twice(repo, {"ssh_seed": B}, "its own first")
    assert owners(repo, c) == [c] and owners(repo, first) == [first]
    write(repo, TABLE + row("Xz", 2))
    nxt = devtools.commit(repo, "next", ssh_seed=A)
    assert owners(repo, nxt) == [nxt]
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and p.commit == nxt and [s["commit"] for s in p.signers] == [nxt]


# ---------------------------------------------------------------- each outcome of a walk, with each kind of key (CR1 #255)
needs_gpg = pytest.mark.skipif(not shutil.which("gpg"), reason="gpg not installed")


def gpg(home, *args, input=None):
    return subprocess.run(["gpg", "--batch", "--quiet", *args], env={**os.environ, "GNUPGHOME": home}, input=input,
                          capture_output=True, text=True, check=True).stdout


@pytest.fixture
def gnupg(tmp_path):
    """A gpg home of the test's own, and its agent stopped afterward."""
    home = str(tmp_path / "gnupg")
    yield home
    if os.path.isdir(home) and shutil.which("gpgconf"):
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": home}, capture_output=True)


class SshKeys:
    kind = "ssh"

    def __init__(self):
        self.seeds = [A, B]

    def fingerprint(self, who):
        return sshsig.fingerprint(devtools.ed25519_pub_blob(self.seeds[who]))

    def key(self, who):
        return devtools.ssh_key_line(self.seeds[who])

    def commit(self, repo, message, who=0):
        return devtools.commit(repo, message, ssh_seed=self.seeds[who])


class GpgKeys:
    kind = "gpg"

    def __init__(self, home):
        self.home = home
        self.made = [devtools.gpg_keygen(home, uid) for uid in ("Jo <jo@desk.coop>", "Nadia <nadia@desk.coop>")]

    def fingerprint(self, who):
        return self.made[who][0]

    def key(self, who):
        return self.made[who][1]

    def commit(self, repo, message, who=0):
        return devtools.commit(repo, message, gpg_key=self.made[who][0], gnupghome=self.home)


@pytest.fixture(params=["ssh", pytest.param("gpg", marks=needs_gpg)])
def keys(request, gnupg):
    """Two signers of one kind of key: 0 is the Trust's Authority, 1 is somebody else."""
    return SshKeys() if request.param == "ssh" else GpgKeys(gnupg)


def authority(keys, who=0, **state):
    return gitsig.Authority(keys.kind, keys.fingerprint(who), keys.key(who), **state)


def started(env, keys):
    """The repository with the Authority's first commit, the one a Trust was added at."""
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    return repo, keys.commit(repo, "first")


def tip(repo):
    return git_(repo, "rev-parse", "HEAD").stdout.strip()


def second_authority(db, tid):
    """One more enabled Authority of the Trust, with the SSH key of seed B: who signs a change to the keys
    folder that the test's own Authority can't (its key has expired, or is the one the change is about)."""
    keys = SshKeys()
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,1,0)",
         (tid, "ssh", keys.fingerprint(1), keys.key(1)))
    return {"ssh_seed": B}


def resign(repo, text):
    """HEAD's commit with another AppKata.md under the signature it had: what a signature is there to catch."""
    write(repo, text)
    tree = git_(repo, "write-tree").stdout.strip().encode()
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", "HEAD"], capture_output=True, check=True).stdout
    forged = subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], capture_output=True, check=True,
                            input=re.sub(rb"\Atree [0-9a-f]+", b"tree " + tree, raw)).stdout.decode().strip()
    git_(repo, "update-ref", "HEAD", forged)
    return forged


def test_judging_checks_the_commit_that_last_changed_the_file_and_no_other(env, keys):
    repo, first = started(env, keys)
    write(repo, "notes\n", "README.md")
    devtools.commit(repo, "notes, by anyone")                 # unsigned, and not a change to the file
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second")
    write(repo, "more notes\n", "README.md")
    devtools.commit(repo, "more notes")
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, [authority(keys)])
    assert (adv.verified, adv.problem, adv.stopped) == (second, "", None)
    assert [c.commit for c in adv.checks] == [second] and adv.checks[0].status == "good"
    assert adv.checks[0].signer.kind == keys.kind and adv.checks[0].signer.fingerprint == keys.fingerprint(0)
    assert gitsig.judge(repo, tip(repo), "AppKata.md", second, [authority(keys)]).checks == []
    # an earlier change decides nothing, whoever made it: the file and the commit that last changed it are the record
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "unsigned", author="Eve", email="eve@x.org")
    write(repo, TABLE + row("Xz", 3))
    third = keys.commit(repo, "over it")
    adv = gitsig.judge(repo, third, "AppKata.md", second, [authority(keys)])
    assert (adv.verified, adv.problem, [c.commit for c in adv.checks]) == (third, "", [third])
    assert "A commit that changed a file earlier decides nothing" in " ".join(reqdocs.item("R10.7").split())


def test_a_trust_halts_at_an_unsigned_owner_and_applies_nothing_of_that_tip(env, keys):
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second")
    write(repo, TABLE + row("Xz", 0))
    unsigned = devtools.commit(repo, "unsigned", author="Eve", email="eve@x.org")
    adv = gitsig.judge(repo, unsigned, "AppKata.md", first, [authority(keys)])
    assert (adv.verified, adv.problem, adv.file) == (first, "unsigned", "AppKata.md")      # the signed change under it isn't applied either
    assert adv.stopped.commit == unsigned and adv.stopped.author == "Eve" and adv.stopped.signer is None
    assert [c.commit for c in adv.checks] == [unsigned] and adv.applied == [] and second != first
    assert "A Trust is applied whole or not at all" in " ".join(reqdocs.item("R10.7").split())


def test_a_trust_halts_at_a_signer_who_is_no_authority(env, keys):
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    theirs = keys.commit(repo, "by somebody else", who=1)
    for authorities in ([authority(keys)], [authority(keys), authority(keys, 1, pending=True)]):     # R7.6.6: pending is unknown
        adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, authorities)
        assert adv.stopped.commit == theirs and adv.stopped.signer.fingerprint == keys.fingerprint(1)
        # an SSH signature carries its key; an OpenPGP one names it, and is checked once the key is there. Until
        # then nothing is verified and nobody is a new signer (R10.8, CR1 #288)
        checked = keys.kind == "ssh" or len(authorities) == 2
        assert (adv.verified, adv.problem, adv.stopped.status) == (first, "unknown-signer" if checked else "no-key",
                                                                   "good" if checked else "nokey")


def test_a_trust_halts_at_a_disabled_authority(env, keys):
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    theirs = keys.commit(repo, "by the disabled one", who=1)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, [authority(keys), authority(keys, 1, enabled=False)])
    assert (adv.verified, adv.problem, adv.stopped.commit) == (first, "disabled", theirs)
    # R10.7: an owner that is already applied isn't judged again, whatever became of its signer since
    assert gitsig.judge(repo, tip(repo), "AppKata.md", theirs, [authority(keys), authority(keys, 1, enabled=False)]).problem == ""


def test_a_trust_halts_at_a_signature_that_does_not_match(env, keys):
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "second")
    forged = resign(repo, TABLE + row("Xz", 4) + row("Evil", 5))
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, [authority(keys)])
    assert (adv.verified, adv.problem) == (first, "bad")
    assert adv.stopped.commit == forged and adv.stopped.status == "bad" and adv.stopped.reason
    if keys.kind == "ssh":       # an SSH signature carries the key it claims to be by
        assert adv.stopped.signer.fingerprint == keys.fingerprint(0)
    else:                        # gpg names a bad signature's key only by its short id
        assert adv.stopped.signer is None and adv.stopped.reason == "the signature doesn't match"


def test_an_ssh_fingerprint_that_differs_only_in_case_is_another_key(env):
    # CR1 #876: an SSH fingerprint is base64, where "a" and "A" are different digits. The walk and an import
    # compared every fingerprint in capitals, so such a key was the Authority; Add trust already kept them apart.
    repo, db, root = env
    keys = SshKeys()
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second")
    fpr = keys.fingerprint(0)
    other = fpr[:7] + fpr[7:].swapcase()
    assert fpr.startswith("SHA256:") and other != fpr and other.upper() == fpr.upper()
    adv = gitsig.judge(repo, second, "AppKata.md", first, [gitsig.Authority("ssh", other)])
    assert (adv.verified, adv.problem, adv.stopped.commit) == (first, "unknown-signer", second)          # it was verified
    adv = gitsig.judge(repo, second, "AppKata.md", first, [gitsig.Authority("ssh", other, enabled=False)])
    assert (adv.verified, adv.problem) == (first, "unknown-signer")                                      # nor is it that one, disabled
    adv = gitsig.judge(repo, second, "AppKata.md", first, [gitsig.Authority("ssh", fpr)])
    assert (adv.verified, adv.problem) == (second, "")
    assert gitsig.same_key("ssh", other) != gitsig.same_key("ssh", fpr) and gitsig.same_key("gpg", "ab12") == gitsig.same_key("gpg", "AB12")
    assert "An SSH fingerprint is compared as it is written" in " ".join(reqdocs.item("R10.7").split())


def test_an_import_takes_no_ssh_key_for_an_authoritys_by_a_fingerprint_that_differs_in_case(env):
    from appkata_core import transfer
    repo, db, root = env
    keys = SshKeys()
    repo, first = started(env, keys)
    fpr = keys.fingerprint(0)
    other = fpr[:7] + fpr[7:].swapcase()
    mine = {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [{"kind": "ssh", "fingerprint": other, "key": keys.key(0)}]}]}
    out = transfer.apply(db, Http(), mine, root)
    assert (out["trusts"], out["problems"]) == (0, [f"Reviews: the latest change of AppKata.md ({first[:7]}) isn't signed by one of its authorities"])      # it was added
    mine["trusts"][0]["authorities"][0]["fingerprint"] = fpr
    out = transfer.apply(db, Http(), mine, root)
    assert (out["trusts"], out["problems"]) == (1, []), out


@needs_gpg
def test_an_openpgp_fingerprint_is_the_same_key_in_either_case(env, gnupg):
    # the other half of CR1 #876: hex digits, which gpg writes in capitals and people in either
    from appkata_core import transfer
    repo, db, root = env
    keys = GpgKeys(gnupg)
    repo, first = started(env, keys)
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second")
    fpr = keys.fingerprint(0)
    assert fpr.lower() != fpr
    adv = gitsig.judge(repo, second, "AppKata.md", first, [gitsig.Authority("gpg", fpr.lower(), keys.key(0))])
    assert (adv.verified, adv.problem) == (second, "")
    mine = {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [{"kind": "gpg", "fingerprint": fpr.lower(), "key": keys.key(0)}]}]}
    out = transfer.apply(db, KeyServer(), mine, root)
    assert (out["trusts"], out["problems"]) == (1, []), out


def test_judging_refuses_a_history_without_the_verified_commit(env, keys):
    repo, first = started(env, keys)
    git_(repo, "checkout", "-q", "--orphan", "other")
    write(repo, TABLE + row("Xz", 0))
    keys.commit(repo, "a new first commit")
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, [authority(keys)])
    assert (adv.verified, adv.problem, adv.checks, adv.stopped) == (first, "rewritten", [], None)      # R10.7.2


def test_a_bad_ssh_signature_in_a_trusts_history_is_refused_with_its_reason(env):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", ssh_seed=A)
    forged = resign(repo, TABLE + row("Xz", 4) + row("Evil", 5))
    t = synced(env, tid)
    assert t["problem"] == "bad" and forged[:7] in t["problem_detail"] and t["verified_commit"] == first
    assert set(rows(db, tid)) == {"Xz"} and rows(db, tid)["Xz"]["trust"] == 5


# ---------------------------------------------------------------- what gpg says of a signature (CR1 #255)
def checked(repo, *keys):
    return gitsig.check_commit(repo, tip(repo), list(keys))


@needs_gpg
def test_an_openpgp_signature_is_checked_only_against_the_keys_given(env, gnupg):
    repo = env[0]
    fpr, pub = devtools.gpg_keygen(gnupg, "Mara Lindqvist <mara@lindqvist.se>")
    _, other_pub = devtools.gpg_keygen(gnupg, "Nadia <nadia@desk.coop>")
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", author="M", email="m@example.org", gpg_key=fpr, gnupghome=gnupg)
    for given in ([], [other_pub]):               # the key isn't known: the signature names it, and proves nothing yet
        chk = checked(repo, *given)
        assert (chk.status, chk.signer.kind, chk.signer.fingerprint) == ("nokey", "gpg", fpr), given
        assert chk.reason == "the signing key isn't known"
    chk = checked(repo, other_pub, pub)
    assert (chk.status, chk.signer.fingerprint, chk.reason) == ("good", fpr, "")
    assert (chk.signer.name, chk.signer.email) == ("Mara Lindqvist", "mara@lindqvist.se")       # the key's, not the commit's
    assert (chk.author, chk.author_email) == ("M", "m@example.org")


@needs_gpg
def test_a_commit_signed_by_an_expired_openpgp_key_is_bad(env, gnupg, tmp_path, monkeypatch):
    repo = env[0]
    os.makedirs(gnupg, mode=0o700)
    then = ["--faked-system-time", "20200101T000000"]
    gpg(gnupg, *then, "--passphrase", "", "--quick-gen-key", "Old <old@example.org>", "ed25519", "sign", "1y")
    fpr = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:"))
    pub = gpg(gnupg, "--armor", "--export", fpr)
    wrapper = tmp_path / "gpg-then"                # git signs with a gpg whose clock is in the key's year
    wrapper.write_text('#!/bin/sh\nexec gpg --faked-system-time 20200601T000000 "$@"\n')
    wrapper.chmod(0o755)
    write(repo, TABLE + row("Xz", 5))
    with monkeypatch.context() as m:
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "gpg.program"), ("GIT_CONFIG_VALUE_0", str(wrapper))):
            m.setenv(name, value)
        devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    chk = checked(repo, pub)
    assert (chk.status, chk.reason, chk.signer.fingerprint) == ("bad", "the signing key has expired", fpr)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", "", [gitsig.Authority("gpg", fpr, pub)])
    assert (adv.verified, adv.problem) == ("", "bad")


@needs_gpg
def test_a_commit_signed_by_a_revoked_openpgp_key_is_bad(env, gnupg):
    repo = env[0]
    fpr, pub = devtools.gpg_keygen(gnupg, "Gone <gone@example.org>")
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    assert checked(repo, pub).status == "good"
    with open(os.path.join(gnupg, "openpgp-revocs.d", fpr + ".rev")) as f:        # gpg makes it with the key
        gpg(gnupg, "--import", input=f.read().replace(":-----BEGIN", "-----BEGIN"))
    revoked = gpg(gnupg, "--armor", "--export", fpr)
    chk = checked(repo, revoked)
    assert (chk.status, chk.reason, chk.signer.fingerprint) == ("bad", "the signing key was revoked", fpr)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", "", [gitsig.Authority("gpg", fpr, revoked)])
    assert (adv.verified, adv.problem) == ("", "bad")


@needs_gpg
def test_a_commit_signed_by_a_subkey_is_its_main_keys(env, gnupg):
    repo = env[0]
    fpr, _ = devtools.gpg_keygen(gnupg, "Sub <sub@example.org>")
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    fprs = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")]
    assert fprs[0] == fpr and len(fprs) == 2
    pub = gpg(gnupg, "--armor", "--export", fpr)
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", gpg_key=fprs[1] + "!", gnupghome=gnupg)
    chk = checked(repo, pub)
    assert (chk.status, chk.signer.fingerprint) == ("good", fpr)          # the Authority is the main key (R10.7.1)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", "", [gitsig.Authority("gpg", fpr, pub)])
    assert (adv.verified, adv.problem) == (tip(repo), "")


def test_an_openpgp_signature_without_gpg_is_a_key_that_is_not_known(env, monkeypatch):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first")
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", "HEAD"], capture_output=True, check=True).stdout
    head, _, body = raw.partition(b"\n\n")
    signed = head + b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n iHUEABYKAB0=\n -----END PGP SIGNATURE-----\n\n" + body
    new = subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], input=signed, capture_output=True,
                         check=True).stdout.decode().strip()
    git_(repo, "update-ref", "HEAD", new)
    monkeypatch.setattr(gitsig, "gpg_program", lambda: "")
    chk = checked(repo)
    assert (chk.status, chk.signer, chk.reason) == ("nokey", None, "gpg isn't installed")
    adv = gitsig.judge(repo, new, "AppKata.md", "", [])
    assert (adv.verified, adv.problem, adv.stopped.commit) == ("", "bad", new)      # nobody is named, so nobody to trust


def test_a_signature_of_no_known_format_is_bad(env):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first")
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", "HEAD"], capture_output=True, check=True).stdout
    head, _, body = raw.partition(b"\n\n")
    signed = head + b"\ngpgsig -----BEGIN SIGNED MESSAGE-----\n MIIB\n -----END SIGNED MESSAGE-----\n\n" + body      # X.509
    new = subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], input=signed, capture_output=True,
                         check=True).stdout.decode().strip()
    chk = gitsig.check_commit(repo, new)
    assert (chk.status, chk.signer, chk.reason) == ("bad", None, "signature must be SSH or OpenPGP")


# ---------------------------------------------------------------- an SSH signature that can't be read (CR1 #229)
def ssh_string(b):
    return len(b).to_bytes(4, "big") + b


def armored(blob):
    import base64
    return (sshsig.ARMOR_BEGIN + "\n" + base64.b64encode(blob).decode() + "\n" + sshsig.ARMOR_END).encode()


def sshsig_blob(key_type=b"ssh-ed25519", namespace=b"git", hash_name=b"sha512", signature_type=b"ssh-ed25519"):
    """An SSH signature's fields in their order (PROTOCOL.sshsig), each one whatever its writer likes."""
    key = ssh_string(key_type) + ssh_string(b"\x01" * 32)
    return (b"SSHSIG" + (1).to_bytes(4, "big") + ssh_string(key) + ssh_string(namespace) + ssh_string(b"") + ssh_string(hash_name)
            + ssh_string(ssh_string(signature_type) + ssh_string(b"\x02" * 64)))


def with_signature(repo, signature):
    """HEAD's commit with `signature` as its gpgsig header: what anyone who can push a commit can write."""
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", "HEAD"], capture_output=True, check=True).stdout
    head, _, body = raw.partition(b"\n\n")
    signed = head + b"\ngpgsig " + signature.replace(b"\n", b"\n ") + b"\n\n" + body
    new = subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], input=signed, capture_output=True,
                         check=True).stdout.decode().strip()
    git_(repo, "update-ref", "HEAD", new)
    return new


NOT_TEXT = b"\xff\xfe"
ARMOR = (sshsig.ARMOR_BEGIN + "\n%s\n" + sshsig.ARMOR_END).encode()
UNREADABLE = {
    "one character of base64": ARMOR % b"A",                          # the finding's first: binascii.Error
    "five characters of base64": ARMOR % b"U1NIU",
    "no base64 at all": ARMOR % b"!!!!",
    "nothing inside": ARMOR % b"",
    "no end line": (sshsig.ARMOR_BEGIN + "\nU1NIU0lH").encode(),
    "cut short": armored(sshsig_blob()[:40]),
    "a namespace that isn't text": armored(sshsig_blob(namespace=NOT_TEXT)),      # the finding's second: UnicodeDecodeError
    "a hash name that isn't text": armored(sshsig_blob(hash_name=NOT_TEXT)),
    "a signature type that isn't text": armored(sshsig_blob(signature_type=NOT_TEXT)),
    "a key type that isn't text": armored(sshsig_blob(key_type=NOT_TEXT)),
    "another version": armored(sshsig_blob().replace(b"SSHSIG\x00\x00\x00\x01", b"SSHSIG\x00\x00\x00\x02", 1)),
}


@pytest.mark.parametrize("signature", UNREADABLE.values(), ids=UNREADABLE.keys())
def test_an_ssh_signature_that_cannot_be_read_is_a_bad_signature(env, signature):
    # R10.8: such a change is not applied and its Trust shows a warning. CR1 #229: sshsig raised what
    # check_commit didn't catch (binascii.Error, UnicodeDecodeError), so the sync of every Trust and app ended there
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second")
    hostile = with_signature(repo, signature)
    chk = gitsig.check_commit(repo, hostile)
    assert chk.status == "bad" and chk.reason and "codec" not in chk.reason and "base64" not in chk.reason, chk
    adv = gitsig.judge(repo, hostile, "AppKata.md", first, [gitsig.Authority("ssh", sshsig.fingerprint(devtools.ed25519_pub_blob(A)))])
    assert (adv.verified, adv.problem, adv.stopped.commit) == (first, "bad", hostile)
    t = synced(env, tid)
    assert t["problem"] == "bad" and hostile[:7] in t["problem_detail"] and t["verified_commit"] == first
    assert rows(db, tid)["Xz"]["trust"] == 5
    p = sync.preview_trust(Http(), repo.url)                 # and Add trust gets its answer (the dialog waited for ever)
    assert "couldn't be verified" in p.error and not p.signers


# #1038's review, P1-6: the test above takes any reason, so a signature cut short said "truncated SSH signature" in a
# Trust's problem and one without its last line "not an SSH signature", where R10.8 lists "the signature can't be read".
@pytest.mark.parametrize("what", [name for name in UNREADABLE if name != "another version"])
def test_an_ssh_signature_that_cannot_be_read_says_so_in_the_trusts_problem_and_add_trusts_message(env, what):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second")
    hostile = with_signature(repo, UNREADABLE[what])
    chk = gitsig.check_commit(repo, hostile)
    assert (chk.status, chk.reason) == ("bad", "the signature can't be read")
    t = synced(env, tid)
    assert t["problem_detail"] == f"Commit {hostile[:7]}, which last changed AppKata.md: the signature can't be read. Nothing newer is applied."
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == f"The signature on {hostile[:7]}, which last changed AppKata.md, couldn't be verified: the signature can't be read."
    r = " ".join(reqdocs.item("R10.8").split())
    assert "and one that can't be read at all (cut short, or not what its format asks)" in r and "the signature doesn't match, the signature can't be read, signature must be SSH or OpenPGP, or one of" in r


@pytest.mark.parametrize("error", [ValueError("not a number"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
                                   __import__("struct").error("unpack requires a buffer of 4 bytes")], ids=lambda e: type(e).__name__)
def test_a_verifier_that_fails_on_a_signature_makes_it_a_bad_one(env, monkeypatch, error):
    # check_commit's own net, whatever sshsig lets through: the signature's bytes are their writer's choice
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    c = devtools.commit(repo, "first", ssh_seed=A)

    def fails(*args):
        raise error
    monkeypatch.setattr(sshsig, "verify", fails)
    chk = gitsig.check_commit(repo, c)
    assert (chk.status, chk.reason) == ("bad", "the signature can't be read")
    assert chk.signer.fingerprint == sshsig.fingerprint(devtools.ed25519_pub_blob(A))        # the key it claims to be by
    monkeypatch.setattr(sshsig, "signer_blob", fails)
    chk = gitsig.check_commit(repo, c)
    assert (chk.status, chk.reason, chk.signer) == ("bad", "the signature can't be read", None)


@pytest.mark.parametrize("key_type", ["ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com", "ssh-dss"])
def test_a_signature_by_an_ssh_key_of_a_type_that_is_not_checked_is_not_applied_and_names_no_signer(env, key_type):
    # R10.7 (CR1 #169): Ed25519, RSA and ECDSA P-256 are checked; any other key's signature can't be verified, so
    # the change is not applied (R10.8) and the key can't become an Authority, when following a Trust or adding one
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second")
    theirs = with_signature(repo, armored(sshsig_blob(key_type=key_type.encode(), signature_type=key_type.encode())))
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("bad", first) and rows(db, tid)["Xz"]["trust"] == 5
    assert t["problem_detail"] == f"Commit {theirs[:7]}, which last changed AppKata.md: key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256. Nothing newer is applied."
    assert [a["pending"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))] == [0]     # the first one alone
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == f"The signature on {theirs[:7]}, which last changed AppKata.md, couldn't be verified: key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256." and not p.signers


# CR1 #971 (#965's review, P2-7; latent). A reason quotes the signature's key type, hash and namespace, which are their
# writer's: of any length, with any line breaks. `sshsig.verify` quoted them as read, and Add trust's error and a
# Trust's sync detail (stored, shown on its row) wrote the reason whole: a key type of 3,000,000 characters made a
# detail of 3,000,090, and one with a line break started a line of its own. #965 bounded the reason where an import
# quotes it and nowhere else. How it slipped past: every test of a reason gave it a key type OpenSSH has, and P2-3's
# test asked the one place it was written for. The class is "text of the signature's writer quoted into a message
# with no bound", so it is bounded where the reason is made, and each of the three names is long and of several
# lines here, in each place a reason goes: the check, Add trust's error and a sync's detail.
# (Since the owner's answers to #1025's P1-11 a reason says the key types, the hashes and the namespace that work and
# quotes none of the three: nothing of a name reaches a reason.)
LONG_NAMES = {"a key type": (dict(key_type=b"k" * 100_000, signature_type=b"k" * 100_000), "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256"),
              "a key type of several lines": (dict(key_type=b"k\nERROR forged\r\n\x1b[2Jx\xe2\x80\xa8y\xe2\x80\xaez"), "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256"),
              "a signature type": (dict(signature_type=b"s\nERROR forged" + b"s" * 100_000), "signature type must be ssh-ed25519 for an ssh-ed25519 key"),
              "a hash": (dict(hash_name=b"sha\n512" + b"h" * 100_000), "hash must be sha256 or sha512"),
              "a namespace": (dict(namespace=b"git\n" + b"n" * 100_000), "namespace must be git")}


@pytest.mark.parametrize("what", list(LONG_NAMES))
def test_a_signatures_reason_is_one_bounded_line_whatever_the_signature_names(env, what):
    from appkata_core.install import one_line
    repo, db, root = env
    fields, reason = LONG_NAMES[what]
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second")
    theirs = with_signature(repo, armored(sshsig_blob(**fields)))
    chk = gitsig.check_commit(repo, theirs)
    assert (chk.status, chk.reason) == ("bad", reason) and len(reason) <= 120 and reason == one_line(reason)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("bad", first)
    assert t["problem_detail"] == f"Commit {theirs[:7]}, which last changed AppKata.md: {reason}. Nothing newer is applied."
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == f"The signature on {theirs[:7]}, which last changed AppKata.md, couldn't be verified: {reason}." and not p.signers
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("A signature's reason says what works and quotes nothing of the signature, neither its key type, its signature type, its hash nor its "
            "namespace (\"hash must be sha256 or sha512\", \"key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256\", \"signature type must be "
            "rsa-sha2-256 or rsa-sha2-512 for an ssh-rsa key\", \"RSA key must be 2048 to 16384 bits\", \"the RSA key's exponent must be odd, 3 or "
            "more, and 32 bits at most\", \"namespace must be git\", \"SSH signature version must be 1\"), in Add trust's message and in a "
            "Trust's problem (R10.8).") in r


def test_a_commit_signed_with_an_rsa_key_too_large_to_check_is_refused_with_its_reason(env):
    # CR1 #230: the key is the signature's own, and checking with one of this size took as long as its writer liked.
    # tests/test_sshsig.py has the sizes and the exponents; this is what the Trust's row says
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second")
    key = ssh_string(b"ssh-rsa") + ssh_string((65537).to_bytes(3, "big")) + ssh_string(b"\x00\x80" + b"\x00" * 32766 + b"\x01")
    hostile = with_signature(repo, armored(b"SSHSIG" + (1).to_bytes(4, "big") + ssh_string(key) + ssh_string(b"git") + ssh_string(b"")
                                           + ssh_string(b"sha512") + ssh_string(ssh_string(b"rsa-sha2-512") + ssh_string(b"\x01" * 32768))))
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("bad", first) and rows(db, tid)["Xz"]["trust"] == 5
    assert t["problem_detail"] == f"Commit {hostile[:7]}, which last changed AppKata.md: RSA key must be 2048 to 16384 bits. Nothing newer is applied."


def two_trusts(tmp_path, monkeypatch, serve):
    """Two Trusts of one database, each with a signed change to apply, and a Sync that does only the Trusts."""
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    db, root, repos, tids = DB(str(tmp_path / "data" / "appkata.db")), str(tmp_path / "data"), [], []
    for name in ("one", "two"):
        repo = serve(str(tmp_path / name))
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        tids.append(trust_of((repo, db, root), TABLE + row("Xz", 5), ssh_seed=A)[0])
        write(repo, TABLE + row("Xz", 4))
        devtools.commit(repo, "second", ssh_seed=A)
        repos.append(repo)
    monkeypatch.setattr(sync, "sync_app", lambda *a, **k: None)
    monkeypatch.setattr(sync, "sync_channels", lambda *a, **k: None)
    return db, root, repos, tids


def test_a_trust_whose_sync_fails_unexpectedly_shows_it_and_the_trusts_after_it_are_synced(tmp_path, monkeypatch, serve):
    # CR1 #229: sync_trust caught only git's errors, and sync_all none, so one Trust's failure ended the Sync
    # for the Trusts after it and for every app
    db, root, repos, tids = two_trusts(tmp_path, monkeypatch, serve)
    real = gitsig.judge

    def judge(dest, *args):
        if dest == sync.trust_dir(repos[0].url, root):
            raise RuntimeError("something nobody\nexpected")
        return real(dest, *args)
    monkeypatch.setattr(gitsig, "judge", judge)
    progress = sync.Progress()
    sync.sync_all(db, Http(), progress, root=root)
    one, two = (db.one("SELECT * FROM trusts WHERE id=?", (tid,)) for tid in tids)
    assert (one["problem"], one["problem_detail"]) == ("unreachable", "This Trust couldn't be synced: something nobody expected")
    assert rows(db, tids[0])["Xz"]["trust"] == 5 and one["verified_commit"]            # what it had is kept
    assert two["problem"] == "" and rows(db, tids[1])["Xz"]["trust"] == 4
    assert (progress.done, progress.total) == (3, 3) and db.get("last_sync")          # the Sync went on to the one app, and ended
    monkeypatch.setattr(gitsig, "judge", real)
    sync.sync_all(db, Http(), root=root)
    one = db.one("SELECT * FROM trusts WHERE id=?", (tids[0],))
    assert (one["problem"], one["problem_detail"]) == ("", "") and rows(db, tids[0])["Xz"]["trust"] == 4


def test_a_sync_goes_on_past_a_trust_whose_failure_could_not_be_written(tmp_path, monkeypatch, serve):
    db, root, repos, tids = two_trusts(tmp_path, monkeypatch, serve)
    real = sync.sync_trust

    def sync_trust(db_, http, tid, root_=None, *more):
        if tid == tids[0]:
            raise RuntimeError("the database is locked")
        return real(db_, http, tid, root_, *more)
    monkeypatch.setattr(sync, "sync_trust", sync_trust)
    progress = sync.Progress()
    sync.sync_all(db, Http(), progress, root=root)
    assert rows(db, tids[0])["Xz"]["trust"] == 5 and rows(db, tids[1])["Xz"]["trust"] == 4
    assert (progress.done, progress.total) == (3, 3) and db.get("last_sync")


# ---------------------------------------------------------------- one key, one blob (CR1 #840)
@pytest.mark.parametrize("more", [b"\x00", b"junk"], ids=["a zero byte", "junk"])
def test_a_disabled_authoritys_commit_is_no_new_signers_with_its_key_written_another_way(env, more):
    # A signer is known by the fingerprint of the key blob in the signature. With bytes after the key, the same
    # signature verified with the same key under another fingerprint: the disabled Authority's change came back as
    # a new signer's, to be approved (R10.8). tests/test_sshsig.py has each way a key was written twice.
    import base64
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", author="Jo", email="jo@desk.coop", ssh_seed=A)
    tid = sync.add_trust(db, sync.preview_trust(Http(), repo.url), root)
    db.x("UPDATE authorities SET enabled=0 WHERE trust_id=?", (tid,))
    write(repo, TABLE + row("Xz", 0))
    unsigned = devtools.commit(repo, "second", author="Jo", email="jo@desk.coop")
    raw = git_(repo, "cat-file", "commit", unsigned).stdout.encode()
    signature = devtools.sign_ed25519(A, raw)
    blob = base64.b64decode("".join(signature.split("\n")[1:-1]))
    key = devtools.ed25519_pub_blob(A)
    assert blob[10:14 + len(key)] == ssh_string(key)

    def synced():
        sync.sync_trust(db, Http(), tid, root)
        t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
        return t["problem"], t["problem_detail"], [a["pending"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))]

    theirs = with_signature(repo, signature.encode())                   # as the Authority signed it
    assert synced()[::2] == ("disabled", [0])
    git_(repo, "update-ref", "HEAD", unsigned)
    again = with_signature(repo, armored(blob[:10] + ssh_string(key + more) + blob[14 + len(key):]))
    assert again != theirs
    assert synced() == ("bad", f"Commit {again[:7]}, which last changed AppKata.md: the signature can't be read. Nothing newer is applied.", [0])
    assert rows(db, tid)["Xz"]["trust"] == 5


# ---------------------------------------------------------------- a Trust followed with OpenPGP keys (CR1 #255)
class KeyServer:
    """An Http whose only use is the key server's lookup: `keys` are what it has, by fingerprint."""

    def __init__(self, keys=None):
        self.keys, self.asked = keys or {}, []

    def text(self, url, *args, **kwargs):
        self.asked.append(url)
        fpr = url.rsplit("/", 1)[-1]
        if fpr not in self.keys:
            raise SourceError("not found")
        return self.keys[fpr]

    @contextlib.contextmanager
    def stopping(self, cancelled):          # what a whole Sync asks of its Http (`sync_all`)
        yield


@needs_gpg
@pytest.mark.parametrize("published", ["in the repository", "on the key server", "nowhere"])
def test_a_new_openpgp_signer_is_pending_until_trusted(env, gnupg, published):
    # R10.8 with an OpenPGP key: the change isn't applied, the signer is pending (with its key where one is
    # found), and Trust signer applies it
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error and p.signers[0]["fingerprint"] == keys.fingerprint(0), p.error
    tid = sync.add_trust(db, p, root)

    if published == "in the repository":          # by the Authority, in a commit it signed: the folder is signed like the file
        write(repo, keys.key(1), ".appkata/keys/nadia.asc")
        keys.commit(repo, "nadia's key")
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "by nadia", who=1)
    http = KeyServer({keys.fingerprint(1): keys.key(1)} if published == "on the key server" else {})
    sync.sync_trust(db, http, tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    pend = db.one("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    # the repository's own keys come first: Nadia's is asked of the key server only when it isn't there. Jo's is, before
    # the commit Jo signed is applied (R10.7.4)
    assert http.asked == [KEY_SERVER + keys.fingerprint(published != "in the repository")]
    if published == "nowhere":           # nothing was verified: nobody to trust yet (CR1 #288, the tests further down)
        assert (t["problem"], pend, rows(db, tid)["Xz"]["trust"]) == ("no-key", None, 5)
        return
    assert t["problem"] == "unknown-signer" and rows(db, tid)["Xz"]["trust"] == 5
    assert (pend["kind"], pend["fingerprint"], pend["pending_commits"]) == ("gpg", keys.fingerprint(1), 1)
    assert pend["key"]
    sync.trust_signer(db, tid, pend["fingerprint"])
    sync.sync_trust(db, KeyServer(), tid, root)
    assert db.one("SELECT problem FROM trusts WHERE id=?", (tid,))["problem"] == "" and rows(db, tid)["Xz"]["trust"] == 4


@needs_gpg
def test_gpg_trust_with_published_key(env, gnupg):
    repo, db, root = env
    home = gnupg
    fpr, pub = devtools.gpg_keygen(home, "Mara Lindqvist <mara@lindqvist.se>")
    write(repo, TABLE + "| KeePassXC | https://github.com/keepassxreboot/keepassxc | foss, offline | 5 | 5 |\n")
    write(repo, pub, ".appkata/keys/mara.asc")
    devtools.commit(repo, "first", author="Mara", email="mara@lindqvist.se", gpg_key=fpr, gnupghome=home)
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error, p.error
    s = p.signers[0]
    assert s["kind"] == "gpg" and s["fingerprint"] == fpr and s["name"] == "Mara Lindqvist"
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + "| KeePassXC | https://github.com/keepassxreboot/keepassxc | foss | 5 | 4 |\n")
    devtools.commit(repo, "second", author="Mara", email="mara@lindqvist.se", gpg_key=fpr, gnupghome=home)
    sync.sync_trust(db, KeyServer(), tid, root)
    r = rows(db, tid)["KeePassXC"]
    assert r["rating"] == 4 and json.loads(r["tags"]) == ["foss"]


# ---------------------------------------------------------------- an Authority's OpenPGP key, read again (CR1 #241)
# The key stored when an Authority was added was the only copy ever used. How it slipped past: every
# OpenPGP test made a key that never expires and used it within the second. The class is "what the
# stored copy doesn't know yet", so each thing a key's owner does to it later has its test here: a
# later expiry date, a revocation, and what must not get in (somebody else's key, an older copy).
def key_states(home, armored):
    """{fingerprint: "e" expired, "r" revoked or "-" neither} of the main keys in an armored block, as gpg reads it."""
    states, state = {}, None
    for line in gpg(home, "--with-colons", "--import-options", "show-only", "--import", input=armored).splitlines():
        kind, validity = line.split(":")[:2]
        if kind == "pub":
            state = validity if validity in ("e", "r") else "-"
        elif kind == "fpr" and state:              # the main key's own: the first after its "pub", whatever is between
            states[line.split(":")[9]], state = state, None
    return states


def revoked_copy(home, fpr):
    """The key `fpr` of the gpg home `home` with its owner's revocation of it (gpg makes one with the key), armored.
    It is made in a home of its own, so in `home` the key still signs: gpg signs with no key it holds a revocation
    of, and an owner publishes the revocation in a commit signed with that very key, or whoever took the key signs."""
    other = tempfile.mkdtemp(prefix="revoked-")
    try:
        os.chmod(other, 0o700)
        gpg(other, "--import", input=gpg(home, "--armor", "--export", fpr))
        with open(os.path.join(home, "openpgp-revocs.d", fpr + ".rev")) as f:
            gpg(other, "--import", input=f.read().replace(":-----BEGIN", "-----BEGIN"))
        return gpg(other, "--armor", "--export", fpr)
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": other}, capture_output=True)
        shutil.rmtree(other, ignore_errors=True)


def stored_key(db, tid, fpr):
    return db.one("SELECT key FROM authorities WHERE trust_id=? AND fingerprint=?", (tid, fpr))["key"]


@pytest.fixture
def expired(env, gnupg, tmp_path, monkeypatch):
    """A Trust added in 2020, when its Authority's key had a year to run: (tid, fingerprint, the key as it
    was then). Its owner has since given the key five more years, and signed a change with it today."""
    repo, db, root = env
    os.makedirs(gnupg, mode=0o700)
    gpg(gnupg, "--faked-system-time", "20200101T000000", "--passphrase", "", "--quick-gen-key", "Mara <mara@lindqvist.se>",
        "ed25519", "sign", "1y")
    fpr = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:"))
    old = gpg(gnupg, "--armor", "--export", fpr)
    then = tmp_path / "gpg-then"                   # a gpg whose clock is in the key's year: git signs with it, AppKata checks
    then.write_text('#!/bin/sh\nexec gpg --faked-system-time 20200601T000000 "$@"\n')
    then.chmod(0o755)
    write(repo, TABLE + row("Xz", 5))
    write(repo, old, ".appkata/keys/mara.asc")
    with monkeypatch.context() as m:
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "gpg.program"), ("GIT_CONFIG_VALUE_0", str(then))):
            m.setenv(name, value)
        m.setattr(gitsig, "gpg_program", lambda: str(then))
        devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
        p = sync.preview_trust(KeyServer(), repo.url)
        assert not p.error and p.signers[0]["fingerprint"] == fpr, p.error
        tid = sync.add_trust(db, p, root)
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "e"}          # today, the copy AppKata has is past its date
    gpg(gnupg, "--passphrase", "", "--quick-set-expire", fpr, "5y")
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
    return tid, fpr, old


def after_sync(env, tid, http):
    repo, db, root = env
    sync.sync_trust(db, http, tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    return t["problem"], t["problem_detail"], rows(db, tid)["Xz"]["trust"]


KEY_SERVER = "https://keys.openpgp.org/vks/v1/by-fingerprint/"


@needs_gpg
def test_an_expired_authoritys_key_is_read_again_from_the_keys_its_trust_publishes(env, gnupg, expired):
    repo, db, _ = env
    tid, fpr, old = expired
    # The copy with the new date is published by another Authority of the Trust, under the change it is needed for:
    # a commit Mara signed herself is one her stored key, past its date, can't verify, so its folder isn't read
    git_(repo, "reset", "-q", "--hard", "HEAD~1")
    write(repo, gpg(gnupg, "--armor", "--export", fpr), ".appkata/keys/mara.asc")
    devtools.commit(repo, "the key, with its new date", **second_authority(db, tid))
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
    http = KeyServer()
    assert after_sync(env, tid, http) == ("", "", 4)
    # (the key server is asked once all the same: before a change the key signed is applied, R10.7.4)
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "-"} and http.asked == [KEY_SERVER + fpr]


@needs_gpg
def test_a_newer_copy_of_a_key_in_a_key_file_that_doesnt_pass_is_not_read(env, gnupg, expired):
    # R10.7.1, R10.7.4: the copy with the new date, pushed in a commit nobody signed, and then in one Mara signed
    # herself with the key that is past its date. The key file is judged by its owner like any file, and neither
    # owner passes, so nothing is read from it and the Trust halts at the key file, which is judged first: as
    # unsigned, and then as signed by an expired key, for which the key server is asked. It was read at the tip.
    repo, db, _ = env
    tid, fpr, old = expired
    for who in ({}, {"gpg_key": fpr, "gnupghome": gnupg}):
        write(repo, gpg(gnupg, "--armor", "--export", fpr) + f"{len(who)}\n", ".appkata/keys/mara.asc")
        c = devtools.commit(repo, "the key, with its new date", **who)
        http = KeyServer()
        problem, detail, trust = after_sync(env, tid, http)
        if not who:
            assert (problem, trust, http.asked) == ("unsigned", 5, []) and detail.startswith(f".appkata/keys/mara.asc was last changed by commit {c[:7]}")
        else:
            assert (problem, detail, trust) == ("bad", f"Commit {c[:7]}, which last changed .appkata/keys/mara.asc: the signing key has "
                                                "expired. Nothing newer is applied.", 5)
            assert http.asked == [KEY_SERVER + fpr]
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "e"}


@needs_gpg
def test_an_expired_authoritys_key_is_asked_of_the_key_server_when_its_trust_publishes_no_newer_copy(env, gnupg, expired):
    repo, db, _ = env
    tid, fpr, old = expired
    http = KeyServer({fpr: gpg(gnupg, "--armor", "--export", fpr)})
    assert after_sync(env, tid, http) == ("", "", 4)
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "-"} and http.asked == [KEY_SERVER + fpr]
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "third", gpg_key=fpr, gnupghome=gnupg)
    http = KeyServer()
    # a key in its dates is asked for too, once, before its change is applied (it was asked of nobody: #839's review, FWC-1)
    assert after_sync(env, tid, http) == ("", "", 3) and http.asked == [KEY_SERVER + fpr]
    assert after_sync(env, tid, http) == ("", "", 3) and http.asked == [KEY_SERVER + fpr]        # and not with no new change


@needs_gpg
def test_an_expired_authoritys_key_with_no_newer_copy_anywhere_stops_the_change(env, gnupg, expired):
    repo, db, _ = env
    tid, fpr, old = expired
    http = KeyServer()
    problem, detail, trust = after_sync(env, tid, http)
    assert (problem, trust) == ("bad", 5) and "the signing key has expired" in detail
    assert http.asked == [KEY_SERVER + fpr] and key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "e"}


@needs_gpg
def test_a_key_that_is_not_the_authoritys_is_never_taken_for_it(env, gnupg, expired, tmp_path):
    # Somebody else's key under the Authority's name, in the Trust's keys and as the key server's answer
    repo, db, _ = env
    tid, fpr, old = expired
    theirs_home = str(tmp_path / "theirs")
    theirs, theirs_pub = devtools.gpg_keygen(theirs_home, "Mara <mara@lindqvist.se>")
    try:
        # (under Mara's change: on top of it, the other Authority's commit would vouch for the file as it stands)
        git_(repo, "reset", "-q", "--hard", "HEAD~1")
        write(repo, theirs_pub, ".appkata/keys/mara.asc")
        devtools.commit(repo, "a key by that name", **second_authority(db, tid))    # a key file that passes, and is read
        write(repo, TABLE + row("Xz", 4))
        devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
        http = KeyServer({fpr: theirs_pub})
        problem, detail, trust = after_sync(env, tid, http)
        assert (problem, trust) == ("bad", 5) and "the signing key has expired" in detail
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "e"}
        # nor does a change they sign pass for the Authority's: its signer is somebody new, to be asked about
        write(repo, TABLE + row("Xz", 0))
        devtools.commit(repo, "theirs", gpg_key=theirs, gnupghome=theirs_home)
        assert after_sync(env, tid, http)[::2] == ("unknown-signer", 5)
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "e"}
        assert {a["fingerprint"]: a["pending"] for a in db.all("SELECT * FROM authorities WHERE trust_id=? AND kind='gpg'", (tid,))} == \
            {fpr: 0, theirs: 1}
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": theirs_home}, capture_output=True)


@needs_gpg
def test_a_revocation_the_trust_publishes_stops_the_keys_next_change_and_an_older_copy_does_not_undo_it(env, gnupg):
    repo, db, root = env
    fpr, pub = devtools.gpg_keygen(gnupg, "Gone <gone@example.org>")
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/gone.asc")
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error, p.error
    tid = sync.add_trust(db, p, root)
    other = second_authority(db, tid)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/gone.asc")
    # its owner publishes it in a commit signed with that key: the copy AppKata has until then isn't revoked
    revoked = devtools.commit(repo, "the key, revoked", gpg_key=fpr, gnupghome=gnupg)
    # (a follower who syncs it: the files are read as the tip has them, and one who never saw this tip is told of
    # the revocation by the key server alone, R10.7.4)
    assert after_sync(env, tid, KeyServer()) == ("", "", 5) and key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == revoked
    write(repo, pub, ".appkata/keys/gone.asc")
    older = devtools.commit(repo, "the key as it was", **other)             # an older copy, by another Authority
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)           # signed by whoever took the key
    http = KeyServer()
    for _ in range(2):
        problem, detail, trust = after_sync(env, tid, http)
        assert (problem, trust) == ("bad", 5) and "the signing key was revoked" in detail
        # (the key server is asked nothing: the change's signature doesn't verify with the stored key)
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"} and http.asked == []
        assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == revoked and older != revoked


# ---------------------------------------------------------------- the key server, before an Authority's change is applied
# #839's review, FWC-1 (the owner's decision 9 of Dec 24): a revocation was read from the Trust's own history
# alone, which whoever can push chooses. A force push that dropped the commit publishing it, before a follower
# had synced it, left the key good for that follower, and the key's next change was applied. How it slipped past:
# every test of a revocation had it in the history the follower was given, and the key server was a place a key
# is found, never a place a key is checked. The class is "what a key's owner said of it, kept from the follower
# by whoever serves the history", so the key server is asked before a key's change is applied, and each answer
# it can give has its case here: the key revoked, the key with more than the stored copy has, no copy, no answer.
class NoKeyServer(KeyServer):
    """A key server that can't be reached."""

    def text(self, url, *args, **kwargs):
        self.asked.append(url)
        raise Unreachable("couldn't reach keys.openpgp.org: timed out", timeout=True)


def a_trust_of_jos(env, gnupg):
    """A Trust added at Jo's first commit, with Jo's key in its keys folder and a second Authority (an SSH key):
    (the keys, tid, Jo's fingerprint, the first commit, what signs as the second Authority)."""
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    return keys, tid, keys.fingerprint(0), first, second_authority(db, tid)


@needs_gpg
@pytest.mark.parametrize("dropped", ["a force push dropped the commit that published it", "the Trust never published it"])
def test_a_revocation_the_key_server_has_refuses_the_keys_change_that_isnt_applied_yet(env, gnupg, dropped):
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    revoked = revoked_copy(gnupg, fpr)
    if dropped.startswith("a force push"):
        write(repo, revoked, ".appkata/keys/jo.asc")
        devtools.commit(repo, "jo's key, revoked", **other)           # published, and no follower has synced it
        git_(repo, "reset", "-q", "--hard", first)                    # whoever took the key can push: the commit is gone
    write(repo, TABLE + row("Xz", 0))
    theirs = keys.commit(repo, "Trust 0 for xz")
    assert owners(repo, theirs, since=first) == [theirs]
    http = KeyServer({fpr: revoked})
    for _ in range(2):
        t = synced_with(env, tid, http)
        assert (t["problem"], t["problem_detail"]) == ("bad", f"Commit {theirs[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied."), dict(t)
        assert t["verified_commit"] == first and rows(db, tid)["Xz"]["trust"] == 5                # it was theirs, and 0
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
        # asked once, by the Authority's fingerprint and nothing else; the next sync's check doesn't verify, and asks nothing
        assert http.asked == [KEY_SERVER + fpr]
    last = db.one("SELECT last_commit FROM authorities WHERE trust_id=? AND fingerprint=?", (tid, fpr))["last_commit"]
    assert last == first                                                                          # never the refused commit
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("Before a change signed by an enabled Authority's OpenPGP key is applied, AppKata asks keys.openpgp.org for that "
            "key, by the Authority's fingerprint, and takes its copy in the same way") in r
    assert "it counts for every change by that key that isn't applied yet, so a key revoked there signs no such change" in r
    assert "at any other time" not in r             # it said the key server was asked at no other time: #881's review, D3-1
    assert ("R10.7.4 has the other times it is asked, each about a key AppKata has: a signer's when a Trust is added or "
            "imported, and an Authority's own.") in " ".join(reqdocs.item("R10.7.1").split())


@needs_gpg
@pytest.mark.parametrize("server", ["can't be reached", "has no copy of the key", "has the key as AppKata does"])
def test_a_key_server_with_nothing_new_leaves_the_stored_key_and_the_change_is_applied(env, gnupg, server):
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    had = stored_key(db, tid, fpr)
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "Trust 4 for xz")
    http = {"can't be reached": NoKeyServer(), "has no copy of the key": KeyServer(),
            "has the key as AppKata does": KeyServer({fpr: keys.key(0)})}[server]
    assert after_sync(env, tid, http) == ("", "", 4)
    assert http.asked == [KEY_SERVER + fpr] and stored_key(db, tid, fpr) == had
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "When the key server can't be reached or has no copy, AppKata's own copy is the one used." in r


# ---------------------------------------------------------------- the key server, when a Trust is added or imported
# (#881's review, D3-1 and the blind run's B3-4). 6fd5d03 had a sync ask keys.openpgp.org before it applies an OpenPGP
# Authority's change, since the history is chosen by whoever can push. A new follower is given that same history:
# Add trust asked only for a key the keys folder lacked, and an import asked nothing, so a change signed with a key
# that only the key server has as revoked was applied at the start, and no sync asked while nothing more was pushed.
# How it slipped past: decision 9's words were "when a sync has a new change by it", and round 2 built those words;
# its tests each began with a Trust added before the key was revoked. The class is "a way a commit comes to be
# applied that doesn't ask", so each way (Add trust, import) is held here to what a sync is held to, in each state
# of the key server.
def added_or_imported(env, how, http, keys, who=0):
    """A Trust of the env's repository, added (Add trust) or imported with the key's Authority: (what was said,
    the Trust's row or None). What was said is the preview's error, or the import's problems joined."""
    repo, db, root = env
    if how == "Add trust":
        p = sync.preview_trust(http, repo.url)
        if not p.error:
            sync.add_trust(db, p, root)
        said = p.error
    else:
        from appkata_core import transfer
        out = transfer.apply(db, http, {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
            {"kind": "gpg", "fingerprint": keys.fingerprint(who), "key": keys.key(who), "enabled": True}]}]}, root)
        said = "; ".join(out["problems"])
        assert out["trusts"] == (not said), out
    return said, db.one("SELECT * FROM trusts")


@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
@pytest.mark.parametrize("published", ["in the keys folder", "at the key server alone"])
def test_no_trust_is_added_or_imported_at_a_commit_whose_key_the_key_server_has_as_revoked(env, gnupg, how, published):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    if published == "in the keys folder":           # as it was before the revocation, which the history given leaves out
        write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    revoked = revoked_copy(gnupg, fpr)
    write(repo, TABLE + row("Xz", 0))
    theirs = keys.commit(repo, "Trust 0 for xz")                  # whoever took Jo's key signs a change
    http = KeyServer({fpr: revoked})
    said, t = added_or_imported(env, how, http, keys)
    # (an import judges the key file first, whose owner is the first commit; Add trust asks of the newest signed owner)
    in_folder = published == "in the keys folder"
    assert said == (f"The signature on {theirs[:7]}, which last changed AppKata.md, couldn't be verified: the signing key was revoked." if how == "Add trust" else
                    f"Reviews: the signature on the latest change of {'.appkata/keys/jo.asc' if in_folder else 'AppKata.md'} "
                    f"({(first if in_folder else theirs)[:7]}) couldn't be verified: the signing key was revoked")
    assert t is None and db.all("SELECT * FROM authorities") == [] and http.asked == [KEY_SERVER + fpr]       # it was added, at Xz 0
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("It is asked in that way too when a Trust is added or imported (R11.2), once for each OpenPGP key that signed a "
            "commit the Trust would start at, and no Trust is added at a commit whose key is revoked there.") in r


@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
@pytest.mark.parametrize("server", ["can't be reached", "has no copy of the key", "has the key as the Trust publishes it",
                                    "has another key under that fingerprint"])
def test_a_key_server_with_nothing_new_leaves_a_new_trusts_key_as_it_was_found(env, gnupg, how, server):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    http = {"can't be reached": NoKeyServer(), "has no copy of the key": KeyServer(),
            "has the key as the Trust publishes it": KeyServer({fpr: keys.key(0)}),
            "has another key under that fingerprint": KeyServer({fpr: keys.key(1)})}[server]
    said, t = added_or_imported(env, how, http, keys)
    assert not said and t["verified_commit"] == first and rows(db, t["id"])["Xz"]["trust"] == 5, said
    assert http.asked == [KEY_SERVER + fpr] and stored_key(db, t["id"], fpr) == gitsig.gpg_key_of(fpr, [keys.key(0)])


@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
def test_what_the_key_server_adds_to_a_signers_key_is_in_the_key_a_new_trust_stores(env, gnupg, how):
    # a signing subkey Jo added since the key was published: the Trust's first sync then knows a change it signs
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    newer = gpg(gnupg, "--armor", "--export", fpr)
    http = KeyServer({fpr: newer})
    said, t = added_or_imported(env, how, http, keys)
    assert not said and http.asked == [KEY_SERVER + fpr], said
    assert stored_key(db, t["id"], fpr) == gitsig.gpg_key_of(fpr, [newer]) != gitsig.gpg_key_of(fpr, [keys.key(0)])
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "Trust 3 for xz", gpg_key=sub + "!", gnupghome=gnupg)
    assert after_sync(env, t["id"], KeyServer()) == ("", "", 3)


@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
def test_adding_a_trust_asks_the_key_server_once_for_a_key_and_for_no_ssh_key(env, gnupg, how):
    # Two branches that each brought the file to the same text, joined by a merge that changes nothing: two commits
    # changed it last (R10.7.1), both Jo's. And a Trust whose commit an SSH key signed asks nothing.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, TABLE + row("Xz", 4))
    side = keys.commit(repo, "Trust 4, again")
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    main = keys.commit(repo, "Trust 4")
    merge(repo, "side")
    assert set(owners(repo, tip(repo))) == {side, main}
    http = KeyServer({fpr: revoked_copy(gnupg, fpr)})
    said, t = added_or_imported(env, how, http, keys)
    assert "the signing key was revoked" in said and t is None and http.asked == [KEY_SERVER + fpr]
    http = KeyServer()
    said, t = added_or_imported(env, how, http, keys)
    assert not said and http.asked == [KEY_SERVER + fpr]
    # an SSH signer: nothing to ask
    db.x("DELETE FROM trusts")
    db.x("DELETE FROM authorities")
    write(repo, TABLE + row("Xz", 2))
    devtools.commit(repo, "by an SSH key", ssh_seed=A)
    http = KeyServer()
    if how == "Add trust":
        p = sync.preview_trust(http, repo.url)
        assert not p.error and [s["kind"] for s in p.signers] == ["ssh"], p.error
    else:
        from appkata_core import transfer
        ssh = SshKeys()
        out = transfer.apply(db, http, {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
            {"kind": "ssh", "fingerprint": ssh.fingerprint(0), "key": ssh.key(0)},
            {"kind": "gpg", "fingerprint": fpr, "key": keys.key(0)}]}]}, root)
        assert out["trusts"] == 1, out
    # Add trust shows the SSH signer alone, whose commit covers every file. An import judges each file by its owner,
    # and the key file's is Jo's first commit: asked once
    assert http.asked == ([] if how == "Add trust" else [KEY_SERVER + fpr])


@needs_gpg
@pytest.mark.parametrize("signed_with", ["the main key", "a subkey and the main key"])
def test_a_key_the_keys_folder_lacks_is_asked_for_once_when_two_commits_a_trust_starts_at_are_its(env, gnupg, signed_with):
    # R10.7.4: "once for each OpenPGP key that signed a commit the Trust would start at". Two commits changed the file
    # last (a merge that left it as each had it, R10.7.1), both Jo's, and no keys folder: each was a lookup at the key
    # server, two requests for one key (#881's review, B4-1). The test of one request has the key in the folder.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    sub = fpr
    if signed_with != "the main key":
        gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
        sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    write(repo, TABLE + row("Xz", 5))
    keys.commit(repo, "first")
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, TABLE + row("Xz", 4))
    side = devtools.commit(repo, "Trust 4, again", gpg_key=sub + "!", gnupghome=gnupg)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    main = keys.commit(repo, "Trust 4")
    merge(repo, "side")
    last = owners(repo, tip(repo))
    assert set(last) == {side, main}
    whole = gpg(gnupg, "--armor", "--export", fpr)
    http = KeyServer({fpr: whole, sub: whole})
    p = sync.preview_trust(http, repo.url)
    # (asked by the fingerprint the first of the two signatures names: the subkey's, where that is the subkey's commit)
    assert not p.error and len(http.asked) == 1 and http.asked[0] in (KEY_SERVER + fpr, KEY_SERVER + sub), (p.error, http.asked)
    assert [(s["fingerprint"], s["key"], s["commit"]) for s in p.signers] == [(fpr, gitsig.gpg_key_of(fpr, [whole]), last[-1])]
    http = KeyServer({fpr: revoked_copy(gnupg, fpr), sub: revoked_copy(gnupg, fpr)})          # and what it says counts for both
    assert sync.preview_trust(http, repo.url).error == f"The signature on {last[0][:7]}, which last changed AppKata.md, couldn't be verified: the signing key was revoked."
    assert len(http.asked) == 1


@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
@pytest.mark.parametrize("server", ["has the key with its new date", "has no copy of the key", "has the key as the folder does", "times out"])
def test_a_key_past_its_date_in_the_keys_folder_is_asked_of_the_key_server_before_a_trust_is_refused(env, gnupg, expired, how, server):
    # R10.7.4 (#881's review, D4-1): the keys folder's copy of Mara's key is past its date, she signed the latest
    # change with the key as it is today, and gave its new date to keys.openpgp.org alone. A follower from 2020
    # syncs past that (`expired`'s other tests); a new one was refused before the key server was asked.
    repo, db, root = env
    tid, fpr, old = expired
    latest = tip(repo)
    first = git_(repo, "rev-parse", "HEAD~1").stdout.strip()        # the key file's owner; the latest commit is the file's
    db.x("DELETE FROM trusts")
    db.x("DELETE FROM authorities")
    http = {"has the key with its new date": KeyServer({fpr: gpg(gnupg, "--armor", "--export", fpr)}), "has no copy of the key": KeyServer(),
            "has the key as the folder does": KeyServer({fpr: old}), "times out": SilentKeyServer("times out")}[server]
    if how == "Add trust":
        p = sync.preview_trust(http, repo.url)
        said = p.error
        if not said:
            sync.add_trust(db, p, root)
    else:
        from appkata_core import transfer
        out = transfer.apply(db, http, {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
            {"kind": "gpg", "fingerprint": fpr, "key": old, "enabled": True}]}]}, root)
        said = "; ".join(out["problems"])
    assert http.asked == [KEY_SERVER + fpr]             # once, whatever it says
    t = db.one("SELECT * FROM trusts")
    if server == "has the key with its new date":
        assert not said and t["verified_commit"] == latest and rows(db, t["id"])["Xz"]["trust"] == 4, said
        a = db.one("SELECT * FROM authorities")
        assert key_states(gnupg, a["key"]) == {fpr: "-"} and a["last_commit"] == latest
    else:
        assert t is None and db.all("SELECT * FROM authorities") == []
        assert said == (f"The signature on {first[:7]}, which last changed .appkata/keys/mara.asc, couldn't be verified: the signing key has expired." if how == "Add trust" else
                        f"Reviews: the signature on the latest change of .appkata/keys/mara.asc ({first[:7]}) couldn't be verified: "
                        "the signing key has expired")
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("a key that is already past its date in AppKata's copy can't sign the commit that brings its later date, which is "
            "published while the key is in its dates, or by another Authority, or found at the key server (below)") in r


# #881's round 2, 881R2-1 (CR1 #902). A pending signer's "Last signed" was set to the last unapplied change after
# the verified commit, whoever signed it: once the signer was trusted and the next sync stopped before their
# commits applied, the popup named a commit that wasn't theirs. B2-2's fix (3ac6f7f) was for Authorities alone. How
# it slipped past: that fix's tests read `last_commit` of enabled Authorities only. The class is B2-2's, "said of
# what one signer signed, read from what the sync saw", held here for a signer in each state it has.
def test_a_pending_signers_last_signed_is_their_own_commit_and_once_trusted_their_last_one_applied(env):
    repo, db, root = env
    keys = SshKeys()
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, "nadia's key\n", ".appkata/keys/nadia.asc")
    hers = devtools.commit(repo, "my key", author="Nadia", email="nadia@desk.coop", ssh_seed=B)
    write(repo, TABLE + row("Xz", 4))
    later = devtools.commit(repo, "Trust 4, by somebody", author="Eve", email="eve@x.org")       # after hers, and nobody's
    t = synced(env, tid)
    pend = db.one("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert (t["problem"], pend["fingerprint"]) == ("unknown-signer", keys.fingerprint(1))
    assert (pend["first_commit"], pend["last_commit"], pend["pending_commits"]) == (hers, hers, 1)        # it was `later`
    assert later != hers and t["problem_detail"] == f"nadia@desk.coop signed {hers[:7]}, which last changed .appkata/keys/nadia.asc"
    # trusted, with the Trust halted before her commit applies: still her own
    sync.trust_signer(db, tid, pend["fingerprint"])
    assert synced(env, tid)["problem"] == "unsigned"
    last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert last == {keys.fingerprint(0): first, keys.fingerprint(1): hers}
    # and once a tip is applied, the newest change of hers in it (R10.8)
    write(repo, TABLE + row("Xz", 2))
    two = devtools.commit(repo, "Trust 2", ssh_seed=B)
    assert synced(env, tid)["problem"] == ""
    last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert last == {keys.fingerprint(0): first, keys.fingerprint(1): two}
    assert "A pending signer's **Last signed** (R7.6.4) is that commit of theirs." in " ".join(reqdocs.item("R10.8").split())


def jos_key_with_subkeys(home, first_subkey="past its date"):
    """Jo's key as it was published (a main key that certifies, and a signing subkey S1) and as its owner has it
    today, with one more signing subkey, S2: (the main key's fingerprint, S1, S2, the copy published, the copy
    of today). "past its date": the key is of 2020 and S1 had a year to run, and today's copy gives it five more."""
    os.makedirs(home, mode=0o700, exist_ok=True)
    then = ["--faked-system-time", "20200101T000000"] if first_subkey == "past its date" else []
    gpg(home, *then, "--passphrase", "", "--quick-gen-key", "Jo Subkeys <jo.subkeys@desk.coop>", "ed25519", "cert", "never")
    fpr = [line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys", "jo.subkeys@desk.coop").splitlines() if line.startswith("fpr:")][0]
    gpg(home, *then, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "1y" if then else "never")
    s1 = [line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    published = gpg(home, "--armor", "--export", fpr)
    if then:
        gpg(home, "--passphrase", "", "--quick-set-expire", fpr, "5y", s1)
    gpg(home, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    s2 = [line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][2]
    return fpr, s1, s2, published, gpg(home, "--armor", "--export", fpr)


def two_commits_a_trust_starts_at(repo, first_one, second_one, parents, key_file=""):
    """An unsigned first commit (with `key_file` as .appkata/keys/jo.asc), then two branches that each bring the
    file to the same text, signed as `first_one` and `second_one` say, joined by an unsigned merge that changes
    nothing, its parents in the order named: the two commits that last changed the file."""
    write(repo, TABLE + row("Xz", 5))
    if key_file:
        write(repo, key_file, ".appkata/keys/jo.asc")
    devtools.commit(repo, "first")
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, TABLE + row("Xz", 4))
    a = devtools.commit(repo, "Trust 4, again", **first_one)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    b = devtools.commit(repo, "Trust 4", **second_one)
    joined(repo, ["side"], parents, **FORGE)
    assert set(owners(repo, tip(repo))) == {a, b}
    return a, b


# #881's pass 5, C5-2 (CR1 #931; the owner's decision 14, made while away: A). An Authority's owner added a signing
# subkey and sent the key to keys.openpgp.org; the export was made before, and the keys folder wasn't updated. Add
# trust and a sync found the subkey there by the fingerprint the signature names; an import refused the Trust
# without asking. How it slipped past: the import had checks of its own, written beside Add trust's and the
# sync's, and each round added to one of the three what another already did. The class is "one question answered
# in three places": an import now judges the tip as a sync does (`sync.follow`), and is held here to what Add
# trust does with the same repository and the same key server.
@needs_gpg
@pytest.mark.parametrize("how", ["Add trust", "import"])
@pytest.mark.parametrize("older_copy", ["in the keys folder", "in the export alone"])
def test_a_subkey_only_the_key_server_has_is_found_there_by_an_import_as_by_add_trust(env, gnupg, how, older_copy):
    repo, db, root = env
    fpr, s1, s2, published, today = jos_key_with_subkeys(gnupg, "in its dates")
    write(repo, TABLE + row("Xz", 5))
    if older_copy == "in the keys folder":
        write(repo, published, ".appkata/keys/jo.asc")
    devtools.commit(repo, "first", gpg_key=s1 + "!", gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 4))
    latest = devtools.commit(repo, "Trust 4", gpg_key=s2 + "!", gnupghome=gnupg)
    http = KeyServer({fpr: today, s2: today})
    if how == "Add trust":
        p = sync.preview_trust(http, repo.url)
        said = p.error
        if not said:
            sync.add_trust(db, p, root)
    else:
        from appkata_core import transfer
        out = transfer.apply(db, http, {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
            {"kind": "gpg", "fingerprint": fpr, "key": published, "enabled": True}]}]}, root)
        said = "; ".join(out["problems"])
    # One request for the one key: by the fingerprint the latest signature names, the subkey's. (Where the keys
    # folder has the older copy, an import judges that key file first, whose owner the first subkey signed: the
    # request is the key's own, before that commit passes, and its answer has the new subkey.)
    by_main = how == "import" and older_copy == "in the keys folder"
    assert not said and http.asked == [KEY_SERVER + (fpr if by_main else s2)], (said, http.asked)
    t, a = db.one("SELECT * FROM trusts"), db.one("SELECT * FROM authorities")
    assert (t["verified_commit"], rows(db, t["id"])["Xz"]["trust"]) == (latest, 4)
    assert (a["fingerprint"], a["last_commit"]) == (fpr, latest) and gitsig.key_fingerprints(a["key"]) == {fpr, s1, s2}
    # an import that finds the key nowhere still refuses, and says which change
    if how == "import":
        db.x("DELETE FROM trusts")
        db.x("DELETE FROM authorities")
        out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
            {"kind": "gpg", "fingerprint": fpr, "key": published, "enabled": True}]}]}, root)
        assert (out["trusts"], out["problems"]) == (0, [f"Reviews: the latest change of AppKata.md ({latest[:7]}) isn't signed by one of its authorities"])


# #881's pass 5, C5-1 (CR1 #930). The export's key has the Authority's subkey S1 past its date; its owner gave S1 a
# new date and added S2 at keys.openpgp.org alone, and the two commits the Trust starts at are signed with S1 and
# with S2. The import checked each once, in the history's order, and asked the key server only when it met the
# expired one: listed S1 first the Trust was added, listed S2 first it was refused with nothing asked. How it
# slipped past: D4-1's test had one commit. The class is #899's, an answer that depends on the order a history
# lists its commits in, so the same repository is imported with the merge's parents in both orders.
@needs_gpg
@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("on_main", ["the subkey past its date", "the subkey the key server alone has"])
def test_an_import_adds_the_same_trust_whichever_of_the_commits_it_starts_at_the_history_lists_first(env, gnupg, parents, on_main):
    from appkata_core import transfer
    repo, db, root = env
    fpr, s1, s2, published, today = jos_key_with_subkeys(gnupg)
    by_s1, by_s2 = ({"gpg_key": sub + "!", "gnupghome": gnupg} for sub in (s1, s2))
    side, main = (by_s2, by_s1) if on_main == "the subkey past its date" else (by_s1, by_s2)
    a, b = two_commits_a_trust_starts_at(repo, side, main, parents, key_file=published)
    http = KeyServer({fpr: today, s2: today})
    out = transfer.apply(db, http, {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
        {"kind": "gpg", "fingerprint": fpr, "key": published, "enabled": True}]}]}, root)
    assert (out["trusts"], out["problems"]) == (1, []), out
    assert len(http.asked) == 1 and http.asked[0] in (KEY_SERVER + fpr, KEY_SERVER + s2), http.asked       # one key, one request
    stored = db.one("SELECT * FROM authorities")
    assert gitsig.key_fingerprints(stored["key"]) == {fpr, s1, s2} and stored["last_commit"] in (a, b)
    assert rows(db, db.one("SELECT id FROM trusts")["id"])["Xz"]["trust"] == 4


# #881's pass 5, B5-1 (CR1 #926). The same key as above, at Add trust: the commit signed with S1 is "expired" with the
# folder's copy, so the key server is asked by the main fingerprint and its copy taken (D4-1); the commit signed
# with S2 is "the key isn't known" with the folder's copy, and the shortcut for a later commit (B4-1) tried only
# the keys that had been looked for and found, where D4-1's request kept its answer apart. So S2 was looked for at
# the key server again: two requests for one key, or one, by the order of the two commits. How it slipped past:
# B4-1's test and D4-1's each had one way a key comes from the key server. The class is "two records of one
# thing, each read by one of two rules", so the two ways meet here, in both orders.
@needs_gpg
@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("on_main", ["the subkey past its date", "the subkey the key server alone has"])
def test_add_trust_asks_once_for_a_key_past_its_date_whose_other_commit_a_subkey_of_the_new_copy_signed(env, gnupg, parents, on_main):
    repo, db, root = env
    fpr, s1, s2, published, today = jos_key_with_subkeys(gnupg)
    by_s1, by_s2 = ({"gpg_key": sub + "!", "gnupghome": gnupg} for sub in (s1, s2))
    side, main = (by_s2, by_s1) if on_main == "the subkey past its date" else (by_s1, by_s2)
    a, b = two_commits_a_trust_starts_at(repo, side, main, parents, key_file=published)
    http = KeyServer({fpr: today, s2: today})
    p = sync.preview_trust(http, repo.url)
    assert not p.error, p.error
    assert len(http.asked) == 1 and http.asked[0] in (KEY_SERVER + fpr, KEY_SERVER + s2), http.asked        # it was the two, in one order
    (signer,) = p.signers
    assert signer["fingerprint"] == fpr and gitsig.key_fingerprints(signer["key"]) == {fpr, s1, s2}
    said = " ".join(reqdocs.item("R10.7.4").split())
    assert "once for each OpenPGP key that signed a commit the Trust would start at" in said


NO_ANSWER_SAYS = ("A key server that gave no answer (a request timed out, couldn't connect, met its rate limit, or ended in HTTP 502, "
                  "503 or 504 or in an answer cut short) is asked nothing more in that Sync, import or Add trust.")


@needs_gpg
@pytest.mark.parametrize("how", ["times out", "answers 429", "answers that it has no such key"])
def test_add_trust_asks_a_key_server_that_gave_no_answer_nothing_more(env, gnupg, how):
    # R10.7.4 said it of a Sync and an import; Add trust does the same and nothing said so (#881's review, B4-5). Two
    # commits changed the file last, Jo's and Nadia's, both keys in the keys folder: two requests, or one without an answer
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    write(repo, keys.key(1), ".appkata/keys/nadia.asc")
    keys.commit(repo, "first")
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "Trust 4, again", who=1)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "Trust 4")
    merge(repo, "side")
    http = SilentKeyServer(how)
    p = sync.preview_trust(http, repo.url)
    assert not p.error and {s["fingerprint"] for s in p.signers} == {keys.fingerprint(0), keys.fingerprint(1)}, p.error
    assert len(http.asked) == (2 if how == "answers that it has no such key" else 1) and len(set(http.asked)) == len(http.asked)
    assert NO_ANSWER_SAYS in " ".join(reqdocs.item("R10.7.4").split())


@needs_gpg
def test_a_key_found_at_the_key_server_when_a_trust_is_added_is_asked_for_once(env, gnupg):
    # Add trust looks at the key server for a key the keys folder lacks (R10.7.1): what it has of the key is then in
    # the key found, a revocation too, and the key isn't asked for a second time
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    first = keys.commit(repo, "first")
    http = KeyServer({fpr: keys.key(0)})
    p = sync.preview_trust(http, repo.url)
    assert not p.error and [s["fingerprint"] for s in p.signers] == [fpr] and http.asked == [KEY_SERVER + fpr], p.error
    http = KeyServer({fpr: revoked_copy(gnupg, fpr)})
    assert sync.preview_trust(http, repo.url).error == f"The signature on {first[:7]}, which last changed AppKata.md, couldn't be verified: the signing key was revoked."
    assert http.asked == [KEY_SERVER + fpr]


@needs_gpg
@pytest.mark.parametrize("how", ["times out", "answers that it has no such key"])
def test_an_import_asks_a_key_server_that_gave_no_answer_nothing_more(tmp_path, gnupg, monkeypatch, serve, how):
    # two Trusts in one file, each starting at a commit Jo signed: a key server that is down is waited for once
    from appkata_core import transfer
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    db, root, trusts = DB(str(tmp_path / "data" / "appkata.db")), str(tmp_path / "data"), []
    keys = GpgKeys(gnupg)
    jo = keys.fingerprint(0)
    for name in ("one", "two"):
        repo = serve(str(tmp_path / name))
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        write(repo, TABLE + row("Xz", 5))
        keys.commit(repo, "first")
        trusts.append({"url": repo.url, "name": name, "authorities": [{"kind": "gpg", "fingerprint": jo, "key": keys.key(0)}]})
    http = SilentKeyServer(how)
    out = transfer.apply(db, http, {"sources": [], "trusts": trusts}, root)
    assert out["trusts"] == 2 and not out["problems"], out
    assert http.asked == [KEY_SERVER + jo] * (1 if how == "times out" else 2)



@needs_gpg
def test_the_demos_build_asks_no_key_server_about_the_keys_it_makes(tmp_path, monkeypatch):
    # scripts/demo_data.py adds a Trust signed with an OpenPGP key it makes on the spot (Mara's), and adding a Trust
    # asks the key server about each OpenPGP signer's key: the build answers that itself (`NoKeyServer`), so it sends
    # no made-up fingerprint anywhere and stays offline, which the tour's data is built on (tests/test_demo_remake.py)
    import importlib.util
    spec = importlib.util.spec_from_file_location("demo_data", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "demo_data.py"))
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    asked = []

    def request(self, url, **kw):
        asked.append(url)
        raise Unreachable("the build is offline")
    monkeypatch.setattr(Http, "request", request)
    demo.build(str(tmp_path / "tour-data"))
    assert asked == []
    db = DB(str(tmp_path / "tour-data" / "appkata.db"))
    assert db.one("SELECT COUNT(*) AS n FROM authorities WHERE kind='gpg'")["n"] == 1         # Mara's, added all the same
    # ...and the build has ended the gpg-agent of the home it made that key in (CR1, #1076): the agent, and its
    # scdaemon, outlived each test that builds the demo, and the run. gpgconf's kill returns before the agent has
    # gone, so it is given a while (Linux's list of processes; elsewhere nothing is listed)
    from test_install_review import _agents_of
    home = str(tmp_path / "tour-data" / "gnupg-mara")
    assert os.path.isdir(home)
    until = time.monotonic() + 30
    while (left := _agents_of(home)) and time.monotonic() < until:
        time.sleep(0.05)
    assert left == [], "the demo's build left its gpg-agent running:\n" + "\n".join(left)


@needs_gpg
@pytest.mark.parametrize("server", ["has the key as it is", "has it revoked"])
def test_an_authoritys_key_found_by_its_subkeys_fingerprint_is_asked_for_once_in_a_sync(env, gnupg, server):
    # #881's review, B3-2. A change signed with a signing subkey the stored key lacks: the key is looked for by the
    # fingerprint the signature names (R10.7.1), found at the key server and stored, and the tip is judged again. Its
    # change was then asked about a second time, by the Authority's fingerprint: two requests in a sync for one key,
    # where R10.7.4 has one. The one answer is the key server's copy of the key, a revocation too.
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "Trust 4 for xz", gpg_key=sub + "!", gnupghome=gnupg)
    http = KeyServer({sub: gpg(gnupg, "--armor", "--export", fpr) if server == "has the key as it is" else revoked_copy(gnupg, fpr)})
    problem, detail, trust = after_sync(env, tid, http)
    assert http.asked == [KEY_SERVER + sub]                # it was this, and then KEY_SERVER + fpr
    if server == "has it revoked":
        assert (problem, detail, trust) == ("bad", f"Commit {theirs[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied.", 5)
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    else:
        assert (problem, detail, trust) == ("", "", 4)
    # the next sync is another sync: a change by the key is asked about, by the Authority's fingerprint
    if server == "has the key as it is":
        write(repo, TABLE + row("Xz", 2))
        keys.commit(repo, "Trust 2 for xz")
        del http.asked[:]
        assert after_sync(env, tid, http) == ("", "", 2) and http.asked == [KEY_SERVER + fpr]


@needs_gpg
def test_an_authoritys_key_found_in_the_keys_folder_is_still_asked_of_the_key_server(env, gnupg):
    # the other place a key is found in (R10.7.1): the folder says nothing of the key server's copy, so the one request
    # R10.7.4 has before the key's change is applied is made, and a revocation there refuses the change
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    db.x("UPDATE authorities SET key='' WHERE trust_id=? AND fingerprint=?", (tid, fpr))        # an Authority stored without its key
    write(repo, TABLE + row("Xz", 0))
    theirs = keys.commit(repo, "Trust 0 for xz")
    http = KeyServer({fpr: revoked_copy(gnupg, fpr)})
    assert after_sync(env, tid, http) == ("bad", f"Commit {theirs[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied.", 5)
    assert http.asked == [KEY_SERVER + fpr]


@needs_gpg
def test_the_key_server_is_asked_once_a_sync_for_a_key_and_only_when_the_sync_has_a_change_by_it_to_apply(env, gnupg):
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    nadia = keys.fingerprint(1)
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,1,0)", (tid, "gpg", nadia, keys.key(1)))
    http = KeyServer({fpr: keys.key(0), nadia: keys.key(1)})
    assert after_sync(env, tid, http) == ("", "", 5) and http.asked == []           # nothing new
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "Trust 4 for xz", **other)
    write(repo, keys.key(1), ".appkata/keys/nadia.asc")
    devtools.commit(repo, "nadia's key", **other)
    assert after_sync(env, tid, http) == ("", "", 4) and http.asked == []           # changes, and none by an OpenPGP key
    for trust in (3, 2, 1):
        write(repo, TABLE + row("Xz", trust))
        keys.commit(repo, f"Trust {trust} for xz")
    assert after_sync(env, tid, http) == ("", "", 1) and http.asked == [KEY_SERVER + fpr]       # three by Jo: once, and not Nadia's
    assert after_sync(env, tid, http) == ("", "", 1) and http.asked == [KEY_SERVER + fpr]       # they are applied: not again
    # a disabled Authority's change isn't going to be applied, and nothing is asked for it
    db.x("UPDATE authorities SET enabled=0 WHERE trust_id=? AND fingerprint=?", (tid, nadia))
    write(repo, TABLE + row("Xz", 0))
    keys.commit(repo, "Trust 0 for xz", who=1)
    assert after_sync(env, tid, http)[::2] == ("disabled", 1) and http.asked == [KEY_SERVER + fpr]
    db.x("UPDATE authorities SET enabled=1 WHERE trust_id=? AND fingerprint=?", (tid, nadia))
    assert after_sync(env, tid, http) == ("", "", 0) and http.asked == [KEY_SERVER + fpr, KEY_SERVER + nadia]
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "once in a sync for a key, and only in a sync that has a change by that key that isn't applied yet" in r


# The owner's decision of Dec 24 on #881's round 2 (walk thru item 2, B): the key server is asked through the Http
# every request uses, which asks a host that timed out three times, about a minute, and since #839's decision 9 a
# Sync asks for each OpenPGP Authority with a change to apply, in each Trust. How it slipped past: the request
# was a rare one (a key not found, an expired key), and its cost was never multiplied. The class is "one host's
# silence paid for once for each thing that asks it", so a whole Sync is held here to one request without an
# answer, and an answer that says no is told from none.
class SilentKeyServer(KeyServer):
    """A key server that gives no answer, in the way named, or answers that it has no such key."""

    def __init__(self, how):
        super().__init__()
        self.error = {"times out": Unreachable("couldn't reach keys.openpgp.org: timed out", timeout=True, no_answer=True),
                      "can't be connected to": Unreachable("couldn't reach keys.openpgp.org: [Errno 111] Connection refused",
                                                           timeout=False, no_answer=True),
                      "answers that it has no such key": NotFound("https://keys.openpgp.org/ not found"),
                      **{f"has a gateway that answers {code}": Unreachable(f"keys.openpgp.org answered HTTP {code}", status=code)
                         for code in (502, 503, 504)},
                      "answers with an error": Unreachable("keys.openpgp.org answered HTTP 500", status=500),
                      "answers 429": RateLimited("keys.openpgp.org", time.time() + 60, 429)}[how]

    def text(self, url, *args, **kwargs):
        self.asked.append(url)
        raise self.error


@needs_gpg
@pytest.mark.parametrize("how", ["times out", "can't be connected to", "has a gateway that answers 502", "has a gateway that answers 503",
                                 "has a gateway that answers 504", "answers that it has no such key", "answers with an error", "answers 429"])
def test_a_key_server_that_gave_no_answer_is_asked_nothing_more_in_that_sync(tmp_path, gnupg, monkeypatch, serve, how):
    # Two Trusts, each with a change by Jo, an OpenPGP Authority of both, to apply; the second also has a change
    # signed with Nadia's key, which is found nowhere. Three requests in one Sync, to a key server that answers each
    db, root, repos, tids = two_trusts(tmp_path, monkeypatch, serve)
    keys = GpgKeys(gnupg)
    jo, nadia = keys.fingerprint(0), keys.fingerprint(1)
    for repo, tid in zip(repos, tids):
        db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key) VALUES(?,?,?,?)", (tid, "gpg", jo, keys.key(0)))
        write(repo, TABLE + row("Xz", 3))
        keys.commit(repo, "Trust 3 for xz")
    write(repos[1], TABLE + row("Xz", 0))
    theirs = keys.commit(repos[1], "Trust 0 for xz", who=1)
    silent = how in ("times out", "can't be connected to", "answers 429") or "gateway" in how    # (a gateway's answer wasn't: B3-3; a 429: B4-3)
    http = SilentKeyServer(how)
    sync.sync_all(db, http, root=root)
    one, two = (db.one("SELECT * FROM trusts WHERE id=?", (tid,)) for tid in tids)
    # nothing is lost by it: Jo's changes are applied with the stored key, and Nadia's is the change whose key isn't found
    assert (one["problem"], rows(db, tids[0])["Xz"]["trust"]) == ("", 3)
    # and its row says where the key was looked for: the key server only when it answered (R10.8). It said "looked in
    # .appkata/keys/ and keys.openpgp.org" of a key server that was never asked for this key (#881's review, B3-6)
    looked = "looked in .appkata/keys/; keys.openpgp.org gave no answer" if silent else "looked in .appkata/keys/ and keys.openpgp.org"
    row_says = (f"The OpenPGP key {nadia[-16:]} that signed {{}}, which last changed AppKata.md, couldn't be found ({looked}). "
                "Nothing newer is applied.")
    # (nothing of the second Trust's tip is applied, and Jo's change under Nadia's is no owner: nobody is asked about it)
    assert (two["problem"], two["problem_detail"], rows(db, tids[1])["Xz"]["trust"]) == ("no-key", row_says.format(theirs[:7]), 5)
    assert http.asked == ([KEY_SERVER + jo] if silent else [KEY_SERVER + jo, KEY_SERVER + nadia])       # it was three, to a silent one
    # the next Sync asks again: what it knows of the key server is one Sync's
    del http.asked[:]
    sync.sync_all(db, http, root=root)
    assert http.asked == [KEY_SERVER + nadia]                     # the one change left to apply
    # (the request for this very key is now the one without an answer, where the key server is silent: the row says so too)
    assert db.one("SELECT problem_detail FROM trusts WHERE id=?", (tids[1],))["problem_detail"] == row_says.format(theirs[:7])
    # and a Trust synced by itself (Trust signer) has its own: Jo's next change and Nadia's ask once, or each
    git_(repos[1], "reset", "-q", "--hard", "HEAD~1")
    write(repos[1], TABLE + row("Xz", 2))
    keys.commit(repos[1], "Trust 2 for xz")
    write(repos[1], TABLE + row("Xz", 0))
    again = keys.commit(repos[1], "Trust 0 for xz", who=1)
    del http.asked[:]
    sync.sync_trust(db, http, tids[1], root)
    assert http.asked == [KEY_SERVER + nadia]          # Jo's change under Nadia's is no owner: nothing is asked about it
    assert rows(db, tids[1])["Xz"]["trust"] == 5
    assert db.one("SELECT problem_detail FROM trusts WHERE id=?", (tids[1],))["problem_detail"] == row_says.format(again[:7])
    r = " ".join(reqdocs.item("R10.8").split())
    assert ("the Trust row's warning names the key, the commit and where it was looked for: the key server only when it "
            "answered.") in r
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert NO_ANSWER_SAYS in r


@pytest.mark.parametrize("answer, requests, waits, after", [
    (503, 3, [1.5, 3.0], 0), (502, 3, [1.5, 3.0], 0), (504, 3, [1.5, 3.0], 0),      # a gateway's: asked again twice, then no more
    (500, 1, [], 1), (404, 1, [], 1), (403, 1, [], 1),                              # an answer: the next key is asked
    ("times out", 3, [1.5, 3.0], 0), ("refuses the connection", 1, [], 0),
    # an answer cut short is asked for again twice too, and was then an answer (D4-2, the owner's decision 9 of Dec 24)
    ("ends before its Content-Length", 3, [1.5, 3.0], 0), ("ends in the middle of a chunk", 3, [1.5, 3.0], 0),
    # the key server's limit: Http sends it nothing more until the limit's time, so no later key is asked for, and a
    # 429 was an answer all the same, with each later key "looked for" there (#881's review, B4-3)
    (429, 1, [], 0), ("429 with Retry-After: 30", 1, [], 0), ("403 with Retry-After: 30", 1, [], 0), ("503 with Retry-After: 30", 1, [], 0)])
def test_what_http_itself_says_of_a_key_server_is_read_as_an_answer_or_as_none(monkeypatch, answer, requests, waits, after):
    # #881's review, B3-3: the errors above are stand-ins' own. Here Http makes them, from what its opener raises, so
    # what `_key_server` reads (an error's `no_answer`, `timeout` and `status`) is what Http writes. A gateway's 502,
    # 503 or 504 is asked for again twice, like a timeout, and was then an answer: each key of a Sync paid the three
    # requests and their 4.5 seconds.
    import urllib.error
    from appkata_core import http as http_
    monkeypatch.undo()                      # the file's guard on Http.text: this Http has an opener of the test's, and no network
    slept, seen = [], []

    class Time:
        time, monotonic = staticmethod(http_.time.time), staticmethod(http_.time.monotonic)
        sleep = staticmethod(slept.append)
    monkeypatch.setattr(http_, "time", Time)

    class Short:                 # an answer of 4 bytes that declared 96
        headers = {"Content-Length": "96"}
        __init__ = lambda self: setattr(self, "left", [b"half"])        # noqa: E731
        read = lambda self, size: self.left.pop() if self.left else b""        # noqa: E731
        __enter__, __exit__, geturl = (lambda self: self), (lambda self, *a: None), (lambda self: KEY_SERVER + "A" * 40)

    def opener(request, timeout=0):
        seen.append(request.full_url)
        if answer == "times out":
            raise urllib.error.URLError(TimeoutError("timed out"))
        if answer == "refuses the connection":
            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        if answer == "ends in the middle of a chunk":
            raise http_.IncompleteRead(b"half", 96)
        if answer == "ends before its Content-Length":
            return Short()
        if isinstance(answer, str):
            raise urllib.error.HTTPError(request.full_url, int(answer[:3]), "an error", {"Retry-After": "30"}, None)
        raise urllib.error.HTTPError(request.full_url, answer, "an error", {}, None)
    http = Http({}, opener=opener)
    http._lookup = lambda host: ["93.184.216.34"]
    server = sync.KeyServer()
    assert sync._key_server(http, "A" * 40, server) == "" and seen == [KEY_SERVER + "A" * 40] * requests and slept == waits
    assert sync._key_server(http, "B" * 40, server) == "" and seen[requests:] == [KEY_SERVER + "B" * 40] * after
    assert server.no_answer == (after == 0)
    # and a key that wasn't found is said to have been looked for at the key server only when it answered (R10.8)
    assert sync._looked(server) == ("looked in .appkata/keys/; keys.openpgp.org gave no answer" if after == 0 else
                                    "looked in .appkata/keys/ and keys.openpgp.org")


@needs_gpg
@pytest.mark.parametrize("how", ["times out", "has a gateway that answers 503", "answers that it has no such key"])
def test_add_trust_says_where_a_key_that_wasnt_found_was_looked_for(env, gnupg, how):
    # R10.7.1: "the dialog says which key was looked for and where". The key server is one of the places only when
    # it answered (the row's sibling: #881's review, B3-6)
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    first = keys.commit(repo, "first")                 # no keys folder: the key is looked for at the key server
    http = SilentKeyServer(how)
    looked = "looked in .appkata/keys/ and keys.openpgp.org" if how.startswith("answers") else "looked in .appkata/keys/; keys.openpgp.org gave no answer"
    assert sync.preview_trust(http, repo.url).error == (f"The OpenPGP key {keys.fingerprint(0)[-16:]} that signed {first[:7]}, "
                                                        f"which last changed AppKata.md, couldn't be found ({looked}).")
    assert http.asked == [KEY_SERVER + keys.fingerprint(0)]


@needs_gpg
def test_what_the_key_server_adds_to_an_authoritys_key_is_taken_in_before_its_change_is_checked(env, gnupg):
    # A signing subkey Jo added since, which no commit publishes: the key server's copy has it, and it is in the stored
    # key once a change Jo signed is applied, for the change the subkey signs at a later sync
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "Trust 4 for xz", gpg_key=fpr + "!", gnupghome=gnupg)
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    newer = gpg(gnupg, "--armor", "--export", fpr)
    http = KeyServer({fpr: newer})
    assert after_sync(env, tid, http) == ("", "", 4) and http.asked == [KEY_SERVER + fpr]
    assert stored_key(db, tid, fpr) == gitsig.gpg_key_of(fpr, [newer]) != keys.key(0)
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "Trust 3 for xz", gpg_key=sub + "!", gnupghome=gnupg)
    http = KeyServer()
    assert after_sync(env, tid, http) == ("", "", 3) and http.asked == [KEY_SERVER + fpr]       # not "couldn't be found"


@needs_gpg
@pytest.mark.parametrize("published_by", ["the key's owner", "another Authority"])
def test_a_key_revoked_at_the_key_server_signs_no_unapplied_change_the_commit_publishing_its_revocation_neither(env, gnupg, published_by):
    # What the key server says has no commit it counts from (R10.7.4): once it has the revocation, a follower that
    # hasn't applied the key's changes applies none of them, and the owner's own publishing commit, signed with that
    # key, is one of them: the Trust halts at the key file until another Authority signs a commit on top of it.
    # Another Authority's publishing commit is applied, and the Trust goes on from it.
    repo, db, root = env
    keys, tid, fpr, first, other = a_trust_of_jos(env, gnupg)
    revoked = revoked_copy(gnupg, fpr)
    write(repo, revoked, ".appkata/keys/jo.asc")
    publishing = keys.commit(repo, "my key, revoked") if published_by == "the key's owner" else devtools.commit(repo, "jo's key, revoked", **other)
    http = KeyServer({fpr: revoked})
    if published_by == "the key's owner":
        t = synced_with(env, tid, http)
        assert (t["problem"], t["problem_detail"]) == ("bad", (
            f"Commit {publishing[:7]}, which last changed .appkata/keys/jo.asc: the signing key was revoked. Nothing newer is applied.")), dict(t)
        assert t["verified_commit"] == first and rows(db, tid)["Xz"]["trust"] == 5 and http.asked == [KEY_SERVER + fpr]
        del http.asked[:]
    # another Authority's commit on top answers for the key file as it stands (R10.7.5), and the Trust goes on
    write(repo, TABLE + row("Xz", 4))
    after = devtools.commit(repo, "Trust 4 for xz", **other)
    t = synced_with(env, tid, http)
    assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"], http.asked) == ("", after, 4, []), dict(t)
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "the commit in which its owner publishes that revocation neither" in r


@needs_gpg
@pytest.mark.parametrize("by", ["nobody", "somebody else", "the key that is revoked"])
def test_a_revocation_taken_out_of_the_tip_before_a_follower_synced_it_is_the_key_servers_to_tell(env, gnupg, by):
    # #839's review, B2-1b, under the owner's model (#899): the key's owner publishes its revocation, and whoever took
    # the key, or can push, deletes the file before a follower has synced it, then signs a change with the key. The
    # files are read as the tip has them and the history is only how an owner is found, so the Trust's own history
    # no longer tells this follower of the revocation: keys.openpgp.org does (R10.7.4), asked before the key's
    # change passes. Under the walk of every change the revoking commit's folder was read on the way.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/jo.asc")
    keys.commit(repo, "the key, revoked")                                   # its owner's, before any follower synced
    git_(repo, "rm", "-q", ".appkata/keys/jo.asc")                          # and whoever took the key, or can push, deletes it
    who = {"nobody": {}, "somebody else": {"ssh_seed": B}, "the key that is revoked": {"gpg_key": fpr, "gnupghome": gnupg}}[by]
    hidden = devtools.commit(repo, "tidying", author="Eve", email="eve@x.org", **who)
    write(repo, TABLE + row("Xz", 0))
    second = keys.commit(repo, "second")
    got = gitsig.Owned(repo, second, "AppKata.md", first)
    assert (got.removed, got.owners) == ([".appkata/keys/jo.asc"], {".appkata/keys/jo.asc": [hidden], "AppKata.md": [second]})
    http = KeyServer({fpr: revoked_copy(gnupg, fpr)})
    for _ in range(2):
        t = synced_with(env, tid, http)
        assert rows(db, tid)["Xz"]["trust"] == 5 and t["verified_commit"] == first, dict(t)          # it was 0
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"} and http.asked == [KEY_SERVER + fpr]
        # the key file's removal is judged first, by the commit that removed it; the revoked key's commit on top of it
        # vouches for nothing
        # (R10.8's row for it, since #945's U01-3: the row names that commit and why its signature doesn't verify)
        said = {"nobody": ("unsigned", f".appkata/keys/jo.asc was last changed by commit {hidden[:7]} (Eve), which isn't signed, and "
                                       f"commit {second[:7]}, which is built on it and names an authority's key, has a signature that "
                                       "doesn't verify: the signing key was revoked. Nothing newer is applied."),
                "somebody else": ("unknown-signer", f"eve@x.org signed {hidden[:7]}, which last changed .appkata/keys/jo.asc"),
                "the key that is revoked": ("bad", f"Commit {hidden[:7]}, which last changed .appkata/keys/jo.asc: the signing key was "
                                                   "revoked. Nothing newer is applied.")}[by]
        assert (t["problem"], t["problem_detail"]) == said
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "Whoever can push to the Trust's repository chooses the history a follower is given, and can leave out a revocation's commit" in r
    # the limit, said plainly: with a key server that doesn't have the revocation either, this follower has nothing
    # to go by, and the key's change is applied (the removal passes by the key's own commit on top of it)
    db.x("UPDATE authorities SET key=? WHERE trust_id=? AND fingerprint=?", (keys.key(0), tid, fpr))
    db.x("DELETE FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    t = synced_with(env, tid, KeyServer())
    assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == ("", second, 0), dict(t)


@needs_gpg
@pytest.mark.parametrize("first_parent", ["the main line's commit", "the keys branch's commit"])
def test_a_revocation_published_on_a_branch_counts_for_the_merge_that_joins_it(env, gnupg, first_parent):
    # The key files are read as the tip has them, before AppKata.md is judged (R10.7.4), so a revocation published
    # on either side of a merge counts for the merge. Under the walk the folder was read only where the verified
    # commit moved, so which of two branches the walk met first decided whether the merge above them was checked
    # with the revocation (CR1 #875): both orders of the merge's parents are here.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    git_(repo, "checkout", "-q", "-b", "keys")
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/jo.asc")
    revoking = devtools.commit(repo, "jo's key, revoked", **other)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", **other)
    m = joined(repo, ["keys"], "its own first" if first_parent == "the main line's commit" else "the other one first",
               TABLE + row("Xz", 0), gpg_key=fpr, gnupghome=gnupg)              # signed by whoever took the key
    assert owners(repo, m, since=first) == [m] and owners(repo, m, ".appkata/keys/jo.asc", first) == [revoking] and four != first
    for _ in range(2):
        t = synced(env, tid)
        assert (t["problem"], t["problem_detail"]) == ("bad", f"Commit {m[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied."), dict(t)
        assert (t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == (first, 5)         # nothing of that tip, in either order
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}


# ---------------------------------------------------------------- a revoked key's change beside its revocation (CR1 #873)
# A revocation counted for the commits the walk came to after the commit that publishes it, and git lists two
# commits that neither is built on in the order of the parents of the merge that joins them: whoever held a
# stolen key signed a change on a branch begun before the revocation, named that branch first in the merge, and
# the change was applied. How it slipped past: the one test of a branch had the merge signed by the revoked key,
# never a commit beside the revocation, and its two cases walked one order (CR1 #875). The class is "what a
# commit is checked with depends on the order git lists unordered commits in", so each test here builds one
# history in both orders of the joining merge's parents, says which order the walk has, and asserts the commit
# and the version applied. The invariant: no commit that isn't under the publishing commit is applied with a key
# that commit revokes.
FIRST_PARENT = ["the revoking commit", "the revoked key's commit"]


def beside_a_revocation(env, gnupg, first_parent, revoked_by="another Authority", merge_by="nobody", on_top=""):
    """A Trust added at `first`, Jo's key revoked on main (`revoking`), a change signed with that key on a branch
    begun at `first` (`theirs`), with an unsigned commit on top of it when `on_top` says so, and the merge that
    joins the two, its first parent as named: (tid, Jo's fingerprint, {name: commit}), each file's owner checked."""
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    c = {"first": keys.commit(repo, "first")}
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other, stolen = second_authority(db, tid), {"gpg_key": fpr, "gnupghome": gnupg}
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/jo.asc")
    c["revoking"] = devtools.commit(repo, "jo's key, revoked", **(stolen if revoked_by == "the key's owner" else other))
    git_(repo, "checkout", "-q", "-b", "taken", c["first"])
    write(repo, TABLE + row("Xz", 0))
    c["theirs"] = devtools.commit(repo, "Trust 0 for xz", author="Eve", email="eve@x.org", **stolen)
    branch = ["theirs"]
    if on_top:
        write(repo, TABLE + row("Xz", 0) + row("Evil", 5))
        c["on top"] = devtools.commit(repo, "a row of my own", author="Eve", email="eve@x.org")
        branch.append("on top")
    git_(repo, "checkout", "-q", "main")
    who = {"author": "Eve", "email": "eve@x.org", **(stolen if merge_by == "the revoked key" else {})}
    c["merge"] = joined(repo, ["taken"], "its own first" if first_parent == "the revoking commit" else "the other one first", **who)
    assert git_(repo, "rev-list", "--parents", "-1", c["merge"]).stdout.split()[1] == c["revoking" if first_parent == "the revoking commit" else branch[-1]]
    # the merge brings nothing new to either file: each one's owner is the commit of the side that changed it
    assert owners(repo, c["merge"], since=c["first"]) == [c[branch[-1]]]
    assert owners(repo, c["merge"], ".appkata/keys/jo.asc", c["first"]) == [c["revoking"]]
    return tid, fpr, c


@needs_gpg
@pytest.mark.parametrize("first_parent", FIRST_PARENT)
@pytest.mark.parametrize("merge_by", ["nobody", "the revoked key"])
@pytest.mark.parametrize("revoked_by", ["the key's owner", "another Authority"])
def test_a_revoked_keys_change_on_a_branch_beside_its_revocation_is_refused_whichever_the_merge_names_first(
        env, gnupg, first_parent, merge_by, revoked_by):
    repo, db, root = env
    tid, fpr, c = beside_a_revocation(env, gnupg, first_parent, revoked_by, merge_by)
    for n in range(2):                     # and at the next sync
        t = synced(env, tid)
        # (at the next sync AppKata's copy knows the key as revoked, and the commit in which its owner published that,
        # still not applied, is the first that doesn't pass: R10.7.4)
        at, file = (c["revoking"], ".appkata/keys/jo.asc") if n and revoked_by == "the key's owner" else (c["theirs"], "AppKata.md")
        assert (t["problem"], t["problem_detail"]) == ("bad", (
            f"Commit {at[:7]}, which last changed {file}: the signing key was revoked. Nothing newer is applied.")), dict(t)
        assert t["verified_commit"] == c["first"] and rows(db, tid)["Xz"]["trust"] == 5           # it was theirs, and 0
        # the revocation is taken in though the Trust halts: the key file passed
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert last[fpr] == c["first"]         # never the refused commit, and nothing of a tip that isn't applied
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("A revocation counts for every change that isn't applied yet, whether the revoked key signed that change before or "
            "after the commit that publishes the revocation") in r


@needs_gpg
@pytest.mark.parametrize("first_parent", ["the applied change", "the revoking commit"])
def test_a_change_already_applied_stays_applied_when_its_keys_revocation_arrives_beside_it(env, gnupg, first_parent):
    # The owner's decision 2 of Dec 24 on #881: the same two branches as above, synced at two times. Jo's change is
    # applied by one sync; the revocation of Jo's key, on a branch begun before that change, is merged afterward.
    # An owner that is applied isn't judged again (R10.7): the change stays, the key is revoked from then on.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    write(repo, TABLE + row("Xz", 4))
    theirs = keys.commit(repo, "Trust 4 for xz")
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == ("", theirs, 4), dict(t)      # applied
    git_(repo, "checkout", "-q", "-b", "keys", first)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/jo.asc")
    revoking = devtools.commit(repo, "jo's key, revoked", **other)
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["keys"], "its own first" if first_parent == "the applied change" else "the other one first", **other)
    assert owners(repo, m, since=theirs) == [] and owners(repo, m, ".appkata/keys/jo.asc", theirs) == [revoking]
    for _ in range(2):
        t = synced(env, tid)
        assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == ("", m, 4), dict(t)       # and it stays
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    write(repo, TABLE + row("Xz", 0))
    after = keys.commit(repo, "Trust 0 for xz")                   # the key's changes from then on are refused
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"]) == ("bad", f"Commit {after[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied."), dict(t)
    assert t["verified_commit"] == m and rows(db, tid)["Xz"]["trust"] == 4
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("A version that is already applied stays applied when the revocation of the key that signed its owner arrives "
            "afterward: an owner that is applied isn't judged again (R10.7), and the revocation counts for that key's "
            "changes from then on.") in r


@needs_gpg
@pytest.mark.parametrize("first_parent", FIRST_PARENT)
def test_a_revocation_is_taken_in_when_the_trust_halts_at_another_file(env, gnupg, first_parent):
    # One more commit by whoever took the key, unsigned, on top of their change: the Trust halts at it. The key file
    # passed, so what it publishes is taken in all the same, in either order of the merge's parents (R10.7.4). Under
    # the walk the revocation was read only where the walk reached its commit before it stopped (#881's U01-1).
    repo, db, root = env
    tid, fpr, c = beside_a_revocation(env, gnupg, first_parent, on_top="an unsigned commit")
    for _ in range(2):
        t = synced(env, tid)
        assert (t["verified_commit"], t["problem"], t["problem_detail"]) == (c["first"], "unsigned", (
            f"AppKata.md was last changed by commit {c['on top'][:7]} (Eve), which isn't signed, and no authority has signed a "
            "commit built on it. Nothing newer is applied.")), dict(t)        # it was theirs, and 0
        assert rows(db, tid)["Xz"]["trust"] == 5 and key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "What the key files that passed publish is taken in." in r


@needs_gpg
def test_a_key_found_for_the_commit_a_trust_halts_at_is_still_a_revoked_key(env, gnupg):
    # A sync judges again once it has found a key for the commit a Trust halted at (R10.7.1): here a subkey that
    # whoever took Jo's key added to it, and signed their second commit with. The key found is Jo's, which the
    # tip's key file revokes. The second walk went on from the commit the first had verified, their first one, and
    # never looked back at it.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/jo.asc")
    revoking = devtools.commit(repo, "jo's key, revoked", **other)
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    git_(repo, "checkout", "-q", "-b", "taken", first)
    write(repo, TABLE + row("Xz", 0))
    theirs = keys.commit(repo, "Trust 0 for xz")
    write(repo, TABLE + row("Xz", 1))
    second = devtools.commit(repo, "Trust 1 for xz", gpg_key=sub + "!", gnupghome=gnupg)
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["taken"], "the other one first", author="Eve", email="eve@x.org")
    assert owners(repo, m, since=first) == [second] and theirs != second
    http = KeyServer({sub: gpg(gnupg, "--armor", "--export", fpr)})
    t = synced_with(env, tid, http)
    # the key was found, and the walk made again: the copy found is the key server's, so Jo's key isn't asked for again by
    # its own fingerprint before a change it signed is applied (R10.7.4; it was: #881's review, B3-2)
    assert http.asked == [KEY_SERVER + sub]
    assert (t["problem"], t["problem_detail"]) == ("bad", f"Commit {second[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied."), dict(t)
    assert t["verified_commit"] == first and rows(db, tid)["Xz"]["trust"] == 5 and revoking != first        # it was their second, and 1
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"}


@needs_gpg
def test_a_tip_judged_again_for_a_found_key_keeps_the_key_files_that_passed(env, gnupg):
    # Jo publishes the revocation of Jo's key on a branch, in a commit signed with that key: its key file passes,
    # with the copy that isn't revoked yet (R10.7.4). A key file on another branch is owned by a commit signed with
    # a subkey Nadia added since, so the key is looked for and the tip judged again. Judged a second time, now with
    # the revocation it had published itself, Jo's commit stopped the Trust at itself for good.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    jo, nadia = keys.fingerprint(0), keys.fingerprint(1)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,1,0)", (tid, "gpg", nadia, keys.key(1)))
    git_(repo, "checkout", "-q", "-b", "keys", first)
    write(repo, revoked_copy(gnupg, jo), ".appkata/keys/jo.asc")
    revoking = keys.commit(repo, "jo's key, revoked")
    gpg(gnupg, "--passphrase", "", "--quick-add-key", nadia, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", nadia).splitlines() if line.startswith("fpr:")][1]
    git_(repo, "checkout", "-q", "-b", "krita", first)
    write(repo, "notes\n", ".appkata/keys/notes.asc")
    theirs = devtools.commit(repo, "notes", gpg_key=sub + "!", gnupghome=gnupg)
    git_(repo, "checkout", "-q", "main")
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", **other)
    m = joined(repo, ["keys", "krita"], "", **FORGE)       # (unsigned: an Authority's merge would vouch for Nadia's file)
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    assert got.owners == {".appkata/keys/jo.asc": [revoking], ".appkata/keys/notes.asc": [theirs], "AppKata.md": [four]}
    http = KeyServer({sub: gpg(gnupg, "--armor", "--export", nadia)})
    t = synced_with(env, tid, http)
    # Jo's key before Jo's change passes; then the subkey was found, as Nadia's key, and the tip judged again: Nadia's
    # isn't asked for a second time by its own fingerprint (it was: #881's review, B3-2)
    assert http.asked == [KEY_SERVER + jo, KEY_SERVER + sub]
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", m), dict(t)         # it was "bad", at Jo's commit
    assert rows(db, tid)["Xz"]["trust"] == 4 and key_states(gnupg, stored_key(db, tid, jo)) == {jo: "r"}
    # Each Authority's Last signed is its change in the tip that was applied (R10.8), Jo's too, whose key file had
    # passed before the tip was judged again: it stayed at the Trust's first commit, since the second judging took
    # that file as passed and no longer had the check it passed by (#945's review, B2-1). How it slipped past: this
    # test asked what was applied, not by whom. The class is "a result put together from the last of several
    # rounds alone", so every Authority's Last signed is asked here, where the tip is judged twice.
    last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert last == {jo: revoking, nadia: theirs, SshKeys().fingerprint(1): four}, (first, last)
    assert "to the newest change of theirs in it, an owner or a commit that vouched" in " ".join(reqdocs.item("R10.8").split())


def synced_with(env, tid, http):
    repo, db, root = env
    sync.sync_trust(db, http, tid, root)
    return db.one("SELECT * FROM trusts WHERE id=?", (tid,))


@needs_gpg
@pytest.mark.parametrize("first_parent", ["the publishing commit", "the subkey's commit"])
def test_what_a_key_file_adds_to_a_key_counts_for_the_tips_other_files_in_either_order(env, gnupg, first_parent):
    # R10.7.4 (U55's decision 2, #839's item 6 asked again): the key files are read before AppKata.md is judged, so a
    # signing subkey that another Authority publishes on one side of a merge counts for a change the subkey signed
    # on the other side, whichever the merge names first. Under the walk it counted "in the history's order alone":
    # the same history was applied or stopped as a key that couldn't be found by the order of the merge's parents.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    write(repo, gpg(gnupg, "--armor", "--export", fpr), ".appkata/keys/jo.asc")
    publishing = devtools.commit(repo, "jo's key, with its new subkey", **other)
    git_(repo, "checkout", "-q", "-b", "krita", first)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "Trust 4 for xz", gpg_key=sub + "!", gnupghome=gnupg)
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["krita"], "its own first" if first_parent == "the publishing commit" else "the other one first", **FORGE)
    assert owners(repo, m, since=first) == [theirs] and owners(repo, m, ".appkata/keys/jo.asc", first) == [publishing]
    for n in range(2):
        http = KeyServer()
        t = synced_with(env, tid, http)
        assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == ("", m, 4), dict(t)
        # the main key's own, before its change passes (R10.7.4): at the first sync, as the second has no new change
        assert http.asked == [KEY_SERVER + fpr][n:]
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "So what a key's owner publishes counts wherever it sits in the history." in r
    assert "so does an earlier end date, and so do a signing subkey and a later date" in r


def in_a_copy_of(home, fpr, change):
    """The key `fpr` of the gpg home `home` as its owner publishes it after `change(copy)`, a change made to it in
    a home of its own (`copy`, with its secret key): in `home` the key still signs as it did."""
    copy = tempfile.mkdtemp(prefix="changed-")
    try:
        os.chmod(copy, 0o700)
        secret = subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", "", "--export-secret-keys", fpr],
                                env={**os.environ, "GNUPGHOME": home}, capture_output=True, check=True).stdout
        subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", "", "--import"],
                       env={**os.environ, "GNUPGHOME": copy}, input=secret, capture_output=True, check=True)
        change(copy)
        return gpg(copy, "--armor", "--export", fpr)
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": copy}, capture_output=True)
        shutil.rmtree(copy, ignore_errors=True)


TAKEN_AWAY = ["the revocation certificate by itself", "a designated revoker's revocation", "the revocation of its signing subkey",
              "an end date that has passed"]


@needs_gpg
@pytest.mark.parametrize("first_parent", ["the publishing commit", "the key's commit"])
@pytest.mark.parametrize("published", TAKEN_AWAY)
def test_a_change_beside_a_commit_that_takes_something_away_from_its_key_is_refused_in_either_order(env, gnupg, tmp_path, published,
                                                                                                    first_parent):
    # The check beside a publishing commit runs for whatever changed the stored copy of an Authority's key, and every
    # test of it published one thing, the revoked key's whole export (#881's review, B2-4). The class is "a rule said
    # of several things and tested on one": here is each other thing R10.7.4 names that takes something away from a
    # key, published by another Authority on main, with a change the key signed on a branch begun before, in both
    # orders of the merge's parents. The invariant is #873's: that change is applied in neither. Nothing of the
    # tip is, and what the key file takes away is taken in.
    repo, db, root = env
    os.makedirs(gnupg, mode=0o700)
    then = ["--faked-system-time", "20200101T000000"] if published == "an end date that has passed" else []
    gpg(gnupg, *then, "--passphrase", "", "--quick-gen-key", "Jo <jo@desk.coop>", "ed25519", "sign", "never")
    jo = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:"))
    fpr, signs, files = jo, jo, {}
    if published == "a designated revoker's revocation":       # of Careful's key, by Jo, whose key is in the folder
        fpr, pub = key_with_revoker(gnupg, "Careful <careful@desk.coop>", jo)
        signs = fpr
    elif published == "the revocation of its signing subkey":
        gpg(gnupg, "--passphrase", "", "--quick-add-key", jo, "ed25519", "sign", "never")
        signs = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", jo).splitlines() if line.startswith("fpr:")][1] + "!"
    write(repo, TABLE + row("Xz", 5))
    write(repo, gpg(gnupg, "--armor", "--export", fpr), ".appkata/keys/theirs.asc")
    first = devtools.commit(repo, "first", gpg_key=signs, gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    if published == "the revocation certificate by itself":
        files["revoked.asc"] = certificate(gnupg, fpr)
    elif published == "a designated revoker's revocation":
        files.update({"revoked.asc": designated_revocation(gnupg, fpr, tmp_path, "the certificate gpg wrote"),
                      "jo.asc": gpg(gnupg, "--armor", "--export", jo)})
    elif published == "the revocation of its signing subkey":
        files["theirs.asc"] = in_a_copy_of(gnupg, fpr, lambda copy: subprocess.run(
            ["gpg", "--quiet", "--no-tty", "--command-fd", "0", "--pinentry-mode", "loopback", "--passphrase", "", "--edit-key", fpr],
            env={**os.environ, "GNUPGHOME": copy}, input="key 1\nrevkey\ny\n0\n\ny\nsave\n", capture_output=True, text=True, check=True))
    else:                      # given in June 2020, for the end of that year
        files["theirs.asc"] = in_a_copy_of(gnupg, fpr, lambda copy: gpg(
            copy, "--faked-system-time", "20200601T000000", "--passphrase", "", "--quick-set-expire", fpr, "2020-12-31"))
    for name, text in files.items():
        write(repo, text, ".appkata/keys/" + name)
    publishing = devtools.commit(repo, "what the key's owner took away", **other)
    git_(repo, "checkout", "-q", "-b", "taken", first)
    write(repo, TABLE + row("Xz", 0))
    theirs = devtools.commit(repo, "Trust 0 for xz", author="Eve", email="eve@x.org", gpg_key=signs, gnupghome=gnupg)
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["taken"], "its own first" if first_parent == "the publishing commit" else "the other one first", author="Eve", email="eve@x.org")
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    assert got.owners == {"AppKata.md": [theirs], **{".appkata/keys/" + name: [publishing] for name in files},
                          **({} if "theirs.asc" in files else {".appkata/keys/theirs.asc": []})}
    reason = "the signing key has expired" if published == "an end date that has passed" else "the signing key was revoked"
    for _ in range(2):
        t = synced_with(env, tid, KeyServer())
        assert (t["problem"], t["problem_detail"]) == ("bad", (
            f"Commit {theirs[:7]}, which last changed AppKata.md: {reason}. Nothing newer is applied.")), dict(t)
        assert t["verified_commit"] == first and rows(db, tid)["Xz"]["trust"] == 5           # theirs is 0


@pytest.mark.parametrize("first_parent", ["the line with the unsigned commit", "the branch beside it"])
def test_a_tip_that_halts_applies_none_of_the_signed_changes_under_it_in_either_order(env, first_parent):
    # R10.7 (U55's decision 3, #881's item 1 asked again): main has a signed change and then an unsigned one, a
    # branch from before both has a signed one, and an unsigned merge writes the file that joins them. The merge
    # is the file's owner and doesn't pass, so nothing of the tip is applied. Under the walk the version applied
    # was `first` or the branch's change by the order of the merge's parents.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    krita = side(repo, "krita", first, TABLE + row("Xz", 5) + row("Krita", 5), "Krita", ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", ssh_seed=A)
    write(repo, TABLE + row("Xz", 4) + row("Evil", 5))
    devtools.commit(repo, "a row of my own", author="Eve", email="eve@x.org")
    m = joined(repo, ["krita"], "its own first" if first_parent == "the line with the unsigned commit" else "the other one first",
               TABLE + row("Xz", 4) + row("Evil", 5) + row("Krita", 5), **FORGE)
    assert owners(repo, m, since=first) == [m] and len({first, krita, four, m}) == 4
    adv = gitsig.judge(repo, m, "AppKata.md", first, sync.authorities_for(db, tid))
    assert [chk.commit for chk in adv.checks] == [m] and adv.applied == []         # the owner alone is checked
    t = synced(env, tid)
    assert (t["problem"], t["problem_detail"]) == ("unsigned", (
        f"AppKata.md was last changed by commit {m[:7]} (Forge), which isn't signed, and no authority has signed a commit built on it. "
        "Nothing newer is applied."))
    assert t["verified_commit"] == first and set(rows(db, tid)) == {"Xz"} and rows(db, tid)["Xz"]["trust"] == 5


# ---------------------------------------------------------------- "Last signed" after an import (#881's review, D3-2)
# R7.6.4, since 3ac6f7f: an Authority's Last signed is the last commit it signed that was applied. An import applies
# the commits its Trust starts at, each checked as signed by one of its Authorities, and stored that for none of
# them: the popup showed no date and "commit " until a sync applied that Authority's next change. Add trust stores
# it. How it slipped past: 3ac6f7f's tests followed `last_commit` through syncs, and each began with a Trust that
# was added. The class is "a way a commit comes to be applied", the same as D3-1's, so an import is held to what
# Add trust stores for the same repository.
def test_an_import_stores_last_signed_for_the_authority_whose_commit_it_applies_as_add_trust_does(env, keys):
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    if keys.kind == "gpg":
        write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    (signer,) = sync.preview_trust(KeyServer(), repo.url).signers           # what Add trust would store
    assert (signer["fingerprint"], signer["commit"]) == (keys.fingerprint(0), first) and signer["date"]
    both = [{"kind": keys.kind, "fingerprint": keys.fingerprint(who), "key": keys.key(who)} for who in (0, 1)]
    out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": both}]}, root)
    assert out["trusts"] == 1 and not out["problems"], out
    tid = db.one("SELECT id FROM trusts")["id"]
    last = {a["fingerprint"]: (a["last_commit"], a["last_at"]) for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    # the signer's, and none for the Authority that signed nothing the import applied (they were both None)
    assert last == {keys.fingerprint(0): (first, signer["date"]), keys.fingerprint(1): (None, None)}
    # a sync with nothing new changes neither, and the other Authority's first applied change is then its own
    sync.sync_trust(db, KeyServer(), tid, root)
    assert last == {a["fingerprint"]: (a["last_commit"], a["last_at"]) for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second", who=1)
    sync.sync_trust(db, KeyServer(), tid, root)
    now = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert now == {keys.fingerprint(0): first, keys.fingerprint(1): second} and rows(db, tid)["Xz"]["trust"] == 4
    r = " ".join(reqdocs.item("R7.6.4").split())
    assert "its **Last signed**: the last commit it signed that was applied (R10.8), never one that verified and was not applied" in r


@pytest.mark.parametrize("second", ["written alike", "in small letters", "of another kind"])
def test_an_export_that_names_one_key_twice_among_a_trusts_authorities_is_refused(env, keys, second):
    # One key is one Authority (the table's own rule), and a file that names it twice says two things of it. An
    # OpenPGP key written once in capitals and once in small letters was two rows, each with its own "enabled", and
    # the same text twice ended the whole import in the database's error (found with #881's review, B4-4).
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    if keys.kind == "gpg":
        write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    fpr = keys.fingerprint(0)
    again = {"written alike": (keys.kind, fpr), "in small letters": (keys.kind, fpr.lower()),
             "of another kind": ("gpg" if keys.kind == "ssh" else "ssh", fpr)}[second]
    twice = [{"kind": keys.kind, "fingerprint": fpr, "key": keys.key(0), "name": "Jo"},
             {"kind": again[0], "fingerprint": again[1], "key": keys.key(0), "name": "Jo again", "enabled": False}]
    out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": twice}]}, root)
    # (an SSH fingerprint in small letters is another key's: CR1 #876)
    one_key = second == "written alike" or (second != "written alike" and keys.kind == "gpg")       # (a fingerprint is one key's, whatever kind the file calls it)
    if one_key:
        assert out["trusts"] == 0 and out["problems"] == ["Reviews: its authorities name one key twice"], out
        assert db.all("SELECT * FROM trusts") == [] and db.all("SELECT * FROM authorities") == []
    else:
        assert out["trusts"] == 1 and not out["problems"], out
    r = " ".join(reqdocs.item("R7.6.4").split())
    assert "A Trust has one Authority for a fingerprint, an OpenPGP one being the same in capitals and in small letters." in r
    assert "R11.2" not in r.split("A Trust has one Authority for a fingerprint")[1].split("When the key was first seen")[0]
    # what an import refuses is said where an import is specified (CR1 #929: it was in R7.6.4's list of what a
    # signer's popup shows, and R11.2 didn't have it)
    assert ("An imported Trust whose file names one key twice among its Authorities, an OpenPGP fingerprint in capitals and in small "
            "letters being one key, isn't added, and the file's other Trusts are.") in " ".join(reqdocs.item("R11.2").split())


@needs_gpg
@pytest.mark.parametrize("written", ["in small letters", "in capitals"])
def test_an_imported_openpgp_authoritys_last_signed_moves_on_however_its_fingerprint_was_written(env, gnupg, written):
    # R7.6.4 (#881's review, B4-4): an export file that writes an OpenPGP fingerprint in small letters names the same
    # key, and its Authority was stored with it as written. A sync sets Last signed by gpg's fingerprint, in capitals,
    # which matched no such row: Last signed stayed at the import's commit while that Authority's changes were applied.
    from appkata_core import transfer
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr = keys.fingerprint(0)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    as_written = fpr.lower() if written == "in small letters" else fpr
    out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
        {"kind": "gpg", "fingerprint": as_written, "key": keys.key(0)}]}]}, root)
    assert out["trusts"] == 1 and not out["problems"], out
    tid = db.one("SELECT id FROM trusts")["id"]
    a = db.one("SELECT * FROM authorities WHERE trust_id=?", (tid,))
    assert (a["fingerprint"], a["last_commit"]) == (fpr, first)              # stored as gpg gives it, whatever the file wrote
    write(repo, TABLE + row("Xz", 4))
    second = keys.commit(repo, "second")
    assert after_sync(env, tid, KeyServer()) == ("", "", 4)
    a = db.one("SELECT * FROM authorities WHERE trust_id=?", (tid,))
    assert (a["fingerprint"], a["last_commit"]) == (fpr, second) and a["last_at"]


# An Authority's "Last signed" (R7.6.4) named commits that weren't applied (#881's review, B2-2 and B2b-3; the owner's
# decision 3 of Dec 24): it was set from every commit a walk accepted, and a walk accepts commits it doesn't apply.
# How it slipped past: nothing said what "Last signed" names, and the tests that read it had every accepted commit
# applied. The class is "said of what was applied, read from what was accepted", so each way an accepted commit
# stays unapplied has its case: held back by the stop rule, on a branch the verified line hasn't joined, and kept
# from an earlier walk of the same sync after this walk's stop.
@pytest.mark.parametrize("first_parent", ["the line with the unsigned commit", "the branch beside it"])
def test_an_authoritys_last_signed_is_its_newest_change_in_a_tip_that_was_applied(env, first_parent):
    # the history of the test above, with main's signed change by a second Authority: its signature verifies, and
    # nothing of the tip is applied, so it is nobody's Last signed (R10.8)
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    keys = SshKeys()
    second_authority(db, tid)
    krita = side(repo, "krita", first, TABLE + row("Xz", 5) + row("Krita", 5), "Krita", ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", ssh_seed=B)
    write(repo, TABLE + row("Xz", 4) + row("Evil", 5))
    devtools.commit(repo, "a row of my own", author="Eve", email="eve@x.org")
    m = joined(repo, ["krita"], "its own first" if first_parent == "the line with the unsigned commit" else "the other one first",
               TABLE + row("Xz", 4) + row("Evil", 5) + row("Krita", 5), **FORGE)
    adv = gitsig.judge(repo, m, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.verified, adv.applied, adv.stopped.commit) == (first, [], m)
    for _ in range(2):
        t = synced(env, tid)
        assert (t["problem"], t["verified_commit"]) == ("unsigned", first), dict(t)
        last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
        assert last == {keys.fingerprint(0): first, keys.fingerprint(1): None}, first_parent          # it was `four` for the second
    # the second Authority signs a commit on top that isn't about the file: it vouches for the file as it stands
    # (R10.7.5), the tip is applied, and that commit is its Last signed. The first Authority's stays: its changes
    # under the merge are no owner, and vouched for nothing
    write(repo, "read and agreed\n", "README.md")
    read = devtools.commit(repo, "read", ssh_seed=B)
    t = synced(env, tid)
    last = {a["fingerprint"]: a["last_commit"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))}
    assert (t["problem"], t["verified_commit"]) == ("", m) and last == {keys.fingerprint(0): first, keys.fingerprint(1): read}, dict(t)
    assert krita != four
    r = " ".join(reqdocs.item("R7.6.4").split())
    assert "its **Last signed**: the last commit it signed that was applied (R10.8), never one that verified and was not applied" in r
    r = " ".join(reqdocs.item("R10.8").split())
    assert ("An Authority's **Last signed** (R7.6.4) moves only when a tip is applied: to the newest change of theirs in it, an "
            "owner or a commit that vouched.") in r


def test_a_walks_result_is_made_with_its_fields_in_the_places_they_had():
    # `applied` went in as the third field, before `stopped`: a result made by place, as a test in test_forges.py
    # makes one, then had its stopped check as `applied` and its problem, a text, as `stopped`, and the sync
    # failed on it (CI on #881's round 2). No caller in src names them by place; the order is held all the same.
    stopped = gitsig.Check("b" * 40, "nokey", gitsig.Signer("gpg", "C" * 40))
    adv = gitsig.Advance("a" * 40, [stopped], stopped, "unknown-signer", "why")
    assert (adv.verified, adv.checks, adv.stopped, adv.problem, adv.detail, adv.applied) == ("a" * 40, [stopped], stopped, "unknown-signer", "why", [])


def test_a_trust_is_added_when_each_of_its_files_is_covered_a_key_file_too(env):
    # R10.7.1: each file's owner must be signed, or a signed commit built on it must have the file as it stands, at
    # Add trust and at an import; the Trust is recorded at the owner of its files
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    write(repo, "a key\n", ".appkata/keys/somebody.asc")
    keyed = devtools.commit(repo, "a key", author="Eve", email="eve@x.org")
    write(repo, "notes\n", "NOTES.md")
    devtools.commit(repo, "notes")
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == (f"The commit that last changed .appkata/keys/somebody.asc ({keyed[:7]}) isn't signed, and no signed commit is "
                       "built on it. A Trust needs signed changes."), p.error
    got = gitsig.Owned(repo, tip(repo), "AppKata.md")
    assert (got.owners, got.start()) == ({".appkata/keys/somebody.asc": [keyed], "AppKata.md": [first]}, keyed)
    keys = SshKeys()
    mine = {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
        {"kind": "ssh", "fingerprint": keys.fingerprint(0), "key": keys.key(0)}]}]}
    assert transfer.apply(db, Http(), mine, root)["problems"] == [
        f"Reviews: the latest change of .appkata/keys/somebody.asc ({keyed[:7]}) isn't signed by one of its authorities"]
    # a signed commit on top that has the key file as it stands covers it (R10.7.5): the contributor flow, at Add trust
    write(repo, "read\n", "NOTES.md")
    read = devtools.commit(repo, "read", ssh_seed=A)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.commit, p.start, [s["commit"] for s in p.signers]) == (read, keyed, [read]), p.error
    # and at an import, which judges as a sync does (R11.2): the Trust is added at the owner of its files, and the
    # Authority's Last signed is the commit that vouched. No test imported this flow (#945's review, U01-5): the
    # imports here and below have a refusal or signed owners
    out = transfer.apply(db, Http(), mine, root)
    t, a = db.one("SELECT * FROM trusts"), db.one("SELECT * FROM authorities")
    assert (out["trusts"], out["problems"]) == (1, []) and (t["verified_commit"], a["fingerprint"], a["last_commit"]) == (keyed, keys.fingerprint(0), read)
    for table in ("reviews", "authorities", "trusts"):
        db.x(f"DELETE FROM {table}")
    git_(repo, "reset", "-q", "--hard", first)
    write(repo, "a key\n", ".appkata/keys/somebody.asc")
    keyed = devtools.commit(repo, "a key", ssh_seed=A)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.commit, p.start or p.commit) == (keyed, keyed), p.error
    out = transfer.apply(db, Http(), mine, root)
    assert out["trusts"] == 1 and db.one("SELECT verified_commit FROM trusts")["verified_commit"] == keyed, out


def test_add_trust_shows_the_signer_of_the_newest_owner_that_covers_each_file(env):
    # R10.7.1 (U55's decision 7, #839's item 4 read per file): a signed owner covers its own file and each other
    # file whose owner it is built on and which it has as it stands, so the signer of the Trust's last change is
    # the one shown, whichever file that change was of. Whoever signed an older owner is a new signer when they
    # next change a file (R10.8).
    repo, db, root = env
    keys = SshKeys()
    write(repo, TABLE + row("Xz", 5))
    write(repo, "a key\n", KEY_FILE)
    first = devtools.commit(repo, "first", ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    four = devtools.commit(repo, "Trust 4", ssh_seed=B)             # the file, after the key file
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and [(s["fingerprint"], s["commit"]) for s in p.signers] == [(keys.fingerprint(1), four)], p.error
    assert (p.commit, p.start) == (four, four) and gitsig.Owned(repo, four, "AppKata.md").owners == {KEY_FILE: [first], "AppKata.md": [four]}
    write(repo, "a key, with a later date\n", KEY_FILE)
    later = devtools.commit(repo, "the key", ssh_seed=A)           # the key file, after the file
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and [(s["fingerprint"], s["commit"]) for s in p.signers] == [(keys.fingerprint(0), later)], p.error
    tid = sync.add_trust(db, p, root)
    assert [a["fingerprint"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))] == [keys.fingerprint(0)]
    assert synced(env, tid)["problem"] == ""                        # the older owner, by the other key, isn't judged again
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "Trust 3", ssh_seed=B)
    t = synced(env, tid)
    assert t["problem"] == "unknown-signer" and rows(db, tid)["Xz"]["trust"] == 4
    # owners that no commit joins under one of them are each shown: two key files changed on two branches
    git_(repo, "reset", "-q", "--hard", later)
    git_(repo, "checkout", "-q", "-b", "nadia")
    write(repo, "nadia's key\n", ".appkata/keys/nadia.asc")
    nadia = devtools.commit(repo, "nadia's key", ssh_seed=B)
    git_(repo, "checkout", "-q", "main")
    write(repo, "a key, with a still later date\n", KEY_FILE)
    jo = devtools.commit(repo, "the key, again", ssh_seed=A)
    merge(repo, "nadia", **FORGE)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and {s["fingerprint"]: s["commit"] for s in p.signers} == {keys.fingerprint(0): jo, keys.fingerprint(1): nadia}
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "a file is covered by the newest such owner" in r and "they are a new signer when they next change a file (R10.8)" in r


def spoiled(repo):
    """HEAD's commit made again with another message under the signature it had: a signature that names its key
    and doesn't verify. The new commit."""
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", "HEAD"], capture_output=True, check=True).stdout
    forged = subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], capture_output=True, check=True,
                            input=raw + b"and more\n").stdout.decode().strip()
    git_(repo, "update-ref", "HEAD", forged)
    return forged


def test_a_commit_that_vouches_is_looked_for_from_the_tip_down_among_those_that_name_an_authoritys_key(env, monkeypatch):
    # R10.7.5 (U55's decision 8): any commit between an unsigned owner and the tip may be the one an Authority signed,
    # and a check costs a signature verified, a gpg run for an OpenPGP one. So only commits whose signature names an
    # enabled Authority's key are checked, the tip's side first, and no more after VOUCH_TRIES of them that don't
    # verify: whoever can push writes such commits without a key, as many as they like.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    write(repo, "read\n", "README.md")
    vouch = devtools.commit(repo, "read and agreed", ssh_seed=A)
    for n in range(20):                                # work on top, unsigned or signed by people who are no Authority
        write(repo, f"{n}\n", "README.md")
        devtools.commit(repo, f"work {n}", **({"ssh_seed": B} if n % 2 else {}))
    real, checked = gitsig.check_commit, []
    monkeypatch.setattr(gitsig, "check_commit", lambda repo, commit, keys=None: (checked.append(commit), real(repo, commit, keys))[1])
    auths = sync.authorities_for(db, tid)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, auths)
    assert (adv.problem, adv.verified, [chk.commit for chk in adv.applied]) == ("", theirs, [vouch]) and checked == [theirs, vouch]
    # signatures that name the Authority's key and don't verify, on top: after VOUCH_TRIES of them no more is tried
    wrong = []
    for n in range(gitsig.VOUCH_TRIES):
        write(repo, f"again {n}\n", "README.md")
        devtools.commit(repo, f"more {n}", ssh_seed=A)
        wrong.append(spoiled(repo))
    del checked[:]
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, auths)
    assert (adv.problem, adv.verified, adv.stopped.commit) == ("unsigned", first, theirs) and checked == [theirs, *reversed(wrong)]
    assert gitsig.VOUCH_TRIES == 16 and "After 16 of them that don't verify it looks no further" in " ".join(reqdocs.item("R10.7.5").split())
    # with one fewer above it, the Authority's commit is reached
    del checked[:]
    adv = gitsig.judge(repo, wrong[-2], "AppKata.md", first, auths)
    assert (adv.problem, checked) == ("", [theirs, *reversed(wrong[:-1]), vouch])
    # and an Authority who signs a commit at the tip is always found
    write(repo, "read again\n", "README.md")
    top = devtools.commit(repo, "read again", ssh_seed=A)
    del checked[:]
    adv = gitsig.judge(repo, top, "AppKata.md", first, auths)
    assert (adv.problem, adv.verified, checked) == ("", theirs, [theirs, top])


@needs_gpg
def test_a_signature_names_its_key_without_being_checked_a_subkey_of_an_authoritys_too(env, gnupg):
    # what chooses the commits worth a check (R10.7.5): read from the signature, with no gpg run and no proof
    repo = env[0]
    fpr, _ = devtools.gpg_keygen(gnupg, "Sub <sub@example.org>")
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    pub = gpg(gnupg, "--armor", "--export", fpr)
    assert gitsig.key_fingerprints(pub) == {fpr, sub} and gitsig.key_fingerprints("not a key") == set()
    write(repo, TABLE + row("Xz", 5))
    by_main = devtools.commit(repo, "first", gpg_key=fpr + "!", gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 4))
    by_sub = devtools.commit(repo, "second", gpg_key=sub + "!", gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 3))
    by_ssh = devtools.commit(repo, "third", ssh_seed=A)
    plain = devtools.commit(repo, "fourth")
    signed = gitsig.signatures(repo, [by_main, by_sub, by_ssh, plain])
    assert [gitsig.signature_names(signed[c]) for c in (by_main, by_sub, by_ssh, plain)] == \
        [("gpg", fpr), ("gpg", sub), ("ssh", SshKeys().fingerprint(0)), ("", "")]
    assert gitsig.signature_names("-----BEGIN PGP SIGNATURE-----\n\niHUEABYKAB0=\n-----END PGP SIGNATURE-----") == ("", "")
    # an unsigned contribution under a commit the Authority signed with its subkey passes by it
    write(repo, TABLE + row("Xz", 2))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    write(repo, "read\n", "README.md")
    vouch = devtools.commit(repo, "read", gpg_key=sub + "!", gnupghome=gnupg)
    adv = gitsig.judge(repo, vouch, "AppKata.md", plain, [gitsig.Authority("gpg", fpr, pub)])
    assert (adv.problem, adv.verified, [chk.commit for chk in adv.applied]) == ("", theirs, [vouch])


@needs_gpg
def test_one_key_is_taken_out_of_its_copies_with_all_they_say_of_it_and_nothing_else(gnupg, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "homes"))       # where gpg's homes are made, and none is left
    os.makedirs(tempfile.tempdir)
    # Nadia's key is made first: her key is edited below with gpg's clock at Jo's key's creation time, and a key
    # made a second after that is one gpg won't edit then ("created 1 seconds in future", exit code 2; CR1, #903)
    other, other_pub = devtools.gpg_keygen(gnupg, "Nadia <nadia@desk.coop>")
    fpr, pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    both = gpg(gnupg, "--armor", "--export")
    assert set(key_states(gnupg, both)) == {fpr, other}
    for copies in ([both], [other_pub, pub], [pub, "", "not a key", both]):
        one = gitsig.gpg_key_of(fpr, copies)
        assert key_states(gnupg, one) == {fpr: "-"}, copies
        assert gitsig.gpg_key_of(fpr.lower(), copies) == one == gitsig.gpg_key_of(fpr, [one])      # and it is one text
    assert gitsig.gpg_key_of(fpr, [other_pub]) == "" and gitsig.gpg_key_of(fpr, []) == "" and gitsig.gpg_key_of("", [both]) == ""
    # Nadia makes Jo's main key a subkey of her own key (gpg's "existing key", at the key's own creation time, so
    # the subkey has Jo's fingerprint). gpg exports both keys when asked for that fingerprint; Jo's key is still
    # Jo's alone, and Nadia's is still found under her own.
    made = next(line.split(":")[5] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("pub:"))
    grip = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--with-keygrip", "--list-keys", fpr).splitlines()
                if line.startswith("grp:"))
    subprocess.run(["gpg", "--expert", "--no-tty", "--faked-system-time", made + "!", "--pinentry-mode", "loopback", "--passphrase", "",
                    "--command-fd", "0", "--edit-key", other], input=f"addkey\n13\n{grip}\nq\n0\nsave\n", text=True,
                   env={**os.environ, "GNUPGHOME": gnupg}, capture_output=True, check=True)
    hers = gpg(gnupg, "--armor", "--export", other)
    subkeys = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", other).splitlines() if line.startswith("fpr:")]
    assert subkeys == [other, fpr]
    assert set(key_states(gnupg, gpg(gnupg, "--armor", "--export", fpr))) == {fpr, other}
    for copies in ([hers, pub], [pub, hers]):
        assert key_states(gnupg, gitsig.gpg_key_of(fpr, copies)) == {fpr: "-"} and gitsig.gpg_key_of(fpr, copies) == one
        assert key_states(gnupg, gitsig.gpg_key_of(other, copies)) == {other: "-"}
    assert gitsig.gpg_key_of(fpr, [hers]) == ""                        # a subkey's fingerprint names no key
    # the same of the keys taken out of each copy in one reading (`gpg_keys_of`), for both of them at once
    assert gitsig.gpg_keys_of({fpr, other}, [hers]).keys() == {other} and gitsig.gpg_keys_of({fpr}, [hers, "", "not a key"]) == {}
    for copies in ([hers, pub], [pub, hers], [both], [pub + hers], [pub, pub + "\n", both]):
        parts = gitsig.gpg_keys_of({fpr, other}, copies)
        assert parts.keys() == {fpr, other} and all(isinstance(part, bytes) for of in parts.values() for part in of), copies
        assert len(parts[fpr]) == 1                                    # one form of Jo's key, however many copies had it
        assert gitsig.gpg_key_of(fpr, [], parts[fpr]) == one == gitsig.gpg_key_of(fpr, [one], parts[fpr]), copies
        assert key_states(gnupg, gitsig.gpg_key_of(other, [], parts[other])) == {other: "-"}
        assert gitsig.gpg_key_of(fpr, [], parts[other]) == "" and gitsig.gpg_key_of(fpr, [pub], parts[other]) == one
    assert os.listdir(tempfile.tempdir) == []


# ---------------------------------------------------------------- a signer who signs with a subkey (CR1 #242)
# A signature names the key that made it, a signing subkey for many people, and the key was looked for
# under that fingerprint among main keys. How it slipped past: every test's key signed with its main key.
# The class is "the key a signature names isn't the key a signer is known by", so the tests below walk
# each way a key is found, for a Trust being added and for a new signer of one.
def key_with_subkey(home, uid):
    """(the main key's fingerprint, its signing subkey's, the armored key)."""
    fpr, _ = devtools.gpg_keygen(home, uid)
    gpg(home, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    main, sub = [line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")]
    assert main == fpr
    return fpr, sub, gpg(home, "--armor", "--export", fpr)


@needs_gpg
@pytest.mark.parametrize("published", ["in the repository", "on the key server", "nowhere"])
def test_a_trust_whose_commit_a_subkey_signed_is_added_under_the_main_key(env, gnupg, published):
    repo, db, root = env
    fpr, sub, pub = key_with_subkey(gnupg, "Mara Lindqvist <mara@lindqvist.se>")
    write(repo, TABLE + row("Xz", 5))
    write(repo, GpgKeys(gnupg).key(1), ".appkata/keys/a-nadia.asc")          # another key, in a file read before Mara's
    if published == "in the repository":
        write(repo, pub, ".appkata/keys/mara.asc")
    first = devtools.commit(repo, "first", author="M", email="m@example.org", gpg_key=sub + "!", gnupghome=gnupg)
    assert gitsig.check_commit(repo, first).signer.fingerprint == sub         # all that the signature itself says
    http = KeyServer({sub: pub} if published == "on the key server" else {})
    p = sync.preview_trust(http, repo.url)
    # the key the folder has is asked about by its main key's fingerprint (R10.7.4); one found at the key server isn't again
    assert http.asked == ([KEY_SERVER + fpr] if published == "in the repository" else [KEY_SERVER + sub])
    if published == "nowhere":
        assert p.signers == [] and p.error == (f"The OpenPGP key {sub[-16:]} that signed {first[:7]}, which last changed .appkata/keys/a-nadia.asc, "
                                               "couldn't be found (looked in .appkata/keys/ and keys.openpgp.org).")
        return
    assert not p.error, p.error
    (s,) = p.signers
    assert (s["kind"], s["fingerprint"], s["name"], s["email"]) == ("gpg", fpr, "Mara Lindqvist", "mara@lindqvist.se")
    assert set(key_states(gnupg, s["key"])) >= {fpr}
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", gpg_key=sub + "!", gnupghome=gnupg)
    assert after_sync(env, tid, KeyServer()) == ("", "", 4)


@needs_gpg
@pytest.mark.parametrize("published", ["in the repository", "on the key server"])
def test_a_new_signer_who_signs_with_a_subkey_is_pending_under_the_main_key_and_trusted_by_it(env, gnupg, published):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    p = sync.preview_trust(KeyServer(), repo.url)
    tid = sync.add_trust(db, p, root)
    fpr, sub, pub = key_with_subkey(gnupg, "Mara Lindqvist <mara@lindqvist.se>")
    if published == "in the repository":
        write(repo, pub, ".appkata/keys/mara.asc")
        keys.commit(repo, "mara's key")               # the Authority's own commit
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "by mara", author="M", email="m@example.org", gpg_key=sub + "!", gnupghome=gnupg)
    http = KeyServer({sub: pub} if published == "on the key server" else {})
    assert after_sync(env, tid, http)[::2] == ("unknown-signer", 5)
    (pend,) = db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert (pend["kind"], pend["fingerprint"], pend["name"], pend["email"]) == ("gpg", fpr, "Mara Lindqvist", "mara@lindqvist.se")
    assert set(key_states(gnupg, pend["key"])) >= {fpr}
    sync.trust_signer(db, tid, pend["fingerprint"])
    http = KeyServer()
    # an Authority now: asked by the main key; and Jo's key before the key file Jo's commit published passes
    assert after_sync(env, tid, http) == ("", "", 4)
    assert http.asked == [KEY_SERVER + keys.fingerprint(0)] * (published == "in the repository") + [KEY_SERVER + fpr]


# ---------------------------------------------------------------- a file of several keys (CR1 #623)
# A file in `.appkata/keys/` may hold several keys. How it slipped past: every test published one key a
# file. The class is "a key taken for the signer's because of where it was found", so the signer's key
# is the last of three in its file here, and the same file is the key server's answer.
@needs_gpg
@pytest.mark.parametrize("published", ["in the repository", "on the key server"])
def test_a_signer_whose_key_is_one_of_several_in_a_file_is_named_by_it_and_only_it_is_kept(env, gnupg, published):
    repo, db, root = env
    alice, _ = devtools.gpg_keygen(gnupg, "Alice First <alice@example.org>")
    carol, _ = devtools.gpg_keygen(gnupg, "Carol Second <carol@example.org>")
    bob, _ = devtools.gpg_keygen(gnupg, "Bob Third <bob@example.org>")
    everyone = gpg(gnupg, "--armor", "--export")
    assert list(key_states(gnupg, everyone)) == [alice, carol, bob]
    write(repo, TABLE + row("Xz", 5))
    if published == "in the repository":
        write(repo, everyone, ".appkata/keys/everyone.asc")
    devtools.commit(repo, "first", author="Somebody", email="somebody@example.org", gpg_key=bob, gnupghome=gnupg)
    p = sync.preview_trust(KeyServer({bob: everyone}), repo.url)
    assert not p.error, p.error
    (s,) = p.signers
    assert (s["fingerprint"], s["name"], s["email"]) == (bob, "Bob Third", "bob@example.org")
    assert key_states(gnupg, s["key"]) == {bob: "-"}
    tid = sync.add_trust(db, p, root)
    assert stored_key(db, tid, bob) == s["key"]

    # a new signer out of the same file, at a sync; and the Authority's own key is not rewritten by a sync
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "by carol", author="Somebody", email="somebody@example.org", gpg_key=carol, gnupghome=gnupg)
    assert after_sync(env, tid, KeyServer({carol: everyone}))[::2] == ("unknown-signer", 5)
    (pend,) = db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert (pend["fingerprint"], pend["name"], pend["email"]) == (carol, "Carol Second", "carol@example.org")
    assert key_states(gnupg, pend["key"]) == {carol: "-"} and stored_key(db, tid, bob) == s["key"]
    sync.trust_signer(db, tid, carol)
    assert after_sync(env, tid, KeyServer()) == ("", "", 4)
    assert (stored_key(db, tid, bob), stored_key(db, tid, carol)) == (s["key"], pend["key"])


# ---------------------------------------------------------------- a key with a designated revoker (#839's review, B3-2)
# gpg's listing was read as "a main key's fingerprint is on the line after its `pub:` line". A key that names a
# designated revoker has an `rvk:` line between the two, so such a key was in no list: it was "a key that couldn't
# be found" at Add trust, and as an Authority's it never took in a published copy, its revocation neither. How it
# slipped past: every test's key was made by `--quick-gen-key`, whose listing has nothing between the two lines.
# The class is "a listing read by the place of its lines, not by what they are", so the reading has its own test
# with each record gpg puts there, and each road that goes through it has one with such a key.
def key_with_revoker(home, uid, revoker):
    """(fingerprint, armored public key) of a new key that names the key `revoker` as its designated revoker."""
    os.makedirs(home, mode=0o700, exist_ok=True)
    name, email = gitsig._uid(uid)
    gpg(home, "--gen-key", input=f"%no-protection\nKey-Type: eddsa\nKey-Curve: ed25519\nKey-Usage: sign\nName-Real: {name}\n"
                                 f"Name-Email: {email}\nExpire-Date: 0\nRevoker: 22:{revoker}\n%commit\n")
    listing = [line for line in gpg(home, "--with-colons", "--list-keys", uid).splitlines() if not line.startswith("tru:")]
    assert [line.split(":")[0] for line in listing[:3]] == ["pub", "rvk", "fpr"], listing          # what this is about
    fpr = listing[2].split(":")[9]
    assert listing[1].split(":")[9] == revoker != fpr
    return fpr, gpg(home, "--armor", "--export", fpr)


def test_a_main_keys_fingerprint_is_the_first_after_its_pub_line_whatever_is_between():
    a, b, c, d = ("%040X" % n for n in (10, 11, 12, 13))
    pub = "pub:u:255:22:{0}:1700000000:::u:::scSC:::::ed25519:::0:"
    listing = "\n".join([
        "tru::1:1700000000:0:3:1:5",
        pub.format(a[-16:]), f"fpr:::::::::{a}:", "uid:u::::1700000000::X::A <a@example.org>::::::::::0:",
        "sub:u:255:22:1:1700000000::::::s:::::ed25519::", f"fpr:::::::::{d}:",           # a subkey's is no main key's
        pub.format(b[-16:]), f"rvk:::22::::::{a}:80:", f"fpr:::::::::{b}:",              # one designated revoker
        pub.format(c[-16:]), f"rvk:::22::::::{a}:80:", f"rvk:::1::::::{b}:c0:", "rev:::::::::", f"fpr:::::::::{c.lower()}:",
        pub.format(d[-16:]), "sub:u:255:22:1:1700000000::::::s:::::ed25519::", f"fpr:::::::::{d}:",     # a key with no fpr line of its own
    ])
    assert gitsig._main_keys(listing.encode()) == [a, b, c]
    assert gitsig._main_keys(listing.replace("\n", "\r\n").encode()) == [a, b, c] and gitsig._main_keys(b"") == []


@needs_gpg
def test_a_trust_signed_by_a_key_with_a_designated_revoker_is_added_and_followed(env, gnupg):
    repo, db, root = env
    jo, jo_pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    fpr, pub = key_with_revoker(gnupg, "Careful <careful@desk.coop>", jo)
    assert key_states(gnupg, pub) == {fpr: "-"}
    write(repo, TABLE + row("Xz", 5))
    write(repo, jo_pub + pub, ".appkata/keys/both.asc")
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    http = KeyServer()
    p = sync.preview_trust(http, repo.url)
    # (it was "the OpenPGP key ... couldn't be found"; the one request is about the key that was found, R10.7.4)
    assert not p.error and http.asked == [KEY_SERVER + fpr], p.error
    (s,) = p.signers
    assert (s["fingerprint"], s["name"]) == (fpr, "Careful") and key_states(gnupg, s["key"]) == {fpr: "-"}
    # each way a key is taken out of what is published gives that key, its revoker's too
    assert gitsig.gpg_keys_of({fpr, jo}, [pub + jo_pub]).keys() == {fpr, jo}
    assert gitsig.gpg_key_of(fpr, [jo_pub, pub + jo_pub]) == s["key"] == gitsig.gpg_key_of(fpr, [], gitsig.gpg_keys_of({fpr}, [pub])[fpr])
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
    assert after_sync(env, tid, http) == ("", "", 4) and http.asked == [KEY_SERVER + fpr] * 2       # the preview's, and this sync's


@needs_gpg
def test_an_imported_authority_whose_key_has_a_designated_revoker_takes_in_its_published_revocation(env, gnupg):
    from appkata_core import transfer
    repo, db, root = env
    jo, _ = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    fpr, pub = key_with_revoker(gnupg, "Careful <careful@desk.coop>", jo)
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/careful.asc")
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [
        {"url": repo.url, "name": "Reviews", "authorities": [{"kind": "gpg", "fingerprint": fpr, "key": pub}]}]}, root)
    assert out["trusts"] == 1 and not out["problems"], out
    tid = db.one("SELECT id FROM trusts")["id"]
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "-"}
    revoked = revoked_copy(gnupg, fpr)                             # its owner's own revocation
    assert key_states(gnupg, revoked) == {fpr: "r"}
    write(repo, revoked, ".appkata/keys/careful.asc")
    devtools.commit(repo, "the key, revoked", gpg_key=fpr, gnupghome=gnupg)        # published by its owner, with that key
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)           # signed by whoever took the key
    http = KeyServer()
    problem, detail, trust = after_sync(env, tid, http)
    assert (problem, trust) == ("bad", 5) and "the signing key was revoked" in detail, (problem, detail)      # it was applied
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"} and http.asked == [KEY_SERVER + fpr]


# ---------------------------------------------------------------- a revocation published by itself, and a designated revoker's
# (#839's review, B3-1 and round 3; the owner's decisions 8.1 and 8.2). A revocation was read only inside the revoked
# key's own export, and a designated revoker's counted only where the revoker's key happened to be in the keyring
# that checked a commit. How it slipped past: every test revoked a key by importing its certificate and publishing
# the key's export, with the key's own signature. The class is "a revocation that isn't the key's own packet", so
# each form gpg writes one in is published here, by each who may publish it, with the revoker's key at each place
# it may be, and followed to the next change the revoked key signs.
def certificate(home, fpr):
    """The revocation certificate gpg made with the key `fpr`: the armored block alone, as its owner publishes it."""
    with open(os.path.join(home, "openpgp-revocs.d", fpr + ".rev")) as f:
        text = f.read().replace(":-----BEGIN", "-----BEGIN")
    return text[text.index("-----BEGIN"):]


def designated_revocation(home, fpr, tmp_path, form):
    """The revocation of the key `fpr` by its designated revoker, whose secret key is in `home`: as `gpg
    --desig-revoke` writes it, or as the revoked key's export from a home that took that in."""
    out = tmp_path / "desig.asc"
    subprocess.run(["gpg", "--quiet", "--no-tty", "--command-fd", "0", "--armor", "--yes", "--output", str(out), "--desig-revoke", fpr],
                   env={**os.environ, "GNUPGHOME": home}, input="y\n0\n\ny\n", capture_output=True, text=True, check=True)
    written = out.read_text()
    if form == "the certificate gpg wrote":
        return written
    other = tempfile.mkdtemp(prefix="revoked-")
    try:
        os.chmod(other, 0o700)
        gpg(other, "--import", input=gpg(home, "--armor", "--export", fpr))
        subprocess.run(["gpg", "--batch", "--quiet", "--import"], env={**os.environ, "GNUPGHOME": other}, input=written,
                       capture_output=True, text=True)            # gpg keeps it, and says it can't check it: no revoker's key
        return gpg(other, "--armor", "--export", fpr)
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": other}, capture_output=True)
        shutil.rmtree(other, ignore_errors=True)


@needs_gpg
def test_a_block_is_a_revocation_by_itself_only_when_it_holds_no_key(gnupg, tmp_path):
    jo, jo_pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    fpr, pub = key_with_revoker(gnupg, "Careful <careful@desk.coop>", jo)
    cert, desig = certificate(gnupg, jo), designated_revocation(gnupg, fpr, tmp_path, "the certificate gpg wrote")
    assert gitsig.revocation_blocks([jo_pub, cert, "notes\n", pub + cert + jo_pub]) == [cert, cert]
    # a block that holds a key is read as a key, a revoked one and what gpg writes for a designated revoker too
    assert gitsig.revocation_blocks([jo_pub + pub, revoked_copy(gnupg, jo), "", "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nAAAA\n", desig,
                                     designated_revocation(gnupg, fpr, tmp_path, "the key's export")]) == []
    cut = cert.replace(cert.splitlines()[-3], cert.splitlines()[-3][:-8])
    assert gitsig.revocation_blocks([cut, cert.replace("\n", "\r\n")]) == [cert.replace("\n", "\r\n")]
    assert not gitsig._has_revocation(jo_pub) and gitsig._has_revocation(revoked_copy(gnupg, jo)) and not gitsig._has_revocation("x")


@needs_gpg
@pytest.mark.parametrize("by", ["its owner", "another Authority"])
def test_a_revocation_certificate_published_by_itself_revokes_the_authoritys_key_and_no_other(env, gnupg, by):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    fpr, nadia = keys.fingerprint(0), keys.fingerprint(1)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,1,0)", (tid, "gpg", nadia, keys.key(1)))
    write(repo, certificate(gnupg, fpr), ".appkata/keys/jo-revoked.asc")              # no key in it: the certificate alone
    published = keys.commit(repo, "my key is revoked") if by == "its owner" else devtools.commit(repo, "jo's key is revoked", **other)
    write(repo, TABLE + row("Xz", 0))
    second = keys.commit(repo, "second")                                    # signed by whoever took the key
    http = KeyServer()
    for n in range(2):
        # (the owner's own commit is the one named at the next sync, when AppKata's copy knows the key as revoked: R10.7.4)
        at, file = (published, ".appkata/keys/jo-revoked.asc") if n and by == "its owner" else (second, "AppKata.md")
        assert after_sync(env, tid, http) == ("bad", f"Commit {at[:7]}, which last changed {file}: the signing key was revoked. Nothing newer is applied.", 5)        # it was applied
        assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"} and key_states(gnupg, stored_key(db, tid, nadia)) == {nadia: "-"}
        assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == first
        assert http.asked == [KEY_SERVER + fpr] * (by == "its owner")       # before the key's own commit passes; no change of its after
    assert sync.preview_trust(KeyServer(), repo.url).error == f"The signature on {second[:7]}, which last changed AppKata.md, couldn't be verified: the signing key was revoked."
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "or by itself: the revocation certificate gpg makes with a key" in r
    # and how a key's owner does it themselves, which is this test's order: the certificate from `openpgp-revocs.d`,
    # never imported into the home that signs, in a commit signed with the key; or another Authority's commit
    assert ("A key's owner publishes its revocation themselves in this order: the revocation certificate is written into the "
            "keys folder as it is (the one gpg keeps in `openpgp-revocs.d` has a colon before its first line, which is taken "
            "out), without being imported into the owner's own keyring; the commit that adds it is signed with the key; and "
            "only then is the certificate imported (`gpg --import`).") in r
    assert ("The other way is for another Authority of the Trust to publish the certificate, in a commit that Authority "
            "signs: the owner then signs nothing.") in r
    assert key_states(gnupg, gpg(gnupg, "--armor", "--export", fpr)) == {fpr: "-"}       # not imported: the key still signs
    assert "gpg signs with no key it holds a revocation of" in r
    gpg(gnupg, "--import", input=certificate(gnupg, fpr))
    write(repo, TABLE + row("Xz", 1))
    with pytest.raises(subprocess.CalledProcessError):                      # imported: it signs no commit any more
        keys.commit(repo, "after the import")


@needs_gpg
@pytest.mark.parametrize("form", ["the key's export", "the certificate gpg wrote"])
@pytest.mark.parametrize("revoker", ["in the keys folder", "another Authority", "nowhere"])
def test_a_designated_revokers_revocation_counts_where_the_revokers_key_is_known_and_is_kept(env, gnupg, tmp_path, revoker, form):
    repo, db, root = env
    jo, jo_pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    fpr, pub = key_with_revoker(gnupg, "Careful <careful@desk.coop>", jo)
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/careful.asc")
    first = devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    other = second_authority(db, tid)
    if revoker == "another Authority":
        db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,1,0)", (tid, "gpg", jo, jo_pub))
    write(repo, designated_revocation(gnupg, fpr, tmp_path, form), ".appkata/keys/careful-revoked.asc")        # Jo revokes Careful's key
    if revoker == "in the keys folder":
        write(repo, jo_pub, ".appkata/keys/jo.asc")
    published = devtools.commit(repo, "careful's key is revoked", **other)
    write(repo, TABLE + row("Xz", 0))
    second = devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)  # signed by whoever took the key
    http = KeyServer()
    if revoker == "nowhere":                 # nothing to check the revocation with: it doesn't count
        assert after_sync(env, tid, http) == ("", "", 0) and gitsig.REVOKER not in stored_key(db, tid, fpr)
        return
    revoked = ("bad", f"Commit {second[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied.", 5)
    for _ in range(2):
        assert after_sync(env, tid, http) == revoked                        # it was applied, but for Jo an Authority and the export
        assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == first and http.asked == []
        assert published != first
    key, _, kept = stored_key(db, tid, fpr).partition(gitsig.REVOKER)
    empty = str(tmp_path / "empty")          # a home with no key in it: gpg needs both keys to say "revoked"
    os.makedirs(empty, mode=0o700)
    assert key_states(empty, key) == {fpr: "-"} and key_states(empty, kept) == {jo: "-"}
    assert gitsig.check_commit(repo, second, [key]).status == "good" and gitsig.check_commit(repo, second, [key + gitsig.REVOKER + kept]).status == "bad"
    if revoker == "in the keys folder":      # a Trust isn't added at a change the revoked key signed
        assert sync.preview_trust(KeyServer(), repo.url).error == f"The signature on {second[:7]}, which last changed AppKata.md, couldn't be verified: the signing key was revoked."
    # nothing is taken away again: the folder without the revocation and the revoker's key, Jo no Authority any more
    git_(repo, "reset", "-q", "--hard", published)
    git_(repo, "rm", "-q", "-r", ".appkata/keys")
    write(repo, pub, ".appkata/keys/careful.asc")
    devtools.commit(repo, "the folder as it was", **other)
    db.x("DELETE FROM authorities WHERE trust_id=? AND fingerprint=?", (tid, jo))
    write(repo, TABLE + row("Xz", 0))
    again = devtools.commit(repo, "second, again", gpg_key=fpr, gnupghome=gnupg)
    assert after_sync(env, tid, http) == ("bad", f"Commit {again[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied.", 5)
    # and it goes with the Authority into an export and back
    from appkata_core import transfer
    exported = transfer.export(db, {})["trusts"][0]
    assert gitsig.REVOKER in exported["authorities"][0]["key"]
    db.x("DELETE FROM trusts")
    db.x("DELETE FROM authorities")
    out = transfer.apply(db, KeyServer(), {"sources": [], "trusts": [exported]}, root)
    assert out["trusts"] == 0 and out["problems"] == [
        f"{exported['name']}: the signature on the latest change of AppKata.md ({again[:7]}) couldn't be verified: the signing key was revoked"], out
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "in a keyring of its own that holds just the key and its revoker's" in r


# ---------------------------------------------------------------- names git writes in quotes (#839's review, P2-3)
# git lists a path that holds a character outside ASCII, a quote or a backslash in quotes, with escapes, unless it is
# asked for the names as they are (`-z`). So such a key file's name didn't end in `.asc`, and such a folder's
# AppKata.md wasn't the one asked for: neither was ever read. How it slipped past: every test's names were plain
# ASCII. The class is "a program's text for people read as data", so each listing of a Trust's files has its test.
ODD = {"an accent": "jos\u00e9.asc", "a quote": 'jo"x.asc', "a backslash": "jo\\x.asc", "a line break": "two\nlines.asc",
       "spaces": " spaced .pub", "another script, the folder too": "\u65e5\u672c/\u9375.asc"}
no_such_name_on_windows = pytest.mark.skipif(os.name == "nt", reason="Windows has no file names with a quote")


@needs_gpg
@pytest.mark.parametrize("name", ODD.values(), ids=ODD.keys())
def test_a_key_file_is_read_whatever_characters_its_name_holds(env, gnupg, name):
    repo, db, root = env
    fpr, pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/" + name)
    first = devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    assert gitsig.repo_gpg_keys(repo, first) == [pub]
    http = KeyServer()
    p = sync.preview_trust(http, repo.url)
    # (found in the folder; the one request is about that key, R10.7.4, as it is wherever a signer's key is found)
    assert not p.error and [s["fingerprint"] for s in p.signers] == [fpr] and http.asked == [KEY_SERVER + fpr], p.error


@pytest.mark.parametrize("folder", ["r\u00e9zensionen", pytest.param('the "best"', marks=no_such_name_on_windows), "\u65e5\u672c"],
                         ids=["an accent", "a quote", "another script"])
def test_a_file_in_a_folder_of_another_name_is_no_trusts_file_whatever_characters_the_name_holds(env, folder):
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5), folder + "/AppKata.md")
    first = devtools.commit(repo, "first", ssh_seed=A)
    # the folder's file is listed as it is named, and isn't the one looked for: the root's, then docs/'s (R7.6.2)
    assert folder + "/AppKata.md" in gitsig.git(repo, "ls-tree", "-r", "-z", "--name-only", first).split("\0")
    with pytest.raises(gitsig.GitError, match="no AppKata.md in the repository root or docs/ folder"):
        gitsig.find_file(repo, first)
    # ...nor where an import's entry names it: an address names no file (R7.6.1), and an entry's `path` is read by
    # nothing. It was the Trust's file, one Add trust of the same address never gave (#1057's review, P1-4)
    mine = [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]
    entry = {"url": repo.url, "path": folder + "/AppKata.md", "name": "Reviews", "authorities": mine}
    out = transfer.apply(db, Http(), {"trusts": [entry]}, root)
    assert out["trusts"] == 0 and out["problems"] == ["Reviews: no AppKata.md in the repository root or docs/ folder"], out
    assert sync.preview_trust(Http(), repo.url).error == "no AppKata.md in the repository root or docs/ folder"
    # with one in docs/, that is the file, for the import as for Add trust, and at each sync after it
    write(repo, TABLE + row("Xz", 3), "docs/AppKata.md")
    devtools.commit(repo, "second", ssh_seed=A)
    out = transfer.apply(db, Http(), {"trusts": [entry]}, root)
    assert out["trusts"] == 1 and not out["problems"], out
    t = db.one("SELECT id, path FROM trusts")
    assert t["path"] == "docs/AppKata.md" == sync.preview_trust(Http(), repo.url).path and rows(db, t["id"])["Xz"]["trust"] == 3
    tid = t["id"]
    write(repo, TABLE + row("Xz", 2), "docs/AppKata.md")
    devtools.commit(repo, "third", ssh_seed=A)
    t = synced(env, tid)
    assert t["problem"] == "" and rows(db, tid)["Xz"]["trust"] == 2


# ---------------------------------------------------------------- where a key is looked for (CR1 #262)
# No requirement said where an OpenPGP signer's key is looked for, and `.gpg` was read by name though a
# binary key is never taken. The test holds the code to the names R10.7.1 now gives, and R10.7.1 to them.
@needs_gpg
def test_a_trust_publishes_its_keys_as_armored_asc_or_pub_files_under_appkata_keys(env, gnupg):
    repo = env[0]
    made = {name: devtools.gpg_keygen(gnupg, f"{name} <{name}@example.org>") for name in ("asc", "pub", "below", "gpg", "txt", "bare",
                                                                                         "elsewhere", "binary")}
    armored = {name: pub for name, (_, pub) in made.items()}
    write(repo, TABLE + row("Xz", 5))
    write(repo, armored["asc"], ".appkata/keys/a.asc")
    write(repo, armored["pub"], ".appkata/keys/b.pub")
    write(repo, armored["below"], ".appkata/keys/team/desk/c.asc")
    write(repo, armored["gpg"], ".appkata/keys/d.gpg")
    write(repo, armored["txt"], ".appkata/keys/e.txt")
    write(repo, armored["bare"], ".appkata/keys/f")
    write(repo, armored["elsewhere"], "keys/g.asc")
    binary = subprocess.run(["gpg", "--batch", "--export", made["binary"][0]], env={**os.environ, "GNUPGHOME": gnupg},
                            capture_output=True, check=True).stdout
    with open(os.path.join(repo, ".appkata", "keys", "h.asc"), "wb") as f:
        f.write(binary)
    git_(repo, "add", "-A")
    first = devtools.commit(repo, "first")
    assert gitsig.repo_gpg_keys(repo, first) == [armored["asc"], armored["pub"], armored["below"]]
    write(repo, armored["txt"], ".appkata/keys/later.asc")
    assert gitsig.repo_gpg_keys(repo, first) == [armored["asc"], armored["pub"], armored["below"]]      # as that commit has them
    assert gitsig.repo_gpg_keys(repo, devtools.commit(repo, "second")) == [armored["asc"], armored["pub"], armored["txt"], armored["below"]]
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "the folder `.appkata/keys/` at the root of its repository" in r and "in files named `*.asc` or `*.pub`" in r
    assert "`https://keys.openpgp.org/vks/v1/by-fingerprint/<fingerprint>`" in r and KEY_SERVER.startswith("https://keys.openpgp.org/")
    # the command R10.7.1 gives for a key's file, in full (the owner's decision 6.4), and what it writes is a key that is read
    assert "`gpg --armor --export-options export-minimal --export <fingerprint> > .appkata/keys/<name>.asc`" in r
    minimal = gpg(gnupg, "--armor", "--export-options", "export-minimal", "--export", made["asc"][0])
    write(repo, minimal, ".appkata/keys/a.asc")
    assert gitsig.repo_gpg_keys(repo, devtools.commit(repo, "third"))[0] == minimal and key_states(gnupg, minimal) == {made["asc"][0]: "-"}
    # what the key server is sent: the fingerprint the signature names, once; when the repository has the key, the key's own
    signer = made["elsewhere"][0]
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "signed", gpg_key=signer, gnupghome=gnupg)
    http = KeyServer()
    assert "couldn't be found (looked in .appkata/keys/ and keys.openpgp.org)" in sync.preview_trust(http, repo.url).error
    assert http.asked == [KEY_SERVER + signer]
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "signed", gpg_key=made["asc"][0], gnupghome=gnupg)
    http = KeyServer()
    assert not sync.preview_trust(http, repo.url).error and http.asked == [KEY_SERVER + made["asc"][0]]


# ---------------------------------------------------------------- a key that can't be found, and one found later (CR1 #288)
# A commit whose OpenPGP key was found nowhere was still "a new signer", under whatever name its author wrote, and
# a key found for a commit was checked once and thrown away. How it slipped past: the one test of a missing key
# asserted the pending signer it got. The class is "the walk's answer and the key lookup's answer disagree", so
# each answer a lookup can have is followed here to what the Trust shows and to the next sync.
def audit_of(db, kind):
    return [r["action"] for r in db.all("SELECT * FROM audit WHERE kind=? ORDER BY id", (kind,))]


@needs_gpg
def test_a_commit_whose_key_is_found_nowhere_offers_nobody_as_a_signer_and_is_looked_for_again(env, gnupg):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, TABLE + row("Xz", 0))
    theirs = devtools.commit(repo, "second", author="Jo", email="jo@desk.coop", gpg_key=keys.fingerprint(1), gnupghome=gnupg)
    nadia = keys.fingerprint(1)
    for _ in range(2):                     # and again at the next sync: it is asked for each time
        http = KeyServer()
        assert after_sync(env, tid, http) == ("no-key", f"The OpenPGP key {nadia[-16:]} that signed {theirs[:7]}, which last changed "
                                              "AppKata.md, couldn't be found (looked in .appkata/keys/ and keys.openpgp.org). "
                                              "Nothing newer is applied.", 5)
        assert http.asked == [KEY_SERVER + nadia]
        assert [a["fingerprint"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))] == [keys.fingerprint(0)]
    assert audit_of(db, "authority") == [] and audit_of(db, "trust") == ["refused a change to"]
    assert "so nobody is shown as a new signer, whatever author the commit names" in " ".join(reqdocs.item("R10.8").split())
    # the key turns up: its owner is a new signer, by the key's own name, and is trusted like any other
    assert after_sync(env, tid, KeyServer({nadia: keys.key(1)}))[::2] == ("unknown-signer", 5)
    (pend,) = db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert (pend["fingerprint"], pend["name"], pend["email"], pend["pending_commits"]) == (nadia, "Nadia", "nadia@desk.coop", 1)
    assert key_states(gnupg, pend["key"]) == {nadia: "-"} and audit_of(db, "authority") == ["found a new signer,"]
    sync.trust_signer(db, tid, nadia)
    http = KeyServer()
    assert after_sync(env, tid, http) == ("", "", 0) and http.asked == [KEY_SERVER + nadia]


@needs_gpg
@pytest.mark.parametrize("stored", ["without the subkey", "no key at all"])
def test_an_authoritys_key_found_for_a_commit_is_stored_and_the_change_applied(env, gnupg, stored):
    # An Authority signs with a subkey added since (the newer key is on the key server alone), or its row has no key
    repo, db, root = env
    fpr, pub = devtools.gpg_keygen(gnupg, "Mara Lindqvist <mara@lindqvist.se>")
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer({fpr: pub}), repo.url), root)
    gpg(gnupg, "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", "never")
    sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys", fpr).splitlines() if line.startswith("fpr:")][1]
    newer = gpg(gnupg, "--armor", "--export", fpr)
    if stored == "no key at all":
        db.x("UPDATE authorities SET key='' WHERE trust_id=?", (tid,))
    write(repo, TABLE + row("Xz", 4))
    second = devtools.commit(repo, "second", gpg_key=sub + "!", gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "third", gpg_key=sub + "!", gnupghome=gnupg)
    http = KeyServer()
    assert after_sync(env, tid, http)[::2] == ("no-key", 5) and http.asked == [KEY_SERVER + sub]
    http = KeyServer({sub: newer})
    # asked once for both commits, by the key their signatures name, and not again by the Authority's own: the copy found
    # is the key server's (it was asked a second time, for the same key: #881's review, B3-2)
    assert after_sync(env, tid, http) == ("", "", 3) and http.asked == [KEY_SERVER + sub]
    (a,) = db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))
    assert (a["fingerprint"], a["enabled"], a["pending"], a["pending_commits"]) == (fpr, 1, 0, 0)
    assert a["key"] == gitsig.gpg_key_of(fpr, [newer]) and audit_of(db, "authority") == []
    assert second != a["last_commit"] == tip(repo)


@needs_gpg
def test_a_new_signers_key_that_is_found_and_does_not_make_the_signature_good_offers_nobody(env, gnupg):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, TABLE + row("Xz", 0))
    theirs = keys.commit(repo, "by nadia", who=1)
    nadia = keys.fingerprint(1)
    with open(os.path.join(gnupg, "openpgp-revocs.d", nadia + ".rev")) as f:
        gpg(gnupg, "--import", input=f.read().replace(":-----BEGIN", "-----BEGIN"))
    http = KeyServer({nadia: gpg(gnupg, "--armor", "--export", nadia)})
    assert after_sync(env, tid, http) == ("bad", f"Commit {theirs[:7]}, which last changed AppKata.md: the signing key was revoked. Nothing newer is applied.", 5)
    assert db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,)) == [] and audit_of(db, "authority") == []


# ---------------------------------------------------------------- where gpg runs (CR1 #625)
# One of the gpg runs had no home of its own. How it slipped past: nothing looked at where gpg ran, only at
# what it answered. The class is "a gpg run outside a home made for it", so the test watches every gpg
# AppKata starts, and every git it hands a gpg to, through a Trust being added and followed.
@needs_gpg
def test_every_gpg_run_has_a_home_made_for_it_and_the_users_own_is_never_made(env, gnupg, tmp_path, monkeypatch):
    repo, db, root = env
    monkeypatch.delenv("GNUPGHOME", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "homes"))
    os.makedirs(tempfile.tempdir)
    users = os.path.join(os.path.expanduser("~"), ".gnupg")
    assert users.startswith(str(tmp_path)) and not os.path.exists(users)          # the test's own home (conftest)
    program, real, seen = gitsig.gpg_program(), subprocess.run, []

    def run(cmd, *args, **kwargs):
        if cmd[0] == program or any(str(a).startswith("gpg.program=") for a in cmd):         # AppKata's: the tests call "gpg"
            seen.append((cmd, (kwargs.get("env") or os.environ).get("GNUPGHOME", "")))
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error and (p.signers[0]["fingerprint"], p.signers[0]["name"]) == (keys.fingerprint(0), "Jo"), p.error
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "second")
    assert after_sync(env, tid, KeyServer()) == ("", "", 4)
    write(repo, TABLE + row("Xz", 3))
    keys.commit(repo, "by nadia", who=1)
    assert after_sync(env, tid, KeyServer({keys.fingerprint(1): keys.key(1)}))[::2] == ("unknown-signer", 4)
    gpgs = [cmd for cmd, _ in seen if cmd[0] == program]
    assert len(gpgs) > 5 and len(seen) > len(gpgs)                    # gpg itself, and git with a gpg to run
    for cmd, home in seen:
        assert os.path.dirname(home) == tempfile.tempdir and os.path.basename(home).startswith("appkata-gpg-"), cmd
    for cmd in gpgs:
        assert "--no-autostart" in cmd and "--batch" in cmd, cmd       # no gpg-agent is left behind in a home either
    assert not [name for name in os.listdir(tempfile.tempdir) if name.startswith("appkata-gpg-")] and not os.path.exists(users)


# ---------------------------------------------------------------- a signing subkey that ends (#839's review, P1-1, P1-2)
# The stored key was exported with gpg's export-minimal, which leaves an expired subkey out whole, binding and
# all: the end date its owner gave it was lost with it, and an older copy brought the subkey back without one.
# How it slipped past: #241's tests changed a main key (a later date, a revocation), and #242's subkeys never
# ended. The class is "what a key's owner says of a part of it, kept as said", so each way a signing subkey
# ends has its test: retired by a date in the past, a date that was ahead and has passed, and its own date.
THEN = "20200301T000000"


def subkey_states(home, armored):
    """The state of each subkey in an armored block, as gpg reads it today: "e" expired, "r" revoked, else "-"."""
    lines = gpg(home, "--with-colons", "--import-options", "show-only", "--import", input=armored).splitlines()
    return [line.split(":")[1] if line.split(":")[1] in ("e", "r") else "-" for line in lines if line.startswith("sub:")]


def gpg_at(tmp_path, when):
    """A gpg whose clock is at `when`: git signs with it, and AppKata checks with it where a test says so."""
    wrapper = tmp_path / f"gpg-{when}"
    wrapper.write_text(f'#!/bin/sh\nexec gpg --faked-system-time {when} "$@"\n')
    wrapper.chmod(0o755)
    return str(wrapper)


@pytest.fixture
def subkey(env, gnupg, tmp_path, monkeypatch):
    """A Trust added in 2020 at a commit Alice signed with S, the signing subkey of her key (whose main key only
    certifies): `make(expires)` gives (tid, the main key's fingerprint, S's, the key as it was then). Every commit
    made afterward is signed with a clock in 2020, as whoever holds S's secret key can."""
    repo, db, root = env

    def make(expires="never"):
        os.makedirs(gnupg, mode=0o700)
        gpg(gnupg, "--faked-system-time", "20200101T000000", "--passphrase", "", "--quick-gen-key", "Alice <alice@example.org>",
            "ed25519", "cert", "never")
        fpr = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:"))
        gpg(gnupg, "--faked-system-time", "20200101T000100", "--passphrase", "", "--quick-add-key", fpr, "ed25519", "sign", expires)
        sub = [line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:")][1]
        old = gpg(gnupg, "--armor", "--export", fpr)
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "gpg.program"), ("GIT_CONFIG_VALUE_0", gpg_at(tmp_path, THEN))):
            monkeypatch.setenv(name, value)
        write(repo, TABLE + row("Xz", 5))
        write(repo, old, ".appkata/keys/alice.asc")
        devtools.commit(repo, "first", gpg_key=sub + "!", gnupghome=gnupg)
        with monkeypatch.context() as m:
            m.setattr(gitsig, "gpg_program", lambda: gpg_at(tmp_path, THEN))
            p = sync.preview_trust(KeyServer(), repo.url)
            assert not p.error and p.signers[0]["fingerprint"] == fpr, p.error
            return sync.add_trust(db, p, root), fpr, sub, old
    return make


def ends(home, fpr, sub, date="2021-01-01"):
    """Alice gives S an end date, in June 2020: the key as she then publishes it."""
    gpg(home, "--faked-system-time", "20200601T000000", "--passphrase", "", "--quick-set-expire", fpr, date, sub)
    return gpg(home, "--armor", "--export", fpr)


@needs_gpg
def test_a_signing_subkey_retired_by_an_end_date_in_the_past_stops_its_next_change(env, gnupg, subkey):
    # R10.7.4: whoever holds S signs a change after Alice retired it; the copy that says so is in the repository
    repo, db, _ = env
    tid, fpr, sub, old = subkey()
    assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["-"]
    write(repo, ends(gnupg, fpr, sub), ".appkata/keys/alice.asc")
    devtools.commit(repo, "the key, its subkey retired", **second_authority(db, tid))
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "signed with the retired subkey", gpg_key=sub + "!", gnupghome=gnupg)
    http = KeyServer()
    problem, detail, trust = after_sync(env, tid, http)
    assert (problem, trust) == ("bad", 5) and "the signing key has expired" in detail, (problem, detail, trust)
    assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["e"] and key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "-"}


@needs_gpg
def test_a_subkeys_end_date_taken_in_while_ahead_holds_once_passed_and_an_older_copy_does_not_undo_it(env, gnupg, subkey, tmp_path,
                                                                                                    monkeypatch):
    repo, db, _ = env
    tid, fpr, sub, old = subkey()
    other = second_authority(db, tid)
    write(repo, ends(gnupg, fpr, sub), ".appkata/keys/alice.asc")
    devtools.commit(repo, "the key, its subkey with an end date", **other)
    with monkeypatch.context() as m:                  # a sync in July 2020, when S had months to run
        m.setattr(gitsig, "gpg_program", lambda: gpg_at(tmp_path, "20200701T000000"))
        assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["e"]            # today: the date was kept, and has passed
    write(repo, old, ".appkata/keys/alice.asc")                               # an Authority puts the old copy back
    back = devtools.commit(repo, "the key as it was", **other)
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == back
    assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["e"]            # the subkey is still in the copy, with its date
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "signed with S", gpg_key=sub + "!", gnupghome=gnupg)
    problem, detail, trust = after_sync(env, tid, KeyServer())
    assert (problem, trust) == ("bad", 5) and "the signing key has expired" in detail, (problem, detail, trust)
    assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["e"]
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert "a signing subkey its owner retired, by revoking it or by giving it an end date that has passed, stays retired" in r


@needs_gpg
def test_a_signing_subkey_past_its_own_date_is_an_expired_key_and_not_one_that_could_not_be_found(env, gnupg, subkey):
    # P1-2: S was made with a year to run; a change signed with it then is first checked today
    repo, db, _ = env
    tid, fpr, sub, old = subkey("1y")
    write(repo, TABLE + row("Xz", 3))
    signed = devtools.commit(repo, "second, signed in 2020", gpg_key=sub + "!", gnupghome=gnupg)
    for _ in range(2):
        http = KeyServer()
        problem, detail, trust = after_sync(env, tid, http)
        assert (problem, detail, trust) == ("bad", f"Commit {signed[:7]}, which last changed AppKata.md: the signing key has expired. Nothing newer is applied.", 5)
        assert http.asked == [KEY_SERVER + fpr]          # R10.7.4's one request, by the main key: the subkey's isn't sent
        assert subkey_states(gnupg, stored_key(db, tid, fpr)) == ["e"]


@needs_gpg
def test_a_signature_that_has_itself_expired_says_so_and_asks_no_key_server(env, gnupg, tmp_path, monkeypatch):
    # #839's review, B1-6: git's X (a good signature past its own end date) was read as Y (a good signature by an
    # expired key), so the row named the key, and every Sync asked keys.openpgp.org for a newer copy of a key that
    # has no date to move (R10.7.4 then: the key server was asked about an Authority's key only when the key had expired;
    # it is asked before a change the key signed is applied, and this one isn't going to be)
    repo, db, root = env
    os.makedirs(gnupg, mode=0o700)
    gpg(gnupg, "--faked-system-time", "20200101T000000", "--passphrase", "", "--quick-gen-key", "Mara <mara@lindqvist.se>",
        "ed25519", "sign", "never")
    fpr = next(line.split(":")[9] for line in gpg(gnupg, "--with-colons", "--list-keys").splitlines() if line.startswith("fpr:"))
    write(repo, TABLE + row("Xz", 5))
    write(repo, gpg(gnupg, "--armor", "--export", fpr), ".appkata/keys/mara.asc")
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error, p.error
    tid = sync.add_trust(db, p, root)
    short = tmp_path / "gpg-short"                    # a signature made in 2020 that was good for a day
    short.write_text('#!/bin/sh\nexec gpg --faked-system-time 20200601T000000 --default-sig-expire 1d "$@"\n')
    short.chmod(0o755)
    write(repo, TABLE + row("Xz", 4))
    with monkeypatch.context() as m:
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "gpg.program"), ("GIT_CONFIG_VALUE_0", str(short))):
            m.setenv(name, value)
        signed = devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
    chk = gitsig.check_commit(repo, signed, [stored_key(db, tid, fpr)])
    assert (chk.status, chk.reason, chk.signer.fingerprint) == ("bad", "the signature has expired", fpr)
    assert chk.reason != gitsig.EXPIRED
    for _ in range(2):
        http = KeyServer({fpr: gpg(gnupg, "--armor", "--export", fpr)})
        assert after_sync(env, tid, http) == ("bad", f"Commit {signed[:7]}, which last changed AppKata.md: the signature has expired. Nothing newer is applied.", 5)
        assert http.asked == []
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "-"}
    assert "one whose own end date has passed" in " ".join(reqdocs.item("R10.8").split())


# ---------------------------------------------------------------- what a Trust's repository can cost a Sync (#839's review, B1-1, P1-5, B1-3)
# Since #241 every Sync reads the keys a Trust publishes, from commits nobody need have signed: every file, whole,
# once for each Authority, with gpg runs that nothing ended. How it slipped past: every test published one or two
# small keys for one Authority, and no test counted what a Sync runs. The class is "work whose amount somebody
# else's repository sets", so the tests below hold each amount: the files read and their size, the gpg runs a
# file costs, and that every program gitsig runs is given a time to end by.
def padded(key, size):
    """An armored key in a file of `size` bytes: gpg reads the key, and the rest is text after it."""
    return key + "#" * (size - len(key) - 1) + "\n"


def over(repo, pub, which):
    """Key files that put `.appkata/keys/` over one of its limits, each named to sort before every other."""
    if which == "one file too many":
        for n in range(gitsig.KEY_FILES):
            write(repo, "", f".appkata/keys/{n:03}.asc")              # whatever is in them: 64 and the Trust's own
    elif which == "a file over the size":
        write(repo, padded(pub, gitsig.KEY_FILE_BYTES + 1), ".appkata/keys/000.asc")
    else:
        for n in range(4):
            write(repo, padded(pub, gitsig.KEY_BYTES // 4), f".appkata/keys/{n:03}.asc")


LIMITS = {"one file too many": "it has 65 key files (at most 64)", "a file over the size": "one of its key files has 262145 bytes (at most 262144)",
          "too much in all": "its key files have "}


@needs_gpg
def test_the_keys_a_trust_publishes_are_read_whole_or_not_at_all(env, gnupg, monkeypatch):
    repo = env[0]
    _, pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    shown, real = [], gitsig.git
    monkeypatch.setattr(gitsig, "git", lambda r, *args, **kw: (shown.append(args), real(r, *args, **kw))[1])
    limit = gitsig.KEY_FILE_BYTES
    write(repo, TABLE + row("Xz", 5))
    write(repo, padded(pub, limit), ".appkata/keys/a-at-the-limit.asc")
    write(repo, pub, ".appkata/keys/c-small.pub")
    write(repo, "x" * (limit + 1), ".appkata/keys/notes.txt")           # no key file: its size is nobody's limit
    first = devtools.commit(repo, "first")
    assert gitsig.repo_gpg_keys(repo, first) == [padded(pub, limit), pub]
    write(repo, padded(pub, limit + 1), ".appkata/keys/b-over-it.asc")
    del shown[:]
    with pytest.raises(gitsig.KeysOverLimit) as e:
        gitsig.repo_gpg_keys(repo, devtools.commit(repo, "one byte more"))
    assert LIMITS["a file over the size"] in str(e.value)
    assert [args for args in shown if args[0] == "cat-file"] == [("cat-file", "--batch-check=%(objectsize)")]       # the sizes, and
    # nothing of the folder is read, the files within the limits neither
    # all of them together, at the limit and then one byte over it
    git_(repo, "rm", "-q", "-r", ".appkata/keys")
    for n in range(4):
        write(repo, padded(pub, gitsig.KEY_BYTES // 4), f".appkata/keys/{n}.asc")
    assert gitsig.repo_gpg_keys(repo, devtools.commit(repo, "second")) == [padded(pub, gitsig.KEY_BYTES // 4)] * 4
    write(repo, "\n", ".appkata/keys/z.asc")
    with pytest.raises(gitsig.KeysOverLimit) as e:
        gitsig.repo_gpg_keys(repo, devtools.commit(repo, "one byte more"))
    assert f"its key files have {gitsig.KEY_BYTES + 1} bytes in all (at most {gitsig.KEY_BYTES})" in str(e.value)
    # and their number
    git_(repo, "rm", "-q", "-r", ".appkata/keys")
    for n in range(gitsig.KEY_FILES):
        write(repo, pub + f"{n}\n", f".appkata/keys/{n:03}.asc")
    assert gitsig.repo_gpg_keys(repo, devtools.commit(repo, "third")) == [pub + f"{n}\n" for n in range(gitsig.KEY_FILES)]
    write(repo, "", ".appkata/keys/one-more.pub")
    del shown[:]
    with pytest.raises(gitsig.KeysOverLimit) as e:
        gitsig.repo_gpg_keys(repo, devtools.commit(repo, "one file more"))
    assert LIMITS["one file too many"] in str(e.value)
    assert [args[0] for args in shown] == ["ls-tree"]                # not even a size is asked
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert (gitsig.KEY_FILES, gitsig.KEY_FILE_BYTES, gitsig.KEY_BYTES) == (64, 256 * 1024, 1024 * 1024)
    assert "At most 64 of these files, none of more than 256 KiB, and 1 MiB of them in all" in r
    assert "nothing in it is read" in r and "no file can be judged with the keys of a folder that wasn't read" in r


# The limits above read the first 64 files in the order of their paths, and what came after was left unread "as if
# it weren't there": so whoever can push hid a file by naming others to sort before it, and a revocation the Trust
# published was never taken in (#839's review, B2-1a). How it slipped past: the limits' test held what is read, and
# no test asked what a file left unread had to say. The class is "part of an answer taken for the whole", so
# each limit is tried against the one file that matters most, and at each place the folder is read.
# The folder is read as the tip has it (R10.7.1, the owner's model, #899): over a limit there, the Trust halts
# whoever signed what, and a commit that brings the folder back within its limits ends the halt. Under the walk
# the commit that put it over a limit was where the Trust stopped for good, whatever later commits did.
@needs_gpg
@pytest.mark.parametrize("which", LIMITS)
def test_a_keys_folder_over_a_limit_halts_the_trust_while_the_tip_has_it_and_hides_no_revocation(env, gnupg, which):
    repo, db, root = env
    fpr, pub = devtools.gpg_keygen(gnupg, "Gone <gone@example.org>")
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/gone.asc")
    first = devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/gone.asc")
    over(repo, pub, which)                                                  # the key, revoked, in a folder filled by the same commit
    devtools.commit(repo, "the key, revoked", gpg_key=fpr, gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 0))
    second = devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)  # signed by whoever took the key
    http = KeyServer()
    for _ in range(2):
        problem, detail, trust = after_sync(env, tid, http)
        assert (problem, trust) == ("keys", 5), (problem, detail)           # not applied, and not "no problem"
        assert detail.startswith(f"The keys folder (.appkata/keys/) is over its limits at {second[:7]}: {LIMITS[which]}"), detail
        assert detail.endswith(". Nothing is applied while it is.")
        assert db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"] == first
    assert http.asked == []                                                 # no file is judged with a folder that wasn't read
    # a commit that brings the folder back within its limits ends that halt (R10.7.1), and the revocation in it is read
    git_(repo, "rm", "-q", ".appkata/keys/0*.asc")
    devtools.commit(repo, "the folder, cleared", gpg_key=fpr, gnupghome=gnupg)
    problem, detail, trust = after_sync(env, tid, http)
    assert (problem, trust) == ("bad", 5) and "the signing key was revoked" in detail
    assert key_states(gnupg, stored_key(db, tid, fpr)) == {fpr: "r"} and http.asked == [KEY_SERVER + fpr]
    assert "nothing is applied until a commit brings the folder back within its limits" in " ".join(reqdocs.item("R10.7.1").split())


@pytest.mark.parametrize("which", ["one file too many", "a file over the size"])
def test_no_trust_is_added_or_imported_at_a_commit_whose_keys_folder_is_over_a_limit_whatever_key_signed_it(env, which):
    # 6.2 at the two places a Trust starts: the folder of that commit is the first one read, at the first sync. It was
    # looked at only for an OpenPGP signer whose key wasn't at hand, so a Trust with an SSH key was added, and stopped
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    write(repo, "a key\n", ".appkata/keys/own.asc")
    over(repo, "a key\n", which)
    first = devtools.commit(repo, "first", ssh_seed=A)
    said = f"The keys folder (.appkata/keys/) is over its limits at {first[:7]}: {LIMITS[which]}"
    assert sync.preview_trust(Http(), repo.url).error == said + "."
    keys = SshKeys()
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": repo.url, "name": "Reviews", "authorities": [
        {"kind": "ssh", "fingerprint": keys.fingerprint(0), "key": keys.key(0)}]}]}, root)
    assert (out["trusts"], out["problems"]) == (0, ["Reviews: " + said])


@needs_gpg
@pytest.mark.parametrize("fails", ["--batch-check=%(objectsize)", "blob"], ids=["its size", "its text"])
def test_a_key_file_git_cannot_read_ends_the_trusts_sync_and_hides_no_revocation(env, gnupg, monkeypatch, fails):
    # the same class, one file at a time: a key file whose size or text git didn't give (an object the clone
    # doesn't have and couldn't fetch) was left out without a word, whatever it held
    repo, db, root = env
    fpr, pub = devtools.gpg_keygen(gnupg, "Gone <gone@example.org>")
    write(repo, TABLE + row("Xz", 5))
    write(repo, pub, ".appkata/keys/gone.asc")
    devtools.commit(repo, "first", gpg_key=fpr, gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, revoked_copy(gnupg, fpr), ".appkata/keys/gone.asc")
    devtools.commit(repo, "the key, revoked", gpg_key=fpr, gnupghome=gnupg)
    write(repo, TABLE + row("Xz", 0))
    devtools.commit(repo, "second", gpg_key=fpr, gnupghome=gnupg)
    real, gone = gitsig.git, "0123456789" * 4                      # no object of the repository

    def git(r, *args, **kw):
        if args[:2] == ("cat-file", fails):                        # git is asked for an object it doesn't have
            args = args[:2] + (gone,) * (fails == "blob")
            kw = {**kw, "input": (gone + "\n").encode()} if "input" in kw else kw
        return real(r, *args, **kw)
    with monkeypatch.context() as m:
        m.setattr(gitsig, "git", git)
        problem, detail, trust = after_sync(env, tid, KeyServer())
        assert (problem, trust) == ("unreachable", 5), (problem, detail)          # the revoked key's change was applied
    problem, detail, trust = after_sync(env, tid, KeyServer())
    assert (problem, trust) == ("bad", 5) and "the signing key was revoked" in detail


@needs_gpg
def test_a_new_signers_own_key_file_is_not_where_their_key_is_looked_for_and_the_key_server_is_asked(env, gnupg):
    # The owner's decision 6.3 (pass 3's B3-4): a signer's key was looked for in the folder of the signer's own
    # commit. A key is looked for in the key files that have passed, then at the key server: the file the signer's
    # own commit adds hasn't passed, so what it holds decides nothing about who is offered as a new signer.
    repo, db, root = env
    keys = GpgKeys(gnupg)
    nadia = keys.fingerprint(1)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    over(repo, keys.key(0), "one file too many")
    first = keys.commit(repo, "first")
    http = KeyServer({keys.fingerprint(0): keys.key(0)})
    p = sync.preview_trust(http, repo.url)             # no Trust is added at such a commit (6.2): the key server is no way around it
    assert p.error == f"The keys folder (.appkata/keys/) is over its limits at {first[:7]}: it has 65 key files (at most 64)." and not p.signers
    assert http.asked == []
    git_(repo, "rm", "-q", ".appkata/keys/0*.asc")
    keys.commit(repo, "the folder, cleared")       # a signed change, and the commit the Trust starts at
    p = sync.preview_trust(http, repo.url)
    assert not p.error and http.asked == [KEY_SERVER + keys.fingerprint(0)], p.error       # about the signer's own key (R10.7.4)
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 3))
    write(repo, keys.key(1), ".appkata/keys/nadia.asc")
    over(repo, keys.key(1), "one file too many")
    new = keys.commit(repo, "a new signer's", who=1)
    # the tip's folder is over a limit: nothing of it is read and no file is judged, whoever signed what
    http = KeyServer({nadia: keys.key(1)})
    problem, detail, trust = after_sync(env, tid, http)
    assert (problem, detail, trust, http.asked) == ("keys", (
        f"The keys folder (.appkata/keys/) is over its limits at {new[:7]}: it has 66 key files (at most 64). "
        "Nothing is applied while it is."), 5, [])
    # back within its limits, her key file is one whose owner is her own commit: it hasn't passed, so the key isn't
    # looked for in it, and the key server is asked
    # (cleared by a commit nobody signed: an Authority's on top would vouch for her file and her change, R10.7.5)
    git_(repo, "rm", "-q", ".appkata/keys/0*.asc")
    devtools.commit(repo, "the folder, cleared")
    for found in (False, True):
        http = KeyServer({nadia: keys.key(1)} if found else {})
        problem, detail, trust = after_sync(env, tid, http)
        assert http.asked == [KEY_SERVER + nadia]
        assert (problem, trust) == (("unknown-signer" if found else "no-key"), 5), (problem, detail)
        assert ".appkata/keys/nadia.asc" in detail                          # the key file is judged first, and is the one named
    (pend,) = db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert (pend["fingerprint"], pend["pending_commits"], pend["last_commit"]) == (nadia, 1, new) and key_states(gnupg, pend["key"]) == {nadia: "-"}
    sync.trust_signer(db, tid, nadia)
    assert after_sync(env, tid, KeyServer())[::2] == ("", 3)
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "a signer whose own commit adds their key file is looked for at the key server" in r


# B2-1a's stop was one stop for both places the folder is read (#839's review, P3-3). Under the owner's model
# (#899) there is one place, the tip, and one answer: nothing of a tip whose folder is over a limit is applied,
# the signed changes under it neither, and the halt ends with the commit that brings the folder back.
@needs_gpg
@pytest.mark.parametrize("which", LIMITS)
def test_a_keys_folder_over_a_limit_applies_nothing_of_the_tip_until_a_commit_brings_it_back(env, gnupg, which):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    first = keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "the Authority's change")
    over(repo, keys.key(1), which)                           # the folder filled, by the Authority's own commit
    keys.commit(repo, "a full folder")
    write(repo, TABLE + row("Xz", 2))
    top = keys.commit(repo, "the Authority's next change")
    http = KeyServer({keys.fingerprint(1): keys.key(1)})

    def state():
        problem, detail, trust = after_sync(env, tid, http)
        return problem, detail, trust, db.one("SELECT verified_commit FROM trusts WHERE id=?", (tid,))["verified_commit"]
    for _ in range(2):
        problem, detail, trust, verified = state()
        assert (problem, trust, verified) == ("keys", 5, first), (problem, detail, trust)      # a tip is applied whole or not at all
        assert detail == (f"The keys folder (.appkata/keys/) is over its limits at {top[:7]}: {LIMITS[which]}"
                          + detail[detail.index(LIMITS[which]) + len(LIMITS[which]):]), detail
        assert detail.endswith(". Nothing is applied while it is.")
        assert [a["fingerprint"] for a in db.all("SELECT * FROM authorities WHERE trust_id=?", (tid,))] == [keys.fingerprint(0)]
        assert http.asked == []                              # nothing is judged, and nobody's key is asked for
    assert audit_of(db, "trust")[-1:] == ["refused a change to"]          # once
    # a commit that brings the folder back within its limits ends the halt, and the tip is applied (R10.7.1)
    git_(repo, "rm", "-q", ".appkata/keys/0*.asc")
    keys.commit(repo, "the folder, cleared")
    assert state()[::2] == ("", 2) and http.asked == [KEY_SERVER + keys.fingerprint(0)]
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "at a sync the Trust halts (R10.8): its row shows the limit" in r


def gpg_runs(monkeypatch):
    """The gpg runs AppKata makes from here on (the tests' own call "gpg" by its name)."""
    program, real, seen = gitsig.gpg_program(), subprocess.run, []
    monkeypatch.setattr(subprocess, "run", lambda cmd, *args, **kw: (seen.append(cmd) if cmd[0] == program else None,
                                                                    real(cmd, *args, **kw))[1])
    return seen


@needs_gpg
def test_a_sync_reads_each_published_key_file_once_however_many_authorities_the_trust_has(env, gnupg, monkeypatch):
    repo, db, root = env
    keys = GpgKeys(gnupg)
    others = [devtools.gpg_keygen(gnupg, f"Signer {n} <s{n}@desk.coop>") for n in range(3)]
    files = 12
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    for n in range(files - 1):
        write(repo, keys.key(1), f".appkata/keys/nadia-{n}.asc")             # nobody's here: Nadia is no Authority
    keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    seen = gpg_runs(monkeypatch)
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    alone = len(seen)
    for n, (fpr, pub) in enumerate(others):         # three more Authorities, enabled, disabled and pending; none has a published copy
        db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,?,?)",
             (tid, "gpg", fpr, pub, int(n == 0), int(n == 2)))
    del seen[:]
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    assert len(seen) == alone, (len(seen), alone)                  # it was two runs a file for each Authority
    assert alone <= 2 * files + 12, alone                          # a file is read (2 runs); Jo's copy is taken out and merged


@needs_gpg
def test_published_files_that_each_hold_every_authoritys_key_cost_a_sync_one_reading_each(env, gnupg, monkeypatch):
    # #839's review, B1-1's rest (B2-5): the test above publishes files that hold nobody's key. An Authority's key
    # is public, so anyone who can push can put every Authority's key in every file, and each file was then given
    # to gpg whole, six runs, once for each Authority. The class is the same; the amount held here is the product.
    repo, db, root = env
    made = [devtools.gpg_keygen(gnupg, f"Signer {n} <s{n}@desk.coop>") for n in range(4)]
    every = gpg(gnupg, "--armor", "--export")
    assert set(key_states(gnupg, every)) == {fpr for fpr, _ in made}
    files = 8
    write(repo, TABLE + row("Xz", 5))
    for n in range(files):
        write(repo, every + f"file {n}\n", f".appkata/keys/all-{n}.asc")
    devtools.commit(repo, "first", gpg_key=made[0][0], gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    seen = gpg_runs(monkeypatch)
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    one = len(seen)
    for n, (fpr, pub) in enumerate(made[1:]):       # three more Authorities: enabled, disabled and pending
        db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key, enabled, pending) VALUES(?,?,?,?,?,?)",
             (tid, "gpg", fpr, pub, int(n == 0), int(n == 2)))
    del seen[:]
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    four = len(seen)
    # a file: imported, listed, exported. An Authority: its stored key read (3 runs), and one merge with what the files hold (4)
    assert one <= 3 * files + 7 and four <= 3 * files + 4 * 7, (one, four)           # it was 6 runs a file for each Authority
    assert four - one <= 3 * 7, (one, four)                                          # nothing that grows with files x Authorities
    # and each Authority is still given what the files say of its own key, and of no other
    last = made[3][0]
    with open(os.path.join(gnupg, "openpgp-revocs.d", last + ".rev")) as f:
        gpg(gnupg, "--import", input=f.read().replace(":-----BEGIN", "-----BEGIN"))
    write(repo, gpg(gnupg, "--armor", "--export"), f".appkata/keys/all-{files - 1}.asc")       # the last file alone has it revoked
    devtools.commit(repo, "one key, revoked", gpg_key=made[0][0], gnupghome=gnupg)
    del seen[:]
    assert after_sync(env, tid, KeyServer()) == ("", "", 5)
    # two folders are read: the last verified commit's and the one of the commit that changed it; that commit's check: 4 keys;
    # and the key that now carries a revocation is looked at once (2 runs): its owner's own, so no revoker is looked for
    assert len(seen) <= 2 * (3 * files + 4 * 7) + 4 + 2, len(seen)
    assert {fpr: key_states(gnupg, stored_key(db, tid, fpr)) for fpr, _ in made} == \
        {fpr: {fpr: "r" if fpr == last else "-"} for fpr, _ in made}


@needs_gpg
def test_a_signers_key_in_files_of_many_keys_costs_its_lookup_a_few_gpg_runs_a_file(env, gnupg, monkeypatch):
    # #839's review, P3-1: the two tests above count a Sync's merge of its Authorities' keys. The other road that
    # reads the folder, the lookup of a signature's key that isn't at hand (Add trust, and a sync's new signer), still
    # took the signer's key out of each file by deleting every other key in it, one gpg run each: the folder's limits
    # are of files and bytes, and a megabyte holds thousands of small keys. Same class; the amount held here is
    # the keys in a file, on each road that looks a signer up.
    repo, db, root = env
    crowd = 24
    made = [devtools.gpg_keygen(gnupg, f"Signer {n} <s{n}@desk.coop>") for n in range(crowd)]
    every = gpg(gnupg, "--armor", "--export")
    assert len(key_states(gnupg, every)) == crowd
    (jo, jo_pub), (nadia, nadia_pub) = made[-1], made[0]
    files = 3
    write(repo, TABLE + row("Xz", 5))
    for n in range(files):
        write(repo, every + f"file {n}\n", f".appkata/keys/all-{n}.asc")
    devtools.commit(repo, "first", gpg_key=jo, gnupghome=gnupg)
    seen = gpg_runs(monkeypatch)
    http = KeyServer()
    p = sync.preview_trust(http, repo.url)
    assert not p.error and http.asked == [KEY_SERVER + jo], p.error             # about the key found, which costs no gpg run here
    (s,) = p.signers
    assert s["fingerprint"] == jo and key_states(gnupg, s["key"]) == {jo: "-"}
    # a file: tried for the signature (1 run), then imported, listed and exported (3); the key: merged (3) and tried (1);
    # and the first check, with no key. It was 23 more runs for each file that holds the key.
    bound = 4 * files + 5
    assert len(seen) <= bound, (len(seen), bound)
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "by nadia", gpg_key=nadia, gnupghome=gnupg)
    del seen[:]
    assert after_sync(env, tid, http)[::2] == ("unknown-signer", 5) and http.asked == [KEY_SERVER + jo]        # nothing more
    (pend,) = db.all("SELECT * FROM authorities WHERE trust_id=? AND pending=1", (tid,))
    assert pend["fingerprint"] == nadia and key_states(gnupg, pend["key"]) == {nadia: "-"}
    # the sync's own reading of the files for its Authority (3 runs a file, 7 for the Authority), the lookup, and the tip judged twice
    assert len(seen) <= 3 * files + 7 + bound + 4, len(seen)
    # and where a key is still taken out the long way (the cut doesn't give it), the others go in one run, not one each
    del seen[:]
    assert key_states(gnupg, gitsig._one_key(gitsig.gpg_program(), jo, every)) == {jo: "-"}
    assert [[arg for arg in cmd if arg.startswith("--") and arg not in ("--batch", "--quiet", "--no-autostart")][-1] for cmd in seen] == \
        ["--import", "--list-keys", "--delete-keys", "--export"]
    assert len(seen[2]) - seen[2].index("--delete-keys") - 1 == crowd - 1
    # #839's review, B4-1: a run holds only so many keys (a command line's length), and no test reached a second
    # run, so a slip past the first one passed. With runs of 10: three of them, each other key named once
    monkeypatch.setattr(gitsig, "_DELETE_RUN", 10)
    del seen[:]
    assert key_states(gnupg, gitsig._one_key(gitsig.gpg_program(), jo, every)) == {jo: "-"}
    deleted = [cmd[cmd.index("--delete-keys") + 1:] for cmd in seen if "--delete-keys" in cmd]
    assert [len(run) for run in deleted] == [10, 10, 3], deleted
    assert sorted(fpr for run in deleted for fpr in run) == sorted(fpr for fpr, _ in made if fpr != jo)
    assert len(seen) == 6 and "--export" in seen[-1]                         # import, list, the three, export


@needs_gpg
def test_gpgs_export_is_cut_into_its_keys_by_their_own_fingerprints_or_not_at_all(gnupg):
    made = [devtools.gpg_keygen(gnupg, f"Signer {n} <s{n}@desk.coop>") for n in range(3)]
    export = subprocess.run(["gpg", "--batch", "--quiet", "--export"], env={**os.environ, "GNUPGHOME": gnupg}, capture_output=True,
                            check=True).stdout
    blocks = gitsig._key_blocks(export)
    assert blocks.keys() == {fpr for fpr, _ in made} and b"".join(blocks.values()) == export
    for fpr, block in blocks.items():               # each is that key and no other, as gpg reads it
        shown = subprocess.run(["gpg", "--batch", "--with-colons", "--import-options", "show-only", "--import"], input=block,
                               env={**os.environ, "GNUPGHOME": gnupg}, capture_output=True, check=True).stdout.decode()
        assert [line.split(":")[9] for line in shown.splitlines() if line.startswith("fpr:")][:1] == [fpr] and shown.count("pub:") == 1
    assert gitsig._key_blocks(b"") == {}
    for broken in (export[:-1], export[1:], b"\x00" + export, export + b"\x99", export + b"\xff", b"not packets", export[:3]):
        assert gitsig._key_blocks(broken) == {}, broken[:8]
    one = next(iter(blocks.values()))
    assert gitsig._key_blocks(one[len(one) // 2:]) == {}             # packets with no key before them
    assert gitsig._key_blocks(b"\x98\x01\x03" + export) == blocks         # a key of a version not made here is left out


def run_by_gitsig(monkeypatch):
    """Every program gitsig starts from here on: (the command, what it was started with)."""
    import sys
    real, seen = subprocess.run, []

    def run(cmd, *args, **kw):
        if sys._getframe(1).f_globals.get("__name__") == "appkata_core.gitsig":
            seen.append((cmd, kw))
        return real(cmd, *args, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    return seen


@needs_gpg
def test_every_program_a_trusts_check_runs_is_given_a_time_to_end_by(env, gnupg, monkeypatch):
    # what runs is git and gpg on a repository and keys somebody else wrote: none may hold a Sync for good
    repo, db, root = env
    keys = GpgKeys(gnupg)
    seen = run_by_gitsig(monkeypatch)
    write(repo, TABLE + row("Xz", 5))
    write(repo, keys.key(0), ".appkata/keys/jo.asc")
    keys.commit(repo, "first")
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    write(repo, TABLE + row("Xz", 4))
    keys.commit(repo, "second")
    assert after_sync(env, tid, KeyServer()) == ("", "", 4)
    write(repo, TABLE + row("Xz", 3))
    keys.commit(repo, "by nadia", who=1)
    assert after_sync(env, tid, KeyServer({keys.fingerprint(1): keys.key(1)}))[::2] == ("unknown-signer", 4)
    ran = {" ".join(str(c) for c in cmd[:6]) for cmd, _ in seen}
    for name in ("merge-base", "cat-file commit", "verify-commit", "--import", "--export", "clone", "fetch"):
        assert [r for r in ran if name in r], (name, ran)                    # each kind of run was seen
    without = sorted({" ".join(str(c) for c in cmd[:6]) for cmd, kw in seen if not kw.get("timeout")})
    assert not without, without


@needs_gpg
def test_a_gpg_that_does_not_answer_ends_that_trusts_sync_and_the_next_trust_is_synced(tmp_path, gnupg, monkeypatch, serve):
    # R10.8: a Trust that can't be synced says so on its row and doesn't hold back the others
    db, root, repos, tids = two_trusts(tmp_path, monkeypatch, serve)
    fpr, pub = devtools.gpg_keygen(gnupg, "Jo <jo@desk.coop>")
    write(repos[0], TABLE + row("Xz", 3))
    write(repos[0], pub, ".appkata/keys/jo.asc")
    signed = devtools.commit(repos[0], "third", gpg_key=fpr, gnupghome=gnupg)
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key) VALUES(?,?,?,?)", (tids[0], "gpg", fpr, pub))
    slow = tmp_path / "gpg-slow"
    slow.write_text("#!/bin/sh\nexec sleep 5\n")
    slow.chmod(0o755)
    monkeypatch.setattr(gitsig, "gpg_program", lambda: str(slow))
    monkeypatch.setattr(gitsig, "GPG_TIMEOUT", 0.3)
    with pytest.raises(gitsig.GitError, match="^gpg timed out$"):
        gitsig.gpg_key_of(fpr, [pub])
    with pytest.raises(gitsig.GitError, match="^git verify-commit timed out$"):        # git's own run of gpg
        gitsig.check_commit(repos[0], signed, [])
    sync.sync_all(db, Http(), root=root)
    one, two = (db.one("SELECT * FROM trusts WHERE id=?", (tid,)) for tid in tids)
    assert (one["problem"], one["problem_detail"]) == ("unreachable", "gpg timed out") and rows(db, tids[0])["Xz"]["trust"] == 5
    assert two["problem"] == "" and rows(db, tids[1])["Xz"]["trust"] == 4


# ---------------------------------------------------------------- the tests' own addresses
# A Trust's address ends in `.git` (R7.6.1), and a test's repository is a work tree in a folder of any name, so each
# of the tests' two servers gives a folder the address with the ending and reads it back. The server that runs where
# there is no openssl (the Windows tier) is run by no other tier, so both are held here, on every one that has both.
# (The one that needs openssl is a row only where there is one: a row that skipped would be a skip no list names.)
SERVERS = ["GitRedirect"] + (["GitServer"] if shutil.which("openssl") and os.name != "nt" else [])


@pytest.mark.parametrize("server", SERVERS)
def test_each_of_the_tests_servers_serves_a_folder_at_an_address_that_ends_in_git(tmp_path, monkeypatch, server):
    at = tmp_path / "at"
    at.mkdir()
    served = getattr(devtools, server)(str(tmp_path), str(at))
    try:
        for name, value in served.env.items():
            monkeypatch.setenv(name, value)
        tips = {}
        for folder in ("reviews", "more/my reviews", "bare.git"):
            repo = str(tmp_path / folder)
            os.makedirs(repo)
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            write(repo, TABLE + row(folder, 5))
            tips[folder] = devtools.commit(repo, "first", ssh_seed=A)
        for n, (folder, tip) in enumerate(tips.items()):
            url = served.url(str(tmp_path / folder))
            assert url.endswith(".git") and not url.endswith(".git.git") and gitsig.locate(url).clone_url == url
            dest = str(tmp_path / "clones" / str(n))
            assert gitsig.fetch(gitsig.locate(url), dest) == tip                                    # the first clone
            write(str(tmp_path / folder), TABLE + row(folder, 4))
            second = devtools.commit(str(tmp_path / folder), "second", ssh_seed=A)
            assert gitsig.fetch(gitsig.locate(url), dest) == second                                 # and each fetch after it
    finally:
        served.close()


# ---------------------------------------------------------------- a Trust's address (CR1 #228)
OPTIONS = ["--upload-pack=touch {marker};:", "-c", "-ucore.sshCommand=touch {marker}", " --template={marker}",
           "ext::sh -c 'touch {marker}'", "ext::touch%20{marker}", "fd::3", "ssh://-oProxyCommand=touch%20{marker}/x",
           "-oProxyCommand=x@example.org:r.git", "ftp://example.org/reviews.git", "https://", "https:// example.org/r", "", "  ", None,
           # an SSH address git reads as another host's than the one it starts with (#881's review, B4-2): git takes the
           # first "@[" anywhere for a host in brackets, with its port, and reads an ssh:// URL's %40 and %5B as "@" and "["
           "git@example.org:jo/x@[evil.example]:y", "ssh://git@example.org/x@[evil.example]/y", "ssh://example.org/x@[evil.example]/y",
           "ssh://git@example.org/x@[evil.example:2222]/y", "ssh://example.org/x@[evil.example:2222]/y", "ssh://[::1]/x@[evil.example]/y",
           "ssh://example.org/x%40%5Bevil.example%5D/y", "ssh://example.org/x%40[evil.example]/y", "ssh://example.org/x@%5bevil.example]/y",
           # and what ends ssh's host argument in "@evil.example", or changes its host or port, in a URL's host part
           "ssh://example.org?@evil.example/x", "ssh://example.org#@evil.example/x", "ssh://example.org\\@evil.example/x",
           "ssh://example.org%40evil.example/x", "ssh://example.org:22@evil.example/x", "ssh://git@example.org@evil.example/x",
           "ssh://example.org%3A2222/x", "ssh://%65vil.example/x", "ssh://[evil.example]/x", "ssh://[evil.example:2222]/x",
           "ssh://example.org:99999/x", "ssh://example.org:+22/x", "ssh://example.org:/x", "ssh://git@[::1]x/y", "ssh://example.org",
           # a URL's path with a control character written as git reads it
           "ssh://example.org/jo/x%0Ay", "ssh://example.org/jo/x%00y", "ssh://example.org/jo/x%7f"]


def faults_of(url):
    """The faults an address is refused with (R7.6.1), each by its code: `locate` raises an AddressError that holds
    them, and its own text is the message that stands apart from the field. Tests tell faults apart by their
    codes, and take the words a place shows from the code's (`address_words`), so the words can change
    with no test changing."""
    with pytest.raises(gitsig.AddressError) as e:
        gitsig.locate(url)
    found = e.value.faults
    assert found and found == gitsig.address_faults(url.strip() if isinstance(url, str) else "") and set(found) <= set(address_words()), found
    assert str(e.value) == apart(found) and len(set(found)) == len(found)
    return found


def address_words():
    """Each fault's words after its label, by its code, as R7.6.1 lists them. They are the one table's
    (`wording.TABLE`, which `gitsig` and every place that tells a fault make their text from): a fault's text there
    starts with the label it is given, and what follows is the fault's own."""
    words = {}
    for code in wording.codes("address-"):
        line = wording.say(code, label="\0")
        assert line.startswith("\0 ") and "\0" not in line[1:], code
        words[code] = line[2:]
    return words


def under_the_field(faults):
    """Add trust's message for an address with these faults: each a line, after the field's own word."""
    return "\n".join(f"Address {address_words()[fault]}" for fault in faults)


def apart(faults):
    """...and where it stands apart from the field (a Trust's problem): each a line, after the label that says whose."""
    return "\n".join(f"Trust address {address_words()[fault]}" for fault in faults)


def in_an_import(faults):
    """...and in an import's problem, which is one line."""
    return "; ".join(f"Trust address {address_words()[fault]}" for fault in faults)


def read_as_an_address(url):
    """Whether `url` has the start of one of the three forms, told here apart from the code: a scheme in whatever
    letters, or a user before an "@" with no "/", ":" or "\\" in it."""
    u = url.strip() if isinstance(url, str) else ""
    return u.lower().startswith(("https://", "ssh://")) or bool(re.match(r"[^@/:\\]+@", u))


@pytest.mark.parametrize("url", OPTIONS)
def test_an_address_git_would_read_as_something_else_is_refused(url, tmp_path):
    # R7.6.1: a Trust is a git repository URL. An option, a helper to run and a transport AppKata doesn't use aren't
    url = url.format(marker=tmp_path / "marker") if url else url
    found = faults_of(url)
    # (refused as it is read, whatever it ends in: none of them is given to git with `.git` after it either)
    for u in (url or "", (url or "").strip() + ".git"):
        assert not gitsig.https_target(u) and not gitsig.ssh_target(u), u
    if not (url or "").strip():
        assert found == [gitsig.REQUIRED]
    else:
        assert (found[0] == gitsig.A_FORM) == (not read_as_an_address(url)), found


# CR1 #925 (#881's pass 5, D5-3): an SSH address that the strict reading refuses was told "it is an https or ssh URL
# of a git repository, or the short SSH form with its user; for a short form without one, add the user or write an
# ssh:// URL", also when it was an ssh:// URL, or a short form with its user: advice nobody could follow, and no
# word of what was refused. How it slipped past: B4-2's fix added refusals and every test of a refusal asserted the
# one message there was. The class is "a refusal that says what another refusal is about", so each refused
# address is now held to the faults it has and no other, and the ones the finding names are here.
@pytest.mark.parametrize("url, faults", [
    ("ssh://jo+x@example.org/jo/r.git", ["A_USER"]), ("ssh://example.org:99999/jo/r.git", ["A_PORT"]),
    ("git@example.org:jo/x@[a]/r.git", ["NO_HOST_IN_BRACKETS_AFTER_ITS_HOST"]), ("jo+x@example.org:jo/r.git", ["A_USER"]),
    ("git@example.org:-x.git", ["A_SHORT_PATHS_START"]), ("git@example.org:a://b.git", ["NO_SCHEME_IN_A_SHORT_PATH"]),
    ("ssh://example.org", ["A_PATH", "A_ROOT"]), ("git@[example.org]:jo/r.git", ["AN_SSH_HOST"]), ("git@example.org", ["A_SHORT_PATH", "A_ROOT"]),
    ("git@example.org/jo/r.git", ["A_SHORT_PATH"]), ("ssh://münchen.example/jo/r.git", ["AN_SSH_HOST"])])
def test_an_ssh_address_that_is_refused_is_told_each_fault_it_has_at_each_place_an_address_comes_from(url, faults, env):
    from appkata_core import transfer
    repo, db, root = env
    said = [getattr(gitsig, name) for name in faults]
    assert faults_of(url) == said
    p = sync.preview_trust(Http(), url)
    assert p.faults == said and p.error == under_the_field(said)                               # the Add trust dialog
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": url, "name": "Reviews", "authorities": []}]}, root)
    assert out["problems"] == ["Reviews: " + in_an_import(said)]                                   # an import's problem
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)", (url, "r", "AppKata.md", 1, "", "")).lastrowid
    sync.sync_trust(db, Http(), tid, root)
    assert db.one("SELECT problem_detail FROM trusts WHERE id=?", (tid,))["problem_detail"] == apart(said)        # a Trust's row
    # an address of no such shape is told which starts an address has, and what holds of any address
    for other in ("example.org:jo/r.git", "@example.org:jo/r.git", "http://example.org/r.git"):
        assert faults_of(other) == [gitsig.A_FORM]
    assert faults_of("http://example.org/r") == [gitsig.A_FORM, gitsig.A_ROOT]


# The short form with a host that is an IPv6 address, in brackets as git wants it (#881's review, C3-1): R7.6.1 takes
# the short form with its user, and this one was refused with "add the user". What git makes of each is below.
IPV6_SHORT = {"git@[::1]:jo/reviews.git": ("git@::1", "jo/reviews.git"), "jo@[2001:db8::1]:reviews.git": ("jo@2001:db8::1", "reviews.git"),
              "git@[::ffff:192.0.2.1]:r.git": ("git@::ffff:192.0.2.1", "r.git"), "git@[::1]:/srv/git/reviews.git": ("git@::1", "/srv/git/reviews.git"),
              "git@[2001:DB8:0:0:0:0:0:1]:~/reviews.git": ("git@2001:DB8:0:0:0:0:0:1", "~/reviews.git")}


def whole(path, text, mode=0o644):
    """Write a stand-in so that a call beside this one never starts it half written."""
    part = path.with_name(f"{path.name}.{threading.get_ident()}")
    part.write_text(text)
    part.chmod(mode)
    os.replace(part, path)


_one_writer = threading.Lock()


def ssh_stand_in(folder):
    """The command of a stand-in for ssh in `folder`, which writes down what it was started with (in the file
    `SEEN` names) and connects to nothing; the stand-in is made if the folder has none. A shell script where
    there is a shell, as it is started once an address and a Python one cost a tenth of a second each (#881's
    review, D5-2).

    It is written once, by one caller, whatever calls start together. Each call of given_to_ssh wrote it where it
    found none, and the test that asks git four addresses at a time had four threads find none and write it, each
    over the others'. On Windows a file can't be replaced while a program has it open, and git had started the
    first one's Python on it by then: "PermissionError: [WinError 5] Access is denied: 'ssh.py.3972' -> 'ssh.py'",
    now and then (#1057's Windows VM run on d815afc). How it slipped past: POSIX replaces a file a program has
    open, so the race showed nowhere else, and on Windows only when the threads met. The class is a file every
    caller makes for itself where they share it."""
    import sys
    with _one_writer:
        if os.name == "nt":
            stand_in = folder / "ssh.py"
            if not stand_in.exists():
                # (written as UTF-8, and read so below: in Windows' own code page a user or a host of another script
                # couldn't be written at all, the file stayed empty, and the tests of such addresses failed there on
                # an answer of no words: #1042's Windows VM run, item 5; CR1 #1058)
                whole(stand_in, "import os, sys\nopen(os.environ['SEEN'], 'w', encoding='utf-8').write('\\0'.join(sys.argv[1:]))\nsys.exit(1)\n")
            return f'"{sys.executable}" "{stand_in}"'.replace("\\", "/")
        stand_in = folder / "ssh.sh"
        if not stand_in.exists():
            whole(stand_in, '#!/bin/sh\nfor a in "$@"; do printf \'%s\\0\' "$a"; done > "$SEEN"\nexit 1\n', 0o755)
        return f'"{stand_in}"'


def given_to_ssh(url, folder):
    """What git starts ssh with for the address `url`, None when it starts none: `git ls-remote` with a stand-in for
    ssh that writes down what it was started with and connects to nothing (ssh_stand_in). git reads the text itself
    (connect.c), before anything of the platform's is asked. Each call writes to a file of its own, so calls can
    run side by side."""
    import uuid
    seen = folder / f"seen-{uuid.uuid4().hex}"
    command = ssh_stand_in(folder)
    env = {**os.environ, "GIT_SSH_COMMAND": command, "GIT_SSH_VARIANT": "ssh", "GIT_TERMINAL_PROMPT": "0", "SEEN": str(seen)}
    subprocess.run(["git", "ls-remote", "--", url], env=env, capture_output=True, timeout=60)
    if not seen.exists():
        return None
    text = seen.read_text(encoding="utf-8")
    seen.unlink()
    return text.rstrip("\0").split("\0") if os.name != "nt" else text.split("\0")


def test_the_stand_in_for_ssh_is_written_once_whatever_calls_start_together(tmp_path, monkeypatch):
    import sys
    from concurrent.futures import ThreadPoolExecutor
    wrote, real, together = [], whole, threading.Barrier(4)

    def watched(path, text, mode=0o644):
        wrote.append(path.name)
        # Every caller that got as far as writing waits here for the others. Where each writes for itself all four
        # arrive, and go on to write over one another. Where one writes, it waits alone: a wait for what must
        # not come, which is the one place a test waits out a length of time.
        with contextlib.suppress(threading.BrokenBarrierError):
            together.wait(1)
        real(path, text, mode)
    monkeypatch.setattr(sys.modules[__name__], "whole", watched)
    with ThreadPoolExecutor(4) as pool:
        commands = list(pool.map(lambda _: ssh_stand_in(tmp_path), range(4)))
    name = "ssh.py" if os.name == "nt" else "ssh.sh"
    assert wrote == [name] and len(set(commands)) == 1 and str(tmp_path / name).replace("\\", "/") in commands[0]
    assert sorted(os.listdir(tmp_path)) == [name]                 # and no part of another's left beside it
    # a call after it finds the one that is there, and git is started with it
    assert given_to_ssh("git@example.org:jo/reviews.git", tmp_path)[-2:] == ["git@example.org", "git-upload-pack 'jo/reviews.git'"]
    assert wrote == [name]


@pytest.mark.parametrize("url", list(IPV6_SHORT) + ["git@example.org:jo/reviews.git", "git@c:jo/reviews.git"])
def test_git_reads_the_short_form_with_a_user_as_an_ssh_address(url, tmp_path):
    # What `locate` takes is what git is given, so git's own reading is asked: `git ls-remote` starts ssh for that
    # user and host (the brackets off) and asks for that path.
    assert gitsig.locate(url).clone_url == url
    args = given_to_ssh(gitsig.locate(url).clone_url, tmp_path)
    user_host, path = IPV6_SHORT.get(url) or url.split(":", 1)
    assert args[-2:] == [user_host, f"git-upload-pack '{path}'"] and "-p" not in args, args


# CR1 #924 (#881's pass 5, D5-1). `git clone` looks for its repository argument as a path first, and reads it as a URL
# only when there is no such path; AppKata ran the first clone in its own working directory. So with a repository in
# a folder named `git@example.org:jo` where AppKata was started, the Trust at that address was read from this
# computer, no ssh started, though R7.6.1 says an SSH address is fetched from the host it starts with and that a
# folder is refused. How it slipped past: the test of git's reading asks `git ls-remote`, which has no such lookup.
# The class is B4-2's, an address git reads otherwise than AppKata; here git is asked as `fetch` asks it.
@pytest.mark.skipif(os.name == "nt", reason="a folder's name can't hold ':' on Windows")
@pytest.mark.parametrize("url, folder", [("git@example.org:jo.git", "git@example.org:jo.git"), ("ssh://example.org/jo.git", "ssh:/example.org/jo.git")])
def test_the_first_clone_reads_an_ssh_address_as_an_address_whatever_folder_is_where_appkata_runs(tmp_path, monkeypatch, url, folder):
    here = tmp_path / "here"
    local = here / folder
    os.makedirs(local)
    subprocess.run(["git", "init", "-q", "-b", "main", str(local)], check=True)
    write(str(local), TABLE + row("Local", 5))
    devtools.commit(str(local), "a repository of this computer's", ssh_seed=A)
    seen = tmp_path / "seen"
    whole(tmp_path / "ssh.sh", '#!/bin/sh\nfor a in "$@"; do printf \'%s\\0\' "$a"; done > "$SEEN"\nexit 1\n', 0o755)
    for name, value in (("GIT_SSH_COMMAND", f'"{tmp_path / "ssh.sh"}"'), ("GIT_SSH_VARIANT", "ssh"), ("SEEN", str(seen))):
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(here)
    dest = str(tmp_path / "data" / "trust")
    with pytest.raises(gitsig.GitError):                # the stand-in for ssh connects to nothing
        gitsig.fetch(gitsig.locate(url), dest)
    assert not os.path.exists(dest)                     # it was a clone of the folder, with the folder's path as its origin
    assert seen.read_text(encoding="utf-8").rstrip("\0").split("\0")[-2:] == ["git@example.org" if "@" in url else "example.org", "git-upload-pack 'jo.git'" if "@" in url else "git-upload-pack '/jo.git'"]
    assert os.getcwd() == str(here) and not os.path.exists(dest + ".tmp")


# The class of B4-2 (#881's review) is an SSH address that git reads as another host's than its reader does. One
# string was found; the class is held by asking git about every address `locate` takes out of the ones below,
# which are put together from each way git's reading (connect.c) leaves the text's: a later "@[" with or without
# a port, percent-encoded characters in a URL, and what a URL's host part may end in before the first "/".
# (a port of thousands of digits: Python reads no number of more than 4,300 digits, and git and ssh read this one as 22)
LONG_22, LONG_NO_PORT = ":" + "0" * 4400 + "22", ":" + "9" * 4400
SSH_USERS = ["", "git@", "jo.b-c@"]
SSH_HOSTS = ["example.org", "reviews", "[::1]", "[2001:db8::1]", "[evil.example]"]
SSH_AFTER_HOST = ["", ":2222", ":022", ":000022", ":0000000022", ":65535", ":65536", ":99999", ":+22", ":0x16", ":", "?@evil.example", "#@evil.example", "\\@evil.example", "@evil.example",
                  "%40evil.example", ":22@evil.example", "%2F@evil.example", "%3A2222", "@[evil.example]", "@[evil.example:2222]", LONG_22, LONG_NO_PORT]
# (each path a repository's root, which ends in `.git`: R7.6.1)
SSH_PATHS = [path if path.endswith(".git") else path + ".git" for path in [
             "jo/reviews.git", "~jo/reviews", "a@b/x.git", "x@evil.example:y", "x[evil.example]/y", "my%20reviews", "x%2540%255Bevil.example%255D/y",
             "x@[evil.example]/y", "x@[evil.example]:y", "x@[evil.example:2222]/y", "x/@[::1]:y", "x%40%5Bevil.example%5D/y",
             "x%40[evil.example:2222]/y", "x@%5bevil.example%5d:y",
             # what makes git start no ssh at all for a short form (CR1 #927): a path it takes for an option, and "://"
             # anywhere, before which it looks for a protocol's name
             "-x", "-oProxyCommand=x/y", "a://b", "jo/x://y"]]


def test_git_starts_ssh_for_the_user_host_and_port_an_address_is_read_as(tmp_path):
    # R7.6.1: whatever SSH address a Trust may have, git signs in as the user, at the host and the port, that the
    # address starts with. Each one `locate` takes is given to git, and what git starts ssh with is held to the
    # pieces the address was made of, and to `gitsig.ssh_target`, AppKata's own reading of it.
    made = [(user, host, after, path, form) for user in SSH_USERS for host in SSH_HOSTS for after in SSH_AFTER_HOST
            for path in SSH_PATHS for form in ("ssh://{}{}{}/{}", "{}{}{}:{}")
            if user or not after.startswith("@")]              # (with no user before it, "host@" is the user)
    taken, wrong = [], []
    for user, host, after, path, form in made:
        url = form.format(user, host, after, path)
        try:
            assert gitsig.locate(url).clone_url == url
        except gitsig.GitError:
            continue
        port = after[1:] if form.startswith("ssh") and after[1:].isdigit() else ""
        taken.append((url, (user[:-1], host.strip("[]"), port)))         # as its reader has it: what it starts with
    # git is asked about each, four at a time (D5-2: one at a time, under CI's coverage, took 104 s); the stand-in
    # for ssh that the four share is made first, before any of them starts
    from concurrent.futures import ThreadPoolExecutor
    ssh_stand_in(tmp_path)
    with ThreadPoolExecutor(4) as pool:
        asked = list(pool.map(lambda url: given_to_ssh(url, tmp_path), [url for url, _ in taken]))
    for (url, read), args in zip(taken, asked):
        given = args and (args[-2].rpartition("@")[0], args[-2].rpartition("@")[2], args[args.index("-p") + 1] if "-p" in args else "")
        if given != read:              # (ssh takes what follows the last "@" of its argument for the host)
            wrong.append((url, given))
    assert not wrong, wrong
    for url, read in taken:
        assert gitsig.ssh_target(url) == read, url
    # and the ones that are taken: each user, each kind of host, a port, an "@" in the path that starts no bracket
    for url in ("ssh://example.org/jo/reviews.git", "ssh://git@example.org:2222/~jo/reviews.git", "ssh://jo.b-c@[2001:db8::1]:022/a@b/x.git",
                "ssh://[::1]/my%20reviews.git", "git@reviews:x@evil.example:y.git", "jo.b-c@[::1]:x[evil.example]/y.git", "git@example.org:2222:a@b/x.git",
                "ssh://git@example.org/x%2540%255Bevil.example%255D/y.git"):
        assert url in dict(taken), url
    # a port is a number up to 65535 however many digits write it (CR1 #928): git reads it as a number, and so does ssh
    for url, port in (("ssh://example.org:000022/jo/reviews.git", "000022"), ("ssh://git@[::1]:0000000022/jo/reviews.git", "0000000022"),
                      ("ssh://example.org:65535/jo/reviews.git", "65535"), (f"ssh://git@example.org{LONG_22}/jo/reviews.git", LONG_22[1:])):
        assert url in dict(taken) and gitsig.ssh_target(url)[2] == port, url
    assert not any(LONG_NO_PORT in url for url, _ in taken if url.startswith("ssh://"))
    assert not any(":65536" in url or ":99999" in url for url, _ in taken if url.startswith("ssh://"))
    # (a URL's path may start with "-" or hold "://": git starts ssh for it; the short form's may not)
    assert "ssh://example.org/-x.git" in dict(taken) and "ssh://example.org/a://b.git" in dict(taken)
    assert not any(url in dict(taken) for url in ("git@example.org:-x.git", "git@example.org:a://b.git", "git@example.org:jo/x://y.git"))
    assert len(taken) > 150 and all("evil.example" not in read[1] for _, read in taken), len(taken)
    assert gitsig.ssh_target("https://example.org/jo/reviews.git") is None
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("An SSH address is fetched from the host it starts with, as the user and at the port it names there: git takes the first "
            "`@[` anywhere in an address for the start of a host in brackets, and reads the percent-encoded characters of an "
            "`ssh://` URL as the characters themselves, so an address is refused when its user or host is spelled with anything but "
            "letters, digits, `.`, `-` and `_` (a host that is an IPv6 address in brackets apart), when its port isn't a number up "
            "to 65535, when what follows the host has `@[`, in an `ssh://` URL written as `%40%5B` too, and when an `ssh://` URL "
            "has a percent-encoded control character.") in r


# CR1 #923 (#881's round 4), a check: B4-2 held an SSH address to the user, host and port git reads, and an `https://`
# address had no such rule: the pattern took any text after the scheme. So git was asked, through a stand-in for a
# proxy that writes down which host it is told to connect to: `https://example.org@evil.example/x`,
# `https://example.org\@evil.example/x`, `https://example.org:443@evil.example/x` and `https://example.org%2F@evil.example/x`
# reach evil.example, `https://%65vil.example/x` too, and `https://example.org%2eevil.example/x` reaches
# example.org.evil.example. The class is B4-2's, an address git reads as another host's than its reader does, and
# it is held the same way: every https address `locate` takes, out of the ones put together below, is given to
# git, and where git connects is held to `gitsig.https_target`.
HTTPS_USERS = ["", "git@", "jo.b-c@", "example.org@", "user:pw@", "jo+x@", "@"]
# (a host written with letters outside ASCII is taken on purpose, and git fetches from its IDNA form: #945's review,
# FWC-2, the owner's decision 19: A. The second is written with full-width letters, which IDNA maps to plain ones.)
# (and two that IDNA 2003 and IDNA 2008 read apart, which are refused: B4-4)
HTTPS_HOSTS = ["example.org", "127.0.0.1", "exa_mple.org", "[2001:db8::1]", "[evil.example]", "%65vil.example", "münchen.example",
               "ｅxample.org", "straße.example", "ὀδός.example"]
HTTPS_AFTER_HOST = ["", ":8443", ":000443", ":65535", ":65536", ":+443", ":", "?@evil.example", "#@evil.example", "\\@evil.example", "@evil.example",
                    "%40evil.example", ":443@evil.example", "%2F@evil.example", "%2eevil.example", "%5c@evil.example", "%23@evil.example",
                    "\\.evil.example", "%3A8443", LONG_22, LONG_NO_PORT]
HTTPS_PATHS = ["/jo/x@evil.example/y@evil.example.git", "/jo/x@evil.example/y?b#c@evil.example.git", "/r.git", ""]


def asked_to_connect(url):
    """The host and port git asks a proxy to connect to for an https address, as "host:port", None when it asks for
    none: `git ls-remote` with a stand-in for the proxy that writes down its first line and refuses."""
    import socket
    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(1)
    proxy.settimeout(30)
    seen = []

    def answer():
        try:
            conn, _ = proxy.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(10)
            try:
                seen.append(conn.recv(4096).decode("latin-1").split("\r\n")[0])
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
    waiting = threading.Thread(target=answer, daemon=True)
    waiting.start()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "NO_PROXY": "", "no_proxy": ""}
    subprocess.run(["git", "-c", f"http.proxy=http://127.0.0.1:{proxy.getsockname()[1]}", "ls-remote", "--", url], env=env,
                   capture_output=True, timeout=60)
    # Where git asked for nothing the stand-in still waits: it is woken, and has ended before its socket is closed. Closed
    # first, it waited its 15 seconds out, on a number that the next socket opened here, another host's stand-in when
    # hosts are asked about side by side, may be given
    with contextlib.suppress(OSError):
        proxy.shutdown(socket.SHUT_RDWR)
    waiting.join(15)
    proxy.close()
    m = re.match(r"CONNECT (\S+) HTTP/", seen[0]) if seen else None
    return m.group(1) if m else None


def test_git_connects_to_the_host_and_port_an_https_address_is_read_as(tmp_path):
    made = [user + host + after + path for user in HTTPS_USERS for host in HTTPS_HOSTS for after in HTTPS_AFTER_HOST for path in HTTPS_PATHS]
    taken = []
    for rest in made:
        try:
            assert gitsig.locate("https://" + rest).clone_url == "https://" + rest
        except gitsig.AddressError as e:
            # (what follows the host is refused for itself, whatever stands before it: a `?` and a `#`, #1042's review
            # P1-C151, and no path at all)
            assert gitsig.https_target("https://" + rest) is None or set(e.faults) <= {gitsig.NO_QUERY, gitsig.NO_FRAGMENT, gitsig.A_PATH, gitsig.A_ROOT}, rest
            continue
        taken.append("https://" + rest)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        asked = list(pool.map(asked_to_connect, taken))
    wrong = []
    for url, connect in zip(taken, asked):
        user, host, port = gitsig.https_target(url)
        # as IDNA maps it: IDNA 2003 here, which is git's name too for every host that is taken (B4-4, and the test below)
        host = host if host.isascii() else host.encode("idna").decode("ascii")
        if connect is None or connect.rpartition(":")[0].strip("[]") != host or int(connect.rpartition(":")[2]) != int(port.lstrip("0") or 0 if port else 443):
            wrong.append((url, connect))
    assert not wrong, wrong[:20]
    # and the ones that are taken: each user that is one, each kind of host, a port, an "@" after the first "/"
    long = "/jo/x@evil.example/y@evil.example.git"
    for url in ("https://example.org/r.git", "https://git@example.org:8443" + long, "https://jo.b-c@[2001:db8::1]:000443/r.git",
                "https://127.0.0.1:65535" + long, "https://exa_mple.org/r.git", "https://example.org@127.0.0.1/r.git",
                f"https://git@example.org{LONG_22}/r.git", "https://münchen.example" + long, "https://git@ｅxample.org:8443/r.git"):
        assert url in taken, url
    # where git connects for a host outside ASCII is its IDNA form, which the loop above held each one to
    assert dict(zip(taken, asked))["https://münchen.example/r.git"] == "xn--mnchen-3ya.example:443"
    assert dict(zip(taken, asked))["https://ｅxample.org:8443/r.git"] == "example.org:8443"
    assert gitsig.https_target("https://münchen.example:8443/x") == ("", "münchen.example", "8443")         # as written
    assert not any(LONG_NO_PORT in url for url in taken) and not any(gitsig.https_target(url)[1] in ("straße.example", "ὀδός.example") for url in taken)
    # what stands before an "@" is the user, as in an SSH address, and never part of where it is fetched from: with
    # no user written, no address taken is fetched from the host that is named after the first one
    assert gitsig.https_target("https://example.org@evil.example") == ("example.org", "evil.example", "")
    assert len(taken) > 60 and not any("evil.example" in gitsig.https_target(url)[1] for url in taken if not gitsig.https_target(url)[0])
    assert gitsig.https_target("ssh://example.org/jo/reviews.git") is None and gitsig.https_target("https://example.org:8443/x") == ("", "example.org", "8443")
    # (an address with no path names who and where, and is no Trust's: it has a path, which ends in `.git`)
    assert faults_of("https://example.org") == [gitsig.A_PATH, gitsig.A_ROOT] and faults_of("https://example.git") == [gitsig.A_PATH]
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("An `https` address is read the same way: `https://`, a user if it has one, the host and a port if it has one, each spelled "
            "as an SSH address's, and then `/` and the path.") in r and "no password" in r
    assert ("where it is one name in every reading of IDNA, and the address is fetched from that name's IDNA form "
            "(`https://münchen.example/reviews.git` from `xn--mnchen-3ya.example`).") in r


@pytest.mark.parametrize("url, faults", [
    ("https://example.org@evil.example:99999/x.git", ["A_PORT"]), ("https://user:pw@example.org/x.git", ["NO_PASSWORD"]),
    ("https://example.org%2eevil.example/x.git", ["AN_HTTPS_HOST"]), ("https://%65vil.example/x.git", ["AN_HTTPS_HOST"]),
    ("https://example.org\\@evil.example/x.git", ["A_USER"]), ("https://example.org?@evil.example/x.git", ["A_USER", "NO_QUERY"]),
    ("https://jo+x:pw@evil.example:+443/x.git", ["A_USER", "NO_PASSWORD", "A_PORT"]), ("https://[evil.example]/x.git", ["AN_HTTPS_HOST"]),
    ("https://example.org:/x.git", ["A_PORT"])])
def test_an_https_address_that_is_refused_is_told_each_fault_it_has(url, faults):
    # (a host over one of a name's limits is told that limit, in a message of its own: the test below)
    said = [getattr(gitsig, name) for name in faults]
    assert faults_of(url) == said and gitsig.https_target(url) is None
    p = sync.preview_trust(Http(), url)
    assert p.faults == said and p.error == under_the_field(said)


# P1-3 and P2-1 (#965's review, passes 1 and 2). #953 and #963 gave an https host a name's limits, and the message that
# says what an https address is held to had no word of them: an address that met every point of it was refused with
# it (P1-3, CR1 #925's class). Round 1 added the limits to that one message, which made it 480 characters, shown
# whole by Add trust and quoted by an import for each such Trust: its reader had every rule of an https address to
# go through for the one broken, and of a host in another script it said what isn't so, "at most 253 characters" of
# a host that is 230 as written and 254 in its IDNA form (P2-1). How it slipped past: P1-3's test held the message
# to having each limit's words, and nothing held it to saying which one a given host is over, or to the owner's
# rule for a message (what is wrong, tersely). The class is "a refusal that says a rule and not which part of it
# the text broke", so each limit has a message of its own here, a host just over each one is told that one and
# no other, at `locate`, at Add trust's check and at an import, and for the hosts of every other test's lists:
# one that is told a limit is over it by a count made here, apart from the rule, and a host in ASCII that is
# refused is always told one.
OVER_A_LIMIT = {"253-written": (".".join(["a" * 50] * 5), "address-host-too-long"),
                "253-written-and-a-final-dot": (".".join(["a" * 50] * 5) + ".", "address-host-too-long"),
                "253-written-in-another-script": (".".join(["u\u0308" * 31] * 4 + ["aaa"]), "address-host-too-long"),
                "253-as-sent": (".".join(["ü" * 50] * 4 + ["a" * 26]), "address-host-too-long-in-idna"),
                "a-part-of-64": ("a" * 64 + ".example", "address-host-part-too-long"),
                "a-part-of-64-in-another-script": ("u\u0308" * 32 + ".example", "address-host-part-too-long"),
                "a-part-of-64-as-sent": ("ü" * 58 + ".example", "address-host-part-too-long-in-idna"),
                "an-empty-part": ("a..example", "address-host-part-empty"),
                "an-empty-part-last": ("example.org..", "address-host-part-empty"),
                "an-empty-part-in-another-script": ("münchen..example", "address-host-part-empty")}


@pytest.mark.parametrize("host, said", [pytest.param(*case, id=name) for name, case in OVER_A_LIMIT.items()])
def test_an_https_host_over_a_limit_of_a_name_is_told_that_limit_and_nothing_else_of_its_host(tmp_path, host, said):
    from appkata_core import transfer
    assert said in (gitsig.HOST_TOO_LONG, gitsig.HOST_TOO_LONG_AS_SENT, gitsig.PART_TOO_LONG, gitsig.PART_TOO_LONG_AS_SENT, gitsig.EMPTY_PART)
    # the owner's rule for a message about a value: never the app's name, what a correct one has ("must have ... less
    # than", "must have at least"), never what the host is over
    words = address_words()[said]
    assert len(words) <= 110 and "AppKata" not in words and gitsig._over_a_limit(host) == said
    assert re.fullmatch(r"must have .*(less than (254|64) characters|at least one character).*", words) and " over " not in words
    for url in (f"https://{host}/jo/reviews.git", f"https://git@{host}:8443/jo/Reviews.GIT"):
        assert faults_of(url) == [said] and gitsig.https_target(url) is None
        p = sync.preview_trust(Http(), url)
        assert p.faults == [said] and p.error == under_the_field([said])
    # (with nothing after the host, that too)
    assert faults_of(f"https://{host}") == [said, gitsig.A_PATH, gitsig.A_ROOT]
    db = DB(str(tmp_path / "appkata.db"))
    out = transfer.apply(db, Http(), {"trusts": [{"url": f"https://{host}/jo/reviews.git", "name": "One"}]}, str(tmp_path))
    assert out == {**out, "trusts": 0, "problems": ["One: " + in_an_import([said])]}
    # each other fault the address has is told beside the limit: the scheme in capitals and a password. A host in
    # brackets is no name, and has no limit of one.
    assert faults_of(f"HTTPS://{host}/x.git") == [gitsig.HTTPS_IN_SMALL_LETTERS, said]
    assert faults_of(f"https://jo:pw@{host}/x.git") == [gitsig.NO_PASSWORD, said]
    assert faults_of(f"https://[{host}]/x.git") == [gitsig.AN_HTTPS_HOST]
    # and an SSH address's host has no such limit (P1-7): it is taken, or told what an SSH address's host is
    for url in (f"ssh://git@{host}/x.git", f"git@{host}:jo/reviews.git"):
        if host.isascii():
            assert gitsig.locate(url).clone_url == url
        else:
            assert faults_of(url) == [gitsig.AN_SSH_HOST]
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "an `https` host over one of a name's limits is told that limit and nothing else of its host" in r


# CR1 #975 (#965's pass 3). R7.6.1 named three messages, the SSH one, the https one and a limit's, "that limit and
# nothing else", and went on "Either message says that the scheme is written in small letters": read together, a
# limit's message said only the limit and said the scheme too. How it slipped past: the sentence was written when
# there were two messages, and the third was added before it (7c47251) with no test reading the two together.
# The class is a sentence of a requirement that counts what another has since added to. Each fault has a message
# of its own since the walk thru of Dec 29, so a limit's says nothing of the scheme, the scheme's nothing of a
# limit, and an address with both is told both.
def test_a_limits_message_says_nothing_of_the_scheme_which_has_a_message_of_its_own():
    words = address_words()
    for said in (gitsig.HTTPS_IN_SMALL_LETTERS, gitsig.SSH_IN_SMALL_LETTERS):
        assert "://" in words[said] and "host" not in words[said]
    for said in (gitsig.HOST_TOO_LONG, gitsig.HOST_TOO_LONG_AS_SENT, gitsig.PART_TOO_LONG, gitsig.PART_TOO_LONG_AS_SENT, gitsig.EMPTY_PART):
        assert "small letters" not in words[said] and "://" not in words[said] and "scheme" not in words[said]
    for host, _ in OVER_A_LIMIT.values():
        assert gitsig._over_a_limit(host)
        for scheme in ("HTTPS", "Https", "httpS"):
            assert faults_of(f"{scheme}://{host}/jo/reviews.git") == [gitsig.HTTPS_IN_SMALL_LETTERS, gitsig._over_a_limit(host)]
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "Either message" not in r and all(f'"{words[said]}"' in r for said in (gitsig.HTTPS_IN_SMALL_LETTERS, gitsig.SSH_IN_SMALL_LETTERS))


# CR1 #972 (#965's pass 3). The message's rule made a part's IDNA form by nameprep and Punycode, and the codec that
# refuses the host has two more steps (`ToASCII`): a part that starts `xn--` and isn't in ASCII has no form, and
# neither has one nameprep maps to nothing. Each was measured by a form made up for it, so a host over no limit,
# refused for having no IDNA form, was told a limit "in its IDNA form". How it slipped past: the test below held
# the two "in its IDNA form" messages to the codec's refusing the host, which is so of every host with no form,
# and none of its parts was one of these. The class is "the message's rule counts what the refusing rule doesn't",
# so the test counts each limit by the codec's own form of each part and its own reason for having none, and
# every host is told exactly what that count says: these, with the parts of them among the 1,000.
NO_IDNA_FORM = {"an-xn-part-outside-ascii-of-63": ("xn--" + "ü" * 59 + ".example", 71),
                "xn-parts-outside-ascii-of-224": (".".join(["xn--" + "ü" * 40] * 5), 224),
                "a-part-mapped-to-nothing-of-234": (".".join(["ü" + "a" * 55] * 3 + ["\u00ad", "a" * 61]), 234),
                "a-part-mapped-to-nothing-beside-a-long-one": ("\u00ad." + "ü" * 58 + ".example", 68)}


@pytest.mark.parametrize("host, length", [pytest.param(*case, id=name) for name, case in NO_IDNA_FORM.items()])
def test_an_https_host_with_a_part_that_has_no_idna_form_is_told_no_limit_in_that_form(host, length):
    assert len(host) == length and max(map(len, host.split("."))) <= 63
    with pytest.raises(UnicodeError) as e:
        host.encode("idna")
    assert e.value.reason in ("Label starts with ACE prefix", "label empty")
    assert gitsig._over_a_limit(host) == ""
    assert faults_of(f"https://{host}/jo/reviews.git") == [gitsig.AN_HTTPS_HOST]


# CR1 #973 (#965's pass 3). The message's rule split a host at the four dots Python's codec ends a part at, and the
# rule that refuses reads `.` alone as a dot: `。`, `．` and `｡` are characters to it, of no host. So a host that
# starts with one was told "two dots with nothing between them", of one dot with nothing before it, where what is
# wrong is the character. How it slipped past: #972's, from the other side: the test split a host as the message's
# rule did. The class is the same, and the count below splits at `.` as the refusing rule does. A host told the 253
# as it is written is over it with those characters counted as the characters they are.
#
# #1011's review, P1-4 (the owner's answer, B). That left one limit told by a count the refusing rule doesn't make:
# a part's 63 as it is written was counted between `.` alone, and the rule's own 63 (`http._idna`) is counted between
# all four dots. So 40 `a`, `。` and 23 `a` was told "a part ... is over 63 characters", and the rule refuses it for
# its `。` alone: with `.` in its place the host is taken. A part's 63 as written is told where the rule counts it,
# and that host is told what an https address is held to. How it slipped past: each test of a limit's message has
# a count of its own beside the message's, and #973 moved both to `.` together; none asked the rule. The class is
# "a message's reason that isn't the refusal's", and its test is the invariant after the count's, which asks the
# rule itself, piece by piece, whether it refuses a host for the limit the host is told.
IDNA_DOTS = {"first": ("。example.org", ""), "first-full-width": ("．example.org", ""), "first-half-width": ("｡example.org", ""),
             "first-in-a-part": ("a.。b.example", ""), "two-together": ("a。。b.example", ""), "last": ("example.org。", ""),
             "after-a-name-of-253": (".".join(["a" * 50] * 4 + ["a" * 49]) + "。", "HOST_TOO_LONG"),
             "in-a-part-of-64": ("a" * 40 + "。" + "a" * 23 + ".example", ""),
             "beside-a-part-of-64": ("a" * 64 + "。b.example", "PART_TOO_LONG"),
             "in-a-part-of-63-that-would-be-64-as-sent": ("ü" * 57 + "。.example", ""),
             "a-real-empty-part-beside-one": ("a..。b.example", "EMPTY_PART")}


@pytest.mark.parametrize("host, limit", [pytest.param(*case, id=name) for name, case in IDNA_DOTS.items()])
def test_an_https_host_with_another_of_idnas_dots_is_told_a_limit_only_as_the_rule_reads_its_parts(host, limit):
    said = getattr(gitsig, limit) if limit else ""
    assert gitsig._HOST.fullmatch(host) and gitsig._over_a_limit(host) == said
    assert faults_of(f"https://{host}/jo/reviews.git") == [said or gitsig.AN_HTTPS_HOST]
    assert faults_of(f"https://{host}") == [said or gitsig.AN_HTTPS_HOST, gitsig.A_PATH, gitsig.A_ROOT]


# CR1 #1013 (#1011's pass 1). The name's 253 in its IDNA form was counted with that form's final dot left out only
# where the host's last part is empty, and the rule that refuses (`http._a_name_as_sent`) leaves a final dot out
# whatever made it: nameprep makes `co.` of `㏇` and `..` of `‥`. So a host whose last part is `㏇`, 254 characters
# in its IDNA form and 253 by the rule's count, was told "in its IDNA form" a limit the rule doesn't refuse it for;
# the rule refuses it for the `㏇`. How it slipped past: the count beside the message's joined the parts' forms the
# same way, and none of the 1,000 hosts ends in such a part at the boundary, so the invariant after it, which asks
# the rule, never met one. The class is #1011's "a message's reason that isn't the refusal's", at a boundary no
# host drew: these hosts stand at 253 and 254 by the rule's count, and are among the hosts both tests ask.
def _ending(last, n):
    return ".".join(["a" * 63] * 3 + ["b" * n, last])


A_DOT_NAMEPREP_MADE = {"co-at-252": (_ending("㏇", 57), 251, 253, ""), "co-at-253": (_ending("㏇", 58), 252, 254, ""),
                       "co-at-254": (_ending("㏇", 59), 253, 255, "HOST_TOO_LONG_AS_SENT"),
                       "co-and-a-written-dot-at-253": (_ending("㏇", 57) + ".", 252, 254, ""),
                       "co-and-a-written-dot-at-254": (_ending("㏇", 58) + ".", 253, 255, "HOST_TOO_LONG_AS_SENT"),
                       "two-dots-at-253": (_ending("‥", 59), 253, 254, ""), "two-dots-at-254": (_ending("‥", 60), 254, 255, "HOST_TOO_LONG"),
                       "two-dots-and-a-written-dot-at-254": (_ending("‥", 59) + ".", 254, 255, "HOST_TOO_LONG_AS_SENT"),
                       "co-inside-at-254": (_ending("㏇.b", 57), 253, 255, "HOST_TOO_LONG_AS_SENT")}


@pytest.mark.parametrize("host, written, form, limit", [pytest.param(*case, id=name) for name, case in A_DOT_NAMEPREP_MADE.items()])
def test_a_host_whose_idna_form_ends_in_a_dot_nameprep_made_is_told_253_in_that_form_as_the_rule_counts_it(host, written, form, limit):
    from appkata_core import http
    sent = http._idna(host)
    assert (len(host), len(sent)) == (written, form) and sent == host.encode("idna").decode("ascii")
    said = getattr(gitsig, limit) if limit else ""
    assert gitsig._over_a_limit(host) == said
    # the rule's own count of the form, one final dot apart and no second one: over 253 exactly where the host is told so
    if limit != "HOST_TOO_LONG":
        assert (len(sent) - sent.endswith(".") > http._LONGEST_NAME) == (limit == "HOST_TOO_LONG_AS_SENT")
    assert faults_of(f"https://{host}/jo/reviews.git") == [said or gitsig.AN_HTTPS_HOST]         # (refused either way: `㏇` and `‥` are no letters)


def hosts_the_count_draws():
    """The hosts the two tests below ask: each part alone and each pair of parts, each part four times before a last
    one that brings the whole to either side of 253, and the hosts of every other test of an https host's limits,
    all with and without a final dot where the pattern takes them."""
    parts = ["a", "a" * 63, "a" * 64, "A" * 64, "", "xn--tda", "ü", "ü" * 57, "ü" * 58, "u\u0308" * 31, "u\u0308" * 32, "ａ" * 60, "a" * 50, "ü" * 50, "ß", "a-",
             "\u0301a", "exa⒈", "xn--abc", "\u00ad", "‥", "xn--" + "ü" * 59, "xn--" + "ü" * 40, "XN--ü", "ü" + "a" * 55, "a" * 61, "a\u00ad",
             "\u00ad" * 63, "ß" * 40, "。example", "a。", "。", "a．b", "a｡b", "ü" * 56 + "。", "a" * 60 + "。" + "a" * 60, "a" * 64 + "｡a", "a．" + "a" * 64]
    hosts = {".".join(c) + end for k in (1, 2) for c in __import__("itertools").product(parts, repeat=k) for end in ("", ".")}
    hosts |= {".".join([p] * 4 + [last]) + end for p in parts for last in ("a" * 25, "a" * 26, "a" * 49, "a" * 50, "aaa", "a" * 9) for end in ("", ".")}
    hosts |= {h for case in OVER_A_LIMIT.values() for h in case[:1]} | set(HOSTS_OF_OTHER_SCRIPTS) | set(HOSTS_NO_TRUST_CAN_HAVE)
    hosts |= {h for case in NO_IDNA_FORM.values() for h in case[:1]} | {h for case in IDNA_DOTS.values() for h in case[:1]}
    hosts |= {case[0] for case in A_DOT_NAMEPREP_MADE.values()}
    return sorted(h for h in hosts if gitsig._HOST.fullmatch(h))


def test_a_host_is_told_a_limit_only_when_it_is_over_it_and_a_refused_host_in_ascii_always_is():
    """The message's rule beside the rule that refuses (`_a_host`): each host that is told a limit is refused, and is
    over that limit by a count made here; a host that is taken is told none; and a host in ASCII, which is refused
    for a limit and nothing else, is told one whenever it is refused."""
    from appkata_core import http
    hosts = hosts_the_count_draws()
    told = {h: gitsig._over_a_limit(h) for h in hosts}
    assert len(hosts) > 1000 and {gitsig.HOST_TOO_LONG, gitsig.HOST_TOO_LONG_AS_SENT, gitsig.PART_TOO_LONG, gitsig.PART_TOO_LONG_AS_SENT, gitsig.EMPTY_PART, ""} == set(told.values())

    def over(h):
        """The limit a host is over, counted here: as it is written, and then by the form the codec itself makes of
        each part, one part at a time, and by why it makes none ("label too long" is a part's 63 in that form, and
        any other reason is no limit: CR1 #972). A part is what stands between two `.`, and one that holds another
        of IDNA's dots has no form as one part: the codec makes two of it (CR1 #973). A part's 63 as it is written
        is the one count made between all four dots, as the rule that refuses makes it (#1011's review, P1-4)."""
        written = (h[:-1] if h.endswith(".") else h).split(".")
        if len(h) - h.endswith(".") > 253:
            return gitsig.HOST_TOO_LONG
        if "" in written:
            return gitsig.EMPTY_PART
        if max(map(len, re.split("[.\u3002\uff0e\uff61]", h))) > 63:
            return gitsig.PART_TOO_LONG
        forms, why = [], set()
        for part in written:
            try:
                forms.append(part.encode("idna").decode("ascii"))
            except UnicodeError as e:
                why.add(e.reason)
            if re.search("[\u3002\uff0e\uff61]", part):
                why.add("two parts to the codec")
        if why:
            return gitsig.PART_TOO_LONG_AS_SENT if why == {"label too long"} else ""
        # (one final dot apart, the written one or the one nameprep makes of a last part of `㏇` or `‥`: CR1 #1013)
        joined = ".".join(forms) + "." * h.endswith(".")
        return gitsig.HOST_TOO_LONG_AS_SENT if len(joined) - joined.endswith(".") > 253 else ""
    assert {h: said for h, said in told.items() if said != over(h)} == {}
    for h, said in told.items():
        taken = gitsig.https_target(f"https://{h}/x") is not None
        assert not (said and taken), h
        assert bool(said) == (not taken) or not h.isascii(), h
        # (a host told a limit in its IDNA form has that form but for its length, part by part)
        if said in (gitsig.PART_TOO_LONG_AS_SENT, gitsig.HOST_TOO_LONG_AS_SENT):
            assert not http._a_name_as_sent(h), h


def test_a_limit_a_host_is_told_is_a_limit_the_rule_refuses_it_for():
    """An invariant of every host the count above draws: the limit a host is told is one the rule that refuses
    (`http._a_name_as_sent`) refuses it for, asked of the rule's own pieces and never counted here (#1011's review,
    P1-4). The name's 253 as it is written is the count the rule makes, a final `.` apart and no other dot; a
    part's 63 as it is written is `_idna`'s own refusal of the host; an empty part is the rule's refusal of the
    host's dots alone, each part between them made `a`; a part's 63 in its IDNA form is the codec's "label too
    long" of a part the rule reads; and the name's 253 in that form is the rule's count of the form `_idna` makes."""
    from appkata_core import http

    def why_not(name):
        """Why `_idna` makes no form of a name, "" where it makes one: its own reason, or the codec's."""
        try:
            http._idna(name)
        except UnicodeError as e:
            return getattr(e, "reason", "") or str(e)
        return ""

    def as_sent(name):
        return "" if why_not(name) else http._idna(name)
    refused_for = {
        gitsig.HOST_TOO_LONG: lambda h: len(h) - h.endswith(".") > http._LONGEST_NAME,
        gitsig.EMPTY_PART: lambda h: not http._a_name_as_sent(".".join(p and "a" for p in http._IDNA_DOTS.split(h))),
        gitsig.PART_TOO_LONG: lambda h: why_not(h) == "a part of the name is more than 63 characters",
        gitsig.PART_TOO_LONG_AS_SENT: lambda h: "label too long" in {why_not(p) for p in http._IDNA_DOTS.split(h)},
        gitsig.HOST_TOO_LONG_AS_SENT: lambda h: len(as_sent(h)) - as_sent(h).endswith(".") > http._LONGEST_NAME}
    told = {h: gitsig._over_a_limit(h) for h in hosts_the_count_draws()}
    assert set(told.values()) == {*refused_for, ""}
    assert ("An `https` host is told a limit only where it is refused for that limit: a part's 63 as it is written is counted between IDNA's other "
            "dots (`。`, `．`, `｡`) too, as the host's IDNA form is made.") in " ".join(reqdocs.item("R7.6.1").split())
    assert {h: said for h, said in told.items() if said and not refused_for[said](h)} == {}
    # and the host of the finding, with its neighbors: `.` for the `。` is a name, and one `a` more on either side is a part of 64
    host = "a" * 40 + "。" + "a" * 23 + ".example"
    assert gitsig._over_a_limit(host) == "" and gitsig.https_target(f"https://{host}/x") is None
    assert gitsig.https_target(f"https://{host.replace('。', '.')}/x") == ("", host.replace("。", "."), "")
    assert gitsig._over_a_limit("a" * 64 + host[40:]) == gitsig._over_a_limit(host[:41] + "a" * 64 + ".example") == gitsig.PART_TOO_LONG


# B4-3 (#945's review, pass 2) and CR1 #949. R7.6.1 said an https host's letters are those of any script, and the pattern
# was Python's `\w`: letters and numbers, without the marks most scripts write their words with. A host in Hindi or
# Thai, and `münchen` written with its two dots apart, was refused though git fetches it; `exa⒈evil.example` was
# taken though git refuses it, and with it any number that is no digit. And an SSH host outside ASCII was taken
# by the same pattern, where git gives ssh the host as written and ssh looks that text up as it is: no IDNA
# form, so no host a registry has. How it slipped past: FWC-2's test had two hosts, both of them letters `\w`
# knows, and nobody asked git or ssh about the SSH forms. The class is "a rule about text written as the nearest
# pattern, and tested on the one example at hand", so the hosts below are of many scripts, with marks, composed
# and not, and git is asked about each: where it connects for an https one that is taken, and what it gives ssh.
HOSTS_OF_OTHER_SCRIPTS = {
    "münchen.example": "xn--mnchen-3ya.example", "mu\u0308nchen.example": "xn--mnchen-3ya.example", "MÜNCHEN.example": "xn--mnchen-3ya.example",
    "ｅxample.org": "example.org", "उदाहरण.परीक्षा": "xn--p1b6ci4b4b3a.xn--11b5bs3a9aj6g", "ตัวอย่าง.ไทย": "xn--72c1a1bt4awk9o.xn--o3cw4h",
    "উদাহরণ.বাংলা": "xn--d5b6ci4b4b3a.xn--54b7fta0cc", "உதாரணம்.இந்தியா": "xn--zkc6cc5bi7f6e.xn--xkc2dl3a5ee0h",
    "مثال.آزمایشی": "xn--mgbh0fb.xn--hgbk6aj7f53bba", "דוגמה.ישראל": "xn--6dbbec0c.xn--4dbrk0ce", "例え.テスト": "xn--r8jz45g.xn--zckzah",
    "пример.испытание": "xn--e1afmkfd.xn--80akhbyknj4f", "παράδειγμα.δοκιμή": "xn--hxajbheg2az3al.xn--jxalpdlp", "한국.example": "xn--3e0b707e.example",
    "१२३.example": "xn--e4bcd.example"}
# and the ones that aren't names every reading of IDNA agrees on, or aren't spelled with letters, marks and digits:
# the four characters IDNA 2003 and IDNA 2008 read apart, a capital and a small letter IDNA 2003 doesn't know (git
# connects to another name than the one IDNA 2003 makes of it), numbers that are no digits (git refuses the first,
# and IDNA 2003 makes two parts of it), a symbol, a dot of another script, white space, and a letter and a mark that
# are written and not seen, for which git connects nowhere
HOSTS_NO_TRUST_CAN_HAVE = ["straße.example", "ὀδός.example", "نامه\u200cای.example", "क\u094d\u200dष.example", "ȺB.example", "aꮀb.example", "exa⒈evil.example",
                           "exa¼mple.org", "☃.example", "a\u3002b.example", "a\u00a0b.example", "a\u3000b.example", "한\u3164국.example", "ក\u17b4.example",
                           "münchen..example", ".münchen.example"]


def test_an_https_host_of_another_script_is_taken_when_it_is_one_name_and_git_connects_to_that_name():
    assert all(not host.isascii() for host in [*HOSTS_OF_OTHER_SCRIPTS, *HOSTS_NO_TRUST_CAN_HAVE])
    for host in HOSTS_OF_OTHER_SCRIPTS:
        for form in ("https://{}/jo/reviews.git", "https://git@{}:8443/r.git", "https://{}/a.git"):
            assert gitsig.locate(form.format(host)).clone_url == form.format(host), host
        assert gitsig.https_target(f"https://git@{host}:8443/x") == ("git", host, "8443")             # as written
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        asked = dict(zip(HOSTS_OF_OTHER_SCRIPTS, pool.map(lambda host: asked_to_connect(f"https://{host}/jo/reviews.git"), HOSTS_OF_OTHER_SCRIPTS)))
    assert asked == {host: f"{name}:443" for host, name in HOSTS_OF_OTHER_SCRIPTS.items()}
    for host in HOSTS_NO_TRUST_CAN_HAVE:
        for form in ("https://{}/jo/reviews.git", "https://git@{}:8443/r.git"):
            found = faults_of(form.format(host))
            # (each is told what an https host is, but the one with an empty part, which is told that, P2-1; and one
            # with white space in it is told that besides)
            assert found[0] == (gitsig.EMPTY_PART if ".." in host else gitsig.AN_HTTPS_HOST) and set(found[1:]) <= {gitsig.NO_SPACE}, (host, found)
            assert (gitsig.NO_SPACE in found) == any(c.isspace() for c in host) and gitsig.https_target(form.format(host)) is None, host
    assert sync.preview_trust(Http(), "https://ตัวอย่าง.ไทย:99999/x").faults == [gitsig.A_PORT, gitsig.A_ROOT]
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("A host may be written in another script, in an `https` address alone: with letters, the marks they are written with, and "
            "digits, of any script") in r
    assert "(`https://münchen.example/reviews.git` from `xn--mnchen-3ya.example`)" in r


# U05-2a (#945's review, pass 3; latent). B4-3's rule reads a host's characters and its IDNA 2003 form, and never the shape of
# a part: IDNA 2008, by which git's curl makes the name where it has libidn2, has no name for a part with "-" at
# an end or "--" in its third and fourth places, and none for a part that starts `xn--` and isn't the IDNA form of
# a name. Such hosts were taken and git connected nowhere for them, where R7.6.1 refuses before git is run. How it
# slipped past: round 2's sweep put one character at a time into `a{c}b.example`, a part of one shape. The class
# is B4-3's, "one name in every reading" tested on one reading, at the part this time: so the parts here are of
# each shape, in ASCII beside a part that isn't and outside it, and git is asked about every one, the hosts that
# are taken too.
def where_git_connects(hosts):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        return dict(zip(hosts, pool.map(lambda host: asked_to_connect(f"https://{host}/x"), hosts)))


def held_to_git(refused, taken):
    """Each of `refused` is no https host a Trust can have, and git connects nowhere for it, or, where its curl reads
    hosts by IDNA 2003, to that reading's name: no name in every reading. Each of `taken` is one, fetched from
    the name given."""
    from appkata_core import http
    for host in refused:
        assert faults_of(f"https://{host}/jo/reviews.git") == [gitsig.AN_HTTPS_HOST] and gitsig.https_target(f"https://git@{host}:8443") is None, host
    for host in taken:
        assert gitsig.https_target(f"https://{host}/x") == ("", host, ""), host
    asked = where_git_connects([*refused, *taken])
    assert {host: asked[host] for host in taken} == {host: f"{name}:443" for host, name in taken.items()}
    wrong = {host: asked[host] for host in refused if asked[host] not in (None, http._idna(host).lower() + ":443")}
    assert not wrong, wrong
    return [host for host in refused if asked[host] is None]


PARTS_IDNA_2008_HAS_NO_NAME_FOR = ["mü--n.example", "mü-.example", "ab--cd.münchen.example", "a-.münchen.example", "ü.ab-c-.example", "ǆ--x.example",
                                   "xn--abc.münchen.example", "münchen.xn--zz.example", "ü.xn--.example", "ü.xn--a-.example"]
PARTS_OF_A_SHAPE_THAT_HAS_A_NAME = {"aǆ--x.example": "xn--ad--x-vib.example", "ü.a--b.example": "xn--tda.a--b.example", "ｍ--n.example": "m--n.example",
                                    "a_b.münchen.example": "a_b.xn--mnchen-3ya.example", "münchen.example.": "xn--mnchen-3ya.example.",
                                    "xn--mnchen-3ya.münchen.example": "xn--mnchen-3ya.xn--mnchen-3ya.example",
                                    "XN--MNCHEN-3YA.ü.example": "xn--mnchen-3ya.xn--tda.example", "ü.xn--ab-2364a.example": "xn--tda.xn--ab-2364a.example"}


def test_an_https_host_outside_ascii_with_a_part_idna_2008_has_no_name_for_is_refused_and_git_is_asked_about_each():
    assert all(not host.isascii() for host in [*PARTS_IDNA_2008_HAS_NO_NAME_FOR, *PARTS_OF_A_SHAPE_THAT_HAS_A_NAME])
    nowhere = held_to_git(PARTS_IDNA_2008_HAS_NO_NAME_FOR, PARTS_OF_A_SHAPE_THAT_HAS_A_NAME)
    # an https address's host wholly in ASCII is read by no IDNA and taken as written, these shapes too, within a name's limits (253
    # characters in parts of 1 to 63: #963 and P1-2 of #965's review, with their own tests): git connects to it as it is
    # An `xn--` part of it too, which nothing reads back: `xn--abc` is the form of no name and `xn--d5a` of one that is
    # refused written out (`Ӏ`, CR1 #952), and each is taken in a host in ASCII and refused beside a part of another
    # script. That is #945's item 35 as the owner decided it, asked again by #965's review (P1-8; the answer: A,
    # as decided), and R7.6.1 now says it in so many words.
    alone = ["ab--cd.example", "xn--abc.example", "a-.example", "xn--tda.xn--d5a.example", "xn--d5a.example", "XN--ABC.example"]
    assert all(gitsig.https_target(f"https://{host}/x") == ("", host, "") for host in alone)
    assert where_git_connects(alone) == {host: f"{host}:443" for host in alone}
    assert not any(gitsig.https_target(f"https://ü.{host}/x") for host in ("xn--abc.example", "xn--d5a.example", "XN--ABC.example"))
    assert ("A host of an `https` address written wholly in ASCII is taken as it is written, within a name's limits, a part of it that starts `xn--` too: "
            "no part of it is read back (`xn--abc.example`).") in " ".join(reqdocs.item("R7.6.1").split())
    # The sentence read "A host written wholly in ASCII is taken ..., within a name's limits", and the next one says an
    # SSH address's host is in ASCII: together they held an SSH host to 253 characters in parts of 1 to 63, against
    # P1-7's sentence ("of any length") and the rule, which takes these (#965's review, P2-2). How it slipped past:
    # P1-8's sentence was written for the `xn--` part it was about, two lines under the one P1-7 had just given its
    # "https". The class is "a sentence about a host that doesn't say whose", so each sentence of R7.6.1 that gives
    # a host a limit is held to naming the https address, or the IDNA form only one has, and an SSH host of each of
    # these shapes, and over each limit, to being taken.
    limits = [s for s in re.split(r"(?<=[.)]) (?=[A-Z(])", " ".join(reqdocs.item("R7.6.1").split()))
              if re.search(r"\bhost\b", s) and re.search(r"limit|\b253\b|\b63\b|any length", s)]
    assert len(limits) == 5 and all(("`https`" in s or "https://" in s) != ("An SSH address's host" in s) for s in limits), limits
    for host in [*alone, "a" * 64 + ".example", "a..example", ".".join(["a" * 50] * 6), "xn--" + "a" * 70 + ".example"]:
        assert gitsig.ssh_target(f"ssh://git@{host}/x") == ("git", host, "") == gitsig.ssh_target(f"git@{host}:jo/reviews.git"), host
    if asked_to_connect("https://straße.example/x") == "xn--strae-oqa.example:443":         # this git reads hosts by IDNA 2008
        assert nowhere == PARTS_IDNA_2008_HAS_NO_NAME_FOR
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "has `-` at an end or `--` in its third and fourth places as IDNA maps it, for which IDNA 2008 has no name" in r
    assert "A part that is the IDNA form of a name taken here (`xn--mnchen-3ya`) is taken beside one of another script" in r


# U05-2b (#945's review, pass 3; a regression of 6636944). B4-3's fix took a mark anywhere in a host outside ASCII, the first
# character of a part too, where `\w` had refused one: IDNA 2008 has no name for a part that starts with a mark, and
# git connected nowhere for `\u0301mü.example`. How it slipped past: the marks B4-3's tests have all follow a letter,
# as marks do in a word. The class is U05-2a's, a part's shape, at its first character: so marks of every script
# stand first in a part here, one in 11 of those IDNA 2003 knows, and git is asked about each.
def test_an_https_host_with_a_part_that_starts_with_a_mark_is_refused_and_git_is_asked_about_each():
    import unicodedata
    from appkata_core import http
    marks = [chr(c) for c in range(0x80, 0x30000) if unicodedata.category(chr(c))[0] == "M" and unicodedata.ucd_3_2_0.category(chr(c)) != "Cn"]
    after_a_letter = [c for c in [*marks[::11], "\u0345", "\u034f", "\ufe0f"] if gitsig.https_target(f"https://a{c}.example/x")]
    # a mark that IDNA maps to a letter (the iota written below), or to nothing (a variation selector), starts no part as
    # the name is read, and is taken: git fetches the same name for it
    mapped_away = {f"{c}a.example": http._idna(f"{c}a.example") for c in after_a_letter if gitsig.https_target(f"https://{c}a.example/x")}
    assert set(mapped_away.values()) == {"xn--a-fmb.example", "a.example"} and len(mapped_away) < 8, mapped_away
    first = [f"{c}a.example" for c in after_a_letter if f"{c}a.example" not in mapped_away]
    assert len(first) > 40, len(first)
    refused = ["\u0301mü.example", "a.\u0301b.example", "mü.\u0301b.example", "xn--m-eha36m.münchen.example", *first]
    nowhere = held_to_git(refused, {"a\u0301.münchen.example": "xn--1ca.xn--mnchen-3ya.example", "mu\u0308.a\u0308b.example": "xn--m-eha.xn--b-zfa.example",
                                    **mapped_away})
    if asked_to_connect("https://straße.example/x") == "xn--strae-oqa.example:443":         # this git reads hosts by IDNA 2008
        assert nowhere == refused
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "when one of its parts, between two dots, starts with a mark, or has `-` at an end" in r


# CR1 #952 (#945's pass 4; latent). A part in its IDNA form beside a part of another script was held to a list of its own:
# what the name it reads back to is spelled with, its shape, and that the codec makes the part again of it. The rule
# for a name written out asks one thing more, that its IDNA form is the same in either case, so `ü.xn--d5a.example`
# was taken where `Ӏ.ü.example` (U+04C0), the same name written out, is refused: a capital Unicode 3.2 has no small
# letter for, and today's tables do, stays as it is in the codec. 126 capitals do it, and git connects nowhere for
# 41 of them. How it slipped past: U05-2a's tests have four `xn--` parts, each the form of a name in small letters,
# and nothing held the two branches to each other. The class is "one rule written twice", so the code judges an
# `xn--` part as the name written out, and this holds the two to each other for the letters, marks and digits of
# every script (one in 97 of the Han and Hangul blocks), in three shapes and in both cases of `xn--`: a part is
# taken where the name it reads back to is, and nowhere else. Git is asked about each of the capitals.
def test_an_xn_part_is_taken_only_where_the_name_it_reads_back_to_is_taken_written_out_and_git_is_asked_about_the_capitals():
    import encodings.idna
    import unicodedata
    spelled = [chr(c) for c in range(0x80, 0x30000) if not 0xD800 <= c < 0xE000
               and (unicodedata.category(chr(c))[0] in "LM" or unicodedata.category(chr(c)) == "Nd") and unicodedata.ucd_3_2_0.category(chr(c)) != "Cn"]
    blocks = [c for c in spelled if 0x3400 <= ord(c) < 0xA000 or 0xAC00 <= ord(c) < 0xD7A4 or ord(c) >= 0x20000]         # Han, Hangul
    in_blocks = set(blocks)

    def taken(part):
        return gitsig.https_target(f"https://ü.{part}.example/x") is not None
    apart, parts, parts_taken = [], 0, 0
    for c in [c for c in spelled if c not in in_blocks] + blocks[::97]:
        for name in (f"a{c}b", c + c, c):
            try:
                part = encodings.idna.ToASCII(name).decode("ascii")
            except UnicodeError:                        # no part is the IDNA form of this one
                continue
            if not part.startswith("xn--"):
                continue
            written = part[4:].encode("ascii").decode("punycode")             # the name as IDNA maps it, which `part` is the form of
            parts += 1
            parts_taken += taken(written)
            apart += [(name, form) for form in (part, part.upper(), "XN--" + part[4:]) if taken(form) != taken(written)]
    assert not apart, (len(apart), apart[:10])
    assert parts > 25000 and parts_taken > 20000, (parts, parts_taken)
    # the capitals: IDNA 2003 leaves each as it is, and today's tables have a small letter for it, so the name written
    # out has one IDNA form as written and another in small letters, and is refused (`http._a_name_as_sent`)
    def kept(c):
        try:
            return encodings.idna.nameprep(c) == c
        except UnicodeError:                            # a mark alone, a letter written right to left beside none
            return False
    capitals = [c for c in spelled if c.lower() != c and kept(c)]
    assert len(capitals) >= 126 and {"\u04c0", "\u10a0", "\u13a0", "\u2132", "\u2183"} <= set(capitals), len(capitals)
    as_parts = {c: encodings.idna.ToASCII(c).decode("ascii") for c in capitals}
    assert as_parts["\u04c0"] == "xn--d5a" and as_parts["\u13a0"] == "xn--58d"
    for c, part in as_parts.items():
        assert not taken(c) and not taken(part) and not taken(part.upper()) and not taken(f"xn--a{part[4:]}"), hex(ord(c))
    # git connects nowhere for those that aren't Cherokee, and for a Cherokee one to the name IDNA 2003 makes (today's
    # tables map it to a small letter, and back): refused all the same, as the name written out is (the owner's
    # decision 35 on #945)
    nowhere = held_to_git([f"ü.{part}.example" for part in as_parts.values()], {})
    if asked_to_connect("https://straße.example/x") == "xn--strae-oqa.example:443":         # this git reads hosts by IDNA 2008
        assert "ü.xn--d5a.example" in nowhere and len(nowhere) >= 41, len(nowhere)
    # and a part that is the form of a name taken here still is, in either case of it
    assert taken("xn--mnchen-3ya") and taken("XN--MNCHEN-3YA") and taken("xn--p1b6ci4b4b3a") and not taken("xn--abc")
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("A part that is the IDNA form of a name taken here (`xn--mnchen-3ya`) is taken beside one of another script, and no other part that "
            "starts `xn--`: such a part is read back, and the host is held to all it is held to with that name written out.") in r


# CR1 #953 (#945's pass 4; latent). A name has at most 253 characters in the form it is sent (254 with its final dot), and
# the rule measured each part and the host as it is written (against 300, Http's bound on what it reads): four parts
# of 50 `ü` and one of 26 `a` are 230 characters written and 254 sent, which Python's codec makes and libidn2 has no
# name for, so the host was taken and git connected nowhere. How it slipped past: every host of the tests is a few
# parts long, and R7.6.1 said nothing of a name's length. The class is "a limit measured on one form of the text,
# where what it limits is another", so the hosts here are at the limit in each form, with and without a final dot:
# longer as sent than as written (`ü`), as long (full-width letters), and longer as written than as sent (letters
# with their marks apart), and a part at its own limit of 63. The last direction found one more that was taken:
# libidn2 measures the host it is given too, and git connected nowhere for a host of 255 characters written that
# is 155 as sent. Git is asked about each.
def test_an_https_host_longer_than_a_name_can_be_as_written_or_as_sent_is_refused_and_git_is_asked_about_each():
    from appkata_core import http
    u, apart, wide = "ü" * 50, "u\u0308" * 31, "ａ" * 60               # a part of each kind: 50 written and 56 sent, 62 and 37, 60 and 60

    def host(part, last):
        return ".".join([part] * 4 + [last])
    fits = [host(u, "a" * 25), host(u, "a" * 25) + ".", host(apart, "a"), host(apart, "a") + ".", host(wide, "a" * 9), host(wide, "a" * 9) + ".",
            "ü" * 57 + ".example"]
    assert [(len(h), len(http._idna(h))) for h in fits] == [(229, 253), (230, 254), (253, 153), (254, 154), (253, 253), (254, 254), (65, 71)]
    too_long = [host(u, "a" * 26), host(u, "a" * 26) + ".", ".".join([u] * 5 + ["example"]), host(apart, "aaa"), host(apart, "aa") + ".",
                host(wide, "a" * 10), host(wide, "a" * 10) + ".", "ü" * 58 + ".example"]
    assert [(len(h), len(http._idna(h))) for h in too_long[:7]] == [(230, 254), (231, 255), (262, 292), (255, 155), (255, 155), (254, 254), (255, 255)]
    assert len(too_long[7]) == 66 and not http._a_name_as_sent(too_long[7])                 # its part is 58 written, and would be 64 sent
    # one number for both forms, where git has two: it fetches a host of 254 written with no final dot, and one whose
    # part is 64 written and 38 sent. Both are refused, and each is fetched from the name it is here too, no other.
    strict = {h: h.encode("idna").decode("ascii") for h in (host(apart, "aa"), "u\u0308" * 32 + ".example")}             # (the codec with no bound of Http's)
    assert [(len(h), len(name)) for h, name in strict.items()] == [(254, 154), (72, 46)]
    # each is told the limit it is over, and no other: the name's 253 in its IDNA form for the two that are 230 and 231
    # as written, the name's 253 as written for the next five, and a part's 63 in its IDNA form for the last, which is
    # 58 as written; of the two git fetches, the name's 253 and a part's 63 as written (#965's review, P2-1)
    said = [gitsig.HOST_TOO_LONG_AS_SENT] * 2 + [gitsig.HOST_TOO_LONG] * 5 + [gitsig.PART_TOO_LONG_AS_SENT, gitsig.HOST_TOO_LONG, gitsig.PART_TOO_LONG]
    for h, told in zip([*too_long, *strict], said, strict=True):
        assert faults_of(f"https://{h}/jo/reviews.git") == [told] and gitsig.https_target(f"https://git@{h}:8443") is None, h
    for h in fits:
        assert gitsig.https_target(f"https://{h}/x") == ("", h, ""), h
    asked = where_git_connects([*fits, *too_long, *strict])
    assert {h: asked[h] for h in fits} == {h: f"{http._idna(h)}:443" for h in fits}
    assert {h: asked[h] for h in strict} in ({h: f"{name}:443" for h, name in strict.items()}, dict.fromkeys(strict))
    if asked_to_connect("https://straße.example/x") == "xn--strae-oqa.example:443":         # this git reads hosts by IDNA 2008
        assert {h: asked[h] for h in too_long} == dict.fromkeys(too_long)
    # in an address, with its user and port, and as an `xn--` part beside one that isn't
    assert gitsig.https_target(f"https://git@{fits[0]}:8443/x") == ("git", fits[0], "8443")
    part = http._idna(u)
    assert gitsig.https_target(f"https://{'.'.join([part] * 3 + [u, 'a' * 25])}/x") and not gitsig.https_target(f"https://{'.'.join([part] * 3 + [u, 'a' * 26])}/x")
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("Every `https` host that is a name is at most 253 characters, a final dot apart, in parts of 1 to 63 between its dots, as no name is longer "
            "or has an empty part: as it is written, and for one of another script in its IDNA form too.") in r


# CR1 #963 (found while fixing #953). #953's limit was put where the finding was, on a host outside ASCII, and a host
# in ASCII is taken before that rule is asked: one of 254 characters and more was a Trust's address, a name no
# registry has. Git makes no form of an ASCII host and measures none, so it asks a proxy to connect to that name
# as it is written, and nothing can fetch it. How it slipped past: #953's test had hosts of three kinds, each
# with a letter outside ASCII, since the limit it found was the IDNA form's. The class is #953's, a limit on some
# forms of the name only, so a host wholly in ASCII is at the limit here, with and without its final dot, in
# small letters and capitals, with a user and a port, and git is asked about each.
def test_an_https_host_in_ascii_longer_than_a_name_can_be_is_refused_and_git_is_asked_about_each():
    def host(last):
        return ".".join(["a" * 50] * 4 + [last])
    fits = [host("a" * 49), host("a" * 49) + ".", host("A" * 49), host("xn--" + "a" * 45)]
    too_long = [host("a" * 50), host("a" * 50) + ".", host("A" * 50), ".".join(["a" * 50] * 5 + ["example"])]
    assert [len(h) for h in fits] == [253, 254, 253, 253] and [len(h) for h in too_long] == [254, 255, 254, 262]
    assert all(h.isascii() for h in [*fits, *too_long])
    for h in fits:
        assert gitsig.https_target(f"https://{h}/x") == ("", h, "") and gitsig.https_target(f"https://git@{h}:8443/x") == ("git", h, "8443"), h
        assert gitsig.locate(f"https://{h}/jo/reviews.git").clone_url == f"https://{h}/jo/reviews.git"
    for h in too_long:
        assert faults_of(f"https://{h}/jo/reviews.git") == [gitsig.HOST_TOO_LONG] and gitsig.https_target(f"https://git@{h}:8443") is None, h
    # git reads no ASCII host by IDNA and measures none: it asks for each as it is written, the ones no name is as long as too.
    # (The assertion let git ask for one of those or for none, which is less than this says and than git does:
    # #965's review, P1-5. What refuses them is the rule, above, whatever git does with them.)
    asked = where_git_connects([*fits, *too_long])
    assert asked == {h: f"{h}:443" for h in [*fits, *too_long]}
    # an address in brackets is no name, and is as it was
    assert gitsig.https_target("https://[2001:db8::1]/x") == ("", "2001:db8::1", "")
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "Every `https` host that is a name is at most 253 characters, a final dot apart, in parts of 1 to 63 between its dots, as no name is longer or has an empty part" in r


# P1-2 (#965's review, pass 1; latent). #963's fix held an https host in ASCII to a name's 253 characters and to nothing else
# a name is held to: one with a part of 64 characters and more, or with an empty part (`a..example`,
# `example.org..`), was still a Trust's address, a name no registry has, which git asks a proxy to connect to
# as it is written, where the same parts beside one of another script (`ü.a..example`) are refused, and so is
# every such host by Http. How it slipped past: #963 was written from #953, whose finding was a length, and its
# test drew hosts at that one limit; the parts' limits were asked of a host outside ASCII only by the rule they
# came with (`http._a_name_as_sent`), which a host in ASCII never reached. The class is #953's and #963's, "a
# limit of a name asked of some of its forms": so the rule for a host in ASCII is now the same question a host
# outside it is asked (a name as it is sent), not a limit copied beside it, and the hosts here are at each
# limit a name has (a part of 63 and 64, alone, first, last and in capitals, an empty part at each place), with
# the shapes a host in ASCII keeps (`a-`, `a_b`, `ab--cd`, `xn--abc`, an IPv4 address, a final dot), each as an
# https host in ASCII and beside a part of another script. Git is asked about each in ASCII.
def test_an_https_host_in_ascii_with_a_part_no_name_has_is_refused_and_git_is_asked_about_each():
    from appkata_core import http
    a63, a64 = "a" * 63, "a" * 64
    fits = [f"{a63}.example", f"example.{a63}", f"{a63}.{a63}.", a63, a63.upper() + ".example", "a-.example", "a_b.example", "ab--cd.example", "xn--abc.example",
            "_.example", "127.0.0.1", "example.org.", "a"]
    no_name = [f"{a64}.example", f"example.{a64}", f"{a64}.", a64, a64.upper() + ".example", "a" * 253, "a..example", "example.org..", "a.b..c.example",
               "a...example"]
    assert all(h.isascii() for h in [*fits, *no_name]) and all(len(h) <= 253 for h in no_name)
    for h in fits:
        assert gitsig.https_target(f"https://{h}/x") == ("", h, "") and gitsig.https_target(f"https://git@{h}:8443/x") == ("git", h, "8443"), h
        assert gitsig.locate(f"https://{h}/jo/reviews.git").clone_url == f"https://{h}/jo/reviews.git"
    for h, told in zip(no_name, [gitsig.PART_TOO_LONG] * 6 + [gitsig.EMPTY_PART] * 4, strict=True):         # (each is told which: P2-1)
        assert faults_of(f"https://{h}/jo/reviews.git") == [told] and gitsig.https_target(f"https://git@{h}:8443") is None, h
    # one rule for a host, Http's: what is refused here is no name as Http sends one, and what is taken is
    assert not any(http._a_name_as_sent(h) for h in no_name) and all(http._a_name_as_sent(h) for h in fits)
    # and the same beside a part of another script, where each limit was asked already (the shapes IDNA 2008 has no
    # name for apart, which a host outside ASCII is held to and one in ASCII isn't: `_a_part`)
    for h in no_name[:5] + no_name[6:]:
        assert gitsig.https_target(f"https://ü.{h}/x") is None, h
    for h in ("a_b.example", "example.org.", "127.0.0.1", "a"):
        assert gitsig.https_target(f"https://ü.{h}/x") == ("", f"ü.{h}", ""), h
    # git reads no ASCII host by IDNA and counts nothing of it: it asks for each as it is written
    asked = where_git_connects([*fits, *no_name])
    # (but for the one that ends in two dots, which Git for Windows' curl asks for nowhere: on the Windows VM of Dec 30,
    # in both runs. Either answer is no fetch from another host, and the rule refuses it before git is asked.)
    two_dots = asked.pop("example.org..")
    assert two_dots in ("example.org..:443", None) and asked == {h: f"{h}:443" for h in [*fits, *no_name] if h != "example.org.."}
    # an SSH address's host is as it was (it may be an alias of the user's SSH configuration, of any shape and length:
    # with `Host <262 characters>` and a `HostName` there, ssh connects, so the address fetches), and R7.6.1's limit
    # says whose it is: it read "Every host that is a name", an SSH one too (#965's review, P1-7; the owner's answer: A)
    long = ".".join(["a" * 50] * 5 + ["example"])
    assert gitsig.ssh_target(f"ssh://git@{a64}.example/x") and gitsig.ssh_target("git@a..example:jo/reviews.git")
    assert gitsig.ssh_target(f"ssh://git@{long}/x") == ("git", long, "") and gitsig.ssh_target(f"git@{long}:jo/reviews.git") == ("git", long, "")
    assert gitsig.locate(f"git@{long}:jo/reviews.git").clone_url == f"git@{long}:jo/reviews.git" and gitsig.https_target(f"https://{long}/x") is None
    assert ("(An SSH address's host is as it is written, of any length: it may be an alias of the user's SSH configuration.)"
            in " ".join(reqdocs.item("R7.6.1").split()))
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("Every `https` host that is a name is at most 253 characters, a final dot apart, in parts of 1 to 63 between its dots, as no name is longer or has an empty part: as it is written, and for one of another script in its IDNA form too.") in r


# P1-1 (#965's review, pass 1; a regression of #952's fix). `_a_host` read a host's `xn--` parts back (`_written_out`)
# before it asked whether the host is a name as it is sent, which is where a host over 300 characters and a part
# over 63 are refused before any codec runs (Http's P8-B1 and P9-B2), and Python's Punycode decoder takes a time
# that grows as the square of the part's length: `https://ü.xn--<a million characters>.example/x` was refused in
# 0.14 s before #952's fix and in 10 s after it (a host of 400,000 short `xn--` parts in 2.6 s), at Add trust's check and for each such Trust of an imported
# file, on the import's thread, where Quit waits. How it slipped past: #952's test read back 25,000 parts, each
# the form of a few characters, and no test of a Trust's host timed a refusal, as Http's do since P8-B1. The class
# is P8-B1's, "work that grows faster than what it is given, done before any bound", so every way a Trust's
# address reaches a codec is given a host of one long part and a long host of short parts here, written out,
# in its IDNA form, in ASCII alone and as an SSH address's, and each refusal is held to reading nothing: at the
# rule itself, at Add trust's check and at an import.
#
# P2-4 (#965's review, pass 2). Each refusal was held to 1 s by the clock, and what the clock measured was the making
# of a host of 1.2 million characters and the address pattern's passes over it, 0.13 s each: under a load of 12
# the blocks took 0.38 s, so a slower runner fails with nothing wrong, and a decoding that crept back for a host of
# a size that takes 0.5 s would pass. How it slipped past: the time was the finding's measure, so it became the
# test's. The class is "a property held by a clock", so what P1-1 is about is counted instead: the characters
# given to a codec that makes or reads back a name's IDNA form (`codecs_read`), which are none for these hosts.
# A count needs no size to show it, so the hosts are of 14,000 to 40,000 characters, where they were of a million:
# on P1-1's parent the codecs are given 14,000 characters at once for a long part, and are asked 20,000 times for
# the parts of a long host.
LONG_HOSTS = {"an-xn-part": "ü.xn--" + "a1b2c9z" * 2_000 + ".example", "xn-parts": "ü." + "xn--tda." * 5_000 + "example",
              "a-part-written-out": "ü" * 20_000 + ".example", "parts-written-out": "ü." * 5_000 + "example",
              "an-xn-part-in-ascii": "xn--" + "a1b2c9z" * 2_000 + ".example", "xn-parts-in-ascii": "xn--tda." * 5_000 + "example",
              "an-xn-part-capitals": "ü.XN--" + "A1B2C9Z" * 2_000 + ".example"}


def codecs_read(monkeypatch):
    """The lengths of what each codec that makes a name's IDNA form, or reads one back, is given from here on, in
    the order it is asked: Python's `idna` and `punycode` codecs go by these five functions, and so does what
    asks them itself (`http._written_out`, `http._a_part`, `gitsig._over_a_limit`)."""
    import encodings.idna
    import encodings.punycode
    read = []
    for module, name in ((encodings.idna, "ToASCII"), (encodings.idna, "ToUnicode"), (encodings.idna, "nameprep"),
                         (encodings.punycode, "punycode_decode"), (encodings.punycode, "punycode_encode")):
        def counted(text, *args, was=getattr(module, name)):
            read.append(len(text))
            return was(text, *args)
        monkeypatch.setattr(module, name, counted)
    return read


@pytest.mark.parametrize("host", [pytest.param(host, id=name) for name, host in LONG_HOSTS.items()])
def test_a_trusts_address_on_a_host_longer_than_any_is_refused_at_once(tmp_path, monkeypatch, host):
    from appkata_core import transfer
    url = f"https://{host}/jo/reviews.git"
    read = codecs_read(monkeypatch)
    assert gitsig.https_target(url) is None and gitsig.https_target(f"https://git@{host}:8443/x") is None
    with pytest.raises(gitsig.GitError):
        gitsig.locate(url)
    # an SSH address's host is read by no codec either, refused or taken
    gitsig.ssh_target(f"ssh://git@{host}/x"), gitsig.ssh_target(f"git@{host}:jo/reviews.git")
    assert sync.preview_trust(Http(), url).faults == [gitsig.HOST_TOO_LONG]
    # an import, of a file someone else wrote: each such Trust of it is a problem, and nothing of its host is read
    db = DB(str(tmp_path / "appkata.db"))
    out = transfer.apply(db, Http(), {"trusts": [{"url": url, "name": "One"}, {"url": url[:-4] + ".GIT", "name": "Two"}]}, str(tmp_path))
    assert read == []
    # (the count sees a codec: a host that is taken, and one refused within a name's limits, are read, a name's length of them)
    assert gitsig.https_target("https://ü.xn--tda.example/x") and not gitsig.https_target("https://ü.xn--abc.example/x") and 0 < max(read) <= 253 and len(read) < 200
    assert out["trusts"] == 0 and len(out["problems"]) == 2
    assert out["problems"] == [f"{name}: {in_an_import([gitsig.HOST_TOO_LONG])}" for name in ("One", "Two")]
    assert db.all("SELECT 1 FROM trusts") == []


def test_no_xn_part_is_read_back_before_the_limits_of_a_name_are_asked(monkeypatch):
    """The bound where the decoding is (`_written_out`), whoever calls it: a host over Http's longest host part, or
    with an `xn--` part over a part's 63 characters, has no name written out, and none is looked for."""
    from appkata_core import http
    read = codecs_read(monkeypatch)
    for host in LONG_HOSTS.values():
        assert http._written_out(host) is None
    assert read == []                                           # (counted, not timed: P2-4)
    monkeypatch.undo()
    # at the limits themselves: a part of 63 is read back, and one of 64 isn't; a host of 300 is, and one of 301 isn't
    part = "ü" * 57
    form = part.encode("idna").decode("ascii")
    assert len(form) == 63 and http._written_out(f"ü.{form}.example") == f"ü.{part}.example"
    assert http._written_out("ü.xn--" + "a" * 60 + ".example") is None
    short = "xn--tda."
    assert http._written_out("ü." + short * 36 + "exampl" + "e" * 4) == "ü." + "ü." * 36 + "exampl" + "e" * 4
    assert len("ü." + short * 36 + "exampl" + "e" * 4) == 300 and http._written_out("ü." + short * 36 + "exampl" + "e" * 5) is None


# P2-6 (#965's review, pass 2; latent, the same lines at cb8f9eb). `locate` ran its two file patterns on the whole
# address once it was taken, and both end in `(.+\.md)$` after a lazy `.+?`: on an address that doesn't end `.md`,
# each `/` the lazy part stops at had the rest of the address read to its end and given up. That is a time that
# grows as the square of the path, and nothing bounds a path: `https://example.org/a` with `/blob/b` 40,000 times
# took 12 s, at Add trust's check and for each such Trust of an imported file, someone else's, on the import's
# thread, where Quit waits. How it slipped past: P1-1's test, of the same class a pass earlier, gave its long text to
# the host alone, the part the finding named, and no test gave any other part of an address more than a few dozen
# characters. The class is P1-1's, "work that grows faster than what it is given, done before any bound", so each
# part of an address nothing bounds, an https path and an SSH one, is long here in the shapes each pattern stops
# at, with and without the ending, and timed at the rule, at Add trust's check and at an import.
#
# The times: a case here takes under 0.2 s as it is, and the two that don't end `.md` took 23 s and more on the parent's
# code at `locate` alone, so the 5 s they are held to is 25 times the one and a fifth of the other, and a
# slow runner fails nothing (P2-4).
# The walk thru of Dec 29: the two file patterns went with the addresses of files, and an address is read piece by
# piece, each once (`gitsig._read`). The rows stay, in the shapes the rules now stop at: a part to decode at every
# "/", an escape at every part of an SSH URL, and an ending that isn't there.
LONG_PATHS = {"a-forges-words": "https://example.org/a" + "/blob/b" * 60_000 + "/x.git",
              "slashes": "https://example.org/" + "/" * 300_000 + "x.git",
              "escapes-and-dots": "https://example.org/" + "a%20b/.../.x/" * 40_000 + "x.git",
              "no-ending": "https://example.org/a" + "/blob/b" * 60_000 + "/x.md",
              "a-dot-part-last": "https://example.org/" + "a%2e/" * 60_000 + "%2E%2e/x.git",
              "a-forges-words-ssh": "ssh://git@example.org/a" + "/blob/b" * 60_000 + "/x.git",
              "escapes-ssh": "ssh://git@example.org/" + "a%40b%5D/" * 60_000 + "x.git",
              "slashes-short-ssh": "git@example.org:a" + "/" * 300_000 + "x.git"}
REFUSED_LONG_PATHS = {"no-ending": ["A_ROOT"], "a-dot-part-last": ["NO_DOT_PARTS"]}


@pytest.mark.parametrize("name", LONG_PATHS)
def test_a_trusts_address_with_a_path_of_any_length_is_read_in_a_time_that_grows_with_it(tmp_path, monkeypatch, name):
    from appkata_core import transfer
    url = LONG_PATHS[name]
    started = time.monotonic()
    if name in REFUSED_LONG_PATHS:
        assert faults_of(url) == [getattr(gitsig, fault) for fault in REFUSED_LONG_PATHS[name]]
        assert time.monotonic() - started < 5
        return
    loc = gitsig.locate(url)
    assert time.monotonic() - started < 5
    assert loc == gitsig.Location(url)                  # what it names is itself: the repository, and nothing else
    asked = []

    def fetch(loc, dest, **kw):
        asked.append(loc)
        raise gitsig.GitError("no such repository")
    monkeypatch.setattr(gitsig, "fetch", fetch)
    started = time.monotonic()
    assert "no such repository" in sync.preview_trust(Http(), url).error
    assert time.monotonic() - started < 5
    # an import, of a file someone else wrote, for each such Trust of it
    db = DB(str(tmp_path / "appkata.db"))
    started = time.monotonic()
    out = transfer.apply(db, Http(), {"trusts": [{"url": url, "name": "One"}, {"url": url, "name": "Two"}]}, str(tmp_path))
    assert time.monotonic() - started < 5
    assert out["trusts"] == 0 and len(out["problems"]) == 2 and asked == [loc] * 3
    assert all(p.startswith(f"{name}: ") and "no such repository" in p for p, name in zip(out["problems"], ("One", "Two")))


# B6-3 (#945's review, pass 3; latent). Five CJK compatibility ideographs are mapped to one character by Unicode 3.2, which is
# IDNA 2003's and Python's codec's, and to another by Unicode since (a correction of the tables), which is what git's
# curl maps by: `a\U0002F868b.example` was taken, AppKata read its host as one name, and git refused the URL. How it
# slipped past: `_UNSEEN` was found by asking git about one in 7 of the characters and one in 997 of the Han
# blocks, so these five weren't asked. The class is "a list found by sampling", so the rule is by construction
# (a character the two tables map apart), and every compatibility ideograph there is, not a sample, is asked of
# git here: 898 hosts that are taken, and the five.
def test_an_https_host_with_a_character_the_tables_of_idna_2003_and_todays_map_apart_is_refused_and_git_is_asked_about_each():
    import unicodedata
    from appkata_core import http
    spelled = [chr(c) for c in range(0x80, 0x30000) if not 0xD800 <= c < 0xE000
               and (unicodedata.category(chr(c))[0] in "LM" or unicodedata.category(chr(c)) == "Nd") and unicodedata.ucd_3_2_0.category(chr(c)) != "Cn"]
    apart = [c for c in spelled if unicodedata.ucd_3_2_0.normalize("NFKC", c).lower() != unicodedata.normalize("NFKC", c).lower()]
    five = ["\U0002F868", "\U0002F874", "\U0002F91F", "\U0002F95F", "\U0002F9BF"]
    assert set(five) <= set(apart) and len(apart) < 20, [hex(ord(c)) for c in apart]            # (five with Unicode 16's tables)
    for c in apart:
        assert gitsig.https_target(f"https://a{c}b.example/x") is None and gitsig.https_target(f"https://{c}{c}.example/x") is None, hex(ord(c))
    ideographs = [chr(c) for c in [*range(0xF900, 0xFB00), *range(0x2F800, 0x2FA20)] if chr(c) in set(spelled) and chr(c) not in apart]
    taken = {f"a{c}b.example": http._idna(f"a{c}b.example") for c in ideographs}
    assert len(taken) > 880 and all(not name.isascii() for name in taken), len(taken)
    held_to_git([f"a{c}b.example" for c in apart], taken)
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "one that Unicode has mapped to another character since IDNA 2003" in r


# B6-5 (#945's review, pass 3; latent). B4-3's class, numbers that are no digits and no marks, was closed for the host and
# left in the user, whose pattern stayed `\w`: `a⒈b@example.org:x` was taken, where R7.6.1 refuses a user spelled
# with anything but letters, digits, ".", "-" and "_", and a user in Hindi, or `jö` with its dots written apart,
# was refused. It names no other host: the user ends at the first "@". How it slipped past: B4-3's thread and its
# tests were about the host, and the comment beside the pattern kept `\w` for the user. The class is "one rule
# for two fields, fixed in the one the finding named", so the user is held to the host's letters, marks and digits
# here in all three forms, and git is asked what it gives ssh for each user that is taken.
USERS_OF_OTHER_SCRIPTS = ["jö", "jo\u0308", "उपयोगकर्ता", "ผู้ใช้", "用户", "१२३", "jo.ö-b_c"]
USERS_NO_ADDRESS_CAN_HAVE = ["a⒈b", "a²b", "a¼b", "a①b", "Ⅷ", "a☃b", "a\u00a0b", "a\u3000b"]


@pytest.mark.parametrize("form", ["ssh://{}@example.org/jo/reviews.git", "ssh://{}@example.org:2222/jo/reviews.git", "{}@example.org:jo/reviews.git",
                                  "https://{}@example.org/jo/reviews.git", "https://{}@example.org:8443/r.git"])
def test_a_user_is_spelled_with_letters_marks_and_digits_of_any_script_and_no_number_that_is_no_digit(form, tmp_path):
    target = gitsig.https_target if form.startswith("https") else gitsig.ssh_target
    for user in USERS_OF_OTHER_SCRIPTS:
        assert gitsig.locate(form.format(user)).clone_url == form.format(user) and target(form.format(user))[0] == user, user
        if not form.startswith("https"):
            given = given_to_ssh(form.format(user), tmp_path)
            assert given and given[-2] == f"{user}@example.org", (user, given)              # as written
    for user in USERS_NO_ADDRESS_CAN_HAVE:
        found = faults_of(form.format(user))            # (white space in one is told besides)
        assert found[0] == gitsig.A_USER and set(found[1:]) <= {gitsig.NO_SPACE} and target(form.format(user)) is None, (user, found)
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "A user's letters, with the marks they are written with, and digits are those of any script; a number that is no digit" in r


@pytest.mark.parametrize("form", ["ssh://git@{}/jo/reviews.git", "ssh://{}:2222/jo/reviews.git", "git@{}:jo/reviews.git"])
def test_an_ssh_host_outside_ascii_is_refused_as_git_gives_it_to_ssh_as_written(form, tmp_path):
    for host in [*HOSTS_OF_OTHER_SCRIPTS, *HOSTS_NO_TRUST_CAN_HAVE[:3]]:
        assert faults_of(form.format(host)) == [gitsig.AN_SSH_HOST] and gitsig.ssh_target(form.format(host)) is None, host
    # why: git hands ssh the host as it is written, in no IDNA form, and ssh looks up the text it is given
    for host in ("münchen.example", "ｅxample.org", "उदाहरण.परीक्षा"):
        given = given_to_ssh(form.format(host), tmp_path)
        assert given and given[-2].rpartition("@")[2] == host, (host, given)
    # a host in its IDNA form is ASCII, and is taken as any other
    assert gitsig.ssh_target(form.format("xn--mnchen-3ya.example"))[1] == "xn--mnchen-3ya.example"
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "An SSH address's host is written in ASCII" in r and "git gives ssh the host as it is written" in r


# B4-4 (#945's review, pass 2), a test gap. The https test above reads where git should connect for a host outside ASCII off
# Python's codec, which is IDNA 2003, and git maps a host by IDNA 2008 where its curl has libidn2: for `straße.example`
# the codec says `strasse.example` and git connects to `xn--strae-oqa.example`. The two hosts the test had were ones
# the two agree on. How it slipped past: the oracle was the nearest implementation of "IDNA", and R7.6.1 named no
# version. The class is "an oracle that is the code's own reading again, not the thing it is about", so git is
# the oracle here. No IDNA 2008 library is among the tests' packages, so what git does is asked of git: about the
# four characters the two read apart, which no host a Trust can have holds (B4-3's rule), and about letters, marks
# and digits of every script, one in 7 of them (one in 997 of the Han and Hangul blocks), each in a host that is taken.
def test_git_connects_to_the_name_idna_2003_makes_for_each_host_taken_and_the_hosts_it_maps_otherwise_are_refused():
    import unicodedata
    from concurrent.futures import ThreadPoolExecutor
    from appkata_core import http
    apart = {"straße.example": ("strasse.example", "xn--strae-oqa.example"), "ὀδός.example": ("xn--pxa4a0a176w.example", "xn--pxa2a3a176w.example"),
             "نامه\u200cای.example": ("xn--mgba3gch31f.example", "xn--mgba3gch31f060k.example"),
             "क\u094d\u200dष.example": ("xn--11b2ezc.example", "xn--11b2ezcw70k.example")}
    for host, (by_2003, by_2008) in apart.items():
        assert http._idna(host) == by_2003 and gitsig.https_target(f"https://{host}/x") is None, host
        where = asked_to_connect(f"https://{host}/x")
        assert where in (f"{by_2008}:443", f"{by_2003}:443", None), (host, where)          # by 2008 where git has libidn2; by 2003 elsewhere
    letters = [chr(c) for c in range(0x80, 0x30000) if not 0xD800 <= c < 0xE000
               and (unicodedata.category(chr(c))[0] in "LM" or unicodedata.category(chr(c)) == "Nd") and unicodedata.ucd_3_2_0.category(chr(c)) != "Cn"]
    blocks = [c for c in letters if 0x3400 <= ord(c) < 0xA000 or 0xAC00 <= ord(c) < 0xD7A4 or ord(c) >= 0x20000]         # Han, Hangul
    hosts, in_blocks = [], set(blocks)
    for c in [c for c in letters if c not in in_blocks][::7] + blocks[::997]:
        # (in a host of its own direction: a letter written right to left stands in no part with one written left to right)
        host = next((h for h in (f"a{c}b.example", f"{c}{c}.example", f"א{c}א.example", f"ا{c}ا.example") if gitsig.https_target(f"https://{h}/x")), None)
        if host:
            hosts.append(host)
    assert len(hosts) > 1300, len(hosts)
    with ThreadPoolExecutor(8) as pool:
        asked = list(pool.map(lambda host: asked_to_connect(f"https://{host}/x"), hosts))
    wrong = [(host, where) for host, where in zip(hosts, asked) if where != http._idna(host).lower() + ":443"]
    assert not wrong, wrong[:10]
    assert "git maps it" in gitsig.https_target.__doc__ and "as it is written" in gitsig.https_target.__doc__


# CR1 #922 (#881's round 4): both patterns took the scheme in any case, and the test of the addresses a Trust may have
# asserted that `SSH://` and `HTTPS://` pass. Git reads a scheme only in small letters: anything else before "://"
# is the name of a remote helper, a program `git-remote-<name>`, which isn't there, so such a Trust was added and
# could never be fetched. How it slipped past: the test held what AppKata takes, not what git does with it. The
# class is B4-2's, an address git reads otherwise than AppKata, so git itself is asked here.
@pytest.mark.parametrize("url", ["SSH://git@example.org:2222/jo/reviews.git", "Ssh://example.org/jo/reviews.git", "HTTPS://example.org/jo/reviews.git",
                                 "hTTps://example.org/jo/reviews.git"])
def test_an_address_whose_scheme_isnt_in_small_letters_is_refused_as_git_has_no_such_transport(url, tmp_path):
    # It is told that its scheme is written in small letters, and nothing else: it was told which addresses a Trust
    # can have, "an https or ssh URL ..., or the short SSH form with its user", what it already was, with no word
    # of the capitals (#945's review, B2-4; #925's class, a refusal that says what another is about)
    fault = gitsig.SSH_IN_SMALL_LETTERS if url.lower().startswith("ssh") else gitsig.HTTPS_IN_SMALL_LETTERS
    assert faults_of(url) == [fault]
    assert sync.preview_trust(Http(), url).faults == [fault]
    assert gitsig.locate(url[:url.index(":")].lower() + url[url.index(":"):])          # the same address in small letters is one
    # what git makes of it: no ssh is started, and it looks for a program named after the scheme
    assert given_to_ssh(url, tmp_path) is None
    said = subprocess.run(["git", "ls-remote", "--", url], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "false"})
    if os.name == "nt" and url.lower().startswith("https"):
        # On Windows a program's file is found in whatever letters it is asked for, so `git-remote-HTTPS` is
        # git-remote-https.exe there and git does fetch such an address (`SSH` has no program of its own, and fails
        # as it does everywhere). The refusal is R7.6.1's on every system, one spelling for an address that is
        # exported and imported between them; here git only finds no repository. The test asked Windows' git for
        # Linux's answer (#1042's Windows VM run, item 5; CR1 #1058).
        assert said.returncode != 0 and "remote-" not in said.stderr, said.stderr
    else:
        assert said.returncode != 0 and f"remote-{url[:url.index(':')]}" in said.stderr, said.stderr
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert "written in small letters" in r
    assert f'"{address_words()[fault]}"' in r


# The walk thru of Dec 29 (decision 7; the owner: AppKata signs and pushes to a Trust's repository, so what an
# address may be is narrow). A Trust was added by its repository's address or by the address of a file in it: a
# forge's page of the file (`/blob/main/docs/AppKata.md`), or a path after a part that ends in `.git`. Each reading
# of a file's address was a rule about where the repository ends, found by the cases that broke it (CR1 #1010, and
# #1042's review P1-102, P1-103, P1-108, P1-152). An address is now the repository's root and nothing else: it ends
# in `.git`, whatever its form, and the Trust's file is looked for (R7.6.2). The rows are each form that is taken,
# and each way an address was a file's or isn't a root, with the faults it is told.
#
# The owner's decision of Dec 30 (the walk thru's item 6, B): a name stands before `.git`, in the last part of the
# path. `https://host/.git`, `git@host:.git` and `ssh://host/.git` were among the roots here because they end in
# `.git`, which is all the rule asked; they are a work tree's own folder as a server shows it, or a slip. They are
# told the root's fault, whose words now name the name. A name is any character, one too, a dot too, and a folder
# before the last part may be `.git`.
ROOTS = ["https://example.org/jo/reviews.git", "https://127.0.0.1:8443/jo/reviews.git", "https://example.org/jo/Reviews.GIT", "https://example.org/jo/reviews.Git",
         "https://example.org/reviews.git", "https://git@example.org:8443/a/b/c/reviews.git", "https://example.org/jo/notes.md.git", "https://example.org/jo/reviews.git/mirror.git",
         "https://example.org/jo/r.git", "https://example.org/r.GIT", "https://münchen.example/jo/reviews.git", "https://example.org/jo/blob/main/x.git",
         "ssh://git@example.org/jo/reviews.git", "ssh://git@example.org:2222/jo/reviews.GIT", "git@example.org:jo/reviews.git",
         "jo.b-c@example.org:jo/reviews.git", "deploy@reviews:jo/reviews.git", "git@c:jo/reviews.git", "git@1:reviews.git",
         "git@_:reviews.git", "ssh://git@[::1]/jo/reviews.git", "ssh://[2001:db8::1]:2222/jo/reviews.git", "ssh://example.org/r.git",
         "ssh://deploy@reviews/~jo/a@b/x[1].git", "git@example.org:a@b/x.git", "ssh://example.org/my%20reviews.git", "git@example.org:r.git",
         "https://example.org/jo/..git", "https://example.org/.git/reviews.git", "git@example.org:.git/r.git", "ssh://example.org/jo/.git.git"]
NO_ROOT = {
    "no-name-before-the-ending": ("https://example.org/.git", ["A_ROOT"]),
    "no-name-before-it-in-a-folder": ("https://example.org/jo/.git", ["A_ROOT"]),
    "no-name-before-it-in-capitals": ("https://example.org/jo/.GIT", ["A_ROOT"]),
    "no-name-before-it-after-a-git-part": ("https://example.org/jo/reviews.git/.git", ["A_ROOT"]),
    "an-ssh-url-with-no-name-before-it": ("ssh://example.org/.git", ["A_ROOT"]),
    "an-ssh-url-with-no-name-before-it-in-a-folder": ("ssh://git@example.org:2222/x/.git", ["A_ROOT"]),
    "a-short-form-with-no-name-before-it": ("git@example.org:.git", ["A_ROOT"]),
    "a-short-form-with-no-name-before-it-in-a-folder": ("git@example.org:jo/.git", ["A_ROOT"]),
    "the-ending-alone": (".git", ["A_FORM", "A_ROOT"]),
    "no-form-and-no-name-before-it": ("example.org/jo/.git", ["A_FORM", "A_ROOT"]),
    "no-ending": ("https://example.org/jo/reviews", ["A_ROOT"]),
    "a-slash-after-it": ("https://example.org/jo/reviews.git/", ["A_ROOT"]),
    "something-after-it": ("https://example.org/jo/reviews.gitx", ["A_ROOT"]),
    "git-in-a-name": ("https://example.org/jo/reviews.github", ["A_ROOT"]),
    "the-ending-without-its-dot": ("https://example.org/jo/reviewsgit", ["A_ROOT"]),
    "a-space-and-more-after-it": ("https://example.org/jo/reviews.git x", ["A_ROOT", "NO_SPACE"]),
    "a-forge's-page-of-a-file": ("https://github.com/jo/reviews/blob/main/docs/AppKata.md", ["A_ROOT"]),
    "a-forge's-raw-file": ("https://github.com/jo/reviews/raw/main/AppKata.md", ["A_ROOT"]),
    "a-forge's-file-with-a-dash": ("https://gitlab.com/jo/reviews/-/blob/main/docs/AppKata.md", ["A_ROOT"]),
    "a-forge's-file-by-src-branch": ("https://example.org/jo/reviews/src/branch/main/AppKata.md", ["A_ROOT"]),
    "a-file-after-a-git-part": ("https://example.org/jo/reviews.git/docs/AppKata.md", ["A_ROOT"]),
    "a-forge's-words-after-a-git-part": ("https://github.com/jo/reviews.git/blob/main/AppKata.md", ["A_ROOT"]),
    "a-file-at-the-host": ("https://example.org/AppKata.md", ["A_ROOT"]),
    "a-page's-query": ("https://github.com/jo/reviews/blob/main/AppKata.md?plain=1", ["A_ROOT", "NO_QUERY"]),
    "the-host-alone": ("https://example.org", ["A_PATH", "A_ROOT"]),
    "the-host-and-a-slash": ("https://example.org/", ["A_ROOT"]),
    "a-host-that-ends-so": ("https://example.git", ["A_PATH"]),
    "an-ssh-url-without-it": ("ssh://git@example.org:2222/jo/reviews", ["A_ROOT"]),
    "an-ssh-url-of-a-file": ("ssh://git@example.org/jo/reviews.git/AppKata.md", ["A_ROOT"]),
    "an-ssh-url-with-a-slash-after-it": ("ssh://example.org/", ["A_ROOT"]),
    "an-ssh-host-that-ends-so": ("ssh://example.git", ["A_PATH"]),
    "a-short-form-without-it": ("git@1:reviews", ["A_ROOT"]),
    "a-short-form-of-a-file": ("git@example.org:jo/reviews/AppKata.md", ["A_ROOT"]),
    "a-short-form-with-a-slash-after-it": ("git@example.org:jo/reviews.git/", ["A_ROOT"]),
    "a-short-form's-host-that-ends-so": ("git@example.git", ["A_SHORT_PATH"]),
    "no-form-and-no-ending": ("example.org/jo/reviews", ["A_FORM", "A_ROOT"]),
    "no-form-with-the-ending": ("example.org/jo/reviews.git", ["A_FORM"]),
}


def test_the_addresses_a_trust_may_have():
    # R7.6.1: a repository's root, as an https or an ssh URL or in the short SSH form with its user (any user, and
    # then any host: one character too, which no git reads as a drive after "user@"), that ends in `.git`
    for url in [*ROOTS, *IPV6_SHORT]:
        assert gitsig.locate(url) == gitsig.Location(url) == gitsig.locate(f"  {url}\n"), url
        assert gitsig.address_faults(url) == [] and url[-4:].lower() == ".git" and re.split(r"[/:]", url)[-1].lower() != ".git"
    # an address names its repository and nothing else: no file of it, and no branch
    assert [f.name for f in __import__("dataclasses").fields(gitsig.Location)] == ["clone_url"]
    said = " ".join(reqdocs.item("R7.6.1").split())
    assert ("A Trust (R2.1) is added by the URL of its git repository's root, the address git clones it by, which ends in a name and "
            "`.git`, in any case, with nothing after it (no `/` either). The name is what stands before `.git` in the last part of the "
            "path, so an address whose last part is `.git` alone is refused (`https://host/.git`, `git@host:.git`, `ssh://host/x/.git`). "
            "It names no file and no branch: the Trust's file is looked for in the repository (R7.6.2), on its default branch.") in said
    # the three the requirement names, and the words they are told, which name the name
    for url in ("https://host/.git", "git@host:.git", "ssh://host/x/.git"):
        assert gitsig.address_faults(url) == [gitsig.A_ROOT], url
    assert address_words()[gitsig.A_ROOT] == "must be a git repository root URL (ending in a name and .git)"
    assert f'"{address_words()[gitsig.A_ROOT]}", for an address that doesn\'t end in `.git` and for one with no name before it' in said
    assert "or point to a specific `AppKata.md` file" not in said and "blob" not in said and "`name.git`" not in said


@pytest.mark.parametrize("url, faults", [pytest.param(*case, id=name) for name, case in NO_ROOT.items()])
def test_an_address_that_is_no_repositorys_root_is_refused_before_git_and_told_that_it_ends_in_git(tmp_path, monkeypatch, url, faults):
    from appkata_core import transfer
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"a program was started: {a}"))
    said = [getattr(gitsig, name) for name in faults]
    assert faults_of(url) == said
    p = sync.preview_trust(Http(), url)
    assert p.faults == said and p.error == under_the_field(said)
    out = transfer.apply(DB(str(tmp_path / "appkata.db")), Http(), {"trusts": [{"url": url, "name": "One"}]}, str(tmp_path))
    assert out == {**out, "trusts": 0, "problems": ["One: " + in_an_import(said)]}
    # ...and with a name and the ending it is one, where that is all it lacked: the ending, where its last part is a
    # name already, and both after a "/" of its own, where its last part is none or is `.git` alone
    if said == [gitsig.A_ROOT]:
        whole = url + ".git" if re.split(r"[/:]", url)[-1].lower() not in ("", ".git") else url.rstrip("/") + "/reviews.git"
        assert gitsig.locate(whole).clone_url == whole


def test_a_trust_reads_its_repositorys_default_branch(env):
    # R7.6.1: an address names no branch. The file is the default branch's, whatever other branches hold.
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    git_(repo, "checkout", "-q", "-b", "other")
    write(repo, TABLE + row("Xz", 1))
    devtools.commit(repo, "on another branch", ssh_seed=A)
    git_(repo, "checkout", "-q", "main")
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and p.path == "AppKata.md", p.error
    tid = sync.add_trust(db, p, root)
    assert rows(db, tid)["Xz"]["trust"] == 5


# #1042's review, P1-103 (Low, a regression: #1010 made the form addable). A Trust was named by reading its address
# as a Source's (`urls.parse`), which knows nothing of the `.git` rule: one added from
# `https://example.org/jo/reviews.git/docs/AppKata.md` was "docs / AppKata.md" in Add trust's preview, the Trust's
# row, the Audit and an export, where R7.6.3 has the repository's owner and name. An address is the repository's
# root now, so its name is read from the address without its ending, in each way that is written.
TRUSTS_NAME = {"https://example.org/jo/reviews.git": "jo / reviews", "https://example.org/jo/Reviews.GIT": "jo / Reviews",
               "https://git@example.org:8443/a/b/c/reviews.git": "c / reviews", "https://münchen.example/jo/reviews.git": "jo / reviews",
               "https://github.com/jo/reviews.git": "jo / reviews", "git@example.org:jo/reviews.git": "jo / reviews",
               "ssh://git@example.org/jo/reviews.git": "jo / reviews", "https://example.org/jo/reviews.git/mirror.git": "reviews.git / mirror"}


def test_a_trust_is_named_after_its_repository(tmp_path):
    from appkata_core import transfer
    for url, name in TRUSTS_NAME.items():
        assert sync.trust_name(url, "") == name == sync.trust_name(url, "# Jo's picks\n"), url         # whatever the file says its title is
    # a repository at the host has no owner: the file's title, or the repository's name
    assert sync.trust_name("https://example.org/reviews.git", "") == "reviews" and sync.trust_name("https://example.org/reviews.git", "# Jo's picks\n") == "Jo's picks"
    assert sync.trust_name("nothing", "# Picks\n") == "Picks" and sync.trust_name("nothing", "") == "nothing"
    # the two places a Trust is named: Add trust's preview and an import with no name of its own
    source = inspect.getsource(sync) + inspect.getsource(transfer)
    assert source.count("trust_name(") == 3 and "Preview(url, trust_name(url, content)" in source and 'sync.trust_name(url, "")' in source
    assert "the repo owner and name, or the file's title" in " ".join(reqdocs.item("R7.6.3").split())


# ---------------------------------------------------------------- nothing but https and ssh (the owner's decision 5 on #839)
# A Trust's address could be a folder or a file on this computer, a network share, `file://`, `git://` and `http://`.
# A folder was looked at before any check (on Windows, looking at a share signs the user in to its host: P1-4, which
# round 1 closed for an imported file only), and `git://` and `http://` say nothing of whose repository arrives.
# How it slipped past: #228 asked which addresses git may be given, and every answer was kept because a test used
# it. The class is "an address taken because it works", so each form that isn't https or ssh is held to a refusal
# at each place an address comes from (typed, imported, stored), before anything is asked about it.
def refused(repo):
    """Every form of address that isn't one, by what it is; `repo` is a repository that is really there."""
    return {
        "a folder that is a repository": repo, "the folder with spaces around it": f"  {repo}\n", "a file in it": os.path.join(repo, "AppKata.md"),
        "a folder from here": os.path.relpath(repo), "a folder from here, with ./": "./" + os.path.relpath(repo),
        "a folder from the one above": "../" + os.path.basename(os.getcwd()) + "/" + os.path.relpath(repo), "a folder from home": "~/reviews",
        "a folder that isn't there": os.path.join(repo, "gone"), "two slashes": "/" + repo, "a name alone": "reviews",
        "file://": "file://" + repo, "file:// in capitals": "FILE://" + repo, "file://localhost": "file://localhost" + repo,
        "a drive": "C:\\reviews", "a drive, with slashes": "c:/reviews", "a drive's own folder": "C:reviews",
        # the short SSH form without its user (the owner's decision 8 of Dec 24 on #839, P5-3): a host, an alias, or a drive
        "the short form without a user": "example.org:jo/reviews.git", "an alias of ssh's": "reviews:jo/reviews.git",
        "a digit and a colon": "1:reviews", "an underscore and a colon": "_:reviews", "a letter outside ASCII and a colon": "\u00e9:reviews",
        "a letter and a colon": "C:x", "the short form with an empty user": "@example.org:jo/reviews.git",
        "a user and no host": "git@:jo/reviews.git", "a user that starts as an option": "-oProxyCommand=x@example.org:jo/reviews.git",
        # brackets are for an IPv6 address after a user (#881's review, C3-1): git takes any text in them, a port too
        "brackets with no user": "[::1]:jo/reviews.git", "the user in the brackets": "[git@::1]:jo/reviews.git",
        "a bracket that isn't closed": "git@[::1:jo/reviews.git", "a name in brackets": "git@[example.org]:jo/reviews.git",
        "a name and a port in brackets": "git@[example.org:2222]:jo/reviews.git", "a number and a port in brackets": "git@[1:22]:reviews",
        "an IPv4 address in brackets": "git@[192.0.2.1]:reviews", "an option in brackets": "git@[-oProxyCommand=x]:reviews",
        "an IPv6 address with a zone": "git@[fe80::1%eth0]:reviews", "empty brackets": "git@[]:reviews",
        # a second host further on, as git reads it (#881's review, B4-2)
        "a host in brackets in the path": "git@example.org:jo/x@[evil.example]:y", "the same in a URL": "ssh://git@example.org/x@[evil.example:2222]/y",
        "the same, percent-encoded": "ssh://example.org/x%40%5Bevil.example%5D/y", "a host after the host": "ssh://example.org?@evil.example/x",
        # a short form git starts no ssh for (CR1 #927)
        "a short form whose path starts as an option": "git@example.org:-x", "a short form with :// in its path": "git@example.org:a://b",
        "text after the bracket": "git@[::1]x:reviews", "no path after the brackets": "git@[::1]:", "a URL after the brackets": "git@[::1]://reviews",
        "a share": r"\\host\share\reviews", "a share, with slashes": "//host/share/reviews", "a share, mixed": r"\/host\share",
        "a share as file://": r"file://\\host\share\reviews", "a share as file:////": "file:////host/share/reviews",
        "a WebDAV share": r"\\host@SSL\share\reviews", "a share by its long name": r"\\?\UNC\host\share\reviews",
        "a drive by its long name": r"\\?\C:\share\reviews", "a device": r"\\.\pipe\share", "a share with spaces around it": r"  \\host\share ",
        "git://": "git://example.org/jo/reviews.git", "http://": "http://example.org/jo/reviews.git", "http://, this computer": "http://127.0.0.1:8080/reviews",
        "a file's web address over http": "http://example.org/jo/reviews/blob/main/AppKata.md", "nostr://": "nostr://npub1k3nj8f2q/app-reviews",
        "ftp://": "ftp://example.org/reviews.git", "git+ssh://": "git+ssh://example.org/jo/reviews", "rsync://": "rsync://example.org/reviews"}


REFUSED = list(refused("/x"))


@pytest.mark.parametrize("what", REFUSED)
def test_an_address_that_is_not_https_or_ssh_is_refused_before_anything_looks_at_it(what, env, monkeypatch):
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)                 # a Trust in all but its address: it was added
    assert not sync.preview_trust(Http(), repo.url).error
    monkeypatch.chdir(os.path.dirname(repo))
    url = refused(str(repo))[what]
    keys = SshKeys()
    mine = [{"kind": "ssh", "fingerprint": keys.fingerprint(0), "key": keys.key(0)}]
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)",
               (url, "Stored", "AppKata.md", 1, first, "2026-01-01")).lastrowid
    db.x("INSERT INTO authorities(trust_id, kind, fingerprint, key) VALUES(?,?,?,?)", (tid, "ssh", keys.fingerprint(0), keys.key(0)))
    # every path the file system is asked about (os.path.exists, isfile and isdir all end in os.stat), and every program started
    real_stat, real_run, seen, started = os.stat, subprocess.run, [], []
    monkeypatch.setattr(os, "stat", lambda path, *args, **kw: (seen.append(str(path)), real_stat(path, *args, **kw))[1])
    monkeypatch.setattr(subprocess, "run", lambda cmd, *args, **kw: (started.append(cmd), real_run(cmd, *args, **kw))[1])
    said = faults_of(url)
    # (an address with the start of none of the three forms is told so first; one with such a start, what of it is no address's)
    assert (said[0] == gitsig.A_FORM) == (not read_as_an_address(url))
    p = sync.preview_trust(Http(), url)                                # typed
    assert p.error == under_the_field(said) and not p.signers and not p.repo_dir
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": url + " ", "name": "Reviews", "authorities": mine}]}, root)      # imported
    assert out["trusts"] == 0 and out["problems"] == ["Reviews: " + in_an_import(said)]
    sync.sync_trust(db, Http(), tid, root)                             # and the address a Trust already has
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("unreachable", apart(said), first)
    # nothing was started, and nothing asked about the folder, a share or a path that only looks like one
    assert started == [], started
    assert not [path for path in seen if "share" in path or "reviews" in path or path in (str(repo), "/" + repo)], seen
    r = " ".join(reqdocs.item("R7.6.1").split())
    assert ("The URL is an `https` or `ssh` URL, or the short SSH form with its user (`user@host:path`, as in `git@host:path`; "
            "any user, and a host that is an IPv6 address in brackets, `git@[::1]:path`), and nothing else") in r
    assert ("The short form without a user (`host:path`) is refused too, since what stands before its colon may be a host, an "
            "alias of the user's SSH configuration or, on Windows, a drive.") in r
    assert f'- "{address_words()[gitsig.A_FORM]}", which a short form without its user is told too' in r
    assert "before anything on this computer or the network is asked about it" in r and "folder or file on this computer" in r


# ---------------------------------------------------------------- what an address has, whatever its form
# #1042's review, P1-C151 with P1-157 and P1-158 (Low, latent), and P2-2. An https address's path was read for a
# file's ending and a `.git` part and otherwise handed on: a `#` or `?` before the `.git` part went to git inside
# the repository's address, an escaped control character was taken for a repository, a `..` part was found only
# after the clone, and a `.` or `..` beside an escaped `/` was read one way by the rule and another by its user.
# The class: a part of an address nobody reads before git does. The walk thru of Dec 29 (decisions 7 and 18) made
# it one rule for every address: no `?`, no `#`, no control character and no escaped `/` or `\`, whatever the
# form, and in an https path no `.` or `..` part. Each is a fault of its own, told with every other the address
# has, and held here for each place such a part can stand.
NOT_A_ROOTS_ADDRESS = {
    "a-query-after-the-ending": ("https://example.org/jo/reviews.git?ref=main", ["A_ROOT", "NO_QUERY"]),
    "a-query-before-the-ending": ("https://example.org/a?/jo/reviews.git", ["NO_QUERY"]),
    "a-fragment-after-the-ending": ("https://example.org/jo/reviews.git#readme", ["A_ROOT", "NO_FRAGMENT"]),
    "a-fragment-before-the-ending": ("https://example.org/a#/jo/reviews.git", ["NO_FRAGMENT"]),
    "both": ("https://example.org/jo/x?b#c@evil.example.git", ["NO_QUERY", "NO_FRAGMENT"]),
    "with-a-user-and-a-port": ("https://git@example.org:8443/jo/reviews.git?x", ["A_ROOT", "NO_QUERY"]),
    "a-query-in-an-ssh-url": ("ssh://git@example.org/jo/reviews?x.git", ["NO_QUERY"]),
    "a-fragment-in-an-ssh-url": ("ssh://git@example.org/jo/reviews#x.git", ["NO_FRAGMENT"]),
    "a-query-in-a-short-form": ("git@example.org:jo/reviews.git?x", ["A_ROOT", "NO_QUERY"]),
    "a-fragment-in-a-short-form": ("git@example.org:jo/re#views.git", ["NO_FRAGMENT"]),
    "a-control-character": ("https://example.org/jo/a%00b.git", ["NO_CONTROL"]),
    "a-line-end": ("https://example.org/jo/reviews%0A.git", ["NO_CONTROL"]),
    "a-line-end-in-small-letters": ("https://example.org/jo/reviews%0a.git", ["NO_CONTROL"]),
    "the-last-control-character": ("https://example.org/jo/reviews%1F.git", ["NO_CONTROL"]),
    "a-delete": ("https://example.org/jo/reviews%7f.git", ["NO_CONTROL"]),
    "a-tab": ("https://example.org/jo/%09/reviews.git", ["NO_CONTROL"]),
    "a-control-character-in-an-ssh-url": ("ssh://example.org/jo/x%0Ay.git", ["NO_CONTROL"]),
    "a-control-character-in-a-short-form": ("git@example.org:jo/x%00y.git", ["NO_CONTROL"]),
    "a-control-character-written-out": ("https://example.org/jo/revi\x07ews.git", ["NO_CONTROL"]),
    "up-a-folder": ("https://example.org/jo/../reviews.git", ["NO_DOT_PARTS"]),
    "up-a-folder-escaped": ("https://example.org/jo/%2e%2E/reviews.git", ["NO_DOT_PARTS"]),
    "up-a-folder-half-escaped": ("https://example.org/jo/.%2e/reviews.git", ["NO_DOT_PARTS"]),
    "the-same-folder": ("https://example.org/jo/./reviews.git", ["NO_DOT_PARTS"]),
    "the-same-folder-escaped": ("https://example.org/jo/%2E/reviews.git", ["NO_DOT_PARTS"]),
    "up-a-folder-at-the-end": ("https://example.org/jo/reviews.git/..", ["A_ROOT", "NO_DOT_PARTS"]),
    "up-a-folder-with-a-backslash": ("https://example.org/jo\\..\\reviews.git", ["NO_DOT_PARTS"]),
    "a-long-path": ("https://example.org/" + "a/b/" * 40_000 + "%00/reviews.git", ["NO_CONTROL"]),
    # decision 18: every escaped "/" or "\" (it took one between plain names, and refused one beside a "." or ".." part)
    "an-escaped-slash-between-names": ("https://example.org/jo/docs%2Freviews.git", ["NO_ESCAPED_SLASH"]),
    "a-small-escaped-slash": ("https://example.org/jo%2freviews.git", ["NO_ESCAPED_SLASH"]),
    "an-escaped-backslash": ("https://example.org/jo/docs%5Creviews.git", ["NO_ESCAPED_SLASH"]),
    "a-small-escaped-backslash": ("https://example.org/jo/docs%5creviews.git", ["NO_ESCAPED_SLASH"]),
    "up-a-folder-with-an-escaped-slash": ("https://example.org/jo/docs/..%2Freviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "up-a-folder-between-escaped-slashes": ("https://example.org/jo/x%2F..%2Freviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "the-same-folder-between-escaped-slashes": ("https://example.org/jo/a%2F.%2Fb/reviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "up-a-folder-all-escaped": ("https://example.org/jo/docs%2F%2e%2E%2Freviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "up-a-folder-with-an-escaped-backslash": ("https://example.org/jo/docs%5C..%5creviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "up-a-folder-with-one-of-each": ("https://example.org/jo/docs%2F..\\reviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "the-same-folder-at-an-escaped-start": ("https://example.org/jo/.%5Creviews.git", ["NO_ESCAPED_SLASH", "NO_DOT_PARTS"]),
    "an-escaped-slash-in-an-ssh-url": ("ssh://git@example.org/jo%2Freviews.git", ["NO_ESCAPED_SLASH"]),
    "an-escaped-backslash-in-a-short-form": ("git@example.org:jo%5creviews.git", ["NO_ESCAPED_SLASH"]),
    "an-escaped-slash-before-the-host": ("https://example.org%2F@evil.example/reviews.git", ["A_USER", "NO_ESCAPED_SLASH"]),
}


@pytest.mark.parametrize("url, faults", [pytest.param(*case, id=name) for name, case in NOT_A_ROOTS_ADDRESS.items()])
def test_an_address_that_holds_what_no_roots_address_does_is_refused_before_git_with_each_fault(tmp_path, monkeypatch, url, faults):
    from appkata_core import transfer
    said = [getattr(gitsig, name) for name in faults]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"a program was started: {a}"))
    started = time.monotonic()
    assert faults_of(url) == said and time.monotonic() - started < 2
    p = sync.preview_trust(Http(), url)
    assert p.faults == said and p.error == under_the_field(said)
    out = transfer.apply(DB(str(tmp_path / "appkata.db")), Http(), {"trusts": [{"url": url, "name": "One"}]}, str(tmp_path))
    assert out["trusts"] == 0 and out["problems"] == ["One: " + in_an_import(said)]


def test_what_a_roots_path_may_hold_is_still_taken_and_r7_6_1_says_the_rule():
    for url in ("https://example.org/jo/my%20reviews.git", "https://example.org/~jo/a..b.git", "https://example.org/jo/.../r.git",
                "https://example.org/jo/.reviews.git", "https://example.org/jo/reviews..git", "https://example.org/jo/100%25.git",
                "https://example.org/jo/a%3Fb.git", "https://example.org/jo/a%23b.git", "https://example.org/jo/r%C3%A9zensionen.git",
                "https://example.org/jo/a..b/.hidden/r.git", "https://example.org/jo/50%/x%zz/r.git", "https://example.org/jo\\reviews.git",
                # (an escape is read once: "%252E" is the text "%2E", no dot, and "%252F" the text "%2F", no slash)
                "https://example.org/jo/%252E%252E/r.git", "https://example.org/jo/a%252Fb.git", "ssh://git@example.org/jo/a%255Cb.git",
                # an SSH address's path is git's and ssh's to read, as before: a ".." part of it too
                "ssh://git@example.org/jo/../reviews.git", "git@example.org:../reviews.git", "git@example.org:jo/./reviews.git"):
        assert gitsig.locate(url) == gitsig.Location(url), url
    said = " ".join(reqdocs.item("R7.6.1").split())
    assert ("Whatever its form, an address has no white space, no `?` and no `#`, no control character, written out or with `%` (`%00` to "
            "`%1F`, `%7F`), and no `/` or `\\` written with `%` (`%2F`, `%5C`, in any case): no repository's root needs one. The path of an "
            "`https` address has no part that is `.` or `..`, written with `%2E` too.") in said
    assert "An address is refused before git is run and before anything on this computer or the network is asked about it" in said


# The walk thru of Dec 29, the owner's rules for a message about a value ("Messages an app shows", the shared
# agents/CLAUDE.md): under a field it speaks of the value and says what a correct one is ("Address must ..."), apart
# from the field it has the label that ties it to the value ("Trust address must ..."), every fault is found and
# shown, one a line, and a value that is missing is told that alone. An address was told the first refusal it met,
# as "Trust address unsupported: ...", one sentence of up to 420 characters for the whole of what its form is held
# to. The class is "a message that says a rule, not what this value breaks", and it is held here for all of them:
# every text there is, an address with every fault at once, and one whose start can't be read.
def test_every_fault_of_an_address_has_its_code_and_is_told_one_a_line_in_the_owners_form():
    words = address_words()
    # every fault is one of the module's codes, each with the words it is told in, and no two share either. The words
    # are the one table's (`wording.TABLE`, agents#49's "one table of codes to templates"), and the module holds none
    assert not hasattr(gitsig, "ADDRESS_FAULTS") and gitsig._AS_TOLD == wording.codes("address-") == tuple(words)
    named = {name: value for name, value in vars(gitsig).items() if isinstance(value, str) and name.isupper() and value.startswith("address-")}
    assert sorted(named.values()) == sorted(words) and len(set(named.values())) == len(named) == len(set(words.values())) == 26
    assert all(re.fullmatch(r"address(-[a-z]+)+", code) for code in words)
    assert (gitsig.REQUIRED, gitsig.A_ROOT) == ("address-required", "address-must-end-in-git")          # (the two the owner named)
    # the words are made from the code, in the owner's form: what a correct address is or has, never what this one
    # isn't, never the app's name, and R7.6.1 lists each as it is told
    said = " ".join(reqdocs.item("R7.6.1").split())
    for code, fault in words.items():
        assert f'"{fault}"' in said, code
        assert "AppKata" not in fault and "unsupported" not in fault and not fault.endswith(".") and "\n" not in fault, code
        assert (fault == "is required") == (code == gitsig.REQUIRED) and (code == gitsig.REQUIRED or re.match(r"must (be|have|start with) ", fault)), code
        assert not re.search(r"\b(isn't|not|cannot|can't|over|invalid|wrong)\b", fault), code
    # an address with a fault of every piece is told each, in the order it is read, then what holds of the whole
    many = "HTTPS://jo+x:pw@exa mple.org:99999/a/../b?c#d%2F%00"
    codes = [gitsig.HTTPS_IN_SMALL_LETTERS, gitsig.A_USER, gitsig.NO_PASSWORD, gitsig.AN_HTTPS_HOST, gitsig.A_PORT, gitsig.A_ROOT,
             gitsig.NO_SPACE, gitsig.NO_CONTROL, gitsig.NO_QUERY, gitsig.NO_FRAGMENT, gitsig.NO_ESCAPED_SLASH, gitsig.NO_DOT_PARTS]
    assert faults_of(many) == codes
    p = sync.preview_trust(Http(), many)
    assert p.faults == codes and p.error.split("\n") == [f"Address {words[code]}" for code in codes]           # under the field: a line each
    with pytest.raises(gitsig.AddressError) as e:
        gitsig.locate(many)
    assert str(e.value).split("\n") == [f"Trust address {words[code]}" for code in codes] == e.value.said(wording.TRUST_ADDRESS).split("\n")
    assert faults_of("SSH://-x@[example.org]:0x16") == [gitsig.SSH_IN_SMALL_LETTERS, gitsig.A_USER, gitsig.AN_SSH_HOST, gitsig.A_PORT, gitsig.A_PATH, gitsig.A_ROOT]
    assert faults_of("-x@münchen.example:-a://b@[c]") == [gitsig.A_USER, gitsig.AN_SSH_HOST, gitsig.A_SHORT_PATHS_START, gitsig.NO_SCHEME_IN_A_SHORT_PATH,
                                                         gitsig.NO_HOST_IN_BRACKETS_AFTER_ITS_HOST, gitsig.A_ROOT]
    # where the start is no form's, nothing can be said of a user, a host or a path, and what holds of any address still is
    assert faults_of("example.org/jo/re views?x#y%5c%1f") == [gitsig.A_FORM, gitsig.A_ROOT, gitsig.NO_SPACE, gitsig.NO_CONTROL, gitsig.NO_QUERY,
                                                              gitsig.NO_FRAGMENT, gitsig.NO_ESCAPED_SLASH]
    assert faults_of("http://jo:pw@example.org:99999/a/../reviews.git") == [gitsig.A_FORM]
    assert ("An address whose start is none of the three forms is told so, and still told what holds of an address whatever its form: its "
            "`.git` ending, white space, a control character, `?`, `#` and an escaped `/` or `\\`.") in said
    assert ("Every fault a refused address has is found and told, one a line, never only the first, and each says what an address must be "
            'or have. Under the Add trust dialog\'s field the line starts "Address", as in "Address must start with https://, ssh:// or '
            'user@"; where the message stands apart from the field, in a Trust\'s problem (R10.8) or an import\'s (R11.2), it starts "Trust '
            'address".') in said


@pytest.mark.parametrize("url", ["", " ", "\n\t ", None])
def test_an_address_that_is_missing_is_told_that_it_is_required_and_nothing_else(url, env, no_clone):
    from appkata_core import transfer
    repo, db, root = env
    assert faults_of(url) == [gitsig.REQUIRED] == ["address-required"]
    p = sync.preview_trust(Http(), url or "")
    assert p.faults == [gitsig.REQUIRED] and p.error == under_the_field(p.faults) and "\n" not in p.error
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)", (url or "", "r", "AppKata.md", 1, "", "")).lastrowid
    sync.sync_trust(db, Http(), tid, root)
    assert db.one("SELECT problem_detail FROM trusts WHERE id=?", (tid,))["problem_detail"] == apart([gitsig.REQUIRED])
    # Add trust's Check asks about an empty field too: it returned at once, and nothing was said (R7.6.2)
    with open(written.path("src/appkata/qml/AddTrustDialog.qml"), encoding="utf-8") as f:
        dialog = f.read()
    assert "function check() { checking = true; p = null; backend.previewTrust(urlBox.text.trim()) }" in dialog
    assert 'text: "Trust address"' in dialog and 'placeholder: "https://github.com/owner/reviews.git"' in dialog and "or AppKata.md" not in dialog
    said = " ".join(reqdocs.item("R7.6.1").split())
    assert 'An address that is missing is told "Address is required" and nothing else.' in said
    assert ('1. Enter the Trust\'s address (R7.6.1) in the **Trust address** field and press **Check**. A refused address is told what it must be '
            'under the field, each fault a line; an empty field is told "Address is required".') in " ".join(reqdocs.item("R7.6.2").split())


# ---------------------------------------------------------------- the file a Trust is (R7.6.2; #839's review, P3-2)
# A Trust's file is looked for in its repository: AppKata.md in the root, then in docs/. An import's entry could name
# the file (its `path`), and one that wasn't there was answered with the root's AppKata.md without a word: a Trust
# added for a file nothing named (#839's review, P3-2), so a file that was named was that file or a refusal. Since an
# address is a repository's root (R7.6.1) nothing else names a file, and the entry's `path` still did: any file of
# the repository, which Add trust of the same address never gives, and an entry written before the repository moved
# its AppKata.md into docs/ was refused where Add trust found the file (#1057's review, P1-4; latent). How it
# slipped past: the walk thru's decision was about what an address is, and an import's entry is no address. The
# class is "one fact (which file is the Trust's) answered by two rules", so there is one: the file is looked for,
# for every Trust, however it is added, and an entry's `path` is read by nothing.
@pytest.fixture
def folders(env, monkeypatch):
    """A repository with an AppKata.md in its root and in two folders, each with its own row, and every
    clone made from it, whatever address is asked for: (the repository, its commit)."""
    repo = env[0]
    for n, folder in enumerate(("", "r\u00e9zensionen/", "a b/")):
        write(repo, TABLE + row("Xz", 5 - n), folder + "AppKata.md")
    first = devtools.commit(repo, "first", ssh_seed=A)
    real = gitsig.fetch
    monkeypatch.setattr(gitsig, "fetch", lambda loc, dest, **kw: real(gitsig.Location(repo.url), dest, **kw))
    return repo, first


def test_a_trusts_file_is_the_one_looked_for_whatever_else_the_repository_holds(folders):
    repo, first = folders
    assert gitsig.find_file(repo, first) == "AppKata.md"                       # the root's, with one in each of two folders beside it
    assert list(inspect.signature(gitsig.find_file).parameters) == ["repo", "tip"]         # nothing names another
    git_(repo, "rm", "-q", "AppKata.md")
    write(repo, TABLE, "Docs/APPKATA.md")
    second = devtools.commit(repo, "second", ssh_seed=A)
    assert gitsig.find_file(repo, second) == "Docs/APPKATA.md"                 # then docs/'s, without regard to case
    git_(repo, "rm", "-q", "-r", "Docs")
    third = devtools.commit(repo, "third", ssh_seed=A)
    with pytest.raises(gitsig.GitError, match="no AppKata.md in the repository root or docs/ folder"):
        gitsig.find_file(repo, third)                                          # the two folders' files are no Trust's


def test_add_trust_and_an_import_look_for_the_same_file_whatever_path_an_entry_names(env, folders):
    from appkata_core import transfer
    repo, db, root = env
    auths = {"authorities": [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]}
    # Add trust: the root's, whatever else the repository holds. Nothing in an address names another.
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.path, p.apps) == ("AppKata.md", 1), p.error
    assert sync.preview_trust(Http(), repo.url + "/a%20b/AppKata.md").faults == [gitsig.A_ROOT]
    # An import: the same file, whether its entry names none, one that is there, or one that isn't. It was the file
    # named: `a b/AppKata.md` with its own row for the second, and "no gone/AppKata.md in the repository" for the third
    for path in (None, "a b/AppKata.md", "gone/AppKata.md", "r\u00e9zensionen/AppKata.md", "\nERROR forged"):
        db.x("DELETE FROM trusts")
        entry = {"url": "https://example.org/jo/reviews.git", "name": "Reviews", **auths, **({} if path is None else {"path": path})}
        out = transfer.apply(db, Http(), {"sources": [], "trusts": [entry]}, root)
        t = db.one("SELECT id, path FROM trusts")
        assert out["trusts"] == 1 and out["problems"] == [] and t["path"] == "AppKata.md" == p.path, (path, out)
        assert rows(db, t["id"])["Xz"]["trust"] == 5, path                     # the root's row, not a folder's
    # ...and at each sync after it
    tid = t["id"]
    write(repo, TABLE + row("Xz", 1))
    devtools.commit(repo, "second", ssh_seed=A)
    t = synced(env, tid)
    assert (t["problem"], t["path"]) == ("", "AppKata.md") and rows(db, tid)["Xz"]["trust"] == 1
    # An export names no file, and an entry written when the file was in the root is imported once the repository has
    # moved it into docs/: it is looked for, as Add trust looks for it. With its `path` it was refused
    written_before = transfer.export(db, {})["trusts"][0]
    assert "path" not in written_before and written_before["url"] == "https://example.org/jo/reviews.git"
    os.makedirs(os.path.join(repo, "docs"))
    git_(repo, "mv", "AppKata.md", "docs/AppKata.md")
    devtools.commit(repo, "moved", ssh_seed=A)
    assert sync.preview_trust(Http(), repo.url).path == "docs/AppKata.md"
    db.x("DELETE FROM trusts")
    out = transfer.apply(db, Http(), {"trusts": [{**written_before, "path": "AppKata.md"}]}, root)
    assert out["trusts"] == 1 and out["problems"] == [] and db.one("SELECT path FROM trusts")["path"] == "docs/AppKata.md", out
    said = " ".join(reqdocs.item("R7.6.2").split())
    assert "2. AppKata looks for `AppKata.md` in the repository's root, then in `docs/`. The file must exist." in said and "points to a file" not in said
    r = " ".join(reqdocs.item("R11.2").split())
    assert "Its file is looked for as Add trust looks for it (R7.6.2): an entry of the file names none, and an export writes none." in r
    assert "its path must be the file its address names" not in r
    assert not hasattr(transfer, "IMPORT_PATH_IS_ANOTHER_FILE")
    source = inspect.getsource(transfer)
    assert '"path"' not in source and "find_file(repo, tip)" in source           # no entry's path is read, and none is written


def test_a_clone_takes_its_repository_as_a_repository_whatever_it_starts_with(tmp_path, monkeypatch):
    # the finding's own run: with a colon in the folder's path git took the folder for a URL and ran the
    # "--upload-pack" it had read as an option. `locate` refuses such an address; `fetch` holds on its own
    marker = tmp_path / "marker"
    monkeypatch.chdir(tmp_path)              # git makes its work tree folder here before it connects
    dest = tmp_path / ("ab" if os.name == "nt" else "a:b") / "repo"
    with pytest.raises(gitsig.GitError):
        gitsig.fetch(gitsig.Location(f"--upload-pack=touch {marker};:"), str(dest))
    assert not marker.exists() and not dest.exists()


CONTROLS = ["https://example.invalid/\x00x", "ssh://host/a\x00b", "host:rep\x00o", "https://example.org/jo/reviews\x7f",
            "git@example.org:jo/\x1breviews.git", "https://exam\x01ple.org/jo/reviews", "\x00",
            # the first character after "://" had a class of its own, which took any of them but white space (B2-3)
            "https://\x00host/x", "ssh://\x01host/x", "git://\x7fhost/r", "https://\x1bhost/x", "http://\x00", "\x01host:repo"]


@pytest.mark.parametrize("url", CONTROLS)
def test_an_address_with_a_control_character_is_refused_where_it_is_typed_and_in_an_import(url, env, monkeypatch):
    # #839's review, B1-2: `\S` took a NUL for part of an address, and starting git with one raises a ValueError,
    # which is no GitError: Add trust's worker ended without an answer, and an import stopped part-way
    from appkata_core import transfer
    repo, db, root = env
    started = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, *args, **kw: started.append(cmd))
    said = faults_of(url)
    assert gitsig.NO_CONTROL in said
    assert sync.preview_trust(Http(), url).error == under_the_field(said)
    data = {"sources": [], "trusts": [{"url": url, "name": "Reviews", "authorities": [{"kind": "ssh", "fingerprint": "SHA256:x"}]},
                                      {"url": "ftp://example.org/next", "name": "Next", "authorities": []}]}
    out = transfer.apply(db, Http(), data, root)
    assert out["problems"] == ["Reviews: " + in_an_import(said), "Next: " + in_an_import([gitsig.A_FORM, gitsig.A_ROOT])]        # and it went on to the next
    assert started == []


@pytest.mark.parametrize("error", [RuntimeError("something nobody\nexpected"), ValueError("embedded null byte"), OSError(28, "No space left"),
                                   KeyError()], ids=lambda e: type(e).__name__)
def test_a_preview_that_fails_unexpectedly_answers_with_its_error(env, monkeypatch, error):
    # the thread behind Add trust has nobody to pass an error to: one that left preview_trust left the dialog waiting
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)

    def fetch(*args, **kw):
        raise error
    monkeypatch.setattr(gitsig, "fetch", fetch)
    p = sync.preview_trust(Http(), repo.url)
    said = {"RuntimeError": "something nobody expected", "ValueError": "embedded null byte", "OSError": "[Errno 28] No space left",
            "KeyError": "KeyError"}[type(error).__name__]
    assert p.error == f"This Trust couldn't be read: {said}." and not p.signers and not p.repo_dir
    monkeypatch.setattr(tempfile, "mkdtemp", fetch)               # before the clone's folder is made, too
    assert sync.preview_trust(Http(), repo.url).error == f"This Trust couldn't be read: {said}."


@pytest.fixture
def no_clone(monkeypatch):
    """git as it is, with what it was asked kept: a refused address never gets as far as a clone."""
    asked, real = [], gitsig.git
    monkeypatch.setattr(gitsig, "git", lambda repo, *args, **kw: (asked.append(args), real(repo, *args, **kw))[1])
    yield
    assert not [a for a in asked if a[0] in ("clone", "fetch")], asked


def test_adding_a_trust_says_that_its_address_is_refused(env, tmp_path, no_clone):
    p = sync.preview_trust(Http(), f"--upload-pack=touch {tmp_path / 'marker'};:")
    assert p.faults == [gitsig.A_FORM, gitsig.A_ROOT, gitsig.NO_SPACE] and p.error == under_the_field(p.faults)       # the Add trust dialog's message: each fault a line
    assert not p.signers and not p.repo_dir and not (tmp_path / "marker").exists()


def test_an_import_says_that_a_trusts_address_is_refused(env, tmp_path, no_clone):
    # R11.2: the file may be someone else's, and a Trust's URL in it was cloned before anything was checked
    from appkata_core import transfer
    repo, db, root = env
    data = {"sources": [], "trusts": [{"url": f"--upload-pack=touch {tmp_path / 'marker'};:", "name": "Reviews",
                                       "authorities": [{"kind": "ssh", "fingerprint": "SHA256:x"}]}]}
    out = transfer.apply(db, Http(), data, root)
    assert out["trusts"] == 0 and out["problems"] == ["Reviews: " + in_an_import([gitsig.A_FORM, gitsig.A_ROOT, gitsig.NO_SPACE])]
    assert not db.all("SELECT 1 FROM trusts") and not (tmp_path / "marker").exists()


def test_a_sync_of_a_trust_with_a_refused_address_shows_it_as_unreachable(env, tmp_path, no_clone):
    from appkata_core.db import now
    repo, db, root = env
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)",
               (f"--upload-pack=touch {tmp_path / 'marker'};:", "r", "AppKata.md", 1, "", now())).lastrowid
    sync.sync_trust(db, Http(), tid, root)
    t = db.one("SELECT * FROM trusts WHERE id=?", (tid,))
    assert (t["problem"], t["problem_detail"]) == ("unreachable", apart([gitsig.A_FORM, gitsig.A_ROOT, gitsig.NO_SPACE])) and not (tmp_path / "marker").exists()


def test_export_includes_trust_score(tmp_path):
    from appkata_core import transfer
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    db.x("INSERT INTO trusts(url, name, path, enabled, added_at) VALUES(?,?,?,?,?)", ("https://example.org/r.git", "r", "AppKata.md", 1, now()))
    db.x("UPDATE trusts SET score=5")
    assert transfer.export(db, {})["trusts"][0]["score"] == 5


def test_appkata_itself_has_trust_5(tmp_path):
    # R10.6.4: you're running it, so a Trust's lower value (or a veto) doesn't apply
    from appkata_core import APPKATA_REPO, catalog
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)",
               ("https://example.org/r.git", "r", "AppKata.md", 1, "abc1234", now())).lastrowid
    db.x("INSERT INTO reviews(trust_id, url, app, source, tags, trust, rating, section, settings) VALUES(?,?,?,?,?,?,?,?,?)",
         (tid, APPKATA_REPO, "AppKata", APPKATA_REPO, "[]", 0, 2, "", "{}"))
    a = next(x for x in catalog.build(db) if x["url"] == APPKATA_REPO)
    assert a["trust"] == 5.0 and not a["vetoed"] and a["rating"] == 2


# ---------------------------------------------------------------- #945's review, pass 1
# U01-6. An Authority's owner added a signing subkey, S2, at the key server alone. A tip has two changes by that key
# that neither is built on: one signed with S2, one with a subkey AppKata's copy has. The second is good, so the key
# server's copy is taken in before it passes (R10.7.4), S2 with it; the first, when it was checked before that, kept
# its "the key couldn't be found". So the same tip was applied or halted by which of two key files has the earlier
# name, and by the order of a file's two owners, and the halted one asked the key server for the one key twice.
# How it slipped past: the tests of `fresh` have one change by the key, and the tests of two owners (#930) are
# of Add trust and an import, whose keys came in before any check. The class is #899's once more, an answer that
# depends on the order things are met in: a check made with keys that have changed since is no verdict. So each
# pair of the Trust's files is judged here with the stale check met first and met second, for both ways a newer
# copy clears a check (a subkey it adds, a later date it gives).
@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("stale", ["on the side branch", "on main"])
@pytest.mark.parametrize("was", ["a key that couldn't be found", "a key past its date"])
@pytest.mark.parametrize("files", ["two key files", "a key file and AppKata.md", "AppKata.md and a key file", "two owners of AppKata.md"])
def test_a_check_made_before_a_key_changed_is_made_again_whichever_file_or_owner_was_judged_first(env, monkeypatch, files, was, stale, parents):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first")
    on_side, on_main = {"two key files": ((".appkata/keys/a.asc", "a\n"), (".appkata/keys/b.asc", "b\n")),
                        "a key file and AppKata.md": ((".appkata/keys/a.asc", "a\n"), ("AppKata.md", TABLE + row("Xz", 4))),
                        "AppKata.md and a key file": (("AppKata.md", TABLE + row("Xz", 4)), (".appkata/keys/a.asc", "a\n")),
                        "two owners of AppKata.md": (("AppKata.md", TABLE + row("Xz", 4)), ("AppKata.md", TABLE + row("Xz", 4)))}[files]
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, on_side[1], on_side[0])
    a = devtools.commit(repo, "on the side branch")
    git_(repo, "checkout", "-q", "main")
    write(repo, on_main[1], on_main[0])
    b = devtools.commit(repo, "on main")
    m = joined(repo, ["side"], parents, **FORGE)
    main_key, subkey = "A" * 40, "B" * 40
    needs_newer = a if stale == "on the side branch" else b
    jo = gitsig.Authority("gpg", main_key, "the copy AppKata has")
    asked, checks = [], []

    def check_commit(repo, commit, keys=None):          # gpg's answers, for a key whose newer copy clears one commit's check
        checks.append(commit)
        if commit not in (a, b):
            return gitsig.Check(commit, "unsigned")
        if commit == needs_newer and keys != ["the key server's copy"]:
            if was == "a key that couldn't be found":
                return gitsig.Check(commit, "nokey", gitsig.Signer("gpg", subkey))
            return gitsig.Check(commit, "bad", gitsig.Signer("gpg", main_key), reason=gitsig.EXPIRED)
        return gitsig.Check(commit, "good", gitsig.Signer("gpg", main_key))

    def fresh(fingerprint):
        asked.append(fingerprint)
        if len(asked) > 1:
            return False
        jo.key = "the key server's copy"
        return True
    monkeypatch.setattr(gitsig, "check_commit", check_commit)
    adv = gitsig.judge(repo, m, "AppKata.md", first, [jo], None, fresh)
    if adv.problem and files == "two owners of AppKata.md":
        # Judging a file stops at its first owner that doesn't pass (B2-6, decision 18), so where that is the one whose
        # check a newer copy clears, the other owner is never come to and nothing asks for the copy: the check that
        # stands was made with the keys as they still are, which is the rule here. The sync then looks for the key
        # of the commit it halted at and judges again (`sync.follow`): the test below, with gpg, in each order.
        assert adv.stopped.commit == needs_newer == checks[0] and not asked and jo.key == "the copy AppKata has", (adv.problem, checks)
        jo.key = "the key server's copy"
        adv = gitsig.judge(repo, m, "AppKata.md", first, [jo], None, fresh)
    assert (adv.problem, adv.file, adv.verified) == ("", "", m), (adv.problem, adv.file)
    assert sorted(chk.commit for chk in adv.applied) == sorted([a, b]) and all(chk.status == "good" for chk in adv.applied)
    r = " ".join(reqdocs.item("R10.7.4").split())
    assert ("That holds whichever of the key's changes AppKata checked first: a check made before the key server's copy came "
            "in is made again, a key file's owner's too") in r


@needs_gpg
@pytest.mark.parametrize("parents", ["its own first", "the other one first"])
@pytest.mark.parametrize("new_subkey_signs", ["on the side branch", "on main"])
@pytest.mark.parametrize("files", ["two key files", "two owners of AppKata.md"])
def test_a_sync_applies_two_changes_by_a_key_whose_new_subkey_the_key_server_alone_has_and_asks_for_it_once(env, gnupg, files, new_subkey_signs, parents):
    # U01-6 as it was found, with gpg's own answers and a whole sync: the halted naming and order said "The OpenPGP
    # key ... that signed ..., which last changed .appkata/keys/a.asc, couldn't be found", after two requests
    repo, db, root = env
    fpr, s1, s2, published, today = jos_key_with_subkeys(gnupg, "in its dates")
    write(repo, TABLE + row("Xz", 5))
    write(repo, published, ".appkata/keys/jo.asc")
    first = devtools.commit(repo, "first", gpg_key=s1 + "!", gnupghome=gnupg)
    tid = sync.add_trust(db, sync.preview_trust(KeyServer(), repo.url), root)
    by_s1, by_s2 = ({"gpg_key": sub + "!", "gnupghome": gnupg} for sub in (s1, s2))
    side_by, main_by = (by_s2, by_s1) if new_subkey_signs == "on the side branch" else (by_s1, by_s2)
    git_(repo, "checkout", "-q", "-b", "side")
    if files == "two key files":
        write(repo, published + "\n", ".appkata/keys/a.asc")
    else:
        write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "on the side branch", **side_by)
    git_(repo, "checkout", "-q", "main")
    if files == "two key files":
        write(repo, published + "\n", ".appkata/keys/b.asc")
    else:
        write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "on main", **main_by)
    m = joined(repo, ["side"], parents, **FORGE)            # unsigned: neither change is vouched for
    http = KeyServer({fpr: today, s2: today})
    t = synced_with(env, tid, http)
    assert (t["problem"], t["problem_detail"], t["verified_commit"]) == ("", "", m), dict(t)
    # one key, one request (R10.7.4): by the Authority's fingerprint, before the change the stored subkey signed passes,
    # or by the new subkey's, where the commit it signed is the owner of AppKata.md that is judged first (B2-6)
    assert len(http.asked) == 1 and http.asked[0] in (KEY_SERVER + fpr, KEY_SERVER + s2), http.asked
    assert files == "two owners of AppKata.md" or http.asked == [KEY_SERVER + fpr]
    assert gitsig.key_fingerprints(stored_key(db, tid, fpr)) == {fpr, s1, s2}


# F1. Only a check that failed counted toward VOUCH_TRIES, and a commit was checked before anything asked whether it
# could vouch: one whose signature names an Authority's key, verifies, and is built on no owner that waits cost a
# check and counted for nothing. A removed key file is "as the tip has it" in every commit that never had it, so
# whoever can push removed one and merged in, unsigned, commits the Authority had signed elsewhere: a check for each
# at every follower's sync, where decision 8 means 16 a file. How it slipped past: the test of the limit has
# one line of history, where every commit above the owner is built on it. The class is "work spent on a commit
# before the cheap question that rules it out": which owners a commit is built on is read from the history, with
# no signature, so it is asked first, and every check made is of an owner or of a commit that could vouch for one.
@pytest.mark.parametrize("history", ["the Authority's commits from elsewhere, merged in", "the Authority's commits on another owner's line"])
def test_no_commit_is_checked_that_is_built_on_no_owner_that_waits_however_many_an_authority_signed(env, monkeypatch, history):
    repo, db, root = env
    write(repo, "an old key\n", ".appkata/keys/old.asc")
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    signed = []
    if history.endswith("merged in"):
        git_(repo, "checkout", "-q", "--orphan", "elsewhere")
        git_(repo, "rm", "-rqf", ".")
        for n in range(gitsig.VOUCH_TRIES + 4):                 # another project of the Authority's: none of the Trust's files
            write(repo, f"{n}\n", "README.md")
            signed.append(devtools.commit(repo, f"elsewhere {n}", ssh_seed=A))
        git_(repo, "checkout", "-q", "-f", "main")
        git_(repo, "rm", "-q", ".appkata/keys/old.asc")
        waits = devtools.commit(repo, "remove a key", author="Eve", email="eve@x.org")          # no key needed
        git_(repo, "merge", "-q", "--no-ff", "--allow-unrelated-histories", "-m", "merge", "elsewhere")
        file, passes = ".appkata/keys/old.asc", []
    else:
        git_(repo, "checkout", "-q", "-b", "side")
        write(repo, TABLE + row("Xz", 4))
        passes = [devtools.commit(repo, "Trust 4, again", ssh_seed=A)]
        for n in range(gitsig.VOUCH_TRIES + 4):
            write(repo, f"{n}\n", "README.md")
            signed.append(devtools.commit(repo, f"work {n}", ssh_seed=A))
        git_(repo, "checkout", "-q", "main")
        write(repo, TABLE + row("Xz", 4))
        waits = devtools.commit(repo, "Trust 4", author="Sam", email="sam@x.org")
        joined(repo, ["side"], "its own first", **FORGE)
        file = "AppKata.md"
    got = gitsig.Owned(repo, tip(repo), "AppKata.md", first)
    assert set(got.owners[file]) == {waits, *passes} and set(signed) <= set(got.above(file))
    assert all(built_on(got, file, c) == set(passes) for c in signed)
    real, checked = gitsig.check_commit, []
    monkeypatch.setattr(gitsig, "check_commit", lambda repo, commit, keys=None: (checked.append(commit), real(repo, commit, keys))[1])
    auths = sync.authorities_for(db, tid)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, auths)
    assert (adv.problem, adv.file, adv.stopped.commit, adv.verified) == ("unsigned", file, waits, first)
    # it was one for each commit the Authority signed. (The other owner is checked where it comes first: B2-6)
    assert waits in checked and set(checked) <= {waits, *passes}, len(checked)
    # the Authority's commit on top is built on the owner that waits, and vouches (R10.7.5)
    write(repo, "read\n", "NOTES.md")
    read = devtools.commit(repo, "read and agreed", ssh_seed=A)
    del checked[:]
    adv = gitsig.judge(repo, read, "AppKata.md", first, auths)
    assert adv.problem == "" and sorted(checked) == sorted([waits, *passes, read])
    assert sorted(chk.commit for chk in adv.applied) == sorted([*passes, read])
    assert ("among the commits that are built on an owner that doesn't pass and whose signature names an enabled Authority's "
            "key: no other commit is checked, however many an Authority signed") in " ".join(reqdocs.item("R10.7.5").split())


# U01-1. A port is "a number up to 65535 however many digits write it" since #928, and the number was read with
# `int()`, which Python refuses for a text of more than 4,300 digits with a ValueError: no GitError, so `locate`
# passed it on, and an import, which expects a refused address to be a GitError, ended there for the whole file.
# How it slipped past: the generators' longest port had ten digits. The class is "a refusal that isn't the error its
# callers expect": `locate` answers any text with an address or a GitError, which the texts below hold it to, at
# each place an address comes from.
@pytest.mark.parametrize("form", ["ssh://git@example.org{}/jo/reviews.git", "https://example.org{}/jo/reviews.git"])
def test_a_port_written_with_thousands_of_digits_is_read_as_the_number_it_is(env, form, no_clone):
    from appkata_core import transfer
    repo, db, root = env
    said = gitsig.A_PORT
    target = gitsig.ssh_target if form.startswith("ssh") else gitsig.https_target
    for digits in ("0" * 4400 + "22", "0" * 4400 + "65535", "0" * 100000 + "1"):
        assert gitsig.locate(form.format(":" + digits)).clone_url == form.format(":" + digits) and target(form.format(":" + digits))[2] == digits
    refused = [form.format(":" + digits) for digits in ("9" * 4400, "0" * 4400 + "65536", "1" + "0" * 4400, "0" * 4400 + "100000")]
    for url in refused:
        assert faults_of(url) == [said] and target(url) is None
        assert sync.preview_trust(Http(), url).faults == [said]          # it was "This Trust couldn't be read"
    # an import says so of each such Trust and goes on with the file's other ones (R11.2): it ended at the first
    out = transfer.apply(db, Http(), {"sources": [], "trusts": [{"url": url, "name": f"Reviews {n}", "authorities": []}
                                                                 for n, url in enumerate(refused)]}, root)
    assert out["problems"] == [f"Reviews {n}: {in_an_import([said])}" for n in range(len(refused))]
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, verified_commit, added_at) VALUES(?,?,?,?,?,?)", (refused[0], "r", "AppKata.md", 1, "", "")).lastrowid
    sync.sync_trust(db, Http(), tid, root)
    assert db.one("SELECT problem_detail FROM trusts WHERE id=?", (tid,))["problem_detail"] == apart([said])        # a Trust's row
    assert "when its port isn't a number up to 65535" in " ".join(reqdocs.item("R7.6.1").split())


# U01-2. R10.7.5 said a signature vouches for an owner the commit "is built on", and R10.7.1 the same of a signed
# owner that covers another file; the code, as decision 8 has it, follows only the commits that have the file
# unchanged. So the text told a maintainer that a signature ends a halt which it doesn't end. How it slipped past:
# every test of vouching has one line between the owner and the commit. The class is "a requirement wider than its
# code where the code fails closed", which no test of the code alone shows: the shape is here, at a sync and at
# Add trust, beside the text.
def test_a_commit_built_on_an_owner_only_by_way_of_a_change_to_the_file_vouches_for_nothing_of_it(env):
    repo, db, root = env
    write(repo, "notes\n", "NOTES.md")
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    o = devtools.commit(repo, "Trust 4", author="Sam", email="sam@x.org")          # an owner nobody signed
    git_(repo, "checkout", "-q", "-b", "side")
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "Trust 3", author="Sam", email="sam@x.org")
    write(repo, TABLE + row("Xz", 4))
    y = devtools.commit(repo, "Trust 4 after all", author="Sam", email="sam@x.org")       # the file put back: an owner too
    write(repo, "read\n", "NOTES.md")
    q = devtools.commit(repo, "read and agreed", ssh_seed=A)                                # an Authority's, on top of it
    git_(repo, "checkout", "-q", "main")
    write(repo, "more\n", "MORE.md")
    devtools.commit(repo, "more")
    m = joined(repo, ["side"], "its own first", **FORGE)
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    assert set(got.owners["AppKata.md"]) == {o, y} and gitsig.is_ancestor(repo, o, q)
    assert built_on(got, "AppKata.md", q) == {y}                 # built on both, on `o` only by way of a change to the file
    # and on none, an empty set, for a commit that hasn't the file as the tip has it, or that it doesn't know (CR1 #967:
    # the docstring said None)
    assert built_on(got, "AppKata.md", first) == set() == built_on(got, "AppKata.md", "0" * 40)
    adv = gitsig.judge(repo, m, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, adv.stopped.commit, adv.verified) == ("unsigned", o, first)
    p = sync.preview_trust(Http(), repo.url)                    # and no signed commit covers it for Add trust
    assert p.error == (f"The commit that last changed AppKata.md ({o[:7]}) isn't signed, and no signed commit is built on it. "
                       "A Trust needs signed changes."), p.error
    # an Authority's commit on the merge is built on both with no change between, and vouches for both
    write(repo, "read all\n", "NOTES.md")
    top = devtools.commit(repo, "read all of it", ssh_seed=A)
    adv = gitsig.judge(repo, top, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, [chk.commit for chk in adv.applied]) == ("", [top])
    r = " ".join(reqdocs.item("R10.7.5").split())
    assert "- is built on that owner with no change to the file between the two, and" in r
    assert ("nor does one that is built on the owner only by way of a change to the file: where the file was changed and then put back "
            "as it was, the commit that put it back is an owner too (R10.7.3), and a signature above it vouches for that owner alone") in r
    assert ("it covers each other file whose owner it is built on, with no change to that file between the two, and which it has as "
            "it stands (R10.7.5)") in " ".join(reqdocs.item("R10.7.1").split())


# U01-7. R10.7.1 has Add trust's refusal name the file and the commit, and only the unsigned case did: a key that
# couldn't be found and a signature that didn't verify named the commit alone, of a Trust of up to 65 files, where
# a sync's row names the file in every case (R10.8). How it slipped past: each refusal's test quoted its own
# text, and none asked what all of them must say. The class is "one of several texts for one event leaves out what
# the requirement says each has", so every refusal Add trust makes about a commit is here, held to the file.
@pytest.mark.parametrize("stands_in_the_way", ["the owner", "a commit built on the owner"])
@pytest.mark.parametrize("refused_for", ["no signature", "a key that can't be found", "a signature that doesn't verify"])
def test_each_refusal_of_add_trust_about_a_commit_names_the_file_it_is_about(env, monkeypatch, refused_for, stands_in_the_way):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    write(repo, "a key\n", KEY_FILE)
    owner = devtools.commit(repo, "a key")
    if refused_for == "no signature" and stands_in_the_way == "a commit built on the owner":
        return                              # (an unsigned commit above the owner stands in nobody's way)
    write(repo, "notes\n", "NOTES.md")
    above = devtools.commit(repo, "notes", **({"ssh_seed": B} if stands_in_the_way == "a commit built on the owner" else {}))
    at = owner if stands_in_the_way == "the owner" else above
    real = gitsig.check_commit

    def check_commit(repo, commit, keys=None):          # what gpg says of the commit in question
        if commit != at or refused_for == "no signature":
            return real(repo, commit, keys)
        if refused_for == "a key that can't be found":
            return gitsig.Check(commit, "nokey", gitsig.Signer("gpg", "C" * 40))
        return gitsig.Check(commit, "bad", gitsig.Signer("gpg", "C" * 40), reason="the signing key was revoked")
    monkeypatch.setattr(gitsig, "check_commit", check_commit)
    monkeypatch.setattr(sync, "_find_signer", lambda http, repo, chk, *args, **kwargs: chk)
    said = sync.preview_trust(KeyServer(), repo.url).error
    where = f"{at[:7]}, which last changed {KEY_FILE}," if at == owner else f"{at[:7]}, which is built on the last change of {KEY_FILE},"
    assert said == {"no signature": f"The commit that last changed {KEY_FILE} ({owner[:7]}) isn't signed, and no signed commit is built on it. "
                                    "A Trust needs signed changes.",
                    "a key that can't be found": f"The OpenPGP key {'C' * 16} that signed {where} couldn't be found (looked in .appkata/keys/ and "
                                                 "keys.openpgp.org).",
                    "a signature that doesn't verify": f"The signature on {where} couldn't be verified: the signing key was revoked."}[refused_for]
    assert KEY_FILE in said and at[:7] in said and first[:7] not in said
    assert "the Trust is not added, and the dialog names the file and the commit" in " ".join(reqdocs.item("R10.7.1").split())


def same_change_on_lines(repo, lines, spoiled_above, **who):
    """`lines` branches from HEAD that each bring AppKata.md to the same text (signed as `who` says), each with
    `spoiled_above` commits on top whose signature names the key of seed A and doesn't verify, joined by one unsigned
    merge that chooses nothing: the file's owners, parents before children, and the commits above them."""
    start, made, above = tip(repo), [], []
    for n in range(lines):
        git_(repo, "checkout", "-q", "-B", f"line-{n}", start)
        write(repo, TABLE + row("Xz", 4))
        made.append(devtools.commit(repo, f"Trust 4, on line {n}", **who))
        for k in range(spoiled_above):
            write(repo, f"{k}\n", f"line-{n}.txt")
            devtools.commit(repo, f"work {k} on line {n}", ssh_seed=A)
            above.append(spoiled(repo))
    git_(repo, "checkout", "-q", "main")
    joined(repo, [f"line-{n}" for n in range(lines)], "its own first", **FORGE)
    assert set(owners(repo, tip(repo))) >= set(made)
    return made, above


# B2-5. Add trust looked for a commit that vouches once for each owner of a file, among every commit above the file's
# owners that has a signature at all: each one's signature was read, and each was asked which owners it is built
# on by a walk down the file's history, so the search grew with the square of the commits (F1's fix ended the walk:
# `Owned.built` is one pass a file). How it slipped past: decision 5 calls this search "bounded by its own limit",
# and the test of the limit is of a sync, with one owner. The class is F1's, work on a commit before the question
# that rules it out, at Add trust's copy of the search: so, as in `judge`, a commit is read only when it is built on
# an owner that waits, the search is made once for a file, and its limit is the file's.
def test_add_trust_looks_for_a_vouching_commit_only_among_those_built_on_an_owner_that_waits_up_to_the_files_limit(env, monkeypatch):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    real, checked, read = gitsig.check_commit, [], []
    monkeypatch.setattr(gitsig, "check_commit", lambda repo, commit, keys=None: (checked.append(commit), real(repo, commit, keys))[1])
    real_signatures = gitsig.signatures
    monkeypatch.setattr(gitsig, "signatures", lambda repo, commits: (read.extend(commits), real_signatures(repo, commits))[1])
    # three owners nobody signed, each under as many spoiled signatures as the limit: the limit is the file's
    made, above = same_change_on_lines(repo, 3, gitsig.VOUCH_TRIES)
    p = sync.preview_trust(Http(), repo.url)
    assert p.error in [f"The signature on {c[:7]}, which is built on the last change of AppKata.md, couldn't be verified: the signature doesn't match."
                       for c in above], p.error
    assert len(set(checked)) <= len(made) + gitsig.VOUCH_TRIES, len(set(checked))             # the limit is the file's
    # one owner nobody signed beside a signed one with spoiled signatures above it: none of those is built on the
    # owner that waits, so none is read
    git_(repo, "reset", "-q", "--hard", tip(repo) + "~1")
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "Trust 3", ssh_seed=A)
    git_(repo, "checkout", "-q", "-b", "sam")
    write(repo, TABLE + row("Xz", 4))
    sam = devtools.commit(repo, "Trust 4", author="Sam", email="sam@x.org")
    git_(repo, "checkout", "-q", "main")
    made, above = same_change_on_lines(repo, 1, 12, ssh_seed=B)
    m = joined(repo, ["sam"], "its own first", **FORGE)
    del checked[:], read[:]
    p = sync.preview_trust(Http(), repo.url)
    assert p.error == f"The commit that last changed AppKata.md ({sam[:7]}) isn't signed, and no signed commit is built on it. A Trust needs signed changes."
    assert not set(read) & set(above) and set(checked) == {sam, *made}, (len(read), len(checked))
    # and a signed commit on top covers the owner that waits, as before
    write(repo, "read\n", "NOTES.md")
    top = devtools.commit(repo, "read", ssh_seed=A)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and sorted(s["commit"] for s in p.signers) == sorted([top, *made]) and m != top, p.error


# FWC-1. For each owner of each file, Add trust tried every owner of every file, newest first, as the one that covers
# it, and asked of each which owners it is built on before it looked at its signature: with K owners of a file that
# is K x K questions, each answered by going through the K owners (and, before F1's fix, by a walk). The same
# cause as B2-5 at the loop before it. How it slipped past: no test has a file with more than two owners. The class
# is "a question asked again for each pair where one pass answers it for all", so the work is counted here at two
# sizes: what is asked about owners grows no faster than the owners do.
def test_add_trust_finds_what_covers_each_owner_in_work_that_grows_with_the_owners_and_not_their_square(env, monkeypatch):
    repo = env[0]
    asked = []
    # (it counted `built_on` too, a method of `Owned` nothing but the tests asked, so its calls were always none: P2-5)
    real = gitsig.Owned.built
    monkeypatch.setattr(gitsig.Owned, "built", lambda self, *args: (asked.append(args), real(self, *args))[1])
    work = {}
    for lines in (4, 8):
        write(repo, TABLE + row("Xz", 5))
        devtools.commit(repo, f"first, for {lines} lines", ssh_seed=B)
        made, _ = same_change_on_lines(repo, lines, 0, ssh_seed=A)
        del asked[:]
        p = sync.preview_trust(Http(), repo.url)
        # (one signer, shown with the last of its commits in the history's own order: of lines that are as far from the tip, by the ids)
        last = max(made, key=gitsig.Owned(repo, tip(repo), "AppKata.md").order.__getitem__)
        assert not p.error and [s["commit"] for s in p.signers] == [last] and p.start == tip(repo), p.error
        work[lines] = len(asked)
    assert 0 < work[8] <= 2 * work[4], work             # it was 13 and 57: a question for each pair of owners


# U01-3, a question the owner's standing approval decided (B, decision 16). An unsigned owner with an Authority's commit
# on top whose signature doesn't verify (its key past its date, say) halted with "no authority has signed a commit
# built on it": one did, and the row gave the maintainer no word of the commit or of what is wrong with its
# signature, where Add trust names both. R10.8 had no row for the case. How it slipped past: the rows were written
# from the owner's states, and this one is a state of the commit above it. The class is "a halt whose row names
# another cause than the one that ends it", so the row is held here to the commit and the reason, for each reason a
# signature that names an Authority's key doesn't verify by.
@pytest.mark.parametrize("reason", ["the signature doesn't match", gitsig.EXPIRED, "the signing key was revoked"])
def test_a_halt_at_an_unsigned_owner_names_the_commit_built_on_it_whose_signature_doesnt_verify(env, monkeypatch, reason):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    write(repo, "read\n", "README.md")
    devtools.commit(repo, "read and agreed", ssh_seed=A)
    over = spoiled(repo)                                # names the Authority's key, and doesn't verify
    write(repo, "more\n", "MORE.md")
    devtools.commit(repo, "more")
    real = gitsig.check_commit

    def check_commit(repo, commit, keys=None):          # the reason is gpg's to give: stood in for
        chk = real(repo, commit, keys)
        if commit == over:
            assert chk.status == "bad" and chk.reason == "the signature doesn't match"
            chk.reason = reason
        return chk
    monkeypatch.setattr(gitsig, "check_commit", check_commit)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, adv.stopped.commit, adv.vouching.commit, adv.vouching.reason) == ("unsigned", theirs, over, reason)
    t = synced(env, tid)
    assert (t["problem"], t["verified_commit"]) == ("unsigned", first)
    assert t["problem_detail"] == (f"AppKata.md was last changed by commit {theirs[:7]} (Sam), which isn't signed, and commit {over[:7]}, which is "
                                   f"built on it and names an authority's key, has a signature that doesn't verify: {reason}. Nothing newer is applied.")
    r = " ".join(reqdocs.item("R10.8").split())
    assert ("which isn't signed, and commit 5d6e7f8, which is built on it and names an authority's key, has a signature that doesn't "
            "verify: the signing key has expired. Nothing newer is applied.") in r
    # with no such commit the row is the first one, as it was; and an Authority's good signature on top ends either halt
    adv = gitsig.judge(repo, theirs, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, adv.vouching) == ("unsigned", None)
    write(repo, "read again\n", "README.md")
    devtools.commit(repo, "read again", ssh_seed=A)
    assert synced(env, tid)["problem"] == ""


# U01-4, a question the owner's standing approval decided (B, decision 17: no limit, as decision 5 has it, and less kept
# in memory, with nothing a user sees changed). Decision 5 was made on a figure for one file. A Trust has up to 65,
# and each cost what the one did: git's whole line for every file of every commit, cut into all its parts at once,
# a record of its own of where each file differs, and a way down the history kept for every file. How it slipped
# past: the cost tests count git runs and commits read, for one file. The class is "a cost measured for one of the
# things there may be 65 of", so what finding the owners takes at most, and what it keeps, are measured here with 2
# key files and with 32, for the two histories that made it large.
@pytest.mark.parametrize("history", ["every commit changes every file, under merges that keep a side's files",
                                     "each key file added by a commit of its own, under a long line of other work"])
def test_finding_the_owners_of_many_key_files_takes_little_more_memory_than_of_a_few(tmp_path, history):
    import gc
    import tracemalloc
    took = {}
    for keys in (2, 32):
        names = [f".appkata/keys/k{n:02}.asc" for n in range(keys)]
        if history.startswith("every commit"):
            # decision 5's history, with each key file's places its own: one commit of the main line leaves it out
            commits = [([], {"AppKata.md": "0\n", **{k: "0\n" for k in names}})]
            for i in range(300):
                main = len(commits) - 1
                ours = {"AppKata.md": f"a{i}\n", **{k: f"a{i}\n" for n, k in enumerate(names) if n != i}}
                side = {"AppKata.md": f"s{i}\n", **{k: f"s{i}\n" for k in names}}
                commits += [([main], ours), ([main], side), ([main + 1, main + 2], side)]
        else:
            has = {"AppKata.md": "0\n"}
            commits = [([], has)]
            for k in names:
                has = {**has, k: "a key\n"}
                commits.append(([len(commits) - 1], has))
            commits += [([n], has) for n in range(len(commits) - 1, len(commits) + 599)]
        repo = str(tmp_path / str(keys))
        commit = imported(repo, commits)
        gc.collect()
        tracemalloc.start()
        try:
            before = tracemalloc.get_traced_memory()[0]
            got = gitsig.Owned(repo, commit[-1], "AppKata.md")
            for f in got.files:                 # and each file asked about in turn, as judging a tip whose owners all wait does
                assert got.built(f)[commit[-1]] and got.above(f)[:1] in ([commit[-1]], [])
            gc.collect()
            kept, most = (size - before for size in tracemalloc.get_traced_memory())
        finally:
            tracemalloc.stop()
        took[keys] = (kept, most)
        # what is found is what it was: the last merge chose every file; or each file's owner is the commit that added it
        want = [commit[-1]] if history.startswith("every commit") else None
        assert all(got.owners[f] == (want or [commit[1 + names.index(f)] if f in names else commit[0]]) for f in got.files)
        del got
    # (measured at 16 times the key files: 7.2 times the most memory and 6.5 times the memory kept, before; 2.5 and 1.1 now)
    assert took[32][1] < 4 * took[2][1] and took[32][0] < 2 * took[2][0], took


# B2-6, a question the owner's standing approval decided (B, decision 18, against the pass's recommendation). Lines that
# each make the same change, joined with no choice, give a file an owner each, and every one was checked before
# anything else was asked: whoever can push writes such lines without a key, as many as they like, and each
# follower's every sync checked them all while the Trust halted. The Trust halts at the first owner that doesn't
# pass and that no commit vouches for, whatever the others are, so judging a file now stops there. How it slipped
# past: decision 5's "at most 65 files' owners" was read as a bound, and it bounds files. The class is F1's and
# B2-5's, a cost that whoever can push sets: so the checks a halted file costs are counted here against its owners.
@pytest.mark.parametrize("above", ["nothing", "signatures that name the Authority's key and don't verify"])
def test_a_file_with_many_owners_that_dont_pass_costs_a_bounded_number_of_checks_and_halts_where_it_did(env, monkeypatch, above):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    made, spoiled_ones = same_change_on_lines(repo, 12, 0 if above == "nothing" else gitsig.VOUCH_TRIES // 4)
    got = gitsig.Owned(repo, tip(repo), "AppKata.md", first)
    assert sorted(got.owners["AppKata.md"]) == sorted(made)
    real, checked = gitsig.check_commit, []
    monkeypatch.setattr(gitsig, "check_commit", lambda repo, commit, keys=None: (checked.append(commit), real(repo, commit, keys))[1])
    auths = sync.authorities_for(db, tid)
    adv = gitsig.judge(repo, tip(repo), "AppKata.md", first, auths)
    # the verdict is what it was: a halt at the first of the owners, in the history's order, that nothing vouches for
    assert (adv.problem, adv.file, adv.stopped.commit, adv.verified, adv.applied) == ("unsigned", "AppKata.md", got.owners["AppKata.md"][0], first, [])
    spoiled_over_it = [c for c in spoiled_ones if adv.stopped.commit in built_on(got, "AppKata.md", c)]
    assert set(checked) == {adv.stopped.commit, *spoiled_over_it} and len(checked) <= 1 + gitsig.VOUCH_TRIES, len(checked)     # it was all 12 owners
    assert (adv.vouching.commit if adv.vouching else None) == (max(spoiled_over_it, key=got.order.__getitem__) if spoiled_over_it else None)
    # an Authority's commit on top vouches for every one of them: each is checked, once, and the tip is applied
    write(repo, "read\n", "NOTES.md")
    top = devtools.commit(repo, "read and agreed", ssh_seed=A)
    del checked[:]
    adv = gitsig.judge(repo, top, "AppKata.md", first, auths)
    assert (adv.problem, [chk.commit for chk in adv.applied]) == ("", [top]) and sorted(checked) == sorted([*made, top])
    r = " ".join(reqdocs.item("R10.7.3").split())
    assert "The Trust halts at the first of them that doesn't pass, and the owners after that one aren't checked for a tip that halts." in r


# B4-1 (#945's review, pass 2). A commit that vouches is looked for "from the tip down", and between two lines that a
# merge joins, which one is nearer the tip was git's listing (`rev-list --topo-order`), which follows the order of
# the merge's parents: with 16 signatures that don't verify on one line and the Authority's commit on the other,
# the same tip was applied with one order and halted with the other, at a sync and at Add trust. How it slipped
# past: the limit's tests are one line of history, and the tests that turn a merge's parents round have nothing
# above their owners to look through. The class is "an answer read off the order git happens to list equals in"
# (P1-3's, at the search this time), so the search's order is a function of the history alone (`Owned.order`), and
# it is held here at the limit, with both orders of the parents, where the Authority's commit is as near the tip as
# the nearest of the others and where 16 unsigned commits lie over it.
@ORDERS
@pytest.mark.parametrize("at", ["a sync", "Add trust"])
@pytest.mark.parametrize("over_it", [0, 16], ids=["the Authority's commit ends its line", "16 unsigned commits over the Authority's commit"])
@pytest.mark.parametrize("dont_verify", [gitsig.VOUCH_TRIES - 1, gitsig.VOUCH_TRIES])
def test_a_commit_that_vouches_is_reached_or_not_by_the_history_alone_whichever_parent_a_merge_lists_first(env, parents, at, over_it, dont_verify):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    git_(repo, "checkout", "-q", "-b", "work")
    wrong = []
    for n in range(dont_verify):                        # each names the Authority's key and doesn't verify
        write(repo, f"{n}\n", "work.txt")
        devtools.commit(repo, f"work {n}", ssh_seed=A)
        wrong.append(spoiled(repo))
    git_(repo, "checkout", "-q", "main")
    write(repo, "read\n", "NOTES.md")
    vouch = devtools.commit(repo, "read and agreed", ssh_seed=A)
    for n in range(over_it):
        write(repo, f"{n}\n", "NOTES.md")
        devtools.commit(repo, f"notes {n}")
    m = joined(repo, ["work"], parents, **FORGE)
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    assert got.owners["AppKata.md"] == [theirs] and built_on(got, "AppKata.md", vouch) == {theirs}
    # the search goes by the steps from the tip, so the commit that vouches is reached when fewer than 16 of the
    # others are nearer the tip than it is: always where it ends its line, and under 16 commits only with 15 of them
    reached = not over_it or dont_verify < gitsig.VOUCH_TRIES
    if at == "a sync":
        t = synced(env, tid)
        assert (t["problem"], rows(db, tid)["Xz"]["trust"]) == (("", 4) if reached else ("unsigned", 5)), t["problem_detail"]
    else:
        p = sync.preview_trust(Http(), repo.url)
        if reached:
            assert not p.error and [s["commit"] for s in p.signers] == [vouch], p.error
        else:
            assert p.error.endswith("which is built on the last change of AppKata.md, couldn't be verified: the signature doesn't match."), p.error
    r = " ".join(reqdocs.item("R10.7.5").split())
    assert "whichever parent a merge names first" in r


# B4-2 (#945's review, pass 2). R10.7.3 says the order of a merge's parents decides nothing, and its next sentence has
# the Trust halt at "the first" of a file's owners that doesn't pass: the first in git's listing, which that order
# sets. Of an unsigned owner and one signed by somebody who is no Authority, the Trust's row named the one or the
# other, with "unsigned" and nobody offered, or with a new signer to trust; Add trust's refusal named the one or
# the other of two unsigned owners. How it slipped past: decision 18 settled that judging stops at the first owner,
# and its test took "the first" from `Owned.owners`, the list it was checking. The class is B4-1's, an answer read
# off the order git lists equals in, so the owners are in the history's own order (`Owned.order`), and each merge
# here is made with its parents in one order and in the other, over the same commits.
@pytest.mark.parametrize("lines", ["lines as long as each other", "one line longer than the others"])
def test_the_first_of_a_files_owners_is_the_same_one_whichever_parent_a_merge_names_first(env, lines):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    made = {}
    for name, who in (("sam", {"author": "Sam", "email": "sam@x.org"}), ("nadia", {"ssh_seed": B}), ("kim", {"author": "Kim", "email": "kim@x.org"})):
        made[name] = side(repo, name, first, TABLE + row("Xz", 4), f"Trust 4, by {name}", **who)
    if lines == "one line longer than the others":
        git_(repo, "checkout", "-q", "kim")
        write(repo, "notes\n", "NOTES.md")
        devtools.commit(repo, "notes")
        git_(repo, "checkout", "-q", "main")
    tree = git_(repo, "rev-parse", "kim^{tree}").stdout.strip()
    heads = ["sam", "nadia", "kim"]
    tips = [git_(repo, "commit-tree", tree, *[x for name in order for x in ("-p", name)], "-m", "Merge").stdout.strip() for order in (heads, heads[::-1])]
    auths = sync.authorities_for(db, tid)
    halts, refusals = [], []
    for t in tips:
        got = gitsig.Owned(repo, t, "AppKata.md", first)
        assert sorted(got.owners["AppKata.md"]) == sorted(made.values())
        adv = gitsig.judge(repo, t, "AppKata.md", first, auths)
        assert adv.stopped.commit == got.owners["AppKata.md"][0] and adv.verified == first
        halts.append((got.owners["AppKata.md"], adv.problem, adv.stopped.commit, adv.waiting))
        git_(repo, "reset", "-q", "--hard", t)
        refusals.append(sync.preview_trust(Http(), repo.url).error)
    assert halts[0] == halts[1] and refusals[0] == refusals[1], (halts, refusals)
    assert "isn't signed, and no signed commit is built on it" in refusals[0]
    if lines == "one line longer than the others":
        # the owner farthest from the tip is the first: Kim's, under one more commit
        assert halts[0][1:3] == ("unsigned", made["kim"]) and made["kim"][:7] in refusals[0]
    r = " ".join(reqdocs.item("R10.7.3").split())
    assert "the order of the merge's parents decides nothing" in r and "The first is the owner farthest from the tip" in r


# B4-6 (#945's review, pass 2), a test gap. The limit of 16 signatures that don't verify is the file's, counted across its
# owners (R10.7.5, decision 23), and no test of a sync held that: the limit's tests have one owner, or stop at the
# first, so with the count begun again for each owner every one of them passed. How it slipped past: decision 23
# was made for Add trust, whose test counts the checks of three owners, and the sync's rule was taken as tested.
# The class is "a limit tested only where one thing counts toward it", so here two owners each have their own
# commits that don't verify, built on the one owner alone, over the Authority's commit that vouches for it.
@pytest.mark.parametrize("dont_verify", [(10, 8), (8, 10), (8, 7)], ids=["10 and 8", "8 and 10", "8 and 7"])
def test_the_limit_of_signatures_that_dont_verify_is_the_files_across_its_owners_at_a_sync(env, monkeypatch, dont_verify):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    made, vouches = [], []
    for n, k in enumerate(dont_verify):
        git_(repo, "checkout", "-q", "-b", f"line-{n}", first)
        write(repo, TABLE + row("Xz", 4))
        made.append(devtools.commit(repo, f"Trust 4, on line {n}", author="Sam", email="sam@x.org"))
        write(repo, "read\n", f"read-{n}.txt")
        vouches.append(devtools.commit(repo, f"read and agreed, on line {n}", ssh_seed=A))
        for i in range(k):
            write(repo, f"{i}\n", f"work-{n}.txt")
            devtools.commit(repo, f"work {i} on line {n}", ssh_seed=A)
            spoiled(repo)
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["line-0", "line-1"], "its own first", **FORGE)
    got = gitsig.Owned(repo, m, "AppKata.md", first)
    assert sorted(got.owners["AppKata.md"]) == sorted(made) and [built_on(got, "AppKata.md", c) for c in vouches] == [{made[0]}, {made[1]}]
    real, checked = gitsig.check_commit, []
    monkeypatch.setattr(gitsig, "check_commit", lambda repo, commit, keys=None: (checked.append(commit), real(repo, commit, keys))[1])
    adv = gitsig.judge(repo, m, "AppKata.md", first, sync.authorities_for(db, tid))
    assert len(checked) == len(set(checked))
    if sum(dont_verify) > gitsig.VOUCH_TRIES:
        # 18 over the two owners: the first owner's commit is reached, and the second's lies under the 16th
        second = got.owners["AppKata.md"][1]
        assert (adv.problem, adv.stopped.commit, adv.verified) == ("unsigned", second, first)
        assert len(checked) == 2 + gitsig.VOUCH_TRIES + 1           # the two owners, the 16, and the first owner's commit that vouches
    else:
        assert (adv.problem, sorted(chk.commit for chk in adv.applied)) == ("", sorted(vouches))
        assert len(checked) == 2 + sum(dont_verify) + 2
    assert "After 16 of them that don't verify it looks no further, and the file doesn't pass" in " ".join(reqdocs.item("R10.7.5").split())


# P2-F1 (#945's review, pass 2). For each owner that doesn't pass by itself, judging went through every commit above the
# file's owners to list the ones built on that owner, and only then met the commit, found for an owner before it,
# that vouches for this one too: K lines that each make the same change under a run of commits, with an
# Authority's commit on top (R10.7.5's contribution, written K times), cost K times the commits above them, at
# the sync that applies the tip. How it slipped past: F1's fix made the list from `Owned.built` to pass commits
# over before they are checked, and its tests count checks, which didn't grow. The class is FWC-1's, "a question
# asked again for each of many where one answer serves them all", so what is read of the commits above is counted
# here against their number, for many owners.
def test_a_commit_that_vouches_for_many_owners_is_looked_for_once_and_not_once_for_each_of_them(env, monkeypatch):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    made, _ = same_change_on_lines(repo, 12, 0)
    for n in range(10):
        write(repo, f"{n}\n", "NOTES.md")
        devtools.commit(repo, f"notes {n}")
    top = devtools.commit(repo, "read and agreed", ssh_seed=A)
    read = []

    class Counted(list):
        def __iter__(self):
            for c in list.__iter__(self):
                read.append(c)
                yield c
    real = gitsig.Owned.above
    monkeypatch.setattr(gitsig.Owned, "above", lambda self, f: Counted(real(self, f)))
    adv = gitsig.judge(repo, top, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, [chk.commit for chk in adv.applied]) == ("", [top])
    above = real(gitsig.Owned(repo, top, "AppKata.md", first), "AppKata.md")
    assert len(above) == 12 and 0 < len(read) <= len(above), (len(read), len(above))         # it was 12 times the 12
    # and one owner with a commit of its own that vouches is still looked for by itself
    git_(repo, "checkout", "-q", "-b", "kim", first)
    write(repo, TABLE + row("Xz", 4))
    kim = devtools.commit(repo, "Trust 4, by Kim", author="Kim", email="kim@x.org")
    git_(repo, "checkout", "-q", "main")
    m = joined(repo, ["kim"], "its own first", **FORGE)
    adv = gitsig.judge(repo, m, "AppKata.md", first, sync.authorities_for(db, tid))
    assert (adv.problem, adv.stopped.commit) == ("unsigned", kim)
    assert ("A commit found to vouch for one owner of a file vouches for each of the file's owners it is built on" in
            " ".join(reqdocs.item("R10.7.5").split()))


# B4-5 (#945's review, pass 2; latent). Add trust checked every owner of a file that no newer owner covered, and then
# refused at the first of them: lines that each make the same change give a file an owner each, as many as whoever
# can push writes without a key, so K of them were K checks before the one refusal, and K owners with signatures
# that name K keys nobody has were K requests to the key server, with the dialog waiting. A sync stops at the
# first owner that doesn't pass (decision 18, B2-6). How it slipped past: B2-6 was raised and fixed for `judge`,
# and Add trust's copy of the same question, in its own loop, was read only for FWC-1's cube. The class is B2-6's,
# a cost that whoever can push sets, at the other place the rule is written: so the checks and the lookups of a
# Trust that is refused are counted here against its owners, and the refusal is held to the first owner.
@pytest.mark.parametrize("owners_are", ["unsigned", "signed with keys nobody has"])
def test_add_trust_refuses_at_the_first_owner_nothing_covers_without_checking_the_others(env, monkeypatch, owners_are):
    repo = env[0]
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    made, _ = same_change_on_lines(repo, 12, 0, **({} if owners_are == "unsigned" else {"ssh_seed": B}))
    real, checked, looked_for = gitsig.check_commit, [], []

    def check_commit(repo, commit, keys=None):
        checked.append(commit)
        if commit in made and owners_are != "unsigned":             # what gpg says of a signature whose key it hasn't
            return gitsig.Check(commit, "nokey", gitsig.Signer("gpg", f"{made.index(commit):040X}"))
        return real(repo, commit, keys)
    monkeypatch.setattr(gitsig, "check_commit", check_commit)
    monkeypatch.setattr(sync, "_find_signer", lambda http, repo, chk, *args, **kwargs: (looked_for.append(chk.commit), chk)[1])
    said = sync.preview_trust(KeyServer(), repo.url).error
    at = gitsig.Owned(repo, tip(repo), "AppKata.md").owners["AppKata.md"][0]
    assert sorted(gitsig.Owned(repo, tip(repo), "AppKata.md").owners["AppKata.md"]) == sorted(made)
    if owners_are == "unsigned":
        assert said == f"The commit that last changed AppKata.md ({at[:7]}) isn't signed, and no signed commit is built on it. A Trust needs signed changes."
        assert checked == [at] and not looked_for, len(checked)                     # it was all 12
    else:
        assert said == (f"The OpenPGP key {made.index(at):016X} that signed {at[:7]}, which last changed AppKata.md, couldn't be found "
                        "(looked in .appkata/keys/ and keys.openpgp.org).")
        assert set(checked) == {at} and looked_for == [at], (len(checked), len(looked_for))         # it was 12 lookups
    # a signed commit on top covers every one of them, found once
    write(repo, "read\n", "NOTES.md")
    top = devtools.commit(repo, "read", ssh_seed=A)
    del checked[:], looked_for[:]
    p = sync.preview_trust(KeyServer(), repo.url)
    assert not p.error and [s["commit"] for s in p.signers] == [top], p.error
    if owners_are == "unsigned":
        assert checked.count(top) == 1 and not set(checked) & set(made), len(checked)       # (no signature, so nothing to check)
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "The owners are gone through as at a sync (R10.7.3), and the Trust is refused at the first that nothing covers" in r


# CR1 #948 (found by #945's round 1, with U01-1). An import took a GitError from each Trust of its file as that Trust's
# problem and went on, and anything else one Trust raised ended the import: the Trusts after it weren't added, and
# the dialog had no result to show, where a sync and Add trust each take whatever one Trust raises. U01-1's port of
# thousands of digits was one such error, and was fixed where it was raised. How it slipped past: each error was
# met and fixed at its source, and the caller was held only to the refusals a test named. The class is "one item's
# error ends the batch" (CR1 #229's for a Sync, #269's for an app), so each way a Trust of a file somebody else
# wrote can fail is here: an entry that isn't a Trust's, one without its address, an Authority without its
# fingerprint, and an error from the fetch that is no GitError.
@pytest.mark.parametrize("broken", ["no entry at all", "no address", "an authority without a fingerprint", "a fetch that fails otherwise"])
def test_an_import_takes_whatever_one_trust_raises_as_that_trusts_problem_and_goes_on(env, monkeypatch, caplog, broken):
    from appkata_core import transfer
    repo, db, root = env
    keys = SshKeys()
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    mine = {"kind": "ssh", "fingerprint": keys.fingerprint(0), "key": keys.key(0)}
    real = gitsig.fetch

    def fetch(loc, dest):
        if "broken.example" in loc.clone_url:
            raise OSError(28, "No space left on device")
        return real(loc, dest)
    monkeypatch.setattr(gitsig, "fetch", fetch)
    entry, said = {"no entry at all": ("https://example.org/reviews", "a Trust: it couldn't be read (TypeError: "),
                   "no address": ({"name": "Broken", "authorities": [mine]}, "Broken: it couldn't be read (KeyError: 'url')"),
                   "an authority without a fingerprint": ({"url": "https://example.org/reviews.git", "name": "Broken", "authorities": [{"kind": "ssh"}]},
                                                          "Broken: it couldn't be read (KeyError: 'fingerprint')"),
                   "a fetch that fails otherwise": ({"url": "https://broken.example/reviews.git", "authorities": [mine]},
                                                    "https://broken.example/reviews.git: it couldn't be read (OSError: [Errno 28] No space left on device)")}[broken]
    data = {"sources": [], "trusts": [entry, {"url": repo.url, "name": "Reviews", "authorities": [mine]}]}
    out = transfer.apply(db, Http(), data, root)            # it raised, and nothing after the first Trust was added
    assert len(out["problems"]) == 1 and out["problems"][0].startswith(said) and out["problems"][0].endswith("; the app log has the details"), out
    assert out["trusts"] == 1
    assert [(t["url"], t["verified_commit"]) for t in db.all("SELECT * FROM trusts")] == [(repo.url, first)]
    assert any(record.exc_info for record in caplog.records)                # the traceback is in the app log
    r = " ".join(reqdocs.item("R11.2").split())
    assert "A Trust of the file that can't be read, for whatever reason, is a problem of the import, which goes on with the file's other Trusts." in r


# U05-3 with F3-2 (#945's review, pass 3; the owner's decision 31: A). CR1 #948's fix took whatever one Trust of a file raises
# as that Trust's problem, and left the file's other entries as they were: a Source that is a string or a number,
# a pin without its url, and a `sources`, `app_settings` or `trusts` that is no list each raised out of the import,
# with nothing to show for what came before, and the dialog had no result. How it slipped past: #948 was filed and
# fixed about Trusts, the loop its finding named. The class is the same, "one item's error ends the batch", one
# step out: so every list of the file and every kind of entry in it is here, each wrong in each way a file
# somebody else wrote can be, with a good entry of each kind after it that is still imported.
NO_ENTRY = ["https://github.com/jo/x", 7, None, ["https://github.com/jo/x"]]


@pytest.mark.parametrize("broken", ["a Source that is no entry", "a Source whose url is no text", "a Source whose input_url is no text",
                                    "a pin that is no entry", "a pin without its url", "a pin whose url is no text", "a pin whose version is no text",
                                    "sources that are no list", "pins that are no list", "trusts that are no list"])
def test_an_import_takes_each_entry_that_cant_be_read_as_a_problem_and_goes_on_with_the_files_others(env, caplog, broken):
    from appkata_core import transfer
    repo, db, root = env
    keys = SshKeys()
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    good = {"sources": [{"url": "https://github.com/jo/good"}], "app_settings": [{"url": "https://github.com/jo/good", "pinned": "1.0"}],
            "trusts": [{"url": repo.url, "name": "Reviews", "authorities": exported(keys, 0)}]}
    bad = {"a Source that is no entry": ("sources", NO_ENTRY, "a Source: it couldn't be read ("),
           "a Source whose url is no text": ("sources", [{"url": 5}, {"url": {"a": 1}}], "a Source: it couldn't be read ("),
           "a Source whose input_url is no text": ("sources", [{"url": "https://github.com/jo/x", "input_url": {"a": 1}}],
                                                   "https://github.com/jo/x: it couldn't be read ("),
           "a pin that is no entry": ("app_settings", NO_ENTRY, "a pin: it couldn't be read ("),
           "a pin without its url": ("app_settings", [{"pinned": "1.0"}], "a pin: it couldn't be read (KeyError: 'url')"),
           "a pin whose url is no text": ("app_settings", [{"url": 5, "pinned": "1.0"}, {"url": None}], "a pin: it couldn't be read (TypeError: its url isn't text)"),
           "a pin whose version is no text": ("app_settings", [{"url": "https://github.com/jo/x", "pinned": {"a": 1}}],
                                              "https://github.com/jo/x: it couldn't be read ("),
           "sources that are no list": ("sources", {"url": "https://github.com/jo/x"}, "the file's sources aren't a list: none of them is read"),
           "pins that are no list": ("app_settings", "https://github.com/jo/x", "the file's app_settings aren't a list: none of them is read"),
           "trusts that are no list": ("trusts", 5, "the file's trusts aren't a list: none of them is read")}[broken]
    key, entries, said = bad
    data = {k: ([*entries, *v] if k == key and isinstance(entries, list) else entries if k == key else v) for k, v in good.items()}
    out = transfer.apply(db, Http(), data, root)            # it raised, at the first of them
    wrong = len(entries) if isinstance(entries, list) else 1
    assert len(out["problems"]) == wrong and all(p.startswith(said) for p in out["problems"]), out
    lost = key if not isinstance(entries, list) else ""             # nothing of a list that is no list is read; the rest is
    assert (out["sources"], out["trusts"], out["skipped"]) == (lost != "sources", lost != "trusts", 0), out
    assert [s["url"] for s in db.all("SELECT * FROM sources")] == ([] if lost == "sources" else ["https://github.com/jo/good"])
    assert [(r["url"], r["pinned"]) for r in db.all("SELECT * FROM app_settings")] == ([] if lost == "app_settings" else [("https://github.com/jo/good", "1.0")])
    assert [(t["url"], t["verified_commit"]) for t in db.all("SELECT * FROM trusts")] == ([] if lost == "trusts" else [(repo.url, first)])
    if isinstance(entries, list):
        assert all(p.endswith("; the app log has the details") for p in out["problems"]) and any(record.exc_info for record in caplog.records)
    r = " ".join(reqdocs.item("R11.2").split())
    assert ("So is a Source or a pin that can't be read, and a list of the file's Sources, pins or Trusts that isn't a list: the import goes "
            "on with what is left") in r


# B6-2 (#945's review, pass 3; latent, fixed here by the owner's decision 32). An import moves a Trust's clone into the Trusts
# folder and then writes its rows: whatever the writing raised rolled the rows back and left the clone, a folder of
# the Trusts folder that no Trust has, until the same address was added again. Since CR1 #948 each such Trust of a
# file is reached, and leaves its folder. How it slipped past: the cleanup is for the temporary folder, where the
# clone is until it is moved, and the tests of a Trust that fails end before the move. The class is "a step that
# fails after the one before it took effect", so each thing the rows are written from fails here, one at a time.
@pytest.mark.parametrize("fails", ["a score that is no number", "a score no number holds", "a name that is no text", "an authority's name that is no text",
                                   "the reviews"])
def test_an_import_whose_trust_fails_after_its_clone_was_fetched_leaves_no_folder_of_it(env, monkeypatch, fails):
    import glob
    from appkata_core import transfer
    repo, db, root = env
    keys = SshKeys()
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    entry = {"url": repo.url, "authorities": exported(keys, 0)}
    wrong = {"a score that is no number": {"score": "abc"}, "a score no number holds": {"score": 1e999}, "a name that is no text": {"name": {"x": 1}},
             "an authority's name that is no text": {"authorities": [{**exported(keys, 0)[0], "name": ["Jo"]}]}, "the reviews": {}}[fails]
    real = sync._store_reviews
    if fails == "the reviews":
        monkeypatch.setattr(sync, "_store_reviews", lambda *args: 1 / 0)
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "appkata-import-*")))
    out = transfer.apply(db, Http(), {"trusts": [{**entry, **wrong}]}, root)
    assert out["trusts"] == 0 and len(out["problems"]) == 1 and "it couldn't be read (" in out["problems"][0], out
    assert not db.all("SELECT * FROM trusts") and not db.all("SELECT * FROM authorities") and not db.all("SELECT * FROM reviews")
    assert not os.path.exists(sync.trust_dir(repo.url, root))               # it was there, the clone of no Trust
    assert set(glob.glob(os.path.join(tempfile.gettempdir(), "appkata-import-*"))) == before
    # and the same Trust, written as it should be, is imported after it
    monkeypatch.setattr(sync, "_store_reviews", real)
    out = transfer.apply(db, Http(), {"trusts": [entry]}, root)
    assert out["trusts"] == 1 and db.one("SELECT * FROM trusts")["verified_commit"] == first and os.path.isdir(sync.trust_dir(repo.url, root)), out


# F3-1 (#945's review, pass 3; latent, fixed here by decision 32). A Source's settings are an object, and an import stored
# whatever the file had there, with no problem said: text, a list or a number, which every later read of the Source
# as an object then failed on, the Sources list's first (`st.get("track_only")`). How it slipped past: the check of
# a Source's settings (CR1 #479's, `_valid_filters`) is about its filters, and passed on what has none. The
# class is "a value somebody else wrote, stored as it came", so each kind of value that is no object is here.
@pytest.mark.parametrize("settings", ["abc", [1], 5, True, "", [], 0])
def test_an_import_stores_no_settings_of_a_source_that_arent_an_object_and_says_so(tmp_path, settings):
    from appkata_core import transfer
    db = DB(str(tmp_path / "appkata.db"))
    out = transfer.apply(db, Http(), {"sources": [{"url": "https://github.com/jo/x", "settings": settings},
                                                  {"url": "https://github.com/jo/y", "settings": {"track_only": True}}, {"url": "https://github.com/jo/z"}]})
    assert out["sources"] == 3 and out["problems"] == ["https://github.com/jo/x: its settings aren't an object; they're left out"], out
    stored = {r["url"]: json.loads(r["settings"]) for r in db.all("SELECT * FROM sources")}
    assert stored == {"https://github.com/jo/x": {}, "https://github.com/jo/y": {"track_only": True}, "https://github.com/jo/z": {}}
    assert all(isinstance(st.get("track_only", False), bool) for st in stored.values())             # as the Sources list reads them
    assert transfer.export(db, {})["sources"][0]["settings"] == {}


# G3-1 (#945's review, pass 3; latent, fixed here by decision 32). An import's problem names the entry it is about by its name,
# else its address, and took either as it came: a name that is an object or a number was written out in Python's
# form (`{'x': 1}: ...`, `5: ...`), which says nothing of which entry of the file it is, where its address would.
# How it slipped past: the tests of a Trust that can't be read name it by a name that is text, or have no entry.
# The class is F3-1's, a value somebody else wrote taken as it came, in what is shown: so a name and an address
# that are each no text are here, for a Trust, a Source and a pin.
def test_an_imports_problem_names_an_entry_by_its_name_or_address_only_where_that_is_text(tmp_path):
    from appkata_core import transfer
    db = DB(str(tmp_path / "appkata.db"))
    keys = SshKeys()
    twice = {"authorities": exported(keys, 0) * 2}              # (a Trust that isn't added, for a reason found before anything is fetched)
    out = transfer.apply(db, Http(), {
        "trusts": [{"url": "https://example.org/a.git", "name": {"x": 1}, **twice}, {"url": "https://example.org/b.git", "name": 5, **twice},
                   {"url": "https://example.org/c.git", "name": "", **twice}, {"url": "https://example.org/d.git", "name": "Reviews\nof mine", **twice},
                   {"url": 5, "name": ["x"]}, {"url": {"a": 1}}, {"name": "No address"}],
        "sources": [{"url": 5}, {"url": {"a": 1}, "name": "x"}], "app_settings": [{"url": 5}, {"url": "https://github.com/jo/x", "pinned": [1]}]})
    said = [p.partition(": ")[0] for p in out["problems"]]
    assert said == ["a Source", "a Source", "a pin", "https://github.com/jo/x", "https://example.org/a.git", "https://example.org/b.git", "https://example.org/c.git",
                    "Reviews of mine", "a Trust", "a Trust", "No address"], out["problems"]
    assert not any("{" in p.partition(": it couldn't")[0] for p in out["problems"])
    # CR1 #955: a Source that is no repository's was the one entry still named by its url as it came, after the words:
    # `None` for no url and for null, nothing for an empty one, and a url of several lines with its line breaks
    out = transfer.apply(db, Http(), {"sources": [{}, {"url": None}, {"url": ""}, {"url": "x\nINFO forged line"}, {"url": "\n \t"}, {"url": "y" * 5000}],
                                      "trusts": [{"url": "https://example.org/e.git", "name": "N" * 5000, **twice}]})
    assert out["problems"] == ["a Source: not a repository URL"] * 3 + ["x INFO forged line: not a repository URL", "a Source: not a repository URL",
                               "y" * 200 + ": not a repository URL", "N" * 200 + ": its authorities name one key twice"], out["problems"]


# CR1 #955 (#945's pass 4; latent). An import's problem quotes the file, which is someone else's, and the repository a
# Trust of it names, and `importFrom` writes each problem to the App log as a line: a Source's url with a line
# break started a line of its own there (`x\nINFO forged line`), and a Trust's `path` of a line break and 10,000
# characters came back whole in "no <path> in the repository". G3-1's fix made one line of an entry's name and
# address, and left the url beside it and everything a problem says after the name. How it slipped past: each
# place that writes a problem was left to take care of what it quotes, and the tests named entries by short text
# of one line. The class is CR1.3-7's, someone else's text written into a file of lines, so it is held where
# every problem passes, by what comes out: each text of an import that a problem can quote is several lines and
# long here, in a Source, a pin and a Trust, one that is fetched too, and each problem is one line of the log.
def test_each_problem_of_an_import_is_one_line_of_the_app_log_whatever_of_the_file_it_quotes(env):
    import logging
    from appkata_core import transfer
    from appkata_core.install import one_line
    repo, db, root = env
    keys = SshKeys()
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    # a file of the repository with a name of two lines: a key file's, since a Trust's own file is AppKata.md and
    # nothing names another (#1057's review, P1-4). It is staged, not written: no folder on Windows holds such a name
    staged(repo, "no key\n", ".appkata/keys/a\nWARNING forged.asc")
    devtools.commit(repo, "second", author="Sam", email="sam@x.org")
    long = "\nERROR forged line\r\u2028\x1b[31m" + "z" * 10000
    auths = {"authorities": exported(keys, 0)}
    out = transfer.apply(db, Http(), {
        "sources": [{"url": long}, {"url": "https://github.com/jo/x" + long, "settings": "abc"}, {"url": "https://github.com/jo/y", "settings": {"asset_filter": "(" + long}},
                    {"url": "https://github.com/jo/z", "settings": {"asset_filters": {long: "(", "linux": "(" + long}}}, {"url": [long]}, long],
        "app_settings": [{"url": [long]}, {long: 1}, long],
        "trusts": [{"url": repo.url, "name": long, **auths}, {"url": repo.url, "path": long, **auths},
                   {"url": repo.url + long, "name": long, **auths}, {"url": "https://example.org/x.git", "name": long, "authorities": exported(keys, 0) * 2},
                   {"url": repo.url, "name": long, "authorities": [{"kind": long, "fingerprint": long}]}, {long: long}, long]}, root)
    assert out["trusts"] == 0 and len(out["problems"]) == 17, [p[:300] for p in out["problems"]]
    for p in out["problems"]:
        assert p == one_line(p) and 0 < len(p) <= 700 and "\x1b" not in p and "\u2028" not in p, p[:300]
    # what each quotes: a Source's url, as it came and as it is stored, a filter and its platform, a Trust's name, its
    # address, and a file's name in the repository. (Its `path` is read by nothing, so quoted by none: it was, in
    # "no <path> in the repository", until #1057's review, P1-4.)
    problems = "\n".join(out["problems"])
    for quoted in ("ERROR forged line [31m" + "z" * 178 + ": not a repository URL", "https://github.com/jo/xERROR forged line [31m" + "z" * 155 + ": its settings aren't an object; they're left out",
                   "https://github.com/jo/y: the download filter “(?ERROR forged line", "https://github.com/jo/z: the download filter (?ERROR forged line",
                   "ERROR forged line [31m" + "z" * 178 + ": the latest change of .appkata/keys/a WARNING forged.asc (",
                   "ERROR forged line [31m" + "z" * 178 + ": " + in_an_import([gitsig.A_ROOT, gitsig.NO_SPACE, gitsig.NO_CONTROL]),
                   "ERROR forged line [31m" + "z" * 178 + ": its authorities name one key twice",
                   f"{repo.url}: the latest change of .appkata/keys/a WARNING forged.asc ("):
        assert quoted in problems, quoted
    assert " in the repository" not in problems and "no docs/" not in problems
    # as the App log writes them (`applog.setup`'s format, `importFrom`'s line): a line for each, and no other
    from appkata_core import applog
    line = logging.Formatter(applog.LINE, "%Y-%m-%d %H:%M:%S")
    written = "".join(line.format(logging.LogRecord("appkata", logging.WARNING, "", 0, "import: %s", (p,), None)) + "\n" for p in out["problems"])
    assert len(written.splitlines()) == len(out["problems"]) and all(" WARNING appkata: import: " in each for each in written.splitlines())
    assert "forged" in written and not any(each.startswith(("ERROR", "WARNING", "INFO")) for each in written.splitlines())
    r = " ".join(reqdocs.item("R11.2").split())
    assert ("Each problem is one line there, of 700 characters at most, and names its entry by its name or address, 200 characters of it at most, "
            "or where that is no text as what it is (`a Source`, `a pin`, `a Trust`).") in r


# P1-4 (#965's review, pass 1; a regression of #955's fix). `_said` made each problem 700 characters at most by keeping its
# first 700, and a problem quotes the file's and the repository's text before the words that say what is wrong: a
# Trust named with 176 characters whose `AppKata.md` is at a path of 494 had "the latest change of <path> (84511"
# for its problem, the commit cut and "isn't signed by one of its authorities" gone, where the whole 742
# characters were returned before; git's line about an address of 900 characters ended in the address, its
# reason gone. How it slipped past: #955's test asked what each problem starts with, and that it is one bounded
# line, never what it ends with. The class is "a bound that keeps one end of a text whose point is at the other",
# so the bound is held here for what it keeps at both ends, of any problem (the first 349 characters and the
# last 350), and an import is given a long name with a long path, a long `path` there is no file at, and a long
# address, whose problems are held to their ends: the commit and the reason.
def test_a_problem_of_an_import_longer_than_its_bound_keeps_its_end_where_what_is_wrong_is_said(env):
    from appkata_core import transfer
    from appkata_core.install import one_line
    repo, db, root = env
    keys = SshKeys()
    # (The long name is a key file's: every file under the keys folder is one of the Trust's, R10.7.1, and a Trust's
    # own file is AppKata.md, at no path an entry names, since #1057's review, P1-4. It is staged, not written: no
    # folder on Windows holds a name of 498 characters.)
    deep = ".appkata/keys/" + "/".join(["d" * 60] * 7) + "/" + "d" * 53 + ".asc"
    write(repo, TABLE + row("Xz", 5))
    staged(repo, "one\n", deep)
    devtools.commit(repo, "first", ssh_seed=A)
    staged(repo, "two\n", deep)
    theirs = devtools.commit(repo, "second", author="Sam", email="sam@x.org")           # the latest change, which nobody signed
    name, auths = "N" * 176, {"authorities": exported(keys, 0)}
    far = "https://127.0.0.1:1/" + "a" * 900 + "/reviews.git"
    assert len(deep) == 498 and gitsig.locate(far).clone_url == far
    out = transfer.apply(db, Http(), {"trusts": [{"url": repo.url, "name": name, **auths}, {"url": repo.url, "name": name, "path": "x" * 900, **auths},
                                                 {"url": far, "name": name, **auths}, {"url": repo.url, "name": "Short", **auths}]}, root)
    unsigned, with_a_path, unreached, short = out["problems"]
    assert out["trusts"] == 0 and db.all("SELECT 1 FROM trusts") == []
    for p in (unsigned, unreached):
        assert len(p) == 700 and p == one_line(p) and p.count("…") == 1 and p.startswith(f"{name}: ") and p.index("…") == 349, p
    assert unsigned.startswith(f"{name}: the latest change of .appkata/keys/dddd") and unsigned.endswith(f"dddd.asc ({theirs[:7]}) isn't signed by one of its authorities")
    assert with_a_path == unsigned                  # an entry's `path` is read by nothing: it was "no xxxx… in the repository"
    # git's line quotes the whole address and then says why it wasn't reached, in words that are curl's: what follows
    # the address is kept, whatever it says
    after = unreached.split("…")[1]
    assert "aaaa/reviews.git" in after and len(after.split("/reviews.git", 1)[1].strip("'/: ")) > 10, after
    # one within the bound is as it was written, whole
    assert short == f"Short: the latest change of {deep} ({theirs[:7]}) isn't signed by one of its authorities" and len(short) < 700
    # the bound itself, of any problem: one line, its first 349 characters and its last 350 around one `…`
    said = transfer._said
    assert [said("a" * n) for n in (0, 1, 699, 700)] == ["a" * n for n in (0, 1, 699, 700)]
    for n in (701, 702, 1400, 50_000):
        long = "".join(chr(0x4E00 + i) for i in range(n))                           # no character of it twice
        assert said(long) == long[:349] + "…" + long[-350:] and len(said(long)) == 700, n
    reason = "the signature on the latest change of " + "p" * 900 + "/AppKata.md (abc1234) couldn't be verified: the signing key was revoked"
    assert said("Reviews: " + reason).endswith("/AppKata.md (abc1234) couldn't be verified: the signing key was revoked")
    # and it is one line whatever the cut leaves at its sides: line breaks, and spaces in runs
    hostile = "A Trust: " + "\nERROR forged " * 30 + " " * 300 + "\r\u2028 x" * 200 + ": the reason"
    assert said(hostile) == one_line(said(hostile)) and len(said(hostile)) <= 700 and said(hostile).endswith(": the reason")
    r = " ".join(reqdocs.item("R11.2").split())
    assert ("Each problem is one line there, of 700 characters at most, and names its entry by its name or address, 200 characters of it at most, "
            "or where that is no text as what it is (`a Source`, `a pin`, `a Trust`). A longer problem keeps its start and its end, with `…` for "
            "its middle: the entry it names, and what is wrong with it.") in r


# P2-3 (#965's review, pass 2; a regression of P1-4's fix). `_said`'s cut keeps a problem's first 349 characters and its
# last 350, which takes what is wrong, and the commit, to be the short end of it. A signature's reason isn't: an SSH
# signature's key type, hash and namespace are its writer's, of any length, and the reason quotes them ("unsupported
# key type <the type>"). With a Trust named by 176 characters at a path of 131 and a key type of 400, the problem
# was the name and the path, `…`, and 350 characters of the key type: no "couldn't be verified", no "unsupported key
# type", no commit, all of which the first-700 cut before P1-4 had kept. How it slipped past: P1-4's test gave the
# length to the name, the path and the address, and its one signature problem had a reason of four words. The
# class is "a bound on the whole that takes one of the pieces it quotes to be short", so the piece is bounded
# where the problem is written (a reason is 200 characters at most, its start and its end), which leaves the
# commit and the words in the last 350 whatever the rest is, and each text of a signature that a reason quotes is
# long here, under a long name and path.
def test_a_problem_of_an_import_keeps_the_commit_and_what_is_wrong_whatever_a_signatures_reason_quotes(env):
    from appkata_core import transfer
    from appkata_core.install import one_line
    repo, db, root = env
    keys = SshKeys()
    # (the long name is a key file's, staged and not written, as in the test above)
    deep = ".appkata/keys/" + "/".join(["e" * 60] * 7) + "/" + "e" * 53 + ".asc"
    write(repo, TABLE + row("Xz", 5))
    staged(repo, "first\n", deep)
    devtools.commit(repo, "first", ssh_seed=A)
    name, auths = "N" * 176, {"authorities": exported(keys, 0)}
    assert len(deep) == 498
    # (no reason quotes a name since #1025's P1-11, a key type's, a hash's and a namespace's each say what works: the
    # reason is then under an import's own bound of 200, which stays as the net it was)
    long = {"a key type": (dict(key_type=b"k" * 400, signature_type=b"k" * 400), "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256"),
            "a key type of several lines": (dict(key_type=b"k\nERROR forged\n" + b"k" * 100_000), "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256"),
            "a hash": (dict(hash_name=b"h" * 3000), "hash must be sha256 or sha512"),
            "a namespace": (dict(namespace=b"n" * 3000), "namespace must be git")}
    for what, (fields, reason) in long.items():
        staged(repo, f"{what}\n", deep)
        devtools.commit(repo, "second")
        theirs = with_signature(repo, armored(sshsig_blob(**fields)))
        assert gitsig.check_commit(repo, theirs).reason == reason and len(reason) < transfer._REASON_MOST, what
        out = transfer.apply(db, Http(), {"trusts": [{"url": repo.url, "name": "Short", **auths}, {"url": repo.url, "name": name, **auths}]}, root)
        whole, cut = out["problems"]
        tail = f"({theirs[:7]}) couldn't be verified: {reason}"
        # under the bound it is whole, with the reason's start and end; over it, it keeps the commit, the words and the reason
        assert whole == f"Short: the signature on the latest change of {deep} {tail}" and len(whole) < 700, (what, whole)
        assert cut.startswith(f"{name}: the signature on the latest change of .appkata/keys/eeee") and cut.endswith(f"eeee.asc {tail}"), (what, cut)
        assert len(cut) == 700 and cut.count("…") == 1 + reason.count("…") and all(p == one_line(p) for p in (whole, cut)), (what, cut)
    assert db.all("SELECT 1 FROM trusts") == []
    # the bound of a piece itself: within it as written, and over it its start and its end around one `…`
    assert [transfer._cut("a" * n, 200) for n in (0, 199, 200)] == ["a" * n for n in (0, 199, 200)]
    for n in (201, 5000):
        text = "".join(chr(0x4E00 + i) for i in range(n))
        assert transfer._cut(text, 200) == text[:99] + "…" + text[-100:]
    # and why the commit and the words are then kept by the bound of the whole: they and a reason fit the end it keeps
    assert len(" (abc1234) couldn't be verified: ") + transfer._REASON_MOST <= transfer._PROBLEM_MOST // 2
    r = " ".join(reqdocs.item("R11.2").split())
    assert ("A longer problem keeps its start and its end, with `…` for its middle: the entry it names, and what is wrong with it. The reason it "
            "quotes of a signature that couldn't be verified is 200 characters of that at most, kept the same way, so a long one leaves the "
            "commit and what is wrong in place.") in r


# B2-2. The Windows tier has no gpg, so a test marked `needs_gpg` skips there, and a skip its list doesn't name
# fails the run (tests/conftest.py). Three such tests were added without their lines. How it slipped past: the list
# is held to the tests only where it is used, on the Windows VM, which no pull request's CI runs. The class is "a
# list kept by hand beside the marks it follows", so the marks are read here, on every tier: each test of this file
# whose decorators name `needs_gpg` is on the list, by its name or by the cases of it that are listed.
# (It is here and not in tests/test_skip_lists.py, where 82f4068 put it: that file is other units' in the schedule.)
#
# B4-7 (#945's review, pass 2): the guard read decorators alone, and a test also skips a case by a fixture: `keys` has an
# `ssh` and a `gpg` case, the second marked `needs_gpg`, so each test that takes it skips its `[gpg]` case there. Those
# were on the list by hand, and the next one without its line would have failed the Windows run with this guard
# passing. How it slipped past: the guard was written from the three tests B2-2 named, all of them decorated. The
# class is the same list kept by hand, one step further from the mark, so the marks are followed here wherever
# they are put: on a test, or on a case of a fixture the test takes, itself or through another fixture.
def needing_gpg(source):
    """{test: the ids of its cases that skip without gpg, None for all of them} of a test module's text: the tests
    decorated `@needs_gpg`, and the ones that take a fixture with a case marked `needs_gpg`, by that case's id."""
    import ast
    functions = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)]

    def is_mark(node):
        return isinstance(node, ast.Name) and node.id == "needs_gpg"
    cases = {}              # {fixture: the ids of its cases marked needs_gpg}
    fixtures = set()
    for node in functions:
        for d in node.decorator_list:
            call = d if isinstance(d, ast.Call) else None
            if "fixture" not in ast.unparse(call.func if call else d):
                continue
            fixtures.add(node.name)
            for kw in call.keywords if call else []:
                if kw.arg == "params":
                    marked = [ast.literal_eval(param.args[0]) for param in ast.walk(kw.value)
                              if isinstance(param, ast.Call) and ast.unparse(param.func) == "pytest.param"
                              and any(k.arg == "marks" and any(is_mark(n) for n in ast.walk(k.value)) for k in param.keywords)]
                    if marked:
                        cases[node.name] = [str(m) for m in marked]
    takes = {node.name: [a.arg for a in node.args.args] for node in functions}
    again = True
    while again:            # a fixture that takes one of those has its cases
        again = False
        for name in fixtures - set(cases):
            got = [c for arg in takes[name] for c in cases.get(arg, [])]
            if got:
                cases[name], again = got, True
    out = {}
    for node in functions:
        if node.name.startswith("test_"):
            if any(is_mark(d) for d in node.decorator_list):
                out[node.name] = None
            elif any(arg in cases for arg in takes[node.name]):
                out[node.name] = sorted({c for arg in takes[node.name] for c in cases.get(arg, [])})
    return out


def test_every_test_here_that_needs_gpg_is_one_the_windows_tier_may_skip():
    import conftest
    conftest.listed.cache_clear()
    entries = conftest.listed("windows")
    conftest.listed.cache_clear()
    with open(__file__, encoding="utf-8") as f:
        needing = needing_gpg(f.read())

    def lacking(needing):
        missing = []
        for name, cases in needing.items():
            test = f"tests/test_trust.py::{name}"
            mine = [entry[len(test) + 1:-1].split("-") for entry in entries if entry.startswith(test + "[") and entry.endswith("]")]
            if test in entries or (cases is None and mine):
                continue
            missing += [f"{test}[{case}]  # gpg not installed" for case in cases or [""] if not any(case in ids for ids in mine)]
        return missing
    by_fixture = [name for name, cases in needing.items() if cases]
    assert len(needing) - len(by_fixture) > 50 and len(by_fixture) >= 8, (len(needing), len(by_fixture))
    assert not lacking(needing), "tests/skips/windows.txt lacks:\n" + "\n".join(lacking(needing))
    # and the guard does say so of a test that is on no list: one decorated, one that takes `keys`, one that takes it
    # through a fixture of its own, and none of a test that takes neither
    made = needing_gpg("import pytest\n"
                       "@pytest.fixture(params=['ssh', pytest.param('gpg', marks=needs_gpg)])\ndef keys(request): pass\n"
                       "@pytest.fixture\ndef trust(env, keys): pass\n"
                       "@needs_gpg\ndef test_new_a(env): pass\n"
                       "def test_new_b(env, keys): pass\n"
                       "@pytest.mark.parametrize('n', [1, 2])\ndef test_new_c(trust, n): pass\n"
                       "def test_new_d(env): pass\n")
    assert made == {"test_new_a": None, "test_new_b": ["gpg"], "test_new_c": ["gpg"]}
    assert lacking(made) == ["tests/test_trust.py::test_new_a[]  # gpg not installed", "tests/test_trust.py::test_new_b[gpg]  # gpg not installed",
                             "tests/test_trust.py::test_new_c[gpg]  # gpg not installed"]


# U05-1 and B6-4 (#945's review, pass 3; the owner's decision 30: A). Add trust went through the other files' signed
# owners built on an owner before it looked from the tip down, and counted each that didn't verify toward the
# file's 16 (decision 28): 16 key files whose owners don't verify used the count up under a signed tip, and Add trust
# refused a Trust that a sync applies and an import adds (U05-1). And an owner of another file that did verify
# covered an owner under 16 signatures that don't, where a sync and an import halt at the limit (B6-4). How it
# slipped past: decisions 23 and 28 each brought one piece of a sync's rule to Add trust's own pass over the owners,
# and their tests held Add trust to that piece, in histories where its pass and a sync's search meet the same
# commits in the same order. The class is "one rule written twice": so the search is one piece of code
# (`gitsig.first_waiting`), Add trust decides by it, and R10.7.1's newest signed owner only chooses the signer shown.
def at_all_three(env, tid, tmp_path, authorities=None):
    """What Add trust, a sync of the Trust `tid` and an import say of the tip the repository has now: (the preview,
    the Trust's row after its sync, the import's result with the row it made). The import is into a database of
    its own, of the Trust with `authorities`, as exported, or else with the signers Add trust shows."""
    from appkata_core import transfer
    repo, db, root = env
    p = sync.preview_trust(Http(), repo.url)
    t = synced(env, tid)
    other = DB(str(tmp_path / "other" / "appkata.db"))
    given = authorities if authorities is not None else [{k: s[k] for k in ("kind", "fingerprint", "key")} for s in p.signers]
    out = transfer.apply(other, Http(), {"trusts": [{"url": repo.url, "authorities": given}]}, str(tmp_path / "other"))
    return p, t, (out, other.one("SELECT * FROM trusts"))


def exported(keys, *who):
    return [{"kind": keys.kind, "fingerprint": keys.fingerprint(n), "key": keys.key(n)} for n in who]


@pytest.mark.parametrize("key_files", [gitsig.VOUCH_TRIES - 1, gitsig.VOUCH_TRIES, gitsig.VOUCH_TRIES + 1])
@pytest.mark.parametrize("owner", ["unsigned", "signed"])
def test_other_files_owners_that_dont_verify_under_a_signed_tip_refuse_no_trust_that_a_sync_applies(env, tmp_path, key_files, owner):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "Trust 4", **({"ssh_seed": A} if owner == "signed" else {"author": "Sam", "email": "sam@x.org"}))
    wrong = []
    for n in range(key_files):                          # each the owner of a key file, naming the Authority's key
        write(repo, f"key {n}\n", f".appkata/keys/k{n:02}.asc")
        devtools.commit(repo, f"key {n}", ssh_seed=A)
        wrong.append(spoiled(repo))
    write(repo, "read\n", "NOTES.md")
    top = devtools.commit(repo, "read and agreed", ssh_seed=A)
    got = gitsig.Owned(repo, top, "AppKata.md")
    assert got.owners["AppKata.md"] == [theirs] and all(theirs in built_on(got, "AppKata.md", c) for c in wrong)
    p, t, (out, added) = at_all_three(env, tid, tmp_path, exported(SshKeys(), 0))
    # the Authority's commit at the tip is the first the search comes to, for every file (R10.7.5: always found)
    assert not p.error and [s["commit"] for s in p.signers] == [top], p.error          # it was refused from 16 on
    assert (t["problem"], rows(db, tid)["Xz"]["trust"]) == ("", 4), t["problem_detail"]
    assert out["trusts"] == 1 and not out["problems"], out
    assert t["verified_commit"] == added["verified_commit"] == p.start == wrong[-1]
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "Whether the Trust is added is decided as a sync would decide it" in r


@pytest.mark.parametrize("dont_verify", [gitsig.VOUCH_TRIES - 1, gitsig.VOUCH_TRIES, gitsig.VOUCH_TRIES + 1])
def test_another_files_signed_owner_covers_no_owner_past_the_limit_that_a_sync_and_an_import_halt_at(env, tmp_path, dont_verify):
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=B)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    write(repo, "a key\n", KEY_FILE)
    key = devtools.commit(repo, "a key file", ssh_seed=B)             # signed, and built on the contribution: R10.7.1's newest signed owner
    for n in range(dont_verify):
        write(repo, f"{n}\n", "NOTES.md")
        devtools.commit(repo, f"work {n}", ssh_seed=B)
        last = spoiled(repo)
    p, t, (out, added) = at_all_three(env, tid, tmp_path, exported(SshKeys(), 1))
    if dont_verify < gitsig.VOUCH_TRIES:
        assert not p.error and [s["commit"] for s in p.signers] == [key], p.error
        assert (t["problem"], t["verified_commit"], added["verified_commit"], p.start) == ("", key, key, key)
    else:
        # the search from the tip down ends at the limit before it comes to the key file's commit, at each of the three
        assert p.error == (f"The signature on {last[:7]}, which is built on the last change of AppKata.md, couldn't be verified: "
                           "the signature doesn't match."), p.error             # Add trust added it, by the key file's commit
        assert (t["problem"], t["verified_commit"], rows(db, tid)["Xz"]["trust"]) == ("unsigned", first, 5)
        assert out["trusts"] == 0 and out["problems"] == [f"{repo.url}: the latest change of AppKata.md ({theirs[:7]}) isn't signed by one of its authorities"], out
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "only chooses which signer the dialog shows" in r


def test_a_newest_signed_owner_whose_signer_alone_would_halt_the_file_at_a_sync_is_not_the_one_shown(env, tmp_path):
    # Found with the fix: the signer shown is the newest signed owner's (R10.7.1), and a sync from nothing, an import,
    # then looks with that signer alone. Here the owner is signed, so the search passes it by itself; the key file's
    # owner is built on it and newer, so its signer alone was shown, under 16 signatures that name that signer's key
    # and don't verify: Add trust added a Trust whose own export no import takes.
    repo, db, root = env
    keys = SshKeys()
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
    second_authority(db, tid)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "Trust 4", ssh_seed=A)
    write(repo, "a key\n", KEY_FILE)
    key = devtools.commit(repo, "a key file", ssh_seed=B)
    said = []
    for n in range(gitsig.VOUCH_TRIES):
        if n == gitsig.VOUCH_TRIES - 1:                 # with 15 of them the key file's signer is shown alone, and passes alone
            p, t, (out, added) = at_all_three(env, tid, tmp_path / "15")
            assert not p.error and [(s["fingerprint"], s["commit"]) for s in p.signers] == [(keys.fingerprint(1), key)], p.error
            assert out["trusts"] == 1 and (t["problem"], t["verified_commit"], added["verified_commit"]) == ("", key, key), out
        write(repo, f"{n}\n", "NOTES.md")
        devtools.commit(repo, f"work {n}", ssh_seed=B)
        spoiled(repo)
    p, t, (out, added) = at_all_three(env, tid, tmp_path / "16")
    assert not p.error and [(s["fingerprint"], s["commit"]) for s in p.signers] == [(keys.fingerprint(0), theirs), (keys.fingerprint(1), key)], p.error
    assert out["trusts"] == 1 and not out["problems"] and added["verified_commit"] == p.start == key, out          # (the import refused it)
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "the file is covered by the commits a sync's search passes it by, and their signers are shown" in r


# The class of U05-1 and B6-4, held on histories nobody chose: Add trust, a sync and an import give one answer for a tip.
# Each history starts at a commit the first Authority signed, where the Trust is added; a second Authority is
# enabled, and what follows is drawn: changes of AppKata.md, of two key files and of a file that is none of the
# Trust's, on the main line or on a branch from an earlier commit that a merge brings in, each signed by one of
# the two, by nobody, or with a signature that names one's key and doesn't verify. The limit is 3 here, so that
# short histories reach it. Held of each: Add trust adds the tip exactly when the sync of the Trust applies it
# and when an import with both Authorities adds it; and a Trust that is added starts at the same commit at all
# three, and is imported again with the signers Add trust showed, alone, as its export has them.
def test_add_trust_a_sync_and_an_import_give_one_answer_on_generated_histories(tmp_path, monkeypatch, serve):
    import random
    from appkata_core import transfer
    monkeypatch.setattr(gitsig, "VOUCH_TRIES", 3)
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    keys = SshKeys()
    signers = {"A": {"ssh_seed": A}, "B": {"ssh_seed": B}, "nobody": {"author": "Sam", "email": "sam@x.org"}}
    added = at_the_limit = merges = 0
    for seed in range(36):
        rng = random.Random(seed)
        here = tmp_path / str(seed)
        repo = serve(str(here / "reviews"))
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        db, root = DB(str(here / "data" / "appkata.db")), str(here / "data")
        env = repo, db, root
        tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=A)
        second_authority(db, tid)

        def change(n):
            what = rng.choice(["the table", "a key file", "a key file", "another file", "another file"])
            if what == "the table":
                write(repo, TABLE + row("Xz", rng.randint(1, 3)))
            elif what == "a key file":
                write(repo, f"key {rng.randint(0, 2)}\n", f".appkata/keys/k{rng.randint(0, 1)}.asc")
            else:
                write(repo, f"{seed} {n}\n", "NOTES.md")

        def commit(message):
            who = rng.choice(["A", "B", "nobody", "nobody", "A spoiled", "A spoiled", "B spoiled"])
            c = devtools.commit(repo, message, **signers[who.split()[0]])
            return spoiled(repo) if who.endswith("spoiled") else c
        main = [first]
        for n in range(rng.randint(3, 12)):
            if rng.random() < 0.3:
                git_(repo, "checkout", "-q", "-b", f"side{n}", rng.choice(main))
                for k in range(rng.randint(1, 2)):
                    change(f"{n}.{k}")
                    commit(f"side {n}.{k}")
                git_(repo, "checkout", "-q", "main")
                git_(repo, "merge", "--no-ff", "--no-commit", f"side{n}", check=False)
                if rng.random() < 0.5:
                    change(n)               # the merge writes a file of its own
                else:
                    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
                merges += 1
            else:
                change(n)
            main.append(commit(f"change {n}"))
        both = exported(keys, 0, 1)
        p, t, (out, row_) = at_all_three(env, tid, here, both)
        said = (seed, p.error, t["problem"], t["problem_detail"], out)
        assert (not p.error) == (t["problem"] == "") == (out["trusts"] == 1), said
        adv = gitsig.judge(repo, tip(repo), "AppKata.md", "", [gitsig.Authority(a["kind"], a["fingerprint"], a["key"]) for a in both])
        assert (not p.error) == (adv.problem == ""), said
        if p.error:
            assert t["verified_commit"] == first and len(out["problems"]) == 1, said
            # each names the same file, and the same commit unless Add trust names the signature that stands in the way
            assert adv.file in p.error and adv.file in t["problem_detail"] and adv.file in out["problems"][0], said
            assert adv.stopped.commit[:7] in p.error or (adv.vouching and adv.vouching.commit[:7] in p.error), said
            at_the_limit += "which is built on the last change of" in p.error
            continue
        added += 1
        assert t["verified_commit"] == row_["verified_commit"] == p.start == adv.verified, said
        mine = [{k: s[k] for k in ("kind", "fingerprint", "key")} for s in p.signers]
        with_shown = gitsig.judge(repo, tip(repo), "AppKata.md", "", [gitsig.Authority(a["kind"], a["fingerprint"], a["key"]) for a in mine])
        assert (with_shown.problem, with_shown.verified) == ("", p.start), (said, mine)
        again = DB(str(here / "again" / "appkata.db"))
        out = transfer.apply(again, Http(), {"trusts": [{"url": repo.url, "authorities": mine}]}, str(here / "again"))
        assert out["trusts"] == 1 and again.one("SELECT * FROM trusts")["verified_commit"] == p.start, (said, out)
        sync.drop_preview(p)
    # the histories drawn are of each kind: added and refused, refused at the limit, and with a merge
    assert added >= 8 and 36 - added >= 8 and at_the_limit >= 4 and merges >= 20, (added, at_the_limit, merges)


def test_add_trust_counts_every_signed_commit_toward_the_limit_where_a_sync_counts_those_naming_an_authoritys_key(env, tmp_path):
    # What is left between the three after decision 30, and said in R10.7.1 (a question kept for the owner, round 3): at
    # Add trust nobody is an Authority, so any signed commit may be the one that vouches and each that doesn't verify
    # counts toward the 16; a sync, and an import, pass over a signature that names no Authority's key. Under 16
    # commits that name a key nobody's signature verifies with, the commit that vouches is reached by those two alone.
    repo, db, root = env
    tid, first = trust_of(env, TABLE + row("Xz", 5), ssh_seed=B)
    write(repo, TABLE + row("Xz", 4))
    theirs = devtools.commit(repo, "a contribution", author="Sam", email="sam@x.org")
    write(repo, "read\n", "NOTES.md")
    vouch = devtools.commit(repo, "read and agreed", ssh_seed=B)
    for n in range(gitsig.VOUCH_TRIES):
        if n == gitsig.VOUCH_TRIES - 1:
            assert [s["commit"] for s in sync.preview_trust(Http(), repo.url).signers] == [vouch]
        write(repo, f"{n}\n", "NOTES.md")
        devtools.commit(repo, f"work {n}", ssh_seed=b"\x33" * 32)
        last = spoiled(repo)
    p, t, (out, added) = at_all_three(env, tid, tmp_path, exported(SshKeys(), 1))
    assert p.error == f"The signature on {last[:7]}, which is built on the last change of AppKata.md, couldn't be verified: the signature doesn't match."
    assert (t["problem"], t["verified_commit"]) == ("", theirs) and (out["trusts"], added["verified_commit"]) == (1, theirs)
    write(repo, "read again\n", "NOTES.md")
    top = devtools.commit(repo, "read again", ssh_seed=B)               # an Authority's commit at the tip is always found
    assert [s["commit"] for s in sync.preview_trust(Http(), repo.url).signers] == [top]
    r = " ".join(reqdocs.item("R10.7.1").split())
    assert "Every signed commit counts toward the 16 here, whatever key it names, where a sync counts the ones that name an Authority's key" in r


# #1042's review, P1-C211 (security, Med, latent). The gpg that says whether a Trust's OpenPGP signatures are good
# was looked for with `shutil.which("gpg")`, which on Windows looks in the current folder before any folder of the
# PATH, and on every system takes an empty or relative entry of the PATH as the current folder; and Git for Windows'
# own was looked for under whatever `git --exec-path` printed, the current folder when it printed nothing. So a
# `gpg.exe` in the folder AppKata was started in verified every signature. How it slipped past: every test of a gpg
# check names its program itself (`gpg_program` replaced, or the one on this machine's PATH); none asked where the
# program is looked for. The class: a program whose answer is trusted, found by a rule that reads the current
# folder. So the rule is held here: an absolute entry of the PATH, in its order, or nothing.
def test_the_gpg_that_verifies_is_never_one_found_in_the_current_folder(monkeypatch, tmp_path):
    def program(folder, name="gpg"):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name + (".exe" if os.name == "nt" else ""))
        with open(path, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(path, 0o755)
        return os.path.normcase(path)

    def found():
        """The gpg that is found, in the letters Windows compares a file's name in: it is found there by PATHEXT's
        ending, as `gpg.EXE`, which is the file `gpg.exe` (as `shutil.which` names it too). The test compared the two
        texts, and failed on Windows on its own spelling (#1042's Windows VM run, item 5)."""
        return os.path.normcase(gitsig.gpg_program())
    here, first, second = str(tmp_path / "started in"), str(tmp_path / "first"), str(tmp_path / "second")
    planted = program(here)
    program(os.path.join(here, "bin"))
    os.makedirs(first)
    monkeypatch.chdir(here)
    if os.name == "nt":
        from appkata_core import windows
        monkeypatch.setattr(windows, "git_gpg", lambda: "")
    # no folder of the PATH has one: the current folder's isn't found, by Windows' own rule or by an entry that means it
    for path in ("", first, os.pathsep.join(["", first]), os.pathsep.join([first, ""]), os.pathsep.join([".", first]), os.pathsep.join([first, "bin"]),
                 os.pathsep.join(["bin", ".", first, os.curdir + os.sep])):
        monkeypatch.setenv("PATH", path)
        assert gitsig.gpg_program() == "" and gitsig.program_on_the_path("gpg") == "", path
    # one that has: that one, by its absolute path, the first in the PATH's order, behind whatever names the current folder
    real = program(second)
    for path in (second, os.pathsep.join(["", ".", "bin", first, second]), os.pathsep.join([first, second, ""])):
        monkeypatch.setenv("PATH", path)
        assert found() == real and os.path.isabs(gitsig.gpg_program()), path
    earlier = program(first)
    monkeypatch.setenv("PATH", os.pathsep.join([".", first, second]))
    assert found() == earlier
    # a file there that the user can't run is no program (a mode is POSIX's), nor is a folder of that name
    if os.name != "nt":
        os.chmod(earlier, 0o644)
        assert found() == (earlier if os.geteuid() == 0 else real)
    os.remove(earlier)
    os.makedirs(earlier)
    assert found() == real
    # the current folder is searched where the user's PATH names it by its absolute path: the user's own word
    monkeypatch.setenv("PATH", os.pathsep.join([here, second]))
    assert found() == planted
    # and whatever Git for Windows' lookup says, only an absolute path is a program's
    monkeypatch.setenv("PATH", first)
    # (the module is loaded before `os.name` is stood in for: it reads the system once, as it loads, and loaded
    # first under the stand-in it said "Windows" to every later test of the run, on Linux: IS_WINDOWS)
    from appkata_core import windows
    monkeypatch.setattr(gitsig.os, "name", "nt")
    for said, taken in (("usr\\bin\\gpg.exe", ""), ("gpg.exe", ""), ("", ""), (real, real)):
        monkeypatch.setattr(windows, "git_gpg", lambda said=said: said)
        monkeypatch.setenv("PATHEXT", ".EXE")
        assert gitsig.gpg_program() == taken, said
    assert "which(" not in inspect.getsource(gitsig.gpg_program).split('"""')[2]


# #1042's review, P1-255 (Med, latent). Every git of a Trust was given the user's environment as it is, and with it
# the names by which an environment tells git which repository it is in. Started from a shell that has `GIT_DIR` (a
# hook, a rebase's `exec` line), `git -C <the Trust's clone> ...` read and wrote the user's repository: a Trust's
# fetch came back with the user's tip, whose file was judged by that Trust's Authorities, and the fetch wrote there.
# How it slipped past: #1027's tests ask that a command is given the user's environment and nothing of AppKata's,
# and no test starts AppKata's git from an environment a git set up. The class: a name of the user's environment
# that changes what the command AppKata wrote means. So the rule is one function every git start is given
# (platform.git_env), held three ways: real runs under such an environment, git's own list of the names, and a
# reading of every git start in src.
def test_a_git_appkata_runs_reads_the_repository_appkata_names_whatever_the_environment_says(monkeypatch, tmp_path):
    import ast
    import inspect
    from appkata_core import platform
    clean = platform.git_env({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}, env=dict(os.environ))

    def made(name):
        folder = str(tmp_path / name)
        for args in (["init", "-q", "-b", "main", folder], ["-C", folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q",
                                                             "--allow-empty", "-m", name]):
            subprocess.run(["git", *args], check=True, env=clean, capture_output=True)
        return folder, subprocess.run(["git", "-C", folder, "rev-parse", "HEAD"], check=True, env=clean, capture_output=True, text=True).stdout.strip()
    users, users_tip = made("the user's")
    trusts, trusts_tip = made("the Trust's clone")
    assert users_tip != trusts_tip
    monkeypatch.setenv("GIT_DIR", os.path.join(users, ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", users)
    monkeypatch.setenv("GIT_INDEX_FILE", os.path.join(users, ".git", "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", os.path.join(users, ".git", "objects"))
    monkeypatch.setenv("GIT_NAMESPACE", "elsewhere")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")                                # configuration is the user's, as ~/.gitconfig is: kept
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "From the environment")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")              # the user's own, and no repository's: kept
    # the three roads a git of gitsig's is started by: `git`, `_run` with no environment named, and `_run` with one
    assert gitsig.git(trusts, "rev-parse", "HEAD").strip() == trusts_tip
    assert os.path.samefile(gitsig.git(trusts, "rev-parse", "--show-toplevel").strip(), trusts)
    assert gitsig.git(trusts, "config", "--get", "user.name", check=False).strip() == "From the environment"
    assert gitsig.is_ancestor(trusts, trusts_tip, trusts_tip) and not gitsig.is_ancestor(trusts, users_tip, trusts_tip)
    assert gitsig.check_commit(trusts, trusts_tip).commit == trusts_tip
    # a write goes to the repository named too: the user's is as it was
    gitsig.git(trusts, "update-ref", "refs/heads/written", trusts_tip)
    assert subprocess.run(["git", "-C", users, "for-each-ref", "--format=%(refname)"], check=True, env=clean, capture_output=True,
                          text=True).stdout.split() == ["refs/heads/main"]
    given = platform.git_env({"LC_ALL": "C"})
    assert given["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes" and given["LC_ALL"] == "C" and "PATH" in {n.upper() for n in given}
    assert not [n for n in given if n.startswith(("GIT_DIR", "GIT_WORK", "GIT_INDEX", "GIT_OBJECT", "GIT_NAMESPACE"))]
    assert (given["GIT_CONFIG_COUNT"], given["GIT_CONFIG_KEY_0"], given["GIT_CONFIG_VALUE_0"]) == ("1", "user.name", "From the environment")
    assert platform.git_env({"GIT_DIR": "/the/run's/own"})["GIT_DIR"] == "/the/run's/own"         # a run's own setting is the run's
    # Windows' names have no case
    monkeypatch.setattr(platform, "OS", "windows")
    assert platform.git_env(env={"Git_Dir": "x", "git_work_tree": "y", "Path": "p", "Git_Config_Count": "0", "GIT_DIRS": "kept"}, user_waits=True) == \
        {"Path": "p", "Git_Config_Count": "0", "GIT_DIRS": "kept", "GIT_TERMINAL_PROMPT": "0", "SSH_ASKPASS_REQUIRE": "force"}
    monkeypatch.undo()
    # git's own list of the names (what it takes out for a hook's git in another repository): each is in the rule's,
    # or is configuration, which is the user's as ~/.gitconfig is (the demo's build fetches its Trusts by it)
    gits_own = subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True, env=clean, capture_output=True, text=True).stdout.split()
    assert len(gits_own) >= 12 and set(gits_own) <= platform.GITS_REPOSITORY | platform.GITS_CONFIGURATION, sorted(gits_own)
    assert platform.GITS_CONFIGURATION == {"GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"} and not platform.GITS_CONFIGURATION & platform.GITS_REPOSITORY
    # and every start of git in src is given it: a list that begins "git" is in a function that calls git_env once for each
    src = os.path.dirname(inspect.getsourcefile(gitsig))
    starts = {}
    for folder, _, files in os.walk(os.path.dirname(src)):
        for name in (n for n in files if n.endswith(".py")):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
                lists = [n for n in ast.walk(function) if isinstance(n, ast.List) and n.elts and isinstance(n.elts[0], ast.Constant)
                         and n.elts[0].value == "git"]
                if lists:
                    calls = [n for n in ast.walk(function) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "git_env"]
                    starts[f"{name}:{function.name}"] = (len(lists), len(calls))
    assert all(calls >= lists for lists, calls in starts.values()), starts
    assert {"gitsig.py:git", "gitsig.py:is_ancestor", "gitsig.py:check_commit", "gitsig.py:_check_gpg", "windows.py:git_gpg",
            "forges.py:_git_out"} <= set(starts), starts
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("A git AppKata runs is given none of the names by which an environment tells git which repository it is in (`GIT_DIR`, "
            "`GIT_WORK_TREE`, `GIT_INDEX_FILE` and their like): it reads the repository AppKata names. Configuration the environment "
            "gives git (`GIT_CONFIG_COUNT` and its keys and values) is the user's, and is passed on.") in said


# CR1 #1046 (#1042's review pass 2, P2-54; the owner's decision of Dec 29 in place of its remedy). A git AppKata runs
# was given `GIT_TERMINAL_PROMPT=0` and empty askpass programs, which stop git's own question and the programs it
# starts, and not a credential helper's own window: Git Credential Manager, which Git for Windows turns on, shows its
# sign-in window whenever it runs in a desktop session, so a Trust whose https repository answers 401 opened one at
# every background Sync, and the run waited on it. How it slipped past: the settings were written at each call, for
# the prompts git itself has, and nothing asked what else can ask. The class is "work nobody started that asks
# somebody something", so the rule is one function's (platform.git_env): a git asks nothing unless its run is marked
# as one the user started and waits for, which two actions are (Add trust's Check, a review's save and push). It is
# held four ways: the function, real runs of a Sync, an import and Add trust's Check, a review's save, and a
# reading of every mark in src.
#
# The owner's decision of Dec 30 (the walk thru's item 3, B): only a window may ask. A marked run had all four names
# as the user has them, git's question on a terminal among them, and AppKata is a window: a question on the terminal
# it was started from is one its user doesn't see, and the run can only wait on it. So `GIT_TERMINAL_PROMPT=0` is
# every run's (platform.GIT_ASKS_NO_TERMINAL), and a marked run keeps the user's other three: Git Credential
# Manager's window and the password program. The terminal itself is taken away in the next test but one.
def test_a_git_appkata_runs_asks_nothing_unless_the_user_started_it_and_waits(env, monkeypatch, tmp_path):
    import ast
    from appkata_core import platform, review, transfer
    never, no_terminal = platform.GIT_NEVER_ASKS, platform.GIT_ASKS_NO_TERMINAL
    assert never == {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never"}
    assert no_terminal == {"GIT_TERMINAL_PROMPT": "0"}
    users = {"PATH": "/usr/bin", "HOME": "/home/u", "GIT_ASKPASS": "/usr/bin/ksshaskpass", "SSH_ASKPASS": "/usr/bin/ksshaskpass", "GCM_INTERACTIVE": "always"}
    # in a run nobody marked, all four over the user's own; where the user waits, the terminal's one over the user's
    # own (a "1" of theirs too) and the other three as the user has them, or none where they have none
    assert platform.git_env(env=users) == {**users, **never} == platform.git_env(env=users, user_waits=False)
    # ...and ssh told to use the password program whatever the session (the walk thru's item 15), unless the user
    # has said how ssh is to ask; a run nobody waits for is told nothing of it
    waits = {"GIT_TERMINAL_PROMPT": "0", "SSH_ASKPASS_REQUIRE": "force"}
    assert platform.SSH_ASKS_WHATEVER_THE_SESSION == {"SSH_ASKPASS_REQUIRE": "force"}
    assert platform.git_env(env=users, user_waits=True) == {**users, **waits}
    assert platform.git_env(env={**users, "GIT_TERMINAL_PROMPT": "1"}, user_waits=True) == {**users, **waits}
    assert platform.git_env({"LC_ALL": "C"}, env={"PATH": "p"}, user_waits=True) == {"PATH": "p", "LC_ALL": "C", **waits}
    for theirs in ("never", "prefer", "force", ""):
        assert platform.git_env(env={**users, "SSH_ASKPASS_REQUIRE": theirs}, user_waits=True)["SSH_ASKPASS_REQUIRE"] == theirs
        assert platform.git_env(env={**users, "SSH_ASKPASS_REQUIRE": theirs})["SSH_ASKPASS_REQUIRE"] == theirs
    assert "SSH_ASKPASS_REQUIRE" not in platform.git_env(env=users) and "SSH_ASKPASS_REQUIRE" not in never
    with monkeypatch.context() as on_windows:                            # (a name is the same in any case there)
        on_windows.setattr(platform, "OS", "windows")
        assert platform.git_env(env={"Ssh_Askpass_Require": "never"}, user_waits=True) == {"Ssh_Askpass_Require": "never", "GIT_TERMINAL_PROMPT": "0"}
    assert platform.git_env({"GIT_TERMINAL_PROMPT": "1"}, env=users)["GIT_TERMINAL_PROMPT"] == "1"          # (a run's own setting is the run's)

    def asks(given):
        return {name: given.get(name) for name in never}
    # real runs: which of AppKata's gits may ask
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    for name in ("GIT_TERMINAL_PROMPT", "GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GCM_INTERACTIVE", "always")                    # the user's own choice
    ran, real, watched = [], subprocess.run, [True]

    def run(cmd, *args, **kw):
        if watched[0] and cmd[0] == "git":
            ran.append((cmd, kw["env"]))
        return real(cmd, *args, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    # Add trust's Check: the one git that reaches the repository may ask, as the user has it; the others, which read the clone, never
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error, p.error
    may_ask = [(cmd, given) for cmd, given in ran if asks(given) != never]
    assert len(ran) > 3 and [cmd[1] for cmd, _ in may_ask] == ["clone"], [cmd[:4] for cmd, _ in may_ask]
    assert asks(may_ask[0][1]) == {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": None, "SSH_ASKPASS": None, "GCM_INTERACTIVE": "always"}
    # a Sync: each fetch of the Trust (its clone is the Check's, kept), and every reading of it
    del ran[:]
    tid = sync.add_trust(db, p, root)
    for n in (4, 3):
        watched[0] = False
        write(repo, TABLE + row("Xz", n))
        devtools.commit(repo, f"row {n}", ssh_seed=A)
        watched[0] = True
        sync.sync_trust(db, Http(), tid, root)
        assert db.one("SELECT problem FROM trusts WHERE id=?", (tid,))["problem"] == "" and rows(db, tid)["Xz"]["trust"] == n
    reached = {cmd[3] if cmd[1] == "-C" else cmd[1] for cmd, _ in ran}
    assert "fetch" in reached and len(ran) > 6 and all(asks(given) == never for _, given in ran), reached
    # an import, which nobody named as one the user waits for
    del ran[:]
    db.x("DELETE FROM trusts")
    out = transfer.apply(db, Http(), {"trusts": [{"url": repo.url, "name": "Reviews",
                                                  "authorities": [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]}]}, root)
    assert out["trusts"] == 1 and any(cmd[1] == "clone" for cmd, _ in ran) and all(asks(given) == never for _, given in ran), out
    monkeypatch.setattr(subprocess, "run", real)
    # a review's save: its commit and its push are what the user asked for, and its amend
    mine, origin = str(tmp_path / "mine"), str(tmp_path / "origin.git")
    for args in (["init", "-q", "--bare", "-b", "main", origin], ["init", "-q", "-b", "main", mine], ["-C", mine, "remote", "add", "origin", origin],
                 ["-C", mine, "config", "user.name", "Me"], ["-C", mine, "config", "user.email", "me@example.org"],
                 ["-C", mine, "config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], check=True, capture_output=True)
    marked, real_git = [], gitsig.git

    def git(top, *args, **kw):
        marked.append((" ".join(a for a in args[:3] if a in ("commit", "push", "--amend")) or args[0], kw.get("user_waits", False)))
        if args[:2] == ("log", "-1"):
            return "G\n"                # as git says of a signed commit: this one isn't, and what is watched is the push it allows
        return real_git(top, *(a for a in args if a != "-S"), **kw)
    monkeypatch.setattr(gitsig, "git", git)
    res = review.save(os.path.join(mine, "AppKata.md"), "Xz", "https://github.com/tukaani-project/xz", [], 5, 4, "", commit=True, push=True)
    assert res.committed and res.pushed and not res.error, res
    assert [what for what, user_waits in marked if user_waits] == ["commit", "push"] and len(marked) > 6
    del marked[:]
    assert review.amend_signed(os.path.join(mine, "AppKata.md")).committed
    assert [what for what, user_waits in marked if user_waits] == ["commit --amend"]
    monkeypatch.setattr(gitsig, "git", real_git)
    # ...and the mark is the run's environment: the same run, marked and not
    given = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: (given.append(kw["env"]), real(cmd, **kw))[1])
    gitsig.git(None, "--version")
    gitsig.git(None, "--version", user_waits=True)
    assert asks(given[0]) == never and asks(given[1]) == {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": None, "SSH_ASKPASS": None, "GCM_INTERACTIVE": "always"}
    monkeypatch.setattr(subprocess, "run", real)
    # every mark in src, read as it is written: a run is marked where it is called, by these and no other, and nothing
    # else sets what asks
    src = written.path("src")
    marks, sets = {}, []
    for folder, _, files in os.walk(src):
        for name in (n for n in files if n.endswith(".py")):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                text = f.read()
            for function in (n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef)):
                for call in (n for n in ast.walk(function) if isinstance(n, ast.Call)):
                    for keyword in call.keywords:
                        if keyword.arg == "user_waits" and not (isinstance(keyword.value, ast.Name) and keyword.value.id == "user_waits"):
                            marks.setdefault(f"{name}:{function.name}", []).append(ast.unparse(keyword.value))
            sets += [f"{name}:{n}" for n, line in enumerate(text.splitlines(), 1) if re.search(r"GIT_TERMINAL_PROMPT|GIT_ASKPASS|SSH_ASKPASS|GCM_INTERACTIVE", line)
                     and not line.lstrip().startswith("#") and "`" not in line]
    # (the commit step's two runs the user waits for are in `_commit`, which `commit_file` and a save both end in: P4-20)
    assert marks == {"sync.py:_check_trust": ["True"], "review.py:_commit": ["True", "True"], "review.py:amend_signed": ["True"]}, marks
    assert len(sets) == 3 and all(line.startswith("platform.py:") for line in sets), sets          # (the one name of every run, the four, and what ssh is told)
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("No git AppKata runs asks anything on a terminal, where the user of a window sees no question: git's question there is off in "
            "every run (`GIT_TERMINAL_PROMPT=0`)") in said
    assert ("A git AppKata runs for work it starts itself (a Sync, a background check) asks its user nothing at all: the password programs "
            "git and ssh start, and the sign-in window of Git Credential Manager, the credential helper Git for Windows turns on, are off "
            "too (empty `GIT_ASKPASS` and `SSH_ASKPASS`, `GCM_INTERACTIVE=never`), so ssh's question is asked of nobody and fails, and a "
            "credential that is stored still works.") in said
    assert ("Only in an action the user starts and waits for (Add trust's **Check**, R7.6.2; a review's save and its push, R8.5) are those "
            "three as the user has them, so only a window may ask there: Git Credential Manager's sign-in window, or the password program "
            "the user has set, which ssh turns to where it has no terminal.") in said       # (and in which sessions: the test of P4-2, below)
    assert "Where there is no program to start, ssh's question fails. An ssh agent that holds the key works in every run, as a stored credential does." in said


# #1057's review, P1-2 and P1-3 (regressions of #1046's fix). Add trust's Check may ask for a sign-in, and only its
# clone was marked so. The clone left the files out (`--filter=blob:none`), so each read after it (the Trust's
# file, each key file) was a git that fetched from the repository again, in a run that never asks: a sign-in that
# is kept nowhere answered the clone, and the first read failed with "could not fetch <sha> from promisor remote",
# with no word of the sign-in. How it slipped past: the test above serves its repository from a server that
# ignores the filter (git's own does unless `uploadpack.allowFilter` is set, and a folder's path always does), so
# its clone held every file and "the others read the clone" was the fixture's doing; every forge honors the
# filter. The class is "a rule about which run reaches out, tested where no other run has reason to": so the
# repository here is served as a forge serves one, and taken away the moment the Check's clone has ended, where
# any git that still reaches for it fails.
@pytest.fixture
def filtering(tmp_path, monkeypatch):
    """A repository whose server honors a clone's filter, as every forge does, at an https address a Trust can
    have: the Repo, with its `url`. git is told, as a user's mirror setting tells it, to fetch that address from
    the folder over `file://`, the transport that asks the repository's own upload-pack."""
    repo = Repo(str(tmp_path / "forge" / "reviews"))
    os.makedirs(repo)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    subprocess.run(["git", "-C", repo, "config", "uploadpack.allowFilter", "true"], check=True)
    repo.url = "https://forge.test/jo/reviews.git"
    at = os.path.realpath(repo).replace("\\", "/")
    for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", f"url.file://{'' if at.startswith('/') else '/'}{at}.insteadOf"),
                        ("GIT_CONFIG_VALUE_0", repo.url)):
        monkeypatch.setenv(name, value)
    return repo


def test_add_trusts_check_takes_all_it_reads_in_the_one_git_that_may_ask(filtering, monkeypatch, tmp_path):
    from appkata_core import platform, transfer
    repo, never = filtering, platform.GIT_NEVER_ASKS
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "second", ssh_seed=A)

    def missing(clone):
        """The objects a clone knows of and doesn't hold (git names each with a `?`, and fetches none to say so)."""
        return [line for line in gitsig.git(clone, "rev-list", "--objects", "--missing=print", "--all").splitlines() if line.startswith("?")]
    # the server does honor the filter: a clone made as the Check's was holds no file, and is one that fetches them
    probe = str(tmp_path / "probe")
    gitsig.git(None, "clone", "--quiet", "--no-checkout", "--filter=blob:none", "--", repo.url, probe)
    assert len(missing(probe)) == 2 and gitsig.git(probe, "config", "--get", "remote.origin.promisor").strip() == "true"
    ran, real, gone = [], subprocess.run, repo + ".gone"

    def run(cmd, *args, **kw):
        if watched[0] and cmd[0] == "git":
            ran.append((cmd, kw["env"]))
        done = real(cmd, *args, **kw)
        if cmd[:2] == ["git", "clone"] and takes_away[0]:
            os.rename(repo, gone)                       # from here on nothing reaches the repository
        return done
    takes_away, watched = [True], [True]
    monkeypatch.setattr(subprocess, "run", run)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and (p.path, p.apps) == ("AppKata.md", 1), p.error       # it was "could not fetch <sha> from promisor remote"
    assert os.path.isdir(gone) and not os.path.exists(repo)
    may_ask = [cmd for cmd, given in ran if {name: given.get(name) for name in never} != never]
    assert len(ran) > 3 and [cmd[1] for cmd in may_ask] == ["clone"] and not [a for a in may_ask[0] if a.startswith("--filter")], may_ask
    # ...and by the clone itself, whatever is read of it later: it lacks nothing, and is no clone that fetches what it lacks
    assert missing(p.repo_dir) == [] and gitsig.git(p.repo_dir, "config", "--get", "remote.origin.promisor", check=False).strip() == ""
    # the Trust it adds syncs as any other, asking nothing
    os.rename(gone, repo)
    takes_away[0] = watched[0] = False
    db, root = DB(str(tmp_path / "data" / "appkata.db")), str(tmp_path / "data")
    tid = sync.add_trust(db, p, root)
    write(repo, TABLE + row("Xz", 3))
    devtools.commit(repo, "third", ssh_seed=A)
    del ran[:]
    watched[0] = True
    sync.sync_trust(db, KeyServer(), tid, root)
    assert db.one("SELECT problem FROM trusts WHERE id=?", (tid,))["problem"] == "" and rows(db, tid)["Xz"]["trust"] == 3
    assert any(cmd[3] == "fetch" for cmd, _ in ran if cmd[1] == "-C") and all({name: given.get(name) for name in never} == never for _, given in ran)
    assert missing(sync.trust_dir(repo.url, root)) == []
    # A run nobody waits for still leaves the files out, and fetches each it reads: every git of it asks nothing,
    # the clone and the ones after it alike, so there is no run of it that may ask and another that may not
    del ran[:]
    db.x("DELETE FROM trusts")
    out = transfer.apply(db, Http(), {"trusts": [{"url": repo.url, "name": "Reviews",
                                                  "authorities": [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]}]}, root)
    clones = [cmd for cmd, _ in ran if cmd[1] == "clone"]
    assert out["trusts"] == 1 and len(clones) == 1 and "--filter=blob:none" in clones[0], out
    assert all({name: given.get(name) for name in never} == never for _, given in ran)
    assert rows(db, db.one("SELECT id FROM trusts")["id"])["Xz"]["trust"] == 3


# #1057's review, P1-1 (latent; found by both discovery runs). R1.3 came to say that a git AppKata starts itself asks
# its user nothing, and the four names that hold it to that (platform.GIT_NEVER_ASKS) reach git's own question, the
# password programs and Git Credential Manager's window. ssh asks by itself, on the terminal: a key's passphrase, a
# password, whether to trust a host it hasn't seen are read from `/dev/tty`, which no name of the environment turns
# off. An AppKata started from a terminal, whose background Sync fetched an SSH Trust with such a key, printed ssh's
# question there, and the Sync's git waited on it until its two minutes were over. How it slipped past: #1046's rule
# was written from the list of what git can be told not to ask, and ssh's terminal isn't on git's list. The class
# is "work nobody started that asks somebody something" still, by a door the environment doesn't close: so a git
# nobody waits for is started with no terminal (a session of its own), where ssh finds none and its question fails,
# and that is held by a real run under a real terminal, by what every run is started with, and by a reading of
# every start of git in src.
#
# The owner's decisions of Dec 30 (the walk thru's items 3 and 14, both B): only a window may ask, so every git is
# started so, the ones the user waits for too. Those kept the terminal "as R1.3 leaves it": git's own question for
# a user name, and ssh's for a passphrase or a new host, were printed on the terminal an AppKata was started from,
# while its user looked at Add trust's busy **Check** for ten minutes. Now no git has a terminal and git's question
# there is off in each, and where the user waits what may ask is a window: the password program the user has set,
# which git and ssh turn to, and Git Credential Manager's. Held by real runs of both kinds under a real terminal,
# with and without a password program of the user's: what ssh finds, what git's own question is answered by, and
# that the terminal shows nothing.
#
# #1057's review, P4-5: a session of its own takes `/dev/tty` away, not the input a git inherits, which is the
# terminal too where AppKata was started from a shell. git hands it to the program that signs a commit with an ssh
# key, and ssh-keygen read the key's passphrase from it, its prompt in the output AppKata keeps: a review's signed
# commit asked nowhere, never started the user's password program, and waited its ten minutes. How it slipped
# past: the runs below read what ssh could open, and a fetch's ssh has git's own pipe for its input; no run signed.
# The class is the one above, a terminal a git still reaches, by the one thing a new session leaves it. So every
# git reads what AppKata gives it or nothing, held by a signing run's program writing down what its input is.
#
# #1057's review, P4-1: and gpg is told of the terminal by name. A shell's startup sets `GPG_TTY` (GnuPG's manual
# says to), a git that signs with an OpenPGP key starts gpg, gpg names that terminal to the user's agent, and the
# agent's passphrase program opens it by its name, session or no session: a terminal pinentry asked there for the
# passphrase of a review's signed commit. How it slipped past: the same as above, no run signed, and the name is
# gpg's, on no list of git's. Held by a commit signed with a real gpg under the terminal, whose agent's passphrase
# program is a stand-in that writes down what the agent tells it: it is asked, and named no terminal.
NO_TERMINAL_IS_POSIX = pytest.mark.skipif(os.name == "nt", reason="a terminal a program opens by itself is POSIX's (/dev/tty); on Windows no program "
                                                                  "AppKata starts has a console (platform.start_programs_as_the_users)")
# a Python with a terminal of its own, as an AppKata started from a shell has the shell's: it runs three gits as
# gitsig runs them. One reaches an ssh address, and its ssh is a stand-in that writes down whether it could open the
# terminal; another is git's own question for an https address's user name and password (`git credential fill`,
# with no helper to answer it), and what it was answered is written down; the third signs a commit with an ssh key,
# and its signing program is a stand-in that writes down what its input is. Whatever shows on the terminal is kept,
# and a question there is answered, so that a git that asks one ends and its answer is seen. (Started apart from
# pytest: a process with threads doesn't fork a terminal's child.)
UNDER_A_TERMINAL = """
import os, pty, sys
src, mark, stand_in, seen, said, shown, repo, signer, reads, gnupg, key = sys.argv[1:12]
pid, terminal = pty.fork()
if pid == 0:
    try:
        os.environ["GPG_TTY"] = os.ttyname(0)        # as a shell's startup sets it, for gpg
        sys.path.insert(0, src)
        from appkata_core import gitsig
        waits = mark == "the user waits"
        gitsig.git(None, "ls-remote", "--", "ssh://git@example.org/jo/reviews.git", check=False, user_waits=waits,
                   env={"GIT_SSH_COMMAND": '"%s"' % stand_in, "GIT_SSH_VARIANT": "ssh", "SEEN": seen})
        answer = gitsig.git(None, "credential", "fill", input=b"protocol=https\\nhost=example.org\\n\\n", check=False, user_waits=waits,
                            env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        with open(said, "w", encoding="utf-8") as f:
            f.write(answer)
        gitsig.git(repo, "-c", "gpg.format=ssh", "-c", "gpg.ssh.program=" + signer, "-c", "user.signingkey=" + signer, "commit", "--allow-empty",
                   "-S", "-m", "signed", check=False, user_waits=waits, env={"READS": reads, **{"GIT_%s_%s" % (who, what): value
                   for who in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "Jo"), ("EMAIL", "jo@desk.coop"))}})
        if key:
            gitsig.git(repo, "-c", "user.signingkey=" + key, "commit", "--allow-empty", "-S", "-m", "signed with gpg", user_waits=waits,
                       env={"GNUPGHOME": gnupg, **{"GIT_%s_%s" % (who, what): value
                       for who in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "Jo"), ("EMAIL", "jo@desk.coop"))}})
    finally:
        os._exit(0)
on_it = b""
while True:
    try:
        more = os.read(terminal, 4096)
    except OSError:
        break
    if not more:
        break
    on_it += more
    if b": " in more:
        os.write(terminal, b"typed\\n")
os.waitpid(pid, 0)
with open(shown, "wb") as f:
    f.write(on_it)
"""


@NO_TERMINAL_IS_POSIX
def test_no_git_has_a_terminal_to_ask_on_and_where_the_user_waits_only_a_window_may_ask(tmp_path, monkeypatch, gnupg):
    import ast
    import sys
    from appkata_core import forges, platform
    stand_in = tmp_path / "ssh.sh"
    stand_in.write_text('#!/bin/sh\nif (exec 3<>/dev/tty) 2>/dev/null; then found="a terminal"; else found="no terminal"; fi\n'
                        'echo "$found, GIT_TERMINAL_PROMPT=${GIT_TERMINAL_PROMPT-unset}, SSH_ASKPASS=${SSH_ASKPASS-unset}" > "$SEEN"\nexit 1\n')
    stand_in.chmod(0o755)
    # the user's password program, a stand-in for its window: it writes down each thing it is asked, and answers
    window = tmp_path / "askpass.sh"
    window.write_text('#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$ASKED"\necho answered\n')
    window.chmod(0o755)
    # the program that signs with an ssh key (ssh-keygen's place): it writes down what it would read a passphrase from
    signer = tmp_path / "signs.sh"
    signer.write_text('#!/bin/sh\nif [ -t 0 ]; then found="a terminal"; else found="no terminal"; fi\n'
                      'echo "$found: $(readlink /proc/$$/fd/0)" > "$READS"\nexit 1\n')
    signer.chmod(0o755)
    signed = str(tmp_path / "signed")
    subprocess.run(["git", "init", "-q", "-b", "main", signed], check=True)
    # an OpenPGP key with a passphrase, in a home whose agent asks for it through a stand-in for the user's
    # passphrase program: it writes down what the agent tells it, the terminal's name among it, and answers
    key, told = "", tmp_path / "pinentry.log"                 # (the home is the test's `gnupg`, whose agent is stopped when it ends)
    if shutil.which("gpg") and shutil.which("gpg-connect-agent"):
        pinentry = tmp_path / "pinentry.sh"
        pinentry.write_text('#!/bin/sh\necho "OK ready"\nwhile IFS= read -r line; do\n  printf \'%s\\n\' "$line" >> "' + str(told) + '"\n'
                            '  case $line in\n    GETPIN*) echo "D the passphrase"; echo OK ;;\n    "GETINFO pid") echo "D $$"; echo OK ;;\n'
                            '    BYE*) echo OK; exit 0 ;;\n    *) echo OK ;;\n  esac\ndone\n')
        pinentry.chmod(0o755)
        os.makedirs(gnupg, mode=0o700)
        with open(os.path.join(gnupg, "gpg-agent.conf"), "w", encoding="utf-8") as f:
            f.write(f"pinentry-program {pinentry}\n")
        gpgs = {**{name: value for name, value in os.environ.items() if name != "GPG_TTY"}, "GNUPGHOME": gnupg}
        subprocess.run(["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", "the passphrase", "--quick-gen-key",
                        "Jo <jo@desk.coop>", "ed25519", "sign", "never"], env=gpgs, check=True, capture_output=True)
        key = next(line.split(":")[9] for line in subprocess.run(["gpg", "--batch", "--with-colons", "--list-keys"], env=gpgs, capture_output=True,
                                                                 text=True, check=True).stdout.splitlines() if line.startswith("fpr:"))
    src = os.path.dirname(os.path.dirname(inspect.getsourcefile(gitsig)))

    def run_of(mark, password_program):
        """The gits of UNDER_A_TERMINAL, marked so, for a user who has that password program or none: what ssh
        found, what git's own question was answered, what the password program was asked, what the terminal showed,
        what the signing program had to read, and what gpg's agent told its passphrase program."""
        at = tmp_path / f"{mark}, {'a' if password_program else 'no'} password program"
        at.mkdir()
        if key:                                  # the agent forgets the passphrase, so each run's commit asks for it
            subprocess.run(["gpg-connect-agent", "reloadagent", "/bye"], env=gpgs, check=True, capture_output=True)
            told.write_text("")
        users = {name: value for name, value in os.environ.items() if name not in platform.GIT_NEVER_ASKS}
        users.update({"ASKED": str(at / "asked")}, **({"SSH_ASKPASS": str(window)} if password_program else {}))
        ran = subprocess.run([sys.executable, "-B", "-c", UNDER_A_TERMINAL, src, mark, str(stand_in), *(str(at / name) for name in ("seen", "said", "shown")),
                              signed, str(signer), str(at / "reads"), gnupg, key], capture_output=True, text=True, timeout=120, env=users)
        assert ran.returncode == 0 and all((at / name).exists() for name in ("seen", "said", "shown", "reads")), (ran.stderr, os.listdir(at))
        asked = (at / "asked").read_text(encoding="utf-8").splitlines() if (at / "asked").exists() else []
        if key:                                  # the commit is signed: its passphrase was asked for, and of a program named no terminal
            agents = told.read_text(encoding="utf-8").splitlines()
            assert "GETPIN" in agents and gitsig.git(signed, "log", "-1", "--format=%s %G?", env={"GNUPGHOME": gnupg}).strip() == "signed with gpg G", agents
            assert [line for line in agents if "tty" in line and not line.startswith(("OPTION ttytype=", "GETINFO ttyinfo"))] == [], agents
        return ((at / "seen").read_text(encoding="utf-8").strip(), (at / "said").read_text(encoding="utf-8").split(), [q.split()[0] for q in asked],
                (at / "shown").read_bytes(), (at / "reads").read_text(encoding="utf-8").strip())
    # Where the user waits and has a password program, it is what is asked: by ssh, which is handed it and finds no
    # terminal, and by git, whose two questions it answers. (ssh was "a terminal" there: it asked on it.) And the
    # program that signs has nothing to read a passphrase from. (It had the terminal: "a terminal: /dev/pts/<n>".)
    nothing = "no terminal: /dev/null"
    assert run_of("the user waits", True) == (f"no terminal, GIT_TERMINAL_PROMPT=0, SSH_ASKPASS={window}",
                                              ["protocol=https", "host=example.org", "username=answered", "password=answered"], ["Username", "Password"], b"",
                                              nothing)
    # ...and with none, nothing is: git's question isn't put on the terminal, where it was answered by what was typed
    # there ("username=typed"), and ssh has neither a terminal nor a program
    assert run_of("the user waits", False) == ("no terminal, GIT_TERMINAL_PROMPT=0, SSH_ASKPASS=unset", [], [], b"", nothing)
    # In every other run nothing asks, whatever the user has: the program is none, and so is the terminal
    for password_program in (True, False):
        assert run_of("nobody waits", password_program) == ("no terminal, GIT_TERMINAL_PROMPT=0, SSH_ASKPASS=", [], [], b"", nothing)
    # no git is given the name that tells gpg of a terminal, whoever waits, whatever else the user's environment
    # holds; on Windows a name is the same in any case
    for waits in (False, True):
        given = platform.git_env(env={"GPG_TTY": "/dev/pts/3", "TERM": "xterm", "DISPLAY": ":0", "GNUPGHOME": "/home/jo/keys"}, user_waits=waits)
        assert "GPG_TTY" not in given and (given["TERM"], given["DISPLAY"], given["GNUPGHOME"]) == ("xterm", ":0", "/home/jo/keys")
    assert platform.GPGS_TERMINAL == {"GPG_TTY"} and platform.git_env(env={"Gpg_Tty": "x"}) == {**platform.GIT_NEVER_ASKS, "Gpg_Tty": "x"}
    monkeypatch.setattr(platform, "OS", "windows")
    assert platform.git_env(env={"Gpg_Tty": "x", "Path": "p"}) == {**platform.GIT_NEVER_ASKS, "Path": "p"}
    monkeypatch.undo()
    # the rule, as each start is given it: a session of its own whoever waits, with what AppKata gives it to read or
    # nothing (the one thing a start may say, and no mark of who waits); on Windows only that, where the program has
    # no console to begin with
    nothing_to_read = {"stdin": subprocess.DEVNULL}
    assert platform.git_session() == {"start_new_session": True, **nothing_to_read} == platform.git_session(None)
    assert platform.git_session(b"") == {"start_new_session": True, "input": b""} and platform.git_session(b"read") == {"start_new_session": True, "input": b"read"}
    assert list(inspect.signature(platform.git_session).parameters) == ["input"]
    monkeypatch.setattr(platform, "OS", "windows")
    assert platform.git_session() == nothing_to_read and platform.git_session(b"read") == {"input": b"read"}
    monkeypatch.undo()
    # every run: each git has a session of its own, the one that is marked too, which alone may ask (a window),
    # whichever function starts it, and reads what it is given or nothing, never what AppKata itself would
    started, real = [], subprocess.run

    def run(cmd, *args, **kw):
        if cmd[0] == "git":
            assert (kw.get("stdin") == subprocess.DEVNULL) != ("input" in kw) and kw.get("input", b"") is not None, (cmd, kw)
            started.append((cmd, kw.get("start_new_session", False), {name: kw["env"].get(name) for name in platform.GIT_NEVER_ASKS} == platform.GIT_NEVER_ASKS))
        return real(cmd, *args, **kw)
    repo = str(tmp_path / "repo")
    real(["git", "init", "-q", "-b", "main", repo], check=True)
    write(repo, TABLE + row("Xz", 5))
    first = devtools.commit(repo, "first", ssh_seed=A)
    monkeypatch.setattr(subprocess, "run", run)
    gitsig.git(repo, "status", "--short")
    gitsig.git(repo, "status", "--short", user_waits=True)
    import hashlib
    assert gitsig.git(repo, "hash-object", "--stdin", input=b"read\n").strip() == hashlib.sha1(b"blob 5\0read\n").hexdigest()       # what it is given, it reads
    assert gitsig.is_ancestor(repo, first, first) and gitsig.check_commit(repo, first).status == "good" and gitsig.signatures(repo, [first])
    assert forges._git_out(["-C", repo, "rev-parse", "HEAD"]).strip() == first
    how = [(alone, asks_nothing) for _, alone, asks_nothing in started]
    assert len(how) >= 6 and how[1] == (True, False) and set(how[:1] + how[2:]) == {(True, True)}, started
    assert {cmd[3] for cmd, _, _ in started} == {"status", "hash-object", "merge-base", "cat-file", "log", "rev-parse"}
    monkeypatch.setattr(subprocess, "run", real)
    # and every start of git in src: a list that begins "git" is in a function that calls git_session once for each,
    # as it calls git_env (the test of #1042's P1-255, above), and no start is given the session by a mark: all a
    # start says is what its git reads, and so no start gives a git its input any other way
    starts = {}
    for folder, _, files in os.walk(written.path("src")):
        for name in (n for n in files if n.endswith(".py")):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for function in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
                lists = [n for n in ast.walk(function) if isinstance(n, ast.List) and n.elts and isinstance(n.elts[0], ast.Constant) and n.elts[0].value == "git"]
                if lists:
                    calls = {of: [ast.unparse(n) for n in ast.walk(function) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == of]
                             for of in ("git_env", "git_session")}
                    starts[f"{name}:{function.name}"] = (len(lists), calls)
    assert {"gitsig.py:git", "gitsig.py:is_ancestor", "gitsig.py:check_commit", "gitsig.py:_check_gpg", "gitsig.py:signatures", "windows.py:git_gpg",
            "forges.py:_git_out"} == set(starts), sorted(starts)
    for where, (lists, calls) in starts.items():
        assert len(calls["git_session"]) == lists == len(calls["git_env"]), (where, calls)
        if where == "gitsig.py:git":
            assert calls["git_session"] == ["git_session(input)"], calls
        elif where == "gitsig.py:signatures":                    # the commits it asks about
            assert len(calls["git_session"]) == 1 and calls["git_session"][0].startswith("git_session(''.join(") and "=" not in calls["git_session"][0], calls
        else:
            assert calls["git_session"] == ["git_session()"] * lists, (where, calls)
    for folder, _, files in os.walk(written.path("src")):
        for name in (n for n in files if n.endswith(".py")):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                for call in (n for n in ast.walk(ast.parse(f.read())) if isinstance(n, ast.Call)):
                    if any(isinstance(arg, ast.keyword) and arg.arg is None and ast.unparse(arg.value).startswith("git_session(") for arg in call.keywords):
                        assert not [arg.arg for arg in call.keywords if arg.arg in ("input", "stdin")], (name, ast.unparse(call))
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("every git is started with no terminal (a session of its own; on Windows no program AppKata starts has a console), so what ssh "
            "asks there by itself (a key's passphrase, a password, whether to trust a host it hasn't seen) finds none.") in said
    assert ("And a git reads only what AppKata gives it, never AppKata's own input, which is that terminal where AppKata was started from "
            "a shell: the program that signs a commit with an ssh key would read the key's passphrase there.") in said
    assert ("Nor is gpg named a terminal (a git is given no `GPG_TTY`): the passphrase of a key that signs a commit is asked by the passphrase "
            "program of the user's gpg-agent, a window on a desktop, and a program that asks on a terminal (pinentry-curses, pinentry-tty) has "
            "none to ask on, so the signing fails with gpg's own reason.") in said


# #1057's review, P4-2: R1.3 said ssh turns to the user's password program where it has no terminal, with no
# condition, and OpenSSH starts that program only where the session has a display it reads, or the user's
# `SSH_ASKPASS_REQUIRE` says to. How it slipped past: the test above stands in for ssh, which can't hold OpenSSH's
# own rule. The class is a requirement that says what another program does, from memory: so this asks the real
# one, started as every git's ssh is (platform.git_session), for a key's passphrase no agent holds.
#
# The owner's decision of Dec 30 (the walk thru's item 15): R1.3 then stated OpenSSH's condition, which left a
# Wayland session without `DISPLAY` no question on Ubuntu 24.04's OpenSSH 9.6, where a window could have asked. A
# run the user waits for now tells ssh to use the program whatever the session (`SSH_ASKPASS_REQUIRE=force`), and
# the same real ssh-keygen holds it: asked in every session as AppKata's run has it, and by OpenSSH's own rule
# again once that one name is taken back out, which is the fault put back.
@NO_TERMINAL_IS_POSIX
def test_a_run_the_user_waits_for_has_ssh_turn_to_the_password_program_whatever_the_session(tmp_path):
    from appkata_core import platform
    assert shutil.which("ssh-keygen"), "OpenSSH's ssh-keygen, which git signs and checks ssh signatures with"
    key, window, at = tmp_path / "key", tmp_path / "askpass.sh", tmp_path / "asked"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "the passphrase", "-f", str(key)], check=True, capture_output=True)
    window.write_text('#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$ASKED"\necho "the passphrase"\n')
    window.chmod(0o755)
    users = {name: value for name, value in os.environ.items() if name not in ("DISPLAY", "WAYLAND_DISPLAY", "SSH_ASKPASS_REQUIRE", "SSH_AUTH_SOCK")}

    def asked(left_to_itself=False, **session):
        """Whether ssh-keygen, which asks for a passphrase as ssh does, read the key, and whether it asked the program:
        in a run the user waits for, as AppKata gives it its environment, or with ssh left to its own rule."""
        at.unlink(missing_ok=True)
        given = platform.git_env({"SSH_ASKPASS": str(window), "ASKED": str(at)}, env={**users, **session}, user_waits=True)
        if left_to_itself:
            assert given.pop("SSH_ASKPASS_REQUIRE") == "force"
        ran = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True, timeout=60, env=given, **platform.git_session())
        return ran.returncode == 0, at.exists()
    # as AppKata runs it: the program is asked whatever the session, a Wayland one without DISPLAY and one with no display too
    assert asked() == asked(DISPLAY=":0") == asked(WAYLAND_DISPLAY="wayland-0") == (True, True)
    # the user's own word stays: against the program, or for it only where there is a display
    assert asked(DISPLAY=":0", SSH_ASKPASS_REQUIRE="never") == (False, False) and asked(SSH_ASKPASS_REQUIRE="prefer") == (False, False)
    assert asked(SSH_ASKPASS_REQUIRE="force") == asked(DISPLAY=":0", SSH_ASKPASS_REQUIRE="prefer") == (True, True)
    # OpenSSH's own rule, which R1.3 states and the run no longer leaves ssh to: no display, no program, and the question fails
    assert asked(left_to_itself=True) == (False, False) and asked(left_to_itself=True, DISPLAY=":0") == (True, True)
    assert asked(left_to_itself=True, WAYLAND_DISPLAY="wayland-0") in ((True, True), (False, False))     # by the OpenSSH: 9.9 takes it, 9.6 doesn't
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("the password program the user has set, which ssh turns to where it has no terminal. There AppKata tells ssh to use that program "
            "whatever the session (`SSH_ASKPASS_REQUIRE=force`): left to itself OpenSSH starts it only where the session has a display it "
            "reads (`DISPLAY` is set; OpenSSH 9.9 takes `WAYLAND_DISPLAY` alone too, and 9.6, Ubuntu 24.04's, doesn't), so a Wayland session "
            "without `DISPLAY` had no question. A user who has set `SSH_ASKPASS_REQUIRE` has said how ssh is to ask, and that stays as they "
            "have it. Where there is no program to start, ssh's question fails.") in said


# #1057's review, P1-5 (latent; found by both discovery runs). An address is read with the white space at its ends
# taken off (gitsig.locate), and an import checked it so and then stored, hashed and compared the entry's text as it
# was written: "https://…/reviews.git\n" in a file was a second Trust beside the same repository added by Add trust,
# with a clone of its own, and was shown, audited and exported with its line break. Add trust never met it: the
# backend takes the white space off the field's text before the preview and the row. How it slipped past: the
# import's tests wrote their addresses as one would type them. The class is "a value read one way and kept another",
# so the import keeps the address as it was read, in the three places it is used (whether the Trust is there
# already, its clone's folder, its row), and each white space Python takes off an end is written at one here.
@pytest.mark.parametrize("around", ["{}\n", "{}\u2028", " {}", "\t{}\r\n", "{}\x1f", "\u00a0{}\u3000"],
                         ids=["a line break after", "a line separator after", "a space before", "a tab before and a line's end after",
                              "a unit separator after", "blanks outside ASCII around"])
def test_an_imported_trusts_address_is_kept_as_it_was_read_without_the_white_space_at_its_ends(env, around):
    from appkata_core import transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    written = around.format(repo.url)
    assert written != repo.url and written.strip() == repo.url and gitsig.locate(written).clone_url == repo.url
    entry = {"url": written, "authorities": [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]}
    # imported by itself: the Trust of that address, as Add trust stores it, in the folder that address has
    out = transfer.apply(db, Http(), {"trusts": [entry]}, root)
    assert out["trusts"] == 1 and out["problems"] == [] and out["skipped"] == 0, out
    t = db.one("SELECT * FROM trusts")
    assert t["url"] == repo.url and os.path.isdir(sync.trust_dir(repo.url, root)) and not os.path.exists(sync.trust_dir(written, root))
    assert t["name"] == sync.trust_name(repo.url, "") and transfer.export(db, {})["trusts"][0]["url"] == repo.url
    assert synced(env, t["id"])["problem"] == ""
    # imported again, as written or as read: it is there already. It was added a second time
    for again in (written, repo.url):
        out = transfer.apply(db, Http(), {"trusts": [{**entry, "url": again}]}, root)
        assert (out["trusts"], out["skipped"], out["problems"]) == (0, 1, []) and len(db.all("SELECT 1 FROM trusts")) == 1, (again, out)
    # ...and beside the same Trust added by Add trust, whose address the backend strips
    db.x("DELETE FROM trusts")
    p = sync.preview_trust(Http(), repo.url)
    sync.add_trust(db, p, root)
    out = transfer.apply(db, Http(), {"trusts": [entry]}, root)
    assert (out["trusts"], out["skipped"], out["problems"]) == (0, 1, []) and [r["url"] for r in db.all("SELECT url FROM trusts")] == [repo.url], out
    # white space inside an address is a fault still, and what is taken off is only at its ends
    inside = repo.url.replace("/reviews", "/re views")
    assert transfer.apply(db, Http(), {"trusts": [{**entry, "url": inside}]}, root)["problems"][0].endswith(f"Trust address {address_words()[gitsig.NO_SPACE]}")


# #1057's review, P1-8 (latent; found while the second run's claims were checked). R1.3 lets a sign-in happen in a git
# the user started and waits for (Add trust's Check, a review's save, its push and its amend with signing), and
# those gits ended at the time set for a git that asks nothing: two minutes, three for the push. A sign-in that
# takes longer (a browser's, with a second factor; an askpass window left a moment) ended in "git clone timed out"
# with the window still open. How it slipped past: the mark decided what a run may ask and nothing asked how long
# an answer may take; one constant served both kinds of run. The class is "a limit set for a machine's answer,
# met by a person's", so the mark that lets a run ask also gives it a person's time, in the one function every
# marked run goes through, and its message says how long that was.
def test_a_git_the_user_waits_for_has_time_for_a_sign_in_and_says_how_long_it_waited(env, monkeypatch, tmp_path):
    import sys
    from appkata_core import platform, review
    assert (gitsig.GIT_TIMEOUT, gitsig.USER_WAITS_TIMEOUT) == (120, 600)
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    # each real run, by its mark: Add trust's Check, a Sync, a review's save with its push, the amend. A git that is
    # asked only about itself reaches no repository, here or far, and is kept apart (`itself`): `git --exec-path`,
    # which says where Git for Windows keeps its gpg (windows.git_gpg, asked where no gpg is on the PATH) and has a
    # time of its own. #1057's Windows VM run: it was counted among the gits that reach a repository, and this test
    # failed there alone with `{10, 120} == {120}`, since no run on Linux asks it. The class is "a rule about the
    # gits that reach a repository, asked of every git", so the rule is asked of those, by what each is told to do,
    # and the one that reaches none is held to its own below, on every system.
    given, itself, real, watched = [], [], subprocess.run, [True]

    def run(cmd, *args, **kw):
        if watched[0] and cmd[0] == "git":
            what = next((a for a in cmd if a in ("clone", "fetch", "commit", "push")), cmd[-1])
            (itself if cmd[1:] == ["--exec-path"] else given).append((what, kw["timeout"], "GCM_INTERACTIVE" not in kw["env"]))
        return real(cmd, *args, **kw)
    for name in platform.GIT_NEVER_ASKS:                 # (the user's own are none, so a run that may ask is one without them)
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    p = sync.preview_trust(Http(), repo.url)
    assert not p.error and {(what, limit) for what, limit, waits in given if waits} == {("clone", 600)}, given
    assert len(given) > 3 and {limit for _, limit, waits in given if not waits} == {120}
    del given[:]
    tid = sync.add_trust(db, p, root)
    sync.sync_trust(db, Http(), tid, root)
    assert any(what == "fetch" for what, _, _ in given) and {(limit, waits) for _, limit, waits in given} <= {(120, False), (gitsig.GPG_TIMEOUT, False)}, given
    watched[0] = False
    mine, origin = str(tmp_path / "mine"), str(tmp_path / "origin.git")
    for args in (["init", "-q", "--bare", "-b", "main", origin], ["init", "-q", "-b", "main", mine], ["-C", mine, "remote", "add", "origin", origin],
                 ["-C", mine, "config", "user.name", "Me"], ["-C", mine, "config", "user.email", "me@example.org"],
                 ["-C", mine, "config", "commit.gpgsign", "false"]):
        real(["git", *args], check=True, capture_output=True)
    watched[0] = True
    del given[:]
    real_git = gitsig.git
    # (as git says of a signed commit: this one isn't, and what is watched is the push that allows, and the amend without its -S)
    monkeypatch.setattr(gitsig, "git", lambda top, *args, **kw: "G\n" if args[:2] == ("log", "-1") else real_git(top, *(a for a in args if a != "-S"), **kw))
    res = review.save(os.path.join(mine, "AppKata.md"), "Xz", "https://github.com/tukaani-project/xz", [], 5, 4, "", commit=True, push=True)
    assert res.committed and res.pushed and review.amend_signed(os.path.join(mine, "AppKata.md")).committed
    assert [(what, limit) for what, limit, waits in given if waits] == [("commit", 600), ("push", 600), ("commit", 600)], given
    assert {limit for _, limit, waits in given if not waits} == {120}
    # ...and the git that reaches no repository, asked here as well so that every system's run has one: it has a time
    # of its own, no longer than theirs, and it asks nothing. No other git is let past the rule above.
    from appkata_core import windows
    assert windows.IS_WINDOWS == (os.name == "nt")       # (read once, as the module loads: no earlier test's stand-in for the system is left in it)
    windows.git_gpg()
    assert itself and all(0 < limit <= 120 and not waits for _, limit, waits in itself), itself
    monkeypatch.setattr(gitsig, "git", real_git)
    monkeypatch.setattr(subprocess, "run", real)
    # a real run that outlasts the time of a git that asks nothing: an ssh that takes three seconds to give up, as a
    # person takes time to answer, with that time set to one second. Unmarked, the git is ended; marked, it is waited
    # for. (The stand-in's sleep is the answer that is slow in coming: what is checked is that no deadline cuts it.)
    monkeypatch.setattr(gitsig, "GIT_TIMEOUT", 1)
    monkeypatch.setattr(gitsig, "USER_WAITS_TIMEOUT", 120)
    stand_in = tmp_path / "slow_ssh.py"
    stand_in.write_text("import sys, time\ntime.sleep(3)\nsys.stderr.write('Permission denied (publickey).\\n')\nsys.exit(255)\n")
    slow = {"GIT_SSH_COMMAND": f'"{sys.executable}" "{stand_in}"'.replace("\\", "/"), "GIT_SSH_VARIANT": "ssh"}
    with pytest.raises(gitsig.GitError, match="^git ls-remote timed out$"):
        gitsig.git(None, "ls-remote", "--", "ssh://git@example.org/jo/reviews.git", env=slow)
    with pytest.raises(gitsig.GitError) as answered:
        gitsig.git(None, "ls-remote", "--", "ssh://git@example.org/jo/reviews.git", env=slow, user_waits=True)
    assert "timed out" not in str(answered.value), answered.value         # git's own line about a repository it couldn't read
    # ...and one that outlasts a person's time too says how long that was, wherever it is shown
    monkeypatch.setattr(gitsig, "USER_WAITS_TIMEOUT", 600)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw["timeout"])) if cmd[1] == "clone" else real(cmd, **kw))
    assert sync.preview_trust(Http(), repo.url).error == "git clone timed out after 10 minutes"
    with pytest.raises(gitsig.GitError, match="^git clone timed out$"):
        gitsig.fetch(gitsig.locate(repo.url), str(tmp_path / "unmarked" / "repo"))
    # a time a call names is that call's, marked or not
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw["timeout"])))
    for mark, said in ((False, "git status timed out"), (True, "git status timed out after 3 minutes")):
        with pytest.raises(gitsig.GitError) as e:
            gitsig.git(None, "status", timeout=180, user_waits=mark)
        assert str(e.value) == said
    monkeypatch.setattr(subprocess, "run", real)
    assert "timeout=" not in inspect.getsource(review)                   # no marked run names a shorter one
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("A git the user waits for has ten minutes to end, time for a sign-in, where one that asks nothing has two, and one that isn't "
            "done by then says how long it waited.") in said


# #1042's Windows VM run, item 5 (Dec 30; CR1 #1058 lists the tests; fixed in #1057). A Trust's clone was removed with
# `shutil.rmtree(..., ignore_errors=True)`, and git writes every object of a repository read-only. On Windows that
# attribute stops a file's removal, so the plain removal took the clone's other files and left its objects, with no
# error; the new clone was then moved to the Trust's folder, which was still there, and so into it (`<folder>\repo`):
# the Trust's gits read the half-removed old one ("not a git repository"), a Trust added, removed and added again
# had the old clone under the new name, and the next one ended in "Destination path '…\repo' already exists". The
# same left each failed import's clone behind, and each clone a forge's file list is read from. How it slipped
# past: no CI job runs on Windows, and on Linux a file's own mode stops nothing. The class is CR1.4-74's, "a tree
# removed as if every file in it could be", met again in a module that was never asked: so the rule that Windows
# needs is one function's now (platform.remove_tree), every clone is removed by it, and it is held here on a real
# clone with Windows' refusal as a stand-in (the attribute itself where this runs on Windows), and by a reading of
# the modules that remove one.
def refusing_what_is_read_only(m):
    """`os.unlink` and `os.rmdir` refuse what isn't writable, as Windows refuses a file or a folder that has the
    read-only attribute, and platform's own rule is Windows'. For the `with monkeypatch.context()` it is given."""
    import errno
    import stat
    from appkata_core import platform

    def refusing(real):
        def remove(path, *, dir_fd=None):
            mode = os.lstat(path, dir_fd=dir_fd).st_mode
            if not stat.S_ISLNK(mode) and not mode & stat.S_IWUSR:
                raise PermissionError(errno.EACCES, "Access is denied", str(path))
            return real(path, dir_fd=dir_fd)
        return remove
    m.setattr(os, "unlink", refusing(os.unlink))
    m.setattr(os, "rmdir", refusing(os.rmdir))
    m.setattr(platform, "OS", "windows")


def test_a_trusts_clone_is_removed_whole_though_git_writes_its_objects_read_only(env, monkeypatch, tmp_path):
    import stat
    from appkata_core import forges, install, platform, transfer
    repo, db, root = env
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "first", ssh_seed=A)
    entry = {"url": repo.url, "name": "Reviews", "authorities": [{"kind": "ssh", "fingerprint": SshKeys().fingerprint(0), "key": SshKeys().key(0)}]}
    assert transfer.apply(db, Http(), {"trusts": [entry]}, root)["trusts"] == 1
    clone = sync.trust_dir(repo.url, root)

    def files(folder):
        return sorted(os.path.relpath(os.path.join(at, name), folder) for at, _, names in os.walk(folder) for name in names)
    read_only = [name for name in files(clone) if not os.stat(os.path.join(clone, name)).st_mode & stat.S_IWUSR]
    assert read_only and all(name.startswith(os.path.join(".git", "objects")) for name in read_only), read_only      # git's objects
    copies = [str(tmp_path / "one"), str(tmp_path / "two")]
    for copy in copies:
        shutil.copytree(clone, copy)
        assert [name for name in files(copy) if not os.stat(os.path.join(copy, name)).st_mode & stat.S_IWUSR] == read_only
    with monkeypatch.context() as m:
        if os.name != "nt":
            refusing_what_is_read_only(m)
        # the plain removal, as it was: the objects stay, and nothing says so
        shutil.rmtree(copies[0], ignore_errors=True)
        assert files(copies[0]) == read_only
        # the rule: the whole of it goes, a tree half removed too, and one that isn't there raises nothing
        for copy in copies:
            platform.remove_tree(copy)
            assert not os.path.lexists(copy), files(copy)
        platform.remove_tree(copies[0])
    assert install._not_read_only is platform.not_read_only             # one rule for what is read-only, an app's files or a clone's
    # each time a Trust's clone is put in its place the one before it is gone: the Trust's folder is the clone, with
    # none inside it. (On Windows this is the fault itself; here it holds either way.)
    for _ in range(3):
        db.x("DELETE FROM trusts")
        assert transfer.apply(db, Http(), {"trusts": [entry]}, root)["trusts"] == 1
        assert os.path.isdir(os.path.join(clone, ".git")) and not os.path.lexists(os.path.join(clone, "repo")), os.listdir(clone)
    for _ in range(3):
        db.x("DELETE FROM trusts")
        tid = sync.add_trust(db, sync.preview_trust(Http(), repo.url), root)
        assert os.path.isdir(os.path.join(clone, ".git")) and not os.path.lexists(os.path.join(clone, "repo")), os.listdir(clone)
        assert synced(env, tid)["problem"] == ""
    # and every removal of a clone is the rule's: the modules that make one remove nothing by themselves
    for module in (sync, transfer, forges):
        source = inspect.getsource(module)
        assert "rmtree(" not in source and "remove_tree(" in source, module.__name__
    assert "remove_tree(tmp)" in inspect.getsource(gitsig.fetch)


# ---------------------------------------------------------------- the folder a Check makes (#1057's review, P2-1)
# Add trust's Check clones into a folder it makes in the temp place, and nothing removed that folder: no refusal,
# no error, and not the adding of the Trust, which moved the clone out and left the folder empty. Since the
# Check's clone is whole (P1-2), a refused Trust left its repository's history in the temp place, which on
# Windows nothing empties. How it slipped past: every test read the preview and none read the temp place, which
# was the system's for every test, so what a Check left there showed in no run: the tests themselves left a
# folder for each Check they didn't add. The class is "a folder made in the temp place with no owner": so each
# test's temp place is its own (conftest.own_temp), each way a Check ends is taken here, and what the temp place
# holds after it is read. What the backend does with a preview it holds is asked in tests/test_backend.py.
def checks_left():
    """The folders of Add trust's Checks in this test's temp place."""
    return sorted(name for name in os.listdir(tempfile.tempdir) if name.startswith("appkata-trust-"))


def test_a_check_keeps_its_folder_only_for_a_trust_that_can_be_added_and_the_adding_removes_it(env, serve, monkeypatch, tmp_path):
    import conftest
    from appkata_core import trustfile
    repo, db, root = env
    in_the_systems = conftest.checks_left()
    assert tempfile.gettempdir() == tempfile.tempdir == str(tmp_path) + ".temp" != conftest.SYSTEM_TEMP and checks_left() == []
    # an address no Trust can have: no folder is made for it
    assert sync.preview_trust(Http(), "file:///srv/reviews.git").faults and checks_left() == []
    # a repository that isn't there: the clone fails
    p = sync.preview_trust(Http(), serve(str(tmp_path / "none")).url)
    assert p.error and checks_left() == [] and (p.repo_dir, p.temp_dir) == ("", ""), (p.error, checks_left())
    # a Trust that is refused: its clone was made whole, and all of it goes
    write(repo, TABLE + row("Xz", 5))
    devtools.commit(repo, "unsigned")
    p = sync.preview_trust(Http(), repo.url)
    assert "isn't signed" in p.error and checks_left() == [] and (p.repo_dir, p.temp_dir) == ("", ""), (p.error, checks_left())
    # anything raised once the clone is there, an error and what is no error (a Cancelled, the interpreter's end)
    write(repo, TABLE + row("Xz", 4))
    devtools.commit(repo, "signed", ssh_seed=A)
    for raised in (RuntimeError("something nobody expected"), KeyboardInterrupt()):
        with monkeypatch.context() as m:
            def parse(text, raised=raised):
                assert checks_left()                    # (the clone is there by now)
                raise raised
            m.setattr(trustfile, "parse", parse)
            if isinstance(raised, Exception):
                assert sync.preview_trust(Http(), repo.url).error == "This Trust couldn't be read: something nobody expected."
            else:
                with pytest.raises(KeyboardInterrupt):
                    sync.preview_trust(Http(), repo.url)
        assert checks_left() == [], raised
    # a Trust that can be added: the folder is the preview's, with the clone in it
    p, other = sync.preview_trust(Http(), repo.url), sync.preview_trust(Http(), repo.url)
    assert not p.error and not other.error and checks_left() == sorted(os.path.basename(x.temp_dir) for x in (p, other))
    assert os.path.dirname(p.temp_dir) == tempfile.tempdir and os.listdir(p.temp_dir) == ["repo"] and p.repo_dir == os.path.join(p.temp_dir, "repo")
    assert os.path.isdir(os.path.join(p.repo_dir, ".git", "objects"))
    # ...until it is dropped, with git's read-only objects where Windows refuses them (platform.remove_tree)
    with monkeypatch.context() as m:
        if os.name != "nt":
            refusing_what_is_read_only(m)
        sync.drop_preview(other)
        assert checks_left() == [os.path.basename(p.temp_dir)] and (other.repo_dir, other.temp_dir) == ("", "")
        sync.drop_preview(other)                        # dropped already, and one with an error, and none: nothing to remove
        sync.drop_preview(sync.Preview(repo.url, "", "", "", "", error="refused"))
        sync.drop_preview(None)
    assert checks_left() == [os.path.basename(p.temp_dir)]
    # ...or added: the clone is the Trust's, and nothing of the Check stays
    tid = sync.add_trust(db, p, root)
    assert checks_left() == [] and (p.repo_dir, p.temp_dir) == ("", "")
    assert os.path.isdir(os.path.join(sync.trust_dir(repo.url, root), ".git")) and synced(env, tid)["problem"] == ""
    # ...or not added after all, the clone still in it: the preview is used up either way
    db.x("DELETE FROM trusts")
    p = sync.preview_trust(Http(), repo.url)
    with monkeypatch.context() as m:
        def move(src, dst):
            raise OSError(28, "No space left on device")
        m.setattr(shutil, "move", move)
        with pytest.raises(OSError):
            sync.add_trust(db, p, root)
    assert checks_left() == [] and not db.all("SELECT * FROM trusts")
    # and the system's temp place has gained none (conftest asks the same of the whole run)
    assert not conftest.checks_left() - in_the_systems
