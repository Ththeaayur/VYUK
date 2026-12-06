"""Meeting copilot, live layer — Build Phase 4 (see ~/workspace/VYUK-build-plan.md §3).

Rolling live transcript + mid-meeting Q&A + live action-item
surfacing, on top of the existing capture/transcription/notes
pipeline (``core/meeting.py`` + ``core/daily_meeting.py``). This
module is the pure, headless half: it holds transcript segments
as they land and answers questions from them. The session half
(the background live-transcription thread, the stop() reconcile)
lives in ``core/meeting.py``.

Deliberate limits (plan §3 Phase 4):

- LOCAL ONLY, $0. Transcription is the existing on-device
  faster-whisper path (``meeting._transcribe_pcm``); this module
  makes no network call and imports no network module.
- GROUNDED OR HONEST. A mid-meeting answer quotes transcript
  segments verbatim, with their timestamps. A question whose
  words are not in the transcript so far gets "That hasn't been
  said yet in this meeting." — never an answer from outside the
  transcript, never a guess.
- NO SPEAKER DIARISATION. Segments are labelled by SOURCE
  (microphone / system audio), never by speaker. There is no
  speaker label anywhere in this module.
- SAME EXTRACTOR, LIVE AND FINAL. Live action items come from
  ``daily_meeting._extract_action_items`` over the transcript so
  far; at ``stop()`` the session reconciles the live store with
  the full transcript (``set_final_transcript``) and builds the
  final notes from that same text with the same extractor — so
  the live items and the final notes agree exactly.
- LIVE MEANS 60-SECOND CHUNKS. The session transcribes each
  60 s of recorded audio as it lands; the first live segment
  appears after about a minute of talking. Shorter than that,
  the honest line is "nothing transcribed yet". The system-audio
  track is transcribed live the same way; both tracks join the
  final transcript at ``stop()`` either way.
- A segment is only added once: ``append`` dedupes on an
  explicit ``segment_id`` (the live thread's
  ``live-<source>-<offset>``), or — with no id — on
  (source, offset, text). Re-polling / re-ingesting the same
  segment is a no-op.
"""

from __future__ import annotations

import hashlib
import re
import threading

__all__ = [
    "LiveTranscript",
    "matches_meeting_question",
    "answer_question",
]

# ------------------------------------------------------------------
# Token overlap, mirroring core/screen_qa.py (same deterministic
# grounding style, same stopwords, plus meeting-specific words
# that carry no signal about *what* was said).
# ------------------------------------------------------------------

_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "what", "whats",
    "what's", "where", "which", "who", "whom", "whose", "when",
    "does", "do", "did", "can", "could", "please", "tell", "me",
    "say", "says", "show", "shows", "showing", "on", "my", "the",
    "it", "its", "this", "that", "there", "here", "and", "or",
    "of", "to", "in", "for", "with", "about", "meeting", "just",
    "yet", "so", "far", "she", "he", "they", "we", "you", "i",
})

# A question about decisions / agreements / action items is
# grounded by ranking segments that carry decision language
# first — still extractive ranking over the transcript, never
# an invented answer.
_DECISION_QUESTION_WORDS = frozenset({
    "decide", "decided", "decision", "decisions", "agree", "agreed",
    "agreement", "action", "actions", "todo", "task", "tasks",
})
_DECISION_MARKERS = (
    "decided", "decision", "agree", "agreed", "go with", "let's",
    "lets", "will do", "shall", "action:", "todo:", "action item:",
)

_MAX_LINES_SHOWN = 8
_MAX_SEGMENT_CHARS = 300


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


def _format_ts(offset_s: float | None) -> str:
    if offset_s is None:
        return "[--:--]"
    total = max(0, int(offset_s))
    return f"[{total // 60:02d}:{total % 60:02d}]"


def _truncate(line: str) -> str:
    line = (line or "").strip()
    if len(line) > _MAX_SEGMENT_CHARS:
        return line[:_MAX_SEGMENT_CHARS].rstrip() + "…"
    return line


# ------------------------------------------------------------------
# Live transcript store.
# ------------------------------------------------------------------

def _answer_line(seg: dict) -> str:
    """One Q&A line: the original (truncated), plus its translation
    beside it when one exists (Phase 16, 16d)."""
    line = (f"• {_format_ts(seg['offset_s'])} [{seg['source']}] "
            f"{_truncate(seg['text'])}")
    if seg.get("translated"):
        line += f" → {_truncate(seg['translated'])} (translation)"
    return line


def _segment_line(seg: dict) -> str:
    """One display line for a segment: original, plus its
    translation beside it when one exists (Phase 16, 16d).
    The translation is labelled; it never replaces the original."""
    line = (f"{_format_ts(seg['offset_s'])} [{seg['source']}] "
            f"{seg['text']}")
    if seg.get("translated"):
        line += f" \u2192 {seg['translated']} (translation)"
    return line


class LiveTranscript:
    """Ordered, deduped transcript segments for one meeting.

    Segments arrive as transcription lands (live thread, or the
    stop-time reconcile). ``transcript_text()`` is the plain
    text the notes extractor runs over; ``transcript_so_far()``
    is the timestamped display form. After ``stop()`` the
    session calls ``set_final_transcript`` with the authoritative
    full transcript, so the live store and the final notes are
    the same text.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._segments: list[dict] = []
        self._seen_ids: set[str] = set()
        self._final_text: str | None = None

    # -- ingest ------------------------------------------------------
    def append(self, text: str, source: str = "microphone",
               offset_s: float | None = None,
               segment_id: str | None = None,
               translated: str | None = None) -> bool:
        """Add one segment; True when it was new, False on a dup.

        Empty / whitespace-only text is never stored. With an
        explicit ``segment_id`` a second append with the same id
        is a no-op; without one, (source, offset, text) is the
        key. Segments keep arrival order. Phase 16 (16d): a
        segment may carry its translation beside the original —
        the original is never replaced by the translation.
        """
        text = str(text or "").strip()
        if not text:
            return False
        source = str(source or "microphone").strip() or "microphone"
        if segment_id is not None:
            key = f"id:{segment_id}"
        else:
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
            key = f"auto:{source}:{offset_s}:{digest}"
        with self._lock:
            if key in self._seen_ids:
                return False
            self._seen_ids.add(key)
            self._segments.append({
                "seq": len(self._segments),
                "source": source,
                "text": text,
                "offset_s": offset_s,
                "segment_id": segment_id,
                "translated": (str(translated).strip()
                               if translated else None),
            })
            return True

    def set_translation(self, segment_id: str,
                        translated: str) -> bool:
        """Attach a translation to a segment already appended
        (Phase 16, 16d — the live loop transcribes first, then
        translates). True when the segment was found; the
        original text is untouched. Never raises."""
        translated = str(translated or "").strip()
        if not translated:
            return False
        with self._lock:
            for seg in self._segments:
                if seg.get("segment_id") == segment_id:
                    seg["translated"] = translated
                    return True
            return False

    def set_translation_by_seq(self, seq: int,
                               translated: str) -> bool:
        """Attach a translation by segment position (the stop-time
        re-translate — after ``set_final_transcript`` the rebuilt
        segments carry no ids, only positions). True when the
        position exists. Never raises."""
        translated = str(translated or "").strip()
        if not translated:
            return False
        with self._lock:
            for seg in self._segments:
                if seg.get("seq") == seq:
                    seg["translated"] = translated
                    return True
            return False

    @property
    def translated_segment_count(self) -> int:
        """Segments carrying a translation so far."""
        with self._lock:
            return sum(1 for seg in self._segments
                       if seg.get("translated"))

    def set_final_transcript(self, text: str) -> None:
        """Reconcile the live store with the authoritative full
        transcript (called by ``MeetingSession.stop()``).

        The full text is split into lines; ``[microphone]`` /
        ``[system audio]`` section headers set the source for
        the lines that follow. A line that was already live
        keeps its live offset (so its quoted timestamp stays
        real); a line first seen here gets the previous
        segment's offset + 30 s (an approximate stamp, never
        presented as exact). Afterwards ``transcript_text()``
        returns ``text`` verbatim, so the final notes — built
        from that text with the same extractor — match the
        live action items exactly.
        """
        text = str(text or "")
        # Reuse live offsets for lines already transcribed live.
        with self._lock:
            live_offsets: dict[tuple[str, str], float | None] = {}
            live_translations: dict[tuple[str, str], str | None] = {}
            live_ids: dict[tuple[str, str], str | None] = {}
            for seg in self._segments:
                key = (seg["source"], seg["text"])
                live_offsets.setdefault(key, seg["offset_s"])
                # Phase 16 (16d): a line already live keeps the
                # translation that was shown for it — the live
                # version is the record of what was shown.
                live_translations.setdefault(
                    key, seg.get("translated"))
                live_ids.setdefault(key, seg.get("segment_id"))
        source = "microphone"
        rebuilt: list[dict] = []
        seen: set[str] = set()
        last_offset: float | None = None
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if line == "[microphone]":
                source = "microphone"
                continue
            if line == "[system audio]":
                source = "system audio"
                continue
            offset = live_offsets.get((source, line))
            if offset is None:
                offset = (None if last_offset is None
                          else last_offset + 30)
            if offset is not None:
                last_offset = offset
            rebuilt.append({
                "seq": len(rebuilt),
                "source": source,
                "text": line,
                "offset_s": offset,
                "segment_id": live_ids.get((source, line)),
                "translated": live_translations.get((source, line)),
            })
            seen.add(f"auto:{source}:{offset}:"
                     f"{hashlib.sha256(line.encode('utf-8')).hexdigest()[:12]}")
        with self._lock:
            self._segments = rebuilt
            self._seen_ids = seen
            self._final_text = text

    # -- reads ---------------------------------------------------------
    @property
    def segments(self) -> list[dict]:
        with self._lock:
            return [dict(seg) for seg in self._segments]

    @property
    def segment_count(self) -> int:
        with self._lock:
            return len(self._segments)

    def transcript_text(self) -> str:
        """Plain transcript text (what the notes extractor runs over)."""
        with self._lock:
            if self._final_text is not None:
                return self._final_text
            return "\n".join(seg["text"] for seg in self._segments)

    def transcript_so_far(self) -> str:
        """Timestamped display form: "[mm:ss] [source] text" per line.

        Phase 16 (16d): a translated segment shows its translation
        beside the original, labelled — never as a quote.
        """
        with self._lock:
            return "\n".join(_segment_line(seg)
                              for seg in self._segments)

    def transcript_bilingual_text(self) -> str:
        """Original + translation per segment, for the transcript
        file (Phase 16, 16d — D-16D-2: every translated segment
        carries its original; a translation is never presented
        as a quote). Segments without a translation render as
        the original alone."""
        with self._lock:
            lines = []
            for seg in self._segments:
                lines.append(
                    f"{_format_ts(seg['offset_s'])} [{seg['source']}] "
                    f"{seg['text']}")
                if seg.get("translated"):
                    lines.append(
                        f"{_format_ts(seg['offset_s'])} "
                        f"[{seg['source']} \u2014 translation] "
                        f"{seg['translated']}")
            return "\n".join(lines)

    def live_action_items(self) -> list[str]:
        """Candidate action items so far — the SAME extractor
        ``produce_meeting_notes`` runs over the full transcript
        (``daily_meeting._extract_action_items``), so the live
        list and the final notes agree by construction."""
        from .daily_meeting import _extract_action_items

        return _extract_action_items(self.transcript_text())


# ------------------------------------------------------------------
# Typed-chat matching (narrow, like screen_qa / file_qa).
#
# Only an explicit meeting question matches: the question must
# name the meeting ("in this meeting", "ask the meeting") so a
# normal turn can never be hijacked by this hook. Returns the
# extracted question ("" = "what's the meeting so far?"), or
# None when the text is not a meeting question.
# ------------------------------------------------------------------

_MEETING_PATTERNS = (
    re.compile(r"^in (?:this|the) meeting[,:]?\s*(.*)$"),
    re.compile(r"^ask (?:the )?meeting\s*[:\-–—]\s*(.+)$"),
    re.compile(r"^(?:what|who|when|where|how|did|was|were|has|have|is|are)\b.*\bin (?:this|the) meeting\??$"),
    re.compile(r"^.*\bmeeting so far\b.*$"),
)


def matches_meeting_question(text: str) -> str | None:
    """Return the meeting question inside ``text``, or None."""
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not norm:
        return None
    for idx, pattern in enumerate(_MEETING_PATTERNS):
        match = pattern.match(norm)
        if not match:
            continue
        if idx in (0, 1):
            groups = [g for g in match.groups() if g]
            return groups[0].strip().rstrip("?").strip() if groups else ""
        if idx == 2:
            # "what did she just decide in this meeting?" — the
            # whole turn is the question to ground.
            return norm.rstrip("?").strip()
        # idx == 3: "... meeting so far" — describe mode.
        return ""
    return None


# ------------------------------------------------------------------
# Mid-meeting Q&A. Pure over a LiveTranscript: no capture, no
# network, no model — token-overlap ranking over the segments
# transcribed so far, verbatim quotes with timestamps.
# ------------------------------------------------------------------

def answer_question(question: str, *, live: LiveTranscript,
                    running: bool,
                    engine_error: str | None = None) -> str:
    """Answer ``question`` from the transcript so far, grounded
    or refused. Never raises.

    - No meeting and nothing transcribed: "No meeting in
      progress".
    - Meeting running, nothing transcribed yet: that honest
      line (plus the engine error when transcription itself
      is unavailable — the meeting still records).
    - Question not in the transcript: "That hasn't been said
      yet in this meeting." + what WAS said, so the user can
      rephrase. Never an answer from outside the transcript.
    - Empty question: the meeting so far (transcript lines +
      live action items).
    """
    try:
        return _answer_question(question, live=live, running=running,
                                engine_error=engine_error)
    except Exception as exc:  # noqa: BLE001 — Q&A never raises
        return (f"I couldn't check the meeting transcript just now "
                f"({exc}).")


def _answer_question(question: str, *, live: LiveTranscript,
                     running: bool,
                     engine_error: str | None = None) -> str:
    segments = live.segments
    question = (question or "").strip()
    if not segments:
        if not running:
            return ("No meeting in progress — start one with "
                    "start_meeting, then ask about it while it runs.")
        if engine_error:
            return (
                "Transcription isn't available right now: "
                f"{engine_error}. The meeting is still recording, "
                "and the full transcript is made when you stop it.")
        return ("Nothing has been transcribed yet in this meeting — "
                "the first part is transcribed after about a minute "
                "of talking. Ask again once something has been said.")

    lines = [seg["text"] for seg in segments]
    items = live.live_action_items()
    header = "" if running else (
        "That meeting has ended — from its transcript:\n")

    if not question:
        # Describe mode: what has been said so far + live items.
        out = [header + "So far in this meeting:"]
        for seg in segments[:_MAX_LINES_SHOWN]:
            out.append(_answer_line(seg))
        if len(segments) > _MAX_LINES_SHOWN:
            out.append(f"(…and {len(segments) - _MAX_LINES_SHOWN} "
                       "more segments.)")
        if items:
            out.append("Action items mentioned so far:")
            for item in items:
                out.append(f"• {_truncate(item)}")
        return "\n".join(out)

    question_tokens = _tokens(question)
    question_words = set(re.findall(r"[a-z0-9][a-z0-9'_-]*",
                                    question.lower()))
    if question_words & {"just", "last", "latest", "recently"} and \
            question_words & {"said", "say"}:
        # Phase 16 (16d): "what did she just say?" is a recency
        # question, not a keyword one — token overlap scores zero
        # against every segment. Answer with the most recent
        # segment(s), original + translation where one exists.
        out = [header + "The last thing said in the meeting:"]
        for seg in segments[-_MAX_LINES_SHOWN:]:
            out.append(_answer_line(seg))
        return "\n".join(out)
    asks_decision = bool(question_words & _DECISION_QUESTION_WORDS)
    ranked = []
    for seg in segments:
        score = _score(question_tokens, seg["text"])
        # Phase 16 (16d): the translated text is searchable too —
        # "what did she just say?" is asked in the target language.
        if seg.get("translated"):
            score = max(score, _score(question_tokens,
                                      seg["translated"]))
        if asks_decision:
            lowered = seg["text"].lower()
            if any(m in lowered for m in _DECISION_MARKERS):
                score += 2
            if seg["text"] in items:
                score += 2
        ranked.append((score, seg["seq"], seg))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    hits = [(score, seg) for score, _seq, seg in ranked if score > 0]

    if not hits:
        out = [header + "That hasn't been said yet in this meeting."]
        out.append("What has been said so far:")
        for seg in segments[:_MAX_LINES_SHOWN]:
            out.append(_answer_line(seg))
        if items:
            out.append("Action items mentioned so far:")
            for item in items:
                out.append(f"• {_truncate(item)}")
        return "\n".join(out)

    out = [header + "From the meeting so far:"]
    for _score_value, seg in hits[:_MAX_LINES_SHOWN]:
        out.append(_answer_line(seg))
    return "\n".join(out)
