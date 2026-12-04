"""Ask about my screen — local-only question grounding (Build Phase 1).

One question, one honest answer, grounded in what is actually on
the screen right now. This is the engine behind "what's on my
screen?" — it composes pieces that already exist (the
``screen_look`` capture path, ``_ocr_captured_frame``, the active
window title, UIA control names) and adds the piece that was
missing: deterministic question-grounding with a "not found"
discipline, so the answer quotes the screen instead of inventing
one.

Deliberate limits (see ~/workspace/VYUK-build-plan.md §2):

- LOCAL ONLY. No Gemini vision call, no screenshot upload, no
  network, no sign-in. Works signed-out, offline, and with the
  Gemini quota exhausted. The frame lives in memory only and is
  never written to disk, stored, or logged.
- READ ONLY. No click, no type, no navigation, no state change.
  The answer is words only.
- NO NEW REGISTRY TOOL in this phase. The engine is called from
  the typed-chat hook (``gui/window_session_typed.py``); the
  voice-path registry tool is Phase 3, after this engine is
  proven on real Windows.
- FAIL CLOSED, FAIL HONESTLY. Every failure path returns a
  plain sentence naming what failed and what still worked.
  Screen text is wrapped as untrusted content (the same
  envelope ``screen_look`` uses), the sensitive-window denylist
  is enforced by the capture path before any pixels are grabbed,
  and sensitive text (Aadhaar/OTP via ``capture_guard``) is
  refused verbatim — never redacted-and-continued. If the
  safety check itself cannot run, no screen text is emitted.

Providers are injectable so the whole engine is testable
headless: ``capture`` returns raw frame bytes (or raises),
``ocr`` maps frame bytes to ``(text, note)``, ``window``
returns the active-window line, ``controls`` returns a list
of control-name lines. Defaults wire to the existing paths
with lazy imports, so importing this module stays cheap and
never drags in Qt, Tesseract, or pywinauto.
"""

from __future__ import annotations

import re

__all__ = [
    "matches_screen_question",
    "collect_screen_evidence",
    "answer_screen_question",
    # Phase 9a — pixel-grid reading (see the section at the end
    # of this file).
    "read_cell_grid",
    "calibrate_grid",
    "cell_centre",
    "revealed_cell",
    "CLASSIC_NUMBER_COLOURS",
]

# ------------------------------------------------------------------
# Question matching (typed-chat hook).
#
# Narrow on purpose: only an explicit "what's on my screen?"
# phrasing matches. Anything else falls through to the normal
# turn path unchanged, so normal chat can never be hijacked by
# this hook. Returns the extracted question ("" = "describe
# what's there"), or None when the text is not a screen question.
# ------------------------------------------------------------------

_DESCRIBE_PATTERNS = (
    re.compile(r"^what'?s on (?:my |the )?screen\??$"),
    re.compile(r"^what is on (?:my |the )?screen\??$"),
    re.compile(r"^what does (?:my |the )?screen (?:say|show)\??$"),
    re.compile(r"^read (?:my |the )?screen\??$"),
    re.compile(r"^what am i looking at\??$"),
    re.compile(r"^describe (?:my |the )?screen\??$"),
)

_ASK_PATTERNS = (
    # "ask my screen: <question>" / "ask about my screen — <q>"
    re.compile(r"^ask (?:about )?(?:my |the )?screen\s*[:\-–—]\s*(.+)$"),
    # "what's on my screen that says <q>" / "... showing <q>"
    re.compile(r"^what'?s on (?:my |the )?screen\??\s+(?:that says?|showing|with)\s+(.+)$"),
    # "on my screen, <q>" — trailing question after the trigger.
    re.compile(r"^on (?:my |the )?screen[,:]\s*(.+)$"),
)

# Words that carry no grounding signal. Kept small and English;
# the matcher is token overlap, not language understanding.
_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "what", "whats",
    "what's", "where", "which", "who", "whom", "whose", "when",
    "does", "do", "did", "can", "could", "please", "tell", "me",
    "say", "says", "show", "shows", "showing", "on", "my", "the",
    "it", "its", "this", "that", "there", "here", "and", "or",
    "of", "to", "in", "for", "with", "about", "screen",
})

_MAX_LINES_SHOWN = 8
_MAX_CONTROLS_SHOWN = 8
_MAX_LINE_CHARS = 200


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def matches_screen_question(text: str) -> str | None:
    """Return the screen question inside ``text``, or None.

    "" means "describe what's on screen" (no specific question).
    A non-empty return is the question to ground against the
    screen. Matching is deliberately narrow — see the module
    docstring.
    """
    norm = _normalise(text)
    if not norm:
        return None
    for pattern in _DESCRIBE_PATTERNS:
        if pattern.match(norm):
            return ""
    for pattern in _ASK_PATTERNS:
        match = pattern.match(norm)
        if match:
            question = match.group(1).strip().rstrip("?").strip()
            return question or ""
    return None


# ------------------------------------------------------------------
# Evidence collection. Every provider is optional; a provider
# that fails only removes its own piece, never the answer.
# ------------------------------------------------------------------

def _default_capture() -> bytes:
    from .desktop.vision import vision_manager

    data, _mime = vision_manager.capture_screen(marks=False)
    return data


def _default_ocr(data: bytes) -> tuple[str, str]:
    """OCR ``data`` -> (text, note). ``note`` is "" on success.

    Mirrors ``_ocr_captured_frame`` (same PIL + pytesseract read
    ``screen_look`` uses), then names the failure honestly when
    the read produced nothing: Tesseract missing vs set-up
    missing vs genuinely no readable text.
    """
    from .funnel.tools_handlers_frame_launch import _ocr_captured_frame

    text = _ocr_captured_frame(data)
    if text:
        return text, ""
    try:
        import pytesseract
    except ImportError:
        return "", ("Text reading isn't available in this build of "
                    "VYUK — the OCR part didn't make it into the "
                    "package.")
    except Exception:  # noqa: BLE001 — a broken import is the same
        return "", "Text reading couldn't start."
    try:
        from .voice import local_assets

        if not local_assets.configure_pytesseract(pytesseract):
            return "", ("Text reading isn't set up on this machine "
                        "yet — the OCR engine that comes with VYUK "
                        "isn't in place. It arrives with the "
                        "installer; nothing for you to download.")
    except Exception:  # noqa: BLE001 — set-up check must never sink
        pass  # the honest "no readable text" line below.
    return "", "OCR ran, but no readable text was found on screen."


def _default_window() -> str:
    from .desktop import control

    return control.get_active_window()


def _default_controls() -> list[str]:
    """Named UIA control lines ("• Name (Type)"), or []."""
    from .desktop.control_plus import get_window_controls

    raw = get_window_controls()
    if not isinstance(raw, str):
        return []
    lowered = raw.lower()
    if ("isn't available" in lowered
            or "only available on windows" in lowered
            or raw.startswith("Could not")
            or raw.startswith("No named controls")):
        return []
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("• "):
            lines.append(line[2:].strip())
    return lines


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9'_-]*", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS and len(w) >= 2}


def _score(question_tokens: set[str], line: str) -> int:
    """Token overlap, with a bonus for the whole phrase."""
    if not question_tokens:
        return 0
    line_tokens = _tokens(line)
    overlap = len(question_tokens & line_tokens)
    if overlap == len(question_tokens):
        overlap += 2  # every question word present in this line
    return overlap


def collect_screen_evidence(*, capture=None, ocr=None,
                            window=None, controls=None) -> dict:
    """Capture one frame and gather the screen evidence.

    Returns a dict with keys: ``blocked`` (denylist refusal
    string or ""), ``capture_error`` ("" or a sentence),
    ``window`` (line or ""), ``ocr_text`` ("" when unavailable),
    ``ocr_note`` ("" on success, else the honest reason),
    ``controls`` (list of "Name (Type)" lines),
    ``sensitive_refusal`` ("" or the verbatim refusal string).
    Never raises: a provider failure is recorded, not thrown.
    """
    evidence: dict = {
        "blocked": "",
        "capture_error": "",
        "window": "",
        "ocr_text": "",
        "ocr_note": "",
        "controls": [],
        "sensitive_refusal": "",
    }
    capture_fn = capture or _default_capture
    try:
        data = capture_fn()
    except Exception as exc:  # noqa: BLE001 — capture failure is
        # data, not a crash. A denylist refusal (CaptureBlockedError)
        # carries the honest refusal as its message and is surfaced
        # verbatim; any other failure names itself as a capture
        # error. Matched by class name so this module never imports
        # the guard just to ask what kind of failure it was.
        if type(exc).__name__ == "CaptureBlockedError":
            evidence["blocked"] = str(exc) or (
                "Screen capture was refused.")
        else:
            evidence["capture_error"] = (
                f"Screen capture failed: {exc}")
        return evidence
    if not data:
        evidence["capture_error"] = (
            "Screen capture returned no data.")
        return evidence

    ocr_fn = ocr or _default_ocr
    try:
        text, note = ocr_fn(data)
    except Exception:  # noqa: BLE001 — OCR failure removes OCR only
        text, note = "", "Text reading failed on this screen."
    evidence["ocr_text"] = text or ""
    evidence["ocr_note"] = note or ""

    if evidence["ocr_text"]:
        try:
            from . import capture_guard

            refusal = capture_guard.check_text(evidence["ocr_text"])
        except Exception:  # noqa: BLE001 — fail closed: if the
            # safety check cannot run, no screen text is emitted.
            refusal = "refusal-check-unavailable"
        if refusal is not None:
            if refusal == "refusal-check-unavailable":
                evidence["sensitive_refusal"] = (
                    "OCR held back: the sensitive-content safety "
                    "check could not run, so no screen text is "
                    "emitted.")
            else:
                evidence["sensitive_refusal"] = str(refusal)
            evidence["ocr_text"] = ""

    window_fn = window or _default_window
    try:
        evidence["window"] = str(window_fn() or "")
    except Exception:  # noqa: BLE001 — window title is optional
        evidence["window"] = ""

    controls_fn = controls or _default_controls
    try:
        got = controls_fn()
    except Exception:  # noqa: BLE001 — controls are optional
        got = []
    if isinstance(got, str):
        got = [ln.strip() for ln in got.splitlines() if ln.strip()]
    evidence["controls"] = [str(c) for c in (got or [])]
    return evidence


# ------------------------------------------------------------------
# Answering. Pure over the evidence: no capture, no network.
# ------------------------------------------------------------------

def _truncate(line: str) -> str:
    line = (line or "").strip()
    if len(line) > _MAX_LINE_CHARS:
        return line[:_MAX_LINE_CHARS].rstrip() + "…"
    return line


def answer_screen_question(question: str, *, capture=None, ocr=None,
                           window=None, controls=None) -> str:
    """Answer ``question`` from the screen, grounded or refused.

    ``question`` "" means "describe what's on screen". The answer
    quotes the screen verbatim for what matched, names the window,
    and says plainly when nothing matched — it never invents an
    answer. Never raises.
    """
    try:
        evidence = collect_screen_evidence(
            capture=capture, ocr=ocr, window=window, controls=controls)
    except Exception as exc:  # noqa: BLE001 — evidence collection
        # promises never to raise; this is the belt under it.
        return f"I couldn't look at your screen just now ({exc})."

    if evidence["blocked"]:
        return evidence["blocked"]
    if evidence["capture_error"]:
        return evidence["capture_error"]
    if evidence["sensitive_refusal"]:
        return evidence["sensitive_refusal"]

    window_line = (evidence["window"] or "").strip()
    lines = [ln.strip() for ln in
             (evidence["ocr_text"] or "").splitlines() if ln.strip()]
    controls_list = evidence["controls"] or []
    question = (question or "").strip()
    question_tokens = _tokens(question)

    out: list[str] = []
    if window_line:
        out.append(window_line)

    if not question:
        # Describe mode: what is there, in order, capped.
        if lines:
            out.append("On screen:")
            out.extend(f"• {_truncate(ln)}"
                       for ln in lines[:_MAX_LINES_SHOWN])
            if len(lines) > _MAX_LINES_SHOWN:
                out.append(f"(…and {len(lines) - _MAX_LINES_SHOWN} "
                           "more lines.)")
        elif evidence["ocr_note"]:
            out.append(evidence["ocr_note"])
        if controls_list:
            out.append("Controls here:")
            out.extend(f"• {_truncate(c)}"
                       for c in controls_list[:_MAX_CONTROLS_SHOWN])
        if not lines and not controls_list and not evidence["ocr_note"]:
            out.append("I couldn't read anything on your screen.")
        return "\n".join(out)

    # Grounded mode: rank OCR lines and controls by overlap.
    ranked_lines = sorted(
        ((_score(question_tokens, ln), i, ln)
         for i, ln in enumerate(lines)),
        key=lambda item: (-item[0], item[1]))
    hits = [(score, ln) for score, _i, ln in ranked_lines if score > 0]
    ranked_controls = sorted(
        ((_score(question_tokens, c), i, c)
         for i, c in enumerate(controls_list)),
        key=lambda item: (-item[0], item[1]))
    control_hits = [(score, c) for score, _i, c in ranked_controls
                    if score > 0]

    if not hits and not control_hits:
        out.append("I couldn't find that on your screen.")
        if lines:
            out.append("What I can see:")
            out.extend(f"• {_truncate(ln)}"
                       for ln in lines[:_MAX_LINES_SHOWN])
        elif evidence["ocr_note"]:
            out.append(evidence["ocr_note"])
        if controls_list:
            out.append("Controls here:")
            out.extend(f"• {_truncate(c)}"
                       for c in controls_list[:_MAX_CONTROLS_SHOWN])
        return "\n".join(out)

    out.append("On your screen:")
    for _score_value, ln in hits[:_MAX_LINES_SHOWN]:
        out.append(f"• {_truncate(ln)}")
    if control_hits:
        out.append("Matching controls:")
        for _score_value, c in control_hits[:_MAX_CONTROLS_SHOWN]:
            out.append(f"• {_truncate(c)}")
    return "\n".join(out)


# ------------------------------------------------------------------
# Pixel-grid reading (Phase 9a, plan §2a/§5a).
#
# The one genuinely new reading logic in Phase 9: parse a board
# grid out of pixels. Pure functions on a ``grab_virtual`` frame
# dict (or a raw RGB array / PIL image) — no capture, no network,
# no storage. The chain's observe step calls ``grab_virtual`` and
# passes the frame in; these functions only read the board rect,
# never the whole frame.
#
# Cell values are the plan's §4b enum exactly:
#   "covered" | "flagged" | "revealed 0".."revealed 8"
#   | "mine-hit" | "unknown"
# An "unknown" cell fails the WHOLE board (fail closed — the
# chain halts rather than play on a half-read board).
#
# Why the colour map is a parameter, with no universal default:
# there is no colour map that is true for every Minesweeper.
# The classic game's covered face and its revealed-blank face
# share one silver, so no centre-colour map can tell them apart
# there; the Store version's exact shades are field data owned
# by the profile (9b). ``CLASSIC_NUMBER_COLOURS`` is the starting
# hypothesis for the digit half only (plan §5a) — the profile
# corrects it against the real board in the 9c field check.
#
# Why face-first classification (the elegant bit): a red pixel
# can be a flag glyph OR a "3" digit — the same RGB in both
# roles. The reader resolves it by structure, not by demanding
# globally distinct colours: the cell's FACE is decided first
# (covered / blank / mine-hit, which must be separable), and the
# glyph is then read only from the glyph set that belongs to
# that face (a covered face can only carry a flag; a blank face
# can only carry a number). Cross-face colour reuse is therefore
# legal in the map, and the map validator only enforces
# separability where it matters.
# ------------------------------------------------------------------

CELL_COVERED = "covered"
CELL_FLAGGED = "flagged"
CELL_MINE_HIT = "mine-hit"
CELL_UNKNOWN = "unknown"

#: Faces: the background a cell shows. Each face owns the glyph
#: set that may appear on it; a glyph is meaningless on any
#: other face, which is what disambiguates flag-red from "3"-red.
_FACE_VALUES = (CELL_COVERED, "revealed 0", CELL_MINE_HIT)
_FACE_GLYPHS = {
    CELL_COVERED: (CELL_FLAGGED,),
    "revealed 0": tuple(f"revealed {n}" for n in range(1, 9)),
    CELL_MINE_HIT: (),
}
#: Every cell value the map must define. A missing entry is a
#: map error, not a guess: a flagged cell read as "covered"
#: (because the map had no flag entry) would be a misread the
#: solver then plays on.
_REQUIRED_MAP_VALUES = (
    (CELL_COVERED, CELL_FLAGGED, "revealed 0", CELL_MINE_HIT)
    + tuple(f"revealed {n}" for n in range(1, 9))
)

#: A glyph needs this many lattice hits to count. One stray
#: pixel is noise (anti-aliasing, a compression artefact) and
#: is ignored; a real glyph spans a visible part of the cell
#: and hits the lattice several times. The 9c field check is
#: where this threshold is validated against the real board.
_GLYPH_MIN_VOTES = 2
#: Samples per cell side (a 5x5 lattice over the inner 60% of
#: the cell, so 1-2 px grid lines at the edges are never read).
_SAMPLES_PER_SIDE = 5
#: Default RGB tolerance (Euclidean distance). Generous enough
#: for anti-aliased edges, tight enough that distinct faces
#: stay distinct — the map validator refuses a map whose
#: references sit closer than this.
_DEFAULT_TOLERANCE = 20
#: Minimum cell size the reader trusts (below this the lattice
#: collapses onto a few pixels and a glyph cannot be told from
#: noise).
_MIN_CELL_SIZE = 4


def revealed_cell(number: int) -> str:
    """Cell value for a revealed number cell (0-8)."""
    number = int(number)
    if not 0 <= number <= 8:
        raise ValueError(f"not a Minesweeper number: {number!r}")
    return f"revealed {number}"


#: Classic number-digit colours (plan §5a), the starting
#: hypothesis for the glyph half of the profile's colour map.
#: 1 blue, 2 green, 3 red, 4 dark blue, 5 maroon, 6 cyan,
#: 7 black, 8 grey. Field-verified (and corrected where the
#: Store version differs) by the 9c field check; the profile
#: owns the corrected map, this is only the hypothesis.
CLASSIC_NUMBER_COLOURS = {
    "revealed 1": [(0, 0, 255)],
    "revealed 2": [(0, 128, 0)],
    "revealed 3": [(255, 0, 0)],
    "revealed 4": [(0, 0, 128)],
    "revealed 5": [(128, 0, 0)],
    "revealed 6": [(0, 128, 128)],
    "revealed 7": [(0, 0, 0)],
    "revealed 8": [(128, 128, 128)],
}


def _frame_to_rgb_array(frame):
    """A frame dict / numpy array / PIL image -> RGB uint8 array.

    Raises ValueError with the honest reason when the frame is
    unusable (a failed grab, a wrong shape, a channel count
    that is not 3 — the channel order is never guessed).
    numpy is imported lazily so importing this module stays
    cheap and never drags numpy in for the ask-screen path.
    """
    try:
        import numpy as np
    except ImportError:
        raise ValueError(
            "pixel-grid reading needs numpy, which is not "
            "available in this build of VYUK.")
    if isinstance(frame, dict):
        if not frame.get("ok", True):
            raise ValueError(
                f"no frame to read: {frame.get('reason') or 'grab failed'}")
        frame = frame.get("frame")
        if frame is None:
            raise ValueError("frame dict has no 'frame' array.")
    if hasattr(frame, "convert") and not isinstance(frame, np.ndarray):
        # A PIL image: convert to RGB first, then to an array.
        frame = np.array(frame.convert("RGB"), dtype=np.uint8)
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(
            "expected an (H, W, 3) RGB frame, got shape "
            f"{tuple(arr.shape)} — the frame is not a colour image.")
    if arr.dtype != np.uint8:
        arr = arr.astype(np.uint8)
    return arr


def _colour_distance(a, b) -> float:
    dr, dg, db = int(a[0]) - int(b[0]), int(a[1]) - int(b[1]), \
        int(a[2]) - int(b[2])
    return (dr * dr + dg * dg + db * db) ** 0.5


def _validate_colour_map(colour_map, tolerance: float) -> list[str]:
    """Map errors ("" = usable). Enforces separability only
    where it matters (see the module note): faces must be
    pairwise separable; glyphs within one face's set must be
    separable from each other and from every face. A glyph
    colour reused across faces (flag-red vs "3"-red) is legal
    — the face disambiguates it."""
    errors: list[str] = []
    if not isinstance(colour_map, dict):
        return ["colour map must be a dict of cell value -> "
                "list of (r, g, b) references."]
    for value in _REQUIRED_MAP_VALUES:
        refs = colour_map.get(value)
        if not refs:
            errors.append(
                f"colour map is missing '{value}' — without it a "
                f"{value} cell would be misread, not halted.")
            continue
        for ref in refs:
            if (not isinstance(ref, (tuple, list)) or len(ref) != 3
                    or any(not isinstance(v, int) or not 0 <= v <= 255
                           for v in ref)):
                errors.append(
                    f"colour map '{value}' has a bad reference "
                    f"{ref!r} — each must be (r, g, b) with values "
                    "0-255.")
    if errors:
        return errors

    def _too_close(value_a, refs_a, value_b, refs_b) -> bool:
        return any(_colour_distance(ra, rb) <= tolerance
                   for ra in refs_a for rb in refs_b)

    for i, face_a in enumerate(_FACE_VALUES):
        for face_b in _FACE_VALUES[i + 1:]:
            if _too_close(face_a, colour_map[face_a],
                          face_b, colour_map[face_b]):
                errors.append(
                    f"colour map is ambiguous: '{face_a}' and "
                    f"'{face_b}' references sit within tolerance "
                    f"({tolerance}) of each other, so the reader "
                    "cannot tell those faces apart.")
    for face, glyphs in _FACE_GLYPHS.items():
        for glyph in glyphs:
            if _too_close(glyph, colour_map[glyph],
                          face, colour_map[face]):
                errors.append(
                    f"colour map is ambiguous: the '{glyph}' glyph "
                    f"colour sits within tolerance ({tolerance}) of "
                    f"the '{face}' face it appears on, so the glyph "
                    "cannot be told from the face.")
        for j, glyph_a in enumerate(glyphs):
            for glyph_b in glyphs[j + 1:]:
                if _too_close(glyph_a, colour_map[glyph_a],
                              glyph_b, colour_map[glyph_b]):
                    errors.append(
                        f"colour map is ambiguous: '{glyph_a}' and "
                        f"'{glyph_b}' glyph colours sit within "
                        f"tolerance ({tolerance}) of each other on "
                        f"a '{face}' face.")
    return errors


def _nearest_within(pixel, references, tolerance: float):
    """(distance, index) of the nearest reference within
    tolerance, or None when no reference is close enough."""
    best = None
    for i, ref in enumerate(references):
        dist = _colour_distance(pixel, ref)
        if dist <= tolerance and (best is None or dist < best[0]):
            best = (dist, i)
    return best


def _sample_points(cell_size: int) -> list[int]:
    """Lattice offsets inside one cell (inner 60%, 5x5)."""
    offsets = []
    for i in range(_SAMPLES_PER_SIDE):
        frac = 0.2 + 0.6 * (i + 0.5) / _SAMPLES_PER_SIDE
        offsets.append(int(round(cell_size * frac)))
    # Dedupe (tiny cells collapse the lattice) but keep order.
    seen: list[int] = []
    for off in offsets:
        if off not in seen:
            seen.append(off)
    return seen


def _classify_cell(arr, left: int, top: int, cell_size: int,
                   colour_map, tolerance: float) -> str:
    """One cell's value from its sampled pixels (face first,
    then the glyph that belongs to that face). Returns
    CELL_UNKNOWN when the pixels match no known signature."""
    offsets = _sample_points(cell_size)
    pixels = []
    for dy in offsets:
        for dx in offsets:
            y, x = top + dy, left + dx
            if 0 <= y < arr.shape[0] and 0 <= x < arr.shape[1]:
                pixels.append(tuple(int(v) for v in arr[y, x]))
    if not pixels:
        return CELL_UNKNOWN
    # Face first: the value whose references claim the most
    # samples. A face needs at least half the samples — a cell
    # half-covered by a pop-up is unknown, not a guess.
    face_votes = {face: 0 for face in _FACE_VALUES}
    for pixel in pixels:
        best_face, best_dist = None, None
        for face in _FACE_VALUES:
            hit = _nearest_within(pixel, colour_map[face], tolerance)
            if hit is not None and (best_dist is None
                                    or hit[0] < best_dist):
                best_face, best_dist = face, hit[0]
        if best_face is not None:
            face_votes[best_face] += 1
    face = max(face_votes, key=lambda f: face_votes[f])
    if face_votes[face] * 2 < len(pixels):
        return CELL_UNKNOWN
    # Then the glyph that belongs to that face.
    glyphs = _FACE_GLYPHS[face]
    if not glyphs:
        return face
    glyph_votes = {glyph: 0 for glyph in glyphs}
    for pixel in pixels:
        best_glyph, best_dist = None, None
        for glyph in glyphs:
            hit = _nearest_within(pixel, colour_map[glyph], tolerance)
            if hit is not None and (best_dist is None
                                    or hit[0] < best_dist):
                best_glyph, best_dist = glyph, hit[0]
        if best_glyph is not None:
            glyph_votes[best_glyph] += 1
    winners = [g for g, votes in glyph_votes.items()
               if votes >= _GLYPH_MIN_VOTES]
    if len(winners) > 1:
        return CELL_UNKNOWN  # two glyphs claim this cell
    if len(winners) == 1:
        return winners[0]
    return face  # a lone stray glyph pixel is noise, not a glyph


def _validate_geometry(geometry, width: int, height: int) -> list[str]:
    errors: list[str] = []
    if not isinstance(geometry, dict):
        return ["geometry must be a dict with origin, cell_size, "
                "rows, cols."]
    origin = geometry.get("origin")
    cell_size = geometry.get("cell_size")
    rows = geometry.get("rows")
    cols = geometry.get("cols")
    if (not isinstance(origin, (tuple, list)) or len(origin) != 2
            or any(not isinstance(v, int) for v in origin)):
        errors.append("geometry origin must be (x, y) integers.")
    for name, value in (("cell_size", cell_size), ("rows", rows),
                        ("cols", cols)):
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"geometry {name} must be an integer.")
    if errors:
        return errors
    if cell_size < _MIN_CELL_SIZE:
        errors.append(
            f"cell_size {cell_size} is too small to read "
            f"(minimum {_MIN_CELL_SIZE}).")
    if rows < 1 or cols < 1:
        errors.append(
            f"rows and cols must be at least 1 (got {rows}x{cols}).")
    if origin[0] < 0 or origin[1] < 0:
        errors.append(f"origin {tuple(origin)} is off-frame.")
    if not errors:
        if origin[0] + cols * cell_size > width \
                or origin[1] + rows * cell_size > height:
            errors.append(
                "board rect "
                f"({origin[0]}, {origin[1]}, "
                f"{origin[0] + cols * cell_size}, "
                f"{origin[1] + rows * cell_size}) extends past the "
                f"frame ({width}x{height}) — the board moved or the "
                "geometry is stale.")
    return errors


def cell_centre(geometry, row: int, col: int):
    """(x, y) centre of a cell in frame pixels, or None when the
    cell is outside the geometry. Frame-relative: the driver
    adds the frame's region offset for a screen point."""
    if not isinstance(geometry, dict):
        return None
    try:
        x0, y0 = geometry["origin"]
        size = geometry["cell_size"]
        rows, cols = geometry["rows"], geometry["cols"]
        row, col = int(row), int(col)
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 <= row < rows or not 0 <= col < cols:
        return None
    return (x0 + col * size + size // 2,
            y0 + row * size + size // 2)


def read_cell_grid(frame, geometry, colour_map, *,
                   tolerance: float = _DEFAULT_TOLERANCE) -> dict:
    """Parse a board grid from a frame.

    ``frame`` is a ``grab_virtual`` frame dict (or a raw RGB
    array / PIL image); ``geometry`` is
    ``{"origin": (x, y), "cell_size": n, "rows": r, "cols": c}``
    in frame pixels; ``colour_map`` maps every cell value to
    its reference colours (see ``_validate_colour_map``).

    Returns ``{"ok": True, "board": [[cell, ...], ...],
    "unknown_cells": []}`` — or ``{"ok": False, "reason": ...,
    "unknown_cells": [...], "board": <partial>}`` when any cell
    is unrecognised. An unrecognised cell fails the whole
    board: the chain halts rather than play on a half-read
    board, and the reason names the cells so the user (or the
    field check) can see exactly what the reader could not
    place. Never raises.
    """
    try:
        arr = _frame_to_rgb_array(frame)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc),
                "unknown_cells": [], "board": []}
    height, width = int(arr.shape[0]), int(arr.shape[1])
    errors = _validate_geometry(geometry, width, height)
    if errors:
        return {"ok": False, "reason": " ".join(errors),
                "unknown_cells": [], "board": []}
    map_errors = _validate_colour_map(colour_map, tolerance)
    if map_errors:
        return {"ok": False, "reason": " ".join(map_errors),
                "unknown_cells": [], "board": []}
    x0, y0 = geometry["origin"]
    size = geometry["cell_size"]
    rows, cols = geometry["rows"], geometry["cols"]
    board: list[list[str]] = []
    unknown_cells: list[tuple[int, int]] = []
    for row in range(rows):
        line: list[str] = []
        for col in range(cols):
            value = _classify_cell(
                arr, x0 + col * size, y0 + row * size, size,
                colour_map, tolerance)
            if value == CELL_UNKNOWN:
                unknown_cells.append((row, col))
            line.append(value)
        board.append(line)
    if unknown_cells:
        cells = ", ".join(f"row {r + 1}, column {c + 1}"
                          for r, c in unknown_cells)
        return {
            "ok": False,
            "reason": (
                f"{len(unknown_cells)} cell(s) did not match any "
                "known colour signature — the board is ambiguous, "
                "so I stopped rather than guess. Unrecognised: "
                f"{cells}. (A theme change, a pop-up over the "
                "board, or a colour the profile does not know "
                "yet.)"),
            "unknown_cells": unknown_cells,
            "board": board,
        }
    return {"ok": True, "board": board, "unknown_cells": []}


def calibrate_grid(frame, anchors, *, colour_map=None,
                   tolerance: float = _DEFAULT_TOLERANCE) -> dict:
    """Find the board in a frame by pixel anchors and derive
    its geometry.

    ``anchors`` is ``{"covered": (r, g, b), "rows": r,
    "cols": c}`` with optional ``"tolerance"`` and
    ``"min_fill"`` (default 0.7). The covered-cell colour is
    the anchor: the board is the bounding box of board-coloured
    pixels, and the cell size is the box divided by rows/cols.
    With a ``colour_map`` the mask also covers the blank and
    mine-hit faces (so a mid-game board still calibrates) and
    every derived cell centre is verified against the map;
    without one, calibration assumes a fresh all-covered board
    and verifies the centres are covered.

    Returns ``{"ok": True, "geometry": {...}, "anchor_pixels":
    n, "fill": f}`` or ``{"ok": False, "reason": ...}``.
    A failure names what to do ("bring the game to the front
    in Classic mode, Beginner difficulty, and dismiss the
    pop-up") — the driver surfaces the reason verbatim.
    Never raises.
    """
    try:
        arr = _frame_to_rgb_array(frame)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    if not isinstance(anchors, dict):
        return {"ok": False,
                "reason": "calibration anchors must be a dict with "
                          "covered, rows, cols."}
    covered = anchors.get("covered")
    rows, cols = anchors.get("rows"), anchors.get("cols")
    if (not isinstance(covered, (tuple, list)) or len(covered) != 3
            or any(not isinstance(v, int) or not 0 <= v <= 255
                   for v in covered)):
        return {"ok": False,
                "reason": "calibration anchors need a 'covered' "
                          "(r, g, b) reference colour."}
    if (not isinstance(rows, int) or isinstance(rows, bool)
            or not isinstance(cols, int) or isinstance(cols, bool)
            or rows < 1 or cols < 1):
        return {"ok": False,
                "reason": "calibration anchors need positive integer "
                          f"rows and cols (got {rows!r}x{cols!r})."}
    tol = anchors.get("tolerance", tolerance)
    try:
        tol = float(tol)
    except (TypeError, ValueError):
        return {"ok": False,
                "reason": f"calibration tolerance {tol!r} is not a number."}
    min_fill = anchors.get("min_fill", 0.7)
    try:
        min_fill = float(min_fill)
    except (TypeError, ValueError):
        return {"ok": False,
                "reason": f"calibration min_fill {min_fill!r} is not a number."}
    if colour_map is not None:
        map_errors = _validate_colour_map(colour_map, tol)
        if map_errors:
            return {"ok": False, "reason": " ".join(map_errors)}
        face_refs = [colour_map[face] for face in _FACE_VALUES]
    else:
        face_refs = [[tuple(covered)]]

    height, width = int(arr.shape[0]), int(arr.shape[1])
    # Board mask: every pixel matching any board face colour.
    import numpy as np

    mask = np.zeros((height, width), dtype=bool)
    for refs in face_refs:
        for ref in refs:
            dist = ((arr.astype(np.int32) - np.array(ref, dtype=np.int32)) ** 2).sum(axis=2) ** 0.5
            mask |= dist <= tol
    anchor_pixels = int(mask.sum())
    if anchor_pixels == 0:
        return {
            "ok": False,
            "reason": (
                "no covered-cell pixels found in the frame — the "
                "board is not visible. Bring the game to the front "
                "in Classic mode, Beginner difficulty, and dismiss "
                "any pop-up covering the board."),
        }
    ys, xs = np.where(mask)
    left, top = int(xs.min()), int(ys.min())
    right, bottom = int(xs.max()) + 1, int(ys.max()) + 1
    box_w, box_h = right - left, bottom - top
    cell_w, cell_h = box_w / cols, box_h / rows
    if cell_w < _MIN_CELL_SIZE or cell_h < _MIN_CELL_SIZE:
        return {
            "ok": False,
            "reason": (
                f"the board area found is {box_w}x{box_h} for a "
                f"{rows}x{cols} board — cells would be "
                f"{cell_w:.1f}x{cell_h:.1f} px, too small to read. "
                "The game window may be too small."),
        }
    if abs(cell_w - cell_h) > max(2.0, 0.1 * min(cell_w, cell_h)):
        return {
            "ok": False,
            "reason": (
                f"the board area found is {box_w}x{box_h} for a "
                f"{rows}x{cols} board — cells would be "
                f"{cell_w:.1f}x{cell_h:.1f} px, not square. That is "
                "not a board: a pop-up, an ad, or the wrong mode "
                "may be covering it."),
        }
    fill = anchor_pixels / float(box_w * box_h)
    if fill < min_fill:
        return {
            "ok": False,
            "reason": (
                f"the board area found is only {fill:.0%} "
                "board-coloured — a pop-up, an ad, or a dialog may "
                "be covering part of the board. Dismiss it and "
                "try again."),
        }
    cell_size = int(round((cell_w + cell_h) / 2))
    geometry = {
        "origin": (left, top),
        "cell_size": cell_size,
        "rows": rows,
        "cols": cols,
        "board_rect": (left, top, left + cols * cell_size,
                       top + rows * cell_size),
    }
    # Verify the derived geometry: every cell centre must read
    # as a known value (with the map), or as covered (fresh
    # board, no map). A geometry that fails here looked like a
    # board from the outside but is not one cell-for-cell.
    if colour_map is not None:
        parsed = read_cell_grid(arr, geometry, colour_map,
                                tolerance=tol)
        if not parsed["ok"]:
            return {
                "ok": False,
                "reason": (
                    "the board area found does not parse cell by "
                    f"cell: {parsed['reason']}"),
            }
    else:
        bad = 0
        for row in range(rows):
            for col in range(cols):
                centre = cell_centre(geometry, row, col)
                pixel = tuple(int(v) for v in arr[centre[1], centre[0]])
                if _nearest_within(pixel, [tuple(covered)], tol) is None:
                    bad += 1
        if bad:
            return {
                "ok": False,
                "reason": (
                    f"{bad} of {rows * cols} cell centres do not "
                    "look covered — this is not a fresh board, or "
                    "the board moved. Bring the game to the front "
                    "in Classic mode, Beginner difficulty, and "
                    "dismiss any pop-up."),
            }
    return {"ok": True, "geometry": geometry,
            "anchor_pixels": anchor_pixels, "fill": fill}
