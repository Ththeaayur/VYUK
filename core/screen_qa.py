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
