# R15. Windows

R15.1. AppKata runs on Windows 10 22H2 (fully updated), x64 only; Windows 11 isn't supported (R1.1). This section
collects what is specific to Windows. The sections it refers to still apply.

R15.2. **Elevation.** AppKata runs without administrator rights (what a headless VM can't show of
it is [G#59](https://github.com/MojoKata/AppKata/issues/59)). It starts every installer and
uninstaller through the shell (`ShellExecuteEx`), as Explorer does, and waits for its exit code:
an installer whose manifest needs administrator rights then gets the UAC prompt, and with the
Mark of the Web (R15.11.1) SmartScreen checks it. When AppKata itself asks for administrator rights
(R15.4, R15.7, R15.8), it uses the `runas` verb; for a downloaded installer, on the script of
R15.7.5 and not on the download, for the all-users shortcut on the script of R15.5, and for
`C:\Programs` on the script of R15.4.3. Declining the prompt cancels the action.
AppKata never starts a per-machine installer through `CreateProcess`, where it would fail (error
740), or for a silent `.msi`, fail without asking.

R15.3. **Choosing a file.** Portable files come first (R4.2): a `.zip` with a program inside, a
portable `.exe`, then `.msi`, a `.exe` installer and `.msix`. When a release has both a portable
file and an installer, the install dialog asks, with the portable file **Recommended** (R4.9.1).

R15.4. **Who an app is for.** Every app installed on Windows is for **Just me** or for
**Everyone on this computer**.

R15.4.1. It is a per-app setting, like the portable options (R4.3.1.6). Its starting value is
**Install apps for** in Settings (R11.1.4; default Just me). The install dialog (R4.9.2) shows it
when the file supports both. **Install options…** can change it later: AppKata moves the
installed version to the new place, as below. Trusts don't recommend it
(R10.3.1), because it describes this computer, not the app; a review's Install for me and Install for everyone lines warn of a choice and decide where the row starts, and what this computer recorded of an installer does too and is also what an install with no dialog asks for (R15.7.2).

A move leaves one copy of the app, the new one, and which copy goes first depends on what the old one is. An installer AppKata can't ask for a scope (R15.7.2's table: "The installer decides") is never moved for a scope: what it installed for is recorded and becomes the app's setting, and its update is an update.

An installer's old copy is uninstalled first, by its own uninstaller (an `.msix` package is removed by Windows, R15.7.4), and the new copy is installed after it: an installer finds its earlier install by its own ID, whatever it is asked to install for (Inno Setup's installs over it where it is, or refuses to run beside it), so its two copies can't stand side by side. An uninstaller that fails or is declined ends the move there, with the app as it was. What refuses a new portable copy whatever becomes of the old one (something of the user's where its command link goes, R4.3.1.3; a folder for everyone that is refused as it is found, R15.4.3) is asked before the old copy is uninstalled, and ends the move the same way, in its own words. The folder for everyone is made then too, where it isn't there: its prompt, declined, ends the move with the app as it was. So is what the downloaded file itself shows: a file that is no `.msix` package, and an archive that doesn't open, holds an unsafe path or names no program, end the move with the app as it was, in the install's own words. Where the new install then fails or is declined, nothing is installed, AppKata keeps no record of the app, and the message says "<App> uninstalled: its install for everyone didn't run (install it again)" (or "for you alone"; or, of an installer AppKata can't ask, for whom nothing is known, "<App> uninstalled: its install didn't run (install it again)"). Where the new installer is still open after an hour, which AppKata never ends, nothing knows whether it will install the app: AppKata keeps no record of it, and says "<App> uninstalled: its new installer was still open after an hour (if it installs the app, uninstall that copy from Windows Settings → Apps, then install it again)"; the Audit records the old copy's uninstall. Where the new copy is installed and AppKata then can't record it (its record can't be written, what its installer did can't be read, or a package's add ran past its 30 minutes and Windows couldn't then be asked whether the package is there: asked, a package that is there is installed and recorded, and one that isn't is an install that didn't run), AppKata keeps no record of the app either, since the old copy is gone, and says "<App>: installed, not recorded: <cause> (uninstall it from Windows Settings → Apps, then install it again)"; the Audit records the old copy's uninstall and the new copy's install (R13.3). An old copy that is uninstalled already (from Windows' Settings) has no uninstaller run. One AppKata knows no uninstall command for (R15.8.2) can't be removed by it: the move goes on, the old copy stays, and the install says "Earlier copy not removed: no uninstall command is known (uninstall it from Windows Settings → Apps)".

A portable old copy is a folder of AppKata's, which a new copy does stand beside, so it goes last: a new install that fails or is declined leaves it, and AppKata's record of it, as it was. Where the new copy is installed and the old one's removal can't begin (the app is running, or the prompt for its all-users shortcut is declined), a portable new copy is taken back (R4.6), so the app is as it was; an installer's can't be, so it stays, it is the one AppKata records, and the install says "Earlier copy not removed: <cause> (delete <folder>)". Only the old copy is removed: of its folder, what it held before the new install began (an installer may install into that very folder, and its files stay), and of its shortcut and links, those the new copy doesn't have at the same path (a command link is at one path for Just me and Everyone). A folder or link of the old copy that then can't be deleted stays, and so does a Start-menu shortcut of it that can't be read; the install says the same message after either kind of new copy, naming each part that stayed, one after another ("Earlier copy not removed: <cause> (delete <folder>); <cause> (delete <link>)").

R15.4.2. What each means:

| | Just me | Everyone |
|---|---|---|
| Portable apps | `%LOCALAPPDATA%\Programs\<app>\` | `C:\Programs\<app>\` (R15.4.3); UAC when `C:\Programs` is made |
| Start-menu shortcut | The user's Start menu | The all-users Start menu; UAC at install and uninstall, and when a version's program has another file name (R15.5) |
| Installers | The per-user arguments (R15.7.2) | The per-machine arguments, elevated |
| `.msix` | Always | Not offered |
| Command links (R15.6) | The user's | Still only the installing user's; others use the Start menu |

Both folders are settings (R11.1.4).

R15.4.3. **Protecting `C:\Programs`.** By default every user may change what is created at the
root of the system drive, so another account could replace a program that others then run.
Every account of the computer may install for everyone, so `C:\Programs` is no one account's:
the owner of a folder may set its permissions, and a folder that one user owns is one no other
account can rely on. Administrators own it, and it is made with administrator rights: AppKata
asks Windows to elevate Windows PowerShell (the one of R15.7.5) with a script, so the UAC prompt
names Windows PowerShell. That is one prompt, at the first install for everyone on a computer,
before anything is placed, also for an app without a Start-menu shortcut. Later installs for
everyone, by any account, find the folder as it should be and have no prompt for it.

1. The script makes `C:\Programs` owned by Administrators, turns off inherited permissions and
   grants: Administrators and SYSTEM full control; Users read, run, and create folders (this
   folder only); CREATOR OWNER full control of subfolders. Folders above it that aren't there are
   made too, for Administrators and SYSTEM to change and Users to read and run.
2. AppKata makes each app folder itself, without administrator rights. It grants the installing
   user, Administrators and SYSTEM full control, and Users read and run.
3. Before installing or updating an app for everyone, AppKata checks both folders and every
   folder above them, and a folder it refuses stops the install with an error naming the folder,
   and installs nothing:
   - Both folders are on a disk that Windows reports as fixed in this computer, named by its
     drive's letter (`C:\Programs`). `C:\Programs` is a setting, and the script of item 1 runs as
     the account that answers the UAC prompt, which can be another one: it would open the folder
     wherever the setting says it is, and sign in to a server the setting names. So a folder on
     a server (`\\server\share\Programs`, or a network drive by its letter), on a removable
     drive, a CD or a RAM disk, or whose path starts with `\\` in any other form
     (`\\?\C:\Programs`), is refused before anything else is asked of it: before it is checked
     or made, and before a script with administrator rights is told its path. The scripts that
     run with administrator rights (item 1's, and the shortcut's of R15.5) ask the same
     themselves of every path they are told, before they do anything with one.
   - Neither folder may be a junction or another kind of link, or have a path that leads through
     one. Whoever made a link can point it at another folder, and Windows reads and sets the
     owner and the permissions of the folder it leads to, never the link's own. So this is
     asked before either is read or set, and such a folder is refused. The script of item 1
     runs after the UAC prompt, so it asks again itself, as it goes: from the drive's root down
     it opens each folder above `C:\Programs` by that folder's own name, inside the folder
     before it, which it keeps open, and it follows no link: a folder above that is one stops
     it. A folder that isn't there it makes inside the folder it holds open, as a new folder or
     not at all: one that is at the name by then, a link too, stops it, and nothing is made
     through it.
   - `C:\Programs` is a setting, so it can be anywhere. Every folder above it, up to the root of
     its drive, is checked at each install for everyone: one that belongs to another account, or
     that another account may rename, delete, delete from, or set the permissions of, is refused,
     because that account could put a folder of its own in its place. The error names that
     folder and `C:\Programs`. Such a folder may inherit its permissions, and other accounts may
     make things in it: the root of the system drive as Windows sets it up passes. A folder
     above that isn't there yet is made by the script of item 1.
   - `C:\Programs` is made only where the user could make a folder too, without administrator
     rights. Item 1 lets every account make folders in it, and it is a setting: made inside a
     folder that only administrators can make things in (one under `C:\Program Files`, say), it
     would open that folder to every account, by the user's own UAC prompt. So when
     `C:\Programs` isn't there, the nearest folder above it that is there has to let the user
     make a folder in it, as the root of the system drive does as Windows sets it up. Windows
     itself is asked, before the UAC prompt: AppKata opens that folder for the right to make a
     folder in it ("create folders") and nothing else, in its own session, so every rule
     Windows applies counts. A denial of it counts where it names the user or a group of the
     user's, and not where it names another account. And the folder has to give the user that
     right without administrator rights: AppKata reads its permissions too, and counts for the
     user none of the groups that give something only with administrator rights (SYSTEM and
     TrustedInstaller, which are never a user's, and those Windows itself keeps out of an
     administrator's session until a UAC prompt is answered: Administrators, the operators'
     groups and a domain's administrators' groups). So
     an AppKata that runs with administrator rights, or on a computer with UAC turned off,
     makes no `C:\Programs` in a folder that only administrators can make things in. Both have
     to say yes. A folder that fails either is refused, with no UAC prompt: the error names
     that folder and `C:\Programs`, says that the folder "doesn't let you make folders in it",
     and says to choose another folder for everyone's apps in Settings (R11.1.4). No folder is
     named in this rule: Windows' own folders and an installer's are refused by what they
     grant. The script of item 1 runs with administrator rights, so Windows would let it:
     before the first folder it makes, it reads the permissions of the folder it holds open
     instead, in their order, for a grant of "create folders" to the user or to a group of the
     user's, with no denial of it to them before it. A grant or a denial to the folder's owner
     as such (OWNER RIGHTS) is read as one that names whoever owns the folder, so one whose
     owner is Administrators gives the user nothing by it. AppKata reads them the same way
     before the prompt, so the script refuses only a folder that changed while the UAC prompt
     waited: one that did stops it, and nothing is made. A `C:\Programs` that is there is not
     asked this, because nothing is made.
   - A first install makes the app's folder itself. An app folder that is already there, with
     no app AppKata installed in it, is refused and never adopted. When another account owns
     it, the error says so: that account may have installed an app of the same name for
     everyone. Otherwise the error says to remove the folder. A folder that an uninstall left
     behind, because something in it couldn't be removed, is refused the same way, and the
     error says that removing it then needs administrator rights. A first install that fails
     or is cancelled removes the app folder it made.
   - Then both folders' owner and permissions are checked. A folder owned by another account
     is refused. The script of item 1 only makes `C:\Programs`: it changes no folder that is
     already there, and with anything at that name it makes nothing. So a `C:\Programs` that is
     there and isn't as item 1 makes it (the user's own, or Administrators' with permissions
     that were loosened) is refused too, with no UAC prompt, and never set right. So is a file
     at that name, where the script could only fail after its prompt. `C:\Programs`
     is a setting: a script that set right whatever folder the setting names would give every
     account "create folders" in an Administrators' folder of the setting's choosing, by the
     user's own UAC prompt. The error says to remove the folder, or to choose another folder
     for everyone's apps in Settings (R11.1.4). An app folder is given its permissions once,
     when it is made: one whose permissions were loosened is refused, whoever owns it, because
     setting it right would keep whatever another account put in it meanwhile. The error says
     to uninstall the app and install it again, which removes the folder and makes a new one.

R15.4.4. Another user's AppKata sees an app installed for everyone as **Installed outside
AppKata** (R4.5), through its all-users Start-menu shortcut.

R15.5. **Shortcuts and the stable name** (R4.3.1.1, R4.3.1.2).

- `current` is a directory junction to the current version's folder; junctions need no extra
  rights. A portable `.exe` is placed in its own version folder, so every other portable app on
  Windows has a `current` (one that updates itself has none, below).
- The Start-menu shortcut is a `.lnk` directly in the Start menu's `Programs` folder (Windows
  11 shows only one level of folders), named after the app. It points at the program inside
  `current` (the all-users one through `run`, below), with the program's own icon and its
  folder as the working directory. It is made at install. The all-users shortcut doesn't
  change on updates (below). The user's own is written again, which takes no rights, when an
  update changes the program's path: an archive whose own folder is named after its version,
  or the stable name turned off. It sets no AppUserModelID: one the app doesn't use itself
  would break pinning and grouping on the taskbar.
- A shortcut is an app's own when it starts a program in that app's folder. When a shortcut of
  the app's name is already there and isn't the app's own (another app of the same name has it,
  or the user made it), this app's is named `<Name> (<app>)`, with its folder's name (R4.3.1):
  `Notes (notes-2)`, which in the all-users Start menu is `Notes _notes-2_`, by the rule below.
  It keeps that name, also once the other shortcut is gone. AppKata replaces and removes only
  an app's own shortcut: uninstalling one of two apps of a name leaves the other's, and a
  shortcut that was put in the place of the app's is left where it is.
- An app that updates itself (R4.10.2) has an `app` folder and no `current`; its shortcut
  points into that folder (for Everyone through `run`, below).
- For Everyone (R15.4.2) the shortcut is in the all-users Start menu, which only administrators
  can change. AppKata asks Windows to elevate Windows PowerShell (the one of R15.7.5) with a
  script that adds the shortcut at install and deletes it at uninstall, so the UAC prompt names
  Windows PowerShell. The all-users shortcut starts the program through `run`, a second
  junction in the app's folder, which leads to the folder the program is in
  (`C:\Programs\<app>\run\<Program>.exe`), whatever the stable name option says. At an update,
  and when a kept version is made current again, AppKata points `run` at that version's
  program, which takes no rights, so the shortcut stays as it was made and no update asks for
  administrator rights for it (R15.4.2): not when the archive's own folder is named after its
  version, not with the stable name off, and not for an app that updates itself. Only a
  version whose program has another file name has the shortcut made again, with a prompt.
  An app its project renames keeps the all-users shortcut it has, under the name it was installed by, while that shortcut is the app's own: its update makes none under the new name and deletes none, so it asks for nothing. The shortcut takes the new name when the app is installed again. (In the user's own Start menu the shortcut follows the name at the update.)
  The script makes the shortcut itself, from the program's path and the
  description: it is handed no file from a folder the user's other programs can change. The
  app's name is never part of a command line, and the shortcut's file name keeps the name's
  letters, digits and spaces, `.`, `-` and `_`, with `_` for each other character ("Notepad++"
  is "Notepad__" there). The script is told that file name and no folder to make or delete it
  in: it asks Windows itself where the all-users Start menu is, as AppKata does, and refuses a
  name with a path in it. So it makes or deletes a shortcut in that folder and nowhere else,
  whatever an install's record says, and AppKata asks it to delete only a shortcut that is
  directly in that folder under a name AppKata gives one. Neither reads anything of it from the
  environment, which is whatever started AppKata, or the user's own settings, said
  (`ProgramData`, `SystemDrive`): each reads the computer's own registration of that folder,
  which only administrators can change, and fills in the names in it from the registry and from
  where Windows' own system folder is. A shortcut that is already at the
  name is another program's unless it is the app's own, and the script asks that itself before
  it replaces or deletes one: it is told the app's folder, and leaves a shortcut that starts no
  program in it. It leaves it too when that folder isn't in a folder for everyone's apps, by
  what the script reads of the folder: Administrators or Windows own it, it has permissions of
  its own, and Users may make folders in it (R15.4.3, item 1). So no other program's shortcut
  is replaced or deleted with administrator rights, whatever the record names as the app's
  shortcut or its folder. Nor is another account's app's: the script also leaves a shortcut when the app's folder isn't the asking account's own, which is one that gives that account full control by an entry of its own, as AppKata sets on an app's folder when it makes it, and that the account or Administrators owns. So an app another account installed for everyone is never taken for this account's, whichever of them ran AppKata with administrator rights. The account is read from AppKata's own token; where Windows doesn't say it, AppKata asks for no administrator rights and the shortcut stays, with the app installed as it was. The program's path and the app's folder are each held to a disk
  fixed in this computer by the script too (R15.4.3, item 3): it makes no shortcut to a program
  anywhere else, and leaves one whose app's folder is anywhere else. Declining the prompt at
  install cancels the install, and what it had placed is removed. Declining a prompt at an
  update cancels the update, and the app keeps the shortcut its record names: AppKata then
  asks for administrator rights only to delete a shortcut the cancelled update had made. At
  uninstall the shortcut is deleted before anything else, so declining that prompt, or a
  shortcut Windows wouldn't delete, leaves the app installed as it was.

R15.6. **Command links** (R4.3.1.3) are `<app>.cmd` files: a first line `@rem made by AppKata`, then
`@"<install folder>\<app>\current\<Program>.exe" %*`. It starts the program the app's own
Start-menu shortcut starts (R15.5): for an app that updates itself (R4.10.2), which has an `app`
folder and no `current`, the second line is `@"<install folder>\<app>\app\<Program>.exe" %*`.
The default command links folder is `%LOCALAPPDATA%\AppKata\bin`.

- When AppKata writes the first one, it adds the folder to the user's PATH (`HKCU\Environment`,
  then a `WM_SETTINGCHANGE` broadcast; terminals opened afterward see it), and records that it
  did. When it removes the last one, it removes the folder from the PATH only if AppKata had added
  it: a folder that was on the PATH before AppKata used it stays there. The default folder is
  AppKata's own and always comes off.
- The file is written in the code page `cmd.exe` reads it in (the computer's OEM code page, such as
  850 or 437), with each `%` in the path doubled, so a program under a folder named `Jörg` or
  `100% Juice` is started. A path with a letter that code page has none for is written by Windows'
  short names (`C:\Users\6A3F~1\…`). Where Windows has none for it (a volume that keeps no short
  names), the app is installed without a command link and the install says why (R4.3.1.3): "No
  command was added: the Command Prompt's code page (850) can't write …, and Windows has no short
  name for it." A Command Prompt switched to another code page (`chcp`) reads a letter outside
  ASCII in a command link as another.
- As on Linux (R4.3.1.3), no command link is made for a name that is already a command on this computer (a file with one of `PATHEXT`'s endings, such as `git.exe`, in a folder of the PATH or in Windows' system folder; the PATH is the computer's and the user's as Windows keeps them, which a terminal opened afterward gets, and not the one AppKata itself was started with; the link's own file is no such command, by whatever path a folder of the PATH reaches it), or that is kept for the system's own commands whether or not they are installed: R4.3.1.3's list, and on Windows also the Command Prompt's built-in commands (`dir`, `copy`, `start`), the shells and tools of Windows (`cmd`, `powershell`, `winget`, `reg`), its OpenSSH tools, its Linux subsystem's commands and its terminal (`ssh`, `scp`, `sftp`, `ssh-keygen`, `ssh-agent`, `ssh-add`, `ssh-keyscan`, `wsl`, `wslconfig`, `wslg`, `bash`, `wt`) and the device names (`con`, `nul`). The app is installed with its shortcut and no command, and the install says why; the option stays on, so the link is written at a later update or start of AppKata once the name is free, and a link whose name has since become a command is removed then.
- AppKata never replaces a `.cmd` it didn't write (one without that first line), and never removes
  one: a file the user put in a command link's place stays when the app is updated or uninstalled,
  and is no command link when the last one is counted.
- A `.cmd` has two known limits next to a small launcher `.exe`: Ctrl+C in a console app asks
  "Terminate batch job (Y/N)?", and `cmd.exe` can expand a `%` in the arguments. Neither matters
  much for the desktop apps AppKata mostly installs, and a `.cmd` needs no program of AppKata's own.

R15.7. **Installers** (R4.3.3).

R15.7.1. What an `.exe` is comes first from the project's manifest, for the one file its `[install]` is said of (R2.7.1): its `"portable"` is that, and its `"installer"` leaves which installer it is to probing. Otherwise the installer type comes from probing (R4.2.1): markers in the file's first megabyte, in
ASCII or UTF-16 (Inno Setup 6.3 and later keep only `InnoSetupLdrWindow` and a jrsoftware.org
link), and the release's other files: `latest.yml` marks electron-builder's NSIS, and a
`RELEASES` file or `-full.nupkg` packages mark Squirrel. An app installed by Squirrel is marked
as updating itself (R4.10) unless the user unticks it.

R15.7.2. **Arguments for each scope** (R15.4). Where the installer can't choose, the dialog's
**Install for** row says what it does ("Everyone: this installer installs for everyone") instead of
offering a choice. Where the installer decides for itself (the table's "The installer decides") the row says "This installer decides who it's for", and the note under it says what is known: "Installed for everyone by its installer" or "Installed for you alone by its installer" where the app is installed by such an installer, whose scope is recorded (R15.4.1), else "The installer decides who can use it; it may ask for administrator rights", and never that no administrator rights are needed. While it isn't known what the chosen file is (an `.exe` not answered for, or no card chosen: R4.9.2) there is no row. An installer of a kind that can be asked may still decide for itself: it installs for everyone when asked for Just me (an Inno Setup whose script allows no other scope, as WinMerge's, asks Windows for administrator rights itself), or for one account when asked for Everyone. AppKata can't read that from the file, so under Just me the dialog says "Only you can use it. No administrator rights are needed. An installer that installs only for everyone still asks for them." When that happens (the installer made or changed an entry of the other scope than the one it was asked for) the install says "<App> installed for everyone: its installer installs for no single account", or "<App> installed for you only: its installer doesn't install for everyone", and the app is recorded as for the scope it was installed for. AppKata keeps two facts of such an installer with the app's options, also once the app has been uninstalled: **Install for me** and **Install for everyone**, each yes, no or not recorded. An install that made or changed the app's entry sets them: asked for Just me and installed for one account, Install for me is yes; asked for Just me and installed for everyone, Install for me is no and Install for everyone is yes; asked for Everyone and installed for everyone, Install for everyone is yes; asked for Everyone and installed for one account, Install for everyone is no and Install for me is yes. The latest install's facts stand over those recorded before. Both choices stay in the row, and one whose fact is no has a warning icon whose tooltip says why: "This installer installed for everyone when asked for just you", or "This installer installed for just you when asked for everyone". The row starts on the choice that has no warning (with none, or with one on both that no fact of this computer decided, where Settings has it; with one on both and one of them this computer's own, on the other choice), unless the user chose one for the app or the app is installed, and an install that shows no dialog asks the installer for the choice this computer's own facts leave; so an installer that installs only for everyone is started with administrator rights by AppKata itself (R15.7.5). A choice with a warning can still be picked: the installer is then asked for it, and what it does is recorded. The facts travel in the user's review: saving one writes `- Install for me (windows)` and `- Install for everyone (windows)`, each `yes` or `no`, for the facts recorded here, into its Settings (R10.3.1). A fact this computer hasn't recorded is taken from the review whose recommendations apply to the app (R4.3.1.6), as it has the line for the version being installed: a choice whose fact is no there has the warning, "<Trust> says this installer doesn't install only for you" or "<Trust> says this installer doesn't install for everyone" ("Your review says" for the user's own, which is told by being the user's, whatever a Trust is named), and the row starts on the other. A review's line never moves an install that shows no dialog: the dialog opens instead (R4.9.1), so the warning and the Trust's name are seen before Windows' prompt for administrator rights. And this computer's facts stand over a review's: a fact recorded here, yes or no, is the one that counts. The arguments:

| Installer | Silent | Just me | Everyone |
|---|---|---|---|
| MSI | `msiexec /i … /qn /norestart` | `ALLUSERS=2 MSIINSTALLPERUSER=1` | `ALLUSERS=1`, elevated |
| Inno Setup | `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` | `/CURRENTUSER` | `/ALLUSERS`, elevated |
| NSIS by electron-builder | `/S` | `/currentuser` | `/allusers`, elevated |
| Other NSIS, WiX Burn, InstallShield | `/S`, `/quiet /norestart`, `/s` | The installer decides | The installer decides |
| Squirrel | `--silent` | Always | Not offered |
| `.msix` | `Add-AppxPackage` | Always | Not offered |

A project's manifest may give its installer's own silent arguments (R2.7.1), for the one file its `[install]` is said of. They stand in place of the Silent column's, and make a silent run of an installer AppKata doesn't recognize, which otherwise runs with its own windows and decides its scope itself. The scope's argument (the Just me or Everyone column) follows them, and an NSIS installer's `/D=` comes last, after it. An `.msi` takes none of them. An installer AppKata starts with administrator rights (the "elevated" cells) takes them only where each is a bare switch; otherwise it runs with this table's own.

An Inno Setup installer accepts `/CURRENTUSER` only when it was built to allow it. AppKata
learns the real scope from where the app's Uninstall entry appears (R15.8.1) and records that. An
installer that turns out to need administrator rights is started again, elevated (R15.2).

R15.7.3. **Exit codes.**

| Code | Meaning | AppKata |
|---|---|---|
| 0 | Done | Installed |
| 3010, 1641 | Done; Windows must restart | Installed; a toast says "Restart Windows to finish installing <App>" |
| 1602, 1223 | Cancelled (1223: the UAC prompt was declined) | Cancelled; nothing recorded |
| 1618 | Another installation is running | "Another installation is running. Try again when it's finished." |
| Other | Failed | The error, with the installer's output in the App log |

R15.7.4. **`.msix`** installs with `Add-AppxPackage` for the current user, with no UAC prompt. A
package whose signer Windows doesn't trust can't be installed, and AppKata says so. The
package's full name is recorded for uninstalling.

R15.7.5. **An installer AppKata elevates** (the "elevated" cells of R15.7.2, and the Visual C++
run-time, R15.18.3) is never started from the downloads folder, which the user's other programs
can change (R4.4). AppKata asks Windows to elevate Windows PowerShell with a script, so the UAC
prompt names Windows PowerShell and not the installer. That PowerShell is the one in the system
folder Windows itself names, never in a folder the environment names. The script:

1. Makes a new folder in Windows' own `Temp` folder (the one beside that system folder, and
   none the environment names) that only Administrators and SYSTEM can change, and copies the
   download there. It opens nothing by the download's path, as R16.8.5
   does on Linux: AppKata, which runs as the user, opens the download and checks it, and the
   script takes over that open file from AppKata. So no link is followed with administrator
   rights, at the download's own name or in a folder above it. It takes the download only when
   it is a file on a disk of the length AppKata checked, and copies no more than that length.
2. Compares the copy's SHA-256 with the one AppKata took of the download. When they differ, or
   what it was handed was no such file, it starts nothing, and the install fails with R4.4's
   message. A download that can't be opened as a file (it is gone, a folder is at its path, or
   Windows refuses to open it), or that the script can't take over from AppKata, isn't known to
   have changed: nothing is started, and the install fails with "Windows couldn't make the
   administrators' copy of the installer or start it; nothing was installed".
3. Starts the copy through the shell (R15.2), an `.msi` with Windows' own `msiexec`, waits, and
   hands back its exit code (R15.7.3). An `.msi` writes its log in that folder, never at a path
   the user's other programs can change. Afterward the script copies the log into a file beside
   the download that AppKata made for it, as the user and only as a new file, and holds open:
   the script opens nothing by that path either. Where something is at the log's name already,
   a link among them, there is no log, and the error of R15.7.3 comes without the installer's
   output. Then it removes the folder.

An installer that AppKata starts without administrator rights and that asks Windows for them
itself (R15.2; "The installer decides" in R15.7.2) is started from the downloads folder: the UAC
prompt is then Windows' own for that file, and names its publisher. AppKata can't tell which
installer will ask, so every installer it starts without administrator rights is started with
its download held open: AppKata opens the file shared for reading alone, reads it once more for
its SHA-256, and keeps it open until the installer exits. While it is held, Windows lets no
other program write to the file, delete it, rename it or replace it, or rename or delete a folder
above it: not while Windows' prompt waits, and not while the installer runs. A download that
changed after AppKata's check is not started, and the install fails with R4.4's message. One
that can't be opened so (it is gone, a folder is at its path, or another program has it open to
write to it or to delete it) is not started either, and the install fails with "couldn't run the
installer" and Windows' reason.

R15.8. **Uninstalling installer apps** (R4.9.6).

R15.8.1. AppKata reads the Uninstall registry keys (HKCU, and HKLM in its 64-bit and 32-bit
views) before and after running an installer. The entry that is new or changed is recorded with
the install (R4.1): its key, `DisplayName`, `DisplayVersion`, `QuietUninstallString`,
`UninstallString`, and for MSI the product code. Its hive gives the real scope (R15.4). An
installer that puts back the version already there changes no entry: the entry the app's record
has is then kept while it is still there. With none, the one that was there is recorded, when it
is the only one with the app's name, whole or without the version or architecture it ends in.
A name under three letters is none, as for outside installs (R4.5). A hidden entry
(`SystemComponent`) is never taken by its name. If no entry is found, the install still
succeeds, with a note that AppKata can't uninstall it.

R15.8.2. Uninstalling runs `QuietUninstallString`, else `UninstallString` with the silent
argument for its installer type, else `msiexec /x {product code} /qn`. It is elevated when the
entry is under HKLM. The uninstall succeeds when the entry is gone; AppKata waits up to a
minute for that, since NSIS uninstallers finish from a copy of themselves. `.msix` packages are removed
with `Remove-AppxPackage`.

R15.8.3. After each update AppKata reads `DisplayVersion` again. If it doesn't match the release,
the App Detail panel says "Windows reports version <X>".

R15.9. **Files in use.** Windows can't replace or delete a running program's files. Before the
Installing phase of a portable app's update, switching to or removing a kept version, or
uninstalling a portable app, AppKata checks for processes running from the app's folder. If there
are any, it shows "Close <App> to continue" with **Try again** and **Cancel**. AppKata never
stops the app itself. Installers handle this themselves.

R15.10. **AppKata's own setup** (R1.6; its signing certificate is [G#60](https://github.com/MojoKata/AppKata/issues/60)) is built with Inno Setup, `PrivilegesRequired=lowest`, with
overrides allowed:

- Just me by default, into `%LOCALAPPDATA%\Programs\AppKata`; or Everyone, into `Program Files`.
- It refuses a Windows older than Windows 10 22H2 (`MinVersion=10.0.19045`, R1.1). It doesn't
  check the updates installed.
- It refuses Windows on arm64 (`ArchitecturesAllowed=x64os`, R1.1), Windows 11's included, which
  could run the x64 AppKata by emulation.
- It adds the Start-menu shortcut (with AppKata's AppUserModelID, R15.14) and the `appkata://`
  handler.
- Its uninstaller removes AppKata, offers to remove `%LOCALAPPDATA%\AppKata`, and leaves the
  apps AppKata installed in place, saying so. Qt's caches (compiled QML, the graphics pipeline) are
  kept in the data folder, under `qt-cache`, also when `--data-dir` names another folder, and the
  uninstaller removes them from `%LOCALAPPDATA%\AppKata` whatever is answered. A
  `%LOCALAPPDATA%\AppKata` that is empty once they are gone is removed with them, and nothing is
  then asked about the data. `%LOCALAPPDATA%` is here the folder of the account the uninstaller
  runs as: where an Everyone install is uninstalled through another account's administrator
  rights, it is that account's data and caches that are offered and removed, and those of the
  account that used AppKata stay. The start-at-login entry (R15.14) it removes is that account's
  too: the entry of any other account that turned it on stays, and AppKata clears it there
  (R15.14).
- It deletes or replaces no file of an installed AppKata while that AppKata is open, in any
  account. It closes the one in its own session (Restart Manager). Then `appkata.exe` is the first
  file it replaces, which Windows refuses while an AppKata of that folder runs, and the older
  version's files it no longer has are deleted only after that: where an AppKata is still open, a
  silent setup ends with the installed version as it was (exit code 5), and one run by hand says
  the file is in use and offers to try again (R2.11.5). Where Windows can't list the running programs (its WMI service stopped or broken), the setup can't tell whether an AppKata is open in another account, and goes on: one that is open stops it at `appkata.exe` as above, with nothing changed, and the older version's files are deleted once that file is replaced, as where the programs were listed. A setup that stopped there looks for the cause among the running programs it may open (this account's, and every account's where it has administrator rights), without WMI: where an AppKata of that folder runs in another session, AppKata's own update says that it is open in another account, and not that the setup failed (R2.11.5).
- Updates: R2.11.5.

R15.11. **Authenticode** (R4.4). AppKata checks `.exe`, `.msi` and `.msix` downloads with
Windows' own check (`Get-AuthenticodeSignature`, which uses `WinVerifyTrust`).

- A valid signature makes the chip **Verified · <signer>**.
- A signature that doesn't match the file (it changed after signing) blocks the install, like a
  failed checksum.
- An unsigned file, or one signed with a certificate Windows doesn't trust (a self-signed one,
  common for small FOSS projects), is judged by its checksum alone.

R15.11.1. **Mark of the Web.** **Mark downloads as from the internet** is a per-app setting, off by
default, in **Install options…** (R4.9.5) on Windows. Trusts don't recommend it (R10.3.1).

- When it's on, AppKata gives each download the mark a browser would (a `Zone.Identifier` stream
  with `ZoneId=3` and the download's URL). It copies the mark to every file it unpacks from an
  archive, as Explorer does. It starts installers, and opens the app, with `ShellExecuteEx`, so
  that SmartScreen checks them. If the user chooses not to run a file at SmartScreen's warning,
  the install is cancelled.
- When it's off, downloads carry no mark, and AppKata's own checks (R4.4, R15.11) are the only
  ones.
- Changing it applies from the next install or update, and is recorded in the Audit (R13.3).

R15.12. **Foreign installs** (R4.5) on Windows are found in:

- The Uninstall registry (HKCU, and HKLM 64-bit and 32-bit), which also covers winget installs.
  An entry's name is known whole, and without the version or architecture it ends in
  ("Git version 2.47.1" is Git), its case and punctuation ignored.
- Store and `.msix` apps (`Get-AppxPackage`). When Windows doesn't list them within a minute, or
  can't be asked, the scan goes on without them and says so in the App log.
- Scoop (`~\scoop\apps`) and Chocolatey (`%ProgramData%\chocolatey\lib`).
- Start-menu shortcuts, the user's and all users'. A shortcut whose program is no longer on the
  disk isn't counted.

Entries AppKata recorded itself (R15.8.1) aren't foreign.

R15.13. **The window** (R5.3). The header bar also has **Minimize** and **Maximize** (**Restore**
when maximized) before the close button, in Windows' usual order and shapes. The window behaves
like any other Windows window:

- Dragging it to a screen edge snaps it (Aero Snap). Hovering over Maximize shows Windows 11's
  Snap Layouts, because the button answers `WM_NCHITTEST` as `HTMAXBUTTON`.
- Its edges resize it, and it keeps its size when moved between monitors with different scaling.
- Double-clicking the header bar maximizes or restores it, and Alt+Space opens the system menu.

Closing still leaves AppKata in the tray (R1.7.1). On Windows, as on every system, AppKata draws its window with the graphics card's backend, Qt Quick's default (Direct3D 11 on Windows), unless `QT_QUICK_BACKEND`, or Qt's older name for it, `QMLSCENE_DEVICE`, is set in the environment, which chooses another. An app AppKata starts is given no backend the user didn't set. How text is drawn with the graphics card's backend is R5.2.2's.

R15.14. **Registering with Windows.** What AppKata itself writes of this is under HKCU and needs no UAC prompt; an Everyone setup registers the link handler under HKLM.

- **Start in the tray at login** (R1.7.4): an `AppKata` value under
  `Software\Microsoft\Windows\CurrentVersion\Run` that runs `"…\appkata.exe" --tray`. Settings
  shows the entry's real state, because Task Manager can also turn it off: it leaves the `Run`
  value and writes its own switch (`Explorer\StartupApproved\Run`), which AppKata reads too. An
  entry turned off there shows as off, and turning it on in Settings turns it on again. An entry
  whose program is no longer there (an AppKata uninstalled from another account, R15.10) is
  removed when an AppKata next starts in that account.
- **Open appkata:// links** (R11.3): `Software\Classes\appkata`, with `URL Protocol` and
  `shell\open\command` set to `"…\appkata.exe" -- "%1"`. The setup registers it (R15.10), under
  HKCU for Just me and under HKLM for Everyone; the setting does it for other builds, under HKCU. Settings reads both. A handler registered for all users alone shows as on, with "On for all users: turning it off needs administrator rights." in the row's hint, and the switch can't be changed. Where the user has a handler of their own as well, Windows runs that one and the setting removes that one, after which the row shows all users'. AppKata takes exactly one argument after `--`, the link, and
  starts nothing when there is any other: Windows writes a link into the command as the program
  it was clicked in hands it over, and a `"` in one would end the link and add options of its
  own. With a link, Qt is given nothing from the command line.
- **Notifications** (R9.3): AppKata sets its AppUserModelID, `AppKata.AppKata`, at startup, the
  same as on its Start-menu shortcut, so its toasts are shown as AppKata's. Clicking an update
  toast, including one in the Action Center, opens the Apps perspective.

R15.15. **git and gpg** (R1.4). When git is missing, AppKata suggests `winget install Git.Git`.
AppKata looks for `gpg` on the PATH, then in Git for Windows' `usr\bin` (found from
`git --exec-path`). On every system the gpg that verifies a signature is one in a folder the
user's PATH names by an absolute path, or Git for Windows' own under the folder git names: never
one in the folder AppKata was started in, unless the PATH names that folder so.

R15.16. **Files and processes.**

- App folder and file names avoid the names Windows reserves (`CON`, `PRN`, `AUX`, `NUL`,
  `CONIN$`, `CONOUT$`, `COM1`–`COM9`, `LPT1`–`LPT9`, and `COM` and `LPT` with `¹`, `²` or `³`;
  each with any extension, and with spaces before it), and trailing dots and spaces, by adding `_`.
- Names are compared without case, so two apps can't get the same folder.
- Paths longer than 260 characters use the `\\?\` prefix, so deep archives and Trust clones work
  without Windows' long-path setting.
- An app AppKata opens is started detached (`DETACHED_PROCESS`), so it keeps running when
  AppKata quits. It is given the user's environment (R1.3), also when Windows' shell starts it (a
  download Windows marked, a setup, an uninstaller): the shell gives a program the environment of
  the process that asks, which for the moment of that start is the user's. Starts made at the
  same moment share that change and none waits for another's prompt from Windows; AppKata's own
  libraries are loaded before the first one, so none is looked for in the user's `PATH` meanwhile.
  For that moment, and for every start of a program (the shell's or not), nor is AppKata's own
  folder the first place Windows looks for a started program's libraries, which is Windows' own
  order, as from Explorer.

R15.17. **TLS certificates** are checked by Windows itself (`truststore`). Python's own check sees
only the root certificates already in Windows' store, while Windows fetches missing roots when
it needs them, so downloads from some hosts (GitHub's file host among them) would fail.

R15.18. **The Visual C++ run-time.** Some apps need Microsoft's Visual C++ run-time
(`vcruntime140.dll`, `vcruntime140_1.dll`, `msvcp140.dll`). Mostly these are portable `.zip`
files, such as Rust and C++ command-line tools; installers usually bring the run-time
themselves. One package covers every app built with Visual Studio 2015 or later (its v14 toolsets): the
**Microsoft Visual C++ v14 Redistributable**, x64. Any copy at least as new as the app's
works, so the latest serves all of them. The older run-times (2005–2013) aren't handled.

R15.18.1. **Detecting it.** After unpacking a portable app, AppKata reads the import table of each
`.exe` and `.dll` in it. When one imports a run-time DLL that the app doesn't carry where Windows
would find it, the app needs the run-time, and AppKata records that with the install. Windows
finds a copy in the importing file's own folder, and for a `.dll` also in the folder of a program
beside or above it; a copy elsewhere in the app's folders (one level up, in a `redist` folder)
doesn't count. Trusts don't declare it in
AppKata.md: the app's own files decide.

R15.18.2. **Showing it.** An app that needs it has an **MSVCRT** chip (tooltip "Microsoft Visual
C++ Run-time") on its Apps row and in the App Detail panel. The chip is in the warning color
when the run-time is missing from this computer, and clicking it then offers to install it
(R15.18.3). The installed run-time is the DLL Windows loads for an app, `vcruntime140.dll` in
`System32`, and its version is that file's own (its version resource's file version): AppKata reads
no other record of it, and without that DLL the run-time is missing. A run-time older than the app needs counts as missing: the chip warns, its tooltip says "Microsoft Visual C++ Run-time: older than this app needs", and the install is offered. What an app needs is the newest toolset among its files that need the run-time, read with the install from each file's header (the linker's version, 14.0 to 14.5x for Visual Studio 2015 to 2026, where Microsoft's linker made the file; a file of another linker asks for no more than 14.0), and it is compared with the first two numbers of the DLL's version. A DLL with no version resource, or one whose version is all zeros, has no version AppKata reads, and serves any app. A DLL that isn't a whole program (it has no program's headers, or one of its sections ends past the file's end, as after a copy cut short), or whose version Windows can't read for another reason, counts as missing, and the log says why; Windows itself reports a file cut short as one with no version resource, so AppKata reads the file's headers for it.

R15.18.3. **Installing it.** When an app that needs the run-time is installed and the run-time is
missing, or older than the app needs (R15.18.2), AppKata offers **Install the Visual C++ run-time**. It downloads Microsoft's
`vc_redist.x64.exe` (`https://aka.ms/vc14/vc_redist.x64.exe`, Microsoft's link for the latest supported v14 Redistributable, which serves every app of a v14 toolset), checks its Authenticode
signature (R15.11; the signer must be Microsoft Corporation), and runs it with
`/install /quiet /norestart`, elevated as R15.7.5 says, from a copy held to the file whose
signature was read; exit code 1638 (a newer copy is already installed) counts
as done. Installing it is recorded in the Audit (R13.3). The run-time installs only for everyone, so this one step
asks for administrator rights even for an app that is Just me (R15.4). The dialog says why. Exit
codes are read as for other installers (R15.7.3). This normally happens once per computer. After it AppKata reads the installed version again, from the same DLL: where it is still older than an app needs (Microsoft's download has none newer for that app's toolset), it says so once, "Visual C++ run-time still older than <App> needs: Microsoft's download has no newer one", and the install is no longer offered for that app, whose chip keeps its tooltip without the warning color, until the computer's run-time is another version. That is said only where the download's own version is older than the app needs too. Where the download would serve the app, or its own version can't be read, and the DLL is still older, the install didn't replace the DLL Windows loads (Windows' record of the redistributable is as new as the download, so Microsoft's installer changed nothing): AppKata says "Visual C++ run-time still older than <App> needs: its install didn't replace the DLL Windows loads (repair Microsoft Visual C++ Redistributable in Windows' installed apps)", and the offer stays. Where the installer ends with a restart of Windows pending and the DLL still reads as it did before (Windows replaces a DLL in use at its next start), nothing is concluded from that read: the chip's tooltip says "Microsoft Visual C++ Run-time: restart Windows to finish its install", without the warning color and with no offer, until the DLL reads another version or Windows has restarted; the DLL is then read as after any install of it. AppKata tells a restart by when Windows started, which it reads as the clock less the time Windows has been up: a change of the clock, or its drift from the time Windows has been up over a long wait, by more than two minutes counts as a restart, so the state can end before the restart that is owed, and a restart less than two minutes after the start before it isn't told from none. The restart state is the account's that ran the install: another account of the computer reads the DLL by the usual rule, and may be offered the install again before the restart.

R15.18.4. **Never removed.** Other software shares the run-time, so AppKata doesn't track it as an
app, never uninstalls it, and doesn't copy its DLLs into app folders.
