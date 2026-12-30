#!/usr/bin/env python3
"""Every input the builds, the tests and CI pin, how old its pinned release is, and the newest release
old enough to move to (the pin cooldown, docs/build.md "Pinned inputs").

    scripts/pins-newest.py [--min-age DAYS] [--allow NAME ...]

A pin moves only to a release at least --min-age days old (default 14) on the day it is pinned. This
reads the pins from the files that hold them (FILES below and .github/workflows), looks each one up
where it comes from (PyPI, npm's registry, python-build-standalone's releases, Docker Hub, GitHub
releases, the actions' tags), and prints a table: the pin and its age, the newest eligible release, and the newest
of all. Exits 1 when a pin is younger than --min-age, unless it is named with --allow: an exception
the owner made for a security fix that can't wait, which the commit that pins it records.

An image's age is the day Docker Hub says a tag got it (a tag's `tag_last_pushed`): the registry keeps
no publish date, only the day the image was built, which its builder sets. Hub keeps no history of a
tag either, so an image's older digests come from the dated tags HISTORY names (ubuntu:24.04's
noble-YYYYMMDD); an image without them can move only to what its tag holds now.

A download pinned by its GitHub release (a *_URL in packaging/versions.env) can move only to a release
that carries the pinned file: not every release of a project does (Obsidian's are sometimes an update
to the app's own files alone, with no AppImage).

Uses the network, about 30 requests; GITHUB_TOKEN raises GitHub's limit of 60 an hour.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# the files that hold pins (the release inputs tests/test_pinned_inputs.py reads, and the Windows tests')
FILES = ["packaging/versions.env", "scripts/build-windows.sh", "scripts/test-windows-vm.sh"]
# a variable a script installs a package at, for a pip spec written as name==$VAR
PIP_VARS = {"PYSIDE": ["PySide6-Essentials", "shiboken6"], "PYINSTALLER": ["pyinstaller"], "TRUSTSTORE": ["truststore"],
            "GOOGLE_RE2": ["google-re2"]}
# a variable of packaging/versions.env that holds the version of npm packages (the mockups' resvg), and their names
NPM_VARS = {"RESVG_JS": ["@resvg/resvg-js", "@resvg/resvg-js-linux-x64-gnu"]}
# where a pin may not go, whatever its age, and why
CEILINGS = {"PySide6-Essentials": ("6.13", "Qt 6.12 is Qt's last version for Windows 10 (packaging/versions.env)"),
            "shiboken6": ("6.13", "goes with PySide6-Essentials")}
# an image's tags that each hold one dated build of its tag, as (Docker Hub's name filter, the whole
# name): its older digests, since Hub keeps no history of what a tag held. The linuxmintd images have
# no such tags (only latest).
HISTORY = {"ubuntu:24.04": ("noble-", r"noble-\d{8}(\.\d+)?"), "ubuntu:22.04": ("jammy-", r"jammy-\d{8}(\.\d+)?"),
           "debian:12": ("bookworm-", r"bookworm-\d{8}")}
UA = {"User-Agent": "AppKata-pins-newest (+https://github.com/MojoKata/AppKata)"}


# --- what is pinned ---------------------------------------------------------------------------------

def _read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def _value(text, var):
    m = re.search(rf'^\s*: "\${{{var}:=([^}}"\n]*)}}"', text, re.M) or re.search(rf'^\s*{var}="?([^"\n]*)', text, re.M)
    return re.split(r"\s+#", m.group(1))[0].strip().strip('"') if m else None


def inventory():
    """Every pin, as dicts {kind, name, pinned, where}: kind is pypi, npm, python, docker, release or action."""
    pins, seen = [], set()

    def add(kind, name, pinned, where, **more):
        if (kind, name, pinned) not in seen:
            seen.add((kind, name, pinned))
            pins.append({"kind": kind, "name": name, "pinned": pinned, "where": where, **more})

    env = _read("packaging/versions.env")
    for path in FILES:
        text = _read(path)
        for name, version in re.findall(r"(?<![\w.-])([A-Za-z][\w.-]*)==([0-9][\w.]*)", text):
            add("pypi", name, version, path)
        for var, names in PIP_VARS.items():
            v = _value(text, var)
            if v and re.fullmatch(r"[0-9][\w.]*", v):
                for name in names:
                    add("pypi", name, v, path)
    for var, names in NPM_VARS.items():
        for name in names:
            add("npm", name, _value(env, var), f"packaging/versions.env {var}")
    add("python", "python-build-standalone", _value(env, "PYTHON_BUILD"), "packaging/versions.env")
    for var, image in re.findall(r"^(\w+_IMAGE)=(\S+)", env, re.M):
        add("docker", image.split("@")[0], image.split("@")[1], f"packaging/versions.env {var}")
    for var, url in re.findall(r"^(\w+_URL)=(\S+)", env, re.M):
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/", url)
        if m:
            add("release", m.group(1), m.group(2), f"packaging/versions.env {var}", asset=url.rsplit("/", 1)[1])
    for path in sorted(glob.glob(os.path.join(ROOT, ".github/workflows/*.yml"))):
        for repo, sha, tag in re.findall(r"uses:\s*([\w.-]+/[\w.-]+)@([0-9a-f]{40})\s*#\s*(\S+)", open(path).read()):
            add("action", repo, tag, os.path.relpath(path, ROOT))
    return pins


# --- choosing ---------------------------------------------------------------------------------------

def vkey(version):
    """A version's sort key: its numbers, in order ('6.12.0' -> (6, 12, 0); 'v7.0.1' -> (7, 0, 1))."""
    return tuple(int(n) for n in re.findall(r"\d+", version))


def final(version):
    """A plain release: numbers and dots, maybe a leading v (no rc, beta, dev or post)."""
    return re.fullmatch(r"v?\d+(\.\d+)*", version) is not None


def newest(releases, cutoff=None, ceiling=None, plain=True):
    """The highest-versioned (version, published) of releases published on or before cutoff (any, when
    None) and below ceiling; None when there's none. Highest by version, not by date: 6.11.3 came out
    after 6.12.0 and is still older. plain=False takes versions final() doesn't (3.14.10+20261026)."""
    ok = [(v, t) for v, t in releases if (final(v) or not plain) and (cutoff is None or t <= cutoff)
          and (ceiling is None or vkey(v) < vkey(ceiling))]
    return max(ok, key=lambda r: vkey(r[0]), default=None)


# --- where each comes from ---------------------------------------------------------------------------

def _get(url, headers=None, raw=False):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
    return body if raw else json.loads(body)


def _time(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _github(path):
    tok = os.environ.get("GITHUB_TOKEN")
    return _get("https://api.github.com/" + path,
                {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {tok}"} if tok else {})})


def pypi_releases(name):
    d = _get(f"https://pypi.org/pypi/{name}/json")
    return [(v, min(_time(f["upload_time_iso_8601"]) for f in files)) for v, files in d["releases"].items()
            if files and not all(f.get("yanked") for f in files)]


def npm_releases(name):
    """(version, published) of an npm package's versions, from the registry's own record of each one's day."""
    d = _get("https://registry.npmjs.org/" + name.replace("/", "%2F"))
    return [(v, _time(t)) for v, t in d["time"].items() if v in d.get("versions", {})]


def github_releases(repo, match=None):
    """(tag, published) of repo's releases that aren't drafts or prereleases; match(tag, its files'
    names) leaves out a release it is false for."""
    out = []
    for r in _github(f"repos/{repo}/releases?per_page=100"):
        if r["draft"] or r["prerelease"]:
            continue
        if match and not match(r["tag_name"], [a["name"] for a in r["assets"]]):
            continue
        out.append((r["tag_name"], _time(r["published_at"])))
    return out


def carries(asset, pinned):
    """A match for github_releases: the release has the pinned file, under its own version where the
    file's name holds the pinned one (v1.15.1's Obsidian-1.15.1.AppImage is v1.16.2's
    Obsidian-1.16.2.AppImage; nvim-linux-x86_64.appimage is the same in every release)."""
    version = pinned.removeprefix("v")
    return lambda tag, names: asset.replace(version, tag.removeprefix("v")) in names


def action_releases(repo):
    """An action's releases (vX.Y.Z), or its tags dated by their commits when it makes no releases."""
    rel = github_releases(repo)
    if rel:
        return rel
    out = []
    for t in _github(f"repos/{repo}/tags?per_page=30"):
        c = _github(f"repos/{repo}/commits/{t['commit']['sha']}")
        out.append((t["name"], _time(c["commit"]["committer"]["date"])))
    return out


def docker_created(image, digest):
    """When the image behind digest was built (its config's `created`), for linux/amd64."""
    repo, _, _ = image.partition(":")
    repo = repo if "/" in repo else "library/" + repo
    tok = _get(f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull")["token"]
    acc = ", ".join(["application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
                     "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"])
    h = {"Authorization": f"Bearer {tok}", "Accept": acc}
    m = _get(f"https://registry-1.docker.io/v2/{repo}/manifests/{digest}", h)
    if "manifests" in m:
        sub = next(x for x in m["manifests"] if x.get("platform", {}).get("architecture") == "amd64"
                   and x.get("platform", {}).get("os") == "linux")
        m = _get(f"https://registry-1.docker.io/v2/{repo}/manifests/{sub['digest']}", h)
    cfg = _get(f"https://registry-1.docker.io/v2/{repo}/blobs/{m['config']['digest']}", h)
    return _time(cfg["created"][:26].rstrip("Z") + "+00:00" if "." in cfg["created"] else cfg["created"])


def hub_tags(image):
    """[(digest, published)]: the image's tag (latest when none) first, as it is now, then each of its
    HISTORY tags, from Docker Hub. published is when Hub says the tag last got an image, so a digest is
    at least that old: never older than it looks."""
    repo, _, tag = image.partition(":")
    repo = repo if "/" in repo else "library/" + repo
    pushed = lambda t: _time(t.get("tag_last_pushed") or t["last_updated"])  # noqa: E731
    now = _get(f"https://hub.docker.com/v2/repositories/{repo}/tags/{tag or 'latest'}")
    out = [(now["digest"], pushed(now))]
    if image in HISTORY:
        prefix, whole = HISTORY[image]
        page = _get(f"https://hub.docker.com/v2/repositories/{repo}/tags?page_size=100&name={prefix}")
        out += [(t["digest"], pushed(t)) for t in page["results"] if t.get("digest") and re.fullmatch(whole, t["name"])]
    return out


# --- the report -------------------------------------------------------------------------------------

def check(pin, now, min_age):
    """pin plus age (days), eligible and latest (each 'what (N d)' or a note), young and note."""
    cutoff = now - dt.timedelta(days=min_age)
    days = lambda t: (now - t).days  # noqa: E731
    k, name, pinned = pin["kind"], pin["name"], pin["pinned"]
    note, ceiling = "", None
    if k == "pypi":
        rel = pypi_releases(name)
        ceiling, why = CEILINGS.get(name, (None, ""))
        note = f"below {ceiling}: {why}" if ceiling else ""
    elif k == "npm":
        rel = npm_releases(name)
    elif k == "python":
        series = _value(_read("packaging/versions.env"), "PY_SERIES")
        want = re.compile(rf"cpython-({re.escape(series)}\.\d+)\+(\d+)-x86_64-unknown-linux-gnu-install_only\.tar\.gz$")
        rel = []
        # its releases carry hundreds of files each: a big page times out (504), so ten at a time
        for r in (r for page in (1, 2, 3) for r in _github(f"repos/astral-sh/python-build-standalone/releases?per_page=10&page={page}")):
            for a in r["assets"]:
                m = want.match(a["name"])
                if m and not r["draft"]:
                    rel.append((f"{m.group(1)}+{m.group(2)}", _time(r["published_at"])))
        note = f"Python {series}; tobix/pywine:{series} must carry the same Python (build-windows.sh checks)"
    elif k == "release":
        match = carries(pin["asset"], pinned) if pin.get("asset") else None
        rel = [(t, p) for t, p in github_releases(name, match) if t not in ("continuous", "latest")]
        note = f"releases with {pin['asset'].replace(pinned.removeprefix('v'), 'VERSION')}" if match else ""
    elif k == "action":
        rel = action_releases(name)
    elif k == "docker":
        tags = hub_tags(name)
        when = {}
        for digest, t in tags:                 # a digest on several tags: the earliest says how old it is
            when[digest] = min(t, when.get(digest, t))
        cur = tags[0][0]
        short = lambda d: d.split(":")[1][:12]  # noqa: E731
        note = "dated by Docker Hub: the day a tag got it"
        pt = when.get(pinned)
        if pt is None:
            pt = when[pinned] = docker_created(name, pinned)
            note = "no tag holds the pinned image now: dated by its build"
        old = [(t, digest) for digest, t in when.items() if t <= cutoff]
        best = max(old, default=None)          # the newest image old enough
        if best is None:
            oldest = days(min(when.values()))
            eligible = f"none (the oldest it knows is {oldest} d old: eligible in {min_age - oldest} d)"
        elif best[1] == pinned:
            eligible = "the pinned one"
        else:
            eligible = f"{short(best[1])} ({days(best[0])} d)"
        return {**pin, "pinned": short(pinned), "age": days(pt), "eligible": eligible,
                "latest": f"{short(cur)} ({days(when[cur])} d)", "young": days(pt) < min_age, "note": note}
    else:
        raise ValueError(k)

    have = dict(rel)
    published = have.get(pinned) or have.get("v" + pinned)
    plain = k != "python"
    best, top = newest(rel, cutoff, ceiling, plain), newest(rel, None, ceiling, plain)
    fmt = lambda r: f"{r[0]} ({days(r[1])} d)" if r else "none"  # noqa: E731
    age = days(published) if published else None
    return {**pin, "age": age, "eligible": fmt(best), "latest": fmt(top),
            "young": age is not None and age < min_age, "note": note if published else (note + "; pinned release not found").lstrip("; ")}


def main(argv=None, now=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--min-age", type=int, default=14, help="days a release must be out before a pin moves to it (14)")
    ap.add_argument("--allow", action="append", default=[], metavar="NAME",
                    help="a pin the owner allowed younger than --min-age (a security fix that can't wait)")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    rows, bad = [], []
    for pin in inventory():
        try:
            r = check(pin, now, a.min_age)
        except Exception as e:      # one lookup failing shouldn't hide the rest
            r = {**pin, "age": None, "eligible": "?", "latest": "?", "young": False, "note": f"lookup failed: {e}"}
            bad.append(pin["name"])
        rows.append(r)
    print(f"Pins on {now:%Y-%m-%d}, min age {a.min_age} days (docs/build.md, \"Pinned inputs\")\n")
    print("| Pin | Kind | Pinned (age) | Newest eligible | Newest | Where | Note |\n|---|---|---|---|---|---|---|")
    young = []
    for r in rows:
        age = "?" if r["age"] is None else f"{r['age']} d"
        flag = ""
        if r["young"]:
            flag = " **allowed**" if r["name"] in a.allow else " **too new**"
            if r["name"] not in a.allow:
                young.append(r["name"])
        print(f"| {r['name']} | {r['kind']} | {r['pinned']} ({age}){flag} | {r['eligible']} | {r['latest']} | {r['where']} | {r['note']} |")
    if young:
        print(f"\npins-newest: younger than {a.min_age} days: {', '.join(young)}", file=sys.stderr)
    if bad:
        print(f"\npins-newest: couldn't look up: {', '.join(bad)}", file=sys.stderr)
    return 1 if young or bad else 0


if __name__ == "__main__":
    sys.exit(main())
