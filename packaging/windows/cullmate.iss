; Inno Setup script for cullmate-setup.exe. Build the app folder with PyInstaller first, then:
;   iscc /DVersion=0.2.0 packaging\windows\cullmate.iss
#ifndef Version
  #error pass the version: iscc /DVersion=x.y.z
#endif

[Setup]
AppId={{6B1F0C53-6C0E-4E0B-9C5B-2E6C1D0B7A41}
AppName=cullmate
AppVersion={#Version}
AppVerName=cullmate {#Version}
AppPublisher=cullmate
AppPublisherURL=https://github.com/YashasviAsthana/cullmate
AppSupportURL=https://github.com/YashasviAsthana/cullmate/issues
VersionInfoVersion={#Version}
; for this user only, so no administrator password is needed
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\cullmate
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
SourceDir=..\..
OutputDir=dist
OutputBaseFilename=cullmate-setup
SetupIconFile=packaging\windows\cullmate.ico
UninstallDisplayIcon={app}\cullmate.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: desktopicon; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; an update must not leave libraries of the old version behind
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\cullmate\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\cullmate"; Filename: "{app}\cullmate.exe"; Flags: runminimized
Name: "{autodesktop}\cullmate"; Filename: "{app}\cullmate.exe"; Flags: runminimized; Tasks: desktopicon

[Run]
Filename: "{app}\cullmate.exe"; Description: "{cm:LaunchProgram,cullmate}"; Flags: nowait postinstall skipifsilent runminimized
