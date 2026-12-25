"""Trust repositories: fetching them and checking that the changes of AppKata.md and of the keys folder
are signed by an Authority (R7.6.2, R10.7, R10.8). Uses the system git; SSH signatures are checked in
pure Python (sshsig), OpenPGP ones with gpg in a keyring that holds only the Trust's keys."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import shutil
import struct
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass, field

from . import sshsig

GIT_TIMEOUT = 120
GPG_TIMEOUT = 60                # one gpg run, and git's one run of gpg for a commit (verify-commit)
# What is read of the keys a Trust publishes (R10.7.1): so many files, none over a size, so much in all
KEY_FILES, KEY_FILE_BYTES, KEY_BYTES = 64, 256 * 1024, 1024 * 1024
KEYS_FOLDER = ".appkata/keys"   # where a Trust publishes its signers' OpenPGP keys, at the root of its repository (R10.7.1)


def signed_paths(path: str) -> list[str]:
    """What an Authority signs of a Trust (R10.7): its AppKata.md, at `path`, and its keys folder. Every walk
    of a Trust's changes is of these two together. The folder was nobody's: it was read at the tip of the
    branch, from commits nobody need have signed, so whoever could push chose which keys a sync saw, and took
    a published revocation away by deleting its file (#839's review, B2-1b)."""
    return [path, KEYS_FOLDER]


class GitError(Exception):
    pass


class KeysOverLimit(GitError):
    """A Trust's `.appkata/keys/` holds more than is read of one (R10.7.1); its text says where and which limit."""


def git(repo: str | None, *args: str, env: dict | None = None, check: bool = True, input: bytes | None = None,
        timeout: int = GIT_TIMEOUT) -> str:
    cmd = ["git"] + (["-C", repo] if repo else []) + list(args)
    e = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "LC_ALL": "C", **(env or {})}
    try:
        p = subprocess.run(cmd, capture_output=True, env=e, input=input, timeout=timeout)
    except FileNotFoundError:
        raise GitError("git isn't installed" + (": install Git for Windows (winget install Git.Git)" if os.name == "nt" else "")) from None
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out") from None
    if check and p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace").strip().splitlines()
        import logging
        logging.getLogger("appkata.git").warning("git %s failed: %s", " ".join(args[:3]), " | ".join(msg[-3:]))
        raise GitError(msg[-1] if msg else f"git {args[0]} failed")
    return p.stdout.decode("utf-8", "replace")


def _run(cmd: list[str], what: str, timeout: float, **kwargs) -> subprocess.CompletedProcess:
    """A program run with its output kept and a time to end by: a GitError when it hasn't ended by then.
    Every program this module starts goes through this or `git`: what they read (a repository, its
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


# ---------------------------------------------------------------- locating the file
@dataclass
class Location:
    clone_url: str           # what git clones: an https or ssh URL, or the short SSH form (user@host:path)
    path: str                # AppKata.md path inside the repo ("" = look in the root, then docs/)
    ref: str = ""            # branch from a /blob/<ref>/ URL


# What a Trust's address may be (R7.6.1): an https or an ssh URL, or the short SSH form with its user
# (user@host:path), and nothing else. Nothing that starts with "-", which git would read as an option, and no
# "<helper>::<address>", which runs the program git-remote-<helper>. No white space and
# no control character anywhere in it: `\S` took a NUL, and a program can't be started with one in an
# argument, which Python says with a ValueError that nothing here expected (#839's review, B1-2).
_TEXT = r"[^\s\x00-\x1f\x7f]"
# (the first character after "://" too: its class, which keeps "/" and "-" out, took a control character, B2-3)
_URL = re.compile(rf"^https://(?![/-]){_TEXT}+$", re.I)
# An SSH address names who signs in and where, and git reads that out of the text in its own way (connect.c): it
# takes the first "@[" anywhere in the text for the start of a host in brackets, takes a port from those brackets,
# and reads an `ssh://` URL's percent-encoded characters as the characters themselves before any of that. So
# `git@example.org:jo/x@[evil.example]:y` and `ssh://example.org/x%40%5Bevil.example:2222%5D/y` were fetched from
# evil.example, and so were `ssh://example.org?@evil.example/x` and `ssh://example.org%40evil.example/x`, which
# end ssh's host argument in "@evil.example" (#881's review, B4-2). The class is an address git reads as another
# host than its reader does, so an SSH address is read here once, strictly (`ssh_target`), and what is read is
# what git gives ssh: the user and the host are spelled with letters, digits, ".", "-" and "_" alone (the host may
# be an IPv6 address in brackets instead), the port is a number, and nothing after the host holds "@[".
_USER, _HOST, _HOST6 = r"[\w.][\w.-]*", r"\w[\w.-]*", r"\[[0-9A-Fa-f:.]+\]"
_SSH = re.compile(rf"^ssh://(?:({_USER})@)?({_HOST}|{_HOST6})(?::([0-9]{{1,5}}))?(/{_TEXT}*)$", re.I)
# The short form names its user, whoever that is. Without one (host:path) it was taken too, and what is before the
# colon is then git's to read: a host, an alias of the user's SSH configuration, or a drive of this computer on
# Windows (`C:\folder`, `c:/folder`). One letter and a colon was refused for that; a digit, "_" or a letter
# outside ASCII before the colon was not, and nothing said which of them Git for Windows reads as a drive
# (#839's review, P5-3). With a user before it (`git@c:path`, `git@1:path`) it is a host to every git.
# A host that is an IPv6 address is written in brackets there (`git@[::1]:path`), and git reads that as SSH on every
# platform: its first colon has no slash before it, and what starts it is no drive (connect.c's
# `url_is_local_not_ssh`), and git takes the brackets off for ssh. The form without brackets alone was taken, so
# this one was refused, with the message below telling its writer to add the user it had (#881's review, C3-1).
# What stands in the brackets is an IPv6 address and nothing else (`ssh_target`): git also takes `[host:port]`
# there, and any text at all.
_SCP = re.compile(rf"^({_USER})@({_HOST}|{_HOST6}):(?!//|:)()({_TEXT}+)$")
NOT_AN_ADDRESS = ("that isn't an address a Trust can have: it is an https or ssh URL of a git repository, "
                  "or the short SSH form with its user (git@host:path); for a short form without one (host:path), "
                  "add the user or write an ssh:// URL")


def ssh_target(u: str) -> tuple[str, str, str] | None:
    """Whom an SSH address signs in as, at which host and port (R7.6.1), "" for no user and for no port, the host
    without its brackets: None when `u` is no SSH address a Trust can have. It is what git gives ssh for that
    address, each of the three as written (tests/test_trust.py asks git itself)."""
    url = _SSH.match(u)
    m = url or _SCP.match(u)
    if not m:
        return None
    user, host, port, path = m.groups()
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return None
        host = host[1:-1]
    if port and int(port) > 65535:          # git takes no such number for a port: it stays in the host it gives ssh
        return None
    # what git reads after the host: a URL's percent-encoded characters as themselves, the short form's as written
    read = urllib.parse.unquote(path, encoding="latin-1") if url else path
    if "@[" in read or (url and re.search(r"[\x00-\x1f\x7f]", read)):
        return None
    return user or "", host, port or ""


def locate(url: str) -> Location:
    """A Trust's address is a repository or a file in one (R7.6.1): an `https` or `ssh` URL, or the short
    SSH form with its user, and nothing else. Anything else is refused with a GitError before git sees it and before
    anything on this computer is asked about it, whether it is typed in the Add trust box, comes from an
    imported file somebody else wrote, or is the address a Trust already has:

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
    if not (_URL.match(u) or ssh_target(u)):
        raise GitError(NOT_AN_ADDRESS)
    m = re.match(r"^(https://[^/]+/.+?)/(?:-/)?(?:blob|raw|src/branch)/([^/]+)/(.+\.md)$", u, re.I)
    if m:
        return Location(m.group(1) + ".git" if "github.com" in m.group(1) else m.group(1), _named(m.group(3)), _named(m.group(2)))
    m = re.match(r"^(https://.+?)/(.+\.md)$", u, re.I)
    if m and not u.endswith(".git"):
        return Location(m.group(1), _named(m.group(2)))
    return Location(u, "")


def _named(part: str) -> str:
    """The file or the branch a web address names: its percent-encoded characters stand for
    themselves. A forge's address of a file, as a browser gives it, has a space as `%20` and an
    accent as `%C3%A9`; the path was looked for as written, which is no file's name (#839's
    review, P3-2). A control character is refused written this way too."""
    name = urllib.parse.unquote(part)
    if re.search(r"[\x00-\x1f\x7f]", name):
        raise GitError(NOT_AN_ADDRESS)
    return name


def fetch(loc: Location, dest: str) -> str:
    """Clone or update a Trust repository into dest; return the commit at the tip."""
    if os.path.isdir(os.path.join(dest, ".git")) or os.path.isfile(os.path.join(dest, "HEAD")):
        git(dest, "fetch", "--quiet", "--prune", "--force", "origin", "+refs/heads/*:refs/remotes/origin/*")
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        # "--": what follows is the repository and the folder, whatever they start with (CR1 #228)
        git(None, "clone", "--quiet", "--no-checkout", "--filter=blob:none", "--", loc.clone_url, tmp)
        os.replace(tmp, dest)
    ref = f"refs/remotes/origin/{loc.ref}" if loc.ref else "refs/remotes/origin/HEAD"
    tip = git(dest, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False).strip()
    if not tip:      # no origin/HEAD (e.g. a local clone): use the default branch
        head = git(dest, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False).strip()
        tip = git(dest, "rev-parse", (head or "refs/remotes/origin/main") + "^{commit}", check=False).strip() or \
              git(dest, "rev-parse", "refs/remotes/origin/master^{commit}").strip()
    return tip


def find_file(repo: str, tip: str, hint: str) -> str:
    """The file the Trust's address names (`hint`), or for an address that names none AppKata.md in
    the root or in docs/ (R7.6.1, R7.6.2). The names are
    asked for as they are (`-z`): in git's lines for people a path that holds a character outside
    ASCII, a quote or a backslash is written in quotes with escapes, so a file in a folder of such
    a name was never the one looked for (#839's review, P2-3)."""
    files = set(git(repo, "ls-tree", "-r", "-z", "--name-only", tip).split("\0")) - {""}
    if hint:
        # The file the address names, or none: its name as it is, else without regard to case (the first of
        # those, in the order of their names). An address whose file wasn't there was answered with the
        # root's AppKata.md, the answer for an address that names no file, and the Trust was added for a
        # file its address doesn't name (#839's review, P3-2).
        same = sorted(f for f in files if f.lower() == hint.lower())
        if hint in files or same:
            return hint if hint in files else same[0]
        raise GitError(f"no {hint} in the repository")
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


def commits_touching(repo: str, tip: str, paths: str | list[str], since: str = "") -> list[str]:
    """Every commit of `since..tip` (of the tip's whole history without `since`) that changed one of
    `paths` (a file, or a folder with all that is below it), parents before children (R10.7). A commit
    changed one when what it has there differs from any parent's: a
    commit on a merged branch counts like one on the main line, and so does a merge that chose between
    its parents or wrote its own. A walk of the first
    parents without the merges listed neither, so a change that came through a merge was never checked
    and the next signed commit on top carried it in (CR1 #227).

    A merge that brings nothing new is no change (R10.7.3, `_changes`): a forge's merge button
    joining unrelated work from an older base makes one, and nobody signs it.

    Git's own choice of commits for a path (`git log -- path`) is no help here: it leaves out a merge
    whose file is one parent's and follows that parent alone, which hides a merge that takes the file
    back to an old state. So every commit is compared with each of its parents (`_history`), by
    their trees alone: nothing is fetched in a clone made without its files."""
    return _touching(repo, tip, paths, since)[0]


def _touching(repo: str, tip: str, paths: str | list[str], since: str = "") -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    """(what `commits_touching` lists, {commit: its parents} of every commit of `since..tip`, {commit: the
    parents it differs from at `paths`} of those that differ from one), each parents before children: the
    walk's commits, and what says which of them is built on which (`advance`, `last_commits_touching`).

    It costs two git runs, or four, whatever the history holds (`_history`). Telling which merges bring
    nothing new ran git several times for each merge, and for a merge that joined an old side branch once
    more over all of the main line below it: a history of 1600 such merges, which anyone who can push makes
    without a key, held every sync for 40 seconds, and one of many more for as long as its writer liked, since
    each run has its time to end by and their sum had none (CR1 #874).

    Four only where a merge's answer can't be told from `since..tip` (`_changes`). They were four for every
    merge of `since..tip` that has what only some of its parents have, the merge button's for a branch begun
    before the file's last change too: such a merge stays in `since..tip` until the next change, so every
    sync, and every walk of it, read the Trust's whole history into Python (#881's review, U01-2)."""
    paths = [paths] if isinstance(paths, str) else list(paths)
    parents, differs = _history(repo, [f"{since}..{tip}" if since else tip], paths)
    changes = _changes(parents, differs, since)
    if changes is None:
        # a merge of `since..tip` has what a parent has whose history leaves out part of what lies under `since`,
        # and another parent's has more of that part: whether it holds a change is a question about that history
        changes = _changes(*_history(repo, [tip], paths))
    return [c for c in parents if c in changes], parents, differs


def _history(repo: str, revs: list[str], paths: list[str]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """({commit: its parents} of the commits `git rev-list` gives for `revs`, {commit: those of its parents that
    have at one of `paths` what it hasn't} of the commits that differ from a parent), both parents before
    children. A commit with no parent that has something at `paths` differs from "".

    Two git runs: the commits, and then every commit compared with each of its parents in one `diff-tree`,
    which is given a line for each pair and answers each with a line that names the commit (`--always`),
    followed by what differs."""
    parents = {line.split()[0]: line.split()[1:]
               for line in git(repo, "rev-list", "--topo-order", "--reverse", "--parents", *revs, "--").splitlines() if line}
    if not parents:
        return {}, {}
    pairs = [(c, p) for c, above in parents.items() for p in above or [""]]
    out = git(repo, "--literal-pathspecs", "diff-tree", "--stdin", "--always", "--root", "-r", "--no-renames", "--", *paths,
              input="".join(f"{c} {p}".rstrip() + "\n" for c, p in pairs).encode())
    differs: dict[str, list[str]] = {}
    at = -1
    for line in out.splitlines():
        if line.startswith(":"):
            c, p = pairs[at] if at >= 0 else ("", "")
            if c and p not in differs.setdefault(c, []):
                differs[c].append(p)
        elif line:
            at += 1
            if at >= len(pairs) or line.split()[0] != pairs[at][0]:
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


def last_commits_touching(repo: str, tip: str, path: str | list[str]) -> list[str]:
    """The commits that last changed `path` (R10.7.1): those `commits_touching` lists that no other of
    them is built on, in its order. No commit between one of them and the tip changed the file, so
    the file of each is the tip's.

    It is one commit, unless branches that each changed the file were joined by a merge whose file
    is every parent's (two people made the same change; a branch was merged that already had it).
    Then each of them changed it last, and none stands for the others: taking the last one git
    lists let the order of that merge's parents choose which commit Add trust checked, so a Trust
    was refused or added by it, and one added at the signed commit stopped at the other at its
    first sync (#839's review, P1-3)."""
    changed, parents, differs = _touching(repo, tip, path)
    if len(changed) < 2:
        return changed

    def above(c: str) -> list[str]:
        """The parents to go on to from a commit that is no change: those that have what it has. That is every
        parent, except for a merge that brings nothing new (`_changes`) and differs from some: the lines of
        those hold no change of their own and lead to older ones. It is read from what `_touching` already
        asked: this ran git for every merge on the way and for each of its parents (CR1 #874)."""
        return [p for p in parents.get(c, []) if p not in differs.get(c, [])]

    def reached(start: list[str], stop_at_changes: bool) -> set[str]:
        seen, todo, changes = set(), list(start), set(changed)
        while todo:
            c = todo.pop()
            if c not in seen:
                seen.add(c)
                if not (stop_at_changes and c in changes):
                    todo.extend(above(c) if stop_at_changes else parents.get(c, []))
        return seen
    first = reached([tip], True) & set(changed)         # the first change met on each way down from the tip
    under = reached([p for c in first for p in parents.get(c, [])], False)        # one of them may be under another
    return [c for c in changed if c in first and c not in under]


def joined_at(repo: str, tip: str, commits: list[str]) -> str:
    """The oldest commit of the tip's history that has every one of `commits` in its own: the merge
    that joined them. When several commits joined them, none of them before another (each of two
    branches merged the other), it is the oldest that has all of those, and so on up: one commit,
    whatever the order of any merge's parents, and the tip at the latest."""
    history = [line.split() for line in git(repo, "rev-list", "--topo-order", "--reverse", "--parents", tip, "--").splitlines() if line]
    want = list(dict.fromkeys(commits))
    while len(want) > 1:
        bit, every = {c: 1 << n for n, c in enumerate(want)}, (1 << len(want)) - 1
        has: dict[str, int] = {}            # which of `want` a commit has in its history, itself too (parents come first)
        oldest = []
        for c, *parents in history:
            has[c] = bit.get(c, 0)
            for p in parents:
                has[c] |= has.get(p, 0)
            if has[c] == every and not any(has.get(p) == every for p in parents):
                oldest.append(c)
        want = oldest or [tip]
    return want[0] if want else ""


def trust_start(repo: str, tip: str, path: str | list[str]) -> tuple[str, list[str]]:
    """(the commit a Trust starts at, the commits that last changed `path`), for adding a Trust and for
    importing one: every one of those commits must be signed. `path` is what the Trust's Authorities
    sign (`signed_paths`): the last change of its file or of its keys folder, whichever came later. The Trust starts at the one such
    commit, and when there are several at the commit that joined them (`joined_at`): its file is
    theirs and the tip's, since no commit above a last change changed the file, and every change
    is under it, so the first sync has none of them, nor what is under them, left to walk.

    Like a single last change, that commit is moved only by a rewrite of the history the file's
    changes are in (R10.7.2). With several the Trust used to start at the tip, any commit at all,
    about anything: once its author amended it and pushed again, it was no ancestor of the branch,
    and every sync said the history was rewritten, for good (#839's review, B2-2)."""
    last = last_commits_touching(repo, tip, path)
    start = joined_at(repo, tip, last)
    # what the Trust is added with is read at `start`, and each of `last` is checked as the commit that made it:
    # so each has what the tip has, or there is no start (whatever a history of merges makes of the above)
    paths = [path] if isinstance(path, str) else list(path)
    if start and {tuple(_state(repo, c, paths)) for c in [start, tip, *last]} != {tuple(_state(repo, tip, paths))}:
        raise GitError("the commits that last changed the Trust's file don't agree on it")
    return start, last


def is_ancestor(repo: str, a: str, b: str) -> bool:
    return _run(["git", "-C", repo, "merge-base", "--is-ancestor", a, b], "git merge-base", GIT_TIMEOUT).returncode == 0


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
    raw = _run(["git", "-C", repo, "cat-file", "commit", commit], "git cat-file", GIT_TIMEOUT, check=True).stdout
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
    return Check(status="bad", reason="unknown signature format", **base)


def gpg_program() -> str:
    """gpg on the PATH, else Git for Windows' own (R15.15)."""
    found = shutil.which("gpg") or ""
    if not found and os.name == "nt":
        from .windows import git_gpg
        found = git_gpg()
    return found


def _gpg(gpg: str, home: str, *args: str, input: bytes = b"") -> subprocess.CompletedProcess:
    """gpg in a home of AppKata's own, and without starting an agent there. Every gpg run here goes
    through this or is git's own under the same GNUPGHOME: one that ran without a home read a Trust's
    key under the user's gpg.conf, and made the user's ~/.gnupg where there was none (CR1 #625).
    A run that takes longer than GPG_TIMEOUT is a GitError, which ends that Trust's check."""
    return _run([gpg, "--batch", "--quiet", "--no-autostart", *args], "gpg", GPG_TIMEOUT, input=input,
                env={**os.environ, "GNUPGHOME": home})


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
                   env={**os.environ, **env}).stderr.decode("utf-8", "replace")   # gpg status lines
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


def repo_gpg_keys(repo: str, commit: str) -> list[str]:
    """The armored keys a Trust publishes in .appkata/keys/, as that commit has them (R10.7.1): the
    files named *.asc or *.pub, in the folder or below it, that hold armored public keys. `.gpg` was
    read by name too, though a file of that name is a binary key, which was then dropped by the
    check for armor: the name is no longer one a key is published under (CR1 #262).

    The folder is read as the last verified commit has it, and as the commit a Trust is added at has it
    (R10.7.1): a commit an enabled Authority signed, since a change to the folder is a change like one to
    AppKata.md (`signed_paths`). It still has limits, since gpg parses every file of it: KEY_FILES such
    files, none of more than KEY_FILE_BYTES, and KEY_BYTES of them in all. Every file was read whole,
    whatever its size and however many there were (#839's review, P1-5, B1-1). A file's
    size is asked before it is read; in a clone made without its files git still fetches the file to
    say it, once, into the clone.

    A folder over one of those limits is read not at all: a KeysOverLimit, and the commit that has it is one
    the Trust stops at (`advance`). The limits used to take the first files in the order of
    their paths and leave the rest unread with a line in the log, so files named to sort first hid
    the one that held an Authority's revocation, and the revoked key's changes were applied (#839's
    review, B2-1a). No part of the folder can stand for all of it: which part is read would be its
    writer's choice."""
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
            files.append(about.split()[2])
    if len(files) > KEY_FILES:
        raise over(f"it has {len(files)} key files (at most {KEY_FILES})")
    sizes = git(repo, "cat-file", "--batch-check=%(objectsize)", check=False,
                input="".join(f"{blob}\n" for blob in files).encode()).splitlines() if files else []
    # A file git doesn't give (its answer is "<object> missing", or an error: an object the clone hasn't
    # got and couldn't fetch) ends the read like a limit does: it was left out, whatever it held (B2-1a's class).
    if len(sizes) != len(files) or not all(size.isdigit() for size in sizes):
        raise GitError("a key file in .appkata/keys/ couldn't be read")
    sized = [(blob, int(size)) for blob, size in zip(files, sizes)]
    largest = max((size for _, size in sized), default=0)
    if largest > KEY_FILE_BYTES:
        raise over(f"one of its key files has {largest} bytes (at most {KEY_FILE_BYTES})")
    if sum(size for _, size in sized) > KEY_BYTES:
        raise over(f"its key files have {sum(size for _, size in sized)} bytes in all (at most {KEY_BYTES})")
    out = [git(repo, "cat-file", "blob", blob) for blob, _ in sized]
    return [k for k in out if "BEGIN PGP PUBLIC KEY" in k]


def keys_tree(repo: str, commit: str) -> str:
    """What says which keys folder a commit has: the folder's own name in git (its tree), "" when the commit
    has none. Two commits with the same one have the same folder, file for file."""
    entry = git(repo, "ls-tree", "-z", commit, "--", KEYS_FOLDER).split("\0")[0].partition("\t")[0].split()
    return entry[2] if len(entry) == 3 else ""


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
    """The result of checking new commits (R10.8)."""
    verified: str                     # the last verified commit to apply
    checks: list[Check] = field(default_factory=list)
    stopped: Check | None = None      # first commit that couldn't be accepted
    problem: str = ""                 # "" | "unsigned" | "unknown-signer" | "no-key" | "disabled" | "bad" | "keys" | "rewritten"
    detail: str = ""                  # for "keys": the limit the stopped commit's keys folder is over
    # of `checks`, those of the commits at or under `verified`. The last field: one put between two others moves
    # every one after it for whoever names them by their place (#881's round 2: it was third, before `stopped`)
    applied: list[Check] = field(default_factory=list)


def advance(repo: str, tip: str, path: str, since: str, authorities: list[Authority], took=None,
            accepted: dict[str, Check] | None = None, fresh=None) -> Advance:
    """Walk the commits that changed the Trust's file at `path` or its keys folder after `since`
    (`commits_touching` of `signed_paths`: merged branches and
    merges too), accepting them while each is signed by an enabled Authority. The first that isn't
    stops the walk; nothing after it is applied. An OpenPGP signature is checked with the keys the
    `authorities` carry, a pending one's too: "unknown-signer" is a signature that verified, by a
    key that is no Authority yet, and "no-key" one whose key isn't among them.

    The verified commit moves only to a descendant of the one before it. Two accepted commits on
    branches that no accepted merge has joined yet are both signed, but the second isn't built on the
    first: taking it would drop the first one's change, one that may already be applied.

    `took(commit)` is called for each commit as it is accepted: it reads the keys folder as that
    commit has it into the keys the `authorities` carry (R10.7.4), which are what the commits after it are
    checked with. An accepted commit on a branch not yet joined is read too: the verified commit doesn't move
    to it, but what it publishes, a revocation above all, counts for the merge that joins it. So a key is read from the folder only as a verified commit has it, in the order of the
    history: the folder at the tip, which anyone who can push writes, is never what a commit is checked
    with (#839's review, B2-1b). When the folder is over a limit there (a KeysOverLimit) the walk stops at
    that commit, problem "keys": nothing of such a folder is read, so the commit can't be the one the next
    is checked from (R10.7.1).

    What a commit takes away from a key (a revocation, an earlier date) counts for every commit that isn't
    under it, the ones on a branch beside it too; what it adds counts for the commits the walk comes to after
    it (R10.7.4). Git lists two commits that neither is built on in the order of the parents
    of the merge that joins them, which is that merge's writer's choice: a change signed with a stolen
    key, on a branch beside the commit that publishes the key's revocation, was checked before the
    revocation was read wherever the merge named its branch first, and was applied (CR1 #873). So:

    - when an accepted commit changes an Authority's key, each commit accepted before it that isn't under
      it and that this key signed is checked again with the key as it now is (`_refused_beside`). One
      that no longer verifies is where the walk stops, and it and what is built on it are not applied;
    - when the walk stops, a commit it didn't reach may be such a publication, unless it is built on a
      commit the walk refused: nothing it publishes is read. So the verified commit moves no further
      than the last accepted commit that every such commit is built on.

    `accepted` is what the earlier walks of the same sync accepted, {commit: its check}, and is added to:
    a sync walks again from the same `since` once it has found a key for the commit a walk stopped at,
    and a commit is checked once, with the keys as they were when the walk first came to it, and after
    that only as the first point above says.

    `fresh(fingerprint)` is called before a commit that an enabled OpenPGP Authority's key signed is accepted:
    it brings that key up to date from outside the repository (the key server's copy, R10.7.4) and says whether
    the key the `authorities` carry changed by it. The commit is then checked again, and it is that check that
    counts: a key revoked there signs no change that isn't applied yet. Whoever can push chooses the history a
    follower sees, so a force push that dropped the commit publishing a revocation kept the key good for every
    follower who hadn't synced it (#839's review, FWC-1). It is the caller's to ask once for a key however
    many commits it signed."""
    if since and not is_ancestor(repo, since, tip):
        return Advance(verified=since, problem="rewritten")
    enabled = {same_key(a.kind, a.fingerprint) for a in authorities if a.enabled and not a.pending}
    known = {same_key(a.kind, a.fingerprint) for a in authorities if not a.pending}
    accepted = {} if accepted is None else accepted
    order, parents, _ = _touching(repo, tip, signed_paths(path), since)
    res = Advance(verified=since)

    def keys() -> list[str]:
        return [a.key for a in authorities if a.kind == "gpg" and a.key]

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
    refused: list[str] = []           # the commits this walk refused: where it stopped
    at = len(order)
    for at, c in enumerate(order):
        if c in accepted:
            continue
        chk = check_commit(repo, c, keys())
        if (fresh and chk.status == "good" and chk.signer.kind == "gpg" and chk.signer.fingerprint.upper() in enabled
                and fresh(chk.signer.fingerprint)):
            chk = check_commit(repo, c, keys())
        if not (chk.status == "good" and same_key(chk.signer.kind, chk.signer.fingerprint) in enabled):
            res.stopped, res.problem, refused = chk, problem(chk), [c]
            break
        had = [(a, a.key) for a in authorities]
        if took:
            try:
                took(c)
            except KeysOverLimit as e:
                res.stopped, res.problem, res.detail, refused = chk, "keys", str(e), [c]
                break
        accepted[c] = chk
        changed = {a.fingerprint.upper() for a, key in had if a.key != key}
        beside = _refused_beside(repo, c, order[:at], parents, accepted, changed, keys()) if changed else []
        if beside:
            res.stopped, res.problem, refused = beside[0], problem(beside[0]), [again.commit for again in beside]
            break
    # what is built on a refused commit is refused with it
    lost = set(refused)
    for c, above in parents.items():
        if c not in lost and any(p in lost for p in above):
            lost.add(c)
    for c in lost & set(accepted):
        del accepted[c]
    # What this sync has accepted, in the walk's order: this walk's commits, and those of the walks before it, which
    # may lie after this walk's stop. A second walk stops before a commit the first accepted when the first refused
    # a commit beside a publication, which is listed before it, and the second comes to that commit again: cut at
    # its stop, it dropped the publishing commit and verified nothing (#881's review, U01-3).
    kept = {c: accepted[c] for c in order if c in accepted}
    # The line the verified commit moves along: each accepted commit that is built on the one before it, from
    # `since` on. `built[c]` is how many of the line's commits c is built on (they are one line, so the first
    # that many), -1 for a commit that isn't built on `since`.
    line: list[str] = []
    built: dict[str, int] = {}
    for c, above in parents.items():
        on = max([built.get(p, 0 if p == since else -1) for p in above], default=-1) if since else \
            max([built.get(p, 0) for p in above], default=0)
        if on == len(line) and c in kept:
            line.append(c)
            on += 1
        built[c] = on
    # and no further than what every commit that no walk of this sync reached is built on (see above)
    unread = [c for c in order[at + 1:] if c not in lost and c not in accepted]
    reach = min([max(built[c], 0) for c in unread] + [len(line)])
    res.verified = line[reach - 1] if reach else since
    res.checks = [*kept.values()] + ([res.stopped] if res.stopped else [])
    # Of those, the commits that are applied: the verified commit and what it is built on. The rest were accepted
    # and are not applied: a commit on a branch not yet joined to the verified line, one the verified commit was
    # held back from (above), and one an earlier walk of this sync accepted that lies after this walk's stop. What
    # is said of a signer's applied changes ("Last signed") was said of every accepted commit (#881's review, B2-2).
    under, todo = set(), [res.verified] if res.verified in kept else []
    while todo:
        c = todo.pop()
        if c not in under:
            under.add(c)
            todo.extend(parents.get(c, []))
    res.applied = [chk for c, chk in kept.items() if c in under]
    return res


def _refused_beside(repo: str, publishing: str, before: list[str], parents: dict[str, list[str]], accepted: dict[str, Check],
                    changed: set[str], keys: list[str]) -> list[Check]:
    """The checks, made again with `keys`, of the accepted commits of `before` that no longer verify now that
    the commit `publishing` changed the keys of the Authorities `changed` (their fingerprints): of those
    commits, the ones one of these keys signed that aren't under `publishing` (R10.7.4). A commit under it
    was checked with the key as it was before, and stays: a revocation doesn't take back what its key
    signed under the commit that publishes it."""
    under, todo = {publishing}, [publishing]
    while todo:
        for p in parents.get(todo.pop(), []):
            if p not in under:
                under.add(p)
                todo.append(p)
    out = []
    for c in before:
        signer = accepted[c].signer if c in accepted else None
        if signer and c not in under and signer.kind == "gpg" and signer.fingerprint.upper() in changed:
            again = check_commit(repo, c, keys)
            if again.status != "good":
                out.append(again)
    return out
