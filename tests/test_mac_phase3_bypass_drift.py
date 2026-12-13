"""Mac Phase 3 — bypass drift test (wrap-up).

The platform seam (core/platform/) is real, but most Windows-specific
code does not go through it (plan §3). This test pins the bypass
census so it can only change deliberately:

1. CENSUS: the set of files outside core/platform/ that really
   import a win32-family module or use ctypes.windll/WinDLL
   (AST-verified — grep alone inflates the count with comments,
   docstrings and "win32" string literals: grep says 105 files,
   AST says 79). Any file added to or removed from this set fails
   the test until the census below is updated on purpose.
   M1 reconciliation (2026-12-06): grep's 105 = the 79 AST files
   + 27 grep-only phantoms (comments/docstrings/string literals,
   e.g. core/skills_games_classic.py and
   core/funnel/tools_handlers_pack_core1.py mention pywinauto /
   pycaw only in a comment / description string — no win32 import,
   no windll use — so the scan correctly does NOT catch them and
   needs NO pattern change: a real win32 import added to either
   file later lands in the live set at once). The denominator
   for the disposition table is the AST 79, not grep's 105.
2. IMPORT SAFETY: no win32-family import and no windll/WinDLL use
   may execute at import time anywhere in the tree (module-level
   statements, recursing into module-level if/try — function and
   class bodies are deferred, so they are fine). Phase 1 proved
   this empirically (import main succeeds on Linux); this test
   enforces it structurally so a later change cannot re-break it.
3. DISPOSITIONS: every census file has one of (a) routed through
   the backend, (b) a named Mac implementation in the noted phase,
   or (c) an honest refusal (per-tool mapping/refusal in the noted
   phase). The (a) claim is verified mechanically below; (b)/(c)
   are the plan §3 assignments, pending field verification on a
   real Mac (D-MAC-6: no Mac exists yet).

Pure AST + pathlib: imports no app code, runs anywhere.
"""

from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# First component of a module whose import is Windows-only.
WIN32_FAMILY = frozenset({
    "win32api", "win32con", "win32gui", "win32process", "win32clipboard",
    "win32com", "win32cred", "win32ctypes", "win32print", "win32service",
    "win32event", "win32file", "win32security", "win32transaction",
    "win32timezone", "pywinauto", "pycaw", "comtypes", "winreg",
    "pywintypes",
})


def _is_win32_module(name: str) -> bool:
    first = name.split(".")[0]
    return first in WIN32_FAMILY or first.startswith("win32")


# The 79-file census (Mac Phase 3, base de7e6c0; +5 from the build branches merged to main 2026-12-04; +4 in Mac catch-up M1:
# core/backup.py, core/desktop/perception_adapter.py, core/screen_qa.py, gui/theme.py). Paths are relative
# to the repo root, forward slashes, sorted.
CENSUS = frozenset({
    "core/backup.py",
    "core/browser/bridge_host.py",
    "core/browser/browser_host_channel.py",
    "core/browser/extension_route.py",
    "core/browser/install_register.py",
    "core/browser/viewport_convert.py",
    "core/capture_guard.py",
    "core/daily_presence.py",
    "core/desktop/clipboard_monitor.py",
    "core/desktop/control_gesture.py",
    "core/desktop/control_plus.py",
    "core/desktop/control_plus_desktop.py",
    "core/desktop/control_plus_files.py",
    "core/desktop/control_plus_helpers.py",
    "core/desktop/control_plus_volume_network.py",
    "core/desktop/control_system.py",
    "core/desktop/control_window.py",
    "core/desktop/cursor_geometry.py",
    "core/desktop/cursor_input.py",
    "core/desktop/cursor_ops.py",
    "core/desktop/desktop_clipboard.py",
    "core/desktop/hotkeys.py",
    "core/desktop/keyring_store.py",
    "core/desktop/monitors.py",
    "core/desktop/perception_adapter.py",
    "core/desktop/uia_base.py",
    "core/desktop/uia_discover.py",
    "core/desktop/uia_engine.py",
    "core/desktop/uia_send.py",
    "core/desktop/vision_capture.py",
    "core/desktop/volume_control.py",
    "core/device_watch.py",
    "core/funnel/tools_handlers_command_url.py",
    "core/input_guard.py",
    "core/mmdevice.py",
    "core/os_motion.py",
    "core/phone_link.py",
    "core/platform_permission_probe.py",
    "core/presence.py",
    "core/resilience/resilience_power.py",
    "core/screen_qa.py",
    "core/secrets_store.py",
    "core/skills_desktop_layouts.py",
    "core/skills_desktop_prefs.py",
    "core/skills_desktop_tiling.py",
    "core/skills_display_settings.py",
    "core/skills_files2_pdf_files.py",
    "core/skills_games.py",
    "core/skills_hands3_window_focus.py",
    "core/skills_hands3_window_manip.py",
    "core/skills_media_audio.py",
    "core/skills_network_display_input.py",
    "core/skills_plus_apps_files.py",
    "core/skills_plus_devices.py",
    "core/skills_plus_voice_focus.py",
    "core/skills_screen_capture.py",
    "core/skills_smart.py",
    "core/skills_system2_devices.py",
    "core/skills_system3_hardware.py",
    "core/skills_system3_power.py",
    "core/skills_system6_diag.py",
    "core/skills_system_apps_startup.py",
    "core/skills_system_bench.py",
    "core/skills_system_env_disk.py",
    "core/skills_system_tuning.py",
    "core/social_send.py",
    "core/teach_observer.py",
    "core/theme_sync.py",
    "core/tool_outcome.py",
    "core/voice/audio_helpers.py",
    "core/wallpaper.py",
    "core/wallpaper_monitors.py",
    "core/watchers_file_privacy.py",
    "core/watchers_foreground_mic_camera.py",
    "gui/agent_overlay.py",
    "gui/dwm_backdrops.py",
    "gui/theme.py",
    "gui/window_widgets_helpers.py",
    "main.py",
})

# path -> (disposition, phase, note). Dispositions: "routed" (OS calls
# go through core.platform.get_backend(), or the file carries a Phase 1
# honest off-Windows guard), "mac-impl" (a Mac implementation is named
# for the phase), "refusal" (honest refusal / per-tool mapping in the
# phase). Phases are the Mac plan phases (1-8) / plan §11 (Linux).
DISPOSITIONS = {
    # (a) routed — verified mechanically in test_routed_files_really_route.
    "core/desktop/control_gesture.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/control_system.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/control_window.py": ("routed", 3, "calls _routed_backend; Phase 1 hardened"),
    "core/desktop/cursor_geometry.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/cursor_ops.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/uia_base.py": ("routed", 3, "calls _routed_backend; Phase 1 hardened"),
    "core/desktop/uia_discover.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/uia_engine.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/uia_send.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/vision_capture.py": ("routed", 3, "calls _routed_backend"),
    "core/desktop/control_plus_helpers.py": ("routed", 1, "Phase 1 honest off-Windows RuntimeError guard"),
    "core/skills_display_settings.py": ("routed", 1, "Phase 1 honest off-Windows RuntimeError guard"),
    "core/skills_hands3_window_manip.py": ("routed", 1, "Phase 1 honest off-Windows RuntimeError guard"),
    "core/input_guard.py": ("routed", 3, "password gate reaches the backend indirectly via core.desktop.uia._focused_element; pywinauto is the guarded Windows fallback"),
    # (b) Mac implementation named for the phase.
    "core/browser/bridge_host.py": ("mac-impl", 5, "Mac native host (Mach-O launcher)"),
    "core/browser/install_register.py": ("mac-impl", 5, "darwin manifest under ~/Library/Application Support"),
    "core/browser/viewport_convert.py": ("mac-impl", 5, "Mac native host"),
    "core/browser/browser_host_channel.py": ("mac-impl", 5, "Mac native host — registry check has a darwin equivalent; M1: DACL path guarded by os.name != 'nt', darwin app-data dir under ~/Library/Application Support"),
    "core/browser/extension_route.py": ("mac-impl", 5, "Mac native host routing"),
    "core/platform_permission_probe.py": ("mac-impl", 1, "Mac probe already exists: core/macos_permissions.py (TCC inventory)"),
    "core/desktop/keyring_store.py": ("mac-impl", 6, "Keychain"),
    "core/secrets_store.py": ("mac-impl", 6, "Keychain"),
    "core/presence.py": ("mac-impl", 6, "Login Items"),
    "core/daily_presence.py": ("mac-impl", 6, "Login Items"),
    "core/desktop/clipboard_monitor.py": ("mac-impl", 6, "pyperclip/Qt clipboard"),
    "core/desktop/perception_adapter.py": ("mac-impl", 3, "M1: observe() runs through the injected backend protocol; the default backend's sections route via MacNative in M3; the only windll use is COM init, now explicitly win32-guarded"),
    "core/desktop/desktop_clipboard.py": ("mac-impl", 6, "pyperclip/Qt clipboard"),
    "core/desktop/hotkeys.py": ("mac-impl", 6, "CGEventTap via pyobjc (Phase 6 Group B: no new dependency)"),
    "core/desktop/volume_control.py": ("mac-impl", 6, "CoreAudio master via core/platform/_macos_audio.py (Phase 6 Group A; D-MAC-9 master-only)"),
    "core/desktop/control_plus_volume_network.py": ("mac-impl", 6, "CoreAudio master via volume_control.set_master_volume (Phase 6 Group A)"),
    "core/skills_media_audio.py": ("mac-impl", 6, "CoreAudio master via _app_volume_darwin (Phase 6 Group A; D-MAC-9 master-only)"),
    # (c) honest refusal / per-tool mapping in the phase.
    "core/backup.py": ("refusal", 6, "M1: the Recycle Bin is Windows-only — _default_recycle_shell refuses honestly off win32 (explicit platform guard, lazy win32com import never fires on darwin); the rest of backup is portable"),
    "core/capture_guard.py": ("mac-impl", 3, "window enumeration for the capture denylist runs through desktop control; the only windll use is the win32-guarded process-name lookup, and unavailable enumeration fails closed until the Mac enumeration leg lands"),
    "core/screen_qa.py": ("mac-impl", 3, "M1: evidence providers are injectable and run through the platform capture backend in M3; the only windll use is COM init, now explicitly win32-guarded — never a crash at import on darwin"),
    "core/desktop/control_plus.py": ("refusal", 3, "plan §3 route-or-refuse; win32 code is function-level, import-safe"),
    "core/desktop/control_plus_desktop.py": ("refusal", 3, "plan §3 route-or-refuse; function-level, import-safe"),
    "core/desktop/control_plus_files.py": ("refusal", 3, "plan §3 route-or-refuse; function-level, import-safe"),
    "core/desktop/cursor_input.py": ("refusal", 3, "plan §3 route-or-refuse; SendInput engine behind routed callers only"),
    "core/desktop/monitors.py": ("refusal", 3, "plan §3 route-or-refuse; geometry now served by the backend on darwin"),
    "core/device_watch.py": ("refusal", 6, "MMDevice probe degrades honestly"),
    "core/mmdevice.py": ("refusal", 6, "MMDevice probe degrades honestly"),
    "core/os_motion.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/tool_outcome.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/watchers_file_privacy.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/watchers_foreground_mic_camera.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/wallpaper.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/wallpaper_monitors.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/theme_sync.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/social_send.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/resilience/resilience_power.py": ("refusal", 6, "per-tool mapping/refusal"),
    "core/skills_desktop_layouts.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_desktop_prefs.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_desktop_tiling.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_files2_pdf_files.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_hands3_window_focus.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_network_display_input.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_plus_apps_files.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_plus_devices.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_plus_voice_focus.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_screen_capture.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_smart.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system2_devices.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system3_hardware.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system3_power.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system6_diag.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system_apps_startup.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system_bench.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system_env_disk.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/skills_system_tuning.py": ("refusal", 6, "per-tool Mac mapping/refusal"),
    "core/funnel/tools_handlers_command_url.py": ("refusal", 6, "shell-launch needs Mac equivalents (open, no cmd.exe)"),
    "core/phone_link.py": ("refusal", 6, "Phone Link is a Windows app — driver refuses honestly off Windows; M1: every Windows call site is sys.platform-guarded (winreg probe, powershell, launch, and now the UIA methods too); the Mac story (companion vs refusal) is the catch-up M2 decision"),
    "core/skills_games.py": ("refusal", 6, "per-tool Mac mapping/refusal — game window focus via win32; M1: _pid_for_hwnd is explicitly win32-guarded, psutil/tasklist fallback is the portable path"),
    "core/teach_observer.py": ("refusal", 6, "per-tool Mac mapping/refusal — observation via win32 window messages; M1: start() refuses off Windows with OBSERVER_UNAVAILABLE_TEXT, stop() teardown is win32-guarded; the Mac observation leg (via MacNative) is M3"),
    "core/voice/audio_helpers.py": ("refusal", 6, "MMDevice probe degrades honestly"),
    "gui/agent_overlay.py": ("refusal", 6, "Mac variant or refusal"),
    "gui/dwm_backdrops.py": ("refusal", 1, "DWM already no-ops off Windows"),
    "gui/theme.py": ("mac-impl", 1, "M1: the grep hit is a real win32 import — winreg AppsUseLightTheme inside detect_system_mode() — but Qt styleHints().colorScheme() runs first and is the Mac path; the winreg fallback only fires when Qt gives no answer and degrades to Dark, never raises"),
    "gui/window_widgets_helpers.py": ("refusal", 6, "Mac variant or refusal"),
    "main.py": ("refusal", 1, "DPI call already no-ops off Windows"),
}

# Phase 1-hardened files: honest off-Windows RuntimeError guards
# (not _routed_backend callers). Verified by the guard check below.
_HARDENED = frozenset({
    "core/desktop/control_plus_helpers.py",
    "core/skills_display_settings.py",
    "core/skills_hands3_window_manip.py",
})

# Files whose OS calls reach the backend INDIRECTLY, through a routed
# module — path -> (routed module referenced, evidence string that
# must appear in the file). Verified by the check below.
_INDIRECTLY_ROUTED = {
    "core/input_guard.py": (
        "core.desktop.uia._focused_element",
        "_focused_element",
    ),
}


def _py_files():
    for root in ("core", "gui"):
        yield from sorted((REPO_ROOT / root).rglob("*.py"))
    yield REPO_ROOT / "main.py"
    yield REPO_ROOT / "doctor.py"


def _is_win32_import(node) -> bool:
    if isinstance(node, ast.Import):
        return any(_is_win32_module(a.name) for a in node.names)
    if isinstance(node, ast.ImportFrom) and node.module:
        return _is_win32_module(node.module)
    return False


def _import_time_nodes(tree):
    """Nodes that execute at import time: module-level statements,
    recursing into module-level if/try/with — but never into
    function/class bodies (their code is deferred)."""
    out = []

    def walk_block(stmts):
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                continue
            out.append(node)
            for _field, val in ast.iter_fields(node):
                if isinstance(val, list) and val \
                        and isinstance(val[0], ast.stmt):
                    walk_block(val)

    walk_block(tree.body)
    return out


def _scan():
    """Returns (census, import_time_imports, import_time_windll).

    census: files outside core/platform/ with a real win32-family
    import or a ctypes.windll/WinDLL use anywhere in the file.
    The import-time sets cover the whole tree (including
    core/platform/) — nothing may execute a win32 call at import.
    """
    census = set()
    bad_import = set()
    bad_windll = set()
    for path in _py_files():
        try:
            tree = ast.parse(path.read_text(errors="ignore"))
        except Exception:
            continue
        rel = str(path.relative_to(REPO_ROOT))
        in_platform = rel.startswith("core/platform/")
        for node in ast.walk(tree):
            if _is_win32_import(node):
                if not in_platform:
                    census.add(rel)
            if isinstance(node, ast.Attribute) \
                    and node.attr in ("windll", "WinDLL"):
                if not in_platform:
                    census.add(rel)
        for node in _import_time_nodes(tree):
            if _is_win32_import(node):
                bad_import.add(rel)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) \
                        and sub.attr in ("windll", "WinDLL"):
                    bad_windll.add(rel)
    return census, bad_import, bad_windll


def test_census_matches_live_tree():
    live, _, _ = _scan()
    added = sorted(live - CENSUS)
    removed = sorted(CENSUS - live)
    assert not added, (
        "New win32-family files appeared outside core/platform/ — "
        "either route them through the backend or add them to CENSUS "
        "with a disposition in DISPOSITIONS: " + ", ".join(added))
    assert not removed, (
        "Files left the win32 census — if the removal is deliberate, "
        "update CENSUS and drop their DISPOSITIONS entry: "
        + ", ".join(removed))
    assert len(CENSUS) == 79, f"census drifted to {len(CENSUS)} files"


def test_no_import_time_win32():
    _, bad_import, bad_windll = _scan()
    assert not bad_import, (
        "win32-family import executes at import time (a Mac import "
        "would crash) in: " + ", ".join(sorted(bad_import)))
    assert not bad_windll, (
        "ctypes.windll/WinDLL use executes at import time (absent "
        "off Windows) in: " + ", ".join(sorted(bad_windll)))


def test_every_census_file_has_disposition():
    missing = sorted(CENSUS - set(DISPOSITIONS))
    assert not missing, (
        "census files without a disposition (routed/mac-impl/refusal): "
        + ", ".join(missing))
    stale = sorted(set(DISPOSITIONS) - CENSUS)
    assert not stale, (
        "dispositions for files no longer in the census (drop them): "
        + ", ".join(stale))
    for path, (disp, phase, _note) in DISPOSITIONS.items():
        assert disp in ("routed", "mac-impl", "refusal"), \
            f"{path}: unknown disposition {disp!r}"
        assert isinstance(phase, int) and 1 <= phase <= 8, \
            f"{path}: phase {phase!r} is not a Mac plan phase"


def test_routed_files_really_route():
    for path, (disp, _phase, _note) in DISPOSITIONS.items():
        if disp != "routed":
            continue
        src = (REPO_ROOT / path).read_text(errors="ignore")
        if path in _HARDENED:
            assert "RuntimeError" in src and "Windows" in src, (
                f"{path}: claimed Phase 1 honest guard, but no "
                "RuntimeError/Windows guard found in the file")
        elif path in _INDIRECTLY_ROUTED:
            module, evidence = _INDIRECTLY_ROUTED[path]
            assert evidence in src, (
                f"{path}: claimed routed indirectly via {module}, "
                f"but {evidence!r} does not appear in the file")
        else:
            assert "_routed_backend" in src or "get_backend(" in src, (
                f"{path}: claimed routed through the backend, but "
                "neither _routed_backend nor get_backend( appears")
