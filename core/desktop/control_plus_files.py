"""Control Plus split (B26): control_plus_files.py -- moved verbatim from core/desktop/control_plus.py; see the facade for the split map."""

from .control_plus_helpers import _input_blocked  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from .control_plus_helpers import _is_windows  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from .control_plus_helpers import _note_input_pressed  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from .control_plus_helpers import _note_input_released  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from pathlib import Path
import time
import urllib.parse
import urllib.request

from ..plain_errors import plain_error_text
import zipfile

def zip_control(action: str, path: str, destination: str = "",
                cancel_token=None) -> str:
    action = (action or "").strip().lower() if isinstance(action, str) else ""
    valid = ("zip", "unzip", "list_zip")
    if action not in valid:
        return f"Unknown zip action: '{action}'. Use one of: {', '.join(valid)}."
    if not path or not isinstance(path, str) or not path.strip():
        return "Zip control needs a path."
    if destination and not isinstance(destination, str):
        return "Zip control needs the destination as text."
    src = Path(str(path)).expanduser()
    try:
        if action == "zip":
            if src.is_symlink() and not src.exists():
                return (f"{src} is a broken link to "
                        f"{src.readlink()} — there is nothing to zip.")
            if not src.exists():
                return f"Path not found: {src}"
            dest = (Path(str(destination)).expanduser() if destination
                    else src.with_suffix(".zip") if src.is_file()
                    else Path(str(src) + ".zip"))
            src_resolved = src.resolve()
            dest_resolved = dest.resolve()
            if dest_resolved == src_resolved:
                return (
                    f"Refused: the destination is the source itself ({src}) — "
                    "zipping it onto itself would destroy the original. "
                    "Choose a different destination."
                )
            if src.is_dir() and src_resolved in dest_resolved.parents:
                return (
                    f"Refused: the destination {dest} is inside the folder "
                    "being zipped, so the archive would include itself. "
                    "Choose a destination outside the folder."
                )
            if dest.is_dir() and not dest.is_symlink():
                return (f"Refused: {dest} is an existing folder, so "
                        "the archive cannot be written onto it. Name "
                        "the destination file inside that folder "
                        "instead. Nothing was changed.")
            from .control_files import _destination_name_problem
            problem = _destination_name_problem(dest)
            if problem is not None:
                return (f"Refused: '{problem[0]}' in the destination "
                        f"{dest} cannot be used because {problem[1]}. "
                        "Nothing was changed.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            members = []
            skipped_links = []
            if src.is_symlink():
                skipped_links.append(src.name)
            elif src.is_file():
                members.append((src, src.name))
            else:
                for item in sorted(src.rglob("*")):
                    arcname = item.relative_to(src.parent).as_posix()
                    if item.is_symlink():
                        skipped_links.append(arcname)
                    elif item.is_dir():
                        members.append((item, arcname + "/"))
                    elif item.is_file():
                        members.append((item, arcname))
                    else:
                        skipped_links.append(arcname)
            if not members and skipped_links:
                return (f"Refused: {src} holds no regular files or "
                        "folders to zip"
                        f" ({len(skipped_links)} link(s) or "
                        "special item(s) were not followed: "
                        + ", ".join(skipped_links[:10]) + ")"
                        ". Nothing was changed.")
            import os as _os
            import tempfile as _tempfile
            fd, tmp_name = _tempfile.mkstemp(
                prefix=dest.name + ".", suffix=".vyuk-tmp",
                dir=str(dest.parent))
            _os.close(fd)
            tmp = Path(tmp_name)
            count = 0
            try:
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                    for item, arcname in members:
                        if cancel_token is not None and cancel_token.cancelled:
                            from ..funnel.tool_result import cancelled_result
                            return cancelled_result(
                                f"Zipping {src} was cancelled at the user's "
                                f"request after {count} item(s) — no archive "
                                f"was written to {dest} and any existing "
                                "file there is untouched.")
                        zf.write(item, arcname=arcname)
                        count += 1
                if not zipfile.is_zipfile(tmp):
                    return (f"Zipping {src} failed: the archive did "
                            "not verify. Nothing was written to "
                            f"{dest}.")
                rescued = None
                if dest.exists() or dest.is_symlink():
                    from .control_files import _rescue_overwrite_victim
                    rescued = _rescue_overwrite_victim(dest)
                _os.replace(str(tmp), str(dest))
                tmp = None
            finally:
                if tmp is not None:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            result = f"Created {dest} ({count} item(s), {dest.stat().st_size} bytes)."
            if rescued is not None:
                result += (f" The previous file at the destination "
                           f"was moved to {rescued}, where it can "
                           "be recovered.")
            if skipped_links:
                result += (f" Note: {len(skipped_links)} link(s) or "
                           "special item(s) were not followed or "
                           "included: "
                           + ", ".join(skipped_links[:10]) + ".")
            return result
        if not src.exists() or not src.is_file():
            return f"Archive not found: {src}"
        if not zipfile.is_zipfile(src):
            return f"{src} is not a valid zip file."
        with zipfile.ZipFile(src) as zf:
            infos = zf.infolist()
            if action == "list_zip":
                if not infos:
                    return f"{src} is an empty zip."
                total_bytes = sum(i.file_size for i in infos)
                lines = [f"• {i.filename} ({i.file_size} bytes)" for i in infos[:50]]
                suffix = f"\n... and {len(infos) - 50} more" if len(infos) > 50 else ""
                result = (f"Contents of {src} ({len(infos)} item(s), "
                        f"{total_bytes} bytes uncompressed in total):\n"
                        + "\n".join(lines) + suffix)
                seen = {}
                dupes = []
                for info in infos:
                    key = info.filename.replace("\\", "/").casefold()
                    if key in seen:
                        dupes.append(info.filename)
                    seen[key] = info
                if dupes:
                    result += (f"\nNote: {len(dupes)} member name(s) "
                               "repeat or collide when case is "
                               "folded: " + ", ".join(dupes[:10]) + ".")
                return result
            dest = (Path(str(destination)).expanduser() if destination
                    else src.parent / src.stem)
            from ..voice import local_assets
            refusal = local_assets.zip_bomb_refusal(
                infos, src.stat().st_size)
            if refusal is not None:
                return refusal + f" Archive: {src}."
            if dest.exists() and not dest.is_dir():
                return (f"Refused: {dest} already exists and is not "
                        "a folder, so the archive cannot be "
                        "extracted into it. Nothing was extracted.")
            from .control_files import _windows_name_problem
            problems = []
            seen = {}
            for info in infos:
                name = info.filename
                if "\\" in name:
                    problems.append(
                        f"'{name}' uses backslash separators, which "
                        "would be folder steps on Windows")
                    continue
                key = name.casefold()
                if key in seen:
                    problems.append(
                        f"'{name}' repeats or collides with "
                        f"'{seen[key]}' when case is folded")
                    continue
                seen[key] = name
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    problems.append(
                        f"'{name}' is a symbolic link, which is "
                        "not extracted as a link")
                    continue
                for part in name.rstrip("/").split("/"):
                    if part in ("", ".", ".."):
                        if part == "..":
                            problems.append(
                                f"'{name}' would extract outside "
                                f"{dest}")
                        continue
                    problem = _windows_name_problem(part)
                    if problem is not None:
                        problems.append(f"'{name}': {problem}")
                        break
            if problems:
                shown = "; ".join(problems[:10])
                more = (f" (+{len(problems) - 10} more)"
                        if len(problems) > 10 else "")
                return (f"Refused: {len(problems)} archive member(s) "
                        f"cannot be extracted safely: {shown}{more}. "
                        "Nothing was extracted.")
            dest.mkdir(parents=True, exist_ok=True)
            dest_resolved = dest.resolve()
            for info in infos:
                target = (dest / info.filename).resolve()
                if target != dest_resolved and dest_resolved not in target.parents:
                    return (
                        f"Refused: archive member '{info.filename}' would extract "
                        f"outside {dest}. Nothing was extracted."
                    )
            overwritten = [
                info.filename for info in infos
                if not info.is_dir() and (dest / info.filename).exists()
            ]
            rescued = []
            for name in overwritten:
                from .control_files import _rescue_overwrite_victim
                rescued.append(_rescue_overwrite_victim(dest / name))
            extracted = 0
            for info in infos:
                if cancel_token is not None and cancel_token.cancelled:
                    from ..funnel.tool_result import cancelled_result
                    return cancelled_result(
                        f"Extracting {src} was cancelled at the user's "
                        f"request after {extracted} of {len(infos)} "
                        "item(s) — the extracted files are complete; "
                        "the rest did not run. Re-run to extract "
                        "the rest.")
                try:
                    zf.extract(info, dest)
                except Exception as e:
                    return (f"Extracting {src} failed at member "
                            f"'{info.filename}' after {extracted} of "
                            f"{len(infos)} item(s): {plain_error_text(e)} The "
                            "extracted files are complete; the rest "
                            "did not run.")
                extracted += 1
            result = f"Extracted {len(infos)} item(s) from {src} into {dest}."
            if overwritten:
                shown = ", ".join(overwritten[:10])
                more = (f" (+{len(overwritten) - 10} more)"
                        if len(overwritten) > 10 else "")
                result += (
                    f" Note: {len(overwritten)} existing file(s) were "
                    f"replaced: {shown}{more}. The previous "
                    "version(s) were moved to the central trash "
                    "folder, where they can be recovered: "
                    + ", ".join(str(p) for p in rescued[:10]) + "."
                )
            return result
    except Exception as e:
        return f"Zip operation '{action}' failed: {e}"


# ---------------------------------------------------------------------------
# EYES++ — webcam snapshot
# ---------------------------------------------------------------------------

def webcam_snapshot(save_path: str = "") -> str:
    """Grab one webcam frame and save it as a JPEG. Default: ~/Pictures/nova_webcam_<time>.jpg."""
    # v5.48 (programme item 21): the capture guard wraps the live
    # capture — the sensitive-window denylist refuses FIRST, then
    # the per-session camera opt-in (capture_policy) is checked,
    # and the capture indicator brackets the actual grab. The
    # legacy contract this changes: webcam_snapshot used to run
    # on a model call alone, with no human ask and no regard for
    # a password manager / banking window in front.
    try:
        from .. import capture_guard  # Phase 3 D2b: capture_guard stays flat in core/

        _allowed, _why = capture_guard.ensure_capture_allowed("camera")
    except Exception as e:  # noqa: BLE001 — a broken guard refuses
        return f"Webcam snapshot refused: the capture guard could not run ({e})."
    if not _allowed:
        return f"Webcam snapshot refused: {_why}"
    try:
        from .vision import vision_manager  # Phase 3 D4c: vision now in core/desktop/; D2b interim closed
    except Exception as e:  # noqa: BLE001
        return f"Webcam unavailable: the vision module could not be loaded ({e})."
    capture_guard.note_capture_started("camera")
    try:
        result = vision_manager.capture_webcam()
    except Exception as e:  # noqa: BLE001
        return f"Webcam capture failed: {e}"
    finally:
        capture_guard.note_capture_ended("camera")
    if not result:
        return ("Webcam unavailable: no frame could be captured "
                "(the camera part didn't make it into this build of VYUK — "
                "or no camera is connected / accessible).")
    data = result[0] if isinstance(result, tuple) else result
    if not data:
        return "Webcam capture returned no image data."
    if save_path:
        dest = Path(str(save_path)).expanduser()
    else:
        import datetime

        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = Path.home() / "Pictures" / f"nova_webcam_{stamp}.jpg"
    try:
        # Tier 5 L37(c): never silently overwrite an existing
        # file — cf. M15 download_file. The frame is kept in
        # memory; nothing is written.
        if dest.exists():
            return (f"Webcam frame was captured ({len(data)} bytes) "
                    f"but NOT saved: {dest} already exists. Choose "
                    "a different save path so the existing file is "
                    "not overwritten.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return f"Webcam snapshot saved to {dest} ({len(data)} bytes)."
    except Exception as e:  # noqa: BLE001
        return f"Webcam frame was captured ({len(data)} bytes) but could not be saved: {e}"


# ---------------------------------------------------------------------------
# EYES++ — gesture watch (B-R1-8)
# ---------------------------------------------------------------------------

def watch_gestures(duration_s: float = 10.0) -> str:
    """Watch the camera for hand gestures and face presence for a
    bounded time (default 10 s, hard cap 30 s), then report what was
    actually seen. The camera runs only for this watch, only after
    the capture guard allows it for the session, and only through
    the VisionManager hub (core/desktop/vision_gestures.py owns the
    channel). A refused camera, missing weights, or no camera is an
    honest refusal — never a silent fallback, and never a gesture
    the channel did not detect."""
    try:
        duration = float(duration_s or 10.0)
    except (TypeError, ValueError):
        duration = 10.0
    duration = max(1.0, min(duration, 30.0))
    try:
        from .vision import vision_manager
    except Exception as e:  # noqa: BLE001
        return f"Gesture watch unavailable: the vision module could not be loaded ({e})."
    try:
        from . import vision_gestures as _vg
    except Exception as e:  # noqa: BLE001
        return f"Gesture watch unavailable: the gesture channel could not be loaded ({e})."
    try:
        session = vision_manager.start_gesture_session(duration_s=duration)
    except _vg.VisionGesturesUnavailable as e:
        return f"Gesture watch refused: {e}"
    except Exception as e:  # noqa: BLE001 — a broken start refuses
        return f"Gesture watch refused: the gesture session could not start ({e})."
    try:
        import time as _time

        # Tier 5 L7: the old loop had no deadline of its own — a
        # session that never reports done hung the tool call
        # forever. Bound it by the watch duration plus a 5 s
        # margin; the finally below stops the session on timeout.
        deadline = _time.monotonic() + duration + 5.0
        timed_out = False
        while True:
            reading = vision_manager.poll_gesture_session()
            if reading.get("done"):
                break
            if _time.monotonic() >= deadline:
                timed_out = True
                break
            _time.sleep(_vg.POLL_INTERVAL_S)
    finally:
        summary = vision_manager.stop_gesture_session()
    timeout_note = (" The gesture session did not report done within "
                    "the watch time, so it was stopped."
                    if timed_out else "")
    frames = summary.get("frames", 0)
    if frames == 0:
        return ("Gesture watch saw nothing: no camera frame could be "
                "captured (no camera is connected / accessible, or the "
                "camera would not open). Nothing was recorded."
                + timeout_note)
    gestures = summary.get("gestures_seen") or []
    gesture_text = (", ".join(gestures) if gestures
                    else "no gesture held long enough to report")
    return (
        f"Gesture watch ({summary.get('elapsed_s', duration)} s, "
        f"{frames} frames): gestures seen: {gesture_text}; face present "
        f"in {summary.get('face_frames', 0)} of {frames} frames; hand "
        f"present in {summary.get('hand_frames', 0)} of {frames} frames."
        + timeout_note
    )


# ---------------------------------------------------------------------------
# HANDS++ — mouse drag
# ---------------------------------------------------------------------------

def drag_mouse(x1: int, y1: int, x2: int, y2: int, steps: int = 20,
               step_ms: float = 10.0) -> str:
    """Drag the mouse from (x1, y1) to (x2, y2) with the left button held.

    Wall discipline (v5.9, audit H3): the v4.3 failsafe is
    consulted before anything moves, and both endpoints pass
    through the cursor bounds fence (core/desktop/cursor.py's
    _fence_point — the same fence mouse_control uses), with any
    clamping disclosed in the receipt. The receipt also carries
    the v5.8 identification of what was grabbed.

    steps / step_ms (Phase 10d): the interpolation shape —
    20 steps at 10 ms is the default (unchanged); the input
    ladder's timing rung calls with more, slower steps. Clamped
    to 1..200 steps and 0..100 ms per step; the funnel schema
    does not expose them, so ordinary calls are byte-identical.
    """
    try:
        x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
    except (TypeError, ValueError):
        return "Drag needs numeric start and end coordinates (x1, y1, x2, y2)."
    blocked = _input_blocked()
    if blocked:
        return blocked
    from .cursor import _fence_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

    fx1, fy1 = _fence_point(x1, y1)
    fx2, fy2 = _fence_point(x2, y2)
    clamp_notes = []
    if (fx1, fy1) != (x1, y1):
        clamp_notes.append(f"start ({x1}, {y1}) clamped to ({fx1}, {fy1})")
    if (fx2, fy2) != (x2, y2):
        clamp_notes.append(f"end ({x2}, {y2}) clamped to ({fx2}, {fy2})")
    clamp_note = (" (" + "; ".join(clamp_notes)
                  + " — targets are fenced to the screen)") if clamp_notes else ""
    # M3 (Mac catch-up): when a platform backend serves, the
    # drag goes through it (on macOS: CGEventPost left-down,
    # a glide, left-up via MacNative) — the Windows SendInput
    # mouse below is never touched. The backend fences again
    # internally and glides in its own fixed steps, so the
    # caller's steps/step_ms shape the receipt only here, not
    # the motion; the receipt says the drag was dispatched,
    # never that the drop landed.
    from .control_base import _routed_backend

    _drag_backend = _routed_backend()
    if _drag_backend is not None and getattr(
            _drag_backend, "name", "") == "darwin" and callable(
            getattr(_drag_backend, "drag_cursor", None)):
        id_note = ""
        fg_before = None
        try:
            from .cursor import _identify_click_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

            id_note, fg_before = _identify_click_point(fx1, fy1)
        except Exception:  # noqa: BLE001 — receipt is best-effort
            id_note, fg_before = "", None
        try:
            receipt = _drag_backend.drag_cursor(fx1, fy1, fx2, fy2)
        except Exception as e:  # noqa: BLE001
            return (f"Could not drag the mouse (no display / input "
                    f"access on this system?): {e}")
        focus_note = ""
        try:
            from .cursor import _focus_change_note  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

            focus_note = _focus_change_note(fg_before)
        except Exception:  # noqa: BLE001 — receipt is best-effort
            focus_note = ""
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        return _outcome.unverified(
            f"{receipt}{clamp_note}" + id_note + focus_note +
            " (Drag dispatched; the drop landing was not confirmed.)",
            "no drop-landing observation exists for a raw mouse drag")
    # The mouse is driven with the native Windows SendInput API
    # through the cursor hub — the same handle the cursor tools
    # use. Off Windows there is no drag engine in this build.
    try:
        from .cursor_input import _mouse_controller

        mouse, Button, err = _mouse_controller()
        if mouse is None:
            raise RuntimeError(err)
    except Exception as e:  # noqa: BLE001
        return f"Mouse drag unavailable: {e}"
    # v5.8 receipt: identify what is about to be grabbed, before
    # the press (also captures the foreground title for the
    # post-drag focus note). Best-effort; never blocks the drag.
    id_note = ""
    fg_before = None
    try:
        from .cursor import _identify_click_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

        id_note, fg_before = _identify_click_point(fx1, fy1)
    except Exception:  # noqa: BLE001 — receipt is best-effort
        id_note, fg_before = "", None
    try:
        mouse.position = (fx1, fy1)
        # Tier 5 L38: register the button BEFORE it goes down, so
        # a failsafe trip in that window can release it.
        # v5.48 (programme item 26): the held button is registered
        # for the whole drag; unregistered only when the release
        # below actually lands (a failed release stays tracked
        # for a failsafe trip to rescue).
        _note_input_pressed("button", Button.left)
        try:
            mouse.press(Button.left)
        except Exception:
            _note_input_released("button", Button.left)
            raise
        try:
            steps = max(1, min(200, int(steps)))
            step_s = max(0.0, min(100.0, float(step_ms))) / 1000.0
            for i in range(1, steps + 1):
                mouse.position = (
                    int(fx1 + (fx2 - fx1) * i / steps),
                    int(fy1 + (fy2 - fy1) * i / steps),
                )
                time.sleep(step_s)
        finally:
            try:
                mouse.release(Button.left)
            except Exception:
                raise  # stays tracked — see the note above
            _note_input_released("button", Button.left)
    except Exception as e:  # noqa: BLE001
        return f"Could not drag the mouse (no display / input access on this system?): {e}"
    focus_note = ""
    try:
        from .cursor import _focus_change_note  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

        focus_note = _focus_change_note(fg_before)
    except Exception:  # noqa: BLE001 — receipt is best-effort
        focus_note = ""
    # R1b: the drag was dispatched; the drop landing was not
    # confirmed — mark it honestly unverified.
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    return _outcome.unverified(
        f"Dragged from ({fx1}, {fy1}) to ({fx2}, {fy2})."
        f"{clamp_note}" + id_note + focus_note +
        " (Drag dispatched; the drop landing was not confirmed.)",
        "no drop-landing observation exists for a raw mouse drag")


# ---------------------------------------------------------------------------
# Phase 10d — modifier + drag (§4e.2): hold keys across a drag.
#
# Blender/Photoshop-style constrained drags (Shift-drag to
# constrain, Alt-drag to duplicate, Space-drag to pan) need a
# modifier HELD while the mouse drags. The pieces existed —
# key-down (control_input's hold half) and drag_mouse — but no
# tool composed them. This is the composition: resolve the keys
# exactly like press_hotkey, hold them down (failsafe-tracked),
# run the existing drag_mouse, release the keys in a finally.
# No new input mechanism, no new rung.
# ---------------------------------------------------------------------------

def modifier_drag(modifiers: str, x1: int, y1: int, x2: int, y2: int,
                  steps: int = 20, step_ms: float = 10.0) -> str:
    """Drag from (x1, y1) to (x2, y2) with `modifiers` held down
    for the whole drag — e.g. modifier_drag('shift', ...) for a
    constrained drag, ('alt', ...) to duplicate while dragging,
    ('space', ...) to pan. modifiers is a '+'-separated key list
    in press_hotkey spelling ('ctrl', 'alt', 'shift', 'space').

    The keys are released in a finally even when the drag
    itself fails; a release failure names the stuck key and
    leaves it failsafe-tracked (the press_hotkey D6 discipline).
    Lock keys are refused as modifiers (toggles, not held
    keys). The result inherits drag_mouse's unverified marking:
    the drag was dispatched, the drop landing was not
    confirmed.
    """
    from .control_input import (_LOCK_VKS, _release_keys_up,
                                _hold_keys_down,
                                _resolve_hotkey_presses)

    if not modifiers or not str(modifiers).strip():
        return ("Modifier drag needs keys to hold (e.g. 'shift' or "
                "'ctrl+shift'). For a plain drag, drag_mouse.")
    parts = [p.strip().lower() for p in str(modifiers).split("+")
             if p.strip()]
    if not parts:
        return ("Modifier drag needs keys to hold (e.g. 'shift' or "
                "'ctrl+shift'). For a plain drag, drag_mouse.")
    presses, _resolve_error = _resolve_hotkey_presses(parts)
    if _resolve_error is not None:
        return _resolve_error
    for _events, _part in presses:
        for _kind, _code, vk, name in _events:
            if vk in _LOCK_VKS:
                return (f"Cannot hold '{name}' as a drag modifier: "
                        "lock keys are state toggles, not held keys.")
    blocked = _input_blocked()
    if blocked:
        return blocked
    # M3 (Mac catch-up): when a platform backend serves, the
    # modifier is held through it (on macOS: CGEventPost
    # key-down/up via MacNative) and the drag goes through
    # drag_mouse, which routes the same way. The keys are
    # released in a finally even when the drag fails; a
    # release failure names the stuck key (the backend's own
    # receipt) and stays recorded there for a later retry.
    # The failsafe trip does not release a backend-held
    # modifier — the watchdog cap on a cross-call hold is the
    # rescue there; a modifier_drag hold is scoped to this
    # call, so the finally below is the rescue.
    from .control_base import _routed_backend

    _mod_backend = _routed_backend()
    if _mod_backend is not None and getattr(
            _mod_backend, "name", "") == "darwin" and callable(
            getattr(_mod_backend, "hold_key", None)) and callable(
            getattr(_mod_backend, "release_key", None)):
        label = "+".join(parts)
        try:
            hold_receipt = _mod_backend.hold_key(modifiers)
        except Exception as exc:  # noqa: BLE001 — hold failed: no drag
            return (f"Could not hold '{label}' for the drag: {exc}.")
        if not str(hold_receipt or "").startswith("Holding "):
            return (f"Could not hold '{label}' for the drag: "
                    f"{hold_receipt}")
        try:
            result = drag_mouse(x1, y1, x2, y2, steps=steps,
                                step_ms=step_ms)
        finally:
            try:
                release_receipt = _mod_backend.release_key(modifiers)
            except Exception as exc:  # noqa: BLE001 — release failure named
                release_receipt = (
                    f"Could not release {label}: {exc} — {label} "
                    "may still be physically down. Tap the key "
                    "yourself to release it.")
        from .. import tool_outcome as _outcome_mod

        def _appended(text):
            if isinstance(result, _outcome_mod.Outcome):
                return _outcome_mod.Outcome(
                    result.verified, str(result) + text,
                    result.evidence, result.kind)
            return str(result) + text

        if str(release_receipt or "").startswith("Could not release"):
            return _appended(f" {release_receipt}")
        return _appended(f" (with {label} held during the drag.)")
    if not _is_windows():
        return ("Modifier drag unavailable: this build of VYUK drags "
                "with the native Windows SendInput API, which is not "
                "available on this system.")
    label = "+".join(parts)
    sent, _down_error = _hold_keys_down(presses)
    if _down_error is not None:
        return f"Could not hold '{label}' for the drag: {_down_error}."
    try:
        result = drag_mouse(x1, y1, x2, y2, steps=steps,
                            step_ms=step_ms)
    finally:
        _release_failed = _release_keys_up(sent)
    # Preserve drag_mouse's Outcome kind (unverified): stringifying
    # it would drop the verdict the audit reads downstream.
    from .. import tool_outcome as _outcome_mod

    def _appended(text):
        if isinstance(result, _outcome_mod.Outcome):
            return _outcome_mod.Outcome(
                result.verified, str(result) + text,
                result.evidence, result.kind)
        return str(result) + text

    if _release_failed:
        from .control_input import _release_failure_note

        return _appended(_release_failure_note(_release_failed,
                                               failsafe=True))
    return _appended(f" (with {label} held during the drag.)")


# ---------------------------------------------------------------------------
# SYSTEM — recycle bin
# ---------------------------------------------------------------------------

def empty_recycle_bin(confirm: bool = False) -> str:
    """Empty the Windows Recycle Bin. Requires confirm=true."""
    if not confirm:
        return ("Blocked by VYUK's trust layer: emptying the Recycle Bin is "
                "permanent and needs confirmation. Say yes to confirm it in VYUK's window.")
    if not _is_windows():
        return "The Recycle Bin is a Windows feature — this system is not Windows."
    try:
        import ctypes

        # Phase 16 (16f, D6): the Bin-empty sets the restore
        # guard in core.backup while it runs, so a Recycle Bin
        # restore can never race it — the flag is cleared in the
        # finally below even when the call fails.
        from core.backup import (  # noqa: PLC0415 — lazy: this module
            recycle_bin_empty_finished as _bin_done)
        from core.backup import (  # noqa: PLC0415 — lazy: is imported
            recycle_bin_empty_started as _bin_start)
        _bin_start()
        SHERB_NOCONFIRMATION = 0x00000001
        SHERB_NOPROGRESSUI = 0x00000002
        SHERB_NOSOUND = 0x00000004
        hr = ctypes.windll.shell32.SHEmptyRecycleBinW(
            None, None, SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND)
        _bin_done()
        if hr != 0:
            return f"Windows could not empty the Recycle Bin (HRESULT {hr:#x}). It may already be empty."
        return "Recycle Bin emptied."
    except Exception as e:  # noqa: BLE001
        try:
            from core.backup import (  # noqa: PLC0415 — lazy: flag
                recycle_bin_empty_finished as _bin_done2)
            _bin_done2()
        except Exception:  # noqa: BLE001 — flag best-effort only
            pass
        return f"Could not empty the Recycle Bin: {e}"


# ---------------------------------------------------------------------------
# NETWORK — file download
# ---------------------------------------------------------------------------

_MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
_DOWNLOAD_LOCKS = {}
_DOWNLOAD_LOCKS_GUARD = None
_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _clean_download_name(raw):
    name = urllib.parse.unquote(str(raw or ""))
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch not in '<>:"|?*')
    name = name.strip().rstrip(". ")
    if not name or name in (".", ".."):
        return "nova_download"
    stem = name.split(".", 1)[0].strip().lower()
    if stem in _WINDOWS_RESERVED_NAMES:
        name = "_" + name
    if len(name) > 200:
        suffix = Path(name).suffix
        name = name[:200 - len(suffix)].rstrip(". ") + suffix
    return name


def _disposition_name(header):
    if not header or not isinstance(header, str):
        return None
    import re

    star = re.search(r"filename\*\s*=\s*([^;]+)", header, re.IGNORECASE)
    if star:
        value = star.group(1).strip().strip('"')
        parts = value.split("'", 2)
        if len(parts) == 3:
            try:
                return _clean_download_name(
                    urllib.parse.unquote(parts[2], encoding=parts[0] or "utf-8",
                                         errors="replace"))
            except (LookupError, ValueError):
                pass
        return _clean_download_name(value)
    plain = re.search(r'filename\s*=\s*("[^"]*"|[^;]+)', header, re.IGNORECASE)
    if plain:
        return _clean_download_name(plain.group(1).strip().strip('"'))
    return None


def _download_lock_for(dest):
    global _DOWNLOAD_LOCKS_GUARD
    import threading

    if _DOWNLOAD_LOCKS_GUARD is None:
        _DOWNLOAD_LOCKS_GUARD = threading.Lock()
    key = str(dest.resolve()) if hasattr(dest, "resolve") else str(dest)
    with _DOWNLOAD_LOCKS_GUARD:
        lock = _DOWNLOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DOWNLOAD_LOCKS[key] = lock
    return lock


def download_file(url: str, destination: str = "",
                  overwrite: bool = False, cancel_token=None) -> str:
    """Download an http(s) file (max 25 MB) to ~/Downloads or the given path.

    A Stop pressed mid-download deletes the .part and returns the
    cancelled dict. An existing destination is refused unless
    overwrite is exactly True, and an approved overwrite rescues
    the old file to the central trash first. The saved name comes
    from Content-Disposition, then the final URL after redirects,
    cleaned of path traversal and Windows-reserved shapes.
    """
    if not isinstance(url, str) or not url.strip():
        return "No URL given."
    if destination and not isinstance(destination, str):
        return "Download needs the destination as text."
    url = url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return (f"Refused: only http(s) URLs can be downloaded (got scheme '{parsed.scheme or 'none'}'). "
                "Open the link in your browser to download it there instead.")
    overwrite = overwrite is True
    dest_dir = None
    if destination:
        dest = Path(destination).expanduser()
        if dest.is_dir():
            dest_dir = dest
            dest = dest / _clean_download_name(Path(parsed.path).name)
    else:
        dest_dir = Path.home() / "Downloads"
        dest = dest_dir / _clean_download_name(Path(parsed.path).name)
    if dest.exists() and not overwrite:
        return (f"Refused: {dest} already exists - the download "
                "would overwrite it. Pick a different destination; "
                "this tool never replaces an existing file.")
    lock = _download_lock_for(dest)
    if not lock.acquire(blocking=False):
        return (f"Refused: a download to {dest} is already in "
                "progress; wait for it to finish.")
    try:
        return _download_file_locked(url, parsed, dest, dest_dir,
                                     overwrite, cancel_token)
    finally:
        lock.release()


def _download_file_locked(url, parsed, dest, dest_dir, overwrite,
                          cancel_token):
    try:
        from .. import power_policy as _power_policy

        _policy = _power_policy.current_policy()
        if not _power_policy.downloads_allowed(_policy):
            _detail = str(_policy.get("reason") or "")
            return ("Refused: downloads are paused on this "
                    "connection"
                    + (f" ({_detail})" if _detail else "")
                    + ". Try again on an unmetered connection.")
    except Exception:
        pass
    from ..senses_wifi import (_build_guarded_opener,
                              _guarded_addresses, _stamp_target,
                              captive_portal_line,
                              looks_like_captive_portal)
    refusal, addresses = _guarded_addresses(url, allow_private=True)
    if refusal:
        return f"Refused: {refusal}."
    tmp = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "NovaAI/1.0"})
        _stamp_target(req, url, addresses)
        written = 0
        notes = []
        opener = _build_guarded_opener(url=url, allow_private=True)
        with opener.open(req, timeout=30) as resp:
            headers = getattr(resp, "headers", None)
            length = headers.get("Content-Length") if headers else None
            try:
                length_value = int(length) if length else None
            except (TypeError, ValueError):
                length_value = None
            if length_value is not None and length_value < 0:
                length_value = None
            if length_value is not None and length_value > _MAX_DOWNLOAD_BYTES:
                return (f"Refused: the file is {length_value} bytes, over VYUK's 25 MB download cap. "
                        "I can open it in your browser to download it there, or fetch a smaller file.")
            encoding = ""
            if headers:
                encoding = str(headers.get("Content-Encoding") or "").strip().lower()
            decoder = None
            if encoding in ("gzip", "x-gzip", "deflate"):
                import zlib

                decoder = zlib.decompressobj(
                    16 + zlib.MAX_WBITS if encoding != "deflate"
                    else zlib.MAX_WBITS)
                notes.append(f"the server sent it {encoding}-encoded, "
                             "so it was decoded before saving")
            elif encoding and encoding != "identity":
                return (f"Refused: the server sent the file with "
                        f"{encoding} encoding, which VYUK cannot "
                        "decode; nothing was saved. Open the link "
                        "in your browser to download it there.")
            if dest_dir is not None:
                server_name = _disposition_name(
                    headers.get("Content-Disposition") if headers else None)
                if server_name is None:
                    final_url = ""
                    geturl = getattr(resp, "geturl", None)
                    if callable(geturl):
                        try:
                            final_url = str(geturl() or "")
                        except Exception:
                            final_url = ""
                    if final_url and final_url != url:
                        server_name = _clean_download_name(
                            Path(urllib.parse.urlparse(final_url).path).name)
                        final_host = urllib.parse.urlparse(final_url).hostname
                        if final_host and final_host != parsed.hostname:
                            notes.append(
                                f"the link redirected to {final_host}")
                if server_name:
                    named = dest_dir / server_name
                    if named != dest:
                        dest = named
                        if dest.exists() and not overwrite:
                            return (f"Refused: {dest} already exists - "
                                    "the download would overwrite it. "
                                    "Pick a different destination; this "
                                    "tool never replaces an existing file.")
            if length_value:
                import shutil

                try:
                    free = shutil.disk_usage(dest.parent).free
                except OSError:
                    free = None
                if free is not None and length_value > free:
                    return (f"Refused: the file is {length_value} bytes "
                            f"but only {free} bytes are free on this "
                            "disk; nothing was saved. Free some "
                            "space, then try again.")
            content_type = headers.get("Content-Type", "") if headers else ""
            started = time.monotonic()
            policy_checked_at = started
            first_chunk = True
            tmp = dest.with_suffix(dest.suffix + ".part")
            replaced_partial = tmp.exists() and tmp.stat().st_size > 0
            with open(tmp, "wb") as fh:
                while True:
                    if cancel_token is not None and cancel_token.cancelled:
                        fh.close()
                        tmp.unlink(missing_ok=True)
                        from ..funnel.tool_result import cancelled_result
                        return cancelled_result(
                            f"Download of {url} cancelled at the user's "
                            f"request after {written} bytes - the partial "
                            "download was deleted; nothing was saved.")
                    if time.monotonic() - policy_checked_at >= 2.0:
                        policy_checked_at = time.monotonic()
                        try:
                            from .. import power_policy as _pp_mid

                            if not _pp_mid.downloads_still_allowed():
                                fh.close()
                                tmp.unlink(missing_ok=True)
                                return (
                                    "Download stopped: this connection "
                                    "became metered while downloading, "
                                    "so VYUK paused it and deleted the "
                                    "partial file; nothing was saved. "
                                    "Try again on an unmetered "
                                    "connection.")
                        except Exception:
                            pass
                    if time.monotonic() - started > 240:
                        fh.close()
                        tmp.unlink(missing_ok=True)
                        return ("Download failed: the file arrived "
                                "too slowly and was stopped; "
                                "nothing was saved.")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        probe = chunk
                        if decoder is not None:
                            try:
                                probe = decoder.decompress(chunk)
                            except Exception:
                                fh.close()
                                tmp.unlink(missing_ok=True)
                                return ("Download failed: the server "
                                        "sent damaged encoded data; "
                                        "nothing was saved.")
                            chunk = probe
                        if dest.suffix.lower() not in (
                                ".html", ".htm", ".txt") and (
                                looks_like_captive_portal(
                                    probe, content_type)
                                or probe.lstrip(
                                    b" \xef\xbb\xbf\r\n\t").lower().startswith(
                                        (b"<!doctype html", b"<html"))):
                            fh.close()
                            tmp.unlink(missing_ok=True)
                            return "Refused: " + captive_portal_line(
                                "The file")
                    elif decoder is not None:
                        try:
                            chunk = decoder.decompress(chunk)
                        except Exception:
                            fh.close()
                            tmp.unlink(missing_ok=True)
                            return ("Download failed: the server sent "
                                    "damaged encoded data; nothing "
                                    "was saved.")
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > _MAX_DOWNLOAD_BYTES:
                        fh.close()
                        tmp.unlink(missing_ok=True)
                        return ("Refused: the download exceeded VYUK's 25 MB cap and was deleted. "
                                "I can open it in your browser to download it there, or fetch a smaller file.")
                    fh.write(chunk)
                if decoder is not None:
                    tail = decoder.flush()
                    if tail:
                        written += len(tail)
                        if written > _MAX_DOWNLOAD_BYTES:
                            fh.close()
                            tmp.unlink(missing_ok=True)
                            return ("Refused: the download exceeded VYUK's 25 MB cap and was deleted. "
                                    "I can open it in your browser to download it there, or fetch a smaller file.")
                        fh.write(tail)
            if decoder is None and length_value is not None \
                    and written != length_value:
                return (
                    f"Download failed: the connection closed early - got "
                    f"{written} of {length_value} bytes from {url}. The "
                    f"incomplete file was kept as {tmp} (not saved as "
                    f"{dest}); try again to resume from scratch."
                )
            if dest.exists() and not overwrite:
                return (f"Refused: {dest} appeared while downloading, "
                        "so the download was not saved over it. The "
                        f"downloaded file was kept as {tmp}.")
            if dest.exists() and overwrite:
                from .control_files import _rescue_overwrite_victim

                rescued = _rescue_overwrite_victim(dest)
                notes.append(f"the previous file was moved to {rescued}")
            tmp.replace(dest)
        if written == 0:
            notes.append("the file was empty (0 bytes)")
        if replaced_partial:
            notes.append("an earlier incomplete download at the same "
                         "place was replaced")
        result = f"Downloaded {url} -> {dest} ({written} bytes)."
        if notes:
            result += " Note: " + "; ".join(notes) + "."
        return result
    except Exception as e:
        from ..plain_errors import plain_error_text

        message = "Download failed. " + plain_error_text(e)
        try:
            if tmp is not None and tmp.exists() and tmp.stat().st_size > 0:
                message += (f" The incomplete download was kept as "
                            f"{tmp}; nothing was saved as {dest}.")
        except OSError:
            pass
        return message
