[Setup]
AppName=GameTranslate
AppVersion=0.2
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
Source: "..\models\*"; DestDir: "{app}\models"; Excludes: ".cache"; Flags: recursesubdirs createallsubdirs
Source: "..\glossary.json"; DestDir: "{app}"

[Icons]
Name: "{group}\GameTranslate"; Filename: "{app}\GameTranslate.exe"
Name: "{userdesktop}\GameTranslate"; Filename: "{app}\GameTranslate.exe"
Name: "{group}\Uninstall GameTranslate"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\GameTranslate.exe"; Description: "Launch GameTranslate"; Flags: postinstall nowait skipifsilent

[Code]
var
  KeyPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  KeyPage := CreateInputQueryPage(wpSelectDir, 'Translation service',
    'DeepSeek API key', 'Enter your DeepSeek API key. You can also change it later inside the app.');
  KeyPage.Add('API key:', False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir, Cfg: String;
begin
  if CurStep = ssPostInstall then
  begin
    Dir := ExpandConstant('{userappdata}\GameTranslate');
    Cfg := Dir + '\config.json';
    ForceDirectories(Dir);
    if (Trim(KeyPage.Values[0]) <> '') and (not FileExists(Cfg)) then
      SaveStringToFile(Cfg, '{"api_key": "' + Trim(KeyPage.Values[0]) + '"}', False);
  end;
end;
