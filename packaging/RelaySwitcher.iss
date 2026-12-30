; RelaySwitcher Windows Installer (Inno Setup 6)
; Per-user installation under {localappdata}\RelaySwitcher (no admin UAC required).

#ifndef AppVersion
  #define AppVersion "1.2.1"
#endif

#ifndef DistDir
  #define DistDir "..\dist\RelaySwitcher"
#endif

#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

#define AppName "RelaySwitcher"
#define AppPublisher "PogungSoftwareHouseTeam (PSHT)"
#define AppCopyright "Copyright (c) 2026 PogungSoftwareHouseTeam (PSHT)"
#define AppURL "https://github.com/aldyardnsyh/RelaySwitcher"
#define AppUpdatesURL "https://github.com/aldyardnsyh/RelaySwitcher/releases"
#define AppExeName "RelaySwitcher.exe"

[Setup]
AppId={{8F4E2D9C-6B1A-4C7E-9A5F-3D2B1C0E7A55}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppUpdatesURL}
AppCopyright={#AppCopyright}
VersionInfoCompany={#AppPublisher}
VersionInfoCopyright={#AppCopyright}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoDescription=RelaySwitcher Setup Installer
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UsePreviousAppDir=yes
DirExistsWarning=no
OutputDir={#OutputDir}
OutputBaseFilename=RelaySwitcher-Setup-{#AppVersion}-win64
SetupIconFile=..\assets\relay-navy.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
#ifdef SignToolCmd
SignTool=relayswitcher {#SignToolCmd}
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "startup"; Description: "Start {#AppName} automatically when I sign in to Windows"; GroupDescription: "Startup:"

[Files]
; Bundle PyInstaller onedir output (includes staged bin\cloudflared.exe & THIRD_PARTY_NOTICES.md when built).
; Never bundle user databases, config.json, logs, or live data directory.
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "hub.db*,config.json,bridge_state.json,*.log,*.pid,data\*"
Source: "..\assets\relay-navy.ico"; DestDir: "{app}\assets"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\assets\relay-navy.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\assets\relay-navy.ico"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\assets\relay-navy.ico"; Tasks: startup

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\RelaySwitcher\data');
    if DirExists(DataDir) then
    begin
      if not UninstallSilent then
      begin
        if MsgBox('Do you also want to delete your local RelaySwitcher data (hub.db, config.json, logs) in:' + #13#10 + DataDir + #13#10#13#10 + 'Choose No to keep your boards and settings for future reinstalls.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        begin
          DelTree(DataDir, True, True, True);
        end;
      end;
    end;
  end;
end;
