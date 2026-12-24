"""Test and demo helpers: SSH-signed commits made without OpenSSH, by an Ed25519 signer of its own,
and OpenPGP keys and commits made with gpg.

It is here, and not in the product's packages, so that no release carries it (CR1 #449): the tests
import it as `devtools` (pytest puts this folder on the path), and scripts/demo_data.py adds the
folder itself. The signer is for tests and demo data only: its key comes straight from a seed, and
it is not constant-time. It uses sshsig's Ed25519 arithmetic and wire format, which the verifier
needs anyway."""

from __future__ import annotations

import base64
import hashlib
import os
import struct
import subprocess

from appkata_core import sshsig


def _run(repo: str, *args: str, input: bytes | None = None, env: dict | None = None) -> bytes:
    return subprocess.run(["git", "-C", repo, *args], input=input, capture_output=True, check=True,
                          env={**os.environ, **(env or {})}).stdout


def commit(repo: str, message: str, *, author: str = "Test", email: str = "test@example.com",
           ssh_seed: bytes | None = None, gpg_key: str = "", gnupghome: str = "", date: str = "") -> str:
    """Commit everything staged; sign with an Ed25519 SSH key (seed) or an OpenPGP key."""
    env = {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": author,
           "GIT_COMMITTER_EMAIL": email}
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    args = ["commit", "--quiet", "--allow-empty", "-m", message]
    if gpg_key:
        _run(repo, "-c", "gpg.format=openpgp", "-c", f"user.signingkey={gpg_key}", "commit", "--quiet", "-S",
             "--allow-empty", "-m", message, env={**env, "GNUPGHOME": gnupghome})
        return _run(repo, "rev-parse", "HEAD").decode().strip()
    _run(repo, "-c", "commit.gpgsign=false", *args, env=env)
    head = _run(repo, "rev-parse", "HEAD").decode().strip()
    if ssh_seed is None:
        return head
    raw = _run(repo, "cat-file", "commit", head)
    sig = sign_ed25519(ssh_seed, raw, "git")
    header, _, body = raw.partition(b"\n\n")
    signed = header + b"\ngpgsig " + sig.replace("\n", "\n ").encode() + b"\n\n" + body
    new = _run(repo, "hash-object", "-t", "commit", "-w", "--stdin", input=signed).decode().strip()
    _run(repo, "update-ref", "HEAD", new, head)
    return new


# ---------------------------------------------------------------- the Ed25519 signer (RFC 8032, PROTOCOL.sshsig)
def ed25519_keypair(seed: bytes) -> tuple[bytes, bytes]:
    """(seed, public key)."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little") & ((1 << 254) - 8) | (1 << 254)
    return seed, sshsig._enc(sshsig._mul(a, sshsig._B))


def ed25519_sign(seed: bytes, msg: bytes) -> bytes:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little") & ((1 << 254) - 8) | (1 << 254)
    pub = sshsig._enc(sshsig._mul(a, sshsig._B))
    r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(), "little") % sshsig._L
    rp = sshsig._enc(sshsig._mul(r, sshsig._B))
    k = int.from_bytes(hashlib.sha512(rp + pub + msg).digest(), "little") % sshsig._L
    return rp + ((r + k * a) % sshsig._L).to_bytes(32, "little")


def ed25519_pub_blob(seed: bytes) -> bytes:
    """The key as an SSH signature and a .pub file hold it."""
    return sshsig._string(b"ssh-ed25519") + sshsig._string(ed25519_keypair(seed)[1])


def sign_ed25519(seed: bytes, message: bytes, namespace: str = "git") -> str:
    """An armored SSHSIG of `message`, as `ssh-keygen -Y sign -n <namespace>` makes one."""
    string, magic = sshsig._string, sshsig.MAGIC
    signed = magic + string(namespace.encode()) + string(b"") + string(b"sha512") + string(hashlib.sha512(message).digest())
    sig = string(b"ssh-ed25519") + string(ed25519_sign(seed, signed))
    blob = magic + struct.pack(">I", 1) + string(ed25519_pub_blob(seed)) + string(namespace.encode()) + string(b"") + \
        string(b"sha512") + string(sig)
    b64 = base64.b64encode(blob).decode()
    return "\n".join([sshsig.ARMOR_BEGIN] + [b64[i:i + 70] for i in range(0, len(b64), 70)] + [sshsig.ARMOR_END])


def ssh_key_line(seed: bytes, comment: str = "") -> str:
    return sshsig.key_line(ed25519_pub_blob(seed)) + (f" {comment}" if comment else "")


def gpg_keygen(home: str, uid: str) -> tuple[str, str]:
    """(fingerprint, armored public key) of a new passphrase-less Ed25519 key in `home`."""
    os.makedirs(home, mode=0o700, exist_ok=True)
    env = {**os.environ, "GNUPGHOME": home}
    subprocess.run(["gpg", "--batch", "--quiet", "--passphrase", "", "--quick-gen-key", uid, "ed25519", "sign", "never"],
                   env=env, capture_output=True, check=True)
    out = subprocess.run(["gpg", "--batch", "--with-colons", "--list-keys", uid], env=env, capture_output=True,
                         text=True, check=True).stdout
    fpr = next(line.split(":")[9] for line in out.splitlines() if line.startswith("fpr:"))
    pub = subprocess.run(["gpg", "--batch", "--armor", "--export", fpr], env=env, capture_output=True, text=True,
                         check=True).stdout
    return fpr, pub
