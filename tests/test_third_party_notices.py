"""The license files the AppImage and the installer carry (the walk thru of 2026-10-30, item 1):
LICENSE.txt and THIRD-PARTY-NOTICES.txt, which scripts/third_party_notices.py writes into both builds
and checks there. docs/reviews/followups-license-files.md has the findings.

How they were missed: the builds were checked for what AppKata needs to run (Qt's plugins and QML,
no ICU on Windows, the libraries the AppImage takes from the host), and nothing read them for what
the licenses of the parts they carry ask of a copy: AppKata's GPL text, the LGPL and Qt's notices,
those of the libraries Python and Qt are built with. The AppImage carried Python's own LICENSE.txt
only because python-build-standalone's tarball has it; the Windows build carried none.
The class: a part a build carries whose license goes unmet. check takes every library in a build to
the one part whose section gives its license, so a library that comes in with a new input stops the
build until the notices give it, and a Qt library from a repository they don't list stops it too."""

import os
import re
import sys

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import third_party_notices as tpn  # noqa: E402

SP = "usr/python/lib/python3.14/site-packages/"
# a library of each kind each build carries, where the build puts it
LIBS = {
    "linux": {
        "usr/python/bin/python3.14": "python", "usr/python/lib/libpython3.14.so.1.0": "python",
        "usr/python/lib/python3.14/lib-dynload/_dbm.cpython-314-x86_64-linux-gnu.so": "python",
        "usr/python/lib/libtcl9.0.so": "python",
        SP + "PySide6/Qt/lib/libQt6Core.so.6": "qt", SP + "PySide6/Qt/lib/libQt6WaylandClient.so.6": "qt",
        SP + "PySide6/Qt/lib/libQt6EglFSDeviceIntegration.so.6": "qt", SP + "PySide6/Qt/lib/libQt6Lottie.so.6": "qt",
        SP + "PySide6/Qt/plugins/platforms/libqxcb.so": "qt", SP + "PySide6/Qt/qml/QtQuick/libqtquick2plugin.so": "qt",
        SP + "PySide6/Qt/libexec/qmlcachegen": "qt",
        SP + "PySide6/QtCore.abi3.so": "pyside", SP + "PySide6/libpyside6.abi3.so.6.11": "pyside",
        SP + "PySide6/Qt/plugins/designer/libPySidePlugin.so": "pyside", SP + "shiboken6/Shiboken.abi3.so": "pyside",
        SP + "PySide6/Qt/lib/libicuuc.so.73": "icu", SP + "PySide6/Qt/lib/libxcb-cursor.so.0": "xcb",
        SP + "re2/_re2.cpython-314-x86_64-linux-gnu.so": "re2",
    },
    "windows": {
        "appkata.exe": "pyinstaller", "_internal/python314.dll": "python", "_internal/_ssl.pyd": "python",
        "_internal/libcrypto-3.dll": "python", "_internal/VCRUNTIME140.dll": "msvc",
        "_internal/PySide6/Qt6Core.dll": "qt", "_internal/PySide6/Qt6QuickTimeline.dll": "qt",
        "_internal/PySide6/plugins/platforms/qwindows.dll": "qt", "_internal/PySide6/qml/QtQuick/qtquick2plugin.dll": "qt",
        "_internal/PySide6/pyside6.abi3.dll": "pyside", "_internal/PySide6/QtCore.pyd": "pyside",
        "_internal/PySide6/MSVCP140.dll": "msvc", "_internal/shiboken6/Shiboken.pyd": "pyside",
        "_internal/shiboken6/VCRUNTIME140_1.dll": "msvc",
        # google-re2's wheel: its module, and the C++ runtime library it brings under a name of its own
        "_internal/re2/_re2.cp314-win_amd64.pyd": "re2",
        "_internal/google_re2.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll": "msvc",
    },
}
MIT = ("Copyright (c) 2026 A. Author\n\nPermission is hereby granted, free of charge, to any person obtaining a copy of "
       "this software and associated documentation files (the \"Software\"), to deal in the Software without "
       "restriction.\n")


def _tree(path, platform, extra=()):
    for rel in list(LIBS[platform]) + list(extra):
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes((b"\x7fELF" if platform == "linux" else b"MZ\x90\x00") + b"\0" * 60)
    (path / "usr" / "lib" / "appkata").mkdir(parents=True, exist_ok=True)
    (path / "README.txt").write_text("not a library\n")
    return path


def _built(path, platform, python_license=None):
    """What the builds copy from their inputs, as the real ones look."""
    if platform == "linux":
        (path / "xcb-util").mkdir(parents=True)
        (path / "xcb-util" / "libxcb-cursor0").write_text("Upstream-Name: xcb-util-cursor\n" + MIT)
    else:
        for d in ("python", "truststore", "pyinstaller"):
            (path / d).mkdir(parents=True)
        (path / "python" / "LICENSE.txt").write_text(python_license if python_license is not None else
                                                     "A. HISTORY OF THE SOFTWARE\n\nAdditional Conditions for this "
                                                     "Windows binary build\n-----\n\nThis program is linked with ...\n")
        (path / "truststore" / "LICENSE").write_text(MIT)
        (path / "pyinstaller" / "COPYING.txt").write_text("The PyInstaller licensing terms\n" + MIT)
    return path


@pytest.fixture(params=["linux", "windows"])
def made(request, tmp_path):
    platform = request.param
    tree = _tree(tmp_path / "tree", platform)
    tpn.write(platform, str(tree), str(_built(tmp_path / "built", platform)))
    return platform, tree


def _notices(platform, tree):
    return (tree / tpn.PLACE[platform] / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")


def test_a_build_without_the_files_fails_the_check(tmp_path):
    for platform in ("linux", "windows"):
        found = tpn.problems(platform, str(_tree(tmp_path / platform, platform)))
        assert f"no {os.path.join(tpn.PLACE[platform], 'LICENSE.txt')}" in found
        assert f"no {os.path.join(tpn.PLACE[platform], 'THIRD-PARTY-NOTICES.txt')}" in found


def test_with_them_written_it_passes(made):
    platform, tree = made
    assert tpn.problems(platform, str(tree)) == []
    assert (tree / tpn.PLACE[platform] / "LICENSE.txt").read_text(encoding="utf-8") == open(os.path.join(ROOT, "LICENSE"), encoding="utf-8").read()


def test_each_library_is_one_parts(tmp_path):
    for platform, libs in LIBS.items():
        for rel, key in libs.items():
            assert tpn.parts_of(rel, platform) == [key], rel


def test_a_library_no_part_takes_fails_it(made, tmp_path):
    platform, tree = made
    stray = "usr/lib/libstray.so.1" if platform == "linux" else "_internal/stray/stray.dll"
    _tree(tree, platform, [stray])
    assert tpn.problems(platform, str(tree)) == [f"{stray}: no part the notices give"]


def test_a_qt_library_of_a_repository_the_notices_dont_list_fails_it(made):
    platform, tree = made
    charts = SP + "PySide6/Qt/lib/libQt6Charts.so.6" if platform == "linux" else "_internal/PySide6/Qt6Charts.dll"
    _tree(tree, platform, [charts])
    assert tpn.problems(platform, str(tree)) == [
        f"{charts}: Qt's Charts, a module of none of the repositories the Qt section lists"]


def test_a_section_left_empty_or_another_license_fails_it(made):
    platform, tree = made
    notices = tree / tpn.PLACE[platform] / "THIRD-PARTY-NOTICES.txt"
    text = notices.read_text(encoding="utf-8")
    title = f"Qt {tpn.pins()['PYSIDE']}"
    start = text.index(f"{tpn.RULE}\n{title}\n{tpn.RULE}\n\n") + len(f"{tpn.RULE}\n{title}\n{tpn.RULE}\n\n")
    notices.write_text(text[:start] + "\n" + text[text.index(tpn.RULE, start):], encoding="utf-8")
    (tree / tpn.PLACE[platform] / "LICENSE.txt").write_text("MIT\n")
    found = tpn.problems(platform, str(tree))
    assert f"the notices have no section \"{title}\", or an empty one" in found
    assert "LICENSE.txt isn't AppKata's LICENSE" in found


def test_each_section_gives_the_license_texts(made):
    platform, tree = made
    text = _notices(platform, tree)
    sections = {title: " ".join(body.split()) for title, body in    # as one line: a phrase may wrap
                re.findall(rf"^{tpn.RULE}\n([^\n]+)\n{tpn.RULE}\n\n(.*?)(?=^{tpn.RULE}\n|\Z)", text, re.M | re.S)}
    p = tpn.pins()
    python, qt = sections[f"Python {p['PYTHON']}"], sections[f"Qt {p['PYSIDE']}"]
    assert "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" in python and "libmpdec" in python and "expat" in python
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in qt and "Version 3, 29 June 2007" in qt
    assert "The Qt Company GPL Exception 1.0" in qt and "libpng" in qt and "harfbuzz" in qt.lower()
    assert "GNU Lesser General Public License, version 3" in sections[f"PySide6 and Shiboken6 {p['PYSIDE']}"]
    # RE2's binding (CR1 #249): its wheel gives RE2's license alone, and its module holds Abseil and pybind11 too
    re2 = sections[f"RE2 and its Python binding, google-re2 {p['GOOGLE_RE2']}"]
    assert "Copyright (c) 2009 The RE2 Authors" in re2 and "Neither the name of Google Inc." in re2
    assert f"--- Abseil {tpn.sources()['ABSEIL']} " in re2 and "Apache License Version 2.0, January 2004" in re2
    assert f"--- pybind11 {tpn.sources()['PYBIND11']} " in re2 and "Wenzel Jakob" in re2
    assert ("msvcp140-<hash>.dll" in re2) == (platform == "windows")
    if platform == "linux":
        assert "Apache License" in python and "zstd" in python and "sqlite" in python.lower()
        assert "UNICODE, INC. LICENSE AGREEMENT" in sections[f"ICU {p['ICU']}"]
        assert "xcb-util-cursor" in sections["xcb-util"]
    else:
        assert "Additional Conditions for this Windows binary build" in python and "zlib-ng" in python
        assert " ".join(MIT.split()) in sections[f"truststore {p['TRUSTSTORE']}"]
        assert "bootloader exception" in sections[f"PyInstaller's bootloader {p['PYINSTALLER']}"]
        assert "Distributable Code" in sections["The Microsoft Visual C++ runtime"]


def test_write_stops_when_a_build_input_lacks_its_text(tmp_path):
    tree = _tree(tmp_path / "tree", "windows")
    with pytest.raises(SystemExit, match="Additional Conditions"):
        tpn.write("windows", str(tree), str(_built(tmp_path / "built", "windows", python_license="no conditions\n")))
    with pytest.raises(SystemExit, match="xcb-util"):
        tpn.write("linux", str(_tree(tmp_path / "linux", "linux")), str(tmp_path / "nothing"))


def test_the_texts_are_of_the_versions_the_builds_pin():
    # a version moved without `scripts/third_party_notices.py refresh`: the notices would name and
    # quote another Qt, Python or Wine image than the build carries
    made, p = tpn.sources(), tpn.pins()
    assert {k: made.get(k) for k in ("PYSIDE", "PYTHON_BUILD", "PYWINE_IMAGE", "GOOGLE_RE2")} == \
        {k: p[k] for k in ("PYSIDE", "PYTHON_BUILD", "PYWINE_IMAGE", "GOOGLE_RE2")}, "run scripts/third_party_notices.py refresh"
    for name in ("qt.txt", "pyside.txt", "python.txt", "python-linux.txt", "python-windows.txt", "icu.txt", "msvc-runtime.txt",
                 "re2.txt"):
        assert os.path.getsize(os.path.join(tpn.LICENSES, name)) > 400, name
    # RE2's text is of the RE2 the pinned binding holds: the day its version ends in
    day = p["GOOGLE_RE2"].rsplit(".", 1)[1]
    with open(os.path.join(tpn.LICENSES, "re2.txt"), encoding="utf-8") as f:
        head = f.readline()
    assert head.startswith(f"RE2 {day[:4]}-{day[4:6]}-{day[6:]}, ") and f"google-re2 {p['GOOGLE_RE2']} " in head, head


# The owner's decision of Dec 30 (the walk thru's item 44, B). src/appkata_core/messages.py is a copy of a file of
# another repository, EpiphanySoft/agents, and nothing of AppKata's said so where its other sources are named: the
# copy was in AppKata's public source with no word of whose it is or on what terms, and agents had no license
# file. agents has one since agents#52 (MIT), and AppKata names the copy here with it. The license named is held
# to the LICENSE of the agents this checkout pins, so an entry can't name what the pin doesn't give.
def test_the_copied_formatter_is_named_with_where_it_is_from_and_the_license_the_pinned_agents_gives():
    with open(os.path.join(tpn.LICENSES, "SOURCES"), encoding="utf-8") as f:
        text = f.read()
    assert text.endswith(tpn.COPIED) and text.count("MESSAGES_PY=") == 1         # (refresh writes the same lines again)
    assert tpn.sources()["MESSAGES_PY"] == "EpiphanySoft/agents messages/messages.py, at the agents/ pin, MIT"
    said = " ".join(line.lstrip("# ") for line in tpn.COPIED.splitlines())
    assert "src/appkata_core/messages.py is messages/messages.py of https://github.com/EpiphanySoft/agents" in said
    assert "under the MIT license in that repository's LICENSE file (copyright EpiphanySoft)" in said
    # the file it names is there, on both sides (tests/test_messages.py holds the two to each other)
    agents = os.path.join(ROOT, "agents")
    assert os.path.isfile(os.path.join(ROOT, "src", "appkata_core", "messages.py")) and os.path.isfile(os.path.join(agents, "messages", "messages.py"))
    # ...and the license is the pinned agents' own: its one license file, MIT's text, with the holder the entry names
    assert [name for name in os.listdir(agents) if name.upper().startswith(("LICENSE", "COPYING"))] == ["LICENSE"]
    with open(os.path.join(agents, "LICENSE"), encoding="utf-8") as f:
        terms = f.read()
    assert terms.startswith("MIT License\n\nCopyright (c) ") and "Copyright (c) 2026 EpiphanySoft\n" in terms
    assert "Permission is hereby granted, free of charge, to any person obtaining a copy" in terms
    with open(os.path.join(agents, "README.md"), encoding="utf-8") as f:
        assert "MIT, in `LICENSE` (copyright EpiphanySoft): the terms a project cites for a file it copies from here, such as `messages/messages.py`." in f.read()


# The same decision's other half (Dec 30). SOURCES named the copy, and the notices both builds carry had no section
# for it: MIT asks that its copyright line and its text go with every copy, and each build is one.
# How it was missed: check takes every library of a build to a part, and code copied into AppKata's own source is no
# library. It comes into a build as AppKata's code, and nothing in the build shows that it is another's.
# The class: others' code inside AppKata's own files, which only its entry in SOURCES tells of. So each entry there
# has a part of its own that both builds give and no library is, and the part's text is held to its source's.
COPY_TITLE = "messages.py, from EpiphanySoft/agents"


def _sections(text):
    return dict(re.findall(rf"^{tpn.RULE}\n([^\n]+)\n{tpn.RULE}\n\n(.*?)(?=^{tpn.RULE}\n|\Z)", text, re.M | re.S))


def _agents_license():
    with open(os.path.join(ROOT, "agents", "LICENSE"), "rb") as f:
        return f.read()


def test_the_kept_text_of_the_copied_formatters_license_is_the_pinned_agents_own_byte_for_byte():
    # a build takes nothing from agents/, so write reads the text kept in packaging/licenses/: a pin that moves to
    # another LICENSE (a year, a holder, other terms) fails here until the kept text is that one
    with open(os.path.join(tpn.LICENSES, "messages.txt"), "rb") as f:
        kept = f.read()
    assert kept == _agents_license(), ("packaging/licenses/messages.txt is agents/LICENSE as it is at the pin: copy it "
                                       "again (scripts/third_party_notices.py refresh does)")
    # every entry SOURCES names as copied has its part: one both builds give, which has no library pattern
    copied = [line.split("=", 1)[0] for line in tpn.COPIED.splitlines() if not line.startswith("#")]
    in_own_code = [key for key, plats, _, _, patterns in tpn.PARTS if plats == {"linux", "windows"} and not patterns]
    assert copied == ["MESSAGES_PY"] and in_own_code == ["messages"]
    assert [part[2:4] for part in tpn.PARTS if part[0] == "messages"] == [(COPY_TITLE, "MIT")]


def test_both_builds_notices_give_the_copied_formatter_with_mits_text_as_the_pinned_agents_has_it(made):
    platform, tree = made
    text = _notices(platform, tree)
    # in the list at the top, with its license in short...
    assert re.search(rf"^  {re.escape(COPY_TITLE)} +MIT$", text, re.M)
    # ...and in a section of its own: whose it is and where it is from, then the pinned LICENSE whole, its
    # copyright line and its terms as they are written there (not a word joined, wrapped or left out)
    body = _sections(text)[COPY_TITLE]
    terms = _agents_license().decode("utf-8")
    assert terms.startswith("MIT License\n\nCopyright (c) 2026 EpiphanySoft\n\nPermission is hereby granted, free of charge")
    assert body.strip().endswith("\n\n" + terms.strip())
    said = " ".join(body[:body.index("MIT License")].split())
    assert "messages/messages.py of https://github.com/EpiphanySoft/agents" in said and "by EpiphanySoft" in said
    assert "AppKata's own code holds a copy of it, unchanged (src/appkata_core/messages.py in AppKata's source)" in said
    assert "Source code: https://github.com/EpiphanySoft/agents (messages/messages.py)" in said
    assert text.count(terms.strip()) == 1


def test_the_check_asks_for_the_copied_formatters_section_and_takes_no_file_of_the_build_to_it(made):
    platform, tree = made
    # AppKata's own files, the copy among them, as the AppImage has them (the Windows build has them inside
    # appkata.exe, PyInstaller's): none is a library, and no library of either build is the copy's
    own = tree / "usr" / "lib" / "appkata" / "appkata_core"
    (own / "__pycache__").mkdir(parents=True)
    with open(os.path.join(ROOT, "src", "appkata_core", "messages.py"), "rb") as f:
        (own / "messages.py").write_bytes(f.read())
    (own / "__pycache__" / "messages.cpython-314.pyc").write_bytes(b"\0" * 64)
    assert tpn.problems(platform, str(tree)) == []
    for rel in list(tpn.binaries(str(tree))) + ["usr/lib/appkata/appkata_core/messages.py"]:
        assert "messages" not in tpn.parts_of(rel, platform), rel
    # a build whose notices lack the section is stopped, though every library in it has its part
    notices = tree / tpn.PLACE[platform] / "THIRD-PARTY-NOTICES.txt"
    text = notices.read_text(encoding="utf-8")
    start = text.index(f"{tpn.RULE}\n{COPY_TITLE}\n{tpn.RULE}\n")
    after = text.find(f"{tpn.RULE}\n", start + 2 * len(tpn.RULE) + len(COPY_TITLE) + 3)
    notices.write_text(text[:start] + (text[after:] if after >= 0 else ""), encoding="utf-8")
    assert tpn.problems(platform, str(tree)) == [f"the notices have no section \"{COPY_TITLE}\", or an empty one"]


def test_both_builds_write_and_check_them():
    for script, platform in (("build-appimage.sh", "linux"), ("build-windows.sh", "windows")):
        text = open(os.path.join(ROOT, "scripts", script)).read()
        assert re.search(rf"third_party_notices\.py\" write {platform} ", text), script
        assert re.search(rf"third_party_notices\.py\" check {platform} ", text), script
