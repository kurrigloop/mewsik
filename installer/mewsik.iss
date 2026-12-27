; Mewsik installer (Inno Setup 6)
; Built by .github/workflows/release.yml:  iscc /DAppVersion=1.2.3 installer\mewsik.iss
; Per-user install: no admin prompt, and the auto-updater can run it silently.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6E3C1A52-7B8F-4F0E-9A51-3D2B6C7E9F10}
AppName=Mewsik
AppVersion={#AppVersion}
AppVerName=Mewsik {#AppVersion}
AppPublisher=Mewsik
DefaultDirName={localappdata}\Programs\Mewsik
DefaultGroupName=Mewsik
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Mewsik-{#AppVersion}-setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\Mewsik.exe
UninstallDisplayName=Mewsik
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Clear the old bundled libraries on upgrade so nothing stale is left behind.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Mewsik\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; AppUserModelID matches the one Mewsik.exe sets, so the taskbar treats the running window
; and these shortcuts as one app and uses the exe's own icon.
Name: "{autoprograms}\Mewsik"; Filename: "{app}\Mewsik.exe"; AppUserModelID: "mewsik.app"
Name: "{autodesktop}\Mewsik"; Filename: "{app}\Mewsik.exe"; Tasks: desktopicon; AppUserModelID: "mewsik.app"

[Run]
; Also runs after a silent auto-update, so Mewsik reopens by itself.
Filename: "{app}\Mewsik.exe"; Description: "Open Mewsik"; Flags: nowait postinstall
