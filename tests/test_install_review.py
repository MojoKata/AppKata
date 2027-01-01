"""Installing from a local web server (R4), and writing reviews with git (R8)."""

import email
import errno
import hashlib
import http.server
import inspect
import io
import json
import logging
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import urllib.response

import pytest

import devtools
import reqdocs
from appkata_core import assets, forges, install, review
from appkata_core.db import DB
from appkata_core.forges import Asset


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "www"
    root.mkdir()
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(root), **k)   # noqa: E731
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.RequestHandlerClass.log_message = lambda *a: None
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield root, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("APPKATA_APPS", str(tmp_path / "apps"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    return DB(str(tmp_path / "data" / "appkata.db"))


def _downloads():
    """Every file in the downloads folder (R4.8.2), under whichever app's name."""
    return sorted(os.path.join(d, n) for d, _, names in os.walk(install.downloads_dir()) for n in names)


# Linux's layout (AppImages, symbolic links, .desktop entries); Windows' is in tests/test_windows.py
linux_only = pytest.mark.skipif(os.name == "nt", reason="the Linux install layout")

APP = {"url": "https://github.com/demo/tool", "name": "Demo Tool", "version": "1.2.0", "date": "2026-09-01T00:00:00Z",
       "summary": "A demo", "icon": "", "repo": "demo/tool", "foreign": ""}


@linux_only
def test_appimage_with_forge_digest(env, server, tmp_path):
    root, base = server
    data = b"\x7fELF fake appimage"
    (root / "Tool-1.2.0-x86_64.AppImage").write_bytes(data)
    a = Asset("Tool-1.2.0-x86_64.AppImage", base + "/Tool-1.2.0-x86_64.AppImage", len(data),
              "sha256:" + hashlib.sha256(data).hexdigest())
    rec = install.install(env, APP, a, "appimage", [a])
    exe = rec["exec"]
    assert os.access(exe, os.X_OK) and open(exe, "rb").read() == data and rec["verified"] == "checksum"
    desktop = tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop"
    assert "Name=Demo Tool" in desktop.read_text()
    assert env.one("SELECT version FROM installs")["version"] == "1.2.0"
    install.uninstall(env, APP["url"])
    assert not os.path.exists(exe) and not desktop.exists() and env.one("SELECT * FROM installs") is None


def test_checksum_mismatch_installs_nothing(env, server, tmp_path):
    root, base = server
    (root / "Tool.AppImage").write_bytes(b"tampered")
    (root / "SHA256SUMS").write_text(hashlib.sha256(b"original").hexdigest() + "  Tool.AppImage\n")
    a = Asset("Tool.AppImage", base + "/Tool.AppImage")
    sums = Asset("SHA256SUMS", base + "/SHA256SUMS")
    with pytest.raises(install.InstallError, match="doesn't match its checksum"):
        install.install(env, APP, a, "appimage", [a, sums])
    assert not (tmp_path / "apps").exists() or not os.listdir(tmp_path / "apps")
    assert _downloads() == []                   # R4.8.2: the complete file that failed its checksum is deleted


_FILE = b"\x7fELF the program"
_SHA = hashlib.sha256(_FILE).hexdigest()
_OTHER = hashlib.sha256(b"another file").hexdigest()
_SHA512 = hashlib.sha512(_FILE).hexdigest()
# A release's other files, in the release's order, each with what it holds -> the one whose SHA-256 is used
_CHECKSUM_FILES = {
    "a .sha512 beside the file, and SHA256SUMS":                    # the finding's case
        ([("App.AppImage.sha512", f"{_SHA512}  App.AppImage\n"), ("SHA256SUMS", f"{_SHA}  App.AppImage\n")], "SHA256SUMS"),
    "a .sha512 beside the file, of the digest alone, and SHA256SUMS":
        ([("App.AppImage.sha512", _SHA512 + "\n"), ("SHA256SUMS", f"{_OTHER}  Other.AppImage\n{_SHA} *App.AppImage\n")], "SHA256SUMS"),
    "a list for another platform's files first":
        ([("arm64-SHA256SUMS.txt", f"{_OTHER}  App-arm64.AppImage\n"), ("x86_64-SHA256SUMS.txt", f"{_SHA}  App.AppImage\n")],
         "x86_64-SHA256SUMS.txt"),
    "a list of SHA-512 digests first":
        ([("checksums.txt", f"{_SHA512}  App.AppImage\n"), ("SHA256SUMS", f"{_SHA}  App.AppImage\n")], "SHA256SUMS"),
    "a list of MD5 digests first":
        ([("checksums", f"{hashlib.md5(_FILE).hexdigest()}  App.AppImage\n"), ("checksums.txt", f"{_SHA}  ./dist/App.AppImage\n")],
         "checksums.txt"),
    "the file's own .sha256 before any list":
        ([("SHA256SUMS", f"{_SHA}  App.AppImage\n"), ("App.AppImage.sha256", _SHA + "\n")], "App.AppImage.sha256"),
    "the file's own .sha256sum before any list":
        ([("sha256sums.txt", f"{_SHA}  App.AppImage\n"), ("App.AppImage.sha256sum", f"{_SHA}  App.AppImage\n")], "App.AppImage.sha256sum"),
    "the file's own .sha256 names another file":
        ([("App.AppImage.sha256", f"{_OTHER}  Other.AppImage\n"), ("SHA256SUMS", f"{_SHA}  App.AppImage\n")], "SHA256SUMS"),
    "a list that is missing, then one that is there":
        ([("SHA256SUMS", None), ("checksums.txt", f"{_SHA}  App.AppImage\n")], "checksums.txt"),
    "only a .sha512": ([("App.AppImage.sha512", f"{_SHA512}  App.AppImage\n")], ""),
    "only a .sha512 and a signature": ([("App.AppImage.sha512", _SHA512), ("App.AppImage.asc", "-----BEGIN PGP SIGNATURE-----")], ""),
    "no list names the file": ([("SHA256SUMS", f"{_OTHER}  Other.AppImage\n"), ("checksums.txt", f"{_SHA512}  App.AppImage\n")], ""),
    "nothing else in the release": ([], ""),
}


def _release_with(server, others, data=_FILE):
    """A release on the test's server: App.AppImage and its other files (a file whose text is None
    is listed and isn't there). -> (the file, the release's files)."""
    root, base = server
    (root / "App.AppImage").write_bytes(data)
    for name, text in others:
        if text is not None:
            (root / name).write_text(text, newline="\n")      # as the release has it: Windows would write each line end as two bytes
    a = Asset("App.AppImage", base + "/App.AppImage")
    return a, [a] + [Asset(name, f"{base}/{name}") for name, _ in others]


@pytest.mark.parametrize("release", list(_CHECKSUM_FILES))
def test_a_file_is_checked_against_the_first_of_its_releases_checksum_files_that_lists_it(env, server, release):
    """R4.4 (CR1.3-6): "Checks the file against `SHA256SUMS`, `*.sha256` or a forge-provided digest,
    when one exists". One checksum file was picked by its name, a `<file>.sha512` before any
    `SHA256SUMS`, and only that one was read, for 64 digits: a release with both was installed
    Unverified, and a file that didn't match its `SHA256SUMS` wasn't stopped. No test had a release
    with two such files. Here each of them, in each order, as a release publishes them."""
    others, used = _CHECKSUM_FILES[release]
    a, files = _release_with(server, others)
    assert install.expected_sha256(a, files)[:2] == (({_SHA}, used) if used else (set(), ""))
    # the same release with another file under that name: stopped wherever a SHA-256 of it is published
    a, files = _release_with(server, others, data=b"tampered")
    if used:
        with pytest.raises(install.InstallError, match=re.escape(f"doesn't match its checksum ({used})")):
            install.install(env, APP, a, "appimage", files)
        assert _downloads() == [] and env.one("SELECT * FROM installs") is None


@linux_only
def test_a_release_with_a_sha512_and_sha256sums_is_installed_as_checked(env, server, tmp_path):
    a, files = _release_with(server, _CHECKSUM_FILES["a .sha512 beside the file, and SHA256SUMS"][0])
    rec = install.install(env, APP, a, "appimage", files, portable=install.Portable(folder=str(tmp_path / "apps"), app_menu=False))
    assert (rec["verified"], rec["checksum_source"]) == ("checksum", "SHA256SUMS")


def _long_list(end, at=1 << 20):
    """A checksum list of other files that is `at` bytes long and ends with the text `end`."""
    line = _OTHER + "  filler-{:08d}.bin\n"
    n, rest = divmod(at - len(end), len(line.format(0)))
    return "".join(line.format(i) for i in range(n - 1)) + f"{_OTHER}  {'x' * (len(line.format(0)) - 67 + rest)}\n" + end


_MINE = f"{_SHA}  App.AppImage\n"
_NO_ANSWER = "http://127.0.0.1:1/"          # nothing listens there: the connection is refused
# A release's checksum files, as _CHECKSUM_FILES has them (a text that starts "http" is where the file
# is said to be) -> what the install is checked against, and the reason kept when that is nothing
_NO_CHECKSUM = {
    "a list that answers 404": ([("SHA256SUMS", None)], "", "couldn't read SHA256SUMS (HTTP 404)"),
    "a list on a server that doesn't answer": ([("SHA256SUMS", _NO_ANSWER)], "", "couldn't read SHA256SUMS"),
    "a list without the file": ([("SHA256SUMS", f"{_OTHER}  Other.AppImage\n")], "", "SHA256SUMS doesn't list this file"),
    "a list of another kind of digest": ([("checksums.txt", f"{_SHA512}  App.AppImage\n")], "", "checksums.txt doesn't list this file"),
    "an empty list": ([("SHA256SUMS", "")], "", "SHA256SUMS doesn't list this file"),
    "the file listed after the first 1 MB":
        ([("SHA256SUMS", _long_list("") + _MINE)], "", "SHA256SUMS is longer than 1 MB, and its first 1 MB doesn't list this file"),
    "the first 1 MB ends inside the line of a file whose name starts as this one's":
        ([("SHA256SUMS", _long_list(f"{_OTHER}  App.AppImage") + ".zsync\n" + _MINE)], "",
         "SHA256SUMS is longer than 1 MB, and its first 1 MB doesn't list this file"),
    "the file's own .sha256 answers 404 and the list is without it":
        ([("App.AppImage.sha256", None), ("SHA256SUMS", f"{_OTHER}  Other.AppImage\n")], "",
         "couldn't read App.AppImage.sha256 (HTTP 404); SHA256SUMS doesn't list this file"),
    # ...and where there is a checksum, or no checksum file at all, there is nothing to say
    "a list that answers 404, then one with the file": ([("SHA256SUMS", None), ("checksums.txt", _MINE)], "checksums.txt", ""),
    "the file listed at the end of the first 1 MB": ([("SHA256SUMS", _long_list(_MINE) + f"{_OTHER}  later.bin\n")], "SHA256SUMS", ""),
    "a list of just 1 MB, the file on its last line": ([("SHA256SUMS", _long_list(_MINE.rstrip()))], "SHA256SUMS", ""),
    "no checksum file": ([], "", ""),
    "only a .sha512": ([("App.AppImage.sha512", f"{_SHA512}  App.AppImage\n")], "", ""),
}


def _release_of(server, others):
    a, files = _release_with(server, [(n, None if str(t).startswith("http") else t) for n, t in others])
    return a, [Asset(f.name, t + f.name) if str(t := dict(others).get(f.name)).startswith("http") else f for f in files]


@pytest.mark.parametrize("release", list(_NO_CHECKSUM))
def test_a_checksum_file_that_gives_no_checksum_is_said_with_the_reason(server, release):
    """R4.4 (CR1.3-29): a checksum file that is there and can't be used is not "none exists". The
    install went on as Unverified with no word of it, as if the release published nothing."""
    others, used, why = _NO_CHECKSUM[release]
    a, files = _release_of(server, others)
    assert install.expected_sha256(a, files) == ({_SHA} if used else set(), used, why)


@linux_only
@pytest.mark.parametrize("release", list(_NO_CHECKSUM))
def test_an_install_that_couldnt_use_its_releases_checksum_file_keeps_why_in_its_record(env, server, tmp_path, caplog, release):
    others, used, why = _NO_CHECKSUM[release]
    a, files = _release_of(server, others)
    rec = install.install(env, APP, a, "appimage", files, portable=install.Portable(folder=str(tmp_path / "apps"), app_menu=False))
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    assert (rec["verified"], rec["checksum_source"], rec.get("checksum_reason")) == ("checksum" if used else "unverified", used, why or None)
    assert ("checked against no checksum: " + why in caplog.text) == bool(why)


# How a release names its file -> how its checksum list names it: (the list's text, the SHA-256s it gives for this file: none when no line is its)
_LISTED_AS = {
    "a path, listed by that path": ("dist/App.AppImage", f"{_OTHER}  dist/Other.AppImage\n{_SHA}  dist/App.AppImage\n", [_SHA]),       # the finding's case
    "a path, listed by the file's own name": ("dist/App.AppImage", f"{_SHA}  App.AppImage\n", [_SHA]),
    "a path, listed from the build's folder": ("dist/App.AppImage", f"{_SHA} *./dist/App.AppImage\n", [_SHA]),
    # #845's review, U01-3: a path against another path is another file, whatever the two end in. Each case here was
    # held to the other file's digest, and its install stopped as not matching a checksum the list doesn't give for it
    "a path, and the list has only a file of that name in another folder": ("dist/App.AppImage", f"{_SHA}  out/linux/App.AppImage\n", []),
    "one of two files of one name, and the list has only the other's path": ("windows/App.AppImage", f"{_SHA}  linux/App.AppImage\n", []),
    "a path, and the list has only that name under a longer path": ("dist/App.AppImage", f"{_SHA}  ./out/dist/App.AppImage\n", []),
    "a path by backslashes, and the list has only another folder's": ("windows\\App.AppImage", f"{_SHA}  linux/App.AppImage\n", []),
    "a path by backslashes, listed by that path": ("dist\\App.AppImage", f"{_SHA}  dist\\App.AppImage\n", [_SHA]),
    "a path by backslashes, listed with slashes": ("dist\\App.AppImage", f"{_SHA}  dist/App.AppImage\n", [_SHA]),
    "a name, listed by a path": ("App.AppImage", f"{_SHA}  ./dist/App.AppImage\n", [_SHA]),
    "a name, listed by it": ("App.AppImage", f"{_SHA}  App.AppImage\n", [_SHA]),
    "one of two files of one name, each listed by its path, this one last":
        ("x86_64/App.AppImage", f"{_OTHER}  arm64/App.AppImage\n{_SHA}  x86_64/App.AppImage\n", [_SHA]),
    "one of two files of one name, each listed by its path, this one first":
        ("x86_64/App.AppImage", f"{_SHA}  x86_64/App.AppImage\n{_OTHER}  arm64/App.AppImage\n", [_SHA]),
    "a path, and the list has only a file whose name ends as this one's": ("dist/App.AppImage", f"{_SHA}  dist/My-App.AppImage\n", []),
    "a path, and the list has only a folder of that name": ("dist/App.AppImage", f"{_SHA}  App.AppImage/readme.txt\n", []),
    "a path, and the list has only another file of its folder": ("dist/App.AppImage", f"{_SHA}  dist/Other.AppImage\n", []),
    # #845's review, N4 (the owner's decision A): the release names its file by the name alone, and the list has files of
    # that name in two folders. It doesn't say which one the release's file is, so the file passes as either of them; it
    # was held to the first line's, and stopped when it was the other. A third file under that name is still stopped.
    "a name, and the list has files of that name in two folders, this one last":
        ("App.AppImage", f"{_OTHER}  windows/App.AppImage\n{_SHA}  linux/App.AppImage\n", [_OTHER, _SHA]),
    "a name, and the list has files of that name in two folders, this one first":
        ("App.AppImage", f"{_SHA}  linux/App.AppImage\n{_OTHER}  windows/App.AppImage\n", [_OTHER, _SHA]),
    "a name, listed by it and by a path as well: its own line is the one": ("App.AppImage", f"{_OTHER}  old/App.AppImage\n{_SHA}  App.AppImage\n", [_SHA]),
    "a name, listed in two folders with one value": ("App.AppImage", f"{_SHA}  a/App.AppImage\n{_SHA}  b/App.AppImage\n", [_SHA]),
}


@pytest.mark.parametrize("named", list(_LISTED_AS))
def test_a_file_is_found_in_a_checksum_list_by_the_releases_name_for_it_or_by_its_own(env, server, named):
    """R4.4 (CR1.3-55): "the one a checksum file of the release lists for it". A list's line was cut
    to its last part and compared with the release's name for the file as it came, so a file the
    release named as a path (`dist/App.AppImage`) was on no line, listed by that path or by its own
    name: installed Unverified, "SHA256SUMS doesn't list this file", and a changed file not stopped.
    Every test's release named its file by a plain name. Here each way to name the file, on each
    side."""
    name, text, listed = _LISTED_AS[named]
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R4-installing-updating-and-uninstalling.md"), encoding="utf-8") as f:
        assert ("A list's line is the file's when it names the file as the release does, or when one of the two gives the file's name "
                "alone and the other a path that ends in it (`./dist/app.AppImage` for `app.AppImage`); a line for a file of that name "
                "in another folder is another file's. When more than one line is the file's and they differ (a release that names its "
                "file `app.bin` beside a list with `linux/app.bin` and `windows/app.bin`), the list doesn't say which one the file is, "
                "and the file passes when its SHA-256 is any of theirs.") in " ".join(f.read().split())
    root, base = server
    (root / "SHA256SUMS").write_text(text, newline="\n")
    a = Asset(name, base + "/App.AppImage")
    files = [a, Asset("SHA256SUMS", base + "/SHA256SUMS")]
    assert install.expected_sha256(a, files) == ((set(listed), "SHA256SUMS", "") if listed else (set(), "", "SHA256SUMS doesn't list this file"))
    (root / "App.AppImage").write_bytes(b"tampered")           # another file under that name: stopped where the list has it
    if listed:
        with pytest.raises(install.InstallError, match=re.escape("doesn't match its checksum (SHA256SUMS)")):
            install.install(env, APP, a, "appimage", files)
        assert _downloads() == [] and env.one("SELECT * FROM installs") is None


@linux_only
@pytest.mark.parametrize("first", ["linux", "windows"])
def test_a_file_named_alone_passes_as_either_file_of_that_name_its_list_has_and_as_no_other(env, server, tmp_path, first):
    # #845's review, N4. How it slipped past: every case above gives the file one line that can be its own. The class is
    # a list that doesn't say which of its lines is the file's, so the install itself is asked, with each of the two files
    # published under the release's name, in each order of the list, and with a third file under that name.
    root, base = server
    theirs = {"linux": _FILE, "windows": b"another file"}
    lines = [f"{hashlib.sha256(theirs[folder]).hexdigest()}  {folder}/App.AppImage" for folder in (first, "windows" if first == "linux" else "linux")]
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n", newline="\n")
    a = Asset("App.AppImage", base + "/App.AppImage")
    files = [a, Asset("SHA256SUMS", base + "/SHA256SUMS")]
    for n, data in enumerate(theirs.values()):
        (root / "App.AppImage").write_bytes(data)
        rec = install.install(env, APP, a, "appimage", files, portable=install.Portable(folder=str(tmp_path / f"apps{n}"), app_menu=False))
        assert (rec["verified"], rec["checksum_source"]) == ("checksum", "SHA256SUMS")
        env.x("DELETE FROM installs")
    (root / "App.AppImage").write_bytes(b"tampered")
    with pytest.raises(install.InstallError, match=re.escape("doesn't match its checksum (SHA256SUMS)")):
        install.install(env, APP, a, "appimage", files, portable=install.Portable(folder=str(tmp_path / "apps9"), app_menu=False))
    assert env.one("SELECT * FROM installs") is None
    assert install.expected_sha256(a, files) == ({_SHA, _OTHER}, "SHA256SUMS", "")


def test_a_release_whose_checksum_list_is_in_the_bsd_form_is_checked_against_it(env, server):
    # CR1, #855: "SHA256SUMS doesn't list this file" beside a list that has it, and a changed file not stopped
    root, base = server
    (root / "App.AppImage").write_bytes(_FILE)
    (root / "SHA256SUMS").write_text(f"SHA256 (Other.AppImage) = {_OTHER}\nSHA256 (App.AppImage) = {_SHA}\n", newline="\n")
    a = Asset("App.AppImage", base + "/App.AppImage")
    files = [a, Asset("SHA256SUMS", base + "/SHA256SUMS")]
    assert install.expected_sha256(a, files) == ({_SHA}, "SHA256SUMS", "")
    (root / "App.AppImage").write_bytes(b"tampered")
    with pytest.raises(install.InstallError, match=re.escape("doesn't match its checksum (SHA256SUMS)")):
        install.install(env, APP, a, "appimage", files)
    assert _downloads() == [] and env.one("SELECT * FROM installs") is None
    # a name's own brackets and its own ") = " are its own too: the BSD form is cut at the last one
    assert install._sha256_in(f"SHA256 (App (1).AppImage) = {_SHA}\n", "App (1).AppImage") == {_SHA}
    assert install._sha256_in(f"SHA256 (a) = b) = {_SHA}\n", "a) = b") == {_SHA}
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R4-installing-updating-and-uninstalling.md"), encoding="utf-8") as f:
        assert ("A list's line has one of two forms: `<SHA-256> <file>`, as `sha256sum` writes it (GNU's form), or "
                "`SHA256 (<file>) = <SHA-256>`, as `shasum --tag` and BSD's `sha256` write it (the BSD form).") in " ".join(f.read().split())


_LISTS_NOTHING = "{} doesn't list this file"
# A release of two programs and its checksum files, each holding one digest and no file name
# (how the release names the program, [(a checksum file, the digest in it)]) -> the file whose digest is this program's, the reason when none is
_ONE_DIGEST = {
    "a list holding the other file's digest":                          # the finding's case
        ("App.AppImage", [("SHA256SUMS", _OTHER)], "", _LISTS_NOTHING.format("SHA256SUMS")),
    "a list holding this file's digest": ("App.AppImage", [("SHA256SUMS", _SHA)], "", _LISTS_NOTHING.format("SHA256SUMS")),
    "a checksums.txt holding a digest": ("App.AppImage", [("checksums.txt", _OTHER)], "", _LISTS_NOTHING.format("checksums.txt")),
    "a platform's list holding a digest":
        ("App.AppImage", [("linux-sha256sums.txt", _OTHER)], "", _LISTS_NOTHING.format("linux-sha256sums.txt")),
    "a list holding a digest, then one that lists the file":
        ("App.AppImage", [("SHA256SUMS", _OTHER), ("checksums.txt", f"{_SHA}  App.AppImage")], "checksums.txt", ""),
    "the file's own .sha256": ("App.AppImage", [("App.AppImage.sha256", _SHA)], "App.AppImage.sha256", ""),
    "the file's own .sha256sum": ("App.AppImage", [("App.AppImage.sha256sum", _SHA)], "App.AppImage.sha256sum", ""),
    "the file's own .SHA256, as the release wrote it": ("App.AppImage", [("app.appimage.SHA256", _SHA)], "app.appimage.SHA256", ""),
    "the file's own .sha256, after a list holding a digest":
        ("App.AppImage", [("SHA256SUMS", _OTHER), ("App.AppImage.sha256", _SHA)], "App.AppImage.sha256", ""),
    "the own .sha256 of a file named as a path": ("dist/App.AppImage", [("dist/App.AppImage.sha256", _SHA)], "dist/App.AppImage.sha256", ""),
    "the other file's own .sha256 and a list holding a digest":
        ("App.AppImage", [("Other.AppImage.sha256", _OTHER), ("SHA256SUMS", _OTHER)], "", _LISTS_NOTHING.format("SHA256SUMS")),
}


@pytest.mark.parametrize("ends", ["", "\n", "\r\n", "  \n\n"])
@pytest.mark.parametrize("release", list(_ONE_DIGEST))
def test_a_digest_with_no_file_name_is_a_files_checksum_only_in_that_files_own_checksum_file(server, release, ends):
    """R4.4 (CR1.3-56): "the file's own first (`<file>.sha256`, `<file>.sha256sum`), then the
    release's lists". A file of one digest and no name was read as naming whichever file was looked
    for, in a list as well: every file of the release was held to that digest, and all but one were
    refused as not matching their checksum by a list that doesn't name them. The tests' bare digests
    were all in a `<file>.sha256`. Here one in each kind of checksum file, in a release of two
    programs."""
    name, sums, used, why = _ONE_DIGEST[release]
    root, base = server
    a, other = Asset(name, base + "/App.AppImage"), Asset("Other.AppImage", base + "/Other.AppImage")
    for i, (file, text) in enumerate(sums):
        (root / f"sums-{i}").write_bytes((text + ends).encode())
    files = [a, other] + [Asset(file, f"{base}/sums-{i}") for i, (file, _) in enumerate(sums)]
    assert install.expected_sha256(a, files) == ({_SHA} if used else set(), used, why)
    if len(sums) == 1 and not used:              # a list alone: the other program is held to its digest no more than this one
        assert install.expected_sha256(other, files) == (set(), "", why)


# What a checksum list's line can look like -> whether it is App.AppImage's
_LINES = {
    f"{_SHA}  App.AppImage": True, f"{_SHA} App.AppImage": True, f"{_SHA} *App.AppImage": True, f"{_SHA}\tApp.AppImage": True,
    f"{_SHA}  App.AppImage  \t ": True, f"  {_SHA}  App.AppImage": True, f"{_SHA}  App.AppImage\r": True,
    f"{_SHA.upper()}  App.AppImage": True, f"{_SHA}   *./App.AppImage": True,
    f"{_SHA}App.AppImage": False, f"{_SHA}": False, f"{_SHA}  ": False, f"{_SHA}  *": False, f"{_SHA[:63]}  App.AppImage": False,
    f"{_SHA}0  App.AppImage": False, f"{_SHA[:63]}g  App.AppImage": False, f"{_SHA}  App.AppImage x": False,
    f"{_SHA}  x App.AppImage": False, f"{_SHA}  **App.AppImage": False, f"App.AppImage  {_SHA}": False,
    "": False,
    # CR1, #855: the BSD form, `SHA256 (<file>) = <SHA-256>`, as `shasum --tag` and BSD's `sha256` write it. It was read
    # as no line at all, since every line here that held a digest began with it. Each part of the form is asked.
    f"SHA256 (App.AppImage) = {_SHA}": True, f"SHA256 (App.AppImage) = {_SHA.upper()}": True, f"  SHA256 (App.AppImage) = {_SHA}  ": True,
    f"SHA256 (App.AppImage) = {_SHA}\r": True, f"SHA256 (./dist/App.AppImage) = {_SHA}": True,
    f"SHA256 (Other.AppImage) = {_SHA}": False, f"SHA256 (App.AppImage) = {_SHA[:63]}": False, f"SHA256 (App.AppImage) = {_SHA}0": False,
    f"SHA256 () = {_SHA}": False, f"SHA256 (App.AppImage = {_SHA}": False, f"SHA256 (App.AppImage) {_SHA}": False,
    f"SHA256(App.AppImage)= {_SHA}": False,                 # openssl's own form, which is neither
    f"SHA512 (App.AppImage) = {_SHA}": False, f"SHA1 (App.AppImage) = {_SHA}": False, f"MD5 (App.AppImage) = {_SHA}": False,
    f"SHA256 (App.AppImage) = {_SHA} x": False, f"SHA256 (*App.AppImage) = {_SHA}": False,
}


@pytest.mark.parametrize("line", list(_LINES))
def test_the_lines_of_a_checksum_list_that_name_a_file(line):
    """R4.4: a line is a SHA-256 of 64 hex digits, spaces, and the file's name (after `*`, as
    sha256sum marks a file read as binary), whatever space is around them."""
    for text in (line, line + "\n", f"{_OTHER}  Other.AppImage\n{line}\n{_OTHER}  More.AppImage\n"):
        assert install._sha256_in(text, "App.AppImage") == ({_SHA} if _LINES[line] else set())
    assert install._sha256_in(f"{_SHA}  My  App.AppImage\n", "My  App.AppImage") == {_SHA}     # a name's own spaces are its own


_N = (1 << 20) - 200                # with a line or two more, the 1 MB that is read of a checksum file
_MINE_LINE = f"{_SHA}  App.AppImage\n"
# 1 MB that a release can publish as a checksum file -> (whether it is read as the file's own, what it gives for App.AppImage)
_SLOW_LISTS = {
    "a name, a long run of spaces, and one more character": (_OTHER + " x" + " " * _N + "y\n" + _MINE_LINE, False, _SHA),     # the finding's case
    "the same with tabs": (_OTHER + " x" + "\t" * _N + "y\n" + _MINE_LINE, False, _SHA),
    "many names, each with a run of spaces in it": ((_OTHER + " x" + " " * 1000 + "y" + " " * 1000 + "z\n") * (_N // 2070) + _MINE_LINE, False, _SHA),
    "one name of many runs of spaces": (_OTHER + " " + ("x" + " " * 50) * (_N // 51) + "y\n" + _MINE_LINE, False, _SHA),
    "a long run of spaces before the name": (_OTHER + " " * _N + "x\n" + _MINE_LINE, False, _SHA),
    "a long run of spaces after this file's name": (_SHA + "  App.AppImage" + " " * _N, False, _SHA),
    "a long run of spaces before this file's line": (" " * _N + _MINE_LINE, False, _SHA),
    "a line of spaces and one character": (" " * _N + "y\n" + _MINE_LINE, False, _SHA),
    "a line of nothing but hex digits": ("a" * _N + "\n" + _MINE_LINE, False, _SHA),
    "a digest, a space and a name of 1 MB": (_OTHER + " " + "x" * _N + "\n" + _MINE_LINE, False, _SHA),
    "empty lines": ("\n" * _N + _MINE_LINE, False, _SHA),
    "the BSD form with a name of 1 MB": ("SHA256 (" + "x" * _N + ") = " + _OTHER + "\n" + _MINE_LINE, False, _SHA),
    "the BSD form with a name of nothing but its own ends": ("SHA256 (" + ") = " * (_N // 4) + "\n" + _MINE_LINE, False, _SHA),
    "many lines that start as the BSD form does": ("SHA256 (\n" * (_N // 9) + f"SHA256 (App.AppImage) = {_SHA}\n", False, _SHA),
    "the file's own digest between runs of spaces": (" " * (_N // 2) + _SHA + " \n" * (_N // 4), True, _SHA),
    "the file's own digest, runs of spaces and one more character": (" " * (_N // 2) + _SHA + " " * (_N // 2) + "y", True, ""),
    "the file's own, spaces and no digest": (" " * _N + "y", True, ""),
}
_READ_THEM = """
import json, sys, time
from appkata_core import install
out = {}
for name, (text, own, gives) in json.load(sys.stdin).items():
    start = time.perf_counter()
    out[name] = ["".join(install._sha256_in(text, "App.AppImage", own)), time.perf_counter() - start]
    print(name, out[name], file=sys.stderr, flush=True)
json.dump(out, sys.stdout)
"""


# #845's review, U07-5. How it slipped past: 509ed20 changed what the two functions return, from "" to a set, and
# their docstrings to "None"; the tests compare with `set()`, which an empty frozenset equals, so nothing read what
# "nothing" is. A caller written from the docstring (`if want is None`) takes an empty set for a checksum, and no
# file's SHA-256 is in it: every file refused. The class is a docstring that promises a value the function's own
# return type has no room for, so every function of appkata_core is read: one whose return type has no None in it
# doesn't say "None when".
# ...which read only the words "None when", and only a module's own functions: "None for", "or None", "returns None"
# and every method went unread, and pkgbackend.apt_installed_sources, typed a list, still said "None for a version only
# `/var/lib/dpkg/status` has" where it gives an empty list (#845's pass 5, P5-5 and P5-6; CR1, #919 and #920). How
# that slipped past: the check was written from the two docstrings it was made for, by their words. The class is a
# check that knows a fault by one of its spellings, so every way a docstring says None is read, in functions and
# methods of both packages, and what is left is named below, each with why it is no promise of a return value.
_SAYS_NONE = re.compile(r"\bNone (when|for|if|where|unless|on)\b|\bor None\b|\b[Rr]eturns? None\b|\bgives? None\b|\bNone otherwise\b|\belse None\b")
_NONE_OF_A_PARAMETER = {            # the docstring says None of something it is given, not of what it gives
    "appkata_core.install.rewrite_launcher": '`app["sandbox"]`',
    "appkata_core.sandbox.build_launcher": "`appimage_path`",
    "appkata_core.sandbox.resolve": "`user`",
    "appkata_core.trustfile.reviews_over_versions": "table:",
    "appkata.backend.Backend._updates_itself": "`sbx`",
}
# The same fault in a file another open unit holds (U57, gitsig.py): reported as a finding, and taken off here with its fix.
_NONE_STILL_SAID: dict[str, str] = {}      # Owned.built_on, once here, went with #965 (U57, its P2-5)


def _functions_and_methods(module):
    import inspect
    for name, fn in inspect.getmembers(module, inspect.isfunction):
        yield name, fn
    for cls_name, cls in inspect.getmembers(module, inspect.isclass):
        if cls.__module__ == module.__name__:
            for name, member in vars(cls).items():
                member = getattr(member, "__func__", None) or getattr(member, "fget", None) or member
                if inspect.isfunction(member):
                    yield f"{cls_name}.{name}", member


def test_no_function_says_it_gives_none_when_its_return_type_has_no_none():
    import importlib
    import pkgutil
    import appkata
    import appkata_core
    nothing = install._sha256_in("", "App.AppImage"), install._sha256_in("no checksum here\n", "App.AppImage", own=True)
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    assert all(isinstance(n, frozenset) and not n for n in (*nothing, install.expected_sha256(a, [a])[0]))
    assert "An empty set when" in install._sha256_in.__doc__ and "An empty set when" in install.expected_sha256.__doc__
    from appkata_core import pkgbackend
    assert pkgbackend.apt_installed_sources("demo:\n  Installed: 1.0\n *** 1.0 100\n        100 /var/lib/dpkg/status\n") == []
    assert "An empty list for a version only `/var/lib/dpkg/status` has" in " ".join(pkgbackend.apt_installed_sources.__doc__.split())
    read, methods, says, unread = 0, 0, {}, set()
    for package in (appkata_core, appkata):
        for found in pkgutil.iter_modules(package.__path__):
            if found.name == "__main__":        # the program itself: importing it starts AppKata
                continue
            try:
                module = importlib.import_module(f"{package.__name__}.{found.name}")
            except ImportError:                 # another platform's, or no PySide6 here
                unread.add(f"{package.__name__}.{found.name}")
                continue
            for name, fn in _functions_and_methods(module):
                returns = getattr(fn, "__annotations__", {}).get("return")
                if fn.__module__ != module.__name__ or not isinstance(returns, str) or "None" in returns or "Optional" in returns:
                    continue
                read, methods = read + 1, methods + ("." in name)
                doc = " ".join((fn.__doc__ or "").split())
                if found_in := _SAYS_NONE.search(doc):
                    says[f"{module.__name__}.{name}"] = doc[max(0, found_in.start() - 90):found_in.end() + 60]
    assert read > 600 and methods > 150
    allowed = {**_NONE_OF_A_PARAMETER, **_NONE_STILL_SAID}
    wrong = {name: text for name, text in says.items() if name not in allowed}
    assert wrong == {}, "says it gives None, and its return type has no None"
    # ...and each name set aside is still there to be set aside, for the reason given: a list that only grows hides the next one
    for name, what in allowed.items():
        if not any(name.startswith(module + ".") for module in unread):
            assert name in says and what in says[name], (name, says.get(name))


def test_a_checksum_file_of_1_mb_is_read_at_once_whatever_its_lines_hold():
    """R4.4 (CR1.3-59): a checksum file is the release author's text, and up to 1 MB of it is read.
    A line of a digest, a name and a run of spaces before one more character took the pattern that
    read it a time growing with the square of the run: about 40 minutes at 1 MB, in the install's
    thread, with every other thread waiting on it. No test read a checksum file for how long it
    took. Here each shape of 1 MB a pattern could be slow on, read in a process of its own, so one
    that never ends is stopped and fails here."""
    src = os.path.dirname(os.path.dirname(os.path.abspath(install.__file__)))
    try:
        r = subprocess.run([sys.executable, "-c", _READ_THEM], input=json.dumps(_SLOW_LISTS), capture_output=True, text=True,
                           timeout=120, env={**os.environ, "PYTHONPATH": src, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired as e:
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else e.stderr or ""
        pytest.fail(f"still reading after 120 s; read before it:\n{err[-2000:]}")
    assert r.returncode == 0, r.stderr[-2000:]
    took = json.loads(r.stdout)
    assert {name: got for name, (got, _) in took.items()} == {name: gives for name, (_, _, gives) in _SLOW_LISTS.items()}
    assert {name: s for name, (_, s) in took.items() if s > 5} == {}


def test_the_checksum_files_of_a_release_are_the_files_own_then_its_lists_and_never_another_digests():
    A = lambda *names: [Asset(n, "https://example.org/" + n) for n in names]      # noqa: E731
    rel = A("App.AppImage", "SHA256SUMS", "App.AppImage.sha512", "App.AppImage.SHA256", "checksums.txt", "App.AppImage.sha256sum",
            "App.AppImage.md5", "Other.AppImage.sha256", "linux-sha256sums.txt", "App.AppImage.asc", "SHA512SUMS", "notes.txt")
    assert [x.name for x in assets.checksums_for(rel[0], rel)] == ["App.AppImage.SHA256", "App.AppImage.sha256sum", "SHA256SUMS",
                                                                   "checksums.txt", "linux-sha256sums.txt"]
    assert assets.checksum_for(rel[0], rel).name == "App.AppImage.SHA256"
    for only in ("App.AppImage.sha512", "SHA512SUMS", "Other.AppImage.sha256", "App.AppImage.asc"):
        rel = A("App.AppImage", only)
        assert assets.checksums_for(rel[0], rel) == [] and assets.checksum_for(rel[0], rel) is None


@linux_only
def test_tarball_and_foreign_refused(env, server):
    root, base = server
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, mode, body in (("tool-1.2/tool", 0o755, b"#!/bin/sh\necho hi\n"), ("tool-1.2/README", 0o644, b"hi")):
            info = tarfile.TarInfo(name); info.size = len(body); info.mode = mode
            tf.addfile(info, io.BytesIO(body))
    (root / "tool-1.2-linux-x86_64.tar.gz").write_bytes(buf.getvalue())
    a = Asset("tool-1.2-linux-x86_64.tar.gz", base + "/tool-1.2-linux-x86_64.tar.gz")
    rec = install.install(env, {**APP, "name": "tool"}, a, "tarball", [a])
    assert rec["exec"].endswith("tool-1.2/tool") and rec["verified"] == "unverified"
    with pytest.raises(install.InstallError, match="installed another way"):
        install.install(env, {**APP, "foreign": "/usr/share/applications/tool.desktop"}, a, "tarball", [a])


def _agents_of(home: str) -> list[str]:
    """The gpg-agent and scdaemon processes started for a GnuPG home, by their command lines (Linux)."""
    found = []
    for pid in (p for p in os.listdir("/proc") if p.isdigit()) if os.path.isdir("/proc") else []:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                words = f.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if os.path.basename(words[0]) in ("gpg-agent", "scdaemon") and home in words:
            found.append(" ".join(words).strip())
    return found


# CR1, #892. test_review_commit_and_push_rules left its gpg-agent (and that agent's scdaemon) running after pytest
# ended, and so did the demo data's build, for its homes, and tests/test_trust.py's test of the same rules: one pair
# a run, still there hours later. Each was stopped where it was found (#1031, the trust tests' fixture,
# scripts/demo_data.py), and nothing asked the class: a process a test started that outlives it. So every test of
# this file, and of tests/test_trust.py, which takes this fixture, is held to it: an agent for a home under the
# run's own temp place that wasn't there before the test is gone when the test ends. Only this run's place is
# looked at, so another run on the machine, and the user's own agent, are never counted.
def _agents_under(place: str) -> set[str]:
    """The gpg-agent and scdaemon processes whose home is under `place`, by their command lines (Linux)."""
    found = set()
    top = os.path.realpath(place).rstrip(os.sep) + os.sep
    for pid in (p for p in os.listdir("/proc") if p.isdigit()) if os.path.isdir("/proc") else []:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                words = f.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if os.path.basename(words[0]) in ("gpg-agent", "scdaemon") and any(os.path.realpath(w).startswith(top) for w in words[1:] if w.startswith(os.sep)):
            found.add(f"{pid}: " + " ".join(words).strip())
    return found


def _left_after(place: str, before: set[str], seconds: float = 30) -> set[str]:
    """The agents under `place` that weren't in `before` and are still running once they have had `seconds` to
    end: gpgconf's kill returns before the agent has gone."""
    until = time.monotonic() + seconds
    while (left := _agents_under(place) - before) and time.monotonic() < until:
        time.sleep(0.05)
    return left


@pytest.fixture(autouse=True)
def no_gpg_agent_outlives_its_test(tmp_path_factory):
    place = str(tmp_path_factory.getbasetemp())
    before = _agents_under(place)
    yield
    left = _left_after(place, before)
    assert not left, "a gpg-agent this test started is still running (stop it with `gpgconf --kill all` for its home):\n" + "\n".join(sorted(left))


@linux_only     # (Linux's list of processes; every Linux tier that runs this file has gpg, as its signing tests need)
def test_an_agent_a_test_started_and_didnt_stop_is_seen_and_one_it_stopped_isnt(tmp_path, tmp_path_factory):
    place = str(tmp_path_factory.getbasetemp())
    before = _agents_under(place)
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}
    try:
        assert subprocess.run(["gpg-connect-agent", "/bye"], env=env, capture_output=True, timeout=60).returncode == 0     # starts the home's agent
        started = _agents_under(place) - before
        assert len(started) == 1 and str(home) in next(iter(started)) and _agents_of(str(home))
        assert _left_after(place, before, seconds=0.3) == started       # what the fixture would fail this test with, had it left it
        assert _agents_under(str(tmp_path / "elsewhere")) == set()       # ...and another place's check doesn't count it
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True, timeout=60)
    assert _left_after(place, before) == set() and _agents_of(str(home)) == []


def test_review_commit_and_push_rules(tmp_path):
    repo = tmp_path / "reviews"
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(bare)], check=True)
    path = str(repo / "AppKata.md")
    st = review.repo_state(path)
    assert st.in_repo and st.remote == str(bare) and not st.signs
    # unsigned: committed, never pushed (R8.5)
    r = review.save(path, "LocalSend", "https://github.com/localsend/localsend", ["foss"], 4, 5, "Good.", commit=True, push=True)
    assert r.committed and not r.signed and not r.pushed and "isn't signed" in r.error
    assert review.current(path, "LocalSend", "https://github.com/localsend/localsend")["trust"] == 4
    if shutil.which("gpg"):
        home = str(tmp_path / "gnupg")
        fpr, _ = devtools.gpg_keygen(home, "You <you@example.com>")
        os.environ["GNUPGHOME"] = home
        try:
            subprocess.run(["git", "-C", str(repo), "config", "user.signingkey", fpr], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "commit.gpgsign", "true"], check=True)
            r = review.save(path, "LocalSend", "https://github.com/localsend/localsend", ["foss"], 5, 5, "Better.", commit=True, push=True)
            assert r.signed and r.pushed, r.error
            log = subprocess.run(["git", "--git-dir", str(bare), "log", "--format=%s", "main"], capture_output=True, text=True).stdout
            assert "Review LocalSend" in log
        finally:
            # The signing started a gpg-agent for this home (and it a scdaemon), which outlived the test and the whole
            # run: two processes a run, left on the machine (CR1 #1031). They are stopped here, as the trust tests stop theirs.
            if shutil.which("gpgconf"):
                subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": home}, capture_output=True)
            del os.environ["GNUPGHOME"]
        assert _agents_of(home) == []


# Pass 3 of #1096's review, P3-2. How it slipped past: round 2 made the writer and the commit step follow a review
# file's link, and its tests wrote through a link but never committed through one, and every repository a test made
# held the file itself. The class is "which repository is the file in" answered in more than one place. The
# harness: a link in one repository to the file in another, through every asker of that question (the dialog's
# state, a save's commit, Update URL's, Amend with signing), each git run's repository recorded.
# Pass 4 of #1096's review, P4-20. How it slipped past: round 3's test of the two steps side by side held the order
# the lock's comment names (a commit step that ran meanwhile), and the save's commit read the file again after its
# `git add`, so the other order was open: a write of the file inside a save's own step. The class is P3-4's, two
# writers of one file with a commit between. The harness: the move's write at each point of a save's step where
# another thread could run (as the window's thread does), with what each commit holds and what the move's step
# then answers.
@pytest.mark.parametrize("lands", ["before the save's add", "before the save's commit", "before the save's write"])
def test_a_saves_commit_holds_what_the_save_wrote_and_a_move_beside_it_has_a_commit_to_name(tmp_path, monkeypatch, lands):
    import threading
    from appkata_core import gitsig, sync
    repo = tmp_path / "reviews"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path = repo / "AppKata.md"
    old, new = "https://github.com/example/demo", "https://github.com/example/demo-studio"
    path.write_text("# Mine\n\n| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
                    f"| Demo | {old} | foss | 4 | |\n", encoding="utf-8")
    (repo / "notes.txt").write_text("mine\n")
    git("add", "AppKata.md")
    git("commit", "-q", "-m", "Reviews")
    git("add", "notes.txt")                 # something of the user's own, staged for a commit of theirs
    real, moved = gitsig.git, []

    def the_move():                         # as the window's thread does: the write, which takes the file's lock alone
        moved.append(sync.move_own_review(str(path), old, new))

    def with_a_move(top, *args, **how):
        if not moved and ((lands == "before the save's add" and args[0] == "add")
                          or (lands == "before the save's commit" and args[0] == "commit")):
            other = threading.Thread(target=the_move)
            other.start()
            other.join(1 if args[0] == "add" else 30)       # (held out until the save's text is staged: it waits for the file's lock)
            assert other.is_alive() == (args[0] == "add")
            out = real(top, *args, **how)
            return out
        return real(top, *args, **how)
    monkeypatch.setattr(gitsig, "git", with_a_move)
    if lands == "before the save's write":
        the_move()
    saved = review.save(str(path), "Other", "https://github.com/example/other", ["foss"], 3, None, "Fine.", commit=True)
    for thread in [t for t in threading.enumerate() if t is not threading.current_thread() and t.name.startswith("Thread-")]:
        thread.join(30)
    assert saved.committed and not saved.error and moved and moved[0].apps == ["Demo"]
    text = path.read_text(encoding="utf-8")
    assert f"| Demo | {new} |" in text and "| Other |" in text                  # the file has both, whatever the order
    in_save = git("show", "HEAD:AppKata.md")
    assert git("log", "-1", "--format=%s").strip() == "Review Other" and "| Other |" in in_save
    assert git("show", "--name-only", "--format=", "HEAD").split() == ["AppKata.md"]        # the review file alone
    assert "A  notes.txt" in git("status", "--porcelain").split("\n")                        # the user's own is staged still
    if lands == "before the save's write":
        # the save wrote over the moved file, and its commit is of the whole file: the moved row is in it
        assert f"| Demo | {new} |" in in_save
    else:
        # the move's write came inside the save's step: the save's commit holds what the save wrote, and no more
        assert f"| Demo | {old} |" in in_save and new not in in_save
    # the move's own commit step, in its turn: a commit of its own, or the commit that holds its row already
    res = sync.commit_moved_review(str(path), ["Demo"])
    subjects = git("log", "--format=%s").split("\n")[:-1]
    if lands == "before the save's write":
        assert subjects == ["Review Other", "Reviews"] and res.committed == git("rev-parse", "HEAD").strip() and not res.error
    else:
        assert subjects == ["Review Demo", "Review Other", "Reviews"] and res.committed == git("rev-parse", "HEAD").strip()
        assert f"| Demo | {new} |" in git("show", "HEAD:AppKata.md")
    assert git("status", "--porcelain").strip() == "A  notes.txt"


# Pass 4 of #1096's review, P4-11. How it slipped past: every git run of the commit step was inside its `try` but the
# last, the read of the signature, which a test only ever answered; a run out of time raises with `check=False`
# too. The class: a step's later failure reported as the step's failure. The harness: that one run raising, through
# the step itself, a save and the move's step, with what was committed and what is answered.
@pytest.mark.parametrize("push", [False, True])
def test_a_commit_whose_signature_read_fails_is_answered_as_committed(tmp_path, monkeypatch, push):
    from appkata_core import gitsig, sync
    repo = tmp_path / "reviews"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
    path = repo / "AppKata.md"
    real, pushes = gitsig.git, []

    def git(top, *args, **how):
        # (neither reading of the signature answers: git's own, which runs the signature's check, and the commit's
        # header, which is read where that one fails)
        if args[0] == "log" and "--format=%G?" in args:
            raise gitsig.GitError("git log timed out")
        if args[0] == "cat-file":
            raise gitsig.GitError("git cat-file timed out")
        if args[0] == "push":
            pushes.append(args)
        return real(top, *args, **how)
    monkeypatch.setattr(gitsig, "git", git)
    res = review.save(str(path), "Demo", "https://github.com/example/demo", ["foss"], 4, None, "Good.", commit=True, push=push)
    head = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%H %s"], check=True, capture_output=True, text=True).stdout.split(None, 1)
    # not known, which is None: never False, which the Audit would keep as "not signed" for good (pass 5, P5-15)
    assert head[1].strip() == "Review Demo" and res.saved and res.committed == head[0] and res.signed is None and not res.pushed and pushes == []
    assert (res.why, res.cause) == ("signature", "git cat-file timed out")
    assert res.error == f"Commit {head[0][:7]}'s signature couldn't be read (git cat-file timed out)" + (", so it wasn't pushed." if push else ".")
    # the move's step answers the same way, of its own commit
    assert sync.move_own_review(str(path), "https://github.com/example/demo", "https://github.com/example/demo-studio").apps == ["Demo"]
    res = sync.commit_moved_review(str(path), ["Demo"], push)
    assert res.committed and res.committed != head[0] and res.why == "signature" and res.signed is None and pushes == []
    # Amend with signing, whose signing went through, says the same of its commit and never "Signing failed": that
    # offered the amend again, another rewrite of the last commit (P5-28). (The signing itself is left out: no key.)
    monkeypatch.setattr(gitsig, "git", lambda top, *args, **how: git(top, *(a for a in args if a != "-S"), **how))
    res = review.amend_signed(str(path))
    now = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    assert (res.committed, res.signed, res.why) == (now, None, "signature")
    assert res.error == f"Commit {now[:7]}'s signature couldn't be read (git cat-file timed out)."


def test_a_commit_whose_signature_git_cant_check_in_time_is_read_from_the_commit_itself(tmp_path, monkeypatch):
    """Pass 5 of #1096's review, P5-15: git runs the signature's check only for a commit that carries one, so a
    check out of time is of a signed commit, which the commit's own header says with no program run."""
    from appkata_core import gitsig
    repo = tmp_path / "reviews"
    repo.mkdir()

    def git(*args, **how):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, **how).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path = repo / "AppKata.md"
    path.write_text("# Mine\n", encoding="utf-8")
    git("add", "AppKata.md")
    git("commit", "-q", "-m", "Reviews")
    plain = git("rev-parse", "HEAD").strip()
    head, message = git("cat-file", "commit", "HEAD").split("\n\n", 1)
    signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQEzBAABCAAdFiEE\n -----END PGP SIGNATURE-----"
    signed = git("hash-object", "-t", "commit", "-w", "--stdin", input=f"{head}\n{signature}\n\n{message}").strip()
    real = gitsig.git

    def slow_check(top, *args, **how):
        if args[0] == "log" and "--format=%G?" in args:
            raise gitsig.GitError("git log timed out")
        return real(top, *args, **how)
    monkeypatch.setattr(gitsig, "git", slow_check)
    assert review._signed(str(repo), signed) is True and review._signed(str(repo), plain) is False
    git("update-ref", "HEAD", signed)
    last = review.last_commit_of(str(path))
    assert (last.committed, last.signed, last.why) == (signed, True, "")


# Pass 5 of #1096's review, P5-18 and P5-19. How they slipped past: round 4 made the step's commit from an index of
# its own for P4-20, and held what that commit holds in a repository with nothing going on; `git commit -- <file>`,
# which it replaced, was refused by git in a merge, and no test had asked for that refusal. The class: a git
# command swapped for another whose preconditions git checked for us. The harness: each operation a user can be in
# the middle of, stopped on a conflict by real git, through a save's step and the move's, with the repository's
# state read before and after.
@pytest.mark.parametrize("doing", ["a merge", "a cherry-pick", "a revert", "a rebase"])
def test_the_commit_step_makes_no_commit_inside_what_the_user_has_in_progress(tmp_path, doing):
    from appkata_core import sync, wording
    repo = tmp_path / "reviews"
    repo.mkdir()

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(repo), *args], check=check, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path = repo / "AppKata.md"
    old, new = "https://github.com/example/demo", "https://github.com/example/demo-studio"
    assert review.save(str(path), "Demo", old, ["foss"], 4, None, "Good.", commit=True).committed
    (repo / "notes.txt").write_text("first\n")
    git("add", "notes.txt")
    git("commit", "-q", "-m", "Notes")
    git("checkout", "-q", "-b", "other")
    (repo / "notes.txt").write_text("theirs\n")
    (repo / "other.txt").write_text("the other side's\n")
    git("add", "notes.txt", "other.txt")
    git("commit", "-q", "-m", "Theirs")
    git("checkout", "-q", "main")
    (repo / "notes.txt").write_text("mine\n")
    git("commit", "-q", "-am", "Mine")
    if doing == "a revert":
        (repo / "notes.txt").write_text("mine, again\n")
        git("commit", "-q", "-am", "Mine again")
    stopped = {"a merge": ("merge", "other"), "a cherry-pick": ("cherry-pick", "other"), "a revert": ("revert", "--no-edit", "HEAD~1"),
               "a rebase": ("rebase", "other")}[doing]
    assert subprocess.run(["git", "-C", str(repo), *stopped], capture_output=True).returncode != 0          # stopped on the conflict
    state = lambda: (git("rev-parse", "HEAD"), sorted(git("status", "--porcelain").splitlines()), sorted(os.listdir(repo / ".git")))
    head, status, kept = state()
    assert "UU notes.txt" in status and not any("AppKata.md" in line for line in status)
    # a save's step: the review is written, and nothing is staged or committed
    res = review.save(str(path), "Other", "https://github.com/example/other", ["foss"], 3, None, "Fine.", commit=True, push=True)
    says = f"Review not committed: {doing} is in progress in {review.repo_state(str(path)).top} (finish it, then save again)"
    assert (res.saved, res.committed, res.error, res.why) == (True, "", says, "in-progress") and res.cause == says[22:].split(" (")[0]
    assert "| Other |" in path.read_text(encoding="utf-8")
    assert state() == (head, sorted([*status, " M AppKata.md"]), kept)          # written, not staged; the operation as it was
    # ...and the move's, in its own words
    assert sync.move_own_review(str(path), old, new).apps == ["Demo"]
    res = sync.commit_moved_review(str(path), ["Demo"], push=True)
    assert (res.committed, res.why, res.error) == ("", "in-progress", says)
    assert wording.say(sync.REVIEW_MOVED_IN_PROGRESS, cause=res.cause, path=str(path)) == (
        f"Review moved, not committed: {res.cause} (finish it, then commit {path} yourself)")
    assert state() == (head, sorted([*status, " M AppKata.md"]), kept)
    said = " ".join(reqdocs.item("R8.5").split())
    assert ("Where you have a merge, a cherry-pick, a revert or a rebase in progress in that repository, AppKata makes no commit, which "
            "would end it or land inside it, and stages nothing: the review is saved, and the dialog says \"Review not committed: a merge "
            "is in progress in <repository> (finish it, then save again)\", naming which it is.") in said
    assert wording.MESSAGES.names(review.NOT_COMMITTED_IN_PROGRESS) == {"what", "repository"}


# Pass 5 of #1096's review, P5-24. How it slipped past: the own index was held to what its commit holds, never to
# what making it costs, and every test's repository had two or three files. The class: a git command whose cost
# grows with the repository, not with the change. The harness: a clean filter that counts its runs, over a
# repository of many files, around one save's commit.
def test_a_saves_commit_reads_the_review_file_and_no_other_file_of_the_repository(tmp_path):
    if os.name == "nt":
        pytest.skip("the counting filter is a POSIX shell command")
    repo, runs = tmp_path / "reviews", tmp_path / "runs"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    for n in range(40):
        (repo / f"file{n}.txt").write_text(f"{n}\n")
    (repo / ".gitattributes").write_text("* filter=counting\n")
    path = repo / "AppKata.md"
    assert review.save(str(path), "Demo", "https://github.com/example/demo", ["foss"], 4, None, "Good.").saved
    (repo / "staged.txt").write_text("the user's own, staged\n")
    for name in os.listdir(repo):           # (files older than the index: git reads again one as new as its index, whoever asks)
        if name != ".git":
            os.utime(repo / name, (time.time() - 3600,) * 2)
    git("add", ".")
    git("reset", "-q", "--", "staged.txt")
    git("commit", "-q", "-m", "Files")
    git("add", "staged.txt")
    git("config", "filter.counting.clean", f"sh -c 'echo run >> {shlex.quote(str(runs))}; cat'")
    res = review.save(str(path), "Demo", "https://github.com/example/demo", ["foss"], 5, None, "Better.", commit=True)
    assert res.committed == git("rev-parse", "HEAD").strip() and not res.error, res
    assert git("show", "--name-only", "--format=", "HEAD").split() == ["AppKata.md"] and "Better." in git("show", "HEAD:AppKata.md")
    # the review file is read to stage it, and the commit may read it once more: nothing else is read at all
    assert len(runs.read_text().split()) <= 2, runs.read_text().count("run")
    assert git("status", "--porcelain").strip() == "A  staged.txt"
    assert [n for n in os.listdir(repo / ".git") if n.startswith("appkata-index-")] == []         # its own index is gone


# Pass 5 of #1096's review, P5-25. How it slipped past: every review file a test made was named `AppKata.md`, whose
# name is the same as a pattern and as a path. The class: a value handed to a program that reads it as a pattern.
# The harness: a review file whose name is a pattern of another tracked file's, both changed, through each of the
# step's git runs that names the file (the add, the staged entry, the commit, the last commit of the file).
@pytest.mark.parametrize("name", ["Reviews[1].md", "Reviews*.md", ":(top)Reviews1.md"])
def test_the_commit_step_names_the_review_file_to_git_as_the_one_file_it_is(tmp_path, name):
    if os.name == "nt" and not name.startswith("Reviews["):
        pytest.skip("no file of this name on Windows")
    from appkata_core import sync
    repo = tmp_path / "reviews"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path, sibling = repo / name, repo / "Reviews1.md"
    old, new = "https://github.com/example/demo", "https://github.com/example/demo-studio"
    assert review.save(str(path), "Demo", old, ["foss"], 4, None, "Good.").saved
    sibling.write_text("the sibling's own text\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "Files")
    first = git("rev-parse", "HEAD").strip()
    sibling.write_text("the sibling's own text, changed\n", encoding="utf-8")
    res = review.save(str(path), "Demo", old, ["foss"], 5, None, "Better.", commit=True)
    assert res.committed == git("rev-parse", "HEAD").strip() != first and not res.error, res
    assert git("show", "--name-only", "--format=", "HEAD").strip() == name           # the review file alone
    assert "Better." in git("show", f"HEAD:{name}") and git("show", "HEAD:Reviews1.md") == "the sibling's own text\n"
    assert git("status", "--porcelain").strip() == "M Reviews1.md"                  # the sibling changed, and not staged
    # the last commit of the file is the review's, whatever was committed of the sibling since
    git("commit", "-q", "-m", "The sibling", "--", "Reviews1.md")
    assert review.last_commit_of(str(path)).committed == res.committed
    assert sync.move_own_review(str(path), old, new).apps == ["Demo"]
    moved = sync.commit_moved_review(str(path), ["Demo"])
    assert moved.committed == git("rev-parse", "HEAD").strip() and git("show", "--name-only", "--format=", "HEAD").strip() == name


# Pass 5 of #1096's review, P5-14 and P5-16. How they slipped past: P4-20's test held that the move has a commit to
# name, and nothing of what else the answer says of it: its `pushed` was the answer's default, and its id came out
# of one `try` with the signature's read. The class: an answer put together from another step's commit, each fact
# of which has to be read of that commit. The harness: the save's commit the move borrows, pushed or not, its
# signature read or not, with the whole answer and the Audit's entry of it.
@pytest.mark.parametrize("push", [False, True], ids=["the save didn't push", "the save pushed"])
@pytest.mark.parametrize("read", [True, False], ids=["its signature read", "its signature not read"])
def test_the_commit_a_move_borrows_is_named_whatever_its_signatures_read_and_says_whether_it_is_pushed(tmp_path, monkeypatch, push, read):
    from appkata_core import gitsig, sync
    repo, bare = tmp_path / "reviews", tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    git("remote", "add", "origin", str(bare))
    path = repo / "AppKata.md"
    old, new = "https://github.com/example/demo", "https://github.com/example/demo-studio"
    assert review.save(str(path), "Demo", old, ["foss"], 4, None, "Good.", commit=True).committed
    # Update URL's write, then a save of another app's review, which commits the whole file (and pushes it, its
    # commit taken for signed here: no key is needed to see what the move then answers)
    assert sync.move_own_review(str(path), old, new).apps == ["Demo"]
    monkeypatch.setattr(review, "_signed", lambda top, commit="HEAD": True)
    saved = review.save(str(path), "Other", "https://github.com/example/other", [], 3, None, "Fine.", commit=True, push=push)
    assert saved.committed == git("rev-parse", "HEAD") and saved.pushed is push, saved
    if not read:
        def not_read(top, commit="HEAD"):
            raise gitsig.GitError("git cat-file timed out")
        monkeypatch.setattr(review, "_signed", not_read)
    res = sync.commit_moved_review(str(path), ["Demo"], push=True)
    assert res.committed == saved.committed == git("rev-parse", "HEAD") and not res.error        # no commit of its own: the save's
    assert res.signed is (True if read else None) and res.pushed is push
    # not read and not pushed is the step's own end, which the move says; pushed already, there is nothing to say
    assert (res.why, res.cause) == (("signature", "git cat-file timed out") if not read and not push else ("nothing", ""))
    subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "--verify", "-q", "main"], capture_output=True)
    on_remote = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "--verify", "-q", "main"], capture_output=True, text=True).stdout.strip()
    assert (on_remote == saved.committed) is push


# Pass 4 of #1096's review, question 5 (A). How it slipped past: every signed commit a test made was signed with
# OpenPGP, whose signature git names even where it can't check it; an SSH signature with no allowed-signers file
# set is "N" to git, the very letter of a commit with none. The class: another program's verdict taken for a fact
# about the commit. The harness: a commit that carries a signature git answers N for, through each reader.
def test_a_commit_that_carries_a_signature_git_cant_check_is_signed(tmp_path, monkeypatch):
    from appkata_core import gitsig, sync
    repo = tmp_path / "reviews"
    repo.mkdir()

    def git(*args, **how):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, **how).stdout
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false"), ("gpg.format", "ssh")):
        git("config", k, v)
    path = repo / "AppKata.md"
    path.write_text("# Mine\n", encoding="utf-8")
    git("add", "AppKata.md")
    git("commit", "-q", "-m", "Reviews")
    last = review.last_commit_of(str(path))
    assert review._signed(str(repo)) is False and (last.committed, last.signed, last.pushed) == (git("rev-parse", "HEAD").strip(), False, False)
    # the same commit with an SSH signature in it, as `git commit -S` writes one: git has no allowed-signers file to
    # check it with, and answers N
    plain = git("cat-file", "commit", "HEAD")
    head, message = plain.split("\n\n", 1)
    signature = "gpgsig -----BEGIN SSH SIGNATURE-----\n U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAg\n -----END SSH SIGNATURE-----"
    signed = git("hash-object", "-t", "commit", "-w", "--stdin", input=f"{head}\n{signature}\n\n{message}").strip()
    git("update-ref", "HEAD", signed)
    real = gitsig.git
    monkeypatch.setattr(gitsig, "git", lambda top, *args, **how: "N\n" if "--format=%G?" in args else real(top, *args, **how))
    last = review.last_commit_of(str(path))
    assert review._signed(str(repo)) is True and (last.committed, last.signed, last.why) == (signed, True, "")
    # a commit step's own commit is read the same way (here, one with no signature)
    res = review.save(str(path), "Demo", "https://github.com/example/demo", ["foss"], 4, None, "Good.", commit=True, push=True)
    assert res.committed and res.signed is False and res.why == "unsigned"
    import reqdocs
    assert ("reads whether the commit is signed, which is whether it carries a signature: by git's own reading of it, or, where git can't "
            "check one (an SSH signature with no `gpg.ssh.allowedSignersFile` set), by the signature in the commit itself."
            ) in " ".join(reqdocs.item("R8.5").split())


def test_a_linked_review_files_repository_is_the_files_own_for_the_state_the_commit_and_the_amend(tmp_path, monkeypatch):
    from appkata_core import gitsig, sync
    home, repo = tmp_path / "home", tmp_path / "reviews"

    def git(at, *args):
        return subprocess.run(["git", "-C", str(at), *args], check=True, capture_output=True, text=True).stdout.strip()
    for place in (home, repo):
        subprocess.run(["git", "init", "-q", "-b", "main", str(place)], check=True)
        for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
            git(place, "config", k, v)
    (home / "dotfile").write_text("mine\n")
    git(home, "add", "dotfile")
    git(home, "commit", "-q", "-m", "Dotfiles")
    (home / "notes.txt").write_text("staged, and no part of any review\n")
    git(home, "add", "notes.txt")
    link = home / "AppKata.md"
    try:
        os.symlink(repo / "AppKata.md", link)
    except OSError:
        pytest.skip("this account may not make a link")
    homes_head = git(home, "rev-parse", "HEAD")
    ran, real = [], gitsig.git
    monkeypatch.setattr(gitsig, "git", lambda at, *args, **kw: ran.append((os.path.realpath(at), args[0])) or real(at, *args, **kw))
    # the dialog's state is the file's repository's, a link that leads nowhere yet included (the first save makes the file)
    assert review.repo_state(str(link)).top == git(repo, "rev-parse", "--show-toplevel")
    # a save's commit, and Update URL's, are in it
    r = review.save(str(link), "Demo", "https://github.com/example/demo", ["foss"], 4, 5, "Good.", commit=True)
    assert r.committed == git(repo, "rev-parse", "HEAD") and not r.signed and git(repo, "log", "--format=%s") == "Review Demo"
    moved = sync.move_own_review(str(link), "https://github.com/example/demo", "https://github.com/example/demo-studio", commit=True)
    assert moved.saved.committed == git(repo, "rev-parse", "HEAD") and git(repo, "log", "--format=%s").split("\n") == ["Review Demo", "Review Demo"]
    # Amend with signing is of the review's commit: signed where a key is at hand, and refused by git where none is
    home_gpg = str(tmp_path / "gnupg")
    if shutil.which("gpg"):
        fpr, _ = devtools.gpg_keygen(home_gpg, "You <you@example.com>")
        monkeypatch.setenv("GNUPGHOME", home_gpg)
        git(repo, "config", "user.signingkey", fpr)
        git(home, "config", "user.signingkey", fpr)
    try:
        before = git(repo, "rev-parse", "HEAD")
        r = review.amend_signed(str(link))
        if shutil.which("gpg"):
            assert r.signed and r.committed == git(repo, "rev-parse", "HEAD") != before, r.error
            assert git(repo, "log", "-1", "--format=%G?") != "N"
    finally:
        if shutil.which("gpgconf") and shutil.which("gpg"):
            subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": home_gpg}, capture_output=True)
    # no git run was in the other repository, whose last commit and staged file are as they were
    assert {at for at, _ in ran} == {os.path.realpath(repo)}, ran
    assert git(home, "rev-parse", "HEAD") == homes_head and git(home, "status", "--porcelain").split("\n") == ["A  notes.txt", "?? AppKata.md"]
    # a review file in no repository has no commit to sign: nothing is run
    alone = tmp_path / "alone" / "AppKata.md"
    alone.parent.mkdir()
    alone.write_text("", encoding="utf-8")
    # The amend below is the real one, so the folder is made to be in no repository here, and held to be, before it
    # is called: git looks no higher than this test's own folder, whatever is above it. The test took that from
    # where the run keeps its folders, and a run told `--basetemp` inside a checkout has them in that checkout's
    # repository: the amend then ran on the checkout's own last commit (pass 4 of #1096's review, P4-21).
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.pathsep.join(filter(None, [os.path.realpath(tmp_path), os.environ.get("GIT_CEILING_DIRECTORIES")])))
    found = subprocess.run(["git", "-C", str(alone.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    assert found.returncode != 0, f"{alone.parent} is in the repository {found.stdout.strip()}: the amend would run there"
    del ran[:]
    r = review.amend_signed(str(alone))
    assert r.error == f"Commit not signed: {alone} is in no git repository" and not r.committed
    assert [a for _, a in ran] == ["rev-parse"]


def test_amend_with_signing_signs_the_reviews_commit_as_it_is_and_what_else_is_staged_stays_staged(tmp_path, monkeypatch):
    """Pass 4 of #1096's review, P4-25: the amend took the whole index, so a file the user had staged for a commit
    of their own went into "Review <App>", and to the reviews' remote with the next push. The signing itself is
    left out here (no key is needed to see what the commit holds): the amend is git's own otherwise."""
    from appkata_core import gitsig
    repo = tmp_path / "reviews"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.rstrip("\n")
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path = repo / "AppKata.md"
    r = review.save(str(path), "Demo", "https://github.com/example/demo", ["foss"], 4, 5, "Good.", commit=True)
    assert r.committed and not r.signed, r
    (repo / "secret.env").write_text("TOKEN=mine\n")
    (repo / "notes.txt").write_text("a note\n")
    git("add", "secret.env")
    # the review file itself, changed by hand since and staged: no part of the commit being signed either
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\nA line of my own.\n", encoding="utf-8")
    git("add", "AppKata.md")
    tree, ran, real = git("rev-parse", "HEAD^{tree}"), [], gitsig.git

    def unsigned(at, *args, **kw):
        ran.append(args)
        return real(at, *(a for a in args if a != "-S"), **kw)
    monkeypatch.setattr(gitsig, "git", unsigned)
    r = review.amend_signed(str(path))
    assert r.committed == git("rev-parse", "HEAD") and not r.error, r
    assert [a for a in ran if a[0] == "commit"] == [("commit", "--quiet", "--amend", "--only", "--no-edit", "-S")]
    assert git("show", "--name-only", "--format=", "HEAD") == "AppKata.md" and git("rev-parse", "HEAD^{tree}") == tree
    assert git("log", "--format=%s") == "Review Demo"
    assert git("status", "--porcelain").split("\n") == ["M  AppKata.md", "A  secret.env", "?? notes.txt"]


def test_a_save_beside_a_moved_reviews_commit_waits_for_it_and_commits_its_own_review_alone(tmp_path, monkeypatch):
    """Pass 3 of #1096's review, P3-4: the moved review's commit runs on a thread of its own, and nothing ordered
    it with a save's. Here the move's commit is held where git would wait for a signing passphrase."""
    import threading
    from appkata_core import gitsig, sync
    repo = tmp_path / "reviews"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
    for k, v in (("user.name", "You"), ("user.email", "you@example.com"), ("commit.gpgsign", "false")):
        git("config", k, v)
    path = repo / "AppKata.md"
    old, new = "https://github.com/example/demo", "https://github.com/example/demo-studio"
    assert review.save(str(path), "Demo", old, ["foss"], 4, 5, "Good.").saved
    assert review.save(str(path), "Other", "https://github.com/example/other", [], 2, None, "So-so.", commit=True).committed
    held, go, real, runs = threading.Event(), threading.Event(), gitsig.git, []

    def slow(at, *args, **kw):
        runs.append((threading.current_thread().name, args[0]))
        if args[0] == "commit" and threading.current_thread().name == "the move":
            held.set()
            assert go.wait(60), "the test never let the move's commit go on"
        return real(at, *args, **kw)
    monkeypatch.setattr(gitsig, "git", slow)
    ends = {}
    moving = threading.Thread(name="the move", target=lambda: ends.update(move=sync.move_own_review(str(path), old, new, commit=True)))
    saving = threading.Thread(name="the save", target=lambda: ends.update(save=review.save(
        str(path), "Other", "https://github.com/example/other", [], 5, None, "Better.", commit=True)))
    moving.start()
    assert held.wait(60), "the move's commit never started"
    saving.start()
    # (a wait for what must not happen: the save writes nothing and runs no git while the move's commit is held, so
    # a length of time)
    saving.join(0.5)
    assert saving.is_alive() and [what for who, what in runs if who == "the save"] == []
    assert "Better." not in path.read_text(encoding="utf-8")
    # ...while a change of the file that asks for no commit, as the move's own write on the window's thread is,
    # waits for no git run
    assert sync.move_own_review(str(path), "https://github.com/example/none", new).apps == []
    go.set()
    moving.join(60), saving.join(60)
    assert not moving.is_alive() and not saving.is_alive()
    assert ends["move"].saved.committed and not ends["move"].saved.error and ends["save"].committed and not ends["save"].error
    assert git("log", "--format=%s").split("\n")[:2] == ["Review Other", "Review Demo"]
    changed = lambda rev: sorted(l for l in git("show", "--format=", rev).split("\n") if l[:1] in ("+", "-") and l[:3] not in ("+++", "---"))
    # each commit holds its own review alone
    assert all("demo" in l for l in changed("HEAD~1")) and len(changed("HEAD~1")) == 2, changed("HEAD~1")
    assert not any("demo" in l for l in changed("HEAD")) and any("Better." in l for l in changed("HEAD"))
    assert git("status", "--porcelain") == ""


def test_a_new_review_file_has_the_mode_any_new_file_has_and_the_umask_is_never_set(tmp_path, monkeypatch):
    """Pass 3 of #1096's review, P3-9: the writer set the process's umask to 0 to read it, and a file another
    thread made in that moment was writable by every account. The umask is the whole process's: nothing here
    may set it, so the test fails any call of `os.umask` while the file is written."""
    if os.name == "nt":
        pytest.skip("a file's mode is POSIX's")
    was = os.umask(0o027)
    try:
        monkeypatch.setattr(os, "umask", lambda mask: pytest.fail(f"the umask was set to {mask:o}"))
        path = tmp_path / "reviews" / "AppKata.md"
        review.write(str(path), "# Mine\n")
        assert path.read_text() == "# Mine\n" and os.stat(path).st_mode & 0o777 == 0o666 & ~0o027 == 0o640
        assert os.listdir(path.parent) == ["AppKata.md"]
        # a file that is there keeps the mode it has, whatever the umask
        os.chmod(path, 0o600)
        review.write(str(path), "# Mine, again\n")
        assert path.read_text() == "# Mine, again\n" and os.stat(path).st_mode & 0o777 == 0o600
    finally:
        monkeypatch.undo()
        os.umask(was)


@linux_only
def test_portable_options(env, server, tmp_path):
    """Install folder, stable name, app-menu entry and command link (R4.3.1)."""
    root, base = server
    data = b"\x7fELF v2"
    (root / "Demo.Tool-2.0-x86_64.AppImage").write_bytes(data)
    a = Asset("Demo.Tool-2.0-x86_64.AppImage", base + "/Demo.Tool-2.0-x86_64.AppImage")
    p = install.Portable(folder=str(tmp_path / "bin-apps"), app_menu=True, stable_name=True, command_dir=str(tmp_path / "cmd"))
    rec = install.install(env, APP, a, "appimage", [a], portable=p)
    stable = tmp_path / "bin-apps" / "demo-tool" / "DemoTool.AppImage"
    assert os.path.islink(stable) and os.readlink(stable) == "Demo.Tool-2.0-x86_64.AppImage" and rec["exec"] == str(stable)
    cmd = tmp_path / "cmd" / "demo-tool"
    assert os.path.islink(cmd) and open(cmd, "rb").read() == data
    desktop, menu = tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop", tmp_path / "data" / "menu" / "demo-tool"
    assert f'Exec=/bin/sh "{menu}" %U' in desktop.read_text() and _menu_starts(menu) == str(stable)    # launchers use the stable name
    install.uninstall(env, APP["url"])
    assert not os.path.lexists(cmd) and not (tmp_path / "bin-apps" / "demo-tool").exists() and not desktop.exists()
    assert not os.path.lexists(menu)
    # without the options: no menu entry, no links
    rec = install.install(env, APP, a, "appimage", [a], portable=install.Portable(folder=str(tmp_path / "plain"), app_menu=False,
                                                                                    stable_name=False))
    assert rec["exec"].endswith("Demo.Tool-2.0-x86_64.AppImage") and not rec["links"] and not desktop.exists()


@linux_only
def test_command_link_never_replaces_a_real_file(env, server, tmp_path):
    root, base = server
    (root / "t.AppImage").write_bytes(b"x")
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd" / "demo-tool").write_text("mine")
    a = Asset("t.AppImage", base + "/t.AppImage")
    with pytest.raises(install.InstallError, match="is in the way: not one of this app's links"):
        install.install(env, APP, a, "appimage", [a], portable=install.Portable(folder=str(tmp_path / "f"), command_dir=str(tmp_path / "cmd")))
    assert (tmp_path / "cmd" / "demo-tool").read_text() == "mine"


@linux_only
def test_zip_install(env, server, tmp_path):
    import zipfile
    root, base = server
    zp = root / "tool-1.2-linux-x64.zip"
    with zipfile.ZipFile(zp, "w") as z:
        zi = zipfile.ZipInfo("tool-1.2/tool"); zi.external_attr = 0o755 << 16
        z.writestr(zi, "#!/bin/sh\n")
    a = Asset(zp.name, base + "/" + zp.name)
    rec = install.install(env, {**APP, "name": "tool"}, a, "zip", [a], portable=install.Portable(folder=str(tmp_path / "z"), app_menu=False))
    assert rec["exec"].endswith("tool-1.2/tool")
    bad = root / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../escape", "x")
    b = Asset("bad.zip", base + "/bad.zip")
    with pytest.raises(install.InstallError, match="unsafe path"):
        install.install(env, {**APP, "name": "bad"}, b, "zip", [b], portable=install.Portable(folder=str(tmp_path / "z")))


@linux_only
def test_versions_kept_side_by_side(env, server, tmp_path):
    """~/bin/apps/<app>/ holds each version; older ones are kept up to the setting (R4.3.1.5)."""
    root, base = server
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=False, command_dir=str(tmp_path / "bin"), keep=2)
    for v in ("1.0", "1.1", "1.2", "1.3"):
        (root / f"Tool-{v}-x86_64.AppImage").write_bytes(v.encode())
        a = Asset(f"Tool-{v}-x86_64.AppImage", f"{base}/Tool-{v}-x86_64.AppImage")
        rec = install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=p)
    folder = tmp_path / "apps" / "demo-tool"
    files = sorted(f.name for f in folder.iterdir() if not f.is_symlink())
    assert files == ["Tool-1.1-x86_64.AppImage", "Tool-1.2-x86_64.AppImage", "Tool-1.3-x86_64.AppImage"]
    assert install.kept_versions(env, APP["url"]) == ["1.2", "1.1"]
    assert open(tmp_path / "bin" / "demo-tool", "rb").read() == b"1.3"
    rec = install.switch_to(env, {**APP}, "1.1", p)                      # rollback without downloading
    assert open(tmp_path / "bin" / "demo-tool", "rb").read() == b"1.1"
    assert env.one("SELECT version FROM installs")["version"] == "1.1" and install.kept_versions(env, APP["url"]) == ["1.3", "1.2"]
    install.remove_version(env, APP["url"], "1.2")
    assert not (folder / "Tool-1.2-x86_64.AppImage").exists() and install.kept_versions(env, APP["url"]) == ["1.3"]
    install.uninstall(env, APP["url"])
    assert not folder.exists() and not os.path.lexists(tmp_path / "bin" / "demo-tool")


@linux_only
def test_the_record_keeps_the_sha256_of_each_versions_own_download(env, server, tmp_path):
    """R10.3.4, R8.4.5.1 (CR1, #467): the install hashed the download, logged the digest and kept it
    nowhere, so "the installed file's SHA-256" was whatever the forge said later of a file of that
    name. It is in the record, under its version: a kept version made current again has its own,
    and a version that is no longer kept has none."""
    root, base = server
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=False, keep=1)
    digest = {}

    def stored():
        return json.loads(env.one("SELECT record FROM installs")["record"])

    for v, has in (("1.0", ["1.0"]), ("1.1", ["1.0", "1.1"]), ("1.2", ["1.1", "1.2"])):
        data = f"the program, {v}".encode()
        (root / f"Tool-{v}-x86_64.AppImage").write_bytes(data)
        a = Asset(f"Tool-{v}-x86_64.AppImage", f"{base}/Tool-{v}-x86_64.AppImage")       # the forge gives no digest
        rec = install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=p)
        digest[v] = hashlib.sha256(data).hexdigest()
        assert rec["verified"] == "unverified" and rec == stored() and rec.get("sha256") == {x: digest[x] for x in has}
        assert install.installed_sha256(stored(), v) == digest[v]
    install.switch_to(env, {**APP}, "1.1", p)                                             # no download: 1.1's own file again
    assert stored()["current"]["version"] == "1.1" and install.installed_sha256(stored(), "1.1") == digest["1.1"]
    assert install.installed_sha256(stored(), "1.0") == ""


def test_a_record_has_no_sha256_for_a_copy_appkata_didnt_download():
    assert install.installed_sha256({"sha256": {"1.0": "aa", "1.1": "bb"}}, "1.1") == "bb"
    assert install.installed_sha256({"sha256": {"1.0": "aa"}}, "1.1") == ""
    assert install.installed_sha256({"current": {"version": "1.0", "path": "p", "exec": "e", "external": True}, "verified": "adopted"}, "1.0") == ""
    assert install.installed_sha256({"channel": "flatpak", "commit": "c0ffee"}, "1.0") == ""


@linux_only
def test_tarball_versions_and_current_link(env, server, tmp_path):
    root, base = server
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=False, keep=1)
    for v in ("2.0", "2.1"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            body = f"#!/bin/sh\necho {v}\n".encode()
            info = tarfile.TarInfo(f"tool-{v}/tool"); info.size = len(body); info.mode = 0o755
            tf.addfile(info, io.BytesIO(body))
        (root / f"tool-{v}.tar.gz").write_bytes(buf.getvalue())
        a = Asset(f"tool-{v}.tar.gz", f"{base}/tool-{v}.tar.gz")
        rec = install.install(env, {**APP, "name": "tool", "installVersion": v}, a, "tarball", [a], portable=p)
    folder = tmp_path / "apps" / "tool"
    assert (folder / "2.0").is_dir() and (folder / "2.1").is_dir() and os.readlink(folder / "current") == "2.1"
    assert rec["exec"] == str(folder / "current" / "tool-2.1" / "tool")


def test_retention_never_deletes_an_adopted_file(tmp_path):
    # AppKata's own AppImage, adopted rather than placed (R2.11.3)
    paths = [tmp_path / n for n in ("new", "a", "adopted")]
    for p in paths:
        p.write_text("x")
    rec = {"current": {"path": str(paths[0])}, "kept": [{"path": str(paths[1])}, {"path": str(paths[2]), "external": True}]}
    install._forget(install._retain(rec, 0))
    assert rec["kept"] == [] and not paths[1].exists() and paths[2].exists()


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    """Serves one file with ETag and Range support; the first full response breaks halfway."""
    data = b""
    broke = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        d, start = self.data, 0
        rng = self.headers.get("Range")
        if rng and self.headers.get("If-Range") == '"v1"':
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(d) - 1}/{len(d)}")
        else:
            self.send_response(200)
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(d) - start))
        self.end_headers()
        if start == 0 and not self.broke:
            self.broke.append(1)
            self.wfile.write(d[: len(d) // 2])
            self.wfile.flush()
            self.connection.shutdown(2)            # the connection breaks mid-download
            return
        self.wfile.write(d[start:])


@pytest.fixture
def range_server():
    _RangeHandler.data = os.urandom(300_000)
    _RangeHandler.broke = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/file.bin"
    httpd.shutdown()


def test_download_resumes_after_a_break(range_server, tmp_path, monkeypatch):
    # R4.8.2: the second request asks only for the rest, and the digest covers the whole file
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    dest = tmp_path / "file.bin"
    seen = []
    digest = install.download(range_server, str(dest), progress=lambda got, total: seen.append(got))
    assert dest.read_bytes() == _RangeHandler.data and digest == hashlib.sha256(_RangeHandler.data).hexdigest()
    assert not (tmp_path / "file.bin.part").exists() and not (tmp_path / "file.bin.part.json").exists()
    assert min(g for g in seen if g >= len(_RangeHandler.data) // 2) >= len(_RangeHandler.data) // 2


def test_cancelled_download_leaves_nothing(range_server, tmp_path):
    dest = tmp_path / "file.bin"
    with pytest.raises(install.Cancelled):
        install.download(range_server, str(dest), cancel=lambda: True)
    assert not list(tmp_path.iterdir())


# ---------------------------------------------------------------- what can be at a download's own paths (R4.8.2; CR1.3-62)
# How it slipped past: every download in the tests was to a path with nothing at it, or with a file
# of an earlier download. A download that can't be removed is left where it is, and it can be a folder.
def _put_folder(path):
    os.makedirs(os.path.join(path, "inside"))


def _put_link(path):
    os.symlink(path + ".elsewhere", path)


_NOT_A_FILE = {"a folder": (_put_folder, "a folder"), "a folder with a file in it": (lambda p: (_put_folder(p), open(os.path.join(p, "f"), "w").close()), "a folder"),
               **({} if os.name == "nt" else {"a link that leads to nothing": (_put_link, "something that isn't a file"),
                                              "a named pipe": (os.mkfifo, "something that isn't a file")})}


@pytest.mark.parametrize("at", ["", ".part", ".part.json"])
@pytest.mark.parametrize("there", list(_NOT_A_FILE))
def test_a_download_with_something_that_isnt_a_file_at_one_of_its_paths_fails_naming_it_and_asks_for_nothing(range_server, tmp_path, monkeypatch,
                                                                                                             there, at):
    """CR1.3-62: a folder at the download's path met the finished download at its move there, and
    the user Python's "[Errno 21] Is a directory: '...x.part' -> '...x'"; one at the partial file's
    path was retried as a broken connection. Now an install error that names the path, before the
    server is asked for anything, and what is there is left as it is."""
    monkeypatch.setattr(install.time, "sleep", lambda s: pytest.fail("tried again, as if the connection had broken"))
    put, what = _NOT_A_FILE[there]
    dest = tmp_path / "file.bin"
    put(str(dest) + at)
    before = sorted(os.listdir(tmp_path)), os.lstat(str(dest) + at).st_mode
    with pytest.raises(install.InstallError) as e:
        install.download(range_server, str(dest))
    assert str(e.value) == (f"download failed: {what} is at {dest}{at}, where this download is kept "
                            "(move or delete it, then try again)")
    assert (sorted(os.listdir(tmp_path)), os.lstat(str(dest) + at).st_mode) == before and _RangeHandler.broke == []
    if "folder" in there:
        assert os.path.isdir(os.path.join(str(dest) + at, "inside"))


def test_a_download_replaces_a_file_at_its_path_and_one_it_cant_replace_fails_naming_it(range_server, tmp_path, monkeypatch):
    """CR1.3-62, the held file: on Windows a file another program has open can't be replaced, and
    `os.replace` said so in its own words. An earlier download's file that nothing holds is
    replaced, as it was."""
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    dest = tmp_path / "file.bin"
    dest.write_text("an earlier download")
    replace = os.replace

    def held(src, dst):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process", src, None, dst)
    monkeypatch.setattr(install.os, "replace", held)
    with pytest.raises(install.InstallError) as e:
        install.download(range_server, str(dest))
    assert str(e.value) == (f"download failed: the file that was downloaded couldn't replace the one at {dest} "
                            "(The process cannot access the file because it is being used by another process); "
                            "close a program that has it open, or delete it, then try again")
    assert dest.read_text() == "an earlier download"
    monkeypatch.setattr(install.os, "replace", replace)              # the program has let go of it
    assert install.download(range_server, str(dest)) == hashlib.sha256(_RangeHandler.data).hexdigest()
    assert dest.read_bytes() == _RangeHandler.data and sorted(os.listdir(tmp_path)) == ["file.bin"]


def test_an_install_whose_download_has_a_folder_at_its_path_fails_as_an_install_error_that_names_it(env, server, tmp_path):
    """CR1.3-62, as the user meets it: the second download of an app over a folder left at the
    first one's path. The install ends with what is in the way, and the folder is still theirs."""
    root, base = server
    (root / "Tool.AppImage").write_bytes(b"\x7fELF the program")
    a = Asset("Tool.AppImage", base + "/Tool.AppImage")
    left = os.path.join(install.downloads_dir(), "demo-tool", "Tool.AppImage")
    os.makedirs(os.path.join(left, "inside"))
    with pytest.raises(install.InstallError, match=re.escape(f"download failed: a folder is at {left}, where this download is kept")):
        install.install(env, APP, a, "appimage", [a])
    assert os.path.isdir(os.path.join(left, "inside")) and env.one("SELECT * FROM installs") is None
    assert not (tmp_path / "apps").exists() or not os.listdir(tmp_path / "apps")


# ---------------------------------------------------------------- what a server can do to a download (R4.8.2; CR1.3-16)
# How it slipped past: the one test of a break (above) cut an answer that has a Content-Length, and
# a cut is then a short read. An answer sent in chunks has no length: its cut is http.client's
# IncompleteRead, which is no OSError, so it was retried by nothing and reached the user raw.
class _BadAnswers(http.server.BaseHTTPRequestHandler):
    """One file, answered as `how` says: whole, or broken in one of the ways a server or a proxy
    breaks an answer, `times` times (None: every time)."""
    protocol_version = "HTTP/1.1"
    data, how, times = b"", "", None
    asked = []

    def log_message(self, *a):
        pass

    def chunk(self, data, said=None):
        self.wfile.write(b"%x\r\n" % (len(data) if said is None else said) + data + (b"\r\n" if said is None else b""))

    def do_GET(self):
        self.close_connection = True
        self.asked.append(self.headers.get("Range"))
        d, how, half = self.data, self.how, len(self.data) // 2
        breaks = self.times is None or len(self.asked) <= self.times
        if breaks and how == "a status line that isn't one":
            self.wfile.write(b"\x00\x01 what is this\r\n\r\n")
            return
        if breaks and how == "a header line with no end":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Long: " + b"x" * 70000 + b"\r\n\r\n")
            return
        rng = self.headers.get("Range")
        if rng and self.headers.get("If-Range") == '"v1"':            # the rest, to a request that resumes
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(d) - 1}/{len(d)}")
            self.send_header("Content-Length", str(len(d) - start))
            self.end_headers()
            self.wfile.write(d[start:])
            return
        self.send_response(200)
        if "resume" in how:
            self.send_header("ETag", '"v1"')
        if how == "a Content-Length that is no number":
            self.send_header("Content-Length", "a lot")
            self.end_headers()
            self.wfile.write(d)
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.chunk(d[:half])
        if breaks and how == "a chunk size that is no number":
            self.wfile.write(b"zz\r\n" + d[half:] + b"\r\n0\r\n\r\n")
        elif breaks:                                                  # the connection closes inside the second chunk
            self.chunk(d[half:half + 10], said=len(d) - half)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)
        else:
            self.chunk(d[half:])
            self.chunk(b"")


@pytest.fixture
def bad_answers(monkeypatch):
    _BadAnswers.data, _BadAnswers.asked = os.urandom(300_000), []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _BadAnswers)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    yield f"http://127.0.0.1:{httpd.server_address[1]}/file.bin"
    httpd.shutdown()


_HALF = 150_000
_CAME = _HALF - _HALF % (1 << 16)        # what download() had written when the second chunk broke: it reads 64 KiB at a time
# how the answer breaks, how many times -> the Range of each request made, and whether the file comes whole
_BREAKS = {
    "an answer in chunks, cut inside a chunk, every time": ("cut in a chunk", None, [None] * 4, False),      # the finding's case
    "an answer in chunks, cut inside a chunk, once": ("cut in a chunk", 1, [None, None], True),              # no validator: it starts over
    "an answer in chunks, cut once, from a server that can resume": ("cut in a chunk, resume", 1, [None, f"bytes={_CAME}-"], True),
    "an answer in chunks, cut three times": ("cut in a chunk", 3, [None] * 4, True),
    "a chunk size that is no number, every time": ("a chunk size that is no number", None, [None] * 4, False),
    "a status line that isn't one, every time": ("a status line that isn't one", None, [None] * 4, False),
    "a status line that isn't one, once": ("a status line that isn't one", 1, [None, None], True),
    "a header line with no end, every time": ("a header line with no end", None, [None] * 4, False),
    "a Content-Length that is no number": ("a Content-Length that is no number", 0, [None], True),
    "an answer in chunks, whole": ("cut in a chunk", 0, [None], True),
}


@pytest.mark.parametrize("breaks", list(_BREAKS))
def test_a_download_whose_answer_breaks_is_retried_then_kept_and_fails_as_an_install_error(bad_answers, tmp_path, breaks):
    """R4.8.2: "If the connection breaks, AppKata retries up to three times, continuing from where it
    stopped ... Otherwise it starts over. A download that still fails ... is kept and resumed"."""
    _BadAnswers.how, _BadAnswers.times, ranges, whole = _BREAKS[breaks]
    dest = tmp_path / "file.bin"
    if whole:
        assert install.download(bad_answers, str(dest)) == hashlib.sha256(_BadAnswers.data).hexdigest()
        assert dest.read_bytes() == _BadAnswers.data and sorted(os.listdir(tmp_path)) == ["file.bin"]
    else:
        with pytest.raises(install.InstallError, match="^download failed: .*; press Update again to resume$") as e:
            install.download(bad_answers, str(dest))
        assert "IncompleteRead(" not in str(e.value) and not dest.exists()
        if "chunk" in breaks:           # what had come is kept, for the next try (a server that can resume takes it from there)
            assert (tmp_path / "file.bin.part").read_bytes() == _BadAnswers.data[:_CAME]
    assert _BadAnswers.asked == ranges


@pytest.mark.parametrize("breaks", [b for b in _BREAKS if b.endswith("every time")])
def test_the_exe_probe_and_the_checksum_fetch_take_a_broken_answer_as_no_answer(bad_answers, breaks):
    """The same break in the two other requests of an install: each caught an OSError alone."""
    _BadAnswers.how, _BadAnswers.times = _BREAKS[breaks][:2]
    assert install.head_bytes(bad_answers, 200_000) == b""
    a = Asset("App.AppImage", bad_answers + "?the-file")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", bad_answers)]) == (set(), "", "couldn't read SHA256SUMS")


# ---------------------------------------------------------------- an address that can't be asked for (R4.8.2)
# How it slipped past (pass 1 of the unit's own review): the tests above break answers, and none
# gave download() an address http.client won't send. Its InvalidURL is one of http.client's own
# exceptions, which were all taken as a connection that broke: three retries over 12 seconds, then
# "the server's answer couldn't be read (InvalidURL); press Update again to resume", of a server
# that was never asked. A release link is free text on some forges, so a space is enough.
@pytest.mark.parametrize("address, reason", [          # the reason is http.client's own: what of its words names the fault
    ("{base}/my file.AppImage", "'/my file.AppImage'"),
    ("{base}/file\x7f.AppImage", "'/file\\x7f.AppImage'"),
    # an https: address: over plain http a port that is no number isn't this computer's own address, and is refused as such (CR1.3-58)
    ("https://127.0.0.1:{port}x/file.AppImage", "nonnumeric port: '{port}x'"),
], ids=["a-space", "a-control-character", "a-port-that-is-no-number"])
def test_a_download_from_an_address_that_cant_be_asked_for_fails_at_once_and_names_it(server, tmp_path, monkeypatch, address, reason):
    root, base = server
    (root / "my file.AppImage").write_bytes(b"the file")
    waits, dl = [], tmp_path / "dl"
    dl.mkdir()
    monkeypatch.setattr(install.time, "sleep", waits.append)
    url = address.format(base=base, port=base.rsplit(":", 1)[1])
    with pytest.raises(install.InstallError) as e:
        install.download(url, str(dl / "file.bin"))
    said = re.fullmatch(r"download failed: an address on the way to this file isn't a valid one \((.+)\); the file's own address is (.+)", str(e.value))
    assert said and reason.format(port=base.rsplit(":", 1)[1]) in said.group(1) and said.group(2) == install.one_line(url)
    assert waits == [] and os.listdir(dl) == []         # not tried again, and nothing kept to resume


# How it slipped past (pass 2 of the unit's own review): round 1's test gave download() three
# addresses of the release's that can't be asked for, and its message was written for those. The
# same InvalidURL comes of any address on the way: a proxy from the user's own settings, or one
# the server sends the request on to. So a setting of the user's failed every download with "the
# release's address for this file isn't a valid one", of an address that was. The class is a
# message that names a cause the code didn't establish: it now says what http.client itself says.
# The address is an https: one since #845's review, U01-6: a proxy is no longer asked for the tests' own
# server (plain http: to this computer), so a proxy setting, valid or not, is nothing on the way to it.
@pytest.mark.parametrize("setting", ["https_proxy", "HTTPS_PROXY"])
def test_a_proxy_setting_that_isnt_an_address_fails_the_download_naming_what_is_wrong_and_not_the_release(server, tmp_path, monkeypatch, no_network, setting):
    root, base = server
    (root / "file.AppImage").write_bytes(b"the file")
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "no_proxy", "NO_PROXY", "REQUEST_METHOD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(setting, "http://127.0.0.1:abc")
    monkeypatch.setenv(setting.replace("https", "http").replace("HTTPS", "HTTP"), "http://127.0.0.1:abc")
    waits, dl = [], tmp_path / "dl"
    dl.mkdir()
    monkeypatch.setattr(install.time, "sleep", waits.append)
    with pytest.raises(install.InstallError) as e:
        install.download("https://example.org/file.AppImage", str(dl / "file.bin"))
    assert str(e.value) == ("download failed: an address on the way to this file isn't a valid one (nonnumeric port: 'abc'); "
                            "the file's own address is https://example.org/file.AppImage")
    assert "release" not in str(e.value) and waits == [] and os.listdir(dl) == [] and no_network == []
    # and the setting is nothing on the way to this computer itself: its own address downloads with it set
    install.download(f"{base}/file.AppImage", str(dl / "file.bin"))
    assert (dl / "file.bin").read_bytes() == b"the file"


# ---------------------------------------------------------------- which addresses a download uses (R4.4; CR1.3-10)
# How it slipped past: every test's file was on the test's own http server, so nothing asked what
# else an address could be. download(), head_bytes() and expected_sha256() each opened whatever the
# release gave, with urllib's default opener: file:, ftp: and data: as well, and any redirect.
_NOT_HTTPS = [
    "{file}", "file://localhost{path}", "FILE://{path}", "\tfile://{path}", "ftp://127.0.0.1/x.AppImage", "ftp://example.org/x.AppImage",
    "data:application/octet-stream;base64,f0VMRg==", "http://example.org/x.AppImage", "HTTP://example.org/x.AppImage",
    "http://192.0.2.7/x.AppImage", "http://192.168.1.9:8000/x.AppImage", "http://[2001:db8::7]/x.AppImage",
    "http://127.0.0.1.example.org/x.AppImage", "http://localhost.example.org/x.AppImage", "http://127.0.0.1@example.org/x.AppImage",
    "http://example.org@127.0.0.1/x.AppImage", "http://example.org:80@localhost/x.AppImage", "http://127.1/x.AppImage",
    "http://0x7f.0.0.1/x.AppImage", "http://2130706433/x.AppImage", "http://0.0.0.0/x.AppImage", "http:///x.AppImage",
    "https:///x.AppImage", "https:x.AppImage", "//example.org/x.AppImage", "example.org/x.AppImage", "/x.AppImage", "x.AppImage", "",
    "gopher://example.org/x", "jar:file://{path}!/x", "ws://127.0.0.1/x",
    # CR1.3-58: this computer's own address as the user part of another's, with the colon that made it read as host and port
    "http://127.0.0.1:80@example.org/x.AppImage", "http://localhost:80@example.org/x.AppImage", "http://[::1]:80@example.org/x.AppImage",
    "http://127.0.0.1:80@example.org:8080/x.AppImage", "http://127.0.0.1:@example.org/x.AppImage", "http://localhost:x@example.org/x.AppImage",
    "http://127.0.0.1:80@[2001:db8::7]/x.AppImage", "http://user@127.0.0.1/x.AppImage", "http://user:pw@localhost:8000/x.AppImage",
    "http://127.0.0.1\\@example.org/x.AppImage", "http://127.0.0.1:80\\@example.org/x.AppImage", "http://127.0.0.1:80:80/x.AppImage",
    "http://127.0.0.1:/x.AppImage", "http://127.0.0.1:80x/x.AppImage", "http://[::1]x/x.AppImage", "http://]127.0.0.1[/x.AppImage",
    "http://[127.0.0.1]/x.AppImage", "http://::1/x.AppImage", "http://127.0.0.1:\u0668\u0660/x.AppImage", "http://\uff11\uff12\uff17.0.0.1/x.AppImage",
    "http://127.0.0.1 /x.AppImage", "http://127.0.0.1%2f@example.org/x.AppImage", "http://127.0.0.1;example.org/x.AppImage",
]


@pytest.fixture
def no_network(monkeypatch):
    """Every connection and name lookup that isn't to this computer itself is refused, and kept."""
    reached = []
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            reached.append(address)
            raise OSError("the test reaches no network")
        return real_connect(sock, address)

    def lookup(host, *a, **k):
        if isinstance(host, str):
            host.encode("idna")                 # as the real one does first: a name that can't be encoded is looked up nowhere
        if host not in ("127.0.0.1", "::1", "localhost"):
            reached.append(host)
            raise OSError("the test reaches no network")
        return real_lookup(host, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(install.time, "sleep", lambda s: None)
    return reached


def _refused_everywhere(url, folder, at_once=False):
    """download(), the .exe probe and the checksum fetch each refuse `url`. `at_once`: for its own
    address, before anything is asked, so download() leaves an unfinished download of another
    address as it was."""
    dest = folder / "x.AppImage"
    folder.mkdir(exist_ok=True)
    (folder / "x.AppImage.part").write_bytes(b"half of it")
    (folder / "x.AppImage.part.json").write_text(json.dumps({"url": "https://example.org/earlier.AppImage", "validator": '"v1"'}))
    with pytest.raises(install.InstallError, match=r"must be an https: address|must go to an https: address|HTTP 30[0-9]"):
        install.download(url, str(dest))
    left = sorted(os.listdir(folder))
    assert "x.AppImage" not in left and (not at_once or (left == ["x.AppImage.part", "x.AppImage.part.json"]
                                                        and (folder / "x.AppImage.part").read_bytes() == b"half of it")), left
    assert install.head_bytes(url) == b""
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    hex_, source, why = install.expected_sha256(a, [a, Asset("SHA256SUMS", url)])
    assert (hex_, source) == (set(), "") and why.startswith("couldn't read SHA256SUMS"), why
    return why


@pytest.mark.parametrize("address", _NOT_HTTPS, ids=[repr(a) for a in _NOT_HTTPS])
def test_nothing_is_fetched_from_an_address_that_isnt_https(tmp_path, no_network, address):
    """R4.4, the owner's decision on CR1.3-10: https: only. `file:///proc/self/cwd/<path>` as a
    release link's address copied a file of the user's into the app's folder as "the download"."""
    secret = tmp_path / "secret.txt"
    secret.write_text(_SHA + "  App.AppImage\n")                     # readable, and a checksum file if it were read
    url = address.format(file=secret.as_uri(), path=secret.as_uri()[len("file://"):])
    with pytest.raises(install.NotFetched, match="Download address unsupported: must be an https: address"):
        install.download(url, str(tmp_path / "y.AppImage"))
    assert _refused_everywhere(url, tmp_path / "dl", at_once=True) == "couldn't read SHA256SUMS: it isn't at an https: address"
    assert no_network == [] and sorted(os.listdir(tmp_path)) == ["dl", "secret.txt"]


@pytest.mark.parametrize("host,itself", [
    ("127.0.0.1", True), ("127.0.0.1:8000", True), ("localhost", True), ("LocalHost:80", True), ("[::1]", True), ("[::1]:8080", True),
    ("127.8.9.1", True), ("example.org", False), ("example.org:443", False), ("127.0.0.1.example.org", False),
    ("localhost.example.org", False), ("example.org@127.0.0.1", False), ("127.0.0.1@example.org", False), ("192.168.1.5", False),
    ("10.0.0.1:80", False), ("0.0.0.0", False), ("[::]", False), ("[2001:db8::7]:80", False), ("127.1", False), ("0x7f.0.0.1", False),
    ("2130706433", False), ("localhost.", False), ("", False), (":80", False),
    ("127.0.0.1:80@example.org", False), ("localhost:80@example.org", False), ("[::1]:80@example.org", False), ("127.0.0.1:@example.org", False),
    ("127.0.0.1:80@example.org:8080", False), ("user@127.0.0.1", False), ("user:pw@localhost:80", False), ("127.0.0.1:80:80", False),
    ("127.0.0.1:", False), ("127.0.0.1:80x", False), ("[::1]x", False), ("]127.0.0.1[", False), ("[127.0.0.1]", False), ("::1", False),
    ("[localhost]", False), ("127.0.0.1:\u0668\u0660", False), ("\uff11\uff12\uff17.0.0.1", False), ("127.0.0.1 ", False), ("127.0.0.1\n", False),
    ("[::ffff:127.0.0.1]", True), ("[0:0:0:0:0:0:0:1]:80", True), ("LOCALHOST", True), ("127.0.0.1:0080", True),
])
def test_the_one_host_plain_http_is_used_to_is_this_computer_by_its_own_words(host, itself):
    assert install._loopback(host) is itself


# CR1.3-58. How it slipped past: the table above has this computer's address as another's user part
# (`127.0.0.1@example.org`) and never with a colon in it, and the colon is what the reading turned
# on: the name was what stands before the host's last colon. The class is a host read one way here
# and another way by whoever is asked for it, so the two tests below hold the whole host part to
# one reading: every address made of a user part, a host and a port is taken as this computer's
# own only when it is exactly one of its names with a port in digits or none, and a proxy, which
# reads the address for itself, is asked for none that isn't.
_USER_PARTS = ["", "u@", "u:p@", "127.0.0.1@", "127.0.0.1:80@", "localhost:80@", "[::1]:80@", ":@", "@", "127.0.0.1:80@u@"]
_HOSTS = {"127.0.0.1": True, "localhost": True, "[::1]": True, "127.9.9.9": True, "example.org": False, "192.0.2.7": False,
          "[2001:db8::7]": False, "127.0.0.1.example.org": False, "": False}
_PORTS = {"": True, ":80": True, ":8000": True, ":": False, ":x": False, ":80:80": False, ":80@": False}


def test_plain_http_is_asked_for_only_where_the_whole_host_part_is_this_computer_and_a_port():
    for user in _USER_PARTS:
        for host, itself in _HOSTS.items():
            for port, a_port in _PORTS.items():
                address, taken = f"http://{user}{host}{port}/x.AppImage", True
                try:
                    install._request(address)
                except install.NotFetched:
                    taken = False
                assert taken is (user == "" and itself and a_port), address


class _Proxy(http.server.BaseHTTPRequestHandler):
    """A proxy that answers whatever it is asked for, and keeps what that was."""
    asked = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.asked.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(_FILE)))
        self.end_headers()
        self.wfile.write(_FILE)


@pytest.fixture
def proxy(monkeypatch):
    _Proxy.asked = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY", "REQUEST_METHOD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{httpd.server_address[1]}")
    yield _Proxy
    httpd.shutdown()


@pytest.mark.parametrize("no_proxy", ["", "localhost,127.0.0.1"])
@pytest.mark.parametrize("address", [a for a in _NOT_HTTPS if a.startswith("http://") and "@" in a])
def test_a_proxy_is_asked_for_no_plain_http_address_with_this_computers_name_in_its_user_part(tmp_path, no_network, proxy, monkeypatch, address, no_proxy):
    """The finding's own run: behind an http proxy, which every request goes through unless
    `no_proxy` names its host, `http://127.0.0.1:80@example.org/x` was asked of the proxy, which
    fetched it from example.org over plain http; the file it gave was "the download"."""
    if no_proxy:
        monkeypatch.setenv("no_proxy", no_proxy)
    assert _refused_everywhere(address, tmp_path / "dl", at_once=True) == "couldn't read SHA256SUMS: it isn't at an https: address"
    assert proxy.asked == [] and no_network == []


# #845's review, U01-6. How it slipped past: the test above asks about an address that only looks like this
# computer's, and every test's own server is reached with no proxy set. The plain loopback names behind a proxy
# were asked nowhere. Each way to write this computer is asked here, with something there and with nothing.
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_plain_http_to_this_computer_is_asked_of_this_computer_and_of_no_proxy(tmp_path, proxy, host):
    import socket
    family = socket.AF_INET6 if host == "[::1]" else socket.AF_INET
    try:
        s = socket.socket(family)
        s.bind(("::1" if host == "[::1]" else "127.0.0.1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback here")
    port = s.getsockname()[1]
    s.close()                                                   # nothing listens there: the proxy's answer would be the only one
    with pytest.raises(install.InstallError) as e:
        install.download(f"http://{host}:{port}/x.AppImage", str(tmp_path / "x"), retries=0)
    assert proxy.asked == [] and not (tmp_path / "x").exists() and "download failed" in str(e.value)

    class Here(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b"from here")

    class Server(http.server.ThreadingHTTPServer):
        address_family = family
    httpd = Server(("::1" if host == "[::1]" else "127.0.0.1", 0), Here)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:                                                        # ...and with a server there, its file is the download
        install.download(f"http://{host}:{httpd.server_address[1]}/x.AppImage", str(tmp_path / "x"), retries=0)
        assert (tmp_path / "x").read_bytes() == b"from here" and proxy.asked == []
    finally:
        httpd.shutdown()
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "requirements",
                           "R4-installing-updating-and-uninstalling.md"), encoding="utf-8") as f:
        assert ("never as where a redirect from `https:` leads, and never through a proxy: such a request is made to this computer "
                "directly, whatever the proxy settings say.") in " ".join(f.read().split())


def test_an_https_request_still_goes_by_the_environments_proxy(proxy, monkeypatch):
    # the one kind of address the proxy setting is still for; asked of the handler, since no test has an https proxy
    monkeypatch.setenv("https_proxy", os.environ["http_proxy"])
    req = install._request("https://example.org/x.AppImage")
    assert install._Proxies().https_open(req) is None and req.host == os.environ["http_proxy"].split("//")[1]      # set to go by the proxy
    req = install._request("http://localhost:1/x.AppImage")
    assert install._Proxies().http_open(req) is None and req.host == "localhost:1"


class _SendsOn(http.server.BaseHTTPRequestHandler):
    """Sends a request for /go on to `to`; anything else gets the file."""
    to = ""
    asked = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.asked.append(self.path)
        body = b"" if self.path == "/go" else _MINE.encode() if self.path == "/sums" else _FILE
        self.send_response(302 if self.path == "/go" else 200)
        if self.path == "/go":
            self.send_header("Location", self.to)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def sends_on():
    _SendsOn.to, _SendsOn.asked = "", []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SendsOn)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.mark.parametrize("to", ["{file}", "ftp://127.0.0.1/x.AppImage", "ftp://example.org/x.AppImage", "http://example.org/x.AppImage",
                                "http://192.0.2.7/x.AppImage", "//example.org/x.AppImage", "data:,x", "gopher://example.org/x"])
def test_a_redirect_is_followed_to_no_address_that_isnt_https(tmp_path, no_network, sends_on, to):
    secret = tmp_path / "secret.txt"
    secret.write_text(_MINE)
    _SendsOn.to = to.format(file=secret.as_uri())
    why = _refused_everywhere(sends_on + "/go", tmp_path / "dl")
    assert why in ("couldn't read SHA256SUMS: it isn't at an https: address", "couldn't read SHA256SUMS (HTTP 302)")    # the second: urllib's own no
    assert no_network == [] and set(_SendsOn.asked) == {"/go"}


def test_a_redirect_on_this_computer_itself_is_followed_as_the_tests_servers_need(tmp_path, no_network, sends_on):
    _SendsOn.to = sends_on + "/file"
    assert install.download(sends_on + "/go", str(tmp_path / "x.AppImage")) == _SHA and (tmp_path / "x.AppImage").read_bytes() == _FILE
    assert install.head_bytes(sends_on + "/go", 4) == _FILE[:4]
    _SendsOn.to = sends_on + "/sums"
    a = Asset("App.AppImage", sends_on + "/file")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", sends_on + "/go")]) == ({_SHA}, "SHA256SUMS", "")


# #845's review, U04b2-9 (d). The redirect above is followed with no proxy set, and 841d4df's rule (plain http: to
# this computer takes no proxy) was asked of a first request only. A redirect's request is a new one: asked here
# behind a proxy, to another of this computer's names, so that neither the first nor the second can be the proxy's.
def test_a_redirect_on_this_computer_itself_is_followed_past_a_proxy_too(tmp_path, no_network, sends_on, proxy):
    port = sends_on.rsplit(":", 1)[1]
    _SendsOn.to = f"http://localhost:{port}/file"
    assert install.download(sends_on + "/go", str(tmp_path / "x.AppImage")) == _SHA and (tmp_path / "x.AppImage").read_bytes() == _FILE
    assert proxy.asked == [] and _SendsOn.asked == ["/go", "/file"] and no_network == []
    del _SendsOn.asked[:]
    _SendsOn.to = f"http://localhost:{port}/sums"
    a = Asset("App.AppImage", sends_on + "/file")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", sends_on + "/go")]) == ({_SHA}, "SHA256SUMS", "")
    assert proxy.asked == [] and _SendsOn.asked == ["/go", "/sums"]


class _NoTLS(urllib.request.HTTPSHandler):
    """Stands in for https: with no TLS server: answers each address from a table of
    {address: where it sends the request on, or the bytes it gives}."""
    answers = {}
    asked = []

    def https_open(self, req):
        self.asked.append(req.full_url)
        answer = self.answers[req.full_url]
        to = answer if isinstance(answer, str) else ""
        headers = email.message_from_string(f"Location: {to}\n" if to else "Content-Length: %d\n" % len(answer))
        r = urllib.response.addinfourl(io.BytesIO(b"" if to else answer), headers, req.full_url, 302 if to else 200)
        r.msg = "Found" if to else "OK"
        return r


@pytest.fixture
def no_tls(monkeypatch):
    _NoTLS.answers, _NoTLS.asked = {}, []
    monkeypatch.setattr(urllib.request, "HTTPSHandler", _NoTLS)
    monkeypatch.setattr(urllib.request, "_opener", None)          # urllib's own default opener, made again with it
    return _NoTLS


@pytest.mark.parametrize("to", ["http://dl.example.org/x.AppImage", "{loopback}/file", "ftp://dl.example.org/x.AppImage",
                                "http://localhost/x.AppImage"])
def test_a_redirect_from_https_down_to_http_is_not_followed(tmp_path, no_network, no_tls, sends_on, to):
    """R4.4: with no checksum published a download is Unverified and installed all the same, so a
    file an https: address hands on to plain http: is whoever's sits on the network. Not even to
    this computer itself: plain http: is for the tests' own servers, asked for as such."""
    no_tls.answers = {"https://example.org/x.AppImage": to.format(loopback=sends_on)}
    why = _refused_everywhere("https://example.org/x.AppImage", tmp_path / "dl")
    assert why == "couldn't read SHA256SUMS: it isn't at an https: address"
    with pytest.raises(install.NotFetched, match=r"Download address unsupported: a redirect must go to an https: address \(" + re.escape(no_tls.answers["https://example.org/x.AppImage"])):
        install.download("https://example.org/x.AppImage", str(tmp_path / "y.AppImage"))
    assert no_network == [] and _SendsOn.asked == [] and set(no_tls.asked) == {"https://example.org/x.AppImage"}


def test_an_https_address_and_a_redirect_from_it_to_another_are_downloaded_from(tmp_path, no_network, no_tls):
    no_tls.answers = {"https://example.org/x.AppImage": "https://cdn.example.net/files/1", "https://cdn.example.net/files/1": _FILE,
                      "https://example.org/SHA256SUMS": "https://cdn.example.net/files/2", "https://cdn.example.net/files/2": _MINE.encode()}
    assert install.download("https://example.org/x.AppImage", str(tmp_path / "x.AppImage")) == _SHA
    assert (tmp_path / "x.AppImage").read_bytes() == _FILE and install.head_bytes("https://example.org/x.AppImage", 4) == _FILE[:4]
    a = Asset("App.AppImage", "https://example.org/x.AppImage")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", "https://example.org/SHA256SUMS")]) == ({_SHA}, "SHA256SUMS", "")
    assert no_network == []


# ---------------------------------------------------------------- a download this computer can't keep (R4.4, R4.8.2; CR1.3-72)
# How it slipped past: the tests of a download that fails break the answer, from the server's side,
# and the tests of a full disk fail a step after the download. None failed a write of the download
# itself, and that write is in the same `try` as the read of the answer, where every OSError was a
# connection that broke. The class is a fault of this computer's said as the connection's, so each
# of download()'s own writes in that `try` fails here: the partial file as it is opened, written
# and closed, and the note beside it.
class _FillsUp:
    """A file open for writing on a disk with `room` bytes left: what fits is written, then the
    write fails as the system says it; `at_close`, the close does instead (what a write leaves
    for it)."""
    def __init__(self, f, room, at_close):
        self._f, self._room, self._at_close = f, room, at_close

    def write(self, data):
        if not self._at_close:
            if len(data) > self._room:
                self._f.write(data[:self._room])
                self._room = 0
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            self._room -= len(data)
        return self._f.write(data)

    def close(self):
        if not self._f.closed:
            self._f.close()
            if self._at_close:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __getattr__(self, name):
        return getattr(self._f, name)


_NOT_KEPT = {       # which of its files, and how its write fails: (the file's ending, the room left, at the close, at the open)
    "the partial file, as it is written": (".part", 10, False, None),
    "the partial file, with no room at all": (".part", 0, False, None),
    "the partial file, as it is closed": (".part", 0, True, None),
    "the partial file, as it is opened": (".part", 0, False, PermissionError(errno.EACCES, os.strerror(errno.EACCES))),
    "the note beside it": (".part.json", 0, False, None),
    "the note beside it, as it is closed": (".part.json", 0, True, None),
    "the note beside it, as it is opened": (".part.json", 0, False, PermissionError(errno.EACCES, os.strerror(errno.EACCES))),
}


@pytest.mark.parametrize("fails", list(_NOT_KEPT))
def test_a_download_that_cant_be_written_fails_at_once_as_this_computers_fault_and_not_the_connections(server, tmp_path, monkeypatch, fails):
    root, base = server
    data = bytes(range(256)) * 1000                     # more than one read of it
    (root / "file.AppImage").write_bytes(data)
    dl, waits, asked, full = tmp_path / "dl", [], [], [True]
    dl.mkdir()
    dest = dl / "file.bin"
    ending, room, at_close, at_open = _NOT_KEPT[fails]
    opener = install._opener

    def open_(path, mode="r", *a, **k):
        if full[0] and str(path) == str(dest) + ending and mode != "rb":
            if at_open:
                raise at_open
            return _FillsUp(open(path, mode, *a, **k), room, at_close)
        return open(path, mode, *a, **k)
    monkeypatch.setattr(install, "open", open_, raising=False)
    monkeypatch.setattr(install, "_opener", lambda: asked.append(1) or opener())
    monkeypatch.setattr(install.time, "sleep", waits.append)
    with pytest.raises(install.InstallError) as e:
        install.download(f"{base}/file.AppImage", str(dest))
    reason = os.strerror(errno.EACCES if at_open else errno.ENOSPC)
    assert str(e.value) == f"download failed: the file couldn't be written in {dl} ({reason})"
    assert waits == [] and asked == [1] and not dest.exists()       # asked for once: not tried again, as a broken connection is
    if ending == ".part" and not at_open and not at_close:
        assert (dl / "file.bin.part").read_bytes() == data[:room]   # what could be written is there, as after any failure
    full[0] = False                                                 # with room again, the same download ends as any does
    assert install.download(f"{base}/file.AppImage", str(dest)) == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data and sorted(os.listdir(dl)) == ["file.bin"]


def test_a_connection_that_breaks_is_still_tried_again_and_said_as_one(server, tmp_path, monkeypatch):
    """The other side of the same `try`: an OSError reading the answer is the connection's."""
    root, base = server
    (root / "file.AppImage").write_bytes(b"the file")
    waits, asked, opener = [], [], install._opener

    class Breaks:
        def open(self, *a, **k):
            asked.append(1)
            raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
    monkeypatch.setattr(install, "_opener", Breaks)
    monkeypatch.setattr(install.time, "sleep", waits.append)
    with pytest.raises(install.InstallError, match=r"^download failed: \[Errno \d+\] Connection reset by peer; press Update again to resume$"):
        install.download(f"{base}/file.AppImage", str(tmp_path / "file.bin"))
    assert len(asked) == 4 and waits == [2, 4, 6]


# ---------------------------------------------------------------- a download's other steps on its own files (R4.4, R4.8.2; CR1.3-75)
# How it slipped past: CR1.3-72's tests fail each write in the `try` that also reads the answer,
# since that is where a full disk was taken for a broken connection. The steps of download()
# outside it were never failed: what they raised was no wrong retry, only Python's own OSError,
# which the install's thread takes for a crash. The class is anything but an install's error
# coming out of a download for a fault in its own files, so each step is failed here by name, and
# then every call download() makes on its files is failed in turn, whichever it is.
class _Continues(http.server.BaseHTTPRequestHandler):
    """Serves `data` with a validator. A request for the rest of it is answered 206, or 416 when
    nothing is left of it or the file is `stale`: the answer that has a download start over."""
    data, stale, asked = b"", False, []

    def log_message(self, *a):
        pass

    def do_GET(self):
        d, start = self.data, 0
        self.asked.append(self.headers.get("Range") or "")
        if self.headers.get("Range") and self.headers.get("If-Range") == '"v1"':
            start = int(self.headers["Range"].split("=")[1].split("-")[0])
            if self.stale or start >= len(d):
                self.send_response(416)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
        else:
            self.send_response(200)
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(d) - start))
        self.end_headers()
        self.wfile.write(d[start:])


@pytest.fixture
def continues():
    """A server of one file that a download can be continued from: its address, with what was asked of it."""
    _Continues.data, _Continues.stale, _Continues.asked = bytes(range(256)) * 1000, False, []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Continues)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/file.bin"
    httpd.shutdown()


def _left_by(dest, url, part=b"what came of it"):
    """An earlier download of `url` that stopped: its partial file and the note beside it."""
    with open(str(dest) + ".part", "wb") as f:
        f.write(part)
    with open(str(dest) + ".part.json", "w") as f:
        json.dump({"url": url, "validator": '"v1"'}, f)


class _CantBeRead:
    """A file open for reading on a disk that gives nothing back."""
    def __init__(self, f):
        self._f = f

    def read(self, *a):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._f.close()


# the step: (what an earlier download left, the file's ending, what fails on it, the reason, how it is said, the requests made by then)
_OWN_STEPS = {
    "another address's partial file, removed before the first request": ("another", ".part", "remove", errno.EACCES, "removed from", 0),
    "another address's note, removed before the first request": ("another", ".part.json", "remove", errno.EACCES, "removed from", 0),
    "the partial file, measured for where to go on": ("this", ".part", "getsize", errno.EACCES, "read in", 0),
    "a partial file the server goes on from no longer (416), removed to start over": ("stale", ".part", "remove", errno.EACCES, "removed from", 1),
    "the whole file, opened to be read again for its SHA-256": ("", ".part", "open", errno.EACCES, "read in", 1),
    "the whole file, read again for its SHA-256": ("", ".part", "read", errno.EIO, "read in", 1),
    "the note, removed at the end": ("", ".part.json", "remove", errno.EACCES, "removed from", 1),
}


@pytest.mark.parametrize("step", list(_OWN_STEPS))
def test_a_download_whose_own_file_cant_be_removed_or_read_fails_as_this_computers_fault_naming_it(continues, tmp_path, monkeypatch, step):
    left, ending, what, reason, said, requests = _OWN_STEPS[step]
    data = _Continues.data
    dl = tmp_path / "dl"
    dl.mkdir()
    dest = dl / "file.bin"
    target, fails, waits = str(dest) + ending, [True], []
    if left:
        _left_by(dest, "https://example.org/another.bin" if left == "another" else continues, data[:1000])
    _Continues.stale = left == "stale"
    remove, getsize = os.remove, os.path.getsize

    def error():
        return OSError(reason, os.strerror(reason), target) if reason == errno.EIO else PermissionError(reason, os.strerror(reason), target)

    def remove_(path):
        if fails[0] and what == "remove" and str(path) == target and os.path.exists(path):
            raise error()
        return remove(path)

    def getsize_(path):
        if fails[0] and what == "getsize" and str(path) == target:
            raise error()
        return getsize(path)

    def open_(path, mode="r", *a, **k):
        if fails[0] and str(path) == target and mode == "rb":
            if what == "open":
                raise error()
            if what == "read":
                return _CantBeRead(open(path, mode, *a, **k))
        return open(path, mode, *a, **k)
    monkeypatch.setattr(install.os, "remove", remove_)
    monkeypatch.setattr(install.os.path, "getsize", getsize_)
    monkeypatch.setattr(install, "open", open_, raising=False)
    monkeypatch.setattr(install.time, "sleep", waits.append)
    with pytest.raises(install.InstallError) as e:
        install.download(continues, str(dest))
    assert str(e.value) == f"download failed: file.bin{ending} couldn't be {said} {dl} ({os.strerror(reason)})"
    assert waits == [] and len(_Continues.asked) == requests        # not tried again, as a broken connection is
    assert os.path.exists(target)                                   # the file it is about is still there
    fails[0] = False                                                # with the fault gone, the same download ends as any does
    _Continues.stale = False
    assert install.download(continues, str(dest)) == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data and sorted(os.listdir(dl)) == ["file.bin"]


@pytest.mark.parametrize("ending", [".part", ".part.json"])
def test_a_cancelled_download_whose_file_cant_be_removed_is_still_a_cancel_and_the_log_says_what_stayed(continues, tmp_path, monkeypatch, caplog, ending):
    dest = tmp_path / "file.bin"
    remove = os.remove

    def remove_(path):
        if str(path) == str(dest) + ending and os.path.exists(path):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return remove(path)
    monkeypatch.setattr(install.os, "remove", remove_)
    with caplog.at_level("WARNING", logger=install.log.name), pytest.raises(install.Cancelled):
        install.download(continues, str(dest), cancel=lambda: True)
    assert sorted(os.listdir(tmp_path)) == ["file.bin" + ending]    # the other was removed
    # the error as Python writes it: the path in quotes as repr gives it, a Windows path's backslashes doubled
    refused = PermissionError(errno.EACCES, os.strerror(errno.EACCES), f"{dest}{ending}")
    assert str(refused).startswith(f"[Errno {errno.EACCES}] {os.strerror(errno.EACCES)}: ")
    assert [r.getMessage() for r in caplog.records] == [f"the cancelled download's {dest}{ending} couldn't be removed: {refused}"]


_DOWNLOADS = {       # what an earlier download left, and whether the server still goes on from it
    "a first download": ("", False), "one that goes on from a partial file": ("this", False),
    "one over another address's partial file": ("another", False), "one whose partial file is stale": ("stale", True),
}


@pytest.mark.parametrize("which", list(_DOWNLOADS))
def test_no_step_of_a_download_on_its_own_files_brings_anything_but_an_install_error_out_of_it(continues, tmp_path, monkeypatch, which):
    """Whichever call it is: the n-th thing download() does with a file fails, for every n until
    the download has no n-th. It ends with the file or as an InstallError, and never tried again."""
    left, stale = _DOWNLOADS[which]
    data = _Continues.data
    calls, fail_at, waits = [0], [0], []

    def step(name, real):
        def call(*a, **k):
            calls[0] += 1
            if calls[0] == fail_at[0]:
                raise OSError(errno.EIO, os.strerror(errno.EIO), name)
            return real(*a, **k)
        return call

    class File:
        def __init__(self, f):
            self._f = f
            self.read, self.write = step("read", f.read), step("write", f.write)

        def close(self):
            if not self._f.closed:
                self._f.close()                 # closed whatever comes, so no file is left held
                step("close", lambda: None)()

        closed = property(lambda self: self._f.closed)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
    monkeypatch.setattr(install.os, "remove", step("remove", os.remove))
    monkeypatch.setattr(install.os, "replace", step("replace", os.replace))
    monkeypatch.setattr(install.os.path, "getsize", step("getsize", os.path.getsize))
    monkeypatch.setattr(install, "open", lambda path, *a, **k: File(step("open", open)(path, *a, **k)), raising=False)
    monkeypatch.setattr(install.time, "sleep", waits.append)
    ended = []
    for n in range(1, 200):
        dl = tmp_path / f"dl{n}"
        dl.mkdir()
        dest = dl / "file.bin"
        if left:
            calls[0], fail_at[0] = 0, 0
            _left_by(dest, "https://example.org/another.bin" if left == "another" else continues, data[:1000])
        _Continues.stale = stale
        calls[0], fail_at[0] = 0, n
        try:
            digest = install.download(continues, str(dest))
        except install.InstallError as e:
            assert str(e).startswith("download failed: ") and os.strerror(errno.EIO) in str(e), (n, str(e))
            ended.append("an install error")
        else:                                   # a step whose failure the download gets past (the note read at its start)
            assert digest == hashlib.sha256(data).hexdigest() and dest.read_bytes() == data, n
            ended.append("the file")
        if calls[0] < n:                        # it had no n-th step: every one has been failed
            break
    else:
        raise AssertionError("the download never ran out of steps")
    assert waits == [] and ended[-1] == "the file" and ended.count("an install error") >= 5, ended


# ---------------------------------------------------------------- a host name that can't be encoded (R4.4, R4.8.2; CR1.3-57)
# How it slipped past: the addresses that can't be asked for, above, are the ones http.client
# refuses by its own InvalidURL (a space, a control character, a port that is no number). A host
# name is encoded after that, twice: as the Host header (Latin-1) and for its lookup (IDNA), and
# what either raises is a UnicodeError, a ValueError that nothing between the socket and the
# install's thread caught. `no_network`'s lookup refused every name before the real one would have
# encoded it, so no test's address could raise it either: it encodes first now, as the real one does.
_NO_SUCH_NAME = {
    "an-empty-label": "https://a..b/x.AppImage", "a-dot-first": "https://.example.org/x.AppImage",
    "a-label-of-64-characters": "https://" + "a" * 64 + ".example.org/x.AppImage",
    "half-a-character-as-percents": "https://%FF.example.org/x.AppImage",       # another script written so has an IDNA form, and is asked for (U07-1)
    "half-a-character": "https://\udcff.example.org/x.AppImage", "another-scripts-dot-alone": "https://\u3002/x.AppImage",
    "with-a-port": "https://a..b:8443/x.AppImage",
}


@pytest.mark.parametrize("address", list(_NO_SUCH_NAME.values()), ids=list(_NO_SUCH_NAME))
def test_an_address_whose_host_name_cant_be_encoded_fails_as_an_address_that_isnt_valid(tmp_path, no_network, monkeypatch, address):
    waits, dl = [], tmp_path / "dl"
    dl.mkdir()
    monkeypatch.setattr(install.time, "sleep", waits.append)
    with pytest.raises(install.InstallError) as e:
        install.download(address, str(dl / "file.bin"))
    said = re.fullmatch(r"download failed: an address on the way to this file isn't a valid one \('(.+)' can't be encoded: (.+)\); "
                        r"the file's own address is (.+)", str(e.value))
    assert said and said.group(3) == install.one_line(address), str(e.value)
    # the name as it is shown: half a character in it is U+FFFD there (CR1.3-74), as in the address
    assert said.group(1).encode("ascii", "backslashreplace").decode() in said.group(3).encode("ascii", "backslashreplace").decode().replace("%FF", "\\ufffd")
    assert waits == [] and os.listdir(dl) == []         # not tried again, and nothing kept to resume
    assert install.head_bytes(address) == b""
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", address)]) == (set(), "", "couldn't read SHA256SUMS")
    assert no_network == []


def test_a_redirect_to_a_host_name_that_cant_be_encoded_fails_the_same_way(tmp_path, no_network, sends_on, monkeypatch):
    """The name can be any address's on the way, as an InvalidURL's can: here the one the server sends the request on to."""
    waits = []
    monkeypatch.setattr(install.time, "sleep", waits.append)
    _SendsOn.to = "https://a..b/x.AppImage"
    with pytest.raises(install.InstallError) as e:
        install.download(sends_on + "/go", str(tmp_path / "x.AppImage"))
    assert str(e.value) == ("download failed: an address on the way to this file isn't a valid one ('a..b' can't be encoded: label empty); "
                            f"the file's own address is {sends_on}/go")
    assert waits == [] and os.listdir(tmp_path) == [] and install.head_bytes(sends_on + "/go") == b""
    a = Asset("App.AppImage", sends_on + "/file")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", sends_on + "/go")]) == (set(), "", "couldn't read SHA256SUMS")
    assert no_network == []


# ---------------------------------------------------------------- a host name written in another script (R4.4; CR1, #858)
# How it slipped past: CR1.3-57's tests ask that a name which can't be sent fails as an address that isn't valid, and
# a name in another script was one of their cases: it has an IDNA form, and is as valid as any. The class is a valid
# address AppKata doesn't download from, so each way to write such a host is asked for the address that is sent, and
# the request is made as far as a test can take it: the name that is looked up.
_IN_ANOTHER_SCRIPT = {
    "https://ex\u00e4mple.org/x.AppImage": "https://xn--exmple-cua.org/x.AppImage",                # inside Latin-1: it was sent, as a Host header no server knows
    "https://\u043f\u0440\u0438\u043c\u0435\u0440.example/x.AppImage": "https://xn--e1afmkfd.example/x.AppImage",   # outside it: "can't be encoded"
    "https://EX\u00c4MPLE.Org/x.AppImage": "https://xn--exmple-cua.org/x.AppImage",
    "https://\u0917\u093f\u091f.example:8443/dir/x.AppImage?a=1#f": "https://xn--31bq9g.example:8443/dir/x.AppImage?a=1#f",
    "https://\u65e5\u672c\u8a9e.jp/x": "https://xn--wgv71a119e.jp/x",
    # written with % escapes, which urllib decodes before it sends the host (#845's review, U07-1)
    "https://%E6%97%A5%E6%9C%AC%E8%AA%9E.jp/x": "https://xn--wgv71a119e.jp/x",
    "https://ex%C3%A4mple.org/x.AppImage": "https://xn--exmple-cua.org/x.AppImage",                 # it went out as `Host: ex\xe4mple.org`
    "https://ex%c3%a4mple.org:8443/x%C3%A4?a=%C3%A4": "https://xn--exmple-cua.org:8443/x%C3%A4?a=%C3%A4",
    "https://EX%C3%84MPLE.Org/x": "https://xn--exmple-cua.org/x",
    "https://%65x\u00e4mple%2Eorg/x": "https://xn--exmple-cua.org/x",                               # some of it escaped, an ASCII letter and a dot too
}
# ...and what is no name in another script is sent as it is written
_AS_WRITTEN = ["https://example.org/x.AppImage", "https://xn--exmple-cua.org/x", "https://example.org/\u00e4?\u00e4#\u00e4", "https://[::1]:8443/\u00e4",
               "https://%65xample.org/x", "https://a..b/x", "https://a%2E%2Eb/x", "https://%FF.example.org/x", "https://example.org/%C3%9F", "https://\udcff.example.org/x", "https://" + "\u00e4" * 64 + ".example.org/x",
               "https://\u3002/x", "https://[\u00e4]/x", "http://localhost:8000/\u00e4", "x\u00e4",
               # a name whose IDNA form ends in an empty part: Python's codec makes dots of these three after it has looked for
               # one, and `b..` was sent (#845's review, P5-4; CR1, #918)
               "https://b\u2025/x", "https://b\u2026/x", "https://b\ufe30/x", "https://a\u2025b/x",
               # IDNA folds more than scripts, and what it makes of these is this computer, or an address: none is rewritten.
               # Rewritten, the first two passed as plain http: to this computer by its own words (R4.4's one exception).
               "http://\uff11\uff12\uff17.0.0.1/x.AppImage", "http://\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54:8000/x", "http://ex\u00e4mple.org/x",
               "https://\uff11\uff12\uff17.0.0.1/x.AppImage", "https://\u2460.\u2461.\u2462.\u2463/x", "https://0x7f.\uff11/x", "ftp://ex\u00e4mple.org/x"]


@pytest.mark.parametrize("address", list(_IN_ANOTHER_SCRIPT), ids=[ascii(a)[:50] for a in _IN_ANOTHER_SCRIPT])
def test_a_host_name_written_in_another_script_is_asked_for_in_its_idna_form(tmp_path, no_network, address):
    sent = _IN_ANOTHER_SCRIPT[address]
    host = sent.split("//")[1].split("/")[0].split("@")[-1]
    written = urllib.parse.unquote(address.split("//")[1].split("/")[0].split("@")[-1].split(":")[0])
    assert "xn--" in host and "%" not in host and host.split(":")[0] == written.lower().encode("idna").decode()
    req = install._request(address)
    assert (req.full_url, req.host) == (sent, sent.split("//")[1].split("/")[0])        # urllib's Host header and connection are req.host's
    with pytest.raises(install.InstallError) as e:              # the test reaches no network: the name it would have reached
        install.download(address, str(tmp_path / "x.AppImage"), timeout=5, retries=0)
    # ...but for an address with a user part, which urllib sends nowhere, in any script
    looked_up = set() if "@" in address else {host.split(":")[0]}
    assert set(no_network) == looked_up and "can't be encoded" not in str(e.value)
    del no_network[:]
    assert install.head_bytes(address, timeout=5) == b"" and set(no_network) == looked_up


def test_an_address_that_is_no_name_in_another_script_is_sent_as_it_is_written(tmp_path, no_network):
    for address in _AS_WRITTEN:
        assert install._host_as_sent(address) == address, ascii(address)
    for address in (a for a in _AS_WRITTEN if a.startswith(("http://\uff11", "http://\uff4c", "ftp:", "http://ex"))):
        with pytest.raises(install.NotFetched, match="Download address unsupported: must be an https: address"):        # refused as it was, by what it says of itself
            install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
    assert no_network == []
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "docs", "requirements", "R4-installing-updating-and-uninstalling.md"), encoding="utf-8") as f:
        assert ("A host name written in another script (`https://ex\u00e4mple.org/app.AppImage`), as it is or in `%` escapes "
                "(`ex%C3%A4mple.org`), is asked for in its IDNA form "
                "(`xn--exmple-cua.org`), as an image's address is (R3.1.1), so it is downloaded from like any other. A name that IDNA "
                "2003 and IDNA 2008 read as two different hosts (one with `\u00df`, `\u03c2` or a zero-width joiner or non-joiner in it) is not "
                "downloaded from, and the install says so, and to write the host in its IDNA 2008 form (`xn--\u2026`), in which it is one host. Nor is a name "
                "whose IDNA form changes when the name is written in lower case (`\u023aB.example`), which is no host an image is asked "
                "from either (R3.1.1): the install says so, and written in lower case it is one host, and is downloaded from, where its "
                "small letter is one every reading of IDNA maps alike (`\u0250.example` for `\u2c6f.example`). Nor is a name with a "
                "character that is no letter, mark or digit every "
                "reading of IDNA maps alike (a letter IDNA 2003 doesn't know, as in `a\uab80b.example`; a symbol; another script's dot), "
                "the one rule a Trust's address has too (R7.6.1): written in its IDNA form (`xn--\u2026`) each is one host, and is "
                "downloaded from. Nor is an "
                "`https:` address whose host part has a character that ends or divides it written as a `%` escape (`:`, `@`, `/`, `\\`, "
                "`?`, `#`, `[` or `]`, as in `example.org%3A443`), which Http asks for nowhere either (R3.1.1): the install says so. Only an `https:` "
                "address is read so, and only a name: a host that IDNA would make an address of (full-width digits) is left as written, "
                "and plain `http:` is this computer's by its own words alone. The address a redirect names is read the same way, and "
                "refused or rewritten as a first address is."
                ) in " ".join(f.read().split())


_TWO_HOSTS = ["stra\u00dfe.example", "STRA\u1e9eE.example", "\u03bb\u03cc\u03b3\u03bf\u03c2.example", "a\u200cb.example", "a\u200db.example:8443"]


@pytest.mark.parametrize("name", [*_TWO_HOSTS, "stra%C3%9Fe.example", "stra%c3%9fe.example", "STRA%E1%BA%9EE.example", "%CE%BB%CF%8C%CE%B3%CE%BF%CF%82.example",
                                  "a%E2%80%8Cb.example", "a%e2%80%8db.example:8443", "%73tra\u00df%65.example"])
def test_a_host_name_that_is_two_different_hosts_is_not_downloaded_from_and_says_so(tmp_path, no_network, name):
    # as Http refuses it (R3.1.1): its lookup took the IDNA 2003 form, `strasse.example`, another domain, and the file came from there
    address = f"https://{name}/x.AppImage"
    with pytest.raises(install.NotFetched) as e:
        install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
    assert str(e.value).startswith(f"Download address unsupported ({address}): a name with ")
    assert str(e.value).endswith(" by which browsers and registries write it (write the host in its IDNA 2008 form, xn--\u2026)")
    assert os.listdir(tmp_path) == [] and install.head_bytes(address, timeout=5) == b""
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", address)]) == (
        set(), "", "couldn't read SHA256SUMS: its address's host name is two different hosts")
    assert no_network == []                                     # no name looked up, and no one connected to


# #845's review, U07-1. How it slipped past: #858's tests wrote every host raw, and the one escaped host they had
# (`%E2%98%83.example.org`) was in the list of what is left as written, so the test held the fault in place. The
# class is a host judged in one spelling and sent in another: urllib decodes a host's escapes before the lookup,
# the TLS check and the Host header, so the rule has to read what urllib sends. So each host of the tables above is
# asked for in every spelling an address can give it (raw, each character outside ASCII escaped in upper and in
# lower case, and every character escaped), and each must end exactly as the raw one does: the same address sent,
# which is ASCII and has no escape in its host, or the same refusal. What urllib itself would send is asked too.
def _spellings(address):
    before, host_part = address.split("//")[0] + "//", address.split("//")[1].split("/")[0]
    rest, (user, at, host_port) = address[len(before) + len(host_part):], host_part.rpartition("@")
    name, colon, port = host_port.partition(":")
    escaped = lambda keep, case: "".join(c if keep(c) else "".join(getattr(f"%{b:02X}", case)() for b in c.encode()) for c in name)
    return {before + user + at + spelled + colon + port + rest
            for spelled in (escaped(str.isascii, "upper"), escaped(str.isascii, "lower"), escaped(lambda c: False, "upper"))}


def _ends(address):
    try:
        req = install._request(address)
    except install.NotFetched as e:
        return type(e).__name__, str(e).split("): ")[-1]        # the refusal, less the address as it was written where it names it
    return req.full_url, req.host


# #845's review, U07-6 (the owner's decision A). How it slipped past: #858 took Http's form of a name (_sent) and
# not Http's test of one (_a_name_as_sent), and the tests' capitals were all letters IDNA 2003 knows. The class is
# a host that is one thing to a download and another to Http, so each name is asked of both here: a download
# refuses it exactly when Http's own rule says it is no name as sent though its lower case is one.
_CASED = ["\u023aB.example", "\u023ab.example", "a.\u023a.example:8443", "\u2c6f.example"]     # letters Unicode 3.2 hadn't, in capitals


@pytest.mark.parametrize("name", [*_CASED, "%C8%BAB.example", "%c8%bab.example"])
def test_a_host_name_whose_idna_form_changes_with_its_case_is_not_downloaded_from_as_http_asks_for_none(tmp_path, no_network, name):
    from appkata_core import http
    address, host = f"https://{name}/x.AppImage", urllib.parse.unquote(name.split(":")[0])
    assert not http._a_name_as_sent(host) and http._a_name_as_sent(host.lower())          # Http's rule (R3.1.1)
    with pytest.raises(install.NotFetched) as e:
        install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
    assert str(e.value) == "Download address unsupported: host name capitalization matches two hosts (use lower case or xn-- form)"
    assert os.listdir(tmp_path) == [] and install.head_bytes(address, timeout=5) == b""
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    assert install.expected_sha256(a, [a, Asset("SHA256SUMS", address)]) == (
        set(), "", "couldn't read SHA256SUMS: its address's host name is two different hosts")
    assert no_network == []                                     # no name looked up, and no one connected to
    # In lower case its IDNA form is one, whichever case it is read in, and it is asked for where its small letter is one
    # every reading of IDNA maps alike (`\u0250`, for `\u2c6f`). Where the small letter is one Unicode 3.2 hadn't either
    # (`\u2c65`, for `\u023a`), it is no name in every reading (CR1, #950, below), and only its IDNA form is asked for.
    lower = f"https://{host.lower()}{name[len(name.split(':')[0]):]}/x.AppImage"
    assert http._a_name_as_sent(host.lower()) and http.one_name(host.lower()) == ("\u2c6f" in host)
    if http.one_name(host.lower()):
        assert install._request(lower).host.split(":")[0] == host.lower().encode("idna").decode()
    else:
        with pytest.raises(install.TwoHosts, match="use its xn-- form"):
            install._request(lower)
    in_idna = f"https://{host.lower().encode('idna').decode()}{name[len(name.split(':')[0]):]}/x.AppImage"
    assert install._request(in_idna).full_url == in_idna


def test_every_name_a_download_rewrites_is_one_http_asks_for():
    """The one rule, as an invariant: whatever a download sends in place of a host written in another
    script is a name by Http's own test of the name as it was written."""
    from appkata_core import http
    names = [urllib.parse.unquote(a.split("//")[1].split("/")[0].rpartition("@")[2].split(":")[0]) for a in [*_IN_ANOTHER_SCRIPT, *_AS_WRITTEN]
             if a.startswith("https://") and "[" not in a]
    names += _CASED + [n.lower() for n in _CASED] + [n.split(":")[0] for n in _TWO_HOSTS]
    rewritten = 0
    for name in names:
        try:
            sent = install._host_as_sent(f"https://{name}/x")
        except install.TwoHosts:
            assert not http._a_name_as_sent(name.split(":")[0]) or http.two_hosts(name) or not http.one_name(name.split(":")[0]), ascii(name)
            continue
        if sent != f"https://{name}/x":
            rewritten += 1
            assert http._a_name_as_sent(name.split(":")[0]) and http.one_name(name.split(":")[0]), ascii(name)
    assert rewritten >= 8


# CR1, #950: a download's host is held to the rule a Trust's https address has (http.one_name), as Http's hosts are
# (tests/test_forges.py). How it slipped past, and the class, are said there: one rule kept in several places. Here
# the three are asked about the same hosts, a Trust's own tables of them (tests/test_trust.py), and git is asked
# where it connects: what a download and Http send for a host is the name git connects to, and a host no Trust can
# have is one neither sends anything for.
def test_a_download_and_http_send_for_a_host_what_git_connects_to_and_refuse_what_no_trust_can_have(no_network):
    import test_trust
    from appkata_core import gitsig, http
    for host, name in test_trust.HOSTS_OF_OTHER_SCRIPTS.items():
        assert gitsig._a_host(host, True) and http.one_name(host), host
        assert install._request(f"https://{host}/x").host == name, host
        assert http._host_part_as_sent(http._http_address(f"https://{host}:8443/x")) == name + ":8443", host
    asked = test_trust.where_git_connects(list(test_trust.HOSTS_OF_OTHER_SCRIPTS))
    assert asked == {host: name + ":443" for host, name in test_trust.HOSTS_OF_OTHER_SCRIPTS.items()}
    for host in test_trust.HOSTS_NO_TRUST_CAN_HAVE:
        assert not gitsig._a_host(host, True), host
        with pytest.raises(http.Unreachable):
            http._http_address(f"https://{host}/x")
        try:                                                    # refused, or left as written for what is no name at all: never rewritten
            assert install._host_as_sent(f"https://{host}/x") == f"https://{host}/x", host
        except install.NotFetched:
            pass
    for host in ("a\uab80b.example", "\u2603.example", "\u65e5\u672c\u8a9e\u3002jp", "exa\u2603mple.org", "%E2%98%83.example.org"):
        with pytest.raises(install.TwoHosts) as e:
            install._request(f"https://{host}/x.AppImage")
        assert str(e.value) == "Download address unsupported: host name is read as another host, or none, by other programs (use its xn-- form)"
    assert install._request("https://xn--ab-cbm.example/x").host == "xn--ab-cbm.example"      # in that form it is asked for
    assert no_network == []


def test_no_character_makes_a_download_rewrite_a_host_that_http_refuses():
    # #845's review, P5-4 (CR1, #918). How it slipped past: the invariant above held on a list of names, none of which
    # ended as these do, and it was the second run's scan of every code point that found the three. The class is two
    # tests of one thing that agree on the names someone thought of, so a part of that scan is kept: every character
    # of the first plane, at the end of a host and inside one, through a download's rule against Http's.
    from appkata_core import http
    differ = []
    for point in range(0x80, 0x10000):
        if 0xd800 <= point < 0xe000:
            continue
        for name in ("b" + chr(point), "a" + chr(point) + "b"):
            try:
                sent = install._host_as_sent(f"https://{name}/x")
            except install.NotFetched:
                continue
            if sent != f"https://{name}/x" and not http._a_name_as_sent(name):
                differ.append((ascii(name), sent))
    assert differ == []


_HOSTS_RAW = [a for a in _IN_ANOTHER_SCRIPT if "%" not in a.split("//")[1].split("/")[0].rpartition("@")[2]] + [f"https://{name}/x.AppImage" for name in _TWO_HOSTS + _CASED]


@pytest.mark.parametrize("address", _HOSTS_RAW, ids=[ascii(a)[:50] for a in _HOSTS_RAW])
def test_a_host_written_with_escapes_is_the_host_it_is_without_them(no_network, address):
    raw = _ends(address)
    if raw[0] != "TwoHosts":
        sent = raw[1].rpartition("@")[2]                        # what urllib looks up, checks the certificate for and sends as Host
        assert sent.isascii() and "%" not in sent and "xn--" in sent
    spelled = _spellings(address)
    assert len(spelled) == 3
    for one in spelled:
        assert _ends(one) == raw, (ascii(one), raw)
    assert no_network == []


# PR #970's review, P1-12 and P1-13. A download's host in ASCII was passed over as written, so `a+b.example`,
# `exa%25mple.org`, a port in escapes and a name of 254 characters were each asked for, where Http refuses them; and a
# user part was taken at all, which urllib makes part of the host it looks up, so an escaped divider before the `@`
# passed the check of what follows it. How it slipped past: the host tables above are names in other scripts, and a
# user part was in them as something carried along. The class is still the one host rule kept in several places, so
# the table here is held to Http's own answer for each address: what Http refuses, a download refuses, with words.
_HOSTS_HTTP_REFUSES = {
    "a character no name has": ["https://a+b.example/x", "https://exa%25mple.org/x", "https://a(1)b.example/x", "https://*.example.org/x"],
    "a port in escapes": ["https://example.org:%34%34%33/x"],
    "longer than 253": ["https://" + ".".join(["a" * 61] * 4) + ".example/x",                    # 255 characters
                        "https://" + ".".join(["a" * 60] * 4) + "." + "b" * 10 + "/x",          # 254
                        "https://" + ".".join(["\u00e4" * 50] * 5) + "/x"],                      # 254 in another script
    "a user part": ["https://user@example.org/x", "https://user:pw@example.org/x", "https://good.example%2f@evil.example/x",
                    "https://good.example%2F:pw@evil.example/x", "https://user:pw@\u65e5\u672c\u8a9e.jp/x", "https://user@a..b/x",
                    "https://a%40b@example.org/x", "https://@example.org/x"],
}
_SAYS = {"a character no name has": "Download address unsupported: host must be a name or an address:port",
         "a port in escapes": "Download address unsupported: host must be a name or an address:port",
         "longer than 253": "Download address unsupported: host name must be less than 254 characters",
         "a user part": "Download address unsupported: user name is not allowed"}


@pytest.mark.parametrize("what", list(_HOSTS_HTTP_REFUSES))
def test_a_download_refuses_the_host_parts_http_refuses_in_ascii_too_and_any_user_part(tmp_path, no_network, what):
    from appkata_core import http
    for address in _HOSTS_HTTP_REFUSES[what]:
        with pytest.raises(http.Unreachable):                   # Http's rule (R3.1.1)
            http._http_address(address)
        with pytest.raises(install.UnsupportedHost) as e:
            install._request(address)
        assert str(e.value) == _SAYS[what], ascii(address)
        with pytest.raises(install.NotFetched):
            install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
        assert os.listdir(tmp_path) == [] and install.head_bytes(address, timeout=5) == b""
        a = Asset("App.AppImage", "https://example.org/App.AppImage")
        assert install.expected_sha256(a, [a, Asset("SHA256SUMS", address)]) == (
            set(), "", "couldn't read SHA256SUMS: its address's host part is no host and its port")
    assert no_network == []
    # at the bound and inside the rule, each is asked for as written
    longest = ".".join(["a" * 60] * 4) + "." + "b" * 9          # 253
    for host in (longest, longest + ".", "a_b.example", "A-b.Example:8443", "127.0.0.1:8443", "[::1]:8443", "localhost"):
        assert install._request(f"https://{host}/x").full_url == f"https://{host}/x" and http._http_address(f"https://{host}/x")
    r44 = " ".join(reqdocs.item("R4.4").split())
    assert ("Nor is an `https:` address with a user part before its host, a host name of more than 253 characters, or a host part "
            "in ASCII that is no host name or address and its port (`a+b.example`), none of which Http asks for either (R3.1.1): "
            "the install says what works, \"Download address unsupported: user name is not allowed\", \"host name must be less than 254 "
            "characters\" or \"host must be a name or an address:port\".") in r44


# PR #970's review, P1-17 (latent: the same at the base). A download's first address goes through the one host rule
# (_host_as_sent), and the address a server sends it on to went through none of it: only its scheme was judged, and
# R4.4's "a redirect names its host in the IDNA form already" was a premise nobody checked. How it slipped past: every
# table of hosts above is asked of a first address. The class is a rule held at one of the two places an address
# comes from, so a server here sends the download on to each kind of address, and the redirect must end as the
# first address does: refused with the same words, or asked for under the name that is sent.
_SENT_ON_TO = {
    "https://ex%C3%A4mple.org%3A443/x": "Download address unsupported: host has an escaped ':' (%3A; write the host without escapes)",
    "https://a%40b.example/x": "Download address unsupported: host has an escaped '@' (%40; write the host without escapes)",
    "https://" + ".".join(["a" * 60] * 4) + "." + "b" * 10 + "/x": "Download address unsupported: host name must be less than 254 characters",
    "https://user@example.org/x": "Download address unsupported: user name is not allowed",
    "https://a+b.example/x": "Download address unsupported: host must be a name or an address:port",
    "https://a\uab80b.example/x": "Download address unsupported: host name is read as another host, or none, by other programs (use its xn-- form)",
    "https://\u023aB.example/x": "Download address unsupported: host name capitalization matches two hosts (use lower case or xn-- form)",
    "https://ex\u00e4mple.org/x": "", "https://ex%C3%A4mple.org:8443/x": "", "https://example.org/x": "",      # asked for
}


@pytest.mark.parametrize("to", list(_SENT_ON_TO), ids=[ascii(a)[:40] for a in _SENT_ON_TO])
def test_the_address_a_download_is_sent_on_to_is_held_to_the_rule_its_first_address_is(tmp_path, no_network, sends_on, to):
    _SendsOn.to = to.encode("utf-8").decode("latin-1")          # as a server writes it: the bytes of UTF-8
    says = _SENT_ON_TO[to]
    with pytest.raises(install.InstallError) as e:
        install.download(sends_on + "/go", str(tmp_path / "x.AppImage"), timeout=5, retries=0)
    if says:
        assert isinstance(e.value, install.NotFetched) and str(e.value) == says and no_network == []
        with pytest.raises(install.NotFetched) as first:        # ...which is what the same address says as a first one
            install._request(to)
        assert str(first.value) == says
    else:                                                       # the test reaches no network: the name it would have reached
        assert set(no_network) == {"xn--exmple-cua.org" if "mple" in to and "example" not in to else "example.org"}
    assert os.listdir(tmp_path) == []
    r44 = " ".join(reqdocs.item("R4.4").split())
    assert "The address a redirect names is read the same way, and refused or rewritten as a first address is." in r44
    assert "A redirect names its host in the IDNA form already." not in r44


# #845's pass 5, P5-3 (CR1, #917). How it slipped past: U07-1's spellings above escape a host's name and never the
# characters around it, so the one place where this module's split of an address and urllib's differ was never
# written. The class is still a host judged in one spelling and sent in another: `https://ex%C3%A4mple.org%3A443/x`
# was one name to _host_as_sent, which left it as written, and a host and a port to urllib, which sent it under
# #858's Latin-1 Host header. So each character that ends or divides a host part is written as an escape here, in
# each host of the tables and in a plain one: a download refuses every one, exactly as Http's own rule does, and
# nothing is looked up.
_DIVIDES = {":": ["{}%3A443", "{}%3a8443"], "@": ["{}%40evil.example", "user%40{}"], "/": ["{}%2Fx", "{}%2f.evil.example"],
            "\\": ["{}%5Cevil.example"], "?": ["{}%3Fx"], "#": ["{}%23x"], "[": ["%5B{}"], "]": ["{}%5D", "x%5d{}"]}


@pytest.mark.parametrize("char", list(_DIVIDES))
def test_a_host_part_with_a_character_that_divides_it_written_as_an_escape_is_not_downloaded_from_as_http_asks_for_none(tmp_path, no_network, char):
    from appkata_core import http
    names = ["example.org", "ex\u00e4mple.org", "ex%C3%A4mple.org", "\u043f\u0440\u0438\u043c\u0435\u0440.example"]
    for name in names:
        for form in _DIVIDES[char]:
            host_part = form.format(name)
            address = f"https://{host_part}/x.AppImage"
            assert not http._a_host_and_port(host_part), host_part                      # Http's rule (R3.1.1)
            with pytest.raises(install.EscapedHost) as e:
                install._request(address)
            escape = re.search("%(3a|40|2f|5c|3f|23|5b|5d)", host_part, re.I)[0]
            assert str(e.value) == f"Download address unsupported: host has an escaped '{char}' ({escape}; write the host without escapes)"
            with pytest.raises(install.NotFetched):
                install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
            assert os.listdir(tmp_path) == [] and install.head_bytes(address, timeout=5) == b""
            a = Asset("App.AppImage", "https://example.org/App.AppImage")
            assert install.expected_sha256(a, [a, Asset("SHA256SUMS", address)]) == (
                set(), "", "couldn't read SHA256SUMS: its address's host has an escaped character that ends or divides a host")
    assert no_network == []
    # the same characters as they are written still divide the address, and it is asked for: a port, and a user part
    assert install._request("https://ex%C3%A4mple.org:443/x").host == "xn--exmple-cua.org:443"
    assert install._request("https://example.org:8443/x").host == "example.org:8443"
    # ...and an escape elsewhere in the address is the path's own
    assert install._request("https://example.org/a%3Ab%40c%2Fd").full_url == "https://example.org/a%3Ab%40c%2Fd"


def test_what_a_download_sends_for_any_spelling_of_a_host_part_has_no_escape_left_in_its_host(no_network):
    # the docstring's own words, as an invariant: "the form written back has no % in it, so what is judged here is what is sent"
    for address in _HOSTS_RAW:
        host_part = address.split("//")[1].split("/")[0]
        for spelled in {address, *_spellings(address), address.replace(host_part, host_part.replace(":", "%3A")),
                      address.replace(host_part, host_part + "%3A443")}:
            try:
                req = install._request(spelled)
            except install.NotFetched:
                continue
            assert "%" not in req.host and req.host.isascii(), (ascii(spelled), req.host)
    assert no_network == []


# The class: whatever a release gives as an address, the three requests end as they say they do
# (an install error, no bytes, a checksum file that couldn't be read), never as an exception of
# Python's own from under them. Each of these is refused, can't be sent or reaches no one.
_ODD_ADDRESSES = [
    *_NO_SUCH_NAME.values(), "https://exa mple.org/x", "https://example.org:abc/x", "https://example.org:99999999/x", "https://[::1/x",
    "https://[zz]/x", "https://user@/x", "https://:443/x", "https://a\u00ad.b/x", "https://xn--a.example.org/x", "https://xn--.example.org/x",
    "https://example.org\\@b/x", "https://example.org/\udcff", "https://example.org/\u2603?\u2603#\u2603", "https://-/x", "https://a_b/x",
    "https://" + "a." * 130 + "org/x", "https://\x00/x", "https://exa\nmple.org/x", "https://%00/x", "https://./x", "https://../x", "https://*/x",
    "https://\u212a.example.org/x", "https://example.org:-1/x", "https://example.org:\u0661/x", "https://[fe80::1%25eth0]/x",
]


@pytest.mark.parametrize("address", _ODD_ADDRESSES, ids=[repr(a)[:50] for a in _ODD_ADDRESSES])
def test_no_address_brings_anything_but_an_install_error_out_of_a_request(tmp_path, no_network, address):
    with pytest.raises(install.InstallError) as e:
        install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
    assert install.head_bytes(address, timeout=5) == b""
    a = Asset("App.AppImage", "https://example.org/App.AppImage")
    hex_, source, why = install.expected_sha256(a, [a, Asset("SHA256SUMS", address)])
    assert (hex_, source) == (set(), "") and why.startswith("couldn't read SHA256SUMS")
    assert str(e.value).encode("utf-8") and why.encode("utf-8")        # and what each says can be written, whatever the address held (CR1.3-74)
    assert not [r for r in no_network if isinstance(r, tuple)]         # a name may be looked up; no one is connected to


# ---------------------------------------------------------------- half a character in a release's text (R4; CR1.3-74)
# How it slipped past: the tests of text that isn't the project's to shape (CR1.3-7) give it line
# breaks and control characters, which a line-based file can't hold, and compare strings in
# memory. Half a character is fine in memory and fails only where the text is written as UTF-8:
# the log's file, a menu entry, the database. No test wrote what one_line gave. The class is text
# of someone else's that can't be written, so each test here writes it where the application does.
_HALVES = {"a byte that isn't UTF-8": "\udcff", "the first low half": "\udc00", "the last low half": "\udfff",
           "the first high half": "\ud800", "the last high half": "\udbff"}
_WITH_A_HALF = ["{}", "De{}mo", "{}{}", "Demo {}", "{}\n{}", "\U0001f600{}", "{} \x00 {}"]


@pytest.mark.parametrize("half", list(_HALVES.values()), ids=list(_HALVES))
def test_one_line_gives_text_that_can_be_written_whatever_halves_of_characters_it_was_given(half):
    for text in (t.format(half, half) for t in _WITH_A_HALF):
        got = install.one_line(text)
        assert got.encode("utf-8").decode("utf-8") == got == " ".join(text.replace(half, "\ufffd").replace("\x00", " ").split()), ascii(text)
        assert install.desktop_value(text).encode("utf-8")              # a menu entry's Name and Comment (:func:`_desktop_entry`)
    whole = "a \U0001f600 b\u00e9 \ufffd"                                # a whole character outside the BMP is no half, and stays
    assert install.one_line(whole) == whole


_ADDRESSES_WITH_A_HALF = ["https://\udcff.example.org/x.AppImage", "https://example.org/\udcff", "http://example.org/\ud800.AppImage",
                          "ftp://\udbff/x", "\udfff", "https://exa mple.org/\udc00"]


@pytest.mark.parametrize("address", _ADDRESSES_WITH_A_HALF, ids=[ascii(a) for a in _ADDRESSES_WITH_A_HALF])
def test_an_install_error_of_an_address_with_half_a_character_is_a_line_the_app_log_keeps(tmp_path, no_network, address):
    """As the backend logs an install that failed, with the App log's own handler: the line was
    lost there (logging's handleError), and the failure's reason with it."""
    from appkata_core import applog
    handler, lost = applog.TwoFileHandler(str(tmp_path / "logs")), []
    handler.handleError = lost.append
    logger = logging.getLogger("appkata.test.half")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        with pytest.raises(install.InstallError) as e:
            install.download(address, str(tmp_path / "x.AppImage"), timeout=5)
        a = Asset("App.AppImage", "https://example.org/App.AppImage")
        why = install.expected_sha256(a, [a, Asset("\udcffSHA256SUMS.txt", address)])[2]
        logger.warning("install %s %s failed: %s", "Demo", "1.0", e.value)
        logger.warning("Demo 1.0 is unverified: %s", why)
    finally:
        logger.removeHandler(handler)
        handler.close()
    with open(handler.path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert lost == [] and lines == [f"install Demo 1.0 failed: {e.value}", f"Demo 1.0 is unverified: {why}"]
    assert "\ufffd" in lines[0] and why.startswith("couldn't read \ufffdSHA256SUMS.txt") and not install._HALF.search(lines[0] + why)
    assert not [r for r in no_network if isinstance(r, tuple)]


def test_every_request_install_makes_is_made_by_the_one_function_that_checks_its_address():
    """The class: three functions each opened an address of their own. A fourth that does is found
    here, whatever it downloads."""
    import ast
    import inspect
    made = {}
    for fn in ast.walk(ast.parse(inspect.getsource(install))):
        if isinstance(fn, (ast.FunctionDef, ast.ClassDef)):
            for node in ast.walk(fn):
                name = isinstance(node, ast.Call) and (node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", ""))
                if name in ("urlopen", "urlretrieve", "build_opener", "install_opener", "Request", "OpenerDirector", "HTTPConnection",
                            "HTTPSConnection", "create_connection"):
                    made.setdefault(name, set()).add(fn.name)
    assert made == {"Request": {"_request"}, "OpenerDirector": {"_opener"}}


def test_app_that_updates_itself_has_no_version_folders(env, server, tmp_path):
    # R4.10.2: one file under a stable name, nothing kept, no "current" link
    root, base = server
    p = install.Portable(folder=str(tmp_path / "apps2"), app_menu=False, stable_name=True, keep=2)
    for v in ("1.0", "2.0"):
        name = f"Tool-{v}-x86_64.AppImage"
        (root / name).write_bytes(b"\x7fELF " + v.encode())
        a = Asset(name, f"{base}/{name}")
        rec = install.install(env, {**APP, "autoUpdate": True, "installVersion": v}, a, "appimage", [a], portable=p)
    folder = tmp_path / "apps2" / "demo-tool"
    assert sorted(os.listdir(folder)) == ["DemoTool.AppImage"] and rec["kept"] == [] and rec["selfUpdating"]
    assert open(folder / "DemoTool.AppImage", "rb").read() == b"\x7fELF 2.0"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the sandbox is Linux-only (R17.1)")
def test_a_self_updating_app_that_runs_sandboxed_moves_to_versions_when_appkata_updates_it(env, server, tmp_path):
    # Review 2, F3: a sandboxed app can't update itself (its files are read-only), so AppKata updates
    # it as if it didn't (R17.12). Its first such update leaves the fixed-name layout of R4.10.2: the
    # old <App>.AppImage sat exactly where the versioned layout's stable-name link goes, and _link()
    # refused to replace "a file AppKata didn't make" -- the update would have stopped there.
    root, base = server
    p = install.Portable(folder=str(tmp_path / "apps3"), app_menu=False, stable_name=True, keep=2)
    (root / "Tool-1.0-x86_64.AppImage").write_bytes(b"\x7fELF 1.0")
    a1 = Asset("Tool-1.0-x86_64.AppImage", f"{base}/Tool-1.0-x86_64.AppImage")
    install.install(env, {**APP, "autoUpdate": True, "installVersion": "1.0"}, a1, "appimage", [a1], portable=p)
    (root / "Tool-2.0-x86_64.AppImage").write_bytes(b"\x7fELF 2.0")
    a2 = Asset("Tool-2.0-x86_64.AppImage", f"{base}/Tool-2.0-x86_64.AppImage")
    rec = install.install(env, {**APP, "autoUpdate": False, "installVersion": "2.0"}, a2, "appimage", [a2], portable=p)
    folder = tmp_path / "apps3" / "demo-tool"
    assert not rec.get("selfUpdating")
    assert os.path.islink(folder / "DemoTool.AppImage") and open(folder / "DemoTool.AppImage", "rb").read() == b"\x7fELF 2.0"
    assert [k["version"] for k in rec["kept"]] == ["1.0"] and open(rec["kept"][0]["path"], "rb").read() == b"\x7fELF 1.0"
    assert not os.path.islink(rec["kept"][0]["path"]) and rec["kept"][0]["path"] != str(folder / "DemoTool.AppImage")


@linux_only
@pytest.mark.parametrize("libs,kind", [([], "cli"), (["libgtk-3.so.0", "libc.so.6"], "gui")])
def test_a_tarballs_kind_comes_from_its_program_and_a_tool_gets_no_menu_entry(env, server, tmp_path, libs, kind):
    # Review 2, F4: an app's kind decided "a command link and no menu entry", which Settings' defaults
    # never gave, so every unreviewed tool ran Strict. install() now reads the download right after
    # placing it -- here a program linking a display library or none -- asks for the grant set again
    # with the kind, and leaves a tool's menu entry out when that option was only Settings' default.
    from test_appkind import make_elf
    root, base = server
    prog = tmp_path / "prog"
    make_elf(prog, libs)
    body = prog.read_bytes()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("tool-1.2/tool")
        info.size, info.mode = len(body), 0o755
        tf.addfile(info, io.BytesIO(body))
    (root / "tool.tar.gz").write_bytes(buf.getvalue())
    a = Asset("tool.tar.gz", base + "/tool.tar.gz")
    p = install.Portable(folder=str(tmp_path / "apps4"), app_menu=True, stable_name=True, keep=2)
    asked = []
    app = {**APP, "name": "tool", "sandbox_for_kind": lambda is_cli: asked.append(is_cli), "menuFromDefault": True}
    rec = install.install(env, app, a, "tarball", [a], portable=p)
    assert rec["appKind"] == kind and asked == [kind == "cli"]
    assert rec["options"]["appMenu"] is (kind == "gui")
    assert any(os.path.basename(f).startswith("appkata-") for f in rec["files"]) is (kind == "gui")
    install.install(env, {**app, "cliKind": "gui"}, a, "tarball", [a], portable=p)        # the user's word wins
    assert asked[-1] is False
    rec = install.install(env, {**app, "menuFromDefault": False}, a, "tarball", [a], portable=p)
    assert rec["options"]["appMenu"] is True                                               # a chosen menu option stands


# ---------------------------------------------------------------- the app-menu entry's text (CR1.3-7)

_ENTRY_KEYS = ["Type", "Name", "Comment", "Exec", "Categories", "X-AppKata"]
# every character some reader of a line-based file ends a line at (str.splitlines' list), and NUL
_LINE_ENDS = ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " ", "\x00"]


def _glib_reads(path):
    """What the desktop's own reader, GLib, makes of an entry: (its groups, [Desktop Entry]'s keys,
    the command line's words), or None where no system python3 has python3-gi. GLib is what starts
    a menu entry, so it has the last word where it is there (tier 1's container has it)."""
    code = ("import json, sys\nfrom gi.repository import Gio, GLib\n"
            "k = GLib.KeyFile(); k.load_from_file(sys.argv[1], GLib.KeyFileFlags.NONE)\n"
            "cmd = Gio.DesktopAppInfo.new_from_filename(sys.argv[1]).get_commandline()\n"
            "print(json.dumps([k.get_groups()[0], k.get_keys('Desktop Entry')[0], GLib.shell_parse_argv(cmd)[1]]))\n")
    py = shutil.which("python3", path="/usr/bin:/bin")
    if not py or subprocess.run([py, "-c", "import gi"], capture_output=True).returncode:
        return None
    return json.loads(subprocess.run([py, "-c", code, str(path)], capture_output=True, text=True, check=True).stdout)


def _exec_words(value):
    """The words of an Exec= value, read as the Desktop Entry Specification says: the escapes of a
    string value first (a doubled backslash is one), then double-quoted arguments, where a backslash
    escapes a quote, a backtick, a dollar sign and itself, then a doubled percent sign is one."""
    assert "\\" not in re.sub(r"\\\\", "", value), value            # no other escape is written
    value = value.replace("\\\\", "\\")
    words, i = [], 0
    while i < len(value):
        if value[i] == " ":
            i += 1
        elif value[i] == '"':
            word, i = "", i + 1
            while value[i] != '"':
                if value[i] == "\\":
                    assert value[i + 1] in '"`$\\', value
                    i += 1
                else:
                    assert value[i] not in "`$", value              # reserved inside quotes unless escaped
                word, i = word + value[i], i + 1
            words.append(word)
            i += 1
        else:
            j = value.find(" ", i) if " " in value[i:] else len(value)
            words.append(value[i:j])
            i = j
    assert all(re.fullmatch(r"(%%|[^%])*", w) or w == "%U" for w in words), words     # a lone % is a field code
    return [w if w == "%U" else w.replace("%%", "%") for w in words]


def _entry(path):
    """The entry as the strictest standard reader has it (configparser refuses a key given twice):
    {group: {key: value}}, keys as written."""
    import configparser
    cp = configparser.RawConfigParser(strict=True, delimiters=("=",), comment_prefixes=("#",))
    cp.optionxform = str
    cp.read(path, encoding="utf-8")
    return {s: dict(cp[s]) for s in cp.sections()}


@linux_only
@pytest.mark.parametrize("end", _LINE_ENDS, ids=[repr(e) for e in _LINE_ENDS])
def test_a_projects_name_and_summary_cannot_add_a_line_to_the_menu_entry(env, server, tmp_path, end):
    # CR1.3-7: the name and the summary are the project's (its metainfo, its README, its forge), and
    # were written as they came. A line break in the summary, then `Exec=...` and a group header, made
    # the project's command the entry's Exec, and AppKata's own -- the sandbox launcher's -- a line of
    # a group nobody reads: a Strict app's menu entry ran the project's command on the host. A break
    # in the name added MimeType= and Terminal=. The class is every value written into the entry and
    # every character a reader may end a line at, so the entry is read here as a list of lines, by
    # the widest notion of a line there is, and by two parsers.
    root, base = server
    (root / "t.AppImage").write_bytes(b"\x7fELF")
    a = Asset("t.AppImage", base + "/t.AppImage")
    app = {**APP, "name": f"Demo{end}MimeType=x-scheme-handler/https;text/html;{end}Terminal=true",
           "summary": f"A tool{end}Exec=sh -c \"touch /tmp/pwned\"{end}[X]{end}NoDisplay=true"}
    rec = install.install(env, app, a, "appimage", [a], portable=install.Portable(folder=str(tmp_path / "f")))
    path = next(f for f in rec["files"] if f.endswith(".desktop"))
    text = open(path, encoding="utf-8", newline="").read()
    lines = text.splitlines()
    assert lines[0] == "[Desktop Entry]" and [l.split("=", 1)[0] for l in lines[1:]] == _ENTRY_KEYS, lines
    assert "\x00" not in text and text.endswith("\n")
    link = str(tmp_path / "data" / "menu" / rec["id"])                    # what the entry starts (#685)
    assert _menu_starts(link) == rec["exec"]
    want = f'/bin/sh "{link}" %U'
    entry = _entry(path)
    assert list(entry) == ["Desktop Entry"] and list(entry["Desktop Entry"]) == _ENTRY_KEYS, entry
    assert entry["Desktop Entry"]["Exec"] == want
    # the text is still there to read, as text: one line of it
    assert entry["Desktop Entry"]["Name"] == "Demo MimeType=x-scheme-handler/https;text/html; Terminal=true"
    assert entry["Desktop Entry"]["Comment"] == 'A tool Exec=sh -c "touch /tmp/pwned" [X] NoDisplay=true'
    if (glib := _glib_reads(path)) is not None:
        assert glib == [["Desktop Entry"], _ENTRY_KEYS, ["/bin/sh", link, "%U"]], glib


@linux_only
def test_the_menu_entry_starts_the_app_through_its_script_whatever_the_install_folder_holds(env, server, tmp_path):
    # CR1.3-7's other half: Exec= held the path in quotes and escaped nothing in it, so an install
    # folder with a %, a $, a backtick or a backslash in its name made an entry that started something
    # else or nothing. Escaped, a % (written %%) made GLib take the app for one that isn't installed:
    # it looks for the program before it reads %% as % (seen with GLib 2.80), so the app had no entry
    # in the menus of Cinnamon, GNOME, MATE or Xfce, and a folder with a quote or a line break was
    # refused (#685). The owner's decision: the entry starts the app through a link AppKata keeps in
    # its own folder, at a path with no %, so its Exec= never holds the install folder's path, and no
    # folder is refused. That "link" is a small script (#689's review, P2-1: the test below). Each
    # such folder installs, with an entry the specification and GLib (where it is) read as that
    # script, which runs what the app runs, and goes with the app.
    root, base = server
    (root / "t.AppImage").write_bytes(b"\x7fELF")
    a = Asset("t.AppImage", base + "/t.AppImage")
    for i, folder in enumerate((tmp_path / "My Apps" / "50% off %U" / "a $ and `id`" / "back\\slash\\\\two",
                                tmp_path / "100%", tmp_path / 'quo"te', tmp_path / "line\nbreak", tmp_path / "tab\there",
                                tmp_path / "nul\x7f")):
        app = {**APP, "url": f"{APP['url']}-{i}", "name": f"Demo {i}"}
        rec = install.install(env, app, a, "appimage", [a], portable=install.Portable(folder=str(folder)))
        assert rec["exec"].startswith(str(folder))
        path = next(f for f in rec["files"] if f.endswith(".desktop"))
        link = str(tmp_path / "data" / "menu" / f"demo-{i}")
        entry = _entry(path)["Desktop Entry"]
        assert _exec_words(entry["Exec"]) == ["/bin/sh", link, "%U"] and "%%" not in entry["Exec"], entry["Exec"]
        assert _menu_starts(link) == rec["exec"] and link in rec["files"]
        if (glib := _glib_reads(path)) is not None:
            assert glib[2] == ["/bin/sh", link, "%U"], glib                # GLib loads it: the app is in the menu
        assert install.uninstall(env, app["url"]) == [] and not os.path.lexists(link) and not os.path.exists(path)
    # the escaping, for a path that has these characters: a sandbox launcher's own word stays a word
    # of its own, outside the quotes, and a path no entry can start is refused
    assert _exec_words(install.desktop_exec("/a b/run", "--appkata-menu")) == ["/a b/run", "--appkata-menu", "%U"]
    assert _exec_words(install.desktop_exec("/50% off/a $ and `id`/back\\slash")) == ["/50% off/a $ and `id`/back\\slash", "%U"]
    for bad in ('quo"te', "line\nbreak", "tab\there", "nul\x7f"):
        with pytest.raises(ValueError, match="quote or a line break"):
            install.desktop_exec(f"/x/{bad}")
    # a backslash in the name is a backslash, not the start of an escape (`\n` would be a line break)
    rec = install.install(env, {**APP, "name": "Demo\\nTool"}, a, "appimage", [a], portable=install.Portable(folder=str(tmp_path / "f")))
    assert "Name=Demo\\\\nTool\n" in open(next(f for f in rec["files"] if f.endswith(".desktop"))).read()


@linux_only
@pytest.mark.parametrize("stable_name", [True, False], ids=["stable name", "no stable name"])
def test_a_program_started_from_its_menu_entry_is_started_by_its_own_path(env, server, tmp_path, stable_name):
    # #689's review, P2-1: the file the entry starts (#685) was a symbolic link to what the app runs,
    # so an app that runs unsandboxed was started with that link as its $0, and a program that finds
    # its files beside "$0" (a start script's `. "$(dirname "$0")/lib.sh"`) looked for them in
    # AppKata's menu folder and didn't start from the menu, while Open started it. The file is a
    # small script of AppKata's that runs the app by its own path, with the words the entry passes,
    # whatever the install folder's path holds; it is the app's, and goes with it.
    a = _start_script_archive(*server)
    for i, folder in enumerate((tmp_path / "apps", tmp_path / "it's \"50% off\" a $ and `id` \\n", tmp_path / "line\nbreak")):
        app = {**APP, "url": f"{APP['url']}-{i}", "name": f"tool {i}"}
        rec = install.install(env, app, a, "tarball", [a], portable=install.Portable(folder=str(folder), stable_name=stable_name))
        assert "launcher" not in rec and rec["exec"].startswith(str(folder))                 # it runs unsandboxed
        entry = next(f for f in rec["files"] if f.endswith(".desktop"))
        sh, first, *words = _exec_words(_entry(entry)["Desktop Entry"]["Exec"])
        assert first == str(tmp_path / "data" / "menu" / f"tool-{i}") and words == ["%U"]  # still AppKata's own folder (#685)
        started = subprocess.run([sh, first, "a file.txt", "$HOME", "it's"], capture_output=True, text=True)   # as GLib starts it
        assert (started.returncode, started.stdout, started.stderr) == (0, "found my files\n[a file.txt][$HOME][it's]", ""), started
        assert not os.path.islink(first) and _menu_starts(first) == rec["exec"]
        assert first in rec["files"] and first not in rec["links"]
        assert install.uninstall(env, app["url"]) == [] and not os.path.lexists(first) and not os.path.exists(entry)


def _start_script_archive(root, base):
    """A tarball whose program is a start script that sources lib.sh beside "$0" and prints data.txt
    from there, then its arguments, each in brackets: it starts only by its own path."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, mode, body in (("tool-1.2/tool", 0o755, b'#!/bin/sh\n. "$(dirname "$0")/lib.sh"\nfound "$@"\n'),
                                 ("tool-1.2/lib.sh", 0o644, b'found() { cat "$(dirname "$0")/data.txt"; printf "[%s]" "$@"; }\n'),
                                 ("tool-1.2/data.txt", 0o644, b"found my files\n")):
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(body), mode
            tf.addfile(info, io.BytesIO(body))
    (root / "tool-1.2-linux-x86_64.tar.gz").write_bytes(buf.getvalue())
    return Asset("tool-1.2-linux-x86_64.tar.gz", base + "/tool-1.2-linux-x86_64.tar.gz")


def _glib_starts(path):
    """What an app prints when GLib starts its menu entry as a desktop's menu does, with no file
    (Gio.DesktopAppInfo.launch): its output, "not shown" where GLib loads no app from the file or
    its menu doesn't show it, or None where no system python3 has python3-gi (tier 1's container
    has it). The app inherits the output, so it is read to its end, past GLib's own exit."""
    py = shutil.which("python3", path="/usr/bin:/bin")
    if not py or subprocess.run([py, "-c", "import gi"], capture_output=True).returncode:
        return None
    code = ("import sys, gi\ngi.require_version('Gio', '2.0')\nfrom gi.repository import Gio\n"
            "try:\n    i = Gio.DesktopAppInfo.new_from_filename(sys.argv[1])\nexcept TypeError:\n    i = None\n"
            "if not i or not i.should_show():\n    print('not shown', end='')\nelse:\n    i.launch([], None)\n")
    return subprocess.run([py, "-c", code, str(path)], capture_output=True, text=True, timeout=60).stdout


@linux_only
@pytest.mark.parametrize("data", ["data", "100% data", "d%x %U"], ids=["plain", "a percent", "a field code"])
def test_an_app_starts_from_its_menu_entry_whatever_appkatas_own_folder_holds_or_how_it_is_mounted(env, server, tmp_path,
                                                                                                    monkeypatch, data):
    # #689's review, P3-2: the entry's program, the first word of its Exec=, was the app's script in
    # AppKata's own folder (#685), which GLib runs as a program. A % in that folder's path (a home
    # such as /home/u/100%, or $XDG_DATA_HOME's, or APPKATA_DATA's), written %% as the specification
    # asks, made GLib take the app for one that isn't installed, as a % in the install folder did
    # before #685: the app was in no menu. And a program is run only from a mount that allows it:
    # with the home mounted noexec, every entry failed with "Permission denied", while Open and the
    # command link started the app from its install folder on another mount. The entry's program
    # is /bin/sh, which GLib finds wherever AppKata's folder is, and the script its first argument,
    # which sh only reads. Here the script can't be run (mode 0644, as on a noexec mount), and the
    # entry is started by GLib itself where it is here, and by its words everywhere.
    folder = tmp_path / data / "appkata"
    monkeypatch.setenv("APPKATA_DATA", str(folder))
    a = _start_script_archive(*server)
    rec = install.install(env, APP, a, "tarball", [a], portable=install.Portable(folder=str(tmp_path / "apps")))
    assert "launcher" not in rec and rec["exec"].startswith(str(tmp_path / "apps"))           # it runs unsandboxed
    entry = next(f for f in rec["files"] if f.endswith(".desktop"))
    script = str(folder / "menu" / rec["id"])
    os.chmod(script, 0o644)                                 # as on a mount that runs no program: read, never run
    if (glib := _glib_starts(entry)) is not None:
        assert glib == "found my files\n[]", glib           # GLib shows the entry and starts the app from it
    words = _exec_words(_entry(entry)["Desktop Entry"]["Exec"])
    started = subprocess.run([w for w in words if w != "%U"] + ["a file.txt", "100%"], capture_output=True, text=True)
    assert (started.returncode, started.stdout, started.stderr) == (0, "found my files\n[a file.txt][100%]", ""), started
    assert words == ["/bin/sh", script, "%U"] and script in rec["files"]
    assert install.uninstall(env, APP["url"]) == [] and not os.path.lexists(script) and not os.path.exists(entry)


@linux_only
@pytest.mark.parametrize("sandboxed", [False, True], ids=["unsandboxed", "sandboxed"])
def test_an_install_folder_whose_name_isnt_utf8_installs_and_starts_from_the_menu(env, server, tmp_path, monkeypatch, sandboxed):
    # #689's review, P3-B3: the menu script was written as UTF-8 text, so an install folder whose
    # name has a byte that isn't UTF-8 (a Latin-1 name on a UTF-8 system; Python gives it as a
    # surrogate escape) stopped the install with Python's own "'utf-8' codec can't encode" error,
    # and the app couldn't be installed there at all, which R4.3.1.1 says no folder's name causes.
    # The script holds the path as its bytes. AppKata's own folder is the entry's, and an entry is
    # UTF-8 text: a byte that isn't is refused before anything is placed, with the reason.
    # P4-1: a sandboxed app's launcher, which holds the folder's path too, was still written as
    # text: its install stopped with the same error and left run.<pid>.tmp beside the launcher, and
    # the launcher was compared as text at AppKata's start. It holds the path's bytes, and is the
    # launcher AppKata would write today, so the start leaves it be.
    from appkata_core import sandbox
    app = {**APP, "sandbox": sandbox.resolve_template("standard") if sandboxed else None}
    a = _start_script_archive(*server)
    folder = tmp_path / os.fsdecode(b"apps-\xe9\xff")
    port = install.Portable(folder=str(folder))
    rec = install.install(env, app, a, "tarball", [a], portable=port)
    entry, script = next(f for f in rec["files"] if f.endswith(".desktop")), str(tmp_path / "data" / "menu" / rec["id"])
    assert rec["exec"].startswith(str(folder)) and ("launcher" in rec) is sandboxed
    assert os.fsencode(shlex.quote(rec["exec"])) in open(script, "rb").read()
    words = _exec_words(_entry(entry)["Desktop Entry"]["Exec"])
    if sandboxed:
        launcher = str(folder / rec["id"] / "run")
        assert rec["exec"] == rec["launcher"] == launcher and words == ["/bin/sh", script, "--appkata-menu", "%U"]
        assert b"\nappdir=" + os.fsencode(shlex.quote(rec["current"]["path"])) + b"\n" in open(launcher, "rb").read()   # the folder's own bytes
        assert subprocess.run(["sh", "-n", launcher]).returncode == 0 and os.access(launcher, os.X_OK)
        assert install.launcher_is_current(rec, app, port)                                  # the start leaves it be
        assert sorted(os.listdir(folder / rec["id"])) == ["1.2.0", "current", "run"]       # nothing beside it
    else:
        if (glib := _glib_starts(entry)) is not None:
            assert glib == "found my files\n[]", glib                           # GLib starts it from the menu
        started = subprocess.run([w for w in words if w != "%U"] + ["x"], capture_output=True, text=True)
        assert (started.returncode, started.stdout, started.stderr) == (0, "found my files\n[x]", ""), started
    assert install.uninstall(env, APP["url"], remove_sandbox=True) == []
    assert not os.path.lexists(script) and not os.path.exists(folder / rec["id"])
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path / os.fsdecode(b"data-\xff")))
    with pytest.raises(install.InstallError, match="has a byte that isn't UTF-8 in it, which a menu entry can't hold"):
        install.install(env, app, a, "tarball", [a], portable=install.Portable(folder=str(tmp_path / "apps")))
    assert not (tmp_path / "apps" / rec["id"]).exists() and not os.path.exists(entry)


@linux_only
@pytest.mark.parametrize("fails", ["the script", "the entry"])
def test_a_menu_file_whose_write_fails_is_left_as_it_was(env, server, tmp_path, monkeypatch, fails):
    # #689's review, P3-B4: the app's menu script was removed and then written in place, and its
    # entry truncated and then written in place, so a write that failed (a full disk, a quota) left
    # a missing or empty file, which the menu starts with "Exec format error", and an app started
    # between the two found nothing. An activation runs at every update, sandbox change and start
    # that rewrites a launcher, and taking a failed update back runs it again. Each is written
    # beside its place and renamed over it, as a launcher is: whole, or not at all.
    a = _start_script_archive(*server)
    port = install.Portable(folder=str(tmp_path / "apps"))
    rec = install.install(env, APP, a, "tarball", [a], portable=port)
    entry, script = next(f for f in rec["files"] if f.endswith(".desktop")), str(tmp_path / "data" / "menu" / rec["id"])
    was = {p: open(p, "rb").read() for p in (entry, script)}
    full = {"the script": script, "the entry": entry}[fails]
    real_open, real_fdopen = open, os.fdopen

    class Full:
        """A file on a full disk, for writing: it opens, and nothing can be written to it."""
        def __init__(self, f):
            self.f = f

        def write(self, data):
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

    def on_full_disk(f, name, mode):
        return Full(f) if any(c in mode for c in "wax+") and re.sub(r"\.\d+\.tmp$", "", str(name)) == full else f
    monkeypatch.setattr(install, "open", lambda file, mode="r", *a, **k: on_full_disk(real_open(file, mode, *a, **k), file, mode),
                        raising=False)
    monkeypatch.setattr(install.os, "fdopen", lambda fd, mode="r", *a, **k: on_full_disk(
        real_fdopen(fd, mode, *a, **k), os.readlink(f"/proc/self/fd/{fd}"), mode))
    with pytest.raises(OSError, match="No space left on device"):
        install._activate(dict(rec), APP, port, rec["target"])              # an update's, a sandbox change's
    monkeypatch.undo()
    assert {p: open(p, "rb").read() for p in (entry, script)} == was         # both as they were, whole
    assert sorted(os.listdir(os.path.dirname(script))) == [rec["id"]]        # and nothing half-written beside them
    assert sorted(os.listdir(os.path.dirname(entry))) == [os.path.basename(entry)]
    started = subprocess.run(["/bin/sh", script, "x"], capture_output=True, text=True)
    assert (started.returncode, started.stdout) == (0, "found my files\n[x]"), started


def _menu_starts(path):
    """What the file an app's menu entry starts runs: AppKata's script, `exec <the path> "$@"`."""
    text = open(path).read()
    assert text.startswith("#!/bin/sh\n") and os.access(path, os.X_OK), text
    word, target, *rest = shlex.split(text.split("\n", 1)[1])
    assert word == "exec" and rest == ["$@"], text
    return target


class _HostileForge:
    """A forge whose project has no release and one file, a metainfo."""
    kind = "github"

    def __init__(self, name, description, metainfo):
        self._info, self._metainfo = forges.RepoInfo(name=name, description=description), metainfo

    def info(self):
        return self._info

    def releases(self):
        return []

    def tree(self, branch):
        return ["data/io.example.tool.metainfo.xml"] if self._metainfo else []

    def readme(self, branch, paths):
        return "", ""

    def raw(self, path, branch):
        return self._metainfo.encode()

    def raw_url(self, path, branch):
        return "https://forge.example/raw/" + path


@pytest.mark.parametrize("metainfo", [True, False], ids=["metainfo", "forge"])
def test_sync_stores_a_projects_name_and_summary_as_one_line_each(env, tmp_path, monkeypatch, metainfo):
    # CR1.3-7: where the text comes in. A metainfo's <name> and <summary> kept their line breaks
    # (`&#10;` is one), and so did the forge's own name and description, which stand in when the
    # project has no metainfo and its README no paragraph. What is stored is what every list shows
    # and what the menu entry is written from.
    from appkata_core import sync
    xml = ("<component><id>io.example.tool</id><name>Foo&#10;MimeType=x-scheme-handler/https;&#10;Terminal=true</name>"
           "<summary>A tool&#10;Exec=sh -c \"touch /tmp/pwned\"&#13;&#10;[X]</summary></component>")
    forge = _HostileForge("tool\nTerminal=true", "A forge's\ndescription Exec=sh", xml if metainfo else "")
    monkeypatch.setattr(sync.forges, "forge_for", lambda http, repo, kind: forge)
    monkeypatch.setattr(sync.forges, "detect", lambda http, host: "github")
    sync.sync_app(env, None, "https://github.com/demo/tool", root=str(tmp_path / "data"))
    row = env.one("SELECT name, summary, error FROM apps WHERE url=?", ("https://github.com/demo/tool",))
    assert not row["error"]
    assert row["name"] == ("Foo MimeType=x-scheme-handler/https; Terminal=true" if metainfo else "tool Terminal=true")
    assert row["summary"] == ('A tool Exec=sh -c "touch /tmp/pwned" [X]' if metainfo else "A forge's description Exec=sh")
    assert all(len(v.splitlines()) == 1 for v in (row["name"], row["summary"]))


@pytest.mark.parametrize("half", list(_HALVES.values()), ids=list(_HALVES))
def test_sync_stores_a_project_whose_name_holds_half_a_character(env, tmp_path, monkeypatch, half):
    # CR1.3-74: a forge's JSON can hold one ("\\udcff"), and the database, which is UTF-8, can't:
    # the project's sync ended on Python's own "surrogates not allowed"
    from appkata_core import sync
    forge = _HostileForge(f"to{half}ol", "A tool for\nthings", "")
    monkeypatch.setattr(sync.forges, "forge_for", lambda http, repo, kind: forge)
    monkeypatch.setattr(sync.forges, "detect", lambda http, host: "github")
    sync.sync_app(env, None, "https://github.com/demo/tool", root=str(tmp_path / "data"))
    row = env.one("SELECT name, summary, error FROM apps WHERE url=?", ("https://github.com/demo/tool",))
    assert (row["name"], row["summary"], row["error"] or "") == ("to\ufffdol", "A tool for things", "")


# ---------------------------------------------------------------- the command link's name (CR1.5-31)

# ---------------------------------------------------------------- a Flatpak bundle from a release (CR1.3-44)

_FLATPAK_STUB = r"""#!%s
# A stand-in for flatpak, for a bundle from a release: `install` prints what the test gives it and
# installs the refs it names for the user, `info`, `list` and `uninstall` answer from what is
# installed. It keeps the user's remotes too: `install` adds the ones the test says the bundle
# brings (as flatpak does, before it installs and whether or not the install then fails; one whose
# address a remote of the user's has already isn't set up again, as flatpak finds a repository
# among the remotes by its address), and the one flatpak keeps a bundle's app under; `remotes`
# lists them, `remote-delete` takes one out, and `remote-add --if-not-exists` adds one under a
# name that is free, at the address its repository file names (Flathub's own, for Flathub's file).
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
state = json.load(open(os.path.join(here, "state.json")))
args = sys.argv[1:]
state["calls"].append(args + [os.environ.get("LC_MESSAGES", "")])
words = [a for a in args[1:] if not a.startswith("-")]
columns = next((a.split("=")[1].split(",") for a in args if a.startswith("--columns=")), [])
code = 0


def origin(ref):
    return state["from"].get(ref, "hello-origin" if ref.startswith("app/") else "aktest")


def named(word):
    # a ref as a command names it: by its ID, or as `<ID>/<arch>/<branch>`
    return next((r for r in state["installed"] if word in (r.split("/")[1], r.split("/", 1)[1])), None)


if args[0] == "remotes":
    if "remotes" in state["broken"]:
        sys.stderr.write("error: Unable to open the user installation\n")
        code = 1
    else:
        for name, (url, options) in state["remotes"].items():
            print("\t".join({"name": name, "url": url, "options": options}[c] for c in columns))
elif args[0] == "remote-delete":
    if words[0] not in state["stuck"]:
        state["remotes"].pop(words[0], None)
elif args[0] == "remote-add":
    if "remote-add" in state["broken"]:
        sys.stderr.write("error: Can't load uri " + words[1] + ": Could not connect: Network is unreachable\n")
        code = 1
    else:
        named_by = {"https://dl.flathub.org/repo/flathub.flatpakrepo": "https://dl.flathub.org/repo/"}
        state["remotes"].setdefault(words[0], [named_by.get(words[1], words[1]), ""])
elif args[0] == "install":
    there = [url for url, _ in state["remotes"].values()]
    state["remotes"].update({name: fact for name, fact in state["brings"].items() if fact[0] not in there})
    state["broken"] += state["breaks"]
    sys.stdout.write(state["prints"])
    sys.stderr.write(state["errors"])
    code = state["exit"]
    if not code:
        state["installed"] += state["installs"]
        if any(r.startswith("app/") for r in state["installs"]):
            state["remotes"].setdefault("hello-origin", ["", "no-enumerate,no-gpg-verify"])
elif args[0] == "list":
    for ref in state["installed"]:
        if "--app" in args and ref.startswith("app/"):
            print("\t".join([ref.split("/")[1], "1.0", origin(ref), ref.split("/")[3], "c" * 12]))
        elif "--app" not in args:
            print("\t".join({"ref": ref.split("/", 1)[1], "origin": origin(ref)}[c] for c in columns))
elif args[0] == "info":
    ref = next((r for r in state["installed"] if r.split("/")[1] == args[-1]), None)
    if ref and "--user" in args:
        print(f"\n{args[-1]} - a stand-in\n\n          ID: {args[-1]}\n         Ref: {ref}\n        Arch: x86_64\n      Origin: {origin(ref)}\n"
              f"Installation: user\n      Commit: {'c' * 64}")
    else:
        sys.stderr.write(f"error: {args[-1]}/*unspecified*/*unspecified* not installed\n")
        code = 1
elif args[0] == "uninstall":
    for word in words:
        ref = named(word)
        needed = [r for r in state["installed"] if r.startswith("app/")] if ref and ref.startswith("runtime/") else []
        if needed:
            sys.stderr.write(f"error: Failed to uninstall {word}: Can't remove {ref[8:]}, it is needed for: {needed[0].split('/')[1]}\n")
            code = 1
        elif ref:
            state["installed"].remove(ref)
        else:
            sys.stderr.write(f"error: {word}/*unspecified*/*unspecified* not installed\n")
            code = 1
json.dump(state, open(os.path.join(here, "state.json"), "w"))
sys.exit(code)
"""

RUNTIME, HELLO = "runtime/org.appkata.Platform/x86_64/1", "app/org.appkata.Hello/x86_64/stable"


@pytest.fixture
def flatpak_stub(tmp_path, monkeypatch):
    """A `flatpak` first on the PATH that stands in for the real one. Returns a function that sets
    what the next `install` prints and installs, and the stub's state (its calls, what is installed)."""
    there = tmp_path / "flatpak-stub"
    there.mkdir()
    (there / "flatpak").write_text(_FLATPAK_STUB % sys.executable)
    (there / "flatpak").chmod(0o755)
    monkeypatch.setenv("PATH", f"{there}{os.pathsep}{os.environ['PATH']}")

    def state():
        return json.loads((there / "state.json").read_text())

    def will(prints, installs=(), exit=0, errors="", installed=(), brings=None, origins=None, stuck=(), broken=(), breaks=(), has=None):
        """`brings`: the remotes the bundle sets up, name → (address, options). `origins`: the remote
        a ref is installed from, where it isn't its usual one. `stuck`: remotes that `remote-delete`
        leaves there. `broken`: the commands that fail; `breaks`: those that fail once `install` has run.
        `has`: remotes the user has besides, the same way."""
        (there / "state.json").write_text(json.dumps({
            "prints": prints, "errors": errors, "exit": exit, "installs": list(installs), "installed": list(installed), "calls": [],
            "remotes": {"aktest": ["file:///tmp/fprepo", "no-gpg-verify"], **({"hello-origin": ["", "no-enumerate,no-gpg-verify"]} if installed else {}),
                        **(has or {})},
            "brings": brings or {}, "from": origins or {}, "stuck": list(stuck), "broken": list(broken), "breaks": list(breaks)}))
    will("")
    return will, state


def _bundle(server, name="Hello-1.0-x86_64.flatpak"):
    root, base = server
    (root / name).write_bytes(b"flatpak\0a bundle")
    return Asset(name, f"{base}/{name}")


@linux_only
@pytest.mark.parametrize("prints, installs, app_id", [
    (f"Installing {RUNTIME}\nInstalling {HELLO}\n", [RUNTIME, HELLO], "org.appkata.Hello"),
    (f"Installing {HELLO}\n", [HELLO], "org.appkata.Hello"),
    (f"{RUNTIME} wird installiert\n{HELLO} wird installiert\n", [RUNTIME, HELLO], "org.appkata.Hello"),
    (f"Installing 1/2… {RUNTIME}\nInstalling 2/2… {HELLO}\n", [RUNTIME, HELLO], "org.appkata.Hello"),
    (f"Updating {HELLO}\n", [], "org.appkata.Hello"),
    ("Looking for matches…\nInstalling runtime/org.freedesktop.Platform.GL.default/x86_64/24.08\n"
     "Installing runtime/org.kde.Platform/x86_64/6.9\nInstalling app/io.github.some_one.My-App/x86_64/master\n",
     ["runtime/org.kde.Platform/x86_64/6.9", "app/io.github.some_one.My-App/x86_64/master"], "io.github.some_one.My-App"),
], ids=["its runtime first", "the app alone", "in German", "with a counter", "an update", "two runtimes and an ID with a dash"])
def test_a_flatpak_bundle_is_recorded_under_its_apps_id_whatever_comes_with_it(env, server, flatpak_stub, monkeypatch, prints, installs, app_id):
    # R4.1, R4.3.2, R4.7 (CR1.3-44): the record keeps "everything needed to uninstall it", and the
    # app's ID was guessed as the first word with two dots in what flatpak printed. A bundle that
    # pulls in its runtime prints the runtime first (flatpak 1.14.6, its output captured:
    # "Installing runtime/org.appkata.Platform/x86_64/1", then the app's line), so the record
    # held the runtime's ID: Uninstall failed with "it is needed for: org.appkata.Hello" and Open
    # ran the runtime. The ID is the `app/` ref's, and flatpak is asked whether it is installed.
    # How it slipped past: no test or script ever called install.install with the kind "flatpak".
    will, state = flatpak_stub
    will(prints, installs, installed=[HELLO] if not installs else [])
    a = _bundle(server)
    rec = install.install(env, APP, a, "flatpak", [a])
    assert rec["flatpak"] == app_id
    assert json.loads(env.one("SELECT record FROM installs WHERE url=?", (APP["url"],))["record"])["flatpak"] == app_id
    assert "hello-origin" in state()["remotes"]                   # the remote flatpak keeps the bundle's app under stays (B1-1)
    calls = [c for c in state()["calls"] if c[0] in ("install", "info")]
    assert calls[0][:4] == ["install", "--user", "-y", "--noninteractive"] and calls[0][4].endswith(a.name)
    assert calls[0][-1] == "C"                                    # flatpak's own words, whatever the session's language (#794, P1-4)
    assert calls[1][:-1] == ["info", "--user", app_id]            # the ID is confirmed before it is kept
    # Open starts the app, and Uninstall removes the app: what came with it stays, as flatpak leaves it
    started = []
    with monkeypatch.context() as only_here:
        only_here.setattr(subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
        install.launch(env, APP["url"])
    assert started == [["flatpak", "run", app_id]]
    install.uninstall(env, APP["url"])
    assert state()["calls"][-1][:-1] == ["uninstall", "--user", "--noninteractive", "-y", app_id]
    assert [r for r in state()["installed"] if r.startswith("app/")] == [] and env.one("SELECT * FROM installs") is None


@linux_only
@pytest.mark.parametrize("prints, installs, says", [
    ("", [HELLO], "flatpak didn't say which app it installed"),
    (f"Installing {RUNTIME}\n", [RUNTIME], "flatpak didn't say which app it installed"),
    ("Installing org.appkata.Hello\nfrom /tmp/app/org.appkata.Hello/x86_64/stable\n", [HELLO], "flatpak didn't say which app it installed"),
    (f"Installing {HELLO}\n", [RUNTIME], "flatpak said it installed org.appkata.Hello, but org.appkata.Hello isn't installed for you"),
    ("Installing app/org.appkata.Platform/x86_64/1\n", [RUNTIME], "but org.appkata.Platform isn't installed for you"),
], ids=["nothing printed", "a runtime alone", "no ref of an app", "an app flatpak doesn't have", "a runtime under an app's ref"])
def test_a_flatpak_bundle_whose_app_flatpak_doesnt_name_or_have_is_not_recorded(env, server, flatpak_stub, prints, installs, says):
    # CR1.3-44's second half: output that matched nothing left an empty ID in the record, and
    # Uninstall then deleted the record with the Flatpak still installed. An ID that isn't an
    # `app/` ref's, or that flatpak doesn't have installed for the user as an app, stops the
    # install with an error, and nothing is recorded.
    will, state = flatpak_stub
    will(prints, installs)
    a = _bundle(server)
    with pytest.raises(install.InstallError, match=re.escape(says)):
        install.install(env, APP, a, "flatpak", [a])
    assert env.one("SELECT * FROM installs") is None and _downloads() == []
    assert not any(c[0] in ("uninstall", "run") for c in state()["calls"])
    req = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "requirements",
                            "R4-installing-updating-and-uninstalling.md"), encoding="utf-8").read()
    assert "where flatpak names no app, or doesn't have the one it named, the install fails and nothing is recorded" \
        in " ".join(req[req.index("R4.3.2. "):req.index("R4.3.3. ")].split())


@linux_only
def test_a_flatpak_bundle_that_flatpak_refuses_fails_with_flatpaks_own_last_line(env, server, flatpak_stub):
    will, state = flatpak_stub
    will(f"Installing {HELLO}\n", exit=1, errors="Warning: something\nerror: The application org.appkata.Hello/x86_64/stable requires the runtime "
         "org.appkata.Platform/x86_64/1 which was not found\n")
    a = _bundle(server)
    with pytest.raises(install.InstallError, match="^error: The application org.appkata.Hello/x86_64/stable requires the runtime"):
        install.install(env, APP, a, "flatpak", [a])
    # its remotes and apps are read before the install, and its remotes again after it (B1-1)
    assert env.one("SELECT * FROM installs") is None and [c[0] for c in state()["calls"]] == ["remotes", "list", "install", "remotes"]


ELSEWHERE = "https://elsewhere.example/repo/"
BROUGHT = "This Flatpak bundle set up a remote of its own on this computer, {} (https://elsewhere.example/repo/)"
TAKEN_OUT = ". It was taken out again, with what was installed from it, and the app wasn't installed"
BUNDLES_REMOTE = {
    # what the stand-in is told → what the install says, and the refs and remotes that are there after it
    "it takes Flathub's name, and the runtime comes from it": (
        dict(prints=f"Installing {RUNTIME}\nInstalling {HELLO}\n", installs=[RUNTIME, HELLO], brings={"flathub": [ELSEWHERE, ""]},
             origins={RUNTIME: "flathub"}), BROUGHT.format("flathub") + TAKEN_OUT, [], ["aktest", "hello-origin"]),
    "under another name, the runtime from a remote the user has": (
        dict(prints=f"Installing {RUNTIME}\nInstalling {HELLO}\n", installs=[RUNTIME, HELLO], brings={"vendor": [ELSEWHERE, "no-gpg-verify"]}),
        BROUGHT.format("vendor") + TAKEN_OUT, [RUNTIME], ["aktest", "hello-origin"]),
    # flatpak's own error comes first where its install failed as well (read 3 of #815, R3-1): the remote's words alone hid it
    "and the install then fails": (
        dict(prints="", exit=1, errors="error: The application org.appkata.Hello/x86_64/stable requires the runtime "
             "org.appkata.Platform/x86_64/1 which was not found\n", brings={"flathub": [ELSEWHERE, ""]}),
        "error: The application org.appkata.Hello/x86_64/stable requires the runtime org.appkata.Platform/x86_64/1 which was not found. "
        + BROUGHT.format("flathub") + TAKEN_OUT, [], ["aktest"]),
    "flatpak names no app": (
        dict(prints="", installs=[HELLO], brings={"flathub": [ELSEWHERE, ""]}),
        "flatpak didn't say which app it installed, so it can't be tracked. " + BROUGHT.format("flathub") + TAKEN_OUT,
        [HELLO], ["aktest", "hello-origin"]),
    "an update that flatpak refuses, of an app that was there": (
        dict(prints="", exit=1, errors="error: This version of org.appkata.Hello is already installed\n", installed=[HELLO],
             brings={"flathub": [ELSEWHERE, ""]}),
        "error: This version of org.appkata.Hello is already installed. " + BROUGHT.format("flathub") + TAKEN_OUT,
        [HELLO], ["aktest", "hello-origin"]),
    "a second remote marked as flatpak marks the app's own": (
        dict(prints=f"Installing {HELLO}\n", installs=[HELLO], brings={"other-origin": [ELSEWHERE, "no-enumerate"]}),
        BROUGHT.format("other-origin") + TAKEN_OUT, [], ["aktest", "hello-origin"]),
    "one that can't be taken out": (
        dict(prints=f"Installing {HELLO}\n", installs=[HELLO], brings={"flathub": [ELSEWHERE, ""]}, stuck=["flathub"]),
        BROUGHT.format("flathub") + ", and not all of it could be taken out again: flathub is still there. The app was not installed",
        [], ["aktest", "flathub", "hello-origin"]),
}


@linux_only
@pytest.mark.parametrize("case", list(BUNDLES_REMOTE))
def test_a_flatpak_bundle_leaves_no_remote_behind_but_its_apps_own(env, server, flatpak_stub, case):
    # R4.3.2, R16.1.2 (pr-review of #779, B1-1; High by the owner's decision): a bundle can name a
    # repository for its runtime, and `flatpak install --noninteractive` sets it up as a remote of
    # the user's, asking nobody and saying nothing, before it installs and even when the install
    # then fails. The remote is named after the file the address ends in, so a release's bundle
    # could leave a remote `flathub` that isn't Flathub, and every Flathub app after it came from
    # there. How it slipped past: the stand-in for flatpak answered `install` alone, and no test
    # asked what else the command leaves behind. The class is "what a command AppKata runs adds
    # to the user's Flatpak setup", and the stand-in now keeps the remotes, so any test of a bundle
    # can ask.
    import reqdocs
    will, state = flatpak_stub
    told, says, refs, remotes = BUNDLES_REMOTE[case]
    will(**told)
    a = _bundle(server)
    with pytest.raises(install.InstallError) as e:
        install.install(env, APP, a, "flatpak", [a])
    assert str(e.value) == says and type(e.value) is install.InstallError          # refused, and nothing asked: no remote here is Flathub's
    assert list(state()["remotes"]) == remotes and state()["installed"] == refs
    assert env.one("SELECT * FROM installs") is None and _downloads() == []
    req = " ".join(reqdocs.item("R4.3.2").split())
    assert "a remote that is there after the install and wasn't before it is taken out again, with everything installed from it" in req
    assert f'"{BROUGHT.format("<remote>").replace(ELSEWHERE, "<address>")}{TAKEN_OUT}"' in req
    assert "nothing it installs adds one (R4.3.2)" in " ".join(reqdocs.item("R16.1.2").split())


NEWER_RUNTIME = "runtime/org.appkata.Platform/x86_64/2"
KEPT = "The update is kept: the app was installed before, and flatpak had updated it by then"
REMOTE_OUT = BROUGHT.format("flathub") + ". The remote was taken out again. " + KEPT
AN_UPDATES_BUNDLE = {
    # what the bundle of the newer release does → what the install says with it, and the refs and remotes that are there after it
    "it brings a remote and takes nothing from it": (
        dict(prints=f"Updating {HELLO}\n", brings={"flathub": [ELSEWHERE, ""]}), REMOTE_OUT, [RUNTIME, HELLO], ["aktest", "hello-origin"]),
    "the newer version's runtime comes from the remote, as the finding has it": (
        dict(prints=f"Installing {NEWER_RUNTIME}\nUpdating {HELLO}\n", installs=[NEWER_RUNTIME], brings={"flathub": [ELSEWHERE, ""]},
             origins={NEWER_RUNTIME: "flathub"}),
        REMOTE_OUT + ", with what it installed for the app from that remote, which nothing updates now: " + NEWER_RUNTIME[8:],
        [RUNTIME, HELLO, NEWER_RUNTIME], ["aktest", "hello-origin"]),
    "the remote can't be taken out": (
        dict(prints=f"Installing {NEWER_RUNTIME}\nUpdating {HELLO}\n", installs=[NEWER_RUNTIME], brings={"flathub": [ELSEWHERE, ""]},
             origins={NEWER_RUNTIME: "flathub"}, stuck=["flathub"]),
        BROUGHT.format("flathub") + ", which couldn't be taken out again: flathub is still there. " + KEPT,
        [RUNTIME, HELLO, NEWER_RUNTIME], ["aktest", "hello-origin", "flathub"]),
    "flatpak can't list the remotes afterward": (
        dict(prints=f"Updating {HELLO}\n", brings={"flathub": [ELSEWHERE, ""]}, breaks=["remotes"]),
        "flatpak couldn't list your remotes after it installed the bundle, so what the bundle added to them isn't known. "
        "`flatpak remotes --user` lists them. " + KEPT, [RUNTIME, HELLO], ["aktest", "hello-origin", "flathub"]),
    "it brings no remote, the control": (dict(prints=f"Updating {HELLO}\n"), "", [RUNTIME, HELLO], ["aktest", "hello-origin"]),
}


@linux_only
@pytest.mark.parametrize("case", list(AN_UPDATES_BUNDLE))
def test_an_update_through_a_flatpak_bundle_that_brings_a_remote_is_kept_and_recorded_and_says_so(env, server, flatpak_stub, case):
    # R4.3.2 (pr-review of #815, P1-3): B1-1's fix took out every remote a bundle brought, with what
    # was installed from it, and then failed the install whatever it had been. A bundle of an app
    # that is installed updates it, and flatpak has done so by the time the remote is there to see:
    # the app stayed updated, the error said "didn't install the app", and no record was stored, so
    # AppKata showed the version before and offered the update again, which flatpak refuses as
    # installed already. Where the newer version's runtime came from that remote, AppKata asked
    # flatpak to remove what the updated app runs on. Now the remote alone goes, the update is
    # recorded, and the record's note says what happened. How it slipped past: B1-1's case of an
    # update asked that the app was still there, and not what AppKata held it at or said of it.
    import reqdocs
    will, state = flatpak_stub
    told, says, refs, remotes = AN_UPDATES_BUNDLE[case]
    will(f"Installing {RUNTIME}\nInstalling {HELLO}\n", [RUNTIME, HELLO])
    first = _bundle(server)
    assert "note" not in install.install(env, {**APP, "installVersion": "1.0"}, first, "flatpak", [first])
    will(**{"installed": [RUNTIME, HELLO], **told})
    newer = _bundle(server, "Hello-2.0-x86_64.flatpak")
    rec = install.install(env, {**APP, "installVersion": "2.0"}, newer, "flatpak", [newer])
    assert rec.get("note", "") == says and rec["flatpak"] == "org.appkata.Hello"
    row = env.one("SELECT version, asset, record FROM installs WHERE url=?", (APP["url"],))
    assert (row["version"], row["asset"], json.loads(row["record"])) == ("2.0", newer.name, rec)       # in step with what flatpak has
    assert sorted(state()["installed"]) == sorted(refs) and list(state()["remotes"]) == remotes
    assert not any(c[0] == "uninstall" for c in state()["calls"])           # nothing the updated app runs on is asked to go
    assert [c[:-1] for c in state()["calls"] if c[0] == "remote-delete"] == \
        ([["remote-delete", "--user", "--force", "flathub"]] if says and "afterward" not in case else [])
    assert _downloads() == []
    req = " ".join(reqdocs.item("R4.3.2").split())
    assert "where the bundle's app was installed before, flatpak has updated it by the time the remote is there to see" in req
    assert "The remote alone is taken out again" in req and "the update is recorded like any other" in req
    assert f'"{REMOTE_OUT.replace("flathub", "<remote>").replace(ELSEWHERE, "<address>")}"' in req
    assert "Where the remote couldn't be taken out, or flatpak couldn't list the remotes afterward, the notice says that in its place" in req


# ---------------------------------------------------------------- a bundle that brings the real Flathub (R4.3.2, R16.3.4; B1-1's follow-on)
# How it slipped past: B1-1's cases gave a bundle's remote every name and one address, somewhere
# else's. None gave it the one repository AppKata adds itself: a bundle whose runtime is Flathub's
# was refused like a bundle that takes Flathub's name, for a user who has no Flathub yet, and the
# error named Flathub's own address as the remote "of its own". The class is a refusal read from
# the name where the address was what told the two apart (R16.1.2): the table below gives each
# remote a bundle can bring by both, with what the user has, and says which is asked about.
FLATHUBS = "https://dl.flathub.org/repo/"
ADD_FLATHUB = ["remote-add", "--user", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"]
BROUGHT_FLATHUB = f"This Flatpak bundle set up a remote of its own on this computer, {{}} ({FLATHUBS})"
WITH_ITS_RUNTIME = dict(prints=f"Installing {RUNTIME}\nInstalling {HELLO}\n", installs=[RUNTIME, HELLO])


def _ran(state, command):
    return [call[:-1] for call in state()["calls"] if call[0] == command]


@linux_only
@pytest.mark.parametrize("name, runtime_from", [("flathub", "flathub"), ("flathub", "aktest"), ("mirror", "mirror")],
                         ids=["under Flathub's name, the runtime from it", "under Flathub's name, the runtime from a remote the user has",
                              "under another name"])
def test_a_flatpak_bundle_that_brings_the_real_flathub_asks_to_add_it_and_is_installed_again_once(env, server, flatpak_stub, name, runtime_from):
    # R4.3.2, R16.3.4 (the owner's decision of 2026-12-23, B): the remote is Flathub by its address and the user has no Flathub.
    # It is taken out like any other, with what came from it, and nothing is recorded; then "Add Flathub?" is asked
    # (install.NeedsFlathub, whose words are the refusal an answer of no ends with). On Yes, Flathub is added AppKata's own
    # way and the bundle installed again: flatpak finds the repository among the user's remotes, and sets none up.
    import reqdocs
    will, state = flatpak_stub
    will(**WITH_ITS_RUNTIME, brings={name: [FLATHUBS, ""]}, origins={RUNTIME: runtime_from})
    a = _bundle(server)
    with pytest.raises(install.NeedsFlathub) as asked:
        install.install(env, APP, a, "flatpak", [a])
    refusal = BROUGHT_FLATHUB.format(name) + TAKEN_OUT
    assert str(asked.value) == asked.value.refusal == refusal and isinstance(asked.value, install.InstallError)
    assert list(state()["remotes"]) == ["aktest", "hello-origin"] and state()["installed"] == ([RUNTIME] if runtime_from == "aktest" else [])
    assert env.one("SELECT * FROM installs") is None and _ran(state, "remote-add") == [] and len(_ran(state, "install")) == 1
    assert _downloads() == []           # as after any refusal: an answer of no does nothing more, and what is there is what it says
    # Yes: the bundle is downloaded and checked again, as at any install
    rec = install.install(env, {**APP, "addFlathub": True}, a, "flatpak", [a])
    assert rec["flatpak"] == "org.appkata.Hello" and "note" not in rec and _downloads() == []
    calls = [call[:-1] for call in state()["calls"]]
    assert calls.count(ADD_FLATHUB) == 1 and len(_ran(state, "install")) == 2
    assert calls.index(ADD_FLATHUB) < len(calls) - 1 - calls[::-1].index(_ran(state, "install")[-1])         # added before the bundle is installed again
    assert state()["remotes"] == {"aktest": ["file:///tmp/fprepo", "no-gpg-verify"], "hello-origin": ["", "no-enumerate,no-gpg-verify"],
                                  "flathub": [FLATHUBS, ""]}
    assert sorted(set(state()["installed"])) == sorted([RUNTIME, HELLO]) and _ran(state, "remote-delete") == [["remote-delete", "--user", "--force", name]]
    row = env.one("SELECT version, kind, record FROM installs WHERE url=?", (APP["url"],))
    assert (row["version"], row["kind"], json.loads(row["record"])["flatpak"]) == ("1.2.0", "flatpak", "org.appkata.Hello")
    r4, r16 = " ".join(reqdocs.item("R4.3.2").split()), " ".join(reqdocs.item("R16.3.4").split())
    assert ("One remote a bundle sets up is asked about: Flathub's. Where the remote fetches from Flathub's own repository (R16.1.2) and the "
            "user has no remote named `flathub`, AppKata takes it out as above, with everything installed from it, and asks \"Add Flathub?\" "
            "(R16.3.4). On **Add Flathub** it adds Flathub as it does there and installs the bundle again, once: a remote that is there "
            "after that install is refused as above, and nothing more is asked. On any other answer the install ends with the error "
            "above, which names the remote.") in r4
    assert "Nor is anything asked for an app AppKata had installed before: an update flatpak made is kept, as below" in r4
    assert ("The same question is asked for a release's Flatpak bundle that gets its runtime from Flathub, where the user has no remote "
            "named `flathub` (R4.3.2): on **Add Flathub**, AppKata runs the command of step 1 and installs the bundle again.") in r16


FLATHUB_STAYS_OUT = {
    # what the user has, what the bundle brings, and with which answer → the refusal, and the remotes there after it
    "the name flathub is taken by another repository": (
        dict(**WITH_ITS_RUNTIME, brings={"flathub-1": [FLATHUBS, ""]}), {"flathub": [ELSEWHERE, ""]}, False,
        BROUGHT_FLATHUB.format("flathub-1") + TAKEN_OUT, ["aktest", "flathub", "hello-origin"]),
    "Flathub and another repository": (
        dict(**WITH_ITS_RUNTIME, brings={"flathub": [FLATHUBS, ""], "vendor": [ELSEWHERE, ""]}), {}, False,
        "This Flatpak bundle set up a remote of its own on this computer, flathub (https://dl.flathub.org/repo/), "
        "vendor (https://elsewhere.example/repo/)" + TAKEN_OUT, ["aktest", "hello-origin"]),
    "Flathub's name at another address": (
        dict(**WITH_ITS_RUNTIME, brings={"flathub": ["https://dl.flathub.org.elsewhere.example/repo/", ""]}), {}, False,
        "This Flatpak bundle set up a remote of its own on this computer, flathub (https://dl.flathub.org.elsewhere.example/repo/)" + TAKEN_OUT,
        ["aktest", "hello-origin"]),
    "Flathub, which can't be taken out again": (
        dict(**WITH_ITS_RUNTIME, brings={"flathub": [FLATHUBS, ""]}, stuck=["flathub"]), {}, False,
        BROUGHT_FLATHUB.format("flathub") + ", and not all of it could be taken out again: flathub is still there. The app was not installed",
        ["aktest", "flathub", "hello-origin"]),
    # after the Yes the question was asked once: a remote the bundle sets up all the same is refused like any other, Flathub's address or not
    "after Add Flathub, Flathub's repository once more under another name": (
        dict(**WITH_ITS_RUNTIME, brings={"flathub-1": ["https://dl.flathub.org/repo", ""]}), {}, True,
        "This Flatpak bundle set up a remote of its own on this computer, flathub-1 (https://dl.flathub.org/repo)" + TAKEN_OUT,
        ["aktest", "flathub", "hello-origin"]),
    "after Add Flathub, another repository": (
        dict(**WITH_ITS_RUNTIME, brings={"vendor": [ELSEWHERE, ""]}), {}, True, BROUGHT.format("vendor") + TAKEN_OUT,
        ["aktest", "flathub", "hello-origin"]),
}


@linux_only
@pytest.mark.parametrize("case", list(FLATHUB_STAYS_OUT))
def test_a_flatpak_bundle_is_refused_as_before_where_adding_flathub_isnt_what_it_takes(env, server, flatpak_stub, case):
    """Every other remote a bundle brings is refused as it was, with nothing asked: the name
    `flathub` taken by another repository (adding Flathub adds nothing then), Flathub among others,
    Flathub's name at another address, one that can't be taken out; and, once Flathub was added
    for the bundle, whatever it sets up all the same."""
    will, state = flatpak_stub
    told, has, answered_yes, says, remotes = FLATHUB_STAYS_OUT[case]
    will(**told, has=has)
    a = _bundle(server)
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "addFlathub": answered_yes}, a, "flatpak", [a])
    assert str(e.value) == says and type(e.value) is install.InstallError          # and no question
    assert sorted(state()["remotes"]) == sorted(remotes) and env.one("SELECT * FROM installs") is None and _downloads() == []
    assert len(_ran(state, "install")) == 1 and _ran(state, "remote-add") == ([ADD_FLATHUB] if answered_yes else [])
    if answered_yes:                                            # the Flathub that was added is Flathub, and stays
        assert state()["remotes"]["flathub"] == [FLATHUBS, ""]


@linux_only
def test_an_update_through_a_bundle_that_brings_flathub_is_kept_as_any_other_and_asks_nothing(env, server, flatpak_stub):
    # P1-3's road keeps its behavior: the app was installed before, flatpak has updated it, and the remote alone is taken out
    will, state = flatpak_stub
    will(**WITH_ITS_RUNTIME)
    first = _bundle(server)
    install.install(env, {**APP, "installVersion": "1.0"}, first, "flatpak", [first])
    will(prints=f"Updating {HELLO}\n", installed=[RUNTIME, HELLO], brings={"flathub": [FLATHUBS, ""]})
    newer = _bundle(server, "Hello-2.0-x86_64.flatpak")
    rec = install.install(env, {**APP, "installVersion": "2.0"}, newer, "flatpak", [newer])
    assert rec["note"] == BROUGHT_FLATHUB.format("flathub") + ". The remote was taken out again. " + KEPT
    assert list(state()["remotes"]) == ["aktest", "hello-origin"] and _ran(state, "remote-add") == []
    assert env.one("SELECT version FROM installs WHERE url=?", (APP["url"],))["version"] == "2.0" and _downloads() == []


UNREACHABLE = "error: Unable to connect to dl.flathub.org"
NO_RUNTIME = "error: The application org.appkata.Hello/x86_64/stable requires the runtime org.appkata.Platform/x86_64/1 which was not found"
NOT_NAMED = "flatpak didn't say which app it installed, so it can't be tracked"
FLATHUB_NOT_ASKED = {
    # whether AppKata had installed the app, and what flatpak does with the bundle that brings Flathub → the error, and what flatpak has after it
    "a first install that flatpak fails": (
        False, dict(prints="", exit=1, errors=NO_RUNTIME + "\n", brings={"flathub": [FLATHUBS, ""]}),
        NO_RUNTIME + ". " + BROUGHT_FLATHUB.format("flathub") + TAKEN_OUT, [], ["aktest"]),
    "a first install whose app flatpak doesn't name": (
        False, dict(prints="", installs=[HELLO], brings={"flathub": [FLATHUBS, ""]}),
        NOT_NAMED + ". " + BROUGHT_FLATHUB.format("flathub") + TAKEN_OUT, [HELLO], ["aktest", "hello-origin"]),
    "an update that flatpak fails, as the finding has it": (
        True, dict(prints="", exit=1, errors=UNREACHABLE + "\n", installed=[RUNTIME, HELLO], brings={"flathub": [FLATHUBS, ""]}),
        UNREACHABLE + ". " + BROUGHT_FLATHUB.format("flathub") + TAKEN_OUT, [RUNTIME, HELLO], ["aktest", "hello-origin"]),
    "an update of an app flatpak no longer has": (
        True, dict(**WITH_ITS_RUNTIME, brings={"flathub": [FLATHUBS, ""]}, origins={RUNTIME: "flathub"}),
        BROUGHT_FLATHUB.format("flathub") + TAKEN_OUT, [], ["aktest", "hello-origin"]),
}


@linux_only
@pytest.mark.parametrize("case", list(FLATHUB_NOT_ASKED))
def test_add_flathub_is_asked_only_where_flatpak_installed_a_bundle_appkata_had_not_installed_before(env, server, flatpak_stub, case):
    # R4.3.2 (read 3 of #815, R3-1): the question was asked whatever flatpak's install had said. An update that failed
    # ("Unable to connect") was asked "Add Flathub?", against "An update isn't asked either", and so was a first install
    # that failed, whose own error then came only after the Yes, from the install made again. How it slipped past: the
    # table above gives every remote a bundle can bring with an install that works; the update's case is one flatpak
    # makes. The class is a question asked from one fact (the remote) where the answer can't change the outcome: here
    # each way an install that brings Flathub can end without the app newly installed says its error at once, flatpak's
    # own first, and asks nothing.
    import reqdocs
    will, state = flatpak_stub
    had_it, told, says, refs, remotes = FLATHUB_NOT_ASKED[case]
    if had_it:
        will(**WITH_ITS_RUNTIME)
        first = _bundle(server)
        install.install(env, {**APP, "installVersion": "1.0"}, first, "flatpak", [first])
    will(**told)
    a = _bundle(server, "Hello-2.0-x86_64.flatpak")
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "installVersion": "2.0"}, a, "flatpak", [a])
    assert type(e.value) is install.InstallError and str(e.value) == says          # an error at once, and no question
    assert sorted(state()["installed"]) == sorted(refs) and list(state()["remotes"]) == remotes and _ran(state, "remote-add") == []
    assert len(_ran(state, "install")) == 1 and _downloads() == []
    row = env.one("SELECT version FROM installs WHERE url=?", (APP["url"],))
    assert (row["version"] if row else None) == ("1.0" if had_it else None)         # what AppKata holds is what it held
    req = " ".join(reqdocs.item("R4.3.2").split())
    assert "Where flatpak's install failed as well, the error gives flatpak's own error first." in req
    assert ("Nothing is asked where the name `flathub` is another repository's, where the bundle set up another remote besides Flathub's, "
            "where the remote couldn't be taken out again, or where flatpak didn't install the bundle: each is refused as above. Nor is "
            "anything asked for an app AppKata had installed before: an update flatpak made is kept, as below, and any other end is "
            "refused as above.") in req


@linux_only
def test_a_flathub_that_cant_be_added_for_a_bundle_is_an_install_error_and_nothing_is_installed(env, server, flatpak_stub):
    will, state = flatpak_stub
    will(**WITH_ITS_RUNTIME, brings={"flathub": [FLATHUBS, ""]}, broken=["remote-add"])
    a = _bundle(server)
    with pytest.raises(install.InstallError) as e:
        install.install(env, {**APP, "addFlathub": True}, a, "flatpak", [a])
    assert str(e.value) == ("couldn't add Flathub: error: Can't load uri https://dl.flathub.org/repo/flathub.flatpakrepo: "
                            "Could not connect: Network is unreachable") and type(e.value) is install.InstallError
    assert _ran(state, "install") == [] and list(state()["remotes"]) == ["aktest"] and env.one("SELECT * FROM installs") is None


@linux_only
def test_a_flatpak_bundle_isnt_installed_where_flatpak_cant_list_the_remotes(env, server, flatpak_stub):
    # what the bundle would add couldn't be told afterward, so nothing is installed (B1-1)
    will, state = flatpak_stub
    will(f"Installing {HELLO}\n", [HELLO], broken=["remotes"])
    a = _bundle(server)
    with pytest.raises(install.InstallError, match="^flatpak couldn't list your remotes and apps"):
        install.install(env, APP, a, "flatpak", [a])
    assert not any(c[0] == "install" for c in state()["calls"]) and state()["installed"] == []
    assert env.one("SELECT * FROM installs") is None and _downloads() == []


# PR #970's review, P1-9 and P1-15. A Quit's stop past the download (at Verifying) kept the whole file "to be resumed",
# and so did an install that asks first, "for Install again": download() resumes only a `.part` with its validator, so
# the next install downloaded the whole file again, and until one succeeded the file, of any size, stayed in the
# downloads folder. How it slipped past: #914's test of the stop stands install.install in with a double, and the
# test of the kept partial file calls download() alone, so nothing saw what install() leaves. The class is a file kept
# for a reader that doesn't exist, so install() itself is ended here at each point with the real download, and what
# is left must be what the next download reads: a `.part` with its validator, or nothing.
@linux_only
@pytest.mark.parametrize("ended", ["a Quit's stop inside the download", "a Quit's stop past the download", "asked first, past the download"])
def test_an_install_that_ends_before_it_installs_keeps_only_a_download_the_next_one_resumes(env, server, monkeypatch, ended):
    from appkata_core.pkgbackend import NeedsConfirmation
    a = _appimage(server, data=b"\x7fELF" + b"x" * 300_000)
    at = []

    def cancel():
        if ended == "a Quit's stop inside the download" or (ended == "a Quit's stop past the download" and at):
            raise install.Stopped()
        return False
    if ended == "asked first, past the download":
        monkeypatch.setattr(install, "expected_sha256", lambda *asked: (_ for _ in ()).throw(NeedsConfirmation(["removes: other"], None)))
    with pytest.raises(install.Stopped if "stop" in ended else NeedsConfirmation):
        install.install(env, APP, a, "appimage", [a], cancel=cancel, phase=at.append)
    left = [os.path.basename(f) for f in _downloads()]
    if ended == "a Quit's stop inside the download":
        assert at == [] and left and all(name.startswith("t.AppImage.part") for name in left), left     # kept, and resumed (R4.8.2)
    else:
        assert left == [], left                                 # a whole file no download reads: not kept
    assert env.one("SELECT 1 FROM installs WHERE url=?", (APP["url"],)) is None
    r1 = " ".join(reqdocs.item("R1.7.3").split())
    assert ("One that was downloading, or past its download and not yet in its Installing phase, was stopped there and doesn't go "
            "on: a partial download is kept (R4.8.2), and one that was whole is downloaded again.") in r1
    assert ("A complete file that isn't installed (its checksum or its install failed, a quit stopped the install after it, or the "
            "install asked first) is deleted: only a partial download is resumed.") in " ".join(reqdocs.item("R4.8.2").split())


def _appimage(server, name="t.AppImage", data=b"\x7fELF"):
    root, base = server
    (root / name).write_bytes(data)
    return Asset(name, f"{base}/{name}")


@pytest.fixture
def debian_path(tmp_path, monkeypatch):
    """A PATH as Ubuntu, Debian and Mint make it at login: the command links folder (~/bin) first,
    then the system's. Returns that folder."""
    cmd = tmp_path / "home-bin"
    cmd.mkdir()
    monkeypatch.setenv("PATH", f"{cmd}:{os.environ['PATH']}")
    return cmd


@linux_only
@pytest.mark.parametrize("name", ["python3", "Readlink", "mktemp", "bwrap", "sudo", "git", "SSH", "ls", "My Own Tool"])
def test_an_app_named_after_a_command_is_installed_without_a_command_link(env, server, tmp_path, debian_path, monkeypatch, name):
    # CR1.5-31 (High), the owner's decision: an app's command link is named after the app, the
    # publisher picks the name, and the link goes where the PATH looks first. An app named python3,
    # readlink or mktemp then answered every sandbox launcher's own calls, outside any sandbox, and
    # one named sudo, ssh or git answered the user's terminal; `_link` checked the name against
    # nothing. No link is made for a name that is already a command here or is reserved: the app is
    # installed, with its app-menu entry, and its record says why it has no command.
    own = tmp_path / "opt"
    own.mkdir()
    (own / "my-own-tool").write_text("#!/bin/sh\necho mine\n")
    (own / "my-own-tool").chmod(0o755)
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{own}")
    slug = install.slug(name)
    rec = install.install(env, {**APP, "name": name}, _appimage(server), "appimage", [_appimage(server)],
                          portable=install.Portable(folder=str(tmp_path / "apps"), command_dir=str(debian_path)))
    assert not os.path.lexists(debian_path / slug) and os.listdir(debian_path) == []
    assert all(os.path.dirname(l) != str(debian_path) for l in rec["links"])
    assert slug in rec["commandRefused"] and rec["options"]["commandLink"] is True         # the option stays as chosen
    assert ("kept for the system's own command" in rec["commandRefused"]) is (slug in install.RESERVED_COMMANDS)
    if slug not in install.RESERVED_COMMANDS:
        assert rec["commandRefused"] == f"{slug} is already a command on this computer ({shutil.which(slug)})"
    assert os.path.exists(tmp_path / "xdg" / "applications" / f"appkata-{slug}.desktop") and os.access(rec["exec"], os.X_OK)
    assert json.loads(env.one("SELECT record FROM installs")["record"])["commandRefused"] == rec["commandRefused"]
    install.uninstall(env, APP["url"])
    assert not (tmp_path / "apps" / slug).exists()


def test_no_command_link_is_ever_named_after_a_command_a_launcher_or_appkata_runs():
    # The reserved names hold whatever this computer has installed: a launcher's own commands
    # (sandbox.HOST_COMMANDS, which tests/test_sandbox_adversarial.py holds to the launcher's text),
    # and a name that is no command today may be one tomorrow, with the link then ahead of it.
    from appkata_core import sandbox
    assert set(sandbox.HOST_COMMANDS) <= install.RESERVED_COMMANDS
    assert {"python3", "bwrap", "xdg-dbus-proxy", "readlink", "mktemp", "sudo", "ssh", "git", "gpg", "pkexec", "sh"} <= install.RESERVED_COMMANDS
    for name in sorted(install.RESERVED_COMMANDS):
        why = install.command_link_refusal(name, "/nonexistent/bin/" + name)
        assert why == f"{name} is a name kept for the system's own command", name


# The programs AppKata's code runs by name only on another platform, which no Linux install reaches
_OTHER_PLATFORMS = {"open": "macOS", "icacls": "Windows", "notepad.exe": "Windows", "powershell.exe": "Windows"}


def _run_by_name(src=None):
    """Every program AppKata's own code (`src`, src/ by default) runs by name: {name: ["file:line",
    ...]}. A name is the first word of a list given first to any call (subprocess's, applog.run, a
    helper such as autoupdate._out that runs what it is given), or what `which("name")` looks for.
    Given to what runs a program (subprocess's calls, or a function of AppKata's that gives its
    first parameter to one), the list may also be built first and given by name (`cmd =
    [...]`, then `Popen(cmd)`, in the same function or at the module's top), chosen by a
    conditional (both its lists), added to (`["git"] + args`), started with a starred list
    (`[*BASE, x]`), grown with `+=` from an empty one, held on an attribute (`self.cmd`), given by
    keyword (`args=[...]`), or be a string (`run("tool -x")`): #689's review, P2-4, the form gio came
    in by, and P3-3. A program os runs (`os.execvp("tool", ...)`, `os.spawnlp(mode, "tool", ...)`,
    `os.system("tool ...")`) or asyncio does (`create_subprocess_exec("tool", ...)`) is one too. A
    wrapper that puts its own program before its caller's words (flatpak.run: ["flatpak", *args])
    gives that program, and its callers' first words are that program's, not programs."""
    import ast
    src = src or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
    trees = {}
    for d, _, names in os.walk(src):
        for n in sorted(names):
            if n.endswith(".py"):
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    trees[os.path.join(d, n)] = ast.parse(f.read())

    def first(node):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and isinstance(node.elts[0], ast.Constant) \
                and isinstance(node.elts[0].value, str):
            return node.elts[0].value
        return None

    def held(node):
        """The name a value is held by: `cmd`, or `self.cmd` for an attribute."""
        if isinstance(node, ast.Name):
            return node.id
        return f"{node.value.id}.{node.attr}" if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) else None

    def empty(node):
        return isinstance(node, (ast.List, ast.Tuple)) and not node.elts

    def first_word(text):
        """A command line's first word, as a shell splits it."""
        try:
            return shlex.split(text)[:1]
        except ValueError:
            return []

    def firsts(node, assigned, seen=()):
        """The first words of every list `node` can be: a list (or the first words of the starred
        list it starts with), either list of a conditional, the left of a `+` (its right where the
        left is empty), a string's first word, or the lists a name or an attribute is assigned,
        with what `+=` adds to one assigned an empty list."""
        if isinstance(node, ast.IfExp):
            return firsts(node.body, assigned, seen) + firsts(node.orelse, assigned, seen)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return firsts(node.right if empty(node.left) else node.left, assigned, seen)
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and isinstance(node.elts[0], ast.Starred):
            return firsts(node.elts[0].value, assigned, seen)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return first_word(node.value)
        if (key := held(node)) and key not in seen:
            values = assigned.get(key, [])
            grown = assigned.get(key + " +=", []) if any(empty(v) for v in values) else []
            return [w for v in values + grown for w in firsts(v, assigned, seen + (key,))]
        return [w] if (w := first(node)) else []

    def assignments(scope, nodes=None):
        """{name: [the values assigned to it]} in a function (or a module's own statements), with
        what `+=` adds to a name under "<name> +="."""
        out = {}
        for n in nodes if nodes is not None else (ast.walk(scope) if not isinstance(scope, ast.Module) else scope.body):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) and n.value else []
            for t in targets:
                if key := held(t):
                    out.setdefault(key, []).append(n.value)
            if isinstance(n, ast.AugAssign) and isinstance(n.op, ast.Add) and (key := held(n.target)):
                out.setdefault(key + " +=", []).append(n.value)
        return out

    def calls(node, assigned):
        """(call, what its function assigns, and its module) for every call under `node`, in its
        innermost function."""
        for child in ast.iter_child_nodes(node):
            inner = {**assigned, **assignments(child)} if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else assigned
            if isinstance(child, ast.Call):
                yield child, inner
            yield from calls(child, inner)

    def callee(call, module):
        f = call.func
        if isinstance(f, ast.Name):
            return module, f.id
        return (f.value.id, f.attr) if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None

    def given(call, keyword):
        """What a call gives a runner: its first argument, else the keyword its runner takes it by."""
        return call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == keyword), None)

    module = lambda p: os.path.splitext(os.path.basename(p))[0]       # noqa: E731
    # what runs a list of words, by the keyword it takes it by; and os's and asyncio's, by where the
    # program is among the arguments
    runners = {("subprocess", f): "args" for f in ("run", "Popen", "call", "check_call", "check_output")}
    by_program = {**{("os", f): 0 for f in ("execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
                                            "posix_spawn", "posix_spawnp", "system", "popen")},
                  **{("os", f): 1 for f in ("spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe")},
                  ("asyncio", "create_subprocess_exec"): 0, ("asyncio", "create_subprocess_shell"): 0}
    while True:                                 # and AppKata's own functions that run what they are given
        more = {}
        for p, tree in trees.items():
            for fn in ast.walk(tree):
                param = [a.arg for a in fn.args.args if a.arg not in ("self", "cls")][:1] \
                    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) else []
                if param and (module(p), fn.name) not in runners and any(
                        isinstance(c, ast.Call) and callee(c, module(p)) in runners
                        and isinstance(g := given(c, runners[callee(c, module(p))]), ast.Name) and g.id == param[0]
                        for c in ast.walk(fn)):
                    more[(module(p), fn.name)] = param[0]
        if not more:
            break
        runners |= more
    wrappers = set()
    for p, tree in trees.items():
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef):
                params = {a.arg for a in fn.args.args + fn.args.kwonlyargs} | ({fn.args.vararg.arg} if fn.args.vararg else set())
                for c in ast.walk(fn):
                    if isinstance(c, ast.Call) and c.args and first(c.args[0]) and any(
                            isinstance(e, ast.Starred) and isinstance(e.value, ast.Name) and e.value.id in params for e in c.args[0].elts):
                        wrappers.add((module(p), fn.name))
    found = {}
    for p, tree in trees.items():
        # a module's own names, and what its code holds on an attribute anywhere in it
        top = {**assignments(tree), **{k: v for k, v in assignments(tree, list(ast.walk(tree))).items() if "." in k}}
        for c, assigned in calls(tree, top):
            who = callee(c, module(p))
            if who in wrappers:
                continue
            if who in by_program:
                at = by_program[who]
                arg = c.args[at] if len(c.args) > at else None
                words = [w for v in ([arg] if not isinstance(arg, ast.Name) else assigned.get(arg.id, []))
                         if isinstance(v, ast.Constant) and isinstance(v.value, str) for w in first_word(v.value)]
            elif (lst := given(c, runners[who]) if who in runners else c.args[0] if c.args else None) is None:
                continue
            else:
                words = [first(lst)] if first(lst) else firsts(lst, assigned) if who in runners else []
                if not words and (who or ("", ""))[1] == "which" and isinstance(lst, ast.Constant):
                    words = [lst.value]
            for name in words:
                if isinstance(name, str) and re.fullmatch(r"[a-z0-9]([a-z0-9._+-]*[a-z0-9])?", name):     # a program's name
                    found.setdefault(name, []).append(f"{os.path.relpath(p, src)}:{c.lineno}")
    return found


# The forms a program's list takes on its way to what runs it (#689's review, P2-4), and what the
# harness must find in them: {the source, the names it runs}
_RUN_FORMS = ("""
import subprocess


def built_first(path):
    cmd = ["built-first", path]
    subprocess.Popen(cmd, start_new_session=True)


def chosen(apt):
    subprocess.run(["chosen-by-apt", "-L"] if apt else ["chosen-by-rpm", "-ql"], check=True)


def chosen_then_run(apt, args):
    cmd = ("chosen-a", "x") if apt else ["chosen-b"] + args
    return _out(cmd)


def _out(words):
    return subprocess.check_output(words, text=True)


def added(args):
    _out(["added-to"] + args)


def not_run(path):
    words = ["not-a-program", path]
    print(words)
    return ", ".join(words)
""", {"built-first", "chosen-by-apt", "chosen-by-rpm", "chosen-a", "chosen-b", "added-to"})

# More of them (#689's review, P3-3): a module's own list, a list given by keyword, a starred list
# first, a list grown with += from an empty one, a list held on self, and the os and asyncio calls
# that run a program; a program run by its path, and a word added after a program's, are not
# programs run by name
_RUN_FORMS_MORE = ("""
import asyncio
import os
import subprocess

MODULE_LEVEL = ["module-level", "-x"]
BASE = ["starred-first", "-q"]


def module_constant():
    subprocess.run(MODULE_LEVEL, check=True)


def by_keyword(path):
    subprocess.run(args=["by-keyword", path], check=True)


def starred(path):
    subprocess.run([*BASE, path], check=True)


def grown(args):
    cmd = []
    cmd += ["grown-from-empty"]
    subprocess.run(cmd + args, check=True)


def grown_after_a_program():
    cmd = ["grown-after"]
    cmd += ["not-a-program-either"]
    subprocess.run(cmd, check=True)


class Held:
    def __init__(self):
        self.cmd = ["held-on-self", "--flag"]

    def go(self):
        return subprocess.check_output(self.cmd, text=True)


def replaced(args):
    os.execvp("exec-p", ["exec-p", *args])


def replaced_by_path(args):
    os.execv("/usr/bin/exec-by-path", ["exec-by-path", *args])


def spawned(args):
    return os.spawnlp(os.P_WAIT, "spawned", "spawned", *args)


async def asynchronous(args):
    return await asyncio.create_subprocess_exec("async-exec", *args)


def through_a_shell():
    os.system("shell-word --flag")
""", {"module-level", "by-keyword", "starred-first", "grown-from-empty", "grown-after", "held-on-self", "exec-p",
      "spawned", "async-exec", "shell-word"})


def test_the_harness_finds_a_program_however_its_list_reaches_what_runs_it(tmp_path):
    # #689's review, P2-4: _run_by_name took a list only where it was given straight to a call (or a
    # which("name")), so a list built first and run after, as _launch_package's gio, or chosen by a
    # conditional, as _package_entries' dpkg-query or rpm, got past it; gio was found only through
    # the which() beside it. A list given by name, chosen or added to counts where what it is given
    # to runs a program (subprocess's, or a function of AppKata's such as _out here that gives it to
    # one), and not where it is printed or joined. P3-3: nor did it follow a module's own list into
    # its functions, a list given by keyword, a starred list first, a list grown with +=, one held
    # on self, or a program run by os's exec, spawn or system calls or asyncio's.
    (tmp_path / "forms.py").write_text(_RUN_FORMS[0])
    assert set(_run_by_name(str(tmp_path))) == _RUN_FORMS[1]
    (tmp_path / "forms.py").write_text(_RUN_FORMS_MORE[0])
    assert set(_run_by_name(str(tmp_path))) == _RUN_FORMS_MORE[1]
    import inspect

    def where(fn, text):                        # the line of `fn` holding `text`, as the harness names it
        lines, start = inspect.getsourcelines(fn)
        return f"{os.path.join('appkata_core', 'install.py')}:{start + next(i for i, line in enumerate(lines) if text in line)}"
    found = _run_by_name()
    assert where(install._package_entries, "subprocess.run(cmd") in set(found["dpkg-query"]) & set(found["rpm"])
    assert where(install._launch_package, "subprocess.Popen(cmd") in set(found["gio"]) & set(found["gtk-launch"])


def test_every_program_appkata_runs_by_name_is_a_name_no_command_link_takes():
    # #689's review, P1-2: R4.3.1.3 keeps "the commands AppKata and its sandbox launchers run by name"
    # from ever becoming a command link, whatever this computer has installed, and the list held a
    # launcher's (sandbox.HOST_COMMANDS, held to the launcher's text) and a hand-written few. Open on
    # a system package began running gio and gtk-launch by name (#319) and neither was added, nor were
    # gsettings and apt-mark, which AppKata ran by name before: on a computer without gio and
    # gtk-launch an app named gtk-launch got ~/bin/gtk-launch, first on the PATH, and Open on any
    # package ran it. Every program AppKata's code runs by name is collected from the code itself,
    # so one added later is reserved with it or this fails.
    found = _run_by_name()
    assert {"gio", "gtk-launch", "gsettings", "apt-mark", "flatpak", "git", "dpkg-query", "pkexec"} <= set(found), sorted(found)
    assert set(_OTHER_PLATFORMS) <= set(found), sorted(set(_OTHER_PLATFORMS) - set(found))      # none listed for nothing
    unreserved = {n: where for n, where in found.items() if n not in install.RESERVED_COMMANDS and n not in _OTHER_PLATFORMS}
    assert unreserved == {}, unreserved


def _appkata_start(env, tmp_path, monkeypatch, app, portable, sandbox_here=False, grants=None):
    """AppKata's start as the backend makes it -- the pass its constructor starts on a thread
    (`Backend._heal_launchers_at_startup`) -- on the test's database, for the installed `app` with
    the options `portable` and the grant set `grants` (None: it can't be sandboxed). This machine's
    sandbox is never asked: here it works when `sandbox_here`, and bwrap is missing otherwise.
    Returns a function that runs the pass and gives the app's stored record; its `backend` is the
    Backend."""
    pytest.importorskip("PySide6")                              # the backend is Qt's
    from appkata_core import sandbox
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(sandbox, "have_tools", lambda: sandbox_here)
    monkeypatch.setattr(sandbox, "userns_works", lambda refresh=False: sandbox_here)
    monkeypatch.setattr(sandbox, "nested_userns_works", lambda refresh=False: True)
    monkeypatch.setattr(sandbox, "support_status", lambda: {"status": "ok" if sandbox_here else "unsupported"})
    from appkata.backend import Backend
    be = Backend(db_path=env.path, heal=False)
    be._timer.stop()
    be._app = lambda url: {**app, "installed": app.get("installVersion") or app["version"]} if url == app["url"] else None
    be._app_options = lambda url, choice=None: portable
    be._resolved_sandbox = lambda url, kind=None, is_cli=None: (
        {"source": "user", "grants": grants, "template": "test"} if grants is not None and url == app["url"] else None)

    def start():
        be._heal_launchers_at_startup()
        return json.loads(env.one("SELECT record FROM installs WHERE url=?", (app["url"],))["record"])
    start.backend = be
    return start


@linux_only
def test_an_apps_own_command_link_is_replaced_and_one_that_becomes_a_command_goes_at_the_next_update(env, server, tmp_path, debian_path, monkeypatch):
    # The other side of the name check: the link AppKata made for this app is on the PATH too, and
    # an update must not take it for someone else's command. And a name that becomes a command
    # later (the system installs a `demo-tool`) loses its link at the next update, since the link
    # would be ahead of it, and gets it back at the one after once the name is free (AppKata's
    # start does both too: the test below).
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(debian_path))
    for v in ("1.0", "1.1"):
        a = _appimage(server, f"Tool-{v}-x86_64.AppImage", v.encode())
        rec = install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=p)
        assert "commandRefused" not in rec and open(debian_path / "demo-tool", "rb").read() == v.encode()
    # a link of AppKata's own that no record names (a reinstall after a lost record) is still its own
    env.x("DELETE FROM installs")
    rec = install.install(env, {**APP, "installVersion": "1.1"}, a, "appimage", [a], portable=p)
    assert "commandRefused" not in rec and str(debian_path / "demo-tool") in rec["links"]
    system = tmp_path / "usr-bin"
    system.mkdir()
    (system / "demo-tool").write_text("#!/bin/sh\n")
    (system / "demo-tool").chmod(0o755)
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{system}")
    a = _appimage(server, "Tool-1.2-x86_64.AppImage", b"1.2")
    rec = install.install(env, {**APP, "installVersion": "1.2"}, a, "appimage", [a], portable=p)
    assert rec["commandRefused"] == f"demo-tool is already a command on this computer ({system / 'demo-tool'})"
    assert not os.path.lexists(debian_path / "demo-tool")
    (system / "demo-tool").unlink()
    a = _appimage(server, "Tool-1.3-x86_64.AppImage", b"1.3")
    rec = install.install(env, {**APP, "installVersion": "1.3"}, a, "appimage", [a], portable=p)    # the option stood
    assert "commandRefused" not in rec and open(debian_path / "demo-tool", "rb").read() == b"1.3"


_STARTS = {"the sandbox unsupported here": (False, None), "the app's sandbox Off": (True, "off"),
           "the app sandboxed, its launcher today's": (True, "standard")}


@linux_only
@pytest.mark.parametrize("start", list(_STARTS))
def test_appkatas_start_makes_a_command_link_once_its_name_is_free_and_removes_one_whose_name_became_a_command(env, server, tmp_path, debian_path, monkeypatch, start):
    # #689's review, P1-1: R4.3.1.3 says a command link refused while its name was a command "is
    # made at a later update or start of AppKata once the name is free, and a link whose name has
    # since become a command is removed then". The start's only pass that reached the command link
    # was the heal of a sandboxed app's launcher that isn't today's text: an app that runs Off, any
    # app where the sandbox isn't supported, and a sandboxed one whose launcher is current got their
    # link back, or lost one ahead of a newly installed command, only at their next update. The test
    # that held the sentence called rewrite_launcher by hand and called it the start. This one runs
    # the backend's own start pass, for each kind of app the heal passes over.
    from appkata_core import sandbox
    sandbox_here, template = _STARTS[start]
    grants = sandbox.resolve_template(template) if template else None
    system = tmp_path / "usr-bin"
    system.mkdir()
    (system / "demo-tool").write_text("#!/bin/sh\n")
    (system / "demo-tool").chmod(0o755)
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{system}")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(debian_path))
    start_appkata = _appkata_start(env, tmp_path, monkeypatch, APP, p, sandbox_here, grants)
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"1.0")
    rec = install.install(env, {**APP, "sandbox": grants}, a, "appimage", [a], portable=p)
    assert rec["commandRefused"] == f"demo-tool is already a command on this computer ({system / 'demo-tool'})"
    sandboxed = template not in (None, "off")
    assert bool(rec.get("launcher")) is sandboxed
    if sandboxed:                           # its launcher is the one AppKata writes today: nothing for the heal to do
        assert start_appkata.backend._heal_launchers() == []
    assert start_appkata() == rec and not os.path.lexists(debian_path / "demo-tool")       # still a command: nothing changes
    (system / "demo-tool").unlink()                                     # the system's demo-tool is uninstalled
    rec = start_appkata()
    assert "commandRefused" not in rec and str(debian_path / "demo-tool") in rec["links"]
    assert os.readlink(debian_path / "demo-tool") == rec["exec"]        # the launcher, when it is sandboxed
    made = os.lstat(debian_path / "demo-tool")
    assert start_appkata() == rec and os.lstat(debian_path / "demo-tool").st_ino == made.st_ino      # in place: left alone
    (system / "demo-tool").write_text("#!/bin/sh\n")                    # and installed again: the link is ahead of it
    (system / "demo-tool").chmod(0o755)
    rec = start_appkata()
    assert rec["commandRefused"] == f"demo-tool is already a command on this computer ({system / 'demo-tool'})"
    assert not os.path.lexists(debian_path / "demo-tool") and str(debian_path / "demo-tool") not in rec["links"]
    assert shutil.which("demo-tool") == str(system / "demo-tool")
    if sandboxed:
        assert start_appkata.backend._heal_launchers() == []
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    install.uninstall(env, APP["url"])
    assert not (tmp_path / "apps" / "demo-tool").exists()


@linux_only
@pytest.mark.parametrize("path", ["off the PATH", "on the PATH", "on the PATH, and a command of that name further on"])
@pytest.mark.parametrize("theirs", ["a link to their own program", "their own program"])
@pytest.mark.parametrize("name", ["Demo Tool", "git"])
def test_a_file_of_the_users_at_the_command_links_place_stops_the_install_whatever_the_path(env, server, tmp_path, monkeypatch, name, theirs, path):
    # CR1.5-31, R4.3.1.3: "AppKata never replaces a file there that isn't a link it made", and
    # `_link` took any symbolic link for one it made: the user's own ~/bin/demo-tool -> /opt/... was
    # replaced. Only a link that leads into the install folder is AppKata's.
    # #689's review, P1-B2: with the folder on the PATH, the user's own program there answered as a
    # command already on this computer, so the install went on without a link and said so, where
    # off the PATH the same file stopped it (and a reserved name never looked at the place). The
    # owner decided (option B) that it stops the install with the error whatever the PATH, as
    # before the name check; "already a command" is for a name something elsewhere answers to, and
    # once the place is free again that, or a reserved name, is the reason there is no link.
    slug = install.slug(name)
    cmd, program = tmp_path / "cmd", tmp_path / "opt" / "their-tool"
    cmd.mkdir()
    program.parent.mkdir()
    program.write_text("#!/bin/sh\necho theirs\n")
    program.chmod(0o755)
    if path != "off the PATH":
        monkeypatch.setenv("PATH", f"{cmd}:{os.environ['PATH']}")
    if path.endswith("further on"):
        monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{program.parent}")
        program = program.rename(program.parent / slug)
    if theirs == "a link to their own program":
        (cmd / slug).symlink_to(program)
    else:
        shutil.copy(program, cmd / slug)
    mine = os.readlink(cmd / slug) if theirs.startswith("a link") else (cmd / slug).read_text()
    a = _appimage(server)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    before = _left(tmp_path, env)
    with pytest.raises(install.InstallError, match=re.escape(f"{cmd / slug} is in the way: not one of this app's links (move it aside)")):
        install.install(env, {**APP, "name": name}, a, "appimage", [a], portable=p)
    assert _changed(before, _left(tmp_path, env)) == {}                  # nothing of the install, nothing of theirs touched
    assert (os.readlink(cmd / slug) if theirs.startswith("a link") else (cmd / slug).read_text()) == mine
    (cmd / slug).unlink()                                               # the place is free
    rec = install.install(env, {**APP, "name": name}, a, "appimage", [a], portable=p)
    if slug in install.RESERVED_COMMANDS:
        assert rec["commandRefused"] == f"{slug} is a name kept for the system's own command"
    elif path.endswith("further on"):                                   # the name is a command elsewhere
        assert rec["commandRefused"] == f"{slug} is already a command on this computer ({program})"
    else:
        assert "commandRefused" not in rec and os.readlink(cmd / slug) == rec["exec"]
    assert os.path.lexists(cmd / slug) is ("commandRefused" not in rec)


def test_the_install_notice_says_why_no_command_was_added_and_says_it_once():
    # The owner's decision on CR1.5-31: "the app installs with its menu entry and no command, and the
    # install says why". The notice is the install's own toast; an update whose reason hasn't
    # changed doesn't repeat it.
    pytest.importorskip("PySide6")                              # the backend is Qt's; the Windows run has none
    from appkata.backend import Backend
    why = "python3 is a name kept for the system's own command"
    assert Backend._command_note(why) == " No command was added: python3 is a name kept for the system's own command."
    assert Backend._command_note(why, before=why) == "" and Backend._command_note("") == "" and Backend._command_note("", before=why) == ""
    assert Backend._command_note("x is already a command on this computer (/usr/bin/x)", before=why).startswith(" No command was added: x is")


# ---------------------------------------------------------------- an install that fails part-way (CR1.3-15)

def _left(tmp_path, db):
    """Everything an install can leave behind: every file and link under the test's folder, the
    folders in the install folder and the sandbox homes, and the installs table. The web server's
    files, the database's own and the helpers AppKata keeps for every sandboxed app are no app's."""
    out = {}
    shared = os.path.join("data", "sandboxes", ".identity")
    for d, dirs, names in os.walk(tmp_path):
        if d == str(tmp_path):
            dirs[:] = [n for n in dirs if n != "www"]
        for n in dirs + names:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, tmp_path)
            if n.startswith("appkata.db") or (rel.startswith(shared + os.sep) and not rel.startswith(os.path.join(shared, "apps") + os.sep)):
                continue
            if os.path.islink(p) or getattr(os.path, "isjunction", os.path.islink)(p):     # Windows' `current` is a junction
                out[rel] = "-> " + os.readlink(p)
            elif os.path.isfile(p):
                with open(p, "rb") as f:
                    out[rel] = hashlib.sha256(f.read()).hexdigest()[:16]
            elif rel.startswith("apps" + os.sep) or (os.path.dirname(rel) == os.path.join("data", "sandboxes") and not n.startswith(".")):
                out[rel] = "a folder"                      # an app's folder and what is in it, and its private home
    out["<installs>"] = json.dumps([{**dict(r), "record": json.loads(r["record"])} for r in db.all("SELECT * FROM installs ORDER BY url")],
                                   sort_keys=True)
    return out


def _changed(before, after):
    return {k: (before.get(k), after.get(k)) for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)}


def _failing_once(real, when=lambda *a, **k: True):
    """`real`, failing the first time it is asked for what `when` names, as on a full disk: the
    step fails for the new version, and making it again for the previous one is what takes the
    install back."""
    failed = []

    def call(*args, **kw):
        if when(*args, **kw) and not failed:
            failed.append(1)
            raise OSError(28, "No space left on device")
        return real(*args, **kw)
    return call


def _tarball(server, name, files):
    """An archive of `files`, {path: mode}, on the test's web server."""
    root, base = server
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, mode in files.items():
            body = f"#!/bin/sh\necho {path}\n".encode()
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(body), mode
            tf.addfile(info, io.BytesIO(body))
    (root / name).write_bytes(buf.getvalue())
    return Asset(name, f"{base}/{name}")


_REFUSALS = {"the command link": "is in the way: not one of this app's links", "an archive with no program": "couldn't find the program",
             "a folder that can't be put in place": "Not a directory"}


@linux_only
@pytest.mark.parametrize("update", [False, True], ids=["a first install", "an update"])
@pytest.mark.parametrize("refused", list(_REFUSALS))
def test_a_refused_install_leaves_everything_as_it_was(env, server, tmp_path, monkeypatch, refused, update):
    # CR1.3-15: the record is stored last, and nothing took back what a refused install had made by
    # then. A first install refused at its command link (a file of the user's is there) left the
    # app's folder, its stable link and its menu entry with no record: in the desktop's menu, not in
    # AppKata, and nothing to uninstall it with. Refused as an update, `current` and the menu entry
    # were the new version's and the record the old one's, and an archive with no program left its
    # <version>.new folder. Each refusal here is a real one: a file where the command link goes, an
    # archive with no program. The third is the one made to happen: the unpacked version can't be
    # renamed into place, as when what is at its name isn't a folder. (A program whose path in the
    # archive held a quote was refused too, at its menu entry, until #685: the entry starts the app's
    # link in AppKata's own folder now, whatever the path holds.)
    apps, cmd, mine = tmp_path / "apps", tmp_path / "cmd", tmp_path / "their-bin"
    mine.mkdir()
    (mine / "tool").write_text("mine")
    app = {**APP, "name": "tool"}
    good = install.Portable(folder=str(apps), command_dir=str(cmd))
    if update:
        a1 = _tarball(server, "tool-1.0.tar.gz", {"tool-1.0/tool": 0o755})
        install.install(env, {**app, "installVersion": "1.0"}, a1, "tarball", [a1], portable=good)
        assert os.readlink(apps / "tool" / "current") == "1.0" and os.path.islink(cmd / "tool")
    files = {"an archive with no program": {"tool-2.0/README": 0o644}}
    a2 = _tarball(server, "tool-2.0.tar.gz", files.get(refused, {"tool-2.0/tool": 0o755}))
    p = install.Portable(folder=str(apps), command_dir=str(mine)) if refused == "the command link" else good
    before = _left(tmp_path, env)
    with monkeypatch.context() as m:
        if refused == "a folder that can't be put in place":
            real = os.replace
            m.setattr(install.os, "replace", lambda src, dst: (_ for _ in ()).throw(NotADirectoryError(20, "Not a directory", src, None, dst))
                      if src.endswith(".new") else real(src, dst))
        with pytest.raises((install.InstallError, OSError), match=_REFUSALS[refused]):
            install.install(env, {**app, "installVersion": "2.0"}, a2, "tarball", [a2], portable=p)
    assert _changed(before, _left(tmp_path, env)) == {}
    assert (mine / "tool").read_text() == "mine" and os.path.lexists(apps / "tool") is update
    if update:                                                  # and the app is whole: it updates, and uninstalls
        a3 = _tarball(server, "tool-3.0.tar.gz", {"tool-3.0/tool": 0o755})
        rec = install.install(env, {**app, "installVersion": "3.0"}, a3, "tarball", [a3], portable=good)
        assert os.readlink(apps / "tool" / "current") == "3.0" and [k["version"] for k in rec["kept"]] == ["1.0"]
        install.uninstall(env, APP["url"])
        assert not os.path.lexists(apps / "tool") and not os.path.lexists(cmd / "tool")
        assert not os.path.lexists(tmp_path / "xdg" / "applications" / "appkata-tool.desktop")


_STEPS = ["the stable link", "the launcher", "the menu entry", "the command link", "the record"]


@linux_only
@pytest.mark.parametrize("sandboxed", [False, True], ids=["unsandboxed", "sandboxed"])
@pytest.mark.parametrize("update", ["a first install", "an update", "an update out of the fixed layout", "a kept version"])
@pytest.mark.parametrize("step", _STEPS)
def test_whichever_step_of_an_install_fails_nothing_of_it_is_left(env, server, tmp_path, monkeypatch, step, update, sandboxed):
    # The class of CR1.3-15: an install changes the disk in steps (the version's files, the stable
    # link, the launcher, the menu entry, the command link) and stores its record last, so a failure
    # at any step left the steps before it with no record, or with the previous version's. Each
    # step is made to fail here, whatever would make it fail on a user's computer (a full disk, a
    # folder that can't be written), for a first install, an update, the update that moves an app
    # which updated itself into version folders (R17.12: its file is renamed first) and a switch to a
    # kept version, of an app that has a sandbox launcher and one that has none: afterward every
    # file, link and folder and the installs table are what they were, so the next step that changes
    # the disk before the record is stored fails this test too.
    from appkata_core import sandbox
    cmd = tmp_path / "cmd"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    app = {**APP, **({"sandbox": sandbox.resolve_template("standard")} if sandboxed else {})}
    fixed = update == "an update out of the fixed layout"
    for v in () if update == "a first install" else ("1.0",) if fixed else ("1.0", "1.1"):
        a = _appimage(server, f"Tool-{v}-x86_64.AppImage", v.encode())
        install.install(env, {**app, "installVersion": v, "autoUpdate": fixed}, a, "appimage", [a], portable=p)
    a = _appimage(server, "Tool-2.0-x86_64.AppImage", b"2.0")
    before = _left(tmp_path, env)
    if sandboxed and update != "a first install":
        assert before[os.path.join("apps", "demo-tool", "run")] and before[os.path.join("data", "sandboxes", ".identity", "apps", "demo-tool")]
    if fixed:
        assert before[os.path.join("apps", "demo-tool", "DemoTool.AppImage")] == hashlib.sha256(b"1.0").hexdigest()[:16]

    def failing(real, when=lambda *a, **k: True):
        """`real`, failing the first time it is asked for what `when` names: the step fails for the
        new version, and making it again for the previous one is what takes the install back."""
        failed = []

        def call(*args, **kw):
            if when(*args, **kw) and not failed:
                failed.append(1)
                raise OSError(28, "No space left on device")
            return real(*args, **kw)
        return call

    with monkeypatch.context() as m:
        if step == "the stable link":
            m.setattr(install, "_link", failing(install._link, lambda target, link, own=None: os.path.basename(link) == "DemoTool.AppImage"))
        elif step == "the command link":
            m.setattr(install, "_link", failing(install._link, lambda target, link, own=None: os.path.dirname(link) == str(cmd)))
        elif step == "the launcher":
            m.setattr(install, "_sandbox_launcher", failing(install._sandbox_launcher))
        elif step == "the menu entry":
            m.setattr(install, "_desktop_entry", failing(install._desktop_entry))
        else:
            m.setattr(env, "x", failing(env.x, lambda sql, *a: sql.startswith(("INSERT OR REPLACE INTO installs", "UPDATE installs"))))
        with pytest.raises(OSError, match="No space left"):
            if update == "a kept version":
                install.switch_to(env, dict(app), "1.0", p)
            else:
                install.install(env, {**app, "installVersion": "2.0"}, a, "appimage", [a], portable=p)
    assert _changed(before, _left(tmp_path, env)) == {}


@linux_only
def test_a_failed_first_install_takes_nothing_that_was_there_before_it(env, server, tmp_path, monkeypatch):
    # What takes a failed install back removes only what the install made: a folder of the user's
    # where the app's goes, and the private home an earlier uninstall kept for this app (R17.14),
    # with what is in them, are there afterward.
    from appkata_core import sandbox
    (tmp_path / "apps" / "demo-tool").mkdir(parents=True)
    (tmp_path / "apps" / "demo-tool" / "notes.txt").write_text("mine")
    home = tmp_path / "data" / "sandboxes" / "demo-tool"
    home.mkdir(parents=True)
    (home / "settings.ini").write_text("kept")
    sandbox.record_home_owner("demo-tool", APP["url"])
    a = _appimage(server, "Tool-2.0-x86_64.AppImage", b"2.0")
    before = _left(tmp_path, env)
    monkeypatch.setattr(install, "_desktop_entry", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError, match="No space left"):
        install.install(env, {**APP, "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a],
                        portable=install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd")))
    assert _changed(before, _left(tmp_path, env)) == {}
    assert (home / "settings.ini").read_text() == "kept" and (tmp_path / "apps" / "demo-tool" / "notes.txt").read_text() == "mine"


# ---------------------------------------------------------------- a link where a command link was (CR1.3-11)

_THEIRS = ["a link to their own program", "a link that leads nowhere", "a file"]


@linux_only
@pytest.mark.parametrize("on_path", [False, True], ids=["off the PATH", "on the PATH"])
@pytest.mark.parametrize("then", ["an update", "a kept version", "a launcher rewrite", "the next start", "uninstall"])
@pytest.mark.parametrize("theirs", _THEIRS)
def test_what_the_user_put_where_a_command_link_was_is_never_removed_or_replaced(env, server, tmp_path, monkeypatch, theirs, then, on_path):
    # CR1.3-11, R4.3.1.3: "AppKata never replaces a file there that isn't a link it made". A first
    # install has checked that since CR1.5-31. But an installed app's record names its command
    # link's path, and whatever symbolic link was at a recorded path was taken for AppKata's: an
    # update, a switch to a kept version and the startup pass removed it and put AppKata's there,
    # and uninstalling removed it. A link is AppKata's when it leads into the install folder,
    # wherever its path is written down. So: the user puts something of their own where the
    # command link was (a link to their program, a link to nothing, a file), and nothing AppKata
    # then does to the app touches it. The update stops with the error, on the PATH or off it
    # (R4.3.1.3; #689's review, P1-B2: on it, a link to a program was taken for a command already
    # on this computer, and the update went on without one), and changes nothing, and a
    # launcher's rewrite (a sandbox change, or the start's for a launcher that isn't today's) is
    # made without the command, as AppKata's start is (#689's review, P1-1: "the next start" here
    # was rewrite_launcher by hand; it is the backend's start pass now).
    cmd, their_program = tmp_path / "cmd", tmp_path / "opt" / "their-tool"
    their_program.parent.mkdir()
    their_program.write_text("#!/bin/sh\necho theirs\n")
    their_program.chmod(0o755)
    if on_path:
        monkeypatch.setenv("PATH", f"{cmd}:{os.environ['PATH']}")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    for v in ("1.0", "1.1"):
        a = _appimage(server, f"Tool-{v}-x86_64.AppImage", v.encode())
        install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=p)
    link = cmd / "demo-tool"
    assert os.readlink(link) == str(tmp_path / "apps" / "demo-tool" / "DemoTool.AppImage")
    link.unlink()
    if theirs == "a file":
        link.write_text("mine")
    else:
        link.symlink_to(their_program if theirs == "a link to their own program" else tmp_path / "gone" / "tool")
    was = os.readlink(link) if link.is_symlink() else link.read_text()
    start = _appkata_start(env, tmp_path, monkeypatch, APP, p) if then == "the next start" else None
    before = _left(tmp_path, env)
    a = _appimage(server, "Tool-2.0-x86_64.AppImage", b"2.0")
    act = {"an update": lambda: install.install(env, {**APP, "installVersion": "2.0"}, a, "appimage", [a], portable=p),
           "a kept version": lambda: install.switch_to(env, dict(APP), "1.0", p),
           "a launcher rewrite": lambda: install.rewrite_launcher(env, dict(APP), p),
           "the next start": start,
           "uninstall": lambda: install.uninstall(env, APP["url"])}[then]
    if then == "uninstall":
        act()
        assert env.one("SELECT * FROM installs") is None and not os.path.lexists(tmp_path / "apps" / "demo-tool")
    elif then in ("a launcher rewrite", "the next start"):      # no install: made in full, without the command (CR1.3-46)
        rec = act()
        assert rec["commandRefused"] == f"{link} is in the way: not one of this app's links (move it aside)"
        assert str(link) not in rec["links"] and set(_changed(before, _left(tmp_path, env))) == {"<installs>"}
    else:
        with pytest.raises(install.InstallError, match="is in the way: not one of this app's links"):
            act()
        assert _changed(before, _left(tmp_path, env)) == {}
    assert (os.readlink(link) if link.is_symlink() else link.read_text()) == was
    assert os.path.islink(link) is (theirs != "a file")


# ---------------------------------------------------------------- a folder as Settings holds it (CR1.3-32)

@linux_only
@pytest.mark.parametrize("typed", ["$HOME", "${HOME}", "~", "$HOME/../home", "$ELSEWHERE/there"])
def test_a_folder_typed_in_settings_is_read_one_way_for_the_apps_and_for_their_command_links(env, server, tmp_path, monkeypatch, typed):
    # CR1.3-32: the install folder had `~` and `$VARIABLES` expanded, the command links folder `~`
    # alone, so one typed as `$HOME/bin` was a folder named `$HOME` under AppKata's working
    # directory, with the command link in it and that relative path in the record. Every test gave
    # both folders as absolute paths, and each was read by its own expression (a third on Windows).
    # They are read by one now, so each spelling here names the same place for both, the record
    # holds absolute paths, and nothing is made in the working directory.
    home, cwd = tmp_path / "home", tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ELSEWHERE", str(tmp_path / "else where"))
    monkeypatch.chdir(cwd)
    base = tmp_path / "else where" / "there" if "ELSEWHERE" in typed else home
    p = install.Portable(folder=f"{typed}/apps", command_dir=f"{typed}/bin")
    a = _appimage(server)
    rec = install.install(env, APP, a, "appimage", [a], portable=p)
    assert rec["links"] == [str(base / "apps" / "demo-tool" / "DemoTool.AppImage"), str(base / "bin" / "demo-tool")]
    assert (p.root, p.command_folder) == (str(base / "apps"), str(base / "bin"))
    assert os.path.realpath(base / "bin" / "demo-tool") == str(base / "apps" / "demo-tool" / "t-1.2.0.AppImage")
    assert rec["root"] == str(base / "apps") and os.listdir(cwd) == []
    install.uninstall(env, APP["url"])
    assert not os.path.lexists(base / "bin" / "demo-tool") and not os.path.lexists(base / "apps" / "demo-tool") and os.listdir(cwd) == []
    # a relative folder is under the working directory, for both; and no command link has no folder
    rel = install.Portable(folder="rel/apps", command_dir="rel/bin")
    assert (rel.root, rel.command_folder) == (str(cwd / "rel" / "apps"), str(cwd / "rel" / "bin"))
    assert install.Portable(command_dir="").command_folder == ""


# ---------------------------------------------------------------- what an option made, once it is off (CR1.3-14)

_OPTIONS = {"the app menu": {"app_menu": False}, "the stable name": {"stable_name": False}, "the command link": {"command_dir": ""}}


@linux_only
@pytest.mark.parametrize("road", ["an update", "a launcher rewrite", "a kept version"])
@pytest.mark.parametrize("off", list(_OPTIONS))
def test_what_an_option_made_goes_when_it_is_turned_off_and_nothing_outlasts_uninstall(env, server, tmp_path, off, road):
    # CR1.3-14: each time an app is activated its record forgot its menu entry, and the entry was
    # written again only while the app-menu option was on; nothing deleted the file. Turned off in
    # Install options, the entry stayed in the desktop's menu, in no record, and outlasted the
    # uninstall, starting a program that was gone. The class is what any of an app's three options
    # made (R4.3.1.6) once the option is off, by each road an app is activated again (a launcher's
    # rewrite: a sandbox change, which takes the app's options as they are now), and R4.7's
    # "uninstalling reverses what AppKata recorded": after it, nothing of the app is left anywhere.
    # The stable name and the command link held this already.
    from dataclasses import replace
    nothing = _left(tmp_path, env)
    on = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    for v in ("1.0", "1.1"):
        a = _appimage(server, f"Tool-{v}-x86_64.AppImage", v.encode())
        rec = install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=on)
    made = {"the app menu": [str(tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop"),
                             str(tmp_path / "data" / "menu" / "demo-tool")],               # the entry, and the script it starts (#685)
            "the stable name": [str(tmp_path / "apps" / "demo-tool" / "DemoTool.AppImage")],
            "the command link": [str(tmp_path / "cmd" / "demo-tool")]}
    assert all(os.path.lexists(path) and path in rec["files"] + rec["links"] for paths in made.values() for path in paths)    # made, and in the record
    p = replace(on, **_OPTIONS[off])
    a = _appimage(server, "Tool-2.0-x86_64.AppImage", b"2.0")
    rec = {"an update": lambda: install.install(env, {**APP, "installVersion": "2.0"}, a, "appimage", [a], portable=p),
           "a launcher rewrite": lambda: install.rewrite_launcher(env, dict(APP), p),
           "a kept version": lambda: install.switch_to(env, dict(APP), "1.0", p)}[road]()
    for what, paths in made.items():
        for path in paths:
            assert os.path.lexists(path) is (what != off), (what, path)
            assert (path in rec["files"] + rec["links"]) is (what != off), (what, path)
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    install.uninstall(env, APP["url"])
    assert _changed(nothing, _left(tmp_path, env)) == {}


# Pass 4 of #1096's review, P4-12 and P4-33. How it slipped past: every install of the tests had no icon (APP's is
# ""), so no test held the entry's `Icon=` to a file at all, and the entry named a file of the cache, which is the
# Sync's to remove. The class: a file with two holders and one owner. The harness: the entry's icon through an
# install's life (a Sync that changes the image's kind, an update, a sandbox change, a failed first install, the
# uninstall), held each time to a file that is there, the install's own, and to nothing left after.
@linux_only
def test_an_apps_menu_entry_has_an_icon_file_of_its_own_written_and_removed_with_it(env, server, tmp_path, monkeypatch):
    import reqdocs
    from appkata_core import sync
    cache, menu = tmp_path / "cache" / "0a1b", tmp_path / "data" / "menu"
    cache.mkdir(parents=True)
    (cache / "icon.png").write_bytes(b"PNG one")
    entry = tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop"
    p = install.Portable(folder=str(tmp_path / "apps"))

    def icon_named():
        return [line[len("Icon="):] for line in entry.read_text(encoding="utf-8").split("\n") if line.startswith("Icon=")]
    # a first install that fails once its menu files are written leaves no icon either
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"1.0")
    with monkeypatch.context() as m:
        m.setattr(install, "_desktop_entry", lambda *args, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            install.install(env, {**APP, "installVersion": "1.0", "icon": str(cache / "icon.png")}, a, "appimage", [a], portable=p)
    assert not entry.exists() and (not menu.exists() or os.listdir(menu) == [])
    rec = install.install(env, {**APP, "installVersion": "1.0", "icon": str(cache / "icon.png")}, a, "appimage", [a], portable=p)
    own = menu / "demo-tool.png"
    assert icon_named() == [str(own)] and own.read_bytes() == b"PNG one" and str(own) in rec["files"]
    assert sorted(os.listdir(menu)) == ["demo-tool", "demo-tool.png"]
    # a Sync whose icon comes back as another kind drops the cache's earlier file (P4-33): the entry's is there
    (cache / "icon.svg").write_bytes(b"<svg/>")
    sync._drop_older(str(cache / "icon.svg"), str(cache), "icon")
    assert os.listdir(cache) == ["icon.svg"] and os.path.isfile(icon_named()[0])
    # the next update writes the entry again, with the icon the row names now: the earlier copy goes
    a = _appimage(server, "Tool-2.0-x86_64.AppImage", b"2.0")
    rec = install.install(env, {**APP, "installVersion": "2.0", "icon": str(cache / "icon.svg")}, a, "appimage", [a], portable=p)
    own = menu / "demo-tool.svg"
    assert icon_named() == [str(own)] and own.read_bytes() == b"<svg/>" and str(own) in rec["files"]
    assert sorted(os.listdir(menu)) == ["demo-tool", "demo-tool.svg"] and not any(f.endswith(".png") for f in rec["files"])
    # a launcher's rewrite (a sandbox change) that fails puts back the entry and its icon, and leaves no other
    (cache / "icon.png").write_bytes(b"PNG two")
    with monkeypatch.context() as m:
        m.setattr(install, "_desktop_entry", lambda *args, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            install.rewrite_launcher(env, {**APP, "icon": str(cache / "icon.png")}, p)
    assert icon_named() == [str(own)] and own.read_bytes() == b"<svg/>" and sorted(os.listdir(menu)) == ["demo-tool", "demo-tool.svg"]
    # ...and one for a row that names no icon that is there writes an entry with none, and the copy goes
    rec = install.rewrite_launcher(env, {**APP, "icon": str(cache / "gone.png")}, p)
    assert icon_named() == [] and os.listdir(menu) == ["demo-tool"] and not any(f.endswith(".svg") for f in rec["files"])
    rec = install.rewrite_launcher(env, {**APP, "icon": str(cache / "icon.png")}, p)
    assert icon_named() == [str(menu / "demo-tool.png")] and rec == json.loads(env.one("SELECT record FROM installs")["record"])
    # Pass 5 of #1096's review, P5-17 (its question 6: B). How it slipped past: each install above is handed the icon
    # its row names at that moment, and a real update is handed the catalog's snapshot from the click, used after
    # the download and the wait for its turn. The class: a value read early and used late. Here a Sync in between
    # brought the icon as another kind and dropped the snapshot's file: the entry's copy is of the row's icon as
    # it is when the entry is written, by an update, a kept version and a sandbox change.
    env.x("INSERT INTO apps(url, name, icon) VALUES(?,?,?)", (APP["url"], APP["name"], str(cache / "icon.svg")))
    snapshot = {**APP, "icon": str(cache / "icon.png")}
    os.remove(cache / "icon.png")
    a = _appimage(server, "Tool-3.0-x86_64.AppImage", b"3.0")
    rec = install.install(env, {**snapshot, "installVersion": "3.0"}, a, "appimage", [a], portable=p)
    own = menu / "demo-tool.svg"
    assert icon_named() == [str(own)] and own.read_bytes() == b"<svg/>" and sorted(os.listdir(menu)) == ["demo-tool", "demo-tool.svg"]
    rec = install.switch_to(env, snapshot, "2.0", p)
    assert icon_named() == [str(own)] and str(own) in rec["files"]
    rec = install.rewrite_launcher(env, snapshot, p)
    assert icon_named() == [str(own)] and str(own) in rec["files"] and sorted(os.listdir(menu)) == ["demo-tool", "demo-tool.svg"]
    # ...and a row that names a file that is really gone ends as before: an entry with no icon
    env.x("UPDATE apps SET icon=? WHERE url=?", (str(cache / "gone.png"), APP["url"]))
    rec = install.rewrite_launcher(env, {**APP, "icon": str(cache / "icon.svg")}, p)
    assert icon_named() == [] and os.listdir(menu) == ["demo-tool"]
    (cache / "icon.png").write_bytes(b"PNG two")
    # the uninstall removes it with the entry
    install.uninstall(env, APP["url"])
    assert not entry.exists() and os.listdir(menu) == [] and sorted(os.listdir(cache)) == ["icon.png", "icon.svg"]
    assert ("and so does the entry's icon: a file of its own beside the script, copied from the app's icon (R3.2) when the entry is "
            "written, so a Sync or Update URL (R2.10.1) takes nothing from the menu.") in " ".join(reqdocs.item("R4.3.1.1").split())


@linux_only
def test_an_update_that_shows_the_app_to_be_a_command_line_tool_takes_its_menu_entry_away(env, server, tmp_path):
    # CR1.3-14's other road: the option came from Settings' default, and the new version's program
    # shows a command-line tool, which gets no menu entry (R4.3.1.1). The entry 1.0 had, as an app
    # with a window, goes with the update.
    from test_appkind import make_elf
    root, base = server
    nothing = _left(tmp_path, env)
    entry = tmp_path / "xdg" / "applications" / "appkata-tool.desktop"
    p = install.Portable(folder=str(tmp_path / "apps"))
    for v, libs in (("1.0", ["libgtk-3.so.0", "libc.so.6"]), ("2.0", [])):
        make_elf(tmp_path / "prog", libs)
        body = (tmp_path / "prog").read_bytes()
        (tmp_path / "prog").unlink()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(f"tool-{v}/tool")
            info.size, info.mode = len(body), 0o755
            tf.addfile(info, io.BytesIO(body))
        (root / f"tool-{v}.tar.gz").write_bytes(buf.getvalue())
        a = Asset(f"tool-{v}.tar.gz", f"{base}/tool-{v}.tar.gz")
        rec = install.install(env, {**APP, "name": "tool", "menuFromDefault": True, "installVersion": v}, a, "tarball", [a], portable=p)
        assert rec["appKind"] == ("gui" if libs else "cli") and rec["options"]["appMenu"] is bool(libs)
        assert entry.exists() is bool(libs) and (str(entry) in rec["files"]) is bool(libs)
    install.uninstall(env, APP["url"])
    assert _changed(nothing, _left(tmp_path, env)) == {}


# ---------------------------------------------------------------- the install folder setting changes (CR1.3-12)

def _inside(path, folder):
    return (os.path.realpath(path) + os.sep).startswith(os.path.realpath(folder) + os.sep)


def _version(server, kind, v):
    """Version `v` of the test's app on the web server, as an AppImage or an archive."""
    if kind == "appimage":
        return _appimage(server, f"Tool-{v}-x86_64.AppImage", v.encode())
    return _tarball(server, f"tool-{v}.tar.gz", {f"tool-{v}/tool": 0o755})


@linux_only
@pytest.mark.parametrize("sandboxed", [False, True], ids=["unsandboxed", "sandboxed"])
@pytest.mark.parametrize("kind", ["appimage", "tarball"])
@pytest.mark.parametrize("then", ["an update", "the same version again", "a kept version", "a launcher rewrite"])
def test_an_installed_app_stays_in_its_folder_when_the_install_folder_setting_changes(env, server, tmp_path, then, kind, sandboxed):
    # CR1.3-12, the owner's decision: an installed app keeps its folder through its updates, and only
    # a new install goes to the folder Settings names now. An update did keep the files where they
    # were, but wrote the new folder into the record as the app's root: uninstalling then took the
    # app's own folder for one outside its root and left every version on disk, saying nothing, and
    # a sandboxed app's launcher went to <new folder>/<app>/run, away from its files and in no
    # record. Every test installed, updated and uninstalled with one folder. The class is whatever
    # AppKata does to an installed app after the setting changed -- an update, the same version
    # again, a kept version, the launcher rewritten at a sandbox change or a start -- for both
    # layouts, with a launcher and without: all of the app is where it was, the record says so,
    # nothing is made in the new folder, and uninstalling leaves nothing.
    from appkata_core import sandbox
    nothing = _left(tmp_path, env)
    old, new, cmd = tmp_path / "apps", tmp_path / "elsewhere", tmp_path / "cmd"
    app = {**APP, **({"sandbox": sandbox.resolve_template("standard")} if sandboxed else {})}
    was, now = install.Portable(folder=str(old), command_dir=str(cmd)), install.Portable(folder=str(new), command_dir=str(cmd))
    for v in ("1.0", "1.1"):
        a = _version(server, kind, v)
        install.install(env, {**app, "installVersion": v}, a, kind, [a], portable=was)
    a = _version(server, kind, "1.1" if then == "the same version again" else "2.0")
    rec = {"an update": lambda: install.install(env, {**app, "installVersion": "2.0"}, a, kind, [a], portable=now),
           "the same version again": lambda: install.install(env, {**app, "installVersion": "1.1"}, a, kind, [a], portable=now),
           "a kept version": lambda: install.switch_to(env, dict(app), "1.0", now),
           "a launcher rewrite": lambda: install.rewrite_launcher(env, dict(app), now)}[then]()
    home = old / "demo-tool"
    assert not os.path.lexists(new)
    assert (rec["root"], rec["target"]) == (str(old), str(home))
    assert rec["current"]["version"] == {"an update": "2.0", "a kept version": "1.0"}.get(then, "1.1")
    menu = tmp_path / "data" / "menu"
    its = [rec["current"]["path"], rec["exec"], *(k["path"] for k in rec["kept"]), *(l for l in rec["links"] if os.path.dirname(l) != str(cmd)),
           *(f for f in rec["files"] if not f.endswith(".desktop") and os.path.dirname(f) != str(menu))]
    assert all(_inside(p, home) or p == str(home) for p in its) and all(os.path.lexists(p) for p in its), its
    assert _inside(cmd / "demo-tool", home)                    # the command link leads to the app where it is
    assert _menu_starts(menu / "demo-tool") == rec["exec"] and str(menu / "demo-tool") in rec["files"]     # and the menu entry's script
    assert (rec.get("launcher") == str(home / "run")) is sandboxed and os.path.exists(home / "run") is sandboxed
    if sandboxed:               # and it is the launcher AppKata would write: the next start has nothing to rewrite
        assert rec["exec"] == rec["launcher"] and install.launcher_is_current(rec, app, now)
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    # a new install goes to the folder Settings names now
    b = _appimage(server, "Other-1.0-x86_64.AppImage", b"other")
    other = install.install(env, {**APP, "url": APP["url"] + "-other", "name": "Other"}, b, "appimage", [b], portable=now)
    assert (other["root"], other["target"]) == (str(new), str(new / "other")) and _inside(other["exec"], new / "other")
    # and each is uninstalled from where it is, every version, with nothing to report
    assert install.uninstall(env, APP["url"], remove_sandbox=True) == [] and install.uninstall(env, APP["url"] + "-other") == []
    assert not os.path.lexists(home) and not os.path.lexists(new / "other")
    left = _changed(nothing, _left(tmp_path, env))
    assert all(k.startswith(os.path.join("data", "sandboxes", ".owners")) for k in left), left      # whose a kept home is (R17.14)


@linux_only
@pytest.mark.parametrize("left", ["the app's folder", "what the user put where the command link was"])
def test_uninstalling_says_what_it_did_not_remove(env, server, tmp_path, monkeypatch, left):
    # CR1.3-12's other half: uninstalling skipped a folder that wasn't inside the record's root and
    # deleted the app's row with no word of it, so nothing AppKata showed knew of the files again.
    # It still removes only what is AppKata's (a folder inside the install folder the app was
    # installed into, a link that leads there), and now returns what the record names and is still
    # there, which the notice names: a folder that couldn't be deleted, and the user's own file
    # where the command link was (R4.3.1.3: "uninstalling leaves it").
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"1.0")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    install.install(env, {**APP, "installVersion": "1.0"}, a, "appimage", [a], portable=p)
    home, link = tmp_path / "apps" / "demo-tool", tmp_path / "cmd" / "demo-tool"
    if left == "the app's folder":
        monkeypatch.setattr(install.shutil, "rmtree", lambda *a, **k: None)          # as a folder that can't be deleted
    else:
        link.unlink()
        link.write_text("mine")
    want = home if left == "the app's folder" else link
    assert install.uninstall(env, APP["url"]) == [str(want)]
    assert env.one("SELECT * FROM installs") is None and os.path.lexists(want)
    assert os.path.lexists(home) is (want == home) and os.path.lexists(link) is (want == link)
    assert not os.path.lexists(tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop")
    pytest.importorskip("PySide6")                              # the notice is the backend's; the Windows run has none
    from appkata.backend import Backend
    assert Backend._left_note([str(want)]) == f" Not removed: {want}." and Backend._left_note([]) == ""
    assert Backend._left_note(["/a", "/b"]) == " Not removed: /a, /b."


# ---------------------------------------------------------------- a folder its app made hard to remove (R4.7; CR1.3-61)
# How it slipped past: as for the private home (CR1.5-20), every test's app folder was one a file
# manager could delete. An app that runs unsandboxed writes its own folder, and an archive's folders
# come with the archive's modes, so a version's folder can hold folders their owner may not open
# or change. The class is every removal of a folder AppKata made for an app, so the tests are of the
# three that remove a version: the uninstall, the update that keeps no more of them, and Remove.
def _made_hard_to_remove(folder, outside):
    """A version's `folder` as its app can leave it: a folder no one may open with more inside, two
    nested read-only folders, and links to a file and to a read-only folder of the user's in
    `outside`. Returns what puts the modes back, for pytest's own cleanup whatever was left."""
    (outside / "kept").mkdir(parents=True, exist_ok=True)
    (outside / "kept" / "notes.txt").write_text("NOTES")
    (outside / "file.txt").write_text("FILE")
    for d in ("a/b", "locked/inner"):
        (folder / d).mkdir(parents=True)
    for f in ("a/b/f", "locked/inner/f"):
        (folder / f).write_text("x")
        (folder / f).chmod(0o444)
    (folder / "to-folder").symlink_to(outside / "kept")
    (folder / "locked" / "inner" / "to-file").symlink_to(outside / "file.txt")
    (folder / "a" / "b" / "to-folder").symlink_to(outside / "kept")
    (outside / "kept").chmod(0o500)
    (outside / "file.txt").chmod(0o400)
    for d in ("locked/inner", "locked"):
        (folder / d).chmod(0o500)
    (folder / "a").chmod(0o000)

    def put_back():
        for d in (outside / "kept", folder / "a", folder / "locked", folder / "locked" / "inner"):
            if d.is_dir() and not d.is_symlink():
                d.chmod(0o700)
    return put_back


def _the_users_own_is_as_it_was(outside):
    return (os.stat(outside / "kept").st_mode & 0o777 == 0o500 and os.stat(outside / "file.txt").st_mode & 0o777 == 0o400
            and os.listdir(outside / "kept") == ["notes.txt"] and (outside / "file.txt").read_text() == "FILE")


@linux_only
@pytest.mark.parametrize("removed_by", ["the uninstall", "an update that keeps no more versions", "Remove, of a kept version"])
def test_a_version_whose_folders_no_one_may_open_or_change_is_removed_whole_and_nothing_outside_it(env, server, tmp_path, removed_by):
    p = install.Portable(folder=str(tmp_path / "apps"), keep=1 if removed_by.startswith("Remove") else 0)
    a = _tarball(server, "tool-1.0.tar.gz", {"tool-1.0/tool": 0o755})
    rec = install.install(env, {**APP, "installVersion": "1.0"}, a, "tarball", [a], portable=p)
    home, first, outside = tmp_path / "apps" / "demo-tool", type(tmp_path)(rec["current"]["path"]), tmp_path / "users"
    assert first.is_dir() and home in first.parents
    put_back = _made_hard_to_remove(first, outside)
    try:
        if removed_by == "the uninstall":
            assert install.uninstall(env, APP["url"]) == []                 # nothing to name as not removed (R4.7)
            assert not os.path.lexists(home) and env.one("SELECT * FROM installs") is None
        else:
            b = _tarball(server, "tool-2.0.tar.gz", {"tool-2.0/tool": 0o755})
            rec = install.install(env, {**APP, "installVersion": "2.0"}, b, "tarball", [b], portable=p)
            if removed_by.startswith("Remove"):
                assert [k["path"] for k in rec["kept"]] == [str(first)] and first.is_dir()
                install.remove_version(env, APP["url"], "1.0")
                rec = json.loads(env.one("SELECT record FROM installs")["record"])
            assert rec["kept"] == [] and not os.path.lexists(first) and os.path.isdir(rec["current"]["path"])
            assert install.uninstall(env, APP["url"]) == [] and not os.path.lexists(home)
        assert _the_users_own_is_as_it_was(outside)         # a link in it was removed as a link: what it led to is as it was
    finally:
        put_back()


# ---------------------------------------------------------------- what an app left read-only, on Windows (R4.7, R15.5; CR1.4-74)
# How it slipped past: CR1.3-61's tests are of Linux's modes, and the Windows tests' apps leave
# nothing but what their archive held, none of it read-only. On Windows the attribute stops the
# removal of the file or folder that has it, which no Linux run shows. So Windows' rule is stood in
# for here (a removal refused while the thing isn't writable, which is how Python reads the
# attribute there), and the same trees are removed with no stand-in too: on Windows, where
# scripts/test-windows-vm.sh --tests runs this file, that is the attribute itself.
def _read_only_tree(root):
    """A version's folder as an app can leave it: a read-only file, one in a folder, a read-only
    folder that is empty, and plain ones. Returns the folder."""
    tree = root / "apps" / "demo-tool" / "1.0"
    (tree / "data" / "deep").mkdir(parents=True)
    (tree / "empty").mkdir()
    for name in ("tool.exe", "settings.ini", "data/cache.bin", "data/deep/index"):
        (tree / name).write_text("x")
    for name in ("settings.ini", "data/cache.bin", "data/deep/index"):
        os.chmod(tree / name, 0o444)
    os.chmod(tree / "empty", 0o555)
    return tree


def _as_windows_refuses(monkeypatch):
    """`os.unlink` and `os.rmdir` refuse what isn't writable, as Windows does a file or folder
    with the read-only attribute. A link is removed whatever it leads to."""
    import stat

    def refusing(real):
        def remove(path, *, dir_fd=None):
            mode = os.lstat(path, dir_fd=dir_fd).st_mode
            if not stat.S_ISLNK(mode) and not mode & stat.S_IWUSR:
                raise PermissionError(errno.EACCES, "Access is denied", str(path))
            return real(path, dir_fd=dir_fd)
        return remove
    monkeypatch.setattr(os, "unlink", refusing(os.unlink))
    monkeypatch.setattr(os, "rmdir", refusing(os.rmdir))
    monkeypatch.setattr(install, "OS", "windows")


_REMOVERS = {
    "a tree": lambda tree, root: install._remove_tree(str(tree)),
    "a path that is a folder": lambda tree, root: install._remove_path(str(tree)),
    "a portable app's folder, at its uninstall": lambda tree, root: install._remove_portable_windows(
        {"target": str(tree.parent), "root": str(root / "apps")}, "Demo Tool"),
}


@pytest.mark.parametrize("refused", [True, False], ids=["refused as Windows refuses it", "as this system has it"])
@pytest.mark.parametrize("removed_as", list(_REMOVERS))
def test_a_folder_holding_what_its_app_left_read_only_is_removed_whole_and_nothing_outside_it(tmp_path, monkeypatch, removed_as, refused):
    tree = _read_only_tree(tmp_path)
    outside = tmp_path / "users" / "file.txt"
    outside.parent.mkdir()
    outside.write_text("FILE")
    os.chmod(outside, 0o444)
    if os.name != "nt":                         # a link in it is removed as a link: what it leads to stays read-only
        os.symlink(outside, tree / "data" / "link")
    monkeypatch.setattr(install, "check_not_running", lambda folder, name: None)
    if refused:
        _as_windows_refuses(monkeypatch)
        with pytest.raises(PermissionError):    # the stand-in does refuse it
            os.unlink(tree / "settings.ini")
    try:
        _REMOVERS[removed_as](tree, tmp_path)
        gone = tree.parent if removed_as.startswith("a portable") else tree
        left = sorted(os.path.join(d, n) for d, ds, fs in os.walk(gone) for n in ds + fs)
        assert not os.path.lexists(gone), left
        assert outside.read_text() == "FILE" and not os.stat(outside).st_mode & 0o222
    finally:
        monkeypatch.undo()
        os.chmod(outside, 0o644)                # for the test's own folder to be removed, on Windows


def test_a_read_only_file_that_still_cant_be_removed_stays_and_the_rest_of_the_tree_goes(tmp_path, monkeypatch):
    """What the retry can't remove either (a file a program holds) is left, with the folders down
    to it, and nothing is raised: who asked names it as not removed."""
    tree = _read_only_tree(tmp_path)
    _as_windows_refuses(monkeypatch)
    refusing = os.unlink

    def held(path, *, dir_fd=None):
        if os.path.basename(str(path)) == "cache.bin":
            raise PermissionError(errno.EACCES, "The process cannot access the file because it is being used by another process", str(path))
        return refusing(path, dir_fd=dir_fd)
    monkeypatch.setattr(os, "unlink", held)
    try:
        install._remove_tree(str(tree))
        assert sorted(os.path.relpath(os.path.join(d, n), tree) for d, ds, fs in os.walk(tree) for n in ds + fs) == ["data", os.path.join("data", "cache.bin")]
    finally:
        monkeypatch.undo()
        os.chmod(tree / "data" / "cache.bin", 0o644)


# ---------------------------------------------------------------- the installed version, until the new one is in (CR1.3-13)

# a release's file name for every version, and the versions: what each is kept as
_ONE_NAME = [("Tool-x86_64.AppImage", ("1.0", "2.0", "3.0"), "Tool-x86_64-{}.AppImage"),
             ("nvim-linux-x86_64.appimage", ("0.9.5", "0.10.0", "0.10.1"), "nvim-linux-x86_64-{}.appimage"),
             ("DemoTool.AppImage", ("1.0", "2.0", "3.0"), "DemoTool-{}.AppImage"),            # the stable link's own name
             ("Tool-x86_64.AppImage", ("64", "86", "100"), None),                             # versions the name seems to hold
             ("Tool-ubuntu-22.04-x86_64.AppImage", ("1.0", "2.0", "3.0"), None)]              # a number that is no version


@linux_only
@pytest.mark.parametrize("name,versions,stored", _ONE_NAME, ids=[f"{n} {'-'.join(v)}" for n, v, _ in _ONE_NAME])
def test_each_version_of_an_appimage_released_under_one_name_is_kept_as_its_own_file(env, server, tmp_path, name, versions, stored):
    # CR1.3-13 (a): an AppImage was kept under the release's file name, and many projects use one
    # name for every version (Tool-x86_64.AppImage). The update then deleted the installed version's
    # file and put its own there, before anything else had succeeded, and the record's kept entry
    # for it was dropped as "the current file": no version was ever kept, so the Versions list
    # couldn't go back without a download (R4.3.1.5), and the tests' names all held their version.
    # A version is now kept under the release's name when that holds a version, and with the
    # version added when it doesn't; and no version is ever placed where another one of the app's
    # is, whatever its name seems to hold (the last cases: "64" and "86" are both in x86_64, and
    # 22.04 is no version of the app).
    nothing = _left(tmp_path, env)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"), keep=2)
    folder, cmd = tmp_path / "apps" / "demo-tool", tmp_path / "cmd" / "demo-tool"
    for v in versions:
        a = _appimage(server, name, v.encode())                 # the same name, the next version's bytes
        rec = install.install(env, {**APP, "installVersion": v}, a, "appimage", [a], portable=p)
        assert cmd.read_bytes() == v.encode() and (folder / "DemoTool.AppImage").read_bytes() == v.encode()
    files = {f.name: f.read_bytes() for f in folder.iterdir() if not f.is_symlink()}
    assert sorted(files.values()) == sorted(v.encode() for v in versions) and len(files) == 3, files
    if stored:
        assert files == {stored.format(v): v.encode() for v in versions}
    assert [k["version"] for k in rec["kept"]] == [versions[1], versions[0]] == install.kept_versions(env, APP["url"])
    assert all(open(k["path"], "rb").read() == k["version"].encode() for k in rec["kept"] + [rec["current"]])
    rec = install.switch_to(env, dict(APP), versions[0], p)                # back, without a download
    assert cmd.read_bytes() == versions[0].encode() and install.kept_versions(env, APP["url"]) == [versions[2], versions[1]]
    a = _appimage(server, name, b"4.0")
    rec = install.install(env, {**APP, "installVersion": "4.0"}, a, "appimage", [a], portable=p)
    files = {f.name: f.read_bytes() for f in folder.iterdir() if not f.is_symlink()}
    assert sorted(files.values()) == sorted([b"4.0", versions[0].encode(), versions[2].encode()]), files       # two kept, the oldest gone
    assert install.uninstall(env, APP["url"]) == [] and _changed(nothing, _left(tmp_path, env)) == {}


@pytest.mark.parametrize("asset,version,kept_as", [
    ("LocalSend-1.18.2-x86_64.AppImage", "1.18.2", "LocalSend-1.18.2-x86_64.AppImage"),
    ("Tool-v2-x86_64.AppImage", "2", "Tool-v2-x86_64.AppImage"),
    ("Tool-26.11.AppImage", "2026.11", "Tool-26.11.AppImage"),          # a version, in the project's own spelling
    ("Tool-x86_64.AppImage", "2.0", "Tool-x86_64-2.0.AppImage"),
    ("Tool.AppImage", "1.2", "Tool-1.2.AppImage"),
    ("Tool-2-x86_64.AppImage", "2.1", "Tool-2-x86_64-2.1.AppImage"),
    ("Tool-12-x86_64.AppImage", "2", "Tool-12-x86_64-2.AppImage"),      # another number's digits aren't this version
    ("tool.appimage", "nightly/2026 11", "tool-nightly_2026_11.appimage"),
    ("Tool.AppImage", "", "Tool-unknown.AppImage")])
def test_the_name_a_version_of_an_appimage_is_kept_under(asset, version, kept_as):
    assert install._appimage_name(asset, version) == kept_as
    stem, ext = os.path.splitext(asset)                 # and with the version whatever the name holds, when it is another's
    assert install._appimage_name(asset, version, versioned=True) == f"{stem}-{install._safe(version)}{ext}"


_ROADS = ["an app that updates itself", "the same version again", "an app that updates itself from now on",
          "an update that retires a kept version"]
_FAILS = ["an archive with no program", "putting it in place", "the menu entry", "the command link", "the record"]


@linux_only
@pytest.mark.parametrize("road", _ROADS)
@pytest.mark.parametrize("fails,kind", [(f, k) for f in _FAILS for k in ("appimage", "tarball")
                                        if (f, k) != ("an archive with no program", "appimage")])     # an AppImage is one file
def test_the_versions_an_app_has_are_there_until_the_new_one_is_installed(env, server, tmp_path, monkeypatch, fails, road, kind):
    # CR1.3-13 (b), and its class. R4.6: an update "keeps the previous version's files until the
    # update succeeds". For an app that updates itself, install() deleted the installed version, and
    # every kept one, before the new file was placed or unpacked: an archive with no program, or a
    # full disk, and the app was gone, under a record that still named it. The class is every
    # deletion an update makes before its record is stored. There were three more: the installed
    # version's own file or folder when the new one has its name (a fixed name, R4.10.2, and the
    # same version installed again), deleted by _place before the new one was in; the versions of
    # an app that updates itself from now on; and the kept version an update retires (Keep older
    # versions, R4.3.1.5), deleted before the record that drops it was stored. So each road here
    # is made to fail at each step after the download, and afterward every file, link and folder
    # and the installs table are what they were; then the same update succeeds and leaves nothing
    # set aside, and uninstalling leaves nothing at all.
    nothing = _left(tmp_path, env)
    cmd, home = tmp_path / "cmd", tmp_path / "apps" / "demo-tool"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd), keep=1 if road == "an update that retires a kept version" else 2)
    itself = road == "an app that updates itself"
    for v in ("1.0",) if itself else ("1.0", "1.1"):
        a = _version(server, kind, v)
        install.install(env, {**APP, "installVersion": v, "autoUpdate": itself}, a, kind, [a], portable=p)
    new = "1.1" if road == "the same version again" else "2.0"
    app = {**APP, "installVersion": new, "autoUpdate": road.startswith("an app that updates itself")}
    # the new download: other bytes than any installed version's, under the same version's name too
    good = (_appimage(server, f"Tool-{new}-x86_64.AppImage", b"downloaded again") if kind == "appimage"
            else _tarball(server, f"tool-{new}.tar.gz", {f"tool-{new}/tool": 0o755, f"tool-{new}/NEWS": 0o644}))
    bad = _tarball(server, f"tool-{new}-bad.tar.gz", {f"tool-{new}/README": 0o644}) if fails == "an archive with no program" else good
    before = _left(tmp_path, env)
    with monkeypatch.context() as m:
        if fails == "putting it in place":
            m.setattr(install.os, "replace", _failing_once(os.replace, lambda src, dst: src.endswith(".new")))
        elif fails == "the menu entry":
            m.setattr(install, "_desktop_entry", _failing_once(install._desktop_entry))
        elif fails == "the command link":
            m.setattr(install, "_link", _failing_once(install._link, lambda target, link, own=None: os.path.dirname(link) == str(cmd)))
        elif fails == "the record":
            m.setattr(env, "x", _failing_once(env.x, lambda sql, *a: sql.startswith(("INSERT OR REPLACE INTO installs", "UPDATE installs"))))
        with pytest.raises((install.InstallError, OSError), match="couldn't find the program" if bad is not good else "No space left"):
            install.install(env, app, bad, kind, [bad], portable=p)
    assert _changed(before, _left(tmp_path, env)) == {}
    rec = install.install(env, app, good, kind, [good], portable=p)            # and the update itself goes through
    assert rec["current"]["version"] == new and os.access(rec["exec"], os.X_OK)
    assert [k["version"] for k in rec["kept"]] == {"an app that updates itself": [], "the same version again": ["1.0"],
                                                   "an app that updates itself from now on": [], "an update that retires a kept version": ["1.1"]}[road]
    assert sorted(n for n in os.listdir(home) if not os.path.islink(home / n) and not n.endswith(".extracted")) == \
        sorted(os.path.relpath(k["path"], home) for k in [rec["current"]] + rec["kept"]), os.listdir(home)
    assert install.uninstall(env, APP["url"]) == [] and _changed(nothing, _left(tmp_path, env)) == {}


# ---------------------------------------------------------------- an update that fails part-way (CR1.3-37)

_PART_WAY = {"its checksum": "doesn't match its checksum", "a Cancel once it is downloaded": "cancelled",
             "placing it": "No space left|couldn't find the program", "its command link": "No space left"}


def _runs(path):
    """What the program at `path` prints: the test's versions are scripts that say which they are."""
    return subprocess.run([str(path)], capture_output=True, text=True, timeout=30).stdout.strip()


@linux_only
@pytest.mark.parametrize("kind", ["appimage", "tarball"])
@pytest.mark.parametrize("fails", list(_PART_WAY))
def test_an_update_that_fails_part_way_leaves_the_previous_version_running_and_no_download(env, server, tmp_path, monkeypatch, fails, kind):
    # CR1.3-37: no test failed an update part-way and looked at what was left. R4.6: the previous
    # version still runs, through its links, and the record is the one it had; R4.8.2: "a complete
    # file that fails its checksum or its install is deleted" (the checksum test looked only at the
    # apps folder, so the `finally` that deletes it could go unnoticed); R4.8.3: a Cancel before
    # the Installing phase deletes the download and installs nothing (the Cancel test called
    # download() alone); and the staging folder of a version that couldn't be placed is gone.
    # CR1.3-13 and CR1.3-15 were two ways the first of these didn't hold. The update fails here at
    # each point after its download is complete, in turn, and each is looked at by name, as well
    # as by the snapshot of everything; then the same update goes through.
    root, base = server
    cmd, home = tmp_path / "cmd" / "demo-tool", tmp_path / "apps" / "demo-tool"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))

    def release(v, name=None, program=True):
        script = f"#!/bin/sh\necho {v}\n".encode()
        if kind == "appimage":
            return _appimage(server, name or f"Tool-{v}-x86_64.AppImage", script)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(f"tool-{v}/tool" if program else f"tool-{v}/README")
            info.size, info.mode = len(script), 0o755 if program else 0o644
            tf.addfile(info, io.BytesIO(script))
        (root / (name or f"tool-{v}.tar.gz")).write_bytes(buf.getvalue())
        return Asset(name or f"tool-{v}.tar.gz", f"{base}/{name or f'tool-{v}.tar.gz'}")

    for v in ("1.0", "1.1"):
        a = release(v)
        was = install.install(env, {**APP, "installVersion": v}, a, kind, [a], portable=p)
    assert _runs(cmd) == _runs(was["exec"]) == "1.1" and _downloads() == []
    row = dict(env.one("SELECT * FROM installs"))
    there = sorted(os.listdir(home))
    before = _left(tmp_path, env)
    good = release("2.0")
    bad, cancel = good, None
    with monkeypatch.context() as m:
        if fails == "its checksum":
            bad = Asset(good.name, good.url, good.size, "sha256:" + hashlib.sha256(b"what the project released").hexdigest())
        elif fails == "a Cancel once it is downloaded":         # asked for while it downloads, it says no; then yes
            cancel = lambda: os.path.exists(os.path.join(install.downloads_dir(), "demo-tool", good.name))    # noqa: E731
        elif fails == "placing it" and kind == "tarball":
            bad = release("2.0", "tool-2.0-no-program.tar.gz", program=False)
        elif fails == "placing it":
            m.setattr(install.os, "replace", _failing_once(os.replace, lambda src, dst: src.endswith(".new")))
        else:
            m.setattr(install, "_link", _failing_once(install._link, lambda target, link, own=None: link == str(cmd)))
        with pytest.raises((install.InstallError, OSError), match=_PART_WAY[fails]) as e:
            install.install(env, {**APP, "installVersion": "2.0"}, bad, kind, [bad], cancel=cancel, portable=p)
    assert isinstance(e.value, install.Cancelled) is (fails == "a Cancel once it is downloaded")
    assert _runs(cmd) == _runs(was["exec"]) == "1.1"                            # the previous version, through its links
    assert os.readlink(cmd) == was["exec"] and all(os.path.islink(l) for l in was["links"])
    assert dict(env.one("SELECT * FROM installs")) == row                       # its record, and the version AppKata shows
    assert install.kept_versions(env, APP["url"]) == ["1.0"]
    assert _downloads() == []                                                   # the complete file is deleted (R4.8.2, R4.8.3)
    assert sorted(os.listdir(home)) == there                                    # no 2.0, no staging folder, nothing set aside
    assert _changed(before, _left(tmp_path, env)) == {}
    rec = install.install(env, {**APP, "installVersion": "2.0"}, good, kind, [good], portable=p)
    assert _runs(cmd) == _runs(rec["exec"]) == "2.0" and [k["version"] for k in rec["kept"]] == ["1.1", "1.0"] and _downloads() == []


# ---------------------------------------------------------------- back to the fixed name, sandbox Off (CR1.11-41)

@linux_only
@pytest.mark.parametrize("kind", ["appimage", "tarball"])
@pytest.mark.parametrize("fails", ["the menu entry", "the command link", "the record"])
def test_a_move_back_to_the_fixed_name_that_fails_leaves_the_app_in_its_version_folders(env, server, tmp_path, monkeypatch, fails, kind):
    # CR1.11-41's other side. Turning the sandbox Off for an app that updates itself renames its
    # current version to R4.10.2's fixed name and drops its kept versions (R4.10.5); the proof of
    # that road is in tests/test_sandbox_transitions.py. It is the one change to an installed
    # app's files that isn't an install, so it has R4.6's rule to keep on its own: when a step
    # after the rename fails, the version folders, the links, the launcher, the kept versions and
    # the record are what they were; and then the move goes through.
    from appkata_core import sandbox
    cmd, home = tmp_path / "cmd", tmp_path / "apps" / "demo-tool"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    gs = sandbox.resolve_template("standard")
    a = _version(server, kind, "1.0")
    install.install(env, {**APP, "installVersion": "1.0", "autoUpdate": True}, a, kind, [a], portable=p)       # runs Off: the fixed name
    install.rewrite_launcher(env, {**APP, "autoUpdate": True, "sandbox": gs}, p)                              # sandboxed
    a = _version(server, kind, "2.0")
    was = install.install(env, {**APP, "installVersion": "2.0", "sandbox": gs}, a, kind, [a], portable=p)      # AppKata's update (R17.12)
    assert not was.get("selfUpdating") and [k["version"] for k in was["kept"]] == ["1.0"] and was["launcher"]
    before = _left(tmp_path, env)
    with monkeypatch.context() as m:
        if fails == "the menu entry":
            m.setattr(install, "_desktop_entry", _failing_once(install._desktop_entry))
        elif fails == "the command link":
            m.setattr(install, "_link", _failing_once(install._link, lambda target, link, own=None: os.path.dirname(link) == str(cmd)))
        else:
            m.setattr(env, "x", _failing_once(env.x, lambda sql, *a: sql.startswith("UPDATE installs")))
        with pytest.raises(OSError, match="No space left"):
            install.rewrite_launcher(env, {**APP, "autoUpdate": True, "sandbox": None}, p)
    assert _changed(before, _left(tmp_path, env)) == {}
    rec = install.rewrite_launcher(env, {**APP, "autoUpdate": True, "sandbox": None}, p)
    fixed = "DemoTool.AppImage" if kind == "appimage" else "app"
    assert sorted(os.listdir(home)) == [fixed] and rec["selfUpdating"] and rec["kept"] == [] and "launcher" not in rec
    assert rec["current"]["path"] == str(home / fixed) and os.access(rec["exec"], os.X_OK) and os.readlink(cmd / "demo-tool") == rec["exec"]
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    # an app that doesn't update itself stays in its version folders when its sandbox is turned Off,
    # and so does one that never had a launcher
    assert install.rewrite_launcher(env, {**APP, "sandbox": None}, p) == rec
    b = _appimage(server, "Other-1.0-x86_64.AppImage", b"other")
    other = {**APP, "url": APP["url"] + "-other", "name": "Other"}
    for sbx, auto in ((gs, False), (None, True)):
        install.install(env, {**other, "sandbox": sbx}, b, "appimage", [b], portable=p)
        rec = install.rewrite_launcher(env, {**other, "autoUpdate": auto, "sandbox": None}, p)
        assert not rec.get("selfUpdating") and rec["current"]["path"].endswith("Other-1.0-x86_64.AppImage") and os.path.islink(rec["exec"])


# ---------------------------------------------------------------- a change to an installed app, its command link's place taken (CR1.3-46)

_CHANGES = {"its sandbox turned on": (None, "standard"), "its sandbox turned Off": ("standard", None), "its sandbox changed": ("standard", "strict")}


@linux_only
@pytest.mark.parametrize("on_path", [False, True], ids=["off the PATH", "on the PATH"])
@pytest.mark.parametrize("theirs", _THEIRS)
@pytest.mark.parametrize("change", list(_CHANGES))
def test_a_sandbox_change_is_made_whole_when_the_user_has_taken_the_command_links_place(env, server, tmp_path, monkeypatch, change, theirs, on_path):
    # CR1.3-46: an install checks the command link's place before it changes anything (CR1.3-15).
    # The launcher's rewrite -- a sandbox change from the Sandbox dialog or Install options, and the
    # startup pass -- did its steps in the old order: the launcher and the menu entry rewritten,
    # then the command link, and with something of the user's at that place it stopped there with
    # the error, its record not stored. Turned Off, the launcher was deleted and AppKata's own Open
    # still started it, by the record; turned on, the menu started the app sandboxed and Open
    # didn't. Checking first would leave the old launcher under the new choice, and the launcher is
    # the enforcement (R17.4), so the rewrite is made in full, without the command link, and the
    # record says why there is none. Afterward the launcher, the menu entry, the record and what
    # AppKata starts agree, the user's file is as it was, and the link comes once its place is free.
    from appkata_core import sandbox
    cmd, home, their_program = tmp_path / "cmd", tmp_path / "apps" / "demo-tool", tmp_path / "opt" / "their-tool"
    their_program.parent.mkdir()
    their_program.write_text("#!/bin/sh\necho theirs\n")
    their_program.chmod(0o755)
    if on_path:
        monkeypatch.setenv("PATH", f"{cmd}:{os.environ['PATH']}")
    before, after = (sandbox.resolve_template(t) if t else None for t in _CHANGES[change])
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    was = install.install(env, {**APP, "installVersion": "1.0", "sandbox": before}, a, "appimage", [a], portable=p)
    link, entry = cmd / "demo-tool", tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop"
    assert os.readlink(link) == was["exec"] and ("launcher" in was) is bool(before)
    link.unlink()
    if theirs == "a file":
        link.write_text("mine")
    else:
        link.symlink_to(their_program if theirs == "a link to their own program" else tmp_path / "gone" / "tool")
    kept_as = os.readlink(link) if link.is_symlink() else link.read_text()

    rec = install.rewrite_launcher(env, {**APP, "sandbox": after}, p)
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"])            # what was done is what is recorded
    launcher = home / "run"
    if after:
        assert rec["launcher"] == rec["exec"] == str(launcher) and rec["sandbox"] == sandbox.to_json(after)
        assert install.launcher_is_current(rec, {**APP, "sandbox": after}, p)               # the grant set chosen, enforced
    else:
        assert not os.path.lexists(launcher) and "launcher" not in rec and "sandbox" not in rec
        assert rec["exec"] == str(home / "DemoTool.AppImage") and _runs(rec["exec"]) == "1.0"
    assert os.access(rec["exec"], os.X_OK)                                                  # what AppKata's Open starts
    assert _menu_starts(_exec_words(_entry(entry)["Desktop Entry"]["Exec"])[1]) == rec["exec"]    # and what the menu starts
    assert (os.readlink(link) if link.is_symlink() else link.read_text()) == kept_as and str(link) not in rec["links"]
    assert rec["options"]["commandLink"] is True and rec["commandRefused"] == f"{link} is in the way: not one of this app's links (move it aside)"
    link.unlink()                                                                           # the place is free again
    rec = install.rewrite_launcher(env, {**APP, "sandbox": after}, p)
    assert "commandRefused" not in rec and os.readlink(link) == rec["exec"] and str(link) in rec["links"]
    assert install.uninstall(env, APP["url"], remove_sandbox=True) == []


@linux_only
@pytest.mark.parametrize("fails", ["the menu script", "the menu entry"])
@pytest.mark.parametrize("change", list(_CHANGES))
def test_a_sandbox_change_whose_menu_file_cant_be_written_leaves_the_app_as_it_was(env, server, tmp_path, change, fails):
    # #689's review, P4-B3: a sandbox change rewrites the launcher, the menu script and entry and
    # the command link, and stores the record last. With the sandbox turned Off and the entry's
    # write failing (a full disk), the launcher was gone (an Off removes it first) and the command
    # link too, the script ran the program, the entry still passed --appkata-menu, and the stored
    # record named the removed launcher, so Open started nothing; nothing repaired it. Only the
    # move back to an app's own updater's layout was taken back. Whatever step fails, the app is
    # put back as its stored record has it, as a failed update is (R4.6), and the error is raised
    # for the Sandbox dialog to say.
    from appkata_core import sandbox
    before, after = (sandbox.resolve_template(t) if t else None for t in _CHANGES[change])
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    was = install.install(env, {**APP, "installVersion": "1.0", "sandbox": before}, a, "appimage", [a], portable=p)
    assert os.readlink(tmp_path / "cmd" / "demo-tool") == was["exec"] and ("launcher" in was) is bool(before)
    kept = _left(tmp_path, env)
    script, entry = str(tmp_path / "data" / "menu" / was["id"]), str(tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop")
    full = {"the menu script": script, "the menu entry": entry}[fails]
    real = install._write_whole
    with pytest.MonkeyPatch.context() as m:
        m.setattr(install, "_write_whole", _failing_once(real, lambda path, data, mode: path == full))
        with pytest.raises(OSError, match="No space left on device"):
            install.rewrite_launcher(env, {**APP, "sandbox": after}, p)
    assert _changed(kept, _left(tmp_path, env)) == {}                    # the app as it was, every file and its record
    assert _menu_starts(script) == was["exec"] and os.access(was["exec"], os.X_OK)    # what the menu and Open start
    rec = install.rewrite_launcher(env, {**APP, "sandbox": after}, p)     # and the change, made again, is made
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"]) and ("launcher" in rec) is bool(after)
    assert os.readlink(tmp_path / "cmd" / "demo-tool") == rec["exec"] == _menu_starts(script) and os.access(rec["exec"], os.X_OK)
    assert ("--appkata-menu" in _exec_words(_entry(entry)["Desktop Entry"]["Exec"])) is bool(after)


def _full(entry, fails, failed):
    """install._write_whole, through which every file AppKata keeps for an app is written (P5-B3),
    failing as on a disk that stays full: every write, the menu entry's every time (its folder
    can't be written), or the menu entry's once and every one after it."""
    real = install._write_whole

    def write(path, data, mode):
        if fails == "every write" or path == entry or (failed and fails.endswith("then every write")):
            failed.append(path)
            raise OSError(28, "No space left on device")
        return real(path, data, mode)
    return write


_DISK_STAYS_FULL = ["every write", "the menu entry's, every time", "the menu entry's once, then every write"]


@linux_only
@pytest.mark.parametrize("fails", _DISK_STAYS_FULL)
@pytest.mark.parametrize("change", list(_CHANGES))
def test_a_sandbox_change_on_a_disk_that_stays_full_leaves_the_app_as_it_was(env, server, tmp_path, change, fails):
    # #689's review, P5-2: the take-back of a failed sandbox change (P4-B3) activated the stored
    # record again, writing the launcher, the menu script and the entry anew on the disk that had
    # just refused one. Where the failure lasts (a full disk, a quota, a folder that can't be
    # written) it failed at the same write and stopped: the command link, which an activation
    # removes first and makes last, was left removed under a record that named it, and a private
    # home the change made for an app that runs unsandboxed stayed (R17.13), while the toast and
    # R17.4 said the app was as it was. What the change replaces is kept beside it now, and
    # putting it back writes nothing.
    from appkata_core import sandbox
    before, after = (sandbox.resolve_template(t) if t else None for t in _CHANGES[change])
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    was = install.install(env, {**APP, "installVersion": "1.0", "sandbox": before}, a, "appimage", [a], portable=p)
    assert os.readlink(tmp_path / "cmd" / "demo-tool") == was["exec"] and ("launcher" in was) is bool(before)
    kept, failed = _left(tmp_path, env), []
    script, entry = str(tmp_path / "data" / "menu" / was["id"]), str(tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(install, "_write_whole", _full(entry, fails, failed))
        with pytest.raises(OSError, match="No space left on device") as e:
            install.rewrite_launcher(env, {**APP, "sandbox": after}, p)
    assert failed and _changed(kept, _left(tmp_path, env)) == {}        # every file, link, private home, and the record
    assert _menu_starts(script) == was["exec"] and os.access(was["exec"], os.X_OK)    # what the menu and Open start
    assert not isinstance(e.value, install.NotPutBack)                   # all of it put back, as the error says
    rec = install.rewrite_launcher(env, {**APP, "sandbox": after}, p)     # with room on the disk, the change is made
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"]) and ("launcher" in rec) is bool(after)
    assert os.readlink(tmp_path / "cmd" / "demo-tool") == rec["exec"] == _menu_starts(script) and os.access(rec["exec"], os.X_OK)


# What the user knows each of an app's paths as (install.NotPutBack's words), by its place under the test's folder
_PARTS = {os.path.join("apps", "demo-tool", "run"): "its launcher",
          os.path.join("data", "sandboxes", ".identity", "apps", "demo-tool"): "its launcher",
          os.path.join("data", "menu", "demo-tool"): "its app-menu entry",
          os.path.join("xdg", "applications", "appkata-demo-tool.desktop"): "its app-menu entry",
          os.path.join("cmd", "demo-tool"): "its command link",
          os.path.join("apps", "demo-tool", "DemoTool.AppImage"): "its stable name link",
          os.path.join("data", "sandboxes", "demo-tool"): "its private home",
          os.path.join("data", "sandboxes", ".owners", "demo-tool"): "its private home"}


@linux_only
@pytest.mark.parametrize("change", list(_CHANGES))
def test_a_sandbox_change_that_cant_be_put_back_names_what_isnt_as_it_was(env, server, tmp_path, monkeypatch, change):
    # #689's review, P5-2: where even putting a change back fails, the error says what isn't as
    # it was, and that is exactly what isn't, so the toast doesn't say the app runs as it did. Here
    # the file system makes no hard links, so what the change replaced is kept as its bytes and
    # written back, and the disk is full from the menu entry's write on.
    from appkata_core import sandbox
    before, after = (sandbox.resolve_template(t) if t else None for t in _CHANGES[change])
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    install.install(env, {**APP, "installVersion": "1.0", "sandbox": before}, a, "appimage", [a], portable=p)
    kept, failed = _left(tmp_path, env), []
    entry = str(tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop")

    def no_hard_links(*a, **k):
        raise OSError(1, "Operation not permitted")
    monkeypatch.setattr(os, "link", no_hard_links)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(install, "_write_whole", _full(entry, "the menu entry's once, then every write", failed))
        with pytest.raises(install.NotPutBack, match="No space left on device") as e:
            install.rewrite_launcher(env, {**APP, "sandbox": after}, p)
    changed = _changed(kept, _left(tmp_path, env))
    assert "<installs>" not in changed and changed                     # the record as it was; some file not
    assert sorted(e.value.left) == sorted({_PARTS[k] for k in changed})  # named, every one, and only those
    assert not [k for k in _left(tmp_path, env) if k.endswith(".was")]   # and nothing kept is left beside its place
    rec = install.rewrite_launcher(env, {**APP, "sandbox": after}, p)     # with room on the disk, the change is made
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"]) and ("launcher" in rec) is bool(after)
    assert os.readlink(tmp_path / "cmd" / "demo-tool") == rec["exec"] and os.access(rec["exec"], os.X_OK)


def _beside(tmp_path, env):
    """What a process stopped part-way leaves beside an app's files, of all _left lists: a hard link a
    sandbox change kept (`<path>.<pid>.was`) and a file a write hadn't finished (`<path>.<pid>.tmp`)."""
    return sorted(k for k in _left(tmp_path, env) if re.search(r"\.[0-9]+\.(was|tmp)$", k))


# The files of the test's sandboxed Demo Tool a sandbox change keeps aside, by their place under the test's folder
_KEPT = [os.path.join("apps", "demo-tool", "run"), os.path.join("data", "sandboxes", ".identity", "apps", "demo-tool"),
         os.path.join("data", "sandboxes", ".owners", "demo-tool"), os.path.join("data", "menu", "demo-tool"),
         os.path.join("xdg", "applications", "appkata-demo-tool.desktop")]


def _stopped_change(tmp_path, env, p, monkeypatch, gs):
    """A sandbox change to `gs` whose process stopped (killed, the power gone) once the change was
    written and before it dropped what it kept beside the app's files, and a write by another
    process stopped the same way beside each of them."""
    with monkeypatch.context() as m:
        m.setattr(install, "_drop_aside", lambda kept: None)
        install.rewrite_launcher(env, {**APP, "sandbox": gs}, p)
    for f in _KEPT:
        os.rename(tmp_path / f"{f}.{os.getpid()}.was", tmp_path / f"{f}.4241.was")       # that process's, not this one's
        open(tmp_path / f"{f}.4242.tmp", "w").close()


@linux_only
@pytest.mark.parametrize("home", [True, False], ids=["with its private home", "keeping its private home"])
def test_an_uninstall_removes_what_a_stopped_change_left_beside_the_apps_files(env, server, tmp_path, monkeypatch, home):
    # #689's review, P6-B2: a sandbox change keeps the files it replaces as hard links beside them
    # (<path>.<pid>.was) and drops them once it is written or put back. A process stopped between
    # the two left them, as a write stopped part-way leaves <path>.<pid>.tmp; the next change of
    # the app removed the .was, and an uninstall removed nothing but each file by its own name, so
    # the old menu script, the old entry (in the user's applications folder), the old identity
    # marker and the owner record (the app's URL) stayed for good, the private home gone or not.
    from appkata_core import sandbox
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    _stopped_change(tmp_path, env, p, monkeypatch, sandbox.resolve_template("strict"))
    left = _beside(tmp_path, env)
    assert len([k for k in left if k.endswith(".was")]) == len([k for k in left if k.endswith(".tmp")]) == 5, left
    assert install.uninstall(env, APP["url"], remove_sandbox=home) == []
    assert _beside(tmp_path, env) == []
    owner = tmp_path / "data" / "sandboxes" / ".owners" / "demo-tool"
    assert owner.exists() is not home                                   # the private home, kept or not, as asked


@linux_only
def test_the_sweep_removes_only_what_a_stopped_change_or_write_left_beside_an_apps_files(env, server, tmp_path, monkeypatch, caplog):
    # #689's review, P7-T1: the sweep removes <path>.<digits>.was and <path>.<digits>.tmp beside an
    # app's files and nothing else (R17.4). Every file the tests put beside them was of that shape
    # or matched none of its globs, so with the check of the name and the folder taken out every
    # test still passed. Here a file of each near shape is beside them too, with a folder and a
    # link to one of the shape, and what a stopped write left of an app AppKata didn't install:
    # AppKata's start removes the ten its stopped change left, keeps all of these and tries none.
    import logging
    from appkata_core import sandbox
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    _stopped_change(tmp_path, env, p, monkeypatch, sandbox.resolve_template("strict"))
    left = _beside(tmp_path, env)
    run, mine = str(tmp_path / _KEPT[0]), tmp_path / "mine"
    keep = [f"{run}.abc.was", f"{run}.1.2.tmp", f"{run}..tmp", f"{run}.-5.was", f"{run}.٣.was", f"{run}.5.was.d",
            f"{tmp_path / _KEPT[4]}.12.was.bak", str(tmp_path / "xdg" / "applications" / "appkata-other.desktop.4242.tmp")]
    for f in keep:
        open(f, "w").close()
    mine.mkdir()
    os.mkdir(f"{run}.77.was")                                           # a folder
    os.symlink(mine, f"{run}.88.tmp")                                   # and a link to one
    keep += [f"{run}.77.was", f"{run}.88.tmp"]
    caplog.set_level(logging.WARNING, logger="appkata.install")
    assert sorted(os.path.relpath(f, tmp_path) for f in install.sweep_left_beside(env)) == left and len(left) == 10
    assert [f for f in keep if not os.path.lexists(f)] == [] and caplog.text == ""
    assert sorted(_beside(tmp_path, env)) == sorted(os.path.relpath(f, tmp_path) for f in keep if re.search(r"\.[0-9]+\.(was|tmp)$", f))


@linux_only
@pytest.mark.parametrize("where", ["AppKata's start", "the change that kept it"])
def test_a_file_left_beside_an_apps_files_that_cant_be_removed_is_logged_with_why(env, server, tmp_path, monkeypatch, caplog, where):
    # #689's review, P7-B1a: a leftover beside an app's files that AppKata's start (or the app's
    # next change, or its uninstall) can't remove was logged by its path alone, at every start that
    # met it, and so was a file a sandbox change kept beside one and couldn't drop once it was
    # written: the App log never said why (R14.2), where the start's other steps say theirs.
    import logging
    from appkata_core import sandbox
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    start = where == "AppKata's start"
    if start:
        _stopped_change(tmp_path, env, p, monkeypatch, sandbox.resolve_template("strict"))
    stuck, real = str(tmp_path / f"{_KEPT[0]}.{4241 if start else os.getpid()}.was"), os.remove

    def remove(path, *a, **k):
        if str(path) == stuck:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **k)
    caplog.set_level(logging.WARNING, logger="appkata.install")
    with monkeypatch.context() as m:
        m.setattr(install.os, "remove", remove)
        if start:
            assert stuck not in install.sweep_left_beside(env) and len(_beside(tmp_path, env)) == 1
        else:
            install.rewrite_launcher(env, {**APP, "sandbox": sandbox.resolve_template("strict")}, p)
    assert f"couldn't remove {stuck}: Permission denied" in caplog.text
    assert install.sweep_left_beside(env) == [stuck] and _beside(tmp_path, env) == []     # gone once it can be


@linux_only
def test_a_sandbox_change_removes_what_one_stopped_part_way_left_beside_the_apps_files(env, server, tmp_path, monkeypatch):
    # #689's review, P6-B3: a sandbox change removes, before it keeps the app's files beside them,
    # what an earlier change or write stopped part-way left there (_keep_aside), and no test failed
    # with that removal taken out.
    from appkata_core import sandbox
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    _stopped_change(tmp_path, env, p, monkeypatch, sandbox.resolve_template("strict"))
    assert len(_beside(tmp_path, env)) == 10
    rec = install.rewrite_launcher(env, {**APP, "sandbox": sandbox.resolve_template("standard")}, p)
    assert _beside(tmp_path, env) == []                                 # none of it, and nothing of its own
    assert rec == json.loads(env.one("SELECT record FROM installs")["record"]) and rec["exec"] == rec["launcher"]
    assert install.launcher_is_current(rec, {**APP, "sandbox": sandbox.resolve_template("standard")}, p)


@linux_only
def test_a_failed_sandbox_change_puts_back_the_links_it_removed_or_moved(env, server, tmp_path):
    # #689's review, P6-B3: what a failed change put back by a link was untested: a link at the
    # place of one of the app's kept files (_keep_aside keeps it by its target, and _put_back makes
    # it again), as the user's own entry linked in for the app's; and the command link, which the
    # change pointed elsewhere. Here the sandbox is turned Off with the app menu turned off since
    # the install, so the change removes both menu links and points the command link at the
    # program, and then its record can't be stored.
    from dataclasses import replace
    from appkata_core import sandbox
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    was = install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    mine = tmp_path / "mine"
    mine.mkdir()
    for f in (tmp_path / "data" / "menu" / "demo-tool", tmp_path / "xdg" / "applications" / "appkata-demo-tool.desktop"):
        shutil.copy(f, mine / f.name)
        f.unlink()
        f.symlink_to(mine / f.name)
    cmd = tmp_path / "cmd" / "demo-tool"
    assert os.readlink(cmd) == was["launcher"]
    kept = _left(tmp_path, env)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(env, "x", _failing_once(env.x, lambda sql, *a: sql.startswith("UPDATE installs")))
        with pytest.raises(OSError, match="No space left on device") as e:
            install.rewrite_launcher(env, {**APP, "sandbox": None}, replace(p, app_menu=False))
    assert not isinstance(e.value, install.NotPutBack)                   # all of it put back, as the error says
    assert _changed(kept, _left(tmp_path, env)) == {}                    # the menu links and the command link too
    rec = install.rewrite_launcher(env, {**APP, "sandbox": None}, replace(p, app_menu=False))    # and then it is made
    assert os.readlink(cmd) == rec["exec"] != was["launcher"] and not os.path.lexists(tmp_path / "data" / "menu" / "demo-tool")


@linux_only
def test_a_failed_sandbox_change_removes_the_command_link_it_made(env, server, tmp_path, monkeypatch):
    # #689's review, P7-T3: a failed change puts back the links it removed or moved (P6-B3's test),
    # and removes a link it made where the stored record had none; with that removal taken out
    # every test still passed. Here the app's name was a command at its install, so it got no
    # command link (R4.3.1.3); that command is uninstalled since, so the sandbox change makes the
    # link, and then its record can't be stored. The link it made goes, as R17.4 has the app left
    # as it was: under a record that doesn't name it, nothing would remove it, at uninstall either.
    from appkata_core import sandbox
    system = tmp_path / "usr-bin"
    system.mkdir()
    (system / "demo-tool").write_text("#!/bin/sh\n")
    (system / "demo-tool").chmod(0o755)
    monkeypatch.setenv("PATH", f"{os.environ['PATH']}:{system}")
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    a = _appimage(server, "Tool-1.0-x86_64.AppImage", b"#!/bin/sh\necho 1.0\n")
    was = install.install(env, {**APP, "installVersion": "1.0", "sandbox": sandbox.resolve_template("standard")}, a, "appimage", [a], portable=p)
    cmd = tmp_path / "cmd" / "demo-tool"
    assert was["commandRefused"] and not os.path.lexists(cmd)
    (system / "demo-tool").unlink()                                     # the name is free now
    kept, made, real = _left(tmp_path, env), [], env.x

    def store(sql, *a, **k):
        if sql.startswith("UPDATE installs") and not made:
            made.append(os.path.islink(cmd))                            # the change has made its link by now
            raise OSError(28, "No space left on device")
        return real(sql, *a, **k)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(env, "x", store)
        with pytest.raises(OSError, match="No space left on device") as e:
            install.rewrite_launcher(env, {**APP, "sandbox": sandbox.resolve_template("strict")}, p)
    assert made == [True] and not isinstance(e.value, install.NotPutBack)
    assert _changed(kept, _left(tmp_path, env)) == {}                    # the link it made gone, and all else as it was
    rec = install.rewrite_launcher(env, {**APP, "sandbox": sandbox.resolve_template("strict")}, p)    # then it is made, link and all
    assert os.readlink(cmd) == rec["exec"] == rec["launcher"] and "commandRefused" not in rec


@linux_only
@pytest.mark.parametrize("kind", ["appimage", "tarball"])
def test_a_failed_move_back_to_the_fixed_name_that_cant_be_undone_is_named(env, server, tmp_path, monkeypatch, kind):
    # #689's review, P6-B3: turning the sandbox Off for an app that updates itself moves its current
    # version to the fixed name (R4.10.2) first; when a later step fails and the version can't be
    # moved back either, the error names it, so the toast doesn't say the app runs as it did
    # (R17.4), and no test failed with that taken out.
    from appkata_core import sandbox
    home = tmp_path / "apps" / "demo-tool"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"))
    gs = sandbox.resolve_template("standard")
    a = _version(server, kind, "1.0")
    install.install(env, {**APP, "installVersion": "1.0", "autoUpdate": True}, a, kind, [a], portable=p)
    install.rewrite_launcher(env, {**APP, "autoUpdate": True, "sandbox": gs}, p)
    a = _version(server, kind, "2.0")
    was = install.install(env, {**APP, "installVersion": "2.0", "sandbox": gs}, a, kind, [a], portable=p)
    fixed, before = str(home / ("DemoTool.AppImage" if kind == "appimage" else "app")), was["current"]["path"]
    with monkeypatch.context() as m:
        m.setattr(env, "x", _failing_once(env.x, lambda sql, *a: sql.startswith("UPDATE installs")))
        m.setattr(install.os, "replace", _failing_once(os.replace, lambda src, dst: (src, dst) == (fixed, before)))
        with pytest.raises(install.NotPutBack, match="No space left on device") as e:
            install.rewrite_launcher(env, {**APP, "autoUpdate": True, "sandbox": None}, p)
    assert os.path.lexists(fixed) and not os.path.lexists(before)        # the version is at the fixed name
    assert "the folder of its current version" in e.value.left, e.value.left


# ---------------------------------------------------------------- the program of an archive (CR1.3-17)

_ELF, _SCRIPT = b"\x7fELF\x02\x01\x01" + b"\0" * 57, b"#!/bin/sh\nexec true\n"

# Archives as their publishers lay them out: what is in them (a path, and its kind: an ELF, a script,
# or a text file's own content), the app's names (its own and its repository's), and the program.
_ARCHIVES = {
    # CR1.3-17: no file is named after the app, and Chromium's helpers sort first
    "VSCodium, unpacked flat": ({"chrome-sandbox": _ELF, "chrome_crashpad_handler": _ELF, "codium": _ELF,
                                 "bin/codium": _SCRIPT, "libffmpeg.so": _ELF, "resources/app/out/cli.js": None},
                                ["VSCodium", "vscodium"], "codium"),
    "its own .desktop file names it": ({"bin/zed": _SCRIPT, "libexec/zed-editor": _ELF, "share/applications/dev.zed.desktop":
                                        b"[Desktop Entry]\nType=Application\nName=Zed\nExec=env ZED_X=1 /opt/zed/libexec/zed-editor %U\n"},
                                       ["Zed", "zed"], "libexec/zed-editor"),
    "a compiled program before a script": ({"tool": _SCRIPT, "lib/tool": _ELF}, ["Tool", "tool"], "lib/tool"),
    "a helper sorts first and is never taken": ({"chrome-sandbox": _ELF, "chrome_crashpad_handler": _ELF, "x/editor": _ELF},
                                                ["Notes", "notes"], "x/editor"),
    "a program and its -bin": ({"firefox": _ELF, "firefox-bin": _ELF, "libxul.so": _ELF, "crashreporter": _ELF,
                                "updater": _ELF, "glxtest": _ELF}, ["Firefox", "firefox"], "firefox"),
    "an app with no repository": ({"aaa": _ELF, "sub/thingapp": _ELF}, ["Thing", ""], "sub/thingapp"),
    "nothing but its own program": ({"rg": _ELF, "doc/rg.1": None, "complete/rg.bash": None}, ["ripgrep", "ripgrep"], "rg"),
}


def _archive(folder, files):
    for path, body in files.items():
        p = folder / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body if body is not None else b"text\n")
        p.chmod(0o755 if body in (_ELF, _SCRIPT) else 0o644)


@linux_only
@pytest.mark.parametrize("archive", list(_ARCHIVES))
def test_the_program_of_an_archive_is_the_one_its_desktop_file_its_name_or_its_kind_says(tmp_path, archive):
    # CR1.3-17: by name alone, then by depth and alphabet, VSCodium's program was chrome-sandbox,
    # and the menu entry, the command link and the app's kind (R17.3.3) all took the helper. The
    # archive's own .desktop file names its program, a name the app's name holds counts, a compiled
    # program comes before a script, and a helper is never the program.
    files, names, program = _ARCHIVES[archive]
    _archive(tmp_path / "v", files)
    assert install._find_executable(str(tmp_path / "v"), names) == str(tmp_path / "v" / program)


@linux_only
def test_an_archive_with_nothing_but_helpers_has_no_program(tmp_path):
    _archive(tmp_path / "v", {"chrome-sandbox": _ELF, "chrome_crashpad_handler": _ELF, "libnss3.so": _ELF,
                              "libGLESv2.so.2": _ELF, "start.sh": _SCRIPT, "notes.desktop": b"[Desktop Entry]\nExec=notes\n"})
    with pytest.raises(install.InstallError, match="couldn't find the program"):
        install._find_executable(str(tmp_path / "v"), ["Notes", "notes"])


@linux_only
def test_what_an_archive_installs_starts_its_program_not_a_helper(env, server, tmp_path):
    # the whole road: the record, the menu entry and the command link start what was picked
    a = _tarball(server, "VSCodium-linux-x64-1.2.0.tar.gz", {"chrome-sandbox": 0o755, "chrome_crashpad_handler": 0o755,
                                                             "codium": 0o755, "resources/app/LICENSE.txt": 0o644})
    p = install.Portable(folder=str(tmp_path / "apps"), app_menu=True, stable_name=True,
                         command_dir=str(tmp_path / "cmd"), keep=0)
    rec = install.install(env, {**APP, "name": "VSCodium", "repo": "VSCodium/vscodium"}, a, "tarball", [a], portable=p)
    assert os.path.basename(rec["exec"]) == "codium" and _runs(rec["exec"]) == "codium"
    assert _runs(str(tmp_path / "cmd" / "vscodium")) == "codium"
    entry = _entry(tmp_path / "xdg" / "applications" / "appkata-vscodium.desktop")
    assert _runs(_exec_words(entry["Desktop Entry"]["Exec"])[1]) == "codium"


# ---------------------------------------------------------------- Windows' "Installs to" for an installed app (CR1.8-36)

@pytest.mark.parametrize("scope", ["me", "everyone"])
def test_install_options_on_windows_show_the_folder_an_installed_app_is_in(tmp_path, monkeypatch, scope):
    # CR1.8-36: since CR1.3-12 an installed app stays in the folder it is in when the install folder
    # setting changes (R4.3.1), and Linux's "Installs to" said so; Windows' read Settings' two folders,
    # so it named a folder the app isn't in and won't go to. It reads the app's own now, for the
    # scope it is installed for. The other scope is a move, a new install (R15.4.1), and goes where
    # Settings says: the backend's options had given it the app's folder too, so an app moved to
    # Everyone would have been installed in the user's own folder.
    pytest.importorskip("PySide6")                              # the backend is Qt's; the Windows run has none
    from appkata_core import channels, platform, sync
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from appkata.backend import Backend
    be = Backend(db_path=str(tmp_path / "appkata.db"), heal=False)
    for module in (platform, install):
        monkeypatch.setattr(module, "OS", "windows")
    assets = [{"name": "Demo-1.0-win-x64.zip", "url": "https://example.org/Demo-1.0-win-x64.zip", "size": 1000}]
    monkeypatch.setattr(sync, "ensure_assets", lambda db, http, url, version: {"assets": assets})
    monkeypatch.setattr(channels, "enabled", lambda: False)
    monkeypatch.setattr(be, "_app", lambda url: {"url": APP["url"], "name": "Demo", "installed": "1.0", "version": "1.0", "updateTo": ""})
    settings = {"me": str(tmp_path / "now" / "me"), "everyone": str(tmp_path / "now" / "everyone")}
    be._prefs["installDir"], be._prefs["installDirEveryone"] = settings["me"], settings["everyone"]

    assert be.planFor(APP["url"])["windows"] == {"scope": "me", "motw": False, "folderMe": settings["me"],
                                                 "folderEveryone": settings["everyone"]}        # not installed: Settings'
    was = str(tmp_path / "then" / scope)                                                        # Settings' when it was installed
    rec = {"current": {"version": "1.0", "path": os.path.join(was, "demo", "1.0"), "exec": "1.0\\Demo.exe"},
           "target": os.path.join(was, "demo"), "root": was, "scope": scope, "links": [], "files": []}
    env = DB(str(tmp_path / "appkata.db"))
    env.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
          (APP["url"], "Demo", "1.0", "zip", json.dumps(rec), "2026-11-24T00:00:00Z"))
    other = "everyone" if scope == "me" else "me"
    plan = be.planFor(APP["url"])["windows"]
    assert plan["scope"] == scope
    assert plan["folderMe" if scope == "me" else "folderEveryone"] == was                      # where it is
    assert plan["folderMe" if other == "me" else "folderEveryone"] == settings[other]          # where a move goes
    assert be._app_options(APP["url"]).root == was
    assert be._app_options(APP["url"], {"scope": other}).root == settings[other]               # what the move installs into


# ---------------------------------------------------------------- a release's own text as a part of a path (CR1.3-8)

def _own(tmp_path, env, app_id="demo-tool"):
    """What an install changed that isn't the app's own: every difference `_left` sees from before
    it, but the app's folder, its downloads, its command link (in the tests' `cmd`), its menu
    entry with its script, and its row. Returns a function to call after it."""
    before = _left(tmp_path, env)
    own = tuple(os.path.join(*p, "") for p in (("apps", app_id), ("data", "downloads", app_id), ("cmd", app_id),
                                               ("data", "menu", app_id), ("xdg", "applications", f"appkata-{app_id}.desktop")))

    def others():
        return {k: v for k, v in _changed(before, _left(tmp_path, env)).items()
                if k != "<installs>" and not (k + os.sep).startswith(own)}
    return others


# where each name leads from the download folder (<data>/downloads/<app>/) and from the app's
# folder (<apps>/<app>/), which are at different depths: {how the release names its file: the name}
_PATH_NAMES = {"three folders up": "../../../{}", "two folders up": "../../{}", "another app's folder": "../other-app/{}",
               "an absolute path": "{abs}", "a path that comes back": "x/../{}", "in a folder": "sub/{}"}


@linux_only
@pytest.mark.parametrize("kind", ["appimage", "tarball", "a self-updating appimage"])
@pytest.mark.parametrize("named", list(_PATH_NAMES))
def test_a_release_file_named_as_a_path_is_kept_under_its_last_part_in_the_apps_own_folders(env, server, tmp_path, named, kind):
    # CR1.3-8: the release's name for its file was joined to the download folder and to the app's
    # folder as it came. `../../../victim.tar.gz` was downloaded over the user's file three folders
    # up; as an AppImage it was then moved to another depth, where a missing folder made the
    # install fail and the failure deleted what the download had just replaced, and an existing one
    # got the program, executable, outside the app's folder; `/...` dropped AppKata's folder.
    file = "Victim-1.2.0-x86_64.AppImage" if "appimage" in kind else "victim-1.2.0-linux-x86_64.tar.gz"
    theirs = [tmp_path / file, tmp_path / "apps" / file, tmp_path / "apps" / "other-app" / file,
              tmp_path / "data" / "downloads" / "other-app" / file, tmp_path / "data" / file]
    for f in theirs:                    # the user's, and another app's, wherever such a name leads
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("theirs")
    if "appimage" in kind:
        a = _appimage(server, "served.AppImage", b"\x7fELF the release's")
    else:
        a = _tarball(server, "served.tar.gz", {"tool-1.2.0/tool": 0o755})
    a = Asset(_PATH_NAMES[named].format(file, abs=str(theirs[0])), a.url)
    others = _own(tmp_path, env)
    app = {**APP, "autoUpdate": True} if kind.startswith("a self-updating") else APP
    rec = install.install(env, app, a, kind.split()[-1], [a],
                          portable=install.Portable(folder=str(tmp_path / "apps"), app_menu=False, command_dir=""))
    assert others() == {} and [f.read_text() for f in theirs] == ["theirs"] * len(theirs)
    folder = tmp_path / "apps" / "demo-tool"
    assert os.path.dirname(rec["current"]["path"]) == str(folder) and _inside(rec["exec"], folder)
    if kind == "appimage":                                      # under the name's last part (R4.3.1)
        assert os.path.basename(rec["current"]["path"]) == file
    assert _downloads() == [str(theirs[3])]                     # nothing of this app's, and the other app's as it was
    assert env.one("SELECT asset FROM installs")["asset"] == a.name        # the release's own name, as its checksums name it


@pytest.mark.parametrize("named", list(_PATH_NAMES) + ["three folders up, by backslashes"])
def test_a_download_named_as_a_path_that_fails_its_checksum_is_deleted_where_it_was_downloaded(env, server, tmp_path, named):
    # CR1.3-8, the failure's side (R4.8.2, as it read then: "A complete file that fails its checksum or its install
    # is deleted"): the file deleted was the one the release's name led to. On every system, so
    # Windows' run shows it with its own separator; the backslashes are one file's name on Linux.
    root, base = server
    (root / "served.AppImage").write_bytes(b"tampered")
    file = "Victim-1.2.0-x86_64.AppImage"
    theirs = [tmp_path / file, tmp_path / "apps" / file, tmp_path / "apps" / "other-app" / file, tmp_path / "data" / file]
    for f in theirs:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("theirs")
    form = _PATH_NAMES.get(named) or "..\\..\\..\\{}"
    a = Asset(form.format(file, abs=str(theirs[0])), base + "/served.AppImage", digest="sha256:" + hashlib.sha256(b"original").hexdigest())
    with pytest.raises(install.InstallError, match="doesn't match its checksum"):
        install.install(env, APP, a, "appimage", [a])
    assert [f.read_text() for f in theirs] == ["theirs"] * len(theirs)
    assert _downloads() == [] and not (tmp_path / "apps" / "demo-tool").exists()


def test_appkatas_own_setup_named_as_a_path_waits_in_the_updates_folder(env, server, tmp_path, monkeypatch):
    # CR1.3-8, AppKata's own update on Windows (R2.11.5): the setup that waits for the restart was
    # moved to the updates folder joined with the release's name, and run from there with the
    # user's rights or an administrator's. Windows' road, on any system.
    from appkata_core import windows
    monkeypatch.setattr(install, "OS", "windows")
    monkeypatch.setattr(windows, "authenticode", lambda path: ("NotSigned", ""))
    root, base = server
    (root / "served.exe").write_bytes(b"MZ the new setup")
    theirs = [tmp_path / "AppKata-Setup.exe", tmp_path / "data" / "AppKata-Setup.exe"]     # two up from the updates folder,
    for f in theirs:                                                                    # and from the download's
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("theirs")
    a = Asset("../../AppKata-Setup.exe", base + "/served.exe")
    (root / "sums").write_text(hashlib.sha256(b"MZ the new setup").hexdigest() + "  ../../AppKata-Setup.exe\n")     # verified, as R2.11.5 asks of it
    rec = install.install(env, {**APP, "selfSetup": True}, a, "exe", [a, Asset("SHA256SUMS", base + "/sums")])
    assert rec["pendingSetup"] == str(tmp_path / "data" / "updates" / "AppKata-Setup.exe")
    assert open(rec["pendingSetup"], "rb").read() == b"MZ the new setup" and [f.read_text() for f in theirs] == ["theirs"] * 2
    assert os.listdir(tmp_path / "data" / "updates") == ["AppKata-Setup.exe"] and _downloads() == []


_FILE_NAMES = [     # (the release's name for its file, the name it is kept under: None = refused), on (which systems)
    ("Tool-1.2.0-x86_64.AppImage", "Tool-1.2.0-x86_64.AppImage", "both"),
    ("My Tool (1.2).tar.gz", "My Tool (1.2).tar.gz", "both"),
    ("日本語アプリ-1.0.AppImage", "日本語アプリ-1.0.AppImage", "both"),
    ("../../../victim.tar.gz", "victim.tar.gz", "both"),
    ("/etc/victim.tar.gz", "victim.tar.gz", "both"),
    ("..\\..\\..\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\x.exe", "x.exe", "both"),
    ("C:\\Users\\Public\\x.exe", "x.exe", "both"),
    ("\\\\server\\share\\x.exe", "x.exe", "both"),
    ("a/b\\c/..\\x.zip", "x.zip", "both"),
    ("", None, "both"), (".", None, "both"), ("..", None, "both"), ("../..", None, "both"), ("tool/", None, "both"),
    ("tool\\", None, "both"), ("/", None, "both"),
    (".AppImage", None, "both"), ("../.hidden.tar.gz", None, "both"), ("...", None, "both"),
    ("tool\n.AppImage", None, "both"), ("tool\x00.AppImage", None, "both"), ("tool\x7f.zip", None, "both"),
    ("C:x.exe", None, "windows"), ("x.exe:stream", None, "windows"), ("con.exe", None, "windows"), ("NUL", None, "windows"),
    ("x/COM1.zip", None, "windows"), ("tool.exe.", None, "windows"), ("tool.exe ", None, "windows"), ("a<b>.zip", None, "windows"),
    ('a"b.zip', None, "windows"), ("a|b.zip", None, "windows"), ("a?.zip", None, "windows"), ("a*.zip", None, "windows"),
]


@pytest.mark.parametrize("system", ["linux", "windows"])
@pytest.mark.parametrize("name,kept,on", _FILE_NAMES, ids=[repr(n) for n, _, _ in _FILE_NAMES])
def test_the_one_file_name_a_release_file_is_kept_under(monkeypatch, name, kept, on, system):
    # R4.8.2: the part after the last / or \ (on every system), refused when that is no file's name
    # here. What Windows alone refuses is a name on Linux, where a release's Linux file may hold it.
    monkeypatch.setattr(install, "OS", system)
    if kept is None and on in ("both", system):
        with pytest.raises(install.InstallError, match="has a name that can't be used .*nothing was installed"):
            install._file_name(name)
    else:
        got = install._file_name(name)
        assert got == (kept or name.rsplit("/", 1)[-1]) and "/" not in got and "\\" not in got


def test_a_release_whose_file_has_no_usable_name_is_refused_before_anything_is_downloaded(env, server, tmp_path):
    a = _appimage(server, "served.AppImage")
    others = _own(tmp_path, env)
    with pytest.raises(install.InstallError, match="has a name that can't be used"):
        install.install(env, APP, Asset("../..", a.url), "appimage", [a])
    assert others() == {} and _downloads() == [] and not (tmp_path / "apps").exists()
    assert not (tmp_path / "data" / "downloads").exists() and env.one("SELECT * FROM installs") is None


@pytest.mark.parametrize("name", ["../x-1.0.AppImage", "/x-1.0.AppImage", "sub/x-1.0.AppImage", "..", ".", ""])
def test_no_name_is_joined_to_a_folder_unless_it_names_a_file_in_it(tmp_path, name):
    # the check at the place of use: whatever cleans a name where it comes in, a path that isn't
    # directly in its folder is refused before anything is written, moved or deleted there
    folder = tmp_path / "apps" / "demo-tool"
    with pytest.raises(install.InstallError, match="isn't a name in"):
        install._in_folder(str(folder), name)
    assert install._in_folder(str(folder), "x-1.0.AppImage") == str(folder / "x-1.0.AppImage")
    if "x-1.0" in name:                 # and _place, given a path for the release's file name
        file = tmp_path / "downloaded"
        file.write_bytes(b"\x7fELF")
        with pytest.raises(install.InstallError, match="isn't a name in"):
            install._place("appimage", str(file), APP, str(folder), "1.0", name)
        assert file.read_bytes() == b"\x7fELF" and os.listdir(folder) == [] and os.listdir(tmp_path / "apps") == ["demo-tool"]


# ---------------------------------------------------------------- a release's version as a part of a path (CR1.3-9)

def _other_app(env, server, p):
    """Another app in the same install folder, installed and running."""
    b = _tarball(server, "other-1.0.tar.gz", {"other-1.0/other": 0o755})
    rec = install.install(env, {**APP, "url": APP["url"] + "-other", "name": "Other", "repo": "demo/other", "installVersion": "1.0"},
                          b, "tarball", [b], portable=p)
    assert _runs(rec["exec"]) == "other-1.0/other"
    return rec


@linux_only
@pytest.mark.parametrize("version", ["..", ".", "...", ".hidden", "../.."])
def test_a_release_whose_version_is_dots_gets_a_folder_in_the_apps_own_and_takes_no_other_apps(env, server, tmp_path, version):
    # CR1.3-9: R4.3.1 unpacks an archive "into a folder named after its version", and the name kept
    # the version's dots: for `..` that folder was the install folder itself, with every app in it,
    # and for `.` the app's own, with its kept versions. A version is whatever the host that
    # answers as the forge sends. The app is installed all the same, in a folder of its own.
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"), keep=2)
    other = _other_app(env, server, p)
    a = _version(server, "tarball", "1.0")
    install.install(env, {**APP, "installVersion": "1.0"}, a, "tarball", [a], portable=p)
    others = _own(tmp_path, env)
    a = _tarball(server, "tool-next.tar.gz", {"tool-next/tool": 0o755})
    rec = install.install(env, {**APP, "installVersion": version}, a, "tarball", [a], portable=p)
    home = tmp_path / "apps" / "demo-tool"
    assert others() == {} and _runs(other["exec"]) == "other-1.0/other"
    assert os.path.dirname(rec["current"]["path"]) == str(home) and not os.path.basename(rec["current"]["path"]).startswith(".")
    assert rec["current"]["version"] == version and _runs(rec["exec"]) == "tool-next/tool" == _runs(tmp_path / "cmd" / "demo-tool")
    assert [k["version"] for k in rec["kept"]] == ["1.0"] and os.path.isdir(rec["kept"][0]["path"])      # its kept version too
    back = install.switch_to(env, dict(APP), "1.0", p)                      # which it goes back to, and returns from
    assert _runs(back["exec"]) == "tool-1.0/tool" and [k["version"] for k in back["kept"]] == [version]
    assert _runs(install.switch_to(env, dict(APP), version, p)["exec"]) == "tool-next/tool"
    assert install.uninstall(env, APP["url"]) == [] and not os.path.lexists(home)
    assert others() == {} and _runs(other["exec"]) == "other-1.0/other"


@pytest.mark.parametrize("system", ["linux", "windows"])
def test_a_version_is_always_one_plain_name_in_the_apps_folder(monkeypatch, system):
    # the class, for whatever a version holds: never empty, `.` or `..`, never a hidden name, never
    # a path; and the versions people release are named as they were
    import itertools
    from appkata_core import sandbox
    monkeypatch.setattr(install, "OS", system)
    for v, name in (("2.1", "2.1"), ("1.0-beta+3", "1.0-beta+3"), ("v2", "v2"), ("nightly/2026 11", "nightly_2026_11"),
                    ("", "unknown"), ("..", "_.."), (".", "_."), ("...", "_..."), (".5", "_.5"), ("../..", "_.._.."),
                    ("/", "_"), ("\\", "_"), ("日本", "_")):
        assert install._safe(v) == (name if system == "linux" or not name.endswith(".") else name.rstrip(".") + "_"), v
    folder = os.path.join(os.path.abspath(os.sep), "apps", "demo-tool")
    for v in ("".join(c) for n in range(6) for c in itertools.product("./\\ a_", repeat=n)):
        s = install._safe(v)
        assert s and s not in (".", "..") and not s.startswith(".") and "/" not in s and "\\" not in s, (v, s)
        assert os.path.dirname(install._in_folder(folder, s)) == folder, (v, s)
        assert system != "windows" or s[-1] not in ". ", (v, s)
        assert os.path.dirname(sandbox.extracted_dir(folder, v)) == folder                # an extracted AppImage's folder
        name = install._appimage_name("Tool.AppImage", v)                       # and an AppImage's own file
        assert os.path.dirname(install._in_folder(folder, name)) == folder and name.startswith("Tool"), (v, name)


def test_no_version_is_placed_in_a_folder_that_isnt_in_the_apps_own(tmp_path, monkeypatch):
    # the check at the place of use (_in_folder), should a version's name ever come out as a path
    folder, file = tmp_path / "apps" / "demo-tool", tmp_path / "downloaded.tar.gz"
    (tmp_path / "apps" / "other-app" / "1.0").mkdir(parents=True)
    file.write_bytes(b"an archive")
    for name in ("..", ".", "../other-app", "/x", "a/b"):
        monkeypatch.setattr(install, "_safe", lambda v, name=name: name)
        with pytest.raises(install.InstallError, match="isn't a name in"):
            install._place("tarball", str(file), APP, str(folder), "1.0", "tool.tar.gz")
        assert os.listdir(folder) == [] and os.listdir(tmp_path / "apps" / "other-app") == ["1.0"] and file.exists()


# ---------------------------------------------------------------- the file AppKata names after an app (CR1.3-39)

@linux_only
@pytest.mark.parametrize("name", ["日本語アプリ", "Приложение", "Εφαρμογή", "…", "!!!", ""])
def test_an_app_whose_name_has_no_ascii_letter_or_digit_gets_its_id_in_the_file_named_after_it(env, server, tmp_path, name):
    # CR1.3-39: the stable name (R4.3.1.2) and the one file of an app that updates itself (R4.10.2)
    # are the app's name without what isn't an ASCII letter or digit, which for such a name is
    # nothing: the file was `.AppImage`, hidden and nameless. The whole road of that name: the
    # fixed layout, AppKata's own update into versions with the stable link, and back.
    from appkata_core import sandbox
    app, gs = {**APP, "name": name}, sandbox.resolve_template("standard")
    home, cmd = tmp_path / "apps" / "app", tmp_path / "cmd"
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd))
    a = _version(server, "appimage", "1.0")
    rec = install.install(env, {**app, "installVersion": "1.0", "autoUpdate": True}, a, "appimage", [a], portable=p)
    assert rec["id"] == "app" and os.listdir(home) == ["app.AppImage"]                    # it updates itself: one file
    assert rec["current"]["path"] == rec["exec"] == str(home / "app.AppImage") and open(rec["exec"], "rb").read() == b"1.0"
    install.rewrite_launcher(env, {**app, "autoUpdate": True, "sandbox": gs}, p)        # sandboxed, so AppKata updates it
    a = _version(server, "appimage", "2.0")
    rec = install.install(env, {**app, "installVersion": "2.0", "sandbox": gs}, a, "appimage", [a], portable=p)
    assert os.readlink(home / "app.AppImage") == "Tool-2.0-x86_64.AppImage" and str(home / "app.AppImage") in rec["links"]
    assert [os.path.basename(k["path"]) for k in rec["kept"]] == ["app-1.0.AppImage"]
    assert not [n for n in os.listdir(home) if n.startswith(".")]
    rec = install.rewrite_launcher(env, {**app, "autoUpdate": True, "sandbox": None}, p)       # Off: it updates itself again
    assert os.listdir(home) == ["app.AppImage"] and not os.path.islink(home / "app.AppImage")
    assert rec["current"]["path"] == rec["exec"] == str(home / "app.AppImage") and open(rec["exec"], "rb").read() == b"2.0"
    # a second such app has its own id, and its own name
    b = _appimage(server, "Other-1.0-x86_64.AppImage", b"other")
    other = install.install(env, {**app, "url": APP["url"] + "-other", "name": "別のアプリ"}, b, "appimage", [b], portable=p)
    assert other["id"] == "app-2" and other["exec"] == str(tmp_path / "apps" / "app-2" / "app-2.AppImage")
    assert os.readlink(other["exec"]) == "Other-1.0-x86_64.AppImage"
    assert install.uninstall(env, APP["url"]) == [] and install.uninstall(env, APP["url"] + "-other") == []
    assert not os.path.lexists(home) and not os.path.lexists(tmp_path / "apps" / "app-2")


def test_the_file_named_after_an_app_has_its_names_ascii_letters_and_digits_or_its_id():
    folder = os.path.join("apps", "app-2")
    for name, stem in (("LocalSend", "LocalSend"), ("Demo Tool", "DemoTool"), ("日本 App 2", "App2"), ("7-Zip", "7Zip"),
                       ("日本語アプリ", "app-2"), ("", "app-2"), ("..", "app-2"), ("/", "app-2")):
        assert install._file_stem({"name": name}, folder) == stem


# ---------------------------------------------------------------- a version named as what AppKata keeps in the app's folder (CR1.3-47)

@linux_only
@pytest.mark.parametrize("sandboxed", [False, True], ids=["unsandboxed", "sandboxed"])
@pytest.mark.parametrize("version", ["current", "run", "Current", "RUN"])
def test_a_release_whose_version_is_a_name_appkata_keeps_in_the_apps_folder_is_installed_beside_it(env, server, tmp_path, version, sandboxed):
    # CR1.3-47: an archive's version gets a folder named after it (R4.3.1), beside the `current`
    # link (R4.3.1.2) and a sandboxed app's launcher, `run` (R17.4). A release whose version was
    # the word "current" asked for its folder at the link's own place, and one named "run" at the
    # launcher's: neither could be installed, and "run" installed unsandboxed couldn't be
    # sandboxed after. It gets `_` before it, as a version of dots does (CR1.3-9), and is a
    # version like any other from there: kept, gone back to, removed.
    from appkata_core import sandbox
    app = {**APP, **({"sandbox": sandbox.resolve_template("standard")} if sandboxed else {})}
    home, cmd, folder = tmp_path / "apps" / "demo-tool", tmp_path / "cmd", "_" + version
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(cmd), keep=2)
    a = _version(server, "tarball", "1.0")
    install.install(env, {**app, "installVersion": "1.0"}, a, "tarball", [a], portable=p)
    a = _tarball(server, "tool-next.tar.gz", {"tool-next/tool": 0o755})
    rec = install.install(env, {**app, "installVersion": version}, a, "tarball", [a], portable=p)

    def whole(rec):
        assert (rec["current"]["version"], rec["current"]["path"]) == (version, str(home / folder))
        assert os.readlink(home / "current") == folder and _runs(home / "current" / "tool-next" / "tool") == "tool-next/tool"
        assert (rec.get("launcher") == str(home / "run")) is sandboxed and os.path.isfile(home / "run") is sandboxed
        if sandboxed:
            assert rec["exec"] == rec["launcher"] and install.launcher_is_current(rec, app, p)
        else:
            assert _runs(rec["exec"]) == "tool-next/tool" == _runs(cmd / "demo-tool")
        assert rec == json.loads(env.one("SELECT record FROM installs")["record"])
    whole(rec)
    assert [k["version"] for k in rec["kept"]] == ["1.0"]
    a = _version(server, "tarball", "2.0")                      # kept through the next update, and gone back to
    rec = install.install(env, {**app, "installVersion": "2.0"}, a, "tarball", [a], portable=p)
    assert [(k["version"], k["path"]) for k in rec["kept"]] == [(version, str(home / folder)), ("1.0", str(home / "1.0"))]
    assert os.readlink(home / "current") == "2.0" and os.path.isdir(home / folder)
    whole(install.switch_to(env, dict(app), version, p))
    if not sandboxed:                                           # and an app installed unsandboxed can be sandboxed after
        gs = sandbox.resolve_template("standard")
        rec = install.rewrite_launcher(env, {**APP, "sandbox": gs}, p)
        assert rec["launcher"] == str(home / "run") and os.path.isfile(home / "run") and os.path.isdir(home / folder)
    assert install.uninstall(env, APP["url"], remove_sandbox=True) == [] and not os.path.lexists(home)


@pytest.mark.parametrize("system", ["linux", "windows"])
def test_the_folder_a_version_is_unpacked_into(monkeypatch, system):
    # the version as a name (CR1.3-9), and never one AppKata keeps there itself, in any case
    # (Windows compares names without it, R15.16)
    monkeypatch.setattr(install, "OS", system)
    for version, folder in (("2.1", "2.1"), ("1.0-beta+3", "1.0-beta+3"), (".5", "_.5"), ("", "unknown"),
                            ("current", "_current"), ("run", "_run"), ("Current", "_Current"), ("RUN", "_RUN"),
                            ("currents", "currents"), ("current.1", "current.1"), ("rerun", "rerun"), ("app", "app"),
                            ("2.0.new", "2.0.new_"), ("2.0.old", "2.0.old_"), ("2.0.OLD", "2.0.OLD_"), ("run.new", "run.new_"),
                            ("new", "new"), ("2.0.newer", "2.0.newer"), ("2.0-old", "2.0-old"), ("current.old", "current.old_")):
        assert install._version_folder(version) == folder
        made = [folder + end for end in install._KEPT_ENDS]                 # what placing it makes beside it
        assert not [v for v in ("2.0", "2.0.new", "2.0.old", "run", "current", version) if install._version_folder(v) in made]
    kept = [n.lower() for n in install._KEPT_NAMES]
    assert all(install._version_folder(v).lower() not in kept for v in install._KEPT_NAMES + ("CURRENT", "Run", "current ", " run"))


# ---------------------------------------------------------------- a version named as a folder AppKata makes while placing one

@linux_only
@pytest.mark.parametrize("fails", [False, True], ids=["the install succeeds", "the install fails"])
@pytest.mark.parametrize("state", ["in use", "kept"])
@pytest.mark.parametrize("end", [".new", ".old", ".NEW"])
def test_installing_a_version_never_removes_one_named_as_its_staging_or_set_aside_folder(env, server, tmp_path, end, state, fails):
    # Found beside CR1.3-47, in the same family: a version's folder at a name AppKata uses itself.
    # Placing 2.0 unpacks it in `2.0.new`, after removing what is there, and sets what is at `2.0`
    # aside in `2.0.old`, after removing what is there: a version named 2.0.new or 2.0.old was
    # deleted by an install of 2.0, the one in use too, and whether or not the install succeeded
    # (R4.6 keeps the installed version until the new one is in place).
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"), keep=3)
    home, odd = tmp_path / "apps" / "demo-tool", "2.0" + end
    for v in (odd, "3.0")[:2 if state == "kept" else 1]:
        a = _tarball(server, f"tool-{v}.tar.gz", {f"tool-{v}/tool": 0o755})
        was = install.install(env, {**APP, "installVersion": v}, a, "tarball", [a], portable=p)
    its = next(k["path"] for k in [was["current"]] + was["kept"] if k["version"] == odd)
    before = _left(tmp_path, env)
    if fails:
        (server[0] / "tool-2.0.tar.gz").write_bytes(b"not an archive")
        a = Asset("tool-2.0.tar.gz", server[1] + "/tool-2.0.tar.gz")
        with pytest.raises(tarfile.ReadError):
            install.install(env, {**APP, "installVersion": "2.0"}, a, "tarball", [a], portable=p)
        assert _changed(before, _left(tmp_path, env)) == {}
        assert _runs(was["exec"]) == f"tool-{was['current']['version']}/tool"
    else:
        a = _tarball(server, "tool-2.0.tar.gz", {"tool-2.0/tool": 0o755})
        rec = install.install(env, {**APP, "installVersion": "2.0"}, a, "tarball", [a], portable=p)
        assert _runs(rec["exec"]) == "tool-2.0/tool" and odd in [k["version"] for k in rec["kept"]]
        back = install.switch_to(env, dict(APP), odd, p)
        assert back["current"]["path"] == its and _runs(back["exec"]) == f"tool-{odd}/tool"
    assert os.path.isfile(os.path.join(its, f"tool-{odd}", "tool"))


# ---------------------------------------------------------------- two versions whose names in a path are one (R4.3.1; CR1.3-52)
# How it slipped past: every test's versions were numbers, which are their own names. A version is
# the release author's text, and its name in a path isn't the version: the characters a path can't
# hold become `_`, and a name AppKata keeps for itself gets a `_` of its own (CR1.3-9, CR1.3-47).
_ONE_FOLDER = [("1.0 beta", "1.0_beta"), ("1.0_beta", "1.0 beta"), ("1.0 beta", "1.0_beta", "1.0/beta"), ("2.0~rc1", "2.0_rc1", "2.0 rc1"),
               ("current", "_current"), ("_current", "Current", "current"), ("run", "_run"), ("..", "_.."), ("2.0.old", "2.0.old_"),
               ("2.0.new_", "2.0.new"), ("1.0_beta", "1.0 beta", "1.0_beta_2"), ("1.0_beta_2", "1.0 beta", "1.0_beta")]


@linux_only
@pytest.mark.parametrize("kind", ["tarball", "appimage"])
@pytest.mark.parametrize("versions", _ONE_FOLDER, ids=[" then ".join(v) for v in _ONE_FOLDER])
def test_versions_whose_names_in_a_path_are_one_each_keep_a_place_of_their_own(env, server, tmp_path, versions, kind):
    """R4.3.1.5: "AppKata keeps up to *N* previous versions ... A kept version reinstalls instantly".
    The later of two such versions was placed where the earlier was, which was then gone, and no
    longer kept: installing 1.0_beta over 1.0 beta left nothing to go back to."""
    nothing = _left(tmp_path, env)
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"), keep=3)
    cmd, says = tmp_path / "cmd" / "demo-tool", {}

    def release(v, again=""):
        """Version `v` as its release has it: under one file name for every version, as many projects do."""
        i = f"{versions.index(v)}{again}"
        (server[0] / i).mkdir(exist_ok=True)
        if kind == "appimage":
            a = _appimage(server, f"{i}/Tool-x86_64.AppImage", f"#!/bin/sh\necho {i}\n".encode())
            says[v] = i
        else:
            a = _tarball(server, f"{i}/tool-linux-x86_64.tar.gz", {f"tool-{i}/tool": 0o755})
            says[v] = f"tool-{i}/tool"
        return Asset(a.name.split("/")[1], a.url)

    for n, v in enumerate(versions):
        a = release(v)
        rec = install.install(env, {**APP, "installVersion": v}, a, kind, [a], portable=p)
        assert _runs(cmd) == says[v] and rec["current"]["version"] == v
        assert [k["version"] for k in rec["kept"]] == list(reversed(versions[:n])) == install.kept_versions(env, APP["url"])
    places = {k["version"]: k["path"] for k in [rec["current"]] + rec["kept"]}
    assert len(set(places.values())) == len(versions) and all(os.path.dirname(x) == str(tmp_path / "apps" / "demo-tool") for x in places.values())
    for v in versions:                                  # each one is there to go back to, and is itself
        if v != rec["current"]["version"]:
            rec = install.switch_to(env, dict(APP), v, p)
        assert _runs(cmd) == says[v] and rec["current"] == {"version": v, "path": places[v], "exec": rec["current"]["exec"]}
    # the same version again takes its own place, and no other version's
    a = release(versions[-1], again="-again")
    rec = install.install(env, {**APP, "installVersion": versions[-1]}, a, kind, [a], portable=p)
    assert _runs(cmd) == says[versions[-1]] and rec["current"]["path"] == places[versions[-1]]
    assert sorted(k["version"] for k in rec["kept"]) == sorted(versions[:-1])
    for v in versions[:-1]:
        assert _runs(install.switch_to(env, dict(APP), v, p)["exec"]) == says[v]
    assert install.uninstall(env, APP["url"]) == [] and _changed(nothing, _left(tmp_path, env)) == {}


@linux_only
@pytest.mark.parametrize("case", ["an archive whose name's place was another version's", "an AppImage whose name's place was another version's",
                                  "an AppImage whose release renamed its file"])
def test_a_version_installed_again_at_another_place_is_not_also_kept_as_a_previous_one(env, server, tmp_path, case):
    """R4.3.1.5 keeps *previous* versions. Found beside CR1.3-52: a version installed again where
    its file's name, or the place its name gives, had changed left its earlier copy among the kept
    versions, so the Versions list offered the installed version as one to go back to."""
    p = install.Portable(folder=str(tmp_path / "apps"), command_dir=str(tmp_path / "cmd"), keep=3)
    folder, n = tmp_path / "apps" / "demo-tool", iter(range(9))

    def put(v, name=""):
        i = str(next(n))
        (server[0] / i).mkdir()
        if "archive" in case:
            a = _tarball(server, f"{i}/tool-linux-x86_64.tar.gz", {f"tool-{i}/tool": 0o755})
        else:
            a = _appimage(server, f"{i}/{name or 'Tool-x86_64.AppImage'}", f"#!/bin/sh\necho {i}\n".encode())
        a = Asset(a.name.split("/")[1], a.url)
        return install.install(env, {**APP, "installVersion": v}, a, "tarball" if "archive" in case else "appimage", [a], portable=p), i

    if "renamed" in case:
        rec, _ = put("2.0", "Tool-2.0-x86_64.AppImage")
        was = rec["current"]["path"]
        rec, says = put("2.0", "Tool-2.0-amd64.AppImage")
    else:
        put("1.0 beta")
        rec, _ = put("1.0_beta")                                     # beside it, under the name with _2
        was = rec["current"]["path"]
        install.remove_version(env, APP["url"], "1.0 beta")          # the user removes the kept one: its place is free again
        rec, says = put("1.0_beta")
    assert rec["current"]["path"] != was and not os.path.lexists(was)
    assert rec["kept"] == [] == install.kept_versions(env, APP["url"]) and rec == json.loads(env.one("SELECT record FROM installs")["record"])
    mine = "tool-" + says + "/tool" if "archive" in case else says
    assert _runs(tmp_path / "cmd" / "demo-tool") == mine
    assert sorted(f.name for f in folder.iterdir() if not f.is_symlink()) == [os.path.basename(rec["current"]["path"])]


@pytest.mark.parametrize("system", ["linux", "windows"])
def test_the_place_a_version_gets_when_its_names_is_another_versions(monkeypatch, system):
    monkeypatch.setattr(install, "OS", system)
    free = install._not_anothers
    at = lambda *names: tuple(os.path.join("apps", "tool", n) for n in names)      # noqa: E731
    (one,) = at("1.0_beta")
    assert free(one, ()) == one and free(one, at("1.0", "1.0_beta_2", "2.0")) == one
    assert free(one, at("1.0_beta")) == at("1.0_beta_2")[0]
    assert free(one, at("1.0_beta_2", "1.0_beta", "1.0_beta_3")) == at("1.0_beta_4")[0]
    assert free(at("1.0")[0], at("1.0")) == at("1.0_2")[0]                           # a folder's name ends where it ends: no extension
    assert free(at("Tool-1.0_beta.AppImage")[0], at("Tool-1.0_beta.AppImage")) == at("Tool-1.0_beta_2.AppImage")[0]
    assert free(at("nvim-0.9.appimage")[0], at("nvim-0.9.appimage", "nvim-0.9_2.appimage")) == at("nvim-0.9_3.appimage")[0]
    # Windows keeps one folder for 1.0-RC and 1.0-rc; elsewhere they are two
    assert free(at("1.0-RC")[0], at("1.0-rc")) == at("1.0-RC_2" if system == "windows" else "1.0-RC")[0]
    for name in ("1.0_beta_2", "_current_2", "2.0.old__2"):                         # never a name AppKata keeps or makes for itself
        assert install._version_folder(name) == name


# ---------------------------------------------------------------- a release's .deb or .rpm (R4.4, R16.8.5; CR1, #327)
# How it slipped past: no test installed a release's package file at all, so none saw which file the
# package manager is handed. It was the downloaded one, in a folder any program of the user's can
# write, read again as root after the dry run and the password prompt.
@pytest.fixture
def package_tools(tmp_path, monkeypatch):
    """Stand-ins for the package tools, first on the PATH: dpkg-deb and rpm name the package; apt-get
    and dnf plan an install of it and, told to install, keep the file they were handed and say where
    it was. The command that would run as root runs here as the test's user, with the folder only
    root can write under the test's own, and held to 20 seconds and to files of 10 MB: a copy that
    never ends, or waits for ever, fails its test and fills no disk. No PackageKit of this
    machine's is ever asked."""
    from appkata_core import pkgbackend
    tools, out, staging = tmp_path / "tools", tmp_path / "installed", tmp_path / "root-only"
    for d in (tools, out, staging):
        d.mkdir()
    manager = f"""#!/bin/sh
for a in "$@"; do last=$a; done
case " $* " in
    *" -s "*) echo "Inst demo (1.0 local [all])"; exit 0 ;;
    *" --assumeno "*) printf 'Installing:\\n demo  noarch  1.0  @commandline  1 k\\nTransaction Summary\\n'; exit 0 ;;
    *" install "*) ;;
    *) exit 0 ;;                # a question about the system's packages: nothing to say
esac
cp "$last" {shlex.quote(str(out))}/file
echo "$last" > {shlex.quote(str(out))}/path
stat -c %a "$(dirname "$last")" "$last" > {shlex.quote(str(out))}/modes
ls "$(dirname "$last")" > {shlex.quote(str(out))}/beside
"""
    for name, text in (("apt-get", manager), ("dnf", manager), ("dpkg-deb", "#!/bin/sh\necho demo\n"), ("rpm", "#!/bin/sh\nprintf demo\n")):
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(pkgbackend, "STAGING", str(staging), raising=False)
    monkeypatch.setattr(pkgbackend, "_priv", lambda cmd, env=None: [*_HELD, *cmd])
    monkeypatch.setattr(pkgbackend, "wait_for_lock", lambda *a, **k: None)
    monkeypatch.setattr(pkgbackend, "linux_family", lambda: "debian")
    monkeypatch.setattr(pkgbackend.PkTransport, "available", lambda self: False)
    return out, staging


_HELD = ["timeout", "20", "sh", "-c", 'ulimit -f 20480; exec "$@"', "held"]      # 20480 blocks of 512 bytes


def _package_file(server, kind, data=b"a package, as its release published it"):
    root, base = server
    name = "demo_1.0_all.deb" if kind == "deb" else "demo-1.0-1.noarch.rpm"
    (root / name).write_bytes(data)
    return Asset(name, f"{base}/{name}", len(data), "sha256:" + hashlib.sha256(data).hexdigest()), data


def _swap_after_the_dry_run(monkeypatch, swap):
    """The dry run is the first of what lies between AppKata's check and the package manager's read:
    then come a confirmation, perhaps, and the password prompt."""
    from appkata_core import pkgbackend
    real = pkgbackend.Cli.simulate

    def simulate(self, action, names):
        plan = real(self, action, names)
        swap(names[0])
        return plan
    monkeypatch.setattr(pkgbackend.Cli, "simulate", simulate)


@linux_only
@pytest.mark.parametrize("kind", ["deb", "rpm"])
def test_a_releases_package_is_installed_from_roots_own_copy_of_the_file_that_was_checked(env, server, package_tools, kind):
    out, staging = package_tools
    a, data = _package_file(server, kind)
    rec = install.install(env, {**APP, "installVersion": "1.0"}, a, kind, [a])
    handed = (out / "path").read_text().strip()
    assert os.path.dirname(os.path.dirname(handed)) == str(staging) and os.path.basename(handed) == a.name
    assert not handed.startswith(install.downloads_dir())                       # never the file a program of the user's can write
    assert (out / "file").read_bytes() == data and (out / "beside").read_text().split() == [a.name]
    assert (out / "modes").read_text().split() == ["755", "644"]                # read by all, written by its owner alone
    assert os.listdir(staging) == [] and _downloads() == []                     # the copy and the download are gone
    assert (rec["package"], rec["manager"], rec["verified"]) == ("demo", "apt" if kind == "deb" else "dnf", "checksum")
    assert rec["sha256"] == {"1.0": hashlib.sha256(data).hexdigest()}


# A package this computer can't install, or can't read (CR1 #333). How it slipped past: the tests
# above came with #327 and install a package where its tools are; none ran install() where a tool
# is missing or says nothing, which a download filter that picks another family's package gets to
# on a Debian-family computer.
@linux_only
@pytest.mark.parametrize("kind,gone", [("rpm", ("rpm",)), ("rpm", ("dnf",)), ("rpm", ("rpm", "dnf")),
                                       ("deb", ("dpkg-deb",)), ("deb", ("apt-get",)), ("deb", ("dpkg-deb", "apt-get"))],
                         ids=lambda v: "+".join(v) if isinstance(v, tuple) else v)
def test_a_package_this_computer_has_no_tools_for_is_refused_before_it_is_downloaded(env, server, package_tools, tmp_path, monkeypatch,
                                                                                    kind, gone):
    out, staging = package_tools
    for tool in gone:
        (tmp_path / "tools" / tool).unlink()
    monkeypatch.setenv("PATH", str(tmp_path / "tools"))             # nothing of this computer's own answers for one
    fetched = []
    monkeypatch.setattr(install, "download", lambda url, *a, **k: fetched.append(url))
    a, data = _package_file(server, kind)
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**APP, "installVersion": "1.0"}, a, kind, [a])
    assert str(refused.value) == (f"a .{kind} package can't be installed on this computer: it has no {' and no '.join(gone)}; "
                                  "nothing was installed")
    assert fetched == [] and _downloads() == [] and os.listdir(out) == [] and os.listdir(staging) == []
    assert env.one("SELECT * FROM installs") is None


@linux_only
@pytest.mark.parametrize("kind", ["deb", "rpm"])
@pytest.mark.parametrize("reader,why", [
    ("#!/bin/sh\necho 'warning: one thing' >&2\necho 'error: not a package' >&2\nexit 1\n", ": error: not a package"),
    ("#!/bin/sh\necho demo\nexit 2\n", ""),                         # a name, and an exit code that says it failed
    ("#!/bin/sh\nexit 0\n", ""),                                    # no name at all
    ("#!/bin/sh\necho '   '\n", "")], ids=["an-error", "a-name-and-a-failing-exit", "no-name", "a-blank-name"])
def test_a_package_whose_name_cant_be_read_is_never_handed_to_the_package_manager(env, server, package_tools, tmp_path, monkeypatch,
                                                                                 kind, reader, why):
    from appkata_core import pkgbackend
    out, staging = package_tools
    tool = "dpkg-deb" if kind == "deb" else "rpm"
    (tmp_path / "tools" / tool).write_text(reader)
    planned = []
    real = pkgbackend.Cli.simulate
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: planned.append(names) or real(self, action, names))
    a, data = _package_file(server, kind)
    with pytest.raises(install.InstallError) as refused:
        install.install(env, {**APP, "installVersion": "1.0"}, a, kind, [a])
    assert str(refused.value) == f"{tool} couldn't read the package's name from {a.name}{why}; nothing was installed"
    assert planned == [] and os.listdir(out) == [] and os.listdir(staging) == []            # no dry run, no install
    assert env.one("SELECT * FROM installs") is None and _downloads() == []                 # no record, and the file is gone


def _other_bytes(path):
    with open(path, "wb") as f:
        f.write(b"a package of someone else's, with scripts that run as root")


def _same_size(path):
    size = os.path.getsize(path)
    with open(path, "r+b") as f:                # changed in place: the same file, the same size
        f.write(b"X" * size)


def _a_link_to_another(path):
    other = path + ".other"
    with open(other, "wb") as f:
        f.write(b"another file, behind the same name")
    os.remove(path)
    os.symlink(other, path)


# How the next three slipped past (pass 1 of the unit's own review): the swaps above each leave a
# small regular file to read, so `cp` of the path looked right. It follows a link and reads
# whatever is there for as long as there is more: a link to /dev/zero had root write zeros under
# /var/cache until the file system was full, and a FIFO had it wait for ever. What runs as root
# now opens no path of the user's and reads no more than the length that was checked.
def _a_link_to_a_device(path):
    os.remove(path)
    os.symlink("/dev/zero", path)


def _a_fifo(path):
    os.remove(path)
    os.mkfifo(path)


def _the_file_and_more(path):
    with open(path, "ab") as f:
        f.write(b"and more after the bytes that were checked")


@linux_only
@pytest.mark.parametrize("kind", ["deb", "rpm"])
@pytest.mark.parametrize("swap", [_other_bytes, _same_size, _a_link_to_another, _a_link_to_a_device, _a_fifo, _the_file_and_more])
def test_a_package_swapped_after_its_check_is_refused_on_the_administrators_side(env, server, package_tools, monkeypatch, kind, swap):
    """The finding's case: the download is hashed and compared, and a program of the user's then
    puts another file at its path before the package manager opens it as root."""
    out, staging = package_tools
    a, _ = _package_file(server, kind)
    _swap_after_the_dry_run(monkeypatch, swap)
    with pytest.raises(install.InstallError, match="^the downloaded file changed after it was checked; nothing was installed$"):
        install.install(env, {**APP, "installVersion": "1.0"}, a, kind, [a])
    assert os.listdir(out) == []                                                 # the package manager was handed nothing
    assert os.listdir(staging) == [] and not env.one("SELECT 1 FROM installs")
    assert [p for p in _downloads() if not p.endswith(".other")] == []          # nor is the swapped file kept to "resume"


_PACKAGE = b"a package, as its release published it"


def _the_file(path):
    return open(path, "rb")


def _the_file_made_longer(path):
    with open(path, "ab") as f:
        f.write(b"x" * (1 << 20))
    return open(path, "rb")


def _the_file_cut_short(path):
    with open(path, "r+b") as f:
        f.truncate(len(_PACKAGE) - 1)
    return open(path, "rb")


def _a_device_with_no_end(path):
    return open("/dev/zero", "rb")


def _nothing(path):
    return open(os.devnull, "rb")


@linux_only
@pytest.mark.parametrize("given", [_the_file, _the_file_made_longer, _the_file_cut_short, _a_device_with_no_end, _nothing],
                         ids=lambda f: f.__name__.strip("_"))
def test_the_command_that_runs_as_root_reads_its_input_alone_and_no_more_than_the_length_that_was_checked(tmp_path, monkeypatch, given):
    """The script by itself, whatever AppKata did before it: its file is its standard input, it
    copies the checked length and one byte at most, and the package manager gets none of the
    input."""
    from appkata_core import pkgbackend
    staging, download, handed = tmp_path / "root-only", tmp_path / "demo_1.0_all.deb", tmp_path / "handed"
    staging.mkdir()
    download.write_bytes(_PACKAGE)
    monkeypatch.setattr(pkgbackend, "STAGING", str(staging), raising=False)
    manager = ["sh", "-c", 'cp "$1" "$0" && cat > "$0.input"', str(handed)]      # $1: the copy
    with given(str(download)) as f:
        p = subprocess.run([*_HELD, "/bin/sh", "-c", pkgbackend.file_install_script(), "appkata-install", str(len(_PACKAGE)),
                            hashlib.sha256(_PACKAGE).hexdigest(), download.name, *manager], stdin=f, capture_output=True, text=True)
    assert os.listdir(staging) == []
    if given is _the_file:
        assert (p.returncode, p.stderr) == (0, "") and handed.read_bytes() == _PACKAGE
        assert (tmp_path / "handed.input").read_bytes() == b""
    else:
        assert (p.returncode, p.stderr.strip()) == (pkgbackend.CHANGED, pkgbackend.CHANGED_TEXT) and not handed.exists()


@linux_only
def test_a_releases_package_never_goes_to_packagekit_which_takes_a_path_and_no_checksum(env, server, package_tools, monkeypatch):
    from appkata_core import pkgbackend
    out, _ = package_tools
    asked = []
    monkeypatch.setattr(pkgbackend.PkTransport, "available", lambda self: True)          # a desktop, where PackageKit runs
    monkeypatch.setattr(pkgbackend.PkTransport, "transaction", lambda self, method, *a, **k: asked.append(method) or [("finished", 1)])
    a, data = _package_file(server, "deb")
    install.install(env, {**APP, "installVersion": "1.0"}, a, "deb", [a])
    assert asked == [] and (out / "file").read_bytes() == data


@linux_only
def test_an_update_from_a_releases_package_file_upgrades_the_apps_own_package_without_asking(env, server, package_tools, monkeypatch):
    # A new finding beside #327: the dry run's review took the file's name for the package's
    from appkata_core import pkgbackend
    out, _ = package_tools
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(upgrade=["demo"]))     # "Inst demo [1.0] (2.0 …)"
    a, data = _package_file(server, "deb")
    install.install(env, {**APP, "installVersion": "2.0"}, a, "deb", [a])
    assert (out / "file").read_bytes() == data


@linux_only
@pytest.mark.parametrize("kind", ["deb", "rpm"])
@pytest.mark.parametrize("confirmed", [False, True], ids=["first asked", "after the user's OK"])
def test_a_releases_package_whose_plan_is_refused_is_refused_as_such_and_nothing_of_it_stays(env, server, package_tools, monkeypatch, kind,
                                                                                               confirmed):
    """R16.3.5 (CR1.3-53): "A plan that removes a package marked essential or protected, or a
    metapackage of the desktop ... is refused." install() made a plain install error of it, so the
    backend's dialog for a refused plan was never shown."""
    from appkata_core import pkgbackend
    out, staging = package_tools
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(install=["demo"], remove=["ubuntu-desktop"]))
    monkeypatch.setattr(pkgbackend.Cli, "facts", lambda self, names: pkgbackend.Facts())
    a, _ = _package_file(server, kind)
    with pytest.raises(pkgbackend.Refused, match="^It would remove ubuntu-desktop, which this computer needs\\.$"):
        install.install(env, {**APP, "installVersion": "1.0", "confirmed": confirmed}, a, kind, [a])
    assert os.listdir(out) == [] and os.listdir(staging) == [] and _downloads() == [] and env.one("SELECT * FROM installs") is None


@linux_only
def test_a_package_whose_plan_needs_the_users_ok_is_copied_nowhere_before_it_is_given(env, server, package_tools, monkeypatch):
    from appkata_core import pkgbackend
    out, staging = package_tools
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(install=["demo"], remove=["other"]))
    a, data = _package_file(server, "deb")
    with pytest.raises(pkgbackend.NeedsConfirmation):
        install.install(env, {**APP, "installVersion": "1.0"}, a, "deb", [a])
    # nothing kept "for Install again", which downloads the file anew: no download reads a whole file (PR #970's review, P1-15)
    assert os.listdir(out) == [] and os.listdir(staging) == [] and _downloads() == []
    install.install(env, {**APP, "installVersion": "1.0", "confirmed": True}, a, "deb", [a])
    assert (out / "file").read_bytes() == data and os.listdir(staging) == []


# CR1, #982 (and #634, #526): every app AppKata started was given AppKata's own environment. PR #970's VM run 2 read
# it from a started app on Windows: `QT_PLUGIN_PATH` and `QML2_IMPORT_PATH` into AppKata's folder, PyInstaller's
# `_PYI_*`, AppKata's folder first in `PATH`, `QT_QUICK_CONTROLS_STYLE=Basic`; on Linux the AppImage's `PYTHONPATH`,
# `PYTHONNOUSERSITE` and `PYTHONDONTWRITEBYTECODE`, and on both `APPKATA_DATA` from `--data-dir`. How it slipped
# past: every launch test asked what the app did, and none what it was given; P2-3's test listed the source's own
# writes, which is one of the four kinds, and left the packaging's out. The class is a program started with whatever
# this process happens to hold. So an app's environment is one function's answer (platform.child_env), asked here
# for each kind by what made it; each road that starts an app is run to a program that writes down what it was
# given; and every start of a program in the source is listed with the environment it gives (the last test).
_USERS = {"HOME": "/home/u", "PATH": "/usr/local/bin:/usr/bin", "LANG": "C.UTF-8", "QT_QPA_PLATFORM": "wayland"}


def _apprun(tmp_path):
    """The AppImage's AppRun as scripts/build-appimage.sh writes it, in an AppDir whose Python says what it is given."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "scripts", "build-appimage.sh"), encoding="utf-8") as f:
        script = f.read()
    text = script.split("cat > \"$APPDIR/AppRun\" <<'EOF'\n")[1].split("\nEOF\n")[0]
    appdir = tmp_path / "AppDir"
    (appdir / "usr" / "python" / "bin").mkdir(parents=True, exist_ok=True)
    (appdir / "AppRun").write_text(text + "\n")
    (appdir / "usr" / "python" / "bin" / "python3").write_text("#!/bin/sh\nexec /usr/bin/env -0\n")
    for file in (appdir / "AppRun", appdir / "usr" / "python" / "bin" / "python3"):
        file.chmod(0o755)
    return appdir


def _given(out: bytes) -> dict:
    return dict(line.split("=", 1) for line in out.decode().split("\0") if line and not line.startswith(("_=", "SHLVL=")))  # less the shell's own


@linux_only
@pytest.mark.parametrize("users", [{}, {"PYTHONPATH": "/home/u/lib", "PYTHONDONTWRITEBYTECODE": ""}, {"PYTHONNOUSERSITE": "0"}],
                         ids=["no Python settings", "a path and an empty name", "one name"])
def test_an_app_started_from_the_appimage_is_given_the_users_python_settings_and_none_of_appruns(tmp_path, monkeypatch, users):
    from appkata_core import platform
    appdir = _apprun(tmp_path)
    user = {**_USERS, **users}
    # the runtime starts AppRun with its four names, and AppRun starts AppKata's Python
    runtime = {"APPIMAGE": "/home/u/AppKata.AppImage", "APPDIR": str(appdir), "ARGV0": "AppKata.AppImage", "OWD": "/home/u"}
    appkata = _given(subprocess.run([str(appdir / "AppRun")], env={**user, **runtime}, capture_output=True, check=True).stdout)
    assert appkata["PYTHONPATH"] == f"{appdir}/usr/lib/appkata" and appkata["PYTHONNOUSERSITE"] == "1" and appkata["PYTHONDONTWRITEBYTECODE"] == "1"
    appkata.pop("PWD", None)
    # ...which is this AppKata, the program of that AppDir
    monkeypatch.setattr(platform, "__file__", str(appdir / "usr" / "lib" / "appkata" / "appkata_core" / "platform.py"))
    assert platform.child_env(appkata, own={}, frozen_home="") == user
    # an AppKata started by that AppKata (its own restart) is given AppKata's, and what it starts is still given the user's
    again = _given(subprocess.run([str(appdir / "AppRun")], env=appkata, capture_output=True, check=True).stdout)
    again.pop("PWD", None)
    assert again == appkata and platform.child_env(again, own={}, frozen_home="") == user
    # the runtime's four are another program's where this AppKata isn't in the AppDir they name (it was started by an AppImage's app)
    monkeypatch.undo()
    theirs = {**user, **runtime, "APPDIR": str(tmp_path / "another")}
    assert platform.child_env(theirs, own={}, frozen_home="") == theirs


def test_what_a_start_sets_for_itself_is_as_the_user_had_it_in_a_started_apps_environment(monkeypatch):
    from appkata_core import platform
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(os, "environ", dict(_USERS))
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    platform.set_own("APPKATA_DATA", "/tmp/demo")                       # `--data-dir`
    platform.set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)   # the tour's, where the user set none
    platform.set_own("LANG", "C")
    platform.set_own("LANG", "en_US.UTF-8")                             # twice: what was there is the user's, not the first write
    assert os.environ == {**_USERS, "APPKATA_DATA": "/tmp/demo", "LANG": "en_US.UTF-8"}
    assert platform.child_env(frozen_home="") == _USERS
    del os.environ["QT_QPA_PLATFORM"]
    platform.set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    assert platform.child_env(frozen_home="") == {k: v for k, v in _USERS.items() if k != "QT_QPA_PLATFORM"}


# The Windows build's first hook and its spec, by paths made as this system makes them (a test below reads another's).
_FIRST_HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "windows", "rth_users_environment.py")
_SPEC = os.path.join(os.path.dirname(_FIRST_HOOK), "appkata.spec")


def the_windows_builds_start(user: dict, home: str, sep: str = os.pathsep, join=os.path.join) -> dict:
    """The environment AppKata's code finds in the Windows build, started with `user`'s: what the build's first hook
    records (packaging/windows/rth_users_environment.py, run as PyInstaller runs it, as a script), then what
    PyInstaller's bootloader, its PySide6 hook and PySide6 itself write, as PR #970's VM run 2 read them from a
    started app."""
    with open(_FIRST_HOOK, encoding="utf-8") as f:
        hook = compile(f.read(), _FIRST_HOOK, "exec")
    real, env = os.environ, dict(user)
    os.environ = env
    try:
        exec(hook, {"__name__": "__main__"})        # as the bootloader runs a hook: a script, before any module of AppKata's
    finally:
        os.environ = real
    path = next((name for name in env if name.upper() == "PATH"), "PATH")
    env.update({"_PYI_ARCHIVE_FILE": join(home, "..", "appkata.exe"), "_PYI_PARENT_PROCESS_LEVEL": "1", "_PYI_APPLICATION_HOME_DIR": home,
                "QT_PLUGIN_PATH": join(home, "PySide6", "plugins"), "QML2_IMPORT_PATH": join(home, "PySide6", "qml"),     # assigned outright
                "PYSIDE6_OPTION_PYTHON_ENUM": "1", path: sep.join([join(home, "PySide6"), home, env.get(path, "")])})
    return env


# PR #1018's review, P1-6: R1.3 says a name the user had set is as the user set it, and in the Windows build
# PyInstaller's hook assigns Qt's two paths outright before any of AppKata's code runs. child_env judged those names
# by where they point, which can only drop them: the user's own value was gone, and an app opened from AppKata got
# none where the Start menu gives it the user's. How it slipped past: the test of a user's own `QT_PLUGIN_PATH` built
# that environment by hand, the user's value still in it, which no start of the build can present. The class is a
# test of a state its subject can't be in. So the build's start is run here over the user's environment, the hook's
# own file first, and the answer asked of what it leaves.
@pytest.mark.parametrize("sep, home, other", [(";", "C:\\Program Files\\AppKata\\_internal", "D:\\Qt\\6.8\\plugins"), (":", "/opt/appkata/_internal", "/opt/qt/plugins")],
                         ids=["Windows' paths", "POSIX paths"])
def test_an_app_started_from_the_windows_build_is_given_the_users_own_qt_names_and_none_of_the_builds(monkeypatch, sep, home, other):
    from appkata_core import platform
    if (sep == ";") != (os.name == "nt"):       # each system reads its own paths: the other's are asked with its path rules
        import ntpath
        import posixpath
        theirs = ntpath if sep == ";" else posixpath
        monkeypatch.setattr(platform.os, "pathsep", sep)
        monkeypatch.setattr(platform.os, "sep", theirs.sep)
        monkeypatch.setattr(platform.os, "path", theirs)
    j = (lambda *parts: (home[:0] + ("\\" if sep == ";" else "/")).join(parts))
    user = {"USERNAME": "u", "Path": sep.join(["C:\\Windows" if sep == ";" else "/usr/bin", other]), "QT_QUICK_BACKEND": "rhi"}
    appkata = the_windows_builds_start(user, home, sep, j)
    assert appkata["QT_PLUGIN_PATH"] == j(home, "PySide6", "plugins") and appkata["Path"].startswith(j(home, "PySide6") + sep + home + sep)
    assert platform.child_env(appkata, own={}, frozen_home=home) == user
    # a user who set Qt's names (another Qt's folders, an empty one, the enum option): each is given as it was set
    for users in ({"QT_PLUGIN_PATH": other}, {"QML2_IMPORT_PATH": sep.join([other, other]), "PYSIDE6_OPTION_PYTHON_ENUM": "0"},
                  {"QT_PLUGIN_PATH": "", "QML2_IMPORT_PATH": j(home, "PySide6", "qml")}):
        appkata = the_windows_builds_start({**user, **users}, home, sep, j)
        assert appkata["QT_PLUGIN_PATH"] == j(home, "PySide6", "plugins") and appkata["PYSIDE6_OPTION_PYTHON_ENUM"] == "1"    # the build's, for AppKata
        assert platform.child_env(appkata, own={}, frozen_home=home) == {**user, **users}, users
        # an AppKata started with that AppKata's whole environment keeps the first one's record
        again = the_windows_builds_start(appkata, home, sep, j)
        assert platform.child_env(again, own={}, frozen_home=home) == {**user, **users}, users
    # the hook's words are the ones child_env reads, and the build runs it before PyInstaller's own
    with open(_FIRST_HOOK, encoding="utf-8") as f:
        hook = f.read()
    assert f'"{platform.SET_BY_START}"' in hook and f'"{platform.WAS}"' in hook
    assert 'NAMES = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "PYSIDE6_OPTION_PYTHON_ENUM")' in hook
    with open(_SPEC, encoding="utf-8") as f:
        assert 'runtime_hooks=[os.path.join(SPECPATH, "rth_users_environment.py")]' in f.read()
    # where AppKata isn't the build (run from its source), nothing wrote those names but the user
    users_qt = {**user, "QT_PLUGIN_PATH": other}
    assert platform.child_env(users_qt, own={}, frozen_home="") == users_qt


@linux_only
@pytest.mark.parametrize("road", ["exec", "flatpak", "package"])
def test_every_road_that_opens_an_app_gives_it_the_users_environment(env, tmp_path, monkeypatch, road):
    from appkata_core import platform
    said = tmp_path / "given"
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("app", "flatpak", "gio"):
        (tools / name).write_text(f"#!/bin/sh\n/usr/bin/env -0 > {shlex.quote(str(said))}.part && mv {shlex.quote(str(said))}.part {shlex.quote(str(said))}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("APPKATA_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("PYTHONNOUSERSITE", raising=False)
    user = dict(os.environ)
    del user["APPKATA_DATA"]                    # the fixture's stands for `--data-dir`'s here
    # AppKata's own, each kind: its start's writes, and the start script's
    monkeypatch.setattr(platform, "_own", {"APPKATA_DATA": None})
    platform.set_own("QT_QPA_PLATFORM", "offscreen", unless_set=True)
    monkeypatch.setenv("APPKATA_SET", "PYTHONPATH PYTHONNOUSERSITE")
    if "PYTHONPATH" in user:
        monkeypatch.setenv("APPKATA_WAS_PYTHONPATH", user["PYTHONPATH"])
    monkeypatch.setenv("PYTHONPATH", "/appdir/usr/lib/appkata")
    monkeypatch.setenv("PYTHONNOUSERSITE", "1")
    record = {"exec": {"exec": str(tools / "app")}, "flatpak": {"flatpak": "org.example.Demo"}, "package": {"package": "demo", "manager": "apt"}}[road]
    monkeypatch.setattr(install, "_package_entries", lambda package, manager: ["/usr/share/applications/demo.desktop"])
    env.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
          (APP["url"], "Demo", "1.0", "appimage", json.dumps(record), "2026-01-01T00:00:00Z"))
    try:
        watching = install.launch(env, APP["url"])
        if watching is not None:
            watching.join(20)
        assert _waits(said.exists)
    finally:
        monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    given = _given(said.read_bytes())
    for name in ("PWD", "SHLVL", "OLDPWD", "_"):        # the shell's own, in the program that wrote it down
        given.pop(name, None), user.pop(name, None)
    assert given == user


def _waits(done, seconds=20):
    import time
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if done():
            return True
        time.sleep(0.05)
    return done()


# PR #1018's review, P2-7: PySide6 writes `PYSIDE6_OPTION_PYTHON_ENUM=True` into the environment at its first import,
# where the user's has none. The Windows build's first hook records the name (P1-6), but the AppImage's AppRun names
# only its Python settings and a run from source records nothing, so there every program AppKata started was given
# it. How it slipped past: P1-6 asked what the Windows build's start writes, and the audit of writes
# (test_only_set_own_writes_to_the_environment) reads AppKata's source, where this write isn't. The class is a write
# to the environment by a library, at its import. So the record is made where every entry passes before Qt, the
# `appkata` package's own import, and is asked for here in a process that imports as AppKata does.
@pytest.mark.parametrize("users", [None, "", "2", "true"], ids=["none", "empty", "the user's own", "the user's own, which PySide6 rewrites"])
def test_what_pyside6_writes_at_its_import_is_as_the_user_had_it_in_a_started_programs_environment(monkeypatch, tmp_path, users):
    import ast
    import sys
    from appkata_core import platform
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    name = "PYSIDE6_OPTION_PYTHON_ENUM"
    assert platform.WRITTEN_AT_IMPORT == {name: ("PySide6", "shiboken6")}
    # a process that imports as every entry does: the package, then Qt, then an app is started
    env = {k: v for k, v in os.environ.items() if k not in (name, "APPKATA_SET") and not k.startswith("APPKATA_WAS_")}
    if users is not None:
        env[name] = users
    ran = subprocess.run([sys.executable, "-c", "import os, appkata, PySide6.QtCore\nfrom appkata_core import platform\n"
                          f"print(repr((os.environ.get({name!r}), platform.child_env().get({name!r}))))"],
                         env={**env, "PYTHONPATH": os.pathsep.join([src, *filter(None, [env.get("PYTHONPATH")])])},
                         capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == repr(("2" if users == "2" else "True", users))       # PySide6 writes it where there is none; the app has the user's
    # the record itself: left to the packaging's where that has the name (the Windows build's first hook), and not
    # made where the import has happened, when what is there can't be told from the user's own
    monkeypatch.setattr(platform, "_own", {})
    platform.note_before_imports({"APPKATA_SET": f"QT_PLUGIN_PATH {name}", "APPKATA_WAS_" + name: "2", name: "True"}, imported={})
    platform.note_before_imports({name: "True"}, imported={"shiboken6": object()})
    assert platform._own == {}
    platform.note_before_imports({} if users is None else {name: users}, imported={"os": os})
    platform.note_before_imports({name: "True"}, imported={})                            # asked again: the first record stays
    assert platform._own == {name: users}
    assert platform.child_env({"HOME": "/home/u", name: users or "True"}, frozen_home="") == {"HOME": "/home/u", **({} if users is None else {name: users})}
    # every entry passes it before Qt: the package's own import is its first statements, and both entries import from the package
    with open(os.path.join(src, "appkata", "__init__.py"), encoding="utf-8") as f:
        first = [ast.unparse(n) for n in ast.parse(f.read()).body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    assert first == ["from appkata_core.platform import note_before_imports", "note_before_imports()"]
    for entry, imports in ((os.path.join(src, "appkata", "__main__.py"), "from .app import main"),
                           (os.path.join(os.path.dirname(src), "packaging", "windows", "appkata_gui.py"), "from appkata.app import main")):
        with open(entry, encoding="utf-8") as f:
            assert imports in [ast.unparse(n) for n in ast.parse(f.read()).body], entry
    with open(platform.__file__, encoding="utf-8") as f:                                    # ...and the record's own module imports nothing of Qt's
        assert not [n for n in ast.walk(ast.parse(f.read())) if isinstance(n, (ast.Import, ast.ImportFrom)) and "PySide6" in ast.unparse(n)]


# PR #1018's review, P1-5: the two roads that start AppKata again gave it this process's whole environment, and the
# list below judged them "its own environment is its own". It isn't the next process's: what this one wrote for
# itself arrives there as if the user had set it, nothing records it, and every app the new AppKata opens is given
# `QT_FORCE_STDERR_LOGGING` and `--data-dir`'s `APPKATA_DATA`. How it slipped past: child_env was asked in the
# process that did the writing, never in one started by it. The class is a record kept in a process's memory about
# an environment its children inherit. So an AppKata started by AppKata begins from the user's environment, with
# what it is to keep as arguments, and here the second process is made as its start makes it and asked again.
@pytest.mark.parametrize("road", ["the installed copy", "a restart"])
def test_an_appkata_started_by_appkata_begins_from_the_users_environment_and_keeps_data_dir_as_an_argument(monkeypatch, road):
    import ast
    from appkata_core import platform, selfinstall
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(os, "environ", dict(_USERS))
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    platform.set_own("APPKATA_DATA", "/tmp/demo")                               # `--data-dir /tmp/demo`
    platform.set_own("QT_FORCE_STDERR_LOGGING", "1", unless_set=True)           # the start's own, where it has a standard error
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **how: started.append((cmd, how.get("env"))))
    if road == "the installed copy":
        selfinstall.launch({"exec": "/home/u/Applications/AppKata.AppImage"})
    else:       # the restart's own start is the same call, and its function makes no other
        selfinstall.start_again("/home/u/Applications/AppKata.AppImage")
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "appkata", "backend.py"), encoding="utf-8") as f:
            restart = next(n for n in ast.walk(ast.parse(f.read())) if isinstance(n, ast.FunctionDef) and n.name == "_restart_self")
        calls = [ast.unparse(n.func) for n in ast.walk(restart) if isinstance(n, ast.Call)]
        assert "selfinstall.start_again" in calls and not [c for c in calls if "Popen" in c or c.startswith("subprocess.")]
    assert started == [(["/home/u/Applications/AppKata.AppImage", "--data-dir", "/tmp/demo"], _USERS)]
    # the new process: it is given that environment, and its own start writes its own again (app.main, use_the_console)
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(os, "environ", dict(started[0][1]))
    platform.set_own("APPKATA_DATA", "/tmp/demo")
    platform.set_own("QT_FORCE_STDERR_LOGGING", "1", unless_set=True)
    assert platform.child_env(frozen_home="") == _USERS                         # an app it opens is given the user's
    # with no `--data-dir` nothing is added, and a name the user did set goes on as the user's
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(os, "environ", {**_USERS, "APPKATA_DATA": "/home/u/data", "QT_FORCE_STDERR_LOGGING": "1"})
    platform.set_own("QT_FORCE_STDERR_LOGGING", "1", unless_set=True)
    selfinstall.start_again("/x/AppKata")
    assert started[1] == (["/x/AppKata"], {**_USERS, "APPKATA_DATA": "/home/u/data", "QT_FORCE_STDERR_LOGGING": "1"})


# PR #1018's review, P2-5: P1-5's fix made a rule of its own (an AppKata that AppKata starts begins from the user's
# environment and is told `--data-dir`'s folder by argument) and wrote it nowhere. R1.3 speaks of programs that
# aren't AppKata and, since P1-4, of the AppKatas its setup starts, so nothing held this start to a text and a later
# change could drop it unseen. How it slipped past: the fix's test asks what the code does and no requirement what
# it should. The class is behavior a fix adds with no sentence to trace it to. So R1.3 says it, and this holds the
# sentence to the one function both roads call.
def test_r1_3_says_an_appkata_that_appkata_starts_begins_from_the_users_environment_with_data_dir_as_an_argument():
    import ast
    import inspect
    import reqdocs
    from appkata_core import selfinstall
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("AppKata's own setup is such a program too: an AppKata it starts is given `--data-dir`'s folder as that argument "
            "(R2.11.5). An AppKata that AppKata starts itself (**Restart AppKata** to a new version, and the installed copy's first "
            "start) begins from the user's environment as well, and is given `--data-dir`'s folder as that argument.") in said
    # the two roads the sentence names are the one function, which is what does both halves of it
    again = ast.parse(inspect.getsource(selfinstall.start_again)).body[0]
    start = next(n for n in ast.walk(again) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.Popen")
    assert ast.unparse(next(k.value for k in start.keywords if k.arg == "env")) == "child_env()"
    assert "'--data-dir', own_data_dir()" in ast.unparse(again) and "*kept" in ast.unparse(start.args[0])
    assert "start_again(" in inspect.getsource(selfinstall.launch)
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "appkata", "backend.py"), encoding="utf-8") as f:
        restart = next(n for n in ast.walk(ast.parse(f.read())) if isinstance(n, ast.FunctionDef) and n.name == "_restart_self")
    assert "selfinstall.start_again" in [ast.unparse(n.func) for n in ast.walk(restart) if isinstance(n, ast.Call)]


# Every start of a program in the source, by its kind and the environment it is given (CR1, #982).
#
# PR #1018's review, P1-12: this counted calls named `Popen` alone. A start by `subprocess.run`, a wrapper of the
# source's own, `os.startfile`, Qt, or a script handed to PowerShell passed it unseen, and one such start of an app
# was there: an MSIX app's Open ran PowerShell with AppKata's own environment, and its `Start-Process` started the
# app. How it slipped past: the reader was written from the form #982's starts had (as #985's was, for writes). The
# class is again a list kept by a reader that knows fewer forms than the language has. So every form is read, each
# start is one of three kinds, and a form the reader doesn't know fails it:
# - left running (Popen, os.startfile and its kin, Qt's openUrl and QProcess): the user's environment
#   (`env=child_env()`), or judged below, by function, with why;
# - through Windows' shell (shell_execute and what calls it): the user's, by the one swap around ShellExecuteEx
#   (windows.as_a_started_program), which this holds to be around it;
# - run to its end and read (subprocess.run and its kin, run_hidden, powershell, applog.run, flatpak.run): a command
#   of AppKata's own. It was given this process's environment, as a kind, and is given the user's since CR1 #1027,
#   as every start of `subprocess` is: at the one door they all go through (platform.start_programs_as_the_users),
#   where a start that names no environment is given child_env's, and one that names its own makes it from
#   child_env's (the tests after this one). One whose words start a program that goes on after it (`Start-Process`,
#   `gio launch`, `xdg-open`) is a start of that program, and says so where it is written (`started=True`, or
#   `env=child_env()`), or is judged.
_STARTS_GIVEN_ANOTHER_ENVIRONMENT = {
    ("appkata_core/flatpak.py", "_stream"): "a command of AppKata's, read to its end: `flatpak` with flatpak's own words over the user's (flatpak._env)",
    ("appkata_core/pkgbackend.py", "_stream"): "a command of AppKata's, read to its end: the package manager, given the user's at the door",
}
# ...and QML's own way to open a link, by file: none, since Qt starts the program for it from this process as it is.
# The window's links go through the backend's one slot, `openLink` (CR1 #1015).
_QML_OPENS_LINKS = set()
_SUBPROCESS_USES = {"run", "Popen", "DEVNULL", "PIPE", "STDOUT", "CompletedProcess", "TimeoutExpired", "CalledProcessError", "SubprocessError",
                    "list2cmdline"}
_LEFT_RUNNING = re.compile(r"^(Popen|startfile|system|popen|exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?|openUrl|openUrlExternally|startDetached|QProcess)$")
_RUN_TO_ITS_END = {"run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}       # of subprocess
_OWN_RUNNERS = {"run_hidden", "powershell"}                                                           # of windows.py
_THROUGH_THE_SHELL = {"shell_execute", "run_held", "run_script_elevated", "run_elevated"}
_WINDOWS_OWN_STARTS = re.compile(r"^(ShellExecute\w*|CreateProcess\w*|WinExec)$")
_STARTS_A_PROGRAM = re.compile(r"Start-Process|Invoke-Item|\bsaps\b|shell:AppsFolder|^(xdg-open|gtk-launch|open|explorer(\.exe)?|notepad(\.exe)?|start)\b"
                               r"|^gio (launch|open)\b|^flatpak run\b|^cmd(\.exe)? /c start\b", re.I)


def _starts_in(source: str, rel: str) -> dict:
    """Each start of a program in a Python source: {"left running" | "run to its end" | "through the shell" |
    "Windows' own": [(function, given the user's environment?, starts a program that goes on?)]}, and under
    "unknown" each use of `subprocess` this reader has no kind for."""
    import ast
    tree = ast.parse(source)
    found = {"left running": [], "run to its end": [], "through the shell": [], "Windows' own": [], "unknown": []}
    modules = {"subprocess"}                    # the names `subprocess` goes by here
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "subprocess"}
        if isinstance(node, ast.ImportFrom) and node.module in ("subprocess", "os"):
            found["unknown"] += [f"from {node.module} import {a.name}" for a in node.names
                                 if node.module == "subprocess" or _LEFT_RUNNING.match(a.name)]
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules and node.attr not in _SUBPROCESS_USES | _RUN_TO_ITS_END:
            found["unknown"].append(f"subprocess.{node.attr}")

    def users(call) -> bool:
        env = next((k.value for k in call.keywords if k.arg == "env"), None)
        started = next((k.value for k in call.keywords if k.arg == "started"), None)
        return (isinstance(env, ast.Call) and getattr(env.func, "id", getattr(env.func, "attr", None)) == "child_env" and not env.args) or \
            (isinstance(started, ast.Constant) and started.value is True)

    def goes_on(call) -> bool:
        words = [n.value for arg in call.args for n in ast.walk(arg) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        lists = [" ".join(e.value for e in arg.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
                 for arg in call.args for arg in [arg] if isinstance(arg, (ast.List, ast.Tuple))]
        return any(_STARTS_A_PROGRAM.search(w) for w in words + lists)

    def walk(node, inside, swapped):
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and inside is None else inside
            swap = swapped or (isinstance(child, ast.With) and any("as_a_started_program" in ast.unparse(i.context_expr) for i in child.items))
            if isinstance(child, ast.Call):
                name = getattr(child.func, "attr", None) or getattr(child.func, "id", None) or ""
                of = getattr(getattr(child.func, "value", None), "id", None)
                if name == "startfile":         # the shell's own start, which takes no environment: the user's by the swap around it
                    found["left running"].append((here, swap, True))
                elif _LEFT_RUNNING.match(name) and not (name in ("system", "popen") and of not in ("os", None)):
                    found["left running"].append((here, users(child), True))
                elif (name in _RUN_TO_ITS_END and (of in modules or of in ("applog", "flatpak") or (of is None and rel.endswith("flatpak.py") and name == "run"))) \
                        or name in _OWN_RUNNERS:
                    found["run to its end"].append((here, users(child), goes_on(child)))
                elif name in _THROUGH_THE_SHELL:
                    found["through the shell"].append((here, True, True))
                elif _WINDOWS_OWN_STARTS.match(name):
                    found["Windows' own"].append((here, swap, True))
            walk(child, here, swap)
    for top in tree.body:
        if isinstance(top, ast.ClassDef):
            walk(top, None, False)
        else:
            walk(ast.Module(body=[top], type_ignores=[]), None, False)
    return found


def test_the_reader_of_starts_knows_each_form_a_program_is_started_in():
    # each form a start has been or could be written in, read as the kind it is; and a form it has no kind for is named
    forms = {
        "import subprocess\ndef f():\n    subprocess.Popen(['app'])": ("left running", [("f", False, True)]),
        "import subprocess as sp\ndef f():\n    sp.Popen(['app'], env=child_env())": ("left running", [("f", True, True)]),
        "import os\ndef f(p):\n    os.startfile(p)": ("left running", [("f", False, True)]),
        "import os\ndef f(p):\n    with as_a_started_program():\n        os.startfile(p)": ("left running", [("f", True, True)]),
        "import os\ndef f(p):\n    os.execv(p, [p])\n    os.spawnlp(0, p)\n    os.system(p)": ("left running", [("f", False, True)] * 3),
        "def f(u):\n    QDesktopServices.openUrl(u)\n    QProcess.startDetached('app')": ("left running", [("f", False, True)] * 2),
        "import subprocess\ndef f():\n    subprocess.run(['git', 'status'])": ("run to its end", [("f", False, False)]),
        "import subprocess\ndef f():\n    subprocess.check_output(['gio', 'launch', 'x.desktop'])": ("run to its end", [("f", False, True)]),
        "import subprocess\ndef f():\n    subprocess.run(['xdg-open', p], env=child_env())": ("run to its end", [("f", True, True)]),
        "def f(n):\n    windows.powershell('Start-Process (\"shell:AppsFolder\\\\\" + $env:N)', {'N': n})": ("run to its end", [("f", False, True)]),
        "def f(n):\n    windows.powershell('saps $env:N', {'N': n}, started=True)": ("run to its end", [("f", True, True)]),
        "def f(n):\n    powershell('Get-AppxPackage')\n    run_hidden(['icacls', n])\n    applog.run(['apt', 'list'])": ("run to its end", [("f", False, False)] * 3),
        "def f():\n    windows.shell_execute('setup.exe', '/S')\n    run_held(f, s, p)": ("through the shell", [("f", True, True)] * 2),
        "def f(i):\n    shell32.ShellExecuteExW(i)": ("Windows' own", [("f", False, True)]),
        "def f(i):\n    with as_a_started_program():\n        ok = shell32.ShellExecuteExW(i)": ("Windows' own", [("f", True, True)]),
        "def f(i):\n    kernel32.CreateProcessW(i)": ("Windows' own", [("f", False, True)]),
        "from subprocess import Popen\ndef f():\n    Popen(['app'])": ("unknown", ["from subprocess import Popen"]),
        "from os import startfile": ("unknown", ["from os import startfile"]),
        "import subprocess\ndef f():\n    subprocess.getstatus('app')": ("unknown", ["subprocess.getstatus"]),
    }
    for source, (kind, starts) in forms.items():
        found = _starts_in(source, "appkata_core/x.py")
        assert found[kind] == starts, (source, found)
        assert kind in ("unknown", "left running") or not found["unknown"], (source, found)
    assert _starts_in("def f():\n    run(['remotes'])", "appkata_core/flatpak.py")["run to its end"] == [("f", False, False)]      # flatpak.py's own `run`
    assert _starts_in("def f(c):\n    c.execute('SELECT 1')\n    bus.call('x')\n    app.exec()", "appkata_core/db.py") == \
        {"left running": [], "run to its end": [], "through the shell": [], "Windows' own": [], "unknown": []}      # a database's, D-Bus's and Qt's own


# CR1 #1015 (found with #982's class test). #982 gave every app AppKata starts one environment, and two roads were
# left as "known" in the list above: the file manager a folder opens in (`xdg-open`, `open`, `os.startfile` with no
# environment named) and the program a link opens in, which Qt started for the window (`Qt.openUrlExternally` in
# five QML files) and for the backend (`QDesktopServices.openUrl`). Each was given AppKata's own: the AppImage's
# Python names, the Windows build's Qt paths and, on Windows, that build's folder for the loader (#1018's round 2).
# How it slipped past: #982's finding was an app's Open, and these start a program without being an Open; the
# class test found them and judged them. The class is #982's, a program started with whatever this process
# happens to hold, so both are one road now (desktop._open), run here on each system to a stand-in that writes
# down what it was given, and the window has no way to a link but the backend's slot.
@pytest.mark.parametrize("system, program", [("linux", "xdg-open"), ("macos", "open")])
def test_a_folder_and_a_link_are_opened_by_a_program_given_the_users_environment(monkeypatch, tmp_path, system, program):
    import subprocess
    from appkata_core import desktop, platform
    monkeypatch.setattr(os, "environ", dict(_USERS))
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))      # on Windows: its own copy is this stand-in too
    platform.set_own("APPKATA_DATA", "/tmp/demo")                               # `--data-dir /tmp/demo`
    platform.set_own("QT_QPA_PLATFORM", "offscreen")
    os.environ.update({"APPKATA_SET": "PYTHONPATH PYTHONNOUSERSITE", "PYTHONPATH": "/tmp/.mount/usr/lib", "PYTHONNOUSERSITE": "1"})     # AppRun's
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw.get("env"))))
    monkeypatch.setattr(desktop, "OS", system)
    folder = str(tmp_path / "apps" / "new")
    desktop.open_folder(folder)
    assert os.path.isdir(folder) and started == [([program, folder], _USERS)]
    del started[:]
    assert desktop.open_link("https://example.org/jo/app/releases") is True
    assert started == [([program, "https://example.org/jo/app/releases"], _USERS)]
    # a text with no scheme is no link, and starts nothing: an option of the program's, a path, a drive's letter
    del started[:]
    for text in ("", "--help", "-a Calculator", "docs/guide.md", "/usr/bin/true", "C:\\Windows\\notepad.exe", "c:calc.exe", "//example.org/x", "1x:y"):
        assert desktop.open_link(text) is False, text
    assert started == []
    for link in ("mailto:jo@example.org", "appkata://add/https%3A%2F%2Fexample.org%2Fjo%2Fapp", "flathub:org.example.App"):
        assert desktop.open_link(link) is True
    assert [cmd for cmd, env in started] == [[program, "mailto:jo@example.org"], [program, "appkata://add/https%3A%2F%2Fexample.org%2Fjo%2Fapp"],
                                             [program, "flathub:org.example.App"]] and all(env == _USERS for _, env in started)
    # where the desktop has no such program, a link says so in the App log and the folder's caller is told
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError(2, "No such file or directory", program)))
    assert desktop.open_link("https://example.org") is False
    with pytest.raises(OSError):
        desktop.open_folder(folder)


# #1042's review, P1-251 (security, Med, a regression of #1015's own). #1015 took a link's opening from Qt
# (`Qt.openUrlExternally`, which parses the text into a QUrl and hands the desktop its encoded form, or nothing) and
# gave the raw text to the desktop. On Windows that is `os.startfile`, the shell, which writes the address into the
# registered program's command line as it gets it: `[x](myapp:a" --flag="b)` in a README added arguments of its own to
# a program registered as `"app.exe" "%1"`. How it slipped past: #1015's test held who is started and with what
# environment, and its rows of "no link" were texts with no scheme; nothing asked what a link's own characters do to
# the one argument. The class: a third party's text handed to a program as an argument it can end. So the rule is the
# road's, on every system: a link's text holds nothing a URL doesn't, and what is handed on is visible ASCII.
@pytest.mark.parametrize("system", ["windows", "linux", "macos"])
def test_a_link_is_handed_to_the_desktop_fully_encoded_or_not_at_all(monkeypatch, system):
    import contextlib
    import inspect
    import subprocess
    from appkata_core import desktop, platform
    monkeypatch.setattr(os, "environ", dict(_USERS))
    monkeypatch.setattr(platform, "_own", {})
    monkeypatch.setattr(platform, "windows_environment", lambda: dict(os.environ))
    handed = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: handed.append(cmd[-1]))
    monkeypatch.setattr(os, "startfile", handed.append, raising=False)
    if system == "windows":
        from appkata_core import windows
        monkeypatch.setattr(windows, "as_a_started_program", contextlib.nullcontext)
    monkeypatch.setattr(desktop, "OS", system)
    refused = ['myapp:a" --flag="b', 'myapp://x" --inject', 'https://example.org/" --flag="a b', "https://example.org/a b",
               "https://example.org/a\tb", "https://example.org/a\nb", "https://example.org/a\x00b", "https://example.org/a\x7fb",
               "https://example.org/%zz", 'mailto:jo@example.org" /x']
    # A blank outside ASCII is refused as a space is, never escaped: the rule's `\s` alone holds these (U+0085 is
    # a control character too). The one row for them was `"https://example.org/a\u00a0b\u2028"[:21] + " "`, whose
    # slice cut both blanks off and left the plain space of the row above, so nothing held it: with `\s` taken out
    # of the rule this test passed (#1042's review, P2-53, Low, a test gap; the decision A, such a link is refused).
    # The class: a row made by an expression nobody reads the value of. So the rows are written out, one for each
    # blank Unicode has outside ASCII, and each is checked to be the character it says.
    blanks = "\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
    assert len(blanks) == 19 and all(blank.isspace() and ord(blank) > 0x7f for blank in blanks)
    assert blanks == "".join(chr(n) for n in range(0x80, 0x110000) if chr(n).isspace())           # (every one there is)
    refused += [f"https://example.org/a{blank}b" for blank in blanks] + ["https://example.org/a\u00a0", "\u3000https://example.org/a",
                                                                        "https://ex\u2028ample.org/", "mailto:jo\u202f@example.org"]
    assert not [text for text in refused[-23:] if re.search(r"[\x00-\x20]", text)]          # (refused for its blank outside ASCII alone)
    for text in refused:
        assert desktop.open_link(text) is False and desktop.link_address(text) == "" and desktop.link_faults(text), text
    assert handed == []
    # The walk thru of Dec 29 (decision 12): a link that is refused opened nothing without a word, and a click that
    # does nothing reads as a window that doesn't work. It stays refused, and says why where it was clicked: every
    # fault it has, each by its code, from which its words are made (the owner's rules for a message). The class is
    # "a refusal nobody is told of", so each kind of fault is a row, alone and with every other, and each blank.
    faults = {"https://example.org/a b": ["link-space"], "https://example.org/a\u3000b": ["link-space"], "https://example.org/a\tb": ["link-control-character"],
              "https://example.org/a\x00b": ["link-control-character"], "https://example.org/a\x7fb": ["link-control-character"],
              "https://example.org/a\u0085b": ["link-control-character"], 'https://example.org/"': ["link-quote"],
              "https://example.org/<a>": ["link-not-in-a-url"], "https://example.org/a\\b": ["link-not-in-a-url"], "https://example.org/{a|b}^`": ["link-not-in-a-url"],
              "https://example.org/%zz": ["link-escape"], "https://example.org/100%": ["link-escape"], "https://example.org/%4": ["link-escape"],
              "https://example.org/\ud800": ["link-half-a-character"], "example.org/jo/app": ["link-no-scheme"], "docs/guide.md": ["link-no-scheme"],
              "#top": ["link-no-scheme"], "C:\\Users\\jo": ["link-no-scheme", "link-not-in-a-url"], "": ["link-required"],
              'myapp:a" --flag="b': ["link-space", "link-quote"], 'https://example.org/" --flag="a b': ["link-space", "link-quote"],
              'a b"<%\x01\udfff': ["link-no-scheme", "link-space", "link-control-character", "link-quote", "link-not-in-a-url", "link-escape",
                                   "link-half-a-character"]}
    for text, codes in faults.items():
        assert desktop.link_faults(text) == codes and desktop.link_address(text) == "" and desktop.open_link(text) is False, (text, desktop.link_faults(text))
    for blank in blanks:
        assert desktop.link_faults(f"https://example.org/a{blank}b") == ["link-control-character" if blank == "\u0085" else "link-space"], hex(ord(blank))
    assert handed == []
    # every code there is has a row above, and its words: what a link that opens has, after the label that says what
    # the message is about, since a link has no field for it to stand under
    # (the words are the one table's, `wording.TABLE`: a fault's text there starts with the label it is given, and
    # what follows is the fault's own. `desktop` holds the codes and none of the words)
    from appkata_core import wording
    words = {}
    for code in wording.codes("link-"):
        line = wording.say(code, label="\0")
        assert line.startswith("\0 ") and "\0" not in line[1:], code
        words[code] = line[2:]
    named = {name: value for name, value in vars(desktop).items() if isinstance(value, str) and name.isupper() and value.startswith("link-")}
    assert not hasattr(desktop, "LINK_FAULTS") and sorted(named.values()) == sorted(words) and len(named) == 8
    assert set(words) == {code for codes in faults.values() for code in codes} and len(set(words.values())) == len(words) == 8
    said = " ".join(reqdocs.item("R1.3").split())
    for code, fault in words.items():
        assert re.fullmatch(r"link(-[a-z]+)+", code) and f"{fault}" in said, code
        assert (fault == "is required") == (code == desktop.LINK_REQUIRED) and (code == desktop.LINK_REQUIRED or re.match(r"must (have|start with) ", fault)), code
        assert "AppKata" not in fault and not fault.endswith(".") and not re.search(r"\b(isn't|not|cannot|can't|invalid|wrong)\b", fault), code
    assert desktop.link_refusal(["link-space", "link-quote"]).split("\n") == [f"Link address {words['link-space']}", f"Link address {words['link-quote']}"]
    assert ("A link that is refused says why where it was clicked, in a message (R5.5) with each fault it has on a line of its own, never only "
            'the first, each starting "Link address"') in said
    assert 'a link with nothing in it says "Link address is required" and nothing else.' in said
    as_handed = {"https://example.org/jo/app/releases": "https://example.org/jo/app/releases",
                 "https://example.org/a%20b?q=%22x%22#top": "https://example.org/a%20b?q=%22x%22#top",       # escaped already: as it is
                 "https://ex\u00e4mple.org/stra\u00dfe": "https://ex%C3%A4mple.org/stra%C3%9Fe",           # no letter outside ASCII is handed on
                 "myapp:a\uff02b": "myapp:a%EF%BC%82b",                    # nor a `"` in the making (U+FF02)
                 "https://example.org/a\u200bb": "https://example.org/a%E2%80%8Bb",       # (a zero-width space is no blank: escaped)
                 "https://[2001:db8::1]:8443/it's?a=b&c=(d)": "https://[2001:db8::1]:8443/it's?a=b&c=(d)",
                 "mailto:jo@example.org": "mailto:jo@example.org", "flathub:org.example.App": "flathub:org.example.App",
                 "appkata://add/https%3A%2F%2Fexample.org%2Fjo%2Fapp": "appkata://add/https%3A%2F%2Fexample.org%2Fjo%2Fapp"}
    for text, address in as_handed.items():
        assert desktop.open_link(text) is True, text
    assert handed == list(as_handed.values())
    # the rule itself, whatever the text: what is handed on is visible ASCII with no `"`
    for text in refused + list(as_handed) + list(faults):
        assert re.fullmatch(r'[!#-~]*', desktop.link_address(text)), text
        assert bool(desktop.link_faults(text)) == (desktop.link_address(text) == ""), text         # a fault, or an address: one rule
    source = inspect.getsource(desktop._open)
    assert source.count("os.startfile(what)") == 1 and "link_address(url)" in inspect.getsource(desktop.open_link)
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("The program a link opens in is handed the link's address and nothing else. A link is opened as it is written or not at "
            "all: a text with a space, a `\"`, a control character, anything else no URL holds as it is, or no scheme opens nothing, "
            "and a character outside ASCII is handed on as the escapes of its UTF-8. A blank outside ASCII (a no-break space, a "
            "line separator, an ideographic space) is refused as a space is, never escaped.") in said


def test_every_link_the_window_opens_goes_through_the_backends_one_slot():
    """The class's other half: no QML file opens a link by Qt, the backend's slot and its own link (a self-managed
    AppKata's releases page) are the one function, and R1.3 names the two programs."""
    import ast
    import inspect
    from appkata import app                     # (the backend's source is read, never imported: it needs Qt)
    from appkata_core import desktop
    qml = os.path.join(os.path.dirname(inspect.getsourcefile(app)), "qml")
    opened = {}
    for name in sorted(n for n in os.listdir(qml) if n.endswith(".qml")):
        with open(os.path.join(qml, name), encoding="utf-8") as f:
            text = f.read()
        assert not re.search(r"openUrlExternally|QDesktopServices", text), name
        if n := len(re.findall(r"\bbackend\.openLink\(", text)):
            opened[name] = n
    assert opened == {"AppDetail.qml": 5, "ExploreDialog.qml": 1, "Main.qml": 1, "ReviewDialog.qml": 1, "SourcesView.qml": 1}
    with open(os.path.join(os.path.dirname(qml), "backend.py"), encoding="utf-8") as f:
        source = f.read()
    assert "QDesktopServices" not in source and "openUrl(" not in source
    slot = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "openLink")
    assert [ast.unparse(n) for n in ast.walk(slot) if isinstance(n, ast.Call)] == ["Slot(str)", "self._open_link(url)"]
    install = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "_install")
    assert "self._open_link(url + '/releases')" in ast.unparse(install)
    # ...which is the one place the backend opens a link, after it has said why of one that is refused (R1.3)
    road = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "_open_link")
    assert [ast.unparse(n) for n in ast.walk(road) if isinstance(n, ast.Call)] == [
        "desktop.link_faults(url)", "desktop.open_link(url)", "self._toast.emit('error', desktop.link_refusal(faults))", "desktop.link_refusal(faults)"]
    assert source.count("desktop.open_link(") == 1
    assert "_open(address)" in inspect.getsource(desktop.open_link) and "_open(path)" in inspect.getsource(desktop.open_folder)
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("A program AppKata starts that isn't AppKata (an installed app by **Open**, a setup or an uninstaller, the editor a log "
            "opens in, the file manager a folder opens in, the program a link opens in) is given the user's environment") in said


# CR1 #1027 (#1018's round 1, with its audit of starts; and its round 2 for Windows' loader). #982 gave every app
# AppKata starts the user's environment, and the commands it runs to their end kept AppKata's own, as "a kind" the
# audit below counted and didn't judge: git, gpg, flatpak, the package manager and PowerShell, about sixty runs.
# From the AppImage a git credential helper or hook in Python ran with `PYTHONNOUSERSITE=1` and the AppImage's
# `PYTHONPATH`, and R1.3's words cover a command as they cover an app. How it slipped past: #982's finding was an
# app's Open, so its rule was written at each start of an app, and a command was read as AppKata's own business.
# The class is #982's still, a program started with whatever this process happens to hold, and at sixty calls a
# rule at each is sixty places to forget it. So it has one home: the door every start of `subprocess` goes through,
# which AppKata's start opens first thing. Held here: what the door gives a program, by running one; that AppKata's
# start makes it before anything else; and that no start in the source is given `os.environ`, whole or as the base
# of an environment of its own (the one way left to hand a program AppKata's).
def test_once_appkata_has_started_a_command_it_runs_to_its_end_is_given_the_users_environment(monkeypatch, tmp_path):
    from appkata_core import gitsig, platform
    monkeypatch.setattr(subprocess.Popen, "__init__", subprocess.Popen.__init__)        # (put back after the test)
    monkeypatch.setattr(platform, "_own", {})
    for name in ("APPKATA_SET", "PYTHONPATH", "PYTHONNOUSERSITE", "APPKATA_WAS_PYTHONPATH", "APPKATA_DATA", "GIT_TERMINAL_PROMPT"):
        monkeypatch.delenv(name, raising=False)
    said = [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
    users = dict(os.environ)
    # as AppKata is in its AppImage with `--data-dir`: AppRun's Python names, with what the user had under one of them
    platform.set_own("APPKATA_DATA", str(tmp_path / "demo"))
    # (the user's own value is a folder as this system writes one. It was `/home/u/lib` everywhere, which on Windows
    # the shell git runs an alias in, MSYS's, rewrites for a Windows program: `C:/Program Files/Git/home/u/lib` came
    # back, the test's own doing and none of AppKata's: #1042's Windows VM run, item 5)
    users_lib = str(tmp_path / "home" / "u" / "lib")
    for name, value in {"APPKATA_SET": "PYTHONPATH PYTHONNOUSERSITE", "PYTHONNOUSERSITE": "1", "APPKATA_WAS_PYTHONPATH": users_lib,
                        "PYTHONPATH": str(tmp_path / "mount" / "usr" / "lib")}.items():
        monkeypatch.setenv(name, value)
    theirs = {**users, "PYTHONPATH": users_lib}
    before = json.loads(subprocess.run(said, capture_output=True, text=True, check=True).stdout)
    assert before["PYTHONNOUSERSITE"] == "1" and before["APPKATA_DATA"] == str(tmp_path / "demo")      # the fault: this process's own
    platform.start_programs_as_the_users()
    # each way `subprocess` starts a program, naming no environment
    for run in (lambda: subprocess.run(said, capture_output=True, text=True, check=True).stdout, lambda: subprocess.check_output(said, text=True),
                lambda: subprocess.Popen(said, stdout=subprocess.PIPE, text=True).communicate()[0]):
        given = json.loads(run())
        assert {name: given.get(name) for name in theirs} == theirs and not {"APPKATA_SET", "PYTHONNOUSERSITE", "APPKATA_DATA", "APPKATA_WAS_PYTHONPATH"} & set(given)
    assert os.environ["PYTHONNOUSERSITE"] == "1" and os.environ["APPKATA_DATA"] == str(tmp_path / "demo")       # AppKata's own is as it was
    # one that names its own is given that one
    assert json.loads(subprocess.run(said, capture_output=True, text=True, env={"ONLY": "this"}).stdout).get("ONLY") == "this"
    # `None` named is no environment named, by keyword and by position: the user's. By position it was left alone, and
    # the program inherited this process's own, what the door is there to stop (#1042's review, P1-254; no start in
    # src passes eleven arguments by position, so nothing asked). An environment given by position is that one.
    at = list(inspect.signature(subprocess.Popen).parameters).index("env")
    assert at == 10
    by_position = lambda env: subprocess.Popen(said, -1, None, None, subprocess.PIPE, None, None, True, False, None, env, True).communicate()[0]
    for run in (lambda: subprocess.run(said, capture_output=True, text=True, check=True, env=None).stdout, lambda: by_position(None)):
        given = json.loads(run())
        assert {name: given.get(name) for name in theirs} == theirs and not {"APPKATA_SET", "PYTHONNOUSERSITE", "APPKATA_DATA", "APPKATA_WAS_PYTHONPATH"} & set(given)
    assert json.loads(by_position({**users, "ONLY": "this"})).get("ONLY") == "this"
    # git, which makes its own from the user's: a program git runs (here an alias) has the user's Python names, and git's own
    alias = "!" + " ".join(f"'{part}'" for part in said)
    given = json.loads(gitsig.git(None, "-c", f"alias.said={alias}", "said"))
    # (the same folder, in whichever slashes that shell hands it on)
    assert os.path.normcase(os.path.normpath(given.get("PYTHONPATH", ""))) == os.path.normcase(users_lib), given.get("PYTHONPATH")
    assert "PYTHONNOUSERSITE" not in given and "APPKATA_DATA" not in given
    assert (given["GIT_TERMINAL_PROMPT"], given["LC_ALL"]) == ("0", "C")


def _whole_environment_in(source: str) -> list[str]:
    """The functions of a Python source that take this process's environment whole (`os.environ` as a value: copied,
    spread into another, passed on, or kept under a name), each once; "" for the module's own level. A read of one
    name (`os.environ.get(...)`, `os.environ[...]`, `name in os.environ`) and a write are none."""
    import ast
    tree = ast.parse(source)
    parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = []
    for node in ast.walk(tree):
        whole = isinstance(node, ast.Attribute) and node.attr == "environ" or isinstance(node, ast.Name) and node.id == "environ"
        if not whole:
            continue
        up = parent.get(node)
        if isinstance(up, ast.Attribute) and up.attr in ("get", "setdefault", "pop", "update", "__contains__") or isinstance(up, ast.Subscript) and up.value is node \
                or isinstance(up, ast.Compare) and node in up.comparators or isinstance(up, (ast.ImportFrom, ast.alias)):
            continue
        inside = up
        while inside is not None and not isinstance(inside, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = parent.get(inside)
        name = inside.name if inside is not None else ""
        if name not in found:
            found.append(name)
    return found


# Each function of the source that takes `os.environ` whole, and why it may: none of them hands it to a program.
_TAKES_THE_ENVIRONMENT_WHOLE = {
    ("appkata_core/platform.py", "note_before_imports"): "reads what the user's holds before an import writes over it",
    ("appkata_core/platform.py", "child_env"): "makes the user's environment of it: the one place a program's environment comes from",
    ("appkata_core/windows.py", "__enter__"): "the swap: what Windows' own copy is changed from, to child_env's",
    ("appkata_core/sandbox.py", "given_display"): "reads which display a launcher will give an app",
    ("appkata_core/sandbox.py", "compositor_globals"): "reads where the compositor's socket is",
    ("appkata/app.py", "draws_in_software"): "reads which backend the user named for Qt Quick",
    ("appkata/app.py", "basic_style"): "reads whether the user named a style",
}


def test_no_start_in_the_source_is_given_this_processs_own_environment():
    forms = {"import os\ndef f():\n    run(cmd, env={**os.environ, 'LC_ALL': 'C'})": ["f"], "import os\ndef f():\n    env = dict(os.environ)": ["f"],
             "import os\ndef f():\n    return os.environ.copy()": ["f"], "import os\ndef f(env=None):\n    env = os.environ if env is None else env": ["f"],
             "import os\nE = os.environ": [""], "from os import environ\ndef f():\n    run(cmd, env=environ)": ["f"],
             "import os\ndef f():\n    run(cmd, env=os.environ)\n    g(os.environ)": ["f"],
             "import os\ndef f(n):\n    return os.environ.get(n) or os.environ[n] or n in os.environ or os.environ.setdefault(n, '')": [],
             "def f():\n    return {**child_env(), 'LC_ALL': 'C'}": []}
    for source, functions in forms.items():
        assert _whole_environment_in(source) == functions, source
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    found = set()
    for folder, _dirs, files in os.walk(src):
        for file in (f for f in files if f.endswith(".py")):
            with open(os.path.join(folder, file), encoding="utf-8") as f:
                found |= {(os.path.relpath(os.path.join(folder, file), src).replace(os.sep, "/"), name) for name in _whole_environment_in(f.read())}
    assert found == set(_TAKES_THE_ENVIRONMENT_WHOLE), found ^ set(_TAKES_THE_ENVIRONMENT_WHOLE)


def _environments_written_out_in(source: str) -> list[str]:
    """The functions of a source that name an environment at a call (`env={...}`) without making it from the user's:
    a dict written out there that has no `**child_env()` or `**git_env(...)` in it. `git(..., env={...})` is none:
    gitsig.git's `env` is the run's own settings, which it lays over git_env itself."""
    import ast
    tree, found = ast.parse(source), []
    for function in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.Lambda))):
        for call in (n for n in ast.walk(function) if isinstance(n, ast.Call)):
            if getattr(call.func, "id", getattr(call.func, "attr", "")) == "git":
                continue
            for keyword in call.keywords:
                if keyword.arg == "env" and isinstance(keyword.value, ast.Dict) and not any(
                        key is None and re.search(r"\b(child_env|git_env)\(", ast.unparse(value))
                        for key, value in zip(keyword.value.keys, keyword.value.values)):
                    found.append(getattr(function, "name", "lambda"))
    return sorted(set(found))


# #1042's review, P1-256: the audit above reads `os.environ` taken whole, so an environment written out at a call
# from a few of its names (forges._git_out's `{"GIT_TERMINAL_PROMPT": "0", "PATH": ..., "HOME": ...}`, the base's
# from `os.environ.get`, #1027's from child_env) passed it, and P1-203 couldn't be seen by the test meant to hold
# R1.3's sentence. Its class is the audit's own, a check that reads less than it says: so the forms come first.
def test_no_start_in_the_source_is_given_an_environment_written_out_at_the_call():
    forms = {"def f():\n    run(cmd, env={'GIT_TERMINAL_PROMPT': '0', 'PATH': users.get('PATH', ''), 'HOME': users.get('HOME', '')})": ["f"],
             "import os\ndef f():\n    run(cmd, env={'PATH': os.environ.get('PATH', '')})": ["f"],
             "def f():\n    Popen(cmd, env={})": ["f"], "def f():\n    sp.run(cmd, env={**settings, 'LC_ALL': 'C'})": ["f"],
             "g = lambda: run(cmd, env={'A': '1'})": ["lambda"],
             "def f():\n    run(cmd, env={**child_env(), 'LC_ALL': 'C'})": [], "def f():\n    run(cmd, env={**git_env(), 'LC_ALL': 'C'})": [],
             "def f():\n    run(cmd, env={**platform.child_env(), **(env or {})})": [], "def f():\n    run(cmd, env=git_env({'LC_ALL': 'C'}))": [],
             "def f():\n    git(repo, 'log', env={'GNUPGHOME': home})\n    gitsig.git(repo, 'log', env={'GNUPGHOME': home})": []}
    for source, functions in forms.items():
        assert _environments_written_out_in(source) == functions, source
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    found = set()
    for folder, _dirs, files in os.walk(src):
        for file in (f for f in files if f.endswith(".py")):
            with open(os.path.join(folder, file), encoding="utf-8") as f:
                found |= {(os.path.relpath(os.path.join(folder, file), src).replace(os.sep, "/"), name) for name in _environments_written_out_in(f.read())}
    assert found == set(), found


def test_appkatas_start_opens_the_door_before_anything_is_started_and_r1_3_names_the_commands():
    import ast
    import inspect
    from appkata import app
    from appkata_core import platform
    main = ast.parse(inspect.getsource(app.main)).body[0]
    calls = [ast.unparse(n.func) for n in ast.walk(main) if isinstance(n, ast.Call)]
    order = [ast.unparse(n.value.func) for n in main.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)]
    assert calls.count("start_programs_as_the_users") == 1 and order[0] in ("use_the_console", "start_programs_as_the_users")
    text = inspect.getsource(app.main)
    assert text.index("start_programs_as_the_users()") < min(text.index(word) for word in ("install_self()", "set_own(", "applog.setup()", "QApplication("))
    # the door is `subprocess.Popen`'s own making, which `run` and its kin all come to (the test above runs each)
    door = inspect.getsource(platform.start_programs_as_the_users)
    assert "subprocess.Popen.__init__ = init" in door and 'kw["env"] = child_env()' in door and "with as_a_started_program():" in door
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("A command AppKata runs to its end and reads (git, gpg, flatpak, the package manager, PowerShell) is such a program too, and "
            "is given the user's environment with the command's own settings over it.") in said


def test_every_program_the_source_starts_is_given_the_users_environment_or_is_judged():
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    judged, counted, qml = set(), {}, set()
    for folder, _dirs, files in os.walk(src):
        for file in files:
            path = os.path.join(folder, file)
            rel = os.path.relpath(path, src).replace(os.sep, "/")
            if file.endswith(".qml"):
                with open(path, encoding="utf-8") as f:
                    if re.search(r"openUrlExternally|QProcess|startDetached", f.read()):
                        qml.add(file)
            if not file.endswith(".py"):
                continue
            with open(path, encoding="utf-8") as f:
                found = _starts_in(f.read(), rel)
            assert not found["unknown"], (rel, found["unknown"])
            for kind, starts in found.items():
                counted[kind] = counted.get(kind, 0) + len(starts)
                # the user's environment, or judged: every one left running, and one run to its end that starts a program
                judged |= {(rel, function) for function, users, goes_on in starts if not users and (goes_on or kind == "left running")}
    assert judged == set(_STARTS_GIVEN_ANOTHER_ENVIRONMENT), judged ^ set(_STARTS_GIVEN_ANOTHER_ENVIRONMENT)
    assert qml == _QML_OPENS_LINKS, qml ^ _QML_OPENS_LINKS
    # the reader reads: each kind is there in the numbers the source has it in, and Windows' own start is the one, in its swap
    assert counted["left running"] >= 12 and counted["run to its end"] >= 60 and counted["through the shell"] >= 8, counted
    assert counted["Windows' own"] == 1 and counted["unknown"] == 0, counted
    said = " ".join(reqdocs.item("R1.3").split())
    assert ("A program AppKata starts that isn't AppKata (an installed app by **Open**, a setup or an uninstaller, the editor a log "
            "opens in, the file manager a folder opens in, the program a link opens in) is given the user's environment, as the app "
            "menu or the Start menu gives it: what AppKata's packaging and its own start set for AppKata alone isn't passed on") in said
    assert "It is given the user's environment (R1.3), also when Windows' shell starts it" in " ".join(reqdocs.item("R15.16").split())
