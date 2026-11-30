; Inno Setup script for VOX. Built by packaging\build.bat after PyInstaller.
; Per-user install (no administrator rights needed), Start menu + optional desktop icon, clean uninstall.

#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif

[Setup]
AppId={{6E1B7C52-8E7A-4A57-9C1E-5A3F0B7E2D41}
AppName=VOX — VoiceOverXeaven
AppVersion={#AppVersion}
AppVerName=VOX {#AppVersion}
DefaultDirName={localappdata}\Programs\VOX
DefaultGroupName=VOX
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=VOX-Setup-{#AppVersion}
SetupIconFile=vox.ico
UninstallDisplayIcon={app}\VOX.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\VOX\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\VOX"; Filename: "{app}\VOX.exe"
Name: "{group}\{cm:UninstallProgram,VOX}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\VOX"; Filename: "{app}\VOX.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\VOX.exe"; Description: "{cm:LaunchProgram,VOX}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; program files only — projects in Documents\VOX and settings in %USERPROFILE%\.vox are kept
Type: filesandordirs; Name: "{app}"
