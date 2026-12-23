; Windows installer. Build it with scripts/build_installer.py, which passes the version.
#ifndef AppVersion
  #error Run scripts/build_installer.py instead of compiling this file directly.
#endif

#define AppName "Smart File Organizer"
#define AppExe "SmartFileOrganizer.exe"
#define AppUrl "https://github.com/TheronRadley/smart-file-organizer"

[Setup]
; Never change AppId: it is how an update finds the installed copy.
AppId={{1BD038AA-3C22-42EA-8725-BEEDBC29C017}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=TheronRadley
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
VersionInfoVersion={#NumericVersion}
VersionInfoProductTextVersion={#AppVersion}

; Per-user by default, so no administrator rights. The first dialog offers "for all users".
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

; The app holds this mutex while it runs. Setup and uninstall then ask for it to be
; closed instead of replacing files, or ending the app, in the middle of a move.
AppMutex=SmartFileOrganizer-running

LicenseFile=..\..\LICENSE
SetupIconFile=..\..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=SmartFileOrganizer-{#AppVersion}-setup
#ifdef SignedUninstallerDir
SignedUninstaller=yes
SignedUninstallerDir={#SignedUninstallerDir}
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[InstallDelete]
; Libraries of the previous version, so an update never mixes the two.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\SmartFileOrganizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; History and settings in %APPDATA%\SmartFileOrganizer are deliberately left in place on
; uninstall: they are the only record that can undo past moves.
