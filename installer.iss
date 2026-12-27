; Builds the Windows installer from dist\ani-cli: iscc /DVersion=3.1 installer.iss
[Setup]
AppId={{6B0E1C52-0C0B-4A3E-9B53-5E1D6F0A7C21}
AppName=ani-cli
AppVersion={#Version}
DefaultDirName={autopf}\ani-cli
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
UninstallDisplayIcon={app}\ani-cli.exe
OutputDir=dist
OutputBaseFilename=ani-cli-setup

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\ani-cli\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: desktop; Description: "Create a desktop shortcut"

[Icons]
Name: "{autoprograms}\ani-cli"; Filename: "{app}\ani-cli.exe"
Name: "{autodesktop}\ani-cli"; Filename: "{app}\ani-cli.exe"; Tasks: desktop

[Run]
Filename: "{app}\ani-cli.exe"; Description: "Start ani-cli"; Flags: nowait postinstall skipifsilent
Filename: "{app}\ani-cli.exe"; Flags: nowait; Check: Relaunch

[Code]
// The app starts this installer to update itself, and may take a moment to end.
function OpenProcess(Access: DWORD; Inherit: BOOL; Pid: DWORD): THandle; external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Milliseconds: DWORD): DWORD; external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL; external 'CloseHandle@kernel32.dll stdcall';

function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function InitializeSetup: Boolean;
var
  App: THandle;
begin
  App := OpenProcess($100000, False, StrToIntDef(ExpandConstant('{param:WAITPID|0}'), 0));
  if App <> 0 then
  begin
    WaitForSingleObject(App, 30000);
    CloseHandle(App);
  end;
  Result := True;
end;
