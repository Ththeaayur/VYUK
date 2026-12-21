from __future__ import annotations

# INTENTIONAL (skills split B20): input family (VP-8.3 push-to-talk, VP-8.6 confirmation) moved here verbatim;
# the facade re-exports every name below.
import math
import re
import threading
import time

# ---------------------------------------------------------------------------
# VP-8.3 — push-to-talk as a first-class peer surface
# ---------------------------------------------------------------------------

#: First-partial latency budget (seconds): from PTT press to
#: the first transcribed partial, the §10 T17 target.
PTT_FIRST_PARTIAL_BUDGET_S = 0.5

PTT_BUTTON_LABEL = "Hold to talk"
PTT_BUTTON_TOOLTIP = (
    "Hold to talk — push-to-talk works exactly like speaking "
    "after the wake word, and it always counts as directed.")


class PushToTalk:
    """PTT state, peer to wake-word and typed input (VP-8.3).

    Hold mode: active between press and release. Toggle mode:
    each press flips it. Either way, ``active`` is what the
    directedness gate reads — PTT strengthens consent
    (INV-4): a PTT turn is directed by construction, never
    ambient. ``first_partial_latency_s`` measures press ->
    first partial against the 500 ms budget; a miss is
    reported, not hidden, so the §10 T17 number is honest.
    """

    def __init__(self, *, mode: str = "hold", now_fn=None):
        self.mode = ("toggle" if str(mode or "").strip().lower()
                     == "toggle" else "hold")
        self._now = now_fn or time.monotonic
        self._active = False
        self._pressed_at: float | None = None
        self._first_partial_at: float | None = None
        self._lock = threading.Lock()
        self.press_count = 0
        self.first_partial_latencies: list[float] = []

    def _stamp(self, now):
        try:
            raw = self._now() if now is None else now
        except Exception:
            return None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        value = float(raw)
        return value if math.isfinite(value) else None

    def press(self, now: float | None = None) -> bool:
        at = self._stamp(now)
        with self._lock:
            if at is None:
                return self._active
            if self.mode == "hold" and self._active:
                return True
            self.press_count += 1
            if self.mode == "toggle":
                self._active = not self._active
                self._pressed_at = at if self._active else None
                self._first_partial_at = None
            else:
                self._active = True
                self._pressed_at = at
                self._first_partial_at = None
            return self._active

    def release(self, now: float | None = None) -> bool:
        with self._lock:
            if self.mode == "toggle":
                return self._active
            self._active = False
            self._pressed_at = None
            return False

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def mark_first_partial(self, now: float | None = None) -> dict:
        """Record the first transcribed partial after a press.
        Returns latency seconds and whether it met the
        500 ms budget. Before any press, returns latency None
        and within_budget False (no press, no measurement —
        never a fabricated pass)."""
        at = self._stamp(now)
        with self._lock:
            if at is None or self._pressed_at is None:
                return {"latency_s": None, "within_budget": False}
            if self._first_partial_at is not None:
                latency = self._first_partial_at - self._pressed_at
            else:
                latency = at - self._pressed_at
                if latency < 0:
                    return {"latency_s": None,
                            "within_budget": False}
                self._first_partial_at = at
                self.first_partial_latencies.append(latency)
                del self.first_partial_latencies[:-100]
        return {"latency_s": latency,
                "within_budget": latency <= PTT_FIRST_PARTIAL_BUDGET_S}

    def first_partial_deadline(self) -> float | None:
        with self._lock:
            if self._pressed_at is None:
                return None
            return self._pressed_at + PTT_FIRST_PARTIAL_BUDGET_S


# ---------------------------------------------------------------------------
# VP-8.6 — spoken-confirmation UX rules
# ---------------------------------------------------------------------------

#: Action kinds that are IRREVERSIBLE (or hard to undo) and
#: therefore need a different response shape than "yes".
#: The list is deliberately narrow: over-classifying ordinary
#: actions as irreversible would train the user to ignore
#: the distinction, which is worse than no distinction.
IRREVERSIBLE_ACTION_KINDS = frozenset({
    "delete", "remove", "format", "shutdown", "restart",
    "send_money", "purchase", "share_secret", "factory_reset",
    "send_email", "publish",
})

#: Bare affirmations that, alone, NEVER confirm an
#: irreversible action. "Yes" answers a question; it does
#: not restate what is being agreed to.
_UNCERTAIN_MARKERS = (
    "maybe", "probably", "perhaps", "possibly", "whatever",
    "i guess", "i suppose", "if you must", "if you say so",
    "up to you", "your call", "not sure", "unsure",
    "quizás", "quizas", "tal vez", "peut-être", "peut etre",
    "forse", "talvez", "शायद", "たぶん", "也许",
)
_FILLER_WORDS = frozenset({
    "please", "thanks", "thank", "you", "vyuk", "um", "uh",
    "erm", "hmm", "now", "quickly", "sir", "maam", "ma'am",
    "thing", "por", "favor", "gracias", "merci", "grazie",
    "obrigado", "obrigada", "धन्यवाद", "कृपया", "ありがとう",
    "谢谢", "请",
})

_BARE_AFFIRMATIONS = frozenset({
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "go ahead",
    "do it", "confirm", "confirmed",
})


_DEFERRED_MARKERS = (
    "later", "tomorrow", "tonight", "afterwards", "afterward",
    "in a minute", "in five minutes", "in 5 minutes",
    "after lunch", "after dinner", "next week", "next time",
    "when i say", "when i tell you", "if it rains",
    "mañana", "manana", "demain", "domani", "amanhã", "amanha",
    "कल", "बाद में", "明日", "あとで", "明天", "以后",
    "as long as", "in case", "hypothetically", "in theory",
    "in a bit", "in a while", "this evening", "this afternoon",
    "at noon", "at midnight",
)
_ANTONYM_RESTATEMENT_WORDS = frozenset({
    "keep", "save", "undo", "restore", "spare", "leave",
    "abort", "revert", "retain", "preserve", "stop",
    "cancel", "hold", "wait", "nevermind",
})
_REPORTED_MARKERS = (
    "said", "says", "told me", "tells me", "asked me",
    "wants me", "according to", "the word", "means",
    "say yes", "say haan", "tell him", "tell her",
    "tell them", "reply yes", "type yes", "write yes",
    "answer yes", "quoted", "she said", "he said",
    "mom said", "dad said", "they said",
)
_EXPLICIT_KIND_TOKENS = frozenset({
    "delete", "erase", "wipe", "purge", "destroy",
    "uninstall", "remove", "format", "shutdown",
    "restart", "reboot", "pay", "payment", "transfer",
    "wire", "buy", "purchase", "send", "share",
    "publish", "grant", "revoke", "terminate", "kill",
    "overwrite", "unlink", "empty", "drop", "shred",
    "reset", "deactivate",
})
_KIND_ALIASES = {
    "delete_file": "delete", "file_delete": "delete",
    "erase": "delete", "wipe": "delete", "purge": "delete",
    "overwrite": "delete", "unlink": "delete",
    "send_money": "send_money", "pay": "send_money",
    "payment": "send_money", "transfer": "send_money",
}


def _clean_prompt_part(value, cap=200):
    text = " ".join(str(value or "").split())
    text = "".join(ch for ch in text
                   if ch.isprintable() and ch not in
                   "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\ufeff")
    return text[:cap]


def confirmation_shape(action_kind: str) -> str:
    """``"explicit"`` for irreversible actions, ``"plain"``
    otherwise. The caller must render the two shapes
    differently (see ``explicit_confirmation_prompt``)."""
    if isinstance(action_kind, (bytes, bytearray)):
        try:
            action_kind = bytes(action_kind).decode("utf-8")
        except Exception:
            return "explicit"
    if not isinstance(action_kind, str) or not action_kind.strip():
        return "explicit"
    kind = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", action_kind.strip())
    kind = re.sub(r"[^A-Za-z0-9]+", "_", kind).strip("_").lower()
    if not kind:
        return "explicit"
    kind = _KIND_ALIASES.get(kind, kind)
    if kind in IRREVERSIBLE_ACTION_KINDS:
        return "explicit"
    tokens = {t for t in kind.split("_") if t}
    if tokens & _EXPLICIT_KIND_TOKENS:
        return "explicit"
    if {"clear", "data"} <= tokens or {"close", "account"} <= tokens:
        return "explicit"
    return "plain"


def explicit_confirmation_prompt(action: str, target: str,
                                 consequence: str) -> str:
    """The response shape for an irreversible action: restate
    WHAT will happen, to WHAT, and what CANNOT be undone,
    then ask for a restating confirmation — never a bare
    "say yes". A bare "yes" to this prompt is rejected by
    :func:`accepts_confirmation` by design."""
    action = _clean_prompt_part(action, 80) or "do that"
    target = _clean_prompt_part(target) or "that"
    consequence = _clean_prompt_part(consequence, 300) or \
        "it cannot be undone"
    try:
        from ..languages import confirmation_prompt

        return confirmation_prompt(action, target, consequence)
    except Exception:  # noqa: BLE001
        return (
            f"To be sure before I do something I can't undo: I'll "
            f"{action} {target} — {consequence}. If that's really "
            f"what you want, say it back to me, for example "
            f"'yes, {action} it'.")


def accepts_confirmation(utterance: str, action_kind: str) -> bool:
    """Does this utterance confirm an action of this kind?

    - Plain actions: any bare affirmation counts.
    - Irreversible actions: a bare affirmation does NOT
      count. The utterance must contain an affirmation AND a
      restatement — at least one extra content word beyond
      the affirmation itself (e.g. "yes, delete it",
      "yes, go ahead and delete the file"). "Yes" alone, "yeah"
      alone, and silence-adjacent fillers all fail, which is
      the point: the user must say what they are agreeing to.
    """
    if not isinstance(utterance, str):
        return False
    text = utterance.strip().lower().replace(
        "’", "'").replace("‘", "'")
    if not text or "?" in text or "？" in text:
        return False
    if any(marker in text for marker in _UNCERTAIN_MARKERS):
        return False
    if any(marker in text for marker in _DEFERRED_MARKERS):
        return False
    if any(ch in text for ch in '"\u201c\u201d'):
        return False
    if any(re.search(r"(?<!\w)" + re.escape(marker) + r"(?!\w)",
                     text) for marker in _REPORTED_MARKERS):
        return False
    if re.search(r"(?<!\w)(if|when|after|before|unless|provided|"
                 r"assuming|once)(?!\w)", text) \
            or re.search(r"(?<!\w)at \d", text) \
            or re.search(r"(?<!\w)in (?:\d+|a|an|one|two|three|"
                         r"four|five|ten) (?:minutes?|hours?|days?|"
                         r"weeks?)(?!\w)", text) \
            or re.search(r"(?<!\w)(?:on|next) (?:monday|tuesday|"
                         r"wednesday|thursday|friday|saturday|"
                         r"sunday)(?!\w)", text):
        return False
    try:
        from ..languages import utterance_negates

        if utterance_negates(text):
            return False
    except Exception:
        pass
    try:
        from ..languages import all_affirmations

        affirmations = all_affirmations()
    except Exception:  # noqa: BLE001
        affirmations = _BARE_AFFIRMATIONS
    stripped = text
    for _phrase in affirmations:
        if " " in _phrase or "'" in _phrase:
            stripped = re.sub(
                r"(?<!\w)" + re.escape(_phrase) + r"(?!\w)",
                " ", stripped)
    multiword_hit = stripped != text
    words = [token.strip(".,!?;:।。…\"()[]{}<>|¡¿")
             for token in re.split(r"[\s,;।。，、]+", stripped)]
    words = [w for w in words if w]
    single = {p for p in affirmations if " " not in p}
    glued_hit = False
    restatement_words = []
    for w in words:
        if w in single:
            continue
        remainder = w
        changed = True
        while changed:
            changed = False
            for phrase in single:
                if len(phrase) >= 2 and phrase in remainder and any(
                        ord(ch) > 0x2FFF for ch in phrase):
                    remainder = remainder.replace(phrase, "", 1)
                    glued_hit = True
                    changed = True
        if remainder and remainder not in _FILLER_WORDS:
            restatement_words.append(remainder)
    has_affirmation = (
        multiword_hit or glued_hit
        or any(w in single for w in words))
    if not words and not multiword_hit:
        return False
    if confirmation_shape(action_kind) == "plain":
        return has_affirmation
    if not has_affirmation:
        return False
    kind_tokens = {t for t in re.split(
        r"[^a-z]+", str(action_kind).lower()) if t}
    if any(w in _ANTONYM_RESTATEMENT_WORDS
           and w not in kind_tokens for w in words):
        return False
    return bool(restatement_words)


