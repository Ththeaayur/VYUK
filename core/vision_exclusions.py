"""Wave 5 (v5.60) — PF-17 vision exclusion list, checked BEFORE capture.

Acceptance (PF-17): listed windows/apps/regions are NEVER
captured — not merely blurred afterwards. The capture path checks
this list before grabbing any pixels, proven by test.

The list lives in data/vision_exclusions.json (runtime state, not
shipped content — the shipped data/ dir stays empty):
  {"processes": ["slack"], "title_keywords": ["payroll"],
   "regions": [[0, 0, 400, 300]]}
- processes: matched lowercased, ".exe" stripped, against the
  foreground process name.
- title_keywords: matched lowercased as substrings of the
  foreground window title.
- regions: [x, y, w, h] screen rectangles. A capture whose crop
  rectangle intersects a listed region is refused outright —
  fail-closed, because capturing-then-blacking-out would still
  capture the region first, which PF-17 forbids.

A missing file means an EMPTY list. A file that exists but
cannot be read as the list it claims to be (corrupt, oversized,
a symlink, junk entries) refuses capture until it is fixed:
silently dropping the user's exclusions would capture exactly
the windows they listed as never-capture. The built-in denylist
in core/capture_guard.py still applies first and independently;
this list EXTENDS it with the user's own entries.
"""

from __future__ import annotations

import json
import os

FILENAME = "vision_exclusions.json"


def _list_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    tree_root = os.path.dirname(here)
    return os.path.join(tree_root, "data", FILENAME)


def _whole(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) <= 1_000_000 else None
    if isinstance(value, float) and value == value \
            and value not in (float("inf"), float("-inf")) \
            and float(value).is_integer() \
            and abs(value) <= 1_000_000:
        return int(value)
    return None


def _clean_process(value) -> str:
    if not isinstance(value, str):
        return ""
    try:
        from .capture_guard import _fold_text

        text = _fold_text(value)
    except Exception:
        text = value.lower()
    text = text.strip().strip('"').strip()
    text = text.replace("\\", "/").rsplit("/", 1)[-1]
    text = text.strip().rstrip(". ")
    while text.endswith(".exe"):
        text = text[:-4].rstrip(". ")
    return text


def _clean_keyword(value) -> str:
    if not isinstance(value, str):
        return ""
    try:
        from .capture_guard import _fold_text

        value = _fold_text(value)
    except Exception:
        value = value.lower()
    return " ".join(value.split())


def _entries(raw, key):
    value = raw.get(key, [])
    if isinstance(value, str):
        return [value], False
    if isinstance(value, (list, tuple)):
        return list(value), False
    return [], True


_MAX_FILE_BYTES = 1_000_000
_MAX_ENTRIES = 1000
_MAX_ENTRY_CHARS = 500


def _unreadable() -> dict:
    return {"processes": [], "title_keywords": [], "regions": [],
            "corrupt_or_missing": True, "malformed_entries": True}


def load_exclusions(path: str | None = None) -> dict:
    """Load the user exclusion list; missing = empty, corrupt
    or unreadable = malformed (capture refuses)."""
    target = path or _list_path()
    duplicates = []

    def _pairs(pairs):
        seen = {}
        for key, value in pairs:
            if key in seen:
                duplicates.append(key)
            seen[key] = value
        return seen

    try:
        if os.path.islink(target):
            return _unreadable()
        if os.path.getsize(target) > _MAX_FILE_BYTES:
            return _unreadable()
        with open(target, "r", encoding="utf-8") as handle:
            raw = json.load(handle, object_pairs_hook=_pairs)
    except FileNotFoundError:
        return {"processes": [], "title_keywords": [], "regions": [],
                "corrupt_or_missing": True,
                "malformed_entries": False}
    except (OSError, ValueError):
        return _unreadable()
    if not isinstance(raw, dict):
        return _unreadable()
    processes, bad_processes = _entries(raw, "processes")
    keywords, bad_keywords = _entries(raw, "title_keywords")
    regions, bad_regions = _entries(raw, "regions")
    if duplicates:
        bad_processes = True
    if len(processes) > _MAX_ENTRIES \
            or len(keywords) > _MAX_ENTRIES \
            or len(regions) > _MAX_ENTRIES:
        bad_processes = True
    for entry in processes + keywords:
        if not isinstance(entry, str) or not entry.strip() \
                or len(entry) > _MAX_ENTRY_CHARS:
            bad_processes = True
    clean_regions = []
    malformed = bad_processes or bad_keywords or bad_regions
    for region in regions:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            malformed = True
            continue
        values = [_whole(v) for v in region]
        if any(v is None for v in values) \
                or values[2] <= 0 or values[3] <= 0:
            malformed = True
            continue
        clean_regions.append(tuple(values))
    return {
        "processes": [name for name in
                      (_clean_process(p) for p in processes) if name],
        "title_keywords": [word for word in
                           (_clean_keyword(k) for k in keywords)
                           if word],
        "regions": clean_regions,
        "corrupt_or_missing": False,
        "malformed_entries": malformed,
    }


def _rects_intersect(crop_ltrb: tuple, region_xywh: tuple) -> bool:
    """Crop (left, top, right, bottom) vs region (x, y, w, h)."""
    cl, ct, cr, cb = crop_ltrb
    rx, ry, rw, rh = region_xywh
    return (cl < rx + rw and rx < cr
            and ct < ry + rh and ry < cb)


def user_exclusion_block(process: str | None, title: str | None,
                         crop_ltrb: tuple | None,
                         exclusions: dict | None = None) -> str | None:
    """Reason string when the user list excludes this capture.

    crop_ltrb is (left, top, right, bottom) in screen coordinates
    — the same shape foreground_window_rect() returns. Returns
    None when nothing matches. Checked BEFORE any grab: a match
    means the capture never happens, not that its output is
    redacted afterwards.
    """
    rules = exclusions if exclusions is not None else load_exclusions()
    if not isinstance(rules, dict):
        return ("Vision exclusion list could not be read, so "
                "the capture is refused until it can be checked.")
    if rules.get("malformed_entries") is True or (
            rules.get("corrupt_or_missing") is True
            and "malformed_entries" not in rules):
        return ("Vision exclusion list has entries VYUK could "
                "not read, so the capture is refused until the "
                "list is fixed.")
    processes = rules.get("processes", [])
    keywords = rules.get("title_keywords", [])
    regions = rules.get("regions", [])
    if not isinstance(processes, (list, tuple)) \
            or not isinstance(keywords, (list, tuple)) \
            or not isinstance(regions, (list, tuple)) \
            or len(processes) > _MAX_ENTRIES \
            or len(keywords) > _MAX_ENTRIES \
            or len(regions) > _MAX_ENTRIES:
        return ("Vision exclusion list could not be read, so "
                "the capture is refused until it can be checked.")
    for entry in list(processes) + list(keywords):
        if isinstance(entry, str) and len(entry) > _MAX_ENTRY_CHARS:
            return ("Vision exclusion list has entries VYUK "
                    "could not read, so the capture is refused "
                    "until the list is fixed.")
    proc = _clean_process(process)
    if proc and proc in [_clean_process(p) for p in processes]:
        return ("Vision exclusion list: process %r is listed "
                "and is never captured." % proc)
    lowered_title = _clean_keyword(title)
    compact_title = "".join(
        ch for ch in lowered_title if ch.isalnum())
    for keyword in keywords:
        needle = _clean_keyword(keyword)
        compact_needle = "".join(
            ch for ch in needle if ch.isalnum())
        if needle and (needle in lowered_title or (
                len(compact_needle) >= 4
                and compact_needle in compact_title)):
            return ("Vision exclusion list: window title matches "
                    "listed keyword %r and is never captured."
                    % needle)
    if crop_ltrb is not None:
        if isinstance(crop_ltrb, (str, bytes, dict)) \
                or not isinstance(crop_ltrb, (list, tuple)) \
                or len(crop_ltrb) != 4:
            return ("Vision exclusion list could not be checked "
                    "against an unreadable capture region, so "
                    "the capture is refused.")
        crop_values = [_whole(v) for v in crop_ltrb]
        if any(v is None for v in crop_values):
            return ("Vision exclusion list could not be checked "
                    "against an unreadable capture region, so "
                    "the capture is refused.")
        crop = tuple(crop_values)
        for region in regions:
            if not isinstance(region, (list, tuple)) \
                    or len(region) != 4:
                return ("Vision exclusion list has entries VYUK "
                        "could not read, so the capture is "
                        "refused until the list is fixed.")
            values = [_whole(v) for v in region]
            if any(v is None for v in values) \
                    or values[2] <= 0 or values[3] <= 0:
                return ("Vision exclusion list has entries VYUK "
                        "could not read, so the capture is "
                        "refused until the list is fixed.")
            if _rects_intersect(crop, tuple(values)):
                return ("Vision exclusion list: capture region "
                        "intersects listed region %r and is never "
                        "captured." % (tuple(values),))
    return None


def foreground_probe() -> tuple:
    """(process, title) of the foreground window, best effort.

    Composes the same two seams core/capture_guard.py trusts.
    Unknown foreground yields (None, None) and blocks nothing —
    mirroring the guard's posture.
    """
    process = None
    title = None
    try:
        from .input_guard import _foreground_process_name
        process = _foreground_process_name()
    except Exception:  # noqa: BLE001 — probe failure is not a block
        pass
    try:
        from .desktop.uia import foreground_title  # Phase 3 D4b: uia hub moved to core/desktop/
        title = foreground_title()
    except Exception:  # noqa: BLE001 — probe failure is not a block
        pass
    return process, title
