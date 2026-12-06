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
; Version: AppVersion 6.3.0 tracks core/version.py VERSION (Gate B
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
AppVersion=6.3.0
AppVerName=VYUK 6.3.0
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
OutputBaseFilename=VYUK-Setup-6.3.0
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
  FreeSpace: Int64;
  NeedGB, HaveGB: String;
begin
  Result := True;
  Drive := ExtractFileDrive(ExpandConstant('{app}'));
  if Drive = '' then
    Drive := ExtractFileDrive(ExpandConstant('{pf}'));
  if Drive = '' then
    Exit;
  if not GetSpaceOnDisk64(Drive, FreeSpace, nil) then
    Exit;
  if FreeSpace >= (3 * 1024 * 1024 * 1024) then
    Exit;
  Result := False;
  if WizardSilent() then
    Exit;
  NeedGB := '3 GB';
  HaveGB := FormatFloat('0.0', FreeSpace / (1024 * 1024 * 1024)) + ' GB';
  MsgBox('VYUK needs ' + NeedGB + ' free on ' + Drive +
    ' to install, but only ' + HaveGB + ' is free there. ' +
    'Free up some space on ' + Drive + ' and run the installer ' +
    'again — nothing has been installed.',
    mbError, MB_OK);
end;

function InitializeUninstall(): Boolean;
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
  try
    UninstallDataPage := CreateInputOptionPage(
      wpWelcome,
      'Remove your VYUK data?',
      'VYUK stores your data separately from the program files.',
      'Choose what happens to your data when VYUK is removed. ' +
      'Keeping it means a later reinstall finds your history, ' +
      'settings and voices where you left them.',
      True, False);
    UninstallDataPage.Add(
      'Keep my data (recommended)');
    UninstallDataPage.Add(
      'Delete my data (history, settings, voices, logs)');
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
