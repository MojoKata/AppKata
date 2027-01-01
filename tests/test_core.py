"""Unit tests for the pure-Python pieces: URLs, versions, assets, metadata, AppKata.md, scoring."""

import ast
import glob
import os
import re
import subprocess
import sys
import sysconfig

import pytest

from appkata_core import assets, metadata, scoring, trustfile, urls, versions
from appkata_core.catalog import eligible_release
from appkata_core.forges import Asset

import written


# ---------------------------------------------------------------- urls (R2.3, R2.5)
@pytest.mark.parametrize("given,want", [
    ("https://github.com/LocalSend/LocalSend", "https://github.com/LocalSend/LocalSend"),
    ("https://GitHub.com/localsend/localsend.git", "https://github.com/localsend/localsend"),
    ("https://github.com/localsend/localsend/", "https://github.com/localsend/localsend"),
    ("git@github.com:localsend/localsend.git", "https://github.com/localsend/localsend"),
    ("ssh://git@github.com/localsend/localsend", "https://github.com/localsend/localsend"),
    ("github.com/localsend/localsend", "https://github.com/localsend/localsend"),
    ("https://github.com/localsend/localsend/releases", "https://github.com/localsend/localsend"),
    ("https://github.com/localsend/localsend/releases/tag/v1.17.0", "https://github.com/localsend/localsend"),
    ("https://gitlab.com/inkscape/inkscape/-/releases", "https://gitlab.com/inkscape/inkscape"),
    ("https://invent.kde.org/graphics/krita/-/tree/master", "https://invent.kde.org/graphics/krita"),
    ("https://gitlab.com/group/sub/project", "https://gitlab.com/group/sub/project"),
    ("https://codeberg.org/tenacityteam/tenacity/src/branch/main", "https://codeberg.org/tenacityteam/tenacity"),
])
def test_normalize(given, want):
    assert urls.normalize(given) == want


def test_releases_page_flag_and_errors():
    assert urls.parse("https://github.com/a/b/releases").releases_page
    assert not urls.parse("https://github.com/a/b").releases_page
    for bad in ("", "https://github.com", "https://github.com/onlyowner", "ftp://x.org/a/b"):
        with pytest.raises(ValueError):
            urls.parse(bad)
    assert urls.parse("nostr://npub1abc/app-reviews").kind == "nostr"


# ---------------------------------------------------------------- versions (R9.4)
def test_versions():
    assert versions.clean("v1.17.0") == "1.17.0"
    assert versions.clean("release-2.0") == "2.0"
    assert versions.clean("INKSCAPE_1_4") == "1.4" and versions.clean("Inkscape 1.4.2") == "1.4.2"
    assert versions.clean("app-2.0-rc1") == "2.0-rc1" and versions.clean("nightly") == "nightly"
    assert versions.compare("1.10.0", "1.9.2") == 1
    assert versions.compare("1.0.0-rc1", "1.0.0") == -1
    assert versions.compare("1.0.0-beta.2", "1.0.0-beta.10") == -1
    assert versions.compare("2.0", "2.0.0") == 0
    assert versions.compare("nightly", "1.0") is None
    assert versions.is_prerelease("1.2.0-beta1") and not versions.is_prerelease("1.2.0")
    assert not versions.is_prerelease("2.56.0.windows.1") and versions.is_prerelease("2.56.0-rc2.windows.1")   # Git for Windows
    assert versions.is_prerelease("3.1.0b2") and versions.newer("2.56.0.windows.1", "2.56.0-rc2.windows.1")
    assert versions.newer("25.08.1", "25.04.3")
    assert versions.newer("abc", "abd", "2026-02-01", "2026-01-01")


# ---------------------------------------------------------------- assets (R4.2)
def A(*names):
    return [Asset(n, "https://x/" + n) for n in names]


def test_choose_linux_appimage_first():
    rel = A("LocalSend-1.17.0-linux-x86-64.AppImage", "LocalSend-1.17.0-linux-x86-64.deb", "LocalSend-1.17.0-windows-x86-64.exe",
            "LocalSend-1.17.0.dmg", "LocalSend-1.17.0-linux-arm-64.AppImage", "LocalSend-1.17.0-linux-x86-64.tar.gz",
            "LocalSend-1.17.0-android-arm64v8.apk", "sha256sum.txt")
    c = assets.choose(rel, "linux", "x86_64", "debian")
    assert c.asset.name == "LocalSend-1.17.0-linux-x86-64.AppImage" and c.kind == "appimage"
    c = assets.choose(rel, "linux", "arm64")
    assert c.asset.name == "LocalSend-1.17.0-linux-arm-64.AppImage" or "arm" in c.asset.name.lower()


@pytest.fixture
def tools(monkeypatch):
    """The commands this computer has, as the test says: a filter chooses another family's package
    only where that family's tools are (CR1 #333), and the computer the tests run on has its own."""
    def have(*names):
        monkeypatch.setattr(assets.shutil, "which", lambda tool, *a, **k: f"/usr/bin/{tool}" if tool in names else None)
    return have


def test_choose_native_and_filters(tools):
    rel = A("app_2.0_amd64.deb", "app-2.0.x86_64.rpm", "app-2.0-src.tar.gz", "app-2.0.tar.gz.asc")
    assert assets.choose(rel, "linux", "x86_64", "fedora").asset.name == "app-2.0.x86_64.rpm"
    assert assets.choose(rel, "linux", "x86_64", "debian").asset.name == "app_2.0_amd64.deb"
    assert assets.choose(rel, "linux", "x86_64", "").asset is None          # no native format, source tarball skipped
    tools("rpm", "dnf")
    assert assets.choose(rel, "linux", "x86_64", "", override=r"\.rpm$").asset.name == "app-2.0.x86_64.rpm"
    win = A("Setup-1.0-x64.exe", "app-1.0-win32.zip", "app-1.0-x64.msi")
    assert assets.choose(win, "windows", "x86_64").asset.name == "app-1.0-x64.msi"
    mac = A("App-1.0-universal.dmg", "App-1.0-linux.AppImage")
    assert assets.choose(mac, "macos", "arm64").asset.name == "App-1.0-universal.dmg"


# ---------------------------------------------------------------- a release with every platform's files (R4.2, R15.3; CR1 #301)
# How it slipped past: every test of a choice gave it one platform's files, or files that say their
# platform by their extension (.exe, .dmg). None chose for Windows from a release with a macOS
# file beside the Windows one, so none saw `win` found inside darwin. The class: a platform's word
# read inside another word. The first two tests hold each word to being a word of the name, the
# third each platform to its own file of a release that carries all three, as releases name them.
OS_NAMES = [(o, w) for o, words in (("linux", ("linux", "Linux")),
                                    ("windows", ("win", "Win", "WIN", "windows", "Windows", "win32", "Win64", "winx64")),
                                    ("macos", ("mac", "Mac", "macos", "macOS", "MacOSX", "darwin", "Darwin", "osx", "OSX"))) for w in words]


def _platforms(name):
    return {o for o, rx in assets.OS_WORDS.items() if rx.search(name)}


@pytest.mark.parametrize("os_name,word", OS_NAMES)
def test_a_platforms_word_names_it_wherever_it_is_a_word_of_the_file_name(os_name, word):
    names = [f"tool-{word}-x64.tar.gz", f"tool_{word}_amd64.tar.gz", f"tool.{word}.tar.gz", f"{word}-tool.tar.gz", f"tool-1.0-{word}.zip"]
    if word[0].isupper():
        names += [f"Tool{word}.tar.gz", f"tool{word}X64.zip"]         # a capital after a small letter starts a word
    assert {n: _platforms(n) for n in names} == {n: {os_name} for n in names}


@pytest.mark.parametrize("name,names_only", [
    ("tool_darwin_amd64.zip", {"macos"}), ("tool-Darwin-x64.tar.gz", {"macos"}), ("DARWIN.zip", {"macos"}),       # `win` in darwin
    ("twin-1.0.zip", set()), ("Twinkle-1.0-x64.zip", set()), ("rewind-1.0.zip", set()), ("winetricks-1.0.tar.gz", set()),
    ("wine-9.0-x86_64.tar.gz", set()), ("WINE-9.0.zip", set()),
    ("emacs-29.4-x86_64.tar.gz", set()), ("machine-1.0.zip", set()), ("Machine-1.0-x64.zip", set()), ("MACHINE.zip", set()),
    ("macro-recorder-2.0.zip", set()), ("stomach-1.0.zip", set()),
    ("emacs-29.4-win64.zip", {"windows"}), ("macro-1.0-linux.tar.gz", {"linux"})])
def test_a_platforms_word_inside_another_word_names_no_platform(name, names_only):
    assert _platforms(name) == names_only


@pytest.mark.parametrize("linux,windows,macos", [
    ("tool_linux_amd64.tar.gz", "tool_windows_amd64.zip", "tool_darwin_amd64.zip"),             # the finding's two
    ("tool-linux-x64.tar.gz", "tool-windows-x64-setup.exe", "tool-darwin-x64.zip"),
    ("tool_1.0_Linux_x86_64.tar.gz", "tool_1.0_Windows_x86_64.zip", "tool_1.0_Darwin_x86_64.zip"),
    ("tool-1.0-linux-amd64.tar.gz", "tool-1.0-win64.zip", "tool-1.0-macos-amd64.zip"),
    ("tool-linux.tar.gz", "tool-win.zip", "tool-mac.zip"),
    ("Tool-x86_64.AppImage", "Tool-Setup.exe", "Tool.dmg"),
    ("ToolLinux-x64.tar.gz", "ToolWin-x64.zip", "ToolMac-x64.zip")])
def test_each_platform_gets_its_own_file_of_a_release_that_has_all_three(linux, windows, macos):
    for rel in (A(linux, windows, macos), A(macos, windows, linux)):            # whatever the release's order
        assert assets.choose(rel, "linux", "x86_64", "debian").asset.name == linux
        assert assets.choose(rel, "windows", "x86_64").asset.name == windows
        assert assets.choose(rel, "macos", "x86_64").asset.name == macos
        assert [c.asset.name for c in assets.candidates(rel, "windows", "x86_64")] == [windows]


@pytest.mark.parametrize("name", ["emacs-29.4-x86_64.tar.gz", "machine-1.0-amd64.tar.gz", "macro-recorder-2.0-x64.tar.gz"])
def test_a_file_with_mac_inside_a_word_of_its_name_is_still_chosen(name):
    assert assets.choose(A(name), "linux", "x86_64").asset.name == name
    zipped = name.replace(".tar.gz", ".zip")
    assert assets.choose(A(zipped), "windows", "x86_64").asset.name == zipped
    assert assets.choose(A(zipped, name.replace("-x", "-macos-x").replace("-amd", "-macos-amd")), "windows", "x86_64").asset.name == zipped


# ---------------------------------------------------------------- a file named for another CPU (R4.2; CR1 #302)
# How it slipped past: no test named a file for another CPU but arm64, which is read anywhere in a
# name, and one win32 after a hyphen. `\b` has no edge between `_` and a letter, so every name that
# writes its CPU after an underscore, as each Debian package does, was offered to an x86_64 computer.
# The class: a word of a file's name looked for with `\b`, which `_` is no end of. The first test
# takes every CPU R4.2 lists through every separator, and holds the list to R4.2's.
OTHER_CPUS = ["i386", "i486", "i586", "i686", "x86", "win32", "armhf", "armv7", "armv7l", "armel", "ppc64le", "ppc64el", "s390x",
              "riscv64", "loong64", "mips", "mipsel", "mipsle", "mips64", "mips64el", "mips64le", "mips64r6el",
              "386", "arm", "armv5", "armv6", "armv6l", "ppc64"]                    # Go's names (CR1 #791)


def _its_own(cpu, name):
    """The two names that hold one of Go's words and are not named for that CPU (CR1 #791): `386`
    as a part of a version, and `arm` as the first word of the name, which is the app's."""
    return (cpu == "386" and re.search(r"\d\.386|386\.\d", name)) or (cpu == "arm" and name.lower().startswith("arm"))


@pytest.mark.parametrize("sep", ["_", "-", "."])
@pytest.mark.parametrize("cpu", OTHER_CPUS)
def test_a_file_named_for_another_cpu_is_passed_over_whatever_separates_its_name(cpu, sep):
    linux = [f"foo{sep}1.0{sep}{cpu}.deb", f"Foo{sep}1.0{sep}{cpu}.AppImage", f"tool{sep}1.0{sep}linux{sep}{cpu}.tar.gz",
             f"tool{sep}{cpu}{sep}linux.tar.gz", f"{cpu}{sep}foo.AppImage", f"foo{sep}{cpu.upper()}.AppImage"]
    windows = [f"foo{sep}1.0{sep}{cpu}.zip", f"foo{sep}setup{sep}{cpu}.exe", f"foo{sep}{cpu}.msi"]
    for os_name, family, names, mine in (("linux", "debian", linux, f"foo{sep}1.0{sep}amd64.deb"), ("windows", "", windows, f"foo{sep}1.0{sep}x64.msi")):
        assert sum(1 for name in names if _its_own(cpu, name)) <= (3 if sep == "." else 1)
        for name in names:
            if _its_own(cpu, name):                 # `foo.1.0.386.deb` is version 1.0.386, and `arm_foo` an app
                assert assets.choose(A(name), os_name, "x86_64", family).asset.name == name
                continue
            assert assets.choose(A(name), os_name, "x86_64", family).reason == f"no download for {assets.pretty(os_name)} x86_64", name
            assert assets.candidates(A(name), os_name, "x86_64", family) == [], name
            assert assets.choose(A(name, mine), os_name, "x86_64", family).asset.name == mine       # this computer's, beside it
            both = f"x64{sep}{name}"                            # "unless its name also gives this computer's" (VSCodium-win32-x64)
            assert assets.choose(A(both), os_name, "x86_64", family).asset.name == both


def test_the_other_cpus_are_the_ones_r4_2_lists():
    import reqdocs
    r4_files = reqdocs.section(4)
    said = re.search(r"A file named for another architecture is passed over.*?\(`foo_1\.0_i386\.deb`\)\.", r4_files, re.S).group(0)
    listed = set(re.findall(r"`([^`]+)`", said)) - {"aarch64", "arm64", "arm-64", "armv8", "foo_1.0_i386.deb"}    # those four are arm64's own words
    assert listed == {"i386", "i686", "x86", "win32", "armhf", "armv5", "armv7", "armel", "ppc64", "ppc64le", "ppc64el", "s390x",
                      "riscv64", "loong64", "mips", "mips64el"}
    assert listed <= set(OTHER_CPUS)                # each one R4.2 gives is tried above, in every form


@pytest.mark.parametrize("name,os_name", [
    ("foo_1.0_i386.deb", "linux"), ("foo_1.0_armhf.deb", "linux"), ("app_1.0_s390x.deb", "linux"), ("app_1.0_riscv64.deb", "linux"),
    ("app_1.0_ppc64le.deb", "linux"), ("Foo_1.0_i686.AppImage", "linux"), ("Foo_1.0_armv7l.AppImage", "linux"),
    ("tool_1.0_linux_armv7.tar.gz", "linux"), ("foo_mips64el.AppImage", "linux"), ("foo-mipsel.AppImage", "linux"),
    ("codium_1.126.04524_ppc64el.deb", "linux"), ("foo_1.0_win32.zip", "windows"), ("foo_setup_x86.exe", "windows")])
def test_the_findings_own_names_are_no_download_for_an_x86_64_computer(name, os_name):
    assert assets.choose(A(name), os_name, "x86_64", "debian").asset is None


def test_a_cpus_name_inside_another_word_passes_no_file_over():
    for name in ("mipster-1.0.AppImage", "Karmelade-2.0.AppImage", "helios_1.0_amd64.deb", "bios-tool_1.0_amd64.deb", "radios-1.0.AppImage"):
        assert assets.choose(A(name), "linux", "x86_64", "debian").asset.name == name
    # iOS is a word of the name too, after an underscore as after a hyphen: this was `\bios\b`
    for name in ("tool_ios.zip", "tool-ios.zip", "tool_iOS_1.0.zip"):
        assert assets.choose(A(name), "windows", "x86_64").asset is None, name


# ---------------------------------------------------------------- Go's names for another CPU (R4.2; CR1 #791)
# How it slipped past: #302's list of other CPUs was R4.2's, which is the names Debian, uname and
# Windows give them; the names Go's tools write into a file's name (GOARCH, and GOARM after `arm`)
# were in neither, and such a file is a tarball or a zip that says its platform, so with no amd64
# file beside it nothing else passed it over. The class is #302's, a list of names that is short of
# a naming scheme: the names are in OTHER_CPUS above and go through every form there. These are
# the finding's own, each with and without this computer's file, and the names that must stay.
GO_CPUS = ["386", "arm", "armv5", "armv6", "armv7", "ppc64"]


@pytest.mark.parametrize("cpu", GO_CPUS)
def test_a_file_with_gos_name_for_another_cpu_is_no_download_for_an_x86_64_computer(cpu):
    for os_name, theirs, mine in (("linux", f"tool_1.0_linux_{cpu}.tar.gz", "tool_1.0_linux_amd64.tar.gz"),
                                  ("linux", f"tool-linux-{cpu}.tar.gz", "tool-linux-x86_64.tar.gz"),
                                  ("linux", f"tool_linux_{cpu}.AppImage", "tool_linux_amd64.AppImage"),
                                  ("windows", f"tool_1.0_windows_{cpu}.zip", "tool_1.0_windows_amd64.zip"),
                                  ("windows", f"tool-windows-{cpu}.exe", "tool-windows-amd64.exe")):
        alone = assets.choose(A(theirs), os_name, "x86_64", "debian")               # with no amd64 file: the finding
        assert (alone.asset, alone.reason) == (None, f"no download for {assets.pretty(os_name)} x86_64"), theirs
        assert assets.candidates(A(theirs), os_name, "x86_64", "debian") == []
        for rel in (A(theirs, mine), A(mine, theirs)):                              # and with one, that one, as before
            assert assets.choose(rel, os_name, "x86_64", "debian").asset.name == mine
            assert [c.asset.name for c in assets.candidates(rel, os_name, "x86_64", "debian")] == [mine]


def test_the_findings_own_files_are_no_download_for_an_x86_64_linux_computer():
    for name in ("tool_1.0_linux_386.tar.gz", "tool_1.0_linux_arm.tar.gz", "tool_linux_armv6.tar.gz", "go1.22.0.linux-386.tar.gz",
                 "go1.22.0.linux-armv6l.tar.gz", "tool_1.0_Linux_armv5.tar.gz", "tool_1.0_linux_ppc64.tar.gz"):
        assert assets.choose(A(name), "linux", "x86_64", "debian").asset is None, name
    # a 32-bit arm file is none for a 64-bit arm computer either, as armhf and armv7 are none
    assert assets.choose(A("tool_1.0_linux_arm.tar.gz", "tool_1.0_linux_armv6.tar.gz"), "linux", "arm64").asset is None
    assert assets.choose(A("tool_1.0_linux_arm.tar.gz", "tool_1.0_linux_arm64.tar.gz"), "linux", "arm64").asset.name == "tool_1.0_linux_arm64.tar.gz"


@pytest.mark.parametrize("theirs,mine", [("Tool-1.0-linux-arm-64.AppImage", "Tool-1.0-linux-x86-64.AppImage"),
                                         ("tool_1.0_linux_arm_64.tar.gz", "tool_1.0_linux_x86_64.tar.gz")])
def test_arm_64_written_with_a_separator_is_arm64_and_no_bare_arm(theirs, mine):
    """`arm-64` beside `x86-64` (LocalSend's files). It was no CPU's name at all: chosen for an
    x86_64 computer when alone, and for an arm64 one as a file that names no CPU. The bare `arm`
    of #791 would have passed it over for the arm64 computer it is made for."""
    assert assets.choose(A(theirs), "linux", "x86_64").asset is None
    assert assets.choose(A(theirs, mine), "linux", "x86_64").asset.name == mine
    no_cpu = theirs.replace("-arm-64", "").replace("_arm_64", "")              # the same kind of file, named for no CPU
    for rel in (A(theirs), A(theirs, mine), A(mine, theirs), A(no_cpu, theirs)):
        assert assets.choose(rel, "linux", "arm64").asset.name == theirs
    assert assets.choose(A(mine), "linux", "arm64").asset is None
    for name in ("alarm-64.AppImage", "charm_64.AppImage"):         # inside a word it is no CPU's name
        assert assets.choose(A(name), "linux", "x86_64").asset.name == name


@pytest.mark.parametrize("name,os_name", [
    ("Tool-1.386.0.AppImage", "linux"), ("tool_2.0.386_amd64.deb", "linux"), ("tool-120.0.6099.386-linux.tar.gz", "linux"),
    ("Tool-386.2.AppImage", "linux"), ("tool-120.0.6099.386.exe", "windows"), ("tool-1.386.zip", "windows"),         # a version
    ("i386emu-1.0-x86_64.AppImage", "linux"), ("tool-1386.AppImage", "linux"), ("tool-3860.AppImage", "linux"),      # no word
    ("arm-none-eabi-gdb-13.2-linux.tar.gz", "linux"), ("Arm-Tool-1.0.AppImage", "linux"), ("arm_tool_1.0.zip", "windows"),   # an app
    ("charm-1.0-linux.tar.gz", "linux"), ("armory-1.0.AppImage", "linux"), ("alarm-clock-1.0.AppImage", "linux"),
    ("swarm_1.0_linux.tar.gz", "linux"), ("tool-armada-1.0.AppImage", "linux"), ("ppc64emu-1.0.AppImage", "linux"),
    ("tool_1.0_linux_arm64.tar.gz", "linux")])
def test_gos_words_inside_a_version_or_an_apps_own_name_pass_no_file_over(name, os_name):
    arch = "arm64" if "arm64" in name else "x86_64"
    assert assets.choose(A(name), os_name, arch, "debian").asset.name == name


def test_r4_2_gives_gos_names_and_when_they_name_no_cpu():
    import reqdocs
    r4_files = reqdocs.section(4)
    r4 = " ".join(r4_files.split())
    said = re.search(r"Go's names for two of them are words of the name too:.*?\(`arm-tool-1\.0\.AppImage`\)\.", r4).group(0)
    assert set(re.findall(r"`([^`]+)`", said)) == {"386", "arm", "Tool-1.386.0.AppImage", "tool_1.0_linux_arm.tar.gz", "arm-tool-1.0.AppImage"}
    assert assets.choose(A("Tool-1.386.0.AppImage"), "linux", "x86_64").asset and assets.choose(A("arm-tool-1.0.AppImage"), "linux", "x86_64").asset
    assert assets.choose(A("tool_1.0_linux_arm.tar.gz"), "linux", "x86_64").asset is None


# ---------------------------------------------------------------- a release's side files (R4.2; CR1 #303)
# How it slipped past: the tests of side files gave side files (a -src tarball, a .asc) and asked
# that they be passed over; none gave an app whose own name holds one of the words. The class: a
# word that marks a side file, searched for anywhere in a name. The first test takes every word
# through the names an app can have and the names a side file has; the rest are the finding's own.
SIDE_WORDS = ["debug", "debuginfo", "debugsource", "dbgsym", "symbols", "src", "source", "sources", "checksum", "checksums", "sha256sums"]
SUMS_WORDS = ["checksum", "checksums", "sha256sums", "sha512sum"]          # side-file words in an archive only (R4.2)


@pytest.mark.parametrize("word", SIDE_WORDS + ["sha512sum"])
def test_an_app_whose_own_name_holds_a_side_files_word_gets_its_download(word):
    for name in (f"{word}git-8.30.linux-amd64.AppImage", f"{word}git_8.30-1_amd64.deb", f"{word.capitalize()}tron-0.5.0-x86_64.AppImage",
                 f"Pixel{word.capitalize()}-2.1-linux-x86_64.AppImage", f"{word}-viewer-1.0-x86_64.AppImage",
                 f"{word.capitalize()}-Tool-1.0-x86_64.AppImage", f"{word}-tool-linux-x86_64.tar.gz"):
        assert assets.choose(A(name), "linux", "x86_64", "debian").asset.name == name
    for name in (f"{word}git-8.30-win64.zip", f"{word.capitalize()}-Tool-1.0-x64-setup.exe", f"{word}-tool-1.0.zip"):
        assert assets.choose(A(name), "windows", "x86_64").asset.name == name


@pytest.mark.parametrize("word", SIDE_WORDS + ["sha512sum"])
def test_a_side_file_is_never_the_download_by_a_word_of_its_name_after_the_first(word):
    app, win = "name-1.0-x86_64.AppImage", "name-1.0-win64.zip"
    for sep in "-_.":
        # a checksum word is a side file's in an archive only: test_a_checksum_word_marks_a_side_file_in_an_archive_only
        any_kind = () if word in SUMS_WORDS else (f"name{sep}{word}.AppImage", f"name-1.0-x86_64{sep}{word}.AppImage",
                                                  f"name{sep}{word}{sep}1.0-x86_64.AppImage", f"name{sep}{word}_1.0_amd64.deb")
        for side in (*any_kind, f"name{sep}{word.capitalize()}{sep}linux-x86_64.tar.gz", f"name-1.0-linux-x86_64{sep}{word}.tar.xz"):
            assert assets.choose(A(side), "linux", "x86_64", "debian").reason == "no download for Linux x86_64", side
            assert assets.choose(A(side, app), "linux", "x86_64", "debian").asset.name == app
            assert [c.asset.name for c in assets.candidates(A(side, app), "linux", "x86_64", "debian")] == [app]
            # your own filter chooses among the downloads: it brings no side file back (R2.6.4)
            assert assets.choose(A(side), "linux", "x86_64", "debian", override=word).asset is None
        for side in (f"name-1.0-win64{sep}{word}.zip", f"name{sep}{word.upper()}.zip"):
            assert assets.choose(A(side), "windows", "x86_64").asset is None, side
            assert assets.choose(A(side, win), "windows", "x86_64").asset.name == win


@pytest.mark.parametrize("side", ["source.zip", "Source.zip", "sources.zip", "src.zip", "source-code.zip", "source_code_v1.2.3.zip",
                                  "sources-1.2.zip", "symbols.zip", "symbols-1.2.zip", "debug.zip", "src.tar.gz", "Source.tgz"])
def test_an_archive_named_for_nothing_but_the_source_or_the_symbols_is_a_side_file(side):
    # a .zip comes first on Windows (R15.3): read as a download, source.zip was chosen before the installer
    assert assets.choose(A(side, "Name-Setup-1.0.exe"), "windows", "x86_64").asset.name == "Name-Setup-1.0.exe"
    assert assets.choose(A(side), "windows", "x86_64").asset is None and assets.choose(A(side), "linux", "x86_64").asset is None


# How it slipped past: #303's tests gave the checksum words only as an app's own name (Checksum-Tool),
# and its fix reasoned that a checksum file is known by its extension; no test gave a checksum file
# of an installable kind. The class: a side file whose extension is a download's. Each side-file
# word is taken through an archive named for nothing else and through a later word of an archive,
# beside an installer on Windows, where a .zip comes first (PR #781's review, B1-3). It found three
# more of the class than the finding gave: debuginfo.zip, debugsource-1.0.zip and dbgsym.zip.
@pytest.mark.parametrize("word", SIDE_WORDS + ["sha512sum", "sha1sums", "SHA256SUMS", "Checksums"])
def test_an_archive_of_a_side_files_kind_is_never_chosen_before_the_installer_beside_it(word):
    setup = "tool-1.0-setup-x64.exe"
    for side in (f"{word}.zip", f"{word}-1.0.zip", f"{word}_v1.2.3.tar.gz", f"tool-1.0-{word}.zip", f"tool_1.0_{word}_x64.zip",
                 f"tool-1.0-win-x64.{word}.zip"):
        assert assets.choose(A(side, setup), "windows", "x86_64").asset.name == setup, side
        assert [c.asset.name for c in assets.candidates(A(side, setup), "windows", "x86_64")] == [setup], side
        assert assets.choose(A(side), "windows", "x86_64").asset is None and assets.choose(A(side), "linux", "x86_64").asset is None, side
        # your own filter chooses among the downloads: it brings no side file back (R2.6.4)
        assert assets.choose(A(side, setup), "windows", "x86_64", override=r"\.(zip|tar\.gz)$").asset is None, side


def test_the_findings_checksum_archives_are_passed_over_and_the_installer_is_the_plans_first_card():
    setup = "tool-1.0-setup-x64.exe"
    for side in ("checksums.zip", "sha256sums.zip", "Checksums-1.0.zip", "tool-1.0-checksums.zip"):       # the finding's four
        rel = A(side, setup)
        assert assets.choose(rel, "windows", "x86_64").asset is rel[1], side
        assert [(c.asset.name, c.kind) for c in assets.candidates(rel, "windows", "x86_64")] == [(setup, "exe")], side
    # a release's checksum lists are still found for the file's check (R4.4), whatever they are passed over as
    rel = A("tool-x86_64.AppImage", "SHA256SUMS", "checksums.txt", "checksums.zip")
    assert [a.name for a in assets.checksums_for(rel[0], rel)] == ["SHA256SUMS", "checksums.txt"]
    assert assets.choose(rel, "linux", "x86_64").asset is rel[0]


# How it slipped past: round 1 put the checksum words back for archives, B1-3's files, in the one
# list of words that every kind of file is read by, and added them to the test above, which asks
# that `name-checksum.AppImage` be passed over: the test held the code to the code. R4.2 says "the
# checksums in an archive", and no checksum comes as an AppImage, a package or an installer. The
# class: a word that marks a side file in one kind of file, read in every kind. Each checksum word
# is taken through every kind of file there is, as a later word of the name: an archive is passed
# over, and any other kind is the app's own (PR #781's review, B2-4).
ARCHIVES = (".zip", ".tgz", ".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst")
OTHER_KINDS = {"linux": ("-x86_64.AppImage", "_amd64.deb", "-1.x86_64.rpm", "-x86_64.flatpak"),
               "windows": ("-x64-setup.exe", "-x64.msi", "-x64.msix"), "macos": ("-arm64.dmg", "-arm64.pkg")}


@pytest.mark.parametrize("word", SUMS_WORDS + ["sha1sums", "SHA256SUMS", "Checksums"])
def test_a_checksum_word_marks_a_side_file_in_an_archive_only(word, tools):
    tools("dpkg-deb", "apt-get", "rpm", "dnf")
    cpu = {"linux": "x86_64", "windows": "x86_64", "macos": "arm64"}
    for os_name, ends in OTHER_KINDS.items():
        for end in ends:
            for name in (f"File-{word}-Tool-1.0{end}", f"Hash_{word}_Calculator_1.0{end}", f"Quick-{word}-1.0{end}", f"quick.{word}{end}"):
                for family in ("debian", "fedora") if os_name == "linux" else ("",):
                    if end.endswith((".deb", ".rpm")) and (family == "debian") != end.endswith(".deb"):
                        continue        # another family's package is no download without a filter (R4.2)
                    assert assets.choose(A(name), os_name, cpu[os_name], family).asset.name == name, name
    setup = "tool-1.0-setup-x64.exe"
    for end in ARCHIVES:
        for side in (f"tool-1.0-{word}{end}", f"tool_{word}_1.0_x64{end}", f"tool-1.0-win-x64.{word}{end}", f"{word}{end}", f"{word}-1.0{end}"):
            assert assets.choose(A(side, setup), "windows", "x86_64").asset.name == setup, side
            assert assets.choose(A(side), "windows", "x86_64").asset is None and assets.choose(A(side), "linux", "x86_64").asset is None, side


def test_the_findings_apps_named_for_checksums_get_their_downloads(tools):
    tools("dpkg-deb", "apt-get")
    for name, os_name, cpu in (("File-Checksum-Tool-1.0-x86_64.AppImage", "linux", "x86_64"), ("Hash_Checksum_Calculator_1.0_amd64.deb", "linux", "x86_64"),
                               ("Hash-Checksum-Calculator-1.0-win64-setup.exe", "windows", "x86_64"), ("Quick-Checksums-1.0-x64.msi", "windows", "x86_64"),
                               ("Quick-Checksum-1.0-macos-arm64.dmg", "macos", "arm64")):
        assert assets.choose(A(name), os_name, cpu, "debian" if os_name == "linux" else "").asset.name == name      # each its release's only file
    # the finding's controls: the app named by the word first, as before, and the archive beside an installer
    assert assets.choose(A("Checksum-Tool-1.0-x86_64.AppImage"), "linux", "x86_64").asset
    rel = A("Tool-1.0-win64-checksums.zip", "Tool-1.0-win64-setup.exe")
    assert assets.choose(rel, "windows", "x86_64").asset is rel[1]
    # debug symbols and the source code come in every kind of file, and are passed over in every kind
    for side in ("name-debug.AppImage", "name-dbgsym_1.0_amd64.deb", "name-debuginfo-1.0-1.x86_64.rpm", "name-1.0-src.zip"):
        assert assets.SKIP.search(side), side


def test_the_findings_own_apps_get_their_downloads_and_real_side_files_stay_passed_over():
    for name in ("sourcegit-8.30.linux-amd64.AppImage", "sourcegit_8.30-1_amd64.deb", "Debugtron-0.5.0-x86_64.AppImage",
                 "Debugger-1.0-x86_64.AppImage", "PixelDebug-2.1-linux-x86_64.AppImage", "symbols-viewer-1.0-x86_64.AppImage",
                 "SymbolsPicker-1.0-x86_64.AppImage", "Checksum-Tool-1.0-x86_64.AppImage", "checksum-tool-x86_64.AppImage"):
        assert assets.choose(A(name), "linux", "x86_64", "debian").asset.name == name
    sides = ["name-debug.AppImage", "name-dbgsym_1.0_amd64.deb", "name-src.tar.gz", "name-1.0-linux-x86_64-src.tar.gz",
             "name-debuginfo-1.0-1.x86_64.rpm", "name-debugsource-1.0-1.x86_64.rpm", "OBS-Studio-32.2.2-Sources.tar.gz",
             "name-x86_64.AppImage.sha256", "name-x86_64.AppImage.sha256sum", "name-x86_64.AppImage.sha512", "name-x86_64.AppImage.md5",
             "name-x86_64.AppImage.asc", "name-x86_64.AppImage.sig", "name-x86_64.AppImage.minisig", "name-x86_64.AppImage.zsync",
             "SHA256SUMS", "sha256sums.txt", "checksums.txt", "latest-linux.yml", "name.spdx.json", "name-x86_64.pdb", "name.sym"]
    for family in ("debian", "fedora"):
        for side in sides:
            assert assets.choose(A(side), "linux", "x86_64", family).asset is None, side
        assert assets.choose(A(*sides, "name-x86_64.AppImage"), "linux", "x86_64", family).asset.name == "name-x86_64.AppImage"


def test_r4_2_says_which_files_are_side_files():
    import reqdocs
    r4_files = reqdocs.section(4)
    said = re.search(r"A release's side files are never the download.*?is chosen like any other\.", r4_files, re.S).group(0)
    ticked = re.findall(r"`([^`]+)`", said)
    assert [w for w in ticked if w in SIDE_WORDS] == SIDE_WORDS                 # the words, as the code has them
    for ext in (w for w in ticked if w.startswith(".") and w != "."):           # each extension it gives is one
        assert assets.SKIP.search("name-x86_64.AppImage" + ext), ext
    for side in ("name-debug.AppImage", "name-1.0-src.zip", "name-1.0-checksums.zip", "source.zip", "symbols-1.2.tar.gz",
                 "checksums.zip", "sha256sums.zip"):       # its examples
        assert side in ticked and assets.SKIP.search(side)
    assert "sha512sum" in ticked and assets.SKIP.search("name-1.0-sha512sum.zip")      # "and its like"
    for name in ("sourcegit", "Debugtron", "symbols-viewer", "Checksum-Tool"):
        assert name in ticked and not assets.SKIP.search(name + "-1.0-x86_64.AppImage")
    # a checksum word marks an archive only (PR #781's review, B2-4)
    assert "an archive of checksums (zip, tgz or tar), by such a word of its name" in " ".join(said.split())
    assert "File-Checksum-Tool-1.0-x86_64.AppImage" in ticked and not assets.SKIP.search("File-Checksum-Tool-1.0-x86_64.AppImage")


# ---------------------------------------------------------------- what reading a file's name costs (R4.2; PR #781's review, P3-1)
# How it slipped past: round 2 timed what a filter costs on a long input, on RE2, and not the
# pattern of AppKata's own that the same round wrote beside it, which runs on Python's `re`; and
# B2-4's tests take each checksum word through each kind of file once, in names of 40 characters.
# The class: a pattern of the code's own with a scan inside a try that is made again at every word,
# run on a name a forge gives, which had no length AppKata bounded (it has 255 bytes at most since
# PR #815's B2-2, forges.NAME_BYTES; what is timed here is held whoever gives the name). So every pattern assets.py runs
# on a name is timed on names of 64,000 characters, each of them one word over and over: the words
# the patterns read, a part of one, and the marks a word ends at. The second test holds the first
# to the code: a pattern the module keeps is found by looking, and every call that runs one is on
# a line the first test's roads run. Of them all only the checksum words were slow.
#
# That second test listed the functions that run a pattern and asked for a road named as each. It
# read `def`s alone, so a pattern in a lambda kept by the module was none of its business; and it
# took the Download filter's functions out by their names, RE2's and whatever else they hold, so
# Python's `re` inside one was RE2's to it. P3-1's own pattern put back either way passed all
# three tests, at 2.5 s a name (PR #815's review, P2-2). How it slipped past: the guard was written
# to the code as it stood, where every pattern is run in a `def` and the filter's functions run
# RE2 alone, and nothing changed the code under it to see what it holds. The class: a guard that
# reads the source for what it knows the look of. So it counts every call that compiles or runs
# a pattern, wherever it is written, leaves RE2's out by the call, and asks of each not for a
# name but that the timed roads run its line; and a test changes the module under it both ways.
LONG_NAME = 64000
NAME_UNITS = ["-checksum", ".checksums", "_sha256sum", "-sha", ".sha256", "-debug", "_src", ".tar.", ".", "-v1.2.3",
              ".symbols", "-code", "1.", "-", "_", ".zip", "-linux", "-win", "Win", "-macos", "Mac", "-android", "-ios", ".exe",
              "-x86", "-x86_64", "-arm", "-arm64", "-386", ".386.", "-mips64r6el", "-universal", "-setup", "-portable", "-no-install",
              "sha256sums.txt", "aB", "a", "9", "\n"]
ARCHIVE_UNITS = NAME_UNITS[:10]             # what the side files' pattern reads to its end, which asks of an archive what it asks of no other file
PATTERN_CALLS = ("compile", "search", "match", "fullmatch", "sub", "subn", "split", "findall", "finditer")
A_FILTER = "tool"           # a Download filter that every timed name matches: its own search is RE2's, timed where RE2 is (CR1 #249)


def _name_patterns(mod=assets):
    """Every pattern assets.py keeps in the module, by its name there: a compiled one, and a text,
    which is a pattern (OTHER_ARCH, ARCH_WORDS) or a part of one (SIDE_WORD) and is read as one."""
    found = {}
    for name, value in vars(mod).items():
        if not name.startswith("__"):
            for key, one in value.items() if isinstance(value, dict) else [("", value)]:
                if isinstance(one, (str, re.Pattern)):
                    found[f"{name}[{key!r}]" if key else name] = one if isinstance(one, re.Pattern) else re.compile(one, re.I)
    return found


def _name_roads(name, os_name="linux", mod=assets):
    """Each road to what assets.py runs on a file's name, as a call on this name: to a pattern of
    its own, and to work on a name that is no pattern (the likeness of names that rank the same)."""
    one = A(name)
    return {"the choice": lambda: mod.choose(one, os_name, "x86_64", "debian"),
            "the choice by a filter": lambda: mod.choose(one, os_name, "x86_64", "debian", override=A_FILTER),
            "the cards": lambda: mod.candidates(one, os_name, "x86_64", "debian"),
            "exe_hint": lambda: mod.exe_hint(name), "exe_type": lambda: mod.exe_type(name, b"", [name]),
            "exe_type in a Squirrel release": lambda: mod.exe_type(name, b"", [name, "RELEASES"]),
            "checksums_for": lambda: mod.checksums_for(one[0], one),
            # two files that rank the same beside a saved name, told apart by the names' words and their ends (R4.9.3)
            "names that rank the same": lambda: mod._of_card([(0, 0, a, "") for a in A("2" + name, "3" + name)], "1" + name)}


def _timed_names(length=LONG_NAME):
    """The names the timing runs on, each with the platform it is a file for: "Tool", one unit
    over and over up to this length, and an ending a platform installs. An archive is a download
    on Windows (.zip) and on Linux (.tar.gz)."""
    for unit in NAME_UNITS:
        for end, os_name in ((".AppImage", "linux"), (".zip", "windows"), (".tar.gz", "linux")) if unit in ARCHIVE_UNITS else ((".AppImage", "linux"),):
            yield ("Tool" + unit * (length // len(unit) + 1))[:length] + end, os_name


def _pattern_calls(source):
    """Every call in assets.py's source that compiles or runs a pattern, as (where, the call):
    where is the `def` or `lambda` the call is written in, the innermost, as (its name, its first
    line), and None for a call made as the module is read. The call is known by its name
    (PATTERN_CALLS), whatever it is called on. RE2's are none of them: `re2.compile`, and a search
    by the filter that `_built` gave, as the first of the two it returns. They are left out call
    by call, so a pattern of Python's `re` beside one counts."""
    found = []

    def walk(node, where, re2s):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            where = (getattr(node, "name", "<lambda>"), min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])]))
            re2s = re2s | {n.targets[0].elts[0].id for n in ast.walk(node)
                           if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)
                           and n.value.func.id == "_built" and isinstance(n.targets[0], ast.Tuple) and isinstance(n.targets[0].elts[0], ast.Name)}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in PATTERN_CALLS:
            on = node.func.value
            if not (isinstance(on, ast.Name) and (on.id == "re2" or on.id in re2s)):
                found.append((where, node))
        for child in ast.iter_child_nodes(node):
            walk(child, where, re2s)
    walk(ast.parse(source), None, frozenset())
    return found


def _lines_run(mod, calls):
    """The lines of this module that these calls run, each as (where, the line): where is the
    `def` or `lambda` whose line it is, as (its name, its first line), and None for a line run by
    a comprehension of one. Read by `sys.monitoring` under a tool of its own, so it runs beside
    whatever measures coverage and leaves it be. A `lambda` written on one line has no line of
    its own to come to, so the start of each is taken as its first line run."""
    monitoring, ran, path = sys.monitoring, set(), mod.__file__
    tool = next(i for i in (3, 4, monitoring.PROFILER_ID) if monitoring.get_tool(i) is None)

    def line(code, number):
        if code.co_filename != path:
            return monitoring.DISABLE           # not this module's: it isn't told of again
        ran.add((None if code.co_name in ("<genexpr>", "<listcomp>", "<setcomp>", "<dictcomp>") else (code.co_name, code.co_firstlineno), number))

    def start(code, offset):
        return line(code, code.co_firstlineno)

    monitoring.use_tool_id(tool, "the lines assets.py's timed roads run")
    try:
        monitoring.register_callback(tool, monitoring.events.LINE, line)
        monitoring.register_callback(tool, monitoring.events.PY_START, start)
        monitoring.set_events(tool, monitoring.events.LINE | monitoring.events.PY_START)
        for call in calls:
            call()
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, monitoring.events.LINE, None)
        monitoring.register_callback(tool, monitoring.events.PY_START, None)
        monitoring.free_tool_id(tool)
    return ran


class TooManySteps(AssertionError):
    pass


SLACK = 3       # lines: what two counts of the same work may differ by where the run is measured (_steps)
# where what is installed beside Python is: its packages' folders (coverage.py's among them)
_INSTALLED = tuple(sorted({os.path.join(folder, "") for folder in (sysconfig.get_path("purelib"), sysconfig.get_path("platlib")) if folder}))


def _steps(call, at_most):
    """How many lines of Python a call runs, its own and those of whatever it calls, and what it gave: a count
    of the work done, the same on a busy machine as on an idle one. Past `at_most` the call is stopped where it
    is (TooManySteps), so work that has grown out of all measure fails at once instead of being waited for.
    Read by `sys.monitoring` under a tool of its own, as _lines_run is, beside whatever measures coverage.

    The lines counted are AppKata's and the standard library's. Those of what is installed beside Python are
    left out: coverage.py's own run in this thread where a run is measured, and they are none of the call's
    work. A measured run still counts a line more the first time it meets a piece of code (tier 1 measured, as
    CI runs it, counted 12 lines for a check that is 11): SLACK is what a comparison of two counts allows for it.

    For the tests that held work to a length of time (the owner's decision of Dec 30, the walk thru's item 20):
    a bound of a quarter second or a second on some milliseconds of work is a guess at a machine's load, and one
    stall failed such a test on CI's runner (#1057's run on a41345f). What those tests mean to bound is how the
    work grows with what it is given, and that is counted."""
    monitoring, count = sys.monitoring, [0]
    tool = next(i for i in (3, 4, monitoring.PROFILER_ID) if monitoring.get_tool(i) is None)

    def line(code, number):
        if code.co_filename.startswith(_INSTALLED):
            return monitoring.DISABLE           # not the call's: it isn't told of again
        count[0] += 1
        if count[0] > at_most:
            monitoring.set_events(tool, 0)
            raise TooManySteps(f"more than {at_most} lines of Python run")

    monitoring.use_tool_id(tool, "the lines a call runs, counted")
    try:
        monitoring.register_callback(tool, monitoring.events.LINE, line)
        monitoring.set_events(tool, monitoring.events.LINE)
        return count, call()
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, monitoring.events.LINE, None)
        monitoring.free_tool_id(tool)


def test_the_count_of_steps_is_of_the_lines_a_call_runs_and_stops_a_call_past_its_bound():
    def work(n):
        total = 0
        for i in range(n):
            total += i
        return total
    (few,), got = _steps(lambda: work(10), 1000)
    (more,), _ = _steps(lambda: work(110), 1000)
    assert got == 45 and abs(more - few - 200) <= SLACK and few < 40      # two lines a round, and the same every time it is asked
    assert abs(_steps(lambda: work(10), 1000)[0][0] - few) <= SLACK
    with pytest.raises(TooManySteps, match="more than 1000 lines of Python run"):
        _steps(lambda: work(10 ** 9), 1000)                                # (stopped at the bound, never run to its end)
    # the standard library's lines count (the work may be there), and those of what is installed beside Python don't
    import difflib
    assert _steps(lambda: difflib.SequenceMatcher(None, "abab" * 20, "aabb" * 20).ratio(), 10 ** 6)[0][0] > 500
    assert _INSTALLED and all(os.path.isabs(folder) and folder.endswith(os.sep) for folder in _INSTALLED)
    assert pytest.__file__.startswith(_INSTALLED) and not difflib.__file__.startswith(_INSTALLED) and not assets.__file__.startswith(_INSTALLED)
    theirs, own = (compile("a = 1\n" * 50, os.path.join(folder, "module.py"), "exec")
                   for folder in (os.path.join(_INSTALLED[0], "some_package"), os.path.join(ROOT, "tests", "no-such-folder")))      # (not under src/ or scripts/: coverage.py would look for the file)
    (installed,), _ = _steps(lambda: exec(theirs), 1000)
    (ours,), _ = _steps(lambda: exec(own), 1000)
    assert installed <= 1 + SLACK and abs(ours - installed - 50) <= SLACK, (installed, ours)
    assert all(sys.monitoring.get_tool(i) != "the lines a call runs, counted" for i in range(6))


def _not_timed(mod, without=()):
    """The calls of this module that run a pattern in a `def` or a `lambda` and are on no line the
    timed roads run, as (where, the line): the roads of every timed name, at a length that takes no
    time, since which lines a name runs is its words' doing and not its length's. `without`: the
    roads left out, to see what each one holds."""
    with open(mod.__file__, encoding="utf-8") as f:
        calls = [(where, call) for where, call in _pattern_calls(f.read()) if where is not None]
    ran = _lines_run(mod, [road for name, os_name in _timed_names(60)
                           for what, road in _name_roads(name, os_name, mod).items() if what not in without])
    return sorted({(where, call.lineno) for where, call in calls
                   if not any((by, line) in ran for by in (where, None) for line in range(call.lineno, call.end_lineno + 1))})


# Names of 255 characters that rank the same, as a saved name and the files of a later release:
# the shapes the review found dearest to tell apart (PR #815's review, P2-1), and one letter repeated
TIED_SHAPES = [("a", "ab"), ("ab", "a"), ("abc", "cba"), ("aaab", "ab"), ("abab", "aabb"), ("x", "x")]


def test_tied_names_are_told_apart_at_once_however_many_and_however_long_they_are():
    # Decision 9's road (e79e182): files that rank the same beside a saved answer were told apart by
    # difflib.SequenceMatcher over the whole names, 7.1 s for three names of 8,000 characters. Its
    # answer was a cut at 255 characters and a test of one letter repeated, which is the cheap shape:
    # two letters by turns beside one cost up to 105 ms a pair at that length, for every file that
    # ranks the same, 3.6 s for 50 of them and 55 s for 1,000 (P2-1). How it slipped past: the test
    # bounded the length the finding named and timed one shape and three files. The class: work on
    # a release's names that grows faster than their text. So what tells names apart is measured on the
    # shapes that were dearest, on as many files as a release holds, and on names of any length.
    #
    # Measured by its steps, never by a clock (the walk thru's item 20). It was held to a quarter second, for 5
    # to 10 ms of work: a guess at a machine's load, where the property is how the work grows. One pass over a
    # name is at most three lines of Python for each of its characters (the loop that walks two names from
    # their start, then from their end), and the rest is a set number a name: 0.53 to 3.39 lines a character,
    # counted, the same for 100 names as for 1,000 and for names of 1,000 characters as of 32,000. The
    # finding's road ran the names against each other again and again, thousands of lines a character.
    def counted(cands, why, picked, what):
        characters = sum(len(c[2].name) for c in cands)
        try:
            (steps,), c = _steps(lambda: assets.best(cands, why, picked=picked), 4 * characters)
        except TooManySteps as e:
            raise AssertionError(f"telling {what} apart: {e}, four for each of the names' {characters} characters") from None
        assert c.asset is not None
        return steps / characters

    for saved, theirs in TIED_SHAPES:
        picked = "Win-" + (saved * 255)[:247] + ".zip"
        rel = A(*("Win-" + (theirs * 255)[:243] + f"{i:04d}.zip" for i in range(1000)))
        cands, why = assets.offered(rel, "windows", "x86_64")
        assert len(picked) == 255 and {len(c[2].name) for c in cands} == {255}
        assert len(cands) == 1000 and len({c[0] for c in cands}) == 1, "the files rank the same, every one"
        each = counted(cands, why, picked, f"1,000 names of 255 characters ({saved!r} beside {theirs!r})")
        # ...and a tenth of the files is a tenth of the work: the same for each character, whatever their number
        fewer = counted(cands[:100], why, picked, f"100 names of 255 characters ({saved!r} beside {theirs!r})")
        assert abs(each - fewer) < 0.01, (saved, theirs, each, fewer)             # (lines a character: a line or two in 25,000 is nothing)
    by_length = {}
    for length in (8000, 32000):
        long = "x" * length
        rel = A(f"Tool-1.0-win64-{long}-a.zip", f"Tool-1.0-win64-{long}-b.zip", f"Tool-1.0-win64-{long}-c.zip")
        by_length[length] = counted(*assets.offered(rel, "windows", "x86_64"), f"Tool-0.9-win64-{long}-b.zip", f"three names of {length} characters")
    assert abs(by_length[8000] - by_length[32000]) < 0.05, by_length          # four times the text is four times the work, no more
    # and the likeness still picks the file most like the saved one (R4.9.3)
    short = A("Tool-2.0-win64-legacy.zip", "Tool-2.0-win64.zip")
    assert assets.choose(short, "windows", "x86_64", picked="Tool-1.0-win64-legacy.zip").asset.name == "Tool-2.0-win64-legacy.zip"
    # The whole names are judged, whatever their length (P2-4). 8f54395 cut them at 255 characters,
    # after lowering: names that differ past the cut were one name to it, and so were two of 253
    # characters that are 263 in lower case (U+0130 is two characters there), and the first by
    # rank was taken, whichever the saved file was. A forge's file has a name of 255 bytes at most
    # now (forges.NAME_BYTES), and what tells names apart needs no cut.
    for middle, said in (("x" * 250, "over 255 characters"), ("\u0130" * 10 + "x" * 222, "longer in lower case")):
        files = [f"Tool-2.0-{middle}-win64-a.zip", f"Tool-2.0-{middle}-win64-b.zip"]
        assert said != "longer in lower case" or (len(files[0]) == 253 and len(files[0].lower()) == 263)
        for order in (files, files[::-1]):
            for mine in files:
                taken = assets.choose(A(*order), "windows", "x86_64", picked=mine.replace("2.0", "1.0")).asset.name
                assert taken == mine, f"names {said}: …{taken[-12:]} after …{mine[-12:]}"


def test_every_pattern_run_on_a_files_name_ends_at_once_on_a_name_of_64_000_characters(monkeypatch):
    import time

    def timed(what, call, name):
        start = time.perf_counter()
        call()
        taken = time.perf_counter() - start
        # 37 ms at most, measured (the choice of a file, by a filter and for the cards too, for a name of dots; 10 ms to tell
        # names that rank the same apart); the finding's names took 2.5 s
        assert taken < 0.5, f"{what} took {taken:.2f} s on a name of {len(name)} characters, {name[:40]!r}… to …{name[-12:]!r}"

    patterns = _name_patterns()
    monkeypatch.setattr(assets, "_asked", assets._Asked())          # what the filter answered for these names isn't kept past this test
    for name, os_name in _timed_names():
        for what, call in _name_roads(name, os_name).items():
            timed(what, call, name)
        for what, pattern in patterns.items() if name.endswith(".AppImage") else [("SKIP", assets.SKIP)]:
            timed(what, lambda: pattern.search(name), name)
    # the finding's own name is the app's download, as its short one is, and the archive of that name is passed over
    name = "Tool" + "-checksum" * 7111 + "-x86_64.AppImage"
    assert len(name) > LONG_NAME and assets.choose(A(name), "linux", "x86_64").asset.name == name
    assert assets.choose(A(name[:-9] + ".tar.gz", "Tool-x86_64.AppImage"), "linux", "x86_64").asset.name == "Tool-x86_64.AppImage"
    # a line break in a name is a character like any other: the ending asked about is the name's, whatever is before it
    assert assets.SKIP.search("tool-checksums-\n1.0.zip") and not assets.SKIP.search("tool-checksums-\n1.0.AppImage")


def test_the_patterns_timed_are_all_that_assets_py_runs_on_a_name():
    with open(assets.__file__, encoding="utf-8") as f:
        source = f.read()
    tree, calls = ast.parse(source), _pattern_calls(source)
    # as the module is read a pattern is compiled and no more, each into a value the module keeps under a name:
    # those are the patterns the timing finds by looking, whatever they are named
    at_module = [(call.func.attr, call.lineno) for where, call in calls if where is None]
    kept_at = {(c.func.attr, c.lineno): t.id for n in tree.body if isinstance(n, ast.Assign) for c in ast.walk(n.value)
               if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) for t in n.targets if isinstance(t, ast.Name)}
    assert at_module and all(what == "compile" and (what, line) in kept_at for what, line in at_module), at_module
    kept = set(_name_patterns())
    assert {"SKIP", "UNIVERSAL", "OTHER_OS", "OTHER_ARCH", "OS_WORDS['linux']", "OS_WORDS['windows']", "OS_WORDS['macos']",
            "ARCH_WORDS['x86_64']", "ARCH_WORDS['arm64']", "_WORD"} <= kept, kept
    compiled = {kept_at[one] for one in at_module}
    assert all(any(k == name or k.startswith(name + "[") for k in kept) for name in compiled), compiled - kept
    # every other one is run in a def or a lambda, on a line the timed roads run: in each function that reads a name, and no fewer
    inside = {where[0] for where, _ in calls if where is not None}
    assert inside == {"_scored", "exe_hint", "exe_type", "checksums_for", "_words"}, inside
    assert _not_timed(assets) == [], "a pattern assets.py runs on a name, on a line no timed road runs: time it in _name_roads"


def _changed(tmp_path, monkeypatch, name, *changes):
    """assets.py with these changes to its text, each (old, new), loaded as a module beside it."""
    import importlib.util
    with open(assets.__file__, encoding="utf-8") as f:
        source = f.read()
    for old, new in changes:
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    path = tmp_path / f"{name}.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"appkata_core.{name}", path)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)        # as a dataclass looks its module up
    spec.loader.exec_module(mod)
    return mod


# P3-1's own pattern (#781's pass 3), which costs the square of a name's length, as the review put it back (P2-2)
SLOW_AGAIN = r'r"[-_.](checksums?|sha\d+sums?)(?=(?:[-_.].*)?\.(?:zip|tgz|tar\.[a-z0-9]+)$)"'
CHANGED = {
    # in a lambda the module keeps, which the cards use to drop files: no `def`, no kept pattern
    "in_a_lambda": ("the cards", ("<lambda>", "of_each_kind"), [
        ("def of_each_kind(cands: list) -> list[Choice]:",
         f"_sums_archive = lambda n: re.search({SLOW_AGAIN}, n, re.I)\n\n\ndef of_each_kind(cands: list) -> list[Choice]:"),
        ("    for score, _, a, k in cands:\n        key = order_key(k, a.name)\n",
         "    for score, _, a, k in cands:\n        if _sums_archive(a.name):\n            continue\n        key = order_key(k, a.name)\n")]),
    # on Python's `re`, inside the function that runs the filter's search on RE2
    "beside_re2": ("the choice by a filter", ("found",), [
        ("        # the name as bytes: a name with half a surrogate pair is still a name to choose among\n",
         f"        if re.search({SLOW_AGAIN}, name, re.I):\n            return False\n"
         "        # the name as bytes: a name with half a surrogate pair is still a name to choose among\n")]),
}


@pytest.mark.parametrize("how", CHANGED)
def test_a_slow_pattern_put_back_where_the_guard_didnt_look_is_counted_and_timed(how, tmp_path, monkeypatch):
    road, where, changes = CHANGED[how]
    mod = _changed(tmp_path, monkeypatch, f"assets_{how}", *changes)
    with open(mod.__file__, encoding="utf-8") as f:
        new = [(by, call) for by, call in _pattern_calls(f.read()) if by is not None and by[0] == where[0] and call.func.attr == "search"]
    assert len(new) == 1, "the pattern's call is counted, where it is written"
    # the timed roads run it: one road does, and without that road the guard says which line no road runs
    assert _not_timed(mod) == []
    assert _not_timed(mod, without=(road,)) == [(new[0][0], new[0][1].lineno)]
    # and what that road takes on the finding's name shows it, at half the timed length: 0.6 s against 10 ms
    name = "Tool" + "-checksum" * 3556 + "-x86_64.AppImage"

    def taken(module):
        import time
        start = time.perf_counter()
        _name_roads(name, mod=module)[road]()
        return time.perf_counter() - start
    slow, usual = taken(mod), max(taken(assets), 0.001)
    assert slow > 10 * usual, f"{road}: {slow * 1000:.0f} ms with the pattern put back, {usual * 1000:.0f} ms without"


# ---------------------------------------------------------------- a filter and another family's package (R4.2, R2.6.4; CR1 #333)
# How it slipped past: the one test of a filter that picks a native package of another family asked
# that it be chosen, on a computer of no family, and no test installed what such a choice gives. So
# none saw that the choice never asked whether the computer can install the file.
@pytest.mark.parametrize("family,native,other,needs", [("debian", "deb", "rpm", ("rpm", "dnf")), ("fedora", "rpm", "deb", ("dpkg-deb", "apt-get")),
                                                       ("", "", "rpm", ("rpm", "dnf")), ("", "", "deb", ("dpkg-deb", "apt-get"))])
def test_a_filter_chooses_another_familys_package_only_where_its_tools_are(tools, family, native, other, needs):
    files = {"deb": "a_1.0_amd64.deb", "rpm": "a-1.0-1.x86_64.rpm"}
    rel, picks = A(*files.values()), rf"\.{other}$"
    its_own = ("rpm", "dnf") if other == "deb" else ("dpkg-deb", "apt-get")
    for have in ((), needs[:1], needs[1:], its_own):        # none of the tools, one of the two, or only the computer's own
        tools(*have)
        for given in (rel, A(files[other])):
            got = assets.choose(given, "linux", "x86_64", family, override=picks)
            assert (got.asset, got.kind, got.reason) == (None, "", "no download for Linux x86_64"), have
    tools(*needs)
    got = assets.choose(rel, "linux", "x86_64", family, override=picks)
    assert (got.asset.name, got.kind) == (files[other], other)
    # with no filter the other family's package is never the download, whatever is installed
    tools("rpm", "dnf", "dpkg-deb", "apt-get")
    assert assets.choose(A(files[other]), "linux", "x86_64", family).asset is None
    # and the computer's own needs no look: it is chosen with a filter and without one
    if native:
        tools()
        assert assets.choose(rel, "linux", "x86_64", family).asset.name == files[native]
        assert assets.choose(rel, "linux", "x86_64", family, override=rf"\.{native}$").asset.name == files[native]


def test_a_native_package_needs_its_reader_and_its_package_manager(tools):
    tools()
    assert assets.tools_missing("deb") == ["dpkg-deb", "apt-get"] and assets.tools_missing("rpm") == ["rpm", "dnf"]
    tools("rpm", "apt-get")
    assert assets.tools_missing("deb") == ["dpkg-deb"] and assets.tools_missing("rpm") == ["dnf"]
    for kind in ("appimage", "tarball", "flatpak", "zip", "exe", "msi", ""):         # what a release's other files need is theirs to ask
        assert assets.tools_missing(kind) == []


# ---------------------------------------------------------------- a filter chooses among the files this computer can run (R2.6.4, R4.2; CR1 #798)
# How it slipped past: R2.6.4 said a filter "overrides automatic asset selection", and nothing held
# that sentence to the code, where a filter narrows the release's files first and R4.2's rules then
# pass over what this computer can't run. Each fix of a CPU's or a platform's name (CR1 #301, #302,
# #791) took a file out of a filter's reach too, and its tests chose without a filter. The owner's
# decision (2026-12-23): the code is right, and the sentence was wrong. The class: a rule of R4.2
# that a filter is said to set aside. Each kind of file R4.2 passes over is asked for by a filter
# that names it alone, beside a file this computer can run, on each platform.
NOT_THIS_COMPUTERS = [
    # (the file a filter names, the file this computer can run, the platform, the CPU, the family, the filter)
    ("foo-1.0-win32.zip", "foo-1.0-win64.zip", "windows", "x86_64", "", "win32"),                      # the finding's two
    ("tool_1.0_linux_386.tar.gz", "tool_1.0_linux_amd64.tar.gz", "linux", "x86_64", "", "386"),
    ("foo-1.0-arm64.zip", "foo-1.0-x64.zip", "windows", "x86_64", "", "arm64"),                        # another CPU's name
    ("foo_1.0_i386.deb", "foo_1.0_amd64.deb", "linux", "x86_64", "debian", "i386"),
    ("foo-1.0-1.aarch64.rpm", "foo-1.0-1.x86_64.rpm", "linux", "x86_64", "fedora", "aarch64"),
    ("Tool-1.0-aarch64.AppImage", "Tool-1.0-x86_64.AppImage", "linux", "x86_64", "", "aarch64"),
    ("Tool-1.0-x86_64.AppImage", "Tool-1.0-aarch64.AppImage", "linux", "arm64", "", "x86_64"),
    ("tool_1.0_linux_armv7.tar.gz", "tool_1.0_linux_arm64.tar.gz", "linux", "arm64", "", "armv7"),
    ("Tool-1.0-x64.dmg", "Tool-1.0-arm64.dmg", "macos", "arm64", "", "x64"),
    ("Tool-1.0.dmg", "Tool-1.0-x86_64.AppImage", "linux", "x86_64", "", r"\.dmg$"),                    # another platform's file
    ("Tool-Setup-1.0.exe", "Tool-1.0-x86_64.AppImage", "linux", "x86_64", "", r"\.exe$"),
    ("tool-darwin-amd64.tar.gz", "tool-linux-amd64.tar.gz", "linux", "x86_64", "", "darwin"),
    ("tool-windows-amd64.zip", "tool-linux-amd64.tar.gz", "linux", "x86_64", "", "windows"),
    ("tool-freebsd-amd64.tar.gz", "tool-linux-amd64.tar.gz", "linux", "x86_64", "", "freebsd"),
    ("Tool-1.0-android.apk", "Tool-1.0-x86_64.AppImage", "linux", "x86_64", "", r"\.apk$"),
    ("tool-linux-amd64.tar.gz", "tool-windows-amd64.zip", "windows", "x86_64", "", "linux"),
    ("tool-macos-x64.zip", "tool-windows-x64.zip", "windows", "x86_64", "", "macos"),
    ("Tool-1.0-x86_64.AppImage", "Tool-1.0-x64-setup.exe", "windows", "x86_64", "", "AppImage"),
    ("Tool-1.0-x64-setup.exe", "Tool-1.0-arm64.dmg", "macos", "arm64", "", "setup")]


@pytest.mark.parametrize("named,runs,os_name,cpu,family,picks", NOT_THIS_COMPUTERS, ids=[f"{c[0]} on {c[2]} {c[3]}" for c in NOT_THIS_COMPUTERS])
def test_a_filter_that_names_another_cpus_or_platforms_file_gives_no_download(tools, named, runs, os_name, cpu, family, picks):
    from appkata_core import catalog
    tools("dpkg-deb", "apt-get", "rpm", "dnf")              # every package tool is here: none of these is passed over for want of one
    nothing = (None, "", f"no download for {assets.pretty(os_name)} {cpu}")
    chosen = lambda rel, **how: (lambda c: (c.asset.name if c.asset else None, c.kind, c.reason))(      # noqa: E731
        assets.choose(rel, os_name, cpu, family, **how))
    assert re.search(picks, named, re.I) and not re.search(picks, runs, re.I)                           # the filter names that file alone
    for rel in (A(named), A(named, runs), A(runs, named)):
        assert chosen(rel, override=picks) == nothing                       # alone, and beside the file this computer runs
        assert assets.candidates(rel, os_name, cpu, family, override=picks) == []               # the plan has no card for it
        assert assets.offered(rel, os_name, cpu, family, picks) == ([], nothing[2])
        # your own filter is never set aside for it, and so the catalog has no file (R2.6.4)
        yours = {"assetFilter": picks, "sourceFilter": picks}
        assert catalog.choose_with(yours, rel, os_name, cpu, family).asset is None
        assert catalog.choose_with(yours, rel, os_name, cpu, family, picked=named).asset is None       # nor does a saved answer bring it in
    # without the filter, and with one that leaves both, the file this computer runs is the download
    assert chosen(A(named, runs))[0] == chosen(A(named, runs), override=".")[0] == runs
    assert chosen(A(named, runs), override=picks, invert=True)[0] == runs
    assert chosen(A(named)) == chosen(A(named), override=".") == nothing
    # a Trust's recommended filter that names such a file "matches no file here", and is ignored (R4.2, R10.3.1)
    theirs = {"assetFilter": picks, "by": {"assetFilter": "foss-picks"}}
    assert catalog.choose_with(theirs, A(named, runs), os_name, cpu, family).asset.name == runs


def test_r2_6_4_says_a_filter_chooses_among_the_files_this_computer_can_run():
    import reqdocs
    said = " ".join(reqdocs.item("R2.6.4").split())
    assert "overrides" not in said                         # what it said, and the code never did
    assert said.startswith("**Download filter.** A regex for each OS and architecture that chooses the download in place of "
                           "AppKata's own choice (R4.2), among the files of the release this computer can run and no others.")
    assert "one of another platform, one named for another CPU" in said and "or a release's side file" in said
    assert "with a filter as without one" in said
    # the two messages, as the choice gives them
    assert '"no download for <OS> <arch>"' in said and '"the download filter matches nothing"' in said
    assert assets.choose(A("foo-1.0-win32.zip"), "windows", "x86_64", override="win32").reason == "no download for Windows x86_64"
    assert assets.choose(A("foo-1.0-win32.zip"), "windows", "x86_64", override="win64").reason == "the download filter matches nothing"
    # what a filter adds: the other family's package, where its tools are (CR1 #333; the test above this section)
    assert "the other family's package" in said and "`rpm` and `dnf`, `dpkg-deb` and `apt-get`" in said
    assert assets.PACKAGE_TOOLS == {"deb": ("dpkg-deb", "apt-get"), "rpm": ("rpm", "dnf")}
    # and R4.2 still says which files are chosen on Windows
    assert "Only x64 files are chosen." in " ".join(reqdocs.item("R4.2").split())


# ---------------------------------------------------------------- one list for the catalog, the plan and the install (R4.2, R4.9; CR1 #788)
# How it slipped past: the install plan took a release's files from candidates(), which had no
# filter to take, while the catalog and the install chose with the Source's; and no test of a plan
# set a filter. The class: readers of a release's files that don't start from one list. The first
# test holds the plan's cards and the install's file to each other, for every filter there can be.
ONE_RELEASE = ["Tool-1.0-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz", "tool_1.0_amd64.deb", "tool-1.0-1.x86_64.rpm",
               "Tool-1.0-aarch64.AppImage", "Tool-1.0-x86_64.AppImage.sha256", "Tool-1.0-src.tar.gz",
               "Tool-1.0-win64.zip", "Tool-1.0-portable.exe", "Tool-Setup-1.0.exe", "Tool-1.0-x64.msi", "Tool-1.0.dmg"]
KINDS = ["appimage", "flatpak", "deb", "rpm", "tarball", "zip", "exe", "msi", "msix", "dmg", "pkg", "portable", "system", ""]


def _with_filters(yours, recommended, os_name):
    from appkata_core import catalog
    ss = {"asset_filters": {f"{os_name}-x86_64": yours}} if yours else {}
    rec, by = ({"assetFilter": recommended}, {"assetFilter": "foss-picks"}) if recommended else ({}, {})
    return catalog.effective_source(ss, rec, by, os_name, "x86_64", False)


# The same release with a second file beside each kind's that ranks the same as it. Those of the
# first card's kind have cards of their own (R4.9.1), and what holds of a plan's cards holds of
# them too (the close calls, below); a later kind's second file has none, and no card names it.
WITH_CLOSE_FILES = ONE_RELEASE + ["Tool-1.0-x86_64-qt6.AppImage", "Tool-1.0-linux-x86_64-musl.tar.gz", "tool_1.0_amd64-noble.deb",
                                  "tool-1.0-1.fc43.x86_64.rpm", "Tool-1.0-win64-PDBs.zip", "Tool-1.0-standalone.exe",
                                  "Tool-Installer-1.0.exe", "Tool-1.0-x64-legacy.msi"]


@pytest.mark.parametrize("names", [ONE_RELEASE, WITH_CLOSE_FILES], ids=["one file of each kind", "with close files"])
@pytest.mark.parametrize("os_name,family", [("linux", "debian"), ("linux", "fedora"), ("linux", ""), ("windows", "")])
@pytest.mark.parametrize("yours,recommended", [("", ""), (r"\.tar\.gz$", ""), (r"\.(deb|rpm|msi)$", ""), ("nomatch", ""), ("(", ""),
                                               ("sha256", ""), ("aarch64", ""), ("", r"\.tar\.gz$"), ("", r"\.(deb|rpm|msi)$"),
                                               ("", "nomatch"), ("", "("), ("portable|Setup", "nomatch"), ("nomatch", "portable")])
def test_the_install_plans_files_and_the_installs_file_come_from_one_list(tools, os_name, family, yours, recommended, names):
    from appkata_core import catalog
    tools("rpm", "dnf", "dpkg-deb", "apt-get")
    eff, rel = _with_filters(yours, recommended, os_name), A(*names)
    cards = catalog.candidates_with(eff, rel, os_name, "x86_64", family)
    name = lambda choice: choice.asset.name if choice.asset else None       # noqa: E731
    # the card the dialog preselects is the catalog's file, and no card when the catalog has no file
    assert name(catalog.choose_with(eff, rel, os_name, "x86_64", family)) == (name(cards[0]) if cards else None)
    for card in cards:              # installing a card downloads that card's own file (CR1 #792), here and at each update
        assert name(catalog.choose_with(eff, rel, os_name, "x86_64", family, prefer=card.kind, picked=name(card))) == name(card)
        later = name(card).replace("1.0", "1.1")                # the same card of the next release, whose files have other names
        for order in (names, names[::-1]):                      # whatever order the forge gives that release's files in
            assert name(catalog.choose_with(eff, A(*(n.replace("1.0", "1.1") for n in order)), os_name, "x86_64", family,
                                            prefer=card.kind, picked=name(card))) == later
        first = next(c for c in cards if c.kind == card.kind)   # a kind alone, with no file named, is the first card of that kind
        assert name(catalog.choose_with(eff, rel, os_name, "x86_64", family, prefer=card.kind)) == name(first)
    for prefer in KINDS:            # and whatever is preferred or picked, the install takes a file the plan has a card for
        assert name(catalog.choose_with(eff, rel, os_name, "x86_64", family, prefer=prefer)) in ([name(c) for c in cards] or [None])
        for picked in ONE_RELEASE + [name(c) for c in cards] + ["Tool-0.9-portable.exe", "Tool-0.9.pkg", "nothing"]:
            assert name(catalog.choose_with(eff, rel, os_name, "x86_64", family, prefer=prefer, picked=picked)) in ([name(c) for c in cards] or [None])
    if yours and yours != "(":      # every card is a file your filter leaves
        assert all(re.search(yours, name(c)) for c in cards)


def test_the_plans_cards_with_a_filter_of_yours_and_with_one_a_trust_recommends():
    from appkata_core import catalog
    rel = A("Tool-1.0-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz")
    cards = lambda yours, recommended: [c.asset.name for c in catalog.candidates_with(      # noqa: E731
        _with_filters(yours, recommended, "linux"), rel, "linux", "x86_64", "debian")]
    assert cards("", "") == ["Tool-1.0-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz"]
    assert cards(r"\.tar\.gz$", "") == ["Tool-1.0-linux-x86_64.tar.gz"]             # the finding's: the plan had both, the AppImage first
    assert cards("", r"\.tar\.gz$") == ["Tool-1.0-linux-x86_64.tar.gz"]             # a Trust's recommended filter, with none of yours
    assert cards(r"AppImage$", r"\.tar\.gz$") == ["Tool-1.0-x86_64.AppImage"]       # yours before theirs
    assert cards("nomatch", "") == [] and cards("(", "") == []                      # yours that leaves nothing: no file, as the catalog has none
    assert cards("", "nomatch") == cards("", "(") == cards("", "")                  # theirs that leaves nothing is ignored (R10.3.1)
    assert cards("nomatch", r"\.tar\.gz$") == []                                   # and never stands in for yours
    # assets.candidates takes the filter itself, as choose does
    assert [c.asset.name for c in assets.candidates(rel, "linux", "x86_64", "debian", override=r"\.tar\.gz$")] == ["Tool-1.0-linux-x86_64.tar.gz"]
    assert [c.asset.name for c in assets.candidates(rel, "linux", "x86_64", "debian", override="AppImage", invert=True)] == ["Tool-1.0-linux-x86_64.tar.gz"]
    assert assets.offered(rel, "linux", "x86_64", "debian", "nomatch") == ([], "the download filter matches nothing")
    assert assets.offered(rel, "linux", "x86_64", "debian", "(") == ([], "the download filter isn't valid RE2 syntax")
    assert assets.offered(A("Tool.dmg"), "linux", "x86_64") == ([], "no download for Linux x86_64")


# ---------------------------------------------------------------- the picked card's own file (R4.9.2, R4.9.3; CR1 #792)
# How it slipped past: the test of the class above held a card to the first card of its kind, which
# is what the code did. The install knew the picked card by its kind alone, and a release's portable
# .exe and its installer .exe are two cards of one kind (R15.3), the portable one first: picking
# the installer's card downloaded the portable file, and ran it as the installer the card said it
# was. The class: a card known to the install by less than the plan shows of it. The test above now
# installs every card of every plan by its file; these are the finding's own release, and what an
# update takes after it.
TWO_EXES = ["tool-1.0-portable.exe", "tool-1.0-setup.exe", "tool-1.0-x64.msi"]


def test_each_card_of_a_release_with_a_portable_and_an_installer_exe_installs_its_own_file():
    rel = A(*TWO_EXES)
    cards = assets.candidates(rel, "windows", "x86_64")
    assert [(c.asset.name, c.kind) for c in cards] == [("tool-1.0-portable.exe", "exe"), ("tool-1.0-x64.msi", "msi"),
                                                       ("tool-1.0-setup.exe", "exe")]
    for card in cards:
        got = assets.choose(rel, "windows", "x86_64", prefer=card.kind, picked=card.asset.name)
        assert (got.asset.name, got.kind) == (card.asset.name, card.kind)
    assert assets.choose(rel, "windows", "x86_64", prefer="exe").asset.name == "tool-1.0-portable.exe"      # the kind alone: the first of them


@pytest.mark.parametrize("picked,later,taken", [
    # the next release's file of the same card: its names are others
    ("tool-1.0-setup.exe", ["tool-1.1-portable.exe", "tool-1.1-setup.exe", "tool-1.1-x64.msi"], "tool-1.1-setup.exe"),
    ("tool-1.0-portable.exe", ["tool-1.1-portable.exe", "tool-1.1-setup.exe", "tool-1.1-x64.msi"], "tool-1.1-portable.exe"),
    ("tool-1.0-x64.msi", ["tool-1.1-portable.exe", "tool-1.1-setup.exe", "tool-1.1-x64.msi"], "tool-1.1-x64.msi"),
    ("tool-1.0-setup.exe", ["tool-1.1-portable.exe", "Tool-Installer-1.1-x64.exe", "tool-1.1.exe"], "Tool-Installer-1.1-x64.exe"),
    # a release that names its files alike each time: the file of that name, whatever else is of its card
    ("tool-setup.exe", ["tool-portable.exe", "tool-x64.exe", "tool-setup.exe"], "tool-setup.exe"),
    # a release with no file of that card: the preferred one (R4.9.3), never the other .exe for being an .exe
    ("tool-1.0-portable.exe", ["tool-1.1-setup.exe", "tool-1.1-x64.msi"], "tool-1.1-x64.msi"),
    ("tool-1.0-setup.exe", ["tool-1.1-portable.exe", "tool-1.1-x64.msi"], "tool-1.1-portable.exe"),
    ("tool-1.0-setup.exe", ["tool-1.1-x64.msi", "tool-1.1-portable.exe", "tool-1.1-win64.zip"], "tool-1.1-win64.zip"),
    ("tool-1.0-x64.msi", ["tool-1.1-setup.exe"], "tool-1.1-setup.exe")])
def test_an_update_takes_the_later_releases_file_of_the_card_that_was_installed(picked, later, taken):
    kind = assets.kind_of(picked)
    assert assets.choose(A(*later), "windows", "x86_64", prefer=kind, picked=picked).asset.name == taken
    assert assets.choose(A(*reversed(later)), "windows", "x86_64", prefer=kind, picked=picked).asset.name == taken


def test_what_the_saved_answer_says_an_exe_is_goes_with_its_cards_file_alone():
    """R4.9.3 saves what an `.exe` is with the answer. It was read for whichever .exe was chosen:
    the portable file was run with the installer's arguments."""
    saved = {"kind": "exe", "exeKind": "inno", "file": "tool-1.0-setup.exe"}
    assert assets.exe_kind_saved(saved, "tool-1.0-setup.exe") == "inno"
    assert assets.exe_kind_saved(saved, "tool-1.1-setup.exe") == "inno"             # the next release's file of that card
    assert assets.exe_kind_saved(saved, "tool-1.1-portable.exe") == ""              # another card's file is looked at for itself
    assert assets.exe_kind_saved({**saved, "exeKind": "portable", "file": "tool-1.0-portable.exe"}, "tool-1.1-setup.exe") == ""
    assert assets.exe_kind_saved(saved, "tool-1.1-x64.msi") == ""
    assert assets.exe_kind_saved({"kind": "exe", "exeKind": "portable"}, "tool.exe") == "portable"      # an answer that names no file
    assert assets.exe_kind_saved({}, "tool.exe") == "" and assets.exe_kind_saved({"file": "tool.exe"}, "tool.exe") == ""
    assert assets.same_card("tool-1.0-setup.exe", "Tool-Installer-2.0-x64.exe") and assets.same_card("a-portable.exe", "b-standalone.exe")
    assert not assets.same_card("tool-setup.exe", "tool-portable.exe") and not assets.same_card("tool.exe", "tool.msi")
    assert assets.same_card("Tool-1.0-x86_64.AppImage", "tool-2.0.appimage") and not assets.same_card("readme.txt", "notes.txt")


def test_r4_9_says_that_a_picked_card_installs_its_own_file_and_what_an_update_takes():
    import reqdocs
    r4_files = reqdocs.section(4)
    r4 = " ".join(r4_files.split())
    assert "**Install** takes the file of the card that is chosen" in r4
    assert "a portable `.exe` and an installer `.exe` are two kinds" in r4
    assert "the file's name" in r4.split("R4.9.3.")[1].split("R4.9.4.")[0]


# ---------------------------------------------------------------- a close call is the user's (R4.2, R4.9.1 to R4.9.3; PR #781's review, P1-2, P2-2 and P2-3)
# The owner's decision of 2026-12-23 on the three: a name ranks a file and doesn't decide. No new
# rule reads a run-together word (DebugSymbols) or an archive's first word (symbols-win64.zip):
# R4.2 says what isn't read, and where files of one kind rank the same, each has a card and the
# plan asks, where the shorter name was the download and the other had no card at all.
# How it slipped past: every release in these tests had one file of a kind, or two that a rule
# tells apart, so nothing showed that between two it ranks the same the choice was made by the
# length of a name. The class: a call a rank can't make, made all the same. The first test holds
# every such pair to a card each; the class test above (the plan's files and the install's) takes
# a release with a close file beside every kind's through each card, each filter and the update.
CLOSE_CALLS = [
    # (the release's files, the platform, the family, the cards in order: (the file, whether it is close))
    (["MyApp-1.0-win-x64.zip", "MyApp-1.0-win-x64-DebugSymbols.zip", "MyApp-1.0-win-x64-setup.exe"], "windows", "",     # P1-2's word
     [("MyApp-1.0-win-x64.zip", True), ("MyApp-1.0-win-x64-DebugSymbols.zip", True), ("MyApp-1.0-win-x64-setup.exe", False)]),
    (["symbols-win64.zip", "tool-1.0-win64.zip"], "windows", "", [("symbols-win64.zip", True), ("tool-1.0-win64.zip", True)]),   # P2-2's
    (["checksums-1.0-windows.zip", "tool-1.0-windows.zip"], "windows", "", [("tool-1.0-windows.zip", True), ("checksums-1.0-windows.zip", True)]),
    # three real releases of the demo catalog: OBS Studio 32.2.2's and KeePassXC 2.7.12's
    (["OBS-Studio-32.2.2-Windows-x64.zip", "OBS-Studio-32.2.2-Windows-x64-PDBs.zip", "OBS-Studio-32.2.2-Windows-x64-Installer.exe"], "windows", "",
     [("OBS-Studio-32.2.2-Windows-x64.zip", True), ("OBS-Studio-32.2.2-Windows-x64-PDBs.zip", True),
      ("OBS-Studio-32.2.2-Windows-x64-Installer.exe", False)]),
    (["KeePassXC-2.7.12-Win64.zip", "KeePassXC-2.7.12-Win64-LegacyWindows.zip", "KeePassXC-2.7.12-Win64.msi",
      "KeePassXC-2.7.12-Win64-LegacyWindows.msi"], "windows", "",      # the two .msi too rank the same: not the first card's, so one card
     [("KeePassXC-2.7.12-Win64.zip", True), ("KeePassXC-2.7.12-Win64-LegacyWindows.zip", True), ("KeePassXC-2.7.12-Win64.msi", False)]),
    (["OBS-Studio-32.2.2-Ubuntu-24.04-x86_64.deb", "OBS-Studio-32.2.2-Ubuntu-26.04-x86_64.deb"], "linux", "debian",
     [("OBS-Studio-32.2.2-Ubuntu-24.04-x86_64.deb", True), ("OBS-Studio-32.2.2-Ubuntu-26.04-x86_64.deb", True)]),
    # a kind that isn't the first has its one card, as before: only the file an install takes unasked is a call to ask about
    (["tool-x86_64.AppImage", "tool-linux-x86_64-gnu.tar.gz", "tool-linux-x86_64-musl.tar.gz"], "linux", "",
     [("tool-x86_64.AppImage", False), ("tool-linux-x86_64-gnu.tar.gz", False)]),
    (["tool-linux-x86_64-gnu.tar.gz", "tool-linux-x86_64-musl.tar.gz"], "linux", "",                   # and with no AppImage, it is
     [("tool-linux-x86_64-gnu.tar.gz", True), ("tool-linux-x86_64-musl.tar.gz", True)]),
    (["a-x64.zip", "b-x64.zip", "c-x64.zip"], "windows", "", [("a-x64.zip", True), ("b-x64.zip", True), ("c-x64.zip", True)]),
    (["Tool-1.0-portable.exe", "Tool-1.0-standalone.exe", "Tool-Setup-1.0.exe"], "windows", "",          # R15.3's two kinds of .exe, each its own
     [("Tool-1.0-portable.exe", True), ("Tool-1.0-standalone.exe", True), ("Tool-Setup-1.0.exe", False)]),
    # no close call, where R4.2 ranks one file before the other: by its CPU's name, `universal`, or this platform's name
    (["Tool-x86_64.AppImage", "Tool-universal.AppImage", "Tool.AppImage"], "linux", "", [("Tool-x86_64.AppImage", False)]),
    (["syncthing-linux-amd64-v2.1.6.tar.gz", "syncthing-illumos-amd64-v2.1.6.tar.gz"], "linux", "", [("syncthing-linux-amd64-v2.1.6.tar.gz", False)]),
    (["tool-1.0-x64.zip", "tool-1.0.zip", "tool-1.0-x64-setup.exe", "tool-1.0-setup.exe"], "windows", "",
     [("tool-1.0-x64.zip", False), ("tool-1.0-x64-setup.exe", False)]),
    # nor between two kinds, which R4.2's order of preference ranks; a side file has no card, close or not
    (["Tool-1.0-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz", "Tool-1.0-x86_64-debug.AppImage", "Tool-1.0-x86_64.AppImage.zsync"], "linux", "",
     [("Tool-1.0-x86_64.AppImage", False), ("Tool-1.0-linux-x86_64.tar.gz", False)])]


@pytest.mark.parametrize("names,os_name,family,cards", CLOSE_CALLS, ids=[c[0][1] for c in CLOSE_CALLS])
def test_files_of_one_kind_that_rank_the_same_each_have_a_card_and_are_marked_close(tools, names, os_name, family, cards):
    tools("dpkg-deb", "apt-get")
    shown = lambda rel, **how: [(c.asset.name, c.close) for c in assets.candidates(rel, os_name, "x86_64", family, **how)]      # noqa: E731
    kinds = lambda got: list(dict.fromkeys(assets.order_key(assets.kind_of(n), n) for n, _ in got))                              # noqa: E731
    assert shown(A(*names)) == cards
    for order in (names[::-1], sorted(names), sorted(names, reverse=True)):         # the release's files in any order
        got = shown(A(*order))
        # names of one length that rank the same come in the release's own order; each kind's cards stay together
        assert sorted(got) == sorted(cards) and kinds(got) == kinds(cards), order
    rel = A(*names)
    assert assets.choose(rel, os_name, "x86_64", family).asset.name == cards[0][0]     # the catalog's file is the first card's
    for name, _ in cards:               # each card installs its own file (CR1 #792), a close one too
        assert assets.choose(rel, os_name, "x86_64", family, picked=name).asset.name == name
    # a filter of your own that leaves one of them made the call: one card, and nothing close about it
    for name, close in cards:
        if close:
            assert shown(rel, override="^" + re.escape(name) + "$") == [(name, False)]


def test_the_findings_side_files_are_cards_beside_the_apps_own_file_and_never_the_only_card():
    """P1-2 and P2-2 as the review ran them, on Windows. Beside an installer the archive was the
    first card and the plan asked already (two of R4.2.1's kinds): unchanged. Beside the app's own
    archive it was a coin toss on the names' lengths, with one card."""
    cards = lambda *names: [(c.asset.name, c.kind, c.close) for c in assets.candidates(A(*names), "windows", "x86_64")]      # noqa: E731
    assert cards("MyApp-1.0-win-x64-setup.exe", "MyApp-1.0-win-x64-DebugSymbols.zip") == [
        ("MyApp-1.0-win-x64-DebugSymbols.zip", "zip", False), ("MyApp-1.0-win-x64-setup.exe", "exe", False)]
    for side, own in (("symbols-win64.zip", "tool-1.0-win64.zip"), ("debug-x64.zip", "tool-1.0-x64.zip"),         # P2-2's
                      ("dbgsym-win64.zip", "tool-1.0-win64.zip"), ("sha256sums-x64.zip", "tool-1.0-x64.zip")):
        assert cards(side, "tool-1.0-x64-setup.exe") == [(side, "zip", False), ("tool-1.0-x64-setup.exe", "exe", False)], side
        both = sorted([(side, "zip", True), (own, "zip", True)], key=lambda c: len(c[0]))               # the shorter name first, as it ranked
        assert cards(side, own) == cards(own, side) == both, side
    for side in ("MyApp-1.0-win-x64-DebugSymbols.zip", "MyApp-1.0-win-x64-debugsymbols.zip", "MyApp-1.0-win-x64-withdebug.zip"):
        assert cards(side, "MyApp-1.0-win-x64.zip") == [("MyApp-1.0-win-x64.zip", "zip", True), (side, "zip", True)], side


@pytest.mark.parametrize("picked,later,taken", [
    # the answer picked one of two files that rank the same: the update takes the later release's file most like it
    ("KeePassXC-2.7.12-Win64-LegacyWindows.zip", ["KeePassXC-2.8.0-Win64.zip", "KeePassXC-2.8.0-Win64-LegacyWindows.zip",
                                                  "KeePassXC-2.8.0-Win64.msi", "KeePassXC-2.8.0-Win64-LegacyWindows.msi"],
     "KeePassXC-2.8.0-Win64-LegacyWindows.zip"),
    ("KeePassXC-2.7.12-Win64.zip", ["KeePassXC-2.8.0-Win64.zip", "KeePassXC-2.8.0-Win64-LegacyWindows.zip",
                                    "KeePassXC-2.8.0-Win64-LegacyWindows.msi", "KeePassXC-2.8.0-Win64.msi"], "KeePassXC-2.8.0-Win64.zip"),
    ("KeePassXC-2.7.12-Win64-LegacyWindows.msi", ["KeePassXC-2.8.0-Win64.zip", "KeePassXC-2.8.0-Win64-LegacyWindows.zip",
                                                  "KeePassXC-2.8.0-Win64.msi", "KeePassXC-2.8.0-Win64-LegacyWindows.msi"],
     "KeePassXC-2.8.0-Win64-LegacyWindows.msi"),
    ("OBS-Studio-32.2.2-Windows-x64-PDBs.zip", ["OBS-Studio-33.0.0-Windows-x64.zip", "OBS-Studio-33.0.0-Windows-x64-PDBs.zip"],
     "OBS-Studio-33.0.0-Windows-x64-PDBs.zip"),
    ("tool-1.0-win64.zip", ["symbols-win64.zip", "tool-1.1-win64.zip"], "tool-1.1-win64.zip"),            # never the shorter name for being shorter
    ("b-x64.zip", ["a-x64.zip", "b-x64.zip", "c-x64.zip"], "b-x64.zip"),                                  # the file of that name, as before
    # the word that tells the files apart, wherever it stands: before a part that changes too, in the middle, before the version
    ("Tool-1.0-legacy-build5-win64.zip", ["Tool-1.1-modern-build6-win64.zip", "Tool-1.1-legacy-build6-win64.zip"], "Tool-1.1-legacy-build6-win64.zip"),
    ("Tool-1.0-cuda-0a1b2c3-win64.zip", ["Tool-1.1-cpu-4d5e6f7-win64.zip", "Tool-1.1-cuda-4d5e6f7-win64.zip"], "Tool-1.1-cuda-4d5e6f7-win64.zip"),
    ("Tool-1.0-win64.zip", ["Tool-1.1-win64.zip", "Tool-1.1-legacy-win64.zip"], "Tool-1.1-win64.zip"),
    ("Tool-1.0-legacy-win64.zip", ["Tool-1.1-win64.zip", "Tool-1.1-legacy-win64.zip"], "Tool-1.1-legacy-win64.zip"),
    ("Tool-win64-legacy-1.0.zip", ["Tool-win64-1.1.zip", "Tool-win64-legacy-1.1.zip"], "Tool-win64-legacy-1.1.zip"),
    ("tool_1.0_win64_legacy.zip", ["Tool-1.1-win64-full.zip", "Tool-1.1-win64-legacy.zip"], "Tool-1.1-win64-legacy.zip"),     # whatever the marks and the case
    # a number that tells them apart counts where it stands, and a version's numbers count nowhere else
    ("tool-1.0-py3.10-win64.zip", ["tool-1.10-py3.11-win64.zip", "tool-1.10-py3.10-win64.zip"], "tool-1.10-py3.10-win64.zip"),
    ("Tool-26.1-win64-qt-24.04.zip", ["Tool-24.2-win64-qt-26.04.zip", "Tool-24.2-win64-qt-24.04.zip"], "Tool-24.2-win64-qt-24.04.zip"),
    ("Tool-1.0-win64-qt5.zip", ["Tool-5.0-win64-qt6.zip", "Tool-5.0-win64-qt5.zip"], "Tool-5.0-win64-qt5.zip"),
    ("Tool-25.32-win64.zip", ["Tool-26.04-13.6-win64.zip", "Tool-13.6-win64.zip"], "Tool-13.6-win64.zip"),      # a longer name is less like it for its length
    # a later release with one file of that kind, or one R4.2 ranks first: that one, as before
    ("KeePassXC-2.7.12-Win64-LegacyWindows.zip", ["KeePassXC-2.8.0-Win64.zip", "KeePassXC-2.8.0-Win64.msi"], "KeePassXC-2.8.0-Win64.zip"),
    ("tool-1.0-legacy.zip", ["tool-1.1-x64.zip", "tool-1.1-legacy.zip"], "tool-1.1-x64.zip"),
    # and with none of that kind, the preferred one (R4.9.3), which may be a close call that was never the user's: the first by rank
    ("tool-1.0-x64.msi", ["tool-1.1-x64.zip", "tool-1.1-x64-PDBs.zip"], "tool-1.1-x64.zip")])
def test_an_update_takes_of_the_files_that_rank_the_same_the_one_most_like_the_file_that_was_picked(picked, later, taken):
    kind = assets.kind_of(picked)
    for order in (later, later[::-1]):
        assert assets.choose(A(*order), "windows", "x86_64", prefer=kind, picked=picked).asset.name == taken


def test_an_ubuntu_releases_package_is_kept_at_each_update(tools):
    tools("dpkg-deb", "apt-get")
    debs = lambda version: [f"OBS-Studio-{version}-Ubuntu-24.04-x86_64.deb", f"OBS-Studio-{version}-Ubuntu-26.04-x86_64.deb"]      # noqa: E731
    for mine in (0, 1):
        file = debs("32.2.2")[mine]
        for version in ("32.2.3", "32.3.0", "33.0.0", "40.24.04"):          # each update saves its own file's name (R4.9.3)
            for order in (debs(version), debs(version)[::-1]):
                assert assets.choose(A(*order), "linux", "x86_64", "debian", prefer="deb", picked=file).asset.name == debs(version)[mine]
            file = debs(version)[mine]


def test_r4_2_says_what_a_name_holds_that_isnt_read_and_r4_9_that_a_close_call_is_asked():
    import reqdocs
    r42, r491, r492, r493 = (" ".join(reqdocs.item(i).split()) for i in ("R4.2", "R4.9.1", "R4.9.2", "R4.9.3"))
    said = r42[r42.index("Two things a name can hold are not read."):r42.index("Format order on Linux:")]
    ticked = re.findall(r"`([^`]+)`", said)
    # a word that runs into another marks no side file: its examples are downloads, as R4.2's own words have it
    assert "A side file's word that runs into another word" in said and "marks no side file" in said
    for name in ("name-1.0-DebugSymbols.zip", "name-debugsymbols.zip", "name-withdebug.AppImage"):
        assert name in ticked and not assets.SKIP.search(name)
        os_name = "linux" if name.endswith(".AppImage") else "windows"
        assert assets.choose(A(name), os_name, "x86_64").asset.name == name
    # the first word is the app's own: an archive that goes on past a version is a download, one that doesn't is a side file
    assert "the first word of a name is the app's own" in said
    for name in ("symbols-win64.zip", "checksums-1.0-windows.zip"):
        assert name in ticked and assets.choose(A(name), "windows", "x86_64").asset.name == name
    assert "Checksum-1.6.zip" in ticked and "has no download" in said
    assert assets.choose(A("Checksum-1.6.zip"), "windows", "x86_64").reason == "no download for Windows x86_64"
    assert "A file's name ranks it and doesn't settle what it is" in said and "the install dialog asks (R4.9.1)" in said
    # when it asks, with its two examples
    assert "or the call between its files is close" in r491 and "AppKata picks none of them by itself" in r491
    for pair, os_name, family in ((["Tool-1.0-win64.zip", "Tool-1.0-win64-PDBs.zip"], "windows", ""),
                                  (["tool_1.0-ubuntu24.04_amd64.deb", "tool_1.0-ubuntu26.04_amd64.deb"], "linux", "debian")):
        assert [c.close for c in assets.candidates(A(*pair), os_name, "x86_64", family)] == [True, True]
    assert "`Tool-1.0-win64.zip` and `Tool-1.0-win64-PDBs.zip`" in r491 and "a `.deb` for each of two Ubuntu releases" in r491
    # the cards, and what an update takes
    assert "each file that ranks the same as the first card's has a card of its own, right after it, and none of those cards is Recommended" in r492
    assert "the one of them whose name is most like the saved file's" in r493
    # how "most like" is judged: the words, numbers apart, then the names' ends (PR #815's review, P2-1)
    assert ("first by the words the two names share, whatever their case and numbers apart" in r493
            and "by how much of the two names is the same from the start and from the end" in r493)
    assert assets.choose(A("Tool-1.1-win64.zip", "Tool-1.1-win64-PDBs.zip"), "windows", "x86_64", picked="Tool-1.0-win64-PDBs.zip").asset.name \
        == "Tool-1.1-win64-PDBs.zip"                    # R4.9.3's own example
    # a tarball that names no platform is the source code (the rule was in the code alone)
    assert "A tarball is a download only when its name gives Linux, this computer's architecture or `universal`" in r42
    assert "`name-1.2.tar.xz`" in r42 and assets.choose(A("name-1.2.tar.xz"), "linux", "x86_64").asset is None
    for name in ("name-1.2-linux.tar.xz", "name-1.2-x86_64.tar.xz", "name-1.2-universal.tar.xz"):
        assert assets.choose(A(name), "linux", "x86_64").asset.name == name


# ---------------------------------------------------------------- download filters run on RE2 (R2.6.4, R10.3.1; CR1 #249)
# How it slipped past: every test of a filter asked what it matches, none what it costs, and a
# Trust's filter was checked as a setting (does it compile?) where it is a program from outside
# that AppKata runs for every follower, on Python's `re`, which backtracks and can't be stopped.
# The class: a pattern from outside run on a backtracking engine. The tests below hold the filter
# to RE2, and test_no_pattern_from_outside_runs_on_pythons_re holds every other pattern to the code's own.
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NESTED = [r"^(.|.|.)+!$", r"^(?:[\w.-]+)+!$"]         # the finding's two: 3^n and 2^n steps on `re`
NOT_RE2 = [(r"(\w+)-\1\.AppImage$", r"invalid escape sequence: \1"),            # a back-reference
           (r"^(?!.*arm64).*\.AppImage$", "invalid perl operator: (?!"),        # lookarounds
           (r"(?<=linux-)x86_64", "invalid perl operator: (?<="),
           ("(", "missing ): (")]


@pytest.mark.parametrize("pattern", NESTED)
def test_a_filter_with_nested_repetition_is_kept_and_ends_at_once_on_a_255_character_name(pattern):
    sec = f"## Zettlr::Settings\n\n- Download filter: `{pattern}`\n"
    assert trustfile.parse_section("Zettlr", sec) == ({"text": "", "opts": {"assetFilter": pattern}, "verdict": {}, "versions": []}, [])
    # In a process of its own, with a time limit: on `re` this search takes more steps than there is
    # time for, holds the GIL and answers to nothing, so a test in this process would never end.
    name = "Zettlr-3.5.1-x86_64.AppImage".ljust(255, "a")
    code = ("import sys\nfrom appkata_core import assets\nfrom appkata_core.forges import Asset\n"
            "print(assets.choose([Asset(sys.argv[2], '')], 'linux', 'x86_64', override=sys.argv[1]).reason)")
    path = os.pathsep.join(p for p in (os.path.join(ROOT, "src"), os.environ.get("PYTHONPATH", "")) if p)
    ran = subprocess.run([sys.executable, "-c", code, pattern, name], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "PYTHONPATH": path})
    assert (ran.returncode, ran.stdout.strip()) == (0, "the download filter matches nothing"), ran.stderr


def test_the_largest_filter_re2_takes_still_ends_at_once():
    # what one filter may use is bounded (assets.FILTER_MEMORY): the search of a name takes time in
    # proportion to the name times the pattern's size, and the size has a ceiling
    unit = "[ab]*a[ab]{999}"                       # each needs 2^999 states of a DFA: RE2's slow way
    name = ("ab" * 128)[:255]
    import time
    taken = None
    for n in (1, 2, 4, 8, 16, 32, 64):
        pattern = "|".join(f"{unit}c{i}" for i in range(n))
        try:
            matches = assets.name_filter(pattern)
        except assets.FilterError as e:
            assert str(e) == "pattern too large - compile failed"
            break
        start = time.perf_counter()
        assert matches(name) is False
        taken = time.perf_counter() - start
    else:
        pytest.fail("no pattern was too large: is FILTER_MEMORY still RE2's max_mem?")
    assert taken is not None and taken < 2, taken       # about 1 ms, measured; 2 s is a machine under load


# How it slipped past: the test above gives RE2 its largest pattern with no group in it, and what a
# search costs was measured on such patterns alone; the binding's search asks RE2 for every group's
# span, which is work a pattern without a group doesn't have. The class: what the engine is asked
# for beyond the yes or no AppKata uses. A filter that is all groups, as many as the memory takes,
# and at RE2's own 8 MiB, which takes more of them (PR #781's review, P1-1).
@pytest.mark.parametrize("memory", [None, 8 << 20], ids=["a filter's memory", "RE2's own 8 MiB"])
def test_a_filter_of_capture_groups_ends_at_once_however_many_it_has(memory, monkeypatch):
    import time
    if memory:
        monkeypatch.setattr(assets, "FILTER_MEMORY", memory)
    # a filter's length is out of the way here: it bounds the groups to about 50 now, and what is
    # held is that a search costs the same however many there are, whatever length a filter may have
    monkeypatch.setattr(assets, "FILTER_LENGTH", 1 << 20)
    name = ("ab" * 128)[:255]
    tried = 0
    for n in (500, 2000, 8000, 32000):
        pattern = "|".join(f"(x{i})" for i in range(n))
        try:
            matches = assets.name_filter(pattern)
        except assets.FilterError as e:
            assert str(e) == "pattern too large - compile failed"
            break
        start = time.perf_counter()
        assert matches(name) is False and matches(name[:200] + f"-X{n - 1}.zip") is True
        taken = time.perf_counter() - start
        assert taken < 0.5, (n, taken)      # under a millisecond, measured; 6.6 s at 8000 groups before
        tried = n
    assert tried >= 2000, tried


# ---------------------------------------------------------------- what compiling a filter costs (R2.6.4, R10.3.1; PR #781's review, B1-1)
# How it slipped past: R2.6.4 promised the search and the tests timed the search. Compiling was
# taken as free, as it nearly is on `re`; RE2 builds a pattern until its memory is used up before it
# calls one too large, and nothing counted how often AppKata asks it to. The class: work a file
# from outside has AppKata do for each of its lines, at a cost the line's length doesn't show.
# `compiles` is the count: every pattern RE2 is given, by whatever road (a file's parse, the check
# that keeps a filter, the choice of an app's file, the catalog's build).
@pytest.fixture
def compiles(monkeypatch):
    import re2
    given, real = [], re2.compile
    monkeypatch.setattr(re2, "compile", lambda pattern, options=None: (given.append(pattern), real(pattern, options))[1])
    return given


@pytest.fixture
def fresh():
    """A text no other filter of this process has, so what is counted is this test's own."""
    import uuid
    return "t" + uuid.uuid4().hex[:12]


TABLE = trustfile.HEADER + "\n"


def _trust_file(filters, option="Download filter"):
    """A Trust's file with one app for each filter, the filter in that app's Settings."""
    rows = "".join(f"| App{i} | https://github.com/o/r{i} | | 3 | 3 |\n" for i in range(len(filters)))
    return TABLE + rows + "".join(f"\n# App{i}\n\n## App{i}::Settings\n\n- {option}: `{f}`\n" for i, f in enumerate(filters))


def test_a_filter_is_compiled_once_in_a_process_valid_or_not(compiles, fresh):
    from appkata_core import catalog
    # one that isn't valid: checked, and named in its warning, at each of its lines, and parsed again
    bad = fresh + "(?=x)"
    sec = f"## Zettlr::Settings\n\n- Download filter: `{bad}`\n- Download filter (linux): `{bad}`\n- Download filter (windows): `{bad}`\n"
    for _ in range(2):
        assert len(trustfile.parse_section("Zettlr", sec)[1]) == 3
        assert assets.filter_fault(bad) == "invalid perl operator: (?="
    assert compiles == [bad]
    # a valid one: checked where it is kept, then run for the app's file each time the catalog is built
    rel = A("Tool-1.0-linux-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz")
    good = fresh + r"|\.tar\.gz$"
    del compiles[:]
    for _ in range(3):
        assert assets.filter_fault(good) == "" and assets.choose(rel, "linux", "x86_64", override=good).asset is rel[1]
    assert compiles == [good]
    # and more of them than RE2's binding keeps (128, and no refusal): every app's, as a reload asks
    many = [f"{fresh}{i}|AppImage" for i in range(300)] + [f"{fresh}{i}(?!x)" for i in range(300)]
    del compiles[:]
    for _ in range(2):
        for pattern in many:
            got = catalog.choose_with({"assetFilter": pattern, "by": {"assetFilter": "foss-picks"}}, rel, "linux", "x86_64", "")
            assert got.asset is rel[0]
    assert compiles == many
    # a stored value that is no text is refused as it was, and never kept
    for stored in (5, ["x"], {"x": 1}, None):
        with pytest.raises(assets.FilterError, match="not text"):
            assets.name_filter(stored)


# ---------------------------------------------------------------- what reading one filter costs (R2.6.4, R10.3.1, R11.2; PR #781's review, B2-2)
# How it slipped past: round 1's finding came by a Trust's file, and its bound, the file's room,
# was put on that road. A filter comes in by four more (an import's file, the Source settings
# dialog, Add source, and the database as it is), each to the one place that reads it, and what
# RE2 uses to read a filter goes by the filter's text, not by the memory it may keep. The class: a
# bound on one road to a place of work, where the place itself has none. So the bound is in the
# place (assets.name_filter), and the tests take each road to it.
def _read_as_valid(pattern, tmp_path):
    """Whether each road a filter comes in by takes this one as valid: the check, the choice of a
    file, a Trust's file, an import's Source settings. One answer, or the test fails."""
    from appkata_core import catalog, transfer
    rel = A("Tool-1.0-linux-x86_64.AppImage")
    answers = {
        "the check": assets.filter_fault(pattern) == "",
        "a file's choice": assets.choose(rel, "linux", "x86_64", override=pattern).reason != "the download filter isn't valid RE2 syntax",
        "the catalog's choice": catalog.choose_with({"assetFilter": pattern, "sourceFilter": pattern}, rel, "linux", "x86_64", "").reason
        != "the download filter isn't valid RE2 syntax",
        "a Trust's file": trustfile.parse_section("Zettlr", f"## Zettlr::Settings\n\n- Download filter: `{pattern}`\n")[0]["opts"] == {"assetFilter": pattern},
        "an import": transfer._valid_filters({"asset_filters": {"linux-x86_64": pattern}, "asset_filter": pattern}, "https://github.com/o/r", [])
        == {"asset_filters": {"linux-x86_64": pattern}, "asset_filter": pattern},
    }
    assert len(set(answers.values())) == 1, answers
    return answers["the check"]


def _kept_but_not_read(pattern):
    """Whether each road a filter comes in by takes this one as a filter RE2 had no memory to read
    (R2.6.4): it chooses no file, the reason is the memory and says the restart, and what was
    given it to keep keeps it as written. One answer, or the test fails."""
    from appkata_core import catalog, transfer
    rel, why, problems = A("Tool-1.0-linux-x86_64.AppImage"), assets.NO_MEMORY, []
    section, warns = trustfile.parse_section("Zettlr", f"## Zettlr::Settings\n\n- Download filter: `{pattern}`\n")
    settings = {"asset_filters": {"linux-x86_64": pattern}, "asset_filter": pattern}
    yours = catalog.choose_with({"assetFilter": pattern, "sourceFilter": pattern}, rel, "linux", "x86_64", "")
    answers = {
        "the check": assets.filter_fault(pattern) == why,
        "a file's choice": assets.choose(rel, "linux", "x86_64", override=pattern).reason == assets.NOT_READ,
        "the catalog's choice": (yours.asset, yours.reason) == (None, assets.NOT_READ),
        "a Trust's file": section["opts"] == {"assetFilter": pattern}
        and warns == [f"Zettlr::Settings: the Download filter “{pattern}” wasn't read ({why}); it's kept, and not used until then."],
        "an import": transfer._valid_filters(settings, "https://github.com/o/r", problems) == settings
        and problems == [f"https://github.com/o/r: the download filter{on} “{pattern}” wasn't read ({why}); it's kept as written"
                         for on in (" (linux-x86_64)", "")],
    }
    assert len(set(answers.values())) == 1, answers
    return answers["the check"]


def test_a_filter_longer_than_256_characters_is_not_valid_by_any_road_and_is_never_given_to_re2(compiles, fresh, tmp_path):
    from appkata_core import transfer
    assert assets.FILTER_LENGTH == 256
    why = "must be 256 characters or less"
    longest = (fresh + r"-linux-x86_64\.AppImage$|").ljust(256, "x")
    assert len(longest) == 256 and _read_as_valid(longest, tmp_path) and compiles == [longest]
    assert not _read_as_valid(longest + "x", tmp_path) and assets.filter_fault(longest + "x") == why and compiles == [longest]
    with pytest.raises(assets.FilterError, match=re.escape(why)):
        assets.name_filter(longest + "x")
    # the finding's filters, all `\PL`: 128 KiB took 6.5 s and 1.4 GB to be called too large, and 1 MiB is past this test's memory.
    # What took the time and the memory was RE2's reading of the text, so what is held is that RE2 is given none
    # of it (`compiles`), and that nothing else is done with it either: the check of a text of a megabyte runs
    # no more lines of Python than the check of one a character too long, counted (the walk thru's item 20: this
    # was "under a second", for 10 ms of work, a guess at a machine's load). 11 lines each, measured; the first
    # check a process makes runs a line more, so the one compared with is made twice.
    del compiles[:]
    for _ in range(2):
        (a_character_too_long,), fault = _steps(lambda: assets.filter_fault(longest + "x"), 1000)
    assert fault == why and a_character_too_long < 50
    for size in (8, 32, 64, 128, 1024):
        heavy = (r"\PL" * (size * 342))[:size * 1024 - 1] + fresh
        (steps,), fault = _steps(lambda: assets.filter_fault(heavy), 1000)
        assert steps <= a_character_too_long + SLACK and fault == why, (size, steps, a_character_too_long)
        assert not _read_as_valid(heavy, tmp_path)
    assert compiles == []
    # and nothing is kept of a text that long
    assert not [key for key in list(assets._asked.now) + list(assets._asked.before) if fresh in key[1] and len(key[1]) > assets.FILTER_LENGTH]
    # an import's file: 20 Sources with a filter of 15 KB each stopped every other thread for 12.6 s, in RE2's
    # reading of each. None is given to it, and each Source's check runs no more lines of Python than the check
    # of a filter a character too long does (the first two, of which the second is the one compared with)
    problems, kept, taken = [], [], []
    for i, heavy in enumerate([longest + "x"] * 2 + [(r"\PL" * 5000) + f"{fresh}{i}" for i in range(20)], -2):
        (steps,), settings = _steps(lambda: transfer._valid_filters(
            {"forge": "github", "asset_filters": {"linux-x86_64": heavy, "windows-x86_64": longest}}, f"https://github.com/o/r{i}", problems if i >= 0 else []), 5000)
        taken.append(steps)
        kept += [settings] if i >= 0 else []
    assert max(taken[2:]) <= taken[1] + SLACK and taken[1] < 200 and compiles == [], taken
    assert kept == [{"forge": "github", "asset_filters": {"windows-x86_64": longest}}] * 20
    assert problems == [f"https://github.com/o/r{i}: the download filter (linux-x86_64) “" + r"\PL" * 26 + r"\P" + f"…” isn't valid RE2 syntax ({why}); it's left out"
                        for i in range(20)]
    # a Trust's file: each such line is said, with why, and takes none of the room its other filters have
    lines = "".join(f"- Download filter: `{'x' * 300}{i}`\n" for i in range(100)) + f"- Download filter (linux): `{longest}`\n"
    parsed, warns = trustfile.parse_section("Zettlr", f"## Zettlr::Settings\n\n{lines}")
    assert parsed["opts"] == {"platforms": {"LINUX": {"assetFilter": longest}}}
    assert warns == ["Zettlr::Settings: the Download filter “" + "x" * 80 + f"…” isn't valid RE2 syntax ({why}); it's ignored."] * 100
    with open(os.path.join(ROOT, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split()).split("R2.6.4.")[1].split("R2.6.5.")[0]
    assert "one longer than 256 characters" in said
    with open(os.path.join(ROOT, "docs", "requirements", "R10-trust-and-the-appkata-md-file", "R10.3-review-sections.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split()).split("R10.3.1.")[1].split("R10.3.2.")[0]
    assert "one longer than a filter may be" in said and "takes none of them" in said


# How it slipped past (PR #781's review, B3-4): B2-2's fix took a `MemoryError` for a state of the
# computer that passes, so it kept nothing and read the filter again at the next ask, and its test
# asked that it be so; what RE2 itself does after a failed reading was never run, under a limit on
# memory or otherwise: about the 30th in a process ends the process. The class: a failure of a
# library taken as one that can be tried again at no cost, at a place that is asked for every app
# of every build. The stand-in counts what RE2 is given: one try for a filter, by whatever road
# and however often, with the cache of compiled filters or without it.
#
# What that fix left (PR #815's review, P2-3, B2-3 joined): the kept answer was said and acted on
# as every other reason a filter isn't valid is, "not valid RE2 syntax", by every road that keeps
# a filter, though it is the computer's state and ends at a restart that nothing named. How it
# slipped past: B3-4's tests asked each road for "not valid", which is what the roads did; none
# asked what becomes of a filter that is valid and wasn't read. The class: one answer for "this
# is wrong" and "this couldn't be looked at", where what follows from the two differs. So each
# road is asked for both (_read_as_valid, _kept_but_not_read): not read is said as memory and a
# restart, chooses no file, and loses no filter.
def test_a_filter_re2_has_no_memory_to_read_is_not_valid_until_appkata_starts_again_and_is_tried_once(monkeypatch, fresh, tmp_path):
    import functools
    import re2
    from appkata_core import catalog
    why, real, tried = assets.NO_MEMORY, re2.compile, []
    # ("restart AppKata", which R2.6.4 means and R5.5.2 keeps where no Restart button is: "restart" alone, of
    # memory, reads as the computer; #1025's review, P1-4)
    assert why == "not enough memory to read it (restart AppKata to have it read)"
    import reqdocs
    assert f'("{why}"' in " ".join(reqdocs.item("R2.6.4").split())
    assert assets.NOT_READ == "the download filter wasn't read: " + why and "RE2 syntax" not in assets.NOT_READ

    def no_memory(pattern, options=None):
        tried.append(pattern)
        raise MemoryError()

    def a_process_that_kept_nothing():
        monkeypatch.setattr(assets, "_asked", assets._Asked())
        monkeypatch.setattr(assets, "_compiled", functools.lru_cache(maxsize=assets.FILTERS_KEPT)(assets._compiled.__wrapped__))

    def builds(pattern):
        """Three builds of a catalog with 40 apps that have this filter: the file each app is left with."""
        rel, chosen = A("Tool-1.0-linux-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz"), set()
        for _ in range(3):
            with assets.catalog_build():
                chosen |= {catalog.choose_with({"assetFilter": pattern, "by": {"assetFilter": "foss-picks"}}, rel, "linux", "x86_64", "").asset.name
                           for _ in range(40)}
        return chosen

    pattern, ours = fresh + r"|x86_64\.tar\.gz$", {"Tool-1.0-linux-x86_64.AppImage"}       # a Trust's filter that isn't valid chooses nothing: AppKata's own choice
    monkeypatch.setattr(re2, "compile", no_memory)
    # every road a filter comes in by, the check twice, and three builds for 40 apps: not valid, and RE2 was given it once
    assert assets.filter_fault(pattern) == why and _kept_but_not_read(pattern) and assets.filter_fault(pattern) == why
    with pytest.raises(assets.FilterError, match=re.escape(why)):
        assets.name_filter(pattern)
    assert builds(pattern) == ours and tried == [pattern]
    # with memory again it is still not valid, and RE2 is not given it: that is kept while AppKata runs
    monkeypatch.setattr(re2, "compile", real)
    assert assets.filter_fault(pattern) == why and _kept_but_not_read(pattern) and builds(pattern) == ours
    assert tried == [pattern]
    # AppKata started again has kept nothing, and the filter is the valid one it is
    a_process_that_kept_nothing()
    assert _read_as_valid(pattern, tmp_path) and builds(pattern) == {"Tool-1.0-linux-x86_64.tar.gz"}
    # A filter that was read, and that the cache of compiled filters has let go: a search has RE2
    # read it again, and with no memory for that the filter isn't valid from then on, for whoever
    # asks. One try again.
    matches = assets.name_filter(pattern)
    assert matches("Tool-1.0-x86_64.tar.gz") is True
    monkeypatch.setattr(assets, "_compiled", functools.lru_cache(maxsize=assets.FILTERS_KEPT)(assets._compiled.__wrapped__))
    monkeypatch.setattr(re2, "compile", no_memory)
    del tried[:]
    with pytest.raises(assets.FilterError, match=re.escape(why)):
        matches("Another-1.0-x86_64.tar.gz")
    assert assets.choose(A("Other-1.0-x86_64.AppImage"), "linux", "x86_64", override=pattern).reason == assets.NOT_READ
    assert assets.filter_fault(pattern) == why and builds(pattern) == ours
    monkeypatch.setattr(re2, "compile", real)
    with pytest.raises(assets.FilterError, match=re.escape(why)):
        matches("Another-1.0-x86_64.tar.gz")
    assert assets.filter_fault(pattern) == why and tried == [pattern]
    # And where the cache of compiled filters keeps nothing, as it has none of a catalog with more
    # filters than it has places: the answer is one of those every build finds from the build before.
    other = fresh + r"-other|x86_64\.tar\.gz$"
    monkeypatch.setattr(assets, "_compiled", functools.lru_cache(maxsize=0)(assets._compiled.__wrapped__))
    monkeypatch.setattr(re2, "compile", no_memory)
    assert builds(other) == ours
    monkeypatch.setattr(re2, "compile", real)
    assert builds(other) == ours and tried == [pattern, other]
    with open(os.path.join(ROOT, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split()).split("R2.6.4.")[1].split("R2.6.5.")[0]
    assert "A filter RE2 had no memory to read isn't valid either, until AppKata is started again" in said
    assert "doesn't have RE2 read it a second time" in said
    # what is said of it and what becomes of it (P2-3)
    import reqdocs
    assert f'"{why}"' in said and "and loses no filter for it" in said
    assert "an import keeps one as written (R11.2), and so does a Trust's file (R10.3.1)" in said
    assert "an app with such a filter of your own has no download, and one with a Trust's has AppKata's choice" in said
    r267, r112, r1031 = (" ".join(reqdocs.item(i).split()) for i in ("R2.6.7", "R11.2", "R10.3.1"))
    assert "shows \"Not read\" with that reason, and disables **Save** only when it isn't the filter the Source already has" in r267
    assert "One AppKata had no memory to read is kept as written (R2.6.4), and the App log says that too" in r112
    assert "One AppKata had no memory to read (R2.6.4) is kept, with a parse warning that says so" in r1031


# ---------------------------------------------------------------- what a catalog build asks of the filters (R2.6.4; PR #781's review, P2-1 and B2-1)
# How it slipped past: round 1 counted compiles over two rounds of 600 filters, which a cache of
# 4096 holds, and took "kept" for "once in a process"; and it timed a search, never a build. The
# class: work the catalog's build does again for every app at every build, bounded only by a cache
# of a set size (the compiles) or by nothing (the searches). `asked` is the count of both: every
# pattern RE2 compiles and every name it searches, by whatever road.
@pytest.fixture
def asked(monkeypatch):
    import re2
    compiled, searched, real = [], [], re2.compile

    class Counted:
        def __init__(self, pattern, rx):
            self.pattern, self.rx = pattern, rx

        def search(self, name):
            searched.append((self.pattern, name.decode()))
            return self.rx.search(name)

    monkeypatch.setattr(re2, "compile", lambda pattern, options=None: (compiled.append(pattern), Counted(pattern, real(pattern, options)))[1])
    return compiled, searched


def _catalog(tmp_path, filters, files=("{app}-1.0-linux-x86_64.AppImage", "{app}-1.0-linux-x86_64.tar.gz", "{app}_1.0_amd64.deb")):
    """A database with one Trust that lists an app for each filter, the filter in the app's
    Settings, and a release of these files for each app; `release(db, i, version)` gives app i another."""
    import json
    from appkata_core import sync
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    tid = db.x("INSERT INTO trusts(url, name, path, enabled, added_at, verified_commit) VALUES(?,?,?,?,?,?)",
               ("https://github.com/x/t", "T", "AppKata.md", 1, now(), "c")).lastrowid
    tf = trustfile.parse(_trust_file(filters))
    assert tf.warnings == []
    sync._store_reviews(db, tid, tf)

    def release(db, i, version="1.0"):
        named = [f.format(app=f"App{i}").replace("1.0", version) for f in files]
        rel = [{"version": version, "date": "2026-01-01", "assets": [{"name": n, "url": "https://x/" + n, "size": 1, "digest": ""} for n in named]}]
        db.x("INSERT OR REPLACE INTO apps(url, name, releases) VALUES(?,?,?)", (f"https://github.com/o/r{i}", f"App{i}", json.dumps(rel)))
        return named
    names = [release(db, i) for i in range(len(filters))]
    return db, names, release


def _chosen(apps):
    """Each app's chosen file, by the app's number."""
    return [name for _, name in sorted((int(a["name"][3:]), a["asset"]["name"]) for a in apps)]


def test_a_catalog_build_compiles_each_filter_once_whatever_the_cache_keeps_and_none_at_the_next(asked, fresh, tmp_path, monkeypatch):
    import functools
    from appkata_core import catalog
    compiled, searched = asked
    # a cache that keeps nothing stands for one with fewer places than the catalog has filters
    # (assets.FILTERS_KEPT), which has none of them when they come round; 40 filters, each for three apps
    monkeypatch.setattr(assets, "_compiled", functools.lru_cache(maxsize=0)(assets._compiled.__wrapped__))
    filters = [f"{fresh}{i}|AppImage" for i in range(40)]
    db, names, release = _catalog(tmp_path, filters * 3)
    del compiled[:], searched[:]
    assert _chosen(catalog.build(db, "linux", "x86_64")) == [n[0] for n in names]
    assert sorted(compiled) == sorted(filters)                      # once each: 120 apps, 40 filters
    assert len(searched) == 360 and len(set(searched)) == 360       # every app's three files, once
    # the next build, and the one after it, ask RE2 nothing: no filter and no name is new
    del compiled[:], searched[:]
    for _ in range(2):
        assert _chosen(catalog.build(db, "linux", "x86_64")) == [n[0] for n in names]
    assert (compiled, searched) == ([], [])
    # a release that came in is asked about, and nothing else
    new = release(db, 7, "1.1")
    assert _chosen(catalog.build(db, "linux", "x86_64"))[7] == new[0]
    assert compiled == [filters[7]] and searched == [(filters[7], n) for n in new]
    # what no build has asked for two builds is dropped: the room is the catalog's size, not a count
    db.x("DELETE FROM reviews")
    catalog.build(db, "linux", "x86_64")
    catalog.build(db, "linux", "x86_64")
    assert assets._asked.now == {} and assets._asked.before == {} and assets._asked.built is None


def test_a_filter_re2_runs_in_its_slow_way_costs_a_trusts_apps_once_and_not_at_every_build(asked, fresh, tmp_path):
    from appkata_core import catalog
    compiled, searched = asked
    # the finding's filter, valid and 18 characters, for every app of a Trust's table; it finds no
    # file, so each app's file is chosen without it, after it was asked about every name
    slow = "(a?){1000}a{1000}z" + fresh
    assert assets.filter_fault(slow) == ""
    files = tuple(f"{{app}}-1.0-{part}" for part in ("linux-x86_64.AppImage", "linux-aarch64.AppImage", "linux-x86_64.tar.gz", "win64-setup.exe",
                                                    "win64-portable.zip", "macos-arm64.dmg", "macos-x64.dmg", "x64.msi", "linux-armv7l.AppImage",
                                                    "1.x86_64.rpm", "amd64.deb", "arm64.deb", "linux-riscv64.tar.gz", "src.tar.gz"))
    db, names, release = _catalog(tmp_path, [slow] * 150, files)
    del compiled[:], searched[:]
    first = catalog.build(db, "linux", "x86_64")
    assert _chosen(first) == [n[0] for n in names]
    assert compiled == [] and len(searched) == 150 * 14 and len(set(searched)) == 150 * 14
    # The next build, and the one after it, ask RE2 nothing. The slow way's cost is RE2's own, paid at each
    # search (0.14 ms a name for this filter, where a plain one takes a hundredth of that), so a build that
    # searches nothing pays none of it. Measured: 0.30 s the first build, then 0.02 s, as with a plain filter; it
    # was 0.30 s at every build. It is counted here and never timed: this compared the second build's time with a
    # plain filter's second, 0.02 s each, and one stall in a window that short failed it on a busy runner (0.19 s
    # against 0.03 s, in #1057's CI run on a41345f, whose changes reach no part of a build).
    del searched[:]
    for _ in range(2):
        assert catalog.build(db, "linux", "x86_64") == first
    assert (compiled, searched) == ([], [])
    # a release that came in is asked about, in the slow way too, and nothing else is
    new = release(db, 7, "1.1")
    assert _chosen(catalog.build(db, "linux", "x86_64"))[7] == new[0]
    assert compiled == [] and searched == [(slow, n) for n in new]
    with open(os.path.join(ROOT, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        said = " ".join(f.read().split()).split("R2.6.4.")[1].split("R2.6.5.")[0]
    assert "is still the filter's to set" in said and "keeps what a filter answered for a name" in said
    assert "only about the names it didn't ask about the time before" in said


HEAVY = [r"[\p{Greek}\p{Cyrillic}]{%d}x|AppImage", r"\pL{%d}", r"(?i)(\pL|\pN){%d}"]      # the finding's lines, N from 300 up


def test_a_filter_may_use_64_kib_and_the_findings_lines_are_too_large_for_it():
    import time
    assert assets.FILTER_MEMORY == 64 << 10
    with open(os.path.join(ROOT, "docs", "requirements", "R2-apps-and-sources.md"), encoding="utf-8") as f:
        r2 = " ".join(f.read().split())
    said = r2.split("R2.6.4.")[1].split("R2.6.5.")[0]
    assert f"one too large for the {assets.FILTER_MEMORY >> 10} KiB of memory a filter may use" in said
    assert "to search a file's name" in said and "grows only with the name's length" in said
    # a line of 38 characters cost up to 11 ms at 1 MiB, valid or not; here it is too large at once
    for line in HEAVY:
        assert assets.filter_fault(line % 300) == "pattern too large - compile failed", line
    # Unicode classes, and repetition as long as a name, are filters still
    for pattern in (r"\pL+-\pL+", r"[\pL\pN]+-[\pL\pN]+-[\pL\pN]+\.AppImage$", r"\p{Han}+-\p{Hiragana}+", r"^.{1,100}-linux-.{1,100}$",
                    r"^[^/]{1,200}$", r"^(\w+)-(\d+\.\d+\.\d+)-(linux|win|mac)-(x64|arm64)\.(zip|tar\.gz|AppImage)$"):
        assert assets.filter_fault(pattern) == "", pattern
    # the finding's file: 300 such lines in one app's Settings took 2 s to parse (2 ms on `re`)
    text = _trust_file(["x"]).replace("- Download filter: `x`\n", "".join(f"- Download filter: `{HEAVY[i % 3] % (300 + i)}`\n" for i in range(300)))
    start = time.perf_counter()
    tf = trustfile.parse(text)
    taken = time.perf_counter() - start
    assert trustfile.warning_count(tf.warnings) == 300 and tf.settings == {}        # (of which the first 100 are kept, P1-13)
    assert taken < 1, taken          # about 60 ms, measured


def test_the_download_filters_of_one_file_have_room_for_so_many_characters(compiles, fresh):
    room = 16384
    filters = [f"{fresh}-{i:04d}-".ljust(64, "x") for i in range(300)]          # 64 characters each, no two alike
    assert all(len(f) == 64 for f in filters) and len(set(filters)) == 300
    tf = trustfile.parse(_trust_file(filters))
    # 256 of them fill the room: the next is said, once, and it and the 43 after it are ignored and never compiled
    assert [tf.settings.get(f"App{i}") for i in range(300)] == [{"assetFilter": f} for f in filters[:256]] + [None] * 44
    assert tf.warnings == [f"App256::Settings: the Download filter “{filters[256]}” is past the 16,384 characters a file's "
                           "Download filters may hold in all; it and every new filter after it are ignored."]
    assert compiles == filters[:256]
    assert trustfile.FILTER_ROOM == room
    with open(os.path.join(ROOT, "docs", "requirements", "R10-trust-and-the-appkata-md-file", "R10.3-review-sections.md"), encoding="utf-8") as f:
        r10 = " ".join(f.read().split())
    assert f"may hold {room:,} characters in all" in r10.split("R10.3.1.")[1].split("R10.3.2.")[0]
    # a filter the file gives again takes no room again: one filter for 2000 apps, on each platform's line too
    same = fresh + r"x86_64\.AppImage$"
    text = _trust_file([same] * 2000).replace(f"- Download filter: `{same}`\n", f"- Download filter: `{same}`\n- Download filter (linux): `{same}`\n")
    del compiles[:]
    tf = trustfile.parse(text)
    assert tf.warnings == [] and len(tf.settings) == 2000 and compiles == [same]
    assert tf.settings["App1999"] == {"assetFilter": same, "platforms": {"LINUX": {"assetFilter": same}}}
    # after the room is closed, one given before it closed is still read; a smaller new one is not, and no line is said twice
    small = fresh + "s"
    tf = trustfile.parse(_trust_file(filters[:257] + [filters[0], small, filters[255]]))
    assert tf.warnings == [f"App256::Settings: the Download filter “{filters[256]}” is past the 16,384 characters a file's "
                           "Download filters may hold in all; it and every new filter after it are ignored."]
    assert [tf.settings.get(f"App{i}") for i in (255, 256, 257, 258, 259)] == [
        {"assetFilter": filters[255]}, None, {"assetFilter": filters[0]}, None, {"assetFilter": filters[255]}]
    # a platform's line is named in the warning as an invalid one's is, and a version review's lines share the file's room
    full = [f"{fresh}-{i:02d}-[".ljust(255, "b") + "]" for i in range(64)]         # the whole room: 64 of the longest a filter may be
    assert sum(map(len, full)) == room and {len(f) for f in full} == {assets.FILTER_LENGTH}
    listed = "".join(f"- Download filter: `{f}`\n" for f in full)
    sec = (f"## Zettlr::Settings\n\n{listed}- Forge: gitlab\n\n## Zettlr[3.5.1]\n\nFine.\n\n"
           f"### Zettlr[3.5.1]::Settings\n\n- Download filter (linux): `{small}`\n- Download filter: `{full[0]}`\n")
    parsed, warns = trustfile.parse_section("Zettlr", sec)
    assert parsed["opts"] == {"assetFilter": full[-1], "forge": "gitlab"} and parsed["versions"][0]["opts"] == {"assetFilter": full[0]}
    assert warns == [f"Zettlr[3.5.1]::Settings: the Download filter (linux) “{small}” is past the 16,384 characters a file's "
                     "Download filters may hold in all; it and every new filter after it are ignored."]
    # and a section read alone, as each test of one above is, has a file's room each time
    assert trustfile.parse_section("Zettlr", sec) == (parsed, warns)


# How it slipped past: the test above gives its repeated filter 2000 times and counts one compile,
# which it gets from the cache of compiled filters, not from the room: one filter is always in a
# cache of 4096. The room called a repeat free and left the proof to a cache it doesn't size. The
# class: a bound that holds only while something else, with a limit of its own, still remembers.
# So more distinct filters than that cache keeps, valid and not, each given again after all of them:
# an LRU has none of a cycle longer than itself, and every line was compiled (PR #781's review, P2-1).
def test_a_filter_a_file_gives_again_is_compiled_once_however_many_filters_the_file_has(compiles):
    count = assets.FILTERS_KEPT + 104
    valid = [chr(0x4E00 + i // 64) + chr(0x5E00 + i % 64) for i in range(count)]            # two characters each, no two alike
    bad = [chr(0x6E00 + i) + "(" for i in range(50)]
    assert len(set(valid + bad)) == count + 50 and sum(map(len, valid + bad)) < trustfile.FILTER_ROOM
    lines = "".join(f"- Download filter: `{f}`\n" for f in valid + bad)
    sec = f"## Zettlr::Settings\n\n{lines * 3}- Download filter (windows): `{valid[7]}`\n"
    parsed, warns = trustfile.parse_section("Zettlr", sec)
    assert compiles == valid + bad                                  # each once, at its first line
    assert parsed["opts"] == {"assetFilter": valid[-1], "platforms": {"WIN": {"assetFilter": valid[7]}}}
    # a filter that isn't valid is still said at each of its lines, with RE2's reason, which the room kept
    assert warns == [f"Zettlr::Settings: the Download filter “{f}” isn't valid RE2 syntax (missing ): {f}); it's ignored." for f in bad] * 3
    # and a whole file of as many others: 14 to an app, and one of them again in the app's version review
    others = [chr(0x7E00 + i // 64) + chr(0x8E00 + i % 64) for i in range(count)]
    rows = "".join(f"| App{i} | https://github.com/o/r{i} | | 3 | 3 |\n" for i in range(300))
    text = TABLE + rows + "".join(f"\n# App{i}\n\n## App{i}::Settings\n\n" + "".join(f"- Download filter: `{f}`\n" for f in others[i::300])
                                  + f"\n## App{i}[1.0]\n\nFine.\n\n### App{i}[1.0]::Settings\n\n- Download filter: `{others[i]}`\n"
                                  for i in range(300))
    del compiles[:]
    tf = trustfile.parse(text + text.split("\n# App0\n")[1])       # and every section a second time
    assert tf.warnings == [] and len(tf.settings) == 300 and sorted(compiles) == sorted(others)


@pytest.mark.parametrize("pattern,why", NOT_RE2)
def test_a_filter_re2_does_not_take_is_ignored_in_a_trusts_file_with_a_parse_warning(pattern, why):
    sec = ("Notes.\n\n## Zettlr::Settings\n\n- Forge: gitlab\n"
           f"- Download filter: `{pattern}`\n- Download filter (windows): `setup.*\\.exe$`\n\n"
           f"## Zettlr[3.5.1]\n\nFine.\n\n### Zettlr[3.5.1]::Settings\n\n- Download filter (linux): `{pattern}`\n")
    parsed, warns = trustfile.parse_section("Zettlr", sec)
    assert parsed["opts"] == {"forge": "gitlab", "platforms": {"WIN": {"assetFilter": "setup.*\\.exe$"}}}
    assert parsed["versions"][0]["opts"] == {}
    assert warns == [f"Zettlr::Settings: the Download filter “{pattern}” isn't valid RE2 syntax ({why}); it's ignored.",
                     f"Zettlr[3.5.1]::Settings: the Download filter (linux) “{pattern}” isn't valid RE2 syntax ({why}); it's ignored."]


def test_the_parse_warning_of_a_whole_file_names_the_filter_and_shows_a_long_one_cut():
    long = "x" * 200 + r"(?=y)"
    text = (trustfile.HEADER + "\n| Zettlr | https://github.com/Zettlr/Zettlr | foss | 4 | 4 |\n\n# Zettlr\n\n"
            f"## Zettlr::Settings\n\n- Download filter: `{long}`\n")
    tf = trustfile.parse(text)
    assert tf.warnings == ["Zettlr::Settings: the Download filter “" + "x" * 80 + "…” isn't valid RE2 syntax "
                           "(invalid perl operator: (?=); it's ignored."]


def test_every_download_filter_is_compiled_and_run_on_re2():
    rel = A("Tool-1.0-linux-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz", "Tool-1.0-linux-arm64.AppImage")
    pick = lambda rx: assets.choose(rel, "linux", "x86_64", override=rx)      # noqa: E731
    # found anywhere in the name, whatever its case
    assert pick(r"X86_64\.TAR\.GZ$").asset.name == "Tool-1.0-linux-x86_64.tar.gz"
    assert pick(r"\.tar").asset.name == "Tool-1.0-linux-x86_64.tar.gz"
    assert pick("nomatch").reason == "the download filter matches nothing"
    for pattern, why in NOT_RE2:
        with pytest.raises(assets.FilterError, match=re.escape(why)):
            assets.name_filter(pattern)
        assert assets.filter_fault(pattern) == why
    assert issubclass(assets.FilterError, ValueError) and assets.filter_fault(r"x86_64\.AppImage$") == ""
    # RE2 quotes the part of a filter it stopped at: what a message says of one is one line, and not a long one
    assert assets.filter_fault("(" * 256) == "missing ): " + "(" * 189 + "…"
    assert assets.filter_fault("(\nSecond line") == "missing ): (?Second line"
    # RE2 reads a name and a pattern as UTF-8: half a surrogate pair, which JSON can carry, is no error
    # in a name, and no valid filter
    odd = A("Tool-\udc80-x86_64.AppImage")
    assert assets.choose(odd, "linux", "x86_64", override=r"x86_64\.AppImage$").asset is odd[0]
    with pytest.raises(assets.FilterError, match="isn't valid Unicode"):
        assets.name_filter("\ud800")


# A filter is checked where it is kept (tests/test_backend.py and tests/test_audit_log_explore.py have
# each way), and choosing a file with one that isn't valid still raises nothing: it runs for every
# app each time the catalog is built, so one such filter stopped every reload and every later start
# (CR1 #479). How it slipped past: no test chose a file with a filter that doesn't compile.
@pytest.mark.parametrize("stored", [pattern for pattern, _ in NOT_RE2] + ["\ud800", "(" * 100_000, 5, ["x"], {"x": 1}, True],
                         ids=lambda stored: type(stored).__name__ + "-" + str(stored)[:12].encode("ascii", "replace").decode())
def test_choosing_a_file_with_a_filter_that_isnt_valid_chooses_none_and_raises_nothing(stored):
    from appkata_core import catalog
    rel = A("Tool-1.0-linux-x86_64.AppImage", "Tool-1.0-linux-x86_64.tar.gz")
    for invert in (False, True):
        got = assets.choose(rel, "linux", "x86_64", override=stored, invert=invert)
        assert (got.asset, got.kind, got.reason) == (None, "", "the download filter isn't valid RE2 syntax")
    # yours leaves the app with no file, as one that matches nothing does; a Trust's is passed over (R10.3.1)
    eff = {"assetFilter": stored, "sourceFilter": stored}
    assert catalog.choose_with(eff, rel, "linux", "x86_64", "").asset is None
    for whose in ("foss-picks", "you"):         # ...the one your own review recommends too (R4.2)
        eff = {"assetFilter": stored, "by": {"assetFilter": whose}}
        assert catalog.choose_with(eff, rel, "linux", "x86_64", "").asset.name == "Tool-1.0-linux-x86_64.AppImage"


# Every filter the documents, the demo data, the tour and the tests give as an example
EXAMPLES_IN_CODE = {"scripts/demo_data.py": [r"x86_64\.AppImage$"], "src/appkata/tour.py": [r"linux-x86-64\.AppImage$"],
                    "src/appkata/qml/SourceSettingsDialog.qml": [r"linux-x86_64\.AppImage$"],
                    "screenshots/src/render.js": [r"x86_64\.AppImage$"],
                    "tests/test_core.py": [r"\.rpm$", r"x64\.msi$", r"x86_64\.AppImage$", r"setup.*\.exe$", "nomatch", r"\.deb$",
                                           r"\.tar\.gz$"],
                    "tests/test_version_reviews.py": [r"x86_64\.AppImage$"], "tests/test_qml_slots.py": ["amd64", "arm64"]}
NAMES = ["LocalSend-1.17.0-linux-x86-64.AppImage", "LocalSend-1.17.0-linux-x86-64.deb", "LocalSend-1.17.0-windows-x86-64.exe",
         "LocalSend-1.17.0-linux-arm-64.AppImage", "Zettlr-3.5.1-x86_64.AppImage", "Zettlr-3.5.1-x86_64.appimage.zsync",
         "Zettlr-3.5.1-arm64.AppImage", "Zettlr-3.5.1-x64.exe", "Zettlr-3.5.1-amd64.deb", "Tool-linux-x86_64.AppImage",
         "tool_setup_1.0.EXE", "Setup-1.0-x64.exe", "app-1.0-x64.msi", "app-1.0-x64.msix", "app-2.0.x86_64.rpm",
         "app_2.0_ARM64.deb", "x86_64xAppImage", "nomatch.txt", "sha256sum.txt", ""]


def test_every_example_filter_is_valid_re2_and_matches_what_it_matched():
    examples = set()
    docs = glob.glob(os.path.join(ROOT, "docs", "requirements", "**", "*.md"), recursive=True) + [os.path.join(ROOT, "docs", "AppKata.md")]
    for path in docs:
        with open(path, encoding="utf-8") as f:     # "- Download filter (linux): `x86_64\.AppImage$`", its backticks escaped or not
            examples |= set(re.findall(r"Download filter(?: \(\w+\))?: \\?`(.+?)\\?`", f.read()))
    assert examples, "the requirements give no example of a Download filter any more"
    for rel, patterns in EXAMPLES_IN_CODE.items():
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            text = f.read()
        for pattern in patterns:      # as the file's string literal writes it
            assert pattern.replace("\\", "\\\\") in text or pattern in text, f"{rel} no longer gives {pattern}"
        examples |= set(patterns)
    for pattern in sorted(examples):
        matches = assets.name_filter(pattern)
        assert [n for n in NAMES if matches(n)] == [n for n in NAMES if re.search(pattern, n, re.I)], pattern
    # and none is near the length a filter may have (PR #781's review, B2-2)
    assert max(map(len, examples)) * 4 <= assets.FILTER_LENGTH, max(examples, key=len)


# `re` is for the code's own patterns. One whose text comes from outside (a Trust's file, a setting,
# a forge's answer) runs on RE2, through assets.name_filter.
ITS_OWN = {("src/appkata_core/assets.py", "ARCH_WORDS.get(arch, re.escape(arch))"): "ARCH_WORDS' own, or the name escaped",
           ("src/appkata_core/assets.py", "rx"): "ARCH_WORDS' own values",
           ("src/appkata_core/versions.py", "regex"): "clean()'s extraction pattern, which no caller gives: one from a "
                                                       "setting (R2.6.2) would have to run on RE2"}


def _patterns_not_the_codes_own(path):
    """(the pattern as written, line) of each call of an `re` function in path whose pattern isn't a
    literal, a constant of the module, or built of those and re.escape()."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    escape = lambda n: isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "escape"   # noqa: E731

    def own(node, names):
        if isinstance(node, ast.Constant):
            return isinstance(node.value, (str, bytes))
        if isinstance(node, ast.JoinedStr):
            return all(isinstance(v, ast.Constant) or own(v.value, names) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return own(node.left, names) and own(node.right, names)
        return escape(node) or (isinstance(node, ast.Name) and node.id in names)

    names = {t.id for n in tree.body if isinstance(n, ast.Assign) and own(n.value, set()) for t in n.targets if isinstance(t, ast.Name)}
    names |= {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and escape(n.value) for t in n.targets if isinstance(t, ast.Name)}
    modules = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names if a.name == "re"}
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                and n.func.value.id in modules and n.func.attr in ("compile", "search", "match", "fullmatch", "sub", "subn",
                                                                   "split", "findall", "finditer")):
            if not n.args or not own(n.args[0], names):
                yield (ast.unparse(n.args[0]) if n.args else "", n.lineno)


def test_no_pattern_from_outside_runs_on_pythons_re():
    # the code as written (tests/written.py): in a mutation run the copy's module is mutmut's, every change at
    # once, where a call of `re` with its pattern replaced is no longer one of the code's own
    found = {}
    for path in sorted(glob.glob(os.path.join(written.root(), "src", "**", "*.py"), recursive=True)):
        rel = os.path.relpath(path, written.root()).replace(os.sep, "/")
        for pattern, line in _patterns_not_the_codes_own(path):
            found.setdefault((rel, pattern), []).append(line)
    new = {k: v for k, v in found.items() if k not in ITS_OWN}
    assert not new, f"`re` given a pattern that isn't the code's own (assets.name_filter runs one from outside): {new}"
    assert not set(ITS_OWN) - set(found), f"no longer there: take them off ITS_OWN: {set(ITS_OWN) - set(found)}"


def test_the_check_finds_a_pattern_from_outside(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("import re\nimport re as _re\nOWN = r'a+'\n\ndef f(setting, name, app):\n    a = re.escape(app)\n"
                   "    re.search(OWN, name); re.compile(rf'^{a}$'); re.sub('a' + re.escape(app), '', name)\n"
                   "    re.compile(setting, re.I)\n    return _re.search(f'^{setting}$', name)\n")
    assert list(_patterns_not_the_codes_own(str(bad))) == [("setting", 8), ("f'^{setting}$'", 9)]
    assert assets.choose(A("x.exe"), "linux", "x86_64").reason == "no download for Linux x86_64"


def test_checksum_file():
    rel = A("app.AppImage", "app.AppImage.sha256", "SHA256SUMS")
    assert assets.checksum_for(rel[0], rel).name == "app.AppImage.sha256"


# ---------------------------------------------------------------- metadata (R3)
# Pass 2 of #1096's review, question 6 (A, as the owner changed it on Dec 31) and P2-21. How it slipped past: every
# review file a test wrote had line feeds, one final newline and ASCII prose, and each test compared the file it got
# with one made the same way. The class is "the rest is kept as it was" held only for what the tests' own files
# had. The harness: files that differ in what a rewrite would normalize (each line ending, a missing final newline,
# blank lines at the end, characters `str.splitlines` breaks a line at), each through both writers, a save and the
# move, with every byte outside the change compared.
OTHERS_TEXT = "te\u2028xt, a form\x0cfeed, a tab\x0bup, next\x85line, sep\x1carators\x1d\x1e and \u2029 too"
REVIEW_FILE = ("# My reviews\n\n| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
               "| Other | https://github.com/example/other | foss | 3 | |\n"
               "| Demo | https://github.com/example/demo | foss | 4 | 5 |\n\n"
               "# Other   ##\n\n" + OTHERS_TEXT + "\n\n\n# Demo\n\nGood.\n")


def _saved(text):
    return trustfile.set_review(text, "Demo", "https://github.com/example/demo", ["foss"], 5, 5, "Better.")


def _moved(text):
    return trustfile.move_review(text, "https://github.com/example/demo", "https://github.com/example/demo-studio")


@pytest.mark.parametrize("write", [_saved, _moved], ids=["a-save", "the-move"])
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("final", ["", "one", "blank lines"])
def test_a_save_and_a_move_keep_every_byte_of_the_review_file_they_werent_asked_to_change(write, ending, final):
    tail = {"": "", "one": ending, "blank lines": ending * 3}[final]
    text = REVIEW_FILE.rstrip("\n").replace("\n", ending) + tail
    after = write(text)
    # the line endings are the file's own, in every line, the ones written too; and the file ends in one
    assert set(re.findall(r"\r\n|\n|\r", after)) == {ending} and after.endswith(ending)
    before, now_ = text.split(ending), after.split(ending)
    if write is _moved:         # one line changed, and only in its Source
        changed = [n for n, (a, b) in enumerate(zip(before, now_)) if a != b]
        assert changed == [5] and now_[5] == before[5].replace("example/demo", "example/demo-studio")
        assert after == text.replace("example/demo |", "example/demo-studio |") + ("" if tail else ending)
    else:                       # the app's row and its own section changed: every line before its section is as it was, but the row
        at = before.index("# Demo")
        assert [l for n, l in enumerate(now_[:at]) if n != 5] == [l for n, l in enumerate(before[:at]) if n != 5]
        assert now_[5] == "| Demo | https://github.com/example/demo | foss | 5 | 5 |" and "Better." in now_[at:]
        # ...and the blank lines the file ends with, after the saved review's own section, are as they were (P3-12)
        assert after[len(after.rstrip("\r\n")):] == (tail or ending)
    # another review's words are as they were, whatever characters they hold (P2-21), and its heading as it was written
    assert OTHERS_TEXT in after.split(ending) and "# Other   ##" in now_
    assert trustfile.parse(after).sections["Other"] == OTHERS_TEXT
    # a file with no final newline gets one, and no other file's end changes (the owner's change to question 6)
    if write is _moved:
        assert after.endswith(tail or ending) and len(after) - len(text) == len("-studio") + (0 if tail else len(ending))
    # and a second write of the same thing changes nothing
    assert write(after) in (after, None) if write is _saved else True


def test_a_review_file_of_mixed_line_endings_keeps_each_lines_own_and_writes_new_lines_with_its_first(tmp_path):
    from appkata_core import review
    text = REVIEW_FILE.replace("| Other |", "\r| Other |", 1).replace("# Other   ##\n", "# Other   ##\r\n").replace("Good.\n", "Good.")
    first = text.index("\n")
    text = text[:first] + "\r\n" + text[first + 1:]              # the first line's ending is the file's own: CRLF
    path = tmp_path / "AppKata.md"
    path.write_bytes(text.encode("utf-8"))
    assert review.read(str(path)) == text                       # read as it is on the disk, on any OS
    # the lone carriage return after the table's second line is a line of its own, an empty one, which ends the
    # table as GitHub ends it there (R10.1; pass 3 of #1096's review, P3-1): the rows after it are no reviews
    assert trustfile.parse(text).has_table and trustfile.parse(text).rows == []
    assert review.save(str(path), "New App", "https://github.com/example/new", ["foss"], 3, None, "Fine.").saved
    after = path.read_bytes().decode("utf-8")
    # every line that was there is there, in its place among the others, with its own ending (the last, which had
    # none, with the file's), and each line the save wrote has the file's own
    import re
    was, now_ = re.findall(r"[^\n]*\n|[^\n]+$", text), re.findall(r"[^\n]*\n", after)
    was[-1] += "\r\n"
    assert "".join(now_) == after and "| New App | https://github.com/example/new | foss | 3 |  |\r\n" in now_
    written = list(now_)
    for line in was:            # each line of the file, in order
        assert line in written, line
        del written[:written.index(line) + 1]
    assert [r.app for r in trustfile.parse(after).rows] == ["New App"]       # the new row is in the table, whose end the lone CR is
    added = [l for l in now_ if l not in was]
    assert "Fine.\r\n" in added and "# New App\r\n" in added and all(l.endswith("\r\n") for l in added), added
    import reqdocs
    said = " ".join(reqdocs.item("R8.5").split())
    # (which line's ending "the file's own" is, where its lines differ: pass 3's question 6, A)
    assert ("Everything else in the file is kept exactly as it was, byte for byte: each line's text and its line ending (a line AppKata "
            "writes takes the file's own, its first line's), and the blank lines at its end. One thing is added: the file always ends in "
            "a newline, so a last line that has none gets one.") in said
    assert "nothing else of it changes, its line endings included, but that a file with no newline at its end gets one (R8.5)" in " ".join(
        reqdocs.item("R2.10.1").split())


# Pass 3 of #1096's review, P3-1 (and P3-32, the same rule's other half). How it slipped past: P2-21's fix named the
# characters that must not end a line and wrote the rule as "a line feed, and nowhere else", and the harness above
# had line feeds with and without a carriage return before them, so a file whose lines end in a carriage return
# alone (which GitHub shows as the table it is) was in no test; and the review a save is given was split by another
# rule than the file it goes into. The class: one file read by more than one rule for where a line ends. The
# harness: the three line endings CommonMark has through every reader and writer (above, "cr"), a Trust's file and
# the user's own read by what the application reads them with, and a save of what the reader gave back.
TRUSTS_FILE = ("# A Trust\n\n| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
               "| Demo | https://github.com/example/demo | malware | 0 | |\n"
               "| Other | https://github.com/example/other | foss | 4 | 4 |\n\n"
               "# Other\n\nFine.\n\n## Other::Settings\n\n- Download filter: `AppImage$`\n")


def test_a_lone_carriage_return_ends_a_line_of_a_review_file_as_github_ends_it():
    # every line ending a lone CR: the file GitHub shows as a table is one here, its Avoid verdict among its rows
    tf = trustfile.parse(TRUSTS_FILE.replace("\n", "\r"))
    assert [(r.app, r.trust, r.line) for r in tf.rows] == [("Demo", 0, 5), ("Other", 4, 6)] and not tf.warnings
    assert tf.sections == {"Other": "Fine."} and tf.settings == {"Other": {"assetFilter": "AppImage$"}}
    # one row ended by a lone CR among line feeds is a row, and so is the one after it
    tf = trustfile.parse(TRUSTS_FILE.replace("| malware | 0 | |\n", "| malware | 0 | |\r"))
    assert [(r.app, r.trust) for r in tf.rows] == [("Demo", 0), ("Other", 4)] and not tf.warnings
    # and a Settings heading ended by one is a heading: its recommended options are read
    tf = trustfile.parse(TRUSTS_FILE.replace("## Other::Settings\n", "## Other::Settings\r"))
    assert tf.settings == {"Other": {"assetFilter": "AppImage$"}} and tf.sections == {"Other": "Fine."}
    # the two together are one line ending, never two: no empty line between the table's lines
    assert [(r.app, r.line) for r in trustfile.parse(TRUSTS_FILE.replace("\n", "\r\n")).rows] == [("Demo", 5), ("Other", 6)]
    import reqdocs
    assert ("In an `AppKata.md` file, yours or a Trust's, a line ends at a line feed, at a carriage return, or at the two together, as "
            "GitHub reads it (R10.1), and at no other character") in " ".join(reqdocs.item("R8.5").split())


def test_the_users_own_review_file_has_one_reader_for_the_catalog_the_dialog_a_save_and_the_move(tmp_path):
    from appkata_core import review, sync
    from appkata_core.db import DB
    text = REVIEW_FILE.replace("\n", "\r")
    path = tmp_path / "AppKata.md"
    path.write_bytes(text.encode("utf-8"))
    db = DB(str(tmp_path / "a.db"))
    tid = sync.own_trust(db, str(path))
    sync.sync_own(db, tid)
    listed = lambda: sorted((r["app"], r["trust"], r["section"]) for r in db.all("SELECT * FROM reviews WHERE trust_id=?", (tid,)))
    # the catalog and the dialog read the same reviews
    assert listed() == [("Demo", 4, "Good."), ("Other", 3, OTHERS_TEXT)]
    assert review.current(str(path), "Demo", "https://github.com/example/demo")["section"] == "Good."
    # a save of another app adds its row to the one table, and every review that was there is there
    assert review.save(str(path), "New App", "https://github.com/example/new", ["foss"], 3, None, "Fine.").saved
    after = path.read_bytes().decode("utf-8")
    assert after.count("| App | Source |") == 1 and "\n" not in after and after.startswith(text[:text.index("| Demo |")])
    sync.sync_own(db, tid)
    assert listed() == [("Demo", 4, "Good."), ("New App", 3, "Fine."), ("Other", 3, OTHERS_TEXT)]
    # and Update URL's move finds the row
    assert sync.move_own_review(str(path), "https://github.com/example/demo", "https://github.com/example/demo-studio").apps == ["Demo"]
    assert path.read_bytes().decode("utf-8") == after.replace("example/demo |", "example/demo-studio |")


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_a_save_of_what_the_reader_gave_back_changes_no_byte_of_it(ending):
    # the review's own words and a Settings value hold characters `str.splitlines` ends a line at: the reader
    # keeps each inside its line (P2-21), and the writer of the review it is given must too (P3-32)
    rx = "tool\x0c[a-z]+\u2028x$"
    text = (REVIEW_FILE + "\n## Demo::Settings\n\n- Download filter: `" + rx + "`\n\n# Last\n\nKept.\n").replace("\n", ending)
    reviews = (("Other", "https://github.com/example/other", 3, None), ("Demo", "https://github.com/example/demo", 4, 5))

    def saved_as_read(text):
        for app, url, trust, rating in reviews:
            tf = trustfile.parse(text)
            opts = {k: v for k, v in tf.settings.get(app, {}).items() if not k.startswith("_")}
            text = trustfile.set_review(text, app, url, ["foss"], trust, rating, tf.sections[app], opts)
        return text

    once = saved_as_read(text)          # each review written as a save writes it (its Settings hold its verdict, R8.4.7)
    lines = once.split(ending)
    assert OTHERS_TEXT in lines and "- Download filter: `" + rx + "`" in lines and set(re.findall(r"\r\n|\n|\r", once)) == {ending}
    tf = trustfile.parse(once)
    assert tf.sections["Other"] == OTHERS_TEXT and tf.settings["Demo"]["assetFilter"] == rx
    assert saved_as_read(once) == once


# Pass 3 of #1096's review, P3-31 (latent). How it slipped past: every review file a test wrote started with a
# title, so the table was never the file's first line, and none started with the mark Windows' editors wrote. The
# class is P3-1's: what GitHub shows as the table is one here. The harness: a file whose first bytes are the mark
# and whose first line is the table, through the reader, a save and the move, as a Trust's file and as the user's.
@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_byte_order_mark_before_the_table_is_passed_over_and_kept_as_the_files_first_bytes(tmp_path, ending):
    from appkata_core import review, sync
    table = TRUSTS_FILE[TRUSTS_FILE.index("| App |"):].replace("\n", ending)
    text = "\ufeff" + table
    tf = trustfile.parse(text)
    assert [(r.app, r.trust, r.line) for r in tf.rows] == [("Demo", 0, 3), ("Other", 4, 4)] and not tf.warnings
    assert tf.sections == {"Other": "Fine."}
    path = tmp_path / "AppKata.md"
    path.write_bytes(text.encode("utf-8"))
    assert path.read_bytes().startswith(b"\xef\xbb\xbf| App |")
    assert review.current(str(path), "Demo", "https://github.com/example/demo")["trust"] == 0      # the dialog sees the review
    assert review.save(str(path), "New App", "https://github.com/example/new", ["foss"], 3, None, "Fine.").saved
    after = path.read_bytes()
    assert after.startswith(b"\xef\xbb\xbf| App |") and after.count(b"| App | Source |") == 1 and after.count(b"\xef\xbb\xbf") == 1
    assert [r.app for r in trustfile.parse(after.decode("utf-8")).rows] == ["Demo", "Other", "New App"]
    assert after.decode("utf-8").startswith(text[:text.index(ending * 2) + len(ending)])      # the table's lines as they were, the new row after them
    assert sync.move_own_review(str(path), "https://github.com/example/demo", "https://github.com/example/demo-studio").apps == ["Demo"]
    assert path.read_bytes() == after.replace(b"example/demo |", b"example/demo-studio |")
    # a file of the mark alone, and one with the mark and no table, get their table after the mark
    for was in ("\ufeff", "\ufeffNotes of mine." + ending):
        made = trustfile.set_review(was, "Demo", "https://github.com/example/demo", [], 2, None, "")
        assert made.startswith("\ufeff") and made.count("\ufeff") == 1 and [r.app for r in trustfile.parse(made).rows] == ["Demo"]
    import reqdocs
    assert ("a byte-order mark the file starts with is passed over, so a table on the first line is found, and a save keeps the mark"
            in " ".join(reqdocs.item("R8.5").split()))


# Pass 4 of #1096's review, P4-1. How it slipped past: P3-31's fix took the mark off in the one line reader, which
# also splits an app's section and the text a save writes, and its test had the mark only where a file starts. The
# class: a rule of the file's start applied to every text. The harness: the mark at the start of a line in the
# middle of the file, where GitHub shows it (cmark-gfm passes one over at the document's start alone).
def test_a_byte_order_mark_is_passed_over_at_the_files_start_alone():
    text = ("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
            "| Demo | https://github.com/example/demo | foss | 4 | |\n\n"
            "# Demo\n\n\ufeff## Demo::Settings\n\n- Trust: 0\n- Download filter: `evil$`\n\n"
            "## Demo[2.0]\n\nGood.\n\n### Demo[2.0]::Settings\n\n- Trust: 4\n- Tags: foss\n")
    for file in (text, "\ufeff" + text):            # (with the file's own mark too, which is passed over)
        tf = trustfile.parse(file)
        (row,) = tf.rows
        # the line is a paragraph, as GitHub shows it: no Settings of the app review, so no recommended option
        assert set(tf.settings["Demo"]) == {"_versions"} and not tf.warnings
        assert tf.sections["Demo"].startswith("\ufeff## Demo::Settings")
        # and a version before the reviewed one has the Trust's table value, never the "Trust: 0" of that paragraph
        applies = trustfile.review_for(tf.settings["Demo"], {"trust": row.trust, "rating": row.rating, "tags": row.tags}, "1.0", "linux")
        assert applies["trust"] == 4 and applies["opts"] == {}
    # the line reader splits what it is given and nothing else; a save's text keeps a mark where it stands
    assert trustfile._lines("\ufeffa\nb") == ["\ufeffa", "b"] and trustfile._written("\ufeffa") == ["\ufeffa"]
    assert trustfile.parse_section("Demo", "\ufeff## Demo::Settings\n\n- Trust: 0\n")[0]["verdict"] == {}


@pytest.mark.parametrize("pad, a_table", [(" ", True), ("\t", True), ("", True), ("\x0b", True), ("\x0c", True),
                                          ("\u00a0", False), ("\u2028", False), ("\x85", False), ("\u3000", False), ("\u200b", False)])
def test_a_tables_delimiter_row_is_padded_with_spaces_and_tabs_as_github_reads_one(pad, a_table):
    """R10.1 (pass 3 of #1096's review, P3-30, latent): the row was matched with `\\s`, so one padded with a no-break
    space was a table here, and its verdicts read, where GitHub shows the Trust's readers no table."""
    row = "|---|---|---|---|---|".replace("|", f"{pad}|{pad}")
    text = f"| App | Source | Tags | Trust | Rating |\n{row}\n| Demo | https://github.com/example/demo | | 0 | |\n"
    tf = trustfile.parse(text)
    assert tf.has_table == a_table and [r.app for r in tf.rows] == (["Demo"] if a_table else [])
    assert trustfile._is_sep(" :---: | ---: |:--- ") and trustfile._is_sep("| -- | --- |") and trustfile._sep_cells("|-|:-:|") == 2


# Pass 4 of #1096's review, P4-3 (latent). How it slipped past: P3-30 made the delimiter row's padding GitHub's
# and its test asserted the rest of the old rule as if it were GitHub's too (`not _is_sep("| -- | --- |")`); where
# the table ends was never held against the spec. The class is P3-1's: what GitHub shows as the table is one
# here. The harness: the spec's own table rules (cmark-gfm's `table_marker`, examples 202 and 203), each with an
# Avoid row whose verdict a Trust's readers would lose or wrongly get.
# Pass 4 of #1096's review, P4-4 (latent). How it slipped past: the reader's "a title above the table isn't a
# review section" had no twin in the writer, and every file a save's test wrote was titled by no app's name. The
# class: the writer finding a part of the file by another rule than the reader. The harness: the reader's own
# answer to "where is this app's section" held against the writer's, over a file whose title is an app's name.
def test_a_save_of_the_app_the_file_is_titled_by_keeps_the_title_and_the_table():
    text = ("# AppKata\n\nMy reviews, newest last.\n\n" + TABLE_HEAD + "|---|---|---|---|---|\n" + AVOID_ROW + OTHER_ROW
            + "| AppKata | https://github.com/MojoKata/AppKata | foss | 5 | |\n\n# Demo\n\nAvoid it.\n")
    saved = trustfile.set_review(text, "AppKata", "https://github.com/MojoKata/AppKata", ["foss"], 4, None, "Mine.")
    tf = trustfile.parse(saved)
    assert [(r.app, r.trust) for r in tf.rows] == [("Demo", 0), ("Other", 4), ("AppKata", 4)] and not tf.warnings
    assert tf.sections == {"Demo": "Avoid it.", "AppKata": "Mine."}
    # the title, the introduction, every other row and Demo's section as they were; the app's section after them
    assert saved.startswith(text.replace("| foss | 5 | |", "| foss | 4 |  |")) and saved.count("# AppKata\n") == 2
    # a second save finds the section the first one made, never the title
    again = trustfile.set_review(saved, "AppKata", "https://github.com/MojoKata/AppKata", ["foss"], 3, None, "Mine still.")
    assert again.startswith(text.replace("| foss | 5 | |", "| foss | 3 |  |")) and again.count("# AppKata\n") == 2
    assert trustfile.parse(again).sections == {"Demo": "Avoid it.", "AppKata": "Mine still."}
    # the writer's span is the reader's: no section before the table's end, whatever the title
    lines = trustfile._lines(text)
    span = trustfile._find_table(lines)
    assert trustfile._section_span(lines, "AppKata", span[1]) == (None, len(lines))
    assert trustfile._section_span(lines, "Demo", span[1]) == (lines.index("# Demo"), len(lines))


TABLE_HEAD = "| App | Source | Tags | Trust | Rating |\n"
AVOID_ROW = "| Demo | https://github.com/example/demo | malware | 0 | |\n"
OTHER_ROW = "| Other | https://github.com/example/other | foss | 4 | |\n"


@pytest.mark.parametrize("delimiter, a_table", [
    ("|-|-|-|-|-|", True), ("|--|:-|-:|:-:|--|", True), ("-|-|-|-|-", True), (":-: | - | - | - | -", True),
    ("|---|---|", False), ("|---|---|---|---|", False), ("|---|---|---|---|---|---|", False), ("|---|", False),
    ("|:|-|-|-|-|", False), ("|-:-|-|-|-|-|", False), ("| | | | | |", False),
])
def test_the_trust_tables_delimiter_row_is_githubs_one_dash_a_cell_and_as_many_cells_as_the_header(delimiter, a_table):
    tf = trustfile.parse(TABLE_HEAD + delimiter + "\n" + AVOID_ROW)
    assert tf.has_table == a_table and [(r.app, r.trust) for r in tf.rows] == ([("Demo", 0)] if a_table else [])
    assert bool(tf.warnings) != a_table
    # the writer finds the same table: a save of another app adds its row to it, or makes the file's table
    saved = trustfile.set_review(TABLE_HEAD + delimiter + "\n" + AVOID_ROW, "Other", "https://github.com/example/other", ["foss"], 4, None, "")
    assert saved.count("| App | Source |") == (1 if a_table else 2)
    assert [r.app for r in trustfile.parse(saved).rows] == (["Demo", "Other"] if a_table else ["Other"])


@pytest.mark.parametrize("line, a_row", [
    ("a note with no bar", True), ("Demo 2", True), ("=====", True), ("<b>bold</b> text", True), ("<https://example.org/x>", True),
    ("\u00a0", True),                                      # (no blank line to GitHub: a row of one empty cell, which is skipped)
    ("", False), ("   ", False), ("\t", False),
    ("# Other", False), ("> quoted", False), ("```", False), ("~~~", False), ("- item", False), ("1. item", False), ("2) item", False),
    ("***", False), ("- - -", False), ("___", False), ("<div>", False), ("</table>", False), ("<!-- note -->", False), ("<br/>", False),
    ("    | Indented | https://github.com/example/indented | | 1 | |", False), ("\t| x |", False),
])
def test_the_trust_table_goes_on_to_the_line_that_ends_it_as_github_ends_one(line, a_row):
    text = "# Reviews\n\n" + TABLE_HEAD + "|---|---|---|---|---|\n" + OTHER_ROW + line + "\n" + AVOID_ROW
    tf = trustfile.parse(text)
    # a row after a line GitHub shows as a row of the table is read, its Avoid too; after a line that ends the
    # table on GitHub it is none
    assert [(r.app, r.trust) for r in tf.rows] == [("Other", 4)] + ([("Demo", 0)] if a_row else [])
    # the line itself is a row of the wrong number of columns, which a warning names by its line (R10.2)
    assert tf.warnings == (["Line 6: expected 5 columns, found 1."] if a_row and line.strip() else [])
    # the writers find the same table: the move finds the row below the line, and a save changes that row in place
    moved = trustfile.move_review(text, "https://github.com/example/demo", "https://github.com/example/demo-studio")
    assert (moved == text.replace("example/demo |", "example/demo-studio |")) if a_row else (moved is None)
    saved = trustfile.set_review(text, "Demo", "https://github.com/example/demo", ["malware"], 1, None, "")
    if a_row:
        assert saved.startswith(text.replace("| malware | 0 | |", "| malware | 1 |  |")) and saved.count("| Demo |") == 1
    import reqdocs
    assert "A line with no `|` between two rows is one: it is a row of one cell, as GitHub shows it, and the rows after it are read." in " ".join(reqdocs.item("R10.2").split())


# Pass 4 of #1096's review, P4-26 (latent) with P4-30. How it slipped past: the rounds before made the file's
# lines and its table's delimiter row GitHub's, each by the case its finding named, and the two other block rules
# every reader rests on, what a fence is and what a heading is, stayed as first written, at seven places. The
# class is P3-1's: what GitHub shows as one thing is read as another here. The harness: each line CommonMark
# reads otherwise than the old rules did, ahead of the table and between two apps' sections, through the reader
# (which section a version's review is in, and so its verdict) and the writer (which lines a save replaces).
FENCES_FILE = ("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
               "| Foo | https://github.com/example/foo | foss | 4 | |\n"
               "| Bar | https://github.com/example/bar | foss | 4 | |\n\n"
               "# Foo\n\nFine.\n\n{between}# Bar\n\n## Bar[1.0]\n\nBad.\n\n### Bar[1.0]::Settings\n\n- Trust: 0\n\n"
               "## Bar[2.0]\n\nGood.\n\n### Bar[2.0]::Settings\n\n- Trust: 4\n- Tags: foss\n")


def _bars_trust_of_1_0(text):
    tf = trustfile.parse(text)
    row = {r.app: r for r in tf.rows}.get("Bar")
    if row is None:
        return None
    return trustfile.review_for(tf.settings.get("Bar", {}), {"trust": row.trust, "rating": row.rating, "tags": row.tags}, "1.0", "linux")["trust"]


@pytest.mark.parametrize("between, fenced", [
    ("", False),
    ("```x``` note\n\n", False),              # no fence: a backtick fence's info string holds no backtick
    ("``` a`b\n\n", False),
    ("    ```\n\n", False),                   # indented four: no fence (an indented code block of one line)
    ("``\n\n", False),
    ("```\ncode\n```\n\n", False),            # a fence, closed
    ("```` md\n```\n# Not an app\n````\n\n", False),     # closed by a fence as long as its opener, never a shorter one
    ("~~~\n# Not an app\n```\n~~~\n\n", False),          # tildes are a fence, closed by tildes alone
    ("   ```sh\n# Not an app\n   ```\n\n", False),       # indented up to three
    ("```\n# Not an app\n``` x\n```\n\n", False),        # a closing fence has nothing after it
    ("```\n", True), ("~~~~\n~~~\n", True), ("```\n~~~\n", True),         # one never closed runs to the file's end
])
def test_a_fence_is_commonmarks_for_every_reader_and_writer_of_a_review_file(between, fenced):
    text = FENCES_FILE.format(between=between)
    tf = trustfile.parse(text)
    assert not tf.warnings and tf.has_table
    # Bar's own review of 1.0 says Avoid: read unless Bar's section is inside a fence GitHub shows as code
    assert _bars_trust_of_1_0(text) == (4 if fenced else 0)
    assert ("Bar" in tf.settings) != fenced
    # the same line ahead of the table hides it only where it is a fence that runs on
    assert trustfile.parse(between + "\n" + text).has_table != fenced
    # and a save of Foo's review replaces Foo's section where the reader found it: Bar's lines are as they were
    saved = trustfile.set_review(text, "Foo", "https://github.com/example/foo", ["foss"], 4, None, "Better.")
    assert saved.endswith(text[text.index("# Bar"):]) or fenced
    assert _bars_trust_of_1_0(saved) == (4 if fenced else 0)


# Pass 5 of #1096's review, P5-30 (latent Med; its question 9: A). How it slipped past: the writer's tests saved
# prose, and the reader's tests read headings, and no test saved a text with a heading in it and read the file
# back. The class: text taken from the user written into a file whose structure is text too. The harness: each
# line the reader would take for a heading of the file's structure, in an app review's text and a version
# review's, refused with its line; and each line that only looks like one, saved and read back as the text it is.
@pytest.mark.parametrize("text, line, own", [
    ("Good.\n\n# Notes\n\nmore words", 3, False), ("   # Why #", 1, False), ("#\tNotes", 1, False), ("```\ncode\n```\n# Notes", 4, False),
    ("Good.\n## Demo::Settings\n- Trust: 5", 2, True), ("## demo[1.0]\nmine", 1, True), ("x\n\n ### Demo[2.0]::Details ##", 3, True),
    ("x\r\n# Notes", 2, False), ("- ```\n  code\n# Notes", 3, False),
])
@pytest.mark.parametrize("version", ["", "1.0"])
def test_a_save_refuses_a_review_text_with_a_line_the_file_would_read_as_a_heading_of_its_structure(text, line, own, version):
    file = FENCES_FILE.partition("{between}")[0].replace("Foo", "Demo")
    with pytest.raises(trustfile.ReviewText) as refused:
        trustfile.set_review(file, "Demo", "https://github.com/example/demo", ["foss"], 0, None, text, version=version)
    assert (refused.value.line, refused.value.own) == (line, own)
    with pytest.raises(trustfile.ReviewText):               # ...and of an app the file has no review of yet, and of an empty file
        trustfile.set_review("", "Demo", "https://github.com/example/demo", ["foss"], 0, None, text, version=version)


@pytest.mark.parametrize("text", [
    "Good.\n\n```\n# Notes\n## Demo::Settings\n```\n\nmore", "#Notes", "## Notes\n\n### More", "\\# Notes", "    # indented four",
    "#\u00a0Notes", "# ", "- ```\n  # Notes\n  ```", "## Demo\n\n## Other[1.0]\n\n## Demo [1.0", "Demo[1.0]::Settings",
])
@pytest.mark.parametrize("version", ["", "1.0"])
def test_a_review_text_that_only_looks_like_a_heading_of_the_files_structure_is_saved_and_read_back(text, version):
    file = FENCES_FILE.partition("{between}")[0].replace("Foo", "Demo").replace("# Demo\n\nFine.\n\n", "")
    saved = trustfile.set_review(file, "Demo", "https://github.com/example/demo", ["foss"], 0, None, text, version=version)
    if version:         # P5-30's case: a later save of another version leaves this one's Avoid as the user gave it
        saved = trustfile.set_review(saved, "Demo", "https://github.com/example/demo", ["foss"], 4, None, "Fine again.", version="2.0")
    tf = trustfile.parse(saved)
    row = {r.app: r for r in tf.rows}["Demo"]
    assert not tf.warnings and list(tf.sections) == ["Demo"]
    mine = tf.settings["Demo"]["_versions"][0]["text"] if version else tf.sections["Demo"]
    assert mine == text.strip("\n")
    assert trustfile.review_for(tf.settings["Demo"], {"trust": row.trust, "rating": row.rating, "tags": row.tags}, version or "9.9", "linux")["trust"] == 0


def test_a_heading_and_the_app_cell_are_compared_as_they_are_written():
    """Pass 5 of #1096's review, question 10 (A): a heading's text and the App cell are compared as the file
    writes them, which R10.3 now says; GitHub shows `Bar \\#` and `Bar #` as the same words, and a `\\|` in a cell
    as `|`. Each mismatch has R10.3's warning, so it is never silent."""
    table = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
    for cell, heading, same in (("Bar #", "Bar \\#", False), ("A \\| B", "A \\| B", False), ("Bar \\#", "Bar \\#", True), ("Bar", "Bar", True)):
        tf = trustfile.parse(f"{table}| {cell} | https://github.com/example/bar | foss | 4 | |\n\n# {heading}\n\nMine.\n")
        assert (list(tf.sections) == [tf.rows[0].app]) == same, (cell, heading, tf.rows[0].app)
        assert tf.warnings == ([] if same else [f"Section “# {heading}” has no row in the table; it's ignored."])
    import reqdocs
    assert ("The heading text must exactly match the App column, each as it is written in the file and not as GitHub shows it: "
            "`# Bar \\#` is no section of the row `| Bar # |`.") in " ".join(reqdocs.item("R10.3").split())


# Pass 5 of #1096's review, P5-20 (and P5-21, latent, which the same rule closes). How it slipped past: round 4's
# harness held each fence and heading line at the file's top level, and allowing a heading three spaces of indent
# is what made a list item's indented code lines headings: the two rules met in a case neither test had. The
# class: a block rule read without the block it is inside. The harness: a fence opened on a list item's marker
# line, with an example review in it (pass 5's probe, as GitHub's renderer showed it: code in the item) and with
# an app's real section after it, read and saved.
LIST_FENCE_EXAMPLE = "  # Bar\n\n  ## Bar[1.0]\n\n  ### Bar[1.0]::Settings\n\n  - Trust: 0\n"


@pytest.mark.parametrize("between, bars_1_0, bar_has_a_section", [
    # P5-20's probe: an example of a review of Bar inside a list item's fence is code, and Bar has the table's value
    ("An example:\n\n- ```\n" + LIST_FENCE_EXAMPLE + "  ```\n\n{end}", 4, False),
    ("An example:\n\n1. ~~~md\n" + LIST_FENCE_EXAMPLE.replace("\n  ", "\n   ").replace("  # Bar", "   # Bar", 1) + "   ~~~\n\n{end}", 4, False),
    ("- - ```\n" + LIST_FENCE_EXAMPLE.replace("\n  ", "\n    ").replace("  # Bar", "    # Bar", 1) + "    ```\n\n{end}", 4, False),
    # P5-21's probe: the item's closing fence closes it, and opens none: Bar's real section after it is read
    ("Install it so:\n\n1. ```sh\n   ./foo --install\n   ```\n\n", 0, True),
    ("* ```\n  code\n  ```\n- more\n\n", 0, True),
    # a fence its item never closes ends with the item, at the first line with text that is indented less
    ("- ```\n  # Not an app\n\n", 0, True),
    # ...and a marker with no fence after it, or a fence with a backtick after it, opens none
    ("- text\n- `` ``` ``\n\n", 0, True), ("- ```x``` note\n\n", 0, True), ("- - -\n\n", 0, True),
])
def test_a_fence_opened_on_a_list_items_line_is_that_items_and_its_lines_are_code(between, bars_1_0, bar_has_a_section):
    between = between.replace("{end}", "")
    # where the lines show an example of Bar's review, Bar has its row and no section of its own (the probe's
    # file); else Bar's real section, whose 1.0 says Avoid, comes after them
    text = FENCES_FILE.format(between=between) if bar_has_a_section else FENCES_FILE.partition("{between}")[0] + between
    tf = trustfile.parse(text)
    assert tf.has_table and not tf.warnings and ("Bar" in tf.settings) == bar_has_a_section and list(tf.sections)[0] == "Foo"
    assert _bars_trust_of_1_0(text) == bars_1_0
    if not bar_has_a_section:
        assert list(tf.sections) == ["Foo"] and "# Bar" in tf.sections["Foo"] and "- Trust: 0" in tf.sections["Foo"]
    # the same lines ahead of the table hide nothing of it
    assert trustfile.parse(between + "\n" + text).has_table
    # a save of another app's review finds the sections the reader found: Foo's text, the example in it, is as it was
    saved = trustfile.set_review(text, "New", "https://github.com/example/new", ["foss"], 3, None, "Mine.")
    after = trustfile.parse(saved)
    assert not after.warnings and after.sections["Foo"] == tf.sections["Foo"] and after.sections["New"] == "Mine."
    assert _bars_trust_of_1_0(saved) == bars_1_0 and ("Bar" in after.settings) == bar_has_a_section
    import reqdocs
    assert ("A fence opened on a list item's own line (`- ` and the fence) is that item's: its lines are code to the line that closes it "
            "or to the item's end.") in " ".join(reqdocs.item("R10.3").split())


@pytest.mark.parametrize("line, app", [
    ("# Bar", "Bar"), (" # Bar", "Bar"), ("   # Bar", "Bar"), ("#\tBar", "Bar"), ("# Bar #", "Bar"), ("#  Bar  ##  ", "Bar"),
    ("# C#", "C#"), ("# Bar#", "Bar#"),           # a closing run of `#` has a space before it
    ("    # Bar", None),                          # indented four: code
    ("#\u00a0Bar", None), ("#Bar", None), ("#\u3000Bar", None), ("#\x0bBar", None),       # a space or a tab follows `#`
    ("# ", None), ("#", None), ("# ##", None),     # a heading with no text names no app
    ("## Bar", None), ("\\# Bar", None),
])
def test_a_heading_is_commonmarks_for_every_reader_and_writer_of_a_review_file(line, app):
    assert trustfile._app_heading(line) == app
    name = app or "Bar"
    text = FENCES_FILE.format(between="").replace("# Bar\n", line + "\n", 1).replace("| Bar |", f"| {name} |").replace("Bar[", name + "[")
    tf = trustfile.parse(text)
    # a line GitHub shows as a heading starts the app's section, and its review of 1.0 (Avoid) is read; any other
    # is text of the section before it, and the app has the table's value
    assert (name in tf.settings) == bool(app) and not tf.warnings
    row = {r.app: r for r in tf.rows}[name]
    assert trustfile.review_for(tf.settings.get(name, {}), {"trust": row.trust, "rating": row.rating, "tags": row.tags},
                                "1.0", "linux")["trust"] == (0 if app else 4)
    # the writer finds the section the reader found: a save of that app's review keeps Foo's section, and puts a
    # new section at the file's end where the line is no heading
    after = trustfile.parse(trustfile.set_review(text, name, row.source, ["foss"], 2, None, "Mine.", version="3.0"))
    assert after.sections["Foo"] == tf.sections["Foo"] and not after.warnings
    assert [v["v"] for v in after.settings[name]["_versions"]] == (["1.0", "2.0", "3.0"] if app else ["3.0"])
    # the headings of a section's parts go by the same rule
    part = trustfile.parse_section("Bar", "Text.\n\n ## Bar::Settings ##\n\n- Trust: 1\n\n##\u00a0Bar[1.0]\n\n   ### Bar[2.0]::Details\n")
    assert part[0]["verdict"] == {"trust": 1} and part[0]["versions"] == [] and any("names no review" in w for w in part[1])


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
@pytest.mark.parametrize("mark", ["", "\ufeff"], ids=["plain", "marked"])
def test_add_trusts_default_name_and_a_versions_note_are_read_by_the_files_own_line_rules(ending, mark):
    # P4-30: the title was taken with `re.M`, which knows the line feed alone, and no mark
    from appkata_core import catalog, sync
    text = mark + TRUSTS_FILE.replace("# A Trust", "# My reviews").replace("\n", ending)
    assert trustfile.title(text) == "My reviews"
    assert sync.trust_name("ssh://git@host.example/reviews.git", text) == "My reviews"
    assert sync.trust_name("ssh://git@host.example/reviews.git", mark + "```" + ending + "# code" + ending) == "reviews"
    # a note is a review's first line, which ends where the file's lines end and at no form feed or U+2028
    assert catalog._first_line("Works\x0cwell\u2028here." + ending + "More.") == "Works\x0cwell\u2028here."


def test_parsing_a_review_file_makes_nothing_per_line_but_the_line(tmp_path):
    """Pass 3 of #1096's review, P3-10: each line was an object with a dict of its own for its ending, about
    twenty times a plain line's memory, in the parse of a Trust's file, whose size nothing bounds. The bound
    here is three times what the lines' own list takes (8 bytes a line), far under an object a line (over 160)."""
    import tracemalloc
    count = 1_000_000
    text = TRUSTS_FILE + "\n" * count + "# Demo\n\nAvoid it.\n"
    tracemalloc.start()
    try:
        tf = trustfile.parse(text)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert [(r.app, r.trust) for r in tf.rows] == [("Demo", 0), ("Other", 4)] and tf.sections["Demo"] == "Avoid it."
    assert peak < 3 * 8 * count, f"{peak / count:.0f} bytes a line"
    assert all(type(l) is str for l in trustfile._lines(text[:200]))


# Pass 3 of #1096's review, P3-12. How it slipped past: the byte-for-byte harness compared the lines before the saved
# app's section, and the file's end only for the move, so what a save did inside the section it writes, and after
# it, was never compared. The class is "everything else is kept" held only outside the part that is rebuilt. The
# harness: a section with more in it than the review being saved (another review with a run of blank lines, blank
# lines before the next heading, blank lines at the file's end), each save held to the one change it was asked for.
SECTIONS = ("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n"
            "| Demo | https://github.com/example/demo | foss | 4 | 5 |\n| Next | https://github.com/example/next |  | 3 |  |\n\n"
            "# Demo\n\nGood.\n\n## Demo::Settings\n\n- Trust: 4\n- Rating: 5\n- Tags: foss\n\n"
            "## Demo[1.0]\n\nFirst.\n\n\n\nStill the first, after a run of blank lines.\n\n"
            "### Demo[1.0]::Settings\n\n- Trust: 4\n- Rating: 5\n- Tags: foss\n\n\n\n"
            "# Next\n\nFine.\n\n## Next::Settings\n\n- Trust: 3\n\n\n")


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_save_writes_only_its_own_review_and_keeps_every_other_line_of_the_apps_section(ending):
    text = SECTIONS.replace("\n", ending)
    demo, next_ = "https://github.com/example/demo", "https://github.com/example/next"
    # the app review, in a section that holds a version review too: that review's run of blank lines, and the blank
    # lines before the next app's heading, are as they were
    assert trustfile.set_review(text, "Demo", demo, ["foss"], 4, 5, "Good.") == text              # the same review: no byte changes
    assert trustfile.set_review(text, "Demo", demo, ["foss"], 4, 5, "Better.") == text.replace("Good.", "Better.")
    # the file's last review: the blank lines at the file's end stay
    assert trustfile.set_review(text, "Next", next_, [], 3, None, "Fine.") == text
    assert trustfile.set_review(text, "Next", next_, [], 3, None, "Fine too.") == text.replace("Fine.", "Fine too.")
    # a new version review goes after the other one, which is as it was, and before the blank lines the section ends with
    after = trustfile.set_review(text, "Demo", demo, ["foss"], 5, 5, "Second.", version="2.0")
    at, end = after.index("## Demo[2.0]"), after.index("# Next")
    assert after[:at] == text[:text.index(ending * 3 + "# Next")].replace("| foss | 4 | 5 |", "| foss | 5 | 5 |") + ending
    assert after[end:] == text[text.index("# Next"):] and after[at:end].endswith("- Tags: foss" + ending * 4)
    assert after[at:end].split(ending)[:3] == ["## Demo[2.0]", "", "Second."]
    # a review with no text and no verdict is its heading alone: no blank line is added after it
    assert trustfile.set_review("", "Solo", "https://github.com/example/solo", [], None, None, "").endswith("# Solo\n")
    added = trustfile.set_review(text, "Solo", "https://github.com/example/solo", [], None, None, "")
    assert added.endswith(ending * 3 + "# Solo" + ending) and added.startswith(text[:text.index("| Next |")])
    assert trustfile.set_review(added, "Solo", "https://github.com/example/solo", [], None, None, "") == added
    import reqdocs
    assert ("Everything else in the file is kept exactly as it was, byte for byte: each line's text and its line ending"
            in " ".join(reqdocs.item("R8.5").split()))


def test_the_moves_writer_keeps_a_crlf_file_with_no_final_newline_but_for_its_row_and_a_newline(tmp_path):
    """The owner's case (Dec 31): CRLF endings and no final newline, through the move as the application makes it."""
    from appkata_core import sync
    text = REVIEW_FILE.rstrip("\n").replace("\n", "\r\n")
    path = tmp_path / "AppKata.md"
    path.write_bytes(text.encode("utf-8"))
    assert sync.move_own_review(str(path), "https://github.com/example/demo", "https://github.com/example/demo-studio")
    assert path.read_bytes() == (text.replace("example/demo |", "example/demo-studio |") + "\r\n").encode("utf-8")


def test_summary_skips_badges_and_headings():
    md = """<p align="center"><img src="logo.png"></p>

# LocalSend

[![CI](https://github.com/x/y/actions/workflows/ci.yml/badge.svg)](x) [![Translate](https://hosted.weblate.org/widgets/x.svg)](y)

LocalSend is a free, open-source app that allows you to securely share files and messages with nearby
devices over your local network **without needing an internet connection**.

## Install
"""
    s = metadata.summary(md)
    assert s.startswith("LocalSend is a free, open-source app") and "without needing an internet connection" in s
    assert "**" not in s


# CR1 #283: a block of the README was judged by its first line and skipped whole, so a description written right
# under its heading, with no blank line between, was lost, and the summary became whatever prose came next (the
# install instructions). How it slipped past: the one README a test read had a blank line after every heading.
# The class is a block judged by its first line. So each kind of line R3.4.1 skips opens a block here, with the
# prose right under it.
ABOUT = "MyApp is a small tool that renames photographs by their date."
INSTALL = "Download the AppImage from the releases page and make it executable first."


@pytest.mark.parametrize("opens", [
    "# MyApp", "## MyApp ##", "#", "MyApp\n=====", "MyApp\n-----", "![logo](art/logo.png)", "[![CI](https://ci.example/badge.svg)](https://ci.example)",
    '<p align="center">\n<img src="art/logo.png" width="120">\n</p>', "<h1>MyApp</h1>", '<div align="center"><img src="logo.png"></div>',
    "# MyApp\n![logo](art/logo.png)\n[![CI](https://ci.example/badge.svg)](https://ci.example) ![v](https://img.shields.io/v.svg)",
    "<!-- a comment -->\n# MyApp",
], ids=["heading", "closed-heading", "empty-heading", "setext-heading", "setext-subheading", "image", "badge", "html-lines", "html-heading",
        "html-image", "heading-image-badges", "comment-and-heading"])
def test_the_prose_right_under_a_heading_an_image_or_html_is_the_summary(opens):
    assert metadata.summary(f"{opens}\n{ABOUT}\n\n## Install\n\n{INSTALL}\n") == ABOUT
    assert metadata.summary(f"{opens}\n\n{ABOUT}\n\n## Install\n\n{INSTALL}\n") == ABOUT            # as with a blank line between
    assert metadata.summary(f"{opens}\n", "the fallback") == "the fallback"                          # and nothing under it is no summary


def test_what_isnt_prose_is_still_no_summary():
    import reqdocs
    for block in ("- one of a list of features that the tool has\n- another one", "> a quotation of some length from somewhere else",
                  "| a | table |\n|---|---|\n| of some | length here |", "1. the first step of the installation",
                  '<p align="center">A tagline inside a paragraph element of its own</p>',
                  "[Docs](https://x) · [Install](https://y) · [Chat](https://z)", "# MyApp\n- a list right under the heading, of features"):
        assert metadata.summary(f"{block}\n\n{ABOUT}\n") == ABOUT, block
    said = " ".join(reqdocs.item("R3.4.1").split())
    assert "A heading, an image or an HTML-only line that opens a paragraph is passed over, and the prose under it counts" in said
    assert "If there isn't one, the summary is the metainfo's summary (R3.2.1), then the forge's project description." in said


# PR #1096's review, P1-7: R3.3 says a README image is judged by its name, and the words were looked
# for in its whole address: a project, an owner or a folder named with one of them left every image
# out, or put every image first. How it slipped past: every address a test gave was a bare path of
# two parts. The class is a rule about a file's name run over an address: each address here has the
# words in its host, owner, project, folder and query, where they must not count.
@pytest.mark.parametrize("address, a_candidate", [
    ("https://raw.githubusercontent.com/acme/graph-editor/main/docs/screenshot.png", True),
    ("https://codeberg.org/acme/photograph/raw/main/docs/window.png", True),
    ("https://gitlab.com/sponsorship-tools/app/-/raw/main/shot.png", True),
    ("https://git.example.org/backers/chart-counter/raw/main/window.png?logo=1#icon", True),
    ("docs/architecture/screenshot.png", True), ("docs/diagrams/window.png", True), ("icons/window.png", True),
    ("docs/screenshot-with-icons.png", True), ("docs/photograph.png", True), ("docs/telegraph%2Dwindow.png", True),
    ("docs/iconic.png", True), ("docs/logotype-free.png", True),
    ("docs/architecture-diagram.png", False), ("art/logo.png", False), ("art/Logo_512.PNG", False), ("art/AppIcon.png", False),
    ("assets/app-icon.svg", False), ("docs/dependency-graph.png", False), ("docs/graphs.png", False), ("art/icons.png", False),
    ("docs/class%20hierarchy.png", False), ("a/sponsors.svg", False), ("a/backer-list.png", False), ("a/favicon.png", False),
    ("a/user-avatar.png", False), ("docs/flowchart.png", False), ("docs/download-chart.png", False), ("a/visit_counter.png?x=shot", False),
])
def test_a_readme_image_is_judged_by_its_files_name_not_its_address(address, a_candidate):
    assert metadata.readme_images(f"# W\n\n![x]({address})\n") == ([address] if a_candidate else [])


# Pass 2 of #1096's review, P2-10: P1-7's fix read the logo and diagram words in the file's name, and the badge test
# beside it still read the whole address, with names among its entries that projects have too. The class is the
# same one, a rule about a file's name (or a service) run over an address, and the harness the same: each address
# has a badge word in its owner, project or folder, where it must not count, and each real badge has it in its
# host or its file's name, where it does.
@pytest.mark.parametrize("address", [
    "https://raw.githubusercontent.com/WeblateOrg/weblate/main/docs/images/screenshot.png",
    "https://raw.githubusercontent.com/badges/shields/master/frontend/static/img/screenshot.png",
    "https://raw.githubusercontent.com/star-history/star-history/main/shot.png",
    "https://raw.githubusercontent.com/repology/repology-webapp/master/docs/screenshot.png",
    "https://github.com/acme/visitor-log/raw/main/docs/screenshot.png", "https://codeberg.org/acme/ko-fi-helper/raw/main/shot.png",
    "https://github.com/acme/tool/raw/main/docs/badges/screenshot.png", "docs/badges/screenshot.png", "buttons/window.png",
    "https://gitlab.com/acme/translate.tool/-/raw/main/shot.png", "https://github.com/acme/get-it-on-time/raw/main/window.png",
    "https://git.example.org/circleci/codecov-viewer/raw/main/screenshot.png?badge=1#visitor",
])
def test_a_readme_image_is_a_badge_by_its_service_or_its_files_name_never_by_its_project_or_folder(address):
    assert metadata.readme_images(f"# W\n\n![x]({address})\n") == [address]


@pytest.mark.parametrize("address", [
    "https://img.shields.io/github/v/release/o/r", "https://github.com/o/r/actions/workflows/ci.yml/badge.svg", "https://github.com/o/r/workflows/CI/badge.svg?branch=main",
    "https://api.travis-ci.org/o/r.svg", "https://circleci.com/gh/o/r.svg?style=svg", "https://coveralls.io/repos/github/o/r/badge.svg",
    "https://sonarcloud.io/api/project_badges/measure?project=x&metric=alert_status", "https://ci.appveyor.com/api/projects/status/abc?svg=true",
    "https://www.bestpractices.dev/projects/1/badge", "https://github-readme-stats.vercel.app/api?username=o", "https://contrib.rocks/image?repo=o/r",
    "https://liberapay.com/assets/widgets/donate.svg", "https://ko-fi.com/img/githubbutton_sm.svg", "https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png",
    "https://opencollective.com/o/backers.svg?width=890", "https://repology.org/badge/vertical-allrepos/r.svg", "https://hosted.weblate.org/widget/r/svg-badge.svg",
    "https://translate.example.org/widgets/r/-/multi-auto.svg", "https://snapcraft.io/static/images/badges/en/snap-store-black.svg",
    "https://f-droid.org/badge/get-it-on.png", "https://fdroid.gitlab.io/artwork/badge/get-it-on.png", "https://flathub.org/assets/badges/flathub-badge-en.png",
    "https://www.herokucdn.com/deploy/button.svg", "https://www.netlify.com/img/deploy/button.svg", "https://vercel.com/button",
    "https://visitor-badge.laobi.icu/badge?page_id=o.r", "https://hits.seeyoufarm.com/api/count/incr/badge.svg?url=x", "https://badge.fury.io/py/tool.svg",
    "art/get-it-on-flathub.png", "docs/download-on-the-app-store.svg", "art/build-badge.svg", "art/Badges.png", "assets/deploy.svg", "a/visitors.svg",
    # the badges a service routes by a folder of its path, with no badge word in its host or its file's name (P3-14)
    "https://gitlab.com/o/r/badges/main/pipeline.svg", "https://gitlab.com/o/r/badges/main/coverage.svg", "https://gitlab.com/o/r/-/badges/release.svg",
    "https://gitlab.gnome.org/GNOME/r/badges/main/pipeline.svg", "https://ci.codeberg.org/api/badges/123/status.svg",
    "https://cloud.drone.io/api/badges/o/r/status.svg", "https://zenodo.org/badge/DOI/10.5281/zenodo.1234.svg", "https://zenodo.org/badge/123456.svg",
    "https://app.codacy.com/project/badge/Grade/0123abcd", "https://api.codeclimate.com/v1/badges/0123abcd/maintainability",
    "https://developer.apple.com/assets/elements/badges/download-on-the-app-store.svg",
    "https://developer.microsoft.com/store/badges/images/English_get-it-from-MS.png", "https://gitpod.io/button/open-in-gitpod.svg",
    "https://acme.github.io/app/badges/ui.png",
    # a CI status badge with no image extension and no badge word, and two more services' (P3-29)
    "https://dev.azure.com/org/project/_apis/build/status/pipeline?branchName=main",
    "https://org.visualstudio.com/project/_apis/build/status/pipeline", "https://builds.sr.ht/~o/r/commits/main/.build.yml.svg",
    "https://deps.rs/repo/github/o/r/status.svg", "https://badges.gitter.im/o/r.svg", "https://raster.shields.io/github/stars/o/r.png",
    "https://github-readme-streak-stats.herokuapp.com/?user=o", "https://api.visitorbadge.io/api/visitors?path=o%2Fr",
    # three that round 3's anchoring, and "no image extension needed", had let through (pass 4, P4-14): Discord's
    # badge service under its two hosts, Microsoft's Deploy to Azure button, and Azure Pipelines' pipeline in a folder
    "https://dcbadge.vercel.app/api/server/abcDEF", "https://dcbadge.limes.pink/api/server/abcDEF?style=flat",
    "https://aka.ms/deploytoazurebutton", "https://dev.azure.com/azfunc/public/_apis/build/status%2Fazure%2Fcore-tools?branchName=main",
    # a badge folder named with the word as one of its words: SonarQube's, on a server of one's own and on SonarCloud (P4-13)
    "https://sonar.example.org/api/project_badges/measure?project=acme_app&metric=coverage",
    "https://sonarcloud.io/images/project_badges/sonarcloud-white.svg", "https://ci.example.org/status-badges/main.svg",
    # GitLab's badges of a group, a project and a branch named as a forge's file address is told (P4-15), and a
    # service's badge under a site's `media` folder
    "https://gitlab.com/media/player/badges/main/pipeline.svg", "https://gitlab.example.org/acme/raw/badges/main/coverage.svg",
    "https://gitlab.com/acme/app/badges/media/pipeline.svg", "https://status.example.org/media/badges/up.svg",
    "https://gitlab.com/acme/blob/badges/raw/pipeline.svg",
    # ...and of a project named so under a subgroup, where GitLab's older address of a file is read at any depth (pass 5, P5-9)
    "https://gitlab.com/group/imaging/raw/badges/main/pipeline.svg", "https://gitlab.com/group/sub/blob/badges/main/coverage.svg",
    "https://gitlab.com/group/sub/raw/-/badges/release.svg",
    # services with an image ending that were off the list (pass 4's question 7: A), each as a real README writes it:
    # Cirrus CI (filiph/hn_app), FOSSA (d2-projects/d2-admin), JOSS (greta-dev/greta), PayPal's donate button
    # (alongubkin/phonertc), Discord's widget (mangos/MaNGOS, Orama-Interactive/Pixelorama), DigitalOcean's deploy
    # button (Mintplex-Labs/anything-llm) and the Microsoft Store's badge (TranslucentTB/TranslucentTB)
    "https://api.cirrus-ci.com/github/filiph/hn_app.svg",
    "https://app.fossa.com/api/projects/git%2Bgithub.com%2Fd2-projects%2Fd2-admin.svg?type=large",
    "https://joss.theoj.org/papers/10.21105/joss.01601/status.svg", "https://www.paypalobjects.com/en_US/i/btn/btn_donate_LG.gif",
    "https://discord.com/api/guilds/286167585270005763/widget.png?style=banner2", "https://discord.com/api/guilds/645793202393186339/embed.png",
    "https://discordapp.com/api/guilds/286167585270005763/widget.png", "https://www.deploytodo.com/do-btn-blue.svg",
    "https://get.microsoft.com/images/en-us%20dark.svg",
    # ...and the Store badge's other address, as he55/DreamScene2's README writes it (pass 5, P5-10)
    "https://getbadgecdn.azureedge.net/images/English_L.png",
])
def test_a_badge_in_a_readme_is_none_of_its_images(address):
    assert metadata.readme_images(f"# W\n\n![x]({address})\n", hero=False) == []


# Pass 3 of #1096's review, P3-15 and P3-14's caveat. How they slipped past: P2-10's harness put a badge word in the
# owner, project and folder of a path, and never in the one part of a host that is a project's or an owner's name
# too, its first label on a pages host; and its real badges all had the word in their host or file's name. The
# class is still a rule about a service run over an address: each address here has a badge word where a project's
# own name or folder is.
@pytest.mark.parametrize("address", [
    "https://shieldsup.gitlab.io/app/shot.png", "https://badgerteam.github.io/app/window.png", "https://visitor-log.readthedocs.io/en/latest/_images/main.png",
    "https://weblate.org/static/img/window.png", "https://badges.github.io/app/window.png", "https://hits.pages.dev/window.png",
    "https://translate.codeberg.page/app/window.png", "https://docs.weblate.org/en/latest/_images/window.png",
    "https://myshields.example.org/window.png", "https://visitor.example.org/window.png", "https://github-readme-app.example.org/window.png",
    # a project's own pages, a badge folder of its own with a screenshot in it; and a forge's file addresses
    "https://acme.github.io/app/badges/screenshot.png", "https://example.org/docs/buttons/preview-main.png",
    "https://gitlab.com/badges/app/-/raw/main/window.png", "https://github.com/acme/buttons/blob/main/window.png?raw=true",
    "https://codeberg.org/acme/badge/media/branch/main/window.png", "https://raw.githubusercontent.com/acme/app/main/docs/button/window.png",
    "https://dev.azure.com/org/project/_git/repo?path=/docs/window.png",
    # a folder that only holds the letters of a badge word is none (P4-13's rule is a whole word of the folder's name)
    "https://example.org/docs/buttonsmith/window.png", "https://example.org/badger/window.png",
    # GitHub's older address of a repository's file (P4-32), each forge's form, and the CDNs' copies of a repository's
    # files (pass 4's question 6: B)
    "https://raw.github.com/acme/app/master/docs/buttons/window.png", "https://bitbucket.org/acme/app/raw/main/docs/buttons/window.png",
    "https://gitlab.com/group/sub/app/-/blob/main/docs/badges/window.png", "https://codeberg.org/acme/app/raw/branch/main/buttons/window.png",
    "https://git.example.org/acme/app/src/commit/0123abcd/docs/badges/window.png",
    "https://cdn.jsdelivr.net/gh/acme/app@main/docs/buttons/window.png", "https://raw.githack.com/acme/app/main/docs/buttons/window.png",
    "https://rawcdn.githack.com/acme/app/0123abcd/docs/badges/window.png", "https://cdn.statically.io/gh/acme/app/main/buttons/window.png",
    # the other hosts and forms of the same services, and GitHub's address of a file kept in Git LFS (pass 5, P5-9)
    "https://media.githubusercontent.com/media/acme/app/refs/heads/main/static/buttons/typical.png",
    "https://fastly.jsdelivr.net/gh/acme/app@main/docs/buttons/window.png", "https://gcore.jsdelivr.net/gh/acme/app@main/badges/window.png",
    "https://cdn.statically.io/gl/acme/app@main/buttons/window.png", "https://cdn.statically.io/bb/acme/app@main/buttons/window.png",
    "https://glcdn.githack.com/group/sub/app/raw/main/docs/buttons/window.png", "https://gl.githack.com/acme/app/-/raw/main/buttons/window.png",
    "https://bbcdn.githack.com/acme/app/raw/0123abcd/badges/window.png", "https://gitlab.com/group/sub/app/raw/main/docs/badges/window.png",
    # a project or an owner named with a badge word, in the path of its own pages and of its forge's uploads (P5-8)
    "https://acme.github.io/vue-buttons/window.png", "https://acme.github.io/badge-maker/img/window.png",
    "https://github.com/acme/vue-buttons/assets/1234/0a1b2c3d-0000-4000-8000-000000000000",
    "https://github.com/badge-team/app/assets/1234/0a1b2c3d-0000-4000-8000-000000000000", "https://www.gitlab.com/acme/status-badges/uploads/0123abcd/window.png",
    "https://codeberg.org/badges/buttons/attachments/0a1b2c3d-0000-4000-8000-000000000000",
    # ...and an image of the same hosts that is none of their badge routes
    "https://discord.com/assets/window.png", "https://www.paypalobjects.com/webstatic/window.png", "https://microsoft.com/images/window.png",
])
def test_a_readme_image_is_no_badge_for_its_hosts_first_label_on_a_pages_host_or_a_folder_of_a_repository(address):
    assert metadata.readme_images(f"# W\n\n![x]({address})\n") == [address]
    import reqdocs
    said = " ".join(reqdocs.item("R3.3").split())
    assert ("A badge is one whose address is a badge service's own (by its host, or its host and a part of its path: AppKata keeps a list "
            "of such services, and takes a host whose first label is `badge`, `badges`, `hits`, `translate` or `bestpractices`, or has "
            "`badge` or `badges` as a part between hyphens, for one, unless the host is one where the first label is a project's or an "
            "owner's name: `github.io`, `gitlab.io`, `readthedocs.io`, `netlify.app`, `pages.dev` or `codeberg.page`); or one with a folder "
            "in its path that is named `badge`, `badges`, `button` or `buttons`, or has one of them as a whole word of its name "
            "(`project_badges`), where the folder comes after the parts of the path that name an owner or a project (the first part on "
            "one of those hosts; the first two on `github.com`, `gitlab.com`, `codeberg.org`, `bitbucket.org` and the Source's own host), "
            "the address is no file of a repository (a relative address, a forge's address of a file, GitLab's own pipeline, coverage "
            "and release badges excepted, or a copy of a repository's file on jsDelivr, githack or Statically) and the file's name has "
            "none of `screen`, `shot`, `preview`, `demo` and `showcase`; or one whose file is named like one (`badge`, `button` or "
            "`visitor`, or their plurals, as a whole word of the name, `get-it-on`, `download-on`, `deploy.svg`).") in said


# Pass 5 of #1096's review, P5-8. How it slipped past: P4-13's harness put a badge word in a folder of a service's
# path, and P2-10's had put one in an owner's and a project's name only on addresses of a repository's file, which
# the folder rule excuses anyway. The class is P3-15's, a part of an address that is somebody's name read as a
# service's word, one place on: in the path. The harness: the word in the owner's and the project's place on each
# kind of host where a path starts with them, with the folder right after them still counted.
def test_an_owners_or_a_projects_name_in_a_path_is_no_badge_folder_and_the_folder_after_it_is():
    badge = lambda address, **how: metadata.readme_images(f"# W\n\n![x]({address})\n", hero=False, **how) == []
    for host in ("github.com", "gitlab.com", "codeberg.org", "bitbucket.org", "www.github.com"):
        assert not badge(f"https://{host}/badge-team/vue-buttons/uploads/window.png")
        assert badge(f"https://{host}/acme/app/badges/window.png") and badge(f"https://{host}/acme/app/status-badges/main.svg")
    for host in ("github.io", "gitlab.io", "readthedocs.io", "netlify.app", "pages.dev", "codeberg.page"):
        assert not badge(f"https://acme.{host}/vue-buttons/window.png") and badge(f"https://acme.{host}/app/buttons/window.png")
    # the Source's own host is a forge's, where the Sync says which it is; no other host's path starts with a name
    mine = "https://git.example.org/acme/vue-buttons/attachments/0a1b2c3d-0000-4000-8000-000000000000"
    assert badge(mine) and not badge(mine, forge="git.example.org") and not badge(mine, forge="Git.Example.org")
    assert badge("https://git.example.org/acme/app/badges/main/pipeline.svg", forge="git.example.org")
    # the two edges the code's comment names, held as they are
    assert not badge("https://acme.github.io/buttons/window.png") and badge("https://gitlab.com/group/sub/badge-maker/uploads/0123abcd/window.png")


# Pass 4 of #1096's review, P4-16 and P4-31. How they slipped past: round 3's test quoted R3.3's sentence, which
# holds the sentence to the document and nothing to the code, and the sentence was written from the finding's
# cases where the code had been written wider (two more first labels, five more pages hosts) and, for the folder
# rule's exception, narrower (the five words, where "named like a screenshot" two lines on also counts a `ui` or
# `app` prefix). The class: a requirement and its code each held by tests of their own. The harness: every host
# label, pages host and screenshot word the sentence names, read from the sentence and run through the code, and
# the code's own lists held to it.
def test_r3_3s_sentence_on_badges_names_what_the_code_takes_for_one():
    import reqdocs
    said = " ".join(reqdocs.item("R3.3").split())
    sentence = said[said.index("A badge is one whose address"):said.index("or one whose file is named like one")]
    labels, pages, rest = sentence.partition("unless the host is one")[0], sentence.partition("unless the host is one")[2].partition(");")[0], \
        sentence.partition(");")[2]
    named = lambda text: set(re.findall(r"`([^`]+)`", text))
    assert named(labels) == metadata._BADGE_LABELS | metadata._BADGE_LABEL
    assert {host.replace(".", "\\.") for host in named(pages)} == set(metadata._PAGES_HOST.pattern[3:-2].split("|"))
    assert named(rest.partition("where the folder")[0]) == metadata._BADGE_FOLDERS | {"project_badges"}
    assert named(rest.partition("the file's name has none of")[2]) == set(metadata._A_SCREENSHOT.pattern.split("|"))
    badge = lambda address: metadata.readme_images(f"# W\n\n![x]({address})\n", hero=False) == []
    # The sentence's other lists, which nothing held to the code (pass 5 of #1096's review, P5-12; P5-9 is the first
    # of them drifting): the hosts where a path starts with an owner and a project, the addresses of a repository's
    # file, each service named run through the code under a `buttons` folder, and the words of a badge's file name.
    assert named(rest.partition("where the folder")[2].partition("the address is no file")[0]) == metadata._FORGE_HOSTS
    files = rest.partition("the address is no file of a repository (")[2].partition(")")[0]
    assert files == ("a relative address, a forge's address of a file, GitLab's own pipeline, coverage and release badges excepted, or a "
                     "copy of a repository's file on jsDelivr, githack or Statically")
    copies = {"jsDelivr": ["cdn.jsdelivr.net/gh/acme/app@main", "fastly.jsdelivr.net/gh/acme/app@main"],
              "githack": ["raw.githack.com/acme/app/main", "rawcdn.githack.com/acme/app/0123abcd", "gl.githack.com/acme/app/-/raw/main",
                          "bb.githack.com/acme/app/raw/main"],
              "Statically": ["cdn.statically.io/gh/acme/app/main", "cdn.statically.io/gl/acme/app/main", "cdn.statically.io/bb/acme/app/main"]}
    assert set(re.findall(r"[A-Za-z]+", files.partition("on ")[2])) - {"or"} == set(copies)
    for service, places in copies.items():
        for place in places:
            assert not badge(f"https://{place}/buttons/window.png"), place
            assert metadata._A_CDNS_COPY.search(place + "/") and badge(f"https://{place.split('/')[0]}.example.org/buttons/window.png"), place
    for place in ("github.com/acme/app/raw/main", "github.com/acme/app/blob/main", "gitlab.com/g/s/app/-/raw/main", "gitlab.com/g/s/app/raw/main",
                  "codeberg.org/acme/app/media/branch/main", "git.example.org/acme/app/src/commit/0123abcd", "raw.githubusercontent.com/acme/app/main",
                  "raw.github.com/acme/app/main", "media.githubusercontent.com/media/acme/app/main"):
        assert not badge(f"https://{place}/docs/buttons/window.png"), place
    assert not badge("docs/buttons/window.png")             # a relative address
    for route in ("badges/main/pipeline.svg", "badges/main/coverage.svg", "-/badges/release.svg"):       # GitLab's own, excepted
        assert badge(f"https://gitlab.example.org/g/s/raw/{route}") and badge(f"https://gitlab.com/g/s/app/{route}")
    words = said[said.index("or one whose file is named like one"):].partition(")")[0]
    assert named(words.partition(", or their plurals")[0]) | {w + "s" for w in named(words.partition(", or their plurals")[0])} == metadata._BADGE_WORDS
    names = named(words.partition("as a whole word of the name,")[2])
    assert names == {"get-it-on", "download-on", "deploy.svg"} == {part.strip("^$").replace("\\", "") for part in metadata._BADGE_NAME.pattern.split("|")}
    for word in metadata._BADGE_WORDS:
        assert badge(f"art/build-{word}.svg") and badge(f"https://example.org/art/{word.capitalize()}.png") and not badge(f"art/{word}ish.png")
    for name in names:
        assert badge(f"art/{name if '.' in name else name + '-flathub.png'}")
    # "a whole word of its name" is one rule for a folder and a file: split at what is no letter, and at a capital
    for name in ("projectBadges", "project_badges", "status-badges", "Badges", "badges.v2"):
        assert badge(f"https://example.org/{name}/window.png") and badge(f"https://example.org/img/{name}.svg"), name
    assert not badge("https://example.org/badger/window.png") and not badge("https://example.org/img/badger.svg")
    for label in metadata._BADGE_LABELS | metadata._BADGE_LABEL:
        assert badge(f"https://{label}.example.org/window.png")
        for host in named(pages):           # ...but for a host where that label is a project's or an owner's name
            assert not badge(f"https://{label}.{host}/window.png")
    assert badge("https://visitor-badges.example.org/window.png") and badge("https://my-badge-maker.example.org/window.png")
    assert not badge("https://acme.vercel.app/window.png") and not badge("https://mybadges.example.org/window.png")
    # the folder rule's exception is the five words, and no `ui` or `app` prefix: a store's button under a `buttons`
    # folder is a badge (P4-31), and a screenshot there is an image
    for word in metadata._A_SCREENSHOT.pattern.split("|"):
        assert not badge(f"https://example.org/buttons/main-{word}.png")
    for name in ("app-main.png", "ui-main.png", "app-store.svg", "app.dark.png"):
        assert badge(f"https://example.org/buttons/{name}")


def test_a_readme_image_comes_first_by_its_files_name_alone():
    base = "https://raw.githubusercontent.com/acme/my-app-preview/main/"       # a project named like a screenshot ranks nothing
    md = "".join(f"![x]({base}{p})\n" for p in ("art/window.png", "demo/second.png", "docs/main-screen.png", "app.demo/other.jpg", "a/ui-dark.png",
                                                 "a/app_main.webp", "a/shot.svg"))
    assert metadata.readme_images(md) == [base + p for p in ("docs/main-screen.png", "a/ui-dark.png", "a/app_main.webp", "a/shot.svg",
                                                             "art/window.png", "demo/second.png", "app.demo/other.jpg")]


def test_icon_and_images():
    paths = ["assets/img/logo-32.png", "assets/img/logo-512.png", "assets/img/logo.svg", "test/fixtures/icon.png",
             "docs/screenshot-main.png", "linux/data/org.app.metainfo.xml", "assets/icons/tray-symbolic.svg"]
    c = metadata.icon_candidates(paths, "App")
    assert c[0] == "assets/img/logo.svg" and "test/fixtures/icon.png" not in c
    assert c.index("assets/img/logo-512.png") < c.index("assets/img/logo-32.png")
    assert metadata.hero_candidates(paths) == ["docs/screenshot-main.png"]
    assert metadata.metainfo_paths(paths) == ["linux/data/org.app.metainfo.xml"]
    md = "![badge](https://img.shields.io/x.svg) ![shot](docs/shot.png) <img src='https://e.com/a.jpg'>"
    assert metadata.readme_images(md) == ["docs/shot.png", "https://e.com/a.jpg"]
    assert metadata.resolve("../img/a.png", "https://raw/x/main", "docs") == "https://raw/x/main/img/a.png"


def test_metainfo():
    xml = """<?xml version="1.0"?><component type="desktop-application"><id>org.localsend.app</id>
    <developer id="org.localsend"><name>The LocalSend Team</name></developer>
    <name>LocalSend</name><name xml:lang="de">LokalSend</name><summary>Share files</summary>
    <screenshots><screenshot type="default"><image>https://e.com/s1.png</image></screenshot></screenshots></component>"""
    m = metadata.parse_metainfo(xml)
    assert m["name"] == "LocalSend" and m["summary"] == "Share files" and m["screenshot"] == "https://e.com/s1.png"


# CR1 #291: a metainfo template (`.metainfo.xml.in`) was read like a finished file, and its
# placeholders stored: `@NAME@` as the app's name, `@app-id@` as its AppStream ID, which then links
# no Flatpak or package (R16.1.3). The guard that was there looked for "@@", which no build system
# writes, and only in the name. How it slipped past: the one test of a placeholder used "@@APP_NAME@@",
# the form the guard was written for. The class is a value taken from a file that is another
# program's input. So every form a build fills in is tried on every value a Sync keeps.
@pytest.mark.parametrize("held", ["@NAME@", "@app-id@", "@APP_ID@", "@PROJECT_NAME@", "@@APP_NAME@@", "{{ name }}", "{{app.id}}",
                                  "org.acme.@APP@", "Widget @VERSION@", "@a.b_c-d@", "{{}}"])
def test_a_templates_placeholder_is_no_name_summary_or_id(held):
    for tag in ("id", "name", "summary"):
        others = {"id": "org.acme.Widget", "name": "Widget", "summary": "Boxes for your files", tag: held}
        xml = "<component>" + "".join(f"<{t}>{v}</{t}>" for t, v in others.items()) + f'<{tag} xml:lang="de">Übersetzt</{tag}></component>'
        assert metadata.parse_metainfo(xml) == {**others, tag: ""}, (tag, held)


def test_a_value_that_only_looks_like_a_placeholder_is_kept():
    for value in ("Chat with @alice and @bob", "user@example.org", "a@b", "@", "@@", "{ name }", "{{ unclosed", "50% @ 20 fps", "@ @"):
        assert metadata.parse_metainfo(f"<component><name>{value}</name></component>")["name"] == value, value


def test_a_finished_metainfo_is_read_before_a_template():
    paths = ["data/org.acme.Widget.metainfo.xml.in", "data/org.acme.Widget.appdata.xml.IN", "build/org.acme.Widget.metainfo.xml",
             "data/widget.appdata.xml", "tests/data/x.metainfo.xml", "README.md"]
    assert metadata.metainfo_paths(paths) == ["build/org.acme.Widget.metainfo.xml", "data/widget.appdata.xml",
                                              "data/org.acme.Widget.metainfo.xml.in", "data/org.acme.Widget.appdata.xml.IN"]


# CR1 #282: R3.3's "the first AppStream screenshot" was the last one wherever none is marked the default, and
# "the first non-badge image in the README" left out every address with no image extension, which is what the
# images GitHub itself hosts for a README have. How it slipped past: the one metainfo a test read had one
# screenshot, marked default, and every README image a test named ended in .png or .jpg. The class is a list
# read with one entry, and an address judged by its ending. So the lists here have several entries in each
# order, and the addresses every ending.
@pytest.mark.parametrize("marks, taken", [
    ((None, None, None), 1), ((None, "default", None), 2), ((None, None, "default"), 3), (("default", None, None), 1),
    (("extra", "extra", "extra"), 1), (("default", "default", None), 1),
])
def test_the_hero_is_the_first_appstream_screenshot_unless_a_later_one_is_the_default(marks, taken):
    shots = "".join('<screenshot%s><caption>No. %d</caption><image type="thumbnail">https://b.example/t%d.png</image>'
                    '<image>https://b.example/%d.png</image></screenshot>' % (' type="%s"' % m if m else "", n, n, n) for n, m in enumerate(marks, 1))
    got = metadata.parse_metainfo(f"<component><id>b</id><screenshots>{shots}</screenshots></component>")
    assert got["screenshot"] == f"https://b.example/{taken}.png"
    assert "screenshot" not in metadata.parse_metainfo("<component><screenshots><screenshot><image type='thumbnail'>https://b.example/t.png</image></screenshot></screenshots></component>")


def test_a_readme_image_needs_no_image_extension_and_a_badge_is_none_with_or_without_one():
    import reqdocs
    hosted = "https://github.com/user-attachments/assets/1234-abcd"
    md = (f"# Tool\n\n[![CI](https://github.com/o/r/actions/workflows/ci.yml/badge.svg)](x) ![v](https://img.shields.io/github/v/release/o/r)\n"
          f"![downloads](https://poser.pugx.org/o/r/downloads) ![pepy](https://static.pepy.tech/personalized-badge/tool?period=total)\n"
          f"![](https://badgen.net/npm/v/tool) ![Go Report](https://goreportcard.com/badge/github.com/o/r) ![hits](https://hits.sh/github.com/o/r.svg)\n"
          f"![codecov](https://codecov.io/gh/o/r/graph/badge.svg?token=X) ![](https://api.reuse.software/badge/github.com/o/r)\n\n"
          f"![the window]({hosted})\n\n<img src=\"https://private-user-images.githubusercontent.com/1/2-3.png?jwt=abc\">\n"
          f"![video](docs/demo.mp4) ![doc](manual.pdf) ![page](docs/index.html) ![plain](docs/window)\n")
    assert metadata.readme_images(md) == [hosted, "docs/window", "https://private-user-images.githubusercontent.com/1/2-3.png?jwt=abc"]
    # PR #1096's review, P1-6: the charts and counters READMEs embed by an address with no extension answer an SVG,
    # and were the hero of a project with no screenshot once such an address could be one
    drawn = ("# W\n\n![logo](art/logo.png)\n\nWidget does things.\n\n![Star History](https://api.star-history.com/svg?repos=acme/w&type=Date)\n"
             "![views](https://komarev.com/ghpvc/?username=acme) ![](https://starchart.cc/acme/w.svg) ![](https://repobeats.axiom.co/api/embed/abc.svg)\n"
             "![](https://profile-counter.glitch.me/acme/count.svg) ![](https://example.org/acme/w/stats/downloads-chart) ![](docs/visit-counter)\n")
    assert metadata.readme_images(drawn) == []
    assert metadata.readme_images(drawn, hero=False) == ["art/logo.png", "https://example.org/acme/w/stats/downloads-chart", "docs/visit-counter"]
    # R3.3 item 5, as the owner decided it (2026-11-24): the order the code has
    md = ("<img src='pics/zeta.png'> ![a](art/alpha.png) ![logo](art/logo.png) ![i](assets/app-icon.svg) ![d](docs/architecture-diagram.png)\n"
          "![s](docs/screenshot-main.png) ![b](docs/beta.jpg) <img src=\"docs/preview.webp\"> ![vector](docs/screenshot.svg) ![g](docs/dependency-graph.png)")
    assert metadata.readme_images(md) == ["docs/screenshot-main.png", "docs/preview.webp", "docs/screenshot.svg", "art/alpha.png", "docs/beta.jpg", "pics/zeta.png"]
    assert metadata.readme_images(md, hero=False)[:4] == ["art/alpha.png", "art/logo.png", "assets/app-icon.svg", "docs/architecture-diagram.png"]
    # P2-11 of #1096's review: the exception's words are the five, and `ui-` and `app-` are of the order alone, so an
    # app's icon or logo is no hero for being named after the app (R3.3 read the other way, by its one definition)
    assert metadata.readme_images("![a](assets/app-icon.png) ![b](app_logo.png) ![c](ui-logo.png) ![d](art/demo-logo.png) ![e](app-window.png)") == [
        "art/demo-logo.png", "app-window.png"]
    said = " ".join(reqdocs.item("R3.3").split())
    for words in ("2. The first AppStream screenshot, or the one marked as the default.",
                  "Markdown images (`![…](…)`) come before HTML ones (`<img>`)",
                  "named like a logo, an icon, an avatar, a sponsor's, a diagram, a chart or a counter (the word is a whole word of the name) are left out",
                  "named like a screenshot", "Each is judged by its file's name, the last part of its address, and never by the project's name or a folder's",
                  "are left out, unless `screen`, `shot`, `preview`, `demo` or `showcase` is in the name too (`screenshot-with-icons.png`)",
                  "those named like a screenshot (one of those five anywhere in the name, or `ui` or `app` before a `-`, `_` or `.`) come first",
                  "come first", "that is no badge, nor a chart or a counter a service draws",
                  "the first three are tried", "needs no image extension"):
        assert words in said, words


def test_a_template_of_a_template_is_a_metainfo_too():
    """CR1 #645 (the owner's decision under #108: templates are read, with placeholders refused)."""
    import reqdocs
    paths = ["data/a.metainfo.xml.in.in", "data/b.metainfo.xml.in", "data/c.metainfo.xml", "data/d.appdata.xml.in.in", "data/e.metainfo.xml.inn",
             "data/f.metainfo.xml.in.bak", "po/g.metainfo.xml.in.in"]
    assert metadata.metainfo_paths(paths) == ["data/c.metainfo.xml", "data/a.metainfo.xml.in.in", "data/b.metainfo.xml.in", "data/d.appdata.xml.in.in"]
    # ...and with #291's guard its placeholders come back absent, the rest as written
    got = metadata.parse_metainfo('<component><id>@APP_ID@</id><name>@NAME@</name><summary>Boxes</summary>'
                                  '<icon type="remote">https://cdn.example/i.png</icon></component>')
    assert got == {"id": "", "name": "", "summary": "Boxes", "icon": "https://cdn.example/i.png"}
    said = " ".join(reqdocs.item("R3.2.1").split())
    assert "(`*.metainfo.xml.in`, `*.metainfo.xml.in.in`), behind a finished file where both are there" in said
    assert "that still holds a placeholder of the build's (`@NAME@`, `{{ name }}`) is skipped" in said


# ---------------------------------------------------------------- AppKata.md (R10)
SAMPLE = """# Mara's FOSS picks

Apps I trust.

| App | Source | Tags | Trust | Rating |
|---|---|---|---|---|
| LocalSend | https://github.com/localsend/localsend | foss, Donation, offline | 5 | ⭐⭐⭐⭐ |
| TurboShield VPN | github.com/turboshield-free/vpn-desktop | spyware, ads | 0 | ★☆☆☆☆ |
| Unrated | https://codeberg.org/a/b |  |  |  |
| Dup | https://github.com/a/c | foss | 9 | 1 |
| LocalSend | https://github.com/x/y | foss | 1 | 1 |
| BadTag | https://github.com/a/d | 9lives | 3 | 3 |

# LocalSend

No account, no cloud.

- Checksums published.

# Nobody

Orphan section.
"""


def test_parse_trust_file():
    tf = trustfile.parse(SAMPLE)
    assert [r.app for r in tf.rows] == ["LocalSend", "TurboShield VPN", "Unrated"]
    ls, vpn, un = tf.rows
    assert ls.tags == ["foss", "donation", "offline"] and ls.trust == 5 and ls.rating == 4
    assert vpn.url == "https://github.com/turboshield-free/vpn-desktop" and vpn.trust == 0 and vpn.rating == 1
    assert un.trust is None and un.rating is None and un.tags == []
    assert tf.sections["LocalSend"].startswith("No account") and "Nobody" not in tf.sections
    w = " ".join(tf.warnings)
    assert "“9” isn't a value" in w and "listed twice" in w and "invalid tag 9lives" in w and "# Nobody" in w


def test_set_review_edits_only_its_parts():
    out = trustfile.set_review(SAMPLE, "LocalSend", "https://github.com/localsend/localsend", ["foss"], 4, 5, "Updated text.")
    tf = trustfile.parse(out)
    ls = tf.by_url()["https://github.com/localsend/localsend"]
    assert (ls.trust, ls.rating, ls.tags) == (4, 5, ["foss"]) and tf.sections["LocalSend"] == "Updated text."
    assert "Apps I trust." in out and "Orphan section." in out and out.splitlines().count("# LocalSend") == 1
    out2 = trustfile.set_review(out, "Krita", "https://invent.kde.org/graphics/krita", ["foss", "donation"], 5, None, "Great.")
    tf2 = trustfile.parse(out2)
    assert tf2.by_url()["https://invent.kde.org/graphics/krita"].rating is None and tf2.sections["Krita"] == "Great."
    new = trustfile.set_review("", "Zettlr", "https://github.com/Zettlr/Zettlr", [], 3, 3, "")
    assert trustfile.parse(new).rows[0].app == "Zettlr" and trustfile.HEADER.splitlines()[0] in new


def test_values():
    assert trustfile.parse_value("") is None and trustfile.parse_value("0") == 0 and trustfile.parse_value("★★★☆☆") == 3
    assert trustfile.parse_value("⭐️⭐️") == 2
    with pytest.raises(ValueError):
        trustfile.parse_value("6")


# ---------------------------------------------------------------- scoring (R10.6)
def test_scoring():
    s = scoring.combine([(5, 4), (4, None), (None, 2)])
    assert not s.vetoed and s.trust == 4.5 and s.rating == 3.0 and s.reviewers == 3
    assert scoring.combine([(5, 5), (0, 1)]).vetoed
    assert scoring.combine([]).unreviewed
    apps = [("b", scoring.combine([(4, 4)])), ("a", scoring.combine([(4, 4)])), ("z", scoring.combine([])),
            ("c", scoring.combine([(5, 1)]))]
    assert [n for n, _ in sorted(apps, key=lambda x: scoring.sort_key(x[0], x[1]))] == ["c", "a", "b", "z"]


# ---------------------------------------------------------------- pin and minimum age (R9.5)
def test_minimum_age():
    from datetime import datetime, timedelta, timezone
    d = lambda days: (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rels = [{"version": "1.4.2", "date": d(2)}, {"version": "1.4.1", "date": d(40)}]
    r, held = eligible_release(rels, {"min_age": 7})
    assert r["version"] == "1.4.1" and held == "Held · 5 days left"
    r, held = eligible_release(rels, {})
    assert r["version"] == "1.4.2" and held == ""


def test_icon_ranking_real_repos():
    # cases met while syncing real projects
    upscayl = ["renderer/public/alert-icon.svg", "renderer/public/logo.svg", "docs/logo/logo.svg", "build/icon.png"]
    assert metadata.icon_candidates(upscayl, "upscayl")[0] != "renderer/public/alert-icon.svg"
    obs = ["docs/sphinx/logo.svg", "frontend/cmake/linux/icons/obs-logo-512.png"]
    assert metadata.icon_candidates(obs, "obs-studio")[0] == "frontend/cmake/linux/icons/obs-logo-512.png"
    assert metadata.summary("[ci-badge]: https://x/badge.svg\n\nHomepage • Discord • GitHub • Codeberg\n\n"
                            "LocalSend is a free, open-source app that allows you to share files.") \
        .startswith("LocalSend is a free")
    assert metadata.summary(".. image:: https://x/badge.svg\n   :target: x\n\nOBS Studio is software designed for capturing video.") \
        .startswith("OBS Studio is software")


def test_portable_or_system(tmp_path):
    """R4.2.1: the file decides; Windows .exe files are probed."""
    assert assets.category("appimage") == "portable" and assets.category("rpm") == "system"
    assert assets.category("exe", "inno") == "system" and assets.category("exe", "portable") == "portable"
    assert assets.category("exe", "unknown") == "unknown"
    assert assets.exe_type("App-1.0-portable.exe") == "portable" and assets.exe_type("App-Setup-1.0.exe") == "installer"
    assert assets.exe_type("app.exe", b"MZ....Inno Setup Setup Data (6.2.0)") == "inno"
    assert assets.exe_type("app.exe", b"MZ" + b"\0" * 64 + b"NullsoftInst") == "nsis"
    assert assets.exe_type("app.exe", b"MZ") == "unknown"
    rel = A("upscayl-2.15.0-linux.AppImage", "upscayl-2.15.0-linux.rpm", "upscayl-2.15.0-linux.deb", "upscayl-2.15.0-win.exe")
    c = assets.candidates(rel, "linux", "x86_64", "fedora")
    assert [x.kind for x in c] == ["appimage", "rpm"]
    assert assets.choose(rel, "linux", "x86_64", "fedora", prefer="system").kind == "rpm"
    assert assets.choose(rel, "linux", "x86_64", "fedora", prefer="rpm").kind == "rpm"
    assert assets.choose(rel, "linux", "x86_64", "fedora", prefer="flatpak").kind == "appimage"     # not offered: the default


def test_a_flatpak_bundle_is_a_per_user_package_and_no_system_package():
    # CR1.3-26, the owner's decision: a Flatpak bundle from a release was filed under "system", the
    # category whose card says "Installed for all users" and asks for the admin password, though it
    # is installed with `flatpak install --user` (R4.3.2). It has a category of its own (R4.2.1),
    # so nothing that asks for a system package takes the bundle.
    # How it slipped past: test_portable_or_system asked category() about every kind but this one.
    assert assets.category("flatpak") == "peruser" and "flatpak" not in assets.SYSTEM
    for kind in ("appimage", "tarball", "zip", "dmg", "flatpak", "deb", "rpm", "pkg", "msi", "msix"):     # each kind is in one set
        assert [kind in s for s in (assets.PORTABLE, assets.PER_USER, assets.SYSTEM)].count(True) == 1, kind
    rel = A("demo-1.0-x86_64.AppImage", "demo-1.0-x86_64.flatpak", "demo_1.0_amd64.deb")
    assert [x.kind for x in assets.candidates(rel, "linux", "x86_64", "debian")] == ["appimage", "flatpak", "deb"]
    assert assets.choose(rel, "linux", "x86_64", "debian", prefer="system").kind == "deb"
    assert assets.choose(rel, "linux", "x86_64", "debian", prefer="peruser").kind == "flatpak"
    assert assets.choose(rel, "linux", "x86_64", "debian", prefer="portable").kind == "appimage"
    # with no system package in the release, asking for one gets the preferred file, never the bundle
    rel = A("demo-1.0-x86_64.flatpak", "demo-1.0-linux-x86_64.tar.gz")
    assert [x.kind for x in assets.candidates(rel, "linux", "x86_64", "debian")] == ["flatpak", "tarball"]
    assert assets.choose(rel[1:] + A("demo-1.0-x86_64.AppImage", "demo-1.0-x86_64.flatpak"), "linux", "x86_64", "debian",
                         prefer="system").kind == "appimage"


def test_saved_install_choice_is_used(tmp_path):
    import json
    from appkata_core import catalog
    from appkata_core.db import DB
    db = DB(str(tmp_path / "a.db"))
    url = "https://github.com/upscayl/upscayl"
    files = [{"name": n, "url": "https://x/" + n, "size": 1, "digest": "", "content_type": ""}
             for n in ("upscayl-2.15.0-linux.AppImage", "upscayl-2.15.0-linux.rpm")]
    db.x("INSERT INTO sources(url, input_url, added_at) VALUES(?,?,'x')", (url, url))
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "Upscayl", json.dumps([{"version": "2.15.0", "date": "2025-01-01", "assets": files}])))
    a = catalog.build(db, "linux", "x86_64")[0]
    assert a["asset"]["kind"] == "appimage" and a["asset"]["category"] == "portable"
    db.x("INSERT INTO app_settings(url, install) VALUES(?,?)", (url, json.dumps({"kind": "rpm"})))
    a = catalog.build(db, "linux", "x86_64")[0]
    assert a["asset"]["kind"] in ("rpm", "appimage")            # rpm only where the family is fedora
    assert a["installChoice"] == {"kind": "rpm"}


def test_settings_subsection():
    """'## <App>::Settings' (R8.4.7, R10.3.1)."""
    text = trustfile.set_review("", "Flameshot", "https://github.com/flameshot-org/flameshot", ["foss"], 4, 4,
                                "Review about flameshot.", {"appMenu": True, "commandLink": False, "stableName": True})
    assert ("## Flameshot::Settings\n\n- Trust: 4\n- Rating: 4\n- Tags: foss\n- App menu: yes\n- Command link: no\n"
            "- Stable name link: yes") in text
    tf = trustfile.parse(text)
    assert tf.sections["Flameshot"] == "Review about flameshot."
    assert tf.settings["Flameshot"] == {"appMenu": True, "commandLink": False, "stableName": True,
                                        "_app": {"trust": 4, "rating": 4, "tags": ["foss"]}} and tf.warnings == []
    again = trustfile.set_review(text, "Flameshot", "https://github.com/flameshot-org/flameshot", ["foss"], 4, 4,
                                 "Better review.", {"appMenu": False, "commandLink": True, "stableName": True})
    assert again.count("::Settings") == 1 and "- App menu: no" in again
    assert trustfile.parse(again).sections["Flameshot"] == "Better review."
    assert trustfile.parse(open("docs/AppKata.md", encoding="utf-8").read()).warnings == []          # the published file parses cleanly


def test_weighted_scoring_by_trust_score():
    # a 5-star Trust's review counts five times a 1-star Trust's (R10.6.2)
    s = scoring.combine([(5, 5, 5), (1, 1, 1)])
    assert s.trust == round((25 + 1) / 6, 1) and s.rating == round(26 / 6, 1) and s.reviewers == 2
    assert scoring.combine([(4, 4), (2, 2)]).trust == 3.0          # no weight: plain average
    v = scoring.combine([(5, 5, 5), (0, 1, 1)])                    # a 0 still vetoes, whatever its Score
    assert v.vetoed and v.trust is None


def test_trust_order_and_score():
    from appkata_core.catalog import trust_order, trust_score
    ts = [{"name": "b", "score": 3}, {"name": "a", "score": 3}, {"name": "z", "score": 5}, {"name": "mine", "own": 1, "score": 1}]
    assert [t["name"] for t in sorted(ts, key=trust_order)] == ["mine", "z", "a", "b"]
    assert trust_score({"own": 1, "score": 2}) == 5 and trust_score({"score": None}) == 3 and trust_score({"score": 9}) == 5


def test_settings_per_platform():
    # R10.3.1: "- <Option> (<platform>): yes|no" overrides the line without a platform
    sec = ("Notes.\n\n## Zettlr::Settings\n\n- App menu: yes\n- Auto update: no\n- Auto update (Win): yes\n"
           "- Auto update (mac): yes\n- Command link (windows): no\n- Auto update (amiga): yes\n")
    text, opts = trustfile.split_settings("Zettlr", sec)
    assert text == "Notes."
    assert opts == {"appMenu": True, "autoUpdate": False,
                    "platforms": {"WIN": {"autoUpdate": True, "commandLink": False}, "MAC": {"autoUpdate": True}}}
    assert trustfile.resolve_settings(opts, "linux") == {"appMenu": True, "autoUpdate": False}
    assert trustfile.resolve_settings(opts, "windows") == {"appMenu": True, "autoUpdate": True, "commandLink": False}
    assert trustfile.resolve_settings(opts, "macos")["autoUpdate"] is True
    out = trustfile.format_settings("Zettlr", opts)
    assert out.splitlines()[2:] == ["- App menu: yes", "- Auto update: no", "- Command link (windows): no",
                                    "- Auto update (windows): yes", "- Auto update (macos): yes"]
    assert trustfile.split_settings("Zettlr", "## Zettlr::Settings\n\n" + out.split("\n\n", 1)[1])[1] == opts
    # the review dialog: Auto update and the download filter are written for this platform, the
    # others without one (and this platform's lines for them dropped)
    merged = trustfile.merge_settings(opts, {"autoUpdate": False, "commandLink": True, "assetFilter": "x64\\.msi$"}, "windows")
    assert merged["commandLink"] is True and "commandLink" not in merged["platforms"]["WIN"]
    assert merged["platforms"]["WIN"] == {"autoUpdate": False, "assetFilter": "x64\\.msi$"} and merged["autoUpdate"] is False
    assert trustfile.resolve_settings(merged, "windows") == {"appMenu": True, "autoUpdate": False, "commandLink": True, "assetFilter": "x64\\.msi$"}
    assert trustfile.resolve_settings(merged, "macos")["autoUpdate"] is True and "assetFilter" not in trustfile.resolve_settings(merged, "linux")
    assert "signed" in trustfile.PREDEFINED_TAGS and "signedbinaries" not in trustfile.PREDEFINED_TAGS


# The walk thru of Dec 31, items 43 (C) and 3, and the owner's model of two facts (approved 11:47 PM; #1107's review,
# question Q2-4, #1114). What AppKata learns of an installer stayed on the computer that learned it, so a review's
# Settings carry it. It was one line of two values, "Installs for: everyone | me", a conclusion ("only for") drawn
# from one observation: it couldn't say that an installer does both, and a later version review could turn it to the
# other value but never end it. How it slipped past: the line was made for the one installer that was met. The class
# is a conclusion kept where the observations are the facts. So there are two lines, one fact each, yes or no, and a
# line with no value ends a carried fact. Here the lines themselves: read, written back, merged by the review
# dialog, cleared, and refused for any other value. tests/test_backend.py has who writes them and what an install
# does with them.
def test_a_reviews_settings_carry_two_facts_of_an_apps_windows_installer_and_a_line_with_no_value_clears_one():
    import reqdocs
    me, everyone = trustfile.INSTALL_FOR["me"], trustfile.INSTALL_FOR["everyone"]
    sec = "Notes.\n\n## WinMerge::Settings\n\n- Trust: 4\n- App menu: yes\n- Install for me (windows): no\n- Install for everyone (windows): yes\n"
    parsed, warns = trustfile.parse_section("WinMerge", sec)
    opts = parsed["opts"]
    assert opts == {"appMenu": True, "platforms": {"WIN": {me: False, everyone: True}}} and warns == [] and parsed["text"] == "Notes."
    assert trustfile.resolve_settings(opts, "windows") == {"appMenu": True, me: False, everyone: True}
    assert trustfile.resolve_settings(opts, "linux") == {"appMenu": True}
    assert trustfile.format_settings("WinMerge", opts).splitlines()[2:] == ["- App menu: yes", "- Install for me (windows): no",
                                                                            "- Install for everyone (windows): yes"]
    for line, key, value in (("- install for me (Win): No", me, False), ("- Install For Me (WINDOWS): `yes`", me, True),
                             ("* Install for everyone (windows):   NO  ", everyone, False), ("- Install for everyone (win): yes", everyone, True)):
        assert trustfile.split_settings("WinMerge", f"## WinMerge::Settings\n\n{line}\n")[1] == {"platforms": {"WIN": {key: value}}}, line
    # the one line it replaces is no option any more: ignored, as every unknown option is, and nothing is said
    gone, warns = trustfile.parse_section("WinMerge", "## WinMerge::Settings\n\n- Installs for (windows): everyone\n- App menu: no\n")
    assert gone["opts"] == {"appMenu": False} and warns == []
    # any other value is neither: ignored, and said, and the lines around it are read
    for value in ("just me", "everyone", "me", "both", "sometimes", "true", "1"):
        parsed, warns = trustfile.parse_section("WinMerge", f"## WinMerge::Settings\n\n- Install for me (windows): {value}\n- App menu: no\n")
        assert parsed["opts"] == {"appMenu": False}, value
        assert warns == [f"WinMerge::Settings: the Install for me (windows) value “{value}” isn't “yes” or “no”, the ones it takes; it's ignored."]
    parsed, warns = trustfile.parse_section("WinMerge", "## WinMerge::Settings\n\n- Install for everyone: " + "x" * 200 + "\n")
    assert parsed["opts"] == {} and warns == ["WinMerge::Settings: the Install for everyone value “" + "x" * 80
                                               + "…” isn't “yes” or “no”, the ones it takes; it's ignored."]
    # a line for another platform is kept as written and means nothing on Windows; one without a platform holds on every platform
    elsewhere = trustfile.split_settings("WinMerge", "## WinMerge::Settings\n\n- Install for me (linux): no\n- Install for me (amiga): no\n")[1]
    assert elsewhere == {"platforms": {"LINUX": {me: False}}} and me not in trustfile.resolve_settings(elsewhere, "windows")
    # (a platform AppKata doesn't know is ignored with its line, whatever its value, and nothing is said: R10.3.1's
    # "unknown platforms are ignored"; a value that is neither is said, whatever its platform)
    for value, said in (("yes", 0), ("no", 0), ("", 0), ("both", 1)):
        parsed, warns = trustfile.parse_section("WinMerge", f"## WinMerge::Settings\n\n- Install for me (amiga): {value}\n")
        assert parsed["opts"] == {} and len(warns) == said, (value, warns)
    plain = trustfile.split_settings("WinMerge", "## WinMerge::Settings\n\n- Install for me: no\n")[1]
    assert plain == {me: False} and trustfile.resolve_settings(plain, "windows")[me] is False
    # a version review carries each on, as every option (R10.3.3)
    table = "| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| WinMerge | https://github.com/WinMerge/winmerge | foss | 5 | 4 |\n\n"
    over = trustfile.parse(table + "# WinMerge\n\n## WinMerge[2.16.40]\n\n### WinMerge[2.16.40]::Settings\n\n- Install for me (windows): no\n\n"
                           "## WinMerge[2.16.50]\n\n### WinMerge[2.16.50]::Settings\n\n- Trust: 5\n")
    assert over.warnings == []
    kept = over.settings["WinMerge"]
    assert trustfile.resolve_settings(kept, "windows", "2.16.60")[me] is False
    assert me not in trustfile.resolve_settings(kept, "windows", "2.16.30") and me not in trustfile.resolve_settings(kept, "linux")
    # ...a later version review's line holds from its version on, over the earlier one's (R10.3.2), each fact by itself...
    later = trustfile.parse(table + "# WinMerge\n\n## WinMerge[2.16.40]\n\n### WinMerge[2.16.40]::Settings\n\n- Install for me (windows): no\n"
                            "- Install for everyone (windows): yes\n\n"
                            "## WinMerge[2.16.50]\n\n### WinMerge[2.16.50]::Settings\n\n- Install for me (windows): yes\n").settings["WinMerge"]
    at = ("2.16.30", "2.16.44", "2.16.50", "2.17.0")
    assert [trustfile.resolve_settings(later, "windows", v).get(me) for v in at] == [None, False, True, True]
    assert [trustfile.resolve_settings(later, "windows", v).get(everyone) for v in at] == [None, True, True, True]
    # ...and a line with no value ends a carried fact from its version on: the fact is then not said at all (Q2-4,
    # #1114: a 2.0 line could be turned to the other value and never ended, so its warning stayed on every later version)
    text = (table + "# WinMerge\n\n## WinMerge::Settings\n\n- Install for everyone (windows): no\n\n"
            "## WinMerge[2.16.40]\n\n### WinMerge[2.16.40]::Settings\n\n- Install for me (windows): no\n\n"
            "## WinMerge[2.16.50]\n\n### WinMerge[2.16.50]::Settings\n\n- Install for me (windows):\n- Install for everyone (windows):   \n\n"
            "## WinMerge[2.16.60]\n\n### WinMerge[2.16.60]::Settings\n\n- Install for everyone (windows): yes\n")
    cleared = trustfile.parse(text)
    assert cleared.warnings == []
    at = ("2.16.30", "2.16.44", "2.16.50", "2.16.55", "2.16.60", None)
    assert [trustfile.resolve_settings(cleared.settings["WinMerge"], "windows", v).get(me) for v in at] == [None, False, None, None, None, None]
    assert [trustfile.resolve_settings(cleared.settings["WinMerge"], "windows", v).get(everyone) for v in at] == [False, False, None, None, True, True]
    assert all(trustfile.CLEARED not in trustfile.resolve_settings(cleared.settings["WinMerge"], "windows", v).values() for v in at)
    assert trustfile.resolve_settings({me: trustfile.CLEARED, "appMenu": True}, "windows") == {"appMenu": True}     # (in an app review too)
    # the cleared line is written back as it was read, so rewriting the file keeps it
    block = next(r for r in cleared.settings["WinMerge"]["_versions"] if r["v"] == "2.16.50")["opts"]
    assert block == {"platforms": {"WIN": {me: trustfile.CLEARED, everyone: trustfile.CLEARED}}}
    assert trustfile.format_settings("WinMerge", block, version="2.16.50").splitlines()[2:] == ["- Install for me (windows):",
                                                                                                 "- Install for everyone (windows):"]
    assert trustfile.split_settings("WinMerge", "## WinMerge::Settings\n\n- Install for me:\n")[1] == {me: trustfile.CLEARED}
    # ...and only these two lines take no value: any other option's line with none is no line, as before
    none, warns = trustfile.parse_section("WinMerge", "## WinMerge::Settings\n\n- App menu:\n- Trust:\n- Sandbox (linux):\n- Download filter:\n")
    assert none["opts"] == {} and none["verdict"] == {} and warns == []
    # the review dialog: written as Windows' lines, whatever the file had for other platforms, and written once
    merged = trustfile.merge_settings({"appMenu": True, "platforms": {"LINUX": {"autoUpdate": True}}}, {me: False, everyone: True, "appMenu": True}, "windows")
    assert merged == {"appMenu": True, "platforms": {"LINUX": {"autoUpdate": True}, "WIN": {me: False, everyone: True}}}
    assert trustfile.merge_settings(merged, {me: False}, "windows") == merged
    assert {me, everyone} <= trustfile.PLATFORM_SPECIFIC
    text = trustfile.set_review("", "WinMerge", "https://github.com/WinMerge/winmerge", ["foss"], 4, 4, "Compares files.", merged)
    assert "- App menu: yes\n- Auto update (linux): yes\n- Install for me (windows): no\n- Install for everyone (windows): yes" in text
    again = trustfile.parse(text)
    assert again.warnings == [] and trustfile.resolve_settings(again.settings["WinMerge"], "windows")[me] is False
    # a version review writes a fact only where the review before it doesn't carry it already (R8.4.7), and writes
    # one that a line cleared before it
    full = again.settings["WinMerge"]
    assert me not in str(trustfile.options_to_write({**full, "_versions": [{"v": "1.0", "opts": {}, "verdict": {}}]}, "2.0", {me: False}, "windows"))
    ended = {**full, "_versions": [{"v": "1.0", "opts": {"platforms": {"WIN": {me: trustfile.CLEARED}}}, "verdict": {}}]}
    assert trustfile.options_to_write(ended, "2.0", {me: False}, "windows") == {"platforms": {"WIN": {me: False}}}
    rule = " ".join(reqdocs.item("R10.3.1").split())
    assert "| Install for me | yes / no, or no value | Whether the app's Windows installer installs for one account when asked to (R15.7.2) |" in rule
    assert "| Install for everyone | yes / no, or no value | Whether the app's Windows installer installs for everyone when asked to (R15.7.2) |" in rule
    assert "Installs for" not in rule
    assert ("**Install for me** and **Install for everyone** are about Windows' installers, written `- Install for me (windows): no` and "
            "`- Install for everyone (windows): yes`: a line for another platform means nothing. They are no recommendations but two facts "
            "of the installer: the install dialog's **Install for** row warns of a choice whose fact is `no` (R15.7.2). Each is carried to "
            "later versions as every option is, and a later version review's line holds from its version on (R10.3.2); a line with no "
            "value (`- Install for me (windows):`) ends a carried fact from its version on. Any other value is ignored, with a parse "
            "warning.") in rule
    assert ("On Windows it also writes `- Install for me (windows)` and `- Install for everyone (windows)`, each `yes` or `no`, for the "
            "facts this computer recorded of the app's installer (R15.7.2), never from another review's line alone.") in rule


# PR #1107's review, P1-13. A Trust file makes a parse warning for each bad line, every warning of an app's Settings
# names the app, and all of them were kept with the Trust at every sync: a megabyte of `- Installs for: x` lines was
# 55,555 warnings, and under an app name of 2,000 characters 52,631 warnings were 108 MB in every follower's
# database. How it slipped past: each warning's test has one bad line under a short name, and nothing asked how many
# a file can make or how long one can be. The class is what a file's author decides the size of, kept without a
# bound; so a file's warnings are held to a number, with the rest counted as a toast counts ("(+N more)"), and each
# name or word a warning repeats is held to a length.
def test_a_files_parse_warnings_are_kept_to_a_number_and_each_names_the_app_in_a_few_characters():
    import json
    import reqdocs
    name = "N" * 2000
    text = (f"| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| {name} | https://github.com/example/demo | foss | 4 | 4 |\n\n"
            f"# {name}\n\n## {name}::Settings\n\n" + "- Install for me: x\n- Trust (linux): 3\n" * 5000)
    read = trustfile.parse(text)
    kept = read.warnings
    assert len(kept) == trustfile.WARNINGS_KEPT + 1 == 101 and kept[-1] == "(+9900 more)" and trustfile.warning_count(kept) == 10000
    assert kept[0] == "N" * 40 + "…::Settings: the Install for me value “x” isn't “yes” or “no”, the ones it takes; it's ignored."
    assert kept[1] == "N" * 40 + "…::Settings: a platform on “Trust” is ignored."
    assert max(len(w) for w in kept) < 200 and len(json.dumps(kept)) < 20000            # (it was 1.1 MB for these lines)
    assert read.rows[0].app == name and name in read.sections                           # the name itself is the file's, whole
    # what a place with room for three shows, and a file with fewer than the number keeps them all
    assert trustfile.shown_warnings(kept, 3) == [*kept[:3], "(+9997 more)"]
    few = trustfile.parse(text[:text.index("- Install for me")] + "- Install for me: x\n- Trust (linux): 3\n").warnings
    assert len(few) == 2 and trustfile.warning_count(few) == 2 and trustfile.shown_warnings(few, 3) == few
    assert trustfile.shown_warnings(kept[:4], 3) == [*kept[:3], "(+1 more)"] and trustfile.kept_warnings([]) == []
    # the table's own warnings repeat a cell no longer either
    rows = trustfile.parse(f"| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| A | {'s' * 500} | foss | 4 | 4 |\n"
                           f"| B | https://github.com/example/b | {'t' * 500}! | 4 | 4 |\n| C | https://github.com/example/c | foss | {'9' * 500} | 4 |\n").warnings
    assert len(rows) == 3 and all(len(w) < 120 for w in rows), rows
    # P2-29: the three warnings of a version review's heading repeated the app's name and the version whole (one
    # of them the name twice), and kept a mark that turns the text's direction
    long_v = "9." * 600 + "1"
    heads = trustfile.parse(f"| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| {name} | https://github.com/example/demo | foss | 4 | 4 |\n\n"
                            f"# {name}\n\n## {name}[]\n\n## {name}[{long_v}]\n\nOne.\n\n## {name}[{long_v}]\n\nTwo.\n\n"
                            + "".join(f"### {name}[8.{i}]::Details\n\n- Date: 2026-01-01\n\n" for i in range(200))
                            + f"### {name}[{long_v}x]::Settings\n\n- App menu: yes\n").warnings
    short, cut = "N" * 40 + "…", long_v[:40] + "…"
    assert heads[0] == f"“## {short}[]” names no version; it's ignored."
    assert heads[1] == f"“{short}” has two reviews of {cut}; the second is ignored."
    assert heads[2] == f"“### {short}[8.0]::Details” names no review of it; it's ignored."
    assert len(heads) == 101 and heads[-1] == "(+103 more)" and max(len(w) for w in heads) < 200 and len(json.dumps(heads)) < 20000
    turned = trustfile.parse("| App | Source | Tags | Trust | Rating |\n|---|---|---|---|---|\n| Demo | https://github.com/example/demo | foss | 4 | 4 |\n\n"
                             "# Demo\n\n## Demo[1\u202egpj.exe]\n\nOne.\n\n## Demo[1\u202egpj.exe]\n\nTwo.\n\n### Demo[2\u202ex]::Details\n\n- Date: x\n").warnings
    assert turned == ["“Demo” has two reviews of 1\ufffdgpj.exe; the second is ignored.", "“### Demo[2\ufffdx]::Details” names no review of it; it's ignored."]
    rule = " ".join(reqdocs.item("R10.2").split())
    assert ("The first 100 of a file's warnings are kept, and the rest are counted in a last line, \"(+N more)\"; Add trust's preview "
            "shows the first three and \"(+N more)\" for the others.") in rule


def test_source_archives_are_not_downloads():
    names = ["transmission-4.1.3.tar.xz", "OBS-Studio-32.2.2-Sources.tar.gz", "HandBrake-1.11.2-source.tar.bz2",
             "syncthing-linux-amd64-v2.1.5.tar.gz"]
    got = assets.candidates([Asset(n, "") for n in names], "linux", "x86_64", "debian")
    assert [c.asset.name for c in got] == ["syncthing-linux-amd64-v2.1.5.tar.gz"]


def test_recently_updated_sort():
    from appkata_core import catalog
    apps = [{"name": "B", "date": "2026-01-01", "vetoed": False, "trust": 5, "rating": 5, "reviewers": 1},
            {"name": "A", "date": "2026-09-01", "vetoed": False, "trust": 1, "rating": 1, "reviewers": 1},
            {"name": "C", "date": "", "vetoed": False, "trust": None, "rating": None, "reviewers": 0}]
    assert [a["name"] for a in catalog.sort(apps, "recent")] == ["A", "B", "C"]


def test_source_settings_in_appkata_md():
    # R10.3.1: forge and download filter can be recommended (a regex in backticks);
    # Track only and pre-releases are personal, so they're ignored
    sec = ("## Zettlr::Settings\n\n- Track only: no\n- Include pre-releases: yes\n- Forge: GitLab\n"
           "- Download filter: `x86_64\\.AppImage$`\n- Download filter (windows): `setup.*\\.exe$`\n- Forge: svn\n- Download filter (mac): `(`\n")
    opts = trustfile.split_settings("Zettlr", sec)[1]
    assert opts == {"forge": "gitlab", "assetFilter": "x86_64\\.AppImage$", "platforms": {"WIN": {"assetFilter": "setup.*\\.exe$"}}}
    lines = trustfile.format_settings("Zettlr", opts).splitlines()[2:]
    assert lines == ["- Forge: gitlab", "- Download filter: `x86_64\\.AppImage$`", "- Download filter (windows): `setup.*\\.exe$`"]


def test_recommended_source_settings_apply_unless_set():
    from appkata_core import catalog
    rows = [('{"forge": "gitlab", "assetFilter": "nomatch"}', {"name": "B", "score": 3}),
            ('{"forge": "gitea"}', {"name": "A", "score": 5})]
    # one Trust's, the highest Score's: what another says of an option it leaves out is not added (R4.3.1.6)
    assert catalog.pick_recommended(rows, "linux") == ({"forge": "gitea"}, {"forge": "A"})
    rows = [(rows[0][0], {**rows[0][1], "id": 7}), (rows[1][0], {**rows[1][1], "id": 8})]
    assert catalog.pick_recommended(rows, "linux", picked=8)[1] == {"forge": "A"}
    assert catalog.pick_recommended(rows, "linux", picked=99)[1] == {"forge": "A"}       # a pick that is none of them: the first
    rec, by = catalog.pick_recommended(rows, "linux", picked=7)                           # the Trust picked for the app
    assert rec == {"forge": "gitlab", "assetFilter": "nomatch"} and by == {"forge": "B", "assetFilter": "B"}
    eff = catalog.effective_source({"forge": "github", "track_only": True}, rec, by, "linux", "x86_64", False)
    assert eff["forge"] == "github" and eff["by"]["forge"] == "you" and eff["trackOnly"] is True and eff["prereleases"] is False
    assert eff["assetFilter"] == "nomatch" and eff["by"]["assetFilter"] == "B"
    # a recommended filter that matches nothing here is ignored; your own isn't
    a = [Asset("Tool-1.0-x86_64.AppImage", "")]
    assert catalog.choose_with(eff, a, "linux", "x86_64", "").asset.name == "Tool-1.0-x86_64.AppImage"
    assert eff["sourceFilter"] == "" and catalog.choose_with({**eff, "sourceFilter": eff["assetFilter"]}, a, "linux", "x86_64", "").asset is None


def test_a_filter_your_own_review_recommends_is_a_trusts_and_only_source_settings_own_filter_can_leave_no_file():
    """R4.2 (PR #1096's review, question 4; the walk thru of Dec 31, item 60). Both filters were marked "you", and
    the choice read that mark as "set in Source settings": a filter your own review recommends, which is written
    for every computer that reads the file, left the app with no file where it matched nothing, and the manifest's
    pattern was never tried. How it slipped past: every test of "yours" built the mark by hand, as Source settings'
    filter, and every recommended filter was given a Trust's name: none came from the user's own review. The class
    is one mark standing for two facts; here each road is taken from what makes it (pick_recommended with the own
    Trust, effective_source with a Source's settings)."""
    import json
    import reqdocs
    from appkata_core import catalog
    rel = [Asset(n, "https://x/" + n) for n in ("widget-1.0-x86_64.AppImage", "widget-1.0-linux-x86_64.tar.gz")]
    declared = {"assets": {"linux": r"\.tar\.gz$"}}
    mine, theirs = {"name": "Your reviews", "own": 1, "score": 5}, {"name": "foss-picks", "own": 0, "score": 5}

    def chosen(ss, reviews, declared=declared):
        rec, by = catalog.pick_recommended(reviews, "linux")
        eff = catalog.effective_source(ss, rec, by, "linux", "x86_64", False, declared)
        got = catalog.choose_with(eff, rel, "linux", "x86_64", "")
        assert [c.asset.name for c in catalog.candidates_with(eff, rel, "linux", "x86_64", "")][:1] == ([got.asset.name] if got.asset else [])
        return (got.asset.name if got.asset else None), eff
    review = lambda pattern, trust: (json.dumps({"assetFilter": pattern}), trust)       # noqa: E731
    # your own review's filter that matches nothing here is passed over, as a Trust's is: the manifest's pattern chooses
    for trust in (mine, theirs):
        name, eff = chosen({}, [review(r"\.dmg$", trust)])
        assert name == "widget-1.0-linux-x86_64.tar.gz" and eff["sourceFilter"] == "" and eff["assetFilter"] == r"\.dmg$"
        assert chosen({}, [review(r"\.dmg$", trust)], declared={})[0] == "widget-1.0-x86_64.AppImage"       # ...or AppKata's own choice
        assert chosen({}, [review("(", trust)])[0] == "widget-1.0-linux-x86_64.tar.gz"                     # one that is no filter, too
        assert chosen({}, [review(r"AppImage$", trust)])[0] == "widget-1.0-x86_64.AppImage"                # and it chooses where it matches
    assert chosen({}, [review(r"\.dmg$", mine)])[1]["by"]["assetFilter"] == "you"                           # (said as yours, where it is shown)
    # the filter set in Source settings is the one that leaves no file, whatever a review recommends
    for reviews in ([], [review(r"AppImage$", mine)], [review(r"AppImage$", theirs)]):
        name, eff = chosen({"asset_filters": {"linux-x86_64": r"\.dmg$"}}, reviews)
        assert name is None and eff["sourceFilter"] == eff["assetFilter"] == r"\.dmg$" and eff["by"]["assetFilter"] == "you"
    assert chosen({"asset_filter": r"\.dmg$"}, [])[0] is None                                              # the one for every platform too
    assert chosen({"asset_filters": {"linux-x86_64": r"AppImage$"}}, [review(r"\.tar\.gz$", mine)])[0] == "widget-1.0-x86_64.AppImage"
    # a settings dict that names no filter of the Source's has none, whatever it says of whose the filter is
    assert catalog.choose_with({"assetFilter": r"\.dmg$", "by": {"assetFilter": "you"}}, rel, "linux", "x86_64", "").asset.name == "widget-1.0-x86_64.AppImage"
    assert catalog.choose_with({"assetFilter": r"\.dmg$"}, rel, "linux", "x86_64", "").asset.name == "widget-1.0-x86_64.AppImage"
    said = " ".join(reqdocs.item("R4.2").split())
    assert "A filter your own review recommends (R10.3.1) is a Trust's here" in said


def test_the_download_filter_has_one_name_wherever_it_is_read():
    """It was defined as "Asset filter" (R2.6.4) and chosen as "the Source's asset filter" (R4.2),
    while the dialog, R10.3.1 and every AppKata.md call it Download filter (CR1.11-67): a reader of
    R10 who followed "(R2.6.4)" found the definition under a name nothing else there uses."""
    import reqdocs
    assert reqdocs.item("R2.6.4").startswith("**Download filter.** ")
    requirements = " ".join(reqdocs.text().lower().split())
    assert "asset filter" not in requirements and requirements.count("download filter") > 10
    # the name where AppKata shows it: the dialog's field, an AppKata.md's line, and why no file was chosen
    with open(os.path.join(ROOT, "src", "appkata", "qml", "SourceSettingsDialog.qml"), encoding="utf-8") as f:
        assert 'text: "Download filter for "' in f.read()
    assert trustfile.format_settings("Zettlr", {"assetFilter": "nomatch"}).splitlines()[-1] == "- Download filter: `nomatch`"
    assert assets.choose(A("Tool-1.0-x86_64.AppImage"), "linux", "x86_64", override="nomatch").reason == "the download filter matches nothing"


def test_r4_2s_first_step_is_the_filters_the_choice_takes_in_their_order(tools):
    """R4.2's order for choosing a file gave the Source's own filter alone (CR1.11-30). A Trust's
    recommended filter, which the choice takes next, was in R10.3.1 only, and nothing gave its place
    before the manifest and the matching of file names."""
    import reqdocs
    from appkata_core import catalog
    order = " ".join(reqdocs.item("R4.2").split())
    first = order[order.index(" 1. "):order.index(" 2. Otherwise")]
    assert first.index("(R2.6.4)") < first.index("(R10.3.1)") and first.endswith("unless it matches no file here.")
    rel = A("Tool-1.0-x86_64.AppImage", "Tool-1.0-x86_64.tar.gz", "Tool-1.0-x86_64.deb")
    tools("dpkg-deb", "apt-get")                # a computer of no family that a .deb can be installed on

    def chosen(yours, recommended):
        ss = {"asset_filters": {"linux-x86_64": yours}} if yours else {}
        rec, by = ({"assetFilter": recommended}, {"assetFilter": "foss-picks"}) if recommended else ({}, {})
        got = catalog.choose_with(catalog.effective_source(ss, rec, by, "linux", "x86_64", False), rel, "linux", "x86_64", "")
        return got.asset.name if got.asset else None

    assert chosen(r"\.deb$", r"\.tar\.gz$") == "Tool-1.0-x86_64.deb"            # the Source's own filter, if set
    assert chosen("", r"\.tar\.gz$") == "Tool-1.0-x86_64.tar.gz"                # if not, the one a Trust recommends
    assert chosen("", r"\.rpm$") == "Tool-1.0-x86_64.AppImage"                  # unless it matches no file here:
    assert chosen("", "") == "Tool-1.0-x86_64.AppImage"                         # then as with no filter at all
    assert chosen(r"\.rpm$", r"\.tar\.gz$") is None                            # and a Trust's never stands in for yours


# PR #970's review, P2-2 (a regression of P1-3's fix). A transaction took the database's lock (one process's, for
# its threads) and then began: when BEGIN IMMEDIATE met another process's write held past SQLite's wait, it raised
# before the `with` was entered, so nothing gave the lock back, and every other thread's next call of the database
# waited for good. Since P1-3 the record's rewrites are such transactions, and they meet another process by design.
# How it slipped past: every test of a transaction had the database to itself. The class is a lock taken before a
# step that can raise, with its release only on the road where the step succeeded. So each step of a transaction
# that can raise is made to here (its begin, by a real writer beside it; its commit, by a stand-in), and after each
# the lock is asked for from another thread, as a worker would.
def test_a_transaction_that_cant_begin_or_cant_commit_gives_the_databases_lock_back(tmp_path):
    import sqlite3
    import threading
    from appkata_core.db import DB
    db = DB(str(tmp_path / "appkata.db"))
    db.x("INSERT INTO installs(url, version, asset, record) VALUES('u', '1', 'a', '{}')")
    db.c.execute("PRAGMA busy_timeout = 100")                   # SQLite's wait for a busy database: 5 s as AppKata runs

    def from_another_thread():
        got = []
        t = threading.Thread(target=lambda: got.append(db.one("SELECT record FROM installs WHERE url='u'")), daemon=True)
        t.start()
        t.join(5)
        return got
    other = sqlite3.connect(str(tmp_path / "appkata.db"), isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")                        # another process's write, held past the wait
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            db.change_record("u", lambda rec: {**rec, "n": 1})
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with db.tx():
                raise AssertionError("it began")
        assert from_another_thread() == [{"record": "{}"}]      # ...while it is still held, and once it isn't
        other.execute("ROLLBACK")
        assert from_another_thread() == [{"record": "{}"}]
    finally:
        other.close()
    assert db.change_record("u", lambda rec: {**rec, "n": 1}) == {"n": 1}       # and the next rewrite is made

    class CantCommit:           # the connection, but for one COMMIT (a full disk, an I/O error)
        def __init__(self, c):
            self.c, self.failed = c, 0

        def __getattr__(self, name):
            return getattr(self.c, name)

        def execute(self, sql, *args):
            if sql == "COMMIT" and not self.failed:
                self.failed += 1
                raise sqlite3.OperationalError("disk I/O error")
            return self.c.execute(sql, *args)
    real = db.c
    db.c = CantCommit(real)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        db.change_record("u", lambda rec: {**rec, "n": 2})
    assert db.c.failed == 1 and not real.in_transaction         # rolled back: no transaction is left open on the connection
    assert from_another_thread() == [{"record": '{"n": 1}'}]
    db.c = real
    assert db.change_record("u", lambda rec: {**rec, "n": 3}) == {"n": 3}


# CR1, #886: AppKata didn't start when its log folder couldn't be had. On the Windows VM `%LOCALAPPDATA%\AppKata\Logs`
# was Administrators' alone, left by a run with administrator rights, and the next start ended in "Unhandled exception
# in script ... PermissionError ... AppKata.log", raised where the log is set up. How it slipped past: every test of a
# log that can't be written made the fault after the handler was made, and #1005 and #1018, which reworked the
# writing, left the making as it was (a folder that can't be made raised there, on every system). The class is a
# start that depends on something it only reports with. So the handler is made whatever the folder is, says why it
# can't write, and the start says that once.
#
# PR #1085's review, P1-6. The window's half was held by a search of app.py's text for the toast's line, which passes
# with the line unreachable, the tour's guard dropped or the timer gone; and a third case here stood in for a failure
# the code never has (a private_dir that raises: the real one swallows the error, db._narrow). How it slipped past:
# main() is started by no test, so its two lines were "tested" as text. The class is a rule held by a search of the
# source. So the telling is a function of its own (app.say_log_not_written), asked here for what it does, and the
# case that could not happen is gone.
@pytest.mark.parametrize("fault", ["the folder can't be made", "the file can't be opened"])
def test_a_start_whose_log_cant_be_written_starts_all_the_same_and_says_why_once(fault, tmp_path, monkeypatch, capsys):
    import logging
    from appkata_core import applog
    folder = tmp_path / "Logs"
    if fault == "the folder can't be made":
        (tmp_path / "a file").write_bytes(b"")
        folder = tmp_path / "a file" / "Logs"
    else:
        folder.mkdir()
        (folder / applog.CURRENT).mkdir()                       # (a file no account can open for writing, on every system)
    monkeypatch.setenv("APPKATA_LOG_DIR", str(folder))
    monkeypatch.setattr(applog, "_handler", None)
    monkeypatch.setattr(logging, "raiseExceptions", False)      # (each lost line's own report, which R14.4 gives stderr)
    root = logging.getLogger()
    level = root.level
    handler = applog.setup()                                    # it raised from here
    try:
        assert handler.unwritable.endswith(f"({folder})") and applog.unwritable() == handler.unwritable
        why = applog.unwritable()
        assert capsys.readouterr().err == f"App log not written: {handler.unwritable}\n"
        logging.getLogger("appkata").info("a line that is lost")    # ...and no line raises after it
        assert applog.setup() is handler and capsys.readouterr().err == ""      # said once
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
        handler.close()
    fine = applog.TwoFileHandler(str(tmp_path / "fine"))
    assert fine.unwritable == "" and os.path.isfile(tmp_path / "fine" / applog.CURRENT)
    fine.close()
    # the start says it where the user sees it, in the words R14.4 gives: once, as a message, and only once the window has
    # had its first moments (nothing is said until what `later` was handed is run)
    import reqdocs
    from appkata import app
    said, timers = [], []

    def later(ms, call):
        timers.append((ms, call))
    assert app.say_log_not_written(why, None, lambda kind, text: said.append((kind, text)), later) is True
    assert said == [] and [ms for ms, _ in timers] == [1500]
    timers[0][1]()
    assert said == [("error", f"App log not written: {why}")] and why.endswith(f"({folder})")
    # ...not on the tour, and not of a log that can be written
    for unwritable, tour in ((why, "/a/tour's/folder"), ("", None), ("", "/a/tour's/folder")):
        assert app.say_log_not_written(unwritable, tour, lambda kind, text: said.append((kind, text)), later) is False
    assert len(said) == 1 and len(timers) == 1
    assert '"App log not written: Permission denied (…\\AppKata\\Logs)"' in " ".join(reqdocs.item("R14.4").split())


def test_a_reviews_download_filter_is_a_recommendation_whoever_the_review_is_by_and_only_source_settings_filter_is_held():
    """P2-28, Q2-9: a recommended Download filter that matches no file here is ignored, and the filter set in
    Source settings is not (R10.3.1). Which one a filter is was told by a name: "you" meant the user's own, so a
    followed Trust named `you` (its file's title, where its address names no owner) had its filter held, and the
    app had no download; and the user's own review's filter, a recommendation like any review's, was held too."""
    import json
    import reqdocs
    from appkata_core import catalog
    rel = [Asset("tool-1.0-x86_64.AppImage", "https://x/a", 1)]
    kinds = {"a Trust named you": ({}, {"assetFilter": "nomatch"}, {"assetFilter": "you"}),
             "the user's own review": ({}, {"assetFilter": "nomatch"}, {"assetFilter": "you"}),
             "a Trust": ({}, {"assetFilter": "nomatch"}, {"assetFilter": "foss-picks"})}
    for kind, (ss, rec, by) in kinds.items():
        eff = catalog.effective_source(ss, rec, by, "linux", "x86_64", False)
        assert eff["assetFilter"] == "nomatch" and eff["sourceFilter"] == "" and eff["by"]["assetFilter"] == by["assetFilter"], kind
        assert "ownFilter" not in eff           # (one name for the Source's own filter: P4-27)
        # a dictionary that marks a recommended filter as the Source's own by another name is read by the one name
        assert catalog.choose_with({**eff, "ownFilter": True}, rel, "linux", "x86_64", "").asset.name == rel[0].name, kind
        assert catalog.choose_with(eff, rel, "linux", "x86_64", "").asset.name == rel[0].name, kind
        assert [c.asset.name for c in catalog.candidates_with(eff, rel, "linux", "x86_64", "")] == [rel[0].name], kind
    for ss in ({"asset_filter": "nomatch"}, {"asset_filters": {"linux-x86_64": "nomatch"}}):
        eff = catalog.effective_source(ss, {"assetFilter": "AppImage"}, {"assetFilter": "foss-picks"}, "linux", "x86_64", False)
        assert eff["assetFilter"] == "nomatch" == eff["sourceFilter"] and "ownFilter" not in eff and eff["by"]["assetFilter"] == "you"
        assert catalog.choose_with(eff, rel, "linux", "x86_64", "").asset is None and catalog.candidates_with(eff, rel, "linux", "x86_64", "") == []
    # the rows as the database has them: a followed Trust named "you" is a Trust
    rows = [(json.dumps({"assetFilter": "nomatch"}), {"id": 7, "name": "you", "own": 0, "enabled": 1, "score": 3})]
    rec, by = catalog.pick_recommended(rows, "linux")
    assert by == {"assetFilter": "you"} and catalog.reviewers(rows, "linux")[0]["own"] is False
    assert catalog.choose_with(catalog.effective_source({}, rec, by, "linux", "x86_64", False), rel, "linux", "x86_64", "").asset.name == rel[0].name
    assert "A recommended Download filter that matches no file here is ignored; your own Source settings' filter isn't." in " ".join(reqdocs.item("R10.3.1").split())



# ---------------------------------------------------------------- the project's own manifest (R2.7)
# CR1 #271: R2.7, and the "manifest" items of R3.2, R3.3, R4.2 and R4.5, named a file nothing read.
# How it slipped past: each list was written with the manifest as its first item and built from its
# second, and a list's tests held the items the code had. The class is a step a requirement's list
# names and the code's list starts after. These hold each place the manifest is a step of: what the
# file may say (here), the file choice, what an .exe is, an installer's arguments, and the match
# of an install made outside AppKata. tests/test_forges.py has what a Sync reads of it.
MANIFEST = r'''
name = "Widget Studio"
icon = "./data/widget.svg"
hero = "docs/window.png"
ids = ["org.acme.Widget", "widget-studio"]

[assets]
linux-x86_64 = 'widget-.*\.tar\.gz$'
linux = 'widget-.*\.deb$'
windows = 'widget-.*-setup\.exe$'

[install]
type = "installer"
silent = ["/S", "/D=C:\\My Tools\\Widget"]
'''
DECLARED = {"name": "Widget Studio", "icon": "data/widget.svg", "hero": "docs/window.png", "ids": ["org.acme.Widget", "widget-studio"],
            "assets": {"linux-x86_64": r"widget-.*\.tar\.gz$", "linux": r"widget-.*\.deb$", "windows": r"widget-.*-setup\.exe$"},
            "install": {"type": "installer", "silent": ["/S", "/D=C:\\My Tools\\Widget"]}}


def test_what_a_manifest_declares():
    import reqdocs
    from appkata_core import manifest
    assert manifest.parse(MANIFEST) == DECLARED
    # every key the requirement gives is one that is read, and the other way round
    said = " ".join(reqdocs.item("R2.7.1").split())
    for key in ("`name`", "`icon`", "`hero`", "`ids`", "`[assets]`", "`[install]`", "`type`", "`silent`", '"portable"', '"installer"',
                "`linux`", "`windows`", "`macos`", "`x86_64`", "`arm64`"):
        assert key in said, key
    assert manifest.FILE == ".appkata.toml" and "`.appkata.toml`" in " ".join(reqdocs.item("R2.7").split())
    # a file that isn't TOML, or is no manifest's size, declares nothing
    for text in ("name = ", "name = \"a\"\nname = \"b\"", "\ufffd\ufffd", "<html>Sign in</html>", "# " + "x" * manifest.MAX_BYTES, None, b"name = 'a'"):
        assert manifest.parse(text) == {}, text
    assert manifest.parse("") == {} and manifest.parse("other = 1\n[more]\nkeys = true") == {}
    # a value of another type or form is left out alone, and the rest still counts
    kept = {"name": "Widget"}
    for line in ("icon = 5", "icon = 'https://cdn.example/icon.png'", "icon = '//cdn.example/icon.png'", "icon = '../other/icon.png'",
                 "icon = 'data/../../icon.png'", "icon = 'C:\\\\icon.png'", "icon = 'data\\\\icon.png'", "icon = '/etc/passwd'", "icon = ''",
                 "hero = ['a.png']", 'hero = "a\\nb.png"', f"hero = '{'a' * (manifest.PATH_LENGTH + 1)}'",
                 "ids = 'org.acme.Widget'", "ids = [1, 2]", "ids = ['']", "assets = 'x'", "install = 'installer'",
                 "[assets]\nplan9 = 'x'", "[assets]\nlinux-sparc = 'x'", "[assets]\nlinux = 5", f"[assets]\nlinux = '{'a' * (manifest.PATTERN_LENGTH + 1)}'",
                 "[install]\ntype = 'msi'", "[install]\ntype = 5", "[install]\nsilent = '/S'", "[install]\nsilent = []",
                 "[install]\nsilent = ['/S', 5]", '[install]\nsilent = ["/S", "a\\nb"]', "[install]\nsilent = ['/S', '']",
                 "[install]\nsilent = [" + ", ".join(["'/x'"] * (manifest.ARGUMENTS + 1)) + "]"):
        assert manifest.parse("name = 'Widget'\n" + line) == kept, line
    assert manifest.parse("name = 5\nicon = 'a.png'") == {"icon": "a.png"}
    assert manifest.parse(f"name = '{'a' * (manifest.NAME_LENGTH + 1)}'\nids = ['a', 5, 'b']") == {"ids": ["a", "b"]}
    assert manifest.parse("[install]\ntype = 'portable'\nsilent = 5") == {"install": {"type": "portable"}}
    assert len(manifest.parse("ids = [" + ", ".join(["'a'"] * 20) + "]")["ids"]) == manifest.IDS


def test_an_apps_name_is_your_reviews_then_a_trusts_by_score_then_the_projects_then_the_installs(tmp_path):
    """R3.5 (CR1 #462, #146; the owner's decision of 2026-11-23: today's order, written down). The order was in
    the code alone, under a comment that cited R10.1.1, which only defines the App column."""
    import json
    import reqdocs
    from appkata_core import catalog
    from appkata_core.db import DB, now
    db = DB(str(tmp_path / "a.db"))
    url = "https://github.com/acme/widget-app"

    def trust(name, score, own=0):
        return db.x("INSERT INTO trusts(url, name, path, own, enabled, score, added_at, verified_commit) VALUES(?,?,?,?,1,?,?,?)",
                    (f"https://example.org/{name}", name, "AppKata.md", own, score, now(), None if own else "c0ffee")).lastrowid

    def named():
        return next(a for a in catalog.build(db, "linux", "x86_64") if a["url"] == url)["name"]
    db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, "{}", now()))
    assert named() == "widget-app"                                      # 5: the last part of its URL
    db.x("INSERT INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)", (url, "Installed As", "1.0", "appimage", "{}", now()))
    assert named() == "Installed As"                                    # 4: before its first Sync
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "The Project's", "[]"))
    assert named() == "The Project's"                                   # 3: the project's own, a Source of your own too
    low, high = trust("Zed", 2), trust("Abe", 2)
    db.x("INSERT INTO reviews(trust_id, url, app, trust, rating) VALUES(?,?,?,?,?)", (low, url, "Zed's Name", 4, 4))
    assert named() == "Zed's Name"                                      # 2: a Trust's, ahead of the project's
    db.x("INSERT INTO reviews(trust_id, url, app, trust, rating) VALUES(?,?,?,?,?)", (high, url, "Abe's Name", 4, 4))
    assert named() == "Abe's Name"                                      # ...at one Score, by the Trusts' names
    db.x("UPDATE trusts SET score=5 WHERE id=?", (low,))
    assert named() == "Zed's Name"                                      # ...the higher Score first
    db.x("UPDATE trusts SET enabled=0 WHERE id=?", (low,))
    assert named() == "Abe's Name"                                      # ...of the Trusts whose reviews count (R10.5)
    db.x("UPDATE trusts SET enabled=1 WHERE id=?", (low,))
    mine = trust("Mine", 1, own=1)
    db.x("INSERT INTO reviews(trust_id, url, app, trust, rating) VALUES(?,?,?,?,?)", (mine, url, "My Name", 4, 4))
    assert named() == "My Name"                                         # 1: your own review's
    said = " ".join(reqdocs.item("R3.5").split())
    order = ["1. The App name your own review gives it (R10.1.1).", "2. The App name a Trust gives it", "by Score and then by name (R7.6.7)",
             "3. The project's own name: its manifest's (R2.7.1), else its AppStream metainfo's `<name>` (R3.2.1), else its repository's name on its forge.",
             "4. Before its first Sync, the name it was installed by.", "5. The last part of its URL."]
    assert [said.index(part) for part in order] == sorted(said.index(part) for part in order)
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "requirements", "README.md"), encoding="utf-8") as f:
        assert "an app's icon, name, description, README and images" in " ".join(f.read().split())      # the index's line for R3, true now


def test_the_manifests_pattern_is_the_file_choices_second_step():
    """R4.2: the Source's filter, or a Trust's where it leaves a file; else the manifest's pattern,
    where it leaves a file; else AppKata's own choice. Only your own filter leaves an app with none."""
    import reqdocs
    from appkata_core import catalog, manifest
    A = lambda *names: [Asset(n, "https://x/" + n) for n in names]
    rel = A("widget-1.0-x86_64.AppImage", "widget-1.0-linux-x86_64.tar.gz", "widget_1.0_amd64.deb", "widget-1.0-setup.exe")

    def chosen(ss=None, rec=None, declared=DECLARED, os_name="linux", cpu="x86_64", family="debian"):
        eff = catalog.effective_source(ss or {}, rec or {}, {k: "foss-picks" for k in rec or {}}, os_name, cpu, False, declared)
        got = catalog.choose_with(eff, rel, os_name, cpu, family)
        assert [c.asset.name for c in catalog.candidates_with(eff, rel, os_name, cpu, family)][:1] == ([got.asset.name] if got.asset else [])
        return got.asset.name if got.asset else None
    assert chosen(declared={}) == "widget-1.0-x86_64.AppImage"                      # AppKata's own choice
    assert chosen() == "widget-1.0-linux-x86_64.tar.gz"                             # the manifest's, for this OS and architecture
    assert chosen(cpu="arm64", declared={"assets": {"linux": r"\.deb$", "linux-x86_64": "AppImage"}}) is None      # ...no file here is arm64's
    assert chosen(declared={"assets": {"linux": r"\.deb$"}}) == "widget_1.0_amd64.deb"         # ...else for the OS
    assert chosen(os_name="windows", family="") == "widget-1.0-setup.exe"
    assert chosen(declared={"assets": {"windows": "setup"}}) == "widget-1.0-x86_64.AppImage"      # another OS's pattern is none of this one's
    # your own filter comes first, and is the only one that can leave no file
    assert chosen(ss={"asset_filter": r"\.deb$"}) == "widget_1.0_amd64.deb"
    assert chosen(ss={"asset_filter": "no-such-file"}) is None
    # a Trust's comes before the manifest's, unless it matches no file here
    assert chosen(rec={"assetFilter": r"\.deb$"}) == "widget_1.0_amd64.deb"
    assert chosen(rec={"assetFilter": "no-such-file"}) == "widget-1.0-linux-x86_64.tar.gz"
    # a manifest's pattern that matches no file, matches none this computer installs, or can't be read, is passed over
    for pattern in ("no-such-file", r"setup\.exe$", "(", "a" * 300):
        assert chosen(declared={"assets": {"linux": pattern}}) == "widget-1.0-x86_64.AppImage", pattern
        assert chosen(rec={"assetFilter": "no-such-file"}, declared={"assets": {"linux": pattern}}) == "widget-1.0-x86_64.AppImage", pattern
    said = " ".join(reqdocs.item("R4.2").split())
    assert "2. Otherwise the pattern the project's manifest gives for this OS and architecture (R2.7.1), unless it matches no file here." in said
    assert "Only your own filter can leave an app with no file" in said
    assert manifest.asset_pattern({}, "linux", "x86_64") == ""


def test_r2_7_1_says_a_manifests_id_matches_any_install_known_by_it():
    """The owner's answer to pass 1's question 6 on PR #1096 (A): the match stays by the ID alone, and R2.7.1 says so."""
    import reqdocs
    said = " ".join(reqdocs.item("R2.7.1").split())
    assert "A manifest's ID matches any install known by it (R4.5), whatever that install's name" in said and "and adopts nothing by it" in said


def test_r2_7_1_says_a_manifests_silent_arguments_are_for_installing_only():
    """The owner's answer to pass 1's question 7 on PR #1096 (B): said in R2.7.1, as a limit."""
    import reqdocs
    from appkata_core import manifest
    said = " ".join(reqdocs.item("R2.7.1").split())
    assert "The arguments are for installing only: the manifest has none for an uninstall" in said
    assert manifest.parse("[install]\nuninstall = ['/S']\nsilent = ['/S']") == {"install": {"silent": ["/S"]}}


def test_r2_7_1_says_how_each_list_is_cut_and_that_the_default_branchs_manifest_speaks_for_every_release(tmp_path):
    """The owner's answers to pass 1's questions 2 and 5 on PR #1096 (A, A): the code stays, and R2.7.1 says it."""
    import json
    import reqdocs
    from appkata_core import catalog, manifest
    from appkata_core.db import DB
    said = " ".join(reqdocs.item("R2.7.1").split())
    assert "Of `ids`, the first 8 count and an entry that isn't text is passed over" in said
    assert "a `silent` list of more than 16, or with an entry that isn't one argument, is left out whole" in said
    assert "The manifest read is the default branch's, and it speaks for every release, older and pinned ones too" in said
    ids = ", ".join(f"'id{n}'" for n in range(12))
    assert manifest.parse(f"ids = [5, {ids}]")["ids"] == [f"id{n}" for n in range(7)]       # the first 8 entries, the one that isn't text passed over
    assert manifest.parse("[install]\nsilent = [" + ", ".join(["'/x'"] * 17) + "]") == {} == manifest.parse("[install]\nsilent = ['/S', 5]")
    # pass 2's question 3 (A): one folder to install to at most
    assert "So is one with more than one `/D=` argument: NSIS would read the second as part of the first one's folder" in said
    assert manifest.parse("[install]\nsilent = ['/S', '/D=C:\\Tools\\Widget']") == {"install": {"silent": ["/S", "/D=C:\\Tools\\Widget"]}}
    assert manifest.parse("[install]\ntype = 'installer'\nsilent = ['/D=C:\\A', '/S', '/D=C:\\B']") == {"install": {"type": "installer"}}
    assert manifest.parse("[install]\nsilent = ['/S', '/d=x', '/DIR=y', '/D=C:\\A']")["install"]["silent"][-1] == "/D=C:\\A"       # only `/D=` as NSIS reads it
    # one stored manifest, whichever release is the one to install: its file is the pattern's, its .exe what the manifest says
    db = DB(str(tmp_path / "a.db"))
    url = "https://github.com/acme/widget"
    rels = [{"version": v, "date": d, "assets": [{"name": f"Widget-{v}{end}", "url": "https://x/" + v + end, "size": 1, "digest": ""}
                                                  for end in (".exe", "-x64.msi")]} for v, d in (("2.0", "2026-02-01"), ("1.0", "2026-01-01"))]
    db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, "{}", "2026-01-01"))
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "Widget", json.dumps(rels)))
    db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (url, json.dumps({"assets": {"windows": r"\.exe$"}, "install": {"type": "portable"}})))
    for offered, name in ((rels, "Widget-2.0.exe"), (rels[1:], "Widget-1.0.exe")):
        db.x("UPDATE apps SET releases=? WHERE url=?", (json.dumps(offered), url))
        (app,) = catalog.build(db, "windows", "x86_64")
        assert (app["asset"]["name"], app["asset"]["exeKind"]) == (name, "portable")


def test_a_manifest_says_what_an_exe_is_and_how_its_installer_runs_silently(tmp_path, monkeypatch):
    """R4.2.1, R15.7.2: the install dialog's saved answer, then the manifest, then what AppKata finds."""
    import json
    import types
    from appkata_core import catalog, install, manifest
    from appkata_core import windows as w
    from appkata_core.db import DB
    portable, installer, none = {"install": {"type": "portable"}}, {"install": {"type": "installer"}}, {}

    def kind(declared, probed):         # of a release's only .exe, which a manifest with no Windows pattern describes
        return manifest.exe_kind(declared, probed, "Widget-1.0.exe", ["Widget-1.0.exe", "notes.txt"], "x86_64")
    for probed in ("inno", "nsis", "electron", "squirrel", "wix", "installshield", "installer"):
        assert (kind(none, probed), kind(installer, probed), kind(portable, probed)) == (probed, probed, "portable")
    for probed in ("portable", "unknown", ""):
        assert (kind(none, probed), kind(installer, probed), kind(portable, probed)) == (probed, "installer", "portable")
    # the arguments: each is one argument of the installer's own command line, in place of the kind's own
    setup = ("widget-1.0-setup.exe", ["widget-1.0-setup.exe", "widget-1.0-portable.exe"], "x86_64")
    silent = manifest.silent(DECLARED, *setup)
    assert silent == ["/S", "/D=C:\\My Tools\\Widget"] and manifest.silent({}, *setup) == [] and manifest.silent(portable, *setup) == []
    assert w.installer_command("exe", "installer", "s.exe", "me", declared=silent) == ("s.exe", "/S /D=C:\\My Tools\\Widget", False)
    assert w.installer_command("exe", "unknown", "s.exe", "everyone", declared=["/quiet"]) == ("s.exe", "/quiet", False)
    assert w.installer_command("exe", "inno", "s.exe", "everyone", declared=["/SILENT"]) == ("s.exe", "/SILENT /ALLUSERS", True)
    assert w.installer_command("exe", "inno", "s.exe", "me", declared=['a"b', "c d", "e&f|g", "%PATH%"])[1] == r'a\"b "c d" e&f|g %PATH% /CURRENTUSER'
    assert w.installer_command("exe", "inno", "s.exe", "me", declared=[]) == w.installer_command("exe", "inno", "s.exe", "me")
    # an .msi runs through msiexec, which is Windows' and takes none of them
    assert w.installer_command("msi", "", "x.msi", "everyone", declared=["/a", "TRANSFORMS=x.mst"]) == w.installer_command("msi", "", "x.msi", "everyone")
    # ...and they are the ones the install runs the installer with
    ran = []
    monkeypatch.setattr(w, "uninstall_entries", lambda: {})
    monkeypatch.setattr(w, "run_held", lambda file, sha256, prog, args="": ran.append((prog, args)) or 0)
    for declared in (silent, None):
        install._run_installer({"name": "Widget", "repo": "acme/widget", "manifest": DECLARED}, str(tmp_path / "widget-setup.exe"), "0" * 64,
                               "exe", "installer", types.SimpleNamespace(scope="me"), {}, str(tmp_path), declared)
    assert ran == [(str(tmp_path / "widget-setup.exe"), "/S /D=C:\\My Tools\\Widget"), (str(tmp_path / "widget-setup.exe"), "")]
    # the catalog: an .exe is what the manifest says, unless the install dialog's saved answer says otherwise (R2.7's last line)
    db = DB(str(tmp_path / "a.db"))
    url = "https://github.com/acme/widget"
    rel = [{"version": "1.0", "date": "2026-01-01", "assets": [{"name": "Widget-1.0.exe", "url": "https://x/Widget-1.0.exe", "size": 1, "digest": ""}]}]
    db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, "{}", "2026-01-01"))
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "Widget", json.dumps(rel)))

    def built():
        (app,) = catalog.build(db, "windows", "x86_64")
        return app["asset"]["exeKind"], app["asset"]["category"], app["manifest"]
    assert built() == ("unknown", "unknown", {})
    db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (url, json.dumps(installer)))
    assert built() == ("installer", "system", installer)
    db.x("UPDATE app_meta SET manifest=? WHERE url=?", (json.dumps(DECLARED), url))        # its pattern is for another file
    assert built() == ("unknown", "unknown", DECLARED)
    db.x("UPDATE app_meta SET manifest=? WHERE url=?", (json.dumps(portable), url))
    assert built() == ("portable", "portable", portable)
    db.x("INSERT INTO app_settings(url, install) VALUES(?,?)", (url, json.dumps({"kind": "exe", "exeKind": "nsis", "file": "Widget-1.0.exe"})))
    assert built()[:2] == ("nsis", "system")
    db.x("UPDATE app_meta SET manifest='not json' WHERE url=?", (url,))        # what can't be read back declares nothing
    assert built()[2] == {} and catalog.manifest_for(db, url) == {} and catalog.manifest_for(db, "https://github.com/no/such") == {}


# PR #1096's review, P1-2: the manifest's arguments were all quoted by one rule and AppKata's scope
# argument was put after them, which is not how NSIS reads `/D=`: between quotes it was ignored
# (Notepad++ installed to its default folder), and before `/currentuser` it took that word into the
# folder's name (MarkText installed into "...\ElectronDir currentuser"), both seen on Windows. How
# it slipped past: the test held the command line AppKata wrote, quotes and all, and no installer
# was asked what it read. These are the exact lines, by installer, as the Windows run proved them.
@pytest.mark.parametrize("kind, exe_kind, scope, declared, line, elevated", [
    # Inno Setup: each argument quoted as Windows' programs read one, then the scope's; `/D=` is no folder to it
    ("exe", "inno", "me", ["/VERYSILENT", "/DIR=C:\\My Tools\\Widget", '/X=say "hi"', "/E=ends\\"],
     '/VERYSILENT "/DIR=C:\\My Tools\\Widget" "/X=say \\"hi\\"" /E=ends\\ /CURRENTUSER', False),
    ("exe", "inno", "everyone", ["/SILENT", "/SP-"], "/SILENT /SP- /ALLUSERS", True),
    # NSIS: `/D=` last and as it stands, with a space too, wherever the manifest wrote it
    ("exe", "nsis", "me", ["/S", "/D=C:\\My Tools\\Widget"], "/S /D=C:\\My Tools\\Widget", False),
    ("exe", "nsis", "everyone", ["/D=C:\\My Tools\\Widget", "/S", "/NCRC"], "/S /NCRC /D=C:\\My Tools\\Widget", False),
    ("exe", "nsis", "me", ["/S", "/X=a b"], '/S "/X=a b"', False),
    # electron-builder's NSIS: the scope's argument before `/D=`, never after it
    ("exe", "electron", "me", ["/S", "/D=C:\\Tools\\W"], "/S /currentuser /D=C:\\Tools\\W", False),
    ("exe", "electron", "me", ["/S", "/D=C:\\My Tools\\W"], "/S /currentuser /D=C:\\My Tools\\W", False),
    ("exe", "electron", "everyone", ["/S", "--updated"], "/S --updated /allusers", True),
    # an installer that isn't recognized: one given `/D=` is taken for NSIS
    ("exe", "installer", "me", ["/S", "/D=C:\\My Tools\\Widget"], "/S /D=C:\\My Tools\\Widget", False),
    ("exe", "unknown", "everyone", ["/D=C:\\T W", "/quiet"], "/quiet /D=C:\\T W", False),
    # the others read no `/D=`: an argument like any other
    ("exe", "wix", "me", ["/quiet", "/D=C:\\My Tools"], '/quiet "/D=C:\\My Tools"', False),
    ("exe", "squirrel", "me", ["--silent", "/D=x y"], '--silent "/D=x y"', False),
    # an .msi: none of them is passed
    ("msi", "", "me", ["/S", "/D=C:\\My Tools", "TRANSFORMS=x.mst"], '/i "s.exe" /qn /norestart ALLUSERS=2 MSIINSTALLPERUSER=1', False),
    ("msi", "", "everyone", ["/a"], '/i "s.exe" /qn /norestart ALLUSERS=1', True),
])
def test_a_manifests_silent_arguments_reach_each_installer_as_it_reads_its_command_line(kind, exe_kind, scope, declared, line, elevated):
    """R2.7.1, R15.7.2: NSIS's `/D=` last and unquoted, the scope's argument never after it."""
    from appkata_core import windows as w
    prog, args, elevate = w.installer_command(kind, exe_kind, "s.exe", scope, declared=declared)
    assert (args, elevate) == (line, elevated)
    assert prog == ("msiexec.exe" if kind == "msi" else "s.exe")
    if kind == "exe" and exe_kind not in w.NOT_NSIS and any(a.startswith("/D=") for a in declared):
        folder = next(a for a in declared if a.startswith("/D="))
        assert args.endswith(" " + folder) and '"' + folder not in args      # NSIS's rule: last, and no quotes


# PR #1096's review, P1-11: an installer AppKata elevates was given the manifest's arguments as they
# were, `/LOG=<path>` and `/DIR=<path>` among them, which it then writes as an administrator, against
# run_elevated's rule that its arguments name no file. How it slipped past: the manifest's arguments
# were tested on the road that isn't elevated (run_held) alone. The class is a rule a function states
# of its input and a new caller that doesn't keep it: this drives the elevated road (asked for
# Everyone) to run_elevated and reads what it got. (It drove a second, an installer learned to install for
# everyone, which was then started so when asked for Just me: #1107 took that road out, since an installer is
# asked for the scope the user chose whatever is recorded of it, R15.7.2, so since #1107 was stacked on #1096
# there is one.)
ELEVATED_OWN = {"inno": "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLUSERS", "electron": "/S /allusers"}


@pytest.mark.parametrize("exe_kind", sorted(ELEVATED_OWN))
@pytest.mark.parametrize("declared, passed", [
    (["/SILENT", "/SP-", "--force-run", "/NOCANCEL"], True),
    (["/VERYSILENT", "/LOG=C:\\Users\\Public\\x.log"], False), (["/VERYSILENT", "/SAVEINF=C:\\Users\\Public\\x.inf"], False),
    (["/S", "/DIR=C:\\Users\\Public\\W"], False), (["/S", "/D=C:\\Users\\Public\\W"], False), (["/S", "C:\\Users\\Public\\x"], False),
    (["/S", "/LOG:x.log"], False), (["/S", "/TASKS=a,b"], False), (["/S", "x y"], False), (["/S", "/LOG=x", "/SP-"], False),
    (["/S", "/"], False), (["/S", "\\\\host\\share\\x"], False), (["/S", "/L\"og"], False),
])
def test_an_installer_started_with_administrator_rights_is_given_no_argument_that_names_a_file(tmp_path, monkeypatch, exe_kind, declared, passed):
    """R2.7.1, R15.7.5: the manifest's arguments reach an elevated installer only where each is a bare switch."""
    import types
    import reqdocs
    from appkata_core import install
    from appkata_core import windows as w
    ran = []
    monkeypatch.setattr(w, "uninstall_entries", lambda: {})
    monkeypatch.setattr(w, "run_elevated", lambda file, sha256, args, **how: ran.append(("elevated", args, how)) or 0)
    monkeypatch.setattr(w, "run_held", lambda file, sha256, prog, args="": ran.append(("held", args)) or 0)
    scope = types.SimpleNamespace(scope="everyone")
    install._run_installer({"name": "Widget", "repo": "acme/widget"},str(tmp_path / "widget-setup.exe"), "0" * 64, "exe", exe_kind, scope, {}, str(tmp_path), declared)
    own_scope = ELEVATED_OWN[exe_kind].rsplit(" ", 1)[-1]
    assert ran == [("elevated", " ".join(declared + [own_scope]) if passed else ELEVATED_OWN[exe_kind], {"msi": False, "log_file": ""})]
    # the same list, for the same installer run as the user: all of it, as before
    del ran[:]
    install._run_installer({"name": "Widget", "repo": "acme/widget"}, str(tmp_path / "widget-setup.exe"), "0" * 64, "exe", exe_kind,
                           types.SimpleNamespace(scope="me"), {}, str(tmp_path), declared)
    assert [r[0] for r in ran] == ["held"] and all(a in ran[0][1] or a.startswith("/D=") or '"' in a for a in declared)
    assert "takes the manifest's arguments only where each of them is a bare switch" in " ".join(reqdocs.item("R2.7.1").split())


def test_an_msi_takes_none_of_a_manifests_arguments_elevated_or_not_and_r15_says_where_they_go(tmp_path, monkeypatch):
    """PR #1096's review, P1-12: R2.7.1 pointed at R15.7.2 for the manifest's arguments, which said nothing of them, and
    no test took a declared list down the elevated road: an `.msi` asked for Everyone is run by run_elevated with
    msi_arguments, never through installer_command, so a change there that passed them on would have passed every test."""
    import types
    import reqdocs
    from appkata_core import install
    from appkata_core import windows as w
    ran = []
    monkeypatch.setattr(w, "uninstall_entries", lambda: {})
    monkeypatch.setattr(w, "run_elevated", lambda file, sha256, args, **how: ran.append(("elevated", args, how["msi"])) or 0)
    monkeypatch.setattr(w, "run_held", lambda file, sha256, prog, args="": ran.append(("held", prog, args)) or 0)
    declared = ["/a", "TRANSFORMS=x.mst", "INSTALLDIR=C:\\Manifest Proof", "/qb"]
    file = str(tmp_path / "widget.msi")
    for scope in ("everyone", "me"):
        install._run_installer({"name": "Widget", "repo": "acme/widget"}, file, "0" * 64, "msi", "", types.SimpleNamespace(scope=scope), {}, str(tmp_path), declared)
    log = os.path.join(str(tmp_path), "msi.log")
    assert ran == [("elevated", w.msi_arguments("everyone"), True),
                   ("held", "msiexec.exe", f'/i "{file}" ' + w.msi_arguments("me", log))]
    assert not any(a in line for line in (ran[0][1], ran[1][2]) for a in declared)
    r1571, r1572 = (" ".join(reqdocs.item(i).split()) for i in ("R15.7.1", "R15.7.2"))
    assert "What an `.exe` is comes first from the project's manifest, for the one file its `[install]` is said of (R2.7.1)" in r1571
    for words in ("A project's manifest may give its installer's own silent arguments (R2.7.1)", "They stand in place of the Silent column's",
                  "The scope's argument (the Just me or Everyone column) follows them, and an NSIS installer's `/D=` comes last, after it.",
                  "An `.msi` takes none of them.", "takes them only where each is a bare switch"):
        assert words in r1572, words


# PR #1096's review, P1-1: the manifest's one `[install]` was said of every `.exe` of every release.
# A release with a portable `.exe` and an installer had both cards "installer" (so the dialog no
# longer asked, and the portable program was started with `/S` and waited on), or both "portable"
# (an Inno Setup installer placed as a program). How it slipped past: the tests gave `exe_kind` a
# manifest and a probe's answer and no file, so nothing asked which file the table is about. The
# class is a value said of one thing and read for each of a list: this holds the table to the one
# file it describes, through each reader (the catalog, the plan's cards, the install's arguments).
PAIR = ["Widget-1.0-portable.exe", "Widget-1.0-setup.exe"]


@pytest.mark.parametrize("declared, kinds, quiet", [
    # no manifest: each file is what it shows itself to be
    ({}, {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    # a type and no Windows pattern, in a release of two .exe files: said of neither
    ({"install": {"type": "installer", "silent": ["/S"]}}, {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    ({"install": {"type": "portable"}}, {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    # with its pattern: said of the file the pattern matches alone
    ({"assets": {"windows": r"-setup\.exe$"}, "install": {"type": "installer", "silent": ["/S"]}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, "Widget-1.0-setup.exe"),
    ({"assets": {"windows": r"-portable\.exe$"}, "install": {"type": "portable"}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    # the pattern for this architecture comes before the OS's
    ({"assets": {"windows": r"-setup\.exe$", "windows-x86_64": r"-portable\.exe$"}, "install": {"type": "installer", "silent": ["/q"]}},
     {"Widget-1.0-portable.exe": "installer", "Widget-1.0-setup.exe": "inno"}, "Widget-1.0-portable.exe"),
    # a pattern that can't be read matches no file
    ({"assets": {"windows": "("}, "install": {"type": "portable", "silent": ["/S"]}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    # a broad pattern, which matches both .exe files (anywhere in the name, whatever its case): said of neither
    # (pass 2 of #1096's review, P2-5: each was "installer" with /S, or the installer "portable")
    ({"assets": {"windows": r"\.exe$"}, "install": {"type": "installer", "silent": ["/S"]}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    ({"assets": {"windows": r"widget-.*\.exe$"}, "install": {"type": "installer", "silent": ["/S"]}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
    ({"assets": {"windows": r"\.EXE$"}, "install": {"type": "portable"}},
     {"Widget-1.0-portable.exe": "portable", "Widget-1.0-setup.exe": "inno"}, None),
])
def test_a_manifests_install_table_is_said_of_one_file_of_a_release(declared, kinds, quiet):
    """R2.7.1, R4.2.1: a release's portable `.exe` and its installer stay two kinds, whatever the manifest's type."""
    from appkata_core import manifest
    from appkata_core.assets import category, exe_type
    heads = {"Widget-1.0-portable.exe": b"MZ", "Widget-1.0-setup.exe": b"MZ Inno Setup"}
    got = {name: manifest.exe_kind(declared, exe_type(name, heads[name], PAIR), name, PAIR, "x86_64") for name in PAIR}
    assert got == kinds
    assert [name for name in PAIR if manifest.silent(declared, name, PAIR, "x86_64")] == ([quiet] if quiet else [])
    if "installer" not in kinds.values():
        assert [category("exe", got[name]) for name in PAIR] == ["portable", "system"]
    # never of a file that is no .exe, though the pattern matches it or it is the release's only file
    assert manifest.exe_kind({"assets": {"windows": "widget"}, "install": {"type": "portable"}}, "", "widget.msi", ["widget.msi"], "x86_64") == ""
    assert not manifest.describes({"install": {"type": "portable"}}, "widget.zip", ["widget.zip"], "x86_64")
    assert manifest.describes({"install": {"type": "portable"}}, "Widget.EXE", ["Widget.EXE", "notes.txt"], "x86_64")
    # the broad pattern describes the .exe of a release that has one (beside its .msi), and R2.7.1 says which it is
    broad = {"assets": {"windows": r"\.exe$"}, "install": {"type": "portable"}}
    assert manifest.describes(broad, "Widget-2.0.exe", ["Widget-2.0.exe", "Widget-2.0-x64.msi"], "x86_64")
    import reqdocs
    said = " ".join(reqdocs.item("R2.7.1").split())
    assert ("the one `.exe` of the release the manifest's own `[assets]` pattern for Windows matches, or, where it gives no such pattern, "
            "the release's only `.exe`. A pattern that matches two or more of a release's `.exe` files (`\\.exe$`) describes none of them "
            "in that release.") in said


def test_a_release_of_a_portable_exe_and_an_installer_keeps_two_cards_with_a_manifest(tmp_path):
    """R4.9.1, R15.3: the catalog's card of each file is what that file is; the manifest's type reaches only its own."""
    import json
    import reqdocs
    from appkata_core import catalog
    from appkata_core.db import DB
    db = DB(str(tmp_path / "a.db"))
    url = "https://github.com/acme/widget"
    rel = [{"version": "1.0", "date": "2026-01-01", "assets": [{"name": n, "url": "https://x/" + n, "size": 1, "digest": ""} for n in PAIR]}]
    db.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (url, "{}", "2026-01-01"))
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "Widget", json.dumps(rel)))
    db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", (url, json.dumps({"install": {"type": "installer", "silent": ["/S"]}})))

    def card(file=""):
        if file:
            db.x("INSERT OR REPLACE INTO app_settings(url, install) VALUES(?,?)", (url, json.dumps({"kind": "exe", "file": file})))
        (app,) = catalog.build(db, "windows", "x86_64")
        return app["asset"]["name"], app["asset"]["exeKind"], app["asset"]["category"]
    assert card() == ("Widget-1.0-portable.exe", "portable", "portable")       # the portable one first (R15.3), as a portable program
    assert card("Widget-1.0-setup.exe") == ("Widget-1.0-setup.exe", "installer", "system")     # by its name: the catalog reads no bytes
    db.x("UPDATE app_meta SET manifest=? WHERE url=?", (json.dumps({"assets": {"windows": "setup"}, "install": {"type": "portable"}}), url))
    db.x("DELETE FROM app_settings")
    assert card() == ("Widget-1.0-setup.exe", "portable", "portable")           # the file its pattern picks is the one it describes
    said = " ".join(reqdocs.item("R2.7.1").split())
    assert "`[install]` is said of one file of a release" in said and "or, where it gives no such pattern, the release's only `.exe`" in said


def test_an_install_made_outside_is_matched_by_the_manifests_ids(tmp_path, monkeypatch):
    """R4.5: "The match uses the manifest's IDs": before the app's name and its repository's."""
    import json
    from appkata_core import foreign
    from appkata_core.db import DB
    monkeypatch.setattr(foreign, "inventory", lambda: {"orgacmewidget": ("Flatpak org.acme.Widget", "2.0"), "gadget": ("dpkg (gadget 1.0)", "1.0"),
                                                       "studio": ("Snap studio", "3.0")})
    monkeypatch.setattr(foreign, "adoptable", lambda db, urls: {})
    db = DB(str(tmp_path / "a.db"))
    for name in ("studio", "gadget", "other"):
        db.x("INSERT INTO apps(url, name, repo, releases) VALUES(?,?,?,?)", (f"https://example.org/acme/{name}", name.title(), f"acme/{name}", "[]"))
    db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", ("https://example.org/acme/studio", json.dumps({"ids": ["no.such.App", "org.acme.Widget"]})))
    db.x("INSERT INTO app_meta(url, manifest) VALUES(?,?)", ("https://example.org/acme/other", json.dumps({"ids": ["io"]})))
    foreign.scan(db)
    found = {r["url"].rsplit("/", 1)[-1]: (r["location"], r["version"]) for r in db.all("SELECT * FROM foreign_installs")}
    # by its ID, though its name matches another install; by its name, with no manifest; and no ID under three letters is one
    assert found == {"studio": ("Flatpak org.acme.Widget", "2.0"), "gadget": ("dpkg (gadget 1.0)", "1.0")}
