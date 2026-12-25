; RhythmSync's Windows installer (Inno Setup 6). packaging\build.ps1 fills dist\app and dist\python, then runs this.
#ifndef AppVersion
  #error Run packaging\build.ps1
#endif
; a test build has another name and id, so it never touches a real installation
#ifndef AppName
  #define AppName "RhythmSync"
  #define AppGuid "7E0B3C52-6B0B-4B63-9D0E-5A1C6E0F2A41"
#endif
[Setup]
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=reversedcliche
AppPublisherURL=https://github.com/reversedcliche/RhythmSync
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
SetupIconFile=..\static\rhythmsync.ico
UninstallDisplayIcon={app}\rhythmsync.ico
OutputDir=..\dist
OutputBaseFilename=RhythmSync-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "Make a desktop shortcut"; Flags: unchecked

[InstallDelete]
; an update never mixes old and new program files; settings and songs are kept elsewhere
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "..\dist\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs ignoreversion
Source: "..\dist\python\*"; DestDir: "{app}\python"; Flags: recursesubdirs ignoreversion
Source: "..\static\rhythmsync.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\rhythmsync.ico"
Name: "{group}\Add vocal and drum separation (optional)"; Filename: "{app}\app\setup_separation.bat"; WorkingDir: "{app}\app"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\rhythmsync.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"""; WorkingDir: "{app}\app"; Description: "Start RhythmSync"; Flags: postinstall nowait skipifsilent
; an update started from the program itself (gui2_update.py): open again on the same port, for the window that is still open
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"" --updated --port {param:PORT|0}"; WorkingDir: "{app}\app"; Flags: nowait skipifnotsilent; Check: IsUpdate

[UninstallDelete]
; what Python wrote while it ran; settings, songs and backups stay
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Code]
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

// a running copy is closed first, or its files could not be replaced
procedure StopRunning;
var R: Integer;
begin
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith(''' +
    ExpandConstant('{app}\python\') + ''', [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }"',
    '', SW_HIDE, ewWaitUntilTerminated, R);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunning;
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then StopRunning;
end;
