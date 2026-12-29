; Inno Setup script for SOUNDANCE Beat Manager (part of the SOUNDANCE Suite).
; Build:  ISCC.exe packaging\installer.iss   (after the PyInstaller build)
; Produces packaging\Output\SOUNDANCE-BeatManager-Setup-<version>.exe

#define MyAppName "SOUNDANCE Beat Manager"
#define MyAppExeName "PaperhandsBeatTools.exe"
; Version is passed in by build.ps1 (ISCC /DMyAppVersion=...) from app/version.py,
; the single source of truth. The fallback only applies if ISCC is run by hand.
#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#define MyAppPublisher "SOUNDANCE"
#define MyAppURL "https://github.com/papioshu/paperhands-beat-tools"

[Setup]
AppId={{B3F1B6E2-9C4A-4E7D-8A1F-2C9D5E7A1B34}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
; AppId is unchanged since Paperhand Beat Manager, so upgrades install over the old copy, in its old folder.
DefaultDirName={autopf}\SOUNDANCE\Beat Manager
UsePreviousAppDir=yes
UninstallDisplayName={#MyAppName}
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
DisableWelcomePage=yes
DisableDirPage=yes
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes
OutputDir=Output
OutputBaseFilename=SOUNDANCE-BeatManager-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"

[InstallDelete]
; Shortcuts from before the rename (names follow MyAppName).
Type: files; Name: "{group}\Paperhand Beat Manager.lnk"
Type: files; Name: "{autoprograms}\Paperhand Beat Manager\Paperhand Beat Manager.lnk"
Type: dirifempty; Name: "{autoprograms}\Paperhand Beat Manager"
Type: files; Name: "{autodesktop}\Paperhand Beat Manager.lnk"

[Files]
; The whole PyInstaller onedir bundle (exe + _internal + ffmpeg).
Source: "..\dist\PaperhandsBeatTools\*"; DestDir: "{app}"; \
    Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; \
    Flags: nowait postinstall skipifsilent
