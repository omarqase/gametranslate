[Setup]
AppName=GameTranslate
AppVersion=0.3
DefaultDirName={localappdata}\GameTranslate
DefaultGroupName=GameTranslate
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\out
OutputBaseFilename=Installer
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=classic

[Files]
Source: "..\dist\GameTranslate\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs
Source: "..\glossary.json"; DestDir: "{app}"

[Icons]
Name: "{group}\GameTranslate"; Filename: "{app}\GameTranslate.exe"
Name: "{userdesktop}\GameTranslate"; Filename: "{app}\GameTranslate.exe"
Name: "{group}\Uninstall GameTranslate"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\GameTranslate.exe"; Description: "Launch GameTranslate"; Flags: postinstall nowait skipifsilent
