"""browser_interact concern extracted from core/browser.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/browser."""

from urllib.parse import urlparse

from ..tool_outcome import Outcome
from .browser_session import (_ELEMENT_TIMEOUT_MS, _active_page, _need_connection, _page_label, _settle, _short, _NO_ACTIVE_PAGE)  # GAPS-18: narrowed to the 6 used names
from .browser_gates import (_DANGEROUS_CLICK_RE, _MATCH_SCAN_CAP, _DESTRUCTIVE_SUBMIT_RE, _FORM_INTENT_JS, _FOCUSED_FORM_INTENT_JS, _is_submit_key, _dangerous_click_verdict, _dangerous_submit_verdict, _uninspectable_submit_verdict, _raw_point_verdict, _classify_submit_intent, _submit_gate, _loc_visible, _narrow_visible, _LOGIN_WALL_JS, _login_wall_result, _field_sensitivity, _FOCUSED_SENSITIVE_JS)
from .browser_nav import (_looks_like_timeout, _goto_target, _scam_hash_warning, _impl_goto, _impl_history, _impl_new_tab, _impl_close_tab, _impl_switch_tab, _impl_list_tabs, _impl_scroll, _impl_wait, _impl_screenshot)
from .browser_elements import (_ELEMENTS_CAP, _ELEMENT_JS_HELPERS, _COLLECT_ELEMENTS_JS, _TAG_REFS_JS, _SINGLE_ELEMENT_JS, _element_row, _frame_marker, _KIND_FILTERS, _take_snapshot, _snapshot_from_candidates, _base_locator, _scoped_locator, _element_identity, _probe_int, _PAGE_PROBE_JS, _page_probe, _change_sentence)
from .browser_click import (_CLICK_VERBS, _CLICK_NOUNS, _act_on_element, _impl_click, _DESCRIBE_ELEMENT_JS, _FIND_REF_JS, _resolve_ref_handle, _impl_click_ref, _viewport_size, _POINT_AT_JS, _probe_point, _handle_tag, _CLIMB_INTERACTIVE_JS, _climb_handle, _RAW_POINT_VERBS, _RAW_POINT_NOUNS, _raw_point_click, _impl_click_point)


_YT_SEARCH_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")


_YT_CONSENT_TEXTS = ("Reject all",)


def _youtube_results_url(query: str) -> str:
    """The direct results URL for `query` (quote_plus encoding,
    the YTM rung's encoding for its search URL)."""
    from urllib.parse import quote_plus

    return ("https://www.youtube.com/results?search_query="
            + quote_plus((query or "").strip()))


def _is_youtube_page(page) -> bool:
    """True when *page* is currently on plain YouTube (not
    YouTube Music — that host already has its own rung)."""
    try:
        host = (urlparse(page.url or "").hostname or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return host in _YT_SEARCH_HOSTS


def _dismiss_youtube_consent() -> None:
    """Best-effort consent-dialog dismissal on the results page,
    the YTM rung's semantics with _impl_click in place of the
    public browser_click (this runs on the worker thread, so it
    must not re-enter _submit): try "Reject all" only and stop
    on a click that lands; any other outcome is ignored —
    absence is the common case, and a no-guess multi-match
    answer must never block the rung.

    Tier 5 C-L37: the old list also tried "Accept all" — when
    "Reject all" was absent, VYUK consented to tracking cookies
    on the user's behalf, silently. Only ever Reject; when
    Reject is absent the dialog is left alone.
    """
    for text in _YT_CONSENT_TEXTS:
        try:
            clicked = _impl_click(text, by="text", confirm=False)
        except Exception:  # noqa: BLE001 — dismissal is best-effort
            return
        if isinstance(clicked, str) and clicked.startswith("Clicked"):
            return


def _youtube_results_search(query: str) -> str:
    """The direct-URL rung itself (worker thread only). Gotos
    the results URL for `query`, dismisses consent best-effort,
    and returns a plain-words success — or, when the navigation
    itself fails, a plain-words failure. Only an "Opened"
    navigation counts as success (stricter than the YTM rung,
    which can verify itself by clicking a result afterwards;
    this rung has no second verification, so a still-loading
    page must not read as a searched page). Never clicks or
    fills a search box, never fabricates a result, and never
    falls back to a click after a failed navigation."""
    q = (query or "").strip()
    if not q:
        return "No search text to search YouTube for."
    opened = _impl_goto(_youtube_results_url(q))
    if not isinstance(opened, str) or not opened.startswith("Opened"):
        return (
            f"Couldn't open the YouTube results page for '{q}' "
            f"directly ({opened})."
        )
    _dismiss_youtube_consent()
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: the results page opened, but the tab was
        # closed before the label could be read — the search
        # itself succeeded, so report it without the tab label.
        return (
            f"Searched YouTube directly for '{q}' — opened the "
            "results page (the search box wasn't available, so I "
            "didn't click or type into it). The tab was closed before I could read it back."
        )
    if (wall := _login_wall_result(page)) is not None:
        return wall
    return (
        f"Searched YouTube directly for '{q}' — opened the "
        "results page (the search box wasn't available, so I "
        f"didn't click or type into it). Now on {_page_label(page)}."
    )


def _impl_type(target: str, text: str, by: str, submit: bool,
               confirm: bool = False) -> str | Outcome:
    if (msg := _need_connection()) is not None:
        return msg
    if target is not None and not isinstance(target, str):
        return "browser_type needs a target as text."
    if text is not None and not isinstance(text, str):
        return "browser_type needs the text to type as text."
    if by is not None and not isinstance(by, str):
        return "browser_type by needs to be label, placeholder or selector."
    if (by or "label").strip().lower() not in (
            "label", "placeholder", "selector", "css"):
        return ("browser_type by needs to be label, placeholder "
                "or selector - nothing was typed.")
    if text is not None and len(text) > 100000:
        return ("That text is over 100,000 characters - I won't "
                "fill a field with it in one go. Nothing was typed.")
    t = (target or "").strip()
    if not t:
        return "browser_type needs a target (the field's label, placeholder or selector)."
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    if (wall := _login_wall_result(page)) is not None:
        return wall  # v5.52 login-wall terminal state
    base, scope_frame = _scoped_locator(page, by, t)
    frame_note = " (inside an embedded frame)" if scope_frame else ""
    try:
        count = base.count()
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't search for '{t}' ({_short(e)})."
    if count == 0:
        miss = (
            f"I couldn't find a field matching '{t}' (by={by}) on "
            f"{_page_label(page)}. Use browser_read action 'fields' to "
            "see what's actually on the page."
        )
        # Plain-YouTube direct-results rung: the type carries the
        # query the click step never had, so a missing search box
        # on a YouTube page falls back to the results URL instead
        # of dying on the miss. Any other page, field or empty
        # text keeps the miss exactly as before.
        if _is_youtube_page(page) and "search" in t.lower() \
                and (text or "").strip():
            rung = _youtube_results_search(text)
            if rung.startswith("Searched YouTube directly"):
                return rung
            return miss + " Direct-results attempt: " + rung
        return miss
    loc = base.first
    # HARD RULE: never type into a password field.
    # Audit fix Batch 1 (WEB-03): an inspection failure is NOT
    # "not a password field" — if the first field's type cannot
    # be determined, filling it would be a guess, so refuse.
    try:
        input_type = (loc.get_attribute("type") or "").strip().lower()
    except Exception as e:  # noqa: BLE001
        return (
            f"I couldn't determine whether '{t}' is a password "
            f"field ({_short(e)}) — I won't fill it on a guess. "
            f"Give me a more specific label."
        )
    if input_type == "password":
        return (
            "That's a password field — passwords are yours to type, "
            "I won't. Everything else on the form I can fill for you."
        )
    sensitive, sensitive_err = _field_sensitivity(loc)
    if sensitive_err is not None:
        return (
            f"I couldn't determine whether '{t}' is a password, "
            f"one-time-code, PIN or payment field "
            f"({_short(sensitive_err)}) — I won't fill it on a "
            f"guess. Give me a more specific label."
        )
    if sensitive:
        return (
            f"That's a {sensitive} field — passwords, PINs, "
            "one-time codes and payment details are yours to "
            "type, I won't. Everything else on the form I can "
            "fill for you."
        )
    if count > 1:
        # Ambiguity handling (audit B7): the password rule judges
        # EVERY match, not just .first — if any match is a password
        # field, the label is ambiguous with a password field and
        # filling any of them on a guess is unsafe. And whatever is
        # filled gets disclosed (count + which field), the same
        # convention browser_click and uia_click_control use.
        # Audit fix Batch 1 (WEB-03): the old code inspected
        # only .first and nth(1) and degraded a get_attribute
        # exception to "" (fill anyway), so a password field at
        # index >= 2 — or an unreadable second match — was
        # filled. Now every match up to the click path's
        # _MATCH_SCAN_CAP is judged, an inspection failure on
        # ANY match refuses, and a count past the bound refuses
        # outright: the unchecked tail could hide a password
        # field, so there is no safe first field to fill.
        if count > _MATCH_SCAN_CAP:
            return (
                f"'{t}' matches {count} fields — more than the "
                f"{_MATCH_SCAN_CAP} I can check safely — I won't "
                f"fill any of them on a guess. Give me a more "
                f"specific label."
            )
        for _i in range(count):
            try:
                _ith_type = (base.nth(_i).get_attribute("type")
                             or "").strip().lower()
            except Exception as e:  # noqa: BLE001
                return (
                    f"'{t}' matches {count} fields and I couldn't "
                    f"determine the type of field {_i + 1} "
                    f"({_short(e)}) — I won't fill any of them on "
                    f"a guess. Give me a more specific label."
                )
            if _ith_type == "password":
                return (
                    f"'{t}' matches {count} fields and at least one of "
                    "them is a password field — I won't fill any of them "
                    "on a guess. Passwords are yours to type; for the "
                    "other field, give me a more specific label."
                )
            _ith_sensitive, _ith_err = _field_sensitivity(base.nth(_i))
            if _ith_err is not None:
                return (
                    f"'{t}' matches {count} fields and I couldn't "
                    f"determine whether field {_i + 1} is a password, "
                    f"one-time-code, PIN or payment field "
                    f"({_short(_ith_err)}) — I won't fill any of "
                    f"them on a guess. Give me a more specific label."
                )
            if _ith_sensitive:
                return (
                    f"'{t}' matches {count} fields and at least one "
                    f"of them is a {_ith_sensitive} field — I won't "
                    "fill any of them on a guess. Passwords, PINs, "
                    "one-time codes and payment details are yours "
                    "to type; for the other field, give me a more "
                    "specific label."
                )
        # Tier 5 C-M7: no-guess, like clicks — several VISIBLE
        # matches is a question, not a first-match fill with a
        # disclosure note. Narrow to the visible ones first; one
        # visible match fills that one, several ask.
        visible, scanned, stopped_early = _narrow_visible(base, count)
        if len(visible) > 1:
            rows = _snapshot_from_candidates(page, visible,
                                             frame=scope_frame)
            if stopped_early:
                head = (
                    f"'{t}' matches {count} fields; I checked the "
                    f"first {scanned} and {len(visible)} of those are "
                    "visible — I won't guess which one you mean:"
                )
            else:
                head = (
                    f"'{t}' matches {count} fields and "
                    f"{len(visible)} are visible — I won't guess "
                    "which one you mean:"
                )
            return (
                head + "\n" + "\n".join(rows)
                + "\nGive me a more specific label for the field you mean."
            )
        if len(visible) == 1:
            loc = visible[0]
        else:
            if stopped_early:
                return (
                    f"'{t}' matches {count} fields, but none of the "
                    f"first {scanned} I checked are visible — they may "
                    "be inside a closed menu; open it first, or use "
                    "browser_read action 'fields' to see what's fillable "
                    "right now."
                )
            return (
                f"'{t}' matches {count} fields, but none are visible "
                "— they may be inside a closed menu; open it first, or "
                "use browser_read action 'fields' to see what's fillable "
                "right now."
            )
    try:
        loc.scroll_into_view_if_needed(timeout=_ELEMENT_TIMEOUT_MS)
        loc.fill(text, timeout=_ELEMENT_TIMEOUT_MS)
    except Exception as e:  # noqa: BLE001
        miss = (
            f"Browser action failed: couldn't type into '{t}' "
            f"({_short(e)})."
        )
        # Same direct-results rung as the count==0 branch: a
        # field found but unfillable (e.g. under a consent
        # overlay) on a YouTube search box is the same failure
        # shape — the results URL does not need the box.
        if _is_youtube_page(page) and "search" in t.lower() \
                and (text or "").strip():
            rung = _youtube_results_search(text)
            if rung.startswith("Searched YouTube directly"):
                return rung
            return miss + " Direct-results attempt: " + rung
        return miss
    # R1b: read the field value back — loc.fill() succeeding does
    # not prove the text landed. A mismatch is reported at once
    # (nothing downstream may claim the fill); an unreadable
    # field marks every success line below honestly unverified.
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    try:
        _back = loc.input_value(timeout=_ELEMENT_TIMEOUT_MS)
    except Exception as exc:  # noqa: BLE001 — unreadable field
        _back = None
        _back_err = exc
    else:
        _back_err = None
    if _back is not None and _back != text:
        shown_back = " ".join(str(_back).split())[:80]
        return (f"Filled '{t}' but it reads back as '{shown_back}', "
                "not the typed text — the fill did not land as typed.")
    _fill_evidence = ("field reads back the typed text"
                      if _back is not None else
                      "the field value could not be read back: %s"
                      % _back_err)

    def _mark(msg):
        if _back is not None:
            return _outcome.verified(msg, _fill_evidence)
        return _outcome.unverified(msg, _fill_evidence)

    which = _element_identity(loc)
    many = ""
    if count > 1:
        # Tier 5 C-M7: the fill above reached this point only when
        # exactly one match was visible — say that, not "the
        # first" (the first match is no longer what gets filled).
        many = (f" ({count} fields matched, only one visible — "
                "I filled that one")
        if which:
            many += f": {which[:80]}"
        many += ")"
    if submit:
        # Audit fix Batch 1 (WEB-02): Enter is a submit, not a
        # harmless navigation key — the form's intent is gated
        # BEFORE dispatch (dangerous -> confirm-first, unknown
        # form -> confirm-first, unknown form + payment/
        # destructive page signals -> refuse). A refusal here
        # still reports the fill honestly: the text IS in the
        # field, it is only the submit that did not happen.
        gate = _submit_gate(page, "browser_type", f"submit '{t}'",
                            confirm, loc=loc, submit_requested=True)
        if gate is not None:
            return _mark(f"{gate} The text is filled in '{t}'{many}"
                         f"{frame_note} but was not submitted.")
        try:
            page.keyboard.press("Enter")
        except Exception as e:  # noqa: BLE001
            # Audit fix Batch 1 (WEB-04): never claim the press
            # on its failure path — report the fill and the
            # failed dispatch separately, in the same honest
            # shape _impl_press already uses one function away.
            return _mark(f"Filled '{t}'{many}{frame_note} but Enter "
                         f"did not go through ({_short(e)}) — the form "
                         "was NOT submitted; the text is in the field "
                         "and you can submit it yourself or ask again.")
        # Tier 5 C-M6: surface the unsettled state — the Enter
        # went through but the page is still loading, so the
        # "Now on" label may be from the half-loaded page.
        # (`is False`: a seam returning None reads as unknown.)
        settled = _settle(page)
        still_loading = "" if settled is not False else (
            " The page is still loading.")
        return _mark(f"Filled '{t}'{many}{frame_note} and pressed Enter. Now on {_page_label(page)}.{still_loading}")
    return _mark(f"Filled '{t}'{many}{frame_note}.")


def _select_options(loc) -> list[str]:
    """The visible option labels of a <select> element (best effort)."""
    try:
        opts = loc.evaluate(
            "el => Array.from(el.options || []).map(o => o.text)"
        )
        return [str(o) for o in (opts or [])]
    except Exception:  # noqa: BLE001
        return []


def _impl_select(target: str, value: str, by: str) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    if target is not None and not isinstance(target, str):
        return "browser_select needs a target as text."
    if value is not None and not isinstance(value, str):
        return "browser_select needs a value as text."
    if by is not None and not isinstance(by, str):
        return "browser_select by needs to be label or selector."
    if (by or "label").strip().lower() not in (
            "label", "selector", "css"):
        return ("browser_select by needs to be label or "
                "selector - nothing was selected.")
    t = (target or "").strip()
    v = (value or "").strip()
    if not t or not v:
        return "browser_select needs both a target (the dropdown) and a value to choose."
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    if (wall := _login_wall_result(page)) is not None:
        return wall  # v5.52 login-wall terminal state
    base, scope_frame = _scoped_locator(page, by, t)
    frame_note = " (inside an embedded frame)" if scope_frame else ""
    try:
        count = base.count()
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't search for '{t}' ({_short(e)})."
    if count == 0:
        return (
            f"I couldn't find a dropdown matching '{t}' (by={by}) on "
            f"{_page_label(page)}."
        )
    # Tier 5 C-M7: no-guess, like clicks — several VISIBLE
    # matches is a question, not a first-match select. Narrow to
    # the visible ones first; one visible match selects that one.
    visible, scanned, stopped_early = _narrow_visible(base, count)
    if len(visible) > 1:
        rows = _snapshot_from_candidates(page, visible,
                                         frame=scope_frame)
        if stopped_early:
            head = (
                f"'{t}' matches {count} dropdowns; I checked the "
                f"first {scanned} and {len(visible)} of those are "
                "visible — I won't guess which one you mean:"
            )
        else:
            head = (
                f"'{t}' matches {count} dropdowns and "
                f"{len(visible)} are visible — I won't guess "
                "which one you mean:"
            )
        return (
            head + "\n" + "\n".join(rows)
            + "\nGive me a more specific label for the dropdown you mean."
        )
    if len(visible) == 1:
        loc = visible[0]
    else:
        if stopped_early:
            return (
                f"'{t}' matches {count} dropdowns, but none of the "
                f"first {scanned} I checked are visible — they may "
                "be inside a closed menu; open it first, or use "
                "browser_read action 'fields' to see what's selectable "
                "right now."
            )
        return (
            f"'{t}' matches {count} dropdowns, but none are visible "
            "— they may be inside a closed menu; open it first, or "
            "use browser_read action 'fields' to see what's selectable "
            "right now."
        )
    # Structural check FIRST (audit B8): "that element isn't a
    # dropdown" and "'v' isn't one of its options" are different
    # problems with different remedies — never let the option error
    # speak for a structural one. select_option on a non-<select>
    # raises, and the old code reported exactly that as a missing
    # option. When the tag can't be determined, fall through and
    # let the attempts (and their errors) speak.
    try:
        tag = str(loc.evaluate("el => (el.tagName || '').toLowerCase()") or "")
    except Exception:  # noqa: BLE001
        tag = ""
    if tag and tag != "select":
        kind = f"<{tag}>" if tag else "element"
        return (
            f"'{t}' isn't a native dropdown — the element it matched "
            f"is a {kind}, not a <select>. Custom dropdown widgets "
            "need browser_click on the control, then browser_click "
            "on the option."
        )
    option_rows = []
    try:
        raw_rows = loc.evaluate(
            "el => Array.from(el.options || []).map(o => "
            "[o.value, o.text, !!o.disabled, !!o.selected])")
        if isinstance(raw_rows, list):
            option_rows = [r for r in raw_rows
                           if isinstance(r, (list, tuple))
                           and len(r) >= 4]
    except Exception:
        option_rows = []
    by_value = [r for r in option_rows if str(r[0]) == v]
    by_label = [r for r in option_rows
                if str(r[1]).strip() == v]
    if by_value and by_label and by_value[0] is not by_label[0] \
            and str(by_value[0][1]).strip() != str(by_label[0][1]).strip():
        return (
            f"'{v}' is ambiguous in '{t}': it is the value of "
            f"'{' '.join(str(by_value[0][1]).split())[:60]}' and "
            f"the visible label of another option - I won't "
            "guess which one you mean. Name the visible label "
            "exactly.")
    matched = by_value or by_label
    if matched and matched[0][2] is True:
        return (
            f"'{v}' is a disabled option in '{t}' - it cannot "
            "be chosen, so nothing was selected.")
    chosen = None
    try:
        if by_label and not by_value:
            loc.select_option(label=v, timeout=_ELEMENT_TIMEOUT_MS)
        else:
            loc.select_option(value=v, timeout=_ELEMENT_TIMEOUT_MS)
        chosen = v
    except Exception:
        try:
            loc.select_option(label=v, timeout=_ELEMENT_TIMEOUT_MS)
            chosen = v
        except Exception as e:  # noqa: BLE001
            options = _select_options(loc)
            if options:
                shown = ", ".join(options[:15])
                extra = (
                    f" … and {len(options) - 15} more"
                    if len(options) > 15 else ""
                )
                return (
                    f"Browser action failed: '{v}' isn't an option "
                    f"in '{t}'. The options are: {shown}{extra}."
                )
            return (
                f"Browser action failed: '{v}' isn't an option in '{t}' "
                f"({_short(e)})."
            )
    selected_texts = []
    try:
        raw_selected = loc.evaluate(
            "el => Array.from(el.selectedOptions || [])"
            ".map(o => o.text)")
        if isinstance(raw_selected, list):
            selected_texts = [
                " ".join(str(x).split())[:80]
                for x in raw_selected if str(x).strip()]
    except Exception:
        selected_texts = []
    if selected_texts:
        if len(selected_texts) > 1:
            return (
                f"Selected '{selected_texts[0]}' in '{t}'"
                f"{frame_note}; it now has "
                f"{len(selected_texts)} options selected: "
                + ", ".join(selected_texts[:10]) + ".")
        return f"Selected '{selected_texts[0]}' in '{t}'{frame_note}."
    return (
        f"Chose '{chosen}' in '{t}'{frame_note}, but the "
        "dropdown's selection could not be read back, so I "
        "can't confirm it stuck.")


_FOCUSED_PASSWORD_JS = (
    "() => { const el = document.activeElement; return !!el && "
    "el.tagName === 'INPUT' && "
    "(el.getAttribute('type') || '').toLowerCase() === 'password'; }"
)


def _press_delivers_text(key: str) -> bool:
    """True when a Playwright press would put text into the focused
    field: a single printable character, a Shift+character combo, the
    Space key, or Ctrl/Cmd+V (paste). Navigation and editing keys
    (Enter, Tab, arrows, Escape, Backspace…) never deliver text."""
    k = (key or "").strip()
    if len(k) == 1:
        return True
    parts = [p.strip() for p in k.split("+") if p.strip()]
    if not parts:
        return False
    base = parts[-1]
    mods = {p.lower() for p in parts[:-1]}
    if mods & {"control", "ctrl", "alt", "meta", "cmd", "command"}:
        return base.lower() == "v"
    if len(base) == 1:
        return True  # e.g. "Shift+a"
    if base.lower() == "insert" and "shift" in mods:
        return True
    return base.lower() == "space"


def _impl_press(key: str, confirm: bool = False) -> str | Outcome:
    if (msg := _need_connection()) is not None:
        return msg
    if key is not None and not isinstance(key, str):
        return "browser_press needs a key as text (e.g. Enter, Tab, Escape, ctrl+a)."
    k = " ".join((key or "").split())[:60]
    if not k:
        return "browser_press needs a key (e.g. Enter, Tab, Escape, ctrl+a)."
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    if (wall := _login_wall_result(page)) is not None:
        return wall  # v5.52 login-wall terminal state
    if _press_delivers_text(k) or _is_submit_key(k):
        try:
            focused_raw = page.evaluate(_FOCUSED_SENSITIVE_JS)
        except Exception:
            if _press_delivers_text(k):
                return (
                    "I couldn't check which field is focused, so I won't "
                    "send a text-producing key blind. Click the field you "
                    "mean first, then ask again."
                )
            focused_raw = ""
        focused_kind = ""
        if isinstance(focused_raw, str):
            focused_kind = focused_raw.strip()
        elif focused_raw is True:
            focused_kind = "password"
        if focused_kind and _press_delivers_text(k):
            return (
                f"A {focused_kind} field is focused - passwords, "
                "PINs, one-time codes and payment details are "
                "yours to type, and I won't send keystrokes into "
                "it. Navigation keys like Tab and Escape still work."
            )
        if focused_kind and _is_submit_key(k):
            gate = _dangerous_submit_verdict(
                "browser_press", f"press '{k}'",
                f"a focused {focused_kind} field", confirm)
            if gate is not None:
                return gate
    if _is_submit_key(k):
        # Audit fix Batch 1 (WEB-02): Enter is a submit, not a
        # harmless navigation key — the focused element's owning
        # form is gated BEFORE dispatch, on the same fork as
        # browser_type submit (dangerous -> confirm-first,
        # uninspectable -> confirm-first, uninspectable +
        # payment/destructive page signals -> refuse). Tab,
        # Escape, arrows and text keys never reach this gate.
        gate = _submit_gate(page, "browser_press", f"press '{k}'",
                            confirm, focused=True)
        if gate is not None:
            return gate
    try:
        page.keyboard.press(k)
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't press '{k}' ({_short(e)})."
    # Tier 5 C-M6: surface the unsettled state — the key was
    # dispatched but the page is still loading, so the "Now on"
    # label may be from the half-loaded page.
    settled = _settle(page)
    still_loading = "" if settled is not False else (
        " The page is still loading.")
    # R1b: the key was dispatched; the label below is the page
    # identity after the press, not proof the key acted in the
    # focused field — mark it honestly unverified.
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    return _outcome.unverified(
        "Pressed %s. Now on %s.%s (Key dispatched; whether it acted "
        "in the focused field was not confirmed.)"
        % (k, _page_label(page), still_loading),
        "no field-level read-back exists for a dispatched browser key")
