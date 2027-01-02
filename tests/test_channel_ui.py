"""The package-channel glue the screens use (R16): what the Apps view and App Detail
panel show for a channel install, Explore on Flathub and the distribution, Source settings' links,
the Audit's System filter, and "Same file as … reviewed" (R10.3.4)."""

import json
import os

import pytest

from appkata_core import appstream, audit, catalog, channels, explore, flatpak
from appkata_core.autoupdate import Detection
from appkata_core.db import DB, now
from appkata_core.http import Http, Unreachable

HERE = os.path.dirname(os.path.abspath(__file__))
KEEPASSXC = "https://github.com/keepassxreboot/keepassxc"
RELEASES = [{"version": v, "date": f"2026-0{9 - i}-01T00:00:00Z", "assets": [{"name": "x.AppImage", "url": "u", "size": 1}]}
            for i, v in enumerate(("2.7.10", "2.7.9", "2.7.8", "2.7.6"))]


@pytest.fixture
def db(tmp_path):
    d = DB(str(tmp_path / "appkata.db"))
    d.x("INSERT INTO sources(url, settings, added_at) VALUES(?,?,?)", (KEEPASSXC, "{}", now()))
    d.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (KEEPASSXC, "KeePassXC", json.dumps(RELEASES)))
    return d


def _install(db, rec, version="2.7.6"):
    db.x("INSERT OR REPLACE INTO installs(url, name, version, kind, record, installed_at) VALUES(?,?,?,?,?,?)",
         (KEEPASSXC, "KeePassXC", version, rec["channel"], json.dumps(rec), now()))


def _app(db):
    return next(a for a in catalog.build(db, "linux", "x86_64") if a["url"] == KEEPASSXC)


def test_flatpak_updated_by_the_system(db):
    db.put("autoupdate", Detection(flatpak=["GNOME Software"]).as_dict())
    _install(db, {"channel": "flatpak", "flatpak": "org.keepassxc.KeePassXC", "remote": "flathub", "perms": ["Network"],
                  "pending": {"version": "2.7.10", "addedPerms": ["Home folder"]}})
    a = _app(db)
    assert a["state"] == "system" and a["ch"]["updates"] == "system" and a["ch"]["updatesBy"] == "GNOME Software"
    assert a["ch"]["label"] == "Flathub" and a["ch"]["addedPerms"] == ["Home folder"] and a["permsGrow"]
    assert a["updateTo"] == "" and a["newer"]                   # 2.7.10 is out, but the system updates it (R16.5.1)
    db.x("INSERT INTO channel_checks(url, kind, value, state, verified) VALUES(?,?,?,?,?)",
         (KEEPASSXC, "flatpak", "org.keepassxc.KeePassXC", "matches", 1))
    assert _app(db)["ch"]["label"] == "Flathub · verified"


def test_package_not_updated_offers_its_update(db):
    db.put("autoupdate", Detection().as_dict())
    _install(db, {"channel": "package", "package": "keepassxc", "manager": "dnf", "signer": "Fedora", "pkgVersion": "2.7.6-1.fc41",
                  "pending": {"version": "2.7.9-1.fc41", "projectVersion": "2.7.9"}})
    a = _app(db)
    assert a["ch"]["updates"] == "not-updated" and a["state"] == "update" and a["updateTo"] == "2.7.9"
    assert a["ch"]["behind"] == 3 and a["ch"]["label"] == "Fedora" and not a["permsGrow"]
    rec = json.loads(db.one("SELECT record FROM installs")["record"])
    _install(db, {**rec, "held": True})
    assert _app(db)["ch"]["updates"] == "held" and _app(db)["state"] == "installed"       # R16.5.6
    _install(db, {**rec, "updates": "appkata"})
    assert _app(db)["ch"]["updates"] == "appkata" and _app(db)["state"] == "update"


def test_adoptable_foreign_install(db):
    db.x("INSERT INTO foreign_installs(url, location, version, checked_at, adopt) VALUES(?,?,?,?,?)",
         (KEEPASSXC, "Flatpak org.keepassxc.KeePassXC", "2.7.9", now(), json.dumps({"kind": "flatpak", "value": "org.keepassxc.KeePassXC"})))
    a = _app(db)
    assert a["state"] == "foreign" and a["adoptable"]


class _Down(Http):
    def request(self, url, **kw):
        raise Unreachable("couldn't reach flathub.org")


def test_explore_flathub_offline_and_distro(db):
    cat = appstream.Catalog([appstream.Component("org.keepassxc.KeePassXC", "desktop-application", "KeePassXC", "Password manager",
                                                 bundle="app/org.keepassxc.KeePassXC/x86_64/stable", origin="flathub",
                                                 urls={"vcs-browser": KEEPASSXC}),
                             appstream.Component("org.keepassxc.KeePassXC.desktop", "desktop-application", "KeePassXC", "Password manager",
                                                 package="keepassxc", urls={"homepage": "https://keepassxc.org"})])
    r = explore.search(_Down(), "flathub", "password", catalog=cat)
    assert r["matches"][0]["url"] == KEEPASSXC and r["matches"][0]["link"] == "org.keepassxc.KeePassXC"
    assert "Couldn't reach Flathub" in r["note"] and "on this computer" in r["note"]
    assert explore.search(_Down(), "flathub", "password", catalog=None)["error"].startswith("Couldn't reach Flathub")
    d = explore.search(Http(), "distro", "keepass", catalog=cat)["matches"]
    assert d[0]["channel"] == "package" and d[0]["link"] == "keepassxc" and d[0]["url"] == "" and not d[0]["addable"]   # R16.2.4
    assert explore.search(Http(), "distro", "keepass", catalog=None)["error"] == "No AppStream catalog on this computer."


def test_links_without_mine(db):
    db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": "org.mine.K"}), KEEPASSXC))
    assert channels.links(db, KEEPASSXC, None, "apt")["flatpak"].source == "you"
    assert "flatpak" not in channels.links(db, KEEPASSXC, None, "apt", ignore_mine=True)       # Source settings' placeholder


def test_audit_system_filter(db):
    audit.record(db, "system", "app", "was updated outside AppKata", "KeePassXC", KEEPASSXC, {"by": "GNOME Software"})
    audit.record(db, "you", "app", "installed", "KeePassXC", KEEPASSXC)
    assert [r["actor"] for r in audit.page(db, kind="actor:system")] == ["system"]
    assert len(audit.page(db, kind="app")) == 2


def test_same_digest_and_source_settings():
    pytest.importorskip("PySide6")                       # the backend module is Qt's (the Windows tests run without it)
    from appkata.backend import _clean_source_settings, _same_digest
    # R10.3.4 (CR1, #466, the owner's decision): only a whole digest is the same file. This test held
    # the shortened "3c1f…9e07" as a match, as R10's own example wrote it: 32 of a digest's 256 bits
    full = "3c1f" + "0" * 56 + "9e07"
    assert _same_digest(full, full) and _same_digest("sha256:" + full, full) and _same_digest(" " + full.upper() + "\n", full)
    for short in ("3c1f…9e07", "3c1f...9e07", "3c1…e07", "3c1f000", full[:7], full[:32], full[:63], "…009e07", "..." + full[4:],
                  full[:32] + "…" + full[32:], "3c1f" + "0" * 56 + "9e08", full + "0", "", "sha256:", "…"):
        assert not _same_digest(short, full), short
    assert not _same_digest(full[:12], full[:12]) and not _same_digest("", "")       # nor two shortened ones that agree (a `flatpak list` commit)
    assert _clean_source_settings({"flatpak": " flathub  org.x.Y ", "package": ""}) == {"flatpak": "flathub org.x.Y"}


APPIMAGE = {"kind": "appimage", "category": "portable", "label": "AppImage"}


# ---------------------------------------------------------------- the tour's made-up channel facts (CR1.6-19)
MADE_UP = {"manager": "apt", "distro": "Ubuntu",
           "links": {KEEPASSXC: {"flatpak": {"value": "org.keepassxc.KeePassXC"}, "package": {"value": "keepassxc", "manager": "apt"},
                                 "channel": ["package", "Mara"]}},
           "facts": {KEEPASSXC: {"package": {"version": "2.7.6+dfsg.1-1build1"}}}}


def test_demo_channels_recommend(db, tmp_path):
    # the made-up facts are put in as the tour's backend puts them in (Backend.demoChannels)
    from appkata.channelui import Channels, load_demo_file
    (tmp_path / "demo-channels.json").write_text(json.dumps(MADE_UP))
    ch = Channels(db, str(tmp_path))
    ch.fake = load_demo_file(ch.data_dir)
    cards = ch.cards(KEEPASSXC, [{"kind": "appimage", "category": "portable", "label": "AppImage"}], RELEASES)
    assert [c["channel"] for c in cards] == ["package", "release", "flatpak"]
    assert cards[0]["recommended"] and cards[0]["recommendedBy"] == "Mara" and cards[0]["behind"] == 3
    assert cards[0]["label"] == "Ubuntu package"


def _this_computer_has_channels_and_no_link(monkeypatch):
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "apt")
    monkeypatch.setattr(channels, "distro_name", lambda: "Ubuntu")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    monkeypatch.setattr(flatpak, "available", lambda: False)


@pytest.mark.parametrize("switch", ["1", "the file", None], ids=["the switch set to 1", "the switch set to the file", "the file alone"])
def test_a_normal_channels_shows_no_made_up_facts_whatever_the_environment_or_the_data_folder_holds(db, tmp_path, monkeypatch, switch):
    # CR1.6-19, the owner's decision: "Only the tour can load the demo channel facts; the
    # environment switch APPKATA_DEMO_CHANNELS goes ... and a normal run can't show them." With the
    # switch set, the install dialog's links, link checks, verified flag and Recommended card came
    # from a JSON file, on cards whose Install installs that Flatpak or package for real.
    # How it slipped past: the one test of the switch was a test that it works.
    import re
    from appkata.channelui import Channels
    file = tmp_path / "demo-channels.json"
    file.write_text(json.dumps(MADE_UP))
    if switch:
        monkeypatch.setenv("APPKATA_DEMO_CHANNELS", "1" if switch == "1" else str(file))
    _this_computer_has_channels_and_no_link(monkeypatch)
    ch = Channels(db, str(tmp_path))
    assert ch.fake is None
    assert ch.links(KEEPASSXC) == {} and ch.summary(KEEPASSXC) == [] and ch.checks(KEEPASSXC, {}) == {}
    assert ch.cards(KEEPASSXC, [APPIMAGE], RELEASES) == [{"channel": "release", **APPIMAGE}]
    # and in the code that is shipped: nothing reads the switch, and the made-up facts are put in at
    # one place, the tour's slot
    src = os.path.join(HERE, "..", "src")
    puts, reads = [], []
    for folder, _, names in os.walk(src):
        for n in names:
            if n.endswith((".py", ".qml")):
                where = os.path.relpath(os.path.join(folder, n), src).replace(os.sep, "/")
                for line in open(os.path.join(folder, n), encoding="utf-8"):
                    code = line.split("#")[0] if n.endswith(".py") else line.split("//")[0]
                    reads += [where] * ("APPKATA_DEMO_CHANNELS" in code)
                    puts += [where] * bool(re.search(r"\.fake(?:\s*:[^=\n]*)?\s*=(?!=)", code)) + [where] * ("load_demo_file(" in code)
    assert reads == []
    # Channels starts with none and load_demo_file is defined, in channelui.py; the slot calls it and sets them
    assert sorted(puts) == ["appkata/backend.py"] * 2 + ["appkata/channelui.py"] * 2, puts


def _backend(tmp_path, monkeypatch, tour):
    """A real Backend on a database of its own, as app.py makes one: for the tour (`--tour`), or not."""
    pytest.importorskip("PySide6")
    import threading
    from appkata_core import foreign, sandbox
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(sandbox, "have_tools", lambda: False)
    monkeypatch.setattr(foreign, "scan", lambda db: None)
    from appkata.backend import Backend
    monkeypatch.setattr(Backend, "_heal_launchers_at_startup", lambda self: None)      # this machine's launchers aren't the test's
    before = set(threading.enumerate())
    b = Backend(db_path=str(tmp_path / "appkata.db"), heal=not tour)                 # app.py: Backend(heal=not a.tour)
    b._timer.stop()
    for t in set(threading.enumerate()) - before:
        t.join(timeout=10)
    return b


@pytest.mark.parametrize("tour", [False, True], ids=["a normal run", "the tour"])
def test_only_the_tours_backend_takes_the_made_up_channel_facts(db, tmp_path, monkeypatch, tour):
    # CR1.6-19: the second switch was the tour's own slot, backend.demoChannels, which any backend
    # obeyed where its data folder held a demo-channels.json. It does nothing outside the tour.
    (tmp_path / "demo-channels.json").write_text(json.dumps(MADE_UP))
    monkeypatch.delenv("APPKATA_DEMO_CHANNELS", raising=False)
    _this_computer_has_channels_and_no_link(monkeypatch)
    be = _backend(tmp_path, monkeypatch, tour)
    assert be.ch.fake is None and be.ch.data_dir == str(tmp_path)
    be.demoChannels(True)
    assert (be.ch.fake == MADE_UP) is tour and (be.ch.fake is None) is not tour
    assert [c["channel"] for c in be.ch.cards(KEEPASSXC, [APPIMAGE], RELEASES)] == (["package", "release", "flatpak"] if tour else ["release"])
    be.demoChannels(False)
    assert be.ch.fake is None


# ---------------------------------------------------------------- a remote other than Flathub (R16.3.4; CR1.3-38)
VENDOR_APP = "org.keepassxc.KeePassXC"


@pytest.fixture
def vendor(db, monkeypatch):
    """The app's Flatpak link names the remote `vendor`, and a Trust recommends its Flatpak. flatpak
    is the stub of tests/test_channels.py: Flathub for all users, and `vendor` for whom the test says."""
    from test_channels import TwoInstallations
    fp = TwoInstallations(system=["flathub"])
    fp.offer(VENDOR_APP, "2.7.10", "c" * 64)
    monkeypatch.setattr(flatpak, "run", fp)
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(channels, "distro_name", lambda: "Ubuntu")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": f"vendor {VENDOR_APP}"}), KEEPASSXC))
    tid = db.x("INSERT INTO trusts(url, name, own, score, verified_commit) VALUES(?,?,?,?,?)",
               ("https://example.com/mara/r", "Mara", 0, 4, "abc")).lastrowid
    db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, KEEPASSXC, "KeePassXC", json.dumps({"channel": "flatpak"})))
    return fp


@pytest.mark.parametrize("who, why", [
    ("nobody", "The vendor Flatpak remote isn't set up on this computer"),
    ("all users only", "The vendor Flatpak remote is set up for all users only, not for you"),
    ("the user", "")])
def test_the_card_of_a_flatpak_whose_remote_the_user_doesnt_have_is_shown_last_and_says_why(db, tmp_path, vendor, who, why):
    """The card could be chosen like any other, and Install then asked "Add Flathub?" without end."""
    from appkata.channelui import Channels
    vendor.remotes = {False: ["vendor"] * (who == "the user"), True: ["flathub"] + ["vendor"] * (who == "all users only")}
    cards = Channels(db, str(tmp_path)).cards(KEEPASSXC, [APPIMAGE], RELEASES)
    fl = next(c for c in cards if c["channel"] == "flatpak")
    assert (fl["label"], fl["value"], fl["remote"]) == ("vendor", VENDOR_APP, "vendor")          # shown either way
    assert fl.get("unavailable", "") == why
    if why:
        assert [c["channel"] for c in cards] == ["release", "flatpak"]
        assert [c["recommended"] for c in cards] == [True, False] and "recommendedBy" not in fl
    else:
        assert [c["channel"] for c in cards] == ["flatpak", "release"]
        assert [c["recommended"] for c in cards] == [True, False] and fl["recommendedBy"] == "Mara"
    assert not vendor.ran("remote-add") and not vendor.ran("install")


def test_the_card_of_a_flathub_flatpak_says_so_where_the_users_flathub_remote_isnt_flathub(db, tmp_path, vendor):
    """R16.3.4, R16.1.2 (pr-review of #779, B1-1): the card could be chosen, and the install then
    came from whatever repository had taken Flathub's name."""
    from appkata.channelui import Channels
    db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": VENDOR_APP}), KEEPASSXC))
    vendor.remotes = {False: ["flathub"], True: []}
    vendor.urls["flathub"] = "https://elsewhere.example/repo/"
    cards = Channels(db, str(tmp_path)).cards(KEEPASSXC, [APPIMAGE], RELEASES)
    fl = next(c for c in cards if c["channel"] == "flatpak")
    assert fl["unavailable"] == "Your flathub Flatpak remote isn't Flathub: it fetches from https://elsewhere.example/repo/"
    assert "version" not in fl and "commit" not in fl                # nothing on the card is read from that remote
    assert [c["channel"] for c in cards] == ["release", "flatpak"]
    assert [c["recommended"] for c in cards] == [True, False] and "recommendedBy" not in fl
    vendor.urls["flathub"] = "https://dl.flathub.org/repo/"          # and with Flathub itself under the name, the card is as ever
    cards = Channels(db, str(tmp_path)).cards(KEEPASSXC, [APPIMAGE], RELEASES)
    fl = next(c for c in cards if c["channel"] == "flatpak")
    assert "unavailable" not in fl and fl["version"] == "2.7.10" and fl["recommendedBy"] == "Mara"
    assert not vendor.ran("remote-add") and not vendor.ran("install")


def test_the_card_of_the_flatpak_that_is_installed_can_be_chosen_whoever_has_its_remote(db, tmp_path, vendor):
    """Install options… on a copy adopted from the system's installation (R16.4.2): its card is
    where who updates it is chosen (R16.5.3), and nothing is installed from the remote."""
    from appkata.channelui import Channels
    vendor.remotes[True].append("vendor")
    vendor.put(VENDOR_APP, system=True, remote="vendor")
    _install(db, {"channel": "flatpak", "flatpak": VENDOR_APP, "remote": "vendor", "installation": "system", "adopted": True}, "2.7.10")
    cards = Channels(db, str(tmp_path)).cards(KEEPASSXC, [APPIMAGE], RELEASES)
    assert [(c["channel"], c.get("unavailable", "")) for c in cards] == [("flatpak", ""), ("release", "")]


@pytest.mark.parametrize("remote, label", [("flathub", "Flathub · verified"), ("vendor", "vendor")])
def test_a_flatpak_on_another_remote_is_named_by_its_remote_and_shows_nothing_of_flathubs_check(db, tmp_path, vendor, remote, label):
    """R16.1.4, R16.6.1 (CR1.6-8): Flathub's check is kept by the app ID. The install dialog's card,
    App Detail's channels and the installed copy's own label showed it for a link, and a copy, of
    any remote: "vendor · verified", "Matches the project", "Built by Flathub from <tag>"."""
    from appkata.channelui import Channels
    import reqdocs
    db.x("INSERT INTO channel_checks(url, kind, value, state, verified, built_from) VALUES(?,?,?,?,?,?)",
         (KEEPASSXC, "flatpak", VENDOR_APP, "matches", 1, "2.7.10"))
    db.x("UPDATE sources SET settings=? WHERE url=?", (json.dumps({"flatpak": f"{remote} {VENDOR_APP}"}), KEEPASSXC))
    db.x("DELETE FROM reviews")                          # no Trust's Channel line: R16.3.2's own order
    vendor.remotes[False] = ["flathub", "vendor"]
    flathub = remote == "flathub"
    shown = (1, "matches", "2.7.10") if flathub else (None, "unchecked", "")
    ch = Channels(db, str(tmp_path))
    cards = ch.cards(KEEPASSXC, [APPIMAGE], RELEASES)
    assert [c["channel"] for c in cards] == (["flatpak", "release"] if flathub else ["release", "flatpak"])
    fl = next(c for c in cards if c["channel"] == "flatpak")
    assert (fl["label"], fl["remote"], fl["recommended"]) == ("Flathub" if flathub else "vendor", remote, flathub)
    assert (fl["verified"], fl["state"], fl["builtFrom"]) == shown            # the chip, the check, "Built by Flathub from"
    (s,) = ch.summary(KEEPASSXC)
    assert (s["label"], s["verified"], s["check"]) == (label, shown[0], shown[1])
    _install(db, {"channel": "flatpak", "flatpak": VENDOR_APP, "remote": remote}, "2.7.10")
    view = _app(db)["ch"]
    assert (view["label"], view["verified"], view["check"], view["builtFrom"]) == (label, shown[0], "matches" if flathub else "", shown[2])
    assert "The remote's name alone (R16.1.2), for a Flatpak on a remote other than Flathub" in " ".join(reqdocs.item("R16.6.1").split())
    assert "has that remote's name in place of \"Flathub\"" in " ".join(reqdocs.item("R16.3.1").split())


def test_the_channels_other_trusts_link_have_cards_of_their_own_apart_from_the_apps(db, tmp_path, vendor):
    """The owner's decision of Jan 1 (#1158): the install dialog shows them once "Show additional channels…" is
    clicked. Each is a channel's card as the app's own are, with the Trust whose line it is, and never Recommended."""
    from appkata.channelui import Channels
    vendor.remotes = {False: ["vendor"], True: ["flathub"]}
    vendor.offer("org.example.Other", "3.0", "e" * 64)
    ch = Channels(db, str(tmp_path))
    assert ch.more_cards(KEEPASSXC, RELEASES) == []            # (Mara alone reviews it, and hers are the app's)
    tid = db.x("INSERT INTO trusts(url, name, own, score, verified_commit) VALUES(?,?,?,?,?)", ("https://example.com/kenji/r", "Kenji", 0, 2, "abc")).lastrowid
    db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, KEEPASSXC, "KeePassXC", json.dumps({"flatpak": "org.example.Other"})))
    cards = ch.cards(KEEPASSXC, [APPIMAGE], RELEASES)
    assert [(c["channel"], c.get("value", "")) for c in cards] == [("flatpak", VENDOR_APP), ("release", "")] and cards[0]["recommendedBy"] == "Mara"
    [other] = ch.more_cards(KEEPASSXC, RELEASES)
    assert (other["channel"], other["value"], other["remote"], other["label"], other["linkedBy"], other["via"]) == ("flatpak", "org.example.Other", "flathub", "Flathub", "Kenji", "Kenji")
    assert other["linkedSays"] == "Recommended by Kenji"
    # ...and one several Trusts link says how many, on its one card
    lee = db.x("INSERT INTO trusts(url, name, own, score, verified_commit) VALUES(?,?,?,?,?)", ("https://example.com/lee/r", "Lee", 0, 1, "abc")).lastrowid
    db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (lee, KEEPASSXC, "KeePassXC", json.dumps({"flatpak": "org.example.Other"})))
    [both] = ch.more_cards(KEEPASSXC, RELEASES)
    assert (both["linkedBy"], both["linkedSays"], both["recommended"]) == ("Kenji", "Recommended by 2 other trusts", False)
    db.x("DELETE FROM reviews WHERE trust_id=?", (lee,))
    db.x("DELETE FROM trusts WHERE id=?", (lee,))
    assert other["recommended"] is False and "recommendedBy" not in other and other["state"] == "unchecked" and other["version"] == "3.0"
    assert "unavailable" not in other and "updater" in other
    # one on a remote the user doesn't have says so, as the app's own card does (R16.3.4)
    db.x("UPDATE reviews SET settings=? WHERE trust_id=?", (json.dumps({"flatpak": "elsewhere org.example.Other"}), tid))
    [other] = ch.more_cards(KEEPASSXC, RELEASES)
    assert (other["label"], other["remote"], other["unavailable"]) == ("elsewhere", "elsewhere", "The elsewhere Flatpak remote isn't set up on this computer")
    # the channel the app is linked to already is no other one; and the tour, whose facts are made up, has none
    db.x("UPDATE reviews SET settings=? WHERE trust_id=?", (json.dumps({"flatpak": f"vendor {VENDOR_APP}"}), tid))
    assert ch.more_cards(KEEPASSXC, RELEASES) == []
    db.x("UPDATE reviews SET settings=? WHERE trust_id=?", (json.dumps({"flatpak": "org.example.Other"}), tid))
    ch.fake = {"links": {}}
    assert ch.more_cards(KEEPASSXC, RELEASES) == []
    assert not vendor.ran("remote-add") and not vendor.ran("install")
