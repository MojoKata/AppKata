"""Windows specifics (R15): elevation, who an app is for, installers and their Uninstall
entries, shortcuts, junctions, command links, permissions, Authenticode, Mark of the Web, and
registering with Windows. The decisions are pure functions, tested on any OS; the calls into
Windows (ctypes, winreg, PowerShell) are made only on Windows."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import subprocess
import threading
import time

log = logging.getLogger("appkata.windows")

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPKATA_UNINSTALL_KEY = "{8E3B9C51-6A2D-4F7E-B1C4-3D5A7E9F0B12}_is1"     # AppKata's own setup (packaging/windows/appkata.iss)
SHIM_MARK = "@rem made by AppKata"

# well-known SIDs, so nothing depends on the language Windows runs in
ADMINS, SYSTEM, USERS, AUTH_USERS, CREATOR_OWNER, TRUSTED_INSTALLER = (
    "S-1-5-32-544", "S-1-5-18", "S-1-5-32-545", "S-1-5-11", "S-1-3-0",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")
# OWNER RIGHTS is no account: an entry that names it is the folder's own owner's, whoever that is (acl_problem, above_problem, makes_folders)
OWNER_RIGHTS = "S-1-3-4"


# ---------------------------------------------------------------- folders (R15.4)
def local_appdata() -> str:
    return os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")


def programs_for_me() -> str:
    return os.path.join(local_appdata(), "Programs")


def programs_for_everyone() -> str:
    return (os.environ.get("SystemDrive") or "C:") + "\\Programs"


def command_dir_default() -> str:
    return os.path.join(local_appdata(), "AppKata", "bin")


def start_menu(scope: str) -> str:
    """The Start menu's Programs folder: the user's, or all users' (R15.5)."""
    if scope == "everyone":
        return all_users_programs()
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs")


# Where the all-users Start menu is, by the computer's own registration of it and by nothing of the
# environment (R15.5; CR1, #784). Windows keeps the folder as `%ProgramData%\Microsoft\Windows\Start
# Menu\Programs` (HKLM, `User Shell Folders`), and `ProgramData` as `%SystemDrive%\ProgramData`
# (HKLM, `ProfileList`): both under a key only administrators write. Every way of asking the shell
# for the folder fills those two names in from the environment of the process that asks:
# SHGetFolderPathW, which this was, SHGetKnownFolderPath, and .NET's
# `GetFolderPath('CommonPrograms')`, which the script with administrator rights called. And that
# environment is whatever started the process said, or what the user's own settings say
# (`HKCU\Environment`, which any program of the user's writes, and Windows builds the user's
# environment from it, `ProgramData` and `SystemDrive` too). So #784's remedy, "asks Windows
# itself", still made and deleted the shortcut in a folder of the environment's choosing: with
# `ProgramData` naming a folder with a Start menu's folders in it, the script made the app's
# shortcut there and said it had; with one naming none it failed. Found by the first run on
# Windows after #780, whose tests name another `ProgramData`. Windows' own function for filling in
# such names for no user (ExpandEnvironmentStringsForUser) reads `SystemDrive` from the process
# too. So the two names are filled in here, and by the script the same way (`$menu` in _ALL_USERS):
# `SystemDrive` is the drive of Windows' system folder, which Windows itself says
# (GetSystemDirectoryW), and `ProgramData` is its registration with that drive. A registration
# with any other name in it, or that is on no disk fixed in the computer, is none.
PROFILE_LIST = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
SHELL_FOLDERS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def registered(key: str, value: str) -> str:
    """A text value of the computer's own registry (HKLM, its 64-bit view), as it is written
    there: a name between `%` in it is not filled in. "" for a value that isn't text."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
        got = winreg.QueryValueEx(k, value)[0]
    return got if isinstance(got, str) else ""


def filled(text: str, name: str, value: str) -> str:
    """`text` with `%name%` in it, in any case of its letters, replaced by `value`: once, which
    is how a folder's registration has one. Found in `text` itself, never in a lowered copy: a
    letter that lowers to two ("İ") would move the cut (CR1 #815, L2). ASCII letters only, a
    part of what the script's OrdinalIgnoreCase finds: where the two differ, a `%` is left here,
    and the folder is refused."""
    return re.sub(re.escape(f"%{name}%"), lambda _: value, text, count=1, flags=re.I | re.A)


def all_users_programs() -> str:
    """The all-users Start menu's Programs folder: the folder the script with administrator
    rights makes and deletes a shortcut in (all_users_script, which reads it the same way). It
    is the computer's own registration of that folder, with `ProgramData` and `SystemDrive`
    filled in from the registry and from Windows' system folder, and nothing from the
    environment (above). An OSError when Windows names none: no registration, one with another
    name in it, or one on no disk fixed in the computer."""
    try:
        data = filled(registered(PROFILE_LIST, "ProgramData"), "SystemDrive", system_folder()[:2])
        menu = filled(registered(SHELL_FOLDERS, "Common Programs"), "ProgramData", data)
        if not menu or "%" in menu or not drive_root(menu) or drive_type(drive_root(menu)) != DRIVE_FIXED:
            raise OSError(f"its registration is {menu!r}")
    except OSError as e:
        raise OSError(e.errno, f"Windows names no all-users Start menu ({e.strerror or e})") from None
    return menu


# ---------------------------------------------------------------- names and paths (R15.16)
# A device's name, as Windows reads one in a file's name: the part before the first dot, less the
# spaces that end it ("con .txt" is the console as "con.txt" is), and the words are these, COM and
# LPT with a superscript digit among them (CR1, #365).
RESERVED = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³]) *(\..*)?$", re.I | re.S)


def safe_name(name: str) -> str:
    """A file or folder name Windows accepts: no reserved device names, no trailing dot or space."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name or "") or "_"
    if RESERVED.match(name):
        name = "_" + name
    if name[-1] in ". ":
        name = name.rstrip(". ") + "_"
    return name


def shortcut_name(name: str, scope: str = "me") -> str:
    """The file name of an app's Start-menu shortcut, without its `.lnk` (R15.5): the app's name as
    Windows accepts it (safe_name). In the all-users Start menu ("everyone") it is the name's
    letters, digits and spaces, `.`, `-` and `_` alone, with `_` for each other character: that
    name is handed to a step that runs with administrator rights (all_users_script), and the app's
    own project chooses the app's name. Letters and digits are any script's (日本語アプリ stays as it
    is), with the marks that belong to them; a character that only directs how text is laid out is
    none of them."""
    if scope == "everyone":
        import unicodedata
        name = "".join(c if c in " .-_" or unicodedata.category(c)[0] in "LMN" else "_" for c in name or "")
    return safe_name(name)


def long_path(path: str) -> str:
    """Prefix a long path with \\\\?\\ so it works without Windows' long-path setting."""
    if not IS_WINDOWS or path.startswith("\\\\?\\") or len(path) < 240:
        return path
    p = os.path.abspath(path)
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


# ---------------------------------------------------------------- installers (R15.7)
SILENT = {"inno": "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART", "nsis": "/S", "electron": "/S",
          "wix": "/quiet /norestart", "installshield": "/s", "squirrel": "--silent"}
SCOPE_ARGS = {      # exe kind → (just me, everyone); "" where the installer decides
    "inno": ("/CURRENTUSER", "/ALLUSERS"),
    "electron": ("/currentuser", "/allusers"),
}
ONLY_FOR_ME = {"squirrel", "msix"}
BARE_SWITCH = re.compile(r"[-/]{1,2}[A-Za-z0-9][A-Za-z0-9_+-]*")      # an argument with no value: it can name no file (installer_command)
NOT_NSIS = {"inno", "wix", "installshield", "squirrel"}     # the kinds whose command line has no NSIS `/D=` (installer_command)
# The codes of the warnings the install dialog's Install for row shows for an installer that can be asked for either
# scope (R15.7.2; their words are wording.TABLE's): a review says the installer doesn't install for that choice
# (a Trust's, with its name, or the user's own), or this computer saw it install for the other when asked for it.
TRUST_SAYS_NOT_ME, TRUST_SAYS_NOT_EVERYONE = "installer-trust-not-me", "installer-trust-not-everyone"
OWN_SAYS_NOT_ME, OWN_SAYS_NOT_EVERYONE = "installer-own-not-me", "installer-own-not-everyone"
DID_EVERYONE_FOR_ME, DID_ME_FOR_EVERYONE = "installer-did-everyone", "installer-did-me"
# ...and of the note under the row (install_for_notes)
FOR_ME, FOR_EVERYONE = "note.install-for-me", "note.install-for-everyone"
FOR_INSTALLER_ME, FOR_INSTALLER_EVERYONE = "note.install-for-installer-me", "note.install-for-installer-everyone"
FOR_INSTALLER_DECIDES = "note.install-for-installer-decides"


def install_for_notes() -> dict:
    """The note under the install dialog's Install for row, for each case the row can be in (R15.7.2), by the
    case's name, which the dialog works out in one place (InstallDialog.qml's `scopeCase`) from the card chosen:
    "me" and "everyone", of a portable program or of an installer with that scope alone; "me-asked" and
    "everyone-asked", of an installer asked for the scope chosen; and of an installer that decides its scope
    itself, "installer-me" and "installer-everyone" where what it installed for is recorded of the installed app
    (installer_installed_for), else "installer-decides"."""
    from . import wording
    return {"me": wording.say(FOR_ME, asked="no"), "me-asked": wording.say(FOR_ME, asked="yes"),
            "everyone": wording.say(FOR_EVERYONE, portable="yes"), "everyone-asked": wording.say(FOR_EVERYONE, portable="no"),
            "installer-me": wording.say(FOR_INSTALLER_ME), "installer-everyone": wording.say(FOR_INSTALLER_EVERYONE),
            "installer-decides": wording.say(FOR_INSTALLER_DECIDES)}


def installer_installed_for(record: dict | None) -> str:
    """"me" or "everyone" where an installed app's record is of an installer that decides its scope itself and
    says which it installed for (R15.4.1: "what it installed for is recorded"); "" for any other record, and none."""
    record = record or {}
    kind = record.get("installer") or ""
    decides = bool(kind) and kind != "msi" and scopes("exe", kind) == []
    return record["scope"] if decides and record.get("scope") in ("me", "everyone") else ""


def install_facts(asked: str, got: str) -> dict:
    """What one run of an installer says of it, as the two facts AppKata keeps of an installer that can be asked
    for either scope (R15.7.2): {"me": whether it installs for one account when asked to, "everyone": whether it
    installs for everyone when asked to}, with only the facts this run showed. Asked for one scope and installed
    for it: that one is so. Asked for one and installed for the other: the one asked is not so, and the other is,
    since it did install for it. Nothing for a scope that is neither."""
    if asked not in ("me", "everyone") or got not in ("me", "everyone"):
        return {}
    return {asked: True} if asked == got else {asked: False, got: True}


def scopes(kind: str, exe_kind: str = "") -> list[str]:
    """Which of "me" and "everyone" an installer can be asked for; [] when it decides itself."""
    if kind in ("zip",) or (kind == "exe" and exe_kind == "portable"):
        return ["me", "everyone"]
    if kind == "msi" or (kind == "exe" and exe_kind in SCOPE_ARGS):
        return ["me", "everyone"]
    if kind == "msix" or exe_kind in ONLY_FOR_ME:
        return ["me"]
    return []


def installer_command(kind: str, exe_kind: str, file: str, scope: str, log_file: str = "",
                      declared: list[str] | None = None) -> tuple[str, str, bool]:
    """(program, arguments, elevate) to run an installer silently for a scope (R15.7.2).
    An installer AppKata doesn't recognize runs interactively and decides for itself.

    `declared` is the silent-install arguments of the project's manifest (R2.7.1): they stand in
    place of the ones AppKata knows for the installer's kind, and make a silent run of an
    installer it doesn't recognize. Each is one argument of the installer's own command line,
    quoted as Windows' programs read one (list2cmdline), so none of them ends one argument and
    starts another, and nothing reads them as a shell would.

    All but one: NSIS reads `/D=`, the folder to install to, to the end of its line, quotes and
    all. It "must be the last parameter used in the command line and must not contain any quotes,
    even if the path contains spaces". So for an NSIS installer, electron-builder's too, and for
    one AppKata doesn't recognize (a project that gives it `/D=` says it is one), a declared
    `/D=` is written last and as it stands, after the scope's argument, which comes after every
    other declared one. Between quotes, NSIS installed to its default folder; and written before
    the scope's argument, an electron-builder installer took `/currentuser` as part of the
    folder's name and never read the scope (PR #1096's review, P1-2, and its Windows run).

    They are the installer's own: an `.msi` runs through msiexec, Windows' program and not the
    project's, and takes none.

    An installer AppKata itself starts with administrator rights (`elevate`, R15.7.5) is given
    nothing that names a file or a folder for it to write (:func:`run_elevated`): it would write
    there as an administrator, at a path the project chose, which another account may be able to
    change (`/LOG=<path>`, `/SAVEINF=`, `/DIR=`, `/D=`). So for that run the
    declared arguments count only where each is a bare switch (`/SILENT`, `/SP-`, `--silent`:
    BARE_SWITCH); with any other among them, the installer runs with the arguments AppKata knows
    for its kind, as with no manifest. Every argument of an elevated installer was AppKata's own
    constant before the manifest's were passed (PR #1096's review, P1-11)."""
    if kind == "msi":
        args = f'/i "{file}" ' + msi_arguments(scope, log_file)
        return "msiexec.exe", args, scope == "everyone"
    declared = list(declared or [])
    me, everyone = SCOPE_ARGS.get(exe_kind, ("", ""))
    extra = everyone if scope == "everyone" else me
    if scope == "everyone" and everyone and not all(BARE_SWITCH.fullmatch(a) for a in declared):
        declared = []           # the kinds that are elevated each have arguments of AppKata's own (SILENT)
    if not declared and not SILENT.get(exe_kind):
        return file, "", False
    folder = [a for a in declared if a.startswith("/D=")] if exe_kind not in NOT_NSIS else []
    silent = subprocess.list2cmdline([a for a in declared if a not in folder]) if declared else SILENT[exe_kind]
    return file, " ".join(w for w in (silent, extra, *folder) if w), bool(scope == "everyone" and everyone)


def msi_arguments(scope: str, log_file: str = "") -> str:
    """What follows `/i "<file>"` on msiexec's command line (R15.7.2)."""
    args = "/qn /norestart" + (f' /l*v "{log_file}"' if log_file else "")
    return args + (" ALLUSERS=1" if scope == "everyone" else " ALLUSERS=2 MSIINSTALLPERUSER=1")


def exe_kind_from_release(asset_names: list[str]) -> str:
    """Installers that announce themselves through the release's other files: electron-builder
    publishes latest.yml, Squirrel.Windows a RELEASES file and .nupkg packages."""
    names = {n.lower() for n in asset_names}
    if "releases" in names or any(n.endswith("-full.nupkg") for n in names):
        return "squirrel"
    if "latest.yml" in names:
        return "electron"
    return ""


EXIT = {0: "ok", 3010: "restart", 1641: "restart", 1602: "cancelled", 1223: "cancelled", 1618: "busy",
        1638: "ok"}          # 1638: a newer version is already installed


def exit_meaning(code: int) -> str:
    """ok, restart (done, Windows must restart), cancelled, busy (another install runs) or failed."""
    return EXIT.get(code, "failed")


# ---------------------------------------------------------------- Uninstall entries (R15.8)
ENTRY_TEXT = ("DisplayName", "DisplayVersion", "UninstallString", "QuietUninstallString", "InstallLocation", "DisplayIcon", "Publisher")


def uninstall_entries() -> dict[str, dict]:
    """Every Uninstall registry entry: HKCU, and HKLM in its 64-bit and 32-bit views.

    The registry holds what any program wrote, and each of `ENTRY_TEXT` is read as text by
    whatever takes an entry: one that is a number, bytes or a list (REG_DWORD, REG_BINARY,
    REG_MULTI_SZ) is left out here, as if the entry had none, so that no reader meets it. One
    unrelated key with such a DisplayName made every read of all the entries raise: the scan for
    outside installs, and a same-version install after its installer ran (PR #1037's review, P1-2)."""
    if not IS_WINDOWS:
        return {}
    import winreg
    out: dict[str, dict] = {}
    for hive, hname, views in ((winreg.HKEY_CURRENT_USER, "HKCU", [0]),
                               (winreg.HKEY_LOCAL_MACHINE, "HKLM", [winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY])):
        for view in views:
            try:
                root = winreg.OpenKey(hive, UNINSTALL, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with root:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(root, sub) as k:
                            e = {"hive": hname, "key": sub, "wow32": view == winreg.KEY_WOW64_32KEY}
                            for v in (*ENTRY_TEXT, "WindowsInstaller", "SystemComponent"):
                                try:
                                    value = winreg.QueryValueEx(k, v)[0]
                                except OSError:
                                    continue
                                if isinstance(value, str) or v not in ENTRY_TEXT:
                                    e[v] = value
                    except OSError:
                        continue
                    out[entry_id(e)] = e
    return out


def entry_id(e: dict) -> str:
    return f"{e['hive']}{'32' if e.get('wow32') else ''}\\{e['key']}"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


# The version and architecture words a display name ends in: " 2.16.58.2 x64", " version 2.47.1", " (64-bit)".
NAME_END = re.compile(r"(\s+(version\s+)?\(?(x64|x86|64-bit|32-bit|\d[\d.]*)\)?)+\s*$", re.I)


# The fewest letters and digits a name has for an entry to be an app's by its name alone: the scan for outside
# installs' minimum (foreign.scan), so what one takes for the app the other does too.
NAME_MIN = 3


def _name_forms(display: str) -> set[str]:
    """An Uninstall entry's display name as an app is known by it: whole, and without the
    architecture or version it ends in ("WinMerge 2.16.58.2 x64", and Inno Setup's own form when
    a setup names none, "Git version 2.47.1").

    Only what it ends in: the cut ran from the first number or architecture anywhere in the name,
    so "Paint 3D" was also "paint" and "Notepad 2 Plus" "notepad", the names of other products
    (CR1, #363; PR #1037's review, P1-3)."""
    return {_norm(display), _norm(NAME_END.sub("", display or ""))} - {""}


def changed_entry(before: dict[str, dict], after: dict[str, dict], names: list[str], recorded: dict | None = None) -> dict | None:
    """The Uninstall entry of the app an installer installed. It is the one the installer made or
    changed: new, or with a new version; the one whose name matches the app when there are several.

    An installer that puts back the version already there changes no entry. The app's entry is
    then `recorded`, the one its record has, while it is still there: it was the installer's own
    when it was taken, and its name needn't be the app's ("Foo Tool"), so a name never comes
    before it (PR #1037's review, P1-1).

    An app that was installed before AppKata had a record of it got none that way, and couldn't
    be uninstalled (CR1, #999). The entry is then the one that was there, known by the app's name
    alone: its display name is one of `names`, whole or without the version it ends in, as an
    installed app is known (:func:`inventory`). That is a closer match than among the changed ones, since nothing else
    says the installer wrote it. Several such entries: unknown. A name under `NAME_MIN` letters
    is none here, as it is none to the scan for outside installs, which then never said the app
    was already installed: "Go 1.22" isn't the entry of an app from x/go (PR #1037's review, P1-5).
    Nor is a hidden entry (`SystemComponent`) ever taken by its name, for the same reason: the scan
    doesn't count it, and it is often a part of something else, which an uninstall would take from
    under its owner (PR #1037's review, P1-7)."""
    wants = [_norm(n) for n in names if _norm(n)]
    changes = [e for k, e in after.items() if k not in before or before[k].get("DisplayVersion") != e.get("DisplayVersion")]
    changes = [e for e in changes if not e.get("SystemComponent")] or changes
    if not changes:
        if recorded and recorded.get("hive") and recorded.get("key") and entry_id(recorded) in after:
            return after[entry_id(recorded)]
        named = {n for n in wants if len(n) >= NAME_MIN}
        same = [e for e in after.values() if not e.get("SystemComponent") and _name_forms(e.get("DisplayName", "")) & named]
        return same[0] if len(same) == 1 else None
    for e in changes:
        dn = _norm(e.get("DisplayName", ""))
        if dn and any(w in dn or dn in w for w in wants):
            return e
    return changes[0] if len(changes) == 1 else None


def find_entry(entries: dict[str, dict], names: list[str]) -> dict | None:
    """An existing entry for an app, by its display name (used to find AppKata's own and foreign installs)."""
    wants = [_norm(n) for n in names if _norm(n)]
    for e in entries.values():
        if _norm(e.get("DisplayName", "")) in wants:
            return e
    return None


def split_command(cmd: str) -> tuple[str, str]:
    """A command line from the registry, as (program, arguments)."""
    cmd = (cmd or "").strip()
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        return (cmd[1:end], cmd[end + 1:].strip()) if end > 0 else (cmd.strip('"'), "")
    m = re.match(r"(.+?\.exe)(\s.*)?$", cmd, re.I)
    if m:
        return m.group(1), (m.group(2) or "").strip()
    parts = cmd.split(" ", 1)
    return parts[0], parts[1] if len(parts) > 1 else ""


def uninstall_command(entry: dict, exe_kind: str = "") -> tuple[str, str, bool]:
    """(program, arguments, elevate) that removes what an entry describes (R15.8.2)."""
    elevate = entry.get("hive") == "HKLM"
    if entry.get("QuietUninstallString"):
        prog, args = split_command(entry["QuietUninstallString"])
        return prog, args, elevate
    if entry.get("WindowsInstaller") == 1 or re.match(r"^\{[0-9A-F-]{36}\}$", entry.get("key", ""), re.I) and \
            "msiexec" in (entry.get("UninstallString") or "").lower():
        return "msiexec.exe", f"/x {entry['key']} /qn /norestart", elevate
    prog, args = split_command(entry.get("UninstallString", ""))
    if not prog:
        return "", "", elevate
    low = args.lower()
    if exe_kind == "squirrel" or os.path.basename(prog).lower() == "update.exe":
        extra = "" if "-s" in low.split() else "-s"
    elif exe_kind == "inno" or re.match(r"unins\d+\.exe$", os.path.basename(prog), re.I):
        extra = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
    elif exe_kind == "wix" or "/uninstall" in low:
        extra = "" if "/quiet" in low else "/quiet /norestart"
    elif exe_kind in ("nsis", "electron"):
        extra = "" if "/s" in low.split() else "/S"
    else:
        extra = ""
    return prog, (args + " " + extra).strip(), elevate


# ---------------------------------------------------------------- running programs (R15.2)
def _set_for_new_processes(name: str, value: str | None) -> None:
    """Set or (None) remove a name in Windows' own environment of this process, which is what a new
    process is given when it is given none. Python's `os.environ` and the C runtime's copy, which
    Qt reads, are other copies and stay as they are."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetEnvironmentVariableW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    kernel32.SetEnvironmentVariableW.restype = wintypes.BOOL
    kernel32.SetEnvironmentVariableW(name, value)


def _dll_folder() -> str:
    """The folder this process has told Windows' loader to look in before Windows' own
    (SetDllDirectory), "" where it has named none. A new process inherits it."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetDllDirectoryW.argtypes, kernel32.GetDllDirectoryW.restype = [wintypes.DWORD, wintypes.LPWSTR], wintypes.DWORD
    size = kernel32.GetDllDirectoryW(0, None)           # with its ending zero; 0 where there is none
    if not size:
        return ""
    folder = ctypes.create_unicode_buffer(size)
    kernel32.GetDllDirectoryW(size, folder)
    return folder.value


def _set_dll_folder(folder: str | None) -> None:
    """Name that folder for this process and each one it starts from now, or (None) name none:
    Windows' own order, as a program started from Explorer has it."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetDllDirectoryW.argtypes, kernel32.SetDllDirectoryW.restype = [wintypes.LPCWSTR], wintypes.BOOL
    if not kernel32.SetDllDirectoryW(folder):
        raise ctypes.WinError(ctypes.get_last_error())


# Where the Windows build keeps the libraries its start puts in `PATH` for Windows' loader, under PyInstaller's
# folder: Qt's own, which PySide6 adds because "plugins won't be able to find their required Qt libraries"
# otherwise, and the folder itself, which PyInstaller's Qt hook adds for QtNetwork's OpenSSL.
OWN_LIBRARY_FOLDERS = ("PySide6", "")
_own_libraries: list = []       # each one loaded here, held for the process's life


def load_own_libraries(home: str | None = None, loaded=None, load=None) -> list[str]:
    """Load each library of the Windows build's own that isn't in this process yet, and return
    their paths; nothing where this isn't the build. Before the first start of a program
    (as_a_started_program), whose change takes the build's folders out of the `PATH` Windows'
    loader reads, and takes away the folder the build's start named for that loader.

    A Qt plugin is loaded late, at its first use (an image format, a QML module, QtNetwork's
    TLS), by its full path, and the Qt libraries it is linked to are then looked for by name: in
    the program's folder, Windows' own, and `PATH`. With a start's prompt open, which can be
    minutes, `PATH` has neither folder, and such a load would fail (PR #1018's review, P1-3). A
    library whose name is in the process already is looked for nowhere: Windows takes the loaded
    one, whatever its folder. So each is loaded once, by its full path, and a later load by name
    finds it there, whatever `PATH` holds then. One a module of the same name is loaded for
    already is left alone (the C++ runtime, which Qt's folder has a copy of): a second copy of
    it would be another library. One that doesn't load is none a plugin of this build can use.

    It is needed for a second reason since, and for every start, not only the shell's. The
    build's start (PyInstaller's bootloader) names its folder to Windows' loader
    (`SetDllDirectoryW`), which is how a library of that folder is found by its name at all:
    Qt's OpenSSL, and what a Python module in a folder below it is linked to. A started program
    inherited that, and looked there before Windows' own folder, so the swap names no folder
    while a start is in flight (PR #1018's Windows VM run at 0a24ee4, item 1). A load by name in
    AppKata meanwhile then finds a library of that folder only because it is in the process: the
    folder itself is the second of `OWN_LIBRARY_FOLDERS`, so each of its libraries is loaded here.

    `home`, `loaded` (whether a name is in the process) and `load` are Windows', given by a test."""
    import sys
    home = getattr(sys, "_MEIPASS", None) if home is None else home
    if not home or not (IS_WINDOWS or load):
        return []
    if loaded is None or load is None:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetModuleHandleW.argtypes, kernel32.GetModuleHandleW.restype = [wintypes.LPCWSTR], wintypes.HMODULE
        loaded = loaded or (lambda name: bool(kernel32.GetModuleHandleW(name)))
        load = load or ctypes.WinDLL            # by its full path: what it is linked to is looked for beside it
    did = []
    for folder in (os.path.join(home, sub) if sub else home for sub in OWN_LIBRARY_FOLDERS):
        try:
            names = sorted(n for n in os.listdir(folder) if n.lower().endswith(".dll"))
        except OSError:
            continue
        for name in names:
            if loaded(name):
                continue
            try:
                _own_libraries.append(load(os.path.join(folder, name)))
                did.append(os.path.join(folder, name))
            except OSError as e:
                log.debug("not loaded ahead of a program's start: %s (%s)", name, e)
    log.info("loaded %d of the build's own libraries ahead of the first start of a program", len(did))
    return did


class as_a_started_program:
    """Around every start of a program that isn't AppKata: while this is entered, what a new
    process inherits from this one is what a started app is to be given, and after it is as it
    was. Two things are inherited whatever the start is told: Windows' environment of this
    process, by a start through the shell (ShellExecuteEx), which takes no environment for the
    program it starts (platform.child_env is what it is to be); and the folder this process named
    for Windows' loader, by every start, the shell's or not.

    That folder is the build's own: PyInstaller's bootloader names it (`SetDllDirectoryW`) so
    that AppKata's libraries are found. Nothing put it back, so every program AppKata started
    (Open, by its program or through the shell, a setup, an uninstaller, the PowerShell that
    opens an MSIX app, the editor a log opens in) looked in AppKata's folder before Windows' own
    for a library asked for by name, and found AppKata's C++ runtime, OpenSSL, SQLite and
    Python there, where the same program from Explorer finds Windows' or none (PR #1018's Windows
    VM run at 0a24ee4, item 1). So the first start to enter names no folder (Windows' own
    order), and the last to leave names the build's again. With none named, a load by name in
    AppKata finds a library of the build's folder only where it is in the process already, which
    is why they are loaded before the first change (load_own_libraries), for this as for `PATH`.

    Only Windows' own copy changes, the one a new process inherits. This process reads its
    settings from Python's copy and the C runtime's, so no setting of AppKata's own, on any
    thread, changes; a program another thread starts meanwhile is given the same environment,
    which is right for it too.

    One reader of Windows' copy is in this process all the same: Windows' loader, which looks
    for a library asked for by its name alone in that copy's `PATH`, and the change takes the
    build's own folders out of it. So a library loaded by name while a start is in flight is
    looked for in the user's `PATH`, and the build's own are in the process before the first
    change is made (load_own_libraries; P1-3 of the same review). This said nothing of AppKata's
    own sees the change.

    The starts in flight are counted, and none waits for another: the first to enter makes the
    change, a later one, on any thread and on the same one, only counts, and the last to leave
    puts it back. Every one wants the same environment, so they overlap freely. A start through
    the shell lasts as long as Windows' own prompt for it is open, and they were one at a time
    behind a lock held that long: a second Open made from the zone warning's own message loop, on
    the window's thread, waited for the lock that thread held, and AppKata hung for good; and an
    Open waited, the window frozen, while another thread's start stood at its prompt (PR #1018's
    review, P1-1 and P1-2). The lock here is held for the count and the writes alone, never
    across a start, and nothing under it runs the window's events."""

    _counting = threading.Lock()
    _own_loaded = False         # whether the build's own libraries were loaded, once, before the first change
    in_flight = 0               # the starts between their entering and their leaving
    _changed: list[str] = []    # the names the first of them changed in Windows' copy
    _folder = ""                # the folder named for Windows' loader that the first of them took away

    def __enter__(self):
        from .platform import child_env
        mine = as_a_started_program
        if not IS_WINDOWS:
            return self
        with mine._counting:
            if not mine.in_flight:
                ours = dict(os.environ)
                theirs = child_env(ours)
                changed = [name for name in sorted(ours.keys() | theirs.keys()) if ours.get(name) != theirs.get(name)]
                folder = ""
                with contextlib.suppress(Exception):            # nor by this: a start goes ahead with the folder as it is
                    folder = _dll_folder()
                if (changed or folder) and not mine._own_loaded:
                    mine._own_loaded = True
                    with contextlib.suppress(Exception):        # a start is never stopped by it
                        load_own_libraries()
                mine._changed = []
                try:
                    for name in changed:
                        mine._changed.append(name)
                        _set_for_new_processes(name, theirs.get(name))
                    if folder:
                        with contextlib.suppress(Exception):
                            _set_dll_folder(None)
                            mine._folder = folder
                except BaseException:
                    mine._put_back()
                    raise
            mine.in_flight += 1
        return self

    def __exit__(self, *exc) -> None:
        mine = as_a_started_program
        if not IS_WINDOWS:
            return
        with mine._counting:
            mine.in_flight -= 1
            if not mine.in_flight:
                mine._put_back()

    @staticmethod
    def _put_back() -> None:
        """Each changed name as Python's copy has it now, which is this process's own, and the
        folder for Windows' loader as it was."""
        changed, as_a_started_program._changed = as_a_started_program._changed, []
        for name in changed:
            with contextlib.suppress(Exception):
                _set_for_new_processes(name, os.environ.get(name))
        folder, as_a_started_program._folder = as_a_started_program._folder, ""
        if folder:
            with contextlib.suppress(Exception):
                _set_dll_folder(folder)


def shell_execute(program: str, args: str = "", elevate: bool = False, wait: bool = True, cwd: str = "",
                  show: int = 1, timeout: float = 3600) -> int:
    """Start a program through the shell, as Explorer does: Windows asks for administrator rights
    (UAC) when `elevate` or when the program's manifest needs them, and SmartScreen checks files
    with the Mark of the Web. Returns the exit code (1223 when the UAC prompt was declined)."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC, SEE_MASK_FLAG_NO_UI = 0x40, 0x100, 0x400
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "runas" if elevate else "open"
    info.lpFile = program
    info.lpParameters = args or None
    info.lpDirectory = cwd or None
    info.nShow = show
    shell32, kernel32 = ctypes.windll.shell32, ctypes.windll.kernel32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    log.info("run%s: %s %s", " (elevated)" if elevate else "", program, args)
    with as_a_started_program():        # the shell takes no environment for what it starts: it gives this process's (CR1, #982)
        started = shell32.ShellExecuteExW(ctypes.byref(info))
        err = 0 if started else ctypes.GetLastError()
    if not started:
        if err == 1223:
            return 1223
        raise OSError(err, ctypes.FormatError(err).strip(), program)
    if not info.hProcess:
        return 0
    try:
        if not wait:
            return 0
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        end = time.monotonic() + timeout
        while kernel32.WaitForSingleObject(info.hProcess, 500) == 0x102:        # WAIT_TIMEOUT
            if time.monotonic() > end:
                raise TimeoutError(f"{os.path.basename(program)} didn't finish")
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        log.info("exit code %d: %s", code.value, os.path.basename(program))
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)


# ---------------------------------------------------------------- installers run with administrator rights (R15.7.5)
# The file AppKata checked is in a folder its user, and so any program of the user's, can change,
# and Windows would start it with administrator rights after the UAC prompt. So what is elevated is
# this script and not the file: it takes a copy to a folder only administrators can change, compares
# the copy's SHA-256 with the one AppKata checked, and starts that copy. It runs elevated with
# nothing to hold on to but Windows' own files, so it calls .NET alone: a cmdlet could come from a
# module in the user's own module folder, and the user's environment could name another Windows
# folder. So Windows' folder, under which the copy is made, is the one above the system folder
# Windows itself names (`[Environment]::SystemDirectory`: GetSystemDirectoryW), and not the
# shell's answer, which it was (`GetFolderPath('Windows')`; read 5 of #815, L4). Its values come
# as base64, never as text pasted into it.
#
# The download's path is the user's too, and so is every folder above it. So the script opens
# nothing by that path: AppKata, which runs as the user, opens the download, checks it, and holds it
# open, and the script takes that open file over from AppKata's process (OpenProcess and
# DuplicateHandle, declared in memory, where a compiled declaration would be built in the user's
# TEMP folder). It did open the path itself, with FILE_FLAG_OPEN_REPARSE_POINT, which keeps Windows
# from following a link at the file's own name and no more: with the downloads folder made a
# junction into a folder where any user can make a link of Windows' own kind, the open went, with
# administrator rights, to a file on a server of the link's choosing, and Windows signed in there
# as the account that had answered the UAC prompt (CR1, #768). What it is handed it still holds to
# what AppKata checked: only a file on a disk (no pipe, no device), only of the length AppKata
# checked, read from its start, and copying no more than that length and one byte, by which a
# longer file would fail the comparison. What a program of the user's can do to the open file, or
# put in its place in AppKata's process, it could do as the user anyway: the copy is compared.
#
# What the installer is told to write is held to the same: msiexec's log goes in the administrators'
# folder, and never at a path of the user's, where msiexec would open, with administrator rights,
# whatever a program of the user's had put there first (CR1, #741). When the installer is done the
# script hands a copy back, beside the download, into a file AppKata made there as the user, only
# as a new file, and holds open for it: the script takes that one over as it does the download,
# and opens nothing by its path either. Where something is at the name already there is no log.
CHANGED = 0x4B410001            # its exit code when the copy isn't the file AppKata checked
NOT_STARTED = 0x4B410002        # ...and when it couldn't take the file over, make the copy or start it
_ELEVATED = r"""$ErrorActionPreference = 'Stop'
function V([string]$b) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)) }
$want = V '@SHA@'; $name = V '@NAME@'; $argl = V '@ARGS@'; $msi = @MSI@; $len = [long]@LEN@
$owner = [int]@OWNER@; $held = [long]@HELD@; $logh = [long]@LOGH@
$code = @NOT_STARTED@
try {
    $k = [Reflection.Emit.AssemblyBuilder]::DefineDynamicAssembly([Reflection.AssemblyName]::new('AppKataOpen'), [Reflection.Emit.AssemblyBuilderAccess]::Run).DefineDynamicModule('AppKataOpen').DefineType('AppKataOpen', [Reflection.TypeAttributes]'Public, Class')
    $how = [Reflection.MethodAttributes]'Public, Static, PinvokeImpl'
    $file = [Microsoft.Win32.SafeHandles.SafeFileHandle]
    $m = $k.DefinePInvokeMethod('OpenProcess', 'kernel32.dll', $how, [Reflection.CallingConventions]::Standard, [IntPtr], [Type[]]@([int], [bool], [int]), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $m = $k.DefinePInvokeMethod('DuplicateHandle', 'kernel32.dll', $how, [Reflection.CallingConventions]::Standard, [bool], [Type[]]@([IntPtr], [IntPtr], [IntPtr], [IntPtr].MakeByRefType(), [int], [bool], [int]), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $m = $k.DefinePInvokeMethod('GetFileType', 'kernel32.dll', $how, [Reflection.CallingConventions]::Standard, [int], [Type[]]@($file), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $k = $k.CreateType()
    try { [Diagnostics.Process]::EnterDebugMode() } catch { }
    $theirs = $file::new($k::OpenProcess(0x40, $false, $owner), $true)
    if ($theirs.IsInvalid) { throw 'process' }
    $mine = [Diagnostics.Process]::GetCurrentProcess().Handle
    function Taken([long]$h) {
        $got = [IntPtr]::Zero
        if (-not $k::DuplicateHandle($theirs.DangerousGetHandle(), [IntPtr]$h, $mine, [ref]$got, 0, $false, 2)) { throw 'handle' }
        $file::new($got, $true)
    }
    $from = Taken $held
    $dir = [IO.Path]::Combine([IO.Path]::GetDirectoryName([Environment]::SystemDirectory), 'Temp', 'AppKata-' + [Guid]::NewGuid().ToString('N'))
    $only = [Security.AccessControl.DirectorySecurity]::new()
    $only.SetSecurityDescriptorSddlForm('O:BAG:BAD:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)')
    if ([IO.Directory]::Exists($dir) -or [IO.File]::Exists($dir)) { throw 'taken' }
    [void][IO.Directory]::CreateDirectory($dir, $only)
    try {
        $copy = [IO.Path]::Combine($dir, $name)
        $got = ''
        try {
            if ($k::GetFileType($from) -eq 1) {
                $in = [IO.FileStream]::new($from, [IO.FileAccess]::Read)
                if ($in.Length -eq $len) {
                    [void]$in.Seek(0, [IO.SeekOrigin]::Begin)
                    $out = [IO.FileStream]::new($copy, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
                    try {
                        $buf = [byte[]]::new(1048576)
                        $left = $len + 1
                        while ($left -gt 0) {
                            $n = $in.Read($buf, 0, [int][Math]::Min($left, [long]$buf.Length))
                            if ($n -le 0) { break }
                            $out.Write($buf, 0, $n)
                            $left -= $n
                        }
                    } finally { $out.Dispose() }
                    $in = [IO.File]::OpenRead($copy)
                    try { $got = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($in)).Replace('-', '').ToLowerInvariant() }
                    finally { $in.Dispose() }
                }
            }
        } finally { $from.Dispose() }
        if ($got -ne $want) { $code = @CHANGED@ }
        else {
            $start = [Diagnostics.ProcessStartInfo]::new()
            $mlog = ''
            if ($msi -and $logh) {
                $mlog = [IO.Path]::Combine($dir, 'msi.log')
                $argl = '/l*v "' + $mlog + '" ' + $argl
            }
            if ($msi) {
                $start.FileName = [IO.Path]::Combine([Environment]::SystemDirectory, 'msiexec.exe')
                $start.Arguments = '/i "' + $copy + '" ' + $argl
            } else {
                $start.FileName = $copy
                $start.Arguments = $argl
            }
            $start.WorkingDirectory = $dir
            $p = [Diagnostics.Process]::Start($start)
            $p.WaitForExit()
            $code = $p.ExitCode
            if ($mlog) {
                try {
                    $in = [IO.File]::OpenRead($mlog)
                    try {
                        $to = Taken $logh
                        if ($k::GetFileType($to) -eq 1) {
                            $out = [IO.FileStream]::new($to, [IO.FileAccess]::Write)
                            try { $in.CopyTo($out) } finally { $out.Dispose() }
                        } else { $to.Dispose() }
                    } finally { $in.Dispose() }
                } catch { }
            }
        }
    } finally {
        try { [IO.Directory]::Delete($dir, $true) } catch { }
    }
} catch {
    $e = $_.Exception
    while ($e.InnerException) { $e = $e.InnerException }
    if ($e -is [ComponentModel.Win32Exception] -and $e.NativeErrorCode -eq 1223) { $code = 1223 }    # declined at Windows' own warning
}
exit $code
"""


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def elevated_script(name: str, sha256: str, length: int, args: str, msi: bool, owner: int, held: int, log_held: int = 0) -> str:
    """The script run_elevated() runs with administrator rights, for a file of this name: its
    SHA-256 and its length are the ones AppKata checked. It is told no path of the user's: `held`
    is the open download, a handle in the process `owner` (AppKata's own), and `log_held` the
    open file an `.msi`'s log is handed back into, or 0 for none."""
    values = {"SHA": _b64(sha256.lower()), "LEN": str(int(length)), "NAME": _b64(os.path.basename(name)), "ARGS": _b64(args),
              "MSI": "$true" if msi else "$false", "OWNER": str(int(owner)), "HELD": str(int(held)), "LOGH": str(int(log_held)),
              "CHANGED": str(CHANGED), "NOT_STARTED": str(NOT_STARTED)}
    return re.sub(r"@([A-Z_]+)@", lambda m: values[m.group(1)], _ELEVATED)


def checked_length(f, sha256: str) -> int | None:
    """The length of an open file when its SHA-256 is `sha256`, None when it isn't: the length of
    the bytes that were checked, read in the one pass that checks them."""
    import hashlib
    h, length = hashlib.sha256(), 0
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
        length += len(chunk)
    return length if h.hexdigest() == sha256.lower() else None


def handle_of(f) -> int:
    """Windows' own handle of a file this process has open, as the number another process is told
    to take it over by (run_elevated)."""
    import msvcrt
    return msvcrt.get_osfhandle(f.fileno())


def run_script_elevated(script: str, timeout: float = 3600) -> int:
    """Ask Windows (UAC) to run a script in its own PowerShell with administrator rights; its exit code."""
    import base64
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return shell_execute(system_powershell(), "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -EncodedCommand " + command,
                         elevate=True, show=0, timeout=timeout)


def system_powershell() -> str:
    """Windows' own PowerShell, by its full path: what the UAC prompt then names. The folder is the
    one Windows names (system_folder), never one the environment names (`SystemRoot`, `windir`):
    the program that gets administrator rights is no value of the environment's."""
    import ntpath
    return ntpath.join(system_folder(), "WindowsPowerShell", "v1.0", "powershell.exe")


def system_folder() -> str:
    """Windows' system folder (`C:\\Windows\\System32`), asked of Windows itself: GetSystemDirectoryW.
    An OSError when Windows names none."""
    import ctypes
    from ctypes import wintypes
    get = ctypes.windll.kernel32.GetSystemDirectoryW
    get.argtypes, get.restype = [wintypes.LPWSTR, wintypes.UINT], wintypes.UINT
    buf = ctypes.create_unicode_buffer(32768)
    n = get(buf, len(buf))
    if not n or n >= len(buf) or not buf.value:
        raise ctypes.WinError()
    return buf.value


def run_elevated(file: str, sha256: str, args: str = "", msi: bool = False, timeout: float = 3600, log_file: str = "") -> int:
    """Run a downloaded installer with administrator rights (R15.7.5): Windows asks (UAC) for a
    script that copies the file to a folder only administrators can change, checks that the copy
    is the file AppKata checked (`sha256`), and runs the copy, an `.msi` through msiexec. Returns
    the installer's exit code, 1223 when the prompt was declined, CHANGED when the file is no
    longer the one that was checked, NOT_STARTED when the copy couldn't be made or started.

    The file is opened here, as the user, read once more for its SHA-256 and its length, and held
    open until the script is done: the script takes the open file over and opens nothing by the
    file's path (#768). One that already isn't the checked file is refused before Windows asks.

    `args` names no file for the installer to write. An `.msi`'s log is asked for with `log_file`:
    msiexec writes it in the administrators' folder, and the script copies it into the file made
    here at `log_file`, only as a new file (the caller removes what an earlier run left): where
    something is at that name, there is no log."""
    try:
        f = open(file, "rb")
    except OSError:
        return NOT_STARTED
    with f:
        try:
            length = checked_length(f, sha256)
        except OSError:
            return NOT_STARTED
        if length is None:
            return CHANGED
        log = None
        if log_file:
            try:
                log = open(log_file, "xb")
            except OSError:
                log = None
        try:
            script = elevated_script(os.path.basename(file), sha256, length, args, msi, os.getpid(), handle_of(f), handle_of(log) if log else 0)
            return run_script_elevated(script, timeout)
        finally:
            if log:
                log.close()
                try:                # one nothing was written into is no log
                    if not os.path.getsize(log_file):
                        os.remove(log_file)
                except OSError:
                    pass


# ---------------------------------------------------------------- installers that ask for administrator rights themselves (R15.7.5)
# An installer AppKata doesn't elevate is started from the downloads folder, by its path, and one
# whose manifest asks for administrator rights gets Windows' own prompt for that file. The folder
# is the user's, so a program of the user's could put another file at that path while the prompt
# waited: after the prompt had shown the first file's publisher, and after every check AppKata had
# made of it (#780's pass 1, B1-2). So AppKata holds the download open from its check until the
# installer exits, shared for reading alone. While it is held Windows lets no one open the file to
# write to it or to delete it, replace it or rename it, and no one rename or delete a folder above
# it. Starting a program only reads its file, so the installer starts as it did.
FILE_SHARE_READ = 0x1           # CreateFileW's share mode: others may read, and neither write nor delete


def open_held(file: str):
    """Open a file to read and hold it as it is until it is closed (R15.7.5): Windows shares it for
    reading alone, so no other program writes to it, deletes it, renames it or puts another in its
    place, or renames a folder above it, in that time. An OSError when it can't be opened so: it
    is gone, a folder is at its path, or another program has it open to write to or to delete.
    Off Windows, where no open keeps others out, it is only opened."""
    if not IS_WINDOWS:
        return open(file, "rb")
    import _winapi
    import msvcrt
    handle = _winapi.CreateFile(long_path(file), _winapi.GENERIC_READ, FILE_SHARE_READ, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)          # open() below reads it as bytes, as it does any file
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    return open(fd, "rb")


def run_held(file: str, sha256: str, program: str, args: str = "", timeout: float = 3600) -> int:
    """Start an installer without asking for administrator rights, from the downloads folder, with
    its download `file` held open until it exits (R15.7.5): `program` is the file itself, or
    msiexec with the file among `args`. The file is read once more as it is held, and one that
    is no longer the file AppKata checked (`sha256`) is not started: CHANGED. Returns the
    installer's exit code, 1223 when Windows' own prompt for the installer was declined; an OSError
    when the download can't be held (open_held) or started."""
    with open_held(file) as f:
        if checked_length(f, sha256) is None:
            return CHANGED
        return shell_execute(program, args, cwd=os.path.dirname(file), timeout=timeout)


def run_hidden(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """A command run to its end with no console window, its output kept: as text in Windows' own code page, which
    its own commands write, unless the caller asks for the bytes (`text=False`)."""
    return subprocess.run(cmd, capture_output=True, **{"text": True, "creationflags": CREATE_NO_WINDOW if IS_WINDOWS else 0, **kw})


def powershell(script: str, env: dict | None = None, timeout: float = 120, started: bool = False) -> str:
    """Run a PowerShell script (values passed in environment variables, never pasted into it).
    It is given the user's environment (platform.child_env), as every program AppKata starts is, a
    command run to its end too (CR1 #1027). `started`: the script starts a program that goes on
    after it (an MSIX app's Open), which then has from it what the script was given, so the whole
    run is inside the one swap of what a new process inherits (as_a_started_program); a command's
    own start is inside it by AppKata's start (platform.start_programs_as_the_users)."""
    from .platform import child_env
    with as_a_started_program() if started else contextlib.nullcontext():       # ...and no folder of AppKata's for Windows' loader
        p = run_hidden(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                       env={**child_env(), **(env or {})}, timeout=timeout)
    if p.returncode:
        raise OSError(p.returncode, (p.stderr or p.stdout).strip().splitlines()[-1] if (p.stderr or p.stdout).strip() else "PowerShell failed")
    return p.stdout


def launch(program: str, args: list[str] | None = None, through_shell: bool = False) -> None:
    """Start an app detached from AppKata, so it keeps running when AppKata quits (R15.16), with the
    user's environment and nothing of AppKata's own (platform.child_env; CR1, #982)."""
    from .platform import child_env
    if through_shell:           # Mark of the Web: let SmartScreen look at it (R15.11.1)
        shell_execute(program, subprocess.list2cmdline(args or []), wait=False, cwd=os.path.dirname(program))
        return
    with as_a_started_program():        # what it inherits whatever `env` says: no folder of AppKata's for Windows' loader
        subprocess.Popen([program, *(args or [])], cwd=os.path.dirname(program) or None, close_fds=True,
                         creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, env=child_env(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def processes_in(folder: str) -> list[str]:
    """Programs running from a folder (R15.9): their paths."""
    if not IS_WINDOWS:
        return []
    import ctypes
    from ctypes import wintypes
    psapi, kernel32 = ctypes.windll.psapi, ctypes.windll.kernel32
    arr = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    kernel32.OpenProcess.restype = wintypes.HANDLE
    root = os.path.normcase(os.path.realpath(folder)) + os.sep
    out = []
    for pid in arr[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
        h = kernel32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(size)):
                if os.path.normcase(buf.value).startswith(root):
                    out.append(buf.value)
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(h))
    return out


# ---------------------------------------------------------------- junctions, shortcuts, command links (R15.5, R15.6)
def is_junction(path: str) -> bool:
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    try:
        import stat
        return bool(os.lstat(path).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT)   # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return False


def in_the_way(path: str) -> str:
    """What the refusal of a link's place says when something that isn't the app's is there: a
    command link's name, a `.cmd` file's, a junction's (R4.3.1.3; `install._link_refusal` says it
    too). The cause is that it isn't one of the app's links, not that something is there: these are
    names the app's own links take at every update, and of the user's own `~/bin/tool ->
    /opt/tool` "exists already" read as if any link there stopped the install, with nothing to
    do about it (#1025's review, P1-3)."""
    return f"{path} is in the way: not one of this app's links (move it aside)"


def make_junction(target: str, link: str) -> None:
    """A directory junction: like a symbolic link to a folder, but needs no extra rights."""
    if is_junction(link):
        os.rmdir(link)
    elif os.path.lexists(link):
        raise FileExistsError(in_the_way(link))
    import _winapi
    _winapi.CreateJunction(os.path.abspath(target), os.path.abspath(link))


def remove_link(path: str) -> None:
    """Remove a junction, symbolic link or AppKata file, never what it points at."""
    if is_junction(path):
        os.rmdir(path)
    elif os.path.islink(path) or os.path.isfile(path):
        os.remove(path)


# The all-users Start menu is Administrators' to change, so its shortcut is made there and taken
# away with administrator rights (R15.4.2): by a script, run as R15.7.5's is (run_script_elevated:
# Windows' own PowerShell by its full path), that calls .NET alone and gets its values as base64.
# It was a cmd.exe command line with the shortcut's path pasted in, and that path ends in the app's
# name, which the app's own project chooses: cmd.exe expands `%...%` before it reads a quote, so a
# name such as `Tool&calc&%CMDCMDLINE%` ran a command of its own with administrator rights (CR1,
# #337). No command line is made from a name now, and the name that reaches the step is held to
# shortcut_name()'s few characters besides.
#
# The script makes the shortcut itself, from what it is told: its name, the program and the
# description. The shortcut was made in the user's temp folder and copied from there, so any
# program of the user's could put another in its place while the UAC prompt waited, and that one
# went to every account's Start menu (CR1, #370). No file of the user's is handed over now. The
# shortcut object is Windows' own (WScript.Shell, by the type Windows has registered: a process
# with administrator rights is given the computer's registrations and never the user's). One
# already at the path is deleted first: the object would load it, and keep what isn't set here.
#
# It is told the shortcut's name and no path to it, and reads where the all-users Start menu is
# from the computer's own registration, as AppKata does and with nothing of the environment
# (`$menu`'s line below; all_users_programs has why no call into the shell does that). It was
# handed the whole path, to make a shortcut at or to delete: the folder came from
# `ProgramData` in AppKata's environment, and the path to delete from the install's record, which
# any program of the user's can write. A record whose shortcut was a file of Windows' own had
# Uninstall delete that file with administrator rights, behind the prompt the user expects for a
# shortcut (CR1, #784). A name with anything of a path in it (a separator, a drive's colon), or
# that is no `.lnk`, is refused by the script itself, whatever AppKata checked before it asked.
#
# That left the shortcuts that are in that folder: other programs' own, under names AppKata could
# give one. A record that named one of those had Uninstall delete it with administrator rights,
# and an app of that name had its install write over it (what was left of #784). So a shortcut
# that is already at the name is deleted, to be made again or for good, only when it is the
# app's: it starts a program in the app's folder, which the script is told, and that folder is in
# a folder for everyone's apps (R15.4.3) by what the script reads of it itself, since the folder
# it is told comes from the same record. Such a folder is Administrators' or Windows' own, has
# permissions of its own, and lets Users make folders in it, by a grant for that folder alone:
# no program of the user's can make one, and the folders other programs are installed into
# (Program Files, the root of a drive) aren't one. Which program the shortcut starts is read from
# the shortcut and compared as text; the only folder opened for this is one above that program.
#
# The two paths it is told, the program and the app's folder, it holds to a disk fixed in this
# computer before it does anything with either (_FIXED, below).
NOT_OURS = 0x4B410003           # its exit code when a shortcut that isn't the app's is at the name: left as it is
_ALL_USERS = r"""$ErrorActionPreference = 'Stop'
function V([string]$b) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)) }
@FIXED@
function Registered([string]$key, [string]$value) {
    # a value of the computer's own registry (HKLM, which only administrators write), as it is written there: no name in it is filled in
    $k = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64).OpenSubKey($key)
    if (-not $k) { throw 'not registered' }
    try { [string]$k.GetValue($value, '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames) } finally { $k.Dispose() }
}
function Filled([string]$text, [string]$name, [string]$with) {
    # $text with $name in it, between two percent signs (37) and in any case of its letters, replaced by $with, once; nothing is read from the environment
    $name = [string]::Concat([char]37, $name, [char]37)
    $at = $text.IndexOf($name, [StringComparison]::OrdinalIgnoreCase)
    if ($at -lt 0) { return $text }
    $text.Substring(0, $at) + $with + $text.Substring($at + $name.Length)
}
$name = V '@NAME@'; $target = V '@TARGET@'; $desc = V '@DESC@'; $in = V '@IN@'
$code = 1
try {
    if (($name.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0) -or (-not $name.EndsWith('.lnk', [StringComparison]::Ordinal)) -or ($name.Length -lt 5)) { throw 'no name' }
    if (-not (Fixed $target) -and $target) { throw 'no fixed drive' }
    $menu = Filled (Registered '@SHELL_FOLDERS@' 'Common Programs') 'ProgramData' (Filled (Registered '@PROFILE_LIST@' 'ProgramData') 'SystemDrive' ([Environment]::SystemDirectory.Substring(0, 2)))
    if ((-not $menu) -or ($menu.IndexOf([char]37) -ge 0) -or (-not (Fixed $menu))) { throw 'no menu' }
    $dest = [IO.Path]::Combine($menu, $name)
    $shell = [Activator]::CreateInstance([Type]::GetTypeFromProgID('WScript.Shell', $true))
    if ([IO.File]::Exists($dest)) {
        $code = @NOT_OURS@
        $starts = [string]$shell.CreateShortcut($dest).TargetPath
        if ((-not $starts) -or (-not (Fixed $in))) { throw 'not the apps' }
        $app = [IO.DirectoryInfo]::new([IO.Path]::GetFullPath($in))
        $top = $app.Parent
        if ((-not $top) -or (-not $top.Parent)) { throw 'no folder for everyone' }
        if (-not [IO.Path]::GetFullPath($starts).StartsWith($app.FullName.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'not the apps' }
        $sid = [Security.Principal.SecurityIdentifier]
        if (-not '@ASKER@') { throw 'not the apps' }
        if ($app.Exists) {
            # ...and the app's folder is the asking account's own, and no link: asked before its security is read (all_users_script)
            if (([int]$app.Attributes -band 0x400) -ne 0) { throw 'not the apps' }
            $mine = $app.GetAccessControl([Security.AccessControl.AccessControlSections]'Access, Owner')
            if (@('@ASKER@', '@ADMINS@') -notcontains $mine.GetOwner($sid).Value) { throw 'not the apps' }
            $own = $false
            foreach ($r in $mine.GetAccessRules($true, $false, $sid)) {
                if (($r.IdentityReference.Value -eq '@ASKER@') -and ([int]$r.AccessControlType -eq 0) -and (([int]$r.FileSystemRights -band 0x1F01FF) -eq 0x1F01FF)) { $own = $true }
            }
            if (-not $own) { throw 'not the apps' }
        }
        if ((-not $top.Exists) -or (([int]$top.Attributes -band 0x400) -ne 0)) { throw 'no folder for everyone' }
        $sec = $top.GetAccessControl([Security.AccessControl.AccessControlSections]'Access, Owner')
        if (@('@ADMINS@', '@SYSTEM@', '@INSTALLER@') -notcontains $sec.GetOwner($sid).Value) { throw 'no folder for everyone' }
        $may = $false
        foreach ($r in $sec.GetAccessRules($true, $false, $sid)) {
            if (($r.IdentityReference.Value -eq '@USERS@') -and ([int]$r.AccessControlType -eq 0) -and ([int]$r.InheritanceFlags -eq 0) -and (([int]$r.FileSystemRights -band 4) -ne 0)) { $may = $true }
        }
        if ((-not $sec.AreAccessRulesProtected) -or (-not $may)) { throw 'no folder for everyone' }
        $code = 1
        [IO.File]::SetAttributes($dest, [IO.FileAttributes]::Normal)
        [IO.File]::Delete($dest)
    }
    if ($target) {
        [void][IO.Directory]::CreateDirectory($menu)
        $s = $shell.CreateShortcut($dest)
        $s.TargetPath = $target
        $s.WorkingDirectory = [IO.Path]::GetDirectoryName($target)
        $s.IconLocation = $target + ',0'
        $s.Description = $desc
        $s.Save()
    }
    $code = 0
} catch { }
exit $code
"""


def all_users_script(name: str, target: str = "", description: str = "", folder: str = "", asker: str | None = None) -> str:
    """The script that runs with administrator rights for the all-users Start menu: it makes the
    shortcut named `name` (with its `.lnk`) there, to the program `target`, or with no `target`
    deletes the shortcut of that name. It is told no folder to do that in. `folder` is the app's
    own folder: a shortcut already at the name is deleted, to be made again or for good, only
    when it starts a program in that folder, and the folder is in a folder for everyone's apps.
    Exits with 0 when done, and with NOT_OURS when it left a shortcut that isn't the app's.

    The folder is also held to the account that asks (`asker`, asker_sid() unless given). Both
    the shortcut's name and the folder come from an install's record, which any program of the
    user's can write, and every app for everyone that any account installed passed the tests
    above for its own folder: a record edited to name another account's app had that app's
    shortcut deleted, in every account's Start menu, with administrator rights (CR1, #810, what
    was left of #784). The account is read from this process's own token, in the script's text,
    and is nothing the record says.

    The folder is the asking account's when it gives that account full control by an entry of its
    own, which AppKata sets on an app's folder as it makes it (protect) and which only that
    folder's owner or an administrator can set, and when that account or Administrators owns it.
    The first test was the folder's owner alone, compared with the owner Windows gives what the
    asking process makes: the account for a normal AppKata, Administrators for one run with
    administrator rights. So an app installed from one and uninstalled from the other had its
    shortcut left in every account's Start menu after the prompt (PR #1085's review, P1-15), and
    two accounts that both ran AppKata with administrator rights owned each other's apps alike
    (P1-14). The entry names the account whichever way its AppKata was started.

    The folder is asked whether it is a link before its security is read, which Windows reads
    where a link leads: the app's own `run` junction passed the tests before that line (P1-9). A
    folder that isn't there is not asked: a shortcut into it starts nothing, and is the app's by
    the tests above, as it was before #810. With no account to name (asker_sid() couldn't read
    it), the script leaves any shortcut that is at the name, and AppKata doesn't ask it to
    (make_shortcut, remove_shortcut; P1-11)."""
    values = {"NAME": _b64(name), "TARGET": _b64(target), "DESC": _b64(description), "IN": _b64(os.path.abspath(folder) if folder else ""),
              "ASKER": _a_sid(asker_sid() if asker is None else asker),
              "NOT_OURS": str(NOT_OURS), "ADMINS": ADMINS, "SYSTEM": SYSTEM, "INSTALLER": TRUSTED_INSTALLER, "USERS": USERS, "FIXED": _FIXED,
              "SHELL_FOLDERS": SHELL_FOLDERS, "PROFILE_LIST": PROFILE_LIST}
    return re.sub(r"@([A-Z_]+)@", lambda m: values[m.group(1)], _ALL_USERS)


def _a_sid(text: str) -> str:
    """`text` when it is a SID as Windows writes one, else "": nothing but a SID's own characters goes
    into a script's text."""
    return text if re.fullmatch(r"S-1-[0-9]+(-[0-9]+)+", text or "") else ""


def asker_sid() -> str:
    """The SID of the account this AppKata runs as, as Windows writes one, or "" when it can't be
    read: the same with or without administrator rights. An app's folder is made by the AppKata
    of the account that installs it, which gives that account full control of it by name
    (protect), so the folder says whose app it is, which nothing in an install's record does
    (all_users_script; CR1, #810).

    Read from this process's own token and from nothing else (token_user). It was the answer of
    a `powershell.exe` started by its bare name with the user's environment: another process's
    word, which that environment can shape, for the one thing the step with administrator rights
    trusts (PR #1085's review, P1-10)."""
    if not IS_WINDOWS:
        return ""
    try:
        return _a_sid(token_user())
    except OSError as e:
        log.warning("couldn't read which account AppKata runs as: %s", e)
        return ""


# What AppKata says when it can't name the asking account to the step with administrator rights: that step could
# only leave a shortcut that is at the name, so it isn't asked, and no UAC prompt is shown for it. It was: an
# uninstall then went on after the prompt, removed the app and left its shortcut in every account's Start menu
# (PR #1085's review, P1-11).
NO_ASKER = "Windows didn't say which account is asking, so the shortcut was left as it is"


def all_users_name(lnk: str) -> str:
    """The name the script with administrator rights is told for the shortcut at `lnk`, or "" when
    `lnk` is no shortcut of AppKata's in the all-users Start menu: a `.lnk` directly in the folder
    Windows names (all_users_programs), under a name shortcut_name() gives for everyone."""
    folder, name = os.path.split(lnk)
    stem, ext = os.path.splitext(name)
    if ext != ".lnk" or shortcut_name(stem, "everyone") != stem:
        return ""
    return name if os.path.normcase(os.path.abspath(folder)) == os.path.normcase(os.path.abspath(start_menu("everyone"))) else ""


def make_shortcut(lnk: str, target: str, elevate: bool = False, description: str = "", folder: str = "") -> None:
    """A Start-menu .lnk with the program's own icon and folder (R15.5), in the place of whatever
    is at `lnk`: the caller asks first whose that is (shortcut_is_for). For the all-users Start
    menu it's made by the script that runs with administrator rights (all_users_script), which is
    told its name and no folder to make it in, and no file is made for it here. `lnk` is then in
    that Start menu, under a name shortcut_name() gives for everyone (all_users_name): a
    ValueError for any other, before Windows is asked. `folder` is the app's own folder, by
    which that script tells a shortcut of the app's, which it replaces, from any other at the
    name, which it leaves. Declined when the user declines that script's prompt, an OSError when
    the script couldn't, or left another's shortcut."""
    if elevate:
        name = all_users_name(lnk)
        if not name:
            raise ValueError(f"not a shortcut in the all-users Start menu: {lnk!r}")
        asker = asker_sid()
        if not asker and os.path.exists(lnk):       # one is at the name, which the script could only leave (NO_ASKER)
            raise OSError(NO_ASKER)
        code = run_script_elevated(all_users_script(name, target, description[:250], folder, asker))
        if code == 1223:        # declined: no failure to report, the action is cancelled (R15.2; CR1, #347)
            raise Declined()
        if code == NOT_OURS:
            raise OSError("a shortcut of that name that isn't this app's is in the all-users Start menu; not replacing it")
        if code:
            raise OSError(code, "couldn't add the shortcut to the all-users Start menu")
        return
    os.makedirs(os.path.dirname(lnk), exist_ok=True)
    powershell("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AK_LNK); $s.TargetPath=$env:AK_T;"
               "$s.WorkingDirectory=$env:AK_W; $s.IconLocation=$env:AK_T + ',0'; $s.Description=$env:AK_D; $s.Save()",
               {"AK_LNK": lnk, "AK_T": target, "AK_W": os.path.dirname(target), "AK_D": description[:250]})


def remove_shortcut(lnk: str, elevate: bool = False, folder: str = "") -> int:
    """Remove a Start-menu shortcut; one in the all-users Start menu by the script that runs with
    administrator rights, which is told its name and no folder to delete it in
    (all_users_script). `lnk` comes from an install's record, a file any program of the user's
    can write: when it is no shortcut of AppKata's in the all-users Start menu (all_users_name),
    nothing is asked of Windows and nothing is deleted (#784).

    `folder` is the folder of the app the shortcut was made for: one that starts no program in
    it is another's by now (another app of that name, the user's own), and is left, with a line
    in the log (shortcut_is_for; CR1, #320). The script with administrator rights is told that
    folder and asks the same itself, and of the folder too, which comes from the same record:
    what it leaves (NOT_OURS) is left, with a line in the log, and nothing more is to remove.
    An OSError, with nothing asked of Windows, when the asking account can't be named to that
    script (NO_ASKER): the uninstall stops with the app installed as it was (R15.5).

    Returns 0 when nothing is left to remove, and otherwise the exit code of the step with
    administrator rights: 1223 when the user declined its prompt, another when the script
    couldn't delete the shortcut. The code was dropped, so an uninstall whose prompt was declined
    went on, removed the app and its record and left the shortcut, which only an administrator
    can delete, in every account's Start menu (CR1, #347)."""
    if not os.path.exists(lnk):
        return 0
    name = all_users_name(lnk) if elevate else ""
    if elevate and not name:
        log.warning("not removing %s with administrator rights: it is no shortcut of AppKata's in the all-users Start menu", lnk)
        return 0
    if folder and not shortcut_is_for(lnk, folder):
        log.warning("not removing %s: it starts no program in %s, so it is no shortcut AppKata made for that app", lnk, folder)
        return 0
    if not elevate:
        os.remove(lnk)
        return 0
    asker = asker_sid()
    if not asker:
        raise OSError(NO_ASKER)
    code = run_script_elevated(all_users_script(name, folder=folder, asker=asker))
    if code == NOT_OURS:
        log.warning("%s wasn't removed: by what the step with administrator rights found, it starts no program of an app for everyone in %s",
                    lnk, folder or "any folder")
        return 0
    return code


_TARGETS = ("$sh = New-Object -ComObject WScript.Shell; $out = @{}; "
            "foreach ($p in $env:AK_WHERE.Split('|')) {"
            " if ([IO.Directory]::Exists($p)) { $files = @(Get-ChildItem -LiteralPath $p -Recurse -Force -File -Filter *.lnk"
            " -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }) }"
            " elseif ([IO.File]::Exists($p)) { $files = @($p) } else { $files = @() };"
            " foreach ($f in $files) { try { $out[$f] = [string]$sh.CreateShortcut($f).TargetPath } catch { } } }; "
            "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($out | ConvertTo-Json -Compress)))")


def shortcut_targets(*where: str) -> dict[str, str]:
    """The program each shortcut starts: for a `.lnk` file of `where`, and for every `.lnk` in a
    folder of `where` and the folders inside it, its path (as os.path.normcase gives it) → the
    path of its program, "" for a shortcut that names no file (a Store app, a folder of
    Windows'). One PowerShell for all of them, as the user, which reads the shortcuts and starts
    nothing; its answer comes back as base64, since its output is in the console's encoding.
    An OSError or a ValueError when PowerShell can't be asked or its answer can't be read."""
    import base64
    out = powershell(_TARGETS, {"AK_WHERE": "|".join(where)}, timeout=60)
    read = json.loads(base64.b64decode(out.strip()).decode("utf-8") or "{}")
    if not isinstance(read, dict):
        raise ValueError("not a list of shortcuts")
    return {os.path.normcase(os.path.normpath(k)): str(v or "") for k, v in read.items()}


def shortcut_is_for(lnk: str, folder: str) -> bool:
    """Whether the shortcut at `lnk` starts a program inside `folder`, an app's own folder
    (R15.5): how AppKata tells the shortcut it made for that app from any other at that name.
    A shortcut is named after its app, and two apps can have one name, as the user's own
    shortcut can: the second app's install wrote over the first one's shortcut, and uninstalling
    either removed the one the other still had (CR1, #320). The folder is the app's alone, so
    what starts a program in it is that app's. False for one that isn't there, names no file or
    can't be read: what AppKata can't tell to be the app's it doesn't replace or remove."""
    try:
        program = shortcut_targets(lnk).get(os.path.normcase(os.path.normpath(lnk)), "")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.warning("couldn't read which program %s starts: %s", lnk, e)
        return False
    if not program or not folder:
        return False

    def within(path: str, top: str) -> bool:
        return os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(top)).rstrip("\\/") + os.sep)
    # by the names alone, or, for a program on a disk, with each written as Windows itself does (a short name in either)
    return within(program, folder) or (not program.startswith("\\\\") and within(os.path.realpath(program), os.path.realpath(folder)))


class NoCommandLink(ValueError):
    """A command link that can't be written for its program's path (R15.6). Its text is the reason, as the
    install says it: the app is installed without the link."""


def shim_text(program: str) -> str:
    """A command link (R15.6): a .cmd file that runs the program with its arguments. A `%` in the program's
    path is doubled: cmd.exe expands one inside a batch file, quoted or not, so `100% Juice\\x.exe` named
    another path (CR1, #348)."""
    return '%s\r\n@"%s" %%*\r\n' % (SHIM_MARK, program.replace("%", "%%"))


def oem_encoding() -> str:
    """Python's codec for the code page cmd.exe reads a .cmd file in, the computer's OEM one (437, 850, 866,
    932, …: `GetOEMCP`); off Windows, where nothing reads the file, UTF-8."""
    if not IS_WINDOWS:
        return "utf-8"
    import codecs
    import ctypes
    name = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    try:
        codecs.lookup(name)
    except LookupError:
        return "oem"                    # (Python's own name for it, by Windows' conversion)
    return name


def short_path(path: str) -> str:
    """The path by Windows' 8.3 short names (`GetShortPathNameW`), or "" where Windows gives none: off
    Windows, for a path that isn't there. A volume that keeps no short names answers with the path as it is."""
    if not IS_WINDOWS:
        return ""
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else ""


def shim_bytes(program: str, encoding: str = "", short=None) -> bytes:
    """A command link's file as it is written (R15.6): in the code page cmd.exe reads it in (`encoding`, the
    computer's OEM one). It was written as UTF-8, which cmd.exe reads only after `chcp 65001`: the "ö" of
    `C:\\Users\\Jörg` arrived as two other characters, and every command link of an account with a letter
    outside ASCII in its name said "The system cannot find the path specified" (CR1, #348). A path the code
    page can't hold is written by its 8.3 short names (`short`, Windows' own answer), and where that can't be
    written either (a volume without short names) there is no link, and NoCommandLink says why."""
    encoding = encoding or oem_encoding()
    try:
        return shim_text(program).encode(encoding)
    except UnicodeEncodeError:
        pass
    brief = (short or short_path)(program)
    try:
        if brief and brief != program:
            return shim_text(brief).encode(encoding)
    except UnicodeEncodeError:
        pass
    page = encoding[2:] if encoding.startswith("cp") else encoding
    raise NoCommandLink(f"the Command Prompt's code page ({page}) can't write {program}, and Windows has no short name for it")


def is_shim(path: str) -> bool:
    """Whether the file at `path` is a command link AppKata wrote: it begins with the first line of one
    (R15.6), which is ASCII, so it reads the same in whatever code page the rest was written."""
    mark = SHIM_MARK.encode("ascii")
    try:
        with open(path, "rb") as f:
            return f.read(len(mark)) == mark
    except OSError:
        return False


def write_shim(folder: str, name: str, program: str) -> str:
    path = os.path.join(folder, name + ".cmd")
    if os.path.exists(path) and not is_shim(path):
        raise FileExistsError(in_the_way(path))
    data = shim_bytes(program)                  # (before anything is made: a path it can't write makes no folder)
    os.makedirs(folder, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if add_to_user_path(folder):                # AppKata put it there, so AppKata takes it off again (remove_shim)
        _note_path(folder, True)
    return path


def remove_shim(path: str) -> None:
    """Remove a command link AppKata wrote (R15.6). What is at its path now and isn't one (a script the user
    put in its place, under the same name) is the user's: it stays, with its folder on the PATH, as
    write_shim never replaces one. Whatever was at a recorded path was deleted, at an update that no longer
    wanted the link and at uninstall (CR1, #369)."""
    if not os.path.exists(path) or not is_shim(path):
        return
    os.remove(path)
    folder = os.path.dirname(path)
    if any(f.lower().endswith(".cmd") and is_shim(os.path.join(folder, f)) for f in os.listdir(folder)):
        return                                  # not the last one of AppKata's
    # The folder comes off the PATH only when AppKata put it there (R15.6). It was taken off whoever had: the
    # command links folder is a setting, and one pointed at a folder that was on the user's PATH before
    # (`C:\Tools`, with their own programs in it) lost its place there with the last link (CR1, #360).
    if added_to_path(folder):
        remove_from_user_path(folder)
        _note_path(folder, False)


def _same_folder(a: str, b: str) -> bool:
    return os.path.normcase(a.rstrip("\\/")) == os.path.normcase(b.rstrip("\\/"))


def _path_record() -> str:
    """Where AppKata keeps which folders it added to the user's PATH: a file in its data folder (R1.8)."""
    from .platform import data_dir
    return os.path.join(data_dir(), "path-added.json")


def path_added() -> list[str]:
    """The folders AppKata added to the user's PATH itself, by its record."""
    try:
        with open(_path_record(), encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError):
        return []
    return [x for x in found if isinstance(x, str)] if isinstance(found, list) else []


def _note_path(folder: str, added: bool) -> None:
    """Record that AppKata added `folder` to the user's PATH, or that it is no longer there by AppKata."""
    folders = [f for f in path_added() if not _same_folder(f, folder)] + ([folder] if added else [])
    record = _path_record()
    os.makedirs(os.path.dirname(record), exist_ok=True)
    tmp = f"{record}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(folders, f)
    os.replace(tmp, record)


def added_to_path(folder: str) -> bool:
    """Whether the folder is on the user's PATH by AppKata's doing: its record says so, or it is the default
    command links folder, which is AppKata's own (`%LOCALAPPDATA%\\AppKata\\bin`) and nobody else's to add."""
    return _same_folder(folder, command_dir_default()) or any(_same_folder(f, folder) for f in path_added())


def path_with(path_value: str, folder: str) -> str:
    parts = [p for p in (path_value or "").split(";") if p]
    if any(os.path.normcase(p.rstrip("\\")) == os.path.normcase(folder.rstrip("\\")) for p in parts):
        return path_value
    return ";".join(parts + [folder])


def path_without(path_value: str, folder: str) -> str:
    return ";".join(p for p in (path_value or "").split(";") if p and
                    os.path.normcase(p.rstrip("\\")) != os.path.normcase(folder.rstrip("\\")))


def _user_path(update) -> bool:
    """Change the user's PATH (`HKCU\\Environment`) by `update`, and tell every program (R15.6). Whether it
    changed; off Windows there is none, and nothing does."""
    if not IS_WINDOWS:
        return False
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
        try:
            cur, kind = winreg.QueryValueEx(k, "Path")
        except OSError:
            cur, kind = "", winreg.REG_EXPAND_SZ
        new = update(cur)
        if new == cur:
            return False
        winreg.SetValueEx(k, "Path", 0, kind, new)
    _broadcast_environment()
    return True


ENVIRONMENT = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"       # the computer's variables (HKLM)


def new_process_variable(name: str) -> str:
    """The environment variable `name` as Windows gives it to a program it starts for the user from
    now on (a terminal opened from the Start menu), read from where Windows keeps it: the computer's
    (HKLM, ENVIRONMENT) and the user's (`HKCU\\Environment`). `Path` is the computer's followed by
    the user's, as Windows joins the two; any other is the user's where the user has one, and the
    computer's otherwise. Names between `%` are filled in, as Windows does.

    The running AppKata's own environment is another thing: it is what whatever started this
    AppKata said. "A command on this computer" was read from it, so a start from a terminal whose
    PATH held more (a virtual environment, a tool's shell) removed a working command link, and the
    next start from the Start menu wrote it again (PR #1085's review, P1-16). Where the registry
    can't be read, and off Windows, the process's own value is the answer, with a line in the log."""
    if not IS_WINDOWS:
        return os.environ.get(name, "")
    import winreg

    def stored(hive, key: str) -> str:
        try:
            with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                value, kind = winreg.QueryValueEx(k, name)
        except FileNotFoundError:
            return ""
        if not isinstance(value, str):
            return ""
        return winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value
    try:
        computers, users = stored(winreg.HKEY_LOCAL_MACHINE, ENVIRONMENT), stored(winreg.HKEY_CURRENT_USER, "Environment")
    except OSError as e:
        log.warning("couldn't read %s as Windows keeps it, so this AppKata's own is used: %s", name, e)
        return os.environ.get(name, "")
    if name.lower() == "path":
        return ";".join(part for part in (computers, users) if part)
    return users or computers


def add_to_user_path(folder: str) -> bool:
    """Put the folder at the end of the user's PATH; False when it was there already."""
    return _user_path(lambda cur: path_with(cur, folder))


def remove_from_user_path(folder: str) -> bool:
    return _user_path(lambda cur: path_without(cur, folder))


def _broadcast_environment() -> None:
    import ctypes
    from ctypes import wintypes
    result = wintypes.DWORD()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))


# ---------------------------------------------------------------- permissions (R15.4.3)
WRITE_BITS = (0x2 | 0x4 | 0x10 | 0x40 | 0x100 | 0x10000 | 0x40000 | 0x80000 | 0x40000000 | 0x10000000)
APPEND_DATA = 0x4           # "create folders" on a folder


def acl_problem(acl: dict, me: str, root: bool) -> str:
    """Why a folder isn't protected, or "" (R15.4.3). `acl` is what read_acl() returns:
    {owner, protected, rules: [{sid, rights, type, inh, prop}]}.

    An app's folder is its installing user's: only you, Administrators and SYSTEM may change it.
    The Programs folder itself (`root`) is every account's to install into, so it is no account's
    own: Administrators (or Windows itself) own it, only they may change it, Users may only create
    folders in it, and CREATOR OWNER has what it is given for subfolders. One that you own is not
    protected either: its owner may set its permissions, so no other account could trust it, and
    each of them was refused there for good (CR1, #343).

    A grant to OWNER RIGHTS (S-1-3-4) is the owner's own, and the owner is asked first: it names
    no other account. It was read as one, "another account (S-1-3-4)" (above_problem has how it
    was found)."""
    trusted = {ADMINS, SYSTEM, TRUSTED_INSTALLER}
    owner = acl.get("owner")
    if root and owner == me and me not in trusted:
        return "it belongs to your account and not to Administrators"
    if owner not in trusted and (root or owner != me):
        return "it belongs to another account"
    if not root:
        trusted = trusted | {me}
    trusted = trusted | {OWNER_RIGHTS}       # the owner's, who is one of them by now
    if not acl.get("protected"):
        return "it inherits permissions that let other accounts change it"
    for r in acl.get("rules", []):
        if r.get("type") != "Allow" or r.get("sid") in trusted:
            continue
        rights = int(r.get("rights") or 0)
        if r.get("sid") == CREATOR_OWNER and root and r.get("prop", 0) & 2:      # inherit-only: subfolders' creators
            continue
        if root and r.get("sid") == USERS and not r.get("inh") and rights & WRITE_BITS == APPEND_DATA:
            continue
        if rights & WRITE_BITS:
            return f"another account ({r.get('sid')}) can change it" if r.get("sid") != me else "your account can change it"
    return ""


def read_acl(path: str) -> tuple[dict, str]:
    """(acl, my SID) of a folder, read with PowerShell. `groups` in it is the user's, not the
    folder's: the SIDs of the groups Windows counts for what AppKata is given (.NET leaves out
    those that only take rights away, as Administrators is for a user who has answered no UAC
    prompt)."""
    out = powershell(
        "$a=Get-Acl -LiteralPath $env:AK_P; $id=[Security.Principal.WindowsIdentity]::GetCurrent(); $me=$id.User.Value;"
        "$r=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | % { @{sid=$_.IdentityReference.Value;"
        " rights=[int64]$_.FileSystemRights; type=[string]$_.AccessControlType; inh=[int]$_.InheritanceFlags; prop=[int]$_.PropagationFlags} });"
        "@{owner=$a.GetOwner([Security.Principal.SecurityIdentifier]).Value; protected=$a.AreAccessRulesProtected; rules=$r; me=$me;"
        " groups=@($id.Groups | % { $_.Value })} | ConvertTo-Json -Depth 4 -Compress", {"AK_P": path})
    d = json.loads(out)
    for many in ("rules", "groups"):
        found = d.get(many) or []
        d[many] = found if isinstance(found, list) else [found]
    return d, d.get("me", "")


def protect(path: str, me: str) -> None:
    """Set the permissions of R15.4.3's item 2 on an app's folder, which the user owns. (The
    Programs folder is Administrators', and is made by everyone_folder_script.)"""
    grants = [f"*{me}:(OI)(CI)F", f"*{ADMINS}:(OI)(CI)F", f"*{SYSTEM}:(OI)(CI)F", f"*{USERS}:(OI)(CI)RX"]
    p = run_hidden(["icacls", path, "/inheritance:r", "/grant:r", *grants])
    if p.returncode:
        raise OSError(p.returncode, f"couldn't set the permissions of {path}: {(p.stdout + p.stderr).strip()}")
    keep = {g.split(":")[0][1:] for g in grants}
    acl, _ = read_acl(path)
    others = sorted({r["sid"] for r in acl.get("rules", []) if r.get("sid") not in keep})
    if others:         # /grant:r only replaces the grants it names: remove everyone else's
        p = run_hidden(["icacls", path, "/remove", *[f"*{sid}" for sid in others]])
        if p.returncode:
            raise OSError(p.returncode, f"couldn't set the permissions of {path}: {(p.stdout + p.stderr).strip()}")


# A folder for everyone's apps is on a disk that is fixed in this computer, named by its drive's
# letter (R15.4.3). The Programs folder is a setting, and an app's folder is in an install's record:
# both are in AppKata's own data, which any program of the user's can write. The scripts that run
# with administrator rights opened the folder they were told wherever it was: for a setting of
# `\\server\share\Programs`, as the account that answered the UAC prompt, which then signed in
# to a server of the setting's choosing (#768's harm, by another road; CR1, #800). So AppKata
# refuses such a folder before it checks or makes it, or asks Windows for administrator rights
# (drive_problem, the first thing secure_folder asks), and each script holds every path it is
# told to the same, itself, before it does anything with one (`Fixed`, .NET alone).
#
# The rule is read from the path's text, then asked of the drive's letter: `X:\`, and Windows
# says that drive is a fixed disk. Every form that starts with two separators is refused whole
# (`\\server\share`, `\\?\UNC\…`, and `\\?\C:\…` and `\\.\…` with them: a device's name
# can lead anywhere), and so is a network drive by its letter, a removable drive, a CD and a RAM
# disk. The elevated side asks in its own session, where a letter the user mapped is no drive.
DRIVE_FIXED = 3                 # GetDriveTypeW's answer for a disk fixed in the computer
_DRIVES = {1: "no drive that is there", 2: "a removable drive", 4: "a network drive", 5: "a CD or DVD drive", 6: "a RAM disk"}
ON_A_FIXED_DISK = "apps for everyone go on a disk that is fixed in this computer"
_FIXED = (r"function Fixed([string]$p) { [regex]::IsMatch($p, '^[A-Za-z]:\\') -and "
          r"([IO.DriveInfo]::new($p.Substring(0, 3)).DriveType -eq [IO.DriveType]::Fixed) }")


def drive_root(path: str) -> str:
    """The root of the drive a path names by its letter (`C:\\` for `c:\\Programs`), or "" for a
    path that starts at none: a server's share, any other path that starts with two separators,
    and one that isn't whole (`Programs`, `C:Programs`). Read from the text alone: nothing is
    opened to find out."""
    m = re.match(r"([A-Za-z]):[\\/]", path or "")
    return m.group(1).upper() + ":\\" if m else ""


def drive_type(root: str) -> int:
    """What Windows says the drive at `root` (`C:\\`) is: GetDriveTypeW's number, DRIVE_FIXED for
    a disk fixed in the computer."""
    import ctypes
    get = ctypes.windll.kernel32.GetDriveTypeW
    get.argtypes, get.restype = [ctypes.c_wchar_p], ctypes.c_uint
    return int(get(root))


def drive_problem(path: str) -> str:
    """Why a folder for everyone's apps is on no disk fixed in this computer, or "" (R15.4.3; CR1,
    #800). `path` is whole (absolute). Asked before anything of the folder is read or made."""
    root = drive_root(path)
    if not root:
        return f"its path starts at no drive's letter (it names a server, or starts with \\\\), and {ON_A_FIXED_DISK}"
    kind = drive_type(root)
    if kind != DRIVE_FIXED:
        return f"{root} is {_DRIVES.get(kind, 'a drive Windows can tell nothing of')}, and {ON_A_FIXED_DISK}"
    return ""


# The Programs folder for everyone's apps is made with administrator rights (R15.4.3; CR1, #343).
# AppKata made it itself, without them, so it belonged to the account that happened to install
# for everyone first: a folder whose owner may set its permissions, which every other account's
# AppKata rightly refused, so only that one account could ever install for everyone. Now it is
# Administrators', by a script run as R15.7.5's and R15.5's are (run_script_elevated: Windows'
# own PowerShell by its full path, .NET alone, its values as base64), and the same folder passes
# the check for every account.
#
# The script only makes the folder: it changes none that is already there (CR1, #793, the
# owner's decision). It did: a folder that was there, and the user's or Administrators', was
# given to Administrators with item 1's permissions. But the script is handed a path of the
# user's choosing (the folder is a setting, in AppKata's own data, which any program of the
# user's can write): set to a folder some installer made, Administrators' as many under
# `C:\Program Files` are, the next install for everyone showed the prompt the user expected and
# the script then let Users make folders in that one. A refusal can't be turned against another
# folder, so one that is there and isn't as the script makes it is refused by secure_folder, as
# an app's folder is (#338, #339), with no prompt, and the script fails at one: the call that
# makes the folder makes a new one or nothing. With the branch went what it trusted and how it
# went: the user's SID, told to it by the user's own PowerShell, as an owner it may take a
# folder from, and the folder read and then set by its path, in separate opens, so that a link
# put at the path in between had the folder it leads to set (#780's review, P1-1, P1-2, K1-2).
#
# What the script is told is held to a disk fixed in this computer (_FIXED, above), which it
# asks before it opens anything. The folders above the folder that aren't there are made first,
# for Administrators and SYSTEM to change and Users to read: made with the folder's own
# permissions, each would let every account make folders in it.
#
# It goes to the folder as it asks, and never by the path: from the drive's root down it opens
# each folder above by that folder's own name, inside the folder before it, which it keeps open
# (`Opened`: NtCreateFile with the folder before as its RootDirectory, declared in memory as
# R15.7.5's script declares what it calls). A name is opened as what it is, so a link is never
# followed: it is read from the open folder itself and stops the script. AppKata asks that of
# every folder above before the prompt (link_problem), and the script asked only the folder
# itself: a folder above that a program of the user's swapped for a symbolic link while the prompt
# waited led it, as the account that answered, to a server of the link's choosing (CR1, #807). A
# folder that is held open can't be renamed or deleted, so none on the way is another by the time
# the next is opened inside it.
#
# A folder that isn't there is made the same way, inside the folder that is held open, by a call
# that makes a new folder or fails: one that is at the name by then, a link too, stops the
# script. It looked for the missing folders by their paths and then made each by its path, in
# statements of their own, and `CreateDirectory` makes nothing for a path that is there and goes
# on through it: a folder above made a junction between the two had the Everyone folder made in
# the junction's target, with "create folders" for every account (#780's review, B1-C1). The
# Everyone folder itself is the last folder made so, and the script's one use of its whole path
# is the question about the drive.
#
# It makes a folder only where the user could make one (#815's review, P1-1; the owner's
# decision of 2026-12-23). #793 took from it the changing of a folder that is there. A folder
# that isn't there was still made wherever the setting named one: set to a folder that isn't
# there inside one only administrators can make things in (`C:\Program Files\<an app>`), the next
# install for everyone showed the prompt the user expected and left, in that folder, one in
# which every account can make folders: #793's harm one level down, for a program that reads
# the folders in its own. above_refusal passes such a folder above: it is Administrators', and
# nobody else can put another in its place. So the nearest folder above that is there has to
# let the user make a folder in it (make_refusal, asked before the prompt): where it does, the
# user could have made a folder there with no prompt, and the script's opens nothing that was
# closed. No folder is named in the rule. Windows' own folders and an installer's are refused
# by what they grant, and the root of the system drive as Windows sets it up passes. The script
# asks before the first folder it makes, of the folder it holds open then, whose permissions it
# reads from that open folder with its owner (`Given`; an entry for OWNER RIGHTS names the
# owner): one that became another's while the prompt waited is refused there. It is told whose
# "create folders" to look for, the SIDs AppKata's own session has without the groups of
# administrators (`$who`; user_sids), and in `$only` those of the groups that only take rights
# away from the user, those groups of administrators among them; from Windows and never from a
# setting. It compares them with the SIDs the folder's entries name, and sets nothing by them.
#
# Before the prompt the question is Windows' own to answer (lets_make_folders; read 3 of #815,
# R3-4 and R3-5). It was AppKata's reading of the permissions alone, in which a denial of
# "create folders" refused whoever it named, since the groups .NET tells of leave out those
# that only take rights away: a folder that gives the user the right and denies it to Guests, or
# to one other account, was refused, though the user could make a folder there. And a reading
# of the plain entries sees neither a folder's label nor an entry with a condition, so a folder
# Windows lets the user write nothing in passed. The script can't ask Windows so: it has
# administrator rights. It reads the entries in their order, as Windows does, the first that
# settles the right deciding, and counts a denial only where it names the user's (makes_folders
# is the same rule, which AppKata asks too before the prompt, so the prompt is never followed
# by the script's own refusal of a folder that didn't change).
EVERYONE_SDDL = "O:BAG:BAD:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICIIO;FA;;;CO)(A;OICI;0x1200a9;;;BU)(A;;0x4;;;BU)"     # R15.4.3's item 1
ABOVE_SDDL = "O:BAG:BAD:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;0x1200a9;;;BU)"
_EVERYONE_FOLDER = r"""$ErrorActionPreference = 'Stop'
function V([string]$b) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)) }
@FIXED@
$folder = V '@FOLDER@'
$who = V '@WHO@'
$only = V '@ONLY@'
$code = 1
try {
    if (-not (Fixed $folder)) { throw 'no fixed drive' }
    $names = $folder.Substring(3).Split('\')
    foreach ($n in $names) {
        if ((-not $n) -or ($n.TrimEnd('. ') -cne $n) -or ($n.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0)) { throw 'no name' }
    }
    $parts = [Security.AccessControl.AccessControlSections]'Access, Owner, Group'
    $own = [Security.AccessControl.DirectorySecurity]::new()
    $own.SetSecurityDescriptorSddlForm('@SDDL@', $parts)
    $above = [Security.AccessControl.DirectorySecurity]::new()
    $above.SetSecurityDescriptorSddlForm('@ABOVE@', $parts)
    $k = [Reflection.Emit.AssemblyBuilder]::DefineDynamicAssembly([Reflection.AssemblyName]::new('AppKataFolder'), [Reflection.Emit.AssemblyBuilderAccess]::Run).DefineDynamicModule('AppKataFolder').DefineType('AppKataFolder', [Reflection.TypeAttributes]'Public, Class')
    $how = [Reflection.MethodAttributes]'Public, Static, PinvokeImpl'
    $file = [Microsoft.Win32.SafeHandles.SafeFileHandle]
    $m = $k.DefinePInvokeMethod('NtCreateFile', 'ntdll.dll', $how, [Reflection.CallingConventions]::Standard, [int], [Type[]]@([IntPtr].MakeByRefType(), [int], [IntPtr], [IntPtr], [IntPtr], [int], [int], [int], [int], [IntPtr], [int]), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $m = $k.DefinePInvokeMethod('GetFileInformationByHandle', 'kernel32.dll', $how, [Reflection.CallingConventions]::Standard, [bool], [Type[]]@($file, [IntPtr]), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $m = $k.DefinePInvokeMethod('NtQuerySecurityObject', 'ntdll.dll', $how, [Reflection.CallingConventions]::Standard, [int], [Type[]]@($file, [int], [IntPtr], [int], [IntPtr]), [Runtime.InteropServices.CallingConvention]::Winapi, [Runtime.InteropServices.CharSet]::Unicode)
    $m.SetImplementationFlags($m.GetMethodImplementationFlags() -bor [Reflection.MethodImplAttributes]::PreserveSig)
    $k = $k.CreateType()
    $mem = [Runtime.InteropServices.Marshal]
    $word = [IntPtr]::Size
    $held = [Collections.Generic.List[object]]::new()
    function Opened([IntPtr]$in, [string]$name, [int]$share, [Security.AccessControl.DirectorySecurity]$make) {
        # One folder, by its own name inside the folder that is held open ($in; the drive's root by its NT name, inside none),
        # as what it is: a link is opened itself and never followed. With $make it is made, as a new folder with that owner
        # and those permissions, or not at all. Hands back the open folder, kept open, or nothing for one that isn't there.
        $us = $mem::AllocHGlobal(2 * $word)                                     # UNICODE_STRING: Length, MaximumLength, Buffer
        $mem::WriteInt16($us, 0, [int16](2 * $name.Length))
        $mem::WriteInt16($us, 2, [int16](2 * $name.Length + 2))
        $mem::WriteIntPtr($us, $word, $mem::StringToHGlobalUni($name))
        $sd = [IntPtr]::Zero
        if ($make) {
            $bytes = $make.GetSecurityDescriptorBinaryForm()
            $sd = $mem::AllocHGlobal($bytes.Length)
            $mem::Copy($bytes, 0, $sd, $bytes.Length)
        }
        $oa = $mem::AllocHGlobal(6 * $word)                                     # OBJECT_ATTRIBUTES: Length, RootDirectory, ObjectName,
        $mem::WriteInt32($oa, 0, 6 * $word)                                     # Attributes, SecurityDescriptor, SecurityQualityOfService
        $mem::WriteIntPtr($oa, $word, $in)
        $mem::WriteIntPtr($oa, 2 * $word, $us)
        $mem::WriteInt32($oa, 3 * $word, 0x40)                                  # OBJ_CASE_INSENSITIVE
        $mem::WriteIntPtr($oa, 4 * $word, $sd)
        $mem::WriteIntPtr($oa, 5 * $word, [IntPtr]::Zero)
        $io = $mem::AllocHGlobal(2 * $word)                                     # IO_STATUS_BLOCK
        $new = 1                                                                # FILE_OPEN: only what is there
        if ($make) { $new = 2 }                                                 # FILE_CREATE: only what isn't
        $got = [IntPtr]::Zero
        # list, traverse, read attributes, read permissions, synchronize; a directory, synchronous, as what it is (FILE_OPEN_REPARSE_POINT)
        $st = $k::NtCreateFile([ref]$got, 0x1200A1, $oa, $io, [IntPtr]::Zero, 0x80, $share, $new, 0x204021, [IntPtr]::Zero, 0)
        if (($st -eq -1073741772) -and (-not $make)) { return $null }           # STATUS_OBJECT_NAME_NOT_FOUND
        if ($st -ne 0) { throw 'not opened' }
        $h = $file::new($got, $true)
        $held.Add($h)
        if (-not $make) {
            $info = $mem::AllocHGlobal(64)                                      # BY_HANDLE_FILE_INFORMATION: its attributes come first
            if (-not $k::GetFileInformationByHandle($h, $info)) { throw 'not read' }
            if (($mem::ReadInt32($info) -band 0x400) -ne 0) { throw 'a link' }
        }
        $h
    }
    function Given($h) {
        # Whether the folder that is held open gives the user "create folders" in it (4), by its owner and its permissions as
        # they are now (5: both), read from the open folder and never by a path, in their order: the first entry that settles
        # it does, as Windows reads them. An entry counts when it is for the folder itself (8 marks one that is only for what
        # is made in it): a grant that names one of the user's SIDs gives it, and a denial takes it away that names one of
        # those or a group that only takes rights away from the user ($only). An entry for OWNER RIGHTS, which is no account,
        # is read as one that names the folder's owner.
        $size = 0x11000                                                         # more than an owner and permissions can take
        $sd = $mem::AllocHGlobal($size)
        if ($k::NtQuerySecurityObject($h, 5, $sd, $size, $mem::AllocHGlobal(4)) -ne 0) { throw 'not read' }
        $bytes = [byte[]]::new($size)
        $mem::Copy($sd, $bytes, 0, $size)
        $sids = $who.Split(',')
        $takes = $sids + $only.Split(',')
        $all = [Security.AccessControl.RawSecurityDescriptor]::new($bytes, 0)
        if (-not $all.Owner) { throw 'not read' }
        foreach ($a in $all.DiscretionaryAcl) {
            if (($a -isnot [Security.AccessControl.CommonAce]) -or $a.IsCallback -or (([int]$a.AceFlags -band 8) -ne 0)) { continue }
            $named = $a.SecurityIdentifier.Value
            if ($named -eq '@OWNER_RIGHTS@') { $named = $all.Owner.Value }
            if (([int]$a.AceQualifier -eq 1) -and (($a.AccessMask -band 0x50000004) -ne 0) -and ($takes -contains $named)) { return $false }
            if (([int]$a.AceQualifier -eq 0) -and (($a.AccessMask -band 4) -ne 0) -and ($sids -contains $named)) { return $true }
        }
        $false
    }
    $in = Opened ([IntPtr]::Zero) ('\??\' + $folder.Substring(0, 3)) 7 $null
    if (-not $in) { throw 'no drive' }
    $asked = $false
    for ($i = 0; $i -lt $names.Length - 1; $i++) {
        $next = Opened ($in.DangerousGetHandle()) ($names[$i]) 3 $null
        if (-not $next) {
            if (-not ($asked -or (Given $in))) { throw 'not given' }
            $asked = $true
            $next = Opened ($in.DangerousGetHandle()) ($names[$i]) 3 $above
        }
        $in = $next
    }
    if (-not ($asked -or (Given $in))) { throw 'not given' }
    [void](Opened ($in.DangerousGetHandle()) ($names[-1]) 3 $own)
    $code = 0
} catch { }
exit $code
"""


class Declined(Exception):
    """The user declined Windows' prompt for administrator rights (R15.2): the action is cancelled."""


def everyone_folder_script(path: str, who: list[str], deny_only: list[str] | tuple[str, ...] = ()) -> str:
    """The script that runs with administrator rights for the Programs folder for everyone's apps
    (R15.4.3): it makes `path`, Administrators', with item 1's permissions, and the folders above
    it that aren't there. It changes no folder that is there, `path` least of all: with anything
    at that name it makes nothing. And it makes nothing where the folder it would make the first
    one in doesn't give "create folders" to `who`, the user's SIDs (user_sids), or denies it to
    one of them or of `deny_only`, the groups that only take rights away from the user
    (deny_only_sids, admin_only_sids), before it gives it (makes_folders is its rule). Exits with 0 when the
    folder was made."""
    values = {"FOLDER": _b64(os.path.abspath(path)), "WHO": _b64(",".join(who)), "ONLY": _b64(",".join(deny_only)), "SDDL": EVERYONE_SDDL,
              "ABOVE": ABOVE_SDDL, "FIXED": _FIXED, "OWNER_RIGHTS": OWNER_RIGHTS}
    return re.sub(r"@([A-Z_]+)@", lambda m: values[m.group(1)], _EVERYONE_FOLDER)


def make_everyone_folder(path: str, who: list[str], deny_only: list[str] | tuple[str, ...] = ()) -> None:
    """Have Windows (UAC) make the Programs folder for everyone's apps, which isn't there, for
    the user whose SIDs `who` are, with `deny_only` those of the groups that only take rights
    away from the user. Declined when the prompt is; an OSError when the script couldn't, as when
    something is at `path` by the time it runs, or the folder it is to be made in no longer gives
    the user "create folders"."""
    code = run_script_elevated(everyone_folder_script(path, who, deny_only))
    if code == 1223:
        raise Declined()
    if code:
        raise OSError(f"couldn't make {path}, the folder for everyone's apps, with administrator rights")


# what the refusal of a loosened app folder goes on to say (R15.4.3)
NOT_SET_RIGHT = "setting it right would keep whatever was put in it meanwhile, so uninstall the app and install it again"
# and that of a Programs folder for everyone's apps that is there and isn't as AppKata makes one (R15.4.3; CR1, #793)
NEVER_CHANGED = "a folder that is already there is never changed (remove it, or choose another folder for everyone's apps in Settings)"
# and that of something at that folder's name that is no folder, before the same words (CR1, #821)
NOT_A_FOLDER = "what is at its path is a file and no folder"


def link_problem(path: str) -> str:
    """Why a folder for everyone's apps is no folder of its own, or "" (R15.4.3): it is a junction
    or another kind of link (any reparse point), or its path leads through one. Whoever made the
    link can point it elsewhere, whatever the folder it leads to allows. Nothing here follows a
    link to find out: the folder's own entry is read (`lstat`), then where its path ends, which
    is asked of a folder that isn't there yet too, so none is made through a link above it."""
    import stat
    try:
        st = os.lstat(path)
    except OSError:
        st = None               # nothing there yet
    if st and (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return "it is a junction or another kind of link, which whoever made it can point at another folder"
    real = os.path.realpath(path)
    if os.path.normcase(real) != os.path.normcase(os.path.abspath(path)):
        return f"its path leads through a link, to {real}"
    return ""


# The rights by which a folder, or what is in it by name, is renamed, deleted or given other
# permissions: "delete subfolders and files", DELETE, WRITE_DAC, WRITE_OWNER and GENERIC_ALL.
REPLACE_BITS = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000


def above_problem(acl: dict, me: str) -> str:
    """Why a folder above the Programs folder for everyone's apps can't be relied on, or ""
    (R15.4.3). `acl` is what read_acl() returns. It is not acl_problem()'s rule: such a folder may
    inherit its permissions, and other accounts may make things in it, as they may at the root of
    the system drive. What they may not is put another folder in its place, or in the place of
    one inside it: so it belongs to you, Administrators or Windows itself, and nobody else may
    rename it, delete it, delete what is in it, set its permissions or take it over. A grant that
    is only for what is made in it later (inherit-only) says nothing of the folder itself.

    A grant to OWNER RIGHTS (S-1-3-4) is the folder's own owner's, and names no other account:
    the owner is one of those four by then. It was read as another account, so every folder under
    one that grants its owner so was refused, "can be renamed or replaced by another account
    (S-1-3-4)": a folder Python makes for its user alone has that grant (`os.mkdir` with mode
    0o700, since its fix of CVE-2024-4030), and what is made in it inherits it. Found by the
    first run on Windows after #780, where the tests' own folders are such."""
    trusted = {me, ADMINS, SYSTEM, TRUSTED_INSTALLER}
    if acl.get("owner") not in trusted:
        return "belongs to another account"
    trusted.add(OWNER_RIGHTS)               # the owner's, who is one of them
    for r in acl.get("rules", []):
        if r.get("type") != "Allow" or r.get("sid") in trusted or r.get("prop", 0) & 2:
            continue
        if int(r.get("rights") or 0) & REPLACE_BITS:
            return f"can be renamed or replaced by another account ({r.get('sid')})"
    return ""


def folders_above(path: str) -> list[str]:
    """Every folder above `path`, the nearest first, up to the root of its drive."""
    out, at = [], os.path.abspath(path)
    while (up := os.path.dirname(at)) != at:
        out.append(up)
        at = up
    return out


def above_refusal(path: str) -> str:
    """Why the Programs folder for everyone's apps at `path` is refused for a folder above it, or
    "" (R15.4.3; CR1, #340). The folder is a setting, so it can be anywhere, and only it and the
    app's folder were ever checked: under a folder that other accounts may rename (a folder made on
    a data drive, as Windows makes one), one of them renames that folder and makes another of the
    same name, with a Programs folder and an app's folder of its own in it, and every account's
    Start-menu shortcut then starts that program. So every folder above it that is there is read, up to the drive's
    root, at each install for everyone. One that isn't there is made by the script that makes the
    Programs folder, as Administrators' (everyone_folder_script)."""
    for above in folders_above(path):
        if not os.path.isdir(above):
            continue
        try:
            acl, me = read_acl(above)
        except OSError as e:
            return f"the folder {above} above it can't be checked ({e.strerror or e})"
        if why := above_problem(acl, me):
            return f"the folder {above} above it {why}"
    return ""


# what the refusal of an Everyone folder that isn't there goes on to say, of the folder it would be made in (R15.4.3; #815's review, P1-1)
NOT_YOURS_TO_MAKE_IN = ("doesn't let you make folders in it, and the folder for everyone's apps is made, with administrator rights, "
                        "only where you could make a folder yourself (choose another folder for everyone's apps in Settings)")
# a denial of "create folders": the right itself, or one of the two wider words Windows keeps for it (GENERIC_WRITE, GENERIC_ALL)
_DENIES_FOLDERS = APPEND_DATA | 0x40000000 | 0x10000000

# The SIDs that give a session something only when it has administrator rights (R15.4.3; read 3
# of #815, R3-3; the owner's decision of 2026-12-23). The rule for the Everyone folder is that
# the user could make a folder there without those rights, and the session AppKata runs in can
# have them: started by "Run as administrator", or on a computer where UAC is turned off. With
# Administrators among the user's SIDs, `C:\Program Files\<an app>\Programs` passed, and a
# folder every account can make folders in was made where only administrators can make things,
# by a setting any program of the user's can write. So these count for nobody, in a grant and as
# a folder's owner: Administrators, "a local account and member of Administrators" (S-1-5-114),
# SYSTEM and TrustedInstaller, which are never a user's; the computer's operators' groups (Power
# Users 547, Account 548, Server 549, Print 550 and Backup Operators 551, Pre-Windows 2000
# Compatible Access 554, Network Configuration 556 and Cryptographic Operators 569); and a
# domain's groups of administrators, by the last number of their SID (Enterprise Read-only Domain
# Controllers 498, Domain Admins 512, Domain Controllers 516, Cert Publishers 517, Schema Admins
# 518, Enterprise Admins 519, Group Policy Creator Owners 520, Read-only Domain Controllers 521,
# RAS and IAS Servers 553). Each but SYSTEM and TrustedInstaller is a group Windows itself keeps
# out of an administrator's session until a UAC prompt is answered (the list of "Teach Your Apps
# To Play Nicely With Windows Vista User Account Control", MSDN Magazine, January 2007, Figure 3;
# the read of #815's last round, L1), where it only takes rights away: a
# folder that names one of the operators' or a domain's groups alone would otherwise pass in a
# session that has answered one, as Program Files did. An account is never one of them, the
# built-in Administrator neither: what it may do comes from its groups.
ADMIN_ONLY = frozenset({ADMINS, "S-1-5-114", SYSTEM, TRUSTED_INSTALLER,
                        *(f"S-1-5-32-{n}" for n in (547, 548, 549, 550, 551, 554, 556, 569))})
_ADMIN_ONLY_OF_A_DOMAIN = re.compile(r"S-1-5-21-\d+-\d+-\d+-(498|512|516|517|518|519|520|521|553)")


def admin_only(sid) -> bool:
    """Whether a SID gives a session something only when it has administrator rights (ADMIN_ONLY has which, and why)."""
    return bool(sid) and (sid in ADMIN_ONLY or bool(_ADMIN_ONLY_OF_A_DOMAIN.fullmatch(sid)))


def user_sids(acl: dict, me: str) -> list[str]:
    """The SIDs a grant can name to give the user something: the user's own, and those of the
    groups Windows counts for the user (`groups` of what read_acl() returns), without those
    that give something only with administrator rights (admin_only), whatever the session has:
    the rule is what the user could do without them."""
    return sorted(sid for sid in {me, *(acl.get("groups") or [])} if sid and not admin_only(sid))


def admin_only_sids(acl: dict, me: str) -> list[str]:
    """The SIDs of the session that user_sids() leaves out. A denial that names one still counts
    for the user, as it does where Windows has made of such a group one that only takes rights
    away (deny_only_sids): the script is told them with those."""
    return sorted(sid for sid in {me, *(acl.get("groups") or [])} if admin_only(sid))


def makes_folders(acl: dict, who, deny_only=()) -> bool:
    """Whether a folder's permissions give "create folders" in it to the user whose SIDs `who`
    are (R15.4.3; user_sids, which has none that gives something only with administrator
    rights), with `deny_only` those of the groups that only take rights away from the user
    (deny_only_sids, and admin_only_sids). `acl` is what read_acl() returns. Its entries are read in
    their order, as Windows reads them, and the first that settles the right does. A grant gives
    it when it names one of `who` and is for the folder itself: one only for what is made in it
    later (inherit-only) says nothing of the folder. A denial of it takes it away when it names
    one of `who` or of `deny_only`: one that names another account says nothing of the user. It
    refused whoever it named, and wherever it stood, so a folder open to the user and closed to
    Guests was refused (read 3 of #815, R3-4).

    An entry for OWNER RIGHTS (S-1-3-4) is one that names the folder's owner, grant or denial:
    OWNER RIGHTS is no account, and Windows reads such an entry for whoever owns the folder. It
    was read as nobody's (read 5 of #815, L1; above_problem has the same SID read as another
    account). So a folder of the user's own that gives its owner the right and names the user
    nowhere was refused, though Windows lets the user make a folder there: a folder Python makes
    for its user alone is such a one (`os.mkdir` with mode 0o700). And a denial to OWNER RIGHTS
    in a folder the user owns went unread. A folder whose owner isn't known gives nothing. And
    one whose owner is a group of administrators gives nothing by such an entry, to anyone:
    user_sids() has no such group.

    This is the rule of the script with administrator rights, which asks it of the folder it
    holds open (`Given` in everyone_folder_script). Whether the session could make a folder is
    Windows' to say (lets_make_folders), and AppKata asks both before the prompt: both have to
    say yes. Windows answers for the session as it is, with administrator rights where it has
    them, and this for the user without them."""
    who = set(who)
    takes = who | set(deny_only)
    owner = acl.get("owner")
    if not owner:
        return False
    for r in acl.get("rules", []):
        if r.get("prop", 0) & 2:
            continue
        rights, sid = int(r.get("rights") or 0), r.get("sid")
        if sid == OWNER_RIGHTS:
            sid = owner                     # the owner's, whoever that is
        if r.get("type") == "Deny" and rights & _DENIES_FOLDERS and sid in takes:
            return False
        if r.get("type") == "Allow" and rights & APPEND_DATA and sid in who:
            return True
    return False


def lets_make_folders(folder: str) -> bool:
    """Whether Windows lets this session make a folder in `folder`, which is there (R15.4.3;
    read 3 of #815, R3-4 and R3-5): asked of Windows itself, by opening the folder for the right
    to add a folder to it ("create folders", FILE_ADD_SUBDIRECTORY) and for nothing else. So
    every rule Windows applies is counted, by Windows: a denial to the user or to a group that
    only takes rights away from the user and none to another account, the order of the entries,
    a label the session is below, an entry with a condition. Nothing is made or changed: the
    folder is opened and closed.

    It is opened by NtOpenFile, as a folder and as what it is (a link is never followed), shared
    with every other use of it. CreateFileW would ask for more than the one right (to wait on
    the folder and to read its attributes), and opens a folder only "for backup", which lets a
    session that holds the backup and restore privileges in at any folder. False where Windows
    says access is denied; an OSError for any other answer, with Windows' words for it."""
    import ctypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_wchar_p)]

    class ObjectAttributes(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", ctypes.c_void_p), ("ObjectName", ctypes.POINTER(UnicodeString)),
                    ("Attributes", ctypes.c_ulong), ("SecurityDescriptor", ctypes.c_void_p), ("SecurityQualityOfService", ctypes.c_void_p)]

    class IoStatusBlock(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_void_p)]

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtOpenFile.restype = ctypes.c_long
    ntdll.NtOpenFile.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_ulong, ctypes.POINTER(ObjectAttributes),
                                 ctypes.POINTER(IoStatusBlock), ctypes.c_ulong, ctypes.c_ulong]
    ntdll.NtClose.argtypes = [ctypes.c_void_p]
    ntdll.RtlNtStatusToDosError.restype = ctypes.c_ulong
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_long]
    name = "\\??\\" + os.path.abspath(folder)                  # the folder by its NT name, as the script names the drive's root
    size = len(name.encode("utf-16-le"))
    text = UnicodeString(size, size + 2, name)
    attributes = ObjectAttributes(ctypes.sizeof(ObjectAttributes), None, ctypes.pointer(text), 0x40, None, None)       # OBJ_CASE_INSENSITIVE
    handle, io = ctypes.c_void_p(), IoStatusBlock()
    # share: read, write and delete (7); a directory (1), as what it is (FILE_OPEN_REPARSE_POINT, 0x200000)
    status = ntdll.NtOpenFile(ctypes.byref(handle), APPEND_DATA, ctypes.byref(attributes), ctypes.byref(io), 7, 0x200001)
    if status == 0:
        ntdll.NtClose(handle)
        return True
    if (status & 0xFFFFFFFF) == 0xC0000022:                     # STATUS_ACCESS_DENIED
        return False
    raise ctypes.WinError(ntdll.RtlNtStatusToDosError(status))


SE_GROUP_USE_FOR_DENY_ONLY = 0x10           # a group of a token's that only takes rights away: a denial that names it counts, a grant doesn't


def token_user() -> str:
    """The SID of the account this process runs as, read from its own token (TokenUser) with
    Windows' own calls and no other program. An OSError when Windows doesn't say."""
    import ctypes
    from ctypes import wintypes
    advapi32, kernel32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):      # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))                         # TokenUser: how much it takes
        held = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(ctypes.c_void_p)))
        if not advapi32.GetTokenInformation(token, 1, held, len(held), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        text = ctypes.c_void_p()                    # TOKEN_USER starts with the pointer to the account's SID
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(held).value, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)


def deny_only_sids() -> list[str]:
    """The SIDs of the groups that only take rights away from this session, read from its own
    token (TokenGroups). Administrators is such a group for an administrator who has answered no
    UAC prompt. read_acl()'s `groups` are .NET's, which leaves these out; the script with
    administrator rights is told them too, so a denial that names one counts there as it does
    for Windows (everyone_folder_script)."""
    import ctypes
    from ctypes import wintypes

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TokenGroups(ctypes.Structure):
        _fields_ = [("GroupCount", wintypes.DWORD), ("Groups", SidAndAttributes * 1)]

    advapi32, kernel32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):      # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 2, None, 0, ctypes.byref(size))                         # TokenGroups: how much it takes
        held = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(TokenGroups)))
        if not advapi32.GetTokenInformation(token, 2, held, len(held), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        count = TokenGroups.from_buffer(held).GroupCount
        out = []
        for group in (SidAndAttributes * count).from_buffer(held, TokenGroups.Groups.offset):
            if not group.Attributes & SE_GROUP_USE_FOR_DENY_ONLY:
                continue
            text = ctypes.c_void_p()
            if not advapi32.ConvertSidToStringSidW(group.Sid, ctypes.byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            out.append(ctypes.wstring_at(text.value))
            kernel32.LocalFree(text)
        return sorted(set(out))
    finally:
        kernel32.CloseHandle(token)


def make_refusal(path: str) -> tuple[str, list[str], list[str]]:
    """Why the Programs folder for everyone's apps, which isn't there, isn't made at `path`, or
    "", and what the script that makes it is told of the user: the user's SIDs, and those of
    the groups that only take rights away from the user (R15.4.3; #815's review, P1-1). The
    script makes a folder in which every account can make folders, wherever the setting names
    one. So the nearest folder above that is there, which the first folder the script makes goes
    into, has to let the user make a folder in it: then the user could have made a folder there
    with no prompt, and nothing that was closed to other accounts is opened by the user's own
    UAC prompt. No folder is named here: `C:\\Program Files`, `C:\\Windows` and a folder an
    installer made are refused by what they grant. Asked only of a folder that is to be made:
    one that is there, and as the script makes it, was made already.

    Windows is asked first, and says whether this session could (lets_make_folders; read 3 of
    #815, R3-4 and R3-5). Then the folder's permissions are read as the script will read them
    (makes_folders): where that reading refuses a folder Windows allows, the script would refuse
    it after the prompt, so it is refused here, before one, in the same words.

    That reading is of the user without administrator rights (read 3 of #815, R3-3): the SIDs
    it looks for are the session's without the groups of administrators (user_sids), which are
    told with the groups that only take rights away (admin_only_sids). So a session that has
    administrator rights, which Windows lets make a folder in `C:\\Program Files`, is refused
    there as a user who has answered no UAC prompt is."""
    for above in folders_above(path):
        if os.path.isdir(above):
            break
    else:
        return "no folder above it is there", [], []
    refused = f"the folder {above} above it {NOT_YOURS_TO_MAKE_IN}"
    try:
        if not lets_make_folders(above):
            return refused, [], []
        acl, me = read_acl(above)
        deny_only = deny_only_sids()
    except OSError as e:
        return f"the folder {above} above it can't be checked ({e.strerror or e})", [], []
    who, deny_only = user_sids(acl, me), sorted({*deny_only, *admin_only_sids(acl, me)})
    return ("" if makes_folders(acl, who, deny_only) else refused), who, deny_only


# What the refusal of an app's folder that was there before the app's first install says (R15.4.3).
# Such a folder is also what an uninstall leaves when something in it couldn't be removed: what
# another account put in a folder that was loose (#339, whose refusal says to uninstall the app
# and install it again). The refusal stays (the owner's decision, 2026-12-23): its error names
# the folder, as every refusal here does, and says what the user is to do and what that takes.
# It said only that the folder was there, which left the user who had followed #339's advice at
# a second refusal with no way on. Another account's folder has no such advice: it may be that
# account's app.
# All that is known of it is that none of this account's installs is in it, and the words say no
# more: "no installed app is in it" was said of a folder an elevated installer or an administrator
# may have put a program in, with "remove it" after it (#1025's review, P1-1).
ALREADY_THERE = ("it is already there, and none of your installs is in it (remove it to install the app here, "
                 "which needs administrator rights where an uninstall couldn't remove it)")
ANOTHERS_THERE = "it is already there and belongs to another account, which may have installed an app in it"


def already_there(path: str) -> str:
    """Why an app's folder that no record names is refused when something is at its path
    (R15.4.3), in the words for whose it is. "No record" is this account's: an app's folder is
    named by an id that is unique in one account's installs, so another account's app of the
    same name, installed for everyone, is in the folder this account's would go into. The
    refusal said "no app AppKata installed is in it" of that folder too, without reading whose
    it is, which sent the user to look for a planted folder (#780's review, P1-6). Its owner
    is read for these words alone, of a folder that is no link (the caller asks): nothing of
    it is set, and it is refused whoever owns it."""
    try:
        acl, me = read_acl(path)
    except (OSError, ValueError):
        return ALREADY_THERE
    return ALREADY_THERE if acl.get("owner") in (me, ADMINS, SYSTEM, TRUSTED_INSTALLER) else ANOTHERS_THERE


def _not_safe(path: str, why: str) -> PermissionError:
    return PermissionError(f"{path} isn't safe for apps for everyone: {why}")


def check_programs_folder(path: str) -> tuple[list[str], list[str]] | None:
    """Refuse the Programs folder for everyone's apps at `path` for what is wrong with it, reading only and
    making nothing: the half of :func:`secure_folder` that asks, which that function's own text describes.
    A PermissionError in its words where the folder is on no fixed disk, is a link or reached through one, has
    a folder above it that another account can change, is a file, is the user's own, another account's or
    loosened, or isn't there and can't be made where the user could make a folder too.

    None for a folder that is there and right. For one that isn't there and may be made, what the script that
    makes it is told of the user (:func:`make_refusal`'s SIDs), for :func:`make_everyone_folder`.

    It is its own function so that a move asks it while the old copy is still installed (install.install): asked
    only with the making, after the old copy's uninstall, a refusal it could have given beforehand left the app
    uninstalled, with the same refusal waiting for the next try (pass 3 of #1096's review, what held of P3-24)."""
    if why := drive_problem(path):
        raise _not_safe(path, why)
    if why := link_problem(path):
        raise _not_safe(path, why)
    if why := above_refusal(path):
        raise _not_safe(path, why)
    if not os.path.isdir(path):
        # A file at the folder's name is refused here, as a folder that is there and isn't right
        # is, with nothing asked of Windows. The script makes nothing at a name that is taken,
        # so the user was asked for administrator rights by a prompt that could only be
        # followed by "couldn't make <folder>" (CR1, #821).
        if os.path.lexists(path):
            raise _not_safe(path, f"{NOT_A_FOLDER}; {NEVER_CHANGED}")
        why, who, deny_only = make_refusal(path)
        if why:
            raise _not_safe(path, why)
        return who, deny_only
    acl, me = read_acl(path)
    if problem := acl_problem(acl, me, True):
        raise _not_safe(path, f"{problem}; {NEVER_CHANGED}")
    return None


def secure_folder(path: str, root: bool, recorded: bool = False) -> None:
    """Create a folder for everyone's apps, or check one, so no other account can change what's in
    it (R15.4.3). `root` is the Programs folder itself; of an app's folder, `recorded` says an
    install's record names it: the app is installed there, and this is its update.

    Both folders are on a disk fixed in this computer, by their paths' own text and what Windows
    says of the drive (:func:`drive_problem`): the first thing asked of a folder, before it is
    checked or made here, or its path told to a script with administrator rights (CR1, #800).

    Neither folder is a link or reached through one (:func:`link_problem`), which is asked before
    its owner or its permissions are read or set, and before anything is made at it. Windows reads
    and sets those of the folder a junction leads to, never the junction's own: another account's
    junction where an app's folder goes, to a folder of the user's, was found to be the user's, "set
    right" there (every account given read and run of the user's own files) and installed into,
    and was still that account's to point at a program of its own (CR1, #338).

    An app's folder that no record names is made here, by a call that fails when anything is
    already at its path, so the folder a first install goes into is one AppKata made a moment ago:
    one already there is refused, never adopted (#338), in the words for whose it is
    (:func:`already_there`): what an uninstall couldn't remove whole is such a folder too, and the
    error says that it is to be removed and what that takes.

    No folder above the Programs folder is one that another account can rename or put another
    in the place of (:func:`above_refusal`): asked with the Programs folder, before it is read
    or made. The app's folder is in the Programs folder, so its call asks nothing above.

    The Programs folder is Administrators' (acl_problem): one that isn't there is made, by the
    script that runs with administrator rights (make_everyone_folder), never from here, and only
    where the user could make a folder too (:func:`make_refusal`): inside a folder that doesn't
    let the user make a folder, by Windows' own answer, it is refused, with no prompt (#815's
    review, P1-1; read 3 of #815, R3-4 and R3-5). Declined
    when the user declines that script's prompt. One that is there is used as it is or refused,
    and never changed, by AppKata or by that script, which isn't asked: the user's own, another
    account's, or Administrators' with permissions that were loosened, each is refused with what
    is wrong with it and what to do (NEVER_CHANGED), and so is a file at its name (NOT_A_FOLDER),
    where the script could only fail (CR1, #821). The folder is a setting, and a step with
    administrator rights that set right whatever folder the setting named gave an Administrators'
    folder of the setting's choosing to every account to make folders in (CR1, #793).

    An app's folder is protected once, when it is made here, and only checked after
    that: one found loosened is refused, whoever owns it, and never set right. Setting it right
    reset the folder's own permissions and nothing in it, so a file another account had put
    beside the program while the folder was loose stayed there, that account's, in a folder
    reported safe (CR1, #339). Uninstalling removes the folder, and installing again makes one."""
    def refuse(why: str):
        return _not_safe(path, why)

    if root:
        # what is asked of it (check_programs_folder), then the making of one that isn't there, read once made
        make = check_programs_folder(path)
        if make is not None:
            make_everyone_folder(path, *make)
            if why := link_problem(path):   # once it is there: where its path ends
                raise refuse(why)
            acl, me = read_acl(path)
            if problem := acl_problem(acl, me, True):
                raise refuse(f"{problem}; {NEVER_CHANGED}")
        return
    if why := drive_problem(path):
        raise refuse(why)
    if why := link_problem(path):
        raise refuse(why)
    try:
        os.mkdir(path)
        created = True
    except FileExistsError:
        if not recorded:
            raise refuse(link_problem(path) or already_there(path)) from None
        created = False
    if why := link_problem(path):       # once it is there: where its path ends
        raise refuse(why)
    acl, me = read_acl(path)
    problem = acl_problem(acl, me, False)
    if problem and created:
        protect(path, me)
        acl, me = read_acl(path)
        problem = acl_problem(acl, me, False)
    elif problem and acl.get("owner") in (me, ADMINS):
        problem += f"; {NOT_SET_RIGHT}"
    if problem:
        raise refuse(problem)


# ---------------------------------------------------------------- Authenticode, Mark of the Web (R15.11)
def authenticode(path: str) -> tuple[str, str]:
    """(status, signer) from Windows' signature check: Valid, NotSigned, HashMismatch, NotTrusted, …"""
    try:
        d = json.loads(powershell(
            "$s=Get-AuthenticodeSignature -LiteralPath $env:AK_P; @{status=[string]$s.Status; signer=$(if ($s.SignerCertificate)"
            " { $s.SignerCertificate.GetNameInfo('SimpleName',$false) } else { '' })} | ConvertTo-Json -Compress", {"AK_P": path}))
        return d.get("status", ""), d.get("signer") or ""
    except (OSError, ValueError) as e:
        log.warning("Authenticode check of %s failed: %s", path, e)
        return "", ""


def signature_verdict(status: str) -> str:
    """"signed" (Verified), "bad" (blocks the install) or "" (judged by its checksum alone)."""
    if status == "Valid":
        return "signed"
    if status == "HashMismatch":          # signed, but the file was changed since
        return "bad"
    return ""


def zone_identifier(url: str) -> str:
    return f"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl={url}\r\n"


def mark_of_web(path: str, url: str) -> None:
    """Mark a file as downloaded from the internet, as a browser does (R15.11.1)."""
    try:
        with open(path + ":Zone.Identifier", "w", newline="") as f:
            f.write(zone_identifier(url))
    except OSError as e:
        log.warning("couldn't mark %s: %s", path, e)


def mark_tree(folder: str, url: str) -> None:
    for dp, _, fs in os.walk(folder):
        for f in fs:
            mark_of_web(os.path.join(dp, f), url)


# ---------------------------------------------------------------- .msix (R15.7.4)
class NotAPackage(ValueError):
    """A file that is no `.msix` package: no archive, one with no `AppxManifest.xml`, or one whose manifest
    can't be read or names no package."""


def msix_name(file: str) -> str:
    """The package name in an .msix's AppxManifest.xml. A NotAPackage for a file that has none: each kind of
    such a file raised an error of its reader's own (`zipfile.BadZipFile`, `KeyError`, an XML `ParseError`),
    none of them an `OSError`, so an install said Python's words for it, "File is not a zip file" (pass 4 of
    #1096's review, P4-34)."""
    import zipfile
    import xml.etree.ElementTree as ET
    try:
        with zipfile.ZipFile(file) as z:
            root = ET.fromstring(z.read("AppxManifest.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError, UnicodeError) as e:
        raise NotAPackage(str(e)) from None
    for el in root.iter():
        if el.tag.endswith("Identity") and el.get("Name"):
            return el.get("Name")
    raise NotAPackage("its manifest names no package")


def msix_add(file: str) -> str:
    """Add a package for the current user (R15.7.4), and give its name (:func:`msix_name`): once this returns the
    package is installed, whatever a later question about it answers. A NotAPackage, with nothing run, for a
    file that is none."""
    name = msix_name(file)
    powershell("Add-AppxPackage -Path $env:AK_P -ForceApplicationShutdown", {"AK_P": file}, timeout=1800)
    return name


def msix_full_name(name: str) -> str:
    """The full name of the package of this name that is installed for the current user, which a record keeps."""
    return powershell("(Get-AppxPackage -Name $env:AK_N | Select -First 1).PackageFullName", {"AK_N": name}).strip()


def msix_install(file: str) -> str:
    """Install for the current user; returns the package's full name. An install that must know the package is
    added though its full name couldn't be read runs the two steps itself (:func:`msix_add`,
    :func:`msix_full_name`)."""
    return msix_full_name(msix_add(file))


def msix_installed(full_name: str) -> str:
    """The full name of the package that is installed now for this user under the name, the architecture and the
    publisher of `full_name` (`<Name>_<Version>_<Architecture>_<ResourceId>_<PublisherId>`): that very one, or
    another version of it, updated outside AppKata; "" when none is. A record keeps the full name, which holds
    the version.

    The architecture is compared too, as the full names have it (their third part): a package installed in two
    architectures (a framework, on the Windows VM) is two packages of one name and publisher, and the first of
    them was given, whichever the record named (the owner's decision 7 of Dec 31)."""
    parts = full_name.split("_")
    whole = len(parts) >= 5
    by = {"AK_N": parts[0], "AK_A": parts[2] if whole else "", "AK_P": parts[-1] if whole else ""}
    return powershell("(Get-AppxPackage -Name $env:AK_N | Where-Object { (-not $env:AK_P -or $_.PublisherId -eq $env:AK_P) -and "
                      "(-not $env:AK_A -or ($_.PackageFullName -split '_')[2] -eq $env:AK_A) } | "
                      "Select -First 1).PackageFullName", by).strip()


def msix_remove(full_name: str) -> None:
    powershell("Remove-AppxPackage -Package $env:AK_N", {"AK_N": full_name}, timeout=600)


# ---------------------------------------------------------------- registering with Windows (R15.14)
def _hkcu_set(path: str, values: dict[str, str]) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as k:
        for name, value in values.items():
            winreg.SetValueEx(k, name or None, 0, winreg.REG_SZ, value)


def autostart_get() -> str:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, "AppKata")[0]
    except OSError:
        return ""


# Where Task Manager's Startup tab, and Settings' Startup apps, keep an entry the user turned off: a binary value
# of the entry's name, whose first byte is even for on (02, 06) and odd for off (03, 07). The Run value stays as
# it is either way, and an entry with no value here is on.
STARTUP_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def autostart_enabled(command: str, approved: bytes | None) -> bool:
    """Whether AppKata really starts at login (R15.14): its Run value is there, and Windows' own switch for
    it (`approved`: the StartupApproved value, where there is one) doesn't say off. Only the Run value
    was read, which Task Manager leaves alone: Settings showed "Start in the tray at login" on for an entry
    the user had turned off there, and turning it on in Settings changed nothing (CR1, #349)."""
    return bool(command) and not (approved and approved[0] % 2)


def _hkcu_delete_value(key: str, name: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except OSError:
        pass


def autostart_approved() -> bytes | None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED) as k:
            value = winreg.QueryValueEx(k, "AppKata")[0]
    except OSError:
        return None
    return bytes(value) if isinstance(value, (bytes, bytearray)) else None


def autostart_on() -> bool:
    return autostart_enabled(autostart_get(), autostart_approved())


def autostart_stale(command: str, exists=None) -> bool:
    """Whether a Run value starts a program that is no longer there: its program, quoted or not, is named by a
    whole path and no file is at it. No value is none, and a program named without its folder can't be told."""
    import ntpath
    program = split_command(command)[0]
    return bool(program) and ntpath.isabs(program) and not (exists or os.path.isfile)(program)


def clear_stale_autostart() -> bool:
    """Remove AppKata's start-at-login entry when the program it starts is gone, as AppKata starts (R15.14);
    whether it did. The uninstaller removes the entry of the account it runs as, which for an Everyone install
    uninstalled through an administrator's account is not the user's, and never another account's: each kept a
    value that named an appkata.exe that was gone (CR1, #603). An AppKata that starts in such an account, from
    another folder, clears it. One that is installed where the value says leaves it: its program is there."""
    if not IS_WINDOWS:
        return False
    command = autostart_get()
    if not autostart_stale(command):
        return False
    autostart_set("")
    log.info("removed the start-at-login entry: the program it started is gone (%s)", split_command(command)[0])
    return True


def autostart_set(command: str) -> None:
    """command "" removes the value. Either way Windows' own switch for the entry goes (STARTUP_APPROVED): an
    entry with none is on, so turning it on in Settings turns on one that Task Manager had turned off."""
    if command:
        _hkcu_set(RUN_KEY, {"AppKata": command})
    else:
        _hkcu_delete_value(RUN_KEY, "AppKata")
    _hkcu_delete_value(STARTUP_APPROVED, "AppKata")


def scheme_get(everyone: bool = False) -> str:
    """The command of the appkata:// handler (R15.14): the user's own, under HKCU, or with `everyone`
    the one registered for all users, under HKLM, which is where AppKata's setup writes it when it
    installs for Everyone (appkata.iss, HKA). "" where there is none. Windows runs the user's own
    where both are there. Only HKCU was read: after an Everyone setup the handler worked and
    Settings showed it off (CR1, #374)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE if everyone else winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\appkata\shell\open\command") as k:
            return winreg.QueryValueEx(k, None)[0]
    except OSError:
        return ""


def scheme_state(mine: str, everyones: str) -> str:
    """What Settings shows of the appkata:// handler (R15.14), from the two commands (scheme_get):
    "" when no handler is registered; "me" when the user has one of their own, which the setting
    removes; "everyone" when the only one is all users', which is on and which the setting can't
    remove (HKLM takes administrator rights). With both, the user's own is the one Windows runs and
    the one that goes: what is left then is all users'."""
    return "me" if mine else "everyone" if everyones else ""


def scheme_set(command: str) -> None:
    """appkata:// links (R11.3); command "" removes the handler."""
    import winreg
    if command:
        _hkcu_set(r"Software\Classes\appkata", {"": "URL:AppKata link", "URL Protocol": ""})
        _hkcu_set(r"Software\Classes\appkata\shell\open\command", {"": command})
        return
    for sub in (r"shell\open\command", r"shell\open", "shell", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\appkata" + ("\\" + sub if sub else ""))
        except OSError:
            pass


# ---------------------------------------------------------------- what else is installed (R15.12)
def inventory() -> dict[str, tuple[str, str]]:
    """normalized name → (where, version) for apps installed on this computer."""
    found: dict[str, tuple[str, str]] = {}
    for e in uninstall_entries().values():
        if e.get("SystemComponent") or not e.get("DisplayName") or e.get("key") == APPKATA_UNINSTALL_KEY:
            continue
        for form in _name_forms(e["DisplayName"]):
            found.setdefault(form, (f"Windows apps ({e['DisplayName']})", str(e.get("DisplayVersion") or "")))
    home = os.path.expanduser("~")
    for base, label in ((os.path.join(home, "scoop", "apps"), "Scoop"),
                        (os.path.join(os.environ.get("ProgramData") or "C:\\ProgramData", "chocolatey", "lib"), "Chocolatey")):
        if os.path.isdir(base):
            for name in os.listdir(base):
                found.setdefault(_norm(name), (f"{label} ({name})", ""))
    menus = [start_menu("me")]
    try:
        menus.append(start_menu("everyone"))
    except OSError as e:
        log.warning("the all-users Start menu isn't read: %s", e)
    lnks = [os.path.join(dp, f) for menu in menus for dp, _, fs in os.walk(menu) for f in fs
            if f.lower().endswith(".lnk") and not re.search(r"uninstall|readme|help|website", f, re.I)]
    # A shortcut whose program is gone is no install: an app for everyone whose shortcut outlived it (an uninstall
    # that couldn't delete it, or one made before the prompt's answer was read) was shown as installed outside
    # AppKata to every account, and AppKata refused to install it until an administrator deleted the shortcut
    # (CR1, #347). Only a program on a disk is looked for: one on a server isn't asked after, and counts as before.
    try:
        targets = shortcut_targets(*menus) if lnks else {}
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.warning("the Start menus' shortcuts are all counted, their programs unread: %s", e)
        targets = {}
    for lnk in lnks:
        program = targets.get(os.path.normcase(os.path.normpath(lnk)), "")
        if "%" in program:
            program = os.path.expandvars(program)
        if program and not program.startswith("\\\\") and not os.path.exists(program):
            continue
        found.setdefault(_norm(os.path.basename(lnk)[:-4]), (lnk, ""))
    # The Store's apps are asked for with a limit of a minute, and Windows not answering in it is no end of the scan:
    # the timeout was neither of the errors caught here, so a slow Get-AppxPackage took the whole inventory with it,
    # the entries, package managers and shortcuts already read, and whatever had asked for it (a sync reported as
    # failed; a Source added, and its app never offered). The scan goes on without them, and says so (CR1, #801).
    try:
        out = powershell("Get-AppxPackage | ? { -not $_.IsFramework -and $_.SignatureKind -ne 'System' } | Select Name, Version"
                         " | ConvertTo-Json -Compress", timeout=60)
        pkgs = json.loads(out or "[]")
        for p in pkgs if isinstance(pkgs, list) else [pkgs]:
            if not isinstance(p, dict):         # an answer that is no list of packages
                raise ValueError("not a list of packages")
            n = (p.get("Name") or "").rsplit(".", 1)[-1]
            found.setdefault(_norm(n), (f"Microsoft Store ({p.get('Name')})", p.get("Version") or ""))
    except subprocess.TimeoutExpired as e:
        log.warning("the Microsoft Store's apps aren't counted: Windows didn't list them in %g seconds", e.timeout)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.warning("the Microsoft Store's apps aren't counted: %s", e)
    return found


# ---------------------------------------------------------------- the Visual C++ run-time (R15.18)
MSVC_DLL = re.compile(r"^(vcruntime140(_\d+)?|msvcp140(_\w+)?|concrt140|vcomp140|vccorlib140)\.dll$", re.I)
# Microsoft's v14 Redistributable, the newest of the line that began with Visual Studio 2015 (14.52 on Dec 31,
# 2026): it serves every app built with a v14 toolset. The vs/17 link before it stopped at Visual Studio 2022's
# 14.4x, which stays older than an app of a later toolset needs (the owner's decision of Dec 31, 6:51 PM). The
# link is the one Microsoft's page of these downloads names as the "permalink for latest supported x64 version",
# which follows the newest v14 whatever Visual Studio it comes with; the vs/18 link, which it leads to today, is
# one Visual Studio's channel (#1107's review, question Q2-3, B).
VC_REDIST_URL = "https://aka.ms/vc14/vc_redist.x64.exe"


def pe_imports(path: str) -> list[str]:
    """The DLLs a Windows program or library imports (its import and delay-load tables), read
    from its headers; [] for anything that isn't a readable PE file."""
    import struct
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    try:
        if data[:2] != b"MZ":
            return []
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            return []
        nsect, opt_size = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
        opt = pe + 24
        magic = struct.unpack_from("<H", data, opt)[0]
        dirs = opt + (112 if magic == 0x20B else 96)
        ndirs = struct.unpack_from("<I", data, dirs - 4)[0]
        sections = []
        for i in range(nsect):
            off = opt + opt_size + 40 * i
            vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", data, off + 8)
            sections.append((vaddr, max(vsize, rsize), rptr))

        def at(rva: int) -> int:
            for vaddr, size, rptr in sections:
                if vaddr <= rva < vaddr + size:
                    return rptr + rva - vaddr
            return -1

        def name(rva: int) -> str:
            o = at(rva)
            if o < 0:
                return ""
            end = data.find(b"\0", o, o + 260)
            return data[o:end].decode("ascii", "replace") if end > o else ""

        out: list[str] = []
        if ndirs > 1:                       # imports: 20-byte descriptors, name at +12
            rva = struct.unpack_from("<I", data, dirs + 8)[0]
            o = at(rva) if rva else -1
            while o >= 0 and o + 20 <= len(data) and any(data[o:o + 20]):
                if n := name(struct.unpack_from("<I", data, o + 12)[0]):
                    out.append(n)
                o += 20
        if ndirs > 13:                      # delay-loaded imports: 32-byte descriptors, name at +4
            rva = struct.unpack_from("<I", data, dirs + 13 * 8)[0]
            o = at(rva) if rva else -1
            while o >= 0 and o + 32 <= len(data) and any(data[o:o + 32]):
                if n := name(struct.unpack_from("<I", data, o + 4)[0]):
                    out.append(n)
                o += 32
        return out
    except (struct.error, IndexError):
        return []


def pe_linker(path: str) -> tuple[int, int] | None:
    """The version of the linker that made a Windows program or library, as its header has it
    (MajorLinkerVersion, MinorLinkerVersion), or None for anything that isn't a readable PE file.
    Microsoft's linker writes its toolset's version there: 14.0 for Visual Studio 2015, 14.1x for
    2017, 14.2x for 2019, 14.3x and 14.4x for 2022, 14.5x for 2026."""
    import struct
    try:
        with open(path, "rb") as f:
            data = f.read(4096)
        if data[:2] != b"MZ":
            return None
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if pe + 28 > len(data):         # a header past the first block: read to it
            with open(path, "rb") as f:
                data = f.read(pe + 28)
        if data[pe:pe + 4] != b"PE\0\0" or struct.unpack_from("<H", data, pe + 24)[0] not in (0x10B, 0x20B):
            return None
        return data[pe + 26], data[pe + 27]
    except (OSError, struct.error, IndexError):
        return None


def needs_msvcrt(folder: str) -> bool:
    """Whether a program or library in the folder imports a Visual C++ run-time DLL the app doesn't carry
    where Windows would find it (R15.18.1): in the importing file's own folder, and for a `.dll` also in the
    folder of a program beside or above it, since a library is loaded for a program and Windows looks in that
    program's folder first. A copy anywhere in the app's tree counted: `bin\\app.exe` with the DLLs one
    folder up, or in `redist\\`, got no chip and no offer, and didn't start on a computer without the
    run-time (CR1, #364; the owner's decision of 2026-11-24)."""
    return bool(msvcrt_needed(folder))


def msvcrt_needed(folder: str) -> str:
    """The oldest Visual C++ run-time that serves the app in the folder, as "14.NN", or "" when the app
    needs none (needs_msvcrt has which files count). It is the newest toolset among the files that need
    the run-time, each read from its header (pe_linker): Microsoft's rule is that the installed run-time
    is at least as new as the toolset a program was built with, and the linker's version is that toolset's
    where Microsoft's linker made the file. A file another linker made (lld writes 14.0, MinGW's and Go's
    write a number of their own) names no toolset, and asks for no more than any run-time: "14.0".
    Nothing was read: any installed run-time counted, however old (CR1, #650)."""
    names: dict[str, set[str]] = {}             # each folder's own file names, lower case
    for dp, _, fs in os.walk(folder):
        names[dp] = {f.lower() for f in fs}
    programs = [dp for dp, fs in names.items() if any(f.endswith(".exe") for f in fs)]
    floor: tuple[int, int] | None = None
    for dp, fs in names.items():
        for f in fs:
            if not f.endswith((".exe", ".dll")):
                continue
            carried = set(names[dp])
            if f.endswith(".dll"):
                for above in programs:
                    if dp.startswith(above.rstrip("\\/") + os.sep):
                        carried |= names[above]
            if any(MSVC_DLL.match(d) and d.lower() not in carried for d in pe_imports(os.path.join(dp, f))):
                made = pe_linker(os.path.join(dp, f))
                floor = max(floor or (14, 0), made if made and made[0] == 14 else (14, 0))
    return "%d.%d" % floor if floor else ""


def fixed_file_version(block: bytes) -> str | None:
    """The file version in the fixed part of a version resource (VS_FIXEDFILEINFO, as Windows hands it), as
    "14.44.35211.0": its four 16-bit numbers, the high word of each pair first. None for a block that isn't one
    (too short for the version, or without the structure's signature: a damaged resource's), and "" for one that
    names no version, all zeros, which is read as none (the owner's decision 13, #1107): nothing says such a file is older than
    anything. The decision of `file_version`, apart from its calls into Windows, so every system's tests hold it
    (it ran only through ctypes on Windows, and no test held the signature or the zeros; #1107's review, P1-6)."""
    import struct
    if len(block) < 16:
        return None
    signature, _, high, low = struct.unpack("<IIII", block[:16])
    if signature != 0xFEEF04BD:
        return None
    if not (high or low):
        return ""
    return "%d.%d.%d.%d" % (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF)


# Windows' errors for a program or library that has no version resource: ERROR_RESOURCE_DATA_NOT_FOUND,
# ERROR_RESOURCE_TYPE_NOT_FOUND and ERROR_RESOURCE_NAME_NOT_FOUND. Every other error of a version read is a file
# Windows couldn't read (held, gone), which says nothing of a version. They are also what Windows answers of a
# file that is no program, or is one cut short (1812 of "MZ" and zeros, of an empty file and of text; 1813 of a
# library cut to its headers, to half its length or before its resources; recorded on Windows 10 22H2, Jan 1
# 2027): so whether the file is a whole program is told by the file itself (pe_damage), before Windows is asked.
NO_VERSION_RESOURCE = frozenset({1812, 1813, 1814})


def no_version_resource(error: int) -> bool:
    """Whether Windows' error for a version read says the file has no version resource, and is otherwise whole."""
    return error in NO_VERSION_RESOURCE


def pe_damage(data: bytes, size: int) -> str:
    """What is missing of a Windows program or library for it to be a whole file, "" where nothing is: `data`
    is the file's first bytes, with its headers and section table where the file has them (pe_head), and
    `size` the file's length. Whole is: the two headers of a program (MZ, PE), the section table, and every
    section's bytes within the file's length. A file cut short by a failed copy ends before one of its
    sections does; what follows the last section (a signature) is not asked for. Pure, so every system's
    tests hold it (#1107's review, P2-13)."""
    import struct
    try:                                # (the first header says where the second is, in its last four bytes)
        pe = struct.unpack_from("<I", data, 0x3C)[0] if data[:2] == b"MZ" else None
    except struct.error:
        pe = None
    if pe is None:
        return "it has no program's header (MZ)"
    if pe + 24 > len(data) or data[pe:pe + 4] != b"PE\0\0":
        return "it has no program's header (PE)"
    count, optional = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
    table = pe + 24 + optional
    if table + 40 * count > len(data):
        return "its headers end past the file's end"
    for i in range(count):
        at = table + 40 * i
        name = data[at:at + 8].rstrip(b"\0").decode("ascii", "replace") or "section %d" % (i + 1)
        raw, pointer = struct.unpack_from("<II", data, at + 16)
        if raw and pointer + raw > size:
            return f"its {name} section ends at byte {pointer + raw}, past the file's end at {size}"
    return ""


PE_HEADER_WITHIN = 1 << 20      # bytes from a file's start its PE header begins within: far past any real program's


def pe_head(path: str) -> tuple[bytes, int]:
    """(A file's first bytes, its length), for pe_damage: the bytes up to the end of its section table, where
    it is a program and has that many; its first 4096 otherwise. OSError for a file that can't be read.

    The most it reads is PE_HEADER_WITHIN and a section table (65,535 sections at most, 2.6 MB), whatever the
    file says: a first header that puts the PE header further in is no program's, and pe_damage says so of the
    first 4096 bytes ("it has no program's header (PE)"). The read was bounded by the file's length alone, so a
    file with its PE header placed just before its end was read nearly whole, twice over, at every reload: 392 MB
    of memory for a 200 MB file (#1107's review, P3-26)."""
    import struct
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        data = f.read(4096)
        try:
            pe = struct.unpack_from("<I", data, 0x3C)[0] if data[:2] == b"MZ" else None
        except struct.error:            # (shorter than a program's first header)
            pe = None
        if pe is not None and pe <= PE_HEADER_WITHIN:
            if len(data) < pe + 24 <= size:
                data = b""              # (let go of before the next is read)
                f.seek(0)
                data = f.read(pe + 24)
            if pe + 24 <= len(data):
                end = pe + 24 + struct.unpack_from("<H", data, pe + 20)[0] + 40 * struct.unpack_from("<H", data, pe + 6)[0]
                if len(data) < end <= size:
                    data = b""
                    f.seek(0)
                    data = f.read(end)
    return data, size


def file_version(path: str) -> str:
    """A Windows program's or library's own version, as "14.44.35211.0" (windows_file_version: Windows' reading
    of its version resource); "" for a whole file with no version resource, or with one that names no version.
    A file that is no whole program raises OSError (193, Windows' number for a file that is no valid program,
    with what is missing of it: pe_damage), and so does one Windows can't read the resources of for another
    reason, with Windows' error. Windows alone doesn't tell: of a file cut short it answers what it answers
    of a whole one with no version resource, so a `vcruntime140.dll` cut short by a failed copy was still a
    run-time that serves every app (#1107's review, P2-13, and P1-7 before it)."""
    cut = pe_damage(*pe_head(path))
    if cut:
        raise OSError(193, "not a whole program: " + cut, path)
    return windows_file_version(path)


def windows_file_version(path: str) -> str:
    """Windows' own reading of a program's or library's version, as "14.44.35211.0": the file version of its
    version resource's fixed part (VS_FIXEDFILEINFO), read by Windows (GetFileVersionInfoW, VerQueryValueW) and
    made into words by `fixed_file_version`. "" where Windows says the file has no version resource (which it
    also says of a file that is no whole program: file_version asks the file first), or has one that names no
    version (all zeros). A file Windows can't read the resources of for any other reason raises OSError
    with Windows' error: "" for those too made a damaged `vcruntime140.dll` a run-time that serves every app
    (#1107's review, P1-7)."""
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("version", use_last_error=True)
    api.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    api.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    api.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    api.GetFileVersionInfoW.restype = wintypes.BOOL
    api.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    api.VerQueryValueW.restype = wintypes.BOOL
    def unread() -> str:
        error = ctypes.get_last_error()
        if no_version_resource(error):
            return ""
        # (error 0 has words of its own, "The operation completed successfully.", which are no reason)
        raise OSError(error, (ctypes.FormatError(error).strip() if error else "") or "Windows couldn't read the file's version", path)
    size = api.GetFileVersionInfoSizeW(path, ctypes.byref(wintypes.DWORD()))
    if not size:
        return unread()
    held = ctypes.create_string_buffer(size)
    if not api.GetFileVersionInfoW(path, 0, size, held):
        return unread()
    fixed, length = ctypes.c_void_p(), wintypes.UINT()
    # A version resource Windows can't give the fixed part of, or whose fixed part isn't one, is a damaged file's,
    # not a file with no version: it raises, as every other read that fails does. Both gave "", which is read as a
    # run-time that serves every app, with nothing logged (#1107's review, P2-16). VerQueryValueW sets no error.
    if not api.VerQueryValueW(held, "\\", ctypes.byref(fixed), ctypes.byref(length)):
        raise OSError(0, "Windows couldn't read the version resource's fixed part", path)
    if not fixed.value or not length.value:
        return ""                       # (a version resource with no fixed part: no version to read)
    version = fixed_file_version(ctypes.string_at(fixed.value, length.value))
    if version is None:
        raise OSError(0, "the version resource's fixed part isn't one", path)
    return version


def msvcrt_installed() -> str:
    """The Visual C++ v14 run-time on this computer (x64): its version, as "14.44.35211.0", "present"
    for one of a version nothing says, or "" when there is none. The one source is the DLL Windows loads for
    an app, `vcruntime140.dll` in Windows' system folder, and its own version resource (file_version): no
    DLL is no run-time, and a DLL with no version resource still serves any app (msvcrt_state). A DLL that
    isn't a whole program (a file cut short by a failed copy, which Windows can't load either), or that Windows
    can't read the version of for another reason, is none: the install is offered, which puts a whole file
    there, and the log says why.

    The registry's run-time key (`VC\\Runtimes\\x64`) was read first, and the DLL only looked for without it: the key
    is the redistributable's own record of its last install, which a copy another product put in System32,
    or a DLL replaced or removed since, doesn't change. So the version compared was not always that of the
    file an app is given (the owner's decision in the walk thru of Dec 31, item 26)."""
    if not IS_WINDOWS:
        return ""
    import ntpath
    try:
        dll = ntpath.join(system_folder(), "vcruntime140.dll")
    except OSError:
        return ""
    if not os.path.isfile(dll):
        return ""
    return version_or_present(dll, file_version)


def boot_time() -> int:
    """When Windows started, in seconds of the clock: now, less how long Windows has been up (GetTickCount64).
    It is the same for every reading between two starts of Windows but for what the clock was set by since,
    so two readings are compared with room (started_since). A shutdown with fast startup keeps counting, as a
    sleep does: only a restart starts the count again, which is also what replaces a DLL in use. 0 where
    there is no Windows.

    The rule's limits, which are kept and stated (the owner's question Q3-3, A; R15.18.3 says them): the reading
    moves with the clock, so a change of the clock by more than BOOT_SLACK between two readings counts as a
    restart. The restart state then ends early, and the read it owes says the install "didn't replace the DLL
    Windows loads" with the offer kept, before the restart still owed (#1107's review, P3-25: the case this rule
    doesn't cover; the clock's drift over a long uptime is the same case). And a restart less than BOOT_SLACK
    after the start before it isn't seen. Each ends in an install offered again, never in one withheld for good."""
    if not IS_WINDOWS:
        return 0
    import ctypes
    ticks = ctypes.windll.kernel32.GetTickCount64
    ticks.restype = ctypes.c_ulonglong
    return int(time.time() - ticks() / 1000)


# The codes of what is said where the run-time is still older than an app needs after its offered install
# (R15.18.3; their words are wording.TABLE's): Microsoft's download is older than the app needs too, or the
# install didn't replace the DLL Windows loads.
MSVCRT_NO_NEWER, MSVCRT_NOT_REPLACED = "msvcrt-no-newer", "msvcrt-not-replaced"
BOOT_SLACK = 120        # seconds two readings of one start of Windows may differ by (the clock set in between)


def started_since(then, now) -> bool:
    """Whether Windows has started again between two readings of boot_time. A reading that isn't one (a mark
    kept without it) says nothing: not since."""
    return isinstance(then, int) and isinstance(now, int) and not isinstance(then, bool) and abs(now - then) > BOOT_SLACK


def reading_said(code: int, out: str, err: str) -> str:
    """A file's version as Windows' own tools read it, from what a PowerShell asked for it ended with (its
    VersionInfo's four numbers, printed): the numbers, or OSError with PowerShell's own words. What AppKata's own
    reading of the same file is held to, by tests/test_windows.py and scripts/windows_e2e.py, each of which runs
    the PowerShell. Its empty answer read as "no version", so a check named the wrong cause where the file has a
    version, and passed where it has none (#1107's review, P2-15)."""
    answer = out.strip()
    if code != 0 or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", answer):
        raise OSError(f"PowerShell couldn't read the file's version (exit {code}): {(err.strip() or answer or 'it said nothing')[:300]}")
    return answer


def reading_expected(said: str) -> str:
    """What msvcrt_installed answers for a run-time DLL that Windows' own tools read as `said` (reading_said):
    the version where it is one, and "present" for `0.0.0.0`, which is how those tools print a file with no
    version resource or an all-zero one (R15.18.2). The one place that maps the two: the Windows test held the
    run-time's reading to PowerShell's as it came, so a correct "present" failed against "0.0.0.0" (P2-14)."""
    return "present" if said == "0.0.0.0" else said


def version_or_present(dll: str, read) -> str:
    """msvcrt_installed's answer for a run-time DLL that is there, by what `read` (file_version) says of it: its
    version, "present" where it has none, and "" where it couldn't be read, which is logged."""
    try:
        return read(dll) or "present"
    except OSError as e:
        log.warning("the Visual C++ run-time counts as missing: Windows couldn't read the version of %s (%s)", dll, e)
        return ""


def msvcrt_state(installed: str, needed: str) -> str:
    """What the installed run-time (msvcrt_installed) is to an app that needs `needed` (msvcrt_needed, "" for
    an app whose need was recorded without a version): "" when it serves the app, "missing" when there is
    none, and "older" when it is older than the app needs, which counts as missing (R15.18.2, the owner's
    decision of 2026-11-23): the chip warns and the install is offered, since such an app fails at its start
    with a missing entry point. Only the first two numbers are compared, which is all a program's header
    says. A run-time of no known version (a DLL with no version resource) serves any app: nothing says it is older."""
    if not installed:
        return "missing"
    have, want = re.search(r"(\d+)\.(\d+)", installed), re.fullmatch(r"(\d+)\.(\d+)", needed or "")
    if not have or not want:
        return ""
    return "older" if (int(have[1]), int(have[2])) < (int(want[1]), int(want[2])) else ""


# ---------------------------------------------------------------- git's gpg (R15.15)
def git_gpg() -> str:
    """gpg.exe from Git for Windows (its usr\\bin isn't on the PATH), by its absolute path, or "".

    Only under the folder git itself names: a git that failed or printed nothing left `d` empty, and the
    file looked for was then `usr\\bin\\gpg.exe` under AppKata's current folder, which went on to verify a
    Trust's signatures (#1042's review, P1-C211). A git that doesn't end in its time names none either:
    its TimeoutExpired left here as it was, and a Trust's row showed it."""
    try:
        from .platform import git_env, git_session
        p = run_hidden(["git", "--exec-path"], timeout=10, env=git_env(), text=False, **git_session())
    except (OSError, subprocess.SubprocessError):
        return ""
    # git writes its folder in UTF-8, whatever Windows' code page is. It was read as text in that code page: a
    # folder with `é` came out as two other letters, no file was found there and the check said "gpg isn't
    # installed"; and one with a byte the code page has no character for (`Á`, `Í`, `Ï`, `Ð`, `Ý` in UTF-8) left
    # here as a UnicodeDecodeError, shown raw in the Trust's row (#1042's review, P1-262).
    said = p.stdout.decode("utf-8", "replace").strip()
    d = os.path.normpath(said) if p.returncode == 0 and said else ""
    if not os.path.isabs(d):
        return ""
    for _ in range(4):
        cand = os.path.join(d, "usr", "bin", "gpg.exe")
        if os.path.isfile(cand):
            return cand
        d = os.path.dirname(d)
    return ""
