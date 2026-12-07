; AI Help Chat Windows installer (per-user, no admin required).
; Build: ISCC.exe installer\ai_help_chat.iss

#define AppName "AI Help Chat"
#define AppVersion "0.1.0-beta.3"
#define AppNumericVersion "0.1.0.3"
#define AppPublisher "17hwliao"
#ifndef AppSourceDir
  #define AppSourceDir "..\dist\ai_help_chat"
#endif

[Setup]
AppId={{8F3C2F0E-5B7A-4C2D-9E61-7A4B2C9D1E33}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\AIHelpChat
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\work\release
OutputBaseFilename=ai_help_chat-{#AppVersion}-setup
SetupIconFile=..\docs\icon.ico
UninstallDisplayIcon={app}\ai_help_chat.exe
LicenseFile=..\LICENSE
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppNumericVersion}
VersionInfoProductName={#AppName}

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "config.json,data\*,*.log"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\ai_help_chat.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\ai_help_chat.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ai_help_chat.exe"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent
