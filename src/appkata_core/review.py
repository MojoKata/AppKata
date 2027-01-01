"""Writing a review to the user's AppKata.md, optionally committing and pushing it (R8)."""

from __future__ import annotations

import contextlib
import errno
import functools
import logging
import os
import secrets
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass

from . import gitsig, trustfile, wording

log = logging.getLogger("appkata.review")

# (Amend with signing asked of a review file that is in no git repository: nothing is signed)
NOT_SIGNED_NO_REPOSITORY = "review-commit-not-signed-no-repository"
# (a save of a review into a file that is there and can't be read: nothing is written over it)
NOT_SAVED_UNREADABLE = "review-not-saved-unreadable"
# (a save that ended in an error nothing else names: the thread's answer, whatever went wrong)
NOT_SAVED = "review-not-saved"
# (a save of a review whose text has a line the file would read as a heading of its structure, trustfile.ReviewText:
# a first-level heading, or one of the app's own headings; nothing is written)
NOT_SAVED_HEADING = "review-not-saved-heading"
NOT_SAVED_OWN_HEADING = "review-not-saved-own-heading"
# (a save's commit step, or a moved review's, in a repository where a merge, cherry-pick, revert or rebase is in
# progress: the file is written, and nothing is staged or committed)
NOT_COMMITTED_IN_PROGRESS = "review-not-committed-in-progress"


# The review file's writes and the git runs on its repository each go one after another, whichever threads ask:
# a review's save, Update URL's move of one and its commit, and Amend with signing (pass 3 of #1096's review,
# P3-4). Nothing ordered them: the move's commit runs on a thread of its own, and `git commit` holds the index's
# lock for its whole run, signing and its passphrase prompt included, so a save beside it failed its `git add`
# with git's lock advice ("remove the file manually to continue"), and in the other order one commit took the
# other's text. Two locks, since a write is short and a git run may wait ten minutes on the user: the move's
# write, which is on the window's thread, waits on no git run. A save that commits holds `_GIT` from before its
# write to the end of its commit, so its review is written only when its commit can follow at once, and no
# commit step that ran meanwhile took its text. (`_GIT` is taken before `_FILE`, never after.)
#
# And a commit step commits the text it staged, never what the file holds by the time `git commit` reads it: a
# save keeps `_FILE` from its write to the end of its `git add` (short, and no wait on the user), so the text
# staged is the save's own, and the commit is made of that staged text (:func:`_commit`). The save's commit was
# `git commit -- <file>`, which reads the file again: Update URL's write, which takes `_FILE` alone, could land
# between the save's write and that read, so "Review <Other>" took the moved row, and the move's own commit
# step then found nothing to commit, made no commit and no Audit entry, and said nothing (pass 4, P4-20).
_FILE = threading.RLock()       # a read, change and write of the file is one step (:func:`change`), and a save's `git add` with it
_GIT = threading.RLock()        # one commit step or amend on the file's repository at a time (:func:`_one_at_a_time`)


# The review file is named to git as the one file it is, never as a pattern (`GIT_LITERAL_PATHSPECS`, git(1)): a
# path after `--` is a pathspec, in which `[1]`, `*` and `?` match other files and `:(...)` is git's own syntax.
# With the review file `Reviews[1].md` beside a tracked `Reviews1.md`, both changed, "Review <App>" held the
# text of `Reviews1.md` under the review file's name, and the review was in no commit: the step read the staged
# entry by the pattern and took the first it was given (pass 5 of #1096's review, P5-25).
_THE_FILE = {"GIT_LITERAL_PATHSPECS": "1"}


def _staged(top: str, rel: str) -> tuple[str, str]:
    """(mode, blob) of the review file as it is staged: of the one entry of that path, and a GitError where the
    index has none or more (an unmerged file has three)."""
    name = rel.replace(os.sep, "/")
    entries = [e.split("\t", 1) for e in gitsig.git(top, "ls-files", "--stage", "-z", "--", rel, env=_THE_FILE).split("\0") if e]
    found = [e[0].split() for e in entries if len(e) == 2 and e[1] == name]
    if len(found) != 1 or len(found[0]) != 3 or found[0][2] != "0":
        raise gitsig.GitError(f"{name} isn't staged as one file")
    return found[0][0], found[0][1]


def _one_at_a_time(step):
    """A git step on the review file's repository, which waits for the one that runs (`_GIT`)."""
    @functools.wraps(step)
    def in_turn(*args, **kwargs):
        with _GIT:
            return step(*args, **kwargs)
    return in_turn


@dataclass
class RepoState:
    in_repo: bool = False
    top: str = ""
    remote: str = ""          # origin URL
    branch: str = ""
    signs: bool = False       # commit.gpgsign is on
    format: str = "openpgp"
    key: str = ""


def repo_state(path: str) -> RepoState:
    """The git repository the review file is in, and what a save needs to know of it (R8.3): the one rule for
    which repository that is, for the dialog's state, a save's commit, Update URL's and Amend with signing.

    It is the repository of the file the path names, through a link (`~/AppKata.md` to the file in the user's
    reviews repository), which is the file a save writes (:func:`write`). The commit step alone followed the
    link: with a home that is itself a git repository, the dialog showed the home's state, the save's commit
    went to the reviews repository, and Amend with signing rewrote the home's last commit, with whatever was
    staged there (pass 3 of #1096's review, P3-2)."""
    d = os.path.dirname(os.path.realpath(path))
    if not os.path.isdir(d):
        return RepoState()
    top = gitsig.git(d, "rev-parse", "--show-toplevel", check=False).strip()
    if not top:
        return RepoState()
    cfg = lambda k: gitsig.git(top, "config", "--get", k, check=False).strip()
    return RepoState(True, top, gitsig.git(top, "remote", "get-url", "origin", check=False).strip(),
                     gitsig.git(top, "branch", "--show-current", check=False).strip(),
                     cfg("commit.gpgsign").lower() == "true", cfg("gpg.format") or "openpgp", cfg("user.signingkey"))


class Unreadable(OSError):
    """The review file is there and can't be read: the account may not read it, or it isn't UTF-8 text. Its
    `strerror` is the cause, in words for a message. Nothing is written over such a file (:func:`read`)."""


def read(path: str) -> str:
    """The review file's text as it is on the disk, its line endings as they are: what :func:`write` is given
    back, changed only where a review was (R8.5). "" for a file that isn't there (a link that leads nowhere
    too), and for that alone: a file that is there and can't be read is an :class:`Unreadable`.

    Any OSError was read as "", so a file the account may write but not read (mode 0200) was taken for an empty
    one, and a save wrote a file holding the new review alone over every other review in it; and a file that
    isn't UTF-8 (an editor's ANSI or UTF-16 save) raised a `UnicodeDecodeError` no caller expected, which ended
    the save's thread with no answer (pass 3 of #1096's review, P3-13)."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError as e:
        raise Unreadable(errno.EILSEQ, "it isn't UTF-8 text", path) from e
    except OSError as e:
        raise Unreadable(e.errno or errno.EIO, e.strerror or type(e).__name__, path) from e


def write(path: str, text: str) -> None:
    """Write the review file: the one writer, of a review's save and of Update URL's move of a review (R8.5,
    R2.10.1). The file the path names is written, whole or not at all:

    - Through a link: a review file that is a link (`~/AppKata.md` to the file in the user's reviews repository)
      stays one, and the file it leads to is the one written.
    - With the mode it had: a file kept from other accounts (0600) is not made readable by them.
    - Never one the user made read-only, which is a file that can't be written (a PermissionError), though its
      folder would let another be put in its place.
    - By a temporary file of its own name in the same folder, removed on any failure, then put in its place.
    - A file that isn't there yet is made with the mode any new file has, by the system's own rule (the
      account's umask), which is never read or set here: it is the whole process's, and setting it to 0 to read
      it made whatever another thread created in that moment (a Sync's, an install's) writable by every account
      (pass 3 of #1096's review, P3-9).

    It was `<path>.tmp` written and then renamed over the path, in two copies (review.save, sync.move_own_review):
    a link became a plain file while the file it led to, the one the user publishes, kept the old text; the mode
    became the umask's; a failed rename left `AppKata.md.tmp` beside the file; and a read-only file was written
    over. The move brought all of it to a click of Update URL, with no save pressed (pass 2 of #1096's review,
    P2-14, and its question 5)."""
    real = os.path.realpath(path)
    folder = os.path.dirname(real)
    os.makedirs(folder, exist_ok=True)
    there = os.path.exists(real)
    if there and not os.access(real, os.W_OK):
        raise PermissionError(errno.EACCES, "the file is read-only", real)
    fd, tmp = _temporary(folder, os.path.basename(real), new=not there)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:       # the line endings the text has, on Windows too
            f.write(text)
        if there:
            shutil.copymode(real, tmp)
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def change(path: str, how: Callable[[str], str | None]) -> str | None:
    """Read the review file, and write what `how` makes of its text, as one step no other change of the file
    comes between: a save's (:func:`save`) and Update URL's move of a review (sync.move_own_review). The text
    it had where it was written; None, and nothing written, where `how` gives None."""
    with _FILE:
        was = read(path)
        text = how(was)
        if text is None:
            return None
        write(path, text)
        return was


def _temporary(folder: str, name: str, new: bool) -> tuple[int, str]:
    """(an open file, its path): the temporary file :func:`write` writes, `<name>.<random>.tmp` in the folder. For
    a file that is there, one kept to this account until it is given that file's mode (`tempfile.mkstemp`'s
    0600). For a `new` file, one made as any new file is: asked for with 0666, of which the system keeps what
    the account's umask lets it."""
    if not new:
        return tempfile.mkstemp(dir=folder, prefix=name + ".", suffix=".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(100):
        tmp = os.path.join(folder, f"{name}.{secrets.token_hex(4)}.tmp")
        try:
            return os.open(tmp, flags, 0o666), tmp
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no temporary file could be made", folder)


def current(path: str, app: str, url: str) -> dict:
    """The user's existing review of an app (R8.6)."""
    tf = trustfile.parse(read(path))
    row = next((r for r in tf.rows if r.url == url or r.app.lower() == app.lower()), None)
    if not row:
        return {"exists": False, "tags": [], "trust": None, "rating": None, "section": "", "settings": {}, "full": {},
                "versions": []}
    full = tf.settings.get(row.app, {})
    return {"exists": True, "tags": row.tags, "trust": row.trust, "rating": row.rating, "section": tf.sections.get(row.app, ""),
            "settings": {k: v for k, v in full.items() if not k.startswith("_")}, "full": full,
            "versions": full.get("_versions") or []}


@dataclass
class SaveResult:
    saved: bool
    committed: str = ""       # commit id
    # whether that commit carries a signature; None where that couldn't be read (`why` is then "signature"), which
    # is not known, and never recorded or shown as "not signed" (pass 5 of #1096's review, P5-15)
    signed: bool | None = False
    pushed: bool = False
    error: str = ""           # what went wrong, in the review dialog's words
    # ...and which step it was, for a caller with words of its own (Update URL's move): "repository" (the file is
    # in none), "in-progress" (a merge or the like is, in its repository: not committed), "commit", "unsigned"
    # (committed, and not pushed for that), "signature" (committed, its signature not read) or "push"; with git's
    # own answer
    why: str = ""
    cause: str = ""


def save(path: str, app: str, source: str, tags: list[str], trust: int | None, rating: int | None, section: str,
         commit: bool = False, push: bool = False, settings: dict | None = None, version: str = "",
         details: list | None = None, dates: dict | None = None) -> SaveResult:
    """Save the app review, or with `version` that version review (R8.5); with commit,
    commit only AppKata.md; push only if that commit is signed."""
    written = lambda: change(path, lambda was: trustfile.set_review(was, app, source, tags, trust, rating, section, settings,
                                                                    version, details, dates))
    if not commit:
        written()
        return SaveResult(True)
    with _GIT:                      # its write and its commit are one step among the git runs (see `_GIT`)
        with _FILE:                 # ...and what is staged is what it wrote (see `_FILE`)
            written()
            staged = _stage(path)
        return _commit(staged, f"Review {app} {version}" if version else f"Review {app}", push)


@_one_at_a_time
def commit_file(path: str, message: str, push: bool = False) -> SaveResult:
    """The commit step of a written review file (R8.5, items 2 to 4): commit only that file, with `message`, and
    push only if that commit is signed and `push` is asked. The one step (:func:`_stage`, :func:`_commit`), for a
    review's save and for a review that Update URL moved (sync.move_own_review; the walk thru of Dec 31, item
    18). The file is the one the path names, through a link (:func:`write`). One such step runs at a time, and no
    Amend with signing beside it (`_GIT`): the file is committed as it is when the step's turn comes."""
    with _FILE:
        staged = _stage(path)
    return _commit(staged, message, push)


def _stage(path: str) -> tuple[SaveResult, str, str]:
    """Stage the review file as it is now (`git add`): (the step's answer so far, its repository, the file's path
    in it). The answer has an error where the step ends here (no repository, a git run that failed), and `why`
    "nothing" where the file is as its last commit has it."""
    res = SaveResult(True)
    try:                            # (git not installed, or a run of it out of time: no answer, and no state)
        st = repo_state(path)
    except gitsig.GitError as e:
        res.error, res.why, res.cause = f"Commit failed: {e}", "commit", str(e)
        return res, "", ""
    if not st.in_repo:
        res.error, res.why, res.cause = "The file isn't in a git repository, so it wasn't committed.", "repository", "it is in no git repository"
        return res, "", ""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(st.top))
    try:
        doing = _in_progress(st.top)
        if doing:
            res.why, res.cause = "in-progress", f"{doing} is in progress in {st.top}"
            res.error = wording.say(NOT_COMMITTED_IN_PROGRESS, what=doing, repository=st.top)
            return res, st.top, rel
        gitsig.git(st.top, "add", "--", rel, env=_THE_FILE)
        if not gitsig.git(st.top, "diff", "--cached", "--name-only", "--", rel, env=_THE_FILE).strip():
            res.why = "nothing"                            # nothing changed
    except gitsig.GitError as e:
        res.error, res.why, res.cause = f"Commit failed: {e}", "commit", str(e)
    return res, st.top, rel


# What a repository is in the middle of, by the file or folder git keeps while it is (gitrepository-layout(5));
# `rebase-apply` is `git am`'s too, which is a rebase's kind of step
_IN_PROGRESS = (("MERGE_HEAD", "a merge"), ("CHERRY_PICK_HEAD", "a cherry-pick"), ("REVERT_HEAD", "a revert"),
                ("rebase-merge", "a rebase"), ("rebase-apply", "a rebase"))


def _in_progress(top: str) -> str:
    """What the user has in progress in the repository that a commit would end or land inside ("a merge", "a
    cherry-pick", "a revert", "a rebase"), "" where nothing is. The commit step stages nothing and makes no
    commit there: the review stays written, and the step says why (R8.5).

    The step is a plain `git commit` from an index of its own, which git takes for the commit that ends a merge
    or a cherry-pick: "Review <App>" was then a merge commit with both parents and the last commit's files, the
    other side's changes dropped and counted as merged, `MERGE_HEAD` gone with the conflict still in the index,
    and with Auto-push it was pushed (pass 5 of #1096's review, P5-18). `git commit -- <file>`, which the step
    was before, git refused there itself, but not in a rebase stopped on a conflict, where the review's commit
    went into the branch being rebased (P5-19). And the step's `git add` would mark a conflict in the review
    file itself as resolved, so this is asked before it."""
    paths = gitsig.git(top, "rev-parse", *(arg for name, _ in _IN_PROGRESS for arg in ("--git-path", name))).splitlines()
    return next((what for path, (_, what) in zip(paths, _IN_PROGRESS, strict=True) if os.path.exists(os.path.join(top, path))), "")


@_one_at_a_time
def _commit(staged: tuple[SaveResult, str, str], message: str, push: bool = False) -> SaveResult:
    """Commit what :func:`_stage` staged of the review file, and nothing else: not what else the user has staged
    in that repository, and not what the file holds by now (another write of it may have come since). The
    commit is made from an index of its own, the last commit's files with the staged text of this one file, as
    `git commit -- <file>` makes one from the file itself."""
    res, top, rel = staged
    if res.error or res.why == "nothing":
        return res
    try:
        doing = _in_progress(top)         # (asked again: the step may have waited its turn since the file was staged)
        if doing:
            res.why, res.cause = "in-progress", f"{doing} is in progress in {top}"
            res.error = wording.say(NOT_COMMITTED_IN_PROGRESS, what=doing, repository=top)
            return res
        mode, blob = _staged(top, rel)
        # The own index is made from the repository's, beside it (`--index-output` needs the same disk), so each
        # file's stat data comes along and `git commit`, which refreshes the index it commits from, reads no file
        # again. It was made of the last commit alone, with no stat data: every save's commit then read and
        # hashed every tracked file of the repository, each through its clean filter (git-lfs's), where `git
        # commit -- <file>` had read one (pass 5 of #1096's review, P5-24). An index git won't merge with the
        # last commit (an unmerged entry a `stash pop` left) is made the slow way, which is as right.
        beside = os.path.dirname(os.path.join(top, gitsig.git(top, "rev-parse", "--git-path", "index").strip()))
        with tempfile.TemporaryDirectory(prefix="appkata-index-", dir=beside) as folder:
            its = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
            if gitsig.git(top, "rev-parse", "--verify", "--quiet", "HEAD", check=False).strip():      # (none in a new repository)
                try:
                    gitsig.git(top, "read-tree", "-m", "-i", "--index-output=" + its["GIT_INDEX_FILE"], "HEAD")
                except gitsig.GitError:
                    gitsig.git(top, "read-tree", "HEAD", env=its)
            gitsig.git(top, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{rel.replace(os.sep, '/')}", env=its)
            # (the save's commit and its push are what the user asked for and waits for: a program that signs, or
            # the remote's sign-in, may ask them, R1.3)
            gitsig.git(top, "commit", "--quiet", "-m", message, env=its, user_waits=True)
        res.committed = gitsig.git(top, "rev-parse", "HEAD").strip()
    except (gitsig.GitError, ValueError) as e:
        res.error, res.why, res.cause = f"Commit failed: {e}", "commit", str(e)
        return res
    st = RepoState(True, top)
    try:
        res.signed = _signed(st.top, res.committed)
    except gitsig.GitError as e:
        # The commit is made, and whether it is signed wasn't read (the read runs the signature's check, which can
        # wait on a key server or an agent until the run is out of time). That is an end of its own: committed,
        # not known to be signed, and so not pushed (R8.5, item 3). The error left the step with the commit made
        # and unsaid: a move said "Review moved, not committed" and wrote no Audit entry, and a save said "Review
        # not saved" of a review that was saved and committed (pass 4 of #1096's review, P4-11).
        res.signed = None
        res.why, res.cause = "signature", str(e)
        res.error = (f"Commit {res.committed[:7]}'s signature couldn't be read ({e})"
                     + (", so it wasn't pushed." if push else "."))
        return res
    if push:
        if not res.signed:
            res.error, res.why = f"Commit {res.committed[:7]} isn't signed, so it wasn't pushed.", "unsigned"
            return res
        try:
            gitsig.git(st.top, "push", "--quiet", "origin", "HEAD", user_waits=True)
            res.pushed = True
        except gitsig.GitError as e:
            res.error, res.why, res.cause = f"Push failed: {e}", "push", str(e)
    return res


@_one_at_a_time
def last_commit_of(path: str) -> SaveResult:
    """The last commit that changed the review file, as a commit step answers of its own: its id (`committed`, ""
    where there is none or it can't be found), whether it carries a signature (`signed`; None, with `why`
    "signature" and the cause, where that couldn't be read), and whether it is on a branch of a remote (`pushed`),
    as this repository last heard of it.

    Each is read apart. The id and the signature were read in one `try`, so a signature's read that failed took
    the id with it: the move that borrows this commit then had none to name, no Audit entry and no message (pass
    5 of #1096's review, P5-16). And `pushed` was never read: the save that made the commit pushed it under the
    same turn, and the move's entry of that commit said `"pushed": false` beside the save's own `true` (P5-14).
    A commit step pushes `origin HEAD`, which sets no upstream, so it is asked of every remote's branches."""
    res = SaveResult(True)
    try:
        st = repo_state(path)
        if not st.in_repo:
            return res
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(st.top))
        res.committed = gitsig.git(st.top, "log", "-1", "--format=%H", "--", rel, check=False, env=_THE_FILE).strip()
    except gitsig.GitError:
        return res
    if not res.committed:
        return res
    try:
        res.signed = _signed(st.top, res.committed)
    except gitsig.GitError as e:
        res.signed, res.why, res.cause = None, "signature", str(e)
    try:
        res.pushed = bool(gitsig.git(st.top, "branch", "-r", "--contains", res.committed, check=False).strip())
    except gitsig.GitError as e:
        log.warning("couldn't read whether commit %s is pushed: %s", res.committed[:7], e)
    return res


def _signed(top: str, commit: str = "HEAD") -> bool:
    """Whether a commit carries a signature, which is what "signed" is for a review's commit (R8.5, item 2): by
    git's reading of it (`%G?`, which is N only for a commit it finds no signature on: E, U and G each mean it was
    signed), or, where git says N, by the commit itself holding one (its `gpgsig` header).

    The two differ for an SSH signature where no `gpg.ssh.allowedSignersFile` is set: git can't check it and
    prints N. Every review commit of a user who signs with an SSH key was then "not signed": never pushed, and
    Amend with signing, which signs it again the same way, could not get out of it (pass 4 of #1096's review,
    question 5: A). Whose signature it is was never asked here, as an OpenPGP one that can't be checked (E)
    already counted."""
    try:
        if gitsig.git(top, "log", "-1", "--format=%G?", commit, check=False).strip() not in ("", "N"):
            return True
    except gitsig.GitError as e:
        # Git's reading runs the signature's check, which can wait on a key server or an agent until the run is
        # out of time, and it runs it only for a commit that carries a signature: the commit itself still says
        # whether it does, with no program run. The failure was the whole answer, so a signed commit was "not
        # known", recorded as not signed and not pushed, and Amend with signing said "Signing failed" of a commit
        # it had just signed (pass 5 of #1096's review, P5-15, P5-28).
        log.warning("git couldn't check %s's signature (%s): the commit itself is read for one", commit[:7], e)
    header = gitsig.git(top, "cat-file", "commit", commit).split("\n\n", 1)[0]
    return any(line.startswith(("gpgsig ", "gpgsig-sha256 ")) for line in header.split("\n"))


@_one_at_a_time
def amend_signed(path: str) -> SaveResult:
    """Re-sign the last commit (the "Amend with signing" action) of the repository the review file is in
    (:func:`repo_state`), and of no other: a file in none has no commit to sign. It waits for a commit step
    that runs (`_GIT`).

    The commit is signed as it is (`--only`, which with `--amend` and no path takes nothing from the index,
    git-commit(1)): what the user has staged in that repository for a commit of their own stays staged, and is
    no part of the review's commit (pass 4 of #1096's review, P4-25)."""
    res = SaveResult(True)
    try:
        st = repo_state(path)
    except gitsig.GitError as e:
        res.error = f"Signing failed: {e}"
        return res
    if not st.in_repo:
        res.error = wording.say(NOT_SIGNED_NO_REPOSITORY, path=path)
        return res
    try:
        gitsig.git(st.top, "commit", "--quiet", "--amend", "--only", "--no-edit", "-S", user_waits=True)
        res.committed = gitsig.git(st.top, "rev-parse", "HEAD").strip()
    except gitsig.GitError as e:
        res.error = f"Signing failed: {e}"
        return res
    try:
        res.signed = _signed(st.top, res.committed)
    except gitsig.GitError as e:
        # The commit is signed again, and its signature wasn't read: an end of its own, as the commit step's is
        # (P4-11). It was inside the amend's `try`, so it said "Signing failed" of a signing that had gone
        # through, and the dialog offered Amend with signing again, another rewrite of the last commit (P5-28).
        res.signed, res.why, res.cause = None, "signature", str(e)
        res.error = f"Commit {res.committed[:7]}'s signature couldn't be read ({e})."
    return res
