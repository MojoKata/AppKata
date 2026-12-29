"""SSH signatures (git's gpg.format=ssh) verified in pure Python (R10.7), so a Trust's checks don't
depend on the installed OpenSSH (ssh-keygen -Y needs 8.2+, and Windows 10 ships an older one).

Supports ssh-ed25519, rsa-sha2-256/512 and ecdsa-sha2-nistp256 (PROTOCOL.sshsig). This module only
verifies: nothing in it signs or takes a private key.
"""

from __future__ import annotations

import base64
import hashlib
import struct

ARMOR_BEGIN = "-----BEGIN SSH SIGNATURE-----"
ARMOR_END = "-----END SSH SIGNATURE-----"
MAGIC = b"SSHSIG"


class SshSigError(ValueError):
    """Why a signature isn't accepted. Every way a signature can fail to be read ends in one: its
    bytes are whatever the commit's writer chose, and an error of another kind was caught by nobody
    and ended the whole Sync (CR1 #229)."""


# What a signature that can't be read at all is refused with, whatever makes it so: cut short, anywhere, or not what
# its format asks (R10.8, which lists this reason). One cut short said "truncated SSH signature" and an armour
# without one of its lines "not an SSH signature", texts R10.8 doesn't have (#1038's review, P1-6).
UNREADABLE = "the signature can't be read"


# ---------------------------------------------------------------- wire format
def _string(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b


class _Reader:
    def __init__(self, data: bytes):
        self.d, self.i = data, 0

    def take(self, n: int) -> bytes:
        if self.i + n > len(self.d):
            raise SshSigError(UNREADABLE)
        out = self.d[self.i:self.i + n]
        self.i += n
        return out

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def string(self) -> bytes:
        return self.take(self.u32())

    def mpint(self) -> int:
        return int.from_bytes(self.string(), "big", signed=False)

    def text(self) -> str:
        """A string that is a name: a key type, a namespace, a hash."""
        try:
            return self.string().decode()
        except UnicodeDecodeError:
            raise SshSigError(UNREADABLE) from None

    def number(self) -> int:
        """A number that isn't negative, written the one way an mpint is (RFC 4251, 5): no byte more than
        it needs (none at all for zero), but a zero byte first where its own first bit is set. `mpint`
        takes the other ways too, for a signature's numbers; a key's numbers are read with this, so
        one key has one blob (`_key`)."""
        b = self.string()
        if b and (b[0] & 0x80 or (b[0] == 0 and (len(b) == 1 or not b[1] & 0x80))):
            raise SshSigError(UNREADABLE)
        return int.from_bytes(b, "big")

    def end(self) -> None:
        """Nothing follows the last field: bytes no check reads are refused (CR1 #840)."""
        if self.i != len(self.d):
            raise SshSigError(UNREADABLE)


def fingerprint(pubkey_blob: bytes) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(pubkey_blob).digest()).decode().rstrip("=")


def key_line(pubkey_blob: bytes) -> str:
    kind = _Reader(pubkey_blob).text()
    return f"{kind} {base64.b64encode(pubkey_blob).decode()}"


def blob_from_line(line: str) -> bytes:
    parts = line.split()
    return base64.b64decode(parts[1] if len(parts) > 1 else parts[0])


# ---------------------------------------------------------------- ed25519 (RFC 8032)
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * _I % _P
    if x % 2:
        x = _P - x
    return x


_BY = 4 * pow(5, _P - 2, _P) % _P
_B = (_xrecover(_BY), _BY, 1, _xrecover(_BY) * _BY % _P)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = t1 * 2 * _D * t2 % _P
    dd = z1 * 2 * z2 % _P
    e, f, g, h = b - a, dd - c, dd + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s: int, p):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _enc(p) -> bytes:
    x, y, z, _ = p
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _dec(s: bytes):
    if len(s) != 32:
        raise SshSigError("bad ed25519 point")
    y = int.from_bytes(s, "little") & ((1 << 255) - 1)
    if y >= _P:
        raise SshSigError("bad ed25519 point")
    x = _xrecover(y)
    if (x & 1) != (s[31] >> 7):
        if x == 0:                 # RFC 8032, 5.1.3: zero has no other sign, so the point has this one form
            raise SshSigError("bad ed25519 point")
        x = _P - x
    p = (x, y, 1, x * y % _P)
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _P:
        raise SshSigError("point not on curve")
    return p


def _eq(p, q) -> bool:
    x1, y1, z1, _ = p
    x2, y2, z2, _ = q
    return (x1 * z2 - x2 * z1) % _P == 0 and (y1 * z2 - y2 * z1) % _P == 0


# The y of the curve's eight points of small order: (0, 1), (0, -1), the two with y = 0, and the four of order 8.
# A key is a point of the large subgroup; one of these eight is nobody's key, and a signature anyone can write
# verifies with it for one message in eight, or for every message (the point (0, 1) and a zero). OpenSSH takes
# them, and so did this: such a "key" could be offered as a new signer (#839's review, CR1 #840's rest; the
# owner's decision 3).
_SMALL_ORDER_Y = frozenset({0, 1, _P - 1,
                            int.from_bytes(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little"),
                            int.from_bytes(bytes.fromhex("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"), "little")})


def ed25519_small_order(pub: bytes) -> bool:
    """Whether 32 bytes are one of the eight points of small order, in any way of writing one: with the sign
    bit either way (a y stands for two points, or for one whose x is zero), and with y written as itself
    plus the prime, which still fits for 0 and 1."""
    return len(pub) == 32 and (int.from_bytes(pub, "little") & ((1 << 255) - 1)) % _P in _SMALL_ORDER_Y


def ed25519_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(sig) != 64:
        return False
    try:
        a, r = _dec(pub), _dec(sig[:32])
    except SshSigError:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _L
    return _eq(_mul(s, _B), _add(r, _mul(h, a)))


# ---------------------------------------------------------------- rsa, ecdsa p-256
_DIGEST_INFO = {"sha256": bytes.fromhex("3031300d060960864801650304020105000420"),
                "sha512": bytes.fromhex("3051300d060960864801650304020305000440")}


# The key a signature is checked with is the one inside it, so its size is its writer's choice, and
# so was the cost of the `pow` below, which grows with the modulus times the exponent: one commit
# with a made-up key of a few hundred kilobits kept every follower's Sync in it for hours (CR1 #230).
# The modulus is held to what OpenSSH takes (SSH_RSA_MINIMUM_MODULUS_SIZE is lower, 1024; its
# maximum is this one), and the exponent to 32 bits, as keys have (65537 nearly always): odd and
# over 1, since with 1 a "signature" is the padded hash itself, whatever the modulus.
RSA_MIN_BITS, RSA_MAX_BITS, RSA_EXPONENT_BITS = 2048, 16384, 32


def _rsa_verify(e: int, n: int, msg: bytes, sig: bytes, hname: str) -> bool:
    bits = n.bit_length()
    if not RSA_MIN_BITS <= bits <= RSA_MAX_BITS:
        raise SshSigError(f"RSA key must be {RSA_MIN_BITS} to {RSA_MAX_BITS} bits")
    if e < 3 or e % 2 == 0 or e.bit_length() > RSA_EXPONENT_BITS:
        raise SshSigError(f"the RSA key's exponent must be odd, 3 or more, and {RSA_EXPONENT_BITS} bits at most")
    k = (bits + 7) // 8
    s = int.from_bytes(sig, "big")
    if len(sig) != k or s >= n:        # one signature has one form: as long as the key, and a number below it
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = _DIGEST_INFO[hname] + hashlib.new(hname, msg).digest()
    return em == b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


_P256 = (0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff,
         0xffffffff00000001000000000000000000000000fffffffffffffffffffffffc,
         0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b,
         0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
         0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5,
         0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551)


def _ec_add(p1, p2, pm):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    (x1, y1), (x2, y2) = p1, p2
    if x1 == x2 and (y1 + y2) % pm == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 - 3) * pow(2 * y1, pm - 2, pm) % pm
    else:
        lam = (y2 - y1) * pow(x2 - x1, pm - 2, pm) % pm
    x3 = (lam * lam - x1 - x2) % pm
    return (x3, (lam * (x1 - x3) - y1) % pm)


def _ec_mul(k, pt, pm):
    acc = None
    while k:
        if k & 1:
            acc = _ec_add(acc, pt, pm)
        pt = _ec_add(pt, pt, pm)
        k >>= 1
    return acc


def _p256_verify(q: bytes, msg: bytes, r: int, s: int) -> bool:
    pm, _, b, gx, gy, n = _P256
    if len(q) != 65 or q[0] != 4 or not (0 < r < n and 0 < s < n):
        return False
    qx, qy = int.from_bytes(q[1:33], "big"), int.from_bytes(q[33:], "big")
    # a coordinate is a number below the prime: one above it would be the same point written again
    if qx >= pm or qy >= pm or (qy * qy - (qx ** 3 - 3 * qx + b)) % pm:
        return False
    z = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, n - 2, n)
    pt = _ec_add(_ec_mul(z * w % n, (gx, gy), pm), _ec_mul(r * w % n, (qx, qy), pm), pm)
    return pt is not None and pt[0] % n == r


# ---------------------------------------------------------------- SSHSIG
def parse_armor(armored: str) -> bytes:
    body = armored.strip()
    if ARMOR_BEGIN not in body or ARMOR_END not in body:
        raise SshSigError(UNREADABLE)
    inner = body.split(ARMOR_BEGIN, 1)[1].split(ARMOR_END, 1)[0]
    try:
        return base64.b64decode("".join(inner.split()), validate=True)
    except ValueError:             # binascii.Error: a length base64 can't have, a character it doesn't use
        raise SshSigError(UNREADABLE) from None


# The key types that are checked (R10.7), and the signature types that go with each
SIGNATURE_TYPES = {"ssh-ed25519": ("ssh-ed25519",), "ssh-rsa": ("rsa-sha2-256", "rsa-sha2-512"),
                   "ecdsa-sha2-nistp256": ("ecdsa-sha2-nistp256",)}


# The reasons that say what works, and quote nothing of the signature (R7.6.1, which lists their texts; R5.5.2):
# these three, and the four written where they are raised, for a signature type that doesn't go with its key
# type, an RSA key's size and its exponent, and the namespace. A signature that can't be read at all has UNREADABLE (R10.8).
# A signature's names and numbers are its writer's, whoever pushed the commit, of any length and with any
# characters, and a reason goes into Add trust's message, a Trust's stored problem and an import's. They quoted
# the value refused ("unsupported key type <x>", "unsupported hash <x>"): a key type of 3,000,000 characters
# was a message as long, and a line break in one started a line (CR1 #971).
VERSION = "SSH signature version must be 1"
KEY_TYPE = "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256"
HASH = "hash must be sha256 or sha512"


def _key(pub: bytes) -> tuple[str, tuple]:
    """A key blob's type and its fields, read strictly; no fields for a type that isn't checked.

    A signer is known by the fingerprint of the key blob inside the signature, so a key must have one
    blob and no more. Read loosely, a commit an Authority signed verified again with the same key
    written another way (another curve name in an ECDSA key, bytes after the last field, an RSA number
    with zero bytes before it), as a key no Authority holds: a disabled Authority's commit came back as
    a new signer to approve (CR1 #840). Whatever isn't written the one way OpenSSH writes it is a
    signature that can't be read."""
    k = _Reader(pub)
    kind = k.text()
    if kind == "ssh-ed25519":
        parts = (k.string(),)
        if ed25519_small_order(parts[0]):         # no key: a signature that names one can't be read, and names nobody
            raise SshSigError(UNREADABLE)
    elif kind == "ssh-rsa":
        parts = (k.number(), k.number())
    elif kind == "ecdsa-sha2-nistp256":
        if k.string() != b"nistp256":             # the curve's name, once more: the key's type has said it
            raise SshSigError(UNREADABLE)
        parts = (k.string(),)
    else:
        return kind, ()
    k.end()
    return kind, parts


def _opened(armored: str) -> _Reader:
    """A signature's reader, after its first bytes and its version: what `verify` and `signer_blob` both read first,
    here once so that the two can't differ. Each cause has its own reason. One that doesn't start with SSHSIG isn't
    what its format asks and can't be read (R10.8): its version was never read, and both causes were told the
    version's reason (#1038's review, P1-1). Only a version that was read and isn't 1 is told what works (R7.6.1)."""
    r = _Reader(parse_armor(armored))
    if r.take(6) != MAGIC:
        raise SshSigError(UNREADABLE)
    if r.u32() != 1:
        raise SshSigError(VERSION)
    return r


def signer_blob(armored: str) -> bytes:
    """The public key blob embedded in a signature (who claims to have signed): of a signature that
    didn't verify too, but only a key that can be read (`_key`)."""
    r = _opened(armored)
    pub = r.string()
    _key(pub)
    return pub


def verify(armored: str, message: bytes, namespace: str = "git") -> bytes:
    """Verify an SSHSIG over `message`; return the signer's public key blob. Raises SshSigError."""
    r = _opened(armored)
    pub = r.string()
    ns = r.text()
    reserved = r.string()
    halg = r.text()
    sigwrap = _Reader(r.string())
    r.end()
    if ns != namespace:
        raise SshSigError(f"namespace must be {namespace}")
    if halg not in ("sha256", "sha512"):
        raise SshSigError(HASH)
    signed = MAGIC + _string(ns.encode()) + _string(reserved) + _string(halg.encode()) + \
        _string(hashlib.new(halg, message).digest())
    sig_alg = sigwrap.text()
    sig = sigwrap.string()
    sigwrap.end()
    key_alg, key = _key(pub)
    # Two causes, each said as itself: a key type that isn't checked, and a signature type that doesn't
    # go with a key type that is. Both were "unsupported key type <the key's>", so an ssh-rsa key with
    # an ssh-rsa (SHA-1) signature was refused for a key type that is read and accepted (#1025's
    # review, P1-8).
    if key_alg not in SIGNATURE_TYPES:
        raise SshSigError(KEY_TYPE)
    if sig_alg not in SIGNATURE_TYPES[key_alg]:
        raise SshSigError(f"signature type must be {' or '.join(SIGNATURE_TYPES[key_alg])} for an {key_alg} key")
    if key_alg == "ssh-ed25519":
        ok = ed25519_verify(key[0], signed, sig)
    elif key_alg == "ssh-rsa":
        ok = _rsa_verify(key[0], key[1], signed, sig, "sha256" if sig_alg.endswith("256") else "sha512")
    else:
        sr = _Reader(sig)
        numbers = sr.mpint(), sr.mpint()
        sr.end()
        ok = _p256_verify(key[0], signed, *numbers)
    if not ok:
        raise SshSigError("the signature doesn't match")
    return pub
