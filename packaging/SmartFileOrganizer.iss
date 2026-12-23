; Smart File Organizer installer (Inno Setup 6).
;
; Build with scripts/build_windows.py, which passes the version and the
; PyInstaller output folder. The AppId below is stable for the lifetime of
; the product: changing it would make Windows treat upgrades as a new app.
;
; Uninstalling removes the program files only. Settings, history and logs in
; %APPDATA%\SmartFileOrganizer are deliberately kept, so a reinstall (or a
; downgrade-then-upgrade) does not destroy the user's undo history.

#ifndef MyAppName
  #define MyAppName "Smart File Organizer"
#endif
#define MyAppExeName "SmartFileOrganizer.exe"

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\SmartFileOrganizer"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{63350AC9-90FC-455E-9F1C-701A895DB9EE}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppPublisher=Smart File Organizer contributors
AppPublisherURL=https://github.com/TheronRadley/smart-file-organizer
AppSupportURL=https://github.com/TheronRadley/smart-file-organizer/issues
DefaultDirName={autopf}\SmartFileOrganizer
DefaultGroupName=Smart File Organizer
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=SmartFileOrganizer-Setup-{#AppVersion}
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent
