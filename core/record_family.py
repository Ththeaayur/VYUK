"""One record family — facade (v5.56, Wave 2: SE-6.10, SE-6.9,
PF-2, PF-15, PF-23).

NOT four silos: the hash-chained audit log (SE-6.10), the human
activity feed (PF-2), the egress ledger (PF-23) and the kill
chain's transition log (SE-6.9) share ONE store, ONE chain and
ONE rotation policy (PF-15) in core/audit_chain.py. Delete /
retention / chain-integrity therefore cannot disagree between
them — there is only one record to rotate, and rotation writes
a checkpoint entry chaining the archived segment (see
audit_chain.rotate()), so verify_chain() covers checkpoints.

WHAT EACH PIECE IS
------------------
* Audit (safety-side): append_event("audit", {...}) — the
  machine record: funnel audit events, NO-33 health-rule output
  and kill transitions. Verifiable by hash; not written for
  charm.
* Activity (human-form): log_activity_human(text) — the SAME
  record in human form, beside the audit, not instead of it.
  read_activity() is what a user-facing feed renders.
* Egress ledger: log_egress(when, where, why) — every network
  call, in plain language. This is the FL-5-1 rig's proof made
  human-readable: the rig proves telemetry-off in testing,
  this ledger is that proof as a feature. Entries are record-
  family events (same store, same rotation, same chain).
* Undo (PF-2): register_undo() / execute_undo() for REVERSIBLE
  actions only. The undoable set is defined conservatively
  below; undo execution goes through the tools funnel (see the
  funnel-hook spec) — this module never runs a handler itself.

UNDOABLE SET (conservative, enforced in code)
--------------------------------------------
An action may register an undo ONLY if its effect is fully
reversible by one inverse step AND its kind is not in
UNDO_FORBIDDEN. Forbidden kinds (never undoable, never
registered — register_undo raises ValueError): anything that
sends, deletes, purchases, installs, shuts down or otherwise
leaves the machine or spends money — "delete", "send",
"purchase", "uninstall", "install", "power_control",
"empty_recycle_bin", "run_command", "email", "payment".
Allowed examples: a settings toggle (inverse = set it back),
a mute/unmute, a renamed-back label, a created scratch file
removed via the trash. The kind is the action_id prefix before
the first ":" (e.g. "setting:voice_volume"); an action_id
with no recognised kind is treated as NOT undoable unless the
caller passes kind= explicitly in the allowed set. Undo is
ONE-SHOT: executing it removes the registration, and the
execution itself is appended to the audit chain.

Undo registrations are PROCESS-LOCAL (a callable cannot be
serialised into the chain): a restart drops pending undos,
and that is deliberate — a stale inverse resurrected after a
restart is how an undo does the wrong thing. The audit chain
still records that the undo was REGISTERED, so the intent is
never lost even when the callable is gone.

DATA LOCATION: the app's ``data/`` dir (audit_chain.store_dir),
local only. NOTHING in this module egresses, ever.

FUNNEL-HOOK SPEC — for the coordinator to wire (this module
does NOT edit core/funnel/tools_registry.py; the insertion points are
in ToolRegistry.execute(), next to the existing v5.49 audit
hook and the v5.46 failsafe check):
----------------------------------------------------------------
(a) Funnel audit events into the chain. Inside execute()'s
    _audited() closure, beside the existing
    audit.write_record(...) call, add NOTHING more: the audit
    record IS the chain entry (kind "audit") — GAPS-27 (M-V2)
    removed the funnel's old second write, a subset
    _rf.append_event("audit", {...}) beside write_record, which
    wrote the same call twice with two different payloads.
    Callers that already have NO-33 health-rule output append
    it the same way with kind "audit" and
    data {"source": "health_rule", ...}. Funnel args MUST pass
    through audit.redact_args first — record_family's own
    shallow redaction (below) is a backstop, not the funnel's
    redaction path.

(b) Kill-chain enforcement checks. Immediately AFTER the v5.46
    failsafe-tripped refusal and BEFORE the protected-path
    check, add (guarded, fail-closed since A2: a gate_tool
    exception is UNAVAILABLE and refuses non-read/egress
    calls, exactly like the failsafe consult)::

        from .funnel import kill_chain as _kc
        _verdict = _kc.gate_tool(
            name,
            is_read_class=_is_read_class(name, args),
            is_egress_class=_is_egress_read(name))
        if _verdict is not None:
            _audit_gate["value"] = "refused:kill-chain"
            return _audited({"status": "error", "kind": "refused",
                             "message": _verdict})

    Rung-to-stage mapping: rung 1 gates non-read handlers;
    rung 2 gates egress-class calls (_is_egress_read is the
    egress test — a read that can put bytes on the wire;
    the Egress batch corrected the old negated call, which
    had refused local reads as "network" while letting
    network reads through); rung 3 gates cloud-brain dispatch, NOT the
    tool funnel (wire kill_chain.brain_frozen() at the brain
    selection/dispatch point, refusing cloud brains while
    on-device brains still answer); rung 4 is the union of
    1–3 for the funnel; rung 5 refuses ALL tools including
    reads (unlike the panic stop, under which reads run).
    The panic-stop check stays FIRST and untouched: a tripped
    failsafe and a rung-5 stop both refuse, independently.

(c) Undo execution through the funnel. execute_undo() below
    is the ONLY undo entry point surfaces should call. It
    resolves the registered inverse to a (tool_name, args)
    pair when the inverse was registered as one (see
    register_undo's funnel form), and runs it through
    tools.execute(name, args) — never by calling a handler
    directly — so the inverse inherits validation, the
    confirmation gate, the failsafe check, the kill-chain
    check in (b) and the audit hook in (a). Inverses
    registered as plain callables run directly (they are
    trusted local code, not brain-chosen tool calls) and are
    still audit-logged before and after.

Stdlib only. No new dependency.
"""

import threading
from . import audit_chain as _chain
from .plain_errors import plain_error_text

# Kinds that may NEVER carry an undo (see module docstring).
UNDO_FORBIDDEN = frozenset({
    "delete", "send", "purchase", "uninstall", "install",
    "power_control", "empty_recycle_bin", "run_command",
    "email", "payment", "close_application", "process_control",
})

# Kinds that may carry an undo when registered explicitly.
UNDO_ALLOWED = frozenset({
    "setting", "mute", "volume", "label", "rename", "scratch",
    "toggle", "preference",
})

_SENSITIVE_SUBSTRINGS = ("password", "passwd", "token", "secret",
                         "api_key", "apikey", "auth", "credential",
                         "private_key", "passphrase", "cookie",
                         "authorization")
_MASK = "•••"

_lock = threading.Lock()
_undo_registry: dict[str, dict] = {}
_UNDO_REGISTRY_MAX = 200


def _redact(data: dict) -> dict:
    """Shallow backstop redaction: mask values under sensitive-
    looking keys. The funnel MUST redact with audit.redact_args
    first (see the hook spec); this only catches direct
    append_event callers that forgot."""
    out = {}
    for key, value in data.items():
        lowered = str(key).lower()
        segments = {part for part in lowered.replace("-", "_").split("_")
                    if part}
        if segments & {"pin", "otp", "passcode"} or any(
                s in lowered for s in _SENSITIVE_SUBSTRINGS):
            out[key] = _MASK
        elif isinstance(value, dict):
            out[key] = _redact(value)
        elif isinstance(value, (list, tuple)):
            out[key] = [
                _redact(item) if isinstance(item, dict)
                else _scrubbed(item) if isinstance(item, str)
                else item
                for item in value]
        elif isinstance(value, str) and not lowered.endswith(
                ("_id", "id", "_hash", "hash", "sha256")):
            out[key] = _scrubbed(value)
        else:
            out[key] = value
    return out


def _scrubbed(text: str) -> str:
    try:
        from .distribution_hardening import _scrub_text

        return _scrub_text(text)
    except Exception:
        return text


def configure(data_dir=None, max_bytes=None, max_age_days=None) -> None:
    """Redirect the shared store / rotation bounds (suites)."""
    _chain.configure(data_dir=data_dir, max_bytes=max_bytes,
                     max_age_days=max_age_days)


def reset_configuration() -> None:
    """Restore the shared store defaults."""
    _chain.reset_configuration()


# --- the contract API (Stream F surfaces code against these) ---

def append_event(kind: str, data: dict) -> str:
    """Append one record-family event to the hash chain.
    Returns the event id ("" if the write failed)."""
    if not isinstance(data, dict):
        return ""
    return _chain.append(kind, _redact(data))


def read_events(kind: str, limit: int = 50) -> list:
    """Read events of one kind, newest-first — the VERIFIED prefix
    only (loophole batch 6, #12): entries at and after the chain's
    first break are never returned as trusted values. See
    read_events_detail() for the break itself."""
    return _chain.read_trusted(kind=kind, limit=limit)["entries"]


def read_events_detail(kind: str, limit: int = 50) -> dict:
    """read_events() plus the verification: {"entries", "ok",
    "first_break", "warnings"} — the break is None when intact."""
    return _chain.read_trusted(kind=kind, limit=limit)


def chain_break() -> dict | None:
    """The chain's first break, or None when it verifies intact
    (loophole batch 6, #12 — the Activity feed shows this
    instead of silently returning fewer entries)."""
    return _chain.chain_break()


def verify_chain() -> bool:
    """True when the chain (live + present archives) is intact."""
    return _chain.verify_chain()


def verify_chain_detail() -> dict:
    """verify_chain() plus {checked, first_break, warnings} —
    see audit_chain.verify_chain_detail()."""
    return _chain.verify_chain_detail()


def rotate() -> str:
    """Rotate the shared store if a bound is crossed (PF-15);
    returns the checkpoint hash, or the current last hash when
    rotation was not needed, or "" when there was nothing to
    rotate. See audit_chain.rotate()."""
    return _chain.rotate()


def rotate_now() -> str:
    """Forced rotation (same checkpoint semantics)."""
    return _chain.rotate_now()


def rotation_needed() -> bool:
    """True when the shared store crosses its size/age bound."""
    return _chain.rotation_needed()


def export_chain(dest_path) -> dict:
    """User-held anchor export {entries, sha256, path}."""
    return _chain.export_chain(dest_path)


def log_egress(when: str, where: str, why: str) -> str:
    """Ledger one network call, in plain language (PF-23).
    ``when`` is an ISO timestamp string, ``where`` the
    destination in human terms (host/service, never a secret),
    ``why`` the plain-language reason the call was made.
    Returns the event id.

    Loophole batch 5 (#5): private mode suppresses the egress
    ledger — a private turn's network call is part of the turn
    and is not recorded. Returns "" (no event)."""
    try:
        from .private_mode import private_mode_on
    except Exception:  # noqa: BLE001 — unreadable: not private
        private_mode_on = None
    if private_mode_on is not None and private_mode_on():
        return ""
    return append_event("egress", {"when": when, "where": where,
                                   "why": why})


def read_ledger(limit: int = 50) -> list:
    """Read egress-ledger entries, newest-first. Each entry's
    data carries {when, where, why} in plain language."""
    return read_events("egress", limit=limit)


# ---------------------------------------------------------------------------
# Phase 18 (§1) — the typed privacy ledger.
#
# log_egress() above takes free text; the ledger's rule is that
# callers pass FIXED enums and the sentence is rendered from one
# table (core/privacy_copy.py), so the wording cannot drift and
# an unlabelled egress is loud. record_egress() is the one typed
# entry point: every egress in the §1a inventory goes through it.
# The store stays the same chain (kind "egress") — no second log,
# no second retention policy (the chain's 90-day default bound
# applies; R-18-3 proposes keeping it).
# ---------------------------------------------------------------------------

# One private-turn line per private session (D-LED-4): the flag is
# set when the line is written and cleared the moment a call
# observes private mode off, so the next private session gets its
# own line. Process-local by design — a restart starts a new
# session, and the line is written again if a private egress
# happens there.
_private_line_written = False


def _ledger_now_iso() -> str:
    import datetime

    return datetime.datetime.now().astimezone().isoformat(
        timespec="seconds")


def _ledger_taint_snapshot() -> dict:
    """The session taint state for the entry (best-effort, never
    raising): "sent while tainted" must be visible in the ledger."""
    try:
        from . import audit as _audit

        return _audit._taint_snapshot()
    except Exception:  # noqa: BLE001 — unknown is the honest answer
        return {"state": "unknown", "source": None, "sources": []}


EGRESS_DESTINATION_LABELS_EXTRA = {
    "web-search": "the web search service",
    "web-page": "a web page",
    "web-service": "a web service",
    "weather-service": "the weather service",
    "location-service": "the location service",
    "news-feed": "the news feed",
    "youtube": "YouTube",
    "download-site": "a download site",
    "model-host": "the model download host",
    "winget": "winget (the Windows package manager)",
    "phone-provider": "your phone provider",
    "companion-phone": "your phone on your home network",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "home-assistant": "Home Assistant on your home network",
    "browser": "your browser",
    "network-host": "a network host",
    "lan-device": "a device on your home network",
    "mcp-server": "an MCP server",
    "plugin": "a plugin service",
    "stripe": "Stripe",
    "agent-service": "another agent service",
    "windows-update": "Windows Update",
    "spotify": "Spotify",
}

EGRESS_WHAT_LABELS_EXTRA = {
    "search-query": "a search query",
    "weather-request": "a weather request",
    "location-check": "a location check",
    "feed-request": "a feed request",
    "caption-request": "a caption request",
    "download-request": "a download request",
    "mail-request": "a mail request",
    "calendar-request": "a calendar request",
    "sign-in": "a sign-in",
    "app-request": "an app request",
    "voice-call": "a voice call",
    "companion-session": "a companion session",
    "message": "a message",
    "home-command": "a home command",
    "network-probe": "a network probe",
    "browser-request": "a browser request",
    "tool-call": "a tool call",
    "payment-request": "a payment request",
    "agent-message": "an agent message",
    "video-upload": "a video upload",
    "file-transfer": "a file transfer",
}


def _ledger_sentence(destination, what, when="", purpose=""):
    dest = str(destination or "").strip()
    kind = str(what or "").strip()
    try:
        from . import privacy_copy as _pc
    except Exception:
        _pc = None
    if _pc is not None and _pc.is_known_egress_destination(dest) \
            and _pc.is_known_egress_what(kind):
        return _pc.ledger_sentence(
            dest, kind, when=when, purpose=purpose)
    dest_label = EGRESS_DESTINATION_LABELS_EXTRA.get(dest)
    if dest_label is None and _pc is not None:
        dest_label = _pc.EGRESS_DESTINATION_LABELS.get(dest)
    if dest_label is None and dest.startswith("byok:") \
            and dest[5:].strip():
        dest_label = "your %s key's provider" % dest[5:]
    what_label = EGRESS_WHAT_LABELS_EXTRA.get(kind)
    if what_label is None and _pc is not None:
        what_label = _pc.EGRESS_WHAT_LABELS.get(kind)
    if dest_label is None or what_label is None:
        stamp = (" at %s" % str(when).strip()) \
            if str(when or "").strip() else ""
        return ("Sent something somewhere (unlabelled)%s "
                "— unlabelled egress, please report this." % stamp)
    text = "Sent %s to %s" % (what_label, dest_label)
    if str(when or "").strip():
        text += " at %s" % str(when).strip()
    if str(purpose or "").strip():
        text += " — %s" % str(purpose).strip()
    return text


_egress_dedupe_last: dict = {}
_EGRESS_DEDUPE_MAX = 512


def record_egress_quiet(destination, what, purpose="",
                        bytes_band="<1KB", dedupe_seconds=0):
    try:
        if dedupe_seconds:
            import time as _time

            key = (str(destination), str(what), str(purpose))
            now = _time.monotonic()
            last = _egress_dedupe_last.get(key)
            if last is not None and now - last < dedupe_seconds:
                return ""
            _egress_dedupe_last.pop(key, None)
            _egress_dedupe_last[key] = now
            while len(_egress_dedupe_last) > _EGRESS_DEDUPE_MAX:
                _egress_dedupe_last.pop(
                    next(iter(_egress_dedupe_last)))
        return record_egress(
            destination, what, purpose=purpose,
            bytes_band=bytes_band)
    except Exception:
        return ""


TOOL_EGRESS = {
    "search_email": ("google-gmail", "mail-request"),
    "get_unread_email": ("google-gmail", "mail-request"),
    "get_email_triage": ("google-gmail", "mail-request"),
    "inbox_zero_assist": ("google-gmail", "mail-request"),
    "unsubscribe_finder": ("google-gmail", "mail-request"),
    "my_itinerary": ("google-gmail", "mail-request"),
    "snooze_email": ("google-gmail", "mail-request"),
    "get_todays_schedule": ("google-calendar", "calendar-request"),
    "get_upcoming_events": ("google-calendar", "calendar-request"),
    "find_free_slots": ("google-calendar", "calendar-request"),
    "meeting_prep_card": ("google-calendar", "calendar-request"),
    "deadline_radar": ("google-calendar", "calendar-request"),
    "cancel_calendar_event": ("google-calendar", "calendar-request"),
    "reschedule_calendar_event": ("google-calendar",
                                  "calendar-request"),
    "update_calendar_event": ("google-calendar", "calendar-request"),
    "web_search": ("web-search", "search-query"),
    "get_stock_quote": ("web-service", "search-query"),
    "get_crypto_price": ("web-service", "search-query"),
    "security_scan": ("web-service", "tool-call"),
    "get_weather": ("weather-service", "weather-request"),
    "packing_list": ("weather-service", "weather-request"),
    "read_page_aloud": ("web-page", "page-fetch"),
    "page_word_search": ("web-page", "page-fetch"),
    "page_watch": ("web-page", "page-fetch"),
    "price_watch": ("web-page", "page-fetch"),
    "curl_cffi_read": ("web-page", "page-fetch"),
    "extract_article": ("web-page", "page-fetch"),
    "sniff_link": ("web-page", "page-fetch"),
    "link_unshorten": ("web-page", "page-fetch"),
    "wayback_lookup": ("web-page", "page-fetch"),
    "http_headers": ("web-page", "page-fetch"),
    "website_status": ("web-page", "page-fetch"),
    "link_health_check": ("web-page", "page-fetch"),
    "dns_lookup": ("network-host", "network-probe"),
    "domain_lookup": ("network-host", "network-probe"),
    "ping_host": ("network-host", "network-probe"),
    "trace_route": ("network-host", "network-probe"),
    "check_port": ("network-host", "network-probe"),
    "ssl_cert_info": ("network-host", "network-probe"),
    "speed_test": ("network-host", "network-probe"),
    "network_quality": ("network-host", "network-probe"),
    "wifi_info": ("network-host", "network-probe"),
    "ip_geolocate": ("location-service", "location-check"),
    "public_ip": ("location-service", "location-check"),
    "rss_digest": ("news-feed", "feed-request"),
    "summarise_youtube_video": ("youtube", "caption-request"),
    "upload_youtube_video": ("youtube", "video-upload"),
    "list_youtube_uploads": ("youtube", "tool-call"),
    "delete_youtube_video": ("youtube", "tool-call"),
    "edit_youtube_video": ("youtube", "tool-call"),
    "download_file": ("download-site", "download-request"),
    "vision_download": ("model-host", "download-request"),
    "ollama_pull": ("model-host", "download-request"),
    "list_app_updates": ("winget", "app-request"),
    "winget_install": ("winget", "app-request"),
    "winget_upgrade_all": ("winget", "app-request"),
    "browser_control": ("browser", "browser-request"),
    "browser_read": ("browser", "browser-request"),
    "browser_click": ("browser", "browser-request"),
    "browser_type": ("browser", "browser-request"),
    "browser_press": ("browser", "browser-request"),
    "browser_select": ("browser", "browser-request"),
    "open_url": ("browser", "browser-request"),
    "phone_link_call": ("phone-provider", "voice-call"),
    "wormhole_offer": ("lan-device", "file-transfer"),
    "wormhole_receive": ("lan-device", "file-transfer"),
    "ip_camera": ("lan-device", "tool-call"),
    "stage_lighting": ("lan-device", "tool-call"),
    "game_server": ("lan-device", "network-probe"),
    "wake_on_lan": ("lan-device", "network-probe"),
    "open_shared_doc": ("browser", "browser-request"),
}


def tool_egress_pair(name, args=None):
    tool = str(name or "").strip()
    if tool == "social_send":
        platform = ""
        if isinstance(args, dict):
            platform = str(args.get("platform") or "").strip().lower()
        if platform == "telegram":
            return ("telegram", "message")
        return ("whatsapp", "message")
    if tool in TOOL_EGRESS:
        return TOOL_EGRESS[tool]
    if tool.startswith("mcp__"):
        return ("mcp-server", "tool-call")
    try:
        from .funnel.tools_gate_egress import _plugin_gate_class

        if _plugin_gate_class(tool) == "egress":
            return ("plugin", "tool-call")
    except Exception:
        pass
    return None


def record_tool_egress(name, args=None, outcome=None):
    try:
        pair = tool_egress_pair(name, args)
        if pair is None:
            return ""
        purpose = "via the %s tool" % str(name).strip()
        if outcome == "error":
            purpose += "; the attempt did not succeed"
        return record_egress(pair[0], pair[1], purpose=purpose)
    except Exception:
        return ""


_tool_egress_active: dict = {}
_tool_egress_lock = threading.Lock()


def begin_tool_egress(name, args=None):
    try:
        pair = tool_egress_pair(name, args)
    except Exception:
        pair = None
    if pair is None:
        return None
    with _tool_egress_lock:
        _tool_egress_active[pair] = \
            _tool_egress_active.get(pair, 0) + 1
    return pair


def end_tool_egress(pair) -> None:
    if pair is None:
        return
    with _tool_egress_lock:
        left = _tool_egress_active.get(pair, 0) - 1
        if left > 0:
            _tool_egress_active[pair] = left
        else:
            _tool_egress_active.pop(pair, None)


def tool_egress_covers(destination, what) -> bool:
    with _tool_egress_lock:
        return _tool_egress_active.get(
            (str(destination), str(what)), 0) > 0


def record_egress(destination: str, what: str, purpose: str = "",
                  bytes_band: str = "<1KB", request_id=None,
                  when: str | None = None) -> str:
    """Record one egress in the ledger (Phase 18, D-LED-1/2/4).

    ``destination`` / ``what`` are fixed enums (see
    privacy_copy.EGRESS_DESTINATIONS / EGRESS_WHAT, plus
    "byok:<provider>"); the sentence is rendered from the table.
    An unknown enum is NOT dropped — it is recorded as
    "unlabelled" and renders loud (the renderer says so), so an
    unlabelled egress is visible, never silent. No URL, path or
    query is ever accepted as a destination (a query string is a
    leak channel); a caller that passes one gets "unlabelled".
    ``bytes_band`` is a size band, never an exact count.
    Returns the chain entry id ("" when the write failed).

    Private mode (D-LED-4): the egress itself is not recorded
    with any payload detail — instead one line per private
    session, "Private turn — not recorded, by your choice", is
    written the first time a private egress happens. The line
    is written through append_event directly: log_egress()
    suppresses private turns entirely, and the point of the
    line is that the suppression itself stays visible.
    Never raises: ledger failure must never break the call."""
    global _private_line_written
    try:
        from . import privacy_copy as _pc
    except Exception:  # noqa: BLE001 — no table: record unlabelled
        _pc = None
    try:
        from .private_mode import private_mode_on
        _private = bool(private_mode_on())
    except Exception:  # noqa: BLE001 — unreadable: fail-closed,
        _private = True  # private (private_mode's own rule)
    stamp = when or _ledger_now_iso()
    if _private:
        if _private_line_written:
            return ""
        _private_line_written = True
        sentence = _pc.PRIVATE_TURN_LINE if _pc is not None else (
            "Private turn — not recorded, by your choice.")
        return append_event("egress", {
            "destination": "private", "what": "private-turn",
            "when": stamp, "where": "a private turn",
            "why": sentence, "bytes_band": "unknown",
            "private": True})
    _private_line_written = False
    dest = str(destination or "").strip()
    kind = str(what or "").strip()
    band = str(bytes_band or "").strip()
    purpose = str(purpose or "").strip()
    # A ledger entry must never contain more than the audit
    # record for the same call (D-LED-1): a secret-shaped word
    # in the purpose is masked, never stored — the sentence
    # carries the mask, so the leak cannot hide in the wording
    # either. The detector fires on the bare token, not on a
    # token embedded in a sentence, so each word is checked.
    try:
        from . import audit as _audit_mod

        words = purpose.split()
        if any(_audit_mod._looks_like_secret(w) for w in words):
            purpose = " ".join(
                "•••" if _audit_mod._looks_like_secret(w) else w
                for w in words)
    except Exception:  # noqa: BLE001 — detector unreadable:
        pass  # the purpose is still stored verbatim; the suite
    # pins the masking path with the detector present.
    if _pc is not None:
        if not _pc.is_known_egress_destination(dest) \
                and dest not in EGRESS_DESTINATION_LABELS_EXTRA:
            dest = "unlabelled"
        if not _pc.is_known_egress_what(kind) \
                and kind not in EGRESS_WHAT_LABELS_EXTRA:
            kind = "unlabelled"
        if band not in _pc.EGRESS_BYTES_BANDS:
            band = "unknown"
        sentence = _ledger_sentence(
            dest, kind, when=stamp, purpose=purpose)
        where = (_pc.EGRESS_DESTINATION_LABELS.get(dest)
                 or EGRESS_DESTINATION_LABELS_EXTRA.get(dest)
                 or ("your %s key's provider" % dest[5:]
                     if dest.startswith("byok:") else dest))
    else:
        sentence = "Sent %s to %s at %s" % (kind, dest, stamp)
        where = dest
    data = {"destination": dest, "what": kind,
            "purpose": purpose,
            "bytes_band": band, "when": stamp,
            "where": where, "why": sentence,
            "taint": _ledger_taint_snapshot()}
    if request_id is not None:
        data["request_id"] = str(request_id)
    return append_event("egress", data)


def record_spend_cap(provider: str, cap_usd: float,
                     spent_usd: float, *,
                     model: str | None = None) -> str:
    """Record a cap-hit refusal in the audit chain (Phase 18
    §4a, D-CAP-3): kind ``"spend-cap"``, so the ledger (§1)
    shows the refusal next to the egress it prevented. The
    payload carries the provider, the cap, the spend at the
    refusal, and the model when known — no prompt text, no
    key, no rate. Never raises: a chain failure must never
    turn a refused call into a broken turn. Returns the chain
    entry id ("" when the write failed)."""
    try:
        data: dict = {
            "provider": str(provider or "").strip().lower(),
            "cap_usd": float(cap_usd),
            "spent_usd": float(spent_usd),
        }
        if model:
            data["model"] = str(model)
        return append_event("spend-cap", data)
    except Exception:  # noqa: BLE001 — never break the refusal
        return ""


def record_provider_choice(provider: str, screen_version: int, *,
                           display: str | None = None) -> str:
    """Record a provider pick in the audit chain (Phase 18 §4f,
    D-PRIV-3): kind ``"provider-choice"``, so "I chose X
    knowing Y" is provable later — the choice plus the privacy
    screen's version, so a later reader knows which rows the
    user saw. Never raises. Returns the chain entry id
    ("" when the write failed)."""
    try:
        return append_event("provider-choice", {
            "provider": str(provider or "").strip().lower(),
            "display": (display or "").strip()
                       or str(provider or "").strip(),
            "screen_version": int(screen_version),
        })
    except Exception:  # noqa: BLE001 — never break the pick
        return ""


def record_first_run_feedback(answer: str, *, task: str,
                              since: str | None = None) -> str:
    """Record the I4 first-run answer in the audit chain (Phase 18
    §6a, installer plan I4): kind ``"first-run-feedback"``.
    ``answer`` is "yes" or "not_quite" (any other value records
    as "not_quite" — an unrecognised answer is not a yes).
    ``task`` names the guided task in plain words. On "not_quite"
    the entry carries ``ledger_excerpt`` — the ledger sentences
    recorded since ``since`` (an ISO timestamp, normally when the
    task was sent), so the failure is diagnosable instead of
    merely counted. The excerpt is ledger sentences only (what
    left the machine, in plain words); no prompt, reply, memory
    or screen content is ever attached. A "yes" carries no
    excerpt. Never raises. Returns the chain entry id
    ("" when the write failed)."""
    try:
        clean = "yes" if str(answer or "").strip() == "yes" \
            else "not_quite"
        excerpt: list = []
        if clean == "not_quite" and since:
            try:
                for entry in ledger_entries(limit=50):
                    data = entry.get("data") or {}
                    stamp = str(data.get("when")
                                or entry.get("ts") or "")
                    if stamp and stamp >= str(since):
                        sentence = ledger_entry_sentence(entry)
                        if sentence:
                            excerpt.append(sentence)
            except Exception:  # noqa: BLE001 — no excerpt is
                excerpt = []  # still a countable answer
        return append_event("first-run-feedback", {
            "answer": clean,
            "task": str(task or "").strip(),
            "ledger_excerpt": excerpt,
        })
    except Exception:  # noqa: BLE001 — never break the answer
        return ""


def record_diagnostics_report(filename: str) -> str:
    """Record a diagnostics report in the audit chain (Phase 18
    §6b, installer plan D-DIST-3): kind ``"diagnostics"``, naming
    the file the report was saved as. This is a CHAIN entry, not
    an egress entry — writing a local file sends nothing, so it
    does not appear in the egress ledger view (read_ledger is
    egress-only by design). The sentence carries the file name
    only: no Doctor detail, no ledger excerpt, no content.
    Never raises. Returns the chain entry id (\"\" when the
    write failed)."""
    try:
        name = str(filename or "").strip()
        if not name:
            return ""
        return append_event("diagnostics", {
            "file": name,
            "why": "Saved a diagnostics report as %s — version, "
                   "Doctor summary and ledger excerpt only; "
                   "nothing was sent." % name,
        })
    except Exception:  # noqa: BLE001 — never break the save
        return ""


def ledger_entry_sentence(entry: dict) -> str:
    """One stored egress entry -> its plain-language sentence.
    Unknown enums render loud (UNLABELLED_EGRESS); a private
    line renders its own sentence. Never raises."""
    try:
        from . import privacy_copy as _pc
    except Exception:  # noqa: BLE001 — no table: fall back to why
        _pc = None
    if not isinstance(entry, dict):
        return ""
    data = entry.get("data")
    if not isinstance(data, dict):
        data = {}
    if _pc is not None:
        return _ledger_sentence(
            data.get("destination", ""), data.get("what", ""),
            when=str(data.get("when") or entry.get("ts") or ""),
            purpose=str(data.get("purpose") or ""))
    return str(data.get("why") or "")


def ledger_entries(limit: int = 50, day: str | None = None) -> list:
    """Egress entries, newest-first, optionally for one local day
    ("YYYY-MM-DD"). A private-turn line is an entry like any
    other — it is the ledger's way of saying a private turn
    happened without saying what it sent."""
    entries = read_ledger(limit=None if day else limit)
    if day:
        wanted = str(day)[:10]
        kept = []
        for entry in entries:
            data = entry.get("data") or {}
            stamp = str(data.get("when") or entry.get("ts") or "")
            if stamp[:10] == wanted:
                kept.append(entry)
        entries = kept
        if limit and limit > 0:
            entries = entries[:limit]
    return entries


def ledger_summary(day: str | None = None) -> dict:
    """The ledger's counts + newest sentences + chain verdict:
    {"total", "by_destination": {label: count}, "newest":
    [sentences, max 3], "private_turns", "verdict": {"ok",
    "checked", "first_break"}}. The view (§1 D-LED-5) and the
    voice summary (§1 D-LED-5) both read this, never the file."""
    entries = ledger_entries(limit=None, day=day)
    by_destination: dict[str, int] = {}
    private_turns = 0
    for entry in entries:
        data = entry.get("data") or {}
        if data.get("destination") == "private":
            private_turns += 1
            continue
        label = str(data.get("where") or data.get("destination")
                    or "unlabelled")
        by_destination[label] = by_destination.get(label, 0) + 1
    newest = [ledger_entry_sentence(e) for e in entries[:3]]
    try:
        verdict = verify_chain_detail()
    except Exception:  # noqa: BLE001 — unreadable chain: say so
        verdict = {"ok": False, "checked": 0, "first_break":
                   {"reason": "chain unreadable"}, "warnings": []}
    return {"total": len(entries), "by_destination": by_destination,
            "newest": newest, "private_turns": private_turns,
            "verdict": verdict}


def ledger_voice_summary(day: str | None = None) -> str:
    """The spoken ledger summary (§1 D-LED-5): counts by
    destination, the newest three, nothing else. Empty days say
    so; a broken chain says so; a private turn is named without
    any payload detail."""
    summary = ledger_summary(day=day)
    day_label = ("today" if not day else "on %s" % str(day)[:10])
    if not summary["verdict"].get("ok"):
        return ("I can't read the ledger reliably %s — the record "
                "chain is broken, so the counts may be incomplete."
                % day_label)
    total = summary["total"]
    if total == 0:
        return "Nothing left this machine %s." % day_label
    parts = []
    for label, count in sorted(summary["by_destination"].items()):
        parts.append("%d to %s" % (count, label))
    when = ("" if not day else " on %s" % str(day)[:10])
    text = "Today, %d %s left this machine%s: %s." % (
        total, "thing" if total == 1 else "things", when,
        ", ".join(parts))
    if summary["private_turns"]:
        text += (" Plus %d private turn%s — not recorded, by your "
                 "choice." % (summary["private_turns"],
                             "" if summary["private_turns"] == 1
                             else "s"))
    if summary["newest"]:
        text += " The latest: %s" % "; ".join(summary["newest"])
    return text


def log_activity_human(text: str, reversible=None,
                       undo_action_id=None) -> str:
    """Append one human-form activity line (PF-2). Returns the
    event id. This is the same record as the audit, in human
    form — not a second store. ``reversible`` marks the PF-2
    criterion's irreversible line: False means the producer
    knows this action cannot be undone (the funnel's tool-call
    lines carry False — a tool call already executed is not a
    PF-2 undo object, and the surface marks it irreversible so
    no fake undo is ever implied); True + ``undo_action_id``
    marks a registered undoable action; None (default) means
    reversibility is unknown and the surface marks nothing.

    Loophole batch 5 (#5): private mode suppresses the Activity
    feed — a private turn leaves no activity event in the chain
    (the plain-text data/activity.log line is suppressed at its
    own seam, _log_activity). Returns "" (no event)."""
    try:
        from .private_mode import private_mode_on
    except Exception:  # noqa: BLE001 — unreadable: not private
        private_mode_on = None
    if private_mode_on is not None and private_mode_on():
        return ""
    data: dict = {"text": text}
    if reversible is not None:
        data["reversible"] = bool(reversible)
    if undo_action_id:
        data["undo_action_id"] = str(undo_action_id)
    return append_event("activity", data)


def read_activity(limit: int = 50) -> list:
    """Read human-form activity entries, newest-first."""
    return read_events("activity", limit=limit)


def register_undo(action_id: str, undo_callable, kind: str = "") -> None:
    """Register a one-shot undo for a REVERSIBLE action.

    ``undo_callable`` is either a plain callable (run directly
    by execute_undo) or a funnel-form tuple
    ``("tool", tool_name, args_dict)`` (run through
    tools.execute — see the hook spec (c)). The action's kind
    is the action_id prefix before ":" unless ``kind`` is
    passed explicitly. Raises ValueError for forbidden kinds
    and for kinds outside UNDO_ALLOWED (unknown kinds are
    refused: an undo must be affirmatively reversible, not
    optimistically assumed so). The registration is also
    appended to the audit chain (kind "undo", action
    "registered") — the callable itself is process-local and
    is never serialised.
    """
    action_kind = kind or (action_id.split(":", 1)[0] if ":" in action_id
                           else "")
    if action_kind in UNDO_FORBIDDEN:
        raise ValueError(
            f"action '{action_id}' is irreversible and can never "
            f"carry an undo (kind '{action_kind}')")
    if action_kind not in UNDO_ALLOWED:
        raise ValueError(
            f"action '{action_id}' has no recognised reversible "
            f"kind ('{action_kind}'); undo registration refused — "
            f"declare an allowed kind explicitly or not at all")
    evicted = []
    with _lock:
        _undo_registry.pop(action_id, None)
        _undo_registry[action_id] = {"callable": undo_callable,
                                     "kind": action_kind}
        while len(_undo_registry) > _UNDO_REGISTRY_MAX:
            oldest = next(iter(_undo_registry))
            del _undo_registry[oldest]
            evicted.append(oldest)
    for oldest in evicted:
        append_event("undo", {"action": "expired",
                              "action_id": oldest})
    append_event("undo", {"action": "registered",
                          "action_id": action_id, "kind": action_kind})


def execute_undo(action_id: str) -> dict:
    """Execute a registered undo once, then drop it. Returns
    {ok, action_id, ...}. Funnel-form inverses run through
    tools.execute(); plain callables run directly. Both paths
    are audit-logged before and after; a missing registration
    returns ok=False (a restart drops pending undos by
    design — see the module docstring) rather than raising.
    """
    with _lock:
        entry = _undo_registry.pop(action_id, None)
    if entry is None:
        append_event("undo", {"action": "missing",
                              "action_id": action_id})
        return {"ok": False, "action_id": action_id,
                "message": "No undo registered for this action "
                           "(it may already have been used, or "
                           "the app restarted since it was set)."}
    append_event("undo", {"action": "executing",
                          "action_id": action_id})
    try:
        target = entry["callable"]
        if isinstance(target, tuple) and len(target) == 3 \
                and target[0] == "tool":
            from .funnel import tools_registry as _tr  # Phase 3 F3: moved to core/funnel/

            result = _tr.tools.execute(target[1], target[2] or {})
        else:
            result = target()
    except Exception as exc:  # noqa: BLE001 — undo failure is data
        append_event("undo", {"action": "failed",
                              "action_id": action_id,
                              "error": str(exc)})
        return {"ok": False, "action_id": action_id,
                "message": "Undo failed. "
                + plain_error_text(exc) + " The one-shot "
                           "undo is used up, so it cannot be "
                           "retried from here."}
    refused = result is False or (
        isinstance(result, dict)
        and (result.get("ok") is False
             or result.get("status") in ("error", "refused")))
    if refused:
        reason = ""
        if isinstance(result, dict):
            reason = str(result.get("reason")
                         or result.get("message") or "")
        append_event("undo", {"action": "failed",
                              "action_id": action_id,
                              "error": reason or "inverse refused"})
        return {"ok": False, "action_id": action_id,
                "result": result,
                "message": "Undo did not go through"
                           + (f": {reason}" if reason else "")
                           + ". The one-shot undo is used up, "
                             "so it cannot be retried from here."}
    append_event("undo", {"action": "executed",
                          "action_id": action_id})
    return {"ok": True, "action_id": action_id, "result": result}


def pending_undos() -> list:
    """Action ids with a live (process-local) undo registered."""
    with _lock:
        return sorted(_undo_registry)
