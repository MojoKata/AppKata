"""What the release builds and CI take from outside is pinned (the CI walk thru, item 7): an input
changes only by a commit, so the signature on a release vouches for inputs the repository names.

How they got in: the build scripts were written to fetch the newest of everything (appimagetool's
`continuous` release, the AppImage runtime appimagetool downloads by itself, python-build-standalone's
latest release, Docker images by tag, whatever dependencies pip resolves that day), which suited
builds made by hand and checked by running them. Nothing read the scripts for what they download.
The class: an input named by something that moves. This test reads every file the builds and CI
run and flags a URL through `latest` or `continuous`, a Docker image without a digest, a pip install
that leaves a version or a dependency open, a GitHub Action without a commit SHA, a download pin
without its SHA-256 or downloaded without a check against it, and appimagetool without the runtime
file it would otherwise fetch."""

import glob
import os
import re
import shlex
import shutil
import subprocess

import pytest

import written

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

# the files the builds and CI run, and the local desktop tiers' (no test script is a release input, but
# the container runs CI makes of the distributions take each one's image by its digest, so a red run
# always has a commit behind it: scripts/test-channels.sh and test-sandbox.sh; and the desktop tiers,
# which only run locally, take the same digests: scripts/test-appimage.sh and test-desktop-vm.sh. The
# owner, 2026-12-23; docs/github-workflows.md, "The container runs")
FILES = ["packaging/versions.env", "scripts/build-appimage.sh", "scripts/build-windows.sh", "scripts/lib-python.sh",
         "scripts/python-standalone.sh", "scripts/lib-tier1.sh", "scripts/test-tier1.sh", "scripts/test-mutate.sh",
         # CI's tour job: the demo data, the tour, and the screenshot text check (its tesseract image is
         # built FROM NOBLE_IMAGE, pinned like tier 1's)
         "scripts/tour-data.sh", "scripts/test-layout.sh", "scripts/test-screenshot-text.sh",
         # the mockups' image (by hand): FROM NOBLE_IMAGE, with resvg's two tarballs by version and integrity
         "scripts/render-mockups.sh",
         # CI's channels and launcher jobs (and test-sandbox.sh's other runs, local, on the same images)
         "scripts/test-channels.sh", "scripts/test-sandbox.sh",
         # the local desktop tiers: the AppImage in each distribution's desktop, and the desktop VMs' tools
         "scripts/test-appimage.sh", "scripts/test-desktop-vm.sh"]

# what the test found when it was written, each to be pinned (item 7); the test fails on anything
# new, and on a listed item that is gone, so the list only shrinks
STILL_UNPINNED = {
}

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}(?![0-9a-z])")
SHA = re.compile(r"^[0-9a-f]{64}$")
DOCKER_VALUED = {"-v", "--volume", "-e", "--env", "--env-file", "-w", "--workdir", "-u", "--user", "--name",
                 "--entrypoint", "--network", "--platform", "--mount", "-p", "--publish", "--device", "--cap-add",
                 "--security-opt", "--shm-size", "--add-host", "--tmpfs", "-l", "--label", "-h", "--hostname"}
PIP_VALUED = {"--cache-dir", "--target", "-t", "--prefix", "--root", "-i", "--index-url", "-c", "--constraint",
              "-r", "--requirement"}


def _tokens(s):
    """Shell words from s, as far as they go: a quoted command string running on past the line ends
    the list there."""
    lex = shlex.shlex(s, posix=True)
    lex.whitespace_split, lex.commenters = True, ""
    try:
        while (t := lex.get_token()) is not None:
            yield t
    except ValueError:
        return


def _assigned(text, var):
    """The value text gives var (VAR=..., VAR="...", or versions.env's : "${VAR:=...}"), or None."""
    m = re.search(rf'^\s*: "\${{{var}:=([^}}"\n]*)}}"', text, re.M) or re.search(rf'^\s*{var}="?([^"\n]*)', text, re.M)
    return re.split(r"\s+#", m.group(1))[0].strip() if m else None


def _assignments(text, var):
    """Every value text gives var, wherever it is (`case` branches, `if ...; then A=1 B=2`), or []."""
    values = re.findall(rf'(?<![\w$.-]){var}=("[^"\n]*"|\'[^\'\n]*\'|[^\s;]+)', text)
    return [v.strip("\"'") for v in values]


def _image_pinned(image, text, depth=0):
    """An image is pinned by its digest, or by a variable whose every value is (in text, else in
    packaging/versions.env): a variable a `case` sets to a pin in one branch and a tag in another isn't."""
    if DIGEST.search(image):
        return True
    m = re.fullmatch(r"\$\{?(\w+)\}?", image)
    if not m or depth > 3:
        return False
    if m.group(1) == "IMG":                    # an image built here, FROM a pinned one (checked on its own)
        return True
    values = _assignments(text, m.group(1)) or _assignments(_read("packaging/versions.env"), m.group(1))
    return bool(values) and all(_image_pinned(v, text, depth + 1) for v in values)


def _specs_pinned(specs, text):
    words = []
    for s in specs:
        m = re.fullmatch(r"\$\{?(\w+)\}?", s)
        words += (_assigned(text, m.group(1)) or _assigned(_read("packaging/versions.env"), m.group(1)) or s).split() if m else [s]
    return [w for w in words if "==" not in w]


def unpinned(text):
    """What text downloads by a moving name, each as a short description."""
    found = []
    joined = text.replace("\\\n", " ")
    for url in re.findall(r"https?://[^\s\"'|)]+", text):
        if {"latest", "continuous"} & set(url.split("/")):
            found.append(f"moving URL {url}")
    for m in re.finditer(r"\bdocker run\b(.*)", joined):
        words = iter(_tokens(m.group(1)))
        for w in words:
            if w in DOCKER_VALUED:
                next(words, None)
            elif re.fullmatch(r"\$\{?\w+\}?", w) and (_assigned(text, w.strip("${}")) or "").startswith("-"):
                continue                       # options held in a variable (test-sandbox.sh's $OPEN)
            elif not w.startswith("-"):
                if not _image_pinned(w, text):
                    found.append(f"image {w}")
                break
    for m in re.finditer(r"\bFROM\s+([^\s\\'\"]+)", text):
        if not _image_pinned(m.group(1), text):
            found.append(f"image {m.group(1)}")
    for m in re.finditer(r"^\s*(\w+_IMAGE)=(\S+)", text, re.M):
        if not DIGEST.search(m.group(2)):
            found.append(f"image {m.group(2)}")
    for m in re.finditer(r"^\s*(\w+)_URL=(\S+)", text, re.M):
        if not SHA.match(_assigned(text, f"{m.group(1)}_SHA256") or ""):
            found.append(f"no SHA-256 for {m.group(1)}_URL")
    for var in dict.fromkeys(re.findall(r"\$\{?([A-Z]\w*)_URL\b", text)):
        if not re.search(rf"\$\{{?{var}_SHA256\b", text):       # a pin's SHA-256 that nothing checks pins nothing
            found.append(f"${var}_URL downloaded without a check against ${var}_SHA256")
    for m in re.finditer(r"\bpip install\b(.*)", joined):
        words, specs, opts = iter(_tokens(m.group(1))), [], set()
        for w in words:
            if w[:1] in ">|;&)" or w.startswith("2>"):
                break
            if w in PIP_VALUED:
                next(words, None)
            elif w.startswith("-"):
                opts.add(w)
            else:
                specs.append(w)
        loose = _specs_pinned(specs, text)
        if loose:
            found.append(f"pip install {' '.join(loose)} without a version")
        if specs and "--no-deps" not in opts:
            found.append(f"pip install {' '.join(specs)} leaves its dependencies open")
    for line in joined.splitlines():
        if re.search(r"(?i)appimagetool\S*\"?\s+--", line) and "--runtime-file" not in line:
            found.append("appimagetool without --runtime-file (it downloads the newest runtime)")
    for m in re.finditer(r"^\s*-?\s*uses:\s*['\"]?([^\s'\"#]+)", text, re.M):
        u = m.group(1)
        if not (u.startswith("./") or re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u)
                or (u.startswith("docker://") and DIGEST.search(u))):
            found.append(f"action {u}")
    for m in re.finditer(r"^\s*(?:container|image):\s*['\"]?([^\s'\"#{]+)", text, re.M):
        if not DIGEST.search(m.group(1)):
            found.append(f"image {m.group(1)}")
    return found


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _files():
    return FILES + sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, ".github/workflows/*.y*ml")))


def test_every_input_of_the_builds_and_ci_is_pinned():
    found = {}
    for rel in _files():
        for what in dict.fromkeys(unpinned(_read(rel))):
            found.setdefault(rel, []).append(what)
    new = {rel: [w for w in ws if w not in STILL_UNPINNED.get(rel, [])] for rel, ws in found.items()}
    gone = {rel: [w for w in ws if w not in found.get(rel, [])] for rel, ws in STILL_UNPINNED.items()}
    assert not any(new.values()), f"inputs named by something that moves: {new}"
    assert not any(gone.values()), f"pinned now: take these off STILL_UNPINNED: {gone}"


def test_the_check_finds_each_way_an_input_moves():
    bad = {
        "curl -sSL -o x https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage":
            "moving URL",
        "TAG=$(curl -sSIL -o /dev/null https://github.com/astral-sh/python-build-standalone/releases/latest)": "moving URL",
        'test -f x || docker run --rm -v "$HERE:/src" debian:12 sh -c "': "image debian:12",
        'docker run --rm -e A=1 -v "$HERE:/w" -w /w/packaging amake/innosetup "/DV=1" x.iss': "image amake/innosetup",
        "printf 'FROM ubuntu:22.04\\nRUN apt-get update'": "image ubuntu:22.04",
        "JAMMY_IMAGE=ubuntu:22.04": "image ubuntu:22.04",
        "TOOL_URL=https://example.org/tool-1.0": "no SHA-256 for TOOL_URL",
        '[ -f "$OUT/nvim.appimage" ] || curl -sSL -o "$OUT/nvim.appimage" "$NVIM_URL"': "$NVIM_URL downloaded without a check",
        # the newest release's tag, read from where `latest` goes (test-sandbox.sh's Obsidian, as it was)
        "tag=$(curl -sSI https://github.com/obsidianmd/obsidian-releases/releases/latest | sed -n 's#^location: .*/tag/v##p')":
            "moving URL",
        '"$PY" -m pip install -q --cache-dir "$C" "PySide6-Essentials==$PYSIDE"': "leaves its dependencies open",
        '"$PY" -m pip install -q --no-deps pytest >&2': "pip install pytest without a version",
        'ARCH=x86_64 "$CACHE/appimagetool" --appimage-extract-and-run --no-appstream "$APPDIR" "$OUT"':
            "appimagetool without --runtime-file",
        "      - uses: actions/checkout@v4": "action actions/checkout@v4",
        '"$APPIMAGETOOL" --appimage-extract-and-run --no-appstream "$APPDIR" "$OUT"': "appimagetool without --runtime-file",
        "    container: quay.io/pypa/manylinux2014_x86_64": "image quay.io/pypa/manylinux2014_x86_64",
        # a variable pinned in one branch and a tag in another (test-channels.sh's image=)
        'case $r in a) image=$NOBLE_IMAGE;; b) image=linuxmintd/mint22.3-amd64;; esac\ndocker run --rm "$image" sh':
            "image $image",
        # options in a variable don't hide the image after them (test-sandbox.sh's $OPEN)
        'OPEN="--security-opt seccomp=unconfined"\ndocker run --rm $OPEN -v "$OUT:/x:ro" linuxmintd/mint22.3-amd64 bash':
            "image linuxmintd/mint22.3-amd64",
        # a Dockerfile FROM a variable that holds a tag (test-sandbox.sh's BASE=)
        'if [ "$1" = a ]; then NAME=x BASE=linuxmintd/lmde7-amd64\nelse NAME=y BASE=$MINT_IMAGE; fi\nbuild "$NAME" "FROM $BASE"':
            "image $BASE",
        # a base looked up in a table, which nothing here can read (test-appimage.sh's desktops, as they were)
        "base=$(echo \"$line\" | cut -d'|' -f2)\nprintf 'FROM %s\\nRUN %s\\n' \"$base\" \"$install\" | docker build -t x -": "image %s",
        # an image built here and run by its bare name: whatever was built under it, however long ago
        # (test-desktop-vm.sh's appkata-vmtools, test-appimage.sh's appkata-desktop-*, as they were)
        'docker run --rm --device /dev/kvm -v "$VM:/vm" appkata-vmtools bash -c x': "image appkata-vmtools",
        # a `case` that gives one desktop its base by tag (test-appimage.sh's desktop_image)
        'case $1 in\n    a) BASE=$JAMMY_IMAGE ;;\n    b) BASE=ubuntu:24.04 ;;\nesac\n_df="FROM $BASE\nRUN true"': "image $BASE",
    }
    for text, what in bad.items():
        assert any(what in f for f in unpinned(text)), (text, unpinned(text))
    d = "@sha256:" + "0" * 64
    good = [
        "curl -fsSL https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage",
        f'JAMMY_IMAGE=ubuntu:22.04{d}\ndocker run --rm -v "$HERE:/src" "$JAMMY_IMAGE" sh -c "',
        f'MINGW_IMAGE=debian:12{d}\n_df="FROM $MINGW_IMAGE"',
        'IMG=appkata-build:1\ndocker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp "$IMG" sh',
        f"TOOL_URL=https://example.org/tool-1.0\nTOOL_SHA256={'a' * 64}",
        'pinned "$NVIM_URL" "$NVIM_SHA256" "$OUT/nvim.appimage"\npinned "${APPIMAGETOOL_URL}" "${APPIMAGETOOL_SHA256}"',
        '"$PY" -m pip install -q --no-deps "PySide6-Essentials==$PYSIDE" "shiboken6==$PYSIDE" >/dev/null',
        'DEPS="altgraph==0.17.4 pefile==2024.8.26"\nwine python -m pip install -q --no-deps pyinstaller==6.16.0 $DEPS >/dev/null 2>&1',
        'ARCH=x86_64 "$APPIMAGETOOL" --appimage-extract-and-run --runtime-file "$R" --no-appstream "$APPDIR" "$OUT"',
        f"JAMMY_IMAGE=ubuntu:22.04{d}      # builds the AppImage\n_df=\"FROM $JAMMY_IMAGE\"",
        "      - uses: actions/checkout@" + "1" * 40 + "  # v5.0.0",
        "      - uses: ./.github/actions/local",
        f'OPEN="--security-opt seccomp=unconfined"\ncase $r in a) image=$NOBLE_IMAGE;; b) image=ubuntu:24.04{d};; esac\n'
        'docker run --rm $OPEN --privileged -v "$HERE:/src:ro" "$image" sh -c "',
        'if [ "$1" = a ]; then NAME=x BASE=$LMDE_IMAGE\nelse NAME=y BASE=$MINT_IMAGE; fi\nbuild "$NAME" "FROM $BASE"',
        'case $1 in\n    a) BASE=$JAMMY_IMAGE ;;\n    b) BASE=$NOBLE_IMAGE ;;\nesac\n_df="FROM $BASE\nRUN true"\n'
        'IMG=appkata-desktop-$1:$(printf %s "$_df" | sha256sum | cut -c1-12)\ndocker run --rm -v "$HERE/releases:/r:ro" "$IMG" sh /desktop.sh',
        'if x; then\n    image=$MINT_IMAGE name=mint22.3\n    docker run --rm -e A=1 "$image" sh -c "true"\nfi',
    ]
    for text in good:
        assert unpinned(text) == [], (text, unpinned(text))


# The downloads test-sandbox.sh makes for its probe, gui and session runs (the owner, 2026-12-23, walk
# thru item 1). How they got in: the script fetched the newest Neovim and Obsidian AppImages of the
# day (releases/latest), kept whatever it got for good, and took any answer for the file (curl without
# -f saves an error page under the AppImage's name). They were on STILL_UNPINNED from the day this
# test first read the script. The class: a download used without being held to a pin. The test above
# holds the script to naming a pin and its SHA-256; this one runs the function that fetches them.
PINNED = ['pinned "$NVIM_URL" "$NVIM_SHA256" "$OUT/nvim.appimage"', 'pinned "$OBSIDIAN_URL" "$OBSIDIAN_SHA256" "$OUT/obsidian.AppImage"']


@pytest.mark.skipif(not (shutil.which("sh") and shutil.which("bash")), reason="runs the scripts' POSIX shell steps")
def test_a_pinned_download_is_checked_each_time_and_a_file_that_isnt_the_pin_stops_the_run(tmp_path):
    import hashlib
    script = _read("scripts/test-sandbox.sh")
    for call in PINNED:                         # both downloads go through it, and nothing else fetches them
        assert call in script, call
    assert not re.search(r"curl[^\n]*(nvim|[Oo]bsidian)", script)
    env = _read("packaging/versions.env")
    for var, name in (("NVIM", r"v[\d.]+/nvim-linux-x86_64\.appimage"), ("OBSIDIAN", r"v([\d.]+)/Obsidian-\1\.AppImage")):
        assert re.fullmatch(rf"https://github\.com/[\w-]+/[\w-]+/releases/download/{name}", _assigned(env, f"{var}_URL")), var
    function = re.search(r"^pinned\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
    # a stand-in for curl: it writes what $SERVES holds to the -o file, or fails as curl -f does on a 404
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text('#!/bin/sh\necho "$*" >> "$CALLS"\n[ -n "$SERVES" ] || exit 22\n'
                               'while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done\nprintf %s "$SERVES" > "$out"\n')
    (bin_ / "curl").chmod(0o755)
    calls, file = tmp_path / "calls", tmp_path / "out" / "app.AppImage"
    file.parent.mkdir()
    sha = hashlib.sha256(b"the pinned release").hexdigest()

    def run(serves):
        calls.write_text("")
        r = subprocess.run(["sh", "-c", f"set -eu\n{function}pinned \"$@\"\necho used", "sh", "https://example.org/dl/app.AppImage", sha, str(file)],
                           env={**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "CALLS": str(calls), "SERVES": serves},
                           capture_output=True, text=True)
        return r, calls.read_text().splitlines()

    r, asked = run("the pinned release")        # nothing there yet: fetched, checked, in place
    assert r.returncode == 0 and r.stdout == "used\n" and file.read_bytes() == b"the pinned release", r
    assert asked == [f"-fsSL -o {file}.part https://example.org/dl/app.AppImage"] and not os.path.exists(f"{file}.part")
    r, asked = run("")                          # the pinned file is there: no download
    assert r.returncode == 0 and asked == [] and r.stdout == "used\n", r
    file.write_bytes(b"the newest of some earlier day")     # a file kept from before the pin: fetched again
    r, asked = run("the pinned release")
    assert r.returncode == 0 and len(asked) == 1 and file.read_bytes() == b"the pinned release", r
    file.unlink()
    r, asked = run("another release, or an error page")     # not the pinned file: the run stops, nothing in place
    assert r.returncode == 1 and "used" not in r.stdout and not file.exists(), r
    assert "app.AppImage isn't the file packaging/versions.env pins" in r.stderr
    r, asked = run("")                          # the download fails: the run stops
    assert r.returncode != 0 and "used" not in r.stdout and not file.exists(), r


def test_one_python_for_the_appimage_the_installer_and_the_tests():
    """R1.2: PY_SERIES is PYTHON_BUILD's series, and the Wine image is tagged with it
    (build-windows.sh checks the image's own Python is PYTHON_BUILD's version when it runs)."""
    env = _read("packaging/versions.env")
    build = _assigned(env, "PYTHON_BUILD")
    assert re.fullmatch(r"\d+\.\d+\.\d+\+\d{8}", build), build
    series = build.rsplit(".", 1)[0]
    assert _assigned(env, "PY_SERIES") == series
    assert _assigned(env, "PYWINE_IMAGE").startswith(f"tobix/pywine:{series}@")
    assert SHA.match(_assigned(env, "PYTHON_LINUX_SHA256"))
    assert SHA.match(_assigned(env, "PYTHON_WINDOWS_SHA256"))


# Every tier's Python (R1.2). How the Windows one got past: the test above read only what
# the release builds and CI run ("the local tiers' scripts aren't release inputs"), and the Windows
# tier fetched python-build-standalone's newest release itself, with pytest and truststore at
# whatever pip resolved that day. The class: a tier that tests AppKata on another Python than the
# one it ships on. (The walk thru of 2026-10-30, item 8; docs/reviews/followups-windows-test-python.md.)
TIER_PYTHON = {"scripts/lib-tier1.sh": "python-standalone.sh", "scripts/test-sandbox.sh": "python-standalone.sh",
               "scripts/test-desktop-vm.sh": "python-standalone.sh", "scripts/test-windows-vm.sh": "PYTHON_WINDOWS_SHA256"}


def test_every_tier_runs_the_python_the_release_carries():
    for rel, how in TIER_PYTHON.items():
        text = _read(rel)
        assert how in text, rel
        python = [w for w in unpinned(text) if w.startswith("pip install")
                  or (w.startswith("moving URL") and "python-build-standalone" in w)]
        assert not python, (rel, python)
    win = _read("scripts/test-windows-vm.sh")
    assert "cpython-$PYTHON_BUILD-x86_64-pc-windows-msvc-install_only.tar.gz" in win
    assert 'sha256sum -c' in win and '[ "$V" = "${PYTHON_BUILD%%+*}" ]' in win     # and it checks what it got
    assert "lib-tier1.sh" in _read("scripts/test-tier1.sh")
    for script in ("scripts/sandbox/vm-launcher.sh", "scripts/sandbox/vm-desktop.sh"):
        assert re.search(r"\$PY -m pytest", _read(script)), script      # the Python their host script sent


# What AppKata's own code imports from outside the standard library, wherever its code runs (R1.2).
# How one could go missing: a new import (RE2's binding, for download filters: CR1 #249) has to reach
# pyproject.toml, both builds, the Python every tier on Linux runs the tests on, the Windows VM's and
# the documented development setup, and nothing held those six places to one list; a place left out
# fails only where it runs (a tier on the development machine, a release's build).
# The class: a module the code imports that some Python running it lacks, or has at another version.
IMPORTED = {"PySide6": "PySide6-Essentials", "re2": "google-re2", "truststore": "truststore"}     # module: its package
# each place, the platform it installs for, and whether it installs the GUI's PySide6 (the tiers
# without Qt skip its tests; tier 1 has PySide6 in a folder of its own, beside python-standalone.sh's
# Python: scripts/lib-tier1.sh)
RUNS_APPKATA = {"scripts/build-appimage.sh": ("linux", True), "scripts/build-windows.sh": ("win32", True),
                "DEVELOP.md": ("linux", True), "docs/build.md": ("linux", True),
                "scripts/python-standalone.sh": ("linux", False), "scripts/test-windows-vm.sh": ("win32", False)}


def _imported():
    """The top-level modules src/ imports that are neither the standard library's nor AppKata's. The code as
    written (tests/written.py): in a mutation run the copy's module is mutmut's, which imports mutmut."""
    import ast
    import sys
    found = set()
    for path in glob.glob(os.path.join(written.root(), "src", "**", "*.py"), recursive=True):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                [n.module] if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module else []
            found |= {name.split(".")[0] for name in names}
    return found - set(sys.stdlib_module_names) - {"appkata", "appkata_core"}


def _dependencies(platform):
    """pyproject.toml's dependencies for platform, by name."""
    import tomllib
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        deps = tomllib.load(f)["project"]["dependencies"]
    out = set()
    for dep in deps:
        spec, _, marker = dep.partition(";")
        assert marker.strip() in ("", "sys_platform != 'linux'"), f"a marker this test can't read: {dep}"
        if not (marker and platform == "linux"):
            out.add(re.match(r"[A-Za-z0-9._-]+", spec).group(0))
    return out


def test_every_module_appkata_imports_is_installed_at_a_pin_wherever_it_runs():
    assert _imported() == set(IMPORTED), "src/ imports another module from outside: name its package in IMPORTED"
    assert _dependencies("win32") == set(IMPORTED.values()), "pyproject.toml's dependencies aren't what src/ imports"
    for rel, (platform, gui) in RUNS_APPKATA.items():
        text = _read(rel)
        for name in sorted(_dependencies(platform)):
            if name == IMPORTED["PySide6"] and not gui:
                continue
            assert re.search(rf"(?<![\w.-]){re.escape(name)}==\$\w+", text), f"{rel} doesn't install {name} at its pin"
    # RE2's binding at one version everywhere, packaging/versions.env's
    assert re.fullmatch(r"\d+\.\d+\.\d{8}", _assigned(_read("packaging/versions.env"), "GOOGLE_RE2"))
    for rel in RUNS_APPKATA:
        assert "google-re2==$GOOGLE_RE2" in _read(rel), rel
    # each tier's Python is made again when the binding's pin moves, tier 1's is that Python, and both
    # builds stop without the binding
    assert 'PYT=$(sh "$1/scripts/python-standalone.sh")' in _read("scripts/lib-tier1.sh")
    assert "google-re2==$GOOGLE_RE2" in next(line for line in _read("scripts/python-standalone.sh").splitlines() if line.startswith("PIN="))
    assert "google-re2==$GOOGLE_RE2" in next(line for line in _read("scripts/test-windows-vm.sh").splitlines() if "PIN=" in line)
    assert "import re2; re2.compile" in _read("scripts/build-appimage.sh")
    assert '"re2/_re2.*.pyd" "google_re2.libs/msvcp140*.dll"' in _read("scripts/build-windows.sh")
    spec = _read("packaging/windows/appkata.spec")
    assert '"re2"]' in spec and 'collect_delvewheel_libs_directory("re2", libdir_name="google_re2.libs")' in spec


# The same class from its other side: AppKata's code started on a Python that isn't the release's.
# The sandbox tiers' scripts (scripts/sandbox/) and scripts/channels_e2e.py run on a container's own
# python3, and scripts/tour-data.sh and scripts/test-layout.sh (CI's tour job) start
# scripts/demo_data.py on the system's: fine while AppKata's core imported the standard library alone,
# and "No module named 're2'" from the day a module of it imports RE2's binding as it loads (assets,
# which install imports, which the sandbox's launcher writer imports). So the core imports what it
# takes from outside where it uses it, and only a script whose data has a download filter needs the
# release's Python: demo_data.py, which starts itself again on it.
def test_appkatas_core_loads_on_the_standard_library_alone():
    import ast
    import sys

    def as_it_loads(node):          # every statement run when the module is imported: not a function's body
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                yield child
                yield from as_it_loads(child)

    found = {}
    for path in sorted(glob.glob(os.path.join(written.root(), "src", "appkata_core", "**", "*.py"), recursive=True)):       # as written, as _imported reads it
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in as_it_loads(tree):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                [n.module] if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module else []
            for top in {name.split(".")[0] for name in names} - set(sys.stdlib_module_names) - {"appkata_core"}:
                found.setdefault(os.path.relpath(path, written.root()).replace(os.sep, "/"), set()).add(top)
    assert not found, f"imported as the module loads, which a system's own python3 can't: {found} (import it where it is used)"
    assert "re2" in _imported()          # and RE2's binding is imported: where a filter is run


def test_demo_data_starts_itself_again_on_the_releases_python_when_this_one_lacks_re2(monkeypatch):
    import importlib.util
    import subprocess
    import types
    spec = importlib.util.spec_from_file_location("demo_data_for_its_python", os.path.join(ROOT, "scripts", "demo_data.py"))
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)               # loaded as a module, it starts nothing
    ran, execs = [], []
    monkeypatch.setattr(demo.subprocess, "run", lambda cmd, **kw: ran.append((cmd, kw)) or types.SimpleNamespace(stdout="/rel/python3\n"))
    monkeypatch.setattr(demo.os, "execve", lambda *a: execs.append(a))
    monkeypatch.setattr(demo.sys, "argv", ["demo_data.py", "stage", "DIR", "--utc-offset", "+01:00"])
    monkeypatch.delenv("APPKATA_DEMO_PYTHON", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: spec)
    demo.on_the_releases_python()               # on a Python that has RE2's binding: nothing to do
    assert (ran, execs) == ([], [])
    text = _read("scripts/demo_data.py")        # asked as the script starts, before it imports AppKata's code
    assert text.index('if __name__ == "__main__":\n    on_the_releases_python()\n') < text.index("\nfrom appkata_core import ")
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "re2" else spec)
    demo.on_the_releases_python()
    script = os.path.join(ROOT, "scripts", "demo_data.py")
    assert [os.path.normpath(c[0][1]) for c in ran] == [os.path.normpath(os.path.join(ROOT, "scripts", "python-standalone.sh"))]
    assert ran[0][0][0] == "sh" and ran[0][1]["check"] is True and ran[0][1]["stdout"] == subprocess.PIPE
    (python, argv, env), = execs
    assert python == "/rel/python3" and argv[0] == python and os.path.samefile(argv[1], script)
    assert argv[2:] == ["stage", "DIR", "--utc-offset", "+01:00"] and env["APPKATA_DEMO_PYTHON"] == python
    monkeypatch.setenv("APPKATA_DEMO_PYTHON", python)       # started again, and still without it: an error, not a loop
    with pytest.raises(SystemExit, match="has no google-re2"):
        demo.on_the_releases_python()


def test_the_windows_tier_copies_every_file_the_tests_read():
    """The Windows run copies what git lists but the screenshots' images: a list of folders left out
    GENESIS.md, which tests/test_publish.py reads, and the test failed only there.

    A submodule's files are among what git lists (#1057's Windows VM run). `git ls-files -co` names a submodule
    as one entry, its folder, so the copy had agents/ empty, and the test of the CI shortcut, which reads
    agents/skills/pr-stack/same_tree.py, failed only there. How it slipped past: this test held the copy to
    "what git lists" by the words of one listing, and no test had read a submodule's file. The class is the
    same, "a file a test reads that the copy leaves out", so the copy is both listings: the checkout's own files,
    tracked or not yet, and every submodule's tracked ones, with nothing between them and the zip but what is
    left out by name."""
    zip_line = next(line for line in _read("scripts/test-windows-vm.sh").splitlines() if "git ls-files" in line and not line.lstrip().startswith("#"))
    assert "&& { git ls-files -co --exclude-standard; git ls-files --recurse-submodules; } | sort -u |" in zip_line, zip_line


# #1057's Windows VM run on d815afc: three tests of tests/test_windows.py failed with "the folder
# C:\Users\Public\appkata-test\src\temp\tests above it can be renamed or replaced by another account (S-1-5-4)".
# They make a folder for everyone's apps in tmp_path and AppKata refuses one whose parents another account can
# replace; a run's temp place is in its checkout since ef113e9, the VM's checkout was a copy under C:\Users\Public,
# and every folder from there down gives each signed-in user that right. How it slipped past: the temp place moved
# on Linux, where the change was run, and where the Windows copy is was nothing a test on Linux held. The class is
# a tier's own place for the sources deciding what its tests see. So the copy is under the VM account's own
# profile, and this holds the script to it: where it unpacks, where both of its runs start, and what the
# documents say.
def test_the_windows_runs_copy_of_the_sources_is_under_the_vm_accounts_own_profile():
    text = _read("scripts/test-windows-vm.sh")
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert "D=C:/Users/Public/appkata-test" in code and "P='$env:USERPROFILE/appkata-test'" in code      # (PowerShell reads the name, in the VM)
    (unpack,) = [line for line in code if "Expand-Archive" in line and "src.zip" in line]
    assert unpack.rstrip().endswith('Expand-Archive $D/src.zip $P/src"') and "New-Item -ItemType Directory -Force $P " in unpack, unpack
    # both runs start in the copy, and nothing runs in a copy under Public: that one is only removed, for a VM that has an older run's
    assert [line.split("cd ", 1)[1].split(";", 1)[0] for line in code if '"cd ' in line] == ["$P/src", "$P/src"]
    assert [line for line in code if "$D/src" in line.replace("$D/src.zip", "")] == [unpack]
    assert "Remove-Item -Recurse -Force $P/src, $D/src " in unpack
    assert "its place is that copy's `temp\\tests` (`%USERPROFILE%\\appkata-test\\src\\temp\\tests`)" in " ".join(_read("docs/testing.md").split())
    said = " ".join(_read("docs/build.md").split())
    assert "into the VM account's own profile (`%USERPROFILE%\\appkata-test\\src`:" in said
    assert "and the copy of the sources the tests run in under the VM account's profile (`appkata-test\\src`)" in said
    assert "C:\\Users\\Public\\appkata-test\\src" not in _read("docs/testing.md") + _read("docs/build.md")


def test_the_image_pins_in_versions_env_are_the_ones_deps_json_declares():
    """packaging/versions.env (what the scripts read) and .coworker/deps.json's container_images
    (what coworker reads) name the same pinned images (the 11-07 walk thru, step 5, item 3): a bump
    that changes one and not the other fails here."""
    import json
    with open(os.path.join(ROOT, "packaging", "versions.env")) as f:
        env = dict(re.findall(r"^(\w+_IMAGE)=(\S+)", f.read(), re.M))
    with open(os.path.join(ROOT, ".coworker", "deps.json")) as f:
        declared = json.load(f).get("container_images", [])
    named = {e["image"] for e in declared} | {b for e in declared for b in e.get("from", [])}
    pinned = {r for r in named if DIGEST.search(r)}
    assert env, "no *_IMAGE pins in packaging/versions.env"
    missing = {k: v for k, v in env.items() if v not in named}
    assert not missing, f"pinned in versions.env, not declared in deps.json's container_images: {missing}"
    extra = pinned - set(env.values())
    assert not extra, f"pinned in deps.json's container_images, not in versions.env: {sorted(extra)}"


def test_the_images_the_pinned_scripts_build_are_built_from_digests():
    """An image a script in FILES builds (deps.json's container_images, with `built`) names a digest for
    each base, as its Dockerfile takes it (the owner, 2026-12-23): the sandbox's images were declared
    from linuxmintd/...:latest, "on purpose", when test-sandbox.sh joined FILES, and a run could go red
    with no commit behind it. The desktop tiers' images (test-appimage.sh's, test-desktop-vm.sh's) the
    same, since those scripts joined."""
    import json
    with open(os.path.join(ROOT, ".coworker", "deps.json"), encoding="utf-8") as f:
        declared = json.load(f).get("container_images", [])
    built = {e["image"]: e for e in declared if e.get("built") in FILES}
    assert {"appkata-sandbox-mint22.3", "appkata-sandbox-lmde7", "appkata-qvm", "appkata-vmtools", "appkata-desktop-ubuntu22.04",
            "appkata-desktop-ubuntu24.04", "appkata-desktop-mint22.3", "appkata-desktop-lmde7", "appkata-mockups"} <= set(built), sorted(built)
    by_tag = {name: [b for b in e["from"] if not DIGEST.search(b)] for name, e in built.items()}
    assert not any(by_tag.values()), f"built from a tag, not a digest: {by_tag}"
    said = [name for name, e in built.items() if "not a digest" in e["why"]]
    assert not said, f"deps.json says these are taken by tag: {said}"
