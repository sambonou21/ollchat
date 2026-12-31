; Inno Setup script for OllChat
; Build: ISCC.exe installer.iss   (expects dist\OllChat\ from PyInstaller)

#define MyAppName "OllChat"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Sam Web Business Services (SWBS)"
#define MyAppExeName "OllChat.exe"

[Setup]
AppId={{9E4B2C71-6A18-4D3F-8C2B-5F1A7D9E3B64}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=installer
OutputBaseFilename=OllChat-Setup-{#MyAppVersion}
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
; Une seule icone Bureau : le Bureau public. On retire un eventuel raccourci personnel.
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"

[Files]
Source: "dist\OllChat\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\Desinstaller {#MyAppName}"; Filename: "{uninstallexe}"
; Une seule icone sur le Bureau : Bureau public (visible par tous les utilisateurs).
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Lancer {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"
