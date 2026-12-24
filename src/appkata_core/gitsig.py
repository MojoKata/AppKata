"""Trust repositories: fetching them and checking that AppKata.md changes are signed by an
Authority (R7.6.2, R10.7, R10.8). Uses the system git; SSH signatures are checked in
pure Python (sshsig), OpenPGP ones with gpg in a keyring that holds only the Trust's keys."""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass, field

from . import sshsig

GIT_TIMEOUT = 120


class GitError(Exception):
    pass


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


def git_version() -> tuple[int, ...]:
    try:
        m = re.search(r"(\d+)\.(\d+)", git(None, "--version"))
    except GitError:
        return ()
    return tuple(int(x) for x in m.groups()) if m else ()


# ---------------------------------------------------------------- locating the file
@dataclass
class Location:
    clone_url: str           # what git clones (a URL or a local path)
    path: str                # AppKata.md path inside the repo ("" = look in the root, then docs/)
    ref: str = ""            # branch from a /blob/<ref>/ URL


# What a Trust's address may be when it isn't a path on this computer: a URL of a transport AppKata
# uses, or the scp form ([user@]host:path). Nothing that starts with "-", which git would read as an
# option, and no "<helper>::<address>", which runs the program git-remote-<helper>.
_URL = re.compile(r"^(?:https?|ssh|git)://[^\s/-]\S*$", re.I)
_SCP = re.compile(r"^(?:[\w.][\w.-]*@)?\w[\w.-]*:(?!//|:)\S+$")
NOT_AN_ADDRESS = ("that isn't a repository's address: a Trust is a folder or a file on this computer, "
                  "or an https, http, ssh or git URL")


def locate(url: str) -> Location:
    """A Trust URL is a repository or a file in one (R7.6.1): a path that exists on this computer, or
    a URL git is given to clone. Anything else is refused with a GitError before git sees it: the
    text comes from the Add trust box or from an imported file somebody else wrote, and one that
    starts with "-" was read by `git clone` as an option (`--upload-pack=<command>` runs the command:
    CR1 #228)."""
    u = url.strip() if isinstance(url, str) else ""
    if u.startswith("file://"):
        u = u[7:]
    if u and os.path.exists(os.path.expanduser(u)):
        p = os.path.abspath(os.path.expanduser(u))
        if os.path.isfile(p):
            top = git(os.path.dirname(p), "rev-parse", "--show-toplevel", check=False).strip()
            if top:
                return Location(top, os.path.relpath(p, top).replace(os.sep, "/"))
            return Location("", p)            # a plain file, not in git (the user's own file)
        return Location(p, "")
    if u.startswith(("/", "~", "./", "../")) or (os.name == "nt" and re.match(r"^[a-z]:[\\/]", u, re.I)):
        raise GitError("there is no folder or file at that path")
    if not (_URL.match(u) or _SCP.match(u)):
        raise GitError(NOT_AN_ADDRESS)
    m = re.match(r"^(https?://[^/]+/.+?)/(?:-/)?(?:blob|raw|src/branch)/([^/]+)/(.+\.md)$", u, re.I)
    if m:
        return Location(m.group(1) + ".git" if "github.com" in m.group(1) else m.group(1), m.group(3), m.group(2))
    m = re.match(r"^(https?://.+?)/(.+\.md)$", u, re.I)
    if m and not u.endswith(".git"):
        return Location(m.group(1), m.group(2))
    return Location(u, "")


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
    """AppKata.md in the root or in docs/ (R7.6.2)."""
    files = set(git(repo, "ls-tree", "-r", "--name-only", tip).splitlines())
    for cand in ([hint] if hint else []) + ["AppKata.md", "docs/AppKata.md"]:
        if cand in files:
            return cand
    lower = {f.lower(): f for f in files}
    for cand in ("appkata.md", "docs/appkata.md"):
        if cand in lower:
            return lower[cand]
    raise GitError("no AppKata.md in the repository root or docs/ folder")


def show(repo: str, commit: str, path: str) -> str:
    return git(repo, "show", f"{commit}:{path}")


def commits_touching(repo: str, tip: str, path: str, since: str = "") -> list[str]:
    """Every commit of `since..tip` (of the tip's whole history without `since`) that changed `path`,
    parents before children (R10.7). A commit changed it when its file differs from any parent's: a
    commit on a merged branch counts like one on the main line, and so does a merge whose file isn't
    the one of each of its parents, since it chose between them or wrote its own. A walk of the first
    parents without the merges listed neither, so a change that came through a merge was never checked
    and the next signed commit on top carried it in (CR1 #227).

    Git's own choice of commits for a path (`git log -- path`) is no help here: it leaves out a merge
    whose file is one parent's and follows that parent alone, which hides a merge that takes the file
    back to an old state. So every commit is compared with each of its parents (`diff-tree -m`), by
    their trees alone: nothing is fetched in a clone made without its files."""
    revs = git(repo, "rev-list", "--topo-order", "--reverse", f"{since}..{tip}" if since else tip, "--")
    if not revs.strip():
        return []
    out = git(repo, "--literal-pathspecs", "diff-tree", "--stdin", "-m", "--root", "-r", "--no-renames", "--", path,
              input=revs.encode())
    seen: dict[str, None] = {}        # a merge is printed once for each parent it differs from
    for line in out.splitlines():
        if line and not line.startswith(":"):
            seen.setdefault(line.split()[0])
    return list(seen)


def last_commit_touching(repo: str, tip: str, path: str) -> str:
    """The commit that last changed `path` (R10.7.1): the last one `commits_touching` lists, so adding a
    Trust and following it agree on which commits changed the file. No commit between it and the tip
    changed the file, so its file is the tip's."""
    commits = commits_touching(repo, tip, path)
    return commits[-1] if commits else ""


def is_ancestor(repo: str, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", a, b], capture_output=True).returncode == 0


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
    raw = subprocess.run(["git", "-C", repo, "cat-file", "commit", commit], capture_output=True, check=True).stdout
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
    """gpg in a home of AppKata's own, never the user's, and without starting an agent there."""
    return subprocess.run([gpg, "--batch", "--quiet", "--no-autostart", *args], input=input, capture_output=True,
                          env={**os.environ, "GNUPGHOME": home})


EXPIRED = "the signing key has expired"     # a bad signature's reason that a newer copy of the key can clear (R10.7.4)


def _check_gpg(repo: str, commit: str, keys: list[str], base: dict) -> Check:
    gpg = gpg_program()
    if not gpg:
        return Check(status="nokey", reason="gpg isn't installed", **base)
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        env = {"GNUPGHOME": home}
        for k in keys:
            _gpg(gpg, home, "--import", input=k.encode())
        out = subprocess.run(["git", "-C", repo, "-c", f"gpg.program={gpg}", "verify-commit", "--raw", commit], capture_output=True,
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
            return Check(status="good", signer=signer, **base)
        if code == "E":
            return Check(status="nokey", signer=signer, reason="the signing key isn't known", **base)
        if code in ("X", "Y"):
            return Check(status="bad", signer=signer, reason=EXPIRED, **base)
        if code == "R":
            return Check(status="bad", signer=signer, reason="the signing key was revoked", **base)
        return Check(status="bad", signer=signer, reason="the signature doesn't match", **base)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _uid(uid: str) -> tuple[str, str]:
    m = re.match(r"^(.*?)\s*<([^>]+)>", uid or "")
    return (m.group(1), m.group(2)) if m else (uid or "", "")


def gpg_key_info(armored: str) -> list[dict]:
    """[{fingerprint, name, email}] for the keys in an armored block. gpg reads it in a home made for
    the purpose, as every gpg run here does (`_gpg`): run without one it read the Trust's key under
    the user's own gpg.conf, and made the user's ~/.gnupg where there was none (CR1 #625)."""
    gpg = gpg_program()
    if not gpg:
        return []
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        p = _gpg(gpg, home, "--with-colons", "--import-options", "show-only", "--import", input=armored.encode())
    finally:
        shutil.rmtree(home, ignore_errors=True)
    out, cur = [], None
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        f = line.split(":")
        if f[0] == "pub":
            cur = {"fingerprint": "", "name": "", "email": ""}
            out.append(cur)
        elif f[0] == "fpr" and cur is not None and not cur["fingerprint"]:
            cur["fingerprint"] = f[9]
        elif f[0] == "uid" and cur is not None and not cur["name"]:
            cur["name"], cur["email"] = _uid(f[9].replace("\\x3a", ":"))
    return out


def _main_keys(listing: bytes) -> list[str]:
    """The fingerprints of the main keys in one of gpg's --with-colons listings."""
    lines = listing.decode("utf-8", "replace").splitlines()
    return [nxt.split(":")[9].upper() for line, nxt in zip(lines, lines[1:]) if line.startswith("pub:") and nxt.startswith("fpr:")]


def _one_key(gpg: str, want: str, copy: str) -> str:
    """The key with the main fingerprint `want` out of one armored block, alone; "" when it isn't in it."""
    home = tempfile.mkdtemp(prefix="appkata-gpg-")
    try:
        os.chmod(home, 0o700)
        _gpg(gpg, home, "--import-options", "import-minimal", "--import", input=copy.encode())
        mains = _main_keys(_gpg(gpg, home, "--with-colons", "--list-keys").stdout)
        if want not in mains:
            return ""
        for other in mains:
            if other != want and _gpg(gpg, home, "--yes", "--delete-keys", other).returncode != 0:
                return ""
        out = _gpg(gpg, home, "--armor", "--export-options", "export-minimal", "--export")
        return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else ""
    finally:
        shutil.rmtree(home, ignore_errors=True)


def gpg_key_of(fingerprint: str, copies: list[str]) -> str:
    """The one OpenPGP key whose main key has `fingerprint`, armored, holding everything the armored
    `copies` say of it; "" when none of them holds that key (or gpg isn't there).

    This is how a stored key takes in a newer copy (R10.7.4), and how one key is taken out of a file
    that holds several. gpg does the merging, in homes made for it: it takes a later expiry date, a
    new subkey or a revocation only with the main key's own signature on it, so a copy from anywhere
    can add only what the key's owner wrote, and adding never takes away: an older copy doesn't undo a
    revocation. Other people's signatures on the key are left out (`minimal`), so the key stays small
    whoever hung what on a published copy.

    Each copy is read in a home of its own, and every other key in it deleted before the export, so
    only that key's packets ever meet. Asking gpg for the fingerprint isn't enough: it exports any key
    that has it among its *subkeys* too, and anybody can make a key of their own that names someone's
    main key as its subkey; with such a key already in a home, gpg refuses to import the real one."""
    gpg, want = gpg_program(), fingerprint.upper()
    if not gpg or not want:
        return ""
    parts = [part for part in (_one_key(gpg, want, copy) for copy in copies if copy) if part]
    return _one_key(gpg, want, "".join(parts)) if len(parts) > 1 else "".join(parts)


def repo_gpg_keys(repo: str, commit: str) -> list[str]:
    """Armored keys a Trust publishes in .appkata/keys/ (one way to find an OpenPGP signer's key)."""
    out = []
    for p in git(repo, "ls-tree", "-r", "--name-only", commit, "--", ".appkata/keys/", check=False).splitlines():
        if p.endswith((".asc", ".gpg", ".pub")):
            out.append(git(repo, "show", f"{commit}:{p}", check=False))
    return [k for k in out if "BEGIN PGP PUBLIC KEY" in k]


# ---------------------------------------------------------------- following a Trust's history
@dataclass
class Authority:
    kind: str
    fingerprint: str
    key: str = ""
    enabled: bool = True
    pending: bool = False      # a new signer the user hasn't approved: still unknown (R7.6.6)


@dataclass
class Advance:
    """The result of checking new commits (R10.8)."""
    verified: str                     # the last verified commit to apply
    checks: list[Check] = field(default_factory=list)
    stopped: Check | None = None      # first commit that couldn't be accepted
    problem: str = ""                 # "" | "unsigned" | "unknown-signer" | "disabled" | "bad" | "rewritten"


def advance(repo: str, tip: str, path: str, since: str, authorities: list[Authority]) -> Advance:
    """Walk the commits that changed `path` after `since` (`commits_touching`: merged branches and
    merges too), accepting them while each is signed by an enabled Authority. The first that isn't
    stops the walk; nothing after it is applied.

    The verified commit moves only to a descendant of the one before it. Two accepted commits on
    branches that no accepted merge has joined yet are both signed, but the second isn't built on the
    first: taking it would drop the first one's change, one that may already be applied."""
    if since and not is_ancestor(repo, since, tip):
        return Advance(verified=since, problem="rewritten")
    enabled = {a.fingerprint.upper(): a for a in authorities if a.enabled and not a.pending}
    known = {a.fingerprint.upper(): a for a in authorities if not a.pending}
    gpg_keys = [a.key for a in authorities if a.kind == "gpg" and a.key]
    res = Advance(verified=since)
    for c in commits_touching(repo, tip, path, since):
        chk = check_commit(repo, c, gpg_keys)
        res.checks.append(chk)
        fpr = chk.signer.fingerprint.upper() if chk.signer else ""
        if chk.status == "good" and fpr in enabled:
            if not res.verified or is_ancestor(repo, res.verified, c):
                res.verified = c
            continue
        res.stopped = chk
        if chk.status == "unsigned":
            res.problem = "unsigned"
        elif chk.status == "good" and fpr in known:
            res.problem = "disabled"
        elif chk.status in ("good", "nokey") and fpr and fpr not in known:
            res.problem = "unknown-signer"
        else:
            res.problem = "bad"
        break
    return res
