# Split from core/desktop/desktop.py (Phase B batch B7) — move only,
# no behaviour change. This module owns the section named below;
# the original file is now a facade re-exporting every name.

# Clipboard channel + OLE drag-drop (HA-6, both halves). The
# _clipboard_backend global, set_clipboard_backend, and ALL its
# readers (save_clipboard, _restore_snapshot,
# _set_text_excluding_history, clipboard_paste, ole_drag_drop)
# live in this module so the setter's `global` write and the
# readers' bare-name reads resolve in the same globals.

from .desktop_pilots import _is_windows  # INTENTIONAL (desktop split B7): _is_windows is owned by desktop_pilots; the clipboard section calls it.

# ---------------------------------------------------------------------------
# HA-6 — clipboard channel: save/restore ALL formats, no retention
# ---------------------------------------------------------------------------
# Privacy discipline (the item itself, not an afterthought):
# * The snapshot is memory-only, capped (formats that cannot be
#   byte-copied — bitmap handles, metafiles — are COUNTED as
#   skipped, never silently dropped from the report).
# * The pasted text is placed with CanIncludeInClipboardHistory=0
#   (core/clipboard_monitor.py's exclusion flag), so the paste
#   does not enter Win+V history — and history is what cloud
#   sync follows. A pre-existing history/cloud copy of EARLIER
#   content is untouched by this code and is said so, not denied.
# * Restore runs in a finally; the saved bytes are then dropped
#   (snapshot.clear()) even when restore itself failed, so a
#   failed restore never leaves VYUK holding the user's old
#   clipboard. Nothing is ever written to disk or to data/.
# * The clipboard is never read for its CONTENT by this module
#   beyond the byte copy needed to restore it: no text is
#   echoed, logged, or returned — only format counts.
#
# Backend seam: tests inject an in-memory backend
# ({"formats": {fmt_id: bytes}, "history_excluded": bool}) via
# set_clipboard_backend(); production leaves it None and the
# Win32 ctypes path below runs. The seam replaces the WHOLE
# backend so Linux suites can exercise save/set/restore exactly.

_CLIPBOARD_MAX_BYTES = 16 * 1024 * 1024  # 16 MiB total snapshot cap
_CLIPBOARD_MAX_FORMATS = 512
_CLIPBOARD_PASTE_MAX_CHARS = 1000000
_CF_UNICODETEXT = 13

# Tier 5 B-L20: clipboard formats whose data is a GDI handle, not
# an HGLOBAL — GlobalSize/GlobalLock must never be called on them.
# CF_BITMAP (2), CF_METAFILEPICT (3), CF_PALETTE (9, HPALETTE),
# CF_ENHMETAFILE (14).
_HANDLE_FORMATS = frozenset({2, 3, 9, 14})

_clipboard_backend = None  # test seam: dict-like fake, or None


def set_clipboard_backend(backend) -> None:
    """Test seam: inject a fake clipboard backend (a dict with a
    "formats" mapping), or None to restore the Win32 path."""
    global _clipboard_backend
    _clipboard_backend = backend


class ClipboardSnapshot:
    """An in-memory copy of the clipboard's byte-copyable formats."""

    def __init__(self, formats=None, skipped=0, total_bytes=0,
                 format_names=None, history_excluded=None):
        self.formats = {}
        dropped = 0
        kept_bytes = 0
        if isinstance(formats, dict):
            for fmt, blob in formats.items():
                if isinstance(fmt, bool) or not isinstance(fmt, int) \
                        or fmt <= 0 or fmt in _HANDLE_FORMATS \
                        or not isinstance(
                            blob, (bytes, bytearray, memoryview)):
                    continue
                if len(self.formats) >= _CLIPBOARD_MAX_FORMATS \
                        or kept_bytes + len(blob) \
                        > _CLIPBOARD_MAX_BYTES:
                    dropped += 1
                    continue
                self.formats[fmt] = bytes(blob)
                kept_bytes += len(blob)
        self.skipped = (skipped if isinstance(skipped, int)
                        and not isinstance(skipped, bool)
                        and skipped > 0 else 0) + dropped
        self.total_bytes = kept_bytes
        self.format_names = {}
        if isinstance(format_names, dict):
            for fmt, name in format_names.items():
                if len(self.format_names) >= _CLIPBOARD_MAX_FORMATS:
                    break
                if isinstance(fmt, int) \
                        and not isinstance(fmt, bool) and fmt > 0 \
                        and isinstance(name, str) \
                        and len(name) <= 256:
                    self.format_names[fmt] = name
            if not self.format_names:
                self.format_names = None
        else:
            self.format_names = None
        self.history_excluded = history_excluded if isinstance(
            history_excluded, bool) else None

    def clear(self) -> None:
        """Drop the saved bytes — retention ends here, always."""
        self.formats.clear()
        self.total_bytes = 0
        self.format_names = None
        self.history_excluded = None

    def describe(self) -> str:
        parts = [f"{len(self.formats)} format(s)"]
        if self.skipped:
            parts.append(f"{self.skipped} skipped (not byte-copyable)")
        return ", ".join(parts)


def _win32_clipboard():
    """ctypes user32 handle, or None off-Windows / on failure."""
    if not _is_windows():
        return None
    try:
        import ctypes

        return ctypes.windll.user32
    except Exception:  # noqa: BLE001
        return None


def save_clipboard() -> ClipboardSnapshot | None:
    """Snapshot the current clipboard (None when unavailable).
    Never raises; a snapshot that cannot be opened reads as None
    (the caller then refuses the paste rather than risking the
    user's clipboard — losing it silently would be worse)."""
    if _clipboard_backend is not None:
        try:
            raw = _clipboard_backend.get("formats") or {}
            formats = {}
            skipped = 0
            total = 0
            for fmt, blob in list(raw.items())[:_CLIPBOARD_MAX_FORMATS]:
                if isinstance(fmt, bool) or not isinstance(fmt, int) \
                        or fmt <= 0 or fmt in _HANDLE_FORMATS \
                        or not isinstance(
                            blob, (bytes, bytearray, memoryview)):
                    skipped += 1
                    continue
                size = len(blob)
                if total + size > _CLIPBOARD_MAX_BYTES:
                    skipped += 1
                    continue
                formats[fmt] = bytes(blob)
                total += size
            if len(raw) > _CLIPBOARD_MAX_FORMATS:
                skipped += len(raw) - _CLIPBOARD_MAX_FORMATS
            names = _clipboard_backend.get("format_names")
            excluded = _clipboard_backend.get("history_excluded")
            return ClipboardSnapshot(
                formats, skipped, total,
                format_names=names if isinstance(names, dict) else None,
                history_excluded=excluded if isinstance(
                    excluded, bool) else None)
        except Exception:  # noqa: BLE001
            return None
    user32 = _win32_clipboard()
    if user32 is None:
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return None
        try:
            formats = {}
            skipped = 0
            total = 0
            seen_formats = set()
            fmt = user32.EnumClipboardFormats(0)
            while fmt and len(seen_formats) < _CLIPBOARD_MAX_FORMATS:
                if fmt in seen_formats:
                    break
                seen_formats.add(fmt)
                # Tier 5 B-L20: GDI-handle formats are NOT global
                # memory — GlobalSize/GlobalLock/string_at on them
                # is meaningless. Skip them by format id (counted
                # as skipped) instead of relying on the probe calls
                # to fail: CF_BITMAP (2), CF_METAFILEPICT (3),
                # CF_PALETTE (9, an HPALETTE handle) and
                # CF_ENHMETAFILE (14).
                if fmt in _HANDLE_FORMATS:
                    skipped += 1
                    fmt = user32.EnumClipboardFormats(fmt)
                    continue
                handle = user32.GetClipboardData(fmt)
                if not handle:
                    skipped += 1
                    fmt = user32.EnumClipboardFormats(fmt)
                    continue
                try:
                    size = kernel32.GlobalSize(handle)
                    if size is None or size < 0 or \
                            total + size > _CLIPBOARD_MAX_BYTES:
                        skipped += 1
                    else:
                        ptr = kernel32.GlobalLock(handle)
                        if not ptr:
                            skipped += 1
                        else:
                            try:
                                blob = ctypes.string_at(ptr, size)
                            finally:
                                kernel32.GlobalUnlock(handle)
                            formats[fmt] = blob
                            total += len(blob)
                except Exception:  # noqa: BLE001 — one bad format
                    skipped += 1  # must not lose the whole snapshot
                fmt = user32.EnumClipboardFormats(fmt)
            return ClipboardSnapshot(formats, skipped, total)
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return None


def _restore_snapshot(snapshot: ClipboardSnapshot) -> bool:
    """Put a snapshot back. Returns False when it could not be
    restored (the caller reports that honestly). Never raises."""
    if _clipboard_backend is not None:
        try:
            formats = {}
            ok = True
            total = 0
            for fmt, blob in dict(snapshot.formats).items():
                if isinstance(fmt, bool) or not isinstance(fmt, int) \
                        or fmt <= 0 or fmt in _HANDLE_FORMATS \
                        or not isinstance(
                            blob, (bytes, bytearray, memoryview)) \
                        or len(formats) >= _CLIPBOARD_MAX_FORMATS \
                        or total + len(blob) > _CLIPBOARD_MAX_BYTES:
                    ok = False
                    continue
                formats[fmt] = bytes(blob)
                total += len(blob)
            _clipboard_backend["formats"] = formats
            if snapshot.format_names is None:
                _clipboard_backend.pop("format_names", None)
            else:
                _clipboard_backend["format_names"] = {
                    fmt: name
                    for fmt, name in dict(
                        snapshot.format_names).items()
                    if isinstance(fmt, int)
                    and not isinstance(fmt, bool) and fmt > 0
                    and isinstance(name, str)}
            if snapshot.history_excluded is None:
                _clipboard_backend.pop("history_excluded", None)
            elif isinstance(snapshot.history_excluded, bool):
                _clipboard_backend["history_excluded"] = (
                    snapshot.history_excluded)
            else:
                _clipboard_backend.pop("history_excluded", None)
                ok = False
            return ok
        except Exception:  # noqa: BLE001
            return False
    user32 = _win32_clipboard()
    if user32 is None:
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        GMEM_MOVEABLE = 0x0002
        if not user32.OpenClipboard(None):
            return False
        try:
            if not user32.EmptyClipboard():
                return False
            ok = True
            total = 0
            placed = 0
            for fmt, blob in snapshot.formats.items():
                if isinstance(fmt, bool) or not isinstance(fmt, int) \
                        or fmt <= 0 or fmt in _HANDLE_FORMATS \
                        or not isinstance(
                            blob, (bytes, bytearray, memoryview)) \
                        or placed >= _CLIPBOARD_MAX_FORMATS \
                        or total + len(blob) > _CLIPBOARD_MAX_BYTES:
                    ok = False
                    continue
                total += len(blob)
                placed += 1
                blob = bytes(blob)
                handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(blob) or 1)
                if not handle:
                    ok = False
                    continue
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    kernel32.GlobalFree(handle)
                    ok = False
                    continue
                try:
                    ctypes.memmove(ptr, blob, len(blob))
                finally:
                    kernel32.GlobalUnlock(handle)
                if not user32.SetClipboardData(fmt, handle):
                    kernel32.GlobalFree(handle)
                    ok = False
            return ok
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return False


def _set_text_excluding_history(text: str) -> tuple[bool, bool]:
    """Place `text` on the clipboard with the history-exclusion
    flag set, so the paste does not enter Win+V history.
    Returns (placed, excluded): placed is False when the text
    could not be placed at all; excluded is False when the text
    landed but the CanIncludeInClipboardHistory=0 flag did not
    (Tier 5 B-M06 — the old shape returned a single True even
    when the flag placement failed, so callers claimed
    "history-excluded" for text that may be in Win+V history).
    Never raises."""
    if not isinstance(text, str) or "\x00" in text \
            or len(text) > _CLIPBOARD_PASTE_MAX_CHARS \
            or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        return False, False
    if _clipboard_backend is not None:
        try:
            _clipboard_backend["formats"] = {
                _CF_UNICODETEXT: text.encode("utf-16-le") + b"\x00\x00"}
            _clipboard_backend["history_excluded"] = True
            _clipboard_backend.pop("format_names", None)
            return True, True
        except Exception:  # noqa: BLE001
            return False, False
    user32 = _win32_clipboard()
    if user32 is None:
        return False, False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        GMEM_MOVEABLE = 0x0002
        blob = text.encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(None):
            return False, False
        try:
            if not user32.EmptyClipboard():
                return False, False
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(blob))
            if not handle:
                return False, False
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                kernel32.GlobalFree(handle)
                return False, False
            try:
                ctypes.memmove(ptr, blob, len(blob))
            finally:
                kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
                kernel32.GlobalFree(handle)
                return False, False
            # History exclusion: a DWORD 0 under the registered
            # "CanIncludeInClipboardHistory" format (the flag
            # core/clipboard_monitor.py reads back). Every failure
            # of the flag placement is tracked (Tier 5 B-M06):
            # the flag is best-effort, but its failure is no
            # longer swallowed — the caller reports it honestly.
            excluded = True
            for flag_name in ("CanIncludeInClipboardHistory",
                              "CanUploadToCloudClipboard",
                              "ExcludeClipboardContentFromMonitorProcessing"):
                try:
                    fmt = user32.RegisterClipboardFormatW(flag_name)
                    if not fmt:
                        excluded = False
                        continue
                    flag = ctypes.create_string_buffer(
                        b"\x00\x00\x00\x00", 4)
                    h2 = kernel32.GlobalAlloc(GMEM_MOVEABLE, 4)
                    if not h2:
                        excluded = False
                        continue
                    p2 = kernel32.GlobalLock(h2)
                    if not p2:
                        kernel32.GlobalFree(h2)
                        excluded = False
                        continue
                    try:
                        ctypes.memmove(p2, flag, 4)
                    finally:
                        kernel32.GlobalUnlock(h2)
                    if not user32.SetClipboardData(fmt, h2):
                        kernel32.GlobalFree(h2)
                        excluded = False
                except Exception:  # noqa: BLE001
                    excluded = False
            return True, excluded
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return False, False


def clipboard_backend_active() -> bool:
    return _clipboard_backend is not None


def place_text_excluding_history(text: str) -> tuple[bool, bool]:
    if not isinstance(text, str) or "\x00" in text \
            or len(text) > _CLIPBOARD_PASTE_MAX_CHARS \
            or any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        return False, False
    return _set_text_excluding_history(text)


def _utf16_units(blob):
    from array import array
    import sys

    raw = bytes(blob[:len(blob) - (len(blob) % 2)])
    units = array("H")
    units.frombytes(raw)
    if sys.byteorder == "big":
        units.byteswap()
    return units


def _utf16_char_count(blob) -> int:
    count = 0
    pending_high = False
    for unit in _utf16_units(blob):
        if unit == 0:
            break
        if 0xDC00 <= unit <= 0xDFFF and pending_high:
            pending_high = False
            continue
        count += 1
        pending_high = 0xD800 <= unit <= 0xDBFF
    return count


def clipboard_text_chars():
    if _clipboard_backend is not None:
        try:
            blob = (_clipboard_backend.get("formats") or {}).get(
                _CF_UNICODETEXT)
            if not isinstance(blob, (bytes, bytearray, memoryview)):
                return None
            return _utf16_char_count(blob)
        except Exception:
            return None
    user32 = _win32_clipboard()
    if user32 is None:
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return None
            size = kernel32.GlobalSize(handle)
            if size is None or size < 0:
                return None
            if size < 2:
                return 0
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                count = 0
                pending_high = False
                offset = 0
                while offset + 1 < size:
                    take = min(2 * 1024 * 1024, size - offset)
                    take -= take % 2
                    chunk = ctypes.string_at(ptr + offset, take)
                    stopped = False
                    for unit in _utf16_units(chunk):
                        if unit == 0:
                            stopped = True
                            break
                        if 0xDC00 <= unit <= 0xDFFF and pending_high:
                            pending_high = False
                            continue
                        count += 1
                        pending_high = 0xD800 <= unit <= 0xDBFF
                    if stopped:
                        break
                    offset += take
                return count
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def read_clipboard_text_prefix(max_chars: int):
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) \
            or max_chars < 0:
        return None
    cap = max_chars
    if _clipboard_backend is not None:
        try:
            blob = (_clipboard_backend.get("formats") or {}).get(
                _CF_UNICODETEXT)
            if not isinstance(blob, (bytes, bytearray, memoryview)):
                return None
            raw = bytes(blob[:cap * 4])
            raw = raw[:len(raw) - (len(raw) % 2)]
            return raw.decode("utf-16-le", errors="replace").split(
                "\x00", 1)[0][:cap]
        except Exception:
            return None
    user32 = _win32_clipboard()
    if user32 is None:
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return None
            size = kernel32.GlobalSize(handle)
            if size is None or size < 0:
                return None
            if size < 2:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(
                    ptr, min(cap * 2, size // 2)).split(
                        "\x00", 1)[0][:cap]
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def clipboard_format_kinds():
    kinds = set()
    names = {}
    if _clipboard_backend is not None:
        try:
            formats = _clipboard_backend.get("formats") or {}
            names = _clipboard_backend.get("format_names") or {}
            if not isinstance(formats, dict):
                return None
            if not isinstance(names, dict):
                names = {}
            ids = list(formats)
        except Exception:
            return None
    else:
        user32 = _win32_clipboard()
        if user32 is None:
            return None
        try:
            import ctypes

            if not user32.OpenClipboard(None):
                return None
            try:
                ids = []
                fmt = user32.EnumClipboardFormats(0)
                seen = set()
                while fmt and len(seen) < _CLIPBOARD_MAX_FORMATS:
                    if fmt in seen:
                        break
                    seen.add(fmt)
                    ids.append(fmt)
                    if fmt >= 0xC000:
                        buffer = ctypes.create_unicode_buffer(256)
                        if user32.GetClipboardFormatNameW(
                                fmt, buffer, 256):
                            names[fmt] = buffer.value
                    fmt = user32.EnumClipboardFormats(fmt)
            finally:
                user32.CloseClipboard()
        except Exception:
            return None
    if not ids:
        return {"empty"}
    if len(ids) > _CLIPBOARD_MAX_FORMATS:
        ids = ids[:_CLIPBOARD_MAX_FORMATS]
        kinds.add("other")
    for fmt in ids:
        if isinstance(fmt, bool) or not isinstance(fmt, int) \
                or fmt <= 0:
            kinds.add("other")
            continue
        raw_name = names.get(fmt)
        name = (raw_name.strip().lower().split(";", 1)[0].strip()
                if isinstance(raw_name, str) else "")
        if fmt in (1, 7, 13):
            kinds.add("text")
        elif fmt == 15 or name in (
                "filenamew", "filename", "filegroupdescriptorw",
                "filegroupdescriptor", "filecontents"):
            kinds.add("files")
        elif fmt in (2, 3, 6, 8, 14, 17) or name in (
                "png", "jfif", "gif", "tiff") \
                or name.startswith("image/"):
            kinds.add("image")
        elif name in ("html format", "text/html"):
            kinds.add("html")
        elif name in ("rich text format", "rich text format without objects"):
            kinds.add("rtf")
        elif name in ("canincludeinclipboardhistory",
                      "canuploadtocloudclipboard",
                      "excludeclipboardcontentfrommonitorprocessing"):
            kinds.add("exclusion-flag")
        else:
            kinds.add("other")
    return kinds


def clear_clipboard_formats() -> bool:
    if _clipboard_backend is not None:
        try:
            _clipboard_backend["formats"] = {}
            _clipboard_backend.pop("format_names", None)
            _clipboard_backend.pop("history_excluded", None)
            return True
        except Exception:
            return False
    user32 = _win32_clipboard()
    if user32 is None:
        return False
    try:
        if not user32.OpenClipboard(None):
            return False
        try:
            return bool(user32.EmptyClipboard())
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def _paste_outcome_ok(outcome) -> bool:
    if outcome is None or outcome is True:
        return True
    if outcome is False:
        return False
    if isinstance(outcome, (int, float)) \
            and not isinstance(outcome, bool):
        return outcome != 0 and outcome == outcome
    if isinstance(outcome, str):
        word = outcome.strip().lower()
        if word in ("", "false", "no", "0", "none", "failed",
                    "failure", "error", "refused", "blocked",
                    "unavailable", "not pasted", "paste failed"):
            return False
        return not word.startswith(
            ("could not", "couldn't", "cannot", "can't",
             "failed", "failure", "error", "refused", "blocked",
             "unavailable", "unable", "not ", "did not",
             "didn't", "no paste", "paste failed"))
    if isinstance(outcome, (list, tuple, set, frozenset)):
        return bool(outcome)
    if isinstance(outcome, dict):
        if outcome.get("ok") is False \
                or outcome.get("success") is False \
                or outcome.get("pasted") is False:
            return False
        kind = outcome.get("kind")
        return not (isinstance(kind, str) and kind.strip().lower()
                    in ("failed", "failure", "error", "refused",
                        "blocked", "unavailable"))
    kind = getattr(outcome, "kind", None)
    if isinstance(kind, str) and kind.strip().lower() in (
            "failed", "failure", "error", "refused", "blocked",
            "unavailable"):
        return False
    if getattr(outcome, "ok", None) is False:
        return False
    return True


def clipboard_paste(text: str, paste_fn) -> tuple[bool, str]:
    """HA-6 rung: paste `text` via the clipboard, then restore.

    Saves ALL byte-copyable formats, places the text (marked
    excluded from clipboard history), calls paste_fn() (the
    caller's Ctrl+V — uia passes el.type_keys("^v")), restores
    the saved clipboard in a finally, and drops the saved bytes
    whether restore succeeded or not. Returns (pasted, note):
    pasted is True only when the text was placed AND paste_fn
    ran without raising; note names the saved/restored formats
    and says plainly when restore failed (the user's old
    clipboard is then NOT back — that is reported, never hidden).
    The text itself is never in the note. Never raises."""
    if not isinstance(text, str) or not text:
        return False, ("clipboard paste refused: no text was "
                       "given, so nothing was pasted and your "
                       "clipboard is unchanged.")
    if "\x00" in text or any(
            0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        return False, ("clipboard paste refused: the text contains "
                       "a NUL or broken character, which would cut "
                       "the pasted text short, so nothing was pasted "
                       "and your clipboard is unchanged.")
    if not callable(paste_fn):
        return False, ("clipboard paste refused: no paste action "
                       "was given, so nothing was pasted and your "
                       "clipboard is unchanged.")
    if len(text) > _CLIPBOARD_PASTE_MAX_CHARS:
        return False, (
            f"clipboard paste refused: {len(text)} characters is "
            f"over the {_CLIPBOARD_PASTE_MAX_CHARS}-character paste "
            "cap, so nothing was pasted and your clipboard is "
            "unchanged.")
    if _clipboard_backend is None and not _is_windows():
        return False, ("clipboard paste isn't available on this PC "
                       "yet — it only works on Windows.")
    snapshot = save_clipboard()
    if snapshot is None:
        return False, ("clipboard paste refused: the current clipboard "
                       "could not be saved first, so pasting would risk "
                       "losing what you had copied.")
    saved_desc = snapshot.describe()
    skipped_note = ""
    if snapshot.skipped:
        skipped_note = (
            f" {snapshot.skipped} clipboard format(s) could not "
            "be saved first (too large or not byte-copyable), so "
            "that part of what you had copied may be lost.")
    pasted = False
    history_excluded = False
    placed = False
    placed_kinds = None
    changed_during = False
    restored = False
    try:
        placed, history_excluded = _set_text_excluding_history(text)
        if placed:
            try:
                placed_kinds = clipboard_format_kinds()
            except Exception:
                placed_kinds = None
            try:
                outcome = paste_fn()
                pasted = _paste_outcome_ok(outcome)
                if not pasted:
                    raise RuntimeError("paste action reported failure")
            except Exception:  # noqa: BLE001 — paste keystroke failed
                pasted = False
    finally:
        if placed:
            try:
                current_kinds = clipboard_format_kinds()
                known = clipboard_text_chars()
                if placed_kinds is not None \
                        and current_kinds != placed_kinds:
                    changed_during = True
                elif known is None:
                    changed_during = True
                elif known != len(text):
                    changed_during = True
                else:
                    current = read_clipboard_text_prefix(
                        len(text) + 1)
                    changed_during = current != text
            except Exception:
                changed_during = True
            restored = False if changed_during else _restore_snapshot(
                snapshot)
        else:
            try:
                current_snapshot = save_clipboard()
            except Exception:
                current_snapshot = None
            if current_snapshot is not None \
                    and current_snapshot.formats == snapshot.formats \
                    and current_snapshot.format_names \
                    == snapshot.format_names:
                restored = True
            elif current_snapshot is not None \
                    and not current_snapshot.formats:
                restored = _restore_snapshot(snapshot)
            elif current_snapshot is None:
                restored = False
            else:
                changed_during = True
                restored = False
        snapshot.clear()  # retention ends here, success or not
    if not placed:
        if changed_during:
            return False, ("clipboard paste failed: the text could "
                           "not be placed on the clipboard, and the "
                           "clipboard changed meanwhile, so the new "
                           "copy was kept.")
        if not restored:
            return False, ("clipboard paste failed: the text could "
                           "not be placed on the clipboard, and the "
                           "previous clipboard could not be put back "
                           "— what you had copied may be lost.")
        return False, ("clipboard paste failed: the text could not "
                       "be placed on the clipboard; your previous "
                       "clipboard is unchanged.")
    if changed_during:
        kept = ("the clipboard changed while pasting, so the new "
                "copy was kept and the previous clipboard was not "
                "restored over it.")
        if not pasted:
            return False, ("the paste keystroke did not run; "
                           + kept)
        return True, ("pasted, but " + kept
                      + " Nothing of the old clipboard was kept."
                      + skipped_note)
    if not pasted:
        note = ("the paste keystroke did not run; the clipboard was "
                f"restored ({saved_desc})." + skipped_note)
        if not restored:
            note = ("the paste keystroke did not run, and the clipboard "
                    "could NOT be restored — what you had copied before "
                    "may be lost.")
        return False, note
    if not restored:
        return True, ("pasted, but the clipboard could NOT be restored "
                      "to what you had copied before — that content may "
                      "be lost; nothing of it was kept by VYUK.")
    # Tier 5 B-M06: the "(history-excluded)" claim is made only
    # when the exclusion flag actually landed; when it did not,
    # the paste still happened but the text may be in Win+V
    # history, and the note says so.
    if not history_excluded:
        return True, (f"pasted, but the history-exclusion flag could "
                      f"not be set — the text may be in clipboard "
                      f"history; the previous clipboard was restored "
                      f"({saved_desc}); nothing of the old clipboard "
                      "was kept." + skipped_note)
    return True, (f"pasted via the clipboard (history-excluded) and "
                  f"the previous clipboard was restored ({saved_desc}); "
                  "nothing of the old clipboard was kept."
                  + skipped_note)


# ---------------------------------------------------------------------------
# HA-6, second half — OLE drag-drop PILOT (gesture + format discipline)
# ---------------------------------------------------------------------------
# True OLE (a COM IDataObject offered to DoDragDrop) is STUDY, not
# shipped: it cannot be verified on this Linux VM, and claiming a
# COM data object works without a Windows run would be a lie.
# What IS piloted here: the drag gesture itself, on cursor.py's
# own seeded-Bezier path (drag_cursor — never a second planner),
# wrapped in the same save/restore discipline as the clipboard
# rung, so a drag that carries data does not silently eat the
# user's clipboard either. The result says exactly that.

def ole_drag_drop(x1, y1, x2, y2, duration: float = 0.8) -> str:
    """Pilot drag: seeded-Bezier cursor drag with the clipboard
    saved and restored around it. NOT a COM OLE drag — the result
    says so. Never raises."""
    coords = []
    for value in (x1, y1, x2, y2):
        if isinstance(value, bool) or not isinstance(
                value, (int, float)) \
                or value != value \
                or value in (float("inf"), float("-inf")) \
                or abs(value) > 100000 \
                or int(value) != value:
            return ("Drag refused: the drag coordinates must be "
                    "whole numbers, so nothing was dragged and "
                    "your clipboard is unchanged. (Drag pilot: a "
                    "cursor drag on the seeded-Bezier path, not a "
                    "COM OLE DoDragDrop — true OLE data objects "
                    "stay STUDY.)")
        coords.append(int(value))
    if isinstance(duration, bool) or not isinstance(
            duration, (int, float)) \
            or duration != duration \
            or duration in (float("inf"), float("-inf")) \
            or duration < 0 or duration > 30:
        return ("Drag refused: the drag duration must be between "
                "0 and 30 seconds, so nothing was dragged and "
                "your clipboard is unchanged. (Drag pilot: a "
                "cursor drag on the seeded-Bezier path, not a "
                "COM OLE DoDragDrop — true OLE data objects "
                "stay STUDY.)")
    snapshot = None
    if _is_windows() or _clipboard_backend is not None:
        snapshot = save_clipboard()
        if snapshot is None:
            return ("Drag refused: the current clipboard could "
                    "not be saved first, so dragging would risk "
                    "losing what you had copied. (Drag pilot: a "
                    "cursor drag on the seeded-Bezier path, not a "
                    "COM OLE DoDragDrop — true OLE data objects "
                    "stay STUDY.)")
    try:
        from . import cursor as _cursor  # Phase 3 D4d: cursor hub now in core/desktop/; S7a interim closed

        result = _cursor.drag_cursor(
            coords[0], coords[1], coords[2], coords[3],
            duration=float(duration))
        if not isinstance(result, str) or not result:
            result = "Drag finished with no report from the cursor."
    except Exception as e:  # noqa: BLE001
        detail = " ".join(str(e).split())[:200]
        result = f"Drag unavailable: {detail}"
    if snapshot is not None:
        current = save_clipboard()
        if current is None:
            snapshot.clear()
            result += (" The clipboard could not be read after "
                       "the drag, so it was not restored over "
                       "whatever is on it now — what was copied "
                       "before may be lost.")
        else:
            changed_during = (
                current.formats != snapshot.formats
                or current.format_names != snapshot.format_names
                or current.history_excluded
                != snapshot.history_excluded)
            if changed_during:
                restored = False
            elif snapshot.skipped:
                restored = True
            else:
                restored = _restore_snapshot(snapshot)
            snapshot.clear()
            if changed_during:
                result += (" The clipboard changed during the drag, so "
                           "the new copy was kept and the previous "
                           "clipboard was not restored over it.")
            elif not restored:
                result += (" The clipboard could not be restored after "
                           "the drag — what was copied before may be lost.")
    return (result + " (Drag pilot: a cursor drag on the seeded-Bezier "
            "path, not a COM OLE DoDragDrop — true OLE data objects "
            "stay STUDY.)")
