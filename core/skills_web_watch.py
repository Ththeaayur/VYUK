"""
Web skills VI for VYUK (Phase 2 §4): watch a price, say what
changed on a page, read a page aloud, batch-check links, estimate
a download's finish, review site permissions, census the open
tabs and decode a QR code from an image.

Same rules as the other packs: plain functions returning
human-readable strings; handlers never raise and never fake a
result. Page fetches reuse the Web II pack's proxy-aware fetch
(core/skills_web_research._fetch, at most 10 seconds, byte caps disclosed)
and state files live in the same data folder, beside page_watch's.
Read/write split: page_change_summary, read_page_aloud,
link_health_check, download_eta, site_permissions_review,
tab_census and qr_decode_image only look (page_change_summary
keeps a headline snapshot of its own — never full page bodies);
price_watch keeps a small watch list.

Deliberately NOT here: reachability of one page is
website_status, the deep single-link inspection is sniff_link /
link_unshorten, THAT a page changed is page_watch (this pack says
WHAT changed), and tab control is browser_control (this pack only
counts and lists).

Wiring: the parent (core/funnel/tools_registry.py) calls register_all(registry) —
this module never touches the registry singleton itself.
"""


# INTENTIONAL: the old module's namespace carried these stdlib imports;
# re-exported so the facade's dir() matches the old module exactly
# (files3/files2 leaked-import lesson, plan §2 P2 dir-diff-empty bar).
import difflib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from . import senses
from . import skills_web_research as _web5
from .config import DATA_DIR


# INTENTIONAL: every moved name re-exported with identity, so the
# facade's namespace is the old module's namespace (plan §2 P2).
from .skills_web6_helpers import (_UA, _TIMEOUT, _PAGE_CAP, _LINK_CAP, _READ_CAP, _PRICE_FILE, _SNAP_FILE, _fetch, _normalise_url, _size_words, _SKIP_TAGS, _BLOCK_TAGS, _PageText, _parse_page, _visible_text, _headline_lines)
from .skills_web6_watch import (_PRICE_BEFORE, _PRICE_AFTER, _first_price, _price_path, _load_prices, _save_prices, _check_one_price, price_watch, _snap_path, _load_snaps, _save_snaps, page_change_summary, read_page_aloud, _StopRedirect, _probe, link_health_check)
from .skills_web6_local import (_PARTIAL_SUFFIXES, _downloads_dir, download_eta, _PERM_LABELS, _profile_pref_files, site_permissions_review, _tab_rows, tab_census, qr_decode_image)


# ---------------------------------------------------------------------------
# Registration — the pack's catalogue (core/funnel/tools_registry.py wires this in)
# ---------------------------------------------------------------------------


def register_all(registry) -> None:
    """Register every Web III pack tool on a ToolRegistry-like object."""
    registry.register(
        name="price_watch",
        description="Watch a product page's price. action 'add' saves the page (with a target price if one is given), 'check' fetches it now and reports the first price found in its visible text — and whether that's at or under the target — 'list' shows the saved watches, 'remove' drops one. A page that hides prices behind a login or scripts honestly comes back 'no price found'. Watches live in VYUK's data folder.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["add", "check", "list", "remove"],
                           "description": "add (save a watch), check (default; fetch and compare), list, or remove"},
                "url": {"type": "string",
                        "description": "The product page (not needed for action 'list')"},
                "target_price": {"type": "number",
                                 "description": "The price at or under which it's a deal (optional, for 'add')"},
            },
            "required": [],
        },
        handler=price_watch,
    )
    registry.register(
        name="page_change_summary",
        description="Say what changed on a page since the last check, in plain words: fetches the page, compares its headline lines with the saved snapshot, lists the new and removed lines, then saves the new snapshot. The first check on a page just saves the snapshot. Works alongside page_watch, which only notices THAT a page changed; snapshots live in VYUK's data folder.",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string",
                        "description": "The page to check for changes, e.g. 'https://example.com/news'"},
            },
            "required": ["url"],
        },
        handler=page_change_summary,
    )
    registry.register(
        name="read_page_aloud",
        description="Fetch a web page and return its article text ready to be read aloud: the title and word count, then the main text with menus, ads and scripts stripped out. Long articles stop at a paragraph boundary with an honest note about how much was left unread; max_words stops the reading early, at about that many words. Use when the user asks to have a page, article or blog post read to them. Read-only.",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string",
                        "description": "The page to read, e.g. 'https://example.com/article'"},
                "max_words": {"type": "integer",
                              "description": "Optional: stop after about this many words (0 = read the whole page, default)"},
            },
            "required": ["url"],
        },
        handler=read_page_aloud,
    )
    registry.register(
        name="link_health_check",
        description="Check a batch of links (up to 15, separated by commas or semicolons) and report each in plain words: alive with its status, redirecting (and where it finally lands), or dead with the reason — closing with alive / redirecting / dead totals. Each link gets at most 8 seconds. Use when the user pastes several links and asks which still work. Read-only.",
        parameters={
            "type": "object",
            "properties": {
                "urls": {"type": "string",
                         "description": "The links to check, separated by commas or semicolons"},
            },
            "required": ["urls"],
        },
        handler=link_health_check,
    )
    registry.register(
        name="download_eta",
        description="Look in the Downloads folder for a download still in progress (a .part, .crdownload or similar partial file), watch it for a couple of seconds, and report its size and how fast it's growing in plain words — with a finish estimate only when the total size is actually knowable. Says honestly when nothing is downloading or no progress can be measured. Read-only.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=download_eta,
    )
    registry.register(
        name="site_permissions_review",
        description="List which websites the browser has been allowed to use the camera, microphone, location or notifications for, by reading the Chrome/Edge profile settings files. Strictly read-only — the profiles are never written to. Use when the user asks which sites can reach their camera or mic, or wants a privacy review of browser permissions.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=site_permissions_review,
    )
    registry.register(
        name="tab_census",
        description="Count and list the open browser tabs through VYUK's connection to your real Chrome, grouping tabs that show the same page ('7 tabs, 3 on the same page'). Needs the browser connected first (attach to your Chrome); says so honestly when it isn't. Use when the user asks how many tabs they have open or what is open where. Read-only.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=tab_census,
    )
    registry.register(
        name="qr_decode_image",
        description="Read a QR code from an image file and report exactly what it says — a link or plain text. Uses OpenCV when it is installed on this PC; when it isn't, or no code in the image can be read, it says so honestly and never guesses at a code's contents. Use when the user points at a screenshot or photo and asks what its QR code says. Read-only.",
        parameters={
            "type": "object",
            "properties": {
                "image_path": {"type": "string",
                               "description": "Path to the image file holding the QR code, e.g. '~/Pictures/code.png'"},
            },
            "required": ["image_path"],
        },
        handler=qr_decode_image,
    )
    registry.register(
        name="watch",
        description="Watch for something and get told once when it happens: 'tell me if my notes file changes', 'tell me when that flight gets cheaper than 8000', 'tell me when she replies', 'tell me when the download finishes'. A watch is a record, a check, and ONE alert per episode — it re-arms only when the condition clears. Quiet hours are 10 pm–8 am (firings are held for the morning, unless the watch is urgent). A watch never acts — it only alerts. Use when the user asks to be told when something happens, what they are watching, or to stop/mute a watch.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "description": "One of: 'add' (create a watch), 'list' (show your watches), 'status' (states of your watches), 'remove' (stop a watch), 'mute' (silence a watch), 'unmute'"},
                "kind": {"type": "string",
                         "description": "For 'add': one of 'file_changed', 'price_below', 'page_changed', 'download_done', 'battery_low', 'back_online', 'reply_from'"},
                "target": {"type": "string",
                           "description": "For 'add': the file path (file_changed), the download filename or 'any' (download_done), or the person (reply_from). For 'remove'/'mute'/'unmute': which watch, by name"},
                "url": {"type": "string",
                        "description": "For 'add' with price_below/page_changed: the page to watch"},
                "price": {"type": "number",
                          "description": "For 'add' with price_below: the price at or under which it fires"},
                "person": {"type": "string",
                           "description": "For 'add' with reply_from: who to watch for a reply from"},
                "channel": {"type": "string",
                            "description": "For 'add' with reply_from: 'email' or 'whatsapp'"},
                "urgent": {"type": "boolean",
                           "description": "For 'add': true when the watch should fire even in quiet hours"},
                "match": {"type": "string",
                          "description": "For 'list'/'status'/'remove'/'mute'/'unmute': which watch, by name or 'all'"},
            },
            "required": ["action"],
        },
        handler=_tool_watch,
    )


# ---------------------------------------------------------------------------
# Phase 16 (16b) — Watching and alerting.
#
# A watch is a record, a check, and ONE alert per episode. The two
# halves that never met: the engine notices the machine (Watchers
# in core/watchers.py) and the page watches above that nothing ever
# checked (price_watch / page_change_summary, on-demand only).
# This section is the meeting point: the store (data/watches.json),
# a creator that refuses a condition it cannot check, an evaluator
# the engine tick calls, and the `watch` funnel tool.
#
# Design (plan §2c D1–D8):
# - Record: {id, kind, condition fields, state, created,
#   last_fired, fire_count, muted, quiet_until, last_value,
#   baseline, held, next_web_check}. Atomic save, scheduler idiom.
# - Two rhythms: cheap local kinds (file mtime, download, battery,
#   network) on the 30 s engine tick; web kinds (price, page,
#   email reply) on a slow 15-minute poll, at most ONE web check
#   per tick — a flight page polled every 30 s is how a user gets
#   rate-limited.
# - One alert per firing, re-arm on clear (the episode rule copied
#   from the engine). A file that keeps changing re-arms only after
#   1 hour with no change; a price re-arms when it rises above
#   target. A firing is recorded (state "fired", fire_count,
#   last_fired) even when the alert itself is held or muted — and
#   a failed delivery (the _emit suppression/quiet gate returning
#   False) leaves the watch fired-but-unalerted, so the next poll
#   retries while the condition still holds.
# - Quiet hours 22:00–08:00 (R-16-2): a non-urgent firing inside
#   them is HELD and delivered once at 08:00 as a digest; an
#   urgent watch fires through and says so at creation. Per-watch
#   mute records the firing, never alerts.
# - Reply watches: email evaluates through the Gmail read path
#   (Phase 14, landed — search by sender since creation); a reply
#   watch READS messages, so creation + firing write one
#   audit-chain line each (Phase 18 ledger). WhatsApp has no read
#   path, so its watches register as waiting_on_phase14 and
#   evaluate NOTHING — no mailbox or chat is ever polled without
#   a read path.
# - A watch never acts: it alerts; booking, buying or replying is
#   a new voice command with its own confirm gate.
# ---------------------------------------------------------------------------

_WATCHES_FILE = "watches.json"
_WATCH_KINDS = ("file_changed", "price_below", "page_changed",
                "download_done", "battery_low", "back_online",
                "reply_from")
_WEB_POLL_SECONDS = 15 * 60
_FILE_REARM_SECONDS = 60 * 60
_QUIET_START_HOUR = 22
_QUIET_END_HOUR = 8
_BATTERY_LOW_PERCENT = 20
_DOWNLOAD_MIN_AGE_SECONDS = 10
_DOWNLOAD_TEMP_SUFFIXES = (".crdownload", ".part", ".tmp",
                           ".download", ".partial")


def _watches_path(data_dir=None) -> Path:
    from .config import DATA_DIR as _DD

    return Path(str(data_dir or _DD)) / _WATCHES_FILE


def _load_watch_store(data_dir=None) -> dict:
    try:
        raw = json.loads(_watches_path(data_dir).read_text(
            encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("watches"),
                                                list):
            return {"watches": raw["watches"],
                    "digest_date": raw.get("digest_date")}
    except Exception:  # noqa: BLE001 — missing/corrupt: no watches
        pass
    return {"watches": [], "digest_date": None}


def _save_watch_store(store: dict, data_dir=None) -> bool:
    try:
        path = _watches_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(store, fh, indent=1)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    except Exception:  # noqa: BLE001 — a failed save reports False
        return False


def _iso(moment) -> str:
    return moment.isoformat(timespec="seconds")


def _parse_iso(value):
    try:
        return datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None


def _in_quiet_hours(now) -> bool:
    return now.hour >= _QUIET_START_HOUR or now.hour < _QUIET_END_HOUR


def _describe_watch(watch: dict) -> str:
    kind = watch.get("kind", "")
    target = str(watch.get("target") or watch.get("url") or "")
    if kind == "file_changed":
        return "the %s file watch" % os.path.basename(target)
    if kind == "price_below":
        return "the price watch on %s" % target
    if kind == "page_changed":
        return "the page watch on %s" % target
    if kind == "download_done":
        return "the download watch for %s" % target
    if kind == "battery_low":
        return "the battery watch"
    if kind == "back_online":
        return "the back-online watch"
    if kind == "reply_from":
        return "the reply watch for %s" % target
    return "the %s watch" % kind


def _check_price_once(url: str):
    """(ok, full_url, amount, display, error) — the
    _check_one_price fetch + first-price parse, machine-readable
    instead of a sentence. Same fetch path, same parse."""
    full, host = _normalise_url(url)
    if not host:
        return False, "", None, None, "Give me a page address."
    body, _resp, err = _fetch(full, _PAGE_CAP)
    if body is None:
        return False, full, None, None, \
            "Couldn't fetch %s — %s." % (full, err)
    text = _visible_text(body.decode("utf-8", errors="replace"))
    found = _first_price(text)
    if found is None:
        return False, full, None, None, \
            ("I can't watch that page — no price found on %s. The "
             "page may show prices only after a login, or draw them "
             "with scripts I can't run. I haven't saved the watch — "
             "a watch that can never fire isn't saved." % full)
    amount, display = found
    return True, full, amount, display, None


def _check_page_once(url: str):
    """(ok, full_url, lines, title, error) — fetch + headline
    lines. Does NOT save a snapshot: the watch record owns its
    baseline, so this never fights page_change_summary's store."""
    full, host = _normalise_url(url)
    if not host:
        return False, "", None, None, "Give me a page address."
    body, _resp, err = _fetch(full, _PAGE_CAP)
    if body is None:
        return False, full, None, None, \
            "Couldn't fetch %s — %s." % (full, err)
    title, lines = _headline_lines(
        body.decode("utf-8", errors="replace"))
    return True, full, lines, title, None


def _check_mail_once(email: str, since_date: str):
    """(replied|None, error) — a message from `email` in the inbox
    since `since_date` (YYYY/MM/DD), through the same listing
    search_email uses. None means the check itself failed (no
    service, no scope, incomplete listing) — never "no reply"."""
    from . import google_services_gmail as _gmail

    svc, failure = _gmail._service_or_failure("gmail", "your mail")
    if svc is None:
        return None, failure
    scope = _gmail._read_scope_failure(
        _gmail.GMAIL_READONLY_SCOPE, "searching")
    if scope is not None:
        return None, scope
    try:
        listing = _gmail._list_messages(
            svc, "from:%s after:%s" % (email, since_date), 1)
    except Exception as exc:  # noqa: BLE001 — a failed search is
        return None, "Couldn't search your mail just now (%s)." % exc
    if not listing.get("complete", True):
        return None, ("Couldn't search your mail just now (the "
                      "listing was incomplete).")
    return bool(listing.get("messages")), None


def _email_for_person(person: str, contacts_loader=None):
    """The email address for a person from the contact-card store,
    or None. Name match is by contact identity (case and
    unicode form folded); the address must validate. Two
    different addresses on file is ambiguity, not a coin
    flip: None, so the caller asks instead of watching the
    wrong mailbox."""
    from .skills_admin_helpers import email_from_detail, person_key

    if not person_key(person):
        return None
    try:
        if contacts_loader is not None:
            entries = contacts_loader()
        else:
            from .skills_admin_schedules import _load_contacts

            entries = [(str(e.get("person") or ""),
                        str(e.get("detail") or ""))
                       for e in _load_contacts()[0]]
    except Exception:  # noqa: BLE001 — no contacts: no email
        return None
    found = {}
    for person_name, detail in entries:
        if person_key(person_name) != person_key(person):
            continue
        address = email_from_detail(detail)
        if address:
            found.setdefault(address.casefold(), address)
    if len(found) != 1:
        return None
    return next(iter(found.values()))


def _ledger_watch(action: str, watch: dict) -> None:
    """One audit-chain line for a watch that READS messages
    (plan §2c): creation + firing only, never per poll. Best
    effort — a broken ledger never breaks the watch."""
    try:
        from . import audit as _audit

        _audit.write_record(
            "watch",
            {"action": action, "kind": watch.get("kind"),
             "channel": watch.get("channel"),
             "person": watch.get("target")},
            gate="free", kind="privacy")
    except Exception:  # noqa: BLE001 — ledger best-effort only
        pass


def create_watch(kind: str = "", target: str = "", url: str = "",
                 price=None, person: str = "", channel: str = "",
                 urgent=False, *, data_dir=None, contacts_loader=None,
                 now=None):
    """Create a watch. Returns (watch|None, message). A condition
    that cannot be checked is refused at creation with the
    reason — a watch that can never fire is not saved — except a
    WhatsApp reply watch, which registers as waiting_on_phase14
    by design (plan §2c D8) and says so."""
    now = now or datetime.now()
    kind = (kind or "").strip().lower()
    if kind not in _WATCH_KINDS:
        return None, (
            "I can watch for: a file changing, a price dropping "
            "below a target, a page changing, a download finishing, "
            "the battery running low, the network coming back, or a "
            "reply. Tell me which one.")
    urgent = bool(urgent) if not isinstance(urgent, str) else \
        urgent.strip().lower() in ("true", "yes", "1")
    watch: dict = {
        "id": "w-" + uuid.uuid4().hex[:8],
        "kind": kind, "target": "", "url": "", "price": None,
        "channel": "", "email": "", "urgent": urgent,
        "state": "armed", "created": _iso(now),
        "last_checked": None, "last_fired": None, "fire_count": 0,
        "alerted": False, "muted": False, "quiet_until": None,
        "last_value": {}, "baseline": {}, "held": None,
        "next_web_check": None, "cannot_reason": None,
        "last_change_at": None,
    }
    message = ""
    if kind == "file_changed":
        path = os.path.expanduser((target or "").strip())
        if not path:
            return None, "Tell me which file to watch."
        if not os.path.exists(path):
            return None, ("I can't watch %s — it isn't there."
                          % path)
        try:
            stat = os.stat(path)
        except OSError as exc:
            return None, "I can't watch %s (%s)." % (path, exc)
        snapshot = {"mtime": stat.st_mtime, "size": stat.st_size}
        watch["target"] = path
        watch["last_value"] = dict(snapshot)
        watch["baseline"] = dict(snapshot)
        watch["last_change_at"] = _iso(now)
        message = ("Watching %s — I'll tell you once if it changes, "
                   "and not again until it's been quiet for an hour."
                   % os.path.basename(path))
    elif kind == "price_below":
        try:
            target_price = float(price)
        except (TypeError, ValueError):
            return None, ("Tell me the price that counts as cheaper "
                          "— 'cheaper than ₹8,000', for example.")
        if target_price <= 0:
            return None, "The target price has to be more than zero."
        ok, full, amount, display, error = _check_price_once(url)
        if not ok:
            return None, (error + " I haven't saved the watch — a "
                          "watch that can never fire isn't saved.")
        watch["url"] = full
        watch["target"] = full
        watch["price"] = target_price
        watch["last_value"] = {"price": amount, "display": display}
        watch["next_web_check"] = _iso(now + timedelta(
            seconds=_WEB_POLL_SECONDS))
        below = " It's already at %s — below your target — so I'll " \
            "tell you on the next check." % display \
            if amount <= target_price else ""
        message = ("Watching %s — I'll check every 15 minutes and "
                   "tell you once if it drops to ₹%s or below. "
                   "Right now it's at %s.%s"
                   % (full, "{:,.0f}".format(target_price), display,
                      below))
    elif kind == "page_changed":
        ok, full, lines, title, error = _check_page_once(url)
        if not ok:
            return None, (error + " I haven't saved the watch — a "
                          "watch that can never fire isn't saved.")
        watch["url"] = full
        watch["target"] = full
        watch["last_value"] = {"lines": lines, "title": title}
        watch["baseline"] = {"lines": list(lines)}
        watch["next_web_check"] = _iso(now + timedelta(
            seconds=_WEB_POLL_SECONDS))
        message = ("Watching %s — I'll check every 15 minutes and "
                   "tell you once when its headlines change."
                   % full)
    elif kind == "download_done":
        name = (target or "").strip() or "any"
        watch["target"] = name
        watch["last_value"] = {"files": {}}
        message = ("Watching for your download%s to finish — I'll "
                   "tell you once when it's done."
                   % (" of %s" % name if name != "any" else ""))
    elif kind == "battery_low":
        watch["target"] = "battery"
        message = ("Watching the battery — I'll tell you once when "
                   "it drops to 20% or below while unplugged.")
    elif kind == "back_online":
        watch["target"] = "network"
        message = ("Watching the network — I'll tell you once when "
                   "it comes back after an outage.")
    elif kind == "reply_from":
        who = (person or target or "").strip()
        if not who:
            return None, "Tell me who to watch for a reply from."
        chan = (channel or "email").strip().lower()
        if chan not in ("email", "whatsapp"):
            return None, ("I can watch for replies by email or "
                          "WhatsApp — which one?")
        watch["target"] = who
        watch["channel"] = chan
        if chan == "whatsapp":
            # D8: registered, not faked — no read path exists, so
            # the watch waits visibly and evaluates nothing.
            watch["state"] = "waiting_on_phase14"
            message = ("I've noted it — I'll watch for a WhatsApp "
                       "reply from %s, but I can't start yet: "
                       "reading WhatsApp lands with Phase 14, and "
                       "until then I won't poll anything. I'll start "
                       "watching the moment it does." % who)
        else:
            email = _email_for_person(who, contacts_loader)
            if not email:
                return None, ("I can't watch for a reply from %s — "
                              "I don't have an email address for "
                              "them. What's their email? I need it "
                              "to know whose reply to watch for."
                              % who)
            watch["email"] = email
            watch["next_web_check"] = _iso(now + timedelta(
                seconds=_WEB_POLL_SECONDS))
            message = ("Watching for an email reply from %s — I'll "
                       "check every 15 minutes and tell you once "
                       "when one arrives." % who)
    if urgent:
        message += (" This one is urgent, so it will fire even in "
                    "quiet hours (10 pm–8 am).")
    else:
        message += (" Quiet hours are 10 pm–8 am — if it fires then, "
                    "I'll hold it for the morning.")
    store = _load_watch_store(data_dir)
    store["watches"].append(watch)
    if not _save_watch_store(store, data_dir):
        return None, "I couldn't save the watch — the store wouldn't write."
    if kind == "reply_from":
        _ledger_watch("created", watch)
    return watch, message


def _has_live_partial(name: str, snapshot: dict) -> bool:
    """The engine's N6 rule, mirrored: True when the snapshot
    still holds a live partial sibling for `name`."""
    for other in snapshot:
        if other == name:
            continue
        low = other.lower()
        for suffix in _DOWNLOAD_TEMP_SUFFIXES:
            if low.endswith(suffix) and \
                    other[:len(other) - len(suffix)] == name:
                return True
    return False


def _evaluate(watch: dict, now, probes=None, mail_checker=None):
    """One condition check. Returns (condition, message, error):
    condition True/False, or None when the check itself failed
    (error names why — never "no"). Mutates the watch's
    last_value bookkeeping (the latest observed state); the
    BASELINE moves only when poll_watches fires. Never raises."""
    kind = watch.get("kind", "")
    try:
        if kind == "file_changed":
            path = str(watch.get("target") or "")
            try:
                stat = os.stat(path)
            except OSError:
                return None, None, \
                    "the file %s is gone" % os.path.basename(path)
            current = {"mtime": stat.st_mtime, "size": stat.st_size}
            if current != watch.get("last_value") or {}:
                watch["last_change_at"] = _iso(now)
            watch["last_value"] = current
            changed = current != (watch.get("baseline") or {})
            return changed, \
                ("your %s changed" % os.path.basename(path)) \
                if changed else None, None
        if kind == "price_below":
            ok, _full, amount, display, error = _check_price_once(
                str(watch.get("url") or ""))
            if not ok:
                return None, None, error
            watch["last_value"] = {"price": amount, "display": display}
            target = float(watch.get("price") or 0)
            below = amount <= target
            return below, \
                ("%s is at %s — at or under your target of ₹%s"
                 % (watch.get("url") or "", display,
                    "{:,.0f}".format(target))) if below else None, None
        if kind == "page_changed":
            ok, _full, lines, title, error = _check_page_once(
                str(watch.get("url") or ""))
            if not ok:
                return None, None, error
            baseline = (watch.get("baseline") or {}).get("lines") or []
            changed = list(lines) != list(baseline)
            if list(lines) != list(
                    (watch.get("last_value") or {}).get("lines") or []):
                watch["last_change_at"] = _iso(now)
            watch["last_value"] = {"lines": list(lines),
                                   "title": title}
            if not changed:
                return False, None, None
            added = [ln for ln in lines if ln not in baseline][:2]
            detail = "; ".join("new: %s" % ln for ln in added)
            return True, \
                ("%s changed%s"
                 % (watch.get("url") or "",
                    (" — " + detail) if detail else "")), None
        if kind == "download_done":
            if probes is None:
                return None, None, \
                    "the downloads probe isn't available"
            current = probes("downloads")
            if current is None:
                return None, None, \
                    "the downloads folder couldn't be read"
            current = dict(current)
            target = str(watch.get("target") or "any")
            files = (watch.get("last_value") or {}).get("files") or {}
            names = [target] if target != "any" else sorted(current)
            done_name = None
            for name in names:
                if target != "any" and name not in current:
                    continue
                if name.lower().endswith(_DOWNLOAD_TEMP_SUFFIXES):
                    continue
                size = current.get(name)
                if size is None or size <= 0:
                    continue
                state = files.get(name) or {}
                first_seen = _parse_iso(state.get("first_seen"))
                if first_seen is None:
                    files[name] = {"size": size,
                                   "since": _iso(now),
                                   "first_seen": _iso(now)}
                    continue
                since = _parse_iso(state.get("since")) or first_seen
                if size != state.get("size"):
                    files[name] = {"size": size, "since": _iso(now),
                                   "first_seen": _iso(first_seen)}
                    continue
                if _has_live_partial(name, current):
                    continue
                if (now - first_seen).total_seconds() < \
                        _DOWNLOAD_MIN_AGE_SECONDS:
                    continue
                done_name = name
                break
            watch["last_value"] = {"files": files}
            if done_name is None:
                return False, None, None
            return True, \
                ("your download of %s finished" % done_name), None
        if kind == "battery_low":
            if probes is None:
                return None, None, "the battery probe isn't available"
            reading = probes("battery")
            if not reading:
                return None, None, \
                    "no battery reading (desktop, or probe down)"
            percent = int(reading[0])
            charging = bool(reading[1])
            low = percent <= _BATTERY_LOW_PERCENT and not charging
            return low, \
                ("Battery's at %d%% and not charging." % percent) \
                if low else None, None
        if kind == "back_online":
            if probes is None:
                return None, None, "the network probe isn't available"
            reachable = probes("network")
            if reachable is None:
                return None, None, "the network probe failed"
            was_down = bool((watch.get("last_value") or {}).get(
                "was_down", False))
            if not reachable:
                watch["last_value"] = {"was_down": True}
                return False, None, None
            watch["last_value"] = {"was_down": False}
            if was_down:
                return True, "You're back online.", None
            return False, None, None
        if kind == "reply_from":
            checker = mail_checker or _check_mail_once
            since = _parse_iso(watch.get("created")) or now
            replied, error = checker(
                str(watch.get("email") or ""),
                since.strftime("%Y/%m/%d"))
            if replied is None:
                return None, None, error or "the mail check failed"
            if replied:
                return True, \
                    ("You have a reply from %s."
                     % watch.get("target")), None
            return False, None, None
    except Exception as exc:  # noqa: BLE001 — a failed check is
        return None, None, "the check failed (%s)" % exc
    return None, None, "unknown watch kind %s" % kind


def poll_watches(now, *, data_dir=None, probes=None,
                 mail_checker=None):
    """One poll of every watch. Returns {"alerts", "notices",
    "digest", "checked"}: alerts are (id, message) pairs to
    deliver now; notices are one-time state transitions
    (cannot-evaluate in/out); digest is the list of held
    quiet-hours messages ready for the morning digest (the
    caller emits ONE digest event, then calls
    mark_digest_delivered). A failed delivery leaves the watch
    fired-but-unalerted, so the next poll retries while the
    condition still holds. Never raises."""
    out = {"alerts": [], "notices": [], "digest": None, "checked": 0}
    try:
        store = _load_watch_store(data_dir)
        watches = store.get("watches") or []
        changed = False
        web_checked = False
        for watch in watches:
            state = watch.get("state", "armed")
            if state in ("waiting_on_phase14", "needs_email"):
                continue
            kind = watch.get("kind", "")
            # Web kinds: slow poll only, at most one per poll.
            if kind in ("price_below", "page_changed", "reply_from"):
                nxt = _parse_iso(watch.get("next_web_check"))
                if nxt is not None and now < nxt:
                    continue
                if web_checked:
                    continue
                web_checked = True
            out["checked"] += 1
            condition, message, error = _evaluate(
                watch, now, probes=probes, mail_checker=mail_checker)
            watch["last_checked"] = _iso(now)
            # _evaluate mutates bookkeeping on every check
            # (last_value, last_change_at, next_web_check) — persist
            # it even when nothing fires. Without this the
            # file/page quiet-hour clock reset on every poll (the
            # re-arm could never elapse) and a web watch's
            # next_web_check was lost, so it re-checked at once.
            changed = True
            if kind in ("price_below", "page_changed", "reply_from"):
                watch["next_web_check"] = _iso(
                    now + timedelta(seconds=_WEB_POLL_SECONDS))
            if error is not None:
                if state != "cannot_evaluate":
                    watch["state"] = "cannot_evaluate"
                    watch["cannot_reason"] = error
                    out["notices"].append((watch["id"],
                        "I can't check %s right now — %s. I'll keep "
                        "trying." % (_describe_watch(watch), error)))
                changed = True
                continue
            if state == "cannot_evaluate":
                watch["state"] = "armed"
                watch["cannot_reason"] = None
                out["notices"].append((watch["id"],
                    "%s can be checked again."
                    % _describe_watch(watch).capitalize()))
                state = "armed"
            muted = bool(watch.get("muted"))
            quiet_until = _parse_iso(watch.get("quiet_until"))
            if quiet_until is not None and now < quiet_until:
                muted = True
            if condition is True:
                if state == "armed" or \
                        (state == "fired" and not watch.get("alerted")):
                    if state == "armed":
                        watch["state"] = "fired"
                        watch["fire_count"] = int(
                            watch.get("fire_count") or 0) + 1
                        watch["last_fired"] = _iso(now)
                        watch["alerted"] = False
                        # The baseline does NOT move here: moving it
                        # would clear the condition at once, and the
                        # next change would re-fire immediately —
                        # the episode rule (§2e step 2) says
                        # silence until re-arm. It moves only at
                        # re-arm, below.
                        if kind == "reply_from":
                            _ledger_watch("fired", watch)
                    if muted:
                        # Recorded, never alerted.
                        watch["alerted"] = True
                    elif _in_quiet_hours(now) and not watch.get("urgent"):
                        watch["state"] = "held"
                        watch["held"] = {"message": message,
                                         "at": _iso(now)}
                    else:
                        out["alerts"].append((watch["id"], message))
                        watch["alerted"] = True
                    changed = True
                elif state == "fired" and kind in (
                        "file_changed", "page_changed"):
                    # Still in the episode, but a long quiet stretch
                    # re-arms: the baseline moves to the current
                    # snapshot, so only a NEW change fires next —
                    # re-arming while the condition is still true
                    # must not re-alert for the old change. (A page
                    # that keeps changing never clears on its own,
                    # so it takes the file's 1-hour quiet rule.)
                    last_change = _parse_iso(
                        watch.get("last_change_at"))
                    if last_change is not None and \
                            (now - last_change).total_seconds() > \
                            _FILE_REARM_SECONDS:
                        watch["state"] = "armed"
                        watch["alerted"] = False
                        watch["held"] = None
                        watch["baseline"] = dict(
                            watch.get("last_value") or {})
                        changed = True
            elif condition is False:
                if state in ("fired", "held"):
                    watch["state"] = "armed"
                    watch["alerted"] = False
                    watch["held"] = None
                    changed = True
        # Morning digest: held alerts, once per day at/after 08:00.
        held = [w for w in watches if w.get("state") == "held"
                and w.get("held")]
        if held and now.hour >= _QUIET_END_HOUR:
            today = now.date().isoformat()
            if store.get("digest_date") != today:
                out["digest"] = [str(w["held"]["message"])
                                 for w in held]
        if changed:
            _save_watch_store(store, data_dir)
        return out
    except Exception:  # noqa: BLE001 — a failed poll alerts nothing
        return out


def mark_digest_delivered(date_str: str, *, data_dir=None) -> None:
    """The morning digest went out: held watches become fired
    (last_fired is the time they actually fired, not the digest
    time) and today is marked digested. Never raises."""
    try:
        store = _load_watch_store(data_dir)
        changed = False
        for watch in store.get("watches") or []:
            if watch.get("state") == "held" and watch.get("held"):
                watch["state"] = "fired"
                watch["alerted"] = True
                watch["last_fired"] = str(
                    watch["held"].get("at") or watch.get("last_fired"))
                watch["held"] = None
                changed = True
        store["digest_date"] = date_str
        if changed:
            _save_watch_store(store, data_dir)
        else:
            _save_watch_store(store, data_dir)
    except Exception:  # noqa: BLE001 — digest marking never breaks
        pass


def _match_watches(watches, matcher: str):
    """Watches matching an id or a substring of target/url/person
    (case-insensitive). \"all\" matches everything."""
    text = (matcher or "").strip().lower()
    if text == "all":
        return list(watches)
    if not text:
        return []
    out = []
    for watch in watches:
        hay = " ".join((str(watch.get("id") or ""),
                        str(watch.get("target") or ""),
                        str(watch.get("url") or ""))).lower()
        if text in hay:
            out.append(watch)
    return out


def list_watches_sentence(*, data_dir=None, matcher: str = "") -> str:
    """\"What am I watching?\" — every watch with its state."""
    store = _load_watch_store(data_dir)
    watches = _match_watches(store.get("watches") or [], matcher) \
        if matcher else (store.get("watches") or [])
    if not watches:
        return "You're not watching anything right now."
    lines = []
    for watch in watches:
        state = watch.get("state", "armed")
        if state == "waiting_on_phase14":
            state_text = "waiting — can't watch yet"
        elif state == "cannot_evaluate":
            state_text = "can't be checked (%s)" % (
                watch.get("cannot_reason") or "unknown reason")
        else:
            state_text = state
        if watch.get("muted"):
            state_text += ", muted"
        if watch.get("fire_count"):
            state_text += " (fired %d time%s)" % (
                watch["fire_count"],
                "" if watch["fire_count"] == 1 else "s")
        lines.append("- %s: %s" % (_describe_watch(watch), state_text))
    return "You're watching %d thing%s:\n%s" % (
        len(watches), "" if len(watches) == 1 else "s",
        "\n".join(lines))


def remove_watch(matcher: str, *, data_dir=None) -> str:
    """Remove one watch (by id or name) or all. Returns the
    sentence. \"all\" is destructive-adjacent — the funnel's T2
    gate asks first; this function just does it."""
    store = _load_watch_store(data_dir)
    watches = store.get("watches") or []
    if (matcher or "").strip().lower() == "all":
        count = len(watches)
        store["watches"] = []
        _save_watch_store(store, data_dir)
        return "Stopped watching everything (%d watch%s removed)." % (
            count, "" if count == 1 else "es")
    matched = _match_watches(watches, matcher)
    if not matched:
        return ("No watch matches '%s' — say 'what am I watching?' "
                "to see them." % matcher)
    if len(matched) > 1:
        names = ", ".join(_describe_watch(w) for w in matched)
        return ("That matches more than one watch (%s) — say which "
                "one." % names)
    watch = matched[0]
    store["watches"] = [w for w in watches if w is not watch]
    _save_watch_store(store, data_dir)
    return "Stopped %s." % _describe_watch(watch)


def mute_watch(matcher: str, *, data_dir=None,
               hours: float | None = None, now=None) -> str:
    """Mute one watch (still evaluates, records firings, never
    alerts). `hours` mutes for that long; without it, until
    unmuted."""
    now = now or datetime.now()
    store = _load_watch_store(data_dir)
    matched = _match_watches(store.get("watches") or [], matcher)
    if not matched:
        return ("No watch matches '%s' — say 'what am I watching?' "
                "to see them." % matcher)
    if len(matched) > 1:
        names = ", ".join(_describe_watch(w) for w in matched)
        return ("That matches more than one watch (%s) — say which "
                "one." % names)
    watch = matched[0]
    watch["muted"] = True
    if hours:
        watch["quiet_until"] = _iso(now + timedelta(hours=float(hours)))
    _save_watch_store(store, data_dir)
    return "%s muted%s — it still checks, it just won't alert." % (
        _describe_watch(watch).capitalize(),
        (" for %s hour(s)" % hours) if hours else "")


def unmute_watch(matcher: str, *, data_dir=None) -> str:
    """Unmute one watch."""
    store = _load_watch_store(data_dir)
    matched = _match_watches(store.get("watches") or [], matcher)
    if not matched:
        return ("No watch matches '%s' — say 'what am I watching?' "
                "to see them." % matcher)
    if len(matched) > 1:
        names = ", ".join(_describe_watch(w) for w in matched)
        return ("That matches more than one watch (%s) — say which "
                "one." % names)
    watch = matched[0]
    watch["muted"] = False
    watch["quiet_until"] = None
    _save_watch_store(store, data_dir)
    return "%s unmuted." % _describe_watch(watch).capitalize()


# --- Funnel handler (16b) --------------------------------------------

def _tool_watch(action: str = "", kind: str = "", target: str = "",
                url: str = "", price=None, person: str = "",
                channel: str = "", urgent=False,
                match: str = "") -> str:
    """Funnel handler for watch (Phase 16, 16b): \"Tell me when
    that flight gets cheaper\" / \"What am I watching?\" / \"Stop
    watching the flight\". list/status are free reads; add /
    remove / mute / unmute ask first (T2)."""
    act = (action or "").strip().lower()
    if act in ("", "list", "status"):
        return list_watches_sentence(matcher=match)
    if act == "add":
        _watch, message = create_watch(
            kind=kind, target=target, url=url, price=price,
            person=person, channel=channel, urgent=urgent)
        return message
    if act == "remove":
        return remove_watch(match or target)
    if act == "mute":
        return mute_watch(match or target)
    if act == "unmute":
        return unmute_watch(match or target)
    return ("Say 'add' to watch something, 'list' to see your "
            "watches, 'remove' to stop one, or 'mute'/'unmute' to "
            "silence one.")
