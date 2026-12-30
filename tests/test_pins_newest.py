"""scripts/pins-newest.py, which enforces the pin cooldown (docs/build.md, "Pinned inputs"): a pin moves
only to a release at least 14 days old. Offline: how it chooses, and that its inventory holds every pin
the repository has, so a pin added later isn't left out of the check.

How the class got in: pins were bumped to the newest release of each input, whatever its age (the
0.1.0 re-cut, 2026-11-07, until the owner asked about a cooldown). Nothing read a pin's age."""

import datetime as dt
import glob
import importlib.util
import os
import re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_spec = importlib.util.spec_from_file_location("pins_newest", os.path.join(ROOT, "scripts", "pins-newest.py"))
pn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pn)

T = dt.datetime(2026, 11, 8, tzinfo=dt.timezone.utc)


def d(days):
    return T - dt.timedelta(days=days)


def test_newest_is_by_version_not_by_date():
    # 6.11.3 came out after 6.12.0: the newest eligible is still 6.12.0
    rel = [("6.11.2", d(81)), ("6.12.0", d(31)), ("6.11.3", d(13))]
    assert pn.newest(rel, d(14)) == ("6.12.0", d(31))


def test_newest_leaves_out_what_is_younger_than_the_cutoff():
    rel = [("9.1.1", d(141)), ("9.2.0", d(12))]
    assert pn.newest(rel, d(14))[0] == "9.1.1"
    assert pn.newest(rel)[0] == "9.2.0"


def test_newest_leaves_out_prereleases_and_what_is_at_or_past_the_ceiling():
    rel = [("6.12.0", d(31)), ("6.13.0rc1", d(40)), ("6.13.0", d(20))]
    assert pn.newest(rel, d(14), ceiling="6.13")[0] == "6.12.0"
    assert pn.newest(rel, d(14))[0] == "6.13.0"


def test_a_python_build_version_sorts_by_version_then_build():
    rel = [("3.14.8+20261013", d(25)), ("3.14.9+20261021", d(18)), ("3.14.10+20261026", d(13))]
    assert pn.newest(rel, d(14), plain=False)[0] == "3.14.9+20261021"
    assert pn.newest(rel, plain=False)[0] == "3.14.10+20261026"


def test_versions_compare_as_numbers():
    assert pn.vkey("3.14.10") > pn.vkey("3.14.9")
    assert pn.vkey("v7.0.1") == (7, 0, 1)


def _pins(kind):
    return {(p["name"], p["pinned"]) for p in pn.inventory() if p["kind"] == kind}


def test_every_pip_pin_in_the_repository_is_in_the_inventory():
    # any name==version in a script or packaging file, wherever it is: one outside pins-newest.py's
    # FILES fails here until FILES names its file
    have = _pins("pypi")
    files = glob.glob(os.path.join(ROOT, "scripts", "**", "*.sh"), recursive=True) + \
        glob.glob(os.path.join(ROOT, "packaging", "**", "*"), recursive=True)
    for path in files:
        if not os.path.isfile(path) or path.endswith((".png", ".ico", ".svg", ".asc")):
            continue
        for name, version in re.findall(r"(?<![\w.-])([A-Za-z][\w.-]*)==([0-9][\w.]*)", open(path, errors="replace").read()):
            assert (name, version) in have, f"{os.path.relpath(path, ROOT)}: {name}=={version} isn't in pins-newest.py's inventory"


def test_every_package_installed_by_a_variable_is_in_the_inventory():
    have = {n for n, _ in _pins("pypi")}
    for name in ["PySide6-Essentials", "shiboken6", "pyinstaller", "truststore", "google-re2"]:
        assert name in have
    # and any name==$VAR a script or a packaging file installs, wherever it is: a variable PIP_VARS
    # doesn't name would leave its package's age unchecked (google-re2 came in by one, CR1 #249)
    files = glob.glob(os.path.join(ROOT, "scripts", "**", "*.sh"), recursive=True) + \
        glob.glob(os.path.join(ROOT, "packaging", "**", "*"), recursive=True)
    for path in files:
        if not os.path.isfile(path) or path.endswith((".png", ".ico", ".svg", ".asc")):
            continue
        for name, var in re.findall(r"(?<![\w.-])([A-Za-z][\w.-]*)==\$\{?(\w+)\}?", open(path, errors="replace").read()):
            assert name in pn.PIP_VARS.get(var, []), f"{os.path.relpath(path, ROOT)}: {name}==${var} isn't in pins-newest.py's PIP_VARS"
            assert name in have, f"{os.path.relpath(path, ROOT)}: {name}==${var} has no value pins-newest.py's FILES give"


def test_every_npm_package_the_mockups_image_takes_is_in_the_inventory_at_its_version(monkeypatch):
    # CR1 #1024: resvg, which draws the mockups, was pinned nowhere. Its two packages are one version (RESVG_JS),
    # each with its integrity, and the cooldown's check reads the registry's day for that version.
    env = open(os.path.join(ROOT, "packaging", "versions.env"), encoding="utf-8").read()
    version = re.search(r"^RESVG_JS=(\S+)$", env, re.M).group(1)
    assert pn.final(version) and _pins("npm") == {("@resvg/resvg-js", version), ("@resvg/resvg-js-linux-x64-gnu", version)}
    for var in ("RESVG_JS_INTEGRITY", "RESVG_JS_LINUX_X64_GNU_INTEGRITY"):
        assert re.search(rf"^{var}=sha512-[A-Za-z0-9+/]{{86}}==$", env, re.M), var
    # every name the script fetches at that version is one of them
    script = open(os.path.join(ROOT, "scripts", "render-mockups.sh"), encoding="utf-8").read()
    fetched = re.findall(r"pinned (resvg-js[\w-]*) '\$(\w+)'", script)
    assert [f"@resvg/{name}" for name, _ in fetched] == pn.NPM_VARS["RESVG_JS"] and "@resvg/\\$1/-/\\$1-$RESVG_JS.tgz" in script
    assert [var for _, var in fetched] == ["RESVG_JS_INTEGRITY", "RESVG_JS_LINUX_X64_GNU_INTEGRITY"]
    # the registry's record: each version's day, with the two entries that are no version left out
    asked = []
    record = {"versions": {"2.6.2": {}, "2.7.0": {}, "2.8.0-alpha.1": {}},
              "time": {"created": "2021-01-01T00:00:00.000Z", "modified": "2026-11-07T00:00:00.000Z", "2.6.2": "2024-03-26T13:43:37.598Z",
                       "2.7.0": "2026-11-01T00:00:00.000Z", "2.8.0-alpha.1": "2026-11-07T00:00:00.000Z", "2.5.0": "2023-01-01T00:00:00.000Z"}}
    monkeypatch.setattr(pn, "_get", lambda url, *a, **k: (asked.append(url), record)[1])
    rel = pn.npm_releases("@resvg/resvg-js")
    assert asked == ["https://registry.npmjs.org/@resvg%2Fresvg-js"] and sorted(v for v, _ in rel) == ["2.6.2", "2.7.0", "2.8.0-alpha.1"]
    r = pn.check({"kind": "npm", "name": "@resvg/resvg-js", "pinned": "2.6.2", "where": "f"}, T, 14)
    assert (r["age"], r["young"]) == ((T - pn._time("2024-03-26T13:43:37.598Z")).days, False)
    assert r["eligible"].startswith("2.6.2 ") and r["latest"].startswith("2.7.0 ")         # 2.7.0 is a week old; an alpha is no release
    young = pn.check({"kind": "npm", "name": "@resvg/resvg-js", "pinned": "2.7.0", "where": "f"}, T, 14)
    assert young["young"] and young["age"] == 7


def test_the_fonts_the_mockups_are_drawn_with_are_installed_at_their_pinned_versions():
    # #1057's review, P1-9 (the owner's question, built by its recommendation). #1024's fault was a font and a resvg
    # pinned nowhere; resvg got its pin and the two fonts were still "the image's own": whatever version Ubuntu's
    # archive has on the day the image is built, since the digest pins the base image and `apt-get update` then reads
    # today's archive. A later update of either font would have changed every mockup from the same recipe, with no
    # commit. The class is #1024's own, "what draws an image named by something that moves", so each package that
    # draws is asked for at a version packaging/versions.env names, and apt fails the build where the archive has
    # another (it installs the version asked for or nothing).
    env = open(os.path.join(ROOT, "packaging", "versions.env"), encoding="utf-8").read()
    script = open(os.path.join(ROOT, "scripts", "render-mockups.sh"), encoding="utf-8").read()
    # the fonts the renderer names, and the one that comes with DejaVu Sans Mono and draws what Cantarell lacks
    fonts = {"fonts-cantarell": "FONTS_CANTARELL", "fonts-dejavu-core": "FONTS_DEJAVU", "fonts-dejavu-mono": "FONTS_DEJAVU"}
    render = open(os.path.join(ROOT, "screenshots", "src", "render.js"), encoding="utf-8").read()
    assert "const SANS = 'Cantarell', MONO = 'DejaVu Sans Mono';" in render and "loadSystemFonts: true" in render
    named = next(line for line in script.splitlines() if line.startswith("_fonts="))
    assert dict(re.findall(r"(fonts-[\w-]+)=\$(\w+)", named)) == fonts and named.count("fonts-") == len(fonts), named
    for var in set(fonts.values()):
        assert re.search(rf"^{var}=\d[\w.+~:]*-\d[\w.+~]*$", env, re.M), var           # a Debian version whole, its revision too
    # apt is asked for each at its version, and for no font besides
    install = next(line for line in script.splitlines() if "apt-get install" in line)
    assert " $_fonts " in install and "fonts-" not in install, install
    # ...and the build stops where the image holds a font package that isn't one of them at its version: what is
    # installed (`ii`), of every package named fonts-*, is that list and nothing more
    held = next(line for line in script.splitlines() if "dpkg-query" in line)
    assert held.startswith('RUN test \\"\\$(dpkg-query -W -f ') and "'fonts-*'" in held and held.endswith("= '$_fonts '"), held
    assert script.index(install) < script.index(held) < script.index("pinned resvg-js")


def test_every_image_url_and_action_pin_is_in_the_inventory():
    env = open(os.path.join(ROOT, "packaging", "versions.env"), encoding="utf-8").read()
    images = {i.split("@")[0] for i in re.findall(r"^\w+_IMAGE=(\S+)", env, re.M)}
    assert images and images == {n for n, _ in _pins("docker")}
    assert len(re.findall(r"^\w+_URL=https://github\.com/", env, re.M)) == len(_pins("release"))
    assert {n for n, _ in _pins("python")} == {"python-build-standalone"}
    uses = set()
    for path in glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")):
        uses |= set(re.findall(r"uses:\s*([\w.-]+/[\w.-]+)@", open(path, encoding="utf-8").read()))
    assert uses and uses == {n for n, _ in _pins("action")}, "a workflow's action without '# vX.Y.Z' after its SHA"


def test_a_pin_younger_than_the_min_age_fails_unless_allowed(monkeypatch, capsys):
    monkeypatch.setattr(pn, "inventory", lambda: [{"kind": "pypi", "name": "x", "pinned": "2.0", "where": "f"}])
    monkeypatch.setattr(pn, "pypi_releases", lambda name: [("1.0", d(100)), ("2.0", d(3))])
    assert pn.main(["--min-age", "14"], now=T) == 1
    assert "too new" in capsys.readouterr().out
    assert pn.main(["--min-age", "14", "--allow", "x"], now=T) == 0
    assert pn.main(["--min-age", "2"], now=T) == 0


# Images (the container runs' distributions pinned by digest, the owner, 2026-12-23). How the class got
# in: an image's age was the day its builder says it was built (its config's `created`), not the day it
# was published, and only the tag's image of today was looked at, so a tag that had just moved left a
# pin no older digest to move to.
def _digest(c):
    return "sha256:" + c * 64


def _image_pin(pinned="p"):
    return {"kind": "docker", "name": "ubuntu:24.04", "pinned": _digest(pinned), "where": "f"}


def test_an_image_moves_to_the_newest_digest_published_min_age_ago(monkeypatch):
    # the tag moved 3 days ago; its dated tags hold older images: the newest at least 14 days old wins
    monkeypatch.setattr(pn, "hub_tags", lambda image: [(_digest("c"), d(3)), (_digest("c"), d(3)), (_digest("b"), d(20)),
                                                       (_digest("p"), d(55)), (_digest("a"), d(30))])
    r = pn.check(_image_pin(), T, 14)
    assert (r["age"], r["young"]) == (55, False)
    assert r["eligible"] == "bbbbbbbbbbbb (20 d)"
    assert r["latest"] == "cccccccccccc (3 d)"


def test_an_image_on_several_tags_is_as_old_as_the_earliest(monkeypatch):
    monkeypatch.setattr(pn, "hub_tags", lambda image: [(_digest("p"), d(10)), (_digest("p"), d(20))])
    r = pn.check(_image_pin(), T, 14)
    assert (r["age"], r["eligible"]) == (20, "the pinned one")


def test_an_image_no_tag_holds_is_dated_by_its_build(monkeypatch):
    monkeypatch.setattr(pn, "hub_tags", lambda image: [(_digest("c"), d(5))])
    monkeypatch.setattr(pn, "docker_created", lambda image, digest: d(70))
    r = pn.check(_image_pin(), T, 14)
    assert r["age"] == 70 and "dated by its build" in r["note"]
    assert r["eligible"] == "the pinned one"
    assert r["eligible"] != "cccccccccccc (5 d)"


def test_a_young_image_pin_fails_and_none_is_eligible_before_its_day(monkeypatch, capsys):
    monkeypatch.setattr(pn, "inventory", lambda: [_image_pin()])
    monkeypatch.setattr(pn, "hub_tags", lambda image: [(_digest("c"), d(2)), (_digest("p"), d(9))])
    r = pn.check(_image_pin(), T, 14)
    assert r["young"] and r["eligible"] == "none (the oldest it knows is 9 d old: eligible in 5 d)"
    assert pn.main(["--min-age", "14"], now=T) == 1
    assert "too new" in capsys.readouterr().out


def test_an_images_history_is_its_dated_tags_only(monkeypatch):
    # Docker Hub's answers, as it gives them: the tag, then the tags whose name has the filter in it
    tag = {"digest": _digest("c"), "last_updated": "2026-11-05T00:00:00Z", "tag_last_pushed": "2026-11-05T00:00:00Z"}
    page = {"results": [
        {"name": "noble-20261024.1", "digest": _digest("p"), "last_updated": "2026-10-29T04:04:38Z"},
        {"name": "noble-20260930", "digest": _digest("a"), "last_updated": "2026-10-17T04:04:39Z", "tag_last_pushed": "2026-10-17T04:04:39Z"},
        {"name": "noble", "digest": _digest("x"), "last_updated": "2026-01-01T00:00:00Z"},
        {"name": "noble-backports-20261001", "digest": _digest("y"), "last_updated": "2026-01-01T00:00:00Z"},
        {"name": "noble-20261001-slim", "digest": _digest("z"), "last_updated": "2026-01-01T00:00:00Z"},
    ]}
    asked = []

    def get(url, headers=None, raw=False):
        asked.append(url)
        return page if "/tags?" in url else tag
    monkeypatch.setattr(pn, "_get", get)
    got = pn.hub_tags("ubuntu:24.04")
    assert asked == ["https://hub.docker.com/v2/repositories/library/ubuntu/tags/24.04",
                     "https://hub.docker.com/v2/repositories/library/ubuntu/tags?page_size=100&name=noble-"]
    assert [g[0][7] for g in got] == ["c", "p", "a"]
    assert got[1][1] == dt.datetime(2026, 10, 29, 4, 4, 38, tzinfo=dt.timezone.utc)
    asked.clear()
    assert pn.hub_tags("linuxmintd/mint22.3-amd64") == [(_digest("c"), dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc))]
    assert asked == ["https://hub.docker.com/v2/repositories/linuxmintd/mint22.3-amd64/tags/latest"]


def test_every_pinned_image_with_dated_tags_names_them():
    # an image whose repository keeps dated tags, pinned without HISTORY naming them, could only move
    # to its tag's image of the day: ubuntu's and debian's keep them (linuxmintd's don't)
    for name, _ in _pins("docker"):
        if name.split(":")[0] in ("ubuntu", "debian"):
            assert name in pn.HISTORY, name


# Downloads pinned by a GitHub release (Neovim's and Obsidian's AppImages joined appimagetool and the
# AppImage runtime on 2026-12-23). How the class got in: a pin's "newest eligible" was the project's
# newest release old enough, whatever files it had, and not every release carries the pinned one: an
# Obsidian release is sometimes an update to the app's own files alone, with no AppImage to move to.
def _release(tag, days, names, **more):
    return {"tag_name": tag, "published_at": d(days).isoformat(), "draft": False, "prerelease": False,
            "assets": [{"name": n} for n in names], **more}


def test_a_download_moves_only_to_a_release_that_carries_its_file(monkeypatch):
    pin = {"kind": "release", "name": "obsidianmd/obsidian-releases", "pinned": "v1.15.1", "where": "f", "asset": "Obsidian-1.15.1.AppImage"}
    monkeypatch.setattr(pn, "_github", lambda path: [
        _release("v1.16.2", 1, ["Obsidian-1.16.2.AppImage", "obsidian-1.16.2.asar.gz"]),
        _release("v1.15.2", 20, ["obsidian-1.15.2.asar.gz"]),                 # old enough, and no AppImage
        _release("v1.15.1", 41, ["Obsidian-1.15.1.AppImage", "Obsidian-1.15.1-arm64.AppImage"]),
        _release("v1.14.5", 62, ["Obsidian-1.14.5.AppImage"])])
    r = pn.check(pin, T, 14)
    assert (r["age"], r["young"]) == (41, False)
    assert r["eligible"] == "v1.15.1 (41 d)" and r["latest"] == "v1.16.2 (1 d)"
    assert "Obsidian-VERSION.AppImage" in r["note"]
    # a file named the same in every release, among a project's moving tags and prereleases
    pin = {"kind": "release", "name": "neovim/neovim", "pinned": "v0.12.7", "where": "f", "asset": "nvim-linux-x86_64.appimage"}
    monkeypatch.setattr(pn, "_github", lambda path: [
        _release("nightly", 0, ["nvim-linux-x86_64.appimage"], prerelease=True),
        _release("v0.13.0", 15, ["nvim-linux-x86_64.appimage", "nvim-win64.zip"]),
        _release("stable", 15, ["nvim-linux-x86_64.appimage"]),
        _release("v0.12.8", 16, ["nvim-win64.zip"]),
        _release("v0.12.7", 22, ["nvim-linux-x86_64.appimage"])])
    r = pn.check(pin, T, 14)
    assert (r["age"], r["eligible"], r["latest"]) == (22, "v0.13.0 (15 d)", "v0.13.0 (15 d)")
    assert pn.check(pin, T, 16)["eligible"] == "v0.12.7 (22 d)"               # not v0.12.8, which has no AppImage


def test_every_download_pin_names_the_file_a_release_must_carry():
    env = open(os.path.join(ROOT, "packaging", "versions.env")).read()
    urls = re.findall(r"^\w+_URL=(https://github\.com/\S+)", env, re.M)
    pins = [p for p in pn.inventory() if p["kind"] == "release"]
    assert sorted(p["asset"] for p in pins) == sorted(u.rsplit("/", 1)[1] for u in urls)
    assert {"nvim-linux-x86_64.appimage", "appimagetool-x86_64.AppImage"} <= {p["asset"] for p in pins}
    assert any(re.fullmatch(r"Obsidian-[\d.]+\.AppImage", p["asset"]) for p in pins)
