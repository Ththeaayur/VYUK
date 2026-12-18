"""
Application Entrypoint for Commercial Voice AI Assistant.
Clean-room implementation. VYUK's own code is proprietary
(see LICENSE / EULA.txt) — not MIT (docstring corrected
v5.50, programme item 44; third-party licences live in
THIRD_PARTY_LICENSES.md).
"""

import os
import sys
import types
from pathlib import Path

# Keep the historical parent-path entry, and register the checkout
# root under its stable import name even when the folder is named VYUK.
parent_dir = Path(__file__).resolve().parent.parent
if str(parent_dir) not in sys.path:
    sys.path.insert(0, str(parent_dir))


def _register_source_package(package_root: Path) -> None:
    """Expose a source checkout as ``voice_assistant`` before app imports.

    A frozen build has no top-level ``core`` directory and uses the
    package collected by PyInstaller instead.
    """
    package_root = package_root.resolve()
    if not (package_root / "core").is_dir():
        return
    if "voice_assistant" not in sys.modules:
        package = types.ModuleType("voice_assistant")
        package.__path__ = [str(package_root)]
        sys.modules["voice_assistant"] = package


_register_source_package(Path(__file__).resolve().parent)


def _fatal_startup_message(exc_type, exc) -> str:
    import errno

    err = getattr(exc, "errno", None)
    if err == errno.ENOSPC:
        advice = (
            "Your disk is full, so VYUK could not save what it "
            "needs to start. Free up some space, then open VYUK "
            "again. Nothing was changed.")
    elif isinstance(exc, PermissionError) or err in (
            errno.EACCES, errno.EPERM, errno.EROFS):
        advice = (
            "VYUK could not write to its data folder. Check that "
            "your antivirus is not blocking VYUK and that the "
            "folder is not read-only, then open VYUK again. "
            "Reinstalling will not fix a blocked folder.")
    else:
        advice = (
            "Try opening VYUK again. If it keeps happening, "
            "reinstall VYUK or contact vyuk.support@gmail.com "
            "with this message.")
    try:
        from voice_assistant.core.plain_errors import plain_error_text
    except Exception:
        try:
            from core.plain_errors import plain_error_text
        except Exception:
            plain_error_text = None
    detail = plain_error_text(exc) if plain_error_text else (
        "Something went wrong while VYUK was starting.")
    return (
        "VYUK could not start.\n\n"
        f"{detail}\n\n"
        f"{advice}")


def _show_fatal_startup_error(exc_type, exc, tb) -> None:
    import traceback

    traceback.print_exception(exc_type, exc, tb)
    message = _fatal_startup_message(exc_type, exc)
    try:
        from PySide6.QtWidgets import QApplication

        from voice_assistant.gui.design_system.dialogs import HudDialog

        app = QApplication.instance() or QApplication(sys.argv)
        HudDialog.critical(None, "VYUK", message)
        return
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, message, "VYUK", 0x10)
        except Exception:
            pass


if __name__ == "__main__" and "-m" not in sys.argv[1:2] \
        and not (len(sys.argv) >= 2
                 and sys.argv[1].replace("\\", "/").endswith(
                     "kokoro_child.py")):
    sys.excepthook = _show_fatal_startup_error


def _set_process_dpi_awareness() -> None:
    """Process DPI awareness (v5.54, Wave 0 — UI-48(c), the
    source-side half of the DPI stack; the frozen exe's manifest
    half is Wave 10's). Asks Windows for PER_MONITOR_AWARE_V2
    BEFORE Qt is imported, let alone given a window to create:
    the process's awareness is fixed at first use, and a
    python-hosted process starts only system-aware, which is
    how her layout used to be bitmap-stretched (and her text
    blurred/clipped) on 125%/150% displays. Fallback chain for
    older Windows: shcore's per-monitor awareness, then the
    legacy system-aware call. A no-op off Windows (this module
    is imported by tooling on other OSes); never raises — a
    failed call leaves exactly the pre-v5.54 behaviour."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4.
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(-4)):
            return
    except Exception:  # noqa: BLE001 — fall through to shcore
        pass
    try:
        import ctypes

        # PROCESS_PER_MONITOR_DPI_AWARE == 2 (Windows 8.1+).
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except Exception:  # noqa: BLE001 — fall through to legacy
        pass
    try:
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001 — awareness stays as it was
        pass


_set_process_dpi_awareness()

# Frozen bridge-host dispatch (Tier 5 C-H7): the native-messaging
# launcher spawns "<PythonPath> -m core.browser.bridge_host", and
# in the frozen build PythonPath IS vyuk.exe — no python.exe is
# bundled (installer/vyuk.spec collects none; on macOS the frozen
# binary is the .app's Contents/MacOS/vyuk, spawned by
# browser_extension/host_launcher_mac). Before any Qt import,
# honour that argv so the frozen exe itself serves as the bridge
# host instead of launching a second VYUK GUI. The dual-import
# shape mirrors the rest of the tree (the running app may know
# the package as voice_assistant.core or as top-level core).
# Chrome's appended argv (origin + --parent-window) passes
# through to bridge_host.main, which logs the origin.
if (len(sys.argv) >= 3 and sys.argv[1] == "-m"
        and sys.argv[2] == "core.browser.bridge_host"):
    try:
        from voice_assistant.core.browser import (
            bridge_host as _bridge_host)
    except Exception:  # noqa: BLE001 — dual-import trap
        from core.browser import bridge_host as _bridge_host
    raise SystemExit(_bridge_host.main(sys.argv[3:]))


def _is_kokoro_child_argv(arg: str) -> bool:
    """True when argv[1] is the Kokoro child script path the launcher
    spawns (see the dispatch below). Frozen, any path ending in
    kokoro_child.py is the launcher re-invoking this entry point
    (sys.executable is vyuk.exe there). Unfrozen, only the real tree
    path (.../core/desktop/kokoro_child.py) matches, so a stray file
    of the same name handed to VYUK some other way (e.g. Send to
    VYUK) is never hijacked into the child."""
    name = arg.replace("\\", "/")
    if not name.endswith("kokoro_child.py"):
        return False
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        return True
    return name.endswith("core/desktop/kokoro_child.py")


# Frozen Kokoro-child dispatch (run #35, audit G2+G3): the Kokoro
# voice child is NOT spawned as "-m ..." — core/desktop/kokoro_isolate.py
# KokoroChild._spawn runs [sys.executable, <...>/kokoro_child.py]
# (_default_python, kokoro_isolate.py:153-157, is VYUK_KOKORO_PYTHON or
# sys.executable; _child_script_path, kokoro_isolate.py:149-150, is the
# kokoro_child.py sitting next to kokoro_isolate.py; _spawn,
# kokoro_isolate.py:323, Popen()s the two at :351 with no extra args,
# and both production callers construct KokoroChild() with no
# arguments — kokoro_voice.py:457, local_client_voices.py:264). In a
# frozen build sys.executable IS vyuk.exe, so the launcher re-invokes
# this very entry point with the child script path as argv[1] — and
# this dispatch, before any Qt import, turns that invocation into the
# Kokoro child instead of a second VYUK GUI. The "-m
# core.desktop.kokoro_child" form is honoured too (same shape as the
# bridge_host dispatch above), in case the launcher ever switches to
# it. kokoro_child.main() takes no argv (the protocol is JSON lines
# on stdin) and returns 0 on stdin EOF. The import runs ONLY in this
# child process: the GUI process never imports kokoro_child, and
# kokoro_child itself imports kokoro-onnx only inside main(), so the
# GPL isolation (tests/test_kokoro_isolate.py) is unchanged. No
# launcher change was needed — the dispatch alone works, because
# Popen passes the script path through as argv even when the file
# itself lives inside the frozen bundle rather than on disk. This
# half still needs the spec half (G2 collection): the frozen build
# must contain core.desktop.kokoro_child, or the import below fails
# and the child exits non-zero with the traceback.
if ((len(sys.argv) >= 2 and _is_kokoro_child_argv(sys.argv[1]))
        or (len(sys.argv) >= 3 and sys.argv[1] == "-m"
            and sys.argv[2] in ("core.desktop.kokoro_child",
                                "voice_assistant.core.desktop.kokoro_child"))):
    try:
        from voice_assistant.core.desktop import (
            kokoro_child as _kokoro_child)
    except Exception:  # noqa: BLE001 — dual-import trap
        from core.desktop import kokoro_child as _kokoro_child
    raise SystemExit(_kokoro_child.main())

if (len(sys.argv) >= 3 and sys.argv[1] == "-m"
        and sys.argv[2] in ("core.loopback_worker",
                            "voice_assistant.core.loopback_worker")):
    try:
        from voice_assistant.core import (
            loopback_worker as _loopback_worker)
    except Exception:
        from core import loopback_worker as _loopback_worker
    raise SystemExit(_loopback_worker.main(sys.argv[3:]))

# Presence (v2.1) / Mac Phase 6 (Group C): the auto-start entry
# (Windows Run key, macOS launchd plist — core/presence.py)
# launches VYUK with --minimized. Translate the flag into the env var
# the window reads BEFORE the gui app is imported/constructed.
# Platform-neutral by design: on macOS the same translation hides
# the window to tray / mini orb at a minimized launch.
if "--minimized" in sys.argv:
    os.environ["NOVA_START_MINIMIZED"] = "1"

# Wave 4c (W-74) — voice setup mode: the installer launches
# `vyuk.exe --voice-setup` after install (installer/vyuk.iss
# [Run]) and the flag becomes the env var the window reads
# BEFORE the gui app is imported/constructed — the same
# translation as --minimized above, so the mode survives the
# process boundary and a programmatic launch alike. The GUI
# (gui/window_shell_onboarding.py _run_onboarding) starts the
# voice driver when it sees it; without the flag nothing
# changes. VYUK_VOICE_SETUP=1 set directly works too.
if "--voice-setup" in sys.argv:
    os.environ["VYUK_VOICE_SETUP"] = "1"

# Commercial Phase 3 (extension-first): the installer runs
# `vyuk.exe --register-browser-host` after install to write
# the native-messaging host manifest + registry keys before
# first run. It registers and exits — no window, no Qt app —
# so it is handled HERE, before the PySide6 imports below:
# this path must never depend on Qt importing cleanly.
# (The same flag is also handled inside main() for
# programmatic callers; this early block is the script path.
# The __name__ guard keeps importing this module side-effect
# free for tooling that imports it with the flag in sys.argv.)
if __name__ == "__main__" and "--register-browser-host" in sys.argv:
    try:
        from voice_assistant.core.browser import (
            install_register as _reg)
        _ok, _message = _reg.register_browser_host()
        print(f"[browser] register: ok={_ok} {_message}")
        sys.exit(0 if _ok else 1)
    except Exception as exc:  # noqa: BLE001 — report, exit 1
        print(f"[browser] register failed: {exc}")
        sys.exit(1)

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from voice_assistant.core import presence
# GAPS-28 (G-V8): the service layer owns the background services'
# lifecycle; main.py constructs it before the window and passes it in.
from voice_assistant.core.service_host import ServiceHost
from voice_assistant.gui.design_system.dialogs import HudDialog
from voice_assistant.gui.main_window import MainWindow
from voice_assistant.gui.style import load_bundled_fonts


def main():
    # Mac Phase 1: the Mac plan pins Python 3.12 (same as the
    # Windows build). On macOS a different interpreter refuses
    # loudly with the version found — never a "works on any
    # Python" claim, never a mid-launch failure. Darwin-only:
    # Windows/Linux source runs keep their existing behaviour.
    if sys.platform == "darwin" and sys.version_info[:2] != (3, 12):
        v = sys.version_info
        print(f"[python] VYUK on macOS needs Python 3.12 — this "
              f"interpreter is Python {v[0]}.{v[1]}.{v[2]}; "
              f"install Python 3.12 and re-run")
        return 2
    # Commercial Phase 3 (extension-first): the installer runs
    # `vyuk.exe --register-browser-host` after install to write
    # the native-messaging host manifest + registry keys before
    # first run. It registers and exits — no window, no Qt app —
    # so it runs before anything else constructs. A failure
    # exits non-zero (the installer treats it as best-effort);
    # VYUK re-registers on every normal start anyway.
    if "--register-browser-host" in sys.argv:
        try:
            from voice_assistant.core.browser import (
                install_register as _reg)
            ok, message = _reg.register_browser_host()
            print(f"[browser] register: ok={ok} {message}")
            return 0 if ok else 1
        except Exception as exc:  # noqa: BLE001 — report, exit 1
            print(f"[browser] register failed: {exc}")
            return 1
    # High DPI screen support. The rounding policy is pinned
    # DELIBERATELY (v5.54, Wave 0 — wave 8 UI-49): PassThrough,
    # never Round — Round is a DIAGNOSTIC for isolating a
    # scaling defect on a misbehaving machine, not a shipped
    # setting. The layout side of the DPI stack (font-metric
    # fitting, one coordinate system, per-window DPR) is pinned
    # by the v5.54 scaling rig (test_v554_dpi_rig).
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("VYUK AI Assistant")
    app.setOrganizationName("NovaAI")
    try:
        from voice_assistant.gui.accessibility import (
            install_accessibility)

        install_accessibility(app)
    except Exception:
        pass

    # Bundled Sora: register the packaged faces, then make Sora
    # the application font (10 pt ≈ the stylesheet's 13 px body) so
    # text drawn outside the QSS — menus, dialogs, tooltips — matches
    # the window. Silent no-op if the font files are missing.
    load_bundled_fonts()
    app.setFont(QFont("Sora", 10))

    # Single instance (v2.1): a second copy would fight the first over
    # the microphone and the local-brain port — point at the running
    # one and exit quietly instead. The lock object must stay
    # referenced for the life of the process, hence storing it on app.
    # Phase 19 item 11 (D2): "Send to VYUK" — a file path on the
    # command line is a handover, not a second launch. When VYUK is
    # already running, the paths go to the send-to inbox and this
    # launch exits; the running instance polls the inbox and picks
    # them up as current-file context.
    sent_files = [a for a in sys.argv[1:] if os.path.isfile(a)]
    # Guarded: a lock failure (temp-dir / QLockFile error) must never
    # kill startup — fail open and proceed without the lock, using
    # the same fail-open dummy acquire_single_instance itself
    # returns when Qt is absent. Only the None return means another
    # instance is already running.
    try:
        instance_lock = presence.acquire_single_instance()
    except Exception as exc:  # noqa: BLE001 — fail open, proceed without the lock
        print(f"[presence] single-instance lock failed, "
              f"continuing without it: {exc}")
        instance_lock = presence._FailOpenLock()
    if instance_lock is None:
        if sent_files:
            delivered = False
            try:
                from voice_assistant.core.file_qa import (
                    deliver_to_running_instance)
                result = deliver_to_running_instance(sent_files)
                delivered = bool(
                    isinstance(result, dict)
                    and result.get("delivered"))
            except Exception:  # noqa: BLE001 — handoff never raises
                delivered = False
            HudDialog.information(
                None,
                "VYUK",
                "VYUK is already running — your file was handed to "
                "it. Ask it about the file by voice."
                if delivered else
                "VYUK is already running, but your file could not "
                "be handed to it. Open VYUK and hand the file "
                "over again.",
            )
        else:
            HudDialog.information(
                None,
                "VYUK",
                "VYUK is already running — check your tray/mini orb.",
            )
        return
    app.nova_instance_lock = instance_lock

    # Auto-update (v5.2): apply an update staged by a previous run
    # BEFORE anything else constructs. Guarded end to end — the
    # updater reports outcomes as state dicts and logs them to
    # data/activity.log itself; an exception here must never stop
    # VYUK from starting, so the whole call is wrapped and any
    # failure just prints and falls through to a normal launch.
    try:
        from voice_assistant.core.health import updater  # Phase 3 H1: moved to core/health/

        _update_result = updater.apply_staged()
    except Exception as exc:  # noqa: BLE001 — startup survives the updater
        print(f"[updater] apply_staged failed, starting normally: {exc}")
        _update_result = None
    # Updates Phase 4 (U-07, D-UPD-04) — first-boot health gate:
    # the first launch after an apply runs the gate BEFORE the
    # main window constructs. A failed boot restores the backup
    # tree, marks the version bad, and stages a plain-words
    # notice (shown after window.show() below); the old version
    # then opens. The gate never runs on a frozen Mac apply —
    # that result carries "relaunch_bundle" and the new bundle
    # is launched instead — and a gate that errors (rather than
    # fails) lets the app open anyway (fail-open), so the result
    # is only replaced when the gate actually rolled back.
    # Guarded end to end, like the apply above: a gate failure
    # must never stop VYUK from starting.
    try:
        if isinstance(_update_result, dict) and \
                _update_result.get("state") == "applied" and \
                "relaunch_bundle" not in _update_result:
            from voice_assistant.core.health import (
                updater_first_boot as _first_boot)

            _gate_result = _first_boot.run_first_boot_gate(
                _update_result)
            if isinstance(_gate_result, dict) and \
                    _gate_result.get("state") == "rolled_back":
                _update_result = _gate_result
            elif isinstance(_gate_result, dict) and \
                    _gate_result.get("state") == "error":
                print(f"[updater] first-boot gate could not "
                      f"restore the old build: "
                      f"{_gate_result.get('detail')}")
    except Exception as exc:  # noqa: BLE001 — startup survives the gate
        print(f"[updater] first-boot gate failed, starting normally: {exc}")
    # Mac Phase 7 (Group C): on a frozen Mac run a successful
    # apply swapped the .app bundle, so this process is the OLD
    # binary and its bundle has moved — continuing would fail
    # the first lazy import from the old bundle path. Hand off
    # to the new bundle and exit instead of opening the old
    # window. If the relaunch itself fails, exit 1 with a
    # plain-words message rather than launching a broken old
    # window; the new VYUK.app is already in place and can be
    # opened by hand. Windows results never carry
    # "relaunch_bundle", so this branch is a no-op there.
    if isinstance(_update_result, dict) and \
            _update_result.get("state") == "applied" and \
            _update_result.get("relaunch_bundle"):
        _new_bundle = Path(_update_result["relaunch_bundle"])
        try:
            from voice_assistant.core.health import updater_mac

            _relaunched = updater_mac.relaunch_bundle(_new_bundle)
        except Exception as exc:  # noqa: BLE001 — a failed relaunch exits
            _relaunched = False
            print(f"[updater] relaunch failed: {exc}")
        if _relaunched:
            return 0
        print(f"[updater] the new VYUK is installed at {_new_bundle} "
              f"but could not be launched automatically — open it "
              f"by hand.")
        return 1

    # Second person (Phase 15, 15.5): point the stores at the
    # active profile's data root BEFORE anything constructs one.
    # apply_active_profile reads profiles/active.json, sets the
    # disk index's data dir, and clears the in-run switch record;
    # the other stores consult the same resolver at call time.
    # Guarded end to end — a profiles failure must never stop
    # VYUK from starting, and the resolver falls back to the
    # single data dir on its own.
    try:
        from voice_assistant.core import profiles as _profiles

        _profile_root = _profiles.apply_active_profile()
        print(f"[profiles] data root: {_profile_root}")
    except Exception as exc:  # noqa: BLE001 — startup survives profiles
        print(f"[profiles] apply_active_profile failed, starting normally: {exc}")

    # Undo store (Wave 4b, W-13): the shared undo store is
    # configured at startup — not on first Doctor-page visit —
    # so a voice-only session that never opens Doctor still gets
    # "Undo that". Same store path the Doctor page configures
    # (data/undo_w3.json); configure_undo is idempotent for the
    # same path, so the Doctor page's later call is a no-op. The
    # restorers are registered here too: a configured store with
    # no restorer answers every undo with "no restorer
    # registered" (the file-write and settings-change classes),
    # so the store alone would not make the voice proof pass.
    # Same posture as the blocks around it: a failure never stops
    # VYUK from starting — the session just has no undo store,
    # exactly as today, and undo_status says so honestly.
    try:
        from voice_assistant.core import config as _config_mod

        try:
            from voice_assistant.core.gui_facade import (
                resilience_gate as _rg)
        except Exception:  # noqa: BLE001 — same fallback as Doctor
            from core.gui_facade import resilience_gate as _rg
        _rg.configure_resilience(
            str(_config_mod.DATA_DIR / "resilience_w3"))
        _rg.configure_undo(str(_config_mod.DATA_DIR / "undo_w3.json"))
        try:
            from voice_assistant.core.gui_facade import (
                undo_producers_p1 as _prod)
        except Exception:  # noqa: BLE001 — same fallback as Doctor
            try:
                from core.gui_facade import undo_producers_p1 as _prod
            except Exception:  # noqa: BLE001 — no producers, no undo
                _prod = None
        if _prod is not None:
            try:
                _prod.ensure_producers_registered()
            except Exception:  # noqa: BLE001 — status still renders
                pass
        try:
            from voice_assistant.core.gui_facade import (
                undo_completion as _undo7)
        except Exception:  # noqa: BLE001 — same fallback as Doctor
            try:
                from core.gui_facade import undo_completion as _undo7
            except Exception:  # noqa: BLE001 — no completions, no undo
                _undo7 = None
        if _undo7 is not None:
            try:
                _undo7.ensure_undo_completion_registered()
            except Exception:  # noqa: BLE001 — status still renders
                pass
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[undo] configure_undo failed, starting normally: {exc}")

    # Install-tree integrity (v5.47, programme item 10): verify the
    # program files on disk against the signed install manifest
    # (core/health/integrity.py) and log any problem loudly. It
    # used to run HERE, before the window existed — but it hashes
    # 1,208 files (0.74 s in the lab, more on a Windows disk), so
    # every launch paid it before first paint (Fix 6, 2026-11-05).
    # The check is report-only and never blocks startup, so it now
    # runs on a daemon thread AFTER window.show() below — the same
    # check, the same loud logging, just not on the launch path.
    # (The import stays here so the deferred thread below can
    # close over the bound name; a failed import leaves the
    # deferred thread to report and move on.)
    _integrity = None
    try:
        from voice_assistant.core.health import integrity as _integrity  # Phase 3 H1: moved to core/health/
    except Exception as exc:  # noqa: BLE001 — startup survives the check
        print(f"[integrity] check failed, starting normally: {exc}")

    # Milestone log (v5.54, Wave 0 — WF-55's recording
    # dependency): record the launch firsts (the install's
    # first-run date; the first launch of this version) into
    # data/milestones.jsonl. Recording starts now because a
    # milestone not written on the day can never be backfilled;
    # the resurfacing UI is Wave 9's. Exactly the posture above:
    # report, never block.
    try:
        from voice_assistant.core import milestones
        from voice_assistant.core.version import VERSION

        milestones.record_startup(VERSION)
    except Exception as exc:  # noqa: BLE001 — startup survives the log
        print(f"[milestones] startup record failed, starting normally: {exc}")

    # Crash reports (loophole batch 7, #6): install the opt-in
    # crash hook — an uncaught exception records only its
    # signature (type + first app-tree frame, never the message,
    # never what was said or done) to data/crash_signatures.jsonl,
    # and only while Settings → Feedback & crash reports is on.
    # The hook reads the config field live at crash time, so
    # flipping the toggle on mid-session arms it at once. Same
    # posture as the blocks around it: a failed install never
    # stops VYUK from starting.
    try:
        from voice_assistant.core.feedback_report import (
            install_crash_hook,
        )

        install_crash_hook()
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[feedback] crash hook install failed, "
              f"starting normally: {exc}")

    # Installer Phase 4 (I1): the unclean-exit marker — a first-run
    # crash is invisible to the opt-in signature path (recording
    # defaults off), so the marker is the only record a vanished
    # first run leaves: written here at boot, removed only when
    # the event loop returns normally (see the clear below).
    # It says nothing about what happened — only that the last
    # run did not shut down cleanly. Same posture: a failed
    # install never stops VYUK from starting.
    try:
        from voice_assistant.core import crash_dialog as _cd

        _cd.mark_run_started()
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[feedback] unclean-exit marker failed, starting "
              f"normally: {exc}")

    # Windows-profile identity (Triage Wire Build 3 — BZ-7.6):
    # resolve whose OS profile the session runs as and report it.
    # Exactly the posture above — report, never block: on a
    # non-Windows machine, or when no profile resolves, the
    # identity is reported as unavailable, never guessed.
    try:
        from voice_assistant.core import triage3_identity_redact_select as _t3

        _ident = _t3.startup_identity()
        if _ident["status"] == "ok":
            _i = _ident["identity"]
            print(f"[identity] {_i['username']} ({_i['source']})")
        else:
            print(f"[identity] unavailable: {_ident['message']}")
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[identity] check failed, starting normally: {exc}")

    # Safe mode (v5.65, Wave 10 — PF-11): env VYUK_SAFE_MODE or the
    # data/safe_mode.flag file forces the minimal configuration —
    # local brain, builtin backend, no watchers (the window's
    # _init_watchers guard reads the same flag). The config
    # singleton already exists by now, so the wiring sets its
    # fields directly; env alone would not reach it. Guarded end
    # to end — a safe-mode failure must never stop the launch.
    try:
        from voice_assistant.core import config as _config_mod
        from voice_assistant.core import w10_wiring as _w10

        _safe = _w10.apply_safe_mode(_config_mod.config,
                                     data_dir=str(_config_mod.DATA_DIR))
        if _safe["active"]:
            print(f"[safe-mode] active via {_safe['sources']}: "
                  "local brain, builtin backend, watchers and "
                  "telemetry off; exit from the Doctor page, "
                  "then restart")
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[safe-mode] check failed, starting normally: {exc}")

    # Browser extension (commercial Phase 3, extension-first):
    # register the native host (re-written every start), start
    # the localhost channel so the rendezvous file exists, and
    # register the extension route probe so click_anywhere sees
    # the route live. Guarded end to end — a failure never stops
    # the launch; the route simply stays unavailable until its
    # host lands, and the connect widget says so.
    try:
        from voice_assistant.core.browser import (
            extension_route as _ext_route)
        _ext = _ext_route.ensure_browser_extension()
        print(f"[browser] host: {_ext['host_message']}; "
              f"channel: {_ext['channel_message']}")
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[browser] extension wiring failed, starting "
              f"normally: {exc}")

    # Capability probes (v5.54, Wave 0 — EY-H1's report-only
    # leg): a few seconds after startup, probe the bundled
    # capabilities for ACTUALLY working (the OCR legs here; the
    # VLM leg loads a multi-GB model and stays doctor-only) and
    # write the one-line verdict to the senses timeline.
    # Deferred on a daemon thread so the launch never pays for
    # it; strictly report-only — nothing here repairs, downloads
    # or reconfigures anything (the repair leg is Wave 10's).
    try:
        import threading as _threading

        def _deferred_capability_probes():
            try:
                import time as _time

                _time.sleep(12)
                from voice_assistant.core.health import capability_probes  # Phase 3 H1: moved to core/health/
                from voice_assistant.core import senses_log

                _results = capability_probes.run_probes(
                    include_vlm=False)
                _line = capability_probes.summary_line(_results)
                print(f"[probes] {_line}")
                senses_log.append_event("capability_probes", _line)
            except Exception:  # noqa: BLE001 — probes never
                pass  # disturb the session

        _threading.Thread(target=_deferred_capability_probes,
                          name="vyuk-capability-probes",
                          daemon=True).start()
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[probes] could not schedule the capability "
              f"probes, starting normally: {exc}")


    if sent_files:
        try:
            from voice_assistant.core.file_qa import set_current_files
            set_current_files(sent_files)
        except Exception:  # noqa: BLE001 — a failed handover never
            pass  # blocks startup; the user can hand the file again.

    window = MainWindow(service_host=ServiceHost())
    window.show()

    # Updates Phase 4 — startup update notice: an apply-time
    # rollback (first-boot gate, user rollback completing,
    # interrupted apply, mid-swap failure) stages one
    # plain-words line in data/update_startup_notice.json
    # before any window exists to show it. Show it once, here,
    # right after first paint, and consume it — the file is
    # deleted on read, so it never repeats. Guarded end to end:
    # a notice failure never breaks the launch.
    try:
        from voice_assistant.core.health import (
            updater_records as _upd_records)

        _update_notice = _upd_records.read_and_clear_startup_notice()
        if _update_notice:
            HudDialog.information(window, "VYUK", _update_notice)
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[updater] startup notice failed: {exc}")

    # 10g (F8): warm the Whisper model on its own daemon thread,
    # right after first paint — the first voice turn then starts
    # warm instead of paying the model load mid-turn. A separate
    # thread (not the deferred-startup-checks thread below): a
    # model load there would delay the integrity check behind it.
    # Guarded end to end; never breaks launch. On a first launch
    # without the model this triggers the same bounded download
    # first use would have triggered, just earlier.
    try:
        import threading as _threading

        def _warm_whisper_model():
            try:
                from voice_assistant.core.voice import asr as _asr

                _status = _asr.warm_whisper_model()
                print(f"[STT] Whisper warm-up: {_status['status']} "
                      f"({_status.get('model') or 'default'})")
            except Exception as exc:  # noqa: BLE001 — never breaks launch
                print(f"[STT] Whisper warm-up failed: {exc}")

        _threading.Thread(target=_warm_whisper_model,
                          name="vyuk-whisper-warmup",
                          daemon=True).start()
    except Exception:  # noqa: BLE001 — startup survives
        pass

    # Corrupt memory DB (round-3 C3-F2): if the memory store found
    # data/assistant.db damaged at import, it quarantined the file
    # and started fresh — the app must say so plainly and offer the
    # repair, instead of starting silent on an empty memory. Yes
    # tries to recover the facts (never deletes the old file); No
    # starts fresh and records the choice next to the kept file.
    # Guarded end to end — a notice failure must never break the
    # launch (the store itself already imported cleanly).
    try:
        from voice_assistant.core.memory.memory import (
            memory_store as _memory_store)

        if _memory_store.corrupt_db_detected:
            _recover = HudDialog.confirm(
                window, "VYUK",
                _memory_store.corruption_notice(),
                default=True)
            if _recover:
                _repaired = _memory_store.repair_from_quarantine()
                HudDialog.information(
                    window, "VYUK",
                    _memory_store.repair_notice(_repaired))
            else:
                _memory_store.declare_quarantine_lost()
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[memory] corrupt-DB notice failed: {exc}")

    # Corrupt permission-grants store (round-3 C3-F3): if the
    # grants file is damaged, permissions read as their safe
    # defaults (microphone/camera denied) with no signal — the
    # app must say so plainly and offer to set the damaged file
    # aside and start fresh, instead of leaving the user
    # wondering why the mic stays off. Yes quarantines the file
    # (bytes kept alongside) so Settings can be set again; No
    # leaves the file in place and the notice repeats next
    # launch. Guarded end to end — a notice failure must never
    # break the launch.
    try:
        from voice_assistant.core import permission_grants as _pg

        if _pg.corruption_state() is not None:
            _quarantine = HudDialog.confirm(
                window, "VYUK",
                _pg.corruption_notice(),
                default=True)
            if _quarantine:
                _kept = _pg.quarantine_corrupt_store()
                HudDialog.information(
                    window, "VYUK",
                    "Your permission settings will start fresh — the "
                    f"damaged file was set aside as {_kept or 'a backup'} "
                    "so nothing was deleted. Set your permissions "
                    "again in Settings.")
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[grants] corrupt-store notice failed: {exc}")

    # Corrupt settings file (round-3 C3-F3): if Nova.conf is
    # damaged, every setting reads as its default with no
    # signal — the app must say so plainly and offer to set the
    # damaged file aside and start fresh. Same shape as the
    # grants notice above: Yes quarantines the file (bytes kept
    # alongside); No leaves it in place and the notice repeats
    # next launch (the next settings change would quarantine it
    # anyway). Guarded end to end.
    try:
        from voice_assistant.core import config_spec as _cs

        if _cs.qsettings_corruption_state() is not None:
            _quarantine = HudDialog.confirm(
                window, "VYUK",
                _cs.qsettings_corruption_notice(),
                default=True)
            if _quarantine:
                _kept = _cs.qsettings_quarantine_corrupt()
                HudDialog.information(
                    window, "VYUK",
                    "Your settings will start fresh — the damaged "
                    f"file was set aside as {_kept or 'a backup'} "
                    "so nothing was deleted.")
    except Exception as exc:  # noqa: BLE001 — startup survives
        print(f"[settings] corrupt-conf notice failed: {exc}")

    # Deferred startup checks (Fix 6, 2026-11-05 — see the integrity
    # note above): the install-tree hash (0.74 s in the lab) runs
    # here, on a daemon thread AFTER first paint, so the launch
    # never waits for it; the activity log is rotated in the same
    # pass (cap 1 MB, keep the newest 2,000 lines — core/perf.py).
    # Both are report-only and never break the launch.
    try:
        import threading as _threading

        def _deferred_startup_checks():
            if _integrity is not None:
                try:
                    _integrity.check_and_log()
                except Exception as exc:  # noqa: BLE001 — never breaks launch
                    print(f"[integrity] check failed: {exc}")
            try:
                from voice_assistant.core import perf as _perf

                _perf.rotate_activity_log()
            except Exception:  # noqa: BLE001 — rotation never breaks launch
                pass
            # W-75 (timeline retention): compact on startup too —
            # the once-a-day guard inside maybe_compact_timeline
            # makes this safe to repeat, and it covers a machine
            # that only ever runs for short sessions.
            try:
                from voice_assistant.core import senses_log as _sl

                _sl.maybe_compact_timeline()
            except Exception:  # noqa: BLE001 — compaction never breaks launch
                pass

        _threading.Thread(target=_deferred_startup_checks,
                          name="vyuk-startup-checks",
                          daemon=True).start()
    except Exception:  # noqa: BLE001 — startup survives
        pass

    # Agent overlay (Command Deck Phase F, libwiring sweep): until
    # this call the overlay existed only in tests — no product code
    # instantiated it. Creating it here attaches it to the state
    # bus for real runs. Guarded: an overlay failure must never
    # break the launch, and killing it on exit never stops an
    # action (guide S9).
    try:
        from voice_assistant.gui.agent_overlay import (
            create_and_attach_overlay as _attach_overlay)
        _overlay, _overlay_status = _attach_overlay()
        window.agent_overlay = _overlay
        try:
            _app = QApplication.instance()
            if _app is not None and _overlay is not None:
                _app.aboutToQuit.connect(_overlay.kill)
        except Exception:  # noqa: BLE001 — teardown hook is best-effort
            pass
    except Exception:  # noqa: BLE001 — overlay never breaks launch
        pass

    # Telemetry (GAPS-27, M-V8): the enable path for the dev-only
    # local-file telemetry. OFF by default behind explicit opt-in
    # (the "telemetry/enabled" setting, default False) — this call
    # only ever turns it ON when the user flipped the setting, and
    # apply_settings() itself returns False (stays off) when the
    # OpenTelemetry SDK is absent. Guarded: a telemetry failure
    # must never break the launch.
    try:
        from voice_assistant.core import telemetry as _telemetry

        _telemetry.apply_settings(settings=window.settings)
    except Exception:  # noqa: BLE001 — startup survives telemetry
        pass

    # Changelog (v5.65, Wave 10 — PF-6): at first launch after an
    # update, show exactly the entries newer than the last seen
    # version, then mark them seen (displayed = delivered; the full
    # list stays retrievable in Settings → "What's new"). Fresh
    # installs skip this — onboarding marks the baseline instead —
    # so a new user is never spammed with the backlog. Guarded:
    # a changelog failure must never break the launch.
    try:
        def _maybe_show_changelog():
            try:
                from voice_assistant.core import w10_wiring as _w10
                from voice_assistant.core.config_spec import (
                    qsettings_get,
                    qsettings_set_noted,
                )
                from voice_assistant.core.version import VERSION as _VER
                from voice_assistant.gui.changelog_widget import (
                    ChangelogWidget as _ChangelogWidget)
                _onboarded = bool(qsettings_get(
                    "onboarded", settings=window.settings))
                _last = qsettings_get(
                    "changelog/last_seen_version", settings=window.settings)
                if isinstance(_last, str) and not _last.strip():
                    _last = None
                _act = _w10.changelog_action(_onboarded, _last, _VER)
                if _act["action"] != "show" or _ChangelogWidget is None:
                    return
                from PySide6.QtWidgets import QDialog, QVBoxLayout
                _dlg = QDialog(window)
                _dlg.setWindowTitle("What's new in VYUK")
                _lay = QVBoxLayout(_dlg)
                _lay.addWidget(_ChangelogWidget(_act["entries"], _dlg))
                _dlg.exec()
                # Round-3 item 14: a mark-seen write that never
                # persists shows the same "What's new" entries at
                # the next launch. Noted on failure (log line +
                # feed marker) instead of swallowed — the changelog
                # still never breaks the launch.
                qsettings_set_noted("changelog/last_seen_version", _VER,
                                    settings=window.settings)
            except Exception:  # noqa: BLE001 — changelog never breaks launch
                pass

        QTimer.singleShot(2000, _maybe_show_changelog)
    except Exception:  # noqa: BLE001 — startup survives
        pass

    # v5.25: installs that onboarded before the three-option brain
    # choice existed never saw it — the old onboarded flag hid the
    # whole flow. Offer the choice once, shortly after the window
    # settles; fresh installs get the full onboarding instead (the
    # window schedules that itself), and anyone can reopen the
    # choice from Settings → "How VYUK thinks".
    try:
        if window._brain_choice_prompt_needed():
            QTimer.singleShot(900, window._run_brain_choice_prompt)
    except Exception:  # noqa: BLE001 — the offer must never break launch
        pass

    _code = app.exec()
    # Clean exit (installer Phase 4, I1): the event loop returned
    # normally, so this run DID shut down cleanly — clear the
    # unclean-exit marker. A kill, a segfault, or an exception
    # out of app.exec() never reaches this line, so the marker
    # survives those and the next launch tells the owner.
    try:
        from voice_assistant.core import crash_dialog as _cd

        _cd.mark_clean_exit()
    except Exception:  # noqa: BLE001 — exit survives
        pass
    sys.exit(_code)


if __name__ == "__main__":
    main()
