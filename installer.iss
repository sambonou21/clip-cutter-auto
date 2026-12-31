; Inno Setup script for Clip Cutter Auto
; Build: ISCC.exe installer.iss   (expects dist\ClipCutterAuto\ from PyInstaller)

#define MyAppName "Clip Cutter Auto"
#define MyAppVersion "1.0.3"
#define MyAppPublisher "Sam Web Business Services (SWBS)"
#define MyAppExeName "ClipCutterAuto.exe"

[Setup]
AppId={{8F3C2A71-5D4E-4B96-A1C7-6E2D9F4B3A58}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=installer
OutputBaseFilename=ClipCutterAuto-Setup-{#MyAppVersion}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
MinVersion=10.0

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[InstallDelete]
; Les versions 1.0.2 créaient aussi un raccourci sur le Bureau personnel : on retire le doublon.
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"

[Files]
Source: "dist\ClipCutterAuto\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\Désinstaller {#MyAppName}"; Filename: "{uninstallexe}"
; Une seule icône sur le Bureau : Bureau public (visible par tous les utilisateurs).
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Lancer {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"
