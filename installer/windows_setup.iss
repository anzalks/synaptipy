#ifndef MyAppVersion
#define MyAppVersion "0.1.12"
#endif

[Setup]
AppId={{8E4C7A2D-5B91-4F3E-A6D2-9C1B8E7F4A10}
AppName=Synaptipy
AppVersion={#MyAppVersion}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
; Allow both admin and non-admin installation
; Admin: installs to 64-bit Program Files (system-wide)
; Non-admin: installs to user's AppData\Local\Programs (per-user)
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\Synaptipy
DefaultGroupName=Synaptipy
SetupIconFile=..\src\synaptipy\resources\icons\logo.ico
UninstallDisplayIcon={app}\synaptipy.exe
OutputBaseFilename=Synaptipy_Setup_{#MyAppVersion}
Compression=lzma2/fast
CompressionThreads=auto
LZMANumBlockThreads=auto
SolidCompression=no
OutputDir=..
ChangesEnvironment=ShouldRefreshEnvironment
ChangesAssociations=ShouldRefreshAssociations

[InstallDelete]
; Purge previous PyInstaller runtime directory before upgrading so removed or
; renamed .pyd/.dll modules from older releases cannot collide at import time.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\synaptipy\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\src\synaptipy\resources\icons\logo.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Synaptipy"; Filename: "{app}\synaptipy.exe"; IconFilename: "{app}\logo.ico"; AppUserModelID: "com.anzalks.synaptipy"
Name: "{autodesktop}\Synaptipy"; Filename: "{app}\synaptipy.exe"; IconFilename: "{app}\logo.ico"; AppUserModelID: "com.anzalks.synaptipy"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "addtopath"; Description: "Add Synaptipy CLI tools (synaptipy, synaptipy-batch, synaptipy-mcp) to PATH"; GroupDescription: "Command-Line and File Integration:"; Flags: unchecked
Name: "associatefiles"; Description: "Associate electrophysiology recording files (.abf, .nwb, .wcp, .smr, .smrx, .dat, .ibw) with Synaptipy"; GroupDescription: "Command-Line and File Integration:"; Flags: unchecked

[Registry]
; ProgID definition for Synaptipy recordings (respects admin vs. per-user mode via HKA)
Root: HKA; Subkey: "Software\Classes\Synaptipy.Recording"; ValueType: string; ValueName: ""; ValueData: "Electrophysiology Recording"; Flags: uninsdeletekey; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\Synaptipy.Recording\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\logo.ico,0"; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\Synaptipy.Recording\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\synaptipy.exe"" ""%1"""; Tasks: associatefiles

; Register OpenWithProgids and claim unassociated dedicated ephys extensions without clobbering existing handlers
; (e.g. Clampfit, Igor Pro, Spike2). Do NOT attach uninsdeletevalue to root extension keys; CurUninstallStepChanged
; below removes the root value ONLY when Synaptipy.Recording is still the active handler.
Root: HKA; Subkey: "Software\Classes\.abf"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.abf\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.nwb"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.nwb\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.wcp"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.wcp\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.smr"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.smr\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.smrx"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.smrx\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.edf"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.edf\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.bdf"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.bdf\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.axgx"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.axgx\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.axgd"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.axgd\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.cfs"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.cfs\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.ibw"; ValueType: string; ValueName: ""; ValueData: "Synaptipy.Recording"; Flags: createvalueifdoesntexist; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.ibw\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
; Generic container extensions (.dat, .h5, .hdf5) register exclusively in OpenWithProgids so Windows
; "Open with -> Synaptipy" works without hijacking system .dat files or HDFView defaults.
Root: HKA; Subkey: "Software\Classes\.dat\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.h5\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles
Root: HKA; Subkey: "Software\Classes\.hdf5\OpenWithProgids"; ValueType: string; ValueName: "Synaptipy.Recording"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associatefiles

[Code]
var
  DidModifyEnvPath: Boolean;
  DidRemoveOwnedAssoc: Boolean;

function ShouldRefreshEnvironment(): Boolean;
begin
  if IsUninstaller() then
    Result := DidModifyEnvPath
  else
    Result := WizardIsTaskSelected('addtopath');
end;

function ShouldRefreshAssociations(): Boolean;
begin
  if IsUninstaller() then
    Result := DidRemoveOwnedAssoc
  else
    Result := WizardIsTaskSelected('associatefiles');
end;

function GetEnvRootKey(): Integer;
begin
  if IsAdminInstallMode then
    Result := HKLM
  else
    Result := HKCU;
end;

function GetEnvSubKey(): String;
begin
  if IsAdminInstallMode then
    Result := 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
  else
    Result := 'Environment';
end;

procedure EnvAddPath(PathToAdd: String);
var
  RootKey: Integer;
  SubKey: String;
  Paths: String;
begin
  RootKey := GetEnvRootKey();
  SubKey := GetEnvSubKey();
  if not RegQueryStringValue(RootKey, SubKey, 'Path', Paths) then
    Paths := '';
  if Pos(';' + Uppercase(PathToAdd) + ';', ';' + Uppercase(Paths) + ';') > 0 then
    Exit;
  if Paths <> '' then
    if Copy(Paths, Length(Paths), 1) <> ';' then
      Paths := Paths + ';';
  Paths := Paths + PathToAdd;
  RegWriteExpandStringValue(RootKey, SubKey, 'Path', Paths);
  DidModifyEnvPath := True;
end;

procedure EnvRemovePath(PathToRemove: String);
var
  RootKey: Integer;
  SubKey: String;
  Paths: String;
  Remaining: String;
  Token: String;
  NewPaths: String;
  P: Integer;
begin
  RootKey := GetEnvRootKey();
  SubKey := GetEnvSubKey();
  if not RegQueryStringValue(RootKey, SubKey, 'Path', Paths) then
    Exit;
  NewPaths := '';
  Remaining := Paths;
  while Remaining <> '' do
  begin
    P := Pos(';', Remaining);
    if P > 0 then
    begin
      Token := Copy(Remaining, 1, P - 1);
      Delete(Remaining, 1, P);
    end
    else
    begin
      Token := Remaining;
      Remaining := '';
    end;
    if (Token <> '') and (Uppercase(Token) <> Uppercase(PathToRemove)) then
    begin
      if NewPaths <> '' then
        NewPaths := NewPaths + ';';
      NewPaths := NewPaths + Token;
    end;
  end;
  if NewPaths <> Paths then
  begin
    RegWriteExpandStringValue(RootKey, SubKey, 'Path', NewPaths);
    DidModifyEnvPath := True;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('addtopath') then
    EnvAddPath(ExpandConstant('{app}'));
end;

procedure SafeRemoveProgIdIfOwned(Ext: String);
var
  RootKey: Integer;
  SubKey: String;
  CurrentVal: String;
begin
  RootKey := GetEnvRootKey();
  SubKey := 'Software\Classes\' + Ext;
  if RegQueryStringValue(RootKey, SubKey, '', CurrentVal) then
  begin
    if CurrentVal = 'Synaptipy.Recording' then
    begin
      RegDeleteValue(RootKey, SubKey, '');
      DidRemoveOwnedAssoc := True;
    end;
  end;
end;

procedure CleanupOwnedFileAssociations();
begin
  SafeRemoveProgIdIfOwned('.abf');
  SafeRemoveProgIdIfOwned('.nwb');
  SafeRemoveProgIdIfOwned('.wcp');
  SafeRemoveProgIdIfOwned('.smr');
  SafeRemoveProgIdIfOwned('.smrx');
  SafeRemoveProgIdIfOwned('.edf');
  SafeRemoveProgIdIfOwned('.bdf');
  SafeRemoveProgIdIfOwned('.axgx');
  SafeRemoveProgIdIfOwned('.axgd');
  SafeRemoveProgIdIfOwned('.cfs');
  SafeRemoveProgIdIfOwned('.ibw');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    CleanupOwnedFileAssociations();
  if CurUninstallStep = usPostUninstall then
    EnvRemovePath(ExpandConstant('{app}'));
end;
