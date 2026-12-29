"""SSH signatures as sshsig reads them (R10.7, R10.8): ones OpenSSH made, and ones nobody should accept.

The signatures under "made by OpenSSH" were made once, by OpenSSH 9.9 (`ssh-keygen -Y sign -n git`, the
call git makes for `gpg.format=ssh`), over MESSAGE with keys made for it and thrown away, so the tests
need no OpenSSH. Each key's fingerprint is what `ssh-keygen -l` printed for it. Every other signature here
is put together by the test, field by field, with nothing of sshsig's own."""

import base64
import hashlib
import inspect
import subprocess
from dataclasses import dataclass

import pytest

import devtools
import reqdocs
from appkata_core import gitsig, sshsig

MESSAGE = (b"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor Jo <jo@desk.coop> 1766534400 +0000\n"
           b"committer Jo <jo@desk.coop> 1766534400 +0000\n\nfirst\n")


@dataclass
class Made:
    """A key OpenSSH made and its signatures over MESSAGE, each under the hash it was made with (`-O hashalg=`), or
    the namespace where that isn't git's."""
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
ED25519 = Made("ssh-ed25519", "SHA256:acN1Pb4M+nKCXPap/1EPs/XokxQ+p1avsZsX2Qc7MBs", """
AAAAC3NzaC1lZDI1NTE5AAAAIBoU4mjRAzGLnuJ1u7i5Jrt29e4bfAklXgElO8qdThwX
""", {
    "sha512": """
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgGhTiaNEDMYue4nW7uLkmu3b17h
t8CSVeASU7yp1OHBcAAAADZ2l0AAAAAAAAAAZzaGE1MTIAAABTAAAAC3NzaC1lZDI1NTE5
AAAAQO2cZIunh+XK2hl/osH2F9oDZtWe83HREOeCNdxQQ/tvxV7hUpwEW+0zed8HEkyFUu
XAwXnKeKIt5tgTRGDR2g0=
""",
    "sha256": """
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgGhTiaNEDMYue4nW7uLkmu3b17h
t8CSVeASU7yp1OHBcAAAADZ2l0AAAAAAAAAAZzaGEyNTYAAABTAAAAC3NzaC1lZDI1NTE5
AAAAQOlBwizRq2L5+pbdMpFXhrcJWc9PWxK2lCg76gNeBmiNCujO9RknczXg5vJ3gZETCZ
MjxJMeyK3BYmkv3UaR+Qo=
""",
    "file": """
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAgGhTiaNEDMYue4nW7uLkmu3b17h
t8CSVeASU7yp1OHBcAAAAEZmlsZQAAAAAAAAAGc2hhNTEyAAAAUwAAAAtzc2gtZWQyNTUx
OQAAAED3X2UVhYXv+rpK6Y/6uiJ9G7VymL3ynf3bb3ApGyTV7/ERzt24rsOJZbU5qtz88K
KmSkNlXQWB23ZgQX2jYssH
""",
})

P256 = Made("ecdsa-sha2-nistp256", "SHA256:Bfi+OUI/xfYzoay9fVlp7l2glfDkYVp/oki8cYElmMA", """
AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBOA53CnU1xvt6SSLi3xbtptn6fHqDC5NGtpYPzTXNlVQ1s88
a4jy3zLE9nhZW4ESYzT2+Q6qixkaNn/rlEyuovw=
""", {
    "sha512": """
U1NIU0lHAAAAAQAAAGgAAAATZWNkc2Etc2hhMi1uaXN0cDI1NgAAAAhuaXN0cDI1NgAAAE
EE4DncKdTXG+3pJIuLfFu2m2fp8eoMLk0a2lg/NNc2VVDWzzxriPLfMsT2eFlbgRJjNPb5
DqqLGRo2f+uUTK6i/AAAAANnaXQAAAAAAAAABnNoYTUxMgAAAGQAAAATZWNkc2Etc2hhMi
1uaXN0cDI1NgAAAEkAAAAgeV/HzVTocaqUiXU+bRcO1WM+IYEmVUCMM/7EZK0rHRIAAAAh
AOhGExhMpp85yUzoZhagB0F8UyIOVgRB0oGu/PAJcryD
""",
    "sha256": """
U1NIU0lHAAAAAQAAAGgAAAATZWNkc2Etc2hhMi1uaXN0cDI1NgAAAAhuaXN0cDI1NgAAAE
EE4DncKdTXG+3pJIuLfFu2m2fp8eoMLk0a2lg/NNc2VVDWzzxriPLfMsT2eFlbgRJjNPb5
DqqLGRo2f+uUTK6i/AAAAANnaXQAAAAAAAAABnNoYTI1NgAAAGQAAAATZWNkc2Etc2hhMi
1uaXN0cDI1NgAAAEkAAAAgUNp5JN8aK48ga1LURGP14GhlAoazj6e+RaLNQKGrq8MAAAAh
APGzCCkbA7OOyMba/+jBmL+5FaBRHOHOu7GKNjolWprd
""",
})

P384 = Made("ecdsa-sha2-nistp384", "", """
AAAAE2VjZHNhLXNoYTItbmlzdHAzODQAAAAIbmlzdHAzODQAAABhBALAvuYH3m9K6rKEkFwCrs/tRmqyHBOpDC/TUQI2O+O+d6o+
coZYHQa8poa5Ibr38HrWYS4Yxyc/fgMNQF1olANA+a6KrR4dsVzh/1dkzJ3WO+Jl8EWfsazaVXniE9rS8g==
""", {
    "sha512": """
U1NIU0lHAAAAAQAAAIgAAAATZWNkc2Etc2hhMi1uaXN0cDM4NAAAAAhuaXN0cDM4NAAAAG
EEAsC+5gfeb0rqsoSQXAKuz+1GarIcE6kML9NRAjY74753qj5yhlgdBrymhrkhuvfwetZh
LhjHJz9+Aw1AXWiUA0D5roqtHh2xXOH/V2TMndY74mXwRZ+xrNpVeeIT2tLyAAAAA2dpdA
AAAAAAAAAGc2hhNTEyAAAAhAAAABNlY2RzYS1zaGEyLW5pc3RwMzg0AAAAaQAAADAl5np6
y8zD3bF6WX2IG3cRoSbQvOFbntbcKOI7Ff7tQTWQAvBi2NMfqR4+z1UIOa8AAAAxALiTgC
DvV5iokB/3GVtZtTELnoeB/E4K/XiVi4zlsombcaumk/zxUWUGa/n5QCx1PQ==
""",
})

P521 = Made("ecdsa-sha2-nistp521", "", """
AAAAE2VjZHNhLXNoYTItbmlzdHA1MjEAAAAIbmlzdHA1MjEAAACFBAG3RTLwNyhh8LXh+TAKlMWdWNp5eAfB8I4sr6mq8zKDdUzT
R4+1LF66T9CxKkw7Sl9T7CFH3aGN/JXaqQTc95PXrAE4dEglDR7wuNXdn1gRVc7ODs22Rko1v694u+Et4AV90v37H0Pr4uJtfba4
AnSg+jie6axUprCkt74Fesk6xnvl5w==
""", {
    "sha512": """
U1NIU0lHAAAAAQAAAKwAAAATZWNkc2Etc2hhMi1uaXN0cDUyMQAAAAhuaXN0cDUyMQAAAI
UEAbdFMvA3KGHwteH5MAqUxZ1Y2nl4B8HwjiyvqarzMoN1TNNHj7UsXrpP0LEqTDtKX1Ps
IUfdoY38ldqpBNz3k9esATh0SCUNHvC41d2fWBFVzs4OzbZGSjW/r3i74S3gBX3S/fsfQ+
vi4m19trgCdKD6OJ7prFSmsKS3vgV6yTrGe+XnAAAAA2dpdAAAAAAAAAAGc2hhNTEyAAAA
pQAAABNlY2RzYS1zaGEyLW5pc3RwNTIxAAAAigAAAEEhT0DVn5V3IqlcfiTqxSHWG3ibGk
xytq12GGkQV1gyK73pS1GmQOLwWbKX5ssAZyOavwfOH6RVHls2c5I1vU9eyQAAAEFYFDC+
b/twDKZkchE1cyFA21epvU+15SwGWi2dOHK5ONNcxUkRx495vyli+2nSQPblqttRs4Uzd9
qoA525ZWlK6w==
""",
})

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
    return string(n.to_bytes(n.bit_length() // 8 + 1, "big") if n else b"")        # RFC 4251, 5: zero has no bytes


def armor(blob):
    b64 = base64.b64encode(blob).decode()
    return "\n".join([sshsig.ARMOR_BEGIN, *(b64[i:i + 70] for i in range(0, len(b64), 70)), sshsig.ARMOR_END])


def signed_data(message, namespace=b"git", hash_name="sha512"):
    """What an SSH signature of `message` is a signature of."""
    return b"SSHSIG" + string(namespace) + string(b"") + string(hash_name.encode()) + string(hashlib.new(hash_name, message).digest())


def as_bytes(text):
    return text if isinstance(text, bytes) else text.encode()


def signature_of(key, signature_type, signature, namespace=b"git", hash_name="sha512"):
    return armor(b"SSHSIG" + (1).to_bytes(4, "big") + string(key) + string(namespace) + string(b"") + string(as_bytes(hash_name))
                 + string(string(signature_type) + string(signature)))


def unarmor(signature):
    return base64.b64decode("".join(signature.split("\n")[1:-1]))


def strings(data, count):
    out = []
    for _ in range(count):
        size = int.from_bytes(data[:4], "big")
        out.append(data[4:4 + size])
        data = data[4 + size:]
    assert not data
    return out


def fields(signature):
    """(key, namespace, reserved, hash name, signature type, signature) of an armored signature."""
    blob = unarmor(signature)
    assert blob[:10] == b"SSHSIG" + (1).to_bytes(4, "big")
    *outer, inner = strings(blob[10:], 5)
    return (*outer, *strings(inner, 2))


# ---------------------------------------------------------------- what OpenSSH signed (CR1 #254)
# No test gave sshsig a signature it hadn't made itself, with its own Ed25519 signer: the RSA and the ECDSA
# verifiers, and every refusal, could stop working with the suite green.
VERIFIED = {"Ed25519": ED25519, "RSA 2048": RSA_2048, "RSA 3072": RSA_3072, "RSA 4096": RSA_4096, "ECDSA P-256": P256}
OF_GIT = [pytest.param(made, which, id=f"{name}, {which}") for name, made in VERIFIED.items() for which in made.signatures
          if which != "file"]
ONE_EACH = [pytest.param(made, id=name) for name, made in VERIFIED.items() if name not in ("RSA 3072", "RSA 4096")]


@pytest.mark.parametrize("made, which", OF_GIT)
def test_a_signature_made_by_openssh_verifies_and_names_its_key(made, which):
    blob = sshsig.verify(made.signature(which), MESSAGE, "git")
    assert blob == made.blob == sshsig.signer_blob(made.signature(which))
    assert sshsig.fingerprint(blob) == made.fingerprint                        # as `ssh-keygen -l` prints it
    assert sshsig.key_line(blob) == f"{made.kind} " + "".join(made.key.split())    # the .pub file's line
    assert sshsig.blob_from_line(sshsig.key_line(blob)) == sshsig.blob_from_line(sshsig.key_line(blob) + " jo@desk") == blob
    assert fields(made.signature(which))[3].decode() == which


@pytest.mark.parametrize("made, which", OF_GIT)
def test_a_signature_of_another_message_is_refused(made, which):
    for other in (MESSAGE + b"\n", MESSAGE[:-1], MESSAGE.replace(b"first", b"First"), b"", MESSAGE * 2):
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(made.signature(which), other, "git")


@pytest.mark.parametrize("made", ONE_EACH)
def test_a_signature_made_for_another_use_is_refused(made):
    # the namespace is what keeps a signature of a file, or of an email, from being taken as a commit's
    with pytest.raises(sshsig.SshSigError, match="^namespace must be file$"):
        sshsig.verify(made.signature(), MESSAGE, "file")
    key, _, reserved, hash_name, kind, signature = fields(made.signature())
    for namespace in (b"file", b"", b"git ", b"Git", b"gi"):           # and it is part of what is signed
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(signature_of(key, kind, signature, namespace, hash_name.decode()), MESSAGE, namespace.decode())


def test_a_signature_openssh_made_of_a_file_is_not_a_commits():
    assert sshsig.verify(ED25519.signature("file"), MESSAGE, "file") == ED25519.blob
    with pytest.raises(sshsig.SshSigError, match="^namespace must be git$"):
        sshsig.verify(ED25519.signature("file"), MESSAGE)


@pytest.mark.parametrize("made", ONE_EACH)
def test_a_signature_is_of_the_hash_it_names(made):
    key, _, _, hash_name, kind, signature = fields(made.signature())
    assert hash_name == b"sha512"
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
        sshsig.verify(signature_of(key, kind, signature, hash_name="sha256"), MESSAGE)
    for other in ("sha1", "md5", "sha384", "SHA512", ""):
        with pytest.raises(sshsig.SshSigError, match="^hash must be sha256 or sha512$"):
            sshsig.verify(signature_of(key, kind, signature, hash_name=other), MESSAGE)


@pytest.mark.parametrize("made", [P384, P521], ids=["ECDSA P-384", "ECDSA P-521"])
def test_a_signature_openssh_made_with_a_key_type_appkata_does_not_check_is_refused(made):
    # R10.7 names the three it checks; any other is a signature that doesn't verify (R10.8), never an error
    with pytest.raises(sshsig.SshSigError, match="^key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256$"):
        sshsig.verify(made.signature(), MESSAGE, "git")
    assert sshsig.signer_blob(made.signature()) == made.blob           # who it claims to be by is still read


@pytest.mark.parametrize("key_type, signature_type", [
    ("sk-ssh-ed25519@openssh.com", "sk-ssh-ed25519@openssh.com"), ("sk-ecdsa-sha2-nistp256@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com"),
    ("ssh-dss", "ssh-dss"), ("ssh-ed448", "ssh-ed448"), ("", ""),
    ("ssh-rsa", "ssh-rsa"),                                     # RSA with SHA-1, which OpenSSH doesn't sign with either
    ("ssh-rsa", "ssh-ed25519"), ("ssh-ed25519", "rsa-sha2-512"), ("ssh-ed25519", "ecdsa-sha2-nistp256"),
    ("ecdsa-sha2-nistp256", "ssh-ed25519"), ("ecdsa-sha2-nistp256", "rsa-sha2-256"), ("SSH-ED25519", "SSH-ED25519")])
def test_a_key_and_a_signature_of_types_that_do_not_go_together_are_refused(key_type, signature_type):
    made = {"ssh-rsa": RSA_2048, "ssh-ed25519": ED25519, "ecdsa-sha2-nistp256": P256}.get(key_type, ED25519)
    rest = made.blob[4 + len(made.kind):]
    signature = fields(made.signature())[5]
    # #1025's review, P1-8: a key type that is checked, with a signature type that doesn't go with it, was refused as
    # "unsupported key type ssh-rsa": the right verdict for the wrong cause, which this test held too. The cause is
    # the signature's type, and the reason says which go with that key.
    goes_with = {"ssh-rsa": "rsa-sha2-256 or rsa-sha2-512", "ssh-ed25519": "ssh-ed25519", "ecdsa-sha2-nistp256": "ecdsa-sha2-nistp256"}
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.verify(signature_of(string(key_type.encode()) + rest, signature_type.encode(), signature), MESSAGE)
    # (the owner's answer to P1-11: each says what works, and quotes nothing the signature names)
    assert str(e.value) == (f"signature type must be {goes_with[key_type]} for an {key_type} key" if key_type in goes_with
                            else "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256")
    assert sshsig.KEY_TYPE == "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256" and sshsig.HASH == "hash must be sha256 or sha512"


# CR1 #971: what a reason quoted of the signature is its writer's, of any length and of any lines (tests/test_trust.py
# has how it slipped past, and where a reason goes). The class here: every reason `verify` gives for a field that is
# long, or of several lines, is short, and since the owner's answer B to #1025's P1-11 has nothing of the field.
@pytest.mark.parametrize("field", ["key type", "signature type", "namespace", "hash"])
@pytest.mark.parametrize("text", ["x" * 3_000_000, "a\nb\r\nc", "a\x00b\x1b[31m", "a\u2028b\u2029c\u202ed\x85e", "\n" * 500, "é" * 65],
                         ids=["3,000,000 characters", "line breaks", "control characters", "separators", "only line breaks", "65 letters"])
def test_a_reason_quotes_nothing_of_a_name_of_the_signature(field, text):
    key, _, _, _, kind, signature = fields(ED25519.signature())
    name = text.encode()
    made = {"key type": lambda: signature_of(string(name) + key[4 + len(ED25519.kind):], name, signature),
            "signature type": lambda: signature_of(key, name, signature),
            "namespace": lambda: signature_of(key, kind, signature, name),
            "hash": lambda: signature_of(key, kind, signature, hash_name=text)}[field]()
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.verify(made, MESSAGE)
    reason = str(e.value)
    assert len(reason) <= 120 and reason.isprintable() and "  " not in reason, ascii(reason[:200])
    # none of the four is quoted at all (the owner's answers to #1025's P1-11: a reason says what works, not the value
    # refused; the namespace was the last one quoted, 64 characters of it), so no reason has any of the signature's text
    said = {"key type": "key type must be ssh-ed25519, ssh-rsa or ecdsa-sha2-nistp256", "signature type": "signature type must be ssh-ed25519 for an ssh-ed25519 key",
            "hash": "hash must be sha256 or sha512", "namespace": "namespace must be git"}
    assert reason == said[field]
    assert not hasattr(sshsig, "_name") and not hasattr(sshsig, "_NAME_MOST")       # what bounded a quoted name went with the last one


# ---------------------------------------------------------------- a commit git signed with OpenSSH
# `git -c gpg.format=ssh -c user.signingkey=<the P-256 key> commit -S` (git 2.52), as `git cat-file commit` prints it
COMMIT = b"""tree d8784bd909689fbe210ab991317ac2117c55967c
author Jo <jo@desk.coop> 1796126400 +0000
committer Jo <jo@desk.coop> 1796126400 +0000
gpgsig -----BEGIN SSH SIGNATURE-----
 U1NIU0lHAAAAAQAAAGgAAAATZWNkc2Etc2hhMi1uaXN0cDI1NgAAAAhuaXN0cDI1NgAAAE
 EE4DncKdTXG+3pJIuLfFu2m2fp8eoMLk0a2lg/NNc2VVDWzzxriPLfMsT2eFlbgRJjNPb5
 DqqLGRo2f+uUTK6i/AAAAANnaXQAAAAAAAAABnNoYTUxMgAAAGMAAAATZWNkc2Etc2hhMi
 1uaXN0cDI1NgAAAEgAAAAgCfnZjlp/2j+DKHzPm9+x1PlVI5HEFFR6VruyZp7ZHvgAAAAg
 QnMZf/8MabFEy/V289E/Cmr0cIiQGpP1fYIG+In6vTs=
 -----END SSH SIGNATURE-----

first
"""


def stored(repo, commit):
    return subprocess.run(["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], input=commit, capture_output=True,
                          check=True).stdout.decode().strip()


def test_a_commit_git_signed_with_openssh_is_good_and_one_changed_under_its_signature_is_bad(tmp_path):
    # every other signed commit of the tests is made by devtools.commit, which writes the header itself
    repo = str(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    commit = stored(repo, COMMIT)
    assert commit == "f8a44847613314b50caa50e5036f15f7efb58e44"
    chk = gitsig.check_commit(repo, commit)
    assert (chk.status, chk.reason, chk.author, chk.author_email) == ("good", "", "Jo", "jo@desk.coop")
    assert chk.date.startswith("2026-12-01T12:00:00")           # then "Z" or "+00:00", by git's version
    assert (chk.signer.kind, chk.signer.fingerprint) == ("ssh", P256.fingerprint)
    assert chk.signer.key == "ecdsa-sha2-nistp256 " + "".join(P256.key.split()) and chk.signer.email == "jo@desk.coop"
    for changed in (COMMIT.replace(b"tree d8", b"tree d9"), COMMIT.replace(b"\nfirst\n", b"\nfirst.\n"),
                    COMMIT.replace(b"author Jo", b"author Joe"), COMMIT.replace(b"1796126400 +0000\ngpgsig", b"1796126401 +0000\ngpgsig")):
        chk = gitsig.check_commit(repo, stored(repo, changed))
        assert (chk.status, chk.reason, chk.signer.fingerprint) == ("bad", "the signature doesn't match", P256.fingerprint), changed
    chk = gitsig.check_commit(repo, stored(repo, COMMIT.replace(b"AAAAANnaXQ", b"AAAAAVnaXQ")))        # its namespace's length
    assert chk.status == "bad" and chk.reason


# ---------------------------------------------------------------- a signature that isn't one
ARMOR = sshsig.ARMOR_BEGIN + "\n%s\n" + sshsig.ARMOR_END
NOT_TEXT = b"\xff\xfe"


def with_names(key_type=b"ssh-ed25519", namespace=b"git", hash_name=b"sha512", signature_type=b"ssh-ed25519"):
    """OpenSSH's Ed25519 signature with other names in it."""
    key, _, _, _, _, signature = fields(ED25519.signature())
    return signature_of(string(key_type) + key[15:], signature_type, signature, namespace, hash_name)


MALFORMED = {
    "one character of base64": (ARMOR % "A", "the signature can't be read"),                   # CR1 #229's first: it was a binascii.Error
    "five characters of base64": (ARMOR % "U1NIU", "the signature can't be read"),
    "base64 without its padding": (ED25519.signature().replace("=", ""), "the signature can't be read"),
    "characters base64 doesn't use": (ARMOR % "U1NI!!!!", "the signature can't be read"),
    "nothing inside": (ARMOR % "", "the signature can't be read"),
    "no first line": (ED25519.signature().replace(sshsig.ARMOR_BEGIN, ""), "the signature can't be read"),
    "no last line": (ED25519.signature().replace(sshsig.ARMOR_END, ""), "the signature can't be read"),
    "an OpenPGP signature": ("-----BEGIN PGP SIGNATURE-----\n\niHUEABYKAB0=\n-----END PGP SIGNATURE-----", "the signature can't be read"),
    "no text at all": ("", "the signature can't be read"),
    "other first bytes": (armor(b"SSHSIH" + unarmor(ED25519.signature())[6:]), "the signature can't be read"),
    "version 2": (armor(b"SSHSIG" + (2).to_bytes(4, "big") + unarmor(ED25519.signature())[10:]), "SSH signature version must be 1"),
    "a namespace that isn't text": (with_names(namespace=NOT_TEXT), "the signature can't be read"),        # CR1 #229's second: a UnicodeDecodeError
    "a hash name that isn't text": (with_names(hash_name=NOT_TEXT), "the signature can't be read"),
    "a signature type that isn't text": (with_names(signature_type=NOT_TEXT), "the signature can't be read"),
    "a key type that isn't text": (with_names(key_type=NOT_TEXT), "the signature can't be read"),
}


def test_the_signature_built_from_its_fields_is_the_one_openssh_made():
    # what the cases below change is a signature that verifies, so each is refused for its one change
    assert with_names() == ED25519.signature()                  # to the character: the lines are OpenSSH's 70 too
    assert sshsig.verify(with_names(), MESSAGE) == ED25519.blob


@pytest.mark.parametrize("signature, reason", MALFORMED.values(), ids=MALFORMED.keys())
def test_a_malformed_signature_is_refused_as_one(signature, reason):
    # always sshsig's own error: any other kind was caught by nobody and ended the Sync (CR1 #229)
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.verify(signature, MESSAGE, "git")
    # ...and its reason exactly, never by a search: R7.6.1 has a reason quote nothing of the signature, and a row that
    # was searched for passed "SSH signature version must be 1, not 2", with the signature's own number after it
    # (#1038's review, P1-2)
    assert str(e.value) == reason


# #1038's review, P1-1: one test checked the six first bytes and the version and gave the version's reason for both, so a
# signature that doesn't start with SSHSIG, whose version nobody read, was told "SSH signature version must be 1" in a
# Trust's problem. It slipped past because the row above held the reason the code gave, and the two causes had one row
# each with the same text. Each cause has its own reason, from verify and from signer_blob alike.
@pytest.mark.parametrize("read", [lambda s: sshsig.verify(s, MESSAGE, "git"), sshsig.signer_blob], ids=["verify", "signer_blob"])
def test_other_first_bytes_cant_be_read_and_only_a_version_that_was_read_is_told_the_version(read):
    body = unarmor(ED25519.signature())
    assert body[:10] == b"SSHSIG\x00\x00\x00\x01"
    unreadable = {"other first bytes": b"SSHSIH" + body[6:], "other first bytes and another version": b"NOTSSH" + (2).to_bytes(4, "big") + body[10:],
                  "other first bytes alone": b"NOTSSH"}
    for what, blob in unreadable.items():
        with pytest.raises(sshsig.SshSigError) as e:
            read(armor(blob))
        assert str(e.value) == sshsig.UNREADABLE == "the signature can't be read", what
    for version in (0, 2, 2 ** 32 - 1):
        with pytest.raises(sshsig.SshSigError) as e:
            read(armor(b"SSHSIG" + version.to_bytes(4, "big") + body[10:]))
        assert str(e.value) == sshsig.VERSION == "SSH signature version must be 1", version


# #1038's review, P1-6: a signature cut short inside a field was told "truncated SSH signature", and one without its
# armour's last line "not an SSH signature", in a Trust's problem and Add trust's message, where R10.8 gives a signature
# that can't be read at all, "cut short, or not what its format asks", one reason: "the signature can't be read", as
# every other malformed form already had. It slipped past because the rows above held the texts the code gave, by a part
# of each, and no test took the reason of a signature cut at each place.
# The class: a way a signature can't be read that has a reason of its own. Whatever a signature is cut down to, at any
# byte of any key type's, has the one reason, and so has an armour that lacks a line.
@pytest.mark.parametrize("made", ONE_EACH)
def test_a_signature_cut_short_anywhere_cant_be_read_and_has_that_one_reason(made):
    whole = unarmor(made.signature())
    assert sshsig.verify(armor(whole), MESSAGE) == made.blob
    for most in range(len(whole)):
        with pytest.raises(sshsig.SshSigError) as e:
            sshsig.verify(armor(whole[:most]), MESSAGE, "git")
        assert str(e.value) == sshsig.UNREADABLE, most
        try:                                # who it claims to be by, once its key is whole: asked of a bad signature
            assert sshsig.signer_blob(armor(whole[:most])) == made.blob and most >= 14 + len(made.blob), most
        except sshsig.SshSigError as e:
            assert str(e) == sshsig.UNREADABLE and most < 14 + len(made.blob), most
    for most in range(len(made.blob)):      # and a key cut short has no key line
        with pytest.raises(sshsig.SshSigError) as e:
            sshsig.key_line(made.blob[:most][:4 + int.from_bytes(made.blob[:4], "big") - 1])
        assert str(e.value) == sshsig.UNREADABLE, most


@pytest.mark.parametrize("what", ["no first line", "no last line", "an OpenPGP signature", "no text at all", "nothing inside"])
def test_an_armour_that_lacks_a_line_or_holds_nothing_cant_be_read_and_has_that_one_reason(what):
    for read in (lambda s: sshsig.verify(s, MESSAGE, "git"), sshsig.signer_blob, sshsig.parse_armor):
        if what == "nothing inside" and read is sshsig.parse_armor:
            assert read(MALFORMED[what][0]) == b""          # (its armour is whole: what can't be read is inside)
            continue
        with pytest.raises(sshsig.SshSigError) as e:
            read(MALFORMED[what][0])
        assert str(e.value) == sshsig.UNREADABLE == "the signature can't be read"


# #1038's review, P1-3: R7.6.1 lists the texts of the reasons that say what works, word for word, and nothing in sshsig.py
# cited it: the comment over VERSION cited the review items the texts came from, and opened "The reasons below" over one
# constant, with KEY_TYPE and HASH 260 lines on under a second comment. A text changed in one place and not the other
# was nobody's failure but a test's of that one text.
# The class: a text the requirement quotes and the code builds, tied by nothing. The reasons are together under the one
# comment that cites the item, and R7.6.1's list is the reasons the code gives, each from its own constants.
def test_the_reasons_that_say_what_works_are_r7_6_1s_list_and_the_code_cites_it():
    import re
    source = inspect.getsource(sshsig)
    comment = source[:source.index("\nVERSION = ")].rsplit("\n\n", 1)[1]
    assert all(line.startswith("#") for line in comment.splitlines()) and "(R7.6.1" in comment, comment
    reasons = source[source.index("\nVERSION = "):].split("\n\n", 1)[0].split("\n")[1:]      # one after the other, under that comment
    assert [line.split(" = ")[0] for line in reasons] == ["VERSION", "KEY_TYPE", "HASH"], reasons
    listed = " ".join(reqdocs.item("R7.6.1").split())
    listed = listed[listed.index("A signature's reason says what works"):]
    listed = re.findall(r'"([^"]+)"', listed[:listed.index("in Add trust's message and in a Trust's problem (R10.8)")])
    rsa = " or ".join(sshsig.SIGNATURE_TYPES["ssh-rsa"])
    assert listed == [sshsig.HASH, sshsig.KEY_TYPE, f"signature type must be {rsa} for an ssh-rsa key",
                      f"RSA key must be {sshsig.RSA_MIN_BITS} to {sshsig.RSA_MAX_BITS} bits",
                      f"the RSA key's exponent must be odd, 3 or more, and {sshsig.RSA_EXPONENT_BITS} bits at most", "namespace must be git",
                      sshsig.VERSION]
    assert sshsig.KEY_TYPE == "key type must be " + ", ".join(list(sshsig.SIGNATURE_TYPES)[:-1]) + " or " + list(sshsig.SIGNATURE_TYPES)[-1]


# #1038's review, P1-7, the owner's question answered A: R10.8's list of a bad signature's reasons is the complete set.
# It had four, and R7.6.1 said six more go into a Trust's problem; R10.8 now points to R7.6.1's list, the one copy of
# those texts. A seventh, the RSA exponent's, was in neither, since nothing held the lists to the code.
# The class: a reason the code gives that no requirement lists. Every reason sshsig.py can raise, read from its source,
# is one R10.8 names, one R7.6.1 lists (a signature type's for each key type, in the form of the one it lists), or one
# of the two a point's reading raises, which ed25519_verify takes as a signature that doesn't match.
def test_every_reason_a_signature_is_refused_with_is_one_the_requirements_list():
    import ast
    import re
    source = inspect.getsource(sshsig)
    raised, inside = set(), {}
    for function in [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef)]:
        for node in ast.walk(function):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and getattr(node.exc.func, "id", "") == "SshSigError":
                code = compile(ast.Expression(node.exc.args[0]), "reason", "eval")
                for key_type in sshsig.SIGNATURE_TYPES:
                    reason = eval(code, vars(sshsig), {"namespace": "git", "key_alg": key_type})
                    raised.add(reason), inside.setdefault(reason, set()).add(function.name)
    assert source.count("SshSigError(") == 1 + source.count("raise SshSigError(") and len(raised) >= 13, raised      # (the class's own line)
    r10 = " ".join(reqdocs.item("R10.8").split())
    listed = r10[r10.index('the signing key was revoked. Nothing newer is applied." (or: '):]
    listed = listed[listed.index("(or: ") + 5:listed.index(")")]
    assert listed == ("the signing key has expired, the signature has expired, the signature doesn't match, the signature can't be read, "
                      "signature must be SSH or OpenPGP, or one of an SSH signature's reasons that say what works, which R7.6.1 lists")
    named = {"the signature doesn't match", sshsig.UNREADABLE}
    assert all(reason in listed.split(", ") for reason in named)
    r7 = " ".join(reqdocs.item("R7.6.1").split())
    r7 = r7[r7.index("A signature's reason says what works"):]
    works = set(re.findall(r'"([^"]+)"', r7[:r7.index("in Add trust's message and in a Trust's problem (R10.8)")]))
    types = {f"signature type must be {' or '.join(types)} for an {key_type} key" for key_type, types in sshsig.SIGNATURE_TYPES.items()}
    assert len(works) == 7 and len(works & types) == 1
    point = {"bad ed25519 point", "point not on curve"}
    assert raised == named | works | types | point
    assert all(inside[reason] == {"_dec"} for reason in point)
    for not_a_point in (b"\xff" * 32, b"\x02" + b"\x00" * 31, b""):          # no point's reason leaves ed25519_verify
        assert sshsig.ed25519_verify(not_a_point, MESSAGE, b"\x01" * 64) is False
        assert sshsig.ed25519_verify(ED25519.blob[-32:], MESSAGE, not_a_point.ljust(32, b"\xff") + b"\x00" * 32) is False


NO_KEY = list(MALFORMED)[:list(MALFORMED).index("version 2") + 1] + ["a key type that isn't text"]


@pytest.mark.parametrize("name", MALFORMED)
def test_a_malformed_signature_names_its_key_only_where_the_key_can_be_read(name):
    # gitsig shows who a bad signature claims to be by: asking is as safe as verifying
    if name in NO_KEY:
        with pytest.raises(sshsig.SshSigError):
            sshsig.signer_blob(MALFORMED[name][0])
    else:
        assert sshsig.signer_blob(MALFORMED[name][0]) == ED25519.blob


def test_a_key_whose_type_is_not_text_has_no_key_line():
    with pytest.raises(sshsig.SshSigError, match="can't be read"):
        sshsig.key_line(sshsig.signer_blob(with_names(key_type=NOT_TEXT)))
    with pytest.raises(sshsig.SshSigError, match="^the signature can't be read$"):
        sshsig.key_line(b"\x00\x00")


@pytest.mark.parametrize("made", ONE_EACH)
def test_a_signature_cut_short_anywhere_is_refused_as_one(made):
    blob = unarmor(made.signature())
    for size in range(len(blob)):
        with pytest.raises(sshsig.SshSigError):
            sshsig.verify(armor(blob[:size]), MESSAGE, "git")


@pytest.mark.parametrize("made", ONE_EACH)
def test_a_signature_with_any_one_byte_changed_is_refused_as_one(made):
    # the class of every refusal: whichever field the byte is in (a length, a name, the key, the signature), the
    # answer is sshsig's own error, and never a signature that verifies
    # (the curve's name inside an ECDSA key was the one place a byte could change: CR1 #840)
    blob = unarmor(made.signature())
    for at in range(len(blob)):
        for flip in (0x01, 0x80) if made is not P256 else (0x01,):           # its check is the slow one
            changed = blob[:at] + bytes([blob[at] ^ flip]) + blob[at + 1:]
            with pytest.raises(sshsig.SshSigError):
                sshsig.verify(armor(changed), MESSAGE, "git")
                pytest.fail(f"byte {at} of {len(blob)} changed by {flip:#x}, and it verifies")


# ---------------------------------------------------------------- one key, one blob (CR1 #840)
# A signer is known by the fingerprint of the key blob inside the signature. Read loosely, a signature an Authority
# made verified again with the same key written another way, under another fingerprint: as a signer nobody knows,
# to be approved (R10.8), though the Authority was disabled. How it stayed: every test gave sshsig a key as OpenSSH
# writes it, and the byte-change test above left the curve's name out. Each case below verified before.
def written(made, key=lambda k: k, signature=lambda s: s, after_inner=b"", after_all=b""):
    """OpenSSH's signature by `made` with its key or its signature written another way, or with bytes after a
    last field."""
    k, namespace, reserved, hash_name, kind, raw = fields(made.signature())
    return armor(b"SSHSIG" + (1).to_bytes(4, "big") + string(key(k)) + string(namespace) + string(reserved) + string(hash_name)
                 + string(string(kind) + string(signature(raw)) + after_inner) + after_all)


def curve(name):
    kind, _, point = strings(P256.blob, 3)
    return lambda key: string(kind) + string(name) + string(point)


def rsa_numbers(e=lambda b: b, n=lambda b: b):
    kind, exponent, modulus = strings(RSA_2048.blob, 3)
    assert exponent == b"\x01\x00\x01" and modulus[0] == 0 and modulus[1] & 0x80 and len(modulus) == 257
    return lambda key: string(kind) + string(e(exponent)) + string(n(modulus))


SAME_KEY = {
    "an ECDSA key under a curve name nobody has": (P256, curve(b"nistpXYZ")),
    "an ECDSA key under another curve's name": (P256, curve(b"nistp384")),
    "an ECDSA key under its curve's name in capitals": (P256, curve(b"NISTP256")),
    "an ECDSA key under no curve name": (P256, curve(b"")),
    "an ECDSA key under its curve's name and a zero byte": (P256, curve(b"nistp256\x00")),
    "an RSA key's exponent with a zero byte before it": (RSA_2048, rsa_numbers(e=lambda b: b"\x00" + b)),
    "an RSA key's modulus with one more zero byte before it": (RSA_2048, rsa_numbers(n=lambda b: b"\x00" + b)),
    "an RSA key's modulus without its zero byte": (RSA_2048, rsa_numbers(n=lambda b: b[1:])),
    **{f"{name} key with {len(more)} byte(s) after it": (made, lambda key, more=more: key + more)
       for name, made in (("an Ed25519", ED25519), ("an RSA", RSA_2048), ("an ECDSA", P256)) for more in (b"\x00", b"junk")},
}


def test_openssh_writes_a_key_the_one_way_that_is_taken():
    for made in VERIFIED.values():
        assert written(made) == made.signature() and sshsig.verify(written(made), MESSAGE) == made.blob


@pytest.mark.parametrize("made, key", SAME_KEY.values(), ids=SAME_KEY.keys())
def test_a_key_written_another_way_is_no_other_key(made, key):
    signature = written(made, key=key)
    assert fields(signature)[0] != made.blob and sshsig.fingerprint(fields(signature)[0]) != made.fingerprint
    with pytest.raises(sshsig.SshSigError, match="the signature can't be read"):
        sshsig.verify(signature, MESSAGE, "git")
        pytest.fail("it verifies, as a key with another fingerprint")
    with pytest.raises(sshsig.SshSigError, match="the signature can't be read"):       # and it names nobody
        sshsig.signer_blob(signature)


@pytest.mark.parametrize("made", ONE_EACH)
@pytest.mark.parametrize("more", [b"\x00", b"junk", string(b""), string(b"ssh-ed25519")], ids=["a zero byte", "junk", "an empty field", "a field"])
def test_bytes_after_a_signatures_last_field_are_refused(made, more):
    for signature in (written(made, after_inner=more), written(made, after_all=more), written(made, after_inner=more, after_all=more)):
        with pytest.raises(sshsig.SshSigError, match="the signature can't be read"):
            sshsig.verify(signature, MESSAGE, "git")
        assert sshsig.signer_blob(signature) == made.blob           # the key is as it was: the signature is what's bad
    if made is P256:                                                # and after an ECDSA signature's two numbers
        with pytest.raises(sshsig.SshSigError, match="the signature can't be read"):
            sshsig.verify(written(made, signature=lambda raw: raw + more), MESSAGE, "git")


def test_a_commit_whose_signers_key_is_written_another_way_is_bad_and_names_nobody(tmp_path):
    repo = str(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    assert gitsig.check_commit(repo, stored(repo, COMMIT)).signer.fingerprint == P256.fingerprint
    head, _, rest = COMMIT.partition(b"gpgsig ")
    signature, _, body = rest.partition(b"\n\n")
    blob = unarmor(signature.decode().replace("\n ", "\n"))
    key, *others = strings(blob[10:], 5)
    assert key == P256.blob
    for other in (curve(b"nistpXYZ")(key), key + b"\x00"):
        again = armor(blob[:10] + string(other) + b"".join(map(string, others))).replace("\n", "\n ").encode()
        chk = gitsig.check_commit(repo, stored(repo, head + b"gpgsig " + again + b"\n\n" + body))
        assert (chk.status, chk.reason, chk.signer) == ("bad", "the signature can't be read", None)


def test_an_ed25519_point_has_one_form_where_its_x_is_zero():
    # RFC 8032, 5.1.3: the sign bit of an x that is zero is zero. The points (0, 1) and (0, -1) with the bit set
    # were taken as the points without it: one key under two blobs. (They are keys nobody has: a signature made of
    # the point (0, 1) and a zero verifies with them, for any message with (0, 1) and for every other with (0, -1).)
    one = b"\x01" + bytes(31)
    minus_one = (2 ** 255 - 20).to_bytes(32, "little")
    signature = one + bytes(32)
    message = next(m for m in (bytes([i]) for i in range(256))
                   if int.from_bytes(hashlib.sha512(one + minus_one + m).digest(), "little") % ED25519_ORDER % 2 == 0)
    assert sshsig.ed25519_verify(one, MESSAGE, signature) and sshsig.ed25519_verify(minus_one, message, signature)
    for key, signed in ((one, MESSAGE), (minus_one, message)):
        other = key[:31] + bytes([key[31] | 0x80])
        assert not sshsig.ed25519_verify(other, signed, signature)
        assert not sshsig.ed25519_verify(key, signed, other + bytes(32))        # nor as a signature's point
    with pytest.raises(sshsig.SshSigError, match="the signature can't be read"):         # and neither form is a key (the test below)
        sshsig.verify(signature_of(string(b"ssh-ed25519") + string(one[:31] + b"\x80"), b"ssh-ed25519", signature), MESSAGE)


# CR1 #840's tests held that a key has one blob; an Ed25519 "key" that is a point of small order was still taken,
# as OpenSSH takes it: a signature anyone can write verifies with it, for one message in eight or for all of them,
# so a commit could offer such a key as a new signer (the owner's decision 3 on #839). How it slipped past: the
# verifier was held to RFC 8032's checks of a signature, which say nothing of the key. The class is "a key
# that is no key", so every point of small order is here, in every way 32 bytes can write one.
ED25519_PRIME = 2 ** 255 - 19


def point(y, sign=0):
    """32 bytes for the point with that y and that sign bit, as hexadecimal digits."""
    return (y | sign << 255).to_bytes(32, "little").hex()


SMALL_ORDER = [point(1),                                                                    # (0, 1), of order 1
               point(ED25519_PRIME - 1),                                                    # (0, -1), of order 2
               point(0), point(0, 1),                                                       # y = 0: two points of order 4
               "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",          # four points of order 8
               "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85",
               "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
               "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa"]
OTHER_FORMS = [point(1, 1), point(ED25519_PRIME - 1, 1),                                    # (0, 1) and (0, -1) with the sign bit
               point(ED25519_PRIME), point(ED25519_PRIME, 1),                               # y = 0 and y = 1 written plus the prime,
               point(ED25519_PRIME + 1), point(ED25519_PRIME + 1, 1)]                       # with the sign bit either way


def test_the_eight_points_of_small_order_are_those_eight():
    identity = (0, 1, 1, 0)
    points = [sshsig._dec(bytes.fromhex(written)) for written in SMALL_ORDER]
    assert len({sshsig._enc(p) for p in points}) == 8 == len(SMALL_ORDER)
    orders = [next(n for n in (1, 2, 4, 8) if sshsig._eq(sshsig._mul(n, p), identity)) for p in points]
    assert orders == [1, 2, 4, 4, 8, 8, 8, 8]
    assert all(sshsig.ed25519_small_order(bytes.fromhex(written)) for written in SMALL_ORDER + OTHER_FORMS)
    for seed in (b"\x11" * 32, b"\x22" * 32):                    # and a key is none of them, cut or lengthened neither
        key = devtools.ed25519_keypair(seed)[1]
        assert not sshsig.ed25519_small_order(key) and not sshsig._eq(sshsig._mul(8, sshsig._dec(key)), identity)
        assert not sshsig.ed25519_small_order(key[:31]) and not sshsig.ed25519_small_order(bytes(31)) and not sshsig.ed25519_small_order(bytes(33))
    assert sshsig.verify(ED25519.signature(), MESSAGE) == ED25519.blob


@pytest.mark.parametrize("written", SMALL_ORDER + OTHER_FORMS)
def test_an_ed25519_key_of_small_order_is_a_signature_that_cannot_be_read(written, tmp_path):
    key = bytes.fromhex(written)
    assert len(key) == 32
    blob = string(b"ssh-ed25519") + string(key)
    signature = b"\x01" + bytes(63)                  # the point (0, 1) and a zero: s*B = R + h*A wherever h*A is (0, 1)
    head = b"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\nauthor Eve <eve@x.org> 1766534400 +0000\ncommitter Eve <eve@x.org> 1766534400 +0000\n"
    if written in SMALL_ORDER:                       # a message it verified for: one in eight at most, so one is looked for
        message = next(m for m in (head + b"\nfirst %d\n" % n for n in range(400))
                       if sshsig.ed25519_verify(key, signed_data(m), signature))
    else:
        message = head + b"\nfirst\n"
    armored = signature_of(blob, b"ssh-ed25519", signature)
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.verify(armored, message)              # it returned the key, as the signer's
    assert str(e.value) == sshsig.UNREADABLE
    with pytest.raises(sshsig.SshSigError):
        sshsig.signer_blob(armored)                  # nor is anybody named by it
    repo = str(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    headers, _, body = message.partition(b"\n\n")
    commit = stored(repo, headers + b"\ngpgsig " + armored.replace("\n", "\n ").encode() + b"\n\n" + body)
    chk = gitsig.check_commit(repo, commit)
    assert (chk.status, chk.reason, chk.signer) == ("bad", "the signature can't be read", None)
    assert "one of the curve's eight points of small order" in " ".join(reqdocs.item("R10.7").split())


def test_an_ecdsa_keys_coordinates_are_below_the_curves_prime(monkeypatch):
    # A coordinate is a number below the prime. One written as itself plus the prime still fits its 32 bytes when
    # it is small, and gave the same point: one key under two blobs. Such a key is one in four billion, so the
    # test makes a point and holds that the point is refused before it is used.
    p = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
    b = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
    x = next(x for x in range(1, 100) if pow((x ** 3 - 3 * x + b) % p, (p - 1) // 2, p) == 1)
    y = pow((x ** 3 - 3 * x + b) % p, (p + 1) // 4, p)
    assert (y * y - (x ** 3 - 3 * x + b)) % p == 0 and x + p < 2 ** 256

    def key(x, y):
        return string(b"ecdsa-sha2-nistp256") + string(b"nistp256") + string(b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big"))
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):    # the point itself: a key, of no signature here
        sshsig.verify(signature_of(key(x, y), b"ecdsa-sha2-nistp256", mpint(1) + mpint(1)), MESSAGE)
    monkeypatch.setattr(sshsig, "_ec_mul", lambda *a: pytest.fail("a point with a coordinate above the prime was used"))
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
        sshsig.verify(signature_of(key(x + p, y), b"ecdsa-sha2-nistp256", mpint(1) + mpint(1)), MESSAGE)


# ---------------------------------------------------------------- Ed25519 and ECDSA signatures
ED25519_ORDER = 2 ** 252 + 27742317777372353535851937790883648493
P256_ORDER = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551


def test_an_ed25519_signature_is_one_number_in_one_form():
    key, _, _, _, kind, signature = fields(ED25519.signature())
    assert len(signature) == 64 and sshsig.verify(signature_of(key, kind, signature), MESSAGE)
    s = int.from_bytes(signature[32:], "little")
    same = signature[:32] + (s + ED25519_ORDER).to_bytes(32, "little")          # RFC 8032, 5.1.7: refused, though it comes to the same
    for other in (same, signature + b"\x00", signature[:63], b""):
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(signature_of(key, kind, other), MESSAGE)
    for size in (31, 33, 0):                                                   # and a key is 32 bytes
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(signature_of(string(b"ssh-ed25519") + string(key[19:][:size].ljust(size, b"\x00")), kind, signature), MESSAGE)


def test_the_ed25519_signer_of_the_tests_makes_what_the_verifier_and_the_format_ask():
    # devtools.sign_ed25519 signs the test and demo commits: its signatures have the fields OpenSSH's have, and are the
    # one signature the key has for a message (Ed25519 has no random part)
    seed = b"\x11" * 32
    signature = devtools.sign_ed25519(seed, MESSAGE)
    key, namespace, reserved, hash_name, kind, raw = fields(signature)
    assert (key, namespace, reserved, hash_name, kind) == (devtools.ed25519_pub_blob(seed), b"git", b"", b"sha512", b"ssh-ed25519")
    assert [fields(ED25519.signature())[i] for i in (1, 2, 3, 4)] == [namespace, reserved, hash_name, kind]
    assert sshsig.verify(signature, MESSAGE) == key and signature == devtools.sign_ed25519(seed, MESSAGE)
    assert devtools.sign_ed25519(b"\x22" * 32, MESSAGE) != signature and len(raw) == 64
    lines = signature.split("\n")
    assert lines[0] == sshsig.ARMOR_BEGIN and lines[-1] == sshsig.ARMOR_END and max(map(len, lines)) <= 70
    # RFC 8032, 7.1, test 1: the key of a known seed, and its signature of the empty message
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    expected = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46b"
                             "d25bf5f0595bbe24655141438e7a100b")
    assert devtools.ed25519_keypair(seed) == (seed, public) and devtools.ed25519_sign(seed, b"") == expected
    assert sshsig.ed25519_verify(public, b"", expected) and not sshsig.ed25519_verify(public, b"x", expected)


def test_the_module_that_verifies_signs_nothing():
    # CR1 #252: the signer of the tests and the demo data was in sshsig itself, the module a Trust's checks rest
    # on, and so in every release. Nothing held it out: the tests used it from there. The class: a function of
    # sshsig that takes a private key (a seed), or makes a signature, whatever it is called.
    functions = {name: f for name, f in vars(sshsig).items() if inspect.isfunction(f) and f.__module__ == sshsig.__name__}
    assert "verify" in functions and "ed25519_verify" in functions
    assert [name for name, f in functions.items() if {"seed", "private", "secret"} & set(inspect.signature(f).parameters)] == []
    assert [name for name in functions if "keypair" in name or name.lstrip("_").startswith("sign_")
            or name.endswith("_sign")] == []
    assert "(R10.7)" in sshsig.__doc__               # and it says which requirement it builds (docs/REVIEW.md)


def test_no_release_carries_the_signing_helpers():
    # CR1 #449: devtools, the tests' and the demo data's helper, was a module of appkata_core, so every release
    # carried a signer nothing in the product calls. A release is made of the packages under src/ (pyproject.toml's
    # packages.find, and both builds), so it is held there: no file of them is the helper, names it, or signs.
    import importlib.util
    import os
    assert importlib.util.find_spec("appkata_core.devtools") is None and importlib.util.find_spec("appkata.devtools") is None
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    modules = [os.path.join(folder, f) for folder, _, files in os.walk(src) for f in files if f.endswith(".py")]
    assert len(modules) > 40 and os.path.join(src, "appkata_core", "sshsig.py") in modules
    for path in modules:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for word in ("devtools", "ed25519_sign", "sign_ed25519", "ed25519_keypair", "quick-gen-key"):
            assert word not in text, (os.path.relpath(path, src), word)
    assert os.path.dirname(os.path.abspath(devtools.__file__)) == os.path.dirname(os.path.abspath(__file__))


def test_an_ecdsa_signature_has_two_numbers_within_the_curves_order():
    key, _, _, _, kind, signature = fields(P256.signature())
    a, b = (int.from_bytes(x, "big") for x in strings(signature, 2))
    assert sshsig.verify(signature_of(key, kind, mpint(a) + mpint(b)), MESSAGE) == P256.blob
    for x, y in ((0, b), (a, 0), (a + P256_ORDER, b), (a, b + P256_ORDER), (b, a), (P256_ORDER, b), (a, P256_ORDER)):
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(signature_of(key, kind, mpint(x) + mpint(y)), MESSAGE)
    point = key[-65:]                                    # and its key is a point of the curve, in the one form OpenSSH writes
    for other in (b"\x04" + point[1:33] + bytes(32), b"\x04" + bytes(64), b"\x02" + point[1:33], b"\x00", point[:64], b""):
        with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
            sshsig.verify(signature_of(key[:-69] + string(other), kind, signature), MESSAGE)


def test_an_ecdsa_key_that_is_no_point_of_the_curve_is_refused():
    # A "point" with y = 0 is on no curve of this kind's, and doubling it gives nothing: where the signature's own
    # numbers give it an even multiple, the check comes to the curve's base point alone, and a signature can be
    # written for any message with no key at all (r is the base point's x, s the message's hash).
    base_x = 0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296
    for i in range(256):
        message = MESSAGE + bytes([i])
        r, s = base_x, int.from_bytes(hashlib.sha256(signed_data(message)).digest(), "big") % P256_ORDER
        if r * pow(s, -1, P256_ORDER) % P256_ORDER % 2 == 0:
            break
    key = string(b"ecdsa-sha2-nistp256") + string(b"nistp256") + string(b"\x04" + (5).to_bytes(32, "big") + bytes(32))
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
        sshsig.verify(signature_of(key, b"ecdsa-sha2-nistp256", mpint(r) + mpint(s)), message)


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


def key_of_bits(bits, em=None):
    """(n, s): an RSA "key" of exactly `bits` bits with the exponent 3, and a signature of MESSAGE that verifies
    with it. Nobody holds a private key for it: n is s cubed less what the signature must come to, so s cubed
    comes to that. A signature proves only that it goes with the key inside it, and that key can be anything.
    `em` is something else for s cubed to come to."""
    em = em or padded((bits + 7) // 8, signed_data(MESSAGE), "sha512")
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
    with pytest.raises(sshsig.SshSigError, match="^RSA key must be 2048 to 16384 bits$"):      # what works, and not the size it has
        sshsig.verify(rsa_signature(3, n, s), MESSAGE, "git")


@pytest.mark.parametrize("bits", [1024, 2040, 2047])
def test_an_rsa_key_smaller_than_2048_bits_is_refused(bits):
    n, s = key_of_bits(bits)
    with pytest.raises(sshsig.SshSigError, match="^RSA key must be 2048 to 16384 bits$"):      # what works, and not the size it has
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
    with pytest.raises(sshsig.SshSigError, match="^the RSA key's exponent must be odd, 3 or more, and 32 bits at most$"):
        sshsig.verify(signed_with_exponent(e), MESSAGE, "git")


def test_an_rsa_exponent_of_one_is_refused():
    # with it a "signature" is the padded hash itself: one that verified with any number as the key, no key held
    em = padded((PRIME.bit_length() + 7) // 8, signed_data(MESSAGE), "sha512")
    with pytest.raises(sshsig.SshSigError, match="^the RSA key's exponent must be odd, 3 or more, and 32 bits at most$"):
        sshsig.verify(rsa_signature(1, PRIME, em), MESSAGE, "git")


@pytest.mark.parametrize("e", [0, 2, 4, 65536], ids=str)
def test_an_rsa_exponent_no_key_has_is_refused(e):
    with pytest.raises(sshsig.SshSigError, match="^the RSA key's exponent must be odd, 3 or more, and 32 bits at most$"):
        sshsig.verify(rsa_signature(e, PRIME, 12345), MESSAGE, "git")


def test_the_findings_own_signature_is_refused_at_once(monkeypatch):
    # a modulus of 16,384 bits with an exponent as long, and any bytes as the signature: six seconds in one
    # `pow` before it was said not to match, and seven times that for each doubling
    n, e = (1 << 16383) + 12345, (1 << 16383) + 1
    monkeypatch.setattr(sshsig, "pow", lambda *a: pytest.fail("the key was used"), raising=False)
    with pytest.raises(sshsig.SshSigError, match="^the RSA key's exponent must be odd, 3 or more, and 32 bits at most$"):
        sshsig.verify(rsa_signature(e, n, 12345), MESSAGE, "git")


def test_an_rsa_signature_openssh_made_is_of_the_hash_its_type_names():
    key, _, _, _, kind, signature = fields(RSA_2048.signature())
    assert kind == b"rsa-sha2-512" and sshsig.verify(signature_of(key, kind, signature), MESSAGE) == RSA_2048.blob
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
        sshsig.verify(signature_of(key, b"rsa-sha2-256", signature), MESSAGE)


HASHED = bytes.fromhex(DIGEST_INFO["sha512"]) + hashlib.sha512(signed_data(MESSAGE)).digest()
FILL = 256 - 3 - len(HASHED)
PADDINGS = {
    "of type 2": b"\x00\x02" + b"\xff" * FILL + b"\x00" + HASHED,
    "of type 0": b"\x00\x00" + b"\xff" * FILL + b"\x00" + HASHED,
    "of zeros": b"\x00\x01" + b"\x00" * FILL + b"\x00" + HASHED,
    "with one byte that isn't ff": b"\x00\x01" + b"\xff" * (FILL - 1) + b"\xfe" + b"\x00" + HASHED,
    "without its end": b"\x00\x01" + b"\xff" * FILL + b"\xff" + HASHED,
    "with the hash at the end and anything before it": b"\x00\x01" + b"\x5a" * FILL + b"\x00" + HASHED,
    # the forgery an exponent of 3 allows where only the start is looked at: a short padding, the hash, then anything
    "of eight bytes, with the rest after the hash": b"\x00\x01" + b"\xff" * 8 + b"\x00" + HASHED + b"\x5a" * (FILL - 8),
    "with the hash alone": HASHED.rjust(256, b"\x00"),
}


@pytest.mark.parametrize("padding", PADDINGS.values(), ids=PADDINGS.keys())
def test_an_rsa_signature_with_another_padding_does_not_match(padding):
    # PKCS #1 v1.5: all of the number is compared, not the hash inside it
    assert len(padding) == 256 and padded(256, signed_data(MESSAGE), "sha512") == int.from_bytes(
        b"\x00\x01" + b"\xff" * FILL + b"\x00" + HASHED, "big")
    n, s = key_of_bits(2048, int.from_bytes(padding, "big"))
    with pytest.raises(sshsig.SshSigError, match="the signature doesn't match"):
        sshsig.verify(rsa_signature(3, n, s), MESSAGE, "git")


def test_an_rsa_signature_is_one_number_in_one_form():
    s = root(65537)
    assert sshsig.verify(rsa_signature(65537, PRIME, s), MESSAGE, "git")
    for same, size in ((s + PRIME, 0), (s, 275 if s.bit_length() <= 2200 else 277), (s, 277)):
        # the number with the key added to it comes to the same, and so does one with more or fewer bytes in front
        with pytest.raises(sshsig.SshSigError, match="doesn't match"):
            sshsig.verify(rsa_signature(65537, PRIME, same, size=size), MESSAGE, "git")
