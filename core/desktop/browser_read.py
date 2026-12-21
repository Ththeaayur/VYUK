"""browser_read concern extracted from core/browser.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/browser."""

import math
import re
from .. import injection  # Phase 3 D2a: injection stays flat in core/
from .browser_session import (_active_page, _need_connection, _page_label, _short, _NO_ACTIVE_PAGE)
from .browser_elements import (_ELEMENTS_CAP, _ELEMENT_JS_HELPERS, _COLLECT_ELEMENTS_JS, _TAG_REFS_JS, _SINGLE_ELEMENT_JS, _element_row, _frame_marker, _KIND_FILTERS, _take_snapshot, _snapshot_from_candidates, _base_locator, _scoped_locator, _element_identity, _probe_int, _PAGE_PROBE_JS, _page_probe, _change_sentence)


_FIELDS_JS = r"""
() => {
  const isVisible = (el) => {
    const r = el.getBoundingClientRect();
    if (!r || r.width <= 0 || r.height <= 0) return false;
    const cs = window.getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') {
      return false;
    }
    return true;
  };
  const all = document.querySelectorAll('button, input, select, textarea');
  const els = [];
  for (const el of all) {
    if (isVisible(el)) els.push(el);
  }
  const out = [];
  for (const el of els) {
    if (out.length >= 80) break;
    const tag = el.tagName.toLowerCase();
    const label = el.getAttribute('aria-label') || '';
    if (tag === 'input') {
      let d = `input[type=${el.getAttribute('type') || 'text'}]`;
      if (el.placeholder) d += ` placeholder='${String(el.placeholder).slice(0, 80)}'`;
      if (el.name) d += ` name='${String(el.name).slice(0, 80)}'`;
      if (label) d += ` label='${String(label).slice(0, 80)}'`;
      out.push(d);
    } else if (tag === 'button') {
      const t = (el.innerText || el.value || label || '').trim().slice(0, 60);
      out.push(`button: '${t}'`);
    } else if (tag === 'select') {
      out.push(`select name='${String(el.name || '').slice(0, 80)}' label='${String(label).slice(0, 80)}' options=${el.options.length}`);
    } else if (tag === 'textarea') {
      out.push(`textarea placeholder='${String(el.placeholder || '').slice(0, 80)}' name='${String(el.name || '').slice(0, 80)}'`);
    }
  }
  return {lines: out, total: els.length, capped: els.length > out.length};
}
"""


_LINKS_JS = r"""
() => {
  const all = document.querySelectorAll('a');
  const out = [];
  let textLinks = 0;
  for (const a of all) {
    const t = (a.innerText || '').trim();
    if (!t) continue;
    textLinks += 1;
    if (out.length < 200) out.push({t: t.slice(0, 80), h: String(a.href || '').slice(0, 500)});
  }
  return {links: out, text_links: textLinks, capped: textLinks > out.length};
}
"""


_EXTRACT_LIMITS_NOTE = (
    "Note: I read the page's main content area where one exists; "
    "navigation, sidebars and footers, content inside embedded "
    "frames (iframes) or shadow DOM, and anything that only loads "
    "when scrolled to isn't in this text."
)


def _flat(value, cap=300):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069"
                  r"\ufeff\x00-\x1f\x7f-\x9f]", " ", value)
    return " ".join(text.split())[:cap]


def _count(value, fallback):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    if not math.isfinite(value) or value < 0:
        return fallback
    return min(int(value), 1000000)


_SECRET_PARAM_SEGMENTS = frozenset({
    "token", "password", "passwd", "secret", "auth", "session",
    "code", "otp", "sig", "signature", "jwt", "csrf", "key",
    "credential", "credentials", "private", "bearer",
})


def _redact_href(value):
    href = _flat(value, 500)
    href = re.sub(r"(://)[^/@\s]+@", r"\1<redacted>@", href)
    def _param(match):
        name = match.group(2)
        segments = re.split(r"[-_]", name.lower())
        if any(seg in _SECRET_PARAM_SEGMENTS for seg in segments):
            return match.group(1) + name + "=<redacted>"
        return match.group(0)
    href = re.sub(r"([?&#;])([A-Za-z0-9_.-]+)=[^&#;\s]*",
                  _param, href)
    return href


def _page_text_usage(page) -> str:
    """'main' when _page_text(page) would use the main-content
    region, else 'body'. Performs the same probe _page_text makes,
    so callers can word their results honestly (audit B3). Costs one
    extra short-timeout probe per read — acceptable for the honesty
    it buys."""
    try:
        text = page.locator(
            'main, article, [role="main"]'
        ).first.inner_text(timeout=1500) or ""
        if text.strip():
            return "main"
    except Exception:  # noqa: BLE001
        pass
    return "body"


# Tier 5 C-L44: page-text extraction WITHOUT form-control
# values (see _page_text below). Clones the main region (or
# the body) and removes every form subtree before reading the
# text, so typed drafts never leave the page.
_PAGE_TEXT_EXCLUDING_FORMS_JS = """() => {
  const root = document.querySelector('main, article, [role="main"]')
    || document.body;
  if (!root) return {text: '', excluded: 0};
  const clone = root.cloneNode(true);
  const controls = clone.querySelectorAll(
    'textarea, select, input, [contenteditable]');
  const excluded = controls.length;
  controls.forEach(el => el.remove());
  return {text: clone.innerText || '', excluded: excluded};
}"""


def _page_text(page) -> str:
    try:
        text = page.evaluate(_PAGE_TEXT_EXCLUDING_FORMS_JS) or ""
    except Exception:
        return ""
    if isinstance(text, dict):
        excluded = _count(text.get("excluded"), 0)
        raw_text = text.get("text")
        text = raw_text if isinstance(raw_text, str) else ""
    else:
        excluded = 0
        text = text if isinstance(text, str) else ""
    if text.strip() and excluded:
        text = text.rstrip() + (
            "\n[typed text in %d form field(s) was left out]"
            % excluded)
    return text


def _fields_payload(page) -> tuple[list[str], int, bool]:
    """(lines, true_total, capped) for the page's form controls.

    Newer builds get the structured payload from _FIELDS_JS (with
    the page's true element count); a bare list (older shape) reads
    as its own length with capped unknown, treated as complete
    only when shorter than the collector's 80 cap. Malformed
    shapes read as no fields rather than inventing lines."""
    try:
        raw = page.evaluate(_FIELDS_JS)
    except Exception:
        return [], 0, False
    if isinstance(raw, dict):
        raw_lines = raw.get("lines")
        if not isinstance(raw_lines, list):
            return [], 0, False
        lines = [_flat(x, 300) for x in raw_lines[:80]
                 if isinstance(x, str)]
        total = max(len(lines), _count(raw.get("total"), len(lines)))
        capped = raw.get("capped") is True or total > len(lines)
        return lines, total, capped
    if not isinstance(raw, list):
        return [], 0, False
    lines = [_flat(x, 300) for x in raw[:80] if isinstance(x, str)]
    return lines, len(lines), len(raw) >= 80


def _field_lines(page, cap: int = 60) -> list[str]:
    lines, _total, _capped = _fields_payload(page)
    return lines[:cap]


def _impl_read_text() -> str:
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        text = _page_text(page)
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't read the page ({_short(e)})."
    try:
        page_title = _flat(page.title(), 300)
    except Exception:
        page_title = ""
    prefix = f"Title: {page_title}\n" if page_title else ""
    total = len(text)
    if not text.strip():
        return f"The page {_page_label(page)} has no readable text."
    # Honest accounting (audit B3): `total` is the length of the
    # text extracted from the page — NOT the page's full text. The
    # extraction may cover only the main content region, and never
    # crosses iframes / shadow DOM; say all of that instead of
    # presenting the extract's length as the page's total.
    region = (
        " (the page's main content area)" if _page_text_usage(page) == "main" else ""
    )
    # Injection defence (v5.3): the page's text is untrusted content —
    # it reaches the brain inside the envelope, and the FULL extract
    # is screened for the taint even though only the first 2,500
    # chars are shown. VYUK's own accounting trailer stays outside.
    injection.note_untrusted("web page", text)
    shown = text[:2500] if total > 2500 else text
    body = injection.wrap_untrusted("web page", prefix + shown)
    if total > 2500:
        return (
            body
            + f"\n… [truncated — showing the first 2,500 of {total:,} "
            f"characters I could read{region}. {_EXTRACT_LIMITS_NOTE}]"
        )
    return body + f"\n[{total:,} characters read{region}. {_EXTRACT_LIMITS_NOTE}]"


def _impl_read_find(query: str) -> str:
    if (msg := _need_connection()) is not None:
        return msg
    q = query.strip() if isinstance(query, str) else ""
    if not q:
        return "browser_read 'find' needs a query to look for."
    q = q[:200]
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        text = _page_text(page)
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't read the page ({_short(e)})."
    hits = [m.start() for m in re.finditer(re.escape(q), text, re.IGNORECASE)]
    if not hits:
        # The search ran over the extracted text only — "not in what
        # I could read" is the honest claim (audit B3); the words may
        # still live in a region the extraction never reaches.
        return (
            f"'{q}' doesn't appear in the text I could read from "
            f"{_page_label(page)}. {_EXTRACT_LIMITS_NOTE}"
        )
    snippets = []
    for i in hits[:5]:
        start = max(0, i - 60)
        end = min(len(text), i + len(q) + 60)
        snippet = " ".join(text[start:end].split())
        snippets.append(f"…{snippet}…")
    return (
        f"'{q}' appears {len(hits)} time(s) in the text I could "
        f"read from the page. First matches:\n"
        + injection.wrap_untrusted("web page", "\n".join(snippets))
    )


def _impl_read_links() -> str:
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    try:
        raw = page.evaluate(_LINKS_JS) or []
    except Exception as e:  # noqa: BLE001
        return f"Browser action failed: couldn't list links ({_short(e)})."
    if isinstance(raw, dict):
        raw_links = raw.get("links")
        links = raw_links if isinstance(raw_links, list) else []
        text_total = _count(raw.get("text_links"), len(links))
        capped = raw.get("capped") is True
    elif isinstance(raw, list):
        links = raw
        text_total = len(links)
        capped = len(links) >= 200
    else:
        links = []
        text_total = 0
        capped = False
    clean = []
    for item in links:
        if not isinstance(item, dict):
            continue
        text = _flat(item.get("t"), 120)
        href = _redact_href(item.get("h"))
        if text or href:
            clean.append((text, href))
    links = clean
    text_total = max(len(links), text_total)
    capped = capped or text_total > len(links)
    if not links:
        return f"No links with visible text on {_page_label(page)}."
    lines = [f"{text} \u2192 {href}" for text, href in links[:60]]
    # Cap honesty (audit B4): a capped collection is a floor, not a
    # total — "at least", never "of {the capped number}".
    if capped:
        note = (f" (showing {len(lines)} of at least {text_total} "
                f"\u2014 the list was capped)")
    elif len(links) > 60:
        note = f" (showing {len(lines)} of {len(links)})"
    else:
        note = ""
    return f"Links on the page{note}:\n" + injection.wrap_untrusted(
        "web page", "\n".join(lines))


def _impl_read_fields() -> str:
    if (msg := _need_connection()) is not None:
        return msg
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    all_lines, total, js_capped = _fields_payload(page)
    lines = all_lines[:60]
    if not lines:
        return (
            f"No buttons, inputs or other form controls found on "
            f"{_page_label(page)}."
        )
    # Cap honesty (audit B4): when the collector or the display cut
    # the list, the count is a floor with the page's true total —
    # never the shown count presented as the whole story.
    if js_capped or len(all_lines) > len(lines):
        count_txt = f"{len(lines)} shown of at least {total} on the page"
    else:
        count_txt = f"{len(lines)} shown"
    return (
        f"Interactive elements on {_page_label(page)} "
        f"({count_txt}):\n" + injection.wrap_untrusted(
            "web page", "\n".join(lines))
    )


def _impl_read_elements(query: str = "", filter: str = "") -> str:
    if (msg := _need_connection()) is not None:
        return msg
    f = (filter or "").strip().lower()
    if f and f != "all" and f not in _KIND_FILTERS:
        return (f"Unknown elements filter: '{filter}'. "
                "Use all, links, buttons or inputs.")
    page = _active_page()
    if page is None:
        # Tier 5 C-M5: no live tab — refuse instead of conjuring one.
        return _NO_ACTIVE_PAGE
    q = (query or "").strip()
    try:
        snap = _take_snapshot(page, q, f)
    except Exception as e:  # noqa: BLE001
        return (
            "Browser action failed: couldn't list the page's "
            f"elements ({_short(e)})."
        )
    shown = snap["shown"]
    total_all = snap["total_all"]
    total_filtered = snap["total_filtered"]
    label = _page_label(page)
    if total_all == 0:
        return f"No visible interactive elements on {label}."
    if q and total_filtered == 0:
        return (
            f"No visible interactive elements on {label} match "
            f"'{q}' ({total_all} interactive on the page in total)."
        )
    if f and f != "all" and total_filtered == 0:
        return (
            f"No visible {f} on {label} "
            f"({total_all} interactive on the page in total)."
        )
    rows = [
        _element_row(e["ref"], e["info"], e["marker"]) for e in shown
    ]
    if q:
        if total_filtered > len(rows):
            count_txt = (
                f"{len(rows)} shown of {total_filtered} matching "
                f"'{q}' ({total_all} interactive on the page)"
            )
        else:
            count_txt = (
                f"{len(rows)} matching '{q}' "
                f"({total_all} interactive on the page)"
            )
    elif total_all > len(rows):
        count_txt = f"{len(rows)} shown of {total_all}"
    else:
        count_txt = f"{len(rows)}"
    if f and f != "all":
        count_txt = f"{count_txt} — {f} only"
    # Screen content, enveloped exactly like the sibling reads
    # (text/links/fields): VYUK's header and footer stay outside.
    return (
        f"Interactive elements on {label} ({count_txt}):\n"
        + injection.wrap_untrusted("web page", "\n".join(rows))
        + "\nTo click one exactly, use browser_click with by='ref' "
        "and its e-number as the target."
    )
