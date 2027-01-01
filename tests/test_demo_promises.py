"""Every tour screen says what it needs from the demo data (review 3, R3-24).

How R3-24 slipped past: the tour checked that its text fits its boxes (R3-22) and that the demo
data held no failed sync (9d41e51), and each regenerated screen was viewed. Nothing compared a
screen with what screenshots/README.md says it shows, so a state staged once drifted unnoticed:
the minimum age that held Zettlr 4.8.0 back ran out on 2026-10-08, and the Windows set never had a
held update (Zettlr updates itself there). `scripts/demo_data.py check`, run before each tour, now
checks each claim the README makes about a screen's data on each platform. This test keeps its
list whole: a screen the tour takes has an entry, and a Linux-only screen's claims say so.
"""

import ast
import importlib.util
import os

from test_requirements_trace import _finding_exists

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def _demo():
    spec = importlib.util.spec_from_file_location("demo_data", os.path.join(ROOT, "scripts", "demo_data.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tour(windows_only=False):
    """tour.py's screen names and its Linux-only set, read without starting Qt: the screens of both systems
    and Linux's own, then those Windows alone has (`windows_only`: only these)."""
    with open(os.path.join(ROOT, "src", "appkata", "tour.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    names, windows, linux_only = [], [], set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "STEPS":
                names = [step.elts[0].value for step in node.value.elts]
            elif node.targets[0].id == "WINDOWS_STEPS":
                windows = [step.elts[0].value for step in node.value.elts]
            elif node.targets[0].id == "LINUX_ONLY":
                linux_only = ast.literal_eval(node.value)
    return (windows if windows_only else names + windows), linux_only


def test_every_tour_screen_has_an_entry():
    names, _ = _tour()
    promises = _demo().PROMISES
    assert len(names) > 50
    assert [n for n in names if n not in promises] == []
    assert [n for n in promises if n not in names and n != "every screen"] == []
    # ...the screens Windows alone has among them. They had none: the tour's Windows steps were a list made only on
    # Windows, which nothing here read, so what screenshots/README.md says of W02 was checked of no data
    windows, _ = _tour(windows_only=True)
    assert {"W01-close-app", "W02-install-options", "W03-msvcrt", "W07-install-for"} <= set(windows) <= set(promises)


def test_a_windows_only_screen_makes_no_claim_for_linux():
    windows, linux_only = _tour(windows_only=True)
    assert windows and not set(windows) & linux_only
    for screen in windows:
        claims = _demo().PROMISES[screen]
        assert isinstance(claims, str) or all(c[2:] == ("windows",) for c in claims), screen


def test_an_entry_checks_something_or_says_why():
    for screen, claims in _demo().PROMISES.items():
        if isinstance(claims, str):
            assert claims.strip(), screen
        else:
            assert claims, screen
            for claim in claims:
                assert isinstance(claim[0], str) and callable(claim[1]) and claim[2:] in ((), ("linux",), ("windows",)), (screen, claim)


def test_a_linux_only_screen_makes_no_claim_for_windows():
    _, linux_only = _tour()
    for screen, claims in _demo().PROMISES.items():
        if screen in linux_only and not isinstance(claims, str):
            assert all(c[2:] == ("linux",) for c in claims), screen


def test_each_claim_still_wrong_names_its_finding():
    demo = _demo()
    for wrong, finding in demo.STILL_WRONG.items():
        screen, _, rest = wrong.partition(" (")
        platform, _, text = rest.partition("): ")
        assert platform in ("linux", "windows"), wrong
        claims = demo.PROMISES[screen]
        assert any(c[0] == text for c in claims), wrong
        assert _finding_exists(finding), (wrong, finding)


def _a_zone_where_its_about_noon(now):
    """The UTC offset of a tour run about noon, now. stage stops before the tour's day has room for
    today's Audit entries (00:40 there, test_the_audit_groups_by_day_the_same_at_any_hour_of_the_tour),
    so a test of something else that stages at the real hour in UTC failed from 00:00 to 00:36 UTC
    (issue #13). Noon there, whatever the hour here: UTC-11 to UTC+12."""
    h = 12 - now.hour
    return f"{'+' if h >= 0 else '-'}{abs(h):02d}:00"


def test_stage_holds_the_newest_release_with_days_to_go(tmp_path):
    """stage sets the minimum age so HELD's newest release has HELD_DAYS_LEFT days to go, whatever
    the hour, in the database and in Settings, and puts the sync times 50 minutes back."""
    import json
    from datetime import datetime, timedelta, timezone

    from appkata_core import catalog
    from appkata_core.db import DB

    demo = _demo()
    now = datetime.now(timezone.utc)
    for age in (36.01, 36.5, 36.99, 3.2):
        d = tmp_path / str(age)
        d.mkdir()
        (d / "gui.json").write_text(json.dumps({"minAgeDefault": 20}))
        rels = [{"version": "4.8.0", "date": (now - timedelta(days=age)).isoformat(), "assets": [{"name": "a"}]},
                {"version": "4.7.0", "date": (now - timedelta(days=age + 50)).isoformat(), "assets": [{"name": "a"}]}]
        db = DB(str(d / "appkata.db"))
        db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (demo.GH + demo.HELD, "Zettlr", json.dumps(rels)))
        demo.stage(str(d), _a_zone_where_its_about_noon(now))
        days = db.get("min_age_default")
        assert json.loads((d / "gui.json").read_text())["minAgeDefault"] == days
        assert catalog.eligible_release(rels, {"min_age": days}) == (rels[1], f"Held · {demo.HELD_DAYS_LEFT} days left")
        assert timedelta(minutes=49) < now - datetime.fromisoformat(db.get("last_sync")) < timedelta(minutes=52)


def test_stage_moves_the_datas_paths_to_where_it_is_now(tmp_path):
    """Data made in one checkout and toured from another (~/appkata, then ~/kata/AppKata from
    2026-11-07): its paths named the old place, so every kept version read as gone (A05, A11) and
    the Windows copy's rewrite of the data's path found nothing to rewrite. stage moves them to
    where the data is, the Audit aside, and leaves data already there as it is."""
    import json
    from datetime import datetime, timedelta, timezone

    from appkata_core import install
    from appkata_core.db import DB

    demo = _demo()
    now = datetime.now(timezone.utc)
    d = tmp_path / "now" / "tour-data"
    (d / "apps" / "zettlr").mkdir(parents=True)
    (d / "apps" / "zettlr" / "Zettlr-4.6.0.AppImage").write_text("")
    old = str(tmp_path / "was" / "tour-data")
    (d / "gui.json").write_text(json.dumps({"reviewPath": os.path.join(old, demo.REVIEW), "minAgeDefault": 20}))
    db = DB(str(d / "appkata.db"))
    url = demo.GH + demo.HELD
    rels = [{"version": "4.8.0", "date": (now - timedelta(days=20)).isoformat(), "assets": [{"name": "a"}]}]
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (url, "Zettlr", json.dumps(rels)))
    rec = {"current": {"version": "4.7.0", "path": old + "/apps/zettlr/Zettlr-4.7.0.AppImage"},
           "kept": [{"version": "4.6.0", "path": old + "/apps/zettlr/Zettlr-4.6.0.AppImage"}]}
    db.x("INSERT INTO installs(url, name, version, date, asset, kind, record, installed_at) VALUES(?,?,?,?,?,?,?,?)",
         (url, "Zettlr", "4.7.0", "", "", "appimage", json.dumps(rec), ""))
    assert install.kept_versions(db, url) == []
    for _ in range(2):
        demo.stage(str(d), _a_zone_where_its_about_noon(now))
        assert install.kept_versions(db, url) == ["4.6.0"]
        assert json.loads((d / "gui.json").read_text())["reviewPath"] == os.path.join(str(d), demo.REVIEW)
        assert old not in db.one("SELECT record FROM installs")["record"]


def test_stage_writes_the_audit_in_time_order_ending_before_now(tmp_path):
    """stage writes the demo's Audit again (R3-25): in the order the Audit lists it, the newest
    entry half an hour back whatever the hour, build's own entries gone (no entry twice), the same
    rows on every run, and the append-only triggers back afterward."""
    import json
    import sqlite3
    from datetime import datetime, timedelta, timezone

    import pytest

    from appkata_core.db import DB

    demo = _demo()
    now = datetime.now(timezone.utc)
    d = tmp_path / "d"
    d.mkdir()
    (d / "gui.json").write_text("{}")
    db = DB(str(d / "appkata.db"))
    rels = [{"version": "4.8.0", "date": (now - timedelta(days=20)).isoformat(), "assets": [{"name": "a"}]}]
    db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (demo.GH + demo.HELD, "Zettlr", json.dumps(rels)))
    db.x("INSERT INTO audit(at, actor, kind, action, subject, url, detail) VALUES(?,?,?,?,?,?,?)",    # as build's sync writes it
         (now.isoformat(), "sync", "authority", "found a new signer,", "nadia@desk.coop", "", "{}"))
    seen = []
    for _ in range(2):
        demo.stage(str(d), _a_zone_where_its_about_noon(now))
        rows = db.all("SELECT at, actor, kind, action, subject FROM audit ORDER BY id")
        ats = [datetime.fromisoformat(r["at"]) for r in rows]
        assert ats == sorted(ats) and len(rows) > 20
        assert timedelta(minutes=29) < now - ats[-1] < timedelta(minutes=35)
        assert len({tuple(r.values()) for r in rows}) == len(rows)
        seen.append([tuple(r.values())[1:] for r in rows])
    assert seen[0] == seen[1]
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        db.x("DELETE FROM audit")


def test_the_audit_groups_by_day_the_same_at_any_hour_of_the_tour(tmp_path):
    """The walk thru of 2026-10-30, item 3: history wrote the Audit as if the tour ran at 13:00, a
    fixed number of hours back from now, and the Audit groups by the calendar day of the machine
    showing it. At 03:00 three of today's entries were yesterday's and yesterday's the day before;
    U01 and U02 changed with the hour, and Linux (UTC) and Windows (the VM's zone) could disagree.
    The class: a screen whose content depends on when the tour runs. history at four hours, in two
    time zones: each entry on the same day as at 13:00, in time order, the newest half an hour back;
    before today's entries fit, stage stops."""
    from datetime import datetime, timedelta, timezone

    import pytest

    from appkata_core.db import DB

    demo = _demo()

    def days(tz, hh, mm):
        db = DB(str(tmp_path / f"{int(tz.utcoffset(None).total_seconds()) // 60}-{hh}-{mm}.db"))   # no ':' (Windows)
        now = datetime(2026, 10, 30, hh, mm, tzinfo=tz)
        demo.history(db, tz, now)
        rows = db.all("SELECT at, action, subject FROM audit ORDER BY id")
        ats = [datetime.fromisoformat(r["at"]) for r in rows]
        assert ats == sorted(ats) and timedelta(minutes=29) < now - ats[-1] < timedelta(minutes=31)
        assert all(a.second == 17 for a in ats)                     # as the rest of the demo's times
        return [((now.date() - a.astimezone(tz).date()).days, r["action"], r["subject"]) for a, r in zip(ats, rows)]

    for tz in (timezone.utc, timezone(timedelta(hours=-7)), timezone(timedelta(hours=5, minutes=30))):
        at_one = days(tz, 13, 0)
        assert sum(1 for d, _, _ in at_one if d == 0) == 5 and max(d for d, _, _ in at_one) == 14
        for hh, mm in ((0, 40), (3, 0), (8, 15), (23, 50)):
            assert sorted(days(tz, hh, mm)) == sorted(at_one), (tz, hh, mm)
        with pytest.raises(SystemExit, match="has only begun"):
            demo.history(DB(str(tmp_path / "early.db")), tz, datetime(2026, 10, 30, 0, 20, tzinfo=tz))


def test_finish_records_the_check_of_every_file_install_as_its_screen_shows_it(tmp_path, monkeypatch):
    """The walk thru of 2026-11-26, item 2: App Detail's chip is what the install's own record says
    checked the file (CR1, #465), and finish wrote the .deb, .rpm and tarball installs with an
    empty record, so their screens went from Checksum to Unverified, though the tour shows them as
    AppKata's own installs from a release. finish, on releases made up here: each install that
    isn't an AppImage (those get theirs with their files, portable_records) names its check, a
    checksum from the forge's digest."""
    import json

    from appkata_core.db import DB

    demo = _demo()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))      # finish sets it; back as it was after the test
    d = tmp_path / "d"
    d.mkdir()
    (d / "gui.json").write_text("{}")
    db = DB(str(d / "appkata.db"))
    rels = [{"version": f"1.{n}.0", "date": f"2026-0{n + 1}-01T00:00:00Z", "assets": [{"name": "a"}]} for n in (2, 1, 0)]
    for repo in ("signalapp/Signal-Desktop", "syncthing/syncthing", "VSCodium/vscodium", "ventoy/Ventoy",
                 demo.HELD):                                    # stage, which finish ends with, reads HELD's releases
        db.x("INSERT INTO apps(url, name, releases) VALUES(?,?,?)", (demo.GH + repo, repo.split("/")[1], json.dumps(rels)))
    demo.finish(str(d))
    records = {(r["name"], r["kind"]): json.loads(r["record"])
               for r in db.all("SELECT name, kind, record FROM installs WHERE kind != 'appimage'")}
    assert sorted(records) == [("Signal-Desktop", "deb"), ("Ventoy", "tarball"), ("XZ Utils", "tarball"), ("syncthing", "tarball"),
                               ("vscodium", "rpm")]
    assert {k: (r.get("verified"), r.get("checksum_source")) for k, r in records.items()} == dict.fromkeys(records, ("checksum", "forge digest"))
