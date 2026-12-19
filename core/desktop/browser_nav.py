"""browser_nav concern extracted from core/browser.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/browser."""

import re
import time
from urllib.parse import urlparse
from pathlib import Path
from .browser_session import (_GOTO_TIMEOUT_MS, _active_page, _need_connection, _page_label, _settle, _short, _tracked_page, _set_active_page, _context_pages, _new_context_page, _focused_live_page, _page_live, _NO_ACTIVE_PAGE)  # GAPS-18: narrowed + state accessors
from .browser_gates import (_DANGEROUS_CLICK_RE, _MATCH_SCAN_CAP, _DESTRUCTIVE_SUBMIT_RE, _FORM_INTENT_JS, _FOCUSED_FORM_INTENT_JS, _is_submit_key, _dangerous_click_verdict, _dangerous_submit_verdict, _uninspectable_submit_verdict, _raw_point_verdict, _classify_submit_intent, _submit_gate, _loc_visible, _narrow_visible, _LOGIN_WALL_JS, _login_wall_result)


def _looks_like_timeout(exc: Exception) -> bool:
    """Playwright's navigation-budget expiry, narrowly (v5.53,
    F5): its TimeoutError class, whose message opens
    'Timeout Nms exceeded'. Network failures (net::ERR_…) are
    NOT timeouts here — those navigations genuinely failed and
    keep the failure wording."""
    if type(exc).__name__ == "TimeoutError":
        return True
    return str(exc).startswith("Timeout ")


def _goto_target(clean: str) -> tuple[str | None, str | None]:
    """Resolve a model-supplied goto URL to (url_to_open, refusal).

    Scheme allowlist (v5.46 programme item 8, C4): ONLY http and
    https may be opened. _impl_goto used to accept any
    ``scheme://`` and hand it straight to page.goto, so a
    ``file://`` URL turned the browser into a protected-path
    bypass — browser_read is read-only-classed and its text path
    never passes the file tools' protected-path check, yet it
    would happily read a local file the browser had loaded.
    Every other scheme (file, data, javascript, ftp, chrome,
    about, blob, …) is therefore refused here, BEFORE page.goto
    is called. This is the ONE guard for model-supplied URLs:
    _impl_new_tab delegates to _impl_goto when it is given a URL,
    so it inherits the refusal without a second copy of the check.

    browser_read is deliberately NOT guarded separately: it can
    only read what _impl_goto (or a page-initiated navigation)
    already loaded, so the allowlist here is what decides which
    schemes its reads can ever come from.

    A scheme is an explicit ``scheme:`` / ``scheme://`` prefix.
    A bare host:port (example.com:8080/…) is NOT a scheme — the
    colon there introduces a numeric port — so it keeps the
    historical behaviour of defaulting to https://, as does a
    bare host with no colon at all.
    """
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in clean) \
            or "\\" in clean:
        return None, (
            "Refused: that address contains spaces, control "
            "characters or backslashes, which browsers quietly "
            "reinterpret - nothing was opened. Give the plain "
            "https:// address instead.")
    if clean.startswith("//"):
        clean = "https:" + clean
    match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$", clean,
                     re.DOTALL)
    scheme = None
    if match and not match.group(2)[:1].isdigit():
        scheme = match.group(1).lower()
    if scheme is None:
        clean = "https://" + clean
        scheme = "https"
    elif scheme not in ("http", "https"):
        return None, (
            "Refused: VYUK's browser only opens http:// and "
            "https:// pages. Local files are read with the file "
            "tools instead, which enforce the protected-path "
            "rules — nothing was opened."
        )
    else:
        rest = match.group(2)
        if rest.startswith("//"):
            clean = scheme + ":" + rest
        elif rest.startswith("/"):
            return None, (
                "Refused: that address has no site name in it - "
                "nothing was opened.")
        else:
            clean = scheme + "://" + rest
    authority = clean.split("://", 1)[1].split("/", 1)[0] \
        .split("?", 1)[0].split("#", 1)[0]
    if "@" in authority:
        return None, (
            "Refused: that address carries a username or "
            "password inside it, which would end up in page "
            "reports - nothing was opened. Open the site "
            "without them and sign in there.")
    if not authority or authority.startswith(":"):
        return None, (
            "Refused: that address has no site name in it - "
            "nothing was opened.")
    return clean, None


def _scam_hash_warning(url: str) -> str | None:
    """v5.66 (MN-6): local-hash scam consult for a navigated URL.

    Consults core/scam_guard ONLY when the user has placed a
    local hash set at data/scam_hashes.txt (one SHA-256 hex digest
    per line; the file never ships). Absent file, missing module, or
    any consult error -> None, i.e. no change to the result. A
    match returns a warning string; navigation is NEVER blocked by
    this consult (warn-only by design — a block ruling would be a
    separate owner decision).
    """
    try:
        from .. import scam_guard as _sg  # Phase 3 D2a: scam_guard stays flat in core/
    except Exception:  # noqa: BLE001 — consult is best-effort
        return None
    path = Path(__file__).resolve().parent.parent.parent / "data" / "scam_hashes.txt"  # Phase 3 D2a: one level deeper in core/desktop/
    if not path.is_file():
        return None
    try:
        bad = _sg.load_local_hash_set(str(path))
        verdict = _sg.check_url(url, known_bad_hashes=bad)
    except Exception:  # noqa: BLE001 — consult is best-effort
        return None
    if verdict.get("verdict") == "match":
        return (
            "Warning: this URL matches a hash in your local scam "
            "list (data/scam_hashes.txt). The page was still opened — "
            "check it carefully before entering anything."
        )
    return None


def _impl_goto(url: str) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    if url is not None and not isinstance(url, str):
        return "browser_control 'goto' needs a url as text."
    clean = (url or "").strip()
    if not clean:
        return "browser_control 'goto' needs a url."
    # v5.46 programme item 8 (C4): the scheme allowlist lives in
    # _goto_target — a refusal returns before _active_page /
    # page.goto, so a refused URL is never navigated to.
    clean, refusal = _goto_target(clean)
    if refusal is not None:
        return refusal
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        before_url = page.url
    except Exception:  # noqa: BLE001
        before_url = None
    try:
        # v5.53 (F5): the page counts as opened at
        # DOMContentLoaded, not at the full load event — heavy
        # pages (YouTube-class) used to ride `load` all the way
        # to the 20 s cap and report a working navigation as
        # "didn't work". The 4 s settle below still applies.
        response = page.goto(clean, timeout=_GOTO_TIMEOUT_MS,
                             wait_until="domcontentloaded")
    except Exception as e:  # noqa: BLE001
        if "download is starting" in str(e).lower():
            return (
                f"That address started a download instead of "
                f"opening a page ({clean}) - I can't see "
                "Chrome's download shelf, so I can't confirm "
                "it finished; check the downloads list in "
                "Chrome.")
        if _looks_like_timeout(e):
            # The budget expired with the navigation still
            # under way — Playwright does not cancel it, the
            # page goes on loading. A soft result, in the same
            # family as _submit's nav class: still loading,
            # connection alive, nothing reset.
            try:
                now_url = page.url
            except Exception:  # noqa: BLE001
                now_url = None
            if before_url is not None and now_url == before_url \
                    and now_url != clean:
                return (
                    f"Couldn't reach {clean} — it didn't load "
                    f"within {_GOTO_TIMEOUT_MS // 1000}s and the "
                    f"tab is still on {_page_label(page)}. The "
                    "connection is fine; the page itself is slow "
                    "or unreachable. Ask me to try again, or to "
                    "read the page I'm on."
                )
            return (
                f"Still loading {clean} — the page didn't "
                f"finish within {_GOTO_TIMEOUT_MS // 1000}s, "
                "but the navigation is under way and the "
                "connection is fine. Ask me to wait, or to "
                "read the page."
            )
        return f"Browser action failed: couldn't open {clean} ({_short(e)})."
    # Tier 5 C-M6: surface the unsettled state — the navigation
    # committed but the page is still loading, so the "Opened"
    # report must not read as settled. (`is False`: a seam that
    # returns None reads as unknown, not unsettled.)
    still_loading = "" if _settle(page) is not False else (
        " The page is still loading, so what I read from it right "
        "now may be from the half-loaded page — ask me to wait, or to read it again.")
    # v5.66 (MN-6): local-hash scam consult, warn-only, default-off
    # (no data/scam_hashes.txt -> byte-identical result).
    _scam_note = _scam_hash_warning(clean)
    verify_note = ""
    try:
        status = getattr(response, "status", None)
    except Exception:
        status = None
    if isinstance(status, int) and not isinstance(status, bool) \
            and status >= 400:
        verify_note += (
            f" The site answered HTTP {status}, so this may "
            "be an error page rather than the page asked for.")
    try:
        want_host = (urlparse(clean).hostname or "").lower()
        got_host = (urlparse(page.url or "").hostname or "").lower()
    except Exception:
        want_host = got_host = ""
    if want_host and got_host and want_host != got_host:
        verify_note += (
            f" It redirected from {want_host} to {got_host}.")
    if _scam_note:
        return (f"Opened {_page_label(page)}. {_scam_note}"
                f"{verify_note}{still_loading}")
    return f"Opened {_page_label(page)}.{verify_note}{still_loading}"


def _impl_history(action: str) -> str:
    if action not in ("back", "forward", "reload"):
        return (
            "browser_control history needs 'back', 'forward' or "
            "'reload' — nothing was done.")
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        before_url = page.url
    except Exception:  # noqa: BLE001
        before_url = None
    try:
        # v5.53 (F5): DOMContentLoaded, as in _impl_goto — a
        # reload of a heavy page is a refresh once it commits,
        # not once every last resource lands.
        if action == "back":
            landed = page.go_back(timeout=_GOTO_TIMEOUT_MS,
                                  wait_until="domcontentloaded")
        elif action == "forward":
            landed = page.go_forward(timeout=_GOTO_TIMEOUT_MS,
                                     wait_until="domcontentloaded")
        else:
            landed = page.reload(timeout=_GOTO_TIMEOUT_MS,
                                 wait_until="domcontentloaded")
    except Exception as e:  # noqa: BLE001
        if _looks_like_timeout(e):
            try:
                now_url = page.url
            except Exception:  # noqa: BLE001
                now_url = None
            if action != "reload" and before_url is not None \
                    and now_url == before_url:
                return (
                    f"Couldn't go {action} — the page didn't "
                    f"load within {_GOTO_TIMEOUT_MS // 1000}s and "
                    f"the tab is still on {_page_label(page)}. "
                    "The connection is fine. Ask me to try "
                    "again, or to read the page I'm on."
                )
            return (
                f"Went {action} — the page is still loading "
                f"(it didn't finish within "
                f"{_GOTO_TIMEOUT_MS // 1000}s), and the "
                "connection is fine. Ask me to wait, or to "
                "read the page."
            )
        return f"Browser action failed: '{action}' didn't work ({_short(e)})."
    if action in ("back", "forward") and landed is None:
        where = "earlier" if action == "back" else "later"
        return (
            f"There's no {where} page in this tab's history, so "
            f"I stayed on {_page_label(page)}.")
    # Tier 5 C-M6: surface the unsettled state (see _impl_goto).
    # (`is False`: a seam that returns None reads as unknown.)
    still_loading = "" if _settle(page) is not False else (
        " The page is still loading, so what I read from it right "
        "now may be from the half-loaded page.")
    return f"Went {action}. Now on {_page_label(page)}.{still_loading}"


def _impl_new_tab(url: str) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    if url is not None and not isinstance(url, str):
        return "browser_control 'new_tab' needs a url as text."
    if (url or "").strip():
        _target, refusal = _goto_target(url.strip())
        if refusal is not None:
            return refusal + " No new tab was opened."
    try:
        page = _new_context_page()
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't open a new tab ({_short(e)})."
    if (url or "").strip():
        result = _impl_goto(url)
        if result.startswith(("Refused:", "Browser action failed",
                              "Couldn't reach", "No tab is open")):
            try:
                page.close()
            except Exception:  # noqa: BLE001
                return f"Opened a new tab, but it is still blank. {result}"
            _set_active_page(None)
            _active_page()
            return f"{result} The blank new tab was closed again."
        return f"Opened a new tab. {result}"
    return "Opened a new blank tab."


def _safe_context_pages():
    try:
        return list(_context_pages())
    except Exception:  # noqa: BLE001
        return None


def _impl_close_tab() -> str:
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — nothing to close, and no
        # conjured tab to close instead.
        return "No tab is open — there's nothing to close."
    label = _page_label(page)
    try:
        page.close()
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't close the tab ({_short(e)})."
    _set_active_page(None)
    remaining = [p for p in (_safe_context_pages() or [])
                 if _page_live(p)]
    if remaining:
        # Tier 5 C-M4: the new active tab is the one in front
        # (focus/visibility), not the last-created one — Chrome
        # activates a neighbour on close, and that neighbour is
        # the visible tab. When none can be identified (Chrome
        # minimised), track nothing and say so.
        front = _focused_live_page(remaining)
        if front is not None:
            _set_active_page(front)
            return f"Closed tab {label}. Now on {_page_label(front)}."
        return (
            f"Closed tab {label}. I couldn't tell which tab Chrome "
            "put in front — switch to the tab you mean and I'll pick it up."
        )
    # Tier 5 C-M5: that was the last tab — no blank tab is opened
    # to replace it. The user asked to close a tab, not to have a
    # new one conjured.
    return f"Closed tab {label}. That was the last one — no tabs are open now."


def _impl_switch_tab(tab_index) -> str:
    # Tier 5 C-L49: switch by tab IDENTITY (part of the URL or
    # title) first, with an index fallback that re-lists first.
    # The old code took a bare int index — tabs reorder on any
    # open/close, so a stale index named the wrong tab. The
    # list is always re-read here, so an index is at least the
    # CURRENT list's index; an identity match is preferred
    # because it survives reordering entirely.
    if (msg := _need_connection()) is not None:
        return msg
    if isinstance(tab_index, bool) or isinstance(tab_index, float):
        return ("switch_tab needs a tab index as a whole number, "
                "or part of its URL/title.")
    pages = _safe_context_pages()
    if pages is None:
        return ("Browser action failed: I couldn't read the tab "
                "list — the browser session may have closed. "
                "Ask me to check the connection.")
    pages = [p for p in pages if _page_live(p)]
    if not pages:
        return "No tabs are open — nothing to switch to."
    # -1 is the dispatch default: no tab was named at all.
    if tab_index is None or tab_index == -1:
        return "switch_tab needs a tab — an index (see list_tabs) or part of its URL/title."
    label = str(tab_index).strip()
    if label:
        # A plain integer (or a numeric string) is an index into
        # the FRESH list; anything else is an identity match.
        digits = label.lstrip("+-")
        is_index = digits.isascii() and digits.isdigit()
        index = int(label) if is_index and len(digits) <= 9 else -1
        if is_index and len(digits) > 9:
            return (
                f"There's no tab {label[:20]} - {len(pages)} "
                "tab(s) are open. Use action 'list_tabs' to "
                "see them.")
        if is_index:
            if index < 0 or index >= len(pages):
                return (
                    f"There's no tab {index} — {len(pages)} tab(s) are open "
                    f"(indexes 0..{len(pages) - 1}). Use action 'list_tabs' to see them."
                )
            page = pages[index]
        else:
            needle = label.lower()
            def _haystack(p):
                try:
                    title = str(p.title() or "")
                except Exception:
                    title = ""
                try:
                    url = str(p.url or "")
                except Exception:
                    url = ""
                return (title + " " + url).lower()

            matches = [
                (i, p) for i, p in enumerate(pages)
                if needle in _haystack(p)
            ]
            shown_label = " ".join(label.split())[:80]
            if not matches:
                lines = [f"No tab matches '{shown_label}' — {len(pages)} tab(s) open:"]
                for i, p in enumerate(pages[:50]):
                    lines.append(f"{i}: {_page_label(p)}")
                if len(pages) > 50:
                    lines.append(f"…and {len(pages) - 50} more.")
                return "\n".join(lines)
            if len(matches) > 1:
                lines = [f"{len(matches)} tabs match '{shown_label}' — say which one:"]
                for i, p in matches[:50]:
                    lines.append(f"{i}: {_page_label(p)}")
                if len(matches) > 50:
                    lines.append(f"…and {len(matches) - 50} more.")
                return "\n".join(lines)
            page = matches[0][1]
    else:
        return "switch_tab needs a tab — an index (see list_tabs) or part of its URL/title."
    try:
        page.bring_to_front()
    except Exception as e:  # noqa: BLE001
        if not _page_live(page):
            _set_active_page(None)
            _active_page()
            return (
                "That tab closed before I could switch to it — "
                "ask me to list the tabs again.")
        _set_active_page(page)
        return (
            f"Switched my attention to tab: {_page_label(page)}. "
            f"I couldn't bring it to the front ({_short(e)}), so "
            "it may not be the tab on screen.")
    _set_active_page(page)
    # Report the full identity of the tab landed on, so a stale
    # index is visible in the receipt instead of silent.
    return f"Switched to tab: {_page_label(page)}."


def _impl_list_tabs() -> str:
    if (msg := _need_connection()) is not None:
        return msg
    pages = _safe_context_pages()
    if pages is None:
        return ("Browser action failed: I couldn't read the tab "
                "list — the browser session may have closed. "
                "Ask me to check the connection.")
    pages = [p for p in pages if _page_live(p)]
    active = _tracked_page()
    lines = [f"{len(pages)} tab(s) open:"]
    for i, p in enumerate(pages[:50]):
        marker = " <- active" if p is active else ""
        lines.append(f"{i}: {_page_label(p)}{marker}")
    if len(pages) > 50:
        lines.append(
            f"…and {len(pages) - 50} more tab(s) not listed — "
            "switch by part of a URL or title to reach them.")
    return "\n".join(lines)


def _impl_scroll(direction: str, amount: int) -> str:
    # v5.69.1 field fix (owner report: YouTube Shorts "can't scroll"):
    # window.scrollBy silently does nothing inside a snap container
    # (Shorts traps scroll in its own feed), yet the old code reported
    # "Scrolled down Npx" unconditionally — a success claim for a
    # no-op. Now: measure scrollY before/after, report honestly when
    # nothing moved, and for up/down try the arrow-key fallback (the
    # key Shorts itself listens for), verified by a URL change.
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    if direction is not None and not isinstance(direction, str):
        return "The scroll direction needs to be up, down, top or bottom."
    d = (direction or "down").strip().lower() or "down"
    if d not in ("up", "down", "top", "bottom"):
        return (
            "I can scroll up, down, to the top or to the bottom "
            "— I didn't scroll anywhere.")
    if isinstance(amount, bool) or isinstance(amount, float):
        return "The scroll amount needs to be a whole number of pixels (e.g. 600)."
    # Tier 5 C-L35: the amount parse used to run outside the
    # try — a non-numeric amount raised ValueError out of the
    # tool handler. Parse it here, with a plain-words refusal.
    try:
        px = max(50, min(int(amount or 600), 5000))
    except (TypeError, ValueError):
        return "The scroll amount needs to be a number of pixels (e.g. 600)."
    try:
        before_y = page.evaluate("() => window.scrollY")
        before_url = page.url
        if d == "top":
            page.evaluate("() => window.scrollTo(0, 0)")
        elif d == "bottom":
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        elif d == "up":
            page.evaluate(f"() => window.scrollBy(0, {-px})")
        else:
            page.evaluate(f"() => window.scrollBy(0, {px})")
        after_y = page.evaluate("() => window.scrollY")
        if after_y != before_y:
            if d == "top":
                return "Scrolled to the top of the page."
            if d == "bottom":
                return "Scrolled to the bottom of the page."
            if d == "up":
                return f"Scrolled up {px}px."
            return f"Scrolled down {px}px."
        # Nothing moved: the page traps scroll (snap container).
        # Arrow-key fallback for up/down only — a navigation key,
        # never text, so the password-field rule cannot bite — and
        # only when no login wall is showing.
        if d in ("up", "down") and _login_wall_result(page) is None:
            page.keyboard.press("ArrowUp" if d == "up" else "ArrowDown")
            if page.url != before_url:
                which = "previous" if d == "up" else "next"
                return (
                    "Moved to the "
                    + which
                    + " item — this page handles scrolling itself "
                    "(like a short-form feed), so I used the arrow "
                    "key instead. Now on "
                    + _page_label(page)
                    + "."
                )
        return (
            "The page didn't move when I scrolled it, and the arrow "
            "key didn't move it either — this page traps scrolling "
            "inside its own container (short-form feeds like YouTube "
            "Shorts do this). I'm still on " + _page_label(page) + "."
        )
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't scroll ({_short(e)})."


def _impl_wait(seconds: float) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    if isinstance(seconds, bool):
        return "The wait needs a number of seconds (up to 10)."
    try:
        value = float(seconds) if seconds is not None else 1.0
    except (TypeError, ValueError):
        return "The wait needs a number of seconds (up to 10)."
    if value != value or value in (float("inf"), float("-inf")):
        return "The wait needs a number of seconds (up to 10)."
    secs = max(0.0, min(value, 10.0))
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: waiting needs no tab — the wait still runs,
        # it just has no tab to report afterwards.
        try:
            time.sleep(secs)
        except Exception as e:  # noqa: BLE001
            return f"Browser action failed: wait interrupted ({_short(e)})."
        return f"Waited {secs:g}s. No tab is open right now."
    try:
        page.wait_for_timeout(int(secs * 1000))
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: wait interrupted ({_short(e)})."
    return f"Waited {secs:g}s. Still on {_page_label(page)}."


def _impl_screenshot(path: str) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    if path is not None and not isinstance(path, str):
        return "The screenshot path needs to be text."
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        from .. import capture_guard as _cg

        _title = ""
        try:
            _title = str(page.title() or "")
        except Exception:
            _title = ""
        _blocked = _cg.window_capture_block(title=_title) or \
            _cg.foreground_capture_block()
        if _blocked is not None:
            return _blocked
        _allowed, _why = _cg.ensure_capture_allowed("screenshot_save")
        if not _allowed:
            return _why
    except Exception as e:
        return f"Screenshot refused: the capture guard could not run ({e})."
    # Tier 5 C-L36: a model-supplied path used to be used as-is
    # (parents created) — it could clobber any file the user can
    # write. Screenshots go to the default Pictures location
    # only: a supplied path must resolve inside it, and must not
    # overwrite an existing file.
    pictures = Path.home() / "Pictures"
    if (path or "").strip():
        try:
            dest = Path(path).expanduser().resolve()
        except Exception:  # noqa: BLE001 — unresolvable path
            return f"That screenshot path couldn't be read: {path!r}."
        try:
            inside = dest.is_relative_to(pictures.resolve())
        except Exception:  # noqa: BLE001 — unresolvable Pictures
            inside = False
        if not inside:
            return (
                "Screenshots go to your Pictures folder — I won't "
                f"write outside it ({path!r} is not inside {pictures})."
            )
        if dest.exists():
            return (
                f"A file already exists at {dest} — I won't overwrite "
                "it. Give me a different file name."
            )
        if dest.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            return (
                "Screenshots are saved as .png — give me a file name "
                f"ending in .png, not {dest.suffix!r}."
            )
    else:
        dest = (
            pictures
            / f"nova_web_{time.strftime('%Y%m%d_%H%M%S')}.png"
        )
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(dest))
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't take a screenshot ({_short(e)})."
    return f"Screenshot of {_page_label(page)} saved to {dest}."
