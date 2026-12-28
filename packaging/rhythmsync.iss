; RhythmSync's Windows installer (Inno Setup 6). packaging\build.ps1 fills dist\app and dist\python, then runs this.
#ifndef AppVersion
  #error Run packaging\build.ps1
#endif
; a test build has another name and id, so it never touches a real installation
#ifndef AppName
  #define AppName "RhythmSync"
  #define AppGuid "7E0B3C52-6B0B-4B63-9D0E-5A1C6E0F2A41"
#endif
; settings and what separation downloads; a test build has its own (and needs YARG_SYNC_CONFIG in it)
#ifndef DataDir
  #define DataDir "{localappdata}\" + AppName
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
; no page or line shows a folder: the default one holds the Windows account's name. /DIR=... still works
DisableDirPage=yes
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
Name: separation; Description: "Set up vocal and drum separation. It downloads 2 to 4.5 GB in the background, after the installation"; GroupDescription: "Suggested anchors and lyrics for lining up difficult videos by hand:"
Name: desktopicon; Description: "Make a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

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
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"""; WorkingDir: "{app}\app"; IconFilename: "{app}\rhythmsync.ico"; Tasks: desktopicon

[Run]
; the choice about separation: the program does the work (gui2_separation.py). An update from the program leaves it as it is
Filename: "{app}\python\python.exe"; Parameters: "yarg_config.py separation_setup on"; WorkingDir: "{app}\app"; Flags: runhidden; Tasks: separation; Check: not IsUpdate
Filename: "{app}\python\python.exe"; Parameters: "yarg_config.py separation_setup off"; WorkingDir: "{app}\app"; Flags: runhidden; Tasks: not separation; Check: not IsUpdate
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"""; WorkingDir: "{app}\app"; Description: "Start RhythmSync"; Flags: postinstall nowait skipifsilent
; an update started from the program itself (gui2_update.py): open again on the same port, for the window that is still open
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\rhythmsync_app.py"" --updated --port {param:PORT|0}"; WorkingDir: "{app}\app"; Flags: nowait skipifnotsilent; Check: IsUpdate

[UninstallDelete]
; what Python wrote while it ran, and the separation downloads (several GB); settings, songs and backups stay
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{#DataDir}\separation*"
Type: filesandordirs; Name: "{#DataDir}\models\whisper"

[Code]
var Looked: Boolean;

// someone who stopped or removed separation in the program finds the box not ticked
procedure CurPageChanged(Page: Integer);
var S: AnsiString;
begin
  if (Page = wpSelectTasks) and not Looked then begin
    Looked := True;
    if LoadStringFromFile(ExpandConstant('{#DataDir}\config.json'), S) and (Pos('"separation_setup": "off"', S) > 0) then
      WizardSelectTasks('!separation');
  end;
end;

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

// the line with the file being installed holds the Windows account's name
procedure InitializeWizard;
begin
  WizardForm.FilenameLabel.Visible := False;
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
