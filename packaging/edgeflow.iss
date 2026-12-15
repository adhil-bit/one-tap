; Inno Setup script for the Windows installer (built in CI by desktop.yml).
; Gives Windows users a normal setup.exe: Program Files, Start-menu and
; optional desktop shortcut, a firewall rule so phones/PCs can connect, and an
; uninstaller.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6B1E6F3A-7C2D-4E1B-9A55-ED6EF10A0001}
AppName=edgeflow
AppVersion={#AppVersion}
AppPublisher=edgeflow
DefaultDirName={autopf}\edgeflow
DefaultGroupName=edgeflow
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=edgeflow-setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
UninstallDisplayName=edgeflow

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
; edgeflow.exe is the window app; edgeflow-cli.exe is the command line
Source: "..\dist\edgeflow-app-windows-x86_64.exe"; DestDir: "{app}"; DestName: "edgeflow.exe"; Flags: ignoreversion
Source: "..\dist\edgeflow-windows-x86_64.exe"; DestDir: "{app}"; DestName: "edgeflow-cli.exe"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\edgeflow"; Filename: "{app}\edgeflow.exe"
Name: "{group}\Uninstall edgeflow"; Filename: "{uninstallexe}"
Name: "{autodesktop}\edgeflow"; Filename: "{app}\edgeflow.exe"; Tasks: desktopicon

[Run]
; Without an inbound rule Windows Firewall silently drops the phone's connection.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""edgeflow"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""edgeflow"" dir=in action=allow program=""{app}\edgeflow.exe"" enable=yes profile=any"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""edgeflow"" dir=in action=allow program=""{app}\edgeflow-cli.exe"" enable=yes profile=any"; Flags: runhidden
Filename: "{app}\edgeflow.exe"; Description: "Start edgeflow now"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""edgeflow"""; Flags: runhidden; RunOnceId: "edgeflowFirewall"
