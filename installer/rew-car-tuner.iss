; Inno Setup 6 script for Ultimate Tuning Tool (UTT)
; Installs read-only binaries into Program Files; all user sessions & config live in %LOCALAPPDATA%\RewCarTuner

#define MyAppName "Ultimate Tuning Tool (UTT)"
#define MyAppVersion "2.0.1"
#define MyAppPublisher "GrevaProgramming"
#define MyAppExeName "RewCarTuner.exe"

[Setup]
AppId={{8F9E7A61-3B44-4A12-9F88-2E71B45C1D04}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
OutputDir=..\dist\installer
OutputBaseFilename=UTT-Setup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=yes
SetupIconFile=..\assets\rew-car-tuner.ico
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\RewCarTuner\*"; DestDir: "{app}"; Excludes: "*dev_sim*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Flags: nowait postinstall runasoriginaluser; Check: ShouldRelaunchAfterSilentUpdate

[Code]
function ShouldRelaunchAfterSilentUpdate: Boolean;
begin
  Result := WizardSilent and ((ExpandConstant('{param:relaunch|0}') = '1') or (Pos('/RESTARTAPPLICATIONS', Uppercase(GetCmdTail)) > 0));
end;
