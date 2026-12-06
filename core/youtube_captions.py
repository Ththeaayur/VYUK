"""Phase 15 (15.3) — YouTube captions fetcher (captions leg only).

The one justified new piece in 15.3: getting from "a YouTube URL"
to "a transcript" needs a caption fetcher, and none existed. This
module fetches the video's caption track — nothing else. No
download, no audio extraction, no ffmpeg: the audio leg is gated
by the Phase 20 FFmpeg provenance audit, which has NOT cleared,
so this module contains no ffmpeg-dependent code and no audio
download leg. A video with no captions is refused honestly
(§3c D5) — never summarised from its title/description.

Shape (same as the yt-dlp play rung in music_player_rungs.py):
lazy import, honest refusal when yt-dlp is absent ("a declared
dependency — install it and retry. Nothing was fetched."), the
subtitle file fetched over HTTPS and parsed locally as VTT.
Captions are machine-generated when automatic — the summary says
so; their errors are the video's, quoted as heard.
"""

from __future__ import annotations

import json
import re
import urllib.request

from core.funnel.tools_registry_core import _funnel_only_fn


@_funnel_only_fn
def _tool_summarise_youtube_video(video_ref: str = "") -> str:
    """Summarise one YouTube video from its captions (Phase 15,
    15.3 — the voice path for Proof B: \"summarize this YouTube
    video\").

    Captions only — the audio leg is gated by the Phase 20 FFmpeg
    audit and is not built. The spoken answer is
    media_summary_speech, generated FROM the summary dict, so the
    main points carry their [mm:ss] stamps, the quote is a verbatim
    caption segment, and the caption source is named every time
    (\"from the video's captions\", manual or auto). A video with no
    captions is refused with the §3c D5 wording, never summarised
    from its title or description. Extractive only — no cloud
    polish is wired into this tool; the speech says so when polish
    is absent. Read-only: the captions are fetched over HTTPS and
    parsed locally; nothing is downloaded, nothing is written.
    Never raises.
    """
    from .summary import media_summary_speech

    return media_summary_speech(summarise_youtube_video(video_ref or ""))


def register_all(registry) -> None:
    """Register the summarise_youtube_video tool (Phase 15, 15.3)."""
    registry.register(
        name="summarise_youtube_video",
        description="Summarise one YouTube video from its captions: fetch the video's caption track (manual captions first, automatic when that is all there is) and speak the main points with timestamps and one verbatim quote with its timestamp. The summary always says it is from the video's captions and names the caption kind, manual or automatic. Use when the user asks to summarise a YouTube video. A video with no captions is refused honestly, never summarised from its title or description; there is no audio leg yet.",
        parameters={
            "type": "object",
            "properties": {
                "video_ref": {"type": "string", "description": "The YouTube video: a watch URL, a youtu.be link, or the bare 11-character video id"},
            },
            "required": ["video_ref"],
        },
        handler=_tool_summarise_youtube_video,
    )

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_URL_ID_RES = (
    re.compile(r"[?&]v=([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
    re.compile(r"/shorts/([A-Za-z0-9_-]{11})"),
    re.compile(r"/embed/([A-Za-z0-9_-]{11})"),
    re.compile(r"/live/([A-Za-z0-9_-]{11})"),
)
_TS_RE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})")


def extract_video_id(ref):
    """The 11-char video id from a URL or a bare id, or None."""
    ref = str(ref or "").strip()
    if not ref:
        return None
    if _VIDEO_ID_RE.match(ref):
        return ref
    for pattern in _URL_ID_RES:
        match = pattern.search(ref)
        if match:
            return match.group(1)
    return None


def yt_dlp_available():
    """True when the yt-dlp library is importable."""
    try:
        import yt_dlp  # noqa: F401
        return True
    except ImportError:
        return False


def parse_vtt_timestamp(text):
    """VTT timestamp (HH:MM:SS.mmm or MM:SS.mmm) -> seconds, or None."""
    match = _TS_RE.match(str(text or "").strip())
    if not match:
        return None
    hours, minutes, seconds, millis = match.groups()
    return (int(hours or 0) * 3600 + int(minutes) * 60
            + int(seconds) + int(millis) / 1000.0)


def parse_vtt(text):
    """Parse WebVTT caption text into [{start, end, text}] segments.

    Cue headers, NOTE blocks and styling tags are dropped; the
    caption text is kept verbatim. Consecutive cues with identical
    text are merged (auto-captions repeat lines). A cue without a
    parseable timestamp is skipped, never guessed.
    """
    segments = []
    lines = str(text or "").splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line or line.startswith(("WEBVTT", "NOTE", "Kind:",
                                        "Language:")):
            continue
        if "-->" not in line:
            continue
        parts = line.split("-->")
        start = parse_vtt_timestamp(parts[0])
        end = parse_vtt_timestamp(parts[1].split()[0] if parts[1].split() else "")
        if start is None or end is None:
            continue
        cue_lines = []
        while index < len(lines) and lines[index].strip():
            cue_lines.append(lines[index].strip())
            index += 1
        caption = " ".join(cue_lines)
        caption = re.sub(r"<[^>]+>", "", caption)
        caption = re.sub(r"\s+", " ", caption).strip()
        if not caption:
            continue
        if segments and segments[-1]["text"] == caption:
            segments[-1]["end"] = end
            continue
        segments.append({"start": start, "end": end, "text": caption})
    return segments


def _pick_caption_track(info, languages):
    """(track_url, kind, language) for the best caption track.

    Manual subtitles first, automatic captions second; the first
    requested language that has either. Prefers the json3 format
    (timed events) then vtt. Returns (None, "", "") when the video
    has no captions in any requested language.
    """
    for source_key, kind in (("subtitles", "manual"),
                             ("automatic_captions", "auto")):
        tracks = (info or {}).get(source_key) or {}
        if not isinstance(tracks, dict):
            continue
        for language in languages:
            formats = tracks.get(language) or []
            if not isinstance(formats, list):
                continue
            for wanted in ("json3", "vtt"):
                for fmt in formats:
                    if not isinstance(fmt, dict):
                        continue
                    if fmt.get("ext") == wanted and fmt.get("url"):
                        return fmt["url"], kind, language
            for fmt in formats:
                if isinstance(fmt, dict) and fmt.get("url"):
                    return fmt["url"], kind, language
    return None, "", ""


def _download_text(url, timeout=15):
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def _parse_json3(text):
    """yt-dlp json3 caption events -> segments."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    segments = []
    for event in (data or {}).get("events") or []:
        if not isinstance(event, dict):
            continue
        start_ms = event.get("tStartMs")
        dur_ms = event.get("dDurMs")
        parts = []
        for seg in (event.get("segs") or []):
            if isinstance(seg, dict) and seg.get("utf8"):
                parts.append(str(seg["utf8"]))
        caption = re.sub(r"\s+", " ", "".join(parts)).strip()
        if start_ms is None or not caption:
            continue
        try:
            start = float(start_ms) / 1000.0
            end = start + float(dur_ms or 0) / 1000.0
        except (TypeError, ValueError):
            continue
        if segments and segments[-1]["text"] == caption:
            segments[-1]["end"] = end
            continue
        segments.append({"start": start, "end": end, "text": caption})
    return segments


def fetch_youtube_captions(video_ref, *, languages=("en",),
                           info_fn=None, download_fn=None):
    """Fetch one YouTube video's caption track as segments.

    Returns {"ok": True, "video_id", "title", "segments",
    "caption_kind": "manual" | "auto", "language"} or
    {"ok": False, "reason": ...}. ``info_fn``/``download_fn`` are
    injectable seams (tests supply a fake info dict / caption
    text); the real path uses yt-dlp's extract_info with
    download=False — the video itself is never downloaded.
    """
    video_id = extract_video_id(video_ref)
    if not video_id:
        return {"ok": False,
                "reason": "that does not look like a YouTube video "
                          "link or id — give the video's link"}
    if info_fn is None and not yt_dlp_available():
        return {"ok": False,
                "reason": ("captions need yt-dlp, which is not installed "
                           "— install it and retry. Nothing was fetched.")}
    url = "https://www.youtube.com/watch?v=%s" % video_id
    try:
        if info_fn is not None:
            info = info_fn(url)
        else:
            from yt_dlp import YoutubeDL
            with YoutubeDL({"quiet": True, "skip_download": True,
                            "noplaylist": True}) as ydl:
                info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001 — a failed fetch is a refusal
        return {"ok": False,
                "reason": "could not read the video's captions: %s" % exc}
    if not isinstance(info, dict):
        return {"ok": False,
                "reason": "the video returned no caption information"}
    track_url, kind, language = _pick_caption_track(
        info, list(languages or ("en",)))
    if not track_url:
        return {"ok": False,
                "reason": ("this video has no captions I can read, and I "
                           "can't download its audio yet — open it and "
                           "I'll summarise what you play, or wait for the "
                           "audio leg")}
    try:
        raw = (download_fn(track_url) if download_fn is not None
               else _download_text(track_url))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False,
                "reason": "could not download the caption track: %s" % exc}
    if track_url.endswith("json3") or raw.lstrip().startswith("{"):
        segments = _parse_json3(raw)
    else:
        segments = parse_vtt(raw)
    if not segments:
        return {"ok": False,
                "reason": "the caption track downloaded but held no "
                          "readable lines"}
    return {"ok": True, "video_id": video_id,
            "title": str(info.get("title") or video_id),
            "segments": segments, "caption_kind": kind,
            "language": language}


def summarise_youtube_video(video_ref, *, languages=("en",),
                            polish_fn=None, info_fn=None,
                            download_fn=None):
    """The YouTube leg, end to end: captions -> summary (§3c D1).

    Captions only — the audio leg is gated by the Phase 20 FFmpeg
    audit and is not built here. A video with no captions is
    refused honestly (the D5 wording), never summarised from its
    title or description. Returns the summarise_media result dict.
    """
    from .summary import summarise_media

    fetched = fetch_youtube_captions(
        video_ref, languages=languages, info_fn=info_fn,
        download_fn=download_fn)
    if not fetched.get("ok"):
        return {"ok": False, "reason": fetched.get("reason", "")}
    segments = fetched["segments"]
    duration = max((seg.get("end") or 0) for seg in segments)
    return summarise_media(
        segments,
        source={"kind": "youtube",
                "location": "captions from YouTube (%s captions, %s)"
                            % (fetched["caption_kind"],
                               fetched["language"]),
                "caption_kind": fetched["caption_kind"]},
        title=fetched.get("title") or fetched["video_id"],
        duration_s=duration, engine="youtube-captions",
        model="captions", polish_fn=polish_fn)
