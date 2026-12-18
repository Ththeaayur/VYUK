"""Extractive text summarisation — VYUK's own code (R8-3, sumy PORT).

sumy (miso-belica/sumy, Apache-2.0) was measured and NOT adopted:
its base closure pulls nltk + breadability + docopt-ng +
lxml-html-clean + pycountry + requests (plus defusedxml / click /
joblib / regex / tqdm via nltk) — roughly ten new packages for an
algorithm that is ~150 lines of stdlib — and its sentence tokenizer
needs nltk ``punkt`` data, which ships in NO wheel and would have
to be downloaded at runtime (forbidden by the tree's discipline)
or operator-provisioned as a second data surface. The algorithm
(TextRank, Mihalcea & Tarau 2004) is ported here as own code:
sentence split -> word-overlap similarity graph -> PageRank ->
top-N sentences in original document order. Deterministic, no
network, no files, no state, no model, no bundled data.

The one deliberate limitation: the stopword list is English.
Sentence splitting is punctuation-based and works on any text,
but the ranking only discounts English stopwords, so a
non-English transcript ranks on raw word overlap instead — it
still returns the most-connected sentences, just with noisier
scores. That is stated, not hidden.
"""

from __future__ import annotations

import math
import re
from core.funnel.tools_registry_core import _funnel_only_fn


# TextRank damping factor (Mihalcea & Tarau 2004).
_DAMPING = 0.85
_MAX_ITERATIONS = 50
_CONVERGENCE = 1e-4
# A sentence is never split after one of these (case-insensitive,
# trailing period stripped before the check).
_ABBREVIATIONS = frozenset({
    "mr", "mrs", "ms", "dr", "st", "sr", "jr", "vs", "etc", "e.g",
    "i.e", "u.s", "u.k", "a.m", "p.m", "no", "fig", "approx",
    "prof", "rev", "hon", "capt", "lt", "col", "gen", "sgt",
})

_STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be
because been before being below between both but by could did do
does doing down during each few for from further had has have
having he her here hers herself him himself his how i if in into
is it its itself just me more most my myself no nor not of off on
once only or other our ours ourselves out over own same she should
so some such than that the their theirs them themselves then there
these they this those through to too under until up very was we
were what when where which while who whom why will with you your
yours yourself yourselves
""".split())

# A sentence ends at . ! or ? when the next non-space character
# starts a new sentence (capital, digit, open quote/paren) or the
# line ends. Newlines are sentence boundaries on their own:
# meeting transcripts are one utterance per line.
_SENTENCE_END = re.compile(r"[.!?]+[\"'\)\]]*\s*(?=[A-Z0-9\"'\(\[]|$)")
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def split_sentences(text: str) -> list[str]:
    """Split text into sentences (newlines are boundaries too).

    Abbreviations (Mr., e.g., U.S., ...) and decimals (3.5) never
    end a sentence. Leading bullets, dashes and quotes are
    stripped. Exact duplicates are dropped, keeping the first
    occurrence — a transcript that repeats "yeah" five times does
    not get "yeah" five times in its summary.
    """
    sentences: list[str] = []
    seen: set[str] = set()
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip(" \t-•*\"'").strip()
        if not line:
            continue
        start = 0
        for match in _SENTENCE_END.finditer(line):
            end = match.end()
            # The piece keeps its closing quote (if any) but not the
            # trailing whitespace; the guard checks use the bare
            # punctuation position.
            piece_end = end
            while piece_end > start and line[piece_end - 1] in " \t":
                piece_end -= 1
            punct_end = piece_end
            while punct_end > start and line[punct_end - 1] in "\"'":
                punct_end -= 1
            # Guard: abbreviation or decimal before the punctuation.
            before = line[start:punct_end]
            word_match = re.search(r"([A-Za-z]+(?:\.[A-Za-z]+)*)\.$",
                                   before)
            if word_match:
                word = word_match.group(1).lower()
                # Abbreviation ("Mr.", "e.g.", "U.S.") or a single
                # initial ("J. R. R. Tolkien") never ends a sentence.
                if (word in _ABBREVIATIONS
                        or (len(word) == 1 and word.isalpha())):
                    continue
            prev_char = line[punct_end - 1] if punct_end > 0 else ""
            if prev_char == ".":
                # Decimal: digit on both sides of the period.
                after = line[end:end + 1]
                before_char = line[punct_end - 2] if punct_end >= 2 else ""
                if before_char.isdigit() and after.isdigit():
                    continue
            piece = line[start:piece_end].strip(" \t-•*\"'").strip()
            if piece:
                key = piece.lower()
                if key not in seen:
                    seen.add(key)
                    sentences.append(piece)
            start = end
        tail = line[start:].strip(" \t-•*\"'").strip()
        if tail:
            key = tail.lower()
            if key not in seen:
                seen.add(key)
                sentences.append(tail)
    return sentences


def _content_words(sentence: str) -> list[str]:
    """Lowercased words minus stopwords (the ranking vocabulary)."""
    return [w for w in _WORD.findall(sentence.lower())
            if w not in _STOPWORDS]


def _similarity(words_i: list[str], words_j: list[str]) -> float:
    """TextRank sentence similarity (Mihalcea & Tarau 2004)."""
    if not words_i or not words_j:
        return 0.0
    common = len(set(words_i) & set(words_j))
    if common == 0:
        return 0.0
    denom = math.log(len(words_i)) + math.log(len(words_j))
    if denom <= 0:
        return common / float(len(words_i) + len(words_j))
    return common / denom


def extractive_summary(text: str, max_sentences: int = 5) -> dict:
    """Summarise text by picking its most-connected sentences.

    TextRank over the sentence similarity graph (damping 0.85,
    power iteration to 1e-4 or 50 rounds), sparse adjacency so a
    long transcript stays fast. The top ``max_sentences`` are
    returned in ORIGINAL document order, not rank order — a
    summary reads like the meeting, not like a leaderboard.
    Ties break by position (earlier sentence wins). Fewer
    sentences than requested returns them all; empty text
    returns an empty summary, honestly.
    """
    if isinstance(max_sentences, bool) or (
            isinstance(max_sentences, float)
            and not max_sentences.is_integer()):
        wanted = 5
    else:
        try:
            wanted = int(max_sentences)
        except (TypeError, ValueError, OverflowError):
            wanted = 5
    wanted = max(1, min(20, wanted))
    sentences = split_sentences(text)
    total = len(sentences)
    if total == 0:
        return {"summary": "", "sentences": [], "sentence_count": 0,
                "total_sentences": 0, "method": "extractive-textrank"}
    if total <= wanted:
        chosen = list(sentences)
        return {"summary": " ".join(chosen), "sentences": chosen,
                "sentence_count": total, "total_sentences": total,
                "method": "extractive-textrank"}
    word_lists = [_content_words(s) for s in sentences]
    edges: list[list[tuple[int, float]]] = [[] for _ in range(total)]
    out_weight = [0.0] * total
    by_word: dict[str, list[int]] = {}
    for idx, words in enumerate(word_lists):
        for word in set(words):
            by_word.setdefault(word, []).append(idx)
    pairs: set[tuple[int, int]] = set()
    for holders in by_word.values():
        if len(holders) > 400:
            continue
        for a_pos in range(len(holders)):
            for b_pos in range(a_pos + 1, len(holders)):
                pairs.add((holders[a_pos], holders[b_pos]))
    for i, j in pairs:
        w = _similarity(word_lists[i], word_lists[j])
        if w > 0:
            edges[i].append((j, w))
            edges[j].append((i, w))
            out_weight[i] += w
            out_weight[j] += w
    scores = [1.0] * total
    for _ in range(_MAX_ITERATIONS):
        new_scores = []
        max_delta = 0.0
        for i in range(total):
            rank = 1.0 - _DAMPING
            for j, w in edges[i]:
                if out_weight[j] > 0:
                    rank += _DAMPING * (w / out_weight[j]) * scores[j]
            new_scores.append(rank)
            max_delta = max(max_delta, abs(rank - scores[i]))
        scores = new_scores
        if max_delta < _CONVERGENCE:
            break
    ranked = sorted(range(total),
                    key=lambda i: (-scores[i], i))
    chosen_idx = sorted(ranked[:wanted])
    chosen = [sentences[i] for i in chosen_idx]
    return {"summary": " ".join(chosen), "sentences": chosen,
            "sentence_count": len(chosen), "total_sentences": total,
            "method": "extractive-textrank"}


def summarise_text(text: str, max_sentences: int = 5) -> dict:
    """Public wrapper: extractive summary of caller-supplied text.

    Pure computation — no network, no files, no state. Empty or
    whitespace-only text returns an empty summary, honestly.
    """
    if not str(text or "").strip():
        return {"summary": "", "sentences": [], "sentence_count": 0,
                "total_sentences": 0, "method": "extractive-textrank"}
    return extractive_summary(text, max_sentences=max_sentences)


# ---------------------------------------------------------------------------
# Media summaries (Phase 15, item 15.3) — transcript first, summary
# second, quotes pinned.
#
# The pipeline is fixed order, no skipping: identify -> obtain
# transcript -> summarise -> report (D1). Every summary carries its
# transcript (D2): the spoken summary ends with where the transcript
# lives and how long it is, and the saved summary contains the full
# segment list. Extractive first, length-scaled (D3): its sentences
# ARE transcript sentences, so they cannot invent a fact the
# transcript never stated. Gemini polish is allowed only as a
# re-writer, never as a knower (D4): every polish sentence must map
# to >= 1 segment (post-check, enforced by construction — a
# sentence with no mapping is dropped and the drop is reported),
# and quotes are never polished: a quote is verbatim segment text
# with its [mm:ss] timestamp, copied character-for-character.
# Signed-out / local-only ships the extractive summary with the
# reason — the summary degrades gracefully, it never fails outright
# because the cloud was unreachable. No diarisation: quotes carry
# no speaker label, and the report says so.
# ---------------------------------------------------------------------------

# D3 length scaling: transcript minutes -> extractive sentences.
# Longer than 120 min -> 15 sentences + "ask for a section".
_MAX_SENTENCES_BY_MINUTES = ((5, 5), (30, 10), (120, 15))


def max_sentences_for_duration(duration_s):
    """Extractive sentence count for a transcript of this length."""
    if isinstance(duration_s, bool):
        minutes = 0
    else:
        try:
            minutes = float(duration_s or 0) / 60.0
        except (TypeError, ValueError, OverflowError):
            minutes = 0
    if not math.isfinite(minutes) or minutes < 0:
        minutes = 0
    for limit_minutes, count in _MAX_SENTENCES_BY_MINUTES:
        if minutes <= limit_minutes:
            return count
    return 15


def format_mmss(seconds):
    """[mm:ss] for a segment offset (meeting_live._format_ts shape)."""
    if isinstance(seconds, bool):
        return "[--:--]"
    try:
        value = float(seconds or 0)
    except (TypeError, ValueError, OverflowError):
        return "[--:--]"
    if not math.isfinite(value) or value < 0:
        return "[--:--]"
    total = int(value)
    return "[%02d:%02d]" % (total // 60, total % 60)


def _normalise_segments(segments):
    """Segments as [{start, end, text}] with clean types, or [].

    A segment is a dict with a "text" and numeric start/end. A
    bare string becomes a segment with no timestamp (start None —
    the summary then carries no timestamp for it, and says so,
    rather than inventing one).
    """
    if not isinstance(segments, (list, tuple)):
        return []
    out = []
    for seg in segments:
        if isinstance(seg, str):
            text = seg.strip()
            if text:
                out.append({"start": None, "end": None, "text": text})
            continue
        if not isinstance(seg, dict):
            continue
        raw_text = seg.get("text")
        if not isinstance(raw_text, str):
            continue
        text = raw_text.strip()
        if not text:
            continue
        start = _clean_offset(seg.get("start"))
        end = _clean_offset(seg.get("end"))
        if start is not None and end is not None and end < start:
            end = None
        out.append({"start": start, "end": end, "text": text})
    return out


def _clean_offset(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _segment_for_sentence(sentence, segments):
    """The segment a summary sentence came from, or None.

    A sentence is transcript text, so it appears verbatim inside
    its segment; when it spans segments, the best-overlap segment
    wins. Returns (segment, verbatim_bool).
    """
    sentence = str(sentence or "").strip()
    if not sentence:
        return None, False
    for seg in segments:
        if sentence in seg["text"]:
            return seg, True
    sentence_words = set(_content_words(sentence))
    best = None
    best_overlap = 0
    for seg in segments:
        overlap = len(sentence_words & set(_content_words(seg["text"])))
        if overlap > best_overlap:
            best_overlap = overlap
            best = seg
    if best is not None and best_overlap >= 2:
        return best, False
    return None, False


def verify_quotes(quotes, segments):
    """Every quote verbatim transcript text with a timestamp, or it
    is not a quote (D4 / §0f). Returns (ok, bad) where bad is the
    list of quotes that fail — a planted misquote is caught here.
    A quote is {"text": str, "timestamp": "[mm:ss]" or ""}."""
    segments = _normalise_segments(segments)
    bad = []
    for quote in (quotes or []):
        if not isinstance(quote, dict):
            bad.append(quote)
            continue
        text = str(quote.get("text") or "").strip()
        timestamp = str(quote.get("timestamp") or "").strip()
        pinned = bool(text) and any(
            text in seg["text"] and seg["start"] is not None
            and format_mmss(seg["start"]) == timestamp
            for seg in segments)
        if not pinned:
            bad.append(quote)
    return (not bad), bad


def _action_items_with_timestamps(transcript_text, segments):
    """Action items, only when a segment actually states one (D6).

    Reuses daily_meeting's extractor (the same one the meeting
    notes use, so the live list and the final notes agree), then
    keeps only items that appear verbatim in a segment and pins
    that segment's timestamp to each. No inferred action items.
    """
    joined_parts = []
    offsets = []
    position = 0
    for seg in segments:
        offsets.append(position)
        joined_parts.append(seg["text"])
        position += len(seg["text"]) + 1
    joined = " ".join(joined_parts)
    try:
        from .daily_meeting import _extract_action_items
        items = _extract_action_items(
            "\n".join(split_sentences(joined)))
    except Exception:
        items = []
    out = []
    for item in items:
        lowered = str(item).lower().rstrip("…").strip()
        found_at = joined.lower().find(lowered)
        if found_at < 0:
            continue
        owner = None
        for seg, offset in zip(segments, offsets):
            if offset <= found_at:
                owner = seg
        out.append({"text": str(item),
                    "timestamp": format_mmss(owner["start"])
                    if owner is not None
                    and owner["start"] is not None else ""})
    return out


def _numbers_in(text):
    found = set()
    for raw in re.findall(r"\d[\d,]*(?:\.\d+)?", str(text or "")):
        cleaned = raw.replace(",", "").rstrip(".")
        try:
            value = float(cleaned)
        except ValueError:
            continue
        found.add(str(int(value)) if value == int(value)
                  else str(value))
    return found


_POLISH_GUARD_TERMS = frozenset("""
monday tuesday wednesday thursday friday saturday sunday
january february march april june july august september
october november december tomorrow yesterday tonight
decided agreed approved confirmed promised committed cancelled
canceled resigned hired fired postponed rejected accepted
two three four five six seven eight nine ten eleven twelve
thirteen fourteen fifteen sixteen seventeen eighteen nineteen
twenty thirty forty fifty sixty seventy eighty ninety hundred
thousand million billion dozen third fourth fifth sixth seventh
eighth ninth tenth eleventh twelfth thirteenth fourteenth
fifteenth sixteenth seventeenth eighteenth nineteenth twentieth
""".split())

_NEGATION_WORDS = frozenset({
    "not", "no", "never", "none", "nobody", "nothing", "neither",
    "nor", "cannot",
})


def polish_post_check(polished_text, segments):
    """The D4 post-check: every polish sentence must map to >= 1
    segment, and quotes are never polished.

    Returns {"kept": [sentences], "dropped": [{"sentence", "reason"}]}.
    A sentence is kept when (a) every quoted span inside it is
    verbatim transcript text, and (b) it shares >= 2 content words
    with at least one segment (or it IS a verbatim segment
    sentence). Anything else is dropped and the drop is reported —
    the polish is a re-writer, never a knower.
    """
    segments = _normalise_segments(segments)
    kept, dropped = [], []
    source_text = " ".join(seg["text"] for seg in segments)
    source_numbers = _numbers_in(source_text)
    source_words = set(re.findall(r"[a-z]+", source_text.lower()))
    for sentence in split_sentences(polished_text or ""):
        sentence = sentence.strip()
        if not sentence:
            continue
        quoted = re.findall(r'"([^"]+)"', sentence)
        quoted += re.findall(r"'([^']{3,})'", sentence)
        bad_quote = None
        for span in quoted:
            if span.strip() and not any(
                    span.strip() in seg["text"] for seg in segments):
                bad_quote = span
                break
        if bad_quote is not None:
            dropped.append({"sentence": sentence,
                            "reason": "quote is not verbatim transcript "
                                      "text: %r" % bad_quote})
            continue
        invented_numbers = _numbers_in(sentence) - source_numbers
        if invented_numbers:
            dropped.append({
                "sentence": sentence,
                "reason": "number(s) not in the transcript: "
                          + ", ".join(sorted(invented_numbers))
                          + " - dropped, not shipped"})
            continue
        starters = {"the", "this", "that", "overall", "in",
                    "on", "for", "and", "but", "then", "after",
                    "before", "during", "meanwhile", "finally",
                    "someone", "everyone", "anyone", "nobody"}
        name_words = [w for w in
                      re.findall(r"[A-Z][a-z]{2,}", sentence)
                      if w.lower() not in starters]
        invented_names = [w for w in name_words
                          if w.lower() not in source_words]
        if invented_names:
            dropped.append({
                "sentence": sentence,
                "reason": "name(s) not in the transcript: "
                          + ", ".join(sorted(set(invented_names)))
                          + " - dropped, not shipped"})
            continue
        sentence_words = set(re.findall(r"[a-z]+", sentence.lower()))
        invented_terms = sorted(
            (sentence_words & _POLISH_GUARD_TERMS) - source_words)
        if invented_terms:
            dropped.append({
                "sentence": sentence,
                "reason": "date/decision/number word(s) not in the "
                          "transcript: " + ", ".join(invented_terms)
                          + " - dropped, not shipped"})
            continue
        seg, verbatim = _segment_for_sentence(sentence, segments)
        if verbatim:
            kept.append(sentence)
            continue
        words_now = set(_content_words(sentence))
        supporting = [s for s in segments
                      if len(words_now
                             & set(_content_words(s["text"]))) >= 2]
        if supporting:
            sentence_negated = bool(
                sentence_words & _NEGATION_WORDS
                or "n't" in sentence.lower())
            support_negated = [
                bool(set(re.findall(r"[a-z]+", s["text"].lower()))
                     & _NEGATION_WORDS or "n't" in s["text"].lower())
                for s in supporting]
            if sentence_negated and not any(support_negated):
                dropped.append({
                    "sentence": sentence,
                    "reason": "negation not in the supporting "
                              "transcript segment(s) - dropped, "
                              "not shipped"})
                continue
            if not sentence_negated and all(support_negated):
                dropped.append({
                    "sentence": sentence,
                    "reason": "supporting transcript segment(s) are "
                              "negated but this sentence is not - "
                              "dropped, not shipped"})
                continue
        words = set(_content_words(sentence))
        mapped = any(len(words & set(_content_words(seg["text"]))) >= 2
                     for seg in segments)
        if mapped:
            kept.append(sentence)
        else:
            dropped.append({"sentence": sentence,
                            "reason": "no transcript segment supports this "
                                      "sentence — dropped, not shipped"})
    return {"kept": kept, "dropped": dropped}


def summarise_segments(segments, *, source, title="", duration_s=None,
                       engine="", model=""):
    """The §3c D6 summary of one transcript, extractive-first.

    ``segments`` is [{start, end, text}]; ``source`` is
    {"kind": "recording" | "youtube", "location": str,
    "caption_kind": "manual" | "auto" | ""} (the transcript's home).
    Returns {"ok": True, "summary": {...}} or {"ok": False,
    "reason": ...} when there is no transcript to summarise — a
    missing transcript stops the pipeline, it is never papered
    over with a summary of a title or description.
    """
    segments = _normalise_segments(segments)
    if not segments:
        return {"ok": False,
                "reason": "no transcript to summarise — the transcript "
                          "could not be obtained, so no summary was made"}
    transcript_text = "\n".join(seg["text"] for seg in segments)
    words = len(transcript_text.split())
    if words == 0:
        return {"ok": False,
                "reason": "the transcript holds no words to summarise"}
    duration_s = _clean_offset(duration_s)
    if duration_s is None:
        ends = [seg["end"] for seg in segments
                if seg["end"] is not None]
        duration_s = max(ends) if ends else None
    max_sentences = max_sentences_for_duration(duration_s)
    extractive = extractive_summary(transcript_text,
                                    max_sentences=max_sentences)
    main_points = []
    for sentence in extractive["sentences"]:
        seg, _verbatim = _segment_for_sentence(sentence, segments)
        main_points.append({
            "text": sentence,
            "timestamp": format_mmss(seg["start"])
            if seg is not None and seg["start"] is not None else "",
            "segment_start": seg["start"] if seg is not None else None})
    quotes = []
    for point in main_points[:3]:
        quotes.append({"text": point["text"],
                       "timestamp": point["timestamp"]})
    ok_quotes, bad_quotes = verify_quotes(quotes, segments)
    if not ok_quotes:
        # By construction quotes are verbatim — a failure here is a
        # bug, and the honest response is to drop the bad quotes,
        # not ship them.
        bad_texts = {str(q.get("text") or "") for q in bad_quotes}
        quotes = [q for q in quotes if q["text"] not in bad_texts]
    gaps = []
    if extractive["sentence_count"] < extractive["total_sentences"]:
        gaps.append(
            "summary picks %d of %d transcript sentences - the rest "
            "are in the transcript, not summarised"
            % (extractive["sentence_count"],
               extractive["total_sentences"]))
    if words < 25:
        gaps.append("very short transcript (%d words) - the summary "
                    "is close to the whole of it" % words)
    if main_points and not quotes:
        gaps.append("no timestamps on the transcript, so no quotes "
                    "are pinned to a time")
    silent = sum(1 for seg in segments if not seg["text"].strip())
    if silent:
        gaps.append("%d segment(s) held no speech" % silent)
    if duration_s is not None and float(duration_s) > 120 * 60:
        gaps.append("long recording — ask for a section to go deeper "
                    "than these %d sentences" % len(main_points))
    if str((source or {}).get("kind") or "") == "youtube" and words < 50:
        gaps.append("most of this video is visual — the words alone "
                    "don't carry it")
    if (source or {}).get("caption_kind") == "auto":
        gaps.append("captions are auto-generated — their errors are the "
                    "video's, quoted as heard")
    clean_title = " ".join(str(title or "").split())[:120]
    summary = {
        "coverage": {
            "sentences_picked": extractive["sentence_count"],
            "sentences_total": extractive["total_sentences"],
            "words": words,
        },
        "what_it_was": "%s (%s, %d segment(s), %d words)" % (
            clean_title or "transcript",
            format_mmss(duration_s).strip("[]") if duration_s else "?",
            len(segments), words),
        "main_points": main_points,
        "quotes": quotes,
        "decisions_action_items": _action_items_with_timestamps(
            transcript_text, segments),
        "gaps": gaps,
        "source": {
            "kind": str((source or {}).get("kind") or ""),
            "location": str((source or {}).get("location") or ""),
            "caption_kind": str((source or {}).get("caption_kind") or ""),
            "engine": str(engine or ""),
            "model": str(model or ""),
            "segments": len(segments),
            "words": words,
            "diarisation": "none — quotes carry no speaker label",
        },
    }
    return {"ok": True, "summary": summary}


def summarise_media(segments, *, source, title="", duration_s=None,
                    engine="", model="", polish_fn=None):
    """The full §3c D1 pipeline for one transcript: extractive
    first, Gemini polish only on top of it (D4).

    ``polish_fn`` is a callable taking the prompt text and
    returning polished prose (the signed-in Gemini path), or None
    for local-only. With no polish_fn the extractive summary ships
    with the reason — the summary degrades gracefully, it never
    fails outright because the cloud was unreachable. Returns
    {"ok": True, "summary": {...}, "polish": {...} | None} or
    {"ok": False, "reason": ...}.
    """
    result = summarise_segments(segments, source=source, title=title,
                                duration_s=duration_s, engine=engine,
                                model=model)
    if not result.get("ok"):
        return result
    summary = result["summary"]
    if polish_fn is None:
        return {"ok": True, "summary": summary,
                "polish": {"available": False,
                           "reason": "no cloud summariser — extractive "
                                     "summary only (local-only mode or "
                                     "signed out)",
                           "text": "", "dropped": []}}
    prompt_lines = [
        "Rewrite the following transcript sentences as readable prose. "
        "Do not add facts that are not in the transcript. Keep every "
        "quotation verbatim, inside double quotes.",
        "Transcript sentences:"] + [
        "- %s" % point["text"] for point in summary["main_points"]]
    try:
        polished = polish_fn("\n".join(prompt_lines))
    except Exception as exc:  # noqa: BLE001 — a dead polish is no polish
        return {"ok": True, "summary": summary,
                "polish": {"available": False,
                           "reason": "polish failed: %s" % exc,
                           "text": "", "dropped": []}}
    checked = polish_post_check(str(polished or ""), segments)
    return {"ok": True, "summary": summary,
            "polish": {"available": True, "reason": "",
                       "text": " ".join(checked["kept"]),
                       "dropped": checked["dropped"]}}


def media_summary_speech(result):
    """The spoken summary, generated FROM the summary dict (D2)."""
    result = result or {}
    summary = result.get("summary") or {}
    if not result.get("ok"):
        return "I couldn't summarise that: %s." % (
            result.get("reason") or "no reason given")
    lines = [str(summary.get("what_it_was") or "Here's the summary.")]
    for point in (summary.get("main_points") or []):
        stamp = str(point.get("timestamp") or "")
        lines.append("%s %s" % (stamp, point.get("text")))
    for quote in (summary.get("quotes") or [])[:1]:
        lines.append("For example, at %s: \"%s\"" % (
            quote.get("timestamp") or "?", quote.get("text")))
    items = summary.get("decisions_action_items") or []
    for item in items[:10]:
        lines.append("Action item: %s" % item.get("text"))
    if len(items) > 10:
        lines.append("And %d more action item(s) in the notes."
                     % (len(items) - 10))
    for gap in (summary.get("gaps") or []):
        lines.append("Note: %s." % gap)
    polish = result.get("polish") or {}
    if polish.get("available") and polish.get("text"):
        lines.append("In short: %s" % polish["text"])
    if polish.get("dropped"):
        lines.append(
            "(%d polished sentence(s) were dropped because the "
            "transcript does not support them.)"
            % len(polish["dropped"]))
    elif polish.get("reason"):
        lines.append("(%s.)" % polish["reason"])
    source = (summary.get("source") or {})
    lines.append("From: %s." % (source.get("location") or "the transcript"))
    return " ".join(lines)


@_funnel_only_fn
def _tool_summarise_text(text: str = "", max_sentences: int = 5) -> str:
    """Funnel handler: summarise the caller's text, in plain words."""
    if not str(text or "").strip():
        return ("There is nothing to summarise — give the text to "
                "summarise.")
    result = summarise_text(text, max_sentences=max_sentences)
    return (f"Summary ({result['sentence_count']} of "
            f"{result['total_sentences']} sentences):\n"
            f"{result['summary']}")


def register_all(registry) -> None:
    """Register the summarise_text tool (R8-3, sumy port)."""
    registry.register(
        name="summarise_text",
        description="Summarise a piece of text by picking the sentences that carry it (extractive summarisation, VYUK's own TextRank port — no model, no network, nothing leaves the machine). Give the text and how many sentences you want (default 5); the summary keeps the chosen sentences in their original order. Use when the user asks for the gist of a transcript, a long message, or pasted text.",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "The text to summarise"},
                "max_sentences": {"type": "integer",
                                  "description": "How many sentences "
                                  "the summary may hold (1-20, "
                                  "default 5)"},
            },
            "required": ["text"],
        },
        handler=_tool_summarise_text,
    )
