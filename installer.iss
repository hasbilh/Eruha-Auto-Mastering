[Setup]
AppName=Eruha Auto Mastering
AppVersion=0.3
AppPublisher=Eruharecords
AppPublisherURL=https://hasbilh.github.io
AppSupportURL=https://hasbilh.github.io
AppUpdatesURL=https://hasbilh.github.io
DefaultDirName={autopf}\Eruha Auto Mastering
DefaultGroupName=Eruha Auto Mastering
DisableProgramGroupPage=yes
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\Eruha Auto Mastering.exe
OutputDir=installer_output
OutputBaseFilename=Eruha_Auto_Mastering_Setup_v0.3
Compression=lzma
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\Eruha Auto Mastering\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "presets\*.json"; DestDir: "{userdocs}\Eruha Auto Mastering\Presets"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\Eruha Auto Mastering"; Filename: "{app}\Eruha Auto Mastering.exe"; IconFilename: "{app}\icon.ico"
Name: "{group}\{cm:UninstallProgram,Eruha Auto Mastering}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Eruha Auto Mastering"; Filename: "{app}\Eruha Auto Mastering.exe"; IconFilename: "{app}\icon.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\Eruha Auto Mastering.exe"; Description: "{cm:LaunchProgram,Eruha Auto Mastering}"; Flags: nowait postinstall skipifsilent
