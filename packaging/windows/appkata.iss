; Inno Setup script: AppKata-<version>-setup.exe (R1.6, R15.10).
; For the current user by default, with no UAC prompt; /ALLUSERS (or the dialog) installs for
; everyone into Program Files. /RELAUNCH=1 starts AppKata again when Setup finishes, even when
; silent: AppKata's own updates use it (R2.11.5), and wait, open, for Setup to close them
; (CloseApplications: Restart Manager), which it does once it is allowed to install.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; AppKata finds its own Uninstall entry by this id ("{8E3B…}_is1"): don't change it.
AppId={{8E3B9C51-6A2D-4F7E-B1C4-3D5A7E9F0B12}
AppName=AppKata
AppVersion={#AppVersion}
AppVerName=AppKata {#AppVersion}
AppPublisher=AppKata
AppPublisherURL=https://github.com/MojoKata/AppKata
AppComments=A FOSS app store built on git
DefaultDirName={autopf}\AppKata
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
; x64 Windows alone (R1.1, R15.10). x64compatible is also Windows 11 on arm64, which runs x64 programs
; by emulation and which AppKata doesn't support: Setup installed there, though it refuses the
; older Windows 10 that isn't supported either (CR1, #658).
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.19045
OutputDir=..\..\releases
OutputBaseFilename=AppKata-{#AppVersion}-setup
SetupIconFile=appkata.ico
UninstallDisplayIcon={app}\appkata.exe
UninstallDisplayName=AppKata
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no

[Files]
; appkata.exe first and alone: Windows lets no one replace the file of a running program, so an
; AppKata of this folder that is still open, in any session, stops Setup here, at the first file it
; would change, whatever left that AppKata open (the user told Setup not to close it, or Restart
; Manager didn't). Only once it is replaced are the files of the older version that this one doesn't
; have deleted (DeleteOlder): they were an [InstallDelete] line, which ran before any file, and took
; most of what an open AppKata runs from before Setup met the first file in use (CR1, #671).
Source: "..\..\build\windows\dist\AppKata\appkata.exe"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: DeleteOlder
; the rest of the build's folder, LICENSE.txt and THIRD-PARTY-NOTICES.txt beside appkata.exe (scripts/third_party_notices.py)
Source: "..\..\build\windows\dist\AppKata\*"; Excludes: "\appkata.exe"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\AppKata"; Filename: "{app}\appkata.exe"; Comment: "A FOSS app store built on git"; AppUserModelID: "AppKata.AppKata"

[Registry]
; appkata://add/<url> opens Add source (R11.3, R15.14). HKA: HKCU for the current user, HKLM for everyone.
Root: HKA; Subkey: "Software\Classes\appkata"; ValueType: string; ValueName: ""; ValueData: "URL:AppKata link"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\appkata"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKA; Subkey: "Software\Classes\appkata\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\appkata.exe"",0"
Root: HKA; Subkey: "Software\Classes\appkata\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\appkata.exe"" -- ""%1"""

[Run]
; after a self-update (R2.11.5): start the new version as the user who ran Setup. runasoriginaluser
; has a user to go back to only when Setup asked for administrator rights itself: AppKata starts
; Setup without them, for Everyone too (/ALLUSERS), never with "Run as administrator" (CR1, #593).
; --after-update: when a Quit the user confirmed waited for this Setup, that start opens no window (CR1, #882).
; DataDirArgument: to the data folder of the AppKata that started this Setup, where it has one of its own.
Filename: "{app}\appkata.exe"; Parameters: "--after-update{code:DataDirArgument}"; Flags: nowait runasoriginaluser; Check: WantRelaunch
Filename: "{app}\appkata.exe"; Description: "Open AppKata"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: not WantRelaunch

[Code]
function GetCurrentProcessId: DWORD;
  external 'GetCurrentProcessId@kernel32.dll stdcall';
function ProcessIdToSessionId(dwProcessId: DWORD; var pSessionId: DWORD): BOOL;
  external 'ProcessIdToSessionId@kernel32.dll stdcall';

{ The running programs without WMI (ListedElsewhere): their ids, and of each one this Setup may open, its file. }
type
  TProcessIds = array[0..8191] of DWORD;
function EnumProcesses(var lpidProcess: TProcessIds; cb: DWORD; var lpcbNeeded: DWORD): BOOL;
  external 'EnumProcesses@psapi.dll stdcall delayload';
function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall delayload';
function QueryFullProcessImageName(hProcess: THandle; dwFlags: DWORD; lpExeName: String; var lpdwSize: DWORD): BOOL;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall delayload';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall delayload';

{ ...and the right to open another account's program for that, which a Setup with administrator rights
  holds and has to turn on (SeDebugPrivilege): without it Windows may refuse an administrator a
  program of another account. }
type
  TLuid = record
    LowPart: DWORD;
    HighPart: Longint;
  end;
  TTokenPrivileges = record
    PrivilegeCount: DWORD;
    Luid: TLuid;
    Attributes: DWORD;
  end;
function GetCurrentProcess: THandle;
  external 'GetCurrentProcess@kernel32.dll stdcall delayload';
function OpenProcessToken(ProcessHandle: THandle; DesiredAccess: DWORD; var TokenHandle: THandle): BOOL;
  external 'OpenProcessToken@advapi32.dll stdcall delayload';
function LookupPrivilegeValue(lpSystemName, lpName: String; var lpLuid: TLuid): BOOL;
  external 'LookupPrivilegeValueW@advapi32.dll stdcall delayload';
function AdjustTokenPrivileges(TokenHandle: THandle; DisableAllPrivileges: BOOL; var NewState: TTokenPrivileges; BufferLength, PreviousState, ReturnLength: DWORD): BOOL;
  external 'AdjustTokenPrivileges@advapi32.dll stdcall delayload';

var
  { How far this Setup got: Installing from the step that closes the programs using AppKata's files
    (Restart Manager's pass) and then replaces them, Installed once every file is in place. }
  Installing, Installed: Boolean;
  { Whether Open's last listing of the running programs failed: its "no" is then no answer (CR1, #901). }
  CouldNotList: Boolean;

function WantRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

{ For each AppKata that Setup starts: the argument that takes it to the data folder of the AppKata
  that started Setup, which says it with /DATADIR="<folder>" when it was started with --data-dir
  itself; nothing otherwise. Setup is given the user's environment, which has nothing of that
  folder, so without this the AppKata started here is the default folder's: the reason of
  --setup-stopped reached no AppKata, and the new version opened on another folder (PR #1018's
  review, P1-4). A backslash at the folder's end is doubled: before the closing quote, one alone
  would take the quote with it. }
function DataDirArgument(Param: String): String;
var
  Folder: String;
begin
  Result := '';
  Folder := ExpandConstant('{param:DATADIR|}');
  if Folder <> '' then
  begin
    if Folder[Length(Folder)] = '\' then
      Folder := Folder + '\';
    Result := ' --data-dir "' + Folder + '"';
  end;
end;

{ Whether an appkata.exe of the folder Setup installs to is running: anywhere, or (Elsewhere) only
  in a session that isn't Setup's. Without administrator rights Windows names no other account's
  program, and none is counted. Where Windows can't be asked (its WMI service stopped or broken)
  the answer is False with CouldNotList set: "can't tell", which no caller takes for "not open":
  each then leaves the question to appkata.exe's own file. It was plain False, read as "no AppKata
  is open" (CR1, #901). }
function Open(Elsewhere: Boolean): Boolean;
var
  Mine: DWORD;
  Session: Integer;
  Exe: String;
  Locator, Services, Found, One: Variant;
  I: Integer;
begin
  Result := False;
  CouldNotList := False;
  Exe := ExpandConstant('{app}\appkata.exe');
  try
    if not ProcessIdToSessionId(GetCurrentProcessId, Mine) then
      CouldNotList := True
    else
    begin
      Locator := CreateOleObject('WbemScripting.SWbemLocator');
      Services := Locator.ConnectServer('', 'root\CIMV2');
      Found := Services.ExecQuery('SELECT SessionId, ExecutablePath FROM Win32_Process WHERE Name = "appkata.exe"');
      for I := 0 to Found.Count - 1 do
      begin
        One := Found.ItemIndex(I);
        if not VarIsNull(One.ExecutablePath) then
        begin
          Session := One.SessionId;
          if (CompareText(One.ExecutablePath, Exe) = 0) and ((Session <> Integer(Mine)) or not Elsewhere) then
          begin
            Log('AppKata is open: ' + Exe + ' runs in session ' + IntToStr(Session) + ' (Setup''s is ' + IntToStr(Mine) + ')');
            Result := True;
          end;
        end;
      end;
    end;
  except
    CouldNotList := True;
    Log('Could not list the running programs: ' + GetExceptionMessage);
  end;
end;

{ Whether no program runs from the installed appkata.exe, in any session, asked of the file itself
  and of nothing that lists programs: Windows lets nobody open a running program's file for
  writing. True too when there is no such file, which is a first install. Write access alone is the
  question, so the open shares everything (fmShareDenyNone): one that shared nothing failed for any
  program that merely had the file open (Explorer reading its icon, the indexer, an antivirus
  scan), and read it as an open AppKata (PR #1085's review, P1-13). }
function NotRunning: Boolean;
var
  Exe: String;
  Opened: TFileStream;
begin
  Exe := ExpandConstant('{app}\appkata.exe');
  Result := not FileExists(Exe);
  if not Result then
    try
      Opened := TFileStream.Create(Exe, fmOpenReadWrite or fmShareDenyNone);
      Opened.Free;
      Result := True;
    except
      Log('An AppKata is open, or its file can''t be opened: ' + GetExceptionMessage);
    end;
end;

{ An Everyone install is every account's AppKata (R15.4.4). One open in another account (fast user
  switching, Remote Desktop) is in another Windows session, and Restart Manager closes no program
  of another session ("Session Mismatch"): Setup went on, [InstallDelete] took most of _internal
  from under it, the first file in use ended Setup, and what was left started for no one (CR1, #671).
  One in Setup's own session is not counted here: Restart Manager closes it, which comes next,
  and one it leaves open stops Setup at appkata.exe ([Files]). }
function OpenInAnotherAccount: Boolean;
begin
  Result := Open(True);
end;

{ Turn on, for this Setup alone, the right to open the programs of other accounts and read which file
  each runs. Only a Setup with administrator rights holds it (an Everyone install); for any other
  nothing changes, and the other accounts' programs stay closed to it. Whatever fails here is left
  at that: the listing then counts fewer programs. }
procedure MayOpenOtherAccounts;
var
  Token: THandle;
  Rights: TTokenPrivileges;
begin
  try
    if OpenProcessToken(GetCurrentProcess, $28, Token) then
    begin
      try
        Rights.PrivilegeCount := 1;
        Rights.Attributes := 2;
        if LookupPrivilegeValue('', 'SeDebugPrivilege', Rights.Luid) then
          AdjustTokenPrivileges(Token, False, Rights, 0, 0, 0);
      finally
        CloseHandle(Token);
      end;
    end;
  except
    Log('Could not ask for the right to open other accounts'' programs: ' + GetExceptionMessage);
  end;
end;

{ Open(True)'s question, asked of Windows' list of running programs itself and not of WMI: whether an
  appkata.exe of the folder Setup installs to runs in a session that isn't Setup's. Each program
  is opened to read its file's path, which Windows allows for this account's own programs, and
  for every account's when Setup has administrator rights (an Everyone install;
  MayOpenOtherAccounts). One it may not open is not counted, as Open counts none that Windows
  doesn't name. A list that can't be read is "no", which here only leaves the reason at "failed". It is asked once Setup has stopped
  (DeinitializeSetup), where a "yes" is the cause: an AppKata of this folder that runs is what
  Windows refuses to replace appkata.exe under, and Restart Manager closes none of another session. }
function ListedElsewhere: Boolean;
var
  Ids: TProcessIds;
  Needed, Mine, Session, Size: DWORD;
  Process: THandle;
  Exe, Path: String;
  I, Count: Integer;
begin
  Result := False;
  Exe := ExpandConstant('{app}\appkata.exe');
  MayOpenOtherAccounts;
  try
    if not ProcessIdToSessionId(GetCurrentProcessId, Mine) then
      Log('Could not read the running programs: Windows names no session for Setup.')
    else if not EnumProcesses(Ids, 32768, Needed) then
      Log('Could not read the running programs: Windows gave no list of them.')
    else
    begin
      Count := Needed div 4;
      { EnumProcesses says a longer list only by filling the array: the programs past it are not looked at, which is
        said, as every other read that fell short is (#1107's review, P1-10) }
      if Needed = 32768 then
        Log('Could not read all the running programs: Windows'' list filled all 8192 places, so there may be more, and only these were looked at.');
      for I := 0 to Count - 1 do
      begin
        Process := OpenProcess($1000, False, Ids[I]);
        if Process <> 0 then
        begin
          try
            Size := 1024;
            Path := StringOfChar(#0, 1024);
            if QueryFullProcessImageName(Process, 0, Path, Size) then
              if CompareText(Copy(Path, 1, Pos(#0, Path) - 1), Exe) = 0 then
                if ProcessIdToSessionId(Ids[I], Session) then
                  if Session <> Mine then
                  begin
                    Log('AppKata is open in another session: ' + Exe + ' runs in session ' + IntToStr(Session) + ' (Setup''s is ' + IntToStr(Mine) + ')');
                    Result := True;
                  end;
          finally
            CloseHandle(Process);
          end;
        end;
      end;
    end;
  except
    Log('Could not read the running programs: ' + GetExceptionMessage);
  end;
end;

{ appkata.exe's AfterInstall: the files of an older version that this one doesn't have go, now
  that appkata.exe is replaced and so no AppKata of this folder runs. Asked all the same: Setup
  run by hand lets the user skip a file it can't replace (Ignore), and comes here with that
  AppKata still open. Where Windows can't list the running programs, the file answers (NotRunning):
  the files were left then at every update, though appkata.exe had just been replaced (PR #1085's
  review, P1-12). }
procedure DeleteOlder;
begin
  if Open(False) or (CouldNotList and not NotRunning) then
    Log('AppKata is still open: the older version''s files are left.')
  else
    DelTree(ExpandConstant('{app}\_internal'), True, True, True);
end;

{ Asked before Setup changes anything: before Restart Manager's pass and [Files].
  A message here ends a silent Setup with exit code 7 and the install as it was. AppKata's own
  update (/RELAUNCH=1) is told why there is no update (--setup-stopped, R2.11.5): the installed
  AppKata is started as the user who pressed the button, and hands the reason to the AppKata that
  is open there, waiting for Setup to close it. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  if OpenInAnotherAccount then
  begin
    Result := 'AppKata is open in another account on this computer, so it can''t be replaced. ' +
              'Quit AppKata in that account (or sign that account out), then run this setup again.';
    if WantRelaunch then
      ExecAsOriginalUser(ExpandConstant('{app}\appkata.exe'), '--setup-stopped=other-account' + DataDirArgument(''), '',
                         SW_SHOWNORMAL, ewNoWait, Code);
  end;
  { Windows couldn't list the running programs, so whether an AppKata is open in another account
    isn't known, and Setup goes on: appkata.exe is the first file it replaces ([Files]), which
    Windows refuses while an AppKata of this folder runs in any account, so one that is open stops
    Setup there with nothing changed (exit code 5), and AppKata's own update says so
    (DeinitializeSetup). Setup stopped here instead when the file was held, before Restart Manager
    had closed the AppKata that waits for it, so AppKata's own update never installed on such a
    computer (CR1, #901; PR #1085's review, P1-12). }
  if CouldNotList then
    Log('Windows didn''t say which programs are running: an AppKata open in another account stops Setup at appkata.exe.');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    Installing := True;
  if CurStep = ssPostInstall then
    Installed := True;
end;

{ A Setup that stops after Restart Manager's pass has closed AppKata, and installs nothing (a file it
  can't replace, a full disk): [Run] starts AppKata again only for a Setup that installed, so AppKata's
  own update (/RELAUNCH=1) ended with AppKata closed and nothing said (CR1, #869). The installed
  AppKata is started as the user who pressed the button, told why (--setup-stopped=failed, R2.11.5):
  with no AppKata open, that start opens it and its window says so; one that Restart Manager left open
  takes the reason as it takes PrepareToInstall's. A Setup stopped before the pass never comes here
  with Installing set: AppKata is open then, and says the exit code itself.

  Where it stopped because an AppKata of this folder is open in another account, the reason says that
  (--setup-stopped=held-by-another-account), and AppKata names the cause as it does for
  PrepareToInstall's refusal. PrepareToInstall stops such a Setup itself, before the pass, except where
  Windows couldn't list the running programs (CouldNotList) or that AppKata was opened since: Setup
  then went on, appkata.exe stopped it, and "setup failed. Restart to try again" named no cause, for
  a restart that can't help until the other account quits (the walk thru of Dec 31, item 44). It is a
  reason of its own and not PrepareToInstall's: this Setup may have closed AppKata, so its start
  opens AppKata again where none is open, as a failure's does. }
procedure DeinitializeSetup;
var
  Code: Integer;
begin
  if WantRelaunch and Installing and not Installed then
    if Open(True) or ListedElsewhere then
      ExecAsOriginalUser(ExpandConstant('{app}\appkata.exe'), '--setup-stopped=held-by-another-account' + DataDirArgument(''), '',
                         SW_SHOWNORMAL, ewNoWait, Code)
    else
      ExecAsOriginalUser(ExpandConstant('{app}\appkata.exe'), '--setup-stopped=failed' + DataDirArgument(''), '',
                         SW_SHOWNORMAL, ewNoWait, Code);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if CurUninstallStep = usUninstall then
    { the "Start in the tray at login" entry (requirement 1.7.4, 15.14) }
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'AppKata');
  if CurUninstallStep = usPostUninstall then
  begin
    Data := ExpandConstant('{localappdata}\AppKata');
    { Qt's caches are no data of the user's, and go with AppKata whatever is answered below, and in a
      silent uninstall too: the folder AppKata keeps them in (app.py, QT_CACHE), and the one Qt makes for
      an application of this name by itself. They were left behind (CR1 #1026). }
    DelTree(Data + '\qt-cache', True, True, True);
    DelTree(Data + '\AppKata\cache', True, True, True);
    RemoveDir(Data + '\AppKata');
    RemoveDir(Data);
    if DirExists(Data) and not UninstallSilent then
      if MsgBox('Also delete your AppKata data?' #13#10#13#10 +
                'Your Sources, Trusts, settings and the Audit are in' #13#10 + Data + #13#10#13#10 +
                'Keep them if you might install AppKata again.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(Data, True, True, True);
    if not UninstallSilent then
      MsgBox('AppKata is uninstalled.' #13#10#13#10 +
             'The apps it installed are still installed. Reinstall AppKata to update or ' +
             'remove them.', mbInformation, MB_OK);
  end;
end;
