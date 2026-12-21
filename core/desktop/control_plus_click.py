"""Control Plus split (B26): control_plus_click.py -- moved verbatim from core/desktop/control_plus.py; see the facade for the split map."""

from .control_plus_helpers import _input_blocked  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from .control_plus_helpers import _note_input_pressed  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)
from .control_plus_helpers import _note_input_released  # INTENTIONAL (B26: cross-part bare name; defined in control_plus_helpers)


def _match_word(raw):
    text = str(raw or "").strip().lower()
    start, end = 0, len(text)
    while start < end and not text[start].isalnum():
        start += 1
    while end > start and not text[end - 1].isalnum():
        end -= 1
    return text[start:end]


def _phrase_centres(word_list, target_words, min_conf=30.0):
    if isinstance(min_conf, bool) \
            or not isinstance(min_conf, (int, float)) \
            or min_conf != min_conf \
            or min_conf in (float("inf"), float("-inf")) \
            or min_conf < 0 or min_conf > 100:
        min_conf = 30.0
    if isinstance(target_words, str):
        target_words = target_words.split()
    targets = [_match_word(w) for w in (target_words or [])]
    if not targets or not all(targets):
        return []
    usable = []
    for word in word_list or []:
        if not isinstance(word, dict):
            continue
        conf = word.get("conf")
        if conf is not None:
            if isinstance(conf, bool) \
                    or not isinstance(conf, (int, float)):
                continue
            conf_value = float(conf)
            if conf_value != conf_value \
                    or conf_value in (float("inf"), float("-inf")) \
                    or conf_value < min_conf or conf_value > 100:
                continue
        coords = [word.get(k) for k in
                  ("left", "top", "right", "bottom")]
        if any(isinstance(v, bool)
               or not isinstance(v, (int, float)) for v in coords):
            continue
        left, top, right, bottom = (float(v) for v in coords)
        if any(v != v or v in (float("inf"), float("-inf"))
               or abs(v) > 100000
               for v in (left, top, right, bottom)):
            continue
        if right <= left or bottom <= top:
            continue
        usable.append((_match_word(word.get("text")),
                       left, top, right, bottom))
    n = len(targets)
    found = []
    for i in range(len(usable) - n + 1):
        span = usable[i:i + n]
        if [w[0] for w in span] != targets:
            continue
        adjacent = True
        for first, second in zip(span, span[1:]):
            overlap = min(first[4], second[4]) - max(first[2], second[2])
            height = max(first[4] - first[2], second[4] - second[2])
            gap = second[1] - first[3]
            if overlap < height / 2 or gap < -height \
                    or gap > max(4 * height, 80):
                adjacent = False
                break
        if not adjacent:
            continue
        left = min(w[1] for w in span)
        top = min(w[2] for w in span)
        right = max(w[3] for w in span)
        bottom = max(w[4] for w in span)
        centre = (round((left + right) / 2), round((top + bottom) / 2))
        if not any(abs(centre[0] - cx) <= 4
                   and abs(centre[1] - cy) <= 4
                   for cx, cy in found):
            found.append(centre)
    return found

def click_text(text: str) -> str:
    """OCR the screen and click the visible word/phrase matching `text`.

    Match discipline (v5.9, audit H5): ALL matches are gathered
    first. Exactly one → it is clicked and the receipt identifies
    what was clicked (the v5.8 cursor receipt, shared via
    core/desktop/cursor.py). Several → nothing is clicked; the candidates
    are listed with their coordinates. The v4.3 failsafe is
    consulted before anything is captured or clicked (audit H3).
    """
    if not text or not str(text).strip():
        return "No text given. Tell me what word or label to look for on screen."
    blocked = _input_blocked()
    if blocked:
        return blocked
    target = str(text).strip().lower()
    try:
        import pytesseract
        from pytesseract import Output
    except ImportError:
        return "Click-by-text isn't available in this build of VYUK — the OCR part didn't make it into the package."
    except Exception as e:  # noqa: BLE001
        return f"Click-by-text unavailable: the OCR library could not be loaded ({e})."
    from ..voice import local_assets  # Phase 3 V2: local_assets moved to core/voice/ (D2b: level .., file now in core/desktop/)

    if not local_assets.configure_pytesseract(pytesseract):
        return local_assets.tesseract_missing_reason("Click-by-text")
    # v5.44 (E2e + E7): word boxes come from the native-resolution
    # OCR pipeline in core/control.py — a dedicated full-res frame
    # (the foreground window's rectangle by default), x2 upscale +
    # binarisation, explicit Tesseract config/lang — and the boxes
    # are already TRUE screen pixels. The pre-E2 path OCR'd the
    # 1024-px capture and scaled its boxes back up by ratio; that
    # ratio quantisation is gone. When the crop yields no match,
    # the search falls back to the whole screen (the yield — no
    # match — is what decides, here at the OCR seam).
    from . import control as _control  # Phase 3 D4a: control hub now in core/desktop/; D2b interim closed

    target_words = target.split()
    text = "".join(ch for ch in str(text)
                   if ch.isprintable() or ch in " \t")
    text = " ".join(text.split())[:120]
    min_conf = getattr(_control, "OCR_CLICK_MIN_CONF", 30.0)

    def _centres(word_list) -> list[tuple[int, int]]:
        return _phrase_centres(word_list, target_words,
                               min_conf=min_conf)

    # Phase 10a (D7/I8): the E7 fallback is narrowed — it runs
    # only when the crop might have been the wrong window.
    title_before = _control._foreground_title_for_fallback()
    try:
        attempts = _control._ocr_captures()
        image, meta = next(attempts)
    except Exception as e:  # noqa: BLE001
        return (
            f"Could not capture the screen for click-by-text: {e}. "
            "Screen capture needs a display — it is unavailable on a headless system."
        )
    words: list = []
    centres: list = []
    while True:
        try:
            words, _note, _cached = _control._ocr_image_words(
                image, meta, pytesseract, Output)
        except Exception as e:  # noqa: BLE001
            return f"Click-by-text OCR failed: {e}"
        # Count EVERY match before acting (audit H5): clicking the
        # first of several identical labels is a guess, and a guess
        # is what the v5.6 discipline exists to refuse.
        centres = _centres(words)
        if centres or not (meta or {}).get("cropped"):
            break
        if not _control._should_fallback(
                title_before,
                _control._foreground_title_for_fallback()):
            break
        try:
            image, meta = next(attempts)
        except StopIteration:
            break
        except Exception as e:  # noqa: BLE001
            return (
                f"Could not capture the screen for click-by-text: {e}. "
                "Screen capture needs a display — it is unavailable on a headless system."
            )
    if not words:
        return "OCR ran, but no readable words were found on screen."
    if not centres:
        if _phrase_centres(words, target_words, min_conf=0.0):
            return (f"OCR only read '{text}' with low "
                    "confidence, so I won't click on that guess. "
                    "Zoom in or name the control another way.")
        return f"Could not find '{text}' anywhere on screen (OCR saw {len(words)} word(s))."
    if len(centres) > 1:
        shown = centres[:10]
        listing = "; ".join(
            f"{i + 1}. at ({x}, {y})" for i, (x, y) in enumerate(shown))
        more = (f"; and {len(centres) - len(shown)} more"
                if len(centres) > len(shown) else "")
        return (
            f"Found {len(centres)} on-screen matches for '{text}' — "
            f"I won't guess which one to click. Matches: {listing}{more}. "
            "Tell me which by its coordinates (mouse_control can click "
            "an exact point)."
        )
    cx, cy = centres[0]
    # Tier 5 L5: fence the OCR point to the screen (mouse_control
    # does this; click_text did not), so a stale/out-of-bounds
    # OCR box cannot dispatch off-screen.
    try:
        from .cursor import _fence_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

        cx, cy = _fence_point(cx, cy)
    except Exception as e:  # noqa: BLE001
        return (
            f"Found '{text}' at ({cx}, {cy}) but the point could "
            f"not be fenced to the screen ({e}), so I did not "
            "click it."
        )
    # v5.8 receipt, shared with the cursor hands: identify what is
    # about to be clicked BEFORE the click fires (the identification
    # helper also captures the foreground title for the post-click
    # focus note). Identification never blocks the click.
    id_note = ""
    fg_before = None
    try:
        from .cursor import _identify_click_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

        id_note, fg_before = _identify_click_point(cx, cy)
    except Exception:  # noqa: BLE001 — receipt is best-effort
        id_note, fg_before = "", None
    from .control_gesture import assistant_gesture as _assistant_gesture
    from .control_gesture import _foreground_elevated as _fg_elevated
    try:
        from .cursor_input import _mouse_controller

        mouse, Button, err = _mouse_controller()
        if mouse is None:
            raise RuntimeError(err)
        # Tier 5 L5: the dispatch runs inside the assistant-gesture
        # guard (mouse_control's discipline), so the takeover
        # watcher never mistakes VYUK's own click for the user.
        with _assistant_gesture():
            mouse.position = (cx, cy)
            try:
                landed = mouse.position
                landed = (int(landed[0]), int(landed[1]))
            except Exception:  # noqa: BLE001
                landed = None
            if landed is not None and landed != (cx, cy):
                return (
                    f"Found '{text}' at ({cx}, {cy}) but the "
                    f"cursor reads at ({landed[0]}, {landed[1]}) "
                    "instead, so I did not click - clicking would "
                    "have hit the wrong spot."
                )
            # v5.48 (programme item 26): the click's button is
            # registered for the call's duration (mouse.click presses
            # and releases inside one dispatch) and unregistered on
            # success; a failed click leaves it tracked for a
            # failsafe trip.
            _note_input_pressed("button", Button.left)
            try:
                mouse.click(Button.left, 1)
            except Exception:
                raise  # stays tracked — a failsafe trip releases it
            _note_input_released("button", Button.left)
    except Exception as e:  # noqa: BLE001
        return (
            f"Found '{text}' at ({cx}, {cy}) but could not click it: "
            f"{e}"
        )
    # Tier 5 L5: check the elevated foreground after dispatch, as
    # mouse_control does — an elevated window drops synthetic
    # input, so the receipt must not claim the click landed there.
    try:
        elevated = _fg_elevated() is True
    except Exception:  # noqa: BLE001
        elevated = False
    if elevated:
        return (
            f"Found '{text}' at ({cx}, {cy}), but the click could "
            "not be delivered to the elevated window in front: "
            "Windows drops synthetic input sent to an elevated "
            "process from a non-elevated app."
        )
    focus_note = ""
    try:
        from .cursor import _focus_change_note  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

        focus_note = _focus_change_note(fg_before)
    except Exception:  # noqa: BLE001 — receipt is best-effort
        focus_note = ""
    # R1b: the click was dispatched at an OCR point; the landing was
    # not verified (no expectation was given) — mark it honestly
    # unverified. The UIA expectation path (uia_click_control) is
    # the verified alternative.
    # B13: the vision landing check asks the B5 backend whether the
    # click landed, with the clicked text as the expectation. Where
    # vision cannot read, the honestly-unverified return stands
    # exactly as before (same message, same kind) — the check costs
    # nothing in the lab, where no weights exist.
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    base = (f"Clicked '{text}' on screen at ({cx}, {cy})." + id_note +
            focus_note +
            " (Click dispatched; landing not confirmed — no expectation "
            "was given.)")
    return _outcome.hands_landing_check("click", text, base)
