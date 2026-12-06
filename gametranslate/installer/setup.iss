[Setup]
AppName=GameTranslate
AppVersion=0.1
DefaultDirName={localappdata}\GameTranslate
DefaultGroupName=GameTranslate
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Installer
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=classic

[Files]
Source: "..\target\x86_64-pc-windows-msvc\release\gametranslate.exe"; DestDir: "{app}"
Source: "..\glossaries\*"; DestDir: "{app}\glossaries"
Source: "..\models\ggml-base.bin"; DestDir: "{app}\models"

[Icons]
Name: "{group}\GameTranslate"; Filename: "{app}\gametranslate.exe"
Name: "{userdesktop}\GameTranslate"; Filename: "{app}\gametranslate.exe"
Name: "{group}\Uninstall GameTranslate"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\gametranslate.exe"; Description: "Launch GameTranslate"; Flags: postinstall nowait skipifsilent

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
  Dir: String;
begin
  if CurStep = ssPostInstall then
  begin
    Dir := ExpandConstant('{userappdata}\GameTranslate');
    ForceDirectories(Dir);
    if Trim(KeyPage.Values[0]) <> '' then
      SaveStringToFile(Dir + '\apikey.txt', Trim(KeyPage.Values[0]), False);
  end;
end;
