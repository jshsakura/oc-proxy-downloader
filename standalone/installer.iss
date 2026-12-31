; 윈도우 설치 파일. 관리자 권한 없이 사용자 폴더에 설치한다.
[Setup]
AppId={{7B0C1F5E-3C1B-4D0B-9C57-0C9B6E2F8A11}
AppName=ocproxy
AppVersion={#AppVersion}
AppPublisher=opencourse
DefaultDirName={localappdata}\Programs\ocproxy
DefaultGroupName=ocproxy
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\out
OutputBaseFilename=ocproxy-{#AppVersion}-windows-x64-setup
SetupIconFile=..\client\windows\runner\resources\app_icon.ico
UninstallDisplayIcon={app}\ocproxy.exe
Compression=lzma2
SolidCompression=yes
CloseApplications=yes

[Languages]
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; 새 판에서 빠진 엔진 파일이 남아 섞이지 않게 한다.
Type: filesandordirs; Name: "{app}\engine"

[Files]
Source: "..\client\build\windows\x64\runner\Release\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\ocproxy"; Filename: "{app}\ocproxy.exe"
Name: "{userdesktop}\ocproxy"; Filename: "{app}\ocproxy.exe"; Tasks: desktopicon

[Registry]
; 앱에서 켠 자동 시작을 지울 때 함께 지운다.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "ocproxy"; ValueType: none; Flags: dontcreatekey uninsdeletevalue

[Run]
; 앱 안에서 업데이트하면 조용히 설치되므로 끝난 뒤 앱을 다시 켠다.
Filename: "{app}\ocproxy.exe"; Flags: nowait skipifnotsilent
Filename: "{app}\ocproxy.exe"; Description: "{cm:LaunchProgram,ocproxy}"; Flags: nowait postinstall skipifsilent
