"""Phase 20 — Editing: photos, videos, YouTube (build plan §2-§4).

The voice surface for the Phase 20 libraries: the transcript-gap
silence cut + OTIO timelines + SRT/VTT captions
(core/creative_subtitle_edit.py), the photo ops
(core/skills_photo_edit.py + core/skills_photo_helpers.py) and the
YouTube upload (core/youtube_upload.py). Every handler verifies its
own write in-handler before claiming it (the A4-filestat / A1-store
precedent): OTIO files are re-parsed from disk, caption files are
re-parsed and the cue count comes from the re-read, photo outputs
are re-opened and their dimensions checked, the upload is verified
by the YouTube read-back. Nothing here shells out to ffmpeg (the
§1 audit ruled DRIVE-ONLY); the probe is OpenCV, the render is the
user's editor.

Test seam (the phase17_tools _PHASE17_INJECT precedent):
production leaves this empty. Keys: "describe" (a callable taking
(image_bytes, question) -> describe_image dict, for the judged
photo ops) and "confirm" (a callable taking a show card -> bool,
for the upload).
"""

from __future__ import annotations

import json
import re

_PHASE20_INJECT = {}


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _parse_json_arg(value, name: str):
    """Accept a JSON string or an already-parsed value. Returns
    (parsed, None) or (None, error string)."""
    if value is None:
        return None, "%s is required." % name
    if isinstance(value, (list, dict)):
        return value, None
    if isinstance(value, str):
        try:
            return json.loads(value), None
        except ValueError:
            return None, "%s must be JSON (got %r)." % (name, value[:80])
    return None, "%s must be JSON." % name


def _write_text_verified(path, text):
    """Write a text job file and verify it by re-reading it. Returns
    (True, "") or (False, reason). The OTIO / caption claim is the
    re-read, never the in-memory string."""
    from pathlib import Path

    dest = Path(str(path)).expanduser()
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        back = dest.read_text(encoding="utf-8")
    except OSError as e:
        return False, "Could not write %s: %s" % (dest, e)
    if back != text:
        return False, "The re-read of %s did not match what was written." % dest
    return True, ""


def _default_job_dir(*paths):
    """The job folder for a video chain: <first clip's folder> /
    vyuk-job-<stem>. The OTIO, the profile and the captions all live
    there, next to the footage."""
    from pathlib import Path

    first = Path(str(paths[0])).expanduser()
    return first.parent / ("vyuk-job-" + first.stem)


def _resolve_actual_output(user_output, default_path):
    """The output file a photo op actually wrote, for the in-handler
    verify: the user-given path, or the default; a taken name gets
    the ' (2)'-style suffix the saver uses. Returns the first
    candidate that exists, else None."""
    from pathlib import Path

    base = Path(str(user_output)).expanduser() if user_output \
        else Path(str(default_path)).expanduser()
    if base.exists():
        return base
    for n in range(2, 6):
        cand = base.with_name("%s (%d)%s" % (base.stem, n, base.suffix))
        if cand.exists():
            return cand
    return None


def _verify_photo_output(path, expect_size=None):
    """Re-open a photo output and check it: (True, size) or
    (False, reason). The A4-filestat verify for the photo tools."""
    from .skills_photo_helpers import _load_oriented

    image, _target, err = _load_oriented(str(path))
    if err:
        return False, "The edited file could not be re-read: %s" % err
    if expect_size is not None and tuple(image.size) != tuple(expect_size):
        return False, ("The edited file re-reads as %s, not the "
                       "expected %s." % (image.size, expect_size))
    return True, tuple(image.size)


def _describe_photo(image_bytes, question):
    """The Phase 17 meaning layer on file bytes (describe_image) —
    injected in tests, production otherwise. Never raises."""
    if "describe" in _PHASE20_INJECT:
        try:
            return _PHASE20_INJECT["describe"](image_bytes, question)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "reason": "vision error: %s" % e,
                    "rung": "cannot-tell"}
    try:
        from .vision_backend import describe_image

        return describe_image(image_bytes, question, kind="photo")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": "vision error: %s" % e,
                "rung": "cannot-tell"}


def _read_image_bytes(path):
    from pathlib import Path

    try:
        return Path(str(path)).expanduser().read_bytes()
    except OSError as e:
        return None


# ---------------------------------------------------------------------------
# Video (Part 2)
# ---------------------------------------------------------------------------
def video_probe_handler(path: str = "") -> str:
    """How long is this clip, really? Duration / fps / resolution
    via the OpenCV probe — read-only, no ffmpeg.exe anywhere."""
    from .creative_subtitle_edit import probe_video

    out = probe_video(path)
    if not out.get("ok"):
        return _error(out["reason"])
    return json.dumps({
        "ok": True,
        "message": ("'%s' is %.1f seconds, %d×%d at %.1f fps "
                    "(%d frames). %s"
                    % (out["path"].split("/")[-1].split("\\")[-1],
                       out["duration_s"], out["width"], out["height"],
                       out["fps"], out["frame_count"], out["note"])),
        **out,
    })


def video_silence_cut_handler(segments: str = "", clip_path: str = "",
                              threshold_s: float = 2.0,
                              pad_s: float = 0.25,
                              job_dir: str = "") -> str:
    """Cut out the pauses longer than N seconds (§2c): the transcript
    gaps become the cut list, the keep-ranges become an OTIO timeline
    for Resolve. No binary, no Auto-Editor — the transcript already
    contains the silence."""
    from pathlib import Path

    from .creative_subtitle_edit import (
        cut_ranges_to_otio, probe_video, save_job_json,
        silence_cut_list)

    parsed, err = _parse_json_arg(segments, "segments")
    if err:
        return _error(err)
    if not clip_path or not str(clip_path).strip():
        return _error("A clip path is required — which clip's pauses?")
    probe = probe_video(clip_path)
    clip_duration = probe.get("duration_s") if probe.get("ok") else None
    cut = silence_cut_list(parsed, threshold_s=threshold_s, pad_s=pad_s,
                           clip_duration=clip_duration)
    if not cut.get("ok"):
        return _error(cut["reason"])
    ranges = [{"source": str(clip_path), "start": r["start"],
               "end": r["end"]} for r in cut["keep_ranges"]]
    otio = cut_ranges_to_otio("silence-cut", ranges, fps=30)
    if not otio.get("ok"):
        return _error(otio["reason"])
    folder = Path(str(job_dir)).expanduser() if job_dir \
        else _default_job_dir(clip_path)
    otio_path = folder / "silence-cut.otio"
    ok, werr = _write_text_verified(otio_path, otio["otio_json"])
    if not ok:
        return _error(werr)
    back = json.loads(otio_path.read_text(encoding="utf-8"))
    if len(back["tracks"][0]["children"]) != otio["clip_count"]:
        return _error("The timeline re-read with the wrong clip count.")
    record = {"clip": str(clip_path), "threshold_s": threshold_s,
              "pad_s": pad_s, "keep_ranges": cut["keep_ranges"],
              "removed_gaps": cut["removed_gaps"],
              "kept_s": cut["kept_s"], "removed_s": cut["removed_s"],
              "original_s": cut["original_s"],
              "otio": "silence-cut.otio",
              "editor": "resolve-free",
              "preset": "1080p-h264 (to confirm at export)"}
    saved = save_job_json(str(folder), "silence-cut", record)
    if not saved.get("ok"):
        return _error(saved["reason"])
    return json.dumps({
        "ok": True,
        "message": ("Cut %d pause(s) longer than %.1fs out of '%s': "
                    "%.1fs kept of %.1fs in %d range(s). Timeline "
                    "written to %s — import it into Resolve (Media "
                    "Pool → Timelines → Import). Each keep-range is "
                    "padded %.2fs so no word is clipped; listen to "
                    "2 seconds either side of one cut to check."
                    % (len(cut["removed_gaps"]), threshold_s,
                       Path(clip_path).name, cut["kept_s"],
                       cut["original_s"], len(cut["keep_ranges"]),
                       otio_path, pad_s)),
        "keep_ranges": cut["keep_ranges"],
        "removed_gaps": cut["removed_gaps"],
        "kept_s": cut["kept_s"], "removed_s": cut["removed_s"],
        "otio_path": str(otio_path),
        "job_record": saved.get("path"),
    })


def video_cut_timeline_handler(name: str = "", keep_ranges: str = "",
                               job_dir: str = "") -> str:
    """Build the OTIO timeline for Resolve from explicit keep-ranges
    (§2b step 3): [{source, start, end}] -> <name>.otio + the video
    profile record. The cut list is read back in words before this
    runs — this tool only builds what it was told to build."""
    from pathlib import Path

    from .creative_subtitle_edit import cut_ranges_to_otio, save_job_json

    parsed, err = _parse_json_arg(keep_ranges, "keep_ranges")
    if err:
        return _error(err)
    otio = cut_ranges_to_otio(name, parsed, fps=30)
    if not otio.get("ok"):
        return _error(otio["reason"])
    if job_dir:
        folder = Path(str(job_dir)).expanduser()
    elif parsed:
        folder = _default_job_dir(parsed[0].get("source", "cut"))
    else:
        return _error("No keep-ranges were supplied.")
    safe = "".join(c if (c.isalnum() or c in ("-", "_")) else "_"
                   for c in str(name).strip())
    otio_path = folder / (safe + ".otio")
    ok, werr = _write_text_verified(otio_path, otio["otio_json"])
    if not ok:
        return _error(werr)
    back = json.loads(otio_path.read_text(encoding="utf-8"))
    if len(back["tracks"][0]["children"]) != otio["clip_count"]:
        return _error("The timeline re-read with the wrong clip count.")
    profile = {"name": name, "editor": "resolve-free",
               "editor_version": "unknown — record at import",
               "preset": "1080p-h264 (to confirm at export)",
               "clip_count": otio["clip_count"],
               "total_s": otio["total_s"], "otio": otio_path.name}
    saved = save_job_json(str(folder), "video-profile", profile)
    if not saved.get("ok"):
        return _error(saved["reason"])
    return json.dumps({
        "ok": True,
        "message": ("Timeline '%s' built: %d clip(s), %.1f seconds "
                    "total, written to %s. Import it into Resolve "
                    "(Media Pool → Timelines → Import) and check the "
                    "clip count matches before exporting."
                    % (name, otio["clip_count"], otio["total_s"],
                       otio_path)),
        "clip_count": otio["clip_count"], "total_s": otio["total_s"],
        "otio_path": str(otio_path),
        "job_record": saved.get("path"),
    })


def video_captions_handler(segments: str = "", format: str = "srt",
                           video_path: str = "", output: str = "") -> str:
    """Generate the SRT/VTT caption sidecar from the transcript
    (§2d): the transcript segments already ARE the captions. The
    written file is re-parsed and the cue count comes from the
    re-read, never the in-memory count."""
    from pathlib import Path

    from .creative_subtitle_edit import (
        parse_subtitles, segments_to_srt, segments_to_vtt)

    fmt = str(format or "srt").strip().lower()
    if fmt not in ("srt", "vtt"):
        return _error("format must be 'srt' or 'vtt'.")
    parsed, err = _parse_json_arg(segments, "segments")
    if err:
        return _error(err)
    if fmt == "srt":
        made = segments_to_srt(parsed)
        text = made.get("srt", "")
    else:
        made = segments_to_vtt(parsed)
        text = made.get("vtt", "")
    if not made.get("ok"):
        return _error(made["reason"])
    if output:
        dest = Path(str(output)).expanduser()
    elif video_path:
        dest = Path(str(video_path)).expanduser().with_suffix("." + fmt)
    else:
        return _error("Where should the captions go? Give an output "
                      "path, or the video they belong to.")
    ok, werr = _write_text_verified(dest, text)
    if not ok:
        return _error(werr)
    cues = parse_subtitles(dest.read_text(encoding="utf-8"))
    if len(cues) != made["cue_count"]:
        return _error("The caption file re-read with %d cues, not %d."
                      % (len(cues), made["cue_count"]))
    return json.dumps({
        "ok": True,
        "message": ("Wrote %d caption cue(s) to %s (%s sidecar — most "
                    "players and YouTube accept it; burn-in needs the "
                    "editor).%s"
                    % (len(cues), dest, fmt.upper(),
                       (" %d empty segment(s) skipped."
                        % made["skipped"]) if made["skipped"] else "")),
        "cue_count": len(cues), "skipped": made["skipped"],
        "path": str(dest), "format": fmt,
    })


# ---------------------------------------------------------------------------
# Photos (Part 3)
# ---------------------------------------------------------------------------
def enhance_photo_handler(path: str = "", brightness=None, contrast=None,
                          color=None, sharpness=None, auto: bool = False,
                          output: str = "") -> str:
    """Enhance a photo (§3, P-2c): manual factors, or auto — the
    Phase 17 vision layer judges the photo first, the handler applies
    the conservative factors it can justify, then judges again. Auto
    with no judge, or a judge that says nothing concrete, is a
    guided question, never a guess. The original is never written
    over; the result is re-opened and its dimensions checked."""
    from pathlib import Path

    from .skills_photo_edit import adjust_image
    from .skills_photo_helpers import _load_oriented

    if not path or not str(path).strip():
        return _error("Which photo?")
    factors = {}
    for name, value in (("brightness", brightness), ("contrast", contrast),
                        ("color", color), ("sharpness", sharpness)):
        if value is not None:
            try:
                factors[name] = float(value)
            except (TypeError, ValueError):
                return _error("%s must be a number." % name)
    plan = ""
    if auto and not factors:
        image_bytes = _read_image_bytes(path)
        if image_bytes is None:
            return _error("Could not read %s." % path)
        judged = _describe_photo(
            image_bytes,
            "Judge this photo for enhancement, in one short sentence: "
            "is it too dark or too bright, is the contrast flat, is "
            "there a colour cast, or is it soft? Or does it already "
            "look fine?")
        text = (judged.get("text") or "").strip()
        if not judged.get("ok"):
            return _error("I could not judge this photo (%s) — say "
                          "what to change: brighter, or more contrast?"
                          % (judged.get("reason") or "no vision"))
        low = text.lower()
        if "looks fine" in low or "looks good" in low or "already" in low:
            return json.dumps({
                "ok": True,
                "message": "The photo already looks fine — nothing "
                           "was written.",
                "written": False, "judgement": text})
        signals = []
        if "dark" in low or "underexpos" in low:
            signals.append(("brightness", 1.3, "too dark"))
        elif "bright" in low or "overexpos" in low:
            signals.append(("brightness", 0.8, "too bright"))
        if "flat" in low or "low contrast" in low \
                or "washed out" in low:
            signals.append(("contrast", 1.25, "flat contrast"))
        if "cast" in low or "yellow" in low or "blue tint" in low:
            signals.append(("color", 1.15, "colour cast"))
        if "soft" in low or "blurry" in low:
            signals.append(("sharpness", 1.3, "soft"))
        if not signals:
            return _error("The judgement was '%s' — I could not turn "
                          "that into a change. Say what to adjust: "
                          "brighter, or more contrast?" % text)
        for name, value, _why in signals[:2]:
            factors[name] = value
        plan = ("The judge said: %s. Applying %s — "
                % (text, ", ".join("%s %s (%s)" % (n, v, w)
                                   for n, v, w in signals[:2])))
    if not factors:
        return _error("Say what to change (brighter, more contrast, "
                      "more colour, sharper), or say 'auto'.")
    default = Path(str(path)).expanduser().with_name(
        Path(str(path)).stem + "_adjusted" + Path(str(path)).suffix)
    out = adjust_image(path, brightness=factors.get("brightness", 1.0),
                       contrast=factors.get("contrast", 1.0),
                       color=factors.get("color", 1.0),
                       sharpness=factors.get("sharpness", 1.0),
                       output=output or "")
    if not out.startswith("Adjusted "):
        return _error(out)
    actual = _resolve_actual_output(output, default)
    if actual is None:
        return _error("The enhance ran, but the output file was not "
                      "found to verify — nothing is claimed.")
    ok, size = _verify_photo_output(actual)
    if not ok:
        return _error(size)
    message = plan + out + " Verified: the output opens at %dx%d." \
        % (size[0], size[1])
    result = {"ok": True, "message": message,
              "written": True, "factors": factors,
              "path": str(actual), "size": list(size)}
    if auto:
        image_bytes = _read_image_bytes(str(actual))
        if image_bytes is not None:
            judged = _describe_photo(
                image_bytes,
                "Does this photo look right now? Answer yes, or name "
                "what is still wrong in one short sentence.")
            if judged.get("ok"):
                result["second_judgement"] = judged.get("text") or ""
                result["message"] += " A second look says: %s" \
                    % (judged.get("text") or "")
    return json.dumps(result)


def red_eye_fix_handler(path: str = "", boxes: str = "",
                        output: str = "") -> str:
    """Remove red-eye (§3, P-2a): the strict red-signature mask.
    Nothing written if no red-eye pixel is found — the refusal IS
    the evidence. The output is re-opened and its dimensions
    checked."""
    from pathlib import Path

    from .skills_photo_edit import red_eye_fix

    if not path or not str(path).strip():
        return _error("Which photo?")
    parsed_boxes = None
    if boxes:
        parsed_boxes, err = _parse_json_arg(boxes, "boxes")
        if err:
            return _error(err)
    default = Path(str(path)).expanduser().with_name(
        Path(str(path)).stem + "_redeye" + Path(str(path)).suffix)
    out = red_eye_fix(path, boxes=parsed_boxes, output=output or "")
    if not out.startswith("Red-eye fixed"):
        return _error(out)
    actual = _resolve_actual_output(output, default)
    if actual is None:
        return _error("The fix ran, but the output file was not found "
                      "to verify — nothing is claimed.")
    ok, size = _verify_photo_output(actual)
    if not ok:
        return _error(size)
    return json.dumps({
        "ok": True,
        "message": out + " Verified: the output opens at %dx%d."
        % (size[0], size[1]),
        "path": str(actual), "size": list(size)})


def remove_object_handler(path: str = "", box: str = "", radius: int = 3,
                          output: str = "") -> str:
    """Erase something from a photo (§3, P-2b): OpenCV Telea inpaint
    over the caller's box. The box is required — the handler never
    guesses what to erase. The output is re-opened and checked, and
    the result says to look at it: inpainting can smear."""
    from pathlib import Path

    from .skills_photo_edit import remove_object

    if not path or not str(path).strip():
        return _error("Which photo?")
    if not box or not str(box).strip():
        return _error("Which object? Give the box around it — "
                      "this tool never guesses what to erase.")
    parsed, err = _parse_json_arg(box, "box")
    if err:
        return _error(err)
    default = Path(str(path)).expanduser().with_name(
        Path(str(path)).stem + "_cleaned" + Path(str(path)).suffix)
    out = remove_object(path, box=parsed, radius=radius,
                        output=output or "")
    if not out.startswith("Object removed"):
        return _error(out)
    actual = _resolve_actual_output(output, default)
    if actual is None:
        return _error("The removal ran, but the output file was not "
                      "found to verify — nothing is claimed.")
    ok, size = _verify_photo_output(actual)
    if not ok:
        return _error(size)
    return json.dumps({
        "ok": True,
        "message": out + " Verified: the output opens at %dx%d. "
        "Look at the area — inpainting can smear on textured "
        "backgrounds." % (size[0], size[1]),
        "path": str(actual), "size": list(size)})


def _parse_box(text):
    """One [l, t, r, b] 0-1000 box out of a vision answer, or None."""
    if not text:
        return None
    m = re.search(r"\[\s*(\d{1,4})\s*,\s*(\d{1,4})\s*,\s*(\d{1,4})\s*,"
                  r"\s*(\d{1,4})\s*\]", text)
    if not m:
        return None
    box = tuple(int(g) for g in m.groups())
    if not all(0 <= v <= 1000 for v in box):
        return None
    if box[0] >= box[2] or box[1] >= box[3]:
        return None
    return box


def crop_to_subject_handler(path: str = "", subject: str = "",
                            output: str = "") -> str:
    """Crop to the subject (§3, P-2d): the Phase 17 vision layer is
    asked for exactly one box; the handler validates it, expands it
    5%, clamps it, and calls crop_image. Any failure of the seam —
    no vision, no box, an invalid box, or a hedged answer — is a
    question, never a guess. Whether the subject is really in the
    crop is the owner's field check, not something this handler
    claims."""
    from pathlib import Path

    from .skills_photo_edit import crop_image
    from .skills_photo_helpers import _load_oriented

    if not path or not str(path).strip():
        return _error("Which photo?")
    if not subject or not str(subject).strip():
        return _error("Crop to what? Name the subject.")
    image_bytes = _read_image_bytes(path)
    if image_bytes is None:
        return _error("Could not read %s." % path)
    judged = _describe_photo(
        image_bytes,
        "Where is the %s in this photo? Answer with exactly one box "
        "in 0-1000 coordinates, [left, top, right, bottom], and "
        "nothing else." % subject)
    if not judged.get("ok"):
        return _error("I could not see the photo to find the %s (%s) "
                      "— crop it in words instead (crop the top "
                      "third)." % (subject, judged.get("reason")
                                   or "no vision"))
    if judged.get("rung") in ("cannot-tell", "ocr-only"):
        return _error("No vision model was available to find the %s "
                      "— crop it in words instead." % subject)
    text = (judged.get("text") or "").strip()
    low = text.lower()
    if any(w in low for w in ("seems", "maybe", "i think", "unclear",
                              "not sure", "could be")):
        return _error("The vision answer was hedged ('%s') — is the "
                      "%s at that box? Say yes, or crop it in words."
                      % (text, subject))
    box = _parse_box(text)
    if box is None:
        return _error("The vision answer had no usable box ('%s') — "
                      "crop it in words instead." % text)
    image, _target, err = _load_oriented(str(path))
    if err:
        return _error(err)
    w, h = image.size
    l = max(0, int(box[0] * w / 1000) - int(0.05 * w))
    t = max(0, int(box[1] * h / 1000) - int(0.05 * h))
    r = min(w, int(box[2] * w / 1000) + int(0.05 * w))
    b = min(h, int(box[3] * h / 1000) + int(0.05 * h))
    if l >= r or t >= b:
        return _error("The vision box collapsed to nothing after "
                      "clamping — crop it in words instead.")
    default = Path(str(path)).expanduser().with_name(
        Path(str(path)).stem + "_cropped" + Path(str(path)).suffix)
    out = crop_image(path, left=l, top=t, right=r, bottom=b,
                     output=output or "")
    if not out.startswith("Cropped"):
        return _error(out)
    actual = _resolve_actual_output(output, default)
    if actual is None:
        return _error("The crop ran, but the output file was not "
                      "found to verify — nothing is claimed.")
    ok, size = _verify_photo_output(actual, expect_size=(r - l, b - t))
    if not ok:
        return _error(size)
    return json.dumps({
        "ok": True,
        "message": ("Cropped to the %s (vision box %s, plus a 5%% "
                    "margin): %s. Verified: the output opens at "
                    "%dx%d. The original is untouched — check the "
                    "subject is really in the crop."
                    % (subject, list(box), out, size[0], size[1])),
        "path": str(actual), "size": list(size),
        "vision_box": list(box)})


def straighten_photo_handler(path: str = "", output: str = "") -> str:
    """Straighten a photo (§3, P-2d): the vision layer is asked for
    the horizon tilt in degrees, exactly one number; the handler
    rotates by the opposite angle. An angle over 45° is refused as
    not-a-horizon; no angle is a question, never a guess."""
    from pathlib import Path

    from .skills_photo_edit import rotate_image

    if not path or not str(path).strip():
        return _error("Which photo?")
    image_bytes = _read_image_bytes(path)
    if image_bytes is None:
        return _error("Could not read %s." % path)
    judged = _describe_photo(
        image_bytes,
        "What angle is the horizon in this photo tilted, in degrees? "
        "Positive if it rises to the right. Answer with exactly one "
        "number and nothing else.")
    if not judged.get("ok"):
        return _error("I could not see the photo to judge the horizon "
                      "(%s) — rotate it by a number instead."
                      % (judged.get("reason") or "no vision"))
    if judged.get("rung") in ("cannot-tell", "ocr-only"):
        return _error("No vision model was available to judge the "
                      "horizon — rotate it by a number instead.")
    text = (judged.get("text") or "").strip()
    m = re.search(r"(-?\d+(?:\.\d+)?)", text)
    if not m:
        return _error("The horizon answer had no number ('%s') — "
                      "rotate it by a number instead." % text)
    angle = float(m.group(1))
    if abs(angle) > 45:
        return _error("The horizon answer was %.1f° — too large to be "
                      "a horizon. Rotate it by a number instead."
                      % angle)
    if abs(angle) < 0.5:
        return json.dumps({
            "ok": True, "message": "The horizon is already level "
            "(%.1f°) — nothing was written." % angle,
            "written": False, "angle_deg": angle})
    default = Path(str(path)).expanduser().with_name(
        Path(str(path)).stem + "_rotated" + Path(str(path)).suffix)
    out = rotate_image(path, degrees=-angle, output=output or "")
    if not out.startswith("Rotated"):
        return _error(out)
    actual = _resolve_actual_output(output, default)
    if actual is None:
        return _error("The rotation ran, but the output file was not "
                      "found to verify — nothing is claimed.")
    ok, size = _verify_photo_output(actual)
    if not ok:
        return _error(size)
    return json.dumps({
        "ok": True,
        "message": ("Straightened by %.1f° (the horizon was tilted "
                    "%.1f°): %s. Verified: the output opens at "
                    "%dx%d." % (-angle, angle, out, size[0], size[1])),
        "path": str(actual), "size": list(size),
        "angle_deg": angle})


# ---------------------------------------------------------------------------
# YouTube (Part 4)
# ---------------------------------------------------------------------------
def youtube_upload_status_handler() -> str:
    """How many YouTube uploads are left today? Read-only: the
    ledger and the daily quota, no scope needed to ask."""
    from .youtube_upload import upload_status

    out = upload_status()
    quota = out.get("quota") or {}
    return json.dumps({
        "ok": True,
        "message": out["note"],
        "signed_in": out.get("signed_in"),
        "has_upload_scope": out.get("has_upload_scope"),
        "quota_total": quota.get("quota_per_day"),
        "quota_used": quota.get("spent"),
        "quota_remaining": quota.get("remaining_estimate"),
        "uploads_today": quota.get("inserts_today"),
        "insert_cost": quota.get("insert_cost"),
    })


def upload_youtube_video_handler(file: str = "", title: str = "",
                                 description: str = "", tags: str = "",
                                 privacy: str = "", method: str = "api",
                                 thumbnail: str = "") -> str:
    """Upload a video to YouTube (§4): confirm-gated, privacy is a
    required parameter — a bare 'yes' cannot dispatch without it —
    and the upload is verified by a read-back of the title and
    privacy. Studio driving (method='studio') needs no scope and no
    quota: it returns the click-by-click plan instead."""
    from .youtube_upload import upload_video

    if not privacy or not str(privacy).strip():
        return _error("Upload with what privacy? Say public, "
                      "unlisted, or private — a bare 'yes' is not "
                      "enough for an upload.")
    tag_list = [t.strip() for t in str(tags or "").split(",") if t.strip()]
    kwargs = {}
    if "confirm" in _PHASE20_INJECT:
        kwargs["confirm_fn"] = _PHASE20_INJECT["confirm"]
    out = upload_video(file=file, title=title, description=description,
                       tags=tag_list, privacy=str(privacy).strip(),
                       thumbnail=thumbnail or None,
                       method=str(method or "api").strip().lower(),
                       **kwargs)
    if not out.get("ok"):
        return _error(out["reason"])
    if out.get("method") == "studio":
        steps = out.get("steps", [])
        lines = ["%d. %s (check: %s)" % (s.get("step", i + 1),
                                         s.get("action", ""),
                                         s.get("verify", ""))
                 for i, s in enumerate(steps)]
        return json.dumps({
            "ok": True, "method": "studio",
            "message": out.get("note", "") + " " + " ".join(lines),
            "plan": steps,
            "studio_url": out.get("studio_url")})
    return json.dumps({
        "ok": True,
        "message": out["note"],
        "video_id": out["video_id"], "privacy": out["privacy"],
        "title": out["title"],
        "quota_remaining": out.get("quota_remaining"),
    })


def enable_youtube_upload_handler() -> str:
    """Enable YouTube API upload (W-81): the opt-in second
    consent for the youtube.upload scope. Opens the system
    browser for Google's consent page; the scope is added to
    the existing grant, never replacing it. T2: opening a
    consent flow asks first."""
    from .google_signin import connect_youtube_upload

    return json.dumps({
        "ok": True,
        "message": connect_youtube_upload(),
    })


def enable_youtube_studio_handler() -> str:
    """Enable YouTube Studio management (W-82): the opt-in
    second consent for the youtube.force-ssl scope (edits,
    deletes, channel list). Opens the system browser for
    Google's consent page; the scope is added to the existing
    grant, never replacing it. T2: opening a consent flow asks
    first."""
    from .youtube_upload import connect_youtube_studio

    return json.dumps({
        "ok": True,
        "message": connect_youtube_studio(),
    })


def edit_youtube_video_handler(video: str = "", title: str = "",
                               description: str = "",
                               tags: str = "") -> str:
    """Change a video's title / description / tags (W-82).
    ``video`` is a video id or a title to match; the edit is
    verified by a read-back. T2: an edit asks first."""
    from .youtube_upload import _resolve_video_id, edit_youtube_video

    kwargs = {}
    if "youtube_studio" in _PHASE20_INJECT:
        kwargs.update(_PHASE20_INJECT["youtube_studio"])
    kwargs = {k: v for k, v in kwargs.items()
              if k in ("client", "scope_check")}
    resolved = _resolve_video_id(video, **kwargs)
    if not resolved.get("ok"):
        return _error(resolved["reason"])
    out = edit_youtube_video(
        resolved["video_id"],
        title=title or None, description=description or None,
        tags=tags or None, **kwargs)
    if not out.get("ok"):
        return _error(out["reason"])
    return json.dumps({
        "ok": True,
        "message": (f"Changed '{out['title']}'"
                    + (f" — privacy is now {out['privacy']}."
                       if out.get("privacy") else ".")),
        "video_id": out["video_id"], "title": out["title"],
        "privacy": out.get("privacy"),
    })


def list_youtube_uploads_handler(limit: int = 10) -> str:
    """List the channel's recent uploads (W-82). Read-only."""
    from .youtube_upload import list_youtube_uploads

    kwargs = {}
    if "youtube_studio" in _PHASE20_INJECT:
        kwargs.update(_PHASE20_INJECT["youtube_studio"])
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 10
    out = list_youtube_uploads(max_results=limit, **kwargs)
    if not out.get("ok"):
        return _error(out["reason"])
    uploads = out.get("uploads") or []
    if not uploads:
        return json.dumps({
            "ok": True,
            "message": "No uploads on the channel yet.",
            "uploads": [],
        })
    lines = [f"  • {u.get('title')} ({u.get('published_at', '')[:10]})"
             for u in uploads]
    return json.dumps({
        "ok": True,
        "message": ("Your recent uploads:\n" + "\n".join(lines)),
        "uploads": uploads,
    })


def delete_youtube_video_handler(video: str = "") -> str:
    """Delete a video (W-82) — separately confirmed: the delete
    itself asks again, naming the title, and a refusal deletes
    nothing. T3: a deletion is separately confirmed."""
    from .youtube_upload import _resolve_video_id, delete_youtube_video

    kwargs = {}
    if "youtube_studio" in _PHASE20_INJECT:
        kwargs.update(_PHASE20_INJECT["youtube_studio"])
    resolve_kwargs = {k: v for k, v in kwargs.items()
                      if k in ("client", "scope_check")}
    resolved = _resolve_video_id(video, **resolve_kwargs)
    if not resolved.get("ok"):
        return _error(resolved["reason"])
    out = delete_youtube_video(resolved["video_id"], **kwargs)
    if not out.get("ok"):
        return _error(out["reason"])
    return json.dumps({
        "ok": True,
        "message": f"Deleted '{out['title']}'.",
        "video_id": out["video_id"], "title": out["title"],
    })


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
def register_all(registry) -> None:
    """Register the Phase 20 tools (video §2 + photos §3 + YouTube
    §4)."""
    registry.register(
        name="video_probe",
        description="How long is this clip, really? Report the duration, resolution and frame rate of a video file, read from the file itself with OpenCV (no ffmpeg). Read-only. Duration is frame count divided by frame rate, so it is approximate on variable-frame-rate or damaged files — the answer says so.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The video file to probe (required)"},
        }, "required": ["path"]},
        handler=video_probe_handler,
    )
    registry.register(
        name="video_silence_cut",
        description="Cut the pauses out of a video: give the transcript segments (start, end, text) and the clip, and the gaps longer than threshold_s (default 2 seconds) become the cut list — the kept ranges become an OTIO timeline for DaVinci Resolve Free, written next to the clip in a vyuk-job folder with a job record. No ffmpeg, no Auto-Editor: the transcript already contains the silence. Each keep-range is padded so no word is clipped. The clip is never cut in place — the timeline is imported into Resolve and the export happens there. This asks first.",
        parameters={"type": "object", "properties": {
            "segments": {"type": "string",
                         "description": "The transcript segments as JSON: [{start, end, text}] (required)"},
            "clip_path": {"type": "string",
                          "description": "The video clip the transcript belongs to (required)"},
            "threshold_s": {"type": "number",
                            "description": "Gaps of at least this many seconds are cut (default 2.0)"},
            "pad_s": {"type": "number",
                      "description": "Seconds kept on each side of a cut so no word is clipped (default 0.25)"},
            "job_dir": {"type": "string",
                        "description": "Where to write the timeline and job record (default: vyuk-job-<clip> next to the clip)"},
        }, "required": ["segments", "clip_path"]},
        handler=video_silence_cut_handler,
    )
    registry.register(
        name="video_cut_timeline",
        description="Build the OTIO timeline for DaVinci Resolve Free from explicit keep-ranges: [{source, start, end}] — each range is one clip in the timeline, written next to the footage in a vyuk-job folder with a video profile record. The cut list is read back in words before this runs; this tool only builds what it was told to build. The timeline is imported into Resolve (Media Pool, Timelines, Import) and the export happens there. This asks first.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string",
                     "description": "The timeline name (required — also the .otio file name)"},
            "keep_ranges": {"type": "string",
                            "description": "The keep-ranges as JSON: [{source, start, end}] (required)"},
            "job_dir": {"type": "string",
                        "description": "Where to write the timeline and profile (default: vyuk-job-<first source> next to the footage)"},
        }, "required": ["name", "keep_ranges"]},
        handler=video_cut_timeline_handler,
    )
    registry.register(
        name="video_captions",
        description="Generate the caption sidecar for a video from its transcript segments (start, end, text): the transcript already IS the captions. Writes an .srt or .vtt file beside the video (or to the given output path) and verifies it by re-reading the file and counting the cues. No burn-in — the sidecar is what most players and YouTube accept. This asks first.",
        parameters={"type": "object", "properties": {
            "segments": {"type": "string",
                         "description": "The transcript segments as JSON: [{start, end, text}] (required)"},
            "format": {"type": "string", "enum": ["srt", "vtt"],
                       "description": "The sidecar format: 'srt' (default) or 'vtt'"},
            "video_path": {"type": "string",
                           "description": "The video the captions belong to — the sidecar is written beside it (default output when output is empty)"},
            "output": {"type": "string",
                       "description": "Where to write the sidecar (default: beside the video)"},
        }, "required": ["segments"]},
        handler=video_captions_handler,
    )
    registry.register(
        name="enhance_photo",
        description="Enhance a photo: say which factor to change — brightness, contrast, colour, sharpness (each a number, 1.0 is unchanged) — or say 'auto' and the on-device vision layer judges the photo first, applies only the conservative factors it can justify, and judges again. Auto with no vision, or a judgement that says nothing concrete, is a question, never a guess; a photo that already looks fine is left alone. The original is never written over — the enhanced copy is written beside it and re-opened to check it. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The photo to enhance (required)"},
            "brightness": {"type": "number",
                           "description": "Brightness factor, e.g. 1.2 to brighten (default 1.0)"},
            "contrast": {"type": "number",
                         "description": "Contrast factor, e.g. 1.2 for more contrast (default 1.0)"},
            "color": {"type": "number",
                      "description": "Colour factor, e.g. 1.2 for more colour (default 1.0)"},
            "sharpness": {"type": "number",
                          "description": "Sharpness factor, e.g. 1.3 to sharpen (default 1.0)"},
            "auto": {"type": "boolean",
                     "description": "Let the vision layer judge the photo and pick the factors (default false)"},
            "output": {"type": "string",
                       "description": "Where to write the enhanced copy (default: beside the original, with _adjusted)"},
        }, "required": ["path"]},
        handler=enhance_photo_handler,
    )
    registry.register(
        name="red_eye_fix",
        description="Remove red-eye from a photo: the strict red-signature mask (bright red, much redder than green and blue) is desaturated to grey. Say the boxes of the eyes if you know them, or leave them out and the whole photo is scanned. If no red-eye pixel is found, nothing is written — the refusal is the evidence. The original is never written over; the fixed copy is written beside it and re-opened to check it. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The photo to fix (required)"},
            "boxes": {"type": "string",
                      "description": "Optional eye boxes as JSON: [[left, top, right, bottom]] in pixels"},
            "output": {"type": "string",
                       "description": "Where to write the fixed copy (default: beside the original, with _redeye)"},
        }, "required": ["path"]},
        handler=red_eye_fix_handler,
    )
    registry.register(
        name="remove_object",
        description="Erase something from a photo: give the box around it in pixels and OpenCV Telea inpainting fills the area from its surroundings. The box is required — this tool never guesses what to erase. Inpainting can smear on textured backgrounds, so the result says to look at it. The original is never written over; the retouched copy is written beside it and re-opened to check it. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The photo to retouch (required)"},
            "box": {"type": "string",
                    "description": "The box around the object as JSON: [left, top, right, bottom] in pixels (required)"},
            "radius": {"type": "number",
                       "description": "Inpainting radius in pixels (default 3)"},
            "output": {"type": "string",
                       "description": "Where to write the retouched copy (default: beside the original, with _retouched)"},
        }, "required": ["path", "box"]},
        handler=remove_object_handler,
    )
    registry.register(
        name="crop_to_subject",
        description="Crop a photo to the subject: say what to crop to (the dog, the person, the sign) and the on-device vision layer finds its box; the crop gets a 5% margin and the original is never written over. If there is no vision, no box, an invalid box, or a hedged answer, this asks instead of guessing. Whether the subject is really in the crop is checked by looking at it, not by this tool. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The photo to crop (required)"},
            "subject": {"type": "string",
                        "description": "What to crop to, e.g. 'the dog' (required)"},
            "output": {"type": "string",
                       "description": "Where to write the crop (default: beside the original, with _subject)"},
        }, "required": ["path", "subject"]},
        handler=crop_to_subject_handler,
    )
    registry.register(
        name="straighten_photo",
        description="Straighten a photo: the on-device vision layer is asked for the horizon tilt in degrees and the photo is rotated by the opposite angle. An angle over 45 degrees is refused as not-a-horizon, and a photo that is already level is left alone. The original is never written over; the straightened copy is written beside it and re-opened to check it. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "The photo to straighten (required)"},
            "output": {"type": "string",
                       "description": "Where to write the straightened copy (default: beside the original, with _straight)"},
        }, "required": ["path"]},
        handler=straighten_photo_handler,
    )
    registry.register(
        name="youtube_upload_status",
        description="How many YouTube uploads are left today? Reports the uploads used today against the daily quota (10,000 units, 1,600 per upload — about 6 uploads a day) and the remaining count. Read-only; no YouTube scope is needed to ask.",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=youtube_upload_status_handler,
    )
    registry.register(
        name="upload_youtube_video",
        description="Upload a video to YouTube: give the file, the title, and the privacy — public, unlisted, or private. Privacy is required: a bare 'yes' cannot upload without it. The upload is shown first (file, title, privacy, quota cost), confirmed, uploaded with a resumable upload, and verified by reading the video back — the title and privacy must match. The daily quota (about 6 uploads) refuses with the number when it is out, never queues silently. Or say method 'studio' to drive YouTube Studio by hand instead (no YouTube scope, no quota): it returns the click-by-click plan. This asks first, and the upload always confirms.",
        parameters={"type": "object", "properties": {
            "file": {"type": "string",
                     "description": "The video file to upload (required)"},
            "title": {"type": "string",
                      "description": "The video title (required)"},
            "description": {"type": "string",
                            "description": "The video description"},
            "tags": {"type": "string",
                     "description": "Tags, separated by commas"},
            "privacy": {"type": "string",
                        "enum": ["public", "unlisted", "private"],
                        "description": "Who can watch it: public, unlisted, or private (required — a bare 'yes' is not enough)"},
            "method": {"type": "string", "enum": ["api", "studio"],
                       "description": "How to upload: 'api' (default, verified read-back) or 'studio' (click-by-click plan, no scope)"},
            "thumbnail": {"type": "string",
                          "description": "The thumbnail image to set after the upload (optional)"},
        }, "required": ["file", "title", "privacy"]},
        handler=upload_youtube_video_handler,
    )
    registry.register(
        name="enable_youtube_upload",
        description="Enable YouTube API upload: not enabled yet, because uploading videos to YouTube needs a Google permission outside VYUK's verified Google scope set. Opens nothing and changes nothing; it returns that limit in plain words. Uploading through YouTube Studio in the browser still works. This asks first.",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=enable_youtube_upload_handler,
    )
    registry.register(
        name="enable_youtube_studio",
        description="Enable YouTube Studio management (edit titles and descriptions, list uploads, delete videos): not enabled yet, because managing your YouTube videos needs a Google permission outside VYUK's verified Google scope set. Opens nothing and changes nothing; it returns that limit in plain words. This asks first.",
        parameters={"type": "object", "properties": {},
                    "required": []},
        handler=enable_youtube_studio_handler,
    )
    registry.register(
        name="edit_youtube_video",
        description="Change a video's title, description, or tags on YouTube: give the video (its title or id) and what to change. The edit is verified by reading the video back. This asks first.",
        parameters={"type": "object", "properties": {
            "video": {"type": "string",
                      "description": "The video to edit — its title or its video id (required)"},
            "title": {"type": "string",
                      "description": "The new title"},
            "description": {"type": "string",
                            "description": "The new description"},
            "tags": {"type": "string",
                     "description": "The new tags, separated by commas"},
        }, "required": ["video"]},
        handler=edit_youtube_video_handler,
    )
    registry.register(
        name="list_youtube_uploads",
        description="List the channel's recent uploads: video titles with their publish dates. Read-only.",
        parameters={"type": "object", "properties": {
            "limit": {"type": "integer",
                      "description": "How many recent uploads to list (default 10, at most 50)"},
        }, "required": []},
        handler=list_youtube_uploads_handler,
    )
    registry.register(
        name="delete_youtube_video",
        description="Delete a video from YouTube: give the video (its title or id). Deleting is separately confirmed — the delete asks again, naming the video's title, and a refusal deletes nothing. This asks first, and the delete itself asks again.",
        parameters={"type": "object", "properties": {
            "video": {"type": "string",
                      "description": "The video to delete — its title or its video id (required)"},
        }, "required": ["video"]},
        handler=delete_youtube_video_handler,
    )
