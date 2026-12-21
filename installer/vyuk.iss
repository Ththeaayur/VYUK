[Setup]
AppId={{372B5186-6FF8-481E-A5FA-EEF593A5BC5F}
AppName=VYUK
AppVersion=1.0.0
AppVerName=VYUK 1.0.0
AppPublisher=Aayur Gattani
DefaultDirName={userpf}\VYUK
DefaultGroupName=VYUK
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
LicenseFile=..\EULA.txt
InfoBeforeFile=smartscreen-note.txt
SetupIconFile=..\gui\assets\vyuk.ico
WizardStyle=modern
WizardImageFile=wizard_image.bmp
WizardSmallImageFile=wizard_small.bmp
OutputDir=Output
OutputBaseFilename=VYUK-Setup-1.0.0
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
MinVersion=10.0.17763
ExtraDiskSpaceRequired=1073741824
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=VYUK

[Messages]
FinishedLabel=Setup has finished installing VYUK on your computer. VYUK is installed — it will talk you through setup when it opens.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\browser_extension"

[Files]
Source: "..\dist\vyuk\vyuk.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\vyuk\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\vyuk\assets\*"; DestDir: "{app}\assets"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\vyuk\install_manifest.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\vyuk\install_manifest.json.sig"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\EULA.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "smartscreen-note.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\*"; DestDir: "{app}\browser_extension"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\VYUK"; Filename: "{app}\vyuk.exe"
Name: "{group}\Uninstall VYUK"; Filename: "{uninstallexe}"
Name: "{autodesktop}\VYUK"; Filename: "{app}\vyuk.exe"; Tasks: desktopicon
Name: "{usersendto}\VYUK"; Filename: "{app}\vyuk.exe"

[Run]
Filename: "{app}\vyuk.exe"; Parameters: "--register-browser-host"; Flags: runhidden
Filename: "{app}\vyuk.exe"; Parameters: "--voice-setup"; Description: "{cm:LaunchProgram,VYUK}"; Flags: nowait postinstall skipifsilent

[Code]
var
  UninstallDataPage: TInputOptionWizardPage;
  UninstallDeleteData: Boolean;
  PrivacyPage: TOutputMsgMemoWizardPage;

procedure InitializeWizard();
begin
  PrivacyPage := CreateOutputMsgMemoPage(wpWelcome,
    'Your privacy, in one paragraph',
    'Read this before the licence - it is the plain-language version of what VYUK does with your data.',
    'The licence that follows is the legal text; this paragraph is what a normal person reads.',
    'Memory is stored on this device: settings, memories, notes ' +
    'and history live in VYUK''s data folder on this PC. In a cloud ' +
    'turn, memory facts go to the cloud brain with your words. By ' +
    'default, what leaves your PC for a cloud feature ' +
    'goes to Google: the Gemini cloud brain, Gmail, or Google ' +
    'Calendar. If you add your own provider key, use research, ' +
    'or send a message such as WhatsApp, that request goes to ' +
    'the provider, site, or service you chose instead. With the ' +
    'local brain, your voice is recognised on this PC and no audio or words go ' +
    'to a cloud brain to think. Sending mail or adding a calendar ' +
    'event always needs your approval first.');
end;

function GetFileSize(const FileName: String): Int64;
var
  Stream: TFileStream;
begin
  Result := 0;
  try
    Stream := TFileStream.Create(FileName, fmOpenRead or fmShareDenyNone);
    try
      Result := Stream.Size;
    finally
      Stream.Free;
    end;
  except
  end;
end;

function GetDirSize(const Dir: String): Int64;
var
  FindRec: TFindRec;
begin
  Result := 0;
  if not DirExists(Dir) then
    Exit;
  try
    if FindFirst(Dir + '\*', FindRec) then
    begin
      try
        repeat
          if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
          begin
            if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
            begin
              if (FindRec.Attributes and $400) = 0 then
                Result := Result + GetDirSize(Dir + '\' + FindRec.Name);
            end
            else
              Result := Result + GetFileSize(Dir + '\' + FindRec.Name);
          end;
        until not FindNext(FindRec);
      finally
        FindClose(FindRec);
      end;
    end;
  except
  end;
end;

function FormatDataSize(Bytes: Int64): String;
begin
  if Bytes >= 1024 * 1024 * 1024 then
    Result := Format('%.1f GB', [Bytes / (1024 * 1024 * 1024)])
  else if Bytes >= 1024 * 1024 then
    Result := Format('%.1f MB', [Bytes / (1024 * 1024)])
  else if Bytes >= 1024 then
    Result := Format('%.1f KB', [Bytes / 1024])
  else
    Result := IntToStr(Bytes) + ' bytes';
end;

function InitializeSetup(): Boolean;
var
  Drive, DirParam: String;
  FreeSpace, TotalSpace: Int64;
  NeedGB, HaveGB: String;
begin
  Result := True;
  DirParam := ExpandConstant('{param:DIR|}');
  Drive := '';
  if (Length(DirParam) >= 2) and (DirParam[1] = '\') and
     (DirParam[2] = '\') then
    Exit;
  if DirParam <> '' then
    Drive := ExtractFileDrive(DirParam);
  if (DirParam <> '') and (Drive = '') then
    Drive := ExtractFileDrive(ExpandConstant('{src}'));
  if Drive = '' then
    Drive := ExtractFileDrive(ExpandConstant('{userpf}'));
  if Drive = '' then
    Exit;
  if not GetSpaceOnDisk64(Drive, FreeSpace, TotalSpace) then
    Exit;
  if FreeSpace >= (3 * 1024 * 1024 * 1024) then
    Exit;
  Result := False;
  Log('VYUK setup stopped: less than 3 GB free on ' + Drive + '.');
  if WizardSilent() then
    Exit;
  NeedGB := '3 GB';
  HaveGB := Format('%.1f GB', [FreeSpace / (1024 * 1024 * 1024)]);
  MsgBox('VYUK needs ' + NeedGB + ' free on ' + Drive +
    ' to install, but only ' + HaveGB + ' is free there. ' +
    'Free up some space on ' + Drive + ' and run the installer ' +
    'again — nothing has been installed.',
    mbError, MB_OK);
end;

function RecordedDeleteChoice(): Boolean;
var
  Content: AnsiString;
  Paths: array[0..2] of String;
  I: Integer;
  SawDelete, SawKeep: Boolean;
begin
  Result := False;
  SawDelete := False;
  SawKeep := False;
  Paths[0] := ExpandConstant('{app}\data\lifecycle_v565.json');
  Paths[1] := ExpandConstant('{app}\_internal\data\lifecycle_v565.json');
  Paths[2] := ExpandConstant('{localappdata}\VYUK\lifecycle_v565.json');
  for I := 0 to 2 do
  begin
    if LoadStringFromFile(Paths[I], Content) then
    begin
      if (Pos(#10'  "uninstall_data_choice": "delete"', Content) > 0) or
         (Pos('{"uninstall_data_choice":"delete"', Content) > 0) then
        SawDelete := True;
      if (Pos(#10'  "uninstall_data_choice": "keep"', Content) > 0) or
         (Pos('{"uninstall_data_choice":"keep"', Content) > 0) then
        SawKeep := True;
    end;
  end;
  Result := SawDelete and not SawKeep;
end;

function InitializeUninstall(): Boolean;
var
  DataDir1, DataDir2, DataDir3: String;
  Size1, Size2, Size3, TotalSize: Int64;
  SizeText, LocationsText, LargestDir: String;
begin

  UninstallDeleteData := False;
  UninstallDataPage := nil;

  DataDir1 := ExpandConstant('{app}\data');
  DataDir2 := ExpandConstant('{app}\_internal\data');
  DataDir3 := ExpandConstant('{localappdata}\VYUK');
  Size1 := GetDirSize(DataDir1);
  Size2 := GetDirSize(DataDir2);
  Size3 := GetDirSize(DataDir3);
  TotalSize := Size1 + Size2 + Size3;
  SizeText := FormatDataSize(TotalSize);
  if (Size1 >= Size2) and (Size1 >= Size3) then
    LargestDir := DataDir1
  else if Size2 >= Size3 then
    LargestDir := DataDir2
  else
    LargestDir := DataDir3;
  LocationsText := '';
  if DirExists(DataDir1) then
    LocationsText := DataDir1;
  if DirExists(DataDir2) then
  begin
    if LocationsText <> '' then
      LocationsText := LocationsText + '; ';
    LocationsText := LocationsText + DataDir2;
  end;
  if DirExists(DataDir3) then
  begin
    if LocationsText <> '' then
      LocationsText := LocationsText + '; ';
    LocationsText := LocationsText + DataDir3;
  end;
  if LocationsText = '' then
    LocationsText := DataDir1;
  try
    UninstallDataPage := CreateInputOptionPage(
      wpWelcome,
      'Remove your VYUK data?',
      'VYUK stores your data separately from the program files.',
      'Your VYUK data (' + SizeText + ') lives in ' + LocationsText +
      '. Choose what happens to it when VYUK is removed. ' +
      'Keeping it means a later reinstall finds your history, ' +
      'settings and voices where you left them. Either way, ' +
      'saved provider keys in Windows Credential Manager and ' +
      'the VYUK browser extension stay - remove those in ' +
      'Windows Settings and in your browser.',
      True, False);
    UninstallDataPage.Add(
      'Keep my data (recommended) - ' + SizeText + ' total, largest in ' + LargestDir);
    UninstallDataPage.Add(
      'Delete my data - history, settings, voices, logs, downloaded models');
    UninstallDataPage.SelectedValueIndex := 0;
    if RecordedDeleteChoice() then
    begin
      UninstallDataPage.SelectedValueIndex := 1;
      UninstallDeleteData := True;
    end;
  except
    UninstallDataPage := nil;
    if RecordedDeleteChoice() then
      UninstallDeleteData := True;
  end;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then
    Exit;

  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
    'Software\Google\Chrome\NativeMessagingHosts\com.vyuk.browser_host');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
    'Software\Microsoft\Edge\NativeMessagingHosts\com.vyuk.browser_host');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
    'Software\Mozilla\NativeMessagingHosts\com.vyuk.browser_host');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\VYUK\BrowserHost');
  RegDeleteValue(HKEY_CURRENT_USER,
    'Software\Microsoft\Windows\CurrentVersion\Run', 'Nova');

  if UninstallDataPage <> nil then
    UninstallDeleteData := UninstallDataPage.SelectedValueIndex = 1;
  if not UninstallDeleteData then
    Exit;

  if not DelTree(ExpandConstant('{app}\data'), True, True, True) then
    Log('VYUK uninstall could not fully delete ' + ExpandConstant('{app}\data'));
  if not DelTree(ExpandConstant('{app}\_internal\data'), True, True, True) then
    Log('VYUK uninstall could not fully delete ' + ExpandConstant('{app}\_internal\data'));
  if not DelTree(ExpandConstant('{localappdata}\VYUK'), True, True, True) then
    Log('VYUK uninstall could not fully delete ' + ExpandConstant('{localappdata}\VYUK'));
  if FileExists(ExpandConstant('{app}\.env')) and
     not DeleteFile(ExpandConstant('{app}\.env')) then
    Log('VYUK uninstall could not delete ' + ExpandConstant('{app}\.env'));
  if FileExists(ExpandConstant('{app}\_internal\.env')) and
     not DeleteFile(ExpandConstant('{app}\_internal\.env')) then
    Log('VYUK uninstall could not delete ' + ExpandConstant('{app}\_internal\.env'));
  if DirExists(ExpandConstant('{app}\data')) or
     DirExists(ExpandConstant('{app}\_internal\data')) or
     DirExists(ExpandConstant('{localappdata}\VYUK')) or
     FileExists(ExpandConstant('{app}\.env')) or
     FileExists(ExpandConstant('{app}\_internal\.env')) then
  begin
    Log('VYUK uninstall left some VYUK data on this PC.');
    if not UninstallSilent() then
      MsgBox('Some VYUK data could not be deleted and is still on ' +
        'this PC. Close VYUK if it is running, then delete the ' +
        'VYUK data folders named in the uninstall log by hand.',
        mbError, MB_OK);
  end;
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\NovaAI');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\VYUK');
end;
