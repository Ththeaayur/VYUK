# VYUK Mac build checklist — Phase 7 (v6.3.0)

> Mirrors `installer/WINDOWS_BUILD_CHECKLIST.md` (same structure:
> status banner, prerequisites, staging, freeze, sign, package,
> verification still owed). Where the Windows checklist names a
> Windows-only tool, this one names the Mac twin; where the Mac
> step does not exist yet (the Mac spec, the `.icns`, the runner
> job), it says so instead of borrowing the Windows file.

## Status: NOT YET BUILT — read this first

**No `.dmg` has been produced, and none is claimed.** The Mac
freeze (`installer/vyuk-mac.spec`, Group A) has not landed, the
Mach-O host launcher has never been built (it can only be built
on a Mac — see step 2), and the runner build is UNVERIFIED.
PyInstaller on this Linux VM cannot produce `VYUK.app`, cannot
ad-hoc sign it, and cannot validate the frozen binary. Everything
below is the exact procedure for a Mac build box / `macos-*`
GitHub runner, plus the validation still owed there. The files in
this directory were validated on this VM only as far as a
non-Windows, non-Mac box can validate them (see "Validated here"
at the bottom).

Product version is **6.3.0** (`core/version.py`). This checklist
does not bump it, and no file in this directory asserts any other
version.

Distribution is **$0 only** (owner, 2026-12-04): unsigned /
ad-hoc-signed `.dmg` from GitHub Releases, plus run-from-source
for testing. The $99 Apple Developer Program is OUT — no paid
Developer ID, no notarization, no Mac App Store. The Gatekeeper
friction that buys is stated honestly in step 6 and in the Mac
plan §7; it is a conversion cost, not a technical footnote.

## 0. Prerequisites (Mac build box / runner)

- macOS 15 Sequoia or later (D-MAC-1), Apple Silicon or Intel —
  the build produces a universal2 binary (D-MAC-2), so one
  download covers both chips. Record the build machine's chip
  and macOS version before starting; the untested chip (if any)
  is recorded as UNVERIFIED in the release notes, never silently
  claimed.
- Xcode command-line tools (`xcode-select --install`): provides
  `clang` (step 2), `lipo` (step 2), `codesign` (step 5) and
  `hdiutil` (step 6). If any of those is missing, stop and
  install the tools — do not skip the launcher build, the
  ad-hoc sign, or the `.dmg`.
- Python 3.12 (the tree's runtime; `python3 --version` must
  agree). Same version as the Windows build.
- The tree's runtime dependencies: from the tree root,
  `pip install -r requirements.txt`. These are floating minimum
  versions; `requirements.lock` is incomplete and is not
  consumed by this build, so this procedure does not provide
  reproducible package versions.
- PyInstaller, build tool only — `pip install pyinstaller`.
  Do NOT add PyInstaller to requirements.txt: it is not a
  product dependency, it is the freezer.
- `pyobjc` (D-MAC-7) and the Mac-only runtime pieces come from
  `requirements.txt` / the tree; nothing extra is installed by
  hand on the build box.

## 1. Stage the tree (folder name matters)

The tree folder itself must be named `voice_assistant` inside
the build dir, because `main.py` imports
`voice_assistant.core` / `voice_assistant.gui` and the Mac spec
resolves that package from the build dir (same rule as the
Windows spec — see its header). Copy, do not move, the shipped
tree:

```sh
mkdir -p ~/vyuk-build
cp -R <shipped-tree> ~/vyuk-build/voice_assistant
cd ~/vyuk-build/voice_assistant
```

Confirm `installer/vyuk-mac.spec`, `installer/vyuk-mac.icns`,
`installer/build_host_launcher_mac.sh` and
`installer/check_lite_pack.py` are all present before
continuing. (The Mac spec and the `.icns` are Group A work; if
either is absent the build stops here — do not freeze with the
Windows spec and rename the result.)

## 2. Build the host launcher (must come before the freeze)

The native-messaging host launcher is a Mach-O universal2
binary built from `browser_extension/host_launcher_mac.c`
(Phase 5; the POSIX twin of the Windows `host_launcher.exe`).
Chrome's manifest `"path"` points at this one executable, and
it must be built on a Mac — `clang -arch arm64 -arch x86_64`
produces Mach-O slices, and there is no cross path from Linux
(the script refuses anywhere else rather than emitting a wrong
binary). Run it from the tree root:

```sh
installer/build_host_launcher_mac.sh
```

Expected output: `browser_extension/host_launcher`, with
`lipo -archs` reporting `arm64 x86_64` and `file` reporting a
Mach-O universal binary. The script fails loudly if either
slice is missing or the file is not Mach-O — a single-arch
binary must never ship as the universal2 launcher.

The freeze (step 3) bundles `browser_extension/` as datas, so
the built binary rides into the `.app` at
`Contents/Resources/browser_extension/host_launcher` — the path
the Mac host manifests point at (see
`core/browser/install_register.py`: `darwin_launcher_path`,
whose first frozen candidate is exactly that path, with
`Contents/MacOS/browser_extension/host_launcher` as fallback).
Gate before freezing: the binary must exist in the staged tree
and `lipo -archs browser_extension/host_launcher` must show
both arches. If the launcher is absent at freeze time, the
frozen `.app` has no host binary and the manifest points at a
missing path — do not proceed.

## 3. Freeze (PyInstaller)

From the tree root (`~/vyuk-build/voice_assistant`):

```sh
pyinstaller --noconfirm --clean installer/vyuk-mac.spec
```

Expected output: `dist/VYUK.app` with `Contents/MacOS/vyuk`
(the frozen binary), `Contents/Resources/` (bundled datas:
`assets/`, `gui/assets/`, `plugins/`, `browser_extension/` with
the step-2 launcher), and `Contents/Info.plist` naming the
`.icns` icon. The Mac spec is onedir (Group A); confirm the
layout matches the spec's own header before continuing — a
datas entry that landed in the wrong `Contents/` subtree is a
freeze defect, not a runtime quirk (the Windows build failed
the same way on `_internal` doubling, builds #4/#5).

Before the freeze, on the build machine only (Commercial
Phase 0 — OAuth codes injection, same as Windows):

```sh
export GEMINI_OAUTH_CLIENT_ID=<from the build machine's secret store>
export GEMINI_OAUTH_CLIENT_SECRET=<from the build machine's secret store>
export VYUK_REQUIRE_OAUTH_CODES=1
python3 installer/check_oauth_codes.py --require
```

The freeze reads those two variables and writes them into the
frozen bundle where `core/packaged_oauth.py` reads them at
runtime. With `VYUK_REQUIRE_OAUTH_CODES=1` the freeze FAILS
loudly when either code is missing — a release without them
ships a dead "Continue with Google" button, which is how every
build before Phase 0 shipped. The generated file
(`installer/vyuk_oauth_codes.json`) is gitignored; the codes
are never committed and never go in a developer's `.env`.

Stage the Lite pack into `assets/` before freezing, exactly as
the Windows checklist §1a does (same files, same sources, same
gate — `python3 installer/check_lite_pack.py --require
--verify-sha`): Whisper bundled, GGUF 1.1 GB on demand, voices
streamed; staged total ~2.0 GB, installer `.dmg` target ~800 MB
(the slim shape). Balanced (2.5 GB) and Quality (5 GB) are
NEVER staged — they download on first run, and the Lite brain
keeps working until the bigger one lands.

## 4. Ad-hoc sign (must PASS)

Ad-hoc signing satisfies Apple Silicon execution (the binary
runs) but does NOT bypass Gatekeeper — the quarantine check
still fires on a stranger's machine. Do not claim otherwise;
the first-launch guide (step 6) is what carries the user
through Gatekeeper, not this step. Developer-ID signing
without notarization is blocked exactly like unsigned, so do
not spend effort on it; notarization requires the $99 program,
which is OUT.

```sh
codesign --force --sign - --deep dist/VYUK.app
codesign --verify --deep --strict dist/VYUK.app
spctl --assess --type execute dist/VYUK.app || true
```

Expected: `codesign --verify` passes. `spctl --assess` is
expected to REJECT an ad-hoc-signed app (that is Gatekeeper
working as designed on an unnotarized app, not a build
failure) — record its output, do not treat a rejection as a
stop, and never "fix" it by disabling Gatekeeper system-wide:
that is forbidden for this product, in every doc and every
guide, and the packaging drift test (`tests/
test_mac_phase7_packaging_drift.py`) greps the tree for it.

## 5. Build the `.dmg` (hdiutil, no paid tooling)

From the tree root:

```sh
hdiutil create -volname VYUK -srcfolder dist/VYUK.app \
  -ov -format UDZO installer/Output/VYUK-6.3.0.dmg
```

Expected output: `installer/Output/VYUK-6.3.0.dmg`. The `.dmg`
must stay under the 2 GiB GitHub Releases per-asset cap (same
gate as the Windows installer); warn over 1.9 GB, fail at 2 GiB.
Target is ~800 MB (the slim shape, step 3). If the gate trips,
the first lever is dropping Whisper from the bundle and letting
faster-whisper fetch it on first run (the app already handles
missing ears gracefully) — do not silently ship a `.dmg` that
cannot be attached to a GitHub release.

Mount the `.dmg` once and confirm the `.app` inside is the
ad-hoc-signed one from step 4 (same size, `codesign --verify`
passes on the mounted copy), then unmount it.

## 6. Smoke checks (clean Mac user account / VM)

1. Open `VYUK-6.3.0.dmg`. Drag VYUK to Applications. The
   drag must work from the mounted image with no Terminal.
2. First launch (the Gatekeeper flow — Mac plan §7c, Option A,
   the v1 default): double-click → Gatekeeper blocks it →
   System Settings → Privacy & Security → Open Anyway → admin
   authentication → the app opens. Time it and record the
   steps a stranger needed; the Open Anyway button lives ~1
   hour after the blocked launch. The release page AND the
   in-app first-run screen must carry these exact steps (the
   guide is part of the product, not a support article). If
   Open Anyway fails or the button has expired, the documented
   fallback is the `xattr` quarantine strip (Terminal, one
   command — Mac plan §7c, Option B); run-from-source is the
   fallback for a user with no admin password (Option C).
   A user who has no admin password cannot complete Open
   Anyway — the guide must say so and offer run-from-source,
   never a system-wide Gatekeeper disable.
3. Launch from Applications, then again from Launchpad. The
   app must start, show the window, and pass its own Doctor
   checks; bundled fonts must render (Sora, not a fallback —
   a font fallback means `gui/assets/` landed in the wrong
   frozen location). Dock icon must be the mini orb, not the
   diamond app icon.
4. First wow: the guided first task completes; Whisper is
   present or downloading with progress; GGUF is on demand
   (not silently missing, not silently bundled fat).
5. Google sign-in + the three scope tests (Gmail send,
   Calendar read/write) work on the frozen build; the
   Testing-mode refusal is honest when it applies.
6. Browser host: the extension installs in the user's real
   Chrome, the host manifest is present at the Mac path, the
   host registers on start, and a browser goal reads a page
   and clicks via the extension (the launcher from step 2,
   at `Contents/Resources/browser_extension/host_launcher`).
7. Fresh install must NOT contain pre-filled user data (data
   is created by the app at first run in
   `~/Library/Application Support/VYUK/`). Confirm the app
   creates it on first launch and writes nothing into the
   app bundle.
8. Plugins: the two shipped plugins must load and their hash
   verification must pass (a failure means
   `plugins_hashes.json` / `.sig` did not travel with
   `plugins/`).
9. Single instance: launching a second copy must point at the
   running one (tray/mini orb message), not start a second app.
10. Firewall prompt: on first companion/SIP network use macOS
    asks whether VYUK may accept incoming connections; a Deny
    must leave the server running and the app usable (Mac plan
    L-M3).

## 7. Uninstall checks (PF-24 mirror — both branches, on a scratch account)

Mac uninstall is drag-to-Trash plus an explicit delete-my-data
choice, mirroring the Windows PF-24 default-keep rule:

1. Drag `VYUK.app` to Trash. User data
   (`~/Library/Application Support/VYUK/`) must still exist
   with its contents intact — uninstall keeps data by default.
2. Delete-my-data branch (scratch account only, after backing
   up anything real): the explicit delete choice must remove
   the data directory. (The delete UI is a Phase 7 item; if it
   does not exist yet, record that — do not claim the branch
   was tested.)
3. Reinstall after a keep-uninstall: the app must find the kept
   data where it was left.

## Validation still owed on a Mac box (nothing below is done)

- [ ] Launcher builds universal2 (step 2) and `lipo -archs`
      shows both slices.
- [ ] Freeze succeeds (step 3) and `dist/VYUK.app` launches.
- [ ] Ad-hoc sign + `codesign --verify` pass (step 4);
      `spctl --assess` output recorded (rejection expected).
- [ ] `hdiutil` builds the `.dmg` under the 2 GiB cap (step 5);
      mounted copy verifies.
- [ ] Drag-to-Applications + first launch via guided Open
      Anyway (smoke 1–2), timed and recorded; `xattr` fallback
      proven on the same machine.
- [ ] Home renders, fonts load, dock icon is the mini orb
      (smoke 3).
- [ ] First wow + Whisper/GGUF staging (smoke 4).
- [ ] Google sign-in + scope tests on the frozen build
      (smoke 5).
- [ ] Browser host + extension end to end (smoke 6).
- [ ] No shipped user data; first-run data creation in
      Application Support (smoke 7).
- [ ] Plugin hash verification in the frozen build (smoke 8).
- [ ] Single-instance behaviour frozen (smoke 9).
- [ ] Firewall Deny leaves the server running (smoke 10).
- [ ] Uninstall keeps data by default; delete branch removes
      it; reinstall finds kept data (uninstall 1–3).
- [ ] `.dmg` size recorded (target ~800 MB).

## Optional future work (NOT done by this leaf)

- Notarization / Developer ID ($99/yr, OUT unless the owner
  reverses the ruling on measured funnel numbers — Mac plan
  §7d: Mac downloads past ~500/month with a Gatekeeper abandon
  rate above ~20%, or support spending more than ~2 hours/month
  on Gatekeeper walkthroughs).
- Private Homebrew tap (Mac plan §7c, Option D): a later
  convenience for users who already have Homebrew, not a v1
  route.
- The updater's Mac design (staged `.app` replace) — read
  `core/health/updater.py` first; a Windows `.exe` replace
  must not be assumed. UNVERIFIED until designed and tested.

## Validated here (this VM, non-Mac limits apply)

- `installer/build_host_launcher_mac.sh` refuses on Linux in
  plain words, produces no binary, and points at the Phase 5
  launcher tests instead (run it: exit 1, no
  `browser_extension/host_launcher` created). Its `--help`
  works anywhere.
- The launcher relay logic is proven on Linux by the Phase 5
  tests (`tests/test_mac_phase5_browser.py`,
  `TestMacHostLauncher`: source-layout echo, frozen
  `.app`-layout echo with a fake `vyuk`, "host not registered"
  exit 2, bad framing exit 2) — the Mach-O binary itself and
  running it under a real Chrome on a Mac are field-check
  items, not done here.
- The manifest path the script installs to
  (`Contents/Resources/browser_extension/host_launcher`) is
  the first frozen candidate in
  `core/browser/install_register.py: darwin_launcher_path`,
  and matches the layout the `.c` header documents — no
  discrepancy between the `.c`, the registrar, and this
  script. The Mac spec's datas layout is the one remaining
  placement question: no `installer/vyuk-mac.spec` exists on
  this base yet (Group A), so the spec cannot be checked
  against either — the packaging drift test
  (`tests/test_mac_phase7_packaging_drift.py`) fails loudly
  naming the missing spec until Group A lands, and the merge
  must confirm the spec puts `browser_extension` datas where
  PyInstaller puts them for a BUNDLE app
  (`Contents/Resources/browser_extension/`), not beside the
  frozen binary.
- The Windows installer files (`installer/vyuk.iss`,
  `installer/vyuk.spec`,
  `.github/workflows/build-installer.yml`) are untouched by
  this Mac work (pinned by the same drift test, against base
  commit `234e651`).
- No `.dmg` has been produced on this VM, and none is claimed.
