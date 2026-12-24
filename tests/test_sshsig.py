"""SSH signatures as sshsig reads them (R10.7, R10.8): ones OpenSSH made, and ones nobody should accept.

The signatures under "made by OpenSSH" were made once, by OpenSSH 9.9 (`ssh-keygen -Y sign -n git`, the
call git makes for `gpg.format=ssh`), over MESSAGE with keys made for it and thrown away, so the tests
need no OpenSSH. Each key's fingerprint is what `ssh-keygen -l` printed for it. Every other signature here
is put together by the test, field by field, with nothing of sshsig's own."""

import base64
import hashlib
from dataclasses import dataclass

import pytest

from appkata_core import sshsig

MESSAGE = (b"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor Jo <jo@desk.coop> 1766534400 +0000\n"
           b"committer Jo <jo@desk.coop> 1766534400 +0000\n\nfirst\n")


@dataclass
class Made:
    """A key OpenSSH made and its signatures over MESSAGE, each under the hash (or the namespace) it was made with."""
    kind: str
    fingerprint: str
    key: str                  # the .pub file's base64, in lines
    signatures: dict

    @property
    def blob(self):
        return base64.b64decode("".join(self.key.split()))

    def signature(self, which="sha512"):
        return sshsig.ARMOR_BEGIN + self.signatures[which] + sshsig.ARMOR_END


# ---------------------------------------------------------------- made by OpenSSH
RSA_2048 = Made("ssh-rsa", "SHA256:CVxWH66baK5781yMoA24C5HTyOgEzvyZJj/rl6aTvCg", """
AAAAB3NzaC1yc2EAAAADAQABAAABAQDe3iGo1+oDGX1Y8OWSbr6MESdvxqvJ89VZmZmbGBxtY/84b81RgiHQsnQ/fmLGPimtjRK5
dsGH96LMEB8FZqcGSHqHaRyCmpRVKb6Vr5Zj/f7r8XN34bCanou8gFqe3ILOz1zxSeW0s7oHsNV69O1rGTiPI6NAczHZvq+4HNza
twMEfmxAuaD0pV4qVfBQyMn85UoMiW4QgYSaJeFApq/4aSNSEU8jOM26/40GIf1+GZkNguRDTNIfIGt17vwOZdsM+RWTyucmiq5O
GPUm6Z7ZlBReZFOg217UJ8Bet1HHAeG6PDaZW74+TT/OQXYl+BtmSuD1PDssOz186nRBjHqT
""", {
    "sha512": """
U1NIU0lHAAAAAQAAARcAAAAHc3NoLXJzYQAAAAMBAAEAAAEBAN7eIajX6gMZfVjw5ZJuvo
wRJ2/Gq8nz1VmZmZsYHG1j/zhvzVGCIdCydD9+YsY+Ka2NErl2wYf3oswQHwVmpwZIeodp
HIKalFUpvpWvlmP9/uvxc3fhsJqei7yAWp7cgs7PXPFJ5bSzugew1Xr07WsZOI8jo0BzMd
m+r7gc3Nq3AwR+bEC5oPSlXipV8FDIyfzlSgyJbhCBhJol4UCmr/hpI1IRTyM4zbr/jQYh
/X4ZmQ2C5ENM0h8ga3Xu/A5l2wz5FZPK5yaKrk4Y9SbpntmUFF5kU6DbXtQnwF63UccB4b
o8Nplbvj5NP85BdiX4G2ZK4PU8Oyw7PXzqdEGMepMAAAADZ2l0AAAAAAAAAAZzaGE1MTIA
AAEUAAAADHJzYS1zaGEyLTUxMgAAAQBvhEEARhWkwQFjHy8vZBm0AIuVDYV5kH69ZX7NeI
tSZIyYigzgi/VIQdLzI4H1iXg1lUZmk+siY/YEiJLePTOdGoiM6dYkO875qh/CdNyRh0Og
AC5/oQf1J8939Dh06wSJVFx0eceZJn4297h5AR985ModCXfOct28UkzL1KUtdRDuqgQbx/
CksQRyvAilU6FgrgUAdJAqu0V7rOv52OFQ3nINodQ/2p6D0OtrFIZo/4D+VsXWrSAFGJH6
VNV3PRmm9T4eE1X5Vr6MKAxwMaek8Nf6sRd+z60qXBeduTMn9LtYrnlXrq8BzOsKkXirzK
zGQg6pJ1LDz8GXQzah7Wf/
""",
    "sha256": """
U1NIU0lHAAAAAQAAARcAAAAHc3NoLXJzYQAAAAMBAAEAAAEBAN7eIajX6gMZfVjw5ZJuvo
wRJ2/Gq8nz1VmZmZsYHG1j/zhvzVGCIdCydD9+YsY+Ka2NErl2wYf3oswQHwVmpwZIeodp
HIKalFUpvpWvlmP9/uvxc3fhsJqei7yAWp7cgs7PXPFJ5bSzugew1Xr07WsZOI8jo0BzMd
m+r7gc3Nq3AwR+bEC5oPSlXipV8FDIyfzlSgyJbhCBhJol4UCmr/hpI1IRTyM4zbr/jQYh
/X4ZmQ2C5ENM0h8ga3Xu/A5l2wz5FZPK5yaKrk4Y9SbpntmUFF5kU6DbXtQnwF63UccB4b
o8Nplbvj5NP85BdiX4G2ZK4PU8Oyw7PXzqdEGMepMAAAADZ2l0AAAAAAAAAAZzaGEyNTYA
AAEUAAAADHJzYS1zaGEyLTUxMgAAAQBYNuHsTvTtMO6AbcguQIQIhlxiXXT0DLp0g1xitC
bt0S/xsLCZvxTwAvfboOzC62dppFz0Ppg7zWDWHEk0BJ9sw1ISi1mZRWzx3YGBk9evcPUq
2Vdshii+LErTTkvMJTEm+JhRPsQuCoSyuSII2QHkev9zPgh/RWgvNFT/cQcSwmVSsoebKd
AyengeEfFnWXcbnPmbPVBZzdLpasyNbvU4paAwg0TMYipZDrlKE2tRhWW1MjK8qph5SMt/
oliOqbrCjqiZUkFmr2+L/HjU93c9AmWCzBnPguBYXKSTB4GELCkkS4gSeheIQNwGqGolag
pXSsYbZ3Bccv9pT9B6ng2q
""",
})

RSA_3072 = Made("ssh-rsa", "SHA256:629RMW5vQRBn7zKA5ecONNeRCJvx0SW85uGisgJy6UE", """
AAAAB3NzaC1yc2EAAAADAQABAAABgQDSurPbnTEAEi+ApSnBfeVFZMutI4Uo7ve2PStsUhm4fhyFkjouAXJpj2XPMd1H/GTVcCID
y2DTfkrtaFJJr1lc7vUfSws1i8a4L0GUV/OSZ4bpKySAuJcUrQRnSo3B0FepQ/nP3+cEXdN2VVKhMkPCaS8dQR3EMip29OgTD6Pl
UPMZQrmciKQbjNZaQXZ08yyFp1yGwb73/sN6JyAh7A7RNBGkVqNBU1HmnQEB7OEUz6DYNDynQVHYvH9YQkRpvofNPiRh1+8mPB6i
acdq+Bbi9KVfubX0EWqtWtvTGe00yRed24+Xjs0tRzVJFfr9WOwe7AfEHFcUnsoxxW+6yHn2lELBL+Jm9B+s2joqTUOM+uhWdwKp
KpTXGqGhLkfV+61sKQBCBtRsJY/Vr1s0H5G0z0KdG8vsRsRplaNaMke9vy9bxve4m+T7NPgg3cZP7/rxvEo2vO6CJpBBGBXtNS8h
i0IZIO2t82DjAcUirFmlMSl5OjJeMz46YHBi1hkAi5s=
""", {
    "sha512": """
U1NIU0lHAAAAAQAAAZcAAAAHc3NoLXJzYQAAAAMBAAEAAAGBANK6s9udMQASL4ClKcF95U
Vky60jhSju97Y9K2xSGbh+HIWSOi4BcmmPZc8x3Uf8ZNVwIgPLYNN+Su1oUkmvWVzu9R9L
CzWLxrgvQZRX85JnhukrJIC4lxStBGdKjcHQV6lD+c/f5wRd03ZVUqEyQ8JpLx1BHcQyKn
b06BMPo+VQ8xlCuZyIpBuM1lpBdnTzLIWnXIbBvvf+w3onICHsDtE0EaRWo0FTUeadAQHs
4RTPoNg0PKdBUdi8f1hCRGm+h80+JGHX7yY8HqJpx2r4FuL0pV+5tfQRaq1a29MZ7TTJF5
3bj5eOzS1HNUkV+v1Y7B7sB8QcVxSeyjHFb7rIefaUQsEv4mb0H6zaOipNQ4z66FZ3Aqkq
lNcaoaEuR9X7rWwpAEIG1Gwlj9WvWzQfkbTPQp0by+xGxGmVo1oyR72/L1vG97ib5Ps0+C
Ddxk/v+vG8Sja87oImkEEYFe01LyGLQhkg7a3zYOMBxSKsWaUxKXk6Ml4zPjpgcGLWGQCL
mwAAAANnaXQAAAAAAAAABnNoYTUxMgAAAZQAAAAMcnNhLXNoYTItNTEyAAABgKapWOq7dQ
unnb2X+5ipHalLZgzVh15PamhcM109npPX2efquLuM8Xv96pMP5p2yioU4iws6WmGGNKGu
19FctkP2NmrvyI6htdYgO8kPI+qTq7zsVJ09tYixkOx9HIaEo7/gGCIUwb5j75teu+sq+K
glAZB3jBOMGxBgiT2Km38840bqc19q8i3gGLyPrBiolhntzAZVFo/dvcwnFGYNnXU5WWD/
E5hLTOoTifnrx2WUUgmMKOUQFc/hUz3pwdFbN2omONhmiLKUJThTcrR+ZfjnITkhzQxSFW
k8tlDVod+pMDiq+fprGvP0uViGJTXHSu06vGIE/0INiiCOEHLxgB+X/Ryy12JsVB20eMA6
dVtUM3GrNvfGevx6A7ADY8EYEKdwfeWxmj08ZevTM0dGKww3w54JS00is2ZoZj+Pvs5foj
yc0dge62fQ31hIOeidJ4AG45V8gyGp7m3w++9LINMySzU1gl0NgOcnXtRnJmyDOXVNgHFe
JuQQHidSDDsxkQ==
""",
})

RSA_4096 = Made("ssh-rsa", "SHA256:NO3nkmfuxuco8H4N3h5fERK5r8xKdapPbdqmmUUJ7Gc", """
AAAAB3NzaC1yc2EAAAADAQABAAACAQDIEN3HD3SV3YvwtxSwEi4kgHo5tyx6JHCbEmCi4AAKuKO7vQuRoMZMYOWJp4MqwqbLSPcL
bxlJRirBxHvmAa0crMqwj3SQpqK/qCRUki1D+RecNlVkuN0Mx71Xc3+sScFmI6govP4XGx9tbeNJ/i/UYB96yPEHskn+pBIzkMBY
NQmIbKLAoh350tQ+r7Lse4vXxdBWMfY8HHtkGHspt7GgBiqIiIv68YCYfYt7U6IQEAzCmB5D7gxsKIVYYCgV1K2PETNhInt5DJSg
ILKOctlWe42uHuWjMZQq1EbA2ky1pY4wnlWntrZOdQlWhkDEms4zefUUe7UhXOsn6rkiIAuUHg1kUbPvebpC/05zfF7zBlusc1Zp
InEr+IbZt9OWqDI3btF+DKswoO0W8FDH3Hnsj63zI6RE1qnJxBYclAnY4J+QifTJtNcX5W1E20ovSP+3HY4F49GFBF5epsuigxB7
gYMzLZ8VkCuh5wmp127S97r2ffJOyMPaenjm4pH/pyATLrNtCWYhCuU9hxOpFIVXUOPQGqyW8xkbTcTTQx/aTmOm7S/ghPw+7pWT
U1/c72h+IZgPQB6g8X5Pi5ZaDQGyVHWfND5b0k9f6YujOxnFOzrMZ/gdPn+1Mhv+irCWrM2N5n6WIU2m7PxdNkoC4Rdksk9b5AvZ
dtfTrF6L5uUbJQ==
""", {
    "sha512": """
U1NIU0lHAAAAAQAAAhcAAAAHc3NoLXJzYQAAAAMBAAEAAAIBAMgQ3ccPdJXdi/C3FLASLi
SAejm3LHokcJsSYKLgAAq4o7u9C5Ggxkxg5YmngyrCpstI9wtvGUlGKsHEe+YBrRysyrCP
dJCmor+oJFSSLUP5F5w2VWS43QzHvVdzf6xJwWYjqCi8/hcbH21t40n+L9RgH3rI8QeySf
6kEjOQwFg1CYhsosCiHfnS1D6vsux7i9fF0FYx9jwce2QYeym3saAGKoiIi/rxgJh9i3tT
ohAQDMKYHkPuDGwohVhgKBXUrY8RM2Eie3kMlKAgso5y2VZ7ja4e5aMxlCrURsDaTLWljj
CeVae2tk51CVaGQMSazjN59RR7tSFc6yfquSIgC5QeDWRRs+95ukL/TnN8XvMGW6xzVmki
cSv4htm305aoMjdu0X4MqzCg7RbwUMfceeyPrfMjpETWqcnEFhyUCdjgn5CJ9Mm01xflbU
TbSi9I/7cdjgXj0YUEXl6my6KDEHuBgzMtnxWQK6HnCanXbtL3uvZ98k7Iw9p6eObikf+n
IBMus20JZiEK5T2HE6kUhVdQ49AarJbzGRtNxNNDH9pOY6btL+CE/D7ulZNTX9zvaH4hmA
9AHqDxfk+LlloNAbJUdZ80PlvST1/pi6M7GcU7Osxn+B0+f7UyG/6KsJaszY3mfpYhTabs
/F02SgLhF2SyT1vkC9l219OsXovm5RslAAAAA2dpdAAAAAAAAAAGc2hhNTEyAAACFAAAAA
xyc2Etc2hhMi01MTIAAAIARBve5letly+vhK2MqbZgpwEpg7KcAFF6AvsdlGBYPEtaqKep
ii7Nq4Br1j9adOfrbmxgrRHUFJrbqQg9xlmIi0bbPpkQ5q2rUaHMkS4J2MEaH/C5/bBkJp
WGqUBcqnpd5F9bQP5+Flp10voUM2bY/02EkuXyJZP82kzGDe98yf0bS78CMHx8WbNAhw9y
EFyQrRDveDLzU2TaMAa3QeUFagiVQMD7c0zJOBft+6bMxHeqFlxTvV8Ahxrp4D7fRu1S3c
68gKazeA00QCk9QUkxugIm28gThVnFVTcuVzl7ejME6ewe0On1P/D85Z6BNjWXkpajIQGS
apHKWpLhoJ7CSfRwvnABIvMM/15fn7HhJQWahAkVPGIur/lnNOF8J3wTXs/hMhlInlgUMB
l59mY8aRZfMtPyJcGtRBIaDmUuTvhqWv1XGatjrqlY60IzfYaNtkCN2I/DnrHxt/BbTVWL
Q1aN36J7jgIcReC/4499KTh5R3OM0SWTFRr6wEN9OaL0DATrxpeuyKBBDkzP4uqn4b6ad+
lh2B++UrDwEpFY12FSoWLwsldpvr0aesFUyB9yu30L/EpmL4Yf3orr2p6yL+iJY94DAyY/
bZgqm8X0VySq/L0fy8iwObv/3QhonNN6UY3VMvluFE/tn2uIYEIr4qtOsA4hnHfpjXN6ZX
aH/2M=
""",
})


# ---------------------------------------------------------------- a signature's fields (PROTOCOL.sshsig)
def string(b):
    return len(b).to_bytes(4, "big") + b


def mpint(n):
    return string(n.to_bytes(n.bit_length() // 8 + 1, "big"))


def armor(blob):
    b64 = base64.b64encode(blob).decode()
    return "\n".join([sshsig.ARMOR_BEGIN, *(b64[i:i + 70] for i in range(0, len(b64), 70)), sshsig.ARMOR_END])


def signed_data(message, namespace=b"git", hash_name="sha512"):
    """What an SSH signature of `message` is a signature of."""
    return b"SSHSIG" + string(namespace) + string(b"") + string(hash_name.encode()) + string(hashlib.new(hash_name, message).digest())


def signature_of(key, signature_type, signature, namespace=b"git", hash_name="sha512"):
    return armor(b"SSHSIG" + (1).to_bytes(4, "big") + string(key) + string(namespace) + string(b"") + string(hash_name.encode())
                 + string(string(signature_type) + string(signature)))


# ---------------------------------------------------------------- RSA signatures (CR1 #230)
DIGEST_INFO = {"sha256": "3031300d060960864801650304020105000420", "sha512": "3051300d060960864801650304020305000440"}    # RFC 8017, 9.2


def padded(size, data, hash_name):
    """What an RSA signature of `data` is when raised to the key's exponent (PKCS #1 v1.5), for a key of `size` bytes."""
    t = bytes.fromhex(DIGEST_INFO[hash_name]) + hashlib.new(hash_name, data).digest()
    return int.from_bytes(b"\x00\x01" + b"\xff" * (size - len(t) - 3) + b"\x00" + t, "big")


def rsa_signature(e, n, s, signature_type="rsa-sha2-512", size=0):
    """The signature `s`, a number, under the key (e, n): as long as the key, as RSA's are, or of `size` bytes."""
    return signature_of(string(b"ssh-rsa") + mpint(e) + mpint(n), signature_type.encode(),
                        s.to_bytes(size or (n.bit_length() + 7) // 8, "big"))


def cube_root(n):
    x = 1 << -(-n.bit_length() // 3)
    while True:
        y = (2 * x + n // (x * x)) // 3
        if y >= x:
            return x
        x = y


def key_of_bits(bits, message=MESSAGE):
    """(n, s): an RSA "key" of exactly `bits` bits with the exponent 3, and a signature of `message` that verifies
    with it. Nobody holds a private key for it: n is s cubed less what the signature must come to, so s cubed
    comes to that. A signature proves only that it goes with the key inside it, and that key can be anything."""
    em = padded((bits + 7) // 8, signed_data(message), "sha512")
    s = cube_root((1 << (bits - 1)) + em) + 1
    n = s ** 3 - em
    assert n.bit_length() == bits and pow(s, 3, n) == em
    return n, s


PRIME = 2 ** 2203 - 1         # a Mersenne prime: as an RSA "key" of 2203 bits, a signature can be made for any exponent


def root(e, signature_type="rsa-sha2-512"):
    """The number that, raised to `e`, is MESSAGE's signature under the key (e, PRIME)."""
    em = padded((PRIME.bit_length() + 7) // 8, signed_data(MESSAGE), "sha" + signature_type[-3:])
    s = pow(em, pow(e, -1, PRIME - 1), PRIME)
    assert pow(s, e, PRIME) == em
    return s


def signed_with_exponent(e, signature_type="rsa-sha2-512"):
    return rsa_signature(e, PRIME, root(e, signature_type), signature_type)


@pytest.mark.parametrize("made", [RSA_2048, RSA_3072, RSA_4096], ids=["2048 bits", "3072 bits", "4096 bits"])
def test_an_rsa_signature_made_by_openssh_verifies(made):
    for which in made.signatures:
        blob = sshsig.verify(made.signature(which), MESSAGE, "git")
        assert blob == made.blob and sshsig.fingerprint(blob) == made.fingerprint, which
        assert sshsig.key_line(blob) == "ssh-rsa " + "".join(made.key.split())
        with pytest.raises(sshsig.SshSigError, match="doesn't match"):
            sshsig.verify(made.signature(which), MESSAGE + b"more", "git")


@pytest.mark.parametrize("bits", [2048, 4096, 16384])
def test_an_rsa_key_of_a_size_openssh_takes_is_verified(bits):
    n, s = key_of_bits(bits)
    blob = sshsig.verify(rsa_signature(3, n, s), MESSAGE, "git")
    assert blob == string(b"ssh-rsa") + mpint(3) + mpint(n)
    with pytest.raises(sshsig.SshSigError, match="doesn't match"):
        sshsig.verify(rsa_signature(3, n, s + 1), MESSAGE, "git")


@pytest.mark.parametrize("bits", [16385, 16392, 32768, 262144])
def test_an_rsa_key_larger_than_openssh_takes_is_refused_before_it_is_used(bits):
    # CR1 #230: the key is the signature's own, so its size was its writer's choice, and so was the time the
    # check took: hours for one commit, in every follower's Sync. These signatures verified, each with its key
    n, s = key_of_bits(bits)
    with pytest.raises(sshsig.SshSigError, match=f"an RSA key of {bits} bits isn't accepted"):
        sshsig.verify(rsa_signature(3, n, s), MESSAGE, "git")


@pytest.mark.parametrize("bits", [1024, 2040, 2047])
def test_an_rsa_key_smaller_than_2048_bits_is_refused(bits):
    n, s = key_of_bits(bits)
    with pytest.raises(sshsig.SshSigError, match=f"an RSA key of {bits} bits isn't accepted"):
        sshsig.verify(rsa_signature(3, n, s), MESSAGE, "git")


@pytest.mark.parametrize("e", [5, 17, 65537, 2 ** 32 - 5], ids=str)        # 3 is key_of_bits's
@pytest.mark.parametrize("signature_type", ["rsa-sha2-512", "rsa-sha2-256"])
def test_an_rsa_exponent_keys_have_is_verified(e, signature_type):
    signature = signed_with_exponent(e, signature_type)
    blob = sshsig.verify(signature, MESSAGE, "git")
    assert blob == string(b"ssh-rsa") + mpint(e) + mpint(PRIME)
    with pytest.raises(sshsig.SshSigError, match="doesn't match"):
        sshsig.verify(signature, MESSAGE + b"more", "git")
    other = "rsa-sha2-256" if signature_type == "rsa-sha2-512" else "rsa-sha2-512"       # the hash is the one the type names
    with pytest.raises(sshsig.SshSigError, match="doesn't match"):
        sshsig.verify(rsa_signature(e, PRIME, root(e, signature_type), other), MESSAGE, "git")


@pytest.mark.parametrize("e", [2 ** 32 + 15, 2 ** 64 + 13, 2 ** 2202 + 3], ids=["33 bits", "65 bits", "2203 bits"])
def test_an_rsa_exponent_longer_than_32_bits_is_refused_before_it_is_used(e):
    # the other half of the cost: these signatures verified too, each with its key
    with pytest.raises(sshsig.SshSigError, match="the RSA key's exponent isn't accepted"):
        sshsig.verify(signed_with_exponent(e), MESSAGE, "git")


def test_an_rsa_exponent_of_one_is_refused():
    # with it a "signature" is the padded hash itself: one that verified with any number as the key, no key held
    em = padded((PRIME.bit_length() + 7) // 8, signed_data(MESSAGE), "sha512")
    with pytest.raises(sshsig.SshSigError, match="the RSA key's exponent isn't accepted"):
        sshsig.verify(rsa_signature(1, PRIME, em), MESSAGE, "git")


@pytest.mark.parametrize("e", [0, 2, 4, 65536], ids=str)
def test_an_rsa_exponent_no_key_has_is_refused(e):
    with pytest.raises(sshsig.SshSigError, match="the RSA key's exponent isn't accepted"):
        sshsig.verify(rsa_signature(e, PRIME, 12345), MESSAGE, "git")


def test_the_findings_own_signature_is_refused_at_once(monkeypatch):
    # a modulus of 16,384 bits with an exponent as long, and any bytes as the signature: six seconds in one
    # `pow` before it was said not to match, and seven times that for each doubling
    n, e = (1 << 16383) + 12345, (1 << 16383) + 1
    monkeypatch.setattr(sshsig, "pow", lambda *a: pytest.fail("the key was used"), raising=False)
    with pytest.raises(sshsig.SshSigError, match="the RSA key's exponent isn't accepted"):
        sshsig.verify(rsa_signature(e, n, 12345), MESSAGE, "git")


def test_an_rsa_signature_is_one_number_in_one_form():
    s = root(65537)
    assert sshsig.verify(rsa_signature(65537, PRIME, s), MESSAGE, "git")
    for same, size in ((s + PRIME, 0), (s, 275 if s.bit_length() <= 2200 else 277), (s, 277)):
        # the number with the key added to it comes to the same, and so does one with more or fewer bytes in front
        with pytest.raises(sshsig.SshSigError, match="doesn't match"):
            sshsig.verify(rsa_signature(65537, PRIME, same, size=size), MESSAGE, "git")
