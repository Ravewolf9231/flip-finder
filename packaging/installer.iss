; Flip Finder installer (Inno Setup 6). Built by GitHub Actions; to build by hand after PyInstaller:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DAppVersion=0.2.0 packaging\installer.iss
; Per-user install, no admin rights. Updating runs the same installer: it removes the previous
; version's program files first, so nothing old is left behind. Your data (database, photos) lives
; in %APPDATA%\FlipFinder and is never touched by installing, updating, or uninstalling.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F3D7C1A-2B8E-4E7B-9C1D-5A0F2E8B4C61}
AppName=Flip Finder
AppVersion={#AppVersion}
AppVerName=Flip Finder {#AppVersion}
AppPublisher=Flip Finder
AppPublisherURL=https://github.com/Ravewolf9231/flip-finder
AppUpdatesURL=https://github.com/Ravewolf9231/flip-finder/releases
DefaultDirName={localappdata}\Programs\FlipFinder
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=FlipFinder-Setup-{#AppVersion}
SetupIconFile=..\src\flipfinder\gui\icon.ico
UninstallDisplayIcon={app}\FlipFinder.exe
UninstallDisplayName=Flip Finder
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; the previous version's libraries: replaced wholesale so no stale files linger
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\FlipFinder\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Flip Finder"; Filename: "{app}\FlipFinder.exe"
Name: "{autodesktop}\Flip Finder"; Filename: "{app}\FlipFinder.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FlipFinder.exe"; Description: "Open Flip Finder"; Flags: nowait postinstall skipifsilent
; after an in-app update (installer started with /RELAUNCH=1), reopen the app
Filename: "{app}\FlipFinder.exe"; Flags: nowait; Check: Relaunch

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /F /TN ""FlipFinder Search"""; Flags: runhidden; RunOnceId: "RemoveSearchTask"
Filename: "{sys}\reg.exe"; Parameters: "delete HKCU\Software\Microsoft\Windows\CurrentVersion\Run /v FlipFinder /f"; Flags: runhidden; RunOnceId: "RemoveStartup"

[Code]
function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
