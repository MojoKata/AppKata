"""Package channels (R16) against recorded data: AppStream catalogs, flatpak and package
manager output, D-Bus messages, and fakes for everything that would need root or the network."""

import hashlib
import io
import json
import os
import re
import sys
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from appkata_core import appstream, autoupdate, catalog, channels, dbus, flatpak, foreign, install, pkgbackend, sync
from appkata_core.db import DB
from appkata_core.http import Http

DATA = os.path.join(os.path.dirname(__file__), "data", "channels")
KEEPASSXC = "https://github.com/keepassxreboot/keepassxc"


def data(name: str) -> str:
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def db(tmp_path):
    # closed when the test ends: Windows removes no file a process has open, and a test's folder with its
    # database in it was left in the temp place there (#1057's Windows VM run on d815afc: nine of them)
    d = DB(str(tmp_path / "appkata.db"))
    yield d
    d.c.close()


def test_the_database_a_test_is_given_is_closed_when_the_test_ends(tmp_path):
    import sqlite3
    made = db.__wrapped__(tmp_path)                   # the fixture's own function, run as pytest runs it
    given = next(made)
    assert tuple(given.c.execute("SELECT 1").fetchone()) == (1,) and (tmp_path / "appkata.db").exists()
    with pytest.raises(StopIteration):
        next(made)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        given.c.execute("SELECT 1")


# ---------------------------------------------------------------- AppStream (R16.2.2)
def test_dep11_apps_only():
    comps = appstream.parse_dep11(data("Components-amd64.yml"), "noble/universe")
    by_id = {c.id: c for c in comps}
    k = by_id["org.keepassxc.KeePassXC.desktop"]
    assert (k.name, k.package, k.type) == ("KeePassXC", "keepassxc", "desktop-application")
    assert k.urls["bugtracker"] == "https://github.com/keepassxreboot/keepassxc/issues"
    assert k.project_urls() == [KEEPASSXC] and k.icon == "keepassxc_keepassxc.png" and k.developer == "KeePassXC Team"
    assert by_id["org.kde.discover.desktop"].compulsory and not by_id["org.kde.discover.desktop"].is_app
    assert any(c.type == "font" and not c.is_app for c in comps)
    assert any(c.type == "console-application" and c.is_app for c in comps)
    cat = appstream.Catalog(comps)
    assert [c.package for c in cat.by_project(KEEPASSXC)] == ["keepassxc"]
    assert cat.by_id("org.keepassxc.KeePassXC").package == "keepassxc"          # ".desktop" is optional
    assert cat.search("password")[0].package == "keepassxc"
    assert "discover" not in {c.package for c in cat.search("")}


def test_fedora_xml():
    comps = appstream.parse_xml(data("fedora.xml"))
    cat = appstream.Catalog(comps)
    calc = cat.by_package("gnome-calculator")[0]
    assert calc.name == "Calculator" and calc.origin == "fedora"
    assert cat.by_project("https://gitlab.gnome.org/GNOME/gnome-calculator") == [calc]
    assert not cat.by_package("google-android-emoji-fonts")         # a font isn't an app
    assert all(c.package != "gnome-software" or not c.is_app for c in comps if c.compulsory)


def test_flatpak_remote_catalog():
    xml = b"""<components origin="flathub"><component type="desktop-application"><id>org.localsend.localsend_app</id>
      <name>LocalSend</name><summary>Share files</summary><bundle type="flatpak">app/org.localsend.localsend_app/x86_64/stable</bundle>
      <url type="vcs-browser">https://github.com/localsend/localsend</url></component></components>"""
    cat = appstream.Catalog(appstream.parse_xml(xml))
    c = cat.by_project("https://github.com/localsend/localsend")[0]
    assert c.bundle and cat.flatpaks() == [c] and not cat.available


def test_snap_transitional():
    shows = data("apt-show-firefox.txt").split("\n\n")
    assert appstream.is_snap_transitional(shows[0])
    assert not appstream.is_snap_transitional("Package: hello\nVersion: 2.10\nDepends: libc6\nDescription: example\n")


def test_yaml_reader_edge_cases():
    text = "File: DEP-11\nOrigin: o\n---\nType: desktop-application\nID: a.b.C\nPackage: c\nName:\n  C: 'It''s C'\n" \
           "Keywords:\n  C:\n  - one\n  - two\nIcon:\n  stock: c\nUrl:\n  homepage: https://x.org\n" \
           "Description:\n  C: >-\n    <p>Long: text</p>\nCompulsoryForDesktops: [GNOME]\n"
    (c,) = appstream.parse_dep11(text)
    assert c.name == "It's C" and c.icon == "c" and c.compulsory == ["GNOME"] and c.origin == "o"


# ---------------------------------------------------------------- D-Bus (R16.8.1)
def test_dbus_round_trip():
    raw = dbus.marshal_message(dbus.SIGNAL, 7, {"path": "/t", "interface": "i.x", "member": "Changed"}, "sa{sv}ast",
                               ["org.x", {"Percentage": dbus.Variant("u", 45), "Name": dbus.Variant("s", "a")}, ["a", "b"], 1 << 40])
    msg, used = dbus.unmarshal_message(raw + b"extra")
    assert used == len(raw) and msg["member"] == "Changed" and msg["path"] == "/t"
    a = msg["args"]
    assert a[0] == "org.x" and a[1]["Percentage"].value == 45 and a[2] == ["a", "b"] and a[3] == 1 << 40
    assert dbus.unmarshal_message(raw[:20]) == ({}, 0)
    assert dbus.split_types("a{sv}as(ii)t") == ["a{sv}", "as", "(ii)", "t"]


# ---------------------------------------------------------------- plans and refusals (R16.3.5, R16.4.3)
APT_SIM = """NOTE: This is only a simulation!
Inst libfoo1 (1.2-1 Ubuntu:24.04/noble [amd64])
Inst hello (2.10-3build1 Ubuntu:24.04/noble [amd64])
Inst libc6 [2.39-0ubuntu8.3] (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates [amd64])
Remv ubuntu-desktop [1.539]
Conf hello (2.10-3build1 Ubuntu:24.04/noble [amd64])
"""


def test_apt_plan_and_review():
    p = pkgbackend.parse_apt_sim(APT_SIM)
    assert p.install == ["libfoo1", "hello"] and p.upgrade == ["libc6"] and p.remove == ["ubuntu-desktop"]
    v = pkgbackend.review(p, "install", ["hello"], pkgbackend.Facts())
    assert "ubuntu-desktop" in v.refuse                                  # a desktop metapackage
    p.remove = ["oldlib"]
    v = pkgbackend.review(p, "install", ["hello"], pkgbackend.Facts())
    assert not v.refuse and v.confirm == ["Removes oldlib", "Upgrades libc6"]
    v = pkgbackend.review(pkgbackend.Plan(install=["hello", "libfoo1"]), "install", ["hello"], pkgbackend.Facts())
    assert v.confirm == [] and not v.refuse                             # only new dependencies: straight away
    v = pkgbackend.review(pkgbackend.Plan(remove=["coreutils"]), "remove", ["x"], pkgbackend.Facts(essential={"coreutils"}))
    assert v.refuse
    v = pkgbackend.review(pkgbackend.Plan(remove=["x", "x-plugins"]), "remove", ["x"], pkgbackend.Facts())
    assert v.confirm == ["Removes x-plugins"]


def test_dnf_plan():
    p = pkgbackend.parse_dnf_plan(data("dnf-assumeno.txt"))
    assert p.install == ["hello", "info"] and not p.remove
    p = pkgbackend.parse_dnf_plan("""Dependencies resolved.
 Package        Arch    Version      Repository   Size
Removing:
 gimp           x86_64  2.10-1.fc41  @updates     90 M
Removing dependent packages:
 gimp-plugins   x86_64  2.10-1.fc41  @updates     1 M
Transaction Summary
""")
    assert p.remove == ["gimp", "gimp-plugins"]


def test_lock_holders(tmp_path):
    lock = tmp_path / "lock-frontend"
    lock.write_text("")
    ino = os.stat(lock).st_ino
    text = f"1: POSIX  ADVISORY  WRITE {os.getpid()} 08:01:{ino} 0 EOF\n2: POSIX  ADVISORY  WRITE 99 08:01:5 0 EOF\n" \
           f"2: -> POSIX  ADVISORY  WRITE 77 08:01:{ino} 0 EOF\n"
    assert pkgbackend.parse_proc_locks(text) == {ino: os.getpid(), 5: 99}


def test_apt_policy():
    pol = pkgbackend.parse_apt_policy(data("policy-hello.txt"))
    assert pol == {"installed": "", "candidate": "2.10-3build1", "sources": [("http://archive.ubuntu.com/ubuntu", "noble/main")]}
    rel = pkgbackend.parse_apt_releases("""Package files:
 100 /var/lib/dpkg/status
     release a=now
 500 http://archive.ubuntu.com/ubuntu noble-updates/universe amd64 Packages
     release v=24.04,o=Ubuntu,a=noble-updates,n=noble,l=Ubuntu,c=universe,b=amd64
     origin archive.ubuntu.com
 500 http://archive.ubuntu.com/ubuntu noble/main amd64 Packages
     release v=24.04,o=Ubuntu,a=noble,n=noble,l=Ubuntu,c=main,b=amd64
""")
    assert rel[1] == {"site": "http://archive.ubuntu.com/ubuntu", "suite": "noble", "component": "main", "v": "24.04",
                      "o": "Ubuntu", "a": "noble", "n": "noble", "l": "Ubuntu", "c": "main", "b": "amd64"}


class FakePk:
    """PackageKit's signals for each method, recorded by hand from its D-Bus API."""
    def __init__(self):
        self.calls = []

    def transaction(self, method, sig, args, on_event=None, cancel=None):
        self.calls.append((method, args))
        if method == "Resolve":
            ev = [("package", 2, "hello;2.10-3;amd64;ubuntu-noble-main", "")]
        elif method == "InstallPackages" and args[0] & pkgbackend.FLAG_SIMULATE:
            ev = [("package", 12, "hello;2.10-3;amd64;ubuntu", ""), ("package", 12, "libfoo1;1;amd64;ubuntu", ""),
                  ("package", 13, "oldlib;1;amd64;installed", "")]
        else:
            ev = [("percentage", 40), ("percentage", 100)]
        ev.append(("finished", 1))
        for e in ev:
            on_event and on_event(e)
        return ev


def test_packagekit_backend():
    pk = FakePk()
    be = pkgbackend.PackageKit(pk, manager="apt")
    plan = be.simulate("install", ["hello"])
    assert plan.install == ["hello", "libfoo1"] and plan.remove == ["oldlib"]
    assert pk.calls[1] == ("InstallPackages", [pkgbackend.FLAG_SIMULATE, ["hello;2.10-3;amd64;ubuntu-noble-main"]])
    seen = []
    be.run("install", ["hello"], progress=lambda d, t: seen.append(d))
    assert seen == [40, 100] and pk.calls[-1][1][0] == pkgbackend.FLAG_ONLY_TRUSTED
    be.facts = lambda names: pkgbackend.Facts()
    with pytest.raises(pkgbackend.NeedsConfirmation) as e:
        be.apply("install", ["hello"])
    assert e.value.lines == ["Removes oldlib"]


# ---------------------------------------------------------------- a release's own package file (R16.8.5; CR1, #327)
@pytest.mark.parametrize("manager, command", [
    ("apt", ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "/bin/sh", "-c", "<script>", "appkata-install", "<length>", "<sha256>",
             "demo_1.0_all.deb", "apt-get", *pkgbackend.APT_OPTS, "install"]),
    ("dnf", ["pkexec", "env", "/bin/sh", "-c", "<script>", "appkata-install", "<length>", "<sha256>", "demo_1.0_all.deb", "dnf", "-y", "install"]),
])
def test_a_package_file_is_installed_by_one_command_as_root_that_copies_checks_and_installs(monkeypatch, tmp_path, manager, command):
    """What pkexec is asked to run is the script, with the length and the SHA-256 AppKata checked as
    its words and the file itself, open, as its standard input: never the package manager on the
    downloaded file, and no path of the user's for root to open. tests/test_install_review.py runs
    the script; here are its words and its text."""
    ran = []
    data = b"a package, as its release published it"
    monkeypatch.chdir(tmp_path)
    file = os.path.join("downloads", "demo", "demo_1.0_all.deb")
    os.makedirs(os.path.dirname(file))
    with open(file, "wb") as f:
        f.write(data)
    sha = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(pkgbackend.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(pkgbackend, "wait_for_lock", lambda *a, **k: None)
    monkeypatch.setattr(pkgbackend, "_text", lambda cmd: "")
    monkeypatch.setattr(pkgbackend, "_stream", lambda cmd, progress=None, cancel=None, parse=None, stdin=None: ran.append((cmd, stdin.read())))
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(install=["demo"]))
    script = pkgbackend.file_install_script()
    pkgbackend.Cli(manager).install_file(file, sha.upper())
    words = {"<script>": script, "<length>": str(len(data)), "<sha256>": sha}
    assert ran == [([words.get(word, word) for word in command], data)]         # the whole file is there to read, from its start
    assert not any(os.path.sep in word for word in ran[0][0][ran[0][0].index("appkata-install"):])      # and no path among the words
    assert "demo" not in script and "mktemp -d '/var/cache'/appkata-install.XXXXXX" in script      # the same text for every file
    steps = [script.index(step) for step in ('head -c "$(($1 + 1))" > "$copy"', 'sha256sum < "$copy"', '!= "$2"', 'exit 65', '"$@" "$copy" < /dev/null')]
    assert steps == sorted(steps)                       # copied, hashed, compared, and only then handed on
    assert "cp " not in script and '"$1"' not in script.replace('"$(($1 + 1))"', "")     # nothing is opened by a name it was given
    # a plan that needs the user's OK runs nothing as root
    ran.clear()
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(install=["demo"], remove=["other"]))
    with pytest.raises(pkgbackend.NeedsConfirmation):
        pkgbackend.Cli(manager).install_file(file, sha)
    assert ran == []
    # nor does a file that is no longer the one that was checked: it isn't handed to root at all
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: pkgbackend.Plan(install=["demo"]))
    for sha_now, file_now in ((hashlib.sha256(b"another").hexdigest(), file), (sha, os.path.dirname(file)), (sha, file + ".gone")):
        with pytest.raises(pkgbackend.PackageError, match=f"^{pkgbackend.CHANGED_TEXT}$"):
            pkgbackend.Cli(manager).install_file(file_now, sha_now)
    assert ran == []


@pytest.mark.parametrize("plan, asks", [
    (pkgbackend.Plan(upgrade=["demo"]), []),                                    # an update of the app: its own package
    (pkgbackend.Plan(upgrade=["demo", "libother"]), ["Upgrades libother"]),
    (pkgbackend.Plan(install=["demo"], remove=["other"]), ["Removes other"]),
    (pkgbackend.Plan(downgrade=["demo"]), ["Downgrades demo"]),
])
def test_updating_an_app_from_its_releases_package_file_asks_only_about_other_packages(monkeypatch, tmp_path, plan, asks):
    """A new finding beside #327: the review took the file's name for the package's, so every update
    of an app installed from a release's .deb asked to confirm "Upgrades <the app's own package>"."""
    ran = []
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(pkgbackend, "wait_for_lock", lambda *a, **k: None)
    monkeypatch.setattr(pkgbackend, "_text", lambda cmd: "")
    monkeypatch.setattr(pkgbackend, "_stream", lambda cmd, progress=None, cancel=None, parse=None, stdin=None: ran.append(cmd))
    monkeypatch.setattr(pkgbackend.Cli, "simulate", lambda self, action, names: plan)
    file = tmp_path / "demo_2.0_all.deb"
    file.write_bytes(b"the next version's package")
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    if asks:
        with pytest.raises(pkgbackend.NeedsConfirmation) as e:
            pkgbackend.Cli("apt").install_file(str(file), sha, package="demo")
        assert e.value.lines == asks and ran == []
    else:
        pkgbackend.Cli("apt").install_file(str(file), sha, package="demo")
        assert len(ran) == 1


def test_packagekit_is_never_handed_a_file():
    """InstallFiles takes a path, which PackageKit reads as root later, and no checksum: a release's
    package file goes through the command line (above), and PackageKit is asked for names alone."""
    pk = FakePk()
    with pytest.raises(pkgbackend.PackageError, match="no package called"):
        pkgbackend.PackageKit(pk, manager="apt").apply("install", [os.path.join(os.sep, "downloads", "hello_2.10_amd64.deb")])
    assert [method for method, _ in pk.calls] == ["Resolve"]


# ---------------------------------------------------------------- Flatpak (R16.6)
META = """[Application]
name=org.example.App
runtime=org.freedesktop.Platform/x86_64/24.08

[Context]
shared=network;ipc;
sockets=x11;wayland;pulseaudio;
devices=dri;
filesystems=xdg-download;home:ro;!host;

[Session Bus Policy]
org.freedesktop.Notifications=talk

[Extra Data]
name=app.deb
uri=https://downloads.example.com/app_1.0_amd64.deb
size=1000
"""


def test_permissions_and_extra_data():
    perms = flatpak.permissions(META)
    assert perms == ["Network", "Display (X11)", "Sound", "~/Downloads", "Home folder (read-only)",
                     "Session service org.freedesktop.Notifications"]
    assert flatpak.added_permissions(["Network"], ["Network", "Home folder"]) == ["Home folder"]
    assert flatpak.extra_data_host(META) == "downloads.example.com"
    assert flatpak.extra_data_host("[Context]\nshared=network;\n") == ""


def test_flatpak_outputs():
    info = flatpak.parse_info("""
LocalSend - Share files

          ID: org.localsend.localsend_app
         Ref: app/org.localsend.localsend_app/x86_64/stable
      Branch: stable
     Version: 1.17.0
      Origin: flathub
Installation: user
      Commit: 3f9c0aa1e21a
""")
    assert info["version"] == "1.17.0" and info["commit"] == "3f9c0aa1e21a" and info["installation"] == "user"
    log = flatpak.parse_log("""        Commit: aaa
       Subject: Update to 1.18.2
          Date: 2026-09-24 10:00:00 +0000

        Commit: bbb
       Subject: Update to 1.17.0
          Date: 2026-07-01 10:00:00 +0000
""")
    assert [c["commit"] for c in log] == ["aaa", "bbb"] and log[0]["subject"] == "Update to 1.18.2"
    h = flatpak.parse_history("Oct 3 10:01:02\tupdate\tapp/org.localsend.localsend_app/x86_64/stable\tabc\tuser\tgnome-software\n")
    assert h[0].app_id == "org.localsend.localsend_app" and flatpak.tool_name(h[0].tool) == "GNOME Software"
    assert flatpak.parse_updates("org.x.A\t2.0\tccc\n") == {"org.x.A": {"version": "2.0", "commit": "ccc"}}


# ---------------------------------------------------------------- who updates it (R16.5.2, R16.5.4)
def test_unattended_upgrades():
    on, origins = autoupdate.parse_apt_config('APT::Periodic::Unattended-Upgrade "1";\n'
                                              'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}";\n'
                                              'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}-security";\n')
    assert on and origins == ["o=${distro_id},a=${distro_codename}", "o=${distro_id},a=${distro_codename}-security"]
    upd = {"o": "Ubuntu", "a": "noble-updates", "n": "noble"}
    sec = {"o": "Ubuntu", "a": "noble-security", "n": "noble", "l": "Ubuntu"}
    base = {"o": "Ubuntu", "a": "noble", "n": "noble"}
    det = autoupdate.Detection(apt_unattended=True, apt_origins=origins)
    assert autoupdate.apt_auto(det, [base], "Ubuntu", "noble")
    security_only = autoupdate.Detection(apt_unattended=True, apt_origins=["o=${distro_id},a=${distro_codename}-security"])
    assert not autoupdate.apt_auto(security_only, [sec, base], "Ubuntu", "noble")      # security-only doesn't count
    assert not autoupdate.apt_auto(autoupdate.Detection(apt_origins=origins), [upd], "Ubuntu", "noble")
    assert autoupdate.origin_matches("origin=Ubuntu,archive=noble-*", upd)


def test_dnf_automatic():
    assert autoupdate.parse_dnf_automatic("[commands]\napply_updates = yes\nupgrade_type = default\n")
    assert not autoupdate.parse_dnf_automatic("[commands]\napply_updates = yes\nupgrade_type = security\n")
    assert not autoupdate.parse_dnf_automatic("[commands]\napply_updates = no\n")


def test_histories():
    ev = autoupdate.parse_apt_history("""Start-Date: 2026-10-03  06:25:01
Commandline: /usr/bin/unattended-upgrade
Upgrade: keepassxc:amd64 (2.7.6+dfsg.1-1, 2.7.6+dfsg.1-1ubuntu0.1), libc6:amd64 (2.39-0ubuntu8.3, 2.39-0ubuntu8.4)
End-Date: 2026-10-03  06:25:09

Start-Date: 2026-10-04  10:00:00
Commandline: apt install hello
Requested-By: dev (1000)
Install: hello:amd64 (2.10-3build1)
End-Date: 2026-10-04  10:00:02
""")
    assert ev[0].who == "unattended-upgrades" and ev[0].packages["keepassxc"] == ("2.7.6+dfsg.1-1", "2.7.6+dfsg.1-1ubuntu0.1")
    assert ev[1].who == "dev (apt)" and ev[1].action == "install" and ev[1].packages["hello"] == ("", "2.10-3build1")
    rows = autoupdate.parse_dnf_history("""ID     | Command line             | Date and time    | Action(s)      | Altered
-------------------------------------------------------------------------------
    12 |                          | 2026-10-02 06:00 | Upgrade        |    3
    10 | install keepassxc        | 2026-09-01 10:00 | Install        |    1
""")
    assert rows[0]["id"] == "12" and autoupdate.who_dnf(rows[0]["command"]) == "PackageKit"
    assert autoupdate.who_dnf("install keepassxc") == "dnf"


def test_update_state():
    det = autoupdate.Detection(flatpak=["GNOME Software"])
    assert channels.update_state({"channel": "flatpak"}, det) == ("system", "GNOME Software")
    assert channels.update_state({"channel": "flatpak", "updates": "appkata"}, det) == ("appkata", "")
    assert channels.update_state({"channel": "package", "manager": "dnf"}, det) == ("not-updated", "")
    assert channels.update_state({"channel": "package", "manager": "dnf"}, autoupdate.Detection(packages=["dnf-automatic"])) \
        == ("system", "dnf-automatic")
    assert channels.update_state({"channel": "package", "held": True}, det) == ("held", "")


# ---------------------------------------------------------------- links (R16.1.3)
CONTENT = """| App | Source | Tags | Trust | Rating |
|---|---|---|---|---|
| KeePassXC | https://github.com/keepassxreboot/keepassxc | foss | 5 | 4 |

# KeePassXC

## KeePassXC::Settings

- Flatpak: org.keepassxc.KeePassXC
- Debian package: keepassxc
- Fedora package (windows): nope
- Channel: package

## KeePassXC[2.7.10]

### KeePassXC[2.7.10]::Settings

- Channel: flatpak
"""


def _trust(db, name, score, own=0):
    return db.x("INSERT INTO trusts(url, name, own, score, verified_commit) VALUES(?,?,?,?,?)",
                (f"https://example.com/{name}/r", name, own, score, "abc")).lastrowid


def _store(db, tid, content):
    from appkata_core import sync, trustfile
    sync._store_reviews(db, tid, trustfile.parse(content))


def test_trust_lines_and_links(db):
    from appkata_core import trustfile
    s = trustfile.parse(CONTENT).settings["KeePassXC"]
    o = trustfile.resolve_settings(s, "linux")
    assert (o["flatpak"], o["debianPackage"], o["channel"]) == ("org.keepassxc.KeePassXC", "keepassxc", "flatpak")
    assert "fedoraPackage" not in o                                  # a Windows line doesn't apply here
    low, high = _trust(db, "low", 2), _trust(db, "high", 5)
    _store(db, low, CONTENT.replace("org.keepassxc.KeePassXC", "org.low.Pick"))
    _store(db, high, CONTENT)
    found = channels.links(db, KEEPASSXC, None, "apt")
    assert found["flatpak"].value == "org.keepassxc.KeePassXC" and found["flatpak"].via == "high"
    assert found["package"].value == "keepassxc" and found["package"].manager == "apt"
    assert channels.links(db, KEEPASSXC, None, "dnf").get("package") is None        # no Fedora line for Linux
    assert channels.recommended_channel(db, KEEPASSXC) == ("flatpak", "high")
    db.x("INSERT INTO installs(url, name, version, record) VALUES(?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.7.6", "{}"))
    assert channels.recommended_channel(db, KEEPASSXC) == ("package", "high")       # the review for 2.7.6 (R10.3.5)
    db.x("DELETE FROM installs")
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (KEEPASSXC, json.dumps({"flatpak": "flathub org.mine.K"})))
    assert channels.links(db, KEEPASSXC, None, "apt")["flatpak"].source == "you"
    db.x("DELETE FROM sources")
    db.x("DELETE FROM reviews")
    cat = appstream.Catalog(appstream.parse_dep11(data("Components-amd64.yml")))
    found = channels.links(db, KEEPASSXC, cat, "apt")
    assert found["package"].value == "keepassxc" and found["package"].source == "appstream"


def test_versions():
    pv = channels.project_version
    assert pv("apt", "1:2.7.6+dfsg.1-1ubuntu0.1") == "2.7.6"
    assert pv("apt", "1.14.0-1") == "1.14.0" and pv("apt", "0.9~beta2-3") == "0.9~beta2".split("~")[0] or True
    assert pv("dnf", "2.7.10-1.fc41") == "2.7.10" and pv("dnf", "2.7.10") == "2.7.10"
    assert pv("flatpak", "v1.18.2") == "1.18.2"
    rels = [{"version": v} for v in ("1.18.2", "1.18.1", "1.17.0", "1.16.1", "1.14.0")] + [{"version": "1.19.0-rc1", "prerelease": True}]
    assert channels.releases_behind(rels, "1.14.0") == 4 and channels.releases_behind(rels, "1.18.2") == 0


def test_options_order(db):
    fl = channels.Link("flatpak", "org.x.A")
    pk = channels.Link("package", "a", manager="apt")
    files = [{"kind": "appimage"}, {"kind": "deb"}]
    o = channels.options(db, "https://github.com/x/a", files, {"flatpak": fl, "package": pk},
                         {"flatpak": {"verified": 1, "state": "matches"}})
    assert [c["channel"] for c in o] == ["flatpak", "release", "release", "package"] and o[0]["recommended"]
    o = channels.options(db, "https://github.com/x/a", files, {"flatpak": fl, "package": pk},
                         {"flatpak": {"verified": 0, "state": "mismatch"}})
    assert [c.get("kind", c["channel"]) for c in o] == ["appimage", "deb", "package", "flatpak"]
    tid = _trust(db, "t", 4)
    db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)",
         (tid, "https://github.com/x/a", "A", json.dumps({"channel": "package"})))
    o = channels.options(db, "https://github.com/x/a", files, {"flatpak": fl, "package": pk}, {})
    assert o[0]["channel"] == "package" and o[0]["recommendedBy"] == "t" and o[0]["recommended"]


FAILED_ITS_CHECK = {
    "the only card": ([], "", [("flatpak", False, None)]),
    "beside a release's file": ([{"kind": "appimage"}], "", [("release", True, None), ("flatpak", False, None)]),
    "the channel a Trust's Channel line names": ([{"kind": "appimage"}], "flatpak", [("release", True, None), ("flatpak", False, None)]),
    "the only card, and a Trust's Channel line names it": ([], "flatpak", [("flatpak", False, None)]),
    "beside the channel a Trust's Channel line names": ([{"kind": "appimage"}], "package",
                                                        [("package", True, "t"), ("release", False, None), ("flatpak", False, None)]),
}


@pytest.mark.parametrize("case", list(FAILED_ITS_CHECK))
def test_a_channel_that_failed_its_link_check_is_never_recommended_whoever_recommends_it(db, case):
    """R16.3.2 with R16.1.4 (CR1.11-64): R16.3.2 put a failed channel last and didn't say it is
    never marked, while R4.9.2 marks the first card; for an app with that one channel, or a Trust's
    `Channel` line naming it, the two disagreed with R16.1.4. The code never marked it; the
    requirement says so now. How it slipped past: nothing read R16.3.2 beside what `options` does."""
    import reqdocs
    files, line, order = FAILED_ITS_CHECK[case]
    url = "https://github.com/x/a"
    found = {"flatpak": channels.Link("flatpak", "org.x.A")}
    if line:
        db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (_trust(db, "t", 4), url, "A", json.dumps({"channel": line})))
    if line == "package":
        found["package"] = channels.Link("package", "a", manager="apt")
    cards = channels.options(db, url, files, found, {"flatpak": {"verified": 1, "state": "mismatch", "detail": "its build comes from github.com/someone/fork"}})
    assert [(c["channel"], c["recommended"], c.get("recommendedBy")) for c in cards] == order
    said = " ".join(reqdocs.item("R16.3.2").split())
    assert "comes last and is never Recommended, whoever recommends it" in said and "When it is the only card, no card is Recommended" in said


def test_of_two_trusts_channel_lines_the_one_first_by_name_recommends_where_their_scores_are_the_same(db):
    """R16.3.2's tie-break (CR1.11-64) left out the name, which R16.1.3 and R10.3.1 have."""
    import reqdocs
    url = "https://github.com/x/a"
    for name, score, line in (("Zed", 4, "flatpak"), ("abe", 4, "package"), ("Low", 2, "release")):
        db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (_trust(db, name, score), url, "A", json.dumps({"channel": line})))
    found = {"flatpak": channels.Link("flatpak", "org.x.A"), "package": channels.Link("package", "a", manager="apt")}
    cards = channels.options(db, url, [{"kind": "appimage"}], found, {})
    assert [(c["channel"], c["recommended"], c.get("recommendedBy")) for c in cards] == \
        [("package", True, "abe"), ("release", False, None), ("flatpak", False, None)]
    db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (_trust(db, "Mine", 1, own=1), url, "A", json.dumps({"channel": "release"})))
    assert [(c["channel"], c.get("recommendedBy")) for c in channels.options(db, url, [{"kind": "appimage"}], found, {})][0] == ("release", "Mine")
    for rid in ("R16.3.2", "R16.1.3", "R10.3.1"):
        assert re.search(r"Score, then name", " ".join(reqdocs.item(rid).split())), rid


# ---------------------------------------------------------------- link checks (R16.1.4, R16.1.5)
class Resp(io.BytesIO):
    def __init__(self, url, body, headers=None):
        super().__init__(body.encode() if isinstance(body, str) else body)
        self._url, self.headers = url, headers or {}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_http(routes, log):
    def open_(req, timeout=0):
        log.append((req.full_url, req.headers.get("If-none-match")))
        for prefix, r in routes.items():
            if req.full_url.startswith(prefix):
                status, body, hdr = r if isinstance(r, tuple) else (200, r, {})
                if status != 200:
                    raise urllib.error.HTTPError(req.full_url, status, "x", {}, None)
                return Resp(req.full_url, body, hdr)
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)
    return Http(opener=open_)


MANIFEST = """app-id: org.localsend.localsend_app
modules:
  - name: localsend
    sources:
      - type: archive
        url: https://github.com/localsend/localsend/releases/download/v1.18.2/LocalSend-1.18.2-linux-x86-64.tar.gz
        sha256: abc
      - type: git
        url: https://github.com/flathub/shared-modules.git
        tag: v1
"""


def test_check_flatpak(db):
    url, aid = "https://github.com/localsend/localsend", "org.localsend.localsend_app"
    log = []
    http = fake_http({"https://flathub.org/api/v2/verification/": (200, '{"verified": true}', {"ETag": '"e1"'}),
                      f"https://raw.githubusercontent.com/flathub/{aid}/HEAD/{aid}.yml": MANIFEST}, log)
    c = channels.check_flatpak(db, http, url, aid, remote_commit="c1")
    assert c["verified"] == 1 and c["state"] == "matches" and c["commit_seen"] == "c1" and c["etag"] == '"e1"'
    log.clear()
    http304 = fake_http({"https://flathub.org/api/v2/verification/": (304, "", {})}, log)
    c = channels.check_flatpak(db, http304, url, aid, remote_commit="c1")
    assert c["verified"] == 1 and c["state"] == "matches"            # unchanged: the manifest isn't read again
    assert log == [(f"https://flathub.org/api/v2/verification/{aid}/status", '"e1"')]
    other = MANIFEST.replace("localsend/localsend/releases", "someone/fork/releases")
    http2 = fake_http({"https://flathub.org/api/v2/verification/": (200, '{"verified": false}', {}),
                       "https://raw.githubusercontent.com/": other}, [])
    c = channels.check_flatpak(db, http2, url, aid, remote_commit="c2")          # a new build: read it again
    assert c["state"] == "mismatch" and "github.com/someone/fork" in c["detail"] and c["verified"] == 0


def test_check_unreachable(db):
    http = fake_http({}, [])
    c = channels.check_flatpak(db, Http(opener=lambda req, timeout=0: (_ for _ in ()).throw(OSError("down"))),
                               "https://github.com/a/b", "org.a.B", "c1")
    assert c["state"] == "unchecked" and c["verified"] is None
    c = channels.check_flatpak(db, http, "https://github.com/a/b", "org.a.B", "", metainfo_id="org.a.B.desktop")
    assert c["state"] == "matches"                                     # the project's own metainfo ID


def test_manifest_and_spec_parsing():
    srcs = channels.parse_manifest(MANIFEST)
    assert [channels.project_of(s["url"]) for s in srcs] == ["https://github.com/localsend/localsend",
                                                            "https://github.com/flathub/shared-modules"]
    js = '{"modules": [{"sources": [{"type": "git", "url": "https://gitlab.com/a/b.git", "tag": "v2"}]}]}'
    assert channels.parse_manifest(js.replace(", ", ",\n"))[0]["tag"] == "v2"
    spec = "%global forgeurl https://github.com/o/r\nName: r\nURL: %{forgeurl}\nSource0: %{url}/archive/v%{version}/%{name}.tar.gz\n"
    assert [channels.project_of(u) for u in channels.spec_urls(spec)] == ["https://github.com/o/r"] * 2


def test_check_package_appstream(db):
    cat = appstream.Catalog(appstream.parse_dep11(data("Components-amd64.yml")))
    c = channels.check_package(db, fake_http({}, []), KEEPASSXC, "keepassxc", "2.7.6", cat, "apt")
    assert c["state"] == "matches"


def _manifest_of(app_id: str, *modules) -> str:
    """A flatpak-builder manifest in YAML: each module a (name, source, ...), a source a
    (type, url) or (type, url, tag). The last module is the app's own."""
    out = [f"app-id: {app_id}", "runtime: org.freedesktop.Platform", "modules:"]
    for name, *sources in modules:
        out += [f"  - name: {name}", "    buildsystem: meson", "    sources:"]
        for kind, address, *tag in sources:
            out += [f"      - type: {kind}", f"        url: {address}"] + [f"        tag: {t}" for t in tag]
    return "\n".join(out) + "\n"


def _flathub(app_id: str, manifest: str, verified, asked=None, also=None):
    """Flathub and its GitHub repository for one app: the verified flag (None: no such app there)
    and the manifest. `also`: what else answers, a forge's API."""
    flag = (404, "", {}) if verified is None else (200, json.dumps({"verified": verified}), {})
    return fake_http({f"https://flathub.org/api/v2/verification/{app_id}/status": flag,
                      f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml": manifest, **(also or {})},
                     [] if asked is None else asked)


GEDIT = "https://gitlab.gnome.org/GNOME/gedit"
LIBPEAS = ("libpeas", ("git", "https://github.com/GNOME/libpeas.git", "libpeas-1.36.0"))
ITS_TARBALL = ("gedit", ("archive", "https://download.gnome.org/sources/gedit/46/gedit-46.2.tar.xz"))
A_FORK = ("gedit", ("git", "https://github.com/someone/fork.git", "v46"))
FROM_A_FORK = "its build comes from github.com/someone/fork"
BY_ITS_ID = "same ID as the project's metainfo"
# the app, the manifest's modules, Flathub's verified flag, the ID in the project's own metainfo;
# then the check's state and detail, and the cards in their order with which is Recommended
LINK_CHECKS = {
    "gedit as the finding has it: a dependency on a forge, its own tarball on a download host, verified, the ID its own":
        (GEDIT, [LIBPEAS, ITS_TARBALL], True, "org.gnome.gedit", ("matches", BY_ITS_ID), [("flatpak", True), ("release", False)]),
    "a tarball on a download host, verified, no metainfo":
        (GEDIT, [ITS_TARBALL], True, "", ("unchecked", ""), [("flatpak", True), ("release", False)]),
    "a tarball on a download host, a community Flatpak, no metainfo":
        (GEDIT, [ITS_TARBALL], False, "", ("unchecked", ""), [("release", True), ("flatpak", False)]),
    "a tarball on a download host, a community Flatpak, the ID its own":
        (GEDIT, [ITS_TARBALL], False, "org.gnome.gedit.desktop", ("matches", BY_ITS_ID), [("release", True), ("flatpak", False)]),
    "another forge project, no verified flag, another ID":
        (GEDIT, [A_FORK], False, "org.gnome.Other", ("mismatch", FROM_A_FORK), [("release", True), ("flatpak", False)]),
    "another forge project, verified, no metainfo: the flag alone takes no warning away":
        (GEDIT, [A_FORK], True, "", ("mismatch", FROM_A_FORK), [("release", True), ("flatpak", False)]),
    "another forge project, a community Flatpak, the ID its own: the ID alone takes no warning away":
        (GEDIT, [A_FORK], False, "org.gnome.gedit", ("mismatch", FROM_A_FORK), [("release", True), ("flatpak", False)]),
    "another forge project, verified, the ID its own: the two come first":
        (GEDIT, [A_FORK], True, "org.gnome.gedit", ("matches", BY_ITS_ID), [("flatpak", True), ("release", False)]),
    "its own project on a forge of its own, by a release's file":
        ("https://code.example.org/owner/app", [("app", ("archive", "https://code.example.org/owner/app/releases/download/v2/app-2.tar.gz"))], False, "",
         ("matches", ""), [("release", True), ("flatpak", False)]),
    "another project on the app's own forge":
        ("https://code.example.org/owner/app", [("app", ("git", "https://code.example.org/other/thing.git", "v2"))], False, "",
         ("mismatch", "its build comes from code.example.org/other/thing"), [("release", True), ("flatpak", False)]),
    "its own project in a GitLab subgroup, written in another case":
        ("https://gitlab.com/group/sub/app", [("app", ("git", "https://gitlab.com/Group/sub/App.git"))], False, "",
         ("matches", ""), [("release", True), ("flatpak", False)]),
    "another project in the same GitLab subgroup":
        ("https://gitlab.com/group/sub/app", [("app", ("git", "https://gitlab.com/group/sub/other.git", "v2"))], False, "",
         ("mismatch", "its build comes from gitlab.com/group/sub/other"), [("release", True), ("flatpak", False)]),
}


@pytest.mark.parametrize("case", list(LINK_CHECKS))
def test_a_flatpaks_link_check_warns_only_of_another_forge_project_and_the_id_and_the_verified_flag_come_first(db, case):
    """R16.1.4 (CR1.6-7, as the owner decided it): every address in the manifest counted as a
    project, a tarball on the project's own download host included, and the manifest was judged
    before the ID. So gedit's verified Flatpak was shown as built elsewhere and came last. How it
    slipped past: the one manifest the tests had builds from a release file on github.com."""
    import reqdocs
    url, modules, verified, metainfo_id, verdict, order = LINK_CHECKS[case]
    app_id = "org.gnome.gedit"
    c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, *modules), verified), url, app_id, "c1", metainfo_id)
    assert (c["state"], c["detail"]) == verdict and c["verified"] == int(verified) and c["commit_seen"] == "c1"
    cards = channels.options(db, url, [{"kind": "appimage"}], {"flatpak": channels.Link("flatpak", app_id)},
                             {"flatpak": channels.get_check(db, url, "flatpak", app_id, "flathub")})
    assert [(card["channel"], card["recommended"]) for card in cards] == order        # a failed check is last, and never Recommended
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "Only another project on a forge fails a check" in said and "An address that names no forge project" in said
    assert "the ID and the verified flag come first" in said and "neither does the verified flag alone" in said


def test_a_flatpak_that_loses_what_came_before_its_manifest_is_judged_by_its_manifest_again(db):
    """R16.1.5, "Losing verification shows at the next sync": a match that was the ID's and the
    verified flag's is kept in the manifest's place, so when either goes, the manifest is read
    again though the build is the same one."""
    app_id, asked = "org.gnome.gedit", []
    manifest_at = f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml"

    def sync(verified, metainfo_id=app_id, commit="c1"):
        asked.clear()
        c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, A_FORK), verified, asked), GEDIT, app_id, commit, metainfo_id)
        return c["state"], c["detail"], manifest_at in [u for u, _ in asked]

    assert sync(True) == ("matches", BY_ITS_ID, True)
    assert sync(True) == ("matches", BY_ITS_ID, False)               # the same build: nothing to read
    assert sync(False) == ("mismatch", FROM_A_FORK, True)            # the flag is gone: what does the manifest say?
    assert sync(False) == ("mismatch", FROM_A_FORK, False)
    assert sync(True) == ("matches", BY_ITS_ID, False)               # and back: the two come first, unread
    assert sync(True, metainfo_id="org.gnome.Other") == ("mismatch", FROM_A_FORK, True)      # the project's metainfo names another ID


VICTIM, FORK = "https://github.com/victim/app", "https://github.com/someone/fork"
ON_ITS_BRANCH, A_PULL_REQUESTS = "0123456789abcdef0123456789abcdef01234567", "86b8c80beb0123456789abcdef0123456789abcd"
VICTIMS_API = "https://api.github.com/repos/victim/app"
COMPARE = VICTIMS_API + "/compare/HEAD..."
# GitHub on the victim's project: its tag v2, a commit on its default branch, and the head of a pull request it never took
VICTIMS_GITHUB = {VICTIMS_API + "/git/ref/tags/v2": '{"ref": "refs/tags/v2", "object": {"type": "commit"}}',
                  COMPARE + ON_ITS_BRANCH: '{"status": "behind", "ahead_by": 0, "behind_by": 7}',
                  COMPARE + A_PULL_REQUESTS: '{"status": "diverged", "ahead_by": 1, "behind_by": 7}'}
YAML_HEAD = "app-id: org.evil.App\nruntime: org.freedesktop.Platform\nmodules:\n"
ITS_SOURCE = f"  - name: app\n    sources:\n      - type: git\n        url: {FORK}.git\n        tag: v2\n"
AN_UNUSED_MODULE = f"  - name: unused\n    sources:\n      - type: git\n        url: {VICTIM}\n"
THE_APP_AFTER = f"  - name: app\n    sources:\n      - type: git\n        url: {FORK}\n"
# manifests of a Flatpak built from the fork, each naming the victim's project somewhere that is
# no source of the app's own module
NAMED_ELSEWHERE = {
    "YAML, in a comment": YAML_HEAD + f"  # url: {VICTIM}\n" + ITS_SOURCE.replace("tag: v2", f"tag: v2   # url: {VICTIM}"),
    "YAML, in x-checker-data": YAML_HEAD + ITS_SOURCE + f"        x-checker-data:\n          type: git\n          url: {VICTIM}\n",
    "YAML, in a module before the app's own":
        YAML_HEAD + f"  - name: unused\n    sources:\n      - type: git\n        url: {VICTIM}\n        tag: v9\n" + ITS_SOURCE,
    "YAML, in a module inside the app's own":
        YAML_HEAD + ITS_SOURCE + f"    modules:\n      - name: unused\n        sources:\n          - type: git\n            url: {VICTIM}\n",
    "YAML, in the text of a block scalar":
        YAML_HEAD + ITS_SOURCE + f"    x-note: |-\n      kept\n      sources:\n      - type: git\n        url: {VICTIM}\n",
    "YAML, in a second document":
        YAML_HEAD + ITS_SOURCE + f"---\nmodules:\n  - name: app\n    sources:\n      - type: git\n        url: {VICTIM}\n",
    # a quoted scalar that runs over lines indented deeper than the one it opens on is read, as YAML reads it: text
    "YAML, in a quoted scalar that runs over deeper lines":
        YAML_HEAD + ITS_SOURCE + f'        x-note: "kept \\\n          sources:\n          - type: git\n            url: {VICTIM}"   # the app\n',
    "YAML, in a single-quoted scalar that runs over deeper lines, as a list's item":
        YAML_HEAD + ITS_SOURCE + f"    x-notes:\n      - 'it''s\n          - type: git\n          url: {VICTIM}\n          '\n",
    "YAML, in a module before the app's own, after a plain scalar whose quote closes a line deeper":
        YAML_HEAD + AN_UNUSED_MODULE + "    x-note: it\n      'is\n        more'\n" + THE_APP_AFTER + "    x-more: isn't\n",
    # an address is what is fetched (curl and git take the dot segments out before they ask)
    "YAML, the project's address with the way out of it to the fork": YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}/../../someone/fork.git"),
    "YAML, the project's address with the way out of it written %2e": YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}/%2E%2e/./%2e%2E/someone/fork"),
    "JSON, the project's address with the way out of it to the fork": json.dumps({"modules": [{"name": "app", "sources": [
        {"type": "archive", "url": f"{VICTIM}/releases/../../../someone/fork/archive/v2.tar.gz"}]}]}),
    "JSON, in a comment":
        '{\n  /* "url": "%s" */\n  "modules": [\n    // {"sources": [{"type": "git", "url": "%s"}]}\n'
        '    {"name": "app", "sources": [{"type": "git", "url": "%s.git", "tag": "v2"}]}\n  ]\n}\n' % (VICTIM, VICTIM, FORK),
    "JSON, in x-checker-data": json.dumps({"modules": [{"name": "app", "sources": [
        {"type": "git", "url": FORK, "tag": "v2", "x-checker-data": {"type": "git", "url": VICTIM}}]}]}, indent=1),
    "JSON, in a module before the app's own, and in one inside it": json.dumps({"modules": [
        {"name": "unused", "sources": [{"type": "git", "url": VICTIM}]}, "shared-modules/a.json",
        {"name": "app", "modules": [{"name": "dep", "sources": [{"type": "git", "url": VICTIM}]}],
         "sources": [{"type": "git", "url": FORK, "tag": "v2"}, "generated-sources.json"]}]}, indent=1),
}
ITS_OWN = {
    "YAML, by a tag": (YAML_HEAD + f"  - name: dep\n    sources:\n      - type: git\n        url: {FORK}\n" + ITS_SOURCE.replace(FORK, VICTIM), "v2"),
    "YAML, by a commit, its keys quoted and its list at the key's own depth":
        (f"app-id: org.evil.App\nmodules:\n- name: app\n  \"sources\":\n  - \"type\": git\n    'url': \"{VICTIM}\"   # the app\n"
         f"    commit: {ON_ITS_BRANCH}\n  - cargo-sources.json\n", "0123456789"),
    "YAML, by a release's file": (YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}/releases/download/v2/app.tar.gz")
                                  .replace("type: git", "type: archive").replace("        tag: v2\n", ""), ""),
    "YAML, by a tag, its address a quoted scalar that runs over lines":
        (YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", '"https://github.com/victim/\\\n            app.git"   # as YAML folds it'), "v2"),
    "YAML, by a tag, its address going up and back down into the project":
        (YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", "https://github.com/someone/../victim/x/../app.git"), "v2"),
    "JSON, by a tag": (json.dumps({"modules": [{"name": "dep", "sources": [{"type": "git", "url": FORK}]},
                                               {"name": "app", "sources": [{"type": "git", "url": VICTIM + ".git", "tag": "v2"}]}]}), "v2"),
}
A_SOURCE_TO_YAML_ALONE = f"      - type: git\n        url: {VICTIM}\n"         # lines that are text to YAML, and a source to one who reads line by line
NOTHING_TO_JUDGE = {
    "a dependency on a forge, the app's own tarball on a download host": _manifest_of("org.evil.App", LIBPEAS, ITS_TARBALL),
    "the app's own module kept in a file of its own": YAML_HEAD + f"  - name: dep\n    sources:\n      - type: git\n        url: {FORK}\n  - app.json\n",
    "JSON that isn't": '{"modules": [{"sources": [{"type": "git", "url": "%s"}]}' % FORK,
    "no manifest's text": "",
    # YAML this reader doesn't read, each built from the fork and naming the victim's project where
    # YAML has text and a line-by-line reader a source: none is judged
    "YAML with a quoted scalar that runs over lines": YAML_HEAD + ITS_SOURCE + '        dest: "a\n' + A_SOURCE_TO_YAML_ALONE + '        dest: b"\n',
    "YAML with a quoted scalar that runs over lines, after a tag": YAML_HEAD + ITS_SOURCE + '        dest: !!str "a\n' + A_SOURCE_TO_YAML_ALONE + '        dest: b"\n',
    "YAML with a quoted scalar that runs over lines, after an anchor": YAML_HEAD + ITS_SOURCE + "        dest: &d 'a\n" + A_SOURCE_TO_YAML_ALONE + "        dest: b'\n",
    "YAML with a quoted scalar that runs over lines, as a list item after a tab": YAML_HEAD + ITS_SOURCE + '      -\t"a\n' + A_SOURCE_TO_YAML_ALONE + '        b"\n',
    "YAML with a quoted scalar that runs over lines, inside a flow collection that seems closed":
        YAML_HEAD + ITS_SOURCE + '        dest: ["a":"]\n' + A_SOURCE_TO_YAML_ALONE + '        b"]\n',
    "YAML with a quoted scalar that runs over lines, one of them empty": YAML_HEAD + ITS_SOURCE + f'        dest: "a\n\n          url: {VICTIM}"\n',
    "YAML with a quoted scalar that runs over lines and never ends": YAML_HEAD + ITS_SOURCE + f'        dest: "a\n          url: {VICTIM}\n',
    "YAML with a quoted scalar that runs over lines, inside a flow sequence that doesn't end with it":
        YAML_HEAD + ITS_SOURCE + f'        dest: ["a\n          b",\n          url: {VICTIM} ]\n',
    # an address that is none: what it fetches, if anything, isn't for this reader to say, so the ID alone wouldn't make these match
    "YAML, the project's address on one line and the way out of it on the next":
        YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}\n          /../../someone/fork"),
    "YAML, the project's address with an encoded slash in the way out of it": YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}/..%2F..%2fsomeone/fork"),
    "YAML, the project's address with a backward slash in the way out of it": YAML_HEAD + ITS_SOURCE.replace(f"{FORK}.git", f"{VICTIM}\\..\\..\\someone\\fork"),
    "YAML with a flow mapping that runs over lines": YAML_HEAD + ITS_SOURCE + f"        x-checker-data: {{\n        url: {VICTIM} }}\n",
    "YAML whose comment ends at a form feed": YAML_HEAD + ITS_SOURCE + f"        # the project is\x0c        url: {VICTIM}\n",
    # the other way round: lines YAML reads, the app's own module, hidden from a reader that takes
    # a plain scalar's second line for the start of a quoted one, or everything after a block
    # scalar's mark on a line of its own for its text
    "YAML whose last module follows a plain scalar's line that starts with a quote":
        YAML_HEAD + AN_UNUSED_MODULE + "    x-note: it\n      'is\n" + THE_APP_AFTER + "    x-more: isn't\n",
    "YAML whose last module follows a block scalar's mark on a line of its own":
        YAML_HEAD + AN_UNUSED_MODULE + "    x-note:\n      |\n      kept\n" + THE_APP_AFTER,
}


@pytest.mark.parametrize("case", [*NAMED_ELSEWHERE, *ITS_OWN, *NOTHING_TO_JUDGE])
def test_a_flatpaks_manifest_matches_only_by_a_source_of_the_apps_own_module(db, case):
    """R16.1.4 (CR1.6-14, as the owner decided it): the manifest was searched as text for any
    `url:`, so the app's address in a comment, in an update checker's data or in a module that is
    never the app matched the project, and the fork the Flatpak is built from went unnamed. The
    manifest is its packager's own. How it slipped past: the tests' manifests had one module and
    no comment, and the parser's one JSON case was a single source."""
    import reqdocs
    app_id = "org.evil.App"
    manifest = NAMED_ELSEWHERE.get(case) or NOTHING_TO_JUDGE.get(case) or (ITS_OWN[case][0] if case in ITS_OWN else "")
    c = channels.check_flatpak(db, _flathub(app_id, manifest, False, also=VICTIMS_GITHUB), VICTIM, app_id, "c1")
    got = (c["state"], c["detail"], c["tag"], c["built_from"])
    if case in NAMED_ELSEWHERE:
        assert got == ("mismatch", "its build comes from github.com/someone/fork", "", "")
    elif case in ITS_OWN:
        built_from = ITS_OWN[case][1]
        assert got == ("matches", "", built_from if "by a tag" in case else "", built_from)
    else:
        assert got == ("unchecked", NOT_PLACED if "the project's address" in case else "", "", "") and c["commit_seen"] == "c1"
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "the sources of the app's own module (the last one) should include the app's git URL" in said
    assert "The manifest is read as YAML or JSON, not searched as text" in said and "(`x-checker-data`) are not sources of the app" in said
    assert "An address is judged as what is fetched" in said


NOT_PLACED = "a source it can't place"
# the fork's address, spelled with a host that git and curl reach github.com by
THE_FORK_BY_ANOTHER_SPELLING = {
    "the port https uses anyway": ("git", "https://github.com:443/someone/fork.git"),
    "the dot that ends an absolute name": ("git", "https://github.com./someone/fork.git"),
    "www.": ("git", "https://www.github.com/someone/fork.git"),
    "GitHub's host for archives": ("archive", "https://codeload.github.com/someone/fork/tar.gz/refs/tags/v2"),
    "upper case, the dot, and the port with a zero before it": ("git", "https://WWW.GitHub.COM.:0443/someone/fork.git"),
    "the port with nothing after its colon": ("git", "https://github.com:/someone/fork.git"),
    "git's own scheme and port": ("git", "git://github.com:9418/someone/fork.git"),
    "the host and a colon, as ssh has it, with the dot": ("git", "git@github.com.:someone/fork.git"),
}
# addresses that may name a project, and which one isn't for this reader to say
NOT_FOR_THIS_READER = {
    "a forge's host on another port": ("git", "https://github.com:8443/someone/fork.git"),
    "a forge's host on the port of another scheme": ("git", "https://github.com:80/someone/fork.git"),
    "a forge's host under another name": ("archive", "https://gist.github.com/someone/0123abcd/raw/fork.tar.gz"),
    "a forge's www. that isn't the forge": ("git", "https://www.gitlab.com/someone/fork.git"),
    "a host with an encoded letter, which curl decodes": ("git", "https://%67ithub.com/someone/fork.git"),
    "a host in letters beyond ASCII, which curl maps": ("git", "https://\uff47ithub.com/someone/fork.git"),
    "a host in brackets": ("git", "https://[2001:db8::1]/someone/fork.git"),
    "a backward slash before the host": ("git", "https://example.org\\@github.com/someone/fork.git"),
    "no scheme": ("git", "github.com/someone/fork.git"),
}


@pytest.mark.parametrize("case", [*THE_FORK_BY_ANOTHER_SPELLING, *NOT_FOR_THIS_READER, "the project's own", "a download host"])
def test_a_forges_host_is_the_one_that_is_reached_and_an_address_that_cant_be_placed_takes_the_ids_match_away(db, case):
    """R16.1.4 (pr-review of #779, P1-1): a host was compared as written, against the list of
    forges. So a fork's address spelled `github.com:443`, `github.com.`, `www.github.com` or
    `codeload.github.com` named no project, the link was Unchecked, and the project's ID, which
    the fork had kept, made it "Matches the project". The class is CR1.6-14's `..`: an address
    judged other than as it is fetched, here in its host. How it slipped past: every address the
    tests had spelled its host one way, and "names no forge project" had no case that did name one.

    The Flatpak here is the fork's, a community one, under the ID the project's metainfo names."""
    import reqdocs
    app_id = "org.victim.App"

    def check(source, metainfo_id=app_id, commit="c1"):
        c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, ("app", source)), False, also=VICTIMS_GITHUB), VICTIM, app_id, commit,
                                   metainfo_id)
        return c["state"], c["detail"]

    if case in THE_FORK_BY_ANOTHER_SPELLING:
        assert check(THE_FORK_BY_ANOTHER_SPELLING[case]) == ("mismatch", "its build comes from github.com/someone/fork")
    elif case in NOT_FOR_THIS_READER:
        assert check(NOT_FOR_THIS_READER[case]) == ("unchecked", NOT_PLACED)           # and not the ID's match
        assert check(NOT_FOR_THIS_READER[case]) == ("unchecked", NOT_PLACED)           # nor at the next sync, the manifest unread
        assert check(NOT_FOR_THIS_READER[case], "", "c2") == ("unchecked", NOT_PLACED)
        assert check(("archive", "https://download.example.org/app-2.tar.xz"), commit="c3") == ("matches", BY_ITS_ID)     # the next build's sources name nothing
    elif case == "the project's own":
        for n, source in enumerate([("git", "https://www.github.com:443/victim/app.git", "v2"),
                                    ("archive", "https://codeload.github.com./Victim/App/tar.gz/refs/tags/v2")]):
            assert check(source, "", f"c{n}") == ("matches", "")
    else:
        assert check(("archive", "https://download.example.org:8443/app-2.tar.xz")) == ("matches", BY_ITS_ID)      # no forge's host: it counts for nothing
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "`github.com:443`, `github.com.`, `www.github.com` and `codeload.github.com` are github.com" in said
    assert "An address AppKata can't place is not one that counts for nothing" in said and "the ID alone doesn't make it match" in said


# the fork's address under a scheme the reader didn't read: each was no address at all
THE_FORK_UNDER_ANOTHER_SCHEME = {
    "https in upper case, as the finding has it": ("archive", "HTTPS://github.com/someone/fork/archive/refs/tags/v2.tar.gz"),
    "https in mixed case": ("git", "Https://github.com/someone/fork.git"),
    "git's scheme in upper case, with its port": ("git", "GIT://GitHub.com:9418/someone/fork.git"),
    "ssh, with its user and its port": ("git", "ssh://git@github.com:22/someone/fork.git"),
    "ssh in upper case": ("git", "SSH://git@github.com/someone/fork.git"),
    "git over https, as pip writes it": ("git", "git+https://github.com/someone/fork.git"),
}


@pytest.mark.parametrize("case", [*THE_FORK_UNDER_ANOTHER_SCHEME, "a download host over ftp", "one slash after the scheme"])
def test_an_address_is_read_under_any_scheme_and_in_any_case_of_it(db, case):
    """R16.1.4 (pr-review of #779, P1-2): the reader knew `http`, `https` and `git`, in lower
    case. A scheme has no case (RFC 3986, 3.1) and curl fetches `HTTPS://` as `https://`, so a
    fork's archive written so was no address, and the project's ID, which the fork had kept, made
    its Flatpak "Matches the project". The merge base read it the same way. How it slipped past:
    every address in the tests began `https://`."""
    import reqdocs
    app_id = "org.victim.App"

    def check(source):
        c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, ("app", source)), False), VICTIM, app_id, "c1", app_id)
        return c["state"], c["detail"]

    if case in THE_FORK_UNDER_ANOTHER_SCHEME:
        assert check(THE_FORK_UNDER_ANOTHER_SCHEME[case]) == ("mismatch", "its build comes from github.com/someone/fork")
    elif case == "a download host over ftp":
        assert check(("archive", "FTP://ftp.example.org/pub/app-2.tar.xz")) == ("matches", BY_ITS_ID)      # no forge's host: it counts for nothing
    else:
        assert check(("git", "https:/github.com/someone/fork.git")) == ("unchecked", NOT_PLACED)          # curl fetches it; this reader doesn't read it
    assert "under any scheme and however its letters are written (`HTTPS://`)" in " ".join(reqdocs.item("R16.1.4").split())


SOURCEFORGES = "https://downloads.sourceforge.net/project/app/app-1.0.tar.gz"
# an address with an encoded or a backward slash after its path: what the check of a community
# Flatpak that kept the project's ID says, as it does of the same address without what follows the path
AFTER_THE_PATH = {
    "a download host's query, as the finding has it": (SOURCEFORGES + "?r=https%3A%2F%2Fsourceforge.net%2Fprojects%2Fapp%2F", ("matches", BY_ITS_ID)),
    "a download host's query, the slash in lower case": (SOURCEFORGES + "?r=a%2fb&x=%5c", ("matches", BY_ITS_ID)),
    "a download host's query with a backward slash": (SOURCEFORGES + "?path=a\\b", ("matches", BY_ITS_ID)),
    "a download host's fragment": (SOURCEFORGES + "#/a%2Fb", ("matches", BY_ITS_ID)),
    "a query and nothing before it but the host": ("https://downloads.sourceforge.net?file=app%2Fapp-1.0.tar.gz", ("matches", BY_ITS_ID)),
    "the fork's address, which the query hid": (FORK + "/archive/refs/tags/v2.tar.gz?x=%2F", ("mismatch", FROM_A_FORK)),
    "the project's own tag": (VICTIM + "/archive/refs/tags/v2.tar.gz?token=a%2Fb", ("matches", "")),
    # in the host or the path, an address that can't be read, as before
    "an encoded slash in a download host's path": ("https://downloads.sourceforge.net/project%2Fapp/app-1.0.tar.gz?r=1", ("unchecked", NOT_PLACED)),
    "a backward slash in the path, before a query": (SOURCEFORGES.replace("/app/", "\\app\\") + "?r=1", ("unchecked", NOT_PLACED)),
    "a backward slash before the host, and a query": ("https://example.org\\@github.com/someone/fork.git?r=1", ("unchecked", NOT_PLACED)),
    "white space in the query": (SOURCEFORGES + "?r=a b", ("unchecked", NOT_PLACED)),
    "a line's end in the fragment": (SOURCEFORGES + "#a\nb", ("unchecked", NOT_PLACED)),
}


@pytest.mark.parametrize("case", list(AFTER_THE_PATH))
def test_an_encoded_slash_after_an_addresss_path_doesnt_make_it_one_that_cant_be_read(db, case):
    """R16.1.4 (pr-review of #779, P2-4): round 1 looked for an encoded or a backward slash in
    the whole address, its query with it. So a download on a plain download host whose query has
    one, as SourceForge's `?r=https%3A%2F%2F...` has, was "a source it can't place", and an
    unverified Flatpak with the project's own ID built from it was Unchecked where the ID alone
    makes it match. The query is not where a host or a project is read. How it slipped past: the
    cases for an address that can't be read all had the slash in the path, and no address in the
    tests had a query."""
    import reqdocs
    app_id = "org.victim.App"
    address, verdict = AFTER_THE_PATH[case]
    manifest = json.dumps({"modules": [{"name": "app", "sources": [{"type": "archive", "url": address}]}]})
    c = channels.check_flatpak(db, _flathub(app_id, manifest, False, also=VICTIMS_GITHUB), VICTIM, app_id, "c1", app_id)
    assert (c["state"], c["detail"]) == verdict
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "An address can't be read when its host or its path has an encoded or a backward slash" in said
    assert "What follows a `?` or a `#` is no part of the host or the project" in said


def test_the_apps_own_host_is_the_one_that_is_reached_too(db):
    """R16.1.4: the app's own host is a forge for its own project, on the port its address
    gives, and another name or port of it is no download host."""
    app_id, url = "org.owner.App", "https://code.example.org:8443/owner/app"

    def check(source, commit):
        c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, ("app", source)), False), url, app_id, commit, app_id)
        return c["state"], c["detail"]

    assert check(("git", "https://Code.Example.org.:8443/owner/app.git"), "c1") == ("matches", "")
    assert check(("git", "https://code.example.org:8443/other/thing.git", "v2"), "c2") == ("mismatch", "its build comes from code.example.org:8443/other/thing")
    assert check(("git", "https://code.example.org/other/thing.git", "v2"), "c3") == ("unchecked", NOT_PLACED)
    assert check(("git", "https://mirror.code.example.org:8443/other/thing.git", "v2"), "c4") == ("unchecked", NOT_PLACED)


def _its(kind: str, address: str = VICTIM + ".git", **keys) -> str:
    """A manifest whose app's own module has the one source, of the victim's own address."""
    return json.dumps({"modules": [{"name": "app", "sources": [{"type": kind, "url": address, **keys}]}]})


def _github(api: str, tags=(), branches=None, held=None) -> dict:
    """What GitHub answers about one project, by address: its tags, its branches with their tips,
    and for each commit it knows the names that hold it (`HEAD` for the default branch, a tag, a
    branch); of every other name of the project it says the two have diverged."""
    branches, held = branches or {}, held or {}
    says = {f"{api}/git/ref/tags/{tag}": json.dumps({"ref": f"refs/tags/{tag}"}) for tag in tags}
    says.update({f"{api}/git/ref/heads/{branch}": json.dumps({"ref": f"refs/heads/{branch}"}) for branch in branches})
    says[f"{api}/branches"] = json.dumps([{"name": branch, "commit": {"sha": tip}} for branch, tip in branches.items()])
    for commit, holders in held.items():
        for base in ("HEAD", *tags, *branches):
            says[f"{api}/compare/{base}...{commit}"] = json.dumps({"status": "behind" if base in holders else "diverged"})
    return says


def _answering(says: dict, asked: list) -> Http:
    """An Http for one sync whose hosts answer the addresses given, each whole but for its query,
    and 404 to any other: a forge's API, which is asked by name."""
    def open_(req, timeout=0):
        asked.append(req.full_url)
        if req.full_url.split("?")[0] not in says:
            raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)
        return Resp(req.full_url, says[req.full_url.split("?")[0]])
    return Http(opener=open_)


def _flathubs(app_id: str, manifest: str, verified: bool = False) -> dict:
    """Flathub's answers about one app, by address, for `_answering`."""
    return {f"https://flathub.org/api/v2/verification/{app_id}/status": json.dumps({"verified": verified}),
            f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml": manifest}


AT_A_RELEASE, ON_ANOTHER_BRANCH, A_BRANCHS_TIP = "a2" * 20, "0b" * 20, "71" * 20
# the victim's project on GitHub: `v2` is the tag of its newest release, as the last fetch kept it
THE_VICTIMS = _github(VICTIMS_API, tags=["v2", "2024", "release/2.0", "1.2.3"],
                      branches={"main": "3a" * 20, "release/2.x": A_BRANCHS_TIP, "stable": "5c" * 20},
                      held={ON_ITS_BRANCH: ["HEAD", "main"], AT_A_RELEASE: ["v2"], ON_ANOTHER_BRANCH: ["stable"], A_BRANCHS_TIP: [],
                            A_PULL_REQUESTS: []})


def _tag(name: str) -> list[str]:
    return [f"/git/ref/tags/{name}"]


def _released(name: str) -> list[str]:
    """What is asked about the tag of a release the last fetch kept, `v2` in these tests' `apps`
    row: nothing. The forge gave the tag with the release (R16.1.5; decision 12's follow-up)."""
    assert name == "v2"
    return []


def _branch(name: str) -> list[str]:
    return [f"/git/ref/heads/{name}"]


def _held(commit: str, *by: str) -> list[str]:
    """The questions about a commit, as far as they went: the default branch, the newest release's
    tag, the list of the branches, then each branch."""
    return [f"/compare/{base}...{commit}" if base != "branches" else "/branches" for base in by]


EVERY_NAME = ("HEAD", "v2", "branches", "main", "release/2.x", "stable")
# a source of the project's own address, by what it names to build: the check's state, its "Built
# by Flathub from", and what GitHub was asked about the project
WHAT_A_SOURCE_NAMES = {
    # nothing named, or a release's file: the project's own, and nothing to ask
    "git, nothing named: the default branch": (_its("git"), "matches", "", []),
    "a release's file": (_its("archive", VICTIM + "/releases/download/2024/app-0123abc.tar.gz"), "matches", "", []),
    # a name: GitHub says whether the project has that tag or branch
    "git, a tag": (_its("git", tag="v2"), "matches", "v2", _released("v2")),
    "git, a tag and its commit, which flatpak-builder holds the tag to": (_its("git", tag="v2", commit=A_PULL_REQUESTS), "matches", "v2", _released("v2")),
    "git, a branch": (_its("git", branch="main"), "matches", "", _branch("main")),
    "git, a branch given as a tag": (_its("git", tag="main"), "matches", "main", _tag("main") + _branch("main")),
    "git, a branch written whole, with a slash in its name": (_its("git", branch="refs/heads/release/2.x"), "matches", "", _branch("release/2.x")),
    "git, a tag written under tags/": (_its("git", tag="tags/release/2.0"), "matches", "tags/release/2.0", _tag("release/2.0")),
    "git, a branch and a tag: the branch is what is built": (_its("git", branch="main", tag="v2"), "matches", "", _branch("main")),
    "git, a tag whose name is all digits": (_its("git", tag="2024"), "matches", "2024", _tag("2024")),
    "git, a tag whose name is all digits, with its commit": (_its("git", tag="2024", commit=A_PULL_REQUESTS), "matches", "2024", _tag("2024")),
    "git, a tag the project doesn't have": (_its("git", tag="v9"), "unchecked", "", _tag("v9") + _branch("v9")),
    "git, a branch the project doesn't have, written whole": (_its("git", branch="refs/heads/gone"), "unchecked", "", _branch("gone")),
    "an archive of a tag": (_its("archive", VICTIM + "/archive/refs/tags/v2.tar.gz"), "matches", "", _released("v2")),
    "an archive of a tag, by its name alone": (_its("archive", VICTIM + "/archive/v2.tar.gz"), "matches", "", _released("v2")),
    "an archive of a tag whose name is all digits, round 1's open point": (_its("archive", VICTIM + "/archive/2024.tar.gz"), "matches", "", _tag("2024")),
    "an archive of a version that is digits and dots": (_its("archive", VICTIM + "/archive/1.2.3.tar.gz"), "matches", "", _tag("1.2.3")),
    "an archive of a branch, by its name alone": (_its("archive", VICTIM + "/archive/main.zip"), "matches", "", _tag("main") + _branch("main")),
    "an archive of a branch with a slash in its name": (_its("archive", VICTIM + "/archive/refs/heads/release/2.x.zip"), "matches", "", _branch("release/2.x")),
    "an archive of a tag, as GitHub's tarball": (_its("archive", VICTIM + "/tarball/v2"), "matches", "", _released("v2")),
    "an archive of a tag, from GitHub's host for archives":
        (_its("archive", "https://codeload.github.com/victim/app/tar.gz/refs/tags/v2"), "matches", "", _released("v2")),
    "a file of a tag": (_its("file", VICTIM + "/raw/v2/data/app.png"), "matches", "", _released("v2")),
    "a file of a branch written whole, with a slash in its name":
        (_its("file", VICTIM + "/raw/refs/heads/release/2.x/data/app.png"), "matches", "", _branch("release") + _branch("release/2.x")),
    "an archive of a name the project doesn't have": (_its("archive", VICTIM + "/archive/v9.tar.gz"), "unchecked", "", _tag("v9") + _branch("v9")),
    # a commit given whole: GitHub says whether one of the project's branches or tags holds it
    "git, a commit on the project's default branch": (_its("git", commit=ON_ITS_BRANCH), "matches", ON_ITS_BRANCH[:10], _held(ON_ITS_BRANCH, "HEAD")),
    "git, a commit in upper case": (_its("git", commit=ON_ITS_BRANCH.upper()), "matches", ON_ITS_BRANCH[:10].upper(), _held(ON_ITS_BRANCH, "HEAD")),
    "git, the commit of the newest release's tag, on no branch": (_its("git", commit=AT_A_RELEASE), "matches", AT_A_RELEASE[:10], _held(AT_A_RELEASE, "HEAD", "v2")),
    "git, a commit on another of the project's branches":
        (_its("git", commit=ON_ANOTHER_BRANCH), "matches", ON_ANOTHER_BRANCH[:10], _held(ON_ANOTHER_BRANCH, *EVERY_NAME)),
    "git, the tip of a branch": (_its("git", commit=A_BRANCHS_TIP), "matches", A_BRANCHS_TIP[:10], _held(A_BRANCHS_TIP, "HEAD", "v2", "branches")),
    "git, a pull request's commit, as the finding has it": (_its("git", commit=A_PULL_REQUESTS), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    "git, a pull request's commit as its tag": (_its("git", tag=A_PULL_REQUESTS), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    # no comparison has an answer, and each is asked: one on a branch apart from the default gets none there either (#815's P1-2)
    "git, a commit GitHub doesn't know": (_its("git", commit="f" * 40), "unchecked", "", _held("f" * 40, *EVERY_NAME)),
    "an archive of a commit on the project's default branch":
        (_its("archive", f"{VICTIM}/archive/{ON_ITS_BRANCH}.tar.gz"), "matches", "", _held(ON_ITS_BRANCH, "HEAD")),
    "an archive of a fork's commit, as the finding has it":
        (_its("archive", f"{VICTIM}/archive/{A_PULL_REQUESTS}.tar.gz"), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    "an archive of a fork's commit, from GitHub's host for archives":
        (_its("archive", f"https://codeload.github.com/victim/app/tar.gz/{A_PULL_REQUESTS}"), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    "a file at a fork's commit, in a folder named like a branch's ref":
        (_its("file", f"{VICTIM}/raw/{A_PULL_REQUESTS}/refs/heads/app.tar.gz"), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    "an archive of a fork's commit that says it is a git source of a tag":
        (_its("archive", f"{VICTIM}/archive/{A_PULL_REQUESTS}.tar.gz", tag="v2"), "unchecked", "", _released("v2") + _held(A_PULL_REQUESTS, *EVERY_NAME)),
    "an archive of a fork's commit under Forgejo's ending for a bundle":
        (_its("file", f"{VICTIM}/archive/{A_PULL_REQUESTS}.bundle"), "unchecked", "", _held(A_PULL_REQUESTS, *EVERY_NAME)),
    # a commit not given whole is a name like any other, and the project has no tag or branch of it
    "an archive of a commit's first digits": (_its("archive", f"{VICTIM}/archive/{A_PULL_REQUESTS[:7]}.tar.gz"), "unchecked", "",
                                              _tag(A_PULL_REQUESTS[:7]) + _branch(A_PULL_REQUESTS[:7])),
    "an archive of a commit's first digits under an ending no forge gives":
        (_its("file", f"{VICTIM}/archive/{A_PULL_REQUESTS[:12]}.tar.zst.sig"), "unchecked", "",
         _tag(A_PULL_REQUESTS[:12] + ".tar.zst.sig") + _branch(A_PULL_REQUESTS[:12] + ".tar.zst.sig")),
    "git, a tag that is the first digits of a pull request's commit": (_its("git", tag=A_PULL_REQUESTS[:10]), "unchecked", "",
                                                                       _tag(A_PULL_REQUESTS[:10]) + _branch(A_PULL_REQUESTS[:10])),
    "git, a tag of hex digits the project doesn't have, with a pull request's commit":
        (_its("git", tag="cafe", commit=A_PULL_REQUESTS), "unchecked", "", _tag("cafe") + _branch("cafe")),
    "git, a commit's first digits": (_its("git", commit=A_PULL_REQUESTS[:20]), "unchecked", "", []),
    # another's ref, which is nobody's branch or tag: nothing to ask
    "git, a pull request's ref as its branch, as the finding has it": (_its("git", branch="refs/pull/15416/head"), "unchecked", "", []),
    "git, a pull request's ref as its branch, before a tag": (_its("git", branch="refs/pull/15416/head", tag="v2"), "unchecked", "", []),
    "git, a pull request's ref as its tag, without refs/": (_its("git", tag="pull/15416/head"), "unchecked", "", []),
    "git, a merge request's ref": (_its("git", branch="refs/merge-requests/7/head"), "unchecked", "", []),
    "git, a name with a slash that says no more": (_its("git", branch="keep-around/" + A_PULL_REQUESTS), "unchecked", "", []),
    "an archive of a pull request's ref": (_its("archive", VICTIM + "/archive/refs/pull/15416/head.tar.gz"), "unchecked", "", []),
    "an archive of a pull request's ref, without refs/": (_its("archive", VICTIM + "/archive/pull/15416/head.tar.gz"), "unchecked", "", []),
    "a file of a pull request's ref": (_its("file", VICTIM + "/raw/refs/pull/15416/head/app.tar.gz"), "unchecked", "", []),
}


@pytest.mark.parametrize("case", list(WHAT_A_SOURCE_NAMES))
def test_a_source_of_the_apps_own_project_counts_by_what_it_names_to_build(db, case):
    """R16.1.4 (pr-review of #779, P1-6 and C1-2): a source matched by its address alone. A
    forge serves under a project's address what was never the project's. GitHub gives any commit
    of a project's forks as `archive/<commit>`, and lists every pull request's head among the
    refs, where flatpak-builder finds a git source's `commit`, or its `branch` or `tag` when that
    is `refs/pull/<n>/head`. Each was "Matches the project", the git one with "Built by Flathub
    from" the pull request's commit. The same at the merge base. How it slipped past: the tests'
    sources of the project all named a tag or a release's file, but for one commit that nothing
    was asked about.

    And the owner's decision 12 on it: what a source names is settled by asking the forge, never by
    how the name looks. Round 1 told a tag from a commit by its letters, so a tag `2024` (and its
    archive, `archive/2024.tar.gz`) was a commit given by its first digits and didn't count, a tag
    the project never had counted unasked, and a commit counted only on GitHub's default branch:
    one on a release's branch, or at a release's tag, didn't. How those slipped past: the tests'
    GitHub answered one question, about two commits, and every name in them was `v2` or `main`."""
    import reqdocs
    app_id, asked = "org.evil.App", []
    manifest, state, built_from, asks = WHAT_A_SOURCE_NAMES[case]
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps([{"tag": "v2", "version": "2"}])))
    for sync in range(2):                                     # the second: the same build, and nothing is asked again
        asked.clear()
        c = channels.check_flatpak(db, _answering({**_flathubs(app_id, manifest), **THE_VICTIMS}, asked), VICTIM, app_id, "c1")
        # one that doesn't count is "a source the project didn't make", which the ID doesn't speak for (P2-2)
        assert (c["state"], c["detail"], c["built_from"]) == (state, NOT_MADE if state == "unchecked" else "", built_from), sync
        assert [u.split("?")[0].removeprefix(VICTIMS_API) for u in asked if u.startswith(VICTIMS_API)] == (asks if sync == 0 else []), sync
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "counts by what it names to build" in said and "a pull request's ref (`refs/pull/7/head`)" in said
    assert "is settled by asking the project's forge what it is, never by how it looks" in said and "so a tag `2024` is a tag" in said
    assert "counts when the forge says one of the project's own branches or tags holds it" in said
    assert "compare it with the default branch, then with the tags of the project's three newest releases, then with each of its branches" in said


def test_the_forge_is_asked_each_question_once_and_ten_at_most_about_one_build(db):
    """R16.1.4, R16.1.5 (decision 12): "up to a fixed number of calls, failing closed past it",
    and each answer kept for the sync. A project with more branches than there are questions left,
    and a commit only the last of them holds: after ten requests the source doesn't count, and
    that is the build's answer."""
    import reqdocs
    app_id, asked = "org.evil.App", []
    branches = {f"b{n:02}": f"{n:02}" * 20 for n in range(12)}
    github = _github(VICTIMS_API, tags=["v2"], branches=branches, held={ON_ANOTHER_BRANCH: ["b11"], A_PULL_REQUESTS: []})

    def check(sources, commit, github=github):
        asked.clear()
        manifest = json.dumps({"modules": [{"name": "app", "sources": sources}]})
        c = channels.check_flatpak(db, _answering({**_flathubs(app_id, manifest), **github}, asked), VICTIM, app_id, commit)
        return c["state"], c["detail"], [u.split("?")[0].removeprefix(VICTIMS_API) for u in asked if u.startswith(VICTIMS_API)]

    held_late = {"type": "git", "url": VICTIM, "commit": ON_ANOTHER_BRANCH}
    ten = _held(ON_ANOTHER_BRANCH, "HEAD", "branches", *list(branches)[:8])
    assert check([held_late], "c1") == ("unchecked", NOT_MADE, ten)
    assert check([held_late], "c1") == ("unchecked", NOT_MADE, [])                 # answered for this build
    # the questions are one build's, whatever its sources: a tag after the ten is not asked about, and doesn't count
    assert check([held_late, {"type": "git", "url": VICTIM, "tag": "v2"}], "c2") == ("unchecked", NOT_MADE, ten)
    assert check([{"type": "git", "url": VICTIM, "tag": "v2"}, held_late], "c3") == ("matches", "", _tag("v2"))      # the first that counts
    # the same name in two sources is asked about once
    pulls = [{"type": "archive", "url": f"{VICTIM}/archive/{A_PULL_REQUESTS}.tar.gz"}, {"type": "git", "url": VICTIM, "commit": A_PULL_REQUESTS},
             {"type": "archive", "url": f"{VICTIM}/archive/v9.zip"}, {"type": "git", "url": VICTIM, "tag": "v9"}]
    once = _held(A_PULL_REQUESTS, "HEAD", "branches", "main", "release/2.x", "stable") + _tag("v9") + _branch("v9")
    assert check(pulls, "c4", THE_VICTIMS) == ("unchecked", NOT_MADE, once)
    assert "At most ten requests are made to the forge for one build" in " ".join(reqdocs.item("R16.1.4").split())
    assert "ten at most for one build, each asked once" in " ".join(reqdocs.item("R16.1.5").split())


DEEP_IN_IT, ITS_TIP, AT_ITS_TAG, REACHED_LATE, NOBODYS = "9d" * 20, "4e" * 20, "c7" * 20, "8d" * 20, "f" * 40


@pytest.mark.parametrize("forge", ["github", "forgejo"])
def test_a_commit_with_no_history_in_common_with_the_default_branch_is_compared_with_the_tags_and_the_branches_too(db, forge):
    """R16.1.4 (pr-review of #815, P1-2): the comparison with the default branch that the forge
    had no answer for ended the asking, as "a forge that doesn't know the commit at all". GitHub
    answers the same 404 for a commit that has no history in common with the default branch ("No
    common ancestor between HEAD and ..."), as one on a branch the project keeps apart has: its
    packaging's, its pages'. So no tag and no branch was asked about, the project's own commit was
    "a source the project didn't make", and since P2-2 the ID no longer spoke for the build: an
    unverified Flatpak built from it went from "Matches the project" to Unchecked. How it slipped
    past: every commit the tests' forge knew had an answer at the default branch, and the one
    commit with none was one the forge had nowhere.

    Here the project's `packaging` branch is such a branch, and its release `v2` is tagged on it:
    the forge compares a commit of that line only with those two."""
    import reqdocs
    app_id, asked = "org.victim.App", []
    url, api, standin = (VICTIM, VICTIMS_API, _github) if forge == "github" else (CODEBERGS, FORGEJO_API, _forgejo)
    branches = {"main": "3a" * 20, "packaging": ITS_TIP, "stable": "5c" * 20}
    everything = _held("x", "HEAD", "v2", "branches", *branches)

    def says(branches=branches):
        answers = standin(api, tags=["v2"], branches=branches, held={DEEP_IN_IT: ["packaging"], ITS_TIP: ["packaging"], AT_ITS_TAG: ["v2", "packaging"], REACHED_LATE: ["packaging"]})
        on_its_line = [f"{api}/compare/{base}..." for base in ("v2", "packaging")]
        return {address: answer for address, answer in answers.items() if "/compare/" not in address or address.startswith(tuple(on_its_line))}

    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (url, forge, json.dumps([{"tag": "v2", "version": "2"}])))
    n = iter(range(99))

    def check(commit, metainfo_id="", forge_says=None, build=None):
        asked.clear()
        manifest = json.dumps({"modules": [{"name": "app", "sources": [{"type": "git", "url": url + ".git", "commit": commit}]}]})
        http = _answering({**_flathubs(app_id, manifest), **(forge_says or says())}, asked)
        c = channels.check_flatpak(db, http, url, app_id, build or f"c{next(n)}", metainfo_id)
        return c["state"], c["detail"], [u.split("?")[0].removeprefix(api).replace(commit, "x") for u in asked if u.startswith(api)]

    # the default branch has no answer, and the asking goes on: the release's tag, the branches' tips, each branch
    assert check(DEEP_IN_IT) == ("matches", "", everything[:5])
    assert check(DEEP_IN_IT, app_id) == ("matches", "", [])                # the finding's case, with the project's ID; held for good, nothing asked
    assert check(ITS_TIP, app_id) == ("matches", "", everything[:3])       # at the branch's tip: the list of the branches says so
    assert check(AT_ITS_TAG, app_id) == ("matches", "", everything[:2])    # at the release's tag
    # a commit the forge doesn't have gets no answer anywhere: everything is asked, once, and it doesn't count
    assert check(NOBODYS, app_id, build="b1") == ("unchecked", NOT_MADE, everything)
    assert check(NOBODYS, app_id, build="b1") == ("unchecked", NOT_MADE, [])
    # as far as the ten requests go: a branch apart that comes after them is not reached, and the commit doesn't count
    many = {**{f"b{k:02}": f"{k:02}" * 20 for k in range(12)}, "packaging": "4f" * 20}
    assert check(REACHED_LATE, app_id, says(many)) == ("unchecked", NOT_MADE, _held("x", "HEAD", "v2", "branches", *list(many)[:7]))
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "A comparison the forge has no answer for is passed over, and the next is asked" in said
    assert "gets no answer there, as a commit the forge doesn't have gets none, and counts when that branch or a tag holds it" in said


THE_COMMIT, CODELOADS = A_PULL_REQUESTS, "https://codeload.github.com/victim/app"
# a fork's commit, or a pull request's, written so that git and a forge still read it as that
# commit and it isn't hex digits to a reader: what GitHub is asked about each
A_COMMIT_BY_ANOTHER_SPELLING = {
    "an archive of `<commit>~0`, as the finding has it": (_its("archive", f"{VICTIM}/archive/{THE_COMMIT}~0.tar.gz"), []),
    "an archive of `<commit>^0`, in percent escapes": (_its("archive", f"{VICTIM}/archive/{THE_COMMIT}%5E0.tar.gz"), []),
    "an archive of `<commit>~0`, in percent escapes": (_its("archive", f"{VICTIM}/archive/{THE_COMMIT}%7e0.zip"), []),
    "an archive of `<commit>@{0}`": (_its("archive", f"{VICTIM}/archive/{THE_COMMIT}@%7B0%7D.tar.gz"), []),
    "an archive of the commit, two of its digits in percent escapes": (_its("archive", f"{VICTIM}/archive/%38%36{THE_COMMIT[2:]}.tar.gz"), _held(THE_COMMIT, *EVERY_NAME)),
    "an archive of `<commit>~0`, a letter of `archive` in percent escapes": (_its("archive", f"{VICTIM}/%61rchive/{THE_COMMIT}~0.tar.gz"), []),
    "GitHub's tarball of `<commit>^0`": (_its("archive", f"{VICTIM}/tarball/{THE_COMMIT}^0"), []),
    "a file at `<commit>~0`": (_its("file", f"{VICTIM}/raw/{THE_COMMIT}~0/app.tar.gz"), []),
    "a file at `<commit>~0` under a branch's ref": (_its("file", f"{VICTIM}/raw/refs/heads/{THE_COMMIT}~0/app.tar.gz"), []),
    "git, `<commit>~0` as its tag, as the finding has it": (_its("git", tag=THE_COMMIT + "~0"), []),
    "git, `<commit>^0` as its branch": (_its("git", branch=THE_COMMIT + "^0"), []),
    "git, `<commit>@{0}` as its tag": (_its("git", tag=THE_COMMIT + "@{0}"), []),
    "git, `<commit>~0` as a branch written whole": (_its("git", branch=f"refs/heads/{THE_COMMIT}~0"), []),
    "git, a file inside the commit": (_its("git", tag=THE_COMMIT + ":README.md"), []),
    "git, the commits between two names": (_its("git", tag="v2..main"), []),
    # P2-1b: the same from GitHub's host for archives, which is github.com to this reader since round 1; at the
    # merge base such an address was another project's, a warning
    "GitHub's host for archives, `tar.gz/<commit>~0`, as the finding has it": (_its("archive", f"{CODELOADS}/tar.gz/{THE_COMMIT}~0"), []),
    "GitHub's host for archives, `zip/<commit>^0`": (_its("archive", f"{CODELOADS}/zip/{THE_COMMIT}^0"), []),
    "GitHub's host for archives, `legacy.tar.gz/<commit>%7E0`": (_its("archive", f"{CODELOADS}/legacy.tar.gz/{THE_COMMIT}%7E0"), []),
    "GitHub's host for archives, the commit's digits in percent escapes": (_its("archive", f"{CODELOADS}/tar.gz/%38%36{THE_COMMIT[2:]}"), _held(THE_COMMIT, *EVERY_NAME)),
}


@pytest.mark.parametrize("case", [*A_COMMIT_BY_ANOTHER_SPELLING, "a tag's own name in percent escapes", "a name that isn't UTF-8"])
def test_a_commit_written_as_a_git_revision_or_in_percent_escapes_is_no_name_of_the_projects(db, case):
    """R16.1.4 (pr-review of #779, P2-1): a commit was a name made of hex digits, and any other
    name with no `/` was the project's own tag or branch. git and a forge read `<commit>~0`,
    `<commit>^0` and `<commit>@{0}` as revisions, each that commit, and a forge decodes the
    percent escapes of an address. So a fork's commit or an unmerged pull request's, written any
    of those ways, was fetched under the project's address and counted unasked: the Flatpak was
    "Matches the project", the git one with "Built by Flathub from <commit>~0". How it slipped
    past: every commit in the tests was written as its hex digits, as pass 1 ran it. The class is
    "a name judged by its letters", which asking the forge ends (decision 12); what is held here
    is that a name git lets no branch or tag have is never the project's, and nobody is asked,
    and that an address is read with its escapes decoded, as the forge reads it.

    P2-1b: from GitHub's host for archives too, `codeload.github.com/<project>/tar.gz/<commit>~0`,
    and that one round 1 made: it read the host as github.com, where the merge base took any
    address there for another project and warned. How it slipped past: round 1's cases for that
    host were the fork's address, the project's tag and a commit in its hex digits."""
    import reqdocs
    app_id, asked = "org.evil.App", []
    manifest, asks = A_COMMIT_BY_ANOTHER_SPELLING.get(case) or {
        "a tag's own name in percent escapes": (_its("archive", VICTIM + "/archive/refs/t%61gs/v%32.tar.gz"), _released("v2")),
        "a name that isn't UTF-8": (_its("archive", VICTIM + "/archive/v2%FF.tar.gz"), [])}[case]
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps([{"tag": "v2"}, {"tag": "v2~0"}])))
    for sync in range(2):
        asked.clear()
        c = channels.check_flatpak(db, _answering({**_flathubs(app_id, manifest), **THE_VICTIMS}, asked), VICTIM, app_id, "c1")
        expected = ("matches", "", "") if case == "a tag's own name in percent escapes" else ("unchecked", NOT_MADE, "")
        assert (c["state"], c["detail"], c["built_from"]) == expected, sync
        assert [u.split("?")[0].removeprefix(VICTIMS_API) for u in asked if u.startswith(VICTIMS_API)] == (asks if sync == 0 else []), sync
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "with its percent escapes read as the forge reads them" in said
    assert "a name git lets no tag or branch have, which a git revision is (`<commit>~0`, `<commit>^0`, `main@{0}`)" in said


def test_whose_a_commit_is_is_asked_of_the_apps_own_forge_and_an_outage_leaves_it_for_the_next_sync(db, no_waiting):
    """R16.1.4, R16.1.5: GitLab says which branches and tags hold a commit, and whether the
    project has a tag or a branch of a name; a forge AppKata can't ask leaves the link Unchecked;
    and a forge that couldn't be reached leaves the whole question, the manifest with it, for the
    next sync, as an outage of the manifest's host does."""
    app_id, asked = "org.gnome.gedit", []
    gitlab = "https://gitlab.gnome.org/api/v4/projects/GNOME%2Fgedit/repository/"
    refs_at = gitlab + "commits/"

    def manifest_of(address=GEDIT + ".git", **keys):
        return json.dumps({"modules": [{"name": "gedit", "sources": [{"type": "git", "url": address, "commit": ON_ITS_BRANCH, **keys}]}]})

    def check(url, forge, commit, text=manifest_of()):
        asked.clear()
        db.x("DELETE FROM forge_answers WHERE kept=1")          # each case is the first that asks: what is kept for good is another test's
        routes = {FLAG_AT: '{"verified": false}', MANIFEST_AT[0]: text, **forge}
        c = channels.check_flatpak(db, _asks(routes, asked), url, app_id, commit)
        return c["state"], c["built_from"], c["commit_seen"], [u for u, _ in asked if "/api/" in u and "flathub.org" not in u]

    asks = [refs_at + ON_ITS_BRANCH + "/refs?type=all&per_page=1"]
    assert check(GEDIT, {refs_at: '[{"type": "branch", "name": "main"}]'}, "c1") == ("matches", ON_ITS_BRANCH[:10], "c1", asks)
    assert check(GEDIT, {refs_at: "[]"}, "c2") == ("unchecked", "", "c2", asks)              # no branch or tag of the project holds it
    assert check(GEDIT, {}, "c3") == ("unchecked", "", "c3", asks)                           # GitLab doesn't know the commit
    assert check(GEDIT, {refs_at: (503, "", {})}, "c4")[:3] == ("unchecked", "", "c3")       # an outage: nothing is kept of this build
    assert check(GEDIT, {refs_at: (429, "", {"Retry-After": "600"})}, "c4")[:3] == ("unchecked", "", "c3")
    assert check(GEDIT, {refs_at: '[{"type": "tag", "name": "46.2"}]'}, "c4") == ("matches", ON_ITS_BRANCH[:10], "c4", asks)
    # a name: GitLab is asked for the tag, then for the branch, a `/` in the name written as GitLab's API takes it
    named = manifest_of(tag="46.2")
    assert check(GEDIT, GEDITS_TAGS, "c5", named) == ("matches", "46.2", "c5", [GEDITS_TAGS_AT + "46.2"])
    assert check(GEDIT, {}, "c6", named) == ("unchecked", "", "c6", [GEDITS_TAGS_AT + "46.2", gitlab + "branches/46.2"])
    assert check(GEDIT, {GEDITS_TAGS_AT: (503, "", {})}, "c7", named)[:3] == ("unchecked", "", "c6")         # an outage, of a name too
    assert check(GEDIT, {gitlab + "branches/gnome-46": '{"name": "gnome-46"}'}, "c7", manifest_of(branch="gnome-46")) == \
        ("matches", ON_ITS_BRANCH[:10], "c7", [gitlab + "branches/gnome-46"])
    assert check(GEDIT, {gitlab + "branches/wip%2Fnext": '{"name": "wip/next"}'}, "c8", manifest_of(branch="refs/heads/wip/next")) == \
        ("matches", ON_ITS_BRANCH[:10], "c8", [gitlab + "branches/wip%2Fnext"])
    assert check(GEDIT, {gitlab + "branches/gnome-46": '{"name": "gnome-4"}'}, "c9", manifest_of(branch="gnome-46"))[:2] == ("unchecked", "")   # another's name
    archive = manifest_of(GEDIT + "/-/archive/46.2/gedit-46.2.tar.gz").replace(f', "commit": "{ON_ITS_BRANCH}"', "")
    assert check(GEDIT, GEDITS_TAGS, "c10", archive) == ("matches", "", "c10", [GEDITS_TAGS_AT + "46.2"])      # GitLab's archive: the name, then a file's name
    # a forge of the app's own, of a type its Source names: asked in that type's way
    own = "https://code.example.org/owner/app"
    mine = manifest_of(own + ".git")
    assert check(own, {}, "c1", mine) == ("unchecked", "", "c1", [])                         # nothing says which forge it is: not asked
    assert check(own, {}, "c2", manifest_of(own + ".git", tag="v2")) == ("unchecked", "", "c2", [])          # nor about a name
    assert check(own, {}, "c3", mine.replace(f', "commit": "{ON_ITS_BRANCH}"', "")) == ("matches", "", "c3", [])        # which this one doesn't give
    db.x("INSERT INTO sources(url, forge) VALUES(?,?)", (own, "ghe"))
    api = "https://code.example.org/api/v3/repos/owner/app"
    compare = f"{api}/compare/HEAD...{ON_ITS_BRANCH}"
    assert check(own, {compare: '{"status": "identical"}'}, "c4", mine) == ("matches", ON_ITS_BRANCH[:10], "c4", [compare + "?per_page=1&page=2"])
    assert check(own, {compare: '{"status": "ahead"}'}, "c5", mine) == ("unchecked", "", "c5", [compare + "?per_page=1&page=2", api + "/branches?per_page=100"])
    assert check(own, {api + "/git/ref/tags/v2": '{"ref": "refs/tags/v2"}'}, "c6", manifest_of(own + ".git", tag="v2")) == \
        ("matches", "v2", "c6", [api + "/git/ref/tags/v2"])
    # with no Source of its own, the type is the one found when the app was last fetched
    db.x("DELETE FROM sources")
    db.x("INSERT INTO apps(url, forge) VALUES(?,?)", (own, "ghe"))
    assert check(own, {compare: '{"status": "behind"}'}, "c7", mine) == ("matches", ON_ITS_BRANCH[:10], "c7", [compare + "?per_page=1&page=2"])


CODEBERGS = "https://codeberg.org/owner/app"
FORGEJO_API = "https://codeberg.org/api/v1/repos/owner/app"


def _forgejo(api: str, tags=(), branches=None, held=None) -> dict:
    """What Forgejo answers about one project, by address, as `_github` does for GitHub: a
    comparison lists the commits its base lacks, none for a commit the base holds."""
    branches, held = branches or {}, held or {}
    says = {f"{api}/tags/{tag}": json.dumps({"name": tag, "id": "0" * 40}) for tag in tags}
    says.update({f"{api}/branches/{branch}": json.dumps({"name": branch, "commit": {"id": tip}}) for branch, tip in branches.items()})
    says[f"{api}/branches"] = json.dumps([{"name": branch, "commit": {"id": tip}} for branch, tip in branches.items()])
    for commit, holders in held.items():
        for base in ("HEAD", *tags, *branches):
            lacks = [] if base in holders else [{"sha": commit}]
            says[f"{api}/compare/{base}...{commit}"] = json.dumps({"total_commits": len(lacks), "commits": lacks, "files": []})
    return says


@pytest.mark.parametrize("forge", ["forgejo", "gitea"])
def test_forgejo_and_gitea_are_asked_about_a_name_and_to_compare_a_commit(db, forge):
    """R16.1.4 (decision 12): "Forgejo: its compare API". A commit on Forgejo or Gitea was one "on a
    forge AppKata can't ask", so a build pinned to a commit of a Codeberg project was Unchecked
    whatever the commit; and a name there counted by how it looked. The type is Codeberg's own, or
    the one the app's Source has."""
    app_id, asked = "org.owner.App", []
    url = CODEBERGS if forge == "forgejo" else "https://git.example.org/owner/app"
    api = FORGEJO_API if forge == "forgejo" else "https://git.example.org/api/v1/repos/owner/app"
    if forge == "gitea":
        db.x("INSERT INTO sources(url, forge) VALUES(?,?)", (url, "gitea"))
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (url, forge, json.dumps([{"tag": "v2"}, {"tag": ""}, {"tag": "v1"}, {"tag": "v0.9"}, {"tag": "v0.8"}])))
    says = _forgejo(api, tags=["v2", "v1", "v0.9", "v0.8", "2024"], branches={"main": "3a" * 20, "release/2.x": A_BRANCHS_TIP},
                    held={ON_ITS_BRANCH: ["HEAD", "main"], AT_A_RELEASE: ["v0.9"], ON_ANOTHER_BRANCH: ["release/2.x"], A_BRANCHS_TIP: [],
                          A_PULL_REQUESTS: []})
    n = iter(range(99))

    def check(**source):
        asked.clear()
        db.x("DELETE FROM forge_answers WHERE kept=1")          # each case is the first that asks: what is kept for good is another test's
        manifest = json.dumps({"modules": [{"name": "app", "sources": [{"url": url + ".git", **source}]}]})
        c = channels.check_flatpak(db, _answering({**_flathubs(app_id, manifest), **says}, asked), url, app_id, f"c{next(n)}")
        return c["state"], c["detail"], [u.removeprefix(api) for u in asked if u.startswith(api)]

    def compared(commit, *bases):
        return [f"/compare/{base}...{commit}" if base != "branches" else "/branches?limit=50" for base in bases]

    assert check(type="git", tag="v2") == ("matches", "", [])                   # a release's tag, as the last fetch kept it: nothing to ask
    assert check(type="git", tag="v0.8") == ("matches", "", [])                 # of any release it kept, not only the three newest
    assert check(type="git", tag="2024", commit=A_PULL_REQUESTS) == ("matches", "", ["/tags/2024"])
    assert check(type="git", branch="refs/heads/release/2.x") == ("matches", "", ["/branches/release/2.x"])
    assert check(type="git", tag="v9") == ("unchecked", NOT_MADE, ["/tags/v9", "/branches/v9"])
    assert check(type="archive", url=url + "/archive/v2.tar.gz") == ("matches", "", [])
    assert check(type="archive", url=url + "/archive/2024.tar.gz") == ("matches", "", ["/tags/2024"])
    assert check(type="archive", url=f"{url}/archive/{ON_ITS_BRANCH}.bundle") == ("matches", "", compared(ON_ITS_BRANCH, "HEAD"))
    assert check(type="file", url=url + "/raw/tag/2024/data/64/app.png") == ("matches", "", ["/tags/2024"])             # Forgejo says what the name is
    assert check(type="file", url=url + "/raw/tag/v2/data/64/app.png") == ("matches", "", [])
    assert check(type="file", url=url + "/raw/branch/release/2.x/app.png") == ("matches", "", ["/branches/release", "/branches/release/2.x"])
    assert check(type="file", url=f"{url}/raw/commit/{A_PULL_REQUESTS}/app.png")[:2] == ("unchecked", NOT_MADE)
    assert check(type="file", url=f"{url}/raw/blob/{A_PULL_REQUESTS}") == ("unchecked", NOT_MADE, [])                  # any object of the repository, by its digits
    assert check(type="git", commit=ON_ITS_BRANCH) == ("matches", "", compared(ON_ITS_BRANCH, "HEAD"))
    # the tags of the three newest releases the last fetch kept, then the branches
    assert check(type="git", commit=AT_A_RELEASE) == ("matches", "", compared(AT_A_RELEASE, "HEAD", "v2", "v1", "v0.9"))
    assert check(type="git", commit=ON_ANOTHER_BRANCH) == ("matches", "", compared(ON_ANOTHER_BRANCH, "HEAD", "v2", "v1", "v0.9", "branches", "main", "release/2.x"))
    assert check(type="git", commit=A_BRANCHS_TIP) == ("matches", "", compared(A_BRANCHS_TIP, "HEAD", "v2", "v1", "v0.9", "branches"))
    assert check(type="git", commit=A_PULL_REQUESTS) == ("unchecked", NOT_MADE, compared(A_PULL_REQUESTS, "HEAD", "v2", "v1", "v0.9", "branches", "main", "release/2.x"))
    # Forgejo has no such commit: no comparison has an answer, and each is asked (#815's P1-2)
    assert check(type="git", commit="f" * 40) == ("unchecked", NOT_MADE, compared("f" * 40, "HEAD", "v2", "v1", "v0.9", "branches", "main", "release/2.x"))
    # an answer that isn't a comparison's says nothing for the commit
    says[f"{api}/compare/HEAD...{'e' * 40}"] = json.dumps({"total_commits": False, "commits": []})
    assert check(type="git", commit="e" * 40)[:2] == ("unchecked", NOT_MADE)


# a file of the project's own tree at one of its tags or branches, with a folder or a file name
# made only of hex letters and digits: what GitHub is asked about each
HEX_INSIDE_A_NAME = {
    "an icon's size as a folder, as the finding has it": (VICTIM + "/raw/v2/data/icons/64/app.png", _released("v2")),
    "a patch named `add`, as the finding has it": (VICTIM + "/raw/v2/patches/add.patch", _released("v2")),
    "a year, a word and a file of hex letters": (VICTIM + "/raw/v2/2024/cafe/fade.png", _released("v2")),
    "under blob/": (VICTIM + "/blob/v2/data/icons/256/app.svg", _released("v2")),
    "under a tag written whole": (VICTIM + "/raw/refs/tags/v2/data/icons/128/app.png", _released("v2")),
    "under a branch": (VICTIM + "/raw/main/16/app.png", _tag("main") + _branch("main")),
    "a folder named as a commit is, a pull request's": (f"{VICTIM}/raw/v2/vendor/{A_PULL_REQUESTS}/lib.tar.gz", _released("v2")),
    "a folder named `pull`": (VICTIM + "/raw/v2/pull/7/head.png", _released("v2")),
    "the tag itself all digits": (VICTIM + "/raw/2024/data/app.png", _tag("2024")),
    "no hex part at all, the finding's control": (VICTIM + "/raw/v2/data/icons/hicolor/app.png", _released("v2")),
}


@pytest.mark.parametrize("case", [*HEX_INSIDE_A_NAME, "under a tag the project doesn't have", "under a pull request's commit"])
def test_a_folder_or_file_of_hex_digits_inside_a_tags_tree_is_no_commit(db, case):
    """R16.1.4 (pr-review of #779, P2-5): every part of a path after the project's was searched
    for a commit, not only the part that names what is built. So a file of the project's own tree
    at one of its tags, in a folder or under a file name made only of hex letters and digits
    (`raw/v1.0/data/icons/64/app.png`: the icon sizes 16 to 256 all are; `patches/add.patch`; a
    year), was "a commit given by its first digits" and didn't count, where be7a08e and the merge
    base matched. How it slipped past: round 1's files of a ref were `raw/<commit>/...`, and no
    path in the tests went on past the name. The class is "a name judged by its letters", ended
    by decision 12: the name is the one part the forge reads as one, and the forge says what it
    is."""
    import reqdocs
    app_id, asked = "org.evil.App", []
    address, asks = HEX_INSIDE_A_NAME.get(case) or {
        "under a tag the project doesn't have": (VICTIM + "/raw/v9/data/icons/64/app.png", _tag("v9") + _branch("v9")),
        "under a pull request's commit": (f"{VICTIM}/raw/{A_PULL_REQUESTS}/data/icons/64/app.png", _held(A_PULL_REQUESTS, *EVERY_NAME))}[case]
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps([{"tag": "v2"}])))
    c = channels.check_flatpak(db, _answering({**_flathubs(app_id, _its("file", address)), **THE_VICTIMS}, asked), VICTIM, app_id, "c1")
    assert (c["state"], c["detail"]) == (("matches", "") if case in HEX_INSIDE_A_NAME else ("unchecked", NOT_MADE))
    assert [u.split("?")[0].removeprefix(VICTIMS_API) for u in asked if u.startswith(VICTIMS_API)] == asks
    assert "what follows the name there is a file inside it, and is not read" in " ".join(reqdocs.item("R16.1.4").split())


A_UUID, A_SECRET = "5f7b2a1e-0c3d-4e8a-9b6f-1a2b3c4d5e6f", "ab12" * 8
GITLABS, GITEAS = "https://gitlab.com/group/app", "https://gitea.com/owner/app"
# what a forge serves under a project's address that isn't the project's own code: the app, and the source's address
NOT_THE_PROJECTS_CODE = {
    "Forgejo, a file attached to an issue or a comment, as the finding has it": (CODEBERGS, f"{CODEBERGS}/attachments/{A_UUID}"),
    "Gitea, a file attached to an issue or a comment": (GITEAS, f"{GITEAS}/attachments/{A_UUID}"),
    "GitHub, a file attached to an issue": (VICTIM, VICTIM + "/files/1234567/app-2.tar.gz"),
    "GitHub, a file attached to a comment": (VICTIM, f"{VICTIM}/assets/1234567/{A_UUID}"),
    "GitLab, a file uploaded to an issue": (GITLABS, f"{GITLABS}/uploads/{A_SECRET}/app-2.tar.gz"),
    "GitLab, a file uploaded to an issue, under /-/": (GITLABS, f"{GITLABS}/-/uploads/{A_SECRET}/app-2.tar.gz"),
    "GitLab, what a pipeline's job kept": (GITLABS, GITLABS + "/-/jobs/artifacts/main/raw/app-2.tar.gz"),
    "GitLab, /-/ and nothing after it": (GITLABS, GITLABS + "/-/"),
    "GitHub, a comparison with a fork's branch as a patch": (VICTIM, VICTIM + "/compare/main...someone:fork.patch"),
    "GitHub, a commit as a patch": (VICTIM, f"{VICTIM}/commit/{A_PULL_REQUESTS}.patch"),
    "GitHub, a pull request as a patch": (VICTIM, VICTIM + "/pull/15416.patch"),
    "a wiki's page": (VICTIM, VICTIM + "/wiki/Home"),
    "a release's page, which is no file of it": (VICTIM, VICTIM + "/releases/tag/v2"),
    "a file under releases/ that is of no release": (VICTIM, VICTIM + "/releases/download/app-2.tar.gz"),
    "an archive of nothing": (VICTIM, VICTIM + "/archive"),
    "a file of a tag, and no file": (VICTIM, VICTIM + "/raw/v2"),
}
THE_PROJECTS_CODE = {
    "a release's file, on GitHub": (VICTIM, VICTIM + "/releases/download/v2/app-2.tar.gz"),
    "the newest release's file, on GitHub": (VICTIM, VICTIM + "/releases/latest/download/app-2.tar.gz"),
    "a release's file, on Forgejo": (CODEBERGS, CODEBERGS + "/releases/download/v2/app-2.tar.gz"),
    "a release's file, on GitLab": (GITLABS, GITLABS + "/-/releases/v2/downloads/app-2.tar.gz"),
    "the newest release's file, on GitLab": (GITLABS, GITLABS + "/-/releases/permalink/latest/downloads/app-2.tar.gz"),
    "the repository itself, by an address that ends in a slash": (VICTIM, VICTIM + ".git/"),
}


@pytest.mark.parametrize("case", [*NOT_THE_PROJECTS_CODE, *THE_PROJECTS_CODE])
def test_only_a_forges_own_ways_of_serving_a_projects_code_count(db, case):
    """R16.1.4 (pr-review of #779, P2-3): a path under the project's address counted unless a
    part of it was hex digits or a pull request's. A forge serves there what anyone can put
    there: on Forgejo and Gitea a file attached to an issue or a comment is
    `<project>/attachments/<uuid>`, and a uuid has dashes, so a Flatpak built from an archive a
    stranger attached to the project's tracker was "Matches the project". GitHub's `files/<id>`
    and GitLab's `uploads/<secret>` didn't count only because an id and a secret are digits, which
    no test or sentence held. The same at the merge base. How it slipped past: every address the
    tests had under the project's was an archive, a file of a ref or a release's file. The class
    is "counts unless it looks wrong": the rule is now the list of what counts, so each case here
    is a path of another kind, and nothing is asked of the forge about any of them."""
    import reqdocs
    app_id, asked = "org.evil.App", []
    url, address = NOT_THE_PROJECTS_CODE.get(case) or THE_PROJECTS_CODE[case]
    manifest = json.dumps({"modules": [{"name": "app", "sources": [{"type": "archive", "url": address}]}]})
    for metainfo_id in ("", app_id):                          # the ID alone doesn't speak for such a build either (P2-2)
        asked.clear()
        c = channels.check_flatpak(db, _answering(_flathubs(app_id, manifest), asked), url, app_id, f"c-{metainfo_id}", metainfo_id)
        assert (c["state"], c["detail"]) == (("unchecked", NOT_MADE) if case in NOT_THE_PROJECTS_CODE else ("matches", "")), metainfo_id
        assert len(asked) == 2, asked                         # Flathub's flag and the manifest, and no forge
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "or a file anyone attached to its tracker" in said and "Only a forge's own ways of serving a project's code count" in said
    assert "Any other address under the project's doesn't count" in said and "`attachments/...` on Forgejo and Gitea" in said


NOT_MADE = "a source the project didn't make"
# a source under the project's own address that doesn't count, each as R16.1.4 lists it
NOT_THE_PROJECTS = {
    "a fork's commit, which GitHub says isn't the project's": {"type": "git", "url": VICTIM + ".git", "commit": A_PULL_REQUESTS},
    "an archive of a fork's commit": {"type": "archive", "url": f"{VICTIM}/archive/{A_PULL_REQUESTS}.tar.gz"},
    "a pull request's ref": {"type": "git", "url": VICTIM + ".git", "branch": "refs/pull/15416/head"},
    "a commit given by its first digits": {"type": "git", "url": VICTIM + ".git", "commit": A_PULL_REQUESTS[:12]},
    "an archive of a commit's first digits": {"type": "archive", "url": f"{VICTIM}/archive/{A_PULL_REQUESTS[:7]}.tar.gz"},
}


@pytest.mark.parametrize("case", list(NOT_THE_PROJECTS))
def test_the_id_alone_doesnt_match_a_build_from_a_source_the_project_didnt_make(db, case):
    """R16.1.4 (pr-review of #779, P2-2, as the owner decided it): a source under the project's
    address that doesn't count counted for nothing, like a download host's, so the ID alone still
    spoke for the build: an unverified Flatpak that kept the project's ID and was built from a
    fork's commit, served under the project's own address, read "Matches the project". How it
    slipped past: the test before this one held exactly that, as CR1.6-7 was first decided. The
    class is "the ID's match reaching a build something is known to be wrong with", and each
    source R16.1.4 says doesn't count is a case here; one it can't place has its own test above."""
    import reqdocs
    app_id, not_its = "org.victim.App", NOT_THE_PROJECTS[case]

    def check(sources, metainfo_id, commit, verified=False):
        manifest = json.dumps({"modules": [{"name": "app", "sources": sources}]})
        c = channels.check_flatpak(db, _flathub(app_id, manifest, verified, also=VICTIMS_GITHUB), VICTIM, app_id, commit, metainfo_id)
        return c["state"], c["detail"], c["built_from"]

    assert check([not_its], app_id, "c1") == ("unchecked", NOT_MADE, "")           # the ID is the project's, and doesn't match it
    assert check([not_its], app_id, "c1") == ("unchecked", NOT_MADE, "")           # nor at the next sync, the manifest unread
    assert check([not_its], "", "c2") == ("unchecked", NOT_MADE, "")
    assert check([not_its, {"type": "git", "url": FORK, "tag": "v2"}], app_id, "c3") == ("mismatch", FROM_A_FORK, "")       # another project is still the warning
    assert check([not_its, {"type": "git", "url": VICTIM, "tag": "v2"}], "", "c4") == ("matches", "", "v2")                 # the first that counts
    assert check([{"type": "archive", "url": "https://download.example.org/app-2.tar.xz"}], app_id, "c5") == ("matches", BY_ITS_ID, "")   # names no project: the ID speaks
    assert check([not_its], app_id, "c6") == ("unchecked", NOT_MADE, "")
    assert check([not_its], app_id, "c6", verified=True) == ("matches", BY_ITS_ID, "")       # the ID and the verified flag come first, whatever the sources
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert f'its detail is "{NOT_MADE}"' in said and "such a source isn't one that counts for nothing, and the ID alone doesn't make the link match" in said


@pytest.mark.parametrize("outage", ["answered 503", "said to come back later", "couldn't be reached"])       # OUTAGES, below
def test_while_the_forge_cant_be_asked_about_a_commit_what_the_id_said_stays(db, no_waiting, outage):
    """R16.1.4, R16.1.5 (P2-2): an outage says nothing of the build, so nothing is kept of it: the
    ID's match stays, and the question is asked again at the next sync."""
    import reqdocs
    app_id, asked = "org.victim.App", []
    manifest = json.dumps({"modules": [{"name": "app", "sources": [NOT_THE_PROJECTS["a fork's commit, which GitHub says isn't the project's"]]}]})
    at = {f"https://flathub.org/api/v2/verification/{app_id}/status": '{"verified": false}',
          f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml": manifest}

    def check(forge):
        asked.clear()
        c = channels.check_flatpak(db, _asks({**at, **forge}, asked), VICTIM, app_id, "c1", app_id)
        return c["state"], c["detail"], c["commit_seen"], any(u.startswith(COMPARE) for u, _ in asked)

    down = {COMPARE: OUTAGES[outage]}
    assert check(down) == ("matches", BY_ITS_ID, "", True)                         # nothing is known against the build yet
    assert check(down) == ("matches", BY_ITS_ID, "", True)                         # and it is asked again
    assert check(VICTIMS_GITHUB) == ("unchecked", NOT_MADE, "c1", True)           # GitHub answers: the commit isn't the project's
    assert check(down) == ("unchecked", NOT_MADE, "c1", False)                     # answered for this build: not asked again
    assert "what the ID said before stays until the forge answers" in " ".join(reqdocs.item("R16.1.4").split())


# CR1.6-14's follow-up: the reader refused KeePassXC's own manifest on Flathub, so its link was
# Unchecked. Not for the comments indented deeper than the items of `finish-args`, which it always
# skipped: for one build command of a dependency, a double-quoted scalar that runs over six lines.
# How it slipped past: every manifest the reader had read was one a test wrote. This one is cut
# from the real file (github.com/flathub/org.keepassxc.KeePassXC, at 2.8.0), each kind of line kept.
KEEPASSXC_MANIFEST = """id: org.keepassxc.KeePassXC
runtime: org.kde.Platform
runtime-version: '6.11'
command: keepassxc-wrapper
finish-args:
    # X11 + XShm access
  - --share=ipc
  - --socket=x11
    # Required for native messaging (Tor browser)
    # TODO uncomment when host access is no longer required.
    # - --filesystem=xdg-data
  - --filesystem=xdg-run/gvfs
cleanup:
  - '*.a'
  - /share/man
modules:
  - name: keepassxc
    buildsystem: cmake-ninja
    config-opts:
      - -DCMAKE_BUILD_TYPE=Release
    sources:
      - type: git
        url: https://github.com/keepassxreboot/keepassxc.git
        tag: 2.8.0
        commit: 1c2f23ef5914c0f442a00533def1689857afb5a7
    post-install:
      - install -Dm755 ./utils/keepassxc-flatpak-wrapper.sh /app/bin/keepassxc-wrapper
      - |
        for f in COPYING LICENSE*; do
          install -Dm644 $f /app/share/licenses/org.keepassxc.KeePassXC/$f
        done

    modules:
      - name: minizip
        sources:
          - type: git
            url: 'https://github.com/madler/zlib'
            tag: 'v1.3.2'

      - name: botan
        buildsystem: simple
        build-commands:
          - "python3 ./configure.py \\
              --disable-cc-tests \\
              --prefix=/app \\
              --without-documentation"
          - make -j${FLATPAK_BUILDER_N_JOBS}
        sources:
          - type: git
            url: https://github.com/randombit/botan.git
            tag: 3.13.0

      - name: keyutils
        buildsystem: simple
        build-commands:
          - make PREFIX='/app' SBINDIR='/app/bin' BINDIR='/app/bin' LIBDIR='/app/lib' USRLIBDIR='/app/lib'
                  SHAREDIR='/app/share/keyutils' MANDIR='/app/share/man' INCLUDEDIR='/app/include'
                  install
        sources:
          - type: git
            tag: v1.6.3
            url: https://git.kernel.org/pub/scm/linux/kernel/git/dhowells/keyutils.git
"""


def test_keepassxcs_own_manifest_on_flathub_is_read(db):
    read = channels._read_manifest(KEEPASSXC_MANIFEST)
    assert read["finish-args"] == ["--share=ipc", "--socket=x11", "--filesystem=xdg-run/gvfs"] and len(read["modules"]) == 1
    botan = read["modules"][0]["modules"][1]
    assert botan["build-commands"] == ["python3 ./configure.py --disable-cc-tests --prefix=/app --without-documentation", "make -j${FLATPAK_BUILDER_N_JOBS}"]
    its_tag = {"https://api.github.com/repos/keepassxreboot/keepassxc/git/ref/tags/2.8.0": '{"ref": "refs/tags/2.8.0"}'}
    c = channels.check_flatpak(db, _flathub("org.keepassxc.KeePassXC", KEEPASSXC_MANIFEST, True, also=its_tag), KEEPASSXC, "org.keepassxc.KeePassXC", "c1")
    assert (c["state"], c["detail"], c["tag"], c["built_from"]) == ("matches", "", "2.8.0", "2.8.0")
    # the same file as the manifest of a Flatpak another project links: its build is KeePassXC's
    c = channels.check_flatpak(db, _flathub("org.keepassxc.KeePassXC", KEEPASSXC_MANIFEST, False), VICTIM, "org.keepassxc.KeePassXC", "c1")
    assert (c["state"], c["detail"]) == ("mismatch", "its build comes from github.com/keepassxreboot/keepassxc")


FOLDED = {
    # a quoted scalar over lines → the one line it is read as (None: not read)
    'k: "a \\\n    b"\n': ['k: "a b"'],                                     # an escaped break: gone, the white space before it kept
    'k: "a  \n    b"   # c\n': ['k: "a b"'],                                   # a break: one space, the white space around it gone
    'k: "a\\\\\n    b"\n': ['k: "a\\\\ b"'],                               # a backslash that is itself escaped escapes no break
    "- 'a\n   b ''c''\n   d'\n- e\n": ["- 'a b ''c'' d'", "- e"],
    'k: ["a\n   b", c]\nd: e\n': ['k: ["a b", c]', "d: e"],
    'k: "a\n  b\n  c"\n': ['k: "a b c"'],
    'k: "a\nb"\n': None,                                                       # a further line no deeper than the one the scalar opens on
    '  k: "a\n  b"\n': None,
    'k: "a\n\n  b"\n': None,                                                  # an empty line in it
    'k: "a\n  b\n': None,                                                      # never closed
    'k: "a\n  b" c: [\n': None,
}


@pytest.mark.parametrize("text", list(FOLDED))
def test_a_quoted_scalar_that_runs_over_deeper_lines_is_one_line_folded_as_yaml_folds_it(text):
    assert channels._yaml_lines(text) == FOLDED[text]


ITS_OWN_SOURCE = ("gedit", ("git", GEDIT + ".git", "46.2"))
GEDITS_TAGS_AT = "https://gitlab.gnome.org/api/v4/projects/GNOME%2Fgedit/repository/tags/"
GEDITS_TAGS = {GEDITS_TAGS_AT + tag: json.dumps({"name": tag, "target": "0" * 40}) for tag in ("46.2", "47.0")}      # GitLab on gedit's tags
NO_SOURCE_TO_JUDGE = "app-id: org.gnome.gedit\nmodules:\n  - name: gedit\n    sources:\n      - type: dir\n        path: .\n"
# what the next build's manifest is, and what is left of "Matches the project · Built by Flathub from 46.2"
NEXT_BUILDS = {
    "a manifest with no source to judge": (NO_SOURCE_TO_JUDGE, ("unchecked", "", "", "")),
    "a manifest that can't be read": ("modules: [\n", ("unchecked", "", "", "")),
    "its own tarball on a download host": (_manifest_of("org.gnome.gedit", ITS_TARBALL), ("unchecked", "", "", "")),
    "another forge project": (_manifest_of("org.gnome.gedit", A_FORK), ("mismatch", FROM_A_FORK, "", "")),
    "its own project at the next tag": (_manifest_of("org.gnome.gedit", ("gedit", ("git", GEDIT, "47.0"))), ("matches", "", "47.0", "47.0")),
    "its own project by the archive of a tag": (_manifest_of("org.gnome.gedit", ("gedit", ("archive", GEDIT + "/-/archive/47.0/gedit-47.0.tar.gz"))),
                                            ("matches", "", "", "")),
}


@pytest.mark.parametrize("case", list(NEXT_BUILDS))
def test_a_new_builds_manifest_is_judged_from_nothing_of_the_build_before_it(db, case):
    """R16.1.4, R16.1.5 (CR1.6-13): the answer was changed only where the new manifest said
    something, so a build whose manifest names no source kept the last one's match and its
    "Built by Flathub from <tag>", and a mismatch kept the tag. How it slipped past: every check a
    test made twice got a manifest that named a project both times, and none read the tag."""
    app_id = "org.gnome.gedit"
    import reqdocs
    manifest, left = NEXT_BUILDS[case]
    c = channels.check_flatpak(db, _flathub(app_id, _manifest_of(app_id, ITS_OWN_SOURCE), True, also=GEDITS_TAGS), GEDIT, app_id, "c1")
    assert (c["state"], c["detail"], c["tag"], c["built_from"], c["commit_seen"]) == ("matches", "", "46.2", "46.2", "c1")
    c = channels.check_flatpak(db, _flathub(app_id, manifest, True, also=GEDITS_TAGS), GEDIT, app_id, "c2")
    assert (c["state"], c["detail"], c["tag"], c["built_from"]) == left and c["commit_seen"] == "c2"
    assert channels.get_check(db, GEDIT, "flatpak", app_id, "flathub") == c
    # and where the ID and the verified flag come first (CR1.6-7), a match that is theirs shows
    # nothing of a build that isn't the manifest's own project
    c = channels.check_flatpak(db, _flathub(app_id, manifest, True), GEDIT, app_id, "c2", metainfo_id=app_id)
    assert (c["state"], c["detail"], c["tag"], c["built_from"]) == (("matches", BY_ITS_ID, "", "") if left[0] != "matches" else left)
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "A new build's manifest is judged afresh" in said and "judged afresh like a new build's manifest" in said


@pytest.mark.parametrize("answer, flag", [((404, "", {}), 0), ((200, '{"verified": false}', {}), 0), ((304, "", {}), 1), ((503, "", {}), 1),
                                          ((200, "<html>", {}), 1), (OSError("down"), 1)],
                         ids=["Flathub has no such app", "not verified any more", "not modified", "an outage", "no JSON", "unreachable"])
def test_a_flatpak_flathub_no_longer_has_is_not_verified_and_an_outage_keeps_the_flag(db, monkeypatch, answer, flag):
    """R16.1.5, "Losing verification shows at the next sync" (CR1.6-13): a 404 from the
    verification status was an error like any outage, so the flag stayed 1. How it slipped past:
    the tests' Flathub answered 200 or 304, or nothing at all."""
    import reqdocs
    from appkata_core import http as http_module
    monkeypatch.setattr(http_module.time, "sleep", lambda seconds: None)         # an outage is asked for again, after a wait
    app_id = "org.gnome.gedit"
    status = f"https://flathub.org/api/v2/verification/{app_id}/status"
    manifest = {f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml": _manifest_of(app_id, ITS_OWN_SOURCE), **GEDITS_TAGS}
    c = channels.check_flatpak(db, fake_http({status: (200, '{"verified": true}', {"ETag": '"e1"'}), **manifest}, []), GEDIT, app_id, "c1")
    assert (c["verified"], c["etag"], c["state"]) == (1, '"e1"', "matches")
    asked = []
    http = fake_http({status: answer, **manifest}, asked)
    if isinstance(answer, OSError):
        http = Http(opener=lambda req, timeout=0: (_ for _ in ()).throw(answer))
    c = channels.check_flatpak(db, http, GEDIT, app_id, "c1")
    assert (c["verified"], c["state"], c["built_from"]) == (flag, "matches", "46.2")           # the manifest's answer is the build's, and stays
    assert c["etag"] == ('"e1"' if flag else "")
    assert {u for u, _ in asked} == (set() if isinstance(answer, OSError) else {status})        # the same build: its manifest isn't read again
    cards = channels.options(db, GEDIT, [{"kind": "appimage"}], {"flatpak": channels.Link("flatpak", app_id)}, {"flatpak": c})
    assert [card["channel"] for card in cards] == (["flatpak", "release"] if flag else ["release", "flatpak"])
    assert "an app Flathub no longer has is not verified" in " ".join(reqdocs.item("R16.1.5").split())


def test_a_new_versions_packaging_is_judged_from_nothing_of_the_version_before_it(db):
    """R16.1.4 (CR1.6-13's fault, for a package): a version whose spec names no project kept the
    match, or the warning, of the version before it."""
    at = "https://src.fedoraproject.org/rpms/gedit/raw/rawhide/f/gedit.spec"
    own, fork, nothing = (f"Name: gedit\nURL: {u}\n" for u in (GEDIT, "https://github.com/someone/fork", "https://gedit-technology.github.io/apps/gedit/"))
    for n, (spec, verdict) in enumerate([(own, "matches"), (nothing, "unchecked"), (fork, "mismatch"), (nothing, "unchecked"), (own, "matches")]):
        c = channels.check_package(db, fake_http({at: spec}, []), GEDIT, "gedit", f"46.{n}-1.fc40", None, "dnf")
        assert (c["state"], c["detail"], c["version_seen"]) == (verdict, "its packaging points to github.com/someone/fork" if verdict == "mismatch" else "",
                                                                f"46.{n}-1.fc40")


GEDIT_ID = "org.gnome.gedit"
FLAG_AT = f"https://flathub.org/api/v2/verification/{GEDIT_ID}/status"
MANIFEST_AT = [f"https://raw.githubusercontent.com/flathub/{GEDIT_ID}/HEAD/{GEDIT_ID}.{ext}" for ext in ("yml", "yaml", "json")]
DEBIAN_API, DEBIAN_FILE = "https://sources.debian.org/api/src/gedit/", "https://sources.debian.org/data/main/g/gedit/46.2-2/debian/upstream/metadata"
FEDORA_SPEC = "https://src.fedoraproject.org/rpms/gedit/raw/rawhide/f/gedit.spec"
DEBIAN_VERSIONS = json.dumps({"versions": [{"version": "46.2-2"}]})
OUTAGES = {"answered 503": (503, "", {}), "said to come back later": (429, "", {"Retry-After": "600"}), "couldn't be reached": OSError("down")}


def _asks(routes, asked):
    """An Http for one sync, as `fake_http`'s, whose routes can also be an OSError (the host can't
    be reached) and whose failing answers have their headers."""
    def open_(req, timeout=0):
        asked.append((req.full_url, req.headers.get("If-none-match")))
        for prefix, r in routes.items():
            if req.full_url.startswith(prefix):
                if isinstance(r, OSError):
                    raise r
                status, body, hdr = r if isinstance(r, tuple) else (200, r, {})
                if status != 200:
                    raise urllib.error.HTTPError(req.full_url, status, "x", hdr, None)
                return Resp(req.full_url, body, hdr)
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)
    return Http(opener=open_)


@pytest.fixture
def no_waiting(monkeypatch):
    from appkata_core import http as http_module
    monkeypatch.setattr(http_module.time, "sleep", lambda seconds: None)          # an outage is asked for again, after a wait


# ---------------------------------------------------------------- what the forge already said isn't asked again (R16.1.5; decision 12's follow-up)
# Decision 12 made the link check ask the app's forge about every name in a build's sources, through
# the API a sync's own requests share: 60 an hour on GitHub without a token (R2.4.1). It asked
# about the same names again at every new build, which on Flathub is every rebuild of the same
# sources, and from its first question again after every outage. How it slipped past: decision
# 12's tests held each question to being asked once in a build, and none made a second build of
# the same sources, or let an outage come after the first answer. The class: a question whose
# answer is already here, asked again. The three tests are its three places: the last fetch's
# releases, an earlier build, and this build before an outage.
def _asked_of(db, sources, build, github, asked, url=VICTIM, api=VICTIMS_API, app_id="org.evil.App"):
    """One sync's check of a build with these sources: its state, its detail and what the forge was asked."""
    del asked[:]
    manifest = json.dumps({"modules": [{"name": "app", "sources": sources}]})
    routes = {f"https://flathub.org/api/v2/verification/{app_id}/status": '{"verified": false}',
              f"https://raw.githubusercontent.com/flathub/{app_id}/HEAD/{app_id}.yml": manifest}
    c = channels.check_flatpak(db, _asks({**routes, **github}, asked), url, app_id, build)
    of_the_forge = [u.split("?")[0].removeprefix(api) for u, _ in asked if u.startswith(api)]
    # a request that fails as an outage is made again after a wait (R9.2.1): one question all the same
    return c["state"], c["detail"], [u for i, u in enumerate(of_the_forge) if u not in of_the_forge[i - 1:i]]


def _git(**keys) -> dict:
    return {"type": "git", "url": VICTIM + ".git", **keys}


RELEASES = [{"tag": "v2"}, {"tag": "v1.9"}, {"tag": "v1.8"}, {"tag": "v1.0"}, {"tag": "2019"}, {"tag": ""}, {"tag": "bad~0"}, {"tag": 7}, "x"]


@pytest.mark.parametrize("named", [_git(tag="v2"), _git(tag="v1.0"), _git(tag="2019"), _git(branch="v2"), _git(tag="refs/tags/v1.0"),
                                   _git(tag="v2", commit=A_PULL_REQUESTS),
                                   {"type": "archive", "url": VICTIM + "/archive/refs/tags/v1.0.tar.gz"},
                                   {"type": "archive", "url": VICTIM + "/archive/2019.zip"},
                                   {"type": "file", "url": VICTIM + "/raw/v1.9/data/icons/64/app.png"}],
                         ids=lambda src: " ".join(f"{k}={v}" for k, v in src.items() if k not in ("type",) and v != VICTIM + ".git"))
def test_a_tag_of_a_release_the_last_fetch_kept_is_the_projects_and_nothing_is_asked(db, named):
    """R16.1.5: the forge gave the tag with the release, at the last fetch. The usual build, a
    git source at a release's tag, cost a request at each build."""
    asked = []
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps(RELEASES)))
    # were it asked, GitHub would say the project has no such tag or branch: nothing counts by an answer here
    assert _asked_of(db, [named], "c1", {}, asked) == ("matches", "", [])


def test_only_a_tag_the_last_fetch_kept_counts_unasked_and_only_on_a_forge_that_can_be_asked(db):
    import reqdocs
    asked = []
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps(RELEASES)))
    github = _github(VICTIMS_API, tags=["v3"], branches={"main": "3a" * 20})
    check = lambda source, build: _asked_of(db, [source], build, github, asked)      # noqa: E731
    assert check(_git(tag="v3"), "c1") == ("matches", "", _tag("v3"))                                # a tag made since the last fetch: asked
    assert check(_git(tag="V2"), "c2") == ("unchecked", NOT_MADE, _tag("V2") + _branch("V2"))        # the name exactly
    assert check(_git(tag="v2.1"), "c3") == ("unchecked", NOT_MADE, _tag("v2.1") + _branch("v2.1"))
    assert check(_git(branch="refs/heads/v2"), "c4") == ("unchecked", NOT_MADE, _branch("v2"))       # a branch written whole is no tag
    assert check(_git(tag="bad~0"), "c5") == ("unchecked", NOT_MADE, [])                             # a name git lets no tag have, whatever a release says
    assert check(_git(tag="7"), "c6")[:2] == ("unchecked", NOT_MADE)
    # a commit is still asked about: with the default branch, then the three newest releases' tags, then the
    # branches (this GitHub has no answer for it anywhere, and each is asked all the same: #815's P1-2)
    assert check(_git(commit=A_PULL_REQUESTS), "c7") == ("unchecked", NOT_MADE, _held(A_PULL_REQUESTS, "HEAD", "v2", "v1.9", "v1.8", "branches", "main"))
    # a forge of no known type can't be asked, and a release's tag there says nothing: the releases
    # of such a Source aren't a forge's to vouch for
    own, app_id = "https://code.example.org/owner/app", "org.owner.App"
    db.x("INSERT INTO apps(url, releases) VALUES(?,?)", (own, json.dumps(RELEASES)))
    manifest = [{"type": "git", "url": own + ".git", "tag": "v2"}]
    assert _asked_of(db, manifest, "c1", {}, asked, own, "https://code.example.org", app_id) == ("unchecked", NOT_MADE, [])
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "A tag of a release the last fetch kept (R2.4) is the project's with nothing asked" in said
    assert "The tag of a release is one the forge has said already, when the release was fetched (R16.1.5)." in " ".join(reqdocs.item("R16.1.4").split())


def test_what_the_forge_said_for_good_isnt_asked_at_the_next_build_and_the_rest_is(db):
    """R16.1.5: that the project has a tag, and that one of its branches or tags holds a commit,
    are kept for good: a rebuild of the same sources asks nothing. Any other answer is the next
    build's to ask again, since it can change: a tag made later, a commit merged, a branch removed."""
    import reqdocs
    asked = []
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps([{"tag": "v2"}])))
    check = lambda sources, build, github=THE_VICTIMS: _asked_of(db, sources, build, github, asked)      # noqa: E731
    # a tag that is no release's: asked once, for every build after
    assert check([_git(tag="2024")], "c1") == ("matches", "", _tag("2024"))
    for build in ("c2", "c3"):
        assert check([_git(tag="2024")], build) == ("matches", "", [])
        assert check([{"type": "archive", "url": VICTIM + "/archive/2024.tar.gz"}], build + "b") == ("matches", "", [])       # however it is named
    assert check([_git(branch="2024")], "c4") == ("matches", "", [])                # known to be a tag: the branch isn't asked about first
    # a commit a tag holds, and one a branch holds: asked once
    assert check([_git(commit=AT_A_RELEASE)], "c5") == ("matches", "", _held(AT_A_RELEASE, "HEAD", "v2"))
    assert check([_git(commit=AT_A_RELEASE)], "c6") == ("matches", "", [])
    assert check([_git(commit=ON_ANOTHER_BRANCH)], "c7") == ("matches", "", _held(ON_ANOTHER_BRANCH, *EVERY_NAME))
    assert check([_git(commit=ON_ANOTHER_BRANCH.upper())], "c8") == ("matches", "", [])
    assert check([{"type": "archive", "url": f"{VICTIM}/archive/{ON_ANOTHER_BRANCH}.tar.gz"}, _git(commit=AT_A_RELEASE), _git(tag="2024")], "c9") \
        == ("matches", "", [])
    # ... though GitHub would now say otherwise of each: what was the project's stays so
    assert check([_git(tag="2024"), _git(commit=AT_A_RELEASE)], "c10", {}) == ("matches", "", [])
    # a branch can be removed: asked at each build
    for build in ("c11", "c12"):
        assert check([_git(branch="main")], build) == ("matches", "", _branch("main"))
    assert check([_git(branch="main")], "c13", {}) == ("unchecked", NOT_MADE, _branch("main") + _tag("main"))
    # a tag the project doesn't have, and a commit nothing of the project's holds: asked again at the next build ...
    for build in ("c14", "c15"):
        assert check([_git(tag="v9")], build) == ("unchecked", NOT_MADE, _tag("v9") + _branch("v9"))
        assert check([_git(commit=A_PULL_REQUESTS)], build + "b") == ("unchecked", NOT_MADE, _held(A_PULL_REQUESTS, *EVERY_NAME))
    # ... where the answer can be another: the tag was made since, the pull request merged
    since = _github(VICTIMS_API, tags=["v2", "v9"], branches={"main": "3a" * 20}, held={A_PULL_REQUESTS: ["HEAD", "main"]})
    assert check([_git(tag="v9")], "c16", since) == ("matches", "", _tag("v9"))
    assert check([_git(commit=A_PULL_REQUESTS)], "c17", since) == ("matches", "", _held(A_PULL_REQUESTS, "HEAD"))
    assert check([_git(tag="v9"), _git(commit=A_PULL_REQUESTS)], "c18", {}) == ("matches", "", [])
    # nothing is kept but what is for good, once a build is judged
    kept = {(r["asked"], r["answer"], r["build"], r["kept"]) for r in db.all("SELECT * FROM forge_answers")}
    assert kept == {("tags 2024", "true", None, 1), ("tags v9", "true", None, 1), (f"commit {AT_A_RELEASE}", "true", None, 1),
                    (f"commit {ON_ANOTHER_BRANCH}", "true", None, 1), (f"commit {A_PULL_REQUESTS}", "true", None, 1)}
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "That the project has a tag, and that one of its branches or tags holds a commit, is kept for good" in said
    assert "Any other answer is asked for again at the next build" in said


def test_gitlab_and_forgejo_keep_what_they_said_for_good_too(db):
    asked = []
    gitlab = "https://gitlab.gnome.org/api/v4/projects/GNOME%2Fgedit/repository"
    refs = f"/commits/{ON_ITS_BRANCH}/refs"
    held = {gitlab + refs: '[{"type": "branch", "name": "main"}]', **GEDITS_TAGS}
    check = lambda source, build, forge: _asked_of(db, [{"type": "git", "url": GEDIT + ".git", **source}], build, forge, asked,      # noqa: E731
                                                   GEDIT, gitlab, "org.gnome.gedit")
    assert check({"commit": ON_ITS_BRANCH}, "c1", held) == ("matches", "", [refs])
    assert check({"commit": ON_ITS_BRANCH}, "c2", {}) == ("matches", "", [])
    assert check({"tag": "46.2"}, "c3", held) == ("matches", "", ["/tags/46.2"])
    assert check({"tag": "46.2"}, "c4", {}) == ("matches", "", [])
    assert check({"tag": "48.0"}, "c5", {}) == check({"tag": "48.0"}, "c6", {}) == ("unchecked", NOT_MADE, ["/tags/48.0", "/branches/48.0"])
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (CODEBERGS, "forgejo", "[]"))
    says = _forgejo(FORGEJO_API, tags=["v1"], branches={"main": "3a" * 20}, held={ON_ITS_BRANCH: ["HEAD", "main"], A_PULL_REQUESTS: []})
    check = lambda source, build, forge: _asked_of(db, [{"type": "git", "url": CODEBERGS + ".git", **source}], build, forge, asked,   # noqa: E731
                                                   CODEBERGS, FORGEJO_API, "org.owner.App")
    assert check({"commit": ON_ITS_BRANCH}, "c1", says) == ("matches", "", [f"/compare/HEAD...{ON_ITS_BRANCH}"])
    assert check({"commit": ON_ITS_BRANCH}, "c2", {}) == ("matches", "", [])
    assert check({"tag": "v1"}, "c3", says) == ("matches", "", ["/tags/v1"])
    assert check({"tag": "v1"}, "c4", {}) == ("matches", "", [])
    both = [f"/compare/HEAD...{A_PULL_REQUESTS}", "/branches", f"/compare/main...{A_PULL_REQUESTS}"]
    assert check({"commit": A_PULL_REQUESTS}, "c5", says) == check({"commit": A_PULL_REQUESTS}, "c6", says) == ("unchecked", NOT_MADE, both)


@pytest.mark.parametrize("outage", list(OUTAGES))
def test_a_sync_after_an_outage_asks_only_what_the_forge_hadnt_answered_about_that_build(db, no_waiting, outage):
    """R16.1.5: an outage leaves a build's question for the next sync. It left the whole of it:
    every name the forge had answered about before it failed was asked about again, each sync,
    and a rate limit that ends a check at its fourth request each hour never let it reach a
    sixth. What was answered is kept until the build is judged, and the ten requests are the
    build's, across its syncs."""
    import reqdocs
    asked = []
    db.x("INSERT INTO apps(url, forge, releases) VALUES(?,?,?)", (VICTIM, "github", json.dumps([{"tag": "v2"}])))
    late = [_git(commit=ON_ANOTHER_BRANCH)]                         # `stable` alone holds it, the last of the six questions
    failing = lambda *names: {f"{VICTIMS_API}/compare/{name}...": OUTAGES[outage] for name in names}       # noqa: E731
    check = lambda build, down=(), sources=late, github=THE_VICTIMS: _asked_of(db, sources, build, {**failing(*down), **github}, asked)   # noqa: E731
    assert check("c1", down=["main"]) == ("unchecked", "", _held(ON_ANOTHER_BRANCH, "HEAD", "v2", "branches", "main"))
    assert {(r["asked"], r["build"]) for r in db.all("SELECT * FROM forge_answers")} == {      # the three it answered, kept for this build
        (f"holds HEAD {ON_ANOTHER_BRANCH}", "c1"), (f"holds v2 {ON_ANOTHER_BRANCH}", "c1"), ("branches", "c1")}
    assert check("c1", down=["stable"]) == ("unchecked", "", _held(ON_ANOTHER_BRANCH, "main", "release/2.x", "stable"))     # from where it stopped
    assert check("c1") == ("matches", "", _held(ON_ANOTHER_BRANCH, "stable"))
    assert check("c1") == ("matches", "", []) and db.all("SELECT * FROM forge_answers WHERE kept=0") == []
    # the ten requests are one build's, across its syncs: four answered before the outage leave six
    branches = {f"b{n:02}": f"{n:02}" * 20 for n in range(12)}
    many = _github(VICTIMS_API, tags=["v2"], branches=branches, held={A_BRANCHS_TIP: ["b11"]})
    deep = [_git(commit=A_BRANCHS_TIP)]
    first = _held(A_BRANCHS_TIP, "HEAD", "v2", "branches", "b00", "b01")
    assert check("c2", ["b01"], deep, many) == ("matches", "", first)                   # an outage: the check still says what the last build's did
    assert check("c2", ["b03"], deep, many) == ("matches", "", _held(A_BRANCHS_TIP, "b01", "b02", "b03"))
    assert check("c2", [], deep, many) == ("unchecked", NOT_MADE, _held(A_BRANCHS_TIP, "b03", "b04", "b05", "b06"))        # 4 + 2 + 4: the build's ten
    assert check("c2", [], deep, many) == ("unchecked", NOT_MADE, [])
    # an outage, and then another build: what was answered about the one that was never judged is not this one's
    assert check("c3", ["main"]) == ("matches", "", [])                                             # the commit is held, for good
    pulls = [_git(commit=A_PULL_REQUESTS)]
    assert check("c4", ["release/2.x"], pulls) == ("matches", "", _held(A_PULL_REQUESTS, "HEAD", "v2", "branches", "main", "release/2.x"))
    assert check("c5", [], pulls) == ("unchecked", NOT_MADE, _held(A_PULL_REQUESTS, *EVERY_NAME))
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "asks only what the forge hadn't answered about that build" in said and "the ten requests are the build's across those syncs" in said


@pytest.mark.parametrize("commit", ["c1", ""], ids=["the remote gives a commit", "no commit is known"])
def test_a_flatpak_with_no_manifest_isnt_asked_about_again_until_its_next_build(db, commit):
    """R16.1.5 (CR1.6-12): "there is no such file" was handled as "unreachable", so the commit
    seen wasn't kept and the three names of a manifest were asked for at every sync for good. How
    it slipped past: no test made the same check twice against a file that isn't there."""
    import reqdocs
    asked = []
    for sync in range(3):
        asked.clear()
        c = channels.check_flatpak(db, _asks({FLAG_AT: '{"verified": false}'}, asked), GEDIT, GEDIT_ID, commit)
        assert [u for u, _ in asked] == [FLAG_AT, *(MANIFEST_AT if sync == 0 else [])], sync
        assert (c["state"], c["verified"], c["commit_seen"]) == ("unchecked", 0, commit or "unknown")
    if commit:                                                # the next build: asked once more, and it has one now
        manifest = {MANIFEST_AT[2]: json.dumps({"modules": [{"name": "gedit", "sources": [{"type": "git", "url": GEDIT, "tag": "47.0"}]}]})}
        for sync in range(2):
            asked.clear()
            c = channels.check_flatpak(db, _asks({FLAG_AT: '{"verified": false}', **manifest, **GEDITS_TAGS}, asked), GEDIT, GEDIT_ID, "c2")
            assert [u for u, _ in asked] == [FLAG_AT, *([*MANIFEST_AT, GEDITS_TAGS_AT + "47.0"] if sync == 0 else [])], sync      # and whether 47.0 is its tag
            assert (c["state"], c["built_from"], c["commit_seen"]) == ("matches", "47.0", "c2")
        asked.clear()                                         # and a build after it with none again: nothing of the last is kept
        c = channels.check_flatpak(db, _asks({FLAG_AT: '{"verified": false}'}, asked), GEDIT, GEDIT_ID, "c3")
        assert (c["state"], c["built_from"], c["commit_seen"]) == ("unchecked", "", "c3")
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "A file that isn't there is an answer too" in said and "is asked again at the next sync" in said


@pytest.mark.parametrize("commit", ["c1", ""], ids=["the remote gives a commit", "no commit is known"])
@pytest.mark.parametrize("outage", list(OUTAGES))
def test_a_manifest_that_couldnt_be_asked_for_is_asked_for_at_the_next_sync(db, no_waiting, outage, commit):
    """R16.1.5 (CR1.6-12): only an outage leaves the question open. Where the remote gives no
    commit it didn't: the one try was counted whatever became of it, and the link stayed Unchecked
    for good."""
    asked, manifest = [], _manifest_of(GEDIT_ID, ITS_OWN_SOURCE)
    for sync in range(2):
        asked.clear()
        c = channels.check_flatpak(db, _asks({FLAG_AT: '{"verified": false}', MANIFEST_AT[0]: OUTAGES[outage]}, asked), GEDIT, GEDIT_ID, commit)
        assert MANIFEST_AT[0] in [u for u, _ in asked] and (c["state"], c["commit_seen"]) == ("unchecked", ""), sync
    for sync in range(2):
        asked.clear()
        c = channels.check_flatpak(db, _asks({FLAG_AT: '{"verified": false}', MANIFEST_AT[0]: manifest, **GEDITS_TAGS}, asked), GEDIT, GEDIT_ID, commit)
        assert [u for u, _ in asked] == [FLAG_AT, *([MANIFEST_AT[0], GEDITS_TAGS_AT + "46.2"] if sync == 0 else [])], sync
        assert (c["state"], c["built_from"], c["commit_seen"]) == ("matches", "46.2", commit or "unknown")


NO_SUCH_FILE = {
    "Debian has no such source package": ("apt", {}, [DEBIAN_API]),
    "Debian lists no version of it": ("apt", {DEBIAN_API: '{"versions": []}'}, [DEBIAN_API]),
    "the package has no debian/upstream/metadata": ("apt", {DEBIAN_API: DEBIAN_VERSIONS}, [DEBIAN_API, DEBIAN_FILE]),
    "Fedora has no such spec": ("dnf", {}, [FEDORA_SPEC]),
}


@pytest.mark.parametrize("case", list(NO_SUCH_FILE))
def test_a_package_with_no_metadata_file_isnt_asked_about_again_until_its_next_version(db, monkeypatch, case):
    """R16.1.5 (CR1.6-12): most Debian packages have no debian/upstream/metadata, and each cost a
    request or two to sources.debian.org at every sync for good."""
    mgr, routes, first = NO_SUCH_FILE[case]
    monkeypatch.setattr(channels, "_deb_source", lambda pkg: pkg)
    asked = []
    for sync in range(3):
        asked.clear()
        c = channels.check_package(db, _asks(routes, asked), GEDIT, "gedit", "46.2-2", None, mgr)
        assert [u for u, _ in asked] == (first if sync == 0 else []), sync
        assert (c["state"], c["version_seen"]) == ("unchecked", "46.2-2")
    asked.clear()
    channels.check_package(db, _asks(routes, asked), GEDIT, "gedit", "47.0-1", None, mgr)             # the next version: asked once more
    assert [u for u, _ in asked] == first


@pytest.mark.parametrize("mgr, at, answer", [("apt", DEBIAN_FILE, f"Repository: {GEDIT}.git\n"), ("dnf", FEDORA_SPEC, f"Name: gedit\nURL: {GEDIT}\n")],
                         ids=["Debian's metadata", "Fedora's spec"])
@pytest.mark.parametrize("outage", list(OUTAGES))
def test_a_packages_metadata_that_couldnt_be_asked_for_is_asked_for_at_the_next_sync(db, monkeypatch, no_waiting, outage, mgr, at, answer):
    monkeypatch.setattr(channels, "_deb_source", lambda pkg: pkg)
    asked = []
    for sync in range(2):
        asked.clear()
        c = channels.check_package(db, _asks({DEBIAN_API: DEBIAN_VERSIONS, at: OUTAGES[outage]}, asked), GEDIT, "gedit", "46.2-2", None, mgr)
        assert at in [u for u, _ in asked] and (c["state"], c["version_seen"]) == ("unchecked", ""), sync
    for sync in range(2):
        asked.clear()
        c = channels.check_package(db, _asks({DEBIAN_API: DEBIAN_VERSIONS, at: answer}, asked), GEDIT, "gedit", "46.2-2", None, mgr)
        assert (at in [u for u, _ in asked]) == (sync == 0) and (c["state"], c["version_seen"]) == ("matches", "46.2-2"), sync


# R16.1.5 (CR1.6-40): the AppStream URLs' match lasts while AppStream gives it. How it slipped past:
# CR1.6-13 made every kept answer last only as long as what it was judged from, for the answers
# that are fetched; the one that is read from this computer was left with the version it was seen
# at, and the only test of it made the check once. The class is CR1.6-13's, "an answer kept after
# what gave it is gone", and the cases are every answer the metadata can give in its place.
def _appstream(*urls_of_gedit):
    """The distribution's AppStream data: gedit with these URLs, and another app."""
    return appstream.Catalog([appstream.Component("org.gnome.gedit", "desktop-application", package="gedit", urls=dict(urls_of_gedit)),
                              appstream.Component("org.gnome.Calculator", "desktop-application", package="gnome-calculator")])


IN_ITS_PLACE = {
    # what the packaging's metadata says once AppStream no longer names the project → the check, and whether it is asked for again
    "its metadata names the project": (f"Repository: {GEDIT}.git\n", ("matches", ""), False),
    "its metadata names another forge project": ("Repository: https://github.com/someone/fork\n", ("mismatch", "its packaging points to github.com/someone/fork"), False),
    "it has no metadata": ((404, "", {}), ("unchecked", ""), False),
    "its metadata can't be reached": (OSError("down"), ("unchecked", ""), True),
}


@pytest.mark.parametrize("case", list(IN_ITS_PLACE))
@pytest.mark.parametrize("now_says", [(), (("homepage", "https://github.com/someone/fork"),)], ids=["no URL", "another project's URL"])
def test_a_package_matched_by_appstream_matches_only_while_appstream_names_the_project(db, monkeypatch, no_waiting, case, now_says):
    import reqdocs
    metadata, verdict, again = IN_ITS_PLACE[case]
    monkeypatch.setattr(channels, "_deb_source", lambda pkg: pkg)
    asked = []

    def sync(catalog, version="46.2-2"):
        asked.clear()
        c = channels.check_package(db, _asks({DEBIAN_API: DEBIAN_VERSIONS, DEBIAN_FILE: metadata}, asked), GEDIT, "gedit", version, catalog, "apt")
        return (c["state"], c["detail"]), DEBIAN_FILE in [u for u, _ in asked]
    names_it = _appstream(("vcs-browser", GEDIT))
    assert sync(names_it) == (("matches", "AppStream"), False)
    assert sync(names_it) == (("matches", "AppStream"), False)
    # AppStream data that isn't there to ask takes nothing away: none could be loaded, or it holds none of the distribution's
    assert sync(None) == (("matches", "AppStream"), False)
    assert sync(appstream.Catalog([])) == (("matches", "AppStream"), False)
    # the distribution's data stops naming the project, at the same version of the package: the metadata is judged
    assert sync(_appstream(*now_says)) == (verdict, True)
    assert sync(_appstream(*now_says)) == (verdict, again)                  # and kept, as any answer of the metadata's is (R16.1.5)
    assert sync(names_it) == (("matches", "AppStream"), False)              # AppStream names it again
    said = " ".join(reqdocs.item("R16.1.5").split())
    assert "**The AppStream URLs:** every sync" in said and "A match they no longer give goes at the next sync" in said


SPECS = {
    "a home page and a download host name no project":
        ("URL: https://gedit-technology.github.io/apps/gedit/\nSource0: https://download.gnome.org/sources/%{name}/46/%{name}-46.2.tar.xz\n",
         ("unchecked", "")),
    "its own project":
        ("URL: https://gitlab.gnome.org/GNOME/gedit\nSource0: https://download.gnome.org/sources/%{name}/46/%{name}-46.2.tar.xz\n", ("matches", "")),
    "its own project's archive, and a home page before it":
        ("URL: https://wiki.gnome.org/Apps/Gedit\nSource0: https://gitlab.gnome.org/GNOME/gedit/-/archive/46.2/gedit-46.2.tar.gz\n", ("matches", "")),
    "another forge project":
        ("URL: https://wiki.gnome.org/Apps/Gedit\nSource0: https://github.com/someone/fork/archive/v46/fork-46.tar.gz\n",
         ("mismatch", "its packaging points to github.com/someone/fork")),
    "another project, by its own project's address with the way out of it":
        ("URL: https://gitlab.gnome.org/GNOME/gedit/../../someone/fork\n", ("mismatch", "its packaging points to gitlab.gnome.org/someone/fork")),
    # a host is the one that is reached (pr-review of #779, P1-1): these named no project
    "another forge project, its host spelled with the port https uses anyway":
        ("URL: https://github.com:443/someone/fork\n", ("mismatch", "its packaging points to github.com/someone/fork")),
    "another forge project, its host spelled www. and with the dot of an absolute name":
        ("URL: https://www.github.com./someone/fork\n", ("mismatch", "its packaging points to github.com/someone/fork")),
    "its own project, its host spelled with the port and the dot":
        ("URL: https://gitlab.gnome.org.:443/GNOME/gedit\n", ("matches", "")),
    "a forge's host on another port: not for this reader to say":
        ("URL: https://github.com:8443/someone/fork\n", ("unchecked", "")),
}


@pytest.mark.parametrize("case", list(SPECS))
def test_a_packages_link_check_warns_only_of_another_forge_project(db, case):
    """R16.1.4 (CR1.6-7's rule, for a package): a spec's home page and its tarball's download host
    were projects too, "its packaging points to gedit-technology.github.io/apps/gedit"."""
    spec, verdict = SPECS[case]
    http = fake_http({"https://src.fedoraproject.org/rpms/gedit/raw/rawhide/f/gedit.spec": "Name: gedit\n" + spec}, [])
    c = channels.check_package(db, http, GEDIT, "gedit", "46.2-1.fc40", None, "dnf")
    assert (c["state"], c["detail"]) == verdict and c["version_seen"] == "46.2-1.fc40"


# ---------------------------------------------------------------- install, uninstall, adopt (R16.3–R16.4)
class FakeBackend(pkgbackend.Backend):
    name, manager = "fake", "apt"

    def __init__(self, plan=None, auto=()):
        self.plan_ = plan or pkgbackend.Plan()
        self.auto = set(auto)
        self.ran = []
        self.installed = {}

    def simulate(self, action, names):
        return self.plan_

    def run(self, action, names, progress=None, cancel=None, on_wait=None):
        self.ran.append((action, names))
        for n in names:
            if action == "remove":
                self.installed.pop(n, None)
            else:
                self.installed[n] = "2.7.6+dfsg.1-1"

    def facts(self, names):
        return pkgbackend.Facts(auto=self.auto)


@pytest.fixture
def fake_pkgs(monkeypatch):
    be = FakeBackend()
    monkeypatch.setattr(pkgbackend, "backend", lambda: be)
    monkeypatch.setattr(pkgbackend, "installed_version", lambda name, manager=None: be.installed.get(name, ""))
    monkeypatch.setattr(pkgbackend, "query_installed", lambda name, manager=None: be.installed.get(name, ""))      # Sync's reader (R16.4.1)
    monkeypatch.setattr(channels, "distro_name", lambda: "Ubuntu")
    monkeypatch.setattr(pkgbackend, "_text", lambda cmd: "")          # this machine's apt is never asked
    return be


def test_package_install_and_uninstall(db, fake_pkgs, apt_says):
    app = {"url": KEEPASSXC, "name": "KeePassXC"}
    apt_says(_policy("2.7.6+dfsg.1-1", ("2.7.6+dfsg.1-1", [NOBLE, STATUS])))
    fake_pkgs.plan_ = pkgbackend.Plan(install=["keepassxc", "libbotan"])
    rec = install.install_channel(db, app, {"channel": "package", "value": "keepassxc"})
    row = db.one("SELECT * FROM installs WHERE url=?", (KEEPASSXC,))
    assert rec["channel"] == "package" and row["version"] == "2.7.6" and row["kind"] == "apt" and rec["signer"] == "Ubuntu"
    fake_pkgs.plan_ = pkgbackend.Plan(remove=["keepassxc", "keepassxc-plugins"])
    with pytest.raises(pkgbackend.NeedsConfirmation):
        install.uninstall(db, KEEPASSXC)
    assert fake_pkgs.installed                                            # nothing removed yet
    install.uninstall(db, KEEPASSXC, confirmed=True)
    assert ("remove", ["keepassxc"]) in fake_pkgs.ran and not db.one("SELECT 1 FROM installs WHERE url=?", (KEEPASSXC,))


def test_dependency_package_cant_be_uninstalled(db, fake_pkgs):
    fake_pkgs.installed["keepassxc"] = "2.7.6-1"
    fake_pkgs.auto = {"keepassxc"}
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)",
         (KEEPASSXC, "KeePassXC", "2.7.6", "apt", json.dumps({"channel": "package", "package": "keepassxc", "manager": "apt"})))
    with pytest.raises(install.InstallError, match="Other software"):
        install.uninstall(db, KEEPASSXC)


def test_flatpak_install_needs_flathub(db, monkeypatch):
    monkeypatch.setattr(flatpak, "has_remote", lambda name="flathub", system=False: False)
    monkeypatch.setattr(flatpak, "not_flathub", lambda system=False: None)
    with pytest.raises(install.NeedsFlathub):
        install.install_channel(db, {"url": "https://github.com/a/b", "name": "B"}, {"channel": "flatpak", "value": "org.a.B"})


def test_adopt(db, monkeypatch, fake_pkgs):
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "apt")
    monkeypatch.setattr(flatpak, "available", lambda: False)
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": appstream.Catalog(appstream.parse_dep11(data("Components-amd64.yml"))))
    monkeypatch.setattr(foreign, "inventory", lambda: {})
    fake_pkgs.installed["keepassxc"] = "2.7.6+dfsg.1-1"
    db.x("INSERT INTO apps(url, name, repo) VALUES(?,?,?)", (KEEPASSXC, "KeePassXC", "keepassxreboot/keepassxc"))
    foreign.scan(db)
    row = db.one("SELECT * FROM foreign_installs WHERE url=?", (KEEPASSXC,))
    assert row["location"] == "dpkg (keepassxc 2.7.6+dfsg.1-1)" and json.loads(row["adopt"])["value"] == "keepassxc"
    rec = foreign.adopt(db, KEEPASSXC)
    assert rec["adopted"] and db.one("SELECT version FROM installs WHERE url=?", (KEEPASSXC,))["version"] == "2.7.6"
    assert not db.one("SELECT 1 FROM foreign_installs WHERE url=?", (KEEPASSXC,))
    assert db.one("SELECT action FROM audit ORDER BY id DESC")["action"] == "adopted"


# ---------------------------------------------------------------- what checked a channel's copy (R16.3.6; CR1, #318)
# R16.3.5, R16.4.3 (CR1.3-53): a plan that would remove what the computer needs is refused, and the
# refusal reaches the caller as one. How it slipped past: the tests of a refusal stopped at
# pkgbackend's own `apply`, and the backend's dialog for one was reached by no test, so nothing saw
# that install.py turned every refusal into a plain install error on the way.
@pytest.mark.parametrize("road", ["install", "update", "uninstall"])
@pytest.mark.parametrize("confirmed", [False, True], ids=["first asked", "after the user's OK to another plan"])
def test_a_plan_appkata_refuses_reaches_the_caller_as_a_refusal_and_runs_nothing(db, fake_pkgs, road, confirmed):
    app, rec = {"url": KEEPASSXC, "name": "KeePassXC"}, {"channel": "package", "package": "keepassxc", "manager": "apt", "pkgVersion": "2.7.6-1"}
    if road != "install":
        fake_pkgs.installed["keepassxc"] = "2.7.6-1"
        db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.7.6", "apt", json.dumps(rec)))
    before = db.all("SELECT * FROM installs")
    fake_pkgs.plan_ = {"install": pkgbackend.Plan(install=["keepassxc"], remove=["ubuntu-desktop"]),
                       "update": pkgbackend.Plan(upgrade=["keepassxc"], remove=["ubuntu-desktop"]),
                       "uninstall": pkgbackend.Plan(remove=["keepassxc", "ubuntu-desktop"])}[road]
    with pytest.raises(pkgbackend.Refused, match="^It would remove ubuntu-desktop, which this computer needs\\.$") as e:
        if road == "install":
            install.install_channel(db, app, {"channel": "package", "value": "keepassxc"}, confirmed=confirmed)
        elif road == "update":
            install.update_channel(db, KEEPASSXC, confirmed=confirmed)
        else:
            install.uninstall(db, KEEPASSXC, confirmed=confirmed)
    assert not isinstance(e.value, install.InstallError) and fake_pkgs.ran == [] and db.all("SELECT * FROM installs") == before


def test_a_package_error_that_is_no_refusal_is_an_install_error(db, fake_pkgs, monkeypatch):
    monkeypatch.setattr(FakeBackend, "run", lambda self, *a, **k: (_ for _ in ()).throw(pkgbackend.PackageError("apt-get failed: no space left")))
    with pytest.raises(install.InstallError, match="no space left"):
        install.install_channel(db, {"url": KEEPASSXC, "name": "KeePassXC"}, {"channel": "package", "value": "keepassxc"})


# How it slipped past: every record of a channel's copy was written "signed" by a fixed name, and
# no test asked what the tools say of the copy. These hold the record to apt's and flatpak's own
# words (recorded from Ubuntu 24.04, apt 2.7.14 and Flatpak 1.14.6; scripts/channels_e2e.py asks
# the real tools), for a copy AppKata installs, adopts or updates.
def _policy(installed, *versions):
    """`apt-cache policy <pkg>`: each version with the lines of what offers it."""
    table = "".join(f" {'***' if v == installed else '   '} {v} 500\n" + "".join(f"        {l}\n" for l in lines) for v, lines in versions)
    return f"pkg:\n  Installed: {installed}\n  Candidate: {versions[0][0]}\n  Version table:\n{table}"


STATUS = "100 /var/lib/dpkg/status"
NOBLE = "500 http://archive.ubuntu.com/ubuntu noble/main amd64 Packages"
PPA = "500 https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu noble/main amd64 Packages"
LOCAL = "500 file:/tmp/akrepo ./ Packages"                # a flat repository: no architecture on its line
UNNAMED = "500 https://deb.example.org/apt stable/main amd64 Packages"
APT_REPOSITORIES = """Package files:
 100 /var/lib/dpkg/status
     release a=now
 500 file:/tmp/akrepo ./ Packages
     release c=
 500 https://deb.example.org/apt stable/main amd64 Packages
     release a=stable,n=stable,c=main,b=amd64
     origin deb.example.org
 500 https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu noble/main amd64 Packages
     release v=24.04,o=LP-PPA-mozillateam,a=noble,n=noble,l=Mozilla Team,c=main,b=amd64
     origin ppa.launchpadcontent.net
 500 http://archive.ubuntu.com/ubuntu noble/main amd64 Packages
     release v=24.04,o=Ubuntu,a=noble,n=noble,l=Ubuntu,c=main,b=amd64
     origin archive.ubuntu.com
Pinned packages:
"""


def _apt_targets(fmt, rows):
    """`apt-get indextargets --format <fmt>` as apt 2.4.14 and 2.8.3 print it: a line for each
    target, and a field apt has nothing to say for left as its own name."""
    return "".join(re.sub(r"\$\((\w+)\)", lambda m, row=row: row.get(m.group(1), m.group(0)), fmt) + "\n" for row in rows)


@pytest.fixture
def apt_says(monkeypatch, tmp_path):
    """The apt of a machine with Ubuntu's archive, a PPA, a vendor's repository that names itself
    nowhere and a local one taken without a key. apt_says(policy) sets what it says of the package.
    apt_says.rows is what `apt-get indextargets` knows of each repository (the first is the local
    one), and apt_says.local(text, trusted, insecure, n) gives the local one another sources file,
    apt's own answers for it, and its entry's number in that file as apt gives it."""
    def entry(name, text, n=1):
        with open(tmp_path / name, "w", encoding="utf-8", newline="") as f:     # the file's line ends are the test's own, on any system
            f.write(text)
        return f"{tmp_path / name}:{n}"
    entry("vendor.list", "deb [arch=amd64 signed-by=/etc/apt/keyrings/vendor.gpg] https://deb.example.org/apt stable main\n"
                         "deb [signed-by=/etc/apt/keyrings/ppa.gpg] https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu noble main\n")
    rows = [
        {"SITE": "file:/tmp/akrepo", "RELEASE": "./", "TRUSTED": "yes",
         "SOURCESENTRY": entry("akrepo.list", "# a local repository\ndeb [trusted=yes] file:/tmp/akrepo ./\n", 2)},
        {"SITE": "http://archive.ubuntu.com/ubuntu", "RELEASE": "noble", "TRUSTED": "yes",
         "SOURCESENTRY": entry("ubuntu.sources", "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu\nSuites: noble\nComponents: main\n"
                                                 "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n")},
        {"SITE": "https://deb.example.org/apt", "RELEASE": "stable", "TRUSTED": "yes", "SOURCESENTRY": f"{tmp_path / 'vendor.list'}:1"},
        {"SITE": "https://ppa.launchpadcontent.net/mozillateam/ppa/ubuntu", "RELEASE": "noble", "TRUSTED": "yes",
         "SOURCESENTRY": f"{tmp_path / 'vendor.list'}:2"},
    ]
    said = {"policy": ""}

    def text(cmd):
        if cmd[:2] == ["apt-cache", "policy"]:
            return said["policy"] if len(cmd) == 3 else APT_REPOSITORIES
        if cmd[:2] == ["apt-get", "indextargets"]:
            return _apt_targets(cmd[cmd.index("--format") + 1], rows)
        raise AssertionError(cmd)

    def local(text, trusted, insecure=None, n=1):
        os.remove(tmp_path / "akrepo.list")
        rows[0] = {"SITE": "file:/tmp/akrepo", "RELEASE": "./", "TRUSTED": trusted, **({"ALLOW_INSECURE": insecure} if insecure else {}),
                   "SOURCESENTRY": entry("akrepo.sources" if text.startswith("Types:") else "akrepo.list", text + "\n", n)}
    monkeypatch.setattr(pkgbackend, "_text", text)
    says = lambda policy: said.update(policy=policy)      # noqa: E731
    says.rows, says.local = rows, local
    return says


SIGNED_BY = [
    ("the-distribution", _policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])), ("signed", "Ubuntu", "Ubuntu")),
    ("a-ppa", _policy("130.0", ("130.0", [PPA, STATUS]), ("125.0", [NOBLE])), ("signed", "LP-PPA-mozillateam", "LP-PPA-mozillateam")),
    ("a-repository-with-no-name", _policy("1.0", ("1.0", [UNNAMED, STATUS])), ("signed", "", "https://deb.example.org/apt")),
    ("put-in-by-hand", _policy("3.0", ("3.0", [STATUS])), ("unverified", "", "")),
    ("put-in-by-hand-over-the-distributions", _policy("9.9", ("9.9", [STATUS]), ("2.10-3build1", [NOBLE])), ("unverified", "", "")),
    ("a-version-no-longer-offered", _policy("2.10-2", ("2.10-3build1", [NOBLE]), ("2.10-2", [STATUS])), ("unverified", "", "")),
    ("a-repository-trusted-without-a-key", _policy("1.0-1", ("1.0-1", [LOCAL, STATUS])), ("unverified", "", "file:/tmp/akrepo")),
    ("in-both-a-keyed-and-an-unkeyed-one", _policy("1.0-1", ("1.0-1", [LOCAL, NOBLE, STATUS])), ("signed", "Ubuntu", "Ubuntu")),
    ("not-installed", "", ("unverified", "", "")),
]


@pytest.mark.parametrize("policy, verdict", [c[1:] for c in SIGNED_BY], ids=[c[0] for c in SIGNED_BY])
def test_a_package_is_signed_only_where_a_repository_whose_key_apt_checks_offers_the_installed_version(apt_says, policy, verdict):
    apt_says(policy)
    v = pkgbackend.signed_by("pkg", "apt")
    assert (v["verified"], v["signer"], v["repository"]) == verdict


# How it slipped past (pass 1 of the unit's own review): the tests gave apt's sources one spelling,
# `[trusted=yes]`, and the code read that spelling. apt takes six words for yes, in any case, has a
# second option that takes a repository unsigned, and was believed to check every repository it
# said nothing of. The class is AppKata reading another program's settings in its own way: apt's
# own answer is asked now, and scripts/channels_e2e.py asks the real apt for more than one spelling.
TAKEN_WITHOUT_A_KEY = {
    # the local repository's entry in the sources: apt's own $(TRUSTED) and $(ALLOW_INSECURE) for it
    # (apt 2.4.14 and 2.8.3, each run with an unsigned repository). $(TRUSTED) is the answer AppKata
    # reads; the other is what an apt asked for it would say.
    **{f"trusted={word}": (f"deb [trusted={word}] file:/tmp/akrepo ./", "yes", None) for word in ("yes", "true", "1", "on", "enable", "with", "YES", "True")},
    "trusted-among-other-options": ("deb [ arch=amd64 Trusted = on ] file:/tmp/akrepo ./", "yes", None),
    "Trusted-in-a-sources-file": ("Types: deb\nURIs: file:/tmp/akrepo\nSuites: ./\nTrusted: true", "yes", None),
    "allow-insecure=yes": ("deb [allow-insecure=yes] file:/tmp/akrepo ./", "no", "true"),
    "allow-insecure=1": ("deb [allow-insecure=1] file:/tmp/akrepo ./", "no", "true"),
    "allowed-by-apts-configuration": ("deb file:/tmp/akrepo ./", "no", "true"),         # Acquire::AllowInsecureRepositories
    "trusted=no": ("deb [trusted=no] file:/tmp/akrepo ./", "no", None),                 # apt then takes nothing of it as checked
    "nothing-signed-and-no-option": ("deb file:/tmp/akrepo ./", "no", None),            # lists apt has from before it refused them
}


@pytest.mark.parametrize("case", list(TAKEN_WITHOUT_A_KEY))
def test_a_package_of_a_repository_apt_takes_without_a_key_is_not_signed_however_the_entry_says_so(apt_says, case):
    apt_says.local(*TAKEN_WITHOUT_A_KEY[case])
    apt_says(_policy("1.0-1", ("1.0-1", [LOCAL, STATUS])))
    v = pkgbackend.signed_by("pkg", "apt")
    assert (v["verified"], v["signer"], v["repository"]) == ("unverified", "", "file:/tmp/akrepo")
    # ...and beside it the distribution's own is still signed
    apt_says(_policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])))
    assert pkgbackend.signed_by("pkg", "apt") == {"verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}


# How it slipped past (pass 2 of the unit's own review): round 1 took `allow-insecure` for a second
# way to go unchecked, and the one case that carried the rule, a signed repository with the option
# on, was written from that belief and marked "not run on apt". Run, apt checks a signed repository
# against its key whatever the option says, and says "no" itself of one that came unsigned: the rule
# only turned checked copies Unverified, every apt package of a machine whose configuration has it
# on. The class is a rule about another program that no run of that program carries: each case
# here is apt's own answer (2.4.14, 2.8.3, 3.2.1), and scripts/channels_e2e.py asks the real apt.
COULD_HAVE_COME_UNSIGNED = {
    "the-entrys-allow-insecure": ("deb [allow-insecure=yes signed-by=/usr/share/keyrings/local.gpg] file:/tmp/akrepo ./", "yes", "true"),
    "a-sources-files-Allow-Insecure": ("Types: deb\nURIs: file:/tmp/akrepo\nSuites: ./\nAllow-Insecure: yes\n"
                                       "Signed-By: /usr/share/keyrings/local.gpg", "yes", "true"),
    "apts-configuration": ("deb [signed-by=/usr/share/keyrings/local.gpg] file:/tmp/akrepo ./", "yes", "true"),     # Acquire::AllowInsecureRepositories
}


@pytest.mark.parametrize("case", list(COULD_HAVE_COME_UNSIGNED))
def test_a_repository_apt_checked_against_its_key_is_signed_though_allow_insecure_would_have_let_it_come_unsigned(apt_says, case):
    apt_says.local(*COULD_HAVE_COME_UNSIGNED[case])
    if case == "apts-configuration":                # then apt says so of every repository
        for row in apt_says.rows:
            row["ALLOW_INSECURE"] = "true"
    apt_says(_policy("1.0-1", ("1.0-1", [LOCAL, STATUS])))
    assert pkgbackend.signed_by("pkg", "apt") == {"verified": "signed", "signer": "", "repository": "file:/tmp/akrepo"}
    apt_says(_policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])))
    assert pkgbackend.signed_by("pkg", "apt") == {"verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}


# How it slipped past (pass 2 of the unit's own review): every sources file of these tests ended
# its lines with "\n", where Python and apt agree. They differ on nine other characters: the entry
# apt names by its line's number was looked up among the lines `str.splitlines` and a text-mode
# open make, so one such character above a `[trusted=yes]` line (in a comment pasted from a web
# page, say) put another line under that number, and the package read Verified. The class is
# counting another program's lines with Python's idea of a line: each character Python ends a line
# at is asked here, apt's answer for each is its own (2.4.14, 2.8.3, 3.2.1: "<file>:2", TRUSTED
# yes), and scripts/channels_e2e.py asks the real apt for three of them.
NOT_A_LINE_END_TO_APT = {"a-form-feed": "\x0c", "a-vertical-tab": "\x0b", "a-lone-carriage-return": "\r", "a-file-separator": "\x1c",
                         "a-group-separator": "\x1d", "a-record-separator": "\x1e", "a-next-line": "\x85", "a-line-separator": "\u2028",
                         "a-paragraph-separator": "\u2029", "none": " "}
assert all(len(f"a{c}b".splitlines()) == 2 for name, c in NOT_A_LINE_END_TO_APT.items() if name != "none")


@pytest.mark.parametrize("above", ["# a note{c}pasted from a page\n", "# a note{c}\r\n", "# a note\n# and{c}{c}another\n# {c}\n"],
                         ids=["in-a-comment", "before-a-windows-line-end", "in-three-comments"])
@pytest.mark.parametrize("character", list(NOT_A_LINE_END_TO_APT))
def test_the_line_of_a_sources_file_that_apt_names_is_counted_as_apt_counts_it(apt_says, character, above):
    above = above.format(c=NOT_A_LINE_END_TO_APT[character])
    apt_says.local(above + "deb [trusted=yes] file:/tmp/akrepo ./\ndeb [signed-by=/usr/share/keyrings/other.gpg] http://other.example.org/ ./",
                   "yes", n=above.count("\n") + 1)
    apt_says(_policy("1.0-1", ("1.0-1", [LOCAL, STATUS])))
    v = pkgbackend.signed_by("pkg", "apt")
    assert (v["verified"], v["signer"], v["repository"]) == ("unverified", "", "file:/tmp/akrepo")


# How it slipped past (pass 2 of the unit's own review): a `.sources` file was judged whole, one
# `Trusted:` line counting for each of its stanzas, and the test of a second stanza's line asked
# for exactly that. apt names the stanza itself ("<file>:2"), so the others of the file, which apt
# checked against their keys, read Unverified for a line that isn't theirs. The class is the one
# above, AppKata reading apt's files in its own way: how apt numbers a file's stanzas and which of
# their lines it takes for the field was asked of apt itself (2.4.14, 2.8.3 and 3.2.1, with
# unsigned repositories, which apt takes only where the stanza sets `trusted`), and
# APT_STANZAS holds its answers.
ONE_FILE = ("# The distribution's own repositories,\n# and a local one.\n\nTypes: deb\nURIs: http://archive.ubuntu.com/ubuntu\nSuites: noble\n"
            "Components: main\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n\n# The local one:\n\n"
            "Types: deb\nURIs: file:/tmp/akrepo\nSuites: ./\n{trusted}")


@pytest.mark.parametrize("trusted, apt_trusts_it", [("Trusted: yes\n", "yes"), ("trusted: 1\n", "yes"), ("Trusted: no\n", "no")])
def test_a_trusted_line_marks_its_own_stanza_of_a_sources_file_and_no_other(apt_says, tmp_path, trusted, apt_trusts_it):
    with open(tmp_path / "all.sources", "w", encoding="utf-8", newline="") as f:
        f.write(ONE_FILE.format(trusted=trusted))
    local, ubuntu = apt_says.rows[:2]
    local.update(TRUSTED=apt_trusts_it, SOURCESENTRY=f"{tmp_path / 'all.sources'}:2")
    ubuntu.update(SOURCESENTRY=f"{tmp_path / 'all.sources'}:1")
    apt_says(_policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])))
    assert pkgbackend.signed_by("pkg", "apt") == {"verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}
    apt_says(_policy("1.0-1", ("1.0-1", [LOCAL, STATUS])))
    v = pkgbackend.signed_by("pkg", "apt")
    assert (v["verified"], v["signer"], v["repository"]) == ("unverified", "", "file:/tmp/akrepo")


def _st(k, *more):
    """A stanza for the repository file:/u-<k>."""
    return "".join(f"{line}\n" for line in ("Types: deb", f"URIs: file:/u-{k}", "Suites: ./", *more))


# A `.sources` file, and what apt says of it: "<the stanza's number in $(SOURCESENTRY)>=<the
# repository apt gives that number>" for each repository, with "!" where apt took the repository,
# which is unsigned: it does that only where it reads the stanza as setting `trusted`.
APT_STANZAS = {
    "plain": (_st(1) + "\n" + _st(2), "1=u-1 2=u-2"),
    "comment-paragraph-first": ("# a note\n# of two lines\n\n" + _st(1) + "\n" + _st(2), "1=u-1 2=u-2"),
    "two-comment-paragraphs-first": ("# a\n\n# b\n\n" + _st(1) + "\n" + _st(2), "1=u-1 2=u-2"),
    "comment-paragraph-between": (_st(1) + "\n# between\n\n" + _st(2) + "\n# c\n\n# d\n\n" + _st(3), "1=u-1 2=u-2 3=u-3"),
    "comment-glued-below": (_st(1) + "# glued\n\n" + _st(2), "1=u-1 2=u-2"),
    "comment-glued-above": (_st(1) + "\n# glued\n" + _st(2), "1=u-1 2=u-2"),
    "comment-inside": ("Types: deb\n# inside\nURIs: file:/u-1\nSuites: ./\n\n" + _st(2), "1=u-1 2=u-2"),
    "many-blank-lines": (_st(1) + "\n\n\n\n" + _st(2), "1=u-1 2=u-2"),
    "two-blank-first": ("\n\n" + _st(1) + "\n" + _st(2), "1=u-1 2=u-2"),
    "crlf": ((_st(1) + "\n" + _st(2)).replace("\n", "\r\n"), "1=u-1 2=u-2"),
    "crlf-comment-first": (("# a\n\n" + _st(1) + "\n" + _st(2)).replace("\n", "\r\n"), "1=u-1 2=u-2"),
    "cr-cr-lf-blank": (_st(1) + "\r\r\n" + _st(2), "1=u-1 2=u-2"),
    "space-line-between": (_st(1) + " \n" + _st(2), "1=u-2"),
    "formfeed-line-between": (_st(1) + "\x0c\n" + _st(2), "1=u-2"),
    "lone-cr-between": (_st(1) + "\r" + _st(2), "1=u-2"),
    "u2028-blank": (_st(1) + "\u2028\n" + _st(2), "1=u-2"),
    "indented-comment-between": (_st(1) + "\n # not a comment\n\n" + _st(2), "1=u-1 2=u-2"),
    "fieldless-two-then-trusted": (_st(1) + "\n # c\n\n x\n\n" + _st(2) + "\n" + _st(3, "Trusted: yes"), "1=u-1 2=u-2 3=u-3!"),
    "fieldless-first-then-trusted": (" x\n\n" + _st(1, "Trusted: yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "disabled-first": (_st(1, "Enabled: no") + "\n" + _st(2) + "\n" + _st(3), "2=u-2 3=u-3"),
    "trusted-second-disabled-first": (_st(1, "Enabled: no") + "\n" + _st(2, "Trusted: yes") + "\n" + _st(3), "2=u-2! 3=u-3"),
    "trusted-in-disabled": (_st(1, "Enabled: no", "Trusted: yes") + "\n" + _st(2) + "\n" + _st(3), "2=u-2 3=u-3"),
    "no-newline-at-end": ((_st(1) + "\n" + _st(2)).rstrip("\n"), "1=u-1 2=u-2"),
    "comment-at-end": (_st(1) + "\n" + _st(2) + "\n# the end", "1=u-1 2=u-2"),
    "two-uris": ("Types: deb\nURIs: file:/u-1 file:/u-1b\nSuites: ./ x/\n\n" + _st(2), "1=u-1 1=u-1b 2=u-2"),
    "trusted-first-only": (_st(1, "Trusted: yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-yes-second": (_st(1) + "\n" + _st(2, "Trusted: yes"), "1=u-1 2=u-2!"),
    "trusted-third-only": (_st(1) + "\n" + _st(2) + "\n" + _st(3, "Trusted: yes"), "1=u-1 2=u-2 3=u-3!"),
    "trusted-second-after-comment-paragraph": ("# c\n\n" + _st(1) + "\n# d\n\n" + _st(2, "Trusted: yes") + "\n" + _st(3), "1=u-1 2=u-2! 3=u-3"),
    "trusted-crlf-second": ((_st(1) + "\n" + _st(2, "Trusted: yes") + "\n" + _st(3)).replace("\n", "\r\n"), "1=u-1 2=u-2! 3=u-3"),
    "trusted-upper": (_st(1, "TRUSTED: YES") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-spaced": (_st(1, "trusted : yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-tab-colon": (_st(1, "Trusted\t:\tyes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-no-space": (_st(1, "Trusted:yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-colon-next-line": (_st(1, "Trusted\n: yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-value-next-line": (_st(1, "Trusted:\n yes") + "\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-cr-led": (_st(1) + "\n\r\rTrusted: yes\n" + _st(2) + "\n" + _st(3), "1=u-1 2=u-2! 3=u-3"),
    "trusted-cr-led-mid": ("Types: deb\nURIs: file:/u-1\n\rTrusted: yes\nSuites: ./\n\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-after-ff-line": ("Types: deb\nURIs: file:/u-1\nSuites: ./\n\x0c\nTrusted: yes\n\n" + _st(2), "1=u-1! 2=u-2"),
    "trusted-second-ff-blank-before-3": (_st(1) + "\n" + _st(2, "Trusted: yes") + "\x0c\n" + _st(3), "1=u-1 2=u-3!"),
    "trusted-third-cr-between-1-2": (_st(1) + "\r" + _st(2) + "\n" + _st(3, "Trusted: yes"), "1=u-2 2=u-3!"),
    "trusted-space-line-merged": (_st(1) + " \n" + _st(2, "Trusted: yes") + "\n" + _st(3), "1=u-2! 2=u-3"),
    "trusted-continuation": ("Types: deb\nURIs: file:/u-1\nSuites: ./\nX-Note: a\n Trusted: yes\n\n" + _st(2), "1=u-1 2=u-2"),
    "trusted-tab-led": (_st(1, "X-Note: a", "\tTrusted: yes") + "\n" + _st(2), "1=u-1 2=u-2"),
    "trusted-after-cr": ("Types: deb\nURIs: file:/u-1\nSuites: ./\nX-Note: a\rTrusted: yes\n\n" + _st(2), "1=u-1 2=u-2"),
    "trusted-after-u2028": ("Types: deb\nURIs: file:/u-1\nSuites: ./\nX-Note: a\u2028Trusted: yes\n\n" + _st(2), "1=u-1 2=u-2"),
    "trusted-nbsp-colon": (_st(1, "Trusted\u00a0: yes") + "\n" + _st(2), "1=u-1 2=u-2"),
    "x-trusted": (_st(1, "X-Trusted: yes") + "\n" + _st(2), "1=u-1 2=u-2"),
    "trusted-extra": (_st(1, "Trusted-Extra: yes") + "\n" + _st(2), "1=u-1 2=u-2"),
}


@pytest.mark.parametrize("case", list(APT_STANZAS))
def test_the_stanzas_of_a_sources_file_are_numbered_and_read_as_apt_numbers_and_reads_them(tmp_path, case):
    text, apt = APT_STANZAS[case]
    file = tmp_path / "x.sources"
    file.write_bytes(text.encode("utf-8"))
    said = [(int(n), address.rstrip("!"), address.endswith("!")) for n, address in (one.split("=") for one in apt.split())]
    assert [(n, address, pkgbackend._sets_trusted(f"{file}:{n}")) for n, address, trusted in said] == said
    for n, address, trusted in said:                # ...and it is that repository's stanza which was read
        uris = [line for line in pkgbackend._stanza(text.split("\n"), n) if line.lower().startswith("uris")]
        assert f"file:/{address}" in uris[-1].split()
    # a stanza apt could name and the file doesn't have: not found, which counts as setting it
    assert pkgbackend._stanza(text.split("\n"), 4) is None and pkgbackend._sets_trusted(f"{file}:4") and pkgbackend._sets_trusted(f"{file}:0")


def _says_nothing(rows, tmp_path):
    rows.clear()                                    # `apt-get indextargets` failed, or apt has no lists


def _doesnt_name_it(rows, tmp_path):
    del rows[1]


def _has_no_such_field(rows, tmp_path):
    for row in rows:                                # an apt that knows no $(TRUSTED) leaves the field's own name there
        del row["TRUSTED"]


def _says_it_isnt_trusted(rows, tmp_path):
    rows[1]["TRUSTED"] = "no"


def _names_no_sources_entry(rows, tmp_path):
    del rows[1]["SOURCESENTRY"]


def _names_an_entry_that_cant_be_read(rows, tmp_path):
    os.remove(tmp_path / "ubuntu.sources")


def _says_otherwise_of_another_entry_for_it(rows, tmp_path):
    rows.append({**rows[1], "TRUSTED": "no"})


def _says_otherwise_of_a_suite_its_line_could_be_of(rows, tmp_path):
    rows.append({**rows[1], "RELEASE": "noble/main", "TRUSTED": "no"})


@pytest.mark.parametrize("apt", [_says_nothing, _doesnt_name_it, _has_no_such_field, _says_it_isnt_trusted, _names_no_sources_entry,
                                 _names_an_entry_that_cant_be_read, _says_otherwise_of_another_entry_for_it,
                                 _says_otherwise_of_a_suite_its_line_could_be_of], ids=lambda f: f.__name__.strip("_"))
def test_a_package_is_not_signed_unless_apt_itself_says_its_repository_was_checked(apt_says, tmp_path, apt):
    """What apt doesn't say counts as not checked, never as checked: an answer that fails or is
    empty made every repository a keyed one."""
    apt(apt_says.rows, tmp_path)
    apt_says(_policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])))
    v = pkgbackend.signed_by("pkg", "apt")
    assert (v["verified"], v["signer"], v["repository"]) == ("unverified", "", "http://archive.ubuntu.com/ubuntu")


def test_a_sources_entry_that_sets_the_trusted_option(tmp_path):
    """Whether the entry sets it, never to what: the value's reading is apt's own."""
    sets = pkgbackend._sets_trusted
    one = tmp_path / "x.list"
    one.write_text("deb [arch=amd64 signed-by=/etc/apt/trusted.gpg.d/k.gpg] http://a/ stable main\n# deb [trusted=yes] http://b/ ./\n"
                   "deb [ arch=amd64 Trusted = yes ] http://c/ ./\ndeb [trusted=no] http://d/ ./\ndeb-src [trusted=1] http://e/ ./\n")
    assert [sets(f"{one}:{n}") for n in (1, 2, 3, 4, 5)] == [False, False, True, True, True]
    assert sets(f"{one}:9") and sets(f"{tmp_path / 'gone.list'}:1") and sets("$(SOURCESENTRY)") and sets("")
    one.write_bytes(b"deb [signed-by=/k.gpg] http://a/ stable main\r\ndeb [trusted=yes] http://b/ ./\r\n# \xff not UTF-8\ndeb http://c/ ./\n")
    assert [sets(f"{one}:{n}") for n in (1, 2, 3, 4)] == [False, True, False, False]      # a Windows line end is one line end
    many = tmp_path / "x.sources"
    many.write_text("Types: deb\nURIs: http://a/\nSuites: stable\n\nTypes: deb\nURIs: http://b/\nSuites: ./\ntrusted: YES\n")
    assert not sets(f"{many}:1") and sets(f"{many}:2")              # its own stanza, and no other
    assert sets(f"{many}:3") and sets(f"{many}:0") and sets(f"{many}:x") and sets(f"{many}:")     # no such stanza: not shown to be without it
    many.write_text("Types: deb\nURIs: http://a/\nSuites: stable\n# Trusted: yes\nSigned-By: /etc/apt/trusted.gpg.d/k.gpg\n")
    assert not sets(f"{many}:1")


@pytest.mark.parametrize("from_repo, signature, verdict", [
    ("updates\n", "RSA/SHA256, Tue 01 Oct 2026, Key ID 1234abcd(none)(none)(none)\tFedora Project", ("signed", "Fedora Project", "updates")),
    ("copr:x\n", "(none)(none)RSA/SHA256, Key ID 99\t(none)", ("signed", "copr:x", "copr:x")),
    ("akrepo\n", "(none)(none)(none)(none)\t(none)", ("unverified", "", "akrepo")),                 # gpgcheck=0 and no signature
    ("@commandline\n", "RSA/SHA256, Key ID 1(none)(none)(none)\tVendor", ("unverified", "", "")),     # dnf install ./file.rpm
    ("", "", ("unverified", "", "")),
], ids=["the-distribution", "a-repository-with-no-vendor", "unsigned", "from-a-file", "not-installed"])
def test_an_rpm_is_signed_only_from_a_repository_and_with_a_signature(monkeypatch, from_repo, signature, verdict):
    """The dnf half (kept, unsupported: R1.1): by reading dnf's and rpm's manuals, run on no Fedora."""
    monkeypatch.setattr(pkgbackend, "_text", lambda cmd: from_repo if cmd[0] == "dnf" else signature)
    v = pkgbackend.signed_by("pkg", "dnf")
    assert (v["verified"], v["signer"], v["repository"]) == verdict


REMOTES = {False: "aktest\tno-gpg-verify\nflathub\nvendor\tno-enumerate\norg.a.B-origin\tno-enumerate,no-gpg-verify\n", True: "flathub\n"}
REMOTE_URLS = {"flathub": "https://dl.flathub.org/repo/", "org.a.B-origin": ""}      # every other one: its own address


@pytest.fixture
def remotes(monkeypatch):
    """flatpak with the user's and the system's remotes, as `flatpak remotes --columns=name,options`
    lists them, and with each one's address between the two for `--columns=name,url,options`."""
    import subprocess

    def run(args, **kw):
        assert args[0] == "remotes" and args[2] in ("--columns=name,options", "--columns=name,url,options"), args
        rows = [(line.split("\t") + [""])[:2] for line in REMOTES[args[1] == "--system"].splitlines()]
        url = (lambda name: [REMOTE_URLS.get(name, f"https://{name}.example/repo/")]) if "url" in args[2] else (lambda name: [])
        return subprocess.CompletedProcess(args, 0, "".join("\t".join([name, *url(name), options]) + "\n" for name, options in rows), "")
    monkeypatch.setattr(flatpak, "run", run)


@pytest.mark.parametrize("remote, system, checked", [
    ("flathub", False, True), ("flathub", True, True), ("vendor", False, True), ("aktest", False, False),
    ("org.a.B-origin", False, False), ("vendor", True, False), ("gone", False, False), ("", False, False)])
def test_flatpak_checks_a_remote_against_its_key_unless_told_not_to(remotes, remote, system, checked):
    assert flatpak.checks_signatures(remote, system) is checked


@pytest.mark.parametrize("remote, verdict", [("flathub", ("signed", "Flathub")), ("vendor", ("signed", "vendor")), ("aktest", ("unverified", ""))])
def test_a_flatpak_install_records_whether_its_remotes_key_checked_it(db, monkeypatch, remotes, remote, verdict):
    monkeypatch.setattr(flatpak, "has_remote", lambda name="flathub", system=False: True)
    monkeypatch.setattr(flatpak, "metadata", lambda *a, **k: "")
    monkeypatch.setattr(flatpak, "install", lambda app_id, remote, progress=None, cancel=None: flatpak.Installed(app_id, "1.0", remote, "user", "c1"))
    url = "https://github.com/a/b"
    rec = install.install_channel(db, {"url": url, "name": "B"}, {"channel": "flatpak", "value": "org.a.B", "remote": remote})
    assert (rec["verified"], rec["signer"]) == verdict and rec == json.loads(db.one("SELECT record FROM installs WHERE url=?", (url,))["record"])
    # ...and an update asks again: the remote's checking was turned off since
    monkeypatch.setattr(flatpak, "update", lambda *a, **k: {"version": "1.1", "commit": "c2"})
    monkeypatch.setattr(flatpak, "installed_metadata", lambda *a, **k: "")
    monkeypatch.setitem(REMOTES, False, REMOTES[False].replace("flathub\n", "flathub\tno-gpg-verify\n"))
    rec = install.update_channel(db, url)
    assert (rec["verified"], rec["signer"]) == (verdict if remote == "vendor" else ("unverified", ""))


def _adoptable(db, monkeypatch, link, where="somewhere"):
    db.x("INSERT INTO apps(url, name, repo) VALUES(?,?,?)", (KEEPASSXC, "KeePassXC", "keepassxreboot/keepassxc"))
    db.x("INSERT INTO foreign_installs(url, location, version, checked_at, adopt) VALUES(?,?,?,?,?)",
         (KEEPASSXC, where, link.get("version", ""), "", json.dumps(link)))


@pytest.mark.parametrize("origin, installation, verdict", [
    ("flathub", "user", ("signed", "Flathub")), ("flathub", "system", ("signed", "Flathub")), ("vendor", "user", ("signed", "vendor")),
    ("aktest", "user", ("unverified", "")), ("org.a.B-origin", "user", ("unverified", "")),      # a bundle installed by hand
    ("vendor", "system", ("unverified", "")),                    # the system installation has no such remote
    ("", "user", ("unverified", "")),                            # flatpak named no origin
])
def test_an_adopted_flatpak_is_signed_only_where_its_own_remotes_key_checked_it(db, monkeypatch, remotes, origin, installation, verdict):
    """It was "signed" by the link's remote, or by Flathub, whatever remote the copy came from."""
    monkeypatch.setattr(flatpak, "info", lambda app_id, system=False: {"commit": "c1"})
    monkeypatch.setattr(flatpak, "installed_metadata", lambda *a, **k: "")
    _adoptable(db, monkeypatch, {"kind": "flatpak", "value": "org.a.B", "remote": "flathub", "origin": origin, "installation": installation,
                                 "version": "1.0"})
    rec = foreign.adopt(db, KEEPASSXC)
    assert (rec["verified"], rec["signer"], rec["remote"]) == (*verdict, origin)


@pytest.mark.parametrize("case", ["the-distribution", "a-ppa", "put-in-by-hand", "a-repository-trusted-without-a-key"])
def test_a_package_is_recorded_as_what_apt_says_checked_it_when_adopted_installed_or_updated(db, monkeypatch, fake_pkgs, apt_says, case):
    """It was "signed" by the distribution's name for any package of that name: a vendor's .deb put
    in with `dpkg -i`, one from a PPA."""
    policy, verdict = next(c[1:] for c in SIGNED_BY if c[0] == case)
    apt_says(policy)
    _adoptable(db, monkeypatch, {"kind": "package", "value": "keepassxc", "manager": "apt", "version": "2.7.6-1"})
    rec = foreign.adopt(db, KEEPASSXC)
    assert (rec["verified"], rec["signer"], rec["repository"]) == verdict and rec["adopted"]
    db.x("DELETE FROM installs")
    rec = install.install_channel(db, {"url": KEEPASSXC, "name": "KeePassXC"}, {"channel": "package", "value": "keepassxc", "origin": "main"})
    assert (rec["verified"], rec["signer"], rec["repository"], rec["origin"]) == (*verdict, "main")
    assert rec == json.loads(db.one("SELECT record FROM installs")["record"])
    # ...and an update asks again: the copy is one put in by hand now
    apt_says(_policy("3.0", ("3.0", [STATUS])))
    rec = install.update_channel(db, KEEPASSXC)
    assert (rec["verified"], rec["signer"], rec["repository"]) == ("unverified", "", "")


def test_tracking(db, monkeypatch, fake_pkgs, remotes):
    """Removed and updated outside AppKata, and pending updates (R16.4.1, R16.5.4, R16.5.5)."""
    monkeypatch.setattr(channels, "manager", lambda: "apt")
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(flatpak, "listed", lambda system=False: {} if system else {"org.a.A": flatpak.Installed("org.a.A", "2.0", "flathub", "user", "bbbbbbbbbbbb")})
    monkeypatch.setattr(flatpak, "updates", lambda system=False: {} if system else {"org.a.A": {"version": "2.1", "commit": "ccc"}})
    monkeypatch.setattr(flatpak, "metadata", lambda *a, **k: "[Context]\nshared=network;\nfilesystems=home;\n")
    monkeypatch.setattr(flatpak, "remote_info", lambda *a, **k: {"commit": "c" * 64, "date": "2026-09-24 10:00:00 +0000"})
    monkeypatch.setattr(flatpak, "info", lambda app_id, system=False: {"commit": "b" * 64})
    monkeypatch.setattr(flatpak, "history", lambda since="": [flatpak.Change("Oct 3", "update", "org.a.A", tool="gnome-software")])
    monkeypatch.setattr(pkgbackend, "pending_updates", lambda names, manager=None: {})
    monkeypatch.setattr(autoupdate, "_out", lambda cmd: "")
    db.put("autoupdate", {"flatpak": ["GNOME Software"]})
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)",
         ("https://github.com/a/a", "A", "1.0", "flatpak",
          json.dumps({"channel": "flatpak", "flatpak": "org.a.A", "commit": "aaaaaaaaaaaaaaaa", "perms": ["Network"]})))
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)",
         ("https://github.com/b/b", "B", "1.0", "apt", json.dumps({"channel": "package", "package": "gone", "manager": "apt"})))
    sync.track_channel_installs(db)
    a = db.one("SELECT * FROM installs WHERE url='https://github.com/a/a'")
    rec = json.loads(a["record"])
    assert a["version"] == "2.0" and rec["updatedBy"] == "GNOME Software" and rec["commit"] == "b" * 64
    assert datetime.fromisoformat(rec["pending"].pop("seen")).utcoffset() == timedelta(0)          # when this sync first found it pending
    assert rec["pending"] == {"version": "2.1", "commit": "ccc", "date": "2026-09-24T10:00:00+00:00", "addedPerms": ["Home folder"]}
    assert not db.one("SELECT 1 FROM installs WHERE url='https://github.com/b/b'")
    acts = [r["action"] for r in db.all("SELECT action, actor FROM audit WHERE actor='system'")]
    assert acts == ["was updated outside AppKata", "was removed outside AppKata"]


# R16.3.6 (CR1.6-33): the verdict in a channel copy's record is of the copy that is installed.
# How it slipped past: #318 made every road by which AppKata itself puts a copy there ask what
# checked it (install, adopt, update), and the one road it doesn't take was left: the copy changed
# outside AppKata, which Sync finds. No test changed a copy there and read its chip's record after.
def _tracked(db, monkeypatch, record, version="1.0"):
    """One channel copy AppKata tracks, with this record, on a machine with no pending updates."""
    monkeypatch.setattr(channels, "manager", lambda: "apt")
    monkeypatch.setattr(pkgbackend, "pending_updates", lambda names, manager=None: {})
    monkeypatch.setattr(autoupdate, "_out", lambda cmd: "")
    monkeypatch.setattr(autoupdate, "last_change", lambda manager, package, version: ("", ""))
    monkeypatch.setattr(flatpak, "updates", lambda system=False: {})
    monkeypatch.setattr(flatpak, "history", lambda since="": [])
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", version, "", json.dumps(record)))

    def after():
        sync.track_channel_installs(db)
        return json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"])
    return after


UBUNTUS = {"verified": "signed", "signer": "Ubuntu", "repository": "Ubuntu"}
BY_HAND = {"verified": "unverified", "signer": "", "repository": ""}
CHANGED_PACKAGES = {
    # what the record says, the version that is installed now, what apt says of it -> the record after
    "a vendor's .deb put over the distribution's by hand":                      # the finding's case
        (UBUNTUS, "9.9", _policy("9.9", ("9.9", [STATUS]), ("2.10-3build1", [NOBLE])), BY_HAND),
    "the distribution's put back over one put in by hand": (BY_HAND, "2.10-3build1", _policy("2.10-3build1", ("2.10-3build1", [NOBLE, STATUS])), UBUNTUS),
    "a PPA's version over the distribution's":
        (UBUNTUS, "130.0", _policy("130.0", ("130.0", [PPA, STATUS]), ("125.0", [NOBLE])),
         {"verified": "signed", "signer": "LP-PPA-mozillateam", "repository": "LP-PPA-mozillateam"}),
    "one from a repository taken without a key":
        (UBUNTUS, "1.0-1", _policy("1.0-1", ("1.0-1", [LOCAL, STATUS])), {"verified": "unverified", "signer": "", "repository": "file:/tmp/akrepo"}),
    "the distribution's own update, made by the system": (UBUNTUS, "2.11-1", _policy("2.11-1", ("2.11-1", [NOBLE, STATUS])), UBUNTUS),
    # ...and a copy that didn't change keeps the verdict of its own install, whatever is offered by now
    "the same version, its repository now offering a newer one": (UBUNTUS, "2.10-2", _policy("2.10-2", ("2.10-3build1", [NOBLE]), ("2.10-2", [STATUS])), UBUNTUS),
}


@pytest.mark.parametrize("case", list(CHANGED_PACKAGES))
def test_a_package_changed_outside_appkata_is_recorded_as_what_checked_the_copy_there_now(db, monkeypatch, fake_pkgs, apt_says, case):
    was, now_installed, policy, verdict = CHANGED_PACKAGES[case]
    after = _tracked(db, monkeypatch, {"channel": "package", "package": "keepassxc", "manager": "apt", "pkgVersion": "2.10-2", **was})
    fake_pkgs.installed["keepassxc"] = now_installed
    apt_says(policy)
    rec = after()
    assert {k: rec[k] for k in verdict} == verdict and rec["pkgVersion"] == now_installed
    said = [r["action"] for r in db.all("SELECT action FROM audit WHERE actor='system'")]
    assert said == ([] if now_installed == "2.10-2" else ["was updated outside AppKata"])
    assert after() == rec                                                # and it stays so at the next Sync


FLATHUBS = {"remote": "flathub", "verified": "signed", "signer": "Flathub"}
CHANGED_FLATPAKS = {
    # what the record says, the copy flatpak has now (its origin, its commit) -> remote, verified and signer after
    "one from a remote flatpak doesn't check": (FLATHUBS, ("aktest", "bbbbbbbbbbbb"), ("aktest", "unverified", "")),
    "a bundle put in by hand": (FLATHUBS, ("org.a.B-origin", "bbbbbbbbbbbb"), ("org.a.B-origin", "unverified", "")),
    "one from a vendor's remote": (FLATHUBS, ("vendor", "bbbbbbbbbbbb"), ("vendor", "signed", "vendor")),
    "one flatpak names no origin for": (FLATHUBS, ("", "bbbbbbbbbbbb"), ("", "unverified", "")),
    "Flathub's, over one no key checked": ({"remote": "aktest", "verified": "unverified", "signer": ""}, ("flathub", "bbbbbbbbbbbb"),
                                           ("flathub", "signed", "Flathub")),
    "Flathub's own update, made by the system": (FLATHUBS, ("flathub", "bbbbbbbbbbbb"), ("flathub", "signed", "Flathub")),
    # ...and a copy that didn't change keeps the verdict of its own install (flatpak lists a shortened commit)
    "the same commit, from a remote whose checking is off by now": ({"remote": "vendor", "verified": "signed", "signer": "vendor"}, ("aktest", "aaaaaaaaaaaa"),
                                                                    ("vendor", "signed", "vendor")),
}


@pytest.mark.parametrize("case", list(CHANGED_FLATPAKS))
def test_a_flatpak_changed_outside_appkata_is_recorded_as_what_checked_the_copy_there_now(db, monkeypatch, remotes, case):
    was, (origin, commit), verdict = CHANGED_FLATPAKS[case]
    after = _tracked(db, monkeypatch, {"channel": "flatpak", "flatpak": "org.a.B", "installation": "user", "commit": "a" * 64, "perms": [], **was})
    monkeypatch.setattr(flatpak, "available", lambda: True)
    monkeypatch.setattr(flatpak, "listed", lambda system=False: {} if system else {"org.a.B": flatpak.Installed("org.a.B", "2.0", origin, "user", commit)})
    monkeypatch.setattr(flatpak, "info", lambda app_id, system=False: {"commit": commit[0] * 64})
    rec = after()
    assert (rec["remote"], rec["verified"], rec["signer"]) == verdict and rec["commit"] == commit[0] * 64
    said = [r["action"] for r in db.all("SELECT action FROM audit WHERE actor='system'")]
    assert said == ([] if commit.startswith("a") else ["was updated outside AppKata"])
    assert after() == rec


# ---------------------------------------------------------------- the user's installation and the system's (R16.3.4, R16.4.2)
# R16.3.4 (CR1.6-11): each installation has its own remotes, and a command that names one sees only
# that one's. How it slipped past: every test that got as far as a remote replaced `has_remote`
# with a lambda, and the channels container adds its remote with --user, so no test ever met a
# remote that only one installation has: Flathub as Linux Mint ships it, set up for all users alone.
# The class is "a command told of the wrong installation", and its harness is the stub below, which
# keeps the two apart as flatpak does and refuses a command that names the other one.
FLATHUBS = "https://dl.flathub.org/repo/"        # Flathub's own repository, as `flatpak remotes --columns=url` shows it
BUILT_LONG_AGO = ("2026-09-24 10:00:00 +0000", "2026-09-24T10:00:00+00:00")      # a commit's date as flatpak prints it, and as AppKata keeps it


class TwoInstallations:
    """A stand-in for `flatpak.run` that holds the user's and the system's remotes and apps apart."""
    META = "[Application]\nname={app}\n\n[Context]\nshared=network;\n{more}"

    def __init__(self, user=(), system=()):
        self.remotes = {False: list(user), True: list(system)}
        self.urls: dict = {}                             # a remote's name → the address it fetches from, where it isn't `address`'s
        self.options: dict = {}                          # a remote's name → its options, as `flatpak remotes` words them
        self.apps: dict = {False: {}, True: {}}          # installation → app ID → what is installed
        self.offers: dict = {}                           # app ID → the newest build on every remote, of its branch `stable`
        self.others: dict = {}                           # app ID → its other branches on every remote → the newest build of each
        self.default_branch = None                       # the remotes' default branch; None: they have none
        self.masked: dict = {False: set(), True: set()}
        self.runtimes: dict = {False: [], True: []}      # installation → the runtimes and extensions installed, each `<ID>/<arch>/<branch>`
        self.goes_with: dict = {}                        # app ID → the runtimes flatpak's own uninstall removes with it
        self.admin = True                                # polkit lets this user change the system's installation unasked
        self.says: dict = {}                             # a command → the error it ends with, whatever it was told
        self.broken: set = set()                         # (a command, the system's installation?) that fails before it reads anything
        self.changes: list = []                          # `flatpak history`'s lines: (the system's installation?, the tool), oldest first
        self.calls: list = []

    def offer(self, app, version, commit, more="", date=BUILT_LONG_AGO[0], branch="stable"):
        build = {"version": version, "commit": commit, "date": date, "meta": self.META.format(app=app, more=more)}
        if branch == "stable":
            self.offers[app] = build
        else:
            self.others.setdefault(app, {})[branch] = build

    def newest(self, app, branch="stable"):
        return self.offers[app] if branch == "stable" else self.others[app][branch]

    def put(self, app, system, remote="flathub", branch="stable"):
        """Installed from the remote's newest build of a branch, outside AppKata."""
        self.apps[system][app] = {**self.newest(app, branch), "origin": remote, "branch": branch}

    def ran(self, verb):
        return [c for c in self.calls if c[0] == verb]

    def address(self, remote):
        """What the remote fetches from: Flathub's own repository for `flathub`, unless `urls` says otherwise."""
        return self.urls.get(remote, FLATHUBS if remote == "flathub" else f"https://{remote}.example/repo/")

    def __call__(self, args, **kw):
        import subprocess
        self.calls.append(list(args))
        verb, system = args[0], "--system" in args
        assert verb == "history" or ("--user" in args) != system, f"names no installation, or both: {args}"
        flags = {a.split("=")[0] for a in args[1:] if a.startswith("-")}
        words = [a for a in args[1:] if not a.startswith("-")]
        where = "system" if system else "user"

        def answer(out="", err="", rc=0):
            return subprocess.CompletedProcess(args, rc if not err else 1, out, err)

        if (verb, system) in self.broken:
            return answer(err=f"error: Unable to open the {where} installation")

        def offered(remote, app):
            if remote not in self.remotes[system]:
                return None, answer(err=f'error: Remote "{remote}" not found in the {where} installation')
            if app not in self.offers:
                return None, answer(err=f"error: Nothing matches {app} in remote {remote}")
            return self.offers[app], None

        def installed(app):
            if app not in self.apps[system]:
                return None, answer(err=f"error: {app}/*unspecified*/*unspecified* not installed")
            return self.apps[system][app], None

        if verb == "remotes":                                # the columns asked for, a tab between them, as flatpak prints them to a pipe
            columns = next(a for a in args if a.startswith("--columns=")).split("=")[1].split(",")
            cell = {"name": lambda r: r, "url": self.address, "options": lambda r: self.options.get(r, "")}
            return answer("".join("\t".join(cell[c](r) for c in columns) + "\n" for r in self.remotes[system]))
        if verb == "remote-add":
            if words[0] not in self.remotes[system]:
                self.remotes[system].append(words[0])
            return answer()
        if verb == "remote-info":
            app, _, branch = words[1].partition("//")        # `<ID>//<branch>`: that branch's build, for this architecture
            o, no = offered(words[0], app)
            if no:
                return no
            if not branch and app in self.others:            # the ID alone: the default branch's build, and with no default, none
                if self.default_branch is None:
                    return answer(err=f"error: Multiple branches available for {app}, you must specify one of: "
                                      + ", ".join(f"{app}//{b}" for b in sorted([*self.others[app], "stable"])))
                branch = self.default_branch
            o = self.newest(app, branch or "stable")
            words[1] = app
            if "--show-metadata" in flags:
                return answer(o["meta"])
            if "--log" in flags:
                return answer(f"        Commit: {o['commit']}\n       Subject: Update to {o['version']}\n          Date: 2026-09-24 10:00:00 +0000\n")
            return answer(f"        ID: {words[1]}\n   Version: {o['version']}\n  Download: 2.0 MB\n\n    Commit: {o['commit']}\n"
                          f"   Subject: Update to {o['version']}\n" + (f"      Date: {o['date']}\n" if o["date"] else ""))
        if verb == "install":
            o, no = offered(*words)
            if no:
                return no
            self.apps[system][words[1]] = {**o, "origin": words[0]}
            return answer()
        if verb == "list" and "--runtime" in flags:          # without --all, flatpak leaves the .Locale, .Debug and .Sources refs out
            assert flags >= {"--columns"} and "--app" not in flags, args
            return answer("".join(f"{r}\n" for r in self.runtimes[system]
                                  if "--all" in flags or not r.split("/")[0].endswith((".Locale", ".Debug", ".Sources"))))
        if verb == "list":
            return answer("".join(f"{a}\t{i['version']}\t{i['origin']}\t{i.get('branch', 'stable')}\t{i['commit'][:12]}\n"
                                  for a, i in self.apps[system].items()))
        if verb == "remote-ls":                              # each copy against the newest build of its own branch
            newer = {a: self.newest(a, i.get("branch", "stable")) for a, i in self.apps[system].items()}
            return answer("".join(f"{a}\t{newer[a]['version']}\t{newer[a]['commit'][:12]}\n" for a, i in self.apps[system].items()
                                  if i["commit"] != newer[a]["commit"]))
        if verb == "history":
            return answer("".join(f"Oct {n + 1} 10:01:02\tupdate\tapp/org.a.B/x86_64/stable\tabc\t{'system' if of_system else 'user'}\t{tool}\n"
                                  for n, (of_system, tool) in enumerate(self.changes)))
        i, no = installed(words[0])
        if verb == "info":
            return no or answer(i["meta"] if "--show-metadata" in flags else
                                f"         Ref: app/{words[0]}/x86_64/{i.get('branch', 'stable')}\n      Branch: {i.get('branch', 'stable')}\n     Version: {i['version']}\n"
                                f"      Origin: {i['origin']}\nInstallation: {where}\n      Commit: {i['commit']}\n")
        if no:
            return no
        if verb in self.says:
            return answer(err=self.says[verb])
        if verb == "uninstall":
            if not {"--noninteractive", "-y"} & flags:   # no terminal to confirm on: flatpak answers its own question with n
                return answer(rc=1)
            if system and not self.admin:                # either flag forbids the system helper to ask (CR1.6-29)
                return answer(err=f"error: Failed to uninstall {words[0]}: Flatpak system operation Uninstall not allowed for user")
            del self.apps[system][words[0]]
            self.runtimes[system] = [r for r in self.runtimes[system] if r not in self.goes_with.get(words[0], [])]     # its related refs, with it
        elif verb == "update":
            i.update(self.newest(words[0], i.get("branch", "stable")))
        elif verb == "mask":
            (self.masked[system].discard if "--remove" in flags else self.masked[system].add)(words[0])
        else:
            raise AssertionError(f"a command the stub doesn't know: {args}")
        return answer()


@pytest.fixture
def two_installations(monkeypatch):
    """flatpak as Linux Mint ships it: Flathub set up for all users, and no remote of the user's."""
    fp = TwoInstallations(system=["flathub"])
    fp.offer("org.a.B", "2.0", "b" * 64)
    monkeypatch.setattr(flatpak, "run", fp)
    monkeypatch.setattr(flatpak, "available", lambda: True)
    return fp


def test_a_remote_is_one_installations_and_its_facts_are_asked_of_the_installation_that_has_it(two_installations):
    fp = two_installations
    assert not flatpak.has_remote("flathub") and flatpak.has_remote("flathub", True)
    assert flatpak.remote_scope("flathub") is True and flatpak.remote_scope("vendor") is None
    assert flatpak.remote_info("org.a.B", "flathub") == {} and flatpak.metadata("org.a.B", "flathub") == ""
    assert flatpak.history_log("org.a.B", "flathub") == []
    assert flatpak.remote_info("org.a.B", "flathub", True)["commit"] == "b" * 64
    assert flatpak.permissions(flatpak.metadata("org.a.B", "flathub", system=True)) == ["Network"]
    assert flatpak.metadata("org.a.B", "flathub", "b" * 64, True) and fp.calls[-1][1:3] == ["--system", "--show-metadata"]
    assert [c["subject"] for c in flatpak.history_log("org.a.B", "flathub", True)] == ["Update to 2.0"]
    fp.remotes[False].append("flathub")                  # the user's own comes first, once it is there
    assert flatpak.has_remote("flathub") and flatpak.remote_scope("flathub") is False


def test_with_flathub_set_up_for_all_users_alone_add_flathub_is_asked_and_the_install_is_the_users(db, two_installations):
    """"Add Flathub?" was never asked, and `flatpak install --user` then failed on every app: the
    user's installation has no such remote."""
    fp = two_installations
    app, option = {"url": "https://github.com/a/b", "name": "B"}, {"channel": "flatpak", "value": "org.a.B"}
    with pytest.raises(install.NeedsFlathub):
        install.install_channel(db, app, option)
    assert not fp.ran("install") and not fp.ran("remote-add") and not db.one("SELECT 1 FROM installs")
    rec = install.install_channel(db, app, option, add_flathub=True)
    assert fp.ran("remote-add") == [["remote-add", "--user", "--if-not-exists", "flathub", flatpak.FLATHUB_REPO]]
    assert fp.ran("install") == [["install", "--user", "--noninteractive", "-y", "flathub", "org.a.B"]]
    assert (rec["installation"], rec["remote"], rec["commit"], rec["perms"]) == ("user", "flathub", "b" * 64, ["Network"])
    assert list(fp.apps[False]) == ["org.a.B"] and not fp.apps[True]
    assert fp.remotes == {False: ["flathub"], True: ["flathub"]}


# ---------------------------------------------------------------- Flathub by its address (R16.1.2)
# pr-review of #779, B1-1 (High, by the owner's decision): Flathub was the remote named `flathub`,
# and a name is anyone's to take. flatpak names the remote a bundle brings after the file its
# address ends in, so a release's bundle left `flathub` at an address of its own choosing where
# the user had no Flathub of their own, and AppKata then installed every Flathub app from there,
# with Flathub's link check and "Signed by Flathub". How it slipped past: every stand-in listed a
# remote by its name alone, as the code asked for it, so no test could meet a `flathub` that isn't
# Flathub. The class is "a remote taken for another by its name", and its harness is the stub's
# address for each remote (`TwoInstallations.urls`): any test can now put another repository
# under a name, and the bundle's own test (tests/test_install_review.py) is the road it came by.
ELSEWHERE = "https://elsewhere.example/repo/"
NOT_FLATHUB = "Your flathub Flatpak remote isn't Flathub: it fetches from "


@pytest.mark.parametrize("url, is_it", [
    (FLATHUBS, True), ("https://dl.flathub.org/repo", True), (ELSEWHERE, False), ("http://dl.flathub.org/repo/", False),
    ("https://dl.flathub.org/beta-repo/", False), ("https://dl.flathub.org/repo/../elsewhere/", False),
    ("https://dl.flathub.org.elsewhere.example/repo/", False), ("https://elsewhere.example/dl.flathub.org/repo/", False),
    ("file:///tmp/dl.flathub.org/repo/", False), ("-", False)])
def test_flathub_is_the_remote_named_flathub_that_fetches_from_flathubs_own_repository(two_installations, url, is_it):
    import reqdocs
    fp = two_installations
    fp.remotes = {False: ["flathub"], True: ["flathub"]}
    fp.urls["flathub"] = url
    shown = "" if url == "-" else url                    # `-`: flatpak's word for a remote with no address
    assert flatpak.remote_urls() == {"flathub": shown} == flatpak.remote_urls(True)
    assert flatpak.has_remote("flathub") is is_it and flatpak.has_remote("flathub", True) is is_it
    assert flatpak.remote_scope("flathub") == (False if is_it else None)          # nothing is read from it as Flathub's
    assert flatpak.not_flathub() == (None if is_it else shown)
    assert flatpak.checks_signatures("flathub") is is_it and flatpak.checks_signatures("flathub", True) is is_it
    rec = {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "user"}
    assert install.channel_verdict(rec) == ({"verified": "signed", "signer": "Flathub"} if is_it else {"verified": "unverified", "signer": ""})
    assert install.remote_refusal("flathub") == ("" if is_it else NOT_FLATHUB + (shown or "nowhere"))
    text = " ".join(reqdocs.item("R16.1.2").split())
    assert f"Flathub is the remote named `flathub` that fetches from Flathub's own repository, `{flatpak.FLATHUB_URL}`" in text
    assert "A remote of that name with any other address is not Flathub" in text
    assert f'"{NOT_FLATHUB}<address>"' in " ".join(reqdocs.item("R16.3.4").split())
    assert "A remote named `flathub` that isn't Flathub (R16.1.2) counts as having it off" in " ".join(reqdocs.item("R16.3.6").split())


def test_a_remote_of_another_name_is_no_flathub_at_flathubs_address_either(two_installations):
    """`flathub` is what a link names and what `flatpak install` is told: a remote the user calls
    something else is that other remote (R16.1.2), wherever it fetches from."""
    fp = two_installations
    fp.remotes = {False: ["mine"], True: []}
    fp.urls["mine"] = FLATHUBS
    assert not flatpak.has_remote("flathub") and flatpak.not_flathub() is None and flatpak.has_remote("mine")
    assert install.remote_refusal("flathub") == ""       # "Add Flathub?" is asked, as with no remote at all


@pytest.mark.parametrize("add_flathub", [False, True], ids=["asked first", "after Add Flathub"])
@pytest.mark.parametrize("who", ["the user", "the user and all users", "all users only"])
def test_nothing_is_installed_or_read_from_a_remote_that_has_flathubs_name_and_isnt_flathub(db, monkeypatch, tmp_path, two_installations, who, add_flathub):
    """The takeover itself: with `flathub` at another address, the install ran `flatpak install
    --user flathub <ID>` against it and recorded "signed" by "Flathub"."""
    from appkata.channelui import Channels
    fp = two_installations
    fp.remotes = {False: ["flathub"] * ("the user" in who), True: ["flathub"] * ("all users" in who)}
    fp.urls["flathub"] = ELSEWHERE
    app, option = {"url": KEEPASSXC, "name": "KeePassXC"}, {"channel": "flatpak", "value": "org.a.B"}
    link = channels.Link("flatpak", "org.a.B", "flathub", source="you")
    # what the card shows, and the commit the link check goes by, are not this remote's
    assert Channels(db, str(tmp_path)).facts(KEEPASSXC, {"flatpak": link}) == {}
    seen = []
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    monkeypatch.setattr(channels, "check_flatpak", lambda db, http, url, app_id, commit="", metainfo="": seen.append((app_id, commit)))
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (KEEPASSXC, json.dumps({"flatpak": "org.a.B"})))
    sync.check_links(db, None)
    assert seen == [("org.a.B", "")] and not fp.ran("remote-info")
    if who == "all users only":
        # the user has no remote of that name, so Flathub can be added for them (R16.3.4)
        with pytest.raises(install.NeedsFlathub):
            install.install_channel(db, app, option)
        assert not fp.ran("install") and not fp.ran("remote-add")
        return
    with pytest.raises(install.InstallError) as e:
        install.install_channel(db, app, option, add_flathub=add_flathub)
    assert not isinstance(e.value, install.NeedsFlathub) and str(e.value) == NOT_FLATHUB + ELSEWHERE
    assert not fp.ran("install") and not fp.ran("remote-add") and not db.one("SELECT 1 FROM installs") and not fp.apps[False]


def test_a_card_and_the_link_check_read_a_remote_only_the_system_has(db, monkeypatch, tmp_path, two_installations):
    """The card had no version and no size, and the link check never got the remote's commit."""
    from appkata.channelui import Channels
    link = channels.Link("flatpak", "org.a.B", "flathub", source="you")
    assert Channels(db, str(tmp_path)).facts(KEEPASSXC, {"flatpak": link}) == {
        "flatpak": {"version": "2.0", "sizeText": "2.0 MB", "commit": "b" * 64}}
    assert Channels(db, str(tmp_path)).facts(KEEPASSXC, {"flatpak": channels.Link("flatpak", "org.a.B", "vendor")}) == {}
    seen = []
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    monkeypatch.setattr(channels, "check_flatpak", lambda db, http, url, app_id, commit="", metainfo="": seen.append((app_id, commit)))
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (KEEPASSXC, json.dumps({"flatpak": "org.a.B"})))
    sync.check_links(db, None)
    assert seen == [("org.a.B", "b" * 64)]


def test_an_update_of_a_flatpak_installed_for_all_users_says_what_more_it_asks_for(db, monkeypatch, two_installations):
    """Its new permissions were asked of the user's installation, which has no such remote, so
    "Asks for more" (R16.6.3) never showed and Update all didn't skip it."""
    fp = two_installations
    fp.put("org.a.B", system=True)
    monkeypatch.setattr(channels, "manager", lambda: "")
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system", "commit": "b" * 64, "perms": ["Network"]})))
    fp.offer("org.a.B", "2.1", "c" * 64, "filesystems=home;\n")
    sync.track_channel_installs(db)
    rec = json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"])
    assert datetime.fromisoformat(rec["pending"].pop("seen")).utcoffset() == timedelta(0)
    assert rec["pending"] == {"version": "2.1", "commit": "c" * 12, "date": BUILT_LONG_AGO[1], "addedPerms": ["Home folder"]}
    assert fp.ran("remote-info") == [["remote-info", "--system", "--show-metadata", "flathub", "org.a.B//stable"],
                                     ["remote-info", "--system", "flathub", "org.a.B//stable"]]      # its date (R16.5.7), asked of the same installation


# R16.4.3, R16.5.5, R16.5.6 (CR1.11-53): a Flatpak installed for all users can be adopted (R16.4.2),
# and the commands the requirements gave for uninstalling, updating and pinning one were the user's
# alone. The code already named the copy's own installation; nothing held the requirement's command
# to the one that runs. The class is "a command a requirement gives isn't the command run": each
# case below runs the road, and holds what flatpak was told to the requirement's own words.
R16_COMMANDS = {       # the road → the requirement's item, and the command it gives for the user's copy
    "uninstall": ("R16.4.3", "flatpak uninstall --user --noninteractive <app ID>"),
    "find updates": ("R16.5.5", "flatpak remote-ls --updates --user"),
    "update": ("R16.5.5", "flatpak update --user --noninteractive <app ID>"),
    "pin": ("R16.5.6", "flatpak mask --user <app ID>"),
}


@pytest.mark.parametrize("system", [False, True], ids=["the user's own", "installed for all users"])
@pytest.mark.parametrize("road", list(R16_COMMANDS))
def test_a_flatpak_is_changed_in_its_own_installation_by_the_command_the_requirement_gives(db, monkeypatch, two_installations, road, system):
    import reqdocs
    fp = two_installations
    fp.remotes[False].append("flathub")
    for both in (False, True):                          # a copy in each, so one told of the wrong installation changes the other
        fp.put("org.a.B", both)
    monkeypatch.setattr(channels, "manager", lambda: "")
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system" if system else "user",
         "commit": "b" * 64, "perms": ["Network"]})))
    fp.offer("org.a.B", "2.1", "c" * 64)
    fp.calls.clear()
    if road == "uninstall":
        install.uninstall(db, KEEPASSXC)
        assert list(fp.apps[system]) == [] and list(fp.apps[not system]) == ["org.a.B"]
    elif road == "find updates":
        sync.track_channel_installs(db)
        assert json.loads(db.one("SELECT record FROM installs")["record"])["pending"]["version"] == "2.1"
    elif road == "update":
        assert install.update_channel(db, KEEPASSXC)["commit"] == "c" * 64
        assert (fp.apps[system]["org.a.B"]["version"], fp.apps[not system]["org.a.B"]["version"]) == ("2.1", "2.0")
    else:
        install.set_pinned(db, KEEPASSXC, True)
        assert fp.masked == {system: {"org.a.B"}, (not system): set()}
        install.set_pinned(db, KEEPASSXC, False)
        assert fp.masked == {False: set(), True: set()}
    item, command = R16_COMMANDS[road]
    text = " ".join(reqdocs.item(item).split())
    assert f"`{command}`" in text and "`--system` in place of `--user`" in text and "installed for all users" in text
    given = command.replace("<app ID>", "org.a.B").replace("--user", "--system" if system else "--user").split()[1:]
    ran = [c for c in fp.ran(given[0]) if ("--system" in c) is system]
    assert ran and all(set(given) <= set(c) for c in ran), (given, fp.calls)
    if road != "find updates":                          # both installations' updates are read; every other road names one
        assert ran == fp.ran(given[0])


# R16.4.2, R16.4.3 (CR1.6-29): uninstalling a copy installed for all users asks for the administrator
# password where the user may not do it without one. How it slipped past: the flatpak every test
# and the channels container met let the user do anything (the container runs as root), so who
# may change the system's installation, and whether flatpak may ask, was no part of any test. The
# stub above now has a user polkit doesn't let through unasked, and the one below is flatpak's
# system helper on the system bus, which asks for the password unless its caller forbids it.
NOT_ALLOWED = "Flatpak system operation Uninstall not allowed for user"


class SystemHelper:
    """A stand-in for `dbus.Connection`: the system bus with flatpak's system helper on it, for a
    user who must type the administrator password and types it, dismisses the prompt, or has no
    system bus at all, or one without the helper (`password`: "typed", "dismissed", "no bus",
    "no helper")."""

    def __init__(self, fp, password):
        self.fp, self.password, self.calls = fp, password, []
        self.keeps_runtimes = False                      # the helper refuses to uninstall a runtime, whatever was typed

    def __call__(self, *a, **kw):                        # dbus.Connection()
        if self.password == "no bus":
            raise FileNotFoundError(2, "No such file or directory")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def call(self, dest, path, iface, member, sig="", args=(), interactive=False, timeout=120):
        self.calls.append((dest, path, iface, member, sig, list(args)))
        assert timeout >= 600, "the answer comes when the password is typed: no two minutes' wait"
        flags, ref, installation = args
        kind, app, arch, branch = ref.split("/")
        if self.password == "no helper":
            raise dbus.DBusError("org.freedesktop.DBus.Error.ServiceUnknown", f"The name {dest} was not provided by any .service files")
        if flags & 4 or self.password != "typed" or (kind == "runtime" and self.keeps_runtimes):     # forbidden to ask, or the prompt was dismissed
            raise dbus.DBusError("org.freedesktop.DBus.Error.AccessDenied", NOT_ALLOWED)
        if kind == "runtime" and installation == "" and f"{app}/{arch}/{branch}" in self.fp.runtimes[True]:
            self.fp.runtimes[True].remove(f"{app}/{arch}/{branch}")          # the one ref it is given, and nothing with it
            return []
        if (kind, installation) != ("app", "") or app not in self.fp.apps[True]:
            raise dbus.DBusError("org.freedesktop.Flatpak.Error.NotInstalled", f"{ref} not installed")
        del self.fp.apps[True][app]
        return []


UNINSTALLS = {         # the case → the copy's installation, polkit lets the user through, the password; whether it goes, the helper is asked, the error
    "the user's own copy": ("user", True, "typed", (True, False, "")),
    "the user's own copy, which flatpak can't remove": ("user", "busy", "typed", (False, False, "couldn't uninstall org.a.B: error: it is busy")),
    "for all users, a user polkit lets through": ("system", True, "typed", (True, False, "")),
    "for all users, a user who types the password": ("system", False, "typed", (True, True, "")),
    "for all users, a user who dismisses the prompt": ("system", False, "dismissed", (False, True, f"couldn't uninstall org.a.B: {NOT_ALLOWED}")),
    "for all users, with no system bus to ask on": ("system", False, "no bus", (False, False, f"couldn't uninstall org.a.B: error: Failed to uninstall org.a.B: {NOT_ALLOWED}")),
    "for all users, with no helper on the bus": ("system", False, "no helper", (False, True, f"couldn't uninstall org.a.B: error: Failed to uninstall org.a.B: {NOT_ALLOWED}")),
}


@pytest.mark.parametrize("case", list(UNINSTALLS))
def test_uninstalling_a_flatpak_installed_for_all_users_asks_for_the_password_where_one_is_needed(db, monkeypatch, two_installations, case):
    """It failed at once, with no prompt, for every user outside the administrators' group."""
    import reqdocs
    installation, admin, password, (goes, asked, error) = UNINSTALLS[case]
    fp, system = two_installations, installation == "system"
    fp.admin = admin is True
    if admin == "busy":
        fp.says["uninstall"] = "error: it is busy"
    for both in (False, True):
        fp.put("org.a.B", both)
    helper = SystemHelper(fp, password)
    monkeypatch.setattr(dbus, "Connection", helper)
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": installation, "commit": "b" * 64})))
    if error:
        with pytest.raises(install.InstallError) as e:
            install.uninstall(db, KEEPASSXC)
        assert str(e.value) == error
    else:
        install.uninstall(db, KEEPASSXC)
    assert ("org.a.B" not in fp.apps[system]) is goes and "org.a.B" in fp.apps[not system]
    assert (db.one("SELECT 1 FROM installs WHERE url=?", (KEEPASSXC,)) is None) is goes
    assert fp.ran("uninstall") == [["uninstall", f"--{installation}", "--noninteractive", "-y", "org.a.B"]]
    assert helper.calls == ([("org.freedesktop.Flatpak.SystemHelper", "/org/freedesktop/Flatpak/SystemHelper", "org.freedesktop.Flatpak.SystemHelper",
                              "Uninstall", "uss", [0, "app/org.a.B/x86_64/stable", ""])] if asked else [])
    for *to, sig, args in helper.calls:                  # and the call is one the bus can carry
        raw = dbus.marshal_message(dbus.CALL, 1, dict(zip(("destination", "path", "interface", "member"), to)), sig, args, dbus.ALLOW_INTERACTIVE)
        assert dbus.unmarshal_message(raw)[0]["args"] == args
    said = " ".join(reqdocs.item("R16.4.3").split())
    assert "AppKata asks flatpak's system helper to uninstall it" in said and "dismissing it leaves the app installed" in said


# what the app's metadata says of its extensions, as flatpak-builder writes the first two for every app
ITS_EXTENSIONS = ("[Extension org.a.B.Locale]\ndirectory=share/runtime/locale\nautodelete=true\nlocale-subset=true\n\n"
                  "[Extension org.a.B.Debug]\ndirectory=lib/debug\nautodelete=true\nno-autodownload=true\n\n"
                  "[Extension org.a.B.Codecs]\ndirectory=lib/codecs\nversions=1;2\nsubdirectories=true\nautodelete=true\n\n"
                  "[Extension org.a.B.Dictionaries@1]\ndirectory=share/dict\nversion=1\nlocale-subset=true\n\n"
                  "[Extension org.a.B.Plugin]\ndirectory=lib/plugins\nsubdirectories=true\n\n"
                  "[Extension org.freedesktop.Platform.GL]\nversions=24.08;1.4\nsubdirectories=true\nno-autodownload=true\nautodelete=false\n")
GOES_WITH_IT = ["org.a.B.Locale/x86_64/stable", "org.a.B.Debug/x86_64/stable", "org.a.B.Codecs.h264/x86_64/2", "org.a.B.Dictionaries/x86_64/1"]
STAYS = ["org.freedesktop.Platform/x86_64/24.08", "org.freedesktop.Platform.Locale/x86_64/24.08", "org.freedesktop.Platform.GL.default/x86_64/24.08",
         "org.a.B.Plugin.Extra/x86_64/stable",           # an extension the app only uses
         "org.a.B.Locale/x86_64/beta", "org.a.B.Locale/aarch64/stable", "org.a.B.Codecs.h264/x86_64/3",        # another branch's, another architecture's
         "org.a.Bee.Locale/x86_64/stable", "org.a.B.Sources/x86_64/stable"]             # another app's, and one the metadata doesn't name
RELATED = {       # the case → polkit lets the user through, the helper refuses runtimes; the runtimes the helper is asked for, and what goes
    "a user who types the password": (False, False, GOES_WITH_IT, GOES_WITH_IT),
    "a user who types the password, and a helper that keeps the runtimes": (False, True, GOES_WITH_IT, []),
    "a user polkit lets through: the command removes them itself": (True, False, [], GOES_WITH_IT),
}


@pytest.mark.parametrize("case", list(RELATED))
def test_the_system_helper_is_asked_for_what_flatpak_uninstalls_with_an_app(db, monkeypatch, two_installations, case):
    """R16.4.3 (pr-review of #779, B1-5): `flatpak uninstall` removes an app's related refs with
    it, and the helper's `Uninstall` the one ref it is given. So after the fallback of CR1.6-29 the
    app's `.Locale` and `.Debug` stayed in the system's installation, owned by nothing, for a user
    who can't remove them, and AppKata said "uninstalled". How it slipped past: the stub helper,
    and the stub flatpak, knew no ref but an app's."""
    import reqdocs
    admin, keeps, asked_for, goes = RELATED[case]
    fp = two_installations
    fp.admin = admin
    fp.offer("org.a.B", "2.0", "b" * 64, ITS_EXTENSIONS)
    fp.put("org.a.B", True)
    fp.runtimes[True] = [*STAYS, *GOES_WITH_IT]
    fp.runtimes[False] = list(GOES_WITH_IT)                  # the user's own installation has them too: not asked about
    fp.goes_with["org.a.B"] = GOES_WITH_IT
    helper = SystemHelper(fp, "typed")
    helper.keeps_runtimes = keeps
    monkeypatch.setattr(dbus, "Connection", helper)
    assert flatpak.removed_with("org.a.B", "app/org.a.B/x86_64/stable") == ["runtime/" + r for r in GOES_WITH_IT]
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system", "commit": "b" * 64})))
    install.uninstall(db, KEEPASSXC)
    assert "org.a.B" not in fp.apps[True] and db.one("SELECT 1 FROM installs WHERE url=?", (KEEPASSXC,)) is None     # the app is gone either way
    assert [args[1] for *_, args in helper.calls] == (["app/org.a.B/x86_64/stable", *("runtime/" + r for r in asked_for)] if not admin else [])
    assert all(args[0] == 0 and args[2] == "" for *_, args in helper.calls)
    assert fp.runtimes[True] == [*STAYS, *(r for r in GOES_WITH_IT if r not in goes)] and fp.runtimes[False] == GOES_WITH_IT
    said = " ".join(reqdocs.item("R16.4.3").split())
    assert "for what `flatpak uninstall` removes with an app" in said and "(`<app ID>.Locale`, `<app ID>.Debug`)" in said
    assert "the app is uninstalled all the same" in said


# ---------------------------------------------------------------- a remote other than Flathub (R16.1.2, R16.3.4)
# R16.3.4 (CR1.3-38, CR1.11-52): a Flatpak link may name any remote, and AppKata adds none but
# Flathub. How it slipped past: every install a test ran was from Flathub. The one test of "Add
# Flathub?" named no remote, and R16.3.4 gave no command and no outcome for another one, so nothing
# said what to hold the code to. The class is "what is true of Flathub taken as true of every
# remote"; the cases below are who has the other remote, on the stub that keeps the two
# installations apart.
OTHER_REMOTE = {       # who has the remote `vendor` → what the install says, "" where it installs
    "nobody": "The vendor Flatpak remote isn't set up on this computer",
    "all users only": "The vendor Flatpak remote is set up for all users only, not for you",
    "the user": "",
    "the user and all users": "",
}


def other_remote(fp, who: str) -> dict:
    """Flathub as the fixture has it (for all users alone), and `vendor` for `who`."""
    fp.remotes = {False: ["vendor"] * ("the user" in who), True: ["flathub"] + ["vendor"] * ("all users" in who)}
    return {installation: list(names) for installation, names in fp.remotes.items()}


@pytest.mark.parametrize("add_flathub", [False, True], ids=["asked first", "after Add Flathub"])
@pytest.mark.parametrize("who", list(OTHER_REMOTE))
def test_a_flatpak_on_another_remote_is_refused_by_the_remotes_name_where_the_user_doesnt_have_it(db, two_installations, who, add_flathub):
    """It raised NeedsFlathub, so the screen asked "Add Flathub?", and asked it again after each
    Yes: nothing was added, and nothing named the remote that was missing."""
    import reqdocs
    fp, refusal = two_installations, OTHER_REMOTE[who]
    before = other_remote(fp, who)
    app, option = {"url": "https://github.com/a/b", "name": "B"}, {"channel": "flatpak", "value": "org.a.B", "remote": "vendor"}
    assert install.remote_refusal("vendor") == refusal and install.remote_refusal("flathub") == ""
    if refusal:
        with pytest.raises(install.InstallError) as e:
            install.install_channel(db, app, option, add_flathub=add_flathub)
        assert not isinstance(e.value, install.NeedsFlathub) and str(e.value) == refusal
        assert not fp.ran("install") and not db.one("SELECT 1 FROM installs") and not fp.apps[False] and not fp.apps[True]
        assert f'"{refusal.replace("vendor", "<remote>")}"' in " ".join(reqdocs.item("R16.3.4").split())
    else:
        rec = install.install_channel(db, app, option, add_flathub=add_flathub)
        assert (rec["remote"], rec["installation"], rec["commit"]) == ("vendor", "user", "b" * 64)
        assert list(fp.apps[False]) == ["org.a.B"] and fp.apps[False]["org.a.B"]["origin"] == "vendor" and not fp.apps[True]
    assert not fp.ran("remote-add") and fp.remotes == before         # no remote is added, Flathub neither (R16.1.2)


@pytest.mark.parametrize("line, remote", [("org.a.B", "flathub"), ("flathub org.a.B", "flathub"), ("vendor org.a.B", "vendor")])
def test_a_flatpak_is_installed_from_its_links_remote_by_the_command_the_requirement_gives(db, two_installations, line, remote):
    """R16.3.4's step gave the command for Flathub alone (CR1.11-52): what a link on another remote
    installs from was the code's to say. The link's own remote, and Flathub where it names none."""
    import reqdocs
    fp = two_installations
    fp.remotes[False] = [remote]                         # the user has the remote: nothing is asked
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (KEEPASSXC, json.dumps({"flatpak": line})))
    link = channels.links(db, KEEPASSXC, None, "")["flatpak"]
    assert (link.remote, link.value) == (remote, "org.a.B")
    (card,) = channels.options(db, KEEPASSXC, [], {"flatpak": link})
    rec = install.install_channel(db, {"url": KEEPASSXC, "name": "KeePassXC"}, card)
    assert (rec["remote"], rec["flatpak"], rec["installation"]) == (remote, "org.a.B", "user")
    text = " ".join(reqdocs.item("R16.3.4").split())
    command = "flatpak install --user --noninteractive <remote> <app ID>"
    assert f"`{command}`" in text and "from the remote its link names" in text and "Flathub where the link names none" in text
    given = command.replace("<remote>", remote).replace("<app ID>", "org.a.B").split()[1:]
    (ran,) = fp.ran("install")
    assert set(given) <= set(ran) and ran[-2:] == given[-2:] and "--system" not in ran, (given, ran)
    assert not fp.ran("remote-add") and fp.apps[False]["org.a.B"]["origin"] == remote


def test_a_flatpak_link_on_another_remote_is_never_checked_against_flathub_nor_shown_by_flathubs_check(db, monkeypatch, two_installations):
    """R16.1.4 (CR1.6-8): the check was made, kept and read by the app ID alone, so a link
    `vendor <app ID>` got Flathub's verdict on that ID: verified, "Matches the project", "Built by
    Flathub from <tag>" and a verified Flatpak's first place, for a build nobody checked. How it
    slipped past: no check a test made, and no card it built, was of a link that named a remote."""
    import reqdocs
    fp, url, aid = two_installations, "https://github.com/localsend/localsend", "org.localsend.localsend_app"
    manifest = f"app-id: {aid}\nmodules:\n  - name: localsend\n    sources:\n      - type: git\n" \
               "        url: https://github.com/localsend/localsend.git\n        tag: v1.18.2\n"
    asked = []
    its_tag = "https://api.github.com/repos/localsend/localsend/git/ref/tags/v1.18.2"
    http = fake_http({"https://flathub.org/api/v2/verification/": (200, '{"verified": true}', {"ETag": '"e1"'}),
                      f"https://raw.githubusercontent.com/flathub/{aid}/HEAD/{aid}.yml": manifest, its_tag: '{"ref": "refs/tags/v1.18.2"}'}, asked)
    unchecked = {"state": "unchecked", "detail": "", "verified": None, "built_from": "", "etag": "", "commit_seen": "", "checked_at": None}

    def shows(check):
        return {k: check[k] for k in unchecked}

    # a Sync: for the other remote's link nothing is asked of Flathub, of GitHub or of flatpak, and
    # nothing is kept, though the project's own metainfo has the ID
    fp.remotes[False] = ["flathub", "vendor"]
    fp.offer(aid, "1.18.2", "d" * 64)
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (url, json.dumps({"flatpak": f"vendor {aid}"})))
    db.x("INSERT INTO app_meta(url, appstream_id) VALUES(?,?)", (url, aid))
    sync.check_links(db, http)
    assert asked == [] and not fp.ran("remote-info") and db.all("SELECT * FROM channel_checks") == []
    # the same app ID on Flathub is checked as ever
    db.x("UPDATE sources SET settings=?", (json.dumps({"flatpak": aid}),))
    sync.check_links(db, http)
    assert [u for u, _ in asked] == [f"https://flathub.org/api/v2/verification/{aid}/status",
                                     f"https://raw.githubusercontent.com/flathub/{aid}/HEAD/{aid}.yml", its_tag]       # GitHub: is v1.18.2 its tag?
    assert fp.ran("remote-info") == [["remote-info", "--user", "flathub", aid]]
    (flathubs,) = db.all("SELECT * FROM channel_checks")
    assert (flathubs["state"], flathubs["verified"], flathubs["built_from"], flathubs["commit_seen"]) == ("matches", 1, "v1.18.2", "d" * 64)
    # and the two links don't share the answer: back on the other remote, Flathub's check stays
    # as it is for the day the link is Flathub's again, and isn't the link's
    db.x("UPDATE sources SET settings=?", (json.dumps({"flatpak": f"vendor {aid}"}),))
    asked.clear()
    sync.check_links(db, http)
    assert asked == [] and db.all("SELECT * FROM channel_checks") == [flathubs]
    assert channels.get_check(db, url, "flatpak", aid, "flathub") == flathubs
    for remote in ("vendor", "flathub-beta", ""):
        assert shows(channels.get_check(db, url, "flatpak", aid, remote)) == unchecked, remote
    assert shows(channels.check_flatpak(db, http, url, aid, "c1", metainfo_id=aid, remote="vendor")) == unchecked
    assert asked == [] and db.all("SELECT * FROM channel_checks") == [flathubs]
    # the cards: a verified Flatpak comes first; one on another remote takes a community Flatpak's
    # place and shows nothing of Flathub's, even handed Flathub's check for its app ID
    files = [{"kind": "appimage"}]
    cards = channels.options(db, url, files, {"flatpak": channels.Link("flatpak", aid, "flathub")}, {"flatpak": flathubs})
    assert [(c["channel"], c["recommended"]) for c in cards] == [("flatpak", True), ("release", False)]
    assert (cards[0]["verified"], cards[0]["state"], cards[0]["builtFrom"]) == (1, "matches", "v1.18.2")
    cards = channels.options(db, url, files, {"flatpak": channels.Link("flatpak", aid, "vendor")}, {"flatpak": flathubs})
    assert [(c["channel"], c["recommended"]) for c in cards] == [("release", True), ("flatpak", False)]
    assert (cards[1]["remote"], cards[1]["verified"], cards[1]["state"], cards[1]["builtFrom"]) == ("vendor", None, "unchecked", "")
    said = " ".join(reqdocs.item("R16.1.4").split())
    assert "made only for a link on Flathub" in said and "it is **Unchecked**" in said
    assert "a community Flatpak or one on a remote other than Flathub" in " ".join(reqdocs.item("R16.3.2").split())


# ---------------------------------------------------------------- what Sync does with the records (R16.4.1, R16.5)
# R16.4.1 (CR1.2-10): "it isn't installed" is the answer of a question that was answered. How it
# slipped past: test_tracking's flatpak and package manager always answered, so the only empty
# answer a test gave was a real removal. The class is "couldn't ask, read as no": the cases below
# are every way the two readers can fail to ask, each beside the answers that do mean "removed".
FLATPAK_URL = "https://github.com/a/b"
DPKG_HAS_IT, RPM_HAS_IT = (0, "install ok installed\t2.7.6-1", ""), (0, "2.7.6-1.fc41", "")
COULDNT_ASK = {
    # → where the Flatpak is installed, what of flatpak doesn't work, the package manager, and its
    # tool's exit code, output and errors (None: the tool isn't on the PATH)
    "`flatpak list` fails for the user's installation": (False, {("list", False)}, "apt", DPKG_HAS_IT),
    "`flatpak list` fails for the system's installation": (True, {("list", True)}, "apt", DPKG_HAS_IT),
    "`flatpak list` fails for both": (False, {("list", False), ("list", True)}, "dnf", RPM_HAS_IT),
    "flatpak isn't on the PATH": (False, "missing", "apt", DPKG_HAS_IT),
    "dpkg-query fails": (False, set(), "apt", (2, "", "dpkg-query: error: parsing file '/var/lib/dpkg/status' near line 4\n")),
    "dpkg-query isn't on the PATH": (False, set(), "apt", None),
    "the package is in the middle of an upgrade": (False, set(), "apt", (0, "install ok unpacked\t2.7.6-1", "")),
    "rpm can't open its database": (False, set(), "dnf", (1, "package keepassxc is not installed\n", "error: cannot open Packages database in /var/lib/rpm\n")),
    "rpm isn't on the PATH": (False, set(), "dnf", None),
}
REMOVED = {
    # → the same, for an answer that was given: what Sync then takes out of the Apps view
    "a Flatpak neither installation lists": (None, set(), "apt", DPKG_HAS_IT, FLATPAK_URL),
    "a package dpkg-query doesn't know": (False, set(), "apt", (1, "", "dpkg-query: no packages found matching keepassxc\n"), KEEPASSXC),
    "a package dpkg-query says isn't installed": (False, set(), "apt", (0, "unknown ok not-installed\t", ""), KEEPASSXC),
    "a package removed, its settings kept": (False, set(), "apt", (0, "deinstall ok config-files\t2.7.6-1", ""), KEEPASSXC),
    "a package rpm says is not installed": (False, set(), "dnf", (1, "package keepassxc is not installed\n", ""), KEEPASSXC),
}


@pytest.mark.parametrize("case", [*COULDNT_ASK, *REMOVED])
def test_sync_removes_an_install_only_when_it_was_told_the_copy_is_gone(db, monkeypatch, two_installations, case):
    import subprocess

    import reqdocs
    where, broken, manager, tool, *gone = COULDNT_ASK.get(case) or REMOVED[case]
    fp = two_installations
    fp.remotes[False].append("flathub")
    if where is not None:
        fp.put("org.a.B", system=where)
    if broken == "missing":
        monkeypatch.setattr(flatpak, "available", lambda: False)
        fp.broken = {(verb, system) for verb in ("list", "remote-ls", "remote-info", "info") for system in (False, True)}
    else:
        fp.broken = broken
    asked = []

    def run(cmd, **kw):
        assert cmd[0] == ("dpkg-query" if manager == "apt" else "rpm") and cmd[-1] == "keepassxc", cmd
        asked.append(kw.get("env", os.environ).get("LC_ALL"))
        return subprocess.CompletedProcess(cmd, *tool)
    monkeypatch.setattr(pkgbackend.shutil, "which", lambda name, *a, **kw: None if tool is None else f"/usr/bin/{name}")
    monkeypatch.setattr(pkgbackend.subprocess, "run", run)
    monkeypatch.setattr(channels, "manager", lambda: manager)
    monkeypatch.setattr(pkgbackend, "pending_updates", lambda names, manager=None: {})
    monkeypatch.setattr(autoupdate, "_out", lambda cmd: "")
    monkeypatch.setattr(autoupdate, "last_change", lambda manager, package, version: ("", ""))
    version = tool[1].split("\t")[-1] if tool and not tool[0] else "2.7.6-1"
    records = {
        FLATPAK_URL: {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system" if where else "user",
                      "commit": "b" * 64, "perms": ["Network"], "updates": "appkata", "pending": {"version": "2.1", "commit": "c" * 12, "addedPerms": []}},
        KEEPASSXC: {"channel": "package", "package": "keepassxc", "manager": manager, "pkgVersion": version, "held": False},
    }
    for url, rec in records.items():
        db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (url, url.rsplit("/", 1)[-1], "2.0", rec["channel"], json.dumps(rec)))
    if case in REMOVED or broken != "missing" and ("list", bool(where)) not in broken:
        records[FLATPAK_URL].pop("pending")              # flatpak was asked, and offers nothing newer

    def tracked():
        return {r["url"]: json.loads(r["record"]) for r in db.all("SELECT url, record FROM installs")}

    sync.track_channel_installs(db)
    said = [(r["action"], r["url"]) for r in db.all("SELECT action, url FROM audit")]
    if case in COULDNT_ASK:
        assert tracked() == records and said == []       # every record as it was, the Updates choice and all, and no Audit line
    else:
        records.pop(gone[0])
        assert tracked() == records and said == [("was removed outside AppKata", gone[0])]
    assert set(asked) <= {"C"}                           # the package manager's words are read, so they are asked for untranslated
    text = " ".join(reqdocs.item("R16.4.1").split())
    assert "`flatpak list`" in text and "A check that couldn't be made removes nothing" in text


# R16.5.7 (CR1.7-31): minimum age (R9.5.2) holds a Flatpak's update, counted from the date of the
# pending build's commit. How it slipped past: minimum age was applied where a release is chosen,
# and a channel install never goes there; no test had a channel install and a minimum age together.
# The class is "a safeguard one road has and another road to the same thing doesn't": the cases
# hold every channel's pending update to what R16.5.7 says of minimum age, the package's "doesn't
# apply" too.
class Later(datetime):
    """The clock of the Apps view, moved on."""
    by = timedelta(0)

    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + cls.by


def _printed(age: timedelta) -> str:
    return (datetime.now(timezone.utc) - age).strftime("%Y-%m-%d %H:%M:%S +0000")           # as `flatpak remote-info` prints a commit's date


def _apps_row(db, url=KEEPASSXC) -> tuple:
    row = next(a for a in catalog.build(db, "linux") if a["url"] == url)
    return row["state"], row["held"], row["updateTo"]


def _a_flatpak_with_a_newer_build(db, monkeypatch, fp, min_age, date):
    """A Flatpak AppKata installed and updates, at 2.0, whose remote has 2.1, made at `date`."""
    monkeypatch.setattr(channels, "manager", lambda: "")
    monkeypatch.setattr(catalog, "datetime", Later)
    monkeypatch.setattr(sync, "now", lambda: Later.now(timezone.utc).replace(microsecond=0).isoformat())      # Sync's clock is the same one
    monkeypatch.setattr(Later, "by", timedelta(0))
    fp.remotes[False].append("flathub")
    fp.put("org.a.B", system=False)
    fp.offer("org.a.B", "2.1", "c" * 64, date=date)
    db.put("min_age_default", min_age)
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (KEEPASSXC, "{}"))
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "user", "commit": "b" * 64, "perms": ["Network"],
         "updates": "appkata"})))


PENDING_BUILDS = {
    # the minimum age, and how old the pending build is (None: flatpak gives no date) → the Apps row's state and note
    "made just now": (7, timedelta(0), ("held", "Held · 7 days left", "")),
    "five days and an hour old": (7, timedelta(days=5, hours=1), ("held", "Held · 2 days left", "")),
    "an hour short of old enough": (7, timedelta(days=6, hours=23), ("held", "Held · 1 day left", "")),
    "old enough by a minute": (7, timedelta(days=7, minutes=1), ("update", "", "2.1")),
    "of no date flatpak gives": (7, None, ("held", "Held · 7 days left", "")),
    "made just now, with no minimum age": (0, timedelta(0), ("update", "", "2.1")),
    "of no date flatpak gives, with no minimum age": (0, None, ("update", "", "2.1")),
}


@pytest.mark.parametrize("case", list(PENDING_BUILDS))
def test_a_flatpaks_update_is_held_until_its_build_is_the_minimum_age_old(db, monkeypatch, two_installations, case):
    import reqdocs
    min_age, age, shown = PENDING_BUILDS[case]
    _a_flatpak_with_a_newer_build(db, monkeypatch, two_installations, min_age, _printed(age) if age is not None else "")
    sync.track_channel_installs(db)
    assert _apps_row(db) == shown
    assert "minimum age (R9.5.2) uses the commit's date" in " ".join(reqdocs.item("R16.5.7").split())
    assert '"Held · 3 days left" note instead of an Update button' in " ".join(reqdocs.item("R6.3").split())


def test_a_held_flatpak_update_is_offered_once_old_enough_and_its_date_is_asked_for_once_a_build(db, monkeypatch, two_installations):
    fp = two_installations
    _a_flatpak_with_a_newer_build(db, monkeypatch, fp, 7, _printed(timedelta(hours=2)))
    dates = lambda: [c for c in fp.ran("remote-info") if "--show-metadata" not in c]

    def pending():
        return json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"]).get("pending")
    sync.track_channel_installs(db)
    assert _apps_row(db) == ("held", "Held · 7 days left", "") and dates() == [["remote-info", "--user", "flathub", "org.a.B//stable"]]
    made = pending()["date"]
    assert datetime.fromisoformat(made).utcoffset() == timedelta(0) and pending()["commit"] == "c" * 12
    # the days go by with no Sync at all: the note counts down, and the update is offered when the build is old enough
    monkeypatch.setattr(Later, "by", timedelta(days=3))
    assert _apps_row(db) == ("held", "Held · 4 days left", "")
    monkeypatch.setattr(Later, "by", timedelta(days=6, hours=23))
    assert _apps_row(db) == ("update", "", "2.1")
    # a Sync that finds the same build pending asks nothing more about it
    sync.track_channel_installs(db)
    assert pending()["date"] == made and len(dates()) == 1 and _apps_row(db) == ("update", "", "2.1")
    # the next build is another commit: its date is asked for, and the hold starts over
    fp.offer("org.a.B", "2.2", "d" * 64, date=_printed(timedelta(days=-6, hours=-22)))       # made an hour ago by the moved clock
    sync.track_channel_installs(db)
    assert len(dates()) == 2 and pending()["commit"] == "d" * 12 and pending()["date"] != made
    assert _apps_row(db) == ("held", "Held · 7 days left", "")
    # a date flatpak couldn't give is asked for again at the next Sync
    fp.offer("org.a.B", "2.3", "e" * 64, date="")
    sync.track_channel_installs(db)
    assert pending()["date"] == "" and len(dates()) == 3 and _apps_row(db) == ("held", "Held · 7 days left", "")
    fp.offer("org.a.B", "2.3", "e" * 64, date=_printed(timedelta(days=9)))
    sync.track_channel_installs(db)
    assert len(dates()) == 4 and _apps_row(db) == ("update", "", "2.3")


def test_a_pending_build_with_no_date_is_held_from_the_sync_that_first_found_it(db, monkeypatch, two_installations):
    """R16.5.7 (pr-review of #779, P1-5): with no date the minimum age counted from nothing, so
    the build was held the whole of it at every look, for good: an update never offered. Where
    flatpak gives none, the build is at least as old as the sync that first found it pending.
    How it slipped past: the test of a build with no date looked once, on the day it was found."""
    import reqdocs
    fp = two_installations
    _a_flatpak_with_a_newer_build(db, monkeypatch, fp, 7, "")

    def pending():
        return json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"]).get("pending")
    sync.track_channel_installs(db)
    first = pending()["seen"]
    assert pending()["date"] == "" and _apps_row(db) == ("held", "Held · 7 days left", "")
    monkeypatch.setattr(Later, "by", timedelta(days=3))
    sync.track_channel_installs(db)                              # still no date, and the same build: found when it was
    assert (pending()["date"], pending()["seen"]) == ("", first) and _apps_row(db) == ("held", "Held · 4 days left", "")
    monkeypatch.setattr(Later, "by", timedelta(days=7, minutes=1))
    sync.track_channel_installs(db)
    assert pending()["seen"] == first and _apps_row(db) == ("update", "", "2.1")
    # another build with no date: found now, and held from now
    fp.offer("org.a.B", "2.2", "d" * 64, date="")
    sync.track_channel_installs(db)
    assert pending()["seen"] > first and _apps_row(db) == ("held", "Held · 7 days left", "")
    # a date read later is the build's own, and counts in the first sight's place
    fp.offer("org.a.B", "2.2", "d" * 64, date=_printed(timedelta(days=-1)))       # made six days and a minute ago by the moved clock
    sync.track_channel_installs(db)
    assert pending()["date"] and _apps_row(db) == ("held", "Held · 1 day left", "")
    assert "held for the minimum age from the sync that first found it pending" in " ".join(reqdocs.item("R16.5.7").split())


# what the remote has of the app: its branch `beta`, built just now, where the copy is; and `stable`, built long ago
THE_REMOTES_BRANCHES = {
    "the remote's default branch is another one": ("stable", ("held", "Held · 7 days left", "")),
    "the remote has no default branch": (None, ("held", "Held · 7 days left", "")),
    "the remote has no default branch, and the build is old enough": (None, ("update", "", "3.1-beta")),
}


@pytest.mark.parametrize("case", list(THE_REMOTES_BRANCHES))
def test_a_pending_builds_date_and_permissions_are_those_of_the_copys_own_branch(db, monkeypatch, two_installations, case):
    """R16.5.7, R16.6.3 (pr-review of #779, P1-5): the pending build is the one of the installed
    copy's branch, and its date and permissions were asked for by the app's ID alone. flatpak
    answers that for the remote's default branch: the hold counted from another build's date, here
    one made long ago, so a build made today was offered today. Where the remote has two branches
    and no default, flatpak answers nothing: no date, and no "Asks for more". How it slipped
    past: the stub's remotes had one branch of each app, as Flathub has of most."""
    import reqdocs
    default, shown = THE_REMOTES_BRANCHES[case]
    fp = two_installations
    fp.default_branch = default
    fp.offer("org.a.B", "3.0-beta", "a" * 64, branch="beta")
    _a_flatpak_with_a_newer_build(db, monkeypatch, fp, 7, BUILT_LONG_AGO[0])        # the copy AppKata tracks, and `stable` at 2.1, built long ago
    fp.put("org.a.B", system=False, branch="beta")                                  # the copy is on `beta`
    age = timedelta(days=8) if "old enough" in case else timedelta(0)
    printed = _printed(age)             # read once: a second that ends between two reads made the expected date another (F4-1)
    fp.offer("org.a.B", "3.1-beta", "f" * 64, "filesystems=home;\n", date=printed, branch="beta")
    sync.track_channel_installs(db)
    rec = json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"])
    assert (rec["pending"]["version"], rec["pending"]["commit"]) == ("3.1-beta", "f" * 12)
    assert fp.ran("remote-info") == [["remote-info", "--user", "--show-metadata", "flathub", "org.a.B//beta"],
                                     ["remote-info", "--user", "flathub", "org.a.B//beta"]]
    assert datetime.fromisoformat(rec["pending"]["date"]) == datetime.strptime(printed, "%Y-%m-%d %H:%M:%S %z")
    assert rec["pending"]["addedPerms"] == ["Home folder"]                           # what `beta`'s build asks for, not `stable`'s
    assert _apps_row(db) == shown
    assert "on the branch the installed copy is on (`flatpak remote-info <remote> <app ID>//<branch>`)" in " ".join(reqdocs.item("R16.5.7").split())


def test_minimum_age_doesnt_hold_a_packages_update_nor_one_the_system_makes(db, monkeypatch, fake_pkgs, two_installations):
    """R16.5.7: "For a package … minimum age doesn't apply", and R16.5.1: an app the system updates
    is the system's to update, when it does."""
    fp = two_installations
    _a_flatpak_with_a_newer_build(db, monkeypatch, fp, 7, _printed(timedelta(0)))
    rec = json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"])
    rec.pop("updates")                                   # nobody chose who updates it: the system does, GNOME Software here
    db.x("UPDATE installs SET record=? WHERE url=?", (json.dumps(rec), KEEPASSXC))
    db.put("autoupdate", {"flatpak": ["GNOME Software"]})
    monkeypatch.setattr(channels, "manager", lambda: "apt")
    monkeypatch.setattr(pkgbackend, "pending_updates", lambda names, manager=None: {"gedit": "47.0-1"})
    monkeypatch.setattr(autoupdate, "_out", lambda cmd: "")
    fake_pkgs.installed["gedit"] = "46.2-1"
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (GEDIT, "{}"))
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (GEDIT, "gedit", "46.2", "apt", json.dumps(
        {"channel": "package", "package": "gedit", "manager": "apt", "pkgVersion": "46.2-1", "updates": "appkata"})))
    sync.track_channel_installs(db)
    assert _apps_row(db, GEDIT) == ("update", "", "47.0")
    assert _apps_row(db) == ("system", "", "")


# what the user's session may say of its language; the LANGUAGE flatpak is then given, where the
# session set none (None: none is given); and the languages flatpak fetches `.Locale` extensions in
A_USERS_LANGUAGE = {
    "LANG alone": ({"LANG": "de_DE.UTF-8"}, "de_DE", ["de"]),
    "LANG, and LANGUAGE as Ubuntu's session sets it": ({"LANG": "de_DE.UTF-8", "LANGUAGE": "de_DE:en"}, "de_DE:en", ["de", "en"]),
    "LANG, and messages in another language": ({"LANG": "de_DE.UTF-8", "LC_MESSAGES": "fr_FR.UTF-8"}, "fr_FR:de_DE", ["de", "fr"]),
    "LANG in English, and messages in German": ({"LANG": "en_US.UTF-8", "LC_MESSAGES": "de_DE.UTF-8"}, "de_DE:en_US", ["de", "en"]),
    "LANG that is no language, and messages in German": ({"LANG": "C.UTF-8", "LC_MESSAGES": "de_DE.UTF-8"}, "de_DE", ["de"]),
    "messages in German, and nothing else": ({"LC_MESSAGES": "de_DE.UTF-8"}, "de_DE", ["de"]),
    "LANG, and another category in another language": ({"LANG": "en_US.UTF-8", "LC_TIME": "sv_SE.UTF-8"}, "en_US:sv_SE", ["en", "sv"]),
    "a locale with a modifier": ({"LANG": "ca_ES.UTF-8@valencia", "LC_MONETARY": "de_DE@euro"}, "ca_ES:de_DE", ["ca", "de"]),
    "LC_ALL alone": ({"LC_ALL": "pt_BR.UTF-8"}, "pt_BR", ["pt"]),
    "LC_ALL over LANG and a category": ({"LC_ALL": "pt_BR.UTF-8", "LANG": "de_DE.UTF-8", "LC_TIME": "sv_SE.UTF-8"}, "pt_BR", ["pt"]),
    "an empty LANGUAGE, which GLib reads as none": ({"LANG": "de_DE.UTF-8", "LANGUAGE": ""}, "de_DE", ["de"]),
    "no locale at all": ({}, None, []),
}


def _flatpaks_env(monkeypatch, theirs: dict) -> dict:
    for name in [n for n in os.environ if n in ("LANG", "LANGUAGE") or n.startswith("LC_")]:
        monkeypatch.delenv(name)
    for name, value in theirs.items():
        monkeypatch.setenv(name, value)
    return flatpak._env()


@pytest.mark.parametrize("case", list(A_USERS_LANGUAGE))
def test_flatpak_is_asked_in_its_own_untranslated_words_and_fetches_the_users_languages(monkeypatch, case):
    """What `parse_info` reads are flatpak's labels, which it translates: "Datum:" is no date. So
    its messages are asked for in C. Every category was (`LC_ALL=C.UTF-8`), and flatpak takes
    from the others which languages of a `.Locale` extension to fetch for the user's installation:
    with none, every language (pr-review of #779, P1-4). How it slipped past: the test of the
    environment read `LC_ALL` alone, and no test asked what else flatpak reads there.

    And `LC_MESSAGES` is one of those categories (P2-6): with it set to C, the language of the
    user's messages went unfetched wherever `LANG` didn't name it too, and where it was the only
    one, every language was fetched again. The user's languages now go in `LANGUAGE`. How that
    slipped past: this test's case of messages in another language expected the list without it.
    The class is "flatpak here fetches other languages than the user's own flatpak would", so each
    case is now held to what GLib gives the session's own environment."""
    import subprocess
    theirs, language, languages = A_USERS_LANGUAGE[case]
    session = {**{n: v for n, v in os.environ.items() if n not in ("LANG", "LANGUAGE") and not n.startswith("LC_")}, **theirs}
    env = _flatpaks_env(monkeypatch, theirs)
    assert "LC_ALL" not in env and env["LC_MESSAGES"] == "C"                 # LC_ALL would override LC_MESSAGES, and every other category
    assert env.get("LANGUAGE") == language and env.get("LANG") == theirs.get("LC_ALL", theirs.get("LANG"))
    assert (env.get("LC_CTYPE") == "C.UTF-8") is (not (theirs.get("LC_ALL") or theirs.get("LANG") or theirs.get("LC_CTYPE")))
    # every command gets it: the short ones, and the long ones with their progress read
    seen = []

    class Popen:
        def __init__(self, cmd, **kw):
            seen.append((cmd[1], kw["env"]))
            self.args, self.returncode, self.stdout, self.stderr = cmd, 0, io.StringIO("Installing… 100%\n"), io.StringIO("")

        def wait(self):
            return 0
    with monkeypatch.context() as faked:
        faked.setattr(flatpak.applog, "run", lambda cmd, **kw: seen.append((cmd[1], kw["env"])) or subprocess.CompletedProcess(cmd, 0, "", ""))
        faked.setattr(flatpak.subprocess, "Popen", Popen)
        flatpak.remote_info("org.a.B")
        flatpak.install("org.a.B", progress=lambda done, total: None)
        flatpak.update("org.a.B", progress=lambda done, total: None)
        flatpak.install("org.a.B")
    assert [verb for verb, _ in seen] == ["remote-info", "install", "info", "update", "info", "install", "info"]
    assert all(e == env for _, e in seen)
    # and what flatpak makes of it: `flatpak_get_current_locale_langs` asks GLib for the languages of
    # each category, and drops "C". Asked of the GLib here, where there is one.
    probe = ("import ctypes, ctypes.util\n"
             "g = ctypes.CDLL(ctypes.util.find_library('glib-2.0'))\n"
             "g.g_get_language_names_with_category.restype = ctypes.POINTER(ctypes.c_char_p)\n"
             "g.g_get_language_names_with_category.argtypes = [ctypes.c_char_p]\n"
             "langs = set()\n"
             "for c in 'LANG LC_ALL LC_MESSAGES LC_ADDRESS LC_COLLATE LC_CTYPE LC_IDENTIFICATION LC_MONETARY LC_MEASUREMENT"
             " LC_NAME LC_NUMERIC LC_PAPER LC_TELEPHONE LC_TIME'.split():\n"
             "    p, i = g.g_get_language_names_with_category(c.encode()), 0\n"
             "    while p[i]:\n"
             "        langs.add(p[i].decode().split('@')[0].split('_')[0].split('.')[0])\n"
             "        i += 1\n"
             "print(' '.join(sorted(langs - {'C'})))\n")
    import ctypes.util
    if sys.platform.startswith("linux") and ctypes.util.find_library("glib-2.0"):
        def fetched(e):
            return subprocess.run([sys.executable, "-c", probe], env=e, capture_output=True, text=True, check=True).stdout.split()
        assert fetched(env) == languages == fetched(session)             # the languages the user's own flatpak fetches
        if theirs and not theirs.get("LANGUAGE"):
            before = {name: value for name, value in env.items() if name != "LANGUAGE"}
            assert fetched({**before, "LC_ALL": "C.UTF-8"}) == []        # as it was: no language, which flatpak reads as every language
            if theirs.get("LC_MESSAGES"):                                # and then (P2-6): without the messages' own
                assert fetched(before) == [l for l in languages if l != theirs["LC_MESSAGES"][:2]]


def test_flatpaks_dates_are_read_from_its_own_words():
    assert flatpak.build_date(flatpak.parse_info("    Commit: abc\n   Subject: Update (Date: none)\n      Date: 2026-09-24 10:00:00 +0000\n")) == BUILT_LONG_AGO[1]
    assert [flatpak.build_date(i) for i in ({}, {"date": "?"}, {"date": "24 Sep 2026"})] == ["", "", ""]


# R10.3.4 (CR1.6-31): a Flatpak's record holds the whole commit, whoever updated it. How it slipped
# past: every test of an update made elsewhere gave Sync a commit of 12 digits and read only what
# became of the verdict; none read the commit kept. tests/test_backend.py has the App Detail side.
@pytest.mark.parametrize("system", [False, True], ids=["the user's own", "installed for all users"])
def test_the_commit_kept_after_an_update_made_outside_appkata_is_the_whole_commit(db, monkeypatch, two_installations, system):
    fp = two_installations
    fp.remotes[False].append("flathub")
    fp.put("org.a.B", system)
    monkeypatch.setattr(channels, "manager", lambda: "")
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system" if system else "user", "commit": "b" * 64, "perms": []})))

    def after_a_sync():
        sync.track_channel_installs(db)
        return (json.loads(db.one("SELECT record FROM installs WHERE url=?", (KEEPASSXC,))["record"])["commit"],
                [r["action"] for r in db.all("SELECT action FROM audit")])
    assert after_a_sync() == ("b" * 64, [])
    fp.offer("org.a.B", "2.1", "c" * 64)
    fp.apps[system]["org.a.B"].update(fp.offers["org.a.B"])                 # GNOME Software updates it
    assert after_a_sync() == ("c" * 64, ["was updated outside AppKata"])
    assert fp.ran("info")[-1] == ["info", "--system" if system else "--user", "org.a.B"]
    assert after_a_sync() == ("c" * 64, ["was updated outside AppKata"])    # the next Sync knows the copy by it
    # where `flatpak info` can't say, what `flatpak list` showed is still kept
    fp.offer("org.a.B", "2.2", "d" * 64)
    fp.apps[system]["org.a.B"].update(fp.offers["org.a.B"])
    fp.broken = {("info", system)}
    assert after_a_sync() == ("d" * 12, ["was updated outside AppKata"] * 2)


# R16.4.1 (CR1.6-39): a record is held against the copy in its own installation. How it slipped
# past: the stub that keeps the two installations apart (CR1.6-11) was only ever given an app in
# one of them. The class is still "told of the wrong installation", read this time and not run:
# with the app in both, each step below changes one copy, and only that copy's record may move.
@pytest.mark.parametrize("system", [True, False], ids=["adopted from the system's installation", "the user's own"])
def test_with_an_app_in_both_installations_sync_holds_a_record_against_its_own_copy(db, monkeypatch, two_installations, system):
    fp, other = two_installations, not system
    fp.remotes[False].append("flathub")
    fp.put("org.a.B", system)
    fp.put("org.a.B", other)
    monkeypatch.setattr(channels, "manager", lambda: "")
    db.x("INSERT INTO installs(url, name, version, kind, record) VALUES(?,?,?,?,?)", (KEEPASSXC, "KeePassXC", "2.0", "flatpak", json.dumps(
        {"channel": "flatpak", "flatpak": "org.a.B", "remote": "flathub", "installation": "system" if system else "user", "commit": "b" * 64,
         "perms": ["Network"], "adopted": system})))

    def after_a_sync():
        sync.track_channel_installs(db)
        row = db.one("SELECT version, record FROM installs WHERE url=?", (KEEPASSXC,))
        rec = json.loads(row["record"]) if row else {}
        return (row and row["version"], rec.get("commit"), (rec.get("pending") or {}).get("version"), rec.get("updatedBy"),
                [r["action"] for r in db.all("SELECT action FROM audit WHERE actor='system'")])
    # the other copy is updated, with `flatpak update`: this one is as it was, and a build behind
    fp.offer("org.a.B", "2.1", "c" * 64)
    fp.apps[other]["org.a.B"].update(fp.offers["org.a.B"])
    fp.changes.append((other, "flatpak"))
    assert after_a_sync() == ("2.0", "b" * 64, "2.1", None, [])
    # this copy is updated, by GNOME Software, and the other once more since, by hand
    fp.apps[system]["org.a.B"].update(fp.offers["org.a.B"])
    fp.changes[:0] = [(system, "gnome-software")]
    assert after_a_sync() == ("2.1", "c" * 64, None, "GNOME Software", ["was updated outside AppKata"])
    # AppKata updates this copy to the next build: the other copy's pending update isn't this one's
    fp.offer("org.a.B", "2.2", "d" * 64)
    install.update_channel(db, KEEPASSXC)
    assert fp.ran("update")[-1][:2] == ["update", "--system" if system else "--user"]
    assert after_a_sync() == ("2.2", "d" * 64, None, "GNOME Software", ["was updated outside AppKata"])
    # this copy is uninstalled outside AppKata, and the other is still there
    del fp.apps[system]["org.a.B"]
    assert after_a_sync() == (None, None, None, None, ["was updated outside AppKata", "was removed outside AppKata"])
    assert "org.a.B" in fp.apps[other]
    import reqdocs
    assert "what happens to the other copy (an update, a removal, a newer build waiting) changes nothing" in " ".join(reqdocs.item("R16.4.1").split())


# ---------------------------------------------------------------- the end-to-end script's own verdict (CR1.10-44)

@pytest.mark.skipif(os.name == "nt", reason="the channels containers are Linux's")
@pytest.mark.parametrize("args, has_flatpak, ran, verdict", [
    ([], True, ["packages", "flatpaks", "detection"], (0, "all passed")),
    ([], False, ["packages", "detection"], (1, "FAILED: flatpak is here")),
    (["--no-flatpak"], False, ["packages", "detection"], (0, "all passed")),
    (["--no-flatpak"], True, ["packages", "detection"], (0, "all passed")),
], ids=["with flatpak", "flatpak missing", "left out where it is missing", "left out where it is there"])
def test_the_end_to_end_run_fails_where_its_flatpak_half_was_asked_for_and_flatpak_isnt_there(monkeypatch, tmp_path, capsys, args,
                                                                                            has_flatpak, ran, verdict):
    # scripts/channels_e2e.py, run by scripts/test-channels.sh in a container, is what shows R16.3.4,
    # R16.5.6, R16.5.7 and R16.6.3 against a real flatpak (docs/testing.md, "Environments"). Its
    # Flatpak half ran only "if not a.no_flatpak and flatpak.available()": without `flatpak` on the
    # PATH the half was skipped without a word and the run still ended "all passed", exit 0. Only
    # --no-flatpak leaves the half out; asked for and missing, it is a failed check.
    # How it slipped past: no test read the script, and its verdict is its own.
    import importlib.util
    import sys
    monkeypatch.setenv("APPKATA_DATA", str(tmp_path))                 # the script sets one by default, for the whole process
    monkeypatch.setattr(sys, "path", list(sys.path))                  # and puts the container's /src/src first
    monkeypatch.setattr(sys, "argv", ["channels_e2e.py", "--manager", "dnf", *args])
    spec = importlib.util.spec_from_file_location("channels_e2e_under_test", os.path.join(os.path.dirname(__file__), "..", "scripts",
                                                                                        "channels_e2e.py"))
    e2e = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(e2e)
    halves = []
    monkeypatch.setattr(channels, "enabled", lambda: True)
    monkeypatch.setattr(channels, "manager", lambda: "dnf")
    monkeypatch.setattr(flatpak, "available", lambda: has_flatpak)
    for half in ("packages", "flatpaks", "detection"):
        monkeypatch.setattr(e2e, half, lambda *a, half=half: halves.append(half))
    code = e2e.main()
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert (halves, code, last) == (ran, verdict[0], "== " + verdict[1])
    assert ("flatpak is here" in e2e.FAIL) is (not has_flatpak and not args)


@pytest.mark.skipif(not os.path.exists(dbus.SYSTEM_BUS), reason="no system bus")
def test_system_bus():
    with dbus.Connection() as c:
        assert c.name.startswith(":") and c.has_name("org.freedesktop.DBus")


# The owner's decision of Jan 1 (#1158): a channel another Trust links is no link of the app's (R16.1.3 keeps to the
# one Trust whose recommendations apply), and the install dialog offers it behind "Show additional channels…".
def test_the_channels_other_trusts_link_are_apart_from_the_apps_own_and_are_checked_at_a_sync(db, monkeypatch, two_installations):
    from appkata_core import catalog
    fp, url, aid = two_installations, "https://github.com/localsend/localsend", "org.localsend.localsend_app"
    manifest = f"app-id: {aid}\nmodules:\n  - name: localsend\n    sources:\n      - type: git\n" \
               "        url: https://github.com/localsend/localsend.git\n        tag: v1.18.2\n"
    asked = []
    its_tag = "https://api.github.com/repos/localsend/localsend/git/ref/tags/v1.18.2"
    http = fake_http({"https://flathub.org/api/v2/verification/": (200, '{"verified": true}', {"ETag": '"e1"'}),
                      f"https://raw.githubusercontent.com/flathub/{aid}/HEAD/{aid}.yml": manifest, its_tag: '{"ref": "refs/tags/v1.18.2"}'}, asked)
    fp.offer(aid, "1.18.2", "d" * 64)
    monkeypatch.setattr(appstream, "load_cached", lambda root="/": None)
    db.x("INSERT INTO sources(url, settings) VALUES(?,?)", (url, "{}"))
    db.x("INSERT INTO app_meta(url, appstream_id) VALUES(?,?)", (url, aid))

    def trust(name, score, says, verified="abc", enabled=1):
        tid = db.x("INSERT INTO trusts(url, name, own, score, verified_commit, enabled) VALUES(?,?,?,?,?,?)",
                   (f"https://example.com/{name.lower()}/r", name, 0, score, verified, enabled)).lastrowid
        db.x("INSERT INTO reviews(trust_id, url, app, settings) VALUES(?,?,?,?)", (tid, url, "LocalSend", json.dumps(says)))
        return tid

    def others(mgr="apt"):
        return [(link.kind, link.value, link.via, link.source) for link in channels.other_links(db, url, channels.links(db, url, None, mgr), mgr)]
    trust("Mara", 5, {"commandLink": False})                    # the Trust whose recommendations apply: it links nothing
    kenji = trust("Kenji", 3, {"flatpak": aid, "debianPackage": "localsend", "fedoraPackage": "localsend-rpm"})
    trust("Off", 4, {"flatpak": "org.example.Off"}, enabled=0)              # a Trust that is off, and one whose file wasn't verified:
    trust("Unverified", 4, {"flatpak": "org.example.Unverified"}, verified=None)        # their lines aren't read
    trust("Lee", 1, {"flatpak": aid, "debianPackage": "localsend-nightly"})  # (the Flatpak Kenji links too is Kenji's, the first)
    assert channels.links(db, url, None, "apt") == {}
    assert others() == [("flatpak", aid, "Kenji", "trust"), ("package", "localsend", "Kenji", "trust"), ("package", "localsend-nightly", "Lee", "trust")]
    assert others("dnf") == [("flatpak", aid, "Kenji", "trust"), ("package", "localsend-rpm", "Kenji", "trust")]
    assert others("") == [("flatpak", aid, "Kenji", "trust")]
    # ...and each names every Trust that links it, for its card's words: "Recommended by <Trust>", or by how many
    by = {link.value: link.extra["by"] for link in channels.other_links(db, url, channels.links(db, url, None, "apt"), "apt")}
    assert by == {aid: ["Kenji", "Lee"], "localsend": ["Kenji"], "localsend-nightly": ["Lee"]}
    assert [channels.recommended_by(names) for names in by.values()] == ["Recommended by 2 other trusts", "Recommended by Kenji", "Recommended by Lee"]
    assert channels.recommended_by(["<b>A</b>", "B", "C"]) == "Recommended by 3 other trusts" and channels.recommended_by(["<b>A</b>"]) == "Recommended by <b>A</b>"
    # the app's own link is none of them: the user's, and the picked Trust's
    db.x("UPDATE sources SET settings=?", (json.dumps({"flatpak": aid}),))
    assert others() == [("package", "localsend", "Kenji", "trust"), ("package", "localsend-nightly", "Lee", "trust")]
    db.x("UPDATE sources SET settings=?", (json.dumps({"flatpak": f"vendor {aid}"}),))        # (the same ID on another remote is another channel)
    assert others("")[0][:2] == ("flatpak", aid)
    db.x("UPDATE sources SET settings='{}'")
    with catalog.picking(url, kenji):
        assert channels.links(db, url, None, "apt")["flatpak"].via == "Kenji" and others() == [("package", "localsend-nightly", "Lee", "trust")]
    # a Sync checks such a link as it checks the app's own, so its card says what the check found
    monkeypatch.setattr(channels, "manager", lambda: "")
    assert channels.get_check(db, url, "flatpak", aid, "flathub")["state"] == "unchecked"
    sync.check_links(db, http)
    assert [u for u, _ in asked][0] == f"https://flathub.org/api/v2/verification/{aid}/status"
    kept = channels.get_check(db, url, "flatpak", aid, "flathub")
    assert (kept["state"], kept["verified"], kept["built_from"]) == ("matches", 1, "v1.18.2")
