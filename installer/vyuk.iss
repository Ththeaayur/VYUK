[Setup]
AppId={{372B5186-6FF8-481E-A5FA-EEF593A5BC5F}
AppName=VYUK
AppVersion=1.0.0
AppVerName=VYUK 1.0.0
AppPublisher=NovaAI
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
Source: "..\dist\vyuk\browser_extension\manifest.json"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\background.js"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\observe.js"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\act.js"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\popup.html"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\popup.js"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\host_launcher.exe"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\host_launcher.README.md"; DestDir: "{app}\browser_extension"; Flags: ignoreversion
Source: "..\dist\vyuk\browser_extension\store\*"; DestDir: "{app}\browser_extension\store"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
Root: HKCU; Subkey: "Software\Google\Chrome\NativeMessagingHosts\com.vyuk.browser_host"; ValueType: string; ValueName: ""; ValueData: "{app}\browser_extension\com.vyuk.browser_host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Edge\NativeMessagingHosts\com.vyuk.browser_host"; ValueType: string; ValueName: ""; ValueData: "{app}\browser_extension\com.vyuk.browser_host.json"; Flags: uninsdeletekey

[Icons]
Name: "{group}\VYUK"; Filename: "{app}\vyuk.exe"
Name: "{group}\Uninstall VYUK"; Filename: "{uninstallexe}"
Name: "{autodesktop}\VYUK"; Filename: "{app}\vyuk.exe"; Tasks: desktopicon
Name: "{usersendto}\VYUK"; Filename: "{app}\vyuk.exe"

[Run]
Filename: "{app}\vyuk.exe"; Parameters: "--voice-setup"; Description: "{cm:LaunchProgram,VYUK}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\vyuk.exe"; Parameters: "--register-browser-host"; Flags: runhidden skipifsilent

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
    'Your memory stays on your device: settings, memories, notes ' +
    'and history live in VYUK''s data folder on this PC and nowhere ' +
    'else. What leaves your PC goes to Google, and only to Google; ' +
    'and only when you use a cloud feature you chose: the Gemini ' +
    'cloud brain, Gmail, or Google Calendar. With the local brain, ' +
    'your voice is recognised on this PC and no audio or words go ' +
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

function FormatGBSize(Bytes: Int64): String;
begin
  Result := Format('%.1f GB', [Bytes / (1024 * 1024 * 1024)]);
end;

function InitializeSetup(): Boolean;
var
  Drive: String;
  FreeSpace, TotalSpace: Int64;
  NeedGB, HaveGB: String;
begin
  Result := True;
  Drive := ExtractFileDrive(ExpandConstant('{userpf}'));
  if Drive = '' then
    Exit;
  if not GetSpaceOnDisk64(Drive, FreeSpace, TotalSpace) then
    Exit;
  if FreeSpace >= (3 * 1024 * 1024 * 1024) then
    Exit;
  Result := False;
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
  SizeText := FormatGBSize(TotalSize);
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
      'settings and voices where you left them.',
      True, False);
    UninstallDataPage.Add(
      'Keep my data (recommended) - ' + SizeText + ' in ' + LargestDir);
    UninstallDataPage.Add(
      'Delete my data - history, settings, voices, logs, downloaded models');
    UninstallDataPage.SelectedValueIndex := 0;
  except
    UninstallDataPage := nil;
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
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\VYUK\BrowserHost');

  if UninstallDataPage <> nil then
  begin
    if UninstallDataPage.SelectedValueIndex = 1 then
      UninstallDeleteData := True;
  end;
  if not UninstallDeleteData then
    Exit;

  DelTree(ExpandConstant('{app}\data'), True, True, True);
  DelTree(ExpandConstant('{app}\_internal\data'), True, True, True);
  DelTree(ExpandConstant('{localappdata}\VYUK'), True, True, True);
end;
