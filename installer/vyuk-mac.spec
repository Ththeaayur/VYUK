# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller freeze spec for VYUK on macOS — Mac Phase 7, Group A.

Build (on a macOS runner only; the .dmg workflow owns the runner
steps — this spec only freezes):
    pyinstaller --noconfirm --clean installer/vyuk-mac.spec
Output: dist/VYUK.app (onedir BUNDLE) — see the layout table below.

This spec MIRRORS installer/vyuk.spec (Windows) wherever the two
platforms agree, and every deviation is named here. The Windows
spec's hard-won lessons carry over verbatim:

* SPECPATH, not __file__: PyInstaller 6 executes the spec with
  exec() and does NOT define __file__ in the spec namespace
  (build #2 failed in 1s with NameError). SPECPATH first,
  __file__ fallback, cwd/installer last.
* Datas dests are relative to PyInstaller's _internal contents
  directory (builds #4/#5: a dest of "_internal/..." doubles up).
  Verified empirically on PyInstaller 6.22.3 (Linux onedir probe,
  2026-12-04): sys._MEIPASS IS the _internal dir, frozen
  __file__ is _MEIPASS/<module path>, and datas land under
  _internal/<dest>.
* OAuth codes injection: GEMINI_OAUTH_CLIENT_ID /
  GEMINI_OAUTH_CLIENT_SECRET from the build machine's environment
  (never committed) are written to
  installer/vyuk_oauth_codes.json, which rides into the frozen
  bundle as _internal/vyuk_oauth_codes.json where
  core/packaged_oauth.py reads it. VYUK_REQUIRE_OAUTH_CODES=1
  (release builds) fails the freeze loudly when the codes are
  absent, instead of shipping a dead sign-in button. The
  generated file is gitignored.
* install_manifest.json(.sig) ride along so a packaged app can
  verify itself (core/health/integrity.py). Spec-only on frozen:
  the manifest maps source *.py files, which live inside the
  .pyz archive when frozen — the frozen self-verify is
  unverified on BOTH platforms, not a Mac regression.
* The browser extension + native host ride as datas so the
  frozen app can register the host at startup
  (core/browser/extension_route.ensure_browser_extension). The
  store/ subdir rides along, as on Windows. The Mac launcher
  binary (browser_extension/host_launcher, compiled from
  browser_extension/host_launcher_mac.c with cc on the runner
  BEFORE the freeze — Group B workflow step) rides in the same
  directory; the Windows host_launcher.exe rides along unused
  (a few KB; the spec ships the whole directory, as Windows does).

Mac deviations (D-MAC-2: universal2 — one download, both chips):

1. BUNDLE, not bare COLLECT: EXE (exclude_binaries=True) +
   COLLECT + BUNDLE(name="VYUK.app"). PyInstaller 6.22.3
   BUNDLE layout, verified from its source
   (building/osx.py + bootloader/src/pyi_main.c — the bootloader
   relocates sys._MEIPASS from Contents/MacOS to
   Contents/Frameworks when the exe lives in .app/Contents/MacOS):
     exe                  -> Contents/MacOS/vyuk
     sys._MEIPASS         -> Contents/Frameworks
     DATA entries         -> Contents/Resources/<dest>
     BINARY/EXTENSION     -> Contents/Frameworks/<dest>
     _internal/ is a MIXED directory, so BUNDLE creates it in
     BOTH structures with file-level cross-links: a datas file
     at Resources/_internal/<dest> is reachable as
     Frameworks/_internal/<dest> through a symlink, and vice
     versa. Frozen __file__ is _MEIPASS/<module path> — note
     there is NO _internal segment in it (on Windows _MEIPASS
     IS the _internal dir, so the segment is there implicitly).
     Every frozen __file__-relative lookup in the tree was
     checked against this layout in Phase 7 (see the record);
     the ones that missed gained a frozen branch on
     sys._MEIPASS (+ "_internal" on darwin): gui/style.py +
     gui/sounds.py (gui assets), core/plugin_loader.py
     (plugins), core/browser/extension_ids.py (extension
     manifest/config — frozen-broken on Windows too, fixed
     here), core/browser/install_register.py
     (darwin_launcher_path frozen candidates).
   Resulting frozen paths for each datas entry (dest -> real):
     assets/whisper    -> Resources/_internal/assets/whisper
                           (bundled_whisper_path() via
                           bundled_assets_dir()'s darwin
                           candidate exe_dir.parent/Resources/
                           _internal/assets covers it;
                           core/voice/local_assets_model.py)
     assets/ocr        -> Resources/_internal/assets/ocr
                           (tesseract_path() via
                           _bundled_child("ocr"); tessdata
                           beside it, in-repo)
     gui/assets         -> Resources/_internal/gui/assets
                           (frozen gui modules resolve
                           _MEIPASS/_internal/gui/assets)
     plugins            -> Resources/_internal/plugins
                           (PLUGINS_DIR frozen branch)
     install_manifest.json(.sig) -> Resources/_internal/
     browser_extension  -> Resources/_internal/browser_extension
                           (darwin_launcher_path tries
                           Frameworks/_internal/browser_extension
                           first, then the two Phase 5
                           relayout candidates)
     vyuk_oauth_codes.json -> Resources/_internal/
                           (packaged_oauth.py tries
                           _MEIPASS/_internal, which is the
                           Frameworks cross-link)
     ocr/tesseract      -> Resources/_internal/assets/ocr/
                           tesseract (tesseract_path() via
                           _bundled_child("ocr"); tessdata
                           beside it, in-repo)

2. target_arch="universal2" on EXE (D-MAC-2). PyInstaller
   checks every collected binary carries both slices and
   fails the freeze otherwise — a thin-only dependency fails
   loudly instead of shipping a half-native app. The runner
   therefore needs a universal2 Python and universal2 wheels
   (PySide6, pyobjc, ...). The Tesseract binary staged into
   assets/ is lipo'd universal2 the same way (see the
   staging contract in installer/check_mac_pack.py).

3. icon=installer/vyuk-mac.icns — the MINI ORB, rendered at
   1024 px by the app's own Aura painter
   (installer/make_mac_icon.py), NOT gui/assets/vyuk_icon.png
   (that is the diamond app icon — a different mark).

4. hiddenimports: the drift-test derived set (see
   tests/test_packaging_drift.py), MINUS the two Windows-only
   entries, PLUS the pyobjc bridge:
   * DROPPED "pymonctl", "pywinctl": PyWinCtl/PyMonCtl have no
     macOS backend (Win32/X11 only). core/desktop/
     pywinctl_wrapper.py imports them lazily inside its
     constructor and reports engine_unavailable when the
     import fails, so a frozen Mac app without them behaves
     exactly as a Mac without the install — nothing in the
     tree can construct the backend on darwin.
   * ADDED "AVFoundation", "AppKit", "ApplicationServices",
     "CoreAudio", "CoreFoundation", "Quartz": the tree's own
     dynamic imports (core/platform/_macos_native.py,
     _macos_audio.py, core/macos_permissions.py,
     _macos_hotkeys.py). The Windows spec is currently
     MISSING these six (pre-existing drift on the 234e651
     base — test_packaging_drift fails there; the Windows
     spec is untouched by this branch, the drift is recorded
     for whoever touches it next). PyInstaller 6.22.3 ships
     NO pyobjc hooks (no hook-objc/AppKit/Quartz in its hooks
     dir, verified 2026-12-04), so without these entries the
     frozen app would lack the whole Mac platform layer.
   * ADDED "objc", "Foundation": the pyobjc bridge itself.
     The six modules above statically import them, so
     PyInstaller's analysis would trace them anyway; they are
     listed explicitly so the bridge dependency is visible
     and survives a refactor that moves the import.
   * KEPT "voice_assistant.core.macos_permissions": derived
     (doctor.py's _MODULES list) and also missing from the
     Windows spec — same pre-existing drift as the pyobjc six.
   tests/test_mac_phase7_spec.py pins this exact relation:
   mac hiddenimports == derived - {pymonctl, pywinctl} +
   {objc, Foundation}. A future drift-test failure on the
   Windows spec does not move this list: re-derive, then
   re-apply the same rule.

5. info_plist: bundle_identifier "com.vyuk" (matches the
   launchd label core/presence.py already uses),
   CFBundleShortVersionString/CFBundleVersion "1.0.0" —
   tracks core/version.py VERSION (same rule as vyuk.iss
   AppVersion; the Phase 7 spec test asserts equality),
   LSMinimumSystemVersion "15.0" (D-MAC-1: macOS 15 Sequoia
   and up — an older Mac refuses the launch with a clear
   message instead of a crash), NSMicrophoneUsageDescription
   (the mic permission prompt needs this key — without it
   macOS denies mic access silently; no camera key: VYUK
   does not use the camera on Mac). codesign_identity=None:
   PyInstaller ad-hoc signs the collected binaries (its
   default when no identity is given) — the $0 distribution
   flow (ad-hoc sign + guided Open Anyway) is the Mac
   plan's §7, owned by the .dmg workflow, not this spec.
   console=False: GUI build, no console window. upx=False:
   same as Windows (UPX is not a guaranteed build-box tool).
   argv_emulation=False (default): VYUK does not consume
   open-document Apple Events.

Deliberately NOT bundled (same as Windows): data/ — user
data is created at first run under ~/Library/Application
Support/VYUK/ (Mac Phase 1); shipping a data/ snapshot
would bake one machine's history into every install.

Model staging (slim shape, Mac plan §7e + installer plan §1,
reconciled with the current Windows spec in Mac catch-up M6,
D-CATCH-3: Mac ships the slim shape per platform and does not
wait for the Windows slim workflow, which is still not on
main): Whisper small is BUNDLED (assets/whisper/); the 1.1 GB
GGUF and all voices (Kokoro/Piper/Vosk) are NOT staged — they
stream on first run / on demand. Tesseract is BUNDLED
(assets/ocr/tesseract + in-repo tessdata) per D-MAC-8. The
staging contract + gate live in installer/check_mac_pack.py;
this spec stages exactly what _slim_assets_datas() below
returns — the same helper shape as installer/vyuk.spec, so
the two specs' datas dests stay identical (pinned by
tests/test_mac_phase7_spec.py::test_spec_datas_dests_mirror_windows).
A blanket (assets, "assets") entry would freeze in whatever
the build machine happened to hold (the 1.1 GB GGUF, voice
packs) and is refused by the gate; the old whole-assets entry
is gone as of M6 (F-9).
"""

import json
import os

# PyInstaller 6 executes the spec with exec() and does NOT define
# __file__ in the spec namespace — build #2 failed here in 1s with
# NameError: name '__file__' is not defined (PyInstaller 6.22.3,
# building/build_main.py exec(code, spec_namespace)). It DOES
# provide SPECPATH (the directory holding this spec file) and SPEC.
# Use SPECPATH first; fall back to __file__ (older PyInstaller /
# plain-python exec) and then to cwd/installer.
try:
    SPEC_DIR = os.path.abspath(SPECPATH)
except NameError:
    try:
        SPEC_DIR = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        SPEC_DIR = os.path.join(os.getcwd(), "installer")
TREE_DIR = os.path.dirname(SPEC_DIR)
BUILD_DIR = os.path.dirname(TREE_DIR)

# Commercial Phase 0 (2026-12-02) — OAuth codes injection,
# identical to installer/vyuk.spec (see its header for the full
# reasoning): the freeze reads GEMINI_OAUTH_CLIENT_ID /
# GEMINI_OAUTH_CLIENT_SECRET from the BUILD machine's
# environment and writes them into
# installer/vyuk_oauth_codes.json, which rides into the frozen
# bundle as _internal/vyuk_oauth_codes.json where
# core/packaged_oauth.py reads it at runtime. When the codes are
# absent from the environment, no file is written and the frozen
# app simply has no bundled codes (source runs are unaffected).
# When VYUK_REQUIRE_OAUTH_CODES=1 (release builds — set it in
# the checklist / CI), a missing code FAILS THE FREEZE loudly
# instead of shipping a dead sign-in button. The generated file
# is gitignored; it holds a desktop client secret, which is
# extractable from any desktop binary by design (Google's
# desktop-app model), not a user secret.
_OAUTH_ID = os.environ.get("GEMINI_OAUTH_CLIENT_ID", "").strip()
_OAUTH_SECRET = os.environ.get("GEMINI_OAUTH_CLIENT_SECRET", "").strip()
_OAUTH_GENERATED = os.path.join(SPEC_DIR, "vyuk_oauth_codes.json")
_OAUTH_CODES_DATA = []
if _OAUTH_ID and _OAUTH_SECRET:
    with open(_OAUTH_GENERATED, "w", encoding="utf-8") as _f:
        json.dump({"client_id": _OAUTH_ID,
                   "client_secret": _OAUTH_SECRET}, _f)
    _OAUTH_CODES_DATA = [(_OAUTH_GENERATED, ".")]
elif os.environ.get("VYUK_REQUIRE_OAUTH_CODES", "").strip() == "1":
    raise SystemExit(
        "VYUK_REQUIRE_OAUTH_CODES=1 but GEMINI_OAUTH_CLIENT_ID / "
        "GEMINI_OAUTH_CLIENT_SECRET are not both set on this build "
        "machine — refusing the freeze, or the release ships a dead "
        "'Continue with Google' button. Set them from the build "
        "machine's secret store (never committed) and re-run; "
        "installer/check_oauth_codes.py --require checks this first.")

# Mac catch-up M6 (F-9) — slim assets staging, mirroring
# installer/vyuk.spec::_slim_assets_datas() entry for entry so
# the two specs' datas dests stay identical: stage the Whisper
# small snapshot at assets/whisper/ when present on the build
# machine, plus the OCR tessdata at assets/ocr/ when present;
# NEVER stage top-level models/ or voices/ — those download on
# demand and must never ride in the .dmg. The gate
# (installer/check_mac_pack.py --require --verify-sha) still
# runs BEFORE the freeze in the .dmg workflow and fails when
# Whisper is missing, so a release freeze without the staged
# pack never reaches this helper's warning path; VYUK_REQUIRE_
# WHISPER=1 (set in the workflow's freeze step, mirroring the
# Windows workflow) makes a missing snapshot fail the freeze
# loudly here too, instead of shipping a voice assistant that
# cannot hear its first command.
def _slim_assets_datas():
    assets_dir = os.path.join(TREE_DIR, "assets")
    entries = []
    whisper_dir = os.path.join(assets_dir, "whisper")
    if os.path.isdir(whisper_dir):
        entries.append((whisper_dir, os.path.join("assets", "whisper")))
    elif os.environ.get("VYUK_REQUIRE_WHISPER", "").strip() == "1":
        raise SystemExit(
            "VYUK_REQUIRE_WHISPER=1 but no Whisper snapshot is "
            "staged at assets/whisper/ on this build machine — "
            "refusing the freeze, or the release ships a voice "
            "assistant that cannot hear its first command. Stage "
            "the small snapshot from Systran/faster-whisper-small "
            "(see the workflow's 'Stage Whisper (slim installer)' "
            "step) and re-run; installer/check_mac_pack.py "
            "--require --verify-sha checks the staged snapshot "
            "first.")
    else:
        print("WARNING: no Whisper snapshot staged at "
              "assets/whisper/ — the frozen app will fetch Whisper "
              "on first run instead of hearing its first command "
              "offline. Set VYUK_REQUIRE_WHISPER=1 on release "
              "builds to make this a failure, not a warning.")
    ocr_dir = os.path.join(assets_dir, "ocr")
    if os.path.isdir(ocr_dir):
        entries.append((ocr_dir, os.path.join("assets", "ocr")))
    return entries


_SLIM_ASSETS_DATAS = _slim_assets_datas()

a = Analysis(
    [os.path.join(TREE_DIR, "main.py")],
    pathex=[BUILD_DIR],
    binaries=[],
    datas=_SLIM_ASSETS_DATAS + [
        (os.path.join(TREE_DIR, "gui", "assets"),
         os.path.join("gui", "assets")),
        (os.path.join(TREE_DIR, "plugins"),
         os.path.join("plugins")),
        # Gate B (WIR-07): the install integrity manifest + its
        # detached signature ride with the frozen bundle so a
        # packaged app can verify itself (core/health/integrity.py).
        (os.path.join(TREE_DIR, "install_manifest.json"), "."),
        (os.path.join(TREE_DIR, "install_manifest.json.sig"), "."),
        # Commercial Phase 3 (extension-first): the browser
        # extension + native host ride with the frozen bundle so
        # the .app can register the host at startup
        # (core/browser/extension_route.ensure_browser_extension).
        # The store/ subdir (submission docs) rides along — a few
        # KB of text, and the build script lives with the files
        # it describes. The Mac launcher binary
        # (browser_extension/host_launcher, compiled from
        # host_launcher_mac.c before the freeze) rides in the
        # same directory; host_launcher.exe (Windows) rides along
        # unused. Frozen layout: Contents/Resources/_internal/
        # browser_extension (see the header table).
        (os.path.join(TREE_DIR, "browser_extension"),
         "browser_extension"),
        # GAPS-23 (F-V7): the gui/skills_catalog_data.py datas entry
        # is REMOVED — nothing reads that file as data anymore. The
        # catalogue tables live in core/catalogue_groups_data.py
        # (pure data, imported by the GUI shim and by
        # core/brain/domain_routers), so both modules ride in the
        # frozen bundle via PyInstaller's import tracing, not as
        # datas. If the core module is missing at runtime,
        # domain_routers falls back once to the embedded
        # core/catalogue_snapshot.py and logs loudly; the snapshot
        # is fallback-only, never the primary source.
    ] + _OAUTH_CODES_DATA,
    # Packaging batch (WIR-01): every module the frozen app can
    # reach ONLY through a dynamic import (importlib.import_module
    # with a string, __import__ with a variable/f-string, or a
    # loader helper called with string literals). PyInstaller's
    # static analysis follows plain import statements but NOT
    # these forms, so without this list a frozen build would
    # silently lack them. The list is derived, not hand-kept:
    # tests/test_packaging_drift.py re-derives it from the
    # current tree and fails on drift (GAPS-30, D-V8) — and
    # tests/test_mac_phase7_spec.py pins this spec's list as
    # derived - {pymonctl, pywinctl} + {objc, Foundation}
    # (see the header, deviation 4). Entries already reachable
    # statically are harmless duplicates.
    hiddenimports=[
# 122 entries
        "diskcache",
        "keyring",
        "sounddevice",
        "superqt",
        "AVFoundation",
        "AppKit",
        "ApplicationServices",
        "CoreAudio",
        "CoreFoundation",
        "Foundation",
        "Quartz",
        "objc",
        "threading",
        "voice_assistant.core.homeassistant",
        "voice_assistant.core.w8_wiring",
        "voice_assistant.core.voice.audio",
        "voice_assistant.core.voice.cloud_diag",
        "voice_assistant.core.health.capability_probes",
        "voice_assistant.core.desktop.clipboard_monitor",
        "voice_assistant.core.config",
        "voice_assistant.core.desktop.control",
        "voice_assistant.core.google_release",
        "voice_assistant.core.google_services",
        "voice_assistant.core.google_services_token",
        "voice_assistant.core.packaged_oauth",
        "voice_assistant.core.desktop.hotkeys",
        "voice_assistant.core.health.integrity",
        "voice_assistant.core.memory.learning",
        "voice_assistant.core.voice.lite_client",
        "voice_assistant.core.voice.live_client",
        "voice_assistant.core.voice.local_assets",
        "voice_assistant.core.voice.local_client",
        "voice_assistant.core.mcp_client",
        "voice_assistant.core.macos_permissions",
        "voice_assistant.core.memory.memory",
        "voice_assistant.core.voice.mic_doctor",
        "voice_assistant.core.brain.planner",
        "voice_assistant.core.brain.proof_chains",
        "voice_assistant.core.brain.turn_machine_input",
        "voice_assistant.core.plain_errors",
        "voice_assistant.core.platform",
        "voice_assistant.core.phone_link",
        "voice_assistant.core.plugin_loader",
        "voice_assistant.core.presence",
        "voice_assistant.core.coach",
        "voice_assistant.core.first_run_feedback",
        "voice_assistant.core.profiles",
        "voice_assistant.core.resilience.resilience_clock",
        "voice_assistant.core.resilience.resilience_connectivity",
        "voice_assistant.core.resilience.resilience_durability",
        "voice_assistant.core.resilience.resilience_offline",
        "voice_assistant.core.resilience.resilience_outbox",
        "voice_assistant.core.resilience.resilience_power",
        "voice_assistant.core.resilience.resilience_state",
        "voice_assistant.core.brain.routine_scheduler",
        "voice_assistant.core.scheduler",
        "voice_assistant.core.secrets_store",
        "voice_assistant.core.memory.session_summary",
        "voice_assistant.core.skills_admin",
        "voice_assistant.core.skills_creative",
        "voice_assistant.core.skills_creative_generate",
        "voice_assistant.core.skills_creative_play",
        "voice_assistant.core.skills_desktop_prefs",
        "voice_assistant.core.skills_desktop_layouts",
        "voice_assistant.core.skills_desktop_tiling",
        "voice_assistant.core.skills_dev",
        "voice_assistant.core.skills_display_settings",
        "voice_assistant.core.skills_screen_capture",
        "voice_assistant.core.skills_files_ops",
        "voice_assistant.core.skills_files_inspect",
        "voice_assistant.core.skills_files_media_ops",
        "voice_assistant.core.skills_files_recipes",
        "voice_assistant.core.skills_files_data",
        "voice_assistant.core.skills_fun",
        "voice_assistant.core.skills_fun_party",
        "voice_assistant.core.skills_games",
        "voice_assistant.core.skills_habits",
        "voice_assistant.core.skills_window_control",
        "voice_assistant.core.skills_kitchen",
        "voice_assistant.core.skills_media",
        "voice_assistant.core.skills_media_convert",
        "voice_assistant.core.skills_money",
        "voice_assistant.core.skills_music",
        "voice_assistant.core.skills_network",
        "voice_assistant.core.skills_network_diag",
        "voice_assistant.core.skills_network_wake_shares",
        "voice_assistant.core.skills_network_web_diag",
        "voice_assistant.core.skills_outdoors",
        "voice_assistant.core.skills_photo",
        "voice_assistant.core.skills_photo_effects",
        "voice_assistant.core.skills_productivity",
        "voice_assistant.core.skills_productivity_tools",
        "voice_assistant.core.skills_productivity_day",
        "voice_assistant.core.skills_productivity_logs",
        "voice_assistant.core.skills_senses_checks",
        "voice_assistant.core.skills_senses_reports",
        "voice_assistant.core.skills_smart",
        "voice_assistant.core.skills_smart_encode",
        "voice_assistant.core.skills_smart_chance",
        "voice_assistant.core.skills_smart_convert",
        "voice_assistant.core.skills_studio",
        "voice_assistant.core.skills_study",
        "voice_assistant.core.skills_system",
        "voice_assistant.core.skills_system_monitor",
        "voice_assistant.core.skills_system_inventory",
        "voice_assistant.core.skills_system_tuning",
        "voice_assistant.core.skills_system_bench",
        "voice_assistant.core.skills_system_health",
        "voice_assistant.core.skills_system_net_admin",
        "voice_assistant.core.skills_text",
        "voice_assistant.core.skills_travel",
        "voice_assistant.core.skills_web_research",
        "voice_assistant.core.skills_web_watch",
        "voice_assistant.core.skills_web_lookup",
        "voice_assistant.core.skills_words",
        "voice_assistant.core.funnel.tool_profiles",
        "voice_assistant.core.funnel.toolbox",
        "voice_assistant.core.funnel.tools_registry",
        "voice_assistant.core.funnel.tools_handlers",
        "voice_assistant.core.desktop.vision",
        "voice_assistant.core.voice.wake_word",
        "voice_assistant.core.watchers",
        "voice_assistant.gui.icons",
        "voice_assistant.gui.main_window",
        "voice_assistant.gui.onboarding",
        "voice_assistant.gui.resilience_status",
        "voice_assistant.gui.sounds",
        "voice_assistant.gui.style",
        "voice_assistant.gui.visualizer",
        "voice_assistant.core.agent_call",
        "voice_assistant.core.billing",
        "voice_assistant.core.bookings",
        "voice_assistant.core.browser.browser",
        "voice_assistant.core.ebook_library",
        "voice_assistant.core.game_server",
        "voice_assistant.core.ip_camera",
        "voice_assistant.core.lodging",
        "voice_assistant.core.mcp_registry",
        "voice_assistant.core.prompt_tune",
        "voice_assistant.core.security_scan",
        "voice_assistant.core.solar_yield",
        "voice_assistant.core.stage_lighting",
        "voice_assistant.core.wardrobe",
        "voice_assistant.gui.design_system.backdrop",
        "voice_assistant.gui.design_system.cards",
        "voice_assistant.gui.design_system.dialogs",
        "voice_assistant.gui.design_system.drawer",
        "voice_assistant.gui.design_system.empty",
        "voice_assistant.gui.design_system.error_state",
        "voice_assistant.gui.design_system.mission",
        "voice_assistant.gui.design_system.orbthumb",
        "voice_assistant.gui.design_system.panels",
        "voice_assistant.gui.design_system.pills",
        "voice_assistant.gui.design_system.progress",
        "voice_assistant.gui.design_system.radar",
        "voice_assistant.gui.design_system.statusstrip",
        "voice_assistant.gui.design_system.switches",
        "voice_assistant.gui.design_system.tabs",
        "voice_assistant.gui.design_system.telemetry",
        "voice_assistant.gui.design_system.toasts",
        # NOTE (merge to main, 2026-12-04): "whenever" and
        # "aiohappyeyeballs" were dropped from this list, mirroring
        # the Windows spec's Tier 0 decision. Both are
        # dynamic-optional loads via _load_optional in
        # core/resilience/resilience_swaps.py with stdlib
        # fallbacks, and neither is installed by the Mac workflow
        # (build-mac-dmg.yml installs requirements.txt only), so
        # the freeze would only warn "Hidden import ... not found"
        # and the frozen app would fall back anyway. Do NOT re-add
        # them here without also installing them in the workflow
        # (and updating MAC_HIDDENIMPORT_DROPS in
        # tests/test_mac_phase7_spec.py, which must match this
        # list exactly).
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="vyuk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch="universal2",
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(TREE_DIR, "installer", "vyuk-mac.icns"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="vyuk",
)

app = BUNDLE(
    coll,
    name="VYUK.app",
    icon=os.path.join(TREE_DIR, "installer", "vyuk-mac.icns"),
    bundle_identifier="com.vyuk",
    version="1.0.0",
    info_plist={
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1.0.0",
        # D-MAC-1: macOS 15 Sequoia and up. Tracks core/version.py
        # VERSION (same rule as vyuk.iss AppVersion); the Phase 7
        # spec test asserts equality, so bump both together.
        "LSMinimumSystemVersion": "15.0",
        # The mic permission prompt needs this key: without it
        # macOS denies microphone access with no prompt and no
        # useful error (the AVFoundation probe in
        # core/macos_permissions.py would report denied forever).
        # No camera key: VYUK does not use the camera on Mac.
        "NSMicrophoneUsageDescription": (
            "VYUK uses the microphone to hear your voice commands "
            "and to test the microphone during setup."
        ),
    },
)
