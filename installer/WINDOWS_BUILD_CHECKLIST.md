# VYUK Windows build checklist — 6.3.0 Slim release (Phase 1)

> HISTORY NOTE — This file was a Wave 10 (v5.92) historical record; it was
> rewritten 2026-12-06 for the Phase 1 Slim release (6.3.0, Slim-only per
> D-INST-01). The old Wave 10 header and the v5.95–v6.0.0 metadata-sync gate
> notes were collapsed into this note, not carried forward line by line.

## Status: NOT YET BUILT — read this first

**No 6.3.0 Slim installer .exe has been produced, and none is claimed.**
Inno Setup compiles on Windows only and the freeze has never run on the
reconciled Slim shape; this Linux VM cannot produce
`VYUK-Setup-6.3.0.exe`, cannot embed the DPI manifest, and cannot validate
the frozen exe. Everything below is the exact procedure for a Windows box,
plus the validation still owed there. The files in this directory were
validated on this VM only as far as a non-Windows box can validate them
(see "Validated here" at the bottom).

Product version is **6.3.0** (`installer/vyuk.iss` AppVersion 6.3.0,
tracking `core/version.py`). This checklist governs the **Slim-only**
release (D-INST-01 locked): Whisper is staged, GGUF/Kokoro/Piper/Vosk
are NOT staged — they stream on first run / on demand (§1b).

Phase 1 is **not done** until a green end-to-end workflow run produces a
Release asset of this shape, of measured size, installable by a non-admin
on Win 10 and Win 11 — and the run log proves it (plan §5 Phase 1, "Done
means"). **Not done** if the run is green but the artifact was never
installed, or if the size is still an estimate.

## 0. Prerequisites (Windows box)

- Windows 10 or 11, 64-bit.
- Python 3.12 (the tree's runtime; `python --version` must agree).
- The tree's runtime dependencies: from the tree root,
  `pip install -r requirements.txt`. These are floating minimum
  versions; `requirements.lock` is incomplete and is not consumed by
  this build, so this procedure does not provide reproducible package
  versions (reproducibility finding, plan §1.3).
- PyInstaller, build tool only — **PINNED: 6.22.3** (Phase 1):
  `pip install pyinstaller==6.22.3`. Pin taken from the Phase 1
  workflow edit (`.github/workflows/build-installer.yml`, "Install
  dependencies + PyInstaller" step — the version the repo's
  BUNDLE-layout comments were verified against, a real PyPI release
  2026-09-12). Note: that workflow edit was uncommitted/in-flight
  when this checklist was written — re-confirm the pin matches the
  workflow at commit time. Do NOT add PyInstaller to requirements.txt:
  it is not a product dependency, it is the freezer.
- Inno Setup 6 from jrsoftware.org (Inno 5 cannot
  run the uninstall `[Code]` in vyuk.iss) — **PINNED: 6.7.1**
  (Phase 1, Chocolatey package `innosetup` 6.7.1, satisfying the
  `.iss` header requirement of Inno Setup 6.3 or later):
  `choco install innosetup --version=6.7.1 -y`. Same caveat as
  above: pin read from the uncommitted workflow edit — re-confirm
  at commit time. Note the install path
  of `ISCC.exe` (usually
  `C:\Program Files (x86)\Inno Setup 6\ISCC.exe`).
- `mt.exe` from the Windows SDK or Visual Studio Build Tools, on
  PATH (needed for step 3b). If `where mt.exe` finds nothing, stop
  and install the SDK — do not skip the DPI embed.

## 1. Stage the tree (folder name matters) + stage Whisper (Slim only)

### 1a. Stage the tree

The tree folder itself must be named `voice_assistant` inside the
build dir, because main.py imports `voice_assistant.core` /
`voice_assistant.gui` and vyuk.spec resolves that package from the
build dir (see the spec header). Copy, do not move, the shipped
tree:

```bat
mkdir C:\vyuk-build
xcopy /E /I <shipped-tree> C:\vyuk-build\voice_assistant
cd C:\vyuk-build\voice_assistant
```

Confirm `installer\vyuk.iss`, `installer\vyuk.spec`,
`installer\vyuk.exe.manifest`, `installer\dpi_gate.py` and
`installer\wizard_image.bmp` / `installer\wizard_small.bmp` are
all present before continuing.

### 1b. Stage Whisper ONLY (Slim) — supersedes the old Lite staging

> SUPERSEDED — The Commercial Phase 2 addendum's Lite-pack staging
> (7 files, ~2.0 GB: GGUF + Kokoro + Piper + Vosk + Whisper) is
> **deleted for the Slim build**. Do not stage the Lite pack. The
> workflow step "Stage the Lite pack into assets" is deleted in
> Phase 1 (plan §5 Phase 1; Phase 0 §2, F-0 resolution) — do not
> leave it commented out, and do not run its
> `check_lite_pack.py --require --verify-sha --without-whisper`
> call. There is exactly one staging procedure for Slim: this one.

The freeze bundles whatever sits under `assets/` — the tree as
checked out carries only the OCR tessdata there (~5 MB), NOT the
ears. Before freezing, stage the faster-whisper `small` snapshot
into `assets\whisper/` — five files only, from Hugging Face repo
`Systran/faster-whisper-small` (same five the workflow stages and
the Mac workflow stages — coordinator fix 2026-12-06: an earlier
draft of this section listed four and omitted
`preprocessor_config.json`):

```
assets/whisper/model.bin              (~484 MB; 483,546,902 B per core/voice/asr.py)
assets/whisper/config.json
assets/whisper/preprocessor_config.json
assets/whisper/tokenizer.json
assets/whisper/vocabulary.txt
```

Total snapshot ~484 MB (the old "~486 MB" figure in the workflow
comment is stale/wrong by ~2.5 MB — Phase 0 §3; do not quote 486 MB).

The workflow stages it per-file with resumable curl (mirroring the
old Lite step's transport: `curl.exe --retry 3 --retry-all-errors
--retry-delay 10 -C - --fail -L`), e.g.
`https://huggingface.co/Systran/faster-whisper-small/resolve/main/model.bin`
(and the same URL pattern for the other four files), then gates it
below. A manual/local build may instead use `huggingface_hub`
`snapshot_download` (a direct dependency in `requirements.txt`)
with those five files only.

Then gate it — the freeze must NOT proceed without Whisper:

```bat
python installer\check_lite_pack.py --whisper-only --require --verify-sha
```

`--whisper-only` checks the Whisper snapshot only; `--require`
fails loudly on a missing/short `model.bin`; `--verify-sha` checks
`model.bin` against the SHA-256 pin in
`core/voice/local_assets_whisper.py` (`WHISPER_MODEL_SHA256`).
Record the weighed bytes of the staged `model.bin` beside the
483,546,902 B claim (Phase 0 U-3).

**NOT staged for Slim — never put these under `assets/`:**

```
assets/models/Qwen3-1.7B-Q4_K_M.gguf   (~1.1 GB, Lite tier) — NOT staged
assets/voices/kokoro/kokoro-v1.0.onnx  (~310 MB) — NOT staged
assets/voices/kokoro/voices-v1.0.bin   (~27 MB) — NOT staged
assets/voices/en_US-amy-medium.onnx    (~63 MB, Piper fallback) — NOT staged
assets/voices/en_US-amy-medium.onnx.json (Piper config) — NOT staged
assets/voices/vosk/                    (~71 MB extracted) — NOT staged
```

They stream on first run / on demand: voices + Vosk first, GGUF
only on quota exhaustion / local-only. Their presence under
`assets/` means the Slim shape regressed to blanket staging —
step 4a (Verify) fails the build on it. Balanced (2.5 GB) and
Quality (5 GB) brains are NEVER staged here — they download on
first run, and the streamed brain keeps working until the bigger
one lands (see `core/install_polish.py`).

## 2. OAuth codes check, then Freeze (PyInstaller)

### 2a. OAuth codes (before the freeze, on the build machine only)

```bat
set GEMINI_OAUTH_CLIENT_ID=<from the build machine's secret store>
set GEMINI_OAUTH_CLIENT_SECRET=<from the build machine's secret store>
set VYUK_REQUIRE_OAUTH_CODES=1
python installer\check_oauth_codes.py --require
```

The freeze (`installer/vyuk.spec`) reads those two variables and
writes them into the frozen bundle as `_internal/vyuk_oauth_codes.json`
(`core/packaged_oauth.py` reads it at runtime). With
`VYUK_REQUIRE_OAUTH_CODES=1` the freeze FAILS loudly when either
code is missing — a release without them ships a dead
"Continue with Google" button, which is how every build before
Phase 0 shipped. The generated file
(`installer/vyuk_oauth_codes.json`) is gitignored; the codes
are never committed and never go in a developer's `.env`.

### 2b. Freeze

From the tree root (`C:\vyuk-build\voice_assistant`):

```bat
set VYUK_REQUIRE_WHISPER=1
pyinstaller --noconfirm --clean installer\vyuk.spec
```

`VYUK_REQUIRE_WHISPER=1` is REQUIRED on the Freeze step (Phase 1
workflow sets it in the step env): with it, a missing Whisper
snapshot fails the freeze loudly instead of degrading to a printed
warning. A freeze that ran without it — or without §1b — is not a
Slim build: it is the "thin" shape (frozen app + OCR only, no
Whisper) that makes the first voice command depend on a ~484 MB
first-run download. NEVER SHIP the thin shape (Phase 0 §2).

Expected output: `dist\vyuk\vyuk.exe`, `dist\vyuk\assets\` (the
Slim bundle: Whisper snapshot + OCR tessdata only), and
`dist\vyuk\_internal\` (code, `gui\assets\`, `plugins\` with
`plugins_hashes.json` + `.sig`). The installer copies the
bundle-root `assets\` beside `vyuk.exe`, where the frozen runtime
searches for it.

PyInstaller 6 layout note (builds #4/#5): every datas entry lands
under `dist\vyuk\_internal\<dest>` — dests in the spec are written
relative to `_internal`. Right after the freeze the workflow's
"Relayout frozen bundle" step moves `_internal\assets` and
`_internal\browser_extension` out to the dist root (and copies
`install_manifest.json(.sig)` there for `vyuk.iss`), because the
runtime and the installer expect them beside `vyuk.exe`. If you
freeze by hand, do those moves yourself before running the
installer compile. If the freeze fails on imports, the usual cause
is the staging name in step 1a — the folder must literally be
`voice_assistant`, not `voice-ai-assistant`.

## 3. DPI gate on the loose manifest, then embed + gate the exe

### 3a. DPI gate on the loose manifest (must PASS)

```bat
python installer\dpi_gate.py installer\vyuk.exe.manifest
```

Expected: `PASS: ... declares <dpiAwareness>PerMonitorV2</dpiAwareness>`.
A FAIL here stops the build — do not proceed to embedding a manifest
that already fails the gate.

### 3b. Embed the manifest, then gate the exe (both must PASS)

PyInstaller does not embed this manifest, so embed it explicitly:

```bat
mt.exe -manifest installer\vyuk.exe.manifest -outputresource:dist\vyuk\vyuk.exe;#1
python installer\dpi_gate.py --exe dist\vyuk\vyuk.exe
```

Expected: `PASS: embedded manifest in dist\vyuk\vyuk.exe declares
<dpiAwareness>PerMonitorV2</dpiAwareness>`. The `--exe` check is
Windows-only by design: it extracts the embedded manifest with
mt.exe and checks the extracted text. If mt.exe is missing, the
gate FAILs naming mt.exe — that is a stop, not a skip.

## 4. Verify the frozen bundle (Slim), compile, size-report, draft Release

### 4a. Verify the frozen bundle (Slim shape — must PASS)

Check what Slim actually contains (Phase 0 §2; plan §5 Phase 1).
Every check below must pass; a failure stops the build:

```powershell
Test-Path dist\vyuk\vyuk.exe
Test-Path dist\vyuk\_internal\vyuk_oauth_codes.json
Test-Path dist\vyuk\assets\whisper\model.bin
# model.bin SHA-256 must match the pin in core/voice/local_assets_whisper.py
Test-Path dist\vyuk\assets\ocr\
# GGUF MUST BE ABSENT — its presence means the slim spec regressed
# to blanket staging:
Test-Path dist\vyuk\assets\models\Qwen3-1.7B-Q4_K_M.gguf   # must be False
```

The old Verify check ("GGUF present") is deleted with the Lite
step — requiring the GGUF is exactly what made the old workflow
fail on every run (F-0: the slim spec guarantees the GGUF absent).

### 4b. Compile the installer

From the tree root:

```bat
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\vyuk.iss
```

Expected output: `installer\Output\VYUK-Setup-6.3.0.exe`.
Inno resolves the script's relative paths from the script's own
directory, so the wizard BMPs, `..\EULA.txt`, `..\LICENSE` and
`..\THIRD_PARTY_LICENSES.md` are picked up from the tree, and the
frozen exe from `..\dist\vyuk\` (i.e. `dist\vyuk\` under the tree
root). If ISCC reports a missing file, the missing input is real:
do not stub it — the freeze (step 2b) or the staging (step 1) is
wrong.

Size gate (workflow, kept): the build FAILS if the installer
reaches **2 GiB** (2,147,483,648 B, the GitHub Releases per-asset
cap) and WARNS over 1.9 GB. Slim must sit far under it — the plan
target is ~800 MB (plan arithmetic, NOT a measurement; Phase 0
U-2). If the gate trips, the first lever is the staged pack or
the frozen app — do not silently ship an installer that cannot be
attached to a GitHub release.

Disk figure (kept, Phase 0 §5): `InitializeSetup()` in
`installer/vyuk.iss` refuses below **3 GiB free**
(`3 * 1024 * 1024 * 1024`, `vyuk.iss:191-220`), with a 1 GiB
`ExtraDiskSpaceRequired` backstop. **3 GiB stays as the Phase 1
figure** — it covers the with-GGUF first-day footprint (~2.5 GB)
with headroom and is already in code. Recompute it only after
U-1/U-2 land (final figure = measured frozen app + 0.484 +
0.41 + 0.071 + margin, GGUF-on-demand case stated separately).
Do not lower it below 3 GiB without measured proof, and do not
raise it without a measured reason.

### 4c. Size-reporting step (Phase 1, new)

Print both sizes in the run log and record them in the phase log
— measured, not estimated (this is V-02, §5):

```powershell
(Get-Item dist\vyuk -Recurse -File | Measure-Object -Property Length -Sum).Sum
(Get-Item installer\Output\VYUK-Setup-6.3.0.exe).Length
```

Frozen-app size (U-1) and Slim installer size (U-2) are both
UNMEASURED until the first green runner run produces them. The
plan claims ~0.5 GB uncompressed frozen app / ~800 MB installer —
neither is a measurement; do not quote them as measured. V-01
passes only if the measured size matches the Phase 0 expectation
within ±5% or the difference is re-explained.

### 4d. Release creation — DRAFT ONLY (Phase 1, new)

The workflow adds a Release-creation step (it uploads artifacts
only today — there is no Release to link a download page to).
The step creates a GitHub Release (tag `v6.3.0`) with
`VYUK-Setup-6.3.0.exe` as an asset — **as a DRAFT, never published**. Per D-INST-10 (WAIT
for Google verification before any public release): no public
release, no "coming soon" ship. The draft exists so the download
page (Phase 5) and the private beta (100 test users, 2/100 used)
have an asset to point at. Do NOT mark it latest, do NOT publish
it, and do NOT link it publicly until Google verification passes.
(Exact release-step wording to match the workflow edit once it
lands; this checklist records the requirement, not the action name.)

Artifact uploads are kept: the workflow still uploads the
installer (`vyuk-installer-6.3.0`) and the frozen app as
artifacts, in addition to the draft Release asset.

## 5. Release verification — plan §7 items V-01–V-08

The checklist's smoke/uninstall checks ARE the plan §7 items
V-01–V-08. Wording below is copied from the plan, not paraphrased
— the "What passes" column is the pass criterion. Record the
result per item: pass / fail (with the failure) / not run. Phase 1
is not done until its items pass on real Windows.

| # | Check | Phase | What passes |
|---|---|---|---|
| V-01 | Green end-to-end workflow run of the chosen shape (Slim, or Slim+Full) | 0/1 | Run green; artifact exists; size matches Phase 0 measurement (±5%). |
| V-02 | Installer size + frozen-app size recorded (measured, not estimated) | 0/1 | Numbers in the phase log; §1.5 updated; download page shows them. |
| V-03 | Non-admin install | 1 | Installs to `{userpf}\VYUK`, no admin prompt, app launches, no HKLM writes. |
| V-04 | Nearly-full disk (installer) | 1 | Refusal read aloud with numbers ("you need 3 GB free, you have 1.2 GB"); no partial install left behind. |
| V-05 | Win 10 + Win 11 installs | 1 | Both install and launch; Win 10 1809 floor refuses older Windows honestly (or the floor is re-decided). |
| V-06 | ARM64 install | 1 | Result **recorded, not guessed**: installs under emulation and runs (with timings), or refuses with a clear sentence. |
| V-07 | Interrupted download + resume | 1/3 | Kill the installer download midway → resume completes → installer verifies its own bundle → installs. Kill a first-run model download midway → `.part` resume completes → integrity check passes. |
| V-08 | Reinstall / upgrade over old | 1 | Same AppId in-place upgrade; data preserved by default; no duplicate shortcuts; old version's settings survive. |

Notes on the table (procedure context, not pass criteria):
- V-01 "size matches Phase 0 measurement (±5%)": Phase 0 produced
  no measured installer/frozen-app size (U-1/U-2 unmeasured) — the
  comparison is against the plan target (~800 MB installer) until
  U-1/U-2 land; a miss must be re-explained, not rounded off.
- V-02 "§1.5 updated; download page shows them": §1.5 is the plan's
  section and the download page is Phase 5 — for Phase 1, the
  numbers go in the phase log; the download-page half is not
  runnable yet.

## 6. Windows-box procedure for V-01–V-08

Run each item on a real Windows box (clean user account / VM where
stated). Environment matrix from the plan §7: 1280 × 1920 ·
100% / 125% / 200% scaling · Dark / Light · fresh install +
existing install · Windows 10 + Windows 11.

**V-01 — Green end-to-end workflow run.** Trigger the workflow on
the Phase 1 branch; the run must go green end to end and the
artifact must exist. A green run alone is not proof — V-03/V-05
below must also pass on the artifact it produced.

**V-02 — Sizes recorded.** Take the two numbers from the
size-reporting step (§4c) and write them in the phase log with
their units and the run ID. Frozen-app size and installer size,
measured, not estimated.

**V-03 — Non-admin install.** On a non-admin account: run
`VYUK-Setup-6.3.0.exe`. It must install to `{userpf}\VYUK` with
no admin prompt and the app must launch. While here, confirm the
still-true smoke behaviour: wizard flow is branded Welcome
(blue/teal art) → licence (EULA) → Installing progress →
Finished with "Launch VYUK" checked; launch from the Finished
page, then again from the Start Menu entry — the app must start,
show the window, and pass its own Doctor checks; bundled fonts
must render (Sora, not a fallback — a font fallback means
`gui\assets\` landed in the wrong frozen location). SmartScreen:
there is deliberately NO signing step (a certificate costs
~$200-500/year; VYUK is $0), so Windows SmartScreen shows
"Unknown publisher" / "Windows protected your PC". The installer
itself explains it before installing
(`InfoBeforeFile=smartscreen-note.txt` in `installer/vyuk.iss`,
canonical copy in `core/install_polish.py: smartscreen_note_text()`),
and the note ships inside `{app}` too — confirm the note page
appears and its steps match the actual dialog ("More info" →
"Run anyway").

**V-04 — Nearly-full disk (installer).** Fill the disk so ~1.2 GB
free remains, then run the installer. The refusal must be read
aloud with numbers ("you need 3 GB free, you have 1.2 GB") — the
`InitializeSetup()` 3 GiB figure (§4b) — and no partial install
must be left behind. Check the target directory is absent/empty
afterwards.

**V-05 — Win 10 + Win 11 installs.** Install and launch on both.
On each: wizard flow, launch, Doctor checks, and DPI — move the
window between a 100% and a 125% (then 150%) display, or change
scaling and relaunch; text must stay crisp and unclipped at
100/125/200% — bitmap stretching or blur means the manifest
embed (§3b) did not take, even if the gate passed on the loose
file. Fresh install must NOT contain a pre-filled `data\` (user
data is created by the app at first run) — confirm the app creates
it on first launch. Plugins: the two shipped plugins must load
and their hash verification must pass (a failure means
`plugins_hashes.json` / `.sig` did not travel with `plugins\`).
Single instance: launching a second copy must point at the
running one (tray/mini orb message), not start a second app.
Win 10 1809 floor: `MinVersion=10.0.17763` in `vyuk.iss` refuses
older Windows — confirm the refusal is honest on an older build,
or the floor is re-decided. First run: the Setting up page shows
per-stage byte counts (e.g. "Downloading — 812 MB of 2.5 GB
(32%)"); do NOT expect "about 3.3 GB" for Slim — that figure is
correct for the balanced tier only (Phase 0 §6) and the Slim
first-run copy must be re-derived in Phase 2/3.

**V-06 — ARM64 install.** Record the result, do not guess: it
installs under emulation and runs (record timings), or it refuses
with a clear sentence. `x64compatible` permits install under
emulation; no ARM run exists yet (Phase 0 U-7). Do not block
Phase 1 on ARM, but do not claim a result without a run.

**V-07 — Interrupted download + resume.** (a) Kill the installer
download midway → resume completes → installer verifies its own
bundle → installs. (b) Kill a first-run model download midway →
`.part` resume completes → integrity check passes. Record both
halves separately; a pass on (a) alone is not a V-07 pass.

**V-08 — Reinstall / upgrade over old + uninstall-and-inspect.**
Install an older VYUK, then install 6.3.0 over it: same AppId
in-place upgrade, data preserved by default, no duplicate
shortcuts, old version's settings survive. Then
uninstall-and-inspect (PF-24 — both branches, on a scratch
account): run the uninstaller — the data-choice page MUST appear
before progress, offering "Keep my data (recommended)" (default)
and "Delete my data". **If the page does not render on this Inno
version, stop and report it: the safe default (keep) still holds,
but the choice UI is then a defect to fix, not a detail to paper
over.** Keep branch: after uninstall, the data directory
(`{app}\_internal\data`, and `{app}\data` if present) must still
exist with its contents intact; program files must be gone.
Delete branch (scratch account only, after backing up anything
real): after uninstall, both data locations must be gone.
Reinstall after a keep-uninstall: the app must find the kept data
where it was left. Reinstall after a delete-uninstall is a clean
first run (wizard runs again). (The size-stated-on-the-page half
of uninstall proof is plan V-22, Phase 1/5 — the data size + path
on the uninstall choice page is a Phase 1 `.iss` change; V-08
proves preservation, V-22 proves the sized page.)

## Validation still owed on a Windows box (nothing below is done)

- [ ] Whisper staged + gated (§1b) and `VYUK_REQUIRE_WHISPER=1` on
      the freeze (§2b); GGUF absent from the frozen bundle (§4a).
- [ ] Freeze succeeds (§2b) and `dist\vyuk\vyuk.exe` launches.
- [ ] Manifest embed + `--exe` gate pass (§3b).
- [ ] ISCC compiles vyuk.iss with no missing-file errors (§4b).
- [ ] Size-reporting step prints both sizes; U-1/U-2 recorded (V-02).
- [ ] Draft Release created, NOT published (D-INST-10) (§4d).
- [ ] V-01 green end-to-end run of the Slim shape.
- [ ] V-03 non-admin install; V-04 disk-full refusal read aloud.
- [ ] V-05 Win 10 + Win 11 installs; DPI crispness at 125% / 150% / 200%.
- [ ] V-06 ARM64 result recorded (not guessed).
- [ ] V-07 interrupted download + resume, both halves.
- [ ] V-08 reinstall/upgrade + uninstall keep/delete branches,
      reinstall finds kept data.
- [ ] No shipped `data\`; first-run data creation (V-05 procedure).
- [ ] Plugin hash verification in the frozen build (V-05 procedure).
- [ ] Single-instance behaviour frozen (V-05 procedure).
- [ ] SmartScreen note page renders; steps match the real dialog
      (V-03 procedure).
- [ ] Pinned PyInstaller 6.22.3 / Inno Setup 6.7.1 re-confirmed
      against the workflow edit at commit time (pins were read
      from the uncommitted workflow edit — see §0).

## Not Phase 1 (kept here so it is not lost or mistaken for done)

- Code-signing the exe and the installer (certificate + signtool
  step) once a signing identity exists. Nothing here is signed.
- Update feed: the feed is NOT live and NOT signed by the workflow.
  CORRECTION (coordinator fix 2026-12-06): `update_feed_url` does
  NOT default to `""` on remote main — it defaults to
  `https://ththeaayur.github.io/VYUK/updates.json`
  (`core/install_polish.py:50`, `core/config_spec.py:379`;
  Phase 0's `""` citation was stale). That URL currently returns
  404 with no `.sig` and no manifest published, so a fresh install
  checks a dead feed — do NOT claim an update check reports
  "up to date" on 6.3.0 until the feed exists. Signing +
  publishing the feed (`docs/update-feed/README.md`,
  `packaging\sign_manifest.py`, seed offline with the owner) stays
  a release-machine step for Phase 5, not Phase 1. The updates
  track owns the feed; Phase 1 deliberately changes nothing here.
- Wizard rebuild (20 pages → 4 steps), first-run copy re-derivation
  (incl. the "3.3 GB" line), and the download page are Phase 2/3/5
  work, not this checklist.

## Phase G (Command Deck) — done, no longer future work

- The S1 mark ships as `gui\assets\vyuk_icon.png` (512 master,
  generated by `installer\make_vyuk_icon.py`) and as the
  multi-size `gui\assets\vyuk.ico` (16/20/24/32/40/48/64/128/256);
  `icon=` in vyuk.spec and `SetupIconFile=` in vyuk.iss point at
  the .ico. The wizard BMPs are unchanged (abstract, faceless,
  no logos; their byte-determinism test pins them).

## Validated here (this VM, non-Windows limits apply)

- `installer\vyuk.exe.manifest` is well-formed XML declaring
  PerMonitorV2, and `dpi_gate.py` passes it / fails bad manifests
  (see test_v565_leaf1.py).
- Wizard BMPs are generated deterministically by
  `installer\make_wizard_art.py` (stdlib only) at the exact Inno
  sizes 164x314 and 55x58, and re-running the generator reproduces
  them byte-for-byte.
- Every non-freeze file/dir referenced by vyuk.iss exists in the
  tree; the only references that do not pre-exist are the freeze
  outputs (`dist\vyuk\vyuk.exe`, `dist\vyuk\_internal\*`), which
  step 2b produces. No .iss reference touches `data/`, and no
  reference is an invented or absolute path.
- vyuk.spec parses, names `vyuk`, sets `console=False`, bundles
  `assets` (Slim rule in `_slim_assets_datas()`: Whisper + OCR
  only), `gui\assets` and `plugins` to their frozen locations,
  and references no `.ico` and no `data/` payload.
- vyuk.spec's `hiddenimports` cover every dynamically-imported
  module (packaging batch, WIR-01) and its `datas` carry
  `gui\skills_catalog.py` at the frozen catalogue path (WIR-02);
  before freezing, run `python3 check_packaging.py` from
  `code-lab/` — it re-derives the list from the tree and fails
  on drift or a stale catalogue snapshot.
- The tree's existing files were not edited by this leaf; only
  `installer/` files and the leaf's test suite are new.
