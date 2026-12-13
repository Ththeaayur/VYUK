# VYUK Windows build checklist — 1.0.0 Slim release

> HISTORY NOTE — This file began as a Wave 10 (v5.92) record, was
> rewritten 2026-12-06 for the Phase 1 Slim release (then 6.3.0), and
> refreshed 2026-12-13 to current truth after the pre-build debug.
> Version 6.3.0 was renamed 1.0.0 on 2026-12-07. Kokoro is staged and
> bundled (first-experience decision); the old "Kokoro NOT staged" and
> "~800 MB target" lines are gone because both stopped being true.

## Status: builds run on GitHub Actions — read this first

**The installer is built by `.github/workflows/build-installer.yml` on a
Windows runner.** Inno Setup compiles on Windows only; this Linux VM
cannot produce `VYUK-Setup-1.0.0.exe`, embed the DPI manifest, or
validate the frozen exe. Everything below is the exact procedure the
workflow runs (and the manual equivalent for a Windows box), plus the
validation still owed on real Windows.

Measured state: build #40 went green 2026-12-10 — installer **1010 MB**,
frozen app **1.14 GB** — and its asset sits on the **draft** GitHub
Release `v1.0.0`, unpublished per D-INST-10 (wait for Google
verification before any public release). Build #40 is superseded; the
next build (#41) carries the full-app debug batches and the pre-build
debug fixes.

**Build #41 gate:** the bundled-Python staging step is not in the
workflow yet (it lands through the owner's Chrome — the GitHub App
token cannot write workflow files). Four `installer/runtime_manifest.json`
entries for `_internal/python/*` are `pending-staging` and the manifest
gate fails by design until that step lands. Do not dispatch #41 before
it, and do not delete the entries to make the gate pass. Expected
installer size with bundled Python: ~1019–1021 MB. Playwright stays
(owner decision 2026-12-12 — it is the one browser engine; slim later
via download-on-first-use if size must come down).

Product version is **1.0.0** (`installer/vyuk.iss` AppVersion 1.0.0,
tracking `core/version.py` VERSION). Slim-only per D-INST-01: Whisper
and Kokoro are staged; GGUF/Piper/Vosk are NOT staged — they stream on
first run / on demand (§1b).

A green run is not proof the app works. The V-01–V-08 items (§5) and
the build field check on the owner's real PC are still owed; nothing
counts as done until the exact installed build shows the behaviour.

## 0. Prerequisites (Windows box)

- Windows 10 or 11, 64-bit.
- Python 3.12 (the tree's runtime; `python --version` must agree).
- The tree's runtime dependencies: from the tree root,
  `pip install -r requirements.txt`.
- PyInstaller, build tool only — **PINNED: 6.22.3**:
  `pip install pyinstaller==6.22.3`. Do NOT add PyInstaller to
  requirements.txt: it is not a product dependency, it is the freezer.
  Re-confirm the pin matches the workflow's "Install dependencies +
  PyInstaller" step before a manual build.
- Inno Setup 6 from jrsoftware.org (Inno 5 cannot run the uninstall
  `[Code]` in vyuk.iss) — **PINNED: 6.7.1** (Chocolatey package
  `innosetup` 6.7.1, satisfying the `.iss` requirement of Inno Setup
  6.3 or later): `choco install innosetup --version=6.7.1 -y`. Note the
  install path of `ISCC.exe` (usually
  `C:\Program Files (x86)\Inno Setup 6\ISCC.exe`).
- `mt.exe` from the Windows SDK or Visual Studio Build Tools, on PATH
  (needed for step 3b). If `where mt.exe` finds nothing, stop and
  install the SDK — do not skip the DPI embed.

## 1. Stage the tree (folder name matters) + stage the bundled pack

### 1a. Stage the tree

The tree folder itself must be named `voice_assistant` inside the
build dir, because main.py imports `voice_assistant.core` /
`voice_assistant.gui` and vyuk.spec resolves that package from the
build dir (see the spec header). Copy, do not move, the shipped tree:

```bat
mkdir C:\vyuk-build
xcopy /E /I <shipped-tree> C:\vyuk-build\voice_assistant
cd C:\vyuk-build\voice_assistant
```

Confirm `installer\vyuk.iss`, `installer\vyuk.spec`,
`installer\vyuk.exe.manifest`, `installer\dpi_gate.py` and
`installer\wizard_image.bmp` / `installer\wizard_small.bmp` are all
present before continuing.

### 1b. Stage Whisper + Kokoro + Tesseract (Slim)

The freeze bundles whatever sits under `assets/` — the tree as checked
out carries only the OCR tessdata there (~5 MB), NOT the ears or the
voice. The workflow stages, in order:

- **Whisper** ("Stage Whisper (slim installer)"): the faster-whisper
  `small` snapshot into `assets\whisper/` — five files from Hugging
  Face repo `Systran/faster-whisper-small`:

  ```
  assets/whisper/model.bin              (~484 MB; 483,546,902 B)
  assets/whisper/config.json
  assets/whisper/preprocessor_config.json
  assets/whisper/tokenizer.json
  assets/whisper/vocabulary.txt
  ```

  Then gate it — the freeze must NOT proceed without Whisper:

  ```bat
  python installer\check_lite_pack.py --whisper-only --require --verify-sha
  ```

  `--verify-sha` checks `model.bin` against the SHA-256 pin in
  `core/voice/local_assets_whisper.py` (`WHISPER_MODEL_SHA256`).

- **Kokoro** ("Stage Kokoro (first impression)"): the speaking voice
  ships in the installer so the first experience works offline:

  ```
  assets/voices/kokoro/kokoro-v1.0.onnx  (~310 MB)
  assets/voices/kokoro/voices-v1.0.bin   (~27 MB)
  ```

  Gated by `check_lite_pack.py --kokoro-only --require --verify-sha`
  against the pins in `core/voice/local_assets_kokoro.py`.

- **Tesseract** ("Stage Tesseract (OCR engine)"): the portable OCR
  build into `assets\ocr\` (exe + DLLs; tessdata already in-repo).
  The Tesseract installer is NSIS, not Inno Setup — the workflow
  extracts it with 7z and verifies the result.

- **Bundled Python (pending)**: the embeddable Python 3.12 zip into
  `assets\python\`, staged by the spec to `_internal\python\` so the
  frozen fix-a-bug proof chains can run reproduce scripts. The
  workflow fetch step has not landed yet (owner-Chrome edit); the
  manifest entries are `pending-staging` and fail the gate until it
  does. The staging must delete `python312._pth` — isolated mode
  would break the import path — and prove
  `python.exe -c "import sys, unittest"` runs.

**NOT staged for Slim — never put these under `assets/`:**

```
assets/models/Qwen3-1.7B-Q4_K_M.gguf   (~1.1 GB, Lite tier) — NOT staged
assets/voices/en_US-amy-medium.onnx    (~63 MB, Piper fallback) — NOT staged
assets/voices/en_US-amy-medium.onnx.json (Piper config) — NOT staged
assets/voices/vosk/                    (~71 MB extracted) — NOT staged
```

They stream on first run / on demand: voices + Vosk first, GGUF only
on quota exhaustion / local-only. The GGUF's presence under `assets/`
means the Slim shape regressed to blanket staging — the manifest
forbids it and the verify step fails the build. Balanced (2.5 GB) and
Quality (5 GB) brains are NEVER staged here — they download on first
run (see `core/install_polish.py`).

## 2. OAuth codes check, then Freeze (PyInstaller)

### 2a. OAuth codes (before the freeze, on the build machine only)

```bat
set GEMINI_OAUTH_CLIENT_ID=<from the build machine's secret store>
set GEMINI_OAUTH_CLIENT_SECRET=<from the build machine's secret store>
set VYUK_REQUIRE_OAUTH_CODES=1
python installer\check_oauth_codes.py --require
```

The freeze (`installer/vyuk.spec`) reads those two variables and writes
them into the frozen bundle as `_internal/vyuk_oauth_codes.json`
(`core/packaged_oauth.py` reads it at runtime). With
`VYUK_REQUIRE_OAUTH_CODES=1` the freeze FAILS loudly when either code
is missing — a release without them ships a dead "Continue with
Google" button. The generated file (`installer/vyuk_oauth_codes.json`)
is gitignored; the codes are never committed and never go in a
developer's `.env`. In CI they come from the GitHub secrets
`GEMINI_OAUTH_CLIENT_ID` / `GEMINI_OAUTH_CLIENT_SECRET`.

### 2b. Freeze

From the tree root (`C:\vyuk-build\voice_assistant`):

```bat
set VYUK_REQUIRE_WHISPER=1
pyinstaller --noconfirm --clean installer\vyuk.spec
```

`VYUK_REQUIRE_WHISPER=1` is REQUIRED on the Freeze step: with it, a
missing Whisper snapshot fails the freeze loudly instead of degrading
to a printed warning. NEVER SHIP the thin shape (frozen app + OCR
only, no Whisper) that makes the first voice command depend on a
~484 MB first-run download.

Expected output: `dist\vyuk\vyuk.exe`, `dist\vyuk\_internal\` (code,
`gui\assets\`, `plugins\` with `plugins_hashes.json` + `.sig`), and
the staged `assets\` + `browser_extension\`. PyInstaller 6 layout:
every datas entry lands under `dist\vyuk\_internal\<dest>`; right
after the freeze the workflow's "Relayout frozen bundle" step moves
`_internal\assets` and `_internal\browser_extension` out to the dist
root (and copies `install_manifest.json(.sig)` there for `vyuk.iss`),
because the runtime and the installer expect them beside `vyuk.exe`.
If you freeze by hand, do those moves yourself before the installer
compile. If the freeze fails on imports, the usual cause is the
staging name in step 1a — the folder must literally be
`voice_assistant`.

## 3. DPI gate on the loose manifest, then embed + gate the exe

### 3a. DPI gate on the loose manifest (must PASS)

```bat
python installer\dpi_gate.py installer\vyuk.exe.manifest
```

Expected: `PASS: ... declares <dpiAwareness>PerMonitorV2</dpiAwareness>`.
A FAIL here stops the build.

### 3b. Embed the manifest, then gate the exe (both must PASS)

PyInstaller does not embed this manifest, so embed it explicitly:

```bat
mt.exe -manifest installer\vyuk.exe.manifest -outputresource:dist\vyuk\vyuk.exe;#1
python installer\dpi_gate.py --exe dist\vyuk\vyuk.exe
```

Expected: `PASS: embedded manifest in dist\vyuk\vyuk.exe declares
<dpiAwareness>PerMonitorV2</dpiAwareness>`. The `--exe` check is
Windows-only by design. If mt.exe is missing, the gate FAILs naming
mt.exe — that is a stop, not a skip.

## 4. Verify the frozen bundle, compile, size-report, draft Release

### 4a. Verify the frozen bundle (manifest gate — must PASS)

`installer/runtime_manifest.json` is the single manifest of every
required runtime file in the frozen bundle; the workflow's verify step
reads it and fails the build on any missing / short / wrong-hash file,
naming every failure. It runs AFTER relayout (manifest paths
`assets/...` and `browser_extension/...` exist at the dist root only
then). The GGUF is a forbidden entry: its presence fails the build.
The four `_internal/python/*` entries are `pending-staging` until the
bundled-Python workflow step lands — the gate failing on exactly
those four is expected today and is the #41 dispatch gate.

### 4b. Compile the installer

From the tree root:

```bat
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\vyuk.iss
```

Expected output: `installer\Output\VYUK-Setup-1.0.0.exe`. Inno
resolves the script's relative paths from the script's own directory.
If ISCC reports a missing file, the missing input is real: do not
stub it — the freeze (step 2b) or the staging (step 1) is wrong. The
`.iss` carries no prose comments (owner rule) and its privacy copy
must stay aligned with `core/privacy_copy.py`.

Size gate (workflow): the build FAILS if the installer reaches
**2 GiB** (2,147,483,648 B, the GitHub Releases per-asset cap).
Measured: 1010 MB at build #40; ~1019–1021 MB expected with bundled
Python. There is no ~800 MB target anymore — Whisper + Kokoro +
Playwright are deliberate. If the gate trips, do not silently ship an
installer that cannot be attached to a GitHub release.

Disk figure: `InitializeSetup()` in `installer/vyuk.iss` refuses
below **3 GiB free**, with a 1 GiB `ExtraDiskSpaceRequired` backstop.
Do not lower it below 3 GiB without measured proof, and do not raise
it without a measured reason.

### 4c. Size reporting

Print both sizes in the run log and record them with the run ID —
measured, not estimated (V-02, §5):

```powershell
(Get-Item dist\vyuk -Recurse -File | Measure-Object -Property Length -Sum).Sum
(Get-Item installer\Output\VYUK-Setup-1.0.0.exe).Length
```

Last measured (build #40, 2026-12-10): installer 1010 MB, frozen app
1.14 GB. Quote those as build #40's numbers, not as the current
build's.

### 4d. Release — DRAFT ONLY

The workflow uploads the installer and frozen app as artifacts and
attaches the installer to the GitHub Release `v1.0.0` — **as a draft,
never published**. Per D-INST-10 (wait for Google verification before
any public release): do NOT publish it, do NOT mark it latest, and do
NOT link it publicly until Google verification passes. The draft
exists so the private beta (100 test users) has an asset to point at.

## 5. Release verification — V-01–V-08

Record the result per item: pass / fail (with the failure) / not run.
None of these is done until it passes on real Windows with the exact
build under test.

| # | Check | What passes |
|---|---|---|
| V-01 | Green end-to-end workflow run of the Slim shape | Run green; artifact exists; size recorded and any jump from the last build explained. |
| V-02 | Installer size + frozen-app size recorded (measured) | Numbers in the run log with the run ID. |
| V-03 | Non-admin install | Installs to `{userpf}\VYUK`, no admin prompt, app launches, no HKLM writes. |
| V-04 | Nearly-full disk (installer) | Refusal read aloud with numbers; no partial install left behind. |
| V-05 | Win 10 + Win 11 installs | Both install and launch; Win 10 1809 floor refuses older Windows honestly. |
| V-06 | ARM64 install | Result **recorded, not guessed**: installs under emulation and runs (with timings), or refuses with a clear sentence. |
| V-07 | Interrupted download + resume | Kill the installer download midway → resume completes → installs. Kill a first-run model download midway → `.part` resume completes → integrity check passes. |
| V-08 | Reinstall / upgrade over old | Same AppId in-place upgrade; data preserved by default; no duplicate shortcuts; old version's settings survive. |

## 6. Windows-box procedure for V-01–V-08

Environment matrix: 1280 × 1920 · 100% / 125% / 200% scaling · Dark /
Light · fresh install + existing install · Windows 10 + Windows 11.

**V-01 — Green end-to-end workflow run.** Dispatch the workflow only
after the bundled-Python staging step is in it (the manifest gate
fails by design before that). A green run alone is not proof — V-03 /
V-05 must also pass on the artifact it produced, and the field check
(bugs, voice chain, Home dock) runs on the same build.

**V-02 — Sizes recorded.** Take the two numbers from §4c and write
them down with units and run ID.

**V-03 — Non-admin install.** On a non-admin account: run
`VYUK-Setup-1.0.0.exe`. It must install to `{userpf}\VYUK` with no
admin prompt and the app must launch. Confirm the wizard flow:
branded Welcome → licence (EULA) → Installing progress → Finished
with "Launch VYUK" checked; launch from the Finished page, then again
from the Start Menu entry; bundled fonts must render (Sora, not a
fallback — a fallback means `gui\assets\` landed in the wrong frozen
location). SmartScreen: there is deliberately NO signing step yet, so
Windows shows "Unknown publisher" / "Windows protected your PC". The
installer explains it before installing
(`InfoBeforeFile=smartscreen-note.txt`, canonical copy in
`core/install_polish.py: smartscreen_note_text()`) — confirm the note
page appears and its steps match the actual dialog ("More info" →
"Run anyway").

**V-04 — Nearly-full disk (installer).** Fill the disk so ~1.2 GB
free remains, then run the installer. The refusal must be read aloud
with numbers (the 3 GiB figure, §4b) and no partial install left
behind.

**V-05 — Win 10 + Win 11 installs.** Install and launch on both.
DPI: move the window between 100% and 125% (then 150%) displays, or
change scaling and relaunch; text must stay crisp and unclipped at
100/125/200% — bitmap stretching means the manifest embed (§3b) did
not take. Fresh install must NOT contain a pre-filled `data\` (user
data is created by the app at first run). Plugins: the two shipped
plugins must load and hash verification must pass. Single instance:
launching a second copy must point at the running one, not start a
second app. Closing the main window quits the app (deliberate
behaviour) and teardown must complete. Win 10 1809 floor:
`MinVersion=10.0.17763` in `vyuk.iss` refuses older Windows — confirm
the refusal is honest on an older build.

**V-06 — ARM64 install.** Record the result, do not guess.
`x64compatible` permits install under emulation; no ARM run exists
yet. Do not block the release on ARM, but do not claim a result
without a run.

**V-07 — Interrupted download + resume.** (a) Installer download.
(b) First-run model download with `.part` resume + integrity check.
Record both halves separately; a pass on (a) alone is not a V-07
pass.

**V-08 — Reinstall / upgrade over old + uninstall-and-inspect.**
Install an older VYUK, then install 1.0.0 over it: same AppId
in-place upgrade, data preserved by default, no duplicate shortcuts,
settings survive. Then uninstall-and-inspect (both branches, scratch
account): the data-choice page MUST appear before progress, offering
"Keep my data (recommended)" (default) and "Delete my data". If the
page does not render on this Inno version, stop and report it. Keep
branch: data directory intact, program files gone. Delete branch:
both data locations gone. Reinstall after a keep-uninstall finds the
kept data; after a delete-uninstall it is a clean first run.

## Validation still owed on a Windows box (nothing below is done)

- [ ] Bundled-Python workflow staging lands; manifest Python entries
      flip to verified; build #41 dispatched and green (V-01).
- [ ] Sizes recorded for #41 (V-02).
- [ ] V-03 non-admin install; V-04 disk-full refusal read aloud.
- [ ] V-05 Win 10 + Win 11 installs; DPI crispness at 125% / 150% / 200%.
- [ ] V-06 ARM64 result recorded (not guessed).
- [ ] V-07 interrupted download + resume, both halves.
- [ ] V-08 reinstall/upgrade + uninstall keep/delete branches.
- [ ] Field check on #41: the known bug list, the exact build-a-game
      voice command end to end (bundled Python run step), Home dock.
- [ ] SmartScreen note page renders; steps match the real dialog.
- [ ] Pinned PyInstaller 6.22.3 / Inno Setup 6.7.1 re-confirmed
      against the workflow before a manual build.

## Not done / not this checklist (kept so it is not mistaken for done)

- Code-signing the exe and installer: nothing is signed; SmartScreen
  friction stands until a signing identity exists.
- Update feed: `update_feed_url` defaults to
  `https://ththeaayur.github.io/VYUK/updates.json`, which currently
  returns 404 with no `.sig` published. Do NOT claim an update check
  reports "up to date" until the feed exists and is signed (seed
  offline with the owner; only the public key is shared). The frozen
  Windows updater apply path is gated off honestly for now — check
  and policy stay, apply says download the new installer.
- Google verification: app still in Testing, verification unsubmitted;
  the draft release stays unpublished until it passes (D-INST-10).
- Browser extension store listings: none yet (Chrome/Edge/Firefox);
  pre-store installs use the bundled `browser_extension/` folder
  (Load unpacked / Firefox Load Temporary Add-on).

## Validated here (this VM, non-Windows limits apply)

- `installer\vyuk.exe.manifest` is well-formed XML declaring
  PerMonitorV2, and `dpi_gate.py` passes it / fails bad manifests.
- Wizard BMPs are generated deterministically by
  `installer\make_wizard_art.py` (stdlib only) at the exact Inno sizes
  164x314 and 55x58, byte-for-byte reproducible.
- Every non-freeze file/dir referenced by vyuk.iss exists in the tree;
  the only references that do not pre-exist are the freeze outputs.
- vyuk.spec parses, names `vyuk`, sets `console=False`, and bundles
  the Slim `assets` rule (Whisper + Kokoro + OCR), `gui\assets`,
  `plugins` and `browser_extension/` to their frozen locations.
- Build #40's green run proved the workflow end to end at 1010 MB
  installer / 1.14 GB frozen, manifest gate included. That proves the
  pipeline, not the app — the field check proves the app.
