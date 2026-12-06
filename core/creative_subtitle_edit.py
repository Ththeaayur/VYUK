"""CR-2 edit bay, native half (Creative track, wave 29).

Native SRT/VTT parsing + retime / restyle / sync helpers (the pysubs2
job, done natively — subtitle formats are plain text; pysubs2 itself
is NOT depended on) and a native timeline spine (clips, cuts,
transitions as a JSON model) that EXPORTS OTIO JSON — the neutral
spine that bypasses Resolve's Studio scripting gate via file import
(file import only, no scripting bridge).

QUEUED behind the shared FFmpeg binary-provenance audit (LGPL vs GPL
build, codec patents — owed): silence-cutting (Auto-Editor), MoviePy
glue, burn-in. No ffmpeg binary ships, no ffmpeg-dependent code here.
MLT is a pattern note only (per-module GPL audit owed). Manim is a
pattern note only (generated Manim code is an arbitrary-code surface
-> INV-2 confirm gate, no Manim dep).

Phase 20 (2026-12-06) audit outcome — see
~/workspace/VYUK-code-gaps/phase20-audit.md: the audit CLEARED the
no-FFmpeg path and ruled DRIVE-ONLY throughout (BUNDLE nothing: no
lawyer confirmation, gyan.dev is GPLv3 throughout, imageio-ffmpeg's
binary is GPLv3). Silence-cutting is built here as transcript-gap
cutting (silence_cut_list) — no binary, no Auto-Editor (dropped,
R20-7). Burn-in stays editor-driven (Resolve Text+/caption track);
MoviePy is NOT adopted. The probe path is OpenCV (probe_video /
grab_video_frame) through the wheel's bundled LGPL 2.1 FFmpeg —
never an ffmpeg.exe invocation.

Stdlib only, except probe_video / grab_video_frame, which lazy-import
OpenCV (already a tree dependency) inside the function — no
import-time cost, honest refusal when it is absent.
"""

import json
import re
from pathlib import Path

_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def _parse_time(text):
    """Parse 'HH:MM:SS,mmm' (SRT) or 'HH:MM:SS.mmm' (VTT) -> seconds."""
    text = text.strip().replace(",", ".")
    parts = text.split(":")
    if len(parts) != 3:
        raise ValueError("bad timestamp: %r" % text)
    hours = int(parts[0])
    minutes = int(parts[1])
    sec_parts = parts[2].split(".")
    seconds = int(sec_parts[0])
    millis = int((sec_parts[1] + "000")[:3]) if len(sec_parts) > 1 else 0
    return hours * 3600 + minutes * 60 + seconds + millis / 1000.0


def _format_time(seconds, vtt=False):
    """Seconds -> 'HH:MM:SS,mmm' (SRT) or 'HH:MM:SS.mmm' (VTT)."""
    if seconds < 0:
        seconds = 0.0
    total_ms = int(round(seconds * 1000))
    hours, rem = divmod(total_ms, 3600000)
    minutes, rem = divmod(rem, 60000)
    secs, millis = divmod(rem, 1000)
    sep = "." if vtt else ","
    return "%02d:%02d:%02d%s%03d" % (hours, minutes, secs, sep, millis)


def parse_subtitles(text):
    """Parse SRT or VTT text into a list of cue dicts.

    Cue: {"index": int, "start": float seconds, "end": float seconds,
    "text": str}. VTT cue ids and NOTE/STYLE blocks are skipped; the
    WEBVTT header is skipped. Raises ValueError on malformed blocks.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[0].strip().startswith("WEBVTT"):
        lines = lines[1:]
    blocks = []
    current = []
    for line in lines:
        if line.strip() == "":
            if current:
                blocks.append(current)
                current = []
        else:
            current.append(line)
    if current:
        blocks.append(current)
    cues = []
    for block in blocks:
        # Drop VTT NOTE/STYLE/REGION blocks.
        if block[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        time_idx = None
        for i, line in enumerate(block):
            if "-->" in line:
                time_idx = i
                break
        if time_idx is None:
            raise ValueError("subtitle block without a time line: %r"
                             % (block,))
        start_s, end_s = [t.strip() for t in
                          block[time_idx].split("-->")]
        text_lines = block[time_idx + 1:]
        cues.append({
            "index": len(cues) + 1,
            "start": _parse_time(start_s),
            "end": _parse_time(end_s),
            "text": "\n".join(text_lines),
        })
    return cues


def retime(cues, shift=0.0, scale=1.0):
    """Shift (seconds) and/or scale cue times. Times clamp at zero."""
    out = []
    for cue in cues:
        start = max(0.0, cue["start"] * scale + shift)
        end = max(start, cue["end"] * scale + shift)
        new = dict(cue)
        new["start"] = start
        new["end"] = end
        out.append(new)
    return out


def sync_to(cues, target_first_start):
    """Shift all cues so the first cue starts at ``target_first_start``."""
    if not cues:
        return []
    return retime(cues, shift=target_first_start - cues[0]["start"])


def restyle(cues, strip_tags=True, max_line_len=None):
    """Restyle cue text: strip markup tags and/or rewrap lines.

    ``max_line_len`` rewraps each cue's text to lines no longer than
    the limit (word wrap; overlong single words stay whole).
    """
    out = []
    for cue in cues:
        text = cue["text"]
        if strip_tags:
            text = _TAG_RE.sub("", text)
        if max_line_len:
            wrapped = []
            for line in text.split("\n"):
                words = line.split()
                cur = ""
                for word in words:
                    if cur and len(cur) + 1 + len(word) > max_line_len:
                        wrapped.append(cur)
                        cur = word
                    else:
                        cur = (cur + " " + word) if cur else word
                if cur:
                    wrapped.append(cur)
            text = "\n".join(wrapped)
        new = dict(cue)
        new["text"] = text
        out.append(new)
    return out


def format_srt(cues):
    """Serialise cues back to SRT text."""
    parts = []
    for cue in cues:
        parts.append("%d\n%s --> %s\n%s"
                     % (cue["index"], _format_time(cue["start"]),
                        _format_time(cue["end"]), cue["text"]))
    return "\n\n".join(parts) + ("\n" if parts else "")


def format_vtt(cues):
    """Serialise cues to WebVTT text (Phase 20 §2d: the SRT sidecar's
    sibling — YouTube accepts both)."""
    if not cues:
        return "WEBVTT\n"
    parts = ["WEBVTT"]
    for cue in cues:
        parts.append("%s --> %s\n%s"
                     % (_format_time(cue["start"], vtt=True),
                        _format_time(cue["end"], vtt=True), cue["text"]))
    return "\n\n".join(parts) + "\n"


# ------------------------------------------------------------ timeline
def make_timeline(name, fps=30):
    """Create an empty timeline spine: {"name", "fps", "tracks": []}."""
    return {"name": name, "fps": fps, "tracks": []}


def add_track(timeline, name):
    """Append a track to the spine. Returns the track dict."""
    track = {"name": name, "clips": []}
    timeline["tracks"].append(track)
    return track


def add_clip(track, clip_id, source, start, duration, transition=None):
    """Append a clip. ``start``/``duration`` are seconds on the timeline.

    ``transition`` is a dict like {"type": "dissolve", "duration": 0.5}
    or None (a hard cut). No media is touched here — the spine is a
    model; rendering is the queue's job (cr_render_v576).
    """
    clip = {"id": clip_id, "source": source, "start": start,
            "duration": duration, "transition": transition}
    track["clips"].append(clip)
    return clip


def _rational(seconds, fps):
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": fps,
            "value": int(round(seconds * fps))}


def export_otio_json(timeline):
    """Export the spine as OTIO JSON (Timeline.1).

    OTIO JSON is the neutral spine: DaVinci Resolve imports it as a
    file (no scripting bridge, no Studio-EULA claim). Clips carry a
    source_range; transitions are recorded as neighbour metadata on
    the following clip because OTIO Transition objects need resolved
    in/out frames this spine does not invent.
    """
    fps = timeline.get("fps", 30)
    tracks = []
    for track in timeline["tracks"]:
        children = []
        for clip in track["clips"]:
            child = {
                "OTIO_SCHEMA": "Clip.1",
                "name": clip["id"],
                "source_range": {
                    "OTIO_SCHEMA": "TimeRange.1",
                    "start_time": _rational(clip["start"], fps),
                    "duration_time": _rational(clip["duration"], fps),
                },
                "metadata": {"source": clip["source"]},
            }
            if clip.get("transition"):
                child["metadata"]["transition"] = clip["transition"]
            children.append(child)
        tracks.append({"OTIO_SCHEMA": "Track.1", "name": track["name"],
                       "children": children})
    return json.dumps({"OTIO_SCHEMA": "Timeline.1",
                       "name": timeline["name"], "tracks": tracks},
                      indent=2)


# ------------------------------------------------- Phase 20: video edits
def _segment_spans(segments):
    """Validate transcript segments -> sorted [(start, end)] or an error.

    A segment is a dict with numeric ``start``/``end`` (seconds) and
    optional ``text``. Overlapping/adjacent spans are merged so the
    gap arithmetic below never sees a negative gap. Returns
    (spans, None) or (None, error string). Never raises.
    """
    if not isinstance(segments, (list, tuple)):
        return None, "Transcript segments must be a list."
    spans = []
    for i, seg in enumerate(segments):
        if not isinstance(seg, dict):
            return None, "Segment %d is not an object." % i
        try:
            start = float(seg["start"])
            end = float(seg["end"])
        except (KeyError, TypeError, ValueError):
            return None, ("Segment %d needs numeric start/end times."
                          % i)
        if start < 0 or end < 0 or end < start:
            return None, ("Segment %d has an impossible time range "
                          "(start=%s, end=%s)." % (i, seg["start"],
                                                   seg["end"]))
        spans.append((start, end))
    if not spans:
        return None, "No transcript segments were supplied."
    spans.sort()
    merged = [list(spans[0])]
    for start, end in spans[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged], None


def silence_cut_list(segments, threshold_s=2.0, pad_s=0.25,
                     clip_duration=None):
    """Silence-cutting WITHOUT FFmpeg (Phase 20 §2c): the transcript
    already contains the silence.

    The gaps between transcript segments are dead air (pauses between
    takes) to within the segment-boundary error. Any gap >=
    ``threshold_s`` becomes a cut boundary; the keep-ranges are the
    complement, each padded by ``pad_s`` into the neighbouring removed
    gap so a cut at a word-level boundary does not clip a breath or a
    trailing word. Leading/trailing silence counts as a gap too (the
    clip starts/ends with dead air). Overlapping keep-ranges after
    padding are merged back together.

    ``clip_duration`` (seconds) bounds the timeline when known; when
    it is None the timeline ends at the last segment's end. Returns a
    dict: {ok, keep_ranges: [{start, end}], removed_gaps:
    [{start, end, duration}], kept_s, removed_s, original_s, notes}.
    On bad input {ok: False, reason}. Never raises.

    Honest limit (plan §2c): segment boundaries are word-level, not
    sample-level. The padding is the mitigation; if the field check
    shows the boundaries are too coarse, the honest answer is to
    drive the editor's waveform view, not a fancier heuristic.
    """
    try:
        threshold = float(threshold_s)
        pad = float(pad_s)
    except (TypeError, ValueError):
        return {"ok": False,
                "reason": "threshold_s and pad_s must be numbers."}
    if threshold <= 0:
        return {"ok": False, "reason": "threshold_s must be > 0."}
    if pad < 0:
        return {"ok": False, "reason": "pad_s must be >= 0."}
    if clip_duration is not None:
        try:
            clip_duration = float(clip_duration)
        except (TypeError, ValueError):
            return {"ok": False,
                    "reason": "clip_duration must be a number."}
        if clip_duration <= 0:
            return {"ok": False,
                    "reason": "clip_duration must be > 0."}
    spans, err = _segment_spans(segments)
    if err:
        return {"ok": False, "reason": err}
    end_of_timeline = (clip_duration if clip_duration is not None
                       else spans[-1][1])
    if spans[-1][1] > end_of_timeline + 1e-9:
        return {"ok": False,
                "reason": ("The last transcript segment ends at %.2fs, "
                           "past the clip duration %.2fs."
                           % (spans[-1][1], end_of_timeline))}
    # Gaps: leading, between, trailing — each is (start, end).
    gaps = []
    cursor = 0.0
    for start, end in spans:
        if start > cursor:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    if end_of_timeline > cursor:
        gaps.append((cursor, end_of_timeline))
    removed = [(s, e) for s, e in gaps if e - s >= threshold]
    removed_set = set(removed)
    # Keep-ranges are the complement of the removed gaps.
    keeps = []
    cursor = 0.0
    for s, e in sorted(removed):
        if s > cursor:
            keeps.append([cursor, s])
        cursor = max(cursor, e)
    if end_of_timeline > cursor:
        keeps.append([cursor, end_of_timeline])
    # Pad each keep-range into the neighbouring removed gap, then
    # merge any overlap the padding created (a pad >= half a removed
    # gap would otherwise double-count the gap).
    padded = []
    for s, e in keeps:
        padded.append([max(0.0, s - pad),
                       min(end_of_timeline, e + pad)])
    padded.sort()
    merged = []
    for s, e in padded:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    # Drop ranges the padding/clamping emptied (a keep-range of zero
    # width cannot be a clip).
    keep_ranges = [{"start": round(s, 3), "end": round(e, 3)}
                   for s, e in merged if e - s > 1e-9]
    removed_gaps = [{"start": round(s, 3), "end": round(e, 3),
                     "duration": round(e - s, 3)} for s, e in removed]
    kept_s = round(sum(r["end"] - r["start"] for r in keep_ranges), 3)
    removed_s = round(sum(g["duration"] for g in removed_gaps), 3)
    notes = []
    if removed_gaps:
        notes.append("%d gap(s) >= %.1fs removed (%.1fs cut, %.1fs kept "
                     "of %.1fs; each keep-range padded %.2fs each side)."
                     % (len(removed_gaps), threshold, removed_s, kept_s,
                        end_of_timeline, pad))
    else:
        notes.append("No gap reached the %.1fs threshold — nothing cut."
                     % threshold)
    return {"ok": True, "keep_ranges": keep_ranges,
            "removed_gaps": removed_gaps, "kept_s": kept_s,
            "removed_s": removed_s,
            "original_s": round(end_of_timeline, 3),
            "notes": notes}


def cut_ranges_to_otio(name, ranges, fps=30):
    """Build an OTIO timeline from explicit keep-ranges (Phase 20 §2b
    step 3): [{source, start, end}] -> OTIO JSON.

    ``start``/``end`` are seconds WITHIN the source clip; the
    timeline position is the track order (cumulative). A clip's
    source_range start_time is therefore the keep-range start in its
    source — the export_otio_json shape already does exactly this;
    this function only validates the ranges and assembles the spine.
    Returns {ok, otio_json, clip_count, total_s, name} or
    {ok: False, reason}. Never raises.
    """
    if not name or not str(name).strip():
        return {"ok": False, "reason": "A timeline needs a name."}
    if not isinstance(ranges, (list, tuple)) or not ranges:
        return {"ok": False,
                "reason": "No keep-ranges were supplied."}
    try:
        fps = float(fps)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "fps must be a number."}
    if fps <= 0:
        return {"ok": False, "reason": "fps must be > 0."}
    timeline = make_timeline(str(name), fps=fps)
    track = add_track(timeline, "V1")
    total = 0.0
    for i, r in enumerate(ranges):
        if not isinstance(r, dict):
            return {"ok": False, "reason": "Range %d is not an object." % i}
        source = r.get("source")
        if not source or not str(source).strip():
            return {"ok": False,
                    "reason": "Range %d names no source clip." % i}
        try:
            start = float(r["start"])
            end = float(r["end"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False,
                    "reason": ("Range %d needs numeric start/end times."
                               % i)}
        if start < 0 or end <= start:
            return {"ok": False,
                    "reason": ("Range %d has an impossible time range "
                               "(start=%s, end=%s)."
                               % (i, r.get("start"), r.get("end")))}
        add_clip(track, "clip-%d" % (i + 1), str(source), start,
                 end - start)
        total += end - start
    return {"ok": True, "otio_json": export_otio_json(timeline),
            "clip_count": len(ranges), "total_s": round(total, 3),
            "name": str(name)}


def _segments_to_cues(segments):
    """Transcript segments -> cue dicts (shared by SRT/VTT).

    Returns (cues, skipped) or (None, error string). Segments with
    empty text are skipped and counted. Never raises.
    """
    spans, err = _segment_spans(segments)
    if err:
        return None, err
    cues = []
    skipped = 0
    for i, seg in enumerate(segments):
        text = str(seg.get("text") or "").strip()
        if not text:
            skipped += 1
            continue
        try:
            start = float(seg["start"])
            end = float(seg["end"])
        except (KeyError, TypeError, ValueError):
            return None, ("Segment %d needs numeric start/end." % i)
        cues.append({"index": len(cues) + 1, "start": start,
                     "end": end, "text": text})
    return cues, skipped


def segments_to_srt(segments):
    """Transcript segments -> SRT text (Phase 20 §2d, generate leg).

    The transcript segments already ARE the captions (same
    start/end/text); this only validates them into cues and formats
    them. Segments with empty text are skipped and counted. Returns
    {ok, srt, cue_count, skipped} or {ok: False, reason}. The SRT
    sidecar is the honest default for captions — no burn-in needed
    for the caption to be usable. Never raises.
    """
    cues, second = _segments_to_cues(segments)
    if cues is None:
        return {"ok": False, "reason": second}
    return {"ok": True, "srt": format_srt(cues),
            "cue_count": len(cues), "skipped": second}


def segments_to_vtt(segments):
    """Transcript segments -> WebVTT text (same shape as
    segments_to_srt; YouTube accepts both sidecars). Returns
    {ok, vtt, cue_count, skipped} or {ok: False, reason}."""
    cues, second = _segments_to_cues(segments)
    if cues is None:
        return {"ok": False, "reason": second}
    return {"ok": True, "vtt": format_vtt(cues),
            "cue_count": len(cues), "skipped": second}


def save_job_json(job_dir, name, data):
    """Write a video-job record (profile, cut list) as JSON.

    The job folder is VYUK's own record, not a user file: re-running
    the chain updates the same file (atomic temp + replace), it is
    not a never-overwrite user photo. Returns {ok, path} or
    {ok: False, reason}. Never raises.
    """
    import os
    import tempfile

    if not job_dir or not str(job_dir).strip():
        return {"ok": False, "reason": "A job folder is required."}
    if not name or not str(name).strip():
        return {"ok": False, "reason": "A record name is required."}
    safe = "".join(c if (c.isalnum() or c in ("-", "_", ".")) else "_"
                   for c in str(name).strip())
    if not safe or safe in (".", ".."):
        return {"ok": False, "reason": "That record name is not usable."}
    folder = Path(job_dir).expanduser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False,
                "reason": "Could not create the job folder: %s" % e}
    dest = folder / (safe + ".json")
    try:
        text = json.dumps(data, indent=2, default=str)
    except (TypeError, ValueError) as e:
        return {"ok": False, "reason": "Record is not JSON data: %s" % e}
    try:
        fd, tmp = tempfile.mkstemp(prefix=dest.name + ".",
                                   dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, dest)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        return {"ok": False, "reason": "Could not write %s: %s" % (dest, e)}
    return {"ok": True, "path": str(dest)}


# ---------------------------------------------------------------------------
# Phase 20: video probe (OpenCV, no ffmpeg.exe)
# ---------------------------------------------------------------------------
def _load_cv2_video():
    """Return (cv2, None) or (None, error string) — OpenCV is the
    probe engine (its wheel bundles an LGPL 2.1 FFmpeg, A-2)."""
    try:
        import cv2

        return cv2, None
    except ImportError:
        return None, ("Video probing needs the optional OpenCV package "
                      "(opencv-python-headless), which isn't installed "
                      "on this machine — so I can't read this clip's "
                      "duration. Open it in your player to see it.")


def probe_video(path):
    """Probe a clip's duration / fps / resolution via OpenCV
    (Phase 20 §1g probe row, A-7 proven headless).

    Reads the values through cv2.VideoCapture — the wheel's bundled
    FFmpeg does the demuxing; VYUK never invokes an ffmpeg/ffprobe
    executable. Returns {ok, path, duration_s, fps, width, height,
    frame_count, probe_s, note} or {ok: False, reason}. ``note``
    carries the honest caveat: frame_count/fps are container metadata
    and can be approximate on variable-frame-rate or corrupt files.
    Never raises.
    """
    import time
    from pathlib import Path as _Path

    t0 = time.monotonic()
    if not path or not str(path).strip():
        return {"ok": False, "reason": "A video file path is required."}
    target = _Path(str(path)).expanduser()
    if not target.exists():
        return {"ok": False, "reason": "File not found: %s" % target}
    if not target.is_file():
        return {"ok": False,
                "reason": "That's a folder, not a file: %s" % target}
    cv2, err = _load_cv2_video()
    if err:
        return {"ok": False, "reason": err}
    cap = cv2.VideoCapture(str(target))
    try:
        if not cap.isOpened():
            return {"ok": False,
                    "reason": ("Could not open '%s' as a video — the "
                               "file may be corrupt or in a format the "
                               "probe can't read." % target.name)}
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        fps = cap.get(cv2.CAP_PROP_FPS)
        width = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
        height = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
    finally:
        cap.release()
    if not fps or fps <= 0 or not frames or frames <= 0:
        return {"ok": False,
                "reason": ("Could not read a duration for '%s' — the "
                           "container reports no usable frame count or "
                           "frame rate. Read the duration off the "
                           "player instead." % target.name)}
    return {"ok": True, "path": str(target),
            "duration_s": round(frames / fps, 3),
            "fps": round(float(fps), 3),
            "width": int(width), "height": int(height),
            "frame_count": int(frames),
            "probe_s": round(time.monotonic() - t0, 3),
            "note": ("Duration is frame count / frame rate from the "
                     "container — approximate on variable-frame-rate "
                     "or damaged files.")}


def grab_video_frame(path, at_s, output):
    """Grab one still frame at ``at_s`` seconds as a JPEG thumbnail
    (Phase 20 §1g thumbnail row, A-7 proven headless).

    OpenCV only — no ffmpeg.exe. ``output`` is a VYUK job file (the
    thumbnail for the YouTube upload card, §4), so it is written to
    the exact path given; re-grabbing the same timestamp updates the
    same file. Returns {ok, path, at_s, width, height} or
    {ok: False, reason}. Never raises.
    """
    import time
    from pathlib import Path as _Path

    t0 = time.monotonic()
    if not path or not str(path).strip():
        return {"ok": False, "reason": "A video file path is required."}
    if not output or not str(output).strip():
        return {"ok": False, "reason": "An output path is required."}
    try:
        at = float(at_s)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "at_s must be a number."}
    if at < 0:
        return {"ok": False, "reason": "at_s must be >= 0."}
    target = _Path(str(path)).expanduser()
    if not target.exists():
        return {"ok": False, "reason": "File not found: %s" % target}
    probe = probe_video(str(target))
    if not probe.get("ok"):
        return probe
    if at > probe["duration_s"]:
        return {"ok": False,
                "reason": ("%.2fs is past the end of '%s' (%.2fs long)."
                           % (at, target.name, probe["duration_s"]))}
    cv2, err = _load_cv2_video()
    if err:
        return {"ok": False, "reason": err}
    cap = cv2.VideoCapture(str(target))
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, at * 1000.0)
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        return {"ok": False,
                "reason": ("Could not read a frame at %.2fs from '%s'."
                           % (at, target.name))}
    dest = _Path(str(output)).expanduser()
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False,
                "reason": "Could not create the output folder: %s" % e}
    try:
        written = cv2.imwrite(str(dest), frame)
    except Exception as e:  # noqa: BLE001 — cv2 errors are not typed
        return {"ok": False, "reason": "Could not write %s: %s" % (dest, e)}
    if not written:
        return {"ok": False, "reason": "Could not write %s." % dest}
    return {"ok": True, "path": str(dest), "at_s": round(at, 3),
            "width": int(frame.shape[1]), "height": int(frame.shape[0]),
            "probe_s": round(time.monotonic() - t0, 3)}
