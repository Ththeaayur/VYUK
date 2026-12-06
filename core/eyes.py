"""Wave 5 (v5.60) — Senses fusion + settled-screen + visual assertions.

EY-A1/A3: UIA-first / vision-last fusion + AXTree flattening, so
her text-only local brain works from structure, not pictures.
EY-B1/B2: settled-screen primitive — ImageHash + ODiff semantics
implemented in own Pillow code (neither package is imported):
"did it change / did it finish" answered by hashes and diff
percentages logged as evidence, which is MORE private than
screenshots because no image is ever stored.
EY-C1: Midscene visual-assertion semantics (aiAssert / aiWaitFor
shapes) re-implemented in own code — no Midscene code ships
(O-14 read closed in core/pilot_licences_senses.py). Assertion
screenshots are capture-gated by the CALLER under INV-4; this
module never captures anything and never sends anything to a
model. Its verdicts come only from caller-supplied evidence or
from an explicit judge callable: with no judge configured, the
verdict is "no-judge", never a fabricated pass.
"""

from __future__ import annotations

import hashlib
import io

# ---------------------------------------------------------------------------
# EY-A1/A3 — UIA-first / vision-last fusion + AXTree flattening
# ---------------------------------------------------------------------------

def flatten_axtree(elements: list) -> list:
    """Flatten accessibility-tree elements to numbered lines.

    Each element is {role, name, rect=(x, y, w, h), depth}.
    Lines are numbered in tree order so a text-only brain can
    point at one exact control ("click 3") without a picture.
    """
    lines = []
    for index, element in enumerate(elements, start=1):
        depth = int(element.get("depth", 0))
        role = element.get("role", "unknown")
        name = element.get("name", "")
        rect = element.get("rect")
        rect_text = (" @ (%d,%d %dx%d)" % tuple(rect)
                     if rect and len(rect) == 4 else "")
        lines.append("%s[%d] %s: %s%s"
                     % ("  " * depth, index, role, name, rect_text))
    return lines


def fuse_uia_vision(uia_elements: list, vision_text: str = "") -> dict:
    """Fuse UIA structure with vision text, UIA-first.

    UIA elements present -> source "uia": the brain reads
    structure, and vision text is ignored (vision-LAST, not
    vision-beside). UIA empty + vision text present -> source
    "vision". Both empty -> source "none". The source tag is part
    of the record so downstream code never mistakes a picture
    reading for structure.
    """
    if uia_elements:
        lines = flatten_axtree(uia_elements)
        return {
            "source": "uia",
            "text": "\n".join(lines),
            "elements": len(uia_elements),
            "vision_ignored": bool(vision_text),
        }
    if vision_text:
        return {
            "source": "vision",
            "text": vision_text,
            "elements": 0,
            "vision_ignored": False,
        }
    return {"source": "none", "text": "", "elements": 0,
            "vision_ignored": False}


# ---------------------------------------------------------------------------
# EY-B1/B2 — settled-screen primitive (hashes + diffs as evidence)
# ---------------------------------------------------------------------------

def frame_hash(image_bytes: bytes) -> str:
    """Average-hash of a PNG/JPEG frame, as hex.

    Own Pillow code (8x8 grayscale, bits vs the mean). Only the
    hash is ever logged — the frame itself is never stored.
    """
    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes)).convert("L")
    small = image.resize((8, 8), Image.LANCZOS)
    pixels = list(small.getdata())
    mean = sum(pixels) / len(pixels)
    bits = "".join("1" if p >= mean else "0" for p in pixels)
    return "%016x" % int(bits, 2)


# 10g (F6): the diff runs on a 480-wide greyscale pair, the
# same shape as screen_diff — a full-frame RGB diff cost
# ~103 ms at 1920x1080, this one ~5 ms. The threshold matches
# screen_diff's _DIFF_THRESHOLD so the two differs agree on
# what counts as "changed".
_DIFF_WIDTH = 480
_DIFF_THRESHOLD = 30


def diff_pct(image_a_bytes: bytes, image_b_bytes: bytes) -> float:
    """Percentage of pixels changed between two frames (0–100).

    ODiff semantics (percentage changed) in own Pillow code.
    Frames of different sizes compare at the smaller frame's size;
    undecodable input raises ValueError (never a silent 0). The
    comparison runs on a 480-wide greyscale pair (10g F6): a
    full-frame diff is ~20x slower for the same verdict on real
    screen changes.
    """
    from PIL import Image, ImageChops

    try:
        a = Image.open(io.BytesIO(image_a_bytes)).convert("L")
        b = Image.open(io.BytesIO(image_b_bytes)).convert("L")
    except Exception as exc:  # noqa: BLE001 — undecodable input
        raise ValueError("undecodable frame: %s" % exc) from exc
    width = min(a.width, b.width)
    height = min(a.height, b.height)
    if width > _DIFF_WIDTH:
        scale = _DIFF_WIDTH / width
        width = _DIFF_WIDTH
        height = max(1, int(height * scale))
    a = a.resize((width, height), Image.LANCZOS)
    b = b.resize((width, height), Image.LANCZOS)
    diff = ImageChops.difference(a, b)
    pixels = list(diff.getdata())
    changed = sum(1 for p in pixels if p > _DIFF_THRESHOLD)
    return round(100.0 * changed / max(1, len(pixels)), 3)


def evidence_digest(*parts: str) -> str:
    """Short hash binding an evidence record (no image stored)."""
    joined = "\x00".join(parts).encode("utf-8")
    return hashlib.sha256(joined).hexdigest()[:16]


class SettledScreen:
    """'Did it change / did it finish' from hashes alone.

    Feed frame hashes; settled() is True when the last `window`
    hashes are identical — the screen stopped changing. No frame
    bytes are retained, only hashes.
    """

    def __init__(self, window: int = 3):
        self.window = max(1, window)
        self.history: list = []

    def observe(self, image_bytes: bytes) -> str:
        digest = frame_hash(image_bytes)
        self.history.append(digest)
        self.history = self.history[-self.window:]
        return digest

    def settled(self) -> bool:
        if len(self.history) < self.window:
            return False
        return len(set(self.history)) == 1


def wait_for_settled(capture, *, budget_s: float = 0.6,
                     poll_s: float = 0.05, window: int = 2,
                     _monotonic=None, _sleep=None) -> dict:
    """Poll ``capture()`` (-> frame bytes) until the screen is
    hash-stable, or the budget expires. Phase 10a (D6): the
    replacement for fixed sleeps — wait for a *condition*
    (stable hash), not for time to pass, so a fast redraw
    costs ~0 ms of waiting and a slow one still gets its full
    budget. ``capture`` returning None / raising ends the wait
    immediately as not-settled (the caller proceeds with
    whatever it was going to read anyway — settling is
    best-effort, never a blocker). Returns ``{"settled",
    "waited_ms", "polls", "reason", "last_bytes"}``.
    ``_monotonic`` / ``_sleep`` are injectable for tests."""
    import time as _time

    monotonic = _monotonic or _time.monotonic
    sleep = _sleep or _time.sleep
    settled = SettledScreen(window=window)
    started = monotonic()
    polls = 0
    last_bytes = None
    while True:
        try:
            data = capture()
        except Exception as exc:  # noqa: BLE001 — capture failure
            return {"settled": False,
                    "waited_ms": round(
                        (monotonic() - started) * 1000.0, 1),
                    "polls": polls,
                    "reason": "capture failed: %s" % exc,
                    "last_bytes": None}
        if not data:
            return {"settled": False,
                    "waited_ms": round(
                        (monotonic() - started) * 1000.0, 1),
                    "polls": polls,
                    "reason": "capture returned no frame",
                    "last_bytes": None}
        polls += 1
        last_bytes = data
        try:
            settled.observe(data)
        except Exception as exc:  # noqa: BLE001 — undecodable
            # frame: the hash cannot be computed, so settling
            # is unknowable — end the wait, do not raise.
            return {"settled": False,
                    "waited_ms": round(
                        (monotonic() - started) * 1000.0, 1),
                    "polls": polls,
                    "reason": "frame hash failed: %s" % exc,
                    "last_bytes": last_bytes}
        if settled.settled():
            return {"settled": True,
                    "waited_ms": round(
                        (monotonic() - started) * 1000.0, 1),
                    "polls": polls, "reason": "",
                    "last_bytes": last_bytes}
        elapsed = monotonic() - started
        if elapsed >= budget_s:
            return {"settled": False,
                    "waited_ms": round(elapsed * 1000.0, 1),
                    "polls": polls,
                    "reason": "settle budget expired",
                    "last_bytes": last_bytes}
        sleep(min(poll_s, max(0.0, budget_s - elapsed)))


# ---------------------------------------------------------------------------
# EY-C1 — Midscene visual-assertion semantics (own code)
# ---------------------------------------------------------------------------

def assert_from_evidence(prompt: str, evidence: list,
                         judge=None) -> dict:
    """aiAssert shape: does the interface match `prompt`?

    evidence is caller-supplied observations (strings, never
    screenshots — the caller owns capture gating). With no judge
    callable, the verdict is "no-judge": the assertion is
    recorded, not passed, because no VLM evaluated it. With a
    judge, the judge's (verdict, reason) is recorded verbatim
    and the evidence digest binds the record.
    """
    digest = evidence_digest(prompt, *[str(e) for e in evidence])
    if judge is None:
        return {
            "prompt": prompt,
            "verdict": "no-judge",
            "reason": "No VLM judge is configured; the "
            "assertion is recorded, not passed.",
            "evidence_digest": digest,
            "evidence_count": len(evidence),
        }
    verdict, reason = judge(prompt, evidence)
    return {
        "prompt": prompt,
        "verdict": verdict,
        "reason": reason,
        "evidence_digest": digest,
        "evidence_count": len(evidence),
    }


def wait_for(probe, prompt: str, timeout_s: float = 10.0,
             interval_s: float = 0.5) -> dict:
    """aiWaitFor shape: poll probe() until truthy or timeout.

    probe is caller-supplied (e.g. a settled-screen check). The
    record states waited seconds and whether the condition ever
    held; a timeout is a failed wait, not a pass.
    """
    import time

    deadline = time.monotonic() + timeout_s
    waited = 0.0
    while True:
        try:
            if probe():
                return {"prompt": prompt, "verdict": "met",
                        "waited_s": round(waited, 2)}
        except Exception as exc:  # noqa: BLE001 — probe failure
            return {"prompt": prompt, "verdict": "probe-error",
                    "reason": str(exc), "waited_s": round(waited, 2)}
        if time.monotonic() >= deadline:
            return {"prompt": prompt, "verdict": "timeout",
                    "waited_s": round(waited, 2)}
        time.sleep(min(interval_s, deadline - time.monotonic()))
        waited = time.monotonic() - (deadline - timeout_s)


# ---------------------------------------------------------------------------
# Phase 21 §9 — continuous eyes mode (change-driven loop)
# ---------------------------------------------------------------------------

# What counts as "meaningful" is a short, explicit list — data,
# not a model judgment (R-21-4). The owner edits it by voice
# (add/remove a kind); the loop never invents a kind. Verbosity
# selects which kinds speak: 1 = only important things (the
# default), 2 = + button_enabled + focused_text, 3 = everything
# including any text change. A progress bar advancing, a clock
# ticking, or the mouse moving is none of these — noise, and the
# loop says nothing (P-21-9b).
_EYES_KNOWN_KINDS = ("new_window", "new_dialog", "notification",
                     "foreground_app_change", "button_enabled",
                     "focused_text", "text_change")
_EYES_DEFAULT_KINDS = ("new_window", "new_dialog", "notification",
                       "foreground_app_change", "button_enabled",
                       "focused_text")
_EYES_VERBOSITY_KINDS = {
    1: ("new_window", "new_dialog", "notification",
        "foreground_app_change"),
    2: ("new_window", "new_dialog", "notification",
        "foreground_app_change", "button_enabled", "focused_text"),
    3: ("new_window", "new_dialog", "notification",
        "foreground_app_change", "button_enabled", "focused_text",
        "text_change"),
}
# Cheap change check: below this diff the frame counts as
# unchanged and the evidence stage never runs (§9d: ≤ 50 ms).
_EYES_DIFF_THRESHOLD_PCT = 0.5


def normalize_eyes_evidence(raw):
    """A collect_screen_evidence dict (or a hand-built dict in
    tests) -> the normalized evidence the classifier reads.
    ``window`` is the foreground title (the "Active window: "
    prefix stripped); ``app`` is the foreground process name
    when the caller knows it (collect_screen_evidence does not
    carry one — a missing app simply never fires the
    foreground_app_change kind); ``dialog`` marks a modal dialog;
    ``controls`` are "• Name (Type)" lines, or structured dicts
    {"name", "role", "enabled"} when the UIA layer supplies
    them (only the structured shape can fire button_enabled);
    ``notification`` is a new toast/banner text; ``focused_text``
    is the text of the focused control; ``ocr_low_confidence``
    carries L-21-25 into the spoken sentence."""
    raw = raw if isinstance(raw, dict) else {}
    window = str(raw.get("window") or "")
    if window.startswith("Active window: "):
        window = window[len("Active window: "):]
    blocked = str(raw.get("blocked") or "")
    capture_error = str(raw.get("capture_error") or "")
    ocr_note = str(raw.get("ocr_note") or "")
    return {
        "window": window,
        "app": str(raw.get("app") or ""),
        "dialog": bool(raw.get("dialog")),
        "notification": str(raw.get("notification") or ""),
        "focused_text": str(raw.get("focused_text") or ""),
        "ocr_text": str(raw.get("ocr_text") or ""),
        "controls": list(raw.get("controls") or []),
        "ocr_low_confidence": bool(raw.get("ocr_low_confidence")),
        # Two different honest states: "unavailable" means the
        # screen itself could not be seen (denylist / capture
        # failure — L-21-26, never a stale frame); "unreadable"
        # means the frame was captured but its text could not be
        # read (OCR failed — the change is still described, as
        # "something changed here that I can't read").
        "unavailable": bool(blocked or capture_error),
        "unavailable_reason": blocked or capture_error,
        "unreadable": bool(ocr_note or raw.get("unreadable")),
        "unreadable_reason": ocr_note
                             or str(raw.get("unreadable_reason") or ""),
    }


def _control_name(control):
    if isinstance(control, dict):
        return str(control.get("name") or "")
    text = str(control or "").lstrip("•").strip()
    if " (" in text:
        return text.rsplit(" (", 1)[0].strip()
    return text


def _control_is_button(control):
    if isinstance(control, dict):
        return str(control.get("role") or "").lower() in (
            "button", "pushbutton", "menuitem")
    return "(Button)" in str(control or "")


def classify_eyes_change(before, after, kinds=None):
    """[{'kind', 'detail'}] for what meaningfully changed between
    two normalized evidence dicts, or [] for noise. Pure: no
    capture, no cloud, no speak. ``before`` None (the first
    frame) is the baseline, never a change. ``kinds`` filters to
    the owner's editable list (default: the full default list)."""
    if before is None or after is None:
        return []
    wanted = set(kinds if kinds is not None else _EYES_DEFAULT_KINDS)
    found = []

    def _add(kind, detail):
        if kind in wanted:
            found.append({"kind": kind, "detail": detail})

    before_app = str(before.get("app") or "")
    after_app = str(after.get("app") or "")
    if before_app and after_app and before_app != after_app:
        _add("foreground_app_change", after_app)
    before_window = str(before.get("window") or "")
    after_window = str(after.get("window") or "")
    if before_window != after_window and after_window:
        if after.get("dialog"):
            _add("new_dialog", after_window)
        else:
            _add("new_window", after_window)
    before_note = str(before.get("notification") or "")
    after_note = str(after.get("notification") or "")
    if after_note and after_note != before_note:
        _add("notification", after_note)
    before_focused = str(before.get("focused_text") or "")
    after_focused = str(after.get("focused_text") or "")
    if after_focused and after_focused != before_focused:
        _add("focused_text", after_focused)
    before_controls = list(before.get("controls") or [])
    after_controls = list(after.get("controls") or [])
    before_by_name = {}
    for control in before_controls:
        if isinstance(control, dict):
            before_by_name[_control_name(control)] = control
    for control in after_controls:
        if not isinstance(control, dict):
            continue
        name = _control_name(control)
        previous = before_by_name.get(name)
        if previous is None:
            continue
        was = previous.get("enabled")
        now = control.get("enabled")
        if was is False and now is True:
            _add("button_enabled", name)
    before_text = str(before.get("ocr_text") or "")
    after_text = str(after.get("ocr_text") or "")
    if after_text and after_text != before_text:
        _add("text_change", after_text[:200])
    return found


def describe_eyes_change(kinds, before, after):
    """One short spoken sentence for a classified change (local
    only — no cloud call, ever). Screen text is quoted as a
    quote, never spoken as an instruction (Phase 18 provenance:
    screen content is DATA). Low-confidence OCR is hedged
    ("it looks like it says…", L-21-25); an unreadable region
    says so honestly instead of guessing. "" when there is
    nothing to say."""
    if not kinds:
        return ""
    after = after or {}
    hedge = "It looks like it says " if after.get(
        "ocr_low_confidence") else ""
    unreadable = bool(after.get("unreadable"))
    buttons = [_control_name(c) for c in
               (after.get("controls") or [])
               if _control_is_button(c)][:3]
    button_text = (" — " + ", ".join(buttons)) if buttons else ""
    sentences = []
    for change in kinds[:2]:
        kind = change.get("kind")
        detail = str(change.get("detail") or "")
        if kind == "new_dialog":
            if unreadable and not detail:
                sentences.append(
                    "A dialog appeared, but I can't read it.")
            else:
                sentences.append(
                    "A dialog appeared: '%s'%s."
                    % (detail, button_text))
        elif kind == "new_window":
            sentences.append("Now in '%s'%s." % (detail, button_text))
        elif kind == "foreground_app_change":
            window = str(after.get("window") or "")
            sentences.append("Switched to %s%s."
                             % (detail, (" — " + window) if window
                                else ""))
        elif kind == "notification":
            sentences.append("Notification: '%s'." % detail)
        elif kind == "button_enabled":
            sentences.append("The '%s' button is now available."
                             % detail)
        elif kind == "focused_text":
            sentences.append("%s'%s'."
                             % (hedge, detail[:200]))
        elif kind == "text_change":
            if unreadable:
                sentences.append(
                    "Something changed here that I can't read.")
            else:
                sentences.append("%sThe screen text changed."
                                 % hedge)
    if not sentences:
        if unreadable:
            return "Something changed here that I can't read."
        return ""
    return " ".join(sentences)


class EyesLoop:
    """The continuous eyes loop: cheap change check first, speak
    only when something meaningful changed.

    A tick is: (1) stop-word check — every tick, before anything
    else; (2) cheap frame diff (10a diff_pct, ~5 ms) — no change
    means no evidence call, no OCR, no speech; (3) on change,
    scoped evidence (the already-captured frame is reused, never
    re-captured); (4) classify + describe locally; (5) speak one
    short sentence — unless the owner is typing, in which case
    the sentence is held, never talked over them. The baseline
    advances every tick, so a static dialog is described once
    (dedup). No cloud call exists anywhere in the loop. The loop
    never raises out of tick(); a failure is recorded in
    last_error and the tick ends.
    """

    def __init__(self, *, capture=None, evidence=None, describe=None,
                 speak=None, should_stop=None, user_typing=None,
                 interval_s=1.0, kinds=None, verbosity=1,
                 sleep=None, monotonic=None):
        import threading
        import time as _time

        self._capture = capture
        self._evidence_fn = evidence
        self._describe = describe or describe_eyes_change
        self._speak = speak
        self._should_stop = should_stop or (lambda: False)
        self._user_typing = user_typing or (lambda: False)
        self.interval_s = max(0.1, float(interval_s or 1.0))
        self.kinds = list(kinds if kinds is not None
                          else _EYES_DEFAULT_KINDS)
        self.verbosity = 1 if verbosity not in (1, 2, 3) else verbosity
        self._sleep = sleep or _time.sleep
        self._monotonic = monotonic or _time.monotonic
        self._lock = threading.RLock()
        self._thread = None
        self.running = False
        self.paused_until = 0.0
        self._baseline_frame = None
        self._baseline_evidence = None
        self.spoken: list[str] = []
        self.ticks = 0
        self.changes_seen = 0
        self.last_sentence = ""
        self.last_error = ""

    # -- configuration (voice-editable) ------------------------------
    def set_verbosity(self, level):
        """(True, msg) — 1 quiet, 2 standard, 3 everything."""
        try:
            level = int(level)
        except (TypeError, ValueError):
            return False, "Verbosity is 1, 2, or 3."
        if level not in (1, 2, 3):
            return False, "Verbosity is 1, 2, or 3."
        with self._lock:
            self.verbosity = level
        names = {1: "only important things",
                 2: "important things and focused text",
                 3: "everything"}
        return True, ("Eyes verbosity set to %d — %s."
                      % (level, names[level]))

    def set_kinds(self, kinds):
        """Replace the meaningful-change list (validated)."""
        cleaned = [k for k in (kinds or [])
                   if k in _EYES_KNOWN_KINDS]
        unknown = [k for k in (kinds or [])
                   if k not in _EYES_KNOWN_KINDS]
        if unknown:
            return False, ("I don't know these change kinds: %s. "
                           "Known kinds: %s."
                           % (", ".join(unknown),
                              ", ".join(_EYES_KNOWN_KINDS)))
        with self._lock:
            self.kinds = cleaned
        return True, ("Eyes will now report: %s."
                      % (", ".join(cleaned) or "nothing"))

    def add_kind(self, kind):
        with self._lock:
            if kind in self.kinds:
                return True, "'%s' is already reported." % kind
            return self.set_kinds(self.kinds + [kind])

    def remove_kind(self, kind):
        with self._lock:
            if kind not in self.kinds:
                return True, "'%s' was not reported." % kind
            return self.set_kinds(
                [k for k in self.kinds if k != kind])

    def pause(self, minutes=1):
        """Quiet for a while ("quiet for a minute"). The baseline
        re-sets on resume, so no flood of stale changes speaks."""
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            minutes = 1.0
        with self._lock:
            self.paused_until = self._monotonic() + max(
                0.0, minutes) * 60.0
            self._baseline_frame = None
            self._baseline_evidence = None
        return True, ("Eyes quiet for %s minute(s)."
                      % ("%g" % minutes))

    # -- the tick ------------------------------------------------------
    def _default_capture(self):
        from .screen_qa import _default_capture

        return _default_capture()

    def _default_evidence(self, frame):
        from .screen_qa import collect_screen_evidence

        return normalize_eyes_evidence(collect_screen_evidence(
            capture=lambda: frame))

    def _default_speak(self, sentence):
        try:
            from .skills_plus_voice_focus import speak_text
        except Exception:  # noqa: BLE001 — no voice stack
            return
        try:
            speak_text(sentence)
        except Exception:  # noqa: BLE001 — speech never breaks
            pass  # the loop; the sentence stays in the log

    def tick(self):
        """One cycle. Returns a dict: stopped / paused / error /
        spoke / kinds / changed_pct. Never raises."""
        with self._lock:
            self.ticks += 1
            try:
                if self._should_stop():
                    self.running = False
                    return {"stopped": True,
                            "reason": "stop word"}
                if self._monotonic() < self.paused_until:
                    return {"paused": True}
                capture = self._capture or self._default_capture
                try:
                    frame = capture()
                except Exception as exc:  # noqa: BLE001
                    self.last_error = "Screen capture failed: %s" % exc
                    return {"error": self.last_error}
                if not frame:
                    # L-21-26: a screen that cannot be seen is
                    # reported unavailable — never a stale frame.
                    self.last_error = ("The screen is unavailable "
                                       "right now.")
                    return {"error": self.last_error}
                if self._baseline_frame is None:
                    self._baseline_frame = frame
                    try:
                        evidence_fn = (self._evidence_fn
                                       or self._default_evidence)
                        self._baseline_evidence = \
                            normalize_eyes_evidence(evidence_fn(frame))
                    except Exception:  # noqa: BLE001 — baseline
                        self._baseline_evidence = \
                            normalize_eyes_evidence({})
                    return {"baseline": True}
                try:
                    changed_pct = diff_pct(self._baseline_frame, frame)
                except ValueError:
                    changed_pct = 100.0
                # Cheap check first: below threshold the frame
                # counts as unchanged — the evidence stage (OCR)
                # never runs, and the baseline frame simply
                # advances. The evidence stays the last read one;
                # the next above-threshold tick reports the
                # accumulated change as one change.
                self._baseline_frame = frame
                if changed_pct <= _EYES_DIFF_THRESHOLD_PCT:
                    return {"changed_pct": changed_pct, "kinds": []}
                evidence_fn = self._evidence_fn or self._default_evidence
                try:
                    after = normalize_eyes_evidence(evidence_fn(frame))
                except Exception as exc:  # noqa: BLE001
                    self.last_error = ("Screen evidence failed: %s"
                                       % exc)
                    return {"error": self.last_error}
                before = self._baseline_evidence
                self._baseline_evidence = after
                if isinstance(after, dict) and after.get("unavailable"):
                    self.last_error = str(
                        after.get("unavailable_reason")
                        or "The screen could not be seen.")
                    return {"error": self.last_error,
                            "changed_pct": changed_pct}
                kinds = classify_eyes_change(
                    before, after, kinds=self.kinds)
                if not kinds:
                    return {"changed_pct": changed_pct, "kinds": []}
                self.changes_seen += 1
                allowed = set(_EYES_VERBOSITY_KINDS[self.verbosity])
                speakable = [k for k in kinds
                             if k["kind"] in allowed]
                if not speakable:
                    return {"changed_pct": changed_pct,
                            "kinds": [k["kind"] for k in kinds],
                            "held": "verbosity"}
                sentence = self._describe(speakable, before, after)
                if not sentence:
                    return {"changed_pct": changed_pct,
                            "kinds": [k["kind"] for k in kinds]}
                if self._user_typing():
                    return {"changed_pct": changed_pct,
                            "kinds": [k["kind"] for k in kinds],
                            "held": "owner typing"}
                speak = self._speak or self._default_speak
                try:
                    speak(sentence)
                except Exception:  # noqa: BLE001 — speech never
                    pass  # breaks the loop
                self.spoken.append(sentence)
                self.spoken = self.spoken[-50:]
                self.last_sentence = sentence
                return {"changed_pct": changed_pct,
                        "kinds": [k["kind"] for k in kinds],
                        "spoke": sentence}
            except Exception as exc:  # noqa: BLE001 — a tick never
                self.last_error = str(exc)  # raises
                return {"error": self.last_error}

    # -- lifecycle -----------------------------------------------------
    def start(self):
        """Start the background loop (idempotent)."""
        import threading

        with self._lock:
            if self.running:
                return False, "Eyes mode is already on."
            self.running = True
            self._baseline_frame = None
            self._baseline_evidence = None
        thread = threading.Thread(target=self._run, daemon=True,
                                  name="vyuk-eyes-loop")
        with self._lock:
            self._thread = thread
        thread.start()
        return True, "Eyes on — I'll speak when something important changes."

    def _run(self):
        while True:
            with self._lock:
                if not self.running:
                    return
            result = self.tick()
            if result.get("stopped"):
                with self._lock:
                    self.running = False
                return
            self._sleep(self.interval_s)

    def stop(self):
        """Stop the loop. Always works, including mid-sentence."""
        with self._lock:
            was_running = self.running
            self.running = False
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if was_running:
            return True, "Eyes off."
        return True, "Eyes mode was not running."

    def status(self):
        """The loop's state, for eyes_status."""
        with self._lock:
            return {
                "running": self.running,
                "verbosity": self.verbosity,
                "kinds": list(self.kinds),
                "ticks": self.ticks,
                "changes_seen": self.changes_seen,
                "spoken_count": len(self.spoken),
                "last_sentence": self.last_sentence,
                "last_error": self.last_error,
                "paused": self._monotonic() < self.paused_until,
            }
