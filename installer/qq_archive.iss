; QQ chat archive / mobile web access installer (per-user, no admin required).
; Build: ISCC.exe installer\qq_archive.iss

#define AppName "QQ 聊天归档"
#define AppVersion "0.1.0"
#define AppPublisher "17hwliao"

[Setup]
AppId={{3C1E7B52-9D44-4F0A-8B21-5E6D7C8A9F10}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={%USERPROFILE}\Apps\QQ-Chat-Archive
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\work\release
OutputBaseFilename=ai_help_chat-{#AppVersion}-mobile-server-setup
SetupIconFile=..\docs\icon.ico
UninstallDisplayIcon={app}\icon.ico
LicenseFile=..\LICENSE
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："; Flags: unchecked

[Files]
Source: "..\services\qq_chat_archive\archive.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\assistant.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\connect_source.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\group_bridge.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\importer.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\media.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\model.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\qqdump_adapter.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\scope.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\server.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\store.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\start.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\启动聊天归档.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\导入历史记录.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\services\qq_chat_archive\static\*"; DestDir: "{app}\static"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\installer\bootstrap_archive.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\installer\configure_archive.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\core\__init__.py"; DestDir: "{app}\core"; Flags: ignoreversion
Source: "..\core\personas.py"; DestDir: "{app}\core"; Flags: ignoreversion
Source: "..\docs\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\bootstrap_archive.ps1"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{autoprograms}\配置 QQ 数据源"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\configure_archive.ps1"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{autoprograms}\导入聊天记录"; Filename: "{app}\导入历史记录.cmd"; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\bootstrap_archive.ps1"""; WorkingDir: "{app}"; IconFilename: "{app}\icon.ico"; Tasks: desktopicon

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\bootstrap_archive.ps1"""; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent unchecked
