"""Flatpak as a channel (R16.3.4, R16.4, R16.5, R16.6): per user, no elevation. Every
command goes through `run`, so tests can replace it."""

from __future__ import annotations

import configparser
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime

from . import applog, dbus
from .platform import child_env

FLATHUB = "flathub"
FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
FLATHUB_URL = "https://dl.flathub.org/repo/"      # the repository that file names: what a remote fetches from when it is Flathub


class FlatpakError(Exception):
    pass


def available() -> bool:
    return shutil.which("flatpak") is not None


# where a session says its languages, as flatpak asks GLib for them (`flatpak_get_current_locale_langs`),
# the messages' own first
_LANGUAGES_FROM = ("LC_MESSAGES", "LANG", "LC_ADDRESS", "LC_COLLATE", "LC_CTYPE", "LC_IDENTIFICATION", "LC_MONETARY",
                   "LC_MEASUREMENT", "LC_NAME", "LC_NUMERIC", "LC_PAPER", "LC_TELEPHONE", "LC_TIME")


def _env() -> dict:
    """flatpak's own words, untranslated, in the user's own languages otherwise.

    `parse_info` and `parse_log` read flatpak's labels ("Commit:", "Date:"), and `uninstall` and
    `unmask` its errors, and flatpak translates them all. Under another language a record got no
    commit, and a pending build no date (R16.5.7). So its messages are asked for in C:
    `LC_MESSAGES`, the one category they are translated by, and under "C" they don't follow
    `LANGUAGE` either.

    That category alone. `LC_ALL=C.UTF-8` said it of every category, and flatpak reads the others
    too: which languages of an app's and a runtime's `.Locale` extensions the user's installation
    fetches are the languages of the environment's categories and of `LANGUAGE`, and with none it
    fetches every language. So an install or an update made here took them all, where the user's
    own `flatpak` takes one (pr-review of #779, P1-4). `LC_ALL` overrides every category,
    `LC_MESSAGES` too: the user's own becomes `LANG`, which says the same of the others.

    `LC_MESSAGES` is a category flatpak reads languages from as well, and the one an app's own
    words are shown in: with it set to C, a session whose messages are in another language than
    `LANG` got the app without that language, and one with no other language got them all again
    (P2-6). So the user's languages go to flatpak in `LANGUAGE`, the messages' first: GLib reads
    it before any category, for every one of them, and gettext ignores it while `LC_MESSAGES` is
    C, so flatpak's own words stay untranslated. A `LANGUAGE` the user set is theirs, and stays."""
    env = child_env()           # the user's environment, as every program AppKata starts is given (CR1 #1027)
    everything = env.pop("LC_ALL", "")
    if everything:
        env = {name: value for name, value in env.items() if not name.startswith("LC_")}
        env["LANG"] = everything
    if not env.get("LANGUAGE"):
        theirs = [re.split("[.@]", env.get(name, ""))[0] for name in _LANGUAGES_FROM]      # `de_DE.UTF-8@euro`: `de_DE`
        theirs = list(dict.fromkeys(locale for locale in theirs if locale not in ("", "C", "POSIX")))
        if theirs:
            env["LANGUAGE"] = ":".join(theirs)
    env["LC_MESSAGES"] = "C"
    if not (env.get("LANG") or env.get("LC_CTYPE")):
        env["LC_CTYPE"] = "C.UTF-8"       # no locale at all: names and versions still come as UTF-8, and "C" is no language
    return env


def run(args: list[str], **kw) -> subprocess.CompletedProcess:
    return applog.run(["flatpak", *args], **{"env": _env(), **kw})


def _err(p: subprocess.CompletedProcess, what: str) -> FlatpakError:
    lines = [l for l in (p.stderr or "").strip().splitlines() if l.strip()]
    return FlatpakError(f"{what}: {lines[-1] if lines else 'flatpak failed'}")


def _scope(system: bool) -> str:
    return "--system" if system else "--user"


# ---------------------------------------------------------------- remotes
def remotes(system: bool = False) -> list[str]:
    p = run(["remotes", _scope(system), "--columns=name"])
    return [l.strip() for l in p.stdout.splitlines() if l.strip()] if p.returncode == 0 else []


def remote_facts(system: bool = False) -> dict[str, tuple[str, set[str]]] | None:
    """An installation's remotes, each with the address it fetches from ("" where it has none, as
    the remote an unsigned bundle's app is kept under) and its options as `flatpak remotes` words
    them, or None when flatpak couldn't list them: which says nothing of what remotes there are."""
    p = run(["remotes", _scope(system), "--columns=name,url,options"])
    if p.returncode:
        return None
    out: dict[str, tuple[str, set[str]]] = {}
    for line in p.stdout.splitlines():
        name, url, options = (line.split("\t") + ["", ""])[:3]
        if name.strip():
            out[name.strip()] = ("" if url.strip() == "-" else url.strip(), {o.strip() for o in options.split(",") if o.strip()})
    return out


def remote_urls(system: bool = False) -> dict[str, str]:
    """An installation's remotes, each with the address it fetches from; none where flatpak
    couldn't list them."""
    return {name: url for name, (url, _) in (remote_facts(system) or {}).items()}


def is_flathub(url: str) -> bool:
    """Whether a remote's address is Flathub's own repository (R16.1.2). With or without the slash
    that ends it, as flatpak itself takes two addresses for one; nothing else is read into it."""
    return bool(url) and url.rstrip("/") == FLATHUB_URL.rstrip("/")


def not_flathub(system: bool = False) -> str | None:
    """The address of this installation's remote named `flathub` where that isn't Flathub's own
    ("" for a remote with none), or None: there is no such remote, or it is Flathub."""
    url = remote_urls(system).get(FLATHUB)
    return None if url is None or is_flathub(url) else url


def has_remote(name: str = FLATHUB, system: bool = False) -> bool:
    """Whether this installation has the remote: the user's, where AppKata installs (R16.3.4),
    unless `system`. Each installation has its own remotes, and a command that names one sees only
    that one's. This answered for both at once, so with Flathub set up for all users alone, as
    Linux Mint ships it, "Add Flathub?" was never asked and every `--user` command that followed
    found no such remote (CR1.6-11).

    Flathub is the remote named `flathub` that fetches from Flathub's own repository (R16.1.2),
    and a remote of that name with any other address is not it (`not_flathub`). It was known by
    its name alone, and a name is anyone's to take: flatpak names the remote a bundle brings after
    the file its address ends in, so `https://elsewhere.example/flathub.flatpakrepo` became the
    user's `flathub`, and every Flathub install after it came from there, labeled Flathub's
    (pr-review of #779, B1-1)."""
    if name == FLATHUB:
        return is_flathub(remote_urls(system).get(name, ""))
    return name in remotes(system)


def remote_scope(name: str = FLATHUB) -> bool | None:
    """Where to read a remote's facts when nothing is installed from it yet: False for the user's
    installation when it has the remote, True for the system's when only that one has it, None when
    neither does. The answer is the `system` of remote_info, metadata and history_log."""
    return False if has_remote(name) else True if has_remote(name, True) else None


def remote_options(system: bool = False) -> dict[str, set[str]]:
    """An installation's remotes, each with its options as `flatpak remotes` words them
    ("no-gpg-verify", "no-enumerate"…)."""
    p = run(["remotes", _scope(system), "--columns=name,options"])
    out: dict[str, set[str]] = {}
    for line in p.stdout.splitlines() if p.returncode == 0 else []:
        name, _, options = line.partition("\t")
        if name.strip():
            out[name.strip()] = {o.strip() for o in options.split(",") if o.strip()}
    return out


def checks_signatures(remote: str, system: bool = False) -> bool:
    """Whether flatpak checks what it takes from this remote against the remote's key (R16.3.6):
    the installation has the remote, and signature checking isn't off for it (a remote added with
    `--no-gpg-verify`, or the `<app ID>-origin` remote an unsigned bundle leaves). A remote named
    `flathub` that isn't Flathub (`has_remote`) checks against a key nobody can name: what it
    serves was shown as "Signed by Flathub" (pr-review of #779, B1-1)."""
    options = remote_options(system).get(remote) if remote else None
    if options is None or "no-gpg-verify" in options:
        return False
    return remote != FLATHUB or has_remote(FLATHUB, system)


def add_flathub() -> None:
    """Asked once, before the first Flathub install (R16.3.4)."""
    p = run(["remote-add", "--user", "--if-not-exists", FLATHUB, FLATHUB_REPO])
    if p.returncode:
        raise _err(p, "couldn't add Flathub")


# ---------------------------------------------------------------- what's installed
@dataclass
class Installed:
    app_id: str
    version: str = ""
    origin: str = ""
    installation: str = "user"    # "user" or "system"
    commit: str = ""
    branch: str = "stable"


def listed(system: bool = False) -> dict[str, Installed] | None:
    """One installation's apps, or None when flatpak couldn't list them: the command failed, which
    says nothing of what is installed. A caller that removes what it doesn't find asks this one
    (CR1.2-10)."""
    scope = _scope(system)
    p = run(["list", "--app", scope, "--columns=application,version,origin,branch,active"])
    if p.returncode:
        return None
    out: dict[str, Installed] = {}
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 1 and parts[0].strip() and parts[0] not in out:
            g = parts + [""] * 5
            out[parts[0]] = Installed(parts[0], g[1], g[2], scope[2:], g[4], g[3] or "stable")
    return out


def installed() -> dict[str, Installed]:
    """Every installed app, user installs first (R4.5, R16.4.1). An installation that couldn't be
    listed adds nothing, so this can't tell "not installed" from "couldn't ask": `listed` can."""
    out: dict[str, Installed] = {}
    for system in (False, True):
        for app_id, i in (listed(system) or {}).items():
            out.setdefault(app_id, i)
    return out


def parse_info(text: str) -> dict:
    """`flatpak info` → {"version", "commit", "origin", "installation", "ref", ...} (keys lowercased)."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z -]*?):\s*(.*)$", line)
        if m:
            out[m.group(1).strip().lower()] = m.group(2).strip()
    return out


def info(app_id: str, system: bool = False) -> dict:
    p = run(["info", _scope(system), app_id])
    return parse_info(p.stdout) if p.returncode == 0 else {}


# ---------------------------------------------------------------- remote facts
def _on(app_id: str, branch: str = "") -> str:
    """The app as a remote is asked about it: its ID, or, for a copy that is installed, the ref of
    its own branch (`<ID>//<branch>`, for this computer's architecture). Asked by the ID alone,
    flatpak answers for the remote's default branch, whichever the copy is on, and where the
    remote has more than one branch of the app and none is the default it answers nothing:
    "Multiple branches available for <ID>, you must specify one of: ..."."""
    return f"{app_id}//{branch}" if branch else app_id


def remote_info(app_id: str, remote: str = FLATHUB, system: bool = False, branch: str = "") -> dict:
    """The newest build on the remote: version, commit, date (R16.1.5, R16.5.5), asked of the
    installation that has the remote (remote_scope). `branch`: an installed copy's own (`_on`)."""
    p = run(["remote-info", _scope(system), remote, _on(app_id, branch)])
    return parse_info(p.stdout) if p.returncode == 0 else {}


def build_date(info: dict) -> str:
    """When the build `remote_info` describes was made, as an ISO 8601 date, or "" where flatpak
    gave none it can be read from. flatpak prints a commit's date as "2026-09-24 10:00:00 +0000".
    Minimum age counts from it (R16.5.7, R9.5.2)."""
    try:
        return datetime.strptime(info.get("date", ""), "%Y-%m-%d %H:%M:%S %z").isoformat()
    except ValueError:
        return ""


def parse_log(text: str) -> list[dict]:
    """`flatpak remote-info --log` → [{"commit", "subject", "date"}], newest first (R16.5.7)."""
    out, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^\s*(Commit|Subject|Date|History):\s*(.*)$", line)
        if not m:
            continue
        k, v = m.group(1).lower(), m.group(2).strip()
        if k == "commit":
            cur = {"commit": v, "subject": "", "date": ""}
            out.append(cur)
        elif cur is not None and k in ("subject", "date"):
            cur[k] = v
    return out


def history_log(app_id: str, remote: str = FLATHUB, system: bool = False) -> list[dict]:
    p = run(["remote-info", _scope(system), "--log", remote, app_id])
    return parse_log(p.stdout) if p.returncode == 0 else []


def metadata(app_id: str, remote: str = FLATHUB, commit: str = "", system: bool = False, branch: str = "") -> str:
    """The app's metadata keyfile (its permissions, extra data) from the remote (R16.6), as the
    installation that has the remote sees it: an installed app's own, or remote_scope's.
    `branch`: an installed copy's own (`_on`)."""
    args = ["remote-info", _scope(system), "--show-metadata", remote, _on(app_id, branch)]
    if commit:
        args[3:3] = [f"--commit={commit}"]
    p = run(args)
    return p.stdout if p.returncode == 0 else ""


def installed_metadata(app_id: str, system: bool = False) -> str:
    p = run(["info", _scope(system), "--show-metadata", app_id])
    return p.stdout if p.returncode == 0 else ""


# ---------------------------------------------------------------- permissions (R16.6.3) and extra data (R16.6.2)
_FS_WORDS = {"host": "Whole file system", "host-os": "System files", "host-etc": "System settings",
             "home": "Home folder", "xdg-download": "~/Downloads", "xdg-documents": "~/Documents",
             "xdg-music": "~/Music", "xdg-pictures": "~/Pictures", "xdg-videos": "~/Videos",
             "xdg-desktop": "~/Desktop", "xdg-config": "Settings folder (~/.config)", "xdg-data": "~/.local/share",
             "xdg-run": "Session runtime folder"}
_SHARED = {"network": "Network", "ipc": None}
_SOCKETS = {"x11": "Display (X11)", "fallback-x11": None, "wayland": None, "pulseaudio": "Sound",
            "session-bus": "All session services", "system-bus": "All system services", "ssh-auth": "SSH keys",
            "pcsc": "Smart cards", "cups": "Printing", "gpg-agent": "GPG keys"}
_DEVICES = {"all": "Devices", "dri": None, "kvm": "Virtualization", "shm": None, "input": "Input devices"}


def _keyfile(text: str) -> configparser.RawConfigParser:
    cp = configparser.RawConfigParser(strict=False, interpolation=None, delimiters=("=",))
    cp.optionxform = str
    try:
        cp.read_string(text)
    except configparser.Error:
        pass
    return cp


def permissions(meta: str) -> list[str]:
    """Plain words for what the app may reach, in a stable order (R16.6.3)."""
    cp = _keyfile(meta)
    out: list[str] = []

    def vals(sec, key):
        return [v for v in (cp.get(sec, key, fallback="") or "").split(";") if v and not v.startswith("!")]

    for v in vals("Context", "shared"):
        w = _SHARED.get(v, v)
        if w:
            out.append(w)
    for v in vals("Context", "sockets"):
        w = _SOCKETS.get(v, v)
        if w:
            out.append(w)
    for v in vals("Context", "devices"):
        w = _DEVICES.get(v, v)
        if w:
            out.append(w)
    for v in vals("Context", "filesystems"):
        base, _, mode = v.partition(":")
        root, _, sub = base.partition("/")
        if root in _FS_WORDS and not sub:
            w = _FS_WORDS[root]
        elif root.startswith("~") or root.startswith("/"):
            w = base
        elif root in _FS_WORDS:
            w = _FS_WORDS[root].split(" (")[0].rstrip("/") + "/" + sub if root.startswith("xdg-") else base
        else:
            w = base
        out.append(w + (" (read-only)" if mode == "ro" else ""))
    if cp.has_section("Session Bus Policy"):
        for name, level in cp.items("Session Bus Policy"):
            if level in ("talk", "own"):
                out.append(f"Session service {name}")
    if cp.has_section("System Bus Policy"):
        for name, level in cp.items("System Bus Policy"):
            if level in ("talk", "own"):
                out.append(f"System service {name}")
    return list(dict.fromkeys(out))


def added_permissions(old: list[str], new: list[str]) -> list[str]:
    """What an update asks for that the installed version didn't have (R16.6.3)."""
    return [p for p in new if p not in old]


def extra_data_host(meta: str) -> str:
    """The host an extra-data Flatpak downloads its program from, or "" (R16.6.2)."""
    cp = _keyfile(meta)
    if not cp.has_section("Extra Data"):
        return ""
    uri = cp.get("Extra Data", "uri", fallback="")
    m = re.match(r"^\w+://([^/:]+)", uri)
    return m.group(1) if m else (uri or "elsewhere")


# ---------------------------------------------------------------- changing things
_PCT = re.compile(r"(\d{1,3})%")


def _stream(args: list[str], progress=None, cancel=None) -> subprocess.CompletedProcess:
    """Run a long flatpak command, reporting its percentage to progress(done, total)."""
    if progress is None and cancel is None:
        return run(args, timeout=3600)
    p = subprocess.Popen(["flatpak", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, env=_env())
    out = []
    for line in iter(p.stdout.readline, ""):
        out.append(line)
        if cancel and cancel():
            p.terminate()
            break
        m = _PCT.findall(line)
        if m and progress:
            progress(min(100, int(m[-1])), 100)
    err = p.stderr.read()
    p.wait()
    return subprocess.CompletedProcess(p.args, p.returncode, "".join(out), err)


def install(app_id: str, remote: str = FLATHUB, progress=None, cancel=None) -> Installed:
    p = _stream(["install", "--user", "--noninteractive", "-y", remote, app_id], progress, cancel)
    if p.returncode:
        raise _err(p, f"couldn't install {app_id}")
    i = info(app_id)
    return Installed(app_id, i.get("version", ""), i.get("origin", remote), "user", i.get("commit", ""),
                     i.get("branch", "stable"))


# flatpak's own service for changing the system's installation as a user. polkit decides who may,
# and asks for the administrator password through the desktop's agent unless the call's flags
# forbid asking: for Uninstall that flag is 4, which is what `flatpak uninstall` sends when given
# `--noninteractive` or `-y`.
SYSTEM_HELPER = "org.freedesktop.Flatpak.SystemHelper"
HELPER_PATH = "/org/freedesktop/Flatpak/SystemHelper"
HELPER_MAY_ASK = 0                # Uninstall's flags: none of keep-ref (1), force-remove (2), no-interaction (4)
PASSWORD_WAIT = 3600              # seconds the helper's answer is waited for: the user is typing a password
_NO_HELPER = tuple("org.freedesktop.DBus.Error." + e for e in ("ServiceUnknown", "NameHasNoOwner", "Spawn.", "AuthFailed", "Disconnected"))


def _helper_uninstall(app_id: str, ref: str, with_it: tuple = ()) -> bool:
    """Have flatpak's system helper uninstall `ref` from the system's installation, free to ask for
    the administrator password. False when there is no helper to ask (no system bus, or none on
    it); raises FlatpakError with the helper's own words when it refuses (the prompt was
    dismissed, or no agent could show one).

    Then the refs in `with_it` (`removed_with`), on the same connection: polkit keeps the
    password just typed, and uninstalling an app implies uninstalling a runtime in flatpak's
    policy. One of them the helper doesn't remove stays, as it does for the command, where such
    an operation may fail: the app is gone either way."""
    said = logging.getLogger("appkata.cmd")
    said.info("asking flatpak's system helper to uninstall %s", ref)
    try:
        with dbus.Connection() as bus:
            def ask(of: str) -> None:
                bus.call(SYSTEM_HELPER, HELPER_PATH, SYSTEM_HELPER, "Uninstall", "uss", [HELPER_MAY_ASK, of, ""],
                         interactive=True, timeout=PASSWORD_WAIT)
            try:
                ask(ref)
            except dbus.DBusError as e:
                if e.name.startswith(_NO_HELPER):
                    return False
                if not e.name.endswith(".NotInstalled"):
                    raise FlatpakError(f"couldn't uninstall {app_id}: {str(e).removeprefix(e.name + ': ')}") from None
            for other in with_it:
                said.info("asking flatpak's system helper to uninstall %s with it", other)
                try:
                    ask(other)
                except (OSError, dbus.DBusError) as e:
                    said.warning("%s stays installed: %s", other, e)
    except OSError:
        return False
    return True


def removed_with(app_id: str, ref: str, system: bool = True) -> list[str]:
    """The refs `flatpak uninstall` removes with an app (`ref`, as `flatpak info` gives it), of
    those the installation has: the extensions its metadata names (`[Extension <name>]`) that
    are marked `autodelete`, hold translations (`<name>.Locale`, or `locale-subset`) or debug
    files (`<name>.Debug`), on the app's architecture and on the branches the metadata gives
    (`versions`, else `version`, else the app's own); and, for one marked `subdirectories` that
    isn't installed under its own name, the refs named under it. As flatpak finds them
    (`flatpak_dir_find_local_related_for_metadata`, `add_related`, and the uninstall of each
    related ref with `delete` set in flatpak-transaction.c). Nothing else goes: not an extension
    the app only uses, nor another branch's."""
    _, _, arch, branch = (ref.split("/") + [""] * 3)[:4]
    cp = _keyfile(installed_metadata(app_id, system))
    p = run(["list", _scope(system), "--runtime", "--all", "--columns=ref"])       # --all: the list leaves .Locale and .Debug out without it
    there = [line.strip().removeprefix("runtime/") for line in p.stdout.splitlines() if line.strip()] if p.returncode == 0 else []
    out = []
    for group in cp.sections():
        if not group.startswith("Extension "):
            continue
        name = group[len("Extension "):].split("@")[0].strip()

        def marked(key: str) -> bool:
            return cp.get(group, key, fallback="").strip() in ("true", "1")
        if not (name and (marked("autodelete") or marked("locale-subset") or name.endswith((".Locale", ".Debug")))):
            continue
        versions = [v.strip() for v in cp.get(group, "versions", fallback="").split(";") if v.strip()]
        for on in versions or [cp.get(group, "version", fallback="").strip() or branch]:
            if f"{name}/{arch}/{on}" in there:
                out.append(f"{name}/{arch}/{on}")
            elif marked("subdirectories"):
                out += [r for r in there if r.startswith(name + ".") and r.endswith(f"/{arch}/{on}")]
    return ["runtime/" + r for r in dict.fromkeys(out)]


def uninstall(app_id: str, system: bool = False) -> None:
    """The app's data in ~/.var/app is kept (R16.4.3).

    A copy installed for all users that the command can't uninstall is then uninstalled by
    flatpak's system helper, asked directly so that it may ask for the administrator password
    (R16.4.2). Told `--noninteractive` or `-y`, flatpak forbids its helper to ask, and told
    neither it wants a terminal to confirm on: so for a user polkit doesn't let through
    unasked, anyone outside the administrators' group, the command failed at once, "Flatpak
    system operation Uninstall not allowed for user", and no prompt was ever shown (CR1.6-29).
    With no helper to ask, the command's own error stands.

    The helper uninstalls the one ref it is given, where the command removes the app's related
    refs with it. So it is asked for each of those too (`removed_with`, read while the app is
    still there to say): the app's `.Locale` and `.Debug` stayed in the system's installation,
    owned by nothing, for a user who can't remove them (pr-review of #779, B1-5)."""
    p = run(["uninstall", _scope(system), "--noninteractive", "-y", app_id])
    if not p.returncode or "not installed" in (p.stderr or "").lower():
        return
    ref = info(app_id, True).get("ref", "") if system else ""
    if not (ref and _helper_uninstall(app_id, ref, tuple(removed_with(app_id, ref)))):
        raise _err(p, f"couldn't uninstall {app_id}")


def update(app_id: str, system: bool = False, commit: str = "", progress=None, cancel=None) -> dict:
    """Update to the newest build, or to `commit` (an older version, R16.5.7)."""
    args = ["update", _scope(system), "--noninteractive", "-y"] + ([f"--commit={commit}"] if commit else []) + [app_id]
    p = _stream(args, progress, cancel)
    if p.returncode:
        raise _err(p, f"couldn't update {app_id}")
    return info(app_id, system)


def mask(app_id: str, system: bool = False) -> None:
    """Pinning (R16.5.6): stops every updater, the desktop's store included."""
    p = run(["mask", _scope(system), app_id])
    if p.returncode:
        raise _err(p, f"couldn't pin {app_id}")


def unmask(app_id: str, system: bool = False) -> None:
    p = run(["mask", _scope(system), "--remove", app_id])
    if p.returncode and "no current mask" not in (p.stderr or "").lower():
        raise _err(p, f"couldn't unpin {app_id}")


def parse_updates(text: str) -> dict[str, dict]:
    out = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if parts and parts[0].strip():
            g = parts + ["", ""]
            out[parts[0].strip()] = {"version": g[1].strip(), "commit": g[2].strip()}
    return out


def updates(system: bool = False) -> dict[str, dict]:
    """Apps with a newer build on their remote (R16.5.5)."""
    p = run(["remote-ls", "--updates", _scope(system), "--app", "--columns=application,version,commit"])
    return parse_updates(p.stdout) if p.returncode == 0 else {}


# ---------------------------------------------------------------- history (R16.5.4)
@dataclass
class Change:
    time: str
    change: str          # "install", "update", "uninstall", "deploy install"…
    app_id: str
    commit: str = ""
    installation: str = ""
    tool: str = ""       # "flatpak", "gnome-software", "plasma-discover"…
    extra: dict = field(default_factory=dict)


def parse_history(text: str) -> list[Change]:
    out = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        g = parts + [""] * 7
        ref = g[2]
        app = ref.split("/")[1] if ref.count("/") >= 2 else ref
        out.append(Change(g[0].strip(), g[1].strip(), app.strip(), g[3].strip(), g[4].strip(), g[5].strip()))
    return out


def history(since: str = "") -> list[Change]:
    args = ["history", "--columns=time,change,ref,commit,installation,tool"]
    if since:
        args.append(f"--since={since}")
    p = run(args)
    return parse_history(p.stdout) if p.returncode == 0 else []


TOOL_NAMES = {"gnome-software": "GNOME Software", "plasma-discover": "Discover", "discover": "Discover",
              "mintinstall": "Software Manager", "mintupdate": "Update Manager", "flatpak": "flatpak",
              "appkata": "AppKata", "python3": "AppKata"}


def tool_name(tool: str) -> str:
    return TOOL_NAMES.get(os.path.basename(tool or ""), tool or "")
