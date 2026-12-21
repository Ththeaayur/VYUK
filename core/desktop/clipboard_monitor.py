"""
Clipboard Monitor for Voice AI Assistant.
Watches the system clipboard for new text and notifies the assistant.

v5.48 (programme item 23, A15-residual): the notice path no longer
hands raw copied text to the display layer. clipboard_notice()
turns any copied text into a COUNT-ONLY notice — no substring of
the text ever appears in it — and secret-shaped text gets the
"(content hidden)" variant. The raw text still reaches
on_new_content (other consumers may need it); what the GUI prints
must be clipboard_notice(text), never text[:120].

Secret-shape detection REUSES core/confirm_gate._looks_like_secret:
confirm_gate is a leaf module (stdlib imports only; it imports
neither this module nor the funnel registry (core/funnel/tools_registry.py)), so importing it here creates
no cycle. The alternative candidate, core/funnel/tools_handlers._clipboard_secret_
shown, was rejected: tools_handlers.py is heavy and reaches the clipboard
surface itself, so importing it from this monitor WOULD risk a
cycle — confirm_gate is the non-cyclic option (verified by grep:
nothing in confirm_gate imports clipboard_monitor or tools).

History exclusion: on Windows an app can mark clipboard content
"CanIncludeInClipboardHistory" = 0 (the Win+V history exclusion
flag). clipboard_excluded_from_history() reads that format via
ctypes; when it says the current content is excluded, the watch
loop suppresses the callback entirely — content its owner asked
Windows to keep out of history is not announced either.
"""

import ctypes
import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable


def _looks_like_secret(text: str) -> bool:
    """Secret-shape check, delegated to core/confirm_gate (see the
    module docstring for why that detector, and why not tools_handlers.py's _clipboard_secret_shown).
    Any import/detection failure reads as NOT secret-shaped: the
    notice still leaks nothing, because it is count-only either
    way — the hidden variant is a courtesy label, not the wall."""
    try:
        from ..confirm_gate import _looks_like_secret as _detect  # Phase 3 D3: file now in core/desktop/; confirm_gate stays flat in core/

        return bool(_detect(text))
    except Exception:  # noqa: BLE001 — notice must never crash
        return False


def clipboard_notice(text: str) -> str:
    """The ONLY display string for copied text (v5.48, programme
    item 23): a count, never content. Ordinary text ->
    "Copied N characters to the clipboard."; secret-shaped text
    -> the same count plus "(content hidden — it looks like a
    secret)". N is len(text) exactly as passed in."""
    if not isinstance(text, str):
        text = ""
    n = len(text)
    prefixes = ("sk-", "sk-proj-", "sk_live_", "sk_test_",
                "rk_live_", "rk_test_", "whsec_", "ghp_", "gho_",
                "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-",
                "AIza", "xoxb-", "xoxp-", "xoxs-", "xoxa-", "xoxr-",
                "AKIA", "ASIA", "npm_", "hf_", "dop_v1_", "SG.",
                "-----BEGIN")
    try:
        from ..distribution_hardening import _contains_secret_shaped

        scrubbed_secret = bool(_contains_secret_shaped(text))
    except Exception:
        scrubbed_secret = False
    if scrubbed_secret or any(
            _looks_like_secret(text[start:start + 4096])
            for start in range(0, max(len(text), 1), 3072)) or any(
            marker in text for marker in prefixes):
        return (
            f"Copied {n} characters to the clipboard "
            "(content hidden — it looks like a secret)."
        )
    return f"Copied {n} characters to the clipboard."


# ---------------------------------------------------------------------------
# Clipboard-history exclusion probe (Windows)
# ---------------------------------------------------------------------------

_history_probe: Callable[[], bool | None] | None = None


def set_history_probe(fn) -> None:
    """Inject the history-exclusion probe (suites use this seam;
    production passes nothing and gets the ctypes probe below).
    Pass None to restore the real probe."""
    global _history_probe
    _history_probe = fn


def clipboard_excluded_from_history() -> bool | None:
    """True when the current clipboard content is flagged out of
    the Windows clipboard history, False when it is flagged in (or
    carries no flag), None when unknown (off Windows, no clipboard
    access, or any failure). v5.48, programme item 23.

    The flag is the registered clipboard format
    "CanIncludeInClipboardHistory": a DWORD on the clipboard; 0
    means the content's owner excluded it from history."""
    if _history_probe is not None:
        try:
            result = _history_probe()
        except Exception:  # noqa: BLE001 — a broken probe is "unknown"
            return None
        return result if isinstance(result, bool) else None
    if not sys.platform.startswith("win"):
        return None
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        if not user32.OpenClipboard(None):
            return None
        try:
            unknown = False
            for flag_name in (
                    "ExcludeClipboardContentFromMonitorProcessing",
                    "CanIncludeInClipboardHistory"):
                fmt = user32.RegisterClipboardFormatW(flag_name)
                if not fmt:
                    unknown = True
                    continue
                handle = user32.GetClipboardData(fmt)
                if not handle:
                    continue
                if flag_name.endswith("MonitorProcessing"):
                    return True
                size = kernel32.GlobalSize(handle)
                if not size or size < 4:
                    unknown = True
                    continue
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    unknown = True
                    continue
                try:
                    value = ctypes.c_uint32.from_address(ptr).value
                finally:
                    kernel32.GlobalUnlock(handle)
                if value == 0:
                    return True
            return None if unknown else False
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001 — guarded: unknown, never a crash
        return None


class ClipboardMonitor:
    def __init__(self, min_length: int = 60, debounce_seconds: float = 1.5):
        if isinstance(min_length, bool) \
                or not isinstance(min_length, int) or min_length < 0 \
                or min_length > 1048576:
            min_length = 60
        if isinstance(debounce_seconds, bool) \
                or not isinstance(debounce_seconds, (int, float)) \
                or debounce_seconds != debounce_seconds \
                or debounce_seconds in (float("inf"), float("-inf")) \
                or debounce_seconds < 0.05 or debounce_seconds > 60:
            debounce_seconds = 1.5
        self.min_length = min_length
        self.debounce_seconds = float(debounce_seconds)
        self._running = False
        self._generation = 0
        self._thread = None
        self._last_digest = b""
        self._digest_key = os.urandom(32)
        # Tier 5 B-L22: the last probe outcome — True when the last
        # distinct text probed EXCLUDED, so a later None (clipboard
        # busy / probe failed) can suppress instead of announcing.
        self._last_excluded = False
        self._last_huge_chars = None
        self.on_new_content: Callable[[str], None] | None = None

    def start(self):
        # Tier 5 B-L21: a second start() used to spawn a second
        # watch thread and fire on_new_content twice per copy.
        # Already running is a no-op (restart cleanly via stop()
        # then start()).
        if self._running:
            return True
        self._running = True
        self._generation += 1
        generation = self._generation
        t = threading.Thread(
            target=self._watch_loop, args=(generation,),
            daemon=True, name="ClipboardMonitor")
        self._thread = t
        try:
            t.start()
        except Exception:
            self._running = False
            self._thread = None
            self._generation += 1
            return False
        return True

    def stop(self):
        self._running = False
        self._generation += 1

    def _watch_loop(self, generation=None):
        try:
            self._watch_loop_inner(generation)
        finally:
            if generation is None or generation == self._generation:
                self._running = False

    def _watch_loop_inner(self, generation=None):
        if generation is None:
            generation = self._generation
        # Lazy-import to avoid hard dependency
        try:
            import pyperclip
        except ImportError:
            print("[Clipboard] pyperclip not installed — clipboard monitoring disabled.")
            return

        while self._running and generation == self._generation:
            try:
                try:
                    from .desktop_clipboard import clipboard_text_chars

                    known_chars = clipboard_text_chars()
                except Exception:
                    known_chars = None
                if known_chars is not None and known_chars > 1048576:
                    self._last_huge_chars = known_chars
                    time.sleep(self.debounce_seconds)
                    continue
                text = pyperclip.paste()
                if known_chars is not None and known_chars > 1048576:
                    self._last_huge_chars = known_chars
                elif known_chars is not None:
                    self._last_huge_chars = None
                digest = b""
                if text and isinstance(text, str) and len(text) <= 1048576:
                    digest = hashlib.blake2b(
                        text.encode("utf-8", "surrogatepass"),
                        key=self._digest_key, digest_size=16).digest()
                stripped_len = len(text.strip()) if (
                    isinstance(text, str) and len(text) <= 1048576
                ) else (len(text) if isinstance(text, str) else 0)
                if (
                    text
                    and isinstance(text, str)
                    and len(text) <= 1048576
                    and digest != self._last_digest
                    and stripped_len >= self.min_length
                ):
                    # v5.48 (programme item 23): history-excluded
                    # content is NOT announced — but _last_text
                    # still advances to it. Choice, documented:
                    # if _last_text stayed behind, the same excluded
                    # text would be re-probed every poll, and a
                    # later poll whose probe degrades to None would
                    # announce stale excluded content; advancing
                    # means exclusion is decided once, at first
                    # sight. A genuinely NEW copy (different text)
                    # is probed and announced normally.
                    # Tier 5 B-L22: only `is True` suppressed, so a
                    # None probe (clipboard busy / probe failed)
                    # announced — failing open to announce. A None
                    # now suppresses this poll when the previous
                    # poll proved exclusion (the probe most likely
                    # failed transiently on the same excluded
                    # content); a None with no prior proof still
                    # announces — the documented trade-off, and the
                    # notice itself is count-only, so no content
                    # leaks either way.
                    _excluded = clipboard_excluded_from_history()
                    if _excluded is True:
                        self._last_digest = digest
                        self._last_excluded = True
                    elif _excluded is None and self._last_excluded:
                        pass
                    elif callable(self.on_new_content) \
                            and generation == self._generation:
                        self.on_new_content(
                            text.strip() if len(text) <= 1048576
                            else text)
                        self._last_digest = digest
                        self._last_excluded = False
                    else:
                        self._last_digest = digest
                        self._last_excluded = False
            except Exception:  # noqa: BLE001, S110
                pass
            time.sleep(self.debounce_seconds)


clipboard_monitor = ClipboardMonitor()
