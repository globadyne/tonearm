; Inno Setup script: TonearmSetup.exe. Installs per user (no admin prompt).
#define AppVersion GetEnv("TONEARM_VERSION")
#if AppVersion == ""
  #define AppVersion "0.1"
#endif

[Setup]
LicenseFile=..\LICENSE
AppId={{6C1B8E0E-3D5A-4C7B-9C55-7A0F2B1D9E11}
AppName=Tonearm
AppVersion={#AppVersion}
AppPublisher=Tonearm
DefaultDirName={localappdata}\Programs\Tonearm
DefaultGroupName=Tonearm
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\out
OutputBaseFilename=TonearmSetup
SetupIconFile=tonearm.ico
UninstallDisplayIcon={app}\Tonearm.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "autostart"; Description: "Start Tonearm when I sign in to Windows"; Flags: checkedonce
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "dist\Tonearm\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Tonearm"; Filename: "{app}\Tonearm.exe"
Name: "{userdesktop}\Tonearm"; Filename: "{app}\Tonearm.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Tonearm"; \
  ValueData: """{app}\Tonearm.exe"" --background"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Tonearm.exe"; Description: "Open Tonearm now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/c taskkill /im Tonearm.exe /f"; Flags: runhidden; RunOnceId: "StopTonearm"
