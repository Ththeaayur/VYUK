; VYUK installer — Wave 10 (v5.65) Leaf 1, PJ-61.
;
; Inno Setup 6 script (requires Inno Setup 6.3 or later; Inno 5
; cannot run the uninstall [Code] below). Compiles on Windows
; only — see WINDOWS_BUILD_CHECKLIST.md. This VM cannot compile
; it and no .exe is claimed from it.
;
; Wizard flow (Aura-matched intent: deep blue/teal art + colours):
;   branded Welcome (wizard_image.bmp) -> licence (EULA.txt)
;   -> Installing progress -> Finished with "Launch VYUK".
; Dir, program-group and Ready pages are disabled: this is a
; per-user, one-screen-then-progress install, not a questionnaire.
; The Finished page stays, because done-and-launch is the point.
;
; Version: AppVersion 1.0.0 tracks core/version.py VERSION (Gate B
; correction: the ISS number had drifted to 5.65.0 while the
; runtime moved on; the runtime version itself was not changed).
;
; Paths are relative to this script's directory (installer/), so
; "..\" is the tree root. The frozen exe is the ONLY input that
; does not exist before the freeze step (dist\vyuk\vyuk.exe +
; dist\vyuk\_internal\* are produced by installer\vyuk.spec);
; every other Source below must already exist in the tree, and
; the test suite (test_v565_leaf1.py) verifies that.
;
; Deliberately absent:
; * [UninstallDelete] for data/ — user data is NEVER deleted by
;   a blanket directive. PF-24: the uninstaller asks (custom
;   page, [Code] below) and deletes data/ only on the explicit
;   delete-my-data choice. The default is keep.
; * Any Source under data/ — user data is created by the app at
;   first run and is never shipped inside the installer.
;
; Commercial Phase 2 (2026-12-03) — unsigned installer:
; VYUK ships unsigned (a code-signing certificate costs
; ~$200-500/year; VYUK is $0, so there is no certificate).
; Windows SmartScreen therefore shows "Unknown publisher" and
; the "Windows protected your PC" dialog when the installer is
; first run. InfoBeforeFile below shows installer\
; smartscreen-note.txt (canonical copy: core/install_polish.py
; smartscreen_note_text()) before installing, so the user meets
; the explanation before the dialog, not after it. The note is
; also shipped in {app} so it can be re-read after install.
; The file is NOT in [Files] as a freeze output — it is a tree
; file, verified by the test suite like LICENSE/EULA.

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
; Wave 4c (W-73) — the floor: Windows 10 1809 (build 17763), the
; Qt6 / PySide6 >= 6.6.0 floor. Inno refuses honestly on anything
; older ("This program requires Windows 10 version 1809 or
; later") instead of installing an app whose GUI framework
; cannot run there. The installer plan's checklist says
; "Windows 10 or 11, 64-bit" — 1809 is the oldest Windows 10
; that floor covers; Windows 11 is any 10.0.22000+.
MinVersion=10.0.17763
; Wave 4c (W-73) — 1 GB reserved as a backstop behind the
; InitializeSetup check below (3 GB free required). The check
; speaks with actual numbers; this reserves the space so Inno
; itself refuses when the drive cannot hold the app at all.
ExtraDiskSpaceRequired=1073741824
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=VYUK

[Messages]
; Phase 19 item 3 (D6): the installer finish page carries the one
; line, and the [Run] postinstall entry auto-launches straight into
; voice setup mode — the app speaks the same line on first launch
; (core/setup_voice.py INSTALLER_FINISH_LINE).
FinishedLabel=Setup has finished installing VYUK on your computer. VYUK is installed — it will talk you through setup when it opens.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Frozen app (produced by installer\vyuk.spec — see the header
; note: the only inputs that do not pre-exist in the tree).
Source: "..\dist\vyuk\vyuk.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\vyuk\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
; The bundled local-model pack is resolved at {app}\assets by the
; frozen runtime; the spec stages this folder at the bundle root.
Source: "..\dist\vyuk\assets\*"; DestDir: "{app}\assets"; Flags: ignoreversion recursesubdirs createallsubdirs
; Install integrity manifest + signature (from the spec datas
; output — Gate B, WIR-07 — so the packaged app can verify
; itself against core/integrity.py).
Source: "..\dist\vyuk\install_manifest.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\vyuk\install_manifest.json.sig"; DestDir: "{app}"; Flags: ignoreversion
; Shipped documents (tree files, verified by the test suite).
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\EULA.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion
; Commercial Phase 2: the SmartScreen note, so it can be re-read
; after install (it is also shown before installing via
; InfoBeforeFile above).
Source: "smartscreen-note.txt"; DestDir: "{app}"; Flags: ignoreversion
; Browser extension + native host (commercial Phase 3,
; extension-first). The frozen bundle stages browser_extension/
; via installer\vyuk.spec, so these sources exist after the
; freeze step. The host manifest JSON itself
; (com.vyuk.browser_host.json) is written by VYUK on first start
; (register_browser_host, re-run every start) - or by the
; post-install [Run] entry below - so it is not a Source here.
; The store/ submission docs ride along as documentation.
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
; Native-messaging host registration (Phase 3): Chrome and Edge
; read these keys to find the host manifest, which names
; host_launcher.exe and the extension id(s) in allowed_origins.
; The manifest file itself is written by VYUK on first start
; (and by the post-install run below); the keys are written here
; at install so a first start never has to guess where they go.
; Uninstall removes them (see CurUninstallStepChanged below).
Root: HKCU; Subkey: "Software\Google\Chrome\NativeMessagingHosts\com.vyuk.browser_host"; ValueType: string; ValueName: ""; ValueData: "{app}\browser_extension\com.vyuk.browser_host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Edge\NativeMessagingHosts\com.vyuk.browser_host"; ValueType: string; ValueName: ""; ValueData: "{app}\browser_extension\com.vyuk.browser_host.json"; Flags: uninsdeletekey

[Icons]
Name: "{group}\VYUK"; Filename: "{app}\vyuk.exe"
Name: "{group}\Uninstall VYUK"; Filename: "{uninstallexe}"
Name: "{autodesktop}\VYUK"; Filename: "{app}\vyuk.exe"; Tasks: desktopicon
; Phase 19 item 11 (D2): right-click "Send to VYUK". A shortcut in
; the user's SendTo folder makes Explorer offer VYUK for any file;
; the path arrives as a command-line argument (see main.py) and
; becomes the current-file context. Inno removes [Icons] entries
; on uninstall, so the shortcut leaves with the app.
Name: "{usersendto}\VYUK"; Filename: "{app}\vyuk.exe"

[Run]
; Wave 4c (W-74): the postinstall launch really does auto-launch
; straight into voice setup mode now — the --voice-setup flag
; (main.py) opens onboarding with the voice driver speaking
; ("Let's set you up by voice") instead of the silent wizard.
; The Finished page's line above says the same thing, and the
; mode's code lives in core/setup_voice.py.
Filename: "{app}\vyuk.exe"; Parameters: "--voice-setup"; Description: "{cm:LaunchProgram,VYUK}"; Flags: nowait postinstall skipifsilent
; Register the browser host at install (Phase 3): writes the
; host manifest (allowed_origins) + PythonPath key so the
; extension can connect on first run without waiting for a
; VYUK start to do it. Hidden, best-effort - a failure here
; never fails the install; VYUK re-registers on every start.
Filename: "{app}\vyuk.exe"; Parameters: "--register-browser-host"; Flags: runhidden skipifsilent

[Code]
var
  UninstallDataPage: TInputOptionWizardPage;
  UninstallDeleteData: Boolean;
  PrivacyPage: TOutputMsgMemoWizardPage;

{ Phase 1 (I2, installer half) — the one-paragraph privacy
  summary, on its own page immediately before the licence page.
  Mechanism: Inno has no "text above the licence" property, and
  the one InfoBeforeFile slot is already the SmartScreen note
  (whose wording is canonical in core/install_polish.py), so the
  summary is a custom page created after wpWelcome — the page
  the user sees right before the licence. CreateOutputMsgMemoPage
  is the Inno 6 API for a read-only text page, and a page created
  after wpWelcome sorts before wpLicense. The paragraph is
  composed only from core/privacy_copy.py (PRIVACY_PROMISE /
  FEATURE_CARD_PRIVATE) and PRIVACY.md's short version — no new
  privacy claim is invented here, and EULA.txt is untouched.
  Note: the strings below are plain ASCII on purpose. This file
  is UTF-8 without a BOM, and Inno reads a BOM-less script as
  ANSI — a non-ASCII dash in a string literal could render as
  mojibake, while the existing non-ASCII bytes are comments
  only. If the file ever gains a UTF-8 BOM, the hyphens here
  can become em-dashes. }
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

{ Phase 1 (H1) — the size of the data the keep/delete choice
  applies to, computed at uninstall time. Recursive walk,
  best-effort: a missing directory counts as 0, an unreadable
  file counts as 0 (the except swallows it and keeps whatever
  was counted so far), and a reparse point (junction/symlink,
  attribute $400) is never followed, so a loop can never hang
  the uninstaller. TFindRec has no Size field in Inno Setup
  (Name and Attributes only), so a file's size is read with a
  TFileStream, which also returns 0 for a locked file. }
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

{ Wave 4c (W-73) — the disk-space refusal. The slim installer
  needs ~3 GB free on the install drive (installer plan B2:
  the installer + the extracted app + Whisper + first-run room).
  Inno's ExtraDiskSpaceRequired above is the backstop; this
  check is the honest message: it names the drive, the space
  VYUK needs, and the space actually free — "you need 3 GB
  free, you have 1.2 GB" — instead of a bare failure. Silent
  installs cannot answer a dialog, so a silent run fails
  without one (False, no message box); an interactive run
  shows the message and refuses. GetSpaceOnDisk64 is Inno 6;
  the 3 GB figure is the plan's, not a guess. }
function InitializeSetup(): Boolean;
var
  Drive: String;
  FreeSpace, TotalSpace: Int64;
  NeedGB, HaveGB: String;
begin
  Result := True;
  { The app constant is NOT initialized yet inside InitializeSetup -
    expanding it raises "An attempt was made to expand the 'app'
    constant before it was initialized" and the installer dies
    before showing anything (seen on a real PC, 2026-12-07, run
    #18 installer). The install dir is fixed anyway: DefaultDirName
    is userpf\VYUK and the directory page is disabled, so the
    install drive is always the userpf drive. userpf is a
    system-folder constant, so it expands fine here. }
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
  { InitializeUninstall is a Boolean event function: True lets
    the uninstall proceed, False aborts it. This page only asks
    a question, so it always proceeds. }
  { PF-24: ask, don't assume. Default is KEEP (index 0); data is
    deleted only if the user explicitly picks index 1 below.
    The page creation is guarded: if this Inno build's uninstall
    wizard ever refuses the page, the uninstall still proceeds
    and the safe default (keep) holds — data is never deleted
    without an explicit choice. Windows validation of the page
    rendering is owed (see WINDOWS_BUILD_CHECKLIST.md). }
  UninstallDeleteData := False;
  UninstallDataPage := nil;
  { Phase 1 (H1): weigh the three DelTree locations in
    CurUninstallStepChanged below, so the page can say how big
    the data is and where it lives. The Keep option names the
    size and the location holding the most data; the SubCaption
    names every location that actually exists. A location that
    does not exist is not listed. }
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
  { Phase 3: remove the browser-host registration. The
    Registry entries above carry uninsdeletekey, but the
    VYUK-side key (HKCU\Software\VYUK\BrowserHost, written by
    register_browser_host on every start) has no installer
    entry - delete it here, and delete the Chrome/Edge keys
    outright in case an older installer wrote them without
    the flag. Registry deletes are best-effort: a missing key
    is not an error. }
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
    'Software\Google\Chrome\NativeMessagingHosts\com.vyuk.browser_host');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
    'Software\Microsoft\Edge\NativeMessagingHosts\com.vyuk.browser_host');
  RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\VYUK\BrowserHost');
  { Read the choice only if the page actually exists; a missing
    page means no explicit delete choice was ever made. }
  if UninstallDataPage <> nil then
  begin
    if UninstallDataPage.SelectedValueIndex = 1 then
      UninstallDeleteData := True;
  end;
  if not UninstallDeleteData then
    Exit;
  { Explicit delete choice only. Two locations, because the
    frozen layout resolves the app's data dir under _internal
    (core/config.py builds DATA_DIR from the frozen module's
    location), while a source-style install keeps data/ beside
    the exe. Both are user data; neither is a program file.
    The third location is forward-looking (10b #9): the Tier 3
    DATA_DIR frozen fix moves the data dir to
    %LOCALAPPDATA%\VYUK\data — until that fix lands the
    directory does not exist and this DelTree is a no-op. }
  DelTree(ExpandConstant('{app}\data'), True, True, True);
  DelTree(ExpandConstant('{app}\_internal\data'), True, True, True);
  DelTree(ExpandConstant('{localappdata}\VYUK'), True, True, True);
end;
