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
import http.server
import os
import shutil
import ssl
import struct
import subprocess
import threading
import urllib.parse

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


# ---------------------------------------------------------------- Trust repositories, served (R7.6.1)
# A Trust's address is an https or ssh URL and nothing else, so no test and no demo adds one from a folder: the
# repositories a test makes are served to git over HTTPS from this computer, by git's own program for that.
# And it is a repository's root, which ends in `.git`: a test's repository is a work tree in a folder of any name,
# so its address is the folder's with `.git` after it (`address_of`), and each server reads that back to the folder.
def address_of(base: str, root: str, repository: str) -> str:
    """The address under `base` of a repository below the folder `root`: its path there, ending in `.git`."""
    rel = urllib.parse.quote(os.path.relpath(os.path.realpath(repository), root).replace(os.sep, "/"))
    return base + rel + ("" if rel.lower().endswith(".git") else ".git")


class GitServer:
    """The git repositories below the folder `root`, served over HTTPS on 127.0.0.1 by `git http-backend`,
    the program a web server runs for git, started here for each request as a web server starts it. The
    certificate is made by openssl for this server alone, in the folder `at`, and `env` is what a git needs
    in its environment to trust it. `url(repository)` is a repository's address, which ends in `.git`; a work
    tree is served as it is, so what a test commits there is what the next fetch gets.

    AppKata has no switch for this: the address is one it takes from anybody, and git is told which
    certificate to trust the way a user tells their own git."""

    def __init__(self, root: str, at: str):
        self.root = os.path.realpath(root)
        cert, key = os.path.join(at, "server.pem"), os.path.join(at, "server.key")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-subj", "/CN=AppKata tests' git server", "-addext", "subjectAltName=IP:127.0.0.1", "-days", "30",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def serve(self):
                path, _, query = self.path.partition("?")
                path = urllib.parse.unquote(path)
                # (the `.git` an address ends in, where the folder has none: `address_of`)
                folder, ending, rest = path.partition(".git/")
                if ending and not os.path.isdir(server.root + folder + ".git") and os.path.isdir(server.root + folder):
                    path = folder + "/" + rest
                size = self.headers.get("Content-Length")
                if size is not None:
                    body = self.rfile.read(int(size))
                elif "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                    body = b""
                    while True:
                        n = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                        body += self.rfile.read(n)
                        self.rfile.readline()
                        if not n:
                            break
                else:
                    body = b""
                env = {**os.environ, "GIT_PROJECT_ROOT": server.root, "GIT_HTTP_EXPORT_ALL": "1", "REQUEST_METHOD": self.command,
                       "PATH_INFO": path, "QUERY_STRING": query, "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                       "CONTENT_LENGTH": str(len(body)), "REMOTE_ADDR": "127.0.0.1", "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                       "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", "")}
                # Popen, not subprocess.run: a test that watches what AppKata runs watches `run`, and this isn't AppKata's
                ran = subprocess.Popen(["git", "http-backend"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
                out, _ = ran.communicate(body)
                head, _, answer = out.partition(b"\r\n\r\n")
                fields = [line.split(": ", 1) for line in head.decode("latin-1").split("\r\n") if ": " in line]
                status = next((value for name, value in fields if name.lower() == "status"), "200 OK")
                self.send_response(int(status.split()[0]), status.partition(" ")[2])
                for name, value in fields:
                    if name.lower() != "status":
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)
            do_GET = do_POST = serve

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.httpd.daemon_threads = True
        self.base = f"https://127.0.0.1:{self.httpd.server_address[1]}/"
        self.env = {"GIT_SSL_CAINFO": cert, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self, repository: str) -> str:
        return address_of(self.base, self.root, repository)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class GitRedirect:
    """The same answers where there is no openssl to make a certificate with (the Windows tier): git itself is
    told, in a configuration file of the test's own (`env`), to fetch `https://trust.test/<path>` from the
    folder `root`, with the setting a user has for a mirror (`url.<base>.insteadOf`). Nothing is served, and
    AppKata sees an https address like any other. A repository's address ends in `.git` and its folder need not,
    so each address `url` gives has a setting of its own, to its folder: git takes the longest that matches."""

    def __init__(self, root: str, at: str):
        self.root, self.base = os.path.realpath(root), "https://trust.test/"
        self.config = os.path.join(at, "gitconfig")
        with open(self.config, "w", encoding="utf-8") as f:
            f.write('[url "%s/"]\n\tinsteadOf = %s\n' % (self.root.replace("\\", "/"), self.base))
        self.env = {"GIT_CONFIG_GLOBAL": self.config}

    def url(self, repository: str) -> str:
        address = address_of(self.base, self.root, repository)
        with open(self.config, "a", encoding="utf-8") as f:
            f.write('[url "%s"]\n\tinsteadOf = %s\n' % (os.path.realpath(repository).replace("\\", "/"), address))
        return address

    def close(self) -> None:
        pass


def git_server(root: str, at: str):
    """What serves the repositories below `root` to the tests: a GitServer, or a GitRedirect without openssl."""
    return GitServer(root, at) if shutil.which("openssl") and os.name != "nt" else GitRedirect(root, at)
